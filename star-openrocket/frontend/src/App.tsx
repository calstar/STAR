import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import starWordmark from './assets/star-wordmark.png'
import {
  ORK_API,
  cadAsOrkDocument,
  computeFlight,
  computeStability,
  downloadMotorFile,
  exportOrk,
  fetchFins,
  fetchManifest,
  fetchMotor,
  fetchOuterSurface,
  glbUrl,
  listModels,
} from './api/client'
import { centreOfMass } from './lib/cm'
import { useUnits } from './lib/units/unitsContext'
import { loadOrkConfig, saveOrkConfig } from './lib/persist'
import type { FlightParams, OrkConfig } from './types/config'
import { defaultOrkConfig } from './types/config'
import { RecoveryTab } from './recovery/RecoveryTab'
import type { DesignSource, UiConfig } from './recovery/types/schema'
import { ConfigVersions } from './components/versions/ConfigVersions'
import { ReadOnlyProvider } from '@stardesign-ui'
import { FlightDynamicsTab } from './components/viewer/FlightDynamicsTab'
import { FullFlightTab } from './components/viewer/FullFlightTab'
import { EnvironmentTab } from './components/environment/EnvironmentTab'
import { UnitsPanel } from './components/units/UnitsPanel'
import { FlightProfileModal } from './components/viewer/FlightProfileModal'
import { InspectorPanel } from './components/viewer/InspectorPanel'
import { CompareModal } from './components/viewer/CompareModal'
import { MotorCurvesModal } from './components/viewer/MotorCurvesModal'
import { MaterialWarning } from './components/viewer/MaterialWarning'
import { ModelPicker } from './components/viewer/ModelPicker'
import { PartList } from './components/viewer/PartList'
import { ResizableSidebar } from './components/viewer/ResizableSidebar'
import { Scene } from './components/viewer/Scene'
import type {
  FaceRef,
  FinPlanform,
  Manifest,
  FlightResult,
  FlightDynamicsResult,
  ModelSummary,
  MotorDetail,
  MotorSelection,
  MotorSummary,
  Part,
  PartOverride,
  StabilityResult,
} from './types'
import { applyOverrides, orkRequest } from './lib/designRequests'
// The OpenRocket tab: openrocket-web's workbench, compiled from source (vite.config.ts
// alias). GPLv3 -- see openrocket-web/LICENSE and the README's note.
import { OpenRocketWorkbench, type RocketDocument, type WorkbenchLoad, type WorkbenchState } from '@openrocket-web'
import { OrkVsCadTab } from './components/orkcompare/OrkVsCadTab'

type Tab = 'cad' | 'openrocket' | 'orkvscad' | 'environment' | 'flight' | 'recovery' | 'fullflight' | 'units'

/** Tab bar order: the OpenRocket tab right after CAD, and the comparison of the two after it. */
const TABS: { id: Tab; label: string }[] = [
  { id: 'cad', label: 'CAD & Stability' },
  { id: 'openrocket', label: 'OpenRocket' },
  { id: 'orkvscad', label: 'ORK vs CAD' },
  { id: 'environment', label: 'Environment' },
  { id: 'flight', label: 'Flight Dynamics' },
  { id: 'recovery', label: 'Recovery' },
  { id: 'fullflight', label: 'Full Flight' },
  { id: 'units', label: 'Units' },
]

/** Survives reloads so a new build does not hijack which model is open. */
const LAST_MODEL_KEY = 'star-openrocket:last-model'

