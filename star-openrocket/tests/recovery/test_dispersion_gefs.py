"""GEFS ensemble winds: cycle choice, .idx selection, decode, member profiles.

Offline: every input is a literal or a synthetic GRIB message; `gefs.get` is
replaced for every test so nothing can reach the bucket. The live fetch is
exercised by hand (physics/winds/gefs.py docstring), not by the suite.

Expected values come from the archive's published layout (forecast hours
listed on noaa-gefs-pds, 2026-12-11), arithmetic on the inputs, and
great-circle geometry -- not from running the code.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from physics.winds import gefs

UTC = timezone.utc


def _flat(pairs):
    return [x for pair in pairs for x in pair]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    def refuse(*a, **k):
        raise AssertionError("test touched the network: %s" % (a[:1],))
    monkeypatch.setattr(gefs, "get", refuse)
    # Decoded points of a fake bucket must never reach the real cache, where a
    # later live fetch of the same file would read them as the forecast.
    monkeypatch.setattr(gefs, "POINT_CACHE", str(tmp_path / "gefs-points"))


def test_the_point_cache_is_kept_out_of_the_real_one():
    from physics.winds import CACHE
    assert not gefs.point_cache_dir().startswith(CACHE)


# ---------------------------------------------------------- forecast hours --

class TestForecastHours:
    def test_published_hours(self):
        # The bucket listing of gep30 for 2026-12-10 06Z: 000..240 by 3, 246..384 by 6.
        h = gefs.fhours(6)
        assert h[:3] == [0, 3, 6] and h[80] == 240 and h[81] == 246 and h[-1] == 384
        assert len(h) == 81 + 24
        # 00Z runs on to 35 days (2026-12-10 00Z listing ends at f840).
        assert gefs.fhours(0)[-1] == 840 and len(gefs.fhours(0)) == 81 + 100

    def test_between_three_hourly_steps_is_linear(self):
        assert gefs.bracket(73.5, 6) == [(72, 0.5), (75, 0.5)]
        assert _flat(gefs.bracket(73.0, 6)) == pytest.approx(_flat([(72, 2 / 3), (75, 1 / 3)]))

    def test_six_hourly_after_240(self):
        # 250 h is 4 of the 6 hours from f246 to f252.
        assert _flat(gefs.bracket(250.0, 6)) == pytest.approx(_flat([(246, 1 / 3), (252, 2 / 3)]))

    def test_on_an_hour_is_one_hour(self):
        assert gefs.bracket(75.0, 12) == [(75, 1.0)]
        assert gefs.bracket(384.0, 18) == [(384, 1.0)]

    def test_nearest_mode(self):
        assert gefs.bracket(73.0, 6, "nearest") == [(72, 1.0)]
        assert gefs.bracket(74.0, 6, "nearest") == [(75, 1.0)]

    def test_past_the_last_hour_raises(self):
        with pytest.raises(ValueError):
            gefs.bracket(385.0, 6)
        assert gefs.bracket(390.0, 0) == [(390, 1.0)]
        with pytest.raises(ValueError):
            gefs.bracket(-1.0, 6)


class TestChooseCycle:
    NOW = datetime(2026, 12, 11, 5, 8, tzinfo=UTC)

    def test_latest_published_cycle(self):
        valid = datetime(2026, 12, 14, 1, 30, tzinfo=UTC)
        c, br = gefs.choose_cycle(valid, now=self.NOW, available=lambda c, h: True)
        assert c == datetime(2026, 12, 11, 0, tzinfo=UTC)
        assert br == [(72, 0.5), (75, 0.5)]

    def test_a_cycle_still_uploading_is_skipped(self):
        # 00Z on the 11th is out only to f183 at 05:08Z: a launch 9 days out
        # falls back to the 10th 18Z.
        valid = datetime(2026, 12, 20, 0, tzinfo=UTC)
        today = datetime(2026, 12, 11, 0, tzinfo=UTC)
        seen = []

        def avail(c, hours):
            seen.append((c, tuple(hours)))
            return c != today

        c, br = gefs.choose_cycle(valid, now=self.NOW, available=avail)
        assert c == datetime(2026, 12, 10, 18, tzinfo=UTC)
        assert br == [(222, 1.0)]
        assert seen[0] == (today, (216,))

    def test_past_time_uses_the_cycle_at_or_before_it(self):
        valid = datetime(2025, 7, 4, 14, 0, tzinfo=UTC)
        c, br = gefs.choose_cycle(valid, now=self.NOW, available=lambda c, h: True)
        assert c == datetime(2025, 7, 4, 12, tzinfo=UTC)
        assert _flat(br) == pytest.approx(_flat([(0, 1 / 3), (3, 2 / 3)]))

    def test_before_the_archive_is_refused(self):
        with pytest.raises(ValueError, match="archive"):
            gefs.choose_cycle(datetime(2020, 9, 22, 18, tzinfo=UTC), now=self.NOW,
                              available=lambda c, h: True)

    def test_beyond_the_forecast_range_is_refused(self):
        # Latest cycles: 11th 00Z reaches +840 h = 2027-01-15 00Z.
        ok = datetime(2027, 1, 15, 0, tzinfo=UTC)
        gefs.choose_cycle(ok, now=self.NOW, available=lambda c, h: True)
        with pytest.raises(ValueError, match="beyond"):
            gefs.choose_cycle(ok + timedelta(hours=1), now=self.NOW, available=lambda c, h: True)

    def test_nothing_published_says_why(self):
        with pytest.raises(ValueError, match="not \\(fully\\) published"):
            gefs.choose_cycle(datetime(2026, 12, 12, tzinfo=UTC), now=self.NOW,
                              available=lambda c, h: False, search=3)


# ------------------------------------------------------------------- idx ---

IDX = "\n".join([
    "1:0:d=2026121100:HGT:10 mb:72 hour fcst:ENS=+7",
    "2:100:d=2026121100:UGRD:10 mb:72 hour fcst:ENS=+7",
    "3:200:d=2026121100:HGT:300 mb:72 hour fcst:ENS=+7",
    "4:300:d=2026121100:UGRD:300 mb:72 hour fcst:ENS=+7",
    "5:400:d=2026121100:VGRD:300 mb:72 hour fcst:ENS=+7",
    "6:500:d=2026121100:UGRD:400 mb:72 hour fcst:ENS=+7",
    "7:600:d=2026121100:HGT:850 mb:72 hour fcst:ENS=+7",
    "8:700:d=2026121100:TMP:850 mb:72 hour fcst:ENS=+7",
    "9:800:d=2026121100:UGRD:850 mb:72 hour fcst:ENS=+7",
    "10:900:d=2026121100:VGRD:850 mb:72 hour fcst:ENS=+7",
    "11:1000:d=2026121100:PRES:surface:72 hour fcst:ENS=+7",
    "12:1100:d=2026121100:UGRD:10 m above ground:72 hour fcst:ENS=+7",
    "13:1200:d=2026121100:VGRD:10 m above ground:72 hour fcst:ENS=+7",
    "14:1300:d=2026121100:CAPE:180-0 mb above ground:72 hour fcst:ENS=+7",
    "15:1400:d=2026121100:UGRD:100 m above ground:72 hour fcst:ENS=+7",
])


class TestIdx:
    def test_parse_ranges(self):
        rows = gefs.parse_idx(IDX)
        assert rows[0] == ("HGT", "10 mb", 0, 99)
        assert rows[-1] == ("UGRD", "100 m above ground", 1400, None)

    def test_select_levels_surface_and_ground(self):
        sel = [(f, lv) for f, lv, _, _ in gefs.select(gefs.parse_idx(IDX), p_top=250.0)]
        assert sel == [("HGT", "300 mb"), ("UGRD", "300 mb"), ("VGRD", "300 mb"),
                       ("UGRD", "400 mb"), ("HGT", "850 mb"), ("UGRD", "850 mb"),
                       ("VGRD", "850 mb"), ("PRES", "surface"),
                       ("UGRD", "10 m above ground"), ("VGRD", "10 m above ground")]

    def test_p_top_cuts_upper_levels(self):
        sel = {lv for _, lv, _, _ in gefs.select(gefs.parse_idx(IDX), p_top=500.0)}
        assert "300 mb" not in sel and "400 mb" not in sel and "850 mb" in sel

    def test_adjacent_records_merge_and_gaps_split(self):
        recs = gefs.select(gefs.parse_idx(IDX), p_top=250.0)
        # 300 HGT/U/V + 400 U + 850 HGT are contiguous (200..699); TMP 850 is a
        # gap; 850 U/V + PRES + 10 m U/V are contiguous (800..1299).
        assert gefs.merge_ranges(recs) == [(200, 699), (800, 1299)]
        assert gefs.merge_ranges(recs, max_gap=100) == [(200, 1299)]
        assert gefs.merge_ranges([("U", "x", 50, None), ("U", "x", 0, 49)]) == [(0, None)]


# --------------------------------------------------------------- profile ---

def _lv(*rows):
    return {p: {"gh": gh, "u": u, "v": v} for p, gh, u, v in rows}


class TestProfile:
    LEVELS = _lv((1000, 200.0, 9.0, 9.0), (925, 860.0, 8.0, 8.0),
                 (850, 1550.0, 3.0, -2.0), (700, 3130.0, 1.0, -6.0), (500, 5760.0, 7.0, -17.0))

    def test_levels_under_the_site_are_dropped_and_surface_anchors(self):
        h, u, v, p = gefs.profile(self.LEVELS, {"u": -2.0, "v": -1.0}, site_elev=630.0)
        assert h == [640.0, 860.0, 1550.0, 3130.0, 5760.0]
        assert u == [-2.0, 8.0, 3.0, 1.0, 7.0] and p == [None, 925, 850, 700, 500]

    def test_levels_under_the_model_ground_are_dropped(self):
        # Node surface pressure 891 hPa: 925 hPa is extrapolated even though
        # its height (860 m) is above the site.
        h, _, _, p = gefs.profile(self.LEVELS, {"u": 0.0, "v": 0.0, "sp": 89120.0}, 630.0)
        assert p == [None, 850, 700, 500] and h[0] == 640.0

    def test_no_surface_wind_means_no_anchor(self):
        h, _, _, p = gefs.profile(self.LEVELS, {"sp": 101000.0}, 630.0)
        assert h[0] == 860.0 and None not in p

    def test_blend_is_linear_at_fixed_pressure(self):
        a = (0.25, _lv((850, 1500.0, 4.0, 0.0), (700, 3100.0, 8.0, 0.0)),
             {"u": 1.0, "v": 2.0, "sp": 90000.0})
        b = (0.75, _lv((850, 1540.0, 0.0, 4.0)), {"u": 3.0, "v": 2.0, "sp": 90400.0})
        lv, sfc = gefs.blend([a, b])
        assert lv == {850: {"gh": 1530.0, "u": 1.0, "v": 3.0}}      # 700 not in both
        assert sfc == {"u": 2.5, "v": 2.0, "sp": 90300.0}

    def test_member_source(self):
        cyc = datetime(2026, 12, 11, 0, tzinfo=UTC)
        valid = datetime(2026, 12, 14, 1, 30, tzinfo=UTC)
        s = gefs.member_source("gep07", cyc, [(72, 0.5), (75, 0.5)], self.LEVELS,
                               {"u": -2.0, "v": -1.0, "sp": 89120.0}, (35.5, 242.0, 23.9),
                               630.0, valid)
        assert s.label == "GEFS gep07 2026-12-11 00Z f072-f075"
        assert s.time_utc == valid and s.weight == 1.0
        assert s.heights_msl == [640.0, 1550.0, 3130.0, 5760.0]
        for bit in ("gep07", "2026-12-11 00Z", "f072 and f075", "noaa-gefs-pds",
                    "35.50N 242.00E", "23.9 km", "850,700,500 hPa", "891.2 hPa",
                    "geopotential"):
            assert bit in s.source

    def test_too_few_points_raises(self):
        with pytest.raises(ValueError, match="fewer than 3"):
            gefs.member_source("gec00", datetime(2026, 12, 11, tzinfo=UTC), [(0, 1.0)],
                               _lv((850, 1500.0, 1.0, 1.0)), {"u": 0.0, "v": 0.0},
                               (35.5, 242.0, 23.9), 630.0, None)


# ---------------------------------------------------------------- decode ---

try:
    import eccodes
except ImportError:  # optional: requirements-wind.txt
    eccodes = None

# A 4 x 3 0.5-degree patch from (36 N, 241.5 E), row-major. FAR (35.35 N,
# -117.8) is nearest (35.5, 242.0): row 1, column 1, index 5.
FAR = (35.35, -117.8)


def _grib(name, values, tol="isobaricInhPa", level=850):
    h = eccodes.codes_grib_new_from_samples("regular_ll_pl_grib2")
    try:
        for k, v in dict(Ni=4, Nj=3, latitudeOfFirstGridPointInDegrees=36.0,
                         latitudeOfLastGridPointInDegrees=35.0,
                         longitudeOfFirstGridPointInDegrees=241.5,
                         longitudeOfLastGridPointInDegrees=243.0,
                         iDirectionIncrementInDegrees=0.5,
                         jDirectionIncrementInDegrees=0.5).items():
            eccodes.codes_set(h, k, v)
        eccodes.codes_set(h, "typeOfLevel", tol)
        eccodes.codes_set(h, "level", level)
        eccodes.codes_set(h, "shortName", name)
        eccodes.codes_set_values(h, values)
        return eccodes.codes_get_message(h)
    finally:
        eccodes.codes_release(h)


def _at5(x):
    """A field whose value at the FAR node (index 5) is x, elsewhere junk."""
    return [x if i == 5 else 1000.0 + i for i in range(12)]


@pytest.mark.skipif(eccodes is None, reason="eccodes is optional (requirements-wind.txt)")
class TestDecode:
    def test_isobaric_surface_and_node(self):
        blob = b"".join([
            _grib("gh", _at5(1550.0)), _grib("u", _at5(3.0)), _grib("v", _at5(-2.0)),
            _grib("t", _at5(270.0)),                                   # skipped
            _grib("10u", _at5(-1.5), "heightAboveGround", 10),
            _grib("10v", _at5(0.5), "heightAboveGround", 10),
            _grib("sp", _at5(89000.0), "surface", 0),
            _grib("orog", _at5(1174.0), "surface", 0)])
        lv, sfc, node = gefs.decode_point([blob], *FAR)
        assert lv == {850.0: {"gh": 1550.0, "u": 3.0, "v": -2.0}}
        assert sfc == {"u": -1.5, "v": 0.5, "sp": 89000.0, "orog": 1174.0}
        assert node[:2] == (35.5, 242.0)
        assert node[2] == pytest.approx(gefs.haversine_km(*FAR, 35.5, -118.0), rel=1e-3)

    def test_haversine(self):
        # One degree of latitude = pi R / 180 = 111.19 km.
        assert gefs.haversine_km(35.0, 242.0, 36.0, 242.0) == pytest.approx(111.195, abs=0.01)

    def test_fetch_end_to_end_from_a_fake_bucket(self, monkeypatch):
        """Two forecast hours, two members, the a-file only: the member's
        profile is the blend of what the fake files hold."""
        def afile(scale):
            recs = [("HGT", "850 mb", _grib("gh", _at5(1500.0 + 40 * scale))),
                    ("TMP", "850 mb", _grib("t", _at5(270.0))),
                    ("UGRD", "850 mb", _grib("u", _at5(4.0 * scale))),
                    ("VGRD", "850 mb", _grib("v", _at5(-1.0))),
                    ("HGT", "700 mb", _grib("gh", _at5(3100.0), level=700)),
                    ("UGRD", "700 mb", _grib("u", _at5(8.0), level=700)),
                    ("VGRD", "700 mb", _grib("v", _at5(-6.0), level=700)),
                    ("HGT", "500 mb", _grib("gh", _at5(5700.0), level=500)),
                    ("UGRD", "500 mb", _grib("u", _at5(12.0), level=500)),
                    ("VGRD", "500 mb", _grib("v", _at5(-15.0), level=500)),
                    ("HGT", "925 mb", _grib("gh", _at5(800.0), level=925)),
                    ("UGRD", "925 mb", _grib("u", _at5(99.0), level=925)),
                    ("VGRD", "925 mb", _grib("v", _at5(99.0), level=925)),
                    ("PRES", "surface", _grib("sp", _at5(89000.0), "surface", 0)),
                    ("UGRD", "10 m above ground",
                     _grib("10u", _at5(scale), "heightAboveGround", 10)),
                    ("VGRD", "10 m above ground", _grib("10v", _at5(0.0), "heightAboveGround", 10))]
            data, idx, off = b"", [], 0
            for i, (f, lv, m) in enumerate(recs):
                idx.append("%d:%d:d=2026121100:%s:%s:fcst:" % (i + 1, off, f, lv))
                data += m
                off += len(m)
            return data, "\n".join(idx)

        files = {72: afile(0.0), 75: afile(1.0)}
        calls = []

        def fake_get(u, headers=None, **kw):
            calls.append((u, headers))
            fh = int(u.split(".f")[-1][:3])
            data, idx = files[fh]
            if u.endswith(".idx"):
                return idx.encode()
            a, b = headers["Range"][6:].split("-")
            return data[int(a):(int(b) + 1 if b else None)]

        monkeypatch.setattr(gefs, "get", fake_get)
        valid = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)          # f074: 1/3 f072, 2/3 f075
        cyc = datetime(2026, 12, 11, 0, tzinfo=UTC)
        srcs, meta = gefs.fetch_gefs(valid, cycle=cyc, members=("gec00", "gep07"),
                                     parts=("a",), top_msl=6000.0, workers=2)
        assert [s.label for s in srcs] == ["GEFS gec00 2026-12-11 00Z f072-f075",
                                           "GEFS gep07 2026-12-11 00Z f072-f075"]
        s = srcs[1]
        w = 2.0 / 3.0
        # 925 hPa is under the model ground (890 hPa) and its 99 m/s is gone.
        assert s.heights_msl == pytest.approx([640.0, 1500.0 + 40 * w, 3100.0, 5700.0])
        assert s.u == pytest.approx([w, 4.0 * w, 8.0, 12.0])
        assert s.v == pytest.approx([0.0, -1.0, -6.0, -15.0])
        assert meta["fhours"] == [72, 75] and meta["weights"] == pytest.approx([1 / 3, 2 / 3])
        assert meta["levels_hpa"] == [850.0, 700.0, 500.0]
        assert meta["members_failed"] == {}
        assert meta["grid_point"]["lat"] == 35.5 and meta["grid_point"]["lon"] == 242.0
        assert any(c[0] == gefs.BASE + "/gefs.20261211/00/atmos/pgrb2ap5/"
                   "gep07.t00z.pgrb2a.0p50.f075.idx" for c in calls)
        # Per member per hour: one .idx and the merged ranges (TMP splits one off).
        idx_calls = [c for c in calls if c[0].endswith(".idx")]
        assert len(idx_calls) == 4 and len(calls) == meta["requests"] == 4 * 3

    def test_a_failed_member_is_reported_not_fatal(self, monkeypatch):
        def fake_get(u, headers=None, **kw):
            raise OSError("404 for %s" % u.rsplit("/", 1)[-1])
        monkeypatch.setattr(gefs, "get", fake_get)
        with pytest.raises(RuntimeError, match="no member decoded"):
            gefs.fetch_gefs(datetime(2026, 12, 14, tzinfo=UTC),
                            cycle=datetime(2026, 12, 11, tzinfo=UTC), members=("gec00",))

    def test_grid_relative_winds_are_refused(self):
        h = eccodes.codes_new_from_message(_grib("u", _at5(1.0)))
        try:
            eccodes.codes_set(h, "resolutionAndComponentFlags", 8)   # bit 5: grid-relative
            assert eccodes.codes_get(h, "uvRelativeToGrid") == 1
            msg = eccodes.codes_get_message(h)
        finally:
            eccodes.codes_release(h)
        with pytest.raises(ValueError, match="grid-relative"):
            gefs.decode_point([msg], *FAR)
