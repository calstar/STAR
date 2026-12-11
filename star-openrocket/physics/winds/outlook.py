"""Winds for a launch weeks or months out: the month's real past days.

No forecast reaches past ~16 days (`physics.winds.gefs` covers those). For
an upcoming month the honest answer is "any day like the ones this month has
had": every Edwards / China Lake sounding of that calendar month in the last
ten years (site-climatology/wind_soundings.py) becomes one wind member, and
the Monte Carlo flies one member per sample (`Wind.members = "sample"`). The
spread of the landings is then the spread of the weather that month, with
its real directions and its real strong days -- not a Gaussian around a mean
vector, which for a month whose wind swings round the compass is a calm that
never happened (see `physics.winds.climatology`, which this replaces for
dispersion).

On top of each member a small error is drawn for what the sounding does not
know about the pad: Edwards is ~40 km and China Lake ~75 km from FAR, and a
balloon is released at its own hour, not the launch's.
"""

from __future__ import annotations

import csv
import gzip
import os

from physics.dispersion.spec import WindSource, WindUncertainty
from physics.winds import CLIMATOLOGY

DEFAULT = os.path.join(CLIMATOLOGY, "data", "edw-nid-wind-soundings.csv.gz")

#: Launch hours: releases from 14Z to 00Z, 6-7 am to 5 pm at FAR (UTC-8/-7).
#: 87 % of the archive; the rest are night soundings, whose stable low layer
#: is not the wind a daytime launch flies through.
DAYTIME_UTC = frozenset(range(14, 24)) | {0}

#: Per-member representativeness error (see module doc). Not measured.
REPRESENTATIVENESS = dict(
    mode="speed_dir", sigma_speed=1.5, sigma_dir_deg=15.0, corr_length_m=1500.0,
    source="default placeholder -- a sounding 40-75 km away at its own hour, as the "
           "pad's wind: 1.5 m/s, 15 deg, not measured; the month's day-to-day spread "
           "is in the members themselves")


def _rows(path):
    with gzip.open(path, "rt", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        heights = [float(h[2:]) for h in head if h.startswith("u_")]
        k = len(heights)
        for row in r:
            yield head, heights, row[:4], row[4:4 + k], row[4 + k:4 + 2 * k]


def month_members(month, top_msl, hours=DAYTIME_UTC, path=DEFAULT):
    """(sources, uncertainty, meta) for calendar `month` (1-12).

    `top_msl`: the members must carry wind to this height (apogee plus
    margin); shallower soundings are left out and counted. `hours`: keep
    only soundings released at these UTC hours (default the launch hours,
    `DAYTIME_UTC`; None: all).
    """
    if not 1 <= int(month) <= 12:
        raise ValueError("month must be 1-12")
    out, shallow, other_hour, n_month = [], 0, 0, 0
    for _, heights, (station, date, hour, top), us, vs in _rows(path):
        if int(date[5:7]) != int(month):
            continue
        n_month += 1
        if hours is not None and int(hour) not in hours:
            other_hour += 1
            continue
        if float(top) < top_msl:
            shallow += 1
            continue
        n = sum(1 for u in us if u != "")
        out.append(WindSource(
            label="%s %s %02dZ" % (station, date, int(hour)),
            source="IGRA sounding, %s %s %02dZ (site-climatology/data/%s): one past day "
                   "of the month, flown as a member" % (station, date, int(hour),
                                                        os.path.basename(path)),
            heights_msl=heights[:n], u=[float(x) for x in us[:n]],
            v=[float(x) for x in vs[:n]], weight=1.0))
    if len(out) < 2:
        raise ValueError("month %d: %d soundings reach %.0f m MSL (%d too shallow, %d at other "
                         "hours) -- not enough to sample" % (month, len(out), top_msl,
                                                             shallow, other_hour))
    meta = {"month": int(month), "hours_utc": sorted(hours) if hours is not None else None, "members": len(out), "soundings_in_month": n_month,
            "too_shallow": shallow, "other_hours": other_hour, "top_msl": top_msl,
            "years": sorted({s.label.split()[1][:4] for s in out}),
            "file": os.path.basename(path)}
    return out, WindUncertainty(**REPRESENTATIVENESS), meta
