/**
 * The Dispersion tab's inputs, and the one place they become a backend
 * `DispersionSpec` (physics/dispersion/spec.py).
 *
 * Every uncertain number goes out as a `Dist` with a `source`. The backend
 * refuses a Dist without one, and the report prints each source next to its
 * number, so a placeholder can never pass for a measurement. The defaults here
 * that are not measurements say so in their source text.
 *
 * Pure functions only: the panel calls `buildSpec`, the tests call it too.
 */

import type { UiConfig, WindInput } from '../types/schema'

/** physics/site.py FAR_ELEV_M. The site is fixed at FAR backend-side as well. */
export const SITE_ELEV_M = 630

export type DistKind = 'fixed' | 'normal' | 'truncnormal' | 'uniform' | 'circular' | 'discrete'

/** physics/dispersion/dists.py `Dist`, as the wire carries it. */
export interface Dist {
  dist: DistKind
  /** fixed only */
  value?: number
  mean?: number
  sd?: number
  sd_frac?: number
  low?: number
  high?: number
  unit?: string
  source: string
}

export interface WindSource {
  label: string
  source: string
  time_utc?: string | null
  heights_msl: number[]
  u: number[]
  v: number[]
  weight?: number
}

export interface WindUncertainty {
  mode: 'speed_dir' | 'components'
  sigma_speed: number | [number, number][]
  sigma_dir_deg: number | [number, number][]
  corr_length_m: number
  source: string
}

/** Where the wind comes from.
 *  shared     -- the Environment tab's wind, with an error drawn around it
 *  historical -- analyses and soundings for a past launch time (HRRR, ERA5, IGRA)
 *  forecast   -- the GEFS ensemble for a launch within ~16 days: one member per sample
 *  outlook    -- a launch further out: the month's real past days, one per sample */
export type WindChoice = 'shared' | 'historical' | 'forecast' | 'outlook'

/** What a wind fetch returns (/api/winds/historical, /forecast, /outlook). */
export interface FetchedWinds {
  sources: WindSource[]
  uncertainty: WindUncertainty
  tried: string[]
  /** 'sample': each source is one possible atmosphere, flown one per sample. */
  members?: 'blend' | 'sample'
  /** Which choice fetched it, so switching the choice does not fly stale winds. */
  kind?: WindChoice
}

/** The panel's own state. Kept separate from `UiConfig`: a dispersion is a
 *  question asked of the design, not part of it. */
export interface DispersionInputs {
  /** 'design' runs the current design; 'lost' is the find-a-lost-rocket form,
   *  which differs only in its defaults and wording (heading unknown, sim apogee). */
  mode: 'design' | 'lost'
  name: string
  /** ISO 8601 UTC, '' if not set. Needed for historical winds. */
  launchTimeUtc: string
  /** 1 sigma on the launch time, minutes; 0 = known exactly. */
  launchTimeSigmaMin: number
  launchTimeSource: string

  massSdPct: number
  massSource: string

  apogeeSdPct: number
  apogeeSource: string

  inclinationDeg: number
  inclinationSdDeg: number
  inclinationSource: string

  /** null = not recorded: any bearing. */
  headingDeg: number | null
  headingSdDeg: number
  headingSource: string

  /** Each canopy's drag area varies uniformly by +- this fraction. */
  dragPct: number
  dragSource: string

  wind: WindChoice
  /** Filled by a historical, forecast or outlook fetch. */
  fetched: FetchedWinds | null
  /** The outlook's calendar month, 1-12. */
  outlookMonth: number
  windSigmaSpeed: number
  windSigmaDirDeg: number
  windCorrLengthM: number
  windSigmaSource: string

  /** Scenario weights; they need not sum to 1. */
  wNominal: number
  wPartial: number
  wSingle: number
  wBallistic: number
  /** "One canopy only" keeps this canopy (by Setup tab uid); null = the smallest. */
  singleKeepUid: string | null

  /** Rigging: where each canopy rides on the shared line, m from the airframe,
   *  by Setup tab uid. Two or more set turn on the wake between canopies. */

  n: number
  seed: number
  sensitivity: boolean
}

const PLACEHOLDER = 'default placeholder -- '

