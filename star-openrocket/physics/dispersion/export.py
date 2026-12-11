"""What a dispersion run hands to people: CSV, KML and a markdown report,
plus the JSON the API serves. Stdlib only (KML is written by hand: it is a
small, stable XML dialect and a dependency for it would buy nothing).

KML colours are aabbggrr, not rrggbb.
"""

from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timezone
from xml.sax.saxutils import escape

import numpy as np

from physics.dispersion import stats as S
from physics.dispersion.run import DISPERSION_VERSION, scalar_inputs, wake_active

#: Per-scenario point colours (aabbggrr) and the contour colours by level.
_SCEN_COLOURS = ["ff2f6feb", "ff3cb371", "ff00a5ff", "ff7a3fbf", "ff808080"]
_LEVEL_COLOURS = ["ff00ffff", "ff00a5ff", "ff0000ff"]


def to_json(r, max_points=None):
    """The result as plain JSON for the API and the run record."""
    n = r.x.size
    idx = np.arange(n)
    if max_points is not None and n > max_points:
        idx = np.linspace(0, n - 1, max_points).astype(int)
    pts = lambda a: [float(v) for v in np.asarray(a)[idx]]  # noqa: E731
    stats = dict(r.stats)
    return {
        "version": DISPERSION_VERSION,
        "name": r.spec.name,
        "site": r.site,
        "n": r.spec.n,
        "n_ok": r.n_ok,
        "failures": r.failures[:20],
        "n_failed": len(r.failures),
        "warnings": r.warnings,
        "seed": r.spec.seed,
        "elapsed_s": r.elapsed_s,
        "samples": {
            "x": pts(r.x), "y": pts(r.y), "lat": pts(r.lat), "lon": pts(r.lon),
            "apogee_x": pts(r.apogee_x), "apogee_y": pts(r.apogee_y),
            "apogee_h": pts(r.apogee_h), "t_descent": pts(r.t_descent),
            "scenario": [int(v) for v in np.asarray(r.scenario)[idx]],
        },
        "stats": stats,
        "sensitivity": r.sensitivity,
        "convergence": r.convergence,
        "wind": r.wind,
        "inputs": [{"key": k, "describe": d.describe(), "source": d.source}
                   for k, d in scalar_inputs(r.spec).items()],
        "spec": r.spec.model_dump(mode="json"),
    }


def samples_csv(r):
    buf = io.StringIO()
    w = csv.writer(buf)
    keys = sorted(r.inputs)
    names = [s.name for s in r.spec.scenarios]
    w.writerow(["i", "scenario", "x_east_m", "y_north_m", "lat", "lon",
                "apogee_x_m", "apogee_y_m", "apogee_m", "descent_s",
                "impact_mps"] + keys)
    for i in range(r.x.size):
        w.writerow([i, names[int(r.scenario[i])], "%.1f" % r.x[i], "%.1f" % r.y[i],
                    "%.7f" % r.lat[i], "%.7f" % r.lon[i], "%.1f" % r.apogee_x[i],
                    "%.1f" % r.apogee_y[i], "%.1f" % r.apogee_h[i],
                    "%.1f" % r.t_descent[i], "%.2f" % r.v_impact[i]]
                   + ["%.6g" % r.inputs[k][i] for k in keys])
    return buf.getvalue()


def grid_csv(r):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["rank", "p", "cumulative", "center_lat", "center_lon",
                "x0_m", "y0_m", "x1_m", "y1_m"])
    for c in r.stats.get("grid", []):
        lat, lon = S.to_latlon(0.5 * (c["x0"] + c["x1"]), 0.5 * (c["y0"] + c["y1"]),
                               r.site["lat"], r.site["lon"])
        w.writerow([c["rank"], "%.5f" % c["p"], "%.5f" % c["cum"],
                    "%.7f" % lat, "%.7f" % lon, c["x0"], c["y0"], c["x1"], c["y1"]])
    return buf.getvalue()


# -- KML -------------------------------------------------------------------------

