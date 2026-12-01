import { z } from "zod";

import {
  bulkSetReimbursementStatus,
  cancelReimbursement,
  disconnectCallink,
  rejectReimbursement,
  resolveNeedsCheck,
  retryReimbursement,
  sendReimbursement,
  tagReimbursement,
} from "@/lib/actions/finance";
import { isAdmin, requireAdmin } from "@/lib/admins";
import { canSeePii } from "@/lib/finance/access";
import { BULK_ACTIONS } from "@/lib/finance/bulk";
import { FETCH_WAIT_MS, isInlineMime } from "@/lib/finance/receipt-fetch";
import { isPvp } from "@/lib/pvp";
import { prisma } from "@/lib/db";
import { createDraft, deleteDraft, fileDraft, getDraft, listDrafts, updateDraft } from "@/lib/finance/draft-data";
import { draftPatchShape } from "@/lib/finance/drafts";
import { fileReimbursement } from "@/lib/finance/file";
import { schoolYearOf } from "@/lib/finance/ledger";
import { connectionView, isConnected } from "@/lib/finance/connect";
import { getFinanceDetail, getProfileDefaults, getViewer, listFinanceRows, type FinanceRow } from "@/lib/finance/queries";
import { MAX_RECEIPT_BYTES, RECEIPT_ACCEPT } from "@/lib/finance/receipts";
import { consumeUploads, loadUploads, MAX_UPLOADS_PER_CALL, mintUploads } from "@/lib/finance/receipt-upload";
import { MAX_ITEMS, reimbursementInputSchema } from "@/lib/finance/schema";
import { getCurrentDbUser } from "@/lib/user";

import { DESTRUCTIVE, READ, WRITE, guardedDefine, rawContent, type ToolModule } from "./_shared";

// Finance: the /reimbursements tab (reimbursements filed on CalLink for STAR) and the
// actions in src/lib/actions/finance.ts. Reads reuse the page's queries, so the
// PII redaction is the page's (src/lib/finance/access.ts): the payee's address,
// phone, UID and receipts are shown only to the payee, the filer and admins.
// Filing goes through `fileReimbursement`, the same code as the web form's
// POST /api/finance/requests. The pure helpers at the top are tested without a
// database (finance.test.ts).
//
// Over MCP the whole module is for admins and PVPs: every tool refuses anyone
// else before it runs, whatever the page would let them do (requireAdminOrPvp).

export type FinanceFilter = {
  /** A displayStatus key: pending_approval, approved, needs_check, "callink:Approved", ... */
  status?: string;
  /** Only rows the viewer filed, is paid by, or submitted on CalLink. */
  mine?: boolean;
  /** Only rows an admin has to act on (the "Needs review" chip). */
  review?: boolean;
  /** Substring of "R-<n> subject payee submitter vendors callink#", case-insensitive. */
  search?: string;
  /** Substring of the payee's or the submitter's name, case-insensitive. */
  person?: string;
  /** Substring of any item's vendor, case-insensitive. */
  vendor?: string;
  /** Inclusive bounds on the amount, in dollars. */
  minAmount?: number;
  maxAmount?: number;
  /** Inclusive bounds on the date (submitted to CalLink, else filed), YYYY-MM-DD in Berkeley time. */
  from?: string;
  to?: string;
  /** The school year it falls in, by the year it starts: 2026 is 2026-27. */
  schoolYear?: number;
  source?: "callink" | "starproject";
  projectId?: string;
  subteamId?: string;
};

/** "2026-10-01T05:00:00Z" -> "2026-09-30": the Berkeley calendar day. */
const berkeleyDay = (iso: string) => new Date(iso).toLocaleDateString("en-CA", { timeZone: "America/Los_Angeles" });

/** The page's client-side filters (src/components/finance/FinanceWorkspace.tsx), plus MCP's own. */
export function filterFinanceRows(rows: FinanceRow[], f: FinanceFilter): FinanceRow[] {
  const q = (f.search ?? "").trim().toLowerCase();
  const person = (f.person ?? "").trim().toLowerCase();
  const vendor = (f.vendor ?? "").trim().toLowerCase();
  const min = f.minAmount == null ? null : Math.round(f.minAmount * 100);
  const max = f.maxAmount == null ? null : Math.round(f.maxAmount * 100);
  return rows.filter((r) => {
    if (f.status && r.status.key !== f.status) return false;
    if (f.mine && !r.mine) return false;
    if (f.review && !r.needsAdmin) return false;
    if (q) {
      const hay = `R-${r.number} ${r.subject} ${r.payeeName} ${r.submitterName ?? ""} ${r.vendors} ${r.callinkRequestNumber ?? ""}`;
      if (!hay.toLowerCase().includes(q)) return false;
    }
    if (person && !`${r.payeeName}\n${r.submitterName ?? ""}`.toLowerCase().includes(person)) return false;
    if (vendor && !r.vendors.toLowerCase().includes(vendor)) return false;
    if (min != null && r.amountCents < min) return false;
    if (max != null && r.amountCents > max) return false;
    if (f.from || f.to || f.schoolYear != null) {
      const day = berkeleyDay(r.date);
      if (f.from && day < f.from) return false;
      if (f.to && day > f.to) return false;
      if (f.schoolYear != null && schoolYearOf(r.date) !== f.schoolYear) return false;
    }
    if (f.source && r.source !== f.source) return false;
    if (f.projectId && r.projectId !== f.projectId) return false;
    if (f.subteamId && r.subteamId !== f.subteamId) return false;
    return true;
  });
}