export default function App() {
  // The persisted working design, read once so a reload restores the inputs below.
  // One OrkConfig spans CAD (`cad`) and recovery (`recovery`); the CAD seeding
  // below reads the `cad` slice, and the recovery tab owns the `recovery` slice.
  const [initialOrk] = useState(loadOrkConfig)
  const initialConfig = initialOrk.cad
  const [recovery, setRecovery] = useState<UiConfig>(initialOrk.recovery)
  const { q } = useUnits()

  const [models, setModels] = useState<ModelSummary[]>([])
  const [modelId, setModelId] = useState<string | null>(initialConfig.modelId)
  const [manifest, setManifest] = useState<Manifest | null>(null)
  const [error, setError] = useState<string | null>(null)

  // What the user has hidden, which is design state: hidden parts drop out of
  // the centre of mass. `visibleKeys` below is derived, so a part the model
  // gains later is visible without anything having to add it.
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(
    () => new Set(initialOrk.cad.hiddenKeys),
  )
  // Ordered, so the last entry can stand in as the primary selection wherever
  // only one part makes sense -- the 3D highlight, the detail panel.
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  // Lifted out of the viewer so the parts list can drive the same highlight.
  const [hoveredKeys, setHoveredKeys] = useState<string[]>([])
  // Session-only edits, keyed by part. Nothing is written back to Onshape and
  // nothing survives a reload; see PropertiesPanel for what they can change.
  const [overrides, setOverrides] = useState<Map<string, PartOverride>>(
    () => new Map(Object.entries(initialConfig.overrides)),
  )
  const [opacity, setOpacity] = useState(0.55)
  const [showAssemblyCentroid, setShowAssemblyCentroid] = useState(true)
  // Backend-computed stability (CG, CP, static margin). Null until the user
  // asks for it; cleared when the model changes so a stale margin never lingers.
  const [stability, setStability] = useState<StabilityResult | null>(null)
  const [stabilityBusy, setStabilityBusy] = useState(false)
  const [stabilityError, setStabilityError] = useState<string | null>(null)
  // Outer-surface selection: which faces are the airframe. Empty means "let the
  // backend auto-detect on compute". Editing lets the user correct the guess.
  const [outerFaces, setOuterFaces] = useState<FaceRef[]>(initialConfig.outerFaces)
  const [finFaces, setFinFaces] = useState<FaceRef[]>(initialConfig.finFaces)
  const [finCount, setFinCount] = useState(initialConfig.finCount)
  // The exposed fin planform surfaces to draw; from auto-detect or compute.
  const [finPlanforms, setFinPlanforms] = useState<FinPlanform[]>([])
  const [faceEditMode, setFaceEditMode] = useState(false)
  const [editTarget, setEditTarget] = useState<'body' | 'fin' | 'motor'>('body')
  const [autoBusy, setAutoBusy] = useState(false)
  const [isolateOuterFaces, setIsolateOuterFaces] = useState(false)
  // Selected motor, folded into the CG / static margin by the backend. Null = none.
  // motorSummary keeps the picker's metadata for labelling before a compute round-trips.
  const [motorSel, setMotorSel] = useState<MotorSelection | null>(initialConfig.motor)
  const [motorSummary, setMotorSummary] = useState<MotorSummary | null>(null)
  // Flight-profile popup: fetched on open from the current surfaces + motor.
  const [flightOpen, setFlightOpen] = useState(false)
  const [flightResult, setFlightResult] = useState<FlightResult | null>(null)
  // Flight Dynamics tab result, lifted here so it survives CAD/Flight tab switches.
  const [flightDynResult, setFlightDynResult] = useState<FlightDynamicsResult | null>(null)
  const [flightBusy, setFlightBusy] = useState(false)
  const [flightError, setFlightError] = useState<string | null>(null)
  // Guided rail length (m) — travel to full departure (rear lug clears), for off-rail velocity.
  const [railLength, setRailLength] = useState(initialConfig.railLength)

  // Flight Dynamics launch params, lifted here so they are versioned in the config.
  const [flight, setFlightState] = useState<FlightParams>(initialConfig.flight)
  const setFlight = useCallback(
    (patch: Partial<FlightParams>) => setFlightState((f) => ({ ...f, ...patch })),
    [],
  )
  // Motor-curves popup: the selected motor's raw thrust/weight/CG datafile.
  const [compareOpen, setCompareOpen] = useState(false)
  const [curvesOpen, setCurvesOpen] = useState(false)
  const [curvesDetail, setCurvesDetail] = useState<MotorDetail | null>(null)
  const [curvesBusy, setCurvesBusy] = useState(false)
  const [curvesError, setCurvesError] = useState<string | null>(null)
  // True once a stability result exists, so changing the motor recomputes live
  // rather than silently waiting for the next manual Compute.
  const computedOnce = useRef(false)
  // Bumped when a build finishes, so rebuilding the model already on screen
  // refetches it. Without this the manifest effect keys only on the id, which
  // has not changed, and the viewer would keep showing the previous build.
  const [reloadNonce, setReloadNonce] = useState(0)

  // Top-level tab: CAD viewer, the OpenRocket workbench and its comparison with the
  // CAD, the 6-DOF ascent flight dynamics, or recovery.
  const [activeTab, setActiveTab] = useState<Tab>('cad')

  // The OpenRocket tab. Mounted the first time either it or ORK vs CAD is opened,
  // then kept mounted (hidden on other tabs) so its undo history and selection
  // survive a tab switch. Its document is part of the design (`openrocket` in
  // OrkConfig): saved and versioned with it, swapped when the design is, and
  // editable only with the checkout, like every other tab.
  const [orkMounted, setOrkMounted] = useState(false)
  useEffect(() => {
    if (activeTab === 'openrocket' || activeTab === 'orkvscad') setOrkMounted(true)
  }, [activeTab])
  const [orkState, setOrkState] = useState<WorkbenchState | null>(null)
  // The design's copy. Written only by the user's own edits in the workbench
  // (onDocumentChange), by Load CAD, and by a restore -- never by the workbench
  // merely opening a document, so viewing a design cannot make it dirty.
  const [orkDoc, setOrkDoc] = useState<RocketDocument | null>(initialOrk.openrocket)
  // What the workbench should show; a new key replaces its document. Seeded with
  // the reload cache's copy so the first document is the design's, not a default.
  const [orkLoad, setOrkLoad] = useState<WorkbenchLoad>(() => ({ key: 'initial', document: initialOrk.openrocket }))
  const orkLoadSeq = useRef(0)
  const loadIntoOrk = useCallback((document: RocketDocument | null, undoLabel?: string) => {
    orkLoadSeq.current += 1
    setOrkLoad({ key: orkLoadSeq.current, document, undoLabel })
  }, [])
  const [orkLoadBusy, setOrkLoadBusy] = useState(false)
  const [orkLoadError, setOrkLoadError] = useState<string | null>(null)

  useEffect(() => {
    listModels()
      .then((found) => {
        setModels(found)
        if (found.length === 0) {
          setError('No models built yet. Use the picker in the header to build one.')
          return
        }
        // Whatever was open last, if it is still built. Falling back to
        // found[0] alone means the newest *build* wins, so building a second
        // assembly silently moves everyone onto it at the next reload -- which
        // reads as being dumped into some sub-assembly for no reason.
        const remembered = window.localStorage.getItem(LAST_MODEL_KEY)
        const restored = found.find((model) => model.id === remembered)
        setModelId((restored ?? found[0]).id)
      })
      .catch((exc) => setError(String(exc)))
  }, [])

  useEffect(() => {
    if (modelId) window.localStorage.setItem(LAST_MODEL_KEY, modelId)
  }, [modelId])

  const handleBuilt = useCallback((builtId: string) => {
    listModels().then(setModels).catch(() => undefined)
    setModelId(builtId)
    setReloadNonce((value) => value + 1)
  }, [])

  useEffect(() => {
    if (!modelId) return
    fetchManifest(modelId)
      .then((loaded) => {
        setManifest(loaded)
        setOverrides(new Map())
        setSelectedKeys([])
        setStability(null)
        setStabilityError(null)
        computedOnce.current = false
        setOuterFaces([])
        setFinFaces([])
        setFinCount(0)
        setFinPlanforms([])
        setFaceEditMode(false)
        setEditTarget('body')
        setIsolateOuterFaces(false)
        // An imported .ork names its motor and where it sits; start from that, so the
        // rocket opens as OpenRocket flies it. A CAD build starts with none.
        const orkMotor = loaded.ork?.motors.find((motor) => motor.default && motor.motorId) ?? null
        setMotorSel(
          orkMotor?.motorId
            ? {
                motorId: orkMotor.motorId,
                simfileId: orkMotor.simfileId,
                aftOffset: orkMotor.aftOffset,
                refFace: null,
                state: 'launch',
              }
            : null,
        )
        setMotorSummary(null)
        setFlightOpen(false)
        setFlightResult(null)
        setFlightError(null)
        setCurvesOpen(false)
        setCurvesDetail(null)
        setCurvesError(null)
        setError(null)
      })
      .catch((exc) => setError(String(exc)))
  }, [modelId, reloadNonce])

  // The manifest as edited: a user-assigned mass replaces Onshape's, and every
  // downstream number -- the centre of mass, the totals, the parts list -- is
  // computed from this rather than from the raw manifest.
  // The rule (typed-in mass, then a catalog material, then Onshape's) lives in
  // lib/designRequests, which the server's backend/design_requests.py mirrors.
  const parts = useMemo<Part[]>(() => {
    if (!manifest) return []
    if (overrides.size === 0) return manifest.parts
    return applyOverrides(manifest.parts, Object.fromEntries(overrides))
  }, [manifest, overrides])

  // Which parts carry a user override at all -- a typed-in mass or a chosen
  // material. Colour depends on it and the effective mass alone cannot say: an
  // override equal to Onshape's own figure is still an override.
  const overriddenKeys = useMemo(
    () =>
      new Set(
        [...overrides]
          .filter(([, override]) => override.massOverridden || override.material != null)
          .map(([key]) => key),
      ),
    [overrides],
  )

  const visibleKeys = useMemo(
    () => new Set(parts.filter((part) => !hiddenKeys.has(part.key)).map((part) => part.key)),
    [parts, hiddenKeys],
  )

  const activeParts = useMemo(
    () => parts.filter((part) => visibleKeys.has(part.key)),
    [parts, visibleKeys],
  )

  const cm = useMemo(() => centreOfMass(activeParts), [activeParts])

  // The "CM" marker in the 3D view folds in the selected motor at its wet/dry mass,
  // so it sits where the *loaded* rocket balances -- the same CG the static margin
  // uses -- and moves when the wet/dry toggle changes. Parts stay visibility-filtered
  // as before; with no motor this is just the parts CM.
  const markerCentroid = useMemo<[number, number, number]>(() => {
    const motor = stability?.motor
    if (!motor?.cgWorld) return cm.centroid
    const motorMass = motor.state === 'burnout' ? motor.dryMass : motor.wetMass
    const total = cm.mass + motorMass
    if (!(total > 0)) return cm.centroid
    const cg = motor.cgWorld
    return [0, 1, 2].map((i) => (cm.centroid[i] * cm.mass + cg[i] * motorMass) / total) as [
      number,
      number,
      number,
    ]
  }, [cm, stability])

  // Static margin is (CP − CG)/d. CP is fixed by geometry (only a surface change moves it),
  // so a mass edit is pure algebra on the CG — recompute it here instead of round-tripping to
  // the backend. Uses ALL parts (override-adjusted), not the visibility-filtered marker: the
  // margin is the whole rocket's. Folds in the motor exactly as the backend does.
  const liveStability = useMemo(() => {
    if (!stability) return null
    const axis = stability.axisDirection
    const full = centreOfMass(parts)
    let cg = full.centroid
    let mass = full.mass
    const motor = stability.motor
    if (motor?.cgWorld && mass >= 0) {
      const mMotor = motor.state === 'burnout' ? motor.dryMass : motor.wetMass
      const total = mass + mMotor
      if (total > 0) {
        cg = [0, 1, 2].map((i) => (full.centroid[i] * mass + motor.cgWorld![i] * mMotor) / total) as [
          number,
          number,
          number,
        ]
        mass = total
      }
    }
    if (!(mass > 0)) return null
    const cpw = stability.cp.world
    // Nose point on the axis, then project the live CG onto the nose→tail axis.
    const nose = [0, 1, 2].map((i) => cpw[i] - stability.cp.fromNose * axis[i])
    const cgFromNose = [0, 1, 2].reduce((s, i) => s + (cg[i] - nose[i]) * axis[i], 0)
    const margin = stability.refDiameter > 0 ? (stability.cp.fromNose - cgFromNose) / stability.refDiameter : null
    return { cgFromNose, margin }
  }, [stability, parts])

  // CM along the rocket axis (from the nose) plus its off-axis (radial) offset. A
  // non-trivial radial offset means the visible mass is laterally unbalanced — a
  // symmetry problem the CM section flags. Needs the detected axis (from stability).
  const cmAnalysis = useMemo(() => {
    if (!stability) return null
    const axis = stability.axisDirection
    const cpw = stability.cp.world
    const nose = [0, 1, 2].map((i) => cpw[i] - stability.cp.fromNose * axis[i])
    const d = [0, 1, 2].map((i) => cm.centroid[i] - nose[i])
    const along = d[0] * axis[0] + d[1] * axis[1] + d[2] * axis[2]
    const radial = Math.hypot(...[0, 1, 2].map((i) => d[i] - along * axis[i]))
    // Off-axis if the lateral offset exceeds ~1% of the airframe diameter.
    const offAxis = radial > 0.01 * stability.refDiameter
    return { fromNose: along, radial, offAxis }
  }, [stability, cm])

  // What the Recovery tab can pull from the ascent design: apogee from the last
  // Flight Dynamics run, and the descending mass (CAD structure + spent-motor
  // casing). Null when there is no run / model to read them from.
  const designSource = useMemo<DesignSource>(
    () => ({
      apogee: flightDynResult?.apogee ?? null,
      massKg: manifest ? centreOfMass(parts).mass + (stability?.motor?.dryMass ?? 0) : null,
      lateralVelocity: flightDynResult?.lateralVelocityAtApogee ?? null,
      lateralBearing: flightDynResult?.lateralBearingAtApogee ?? null,
      burnoutMass: flightDynResult?.burnoutMass
        ?? (manifest ? centreOfMass(parts).mass + (stability?.motor?.dryMass ?? 0) : null),
      burnoutDrag: flightDynResult?.burnoutDrag ?? null,
    }),
    [flightDynResult, manifest, parts, stability],
  )

  // A design is editable only while it is checked out to you. Everything below
  // the header reads this through ReadOnlyProvider, so a new input cannot
  // accidentally stay live when someone else holds the design.
  const [editable, setEditable] = useState(false)

  // -- Versioning: gather the user inputs into one ViewerConfig, persist it, and
  // apply a restored one. localStorage is the reload cache; ConfigVersions drives
  // the durable server-side timeline (named designs, history, releases).
  const config = useMemo<OrkConfig>(
    () => ({
      version: 1,
      cad: {
        version: 1,
        modelId,
        overrides: Object.fromEntries(overrides),
        outerFaces,
        finFaces,
        finCount,
        motor: motorSel,
        railLength,
        flight,
        hiddenKeys: [...hiddenKeys],
      },
      recovery,
      openrocket: orkDoc,
    }),
    [modelId, overrides, outerFaces, finFaces, finCount, motorSel, railLength, flight, recovery,
     hiddenKeys, orkDoc],
  )

  // Debounced: `config` changes on every keystroke and this serialises it all.
  useEffect(() => {
    const id = setTimeout(() => saveOrkConfig(config), 400)
    return () => clearTimeout(id)
  }, [config])

  // Stable, so ConfigVersions' mount/restore effects don't re-run every render.
  const handleRestore = useCallback((c: OrkConfig) => {
    // Defensive: a pre-merge blob (a flat ViewerConfig, or a bare recovery
    // UiConfig) has no `cad`/`recovery` key. reviveOrkConfig already defaults
    // those, but guard here too so a hand-loaded old file resets to defaults
    // rather than throwing on `c.cad.modelId`.
    const d = defaultOrkConfig()
    const cad = c?.cad ?? d.cad
    const recovery = c?.recovery ?? d.recovery
    setModelId(cad.modelId)
    setOverrides(new Map(Object.entries(cad.overrides)))
    setOuterFaces(cad.outerFaces)
    setFinFaces(cad.finFaces)
    setFinCount(cad.finCount)
    setMotorSel(cad.motor)
    setRailLength(cad.railLength)
    setFlightState(cad.flight)
    setHiddenKeys(new Set(cad.hiddenKeys))
    setRecovery(recovery)
    const openrocket = c?.openrocket ?? null
    setOrkDoc(openrocket)
    loadIntoOrk(openrocket)
    saveOrkConfig({ version: 1, cad, recovery, openrocket })
  }, [loadIntoOrk])

  // Effective mass per occurrence, sent to the backend so its CG matches exactly
  // what is on screen (material and typed-in overrides included). The backend is
  // the source of truth for the stability CG; this just feeds it the same edits.
  const massOverrides = useMemo(
    () => Object.fromEntries(parts.map((part) => [part.key, part.mass])),
    [parts],
  )

  const handleComputeStability = useCallback(async () => {
    if (!modelId) return
    setStabilityBusy(true)
    setStabilityError(null)
    setFaceEditMode(false) // leave edit mode so raw fin faces stop showing
    try {
      // Use the user's picked faces. If none yet, auto-detect body + fins and
      // keep them in state so what fed the result is highlighted too.
      let body = outerFaces
      let fins = finFaces
      if (body.length === 0) {
        body = (await fetchOuterSurface(modelId)).faces
        setOuterFaces(body)
      }
      if (fins.length === 0) {
        const guess = await fetchFins(modelId)
        fins = guess.faces
        setFinFaces(fins)
        setFinCount(guess.count)
        setFinPlanforms(guess.planforms)
      }
      const result = await computeStability(modelId, {
        outerFaces: body,
        finFaces: fins,
        overrides: massOverrides,
        motor: motorSel,
      })
      setStability(result)
      setFinCount(result.fins.count)
      setFinPlanforms(result.fins.planforms)
      computedOnce.current = true
    } catch (exc) {
      setStabilityError(String(exc))
    } finally {
      setStabilityBusy(false)
    }
  }, [modelId, massOverrides, outerFaces, finFaces, motorSel])

  // Recompute when the motor selection changes. Selecting a motor computes even
  // without a prior manual Compute -- handleComputeStability auto-detects the body
  // and fins when none are chosen, so the motor's effect on CG/margin shows up at
  // once. A ref holds the latest callback so this effect keys on motorSel alone
  // (not on face edits, which must not trigger a recompute).
  const computeRef = useRef(handleComputeStability)
  computeRef.current = handleComputeStability
  useEffect(() => {
    if (motorSel || computedOnce.current) void computeRef.current()
  }, [motorSel])

  const handleSelectMotor = useCallback((motor: MotorSummary, simfileId: string) => {
    setMotorSummary(motor)
    // Keep any reference face the user already picked when swapping the motor.
    setMotorSel((current) => ({
      motorId: motor.motorId,
      simfileId,
      aftOffset: current?.aftOffset ?? 0,
      refFace: current?.refFace ?? null,
      state: current?.state ?? 'launch',
    }))
  }, [])

  const handleClearMotor = useCallback(() => {
    setMotorSel(null)
    setMotorSummary(null)
    // Drop motor-face editing if it was on.
    setFaceEditMode((on) => (editTarget === 'motor' ? false : on))
  }, [editTarget])

  const handleSetMotorState = useCallback((state: 'launch' | 'burnout') => {
    setMotorSel((current) => (current ? { ...current, state } : current))
  }, [])

  const handleSetMotorOffset = useCallback((aftOffset: number) => {
    setMotorSel((current) => (current ? { ...current, aftOffset } : current))
  }, [])

  const handleSetMotorRefFace = useCallback((refFace: FaceRef | null) => {
    setMotorSel((current) => (current ? { ...current, refFace } : current))
  }, [])

  // Open the flight-profile popup and simulate, reusing the surfaces/overrides/motor that
  // fed the current stability result.
  const handleViewFlight = useCallback(async () => {
    if (!modelId || !motorSel) return
    setFlightOpen(true)
    setFlightBusy(true)
    setFlightError(null)
    setFlightResult(null)
    try {
      const result = await computeFlight(modelId, {
        outerFaces,
        finFaces,
        overrides: massOverrides,
        motor: motorSel,
        railLength,
      })
      setFlightResult(result)
    } catch (exc) {
      setFlightError(String(exc))
    } finally {
      setFlightBusy(false)
    }
  }, [modelId, motorSel, outerFaces, finFaces, massOverrides, railLength])

  // Export the design to OpenRocket: the same selection the stability result came
  // from, plus the shared environment, rail and recovery devices. Reads the design,
  // so it stays live without the checkout.
  const [exportBusy, setExportBusy] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)
  const handleExportOrk = useCallback(async () => {
    if (!modelId) return
    setExportBusy(true)
    setExportError(null)
    try {
      // The same body the server builds from a saved design (lib/designRequests).
      await exportOrk(
        modelId,
        orkRequest({ outerFaces, finFaces, finCount, motor: motorSel, railLength, flight }, recovery, massOverrides),
      )
    } catch (exc) {
      setExportError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setExportBusy(false)
    }
  }, [modelId, outerFaces, finFaces, finCount, massOverrides, motorSel, railLength, flight, recovery])

  // "Load CAD into OpenRocket tab": the same .ork Export .ork downloads, imported
  // into the workbench (replacing its document), so a comparison starts from the CAD.
  const handleLoadCadIntoOrk = useCallback(async () => {
    if (!modelId) return
    setOrkLoadBusy(true)
    setOrkLoadError(null)
    try {
      const document = await cadAsOrkDocument(
        modelId,
        orkRequest({ outerFaces, finFaces, finCount, motor: motorSel, railLength, flight }, recovery, massOverrides),
      )
      setOrkDoc(document)
      // Undoable in the workbench: Load CAD used to wipe the rocket beyond recall.
      loadIntoOrk(document, 'Load CAD')
    } catch (exc) {
      setOrkLoadError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setOrkLoadBusy(false)
    }
  }, [modelId, outerFaces, finFaces, finCount, massOverrides, motorSel, railLength, flight, recovery, loadIntoOrk])

  const [motorFileError, setMotorFileError] = useState<string | null>(null)
  const handleDownloadMotorFile = useCallback(async () => {
    if (!motorSel) return
    setMotorFileError(null)
    try {
      await downloadMotorFile(motorSel.motorId, motorSel.simfileId)
    } catch (exc) {
      setMotorFileError(exc instanceof Error ? exc.message : String(exc))
    }
  }, [motorSel])

  // Open the motor-curves popup and fetch the selected motor's raw datafile.
  const handleViewMotorCurves = useCallback(async () => {
    if (!motorSel) return
    setCurvesOpen(true)
    setCurvesBusy(true)
    setCurvesError(null)
    setCurvesDetail(null)
    try {
      setCurvesDetail(await fetchMotor(motorSel.motorId))
    } catch (exc) {
      setCurvesError(String(exc))
    } finally {
      setCurvesBusy(false)
    }
  }, [motorSel])

  const handleAutoDetect = useCallback(async () => {
    if (!modelId) return
    setAutoBusy(true)
    setStabilityError(null)
    setFaceEditMode(false)
    try {
      const [surface, fins] = await Promise.all([fetchOuterSurface(modelId), fetchFins(modelId)])
      setOuterFaces(surface.faces)
      setFinFaces(fins.faces)
      setFinCount(fins.count)
      setFinPlanforms(fins.planforms)
    } catch (exc) {
      setStabilityError(String(exc))
    } finally {
      setAutoBusy(false)
    }
  }, [modelId])

  const handleToggleFaceEdit = useCallback(
    (target: 'body' | 'fin' | 'motor') => {
      setEditTarget(target)
      setFaceEditMode((on) => {
        // Toggle off only if re-clicking the active target; switching target
        // stays in edit mode. Seed the body/fin sets from auto-detect the first
        // time in; the motor reference face needs no seed.
        if (target !== 'motor' && outerFaces.length === 0 && finFaces.length === 0)
          void handleAutoDetect()
        return !(on && editTarget === target)
      })
    },
    [outerFaces.length, finFaces.length, editTarget, handleAutoDetect],
  )

  const handleFaceToggle = useCallback(
    (target: 'body' | 'fin' | 'motor', occurrenceKey: string, faceId: string) => {
      // The motor reference is a single face: clicking sets it, clicking the same
      // one again clears it. (The backend rejects a face not normal to the axis.)
      if (target === 'motor') {
        setMotorSel((current) => {
          if (!current) return current
          const same = current.refFace?.key === occurrenceKey && current.refFace?.faceId === faceId
          return { ...current, refFace: same ? null : { key: occurrenceKey, faceId } }
        })
        return
      }
      const setter = target === 'fin' ? setFinFaces : setOuterFaces
      setter((current) => {
        const idx = current.findIndex((f) => f.key === occurrenceKey && f.faceId === faceId)
        if (idx >= 0) return current.filter((_, i) => i !== idx)
        return [...current, { key: occurrenceKey, faceId }]
      })
    },
    [],
  )

  const handleOverrideChange = useCallback((key: string, override: PartOverride | null) => {
    setOverrides((current) => {
      const next = new Map(current)
      if (override) next.set(key, override)
      else next.delete(key)
      return next
    })
  }, [])

  const handleToggle = useCallback((keys: string[], visible: boolean) => {
    setHiddenKeys((current) => {
      const next = new Set(current)
      for (const key of keys) {
        if (visible) next.delete(key)
        else next.add(key)
      }
      return next
    })
  }, [])

  const selectedSet = useMemo(() => new Set(selectedKeys), [selectedKeys])

  // A click in the 3D view replaces the selection rather than adding to it;
  // multi-select is a parts-list gesture.
  const handleSceneSelect = useCallback((key: string | null) => {
    setSelectedKeys(key ? [key] : [])
  }, [])

  const selectedParts = useMemo(
    () => parts.filter((part) => selectedSet.has(part.key)),
    [parts, selectedSet],
  )

  // No model (or it failed to load): said in the CAD tab's body rather than over the
  // whole app, so the tabs that need no CAD model -- OpenRocket above all -- stay
  // reachable on a fresh install.
  const noModelNotice = error && !manifest ? (
      <div className="flex flex-1 items-center justify-center p-8 text-[var(--color-text-secondary)]">
        <div className="max-w-xl rounded border border-[var(--color-border)] bg-[var(--color-bg-secondary)] p-6">
          <h1 className="mb-2 text-lg font-semibold text-[var(--color-text-primary)]">Nothing to show</h1>
          <p className="text-sm whitespace-pre-wrap">{error}</p>
          {/* The header's picker follows the checkout, and a fresh install has no
              design to hold yet -- so it is repeated here, live, otherwise there
              would be no way to build a first model without going back to the CLI. */}
          <div className="mt-4">
            <ModelPicker
              models={models}
              modelId={modelId}
              onSelectModel={setModelId}
              onBuilt={handleBuilt}
            />
          </div>
        </div>
      </div>
  ) : null

  // A model whose stability result predates a mass edit: the comparison says so.
  const stabilityStale =
    stability != null && liveStability != null && Math.abs(liveStability.cgFromNose - stability.cg.fromNose) > 1e-9

  // Only take over the screen while a *selected* model's manifest is loading. With
  // no model (e.g. a fresh/blank design) we still render the header + design bar so
  // the user can pick a model or switch designs -- the body shows a prompt instead.
  if (modelId && !manifest && !error) {
    return (
      <div className="flex h-screen items-center justify-center bg-[var(--color-bg-primary)] text-[var(--color-text-muted)]">
        Loading…
      </div>
    )
  }

  return (
    <div className="flex h-screen flex-col bg-[var(--color-bg-primary)] text-[var(--color-text-primary)]">
      <header className="flex flex-col border-b border-[var(--color-border)]">
        <div className="flex flex-wrap items-center gap-3 px-4 py-4 sm:px-6 lg:px-8">
        {/* STAR wordmark, then a divider, then the app title -- mirrors the
            recovery calculator's header. */}
        <img src={starWordmark} alt="STAR" className="h-14 w-auto" />
        <div className="h-9 w-px bg-[var(--color-bg-secondary)]" />
        {/* Fixed title. What is loaded is the picker's job to say, and it
            already does -- naming it twice just made the header noisy. */}
        <h1 className="text-xl font-bold">STAR OpenRocket</h1>

        <nav className="flex items-center gap-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-secondary)]/60 p-1 text-sm">
          {TABS.map((tab) => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded px-2.5 py-1 font-medium ${activeTab === tab.id ? 'bg-[var(--color-accent)] text-white' : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)]'}`}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        {/* Which model the design points at is a design field, so the header
            picker follows the checkout. The copy on the no-model error screen
            above deliberately does not: it is the only way to build a first
            model on a fresh install, where there is no design to hold yet. */}
        <ModelPicker
          models={models}
          modelId={modelId}
          onSelectModel={setModelId}
          onBuilt={handleBuilt}
          disabled={!editable}
        />

        {/* Export to OpenRocket, far right: it reads the whole design (CAD, motor,
            recovery, environment), so it lives with the design rather than in
            one tab's panel. Live without the checkout -- it only reads. */}
        <div className="ml-auto flex items-center gap-2">
          {exportError && (
            <span className="max-w-xs truncate text-xs text-rose-400" title={exportError}>
              {exportError}
            </span>
          )}
          <button
            type="button"
            onClick={handleExportOrk}
            disabled={!modelId || exportBusy}
            title="Download an OpenRocket .ork: airframe, fins, CG, motor, parachutes and launch conditions"
            className="rounded bg-[var(--color-accent)] px-3 py-1.5 text-sm font-medium text-white hover:bg-[var(--color-accent-hover)] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {exportBusy ? 'Exporting…' : 'Export .ork'}
          </button>
        </div>

        </div>

        {/* Versioned designs, as a full-width strip at the bottom of the header. */}
        <div className="border-t border-[var(--color-border)] px-4 py-1.5 sm:px-6 lg:px-8">
          <ConfigVersions config={config} onRestore={handleRestore}
            onEditableChange={setEditable} inline />
        </div>
      </header>

      {activeTab === 'units' ? (
        <div className="min-h-0 flex-1 overflow-y-auto bg-[var(--color-bg-primary)]">
          <div className="mx-auto max-w-[1800px] px-4 py-6 sm:px-6 lg:px-8">
            <UnitsPanel />
          </div>
        </div>
      ) : activeTab === 'openrocket' ? null /* the workbench below, kept mounted */ : activeTab === 'orkvscad' ? (
        <ReadOnlyProvider readOnly={!editable}>
          <OrkVsCadTab
            modelId={manifest ? modelId : null}
            stability={stability}
            stabilityStale={stabilityStale}
            stabilityBusy={stabilityBusy}
            stabilityError={stabilityError}
            onComputeStability={handleComputeStability}
            ork={orkState}
            onLoadCadIntoOrk={handleLoadCadIntoOrk}
            loadBusy={orkLoadBusy}
            loadError={orkLoadError}
          />
        </ReadOnlyProvider>
      ) : (
        <ReadOnlyProvider readOnly={!editable}>
        {activeTab === 'environment' ? (
        <EnvironmentTab recovery={recovery} onChange={setRecovery} />
      ) : activeTab === 'fullflight' ? (
        <FullFlightTab result={flightDynResult} recovery={recovery} design={designSource} />
      ) : activeTab === 'recovery' ? (
        <RecoveryTab ui={recovery} onChange={setRecovery} design={designSource} />
      ) : activeTab === 'flight' ? (
        <FlightDynamicsTab
          modelId={modelId}
          motorSel={motorSel}
          outerFaces={outerFaces}
          finFaces={finFaces}
          nFins={finCount}
          railLength={railLength}
          overrides={massOverrides}
          flight={flight}
          onFlightChange={setFlight}
          recovery={recovery}
          result={flightDynResult}
          onResult={setFlightDynResult}
        />
      ) : noModelNotice ? (
        noModelNotice
      ) : !manifest || !modelId ? (
        <div className="flex flex-1 items-center justify-center p-8 text-center text-[var(--color-text-muted)]">
          Select or build a model in the header to begin — this design has no model yet.
        </div>
      ) : (
        <>
      <MaterialWarning parts={parts} />

      <div className="flex min-h-0 flex-1">
        <ResizableSidebar side="left" defaultWidth={340} storageKey="star-openrocket:left-width">
          <PartList
            parts={parts}
            visibleKeys={visibleKeys}
            selectedKeys={selectedSet}
            overriddenKeys={overriddenKeys}
            onToggle={handleToggle}
            onSelect={setSelectedKeys}
            onHover={setHoveredKeys}
          />
        </ResizableSidebar>

        <main className="relative min-w-0 flex-1">
          <Scene
            modelUrl={glbUrl(modelId)}
            manifest={manifest}
            visibleKeys={visibleKeys}
            selectedKeys={selectedSet}
            overriddenKeys={overriddenKeys}
            hoveredKeys={hoveredKeys}
            onSelect={handleSceneSelect}
            onHover={setHoveredKeys}
            centroid={markerCentroid}
            showAssemblyCentroid={showAssemblyCentroid}
            opacity={opacity}
            copPosition={stability?.cp.world ?? null}
            finPlanforms={faceEditMode && editTarget === 'fin' ? [] : finPlanforms}
            faceEditMode={faceEditMode}
            editTarget={editTarget}
            outerFaces={outerFaces}
            finFaces={finFaces}
            onFaceToggle={handleFaceToggle}
            isolateOuterFaces={isolateOuterFaces}
            motor={stability?.motor ?? null}
            motorRefFace={motorSel?.refFace ?? null}
          />

          <div className="pointer-events-none absolute bottom-3 right-4 text-right text-xs text-[var(--color-text-muted)]">
            <div>
              Onshape total {q(manifest.totals.assemblyMass, 'mass')} · CM z{' '}
              {q(manifest.totals.assemblyCentroid[2], 'length')}
            </div>
          </div>
        </main>

        <ResizableSidebar side="right" defaultWidth={440} storageKey="star-openrocket:right-width">
          <InspectorPanel
            // Properties tab
            selected={selectedParts}
            visibleKeys={visibleKeys}
            overrides={overrides}
            onOverrideChange={handleOverrideChange}
            // Auto-switch to Properties on a new part selection (unless pinned).
            primarySelectedKey={selectedKeys.at(-1) ?? null}
            // Analysis tab: centre of mass + stability
            cm={cm}
            partCount={parts.length}
            cmAnalysis={cmAnalysis}
            result={stability}
            liveMargin={liveStability?.margin ?? null}
            liveCgFromNose={liveStability?.cgFromNose ?? null}
            busy={stabilityBusy}
            error={stabilityError}
            onCompute={handleComputeStability}
            faceEditMode={faceEditMode}
            editTarget={editTarget}
            onToggleEditMode={handleToggleFaceEdit}
            onAutoDetect={handleAutoDetect}
            outerFaceCount={outerFaces.length}
            finFaceCount={finFaces.length}
            finCount={finCount}
            autoBusy={autoBusy}
            isolate={isolateOuterFaces}
            onToggleIsolate={() => setIsolateOuterFaces((on) => !on)}
            motorSel={motorSel}
            motorSummary={motorSummary}
            onSelectMotor={handleSelectMotor}
            onCompare={() => setCompareOpen(true)}
            onClearMotor={handleClearMotor}
            onSetMotorState={handleSetMotorState}
            onSetMotorOffset={handleSetMotorOffset}
            onSetMotorRefFace={handleSetMotorRefFace}
            motorFaceEdit={faceEditMode && editTarget === 'motor'}
            onToggleMotorFaceEdit={() => handleToggleFaceEdit('motor')}
            onViewFlight={handleViewFlight}
            railLength={railLength}
            onSetRailLength={setRailLength}
            opacity={opacity}
            onOpacityChange={setOpacity}
            showAssemblyCentroid={showAssemblyCentroid}
            onShowAssemblyCentroidChange={setShowAssemblyCentroid}
            onViewMotorCurves={handleViewMotorCurves}
            onDownloadMotorFile={handleDownloadMotorFile}
            motorFileError={motorFileError}
          />
        </ResizableSidebar>
      </div>
        </>
      )}
        </ReadOnlyProvider>
      )}

      {/* The OpenRocket tab. Its document is the design's `openrocket`, so it follows
          the checkout like every other tab: read-only without it, and the workbench
          refuses edits as well as greying the controls. Its own localStorage
          autosave is off -- the design is where the document lives. Its OpenRocket
          light look is scoped to its own root (.orw). */}
      {orkMounted && (
        <div
          className="relative min-h-0 flex-1"
          style={{ display: activeTab === 'openrocket' ? undefined : 'none' }}
          data-testid="openrocket-tab"
        >
          <div className="absolute inset-0">
            <OpenRocketWorkbench
              apiBase={ORK_API}
              allowMock={false}
              active={activeTab === 'openrocket'}
              onState={setOrkState}
              load={orkLoad}
              readOnly={!editable}
              autosave={false}
              onDocumentChange={setOrkDoc}
            />
          </div>
        </div>
      )}

      {flightOpen && (
        <FlightProfileModal
          result={flightResult}
          busy={flightBusy}
          error={flightError}
          onClose={() => setFlightOpen(false)}
        />
      )}

      {compareOpen && modelId && (
        <CompareModal
          models={models}
          current={{
            modelId,
            // Empty selections mean "auto-detect" for the body; for fins only an
            // omitted list does ([] would mean "no fins").
            outerFaces,
            finFaces: finFaces.length ? finFaces : undefined,
            overrides: massOverrides,
            motor: motorSel,
          }}
          onClose={() => setCompareOpen(false)}
        />
      )}
      {curvesOpen && (
        <MotorCurvesModal
          detail={curvesDetail}
          simfileId={motorSel?.simfileId ?? null}
          busy={curvesBusy}
          error={curvesError}
          onClose={() => setCurvesOpen(false)}
        />
      )}
    </div>
  )
}
