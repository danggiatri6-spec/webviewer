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
};

export class SlLoginPanel {
  constructor({ apiFetch, onOpenChange = () => {}, onToast = () => {}, onStateChange = () => {} } = {}) {
    this.apiFetch = apiFetch || ((path, opts) => fetch(path, opts));
    this.onOpenChange = onOpenChange;
    this.onToast = onToast;
    this.onStateChange = onStateChange;

    this.root = $('slLoginPanel');
    this.openState = false;
    this.available = true;
    this.busy = false;
    this.webSession = null; // memory only — never persisted or rendered
    this.mfaHash = '';
    this.lastLogin = null;
    this.lastRegion = null;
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

    $('slClose')?.addEventListener('click', () => this.close());
    this.form?.addEventListener('submit', (ev) => { ev.preventDefault(); this.submitLogin(); });
    this.enterBtn?.addEventListener('click', () => this.enterRegion());
    this.logoutBtn?.addEventListener('click', () => this.logout());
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
    const state = st.connected ? '已入区 · 真实 SL 区域' : (this.webSession ? '已登录 · 未入区' : '未登录');
    this._text('slState', state, 'state');
    this._emitState();
  }

  async refreshRegion() {
    if (!this.webSession || this.busy) return;
    const tokenAtStart = this.webSession;
    const res = await this._request(`/sl/region/status?webSession=${encodeURIComponent(tokenAtStart)}`);
    if (this.webSession !== tokenAtStart) return; // logged out while request in flight
    if (res.ok) {
      if (res.region || res.circuit || res.connected) this._renderRegion(res);
      if (res.lastError) this._setError(String(res.lastError));
    } else if (res.error === 'unknown_session') {
      // Gateway restarted / session expired: drop local bearer and reset.
      this.webSession = null;
      this.lastRegion = null;
      this._renderIdle();
      this._setError(ERROR_TEXT.unknown_session);
      this._syncRegionPoll();
    }
  }

  _syncRegionPoll() {
    const shouldPoll = this.openState && !!this.webSession;
    if (shouldPoll && !this.regionPoll) {
      this.regionPoll = setInterval(() => { this.refreshRegion(); }, 1500);
    } else if (!shouldPoll && this.regionPoll) {
      clearInterval(this.regionPoll);
      this.regionPoll = null;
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