export function defaultInputs(mode: 'design' | 'lost' = 'design'): DispersionInputs {
  const lost = mode === 'lost'
  return {
    mode,
    name: lost ? 'lost rocket search' : 'dispersion',
    launchTimeUtc: '',
    launchTimeSigmaMin: lost ? 15 : 0,
    launchTimeSource: lost ? 'launch log / memory' : 'planned launch time',
    massSdPct: 3,
    massSource: 'recorded mass; 3 % weighing tolerance',
    apogeeSdPct: lost ? 15 : 10,
    apogeeSource: lost
      ? 'pre-flight simulation (not measured); 15 % rule of thumb'
      : 'design simulation; 10 % rule of thumb',
    inclinationDeg: 85,
    inclinationSdDeg: 1,
    inclinationSource: 'rail angle read off the launcher',
    headingDeg: lost ? null : 0,
    headingSdDeg: 10,
    headingSource: lost ? 'not recorded: any bearing' : 'planned rail heading',
    dragPct: 15,
    dragSource: PLACEHOLDER + 'Cd spread for an unspecified canopy; use the maker\'s Cd +-5 % if known',
    wind: lost ? 'historical' : 'shared',
    fetched: null,
    outlookMonth: new Date().getUTCMonth() + 1,
    windSigmaSpeed: 2,
    windSigmaDirDeg: 15,
    windCorrLengthM: 1500,
    windSigmaSource: PLACEHOLDER + '2 m/s, 15 deg: not measured for this site',
    wNominal: lost ? 0.75 : 1,
    wPartial: lost ? 0.1 : 0,
    wSingle: lost ? 0.1 : 0,
    wBallistic: lost ? 0.05 : 0,
    singleKeepUid: null,
    n: lost ? 2000 : 1000,
    seed: 0,
    sensitivity: true,
  }
}

/** The shared launch wind as a dispersion wind source. A constant wind is a
 *  profile that does not change with height, over every height a flight reaches. */
export function sharedWindSource(w: WindInput | null): WindSource {
  if (w == null) {
    return { label: 'still air', source: 'no wind set on the Environment tab',
             heights_msl: [0, 30000], u: [0, 0], v: [0, 0] }
  }
  if (w.kind === 'constant') {
    // Meteorological convention (wind FROM `direction`), as physics/wind.py.
    const r = (w.direction * Math.PI) / 180
    const u = -w.speed * Math.sin(r)
    const v = -w.speed * Math.cos(r)
    return { label: 'shared wind', source: `Environment tab: constant ${w.speed} m/s from ${w.direction} deg`,
             heights_msl: [0, 30000], u: [u, u], v: [v, v] }
  }
  return { label: 'shared wind', source: 'Environment tab: wind profile',
           heights_msl: w.heights_msl, u: w.u, v: w.v }
}

const pctOf = (x: number) => x / 100

/** What is missing before a run can start, in words. Empty = ready. */
export function problems(ui: UiConfig, inp: DispersionInputs): string[] {
  const out: string[] = []
  if (ui.devices.length === 0) out.push('Add a parachute on the Setup tab.')
  if (!(ui.vehicle.h_a > 0)) out.push('Set an apogee on the Setup tab.')
  if (!(ui.vehicle.m > 0)) out.push('Set a mass on the Setup tab.')
  const fetched = fetchedFor(inp)
  if (inp.wind !== 'shared' && !fetched?.sources.length) {
    out.push(inp.wind === 'historical' ? 'Fetch the historical winds first (or use the shared wind).'
      : inp.wind === 'forecast' ? 'Fetch the forecast ensemble first.'
        : "Load the month's past days first.")
  }
  if (inp.launchTimeSigmaMin > 0 && !inp.launchTimeUtc) {
    out.push('A launch-time uncertainty needs a launch time.')
  }
  if (inp.launchTimeSigmaMin > 0 && inp.wind === 'historical'
      && !fetched?.sources.some((s) => s.time_utc)) {
    out.push('A launch-time uncertainty needs timed wind sources.')
  }
  const pos = ui.devices.map((d) => d.line_position_m ?? null).filter((x): x is number => x != null)
  if (new Set(pos).size !== pos.length) out.push('Two canopies are at the same place on the line.')
  if (inp.wNominal + inp.wPartial + inp.wSingle + inp.wBallistic <= 0) {
    out.push('At least one scenario needs a weight.')
  }
  if (inp.wSingle > 0 && ui.devices.length < 2) {
    out.push('"One canopy only" needs two canopies; set its weight to 0.')
  }
  if (inp.mode === 'design' && inp.headingDeg == null) {
    out.push('Set a rail heading, or switch to the lost-rocket form.')
  }
  return out
}

