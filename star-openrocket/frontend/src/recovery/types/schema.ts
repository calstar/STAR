/**
 * TypeScript mirror of `physics/schema.py`.
 *
 * PLAN.md §11.11 item 1: the Pydantic models are the contract both sides build
 * against. This file is the other side of it. Field names match the Python
 * exactly -- `CdS` not `cds`, `m_c` not `mc`, `h_a` not `apogee` -- because
 * there is deliberately no translation layer (§11.7): the GUI serialises what
 * the CLI accepts, byte-identically.
 *
 * Every Pydantic model there sets `extra="forbid"`. That is the reason for the
 * `Ui*` split below: the editor needs bookkeeping the physics must never see
 * (a stable React key, which fields came from the catalog), and posting those
 * would be a 422, not a silently ignored field. `toWireConfig` in
 * `lib/serialise.ts` is the only place allowed to cross that line.
 *
 * The `Config` half of this file is settled -- schema.py exists. The `Result`
 * half is NOT: the physics agent has not written those models yet, so what is
 * here is the frontend's proposal, built to be plausible enough to lay out
 * against and reconciled when the real thing lands. Anything under RESULT is
 * provisional; anything under CONFIG is not.
 */

import type { Kind } from '../../lib/units/quantities'

// ============================================================================
// CONFIG -- mirrors schema.py, settled
// ============================================================================

export type TriggerKind = 'ALTITUDE' | 'TIME'

export interface Trigger {
  kind: TriggerKind
  /** Altitude AGL in m for ALTITUDE; seconds after apogee for TIME (§4.0). */
  value: number
}

export interface Device {
  name: string
  /** Full-open drag area, m². One atomic symbol -- never factored (§1.2). */
  CdS: number
  /** Nominal diameter, m. Enters only through filling distance, eq (9). */
  D0: number
  /** Canopy + lines + bag, kg. The bag rides canopy-side of the harness. */
  m_c: number
  /** Area growth exponent: 2 solid cloth, 1 slotted. */
  j: number
  /** Filling constant, diameters fallen. Swept 6-12; coupled to j. */
  n: number
  /** Opening force coefficient, eq (23). Dominant uncertainty (§15.7). */
  Cx: number
  trigger: Trigger
  /** Charge-to-line-stretch lag, s. +55% on drogue load at 0.5 s (§6.1.3). */
  delay: number
  /** Series harness stiffness, N/m, eq (32). Snatch is skipped if null. */
  k_eff: number | null
  /** Separation velocity at line stretch, m/s. NOT the descent speed. */
  v_rel: number
}

export interface Vehicle {
  m: number
  h_a: number
  d_body: number
  l_body: number
  /* No CdS_body: airframe drag area is DERIVED from d_body and l_body via
   * eqs (14)/(15). It is not an input because §6.4 does not permit collapsing
   * the axial/broadside band to one value -- 36x in the input, 2.1x on the
   * design load -- and because a typed value can silently disagree with the
   * geometry above it. Posting one is a 422. */
  z0: number | null
  /** VERTICAL initial velocity override (early deployment). NOT the lateral one. */
  v0: number | null
  /** Lateral (horizontal) GROUND speed at apogee, m/s (a weathercocked rocket
   *  arriving sideways). Seeds the coupled descent's horizontal state. Null = 0. */
  v_lat: number | null
  /** Compass bearing v_lat points TOWARD, deg CW from north (0=N, 90=E). Null = 0. */
  v_lat_dir: number | null
}

/**
  * Pad conditions. Elevation is deliberately NOT here: the project models one
  * range, so `physics/site.py` owns it as a constant and `extra="forbid"`
  * turns a posted `z_site` into a 422 rather than a silently ignored value.
  */
export interface Site {
  /** Measured pad temperature, K. Worth ~7% in density. */
  T_pad: number | null
  /** Pad station pressure, Pa. Never a raw METAR altimeter setting. */
  p_pad: number | null
  /**
   * Lapse rate over the flight band, K per METRE (not K/km), negative for a
   * cooling column. Null keeps the standard re-fit, which infers the slope
   * from the pad temperature alone; a measured monthly value replaces that
   * inference with an observation.
   */
  lapse: number | null
}


