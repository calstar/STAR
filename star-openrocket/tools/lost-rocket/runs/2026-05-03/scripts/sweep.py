import json, math, sys, time
sys.path.insert(0, '/home/user/STAR/star-openrocket')
import numpy as np
from physics.dispersion import DispersionSpec, run_dispersion

W = json.load(open('/tmp/claude-0/s/433577474348/scratchpad/may3/winds.json'))
FT2 = 0.09290304
# Fruity Chutes Iris Ultra (pull-down apex), physics/data/parachutes.csv, re-scraped 2026-12-05 unchanged
CANOPIES = {"IFC-60": (19.0267 * FT2, 60 * 0.0254), "IFC-48": (12.1771 * FT2, 48 * 0.0254)}
SRC_CD = "Fruity Chutes calculator: Cd 2.2 on projected area (scraped, physics/data/parachutes.csv); +-5 % maker's-figure spread"

def spec(mass_kg, heading, n=600, sens=False, name="may3"):
    paras = [{"name": k, "area": a, "D0": d, "cd": {"dist": "uniform", "low": 2.2 * 0.95, "high": 2.2 * 1.05, "source": SRC_CD}}
             for k, (a, d) in CANOPIES.items()]
    return DispersionSpec.model_validate({
        "name": name, "launch_time_utc": "2026-05-03T19:58:00Z",
        "vehicle": {"mass": {"dist": "normal", "mean": mass_kg, "sd_frac": 0.03, "unit": "kg",
                             "source": "PLACEHOLDER mass for the sweep (not yet given)"},
                    "d_body": 0.157, "l_body": 3.0},
        "parachutes": paras,
        "rail": {"inclination": {"dist": "truncnormal", "mean": 85.0, "sd": 1.0, "low": 0, "high": 90, "unit": "deg",
                                 "source": "team: angled five degrees"},
                 "heading": {"dist": "normal", "mean": heading, "sd": 15.0, "unit": "deg",
                             "source": "team: 'away from wind'; wind direction from KMHV 220 deg, 15 deg for reading it"}},
        "ascent": {"model": "arc", "apogee": {"dist": "truncnormal", "mean": 5486.4, "sd_frac": 0.15, "low": 1, "high": 15000,
                                              "unit": "m", "source": "team: 18,000 ft simulated estimate; 15 % rule of thumb"}},
        "wind": {"sources": W["sources"], "uncertainty": W["uncertainty"]},
        "scenarios": [{"name": "both open at apogee", "kind": "nominal", "weight": 0.75, "source": "team: believed"},
                      {"name": "partial opening or tangle", "kind": "partial", "weight": 0.1,
                       "factor": {"dist": "uniform", "low": 0.2, "high": 0.6, "source": "placeholder"}},
                      {"name": "one canopy only (48 in)", "kind": "single", "weight": 0.1},
                      {"name": "ballistic", "kind": "ballistic", "weight": 0.05}],
        "launch_time_offset_min": {"dist": "normal", "mean": 0, "sd": 5, "unit": "min", "source": "team: 12:58 pm"},
        "n": n, "seed": 1, "sensitivity": sens, "n_sensitivity": 200})

if __name__ == "__main__":
    rows = []
    for lean, hd in (("downwind (040)", 40.0), ("into wind (220)", 220.0)):
        for m in (10.0, 20.0, 30.0):
            t = time.time()
            r = run_dispersion(spec(m, hd), workers=4)
            st = r.stats; med = st["median"]
            br = math.degrees(math.atan2(med[0], med[1])) % 360
            a95 = [l["area_m2"] for l in st["hdr"]["levels"] if l["p"] == 0.95][0]
            nom = r.t_descent[r.scenario == 0]
            rows.append((lean, m, st["median_latlon"], st["distance_from_pad"]["median"], br, a95 / 1e6, float(np.median(nom)), time.time() - t))
            print(rows[-1], flush=True)
    json.dump(rows, open('/tmp/claude-0/s/433577474348/scratchpad/may3/sweep.json', 'w'))
