/**
 * The Dispersion tab's spec builder. The backend refuses a Dist without a
 * source and a spec with unknown keys, so what matters here is that every
 * number leaves with its uncertainty and its source, and that the lost-rocket
 * defaults really are the lost-rocket ones.
 *
 * `spec.fixture.json` is written from this builder and validated against the
 * backend's DispersionSpec by tests/recovery/test_dispersion_api.py, so the two
 * sides cannot drift apart unnoticed.
 */

import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { defaultUiConfig, toStoredConfig, toWireConfig } from './serialise'
import {
  bearingDeg, buildSpec, cellsFor, defaultInputs, lastDoublingChange, problems, sharedWindSource, wakeNote,
} from './dispersion'
import { toIso } from '../components/dispersion/DispersionPanel'
import { niceCeil } from '../components/dispersion/DispersionMap'

type AnyRec = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), '../../../../tests/recovery/fixtures')
const FIXTURE = join(FIXTURES, 'dispersion_spec_from_ui.json')
const FIXTURE_RIGGED = join(FIXTURES, 'dispersion_spec_from_ui_rigged.json')

function writeFixture(path: string, spec: unknown) {
  const text = JSON.stringify(spec, null, 2) + '\n'
  let old = ''
  try { old = readFileSync(path, 'utf8') } catch { /* first run */ }
  if (old !== text) writeFileSync(path, text)
  expect(JSON.parse(readFileSync(path, 'utf8'))).toEqual(spec)
}

const MEMBERS = {
  kind: 'outlook' as const, members: 'sample' as const, tried: ['outlook: test'],
  sources: [1, 2, 3].map((k) => ({ label: `EDW 2020-05-0${k} 18Z`, source: 'test',
                                   heights_msl: [630, 9000], u: [k, k], v: [0, 0], weight: 1 })),
  uncertainty: { mode: 'speed_dir' as const, sigma_speed: 1.5, sigma_dir_deg: 15, corr_length_m: 1500,
                 source: 'test placeholder' },
}

function twoCanopies(lo: number | null = null, hi: number | null = null) {
  const u = ui()
  u.devices = [{ ...u.devices[0], uid: 'lo', name: 'drogue', line_position_m: lo },
               { ...u.devices[0], uid: 'hi', name: 'main', line_position_m: hi }]
  return u
}

function ui() {
  const u = defaultUiConfig()
  return { ...u, wind: { kind: 'constant' as const, speed: 5, direction: 270 } }
}