/** One entry of the corner sweep, as schema.py's `SweepParam` wants it.
 *  Note `low`/`high`, not the UI's `min`/`max`: the UI carries presentation
 *  fields (label, unit) the backend forbids, so the two are separate types and
 *  `toWireConfig` is the one place that maps between them. */
export interface WireSweepParam {
  key: string
  enabled: boolean
  low: number
  high: number
}

/** How a study axis enumerates its values. `linear` is start/stop/points with
 *  BOTH ends inclusive; `list` writes them out. */
export type StudyMode = 'linear' | 'list'

/** One catalogue row as a design point. The values travel explicitly rather
 *  than as a SKU the backend looks up, so `physics/` never needs the catalogue
 *  and a saved study cannot change meaning when `parachutes.csv` is rescraped.
 *  `label` is what the chart and table say -- `CdS = 3.889` is not something a
 *  reader can match back to "Iris Ultra 60". */
export interface WireCanopy {
  label: string
  CdS: number
  D0: number
  m_c: number
  j: number
}

/**
 * One resolved pad state as a design point. Mirrors `schema.PadState`.
 *
 * The values travel rather than the recipe, for the same reason `WireCanopy`
 * does: "KNID, March, monthly normal" is a lookup against a climatology bundle
 * the backend does not have and that gets regenerated when the record is
 * re-scraped. Resolving once, when the user picks it, is also what makes a
 * METAR point reproducible -- an observation is only an observation if it is
 * the one that was actually read.
 *
 * All three are nullable and null is meaningful, exactly as on `Site`: no
 * `T_pad` means the standard column at pad elevation rather than a
 * measurement, and no `lapse` means the eq (7) re-fit infers the slope.
 */
export interface WirePad {
  label: string
  T_pad: number | null
  p_pad: number | null
  lapse: number | null
}

/** One variable of a design study. Mirrors `schema.StudyAxis`.
 *
 *  Note this is NOT `WireSweepParam`: that one carries two corners of an
 *  unmeasured parameter applied in common across every device, this one
 *  carries a grid of a chosen parameter applied to one named device. */
export interface WireStudyAxis {
  key: string
  /** Device NAME, required for a per-device key and forbidden for a vehicle or
   *  site one. By name rather than index so removing a device cannot silently
   *  retarget the axis at a different one. */
  device: string | null
  enabled: boolean
  mode: StudyMode
  start: number | null
  stop: number | null
  points: number | null
  values: number[] | null
  canopies: WireCanopy[] | null
  pads: WirePad[] | null
}

export interface Config {
  vehicle: Vehicle
  site: Site
  devices: Device[]
  /** Horizontal wind, promoted onto the config so the whole model is wind-aware
   *  (deployment airspeed -> loads, and the ground track), not just the drift
   *  post-process. Null = still air. Discriminated on `kind`. */
  wind: WindInput | null
  sweep: WireSweepParam[] | null
  /** The design study. Rides on the config for the same reasons `sweep` does:
   *  one body schema across /simulate, /sweep and /study, and Save config
   *  round-trips it. Null and [] mean the same thing -- unlike `sweep`, there
   *  is no canonical default study to fall back to. */
  study: WireStudyAxis[] | null
}

// ============================================================================
// UI STATE -- never serialised as-is
// ============================================================================

/**
 * How the pad state is resolved. PLAN.md §11.3 offers three sources; the wire
 * format carries only the resulting numbers, so this stays UI-side.
 *
 * `metar` and `climatology` are both "from a station" but answer different
 * questions. A METAR is the observation issued in the last hour -- it has no
 * month, and it is the right choice on launch day. `climatology` is the ten
 * year monthly mean for the same station, which is what a design case wants,
 * and it is the only source that shares the month with the temperature
 * profile.
 */
export type PadSource = 'isa' | 'barometer' | 'metar' | 'climatology'

/** Which fields a catalog pick filled in, so the badge can be drawn and a
 *  manual override can show the vendor value it replaced (§11.3). */
