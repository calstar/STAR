/**
 * ViewerConfig — the user inputs that make up one saved "design".
 *
 * A design is a named analysis carrying its own model reference (mirrors the
 * recovery calculator's designs). Everything a session sets that should survive a
 * reload and be versionable lives here: the loaded model, per-part mass/material
 * overrides, the body/fin face selections, the motor and its placement, the rail
 * length, and the Flight Dynamics launch params. Derived results are not stored —
 * they are recomputed from these.
 *
 * Deliberately out: part *visibility* (view state, and an empty set reads as
 * "all hidden"); the axis (auto-detected, not a user input).
 */

import type { FaceRef, MotorSelection, PartOverride } from '../types'

export const DRAG_MODELS = ['buildup', 'openrocket-24.12', 'stub'] as const
export type DragModel = (typeof DRAG_MODELS)[number]
/** OpenRocket's ExternalComponent.Finish names, roughest first, with its roughness. */
export const FINISHES = [
  ['rough', 'Rough (500 µm)'],
  ['roughunfinished', 'Rough unfinished (250 µm)'],
  ['unfinished', 'Unfinished (150 µm)'],
  ['normal', 'Regular paint (60 µm)'],
  ['smooth', 'Smooth paint (20 µm)'],
  ['optimum', 'Optimum paint (5 µm)'],
  ['polished', 'Polished (2 µm)'],
  ['finishpolished', 'Finished polished (0.5 µm)'],
  ['mirror', 'Mirror (0 µm)'],
] as const
export type Finish = (typeof FINISHES)[number][0]

export interface FlightParams {
  /** Rail angle from horizontal (deg); 90 = vertical. */
  inclination: number
  /** Rail heading from north (deg). */
  heading: number
  /** Which CP model the stability overlay shows. */
  cpModel: 'ours' | 'rocketpy' | 'both'
  /** The drag model the 6-DOF flies (backend/onshape/aero/drag.py DRAG_MODELS). */
  dragModel: DragModel
  /** The CAD's surface finish, an OpenRocket finish name (drag_geometry.FINISHES).
   *  An imported .ork brings its own per piece and ignores this. */
  finish: Finish
  // Which series are ticked on the compare plots used to live here. They are a
  // viewing preference, not physics, so they now sit in localStorage per
  // browser -- see lib/uiPrefs.ts. On the design they travelled in the save
  // file to whoever you shared with, and ticking a box marked the design dirty.
}

export interface ViewerConfig {
  /** Bumped only on a breaking shape change so an old blob is ignored, not crashed on. */
  version: 1
  modelId: string | null
  /** Occurrence key → override (material / typed-in mass). Map serialised to an object. */
  overrides: Record<string, PartOverride>
  outerFaces: FaceRef[]
  finFaces: FaceRef[]
  finCount: number
  motor: MotorSelection | null
  railLength: number
  flight: FlightParams
  /**
   * Occurrence keys the user has hidden. Hidden parts are excluded from the
   * centre of mass, so this is design state, not a viewing preference: two
   * people opening the same design have to read the same CM.
   *
   * Hidden rather than visible, so the default (nothing hidden) is the empty
   * list, a part added to the model later shows up rather than vanishing, and
   * a key belonging to some other model is inert instead of hiding everything.
   */
  hiddenKeys: string[]
}

export function defaultFlightParams(): FlightParams {
  return {
    inclination: 85, heading: 0, cpModel: 'both', dragModel: 'buildup', finish: 'smooth',
  }
}

export function defaultViewerConfig(): ViewerConfig {
  return {
    version: 1,
    modelId: null,
    overrides: {},
    outerFaces: [],
    finFaces: [],
    finCount: 0,
    motor: null,
    railLength: 1.0,
    hiddenKeys: [],
    flight: defaultFlightParams(),
  }
}

// -- Unified design --------------------------------------------------------
//
// One saved design spans the whole app: the CAD/stability/ascent inputs
// (`cad`) and the recovery calculator inputs (`recovery`). Both slices survive
// a reload and are versioned together by the single header design bar.

import type { UiConfig } from '../recovery/types/schema'
import { defaultUiConfig } from '../recovery/lib/serialise'
import type { RocketDocument } from '@openrocket-web'

export interface OrkConfig {
  version: 1
  cad: ViewerConfig
  recovery: UiConfig
  /**
   * The OpenRocket tab's document (openrocket-web's RocketDocument). Part of the
   * design, so it is versioned with it, follows the design picker, and -- like
   * everything else here -- only the checkout holder can change it. Null for a
   * design whose OpenRocket tab has never been edited; the tab opens a new,
   * empty rocket for it.
   */
  openrocket: RocketDocument | null
}

export function defaultOrkConfig(): OrkConfig {
  return { version: 1, cad: defaultViewerConfig(), recovery: defaultUiConfig(), openrocket: null }
}
