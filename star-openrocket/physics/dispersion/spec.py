"""What a dispersion run takes. One JSON/YAML document; the API and the
lost-rocket tool accept the same thing.

Values travel, not recipes: the wind arrives as resolved profiles (u/v vs
height MSL) with the sources that produced them, exactly as `ProfileWind`
does for a single run. Fetching a sounding or a model field is
`physics.winds`' job and happens before a spec exists.

Every uncertain number is a `Dist` with a `source`. The defaults below that
are *not* measurements say so in their source string, and the report prints
them, so a placeholder can never pass for data.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from physics.dispersion.dists import Dist, fixed
from physics.schema import D_BODY_MAX, L_BODY_MAX, Trigger

STRICT = ConfigDict(extra="forbid", allow_inf_nan=False)

#: n is capped so a typo cannot queue a day of work. 20k descents at ~25 ms is
#: ~8 min on one core; the job runner reports progress.
N_MAX = 20000


#: "Deployed at apogee" fires after the altimeter detects apogee, not at the
#: instant: ~1 s for a barometric altimeter's descent-confirmation window
#: (placeholder -- typical, not measured for a STAR altimeter). It also keeps
#: the solver off a zero-airspeed line stretch, which it refuses.
APOGEE_DETECT_S = 1.0


def _default(src):
    return "default placeholder -- %s; replace with a measured value" % src


class Parachute(BaseModel):
    """One canopy. Give either `area` + `cd` or a `CdS` distribution."""

    model_config = STRICT

    name: str = "main"
    area: Optional[float] = Field(default=None, gt=0.0, le=2000.0,
                                  description="Reference area the Cd refers "
                                  "to, m^2 (the maker's quoted area).")
    cd: Optional[Dist] = None
    CdS: Optional[Dist] = Field(default=None, description="Drag area directly, "
                                "m^2, instead of area x cd.")
    D0: Optional[float] = Field(default=None, gt=0.0, le=100.0,
                                description="Nominal diameter, m. Enters only "
                                "the filling distance; defaults to the "
                                "diameter of `area`.")
    m_c: float = Field(default=0.0, ge=0.0, description="Canopy + lines mass, kg.")
    trigger: Trigger = Field(default_factory=lambda: Trigger(kind="TIME", value=APOGEE_DETECT_S),
                             description="Default: at apogee, after the "
                             "altimeter's apogee-detect lag.")
    delay: float = Field(default=0.0, ge=0.0)
    line_position_m: Optional[float] = Field(
        default=None, ge=0.0, le=200.0,
        description="Where this canopy rides on the shared recovery line: "
        "distance from the airframe, m. Canopies lower on the line (smaller "
        "value) fly upstream while descending and cost the ones above them "
        "drag (`DispersionSpec.wake`). Leave empty for no wake interaction.")

    @property
    def projected_area(self) -> float:
        """The disc the canopy presents to a wake: the maker's area, else
        the nominal diameter's."""
        return self.area if self.area is not None else math.pi * self.D0 ** 2 / 4.0

    @model_validator(mode="after")
    def _check(self):
        if self.CdS is None and (self.area is None or self.cd is None):
            raise ValueError("parachute %r needs area + cd, or CdS" % self.name)
        if self.CdS is not None and self.cd is not None:
            raise ValueError("parachute %r: give CdS or cd, not both" % self.name)
        if self.D0 is None and self.area is None:
            raise ValueError("parachute %r needs D0 when only CdS is given"
                             % self.name)
        return self

    @property
    def diameter(self) -> float:
        if self.D0 is not None:
            return self.D0
        return math.sqrt(4.0 * self.area / math.pi)

    def drag_dist(self) -> Dist:
        """The Dist that is sampled: cd (times area) or CdS."""
        return self.CdS if self.CdS is not None else self.cd

    def drag_area(self, draw: float) -> float:
        """CdS for one draw of `drag_dist()`."""
        return draw if self.CdS is not None else draw * self.area


class Vehicle(BaseModel):
    model_config = STRICT

    mass: Dist = Field(description="Descending mass after burnout, kg.")
    d_body: float = Field(gt=0.0, le=D_BODY_MAX, description="Airframe diameter, m.")
    l_body: float = Field(gt=0.0, le=L_BODY_MAX, description="Airframe length, m.")


class Rail(BaseModel):
    model_config = STRICT

    inclination: Dist = Field(description="Rail angle above horizontal, deg "
                              "(90 = vertical).")
    heading: Dist = Field(default_factory=lambda: Dist(
        dist="circular", unit="deg", source="not recorded: any bearing"),
        description="Compass bearing the rail tilts TOWARD, deg.")


