import sys, math
sys.path.insert(0, '/home/user/STAR/star-openrocket'); sys.path.insert(0, '/tmp/claude-0/s/433577474348/scratchpad/may3')
import numpy as np
from sweep import spec
from physics.dispersion import run_dispersion, DispersionSpec
for lean, hd in (("downwind", 40.0), ("into wind", 220.0)):
    base = None
    for keep in (1.0, 0.85, 0.6, 0.3, 0.0):
        s = spec(18.14, hd, n=600).model_dump(mode="json")
        s["vehicle"]["mass"]["sd_frac"] = 0.10
        s["scenarios"] = [{"name": "both open", "kind": "nominal", "weight": 1.0}]
        if keep == 0.0:
            s["parachutes"] = [p for p in s["parachutes"] if p["name"] != "IFC-48"]
        else:
            for p in s["parachutes"]:
                if p["name"] == "IFC-48":
                    p["cd"] = {"dist": "uniform", "low": 2.2 * 0.95 * keep, "high": 2.2 * 1.05 * keep, "source": "wake test"}
        r = run_dispersion(DispersionSpec.model_validate(s), workers=4)
        d = r.stats["distance_from_pad"]["median"]; base = base or d
        print(f"{lean:9s} 48in keeps {keep:4.0%}  median {d/1000:5.2f} km ({(d/base-1)*100:+5.1f} %)  "
              f"under canopy {np.median(r.t_descent)/60:4.1f} min  impact {np.median(r.v_impact):4.1f} m/s", flush=True)
