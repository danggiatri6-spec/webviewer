// InRealm WebViewer — Player Mode front-end entry.
// The browser renders the scene and collects input. Two interchangeable
// transports drive the same UI:
//   * hosted  : C++ webviewer-host over loopback/LAN (HTTP + WebSocket
//               webviewer-player/1) — the C++ PlayerWorld is authoritative;
//   * standalone (lightweight, no PC): a static scene bundle (scenes/coastal)
//               plus LocalHost.js, an in-browser simulation of the same rules,
//               serving the same message protocol.
// Core Player-mode loop: walk, chat, touch, sit, pay (sandbox currency).

import { NetClient } from './net.js';
import { LocalHost } from './localhost.js';
import { createWasmCore } from './wasmcore.js';
import { PlayerInput } from './input.js';
import { WorldRenderer } from './world/world.js';
import { Hud } from './ui/hud.js';
import { ExtensionsPanel } from './extensions.js';
import { NativeMenuBar } from './ui/native_menu.js';
import { SlLoginPanel } from './sl_login.js';
import { AppDock } from './ui/app_dock.js';

const hud = new Hud();
const canvas = document.getElementById('view');

// ---- Access token (only needed when the host is bound to a LAN address) ----
const urlParams = new URLSearchParams(location.search);
const urlToken = urlParams.get('token') || '';
// ?spectate=1 = read-only spectator link (免安装围观 / 只读观战): receives
// state + chat only, the host rejects input/chat/touch/sit/stand/pay/takeover.
const SPECTATE = urlParams.get('spectate') === '1';
if (urlToken) {
  try { sessionStorage.setItem('wv_token', urlToken); } catch (_) { /* ignore */ }
}
const TOKEN = urlToken || (() => {
  try { return sessionStorage.getItem('wv_token') || ''; } catch (_) { return ''; }
})();

function authHeaders() {
  return TOKEN ? { 'X-WebViewer-Token': TOKEN } : {};
}

async function fetchJson(url, opts = {}) {
  const resp = await fetch(url, { cache: 'no-store', ...opts, headers: { ...authHeaders(), ...(opts.headers || {}) } });
  if (!resp.ok) throw new Error(`${url} → HTTP ${resp.status}`);
  return resp.json();
}

async function loadSessionAndScene() {
  // 1) Hosted mode: talk to the C++ webviewer-host.
  try {
    const [session, sceneDesc] = await Promise.all([fetchJson('/api/session'), fetchJson('/api/scene')]);
    return { session, sceneDesc, standalone: false };
  } catch (hostErr) {
    if (location.protocol === 'file:') {
      throw new Error('请通过 HTTP 访问（静态托管或 webviewer-host）：' + hostErr.message);
    }
    // 2) Standalone lightweight web mode: static scene bundle + in-browser host.
    let bundle;
    try {
      const resp = await fetch('./scenes/coastal/scene.json', { cache: 'no-store' });
      if (!resp.ok) throw new Error(`scenes/coastal/scene.json → HTTP ${resp.status}`);
      bundle = await resp.json();
    } catch (bundleErr) {
      throw new Error(`未找到 webviewer-host（${hostErr.message}），且静态场景包不可用（${bundleErr.message}）`);
    }
    const sceneDesc = bundle.scene;
    sceneDesc.assetBase = './scenes/coastal/';
    return { session: bundle.session, sceneDesc, standalone: true, bundle };
  }
}

