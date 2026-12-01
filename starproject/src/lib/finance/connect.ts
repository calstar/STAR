// "Connect CalLink": each member signs callink-worker in to their own CalLink, and
// what they file goes to CalLink under that account. The member gives their CalNet
// ID and passphrase; the passphrase waits in this server's memory (handoff.ts) until
// the worker takes it, a few seconds later, and is never stored. The worker signs
// in, Duo pushes to the member's phone, and the worker keeps only the cookies, for
// CalLink's fixed 24 h. A request nobody picked up goes stale rather than sending a
// surprise push later.

export const CONNECT_STATES = ["requested", "running", "waiting_duo", "ok", "failed", "expired"] as const;
export type ConnectState = (typeof CONNECT_STATES)[number];

/** How long a request waits for the worker to take it up (and the passphrase is held). */
export const PICKUP_MS = 2 * 60_000;
/** How long a sign-in may run (the worker waits 2 min for Duo, plus page loads). */
export const RUN_MS = 4 * 60_000;
/** A connection the worker hasn't confirmed for this long is reported as unknown. */
export const STALE_CHECK_MS = 30 * 60_000;

export const MAX_CALNET_ID = 64;
export const MAX_PASSPHRASE = 256;

export type Connection = {
  calnetId: string;
  state: string;
  note: string | null;
  duoCode: string | null;
  requestedAt: Date;
  updatedAt: Date;
  expiresAt: Date | null;
  checkedAt: Date | null;
};

export type ConnectionView =
  | { kind: "none" }
  | { kind: "busy"; text: string; duoCode: string | null }
  | { kind: "connected"; calnetId: string; expiresAt: Date | null }
  | { kind: "expired"; calnetId: string; text: string }
  | { kind: "failed"; calnetId: string; text: string };

/** What a member's CalLink card says about their connection. */
export function connectionView(c: Connection | null, now: number): ConnectionView {
  if (!c) return { kind: "none" };
  const since = c.updatedAt.getTime();
  switch (c.state) {
    case "requested":
      return now - c.requestedAt.getTime() < PICKUP_MS
        ? { kind: "busy", text: "Waiting for the CalLink worker to start signing in…", duoCode: null }
        : { kind: "failed", calnetId: c.calnetId, text: "The CalLink worker didn't pick the sign-in up. Try again in a minute; if it keeps happening, tell an admin." };
    case "running":
    case "waiting_duo":
      if (now - since >= RUN_MS) return { kind: "failed", calnetId: c.calnetId, text: "The sign-in stopped reporting. Try again." };
      return c.state === "running"
        ? { kind: "busy", text: "Signing in to CalNet…", duoCode: null }
        : {
            kind: "busy",
            text: c.duoCode ? `Duo: type ${c.duoCode} into Duo Mobile on your phone to approve.` : "Duo: approve the push on your phone.",
            duoCode: c.duoCode,
          };
    case "ok":
      if (c.expiresAt && c.expiresAt.getTime() <= now) return { kind: "expired", calnetId: c.calnetId, text: "Your CalLink login ran out." };
      return { kind: "connected", calnetId: c.calnetId, expiresAt: c.expiresAt };
    case "expired":
      return { kind: "expired", calnetId: c.calnetId, text: "CalLink signed you out (logins last 24 hours)." };
    default:
      return { kind: "failed", calnetId: c.calnetId, text: `Couldn't connect${c.note ? `: ${c.note}` : "."}` };
  }
}

/** May a new sign-in start now? Not while one is still in flight. */
export function canConnect(c: Connection | null, now: number): boolean {
  return connectionView(c, now).kind !== "busy";
}

/** Is the member's CalLink live, so the worker can file what they send? */
export function isConnected(c: Pick<Connection, "state" | "expiresAt"> | null, now: number): boolean {
  return !!c && c.state === "ok" && (!c.expiresAt || c.expiresAt.getTime() > now);
}

/** A CalNet ID as typed: trimmed, lowercased, an @berkeley.edu address cut to its ID. */
export function cleanCalnetId(raw: string): string | null {
  const v = raw.trim().toLowerCase().replace(/@berkeley\.edu$/, "");
  return /^[a-z0-9._-]{1,64}$/.test(v) && v.length <= MAX_CALNET_ID ? v : null;
}
