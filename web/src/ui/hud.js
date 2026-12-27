// DOM overlay controller for the webviewer Player HUD:
// status + wallet, local chat log, action hint bar, toasts.

const MAX_CHAT_LINES = 80;

export class Hud {
  constructor() {
    this.$ = (id) => document.getElementById(id);
    this.hud = this.$('hud');
    this.badgeNet = this.$('badgeNet');
    this.badgeHost = this.$('badgeHost');
    this.sceneTitle = this.$('sceneTitle');
    this.sceneSub = this.$('sceneSub');
    this.player = this.$('hudPlayer');
    this.wallet = this.$('hudWallet');
    this.pos = this.$('hudPos');
    this.state = this.$('hudState');
    this.fps = this.$('hudFps');
    this.prompt = this.$('prompt');
    this.touchUi = this.$('touchUi');
    this.crosshair = this.$('crosshair');
    this.hint = this.$('hint');
    this.chatPanel = this.$('chatPanel');
    this.chatLog = this.$('chatLog');
    this.reconnect = this.$('reconnect');
    this.toastEl = this.$('toast');
    this.loading = this.$('loading');
    this.loadingText = this.$('loadingText');
    this.fatalEl = this.$('fatal');
    this.fatalText = this.$('fatalText');
    this.extCount = this.$('extCount');
    this.btnPocket = this.$('btnPocket');
    this.pocketLabel = this.$('pocketLabel');
    this.pocketState = this.$('pocketState');
    this.pocketOverlay = this.$('pocketOverlay');
    this.pocketInfo = this.$('pocketInfo');
    this.pocketResume = this.$('pocketResume');
    this.badgeSession = this.$('badgeSession');
    this.sessionBanner = this.$('sessionBanner');
    this.sessionBannerText = this.$('sessionBannerText');
    this.btnTakeover = this.$('btnTakeover');
    this._toastTimer = null;
    this._lastToast = '';
    this._hint = '';
  }

  setLoadingText(text) {
    this.loadingText.textContent = text;
  }

  hideLoading() {
    this.loading.classList.add('hidden');
  }

  showHud(show) {
    this.hud.classList.toggle('hidden', !show);
  }

  fatal(text) {
    this.loading.classList.add('hidden');
    this.fatalText.textContent = text;
    this.fatalEl.classList.remove('hidden');
  }

  setSession(session, sceneDesc) {
    this.sceneTitle.textContent = sceneDesc.scene.title || session.scene.id;
    const ver = sceneDesc.scene.formatVersion;
    const terrain = sceneDesc.world.hasTerrain ? `${sceneDesc.world.terrain.grid[0]}×${sceneDesc.world.terrain.grid[1]} 高度场` : '无地形';
    const water = sceneDesc.world.hasWater ? '水面' : '无水面';
    const models = (sceneDesc.models || []).length;
    this.sceneSub.textContent = `${sceneDesc.scene.id} · pack v${ver} · ${terrain} · ${water} · ${models} 个模型`;
  }

  setPlayer(name) {
    this.player.textContent = name || '—';
  }

  setWallet(wallet) {
    if (!wallet) return;
    this.wallet.textContent = `${wallet.balance} ${wallet.currency || 'L$'}`;
  }

  // kind: 'host' (C++ authoritative host) or 'local' (in-browser standalone)
  setHostKind(kind) {
    if (!this.badgeHost) return;
    if (kind === 'local-wasm') {
      this.badgeHost.textContent = '本地 Web · WASM 核心';
      this.badgeHost.classList.add('local');
    } else if (kind === 'local') {
      this.badgeHost.textContent = '本地 Web · JS 回退';
      this.badgeHost.classList.add('local');
    } else {
      this.badgeHost.textContent = 'C++ Host';
      this.badgeHost.classList.remove('local');
    }
  }

  // Extension badge: "running/total" from GET /api/extensions; null in standalone mode.
  // Updates both the bottom-dock shortcut badge and the drawer app-card badge.
  setExtCount(data) {
    const els = document.querySelectorAll('#extCount, .js-ext-count');
    if (!els.length) return;
    let text = '—';
    if (data && Array.isArray(data.extensions)) {
      const total = data.extensions.length;
      const running = data.extensions.filter((e) => e.state === 'running' || e.state === 'starting').length;
      text = `${running}/${total}`;
    }
    for (const el of els) el.textContent = text;
  }

  setNet(kind) {
    this.badgeNet.classList.remove('ok', 'bad');
    if (kind === 'ok') {
      this.badgeNet.textContent = '已连接';
      this.badgeNet.classList.add('ok');
    } else if (kind === 'reconnecting') {
      this.badgeNet.textContent = '重连中…';
      this.badgeNet.classList.add('bad');
    } else {
      this.badgeNet.textContent = '连接中…';
    }
  }

