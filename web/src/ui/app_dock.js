// Side app drawer + bottom shortcut dock (phone-style launcher for Viewer modules).
//
// * The side drawer (right edge, drag/swipe or click the tab) lists every
//   function module like a phone app drawer.
// * Drag a module out of the drawer onto the bottom dock to pin it as a
//   shortcut; the shortcut snaps into the nearest dock slot with a magnetic
//   animation.
// * Drag dock shortcuts horizontally to reorder (snap to the nearest slot);
//   drag one far above the dock to remove it.
// * Pinned shortcuts persist in localStorage (`wv_dock_shortcuts_v1`).

export const APP_MODULES = [
  { id: 'sl_login', name: 'SL 登录', icon: '🌐', color: '#4fd1c5', desc: '真实 SL 登录 / 入区', dockLabel: 'SL 登录' },
  { id: 'chat', name: '聊天', icon: '💬', color: '#63b3ed', desc: '本地聊天 / IM', dockLabel: '聊天' },
  { id: 'pocket', name: '挂机模式', icon: '💤', color: '#f6ad55', desc: '停止 3D 渲染 · 省电', dockLabel: '挂机' },
  { id: 'extensions', name: '扩展管理', icon: '🧩', color: '#68d391', desc: 'SL 功能模块插件', dockLabel: '扩展' },
  { id: 'snapshot', name: '拍照快照', icon: '📸', color: '#f687b3', desc: '保存当前 3D 画面 PNG', dockLabel: '快照' },
  { id: 'coords', name: '坐标显示', icon: '📍', color: '#b794f4', desc: '显示 / 隐藏 HUD 坐标', dockLabel: '坐标' },
  { id: 'hide_ui', name: '隐藏界面', icon: '👁', color: '#90cdf4', desc: '隐藏 HUD（Alt+H 恢复）', dockLabel: '隐 UI' },
  { id: 'inventory', name: '库存', icon: '🎒', color: '#f6e05e', desc: 'Inventory 扩展', dockLabel: '库存' },
  { id: 'social', name: '社交', icon: '👥', color: '#fc8181', desc: '好友 / 群聊', dockLabel: '社交' },
  { id: 'marketplace', name: '市场', icon: '🛒', color: '#4fd1c5', desc: 'Marketplace 沙盒', dockLabel: '市场' },
  { id: 'media', name: '音乐 / 媒体', icon: '🎵', color: '#f687b3', desc: '地块音频流', dockLabel: '音乐' },
  { id: 'ai-copilot', name: 'AI 副驾', icon: '🤖', color: '#b794f4', desc: '只读摘要 / 交互推荐', dockLabel: '副驾' },
];

export const DEFAULT_DOCK = ['sl_login', 'chat', 'pocket', 'extensions'];
export const DOCK_STORAGE_KEY = 'wv_dock_shortcuts_v1';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

function moduleById(id) {
  return APP_MODULES.find((m) => m.id === id) || null;
}

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function iconStyle(el, color) {
  el.style.background = `linear-gradient(145deg, ${color}55, rgba(10, 18, 26, 0.92))`;
  el.style.borderColor = `${color}99`;
  el.style.setProperty('--app-color', color);
}

export class AppDock {
  constructor({ onAction = () => {}, onOpenChange = () => {}, storage = null } = {}) {
    this.onAction = onAction;
    this.onOpenChange = onOpenChange;
    this.storage = storage === null ? (() => { try { return window.localStorage; } catch (_) { return null; } })() : storage;
    this.dockEl = document.getElementById('appDock');
    this.tabEl = document.getElementById('appDrawerTab');
    this.drawerEl = document.getElementById('appDrawer');
    this.gridEl = document.getElementById('appGrid');
    this.closeBtn = document.getElementById('appDrawerClose');
    this.headEl = this.drawerEl?.querySelector('.app-drawer-head') || null;

    this.visible = true;
    this.open = false;
    this.items = this._load();
    this._badgeCache = {};
    this._suppressClickUntil = 0;
    this._lastSnap = null;
    this._drag = null;
    this._drawerSwiping = false;
    this._marker = document.getElementById('dockInsertMarker');
    this._removeHint = document.getElementById('dockRemoveHint');

    this._bindEvents();
    this._renderAll();
    this._setTabExpanded(false);
  }

