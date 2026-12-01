"""Fly the OpenRocket tab's rocket: the component tree into the app's own flight.

The tab (openrocket-web's ``orweb``) builds a rocket out of components and analyses
it the way OpenRocket's design view does -- mass, CG, inertia, Barrowman CP and
drag for each motor configuration -- but it has no clock: nothing in it flies.
The app's flight does (``onshape/aero/rocketpy_flight.run_flight``, RocketPy's
6-DOF ascent, then the recovery descent in ``physics/``), and until now only a
CAD model could be fed to it.

This module is that feed, and nothing in it is new physics. Every number comes
from one of two places that already exist:

* **orweb**, for what the rocket *is*: its structure mass, CG and inertia
  tensor, the motor curves its configuration loads, Cd(Mach) from its Barrowman
  drag, CP(Mach) for the margin overlay, and each recovery device's drag area
  and deployment.
* **RocketPy**, for how it *flies*, given those.

RocketPy is handed the tab's own surfaces -- the nose cone, each transition and
each fin set with its real planform -- rather than a one-diameter summary, so a
rocket with a boattail or a freeform fin is flown as drawn. What RocketPy cannot
represent is refused by name (tube fins, pods, a second stage, an air-start),
never flown as something else.

Split in two so the conversion is testable without RocketPy (CI does not install
it; see requirements-flight.txt): :func:`rocket_model` is pure orweb, and
:func:`fly` is the part that needs RocketPy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from orweb import build_rocket, configuration_for, document_from_json, mass_properties
from orweb.aero import analyze as aero_analyze
from orweb.aero._compat import active_instances
from orweb.aero.coordinate import Coordinate
from orweb.document import flight_events

from .motors.motor import Motor

#: Mach points the drag and CP curves are sampled at. Dense through the transonic
#: rise, where Barrowman's pressure drag moves fastest; RocketPy interpolates
#: linearly between them and holds the end values beyond.
MACH_GRID = (
    0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75,
    0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.2, 1.3, 1.5, 1.75, 2.0, 2.5, 3.0,
)

#: orweb's nose shapes as RocketPy nose kinds. An ogive is OpenRocket's
#: tangent-ogive family (parameter 1 is the tangent ogive; RocketPy's "ogive" is
#: that), a Haack series is von Karman at parameter 0 and LV-Haack at 1/3.
_NOSE_KIND = {
    "conical": "conical",
    "ogive": "ogive",
    "ellipsoid": "elliptical",
    "parabolic": "parabolic",
    "power": "powerseries",
}

#: Deployment events that happen during a single-stage flight.
_DEPLOY_EVENTS = {"apogee", "altitude", "ejection", "launch", "burnout", "never"}


class NotFlyable(ValueError):
    """The rocket cannot be flown as drawn; the message says what, and why."""


@dataclass
class Surface:
    """One aerodynamic surface, as RocketPy takes it (metres from the nose tip)."""

    kind: str  # "nose" | "tail" | "trapezoidal_fins" | "elliptical_fins" | "free_form_fins"
    name: str
    args: dict[str, Any]


@dataclass
class RecoveryDevice:
    """A parachute or streamer and when it deploys, from the tab's configuration."""

    id: str
    name: str
    kind: str  # "parachute" | "streamer"
    cd: float
    area: float  # m^2, the area its cd refers to
    diameter: float  # m; a streamer's is the equal-area circle's
    mass: float  # kg
    event: str
    altitude: float | None
    delay: float


@dataclass
class OrkRocket:
    """Everything the flight needs, read off the tab's rocket for one configuration."""

    config_id: str | None
    motor: Motor
    motor_label: str
    #: Where RocketPy puts the motor: its launch CG, m from the nose tip.
    motor_position: float
    #: Where the motor's forward end is (for the CG overlay), m from the nose tip.
    motor_fore: float
    ejection_delay: float | None
    radius: float  # reference radius, m
    length: float  # whole configuration, m
    structure_mass: float  # kg, no motors
    structure_cg: float  # m from the nose tip
    #: RocketPy's (I11, I22, I33) about the structure's CG: pitch, yaw, roll.
    inertia: tuple[float, float, float]
    surfaces: list[Surface]
    drag: list[list[float]]  # [[mach, cd]]
    cp: list[list[float]]  # [[mach, cp x from the nose tip]]
    recovery: list[RecoveryDevice]
    burnout_mass: float  # kg, structure + spent casings: what comes down
    #: The event the stack's stages separate at ("ejection" | "apogee"), None for one stage.
    separation: str | None = None
    approximations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def cp_at(self, mach: float) -> float:
        return _interp(self.cp, mach)


