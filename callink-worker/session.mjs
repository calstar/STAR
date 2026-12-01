// CalLink session for the hand-run tools (submit.mjs, scrape.mjs, push.mjs, tools/):
// sign the local browser profile in through CalNet + Duo push, and report whether it
// still reaches the CalLink form. The worker doesn't use this profile: it keeps one
// signed-in session per STARProject member, connected from /reimbursements.
//
//   node session.mjs login   # sign in if needed; waits for you to approve the Duo push
//   node session.mjs login --fresh  # sign in again even if signed in (renews the 24 h);
//                                   # keeps the old session if the new sign-in fails
//   node session.mjs check   # no sign-in; appends ok/expired to the session log
//
// Credentials come from $CALLINK_ENV (default ~/.config/star/callink.env):
//   CALNET_USERNAME=...
//   CALNET_PASSWORD=...
import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import { PROFILE, RUNS as OUT, log, sessionAlive } from './lib/callink.mjs';
import { readEnv } from './lib/env.mjs';
import { forgetCallink, signIn } from './lib/login.mjs';

const mode = process.argv[2];
const fresh = process.argv.includes('--fresh');
if (!['login', 'check'].includes(mode)) {
  console.error('usage: node session.mjs login|check');
  process.exit(2);
}
fs.mkdirSync(OUT, { recursive: true });

const ctx = await chromium.launchPersistentContext(PROFILE, { headless: true });
let status = (await sessionAlive(ctx).catch(() => false)) ? 'ok' : 'expired';
const isCallink = c => /(^|\.)callink\.berkeley\.edu$/.test(c.domain);
try {
  if (mode === 'login' && (status !== 'ok' || fresh)) {
    const previous = status === 'ok' ? (await ctx.cookies()).filter(isCallink) : [];
    await forgetCallink(ctx);
    const { CALNET_USERNAME, CALNET_PASSWORD } = readEnv(['CALNET_USERNAME', 'CALNET_PASSWORD']);
    const res = await signIn(ctx, { username: CALNET_USERNAME, password: CALNET_PASSWORD });
    status = res.ok ? 'ok' : 'expired';
    if (!res.ok) log('sign-in failed:', res.note);
    if (!res.ok && previous.length) {
      log('putting the previous session back');
      await forgetCallink(ctx).catch(() => {});
      await ctx.addCookies(previous).catch(e => log('could not restore it:', e.message));
      status = 'ok';
    }
  }
  const login = (await ctx.cookies()).find(c => c.name === 'App.Login' && isCallink(c));
  if (login?.expires > 0) log('CalLink login runs out', new Date(login.expires * 1000).toISOString());
} finally {
  fs.appendFileSync(path.join(OUT, 'session.log'), `${new Date().toISOString()} ${mode} ${status}\n`);
  log('status', status);
  await ctx.close();
}
process.exit(status === 'ok' ? 0 : 1);
