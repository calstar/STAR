import { describe, expect, it } from 'vitest'
import type { RocketDocument } from '@openrocket-web'

import { loaded, openedWithout, shown, startTrack, type OrkTrack } from './orkTrack'

const doc = (name: string): RocketDocument =>
  ({ version: 1, rocket: { id: 'r', type: 'Rocket', name, params: {}, children: [] }, motorConfigs: [], selectedConfig: null }) as unknown as RocketDocument

/** Feed the workbench's reports through, collecting what the design takes. */
function run(t: OrkTrack, reports: RocketDocument[]) {
  const took: RocketDocument[] = []
  for (const d of reports) {
    const r = shown(t, d)
    t = r.track
    if (r.take) took.push(d)
  }
  return { t, took }
}

describe('orkTrack', () => {
  it('never saves the workbench\'s own starting rocket into a design without one', () => {
    const example = doc('example')
    // Booted, then its analysis landed (same document reported again).
    expect(run(startTrack(null), [example, example]).took).toEqual([])
  })

  it('takes the first edit of it', () => {
    const example = doc('example')
    const edited = doc('example, longer')
    expect(run(startTrack(null), [example, example, edited]).took).toEqual([edited])
  })

  it('takes the design\'s rocket once shown, not the browser autosave shown before it', () => {
    const mine = doc('agent rocket')
    const autosave = doc('autosave')
    // The workbench boots on its autosave, then the load lands (a copy, equal by value).
    const { took } = run(startTrack(mine), [autosave, autosave, structuredClone(mine)])
    expect(took.map((d) => d.rocket.name)).toEqual(['agent rocket'])
  })

  it('opening a design without a rocket does not adopt the one left on screen', () => {
    const a = doc('design A')
    let { t } = run(startTrack(a), [a])
    t = openedWithout(t)
    // The analysis of A's rocket lands again after the switch.
    const r = run(t, [a])
    expect(r.took).toEqual([])
    // An edit there is the new design's.
    const edited = doc('built here')
    expect(run(r.t, [edited]).took).toEqual([edited])
  })

  it('a handed-over document (Load CAD) is taken when it shows', () => {
    const start = doc('example')
    let { t } = run(startTrack(null), [start])
    const cad = doc('from CAD')
    t = loaded(t, cad)
    expect(run(t, [start, structuredClone(cad)]).took.map((d) => d.rocket.name)).toEqual(['from CAD'])
  })
})
