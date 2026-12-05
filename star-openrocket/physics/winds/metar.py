"""A surface station's wind for the hour, from the Iowa Environmental
Mesonet ASOS archive (the same service metar_history.py reads).

A surface observation is one level, 10 m above the station. It is not a
profile and must not be blended as one -- a single level held flat would
claim that wind at 3 km. `anchor` uses it the way the plan says: to fix the
lowest layer of a profile, fading into the profile above `depth`.
"""

from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timedelta, timezone

import numpy as np

from physics.dispersion.spec import WindSource
from physics.winds._http import get

KT = 0.514444
IEM = ("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=%s"
       "&data=sknt&data=drct&year1=%d&month1=%d&day1=%d&year2=%d&month2=%d&day2=%d"
       "&tz=Etc/UTC&format=onlycomma&latlon=no&missing=M&trace=T")


def parse_iem(text):
    """[(datetime UTC, u, v)] from IEM's comma output. Calm (drct 0, sknt 0)
    is kept as 0, 0; missing fields are skipped."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            sk, dr = float(row["sknt"]), float(row["drct"])
        except (KeyError, ValueError):
            continue
        t = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        s = sk * KT
        r = math.radians(dr)
        out.append((t, -s * math.sin(r), -s * math.cos(r)))
    return out


def surface_wind(station_iem: str, when: datetime, window_min=30.0, text=None):
    """Mean (u, v, n_obs) within `window_min` of `when`, or None."""
    when = when.astimezone(timezone.utc)
    if text is None:
        a, b = when - timedelta(days=1), when + timedelta(days=1)
        text = get(IEM % (station_iem, a.year, a.month, a.day, b.year, b.month, b.day)).decode()
    obs = [(u, v) for t, u, v in parse_iem(text)
           if abs((t - when).total_seconds()) <= 60.0 * window_min]
    if not obs:
        return None
    a = np.array(obs)
    return float(a[:, 0].mean()), float(a[:, 1].mean()), len(obs)


def anchor(src: WindSource, u_sfc, v_sfc, site_elev, depth=300.0, label=""):
    """`src` with its lowest `depth` m replaced by a linear fade from the
    surface wind (at the ground) into the profile (at `depth`)."""
    h = np.asarray(src.heights_msl, float)
    order = np.argsort(h)
    h = h[order]
    u = np.asarray(src.u, float)[order]
    v = np.asarray(src.v, float)[order]
    top = site_elev + depth
    zs = np.linspace(site_elev, top, 7)
    ut, vt = np.interp(top, h, u), np.interp(top, h, v)
    w = (zs - site_elev) / depth
    new_h = list(zs) + [x for x in h if x > top]
    new_u = list((1 - w) * u_sfc + w * ut) + [x for x, hh in zip(u, h) if hh > top]
    new_v = list((1 - w) * v_sfc + w * vt) + [x for x, hh in zip(v, h) if hh > top]
    return src.model_copy(update={
        "label": src.label + " + surface",
        "source": src.source + "; lowest %g m anchored to %s" % (depth, label or "surface obs"),
        "heights_msl": [float(x) for x in new_h], "u": [float(x) for x in new_u],
        "v": [float(x) for x in new_v]})
