/**
 * Plan view of a dispersion: every landing sample, the highest-density contours
 * and the ranked search cells. East right, North up, the pad at the origin.
 *
 * Hand-drawn SVG rather than Recharts: this is a map, so the aspect ratio must
 * be exactly 1 (a stretched axis lies about the bearing and the area), and it
 * carries several hundred grid rectangles and closed contours, which a chart
 * library draws badly. Same convention as GroundTrack.
 */

import { useId, useMemo, useState } from 'react'
import type { DispersionResult } from '../../lib/dispersion'
import { IMAGERY_ATTRIBUTION, imageryFor } from '../../lib/farImagery'
import { useUnits } from '../../../lib/units/unitsContext'
import { Toggle } from '../ui'

export const SCENARIO_COLOURS = ['#38bdf8', '#f59e0b', '#a78bfa', '#ef4444', '#34d399', '#f472b6']
const CONTOUR_COLOURS: Record<string, string> = { '0.5': '#f8fafc', '0.8': '#facc15', '0.95': '#fb923c' }

const SIZE = 560
const PAD = 44
/** Dark outline under every mark, so the light contours and the points still read
 *  over pale desert imagery. */
const HALO = '#0b1220'
/** SVG text with a dark outline painted under its fill. */
const haloText = { stroke: HALO, strokeWidth: 3, strokeOpacity: 0.75, paintOrder: 'stroke' } as const

