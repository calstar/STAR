"use server";

import type { ReimbursementStatus } from "@prisma/client";
import { revalidatePath } from "next/cache";

import { isAdmin } from "@/lib/admins";
import { prisma } from "@/lib/db";
import { BULK_ACTIONS, type BulkAction } from "@/lib/finance/bulk";
import { canConnect, cleanCalnetId, MAX_PASSPHRASE } from "@/lib/finance/connect";
import { dropPassphrase, holdPassphrase } from "@/lib/finance/handoff";
import { isPvp } from "@/lib/pvp";
import { canTag, getFinanceDetail, getViewer, type FinanceDetail } from "@/lib/finance/queries";
import { canTransition, type Actor } from "@/lib/finance/status";
import { getCurrentDbUser } from "@/lib/user";

/** The reimbursement modal's data, redacted for the viewer on the server. */
export async function loadReimbursement(number: number): Promise<FinanceDetail | null> {
  if (!Number.isInteger(number) || number < 1) return null;
  return getFinanceDetail(number, await getViewer());
}

type Result = { ok: true } | { error: string };

// Move a reimbursement from its current status to `to`, if the viewer may. The
// update only applies while the status is still the one we read, so two admins
// clicking at once can't both win.
async function move(
  id: string,
  to: ReimbursementStatus,
  event: { kind: string; note?: string },
  data: Record<string, unknown> = {},
  guard?: (r: { status: ReimbursementStatus; needsCheck: boolean }) => string | null,
): Promise<Result> {
  const user = await getCurrentDbUser();
  const r = await prisma.reimbursement.findUnique({
    where: { id },
    select: { status: true, createdById: true, needsCheck: true },
  });
  if (!r) return { error: "That reimbursement no longer exists." };

  const actors: Actor[] = [];
  if (await isAdmin(user.email)) actors.push("admin");
  if (await isPvp(user.email)) actors.push("pvp");
  if (r.createdById === user.id) actors.push("owner");
  const blocked = guard ? guard(r) : canTransition(r.status, to, actors) ? null : "You can't do that to this reimbursement.";
  if (blocked) return { error: blocked };

  const updated = await prisma.reimbursement.updateMany({
    where: { id, status: r.status, needsCheck: r.needsCheck },
    data: { status: to, ...data },
  });
  if (updated.count === 0) return { error: "Someone changed it in the meantime. Reopen it and try again." };
  await prisma.reimbursementEvent.create({
    data: { reimbursementId: id, kind: event.kind, fromStatus: r.status, toStatus: to, note: event.note, actorId: user.id },
  });
  revalidatePath("/reimbursements");
  return { ok: true };
}

/**
 * Queue an unsent reimbursement for CalLink: the owner, an admin or a PVP. The
 * worker files it under the sender's own CalLink account, once they're connected.
 */
export async function sendReimbursement(id: string): Promise<Result> {
  const user = await getCurrentDbUser();
  return move(id, "approved", { kind: "sent" }, { filerId: user.id, approvedAt: new Date() });
}

export async function rejectReimbursement(id: string, note: string): Promise<Result> {
  const reason = note.trim();
  if (!reason) return { error: "Say why it's rejected; the member sees this." };
  if (reason.length > 1000) return { error: "Keep the reason under 1000 characters." };
  return move(id, "rejected", { kind: "rejected", note: reason }, { reviewNote: reason });
}

/** A failed filing goes back in the queue, to be filed under the retrier's CalLink account. */
export async function retryReimbursement(id: string): Promise<Result> {
  const user = await getCurrentDbUser();
  return move(id, "approved", { kind: "retried" }, { lastError: null, filerId: user.id, approvedAt: new Date() });
}

export async function cancelReimbursement(id: string): Promise<Result> {
  return move(id, "cancelled", { kind: "cancelled" });
}

/**
 * The worker may have filed this but couldn't confirm it. An admin looks on
 * CalLink (search for its [STAR R-n] tag) and records what they found: filed (the
 * next scrape links it) or not filed (Filing failed, for its owner or an officer to
 * retry). Never guessed.
 */
export async function resolveNeedsCheck(id: string, filed: boolean): Promise<Result> {
  const user = await getCurrentDbUser();
  const admin = await isAdmin(user.email);
  return move(
    id,
    // Not filed is a failure, not straight back in the queue: someone presses Retry.
    filed ? "submitted" : "failed",
    { kind: filed ? "submitted" : "failed", note: filed ? "Found on CalLink by an admin" : "Not on CalLink (checked by an admin)" },
    { needsCheck: false, leaseUntil: null, lastError: filed ? null : "Not on CalLink (checked by an admin); retry to file it" },
    (r) => (!admin ? "Admins only." : r.status !== "submitting" || !r.needsCheck ? "This doesn't need checking." : null),
  );
}

