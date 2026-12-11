"""One call from "a launch time" to resolved wind sources and an error size.

Shared by tools/lost-rocket and POST /api/winds/historical, so the two cannot
choose sources differently. Every source tried, and why it was or was not
used, is returned as a line for the report.

    auto  HRRR (2014-07-30 on) else ERA5 (needs a CDS key), plus any
          Edwards / China Lake sounding within `igra_window_h`; the lowest
          300 m anchored to the surface station; with none of those, the
          month's climatology.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from physics.dispersion.spec import WindSource
from physics.site import FAR_ELEV_M

KNOWN = ("auto", "hrrr", "era5", "igra", "climatology")


def resolve(when, top_msl, wanted=("auto",), surface_station="MHV",
            igra_window_h=6.0, files=()):
    """Returns (sources, uncertainty, tried)."""
    if when is not None:
        when = when.astimezone(timezone.utc)
    wanted = list(wanted) or ["auto"]
    bad = [w for w in wanted if w not in KNOWN]
    if bad:
        raise ValueError("unknown wind source(s) %s; known: %s" % (bad, ", ".join(KNOWN)))
    if when is None and any(w != "climatology" for w in wanted) and not files:
        raise ValueError("wind sources other than climatology need a launch time")

    sources, tried = [], []

    def attempt(name, fn):
        try:
            got = fn()
            got = got if isinstance(got, list) else [got]
            if got:
                sources.extend(got)
                tried.append("%s: used %s" % (name, ", ".join(s.label for s in got)))
            else:
                tried.append("%s: nothing for this time" % name)
        except Exception as exc:  # noqa: BLE001 -- every reason goes in the report
            tried.append("%s: not used (%s: %s)" % (name, type(exc).__name__, exc))

    auto = "auto" in wanted
    if when is not None and (auto or "hrrr" in wanted):
        from physics.winds import hrrr
        attempt("HRRR", lambda: hrrr.bracketing(when, top_msl))
    have_model = any(s.label.startswith("HRRR") for s in sources)
    if when is not None and ("era5" in wanted or (auto and not have_model)):
        from physics.winds import era5
        attempt("ERA5", lambda: era5.analysis(when, top_msl))
    if when is not None and (auto or "igra" in wanted):
        from physics.winds import igra
        attempt("IGRA soundings within %g h" % igra_window_h,
                lambda: igra.soundings_near(when, window_h=igra_window_h))
    for label, got in files:
        sources.extend(got)
        tried.append("%s: used %d profile(s)" % (label, len(got)))

    clim_unc = None
    if not sources or "climatology" in wanted:
        from physics.winds import climatology
        month = (when or datetime.now(timezone.utc)).month
        src, clim_unc = climatology.monthly(month)
        only = not sources
        sources.append(src)
        tried.append("climatology: used month %d%s" % (month, " (no day-of source)" if only else ""))

    if surface_station and when is not None and not (len(sources) == 1 and clim_unc):
        from physics.winds import metar
        try:
            sw = metar.surface_wind(surface_station, when)
            if sw is None:
                tried.append("surface K%s: no observation within 30 min" % surface_station)
            else:
                lab = "K%s (%d obs, %.1f m/s)" % (surface_station, sw[2], math.hypot(sw[0], sw[1]))
                sources = [metar.anchor(s, sw[0], sw[1], FAR_ELEV_M, label=lab)
                           if s.label.startswith(("HRRR", "ERA5")) else s for s in sources]
                tried.append("surface K%s: %.1f m/s from %03.0f, anchors the lowest 300 m of "
                             "the model profiles" % (surface_station, math.hypot(sw[0], sw[1]),
                                                     math.degrees(math.atan2(-sw[0], -sw[1])) % 360))
        except Exception as exc:  # noqa: BLE001
            tried.append("surface K%s: not used (%s)" % (surface_station, exc))

    if clim_unc is not None and len(sources) == 1:
        unc = clim_unc
    else:
        from physics.winds.uncertainty import from_sources
        unc = from_sources(nearest_group(sources, when), FAR_ELEV_M, top_msl - FAR_ELEV_M)
    return sources, unc, tried


def nearest_group(sources, when):
    """One source per kind (HRRR, ERA5, each sounding station), the one
    nearest the launch time: the set whose disagreement sizes the error."""
    if when is None:
        return sources
    best = {}
    for s in sources:
        parts = s.label.split()
        kind = parts[0] + (parts[1] if parts[0] == "IGRA" and len(parts) > 1 else "")
        dt = abs((s.time_utc - when).total_seconds()) if s.time_utc else 1e12
        if kind not in best or dt < best[kind][0]:
            best[kind] = (dt, s)
    return [s for _, s in best.values()]


def load_files(paths, loader):
    out = []
    for p in paths:
        x = loader(p)
        out.append(("file %s" % p, [WindSource.model_validate(v)
                                    for v in (x if isinstance(x, list) else [x])]))
    return out
