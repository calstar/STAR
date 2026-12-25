"""Historical winds: the parsers and conversions under the dispersion's wind.

Offline: every input here is a literal or a synthetic GRIB message. The live
fetches (HRRR on S3, IEM, IGRA, ERA5) are exercised by tools/lost-rocket, not
by the suite (conftest blocks sockets).

Expected values come from geometry and the formats' own specs, not from
running the code: the HRRR grid rotation from where meridians converge on a
Lambert grid, the METAR components from the meteorological convention.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pytest

from physics.dispersion.spec import WindSource
from physics.winds import grib, hrrr, metar, uncertainty

# HRRR's Lambert conformal grid (its GRIB2 header): LoV 262.5 E, Latin1 38.5 N.
HRRR_LOV = 262.5
HRRR_LATIN1 = 38.5
FAR_LON = -117.8


class TestGridToEarth:
    def test_far_is_rotated_about_12_6_degrees(self):
        # angle = sin(38.5 deg) * (-117.8 - (-97.5)) deg = -12.64 deg.
        expected = math.sin(math.radians(HRRR_LATIN1)) * (FAR_LON - (HRRR_LOV - 360.0))
        assert expected == pytest.approx(-12.64, abs=0.01)
        u, v = grib.grid_to_earth(0.0, 10.0, FAR_LON, HRRR_LOV, HRRR_LATIN1)
        bearing = math.degrees(math.atan2(u, v))
        assert bearing == pytest.approx(expected, abs=1e-6)

    def test_grid_north_points_west_of_true_north_west_of_the_central_meridian(self):
        # West of LoV the meridians lean toward the grid's centre line as they
        # go north, so true north is to the grid's right: a wind along grid +y
        # is blowing a little WEST of true north. Getting the sign backwards
        # turns every bearing 25 degrees the wrong way at FAR.
        u, v = grib.grid_to_earth(0.0, 10.0, FAR_LON, HRRR_LOV, HRRR_LATIN1)
        assert u < 0.0 and v > 0.0

    def test_rotation_keeps_speed_and_is_identity_on_the_central_meridian(self):
        u, v = grib.grid_to_earth(3.0, -4.0, FAR_LON, HRRR_LOV, HRRR_LATIN1)
        assert math.hypot(u, v) == pytest.approx(5.0)
        assert grib.grid_to_earth(3.0, -4.0, -97.5, HRRR_LOV, HRRR_LATIN1) == pytest.approx((3.0, -4.0))


class TestHrrrIdx:
    IDX = "\n".join([
        "1:0:d=2024030118:REFC:entire atmosphere:anl:",
        "2:1000:d=2024030118:HGT:500 mb:anl:",
        "3:2500:d=2024030118:UGRD:500 mb:anl:",
        "4:4000:d=2024030118:VGRD:500 mb:anl:",
        "5:5000:d=2024030118:HGT:500-1000 mb:anl:",
        "6:6000:d=2024030118:UGRD:850 mb:anl:",
    ])

    def test_byte_ranges_and_levels(self):
        rows = hrrr.parse_idx(self.IDX)
        assert rows[0] == ("HGT", 500.0, 1000, 2499)
        assert rows[1] == ("UGRD", 500.0, 2500, 3999)
        # The last record has no end: read to the end of the file.
        assert rows[-1] == ("UGRD", 850.0, 6000, None)

    def test_layers_and_non_pressure_levels_are_skipped(self):
        fields = [(f, lv) for f, lv, _, _ in hrrr.parse_idx(self.IDX)]
        assert ("HGT", 500.0) in fields
        assert all(lv in (500.0, 850.0) for _, lv in fields)
        assert len(fields) == 4


class TestIem:
    TEXT = ("station,valid,sknt,drct\n"
            "MHV,2024-03-01 18:15,10.00,270.00\n"
            "MHV,2024-03-01 18:35,M,M\n"
            "MHV,2024-03-01 18:55,0.00,0.00\n"
            "MHV,2024-03-01 21:15,20.00,180.00\n")

    def test_meteorological_convention(self):
        obs = metar.parse_iem(self.TEXT)
        assert len(obs) == 3                     # the missing row is skipped
        t, u, v = obs[0]
        assert t == datetime(2024, 3, 1, 18, 15, tzinfo=timezone.utc)
        # 10 kt FROM the west blows TOWARD the east.
        assert u == pytest.approx(10 * 0.514444)
        assert v == pytest.approx(0.0, abs=1e-9)
        assert obs[1][1:] == (0.0, 0.0)          # calm stays calm

    def test_window_mean(self):
        when = datetime(2024, 3, 1, 18, 30, tzinfo=timezone.utc)
        u, v, n = metar.surface_wind("MHV", when, window_min=30.0, text=self.TEXT)
        assert n == 2                             # 21:15 is outside the window
        assert u == pytest.approx(10 * 0.514444 / 2)

    def test_anchor_fades_from_surface_into_profile(self):
        src = WindSource(label="m", source="test", heights_msl=[630, 2000, 5000],
                         u=[8.0, 8.0, 8.0], v=[0.0, 0.0, 0.0])
        a = metar.anchor(src, 2.0, 0.0, site_elev=630.0, depth=300.0, label="KMHV")
        h = np.array(a.heights_msl)
        u = np.array(a.u)
        assert u[0] == pytest.approx(2.0)          # the surface obs at the ground
        assert np.interp(930.0, h, u) == pytest.approx(8.0)
        assert np.interp(780.0, h, u) == pytest.approx(5.0)   # half way
        assert "KMHV" in a.source


class TestUncertaintyFromSources:
    def _src(self, label, speed, frm):
        r = math.radians(frm)
        return WindSource(label=label, source="t", heights_msl=[630.0, 10000.0],
                          u=[-speed * math.sin(r)] * 2, v=[-speed * math.cos(r)] * 2)

    def test_one_source_is_the_floor_and_says_so(self):
        u = uncertainty.from_sources([self._src("a", 5, 270)], 630.0, 3000.0)
        assert u.sigma_speed == 2.0 and u.sigma_dir_deg == 15.0
        assert "placeholder" in u.source

    def test_two_sources_far_apart_raise_sigma_above_the_floor(self):
        # 4 and 12 m/s: sample sd of two values = |a-b|/sqrt(2) = 5.66 m/s.
        u = uncertainty.from_sources([self._src("a", 4, 270), self._src("b", 12, 270)],
                                     630.0, 3000.0)
        assert all(s == pytest.approx(8 / math.sqrt(2)) for _, s in u.sigma_speed)
        # 60 deg apart: circular sd = sqrt(-2 ln R), R = cos(30 deg).
        u2 = uncertainty.from_sources([self._src("a", 8, 240), self._src("b", 8, 300)],
                                      630.0, 3000.0)
        want = math.degrees(math.sqrt(-2 * math.log(math.cos(math.radians(30)))))
        assert all(s == pytest.approx(want, rel=1e-6) for _, s in u2.sigma_dir_deg)

    def test_agreeing_sources_stay_at_the_floor(self):
        u = uncertainty.from_sources([self._src("a", 6, 270), self._src("b", 6.5, 272)],
                                     630.0, 3000.0)
        assert all(s == 2.0 for _, s in u.sigma_speed)
        assert all(s == 15.0 for _, s in u.sigma_dir_deg)


try:
    import eccodes
except ImportError:  # optional: requirements-wind.txt
    eccodes = None


def _grib(name, values, lon0, lon1, level=850):
    h = eccodes.codes_grib_new_from_samples("regular_ll_pl_grib2")
    try:
        for k, v in dict(Ni=4, Nj=3, latitudeOfFirstGridPointInDegrees=36.0,
                         latitudeOfLastGridPointInDegrees=35.0,
                         longitudeOfFirstGridPointInDegrees=lon0,
                         longitudeOfLastGridPointInDegrees=lon1,
                         iDirectionIncrementInDegrees=0.5,
                         jDirectionIncrementInDegrees=0.5).items():
            eccodes.codes_set(h, k, v)
        eccodes.codes_set(h, "shortName", name)
        eccodes.codes_set(h, "level", level)
        eccodes.codes_set_values(h, values)
        return eccodes.codes_get_message(h)
    finally:
        eccodes.codes_release(h)


@pytest.mark.skipif(eccodes is None, reason="eccodes is optional (requirements-wind.txt)")
class TestGribDecode:
    # Row-major from (36 N, lon0), 0.5 deg spacing. FAR (35.35, -117.8) is
    # nearest (35.5, -118.0): row 1, column 1, index 5.
    VALUES = [float(i) for i in range(12)]

    @pytest.mark.parametrize("lon0,lon1", [(241.5, 243.0), (-118.5, -117.0)])
    def test_nearest_point_in_either_longitude_convention(self, lon0, lon1):
        blob = b"".join(_grib(n, self.VALUES, lon0, lon1) for n in ("u", "v", "gh"))
        out = grib.decode_messages(blob, 35.35, -117.8)
        assert out == {850.0: {"u": 5.0, "v": 5.0, "gh": 5.0}}

    def test_concatenated_messages_split_without_a_file(self):
        # ERA5 hands back one file of many messages; eccodes' own reader
        # refuses an in-memory buffer, which is why _split parses lengths.
        blob = b"".join(_grib("u", self.VALUES, 241.5, 243.0, level=lv) for lv in (500, 700, 850))
        assert len(grib._split(blob)) == 3
        with pytest.raises(ValueError):
            grib._split(blob[:-10])

    def test_geopotential_becomes_height(self):
        blob = _grib("z", [9.80665 * 1500.0] * 12, 241.5, 243.0)
        assert grib.decode_messages(blob, 35.35, -117.8)[850.0]["gh"] == pytest.approx(1500.0)

    def test_levels_below_ground_are_dropped(self):
        levels = {1000.0: {"gh": 100.0, "u": 1.0, "v": 1.0},
                  850.0: {"gh": 1500.0, "u": 2.0, "v": 0.0},
                  700.0: {"gh": 3100.0, "u": 4.0, "v": 0.0}}
        h, u, v = grib.profile_from_levels(levels, site_elev=630.0)
        assert h == [1500.0, 3100.0] and u == [2.0, 4.0]
