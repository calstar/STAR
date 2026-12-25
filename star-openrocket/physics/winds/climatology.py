"""The month's mean wind profile and its day-to-day spread, from the IGRA
climatology site-climatology/ already builds (Edwards + China Lake pooled).

This is the fallback when nothing exists for the day. Its spread is the
spread of the WEATHER that month, not the error of a forecast, so a
dispersion on it is much wider than one on day-of data -- large, but it will
not miss the rocket, which is the safe direction to be wrong in. Direction
is unknown, so the uncertainty is in components (u and v each with the
month's speed sd).
"""

from __future__ import annotations

import csv
import os

from physics.dispersion.spec import WindSource, WindUncertainty
from physics.winds import CLIMATOLOGY

DEFAULT = os.path.join(CLIMATOLOGY, "data", "edw-nid-wprofile-monthly.csv")


def monthly(month: int, path=DEFAULT):
    """(WindSource, WindUncertainty) for calendar month 1-12."""
    rows = [r for r in csv.DictReader(open(path)) if int(r["month"]) == month]
    if not rows:
        raise ValueError("no climatology for month %d in %s" % (month, path))
    rows.sort(key=lambda r: float(r["H_msl_m"]))
    h = [float(r["H_msl_m"]) for r in rows]
    n = rows[0]["n_soundings"]
    src = WindSource(
        label="climatology month %d" % month,
        source="IGRA monthly mean, Edwards + China Lake, %s soundings (%s)"
               % (n, os.path.basename(path)),
        heights_msl=h, u=[float(r["u_mean_ms"]) for r in rows],
        v=[float(r["v_mean_ms"]) for r in rows])
    unc = WindUncertainty(
        mode="components",
        sigma_speed=[(hh, float(r["spd_sd_ms"])) for hh, r in zip(h, rows)],
        corr_length_m=1500.0,
        source="day-to-day spread of wind speed for the month (spd_sd), applied to "
               "u and v: weather variability, not a measured forecast error -- "
               "conservative")
    return src, unc
