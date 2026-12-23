/**
 * Read-only mode, rendered: the workbench, the Motors & Configuration tab and
 * every tab of every component's dialog, as React actually renders them, with
 * the design not checked out. Every control that is still enabled must be on
 * the short list of view-only ones below.
 *
 * Hosted in star-openrocket the workbench's document is part of the design, and
 * a design is editable only by whoever holds its checkout. The OpenRocket tab
 * shipped without that: everything in it stayed live for anyone. This is the
 * check that would have caught it, run against rendered output rather than
 * source, so a control is judged by what it does on screen.
 *
 * Each case is also rendered editable, and must then have controls live -- a
 * render that came out empty (or all-disabled for some other reason) would
 * otherwise pass vacuously.
 */
import { renderToStaticMarkup } from 'react-dom/server'
import type { ReactElement } from 'react'
import { describe, expect, it } from 'vitest'
import { ReadOnlyProvider } from '@stardesign-ui'
import { mockApi } from '../api/mock'
import { defaultComponent } from '../api/mockDefaults'
import { MATERIALS } from '../api/mockDefaults'
import { ID, SIMPLE_ROCKET } from '../api/fixture'
import type { Component, ComponentType, RocketDocument } from '../types'
import { insertChild } from '../lib/tree'
import { ComponentConfigDialog, tabsFor } from '../components/edit/ComponentConfigDialog'
import { MotorsTab } from '../components/MotorsTab'
import { UnitsProvider } from './units'
import { Workbench } from './OpenRocketWorkbench'
import { guardHistory } from './readOnly'
import type { DocState } from './hooks'

interface Control {
  tag: string
  name: string
  disabled: boolean
}

const decode = (s: string) =>
  s.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')

/** Every button/input/select/textarea in the markup, named as a person would find it. */
function controls(html: string): Control[] {
  const out: Control[] = []
  const re = /<(button|input|select|textarea)\b([^>]*)>/g
  let m: RegExpExecArray | null
  while ((m = re.exec(html))) {
    const [, tag, attrs] = m
    const attr = (k: string) => new RegExp(`\\s${k}="([^"]*)"`).exec(attrs)?.[1]
    let name = attr('aria-label') ?? attr('title') ?? attr('data-testid') ?? attr('type') ?? ''
    if (tag === 'button') {
      const end = html.indexOf('</button>', re.lastIndex)
      const text = html.slice(re.lastIndex, end).replace(/<[^>]*>/g, '').trim()
      if (text) name = text
    }
    out.push({ tag, name: decode(name), disabled: /\sdisabled(=""|\s|$)/.test(attrs) })
  }
  return out
}

const live = (html: string) =>
  controls(html)
    .filter((c) => !c.disabled)
    .map((c) => `${c.tag}:${c.name}`)
    .sort()

function render(el: ReactElement, readOnly: boolean): string {
  return renderToStaticMarkup(
    <ReadOnlyProvider readOnly={readOnly}>
      <UnitsProvider>{el}</UnitsProvider>
    </ReadOnlyProvider>,
  )
}

const noop = () => {}

/**
 * What stays live without the checkout, and why each is safe. Anything enabled
 * that is not here fails the test -- add it only if it cannot change the document.
 */
const WORKBENCH_VIEW_ONLY = [
  'button:Edit', // opens the component dialog to read; its fields are disabled
  'button:Zoom in',
  'button:Zoom out',
  'select:Zoom',
  'select:Side view only in this milestone', // View Type, only one choice
  'input:Show CG/CP',
  'input:Show warnings',
  'input:Mach', // the analysis conditions are the viewer's, not the document's
  'input:Mach slider',
  'input:Angle of attack',
  'input:Rotation', // the figure's roll
].sort()

function workbench() {
  return <Workbench api={mockApi} initial={SIMPLE_ROCKET} active onState={noop} load={null} autosave={false} />
}

