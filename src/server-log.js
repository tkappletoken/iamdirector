'use strict';
const path = require('node:path');

// The local server's stderr, kept in the app's logs folder so a user reporting a problem can send it.
// Size-capped with rotation: local-server.log, then .1 .. .<keep>, oldest dropped.
// Keys never reach the file: every line passes through redact() with the keys the shell knows plus
// generic key / token shapes.
const MAX_BYTES = 1024 * 1024;
const KEEP = 3;
const NAME = 'local-server.log';

const PATTERNS = [
  [/(\bBearer\s+)[^\s"',;]+/gi, '$1***'],
  [/((?:api[_-]?key|x-api-key|authorization|token|secret|password|key)["']?\s*[:=]\s*["']?)[^\s"',;}&]+/gi, '$1***'],
  [/\b(sk|at|ak|pk|rk)[-_][A-Za-z0-9_-]{12,}/g, '$1-***'],
];

function redact(line, secrets) {
  let out = String(line);
  // Longest first, so a key that starts with another key is still removed whole.
  const list = (secrets || []).filter((s) => typeof s === 'string' && s.length >= 8).sort((x, y) => y.length - x.length);
  for (const s of list) out = out.split(s).join('***');
  for (const [re, to] of PATTERNS) out = out.replace(re, to);
  return out;
}

function create({ fs, dir, maxBytes = MAX_BYTES, keep = KEEP }) {
  const file = path.join(dir, NAME);
  let ready = false;
  function rotate() {
    for (let i = keep - 1; i >= 1; i -= 1) {
      const from = file + '.' + i;
      if (fs.existsSync(from)) fs.renameSync(from, file + '.' + (i + 1));
    }
    if (fs.existsSync(file)) fs.renameSync(file, file + '.1');
  }
  function line(text, secrets) {
    try {
      if (!ready) { fs.mkdirSync(dir, { recursive: true }); ready = true; }
      let body = redact(text, secrets) + '\n';
      if (Buffer.byteLength(body) > maxBytes) body = body.slice(0, Math.floor(maxBytes / 4)) + '…\n';
      let size = 0;
      try { size = fs.statSync(file).size; } catch (_) { size = 0; }
      if (size > 0 && size + Buffer.byteLength(body) > maxBytes) rotate();
      fs.appendFileSync(file, body);
    } catch (_) { /* logging must never break the app */ }
  }
  return { file, line };
}

module.exports = { create, redact, MAX_BYTES, KEEP, NAME };
