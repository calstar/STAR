// Signing a browser context in to CalLink: CalNet's username and passphrase page,
// then Duo. Used by the worker for a member's "Connect CalLink" (the passphrase
// arrives from STARProject for this one sign-in and is never written down) and by
// `node session.mjs login` by hand.
import { FORM_URL, log } from './callink.mjs';

const DUO_WAIT_MS = 120_000;
// Duo's push screen ("Check for a Duo Push"; "Enter code in Duo Mobile" for verified push).
const DUO_PUSH_TEXT = /duo push|enter (this )?code|check your phone|sent to/i;
const DUO_PUSH_ASSUME_MS = 8_000;

const onCallink = page => new URL(page.url()).hostname === 'callink.berkeley.edu';

/** Drop CalLink's own cookies, so it asks CalNet for a new 24 h login. CalNet's and
 * Duo's stay, so a browser Duo remembers may go through without a push. */
export const forgetCallink = ctx => ctx.clearCookies({ domain: /callink\.berkeley\.edu$/ });

/** The code verified Duo Push shows in the browser for the person to type on their phone, if any. */
async function duoCode(page) {
  const text = await page.locator('.verification-code, [class*="verification-code"]').first().innerText({ timeout: 300 }).catch(() => '');
  return /^\s*\d{3,8}\s*$/.test(text) ? text.trim() : null;
}

/**
 * Sign `ctx` in. `onDuo({ code })` is called once Duo is waiting on the person's
 * phone (code: the number verified push asks them to type, or null).
 * Returns { ok: true } on CalLink's reimbursement form, else { ok: false, note }
 * with a sentence for the person.
 */
export async function signIn(ctx, { username, password, onDuo = () => {}, label = '' }) {
  const say = (...a) => log(label, ...a);
  const page = await ctx.newPage();
  try {
    await page.goto(FORM_URL, { waitUntil: 'networkidle' });
    if (!onCallink(page)) {
      if (!(await page.locator('#username').isVisible().catch(() => false))) {
        return { ok: false, note: `CalNet's sign-in page didn't load (at ${new URL(page.url()).hostname})` };
      }
      await page.fill('#username', username);
      await page.fill('#password', password);
      await Promise.all([page.waitForLoadState('networkidle'), page.click('#submitBtn')]);
      // Still on CalNet's form: it turned the username or passphrase down.
      if (await page.locator('#password').isVisible().catch(() => false)) {
        return { ok: false, note: "CalNet didn't accept that CalNet ID and passphrase" };
      }

      // Duo Universal Prompt: wait for the push approval, clicking through the "trust
      // this browser" question if Duo asks it. A browser Duo remembers goes straight
      // through with no push, so only say a push is waiting once Duo shows one, or once
      // we've sat on Duo long enough that it must be waiting for something.
      const deadline = Date.now() + DUO_WAIT_MS;
      const pushAssumedAt = Date.now() + DUO_PUSH_ASSUME_MS;
      let announced = false;
      let heading = '';
      while (!onCallink(page) && Date.now() < deadline) {
        const trust = page.getByRole('button', { name: /yes, this is my device|trust browser/i });
        if (await trust.isVisible().catch(() => false)) {
          say('duo asked to trust this browser; answering yes');
          await trust.click();
        }
        const now = (await page.locator('h1, h2').first().innerText({ timeout: 500 }).catch(() => '')).trim();
        if (now && now !== heading) say('duo shows:', (heading = now).slice(0, 80));
        if (!announced && (DUO_PUSH_TEXT.test(heading) || Date.now() >= pushAssumedAt)) {
          announced = true;
          const code = await duoCode(page);
          say(`approve the Duo push on your phone (waiting ${Math.round((deadline - Date.now()) / 1000)}s)`);
          await onDuo({ code });
        }
        await page.waitForTimeout(1000);
      }
      if (!announced && onCallink(page)) say('duo remembered this browser; no push needed');
      await page.waitForLoadState('networkidle').catch(() => {});
      if (!onCallink(page)) {
        say('did not reach CalLink; stuck at', page.url().split('?')[0]);
        return { ok: false, note: 'Duo was not approved in time' };
      }
    }
    // Signed in, but an account that isn't on STAR's CalLink roster can't open its form.
    const token = await page.$('input[name=__RequestVerificationToken]');
    if (!token) return { ok: false, note: "Signed in, but this CalLink account can't open STAR's reimbursement form. Is it on STAR's roster on CalLink?" };
    return { ok: true };
  } finally {
    await page.close().catch(() => {});
  }
}
