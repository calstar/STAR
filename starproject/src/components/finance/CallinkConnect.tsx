"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, useTransition } from "react";

import { connectCallink, disconnectCallink } from "@/lib/actions/finance";

export type ConnectCardView =
  | { kind: "none" }
  | { kind: "busy"; text: string }
  | { kind: "connected"; calnetId: string; until: string | null }
  | { kind: "expired" | "failed"; calnetId: string; text: string };

const TONE = {
  ok: "border-green-200 bg-green-50 text-green-900 dark:border-green-900 dark:bg-green-950 dark:text-green-200",
  warn: "border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200",
  bad: "border-red-200 bg-red-50 text-red-900 dark:border-red-900 dark:bg-red-950 dark:text-red-200",
};
const btn =
  "min-h-11 rounded border border-current/30 px-3 py-1.5 text-sm font-medium hover:bg-black/5 disabled:opacity-50 sm:min-h-0 dark:hover:bg-white/10";
const input =
  "min-h-11 w-full rounded border border-neutral-300 bg-white px-3 py-1.5 text-sm text-neutral-900 sm:min-h-0 sm:w-48 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100";

/**
 * The viewer's own CalLink connection. What they file or send goes to CalLink under
 * this account. Connecting asks for their CalNet ID and passphrase; the server
 * passes the passphrase to the CalLink worker for this one sign-in and doesn't keep
 * it, and Duo pushes to their phone. While a sign-in runs the page refreshes itself.
 */
export function CallinkConnect({
  view,
  suggestedId,
  waiting,
}: {
  view: ConnectCardView;
  /** The CalNet ID to pre-fill: the last one used, or the viewer's @berkeley.edu address. */
  suggestedId: string;
  /** How many of the viewer's queued requests wait on this connection. */
  waiting: number;
}) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [calnetId, setCalnetId] = useState(suggestedId);
  const [password, setPassword] = useState("");

  useEffect(() => {
    if (view.kind !== "busy") return;
    const t = setInterval(() => router.refresh(), 3000);
    return () => clearInterval(t);
  }, [view.kind, router]);

  const submit = () =>
    start(async () => {
      setError(null);
      const res = await connectCallink(calnetId, password);
      // Out of the browser's memory as soon as it's sent, whatever happened.
      setPassword("");
      if ("error" in res) setError(res.error);
      else setOpen(false);
      router.refresh();
    });
  const disconnect = () =>
    start(async () => {
      setError(null);
      const res = await disconnectCallink();
      if ("error" in res) setError(res.error);
      router.refresh();
    });

  const tone = view.kind === "connected" ? "ok" : view.kind === "busy" || view.kind === "none" ? "warn" : "bad";
  const waitingText =
    waiting > 0 && view.kind !== "connected"
      ? ` ${waiting} of your reimbursement${waiting > 1 ? "s are" : " is"} waiting for it.`
      : "";

  return (
    <div className={`mb-4 rounded-lg border p-3 text-sm ${TONE[tone]}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p>
          {view.kind === "none" && (
            <>Your CalLink isn&apos;t connected. What you file here goes to CalLink under your own account, so connect it first.</>
          )}
          {view.kind === "busy" && <span className="font-medium">{view.text}</span>}
          {view.kind === "connected" && (
            <>
              CalLink: connected as <span className="font-medium">{view.calnetId}</span>
              {view.until ? ` until ${view.until}` : ""}. What you file or send goes to CalLink under this account.
            </>
          )}
          {(view.kind === "expired" || view.kind === "failed") && (
            <>
              CalLink ({view.calnetId}): {view.text}
            </>
          )}
          {waitingText}
        </p>
        {view.kind !== "busy" && !open && (
          <span className="inline-flex flex-wrap gap-2">
            <button type="button" className={btn} disabled={pending} onClick={() => setOpen(true)}>
              {view.kind === "connected" ? "Renew" : view.kind === "none" ? "Connect CalLink" : "Connect again"}
            </button>
            {view.kind !== "none" && (
              <button
                type="button"
                className={btn}
                disabled={pending}
                onClick={() => {
                  if (window.confirm("Disconnect your CalLink? Anything you've queued waits until you connect again.")) disconnect();
                }}
              >
                Disconnect
              </button>
            )}
          </span>
        )}
      </div>
      {open && view.kind !== "busy" && (
        <form
          className="mt-3 flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <label className="block text-xs font-medium">
            CalNet ID
            <input
              className={`mt-1 block ${input}`}
              value={calnetId}
              onChange={(e) => setCalnetId(e.target.value)}
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              required
            />
          </label>
          <label className="block text-xs font-medium">
            CalNet passphrase
            <input
              className={`mt-1 block ${input}`}
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
              autoFocus
            />
          </label>
          <button type="submit" className={btn} disabled={pending || !calnetId.trim() || !password}>
            {pending ? "Sending…" : "Sign in"}
          </button>
          <button
            type="button"
            className={btn}
            disabled={pending}
            onClick={() => {
              setOpen(false);
              setPassword("");
            }}
          >
            Back
          </button>
          <p className="w-full text-xs opacity-80">
            Your passphrase goes to STAR&apos;s CalLink worker for this one sign-in and is not saved. Duo then pushes to
            your phone. CalLink keeps you signed in for 24 hours.
          </p>
        </form>
      )}
      {error && <p className="mt-2 text-xs font-medium">{error}</p>}
    </div>
  );
}
