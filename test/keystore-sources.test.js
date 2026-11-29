'use strict';
// Keys per source (provider modules, plan api_fe38d0 P2).
// appletoken stays in secrets/appletoken.bin exactly as before; other sources go to secrets/<source>.bin.
// With only the appletoken key on disk, everything the shell sends the local server is byte-identical to 0.2.31.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { EventEmitter } = require('node:events');
const ks = require('../src/keystore');
const ls = require('../src/local-server');

// Fake values are built at run time.
const AT = ['at', 'fake', 'k'.repeat(6), Date.now().toString(36)].join('-');
const FAL = ['fal', 'fake', 'f'.repeat(6), '1'].join('-');

function fakeSafe({ available = true, backend = 'gnome_libsecret' } = {}) {
  return {
    isEncryptionAvailable: () => available,
    getSelectedStorageBackend: () => backend,
    encryptString: (s) => Buffer.from('ENC:' + Buffer.from(s).toString('base64')),
    decryptString: (b) => Buffer.from(String(b).slice(4), 'base64').toString(),
  };
}
function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), 'kss-')); }
function make(dir, opts) { return ks.create({ safeStorage: fakeSafe(opts), fs, userData: dir, platform: 'darwin' }); }

// 0.2.31's keystore.save, inlined: what an old install left on disk.
function writeLegacy(dir, key) {
  const f = path.join(dir, 'secrets', 'appletoken.bin');
  fs.mkdirSync(path.dirname(f), { recursive: true, mode: 0o700 });
  fs.writeFileSync(f, fakeSafe().encryptString(key), { mode: 0o600 });
  return f;
}

test('升級：0.2.31 留下的 appletoken.bin 不搬也讀得到（不必重新輸入）', () => {
  const dir = tmp();
  const f = writeLegacy(dir, AT);
  const k = make(dir);
  assert.equal(k.load(), AT);
  assert.equal(k.load('appletoken'), AT);
  assert.equal(k.file, f, '預設來源的檔案路徑不變');
  assert.deepEqual(k.loadAll(), { appletoken: AT });
});

test('新版存 AppleToken：檔名與內容跟 0.2.31 一樣，舊版讀得懂', () => {
  const a = tmp(); const b = tmp();
  make(a).save(AT);
  make(b).save(AT, 'appletoken');
  const legacy = writeLegacy(tmp(), AT);
  for (const d of [a, b]) {
    assert.deepEqual(fs.readdirSync(path.join(d, 'secrets')), ['appletoken.bin']);
    assert.deepEqual(fs.readFileSync(path.join(d, 'secrets', 'appletoken.bin')), fs.readFileSync(legacy));
  }
});

test('其他來源各存各的檔，互不覆蓋；清一個不影響另一個', () => {
  const dir = tmp();
  const k = make(dir);
  k.save(AT);
  const r = k.save(FAL, 'fal');
  assert.deepEqual(r, { persisted: true, last4: FAL.slice(-4) });
  const f = path.join(dir, 'secrets', 'fal.bin');
  assert.ok(!fs.readFileSync(f).toString().includes(FAL), '檔案裡不能有明文');
  if (process.platform !== 'win32') assert.equal(fs.statSync(f).mode & 0o777, 0o600);
  assert.equal(k.load(), AT);
  assert.equal(k.load('fal'), FAL);
  assert.deepEqual(k.loadAll(), { appletoken: AT, fal: FAL });
  k.clear('fal');
  assert.equal(k.load('fal'), null);
  assert.equal(k.load(), AT, 'AppleToken 那把還在');
  k.clear();
  assert.deepEqual(k.loadAll(), {});
});

test('舊版只認 appletoken.bin：新版多存的來源檔不影響它', () => {
  const dir = tmp();
  const k = make(dir);
  k.save(AT);
  k.save(FAL, 'fal');
  // 0.2.31's load() reads exactly this one file
  const old = fakeSafe().decryptString(fs.readFileSync(path.join(dir, 'secrets', 'appletoken.bin')));
  assert.equal(old, AT);
});

test('來源名稱只收模組 id 的格式（不能跳出 secrets/）', () => {
  const k = make(tmp());
  for (const bad of ['../x', 'a/b', 'A', '', 'x', '.hidden', 'fal.bin', null, 3]) {
    assert.throws(() => k.save(FAL, bad), String(bad));
    assert.throws(() => k.load(bad), String(bad));
    assert.throws(() => k.clear(bad), String(bad));
  }
});

test('loadAll 只認合法檔名，雜檔與 .tmp 不算', () => {
  const dir = tmp();
  const k = make(dir);
  k.save(FAL, 'fal');
  fs.writeFileSync(path.join(dir, 'secrets', 'fal.bin.tmp'), 'x');
  fs.writeFileSync(path.join(dir, 'secrets', 'README'), 'x');
  fs.writeFileSync(path.join(dir, 'secrets', 'Bad.bin'), 'x');
  assert.deepEqual(k.loadAll(), { fal: FAL });
});

test('Linux basic_text：每個來源都只放記憶體、不寫檔', () => {
  const dir = tmp();
  const k = ks.create({ safeStorage: fakeSafe({ backend: 'basic_text' }), fs, userData: dir, platform: 'linux' });
  assert.equal(k.save(FAL, 'fal').persisted, false);
  assert.equal(k.save(AT).persisted, false);
  assert.ok(!fs.existsSync(path.join(dir, 'secrets', 'fal.bin')));
  assert.deepEqual(k.loadAll(), { appletoken: AT, fal: FAL });
  k.clear('fal');
  assert.deepEqual(k.loadAll(), { appletoken: AT });
});

