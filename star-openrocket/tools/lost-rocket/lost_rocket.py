#!/usr/bin/env python3
"""Where did it land? Phase 0 of docs/MONTE-CARLO-DISPERSION-PLAN.md.

    python3 tools/lost-rocket/lost_rocket.py tools/lost-rocket/example.yaml -o out/

Reads a YAML (or JSON) description of the flight -- what is known, and how
well -- fetches that day's winds, runs the Monte Carlo and writes:

    report.md            inputs and sources, landing areas, what drives the spread
    dispersion.kml       open in Google Earth: contours, ellipses, search grid, samples
    search_grid.csv      100 m cells ranked by probability: search in this order
    landing_points.csv   every sample, with its inputs
    result.json          everything, machine-readable
    spec.json            the resolved dispersion spec (re-run it with --spec)

The input is a DispersionSpec (physics/dispersion/spec.py) except for two
recipes that this tool resolves first:

    vehicle.propellant_kg   subtracted from vehicle.mass when the rocket was
                            weighed with its motor loaded
    wind                    {sources: [auto | hrrr | era5 | igra | climatology |
                            file:<path>], surface_station: MHV, uncertainty: auto | {...}}

`auto` tries HRRR (2014-07-30 on), then ERA5 (needs a CDS key), plus any
Edwards / China Lake sounding within `igra_window_h`, and anchors the lowest
300 m to the surface station. With none of those, the month's climatology.
Everything it tried and why it was or was not used goes in the report.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, APP)

from physics.dispersion import DispersionSpec, run_dispersion  # noqa: E402
from physics.dispersion.export import write_all  # noqa: E402
from physics.dispersion.run import _top_apogee, default_workers  # noqa: E402
from physics.dispersion.spec import WindSource, WindUncertainty  # noqa: E402
from physics.site import FAR_ELEV_M  # noqa: E402


def load(path):
    with open(path) as f:
        text = f.read()
    if path.endswith((".yaml", ".yml")):
        import yaml
        return yaml.safe_load(text)
    return json.loads(text)


def _parse_time(v):
    if v is None or isinstance(v, datetime):
        return v.astimezone(timezone.utc) if isinstance(v, datetime) else None
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc)


def resolve_mass(doc, notes):
    veh = doc["vehicle"]
    prop = veh.pop("propellant_kg", None)
    if prop:
        m = veh["mass"]
        for k in ("mean", "value", "low", "high"):
            if m.get(k) is not None:
                m[k] = m[k] - prop
        m["source"] = "%s, less %g kg propellant (weighed loaded)" % (m["source"], prop)
        notes.append("Descent mass: the recorded mass less %g kg of propellant." % prop)


def resolve_wind(doc, notes, fetch=True):
    """Turn the wind recipe into resolved sources + uncertainty."""
    w = doc.get("wind") or {}
    if "sources" in w and w["sources"] and isinstance(w["sources"][0], dict):
        return  # already resolved
    when = _parse_time(doc.get("launch_time_utc"))
    wanted = w.get("sources") or ["auto"]
    station = w.get("surface_station", "MHV")
    window = float(w.get("igra_window_h", 6.0))
    unc = w.get("uncertainty", "auto")
    top = _top_apogee(DispersionSpec.model_validate(_with_dummy_wind(doc))) + 1500.0 + FAR_ELEV_M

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
    if when is None and any(s != "climatology" and not s.startswith("file:") for s in wanted):
        raise SystemExit("wind sources other than climatology need launch_time_utc")
    if fetch and (auto or "hrrr" in wanted):
        from physics.winds import hrrr
        attempt("HRRR", lambda: hrrr.bracketing(when, top))
    have_model = any(s.label.startswith("HRRR") for s in sources)
    if fetch and ("era5" in wanted or (auto and not have_model)):
        from physics.winds import era5
        attempt("ERA5", lambda: era5.analysis(when, top))
    if fetch and (auto or "igra" in wanted):
        from physics.winds import igra
        attempt("IGRA soundings within %g h" % window,
                lambda: igra.soundings_near(when, window_h=window))
    for s in wanted:
        if s.startswith("file:"):
            path = s[5:]
            attempt("file %s" % path, lambda p=path: [WindSource.model_validate(x)
                                                     for x in _as_list(load(p))])

    clim_unc = None
    if not sources or "climatology" in wanted:
        from physics.winds import climatology
        month = (when or datetime.now(timezone.utc)).month
        src, clim_unc = climatology.monthly(month)
        sources.append(src)
        tried.append("climatology: used month %d (no day-of source)" % month
                     if len(sources) == 1 else "climatology: used month %d" % month)

    if fetch and station and when is not None and not (len(sources) == 1 and clim_unc):
        from physics.winds import metar
        try:
            sw = metar.surface_wind(station, when)
            if sw is None:
                tried.append("surface %s: no observation within 30 min" % station)
            else:
                anchored = []
                for s in sources:
                    if s.label.startswith(("HRRR", "ERA5")):
                        s = metar.anchor(s, sw[0], sw[1], FAR_ELEV_M,
                                         label="K%s (%d obs, %.1f m/s)" % (
                                             station, sw[2], math.hypot(sw[0], sw[1])))
                    anchored.append(s)
                sources = anchored
                tried.append("surface K%s: %.1f m/s from %03.0f, anchors the lowest 300 m"
                             % (station, math.hypot(sw[0], sw[1]),
                                (math.degrees(math.atan2(-sw[0], -sw[1]))) % 360))
        except Exception as exc:  # noqa: BLE001
            tried.append("surface %s: not used (%s)" % (station, exc))

    if unc == "auto":
        if clim_unc is not None and len(sources) == 1:
            u = clim_unc
        else:
            from physics.winds.uncertainty import from_sources
            same_time = _nearest_group(sources, when)
            u = from_sources(same_time, FAR_ELEV_M, top - FAR_ELEV_M)
    else:
        u = WindUncertainty.model_validate(unc)
    doc["wind"] = {"sources": [s.model_dump(mode="json") for s in sources],
                   "uncertainty": u.model_dump(mode="json")}
    notes.append("Wind sources tried:")
    notes.extend("  - " + t for t in tried)


def _nearest_group(sources, when):
    """The sources nearest the launch time, one per kind, for sizing the
    error from their disagreement."""
    if when is None:
        return sources
    best = {}
    for s in sources:
        kind = s.label.split()[0] + (s.label.split()[1] if s.label.startswith("IGRA") else "")
        dt = abs((s.time_utc - when).total_seconds()) if s.time_utc else 1e12
        if kind not in best or dt < best[kind][0]:
            best[kind] = (dt, s)
    return [s for _, s in best.values()]


def _as_list(x):
    return x if isinstance(x, list) else [x]


def _with_dummy_wind(doc):
    d = dict(doc)
    d["wind"] = {"sources": [{"label": "x", "source": "x", "heights_msl": [0], "u": [0], "v": [0]}]}
    d.pop("launch_time_offset_min", None)
    return d


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", help="YAML/JSON flight description")
    ap.add_argument("-o", "--out", default="lost-rocket-out")
    ap.add_argument("--spec", action="store_true",
                    help="input is an already-resolved spec.json (no fetching)")
    ap.add_argument("--no-fetch", action="store_true",
                    help="do not fetch winds; use climatology / files only")
    ap.add_argument("-n", type=int, help="override the sample count")
    ap.add_argument("--workers", type=int, default=default_workers())
    a = ap.parse_args(argv)

    doc = load(a.input)
    notes = []
    if not a.spec:
        resolve_mass(doc, notes)
        sig = doc.pop("launch_time_sigma_min", None)
        if sig:
            doc["launch_time_offset_min"] = {"dist": "normal", "mean": 0, "sd": sig,
                                             "unit": "min", "source": "launch log / memory"}
        resolve_wind(doc, notes, fetch=not a.no_fetch)
        if doc.get("launch_time_offset_min") and not any(
                s.get("time_utc") for s in doc["wind"]["sources"]):
            doc.pop("launch_time_offset_min")
            notes.append("Launch-time uncertainty dropped: no timed wind source.")
    if a.n:
        doc["n"] = a.n
    spec = DispersionSpec.model_validate(doc)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "spec.json"), "w") as f:
        f.write(spec.model_dump_json(indent=1))

    def progress(phase, done, total):
        if done == total:
            print("%-40s %5d done" % (phase[:40], total), file=sys.stderr)

    r = run_dispersion(spec, workers=a.workers, on_progress=progress)
    paths = write_all(r, a.out, extra_report=notes)
    st = r.stats
    if r.n_ok:
        print("median landing %.6f, %.6f  (%.0f m from the pad)" % (
            st["median_latlon"][0], st["median_latlon"][1], st["distance_from_pad"]["median"]))
    for p in paths:
        print("wrote", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
