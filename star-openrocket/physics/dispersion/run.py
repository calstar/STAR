"""The Monte Carlo itself: draw, fly, summarise.

Every random number is drawn up front, in the parent, from one seeded
generator, in a fixed order. Flying is then a pure function of the draws, so
a run is reproducible bit for bit from (spec, seed) whatever the worker
count, and the sensitivity pass can re-fly any subset with one group varied.

One sample = one ascent (arc or RocketPy) through a perturbed wind, then the
existing coupled descent (`physics.solver.integrate`, `resample=False`) from
the apogee it reached, seeded with the apogee's sideways ground velocity.
The landing point is the apogee position plus the descent's own drift.
"""

from __future__ import annotations

import math
import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from physics.dispersion import stats as S
from physics.dispersion.ascent import arc_apogee, rocketpy_apogee
from physics.dispersion.spec import APOGEE_DETECT_S, DispersionSpec
from physics.dispersion.wake import drag_factors
from physics.dispersion.windpert import BaseWind, MemberWinds, Perturber, height_grid
from physics.schema import Config, Device, ProfileWind, Trigger, TriggerKind
from physics.schema import Vehicle as DescentVehicle
from physics.site import FAR_ELEV_M, FAR_LAT, FAR_LON, FAR_NAME
from physics.solver import integrate

#: Bumped when the meaning of a result changes, so a saved result says which
#: arithmetic produced it.
DISPERSION_VERSION = 2  # 2: wake between canopies (line positions)

#: Headroom above the highest plausible apogee for the wind grid, m.
GRID_HEADROOM = 1000.0


# -- inputs ---------------------------------------------------------------------

def wake_active(spec: DispersionSpec) -> bool:
    """The wake model has something to do: two or more canopies are placed on
    the line. Off, it draws nothing, so the run is bit-identical to one
    without it (CLAUDE.md: new physics is opt-in and gated on having work)."""
    return sum(p.line_position_m is not None for p in spec.parachutes) >= 2


def scalar_inputs(spec: DispersionSpec):
    """Every scalar uncertain input, in the fixed order draws are made."""
    d = {}
    a = spec.ascent
    if a.model == "arc":
        d["apogee"] = a.apogee
        d["ascent.v_off_rail"] = a.v_off_rail
        d["ascent.weathercock_gain"] = a.weathercock_gain
        d["ascent.arc_factor"] = a.arc_factor
        if a.ascent_time is not None:
            d["ascent.ascent_time"] = a.ascent_time
    else:
        d["ascent.mass_without_motor"] = a.mass_without_motor
        d["ascent.impulse_scale"] = a.impulse_scale
    d["mass"] = spec.vehicle.mass
    d["rail.inclination"] = spec.rail.inclination
    d["rail.heading"] = spec.rail.heading
    for p in spec.parachutes:
        d["drag:" + p.name] = p.drag_dist()
    if spec.launch_time_offset_min is not None:
        d["launch_time_offset_min"] = spec.launch_time_offset_min
    if wake_active(spec):
        # `draw` takes these after the wind and scenario draws.
        d["wake.coef"] = spec.wake.coef
        d["wake.alignment"] = spec.wake.alignment
    return d


def sensitivity_groups(spec: DispersionSpec):
    """Label -> the inputs it varies. Only groups that can vary are listed."""
    dists = scalar_inputs(spec)
    g = []
    if spec.ascent.model == "arc":
        g.append(("Apogee", ["apogee"]))
        g.append(("Weathercocking", ["ascent.v_off_rail", "ascent.weathercock_gain"]))
        g.append(("Arc factor", ["ascent.arc_factor"]))
        if "ascent.ascent_time" in dists:
            g.append(("Ascent time", ["ascent.ascent_time"]))
    else:
        g.append(("Airframe mass", ["ascent.mass_without_motor"]))
        g.append(("Motor impulse", ["ascent.impulse_scale"]))
    g.append(("Descent mass", ["mass"]))
    g.append(("Rail inclination", ["rail.inclination"]))
    g.append(("Rail heading", ["rail.heading"]))
    for p in spec.parachutes:
        g.append(("Drag: %s" % p.name, ["drag:" + p.name]))
    if "launch_time_offset_min" in dists:
        g.append(("Launch time", ["launch_time_offset_min"]))
    if "wake.coef" in dists:
        g.append(("Wake between canopies", ["wake.coef", "wake.alignment"]))
    out = [(lab, keys) for lab, keys in g if any(dists[k].varies for k in keys)]
    if spec.wind.members == "sample":
        out.append(("Wind: which atmosphere (member / day)", ["wind:member"]))
    if spec.wind.uncertainty.mode == "speed_dir":
        out += [("Wind speed", ["wind:0"]), ("Wind direction", ["wind:1"])]
    else:
        out += [("Wind east component", ["wind:0"]), ("Wind north component", ["wind:1"])]
    return out


