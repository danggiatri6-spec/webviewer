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
    scene.world.hasTerrain === true && scene.world.hasWater === true && scene.models.length === 7 &&
    scene.layers.length === 1 && scene.layers[0].minZ === -12 && scene.layers[0].maxZ === 28 &&
    scene.policy.readOnly === true && scene.policy.playerMode === 'player');
  check('water params resolved', scene.water.present === true && Math.abs(scene.water.waveAmplitude - 0.16) < 1e-4);
  check('GET /api/scene exposes interaction map (touchables/seats/payTargets/wallet)',
    !!scene.interactions && scene.interactions.touchables.length === 7 && scene.interactions.seats.length === 1 &&
    scene.interactions.payTargets.length === 1 && scene.interactions.seats[0].seatId === 'bench_seat' &&
    scene.interactions.payTargets[0].entity === 'tip_jar' && scene.interactions.wallet.balance === 1000 &&
    scene.interactions.player.name === '访客');
  check('models carry GLB bounds and world centre',
    scene.models.every((m) => m.bounds && Array.isArray(m.bounds.min) && Array.isArray(m.worldCenter)));
  check('session advertises player name and features',
    session.player && session.player.name === '访客' &&
    ['walk', 'chat', 'touch', 'sit', 'pay'].every((f) => session.features.includes(f)));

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
  check('hello_ok carries player name and sandbox wallet',
    hello.player && hello.player.name === '访客' && hello.wallet && hello.wallet.currency === 'L$' && hello.wallet.balance === 1000);
  const chatLog0 = await waitFor((m) => m.type === 'chat_log');
  check('chat_log sent after hello_ok/state', !!chatLog0 && Array.isArray(chatLog0.messages));

  // Read-only: creator/edit messages rejected.
  for (const type of ['edit', 'create_entity', 'delete_entity', 'publish', 'save_scene', 'rez_object']) {
    messages.length = 0;
    send({ type, payload: { anything: true } });
    const e = await waitFor((m) => m.type === 'error');
    check(`Player mode rejects "${type}" as read_only`, !!e && e.code === 'read_only', e ? e.message : 'no reply');
  }

  // ---------------- Chat ----------------
  messages.length = 0;
  send({ type: 'chat', text: '  你好，海岸！  ' });
  const chat1 = await waitFor((m) => m.type === 'chat' && m.from === 'player');
  check('chat broadcast to player with host-assigned name and trimmed text',
    !!chat1 && chat1.name === '访客' && chat1.text === '你好，海岸！' && chat1.channel === 'local' && typeof chat1.timeMs === 'number',
    chat1 ? chat1.text : 'no chat');
  messages.length = 0;
  send({ type: 'chat', text: '连发测试' });
  const tooFast = await waitFor((m) => m.type === 'error' && m.code === 'chat_too_fast');
  check('chat rate limit → chat_too_fast', !!tooFast);
  messages.length = 0;
  send({ type: 'chat', text: '   \n\t  ' });
  err = await waitFor((m) => m.type === 'error' && m.code === 'bad_chat');
  check('empty/whitespace chat → bad_chat', !!err);
  messages.length = 0;
  send({ type: 'chat', text: 42 });
  err = await waitFor((m) => m.type === 'error' && m.code === 'bad_chat');
  check('non-string chat → bad_chat', !!err);
  await sleep(300);

  // ---------------- Touch ----------------
  messages.length = 0;
  send({ type: 'touch', entity: 'tip_jar' });
  const touchOk = await waitFor((m) => m.type === 'touch_result');
  const touchChat = await waitFor((m) => m.type === 'chat' && m.from === 'object' && m.entity === 'tip_jar');
  check('touch entity tip_jar → touch_result ok + object chat line',
    !!touchOk && touchOk.ok === true && touchOk.label === '小费箱' && !!touchChat && touchChat.name === '小费箱' && touchChat.text.includes('小费'),
    touchOk ? `ok=${touchOk.ok} label=${touchOk.label}` : 'no result');
  messages.length = 0;
  send({ type: 'touch', entity: 'dock' });
  const touchFar = await waitFor((m) => m.type === 'touch_result');
  check('touch out-of-reach entity → out_of_reach', !!touchFar && touchFar.ok === false && touchFar.reason === 'out_of_reach', touchFar ? JSON.stringify(touchFar) : 'no result');
  messages.length = 0;
  send({ type: 'touch', entity: 'lighthouse' }); // listed with distance 40 → reachable from spawn
  const touchLight = await waitFor((m) => m.type === 'touch_result');
  const lightChat = await waitFor((m) => m.type === 'chat' && m.entity === 'lighthouse');
  check('touch lighthouse (range 40 m) → ok + lighthouse line', !!touchLight && touchLight.ok === true && !!lightChat);
  messages.length = 0;
  send({ type: 'touch', entity: 'ghost' });
  const touchNot = await waitFor((m) => m.type === 'touch_result');
  check('touch unknown entity → not_touchable', !!touchNot && touchNot.ok === false && touchNot.reason === 'not_touchable');
  // Ray touch: aim the view ray at the tip jar (world (2.4, -1.6)), then touch without entity.
  await sleep(300);
  messages.length = 0;
  send({ type: 'input', move: [0, 0], look: [-0.588, -0.42], vertical: 0 });
  await sleep(180);
  const aimState = takeLast('state');
  send({ type: 'touch' });
  const rayHit = await waitFor((m) => m.type === 'touch_result');
  check('touch without entity ray-casts the view direction (hits tip_jar)',
    !!rayHit && rayHit.ok === true && rayHit.entity === 'tip_jar',
    rayHit ? JSON.stringify({ ok: rayHit.ok, entity: rayHit.entity, reason: rayHit.reason, yaw: aimState?.yaw, pitch: aimState?.pitch }) : 'no result');
  // Aim at the sky: nothing in reach.
  messages.length = 0;
  send({ type: 'input', move: [0, 0], look: [0, 0.9], vertical: 0 });
  await sleep(150);
  send({ type: 'touch' });
  const rayMiss = await waitFor((m) => m.type === 'touch_result');
  check('touch toward empty sky → nothing_in_reach', !!rayMiss && rayMiss.ok === false && rayMiss.reason === 'nothing_in_reach');
  // Reset view to +X level (yaw 0, pitch 0) for the walking tests below.
  {
    const st = takeLast('state');
    const dyaw = Math.atan2(Math.sin(-st.yaw), Math.cos(-st.yaw));
    send({ type: 'input', move: [0, 0], look: [dyaw, -st.pitch], vertical: 0 });
    await sleep(150);
    const st2 = takeLast('state');
    check('view reset to +X level', Math.abs(st2.yaw) < 0.02 && Math.abs(st2.pitch) < 0.02);
  }

  // ---------------- Sit / stand ----------------
  messages.length = 0;
  send({ type: 'sit' });
  const sitRes = await waitFor((m) => m.type === 'sit_result');
  check('sit (nearest seat within range) → sit_result ok bench_seat', !!sitRes && sitRes.ok === true && sitRes.seatId === 'bench_seat', sitRes ? JSON.stringify(sitRes) : 'no result');
  await sleep(160);
  const seated = takeLast('state');
  check('seated state: sitting=true, seatId=bench_seat, eyeHeight=0.85',
    !!seated && seated.sitting === true && seated.seatId === 'bench_seat' && Math.abs(seated.eyeHeight - 0.85) < 1e-4 && seated.flying === false,
    seated ? `sitting=${seated.sitting} eye=${seated.eyeHeight}` : 'no state');
  // Seated: fly/vertical are ignored, looking still works.
  messages.length = 0;
  send({ type: 'input', move: [0, 0], run: false, fly: true, vertical: 1, look: [0.2, 0] });
  await sleep(300);
  const afterSeatedInput = takeLast('state');
  check('seated ignores fly/vertical but still turns the view',
    !!afterSeatedInput && afterSeatedInput.sitting === true && afterSeatedInput.flying === false &&
    Math.abs(afterSeatedInput.pos[0] - seated.pos[0]) < 1e-3 && Math.abs(afterSeatedInput.pos[2] - seated.pos[2]) < 1e-3 &&
    Math.abs(afterSeatedInput.yaw - (seated.yaw + 0.2)) < 0.02,
    afterSeatedInput ? `x=${afterSeatedInput.pos[0]} yaw=${afterSeatedInput.yaw}` : 'no state');
  // Standing up releases the seat; eye height returns to 1.7 and feet are on the ground.
  messages.length = 0;
  send({ type: 'stand' });
  const standRes = await waitFor((m) => m.type === 'stand_result');
  await sleep(120);
  const stood = takeLast('state');
  check('stand → stand_result ok, on ground at 1.7 m eye height',
    !!standRes && standRes.ok === true && !!stood && stood.sitting === false && Math.abs(stood.eyeHeight - 1.7) < 1e-4 &&
    stood.onGround === true && Math.abs(stood.pos[2] - stood.groundZ) < 1e-3);
  messages.length = 0;
  send({ type: 'stand' });
  const standAgain = await waitFor((m) => m.type === 'stand_result');
  check('stand when not sitting → ok=false reason not_sitting', !!standAgain && standAgain.ok === false && standAgain.reason === 'not_sitting');
  messages.length = 0;
  send({ type: 'sit', seat: 'dock_seat' });
  err = await waitFor((m) => m.type === 'error' && m.code === 'unknown_seat');
  check('sit with unknown seat → unknown_seat', !!err);
  // Sit again, then auto-stand with a movement input.
  messages.length = 0;
  send({ type: 'sit', seat: 'bench_seat' });
  const sit2 = await waitFor((m) => m.type === 'sit_result');
  await sleep(120);
  check('sit with explicit seat id while in range → ok', !!sit2 && sit2.ok === true);
  send({ type: 'input', move: [1, 0], run: false, vertical: 0 });
  await sleep(260);
  send({ type: 'input', move: [0, 0], run: false, vertical: 0 });
  await sleep(160);
  const autoStood = takeLast('state');
  check('movement input while seated stands the player up',
    !!autoStood && autoStood.sitting === false && Math.abs(autoStood.eyeHeight - 1.7) < 1e-4 && autoStood.onGround === true);
  // Sitting reset the facing to the seat yaw: normalise the view to +X level again
  // (the walking / jumping / flying tests below assume yaw 0).
  {
    send({ type: 'input', move: [0, 0], run: false, vertical: 0 });
    await sleep(100);
    const st = takeLast('state');
    const dyaw = Math.atan2(Math.sin(-st.yaw), Math.cos(-st.yaw));
    send({ type: 'input', move: [0, 0], look: [dyaw, -st.pitch], vertical: 0 });
    await sleep(150);
    const st2 = takeLast('state');
    check('view reset to +X level after sitting', Math.abs(st2.yaw) < 0.02 && Math.abs(st2.pitch) < 0.02, `yaw=${st2.yaw}`);
  }

  // ---------------- Pay (sandbox L$) ----------------
  messages.length = 0;
  send({ type: 'pay', entity: 'tip_jar', amount: 10 });
  const pay1 = await waitFor((m) => m.type === 'pay_result');
  const wallet1 = await waitFor((m) => m.type === 'wallet');
  const payChat = await waitFor((m) => m.type === 'chat' && m.from === 'object' && m.entity === 'tip_jar' && m.text.includes('L$10'));
  check('pay tip_jar L$10 → pay_result ok, receipt, balance 990, wallet + thank-you chat',
    !!pay1 && pay1.ok === true && typeof pay1.receiptId === 'string' && pay1.receiptId.startsWith('rcpt_') &&
    pay1.amount === 10 && pay1.balance === 990 && pay1.currency === 'L$' && !!wallet1 && wallet1.balance === 990 && !!payChat,
    pay1 ? JSON.stringify({ ok: pay1.ok, balance: pay1.balance, receiptId: pay1.receiptId }) : 'no result');
  for (const [label, body, reason] of [
    ['amount 0', { type: 'pay', entity: 'tip_jar', amount: 0 }, 'bad_amount'],
    ['fractional amount', { type: 'pay', entity: 'tip_jar', amount: 1.5 }, 'bad_amount'],
    ['amount above maxAmount (500)', { type: 'pay', entity: 'tip_jar', amount: 600 }, 'bad_amount'],
    ['missing entity', { type: 'pay', entity: '', amount: 5 }, 'not_payable'],
    ['non-payable object', { type: 'pay', entity: 'lighthouse', amount: 5 }, 'not_payable'],
    ['string amount', { type: 'pay', entity: 'tip_jar', amount: '5' }, 'bad_amount'],
  ]) {
    messages.length = 0;
    send(body);
    const r = await waitFor((m) => m.type === 'pay_result');
    check(`pay rejected: ${label} → ${reason}`, !!r && r.ok === false && r.reason === reason, r ? r.reason : 'no result');
  }
  messages.length = 0;
  send({ type: 'pay', entity: 'tip_jar', amount: 480 });
  const pay2 = await waitFor((m) => m.type === 'pay_result');
  messages.length = 0;
  send({ type: 'pay', entity: 'tip_jar', amount: 500 });
  const pay3 = await waitFor((m) => m.type === 'pay_result');
  check('insufficient funds rejected (balance 510, pay 500 → still ok? no: 510 >= 500 ok, then 100 fails)',
    !!pay2 && pay2.ok === true && pay2.balance === 510 && !!pay3 && pay3.ok === true && pay3.balance === 10);
  messages.length = 0;
  send({ type: 'pay', entity: 'tip_jar', amount: 100 });
  const pay4 = await waitFor((m) => m.type === 'pay_result');
  check('pay 100 with balance 10 → insufficient_funds (no debit)', !!pay4 && pay4.ok === false && pay4.reason === 'insufficient_funds' && pay4.balance === 10);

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
  await sleep(1600);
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

