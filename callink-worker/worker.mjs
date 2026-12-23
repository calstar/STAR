// Files STARProject reimbursements on CalLink, each under the CalLink account of the
// member who sent it, and keeps STARProject's copy of CalLink current. Runs until stopped.
//
//   node worker.mjs            # dry: builds and checks each form, files nothing, hands jobs back
//   node worker.mjs --live     # files them
//   node worker.mjs --once     # one pass (claim at most one job), then exit
//
// Members connect their own CalLink on /reimbursements: STARProject hands this worker
// their CalNet ID and passphrase for that one sign-in, Duo pushes to their phone, and
// only the resulting cookies are kept (lib/sessions.mjs), until CalLink's 24 h runs out.
//
// Never files anything twice. Before posting it looks for the request's [STAR R-n] tag
// on CalLink; a journal entry written before the final POST means a crash at any point
// is reported honestly on restart ("maybe filed" goes to an admin, not back in the queue).
import { chromium } from 'playwright';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { starproject } from './lib/api.mjs';
import { accountProbes } from './lib/accounts.mjs';
import { BASE, ORG, RUNS, SessionExpired, brief, get, getJson, listAll, log } from './lib/callink.mjs';
import { MaybeFiled, NotFiled, fileRequest } from './lib/file.mjs';
import { signIn } from './lib/login.mjs';
import { findByTag } from './lib/match.mjs';
import { scrapeAll } from './lib/scrape.mjs';
import { Sessions } from './lib/sessions.mjs';
import { validateRequest } from './request.mjs';

const live = process.argv.includes('--live');
const once = process.argv.includes('--once');
const POLL_MS = 60_000;
const SCRAPE_EVERY_MS = 24 * 3600_000;
const ACCOUNTS_EVERY_MS = 3600_000;
const LOGIN_POLL_MS = 10_000;
// Receipts someone asked for (MCP), downloaded per check, one at a time; checked every LOGIN_POLL_MS.
const RECEIPT_BATCH = 25;

// Deployed before it's configured (auto-deploy brings up the whole stack), it waits
// rather than crash-looping under `restart: unless-stopped`.
let api;
for (;;) {
  try {
    api = starproject();
    break;
  } catch (e) {
    log(`not configured, waiting: ${brief(e)}`);
    if (once) process.exit(1);
    await new Promise(res => setTimeout(res, 3600_000));
  }
}
const JOURNAL = path.join(RUNS, 'jobs');
const STATE = path.join(RUNS, 'worker-state.json');
fs.mkdirSync(JOURNAL, { recursive: true });

const sleep = ms => new Promise(res => setTimeout(res, ms));
const state = () => (fs.existsSync(STATE) ? JSON.parse(fs.readFileSync(STATE, 'utf8')) : {});
const saveState = s => fs.writeFileSync(STATE, JSON.stringify(s));

// ---- the journal: what we know about a filing, on disk before and after the POST ------

const journalPath = id => path.join(JOURNAL, `${id}.json`);
const journal = (id, entry) => fs.writeFileSync(journalPath(id), JSON.stringify({ id, at: new Date().toISOString(), ...entry }));

/** Report a journalled outcome; the entry goes once STARProject has it. */
async function report(id, body) {
  for (let attempt = 1; ; attempt++) {
    try {
      await api.result(id, body);
      fs.rmSync(journalPath(id), { force: true });
      return;
    } catch (e) {
      // 409: STARProject already moved on (e.g. reported before a crash); nothing to send.
      if (e.status === 409 || e.status === 404) {
        log(`job ${id}: ${brief(e)}; dropping the journal entry`);
        fs.rmSync(journalPath(id), { force: true });
        return;
      }
      if (attempt >= 5) throw e;
      log(`job ${id}: report failed (${brief(e)}), retrying`);
      await sleep(5000 * attempt);
    }
  }
}

/** On start: settle anything a previous run left half done. */
async function replayJournal() {
  for (const f of fs.readdirSync(JOURNAL)) {
    const j = JSON.parse(fs.readFileSync(path.join(JOURNAL, f), 'utf8'));
    log(`job ${j.id}: found "${j.state}" from a previous run`);
    if (j.state === 'filed') await report(j.id, { ok: true, callinkId: j.callinkId, callinkRequestNumber: j.requestNumber });
    else if (j.state === 'not-filed') await report(j.id, { ok: false, filed: false, error: j.error });
    else await report(j.id, { ok: false, filed: 'unknown', error: `the worker stopped while filing (${j.state}); check CalLink for ${j.tag}` });
  }
}

// ---- jobs -------------------------------------------------------------------------------