def _interp(table: list[list[float]], x: float) -> float:
    if x <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return table[-1][1]


def _absolute_x(ctx) -> float:
    return ctx.transform.transform(Coordinate(0.0, 0.0, 0.0)).x


def _type(c) -> str:
    return getattr(c, "ORK_TYPE", type(c).__name__.lower())


def _nose(c, x: float) -> Surface:
    shape = c.get_shape_type().value
    param = c.get_shape_parameter()
    args: dict[str, Any] = {"length": c.get_length(), "position": x, "base_radius": c.get_aft_radius()}
    if shape == "haack":
        args["kind"] = "lvhaack" if param > 1 / 6 else "von karman"
    elif shape == "power":
        args["kind"] = "powerseries"
        args["power"] = max(param, 1e-3)
    else:
        args["kind"] = _NOSE_KIND[shape]
    return Surface("nose", c.get_name(), args)


def _surfaces(config, ref_radius: float) -> tuple[list[Surface], list[str]]:
    """The configuration's aerodynamic surfaces in RocketPy's terms, plus what was left out."""
    surfaces: list[Surface] = []
    left_out: list[str] = []
    refused: list[str] = []
    for c, contexts in active_instances(config).items():
        t = _type(c)
        x = _absolute_x(contexts[0])
        if t in ("podset", "parallelstage"):
            refused.append(f"{c.get_name()}: pods and boosters ({t}) are not flown")
        elif t == "tubefinset":
            refused.append(f"{c.get_name()}: tube fins are not flown (RocketPy has no tube-fin surface)")
        elif t == "nosecone":
            if getattr(c, "is_flipped", lambda: False)():
                refused.append(f"{c.get_name()}: a nose cone turned into a tail cone is not flown")
            else:
                surfaces.append(_nose(c, x))
        elif t == "transition":
            fore, aft = c.get_fore_radius(), c.get_aft_radius()
            if c.get_length() > 0 and not math.isclose(fore, aft, rel_tol=1e-6, abs_tol=1e-6):
                surfaces.append(
                    Surface(
                        "tail",
                        c.get_name(),
                        {"top_radius": fore, "bottom_radius": aft, "length": c.get_length(),
                         "position": x, "radius": ref_radius},
                    )
                )
        elif t in ("trapezoidfinset", "ellipticalfinset", "freeformfinset"):
            common = {
                "n": c.get_fin_count(),
                "position": x,
                "cant_angle": math.degrees(c.get_cant_angle()),
                "radius": c.get_body_radius(),
            }
            if t == "trapezoidfinset":
                surfaces.append(
                    Surface(
                        "trapezoidal_fins",
                        c.get_name(),
                        {**common, "root_chord": c.get_root_chord(), "tip_chord": c.get_tip_chord(),
                         "span": c.get_height(), "sweep_length": c.get_sweep()},
                    )
                )
            elif t == "ellipticalfinset":
                surfaces.append(
                    Surface(
                        "elliptical_fins",
                        c.get_name(),
                        {**common, "root_chord": c.get_length(), "span": c.get_height()},
                    )
                )
            else:
                pts = [(p.x, p.y) for p in c.get_fin_points()]
                surfaces.append(Surface("free_form_fins", c.get_name(), {**common, "shape_points": pts}))
        elif t == "launchlug" or t == "railbutton":
            left_out.append(f"{c.get_name()}: drag only (in the Cd curve), no lift")
    if refused:
        raise NotFlyable("; ".join(refused))
    return surfaces, left_out


#: Stage separations that cannot happen before the ejection charge: until then the
#: stack climbs as one rocket, which is all the ascent needs.
_LATE_SEPARATIONS = {"ejection", "apogee", "never"}


def _stack(config, events: list[dict]) -> tuple[list[str], str | None]:
    """Refuse a stack that comes apart during the climb; say what a later separation means.

    Returns the notes and the event the stages separate at (None for one stage)."""
    stages = sum(1 for c in active_instances(config) if _type(c) == "stage")
    if stages <= 1:
        return [], None
    early = [e for e in events if e["kind"] == "separation" and e.get("event") not in _LATE_SEPARATIONS]
    if early:
        raise NotFlyable(
            "a stage separates at '" + early[0].get("event") + "', during the climb; staging is not "
            "simulated. Make a configuration with only the upper stage active to fly it alone"
        )
    seps = [e.get("event") for e in events if e["kind"] == "separation" and e.get("event") != "never"]
    if not seps:
        return [f"{stages} stages never separate; they fly and come down as one"], None
    at = "apogee" if "apogee" in seps and "ejection" not in seps else "ejection"
    return [
        f"{stages} stages climb as one stack and separate at {at}; the descent brings the "
        "whole stack down together under every recovery device"
    ], at


