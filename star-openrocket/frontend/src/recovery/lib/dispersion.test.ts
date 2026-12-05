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

import { defaultUiConfig } from './serialise'
import {
  bearingDeg, buildSpec, cellsFor, defaultInputs, lastDoublingChange, problems, sharedWindSource,
} from './dispersion'
import { toIso } from '../components/dispersion/DispersionPanel'
import { niceCeil } from '../components/dispersion/DispersionMap'

type AnyRec = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any

const FIXTURE = join(dirname(fileURLToPath(import.meta.url)), '../../../../tests/recovery/fixtures/dispersion_spec_from_ui.json')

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
                  historical: { sources: [{ label: 'HRRR', source: 'test', time_utc: '2024-03-01T18:00:00Z',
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
    const text = JSON.stringify(spec, null, 2) + '\n'
    let old = ''
    try { old = readFileSync(FIXTURE, 'utf8') } catch { /* first run */ }
    if (old !== text) writeFileSync(FIXTURE, text)
    expect(JSON.parse(readFileSync(FIXTURE, 'utf8'))).toEqual(spec)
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
