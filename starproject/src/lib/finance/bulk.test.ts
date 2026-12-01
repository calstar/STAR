import type { ReimbursementStatus } from "@prisma/client";
import { describe, expect, it } from "vitest";

import { BULK_ACTIONS, bulkApplies, type BulkAction } from "@/lib/finance/bulk";
import { STATUS_LABEL, canTransition, type Actor } from "@/lib/finance/status";

const STATUSES = Object.keys(STATUS_LABEL) as ReimbursementStatus[];
const TARGET: Record<BulkAction, ReimbursementStatus> = {
  send: "approved",
  retry: "approved",
  reject: "rejected",
  cancel: "cancelled",
};
// Send and Retry both put it in the queue; which one it is depends on where it starts.
const NOT_FROM: Partial<Record<BulkAction, ReimbursementStatus[]>> = { send: ["failed"], retry: ["pending_approval", "awaiting_send"] };
const expected = (a: BulkAction, s: ReimbursementStatus, actors: Actor[]) =>
  canTransition(s, TARGET[a], actors) && !NOT_FROM[a]?.includes(s);
const PEOPLE = [
  { isAdmin: true, isPvp: false, isOwner: false },
  { isAdmin: false, isPvp: true, isOwner: false },
  { isAdmin: true, isPvp: true, isOwner: true },
  { isAdmin: false, isPvp: false, isOwner: true },
  { isAdmin: false, isPvp: false, isOwner: false },
];
const actorsOf = (w: (typeof PEOPLE)[number]): Actor[] => [
  ...(w.isAdmin ? (["admin"] as const) : []),
  ...(w.isPvp ? (["pvp"] as const) : []),
  ...(w.isOwner ? (["owner"] as const) : []),
];

describe("bulkApplies", () => {
  it("offers exactly the moves the status machine allows", () => {
    for (const a of BULK_ACTIONS)
      for (const s of STATUSES)
        for (const w of PEOPLE) expect(bulkApplies(a, s, w), `${a} ${s} ${JSON.stringify(w)}`).toBe(expected(a, s, actorsOf(w)));
  });

  it("lets the member who filed it send, retry and cancel it, but not reject it", () => {
    const owner = { isAdmin: false, isPvp: false, isOwner: true };
    expect(bulkApplies("send", "awaiting_send", owner)).toBe(true);
    expect(bulkApplies("retry", "failed", owner)).toBe(true);
    expect(bulkApplies("cancel", "approved", owner)).toBe(true);
    expect(bulkApplies("reject", "pending_approval", owner)).toBe(false);
    expect(bulkApplies("send", "awaiting_send", { isAdmin: false, isPvp: false })).toBe(false);
  });

  it("never offers anything once it is on CalLink", () => {
    for (const a of BULK_ACTIONS) expect(bulkApplies(a, "submitted", { isAdmin: true, isPvp: true, isOwner: true })).toBe(false);
  });
});
