#!/usr/bin/env python3
"""Every usable sounding's wind profile, one row each: the month outlook's
atmospheres.

`wind_profile.py` boils each month down to a mean and quantiles. A landing
dispersion for an upcoming month needs the days themselves: a mean vector
over a month whose wind swings through the compass is a calm that never
happened, and a Gaussian around it misses that the wind is strong *in some
direction* on most days. So the dispersion flies real past days of the month,
one per sample (`physics/winds/outlook.py`).

Same stations, same years, same height grid spacing and the same
interpolation as `wind_profile.py`; the grid runs higher (to 15 km MSL) and a
sounding is kept up to the top of its own contiguous wind, so a burst-low
balloon still serves a low flight. Components are u (east) / v (north), the
vector pointing where the air goes, rounded to 0.1 m/s.

Output: data/edw-nid-wind-soundings.csv.gz -- station, date, hour (UTC),
top_msl_m, then u_<H>, v_<H> for H on the grid (empty above top).

Usage:
    python3 wind_soundings.py                 # Edwards + China Lake, 10 yr
"""

import argparse
import csv
import datetime as dt
import gzip
import io
import os
import sys

import igra
import sites
from temp_profile import GRID_STEP

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "edw-nid-wind-soundings.csv.gz")

#: Top of the stored grid, m MSL: above any STAR apogee yet planned.
TOP_MSL_M = 15000.0
#: A sounding with less contiguous wind than this above the pad is dropped.
MIN_DEPTH_M = 3000.0


def grid(pad=sites.FAR_ELEV, top=TOP_MSL_M):
    n = int((top - pad) // GRID_STEP)
    return [pad + i * GRID_STEP for i in range(n + 1)]


def rows(stations, since, until, g):
    kept, dropped = [], 0
    for station in stations:
        st = sites.UPPER[station]
        for s in igra.load(st.igra_id, since, until, p_floor=10000.0):
            ls = igra.build_heights(s, st.elev_m)
            if len(ls) < 5:
                dropped += 1
                continue
            uv = igra.interp_wind(ls, g)
            n = 0
            while n < len(uv) and uv[n][0] is not None and uv[n][1] is not None:
                n += 1
            if n == 0 or g[n - 1] - g[0] < MIN_DEPTH_M:
                dropped += 1
                continue
            kept.append((station, s, n, uv[:n]))
    return kept, dropped


def write(path, kept, g):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # mtime=0: the same soundings give the same bytes, so a rebuild with no new
    # data is not a diff.
    with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, \
            io.TextIOWrapper(gz, "ascii", newline="") as f:
        w = csv.writer(f)
        w.writerow(["station", "date", "hour_utc", "top_msl_m"]
                   + ["u_%.0f" % h for h in g] + ["v_%.0f" % h for h in g])
        for station, s, n, uv in kept:
            pad = [""] * (len(g) - n)
            w.writerow([station, "%04d-%02d-%02d" % (s.year, s.month, s.day), s.hour,
                        "%.0f" % g[n - 1]]
                       + ["%.1f" % u for u, _ in uv] + pad
                       + ["%.1f" % v for _, v in uv] + pad)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--station", default=",".join(sites.PRIMARY_UPPER))
    ap.add_argument("--years", type=int, default=10)
    args = ap.parse_args()
    stations = [s.strip().upper() for s in args.station.split(",") if s.strip()]
    today = dt.date.today()
    until = (today.year, today.month)
    since = (today.year - args.years, today.month)
    g = grid()
    kept, dropped = rows(stations, since, until, g)
    if not kept:
        raise SystemExit("no usable soundings")
    write(OUT, kept, g)
    print("%d soundings kept, %d dropped -> %s (%d bytes)"
          % (len(kept), dropped, OUT, os.path.getsize(OUT)), file=sys.stderr)


if __name__ == "__main__":
    main()
