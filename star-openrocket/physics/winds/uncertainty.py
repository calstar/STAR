"""Sizing the wind error from the sources' own disagreement.

With several independent sources for the same time (a sounding and a model,
or two models), how far apart they are at each height is evidence of how
wrong the blend may be. Two or three sources make a noisy estimate, so each
sigma is floored at `floor_speed` / `floor_dir` -- and the floor is a
placeholder until a model-vs-sounding comparison measures it for this site
(docs/MONTE-CARLO-DISPERSION-PLAN.md 2.2).
"""

from __future__ import annotations

import math

import numpy as np

from physics.dispersion.spec import WindUncertainty


def from_sources(sources, site_elev, top_agl, floor_speed=2.0, floor_dir=15.0,
                 dz=250.0, corr_length_m=1500.0, floor_source=None):
    grid = np.arange(0.0, top_agl + dz, dz) + site_elev
    if len(sources) < 2:
        return WindUncertainty(
            mode="speed_dir", sigma_speed=floor_speed, sigma_dir_deg=floor_dir,
            corr_length_m=corr_length_m,
            source=floor_source or ("only one source: the floor, %g m/s and %g deg -- a "
                                    "placeholder, not measured for this site"
                                    % (floor_speed, floor_dir)))
    sp, di = [], []
    for s in sources:
        h = np.asarray(s.heights_msl, float)
        o = np.argsort(h)
        u = np.interp(grid, h[o], np.asarray(s.u, float)[o])
        v = np.interp(grid, h[o], np.asarray(s.v, float)[o])
        sp.append(np.hypot(u, v))
        di.append(np.arctan2(u, v))
    sp = np.array(sp)
    di = np.array(di)
    s_speed = np.maximum(sp.std(axis=0, ddof=1), floor_speed)
    R = np.hypot(np.cos(di).mean(axis=0), np.sin(di).mean(axis=0))
    circ = np.degrees(np.sqrt(-2.0 * np.log(np.clip(R, 1e-9, 1.0))))
    # direction disagreement means little where the wind is light
    s_dir = np.maximum(np.where(sp.mean(axis=0) < 1.0, 45.0, circ), floor_dir)
    return WindUncertainty(
        mode="speed_dir",
        sigma_speed=[(float(h), float(s)) for h, s in zip(grid, s_speed)],
        sigma_dir_deg=[(float(h), float(s)) for h, s in zip(grid, s_dir)],
        corr_length_m=corr_length_m,
        source="disagreement between %d sources (%s), floored at %g m/s and %g deg "
               "(floor is a placeholder)" % (len(sources), ", ".join(s.label for s in sources),
                                              floor_speed, floor_dir))


def circular_mean_deg(angles):
    a = np.radians(angles)
    return math.degrees(math.atan2(np.sin(a).mean(), np.cos(a).mean())) % 360.0