  setReconnect(show) {
    this.reconnect.classList.toggle('hidden', !show);
  }

  // Multi-client session role ('controller' | 'standby' | 'spectate').
  // spectator = read-only share link; standby = another device took over and
  // this one is read-only until the user clicks 接管控制权.
  setSessionRole(role) {
    const r = role === 'spectate' || role === 'standby' ? role : 'controller';
    document.body.dataset.role = r;
    if (this.badgeSession) {
      this.badgeSession.classList.toggle('hidden', r === 'controller');
      this.badgeSession.classList.toggle('spectate', r === 'spectate');
      this.badgeSession.textContent = r === 'spectate' ? '只读观战' : '待接管 · 只读';
    }
    if (this.sessionBanner) {
      this.sessionBanner.classList.toggle('hidden', r === 'controller');
      this.sessionBanner.classList.toggle('spectate', r === 'spectate');
      if (this.sessionBannerText) {
        this.sessionBannerText.textContent = r === 'spectate'
          ? '只读观战模式 · 仅接收画面与聊天，不能移动 / 触碰 / 付款'
          : '已在另一台设备接管控制权 · 本端只读';
      }
      if (this.btnTakeover) this.btnTakeover.classList.toggle('hidden', r !== 'standby');
    }
    if (r !== 'controller') {
      this.setPromptVisible(false);
      this.setTouchVisible(false);
      this.setCrosshairVisible(false);
    }
  }

  setPromptVisible(show) {
    this.prompt.classList.toggle('hidden', !show);
  }

  setTouchVisible(show) {
    this.touchUi.classList.toggle('hidden', !show);
  }

  setCrosshairVisible(show) {
    this.crosshair.classList.toggle('hidden', !show);
  }

  setChatVisible(show) {
    this.chatPanel.classList.toggle('hidden', !show);
  }

  setHint(text) {
    if (text === this._hint) return;
    this._hint = text || '';
    if (!text) {
      this.hint.classList.add('hidden');
      return;
    }
    this.hint.textContent = text;
    this.hint.classList.remove('hidden');
  }

  setFps(fps) {
    this.fps.textContent = `${fps} fps`;
  }

  setPocket(active, auto = false) {
    document.body.classList.toggle('pocket-mode', !!active);
    this.pocketOverlay?.classList.toggle('hidden', !active);
    // Dock shortcuts are rebuilt when the user reorders/pins modules, so look
    // up the current shortcut nodes instead of caching them at construction.
    const btn = this.$('btnPocket');
    const state = this.$('pocketState');
    const label = this.$('pocketLabel');
    btn?.classList.toggle('active', !!active);
    if (state) state.textContent = active ? (auto ? '自动' : '省电中') : 'GPU 0';
    if (label) label.textContent = active ? '恢复画面' : '挂机模式';
  }

  setPocketInfo(text) {
    if (this.pocketInfo) this.pocketInfo.textContent = text || '—';
  }

  setState(state) {
    const [x, y, z] = state.pos;
    this.pos.textContent = `x ${x.toFixed(1)}  y ${y.toFixed(1)}  z ${z.toFixed(1)}`;
    if (state.sitting) {
      this.state.textContent = `坐下 · 座位 ${state.seatId || ''}`;
    } else if (state.flying) {
      this.state.textContent = `飞行中 · 地表 z ${state.groundZ.toFixed(1)}`;
    } else if (state.onGround) {
      this.state.textContent = `地面行走 · 地表 z ${state.groundZ.toFixed(1)}`;
    } else {
      this.state.textContent = `空中 · 地表 z ${state.groundZ.toFixed(1)}`;
    }
  }

  appendChatLine(msg) {
    const line = document.createElement('div');
    line.className = 'chat-line';
    const name = document.createElement('span');
    name.className = `chat-name ${msg.from === 'object' ? 'object' : 'player'}`;
    name.textContent = `${msg.name || '?'}：`;
    const text = document.createElement('span');
    text.className = 'chat-text';
    text.textContent = msg.text || '';
    line.append(name, text);
    this.chatLog.appendChild(line);
    while (this.chatLog.childElementCount > MAX_CHAT_LINES) {
      this.chatLog.removeChild(this.chatLog.firstElementChild);
    }
    this.chatLog.scrollTop = this.chatLog.scrollHeight;
  }

  clearChat() {
    this.chatLog.textContent = '';
  }

  toast(message, ms = 4200) {
    if (!message) return;
    if (message === this._lastToast && !this.toastEl.classList.contains('hidden')) return;
    this._lastToast = message;
    this.toastEl.textContent = message;
    this.toastEl.classList.remove('hidden');
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this.toastEl.classList.add('hidden');
      this._lastToast = '';
    }, ms);
  }
}