// ---------------- Token auth (PC streaming / non-loopback protection) ----------------
try {
  const port2 = await freePort();
  const child2 = spawn(hostBin, [
    '--pack', path.join(root, 'demo', 'coastal-demo.inrealm'),
    '--web-root', path.join(root, 'web'),
    '--library', path.join(root, 'build', 'e2e-library'),
    '--port', String(port2),
    '--token', 'e2e-secret-token',
  ], { stdio: ['ignore', 'pipe', 'pipe'] });
  let log2 = '';
  child2.stdout.on('data', (d) => { log2 += d.toString(); });
  child2.stderr.on('data', (d) => { log2 += d.toString(); });
  const up = await new Promise((resolve) => {
    const t = setTimeout(() => resolve(false), 5000);
    child2.stdout.on('data', () => { if (log2.includes('listening on')) { clearTimeout(t); resolve(true); } });
  });
  check('token host listening and prints token URL', up && log2.includes('?token=e2e-secret-token'));
  const base2 = `http://127.0.0.1:${port2}`;
  const noTok = await fetch(`${base2}/api/session`);
  check('without token: /api/session → 401', noTok.status === 401);
  const noTokAsset = await fetch(`${base2}/assets/assets/models/tip-jar.glb`);
  check('without token: /assets → 401', noTokAsset.status === 401);
  const qTok = await fetch(`${base2}/api/scene?token=e2e-secret-token`);
  check('with ?token=: /api/scene → 200', qTok.status === 200);
  const hTok = await fetch(`${base2}/api/session`, { headers: { 'X-WebViewer-Token': 'e2e-secret-token' } });
  check('with X-WebViewer-Token: /api/session → 200', hTok.status === 200);
  const wrongTok = await fetch(`${base2}/api/session`, { headers: { 'X-WebViewer-Token': 'wrong' } });
  check('wrong token → 401', wrongTok.status === 401);
  const indexOpen = await fetch(`${base2}/`);
  check('static page still loads (token is read from the URL by the page)', indexOpen.status === 200);
  let wsNoTokFailed = false;
  await new Promise((resolve) => {
    const bad = new WebSocket(`ws://127.0.0.1:${port2}/ws/player`);
    bad.addEventListener('open', () => resolve());
    bad.addEventListener('error', () => { wsNoTokFailed = true; resolve(); });
    bad.addEventListener('close', () => resolve());
    setTimeout(resolve, 1500);
  });
  check('ws without token rejected', wsNoTokFailed);
  const wsTok = new WebSocket(`ws://127.0.0.1:${port2}/ws/player?token=e2e-secret-token`);
  const msgsTok = [];
  wsTok.addEventListener('message', (ev) => { try { msgsTok.push(JSON.parse(ev.data)); } catch { /* ignore */ } });
  await new Promise((res, rej) => { wsTok.addEventListener('open', res); wsTok.addEventListener('error', () => rej(new Error('ws error'))); setTimeout(() => rej(new Error('timeout')), 2000); });
  wsTok.send(JSON.stringify({ type: 'hello', protocol: 'webviewer-player/1' }));
  await sleep(250);
  check('ws with ?token= handshakes', msgsTok.some((m) => m.type === 'hello_ok'));
  wsTok.close();
  child2.kill('SIGTERM');
  await sleep(150);
} catch (e) {
  check('token test exception', false, String(e && e.stack || e));
}


