#!/usr/bin/env node
// Protocol end-to-end test for webviewer-host (HTTP + WebSocket, Node 22+).
// Usage: node tests/e2e_protocol.mjs [--build-dir build]

import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const buildDirIdx = args.indexOf('--build-dir');
const buildDir = path.resolve(root, buildDirIdx >= 0 ? args[buildDirIdx + 1] : 'build');
const hostBin = path.join(buildDir, 'native', 'webviewer-host');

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

if (!fs.existsSync(hostBin)) {
  console.error(`webviewer-host not found at ${hostBin}; build first`);
  process.exit(2);
}

const port = await freePort();
const child = spawn(hostBin, [
  '--pack', path.join(root, 'demo', 'coastal-demo.inrealm'),
  '--web-root', path.join(root, 'web'),
  '--library', path.join(root, 'build', 'e2e-library'),
  '--port', String(port),
], { stdio: ['ignore', 'pipe', 'pipe'] });

let serverLog = '';
child.stdout.on('data', (d) => { serverLog += d.toString(); });
child.stderr.on('data', (d) => { serverLog += d.toString(); });

const started = await new Promise((resolve) => {
  const t = setTimeout(() => resolve(false), 5000);
  child.stdout.on('data', () => {
    if (serverLog.includes('listening on http://127.0.0.1:')) { clearTimeout(t); resolve(true); }
  });
});
check('host listening', started, serverLog.split('\n')[0]);

const base = `http://127.0.0.1:${port}`;
let ws = null;