class ArcAscent(BaseModel):
    """The fast-tier ascent: a vacuum arc tuned to the apogee, plus
    weathercocking and wind advection. See `physics.dispersion.ascent`."""

    model_config = STRICT

    model: Literal["arc"] = "arc"
    apogee: Dist = Field(description="Apogee AGL, m.")
    v_off_rail: Dist = Field(default_factory=lambda: Dist(
        dist="uniform", low=20.0, high=35.0, unit="m/s",
        source=_default("typical high-power rail exit speed")))
    weathercock_gain: Dist = Field(default_factory=lambda: Dist(
        dist="uniform", low=0.3, high=1.0,
        source=_default("surrogate weathercock gain; calibrate against "
                        "RocketPy or a recovered flight")))
    arc_factor: Dist = Field(default_factory=lambda: fixed(
        1.0, _default("vacuum ballistic arc, x = 2 h tan(phi)")))
    ascent_time: Optional[Dist] = Field(default=None, description="Pad to "
                                        "apogee, s. Default sqrt(2h/g).")


class RocketPyAscent(BaseModel):
    """The full tier: RocketPy 6-DOF per sample. Needs rocketpy installed
    (requirements-flight.txt) and a described airframe and motor."""

    model_config = STRICT

    model: Literal["rocketpy"] = "rocketpy"
    radius: float = Field(gt=0.0, le=1.0)
    nose_length: float = Field(gt=0.0, le=10.0)
    nose_kind: str = "ogive"
    body_length: float = Field(gt=0.0, le=50.0)
    mass_without_motor: Dist
    cg_from_nose: float = Field(gt=0.0)
    fins: Optional[Tuple[int, float, float, float, float, float]] = Field(
        default=None, description="(n, root, tip, span, sweep, position from nose)")
    motor_file: str = Field(min_length=10, description="The motor's thrust "
                            "curve as RASP (.eng) or RockSim (.rse) text.")
    motor_filename: str = Field(default="motor.eng", description="Its file "
                                "name; the extension picks the parser.")
    motor_position_from_nose: float = Field(gt=0.0)
    rail_length: float = Field(default=1.0, gt=0.0, le=30.0)
    impulse_scale: Dist = Field(default_factory=lambda: fixed(
        1.0, "motor as catalogued"))


AscentSpec = Union[ArcAscent, RocketPyAscent]


class WindSource(BaseModel):
    """One resolved wind profile and where it came from."""

    model_config = STRICT

    label: str
    source: str = Field(min_length=1)
    time_utc: Optional[datetime] = None
    heights_msl: List[float] = Field(min_length=1, max_length=1000)
    u: List[float] = Field(min_length=1, max_length=1000)
    v: List[float] = Field(min_length=1, max_length=1000)
    weight: float = Field(default=1.0, gt=0.0)

    @model_validator(mode="after")
    def _check(self):
        if not (len(self.heights_msl) == len(self.u) == len(self.v)):
            raise ValueError("wind source %r: heights, u, v differ in length"
                             % self.label)
        return self


class WindUncertainty(BaseModel):
    """How wrong the best-estimate wind may be.

    `speed_dir`: a speed error (m/s) and a direction rotation (deg) per level.
    `components`: independent u and v errors (m/s) per level, for a
    climatology fallback where direction itself is unknown.

    Errors are correlated over `corr_length_m` of height: a real forecast is
    wrong in a smooth way, and independent noise per level cancels over the
    descent and draws a falsely small area.

    A sigma may be a scalar or a table `[[height_msl, sigma], ...]`.
    """

    model_config = STRICT

    mode: Literal["speed_dir", "components"] = "speed_dir"
    sigma_speed: Union[float, List[Tuple[float, float]]] = 2.0
    sigma_dir_deg: Union[float, List[Tuple[float, float]]] = 15.0
    corr_length_m: float = Field(default=1500.0, gt=0.0)
    source: str = Field(default=_default("2 m/s, 15 deg: not measured for "
                                         "this site; see the plan, 2.2"))