/** An earlier filing's lease ran out. Look for it on CalLink; never file it again. */

// ---- jobs -------------------------------------------------------------------------------

class CantCheck extends Error {}

/** CalLink's newest requests, read with the filer's own session if it may list them,
 * else an officer's. Looking for a request's tag is what keeps a filing from happening
 * twice, so with neither this throws rather than guess. */
async function recentRequests(filerId) {
  const tried = new Set();
  for (const ctx of [sessions.ctx(filerId), sessions.reader(readers)]) {
    if (!ctx || tried.has(ctx)) continue;
    tried.add(ctx);
    try {
      return await listAll(ctx, { limit: 100, quiet: true });
    } catch (e) {
      log(`listing CalLink requests failed (${brief(e)}); trying another session`);
    }
  }
  throw new CantCheck('could not read CalLink\'s request list to check for an earlier filing; an officer (admin or PVP) needs to connect CalLink');
}

/** An earlier filing's lease ran out. Look for it on CalLink; never file it again. */
async function reconcile(job) {
  let rows;
  try {
    rows = await recentRequests(job.filerId);
  } catch (e) {
    // Can't look yet: leave the lease to run out again and retry then.
    log(`R-${job.number}: reconcile postponed: ${brief(e)}`);
    return;
  }
  const hits = findByTag(rows, job.tag);
  log(`R-${job.number}: reconcile, ${hits.length} on CalLink with ${job.tag}`);
  if (hits.length === 1) await report(job.id, { ok: true, callinkId: hits[0].id, callinkRequestNumber: String(hits[0].requestNumber) });
  else if (hits.length === 0) await report(job.id, { ok: false, filed: false, error: `not on CalLink (searched for ${job.tag}) after the worker stopped mid-filing` });
  else await report(job.id, { ok: false, filed: 'unknown', error: `${hits.length} CalLink requests carry ${job.tag}` });
}

