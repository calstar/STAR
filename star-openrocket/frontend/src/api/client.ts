/** Thin fetch wrapper for the build-artifact endpoints in backend/main.py. */

import type {
  Browsed,
  BuildJob,
  CompareResult,
  CompareSide,
  Manifest,
  ModelSummary,
  OnshapeAssembly,
  OnshapeDocument,
  FinGuess,
  FlightDynamicsRequest,
  FlightDynamicsResult,
  FlightResult,
  MotorDetail,
  MotorSearchResult,
  OrkExportRequest,
  OrkImportResult,
  OuterSurfaceGuess,
  StabilityRequest,
  StabilityResult,
} from '../types'
import type { Analysis as OrkAnalysis, Conditions as OrkConditions, RocketDocument } from '@openrocket-web'

/** The server puts the real reason in `detail`; surfacing it beats a bare 502. */
async function fail(url: string, response: Response): Promise<never> {
  // A 403 here is the auth gate, not the app: searching or building from Onshape
  // is limited to approved users, while the rest of the app is open to any
  // Berkeley login. (The backend never 403s itself -- missing credentials are a
  // 503, a bad request a 4xx with a `detail`.)
  if (response.status === 403) {
    throw new Error(
      'Importing or building from Onshape is limited to approved users. Contact Aidan for access.',
    )
  }
  let detail = ''
  try {
    const body = await response.json()
    detail = typeof body?.detail === 'string' ? body.detail : ''
  } catch {
    // Not JSON; the status alone will have to do.
  }
  throw new Error(detail || `${url} -> HTTP ${response.status}`)
}

async function getJSON<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal })
  if (!response.ok) await fail(url, response)
  return response.json() as Promise<T>
}

export function listModels(): Promise<ModelSummary[]> {
  return getJSON<ModelSummary[]>('/api/models')
}

export function fetchManifest(modelId: string): Promise<Manifest> {
  return getJSON<Manifest>(`/api/models/${modelId}/manifest.json`)
}

export function glbUrl(modelId: string): string {
  return `/api/models/${modelId}/model.glb`
}

/**
 * Documents these credentials own.
 *
 * `refresh` is the difference between free and billed: without it the server
 * filters what it already knows and issues no Onshape call, with it one call
 * goes out. Only pass it when the user asked for fresh data.
 */
export function searchDocuments(
  q: string,
  options: { refresh?: boolean; signal?: AbortSignal } = {},
): Promise<Browsed<OnshapeDocument>> {
  const query = new URLSearchParams({ q })
  if (options.refresh) query.set('refresh', 'true')
  return getJSON<Browsed<OnshapeDocument>>(
    `/api/onshape/documents?${query.toString()}`,
    options.signal,
  )
}

/** Assembly tabs of one document. Cached after the first look; see above. */
export function listAssemblies(
  documentId: string,
  workspaceId: string,
  options: { refresh?: boolean; signal?: AbortSignal } = {},
): Promise<Browsed<OnshapeAssembly>> {
  const query = options.refresh ? '?refresh=true' : ''
  return getJSON<Browsed<OnshapeAssembly>>(
    `/api/onshape/documents/${documentId}/w/${workspaceId}/assemblies${query}`,
    options.signal,
  )
}

export async function startBuild(
  request: { url: string } | { documentId: string; workspaceId: string; elementId: string },
): Promise<{ jobId: string }> {
  const response = await fetch('/api/build', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!response.ok) await fail('/api/build', response)
  return response.json()
}

export function buildStatus(jobId: string): Promise<BuildJob> {
  return getJSON<BuildJob>(`/api/build/${jobId}`)
}

/** Auto-detected outer airframe faces, to seed the approval UI. Offline. */
export function fetchOuterSurface(modelId: string): Promise<OuterSurfaceGuess> {
  return getJSON<OuterSurfaceGuess>(`/api/models/${modelId}/outer-surface`)
}

/** Auto-detected fin faces + count, to seed the fin approval UI. Offline. */
export function fetchFins(modelId: string): Promise<FinGuess> {
  return getJSON<FinGuess>(`/api/models/${modelId}/fins`)
}

/**
 * Search the offline motor mirror (thrustcurve.org catalog). Offline; `available`
 * is false until `python -m backend.motors.fetch` has populated cache/motors.
 */
export function searchMotors(
  query: string,
  options: { limit?: number; impulseClass?: string; model?: string; signal?: AbortSignal } = {},
): Promise<MotorSearchResult> {
  const params = new URLSearchParams({ query })
  if (options.limit) params.set('limit', String(options.limit))
  if (options.impulseClass) params.set('impulseClass', options.impulseClass)
  if (options.model) params.set('model', options.model)
  return getJSON<MotorSearchResult>(`/api/motors?${params.toString()}`, options.signal)
}

