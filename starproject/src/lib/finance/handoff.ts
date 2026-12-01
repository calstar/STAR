import { PICKUP_MS } from "@/lib/finance/connect";

// A member's CalNet passphrase on its way to callink-worker: held in this process's
// memory, never in the database or a log, for at most PICKUP_MS, and handed over
// once. STARProject runs as one Node process, so the server action that receives it
// and the worker route that hands it on share this map. A restart in between loses
// it, and the member is asked to connect again.

type Held = { password: string; until: number };
const g = globalThis as unknown as { __callinkHandoff?: Map<string, Held> };
const held = (g.__callinkHandoff ??= new Map());

function sweep(now: number) {
  for (const [k, v] of held) if (v.until <= now) held.delete(k);
}

export function holdPassphrase(userId: string, password: string, now = Date.now()) {
  sweep(now);
  held.set(userId, { password, until: now + PICKUP_MS });
}

/** The passphrase, once; null when it was never held, already taken, or too old. */
export function takePassphrase(userId: string, now = Date.now()): string | null {
  sweep(now);
  const h = held.get(userId);
  held.delete(userId);
  return h ? h.password : null;
}

export function dropPassphrase(userId: string) {
  held.delete(userId);
}
