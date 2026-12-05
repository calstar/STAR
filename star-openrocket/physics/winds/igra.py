"""Day-of balloon soundings from IGRA v2, via site-climatology's reader.

Edwards (72381) and China Lake (74612) bracket FAR at 49 and 38 km, but they
are test-range stations: tens of launches a year, not twice a day. Las Vegas
(72388) is operational 00/12Z but 249 km east. So for a given launch there
may be no sounding within hours; `soundings_near` returns what exists inside
the window and says how far away in time each one is.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

from physics.dispersion.spec import WindSource
from physics.winds import CLIMATOLOGY


def _climatology_modules():
    if CLIMATOLOGY not in sys.path:
        sys.path.insert(0, CLIMATOLOGY)
    import igra as _igra  # site-climatology/igra.py
    import sites as _sites
    return _igra, _sites


def sounding_to_source(snd, station, levels_ok_min=5):
    """One parsed IGRA sounding -> WindSource, or None if it carries too
    little wind to be a profile."""
    _igra, _sites = _climatology_modules()
    ls = _igra.build_heights(snd, station.elev_m)
    pts = [(l.z, l.u, l.v) for l in ls if l.z is not None and l.u is not None]
    if len(pts) < levels_ok_min:
        return None
    pts.sort()
    when = datetime(snd.year, snd.month, snd.day, max(snd.hour, 0), tzinfo=timezone.utc)
    return WindSource(
        label="IGRA %s %s" % (station.name, when.strftime("%Y-%m-%d %HZ")),
        source="IGRA v2 sounding %s (%s), %d wind levels, %.0f km from FAR"
               % (station.igra_id, station.name, len(pts), _distance_km(station)),
        time_utc=when,
        heights_msl=[p[0] for p in pts], u=[p[1] for p in pts], v=[p[2] for p in pts])


def _distance_km(st):
    from physics.dispersion.stats import to_enu
    from physics.site import FAR_LAT, FAR_LON
    x, y = to_enu(st.lat, st.lon, FAR_LAT, FAR_LON)
    return float((x * x + y * y) ** 0.5) / 1000.0


def soundings_near(when: datetime, stations=("EDW", "NID"), window_h=12.0):
    """Every sounding at `stations` within `window_h` hours of `when`."""
    _igra, _sites = _climatology_modules()
    when = when.astimezone(timezone.utc)
    lo, hi = when - timedelta(hours=window_h), when + timedelta(hours=window_h)
    out = []
    for key in stations:
        st = _sites.UPPER[key]
        snds = _igra.load(st.igra_id, (lo.year, lo.month), (hi.year, hi.month),
                          p_floor=30000.0)
        for s in snds:
            t = datetime(s.year, s.month, s.day, max(s.hour, 0), tzinfo=timezone.utc)
            if lo <= t <= hi:
                src = sounding_to_source(s, st)
                if src is not None:
                    out.append(src)
    out.sort(key=lambda s: abs((s.time_utc - when).total_seconds()))
    return out
