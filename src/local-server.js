'use strict';
const crypto = require('node:crypto');
const path = require('node:path');

// A fresh Windows can take well over 15 s on the first launch (Defender scans the bundled Python,
// .pyc files get compiled). At READY_SLOW_MS the shell is told (onSlow, it shows a "getting ready"
// window) and keeps waiting; only READY_TIMEOUT_MS, or the process exiting, counts as a failure.
const READY_SLOW_MS = 15000;
const READY_TIMEOUT_MS = 120000;

function resolveRuntime({ isPackaged, resourcesPath, env, platform, appRoot, arch, exists }) {
  if (isPackaged) {
    const py = platform === 'win32'
      ? path.join(resourcesPath, 'python', 'python.exe')
      : path.join(resourcesPath, 'python', 'bin', 'python3');
    return { python: py, server: path.join(resourcesPath, 'local-server', 'local', 'studio_local.py'),
      ffmpegDir: path.join(resourcesPath, 'ffmpeg'),
      caFile: platform === 'win32' ? path.join(resourcesPath, 'python', 'cacert.pem') : null };
  }
  const dir = env.IAMDIRECTOR_LOCAL_SERVER_DIR;
  if (!dir) throw new Error('開發模式要設 IAMDIRECTOR_LOCAL_SERVER_DIR（指向 iamdirector repo）');
  return { python: env.IAMDIRECTOR_PYTHON || 'python3', server: path.join(dir, 'local', 'studio_local.py'),
    ffmpegDir: env.IAMDIRECTOR_FFMPEG_DIR || devFfmpegDir({ appRoot, arch, platform, exists }) };
}

// Dev mode without IAMDIRECTOR_FFMPEG_DIR: use the bundled LGPL build in vendor/ if it exists,
// otherwise the server falls back to PATH (e.g. Homebrew ffmpeg, which has no libass).
function devFfmpegDir({ appRoot, arch, platform, exists }) {
  if (!appRoot || !arch || !exists) return null;
  const dir = path.join(appRoot, 'vendor', 'ffmpeg-' + arch);
  return exists(path.join(dir, platform === 'win32' ? 'ffmpeg.exe' : 'ffmpeg')) ? dir : null;
}

// Feature switches the settings page may turn on for the local server (default off, except DEFAULT_ON).
// Only these names ever reach the server, and only from the app's own settings: the parent
// environment (e.g. launchctl setenv) is not read for them.
// 0.2.24: dubbing / lip-sync (cost money). 0.2.26: previs blocking -> director controls for the Agent,
// per-shot first/last frames for work_run (generation still goes through approval cards), mute model audio on merge.
// 0.2.27: chat-as-interface (UI v2 B, phase 1): the chat panel and the external Agent's chat_post / chat_inbox MCP tools.
// 0.2.31: the web site's onboarding shortcuts (S5 auto-quote on spine step 4, S6 save the key on paste). The server keeps
// them default off (same names as the web site); the desktop app turns them on out of the box (DEFAULT_ON) and the
// settings page can turn them off. Auto-quote only quotes (no submit, no spend); the key goes to the local keystore.
// Provider modules (plan api_fe38d0 P3, default off): STUDIO_PROVIDER_MODULES lets the external Agent build provider
// modules by chat (its trial call spends one cheapest job on the user's own key, capped); STUDIO_PROVIDER_LOCAL is
// "allow local generation tools" (ComfyUI-style modules, loopback only).
// YouTube publishing and pitch packages (on by default, like the web site): STUDIO_LOCAL_YOUTUBE uploads to the user's
// channel with their own Google OAuth client (kept in the keystore as source "youtube"); STUDIO_LOCAL_PITCH zips local
// exports. The server turns these two on by itself (studio_local.desktop_defaults), so turning one off sends "off".
const SERVER_FLAGS = Object.freeze(['STUDIO_TTS_FIRST', 'STUDIO_VOICE_LINE', 'STUDIO_LIPSYNC_SHOT',
  'STUDIO_LOCAL_BLOCKING_SYNC', 'STUDIO_WORK_FRAMES', 'STUDIO_MUTE_MODEL_AUDIO', 'STUDIO_UI_V2_CHAT',
  'SPINE_AUTO_QUOTE', 'KEY_AUTOSAVE', 'STUDIO_PROVIDER_MODULES', 'STUDIO_PROVIDER_LOCAL',
  'STUDIO_LOCAL_YOUTUBE', 'STUDIO_LOCAL_PITCH']);
