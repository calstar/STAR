"""Turning a cloud of landing points into things a search team can use.

All positions are metres east (x) and north (y) of the pad. `to_latlon`
converts with the WGS84 radii of curvature at the pad -- a local tangent
plane, good to well under a metre over the ~20 km a dispersion spans.

Two kinds of area, because they answer different questions:

* **Containment ellipse** -- the normal-theory ellipse holding p of the
  points: semi-axes sqrt(-2 ln(1-p) * lambda) on the covariance's
  eigenvalues. Cheap, comparable across runs, and wrong when the cloud is
  not elliptical (two scenarios, or a banana).
* **Highest-density region** -- the smallest region holding p of the points,
  from a Gaussian KDE whose kernel is sized from a robust spread, so a far
  failure cluster does not blur the nominal one (see `hdr`). The threshold is the (1-p) quantile of the density at
  the samples themselves (Hyndman 1996), so it needs no grid integration;
  the grid is only for drawing the contour and measuring its area.

The search grid ranks fixed cells by the fraction of samples in them, so
searching in rank order covers the most probability per cell walked.
"""

from __future__ import annotations

import math

import numpy as np

WGS84_A = 6378137.0
WGS84_E2 = 6.69437999014e-3


def radii(lat0):
    """(meridional, prime-vertical) radii of curvature, m, at latitude lat0."""
    s = math.sin(math.radians(lat0))
    w = 1.0 - WGS84_E2 * s * s
    return WGS84_A * (1.0 - WGS84_E2) / w ** 1.5, WGS84_A / math.sqrt(w)


def to_latlon(x, y, lat0, lon0):
    M, N = radii(lat0)
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    lat = lat0 + np.degrees(y / M)
    lon = lon0 + np.degrees(x / (N * math.cos(math.radians(lat0))))
    return lat, lon


def to_enu(lat, lon, lat0, lon0):
    M, N = radii(lat0)
    y = np.radians(np.asarray(lat, float) - lat0) * M
    x = np.radians(np.asarray(lon, float) - lon0) * N * math.cos(math.radians(lat0))
    return x, y


# -- ellipses -----------------------------------------------------------------

def ellipse(x, y, p, n_pts=72):
    """The normal-theory containment ellipse for probability p."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    cx, cy = float(x.mean()), float(y.mean())
    if x.size < 3:
        return {"p": p, "center": [cx, cy], "semi_major": 0.0, "semi_minor": 0.0,
                "bearing_major_deg": 0.0, "area_m2": 0.0, "polygon": []}
    cov = np.cov(np.vstack([x, y]))
    lam, vec = np.linalg.eigh(cov)
    lam = np.clip(lam, 0.0, None)
    k = math.sqrt(-2.0 * math.log(1.0 - p))
    a, b = k * math.sqrt(lam[1]), k * math.sqrt(lam[0])
    major = vec[:, 1]
    bearing = math.degrees(math.atan2(major[0], major[1])) % 180.0
    t = np.linspace(0.0, 2 * math.pi, n_pts, endpoint=False)
    pts = (np.outer(a * np.cos(t), major) + np.outer(b * np.sin(t), vec[:, 0])
           + [cx, cy])
    return {"p": p, "center": [cx, cy], "semi_major": a, "semi_minor": b,
            "bearing_major_deg": bearing, "area_m2": math.pi * a * b,
            "polygon": pts.tolist()}


def sigma_summary(x, y):
    """1-sigma along the major and minor axes, and the radial sigma."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if x.size < 2:
        return {"sigma_major": 0.0, "sigma_minor": 0.0, "sigma_radial": 0.0}
    lam = np.clip(np.linalg.eigvalsh(np.cov(np.vstack([x, y]))), 0.0, None)
    return {"sigma_major": float(math.sqrt(lam[1])),
            "sigma_minor": float(math.sqrt(lam[0])),
            "sigma_radial": float(math.sqrt(lam.sum()))}


# -- highest-density regions --------------------------------------------------

#: Grid cells per axis are chosen so a cell is at most a third of the kernel
#: width, between these bounds.
GRID_MIN, GRID_MAX = 64, 512


def _robust_frame(x, y):
    """Centre, principal axes and a robust 1-sigma along each.

    The scale along each axis is the smaller of the standard deviation and
    1.4826 x MAD. For one cloud the two agree; for a nominal cluster plus a
    far failure cluster the standard deviation is the distance between them,
    and a kernel that wide smears both clusters over the field between.
    """
    pts = np.vstack([x, y])
    centre = np.median(pts, axis=1)
    _, vec = np.linalg.eigh(np.cov(pts))
    proj = vec.T @ (pts - centre[:, None])
    sd = proj.std(axis=1)
    mad = 1.4826 * np.median(np.abs(proj - np.median(proj, axis=1)[:, None]), axis=1)
    s = np.where(mad > 0.0, np.minimum(sd, mad), sd)
    return centre, vec, s


