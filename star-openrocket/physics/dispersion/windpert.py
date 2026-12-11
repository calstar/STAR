"""The best-estimate wind for a launch, and random errors around it.

Two jobs:

`BaseWind` turns the spec's resolved sources into one profile on a fixed
height grid. Sources at the same time are blended by weight (a sounding and a
model field for the same hour); sources at different times are interpolated
linearly in time, so a launch-time offset moves the wind the way the
atmosphere moved between the two analyses.

`Perturber` draws an error field per sample. The error at each level is
normal with the spec's sigma, and the levels are correlated with
`exp(-|dz| / L)`. That correlation is the load-bearing choice: independent
errors per level average out over a descent through 30 levels, and the
landing area comes out several times too small (docs/MONTE-CARLO-DISPERSION-
PLAN.md 2.2, and `tests/recovery/test_dispersion_verification.py`).
"""

from __future__ import annotations

import math

import numpy as np

#: Grid spacing, m. The sources are tens of levels; 100 m resolves the shear a
#: canopy feels without making the per-sample Config validation expensive.
GRID_DZ = 100.0
#: Below this a level's direction is not meaningful; it borrows the nearest
#: level that has one.
CALM = 0.5


def height_grid(top_agl):
    n = int(math.ceil(max(top_agl, GRID_DZ) / GRID_DZ)) + 1
    return np.arange(n) * GRID_DZ


def _interp_flat(xq, x, y):
    """np.interp holds the end values outside the table -- the same 'no
    extrapolation of a fitted slope' rule `physics.wind` uses."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    order = np.argsort(x)
    return np.interp(xq, x[order], y[order])


class BaseWind:
    """Best-estimate u/v on `z_agl` for any launch time."""

    def __init__(self, sources, z_agl, site_elev):
        self.z = np.asarray(z_agl, float)
        self.site_elev = float(site_elev)
        h = self.z + self.site_elev
        groups = {}
        for s in sources:
            key = s.time_utc.timestamp() if s.time_utc is not None else None
            groups.setdefault(key, []).append(s)
        self._times = []
        self._fields = []
        for key in sorted(groups, key=lambda k: (k is None, k or 0.0)):
            members = groups[key]
            w = np.array([m.weight for m in members], float)
            w = w / w.sum()
            u = sum(wi * _interp_flat(h, m.heights_msl, m.u) for wi, m in zip(w, members))
            v = sum(wi * _interp_flat(h, m.heights_msl, m.v) for wi, m in zip(w, members))
            self._times.append(key)
            self._fields.append((u, v))
        self.timed = [t for t in self._times if t is not None]

    def at(self, t_epoch=None):
        """(u, v) arrays at launch time `t_epoch` (POSIX seconds) or, with no
        time or no timed sources, the blend of everything."""
        timed = [(t, f) for t, f in zip(self._times, self._fields) if t is not None]
        if t_epoch is None or len(timed) == 0:
            return self._blend_all()
        if len(timed) == 1 or t_epoch <= timed[0][0]:
            return timed[0][1]
        if t_epoch >= timed[-1][0]:
            return timed[-1][1]
        for (t0, f0), (t1, f1) in zip(timed, timed[1:]):
            if t0 <= t_epoch <= t1:
                a = (t_epoch - t0) / (t1 - t0)
                return ((1 - a) * f0[0] + a * f1[0], (1 - a) * f0[1] + a * f1[1])
        return timed[-1][1]

    def _blend_all(self):
        u = np.mean([f[0] for f in self._fields], axis=0)
        v = np.mean([f[1] for f in self._fields], axis=0)
        return u, v


class MemberWinds:
    """`members='sample'`: each source is a whole atmosphere on the grid.
    `medoid` is the member nearest the ensemble mean (RMS over the grid), the
    one held fixed when a sensitivity group does not vary the wind member."""

    def __init__(self, sources, z_agl, site_elev):
        h = np.asarray(z_agl, float) + float(site_elev)
        self.fields = [(_interp_flat(h, s.heights_msl, s.u), _interp_flat(h, s.heights_msl, s.v))
                       for s in sources]
        w = np.array([s.weight for s in sources], float)
        self.p = w / w.sum()
        u = np.array([f[0] for f in self.fields])
        v = np.array([f[1] for f in self.fields])
        self.mean = (self.p @ u, self.p @ v)
        rms = ((u - self.mean[0]) ** 2 + (v - self.mean[1]) ** 2).mean(axis=1)
        self.medoid = int(np.argmin(rms))

    def at(self, k):
        return self.fields[int(k)]


def _sigma_on(sigma, h_msl):
    if isinstance(sigma, (int, float)):
        return np.full(len(h_msl), float(sigma))
    tab = np.asarray(sigma, float)
    return _interp_flat(h_msl, tab[:, 0], tab[:, 1])


class Perturber:
    """Correlated error fields on the grid. `normals` draws the random part;
    `apply` turns one draw into a wind. Splitting them lets the sampler keep
    every random number in one place, seeded once."""

    def __init__(self, unc, z_agl, site_elev):
        self.mode = unc.mode
        self.z = np.asarray(z_agl, float)
        h = self.z + site_elev
        self.s1 = _sigma_on(unc.sigma_speed, h)
        self.s2 = (np.radians(_sigma_on(unc.sigma_dir_deg, h))
                   if unc.mode == "speed_dir" else self.s1)
        dz = np.abs(self.z[:, None] - self.z[None, :])
        cov = np.exp(-dz / unc.corr_length_m)
        self.chol = np.linalg.cholesky(cov + 1e-10 * np.eye(len(self.z)))

    def normals(self, rng, n):
        """(n, 2, nz) correlated standard normals."""
        raw = rng.standard_normal((n, 2, len(self.z)))
        return raw @ self.chol.T

    def apply(self, u, v, eps):
        """The perturbed (u, v) for one sample's `eps` (2, nz)."""
        if self.mode == "components":
            return u + self.s1 * eps[0], v + self.s1 * eps[1]
        s = np.hypot(u, v)
        if np.all(s < CALM):
            # No direction anywhere to rotate: the error is in the vector.
            return u + self.s1 * eps[0] / math.sqrt(2), v + self.s1 * eps[1] / math.sqrt(2)
        theta = np.arctan2(u, v)
        windy = np.flatnonzero(s >= CALM)
        calm = np.flatnonzero(s < CALM)
        if calm.size:
            nearest = windy[np.abs(windy[None, :] - calm[:, None]).argmin(axis=1)]
            theta = theta.copy()
            theta[calm] = theta[nearest]
        s2 = np.maximum(0.0, s + self.s1 * eps[0])
        th2 = theta + self.s2 * eps[1]
        return s2 * np.sin(th2), s2 * np.cos(th2)
