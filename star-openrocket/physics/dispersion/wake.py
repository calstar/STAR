"""Canopies on one line: the lower one's wake costs the upper one drag.

Falling, the air moves up past the system, so a canopy flies in the wake of
every canopy rigged below it on the shared line (closer to the airframe), and
sees a lower dynamic pressure. Its drag is scaled by the wake's mean
dynamic-pressure ratio over its own projected disc.

Named models, so a report can say which assumption produced the answer:

``far_wake`` -- the self-similar axisymmetric far wake (a textbook result,
e.g. Tennekes & Lumley, *A First Course in Turbulence*, ch. 4; Pope,
*Turbulent Flows*, ch. 5): with the upstream body's momentum thickness
``theta`` from ``pi theta^2 = CdS / 2``, the centreline velocity deficit is
``u0/U = C (x/theta)^(-2/3)`` and the half-width is
``r_half = R theta (x/theta)^(1/3)``, Gaussian across. C and R are not taken
from a cited fit for parachutes: C is a sampled input (`Wake.coef`, default
1.0-2.2), R is fixed at 0.8 (`R_HALF`). A canopy does not hang exactly in the
wake centre -- the two swing on their risers -- so the deficit is multiplied by
a sampled `Wake.alignment` (1 = exactly in line, 0 = out of the wake).

The far-wake form is not valid close behind the body; below `S_MIN`
momentum thicknesses it is held at its `S_MIN` value and the run warns.

A STAR rigging check (2026-05-03 lost rocket: 60 in Iris Ultra 40 ft above a
48 in) puts the upper canopy at x/theta ~ 19, retaining 51-78 % of its drag
in line for C = 2.2 ... 1.0 (53-77 % with R fixed at 0.8).
"""

from __future__ import annotations

import math

#: Half-width constant of the Gaussian wake profile (see module doc).
R_HALF = 0.8
#: Closer than this many momentum thicknesses the far-wake form is held here.
S_MIN = 4.0
#: The deficit never exceeds this (a canopy in a wake still flies).
DEFICIT_MAX = 0.9


def far_wake_deficit(cds_up, x, area_down, coef, r_half=R_HALF):
    """Mean velocity deficit (fraction of U) over a disc of `area_down` m^2
    centred `x` m behind a body of drag area `cds_up` m^2. Returns
    (deficit, clamped) where clamped says x was inside the near field."""
    theta = math.sqrt(cds_up / (2.0 * math.pi))
    s = x / theta
    clamped = s < S_MIN
    s = max(s, S_MIN)
    u0 = coef * s ** (-2.0 / 3.0)
    rh = r_half * theta * s ** (1.0 / 3.0)
    a2 = area_down / math.pi                    # disc radius squared
    k = math.log(2.0) / rh ** 2
    ka = k * a2
    avg = (1.0 - math.exp(-ka)) / ka if ka > 1e-12 else 1.0
    return min(u0 * avg, DEFICIT_MAX), clamped


MODELS = {"far_wake": far_wake_deficit}


def drag_factors(canopies, coef, alignment, model="far_wake"):
    """Drag multiplier per canopy.

    `canopies`: list of (cds, line_position_m or None, projected_area_m2), the
    canopies that are open in this sample. A canopy without a position takes
    no part. Each canopy is scaled by (1 - alignment * deficit)^2 for every
    positioned canopy below it. Returns (factors, notes).
    """
    fn = MODELS[model]
    out = [1.0] * len(canopies)
    notes = []
    for j, (_, pj, aj) in enumerate(canopies):
        if pj is None:
            continue
        for i, (ci, pi, _) in enumerate(canopies):
            if i == j or pi is None or pi >= pj:
                continue
            dfc, clamped = fn(ci, pj - pi, aj, coef)
            out[j] *= (1.0 - alignment * dfc) ** 2
            if clamped:
                notes.append("wake: canopies closer than the far-wake range; held at %g "
                             "momentum thicknesses" % S_MIN)
    return out, notes
