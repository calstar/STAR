"""Canopies on one line: the far-wake model, checked against its own limits
and a hand calculation, and the runner's opt-in gate.

* Small disc on the axis: the mean deficit is the centreline deficit
  C (x/theta)^(-2/3). Large disc: it is the wake's whole deficit flux,
  u0 * pi r_half^2 / ln 2, spread over the disc.
* The 2026-05-03 rigging (60 in Iris Ultra 40 ft above a 48 in): the upper
  canopy keeps 51-78 % of its drag in line for C = 2.2 ... 1.0 (estimated by
  hand before this model existed).
* No line positions -> nothing drawn, bit-identical. Alignment 0 -> no loss,
  and every other draw unchanged.
* With the wake, the descent time is the hand-integrated one at the reduced
  drag area; only the upper canopy pays.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from physics.dispersion import DispersionSpec, run_dispersion
from physics.dispersion import wake as W

FT2 = 0.09290304
G0 = 9.80665


def test_small_disc_sees_the_centreline_deficit():
    cds, x, c = 2.5, 15.0, 1.6
    theta = math.sqrt(cds / (2 * math.pi))
    d, clamped = W.far_wake_deficit(cds, x, 1e-8, c)
    assert not clamped
    assert d == pytest.approx(c * (x / theta) ** (-2 / 3), rel=1e-6)


def test_large_disc_shares_the_deficit_flux():
    cds, x, c, area = 2.5, 15.0, 1.6, 5000.0
    theta = math.sqrt(cds / (2 * math.pi))
    s = x / theta
    rh = W.R_HALF * theta * s ** (1 / 3)
    flux = c * s ** (-2 / 3) * math.pi * rh ** 2 / math.log(2)
    d, _ = W.far_wake_deficit(cds, x, area, c)
    assert d == pytest.approx(flux / area, rel=1e-6)


def test_deficit_falls_as_distance_to_the_minus_two_thirds_on_axis():
    a, _ = W.far_wake_deficit(2.5, 10.0, 1e-8, 1.6)
    b, _ = W.far_wake_deficit(2.5, 20.0, 1e-8, 1.6)
    assert b / a == pytest.approx(2 ** (-2 / 3), rel=1e-6)


def test_the_lost_rocket_rigging_matches_the_hand_estimate():
    # Estimated by hand before this model existed, with (C, R) paired as
    # (1.0, 0.6), (1.6, 0.8), (2.2, 1.0): 78, 64, 51 % of drag kept.
    cds48 = 2.2 * 12.1771 * FT2
    for c, r, want in ((1.0, 0.6, 0.78), (1.6, 0.8, 0.64), (2.2, 1.0, 0.51)):
        d, _ = W.far_wake_deficit(cds48, 40 * 0.3048, 19.0267 * FT2, c, r)
        assert (1 - d) ** 2 == pytest.approx(want, abs=0.01), c
    # The model (R fixed at 0.8) over its default C range: 53-77 %.
    kept = [W.drag_factors([(cds48, 0.0, 12.1771 * FT2), (1.0, 40 * 0.3048, 19.0267 * FT2)],
                           c, 1.0)[0][1] for c in (1.0, 2.2)]
    assert kept == pytest.approx([0.766, 0.526], abs=0.005)


def test_only_canopies_above_pay_and_unplaced_ones_do_not_interact():
    f, _ = W.drag_factors([(2.0, 0.0, 1.0), (2.0, 10.0, 1.0), (2.0, None, 1.0)], 1.6, 1.0)
    assert f[0] == 1.0 and f[2] == 1.0 and f[1] < 1.0
    g, _ = W.drag_factors([(2.0, 10.0, 1.0), (2.0, 0.0, 1.0)], 1.6, 1.0)
    assert g[1] == 1.0 and g[0] == pytest.approx(f[1])


def test_near_field_is_held_and_says_so():
    d1, c1 = W.far_wake_deficit(2.5, 0.1, 1.0, 1.6)
    d2, c2 = W.far_wake_deficit(2.5, 0.2, 1.0, 1.6)
    assert c1 and c2 and d1 == d2


# -- the runner -----------------------------------------------------------------

M, H, CDS_LO, CDS_HI, SEP = 18.0, 3000.0, 2.0, 4.0, 12.0


def fixed(v, unit=""):
    return {"dist": "fixed", "value": v, "unit": unit, "source": "test"}


def spec(pos_lo=None, pos_hi=None, wake=None, n=8):
    s = {
        "name": "wake test",
        "vehicle": {"mass": {"dist": "normal", "mean": M, "sd_frac": 0.02, "source": "test"},
                    "d_body": 0.15, "l_body": 2.0},
        "parachutes": [
            {"name": "lower", "CdS": fixed(CDS_LO, "m^2"), "D0": 1.2, "line_position_m": pos_lo},
            {"name": "upper", "CdS": fixed(CDS_HI, "m^2"), "D0": 1.5, "line_position_m": pos_hi}],
        "rail": {"inclination": fixed(90.0), "heading": fixed(0.0)},
        "ascent": {"model": "arc", "apogee": fixed(H, "m"), "v_off_rail": fixed(25.0),
                   "weathercock_gain": fixed(0.0), "arc_factor": fixed(1.0)},
        "wind": {"sources": [{"label": "w", "source": "test", "heights_msl": [0.0, 20000.0],
                              "u": [4.0, 4.0], "v": [0.0, 0.0]}],
                 "uncertainty": {"mode": "speed_dir", "sigma_speed": 1.0, "sigma_dir_deg": 10.0,
                                 "source": "test"}},
        "n": n, "seed": 3, "sensitivity": False,
    }
    if wake is not None:
        s["wake"] = wake
    return DispersionSpec.model_validate(s)


def test_no_positions_is_bit_identical_and_one_position_is_too():
    base = run_dispersion(spec())
    one = run_dispersion(spec(pos_hi=SEP))
    assert "wake.coef" not in base.inputs and "wake.coef" not in one.inputs
    assert np.array_equal(base.x, one.x) and np.array_equal(base.y, one.y)


def test_alignment_zero_changes_nothing_and_keeps_the_other_draws():
    base = run_dispersion(spec())
    off = run_dispersion(spec(0.0, SEP, wake={"alignment": fixed(0.0),
                                              "coef": {"dist": "uniform", "low": 1.0, "high": 2.2,
                                                       "source": "test"}}))
    assert "wake.coef" in off.inputs
    assert np.array_equal(base.inputs["mass"], off.inputs["mass"])
    assert np.allclose(base.x, off.x, rtol=0, atol=1e-9)


def _hand_descent(cds):
    z = np.linspace(0.0, H, 3001)
    from physics.site import FAR_ELEV_M
    T = 288.15 - 0.0065 * (FAR_ELEV_M + z)
    rho = 101325.0 * (T / 288.15) ** (G0 / (287.05287 * 0.0065)) / (287.05287 * T)
    return float(np.trapezoid(1.0 / np.sqrt(2 * M * G0 / (rho * cds)), z))


def test_the_wake_shortens_the_descent_by_the_upper_canopys_loss():
    w = {"alignment": fixed(1.0), "coef": fixed(1.6)}
    on = run_dispersion(spec(0.0, SEP, wake=w, n=1))
    f = W.drag_factors([(CDS_LO, 0.0, math.pi * 1.2 ** 2 / 4),
                        (CDS_HI, SEP, math.pi * 1.5 ** 2 / 4)], 1.6, 1.0)[0]
    assert f[0] == 1.0 and 0.4 < f[1] < 0.95
    m = float(on.inputs["mass"][0])
    want = _hand_descent(CDS_LO + f[1] * CDS_HI) * math.sqrt(M / m)
    assert on.t_descent[0] == pytest.approx(want, rel=0.02)
    off = run_dispersion(spec(n=1))
    assert on.t_descent[0] < 0.95 * off.t_descent[0]


def test_wake_is_a_sensitivity_group_when_active():
    s = spec(0.0, SEP).model_copy(update={"sensitivity": True, "n_sensitivity": 10, "n": 10})
    r = run_dispersion(s)
    assert any(row["group"] == "Wake between canopies" for row in r.sensitivity)