def _coords(r, pts, close=True):
    p = np.asarray(pts, float)
    if p.size == 0:
        return ""
    if close and (p[0] != p[-1]).any():
        p = np.vstack([p, p[:1]])
    lat, lon = S.to_latlon(p[:, 0], p[:, 1], r.site["lat"], r.site["lon"])
    return " ".join("%.7f,%.7f,0" % (b, a) for a, b in zip(lat, lon))


def _style(sid, line=None, poly=None, icon=None, scale=0.4, width=2):
    s = ['<Style id="%s">' % sid]
    if icon:
        s.append('<IconStyle><color>%s</color><scale>%g</scale><Icon><href>'
                 'http://maps.google.com/mapfiles/kml/shapes/shaded_dot.png'
                 '</href></Icon></IconStyle><LabelStyle><scale>0</scale></LabelStyle>'
                 % (icon, scale))
    if line:
        s.append("<LineStyle><color>%s</color><width>%d</width></LineStyle>" % (line, width))
    s.append("<PolyStyle><color>%s</color>%s</PolyStyle>"
             % (poly or "00000000", "" if poly else "<fill>0</fill>"))
    s.append("</Style>")
    return "".join(s)


def kml(r, max_points=3000, grid_cover=0.95):
    """One KML: pad, median, HDR contours, ellipses, scenario clouds and the
    search grid down to `grid_cover` probability."""
    st = r.stats
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           "<name>%s</name>" % escape(r.spec.name),
           "<description>%s</description>" % escape(
               "Monte Carlo landing dispersion, %d samples, seed %d. Generated %s."
               % (r.n_ok, r.spec.seed, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")))]
    for i, c in enumerate(_SCEN_COLOURS):
        out.append(_style("pt%d" % i, icon=c))
    for i, c in enumerate(_LEVEL_COLOURS):
        out.append(_style("lv%d" % i, line=c, width=3))
    out.append(_style("ell", line="ffffffff", width=1))
    out.append(_style("pad", icon="ff0000ff", scale=1.2))
    out.append(_style("med", icon="ffffffff", scale=1.0))

    def place(name, style, geom, desc=""):
        out.append("<Placemark><name>%s</name>%s<styleUrl>#%s</styleUrl>%s</Placemark>"
                   % (escape(name), "<description>%s</description>" % escape(desc) if desc else "",
                      style, geom))

    def point(lat, lon):
        return "<Point><coordinates>%.7f,%.7f,0</coordinates></Point>" % (lon, lat)

    place("Pad: %s" % r.site["name"], "pad", point(r.site["lat"], r.site["lon"]))
    if "median_latlon" in st:
        place("Median landing", "med", point(*st["median_latlon"]),
              "%.0f m from the pad" % st["distance_from_pad"]["median"])

    out.append("<Folder><name>Highest-density areas</name>")
    for i, lv in enumerate(st.get("hdr", {}).get("levels", [])):
        for k, c in enumerate(lv["contours"]):
            place("%d%% area" % round(100 * lv["p"]), "lv%d" % min(i, 2),
                  "<LineString><tessellate>1</tessellate><coordinates>%s</coordinates>"
                  "</LineString>" % _coords(r, c),
                  "%.2f km^2" % (lv["area_m2"] / 1e6))
    out.append("</Folder><Folder><name>Containment ellipses</name><visibility>0</visibility>")
    for e in st.get("ellipses", []):
        place("%d%% ellipse" % round(100 * e["p"]), "ell",
              "<LineString><coordinates>%s</coordinates></LineString>" % _coords(r, e["polygon"]))
    out.append("</Folder>")

    out.append("<Folder><name>Search grid (%g m cells, to %d%%)</name>"
               % (st.get("grid_cell_m", 0), round(100 * grid_cover)))
    cells = [c for c in st.get("grid", []) if c["cum"] - c["p"] < grid_cover]
    pmax = max((c["p"] for c in cells), default=1.0)
    for c in cells:
        a = int(60 + 160 * c["p"] / pmax)
        colour = "%02x0000ff" % a
        sq = [[c["x0"], c["y0"]], [c["x1"], c["y0"]], [c["x1"], c["y1"]], [c["x0"], c["y1"]]]
        out.append("<Placemark><name>#%d</name><description>%s</description><Style>"
                   "<LineStyle><width>0</width></LineStyle><PolyStyle><color>%s</color>"
                   "</PolyStyle></Style><Polygon><outerBoundaryIs><LinearRing><coordinates>"
                   "%s</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>"
                   % (c["rank"], escape("p = %.2f%%, cumulative %.1f%%" % (100 * c["p"], 100 * c["cum"])),
                      colour, _coords(r, sq)))
    out.append("</Folder>")

    names = [s.name for s in r.spec.scenarios]
    idx = np.arange(r.x.size)
    if r.x.size > max_points:
        idx = np.linspace(0, r.x.size - 1, max_points).astype(int)
    for si, nm in enumerate(names):
        sel = [i for i in idx if int(r.scenario[i]) == si]
        if not sel:
            continue
        out.append("<Folder><name>Samples: %s</name>" % escape(nm))
        for i in sel:
            out.append("<Placemark><styleUrl>#pt%d</styleUrl>%s</Placemark>"
                       % (si % len(_SCEN_COLOURS), point(r.lat[i], r.lon[i])))
        out.append("</Folder>")
    out.append("</Document></kml>")
    return "\n".join(out)


# -- Google My Maps ------------------------------------------------------------------
#
# My Maps imports at most 2,000 features per layer, and the full KML above carries
# every sample and grid cell (~3,200 features for a 2,000-sample run). These are the
# small version: the highest-density areas as filled polygons, the most likely spot
# and the pad. Landings go in as a second layer from landing_points.csv (it has
# lat/lon columns) if wanted.

#: My Maps' per-layer import limit.
MYMAPS_MAX_FEATURES = 2000

#: Per level: line (aabbggrr), fill, and what to do with it. 50 % red, 80 % orange,
#: 95 % yellow -- the order a search walks them.
_MYMAPS_LEVELS = {50: ("ff2b2bd6", "662b2bd6", "Search first"),
                  80: ("ff1a8cf2", "441a8cf2", "Search second"),
                  95: ("ff19d6f2", "2219d6f2", "Search last")}


def as_dict(r):
    """A result as the JSON dict (`to_json`, every sample); a dict passes through.
    The My Maps and map builders take either, so a tool can feed them a saved
    result.json."""
    return r if isinstance(r, dict) else to_json(r)


def nominal_index(d):
    """The nominal scenario's index: the first of kind "nominal", else the
    heaviest."""
    sc = d["stats"].get("scenarios", [])
    for i, s in enumerate(sc):
        if s.get("kind") == "nominal":
            return i
    return max(range(len(sc)), key=lambda i: sc[i].get("weight", 0.0)) if sc else 0


def most_likely(d):
    """(lat, lon, x, y) of the most likely spot: the median landing of the
    nominal scenario (the whole cloud's when no sample flew it). None with no
    samples."""
    smp = d["samples"]
    x = np.asarray(smp["x"], float)
    y = np.asarray(smp["y"], float)
    if x.size == 0:
        return None
    m = np.asarray(smp["scenario"]) == nominal_index(d)
    if not m.any():
        m = np.ones(x.size, bool)
    mx, my = float(np.median(x[m])), float(np.median(y[m]))
    lat, lon = S.to_latlon(mx, my, d["site"]["lat"], d["site"]["lon"])
    return float(lat), float(lon), mx, my


def mymaps_areas(d):
    """[(p_percent, part, n_parts, area_m2, ring)] for each density contour,
    widest level first; ring is [(lon, lat), ...] closed. Contours too short to
    be a polygon are dropped, and past the feature limit the smallest parts go."""
    site = d["site"]
    out = []
    for lv in sorted(d["stats"].get("hdr", {}).get("levels", []), key=lambda l: -l["p"]):
        cs = [c for c in lv["contours"] if len(c) >= 3]
        for k, c in enumerate(cs):
            p = np.asarray(c, float)
            lat, lon = S.to_latlon(p[:, 0], p[:, 1], site["lat"], site["lon"])
            ring = [(float(a), float(b)) for a, b in zip(lon, lat)]
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            out.append((int(round(100 * lv["p"])), k + 1, len(cs), lv["area_m2"], ring,
                        S.polygon_area(c)))
    room = MYMAPS_MAX_FEATURES - 2                  # the pad and the most likely spot
    if len(out) > room:
        keep = set(sorted(range(len(out)), key=lambda i: -out[i][5])[:room])
        out = [a for i, a in enumerate(out) if i in keep]
    return [a[:5] for a in out]


def _area_text(pc, part, n_parts, area_m2):
    what = _MYMAPS_LEVELS.get(pc, ("", "", "Search area"))[2]
    name = "%d %% area" % pc + (" (part %d of %d)" % (part, n_parts) if n_parts > 1 else "")
    desc = "%s. Holds %d %% of the simulated landings; %.2f km2 in all." % (
        what, pc, area_m2 / 1e6)
    return name, desc


def mymaps_kml(r):
    """KML for a Google My Maps import: search areas, most likely spot, pad."""
    d = as_dict(r)
    site = d["site"]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           "<name>%s - search areas</name>" % escape(d.get("name") or "Dispersion")]
    for pc, (line, fill, _) in _MYMAPS_LEVELS.items():
        out.append('<Style id="a%d"><LineStyle><color>%s</color><width>3</width></LineStyle>'
                   "<PolyStyle><color>%s</color></PolyStyle></Style>" % (pc, line, fill))
    out.append('<Style id="aother"><LineStyle><color>ffffffff</color><width>2</width>'
               "</LineStyle><PolyStyle><color>22ffffff</color></PolyStyle></Style>")
    for pc, part, n_parts, area, ring in mymaps_areas(d):
        name, desc = _area_text(pc, part, n_parts, area)
        out.append("<Placemark><name>%s</name><description>%s</description>"
                   "<styleUrl>#%s</styleUrl><Polygon><outerBoundaryIs><LinearRing>"
                   "<coordinates>%s</coordinates></LinearRing></outerBoundaryIs></Polygon>"
                   "</Placemark>" % (escape(name), escape(desc),
                                     "a%d" % pc if pc in _MYMAPS_LEVELS else "aother",
                                     " ".join("%.7f,%.7f,0" % q for q in ring)))
    ml = most_likely(d)
    if ml:
        out.append("<Placemark><name>Most likely spot</name><description>%s</description>"
                   "<Point><coordinates>%.7f,%.7f,0</coordinates></Point></Placemark>"
                   % (escape(_ml_text(d, ml)), ml[1], ml[0]))
    out.append("<Placemark><name>Pad</name><description>%s</description>"
               "<Point><coordinates>%.7f,%.7f,0</coordinates></Point></Placemark>"
               % (escape(site["name"]), site["lon"], site["lat"]))
    out.append("</Document></kml>")
    return "\n".join(out) + "\n"


def _ml_text(d, ml):
    sc = d["stats"].get("scenarios", [])
    i = nominal_index(d)
    nm = sc[i]["name"] if i < len(sc) else "nominal"
    return "Median landing of the %s scenario: %.5f, %.5f" % (nm, ml[0], ml[1])


def mymaps_kmz(r):
    """The same KML zipped as doc.kml (what My Maps and Google Earth expect)."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", mymaps_kml(r))
    return buf.getvalue()


def mymaps_areas_csv(r):
    """The same features as a WKT CSV (columns WKT, Name, Description), the
    other format My Maps imports."""
    d = as_dict(r)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["WKT", "Name", "Description"])
    for pc, part, n_parts, area, ring in mymaps_areas(d):
        name, desc = _area_text(pc, part, n_parts, area)
        w.writerow(["POLYGON ((%s))" % ", ".join("%.7f %.7f" % q for q in ring), name, desc])
    ml = most_likely(d)
    if ml:
        w.writerow(["POINT (%.7f %.7f)" % (ml[1], ml[0]), "Most likely spot", _ml_text(d, ml)])
    w.writerow(["POINT (%.7f %.7f)" % (d["site"]["lon"], d["site"]["lat"]), "Pad",
                d["site"]["name"]])
    return buf.getvalue()


# -- report ------------------------------------------------------------------------

def _m(v):
    return "%.0f m" % v


def report(r, extra=None):
    """Markdown: inputs and their sources, where it lands, what drives it."""
    st = r.stats
    sp = r.spec
    L = ["# %s" % sp.name, "",
         "Monte Carlo landing dispersion. %d of %d samples landed (%d failed), "
         "seed %d, %.0f s. Dispersion code version %d."
         % (r.n_ok, sp.n, len(r.failures), sp.seed, r.elapsed_s, DISPERSION_VERSION), ""]
    if extra:
        L += extra + [""]
    if r.n_ok == 0:
        L += ["**No sample landed.** First failure: %s" % (r.failures[0]["message"] if r.failures else "?")]
        return "\n".join(L)
    med = st["median_latlon"]
    L += ["## Where it lands", "",
          "- Median landing: **%.6f, %.6f**, %s from the pad (%s)." % (
              med[0], med[1], _m(st["distance_from_pad"]["median"]), r.site["name"]),
          "- Spread (1 sigma): %s along the major axis, %s across it; %s radial." % (
              _m(st["sigma_major"]), _m(st["sigma_minor"]), _m(st["sigma_radial"])),
          "- 95%% of samples land within %s of the pad; the farthest %s." % (
              _m(st["distance_from_pad"]["p95"]), _m(st["distance_from_pad"]["max"])),
          "",
          "| Probability | Highest-density area | Containment ellipse |",
          "| --- | --- | --- |"]
    hd = {round(l["p"], 4): l for l in st["hdr"].get("levels", [])}
    for e in st["ellipses"]:
        h = hd.get(round(e["p"], 4))
        L.append("| %d %% | %s | %.2f km² (%s × %s) |" % (
            round(100 * e["p"]),
            "%.2f km²" % (h["area_m2"] / 1e6) if h else "n/a",
            e["area_m2"] / 1e6, _m(e["semi_major"]), _m(e["semi_minor"])))
    if st["hdr"].get("note"):
        L += ["", "Density contour: %s." % st["hdr"]["note"]]
    g = st.get("grid", [])
    if g:
        n50 = next((c["rank"] for c in g if c["cum"] >= 0.5), len(g))
        n90 = next((c["rank"] for c in g if c["cum"] >= 0.9), len(g))
        L += ["", "Search grid of %g m cells: the best %d cells hold 50 %% of the "
              "probability, %d cells hold 90 %%. Search them in rank order "
              "(grid CSV / KML)." % (st["grid_cell_m"], n50, n90)]

    L += ["", "## Scenarios", "", "| Scenario | Weight | Samples | Mean landing (E, N) | 1σ radial |",
          "| --- | --- | --- | --- | --- |"]
    for s in st["scenarios"]:
        if s["n"]:
            L.append("| %s | %.2f | %d | %s, %s | %s |" % (
                s["name"], s["weight"], s["n"], _m(s["mean"][0]), _m(s["mean"][1]),
                _m(s["sigma_radial"])))
        else:
            L.append("| %s | %.2f | 0 | – | – |" % (s["name"], s["weight"]))

    if r.sensitivity:
        L += ["", "## What drives the spread", "",
              "Each row re-flies %d samples with only that input varying (the "
              "rest at nominal, nominal scenario). Shares are of the sum of "
              "those variances; interactions are not counted." % sp.n_sensitivity, "",
              "| Input | 1σ radial | Share | Rank corr. with major axis |",
              "| --- | --- | --- | --- |"]
        for row in r.sensitivity:
            rc = row.get("spearman_major_axis")
            L.append("| %s | %s | %d %% | %s |" % (
                row["group"], _m(row["sigma_radial"]), round(100 * row["variance_share"]),
                "–" if rc is None else "%.2f" % rc))

    if r.convergence:
        L += ["", "## Convergence", "", "| Samples | %d %% ellipse | %d %% density area |"
              % (round(100 * sp.containment[-1]), round(100 * sp.containment[-1])),
              "| --- | --- | --- |"]
        for c in r.convergence:
            L.append("| %d | %.2f km² | %s |" % (c["n"], c["ellipse_area_m2"] / 1e6,
                     "–" if c["hdr_area_m2"] is None else "%.2f km²" % (c["hdr_area_m2"] / 1e6)))
        if len(r.convergence) >= 2:
            a, b = r.convergence[-2]["ellipse_area_m2"], r.convergence[-1]["ellipse_area_m2"]
            if a:
                L += ["", "Last doubling moved the ellipse area by %.1f %%." % (100 * abs(b - a) / a)]

    L += ["", "## Inputs and their sources", "", "| Input | Distribution and source |",
          "| --- | --- |"]
    for k, d in scalar_inputs(sp).items():
        L.append("| %s | %s |" % (k, d.describe().replace("|", "/")))
    u = sp.wind.uncertainty
    L.append("| wind error | %s: speed %s m/s, direction %s°, correlated over %g m (%s) |" % (
        u.mode, _sig(u.sigma_speed), _sig(u.sigma_dir_deg) if u.mode == "speed_dir" else "–",
        u.corr_length_m, u.source))
    for s in sp.wind.sources:
        L.append("| wind source: %s | %s%s, weight %g |" % (
            s.label, s.source, ", " + s.time_utc.isoformat() if s.time_utc else "", s.weight))
    for s in sp.scenarios:
        L.append("| scenario: %s | %s, weight %g (%s) |" % (s.name, s.kind, s.weight, s.source))
    if wake_active(sp):
        L.append("| wake between canopies | model `%s` (physics/dispersion/wake.py); on the line: %s |" % (
            sp.wake.model, ", ".join("%s at %g m" % (p.name, p.line_position_m)
                                     for p in sorted(sp.parachutes, key=lambda p: p.line_position_m or 0)
                                     if p.line_position_m is not None)))

    if r.warnings:
        L += ["", "## Warnings", ""] + ["- %s (%d samples)" % (w, c) for w, c in r.warnings.items()]
    if r.failures:
        L += ["", "## Failed samples", "", "%d samples did not land; first: %s"
              % (len(r.failures), r.failures[0]["message"])]
    L += ["", "## Assumptions", "",
          "- Ascent: %s." % ("the arc surrogate (vacuum arc to the sampled apogee, plus "
                             "weathercocking and wind advection) -- first-order; see "
                             "physics/dispersion/ascent.py" if sp.ascent.model == "arc"
                             else "RocketPy 6-DOF per sample"),
          "- Descent: the coupled point-mass descent of physics/solver.py, %s airframe drag."
          % sp.airframe,
          "- Launch site fixed at %s (physics/site.py)." % r.site["name"],
          "- Placeholders are marked 'default placeholder' in their source above."]
    return "\n".join(L) + "\n"


def _sig(s):
    if isinstance(s, (int, float)):
        return "%g" % s
    vals = [v for _, v in s]
    return "%g-%g (by height)" % (min(vals), max(vals))


def write_all(r, out_dir, extra_report=None):
    """Every file into `out_dir`. Returns the paths written."""
    import json
    import os
    os.makedirs(out_dir, exist_ok=True)
    files = {
        "landing_points.csv": samples_csv(r),
        "search_grid.csv": grid_csv(r),
        "dispersion.kml": kml(r),
        "report.md": report(r, extra_report),
        "result.json": json.dumps(to_json(r), indent=1),
    }
    paths = []
    for name, text in files.items():
        p = os.path.join(out_dir, name)
        with open(p, "w") as f:
            f.write(text)
        paths.append(p)
    return paths


def km2(m2):
    return m2 / 1e6 if m2 is not None and not math.isnan(m2) else float("nan")
