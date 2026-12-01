import { describe, expect, it } from 'vitest'

import { linkedIn, linkedTab, readLinkedDesign } from './designLink'

const list = [
  { id: 'rocket-1', owner: 'me@berkeley.edu', mine: true },
  { id: 'rocket-1', owner: 'pal@berkeley.edu', mine: false },
  { id: 'main', owner: 'pal@berkeley.edu', mine: false },
]

describe('design links', () => {
  it('reads the design, its owner and the tab', () => {
    expect(readLinkedDesign('?design=rocket-1&tab=openrocket')).toEqual({ id: 'rocket-1', owner: null })
    expect(readLinkedDesign('?design=main&owner=pal%40berkeley.edu')).toEqual({ id: 'main', owner: 'pal@berkeley.edu' })
    expect(readLinkedDesign('?tab=openrocket')).toBeNull()
    expect(linkedTab('?design=x&tab=openrocket')).toBe('openrocket')
  })

  it('ignores a tab the app does not have', () => {
    expect(linkedTab('?tab=admin')).toBeNull()
    expect(linkedTab('')).toBeNull()
  })

  it('opens only a design in your list: yours without an owner, a shared one by its owner', () => {
    expect(linkedIn(list, { id: 'rocket-1', owner: null })?.owner).toBe('me@berkeley.edu')
    expect(linkedIn(list, { id: 'rocket-1', owner: 'pal@berkeley.edu' })?.mine).toBe(false)
    expect(linkedIn(list, { id: 'main', owner: null })).toBeUndefined()
    expect(linkedIn(list, { id: 'nope', owner: null })).toBeUndefined()
  })
})
