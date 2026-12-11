"""ECMWF ERA5 pressure levels at the pad, via the Copernicus CDS API.

Needs `cdsapi` and a free CDS account key in ~/.cdsapirc (see
https://cds.climate.copernicus.eu/how-to-api). The request is one hour, a
0.5-degree box around the pad, as GRIB; the file is cached. ERA5 is 31 km,
so it smooths the desert's local flow -- but it exists for every hour back to
1940, which is why it is the source that always answers.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from physics.dispersion.spec import WindSource
from physics.site import FAR_ELEV_M, FAR_LAT, FAR_LON
from physics.winds import CACHE
from physics.winds.grib import decode_messages, isa_pressure_hpa, profile_from_levels

LEVELS = [1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 700, 650,
          600, 550, 500, 450, 400, 350, 300]


def _request(t, levels, lat, lon):
    return {
        "product_type": ["reanalysis"],
        "variable": ["u_component_of_wind", "v_component_of_wind", "geopotential"],
        "pressure_level": [str(p) for p in levels],
        "year": [t.strftime("%Y")], "month": [t.strftime("%m")], "day": [t.strftime("%d")],
        "time": [t.strftime("%H:00")],
        "area": [lat + 0.25, lon - 0.25, lat - 0.25, lon + 0.25],
        "data_format": "grib",
    }


def analysis(t: datetime, top_msl: float, lat=FAR_LAT, lon=FAR_LON,
             site_elev=FAR_ELEV_M, path=None) -> WindSource:
    """The ERA5 profile for the hour `t` (rounded down). `path` reads an
    already-downloaded GRIB instead of calling the CDS."""
    t = t.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    p_top = isa_pressure_hpa(top_msl) - 50.0
    levels = [p for p in LEVELS if p >= p_top]
    if path is None:
        path = os.path.join(CACHE, "era5", "%s_%.3f_%.3f.grib" % (t.strftime("%Y%m%d%H"), lat, lon))
        if not os.path.exists(path):
            try:
                import cdsapi
            except ImportError as exc:
                raise RuntimeError("ERA5 needs `pip install cdsapi` and a CDS key in "
                                   "~/.cdsapirc") from exc
            os.makedirs(os.path.dirname(path), exist_ok=True)
            cdsapi.Client().retrieve("reanalysis-era5-pressure-levels",
                                     _request(t, levels, lat, lon), path + ".part")
            os.replace(path + ".part", path)
    with open(path, "rb") as f:
        lv = decode_messages(f.read(), lat, lon)
    h, u, v = profile_from_levels(lv, site_elev)
    if len(h) < 3:
        raise ValueError("ERA5 %s: fewer than 3 levels above ground" % t)
    return WindSource(
        label="ERA5 %s" % t.strftime("%Y-%m-%d %HZ"),
        source="ECMWF ERA5 reanalysis %s, nearest 0.25-degree point, %d pressure levels"
               % (t.strftime("%Y-%m-%d %HZ"), len(h)),
        time_utc=t, heights_msl=h, u=u, v=v)