describe('buildSpec', () => {
  it('sends every uncertain number with a source', () => {
    const spec = buildSpec(ui(), defaultInputs('design')) as AnyRec
    const dists: AnyRec[] = [
      spec.vehicle.mass, spec.rail.inclination, spec.rail.heading, spec.ascent.apogee,
      ...spec.parachutes.map((p: AnyRec) => p.CdS),
    ]
    for (const d of dists) {
      expect(d.source, JSON.stringify(d)).toBeTruthy()
    }
    expect(spec.wind.uncertainty.source).toBeTruthy()
    expect(spec.wind.sources[0].source).toBeTruthy()
  })

  it('carries the Setup tab vehicle, not a copy of the defaults', () => {
    const u = ui()
    u.vehicle = { ...u.vehicle, m: 23.4, h_a: 4321 }
    const spec = buildSpec(u, defaultInputs('design')) as AnyRec
    expect(spec.vehicle.mass.mean).toBe(23.4)
    expect(spec.ascent.apogee.mean).toBe(4321)
    expect(spec.parachutes).toHaveLength(u.devices.length)
    expect(spec.parachutes[0].CdS.low).toBeCloseTo(u.devices[0].CdS * 0.85)
    expect(spec.parachutes[0].CdS.high).toBeCloseTo(u.devices[0].CdS * 1.15)
  })

  it('lost-rocket form: any heading, 15 % apogee, failure scenarios, launch-time spread', () => {
    const inp = { ...defaultInputs('lost'), launchTimeUtc: '2024-03-01T18:30:00.000Z',
                  wind: 'historical' as const,
                  fetched: { kind: 'historical' as const, sources: [{ label: 'HRRR', source: 'test', time_utc: '2024-03-01T18:00:00Z',
                                            heights_msl: [630, 9000], u: [1, 2], v: [0, 0] }],
                                uncertainty: { mode: 'speed_dir' as const, sigma_speed: 3, sigma_dir_deg: 20,
                                               corr_length_m: 1500, source: 'HRRR vs IGRA' },
                                tried: [] } }
    const spec = buildSpec(ui(), inp) as AnyRec
    expect(spec.rail.heading.dist).toBe('circular')
    expect(spec.ascent.apogee.sd_frac).toBeCloseTo(0.15)
    expect(spec.scenarios.map((s: AnyRec) => s.kind)).toEqual(['nominal', 'partial', 'single', 'ballistic'])
    expect(spec.launch_time_offset_min.sd).toBe(15)
    // The fetched error size wins over the panel's placeholder.
    expect(spec.wind.uncertainty.sigma_speed).toBe(3)
    expect(spec.wind.sources[0].label).toBe('HRRR')
  })

  it('drops zero-weight scenarios and gives duplicate canopies distinct names', () => {
    const u = ui()
    u.devices = [u.devices[0], { ...u.devices[0], uid: 'b' }]
    const spec = buildSpec(u, { ...defaultInputs('design'), wPartial: 0 }) as AnyRec
    expect(spec.scenarios).toHaveLength(1)
    const names = spec.parachutes.map((p: AnyRec) => p.name)
    expect(new Set(names).size).toBe(names.length)
  })

  it('a zero spread is sent as fixed, not as a zero-sd normal', () => {
    const spec = buildSpec(ui(), { ...defaultInputs('design'), dragPct: 0, headingSdDeg: 0 }) as AnyRec
    expect(spec.parachutes[0].CdS.dist).toBe('fixed')
    expect(spec.rail.heading.dist).toBe('fixed')
    expect(spec.rail.heading.value).toBe(0)
    expect(spec.parachutes[0].CdS.value).toBeGreaterThan(0)
  })

  it('writes the fixture the backend validates', () => {
    // A zero heading spread exercises the fixed-Dist path the backend reads as `value`.
    const spec = buildSpec(ui(), { ...defaultInputs('design'), n: 50, sensitivity: false, headingSdDeg: 0 })
    writeFixture(FIXTURE, spec)
  })
})

