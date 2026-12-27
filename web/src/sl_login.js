import { SlReconnectBackoff } from './world/sl_backoff.js';
// Second Life login panel (real SL login via the local Python gateway).
//
// Browser -> C++ Host (/sl-api/*, token-guarded reverse proxy) -> loopback
// gateway (gateway/sl_login_gateway.py) -> SL login.cgi + Region UDP/CAPS.
//
// Security notes:
//   * the password is only sent in the POST body to /sl-api/sl/login and is
//     cleared from the input after a successful login; it is never stored;
//   * the gateway's `webSession` bearer token lives only in this object's
//     memory (never localStorage/sessionStorage/DOM/log);
//   * session ids / CAPS URLs are never requested into the UI, only region
//     names, position, circuit booleans and packet counters.

const $ = (id) => document.getElementById(id);

function fmtNum(v, digits = 2) {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : '—';
}

function fmtPos(pos) {
  if (!Array.isArray(pos) || pos.length < 3) return '—';
  return `(${fmtNum(pos[0])}, ${fmtNum(pos[1])}, ${fmtNum(pos[2])})`;
}

const ERROR_TEXT = {
  username_required: '请输入 SL 用户名',
  password_required: '请输入 SL 密码',
  invalid_credentials: '用户名或密码错误',
  unknown_session: '会话已失效，请重新登录',
  region_connect_timeout: '区域连接超时（UDP 握手 / CAPS 未完成），可重试',
  sl_gateway_unreachable: '本地 SL 登录网关未启动（先在电脑运行 python3 gateway/sl_login_gateway.py）',
  sl_gateway_disabled: 'Host 已禁用 SL 登录网关代理（--sl-gateway-port 0）',
  network_error: '无法连接 C++ Host',
  invalid_amount: '请输入有效的正整数 L$ 金额',
  amount_exceeds_limit: '超过单笔安全付款上限',
  insufficient_balance: 'SL 账户 L$ 余额不足',
  confirm_token_required: '请先完成二次确认',
  invalid_or_expired_confirm_token: '付款确认已过期，请重新确认',
  pay_intent_mismatch: '付款目标或金额已变更，请重新确认',
};

export class SlLoginPanel {
  constructor({
    apiFetch,
    onOpenChange = () => {},
    onToast = () => {},
    onStateChange = () => {},
    onWorldSnapshot = () => {},
    onTerrainSnapshot = () => {},
    onSyncChange = () => {},
    onBalanceChange = () => {}, onPocketInfo = () => {},
  } = {}) {
    this.apiFetch = apiFetch || ((path, opts) => fetch(path, opts));
    this.onOpenChange = onOpenChange;
    this.onToast = onToast;
    this.onStateChange = onStateChange;
    this.onWorldSnapshot = onWorldSnapshot;
    this.onTerrainSnapshot = onTerrainSnapshot;
    this.onSyncChange = onSyncChange;
    this.onBalanceChange = onBalanceChange;
    this.onPocketInfo = onPocketInfo;
    this.pocketMode = false;
    this._backoff = new SlReconnectBackoff({ baseMs: 1000, maxMs: 15000 });
    this._lastPocketChatCount = 0;
    this._lastPocketImCount = 0;
    this.moneyBalance = null;
    this._lastCtrlFlags = 0;
    this._lastCtrlSentAt = 0;
    this._lastTerrainPatches = -1;

    this.root = $('slLoginPanel');
    this.openState = false;
    this.available = true;
    this.busy = false;
    this.webSession = null; // memory only — never persisted or rendered
    this.mfaHash = '';
    this.lastLogin = null;
    this.lastRegion = null;
    this.lastWorldSnapshot = null;
    this.regionPoll = null;
    this.gatewayOk = null;
    this.accountLabel = '';

    this.form = $('slLoginForm');
    this.user = $('slUser');
    this.pass = $('slPass');
    this.mfaRow = $('slMfaRow');
    this.mfa = $('slMfa');
    this.acceptTos = $('slAcceptTos');
    this.loginBtn = $('slLoginBtn');
    this.enterBtn = $('slEnterBtn');
    this.logoutBtn = $('slLogoutBtn');
    this.errorEl = $('slError');
    this.gatewayEl = $('slGateway');
    this.badge = $('slBadge');
    this.liveControls = $('slLiveControls');
    this.syncWorldChk = $('slSyncWorld');
    this.adblockChk = $('slAdblock');
    this.chatForm = $('slChatForm');
    this.chatInput = $('slChatInput');
    this.chatSendBtn = $('slChatSend');
    this.tpForm = $('slTpForm');
    this.slurlForm = $('slSlurlForm');
    this.slurlInput = $('slSlurlInput');
    this.homeBtn = $('slHomeBtn');
    this._lastSeenAlertId = 0;
    this.tpX = $('slTpX');
    this.tpY = $('slTpY');
    this.tpZ = $('slTpZ');
    this.nearbyEl = $('slNearbyAvatars');
    this.imListEl = $('slImList');
    this.imForm = $('slImForm');
    this.imTarget = $('slImTarget');
    this.imSession = $('slImSession');
    this.imInput = $('slImInput');
    this.dialogModal = $('slDialogModal');
    this.dialogTitle = $('slDialogTitle');
    this.dialogMsg = $('slDialogMsg');
    this.dialogButtons = $('slDialogButtons');
    this.dialogIgnore = $('slDialogIgnore');
    this._lastSeenDialogId = 0;
    this._activeDialog = null;
    this.worldSyncEnabled = false;
    this.adblockEnabled = true;

    $('slClose')?.addEventListener('click', () => this.close());
    this.form?.addEventListener('submit', (ev) => { ev.preventDefault(); this.submitLogin(); });
    this.enterBtn?.addEventListener('click', () => this.enterRegion());
    this.logoutBtn?.addEventListener('click', () => this.logout());
    this.syncWorldChk?.addEventListener('change', () => {
      this.worldSyncEnabled = !!this.syncWorldChk.checked;
      this.onSyncChange(this.worldSyncEnabled);
      this._syncRegionPoll();
      if (this.worldSyncEnabled && this.webSession && this.lastRegion?.connected) {
        this.refreshWorldSnapshot();
        this.refreshTerrainSnapshot();
      }
    });
    this.adblockChk?.addEventListener('change', () => {
      this.adblockEnabled = !!this.adblockChk.checked;
      if (this.worldSyncEnabled && this.webSession && this.lastRegion?.connected) {
        this.refreshWorldSnapshot();
      }
    });
    this.chatForm?.addEventListener('submit', (ev) => { ev.preventDefault(); this.sendSlChat(); });
    this.tpForm?.addEventListener('submit', (ev) => { ev.preventDefault(); this.sendTeleport(); });
    this.slurlForm?.addEventListener('submit', (ev) => { ev.preventDefault(); this.sendSlurlTeleport(); });
    this.homeBtn?.addEventListener('click', () => this.sendTeleportHome());
    this.imForm?.addEventListener('submit', (ev) => { ev.preventDefault(); this.sendIm(); });
    this.dialogIgnore?.addEventListener('click', () => this.closeScriptDialog());
    this._renderIdle();
  }