  // ---- persistence ----
  _load() {
    try {
      const raw = this.storage?.getItem(DOCK_STORAGE_KEY);
      if (raw == null) return [...DEFAULT_DOCK];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [...DEFAULT_DOCK];
      const seen = new Set();
      const out = [];
      for (const id of parsed) {
        if (typeof id === 'string' && moduleById(id) && !seen.has(id)) {
          seen.add(id);
          out.push(id);
        }
      }
      return out;
    } catch (_) {
      return [...DEFAULT_DOCK];
    }
  }

  _save() {
    try { this.storage?.setItem(DOCK_STORAGE_KEY, JSON.stringify(this.items)); } catch (_) { /* private mode */ }
  }

  // ---- badge cache (dock/grid rebuilds must not reset SL/ext/pocket badges) ----
  _captureBadges() {
    const sl = document.querySelector('#slBadge, .js-sl-badge');
    if (sl) {
      this._badgeCache.slText = sl.textContent;
      this._badgeCache.slOn = sl.classList.contains('sl-on');
      this._badgeCache.slIn = sl.classList.contains('sl-in');
    }
    const ext = document.querySelector('#extCount, .js-ext-count');
    if (ext) this._badgeCache.extText = ext.textContent;
    const ps = document.getElementById('pocketState');
    if (ps) this._badgeCache.pocketState = ps.textContent;
    const pl = document.getElementById('pocketLabel');
    if (pl) this._badgeCache.pocketLabel = pl.textContent;
  }

  _restoreBadges() {
    const c = this._badgeCache;
    for (const el of document.querySelectorAll('#slBadge, .js-sl-badge')) {
      if (c.slText !== undefined) el.textContent = c.slText;
      el.classList.toggle('sl-on', !!c.slOn);
      el.classList.toggle('sl-in', !!c.slIn);
    }
    for (const el of document.querySelectorAll('#extCount, .js-ext-count')) {
      if (c.extText !== undefined) el.textContent = c.extText;
    }
    const ps = document.getElementById('pocketState');
    if (ps && c.pocketState !== undefined) ps.textContent = c.pocketState;
    const pl = document.getElementById('pocketLabel');
    if (pl && c.pocketLabel !== undefined) pl.textContent = c.pocketLabel;
  }

  // ---- rendering ----
  _renderAll() {
    this._captureBadges();
    this._renderDock();
    this._renderGrid();
    this._restoreBadges();
  }

  _makeBadge(moduleId, container) {
    const cache = this._badgeCache;
    if (moduleId === 'sl_login') {
      const b = makeEl('span', 'dock-badge js-sl-badge', cache.slText ?? '未登录');
      b.id = 'slBadge';
      b.classList.toggle('sl-on', !!cache.slOn);
      b.classList.toggle('sl-in', !!cache.slIn);
      container.appendChild(b);
    } else if (moduleId === 'extensions') {
      const b = makeEl('span', 'dock-badge js-ext-count', cache.extText ?? '—');
      b.id = 'extCount';
      container.appendChild(b);
    } else if (moduleId === 'pocket') {
      const b = makeEl('span', 'dock-badge', cache.pocketState ?? 'GPU 0');
      b.id = 'pocketState';
      container.appendChild(b);
    }
  }

  _renderDock() {
    if (!this.dockEl) return;
    this.dockEl.textContent = '';
    if (!this.items.length) {
      this.dockEl.appendChild(makeEl('div', 'dock-empty', '拖动模块到这里 · 生成底部快捷方式'));
      return;
    }
    for (const id of this.items) {
      const m = moduleById(id);
      if (!m) continue;
      const btn = makeEl('button', 'dock-item');
      btn.type = 'button';
      btn.dataset.appId = id;
      btn.draggable = false;
      btn.title = `${m.name} · ${m.desc}`;
      btn.setAttribute('aria-label', `${m.name}（可拖动排序）`);
      if (id === 'sl_login') btn.id = 'btnSlLogin';
      else if (id === 'extensions') btn.id = 'btnExtensions';
      else if (id === 'pocket') btn.id = 'btnPocket';
      const icon = makeEl('span', 'dock-icon', m.icon);
      iconStyle(icon, m.color);
      this._makeBadge(id, icon);
      const label = makeEl('span', 'dock-label', m.dockLabel || m.name);
      if (id === 'pocket') {
        label.id = 'pocketLabel';
        if (this._badgeCache.pocketLabel !== undefined) label.textContent = this._badgeCache.pocketLabel;
      }
      btn.append(icon, label);
      this.dockEl.appendChild(btn);
    }
  }