const DEFAULT_ON = Object.freeze(['SPINE_AUTO_QUOTE', 'KEY_AUTOSAVE', 'STUDIO_LOCAL_YOUTUBE', 'STUDIO_LOCAL_PITCH']);
// Names the server itself defaults on for the desktop: leaving one out would not turn it off, so off is sent as "off".
const SERVER_DEFAULT_ON = Object.freeze(['STUDIO_LOCAL_YOUTUBE', 'STUDIO_LOCAL_PITCH']);

// settings.json value -> { NAME: boolean } for exactly the whitelisted names
// (missing/invalid = the default: true for DEFAULT_ON, false for the rest).
function pickFlags(saved) {
  const src = saved && typeof saved === 'object' ? saved : {};
  const out = {};
  for (const k of SERVER_FLAGS) {
    const v = Object.prototype.hasOwnProperty.call(src, k) ? src[k] : undefined;
    out[k] = typeof v === 'boolean' ? v : DEFAULT_ON.includes(k);
  }
  return out;
}

// IMAGE_RECOVER (off|shadow|on): the server defaults to off; the desktop app ships shadow
// (log-only) unless the user's environment sets it.
// SSL_CERT_FILE: Windows only. There CPython loads the system store and this file together, so a fresh
// Windows with few roots still connects. On Mac/Linux it would replace the system paths (and a company's
// own CA), so it is never set there.
function serverEnv(parent, flags, { platform = process.platform, caFile = null } = {}) {
  const env = { PATH: parent.PATH || '', LANG: 'en_US.UTF-8', PYTHONIOENCODING: 'utf-8',
    IMAGE_RECOVER: parent.IMAGE_RECOVER || 'shadow' };
  if (platform === 'win32' && caFile) env.SSL_CERT_FILE = caFile;
  const on = pickFlags(flags);
  for (const k of SERVER_FLAGS) {
    if (on[k]) env[k] = 'on';
    else if (SERVER_DEFAULT_ON.includes(k)) env[k] = 'off';
  }
  return env;
}