def _motor(config, events: list[dict]) -> tuple[Motor, str, float, float, float | None]:
    """The configuration's motors as one RocketPy motor: (motor, label, cg x, fore x, ejection delay)."""
    loaded = list(config.get_active_motors())
    if not loaded:
        raise NotFlyable("this configuration has no motor; pick one in Motors & Configuration")
    ignitions = [e for e in events if e["kind"] == "ignition"]
    for e in ignitions:
        if e.get("event") not in (None, "automatic", "launch") or (e.get("delay") or 0) > 0:
            raise NotFlyable(
                f"a motor lights at '{e.get('event')}'"
                + (f" plus {e.get('delay')} s" if e.get("delay") else "")
                + "; staging and air-starts are not simulated, only motors lit at launch are flown"
            )
    kinds = {(mc.get_motor().get_designation(), mc.get_motor().get_digest()) for mc in loaded}
    if len(kinds) > 1:
        raise NotFlyable(
            "this configuration loads different motors at once ("
            + ", ".join(sorted(d for d, _ in kinds))
            + "); only one motor type, alone or in a cluster, is flown"
        )
    tcm = loaded[0].get_motor()
    count = 0
    fore_sum = 0.0
    for mc in loaded:
        # One location per motor: a clustered mount lists each of its instances.
        for loc in mc.get_mount().get_component_locations():
            count += 1
            fore_sum += loc.x + mc.get_x()
    fore = fore_sum / count
    motor = Motor(
        manufacturer=tcm.manufacturer,
        designation=tcm.designation,
        diameter=tcm.diameter,
        length=tcm.length,
        delays=list(tcm.delays),
        motor_type=tcm.motor_type,
        time=list(tcm.time),
        thrust=[f * count for f in tcm.thrust],
        cg_x=list(tcm.cg_x),
        mass=[m * count for m in tcm.mass],
        digest=tcm.digest,
        quality=tcm.quality,
        file_format=tcm.file_format,
    )
    label = f"{tcm.manufacturer} {tcm.designation}".strip() + (f" x{count}" if count > 1 else "")
    delay = loaded[0].get_ejection_delay()
    delay = None if delay is None or math.isinf(delay) else float(delay)
    return motor, label, fore + motor.launch_cgx, fore, delay


def _recovery(rocket, events: list[dict]) -> list[RecoveryDevice]:
    out = []
    for e in events:
        if e["kind"] != "deployment":
            continue
        c = rocket.by_id[e["id"]]
        t = _type(c)
        if t == "parachute":
            area = c.get_area()
            diameter = c.get_diameter()
        else:
            area = c.get_area()
            diameter = math.sqrt(4 * area / math.pi)
        out.append(
            RecoveryDevice(
                id=e["id"],
                name=c.get_name(),
                kind=t,
                cd=float(c.get_cd(0.0)),
                area=float(area),
                diameter=float(diameter),
                mass=float(c.get_component_mass()),
                event=str(e.get("event") or "ejection"),
                altitude=e.get("altitude"),
                delay=float(e.get("delay") or 0.0),
            )
        )
    return out


