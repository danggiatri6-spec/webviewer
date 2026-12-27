// Input capture for Player mode: desktop pointer-lock FPS controls plus a
// mobile touch joystick / drag-look. Produces movement intents (sent to the
// host as `input` messages) and edge-triggered player actions:
//   touch (E / left click), sit-stand (X), pay (P), chat (Enter)
// No movement or interaction outcome is computed here — the host is authoritative.

const LOOK_SENSITIVITY = 0.0022; // rad per CSS pixel (desktop)

export class PlayerInput {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.onInteract = options.onInteract || (() => {});
    this.keys = new Set();
    this.lookDyaw = 0;
    this.lookDpitch = 0;
    this.jumpPending = false;
    this.flyPending = false; // debug fly (not bound in the Player UI)
    this.touchPending = false;
    this.sitPending = false;
    this.payPending = false;
    this.chatPending = false;
    this.enabled = false;
    this.pointerLocked = false;
    this.isTouch = matchMedia('(pointer: coarse)').matches || 'ontouchstart' in window;

    // Touch state
    this.joyVec = { x: 0, y: 0 }; // x: strafe (-1..1), y: forward (-1..1) already inverted
    this.touchVertical = 0;
    this._joyPointer = null;
    this._lookPointer = null;
    this._lookLast = { x: 0, y: 0 };
    this._joyOrigin = { x: 0, y: 0 };

