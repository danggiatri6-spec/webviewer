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
import { SlWorldOverlay } from './sl_world.js';
import { SlMinimap } from './ui/sl_minimap.js';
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
      chat: () => {
        const slCtx = slLogin?.getCopilotContext?.();
        if (slCtx && Array.isArray(slCtx.chats) && slCtx.chats.length > 0) {
          return slCtx.chats.slice(-60);
        }
        return recentChat.slice(-60);
      },
      player: () => ({ pos: lastState ? lastState.pos : [0, 0, 0], yaw: lastState ? lastState.yaw : 0 }),
      interactions: () => ({ touchables, seats, payTargets }),
      slWorld: () => slLogin?.getCopilotContext?.() || null,
    },
    slBridge: {
      isConnected: () => !!slLogin?.isRegionConnected?.(),
      isLoggedIn: () => !!slLogin?.webSession,
      fetchInventoryTree: () => slLogin?.fetchInventoryTree?.(),
      fetchInventoryFolder: (fid, refresh) => slLogin?.fetchInventoryFolder?.(fid, refresh),
      fetchSocialFriends: () => slLogin?.fetchSocialFriends?.(),
      fetchParcelMedia: (refresh) => slLogin?.fetchParcelMedia?.(refresh),
      openImForAgent: (id, name) => { extensions.setOpen(false); slLogin?.openImForAgent?.(id, name); },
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
  let slWorldOverlay = null;
  const slMinimap = new SlMinimap({
    onPickCoords: (x, y) => {
      if (slLogin?.tpX) slLogin.tpX.value = String(x);
      if (slLogin?.tpY) slLogin.tpY.value = String(y);
      hud.toast(`已选小地图坐标 (${x}, ${y})，打开 SL 面板点击传送即可前往`, 2600);
    },
  });
  slLogin = new SlLoginPanel({
    apiFetch: (path, opts = {}) => fetch(`/sl-api${path}`, {
      cache: 'no-store', ...opts, headers: { ...authHeaders(), ...(opts.headers || {}) },
    }),
    onToast: (m) => hud.toast(m),
    onPocketInfo: (text) => { if (pocketMode) hud.setPocketInfo(text); },
    onWorldSnapshot: (snap) => {
      if (!slWorldOverlay && world?.scene) {
        slWorldOverlay = new SlWorldOverlay(world.scene, {
          fetchTextureBlob: (id, tier) => slLogin.fetchTextureBlob(id, tier),
          fetchMeshJson: (id, tier) => slLogin.fetchMeshJson(id, tier),
        });
        if (world.quality?.lowEnd) slWorldOverlay.setProxyThreshold(48);
        world.addTickCallback((t) => slWorldOverlay.updateAnimations(t));
      }
      if (slWorldOverlay) slWorldOverlay.applySnapshot(snap, world?.current || { x: 0, y: 0, z: 2 });
      slMinimap.setVisible(!!slWorldOverlay?.isVisible?.());
      slMinimap.update(snap, lastState?.yaw || 0);
    },
    onTerrainSnapshot: (snap) => {
      if (!slWorldOverlay && world?.scene) {
        slWorldOverlay = new SlWorldOverlay(world.scene, {
          fetchTextureBlob: (id, tier) => slLogin.fetchTextureBlob(id, tier),
          fetchMeshJson: (id, tier) => slLogin.fetchMeshJson(id, tier),
        });
        if (world.quality?.lowEnd) slWorldOverlay.setProxyThreshold(48);
        world.addTickCallback((t) => slWorldOverlay.updateAnimations(t));
      }
      if (slWorldOverlay) slWorldOverlay.applyTerrain(snap, world?.current || { x: 0, y: 0, z: 2 });
    },
    onSyncChange: (active) => {
      if (!slWorldOverlay && active && world?.scene) {
        slWorldOverlay = new SlWorldOverlay(world.scene, {
          fetchTextureBlob: (id, tier) => slLogin.fetchTextureBlob(id, tier),
          fetchMeshJson: (id, tier) => slLogin.fetchMeshJson(id, tier),
        });
      }
      if (slWorldOverlay) {
        slWorldOverlay.setVisible(active);
        if (!active) slWorldOverlay.clear();
      }
      if (active && typeof slLogin?.moneyBalance === 'number') {
        hud.setWallet({ currency: 'L$', balance: slLogin.moneyBalance });
      } else if (!active) {
        hud.setWallet(wallet);
      }
      if (active) hud.toast('已开启 SL 实景 3D 叠加渲染', 2000);
    },
    onBalanceChange: (bal) => {
      if (slLogin?.isLiveSyncActive() && typeof bal === 'number' && Number.isFinite(bal)) {
        hud.setWallet({ currency: 'L$', balance: bal });
      } else if (bal == null) {
        hud.setWallet(wallet);
      }
    },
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

  // ---- Pay modal (sandbox + real SL two-step confirmation) ----
  let slPayArmed = null; // { confirmToken, destId, amount, isObject }
  let slPayBusy = false;

  function disarmRealSlPay() {
    slPayArmed = null;
    payConfirm.classList.remove('pay-armed');
    payConfirm.textContent = payTarget?.isRealSl ? '校验并准备付款' : '确认付款';
  }

  function renderPayPresets(presets, currency = 'L$') {
    payPresets.textContent = '';
    for (const amount of presets) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = `${currency}${amount}`;
      btn.dataset.amount = String(amount);
      btn.addEventListener('click', () => {
        payAmount.value = String(amount);
        for (const b of payPresets.children) b.classList.toggle('active', b === btn);
        if (payTarget?.isRealSl) disarmRealSlPay();
      });
      payPresets.appendChild(btn);
    }
    payPresets.firstElementChild?.classList.add('active');
    if (presets.length > 0) payAmount.value = String(presets[0]);
  }

  function closePayModal() {
    payTarget = null;
    slPayArmed = null;
    slPayBusy = false;
    payConfirm.disabled = false;
    payConfirm.classList.remove('pay-armed');
    payConfirm.textContent = '确认付款';
    payDesc.classList.remove('sl-real-pay-warn');
    payAmount.disabled = false;
    payModal.classList.add('hidden');
    payAmount.blur();
    refreshInputEnabled();
    if (ready && started && canControl() && !input.isTouch && !input.pointerLocked) input.requestPointerLock();
  }

  function openPayModal(target) {
    payTarget = target;
    slPayArmed = null;
    slPayBusy = false;
    payConfirm.disabled = false;
    payConfirm.classList.remove('pay-armed');
    payError.classList.add('hidden');
    payError.textContent = '';
    payAmount.disabled = target.allowCustom === false;
    if (target.isRealSl) {
      const balText = typeof slLogin?.moneyBalance === 'number' ? `L$ ${slLogin.moneyBalance}` : '查询中';
      payTitle.textContent = `真实 SL 付款给「${target.label}」`;
      payDesc.textContent = `⚠️ 真实 Second Life L$ 转账（当前余额 ${balText}）· 需点击两次确认以防误付。`;
      payDesc.classList.add('sl-real-pay-warn');
      payConfirm.textContent = '校验并准备付款';
      renderPayPresets(target.presets || [1, 5, 10, 20], 'L$');
      payAmount.max = String(target.maxAmount || 10000);
    } else {
      payTitle.textContent = `付款给「${target.label}」`;
      payDesc.textContent = `当前余额 ${wallet.balance} ${wallet.currency} · 沙盒货币，仅本地模拟，不涉及真实支付。`;
      payDesc.classList.remove('sl-real-pay-warn');
      payConfirm.textContent = '确认付款';
      renderPayPresets(target.presets || [5, 10, 25], wallet.currency);
      payAmount.max = String(target.maxAmount || 100000);
    }
    payModal.classList.remove('hidden');
    if (document.pointerLockElement) document.exitPointerLock();
    input.setEnabled(false);
    hud.setHint('');
    if (!payAmount.disabled) payAmount.focus();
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
  const btnCameraMode = document.getElementById('btnCameraMode');
  function syncCameraModeLabel() {
    if (!btnCameraMode || !world) return;
    const is3p = world.getCameraMode() === 'third';
    btnCameraMode.textContent = is3p
      ? '当前：第三人称（弹簧臂防白墙）· 点击切回第一人称 (V)'
      : '切换第三人称视角（弹簧臂防白墙遮挡 · 快捷键 V）';
  }
  btnCameraMode?.addEventListener('click', () => {
    if (!world) return;
    const m = world.toggleCameraMode();
    syncCameraModeLabel();
    hud.toast(m === 'third' ? '已切换第三人称（弹簧臂防白墙遮挡）' : '已切换第一人称视角', 1600);
  });
  document.addEventListener('keydown', (e) => {
    if (e.code !== 'KeyV' || e.repeat || e.altKey || e.ctrlKey || e.metaKey || !started || chatOpen || payTarget || slLogin?.isOpen() || appDock?.isDrawerOpen() || extensions.isOpen) return;
    const typingV = e.target instanceof HTMLElement && ((e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') || e.target.tagName === 'TEXTAREA');
    if (typingV) return;
    e.preventDefault();
    const m = world.toggleCameraMode();
    syncCameraModeLabel();
    hud.toast(m === 'third' ? '第三人称视角（弹簧臂防白墙）' : '第一人称视角', 1500);
  });
  canvas.addEventListener('wheel', (e) => {
    if (!started || uiBusy() || pocketMode || !canControl()) return;
    e.preventDefault();
    const step = Math.sign(e.deltaY) * 0.45;
    world.adjustCameraDistance(step);
    syncCameraModeLabel();
  }, { passive: false });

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
    if (payTarget?.isRealSl && slPayArmed) disarmRealSlPay();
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
    slLogin?.setPocketMode?.(true);
    const slOn = !!slLogin?.isRegionConnected?.();
    hud.setPocketInfo(slOn
      ? 'SL 挂机保活 · 3D 轮询已暂停（8s 聊天/私聊保活）· 点一下恢复'
      : (net && net.handshaken
        ? '连接保持 · 聊天与地块音频继续 · 点一下恢复 3D 画面'
        : '正在重连 Host · 点一下恢复 3D 画面'));
  }

  function exitPocket() {
    if (!pocketMode) return;
    pocketMode = false;
    pocketAuto = false;
    world.resetClock();
    hud.setPocket(false);
    slLogin?.setPocketMode?.(false);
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
    if (slLogin?.isLiveSyncActive() && slWorldOverlay && world?.camera) {
      const slHit = slWorldOverlay.pickCenter(world.camera);
      if (slHit) {
        slLogin.touchSlObject(slHit.localId, slHit.name);
        return;
      }
    }
    if (!net.handshaken || !lastState) return;
    const picked = world.pickCenter();
    if (picked && touchableById.has(picked)) net.send({ type: 'touch', entity: picked });
    else net.send({ type: 'touch' });
  }

  function doSitToggle() {
    if (slLogin?.isLiveSyncActive() && slWorldOverlay && world?.camera) {
      const slHit = slWorldOverlay.pickCenter(world.camera);
      if (slHit && slHit.fullId) {
        slLogin.sitOrStandSlObject(slHit.fullId, slHit.name);
        return;
      }
      if (lastState?.seated) {
        slLogin.sitOrStandSlObject('');
      }
    }
    if (!net.handshaken || !lastState) return;
    if (lastState.sitting) {
      net.send({ type: 'stand' });
      return;
    }
    const seat = nearestSeat();
    net.send(seat ? { type: 'sit', seat: seat.seatId } : { type: 'sit' });
  }

  function doPay() {
    if (slLogin?.isLiveSyncActive() && slWorldOverlay && world?.camera) {
      const slHit = slWorldOverlay.pickCenter(world.camera);
      if (slHit && slHit.fullId) {
        const slTarget = {
          isRealSl: true,
          destId: slHit.fullId,
          isObject: !slHit.isAvatar,
          label: slHit.name || (slHit.isAvatar ? `化身 ${slHit.fullId.slice(0, 8)}` : `物体 #${slHit.localId}`),
          presets: [1, 5, 10, 20],
          maxAmount: 10000,
          allowCustom: true,
        };
        openPayModal(slTarget);
        if (slTarget.isObject) {
          slLogin.getPayPrice(slHit.fullId).then((info) => {
            if (!info || !payTarget || !payTarget.isRealSl || payTarget.destId !== slHit.fullId) return;
            if (Array.isArray(info.presets) && info.presets.length > 0) {
              renderPayPresets(info.presets, 'L$');
            }
            if (info.allowCustom === false) {
              payTarget.allowCustom = false;
              payAmount.disabled = true;
            }
          });
        }
        return;
      }
    }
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

  payConfirm.addEventListener('click', async () => {
    if (!payTarget || slPayBusy) return;
    const amount = Number(payAmount.value);
    if (!Number.isInteger(amount) || amount < 1) {
      payError.textContent = '请输入正整数金额';
      payError.classList.remove('hidden');
      return;
    }
    payError.classList.add('hidden');
    if (!payTarget.isRealSl) {
      net.send({ type: 'pay', entity: payTarget.entity, amount });
      return;
    }
    // Real SL two-step confirmation gate
    if (!slPayArmed || slPayArmed.destId !== payTarget.destId || slPayArmed.amount !== amount) {
      slPayBusy = true;
      payConfirm.disabled = true;
      payConfirm.textContent = '校验中…';
      const prep = await slLogin.preparePay(payTarget.destId, amount, {
        isObject: payTarget.isObject,
        description: payTarget.label || '',
      });
      slPayBusy = false;
      payConfirm.disabled = false;
      if (!payTarget || !payTarget.isRealSl) return;
      if (!prep || !prep.ok) {
        payError.textContent = slLogin._errorFor(prep);
        payError.classList.remove('hidden');
        disarmRealSlPay();
        return;
      }
      slPayArmed = {
        confirmToken: prep.confirmToken,
        destId: payTarget.destId,
        amount,
        isObject: payTarget.isObject,
      };
      payConfirm.classList.add('pay-armed');
      payConfirm.textContent = `再次点击确认支付 L$${amount}`;
      return;
    }
    slPayBusy = true;
    payConfirm.disabled = true;
    payConfirm.textContent = '正在转账…';
    const res = await slLogin.confirmPay(slPayArmed.confirmToken, slPayArmed.destId, slPayArmed.amount, {
      isObject: slPayArmed.isObject,
      description: payTarget.label || '',
    });
    slPayBusy = false;
    payConfirm.disabled = false;
    if (!res || !res.ok) {
      payError.textContent = slLogin._errorFor(res);
      payError.classList.remove('hidden');
      disarmRealSlPay();
      return;
    }
    const label = payTarget?.label || '';
    closePayModal();
    hud.toast(`已向 SL「${label}」支付 L$${amount}`, 2800);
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
    immersiveFp: () => world?.immersiveFp || null,
  };
  // Wire Immersive First-Person anti-motion-sickness controls
  {
    const fpEnable = document.getElementById('fpEnable');
    const fpIntensity = document.getElementById('fpIntensity');
    const fpOffset = document.getElementById('fpOffset');
    const fpIntensityVal = document.getElementById('fpIntensityVal');
    const fpOffsetVal = document.getElementById('fpOffsetVal');
    const applyFp = () => {
      if (!world?.immersiveFp) return;
      const enabled = !!fpEnable?.checked;
      const intensity = Number(fpIntensity?.value ?? 50) / 100;
      const forwardOffsetM = Number(fpOffset?.value ?? 5) / 100;
      if (fpIntensityVal) fpIntensityVal.textContent = `${Math.round(intensity * 100)}%`;
      if (fpOffsetVal) fpOffsetVal.textContent = `${Math.round(forwardOffsetM * 100)} cm`;
      world.immersiveFp.configure({ enabled, intensity, forwardOffsetM });
      try { localStorage.setItem('wv_immersive_fp_v1', JSON.stringify({ enabled, intensity, forwardOffsetM })); } catch (_) {}
    };
    try {
      const saved = JSON.parse(localStorage.getItem('wv_immersive_fp_v1') || 'null');
      if (saved && typeof saved === 'object') {
        if (fpEnable) fpEnable.checked = !!saved.enabled;
        if (fpIntensity && Number.isFinite(saved.intensity)) fpIntensity.value = String(Math.round(saved.intensity * 100));
        if (fpOffset && Number.isFinite(saved.forwardOffsetM)) fpOffset.value = String(Math.round(saved.forwardOffsetM * 100));
      }
    } catch (_) {}
    fpEnable?.addEventListener('change', applyFp);
    fpIntensity?.addEventListener('input', applyFp);
    fpOffset?.addEventListener('input', applyFp);
    applyFp();
  }
  startRenderLoop();

  // ---- Authoritative input loop ----
  // Movement is sampled on a timer independent of the render frame rate so the
  // host keeps receiving intents even when rendering is slow (software GL).
  setInterval(() => {
    if (pocketMode || !started || !net.handshaken || !ready) return;
    if (!uiBusy() && canControl()) {
      const intent = input.sample(!!lastState?.flying);
      net.send({ type: 'input', ...intent });
      if (slLogin?.isLiveSyncActive()) {
        let flags = 0;
        if (intent.forward > 0.2) flags |= 0x01;       // AGENT_CONTROL_AT_POS
        else if (intent.forward < -0.2) flags |= 0x02; // AGENT_CONTROL_AT_NEG
        if (intent.strafe < -0.2) flags |= 0x04;       // AGENT_CONTROL_LEFT_POS
        else if (intent.strafe > 0.2) flags |= 0x08;   // AGENT_CONTROL_LEFT_NEG
        if (intent.jump || intent.vertical > 0.2) flags |= 0x10; // AGENT_CONTROL_UP_POS
        else if (intent.vertical < -0.2) flags |= 0x20;          // AGENT_CONTROL_UP_NEG
        if (intent.run && flags) flags |= 0x400;       // AGENT_CONTROL_FAST_AT
        slLogin.sendControl(flags, intent.yaw, intent.pitch);
      }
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