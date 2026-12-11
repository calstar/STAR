"""The dispersion's flight, checked against hand calculation and the
deterministic descent -- not against itself.

* A fixed-input run must land every sample on the one point the
  deterministic descent (`/api/drift`'s solver) gives, plus the ascent's
  wind advection: the Monte Carlo adds spread, never a bias.
* The landing distance under a constant wind is W x (ascent time + descent
  time), the descent time integrated here by hand from ISA density.
* A wind error fully correlated in height moves the landing by sigma_w x
  the time aloft; one uncorrelated per 100 m level mostly cancels.
* Sign conventions: a rail tilted toward 090 puts apogee east; a wind from
  270 lands the rocket east; weathercocking turns the rocket INTO the wind.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from physics.dispersion import DispersionSpec, run_dispersion
from physics.schema import Config, ConstantWind, Device, Trigger, TriggerKind, Vehicle
from physics.site import FAR_ELEV_M
from physics.solver import integrate

G0 = 9.80665
H = 3000.0
M = 15.0
CDS = 4.0
W = 5.0


def fixed(v, unit=""):
    return {"dist": "fixed", "value": v, "unit": unit, "source": "test"}


def spec(**over):
    """A run with nothing uncertain unless a test says so."""
    s = {
        "name": "test",
        "vehicle": {"mass": fixed(M, "kg"), "d_body": 0.05, "l_body": 0.5},
        "parachutes": [{"name": "main", "CdS": fixed(CDS, "m^2"), "D0": 2.5}],
        "rail": {"inclination": fixed(90.0), "heading": fixed(0.0)},
        "ascent": {"model": "arc", "apogee": fixed(H, "m"), "v_off_rail": fixed(25.0),
                   "weathercock_gain": fixed(0.0), "arc_factor": fixed(1.0)},
        "wind": {"sources": [{"label": "w", "source": "test", "heights_msl": [0.0, 20000.0],
                              "u": [W, W], "v": [0.0, 0.0]}],
                 "uncertainty": {"mode": "components", "sigma_speed": 0.0, "sigma_dir_deg": 0.0,
                                 "source": "test"}},
        "n": 20, "seed": 1, "sensitivity": False,
    }
    for k, v in over.items():
        cur = s
        *path, last = k.split("__")
        for p in path:
            cur = cur[p]
        cur[last] = v
    return DispersionSpec.model_validate(s)


def isa_rho(h_msl):
    T = 288.15 - 0.0065 * h_msl
    p = 101325.0 * (T / 288.15) ** (G0 / (287.05287 * 0.0065))
    return p / (287.05287 * T)


def hand_descent_time(h_agl, m, cds):
    """t = integral dz / v_t(z), v_t = sqrt(2 m g / (rho CdS)), ISA from FAR."""
    z = np.linspace(0.0, h_agl, 3001)
    vt = np.sqrt(2.0 * m * G0 / (isa_rho(FAR_ELEV_M + z) * cds))
    return float(np.trapezoid(1.0 / vt, z))


@pytest.fixture(scope="module")
def calm_run():
    return run_dispersion(spec())


def test_fixed_inputs_land_every_sample_on_the_deterministic_point(calm_run):
    r = calm_run
    assert r.n_ok == 20
    assert np.ptp(r.x) < 1e-6 and np.ptp(r.y) < 1e-6
    # The deterministic descent: the same vehicle, arriving at apogee moving
    # with the wind, under the same constant wind.
    det = integrate(Config(
        vehicle=Vehicle(m=M, h_a=H, d_body=0.05, l_body=0.5, v_lat=W, v_lat_dir=90.0),
        devices=[Device(name="main", CdS=CDS, D0=2.5, m_c=0.0,
                        trigger=Trigger(kind=TriggerKind.TIME, value=1.0))],
        wind=ConstantWind(speed=W, direction=270.0)), "axial")
    advection = W * math.sqrt(2.0 * H / G0)
    assert r.x[0] == pytest.approx(advection + det.traj.x[-1], abs=1.0)
    assert r.y[0] == pytest.approx(0.0, abs=1e-6)
    assert r.t_descent[0] == pytest.approx(det.t_ground, rel=1e-6)


def test_the_canopy_opens(calm_run):
    # Guards the zero-airspeed apogee deploy: a rocket drifting with the wind
    # has ~1e-16 m/s of airspeed there, and the canopy used to never inflate
    # (25 s from 3 km, 228 m/s at impact) with no error -- and the
    # deterministic comparison above agreed, because it had the same bug.
    v_t = math.sqrt(2.0 * M * G0 / (isa_rho(FAR_ELEV_M) * CDS))
    assert calm_run.v_impact[0] == pytest.approx(v_t, rel=0.05)
    assert not any("did not inflate" in w for w in calm_run.warnings)


def test_landing_matches_the_hand_calculation(calm_run):
    t_d = hand_descent_time(H, M, CDS)
    t_a = math.sqrt(2.0 * H / G0)
    want = W * (t_a + t_d)
    # The solver also carries the small axial airframe drag and the opening
    # transient from rest at apogee; both are well under 2 %.
    assert calm_run.t_descent[0] == pytest.approx(t_d, rel=0.02)
    assert calm_run.x[0] == pytest.approx(want, rel=0.02)


def _sigma_along(r):
    return float(np.std(r.x)), float(np.std(r.y))


def test_correlated_wind_error_moves_the_landing_by_sigma_times_time_aloft():
    sw = 2.0
    r = run_dispersion(spec(wind__uncertainty={"mode": "components", "sigma_speed": sw,
                                               "sigma_dir_deg": 0.0, "corr_length_m": 1e7,
                                               "source": "test"}, n=400))
    t_total = math.sqrt(2.0 * H / G0) + float(np.mean(r.t_descent))
    sx, sy = _sigma_along(r)
    # A uniform offset dW moves both the ascent advection and the drift;
    # 400 samples estimate a sigma to ~3.5 %.
    assert sx == pytest.approx(sw * t_total, rel=0.12)
    assert sy == pytest.approx(sw * t_total, rel=0.12)


def test_uncorrelated_wind_error_mostly_cancels():
    base = {"mode": "components", "sigma_speed": 2.0, "sigma_dir_deg": 0.0, "source": "test"}
    corr = run_dispersion(spec(wind__uncertainty={**base, "corr_length_m": 1e7}, n=300))
    indep = run_dispersion(spec(wind__uncertainty={**base, "corr_length_m": 1.0}, n=300))
    # ~30 independent 100 m levels: the spread falls by roughly sqrt(30).
    assert np.std(indep.x) < 0.35 * np.std(corr.x)


def test_rail_heading_ring_and_direction():
    ring = run_dispersion(spec(rail={"inclination": fixed(85.0),
                                     "heading": {"dist": "circular", "source": "test"}},
                               wind__sources=[{"label": "calm", "source": "t", "heights_msl": [0, 20000],
                                               "u": [0, 0], "v": [0, 0]}], n=60))
    radius = np.hypot(ring.apogee_x, ring.apogee_y)
    assert radius == pytest.approx(np.full(60, 2.0 * H * math.tan(math.radians(5.0))), rel=1e-9)
    east = run_dispersion(spec(rail={"inclination": fixed(85.0), "heading": fixed(90.0)}, n=5))
    assert east.apogee_x[0] > 400.0 and abs(east.apogee_y[0]) < 1e-6 + 0.0


def test_wind_from_the_west_lands_east_and_weathercocking_turns_into_it(calm_run):
    assert calm_run.x[0] > 0.0
    wc = run_dispersion(spec(ascent__weathercock_gain=fixed(1.0), n=5))
    # Tilt -k W / v_rail = -0.2 rad: the apogee moves 2 h (0.2) = 1200 m upwind.
    assert wc.apogee_x[0] == pytest.approx(calm_run.apogee_x[0] - 2.0 * H * W / 25.0, rel=1e-6)


def test_scenarios_are_drawn_in_proportion_and_ballistic_falls_fast():
    r = run_dispersion(spec(scenarios=[
        {"name": "ok", "kind": "nominal", "weight": 0.7},
        {"name": "bal", "kind": "ballistic", "weight": 0.3}], n=400))
    frac = float(np.mean(r.scenario == 1))
    assert abs(frac - 0.3) < 4.0 * math.sqrt(0.3 * 0.7 / 400)
    assert r.t_descent[r.scenario == 1].max() < 0.3 * r.t_descent[r.scenario == 0].min()


def test_same_seed_same_answer_and_workers_do_not_change_it():
    s = spec(wind__uncertainty={"mode": "speed_dir", "sigma_speed": 2.0, "sigma_dir_deg": 15.0,
                                "source": "test"},
             vehicle__mass={"dist": "normal", "mean": M, "sd_frac": 0.03, "source": "t"}, n=40)
    a = run_dispersion(s)
    b = run_dispersion(s)
    c = run_dispersion(s, workers=2)
    assert np.array_equal(a.x, b.x) and np.array_equal(a.x, c.x)
    d = run_dispersion(s.model_copy(update={"seed": 2}))
    assert not np.array_equal(a.x, d.x)


def test_sensitivity_finds_the_only_input_that_varies():
    r = run_dispersion(spec(vehicle__mass={"dist": "uniform", "low": 10.0, "high": 20.0, "source": "t"},
                            n=30, sensitivity=True, n_sensitivity=30))
    rows = {s["group"]: s for s in r.sensitivity}
    top = max(r.sensitivity, key=lambda s: s["sigma_radial"])
    assert "mass" in top["group"].lower()
    assert top["variance_share"] == pytest.approx(1.0)
    assert all(s["sigma_radial"] < 1e-6 for g, s in rows.items() if s is not top)
