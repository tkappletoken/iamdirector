'use strict';
// 0.2.37: Windows "restart to update" runs the installer silently; the bundled Python on Windows gets
// certifi's root certificates through SSL_CERT_FILE (never on Mac/Linux).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ls = require('../src/local-server');

const root = path.join(__dirname, '..');
const read = (...p) => fs.readFileSync(path.join(root, ...p), 'utf8');

test('更新：按「重新啟動」用靜默安裝並自動重開（Windows 不跳 NSIS 精靈）', () => {
  const calls = read('src', 'updater.js').match(/quitAndInstall\([^)]*\)/g) || [];
  assert.ok(calls.length >= 1, '找不到 quitAndInstall');
  for (const c of calls) assert.equal(c.replace(/\s/g, ''), 'quitAndInstall(true,true)', c);
});

test('resolveRuntime：打包版只有 Windows 帶 cacert.pem 路徑', () => {
  const win = ls.resolveRuntime({ isPackaged: true, resourcesPath: '/R', env: {}, platform: 'win32' });
  assert.equal(win.caFile, path.join('/R', 'python', 'cacert.pem'));
  for (const platform of ['darwin', 'linux']) {
    assert.equal(ls.resolveRuntime({ isPackaged: true, resourcesPath: '/R', env: {}, platform }).caFile, null, platform);
  }
});

test('serverEnv：SSL_CERT_FILE 只在 Windows 設；Mac／Linux 不設、也不從父環境帶過去', () => {
  const ca = path.join('/R', 'python', 'cacert.pem');
  assert.equal(ls.serverEnv({ PATH: '/bin' }, {}, { platform: 'win32', caFile: ca }).SSL_CERT_FILE, ca);
  assert.equal(ls.serverEnv({ PATH: '/bin' }, {}, { platform: 'win32', caFile: null }).SSL_CERT_FILE, undefined);
  for (const platform of ['darwin', 'linux']) {
    const env = ls.serverEnv({ PATH: '/bin', SSL_CERT_FILE: '/x.pem' }, {}, { platform, caFile: ca });
    assert.equal(env.SSL_CERT_FILE, undefined, platform);
  }
  assert.match(read('src', 'local-server.js'), /serverEnv\(process\.env, flags, \{ caFile: runtime\.caFile \}\)/,
    'start() 要把 runtime.caFile 傳給 serverEnv');
});

test('prepare：cacert.pem 固定版本、核對 sha256、放進每個 python-<arch>；check-vendor 檢查它在', () => {
  const s = read('scripts', 'prepare-local-server.mjs');
  assert.match(s, /const CERTIFI_VER = '\d{4}\.\d{1,2}\.\d{1,2}';/);
  assert.match(s, /const CERTIFI_SHA256 = '[0-9a-f]{64}';/);
  assert.match(s, /python-certifi\/\$\{CERTIFI_VER\}\/certifi\/cacert\.pem/);
  assert.match(s, /sha256\(file\) !== CERTIFI_SHA256/);
  const body = s.slice(s.indexOf('async function fetchPython'));
  assert.match(body.slice(0, body.indexOf('return out;')), /copyFileSync\(await fetchCacert\(\), path\.join\(out, 'cacert\.pem'\)\)/);
  assert.match(read('scripts', 'check-vendor.sh'), /python-\$ARCH\/cacert\.pem/);
  assert.doesNotMatch(s, /import .*certifi|pip install/, '內附 Python 仍只用標準庫');
});
