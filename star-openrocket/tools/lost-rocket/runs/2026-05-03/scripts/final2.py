"""Final search, rigging known: main (60 in) rides 40 ft above the 48 in on one line.

Falling, the air moves up past the system, so the 48 in's wake reaches the main:
the main is the shadowed canopy, not the 48 in (final.py had it the wrong way).
Self-similar axisymmetric far-wake scaling (deficit ~ (x/theta)^-2/3, half-width
~ theta (x/theta)^1/3, pi theta^2 = CdA/2) puts the main at x/theta ~ 19 with a
mean dynamic-pressure ratio of 0.5-0.8 for coefficients 1.0-2.2 if it hangs exactly
in line; swinging out of the wake brings it toward 1. Hence 50-100 %.
usage: python3 final2.py <mass_lb> <outdir> [seen]
"seen": team saw two canopies out, so no ballistic and no single-canopy cases;
the partial/tangle case stands for badly tangled canopies.
"""
import sys
sys.path.insert(0, '/home/user/STAR/star-openrocket'); sys.path.insert(0, '/tmp/claude-0/s/433577474348/scratchpad/may3')
from sweep import spec
from physics.dispersion import run_dispersion, DispersionSpec
from physics.dispersion import export as X
lb, OUT = float(sys.argv[1]), sys.argv[2]
kg = lb * 0.45359237
s = spec(kg, 220.0, n=2000, sens=True, name=f"lost rocket 2026-05-03 -- rail into wind, main 40 ft above 48 in, {lb:.0f} lb").model_dump(mode="json")
s["vehicle"]["mass"] = {"dist": "normal", "mean": kg, "sd_frac": 0.10, "unit": "kg",
                        "source": f"team: {lb:.0f} lb case; 10 % because it was not weighed"}
s["rail"]["heading"] = {"dist": "discrete", "values": [210, 220, 230], "unit": "deg",
                        "source": "team: confirmed rail leaned 5 deg into the wind; KMHV wind from 220 at 19:58Z, +-10 deg"}
for p in s["parachutes"]:
    if p["name"] == "IFC-60":
        p["cd"] = {"dist": "uniform", "low": round(2.2 * 0.95 * 0.5, 4), "high": round(2.2 * 1.05, 4),
                   "source": "maker's Cd 2.2 +-5 %, times 50-100 % for riding 40 ft (team) above the 48 in, in its wake: "
                             "far-wake scaling estimate, see final2.py docstring"}
s["scenarios"] = [
    {"name": "both open at apogee", "kind": "nominal", "weight": 0.75, "source": "team: believed"},
    {"name": "partial opening or tangle", "kind": "partial", "weight": 0.10,
     "factor": {"dist": "uniform", "low": 0.2, "high": 0.6, "source": "placeholder"}},
    {"name": "48 in alone", "kind": "single", "keep": "IFC-48", "weight": 0.05, "source": "team judgement"},
    {"name": "60 in alone", "kind": "single", "keep": "IFC-60", "weight": 0.05, "source": "team judgement"},
    {"name": "ballistic", "kind": "ballistic", "weight": 0.05, "source": "team judgement"}]
if len(sys.argv) > 3 and sys.argv[3] == "seen":
    s["scenarios"] = [
        {"name": "both open at apogee", "kind": "nominal", "weight": 0.75, "source": "team: two canopies seen"},
        {"name": "tangled (partial drag)", "kind": "partial", "weight": 0.10,
         "factor": {"dist": "uniform", "low": 0.2, "high": 0.6,
                    "source": "placeholder: tangled canopies keep 20-60 % of their drag"}}]
    s["name"] += ", two canopies seen"
r = run_dispersion(DispersionSpec.model_validate(s), workers=4)
X.write_all(r, OUT, extra_report=None)
st = r.stats
import numpy as np
print(lb, st['median_latlon'], st['distance_from_pad']['median'],
      [(l['p'], round(l['area_m2'] / 1e6, 2)) for l in st['hdr']['levels']],
      'nominal descent s', float(np.median(r.t_descent[r.scenario == 0])),
      'v_impact', float(np.median(r.v_impact[r.scenario == 0])))
for row in r.sensitivity: print(' ', row['group'], round(row['variance_share'], 2))
