import type { ReimbursementStatus } from "@prisma/client";

// The status changes a reimbursement's card offers, and the ones the Reimbursements
// list can apply to several at once. Each is offered for exactly the rows its
// action would accept; the server still checks every row through `canTransition`.
// Send and Retry queue it to be filed under the presser's own CalLink account.
export type BulkAction = "send" | "retry" | "reject" | "cancel";

type Who = { isAdmin: boolean; isPvp: boolean; isOwner?: boolean };

const RULES: Record<BulkAction, { from: ReimbursementStatus[]; owner: boolean }> = {
  send: { from: ["pending_approval", "awaiting_send"], owner: true },
  retry: { from: ["failed"], owner: true },
  reject: { from: ["pending_approval", "awaiting_send"], owner: false },
  cancel: { from: ["pending_approval", "awaiting_send", "approved", "failed"], owner: true },
};

export const BULK_LABEL: Record<BulkAction, string> = {
  send: "Send to CalLink",
  retry: "Retry filing",
  reject: "Reject",
  cancel: "Cancel",
};

export const BULK_ACTIONS = Object.keys(RULES) as BulkAction[];

/** Whether `who` may apply `action` to a reimbursement in `status`. */
export function bulkApplies(action: BulkAction, status: ReimbursementStatus, who: Who): boolean {
  const rule = RULES[action];
  if (!rule.from.includes(status)) return false;
  return who.isAdmin || who.isPvp || (rule.owner && !!who.isOwner);
}