/** One line on whether the wake model will act, from the devices' line positions. */
export function wakeNote(ui: UiConfig): string {
  const n = ui.devices.filter((d) => d.line_position_m != null).length
  if (n >= 2) return `Wake between canopies: on (${n} canopies placed on the line).`
  if (n === 1) {
    return 'Wake between canopies: off -- only one canopy has a line position. Set the other on its parachute card.'
  }
  return 'Wake between canopies: off -- set a line position on two or more parachute cards to model it.'
}

/** The fetched winds, if they belong to the current wind choice. */
export function fetchedFor(inp: DispersionInputs): FetchedWinds | null {
  if (inp.wind === 'shared' || !inp.fetched) return null
  return (inp.fetched.kind ?? 'historical') === inp.wind ? inp.fetched : null
}

/** The backend DispersionSpec for this design and these inputs. */
export function buildSpec(ui: UiConfig, inp: DispersionInputs): Record<string, unknown> {
  const v = ui.vehicle
  const parachutes = ui.devices.map((d, i) => ({
    name: d.name?.trim() || `device ${i + 1}`,
    CdS: inp.dragPct > 0
      ? { dist: 'uniform', low: d.CdS * (1 - pctOf(inp.dragPct)),
          high: d.CdS * (1 + pctOf(inp.dragPct)), unit: 'm^2', source: inp.dragSource }
      : { dist: 'fixed', value: d.CdS, unit: 'm^2', source: 'Setup tab drag area' },
    D0: d.D0,
    m_c: d.m_c,
    trigger: d.trigger,
    delay: d.delay,
    ...(d.line_position_m != null ? { line_position_m: d.line_position_m } : {}),
  }))
  const keepIdx = inp.singleKeepUid == null ? -1 : ui.devices.findIndex((d) => d.uid === inp.singleKeepUid)
  // Unique names: the backend refuses duplicates, and two "main"s happen.
  const seen = new Map<string, number>()
  for (const p of parachutes) {
    const k = seen.get(p.name) ?? 0
    seen.set(p.name, k + 1)
    if (k > 0) p.name = `${p.name} (${k + 1})`
  }

  const normalOrFixed = (mean: number, sd: number, unit: string, source: string): Dist =>
    sd > 0 ? { dist: 'normal', mean, sd, unit, source } : { dist: 'fixed', value: mean, unit, source }

  const got = fetchedFor(inp)
  const sources: WindSource[] = inp.wind === 'shared' ? [sharedWindSource(ui.wind)] : (got?.sources ?? [])
  const members = got?.members ?? 'blend'

  const uncertainty: WindUncertainty = got?.uncertainty ?? {
    mode: 'speed_dir',
    sigma_speed: inp.windSigmaSpeed,
    sigma_dir_deg: inp.windSigmaDirDeg,
    corr_length_m: inp.windCorrLengthM,
    source: inp.windSigmaSource,
  }

  const scenarios: Record<string, unknown>[] = []
  if (inp.wNominal > 0) scenarios.push({ name: 'deployed as designed', kind: 'nominal', weight: inp.wNominal,
                                         source: 'team judgement' })
  if (inp.wPartial > 0) scenarios.push({ name: 'partial opening or tangle', kind: 'partial', weight: inp.wPartial,
                                         factor: { dist: 'uniform', low: 0.2, high: 0.6,
                                                   source: PLACEHOLDER + 'a tangled canopy keeps 20-60 % of its drag' },
                                         source: 'team judgement' })
  if (inp.wSingle > 0) scenarios.push({ name: keepIdx >= 0 ? `${parachutes[keepIdx].name} alone` : 'one canopy only',
                                        kind: 'single', weight: inp.wSingle, source: 'team judgement',
                                        ...(keepIdx >= 0 ? { keep: parachutes[keepIdx].name } : {}) })
  if (inp.wBallistic > 0) scenarios.push({ name: 'ballistic', kind: 'ballistic', weight: inp.wBallistic,
                                           source: 'team judgement' })

  const spec: Record<string, unknown> = {
    name: inp.name || 'dispersion',
    vehicle: {
      mass: { dist: 'normal', mean: v.m, sd_frac: pctOf(inp.massSdPct), unit: 'kg', source: inp.massSource },
      d_body: v.d_body,
      l_body: v.l_body,
    },
    parachutes,
    rail: {
      inclination: { dist: 'truncnormal', mean: inp.inclinationDeg, sd: Math.max(inp.inclinationSdDeg, 1e-6),
                     low: 0, high: 90, unit: 'deg', source: inp.inclinationSource },
      heading: inp.headingDeg == null
        ? { dist: 'circular', unit: 'deg', source: inp.headingSource }
        : normalOrFixed(inp.headingDeg, inp.headingSdDeg, 'deg', inp.headingSource),
    },
    ascent: {
      model: 'arc',
      apogee: { dist: 'truncnormal', mean: v.h_a, sd_frac: pctOf(inp.apogeeSdPct),
                low: 1, high: v.h_a * 3, unit: 'm', source: inp.apogeeSource },
    },
    wind: { sources, uncertainty, ...(members === 'sample' ? { members } : {}) },
    scenarios,
    airframe: ui.airframeBound,
    n: inp.n,
    seed: inp.seed,
    sensitivity: inp.sensitivity,
  }
  if (inp.launchTimeUtc) spec.launch_time_utc = inp.launchTimeUtc
  // Sampled members are whole atmospheres; the backend refuses a time offset on them.
  if (inp.launchTimeSigmaMin > 0 && members !== 'sample') {
    spec.launch_time_offset_min = { dist: 'normal', mean: 0, sd: inp.launchTimeSigmaMin,
                                    unit: 'min', source: inp.launchTimeSource }
  }
  return spec
}

