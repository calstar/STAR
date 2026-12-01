/**
 * The design bar's autosave must not depend on the checkout object.
 *
 * `useCheckout` returns a new object every second while you hold the design (its
 * countdown). With that object among the autosave effect's dependencies, every
 * tick cleared the pending save before its 1.5 s were up, so nothing was saved
 * while you edited: only the flush when you stopped or closed the tab did. The
 * effect has to key on `checkout.held` and read the rest through a ref.
 *
 * A source check, because the failure is a timing one that a render test only
 * catches with a countdown, a fake clock and a mocked store all wired up.
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const source = readFileSync(new URL('./ConfigVersions.tsx', import.meta.url), 'utf8')

describe('ConfigVersions autosave', () => {
  it('keys its effects on checkout.held, never on the checkout object', () => {
    const deps = [...source.matchAll(/\}, \[([^\]]*)\]\)/g)].map((m) => m[1].split(',').map((d) => d.trim()))
    expect(deps.length).toBeGreaterThan(3)
    for (const d of deps) expect(d, `deps [${d.join(', ')}]`).not.toContain('checkout')
  })

  it('still autosaves on a config change while held', () => {
    expect(source).toMatch(/\}, \[config, activeRef, active, reloadAndFallBack, checkout\.held\]\)/)
  })
})