    this._bindKeyboard();
    this._bindPointerLock();
    if (this.isTouch) this._bindTouch();
  }

  _bindKeyboard() {
    window.addEventListener('keydown', (e) => {
      // Never steal keys while the player is typing in a form field (chat / pay).
      const el = document.activeElement;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) return;
      if (e.repeat) {
        if (['Space', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.code)) e.preventDefault();
        return;
      }
      if (!this.enabled) return;
      this.keys.add(e.code);
      if (e.code === 'Space') {
        this.jumpPending = true;
        e.preventDefault();
      }
      if (e.code === 'KeyE') this.touchPending = true;
      if (e.code === 'KeyX') this.sitPending = true;
      if (e.code === 'KeyP') this.payPending = true;
      if (e.code === 'Enter' || e.code === 'NumpadEnter') {
        this.chatPending = true;
        e.preventDefault();
      }
      if (e.code === 'KeyF') this.flyPending = true; // debug only: not advertised in the UI
      if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.code)) e.preventDefault();
    });
    window.addEventListener('keyup', (e) => {
      this.keys.delete(e.code);
    });
    window.addEventListener('blur', () => {
      this.keys.clear();
      this.joyVec.x = 0;
      this.joyVec.y = 0;
      this.touchVertical = 0;
    });
  }

  _bindPointerLock() {
    if (this.isTouch) return;
    document.addEventListener('pointerlockchange', () => {
      this.pointerLocked = document.pointerLockElement === this.canvas;
      this.onInteract(this.pointerLocked);
    });
    document.addEventListener('mousemove', (e) => {
      if (!this.pointerLocked || !this.enabled) return;
      // mouse right (dx>0) → turn clockwise → yaw decreases (yaw is CCW positive)
      this.lookDyaw += -e.movementX * LOOK_SENSITIVITY;
      this.lookDpitch += -e.movementY * LOOK_SENSITIVITY;
    });
    // Left click while pointer-locked = touch what the crosshair points at.
    document.addEventListener('mousedown', (e) => {
      if (!this.pointerLocked || !this.enabled) return;
      if (e.button === 0) this.touchPending = true;
    });
  }

  requestPointerLock() {
    if (this.isTouch) return;
    const p = this.canvas.requestPointerLock?.();
    if (p && typeof p.catch === 'function') p.catch(() => {});
  }

  setEnabled(v) {
    this.enabled = v;
  }

  _bindTouch() {
    const joyBase = document.getElementById('joyBase');
    const joyKnob = document.getElementById('joyKnob');
    if (joyBase) {
      const pad = (e) => {
        if (this._joyPointer !== null) return;
        const t = e.changedTouches[0];
        this._joyPointer = t.identifier;
        const r = joyBase.getBoundingClientRect();
        this._joyOrigin = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        this._updateJoy(t, joyKnob);
        e.preventDefault();
      };
      joyBase.addEventListener('touchstart', pad, { passive: false });
      joyBase.addEventListener('touchmove', (e) => {
        for (const t of e.changedTouches) {
          if (t.identifier === this._joyPointer) {
            this._updateJoy(t, joyKnob);
            e.preventDefault();
          }
        }
      }, { passive: false });
      const end = (e) => {
        for (const t of e.changedTouches) {
          if (t.identifier === this._joyPointer) {
            this._joyPointer = null;
            this.joyVec.x = 0;
            this.joyVec.y = 0;
            if (joyKnob) joyKnob.style.transform = '';
            e.preventDefault();
          }
        }
      };
      joyBase.addEventListener('touchend', end, { passive: false });
      joyBase.addEventListener('touchcancel', end, { passive: false });
    }

    // Right side of the screen: drag to look.
    window.addEventListener('touchstart', (e) => {
      if (!this.enabled) return;
      for (const t of e.changedTouches) {
        if (t.target.closest && t.target.closest('#joyBase, #touchActions')) continue;
        if (this._lookPointer === null) {
          this._lookPointer = t.identifier;
          this._lookLast = { x: t.clientX, y: t.clientY };
        }
      }
    }, { passive: true });
    window.addEventListener('touchmove', (e) => {
      if (!this.enabled) return;
      for (const t of e.changedTouches) {
        if (t.identifier === this._lookPointer) {
          const dx = t.clientX - this._lookLast.x;
          const dy = t.clientY - this._lookLast.y;
          this._lookLast = { x: t.clientX, y: t.clientY };
          this.lookDyaw += -dx * 0.0042;
          this.lookDpitch += -dy * 0.0042;
          e.preventDefault();
        }
      }
    }, { passive: false });
    const lookEnd = (e) => {
      for (const t of e.changedTouches) {
        if (t.identifier === this._lookPointer) this._lookPointer = null;
      }
    };
    window.addEventListener('touchend', lookEnd, { passive: true });
    window.addEventListener('touchcancel', lookEnd, { passive: true });

    const hold = (id, on, off) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener('touchstart', (e) => { on(); e.preventDefault(); }, { passive: false });
      el.addEventListener('touchend', (e) => { off(); e.preventDefault(); }, { passive: false });
      el.addEventListener('touchcancel', () => off());
    };
    hold('btnJump', () => { this.jumpPending = true; }, () => {});
    const tap = (id, fn) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener('touchstart', (e) => { fn(); e.preventDefault(); }, { passive: false });
      el.addEventListener('click', (e) => { fn(); e.preventDefault(); });
    };
    tap('btnTouch', () => { this.touchPending = true; });
    tap('btnSit', () => { this.sitPending = true; });
    tap('btnPay', () => { this.payPending = true; });
    tap('btnChat', () => { this.chatPending = true; });
  }

  _updateJoy(t, knob) {
    const dx = t.clientX - this._joyOrigin.x;
    const dy = t.clientY - this._joyOrigin.y;
    const max = 52;
    const len = Math.hypot(dx, dy);
    const clamped = Math.min(1, len / max);
    const nx = len > 0 ? (dx / len) * clamped : 0;
    const ny = len > 0 ? (dy / len) * clamped : 0;
    this.joyVec.x = nx;
    this.joyVec.y = -ny; // up = forward
    if (knob) knob.style.transform = `translate(${nx * max}px, ${ny * max}px)`;
  }

  // Sample current intent and reset accumulated look deltas / edge triggers.
  sample(flying) {
    let forward = 0;
    let strafe = 0;
    if (!this.isTouch) {
      const k = this.keys;
      if (k.has('KeyW') || k.has('ArrowUp')) forward += 1;
      if (k.has('KeyS') || k.has('ArrowDown')) forward -= 1;
      if (k.has('KeyD') || k.has('ArrowRight')) strafe += 1;
      if (k.has('KeyA') || k.has('ArrowLeft')) strafe -= 1;
    } else {
      forward += this.joyVec.y;
      strafe += this.joyVec.x;
    }
    forward = Math.max(-1, Math.min(1, forward));
    strafe = Math.max(-1, Math.min(1, strafe));
    const run = this.isTouch ? Math.hypot(forward, strafe) > 0.92 : (this.keys.has('ShiftLeft') || this.keys.has('ShiftRight'));

    let vertical = 0;
    if (flying) {
      if (!this.isTouch) {
        if (this.keys.has('Space')) vertical += 1;
        if (this.keys.has('KeyC') || this.keys.has('ControlLeft') || this.keys.has('ControlRight')) vertical -= 1;
      }
    }

    const out = {
      move: [Number(forward.toFixed(3)), Number(strafe.toFixed(3))],
      run,
      look: [this.lookDyaw, this.lookDpitch],
      vertical,
    };
    if (this.jumpPending) out.jump = true;
    if (this.flyPending) out.fly = true;
    this.lookDyaw = 0;
    this.lookDpitch = 0;
    this.jumpPending = false;
    this.flyPending = false;
    return out;
  }

  // Edge-triggered player actions accumulated since the last call.
  takeActions() {
    const out = {
      touch: this.touchPending,
      sit: this.sitPending,
      pay: this.payPending,
      chat: this.chatPending,
    };
    this.touchPending = false;
    this.sitPending = false;
    this.payPending = false;
    this.chatPending = false;
    return out;
  }
}