  isOpen() { return this.openState; }

  setAvailable(ok) {
    this.available = !!ok;
    this._renderControls();
  }

  open() {
    if (!this.root) return;
    if (!this.available) {
      this.onToast('Second Life 登录需要 C++ Host 模式；当前为 standalone 页面');
      return;
    }
    this.openState = true;
    this.root.classList.remove('hidden');
    this.onOpenChange(true);
    this._renderControls();
    this._refreshHealth();
    if (this.webSession) this.refreshRegion();
    this._syncRegionPoll();
    setTimeout(() => { if (!this.webSession) this.user?.focus(); }, 0);
  }

  close() {
    if (!this.openState) return;
    this.openState = false;
    this.root?.classList.add('hidden');
    this._syncRegionPoll();
    this.onOpenChange(false);
  }

  toggle() {
    if (this.openState) this.close(); else this.open();
  }

  _setError(text) {
    if (!this.errorEl) return;
    if (!text) {
      this.errorEl.classList.add('hidden');
      this.errorEl.textContent = '';
      return;
    }
    this.errorEl.textContent = text;
    this.errorEl.classList.remove('hidden');
  }

  _errorFor(res) {
    const code = res?.error || '';
    if (code && ERROR_TEXT[code]) return ERROR_TEXT[code];
    if (res?.status === 'mfa_challenge') return '需要两步验证：请输入 6 位验证码后重新登录';
    if (res?.message) return String(res.message);
    if (res?.message_id) return `SL 返回：${res.message_id}`;
    if (code) return String(code);
    if (res?.httpStatus) return `请求失败（HTTP ${res.httpStatus}）`;
    return '登录失败';
  }

  async _request(path, opts = {}) {
    let resp;
    try {
      resp = await this.apiFetch(path, opts);
    } catch (err) {
      return { ok: false, error: 'network_error', message: err?.message || String(err), httpStatus: 0 };
    }
    let data = null;
    try { data = await resp.json(); } catch (_) { data = null; }
    if (!data || typeof data !== 'object') {
      return { ok: false, error: 'bad_response', httpStatus: resp.status };
    }
    return { ...data, httpStatus: resp.status };
  }

  async _refreshHealth() {
    if (!this.gatewayEl) return;
    this.gatewayEl.textContent = '网关检测中…';
    this.gatewayEl.classList.remove('ok', 'bad');
    const res = await this._request('/health');
    if (res.ok) {
      this.gatewayOk = true;
      const grids = Array.isArray(res.grids) ? res.grids.join('/') : 'agni';
      this.gatewayEl.textContent = `网关在线 · ${res.service || 'sl-gateway'} · ${grids}`;
      this.gatewayEl.classList.add('ok');
    } else {
      this.gatewayOk = false;
      this.gatewayEl.textContent = this._errorFor(res.httpStatus === 503 ? res : { error: 'sl_gateway_unreachable' });
      this.gatewayEl.classList.add('bad');
    }
    this._renderControls();
  }

