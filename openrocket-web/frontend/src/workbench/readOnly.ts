/**
 * Read-only mode for the workbench.
 *
 * Hosted in star-openrocket, the workbench's document is part of the design, and
 * a design is editable only while you hold its checkout. The host says so by
 * passing `readOnly` (or by wrapping the workbench in stardesign-ui's
 * ReadOnlyProvider; the prop wins when given). Two layers enforce it:
 *
 * 1. The document itself. `guardHistory` turns every mutation of the open
 *    document into a no-op, so no control -- one gated here, one added later and
 *    forgotten, a keyboard shortcut -- can change it. This is the guarantee.
 * 2. The controls. The swing primitives (Btn, Check, Radio, Combo, Spinner)
 *    disable themselves through `useGated` unless they say `view` -- a control
 *    that changes what you look at (zoom, Mach, units) rather than the design.
 *    Gated is the default, so a new control cannot quietly stay live. Raw
 *    <button>/<input>/<select>/<textarea> consult `useDisabled` themselves;
 *    src/workbench/gating.test.ts audits that every one of them does.
 *
 * Layer 2 is what the user sees; layer 1 is what makes it true.
 */
import { useReadOnly } from '@stardesign-ui'
import type { DocState } from './hooks'

/**
 * `disabled` for a workbench control: its own `disabled`, or read-only mode
 * unless the control is `view` (changes only what is shown, never the document).
 */
export function useGated(own: boolean | undefined, view: boolean | undefined): boolean {
  const readOnly = useReadOnly()
  return !!own || (readOnly && !view)
}

/**
 * The document history as a read-only user may drive it: every mutation is a
 * no-op. `seal` stays (it only closes an undo group). The host's own loads go
 * through the unguarded `replace` -- a design restored from the server is not an
 * edit by whoever is looking at it.
 */
export function guardHistory(d: DocState, readOnly: boolean): DocState {
  if (!readOnly) return d
  const nothing = () => {}
  return { ...d, apply: nothing, replace: nothing, undo: nothing, redo: nothing }
}
