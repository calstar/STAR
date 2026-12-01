// One CalLink session per STARProject member who connected theirs. Each is its own
// browser context in one Chromium, kept on disk as cookies only (Playwright's
// storage state, mode 600) so a restart doesn't sign everyone out. No passphrase
// is ever stored: a member connects again when CalLink's 24 h login runs out.
import fs from 'node:fs';
import path from 'node:path';
import { SESSIONS, log, sessionAlive, sessionExpiresAt } from './callink.mjs';

// STARProject's user ids are cuids; anything else never becomes a file name.
const ID = /^[a-z0-9]{8,40}$/i;
// A replaced context may be mid-filing; close it once any lease would have run out.
const RETIRE_MS = 16 * 60_000;

export class Sessions {
  constructor(browser, dir = SESSIONS) {
    this.browser = browser;
    this.dir = dir;
    /** userId -> { ctx, alive, expiresAt } */
    this.map = new Map();
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  }

  file(userId) {
    if (!ID.test(userId)) throw new Error(`not a user id: ${JSON.stringify(userId).slice(0, 40)}`);
    return path.join(this.dir, `${userId}.json`);
  }

  /** Reopen every session saved before a restart. */
  async loadAll() {
    for (const f of fs.readdirSync(this.dir)) {
      const userId = f.replace(/\.json$/, '');
      if (!f.endsWith('.json') || !ID.test(userId)) continue;
      try {
        const ctx = await this.browser.newContext({ storageState: this.file(userId) });
        this.map.set(userId, { ctx, alive: false, expiresAt: null });
      } catch (e) {
        log(`session ${userId}: unreadable, dropping it: ${e.message}`);
        fs.rmSync(this.file(userId), { force: true });
      }
    }
    return this.map.size;
  }

  /** A context to sign in with: the member's saved cookies when there are any (Duo may
   * remember the browser), else empty. Not in use until `adopt`. */
  async scratch(userId) {
    const f = this.file(userId);
    return this.browser.newContext(fs.existsSync(f) ? { storageState: f } : {});
  }

  /** A signed-in context becomes the member's session. */
  async adopt(userId, ctx) {
    await this.save(userId, ctx);
    const old = this.map.get(userId);
    this.map.set(userId, { ctx, alive: true, expiresAt: await sessionExpiresAt(ctx) });
    if (old && old.ctx !== ctx) setTimeout(() => old.ctx.close().catch(() => {}), RETIRE_MS).unref();
  }

  async save(userId, ctx) {
    const state = await ctx.storageState();
    const f = this.file(userId);
    fs.writeFileSync(`${f}.tmp`, JSON.stringify(state), { mode: 0o600 });
    fs.renameSync(`${f}.tmp`, f);
  }

  /** Forget a member's session (they disconnected, or STARProject no longer knows them). */
  async drop(userId) {
    const s = this.map.get(userId);
    this.map.delete(userId);
    fs.rmSync(this.file(userId), { force: true });
    if (s) await s.ctx.close().catch(() => {});
  }

  /** Check every session against CalLink and save its cookies (CalLink refreshes some as
   * it's used). Returns what STARProject's heartbeat wants. */
  async check() {
    const out = [];
    for (const [userId, s] of this.map) {
      s.alive = await sessionAlive(s.ctx).catch(() => false);
      s.expiresAt = s.alive ? await sessionExpiresAt(s.ctx) : null;
      if (s.alive) await this.save(userId, s.ctx).catch(e => log(`session ${userId}: save failed: ${e.message}`));
      out.push({ userId, alive: s.alive, expiresAt: s.expiresAt?.toISOString() ?? null });
    }
    return out;
  }

  ctx(userId) {
    const s = this.map.get(userId);
    return s?.alive ? s.ctx : null;
  }

  alive() {
    return [...this.map].filter(([, s]) => s.alive).map(([id]) => id);
  }

  /** A live session that may read all of STAR's requests (an officer's: STARProject
   * names them), preferring `first`. Null when no officer is connected. */
  reader(readers, first = null) {
    const ids = first && readers.includes(first) ? [first, ...readers] : readers;
    for (const id of ids) {
      const ctx = this.ctx(id);
      if (ctx) return ctx;
    }
    return null;
  }

  async closeAll() {
    for (const s of this.map.values()) await s.ctx.close().catch(() => {});
  }
}
