import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { Sessions } from '../lib/sessions.mjs';

const dir = () => fs.mkdtempSync(path.join(os.tmpdir(), 'sessions-test-'));
const fakeCtx = name => ({ name, close: async () => {}, storageState: async () => ({ cookies: [{ name }], origins: [] }) });

test('a session file is named only by a user id', () => {
  const s = new Sessions(null, dir());
  assert.match(s.file('cmwlfr2uw001ymh01voa4in88'), /cmwlfr2uw001ymh01voa4in88\.json$/);
  for (const bad of ['../etc/passwd', 'a/b', '', 'x'.repeat(41)]) assert.throws(() => s.file(bad));
});

test('only live sessions file, and an officer\'s reads, the filer\'s first when it is one', () => {
  const s = new Sessions(null, dir());
  s.map.set('aaaaaaaa1', { ctx: fakeCtx('member'), alive: true });
  s.map.set('bbbbbbbb2', { ctx: fakeCtx('officer'), alive: true });
  s.map.set('cccccccc3', { ctx: fakeCtx('lapsed officer'), alive: false });
  assert.deepEqual(s.alive(), ['aaaaaaaa1', 'bbbbbbbb2']);
  assert.equal(s.ctx('cccccccc3'), null);
  assert.equal(s.reader(['cccccccc3', 'bbbbbbbb2']).name, 'officer');
  assert.equal(s.reader(['aaaaaaaa1', 'bbbbbbbb2'], 'bbbbbbbb2').name, 'officer');
  // A member who isn't an officer never reads for STAR, even as `first`.
  assert.equal(s.reader(['bbbbbbbb2'], 'aaaaaaaa1').name, 'officer');
  assert.equal(s.reader([]), null);
});

test('saved cookies are private to the worker, and dropping a session deletes them', async () => {
  const d = dir();
  const s = new Sessions(null, d);
  await s.save('aaaaaaaa1', fakeCtx('member'));
  const f = path.join(d, 'aaaaaaaa1.json');
  assert.equal(fs.statSync(f).mode & 0o777, 0o600);
  assert.deepEqual(JSON.parse(fs.readFileSync(f, 'utf8')).cookies, [{ name: 'member' }]);
  s.map.set('aaaaaaaa1', { ctx: fakeCtx('member'), alive: true });
  await s.drop('aaaaaaaa1');
  assert.equal(fs.existsSync(f), false);
  assert.equal(s.map.size, 0);
});