export interface CatalogProvenance {
  sku: string
  vendor: string
  /** Vendor's value for each auto-filled field, kept even after an override. */
  values: Partial<Record<'CdS' | 'D0' | 'm_c' | 'j', number>>
  /** Fields the user has since typed over. */
  overridden: string[]
}

export interface UiDevice extends Device {
  /** Stable React key. Not part of the wire format. */
  uid: string
  /**
   * True when Cx and n came from flight data rather than the unmeasured
   * bands (§14 item 4). UI-only: the wire format carries the numbers, not
   * their provenance, so this must be stripped by `toWireDevice`.
   */
  measured: boolean
  catalog: CatalogProvenance | null
  /** Collapsed cards keep the device list readable at 4+ devices. */
  collapsed: boolean
  /**
   * Where this canopy rides on a shared recovery line: distance from the
   * airframe, m. Null = not on a shared line. A fact about the rigging, so it
   * lives on the device and is saved with it; the plain descent calculation
   * does not use it (the wire `Device` has no such field), only the
   * dispersion's wake model does. Optional only so configs saved before it
   * existed still load; read it as `?? null`.
   */
  line_position_m?: number | null
}

/** Where the temperature profile's slope comes from. */
export type TempProfile = 'standard' | 'measured'

export interface UiSite extends Site {
  source: PadSource
  /** Which METAR station to resolve from, when source is 'metar'. */
  station: string
  /** UI-only: which profile the user picked. The wire format carries only the
   *  resulting `lapse` number, not how it was chosen. */
  profile: TempProfile
  /**
   * UI-only: the calendar month, shared by the measured lapse rate and the
   * monthly-normal pad state.
   *
   * One field rather than two on purpose -- a run that took its pressure from
   * January and its lapse rate from July would be an atmosphere that never
   * existed, and nothing downstream could detect it.
   */
  month: number
}

/** Which parameters to corner-sweep, and over what bounds (§11.3). Not in
 *  schema.py yet -- the sweep endpoint is separate from simulate. */
export interface SweepParam {
  key: string
  label: string
  enabled: boolean
  /** SI, like everything else stored. `kind` decides how it is shown. */
  min: number
  max: number
  /** The quantity, for rows that have one. Rows without -- Cx, n, delay --
   *  are dimensionless or in seconds and fall back to `unit`. */
  kind?: Kind
  unit: string
}

/**
 * One design-study axis as the editor holds it.
 *
 * Every numeric field is SI, like everything else stored -- `lib/study.ts`
 * declares the `Kind` and `AxisEditor` converts at the input boundary. The
 * only addition over the wire shape is `uid`, a stable React key: axes have no
 * natural identity (two `CdS` axes on different devices are both "CdS"), and
 * keying by index makes the wrong row lose focus when one above it is deleted.
 */
export interface UiStudyAxis {
  uid: string
  key: string
  device: string | null
  enabled: boolean
  mode: StudyMode
  start: number | null
  stop: number | null
  points: number | null
  values: number[] | null
  canopies: WireCanopy[] | null
  pads: WirePad[] | null
}

/** Whether apogee / descending mass are typed in or pulled from the ascent
 *  design (the CAD assembly + Flight Dynamics run). UI-only: `toWireConfig`
 *  never sends it, and when a source is on, the effective value is written into
 *  `vehicle.h_a` / `vehicle.m` so every panel and the physics see it. */
export interface InputSources {
  apogeeFromDesign: boolean
  massFromDesign: boolean
  /** When on, the lateral velocity magnitude + bearing are pulled from the ascent. */
  lateralFromDesign: boolean
  /** When on, the Ejection & Pins burnout mass and drag follow the ascent. */
  burnoutFromDesign: boolean
}

/** The ascent design's values offered to the recovery inputs. Null when there
 *  is no run / model to read them from. */
export interface DesignSource {
  /** Apogee (m AGL) from the Flight Dynamics ascent run. */
  apogee: number | null
  /** Descending mass (kg): CAD structure + spent-motor casing. */
  massKg: number | null
  /** Horizontal ground speed at apogee (m/s) and the bearing it points toward. */
  lateralVelocity: number | null
  lateralBearing: number | null
  /** Whole vehicle at burnout, kg: the Flight Dynamics run's, else the CAD
   *  structure plus the spent motor (the same thing, without a run). */
  burnoutMass: number | null
  /** Whole-vehicle drag at burnout, N, from the Flight Dynamics run. */
  burnoutDrag: number | null
}

