/**
 * Source audit of the workbench's controls against read-only mode -- the
 * complement of readOnly.test.tsx, which renders what it can reach but not the
 * dialogs that open on a click (motor chooser, rename, ignition, preferences...).
 *
 * Two rules, mechanical on purpose:
 *
 * 1. A raw <button>/<input>/<select>/<textarea> carries `disabled` that consults
 *    the read-only state (`readOnly`, or a `disabled` from useDisabled/useGated),
 *    or is permanently disabled (bare `disabled`), or is listed in VIEW_ONLY.
 * 2. A swing primitive marked `view` (live while read-only) is listed in
 *    VIEW_ONLY too. `view` is the escape hatch, so every use of it is a decision
 *    on the record, with a reason.
 *
 * The same shape as star-openrocket's lib/gating.test.ts, which audits the rest
 * of the app.
 */
import { describe, expect, it } from 'vitest'

/** file:marker -> why it may stay live without the checkout. */
const VIEW_ONLY: Record<string, string> = {
  'RocketPanel.tsx:aria-label="Zoom"': 'figure zoom',
  'RocketPanel.tsx:aria-label="Rotation"': "the figure's roll angle; a view condition",
  'RocketPanel.tsx:className="orw-btn" title={title}': 'IconBtn: zoom in/out',
  'RocketPanel.tsx:value="side"': 'View Type; side view is the only choice',
  'RocketPanel.tsx:label="Show CG/CP"': 'figure markers',
  'RocketPanel.tsx:label="Show warnings"': 'figure warnings',
  'RocketPanel.tsx:value={conditions.mach}': 'analysis Mach, not stored in the document',
  'RocketPanel.tsx:value={(conditions.aoaDeg': 'analysis angle of attack, not stored in the document',
  'ComponentConfigDialog.tsx:onClick={onClose}': 'OK / Close the dialog',
  'ComponentConfigDialog.tsx:onClick={onCancel}': 'Cancel; only rendered when editable',
  'OpenRocketWorkbench.tsx:setAttempt': 'retry connecting to the API',
  'OpenRocketWorkbench.tsx:icons/edit-edit.png': 'Edit opens the dialog to read; its fields are disabled',
  'OpenRocketWorkbench.tsx:units.setPrefs(METRIC)': 'units are a per-browser preference',
  'OpenRocketWorkbench.tsx:units.setPrefs(IMPERIAL)': 'units are a per-browser preference',
  'OpenRocketWorkbench.tsx:units.prefs.length': 'units are a per-browser preference',
  'OpenRocketWorkbench.tsx:units.prefs.mass': 'units are a per-browser preference',
  'OpenRocketWorkbench.tsx:setDialog(null)': 'closes Preferences / About',
  'OpenRocketWorkbench.tsx:setAsk(null)': 'cancels the insert-position question',
  'MotorsTab.tsx:onClick={onCancel}': 'Cancel in the motor-tab dialogs',
}

const files = {
  ...import.meta.glob('../components/**/*.tsx', { eager: true, query: '?raw', import: 'default' }),
  ...import.meta.glob('./*.tsx', { eager: true, query: '?raw', import: 'default' }),
} as Record<string, string>

/** Full opening tags (an arrow function's `>` inside braces does not end one). */
function openingTags(src: string, tag: string): string[] {
  const out: string[] = []
  const re = new RegExp(`<${tag}\\b`, 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(src))) {
    let depth = 0
    for (let i = m.index; i < src.length; i++) {
      const c = src[i]
      if (c === '{') depth++
      else if (c === '}') depth--
      else if (c === '>' && depth === 0) {
        out.push(src.slice(m.index, i))
        break
      }
    }
  }
  return out
}

const excused = (name: string, open: string) =>
  Object.keys(VIEW_ONLY).some((k) => {
    const [file, ...rest] = k.split(':')
    return name === file && open.includes(rest.join(':'))
  })

const nameOf = (path: string) => path.split('/').pop() as string
const audited = Object.entries(files).filter(([p]) => !p.endsWith('.test.tsx'))

describe('workbench checkout gating (source)', () => {
  it('audits the components and the workbench', () => {
    const names = audited.map(([p]) => nameOf(p))
    for (const f of ['OpenRocketWorkbench.tsx', 'MotorsTab.tsx', 'ComponentConfigDialog.tsx', 'panels.tsx', 'swing.tsx']) {
      expect(names).toContain(f)
    }
  })

  it('leaves no ungated raw control', () => {
    const offenders: string[] = []
    for (const [path, src] of audited) {
      const name = nameOf(path)
      for (const tag of ['button', 'input', 'select', 'textarea']) {
        for (const open of openingTags(src, tag)) {
          if (/\sdisabled(\s|$)/.test(open)) continue // permanently disabled
          const expr = /disabled=\{([^}]*)\}/.exec(open)?.[1]
          if (expr && /readOnly|\bdisabled\b/.test(expr)) continue
          if (excused(name, open)) continue
          offenders.push(`${name}: ${open.replace(/\s+/g, ' ').slice(0, 90)}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })

  it('puts every `view` escape on the record', () => {
    const offenders: string[] = []
    for (const [path, src] of audited) {
      const name = nameOf(path)
      for (const tag of ['Btn', 'Check', 'Radio', 'Combo', 'Spinner']) {
        for (const open of openingTags(src, tag)) {
          if (!/\sview(\s|$)/.test(open)) continue
          if (!excused(name, open)) offenders.push(`${name}: ${open.replace(/\s+/g, ' ').slice(0, 90)}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })

  it('keeps the exception list honest', () => {
    const unused = Object.keys(VIEW_ONLY).filter((k) => {
      const [file, ...rest] = k.split(':')
      return !audited.some(([p, src]) => nameOf(p) === file && src.includes(rest.join(':')))
    })
    expect(unused).toEqual([])
  })
})
