/**
 * The Dispersion tab: Monte Carlo landing dispersion.
 *
 * Draws every uncertain input from its distribution, flies each sample (an arc
 * ascent to the sampled apogee, then the same coupled descent the Drift tab
 * runs), and shows where they land: the highest-density areas, a ranked search
 * grid and which input drives the spread. The run is a backend job
 * (POST /api/dispersion); this panel polls it.
 *
 * The vehicle (mass, apogee, body, canopies) is the Setup tab's. What this tab
 * adds is how uncertain each of those is, and where each uncertainty comes from:
 * every number goes out with a source, and the report prints it.
 *
 * The lost-rocket form is the same run with the defaults for an old flight:
 * the rail heading was not recorded, apogee came from a simulation, the winds
 * are fetched for the launch time, and the recovery may have gone wrong.
 */

import { useRef, useState } from 'react'
import type { UiConfig } from '../../types/schema'
import {
  dispersionFileUrl, getOutlookWinds, pollJob, startDispersion, startForecastWinds,
  startHistoricalWinds, type Job,
} from '../../api/client'
import {
  bearingDeg, buildSpec, cellsFor, defaultInputs, fetchedFor, lastDoublingChange, problems, SITE_ELEV_M, wakeNote,
  type DispersionInputs, type DispersionResult, type FetchedWinds, type WindChoice, type WindUncertainty,
} from '../../lib/dispersion'
import { useUnits } from '../../../lib/units/unitsContext'
import {
  Button, Card, Empty, Field, NumberInput, PageHeader, Select, Stat, TextInput, Toggle, WarningsCard,
} from '../ui'
import { DispersionMap } from './DispersionMap'

const POINTS = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
                'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW']
const compass = (deg: number) => POINTS[Math.round(deg / 22.5) % 16]
const km2 = (m2: number) => (m2 / 1e6).toFixed(2)

type Winds = FetchedWinds
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
                'September', 'October', 'November', 'December']