/** Say what a reimbursement was for (the Finance tab's breakdown). Empty clears it. */
export async function tagReimbursement(id: string, tags: { projectId?: string | null; subteamId?: string | null }): Promise<Result> {
  const viewer = await getViewer();
  const r = await prisma.reimbursement.findUnique({ where: { id }, select: { createdById: true } });
  if (!r) return { error: "That reimbursement no longer exists." };
  if (!canTag(viewer, r)) return { error: "Only an admin or whoever filed it can change this." };
  const data: { projectId?: string | null; subteamId?: string | null } = {};
  if (tags.projectId !== undefined) {
    if (tags.projectId && !(await prisma.project.findUnique({ where: { id: tags.projectId }, select: { id: true } }))) {
      return { error: "That project no longer exists." };
    }
    data.projectId = tags.projectId || null;
  }
  if (tags.subteamId !== undefined) {
    if (tags.subteamId && !(await prisma.subteam.findUnique({ where: { id: tags.subteamId }, select: { id: true } }))) {
      return { error: "That subteam no longer exists." };
    }
    data.subteamId = tags.subteamId || null;
  }
  await prisma.reimbursement.update({ where: { id }, data });
  revalidatePath("/finance");
  return { ok: true };
}

export type BulkResult = { done: number; failed: { number: number; error: string }[] } | { error: string };

const MAX_BULK = 200;

/**
 * Apply one status change to several reimbursements: each goes through the
 * single-row action above, so the same permission checks and events apply, and
 * one that can't move is reported rather than stopping the rest.
 */
export async function bulkSetReimbursementStatus(ids: string[], action: BulkAction, note?: string): Promise<BulkResult> {
  if (!BULK_ACTIONS.includes(action)) return { error: "Unknown status change." };
  const unique = [...new Set(ids)];
  if (unique.length === 0) return { error: "Select at least one reimbursement." };
  if (unique.length > MAX_BULK) return { error: `Select at most ${MAX_BULK} at a time.` };
  if (action === "reject" && !note?.trim()) return { error: "Say why they're rejected; each member sees this." };
  const numbers = new Map(
    (await prisma.reimbursement.findMany({ where: { id: { in: unique } }, select: { id: true, number: true } })).map((r) => [r.id, r.number]),
  );
  const one: Record<BulkAction, (id: string) => Promise<Result>> = {
    send: sendReimbursement,
    retry: retryReimbursement,
    reject: (id) => rejectReimbursement(id, note ?? ""),
    cancel: cancelReimbursement,
  };
  let done = 0;
  const failed: { number: number; error: string }[] = [];
  for (const id of unique) {
    const res = await one[action](id);
    if ("error" in res) failed.push({ number: numbers.get(id) ?? 0, error: res.error });
    else done++;
  }
  return { done, failed };
}

/**
 * Connect the viewer's own CalLink. The passphrase is held in memory for the
 * worker to take within a couple of minutes, never stored; the worker signs in and
 * Duo pushes to the viewer's phone. What they send is then filed under this account.
 */
export async function connectCallink(calnetIdRaw: string, password: string): Promise<Result> {
  const user = await getCurrentDbUser();
  const calnetId = cleanCalnetId(String(calnetIdRaw ?? ""));
  if (!calnetId) return { error: "Enter your CalNet ID (the part before @berkeley.edu)." };
  if (typeof password !== "string" || !password) return { error: "Enter your CalNet passphrase." };
  if (password.length > MAX_PASSPHRASE) return { error: "That passphrase is too long." };
  const now = new Date();
  const existing = await prisma.callinkConnection.findUnique({ where: { userId: user.id } });
  if (!canConnect(existing, now.getTime())) return { error: "A sign-in is already under way." };
  const worker = await prisma.workerStatus.findUnique({ where: { id: "callink" }, select: { lastSeenAt: true } });
  if (!worker || now.getTime() - worker.lastSeenAt.getTime() > 30 * 60_000) {
    return { error: "The CalLink worker isn't running right now, so nothing would sign you in. Tell an admin." };
  }
  holdPassphrase(user.id, password, now.getTime());
  const data = { calnetId, state: "requested", note: null, duoCode: null, requestedAt: now, updatedAt: now };
  await prisma.callinkConnection.upsert({ where: { userId: user.id }, create: { userId: user.id, ...data }, update: data });
  revalidatePath("/reimbursements");
  return { ok: true };
}

/** Disconnect the viewer's CalLink: the worker forgets the session at its next check.
 * Anything they queued waits until they connect again. */
export async function disconnectCallink(): Promise<Result> {
  const user = await getCurrentDbUser();
  dropPassphrase(user.id);
  await prisma.callinkConnection.deleteMany({ where: { userId: user.id } });
  revalidatePath("/reimbursements");
  return { ok: true };
}
