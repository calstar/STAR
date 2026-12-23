import { describe, expect, it } from "vitest";

import { canTransition, displayStatus, needsAdmin } from "@/lib/finance/status";

describe("canTransition", () => {
  it("has no approval step: nothing moves to awaiting_send any more", () => {
    for (const from of ["pending_approval", "approved", "failed"] as const) {
      expect(canTransition(from, "awaiting_send", ["admin", "pvp", "owner"])).toBe(false);
    }
  });

  it("lets the owner, an admin or a PVP send an unsent one (under their own CalLink)", () => {
    for (const from of ["pending_approval", "awaiting_send"] as const) {
      expect(canTransition(from, "approved", ["owner"])).toBe(true);
      expect(canTransition(from, "approved", ["admin"])).toBe(true);
      expect(canTransition(from, "approved", ["pvp"])).toBe(true);
      expect(canTransition(from, "approved", [])).toBe(false);
    }
  });

  it("lets the owner, an admin or a PVP retry a failed filing", () => {
    expect(canTransition("failed", "approved", ["owner"])).toBe(true);
    expect(canTransition("failed", "approved", ["admin"])).toBe(true);
    expect(canTransition("failed", "approved", ["worker"])).toBe(false);
  });

  it("keeps rejecting to officers", () => {
    expect(canTransition("pending_approval", "rejected", ["owner"])).toBe(false);
    expect(canTransition("awaiting_send", "rejected", ["admin"])).toBe(true);
    expect(canTransition("approved", "rejected", ["admin", "pvp"])).toBe(false);
  });

  it("lets the owner cancel until the worker takes it", () => {
    expect(canTransition("approved", "cancelled", ["owner"])).toBe(true);
    expect(canTransition("failed", "cancelled", ["owner"])).toBe(true);
    expect(canTransition("submitting", "cancelled", ["owner", "admin", "pvp"])).toBe(false);
    expect(canTransition("approved", "cancelled", [])).toBe(false);
  });

  it("never moves a filed request back", () => {
    for (const to of ["pending_approval", "approved", "cancelled", "failed"] as const) {
      expect(canTransition("submitted", to, ["admin", "owner", "worker"])).toBe(false);
    }
  });

  it("keeps filing to the worker", () => {
    expect(canTransition("approved", "submitting", ["admin"])).toBe(false);
    expect(canTransition("approved", "submitting", ["worker"])).toBe(true);
    expect(canTransition("submitting", "submitted", ["worker"])).toBe(true);
  });
});

describe("displayStatus", () => {
  const base = { callinkStatus: null, callinkDeletedOn: null, needsCheck: false };

  it("shows ours before filing and CalLink's after", () => {
    expect(displayStatus({ ...base, status: "approved" }).label).toBe("Queued for CalLink");
    expect(displayStatus({ ...base, status: "submitted", callinkStatus: "Unapproved" }).label).toBe(
      "Awaiting CalLink approval",
    );
    expect(displayStatus({ ...base, status: "submitted", callinkStatus: "Approved" }).tone).toBe("green");
  });

  it("puts needs-check and deletions ahead of everything", () => {
    expect(displayStatus({ ...base, status: "submitting", needsCheck: true }).key).toBe("needs_check");
    expect(
      displayStatus({ ...base, status: "submitted", callinkStatus: "Approved", callinkDeletedOn: "2026-01-01" }).label,
    ).toBe("Deleted on CalLink");
  });

  it("flags a filing that failed or may have happened", () => {
    expect(needsAdmin({ status: "failed", needsCheck: false })).toBe(true);
    expect(needsAdmin({ status: "submitting", needsCheck: true })).toBe(true);
    expect(needsAdmin({ status: "approved", needsCheck: false })).toBe(false);
    expect(needsAdmin({ status: "submitted", needsCheck: false })).toBe(false);
  });
});