  _renderGrid() {
    if (!this.gridEl) return;
    this.gridEl.textContent = '';
    for (const m of APP_MODULES) {
      const btn = makeEl('button', 'app-item');
      btn.type = 'button';
      btn.dataset.appId = m.id;
      btn.draggable = false;
      btn.title = `${m.name} · ${m.desc}（拖到底部快捷栏）`;
      btn.classList.toggle('pinned', this.items.includes(m.id));
      const icon = makeEl('span', 'app-icon', m.icon);
      iconStyle(icon, m.color);
      if (m.id === 'sl_login') {
        const b = makeEl('span', 'app-badge js-sl-badge dock-badge', this._badgeCache.slText ?? '未登录');
        b.classList.toggle('sl-on', !!this._badgeCache.slOn);
        b.classList.toggle('sl-in', !!this._badgeCache.slIn);
        icon.appendChild(b);
      } else if (m.id === 'extensions') {
        icon.appendChild(makeEl('span', 'app-badge js-ext-count dock-badge', this._badgeCache.extText ?? '—'));
      }
      const name = makeEl('span', 'app-name', m.name);
      const desc = makeEl('span', 'app-desc', m.desc);
      btn.append(icon, name, desc);
      this.gridEl.appendChild(btn);
    }
  }

  // ---- drawer open / close / swipe ----
  _setDrawerOpenState(open) {
    this.open = !!open;
    if (!this.drawerEl) return;
    this.drawerEl.classList.toggle('open', this.open);
    this.drawerEl.setAttribute('aria-hidden', this.open ? 'false' : 'true');
    this.tabEl?.classList.toggle('active', this.open);
    this._setTabExpanded(this.open);
  }

