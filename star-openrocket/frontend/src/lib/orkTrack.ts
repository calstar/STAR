/**
 * Which of the OpenRocket tab's documents belong to the open design.
 *
 * The workbench starts on a document of its own (its browser autosave, or
 * OpenRocket's example), and it keeps showing the last rocket when a design
 * without one is opened. Neither may be saved into the design by accident. So a
 * document the app hands over (`loaded`: the design's own rocket, or the CAD
 * imported by "Load CAD into OpenRocket") becomes the design's once the workbench
 * shows it, and after that every edit does. What it shows before that, or after a
 * design without a rocket opens, is not taken until it changes.
 *
 * The workbench reports the same document again whenever its analysis lands, so
 * "changes" is by identity: an edit is a new document object.
 */
import type { RocketDocument } from '@openrocket-web'

export interface OrkTrack {
  /** A handed-over document (as JSON) the workbench has not shown yet. */
  expect: string | null
  /** The document on screen that is not the design's. */
  notOurs: RocketDocument | null
  /** The last document the workbench reported. */
  shown: RocketDocument | null
}

export const startTrack = (designRocket: RocketDocument | null): OrkTrack => ({
  expect: designRocket ? JSON.stringify(designRocket) : null,
  notOurs: null,
  shown: null,
})

/** The app is handing `doc` to the workbench. */
export const loaded = (t: OrkTrack, doc: RocketDocument): OrkTrack => ({ ...t, expect: JSON.stringify(doc) })

/** A design without a rocket opened: what the tab shows now is not its. */
export const openedWithout = (t: OrkTrack): OrkTrack => ({ ...t, expect: null, notOurs: t.shown })

/** The workbench reports `doc`. `take` says whether it is the design's rocket now. */
export function shown(t: OrkTrack, doc: RocketDocument): { track: OrkTrack; take: boolean } {
  const first = t.shown === null
  const next = { ...t, shown: doc }
  if (t.expect !== null) {
    if (JSON.stringify(doc) !== t.expect) return { track: first ? { ...next, notOurs: doc } : next, take: false }
    return { track: { ...next, expect: null, notOurs: null }, take: true }
  }
  if (first) return { track: { ...next, notOurs: doc }, take: false }
  if (doc === t.notOurs) return { track: next, take: false }
  return { track: { ...next, notOurs: null }, take: true }
}