def _top_apogee(spec):
    a = spec.ascent
    if a.model != "arc":
        return 15000.0
    d = a.apogee
    if d.dist == "fixed":
        return d.value
    if d.dist == "uniform":
        return d.high
    if d.dist == "discrete":
        return max(d.values)
    hi = d.mean + 5.0 * d.sigma
    return min(hi, d.high) if d.high is not None else hi


class Context:
    """Everything a sample needs that is the same for every sample."""

    def __init__(self, spec: DispersionSpec):
        self.spec = spec
        self.site_elev = FAR_ELEV_M
        self.z = height_grid(_top_apogee(spec) + GRID_HEADROOM)
        self.base = BaseWind(spec.wind.sources, self.z, self.site_elev)
        self.pert = Perturber(spec.wind.uncertainty, self.z, self.site_elev)
        self.members = (MemberWinds(spec.wind.sources, self.z, self.site_elev)
                        if spec.wind.members == "sample" else None)
        self.t0 = spec.launch_time_utc.timestamp() if spec.launch_time_utc else None
        w = np.array([s.weight for s in spec.scenarios], float)
        self.scen_p = w / w.sum()
        noms = [i for i, s in enumerate(spec.scenarios) if s.kind == "nominal"]
        self.nominal_scenario = noms[0] if noms else int(np.argmax(w))


@dataclass
class Draws:
    scalars: dict
    eps: np.ndarray          # (n, 2, nz)
    scenario: np.ndarray     # (n,) int
    factor: np.ndarray       # (n,) partial-opening factor (used if partial)
    member: np.ndarray       # (n,) wind member index (members='sample')

    def take(self, idx):
        return Draws({k: v[idx] for k, v in self.scalars.items()}, self.eps[idx],
                     self.scenario[idx], self.factor[idx], self.member[idx])

    def __len__(self):
        return len(self.scenario)


def draw(ctx: Context, rng, n, only=None):
    """`n` samples. With `only` (a list of input keys), everything else is
    held at its nominal and the wind error and scenario at none/nominal."""
    spec = ctx.spec
    scalars = {}
    dists = scalar_inputs(spec)

    def take(keys):
        for k in keys:
            d = dists[k]
            scalars[k] = d.sample(rng, n) if only is None or k in only else np.full(n, d.nominal)

    late = [k for k in dists if k.startswith("wake.")]
    take([k for k in dists if k not in late])
    eps = ctx.pert.normals(rng, n)
    if only is not None:
        for ch in (0, 1):
            if "wind:%d" % ch not in only:
                eps[:, ch, :] = 0.0
    if only is None:
        scen = rng.choice(len(spec.scenarios), size=n, p=ctx.scen_p)
    else:
        scen = np.full(n, ctx.nominal_scenario)
    factor = np.ones(n)
    for i, s in enumerate(spec.scenarios):
        if s.kind == "partial":
            f = s.factor.sample(rng, n)
            factor = np.where(scen == i, f, factor)
    member = np.zeros(n, int)
    if ctx.members is not None:
        if only is None or "wind:member" in only:
            member = rng.choice(len(ctx.members.fields), size=n, p=ctx.members.p)
        else:
            member = np.full(n, ctx.members.medoid)
    # Drawn last of all, so a run with the wake on shares every other random
    # number with the same run without it.
    take(late)
    return Draws(scalars, eps, scen, factor, member)


# -- flying one sample ----------------------------------------------------------

_BALLISTIC = Device(name="no canopy", CdS=1e-6, D0=0.01, m_c=0.0,
                    trigger=Trigger(kind="TIME", value=1e7))


