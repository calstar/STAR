"""NOAA HRRR analyses at the pad, from the public AWS archive.

    s3://noaa-hrrr-bdp-pds/hrrr.YYYYMMDD/conus/hrrr.tHHz.wrfprsf00.grib2

Each pressure file is ~380 MB, so only the messages needed are read, by
byte range from the `.idx` beside it: HGT, UGRD, VGRD on 25 hPa levels from
1000 hPa up past the apogee. ~1 s a message; cached for good.

The archive starts 2014-07-30. Winds are grid-relative -- see grib.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from physics.dispersion.spec import WindSource
from physics.site import FAR_ELEV_M, FAR_LAT, FAR_LON
from physics.winds._http import get
from physics.winds.grib import decode_messages, isa_pressure_hpa, profile_from_levels

BASE = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
FIRST = datetime(2014, 7, 30, 18, tzinfo=timezone.utc)
FIELDS = ("HGT", "UGRD", "VGRD")


def url(t):
    return "%s/hrrr.%s/conus/hrrr.t%02dz.wrfprsf00.grib2" % (BASE, t.strftime("%Y%m%d"), t.hour)


def parse_idx(text):
    """[(field, level_hPa, start, end)] for pressure-level records. `end` is
    inclusive, None for the last record."""
    rows = [l.split(":") for l in text.splitlines() if l.strip()]
    out = []
    for i, r in enumerate(rows):
        if len(r) < 5 or not r[4].endswith(" mb"):
            continue
        try:
            level = float(r[4][:-3])
        except ValueError:      # layers such as "500-1000 mb"
            continue
        start = int(r[1])
        end = int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None
        out.append((r[3], level, start, end))
    return out


def analysis(t: datetime, top_msl: float, lat=FAR_LAT, lon=FAR_LON,
             site_elev=FAR_ELEV_M) -> WindSource:
    """The HRRR analysis profile for the hour `t` (rounded down)."""
    t = t.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    if t < FIRST:
        raise ValueError("HRRR archive starts %s; %s is before it" % (FIRST.date(), t))
    p_top = isa_pressure_hpa(top_msl) - 50.0
    recs = [r for r in parse_idx(get(url(t) + ".idx").decode())
            if r[0] in FIELDS and r[1] >= p_top]
    blobs = []
    for _, _, a, b in recs:
        rng = "bytes=%d-%s" % (a, "" if b is None else b)
        blobs.append(get(url(t), headers={"Range": rng}))
    levels = decode_messages(blobs, lat, lon)
    h, u, v = profile_from_levels(levels, site_elev)
    if len(h) < 3:
        raise ValueError("HRRR %s: fewer than 3 levels above ground" % t)
    return WindSource(
        label="HRRR %s" % t.strftime("%Y-%m-%d %HZ"),
        source="NOAA HRRR analysis (f00) %s, nearest 3 km grid point to the pad, "
               "%d pressure levels, rotated grid->earth" % (t.strftime("%Y-%m-%d %HZ"), len(h)),
        time_utc=t, heights_msl=h, u=u, v=v)


def bracketing(t: datetime, top_msl: float, **kw):
    """The analyses at the hours either side of `t` (one if on the hour)."""
    t = t.astimezone(timezone.utc)
    t0 = t.replace(minute=0, second=0, microsecond=0)
    hours = [t0] if t == t0 else [t0, t0 + timedelta(hours=1)]
    return [analysis(h, top_msl, **kw) for h in hours]
