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
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, APP)

from physics.dispersion import DispersionSpec, run_dispersion  # noqa: E402
from physics.dispersion.export import write_all  # noqa: E402
from physics.dispersion.run import _top_apogee, default_workers  # noqa: E402
from physics.dispersion.spec import WindUncertainty  # noqa: E402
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
    """Turn the wind recipe into resolved sources + uncertainty
    (physics.winds.resolve; the API uses the same function)."""
    from physics.winds.resolve import load_files, resolve

    w = doc.get("wind") or {}
    if w.get("sources") and isinstance(w["sources"][0], dict):
        return  # already resolved
    when = _parse_time(doc.get("launch_time_utc"))
    wanted = [s for s in (w.get("sources") or ["auto"]) if not s.startswith("file:")]
    files = load_files([s[5:] for s in (w.get("sources") or []) if s.startswith("file:")], load)
    if not fetch:
        wanted = ["climatology"]
    top = _top_apogee(DispersionSpec.model_validate(_with_dummy_wind(doc))) + 1500.0 + FAR_ELEV_M
    sources, unc, tried = resolve(when if fetch else None, top, wanted or ["auto"],
                                  w.get("surface_station", "MHV"),
                                  float(w.get("igra_window_h", 6.0)), files)
    if w.get("uncertainty", "auto") != "auto":
        unc = WindUncertainty.model_validate(w["uncertainty"])
    doc["wind"] = {"sources": [s.model_dump(mode="json") for s in sources],
                   "uncertainty": unc.model_dump(mode="json")}
    notes.append("Wind sources tried:")
    notes.extend("  - " + t for t in tried)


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
