"""Uncertain inputs as named distributions, each carrying where it came from.

Every uncertain number in a dispersion run is a `Dist`, and a `Dist` without a
`source` is refused: a spread nobody can trace is the state the repo's
provenance convention exists to prevent. The report prints every source next
to the value it describes.

How a distribution is chosen (docs/MONTE-CARLO-DISPERSION-PLAN.md 2.4):

    a measured value with a tolerance   normal, sd = the tolerance
    known only as a range               uniform over the range
    a direction with no information     circular (uniform over 0-360)
    a quantity that cannot be negative  truncnormal with low=0
    a known value                       fixed
    a choice among a few cases          discrete

`nominal` is what the one-at-a-time sensitivity holds an input at while it
varies the others: the mean, the range's midpoint, or the fixed value. A
circular input has no meaningful centre, so its nominal is `mean` (default 0);
the ring it draws is the point of varying it.
"""

from __future__ import annotations

import math
from typing import List, Literal, Optional

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)

Kind = Literal["fixed", "normal", "truncnormal", "uniform", "circular", "discrete"]


class Dist(BaseModel):
    """One uncertain scalar. See the module docstring for which kind to pick."""

    model_config = STRICT

    dist: Kind
    source: str = Field(min_length=1, description="Where the number and its "
                        "spread came from. Required: there is no default.")
    unit: str = ""
    value: Optional[float] = None       # fixed
    mean: Optional[float] = None        # normal, truncnormal, circular centre
    sd: Optional[float] = Field(default=None, ge=0.0)
    sd_frac: Optional[float] = Field(default=None, ge=0.0, le=5.0,
                                     description="sd as a fraction of mean")
    low: Optional[float] = None         # uniform, truncnormal bound, circular
    high: Optional[float] = None
    values: Optional[List[float]] = None   # discrete
    weights: Optional[List[float]] = None

    @model_validator(mode="after")
    def _check(self):
        k = self.dist
        if k == "fixed" and self.value is None:
            raise ValueError("a fixed Dist needs value")
        if k in ("normal", "truncnormal"):
            if self.mean is None:
                raise ValueError("a %s Dist needs mean" % k)
            if (self.sd is None) == (self.sd_frac is None):
                raise ValueError("a %s Dist needs exactly one of sd, sd_frac" % k)
        if k == "truncnormal" and self.low is None and self.high is None:
            raise ValueError("a truncnormal Dist needs low and/or high")
        if k == "uniform":
            if self.low is None or self.high is None or self.high < self.low:
                raise ValueError("a uniform Dist needs low <= high")
        if k == "circular":
            lo = 0.0 if self.low is None else self.low
            hi = 360.0 if self.high is None else self.high
            if hi <= lo or hi - lo > 360.0:
                raise ValueError("a circular Dist spans at most 360 degrees")
        if k == "discrete":
            if not self.values:
                raise ValueError("a discrete Dist needs values")
            if self.weights is not None and (
                    len(self.weights) != len(self.values)
                    or any(w < 0 for w in self.weights) or sum(self.weights) <= 0):
                raise ValueError("discrete weights must match values, be >= 0 "
                                 "and not all zero")
        return self

    # -- helpers ------------------------------------------------------------

    @property
    def sigma(self) -> float:
        """Standard deviation of the distribution (before any truncation)."""
        k = self.dist
        if k == "fixed":
            return 0.0
        if k in ("normal", "truncnormal"):
            return self.sd if self.sd is not None else abs(self.mean) * self.sd_frac
        if k == "uniform":
            return (self.high - self.low) / math.sqrt(12.0)
        if k == "circular":
            lo = 0.0 if self.low is None else self.low
            hi = 360.0 if self.high is None else self.high
            return (hi - lo) / math.sqrt(12.0)
        vals = np.asarray(self.values, float)
        w = self._w()
        mu = float(np.sum(w * vals))
        return float(np.sqrt(np.sum(w * (vals - mu) ** 2)))

    def _w(self):
        if self.weights is None:
            return np.full(len(self.values), 1.0 / len(self.values))
        w = np.asarray(self.weights, float)
        return w / w.sum()

    @property
    def nominal(self) -> float:
        """The value the one-at-a-time sensitivity holds this input at."""
        k = self.dist
        if k == "fixed":
            return float(self.value)
        if k in ("normal", "truncnormal"):
            m = float(self.mean)
            if self.low is not None:
                m = max(m, self.low)
            if self.high is not None:
                m = min(m, self.high)
            return m
        if k == "uniform":
            return 0.5 * (self.low + self.high)
        if k == "circular":
            if self.mean is not None:
                return float(self.mean)
            lo = 0.0 if self.low is None else self.low
            hi = 360.0 if self.high is None else self.high
            return 0.5 * (lo + hi) if hi - lo < 360.0 else lo
        return float(np.sum(self._w() * np.asarray(self.values, float)))

    @property
    def varies(self) -> bool:
        return self.dist != "fixed" and self.sigma > 0.0

    def sample(self, rng: np.random.Generator, n: int) -> np.ndarray:
        """`n` independent draws."""
        k = self.dist
        if k == "fixed":
            return np.full(n, float(self.value))
        if k == "normal":
            return rng.normal(self.mean, self.sigma, n)
        if k == "truncnormal":
            return _truncnormal(rng, self.mean, self.sigma, self.low, self.high, n)
        if k == "uniform":
            return rng.uniform(self.low, self.high, n)
        if k == "circular":
            lo = 0.0 if self.low is None else self.low
            hi = 360.0 if self.high is None else self.high
            return rng.uniform(lo, hi, n) % 360.0
        return rng.choice(np.asarray(self.values, float), size=n, p=self._w())

    def describe(self) -> str:
        """One line for the report: '15 kg, normal sd 0.45 (weighed ...)'."""
        u = (" " + self.unit) if self.unit else ""
        k = self.dist
        if k == "fixed":
            body = "%g%s, fixed" % (self.value, u)
        elif k in ("normal", "truncnormal"):
            body = "%g%s, %s sd %.3g%s" % (self.mean, u, k, self.sigma, u)
            if self.low is not None or self.high is not None:
                body += " in [%s, %s]" % (
                    "-inf" if self.low is None else "%g" % self.low,
                    "inf" if self.high is None else "%g" % self.high)
        elif k == "uniform":
            body = "uniform %g-%g%s" % (self.low, self.high, u)
        elif k == "circular":
            lo = 0.0 if self.low is None else self.low
            hi = 360.0 if self.high is None else self.high
            body = "uniform bearing %g-%g%s" % (lo, hi, u)
        else:
            body = "one of %s%s" % (", ".join("%g" % v for v in self.values), u)
        return "%s (%s)" % (body, self.source)


def fixed(value: float, source: str, unit: str = "") -> Dist:
    return Dist(dist="fixed", value=value, source=source, unit=unit)


def _truncnormal(rng, mean, sd, low, high, n):
    """Rejection sampling; falls back to clipping if the window is tiny.

    A window holding under ~1% of the mass would loop for ever, and a
    truncation that tight means the bound, not the normal, is the
    distribution -- so it is clipped and the caller's spread was wrong.
    """
    lo = -np.inf if low is None else low
    hi = np.inf if high is None else high
    if sd == 0.0:
        return np.full(n, min(max(mean, lo), hi))
    out = np.empty(0)
    for _ in range(50):
        draw = rng.normal(mean, sd, max(2 * n, 64))
        draw = draw[(draw >= lo) & (draw <= hi)]
        out = np.concatenate([out, draw])
        if out.size >= n:
            return out[:n]
    return np.clip(rng.normal(mean, sd, n), lo, hi)