async function boot() {
  let session;
  let sceneDesc;
  let standalone = false;
  let bundle = null;
  try {
    ({ session, sceneDesc, standalone, bundle } = await loadSessionAndScene());
  } catch (err) {
    hud.fatal(`无法读取会话/场景信息：${err.message}`);
    return;
  }

  // ---- Interaction map (touchables / seats / pay targets) ----
  const inter = sceneDesc.interactions || {};
  const touchables = inter.touchables || [];
  const seats = inter.seats || [];
  const payTargets = inter.payTargets || [];
  const touchableById = new Map(touchables.map((t) => [t.entity, t]));
  const payByEntity = new Map(payTargets.map((p) => [p.entity, p]));
  const centerByEntity = new Map(touchables.map((t) => [t.entity, t.center]));
  let myName = (session.player && session.player.name) || (inter.player && inter.player.name) || '访客';
  let wallet = {
    currency: (inter.wallet && inter.wallet.currency) || 'L$',
    balance: (inter.wallet && (inter.wallet.balance ?? inter.wallet.startingBalance)) ?? 0,
  };

  hud.setSession(session, sceneDesc);
  hud.setPlayer(myName);
  hud.setWallet(wallet);
  hud.setHostKind(standalone ? 'local' : 'host');

  // ---- Edge-extension-style module manager (host mode only for sidecars) ----
  // Recent chat transcript kept for the read-only AI copilot context (last 60 lines).
  const recentChat = [];
  let slLogin = null; // real SL login panel (host /sl-api proxy → local gateway)
  let appDock = null; // phone-style side app drawer + bottom shortcut dock
  const extensions = new ExtensionsPanel({
    token: TOKEN,
    standalone,
    copilotContext: {
      chat: () => recentChat.slice(-60),
      player: () => ({ pos: lastState ? lastState.pos : [0, 0, 0], yaw: lastState ? lastState.yaw : 0 }),
      interactions: () => ({ touchables, seats, payTargets }),
    },
    onToast: (m) => hud.toast(m),
    onChange: (data) => hud.setExtCount(data),
    onOpenChange: (open) => {
      document.getElementById('btnExtensions')?.classList.toggle('active', open);
      if (open) {
        if (slLogin?.isOpen()) slLogin.close();
        if (appDock?.isDrawerOpen()) appDock.closeDrawer();
        if (document.pointerLockElement) document.exitPointerLock();
        input.setEnabled(false);
        hud.setPromptVisible(false);
        hud.setHint('');
      } else {
        refreshInputEnabled();
        if (ready && started && canControl() && !input.isTouch && !input.pointerLocked && !uiBusy()) input.requestPointerLock();
      }
    },
  });
  slLogin = new SlLoginPanel({
    apiFetch: (path, opts = {}) => fetch(`/sl-api${path}`, {
      cache: 'no-store', ...opts, headers: { ...authHeaders(), ...(opts.headers || {}) },
    }),
    onToast: (m) => hud.toast(m),
    onOpenChange: (open) => {
      document.getElementById('btnSlLogin')?.classList.toggle('active', open);
      if (open) {
        if (extensions.isOpen) extensions.setOpen(false);
        if (appDock?.isDrawerOpen()) appDock.closeDrawer();
        if (chatOpen) closeChat();
        if (document.pointerLockElement) document.exitPointerLock();
        input.setEnabled(false);
        hud.setPromptVisible(false);
        hud.setHint('');
      } else {
        refreshInputEnabled();
        if (ready && started && canControl() && !input.isTouch && !input.pointerLocked && !uiBusy()) input.requestPointerLock();
      }
    },
  });
  if (standalone) slLogin.setAvailable(false);

  function runAppModule(id) {
    switch (id) {
      case 'sl_login': slLogin?.toggle(); break;
      case 'extensions': extensions.toggle(); break;
      case 'pocket': if (pocketMode) exitPocket(); else enterPocket(false); break;
      case 'chat': if (chatOpen) closeChat(); else openChat(); break;
      case 'snapshot': takeSnapshot(); break;
      case 'coords': document.body.classList.toggle('hud-hide-coords'); break;
      case 'hide_ui': toggleUiHidden(); break;
      case 'inventory': extensions.openAndEnable('inventory', 'Inventory'); break;
      case 'social': extensions.openAndEnable('social', 'Social'); break;
      case 'marketplace': extensions.openAndEnable('marketplace', 'Marketplace（本地沙盒演示）'); break;
      case 'media': extensions.openAndEnable('media', 'Media'); break;
      case 'ai-copilot': extensions.openAndEnable('ai-copilot', 'AI 副驾'); break;
      default: break;
    }
  }

  appDock = new AppDock({
    onAction: (id) => {
      try { runAppModule(id); } catch (err) { hud.toast(`模块执行失败：${err.message || err}`, 3200); }
    },
    onOpenChange: (open) => {
      if (open) {
        if (extensions.isOpen) extensions.setOpen(false);
        if (slLogin?.isOpen()) slLogin.close();
        if (chatOpen) closeChat();
        if (document.pointerLockElement) document.exitPointerLock();
        input.setEnabled(false);
        hud.setPromptVisible(false);
        hud.setHint('');
      } else {
        refreshInputEnabled();
        if (ready && started && canControl() && !input.isTouch && !input.pointerLocked && !uiBusy()) input.requestPointerLock();
      }
    },
  });

  if (standalone) hud.setExtCount(null);
  else extensions.prime();

  let world;
  try {
    world = new WorldRenderer(canvas, sceneDesc, { onToast: (m) => hud.toast(m) });
    await world.init((text) => hud.setLoadingText(text));
  } catch (err) {
    console.error(err);
    hud.fatal(`渲染初始化失败：${err.message || err}`);
    return;
  }

  // ---- Runtime state ----
  let started = false;
  let ready = false;
  let lastState = null;
  let frames = 0;
  let fps = 0;
  let lastFpsAt = performance.now();
  let chatOpen = false;
  let payTarget = null; // pay target currently shown in the modal
  let pocketMode = false; // Pocket Mode: 3D render loop stopped, WS/chat kept alive
  let pocketAuto = false; // entered automatically (tab hidden), so exit on visible
  let rafId = 0;
  // Multi-client session (#1): only 'controller' can act; 'standby' is another
  // device that can click 接管控制权; 'spectate' is permanently read-only.
  let myRole = SPECTATE ? 'spectate' : 'controller';
  let myClientId = '';
  let controllerClientId = '';
  let nativeMenu = null; // SL/Firestorm native menu bar (reused menu_viewer.xml tree)
  let snapshotCount = 0; // World → Take Snapshot counter (debug/e2e)
  appDock.setVisible(myRole === 'controller');

  const chatForm = document.getElementById('chatForm');
  const chatInput = document.getElementById('chatInput');
  const chatPanel = document.getElementById('chatPanel');
  const payModal = document.getElementById('payModal');
  const payTitle = document.getElementById('payTitle');
  const payDesc = document.getElementById('payDesc');
  const payPresets = document.getElementById('payPresets');
  const payAmount = document.getElementById('payAmount');
  const payError = document.getElementById('payError');
  const payConfirm = document.getElementById('payConfirm');
  const payCancel = document.getElementById('payCancel');

  function uiBusy() {
    return chatOpen || !!payTarget || extensions.isOpen || !!slLogin?.isOpen() || !!appDock?.isDrawerOpen();
  }

  const canControl = () => myRole === 'controller';

  function refreshInputEnabled() {
    const control = canControl();
    input.setEnabled(ready && !uiBusy() && !pocketMode && control);
    if (ready && !input.isTouch) {
      hud.setPromptVisible(control && !input.pointerLocked && !uiBusy());
    }
    if (!control) {
      hud.setPromptVisible(false);
      hud.setTouchVisible(false);
      hud.setCrosshairVisible(false);
    } else if (ready) {
      hud.setCrosshairVisible(!input.isTouch);
      hud.setTouchVisible(input.isTouch);
    }
  }

  function finishLoadingIfReady() {
    if (ready || !started || !lastState) return;
    ready = true;
    hud.hideLoading();
    hud.setState(lastState);
    hud.setChatVisible(true);
    hud.setCrosshairVisible(!input.isTouch && canControl());
    hud.setTouchVisible(input.isTouch && canControl());
    hud.setPromptVisible(canControl() && !input.isTouch && !input.pointerLocked);
    refreshInputEnabled();
  }

  function applySessionRole(role, info = {}) {
    const prev = myRole;
    myRole = role === 'controller' || role === 'standby' || role === 'spectate' ? role : 'controller';
    if (typeof info.clientId === 'string') myClientId = info.clientId;
    if (typeof info.controllerClientId === 'string') controllerClientId = info.controllerClientId;
    document.body.dataset.role = myRole;
    hud.setSessionRole(myRole);
    if (myRole !== 'controller') {
      if (document.pointerLockElement) document.exitPointerLock();
      if (chatOpen) closeChat();
      if (appDock?.isDrawerOpen()) appDock.closeDrawer();
      if (payTarget) {
        payTarget = null;
        payModal.classList.add('hidden');
      }
    }
    nativeMenu?.setVisible(started && myRole === 'controller');
    appDock?.setVisible(myRole === 'controller');
    refreshInputEnabled();
    if (prev !== 'controller' && myRole === 'controller' && ready && started && !pocketMode &&
        !input.isTouch && !uiBusy()) {
      input.requestPointerLock();
    }
  }

  // ---- Pay modal ----
  function closePayModal() {
    payTarget = null;
    payModal.classList.add('hidden');
    payAmount.blur();
    refreshInputEnabled();
    if (ready && started && canControl() && !input.isTouch && !input.pointerLocked) input.requestPointerLock();
  }

  function openPayModal(target) {
    payTarget = target;
    payError.classList.add('hidden');
    payError.textContent = '';
    payTitle.textContent = `付款给「${target.label}」`;
    payDesc.textContent = `当前余额 ${wallet.balance} ${wallet.currency} · 沙盒货币，仅本地模拟，不涉及真实支付。`;
    payPresets.textContent = '';
    const presets = target.presets || [5, 10, 25];
    for (const amount of presets) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = `${wallet.currency}${amount}`;
      btn.dataset.amount = String(amount);
      btn.addEventListener('click', () => {
        payAmount.value = String(amount);
        for (const b of payPresets.children) b.classList.toggle('active', b === btn);
      });
      payPresets.appendChild(btn);
    }
    payPresets.firstElementChild?.classList.add('active');
    payAmount.value = String(presets[0] || 5);
    payAmount.max = String(target.maxAmount || 100000);
    payModal.classList.remove('hidden');
    if (document.pointerLockElement) document.exitPointerLock();
    input.setEnabled(false);
    hud.setHint('');
    payAmount.focus();
  }

  payCancel.addEventListener('click', closePayModal);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && payTarget) {
      e.preventDefault();
      closePayModal();
    } else if (e.key === 'Escape' && slLogin?.isOpen()) {
      e.preventDefault();
      slLogin.close();
    } else if (e.key === 'Escape' && appDock?.isDrawerOpen()) {
      e.preventDefault();
      appDock.closeDrawer();
    } else if (e.key === 'Escape' && extensions.isOpen) {
      e.preventDefault();
      extensions.setOpen(false);
    }
  });
  // While the pointer is locked the HUD buttons are unreachable: G opens the panel.
  document.addEventListener('keydown', (e) => {
    if (e.code !== 'KeyH' || e.repeat || e.altKey || e.ctrlKey || e.metaKey || !started || chatOpen || payTarget || slLogin?.isOpen() || appDock?.isDrawerOpen()) return;
    const typingH = e.target instanceof HTMLElement && ((e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') || e.target.tagName === 'TEXTAREA');
    if (typingH) return;
    e.preventDefault();
    if (pocketMode) exitPocket();
    else if (!extensions.isOpen) enterPocket(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.code !== 'KeyG' || e.repeat || !started || chatOpen || payTarget || slLogin?.isOpen() || appDock?.isDrawerOpen()) return;
    const typing = e.target instanceof HTMLElement && ((e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') || e.target.tagName === 'TEXTAREA');
    if (typing) return;
    if (extensions.isOpen || input.pointerLocked || (ready && started)) {
      e.preventDefault();
      extensions.toggle();
    }
  });
  payAmount.addEventListener('input', () => {
    for (const b of payPresets.children) b.classList.toggle('active', b.dataset.amount === payAmount.value);
  });
  payAmount.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      payConfirm.click();
    } else if (e.key === 'Escape') {
      closePayModal();
    }
  });

  // ---- Pocket Mode (#4): stop three.js rendering, keep the connection alive ----
  function enterPocket(auto = false) {
    if (pocketMode || !started) return;
    pocketMode = true;
    pocketAuto = !!auto;
    stopRenderLoop();
    input.setEnabled(false);
    if (document.pointerLockElement) document.exitPointerLock();
    if (extensions.isOpen) extensions.setOpen(false);
    if (appDock?.isDrawerOpen()) appDock.closeDrawer();
    if (chatOpen) closeChat();
    hud.setHint('');
    hud.setPromptVisible(false);
    hud.setFps(0);
    hud.setPocket(true, pocketAuto);
    hud.setPocketInfo(net && net.handshaken
      ? '连接保持 · 聊天与地块音频继续 · 点一下恢复 3D 画面'
      : '正在重连 Host · 点一下恢复 3D 画面');
  }

  function exitPocket() {
    if (!pocketMode) return;
    pocketMode = false;
    pocketAuto = false;
    world.resetClock();
    hud.setPocket(false);
    startRenderLoop();
    refreshInputEnabled();
    if (ready && started && canControl() && !input.isTouch && !uiBusy()) input.requestPointerLock();
  }

  document.getElementById('pocketOverlay')?.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    exitPocket();
  });
  document.getElementById('pocketResume')?.addEventListener('click', (e) => {
    e.stopPropagation();
    exitPocket();
  });
  // Auto Pocket Mode when the tab/app goes to background (phone locked / switched away).
  document.addEventListener('visibilitychange', () => {
    if (!started) return;
    if (document.hidden) {
      if (!pocketMode) enterPocket(true);
    } else if (pocketMode && pocketAuto) {
      exitPocket();
    }
  });

  // ---- Chat ----
  function openChat() {
    if (!started || chatOpen || payTarget) return;
    if (!canControl()) {
      hud.toast(myRole === 'spectate' ? '只读观战模式不能发言' : '本端只读，请先接管控制权再操作');
      return;
    }
    chatOpen = true;
    chatPanel.classList.remove('hidden');
    chatForm.classList.remove('hidden');
    if (document.pointerLockElement) document.exitPointerLock();
    input.setEnabled(false);
    hud.setPromptVisible(false);
    hud.setHint('');
    chatInput.value = '';
    chatInput.focus();
  }

  function closeChat() {
    if (!chatOpen) return;
    chatOpen = false;
    chatForm.classList.add('hidden');
    chatInput.blur();
    refreshInputEnabled();
    if (ready && started && canControl() && !input.isTouch && !input.pointerLocked) input.requestPointerLock();
  }

  chatForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = chatInput.value.trim();
    if (text) net.send({ type: 'chat', text });
    closeChat();
  });
  chatInput.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeChat();
    }
  });

  // ---- Input ----
  const input = new PlayerInput(canvas, {
    onInteract: (locked) => {
      if (started && !input.isTouch) hud.setPromptVisible(!locked && !uiBusy());
    },
  });
  input.setEnabled(false);

  // ---- Player actions (decided by the host; UI only sends intents) ----
  function nearestSeat() {
    if (!lastState) return null;
    let best = null;
    let bestDist = Infinity;
    for (const s of seats) {
      if (!Array.isArray(s.pos)) continue;
      const dx = s.pos[0] - lastState.pos[0];
      const dy = s.pos[1] - lastState.pos[1];
      const d = Math.hypot(dx, dy);
      if (d <= (s.range ?? 2.5) && d < bestDist) {
        best = s;
        bestDist = d;
      }
    }
    return best;
  }

  function nearestPayTarget(maxDist = 6.0) {
    if (!lastState) return null;
    let best = null;
    let bestDist = Infinity;
    for (const p of payTargets) {
      const c = centerByEntity.get(p.entity);
      if (!c) continue;
      const d = Math.hypot(c[0] - lastState.pos[0], c[1] - lastState.pos[1]);
      if (d <= maxDist && d < bestDist) {
        best = p;
        bestDist = d;
      }
    }
    return best;
  }

  function doTouch() {
    if (!net.handshaken || !lastState) return;
    const picked = world.pickCenter();
    if (picked && touchableById.has(picked)) net.send({ type: 'touch', entity: picked });
    else net.send({ type: 'touch' });
  }

  function doSitToggle() {
    if (!net.handshaken || !lastState) return;
    if (lastState.sitting) {
      net.send({ type: 'stand' });
      return;
    }
    const seat = nearestSeat();
    net.send(seat ? { type: 'sit', seat: seat.seatId } : { type: 'sit' });
  }

  function doPay() {
    if (!net.handshaken || !lastState) return;
    const picked = world.pickCenter();
    let target = picked ? payByEntity.get(picked) : null;
    if (!target) target = nearestPayTarget();
    if (!target) {
      hud.toast('附近没有可以付款的对象（靠近小费箱，或准星对准它）');
      return;
    }
    openPayModal(target);
  }

  payConfirm.addEventListener('click', () => {
    if (!payTarget) return;
    const amount = Number(payAmount.value);
    if (!Number.isInteger(amount) || amount < 1) {
      payError.textContent = '请输入正整数金额';
      payError.classList.remove('hidden');
      return;
    }
    payError.classList.add('hidden');
    net.send({ type: 'pay', entity: payTarget.entity, amount });
  });

  // ---- Native SL/Firestorm menu (reused from sl-hybrid-viewer XUI) ----
  // Menu structure comes from web/native-menu.json (tools/extract_native_menu.py).
  // Only entries with a real WebViewer capability are enabled; everything else
  // stays in its native position but greyed out with a concrete reason.
  function nativeUnavailableReason(path) {
    if (path.startsWith('Build')) return 'Build / Creator 编辑模式未在 WebViewer Player 版开放';
    if (path.startsWith('Avatar')) return 'Avatar 外观编辑尚未接入（当前为轻量化身）';
    if (path.startsWith('World')) return '该世界操作需要真实 SL 会话或原生 Viewer 模块，尚未接入';
    if (path.startsWith('Communicate')) return '该通讯功能需要真实 SL 会话 / 语音模块，尚未接入';
    if (path.startsWith('Me')) return '该账户/偏好设置尚未迁移到 WebViewer';
    if (path.startsWith('Help')) return '该帮助入口依赖原生 Viewer 模块，尚未接入';
    return '尚未接通到 WebViewer 能力层';
  }

  function toggleUiHidden() {
    const hidden = document.body.classList.toggle('hud-ui-hidden');
    if (hidden && document.pointerLockElement) document.exitPointerLock();
    hud.toast(hidden ? '已隐藏界面（Me → Hide UI 或 Alt+H 恢复）' : '已恢复界面', hidden ? 2400 : 1400);
  }

  function takeSnapshot() {
    try {
      const url = world.captureSnapshot();
      if (!url || !url.startsWith('data:image/png')) throw new Error('无法读取当前帧');
      snapshotCount += 1;
      const a = document.createElement('a');
      a.href = url;
      a.download = `inrealm-snapshot-${Date.now()}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      hud.toast(`已保存快照（PNG，约 ${Math.max(1, Math.round(url.length * 0.75 / 1024))} KB）`, 2600);
    } catch (err) {
      hud.toast(`快照失败：${err.message || err}`, 3200);
    }
  }

  function showAbout() {
    const title = sceneDesc?.title || sceneDesc?.name || 'InRealm 场景';
    const conn = standalone ? 'standalone · WASM 共享核心' : 'C++ webviewer-host · webviewer-player/1';
    hud.toast(`InRealm WebViewer（非 Linden Lab 官方客户端）· 菜单复用 Second Life / Firestorm 原生 XUI（sl-hybrid-viewer）· 场景「${title}」· 连接 ${conn}`, 5600);
  }

  function resolveNativeCommand(item, path = '') {
    const fn = item?.function || '';
    const param = item?.parameter || '';
    const key = `${fn} ${param}`.trim();
    const hostOnlyReason = '此能力需要 C++ Host 扩展运行时（standalone 模式不可用；Host 端执行）';
    const extFocus = (id, label) => ({
      enabled: !standalone,
      reason: standalone ? hostOnlyReason : '',
      run: () => { extensions.openAndEnable(id, label); },
    });

    // Native external links (Help → Wiki / Knowledge Base, Me → account pages ...)
    if (fn === 'Advanced.ShowURL' || fn === 'PromptShowURL') {
      const m = String(param).match(/https?:\/\/[^\s"']+/);
      const url = m ? m[0] : '';
      if (url) {
        let u;
        try { u = new URL(url); } catch (_) { u = null; }
        if (u && (u.protocol === 'https:' || u.protocol === 'http:')) {
          return {
            enabled: true,
            run: () => window.open(u.href, '_blank', 'noopener,noreferrer'),
          };
        }
      }
      return { enabled: false, reason: '链接参数无效' };
    }

    switch (key) {
      // Me
      case 'Floater.Toggle inventory':
        return extFocus('inventory', 'Inventory');
      case 'Floater.ToggleOrBringToFront marketplace_listings':
        return extFocus('marketplace', 'Marketplace（本地沙盒演示）');
      case 'View.ToggleUI':
        return {
          enabled: true,
          checked: document.body.classList.contains('hud-ui-hidden'),
          run: toggleUiHidden,
        };

      // Communicate
      case 'Communicate.NearbyChat':
      case 'Floater.ToggleOrBringToFront im_container':
        return {
          enabled: true,
          checked: chatOpen,
          run: () => { if (chatOpen) closeChat(); else openChat(); },
        };
      case 'SideTray.PanelPeopleTab friends_panel':
      case 'SideTray.PanelPeopleTab groups_panel':
        return extFocus('social', 'Social');

      // World
      case 'Floater.Toggle performance':
        return {
          enabled: started,
          checked: pocketMode,
          reason: started ? '' : '尚未连接 Host',
          run: () => { if (pocketMode) exitPocket(); else enterPocket(false); },
        };
      case 'Floater.Show snapshot':
        return { enabled: true, run: takeSnapshot };
      case 'ToggleControl NavBarShowCoordinates':
        return {
          enabled: true,
          checked: !document.body.classList.contains('hud-hide-coords'),
          run: () => document.body.classList.toggle('hud-hide-coords'),
        };
      case 'HybridWorld.InRealmLogin':
        return {
          enabled: !standalone && started,
          reason: standalone ? hostOnlyReason : (started ? '' : '尚未连接 Host'),
          run: () => { slLogin?.open(); },
        };
      case 'InRealm.OpenLocalScene':
      case 'InRealm.CloseLocalScene':
      case 'InRealm.ExportLocalScene':
      case 'InRealm.PublishScene':
        return { enabled: false, reason: '本地 .inrealm 场景包管理尚未在 WebViewer 中接入' };
      case 'World.TeleportHome':
      case 'World.SetHomeLocation':
      case 'World.CreateLandmark':
        return { enabled: false, reason: '需要真实 SL 会话（Home / Landmark 由 SL 服务器管理）' };

      // Help
      case 'Floater.Show sl_about':
        return { enabled: true, run: showAbout };

      default:
        return { enabled: false, reason: nativeUnavailableReason(path) };
    }
  }

  async function initNativeMenu() {
    const root = document.getElementById('nativeMenu');
    if (!root) return;
    nativeMenu = new NativeMenuBar({
      root,
      resolve: resolveNativeCommand,
      onCommand: (item, res) => {
        try { res.run?.(item); } catch (err) { hud.toast(`菜单命令失败：${err.message || err}`, 3200); }
      },
    });
    try {
      const resp = await fetch('./native-menu.json', { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      nativeMenu.setData(data);
      const st = data.stats || {};
      document.body.dataset.nativeMenuStats = `${st.visibleTopLevel ?? 0}/${st.topLevel ?? 0}/${st.leaves ?? 0}`;
      window.__wvNativeMenu = {
        stats: () => data.stats || {},
        topMenus: () => (data.menus || []).filter((m) => m.visible !== false).map((m) => m.name),
      };
    } catch (err) {
      console.warn('[webviewer] native-menu.json unavailable:', err);
    }
    nativeMenu.setVisible(started && canControl());
  }

  // Alt+H restores the HUD after native "Hide UI" (menu bar stays visible too).
  document.addEventListener('keydown', (ev) => {
    if (ev.altKey && (ev.key === 'h' || ev.key === 'H')) {
      ev.preventDefault();
      toggleUiHidden();
    }
  });

  // ---- Transport ----
  const handlers = {
    onHelloOk: (msg) => {
      started = true;
      if (msg.player && msg.player.name) myName = msg.player.name;
      if (msg.wallet) wallet = { currency: msg.wallet.currency || wallet.currency, balance: msg.wallet.balance ?? wallet.balance };
      hud.setPlayer(myName);
      hud.setWallet(wallet);
      world.setSpawn(msg.spawn);
      hud.setReconnect(false);
      hud.setNet('ok');
      const s = msg.session || {};
      applySessionRole(s.role || (SPECTATE ? 'spectate' : 'controller'), s);
      hud.showHud(true);
      finishLoadingIfReady();
    },
    onSession: (msg) => {
      if (myRole !== 'controller' && msg.role === 'controller') {
        hud.toast(msg.message || '已接管控制权', 2600);
      }
      if (typeof msg.role === 'string') applySessionRole(msg.role, msg);
    },
    onState: (msg) => {
      lastState = msg;
      world.setState(msg);
      finishLoadingIfReady();
    },
    onError: (code, message) => {
      if (code === 'bad_chat' || code === 'chat_too_fast') {
        hud.toast(code === 'chat_too_fast' ? '发言太快了，稍等片刻' : '消息内容无效');
        return;
      }
      if (code === 'not_controller' || code === 'spectator_read_only') {
        hud.toast(message || (code === 'spectator_read_only' ? '只读观战模式不能操作' : '本端只读，请先接管控制权'), 3200);
        return;
      }
      hud.toast(`Host 拒绝（${code}）：${message}`);
    },
    onDisconnected: () => {
      hud.setNet('reconnecting');
      if (started) hud.setReconnect(true);
      if (pocketMode) hud.setPocketInfo('连接断开，正在重连 Host…（聊天会在恢复后补齐）');
    },
    onClose: () => {
      if (started) hud.setReconnect(true);
      hud.setNet('reconnecting');
      if (pocketMode) hud.setPocketInfo('与 Host 的连接已断开，正在重连…');
    },
    onChat: (msg) => {
      hud.appendChatLine(msg);
      recentChat.push({ name: msg.name || '访客', text: msg.text || '', from: msg.from || 'player', timeMs: msg.timeMs });
      if (recentChat.length > 60) recentChat.splice(0, recentChat.length - 60);
      if (pocketMode) hud.setPocketInfo(`最新消息 ${msg.name || '?'}：${msg.text || ''}`);
    },
    onChatLog: (list) => {
      hud.clearChat();
      recentChat.length = 0;
      for (const msg of list) {
        hud.appendChatLine(msg);
        recentChat.push({ name: msg.name || '访客', text: msg.text || '', from: msg.from || 'player', timeMs: msg.timeMs });
      }
      if (recentChat.length > 60) recentChat.splice(0, recentChat.length - 60);
    },
    onTouchResult: (res) => {
      if (res.ok) {
        hud.toast(`触碰了「${res.label}」`, 1600);
      } else if (res.reason === 'out_of_reach') {
        hud.toast(`「${res.label || '目标'}」太远了，靠近一点再触碰`, 2200);
      } else if (res.reason === 'not_touchable') {
        hud.toast('这个对象不能触碰', 1800);
      } else if (res.reason === 'nothing_in_reach') {
        hud.toast('视线前方没有可触碰的对象', 1800);
      }
    },
    onSitResult: (res) => {
      if (res.ok) hud.toast(`已坐下：${res.label}（按 X 或移动键站起）`, 2000);
    },
    onStandResult: (res) => {
      if (res.ok) hud.toast('已站起', 1400);
    },
    onPayResult: (res) => {
      if (res.ok) {
        if (typeof res.balance === 'number') {
          wallet = { currency: res.currency || wallet.currency, balance: res.balance };
          hud.setWallet(wallet);
        }
        closePayModal();
        hud.toast(`付款成功：${res.currency}${res.amount} → ${res.label}（回执 ${res.receiptId}，余额 ${res.balance}）`, 4200);
      } else {
        const reasons = {
          insufficient_funds: `余额不足（当前 ${res.balance} ${res.currency || wallet.currency}）`,
          bad_amount: '金额无效：请输入不超过上限的正整数',
          not_payable: '这个对象不接受付款',
        };
        const text = reasons[res.reason] || res.message || '付款失败';
        payError.textContent = text;
        payError.classList.remove('hidden');
        if (typeof res.balance === 'number') {
          wallet = { currency: res.currency || wallet.currency, balance: res.balance };
          hud.setWallet(wallet);
        }
      }
    },
    onWallet: (msg) => {
      wallet = { currency: msg.currency || wallet.currency, balance: msg.balance ?? wallet.balance };
      hud.setWallet(wallet);
    },
  };

  let net;
  if (standalone) {
    // Shared C++ core compiled to WebAssembly (same SceneRuntime/PlayerWorld/
    // InteractionMap as the native host); pure-JS LocalHost if unavailable.
    let core = null;
    try {
      core = await createWasmCore(bundle, './scenes/coastal/');
      hud.setHostKind('local-wasm');
    } catch (err) {
      console.warn('[webviewer] WASM core unavailable, using JS LocalHost fallback:', err);
      hud.setHostKind('local');
    }
    net = new LocalHost(bundle, handlers, core);
  } else {
    const params = new URLSearchParams();
    if (TOKEN) params.set('token', TOKEN);
    if (SPECTATE) params.set('spectate', '1');
    const qs = params.toString();
    const wsUrl = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/player${qs ? `?${qs}` : ''}`;
    net = new NetClient(wsUrl, handlers);
  }
  await initNativeMenu();
  net.connect();

  // ---- Desktop: click to enter (pointer lock). ----
  document.getElementById('playBtn').addEventListener('click', (e) => {
    e.stopPropagation();
    if (input.isTouch || !canControl()) {
      hud.setPromptVisible(false);
      return;
    }
    input.requestPointerLock();
  });
  canvas.addEventListener('click', () => {
    if (!input.isTouch && canControl() && started && !input.pointerLocked && !uiBusy() && ready) input.requestPointerLock();
  });
  document.addEventListener('pointerlockchange', () => {
    if (input.isTouch) return;
    const locked = document.pointerLockElement === canvas;
    input.pointerLocked = locked; // keep in sync even when lock was requested from Play button
    hud.setPromptVisible(canControl() && started && !locked && !uiBusy());
  });
  document.getElementById('btnTakeover')?.addEventListener('click', (e) => {
    e.stopPropagation();
    if (myRole !== 'standby') return;
    hud.toast('正在接管控制权…', 1400);
    net.send({ type: 'takeover' });
  });

  if (input.isTouch) {
    hud.setTouchVisible(true);
    hud.setPromptVisible(false);
  }

  // ---- Render loop ----
  let lastHintAt = 0;
  function updateHint(now) {
    if (now - lastHintAt < 150) return;
    lastHintAt = now;
    if (!started || !lastState || uiBusy()) return;
    if (!canControl()) {
      hud.setHint('');
      return;
    }
    const parts = [];
    if (lastState.sitting) parts.push('已坐下 · 按 X 或移动键站起');
    const seat = lastState.sitting ? null : nearestSeat();
    if (seat) parts.push(`按 X 坐下「${seat.label}」`);
    const aimed = world.pickCenter();
    if (aimed && touchableById.has(aimed)) {
      parts.push(`E 触碰「${touchableById.get(aimed).label}」`);
    } else if (!lastState.sitting && !seat) {
      parts.push('X 坐下');
    }
    parts.push('P 付款', 'Enter 聊天');
    hud.setHint(parts.join(' · '));
  }

  function frame() {
    rafId = 0;
    if (pocketMode) return;
    const now = performance.now();
    world.renderFrame();
    updateHint(now);

    frames += 1;
    if (now - lastFpsAt >= 500) {
      fps = Math.round((frames * 1000) / (now - lastFpsAt));
      frames = 0;
      lastFpsAt = now;
      hud.setFps(fps);
    }
    if (started && lastState) hud.setState(lastState);
    rafId = requestAnimationFrame(frame);
  }

  function startRenderLoop() {
    if (rafId || pocketMode) return;
    world.resetClock();
    frames = 0;
    lastFpsAt = performance.now();
    rafId = requestAnimationFrame(frame);
  }

  function stopRenderLoop() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
  }

  // Debug/telemetry hook used by browser e2e and future perf HUD.
  window.__wvDebug = {
    frames: () => world.frameCount,
    pocket: () => pocketMode,
    quality: () => world.qualityInfo(),
    role: () => myRole,
    clientId: () => myClientId,
    controllerClientId: () => controllerClientId,
    state: () => lastState,
    snapshotCount: () => snapshotCount,
    nativeMenuVisible: () => !!nativeMenu?.isVisible(),
    slState: () => document.body.dataset.slState || 'logged_out',
    slPanelOpen: () => !!slLogin?.isOpen(),
    appDrawer: () => appDock?.state() || { visible: false, open: false, items: [] },
  };
  startRenderLoop();

  // ---- Authoritative input loop ----
  // Movement is sampled on a timer independent of the render frame rate so the
  // host keeps receiving intents even when rendering is slow (software GL).
  setInterval(() => {
    if (pocketMode || !started || !net.handshaken || !ready) return;
    if (!uiBusy() && canControl()) {
      const intent = input.sample(!!lastState?.flying);
      net.send({ type: 'input', ...intent });
      const act = input.takeActions();
      if (act.touch) doTouch();
      if (act.sit) doSitToggle();
      if (act.pay) doPay();
      if (act.chat) openChat();
    }
  }, 33);
}

boot().catch((err) => {
  console.error(err);
  hud.fatal(String(err && err.message ? err.message : err));
});