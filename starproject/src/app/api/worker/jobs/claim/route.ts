import { NextResponse } from "next/server";

import { claimJob } from "@/lib/finance/worker";
import { jsonBody, requireWorker } from "@/lib/finance/worker-route";

export const dynamic = "force-dynamic";

// The worker asks for its next job: a reconcile (an expired lease to check on
// CalLink), a request to file for one of `filers` (the members whose CalLink
// sessions it holds live), or nothing (204).
export async function POST(req: Request) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = await jsonBody<{ filers?: unknown }>(req);
  const filers = Array.isArray(body?.filers) ? body.filers.filter((f): f is string => typeof f === "string") : [];
  const job = await claimJob(filers);
  if (job.kind === "none") return new NextResponse(null, { status: 204 });
  return NextResponse.json(job);
}
