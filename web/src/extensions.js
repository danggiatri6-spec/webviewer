// Edge-extension-style module manager panel for InRealm WebViewer.
//
// Core modules are compiled into the host and shown as locked (always on).
// Optional SL modules live in /extensions as manifest.json + entry process and
// are controlled through the C++ host:
//   GET  /api/extensions
//   POST /api/extensions/<id>/enable   -> spawns the process group
//   POST /api/extensions/<id>/disable  -> terminates the process group
// Toggling a switch off really kills the sidecar; the UI shows the killed PID.
// In standalone mode (no C++ host) the panel explains that extensions need the host.

const FALLBACK_CORE = [
  { id: 'core.scene', name: '场景包运行时', description: '解析 .inrealm 场景包、高度场、可见性/脚印策略' },
  { id: 'core.world', name: '玩家世界', description: '行走、奔跑、跳跃、飞行、坐下/站起、碰撞' },
  { id: 'core.render', name: '渲染器', description: 'three.js 天空、地形、水面、GLB 模型与点选' },
  { id: 'core.input', name: '输入与相机', description: '键盘/指针锁/触屏摇杆、第一人称相机' },
  { id: 'core.net', name: 'Host 协议', description: 'HTTP + WebSocket webviewer-player/1' },
  { id: 'core.ui', name: 'HUD 与基础交互', description: '聊天、触碰、坐下、付款的界面外壳' },
  { id: 'core.wallet', name: '沙盒钱包', description: 'L$ 余额、付款上限校验与回执（本地模拟）' },
];

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export class ExtensionsPanel {
  constructor({ token = '', standalone = false, copilotContext = null, slBridge = null, onToast = () => {}, onChange = () => {}, onOpenChange = null } = {}) {
    this.token = token;
    this.standalone = standalone;
    this.copilotContext = copilotContext; // read-only AI copilot context: chat() / player() / interactions()
    this.slBridge = slBridge; // secret-free live SL gateway bridge (inventory / social / media)
    this.onToast = onToast;
    this.onChange = onChange;
    this.onOpenChange = onOpenChange;
    this.open = false;
    this.data = null;
    this.busy = new Set(); // extension ids with an in-flight enable/disable
    this.shopBusy = false; // marketplace shop request (buy / cancel / deliver) in flight
    this.copilotBusy = false; // read-only copilot analysis request in flight
    this.generation = 0;
    this.pollTimer = null;

    this.panel = document.getElementById('extPanel');
    this.body = document.getElementById('extBody');
    this.closeBtn = document.getElementById('extClose');
    this.closeBtn?.addEventListener('click', () => this.setOpen(false));
  }

  get isOpen() {
    return this.open;
  }

  _headers(extra = {}) {
    return { ...(this.token ? { 'X-WebViewer-Token': this.token } : {}), ...extra };
  }

  async _fetchJson(url, opts = {}) {
    const resp = await fetch(url, { cache: 'no-store', ...opts, headers: this._headers(opts.headers || {}) });
    let body = null;
    try { body = await resp.json(); } catch (_) { /* ignore */ }
    if (!resp.ok) {
      const err = new Error((body && (body.message || body.error)) || `HTTP ${resp.status}`);
      err.status = resp.status;
      err.body = body;
      throw err;
    }
    return body;
  }

  // Fetch inventory silently to refresh the HUD badge.
  async prime() {
    if (this.standalone) {
      this.onChange(null);
      return;
    }
    try {
      this.data = await this._fetchJson('/api/extensions');
      this.onChange(this.data);
    } catch (_) { /* host may still be booting */ }
  }

  setOpen(want) {
    if (this.open === want) return this.open;
    this.open = want;
    this.panel?.classList.toggle('hidden', !want);
    if (want) {
      this.refresh();
      this.pollTimer = setInterval(() => {
        if (this.open && !this.busy.size && !this.shopBusy && !this.copilotBusy && document.visibilityState === 'visible') this.refresh(true);
      }, 2500);
    } else {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    this.onOpenChange?.(want);
    return this.open;
  }

  toggle(force) {
    const want = typeof force === 'boolean' ? force : !this.open;
    return this.setOpen(want);
  }

  _extensionSignature(data = this.data) {
    const exts = data?.extensions || [];
    return JSON.stringify(exts.map((e) => [e.id, e.state, e.pid ?? null, e.port ?? null, e.lastPid ?? null,
      e.lastSignal ?? null, e.lastExitCode ?? null, e.lastError ?? null]));
  }

  async refresh(silent = false) {
    if (this.standalone) {
      this._renderStandalone();
      return;
    }
    if (silent && (this.shopBusy || this.copilotBusy)) return; // never rebuild under shop/copilot interaction
    if (!silent) this._renderLoading();
    try {
      const before = this._extensionSignature();
      const next = await this._fetchJson('/api/extensions');
      const changed = this._extensionSignature(next) !== before;
      this.data = next;
      this.onChange(this.data);
      // Silent 2.5s polling only rebuilds when an extension state/process actually
      // changed; rebuilding every tick would detach an in-progress copilot output
      // or marketplace shop UI mid-interaction.
      if (!silent || changed || !this.body?.querySelector('.ext-card')) this._render();
    } catch (err) {
      if (!silent) this._renderError(err.message || String(err));
    }
  }

  // Native menu entry: open the panel and make sure the requested extension is
  // running (used by Me → Inventory… / Marketplace listings…,
  // Communicate → Friends / Groups).
  async openAndEnable(id, label = '') {
    this.setOpen(true);
    if (this.standalone) {
      this.onToast('此能力需要 C++ Host 扩展运行时（standalone 模式不可用）', 3200);
      return false;
    }
    try {
      await this._fetchJson(`/api/extensions/${encodeURIComponent(id)}/enable`, { method: 'POST' });
      await this.refresh(true);
      const card = this.body?.querySelector(`.ext-card[data-ext-id="${id}"]`);
      card?.scrollIntoView?.({ block: 'nearest' });
      if (card) {
        card.classList.add('ext-card-flash');
        setTimeout(() => card.classList.remove('ext-card-flash'), 1200);
      }
      this.onToast(`已打开「${label || id}」扩展`, 2400);
      return true;
    } catch (err) {
      this.onToast(`无法启用扩展「${label || id}」：${err.message || err}`, 3800);
      return false;
    }
  }

  async _act(id, action) {
    if (this.busy.has(id)) return;
    this.busy.add(id);
    this._render();
    try {
      const res = await this._fetchJson(`/api/extensions/${encodeURIComponent(id)}/${action}`, { method: 'POST' });
      const ext = res.extension || {};
      if (action === 'enable') {
        this.onToast(`扩展「${ext.name || id}」已启用 · PID ${ext.pid ?? '?'}`, 3200);
      } else if (action === 'disable') {
        this.onToast(`扩展「${ext.name || id}」已关闭，进程 PID ${ext.lastPid || '?'} 已终止（${ext.lastSignal || 'SIGTERM'}）`, 3600);
      } else {
        this.onToast(`扩展「${ext.name || id}」已重启 · PID ${ext.pid ?? '?'}`, 3200);
      }
    } catch (err) {
      this.onToast(`操作失败：${err.message || err}`, 4200);
    } finally {
      this.busy.delete(id);
      await this.refresh(true);
    }
  }

  // ---- rendering ----
  _clear() {
    if (this.body) this.body.textContent = '';
  }

  _renderLoading() {
    if (!this.data) {
      this._clear();
      this.body?.appendChild(el('div', 'ext-placeholder', '正在读取扩展清单…'));
    }
  }

  _renderError(message) {
    this._clear();
    this.body?.appendChild(el('div', 'ext-placeholder bad', `无法读取扩展列表：${message}`));
  }

  _renderStandalone() {
    this._clear();
    this.body.appendChild(el('div', 'ext-notice',
      '独立 Web 模式（无 C++ Host）：核心必需模块运行在浏览器内（WASM 共享核心）；扩展是宿主管理的独立进程，需要 C++ Host 模式才能启用。'));
    this.body.appendChild(el('div', 'ext-section-title', `核心模块 · ${FALLBACK_CORE.length} 个 · 必需`));
    const coreList = el('div', 'ext-core-list');
    for (const c of FALLBACK_CORE) coreList.appendChild(this._coreRow(c));
    this.body.appendChild(coreList);
  }

  _coreRow(c) {
    const row = el('div', 'ext-core-row');
    row.dataset.coreId = c.id;
    row.appendChild(el('span', 'ext-dot ok'));
    const text = el('div', 'ext-core-text');
    text.appendChild(el('div', 'ext-core-name', c.name));
    text.appendChild(el('div', 'ext-core-desc', c.description || ''));
    row.appendChild(text);
    row.appendChild(el('span', 'ext-lock', '🔒 必需'));
    return row;
  }

  _statusInfo(ext) {
    switch (ext.state) {
      case 'running':
        return { cls: 'ok', label: '运行中', detail: `PID ${ext.pid} · 127.0.0.1:${ext.port}`, enabled: true, toggleable: true };
      case 'starting':
        return { cls: 'busy', label: '启动中…', detail: `PID ${ext.pid}`, enabled: true, toggleable: true };
      case 'crashed':
        return { cls: 'bad', label: `已崩溃（退出码 ${ext.lastExitCode ?? '?'}）`, detail: `原 PID ${ext.lastPid || '?'} 已回收`, enabled: false, toggleable: true };
      case 'failed':
        return { cls: 'bad', label: '启动失败', detail: `已终止 · 原 PID ${ext.lastPid || '?'}`, enabled: false, toggleable: true };
      case 'stopped':
        return {
          cls: 'off',
          label: ext.lastPid ? '已关闭' : '未启用',
          detail: ext.lastPid ? `原 PID ${ext.lastPid} 已终止（${ext.lastSignal || 'SIGTERM'} · 退出码 ${ext.lastExitCode ?? '-'}）` : '开关打开时拉起独立进程',
          enabled: false,
          toggleable: true,
        };
      default:
        return { cls: 'off', label: ext.state, detail: '', enabled: false, toggleable: false };
    }
  }

  _extCard(ext) {
    const card = el('div', 'ext-card');
    card.dataset.extId = ext.id;
    card.dataset.state = ext.state;
    if (!ext.valid) card.classList.add('invalid');

    const head = el('div', 'ext-card-head');
    const avatar = el('div', 'ext-avatar', (ext.name || ext.id || '?').trim().slice(0, 1));
    head.appendChild(avatar);
    const title = el('div', 'ext-title-wrap');
    const titleLine = el('div', 'ext-title-line');
    titleLine.appendChild(el('span', 'ext-name', ext.name || ext.id));
    if (ext.version) titleLine.appendChild(el('span', 'ext-version', `v${ext.version}`));
    title.appendChild(titleLine);
    title.appendChild(el('div', 'ext-desc', ext.description || '（无描述）'));
    head.appendChild(title);

    const info = this._statusInfo(ext);
    const busy = this.busy.has(ext.id);
    if (info.toggleable) {
      const sw = el('label', 'switch');
      sw.title = info.enabled ? '关闭并终止进程' : '启用并拉起进程';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = info.enabled;
      input.disabled = busy;
      input.dataset.role = 'toggle';
      input.addEventListener('change', () => {
        this._act(ext.id, input.checked ? 'enable' : 'disable');
      });
      sw.appendChild(input);
      sw.appendChild(el('span', 'slider'));
      head.appendChild(sw);
    }
    card.appendChild(head);

    const chips = el('div', 'ext-chips');
    const stateLine = el('div', 'ext-state-line');
    stateLine.appendChild(el('span', `ext-dot ${info.cls}`));
    const state = el('span', 'ext-state', busy ? (info.enabled ? '正在终止进程…' : '正在启动进程…') : info.label);
    stateLine.appendChild(state);
    stateLine.appendChild(el('span', 'ext-state-detail', info.detail || ''));
    card.appendChild(stateLine);
    chips.appendChild(stateLine);

    for (const m of ext.slModules || []) chips.appendChild(el('span', 'ext-chip sl', m));
    for (const p of ext.permissions || []) chips.appendChild(el('span', 'ext-chip perm', p));
    if (ext.autostart) chips.appendChild(el('span', 'ext-chip auto', '随宿主自启'));
    card.appendChild(chips);

    const detail = el('div', 'ext-detail');
    if (ext.state === 'running' && !busy) {
      detail.textContent = '正在读取扩展摘要…';
      this._loadSummary(ext.id, detail, this.generation);
    } else if (ext.lastError) {
      detail.classList.add('bad');
      detail.textContent = ext.lastError;
    }
    if (detail.textContent) card.appendChild(detail);

    // Marketplace running: mount the small sandbox shop (listings + buy + order actions).
    if (ext.id === 'marketplace' && ext.state === 'running' && !busy) {
      const shop = el('div', 'mkt-shop');
      shop.dataset.shop = 'marketplace';
      card.appendChild(shop);
      this._renderShop(shop);
    }
    // AI copilot running: read-only actions (summarize chat / recommend interactions). Never executes.
    if (ext.id === 'ai-copilot' && ext.state === 'running' && !busy) {
      const box = el('div', 'copilot-box');
      box.dataset.copilot = 'ai-copilot';
      card.appendChild(box);
      this._renderCopilot(box);
    }
    // Live SL bridges for inventory / social / media when connected to Second Life.
    if (ext.id === 'inventory' && ext.state === 'running' && !busy && this.slBridge?.isLoggedIn?.()) {
      const box = el('div', 'sl-ext-box');
      box.dataset.slExt = 'inventory';
      card.appendChild(box);
      this._renderSlInventory(box);
    }
    if (ext.id === 'social' && ext.state === 'running' && !busy && this.slBridge?.isLoggedIn?.()) {
      const box = el('div', 'sl-ext-box');
      box.dataset.slExt = 'social';
      card.appendChild(box);
      this._renderSlSocial(box);
    }
    if (ext.id === 'media' && ext.state === 'running' && !busy && this.slBridge?.isConnected?.()) {
      const box = el('div', 'sl-ext-box');
      box.dataset.slExt = 'media';
      card.appendChild(box);
      this._renderSlMedia(box);
    }
    return card;
  }

  // ---- Live SL Inventory / Social / Media widgets (secret-free gateway bridge) ----
  async _renderSlInventory(boxEl) {
    if (!boxEl || !this.slBridge) return;
    boxEl.textContent = '';
    const head = el('div', 'sl-ext-head');
    head.appendChild(el('span', 'sl-ext-title', '📦 SL 实景库存'));
    const btn = el('button', 'sl-ext-btn', '刷新');
    btn.type = 'button';
    btn.addEventListener('click', () => this._renderSlInventory(boxEl));
    head.appendChild(btn);
    boxEl.appendChild(head);
    const body = el('div', 'sl-ext-body', '正在读取 SL 库存目录…');
    boxEl.appendChild(body);
    try {
      const res = await this.slBridge.fetchInventoryTree();
      if (!boxEl.isConnected) return;
      body.textContent = '';
      if (!res || !res.ok) {
        body.textContent = '未能读取 SL 库存树。';
        return;
      }
      const folders = (res.root?.children && res.root.children.length ? res.root.children : res.folders || []).slice(0, 12);
      body.appendChild(el('div', 'sl-ext-meta', `共 ${res.folderCount || 0} 个文件夹 · CAPS ${res.capsAvailable ? '已就绪' : '仅骨架'}`));
      const list = el('div', 'sl-ext-list');
      const itemsOut = el('div', 'sl-ext-items');
      for (const f of folders) {
        const row = el('button', 'sl-ext-row', `📁 ${f.name}`);
        row.type = 'button';
        row.addEventListener('click', async () => {
          itemsOut.textContent = `正在拉取「${f.name}」…`;
          try {
            const fres = await this.slBridge.fetchInventoryFolder(f.id);
            if (!itemsOut.isConnected) return;
            itemsOut.textContent = '';
            const items = fres?.items || [];
            if (!items.length) {
              itemsOut.appendChild(el('div', 'sl-ext-meta', `「${f.name}」下暂无直接物品（子目录 ${(fres?.folders || []).length} 个）`));
              return;
            }
            itemsOut.appendChild(el('div', 'sl-ext-meta', `「${f.name}」· ${items.length} 件物品`));
            for (const it of items.slice(0, 15)) {
              itemsOut.appendChild(el('div', 'sl-ext-item', `• ${it.name} (${it.inventoryType || it.type || 'item'})`));
            }
          } catch (err) {
            itemsOut.textContent = `拉取失败：${err.message || err}`;
          }
        });
        list.appendChild(row);
      }
      body.appendChild(list);
      body.appendChild(itemsOut);
    } catch (err) {
      if (boxEl.isConnected) body.textContent = `SL 库存读取失败：${err.message || err}`;
    }
  }

  async _renderSlSocial(boxEl) {
    if (!boxEl || !this.slBridge) return;
    boxEl.textContent = '';
    const head = el('div', 'sl-ext-head');
    head.appendChild(el('span', 'sl-ext-title', '👥 SL 实景好友'));
    const btn = el('button', 'sl-ext-btn', '刷新');
    btn.type = 'button';
    btn.addEventListener('click', () => this._renderSlSocial(boxEl));
    head.appendChild(btn);
    boxEl.appendChild(head);
    const body = el('div', 'sl-ext-body', '正在读取 SL 好友列表…');
    boxEl.appendChild(body);
    try {
      const res = await this.slBridge.fetchSocialFriends();
      if (!boxEl.isConnected) return;
      body.textContent = '';
      if (!res || !res.ok) {
        body.textContent = '未能读取 SL 好友列表。';
        return;
      }
      const friends = res.friends || [];
      body.appendChild(el('div', 'sl-ext-meta', `${res.total || 0} 位好友 · ${res.online || 0} 位在线`));
      if (!friends.length) {
        body.appendChild(el('div', 'sl-ext-item', '好友列表为空。'));
        return;
      }
      for (const f of friends.slice(0, 12)) {
        const row = el('div', 'sl-ext-friend');
        row.appendChild(el('span', `ext-dot ${f.online ? 'ok' : 'off'}`));
        row.appendChild(el('span', 'sl-ext-friend-name', `${f.name}${f.online ? ' · 在线' : ''}`));
        const imBtn = el('button', 'sl-ext-btn', '私聊');
        imBtn.type = 'button';
        imBtn.addEventListener('click', () => this.slBridge.openImForAgent(f.id, f.name));
        row.appendChild(imBtn);
        body.appendChild(row);
      }
    } catch (err) {
      if (boxEl.isConnected) body.textContent = `SL 好友读取失败：${err.message || err}`;
    }
  }

  async _renderSlMedia(boxEl) {
    if (!boxEl || !this.slBridge) return;
    boxEl.textContent = '';
    const head = el('div', 'sl-ext-head');
    head.appendChild(el('span', 'sl-ext-title', '🎵 SL 地块音频 / 媒体'));
    const btn = el('button', 'sl-ext-btn', '重新探测');
    btn.type = 'button';
    btn.addEventListener('click', () => this._renderSlMedia(boxEl));
    head.appendChild(btn);
    boxEl.appendChild(head);
    const body = el('div', 'sl-ext-body', '正在读取当前地块媒体流…');
    boxEl.appendChild(body);
    try {
      const res = await this.slBridge.fetchParcelMedia(true);
      if (!boxEl.isConnected) return;
      body.textContent = '';
      const p = res?.parcel;
      if (!p) {
        body.textContent = '尚未收到当前地块的 ParcelProperties 推送（稍后点击重新探测）。';
        return;
      }
      body.appendChild(el('div', 'sl-ext-meta', `地块：${p.name || '未命名地块'}（${p.area || 0} m²）`));
      if (p.musicUrl) {
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.preload = 'none';
        audio.src = p.musicUrl;
        audio.className = 'sl-ext-audio';
        body.appendChild(audio);
      } else {
        body.appendChild(el('div', 'sl-ext-item', '当前地块未配置背景音频流（MusicURL）。'));
      }
      if (p.mediaUrl) {
        const link = document.createElement('a');
        link.href = p.mediaUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.className = 'sl-ext-link';
        link.textContent = `打开地块媒体：${p.mediaDesc || p.mediaUrl}`;
        body.appendChild(link);
      }
    } catch (err) {
      if (boxEl.isConnected) body.textContent = `SL 地块媒体读取失败：${err.message || err}`;
    }
  }

  // ---- AI copilot (read-only: analysis only, never sends world/wallet actions) ----
  _renderCopilot(boxEl) {
    if (!boxEl) return;
    boxEl.textContent = '';
    boxEl.appendChild(el('div', 'copilot-note', '只读副驾 · 只分析，不执行任何动作（离线规则引擎，不调用外部模型）'));
    const actions = el('div', 'copilot-actions');
    const intent = document.createElement('input');
    intent.type = 'text';
    intent.className = 'copilot-intent';
    intent.placeholder = '意图（可选，如：想坐下 / 找小费箱）';
    intent.maxLength = 60;
    intent.dataset.copilot = 'intent';
    const mkBtn = (kind, label, cls) => {
      const b = el('button', cls, label);
      b.type = 'button';
      b.dataset.copilot = kind;
      b.addEventListener('click', () => this._copilotAnalyze(kind, boxEl));
      return b;
    };
    actions.appendChild(mkBtn('summary', '总结最近聊天', 'copilot-btn'));
    actions.appendChild(mkBtn('recommend', '推荐附近交互', 'copilot-btn primary'));
    boxEl.appendChild(actions);
    boxEl.appendChild(intent);
    const out = el('div', 'copilot-output');
    out.dataset.copilot = 'output';
    boxEl.appendChild(out);
  }

  async _copilotAnalyze(kind, boxEl) {
    const out = boxEl.querySelector('[data-copilot="output"]');
    const intentEl = boxEl.querySelector('[data-copilot="intent"]');
    const buttons = Array.from(boxEl.querySelectorAll('button[data-copilot]'));
    const ctx = this.copilotContext;
    if (!out) return;
    if (!ctx) {
      out.textContent = '副驾上下文不可用（需要完整的前端会话）。';
      out.classList.add('bad');
      return;
    }
    for (const b of buttons) b.disabled = true;
    this.copilotBusy = true;
    out.classList.remove('bad', 'ok');
    out.dataset.kind = '';
    out.textContent = kind === 'summary' ? '只读副驾正在总结最近聊天…' : '只读副驾正在按当前位置推荐交互点…';
    try {
      let url;
      let body;
      if (kind === 'summary') {
        url = '/ext/ai-copilot/copilot/summarize';
        body = { messages: ctx.chat() };
      } else {
        url = '/ext/ai-copilot/copilot/recommend';
        const slWorld = typeof ctx.slWorld === 'function' ? ctx.slWorld() : null;
        body = {
          player: ctx.player(),
          interactions: ctx.interactions(),
          intent: (intentEl && intentEl.value.trim()) || '',
          ...(slWorld ? { slWorld } : {}),
        };
      }
      const res = await this._fetchJson(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!out.isConnected) return;
      out.textContent = '';
      out.classList.add('ok');
      if (kind === 'summary') {
        out.dataset.kind = res.kind || 'chat_summary';
        out.dataset.summary = res.summary || '';
        out.appendChild(el('div', 'copilot-meta', `聊天摘要 · ${res.messageCount} 条消息 · ${(res.participants || []).length} 人参与`));
        for (const p of res.points || []) out.appendChild(el('div', 'copilot-line', p));
        if ((res.topics || []).length) out.appendChild(el('div', 'copilot-topics', `话题：${res.topics.join(' · ')}`));
        out.appendChild(el('div', 'copilot-foot', `只读副驾 · 仅分析，不执行（analysis #${res.analysisId ?? '—'}）`));
      } else {
        out.dataset.kind = res.kind || 'interaction_recommend';
        out.dataset.summary = res.summaryText || '';
        const sugg = res.suggestions || [];
        const srcTag = res.source === 'sl_live' ? 'SL 实景' : '本地场景';
        out.appendChild(el('div', 'copilot-meta', `${srcTag}交互推荐 · ${sugg.length} 条只读建议（不执行）`));
        if (res.regionSummary) out.appendChild(el('div', 'copilot-topics', res.regionSummary));
        if (!sugg.length) {
          out.appendChild(el('div', 'copilot-line', res.summaryText || '当前位置附近没有可推荐的交互点。'));
        }
        for (const s of sugg) {
          const row = el('div', 'copilot-suggest');
          const head = el('div', 'copilot-line', `${s.rank}. ${s.actionLabel} · ${s.label} · ${Number(s.distance).toFixed(1)} m`);
          head.dataset.suggestionAction = s.action;
          row.appendChild(head);
          row.appendChild(el('div', 'copilot-reason', `${s.reason} · ${s.hint || '只读建议，不执行'}`));
          out.appendChild(row);
        }
        out.appendChild(el('div', 'copilot-foot', `只读副驾 · 仅分析，不执行（analysis #${res.analysisId ?? '—'}）`));
      }
    } catch (err) {
      if (!out.isConnected) return;
      out.classList.add('bad');
      out.textContent = `副驾分析失败：${err.message || err}`;
    } finally {
      this.copilotBusy = false;
      for (const b of buttons) b.disabled = false;
    }
  }

  // ---- marketplace mini shop (sandbox 下单 → 扣款 → Direct Delivery) ----
  async _renderShop(shopEl) {
    // NOTE: called while the card is still being built (not yet attached), so only
    // bail on null here; isConnected is checked again after the network round-trip.
    if (!shopEl) return;
    let listings;
    let orders;
    let wallet;
    try {
      [listings, orders, wallet] = await Promise.all([
        this._fetchJson('/ext/marketplace/listings'),
        this._fetchJson('/ext/marketplace/orders'),
        this._fetchJson('/ext/marketplace/wallet'),
      ]);
    } catch (err) {
      if (!shopEl.isConnected) return;
      shopEl.textContent = '';
      shopEl.appendChild(el('div', 'ext-placeholder bad', `商城接口不可用：${err.message || err}`));
      return;
    }
    if (!shopEl.isConnected) return;

    const titles = new Map((listings.listings || []).map((l) => [l.id, l.title]));
    const active = (listings.listings || []).filter((l) => l.status === 'active');
    const recent = [...(orders.orders || [])].sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0)).slice(0, 4);

    shopEl.textContent = '';
    const head = el('div', 'mkt-shop-head');
    head.appendChild(el('span', 'mkt-shop-title', '🛒 商城 · 沙盒 Direct Delivery'));
    const walletEl = el('span', 'mkt-wallet', `沙盒钱包 ${wallet.currency || 'L$'}${wallet.balance}`);
    walletEl.dataset.balance = String(wallet.balance);
    head.appendChild(walletEl);
    shopEl.appendChild(head);

    const list = el('div', 'mkt-listings');
    if (!active.length) list.appendChild(el('div', 'ext-placeholder', '没有在售挂牌'));
    for (const l of active) {
      const row = el('div', 'mkt-row');
      row.dataset.listingId = l.id;
      const info = el('div', 'mkt-info');
      info.appendChild(el('div', 'mkt-title', l.title));
      info.appendChild(el('div', 'mkt-sub', `L$${l.price} · ${l.category || 'general'} · ${l.seller || ''} · ★${l.rating}`));
      row.appendChild(info);
      const buy = el('button', 'mkt-btn primary', `购买 L$${l.price}`);
      buy.type = 'button';
      buy.dataset.action = 'buy';
      buy.dataset.listingId = l.id;
      buy.disabled = this.shopBusy;
      buy.addEventListener('click', () => {
        this._shopAct(shopEl, {
          url: '/ext/marketplace/orders',
          body: { listingId: l.id },
          toast: (order) => {
            const d = (order.deliveries && order.deliveries[0]) || {};
            return `已购买「${l.title}」· 扣款 L$${order.totalPrice} · Direct Delivery → Received Items（${d.inventorySynced ? '库存已同步' : '库存待同步'}）`;
          },
        });
      });
      row.appendChild(buy);
      list.appendChild(row);
    }
    shopEl.appendChild(list);

    shopEl.appendChild(el('div', 'mkt-orders-title', `最近订单 · ${(orders.orders || []).length} 笔（沙盒余额 L$${wallet.balance}）`));
    const orderList = el('div', 'mkt-orders');
    const statusLabels = { pending: '待付款', paid: '已付款 · 待投递', delivering: '投递中', delivered: '已投递', cancelled: '已取消' };
    for (const o of recent) {
      const d = (o.deliveries && o.deliveries[0]) || {};
      const row = el('div', 'mkt-order');
      row.dataset.orderId = o.id;
      row.dataset.status = o.status;
      const info = el('div', 'mkt-info');
      const titleLine = el('div', 'mkt-title');
      titleLine.appendChild(document.createTextNode(titles.get(o.listingId) || `#${o.id.slice(0, 8)}`));
      const badge = el('span', `mkt-badge ${o.status === 'delivered' ? 'ok' : o.status === 'cancelled' ? 'off' : 'wait'}`,
        statusLabels[o.status] || o.status);
      titleLine.appendChild(badge);
      info.appendChild(titleLine);
      let sub = `#${o.id.slice(0, 8)} · L$${o.totalPrice} · ${o.paymentRef || '未付款'}`;
      if (o.status === 'delivered') sub += d.inventorySynced ? ' · 库存已同步' : ` · 库存未同步${d.inventoryError ? `（${d.inventoryError}）` : ''}`;
      info.appendChild(el('div', 'mkt-sub', sub));
      row.appendChild(info);

      const actions = el('div', 'mkt-actions');
      if (o.status === 'paid' || o.status === 'delivering') {
        const deliver = el('button', 'mkt-btn', '投递');
        deliver.type = 'button';
        deliver.dataset.action = 'deliver';
        deliver.disabled = this.shopBusy;
        deliver.addEventListener('click', () => this._shopAct(shopEl, {
          url: `/ext/marketplace/orders/${encodeURIComponent(o.id)}/deliver`,
          toast: (order) => {
            const dd = (order.deliveries && order.deliveries[0]) || {};
            return `订单已投递 → Received Items（${dd.inventorySynced ? '库存已同步' : '库存待同步'}）`;
          },
        }));
        actions.appendChild(deliver);
      }
      if (o.status === 'delivered' && !d.inventorySynced) {
        const retry = el('button', 'mkt-btn', '重试写回');
        retry.type = 'button';
        retry.dataset.action = 'deliver';
        retry.disabled = this.shopBusy;
        retry.addEventListener('click', () => this._shopAct(shopEl, {
          url: `/ext/marketplace/orders/${encodeURIComponent(o.id)}/deliver`,
          toast: () => '已重新写回库存 Received Items',
        }));
        actions.appendChild(retry);
      }
      if (o.status === 'pending' || o.status === 'paid') {
        const cancel = el('button', 'mkt-btn danger', '取消');
        cancel.type = 'button';
        cancel.dataset.action = 'cancel';
        cancel.disabled = this.shopBusy;
        cancel.addEventListener('click', () => this._shopAct(shopEl, {
          url: `/ext/marketplace/orders/${encodeURIComponent(o.id)}/cancel`,
          toast: (order) => `订单已取消 · 沙盒钱包退回 L$${order.totalPrice}`,
        }));
        actions.appendChild(cancel);
      }
      if (actions.childElementCount) row.appendChild(actions);
      orderList.appendChild(row);
    }
    shopEl.appendChild(orderList);
  }

  async _shopAct(shopEl, { url, body = null, toast }) {
    if (this.shopBusy) return;
    this.shopBusy = true;
    shopEl?.querySelectorAll('.mkt-btn').forEach((b) => { b.disabled = true; });
    try {
      const res = await this._fetchJson(url, {
        method: 'POST',
        headers: body ? { 'Content-Type': 'application/json' } : {},
        body: body ? JSON.stringify(body) : undefined,
      });
      this.onToast(toast ? toast(res) : '操作成功', 4200);
    } catch (err) {
      const code = err.body && err.body.error;
      const detail = (err.body && (err.body.message || err.body.error)) || err.message || String(err);
      let msg = detail;
      if (code === 'insufficient_funds') msg = `沙盒余额不足（${detail}）`;
      else if (code === 'live_mode_unavailable') msg = 'live 模式未开放，仅支持沙盒购买';
      else if (code === 'listing_unlisted') msg = '该挂牌已下架';
      else if (code === 'order_not_deliverable' || code === 'order_not_cancellable') msg = `订单状态已变化（${detail}）`;
      this.onToast(`商城操作失败：${msg}`, 4600);
    } finally {
      this.shopBusy = false;
      await this._renderShop(shopEl);
    }
  }

  async _loadSummary(id, node, generation) {
    try {
      const resp = await fetch(`/ext/${encodeURIComponent(id)}/health`, { cache: 'no-store', headers: this._headers() });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const health = await resp.json();
      if (generation !== this.generation || !node.isConnected) return;
      node.textContent = health.summary ? `接口已连通：${health.summary}` : '接口已连通';
      node.classList.add('ok');
    } catch (err) {
      if (generation !== this.generation || !node.isConnected) return;
      node.textContent = `摘要读取失败：${err.message || err}`;
      node.classList.add('bad');
    }
  }

  _render() {
    if (!this.body) return;
    const data = this.data;
    if (!data) return;
    this.generation += 1;
    const gen = this.generation;
    this._clear();

    const core = data.core || [];
    const exts = data.extensions || [];

    this.body.appendChild(el('div', 'ext-section-title', `核心模块 · ${core.length} 个 · 必需（锁定，不可关闭）`));
    const coreList = el('div', 'ext-core-list');
    for (const c of core) coreList.appendChild(this._coreRow(c));
    this.body.appendChild(coreList);

    const running = exts.filter((e) => e.state === 'running').length;
    this.body.appendChild(el('div', 'ext-section-title',
      `可选扩展 · ${exts.length} 个已安装 · ${running} 个运行中（关闭开关 = 终止进程组）`));

    if (!exts.length) {
      this.body.appendChild(el('div', 'ext-placeholder',
        '未安装扩展。在仓库 extensions/ 目录放置带 manifest.json 的文件夹后重启宿主即可加载。'));
      return;
    }
    for (const ext of exts) {
      if (!ext.valid) {
        const card = this._extCard({ ...ext, state: 'invalid' });
        card.querySelector('.ext-state').textContent = '清单无效';
        card.querySelector('.ext-state-detail').textContent = '';
        const d = card.querySelector('.ext-detail');
        if (d) { d.textContent = ext.lastError || 'manifest.json 校验失败'; d.classList.add('bad'); }
        this.body.appendChild(card);
        continue;
      }
      this.body.appendChild(this._extCard(ext));
    }
    // running state may have changed while waiting for summaries; keep gen consistent
    void gen;
  }
}