  _setLoggedOutView() {
    this.accountLabel = '';
    this._setError('');
    this._text('slState', '未登录', 'state');
    this._text('slAccount', '—', 'account');
    this._text('slRegion', '—', 'region');
    this._text('slPos', '—', 'position');
    this._text('slCircuit', '—', 'circuit');
    this._text('slCaps', '—', 'caps');
    this._text('slPackets', '—', 'packets');
    this._text('slWorldStats', '—', 'world');
    this._renderIms([]);
    this.closeScriptDialog();
    this._text('slBalance', '—', 'balance');
    this.moneyBalance = null;
    this.onBalanceChange(null);
    this.liveControls?.classList.add('hidden');
    if (this.syncWorldChk) this.syncWorldChk.checked = false;
    if (this.worldSyncEnabled) {
      this.worldSyncEnabled = false;
      this.onSyncChange(false);
    }
  }

  _renderIdle() {
    this._setLoggedOutView();
    this._renderControls();
    this._emitState();
  }

  _text(id, text, field) {
    const el = $(id);
    if (el) el.textContent = text;
    if (field) document.body.dataset[`sl${field[0].toUpperCase()}${field.slice(1)}`] = text;
  }

  _renderControls() {
    if (!this.loginBtn) return;
    const loggedIn = !!this.webSession;
    const regionConnected = !!this.lastRegion?.connected;
    const busy = this.busy;
    this.loginBtn.disabled = busy || !this.available;
    this.enterBtn.disabled = busy || !loggedIn || regionConnected;
    this.logoutBtn.disabled = busy || !loggedIn;
    this.liveControls?.classList.toggle('hidden', !regionConnected);
    if (this.chatSendBtn) this.chatSendBtn.disabled = busy || !regionConnected;
    this.user && (this.user.disabled = busy || loggedIn);
    this.pass && (this.pass.disabled = busy || loggedIn);
    this.mfa && (this.mfa.disabled = busy || loggedIn);
    this.acceptTos && (this.acceptTos.disabled = busy || loggedIn);
    this.root?.classList.toggle('sl-busy', busy);
    const state = busy ? (this._busyLabel || '处理中…')
      : !loggedIn ? '未登录'
      : regionConnected ? '已入区' : '已登录 · 未入区';
    this._text('slState', state, 'state');
    this._emitState();
  }

  _emitState() {
    const state = !this.webSession ? 'logged_out' : (this.lastRegion?.connected ? 'in_region' : 'online');
    document.body.dataset.slState = state;
    // Badge may live in the bottom dock shortcut and/or the side drawer app
    // card; both are rebuilt by AppDock when shortcuts change, so query live.
    const badgeText = !this.webSession ? '未登录' : (this.lastRegion?.connected ? '已入区' : '已登录');
    for (const badge of document.querySelectorAll('#slBadge, .js-sl-badge')) {
      badge.textContent = badgeText;
      badge.classList.toggle('sl-on', !!this.webSession);
      badge.classList.toggle('sl-in', !!this.lastRegion?.connected);
    }
    this.onStateChange(state, {
      loggedIn: !!this.webSession,
      entered: !!this.lastRegion?.connected,
      regionName: this.lastRegion?.region?.name || '',
    });
  }

  _setBusy(busy, label = '') {
    this.busy = !!busy;
    this._busyLabel = label;
    this._renderControls();
  }

