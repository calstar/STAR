"""6-DOF ascent flight via RocketPy, driven by the CAD-derived rocket.

RocketPy owns the trajectory integration (validated against real flights); we feed
it the geometry, mass and motor the CAD/Barrowman pipeline already produces. Scope
here is **ascent only** -- ``terminate_on_apogee=True`` -- descent/recovery is the
recovery-calculator's job (merging in soon).

Aero uses RocketPy's **native** nose + fins (not our injected CP): the trajectory is
identical either way (drag-dominated -- verified), and native surfaces keep RocketPy's
own stability-margin readout meaningful. The ours-vs-RocketPy CP comparison is then a
**margin overlay** -- RocketPy's ``stability_margin(t)`` against our ``cp_axial_at_mach``
over the same Mach(t) -- computed on one physically-correct flight.

Approximations (see FUTURE_IMPROVEMENTS.md): inertia is a rod/cylinder estimate (CAD
has no inertia tensor yet); drag is a stub Cd(Mach) curve. Neither affects the
stability outputs; they gate the apogee/max-Q performance numbers, which the UI flags.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

from ...motors.motor import Motor
from ..geometry_store import GeometryStore
from .axis import Axis
from .stability import (
    MotorPlacement,
    aero_core,
    compute_cg,
    cp_axial_at_mach,
    place_motor,
)

# Friends of Amateur Rocketry (FAR), Mojave -- the fixed launch site. Now shared
# with the recovery calculator via physics/site.py (single source of truth), so
# the ascent and the descent agree on where they fly.
from physics.site import FAR_ELEV_M, FAR_LAT, FAR_LON  # noqa: E402

if TYPE_CHECKING:  # hints only -- the env is duck-typed off .to_rocketpy()/.T()/.p()
    from physics.atmosphere import Atmosphere
    from physics.wind import WindProfile

#: Sea-level ISA speed of sound, matching flight.py (Mach for our-margin overlay).
A_SOUND = 340.29
#: Number of evenly spaced samples returned to the client.
#: Bounds on the 6-DOF solve. See the Flight(...) call for why these exist.
_MAX_FLIGHT_TIME = 600.0   # s of simulated flight
_MAX_FLIGHT_STEP = 0.5     # s; keeps the adaptive solver from grinding
_MIN_APOGEE_TIME = 0.1     # s; below this, no apogee was found at all

_N_SAMPLES = 300
#: Stub drag Cd(Mach): subsonic ~0.45 with a transonic bump. See FUTURE_IMPROVEMENTS.md.
_STUB_DRAG = [[0.0, 0.45], [0.6, 0.48], [0.9, 0.55], [1.0, 0.62], [1.2, 0.58], [2.0, 0.48], [5.0, 0.40]]


@dataclass
class RocketGeom:
    """Resolved rocket geometry for RocketPy, in a nose(0)->tail frame (metres, kg)."""

    radius: float
    nose_length: float
    nose_kind: str
    body_length: float
    mass_without_motor: float
    cg_from_nose: float
    #: Fins, or None. (n, root_chord, tip_chord, span, sweep_length, position_from_nose)
    fins: tuple[int, float, float, float, float, float] | None


@dataclass
class FlightDynamicsResult:
    """Ascent time series + summary. SI units; angles in degrees where noted."""

    # series (length _N_SAMPLES)
    times: list[float]
    altitude: list[float]           # m AGL
    speed: list[float]              # m/s
    mach: list[float]
    acceleration: list[float]       # m/s^2
    dynamic_pressure: list[float]   # Pa
    wind_speed: list[float]         # m/s; ambient horizontal wind at the rocket's altitude
    angle_of_attack: list[float | None]    # deg; None where airspeed too low to define
    angle_from_vertical: list[float]       # deg; rocket axis tilt off straight-up
    stability_margin_rocketpy: list[float]  # cal (RocketPy's CP)
    stability_margin_ours: list[float | None]  # cal (our CP(M))
    drift_x: list[float]            # m east of pad
    drift_y: list[float]            # m north of pad
    bending_moment: list[float]     # N·m (aerodynamic)
    omega_pitch: list[float]        # rad/s (w2)
    # attitude frequency response (FFT of attitude angle)
    fft_frequency: list[float]      # Hz
    fft_amplitude: list[float]
    # summary scalars
    apogee: float
    apogee_time: float
    burnout_time: float             # s from ignition (motor burn duration; ignition at t=0)
    max_speed: float
    max_mach: float
    max_acceleration: float
    max_dynamic_pressure: float
    max_dynamic_pressure_time: float
    out_of_rail_velocity: float
    out_of_rail_stability_margin: float
    min_stability_margin: float
    min_stability_margin_time: float
    min_stability_margin_ours: float | None
    max_angle_of_attack: float      # deg, over the meaningful (fast) window
    max_bending_moment: float
    drift_distance: float           # m, pad to apogee ground point
    drift_bearing: float            # deg, compass bearing pad->apogee point
    lateral_velocity_at_apogee: float   # m/s, horizontal GROUND speed at apogee
    lateral_bearing_at_apogee: float    # deg, compass bearing it points TOWARD
    # At motor burnout: thrust stops at peak drag, which is what pulls a
    # separation joint apart (the recovery tab's shear pin sizing).
    burnout_mass: float | None      # kg, whole vehicle; None if RocketPy could not say
    burnout_drag: float | None      # N, whole-vehicle aerodynamic drag
    launch_stable: bool
    approximations: list[str] = field(default_factory=list)


def _generic_motor(motor: Motor):
    """A RocketPy GenericMotor from our thrust-curve Motor (thrust + mass, no grain model)."""
    from rocketpy import GenericMotor

    thrust = list(zip(motor.time, motor.thrust))
    radius = max(motor.diameter / 2.0, 1e-3)
    length = max(motor.length, 1e-3)
    prop = max(motor.propellant_mass, 1e-6)
    dry = max(motor.burnout_mass, 1e-6)
    # Motor inertia is dominated by the propellant grain; approximate as a solid cylinder.
    dry_i_long = (1 / 12) * dry * length**2
    dry_i_roll = 0.5 * dry * radius**2
    return GenericMotor(
        thrust_source=thrust,
        burn_time=motor.burn_time,
        chamber_radius=radius,
        chamber_height=length,
        chamber_position=0.0,
        propellant_initial_mass=prop,
        nozzle_radius=0.8 * radius,
        dry_mass=dry,
        center_of_dry_mass_position=0.0,
        dry_inertia=(dry_i_long, dry_i_long, dry_i_roll),
        coordinate_system_orientation="nozzle_to_combustion_chamber",
    )


def _approx_inertia(mass: float, length: float, radius: float) -> tuple[float, float, float]:
    """Rod (transverse) + thin cylinder (roll) inertia estimate. See FUTURE_IMPROVEMENTS.md #1."""
    i_long = (1 / 12) * mass * length**2
    i_roll = 0.5 * mass * radius**2
    return i_long, i_long, i_roll


