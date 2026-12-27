#!/usr/bin/env node
// Protocol end-to-end test for the Edge-extension-style module runtime.
// Usage: node tests/e2e_extensions.mjs [--build-dir build]

import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';
import os from 'node:os';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const buildDirIdx = args.indexOf('--build-dir');
const buildDir = path.resolve(root, buildDirIdx >= 0 ? args[buildDirIdx + 1] : 'build');
const hostBin = path.join(buildDir, 'native', 'webviewer-host');

// Every host instance gets throw-away library / log / extension-data dirs so
// SQLite state from a previous run can never leak into this one.
const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'wv-ext-e2e-'));
function freshHostDirs() {
  const run = fs.mkdtempSync(path.join(tmpRoot, 'host-'));
  return {
    library: path.join(run, 'library'),
    logs: path.join(run, 'ext-logs'),
    data: path.join(run, 'ext-data'),
  };
}

const failures = [];
function check(name, cond, detail = '') {
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`);
  if (!cond) failures.push(name);
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch (_) {
    return false;
  }
};

async function waitDead(pid, ms = 1500) {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    if (!alive(pid)) return true;
    await sleep(30);
  }
  return !alive(pid);
}

async function startHost(extraArgs = []) {
  const port = await freePort();
  const dirs = freshHostDirs();
  const child = spawn(hostBin, [
    '--pack', path.join(root, 'demo', 'coastal-demo.inrealm'),
    '--web-root', path.join(root, 'web'),
    '--library', dirs.library,
    '--extensions', path.join(root, 'extensions'),
    '--ext-log-dir', dirs.logs,
    '--ext-data-dir', dirs.data,
    '--port', String(port),
    ...extraArgs,
  ], { stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  child.stdout.on('data', (d) => { log += d.toString(); });
  child.stderr.on('data', (d) => { log += d.toString(); });
  const started = await new Promise((resolve) => {
    const t = setTimeout(() => resolve(false), 8000);
    const iv = setInterval(() => {
      if (log.includes('listening on http://127.0.0.1:')) {
        clearTimeout(t);
        clearInterval(iv);
        resolve(true);
      }
    }, 40);
  });
  return { child, port, log: () => log, started, base: `http://127.0.0.1:${port}` };
}

async function stopHost(h) {
  const exited = new Promise((resolve) => h.child.once('exit', (code) => resolve(code)));
  h.child.kill('SIGTERM');
  const code = await Promise.race([exited, sleep(4000).then(() => 'timeout')]);
  if (code === 'timeout') h.child.kill('SIGKILL');
  return code;
}

if (!fs.existsSync(hostBin)) {
  console.error(`webviewer-host not found at ${hostBin}; build first`);
  process.exit(2);
}

const post = (base, p, headers = {}) => fetch(`${base}${p}`, { method: 'POST', headers, body: '' });
const getJson = async (base, p, headers = {}) => {
  const r = await fetch(`${base}${p}`, { headers });
  let body = null;
  try { body = await r.json(); } catch (_) { /* ignore */ }
  return { status: r.status, body };
};

const host = await startHost();
check('host listening with extensions', host.started, host.log().split('\n')[0]);
check('startup log reports 4 extensions installed', /extensions: 4 installed/.test(host.log()), host.log().split('\n')[1] || '');