try {
  // ---------------- HTTP ----------------
  const health = await fetch(`${base}/api/health`).then((r) => r.json());
  check('GET /api/health', health.ok === true && health.app === 'webviewer');

  const session = await fetch(`${base}/api/session`).then((r) => r.json());
  check('GET /api/session declares Player read-only mode',
    session.playerMode === 'player' && session.readOnly === true && session.mode === 'local' && session.protocol === 'webviewer-player/1');

  const scene = await fetch(`${base}/api/scene`).then((r) => r.json());
  check('GET /api/scene has terrain/water/models/layers/policy',
    scene.world.hasTerrain === true && scene.world.hasWater === true && scene.models.length === 5 &&
    scene.layers.length === 1 && scene.layers[0].minZ === -12 && scene.layers[0].maxZ === 28 &&
    scene.policy.readOnly === true && scene.policy.playerMode === 'player');
  check('water params resolved', scene.water.present === true && Math.abs(scene.water.waveAmplitude - 0.16) < 1e-4);

  const glb = await fetch(`${base}/assets/assets/models/lighthouse.glb`);
  const glbBuf = Buffer.from(await glb.arrayBuffer());
  check('GET pack asset (GLB)', glb.status === 200 && glbBuf.subarray(0, 4).toString() === 'glTF' && glbBuf.length > 1000);

  const traversal = await fetch(`${base}/assets/../manifest.json`);
  check('asset path traversal rejected', traversal.status === 404 || traversal.status === 400);

  const traversal2 = await fetch(`${base}/%2e%2e/%2e%2e/etc/passwd`);
  check('static path traversal rejected', traversal2.status === 400 || traversal2.status === 404);

  const index = await fetch(`${base}/`);
  const indexText = await index.text();
  check('static index.html served', index.status === 200 && indexText.includes('InRealm WebViewer'));

  const post = await fetch(`${base}/api/scene`, { method: 'POST', body: '{}' });
  check('HTTP write rejected (405)', post.status === 405);

  // ---------------- WebSocket ----------------
  const messages = [];
  ws = new WebSocket(`ws://127.0.0.1:${port}/ws/player`);
  ws.addEventListener('message', (ev) => {
    try { messages.push(JSON.parse(ev.data)); } catch { /* ignore */ }
  });
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve);
    ws.addEventListener('error', () => reject(new Error('ws error')));
    setTimeout(() => reject(new Error('ws open timeout')), 3000);
  });
  const send = (obj) => ws.send(JSON.stringify(obj));
  async function waitFor(pred, timeoutMs = 1500) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const found = messages.find(pred);
      if (found) return found;
      await sleep(20);
    }
    return null;
  }
  const takeLast = (type) => messages.filter((m) => m.type === type).slice(-1)[0] || null;

  // Before hello: input is rejected with handshake_required.
  send({ type: 'input', move: [1, 0] });
  let err = await waitFor((m) => m.type === 'error' && m.code === 'handshake_required');
  check('input before hello → handshake_required', !!err);

  // Wrong protocol.
  messages.length = 0;
  send({ type: 'hello', protocol: 'nope/1' });
  err = await waitFor((m) => m.type === 'error' && m.code === 'bad_protocol');
  check('hello with wrong protocol → bad_protocol', !!err);

  // Bad JSON.
  messages.length = 0;
  ws.send('{not json');
  err = await waitFor((m) => m.type === 'error' && m.code === 'bad_json');
  check('malformed JSON → bad_json', !!err);

  // Ping/pong.
  messages.length = 0;
  send({ type: 'ping', t: 12345 });
  const pong = await waitFor((m) => m.type === 'pong');
  check('ping → pong echo', !!pong && pong.t === 12345);

  // Hello.
  messages.length = 0;
  send({ type: 'hello', protocol: 'webviewer-player/1' });
  const hello = await waitFor((m) => m.type === 'hello_ok');
  check('hello → hello_ok', !!hello && hello.tickRate === 30 && hello.scene.id === 'scene_webviewer_coast');
  check('hello_ok carries read-only session + spawn + layer bounds',
    hello.session.readOnly === true && hello.session.playerMode === 'player' &&
    Math.abs(hello.spawn.x) < 1e-3 && Math.abs(hello.spawn.y) < 1e-3 && hello.spawn.z > 20 &&
    hello.layers.length === 1 && hello.layers[0].minZ === -12 && hello.layers[0].maxZ === 28);
  const state0 = await waitFor((m) => m.type === 'state');
  check('state broadcast after hello', !!state0 && Array.isArray(state0.pos) && state0.onGround === true && state0.flying === false);

  // Read-only: creator/edit messages rejected.
  for (const type of ['edit', 'create_entity', 'delete_entity', 'publish', 'save_scene', 'rez_object']) {
    messages.length = 0;
    send({ type, payload: { anything: true } });
    const e = await waitFor((m) => m.type === 'error');
    check(`Player mode rejects "${type}" as read_only`, !!e && e.code === 'read_only', e ? e.message : 'no reply');
  }

  // Input validation.
  messages.length = 0;
  send({ type: 'input', move: ['a', 1] });
  err = await waitFor((m) => m.type === 'error' && m.code === 'bad_input');
  check('invalid input types → bad_input', !!err);

  // Walk forward: authoritative state must move the player.
  await sleep(150);
  const before = takeLast('state');
  send({ type: 'input', move: [1, 0], run: true, look: [0, 0], vertical: 0 });
  await sleep(700);
  const after = takeLast('state');
  check('input move forward changes authoritative position',
    !!before && !!after && after.pos[0] > before.pos[0] + 1.5 && Math.abs(after.pos[1] - before.pos[1]) < 0.05,
    `x ${before?.pos?.[0]?.toFixed(2)} → ${after?.pos?.[0]?.toFixed(2)}`);
  check('terrain collision keeps feet on the surface', Math.abs(after.pos[2] - after.groundZ) < 1e-3 && after.onGround === true);

  // Stop and verify no residual movement (input release).
  send({ type: 'input', move: [0, 0], look: [0, 0], vertical: 0 });
  await sleep(120);
  const stopA = takeLast('state');
  await sleep(350);
  const stopB = takeLast('state');
  check('released input stops movement', Math.abs(stopA.pos[0] - stopB.pos[0]) < 0.01 && Math.abs(stopA.pos[1] - stopB.pos[1]) < 0.01);

  // Look yaw integrates on the host.
  const yawBefore = takeLast('state').yaw;
  send({ type: 'input', move: [0, 0], look: [0.5, 0], vertical: 0 });
  await sleep(150);
  const yawAfter = takeLast('state').yaw;
  check('look dyaw rotates authoritative yaw', Math.abs((yawAfter - yawBefore) - 0.5) < 0.05, `${yawBefore.toFixed(2)} → ${yawAfter.toFixed(2)}`);

  // Jump edge.
  send({ type: 'input', move: [0, 0], look: [0, 0], jump: true, vertical: 0 });
  await sleep(250);
  const jumpState = takeLast('state');
  check('jump edge leaves the ground (airborne)', jumpState.onGround === false && jumpState.groundZ > 0);
  await sleep(1100);
  check('lands back on ground', takeLast('state').onGround === true);

  // Fly toggle + ceiling clamp.
  send({ type: 'input', move: [0, 0], look: [0, 0], fly: true, vertical: 1 });
  await sleep(1200);
  const flyState = takeLast('state');
  check('fly toggle ascends and clamps at layer ceiling (28 m)', flyState.flying === true && Math.abs(flyState.pos[2] - 28) < 0.05, `z=${flyState.pos[2]}`);

  // Disconnect clears input: reconnect and check the player is not drifting.
  ws.close();
  await sleep(200);
  const ws2 = new WebSocket(`ws://127.0.0.1:${port}/ws/player`);
  const msgs2 = [];
  ws2.addEventListener('message', (ev) => msgs2.push(JSON.parse(ev.data)));
  await new Promise((res, rej) => { ws2.addEventListener('open', res); setTimeout(() => rej(new Error('timeout')), 2000); });
  ws2.send(JSON.stringify({ type: 'hello', protocol: 'webviewer-player/1' }));
  await sleep(300);
  const s1 = msgs2.filter((m) => m.type === 'state').slice(-1)[0];
  await sleep(350);
  const s2 = msgs2.filter((m) => m.type === 'state').slice(-1)[0];
  // The player state persists across reconnects (authoritative host); the held
  // "ascend" input from before the disconnect must NOT still be applied.
  const d = Math.abs(s1.pos[2] - s2.pos[2]);
  check('disconnect cleared input (no residual motion)', !!s1 && !!s2 &&
    d < 0.01 && Math.abs(s2.pos[2] - flyState.pos[2]) < 0.05 && s2.flying === true,
    `z=${s2.pos[2]} d=${d.toFixed(4)} flying=${s2.flying}`);
  ws2.close();
} catch (e) {
  check('unexpected exception', false, String(e && e.stack || e));
} finally {
  try { ws?.close(); } catch { /* ignore */ }
  child.kill('SIGTERM');
  await sleep(150);
}

console.log(failures.length ? `RESULT: FAIL (${failures.join(', ')})` : 'RESULT: PASS');
process.exit(failures.length ? 1 : 0);