def hdr(x, y, levels):
    """Highest-density regions for each p in `levels`. See module docstring.

    Returns {"levels": [{p, area_m2, contours}], "note"}. A cloud with no
    spread (every sample on one point, or on a line) has no density to
    contour; that comes back with empty contours and a note, not an error.

    The density is a binned Gaussian KDE in coordinates whitened by
    `_robust_frame`, with Scott's factor n^(-1/6) (two dimensions): an
    isotropic kernel there is an ellipse along the cloud's own axes in
    metres, as wide as one cluster's spread, not the whole cloud's.
    """
    from scipy.ndimage import gaussian_filter, map_coordinates

    x = np.asarray(x, float)
    y = np.asarray(y, float)
    out = {"levels": [], "note": ""}
    if x.size < 10:
        out["note"] = "too few samples to estimate a density"
        return out
    lam = np.linalg.eigvalsh(np.cov(np.vstack([x, y])))
    if lam[0] <= 1e-9 * max(lam[1], 1e-12) or lam[1] <= 1e-9:
        out["note"] = "the landing points have no 2-D spread; no density contour"
        return out
    centre, vec, s = _robust_frame(x, y)
    if s.min() <= 1e-9 * s.max():
        out["note"] = "the landing points have no 2-D spread; no density contour"
        return out
    u, v = (vec.T @ (np.vstack([x, y]) - centre[:, None])) / s[:, None]
    n = x.size
    h = n ** (-1.0 / 6.0)
    pad = 4.0 * h

    def axis(a):
        lo, hi = a.min() - pad, a.max() + pad
        m = int(min(GRID_MAX, max(GRID_MIN, math.ceil((hi - lo) / (h / 3.0)))))
        return np.linspace(lo, hi, m + 1)

    eu, ev = axis(u), axis(v)
    du, dv = eu[1] - eu[0], ev[1] - ev[0]
    H, _, _ = np.histogram2d(v, u, bins=[ev, eu])          # rows v, columns u
    F = gaussian_filter(H, sigma=(h / dv, h / du), mode="constant") / (n * du * dv)
    cu = 0.5 * (eu[:-1] + eu[1:])
    cv = 0.5 * (ev[:-1] + ev[1:])
    dens_at = map_coordinates(F, [(v - cv[0]) / dv, (u - cu[0]) / du], order=1)
    jac = float(s[0] * s[1])                              # whitened area -> m^2

    def to_xy(line):
        q = np.asarray(line, float) * s
        return (centre + q @ vec.T).tolist()

    for p in levels:
        thr = float(np.quantile(dens_at, 1.0 - p))
        area = float((F >= thr).sum() * du * dv * jac)
        out["levels"].append({"p": p, "threshold": thr / jac, "area_m2": area,
                              "contours": [to_xy(c) for c in contour(cu, cv, F, thr)]})
    out["bandwidth_m"] = float(h * s.max())
    return out


def contour(xs, ys, F, level):
    """Closed polylines of F == level, by marching squares.

    F is zero-padded by one cell first so every contour closes inside the
    grid. Saddles (cases 5 and 10) are split on the cell-centre average.
    """
    F = np.pad(F, 1, constant_values=0.0)
    dx = xs[1] - xs[0]
    dy = ys[1] - ys[0]
    xs = np.concatenate([[xs[0] - dx], xs, [xs[-1] + dx]])
    ys = np.concatenate([[ys[0] - dy], ys, [ys[-1] + dy]])
    ny, nx = F.shape
    B = F >= level
    segs = []

    def edge(i, j, side):
        # side 0 bottom (j,i)-(j,i+1), 1 right (j,i+1)-(j+1,i+1),
        # 2 top (j+1,i)-(j+1,i+1), 3 left (j,i)-(j+1,i)
        if side == 0:
            a, b, pa, pb = F[j, i], F[j, i + 1], (xs[i], ys[j]), (xs[i + 1], ys[j])
        elif side == 1:
            a, b, pa, pb = F[j, i + 1], F[j + 1, i + 1], (xs[i + 1], ys[j]), (xs[i + 1], ys[j + 1])
        elif side == 2:
            a, b, pa, pb = F[j + 1, i], F[j + 1, i + 1], (xs[i], ys[j + 1]), (xs[i + 1], ys[j + 1])
        else:
            a, b, pa, pb = F[j, i], F[j + 1, i], (xs[i], ys[j]), (xs[i], ys[j + 1])
        t = 0.5 if b == a else (level - a) / (b - a)
        return (pa[0] + t * (pb[0] - pa[0]), pa[1] + t * (pb[1] - pa[1]))

    table = {1: [(3, 0)], 2: [(0, 1)], 3: [(3, 1)], 4: [(1, 2)], 6: [(0, 2)],
             7: [(3, 2)], 8: [(2, 3)], 9: [(2, 0)], 11: [(2, 1)], 12: [(1, 3)],
             13: [(1, 0)], 14: [(0, 3)]}
    cand = np.argwhere(B[:-1, :-1] | B[1:, :-1] | B[:-1, 1:] | B[1:, 1:])
    for j, i in cand:
        c = (int(B[j, i]) | int(B[j, i + 1]) << 1 | int(B[j + 1, i + 1]) << 2
             | int(B[j + 1, i]) << 3)
        if c in (0, 15):
            continue
        if c in (5, 10):
            centre = 0.25 * (F[j, i] + F[j, i + 1] + F[j + 1, i] + F[j + 1, i + 1]) >= level
            if c == 5:
                pairs = [(3, 2), (1, 0)] if centre else [(3, 0), (1, 2)]
            else:
                pairs = [(0, 1), (2, 3)] if centre else [(2, 1), (0, 3)]
        else:
            pairs = table[c]
        for s0, s1 in pairs:
            segs.append((edge(i, j, s0), edge(i, j, s1)))
    return _join(segs)


