import { CallinkConnect, type ConnectCardView } from "@/components/finance/CallinkConnect";
import { PAGE_CONTAINER } from "@/components/EntityRow";
import { FinanceWorkspace, NewReimbursementButton } from "@/components/finance/FinanceWorkspace";
import { prisma } from "@/lib/db";
import { connectionView, isConnected } from "@/lib/finance/connect";
import { formatWhen } from "@/lib/finance/dates";
import { listFinanceRows, getViewer } from "@/lib/finance/queries";
import { displayNameOf } from "@/lib/names";
import { getProjectOptions } from "@/lib/projects";
import { getSubteams } from "@/lib/subteams";

export const dynamic = "force-dynamic";

export default async function ReimbursementsPage() {
  const viewer = await getViewer();
  const [rows, projects, subteams] = await Promise.all([listFinanceRows(viewer), getProjectOptions(), getSubteams()]);
  const now = Date.now();
  const [mine, waiting, worker, connections] = await Promise.all([
    prisma.callinkConnection.findUnique({ where: { userId: viewer.id } }),
    prisma.reimbursement.count({ where: { status: "approved", filerId: viewer.id } }),
    viewer.isAdmin ? prisma.workerStatus.findUnique({ where: { id: "callink" } }) : null,
    viewer.isAdmin
      ? prisma.callinkConnection.findMany({ include: { user: { select: { name: true, email: true, displayName: true } } } })
      : [],
  ]);
  const queued = rows.filter((r) => r.status.key === "approved").length;
  const connected = connections
    .filter((c) => isConnected(c, now))
    .map((c) => ({ name: displayNameOf(c.user), calnetId: c.calnetId, until: c.expiresAt }));
  const suggestedId = mine?.calnetId ?? (viewer.email.toLowerCase().endsWith("@berkeley.edu") ? viewer.email.split("@")[0] : "");

  return (
    <main className={PAGE_CONTAINER}>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Reimbursements</h1>
          <p className="text-sm text-neutral-500 dark:text-neutral-400">
            Reimbursements filed on CalLink for STAR, past and pending.
          </p>
        </div>
        <NewReimbursementButton />
      </div>
      <CallinkConnect view={cardView(mine, now)} suggestedId={suggestedId} waiting={waiting} />
      {viewer.isAdmin && <WorkerBanner worker={worker} queued={queued} connected={connected} now={now} />}
      <FinanceWorkspace
        rows={rows}
        viewer={{ isAdmin: viewer.isAdmin, isPvp: viewer.isPvp }}
        tagOptions={{ projects, subteams: subteams.map((s) => ({ id: s.id, name: s.name })) }}
      />
    </main>
  );
}

const STALE_MS = 30 * 60_000;

/** The connection card's data, with dates as text so it crosses to the client as is. */
function cardView(c: Parameters<typeof connectionView>[0], now: number): ConnectCardView {
  const v = connectionView(c, now);
  if (v.kind === "connected") return { kind: "connected", calnetId: v.calnetId, until: v.expiresAt ? formatWhen(v.expiresAt) : null };
  if (v.kind === "busy") return { kind: "busy", text: v.text };
  return v;
}

const TONE = {
  ok: "border-neutral-200 bg-white text-neutral-700 dark:border-neutral-800 dark:bg-neutral-900 dark:text-neutral-300",
  warn: "border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200",
};

// Admins only: whether callink-worker is running, and whose CalLink it can file with now.
function WorkerBanner({
  worker,
  queued,
  connected,
  now,
}: {
  worker: { lastSeenAt: Date; lastScrapeAt: Date | null } | null;
  queued: number;
  connected: { name: string; calnetId: string; until: Date | null }[];
  now: number;
}) {
  const down = !worker || now - worker.lastSeenAt.getTime() > STALE_MS;
  return (
    <div className={`mb-4 rounded-lg border p-3 text-sm ${TONE[down ? "warn" : "ok"]}`}>
      <p>
        {!worker
          ? "The CalLink worker hasn't reported in yet."
          : down
            ? `The CalLink worker was last seen ${formatWhen(worker.lastSeenAt)}; is it running?`
            : `CalLink worker running${worker.lastScrapeAt ? `; last read CalLink's history ${formatWhen(worker.lastScrapeAt)}` : ""}.`}
        {queued > 0 && ` ${queued} request${queued > 1 ? "s" : ""} queued for CalLink.`}
      </p>
      <p className="mt-1 text-xs">
        {connected.length === 0
          ? "No one's CalLink is connected, so nothing can be filed, and CalLink's history isn't being read (that needs an admin's or PVP's)."
          : `Connected: ${connected.map((c) => `${c.name} (${c.calnetId}${c.until ? `, until ${formatWhen(c.until)}` : ""})`).join(", ")}.`}
      </p>
    </div>
  );
}
