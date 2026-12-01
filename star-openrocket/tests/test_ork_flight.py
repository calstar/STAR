"""The OpenRocket tab's rocket, read into the flight's inputs (backend/ork_flight.py).

No RocketPy here: this is the conversion, and it runs in the main gate. The flight
itself, against OpenRocket's own simulations, is test_ork_flight_rocketpy.py.

Every expectation is read off the document or OpenRocket's own analysis of it,
never off the converter, so a converter that drops or rescales something fails.
"""

from __future__ import annotations

import copy
import math

import pytest
from orweb import read_ork
from orweb.api import PACKAGED_EXAMPLES, Conditions, analyze_document

from backend.ork_flight import NotFlyable, descent_config, rocket_model


def example(name: str) -> dict:
    return read_ork((PACKAGED_EXAMPLES / f"{name}.ork").read_bytes(), keep_simulations=False)


def find(component: dict, ctype: str) -> dict:
    if component["type"] == ctype:
        return component
    for ch in component.get("children", []):
        hit = find(ch, ctype)
        if hit:
            return hit
    return {}


def num(v) -> float:
    """A param's number: plain, or {"value": ..., "auto": ...} when it can be automatic."""
    return float(v["value"] if isinstance(v, dict) else v)


def config_with(doc: dict, designation: str, delay: float) -> str:
    for c in doc["motorConfigs"]:
        m = next(iter(c["motors"].values()))
        if m["designation"] == designation and m.get("delay") == delay:
            return c["id"]
    raise AssertionError(f"no {designation}-{delay} configuration")


def test_surfaces_are_the_drawn_nose_and_fins():
    doc = example("A simple model rocket")
    model = rocket_model(doc)
    kinds = [s.kind for s in model.surfaces]
    assert kinds == ["nose", "trapezoidal_fins"]

    nose = find(doc["rocket"], "nosecone")["params"]
    fins = find(doc["rocket"], "trapezoidfinset")["params"]
    n, f = model.surfaces
    assert n.args["length"] == pytest.approx(num(nose["length"]))
    assert n.args["kind"] == "ogive"
    assert f.args["n"] == int(num(fins["instancecount"]))
    assert f.args["root_chord"] == pytest.approx(num(fins["rootchord"]))
    assert f.args["tip_chord"] == pytest.approx(num(fins["tipchord"]))
    assert f.args["span"] == pytest.approx(num(fins["height"]))
    assert f.args["sweep_length"] == pytest.approx(num(fins["sweeplength"]))
    # Where the tab's own analysis puts the fin set (its root's leading edge).
    rows = {r["type"]: r for r in analyze_document(doc)["components"]}
    assert f.args["position"] == pytest.approx(rows["trapezoidfinset"]["x"])
    assert n.args["position"] == pytest.approx(rows["nosecone"]["x"]) == 0.0


def test_mass_cg_and_drag_are_the_tabs_own():
    doc = example("A simple model rocket")
    model = rocket_model(doc)
    a = analyze_document(doc, Conditions(mach=0.3))
    assert model.structure_mass == pytest.approx(a["cgEmpty"]["mass"])
    assert model.structure_cg == pytest.approx(a["cgEmpty"]["x"])
    assert 2 * model.radius == pytest.approx(a["reference"]["length"])
    assert dict(map(tuple, model.drag))[0.3] == pytest.approx(a["cd"]["total"])
    assert model.cp_at(0.3) == pytest.approx(a["cp"]["x"])
    # Pitch, yaw, roll -- RocketPy's order -- from the tab's structure inertia.
    s = a["inertia"]["structure"]
    assert model.inertia == pytest.approx((s["Iyy"], s["Izz"], s["Ixx"]))
    # What comes down is the structure plus the spent casing.
    assert model.burnout_mass == pytest.approx(a["inertia"]["burnout"]["mass"])


def test_a_cluster_flies_as_one_motor_with_every_motors_thrust_and_mass():
    doc = example("Clustered motors")
    model = rocket_model(doc)
    a = analyze_document(doc)
    (row,) = a["motors"]
    assert row["count"] == 4
    assert model.motor_label.endswith("x4")
    assert model.motor.launch_mass == pytest.approx(4 * row["launchMass"])
    assert model.motor.burnout_mass == pytest.approx(4 * row["burnoutMass"])
    # Launch mass of the whole rocket is the tab's.
    assert model.structure_mass + model.motor.launch_mass == pytest.approx(a["cg"]["mass"])


@pytest.mark.parametrize(
    "name, says",
    [
        ("Tube fin rocket", "tube fins"),
        ("Two stage high power rocket", "lights at 'burnout'"),
    ],
)
def test_what_cannot_be_flown_is_refused_by_name(name, says):
    with pytest.raises(NotFlyable, match=says):
        rocket_model(example(name))