describe('read-only workbench (rendered)', () => {
  it('leaves only view controls live', () => {
    expect(live(render(workbench(), true))).toEqual(WORKBENCH_VIEW_ONLY)
  })

  it('is fully live when editable', () => {
    const on = live(render(workbench(), false))
    // Add buttons, Move, Duplicate, the configuration selector (the only stage cannot be deleted)
    expect(on.length).toBeGreaterThan(WORKBENCH_VIEW_ONLY.length + 4)
    expect(on).toContain('select:Flight configuration')
    expect(on).toContain('button:Duplicate')
    expect(on).toContain('button:Body Tube')
  })
})

describe('read-only Motors & Configuration (rendered)', () => {
  const tab = () => (
    <MotorsTab api={mockApi} doc={SIMPLE_ROCKET} apply={noop} onParams={noop} analysisInner={() => 0.009} />
  )

  it('has nothing live', () => {
    expect(live(render(tab(), true))).toEqual([])
  })

  it('is live when editable', () => {
    expect(live(render(tab(), false))).toContain('button:New Configuration')
  })
})

/** Every component type, placed in the simple rocket so the dialog has a parent to read. */
function placed(type: ComponentType): { c: Component; doc: RocketDocument } {
  if (type === 'rocket') return { c: SIMPLE_ROCKET.rocket, doc: SIMPLE_ROCKET }
  if (type === 'stage') return { c: SIMPLE_ROCKET.rocket.children[0], doc: SIMPLE_ROCKET }
  const c = { ...defaultComponent(type), id: `test-${type}` }
  return { c, doc: { ...SIMPLE_ROCKET, rocket: insertChild(SIMPLE_ROCKET.rocket, ID.body, c, null) } }
}

const TYPES: ComponentType[] = [
  'rocket', 'stage', 'parallelstage', 'podset', 'nosecone', 'bodytube', 'transition',
  'trapezoidfinset', 'ellipticalfinset', 'freeformfinset', 'tubefinset', 'launchlug', 'railbutton',
  'innertube', 'tubecoupler', 'centeringring', 'bulkhead', 'engineblock', 'masscomponent',
  'shockcord', 'parachute', 'streamer',
]

describe('read-only component dialog (rendered), every type and tab', () => {
  const cases = TYPES.flatMap((type) => {
    const { c, doc } = placed(type)
    return tabsFor(c).map((t) => ({ type, tab: t.id, c, doc }))
  })

  const dialog = (c: Component, doc: RocketDocument, tab: string) => (
    <ComponentConfigDialog
      c={c}
      doc={doc}
      analysis={null}
      materials={MATERIALS}
      resolved={undefined}
      onParams={noop}
      onRename={noop}
      onCancel={noop}
      onClose={noop}
      isNew={false}
      initialTab={tab}
    />
  )

  it.each(cases)('$type / $tab: only Close is live', ({ c, doc, tab }) => {
    expect(live(render(dialog(c, doc, tab), true))).toEqual(['button:Close'])
  })

  it.each(cases)('$type / $tab: editable, the fields are live', ({ c, doc, tab }) => {
    const on = live(render(dialog(c, doc, tab), false))
    expect(on).toContain('button:OK')
    expect(on).toContain('button:Cancel')
    expect(on).toContain('input:Component name')
  })
})

describe('guardHistory', () => {
  const calls: string[] = []
  const d: DocState = {
    history: { past: [], present: SIMPLE_ROCKET, future: [] } as unknown as DocState['history'],
    doc: SIMPLE_ROCKET,
    apply: () => calls.push('apply'),
    replace: () => calls.push('replace'),
    undo: () => calls.push('undo'),
    redo: () => calls.push('redo'),
    seal: () => calls.push('seal'),
  }

  it('refuses every mutation when read-only', () => {
    calls.length = 0
    const g = guardHistory(d, true)
    g.apply((x) => x)
    g.replace(SIMPLE_ROCKET)
    g.undo()
    g.redo()
    g.seal()
    expect(calls).toEqual(['seal'])
    expect(g.doc).toBe(SIMPLE_ROCKET)
  })

  it('passes everything through when editable', () => {
    calls.length = 0
    const g = guardHistory(d, false)
    g.apply((x) => x)
    g.replace(SIMPLE_ROCKET)
    g.undo()
    g.redo()
    expect(calls).toEqual(['apply', 'replace', 'undo', 'redo'])
  })
})
