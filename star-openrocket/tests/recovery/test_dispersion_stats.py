"""Dispersion statistics and sampling, checked against closed forms.

A bivariate normal has known answers for everything the search map draws:
the p-containment ellipse has semi-axes k*sigma with k = sqrt(-2 ln(1-p)) and
holds a fraction p of the points; the highest-density region IS that
ellipse, so its area is 2*pi*s1*s2*(-ln(1-p)). The geodesy is WGS84's own
meridional radius, computed here from the ellipsoid constants.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from pydantic import ValidationError

from physics.dispersion import stats as S
from physics.dispersion.dists import Dist

S1, S2, ROT = 300.0, 100.0, math.radians(30.0)


@pytest.fixture(scope="module")
def cloud():
    rng = np.random.default_rng(7)
    a = rng.normal(0, S1, 20000)
    b = rng.normal(0, S2, 20000)
    # major axis at bearing 30 deg (clockwise from north)
    x = a * math.sin(ROT) + b * math.cos(ROT) + 1000.0
    y = a * math.cos(ROT) - b * math.sin(ROT) - 500.0
    return x, y


def inside(e, x, y):
    br = math.radians(e["bearing_major_deg"])
    maj = np.array([math.sin(br), math.cos(br)])
    mnr = np.array([maj[1], -maj[0]])
    d = np.vstack([x - e["center"][0], y - e["center"][1]]).T
    return (d @ maj / e["semi_major"]) ** 2 + (d @ mnr / e["semi_minor"]) ** 2 <= 1.0


class TestEllipse:
    @pytest.mark.parametrize("p", [0.5, 0.8, 0.95])
    def test_axes_bearing_and_containment(self, cloud, p):
        x, y = cloud
        e = S.ellipse(x, y, p)
        k = math.sqrt(-2.0 * math.log(1.0 - p))
        assert e["semi_major"] == pytest.approx(k * S1, rel=0.03)
        assert e["semi_minor"] == pytest.approx(k * S2, rel=0.03)
        assert e["bearing_major_deg"] == pytest.approx(30.0, abs=1.0)
        assert e["center"] == pytest.approx([1000.0, -500.0], abs=10.0)
        assert inside(e, x, y).mean() == pytest.approx(p, abs=0.01)
        assert S.polygon_area(e["polygon"]) == pytest.approx(e["area_m2"], rel=0.01)

    def test_sigma_summary(self, cloud):
        s = S.sigma_summary(*cloud)
        assert s["sigma_major"] == pytest.approx(S1, rel=0.02)
        assert s["sigma_minor"] == pytest.approx(S2, rel=0.02)
        assert s["sigma_radial"] == pytest.approx(math.hypot(S1, S2), rel=0.02)


class TestHdr:
    def test_area_matches_the_normal_ellipse(self, cloud):
        x, y = cloud
        h = S.hdr(x[:4000], y[:4000], [0.5, 0.8, 0.95])
        for lv in h["levels"]:
            want = 2.0 * math.pi * S1 * S2 * -math.log(1.0 - lv["p"])
            # KDE smooths by its bandwidth, which widens the area a little.
            assert lv["area_m2"] == pytest.approx(want, rel=0.12), lv["p"]
            assert lv["contours"], lv["p"]
            drawn = sum(S.polygon_area(c) for c in lv["contours"])
            assert drawn == pytest.approx(lv["area_m2"], rel=0.05)

    @pytest.mark.parametrize("p", [0.5, 0.8, 0.95])
    def test_two_clusters_match_the_exact_mixture(self, p):
        # The reason HDR exists: a nominal cluster and a far failure cluster
        # (75/25, sigma 100 m, 3 km apart). The exact region is computed from
        # the mixture's own density. A kernel sized from the whole cloud's
        # spread drew 2.4x this area at 95 % -- the field between the clusters.
        rng = np.random.default_rng(1)
        x = np.concatenate([rng.normal(0, 100, 1500), rng.normal(3000, 100, 500)])
        y = rng.normal(0, 100, 2000)

        def f(px, py):
            g = lambda mx: np.exp(-((px - mx) ** 2 + py ** 2) / 2e4) / (2e4 * math.pi)  # noqa: E731
            return 0.75 * g(0.0) + 0.25 * g(3000.0)

        r = np.random.default_rng(9)
        c = r.random(400000) < 0.75
        d = f(np.where(c, r.normal(0, 100, c.size), r.normal(3000, 100, c.size)),
              r.normal(0, 100, c.size))
        gx, gy = np.linspace(-600, 3600, 1400), np.linspace(-600, 600, 400)
        exact = ((f(*np.meshgrid(gx, gy)) >= np.quantile(d, 1 - p)).sum()
                 * (gx[1] - gx[0]) * (gy[1] - gy[0]))

        lv = S.hdr(x, y, [p])["levels"][0]
        # At 50 % the threshold sits exactly at the small cluster's peak
        # (0.75 e^-ln3 = 0.25), so only from 80 % must it be its own region.
        if p >= 0.8:
            assert len(lv["contours"]) == 2
        assert lv["area_m2"] == pytest.approx(exact, rel=0.10)

    def test_no_spread_is_a_note_not_an_error(self):
        h = S.hdr(np.zeros(100), np.zeros(100), [0.5])
        assert h["levels"] == [] and h["note"]


class TestSearchGrid:
    def test_ranked_and_cumulative(self, cloud):
        g = S.search_grid(*cloud, cell=100.0)
        ps = [c["p"] for c in g]
        assert ps == sorted(ps, reverse=True)
        assert g[-1]["cum"] >= 0.99
        assert g[-1]["cum"] == pytest.approx(sum(ps))
        assert all(c["x1"] - c["x0"] == 100.0 for c in g)

    def test_counts_are_exact(self):
        x = np.array([10.0, 20.0, 30.0, 150.0, -5.0])
        y = np.array([10.0, 20.0, 30.0, 10.0, 5.0])
        g = S.search_grid(x, y, cell=100.0, cover=1.0)
        assert (g[0]["x0"], g[0]["y0"], g[0]["p"]) == (0.0, 0.0, 0.6)
        assert {(c["x0"], c["p"]) for c in g[1:]} == {(100.0, 0.2), (-100.0, 0.2)}


class TestGeodesy:
    def test_one_kilometre_north_at_far(self):
        # WGS84 meridional radius M = a(1-e2)/(1-e2 sin^2)^1.5 at 35.35 N.
        a, e2 = 6378137.0, 6.69437999014e-3
        s2 = math.sin(math.radians(35.35)) ** 2
        M = a * (1 - e2) / (1 - e2 * s2) ** 1.5
        lat, lon = S.to_latlon(0.0, 1000.0, 35.35, -117.8)
        assert float(lat) - 35.35 == pytest.approx(math.degrees(1000.0 / M), rel=1e-9)
        assert float(lon) == pytest.approx(-117.8)
        # ~110.9 km per degree of latitude there: a sanity number anyone can check.
        assert 1000.0 / (float(lat) - 35.35) == pytest.approx(110_950, rel=0.002)

    def test_round_trip(self):
        x, y = np.array([-3000.0, 0.0, 2500.0]), np.array([1200.0, -800.0, 0.0])
        lat, lon = S.to_latlon(x, y, 35.35, -117.8)
        x2, y2 = S.to_enu(lat, lon, 35.35, -117.8)
        assert x2 == pytest.approx(x, abs=1e-6) and y2 == pytest.approx(y, abs=1e-6)


def test_spearman_matches_scipy():
    from scipy.stats import spearmanr
    rng = np.random.default_rng(3)
    a = rng.normal(size=300)
    b = a ** 3 + rng.normal(scale=0.5, size=300)
    b[::10] = b[0]                         # ties
    assert S.spearman(a, b) == pytest.approx(spearmanr(a, b).statistic, abs=1e-12)
    assert S.spearman(a, np.ones(300)) == 0.0


class TestDist:
    rng = np.random.default_rng(0)

    def test_source_is_required(self):
        with pytest.raises(ValidationError):
            Dist(dist="normal", mean=1.0, sd=0.1)          # type: ignore[call-arg]
        with pytest.raises(ValidationError):
            Dist(dist="normal", mean=1.0, sd=0.1, source="")

    def test_normal_sd_frac(self):
        d = Dist(dist="normal", mean=3000.0, sd_frac=0.15, source="t")
        s = d.sample(self.rng, 40000)
        assert d.sigma == 450.0
        assert s.std() == pytest.approx(450.0, rel=0.02)

    def test_truncnormal_stays_in_bounds(self):
        d = Dist(dist="truncnormal", mean=89.0, sd=2.0, low=0.0, high=90.0, source="t")
        s = d.sample(self.rng, 20000)
        assert s.max() <= 90.0 and s.min() >= 0.0
        # The half-normal above the mean is cut at 0.5 sd: P(< 90) = Phi(0.5).
        assert (s < 89.0).mean() == pytest.approx(0.5 / 0.6915, abs=0.01)

    def test_uniform_sigma_is_range_over_root_12(self):
        d = Dist(dist="uniform", low=1.3, high=2.2, source="t")
        assert d.sigma == pytest.approx(0.9 / math.sqrt(12))
        assert d.sample(self.rng, 40000).std() == pytest.approx(d.sigma, rel=0.02)
        assert d.nominal == pytest.approx(1.75)

    def test_circular_covers_the_compass(self):
        d = Dist(dist="circular", source="not recorded")
        s = d.sample(self.rng, 40000)
        assert s.min() >= 0.0 and s.max() < 360.0
        assert np.histogram(s, bins=8, range=(0, 360))[0].min() > 4500

    def test_discrete_weights(self):
        d = Dist(dist="discrete", values=[1.0, 2.0], weights=[3, 1], source="t")
        assert (d.sample(self.rng, 40000) == 1.0).mean() == pytest.approx(0.75, abs=0.01)

    def test_fixed_does_not_vary(self):
        d = Dist(dist="fixed", value=5.0, source="t")
        assert not d.varies and d.sigma == 0.0
        assert set(d.sample(self.rng, 10)) == {5.0}