  _setTabExpanded(open) {
    this.tabEl?.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  openDrawer() {
    if (this.open || !this.visible) return;
    this._setDrawerOpenState(true);
    this.onOpenChange(true);
  }

  closeDrawer() {
    if (!this.open) return;
    this.drawerEl?.classList.remove('dragging');
    if (this.drawerEl) this.drawerEl.style.cssText = '';
    this._setDrawerOpenState(false);
    this.onOpenChange(false);
  }

  toggleDrawer() {
    if (this.open) this.closeDrawer(); else this.openDrawer();
  }

  isDrawerOpen() { return this.open; }
  isVisible() { return this.visible; }

  setVisible(show) {
    this.visible = !!show;
    this.tabEl?.classList.toggle('hidden', !this.visible);
    this.dockEl?.classList.toggle('hidden', !this.visible);
    if (!this.visible) {
      this.closeDrawer();
      this.drawerEl?.classList.add('app-disabled');
    } else {
      this.drawerEl?.classList.remove('app-disabled');
    }
  }

  _startDrawerSwipe(ev, mode) {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    if (mode === 'open' && this.open) return;
    if (mode === 'close' && !this.open) return;
    if (ev.target.closest?.('button') && mode === 'close') return;
    const startX = ev.clientX;
    const startY = ev.clientY;
    const startT = now();
    const width = this.drawerEl?.offsetWidth || 340;
    let active = false;
    let progress = mode === 'open' ? 0 : 1;

    const move = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      if (!active) {
        if (Math.hypot(dx, dy) < 7) return;
        if (mode === 'open' && Math.abs(dy) > Math.abs(dx) * 1.25) return; // treat as vertical intent
        active = true;
        this._drawerSwiping = true;
        this.drawerEl?.classList.add('dragging');
        if (mode === 'open') {
          this.drawerEl?.classList.add('open');
          this.drawerEl?.setAttribute('aria-hidden', 'false');
        }
        if (e.cancelable) e.preventDefault();
      }
      progress = mode === 'open' ? clamp(-dx / width, 0, 1) : clamp(1 - dx / width, 0, 1);
      if (this.drawerEl) {
        this.drawerEl.style.transform = `translateX(${(1 - progress) * 100}%)`;
        this.drawerEl.style.opacity = String(0.55 + progress * 0.45);
      }
    };

    const finish = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', finish);
      document.removeEventListener('pointercancel', finish);
      if (!active) {
        if (mode === 'open' && e.type === 'pointerup') {
          this._suppressClickUntil = now() + 380;
          this.openDrawer();
        }
        return;
      }
      this._drawerSwiping = false;
      this._suppressClickUntil = now() + 380;
      const dt = Math.max(1, now() - startT);
      const velocity = (e.clientX - startX) / dt; // px/ms
      let shouldOpen;
      if (mode === 'open') shouldOpen = progress > 0.28 || velocity < -0.35;
      else shouldOpen = !(progress < 0.72 || velocity > 0.35);
      this.drawerEl?.classList.remove('dragging');
      if (this.drawerEl) {
        this.drawerEl.style.transform = '';
        this.drawerEl.style.opacity = '';
      }
      if (shouldOpen) {
        if (!this.open) {
          this._setDrawerOpenState(true);
          this.onOpenChange(true);
        } else {
          this._setDrawerOpenState(true);
        }
      } else if (this.open) {
        this.closeDrawer();
      } else {
        this._setDrawerOpenState(false);
      }
    };

    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', finish);
    document.addEventListener('pointercancel', finish);
  }

  // ---- ghost / snap helpers ----
  _createGhost(module, x, y) {
    const g = makeEl('div', 'app-drag-ghost');
    g.dataset.module = module.id;
    const icon = makeEl('span', 'ghost-icon', module.icon);
    iconStyle(icon, module.color);
    const label = makeEl('span', 'ghost-label', module.name);
    g.append(icon, label);
    g.style.left = `${x}px`;
    g.style.top = `${y}px`;
    document.body.appendChild(g);
    return g;
  }

  _moveGhost(ghost, x, y, overDock) {
    if (!ghost) return;
    ghost.style.left = `${x}px`;
    ghost.style.top = `${y}px`;
    ghost.classList.toggle('over-dock', !!overDock);
  }

  _animateGhostBack(ghost, targetRect) {
    if (!ghost) return;
    const gr = ghost.getBoundingClientRect();
    const dx = targetRect.left + targetRect.width / 2 - (gr.left + gr.width / 2);
    const dy = targetRect.top + targetRect.height / 2 - (gr.top + gr.height / 2);
    const remove = () => ghost.remove();
    if (typeof ghost.animate === 'function') {
      ghost.classList.add('returning');
      const anim = ghost.animate([
        { transform: 'translate(-50%, -50%) scale(1.04)', opacity: 1 },
        { transform: `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px)) scale(0.55)`, opacity: 0.2 },
      ], { duration: 240, easing: 'cubic-bezier(.3,.7,.3,1)' });
      anim.onfinish = remove;
      setTimeout(remove, 380);
    } else {
      remove();
    }
  }

  _dockRect() {
    return this.dockEl?.getBoundingClientRect() || { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
  }

  _isOverDock(x, y) {
    const r = this._dockRect();
    if (r.width <= 0 || r.height <= 0) return false;
    return x >= r.left - 54 && x <= r.right + 54 && y >= r.top - 48 && y <= r.bottom + 46;
  }

  _isRemoveZone(x, y) {
    const r = this._dockRect();
    return y < r.top - 66 || x < r.left - 96 || x > r.right + 96;
  }

  _insertIndex(x, excludeId = null) {
    const btns = [...(this.dockEl?.querySelectorAll('.dock-item') || [])]
      .filter((b) => b.dataset.appId !== excludeId);
    if (!btns.length) return 0;
    for (let i = 0; i < btns.length; i += 1) {
      const r = btns[i].getBoundingClientRect();
      if (x < r.left + r.width / 2) return i;
    }
    return btns.length;
  }

  _showDockMarker(index, excludeId = null) {
    if (!this._marker || !this.dockEl) return;
    const btns = [...this.dockEl.querySelectorAll('.dock-item')].filter((b) => b.dataset.appId !== excludeId);
    const dockRect = this._dockRect();
    let x;
    if (!btns.length) {
      x = dockRect.left + 18;
    } else if (index <= 0) {
      x = btns[0].getBoundingClientRect().left - 6;
    } else if (index >= btns.length) {
      x = btns[btns.length - 1].getBoundingClientRect().right + 6;
    } else {
      x = (btns[index - 1].getBoundingClientRect().right + btns[index].getBoundingClientRect().left) / 2;
    }
    this._marker.classList.remove('hidden');
    this._marker.style.left = `${Math.round(x) - 2}px`;
    this._marker.style.top = `${Math.round(dockRect.top) + 9}px`;
    this._marker.style.height = `${Math.max(24, Math.round(dockRect.height) - 18)}px`;
  }

  _hideDockMarker() {
    this._marker?.classList.add('hidden');
  }

  _showRemoveHint(show) {
    this._removeHint?.classList.toggle('hidden', !show);
  }

  _animateSnapIn(moduleId, fromRect, action) {
    const btn = this.dockEl?.querySelector(`.dock-item[data-app-id="${moduleId}"]`);
    const idx = this.items.indexOf(moduleId);
    this._lastSnap = { action, moduleId, index: idx, at: Date.now(), items: [...this.items] };
    if (this.dockEl) this.dockEl.dataset.lastSnap = `${action}:${moduleId}@${idx}`;
    if (!btn || !fromRect) return;
    const r = btn.getBoundingClientRect();
    const dx = fromRect.left + fromRect.width / 2 - (r.left + r.width / 2);
    const dy = fromRect.top + fromRect.height / 2 - (r.top + r.height / 2);
    if (typeof btn.animate === 'function') {
      btn.animate([
        { transform: `translate(${dx}px, ${dy}px) scale(0.72)`, opacity: 0.7, filter: 'brightness(1.45)' },
        { transform: 'translate(0px, -5px) scale(1.12)', opacity: 1, filter: 'brightness(1.18)', offset: 0.7 },
        { transform: 'translate(0px, 0px) scale(1)', opacity: 1, filter: 'brightness(1)' },
      ], { duration: 420, easing: 'cubic-bezier(.2,.85,.25,1.15)' });
    }
  }

  // ---- dragging modules out of the drawer ----
  _onGridPointerDown(ev) {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    const item = ev.target.closest?.('.app-item');
    if (!item) return;
    const moduleId = item.dataset.appId;
    const module = moduleById(moduleId);
    if (!module) return;
    const srcRect = item.getBoundingClientRect();
    const startX = ev.clientX;
    const startY = ev.clientY;
    let started = false;
    let ghost = null;
    let markerIdx = null;

    const move = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      if (!started) {
        if (Math.hypot(e.clientX - startX, e.clientY - startY) < 7) return;
        started = true;
        this._drag = { kind: 'app', moduleId };
        ghost = this._createGhost(module, e.clientX, e.clientY);
        document.body.classList.add('app-dragging');
        this.dockEl?.classList.add('drop-active');
        this._suppressClickUntil = now() + 650;
        if (e.cancelable) e.preventDefault();
      }
      const over = this._isOverDock(e.clientX, e.clientY);
      this._moveGhost(ghost, e.clientX, e.clientY, over);
      if (over) {
        const idx = this._insertIndex(e.clientX, moduleId);
        if (idx !== markerIdx) {
          markerIdx = idx;
          this._showDockMarker(idx, moduleId);
        }
      } else if (markerIdx !== null) {
        markerIdx = null;
        this._hideDockMarker();
      }
    };

    const finish = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', finish);
      document.removeEventListener('pointercancel', finish);
      if (!started) return;
      this._suppressClickUntil = now() + 500;
      this.dockEl?.classList.remove('drop-active');
      this._hideDockMarker();
      this._showRemoveHint(false);
      document.body.classList.remove('app-dragging');
      const over = e.type === 'pointerup' && this._isOverDock(e.clientX, e.clientY);
      const ghostRect = ghost?.getBoundingClientRect();
      if (over && ghost) {
        const idx = this._insertIndex(e.clientX, moduleId);
        const before = this.items.indexOf(moduleId);
        if (before >= 0) this.items.splice(before, 1);
        const insertAt = clamp(idx, 0, this.items.length);
        this.items.splice(insertAt, 0, moduleId);
        this._save();
        this._renderAll();
        ghost.remove();
        this._animateSnapIn(moduleId, ghostRect, before >= 0 ? 'reorder' : 'add');
      } else if (ghost) {
        this._animateGhostBack(ghost, srcRect);
      }
      this._drag = null;
    };

    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', finish);
    document.addEventListener('pointercancel', finish);
  }

  // ---- dragging / reordering / removing dock shortcuts ----
  _onDockPointerDown(ev) {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    const btn = ev.target.closest?.('.dock-item');
    if (!btn) return;
    const moduleId = btn.dataset.appId;
    const module = moduleById(moduleId);
    if (!module) return;
    const startX = ev.clientX;
    const startY = ev.clientY;
    let started = false;
    let ghost = null;
    let markerIdx = null;
    let removing = false;

    const move = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      if (!started) {
        if (Math.hypot(e.clientX - startX, e.clientY - startY) < 7) return;
        started = true;
        this._drag = { kind: 'dock', moduleId };
        ghost = this._createGhost(module, e.clientX, e.clientY);
        btn.classList.add('dock-dragging-source');
        document.body.classList.add('app-dragging', 'dock-reordering');
        this.dockEl?.classList.add('drop-active');
        this._suppressClickUntil = now() + 650;
        if (e.cancelable) e.preventDefault();
      }
      removing = this._isRemoveZone(e.clientX, e.clientY);
      this._moveGhost(ghost, e.clientX, e.clientY, !removing);
      this.dockEl?.classList.toggle('remove-active', removing);
      this._showRemoveHint(removing);
      if (removing) {
        markerIdx = null;
        this._hideDockMarker();
        ghost.classList.add('remove');
      } else {
        ghost.classList.remove('remove');
        const idx = this._insertIndex(e.clientX, moduleId);
        if (idx !== markerIdx) {
          markerIdx = idx;
          this._showDockMarker(idx, moduleId);
        }
      }
    };

    const finish = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', finish);
      document.removeEventListener('pointercancel', finish);
      if (!started) return;
      this._suppressClickUntil = now() + 500;
      this.dockEl?.classList.remove('drop-active', 'remove-active');
      this._hideDockMarker();
      this._showRemoveHint(false);
      document.body.classList.remove('app-dragging', 'dock-reordering');
      const ghostRect = ghost?.getBoundingClientRect();
      if (removing && e.type === 'pointerup') {
        const at = this.items.indexOf(moduleId);
        if (at >= 0) this.items.splice(at, 1);
        this._save();
        this._renderAll();
        ghost?.remove();
        this._lastSnap = { action: 'remove', moduleId, index: at, at: Date.now(), items: [...this.items] };
        if (this.dockEl) this.dockEl.dataset.lastSnap = `remove:${moduleId}@${at}`;
      } else if (ghost) {
        const target = markerIdx ?? this._insertIndex(e.clientX, moduleId);
        const at = this.items.indexOf(moduleId);
        if (at >= 0) this.items.splice(at, 1);
        this.items.splice(clamp(target, 0, this.items.length), 0, moduleId);
        this._save();
        this._renderAll();
        ghost.remove();
        this._animateSnapIn(moduleId, ghostRect, 'reorder');
      }
      this._drag = null;
    };

    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', finish);
    document.addEventListener('pointercancel', finish);
  }

  // ---- events ----
  _bindEvents() {
    this.tabEl?.addEventListener('pointerdown', (ev) => this._startDrawerSwipe(ev, 'open'));
    this.tabEl?.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (now() < this._suppressClickUntil) return;
      this.toggleDrawer();
    });
    this.closeBtn?.addEventListener('click', () => this.closeDrawer());
    this.drawerEl?.addEventListener('pointerdown', (ev) => {
      if (ev.target.closest?.('button')) return;
      if (!ev.target.closest?.('.app-item')) this._startDrawerSwipe(ev, 'close');
    });
    this.gridEl?.addEventListener('pointerdown', (ev) => this._onGridPointerDown(ev));
    this.dockEl?.addEventListener('pointerdown', (ev) => this._onDockPointerDown(ev));
    document.addEventListener('click', (ev) => {
      const app = ev.target.closest?.('.app-item');
      if (app && this.gridEl?.contains(app)) {
        const appId = app.dataset.appId;
        if (now() < this._suppressClickUntil) {
          ev.preventDefault();
          ev.stopPropagation();
          return;
        }
        if (moduleById(appId)) {
          this.closeDrawer();
          this.onAction(appId);
        }
        return;
      }
      const dockBtn = ev.target.closest?.('.dock-item');
      if (dockBtn && this.dockEl?.contains(dockBtn)) {
        const appId = dockBtn.dataset.appId;
        if (now() < this._suppressClickUntil) {
          ev.preventDefault();
          ev.stopPropagation();
          return;
        }
        if (moduleById(appId)) this.onAction(appId);
      }
    });
    document.addEventListener('dragstart', (ev) => {
      if (ev.target.closest?.('.app-item, .dock-item, .app-drawer')) ev.preventDefault();
    });
  }

  // ---- debug / test API ----
  state() {
    return {
      visible: this.visible,
      open: this.open,
      items: [...this.items],
      modules: APP_MODULES.map((m) => m.id),
      dragging: !!this._drag,
      lastSnap: this._lastSnap ? { ...this._lastSnap, items: [...this._lastSnap.items] } : null,
    };
  }
}