/** Which descent the joint opens for. Only a `main` joint can feel the drogue's
 *  opening load, and only with dual separation. */
export type JointRole = 'drogue' | 'main' | 'other'

/** One separation joint held by shear pins and opened by a charge. SI. */
export interface UiJoint {
  name: string
  role: JointRole
  /** Inner diameter the charge pushes on, m. */
  bay_id: number
  /** Free length the charge pressurises, m. */
  bay_length: number
  /** Everything forward of the joint, kg. */
  m_forward: number
  /** The pin chosen from the joint's options (a `GET /api/ejection/pins` key),
   *  or null while undecided. UI-side: every option is sized regardless. */
  pin: string | null
}

/** The avionics bay's static ports. SI. */
export interface UiVent {
  bay_id: number
  bay_length: number
  n_holes: number
}

/** The Ejection & Pins page. Saved with the design; sent as-is to
 *  POST /api/ejection beside the wire config. */
export interface EjectionInputs {
  /** Whole vehicle at burnout, kg, and its drag there, N: drag separation. */
  m_burnout: number
  D_burnout: number
  /** Pins hold the largest load by this factor, at their weakest. */
  sf_hold: number
  /** The charge shears the pins by this factor, at their strongest. */
  sf_eject: number
  /** A sealed bay keeps pad pressure to apogee. Off = the bay is vented. */
  trapped_pressure: boolean
  /** Drogue and main out of separate joints, so the drogue's opening load
   *  pulls on the main joint. Off = single separation (cable cutter). */
  dual_separation: boolean
  joints: UiJoint[]
  vent: UiVent
}

export interface UiConfig {
  vehicle: Vehicle
  site: UiSite
  devices: UiDevice[]
  sweep: SweepParam[]
  /** Empty by default. Which designs are worth comparing is not something the
   *  tool can guess, so unlike `sweep` there is no canonical starting set. */
  study: UiStudyAxis[]
  /** Apogee / mass / lateral from-design toggles (UI-only, stripped by toWireConfig). */
  sources: InputSources
  /** Horizontal wind (shared across tabs so the loads and the drift use the same
   *  wind). The Drift tab's selection UI resolves into this. Null = still air. */
  wind: WindInput | null
  /** Airframe drag bound during descent: 'axial' (nose-down) vs 'broadside'. It sets
   *  the descent rate, so it moves the drift and the Full Flight ground track. Chosen on
   *  the Drift tab but stored HERE, on the persisted config, so Full Flight sees it from
   *  the save file — never as a side effect of whether the Drift tab was opened. */
  airframeBound: 'axial' | 'broadside'
  /** Shear pins, ejection charges and vent holes (the Ejection & Pins tab). */
  ejection: EjectionInputs
}

// ============================================================================
// RESULT -- PROVISIONAL, see the file header
// ============================================================================

/** PLAN.md §11.5. Computed on every run, never behind a button. */
export type CaseId = 'nominal' | 'simultaneous' | 'no_main' | 'no_drogue'

export const CASE_IDS: CaseId[] = ['nominal', 'simultaneous', 'no_main', 'no_drogue']

/** Each case fails in a *different category*, so no single PASS/FAIL covers
 *  them (§11.5). The summary names the category rather than emitting a bare
 *  verdict. */
export type FailureCategory = 'structure' | 'impact' | 'drift' | 'none'