#: Top of the ascent atmosphere column, m MSL -- above any apogee we simulate.
_ATMOS_TOP_MSL = 30000.0


def run_flight(
    geom: RocketGeom,
    motor: Motor,
    *,
    motor_position_from_nose: float,
    rail_length: float = 1.0,
    inclination: float = 85.0,
    heading: float = 0.0,
    wind_profile: "WindProfile | None" = None,
    atmosphere: "Atmosphere | None" = None,
    elevation: float = FAR_ELEV_M,
    latitude: float = FAR_LAT,
    longitude: float = FAR_LON,
    drag_curve: list | None = None,
    our_margin_fn: Callable[[float, float], float | None] | None = None,
    power_on_drag_curve: list | None = None,
    inertia: tuple[float, float, float] | None = None,
    surfaces: Callable[[object], None] | None = None,
    approximations: list[str] | None = None,
) -> FlightDynamicsResult:
    """Assemble RocketPy Environment + Rocket + Motor from ``geom`` and run to apogee.

    ``wind_profile`` and ``atmosphere`` are the SAME shared-environment objects the
    descent integrates (``physics.wind.WindProfile`` / ``physics.atmosphere.Atmosphere``),
    so the ascent flies through identical air. Both default to None -- a calm ISA column
    referenced to ``elevation`` -- for callers that do not supply an environment.

    ``our_margin_fn(t, mach)`` supplies our-CP static margin per sample for the overlay;
    when None the ``stability_margin_ours`` series is all None.

    The last four are for a rocket that is not the CAD one (the OpenRocket tab's,
    ``backend/ork_flight.py``) and each defaults to exactly what the CAD path has
    always done: ``power_on_drag_curve`` (default: ``drag_curve``), ``inertia`` as
    RocketPy's (I11, I22, I33) about the dry CG (default: the rod estimate),
    ``surfaces(rocket)`` adds the aerodynamic surfaces itself (default: ``geom``'s
    nose and fins) and ``approximations`` replaces the CAD path's list.
    """
    from rocketpy import Environment, Flight, Rocket

    env = Environment(latitude=latitude, longitude=longitude, elevation=elevation)
    top = _ATMOS_TOP_MSL
    # One MSL grid shared by wind and the temperature/pressure column, so both are
    # monotonic and span the whole flight regardless of a climatology profile's own
    # (possibly single-level, possibly short) grid.
    levels = np.linspace(elevation, top, 60)
    if wind_profile is not None:
        wind_u = [[float(h), float(wind_profile.u(h - elevation))] for h in levels]
        wind_v = [[float(h), float(wind_profile.v(h - elevation))] for h in levels]
    else:
        wind_u = [[elevation, 0.0], [top, 0.0]]
        wind_v = [[elevation, 0.0], [top, 0.0]]

    atmos_model: dict = {"type": "custom_atmosphere", "wind_u": wind_u, "wind_v": wind_v}
    if atmosphere is not None:
        # RocketPy derives density from (p, T); a fraction-of-a-percent gas-constant
        # difference vs Atmosphere.rho is acceptable -- it is the same column the
        # descent uses, sampled onto the MSL grid.
        atmos_model["temperature"] = [
            [float(h), float(atmosphere.T(h - elevation))] for h in levels
        ]
        atmos_model["pressure"] = [
            [float(h), float(atmosphere.p(h - elevation))] for h in levels
        ]
    env.set_atmospheric_model(**atmos_model)

    drag = drag_curve if drag_curve is not None else _STUB_DRAG
    rocket = Rocket(
        radius=geom.radius,
        mass=geom.mass_without_motor,
        inertia=inertia
        if inertia is not None
        else _approx_inertia(geom.mass_without_motor, geom.body_length, geom.radius),
        power_off_drag=drag,
        power_on_drag=power_on_drag_curve if power_on_drag_curve is not None else drag,
        center_of_mass_without_motor=geom.cg_from_nose,
        coordinate_system_orientation="nose_to_tail",
    )
    if surfaces is not None:
        surfaces(rocket)
    else:
        rocket.add_nose(length=geom.nose_length, kind=geom.nose_kind, position=0.0)
        if geom.fins is not None:
            n, root, tip, span, sweep, pos = geom.fins
            rocket.add_trapezoidal_fins(
                n=n, root_chord=root, tip_chord=tip, span=span, position=pos, sweep_length=sweep
            )
    rocket.add_motor(_generic_motor(motor), position=motor_position_from_nose)

    launch_stable = True
    try:
        launch_stable = float(rocket.static_margin(0)) > 0
    except Exception:
        pass

    # `terminate_on_apogee` bounds this only if apogee is ever REACHED. A
    # rocket that never leaves the rail, or one given a degenerate thrust
    # curve, never gets there -- and RocketPy's adaptive solver answers a
    # badly-conditioned rocket by taking smaller steps, without limit. This
    # route is the one piece of physics in the app that a compute budget
    # cannot interrupt: `Flight(...)` is a single opaque call, so its bound has
    # to be an argument rather than a checkpoint.
    #
    # 600 s of flight time is minutes of powered ascent, far past any amateur
    # trajectory; `max_time_step` keeps the solver from grinding arbitrarily
    # fine between steps.
    flight = Flight(
        rocket=rocket,
        environment=env,
        rail_length=rail_length,
        inclination=inclination,
        heading=heading,
        terminate_on_apogee=True,
        max_time=_MAX_FLIGHT_TIME,
        max_time_step=_MAX_FLIGHT_STEP,
        verbose=False,
    )

    return _sample(flight, env, elevation, our_margin_fn, launch_stable, geom,
                   float(motor.burn_time), approximations)


