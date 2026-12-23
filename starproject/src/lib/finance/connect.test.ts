import { describe, expect, it } from "vitest";

import { PICKUP_MS, RUN_MS, canConnect, cleanCalnetId, connectionView, isConnected, type Connection } from "@/lib/finance/connect";
import { holdPassphrase, takePassphrase } from "@/lib/finance/handoff";

const T = Date.parse("2026-12-01T12:00:00Z");
const at = (ms: number) => new Date(T + ms);
const conn = (over: Partial<Connection>): Connection => ({
  calnetId: "oski",
  state: "ok",
  note: null,
  duoCode: null,
  requestedAt: at(-60_000),
  updatedAt: at(-60_000),
  expiresAt: at(3600_000),
  checkedAt: at(-60_000),
  ...over,
});

describe("connectionView", () => {
  it("says not connected when there is none", () => {
    expect(connectionView(null, T)).toEqual({ kind: "none" });
  });

  it("follows a sign-in, and gives up on one nobody picked up or that stopped reporting", () => {
    expect(connectionView(conn({ state: "requested", requestedAt: at(-1000) }), T).kind).toBe("busy");
    expect(connectionView(conn({ state: "requested", requestedAt: at(-PICKUP_MS) }), T).kind).toBe("failed");
    expect(connectionView(conn({ state: "running", updatedAt: at(-1000) }), T).kind).toBe("busy");
    expect(connectionView(conn({ state: "waiting_duo", updatedAt: at(-RUN_MS) }), T).kind).toBe("failed");
  });

  it("passes on the number verified Duo Push asks for", () => {
    const v = connectionView(conn({ state: "waiting_duo", updatedAt: at(-1000), duoCode: "482" }), T);
    expect(v).toMatchObject({ kind: "busy", duoCode: "482" });
    expect(v.kind === "busy" && v.text).toContain("482");
  });

  it("is connected until CalLink's login runs out", () => {
    expect(connectionView(conn({}), T)).toMatchObject({ kind: "connected", calnetId: "oski" });
    expect(connectionView(conn({ expiresAt: at(-1) }), T).kind).toBe("expired");
    expect(connectionView(conn({ state: "expired" }), T).kind).toBe("expired");
    expect(connectionView(conn({ state: "failed", note: "bad passphrase" }), T)).toMatchObject({ kind: "failed", text: expect.stringContaining("bad passphrase") });
  });

  it("refuses a second sign-in while one is under way", () => {
    expect(canConnect(conn({ state: "waiting_duo", updatedAt: at(-1000) }), T)).toBe(false);
    expect(canConnect(conn({ state: "failed" }), T)).toBe(true);
    expect(canConnect(null, T)).toBe(true);
  });
});

describe("isConnected", () => {
  it("needs ok and not run out", () => {
    expect(isConnected({ state: "ok", expiresAt: at(1) }, T)).toBe(true);
    expect(isConnected({ state: "ok", expiresAt: null }, T)).toBe(true);
    expect(isConnected({ state: "ok", expiresAt: at(0) }, T)).toBe(false);
    expect(isConnected({ state: "waiting_duo", expiresAt: at(1) }, T)).toBe(false);
    expect(isConnected(null, T)).toBe(false);
  });
});

describe("cleanCalnetId", () => {
  it("takes the ID or the berkeley.edu address, and nothing else", () => {
    expect(cleanCalnetId(" Oski@Berkeley.edu ")).toBe("oski");
    expect(cleanCalnetId("oski.bear")).toBe("oski.bear");
    expect(cleanCalnetId("")).toBeNull();
    expect(cleanCalnetId("oski@gmail.com")).toBeNull();
    expect(cleanCalnetId("a b")).toBeNull();
  });
});

describe("passphrase hand-off", () => {
  it("hands a passphrase over once", () => {
    holdPassphrase("u1", "secret", T);
    expect(takePassphrase("u1", T + 1000)).toBe("secret");
    expect(takePassphrase("u1", T + 2000)).toBeNull();
  });

  it("forgets one nobody took in time", () => {
    holdPassphrase("u2", "secret", T);
    expect(takePassphrase("u2", T + PICKUP_MS)).toBeNull();
  });
});
