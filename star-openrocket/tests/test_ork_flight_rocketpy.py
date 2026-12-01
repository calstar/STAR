"""The OpenRocket tab's rocket, flown, against OpenRocket's own flights of it.

Each packaged example ``.ork`` carries the simulations OpenRocket 24.12 ran on it:
the configuration, the launch conditions (1 m vertical rod, sea level, ISA) and the
results -- max altitude, max velocity, rod-exit velocity, time to apogee. Those are
an independent oracle: a different integrator (OpenRocket's RK4, not RocketPy's)
on the same rocket, and nothing in this repo computed them.

The ascent stops at apogee and does not open a parachute early, so a simulation
whose charge fires before apogee is not comparable and is skipped; OpenRocket
flags it itself (``optimumdelay`` > the motor's delay, "too short delay").

Needs RocketPy (requirements-flight.txt); skipped without it, like the CAD flight.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("rocketpy")

from fastapi.testclient import TestClient  # noqa: E402
from orweb import read_ork  # noqa: E402
from orweb.api import PACKAGED_EXAMPLES  # noqa: E402

from backend import main  # noqa: E402
from backend.ork_flight import fly, rocket_model  # noqa: E402

client = TestClient(main.app)


def _simulations():
    out = []
    for path in sorted(PACKAGED_EXAMPLES.glob("*.ork")):
        doc = read_ork(path.read_bytes())
        xml = " ".join(doc["ork"]["extra"])
        for sim in re.findall(r"<simulation.*?</simulation>", xml, re.S):
            cond = sim.split("<flightdata")[0]
            fd = dict(re.findall(r'(\w+)="([\d.eE+-]+)"', re.search(r"<flightdata([^>]*)>", sim).group(1)))
            out.append(
                pytest.param(
                    path.stem,
                    re.search(r"<configid>(.*?)</configid>", cond).group(1),
                    float(re.search(r"<launchrodlength>(.*?)</launchrodlength>", cond).group(1)),
                    {k: float(v) for k, v in fd.items()},
                    id=f"{path.stem}/{re.search(r'<name>(.*?)</name>', sim).group(1)}",
                )
            )
    return out


def _example(name: str) -> dict:
    return read_ork((PACKAGED_EXAMPLES / f"{name}.ork").read_bytes(), keep_simulations=False)


FLYABLE = {"A simple model rocket", "Clustered motors", "ARC payload rocket"}


@pytest.mark.parametrize("name, config_id, rod, openrocket", _simulations())
def test_the_ascent_matches_openrockets_own_flight(name, config_id, rod, openrocket):
    if name not in FLYABLE:
        pytest.skip("refused by design (tube fins / staging): test_ork_flight.py checks the refusal")
    doc = _example(name)
    model = rocket_model(doc, config_id)
    if model.ejection_delay is not None and model.ejection_delay < openrocket["optimumdelay"] - 0.5:
        pytest.skip("OpenRocket opened the parachute before apogee; the ascent does not")
    r = fly(model, rail_length=rod, inclination=90.0, heading=90.0, elevation=0.0, latitude=45.0, longitude=0.0)
    # Measured on all eleven comparable flights: apogee +0.2..+1.8 %, max speed
    # within 0.3 m/s, rod exit 1-4 % low (RocketPy has no rail-button friction
    # model either, but launches from rest a fraction differently).
    assert r.apogee == pytest.approx(openrocket["maxaltitude"], rel=0.03)
    assert r.max_speed == pytest.approx(openrocket["maxvelocity"], rel=0.02)
    assert r.out_of_rail_velocity == pytest.approx(openrocket["launchrodvelocity"], rel=0.06)
    assert r.apogee_time == pytest.approx(openrocket["timetoapogee"], rel=0.05)


def test_rocketpys_static_margin_is_the_tabs():
    """RocketPy computes its own CP from the surfaces it is handed; it has to be the
    tab's Barrowman CP, or the flight's stability is not the rocket on screen."""
    for name in sorted(FLYABLE):
        model = rocket_model(_example(name))
        r = fly(model, rail_length=1.0, inclination=90.0, elevation=0.0)
        assert r.stability_margin_rocketpy[0] == pytest.approx(r.stability_margin_ours[0], abs=0.05), name


def test_the_endpoint_flies_and_brings_it_down():
    doc = _example("A simple model rocket")
    r = client.post("/api/ork-flight", json={"document": doc, "inclination": 90.0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["apogee"] > 100 and body["motor"]["name"] == "Estes C6"
    assert len(body["samples"]) > 100
    d = body["descent"]
    assert d["config"]["vehicle"]["h_a"] == pytest.approx(body["apogee"])
    n = d["nominal"]
    # OpenRocket's simulation 5 of this rocket lands at 4.57 m/s after 84.4 s, at sea level;
    # FAR is ~600 m up, where the thinner air brings it down a little faster.
    assert 3.5 < n["impactVelocity"] < 5.5
    assert n["flightTime"] == pytest.approx(84.4, rel=0.15)


def test_the_endpoint_refuses_what_it_cannot_fly():
    r = client.post("/api/ork-flight", json={"document": _example("Tube fin rocket")})
    assert r.status_code == 422 and "tube fins" in r.json()["detail"]
    r = client.post("/api/ork-flight", json={"document": _example("A simple model rocket"), "configId": "nope"})
    assert r.status_code == 422 and "nope" in r.json()["detail"]
