// Native SL/Firestorm menu bar (reuse, not re-invention).
//
// The menu tree comes from `web/native-menu.json`, extracted by
// `tools/extract_native_menu.py` from sl-hybrid-viewer's XUI
// `menu_viewer.xml`. This module only renders the native structure; which
// entries are actually functional is decided by `resolve(item)` supplied by
// main.js (mapped onto Host capability / extension runtime / local browser
// features). Unmapped entries stay visible but disabled with a reason, exactly
// like a native menu with a feature that is not available in this session.

export function prettyNativeLabel(label) {
  return String(label || '')
    .replace(/\[APP_NAME\]/g, 'InRealm WebViewer')
    .replace(/\[SECOND_LIFE\]/g, 'Second Life')
    .replace(/^\[Membership\]$/, 'Membership')
    .trim();
}

export function nativeCommandKey(item) {
  const fn = item?.function || '';
  const param = item?.parameter || '';
  return param ? `${fn}:${param}` : fn;
}

export class NativeMenuBar {
  constructor({ root, resolve, onCommand }) {
    this.root = root;
    this.menusEl = root?.querySelector('#nativeMenus') || null;
    this.resolve = resolve || (() => null);
    this.onCommand = onCommand || (() => {});
    this.data = null;
    this._outsideBound = false;
    this._onDocClick = (ev) => {
      if (!this.root || !this.root.contains(ev.target)) this.closeAll();
    };
    this._onKey = (ev) => {
      if (ev.key === 'Escape') this.closeAll();
    };
  }

  setData(data) {
    this.data = data;
    this._renderTop();
  }

  setVisible(visible) {
    if (!this.root) return;
    this.root.classList.toggle('hidden', !visible);
    if (!visible) this.closeAll();
  }

  isVisible() {
    return !!this.root && !this.root.classList.contains('hidden');
  }

  closeAll() {
    if (!this.root) return;
    for (const wrap of this.root.querySelectorAll('.nm-top-wrap.open')) {
      wrap.classList.remove('open');
      wrap.querySelector('.nm-top')?.setAttribute('aria-expanded', 'false');
    }
    for (const sub of this.root.querySelectorAll('.nm-sub-wrap.open')) sub.classList.remove('open');
  }

  _renderTop() {
    if (!this.menusEl) return;
    this.menusEl.textContent = '';
    const menus = (this.data?.menus || []).filter((m) => m.visible !== false);
    for (const menu of menus) {
      const wrap = document.createElement('div');
      wrap.className = 'nm-top-wrap';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nm-top';
      btn.dataset.menu = menu.name;
      btn.textContent = prettyNativeLabel(menu.label || menu.name);
      btn.setAttribute('aria-haspopup', 'true');
      btn.setAttribute('aria-expanded', 'false');
      const drop = document.createElement('div');
      drop.className = 'nm-drop';
      drop.setAttribute('role', 'menu');
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const willOpen = !wrap.classList.contains('open');
        this.closeAll();
        if (willOpen) {
          drop.textContent = '';
          this._renderItems(drop, menu.items || [], menu.name);
          wrap.classList.add('open');
          btn.setAttribute('aria-expanded', 'true');
        }
      });
      wrap.append(btn, drop);
      this.menusEl.appendChild(wrap);
    }
    if (!this._outsideBound) {
      this._outsideBound = true;
      document.addEventListener('click', this._onDocClick);
      document.addEventListener('keydown', this._onKey);
    }
  }

  _renderItems(container, items, parentPath) {
    for (const item of items) {
      if (!item) continue;
      if (item.type === 'separator') {
        const sep = document.createElement('div');
        sep.className = 'nm-sep';
        sep.setAttribute('role', 'separator');
        container.appendChild(sep);
        continue;
      }
      if (item.type === 'submenu') {
        const wrap = document.createElement('div');
        wrap.className = 'nm-sub-wrap';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'nm-item nm-parent';
        btn.dataset.itemName = item.name || '';
        const label = document.createElement('span');
        label.className = 'nm-label';
        label.textContent = prettyNativeLabel(item.label || item.name);
        const arrow = document.createElement('span');
        arrow.className = 'nm-arrow';
        arrow.textContent = '▸';
        btn.append(label, arrow);
        const sub = document.createElement('div');
        sub.className = 'nm-sub';
        this._renderItems(sub, item.items || [], `${parentPath}/${item.name || ''}`);
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const willOpen = !wrap.classList.contains('open');
          for (const other of wrap.parentElement?.querySelectorAll('.nm-sub-wrap.open') || []) {
            if (other !== wrap) other.classList.remove('open');
          }
          wrap.classList.toggle('open', willOpen);
        });
        wrap.append(btn, sub);
        container.appendChild(wrap);
        continue;
      }

      // call / check leaf
      const res = this.resolve(item, parentPath || '') || {};
      const enabled = !!res.enabled;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nm-item';
      btn.dataset.nativeCommand = nativeCommandKey(item);
      btn.dataset.itemName = item.name || '';
      btn.dataset.enabled = enabled ? 'true' : 'false';
      if (item.type === 'check') btn.dataset.checkable = 'true';
      const checked = !!res.checked;
      if (checked) btn.classList.add('checked');
      btn.disabled = !enabled;
      btn.title = enabled ? '' : (res.reason || '尚未接通到 WebViewer 能力层');
      btn.dataset.reason = enabled ? '' : (res.reason || '尚未接通到 WebViewer 能力层');
      const tick = document.createElement('span');
      tick.className = 'nm-check';
      tick.textContent = item.type === 'check' ? (checked ? '✓' : '') : '';
      const label = document.createElement('span');
      label.className = 'nm-label';
      label.textContent = prettyNativeLabel(item.label || item.name);
      const tail = document.createElement('span');
      tail.className = 'nm-tail';
      if (enabled) {
        tail.textContent = item.shortcut || '';
      } else {
        tail.textContent = '未接通';
      }
      if (!enabled) btn.classList.add('nm-disabled');
      btn.append(tick, label, tail);
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (!enabled) return;
        this.closeAll();
        this.onCommand(item, res, parentPath || '');
      });
      container.appendChild(btn);
    }
  }
}
