import json, sys
from datetime import datetime, timezone
sys.path.insert(0, '/home/user/STAR/star-openrocket')
from physics.winds.resolve import resolve
from physics.site import FAR_ELEV_M
when = datetime(2026, 5, 3, 19, 58, tzinfo=timezone.utc)   # 12:58 PDT
srcs, unc, tried = resolve(when, FAR_ELEV_M + 9000.0, ["auto"], "MHV", 6.0)
json.dump({"sources": [s.model_dump(mode="json") for s in srcs],
           "uncertainty": unc.model_dump(mode="json"), "tried": tried},
          open('/tmp/claude-0/s/433577474348/scratchpad/may3/winds.json', 'w'))
print("\n".join(tried)); print(unc.source)