  async submitLogin() {
    if (this.busy) return;
    const username = (this.user?.value || '').trim();
    const password = this.pass?.value || '';
    if (!username) { this._setError(ERROR_TEXT.username_required); this.user?.focus(); return; }
    if (!password) { this._setError(ERROR_TEXT.password_required); this.pass?.focus(); return; }
    this._setError('');
    this._setBusy(true, this.mfaHash ? '正在验证两步验证码…' : '正在登录 SL…');
    const payload = {
      username,
      password,
      grid: 'agni',
      start: 'last',
      accept_tos: !!this.acceptTos?.checked,
      read_critical: !!this.acceptTos?.checked,
    };
    if (this.mfaHash) {
      payload.mfa_hash = this.mfaHash;
      payload.token = (this.mfa?.value || '').trim();
    }
    const res = await this._request('/sl/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    this._setBusy(false);
    if (res.status === 'mfa_challenge') {
      this.mfaHash = res.mfa_hash || '';
      this.mfaRow?.classList.remove('hidden');
      this._setError(this._errorFor(res));
      this.mfa?.focus();
      return;
    }
    if (!res.ok || res.status !== 'online' || !res.webSession) {
      this._setError(this._errorFor(res));
      return;
    }
    this.mfaHash = '';
    this.mfaRow?.classList.add('hidden');
    if (this.mfa) this.mfa.value = '';
    if (this.pass) this.pass.value = ''; // do not keep the password in the DOM
    this.webSession = res.webSession; // memory only
    this.lastLogin = res;
    this.lastRegion = null;
    this.accountLabel = res.displayName || username;
    this._text('slAccount', this.accountLabel, 'account');
    const rx = res.region?.x ?? '—';
    const ry = res.region?.y ?? '—';
    this._text('slRegion', `未入区（网格 ${rx}, ${ry}）`, 'region');
    this._text('slPos', '—', 'position');
    this._text('slCircuit', '—', 'circuit');
    this._text('slCaps', '—', 'caps');
    this._text('slPackets', '—', 'packets');
    this._renderControls();
    this.onToast(`Second Life 已登录：${this.accountLabel}（尚未进入区域）`, 2600);
    this._syncRegionPoll();
    // Fetch public session status (region grid coords only; never secrets).
    const st = await this._request(`/sl/session/status?webSession=${encodeURIComponent(this.webSession)}`);
    if (st.ok) {
      this._text('slAccount', `${st.displayName || this.accountLabel}`, 'account');
      const r = st.region || {};
      if (!st.entered) {
        this._text('slRegion', `未入区（网格 ${r.x ?? '—'}, ${r.y ?? '—'}${r.access ? ` · 评级 ${r.access}` : ''}）`, 'region');
      }
    }
  }

  async enterRegion() {
    if (this.busy || !this.webSession) return;
    this._setError('');
    this._setBusy(true, '正在进入 SL 区域…（UDP 握手 + CAPS）');
    this._text('slState', '正在进入区域…', 'state');
    const res = await this._request('/sl/enter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession }),
    });
    this._setBusy(false);
    if (res.entered && res.connected) {
      this._renderRegion(res);
      this.onToast(`已进入 Second Life 区域「${res.region?.name || '?'}」`, 3000);
    } else {
      if (res.status || res.region || res.circuit) this._renderRegion(res);
      this._setError(this._errorFor(res));
    }
    this._renderControls();
    this._syncRegionPoll();
  }

  _renderRegion(st) {
    this.lastRegion = st;
    const region = st.region || {};
    const pos = fmtPos(st.position);
    const circuit = st.circuit || {};
    const cap = st.capabilities || {};
    if (region.name) {
      this._text('slRegion', `${region.name}${region.handle ? ` · handle ${region.handle}` : ''}`, 'region');
    } else if (!this.webSession) {
      this._text('slRegion', '—', 'region');
    }
    this._text('slPos', pos, 'position');
    const circuitBits = [];
    if (circuit.acked) circuitBits.push('ACK');
    if (circuit.handshakeReceived) circuitBits.push('Handshake');
    if (circuit.handshakeReplied) circuitBits.push('Replied');
    if (circuit.movementComplete) circuitBits.push('Movement');
    this._text('slCircuit', circuitBits.length ? circuitBits.join(' · ') : '—', 'circuit');
    if (cap.count || (cap.names && cap.names.length)) {
      const names = (cap.names || []).slice(0, 4).join(', ');
      this._text('slCaps', `${cap.count || cap.names.length} 项${names ? `（${names}${(cap.names || []).length > 4 ? '…' : ''}）` : ''}`, 'caps');
    } else if (cap.error) {
      this._text('slCaps', `错误：${cap.error}`, 'caps');
    } else {
      this._text('slCaps', '—', 'caps');
    }
    if (typeof st.packetsIn === 'number' || typeof st.packetsOut === 'number') {
      this._text('slPackets', `↓ ${st.packetsIn ?? 0} / ↑ ${st.packetsOut ?? 0}${st.lastPing != null ? ` · ping ${st.lastPing}` : ''}`, 'packets');
    }
    if (st.world && typeof st.world === 'object') {
      const w = st.world;
      this._text('slWorldStats', `${w.objectCount ?? 0} 对象 · ${w.avatarCount ?? 0} 头像 · 水面 ${fmtNum(w.waterHeight, 1)}m`, 'world');
    }
    const state = st.connected ? '已入区 · 真实 SL 区域' : (this.webSession ? '已登录 · 未入区' : '未登录');
    this._text('slState', state, 'state');
    this._emitState();
  }

  async refreshRegion() {
    if (!this.webSession || this.busy) return;
    if (!this._backoff.shouldPollNow()) return;
    const tokenAtStart = this.webSession;
    const res = await this._request(`/sl/region/status?webSession=${encodeURIComponent(tokenAtStart)}`);
    if (this.webSession !== tokenAtStart) return; // logged out while request in flight
    if (res.ok) {
      const recovered = this._backoff.recordSuccess();
      if (recovered) {
        this._setError('');
        this.onToast('SL 网关连接已恢复', 2200);
      }
      if (res.region || res.circuit || res.connected) this._renderRegion(res);
      if (res.lastError) this._setError(String(res.lastError));
      if (this.pocketMode) {
        const ims = Array.isArray(res.ims) ? res.ims : [];
        const chats = Array.isArray(res.chats) ? res.chats : [];
        if (ims.length > this._lastPocketImCount) {
          this._lastPocketImCount = ims.length;
          const lastIm = ims[ims.length - 1];
          this.onPocketInfo(`[SL 私聊] ${lastIm.fromName || '居民'}：${lastIm.message || ''}`);
        } else if (chats.length > this._lastPocketChatCount) {
          this._lastPocketChatCount = chats.length;
          const lastC = chats[chats.length - 1];
          this.onPocketInfo(`[SL 聊天] ${lastC.fromName || '居民'}：${lastC.message || ''}`);
        }
      }
    } else if (SlReconnectBackoff.isPermanentError(res.error)) {
      this._backoff.recordSuccess();
      this.webSession = null;
      this.lastRegion = null;
      this._renderIdle();
      this._setError(ERROR_TEXT.unknown_session);
      this._syncRegionPoll();
    } else {
      this._backoff.recordFailure(res.error || 'network_error');
      const status = this._backoff.statusSummary();
      if (status) {
        this._setError(status);
        if (this.pocketMode) this.onPocketInfo(status);
      }
    }
  }