async function file(claimed) {
  const { job, request, receipts } = claimed;
  const ctx = sessions.ctx(job.filerId);
  if (!ctx) {
    // Its session lapsed between the heartbeat and the claim: hand it back for later.
    log(`R-${job.number}: the filer's CalLink session is gone; handing it back`);
    await api.release(job.id);
    return 'released';
  }
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `callink-R${job.number}-`));
  try {
    // Already there? (A filing STARProject never heard about.) Then it is filed.
    let rows;
    try {
      rows = await recentRequests(job.filerId);
    } catch (e) {
      return report(job.id, { ok: false, filed: false, error: brief(e) });
    }
    const existing = findByTag(rows, job.tag);
    if (existing.length) {
      log(`R-${job.number}: already on CalLink as ${existing.map(r => r.requestNumber).join(', ')}; not filing again`);
      if (existing.length === 1) return report(job.id, { ok: true, callinkId: existing[0].id, callinkRequestNumber: String(existing[0].requestNumber) });
      return report(job.id, { ok: false, filed: 'unknown', error: `${existing.length} CalLink requests already carry ${job.tag}` });
    }

    for (const f of receipts) fs.writeFileSync(path.join(dir, f.fileName), await api.receipt(f.url), { mode: 0o600 });
    let checked;
    try {
      checked = validateRequest(structuredClone(request), dir);
    } catch (e) {
      return report(job.id, { ok: false, filed: false, error: brief(e) });
    }

    if (!live) {
      const { built } = await fileRequest(ctx, checked, { submit: false });
      log(`R-${job.number}: dry run, ${built.pairs.length} fields checked; handing it back`);
      await api.release(job.id);
      return 'released';
    }

    journal(job.id, { state: 'posting', tag: job.tag });
    log(`R-${job.number}: filing "${request.subject}" for $${checked.total.toFixed(2)}`);
    try {
      const { filed } = await fileRequest(ctx, checked, { submit: true });
      journal(job.id, { state: 'filed', tag: job.tag, ...filed });
      log(`R-${job.number}: filed${filed.callinkId ? ` as CalLink ${filed.requestNumber}` : ''}`);
      await report(job.id, { ok: true, callinkId: filed.callinkId, callinkRequestNumber: filed.requestNumber });
    } catch (e) {
      if (e instanceof NotFiled) {
        journal(job.id, { state: 'not-filed', tag: job.tag, error: brief(e) });
        log(`R-${job.number}: not filed: ${brief(e)}`);
        await report(job.id, { ok: false, filed: false, error: brief(e) });
      } else {
        // MaybeFiled, or anything unexpected once the POST may have gone out.
        journal(job.id, { state: 'maybe', tag: job.tag, error: brief(e) });
        log(`R-${job.number}: ${e instanceof MaybeFiled ? 'maybe filed' : 'error while filing'}: ${brief(e)}`);
        await report(job.id, { ok: false, filed: 'unknown', error: brief(e) });
      }
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

// ---- "Connect CalLink" ----------------------------------------------------------------------

const signingIn = new Set();
/** Counts finished sign-ins, so the idle wait can go round at once after one. */
let signInsDone = 0;

/** Sign a member in, in the background (Duo waits up to 2 minutes; filing carries on
 * meanwhile), and tell STARProject how it goes. The passphrase lives only in this
 * call's arguments. */
function connect({ userId, calnetId, password }) {
  if (signingIn.has(userId)) return;
  signingIn.add(userId);
  const label = `connect ${calnetId}:`;
  const tell = (state, extra) => api.reportLogin(userId, state, extra).catch(e => log(label, 'report failed:', brief(e)));
  (async () => {
    let ctx;
    try {
      ctx = await sessions.scratch(userId);
      // A fresh CalLink login (a new 24 h), whatever this browser had before.
      await ctx.clearCookies({ domain: /callink\.berkeley\.edu$/ });
      const res = await signIn(ctx, { username: calnetId, password, label, onDuo: ({ code }) => tell('waiting_duo', { duoCode: code }) });
      if (!res.ok) {
        log(label, 'failed:', res.note);
        await tell('failed', { note: res.note });
        await ctx.close();
        return;
      }
      await sessions.adopt(userId, ctx);
      const expiresAt = sessions.map.get(userId)?.expiresAt;
      log(label, `connected${expiresAt ? ` until ${expiresAt.toISOString()}` : ''}`);
      await tell('ok', { expiresAt: expiresAt?.toISOString() ?? null });
    } catch (e) {
      log(label, 'error:', brief(e));
      await tell('failed', { note: `the worker hit an error: ${brief(e)}` });
      await ctx?.close().catch(() => {});
    } finally {
      signingIn.delete(userId);
      signInsDone++;
      wake();
    }
  })();
}

/** Ask STARProject what's waiting: start any sign-ins members asked for, and say
 * whether a job is ready to claim. */
async function pollServer() {
  const p = await api.poll().catch(e => { log('poll failed:', brief(e)); return { logins: [], work: false }; });
  for (const l of p.logins) connect(l);
  return p;
}

// ---- STAR-wide reads, with an officer's session ---------------------------------------------

async function scrapeAndPush(ctx) {
  log('nightly scrape');
  const { records, listedIds, failedIds } = await scrapeAll(ctx, { cached: true });
  const out = await api.pushScrape(records, failedIds.length ? null : listedIds);
  log(`pushed scrape: ${JSON.stringify({ ...out, failed: out.failed.length })}`);
  saveState({ ...state(), lastScrapeAt: new Date().toISOString(), accountProbes: accountProbes(records) });
  await refreshAccounts(ctx).catch(e => log('account balances failed:', brief(e)));
}

/** STAR's CalLink balances for the Finance tab: the detail of the newest request on
 * each account the last scrape saw, plus the newest request overall (a few GETs). */
async function refreshAccounts(ctx) {
  const asOf = new Date().toISOString();
  // Stamped first, so a failure waits an hour like a success instead of retrying each poll.
  saveState({ ...state(), lastAccountsAt: asOf });
  const ids = new Set(Object.values(state().accountProbes ?? {}));
  const [newest] = await listAll(ctx, { limit: 1, quiet: true });
  if (newest) ids.add(newest.id);
  const accounts = new Map();
  for (const id of ids) {
    const a = (await getJson(ctx, `/api/finance/${ORG}/requests/purchase/${id}/`)).financeAccount;
    if (a && Number.isInteger(a.id)) accounts.set(a.id, a);
  }
  if (accounts.size) {
    const out = await api.accounts([...accounts.values()], asOf);
    log(`reported ${accounts.size} CalLink account balance${accounts.size > 1 ? 's' : ''} (${out.updated} updated)`);
  }
}

/** Download the imported receipts someone has asked STARProject for (the MCP
 * get_reimbursement_receipts tool) and hand it the bytes. Only what was asked for:
 * nothing is downloaded in bulk. Read-only on CalLink, so a dry run does it too.
 * Returns how many it was offered. */
async function fetchReceipts(ctx) {
  const { receipts } = await api.missingReceipts(RECEIPT_BATCH);
  let got = 0;
  for (const r of receipts) {
    if (stopping) break;
    // Only ever CalLink: a signed-in browser goes nowhere else.
    if (new URL(r.href).origin !== new URL(BASE).origin) {
      await api.receiptFailed(r.id, 'not a CalLink address');
      continue;
    }
    const res = await get(ctx, r.href);
    if (res.status() >= 300 && res.status() < 400) throw new SessionExpired('receipt download');
    if (res.status() !== 200) {
      await api.receiptFailed(r.id, `CalLink answered ${res.status()}`);
      continue;
    }
    await api.putReceipt(r.id, await res.body());
    got++;
  }
  if (receipts.length) log(`receipts: downloaded ${got} of ${receipts.length} requested`);
  return receipts.length;
}

const receiptsFailed = e => log('receipt downloads failed:', brief(e));

/** Report every session to STARProject and drop the ones it no longer wants. */
async function heartbeat() {
  const states = await sessions.check();
  const out = await api.heartbeat({ sessions: states, lastScrapeAt: state().lastScrapeAt ?? null }).catch(e => {
    log('heartbeat failed:', brief(e));
    return null;
  });
  if (!out) return;
  readers = Array.isArray(out.readers) ? out.readers : [];
  const keep = new Set(Array.isArray(out.keep) ? out.keep : []);
  for (const userId of [...sessions.map.keys()]) {
    if (keep.has(userId) || signingIn.has(userId)) continue;
    log(`session ${userId}: disconnected in STARProject; forgetting it`);
    await sessions.drop(userId);
  }
}

// ---- the loop -----------------------------------------------------------------------------

log(`worker starting (${live ? 'LIVE: files on CalLink' : 'dry run'}${once ? ', one pass' : ''})`);
await replayJournal();
const browser = await chromium.launch({ headless: true });
const sessions = new Sessions(browser);
log(`${await sessions.loadAll()} saved CalLink session(s)`);
/** Officers' user ids, from the last heartbeat: their sessions read all of STAR's requests. */
let readers = [];
let stopping = false;
let wake = () => {};
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { stopping = true; wake(); log(`${sig}: finishing the current step`); });
const nap = ms => new Promise(res => { const t = setTimeout(res, ms); wake = () => { clearTimeout(t); res(); }; });
// Wait between passes, but stop waiting the moment we're asked to stop, start a
// member's sign-in within seconds (and go round at once when one finishes, to report
// it and file what was waiting on it), with `wakeForWork` go round at once when a
// job is waiting, and bring in receipts someone is waiting on over MCP.
async function idle(ms, { wakeForWork = false } = {}) {
  for (const end = Date.now() + ms; !stopping && Date.now() < end; ) {
    const done = signInsDone;
    await nap(Math.min(LOGIN_POLL_MS, end - Date.now()));
    if (stopping || once) continue;
    if (signInsDone !== done) return;
    const polled = await pollServer();
    if (wakeForWork && polled.work) return;
    const reader = sessions.reader(readers);
    if (reader) await fetchReceipts(reader).catch(receiptsFailed);
  }
}

try {
  while (!stopping) {
    if (!once) await pollServer();
    await heartbeat();

    const reader = sessions.reader(readers);
    if (reader && !once) {
      const last = state().lastScrapeAt;
      // A state from before account balances has no probes yet: scrape now to find them.
      if (!last || !state().accountProbes || Date.now() - new Date(last).getTime() > SCRAPE_EVERY_MS) {
        await scrapeAndPush(reader).catch(e => {
          log('scrape failed:', brief(e));
          // Not again every poll: the next try is the nightly one.
          if (last) saveState({ ...state(), accountProbes: state().accountProbes ?? {} });
        });
      }
      const lastAccounts = state().lastAccountsAt;
      if (!lastAccounts || Date.now() - new Date(lastAccounts).getTime() > ACCOUNTS_EVERY_MS) {
        await refreshAccounts(reader).catch(e => log('account balances failed:', brief(e)));
      }
      await fetchReceipts(reader).catch(receiptsFailed);
    }

    const filers = sessions.alive();
    const claimed = filers.length ? await api.claim(filers).catch(e => { log('claim failed:', brief(e)); return null; }) : null;
    if (claimed?.kind === 'reconcile') await reconcile(claimed.job);
    const released = claimed?.kind === 'file' && (await file(claimed)) === 'released';
    if (once) break;
    // A dry run hands the job back, so the next claim is the same job: wait a poll
    // rather than claim and release it every second.
    // Live, a job that turns up while waiting is claimed within LOGIN_POLL_MS; a dry
    // run doesn't wake for one, or it would wake for the job it just handed back.
    if (!claimed || released) await idle(POLL_MS, { wakeForWork: live });
  }
} catch (e) {
  log('worker error:', brief(e));
  process.exitCode = 1;
} finally {
  await sessions.closeAll();
  await browser.close();
}