// ── local-server：stdin／stdout 協定 ──

function fakeChild() {
  const child = new EventEmitter();
  child.exitCode = null;
  child.pid = 4242;
  child.written = [];
  child.stdin = new EventEmitter();
  child.stdin.destroyed = false;
  child.stdin.write = (s) => { child.written.push(s); return true; };
  child.stdin.end = () => {};
  child.stdout = new EventEmitter();
  child.stdout.setEncoding = () => {};
  child.stderr = new EventEmitter();
  child.kill = () => { child.exitCode = 0; child.emit('exit', 0); };
  return child;
}

function boot(keystore) {
  const child = fakeChild();
  const srv = ls.start({ spawn: () => child, keystore, dataDir: os.tmpdir(),
    runtime: { python: 'python3', server: 'x.py' }, onExit: () => {} });
  srv.ready.catch(() => {});
  const lines = () => child.written.map((s) => JSON.parse(s));
  const say = (obj) => child.stdout.emit('data', JSON.stringify(obj) + '\n');
  return { srv, child, lines, say };
}

function spyStore(initial) {
  const calls = [];
  const box = { ...initial };
  return {
    calls,
    load: (...a) => { calls.push(['load', ...a]); return box.appletoken || null; },
    loadAll: (...a) => { calls.push(['loadAll', ...a]); return { ...box }; },
    save: (...a) => { calls.push(['save', ...a]); box[a[1] || 'appletoken'] = a[0]; return { persisted: true }; },
    clear: (...a) => { calls.push(['clear', ...a]); delete box[a[0] || 'appletoken']; },
  };
}

test('init：只有 AppleToken 金鑰時跟 0.2.31 一字不差（沒有 keys 欄位）', () => {
  const store = spyStore({ appletoken: AT });
  const { srv, child } = boot(store);
  const init = JSON.parse(child.written[0]);
  assert.equal(child.written[0], JSON.stringify({ op: 'init', token: srv.token, key: AT, openh264_dir: null }) + '\n');
  assert.ok(!('keys' in init));
  srv.stop();
});

test('init：沒有金鑰也一樣（key: null、沒有 keys）', () => {
  const { srv, child } = boot(spyStore({}));
  assert.equal(child.written[0], JSON.stringify({ op: 'init', token: srv.token, key: null, openh264_dir: null }) + '\n');
  srv.stop();
});

test('init：有其他來源才多帶 keys（不含 appletoken，那把照舊放 key）', () => {
  const { srv, lines } = boot(spyStore({ appletoken: AT, fal: FAL }));
  const init = lines()[0];
  assert.equal(init.key, AT);
  assert.deepEqual(init.keys, { fal: FAL });
  srv.stop();
});

test('init：舊的 keystore（沒有 loadAll）照舊能用', () => {
  const old = { load: () => AT, save: () => ({ persisted: true }), clear: () => {} };
  const { srv, child } = boot(old);
  assert.equal(child.written[0], JSON.stringify({ op: 'init', token: srv.token, key: AT, openh264_dir: null }) + '\n');
  srv.stop();
});

test('store_key／clear_key 沒帶 source：呼叫方式與回覆跟 0.2.31 一樣', () => {
  const store = spyStore({});
  const { srv, say, lines } = boot(store);
  say({ op: 'store_key', id: 7, key: AT });
  say({ op: 'clear_key', id: 8 });
  assert.deepEqual(store.calls.filter((c) => c[0] !== 'load' && c[0] !== 'loadAll'), [['save', AT], ['clear']]);
  const out = lines().slice(1);
  assert.deepEqual(out, [{ op: 'store_result', id: 7, persisted: true, reason: null }, { op: 'clear_result', id: 8, ok: true }]);
  srv.stop();
});

test('store_key／clear_key 帶 source：交給那個來源，回覆帶回 source', () => {
  const store = spyStore({});
  const { srv, say, lines } = boot(store);
  say({ op: 'store_key', id: 1, key: FAL, source: 'fal' });
  say({ op: 'clear_key', id: 2, source: 'fal' });
  assert.deepEqual(store.calls.filter((c) => c[0] === 'save' || c[0] === 'clear'), [['save', FAL, 'fal'], ['clear', 'fal']]);
  assert.deepEqual(lines().slice(1), [
    { op: 'store_result', id: 1, persisted: true, reason: null, source: 'fal' },
    { op: 'clear_result', id: 2, ok: true, source: 'fal' }]);
  srv.stop();
});

test('store_key 帶不合法的 source：不存、回 invalid', () => {
  const k = make(tmp());
  const { srv, say, lines } = boot(k);
  say({ op: 'store_key', id: 3, key: FAL, source: '../evil' });
  say({ op: 'clear_key', id: 4, source: '../evil' });
  assert.deepEqual(lines().slice(1), [
    { op: 'store_result', id: 3, persisted: false, reason: 'invalid', source: '../evil' },
    { op: 'clear_result', id: 4, ok: false, source: '../evil' }]);
  assert.deepEqual(k.loadAll(), {});
  srv.stop();
});