def _devices(ctx, i, d, h, warn):
    spec = ctx.spec
    sc = spec.scenarios[int(d.scenario[i])]
    if sc.kind == "ballistic":
        return [_BALLISTIC], "broadside"
    paras = list(spec.parachutes)
    if sc.kind == "single" and len(paras) > 1:
        if sc.keep:
            paras = [p for p in paras if p.name == sc.keep]
        else:
            paras = [min(paras, key=lambda p: p.drag_area(p.drag_dist().nominal))]
    cdss = []
    for p in paras:
        cds = p.drag_area(float(d.scalars["drag:" + p.name][i]))
        if sc.kind == "partial":
            cds *= float(d.factor[i])
        cdss.append(max(cds, 1e-4))
    if "wake.coef" in d.scalars and len(paras) >= 2:
        f, notes = drag_factors([(c, p.line_position_m, p.projected_area)
                                 for c, p in zip(cdss, paras)],
                                float(d.scalars["wake.coef"][i]),
                                float(np.clip(d.scalars["wake.alignment"][i], 0.0, 1.0)),
                                spec.wake.model)
        warn.extend(notes)
        cdss = [c * fi for c, fi in zip(cdss, f)]
    out = []
    for p, cds in zip(paras, cdss):
        trig = p.trigger
        if trig.kind is TriggerKind.ALTITUDE and trig.value > h:
            # An altimeter set above the apogee reached fires on the way down
            # past apogee -- i.e. at once. Clamped rather than refused, and
            # counted, because a sampled low apogee is not a broken config.
            trig = Trigger(kind="TIME", value=APOGEE_DETECT_S)
            warn.append("%s altitude above sampled apogee: opened at apogee" % p.name)
        out.append(Device(name=p.name, CdS=cds, D0=p.diameter, m_c=p.m_c,
                          trigger=trig, delay=p.delay))
    return out, ctx.spec.airframe


def fly_one(ctx: Context, d: Draws, i: int):
    """Land sample `i`. Returns a dict; `ok` False carries the message."""
    spec = ctx.spec
    sc = d.scalars
    t = ctx.t0
    if t is not None and "launch_time_offset_min" in sc:
        t = t + 60.0 * float(sc["launch_time_offset_min"][i])
    u0, v0 = ctx.base.at(t) if ctx.members is None else ctx.members.at(d.member[i])
    u, v = ctx.pert.apply(u0, v0, d.eps[i])
    incl = float(np.clip(sc["rail.inclination"][i], 1.0, 90.0))
    head = float(sc["rail.heading"][i]) % 360.0
    warn = []
    try:
        if spec.ascent.model == "arc":
            h = float(sc["apogee"][i])
            if h <= 1.0:
                raise ValueError("sampled apogee %.1f m is not a flight" % h)
            ta = (float(sc["ascent.ascent_time"][i])
                  if "ascent.ascent_time" in sc else None)
            a = arc_apogee(h, incl, head,
                           max(float(sc["ascent.v_off_rail"][i]), 1.0),
                           float(sc["ascent.weathercock_gain"][i]),
                           float(sc["ascent.arc_factor"][i]), ta, ctx.z, u, v)
        else:
            a = rocketpy_apogee(spec.ascent, float(sc["ascent.mass_without_motor"][i]),
                                float(sc["ascent.impulse_scale"][i]), incl, head,
                                ctx.z, u, v, ctx.site_elev)
            h = a.h
        m = float(sc["mass"][i])
        devices, which = _devices(ctx, i, d, h, warn)
        vlat = math.hypot(a.vx, a.vy)
        config = Config(
            vehicle=DescentVehicle(
                m=m, h_a=h, d_body=spec.vehicle.d_body, l_body=spec.vehicle.l_body,
                v_lat=vlat,
                v_lat_dir=math.degrees(math.atan2(a.vx, a.vy)) % 360.0 if vlat else 0.0),
            devices=devices,
            wind=ProfileWind(heights_msl=list(ctx.z + ctx.site_elev),
                             u=[float(x) for x in u], v=[float(x) for x in v]),
        )
        run = integrate(config, which, resample=False)
    except (ValueError, RuntimeError) as exc:
        return {"ok": False, "message": str(exc)}
    for dev, st in zip(devices, run.states):
        if dev is _BALLISTIC:
            continue
        if not st.stretched or st.t_d + st.t_f > run.t_ground:
            warn.append("%s did not inflate before landing" % dev.name)
    xd = float(run.traj.x[-1]) if len(run.traj.x) else 0.0
    yd = float(run.traj.y[-1]) if len(run.traj.y) else 0.0
    return {"ok": True, "x": a.x + xd, "y": a.y + yd, "ax": a.x, "ay": a.y,
            "h": h, "t_descent": float(run.t_ground), "v_impact": float(run.v_impact),
            "warnings": warn}


# -- process pool -----------------------------------------------------------------