export function DispersionPanel({ ui }: { ui: UiConfig }) {
  const [inp, setInp] = useState<DispersionInputs>(() => defaultInputs('design'))
  const set = <K extends keyof DispersionInputs>(k: K, v: DispersionInputs[K]) =>
    setInp((p) => ({ ...p, [k]: v }))

  const [job, setJob] = useState<Job<DispersionResult> | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [result, setResult] = useState<DispersionResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [windJob, setWindJob] = useState<Job<Winds> | null>(null)
  const [windError, setWindError] = useState<string | null>(null)
  const run = useRef(0)

  const issues = problems(ui, inp)
  const busy = job != null && (job.status === 'queued' || job.status === 'running')
  const fetching = windJob != null && (windJob.status === 'queued' || windJob.status === 'running')

  const switchMode = (mode: 'design' | 'lost') =>
    setInp((p) => ({ ...defaultInputs(mode), launchTimeUtc: p.launchTimeUtc, fetched: p.fetched,
                     outlookMonth: p.outlookMonth }))

  async function fetchWinds() {
    setWindError(null)
    const kind: WindChoice = inp.wind
    // Apogee plus its spread plus margin, within what the outlook archive holds.
    const top = Math.min(Math.max(ui.vehicle.h_a * 1.5, 1000), 14000)
    if (kind === 'outlook') {
      setWindJob({ id: '', status: 'running', message: 'loading the month' } as Job<Winds>)
      const res = await getOutlookWinds<Winds>({ month: inp.outlookMonth, top_agl: top })
      setWindJob(null)
      if (!res.data) { setWindError(res.error ?? 'could not load'); return }
      set('fetched', { ...res.data, kind })
      return
    }
    const iso = toIso(inp.launchTimeUtc)
    const res = kind === 'forecast'
      ? await startForecastWinds({ launch_time_utc: iso ?? '', top_agl: top })
      : await startHistoricalWinds({ launch_time_utc: iso, top_agl: top })
    if (!res.data) { setWindError(res.error ?? 'could not start'); return }
    const done = await pollJob<Winds>(res.data.jobId, setWindJob)
    const j = done.data
    if (!j) { setWindError(done.error ?? 'lost the job'); return }
    if (j.status === 'error') { setWindError(j.error ?? 'failed'); return }
    if (j.result) set('fetched', { ...j.result, kind })
  }
  const winds = fetchedFor(inp)

  async function start() {
    const mine = ++run.current
    setError(null)
    const spec = buildSpec(ui, { ...inp, launchTimeUtc: toIso(inp.launchTimeUtc) ?? '' })
    const res = await startDispersion(spec)
    if (!res.data) { setError(res.error ?? 'could not start'); return }
    setJobId(res.data.jobId)
    const done = await pollJob<DispersionResult>(res.data.jobId, (j) => mine === run.current && setJob(j),
                                                 () => mine !== run.current)
    if (mine !== run.current) return
    const j = done.data
    if (!j) { setError(done.error ?? 'lost the job'); return }
    if (j.status === 'error') { setError(j.error ?? 'failed'); return }
    if (j.result) setResult(j.result)
  }

  const lost = inp.mode === 'lost'
  return (
    <div className="space-y-4">
      <PageHeader title="Dispersion">
        Where the rocket is likely to land, given what is uncertain. The vehicle and canopies are the
        Setup tab's; this tab says how uncertain each one is and where that came from.
      </PageHeader>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[400px_1fr]">
        <div className="space-y-4">
          <Card title="Run" subtitle={`Mass ${ui.vehicle.m.toFixed(2)} kg, apogee ${Math.round(ui.vehicle.h_a)} m AGL, ${ui.devices.length} canopy(s), ${ui.airframeBound} airframe -- from the Setup and Drift tabs.`}>
            <Field label="Form">
              <Select value={inp.mode} onChange={switchMode}
                      options={[{ value: 'design', label: 'Design: a planned flight' },
                                { value: 'lost', label: 'Find a lost rocket: a past flight' }]} />
            </Field>
            <Field label="Name"><TextInput value={inp.name} onChange={(v) => set('name', v)} /></Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Samples" hint="1000-2000 is enough for the areas; check the convergence table.">
                <NumberInput value={inp.n} min={10} max={20000} step={100}
                             onChange={(v) => set('n', Math.round(v ?? 1000))} />
              </Field>
              <Field label="Seed" hint="Same seed and inputs, same answer.">
                <NumberInput value={inp.seed} step={1} onChange={(v) => set('seed', Math.round(v ?? 0))} />
              </Field>
            </div>
            <Toggle checked={inp.sensitivity} onChange={(v) => set('sensitivity', v)}
                    label="Rank what drives the spread (one extra run per input)" />
            <div className="mt-3 flex items-center gap-3">
              <Button variant="primary" action disabled={busy || issues.length > 0} onClick={start}>
                {busy ? 'Running…' : 'Run dispersion'}
              </Button>
              {busy && job && <span className="text-xs text-[var(--color-text-secondary)]">{job.message}</span>}
            </div>
            {issues.length > 0 && (
              <ul className="mt-2 list-disc pl-5 text-xs text-amber-400">
                {issues.map((m) => <li key={m}>{m}</li>)}
              </ul>
            )}
            {error && <p className="mt-2 text-xs text-red-400">{error}</p>}
          </Card>

          <Card title="Launch">
            <Field label="Launch time (UTC)" hint="YYYY-MM-DD HH:MM, in UTC. Picks the winds and the season.">
              <TextInput value={inp.launchTimeUtc} placeholder="2024-03-01 18:30"
                         onChange={(v) => set('launchTimeUtc', v)} />
            </Field>
            <Field label="Launch time uncertainty, 1σ" unit="min" hint="0 if it is known to the minute.">
              <NumberInput value={inp.launchTimeSigmaMin} min={0}
                           onChange={(v) => set('launchTimeSigmaMin', v ?? 0)} />
            </Field>
            <Source value={inp.launchTimeSource} onChange={(v) => set('launchTimeSource', v)} />
            <div className="grid grid-cols-2 gap-2">
              <Field label="Rail inclination" unit="deg" hint="Above horizontal; 90 is vertical.">
                <NumberInput value={inp.inclinationDeg} min={0} max={90}
                             onChange={(v) => set('inclinationDeg', v ?? 90)} />
              </Field>
              <Field label="1σ" unit="deg">
                <NumberInput value={inp.inclinationSdDeg} min={0}
                             onChange={(v) => set('inclinationSdDeg', v ?? 0)} />
              </Field>
            </div>
            <Source value={inp.inclinationSource} onChange={(v) => set('inclinationSource', v)} />
            <Toggle checked={inp.headingDeg == null}
                    onChange={(v) => setInp((p) => ({
                      ...p, headingDeg: v ? null : 0,
                      headingSource: v ? 'not recorded: any bearing' : 'rail heading',
                    }))}
                    label="Rail heading not recorded (any bearing)" />
            {inp.headingDeg != null && (
              <div className="mt-2 grid grid-cols-2 gap-2">
                <Field label="Rail tilts toward" unit="deg" hint="Compass bearing, 0 = N, 90 = E.">
                  <NumberInput value={inp.headingDeg} min={0} max={360}
                               onChange={(v) => set('headingDeg', v ?? 0)} />
                </Field>
                <Field label="1σ" unit="deg">
                  <NumberInput value={inp.headingSdDeg} min={0}
                               onChange={(v) => set('headingSdDeg', v ?? 0)} />
                </Field>
              </div>
            )}
            <Source value={inp.headingSource} onChange={(v) => set('headingSource', v)} />
          </Card>

          <Card title="How uncertain is the vehicle"
                subtitle="Normal on mass and apogee, uniform on each canopy's drag area. The source is printed beside the number in the report.">
            <Field label="Mass, 1σ" unit="%">
              <NumberInput value={inp.massSdPct} min={0} onChange={(v) => set('massSdPct', v ?? 0)} />
            </Field>
            <Source value={inp.massSource} onChange={(v) => set('massSource', v)} />
            <Field label="Apogee, 1σ" unit="%" hint="About 3 % from an altimeter, 10-15 % from a simulation.">
              <NumberInput value={inp.apogeeSdPct} min={0} onChange={(v) => set('apogeeSdPct', v ?? 0)} />
            </Field>
            <Source value={inp.apogeeSource} onChange={(v) => set('apogeeSource', v)} />
            <Field label="Canopy drag area, ±" unit="%" hint="Uniform. ±15 % if only the canopy type is known, ±5 % with the maker's Cd.">
              <NumberInput value={inp.dragPct} min={0} max={90} onChange={(v) => set('dragPct', v ?? 0)} />
            </Field>
            <Source value={inp.dragSource} onChange={(v) => set('dragSource', v)} />
          </Card>

          {ui.devices.length >= 2 && (
            <Card title="Rigging" subtitle="Where each canopy rides on the shared line, from its parachute card (Setup). Coming down, the air flows up past the canopies, so a canopy flies in the wake of every canopy below it and loses drag.">
              <ul className="text-sm space-y-0.5">
                {ui.devices.map((d, i) => (
                  <li key={d.uid}>
                    {d.name?.trim() || `device ${i + 1}`}:{' '}
                    {d.line_position_m != null
                      ? `${d.line_position_m.toFixed(1)} m (${(d.line_position_m / 0.3048).toFixed(0)} ft) from the airframe`
                      : <span className="text-[var(--color-text-secondary)]">not on a shared line</span>}
                  </li>
                ))}
              </ul>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {wakeNote(ui)} The loss is worked out per sample from the far-wake model (physics/dispersion/wake.py):
                its constant and how squarely the canopies hang in line are drawn from placeholder ranges, which the
                report prints. Example: a 60 in Iris Ultra 40 ft (12.2 m) above a 48 in keeps about 50-80 % of its drag.
              </p>
            </Card>
          )}

          <Card title="Wind">
            <Field label="Winds">
              <Select value={inp.wind} onChange={(v) => set('wind', v)}
                      options={[{ value: 'shared', label: 'The shared wind (Environment tab)' },
                                { value: 'historical', label: 'Historical: a past launch time' },
                                { value: 'forecast', label: 'Forecast: a launch within ~16 days' },
                                { value: 'outlook', label: 'Outlook: an upcoming month' }]} />
            </Field>
            {inp.wind === 'outlook' && (
              <Field label="Month" hint="Every Edwards and China Lake balloon sounding of that month in the last ten years; each sample flies one real past day.">
                <Select value={String(inp.outlookMonth)} onChange={(v) => set('outlookMonth', Number(v))}
                        options={MONTHS.map((m, i) => ({ value: String(i + 1), label: m }))} />
              </Field>
            )}
            {inp.wind !== 'shared' && (
              <div className="mb-3 space-y-2">
                <Button action disabled={fetching || (inp.wind !== 'outlook' && !inp.launchTimeUtc)} onClick={fetchWinds}
                        title={inp.wind === 'historical'
                          ? 'HRRR, then ERA5, IGRA balloons and the KMHV surface report; climatology if none'
                          : inp.wind === 'forecast' ? 'NOAA GEFS: 31 ensemble members at the grid point nearest FAR'
                            : "The month's soundings from the committed archive"}>
                  {fetching ? 'Fetching…'
                    : inp.wind === 'historical' ? 'Fetch winds for the launch time'
                      : inp.wind === 'forecast' ? 'Fetch the forecast ensemble' : `Load ${MONTHS[inp.outlookMonth - 1]}'s past days`}
                </Button>
                {fetching && <p className="text-xs text-[var(--color-text-secondary)]">
                  {windJob?.message} {inp.wind === 'outlook' ? '' : 'The first fetch takes a minute or two; it is cached after.'}</p>}
                {inp.wind === 'forecast' && (
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    Each sample flies one ensemble member, so the members' disagreement is the forecast's uncertainty.
                    Past ~16 days there is no forecast: use the outlook.</p>
                )}
                {inp.wind === 'outlook' && (
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    Each sample flies one real past day of the month: the area is where it could land on any day like
                    those, far wider than with a forecast.</p>
                )}
                {windError && <p className="text-xs text-red-400">{windError}</p>}
                {winds && (
                  <div className="text-xs text-[var(--color-text-secondary)]">
                    <ul className="list-disc pl-5">{winds.tried.map((t) => <li key={t}>{t}</li>)}</ul>
                    {winds.members === 'sample' && <p className="mt-1">{winds.sources.length} atmospheres, one per sample.</p>}
                    <p className="mt-1">Error size{winds.members === 'sample' ? ' around each' : ''}: {describeUnc(winds.uncertainty)}</p>
                  </div>
                )}
              </div>
            )}
            {inp.wind === 'shared' && (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Speed error, 1σ" unit="m/s">
                    <NumberInput value={inp.windSigmaSpeed} min={0} onChange={(v) => set('windSigmaSpeed', v ?? 0)} />
                  </Field>
                  <Field label="Direction error, 1σ" unit="deg">
                    <NumberInput value={inp.windSigmaDirDeg} min={0} onChange={(v) => set('windSigmaDirDeg', v ?? 0)} />
                  </Field>
                </div>
                <Field label="Error correlated over" unit="m" hint="A real wind error is smooth in height; independent noise per level would cancel and draw too small an area.">
                  <NumberInput value={inp.windCorrLengthM} min={1} onChange={(v) => set('windCorrLengthM', v ?? 1500)} />
                </Field>
                <Source value={inp.windSigmaSource} onChange={(v) => set('windSigmaSource', v)} />
              </>
            )}
          </Card>

          <Card title="What may have gone wrong" subtitle="Weights; samples are drawn in proportion. Team judgement unless a failure rate is known.">
            <div className="grid grid-cols-2 gap-2">
              <Field label={lost ? 'Deployed at apogee' : 'As designed'}>
                <NumberInput value={inp.wNominal} min={0} onChange={(v) => set('wNominal', v ?? 0)} />
              </Field>
              <Field label="Partial / tangled">
                <NumberInput value={inp.wPartial} min={0} onChange={(v) => set('wPartial', v ?? 0)} />
              </Field>
              <Field label="One canopy only">
                <NumberInput value={inp.wSingle} min={0} onChange={(v) => set('wSingle', v ?? 0)} />
              </Field>
              {inp.wSingle > 0 && ui.devices.length >= 2 && (
                <Field label="Which canopy survives">
                  <Select value={inp.singleKeepUid ?? ''} onChange={(v) => set('singleKeepUid', v || null)}
                          options={[{ value: '', label: 'The smallest' },
                                    ...ui.devices.map((d, i) => ({ value: d.uid, label: d.name?.trim() || `device ${i + 1}` }))]} />
                </Field>
              )}
              <Field label="Ballistic">
                <NumberInput value={inp.wBallistic} min={0} onChange={(v) => set('wBallistic', v ?? 0)} />
              </Field>
            </div>
          </Card>
        </div>

        <Results r={result} jobId={jobId} busy={busy} job={job} />
      </div>
    </div>
  )
}

