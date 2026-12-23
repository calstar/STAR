import { NextResponse } from "next/server";

import { heartbeat, type SessionReport } from "@/lib/finance/worker";
import { jsonBody, requireWorker } from "@/lib/finance/worker-route";

export const dynamic = "force-dynamic";

const validSession = (s: unknown): s is SessionReport => {
  const v = s as SessionReport;
  return (
    !!v &&
    typeof v.userId === "string" &&
    typeof v.alive === "boolean" &&
    (v.expiresAt == null || (typeof v.expiresAt === "string" && !Number.isNaN(new Date(v.expiresAt).getTime())))
  );
};

/** The worker reports each member's CalLink session; members see theirs on /reimbursements. */
export async function POST(req: Request) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = await jsonBody<{ sessions?: unknown; lastScrapeAt?: string | null; note?: string | null }>(req);
  if (!Array.isArray(body?.sessions) || !body.sessions.every(validSession)) {
    return NextResponse.json({ error: "sessions must be a list of { userId, alive, expiresAt }" }, { status: 400 });
  }
  return NextResponse.json(await heartbeat({ sessions: body.sessions, lastScrapeAt: body.lastScrapeAt, note: body.note }));
}