export const CASE_META: Record<CaseId, {
  label: string
  short: string
  /** What this case is. */
  detail: string
  /** The metric that decides whether this case is acceptable -- §11.5's
   *  second table. Every case reports all four figures; this names the one
   *  that carries the verdict for this case. */
  metric: string
  category: FailureCategory
  colour: string
}> = {
  nominal: {
    label: 'Nominal',
    short: 'NOM',
    detail: 'Drogue at its trigger, main at its altitude.',
    metric: 'all',
    category: 'none',
    colour: 'var(--case-nominal)',
  },
  simultaneous: {
    label: 'Simultaneous',
    short: 'SIM',
    detail: "Main fires at the drogue's trigger time, near apogee.",
    metric: 'descent time and drift',
    category: 'drift',
    colour: 'var(--case-simultaneous)',
  },
  no_main: {
    label: 'Main fails',
    short: 'NO MAIN',
    detail: 'Descends under drogue alone to the ground.',
    metric: 'impact velocity and impact energy (KE_impact)',
    category: 'impact',
    colour: 'var(--case-no-main)',
  },
  no_drogue: {
    label: 'Drogue fails',
    short: 'NO DROGUE',
    detail: 'Main opens out of ballistic free fall.',
    metric: 'max load (F_peak) against the allowable (F_allow)',
    category: 'structure',
    colour: 'var(--case-no-drogue)',
  },
}

/** One row of `trajectory.csv` (§11.4). */
export interface TrajectorySample {
  t: number
  z: number
  v: number
  a: number
  F_T: number
  CdS_tot: number
}

/**
 * What a chart can draw: a `TrajectorySample` whose `a` and `F_T` may be absent.
 *
 * Only the Cross-check tab produces these. OpenRocket computes no opening load
 * anywhere in its codebase and the mastersheet model assumes terminal velocity
 * so has no acceleration -- both are **absences**, and they have to travel as
 * null rather than 0 all the way to the axis, or a line at zero reads as a
 * measured zero.
 *
 * `TrajectorySample[]` is assignable to this, so every existing caller is
 * unaffected.
 */
export interface ChartSample {
  t: number
  z: number
  v: number
  a: number | null
  F_T: number | null
  CdS_tot: number
}

export type EventKind =
  | 'start'
  | 'trigger'
  | 'line_stretch'
  | 'inflation_start'
  | 'inflation_end'
  | 'ground'

export interface FlightEvent {
  t: number
  kind: EventKind
  device: string | null
  z: number
  v: number
  label: string
}

/** Per-device opening loads. eqs (19)-(37). */
export interface DeviceLoads {
  device: string
  /** Snatch velocity, eq: |v| at line stretch. */
  v_s: number
  /** Ballistic parameter A, eq (25). */
  A: number
  /** Opening-load factor X1, eq (29). */
  X1: number
  /** Infinite-mass bound, eq (23). */
  F_inf: number
  /** Finite-mass peak, F_inf * X1. */
  F_peak: number
  /** Numerical integrated peak, eq (21a) -- gravity and airframe drag included.
   *  The physical peak, and the headline load. Null when no trajectory. */
  F_num: number | null
  /** Snatch load, eq (34). Null when k_eff was not supplied. */
  F_snatch: number | null
  /** Inflation duration, eq (10). */
  t_fill: number
  /** True when v_s is below sqrt(g*s_f) and eq (23) is not a bound (§8.2). */
  below_validity_floor: boolean
}

export interface CaseResult {
  case: CaseId
  trajectory: TrajectorySample[]
  events: FlightEvent[]
  device_loads: DeviceLoads[]
  descent_time: number
  impact_velocity: number
  impact_ke: number
  /** Eq (39), the intuitive form: the drop height that matches the impact. */
  h_equiv: number
  /** Max harness tension over the whole descent, N. */
  F_max: number
  /** Eq (36) max over snatch, F_inf and Cx*F_T, BEFORE the safety factor --
   *  the load the hardware actually sees, and what `status` compares against
   *  F_allow. This is the headline figure; F_design is it times a margin. */
  F_peak_max: number
  /** The margin applied to reach F_design. Sent so the GUI can state the
   *  relationship instead of inferring it by division. */
  safety_factor: number
  /** Eq (37) design load, F_peak_max * safety_factor. */
  F_design: number
  /** PASS/FAIL for THIS case's own category. 'na' without hardware (§4.2). */
  status: 'pass' | 'fail' | 'na'
  /** Which link governs, when hardware is declared. */
  governing_link: string | null
}

