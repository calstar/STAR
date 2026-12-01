/**
 * The OpenRocket tab's flight request: the tab's rocket, flown from the design's
 * rail in the same air as the CAD flight. The environment has to be the CAD
 * flight's exactly, or the two rockets of one design fly through different skies.
 */

import { describe, expect, it } from 'vitest'
import type { RocketDocument } from '@openrocket-web'
import { flightDynamicsRequest, orkFlightRequest } from './designRequests'
import { defaultUiConfig } from '../recovery/lib/serialise'

const DOC = {
  rocket: { id: 'r', type: 'rocket', name: 'R', params: {}, children: [] },
  motorConfigs: [{ id: 'c1' }, { id: 'c2' }],
  selectedConfig: 'c2',
} as unknown as RocketDocument

describe('orkFlightRequest', () => {
  it('flies the configuration selected in the tab, from the design rail, in the CAD flight\'s air', () => {
    const recovery = defaultUiConfig()
    recovery.site = { ...recovery.site, source: 'barometer', T_pad: 300, p_pad: 93000 }
    const flight = { inclination: 87, heading: 45 }
    const req = orkFlightRequest(DOC, { railLength: 6, flight }, recovery)
    const cad = flightDynamicsRequest(
      { outerFaces: [], finFaces: [], finCount: 0, motor: null, railLength: 6, flight },
      recovery,
      {},
    )
    expect(req.document).toBe(DOC)
    expect(req.configId).toBe('c2')
    expect(req.railLength).toBe(6)
    expect([req.inclination, req.heading]).toEqual([87, 45])
    expect(req.site).toEqual(cad.site)
    expect(req.wind).toEqual(cad.wind)
    expect(req.descent).toBe(true)
  })

  it('leaves the configuration to the server when the tab has none selected', () => {
    const req = orkFlightRequest({ ...DOC, selectedConfig: null }, { railLength: 1, flight: { inclination: 85, heading: 0 } }, defaultUiConfig())
    expect(req.configId).toBeNull()
  })
})
