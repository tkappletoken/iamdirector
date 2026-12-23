'use strict';
// 0.2.38：全新 Windows 第一次啟動，本機服務超過 15 秒才起來（Defender 掃描、pyc 編譯）。
// 15 秒只提示「準備中」，繼續等、起來就自動接上；只有硬上限或程序結束才算失敗。
// 另外 stderr 寫進 logs 目錄（大小上限、輪替、金鑰遮蔽）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { EventEmitter } = require('node:events');
const { PassThrough } = require('node:stream');
const ls = require('../src/local-server');
const serverLog = require('../src/server-log');

const KEY = ['at', 'live', 'x'.repeat(4) + Date.now().toString(16) + 'abcdef0123'].join('-');

function fakeSpawn() {
  const child = new EventEmitter();
  child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
  child.exitCode = null; child.pid = 4242; child.killed = 0;
  child.kill = () => { child.killed += 1; };
  const box = { child };
  return { box, spawn: () => child };
}
const keystore = { load: () => KEY, loadAll: () => ({ appletoken: KEY }) };
const runtime = { python: 'py', server: 's.py', ffmpegDir: null };
const tick = (ms) => new Promise((r) => setTimeout(r, ms));
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'iamd-log-'));

test('預設值：15 秒才算慢、硬上限至少 90 秒', () => {
  assert.equal(ls.READY_SLOW_MS, 15000);
  assert.ok(ls.READY_TIMEOUT_MS >= 90000, String(ls.READY_TIMEOUT_MS));
});

test('慢啟動：過了 slowMs 只叫 onSlow，之後 ready 照樣接上（不 reject）', async () => {
  const { box, spawn } = fakeSpawn();
  let slow = 0;
  const srv = ls.start({ spawn, runtime, keystore, dataDir: '/d', slowMs: 20, timeoutMs: 2000, onSlow: () => { slow += 1; } });
  let settled = null;
  srv.ready.then((p) => { settled = ['ok', p]; }, (e) => { settled = ['err', e.message]; });
  await tick(80);
  assert.equal(slow, 1, '過了 slowMs 要提示一次');
  assert.equal(settled, null, '還沒起來也不能判失敗');
  box.child.stdout.write(JSON.stringify({ ready: true, port: 5123 }) + '\n');
  await tick(10);
  assert.deepEqual(settled, ['ok', 5123]);
  srv.stop();
});

test('快啟動：在 slowMs 前起來就不提示', async () => {
  const { box, spawn } = fakeSpawn();
  let slow = 0;
  const srv = ls.start({ spawn, runtime, keystore, dataDir: '/d', slowMs: 60, timeoutMs: 2000, onSlow: () => { slow += 1; } });
  box.child.stdout.write(JSON.stringify({ ready: true, port: 1 }) + '\n');
  assert.equal(await srv.ready, 1);
  await tick(100);
  assert.equal(slow, 0);
});

test('硬上限到了才 reject；程序先結束就立刻 reject', async () => {
  const a = fakeSpawn();
  const s1 = ls.start({ spawn: a.spawn, runtime, keystore, dataDir: '/d', slowMs: 10, timeoutMs: 50 });
  const keep = setTimeout(() => {}, 1000); // 期限計時器是 unref 的，測試自己撐住事件迴圈
  await assert.rejects(s1.ready, /時限/);
  clearTimeout(keep);
  const b = fakeSpawn();
  const s2 = ls.start({ spawn: b.spawn, runtime, keystore, dataDir: '/d', slowMs: 1000, timeoutMs: 5000 });
  b.box.child.emit('exit', 1);
  await assert.rejects(s2.ready, /結束/);
});

