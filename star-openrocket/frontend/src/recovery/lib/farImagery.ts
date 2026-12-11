/**
 * Satellite imagery of the ground around the FAR pad, for the dispersion map.
 *
 * The images are already on the dispersion's own grid -- north up, metres east
 * and north of the pad -- so the map places one by its metre bounds through the
 * same scale it draws the landings with; no projection here. Built by
 * tools/far-imagery/build.py; one copy, in the backend's physics/data/far_imagery
 * (read its README), reached through the `@far-imagery` alias in vite.config.ts.
 *
 * USGS The National Map orthoimagery (USDA NAIP), public domain. Show
 * `IMAGERY_ATTRIBUTION` wherever it is drawn.
 */

import manifest from '@far-imagery/manifest.json'
import innerUrl from '@far-imagery/inner.jpg'
import outerUrl from '@far-imagery/outer.jpg'

export interface ImageryLayer {
  name: string
  url: string
  /** Pixel edges, metres east (x) / north (y) of the pad. */
  x0: number
  x1: number
  y0: number
  y1: number
  px_m: number
}

const URLS: Record<string, string> = { 'inner.jpg': innerUrl, 'outer.jpg': outerUrl }

export const IMAGERY_ATTRIBUTION: string = manifest.attribution

/** Finest first. */
export const IMAGERY_LAYERS: ImageryLayer[] = manifest.layers
  .map((l) => ({ name: l.name, url: URLS[l.file], x0: l.x0, x1: l.x1, y0: l.y0, y1: l.y1, px_m: l.px_m }))
  .filter((l) => l.url)
  .sort((a, b) => a.px_m - b.px_m)

/** The finest layer covering the whole view [xmin, xmax] x [ymin, ymax] (m),
 *  else the widest one -- which then covers the middle of the view only. */
export function imageryFor(
  xmin: number, xmax: number, ymin: number, ymax: number, layers: ImageryLayer[] = IMAGERY_LAYERS,
): ImageryLayer | null {
  for (const l of layers) {
    if (l.x0 <= xmin && xmax <= l.x1 && l.y0 <= ymin && ymax <= l.y1) return l
  }
  return layers.length ? layers[layers.length - 1] : null
}