_WORKER_CTX = None


def _worker_init(spec_json):
    global _WORKER_CTX
    _WORKER_CTX = Context(DispersionSpec.model_validate_json(spec_json))


def _worker_fly(args):
    d, idx = args
    return [fly_one(_WORKER_CTX, d, k) for k in range(len(d))], idx


def fly_all(ctx, d, workers=1, on_progress=None, phase="flying", pool=None):
    """Fly every sample in `d`, in order."""
    n = len(d)
    out = [None] * n
    if pool is None:
        for i in range(n):
            out[i] = fly_one(ctx, d, i)
            if on_progress and (i % 25 == 24 or i == n - 1):
                on_progress(phase, i + 1, n)
        return out
    chunk = max(10, n // (workers * 8) or 1)
    jobs = []
    for s in range(0, n, chunk):
        idx = np.arange(s, min(n, s + chunk))
        jobs.append((d.take(idx), idx))
    done = 0
    for res, idx in pool.map(_worker_fly, jobs):
        for r, k in zip(res, idx):
            out[k] = r
        done += len(idx)
        if on_progress:
            on_progress(phase, done, n)
    return out


# -- the run ------------------------------------------------------------------------

@dataclass
class DispersionResult:
    spec: DispersionSpec
    x: np.ndarray
    y: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    apogee_x: np.ndarray
    apogee_y: np.ndarray
    apogee_h: np.ndarray
    t_descent: np.ndarray
    v_impact: np.ndarray
    scenario: np.ndarray
    inputs: dict
    failures: list
    warnings: dict
    stats: dict
    sensitivity: list
    convergence: list
    wind: dict
    elapsed_s: float
    site: dict = field(default_factory=dict)

    @property
    def n_ok(self):
        return int(self.x.size)


def run_dispersion(spec: DispersionSpec, workers=1, on_progress=None, mp_context=None):
    """Run the whole thing. `workers` > 1 flies samples in processes.

    `mp_context` is passed to the process pool; the API passes "spawn" because
    it runs this inside a server thread, and forking a threaded process can
    copy a lock someone else holds. The CLI's default fork is fine.
    """
    t_start = time.time()
    ctx = Context(spec)
    rng = np.random.default_rng(spec.seed)
    d = draw(ctx, rng, spec.n)

    pool = None
    if workers and workers > 1:
        import multiprocessing
        ctx_mp = multiprocessing.get_context(mp_context) if mp_context else None
        pool = ProcessPoolExecutor(max_workers=workers, initializer=_worker_init,
                                   initargs=(spec.model_dump_json(),), mp_context=ctx_mp)
    try:
        res = fly_all(ctx, d, workers, on_progress, "flying", pool)
        ok = np.array([r["ok"] for r in res], bool)
        failures = [{"index": int(i), "message": r["message"]}
                    for i, r in enumerate(res) if not r["ok"]]
        warn = {}
        for r in res:
            for w in r.get("warnings", ()):
                warn[w] = warn.get(w, 0) + 1
        good = [r for r in res if r["ok"]]
        col = lambda k: np.array([r[k] for r in good], float)  # noqa: E731
        x, y = col("x"), col("y")
        lat, lon = S.to_latlon(x, y, FAR_LAT, FAR_LON)
        scen = d.scenario[ok]
        inputs = {k: v[ok] for k, v in d.scalars.items()}
        if ctx.members is not None:
            inputs["wind.member"] = d.member[ok].astype(float)

        stats = summarize(spec, x, y, scen)

        sens = []
        if spec.sensitivity and x.size >= 3:
            sens = sensitivity(ctx, spec, x, y, inputs, workers, on_progress, pool)
        conv = convergence(x, y, spec.containment[-1])
    finally:
        if pool is not None:
            pool.shutdown()

    u0, v0 = ctx.base.at(ctx.t0) if ctx.members is None else ctx.members.mean
    wind = {"members": spec.wind.members,"z_agl": ctx.z.tolist(), "u": u0.tolist(), "v": v0.tolist(),
            "sigma_speed": ctx.pert.s1.tolist(),
            "sigma_dir_deg": (np.degrees(ctx.pert.s2).tolist()
                              if spec.wind.uncertainty.mode == "speed_dir" else None),
            "mode": spec.wind.uncertainty.mode,
            "corr_length_m": spec.wind.uncertainty.corr_length_m,
            "sources": [{"label": s.label, "source": s.source,
                         "time_utc": s.time_utc.isoformat() if s.time_utc else None,
                         "weight": s.weight} for s in spec.wind.sources]}
    return DispersionResult(
        spec=spec, x=x, y=y, lat=lat, lon=lon,
        apogee_x=col("ax"), apogee_y=col("ay"), apogee_h=col("h"),
        t_descent=col("t_descent"), v_impact=col("v_impact"), scenario=scen,
        inputs=inputs, failures=failures, warnings=warn, stats=stats,
        sensitivity=sens, convergence=conv, wind=wind,
        elapsed_s=time.time() - t_start,
        site={"name": FAR_NAME, "lat": FAR_LAT, "lon": FAR_LON, "elev_m": FAR_ELEV_M})


def summarize(spec, x, y, scen):
    out = {"n": int(x.size)}
    if x.size == 0:
        return out
    out["mean"] = [float(x.mean()), float(y.mean())]
    out["median"] = [float(np.median(x)), float(np.median(y))]
    lat, lon = S.to_latlon(out["median"][0], out["median"][1], FAR_LAT, FAR_LON)
    out["median_latlon"] = [float(lat), float(lon)]
    r = np.hypot(x, y)
    out["distance_from_pad"] = {"median": float(np.median(r)),
                                "p95": float(np.quantile(r, 0.95)),
                                "max": float(r.max())}
    out.update(S.sigma_summary(x, y))
    out["ellipses"] = [S.ellipse(x, y, p) for p in spec.containment]
    out["hdr"] = S.hdr(x, y, spec.containment)
    out["grid"] = S.search_grid(x, y, spec.search_cell_m)
    out["grid_cell_m"] = spec.search_cell_m
    sc = []
    for i, s in enumerate(spec.scenarios):
        m = scen == i
        e = {"name": s.name, "kind": s.kind, "weight": s.weight, "n": int(m.sum())}
        if m.any():
            e["mean"] = [float(x[m].mean()), float(y[m].mean())]
            e.update(S.sigma_summary(x[m], y[m]))
            if m.sum() >= 3:
                e["ellipse"] = S.ellipse(x[m], y[m], spec.containment[-1])
        sc.append(e)
    out["scenarios"] = sc
    return out


def sensitivity(ctx, spec, x, y, inputs, workers, on_progress, pool):
    """One-at-a-time landing spread per input group, plus each scalar input's
    rank correlation with position along the full run's major axis."""
    axis = S.major_axis(x, y)
    along = x * axis[0] + y * axis[1]
    rho = {k: S.spearman(v, along) for k, v in inputs.items()}
    rows = []
    groups = sensitivity_groups(spec)
    for gi, (label, keys) in enumerate(groups):
        rng = np.random.default_rng([spec.seed, 1000 + gi])
        d = draw(ctx, rng, spec.n_sensitivity, only=keys)
        res = fly_all(ctx, d, workers, on_progress, "sensitivity: " + label, pool)
        ok = [r for r in res if r["ok"]]
        gx = np.array([r["x"] for r in ok], float)
        gy = np.array([r["y"] for r in ok], float)
        s = S.sigma_summary(gx, gy) if gx.size >= 2 else {"sigma_radial": 0.0,
                                                          "sigma_major": 0.0,
                                                          "sigma_minor": 0.0}
        rows.append({"group": label, "inputs": keys, "n": len(ok),
                     "failed": len(res) - len(ok), **s,
                     "spearman_major_axis": max((abs(rho[k]) for k in keys
                                                 if k in rho), default=None)})
    total = sum(r["sigma_radial"] ** 2 for r in rows)
    for r in rows:
        r["variance_share"] = (r["sigma_radial"] ** 2 / total) if total else 0.0
    rows.sort(key=lambda r: -r["sigma_radial"])
    return rows


def convergence(x, y, p):
    """The p-containment areas on growing prefixes of the samples. Converged
    when the last doubling moves them by a few percent."""
    out = []
    n = x.size
    k = n
    sizes = []
    while k >= 100 and len(sizes) < 5:
        sizes.append(k)
        k //= 2
    for k in sorted(sizes):
        e = S.ellipse(x[:k], y[:k], p)
        h = S.hdr(x[:k], y[:k], [p])
        out.append({"n": k, "ellipse_area_m2": e["area_m2"],
                    "hdr_area_m2": h["levels"][0]["area_m2"] if h["levels"] else None})
    return out


def default_workers():
    return max(1, (os.cpu_count() or 1) - 1)
