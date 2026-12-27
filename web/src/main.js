// InRealm WebViewer — Player Mode front-end entry.
// The browser only renders and collects input; the C++ webviewer-host owns the
// scene, the visibility policy and the authoritative player state.

import { NetClient } from './net.js';
import { PlayerInput } from './input.js';
import { WorldRenderer } from './world/world.js';
import { Hud } from './ui/hud.js';

const hud = new Hud();
const canvas = document.getElementById('view');

async function fetchJson(url) {
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) throw new Error(`${url} → HTTP ${resp.status}`);
  return resp.json();
}

async function boot() {
  let session;
  let sceneDesc;
  try {
    [session, sceneDesc] = await Promise.all([fetchJson('/api/session'), fetchJson('/api/scene')]);
  } catch (err) {
    hud.fatal(`无法从 webviewer-host 读取会话/场景信息：${err.message}`);
    return;
  }
  hud.setSession(session, sceneDesc);

  let world;
  try {
    world = new WorldRenderer(canvas, sceneDesc, {
      onToast: (m) => hud.toast(m),
    });
    await world.init((text) => hud.setLoadingText(text));
  } catch (err) {
    console.error(err);
    hud.fatal(`渲染初始化失败：${err.message || err}`);
    return;
  }

  let started = false;
  let ready = false;
  let lastState = null;
  let lastSend = 0;
  let lastFpsAt = performance.now();
  let frames = 0;
  let fps = 0;

  const input = new PlayerInput(canvas, {
    onInteract: (locked) => {
      if (started && !input.isTouch) hud.setPromptVisible(!locked);
    },
  });

  function finishLoadingIfReady() {
    if (ready || !started || !lastState) return;
    ready = true;
    input.setEnabled(true);
    hud.hideLoading();
    hud.showHud(true);
    hud.setPromptVisible(!input.isTouch && !input.pointerLocked);
  }

  const wsUrl = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/player`;
  const net = new NetClient(wsUrl, {
    onHelloOk: (msg) => {
      started = true;
      world.setSpawn(msg.spawn);
      hud.setReconnect(false);
      hud.setNet('ok');
      finishLoadingIfReady();
    },
    onState: (msg) => {
      lastState = msg;
      world.setState(msg);
      finishLoadingIfReady();
    },
    onError: (code, message) => {
      hud.toast(`Host 拒绝（${code}）：${message}`);
    },
    onDisconnected: () => {
      hud.setNet('reconnecting');
      if (started) hud.setReconnect(true);
    },
    onClose: () => {
      if (started) hud.setReconnect(true);
      hud.setNet('reconnecting');
    },
  });

  // ---- Desktop: click to enter (pointer lock). ----
  document.getElementById('playBtn').addEventListener('click', (e) => {
    e.stopPropagation();
    if (input.isTouch) {
      hud.setPromptVisible(false);
      return;
    }
    input.requestPointerLock();
  });
  canvas.addEventListener('click', () => {
    if (!input.isTouch && started && !input.pointerLocked) input.requestPointerLock();
  });
  document.addEventListener('pointerlockchange', () => {
    if (input.isTouch) return;
    const locked = document.pointerLockElement === canvas;
    hud.setPromptVisible(started && !locked);
  });

  if (input.isTouch) {
    hud.setTouchVisible(true);
    hud.setPromptVisible(false);
  }

  net.connect();

  function frame() {
    requestAnimationFrame(frame);
    const now = performance.now();
    world.renderFrame();

    frames += 1;
    if (now - lastFpsAt >= 500) {
      fps = Math.round((frames * 1000) / (now - lastFpsAt));
      frames = 0;
      lastFpsAt = now;
      hud.setFps(fps);
    }

    if (started && lastState) hud.setState(lastState);
  }
  requestAnimationFrame(frame);

  // Input is sampled on a timer (independent of the render frame rate) so the
  // authoritative host keeps receiving intents even when rendering is slow.
  setInterval(() => {
    if (!started || !net.handshaken) return;
    const intent = input.sample(!!lastState?.flying);
    net.send({ type: 'input', ...intent });
    lastSend = performance.now();
  }, 33);
}

boot().catch((err) => {
  console.error(err);
  hud.fatal(String(err?.message || err));
});