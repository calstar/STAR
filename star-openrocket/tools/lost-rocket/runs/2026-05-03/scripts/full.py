import sys
sys.path.insert(0, '/home/user/STAR/star-openrocket')
sys.path.insert(0, '/tmp/claude-0/s/433577474348/scratchpad/may3')
from sweep import spec
from physics.dispersion import run_dispersion
from physics.dispersion import export as X
s = spec(18.14, 40.0, n=2000, sens=True, name="lost rocket 2026-05-03").model_dump(mode="json")
s["vehicle"]["mass"] = {"dist": "normal", "mean": 18.14, "sd_frac": 0.10, "unit": "kg",
                        "source": "team: 'around 40 lb'; 10 % because it was not weighed"}
# Either way the rail leaned, equally likely, each +-10 deg for reading the wind direction.
s["rail"]["heading"] = {"dist": "discrete", "values": [30, 40, 50, 210, 220, 230], "unit": "deg",
                        "source": "team: 5 deg 'away from wind', direction unsure: downwind (040) or into it (220), "
                                  "50/50; KMHV wind from 220 at 19:58Z"}
from physics.dispersion import DispersionSpec
r = run_dispersion(DispersionSpec.model_validate(s), workers=4)
out = '/home/user/STAR/star-openrocket/tools/lost-rocket/runs/2026-05-03'
X.write_all(r, out, extra_report=None)
print(out)