  async refreshWorldSnapshot() {
    if (this.pocketMode || !this.webSession || !this.lastRegion?.connected) return;
    if (!this._backoff.shouldPollNow()) return;
    const tokenAtStart = this.webSession;
    const adblock = this.adblockEnabled ? '1' : '0';
    const res = await this._request(
      `/sl/world/snapshot?webSession=${encodeURIComponent(tokenAtStart)}&maxObjects=200&maxDistance=96&adblock=${adblock}`,
    );
    if (this.webSession !== tokenAtStart) return;
    if (res.ok) {
      const filt = res.filteredOut ? ` · 降噪 ${res.filteredOut}` : '';
      this._text('slWorldStats', `${res.objects?.length ?? 0}/${res.totalObjects ?? 0} 对象 · ${res.avatars?.length ?? 0} 头像${filt}`, 'world');
      this._renderNearbyAvatars(res);
      this.lastWorldSnapshot = res;
      this.onWorldSnapshot(res);
    }
  }

  _renderNearbyAvatars(snap) {
    if (!this.nearbyEl) return;
    const named = new Map();
    for (const o of snap.objects || []) {
      if (o.isAvatar && o.fullId) {
        named.set(o.fullId, `${o.name || o.fullId.slice(0, 8)} (${Math.round(o.distance || 0)}m)`);
      }
    }
    const items = [];
    for (const av of snap.avatars || []) {
      if (av.isSelf) continue;
      if (named.has(av.agentId)) items.push(named.get(av.agentId));
      else items.push(`${String(av.agentId || '?').slice(0, 8)} (${Math.round(av.position?.[0] || 0)},${Math.round(av.position?.[1] || 0)})`);
    }
    if (!items.length && named.size) items.push(...named.values());
    this.nearbyEl.textContent = items.length ? `附近头像（${items.length}）：${items.slice(0, 6).join(' · ')}` : '附近头像：暂无其他玩家';
  }