try {
  // ---------------- inventory (locked core + optional extensions) ----------------
  let { status, body: list } = await getJson(host.base, '/api/extensions');
  check('GET /api/extensions 200', status === 200);
  check('core modules are locked and always on', Array.isArray(list.core) && list.core.length === 7 &&
    list.core.every((c) => c.locked === true && c.embedded === true && c.state === 'embedded'));
  check('core ids cover mandatory runtime closure',
    list.core.some((c) => c.id === 'core.scene') && list.core.some((c) => c.id === 'core.net') &&
    list.core.some((c) => c.id === 'core.wallet'));
  const ids = list.extensions.map((e) => e.id);
  check('4 optional extensions installed', JSON.stringify(ids) === JSON.stringify(['inventory', 'marketplace', 'media', 'social']), ids.join(','));
  const byId = (l, id) => l.extensions.find((e) => e.id === id);
  const social0 = byId(list, 'social');
  check('autostart extension "social" is running after host boot', social0.state === 'running' && social0.pid > 0 && social0.autostart === true, JSON.stringify({ state: social0.state, pid: social0.pid }));
  check('autostart sidecar process is alive', alive(social0.pid), `pid ${social0.pid}`);
  for (const id of ['inventory', 'marketplace', 'media']) {
    const e = byId(list, id);
    check(`non-autostart extension "${id}" starts stopped`, e.state === 'stopped' && e.pid === 0 && e.autostart === false);
  }
  check('runningCount = 1', list.runningCount === 1 && list.totalCount === 4);

  // ---------------- mandatory core modules cannot be switched off ----------------
  let r = await post(host.base, '/api/extensions/core.scene/disable');
  let j = await r.json().catch(() => null);
  check('POST disable core.scene -> 400 core_module_locked', r.status === 400 && j && j.ok === false && j.error === 'core_module_locked', `${r.status} ${JSON.stringify(j && j.error)}`);
  r = await post(host.base, '/api/extensions/core.wallet/enable');
  j = await r.json().catch(() => null);
  check('POST enable core.wallet -> 400 core_module_locked', r.status === 400 && j && j.error === 'core_module_locked');

  // ---------------- enable -> process alive -> proxy works ----------------
  r = await post(host.base, '/api/extensions/inventory/enable');
  j = await r.json();
  const inv = j.extension;
  check('POST enable inventory -> 200 running with pid/port', r.status === 200 && j.ok === true && inv.state === 'running' && inv.pid > 0 && inv.port > 0, JSON.stringify({ pid: inv.pid, port: inv.port }));
  check('inventory process is alive', alive(inv.pid), `pid ${inv.pid}`);
  check('runningCount now 2', (await getJson(host.base, '/api/extensions')).body.runningCount === 2);

  let h = await getJson(host.base, '/ext/inventory/health');
  check('GET /ext/inventory/health via host proxy -> 200 with summary',
    h.status === 200 && h.body.ok === true && h.body.id === 'inventory' && h.body.summary === '15 个文件夹 · 22 件物品 · 5 件穿着中', JSON.stringify(h.body));
  h = await getJson(host.base, '/ext/inventory/items?folder=Objects');
  check('proxy forwards query: /ext/inventory/items?folder=Objects -> 3 items', h.status === 200 && h.body.total === 3, JSON.stringify(h.body.total));
  h = await getJson(host.base, '/ext/inventory/worn');
  check('inventory /worn -> 5 worn slots', h.status === 200 && h.body.total === 5 && h.body.items[0].slot === 'skin', JSON.stringify(h.body.total));
  h = await getJson(host.base, '/ext/inventory/folders/Objects');
  check('inventory /folders/Objects -> folder detail with items', h.status === 200 && h.body.name === 'Objects' && h.body.items.length === 3, JSON.stringify(h.body.name));
  // Security: sidecar is token-protected; the secret never leaves the host.
  const direct = await fetch(`http://127.0.0.1:${inv.port}/health`);
  check('sidecar rejects direct requests without the injected token (401)', direct.status === 401, `HTTP ${direct.status}`);
  const wrong = await fetch(`http://127.0.0.1:${inv.port}/health`, { headers: { 'X-WV-Ext-Token': 'wrong' } });
  check('sidecar rejects wrong token (401)', wrong.status === 401, `HTTP ${wrong.status}`);
  const health = await getJson(host.base, '/api/extensions');
  check('API response never leaks the sidecar token', !JSON.stringify(health.body).includes(inv.token || '___none___') && !('token' in inv));

  // ---------------- disable -> process group killed, proxy 503 ----------------
  r = await post(host.base, '/api/extensions/inventory/disable');
  j = await r.json();
  check('POST disable inventory -> 200 stopped, lastPid recorded',
    r.status === 200 && j.ok === true && j.extension.state === 'stopped' && j.extension.lastPid === inv.pid &&
    ['SIGTERM', 'SIGKILL'].includes(j.extension.lastSignal), JSON.stringify({ lastPid: j.extension.lastPid, sig: j.extension.lastSignal }));
  check('inventory process is dead after toggle off', await waitDead(inv.pid), `pid ${inv.pid}`);
  h = await getJson(host.base, '/ext/inventory/health');
  check('proxy after disable -> 503 extension_not_running', h.status === 503 && h.body.error === 'extension_not_running' && h.body.state === 'stopped', `HTTP ${h.status}`);
  check('runningCount back to 1', (await getJson(host.base, '/api/extensions')).body.runningCount === 1);

  // ---------------- plug-and-play: re-enable gets a fresh process ----------------
  r = await post(host.base, '/api/extensions/inventory/enable');
  j = await r.json();
  check('re-enable inventory -> new pid (respawn), old pid stays dead', r.status === 200 && j.extension.state === 'running' &&
    j.extension.pid > 0 && j.extension.pid !== inv.pid && !alive(inv.pid) && alive(j.extension.pid),
    `${inv.pid} -> ${j.extension.pid}`);
  const invPid2 = j.extension.pid;
  h = await getJson(host.base, '/ext/inventory/summary');
  check('respawned inventory answers via proxy', h.status === 200 && h.body.items === 22 && h.body.worn === 5 && /22 件物品/.test(h.body.text || ''), JSON.stringify({ items: h.body.items, worn: h.body.worn }));
  r = await post(host.base, '/api/extensions/inventory/enable');
  j = await r.json();
  check('enable on already running extension is idempotent (same pid)', j.ok === true && j.extension.pid === invPid2);

  // ---------------- restart kills old process and starts a new one ----------------
  const socialPid1 = social0.pid;
  r = await post(host.base, '/api/extensions/social/restart');
  j = await r.json();
  check('POST restart social -> new pid, old pid dead', r.status === 200 && j.extension.state === 'running' &&
    j.extension.pid > 0 && j.extension.pid !== socialPid1 && await waitDead(socialPid1) && alive(j.extension.pid),
    `${socialPid1} -> ${j.extension.pid}`);
  const socialPid2 = j.extension.pid;
  h = await getJson(host.base, '/ext/social/friends?online=1');
  check('restarted social answers /ext/social/friends?online=1', h.status === 200 && h.body.total === 3, JSON.stringify(h.body.total));

  // ---------------- error handling and read-only boundary ----------------
  r = await post(host.base, '/api/extensions/does-not-exist/enable');
  j = await r.json().catch(() => null);
  check('unknown extension -> 404 unknown_extension', r.status === 404 && j && j.error === 'unknown_extension');
  r = await post(host.base, '/api/extensions/inventory/explode');
  check('unknown action -> 404', r.status === 404);
  r = await post(host.base, '/api/session');
  check('POST /api/session still rejected (405): Player mode stays read-only outside extension control', r.status === 405, `HTTP ${r.status}`);
  h = await getJson(host.base, '/ext/unknown/health');
  check('proxy unknown extension -> 404', h.status === 404);
  h = await getJson(host.base, '/ext/core.scene/health');
  check('proxy cannot reach core modules -> 404', h.status === 404);

  // ---------------- host shutdown kills every sidecar it owns ----------------
  const exitCode = await stopHost(host);
  check('host exits cleanly on SIGTERM', exitCode === 0, `code ${exitCode}`);
  check('inventory sidecar killed on host shutdown', await waitDead(invPid2), `pid ${invPid2}`);
  check('autostart social sidecar killed on host shutdown', await waitDead(socialPid2), `pid ${socialPid2}`);
  check('no extension processes left behind', !alive(invPid2) && !alive(socialPid2));

  // ---------------- token-protected host: extension API & proxy require the host token ----------------
  const SECRET = 'ext-e2e-host-token-7f3a';
  const host2 = await startHost(['--token', SECRET]);
  check('second host (token mode) listening', host2.started);
  let mediaPid = 0;
  let marketplacePid = 0;
  try {
    let g = await getJson(host2.base, '/api/extensions');
    check('token mode: GET /api/extensions without token -> 401', g.status === 401);
    g = await getJson(host2.base, '/api/extensions', { 'X-WebViewer-Token': SECRET });
    check('token mode: GET /api/extensions with token -> 200', g.status === 200 && g.body.totalCount === 4);
    r = await post(host2.base, '/api/extensions/media/enable');
    check('token mode: POST enable without token -> 401', r.status === 401);
    r = await post(host2.base, '/api/extensions/media/enable', { 'X-WebViewer-Token': SECRET });
    j = await r.json();
    mediaPid = (j.extension && j.extension.pid) || 0;
    check('token mode: enable media -> running', r.status === 200 && j.extension.state === 'running' && mediaPid > 0);
    g = await getJson(host2.base, '/ext/media/now-playing');
    check('token mode: /ext proxy without token -> 401', g.status === 401);
    g = await getJson(host2.base, '/ext/media/now-playing', { 'X-WebViewer-Token': SECRET });
    check('token mode: /ext/media/now-playing -> playing', g.status === 200 && g.body.playing === true, JSON.stringify(g.body.title));

    // marketplace: listings + order -> Direct Delivery pipeline, sandbox mode
    r = await post(host2.base, '/api/extensions/marketplace/enable', { 'X-WebViewer-Token': SECRET });
    j = await r.json();
    marketplacePid = (j.extension && j.extension.pid) || 0;
    check('token mode: enable marketplace -> running', r.status === 200 && j.extension.state === 'running' && marketplacePid > 0);
    g = await getJson(host2.base, '/ext/marketplace/summary', { 'X-WebViewer-Token': SECRET });
    check('marketplace /summary -> 5 listings, 3 orders (2 delivered), all sandbox',
      g.status === 200 && g.body.listings === 5 && g.body.orders === 3 && g.body.deliveredOrders === 2 &&
      g.body.sandboxOrders === 3 && g.body.liveOrders === 0 && g.body.text === '5 件挂牌 · L$180–L$1600 · 3 笔订单（2 已投递）', JSON.stringify(g.body.text));
    g = await getJson(host2.base, '/ext/marketplace/listings?maxPrice=400&sort=price_asc', { 'X-WebViewer-Token': SECRET });
    check('marketplace /listings maxPrice+sort -> [180,240,360]', g.status === 200 && JSON.stringify(g.body.listings.map((l) => l.price)) === '[180,240,360]', JSON.stringify(g.body.listings && g.body.listings.map((l) => l.price)));
    g = await getJson(host2.base, '/ext/marketplace/orders?status=delivered', { 'X-WebViewer-Token': SECRET });
    const mktOrder = g.body.orders && g.body.orders[0];
    check('marketplace delivered order has paidAt + deliveredAt + paymentRef',
      g.status === 200 && g.body.total === 2 && mktOrder.status === 'delivered' && mktOrder.paidAt > 0 && mktOrder.deliveredAt > 0 && /^sandbox-pay-/.test(mktOrder.paymentRef), JSON.stringify(mktOrder && mktOrder.paymentRef));
    g = await getJson(host2.base, '/ext/marketplace/deliveries?status=queued', { 'X-WebViewer-Token': SECRET });
    check('marketplace queued Direct Delivery targets Received Items',
      g.status === 200 && g.body.total === 1 && g.body.deliveries[0].folder === 'Received Items' && g.body.deliveries[0].method === 'direct_delivery', JSON.stringify(g.body.deliveries && g.body.deliveries[0].folder));
    } finally {
    await stopHost(host2);
  }
  check('token-mode host shutdown killed media sidecar', await waitDead(mediaPid));
  check('token-mode host shutdown killed marketplace sidecar', await waitDead(marketplacePid));
} catch (err) {
  console.error('unexpected error:', err);
  failures.push('exception');
  try { await stopHost(host); } catch (_) { /* ignore */ }
} finally {
  fs.rmSync(tmpRoot, { recursive: true, force: true });
}

console.log(failures.length === 0 ? '\nRESULT: PASS' : `\nRESULT: FAIL (${failures.join(', ')})`);
process.exit(failures.length === 0 ? 0 : 1);