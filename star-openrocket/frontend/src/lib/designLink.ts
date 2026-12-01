/**
 * A link that opens a given design, on a given tab:
 * `?design=<id>&owner=<owner>&tab=openrocket` (owner and tab optional).
 *
 * It lets anyone -- a person pasting a link, an agent that has just built a rocket
 * for you (design-mcp's openrocket_save_rocket) -- open that design rather than
 * whichever one this browser remembers. Like pid-designer's `?diagram=`, it is only
 * honoured for a design in your list, so it opens nothing your sharing would not.
 */

export interface LinkedDesign {
  id: string
  owner: string | null
}

export function readLinkedDesign(search: string): LinkedDesign | null {
  const params = new URLSearchParams(search)
  const id = params.get('design')
  if (!id) return null
  return { id, owner: params.get('owner') || null }
}

/** The listed design a link names. No owner means one of your own. */
export function linkedIn<T extends { id: string; owner?: string | null; mine?: boolean }>(
  list: T[],
  linked: LinkedDesign | null,
): T | undefined {
  if (!linked) return undefined
  return list.find((d) => d.id === linked.id && (linked.owner ? d.owner === linked.owner : !!d.mine))
}

const TABS = ['cad', 'openrocket', 'orkvscad', 'environment', 'flight', 'recovery', 'fullflight', 'units'] as const
export type LinkTab = (typeof TABS)[number]

/** The tab a link names, if it is one of the app's. */
export function linkedTab(search: string): LinkTab | null {
  const t = new URLSearchParams(search).get('tab')
  return (TABS as readonly string[]).includes(t ?? '') ? (t as LinkTab) : null
}
