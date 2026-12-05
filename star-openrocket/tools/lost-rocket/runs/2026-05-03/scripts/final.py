import sys
sys.path.insert(0, '/home/user/STAR/star-openrocket'); sys.path.insert(0, '/tmp/claude-0/s/433577474348/scratchpad/may3')
from sweep import spec
from physics.dispersion import run_dispersion, DispersionSpec
from physics.dispersion import export as X
OUT = '/home/user/STAR/star-openrocket/tools/lost-rocket/runs/2026-05-03/final-into-wind'
s = spec(18.14, 220.0, n=2000, sens=True, name="lost rocket 2026-05-03 -- rail into the wind (confirmed), 48 in wake").model_dump(mode="json")
s["vehicle"]["mass"] = {"dist": "normal", "mean": 18.14, "sd_frac": 0.10, "unit": "kg",
                        "source": "team: 'around 40 lb'; 10 % because it was not weighed"}
s["rail"]["heading"] = {"dist": "discrete", "values": [210, 220, 230], "unit": "deg",
                        "source": "team: confirmed rail leaned 5 deg into the wind; KMHV wind from 220 at 19:58Z, +-10 deg"}
for p in s["parachutes"]:
    if p["name"] == "IFC-48":
        p["cd"] = {"dist": "uniform", "low": round(2.2 * 0.95 * 0.3, 4), "high": round(2.2 * 1.05, 4),
                   "source": "PLACEHOLDER: maker's Cd 2.2 +-5 %, times 30-100 % for flying in the 60 in's wake / "
                             "beside it on the same line (rigging not known)"}
s["scenarios"] = [
    {"name": "both open at apogee", "kind": "nominal", "weight": 0.75, "source": "team: believed"},
    {"name": "partial opening or tangle", "kind": "partial", "weight": 0.10,
     "factor": {"dist": "uniform", "low": 0.2, "high": 0.6, "source": "placeholder"}},
    {"name": "48 in alone", "kind": "single", "keep": "IFC-48", "weight": 0.05, "source": "team judgement"},
    {"name": "60 in alone", "kind": "single", "keep": "IFC-60", "weight": 0.05, "source": "team judgement"},
    {"name": "ballistic", "kind": "ballistic", "weight": 0.05, "source": "team judgement"}]
r = run_dispersion(DispersionSpec.model_validate(s), workers=4)
X.write_all(r, OUT, extra_report=None)
print(r.stats['median_latlon'], r.stats['distance_from_pad']['median'])