describe('winds ahead, rigging, which canopy survives', () => {
  it('outlook / forecast members go out as sampled, without a launch-time offset', () => {
    const inp = { ...defaultInputs('design'), wind: 'outlook' as const, fetched: MEMBERS,
                  launchTimeUtc: '2026-05-03T19:58:00Z', launchTimeSigmaMin: 10 }
    const spec = buildSpec(ui(), inp) as AnyRec
    expect(spec.wind.members).toBe('sample')
    expect(spec.wind.sources).toHaveLength(3)
    expect(spec.wind.uncertainty.sigma_speed).toBe(1.5)
    expect(spec.launch_time_offset_min).toBeUndefined()
    expect(problems(ui(), inp)).toEqual([])
  })
  it('winds fetched for another choice are not flown', () => {
    const inp = { ...defaultInputs('design'), wind: 'forecast' as const, fetched: MEMBERS }
    expect(problems(ui(), inp).join(' ')).toMatch(/forecast ensemble/)
    expect((buildSpec(ui(), inp) as AnyRec).wind.sources).toEqual([])
  })
  it('shared wind is still one blended source', () => {
    expect((buildSpec(ui(), defaultInputs('design')) as AnyRec).wind.members).toBeUndefined()
  })
  it('line positions come from the parachute cards, only on the canopies that have one', () => {
    const spec = buildSpec(twoCanopies(0, 12.2), defaultInputs('design')) as AnyRec
    expect(spec.parachutes.map((p: AnyRec) => p.line_position_m)).toEqual([0, 12.2])
    const one = buildSpec(twoCanopies(null, 12.2), defaultInputs('design')) as AnyRec
    expect('line_position_m' in one.parachutes[0]).toBe(false)
    expect(problems(twoCanopies(5, 5), defaultInputs('design')).join(' ')).toMatch(/same place/)
    // A config saved before the field existed has no key at all.
    const old = twoCanopies()
    old.devices = old.devices.map(({ line_position_m: _p, ...d }) => d)
    expect(buildSpec(old, defaultInputs('design')).parachutes).toSatisfy(
      (ps: AnyRec[]) => ps.every((p) => !('line_position_m' in p)))
  })
  it('says whether the wake will act', () => {
    expect(wakeNote(twoCanopies(0, 12.2))).toMatch(/: on \(2/)
    expect(wakeNote(twoCanopies(null, 12.2))).toMatch(/only one/)
    expect(wakeNote(twoCanopies())).toMatch(/off/)
  })
  it('the position is not sent to the descent calculation (its Device forbids extras)', () => {
    const wire = toWireConfig(twoCanopies(0, 12.2))
    expect(wire.devices.every((d) => !('line_position_m' in d))).toBe(true)
  })
  it('the position is saved with the design', () => {
    const stored = toStoredConfig(twoCanopies(0, 12.2))
    expect(stored.devices.map((d) => d.line_position_m)).toEqual([0, 12.2])
  })
  it('"one canopy only" can name the survivor', () => {
    const u = twoCanopies()
    const spec = buildSpec(u, { ...defaultInputs('design'), wSingle: 0.1, singleKeepUid: 'hi' }) as AnyRec
    const single = spec.scenarios.find((s: AnyRec) => s.kind === 'single')
    expect(single.keep).toBe('main')
    expect(single.name).toBe('main alone')
    const smallest = buildSpec(u, { ...defaultInputs('design'), wSingle: 0.1 }) as AnyRec
    expect('keep' in smallest.scenarios.find((s: AnyRec) => s.kind === 'single')).toBe(false)
  })
  it('writes the rigged, sampled-wind fixture the backend validates', () => {
    const spec = buildSpec(twoCanopies(0, 12.2), { ...defaultInputs('design'), n: 30, sensitivity: false,
                                            wind: 'outlook', fetched: MEMBERS, wSingle: 0.1,
                                            singleKeepUid: 'hi' })
    writeFixture(FIXTURE_RIGGED, spec)
  })
})

describe('shared wind', () => {
  it('a west wind (from 270) blows toward the east', () => {
    const s = sharedWindSource({ kind: 'constant', speed: 5, direction: 270 })
    expect(s.u[0]).toBeCloseTo(5)
    expect(s.v[0]).toBeCloseTo(0)
  })
  it('still air is zero, and says so', () => {
    const s = sharedWindSource(null)
    expect(s.u.every((x) => x === 0)).toBe(true)
    expect(s.source).toMatch(/no wind/)
  })
})

describe('problems', () => {
  it('historical wind not fetched blocks the run', () => {
    expect(problems(ui(), { ...defaultInputs('design'), wind: 'historical' }).join(' ')).toMatch(/Fetch/)
  })
  it('the design form with defaults is ready', () => {
    expect(problems(ui(), defaultInputs('design'))).toEqual([])
  })
  it('a launch-time spread without a time is refused', () => {
    expect(problems(ui(), { ...defaultInputs('design'), launchTimeSigmaMin: 10 }).length).toBeGreaterThan(0)
  })
})

describe('result helpers', () => {
  const grid = [1, 2, 3, 4].map((rank) => ({ rank, x0: 0, y0: 0, x1: 1, y1: 1, p: 0.25, cum: 0.25 * rank }))
  it('cellsFor counts cells to reach a probability', () => {
    expect(cellsFor(grid, 0.5)).toBe(2)
    expect(cellsFor(grid, 0.95)).toBe(4)
  })
  it('lastDoublingChange compares the last two rows', () => {
    expect(lastDoublingChange([{ n: 1, ellipse_area_m2: 100, hdr_area_m2: 0 },
                               { n: 2, ellipse_area_m2: 110, hdr_area_m2: 0 }])).toBeCloseTo(0.1)
    expect(lastDoublingChange(null)).toBeNull()
  })
  it('bearing is clockwise from north', () => {
    expect(bearingDeg(0, 1)).toBeCloseTo(0)
    expect(bearingDeg(1, 0)).toBeCloseTo(90)
    expect(bearingDeg(-1, 0)).toBeCloseTo(270)
  })
  it('toIso reads a typed UTC time', () => {
    expect(toIso('2024-03-01 18:30')).toBe('2024-03-01T18:30:00.000Z')
    expect(toIso('')).toBeNull()
    expect(toIso('not a time')).toBeNull()
  })
  it('niceCeil rounds to 1-2-5', () => {
    expect(niceCeil(3400)).toBe(5000)
    expect(niceCeil(1000)).toBe(1000)
    expect(niceCeil(101)).toBe(200)
  })
})
