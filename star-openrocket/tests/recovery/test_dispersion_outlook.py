"""Month outlook winds: the real past days of a month, one member each.

Checked against the committed monthly climatology, which `wind_profile.py`
built from the same soundings by a different path (means and quantiles per
month, its own ceiling filter): the members' mean speed per level must match
its `spd_mean` within the difference the two filters make.
"""

from __future__ import annotations

import csv
import gzip
import math

import numpy as np
import pytest

from physics.winds import outlook
from physics.winds.climatology import DEFAULT as MONTHLY

TOP = 630 + 7500.0


def monthly(month):
    rows = [r for r in csv.DictReader(open(MONTHLY)) if int(r["month"]) == month]
    return {float(r["H_msl_m"]): (float(r["spd_mean_ms"]), float(r["u_mean_ms"]),
                                  float(r["v_mean_ms"])) for r in rows}


@pytest.mark.parametrize("month", [1, 5, 10])
def test_members_agree_with_the_monthly_climatology(month):
    src, unc, meta = outlook.month_members(month, TOP, hours=None)
    assert meta["members"] >= 50
    ref = monthly(month)
    for h in (1630.0, 3630.0, 5630.0, 7630.0):
        u = np.array([np.interp(h, s.heights_msl, s.u) for s in src])
        v = np.array([np.interp(h, s.heights_msl, s.v) for s in src])
        assert np.mean(np.hypot(u, v)) == pytest.approx(ref[h][0], abs=0.8), (month, h)
        # The two builds keep slightly different sets of days (ceiling filter,
        # years fetched); with a day-to-day sd of ~7 m/s over ~100 days the
        # standard error of a mean is ~0.7 m/s, so 1.5 m/s is about two.
        assert u.mean() == pytest.approx(ref[h][1], abs=1.5), (month, h)
        assert v.mean() == pytest.approx(ref[h][2], abs=1.5), (month, h)


def test_every_member_is_one_dated_sounding_of_that_month_and_reaches_the_top():
    src, unc, meta = outlook.month_members(5, TOP)
    assert all(s.label.split()[1][5:7] == "05" for s in src)
    assert all(max(s.heights_msl) >= TOP for s in src)
    assert len({s.label for s in src}) == len(src)
    assert unc.source.startswith("default placeholder")


def test_a_higher_top_drops_the_shallow_soundings_and_counts_them():
    lo = outlook.month_members(5, TOP)[2]
    hi = outlook.month_members(5, 14500.0)[2]
    assert hi["members"] < lo["members"]
    assert hi["members"] + hi["too_shallow"] + hi["other_hours"] == hi["soundings_in_month"]


def test_launch_hours_by_default_and_bad_month():
    src, _, meta = outlook.month_members(5, TOP)
    assert all(int(s.label.split()[2][:2]) in outlook.DAYTIME_UTC for s in src)
    assert meta["other_hours"] > 0
    assert outlook.month_members(5, TOP, hours=None)[2]["other_hours"] == 0
    with pytest.raises(ValueError):
        outlook.month_members(13, TOP)


def test_the_archive_is_byte_stable(tmp_path):
    # mtime=0 in the gzip header: a rebuild with no new soundings is no diff.
    with open(outlook.DEFAULT, "rb") as f:
        head = f.read(10)
    assert head[4:8] == b"\0\0\0\0"
