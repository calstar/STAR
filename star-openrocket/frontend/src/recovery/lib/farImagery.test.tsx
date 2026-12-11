/**
 * The satellite underlay of the dispersion map: the bundled layers are centred on
 * the pad, the map picks the finest one that covers its view, and it places the
 * image by its metre bounds through the same scale as the landings -- so a
 * landing 1 km east sits over the ground 1 km east.
 */

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { DispersionMap } from '../components/dispersion/DispersionMap'
import { UnitsProvider } from '../../lib/units/unitsContext'
import type { DispersionResult } from './dispersion'
import { IMAGERY_ATTRIBUTION, IMAGERY_LAYERS, imageryFor } from './farImagery'

describe('FAR imagery layers', () => {
  it('ships an inner and an outer layer, each centred on the pad', () => {
    expect(IMAGERY_LAYERS.map((l) => l.name)).toEqual(['inner', 'outer'])
    for (const l of IMAGERY_LAYERS) {
      expect(l.url).toBeTruthy()
      expect(l.x0 + l.x1).toBeCloseTo(0, 6)
      expect(l.y0 + l.y1).toBeCloseTo(0, 6)
    }
    expect(IMAGERY_ATTRIBUTION).toBe('Imagery: USGS The National Map')
  })

  it('picks the finest layer that covers the view, else the widest', () => {
    const [inner, outer] = IMAGERY_LAYERS
    expect(imageryFor(-5000, 5000, -5000, 5000)).toBe(inner)
    expect(imageryFor(-5000, 9000, -5000, 5000)).toBe(outer)
    expect(imageryFor(-100000, 100000, -100000, 100000)).toBe(outer)
  })
})

function result(R: number): DispersionResult {
  // Two samples set the view half-extent (niceCeil of 1.1 x reach).
  return {
    version: 1, name: 't', site: { name: 'FAR', lat: 35.35, lon: -117.8 }, n: 2, n_ok: 2, n_failed: 0,
    failures: [], warnings: [], seed: 1, elapsed_s: 0,
    samples: { x: [R / 1.1, -R / 1.1], y: [0, 0], lat: [0, 0], lon: [0, 0], scenario: [0, 0],
               apogee_x: [0, 0], apogee_y: [0, 0], apogee_h: [0, 0], t_descent: [0, 0] },
    stats: { n: 2, mean: [0, 0], median: [0, 0], median_latlon: [0, 0],
             distance_from_pad: { median: 0, p95: 0, max: 0 }, sigma_major: 0, sigma_minor: 0,
             sigma_radial: 0, ellipses: [], hdr: { levels: [], note: '', bandwidth_m: 0 }, grid: [],
             grid_cell_m: 100,
             scenarios: [{ name: 'nominal', kind: 'nominal', weight: 1, n: 2, mean: [0, 0], sigma_radial: 0 }] },
    sensitivity: null, convergence: null,
    wind: { z_agl: [], u: [], v: [], mode: 'none', corr_length_m: 0, sources: [] }, inputs: [],
  } as unknown as DispersionResult
}

function imageAttrs(html: string) {
  const m = html.match(/<image[^>]*>/)
  if (!m) return null
  const num = (k: string) => Number(m[0].match(new RegExp(` ${k}="([-\\d.e]+)"`))![1])
  return { tag: m[0], x: num('x'), y: num('y'), width: num('width'), height: num('height') }
}

describe('DispersionMap imagery underlay', () => {
  // SIZE 560, PAD 44: the plot square is 472 px for 2R metres.
  const SIZE = 560, PAD = 44, INNER = SIZE - 2 * PAD

  it('places the inner layer by its metre bounds when the view fits in it', () => {
    const R = 5000
    const html = renderToStaticMarkup(<UnitsProvider><DispersionMap r={result(R)} /></UnitsProvider>)
    const a = imageAttrs(html)!
    expect(a).not.toBeNull()
    const inner = IMAGERY_LAYERS[0]
    expect(a.tag).toContain(inner.url)
    const px = INNER / (2 * R)                  // svg px per metre
    expect(a.x).toBeCloseTo(PAD + (inner.x0 + R) * px, 3)
    expect(a.y).toBeCloseTo(PAD + (R - inner.y1) * px, 3)
    expect(a.width).toBeCloseTo((inner.x1 - inner.x0) * px, 3)
    expect(a.height).toBeCloseTo((inner.y1 - inner.y0) * px, 3)
    // The pad (image centre) lands on the map's pad.
    expect(a.x + a.width / 2).toBeCloseTo(SIZE / 2, 3)
    expect(a.y + a.height / 2).toBeCloseTo(SIZE / 2, 3)
    expect(html).toContain(IMAGERY_ATTRIBUTION)
  })

  it('switches to the outer layer for a wide view', () => {
    const html = renderToStaticMarkup(<UnitsProvider><DispersionMap r={result(20000)} /></UnitsProvider>)
    expect(imageAttrs(html)!.tag).toContain(IMAGERY_LAYERS[1].url)
  })
})
