"""Pad to apogee: where the descent starts and how fast it is moving sideways.

Two tiers (docs/MONTE-CARLO-DISPERSION-PLAN.md, Phase 1):

**Arc (fast).** No airframe needed -- only the apogee, which is what the lost
rocket gives us. The air-relative ascent is the vacuum arc that reaches that
apogee from the launch tilt:

    x_air = arc_factor * 2 h tan(phi)            (phi from vertical)
    v_lat = arc_factor * sqrt(2 g h) tan(phi)    (horizontal speed at apogee)

`tan(phi)` is a tilt vector, the rail's tilt plus weathercocking. A rocket
leaving the rail at v_rail in a ground wind W turns into the relative wind
by about W / v_rail, upwind; `weathercock_gain` (0-1) says how much of that
turn it actually makes before it is going too fast to care. The air itself
moves the whole time, so the ground position adds the mean wind through the
ascent layer times the ascent time.

These are first-order and named as such. `arc_factor` and
`weathercock_gain` are the knobs a RocketPy run or a recovered flight
calibrates; their defaults say "placeholder" in their source.

**RocketPy (full).** A 6-DOF ascent per sample through the same perturbed
wind, from a described airframe and motor. Needs rocketpy
(requirements-flight.txt); imported lazily so the fast tier and CI never do.
"""

from __future__ import annotations

import math

import numpy as np

G0 = 9.80665
#: The layer a rocket weathercocks in: the first few hundred metres, while it
#: is slow enough for the wind to matter.
WEATHERCOCK_LAYER_M = 300.0


def layer_mean(z, u, v, top):
    """Height-weighted mean (u, v) over [0, top] m AGL."""
    top = max(float(top), 1e-6)
    zq = np.linspace(0.0, top, 64)
    uq = np.interp(zq, z, u)
    vq = np.interp(zq, z, v)
    return float(np.trapezoid(uq, zq) / top), float(np.trapezoid(vq, zq) / top)


class ArcResult:
    __slots__ = ("x", "y", "vx", "vy", "h", "t")

    def __init__(self, x, y, vx, vy, h, t):
        self.x, self.y, self.vx, self.vy, self.h, self.t = x, y, vx, vy, h, t


def arc_apogee(h, inclination_deg, heading_deg, v_rail, k_wc, arc_factor,
               t_ascent, z, u, v):
    """Apogee ground position (m east, m north of the pad) and the ground
    velocity there, for one sample. See the module docstring."""
    phi = math.radians(90.0 - inclination_deg)
    psi = math.radians(heading_deg)
    tilt = math.tan(phi)
    tx, ty = tilt * math.sin(psi), tilt * math.cos(psi)

    wl = layer_mean(z, u, v, min(WEATHERCOCK_LAYER_M, h))
    tx -= k_wc * wl[0] / v_rail
    ty -= k_wc * wl[1] / v_rail

    if t_ascent is None:
        t_ascent = math.sqrt(2.0 * h / G0)
    wa = layer_mean(z, u, v, h)
    x = arc_factor * 2.0 * h * tx + wa[0] * t_ascent
    y = arc_factor * 2.0 * h * ty + wa[1] * t_ascent

    vh = arc_factor * math.sqrt(2.0 * G0 * h)
    vx = vh * tx + float(np.interp(h, z, u))
    vy = vh * ty + float(np.interp(h, z, v))
    return ArcResult(x, y, vx, vy, h, t_ascent)


def rocketpy_apogee(spec, mass_wo_motor, impulse_scale, inclination_deg,
                    heading_deg, z, u, v, site_elev):
    """The full tier: one RocketPy ascent. Returns an ArcResult-shaped answer
    (apogee position, ground velocity, apogee height, time)."""
    from backend.motors import load_motor_text
    from backend.onshape.aero.rocketpy_flight import RocketGeom, run_flight
    from physics.wind import WindProfile

    motors = load_motor_text(spec.motor_filename, spec.motor_file)
    if not motors:
        raise ValueError("could not read a motor from motor_file")
    motor = motors[0]
    if impulse_scale != 1.0:
        import dataclasses
        motor = dataclasses.replace(motor, thrust=[f * impulse_scale for f in motor.thrust])

    geom = RocketGeom(radius=spec.radius, nose_length=spec.nose_length,
                      nose_kind=spec.nose_kind, body_length=spec.body_length,
                      mass_without_motor=mass_wo_motor,
                      cg_from_nose=spec.cg_from_nose, fins=spec.fins)
    wind = WindProfile.from_grid(list(z + site_elev), list(u), list(v),
                                 site_elev=site_elev)
    r = run_flight(geom, motor, motor_position_from_nose=spec.motor_position_from_nose,
                   rail_length=spec.rail_length, inclination=inclination_deg,
                   heading=heading_deg, wind_profile=wind, elevation=site_elev)
    b = math.radians(r.drift_bearing)
    lb = math.radians(r.lateral_bearing_at_apogee)
    return ArcResult(r.drift_distance * math.sin(b), r.drift_distance * math.cos(b),
                     r.lateral_velocity_at_apogee * math.sin(lb),
                     r.lateral_velocity_at_apogee * math.cos(lb),
                     r.apogee, r.apogee_time)