export type FinanceSort = "newest" | "oldest" | "largest" | "smallest";

/** Rows in the order asked for. */
export function sortFinanceRows(rows: FinanceRow[], sort: FinanceSort): FinanceRow[] {
  const by: Record<FinanceSort, (a: FinanceRow, b: FinanceRow) => number> = {
    newest: (a, b) => b.date.localeCompare(a.date),
    oldest: (a, b) => a.date.localeCompare(b.date),
    largest: (a, b) => b.amountCents - a.amountCents,
    smallest: (a, b) => a.amountCents - b.amountCents,
  };
  return [...rows].sort(by[sort]);
}

export type ReceiptInput = { fileName: string; mimeType: string; base64: string };

/** A receipt as a tool takes it: inline base64, or the id of a file uploaded through create_receipt_upload. */
export type ReceiptArg = { fileName?: string; mimeType?: string; base64?: string; uploadId?: string };

/** The bare base64 text: no `data:` URL prefix, no MIME line wrapping. */
export function stripBase64(s: string): string {
  return s.replace(/^data:[^,]*,/, "").replace(/\s+/g, "");
}

/**
 * A base64 receipt as the File the form would have attached. A `data:` URL
 * prefix is tolerated; the bytes are not checked here -- `fileReimbursement`
 * runs `checkReceipt` on the name, size and magic bytes like it does for the
 * browser's upload.
 */
export function receiptToFile(r: ReceiptInput): File {
  const b64 = stripBase64(r.base64);
  const buf = Buffer.from(b64, "base64");
  const bytes = new Uint8Array(buf.byteLength);
  bytes.set(buf);
  return new File([bytes], r.fileName, { type: r.mimeType });
}

/** The multipart body ReimbursementForm.tsx builds: `payload` JSON + `receipt-<i>` files. */
export function buildFilingForm(payload: unknown, receipts: File[]): FormData {
  const form = new FormData();
  form.set("payload", JSON.stringify(payload));
  receipts.forEach((f, i) => form.set(`receipt-${i}`, f));
  return form;
}

/**
 * Each receipt as the File the form would have attached: base64 decoded here, an
 * upload read from ReceiptUpload (the caller's own, uploaded, not expired). Also
 * the upload ids used, to drop once the filing or draft has its copy.
 */
export async function resolveReceipts(userId: string, receipts: ReceiptArg[]): Promise<{ files: File[]; uploadIds: string[] }> {
  const uploadIds = receipts.flatMap((r) => (r.uploadId ? [r.uploadId] : []));
  const uploads = await loadUploads(userId, uploadIds);
  const files = receipts.map((r) =>
    r.uploadId
      ? uploads.get(r.uploadId)!
      : receiptToFile({ fileName: r.fileName ?? "", mimeType: r.mimeType ?? "", base64: r.base64 ?? "" }),
  );
  return { files, uploadIds };
}

// Base64 grows bytes by 4/3; anything longer than a 4 MB file encodes to is
// refused before it is decoded (measured without a data: prefix or line
// wrapping). `checkReceipt` still rules on the decoded size.
const MAX_BASE64 = Math.ceil(MAX_RECEIPT_BYTES / 3) * 4;

// A receipt is either uploaded (uploadId, from create_receipt_upload: the way to
// send a file the agent has on disk) or inline (base64 with its fileName and
// mimeType). Exactly one of the two.
const receiptShape = {
  uploadId: z
    .string()
    .trim()
    .min(1)
    .max(64)
    .optional()
    .describe("A file uploaded through create_receipt_upload (PUT to its uploadUrl first). Use this or base64"),
  fileName: z.string().trim().min(1).max(200).optional().describe(`With base64: name with extension; one of ${RECEIPT_ACCEPT}`),
  mimeType: z.string().trim().min(1).max(100).optional().describe("With base64: application/pdf, image/png or image/jpeg (the bytes are what is checked)"),
  base64: z
    .string()
    .min(1)
    .refine((s) => stripBase64(s).length <= MAX_BASE64, "A receipt must be under 4 MB")
    .optional()
    .describe("The file's bytes, base64 (a data: URL prefix or line wrapping is fine). Use this or uploadId"),
};