def _safe(fn, t: float, default: float | None = 0.0) -> float | None:
    try:
        return float(fn(t))
    except Exception:
        return default


def _sample(flight, env, elevation, our_margin_fn, launch_stable, geom,
            burnout_time, approximations=None) -> FlightDynamicsResult:
    t_end = float(flight.apogee_time)
    # A flight that hit `max_time` without an apogee reports one at (or very
    # near) zero. Sampling that gives `linspace(0, 0, N)` -- a full result
    # object, every column flat, presented as a successful analysis. Refusing
    # is the honest answer: this rocket did not fly.
    if not np.isfinite(t_end) or t_end <= _MIN_APOGEE_TIME:
        raise ValueError(
            "this rocket never reached apogee within %g s of flight -- it is "
            "most likely too heavy for its motor, or unstable off the rail. "
            "Check the motor selection, the dry mass and the fin geometry."
            % _MAX_FLIGHT_TIME
        )
    ts = np.linspace(0.0, t_end, _N_SAMPLES)

    # Angle of attack is only physical while there is meaningful airspeed; below this
    # free-stream speed it is numerically singular (near apogee), so we null it out.
    _AOA_MIN_AIRSPEED = 15.0  # m/s

    altitude, speed, mach, accel, q, aoa, wind = [], [], [], [], [], [], []
    marg_rp, marg_ours, dx, dy, bend, wpitch, avert = [], [], [], [], [], [], []
    for t in ts:
        m = _safe(flight.mach_number, t)
        alt = _safe(flight.altitude, t)  # RocketPy altitude() is already AGL
        altitude.append(alt)
        speed.append(_safe(flight.speed, t))
        mach.append(m)
        accel.append(_safe(flight.acceleration, t))
        q.append(_safe(flight.dynamic_pressure, t))
        # Ambient horizontal wind the rocket flies through at this instant -- read from
        # the same environment column the ascent used, sampled at the rocket's altitude
        # (env wind functions take height ASL). Constant wind reads flat; a climatology
        # profile varies with height as the rocket climbs through the shear.
        z_asl = alt + elevation
        wind.append(math.hypot(_safe(env.wind_velocity_x, z_asl),
                               _safe(env.wind_velocity_y, z_asl)))
        if _safe(flight.free_stream_speed, t) >= _AOA_MIN_AIRSPEED:
            # RocketPy's angle_of_attack is already in degrees (rad2deg(arccos(...)),
            # bounded [0, 180]) — do NOT re-convert. abs() guards any sign edge case.
            aoa.append(abs(_safe(flight.angle_of_attack, t)))
        else:
            aoa.append(None)
        # attitude_angle is the axis angle above horizontal (deg); vertical tilt is its
        # complement — a defined-everywhere reference the AoA can be read against.
        avert.append(90.0 - _safe(flight.attitude_angle, t))
        marg_rp.append(_safe(flight.stability_margin, t))
        marg_ours.append(our_margin_fn(float(t), m) if our_margin_fn else None)
        dx.append(_safe(flight.x, t))
        dy.append(_safe(flight.y, t))
        bend.append(_safe(flight.aerodynamic_bending_moment, t))
        wpitch.append(_safe(flight.w2, t))

    # Attitude frequency response (FFT) -- dynamic-stability readout.
    fft_f, fft_a = [], []
    try:
        fr = flight.attitude_frequency_response
        src = np.asarray(fr.source)
        fft_f = src[:, 0].tolist()
        fft_a = src[:, 1].tolist()
    except Exception:
        pass

    # Max AoA over the physical (non-null) window.
    max_aoa = max((a for a in aoa if a is not None), default=0.0)

    ours_defined = [m for m in marg_ours if m is not None]
    min_ours = min(ours_defined) if ours_defined else None

    dist = math.hypot(dx[-1], dy[-1])
    bearing = (math.degrees(math.atan2(dx[-1], dy[-1])) + 360.0) % 360.0  # x=E, y=N

    # Ground velocity vector at apogee (the last sample IS apogee; vertical speed
    # ~0 there). Fed to the recovery calculator as the descent's initial lateral
    # ground velocity -- a weathercocked rocket arrives at apogee moving sideways.
    vx_ap = _safe(flight.vx, t_end)
    vy_ap = _safe(flight.vy, t_end)
    lat_v_apogee = math.hypot(vx_ap, vy_ap)
    lat_bearing_apogee = (
        (math.degrees(math.atan2(vx_ap, vy_ap)) + 360.0) % 360.0  # x=E, y=N, TOWARD
    )

    return FlightDynamicsResult(
        times=ts.tolist(),
        altitude=altitude,
        speed=speed,
        mach=mach,
        acceleration=accel,
        dynamic_pressure=q,
        wind_speed=wind,
        angle_of_attack=aoa,
        angle_from_vertical=avert,
        stability_margin_rocketpy=marg_rp,
        stability_margin_ours=marg_ours,
        drift_x=dx,
        drift_y=dy,
        bending_moment=bend,
        omega_pitch=wpitch,
        fft_frequency=fft_f,
        fft_amplitude=fft_a,
        apogee=_safe(flight.altitude, t_end),
        apogee_time=t_end,
        burnout_time=burnout_time,
        max_speed=float(flight.max_speed),
        max_mach=float(flight.max_mach_number),
        max_acceleration=float(flight.max_acceleration),
        max_dynamic_pressure=float(flight.max_dynamic_pressure),
        max_dynamic_pressure_time=float(flight.max_dynamic_pressure_time),
        out_of_rail_velocity=float(flight.out_of_rail_velocity),
        out_of_rail_stability_margin=float(flight.out_of_rail_stability_margin),
        min_stability_margin=float(flight.min_stability_margin),
        min_stability_margin_time=float(flight.min_stability_margin_time),
        min_stability_margin_ours=min_ours,
        max_angle_of_attack=max_aoa,
        max_bending_moment=max((abs(b) for b in bend), default=0.0),
        drift_distance=dist,
        drift_bearing=bearing,
        lateral_velocity_at_apogee=lat_v_apogee,
        lateral_bearing_at_apogee=lat_bearing_apogee,
        burnout_mass=_safe(flight.rocket.total_mass, burnout_time, None),
        burnout_drag=_safe(flight.aerodynamic_drag, burnout_time, None),
        launch_stable=launch_stable,
        approximations=list(approximations) if approximations is not None else [
            "inertia: rod/cylinder estimate (no CAD inertia tensor)",
            "airframe drag: stub Cd(Mach) curve",
            "nose: approximated as an ogive from the CAD profile",
        ],
    )