// ---------------- Multi-client session: spectator + cross-device takeover (#1) ----------------
try {
  const port3 = await freePort();
  const child3 = spawn(hostBin, [
    '--pack', path.join(root, 'demo', 'coastal-demo.inrealm'),
    '--web-root', path.join(root, 'web'),
    '--library', path.join(root, 'build', 'e2e-library'),
    '--port', String(port3),
  ], { stdio: ['ignore', 'pipe', 'pipe'] });
  let log3 = '';
  child3.stdout.on('data', (d) => { log3 += d.toString(); });
  child3.stderr.on('data', (d) => { log3 += d.toString(); });
  const up = await new Promise((resolve) => {
    const t = setTimeout(() => resolve(false), 5000);
    child3.stdout.on('data', () => { if (log3.includes('listening on')) { clearTimeout(t); resolve(true); } });
  });
  check('session host listening', up);
  const base3 = `http://127.0.0.1:${port3}`;

  async function connectClient(suffix = '', helloExtra = {}) {
    const ws = new WebSocket(`ws://127.0.0.1:${port3}/ws/player${suffix}`);
    const msgs = [];
    ws.addEventListener('message', (ev) => { try { msgs.push(JSON.parse(ev.data)); } catch { /* ignore */ } });
    await new Promise((res, rej) => {
      ws.addEventListener('open', res);
      ws.addEventListener('error', () => rej(new Error('ws error')));
      setTimeout(() => rej(new Error('ws open timeout')), 3000);
    });
    const send = (obj) => ws.send(JSON.stringify(obj));
    const waitFor = async (pred, timeoutMs = 1500) => {
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const found = msgs.find(pred);
        if (found) return found;
        await sleep(20);
      }
      return null;
    };
    send({ type: 'hello', protocol: 'webviewer-player/1', ...helloExtra });
    const hello = await waitFor((m) => m.type === 'hello_ok');
    await waitFor((m) => m.type === 'state');
    return { ws, msgs, send, waitFor, hello };
  }
  const postTakeover = (body) => fetch(`${base3}/api/session/takeover`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? '' : JSON.stringify(body),
  });
  const lastState = (c) => c.msgs.filter((m) => m.type === 'state').slice(-1)[0];

  // A: first device becomes controller (single-client flow preserved).
  const A = await connectClient();
  check('A hello → controller role', !!A.hello && A.hello.session.role === 'controller' &&
    A.hello.session.multiClient === true && typeof A.hello.session.clientId === 'string' &&
    A.hello.session.clientId.length > 0 && A.hello.session.controllerClientId === A.hello.session.clientId,
    JSON.stringify(A.hello?.session));
  const aId = A.hello.session.clientId;

  // B: second device connecting normally becomes standby (read-only until takeover).
  const B = await connectClient();
  check('B hello → standby role, controller is A', !!B.hello && B.hello.session.role === 'standby' &&
    B.hello.session.controllerClientId === aId, JSON.stringify(B.hello?.session));
  B.msgs.length = 0;
  B.send({ type: 'input', move: [1, 0] });
  B.send({ type: 'chat', text: 'from standby' });
  B.send({ type: 'sit' });
  await sleep(250);
  const bRejected = B.msgs.filter((m) => m.type === 'error' && m.code === 'not_controller');
  check('standby input/chat/sit rejected with not_controller', bRejected.length >= 3);

  // Controller A still moves the authoritative world; B sees the same state.
  const aBefore = lastState(A).pos[0];
  A.send({ type: 'input', move: [1, 0], look: [0, 0] });
  await sleep(350);
  A.send({ type: 'input', move: [0, 0], look: [0, 0] });
  await sleep(80);
  const aState = lastState(A);
  const bState = lastState(B);
  check('controller A input moves avatar and standby B receives state',
    Math.abs(aState.pos[0] - aBefore) > 0.05 && Math.abs(bState.pos[0] - aState.pos[0]) < 0.05,
    `before=${aBefore.toFixed(2)} after=${aState.pos[0].toFixed(2)} b=${bState.pos[0].toFixed(2)}`);

  // C: ?spectate=1 share link, permanently read-only.
  const C = await connectClient('?spectate=1');
  check('C ?spectate=1 hello → spectate role', !!C.hello && C.hello.session.role === 'spectate' &&
    C.hello.session.spectate === true, JSON.stringify(C.hello?.session));
  const cId = C.hello.session.clientId;
  C.msgs.length = 0;
  C.send({ type: 'input', move: [1, 0] });
  C.send({ type: 'chat', text: 'spectator says hi' });
  C.send({ type: 'touch', entity: 'lighthouse_door' });
  C.send({ type: 'sit' });
  C.send({ type: 'stand' });
  C.send({ type: 'pay', entity: 'tip_jar', amount: 5 });
  C.send({ type: 'takeover' });
  await sleep(300);
  const cRejected = C.msgs.filter((m) => m.type === 'error' && m.code === 'spectator_read_only');
  check('spectator input/chat/touch/sit/stand/pay/takeover rejected (spectator_read_only)', cRejected.length >= 7,
    `rejected=${cRejected.length}`);
  const cSawState = C.msgs.some((m) => m.type === 'state');
  check('spectator still receives state broadcasts', cSawState);

  // HTTP: read-only spectator connection can never be promoted by takeover.
  let r = await postTakeover({ clientId: cId });
  check('POST takeover for spectator → 409 spectate_cannot_takeover', r.status === 409 &&
    (await r.json()).error === 'spectate_cannot_takeover');

  // HTTP session info lists all clients and the controller.
  let info = await fetch(`${base3}/api/session/info`).then((x) => x.json());
  check('GET /api/session/info reports controller + clients + spectatorCount',
    info.controllerConnected === true && info.controllerClientId === aId && info.clientCount === 3 &&
    info.spectatorCount === 1 && info.clients.some((c) => c.clientId === cId && c.role === 'spectate') &&
    info.clients.some((c) => c.clientId === B.hello.session.clientId && c.role === 'standby'), JSON.stringify(info));

  // WS takeover: B takes control, A is demoted with a clear message.
  const bId = B.hello.session.clientId;
  A.msgs.length = 0;
  B.msgs.length = 0;
  B.send({ type: 'takeover' });
  const bPromoted = await B.waitFor((m) => m.type === 'session' && m.role === 'controller');
  const aDemoted = await A.waitFor((m) => m.type === 'session' && m.role === 'standby');
  check('WS takeover promotes B to controller', !!bPromoted && bPromoted.controllerClientId === bId &&
    bPromoted.event === 'takeover' && !!bPromoted.message);
  check('old controller A is demoted to standby with switch notice', !!aDemoted &&
    aDemoted.controllerClientId === bId && /另一台设备/.test(aDemoted.message || ''), JSON.stringify(aDemoted));
  A.msgs.length = 0;
  A.send({ type: 'input', move: [1, 0] });
  const aNowRejected = await A.waitFor((m) => m.type === 'error' && m.code === 'not_controller');
  check('demoted A input rejected (not_controller)', !!aNowRejected);
  await B.waitFor((m) => m.type === 'state');
  const bPosBefore = lastState(B).pos[0];
  B.send({ type: 'input', move: [1, 0], look: [0, 0] });
  await sleep(350);
  B.send({ type: 'input', move: [0, 0], look: [0, 0] });
  await sleep(80);
  check('new controller B moves the avatar', Math.abs(lastState(B).pos[0] - bPosBefore) > 0.05,
    `before=${bPosBefore.toFixed(2)} after=${lastState(B).pos[0].toFixed(2)}`);

  // HTTP takeover back to A (the future QR/扫码接管 path).
  A.msgs.length = 0;
  B.msgs.length = 0;
  r = await postTakeover({ clientId: aId });
  const takeoverBody = await r.json();
  check('POST /api/session/takeover {clientId:A} → 200', r.status === 200 && takeoverBody.ok === true &&
    takeoverBody.takenOverBy === aId && takeoverBody.controllerClientId === aId, JSON.stringify(takeoverBody));
  const aBack = await A.waitFor((m) => m.type === 'session' && m.role === 'controller');
  const bDemoted = await B.waitFor((m) => m.type === 'session' && m.role === 'standby');
  check('HTTP takeover switches roles (A controller, B standby)', !!aBack && !!bDemoted &&
    bDemoted.controllerClientId === aId);
  info = await fetch(`${base3}/api/session/info`).then((x) => x.json());
  check('session info reflects new controller A', info.controllerClientId === aId);
  r = await postTakeover({});
  check('POST takeover without clientId with several players → 400 client_required', r.status === 400 &&
    (await r.json()).error === 'client_required');
  r = await postTakeover({ clientId: 'no-such-client' });
  check('POST takeover unknown client → 404 unknown_client', r.status === 404 &&
    (await r.json()).error === 'unknown_client');

  // Controller disconnect: held input stops, standby is notified, no auto-promotion.
  B.msgs.length = 0;
  A.ws.close();
  await sleep(300);
  const bOffline = await B.waitFor((m) => m.type === 'session' && m.reason === 'controller_offline');
  check('controller disconnect notifies standby (controller_offline)', !!bOffline && bOffline.role === 'standby' &&
    bOffline.controllerConnected === false && bOffline.controllerClientId === '', JSON.stringify(bOffline));
  info = await fetch(`${base3}/api/session/info`).then((x) => x.json());
  check('session info: controller disconnected, standby not auto-promoted',
    info.controllerConnected === false && info.controllerClientId === '' &&
    info.clients.some((c) => c.clientId === bId && c.role === 'standby'), JSON.stringify(info));

  // A fresh normal client becomes controller automatically when none is connected.
  const D = await connectClient();
  check('first client after controller left auto-becomes controller', !!D.hello &&
    D.hello.session.role === 'controller', JSON.stringify(D.hello?.session));
  info = await fetch(`${base3}/api/session/info`).then((x) => x.json());
  check('session info reflects auto-promoted D', info.controllerClientId === D.hello.session.clientId &&
    info.controllerConnected === true);

  // Spectator link stays read-only even while it is the only "new" observer.
  const E = await connectClient('?spectate=1');
  check('spectator joining while controller online stays spectate', !!E.hello &&
    E.hello.session.role === 'spectate' && E.hello.session.controllerClientId === D.hello.session.clientId);

  for (const c of [B, C, D, E]) { try { c.ws.close(); } catch { /* ignore */ } }
  await sleep(120);
  info = await fetch(`${base3}/api/session/info`).then((x) => x.json());
  check('after all clients disconnect: controller offline, 0 clients', info.controllerConnected === false &&
    info.clientCount === 0, JSON.stringify(info));
  child3.kill('SIGTERM');
  await sleep(150);
} catch (e) {
  check('multi-client session test exception', false, String(e && e.stack || e));
}

console.log(failures.length ? `RESULT: FAIL (${failures.join(', ')})` : 'RESULT: PASS');
process.exit(failures.length ? 1 : 0);