// --- results -----------------------------------------------------------------

export interface Ellipse {
  p: number
  center: [number, number]
  semi_major: number
  semi_minor: number
  bearing_major_deg: number
  area_m2: number
  polygon: [number, number][]
}

export interface GridCell {
  rank: number; x0: number; y0: number; x1: number; y1: number; p: number; cum: number
}

export interface SensitivityRow {
  group: string
  inputs: string[]
  n: number
  failed: number
  sigma_major: number
  sigma_minor: number
  sigma_radial: number
  spearman_major_axis: number | null
  variance_share: number
}

export interface DispersionResult {
  version: number
  name: string
  site: { name: string; lat: number; lon: number; elev_m?: number }
  n: number
  n_ok: number
  n_failed: number
  failures: string[]
  warnings: string[]
  seed: number
  elapsed_s: number
  samples: { x: number[]; y: number[]; lat: number[]; lon: number[]; scenario: number[]
             apogee_x: number[]; apogee_y: number[]; apogee_h: number[]; t_descent: number[] }
  stats: {
    n: number
    mean: [number, number]
    median: [number, number]
    median_latlon: [number, number]
    distance_from_pad: { median: number; p95: number; max: number }
    sigma_major: number; sigma_minor: number; sigma_radial: number
    ellipses: Ellipse[]
    hdr: { levels: { p: number; threshold: number; area_m2: number; contours: [number, number][][] }[]
           note: string; bandwidth_m: number }
    grid: GridCell[]
    grid_cell_m: number
    scenarios: { name: string; kind: string; weight: number; n: number; mean: [number, number] | null
                 sigma_radial: number | null }[]
  }
  sensitivity: SensitivityRow[] | null
  convergence: { n: number; ellipse_area_m2: number; hdr_area_m2: number }[] | null
  wind: { z_agl: number[]; u: number[]; v: number[]; sigma_speed?: number[]; sigma_dir_deg?: number[]
          mode: string; corr_length_m: number; sources: { label: string; source: string; time_utc?: string | null }[] }
  inputs: { key: string; describe: string; source: string }[]
}

/** How many of the ranked grid cells hold probability `p`. */
export function cellsFor(grid: GridCell[], p: number): number {
  for (const c of grid) if (c.cum >= p - 1e-9) return c.rank
  return grid.length
}

/** Last doubling's change in the 95 % ellipse area, as a fraction. Null when
 *  there is nothing to compare. */
export function lastDoublingChange(conv: DispersionResult['convergence']): number | null {
  if (!conv || conv.length < 2) return null
  const a = conv[conv.length - 2].ellipse_area_m2
  const b = conv[conv.length - 1].ellipse_area_m2
  return a > 0 ? Math.abs(b - a) / a : null
}

/** Compass bearing pad -> point, deg CW from north. */
export function bearingDeg(x: number, y: number): number {
  return ((Math.atan2(x, y) * 180) / Math.PI + 360) % 360
}