test('stderr 一行一行寫進 logs 目錄，金鑰被遮掉；行數照舊算', async () => {
  const dir = tmp();
  const { box, spawn } = fakeSpawn();
  const srv = ls.start({ spawn, runtime, keystore, dataDir: '/d', log: serverLog.create({ fs, dir }) });
  box.child.stderr.write('Traceback (most recent call last):\n  key in use ' + KEY.slice(0, 10));
  box.child.stderr.write(KEY.slice(10) + ' failed\nAuthorization: Bearer ' + 'abc' + 'defghijklmnop\n');
  box.child.stdout.write(JSON.stringify({ op: 'store_key', id: 1, key: KEY + 'NEW99' }) + '\n');
  await tick(10);
  box.child.stderr.write('saved ' + KEY + 'NEW99 ok\nno newline at end');
  await tick(10);
  box.child.emit('exit', 0);
  assert.ok(fs.existsSync(path.join(dir, serverLog.NAME)), 'stderr 沒有寫進紀錄檔');
  const text = fs.readFileSync(path.join(dir, serverLog.NAME), 'utf8');
  assert.ok(text.includes('Traceback (most recent call last):'));
  assert.ok(!text.includes(KEY), '初始金鑰（跨兩個 chunk）不能出現');
  assert.ok(!text.includes('abcdefghijklmnop'), 'Bearer 後面的值不能出現');
  assert.ok(!text.includes('NEW99'), '執行中新存的金鑰也要遮');
  assert.ok(!text.includes(srv.token), '本機 token 不能出現');
  assert.ok(text.includes('no newline at end'), '結束時把最後半行補寫');
  assert.equal(srv.errors(), 5);
});

test('server-log：超過上限就輪替，只留 keep 份', () => {
  const dir = tmp();
  const log = serverLog.create({ fs, dir, maxBytes: 200, keep: 2 });
  for (let i = 0; i < 40; i += 1) log.line('line ' + i + ' ' + 'x'.repeat(30));
  const names = fs.readdirSync(dir).sort();
  assert.deepEqual(names, ['local-server.log', 'local-server.log.1', 'local-server.log.2']);
  for (const n of names) assert.ok(fs.statSync(path.join(dir, n)).size <= 200, n);
  assert.ok(fs.readFileSync(path.join(dir, 'local-server.log'), 'utf8').includes('line 39'));
});

test('server-log：寫不進去（目錄是檔案）也不丟例外', () => {
  const f = path.join(tmp(), 'file');
  fs.writeFileSync(f, '');
  assert.doesNotThrow(() => serverLog.create({ fs, dir: f }).line('x'));
});

test('redact：常見金鑰形狀都遮掉、一般文字不動', () => {
  const r = serverLog.redact;
  assert.equal(r('GET /v2/me 200'), 'GET /v2/me 200');
  assert.ok(!r('api_key=' + 'abc123secretvalue').includes('abc123secretvalue'));
  assert.ok(!r('{"token": "' + 'zzzzzzzzzzzzzz' + '"}').includes('zzzzzzzzzzzzzz'));
  assert.ok(!r('use sk-' + 'A'.repeat(20)).includes('A'.repeat(20)));
  assert.equal(r('hello SECRETVALUE1 bye', ['SECRETVALUE1']), 'hello *** bye');
});

test('main.js 接線：startLocal 把 stderr 紀錄與慢啟動提示都接給本機服務（少接一個，上面的功能在 App 裡就不會發生）', () => {
  const src = fs.readFileSync(path.join(__dirname, '..', 'src', 'main.js'), 'utf8');
  const call = (src.match(/localServer\.start\(\{[\s\S]*?\n  \}\);/) || [''])[0];
  assert.ok(/log: serverLog\.create\(\{ fs, dir: app\.getPath\('logs'\) \}\)/.test(call), 'log 沒接：出錯時查不到原因');
  assert.ok(/onSlow: \(\) => \{[^\n]*showSplash\(\);/.test(call), 'onSlow 沒接：等超過 15 秒沒有任何畫面');
  assert.ok(!/slowMs|timeoutMs/.test(call), 'App 要用預設期限，不要在這裡改短');
});