const oneSource = (r: ReceiptArg, ctx: z.RefinementCtx) => {
  if (!!r.uploadId === !!r.base64) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Give each receipt either uploadId or base64, not both" });
  else if (r.base64 && (!r.fileName || !r.mimeType)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "A base64 receipt needs fileName and mimeType" });
};

export const receiptSchema = z.object(receiptShape).superRefine(oneSource);

const numberSchema = z.number().int().min(1).describe("The reimbursement's R-number (from list_reimbursements)");

const draftNumberSchema = z.number().int().min(1).describe("The draft's D-number (from list_reimbursement_drafts)");

const draftReceiptsSchema = z
  .array(
    z
      .object({ ...receiptShape, item: z.number().int().min(0).max(MAX_ITEMS - 1).describe("The item it is the receipt for, from 0") })
      .superRefine(oneSource),
  )
  .max(MAX_ITEMS)
  .refine((rs) => new Set(rs.map((r) => r.item)).size === rs.length, "One receipt per item")
  .optional()
  .describe("Receipts by item index; one given for an item replaces the one it had");

async function asDraftReceipts(userId: string, rs: z.infer<typeof draftReceiptsSchema>) {
  const list = rs ?? [];
  const { files, uploadIds } = await resolveReceipts(userId, list);
  return { receipts: list.map((r, i) => ({ item: r.item, file: files[i] })), uploadIds };
}

/** Each row's items (date, vendor, amount, CalLink's type, receipt names), by reimbursement id. */
async function itemsByReimbursement(ids: string[]) {
  const items = await prisma.reimbursementItem.findMany({
    where: { reimbursementId: { in: ids } },
    orderBy: [{ reimbursementId: "asc" }, { position: "asc" }],
    select: {
      reimbursementId: true,
      position: true,
      date: true,
      vendor: true,
      amountCents: true,
      amountText: true,
      type: true,
      comment: true,
      receipts: { select: { fileName: true } },
    },
  });
  const out = new Map<string, object[]>();
  for (const { reimbursementId, receipts, ...it } of items) {
    const list = out.get(reimbursementId) ?? [];
    list.push({ ...it, receipts: receipts.map((r) => r.fileName) });
    out.set(reimbursementId, list);
  }
  return out;
}

async function requireId(number: number): Promise<string> {
  const r = await prisma.reimbursement.findUnique({ where: { number }, select: { id: true } });
  if (!r) throw new Error(`No reimbursement R-${number}`);
  return r.id;
}

async function readDetail(number: number) {
  const detail = await getFinanceDetail(number, await getViewer());
  if (!detail) throw new Error(`No reimbursement R-${number}`);
  return detail;
}

/** At most this much file data in one tool result; the rest is listed, to ask for by item. */
export const MAX_RESULT_FILE_BYTES = 20 * 1024 * 1024;

const RECEIPT_SELECT = {
  id: true,
  fileName: true,
  mimeType: true,
  size: true,
  callinkHref: true,
  fetchRequestedAt: true,
  fetchFailedAt: true,
  fetchError: true,
  blob: { select: { receiptId: true } },
} as const;

async function loadForReceipts(number: number, item: number | undefined) {
  return prisma.reimbursement.findUnique({
    where: { number },
    select: {
      number: true,
      subject: true,
      source: true,
      amountCents: true,
      approvedAmountCents: true,
      callinkRequestNumber: true,
      createdById: true,
      payeeEmail: true,
      submitterEmail: true,
      items: {
        where: item ? { position: item } : {},
        orderBy: { position: "asc" },
        select: {
          position: true,
          date: true,
          vendor: true,
          amountCents: true,
          amountText: true,
          type: true,
          location: true,
          invoice: true,
          comment: true,
          receipts: { orderBy: { createdAt: "asc" }, select: RECEIPT_SELECT },
        },
      },
    },
  });
}

const sleep = (ms: number) => new Promise((res) => setTimeout(res, ms));

/** Is an admin's or PVP's CalLink connected (the worker reads STAR-wide data with one)? */
async function officerConnected(): Promise<boolean> {
  const now = Date.now();
  const rows = await prisma.callinkConnection.findMany({ where: { state: "ok" }, select: { state: true, expiresAt: true, user: { select: { email: true } } } });
  for (const r of rows) if (isConnected(r, now) && ((await isAdmin(r.user.email)) || (await isPvp(r.user.email)))) return true;
  return false;
}

/**
 * Ask the worker for imported receipts we don't hold, and wait (up to
 * FETCH_WAIT_MS) while it brings them in from CalLink. Only these receipts are
 * ever downloaded: nothing is fetched until someone asks. Returns a note when
 * the worker can't be expected to answer.
 */