function Source({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="-mt-1 mb-3">
      <Field label="Source" hint="Where this number comes from. Printed in the report.">
        <TextInput value={value} onChange={onChange} />
      </Field>
    </div>
  )
}

function describeUnc(u: WindUncertainty): string {
  const s = (x: number | [number, number][]) =>
    typeof x === 'number' ? x.toFixed(1) : `${Math.min(...x.map((r) => r[1])).toFixed(1)}-${Math.max(...x.map((r) => r[1])).toFixed(1)}`
  return u.mode === 'components'
    ? `climatology, u/v ${s(u.sigma_speed)} m/s (${u.source})`
    : `${s(u.sigma_speed)} m/s, ${s(u.sigma_dir_deg)}° (${u.source})`
}

/** "2024-03-01 18:30" (UTC, as typed) -> ISO with Z. Null if empty or unreadable. */
export function toIso(s: string): string | null {
  const t = s.trim()
  if (!t) return null
  const withT = t.replace(' ', 'T')
  const iso = /[zZ]|[+-]\d\d:?\d\d$/.test(withT) ? withT : withT + 'Z'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d.toISOString()
}

function Results({ r, jobId, busy, job }: {
  r: DispersionResult | null; jobId: string | null; busy: boolean; job: Job<DispersionResult> | null
}) {
  const { num, dec, lab } = useUnits()
  if (!r) {
    return (
      <Card title="Landing area">
        <Empty>{busy ? `${job?.message ?? 'Running…'}` : 'Set the uncertainties and run.'}</Empty>
      </Card>
    )
  }
  const st = r.stats
  const med = st.median
  const brg = bearingDeg(med[0], med[1])
  const conv = lastDoublingChange(r.convergence)
  const sens = r.sensitivity ?? []
  const maxSens = Math.max(1, ...sens.map((s) => s.sigma_radial))

  return (
    <div className="space-y-4">
      <Card title="Landing area" subtitle={`${r.n_ok} of ${r.n} samples landed, seed ${r.seed}, ${r.elapsed_s.toFixed(0)} s. Pad: ${r.site.name ?? 'FAR'} (${SITE_ELEV_M} m).`}
            right={busy ? <span className="text-xs text-[var(--color-text-secondary)]">re-running…</span> : null}>
        <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Stat label="Median landing" value={`${st.median_latlon[0].toFixed(5)}, ${st.median_latlon[1].toFixed(5)}`} />
          <Stat label="From the pad" value={`${num(st.distance_from_pad.median, 'distance')} ${lab('distance')} ${compass(brg)}`} />
          <Stat label="Spread, 1σ radial" value={num(st.sigma_radial, 'distance')} kind="distance" />
          <Stat label="95 % within" value={num(st.distance_from_pad.p95, 'distance')} kind="distance"
                hint="95 % of samples land within this distance of the pad" />
        </div>
        <DispersionMap r={r} />
      </Card>

      {r.warnings.length > 0 && <WarningsCard warnings={r.warnings} />}

      <Card title="Search areas" subtitle={`Highest-density regions are the smallest areas holding that probability; search them first. Grid of ${st.grid_cell_m} m cells.`}>
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-[var(--color-text-secondary)]">
            <tr><th className="py-1">Probability</th><th>Highest-density area</th><th>Containment ellipse</th><th>Grid cells</th></tr>
          </thead>
          <tbody>
            {st.hdr.levels.map((lv, i) => {
              const e = st.ellipses[i]
              return (
                <tr key={lv.p} className="border-t border-[var(--color-border)]">
                  <td className="py-1">{Math.round(lv.p * 100)} %</td>
                  <td>{km2(lv.area_m2)} km²</td>
                  <td>{e ? `${km2(e.area_m2)} km² (${dec(2 * e.semi_major, 0)} × ${dec(2 * e.semi_minor, 0)} m)` : '–'}</td>
                  <td>{cellsFor(st.grid, lv.p)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        {jobId && (
          <div className="mt-4 flex flex-wrap gap-2 text-sm">
            <Download href={dispersionFileUrl(jobId, 'map.png')}>Map (PNG, satellite)</Download>
            <Download href={dispersionFileUrl(jobId, 'google-my-maps.kmz')}>Google My Maps (KMZ)</Download>
            <Download href={dispersionFileUrl(jobId, 'google-my-maps-areas.csv')}>Google My Maps areas (CSV; iPhone)</Download>
            <Download href={dispersionFileUrl(jobId, 'google-my-maps.kml')}>Google My Maps (KML)</Download>
            <Download href={dispersionFileUrl(jobId, 'dispersion.kml')}>Full KML: every landing (Google Earth)</Download>
            <Download href={dispersionFileUrl(jobId, 'search_grid.csv')}>Search grid CSV</Download>
            <Download href={dispersionFileUrl(jobId, 'landing_points.csv')}>Landing points CSV</Download>
            <Download href={dispersionFileUrl(jobId, 'report.md')}>Report</Download>
          </div>
        )}
      </Card>

      <Card title="Scenarios">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-[var(--color-text-secondary)]">
            <tr><th className="py-1">Scenario</th><th>Weight</th><th>Samples</th><th>Mean landing (E, N)</th><th>1σ radial</th></tr>
          </thead>
          <tbody>
            {st.scenarios.map((s) => (
              <tr key={s.name} className="border-t border-[var(--color-border)]">
                <td className="py-1">{s.name}</td><td>{s.weight}</td><td>{s.n}</td>
                <td>{s.mean ? `${dec(s.mean[0], 0)} m, ${dec(s.mean[1], 0)} m` : '–'}</td>
                <td>{s.sigma_radial != null ? `${dec(s.sigma_radial, 0)} m` : '–'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      {sens.length > 0 && (
        <Card title="What drives the spread"
              subtitle="Each row re-flies the samples with only that input varying (the rest nominal). Shares are of the sum of those variances; interactions are not counted.">
          <div className="space-y-1.5">
            {sens.map((s) => (
              <div key={s.group} className="grid grid-cols-[10rem_1fr_6rem_3rem] items-center gap-2 text-sm">
                <span className="truncate" title={s.inputs.join(', ')}>{s.group}</span>
                <div className="h-2.5 rounded bg-[var(--color-bg-primary)]">
                  <div className="h-2.5 rounded bg-[var(--color-accent)]" style={{ width: `${(100 * s.sigma_radial) / maxSens}%` }} />
                </div>
                <span className="text-right">{dec(s.sigma_radial, 0)} m</span>
                <span className="text-right text-[var(--color-text-secondary)]">{Math.round(100 * s.variance_share)} %</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {r.convergence && r.convergence.length > 0 && (
        <Card title="Convergence" subtitle="The same areas from the first half and quarter of the samples. If the last doubling moved them more than a few per cent, run more.">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-[var(--color-text-secondary)]">
              <tr><th className="py-1">Samples</th><th>95 % ellipse</th><th>95 % density area</th></tr>
            </thead>
            <tbody>
              {r.convergence.map((c) => (
                <tr key={c.n} className="border-t border-[var(--color-border)]">
                  <td className="py-1">{c.n}</td><td>{km2(c.ellipse_area_m2)} km²</td><td>{km2(c.hdr_area_m2)} km²</td>
                </tr>
              ))}
            </tbody>
          </table>
          {conv != null && (
            <p className={`mt-2 text-xs ${conv > 0.05 ? 'text-amber-400' : 'text-[var(--color-text-secondary)]'}`}>
              Last doubling moved the ellipse area by {(100 * conv).toFixed(1)} %.
            </p>
          )}
        </Card>
      )}

      <Card title="Inputs and their sources" subtitle="Anything marked 'default placeholder' is not a measurement.">
        <table className="w-full text-xs">
          <tbody>
            {r.inputs.map((i) => (
              <tr key={i.key} className="border-t border-[var(--color-border)] align-top">
                <td className="py-1 pr-3 font-mono">{i.key}</td>
                <td className={i.source.includes('placeholder') ? 'text-amber-400' : ''}>{i.describe}</td>
              </tr>
            ))}
            {r.wind.sources.map((s) => (
              <tr key={s.label} className="border-t border-[var(--color-border)] align-top">
                <td className="py-1 pr-3 font-mono">wind: {s.label}</td><td>{s.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  )
}

function Download({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} download
       className="rounded border border-[var(--color-border)] px-3 py-1.5 text-[var(--color-text-primary)] hover:border-[var(--color-accent)]">
      {children}
    </a>
  )
}