export function DispersionMap({ r }: { r: DispersionResult }) {
  const { val, lab, dec } = useUnits()
  const [showPoints, setShowPoints] = useState(true)
  const [showGrid, setShowGrid] = useState(true)
  const [showContours, setShowContours] = useState(true)
  const [showEllipses, setShowEllipses] = useState(false)
  const [showImagery, setShowImagery] = useState(true)
  const clipId = useId()

  const s = r.samples
  // Half-extent: the 99th-percentile reach, so one wild ballistic sample does
  // not shrink the whole cloud into a corner. Floored at 100 m.
  const R = useMemo(() => {
    const reach = s.x.map((x, i) => Math.max(Math.abs(x), Math.abs(s.y[i]))).sort((a, b) => a - b)
    const p99 = reach.length ? reach[Math.min(reach.length - 1, Math.floor(0.99 * reach.length))] : 0
    return niceCeil(Math.max(p99 * 1.1, 100))
  }, [s.x, s.y])

  const inner = SIZE - 2 * PAD
  const sx = (x: number) => PAD + ((x + R) / (2 * R)) * inner
  const sy = (y: number) => PAD + ((R - y) / (2 * R)) * inner
  const path = (pts: [number, number][]) =>
    pts.length ? 'M' + pts.map(([x, y]) => `${sx(x).toFixed(1)},${sy(y).toFixed(1)}`).join('L') + 'Z' : ''

  // Satellite imagery (USGS, bundled): the 10 m layer when the view fits in it,
  // else the 40 m one. Placed by its metre bounds through sx/sy, like the points.
  const layer = showImagery ? imageryFor(-R, R, -R, R) : null

  const grid = r.stats.grid.filter((c) => c.cum <= 0.9 + 1e-9)
  const pMax = grid.length ? Math.max(...grid.map((c) => c.p)) : 1
  const ticks = [-R, -R / 2, 0, R / 2, R]
  const km = val(R, 'distance') >= 2
  const fmt = (m: number) => dec(val(m, 'distance'), km ? 1 : 2)

  return (
    <div>
      <div className="mb-2 flex flex-wrap gap-4">
        <Toggle checked={showPoints} onChange={setShowPoints} label="Landing samples" />
        <Toggle checked={showContours} onChange={setShowContours} label="Highest-density contours" />
        <Toggle checked={showGrid} onChange={setShowGrid} label="Search cells (best 90 %)" />
        <Toggle checked={showEllipses} onChange={setShowEllipses} label="Containment ellipses" />
        <Toggle checked={showImagery} onChange={setShowImagery} label="Satellite imagery" />
      </div>
      <svg viewBox={`0 0 ${SIZE} ${SIZE}`} className="mx-auto w-full max-w-[40rem]" role="img"
           aria-label="Landing dispersion map">
        <defs>
          <clipPath id={clipId}>
            <rect x={PAD} y={PAD} width={inner} height={inner} />
          </clipPath>
        </defs>
        {layer && (
          <image href={layer.url} x={sx(layer.x0)} y={sy(layer.y1)} width={sx(layer.x1) - sx(layer.x0)}
                 height={sy(layer.y0) - sy(layer.y1)} preserveAspectRatio="none" clipPath={`url(#${clipId})`}
                 opacity={0.85} data-testid="dispersion-imagery">
            <title>{`${IMAGERY_ATTRIBUTION} (${layer.px_m} m per pixel)`}</title>
          </image>
        )}
        <rect x={PAD} y={PAD} width={inner} height={inner} fill="none" stroke="var(--color-border)" />
        {ticks.map((t) => (
          <g key={t}>
            <line x1={sx(t)} x2={sx(t)} y1={PAD} y2={SIZE - PAD} stroke="var(--color-border)" strokeDasharray="2 4" />
            <line y1={sy(t)} y2={sy(t)} x1={PAD} x2={SIZE - PAD} stroke="var(--color-border)" strokeDasharray="2 4" />
            <text x={sx(t)} y={SIZE - PAD + 16} textAnchor="middle" fontSize={11} fill="var(--color-text-secondary)">{fmt(t)}</text>
            <text x={PAD - 6} y={sy(t) + 4} textAnchor="end" fontSize={11} fill="var(--color-text-secondary)">{fmt(t)}</text>
          </g>
        ))}
        <text x={SIZE / 2} y={SIZE - 6} textAnchor="middle" fontSize={12} fill="var(--color-text-secondary)">
          East ({lab('distance')})
        </text>
        <text x={12} y={SIZE / 2} textAnchor="middle" fontSize={12} fill="var(--color-text-secondary)"
              transform={`rotate(-90 12 ${SIZE / 2})`}>North ({lab('distance')})</text>

        {showGrid && grid.map((c) => (
          <rect key={c.rank} x={sx(c.x0)} y={sy(c.y1)} width={Math.max(sx(c.x1) - sx(c.x0), 0.5)}
                height={Math.max(sy(c.y0) - sy(c.y1), 0.5)}
                fill="#22c55e" fillOpacity={0.12 + 0.6 * (c.p / pMax)}>
            <title>{`cell #${c.rank}: ${(100 * c.p).toFixed(2)} % (cumulative ${(100 * c.cum).toFixed(1)} %)`}</title>
          </rect>
        ))}

        {showPoints && s.x.map((x, i) => (
          <circle key={i} cx={sx(x)} cy={sy(s.y[i])} r={1.8}
                  fill={SCENARIO_COLOURS[s.scenario[i] % SCENARIO_COLOURS.length]}
                  fillOpacity={layer ? 0.85 : 0.55} stroke={layer ? HALO : 'none'} strokeWidth={0.4} />
        ))}

        {showEllipses && r.stats.ellipses.map((e) => (
          <path key={e.p} d={path(e.polygon)} fill="none" stroke={CONTOUR_COLOURS[String(e.p)] ?? '#e5e7eb'}
                strokeWidth={1.2} strokeDasharray="6 4" />
        ))}

        {showContours && r.stats.hdr.levels.map((lv) => lv.contours.map((c, k) => (
          <g key={`${lv.p}-${k}`}>
            <path d={path(c)} fill="none" stroke={HALO} strokeOpacity={0.7} strokeWidth={4} />
            <path d={path(c)} fill="none" stroke={CONTOUR_COLOURS[String(lv.p)] ?? '#e5e7eb'} strokeWidth={1.8}>
              <title>{`${Math.round(lv.p * 100)} % highest-density region`}</title>
            </path>
          </g>
        )))}

        {/* Pad */}
        <path d={`M${sx(0) - 7},${sy(0)}H${sx(0) + 7}M${sx(0)},${sy(0) - 7}V${sy(0) + 7}`}
              stroke={HALO} strokeOpacity={0.75} strokeWidth={4} />
        <line x1={sx(0) - 7} x2={sx(0) + 7} y1={sy(0)} y2={sy(0)} stroke="#f8fafc" strokeWidth={2} />
        <line y1={sy(0) - 7} y2={sy(0) + 7} x1={sx(0)} x2={sx(0)} stroke="#f8fafc" strokeWidth={2} />
        <text x={sx(0) + 8} y={sy(0) - 8} fontSize={11} fill="#f8fafc" {...haloText}>pad</text>
        {/* Median landing */}
        <circle cx={sx(r.stats.median[0])} cy={sy(r.stats.median[1])} r={5} fill="none" stroke={HALO}
                strokeOpacity={0.75} strokeWidth={4} />
        <circle cx={sx(r.stats.median[0])} cy={sy(r.stats.median[1])} r={5} fill="none" stroke="#ef4444" strokeWidth={2} />
        <text x={sx(r.stats.median[0]) + 8} y={sy(r.stats.median[1]) + 4} fontSize={11} fill="#ef4444"
              {...haloText}>median</text>
        {layer && (
          <text x={SIZE - PAD - 4} y={SIZE - PAD - 5} textAnchor="end" fontSize={9} fill="#f8fafc" {...haloText}
                strokeWidth={2.5}>{IMAGERY_ATTRIBUTION}</text>
        )}
      </svg>

      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--color-text-secondary)]">
        {r.stats.scenarios.map((sc, i) => (
          <span key={sc.name} className="flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full" style={{ background: SCENARIO_COLOURS[i % SCENARIO_COLOURS.length] }} />
            {sc.name} ({sc.n})
          </span>
        ))}
        {r.stats.hdr.levels.map((lv) => (
          <span key={lv.p} className="flex items-center gap-1.5">
            <span className="h-0.5 w-4" style={{ background: CONTOUR_COLOURS[String(lv.p)] ?? '#e5e7eb' }} />
            {Math.round(lv.p * 100)} % region
          </span>
        ))}
      </div>
    </div>
  )
}

/** Round up to 1, 2 or 5 x a power of ten, so the ticks are readable numbers. */
export function niceCeil(x: number): number {
  const e = Math.pow(10, Math.floor(Math.log10(x)))
  for (const m of [1, 2, 5, 10]) if (m * e >= x) return m * e
  return 10 * e
}