async function fetchFromCallink(ids: string[]): Promise<string | null> {
  if (ids.length === 0) return null;
  const askedAt = new Date();
  await prisma.receiptFile.updateMany({ where: { id: { in: ids }, blob: null }, data: { fetchRequestedAt: askedAt } });
  const worker = await prisma.workerStatus.findUnique({ where: { id: "callink" }, select: { lastSeenAt: true } });
  if (!worker || Date.now() - worker.lastSeenAt.getTime() > 10 * 60_000) {
    return "The CalLink worker hasn't reported in for over 10 minutes; the receipts are requested and come in once it is back.";
  }
  if (!(await officerConnected())) {
    return "No admin or PVP has their CalLink connected, and the worker reads receipts with one of theirs; the requested receipts come in once one connects on Reimbursements.";
  }
  for (const end = Date.now() + FETCH_WAIT_MS; Date.now() < end; ) {
    await sleep(1500);
    const waiting = await prisma.receiptFile.count({
      where: { id: { in: ids }, blob: null, OR: [{ fetchFailedAt: null }, { fetchFailedAt: { lt: askedAt } }] },
    });
    if (waiting === 0) return null;
  }
  return `Not every requested receipt arrived within ${FETCH_WAIT_MS / 1000} s; they stay requested, so call again in a minute.`;
}

/**
 * A reimbursement's line items and its receipt files, as MCP content: one text
 * block (the items, and for each receipt whether it is attached and why not),
 * then each file, a PDF as an embedded resource, an image as an image. An
 * imported receipt we don't hold yet is downloaded from CalLink for this call
 * and kept. Receipts follow the page's rule: the payee, the filer and admins only.
 */
async function receiptContent(number: number, item: number | undefined) {
  const first = await loadForReceipts(number, item);
  if (!first) throw new Error(`No reimbursement R-${number}`);
  if (item && first.items.length === 0) throw new Error(`R-${number} has no item ${item}`);
  if (!canSeePii(await getViewer(), first)) throw new Error(`Receipts on R-${number} are for its payee, its filer and admins only.`);

  const missing = first.items.flatMap((it) => it.receipts).filter((f) => !f.blob && f.callinkHref);
  const note = await fetchFromCallink(missing.map((f) => f.id));
  const r = missing.length ? (await loadForReceipts(number, item))! : first;

  let budget = MAX_RESULT_FILE_BYTES;
  const files: Exclude<Parameters<typeof rawContent>[0], undefined> = [];
  const items = [];
  for (const it of r.items) {
    const receipts = [];
    for (const f of it.receipts) {
      const blob = f.blob ? await prisma.receiptBlob.findUnique({ where: { receiptId: f.id }, select: { data: true } }) : null;
      let attached: string;
      if (!blob) {
        const failed = f.fetchFailedAt && f.fetchRequestedAt && f.fetchFailedAt >= f.fetchRequestedAt;
        attached = !f.callinkHref
          ? "no: no file is stored for it"
          : failed
            ? `no: the download from CalLink failed (${f.fetchError ?? "unknown error"}); asking again retries it`
            : "no: requested from CalLink, not in yet";
      } else if (blob.data.length > budget) {
        attached = `no: over this result's ${MAX_RESULT_FILE_BYTES / 1024 / 1024} MB of files; ask for item ${it.position} alone`;
      } else {
        budget -= blob.data.length;
        attached = "yes";
        const data = Buffer.from(blob.data).toString("base64");
        if (f.mimeType.startsWith("image/") && isInlineMime(f.mimeType)) files.push({ type: "image", data, mimeType: f.mimeType });
        else files.push({ type: "resource", resource: { uri: `starproject://receipts/${f.id}/${encodeURIComponent(f.fileName)}`, mimeType: f.mimeType, blob: data } });
      }
      receipts.push({ id: f.id, fileName: f.fileName, mimeType: f.mimeType, size: blob?.data.length ?? f.size, attached, callinkUrl: f.callinkHref });
    }
    items.push({ ...it, receipts });
  }
  // eslint-disable-next-line @typescript-eslint/no-unused-vars -- dropped from the summary
  const { createdById: _c, payeeEmail: _p, submitterEmail: _s, items: _i, ...head } = r;
  const summary = { ...head, items, filesAttached: files.length, ...(note ? { note } : {}) };
  return rawContent([{ type: "text", text: JSON.stringify(summary, null, 2) }, ...files]);
}

/** Run one of the finance actions and throw its `error` as the tool's. */
async function act(number: number, run: (id: string) => Promise<{ ok: true } | { error: string }>) {
  const id = await requireId(number);
  const result = await run(id);
  if ("error" in result) throw new Error(result.error);
  return readDetail(number);
}