def rocket_model(document: dict[str, Any], config_id: str | None = None) -> OrkRocket:
    """Read everything the flight needs off the tab's rocket. Pure orweb; no RocketPy.

    Raises :class:`NotFlyable` for a rocket RocketPy cannot fly as drawn and
    ``ValueError`` for a document orweb cannot build.
    """
    doc = document_from_json(document)
    warnings: list[str] = []
    rocket = build_rocket(doc, warnings=warnings)
    config = configuration_for(rocket, config_id)
    cid = config.get_id()

    events = flight_events(doc, cid) if cid in {c["id"] for c in doc.get("motorConfigs", [])} else []
    motor, label, motor_cg, motor_fore, ejection = _motor(config, events)
    stack_notes, separation = _stack(config, events)
    mass = mass_properties(rocket, config)
    ref_radius = mass["referenceLength"] / 2
    surfaces, left_out = _surfaces(config, ref_radius)
    if not any(s.kind.endswith("fins") for s in surfaces):
        raise NotFlyable("this rocket has no fins RocketPy can fly; it would leave the rail unstable")

    drag, cp = [], []
    for m in MACH_GRID:
        a = aero_analyze(config, m, 0.0)
        drag.append([m, float(a["cd"]["total"])])
        cp.append([m, float(a["cp"]["x"])])

    structure = mass["structure"]
    recovery = _recovery(rocket, events)
    return OrkRocket(
        config_id=cid,
        motor=motor,
        motor_label=label,
        motor_position=motor_cg,
        motor_fore=motor_fore,
        ejection_delay=ejection,
        radius=ref_radius,
        length=float(config.get_length()),
        structure_mass=float(structure["mass"]),
        structure_cg=float(structure["cgx"]),
        inertia=(float(structure["Iyy"]), float(structure["Izz"]), float(structure["Ixx"])),
        surfaces=surfaces,
        drag=drag,
        cp=cp,
        recovery=recovery,
        burnout_mass=float(structure["mass"]) + motor.burnout_mass,
        separation=separation,
        approximations=[
            "drag: the tab's Barrowman Cd(Mach) at zero angle of attack and sea-level Reynolds "
            "number, the same with the motor burning",
            "motor: modelled as a point mass at its launch CG (RocketPy GenericMotor)",
            *left_out,
            *stack_notes,
        ],
        notes=list(dict.fromkeys(warnings)),
    )


def _add_surfaces(model: OrkRocket):
    def add(rocket) -> None:
        for s in model.surfaces:
            if s.kind == "nose":
                rocket.add_nose(name=s.name, **s.args)
            elif s.kind == "tail":
                rocket.add_tail(name=s.name, **s.args)
            elif s.kind == "trapezoidal_fins":
                rocket.add_trapezoidal_fins(name=s.name, **s.args)
            elif s.kind == "elliptical_fins":
                rocket.add_elliptical_fins(name=s.name, **s.args)
            elif s.kind == "free_form_fins":
                rocket.add_free_form_fins(name=s.name, **s.args)

    return add


def fly(model: OrkRocket, **launch):
    """The ascent: RocketPy's 6-DOF flight of ``model`` to apogee.

    ``launch`` is ``run_flight``'s launch conditions (rail_length, inclination,
    heading, wind_profile, atmosphere, elevation, latitude, longitude).
    """
    from .onshape.aero.rocketpy_flight import RocketGeom, run_flight

    nose = next((s for s in model.surfaces if s.kind == "nose"), None)
    geom = RocketGeom(
        radius=model.radius,
        nose_length=nose.args["length"] if nose else 0.0,
        nose_kind=nose.args["kind"] if nose else "conical",
        body_length=model.length,
        mass_without_motor=model.structure_mass,
        cg_from_nose=model.structure_cg,
        fins=None,
    )
    motor = model.motor
    burn = motor.burn_time
    ref = 2 * model.radius

    def our_margin(t: float, mach: float) -> float | None:
        tm = min(max(t, 0.0), burn)
        m_motor = motor.get_total_mass(tm)
        total = model.structure_mass + m_motor
        if total <= 0 or ref <= 0:
            return None
        cg = (model.structure_cg * model.structure_mass + (model.motor_fore + motor.get_cmx(tm)) * m_motor) / total
        return (model.cp_at(mach) - cg) / ref

    return run_flight(
        geom,
        motor,
        motor_position_from_nose=model.motor_position,
        drag_curve=model.drag,
        power_on_drag_curve=model.drag,
        inertia=model.inertia,
        surfaces=_add_surfaces(model),
        approximations=model.approximations,
        our_margin_fn=our_margin,
        **launch,
    )


def _stretch_lag(diameter: float, stretch_after_apogee: float, lateral: float) -> float:
    """Extra line-stretch lag so a device does not stretch below the descent model's floor.

    The descent's inflation takes the time to fall its filling distance at the
    line-stretch speed (``physics/devices.py``, eqs 9-10), so a canopy stretched at
    apogee with no sideways speed takes forever to open -- and the model says its
    opening load is not a bound below ``Device.v_floor`` = sqrt(g x s_f) anyway.
    OpenRocket has no such phase; it opens a canopy instantly. The lag here is the
    free fall from apogee to that floor speed, with whatever sideways speed the
    rocket keeps, and nothing when it is already past it. Free fall ignores drag,
    so this is the shortest lag that can reach the floor.
    """
    from physics.constants import G0
    from physics.schema import Device

    s_f = float(Device.model_fields["n"].default) * diameter
    floor = math.sqrt(G0 * s_f)
    if math.hypot(G0 * stretch_after_apogee, lateral) >= floor or lateral >= floor:
        return 0.0
    return math.sqrt(floor * floor - lateral * lateral) / G0 - stretch_after_apogee