export interface Result {
  schema_version: string
  /** §11.4: which version of the physics produced this. */
  git_sha: string
  generated: string
  /** Echo of the exact input, so a Result reloads reproducibly. */
  config: Config
  /** §11.7 warnings travel as data -- the run still happens. */
  warnings: string[]
  /** Every case, every run (§11.5). */
  cases: Record<CaseId, CaseResult>
  /** Resolved pad state, so the report can state what atmosphere was used. */
  pad: {
    p_pad: number
    T_pad: number
    rho_pad: number
    source: string
    /** eq (7) re-fit lapse rate, K/m. */
    lapse: number
  }
  /** Non-null only when the §6.4 band was run both ways. */
  body_drag_band: { axial: number; broadside: number } | null
}

// ============================================================================
// DRIFT -- PLAN.md §21
// ============================================================================

/**
 * The wind a drift run is carried by, as `/api/drift` wants it.
 *
 * A discriminated union on `kind`, mirroring the backend's `WindInput`. The
 * frontend resolves a climatology month/percentile to the `profile` arrays
 * before posting -- values travel, not the recipe, the same way a study carries
 * a resolved `PadState` rather than a lookup key.
 */
export type WindInput =
  | { kind: 'constant'; speed: number; direction: number }
  | { kind: 'profile'; heights_msl: number[]; u: number[]; v: number[] }

/** One level of the SELECTED atmosphere profile (from POST /api/atmosphere), i.e. the
 *  T/p/rho the physics actually uses for the chosen pad state — plotted on the Environment
 *  tab so the design's own atmosphere is visible, not just the reference climatology. */
export interface AtmosphereProfilePoint {
  z_agl: number; z_msl: number; T: number; p: number; rho: number; g: number
}

export interface AtmosphereProfile {
  pad: {
    z_site: number; H_pad: number; T_pad: number; p_pad: number; rho_pad: number
    lapse: number; lapse_isa: number; refit: boolean; T_source: string; p_source: string
  }
  profile: AtmosphereProfilePoint[]
  note: string
}

/** One point on the horizontal ground track. East = +x, North = +y, metres. */
export interface DriftTrackSample {
  t: number
  z: number
  x: number
  y: number
  /** Vertical velocity (signed, − descending) and acceleration — the full
   *  descent trajectory, glued onto the ascent by the Full Flight tab. */
  v: number
  a: number
  /** Ambient horizontal wind at this altitude (m/s) — same definition as the
   *  ascent's windSpeed, so the Full Flight plot shows one wind curve end to end. */
  wind: number
}

export interface DriftResult {
  /** Straight-line pad-to-landing distance, m. */
  distance: number
  /** Compass bearing pad -> landing, degrees (0 = north, 90 = east). */
  bearing_deg: number
  descent_time: number
  landing: { x: number; y: number }
  track: DriftTrackSample[]
  /** Descent events (deploy/trigger/inflation/ground), t seconds after apogee.
   *  The Full Flight tab marks drogue/main deployment from the line_stretch ones. */
  events: FlightEvent[]
  /** What the wind actually was at the ground in the run. */
  wind_ground: { speed: number; heading_deg: number }
  airframe_bound: string
}

// ============================================================================
// EJECTION -- POST /api/ejection (backend/recovery/routers/ejection.py)
// ============================================================================

export interface PinSpec {
  key: string
  label: string
  F_min: number
  F_max: number
  source: string
}

export interface JointResult {
  name: string
  role: JointRole
  area: number
  volume: number
  F_drag: number
  F_trapped: number
  F_drogue: number
  F_hold: number
  governing: 'drag' | 'trapped' | 'drogue' | 'none'
  /** One per catalog pin: how many it takes, and the charge that shears them. */
  options: PinOption[]
  warnings: string[]
}

export interface PinOption {
  key: string
  label: string
  n_pins: number
  hold_margin: number | null
  P_eject: number
  F_eject: number
  m_bp: number
  high_pressure: boolean
}

export interface EjectionResult {
  joints: JointResult[]
  vent: { d: number; d_64ths: number; volume: number; n_holes: number } | null
  conditions: {
    h_apogee: number
    p_pad: number
    p_apogee: number
    m_descending: number
    drogue: { F: number; basis: string; device: string; m_descending: number } | null
  }
  sources: { black_powder: string; vent: string }
  warnings: string[]
}