// Over MCP the reimbursement tools are for admins and PVPs. The actions decide the
// rest: any admin approves, only a PVP sends to CalLink (src/lib/finance/status.ts).
async function requireAdminOrPvp() {
  const user = await getCurrentDbUser();
  if (!(await isAdmin(user.email)) && !(await isPvp(user.email))) throw new Error("Only an admin or a PVP can do that.");
  return user;
}

export const financeTools: ToolModule = (server) => {
  const define = guardedDefine(server, requireAdminOrPvp);
  define(
    "list_reimbursements",
    {
      description:
        "Admins or PVPs (MCP). Every reimbursement, STAR's own and those imported from CalLink, with the display " +
        "status a member sees, payee, submitter, vendors, amount in cents, date, source, and whether it is yours " +
        "(mine) or waiting on an admin (needsAdmin). Filters, all optional and combined with AND: status (a " +
        "display-status key: pending_approval, awaiting_send, approved, submitting, failed, rejected, cancelled, needs_check, " +
        "submitted, callink:<Status> such as callink:Approved), mine, review (needs an admin), search (number, " +
        "subject, payee, submitter, vendors, CalLink #), person (payee or submitter name), vendor, minAmount / " +
        "maxAmount in dollars, from / to (YYYY-MM-DD, Berkeley days), schoolYear (2026 = 2026-27), source " +
        "(callink = imported, starproject = filed here), projectId, subteamId. sort: newest (default), oldest, " +
        "largest, smallest; limit caps the rows returned. withItems adds each row's line items (date, vendor, " +
        "amount, CalLink's type, receipt file names); get_reimbursement has the receipt links. Returns " +
        "{ total, totalCents, rows } where total and totalCents cover every match, before limit.",
      inputSchema: {
        status: z.string().trim().min(1).optional(),
        mine: z.boolean().default(false),
        review: z.boolean().default(false),
        search: z.string().trim().optional(),
        person: z.string().trim().min(1).optional().describe("Part of the payee's or submitter's name"),
        vendor: z.string().trim().min(1).optional().describe("Part of a vendor's name"),
        minAmount: z.number().nonnegative().optional().describe("Dollars, inclusive"),
        maxAmount: z.number().nonnegative().optional().describe("Dollars, inclusive"),
        from: z.string().regex(/^\d{4}-\d{2}-\d{2}$/, "YYYY-MM-DD").optional().describe("On or after this day"),
        to: z.string().regex(/^\d{4}-\d{2}-\d{2}$/, "YYYY-MM-DD").optional().describe("On or before this day"),
        schoolYear: z.number().int().min(2000).max(2100).optional(),
        source: z.enum(["callink", "starproject"]).optional(),
        projectId: z.string().min(1).optional(),
        subteamId: z.string().min(1).optional(),
        sort: z.enum(["newest", "oldest", "largest", "smallest"]).default("newest"),
        limit: z.number().int().min(1).max(1000).optional(),
        withItems: z.boolean().default(false),
      },
      annotations: READ,
    },
    async ({ sort, limit, withItems, ...filter }) => {
      const matched = sortFinanceRows(filterFinanceRows(await listFinanceRows(await getViewer()), filter), sort);
      const page = limit ? matched.slice(0, limit) : matched;
      const items = withItems ? await itemsByReimbursement(page.map((r) => r.id)) : null;
      return {
        total: matched.length,
        totalCents: matched.reduce((n, r) => n + r.amountCents, 0),
        rows: items ? page.map((r) => ({ ...r, items: items.get(r.id) ?? [] })) : page,
      };
    },
  );

  define(
    "get_reimbursement",
    {
      description:
        "Admins or PVPs (MCP). One reimbursement by its R-number, as its card on Reimbursements shows it: fields, items with receipts, the event " +
        "timeline, and `can` (what you may do to it). The payee's address, phone, UID and the receipt links are " +
        "included only for the payee, the filer and admins; everyone else gets them redacted.",
      inputSchema: { number: numberSchema },
      annotations: READ,
    },
    async ({ number }) => readDetail(number),
  );

  define(
    "get_reimbursement_receipts",
    {
      description:
        "Admins or PVPs (MCP). A reimbursement's line items (date, vendor, amount, CalLink's type, location, invoice, " +
        "comment) and the receipt files themselves: a PDF comes back as an embedded resource, an image as an " +
        "image. item (1-6) narrows it to one item. A CalLink receipt not yet held is downloaded from CalLink " +
        "for this call (it can take up to 30 s) and kept; nothing is downloaded unless asked for. Each receipt " +
        "says whether it is attached and, if not, why. Up to 20 MB of files per call. Receipts are for the " +
        "payee, the filer and admins only.",
      inputSchema: {
        number: numberSchema,
        item: z.number().int().min(1).max(MAX_ITEMS).optional().describe("Only this item (its position, 1-6)"),
      },
      annotations: READ,
    },
    async ({ number, item }) => receiptContent(number, item),
  );

  define(
    "get_payee_defaults",
    {
      description:
        "Admins or PVPs (MCP). What the New reimbursement form pre-fills for you: your saved payee profile, else the payee details on " +
        "your newest CalLink request, else your account email and name. `saved` says whether a profile exists; " +
        "`seededFrom` names the CalLink request the values came from.",
      inputSchema: {},
      annotations: READ,
    },
    async () => getProfileDefaults(await getCurrentDbUser()),
  );

  define(
    "create_receipt_upload",
    {
      description:
        "Admins or PVPs (MCP). Upload receipt files directly instead of inlining them as base64. Returns `count` one-time upload " +
        "links (open 15 minutes). PUT each file's raw bytes to its uploadUrl, e.g. `curl -sS -T receipt.pdf \"<uploadUrl>\"` " +
        "(optionally add &name=<file name> to the URL); the reply says the name, type and size it was kept as. Then name the " +
        "uploadId in a receipt of file_reimbursement, draft_reimbursement or update_reimbursement_draft. PDF, PNG or JPEG under " +
        "4 MB, checked by its bytes. One file per link; only you can use your uploads, and each is deleted once filed.",
      inputSchema: {
        count: z.number().int().min(1).max(MAX_UPLOADS_PER_CALL).optional().describe("How many links (one per receipt); default 1"),
      },
      annotations: WRITE,
    },
    async ({ count }) => {
      const uploads = await mintUploads((await getCurrentDbUser()).id, count ?? 1);
      return { uploads, method: "PUT", maxBytes: MAX_RECEIPT_BYTES, example: `curl -sS -T receipt.pdf "${uploads[0].uploadUrl}"` };
    },
  );

  define(
    "file_reimbursement",
    {
      description:
        "Admins or PVPs (MCP). File a reimbursement, exactly as the New reimbursement form does. It goes straight into the CalLink " +
        "queue (approved) and the worker files it on CalLink under your own CalLink account, once you have connected it on " +
        `Reimbursements (get_callink_connection says whether you have); approving it is CalLink's. 1 to ${MAX_ITEMS} items, each with its receipt in \`receipts\` at the ` +
        "same index (PDF, PNG or JPEG under 4 MB, checked by its bytes): a file on disk goes up through create_receipt_upload " +
        "and is named by uploadId; base64 inline still works. Amounts are text like \"12.34\"; the " +
        "total is their sum. saveProfile (default true) remembers the payee details as your profile. Returns the " +
        "new R-number and the reimbursement. bomItemIds (ids from list_bom) marks the BOM lines this filing pays back.",
      inputSchema: {
        ...reimbursementInputSchema.innerType().shape,
        receipts: z.array(receiptSchema).min(1).max(MAX_ITEMS).describe("One per item, in item order"),
      },
      annotations: WRITE,
    },
    async ({ receipts, ...payload }) => {
      if (receipts.length !== payload.items.length) {
        throw new Error(`Attach one receipt per item: ${payload.items.length} item(s), ${receipts.length} receipt(s).`);
      }
      const user = await getCurrentDbUser();
      const { files, uploadIds } = await resolveReceipts(user.id, receipts);
      const result = await fileReimbursement(user, buildFilingForm(payload, files));
      if ("error" in result) {
        const fields = Object.entries(result.fieldErrors ?? {}).map(([k, v]) => `${k}: ${v}`);
        throw new Error([result.error, ...fields].join(" -- "));
      }
      await consumeUploads(user.id, uploadIds);
      return { number: result.number, reimbursement: await readDetail(result.number) };
    },
  );

  define(
    "list_reimbursement_drafts",
    {
      description:
        "Admins or PVPs (MCP). Your reimbursement drafts (only yours), last changed first: the fields so far, the receipts attached by " +
        "item index, and `problems`, everything still missing before it can be filed (empty when `ready`).",
      inputSchema: {},
      annotations: READ,
    },
    async () => listDrafts((await getCurrentDbUser()).id),
  );

  define(
    "get_reimbursement_draft",
    {
      description: "Admins or PVPs (MCP). One of your drafts by its D-number, with its fields, receipts and what is still missing (`problems`).",
      inputSchema: { number: draftNumberSchema },
      annotations: READ,
    },
    async ({ number }) => getDraft((await getCurrentDbUser()).id, number),
  );

  define(
    "draft_reimbursement",
    {
      description:
        "Admins or PVPs (MCP). Start a reimbursement draft: any of file_reimbursement's fields, as many as are known, plus receipts by " +
        "item index. Nothing is filed and nobody else sees it. Values are checked as the form would check them " +
        "(an email must look like one) but nothing is required yet; `problems` in the result lists what filing " +
        "still needs. get_payee_defaults has the payee details the form would pre-fill. Returns the draft (D-number).",
      inputSchema: { ...draftPatchShape, receipts: draftReceiptsSchema },
      annotations: WRITE,
    },
    async ({ receipts, ...patch }) => {
      const user = await getCurrentDbUser();
      const r = await asDraftReceipts(user.id, receipts);
      const draft = await createDraft(user.id, patch, r.receipts);
      await consumeUploads(user.id, r.uploadIds);
      return draft;
    },
  );

  define(
    "update_reimbursement_draft",
    {
      description:
        "Admins or PVPs (MCP). Change one of your drafts. Fields given replace the draft's (payee merges field by field; items replaces " +
        "the whole list), fields left out stay. receipts sets the receipt for those item indexes; removeReceipts " +
        "drops the ones at those indexes. Returns the draft with what is still missing.",
      inputSchema: {
        number: draftNumberSchema,
        ...draftPatchShape,
        receipts: draftReceiptsSchema,
        removeReceipts: z.array(z.number().int().min(0)).max(50).optional().describe("Item indexes whose receipt to drop"),
      },
      annotations: WRITE,
    },
    async ({ number, receipts, removeReceipts, ...patch }) => {
      const user = await getCurrentDbUser();
      const r = await asDraftReceipts(user.id, receipts);
      const draft = await updateDraft(user.id, number, patch, r.receipts, removeReceipts ?? []);
      await consumeUploads(user.id, r.uploadIds);
      return draft;
    },
  );

  define(
    "file_reimbursement_draft",
    {
      description:
        "Admins or PVPs (MCP). File one of your drafts, exactly as file_reimbursement does (queued for CalLink, to be filed under your " +
        "own CalLink account), then delete the draft. Refused, with the list, while the draft " +
        "has problems. Returns the new R-number and the reimbursement.",
      inputSchema: { number: draftNumberSchema },
      annotations: WRITE,
    },
    async ({ number }) => {
      const filed = await fileDraft(await getCurrentDbUser(), number);
      return { number: filed.number, reimbursement: await readDetail(filed.number) };
    },
  );

  define(
    "delete_reimbursement_draft",
    {
      description: "Admins or PVPs (MCP). Throw away one of your drafts and its receipts.",
      inputSchema: { number: draftNumberSchema },
      annotations: DESTRUCTIVE,
    },
    async ({ number }) => {
      await deleteDraft((await getCurrentDbUser()).id, number);
      return { deleted: `D-${number}` };
    },
  );

  define(
    "send_reimbursement",
    {
      description:
        "Its filer, an admin or a PVP. Send a reimbursement that was never sent (pending_approval or awaiting_send, from before " +
        "filing went straight to CalLink): it is queued (approved), and the worker files it on CalLink under YOUR own CalLink " +
        "account (MISC-STAR) once you have connected it. Returns the refreshed reimbursement.",
      inputSchema: { number: numberSchema },
      annotations: WRITE,
    },
    async ({ number }) => act(number, (id) => sendReimbursement(id)),
  );

  define(
    "reject_reimbursement",
    {
      description:
        "Admins or PVPs. Reject a pending_approval or awaiting_send reimbursement with a reason the member sees (required, under 1000 " +
        "characters). Final: a rejected reimbursement cannot be reopened.",
      inputSchema: {
        number: numberSchema,
        note: z.string().trim().min(1, "Say why it's rejected").max(1000).describe("Why; shown to the member"),
      },
      annotations: DESTRUCTIVE,
    },
    async ({ number, note }) => act(number, (id) => rejectReimbursement(id, note)),
  );

  define(
    "retry_reimbursement",
    {
      description:
        "Its filer, an admin or a PVP. Put a failed filing back in the CalLink queue (failed -> approved) and clear its last " +
        "error; the worker files it under YOUR own CalLink account once you have connected it.",
      inputSchema: { number: numberSchema },
      annotations: WRITE,
    },
    async ({ number }) => act(number, (id) => retryReimbursement(id)),
  );

  define(
    "cancel_reimbursement",
    {
      description:
        "Admins or PVPs (MCP). Cancel a reimbursement before it reaches CalLink: one not sent yet, queued (approved) or " +
        "failed; not once the worker is filing it. Its filer, an admin or a PVP. Final.",
      inputSchema: { number: numberSchema },
      annotations: DESTRUCTIVE,
    },
    async ({ number }) => act(number, (id) => cancelReimbursement(id)),
  );

  define(
    "bulk_set_reimbursement_status",
    {
      description:
        "Admins or PVPs (MCP). The Reimbursements list's Set status on several at once, by R-number: send " +
        "(pending_approval or awaiting_send) or retry (failed), both queued to be filed under YOUR own CalLink account; " +
        "reject (pending_approval or awaiting_send; note required, every member sees it) or cancel (pending_approval, " +
        "awaiting_send, approved, failed). Each goes through the single-reimbursement action; one that can't move is listed in failed and " +
        "the rest still move. Reject and cancel are final. Returns { done, failed: [{ number, error }] }.",
      inputSchema: {
        numbers: z.array(numberSchema).min(1).max(200),
        action: z.enum(BULK_ACTIONS as [string, ...string[]]),
        note: z.string().trim().min(1).max(1000).optional().describe("Why; required for reject, shown to each member"),
      },
      annotations: DESTRUCTIVE,
    },
    async ({ numbers, action, note }) => {
      const found = await prisma.reimbursement.findMany({ where: { number: { in: numbers } }, select: { id: true, number: true } });
      const missing = numbers.filter((n) => !found.some((r) => r.number === n));
      const res = await bulkSetReimbursementStatus(
        found.map((r) => r.id),
        action as (typeof BULK_ACTIONS)[number],
        note,
      );
      if ("error" in res) throw new Error(res.error);
      return { ...res, failed: [...res.failed, ...missing.map((number) => ({ number, error: `There is no R-${number}.` }))] };
    },
  );

  define(
    "resolve_needs_check",
    {
      description:
        "Admins only. A filing the worker could not confirm (status submitting, needsCheck): record what you found " +
        "on CalLink by searching its [STAR R-n] tag. filed: true marks it submitted (the next scrape links it); " +
        "filed: false marks it failed, for its filer or an officer to retry.",
      inputSchema: {
        number: numberSchema,
        filed: z.boolean().describe("true if the request is on CalLink, false if it is not"),
      },
      annotations: WRITE,
    },
    async ({ number, filed }) => act(number, (id) => resolveNeedsCheck(id, filed)),
  );

  define(
    "tag_reimbursement",
    {
      description:
        "Admins or PVPs (MCP). Say what a reimbursement was for, the project and subteam the Finance tab's spending " +
        "breakdown files it under. Admins or whoever filed it. A field left out stays; null or empty clears it.",
      inputSchema: {
        number: numberSchema,
        projectId: z.string().nullable().optional(),
        subteamId: z.string().nullable().optional(),
      },
      annotations: WRITE,
    },
    async ({ number, projectId, subteamId }) => act(number, (id) => tagReimbursement(id, { projectId, subteamId })),
  );

  define(
    "get_callink_connection",
    {
      description:
        "Your own CalLink connection, as the card on Reimbursements shows it: the CalNet ID it is signed in as, its state " +
        "(connected until expiresAt, a sign-in under way, expired or failed with why), and how many of your reimbursements " +
        "are queued for it. What you file or send goes to CalLink under this account. Connecting needs your CalNet passphrase " +
        "and a Duo push, so it is done on the Reimbursements page, never through MCP.",
      inputSchema: {},
      annotations: READ,
    },
    async () => {
      const user = await getCurrentDbUser();
      const [c, queued] = await Promise.all([
        prisma.callinkConnection.findUnique({ where: { userId: user.id } }),
        prisma.reimbursement.count({ where: { status: "approved", filerId: user.id } }),
      ]);
      return {
        calnetId: c?.calnetId ?? null,
        state: connectionView(c, Date.now()),
        connected: isConnected(c, Date.now()),
        expiresAt: c?.expiresAt?.toISOString() ?? null,
        queued,
      };
    },
  );

  define(
    "disconnect_callink",
    {
      description:
        "Disconnect your own CalLink: the worker forgets your session within a minute. Anything you queued waits until you " +
        "connect again on Reimbursements.",
      inputSchema: {},
      annotations: DESTRUCTIVE,
    },
    async () => {
      const result = await disconnectCallink();
      if ("error" in result) throw new Error(result.error);
      return { ok: true };
    },
  );

  define(
    "get_worker_status",
    {
      description:
        "Admins only. The CalLink worker's last report (the Reimbursements banner): last seen and last read of CalLink's " +
        "history (`worker`, null when it has never reported in), and every member's CalLink connection: who, the CalNet ID, " +
        "state and when it runs out.",
      inputSchema: {},
      annotations: READ,
    },
    async () => {
      await requireAdmin();
      const now = Date.now();
      const [worker, connections] = await Promise.all([
        prisma.workerStatus.findUnique({ where: { id: "callink" } }),
        prisma.callinkConnection.findMany({ include: { user: { select: { email: true } } } }),
      ]);
      return {
        worker,
        connections: connections.map((c) => ({
          email: c.user.email,
          calnetId: c.calnetId,
          connected: isConnected(c, now),
          state: connectionView(c, now),
          expiresAt: c.expiresAt?.toISOString() ?? null,
          checkedAt: c.checkedAt?.toISOString() ?? null,
        })),
      };
    },
  );
};