def _nose_from_profile(profile) -> tuple[float, str]:
    """Nose length (tip to full radius) and kind from the CAD radius profile."""
    r = np.asarray(profile.r_grid)
    s = np.asarray(profile.s_grid)
    full = np.where(r >= 0.99 * profile.r_max)[0]
    nose_len = float(s[full[0]] - profile.x_fore) if len(full) else float(profile.x_aft - profile.x_fore)
    return max(nose_len, 1e-3), "ogive"


def simulate_flight_dynamics(
    store: GeometryStore,
    manifest_parts: list[dict],
    outer_faces: list[tuple[str, str]],
    motor: Motor,
    placement: MotorPlacement,
    *,
    axis: Axis | None = None,
    overrides: dict[str, float] | None = None,
    fin_faces: list[tuple[str, str]] | None = None,
    n_fins: int | None = None,
    rail_length: float = 1.0,
    inclination: float = 85.0,
    heading: float = 0.0,
    wind_profile: "WindProfile | None" = None,
    atmosphere: "Atmosphere | None" = None,
    elevation: float = FAR_ELEV_M,
    latitude: float = FAR_LAT,
    longitude: float = FAR_LON,
) -> FlightDynamicsResult:
    """Extract the rocket from CAD + Barrowman, then run the RocketPy ascent."""
    core = aero_core(store, outer_faces, axis, fin_faces, n_fins, include_fins=True)
    profile = core.profile
    x_fore = profile.x_fore
    ref_diameter = 2.0 * profile.r_max

    placed = place_motor(store, profile, core.axis, placement)
    fore_axial = placed.fore_axial
    cg_cad_world, mass_cad = compute_cg(manifest_parts, overrides)
    cg_cad_axial = (
        float((cg_cad_world - core.axis.origin) @ core.axis.direction)
        if mass_cad > 0
        else x_fore
    )

    nose_len, nose_kind = _nose_from_profile(profile)
    fins = None
    if core.fin_pf is not None:
        pf = core.fin_pf
        fins = (
            pf.n_fins,
            float(pf.root_chord),
            float(pf.tip_chord),
            float(pf.span),
            float(pf.sweep),
            float(pf.chord_lead[0] - x_fore),
        )

    geom = RocketGeom(
        radius=profile.r_max,
        nose_length=nose_len,
        nose_kind=nose_kind,
        body_length=profile.x_aft - x_fore,
        mass_without_motor=mass_cad,
        cg_from_nose=cg_cad_axial - x_fore,
        fins=fins,
    )

    burn = motor.burn_time

    def our_margin(t: float, mach: float) -> float | None:
        tm = min(max(t, 0.0), burn)
        m_motor = motor.get_total_mass(tm)
        total = mass_cad + m_motor
        if total <= 0 or ref_diameter <= 0:
            return None
        cg_motor_axial = fore_axial + motor.get_cmx(tm)
        cg_total = (cg_cad_axial * mass_cad + cg_motor_axial * m_motor) / total
        return (cp_axial_at_mach(core, mach) - cg_total) / ref_diameter

    return run_flight(
        geom,
        motor,
        motor_position_from_nose=placed.cg_axial - x_fore,
        rail_length=rail_length,
        inclination=inclination,
        heading=heading,
        wind_profile=wind_profile,
        atmosphere=atmosphere,
        elevation=elevation,
        latitude=latitude,
        longitude=longitude,
        our_margin_fn=our_margin,
    )
