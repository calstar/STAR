import sys
sys.path.insert(0, '/home/user/STAR/star-openrocket'); sys.path.insert(0, '/tmp/claude-0/s/433577474348/scratchpad/may3')
from sweep import spec
from physics.dispersion import run_dispersion, DispersionSpec
from physics.dispersion import export as X
BASE = '/home/user/STAR/star-openrocket/tools/lost-rocket/runs/2026-05-03'
for tag, vals, what in (("rail-downwind", [30, 40, 50], "downwind (toward 040, with the wind)"),
                        ("rail-into-wind", [210, 220, 230], "into the wind (toward 220)")):
    s = spec(18.14, 40.0, n=2000, sens=True, name="lost rocket 2026-05-03, rail leaning " + what).model_dump(mode="json")
    s["vehicle"]["mass"] = {"dist": "normal", "mean": 18.14, "sd_frac": 0.10, "unit": "kg",
                            "source": "team: 'around 40 lb'; 10 % because it was not weighed"}
    s["rail"]["heading"] = {"dist": "discrete", "values": vals, "unit": "deg",
                            "source": "team: 5 deg 'away from wind'; this run assumes %s; KMHV wind from 220 at 19:58Z, +-10 deg" % what}
    r = run_dispersion(DispersionSpec.model_validate(s), workers=4)
    X.write_all(r, BASE + '/' + tag, extra_report=None)
    print(tag, r.stats['median_latlon'], r.stats['distance_from_pad']['median'], flush=True)