def _join(segs):
    """Chain segments sharing endpoints into polylines."""
    key = lambda p: (round(p[0], 6), round(p[1], 6))  # noqa: E731
    nxt = {}
    for a, b in segs:
        nxt.setdefault(key(a), []).append((a, b))
    used = set()
    lines = []
    for idx, (a, b) in enumerate(segs):
        if (key(a), key(b)) in used:
            continue
        used.add((key(a), key(b)))
        line = [a, b]
        cur = b
        for _ in range(len(segs)):
            cands = [s for s in nxt.get(key(cur), []) if (key(s[0]), key(s[1])) not in used]
            if not cands:
                break
            s = cands[0]
            used.add((key(s[0]), key(s[1])))
            line.append(s[1])
            cur = s[1]
            if key(cur) == key(line[0]):
                break
        lines.append([[float(p[0]), float(p[1])] for p in line])
    return lines


def polygon_area(poly):
    """Shoelace area of a closed polyline, m^2."""
    if len(poly) < 3:
        return 0.0
    p = np.asarray(poly, float)
    return 0.5 * abs(float(np.dot(p[:, 0], np.roll(p[:, 1], 1))
                           - np.dot(p[:, 1], np.roll(p[:, 0], 1))))


# -- search grid --------------------------------------------------------------

def search_grid(x, y, cell, cover=0.99, cap=5000):
    """Cells of side `cell` m on a grid anchored at the pad, ranked by the
    fraction of samples landing in each, until `cover` of the probability is
    listed (or `cap` cells)."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    n = x.size
    if n == 0:
        return []
    ix = np.floor(x / cell).astype(np.int64)
    iy = np.floor(y / cell).astype(np.int64)
    cells, counts = np.unique(np.vstack([ix, iy]).T, axis=0, return_counts=True)
    order = np.argsort(-counts, kind="stable")
    out = []
    cum = 0.0
    for rank, k in enumerate(order, 1):
        p = counts[k] / n
        cum += p
        i, j = int(cells[k][0]), int(cells[k][1])
        out.append({"rank": rank, "ix": i, "iy": j,
                    "x0": i * cell, "y0": j * cell,
                    "x1": (i + 1) * cell, "y1": (j + 1) * cell,
                    "p": float(p), "cum": float(cum)})
        if cum >= cover or rank >= cap:
            break
    return out


# -- correlation --------------------------------------------------------------

def _rank(a):
    order = np.argsort(a, kind="mergesort")
    r = np.empty(len(a), float)
    r[order] = np.arange(len(a), dtype=float)
    # average ties
    vals, inv, cnt = np.unique(a, return_inverse=True, return_counts=True)
    if np.any(cnt > 1):
        sums = np.bincount(inv, weights=r)
        r = sums[inv] / cnt[inv]
    return r


def spearman(a, b):
    """Rank correlation; 0 when either side does not vary."""
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    if a.size < 3 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return 0.0
    ra, rb = _rank(a), _rank(b)
    ra -= ra.mean()
    rb -= rb.mean()
    d = math.sqrt(float((ra * ra).sum() * (rb * rb).sum()))
    return float((ra * rb).sum() / d) if d else 0.0


def major_axis(x, y):
    """Unit vector of the cloud's major axis (east, north)."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if x.size < 2:
        return np.array([0.0, 1.0])
    _, vec = np.linalg.eigh(np.cov(np.vstack([x, y])))
    return vec[:, 1]
