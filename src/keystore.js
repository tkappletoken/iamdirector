'use strict';
const path = require('node:path');

// One key per source (provider modules, plan api_fe38d0 P2). The default source keeps the
// 0.2.31 file secrets/appletoken.bin unchanged, so old installs need no migration and an old
// app still reads the AppleToken key a new app wrote. Other sources live in secrets/<source>.bin.
const DEFAULT_SOURCE = 'appletoken';
const SOURCE_RE = /^[a-z0-9][a-z0-9-]{1,31}$/;
const DIR = 'secrets';
const FILE = path.join(DIR, DEFAULT_SOURCE + '.bin');
const WEAK_BACKENDS = new Set(['basic_text', 'unknown']);

function last4(key) {
  return typeof key === 'string' && key.length >= 8 ? key.slice(-4) : '';
}

function sourceOf(source) {
  if (source === undefined) return DEFAULT_SOURCE;
  if (typeof source !== 'string' || !SOURCE_RE.test(source)) throw new Error('來源名稱不對');
  return source;
}

function create({ safeStorage, fs, userData, platform }) {
  const file = path.join(userData, FILE);
  const memory = new Map();
  const fileFor = (source) => path.join(userData, DIR, source + '.bin');

  function canPersist() {
    if (!safeStorage.isEncryptionAvailable()) return { ok: false, reason: 'encryption_unavailable' };
    if (platform === 'linux' && typeof safeStorage.getSelectedStorageBackend === 'function') {
      const b = safeStorage.getSelectedStorageBackend();
      if (WEAK_BACKENDS.has(b)) return { ok: false, reason: 'no_keyring' };
    }
    return { ok: true };
  }

  function load(source) {
    const s = sourceOf(source);
    if (memory.has(s)) return memory.get(s);
    try {
      const buf = fs.readFileSync(fileFor(s));
      if (!canPersist().ok) return null;
      return safeStorage.decryptString(buf);
    } catch (_) {
      return null;
    }
  }

  function save(key, source) {
    const s = sourceOf(source);
    if (typeof key !== 'string' || !/^[\x21-\x7e]{8,512}$/.test(key)) throw new Error('金鑰格式不對');
    const f = fileFor(s);
    const c = canPersist();
    if (!c.ok) {
      memory.set(s, key);
      try { fs.rmSync(f, { force: true }); } catch (_) {}
      return { persisted: false, reason: c.reason, last4: last4(key) };
    }
    const enc = safeStorage.encryptString(key);
    fs.mkdirSync(path.dirname(f), { recursive: true, mode: 0o700 });
    fs.writeFileSync(f + '.tmp', enc, { mode: 0o600 });
    fs.renameSync(f + '.tmp', f);
    memory.delete(s);
    return { persisted: true, last4: last4(key) };
  }

  function clear(source) {
    const s = sourceOf(source);
    memory.delete(s);
    try { fs.rmSync(fileFor(s), { force: true }); } catch (_) {}
  }

  // Every source that has a key: { source: key }. Only well-formed <source>.bin names count.
  function loadAll() {
    const names = new Set(memory.keys());
    try {
      for (const n of fs.readdirSync(path.join(userData, DIR))) {
        const m = /^(.+)\.bin$/.exec(n);
        if (m && SOURCE_RE.test(m[1])) names.add(m[1]);
      }
    } catch (_) {}
    const out = {};
    for (const s of [...names].sort()) {
      const k = load(s);
      if (k) out[s] = k;
    }
    return out;
  }

  return { load, save, clear, loadAll, canPersist, file };
}

module.exports = { create, last4, WEAK_BACKENDS, DEFAULT_SOURCE, SOURCE_RE };