def test_a_configuration_with_no_motor_is_refused():
    doc = example("A simple model rocket")
    doc["motorConfigs"][0]["motors"] = {}
    with pytest.raises(NotFlyable, match="no motor"):
        rocket_model(doc, doc["motorConfigs"][0]["id"])


def test_a_rocket_without_fins_is_refused():
    doc = example("A simple model rocket")

    def drop(c):
        c["children"] = [ch for ch in c.get("children", []) if ch["type"] != "trapezoidfinset"]
        for ch in c["children"]:
            drop(ch)

    drop(doc["rocket"])
    with pytest.raises(NotFlyable, match="no fins"):
        rocket_model(doc)


def test_a_stack_that_separates_at_ejection_climbs_as_one():
    model = rocket_model(example("ARC payload rocket"))
    assert model.separation == "ejection"
    assert any("climb as one stack" in a for a in model.approximations)


# --- the descent's recovery config ------------------------------------------


def flown(**kw):
    base = dict(apogee=300.0, apogee_time=7.0, burnout_time=1.9, lateral_velocity=3.0, lateral_bearing=90.0)
    return {**base, **kw}


def test_an_ejection_charge_deploys_delay_after_burnout():
    doc = example("A simple model rocket")
    model = rocket_model(doc, config_with(doc, "C6", 7.0))
    assert model.ejection_delay == 7.0
    config, notes = descent_config(model, **flown())
    (dev,) = config["devices"]
    # Burnout 1.9 s + 7 s delay = 8.9 s after launch, 1.9 s after a 7.0 s apogee.
    assert dev["trigger"] == {"kind": "TIME", "value": pytest.approx(1.9)}
    chute = model.recovery[0]
    assert dev["CdS"] == pytest.approx(chute.cd * math.pi * chute.diameter**2 / 4)
    assert config["vehicle"]["m"] == pytest.approx(model.burnout_mass)
    assert config["vehicle"]["h_a"] == 300.0


def test_an_early_ejection_is_opened_at_apogee_and_says_so():
    doc = example("A simple model rocket")
    model = rocket_model(doc, config_with(doc, "C6", 3.0))
    config, notes = descent_config(model, **flown())
    assert config["devices"][0]["trigger"] == {"kind": "TIME", "value": 0.0}
    assert any("before apogee" in n and "apogee is overstated" in n for n in notes)


def test_a_stage_separation_chute_deploys_when_the_stack_separates():
    model = rocket_model(example("ARC payload rocket"))
    config, notes = descent_config(model, **flown())
    assert len(config["devices"]) == len(model.recovery) == 2
    for d in config["devices"]:
        assert d["trigger"] == {"kind": "TIME", "value": pytest.approx(1.9 + model.ejection_delay - 7.0)}


def test_altitude_and_never_deployments():
    doc = example("A simple model rocket")
    model = rocket_model(doc)
    chute = model.recovery[0]

    chute.event, chute.altitude = "altitude", 120.0
    config, _ = descent_config(model, **flown())
    assert config["devices"][0]["trigger"] == {"kind": "ALTITUDE", "value": 120.0}

    chute.altitude = 500.0  # above apogee: it opens as soon as it can
    config, notes = descent_config(model, **flown())
    assert config["devices"][0]["trigger"] == {"kind": "TIME", "value": 0.0}
    assert any("above apogee" in n for n in notes)

    chute.event = "never"
    config, notes = descent_config(model, **flown())
    assert config is None and any("never deploy" in n for n in notes)


def test_the_recovery_config_is_one_the_descent_accepts():
    from physics.schema import Config

    for name in ("A simple model rocket", "ARC payload rocket", "Clustered motors"):
        model = rocket_model(example(name))
        config, _ = descent_config(model, **flown())
        Config.model_validate(copy.deepcopy(config))


def test_an_apogee_deployment_with_no_sideways_speed_gets_a_line_stretch_lag():
    """The descent's canopy takes s_f / v_s to inflate, so one stretched at apogee with
    no airspeed never opens and the rocket lands at tens of m/s. It is given the lag to
    fall to the model's own floor speed, sqrt(g s_f); one already moving gets none."""
    from physics.constants import G0

    model = rocket_model(example("A simple model rocket"))
    chute = model.recovery[0]
    chute.event, chute.delay = "apogee", 0.0
    floor = math.sqrt(G0 * 8.0 * chute.diameter)

    config, notes = descent_config(model, **flown(lateral_velocity=0.0))
    assert config["devices"][0]["delay"] == pytest.approx(floor / G0)
    assert any("line-stretch lag" in n for n in notes)

    config, notes = descent_config(model, **flown(lateral_velocity=floor + 0.1))
    assert config["devices"][0]["delay"] == 0.0
    assert not any("line-stretch lag" in n for n in notes)