def descent_config(
    model: OrkRocket,
    *,
    apogee: float,
    apogee_time: float,
    burnout_time: float,
    lateral_velocity: float,
    lateral_bearing: float,
    site: dict | None = None,
    wind: dict | None = None,
) -> tuple[dict | None, list[str]]:
    """The recovery ``Config`` (wire form, what /api/simulate takes) for the descent from
    this apogee under the tab's recovery devices, and what was assumed to make it.

    Returns ``(None, reasons)`` when nothing deploys -- the rocket comes down ballistic,
    which the descent model does not integrate.
    """
    notes: list[str] = []
    devices = []
    for d in model.recovery:
        trigger: dict[str, Any]
        ev = d.event
        if ev == "lowerstageseparation" and model.separation is not None:
            ev = model.separation  # the stack comes apart at that event, so the device deploys then
        if ev not in _DEPLOY_EVENTS:
            notes.append(f"{d.name}: deploys at '{ev}', which this flight never reaches; left out")
            continue
        if ev == "never":
            notes.append(f"{d.name}: set to never deploy; left out")
            continue
        if ev == "altitude" and d.altitude is not None and d.altitude < apogee:
            trigger = {"kind": "ALTITUDE", "value": float(d.altitude)}
        elif ev == "ejection":
            if model.ejection_delay is None:
                notes.append(f"{d.name}: deploys at motor ejection, but the motor is plugged; left out")
                continue
            fire = burnout_time + model.ejection_delay - apogee_time
            if fire < 0:
                notes.append(
                    f"{d.name}: the ejection charge fires {-fire:.1f} s before apogee; "
                    "the ascent does not open it early, so apogee is overstated, and the descent "
                    "opens it at apogee, so its deployment load is understated"
                )
            trigger = {"kind": "TIME", "value": max(0.0, fire)}
        else:
            if ev == "altitude":
                notes.append(f"{d.name}: set to deploy at {d.altitude} m, above apogee; deployed at apogee")
            elif ev in ("launch", "burnout"):
                notes.append(f"{d.name}: set to deploy at {ev}; the descent deploys it at apogee")
            trigger = {"kind": "TIME", "value": 0.0}
        delay = d.delay
        if trigger["kind"] == "TIME":
            lag = _stretch_lag(d.diameter, trigger["value"] + delay, lateral_velocity)
            if lag > 0:
                notes.append(
                    f"{d.name}: opens near apogee at almost no airspeed, where the descent model's "
                    f"inflation does not hold (its validity floor, sqrt(g x filling distance)); "
                    f"given a {lag:.2f} s line-stretch lag, the time to fall to that speed. "
                    "OpenRocket opens it instantly"
                )
                delay += lag
        devices.append(
            {
                "name": d.name,
                "CdS": d.cd * d.area,
                "D0": d.diameter,
                "m_c": d.mass,
                "j": 2,
                "trigger": trigger,
                "delay": delay,
            }
        )
        if d.kind == "streamer":
            notes.append(f"{d.name}: a streamer, modelled as a canopy of equal area and drag")
    if not devices:
        return None, notes or ["the rocket has no recovery device; it comes down ballistic"]
    if len(devices) > 8:
        return None, notes + ["more than 8 recovery devices; the descent takes at most 8"]
    notes.append(
        "deployment: the descent model's default filling constant, opening-force coefficient "
        "and separation velocity for each device (OpenRocket does not carry them)"
    )
    config: dict[str, Any] = {
        "vehicle": {
            "m": model.burnout_mass,
            "h_a": apogee,
            "d_body": 2 * model.radius,
            "l_body": model.length,
            "v_lat": lateral_velocity,
            "v_lat_dir": lateral_bearing,
        },
        "devices": devices,
    }
    if site is not None:
        config["site"] = site
    if wind is not None:
        config["wind"] = wind
    return config, notes


__all__ = ["NotFlyable", "OrkRocket", "descent_config", "fly", "rocket_model"]