function start({ spawn, runtime, dataDir, keystore, gatewayBase, onExit, openh264Dir, flags,
  onSlow, log, slowMs = READY_SLOW_MS, timeoutMs = READY_TIMEOUT_MS }) {
  const token = crypto.randomBytes(32).toString('hex');
  let initialKey = null;
  try { initialKey = keystore.load() || null; } catch (_) { initialKey = null; }
  // Keys of other sources (provider modules, plan api_fe38d0 P2). Only sent when there are any, so with
  // just the AppleToken key the init line is byte-identical to 0.2.31 (and an old server ignores `keys`).
  let otherKeys = null;
  try {
    const all = typeof keystore.loadAll === 'function' ? keystore.loadAll() || {} : {};
    for (const [src, k] of Object.entries(all)) {
      if (src === 'appletoken' || typeof k !== 'string' || !k) continue;
      (otherKeys = otherKeys || {})[src] = k;
    }
  } catch (_) { otherKeys = null; }
  const secrets = [token, initialKey, ...Object.values(otherKeys || {})];
  const logLine = (text) => { if (log) log.line(text, secrets); };
  const args = ['-I', '-B', runtime.server, '--data-dir', dataDir];
  if (gatewayBase) args.push('--gateway-base', gatewayBase);
  if (runtime.ffmpegDir) args.push('--ffmpeg-dir', runtime.ffmpegDir);
  const child = spawn(runtime.python, args, {
    stdio: ['pipe', 'pipe', 'pipe'],
    env: serverEnv(process.env, flags, { caFile: runtime.caFile }),
    windowsHide: true,
  });
  let buf = '';
  let readyResolve; let readyReject;
  const ready = new Promise((ok, bad) => { readyResolve = ok; readyReject = bad; });
  ready.catch(() => {});
  let isReady = false;
  const slowTimer = setTimeout(() => { if (onSlow) { try { onSlow(); } catch (_) {} } }, slowMs);
  const hardTimer = setTimeout(() => readyReject(new Error('本機伺服器沒有在時限內啟動')), timeoutMs);
  // unref: a pending deadline alone must not keep the process alive (Electron keeps its own loop).
  if (slowTimer.unref) { slowTimer.unref(); hardTimer.unref(); }
  const timer = { clear() { clearTimeout(slowTimer); clearTimeout(hardTimer); } };
  ready.then(() => { isReady = true; }, () => {});
  let errLines = 0;
  const waiting = new Map();
  let seq = 0;
  child.stdin.on('error', () => {});
  const send = (obj) => {
    if (child.exitCode !== null || child.stdin.destroyed) return;
    try { child.stdin.write(JSON.stringify(obj) + '\n'); } catch (_) {}
  };

  function onMessage(msg) {
    if (msg.ready && Number.isInteger(msg.port)) { timer.clear(); readyResolve(msg.port); return; }
    // `source` is optional: without it this is exactly the 0.2.31 call and reply (the AppleToken key).
    const hasSource = msg.source !== undefined && msg.source !== null;
    if (msg.op === 'store_key' && typeof msg.key === 'string') {
      secrets.push(msg.key);
      let r;
      try { r = hasSource ? keystore.save(msg.key, msg.source) : keystore.save(msg.key); } catch (_) {
        r = { persisted: false, reason: 'invalid' };
      }
      const out = { op: 'store_result', id: msg.id, persisted: !!r.persisted, reason: r.reason || null };
      send(hasSource ? { ...out, source: msg.source } : out);
      return;
    }
    if (msg.op === 'clear_key') {
      let ok = true;
      try { if (hasSource) keystore.clear(msg.source); else keystore.clear(); } catch (_) { ok = false; }
      send(hasSource ? { op: 'clear_result', id: msg.id, ok, source: msg.source } : { op: 'clear_result', id: msg.id, ok });
    }
    if (msg.op === 'openh264_result' && waiting.has(msg.id)) { waiting.get(msg.id)(msg.ok === true); waiting.delete(msg.id); }
  }

  child.stdout.setEncoding('utf8');
  child.stdout.on('data', (chunk) => {
    buf += chunk;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      let msg; try { msg = JSON.parse(line); } catch (_) { continue; }
      if (msg && typeof msg === 'object') onMessage(msg);
    }
  });
  let errBuf = '';
  if (typeof child.stderr.setEncoding === 'function') child.stderr.setEncoding('utf8');
  child.stderr.on('data', (chunk) => {
    errBuf += String(chunk);
    let i;
    while ((i = errBuf.indexOf('\n')) >= 0) {
      const line = errBuf.slice(0, i).replace(/\r$/, ''); errBuf = errBuf.slice(i + 1);
      errLines += 1;
      logLine(line);
    }
    if (errBuf.length > 64 * 1024) { errLines += 1; logLine(errBuf); errBuf = ''; }
  });
  child.on('error', (err) => { timer.clear(); readyReject(err); });
  child.on('exit', (code) => {
    timer.clear();
    if (errBuf) { errLines += 1; logLine(errBuf); errBuf = ''; }
    logLine('--- ' + new Date().toISOString() + ' 結束（' + code + '）' + (isReady ? '' : '，啟動前'));
    readyReject(new Error('本機伺服器結束了（' + code + '）'));
    if (onExit) onExit(code);
  });

  logLine('--- ' + new Date().toISOString() + ' 啟動 pid ' + child.pid);
  const init = { op: 'init', token, key: initialKey, openh264_dir: openh264Dir || null };
  send(otherKeys ? { ...init, keys: otherKeys } : init);

  return {
    token,
    ready,
    pid: child.pid,
    errors: () => errLines,
    setOpenH264: (dir) => new Promise((ok) => {
      const id = ++seq;
      const t = setTimeout(() => { waiting.delete(id); ok(false); }, 15000);
      waiting.set(id, (v) => { clearTimeout(t); ok(v); });
      send({ op: 'set_openh264', id, dir: dir || null });
    }),
    stop: () => { try { child.stdin.end(); } catch (_) {} try { child.kill(); } catch (_) {} },
  };
}

function needsToken(url, port) {
  try {
    const u = new URL(url);
    return u.protocol === 'http:' && u.hostname === '127.0.0.1' && Number(u.port) === port;
  } catch (_) { return false; }
}

function gatewayOverride(value, isPackaged) {
  if (!value) return null;
  if (!isPackaged) return value;
  return /^http:\/\/127\.0\.0\.1:\d{1,5}\/[A-Za-z0-9/_-]*$/.test(value) ? value : null;
}

module.exports = { READY_SLOW_MS, READY_TIMEOUT_MS, resolveRuntime, serverEnv, pickFlags, SERVER_FLAGS, DEFAULT_ON, SERVER_DEFAULT_ON, start, needsToken, gatewayOverride, TOKEN_HEADER: 'X-Local-Token' };