class Wind(BaseModel):
    model_config = STRICT

    sources: List[WindSource] = Field(min_length=1)
    uncertainty: WindUncertainty = Field(default_factory=WindUncertainty)
    members: Literal["blend", "sample"] = Field(
        default="blend", description="'blend': the sources make one best "
        "estimate (weighted at a time, interpolated between times) and the "
        "uncertainty is drawn around it. 'sample': each source is one "
        "possible atmosphere -- a forecast ensemble member, or a past day of "
        "the month -- and each Monte Carlo sample flies one of them, drawn by "
        "weight, with the uncertainty drawn around that.")

    @model_validator(mode="after")
    def _check(self):
        if self.members == "sample" and len(self.sources) < 2:
            raise ValueError("members='sample' needs two or more wind sources")
        return self


class Wake(BaseModel):
    """How canopies on one line shadow each other (`physics.dispersion.wake`).
    Acts only when two or more open canopies carry `line_position_m`."""

    model_config = STRICT

    model: Literal["far_wake"] = "far_wake"
    coef: Dist = Field(default_factory=lambda: Dist(
        dist="uniform", low=1.0, high=2.2,
        source=_default("far-wake centreline constant C, 1.0-2.2: the range that "
                        "brackets the textbook axisymmetric-wake scaling, not a "
                        "parachute measurement")))
    alignment: Dist = Field(default_factory=lambda: Dist(
        dist="uniform", low=0.5, high=1.0,
        source=_default("how squarely the upper canopy hangs in the lower one's "
                        "wake, 0.5-1 (1 = exactly in line); swing not measured")))


ScenarioKind = Literal["nominal", "partial", "single", "ballistic"]


class Scenario(BaseModel):
    """A way the recovery may have gone. Samples are drawn in proportion to
    `weight`. `partial` multiplies every drag area by `factor`; `single`
    keeps only the smallest canopy (or `keep`); `ballistic` opens nothing."""

    model_config = STRICT

    name: str
    kind: ScenarioKind
    weight: float = Field(ge=0.0)
    factor: Optional[Dist] = None
    keep: Optional[str] = None
    source: str = "team judgement"

    @model_validator(mode="after")
    def _check(self):
        if self.kind == "partial" and self.factor is None:
            raise ValueError("a partial scenario needs factor")
        return self


def default_scenarios():
    return [Scenario(name="nominal", kind="nominal", weight=1.0,
                     source="as designed")]


class DispersionSpec(BaseModel):
    """A complete dispersion run."""

    model_config = STRICT

    name: str = "dispersion"
    launch_time_utc: Optional[datetime] = None
    launch_time_offset_min: Optional[Dist] = Field(
        default=None, description="Uncertainty in the launch time, minutes. "
        "Enters through the wind sources' times.")
    vehicle: Vehicle
    parachutes: List[Parachute] = Field(min_length=1, max_length=8)
    rail: Rail
    ascent: Union[ArcAscent, RocketPyAscent] = Field(discriminator="model")
    wind: Wind
    scenarios: List[Scenario] = Field(default_factory=default_scenarios,
                                      min_length=1)
    wake: Wake = Field(default_factory=Wake)
    airframe: Literal["axial", "broadside"] = "axial"
    n: int = Field(default=2000, ge=1, le=N_MAX)
    seed: int = 0
    sensitivity: bool = True
    n_sensitivity: int = Field(default=200, ge=10, le=5000)
    search_cell_m: float = Field(default=100.0, gt=1.0, le=5000.0)
    containment: List[float] = Field(default=[0.5, 0.8, 0.95])

    @model_validator(mode="after")
    def _check(self):
        names = [p.name for p in self.parachutes]
        if len(set(names)) != len(names):
            raise ValueError("parachute names must be unique")
        if sum(s.weight for s in self.scenarios) <= 0:
            raise ValueError("scenario weights are all zero")
        for s in self.scenarios:
            if s.keep is not None and s.keep not in names:
                raise ValueError("scenario %r keeps unknown parachute %r"
                                 % (s.name, s.keep))
        pos = [p.line_position_m for p in self.parachutes if p.line_position_m is not None]
        if len(set(pos)) != len(pos):
            raise ValueError("two parachutes at the same line_position_m")
        if any(not 0.0 < p < 1.0 for p in self.containment):
            raise ValueError("containment levels must be in (0, 1)")
        if self.launch_time_offset_min is not None and self.wind.members == "sample":
            raise ValueError("launch_time_offset_min does nothing with sampled wind "
                             "members (each member is already a whole atmosphere)")
        if self.launch_time_offset_min is not None and (
                self.launch_time_utc is None
                or not any(s.time_utc for s in self.wind.sources)):
            raise ValueError("launch_time_offset_min needs launch_time_utc and "
                             "timed wind sources")
        return self
