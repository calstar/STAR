import { NextResponse } from "next/server";

import { hasWork, reportLogin, takeLogins } from "@/lib/finance/worker";
import { jsonBody, requireWorker } from "@/lib/finance/worker-route";

export const dynamic = "force-dynamic";

/**
 * The worker polls this every few seconds. `logins`: members who just pressed
 * Connect CalLink, each with the passphrase for that one sign-in (handed over once,
 * never stored); `work: true`: something is waiting to be claimed, so it claims now
 * rather than at its next minute.
 */
export async function GET(req: Request) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const [logins, work] = await Promise.all([takeLogins(), hasWork()]);
  return NextResponse.json({ logins, work }, { headers: { "cache-control": "no-store" } });
}

/** How a member's sign-in goes: waiting_duo (with Duo's code), then ok (with when it runs out) or failed. */
export async function POST(req: Request) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = await jsonBody<{ userId?: string; state?: string; note?: string | null; duoCode?: string | null; expiresAt?: string | null }>(req);
  if (typeof body?.userId !== "string") return NextResponse.json({ error: "userId is required" }, { status: 400 });
  if (body.state !== "waiting_duo" && body.state !== "ok" && body.state !== "failed") {
    return NextResponse.json({ error: 'state must be "waiting_duo", "ok" or "failed"' }, { status: 400 });
  }
  if (body.expiresAt != null && Number.isNaN(new Date(body.expiresAt).getTime())) {
    return NextResponse.json({ error: "expiresAt must be a date" }, { status: 400 });
  }
  const str = (v: unknown) => (typeof v === "string" ? v : null);
  return NextResponse.json(
    await reportLogin(body.userId, body.state, { note: str(body.note), duoCode: str(body.duoCode), expiresAt: str(body.expiresAt) }),
  );
}
