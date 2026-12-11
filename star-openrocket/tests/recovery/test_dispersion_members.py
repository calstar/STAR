"""Sampled wind members: each Monte Carlo sample flies one whole atmosphere.

* Two members, a calm one and a 6 m/s westerly, weighted 1:3, no other
  uncertainty: the landings fall on exactly two points -- the calm drift
  and the windy one -- in proportion 1:3, and the windy point is where a
  constant-wind run lands.
* 'blend' with the same two sources is one point between them, as before.
* The sensitivity pass names the member as a group.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from pydantic import ValidationError

from physics.dispersion import DispersionSpec, run_dispersion


def fixed(v):
    return {"dist": "fixed", "value": v, "source": "test"}


def src(label, u, weight=1.0):
    return {"label": label, "source": "test", "heights_msl": [0.0, 20000.0],
            "u": [u, u], "v": [0.0, 0.0], "weight": weight}


def spec(members, sources, n=400, mass=None, **kw):
    return DispersionSpec.model_validate({
        "name": "members",
        "vehicle": {"mass": mass or fixed(15.0), "d_body": 0.1, "l_body": 1.5},
        "parachutes": [{"name": "main", "CdS": fixed(4.0), "D0": 2.0}],
        "rail": {"inclination": fixed(90.0), "heading": fixed(0.0)},
        "ascent": {"model": "arc", "apogee": fixed(2000.0), "v_off_rail": fixed(25.0),
                   "weathercock_gain": fixed(0.0), "arc_factor": fixed(1.0)},
        "wind": {"sources": sources, "members": members,
                 "uncertainty": {"mode": "components", "sigma_speed": 0.0, "sigma_dir_deg": 0.0,
                                 "source": "test"}},
        "n": n, "seed": 5, "sensitivity": False, **kw})


def test_each_sample_flies_one_member_in_proportion():
    r = run_dispersion(spec("sample", [src("calm", 0.0, 1.0), src("west", 6.0, 3.0)]))
    pts = np.unique(np.round(r.x, 6))
    assert len(pts) == 2
    windy = r.x > 1.0
    assert abs(windy.mean() - 0.75) < 4 * math.sqrt(0.75 * 0.25 / 400)
    assert np.allclose(r.x[~windy], 0.0, atol=1e-6)
    alone = run_dispersion(spec("blend", [src("west", 6.0)], n=1))
    assert r.x[windy][0] == pytest.approx(alone.x[0], rel=1e-9)
    assert np.array_equal(r.inputs["wind.member"][windy], np.ones(windy.sum()))


def test_blend_is_still_one_point_between():
    r = run_dispersion(spec("blend", [src("calm", 0.0, 1.0), src("west", 6.0, 3.0)], n=5))
    one = run_dispersion(spec("blend", [src("mean", 4.5)], n=1))
    assert np.ptp(r.x) < 1e-6 and r.x[0] == pytest.approx(one.x[0], rel=1e-9)


def test_the_member_is_a_sensitivity_group_and_held_at_the_medoid_otherwise():
    r = run_dispersion(spec("sample", [src("a", 0.0), src("b", 3.0), src("c", 7.0)], n=30,
                            mass={"dist": "uniform", "low": 10.0, "high": 20.0, "source": "test"},
                            sensitivity=True, n_sensitivity=30))
    rows = {row["group"]: row for row in r.sensitivity}
    assert rows["Wind: which atmosphere (member / day)"]["sigma_radial"] > 10.0
    # Varying mass alone flies the medoid (b, 3 m/s) every time: the spread
    # is the mass's, a few per cent of b's drift, not a jump between members.
    b = run_dispersion(spec("blend", [src("b", 3.0)], n=1)).x[0]
    assert rows["Descent mass"]["sigma_radial"] < 0.2 * b


def test_sampling_needs_two_members_and_no_time_offset():
    with pytest.raises(ValidationError):
        spec("sample", [src("only", 1.0)])
