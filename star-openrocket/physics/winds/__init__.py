"""Historical winds for a launch: fetch, resolve to profiles, size the error.

docs/MONTE-CARLO-DISPERSION-PLAN.md 2.2. Each source is a module returning
`physics.dispersion.spec.WindSource` objects -- u/v vs height MSL with a
`source` string saying exactly what was read -- so the dispersion never knows
or cares where a profile came from.

    igra         balloon soundings (Edwards 72381, China Lake 74612, ...)
    hrrr         NOAA HRRR analysis at the pad, 3 km, hourly, 2014-07-30 on
    era5         ECMWF ERA5 at the pad, 31 km, hourly, 1940 on (needs a CDS key)
    metar        a surface station's wind for the hour (IEM archive)
    climatology  the month's mean profile, the fallback

Network fetches cache under star-openrocket/cache/winds/; the data never
changes once published, so a cached file is never refetched. Nothing here is
imported by the solver or the API at import time, and the GRIB decoders
(eccodes) and the CDS client are imported lazily -- CI has neither.

`uncertainty.from_sources` turns several sources for the same time into a
`WindUncertainty` from their disagreement.
"""

import os

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(os.path.dirname(HERE))
CACHE = os.path.join(APP, "cache", "winds")
CLIMATOLOGY = os.path.join(APP, "site-climatology")