/** CG, CP and static margin from the approved (or auto-detected) surface. */
/** Import an OpenRocket .ork as a model (sent as the raw body). */
export async function importOrk(file: File): Promise<OrkImportResult> {
  const url = `/api/import/ork?filename=${encodeURIComponent(file.name)}`
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  })
  if (!response.ok) await fail('/api/import/ork', response)
  return response.json() as Promise<OrkImportResult>
}

/** Two models side by side (typically a CAD build against an imported .ork). */
export async function compareModels(a: CompareSide, b: CompareSide): Promise<CompareResult> {
  const response = await fetch('/api/compare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ a, b }),
  })
  if (!response.ok) await fail('/api/compare', response)
  return response.json() as Promise<CompareResult>
}

export async function computeStability(
  modelId: string,
  request: StabilityRequest,
): Promise<StabilityResult> {
  const url = `/api/models/${modelId}/stability`
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!response.ok) await fail(url, response)
  return response.json() as Promise<StabilityResult>
}

/**
 * Save a server response as a file. The browser download is driven from a blob so
 * a 4xx keeps its `detail` (an <a href> to a POST cannot carry the body, and an
 * error page would download as the file).
 */
async function download(url: string, init: RequestInit, fallbackName: string): Promise<string> {
  const response = await fetch(url, init)
  if (!response.ok) await fail(url, response)
  const disposition = response.headers.get('Content-Disposition') ?? ''
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? fallbackName
  const href = URL.createObjectURL(await response.blob())
  const a = document.createElement('a')
  a.href = href
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(href)
  return filename
}

/** Download the design as an OpenRocket .ork (shape, CP, CG, parachutes, launch conditions). */
export function exportOrk(modelId: string, request: OrkExportRequest): Promise<string> {
  return download(
    `/api/models/${modelId}/export.ork`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request) },
    'rocket.ork',
  )
}

/** Download a motor's thrust curve as the .eng/.rse OpenRocket loads. */
export function downloadMotorFile(motorId: string, simfileId?: string | null): Promise<string> {
  const query = simfileId ? `?simfileId=${encodeURIComponent(simfileId)}` : ''
  return download(`/api/motors/${encodeURIComponent(motorId)}/file${query}`, {}, 'motor.eng')
}

/** Full detail for one motor: every datafile (Full/Basic) with its thrust/mass/CG curves. */
export function fetchMotor(motorId: string): Promise<MotorDetail> {
  return getJSON<MotorDetail>(`/api/motors/${encodeURIComponent(motorId)}`)
}

/** Ascent flight profile (altitude/velocity/acceleration + static margin over time). */
export async function computeFlight(
  modelId: string,
  request: StabilityRequest,
): Promise<FlightResult> {
  const url = `/api/models/${modelId}/flight`
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!response.ok) await fail(url, response)
  return response.json() as Promise<FlightResult>
}

/** 6-DOF ascent via RocketPy: full trajectory, stability, loads and drift to apogee. */
export async function computeFlightDynamics(
  modelId: string,
  request: FlightDynamicsRequest,
): Promise<FlightDynamicsResult> {
  const url = `/api/models/${modelId}/flight-dynamics`
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!response.ok) await fail(url, response)
  return response.json() as Promise<FlightDynamicsResult>
}

// -- The OpenRocket tab (openrocket-web's API, mounted at /api/ork) -------------

/** Where backend/main.py mounts openrocket-web's router. */
export const ORK_API = '/api/ork'

/**
 * The CAD as an OpenRocket document: the same .ork "Export .ork" downloads (same
 * request body, so the same selection, motor and recovery), imported through the
 * OpenRocket tab's own reader. What "Load CAD into OpenRocket" puts in the workbench.
 */
export async function cadAsOrkDocument(modelId: string, request: OrkExportRequest): Promise<RocketDocument> {
  const exportUrl = `/api/models/${modelId}/export.ork`
  const exported = await fetch(exportUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!exported.ok) await fail(exportUrl, exported)
  const form = new FormData()
  form.append('file', await exported.blob(), 'cad.ork')
  const importUrl = `${ORK_API}/ork/import`
  const imported = await fetch(importUrl, { method: 'POST', body: form })
  if (!imported.ok) await fail(importUrl, imported)
  return (await imported.json()) as RocketDocument
}

/** OpenRocket's analysis of a document (openrocket-web's port of 24.12's design view). */
export async function analyzeOrk(doc: RocketDocument, conditions: OrkConditions, signal?: AbortSignal): Promise<OrkAnalysis> {
  const url = `${ORK_API}/analyze`
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ document: doc, conditions }),
    signal,
  })
  if (!response.ok) await fail(url, response)
  return (await response.json()) as OrkAnalysis
}
