// Windows install smoke test for CI (windows-latest / windows-11-arm runners, never a user machine):
// install the NSIS exe silently, start the installed app, wait until its local server writes
// <userData>/local/mcp.json, call tools/list on that MCP endpoint, then stop the app by the PID
// started here and check the port is closed.
//
//   node scripts/smoke-win-install.mjs dist/iamdirector-<version>-win-<arch>.exe
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const installer = process.argv[2];
if (process.platform !== 'win32') { console.error('Windows only'); process.exit(1); }
if (!installer || !fs.existsSync(installer)) { console.error(`missing installer: ${installer}`); process.exit(1); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const die = (m) => { throw new Error(m); };

// 1. Silent per-user install (perMachine is false, so it goes under %LOCALAPPDATA%\Programs)
const t0 = Date.now();
const inst = spawnSync(path.resolve(installer), ['/S'], { stdio: 'inherit', timeout: 300000 });
if (inst.status !== 0) die(`installer exited ${inst.status} ${inst.error || ''}`);
const find = (dir, name, depth) => {
  let ents = [];
  try { ents = fs.readdirSync(dir, { withFileTypes: true }); } catch (_) { return null; }
  for (const e of ents) if (e.isFile() && e.name.toLowerCase() === name) return path.join(dir, e.name);
  if (depth > 0) for (const e of ents) if (e.isDirectory()) { const f = find(path.join(dir, e.name), name, depth - 1); if (f) return f; }
  return null;
};
const exe = find(path.join(process.env.LOCALAPPDATA, 'Programs'), 'iamdirector.exe', 2);
if (!exe) die('installed iamdirector.exe not found under %LOCALAPPDATA%\\Programs');
if (!fs.existsSync(path.join(path.dirname(exe), 'resources', 'local-server', 'local', 'studio_local.py'))) die('installed app has no local server');
console.log(`installed: ${exe} (${Math.round((Date.now() - t0) / 1000)} s)`);

// 2. Start the installed app; the upstream points at a closed local port so nothing leaves the runner
const app = spawn(exe, [], {
  detached: true, stdio: 'ignore',
  env: { ...process.env, IAMDIRECTOR_GATEWAY_BASE: 'http://127.0.0.1:9/v2' },
});
const pid = app.pid;
console.log(`app pid ${pid}`);
let exited = null;
app.on('exit', (code) => { exited = code; });
const stop = () => spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'inherit' });

let ok = false;
let cfg = null;
try {
  // 3. Wait for <userData>/local/mcp.json written after the app started
  const roaming = process.env.APPDATA;
  for (let i = 0; i < 90 && !cfg; i++) {
    if (exited !== null) die(`app exited (${exited}) before its local server came up`);
    for (const d of fs.readdirSync(roaming)) {
      const f = path.join(roaming, d, 'local', 'mcp.json');
      try {
        if (fs.statSync(f).mtimeMs >= t0) { cfg = JSON.parse(fs.readFileSync(f, 'utf8')); console.log(`found ${f}`); break; }
      } catch (_) { /* not there yet */ }
    }
    if (!cfg) await sleep(2000);
  }
  if (!cfg || !/^http:\/\/127\.0\.0\.1:\d+\/mcp$/.test(cfg.url || '')) die('local server did not write a usable mcp.json within 180 s');

  // 4. The local server answers MCP initialize + tools/list
  const rpc = async (id, method, params) => {
    const res = await fetch(cfg.url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream', Authorization: `Bearer ${cfg.token}` },
      body: JSON.stringify({ jsonrpc: '2.0', id, method, params }),
    });
    const text = await res.text();
    if (res.status !== 200) die(`${method} returned HTTP ${res.status}: ${text.slice(0, 200)}`);
    return JSON.parse(text);
  };
  await rpc(1, 'initialize', { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'ci-smoke', version: '1' } });
  const tools = ((await rpc(2, 'tools/list', {})).result || {}).tools || [];
  // Lean MCP (on by default on desktop) lists only the entry tools; the full list has 20+
  const LEAN = ['act', 'inspect', 'plan', 'tx'];
  const names = tools.map((t) => t.name).sort();
  const lean = names.length === LEAN.length && LEAN.every((n, i) => names[i] === n);
  if (!lean && tools.length < 20) die(`tools/list returned only ${tools.length} tools: ${names.join(', ')}`);
  console.log(`local server OK: ${cfg.url.replace(/\/mcp$/, '')} answered tools/list with ${tools.length} tools`);
  ok = true;
} catch (e) {
  console.error(`FAIL: ${e.message}`);
} finally {
  // 5. Stop the app by the PID started above and check its server is gone
  stop();
}
await sleep(3000);
if (ok) {
  const still = await fetch(cfg.url, { method: 'POST', body: '{}' }).then(() => true, () => false);
  if (still) { console.error(`FAIL: local server still answers on ${cfg.url} after stopping pid ${pid}`); process.exit(1); }
  console.log('app stopped, local server port closed');
}
process.exit(ok ? 0 : 1);