  async sendTeleport() {
    if (!this.webSession || !this.lastRegion?.connected) return;
    const handle = Number(this.lastRegion?.region?.handle || 0);
    if (!handle) { this._setError('当前区域 handle 未知，无法传送'); return; }
    const x = Math.max(0, Math.min(255, Number(this.tpX?.value ?? 128)));
    const y = Math.max(0, Math.min(255, Number(this.tpY?.value ?? 128)));
    const z = Math.max(0, Math.min(4096, Number(this.tpZ?.value ?? 25)));
    const res = await this._request('/sl/teleport', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession, regionHandle: handle, position: [x, y, z] }),
    });
    if (res.ok) {
      this.onToast(`已发送 SL 传送请求到 (${x}, ${y}, ${z})`, 2200);
    } else {
      this._setError(this._errorFor(res));
    }
  }

  async sendSlChat() {
    if (!this.webSession || !this.lastRegion?.connected || !this.chatInput) return;
    const msg = this.chatInput.value.trim();
    if (!msg) return;
    this.chatInput.value = '';
    const res = await this._request('/sl/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession, message: msg, type: 1, channel: 0 }),
    });
    if (res.ok) {
      this.onToast(`已发送到 SL 公屏：${msg.slice(0, 24)}`, 1800);
    } else {
      this._setError(this._errorFor(res));
    }
  }

  isLiveSyncActive() {
    return !!(this.worldSyncEnabled && this.webSession && this.lastRegion?.connected);
  }

  async fetchTextureBlob(textureId, tier = 'P2') {
    if (!this.webSession || !this.lastRegion?.connected || !textureId) return null;
    const path = `/sl/texture?webSession=${encodeURIComponent(this.webSession)}&id=${encodeURIComponent(textureId)}&tier=${encodeURIComponent(tier)}`;
    try {
      const resp = await this.apiFetch(path);
      if (!resp.ok) return null;
      return await resp.blob();
    } catch (_) {
      return null;
    }
  }

  async fetchMeshJson(meshId, tier = 'P2') {
    if (!this.webSession || !this.lastRegion?.connected || !meshId) return null;
    const res = await this._request(
      `/sl/mesh?webSession=${encodeURIComponent(this.webSession)}&id=${encodeURIComponent(meshId)}&tier=${encodeURIComponent(tier)}`,
    );
    return res.ok ? res : null;
  }

  async touchSlObject(localId, label = '') {
    if (!this.webSession || !this.lastRegion?.connected || !localId) return false;
    const res = await this._request('/sl/touch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession, localId: Number(localId) }),
    });
    if (res.ok) {
      this.onToast(`已触碰 SL 物体：${label || `#${localId}`}`, 1800);
      return true;
    }
    return false;
  }

  async sitOrStandSlObject(targetId = '', label = '') {
    if (!this.webSession || !this.lastRegion?.connected) return false;
    const stand = !targetId;
    const res = await this._request('/sl/sit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(stand ? { webSession: this.webSession, stand: true } : { webSession: this.webSession, targetId }),
    });
    if (res.ok) {
      this.onToast(stand ? '已向 SL 发送站起指令' : `已请求坐到 SL 物体：${label || targetId.slice(0, 8)}`, 1800);
      return true;
    }
    return false;
  }

  async refreshBalance(refresh = true) {
    if (!this.webSession || !this.lastRegion?.connected) return null;
    const res = await this._request(
      `/sl/money/balance?webSession=${encodeURIComponent(this.webSession)}&refresh=${refresh ? '1' : '0'}`,
    );
    if (res.ok && typeof res.balance === 'number' && Number.isFinite(res.balance)) {
      this.moneyBalance = res.balance;
      this._text('slBalance', `L$ ${res.balance}`, 'balance');
      this.onBalanceChange(res.balance);
    }
    return res;
  }

  async getPayPrice(objectId, refresh = false) {
    if (!this.webSession || !this.lastRegion?.connected || !objectId) return null;
    const res = await this._request(
      `/sl/pay/price?webSession=${encodeURIComponent(this.webSession)}&objectId=${encodeURIComponent(objectId)}&refresh=${refresh ? '1' : '0'}`,
    );
    return res.ok ? res : null;
  }

  async preparePay(destId, amount, { isObject = true, description = '' } = {}) {
    if (!this.webSession || !this.lastRegion?.connected) {
      return { ok: false, error: 'not_connected', message: '尚未连接 SL 区域' };
    }
    return this._request('/sl/pay/prepare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        webSession: this.webSession,
        destId,
        amount: Number(amount),
        isObject: !!isObject,
        description: String(description || ''),
      }),
    });
  }

  async confirmPay(confirmToken, destId, amount, { isObject = true, description = '' } = {}) {
    if (!this.webSession || !this.lastRegion?.connected) {
      return { ok: false, error: 'not_connected', message: '尚未连接 SL 区域' };
    }
    const res = await this._request('/sl/pay', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        webSession: this.webSession,
        confirmToken,
        destId,
        amount: Number(amount),
        isObject: !!isObject,
        description: String(description || ''),
      }),
    });
    if (res.ok) {
      setTimeout(() => { this.refreshBalance(true); }, 1200);
    }
    return res;
  }

  async refreshTerrainSnapshot() {
    if (!this.webSession || !this.lastRegion?.connected) return;
    const tokenAtStart = this.webSession;
    const res = await this._request(
      `/sl/world/terrain?webSession=${encodeURIComponent(tokenAtStart)}&step=4`,
    );
    if (this.webSession !== tokenAtStart) return;
    if (res.ok && res.patchesDecoded > 0) {
      this._lastTerrainPatches = res.patchesDecoded;
      this.onTerrainSnapshot(res);
    }
  }

  sendControl(controlFlags, yaw, pitch) {
    if (!this.isLiveSyncActive()) return;
    const flags = (Number(controlFlags) || 0) >>> 0;
    const now = performance.now();
    const changed = flags !== this._lastCtrlFlags;
    if (!changed && flags === 0) return;
    if (!changed && (now - this._lastCtrlSentAt) < 120) return;
    this._lastCtrlFlags = flags;
    this._lastCtrlSentAt = now;
    this._request('/sl/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        webSession: this.webSession,
        controlFlags: flags,
        yaw: Number.isFinite(yaw) ? yaw : undefined,
        pitch: Number.isFinite(pitch) ? pitch : undefined,
      }),
    });
  }

  closeScriptDialog() {
    this._activeDialog = null;
    this.dialogModal?.classList.add('hidden');
  }

  _checkNewScriptDialogs(dialogs) {
    if (!Array.isArray(dialogs) || dialogs.length === 0) return;
    const latest = dialogs[dialogs.length - 1];
    if (!latest || !latest.dialogId || latest.dialogId <= this._lastSeenDialogId) return;
    this._lastSeenDialogId = latest.dialogId;
    this._activeDialog = latest;
    if (!this.dialogModal) return;
    if (this.dialogTitle) this.dialogTitle.textContent = latest.objectName || 'SL 物体菜单';
    if (this.dialogMsg) this.dialogMsg.textContent = latest.message || '';
    if (this.dialogButtons) {
      this.dialogButtons.textContent = '';
      const btns = Array.isArray(latest.buttons) && latest.buttons.length ? latest.buttons : ['OK'];
      btns.forEach((label, idx) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = String(label);
        b.addEventListener('click', () => this.replyScriptDialog(latest, idx, String(label)));
        this.dialogButtons.appendChild(b);
      });
    }
    this.dialogModal.classList.remove('hidden');
  }

  async replyScriptDialog(dialog, buttonIndex, buttonLabel) {
    this.closeScriptDialog();
    if (!this.webSession || !dialog) return false;
    const res = await this._request('/sl/dialog/reply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        webSession: this.webSession,
        dialogId: dialog.dialogId,
        objectId: dialog.objectId,
        chatChannel: dialog.chatChannel,
        buttonIndex,
        buttonLabel,
      }),
    });
    if (res.ok) {
      this.onToast(`已选择菜单「${buttonLabel}」`, 1800);
      return true;
    }
    return false;
  }

  _renderIms(ims) {
    if (!this.imListEl) return;
    this.imListEl.textContent = '';
    if (!Array.isArray(ims) || ims.length === 0) return;
    for (const im of ims.slice(-6)) {
      const row = document.createElement('div');
      row.className = 'sl-im-item';
      const tag = im.dialog === 22 ? '[传送邀请] ' : '[私聊] ';
      const span = document.createElement('span');
      span.textContent = `${tag}${im.fromName || '居民'}: ${im.message || ''}`;
      row.appendChild(span);
      if (im.dialog === 22 && im.imSessionId) {
        const acc = document.createElement('button');
        acc.type = 'button';
        acc.className = 'sl-ext-btn';
        acc.style.marginLeft = '6px';
        acc.textContent = '接受传送';
        acc.addEventListener('click', (ev) => {
          ev.stopPropagation();
          this.acceptTeleportLure(im.imSessionId, im.fromName || '居民');
        });
        row.appendChild(acc);
      }
      row.title = '点击回复此人';
      row.addEventListener('click', () => {
        if (this.imTarget) this.imTarget.value = im.fromAgentId || '';
        if (this.imSession) this.imSession.value = im.imSessionId || '';
        if (this.imInput) {
          this.imInput.placeholder = `回复 ${im.fromName || '居民'}…`;
          this.imInput.focus();
        }
      });
      this.imListEl.appendChild(row);
    }
  }

  async acceptTeleportLure(lureId, fromName = '') {
    if (!this.webSession || !this.lastRegion?.connected || !lureId) return false;
    const res = await this._request('/sl/teleport/lure', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession, lureId }),
    });
    if (res.ok) {
      this.onToast(`已接受来自 ${fromName || '居民'} 的传送邀请…`, 2600);
      return true;
    }
    this._setError(this._errorFor(res));
    return false;
  }

  _checkNewAlerts(alerts) {
    if (!Array.isArray(alerts) || alerts.length === 0) return;
    for (const a of alerts) {
      if (!a || !a.alertId || a.alertId <= this._lastSeenAlertId) continue;
      this._lastSeenAlertId = a.alertId;
      const prefix = a.kind === 'tp_failed' ? '[传送失败] ' : (a.kind === 'tp_progress' ? '[传送中] ' : '[SL 提示] ');
      const text = `${prefix}${a.message || ''}`;
      this.onToast(text, a.kind === 'tp_failed' ? 4200 : 2800);
      if (this.pocketMode) this.onPocketInfo(text);
    }
  }

  async sendTeleportHome() {
    if (!this.webSession || !this.lastRegion?.connected) return false;
    const res = await this._request('/sl/teleport/home', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession }),
    });
    if (res.ok) {
      this.onToast('正在传送回家（Teleport Home）…', 2600);
      return true;
    }
    this._setError(this._errorFor(res));
    return false;
  }

  async sendSlurlTeleport() {
    if (!this.webSession || !this.lastRegion?.connected) return false;
    const slurl = (this.slurlInput?.value || '').trim();
    if (!slurl) return false;
    const res = await this._request('/sl/teleport/slurl', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: this.webSession, slurl }),
    });
    if (res.ok) {
      if (this.slurlInput) this.slurlInput.value = '';
      this.onToast(`正在跨区传送至 ${res.region || slurl}…`, 2800);
      return true;
    }
    this._setError(this._errorFor(res));
    return false;
  }

  async sendIm() {
    if (!this.webSession || !this.lastRegion?.connected) return;
    const toAgentId = (this.imTarget?.value || '').trim();
    const message = (this.imInput?.value || '').trim();
    if (!toAgentId) {
      this.onToast('请先点击一条私聊消息选择回复对象', 2000);
      return;
    }
    if (!message) return;
    const res = await this._request('/sl/im', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        webSession: this.webSession,
        toAgentId,
        imSessionId: (this.imSession?.value || '').trim() || undefined,
        message,
      }),
    });
    if (res.ok) {
      if (this.imInput) this.imInput.value = '';
      this.onToast('已发送 SL 私聊消息', 1600);
    } else {
      this._setError(this._errorFor(res));
    }
  }

  isRegionConnected() {
    return !!(this.webSession && this.lastRegion?.connected);
  }

  async fetchInventoryTree() {
    if (!this.webSession) return null;
    return this._request(`/sl/inventory/tree?webSession=${encodeURIComponent(this.webSession)}`);
  }

  async fetchInventoryFolder(folderId, refresh = false) {
    if (!this.webSession || !folderId) return null;
    const qs = `webSession=${encodeURIComponent(this.webSession)}&folderId=${encodeURIComponent(folderId)}${refresh ? '&refresh=1' : ''}`;
    return this._request(`/sl/inventory/folder?${qs}`);
  }

  async fetchSocialFriends() {
    if (!this.webSession) return null;
    return this._request(`/sl/social/friends?webSession=${encodeURIComponent(this.webSession)}`);
  }

  async fetchParcelMedia(refresh = false) {
    if (!this.webSession || !this.lastRegion?.connected) return null;
    const qs = `webSession=${encodeURIComponent(this.webSession)}${refresh ? '&refresh=1' : ''}`;
    return this._request(`/sl/media/parcel?${qs}`);
  }

  openImForAgent(agentId, displayName = '') {
    this.open();
    if (this.imTarget) this.imTarget.value = agentId || '';
    if (this.imSession) this.imSession.value = '';
    if (this.imInput) {
      this.imInput.placeholder = displayName ? `私聊 ${displayName}…` : '输入私聊内容…';
      this.imInput.focus();
    }
  }

  getCopilotContext() {
    if (!this.lastRegion?.connected) return null;
    const reg = this.lastRegion;
    const snap = this.lastWorldSnapshot;
    const chats = Array.isArray(reg.chats)
      ? reg.chats.map((c) => ({
          from: String(c.fromName || 'SL 居民'),
          text: String(c.message || ''),
          channel: 'sl',
        })).filter((c) => c.text)
      : [];
    const objects = Array.isArray(snap?.objects)
      ? snap.objects.slice(0, 80).map((o) => ({
          fullId: o.fullId || String(o.localId || ''),
          localId: o.localId,
          name: o.name || '',
          pos: o.pos,
          interactive: !!o.interactive,
          isAvatar: !!o.isAvatar,
        }))
      : [];
    const avatars = Array.isArray(snap?.avatars)
      ? snap.avatars.slice(0, 30).map((a) => ({
          id: a.id || a.fullId || '',
          name: a.name || '',
          pos: a.pos,
        }))
      : [];
    return {
      regionName: reg.region?.name || snap?.regionName || '',
      position: Array.isArray(snap?.position) ? snap.position : (Array.isArray(reg.position) ? reg.position : null),
      moneyBalance: typeof this.moneyBalance === 'number' ? this.moneyBalance : null,
      chats,
      objects,
      avatars,
    };
  }

  setPocketMode(active) {
    const next = !!active;
    if (this.pocketMode === next) return;
    this.pocketMode = next;
    if (next) {
      this._lastPocketChatCount = Array.isArray(this.lastRegion?.chats) ? this.lastRegion.chats.length : 0;
      this._lastPocketImCount = Array.isArray(this.lastRegion?.ims) ? this.lastRegion.ims.length : 0;
    }
    this._syncRegionPoll();
    if (!next && this.webSession && this.lastRegion?.connected) {
      this._backoff.recordSuccess();
      this.refreshRegion();
      if (this.worldSyncEnabled) this.refreshWorldSnapshot();
    }
  }

  _syncRegionPoll() {
    const wantInterval = !this.webSession
      ? 0
      : this.pocketMode
        ? (this.lastRegion?.connected ? 8000 : 0)
        : (this.openState || (this.worldSyncEnabled && !!this.lastRegion?.connected) ? 1500 : 0);

    if (this.regionPoll && this._regionPollMs !== wantInterval) {
      clearInterval(this.regionPoll);
      this.regionPoll = null;
      this._regionPollMs = 0;
    }
    if (wantInterval > 0 && !this.regionPoll) {
      this._regionPollMs = wantInterval;
      this.regionPoll = setInterval(() => {
        if (this.pocketMode) {
          this.refreshRegion();
          return;
        }
        if (this.openState) this.refreshRegion();
        if (this.worldSyncEnabled && this.lastRegion?.connected) {
          this.refreshWorldSnapshot();
          const patches = this.lastRegion?.world?.terrainPatches ?? 0;
          if (patches > this._lastTerrainPatches) this.refreshTerrainSnapshot();
        }
      }, wantInterval);
    }
  }

  async logout() {
    if (this.busy || !this.webSession) return;
    const token = this.webSession;
    this._setError('');
    this._setBusy(true, '正在退出 SL…');
    const res = await this._request('/sl/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ webSession: token }),
    });
    this.webSession = null;
    this.lastRegion = null;
    this.lastWorldSnapshot = null;
    this.lastLogin = null;
    this.mfaHash = '';
    if (this.pass) this.pass.value = '';
    if (this.mfa) this.mfa.value = '';
    this.mfaRow?.classList.add('hidden');
    this._setBusy(false);
    this._renderIdle();
    this._syncRegionPoll();
    if (res.ok) this.onToast('已退出 Second Life 会话', 2200);
    else this._setError(this._errorFor(res));
  }
}
