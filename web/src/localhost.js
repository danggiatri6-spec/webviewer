// LocalHost — lightweight in-browser Player-mode backend (no PC / no C++ host).
// It speaks the same message protocol as the C++ webviewer-host
// (webviewer-player/1) so main.js / net-facing UI code is identical in both
// modes: hello → hello_ok + state + chat_log, 30 Hz state, input, chat, touch,
// sit, stand, pay (sandbox wallet persisted in localStorage), ping/pong.
// Simulation rules mirror native/src/player_world.cpp + host.cpp:
//   walk 3 / run 6 / fly 4 (x1.6) m/s, gravity 9.8, jump 5 m/s,
//   terrain-following bilinear ground, layer visibility policy gate,
//   seated state with seated eye height.

const PROTOCOL = 'webviewer-player/1';
const TICK_MS = 33;
const EYE = 1.7;
const WALK = 3.0;
const RUN = 6.0;
const FLY = 4.0;
const GRAVITY = 9.8;
const JUMP = 5.0;
const PI = Math.PI;
const TWO_PI = Math.PI * 2;

function wrapAngle(a) {
  while (a > PI) a -= TWO_PI;
  while (a <= -PI) a += TWO_PI;
  return a;
}

function clamp(v, lo, hi) { return v < lo ? lo : v > hi ? hi : v; }

function pointInPolygon(poly, x, y) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1];
    const xj = poly[j][0], yj = poly[j][1];
    const hit = ((yi > y) !== (yj > y)) && (x < ((xj - xi) * (y - yi)) / (yj - yi) + xi);
    if (hit) inside = !inside;
  }
  return inside;
}

function rayBox(o, d, mn, mx, maxT) {
  let tmin = 0;
  let tmax = maxT;
  for (let i = 0; i < 3; ++i) {
    if (Math.abs(d[i]) < 1e-8) {
      if (o[i] < mn[i] || o[i] > mx[i]) return null;
    } else {
      let t1 = (mn[i] - o[i]) / d[i];
      let t2 = (mx[i] - o[i]) / d[i];
      if (t1 > t2) { const t = t1; t1 = t2; t2 = t; }
      tmin = Math.max(tmin, t1);
      tmax = Math.min(tmax, t2);
      if (tmin > tmax) return null;
    }
  }
  return tmin;
}

function distanceToBox(p, mn, mx) {
  let d2 = 0;
  for (let i = 0; i < 3; ++i) {
    const v = p[i] < mn[i] ? mn[i] - p[i] : p[i] > mx[i] ? p[i] - mx[i] : 0;
    d2 += v * v;
  }
  return Math.sqrt(d2);
}

// Strip control characters and cut on a UTF-8 code-point boundary.
function sanitizeChatText(text, maxBytes) {
  const cps = Array.from(String(text));
  let out = '';
  let bytes = 0;
  for (const ch of cps) {
    const code = ch.codePointAt(0);
    if (code < 0x20 || code === 0x7F) {
      if (bytes + 1 <= maxBytes) { out += ' '; bytes += 1; }
      continue;
    }
    const len = ch.length === 1 ? 1 : ch.length === 2 ? 2 : code > 0xFFFF ? 4 : 3;
    if (bytes + len > maxBytes) break;
    out += ch;
    bytes += len;
  }
  return out;
}

export class LocalHost {
  constructor(bundle, handlers = {}, core = null) {
    this.bundle = bundle;
    this.handlers = handlers;
    // Optional WasmCore (web/src/wasmcore.js): the SAME C++ SceneRuntime /
    // PlayerWorld / InteractionMap compiled to WebAssembly. When present it is
    // authoritative for terrain, visibility, movement, sit/stand, touch and
    // pay validation; chat + wallet persistence remain here.
    this.core = core;
    this.wasm = !!core;
    this.handshaken = false;
    this.closedByUser = false;
    this.timer = null;
    this.lastTick = 0;

    const scene = bundle.scene;
    this.scene = scene;
    this.inter = scene.interactions || { touchables: [], seats: [], payTargets: [], player: { name: 'Guest' }, wallet: {} };
    this.playerName = (this.inter.player && this.inter.player.name) || '访客';
    this.currency = (this.inter.wallet && this.inter.wallet.currency) || 'L$';
    this.touchables = this.inter.touchables || [];
    this.seats = this.inter.seats || [];
    this.payTargets = this.inter.payTargets || [];
    this.startingBalance = (this.inter.wallet && (this.inter.wallet.balance ?? this.inter.wallet.startingBalance)) ?? 1000;

    const world = scene.world;
    this.anchor = world.anchor || [0, 0, 0];
    this.bounds = world.bounds || { min: [-50, -50], max: [50, 50] };
    this.layers = scene.layers || [];
    this.terrain = world.terrain || null;
    this.heights = (bundle.heights && bundle.heights.length ? bundle.heights : null);
    this.eyeHeight = EYE;
    this.ceilingZ = world.ceilingZ ?? Math.max(...this.layers.map((l) => l.maxZ), 50);
    this.floorZ = Math.min(...this.layers.map((l) => l.minZ), 0);

    this.wallet = this._loadWallet();
    this.chatLog = [];
    this.lastChatAt = -1e9;
    this.payReceiptSeq = 0;
    if (this.core) {
      const sp = this.core.initPlayer();
      this.state = {
        x: sp.x, y: sp.y, z: sp.z, yaw: sp.yaw, pitch: 0,
        vv: 0, onGround: true, flying: false, sitting: false, seatId: '', seq: 0,
      };
      const st0 = this.core.state();
      if (typeof st0.ceilingZ === 'number') this.ceilingZ = st0.ceilingZ;
      if (typeof st0.floorZ === 'number') this.floorZ = st0.floorZ;
      if (typeof st0.eyeHeight === 'number') this.eyeHeight = st0.eyeHeight;
    } else {
      this.state = this._initState();
    }
    this.pending = this._emptyInput();
  }

  // Copy the WASM PlayerWorld state into the JS state object.
  _syncFromCore() {
    const st = this.core.state();
    const s = this.state;
    s.x = st.x; s.y = st.y; s.z = st.z; s.yaw = st.yaw; s.pitch = st.pitch;
    s.onGround = st.onGround; s.flying = st.flying; s.sitting = st.sitting;
    s.seatId = st.seatId; s.seq = st.seq;
    if (typeof st.eyeHeight === 'number') this.eyeHeight = st.eyeHeight;
    if (typeof st.ceilingZ === 'number') this.ceilingZ = st.ceilingZ;
    if (typeof st.floorZ === 'number') this.floorZ = st.floorZ;
  }

  // ---- wallet persistence (sandbox L$ only) ----
  _walletKey() { return `wv_wallet_${this.scene.scene && this.scene.scene.id}`; }
  _loadWallet() {
    try {
      const raw = localStorage.getItem(this._walletKey());
      if (raw) {
        const v = JSON.parse(raw);
        if (v && v.currency === this.currency && Number.isInteger(v.balance) && v.balance >= 0 && v.balance <= 1e9) {
          return { currency: v.currency, balance: v.balance };
        }
      }
    } catch (_) { /* ignore */ }
    return { currency: this.currency, balance: this.startingBalance };
  }
  _saveWallet() {
    try { localStorage.setItem(this._walletKey(), JSON.stringify(this.wallet)); } catch (_) { /* ignore */ }
  }

  // ---- scene sampling (mirrors SceneRuntime) ----
  groundZAt(x, y) {
    if (this.core) return this.core.groundZAt(x, y);
    const t = this.terrain;
    if (!t || !this.heights) return this.anchor[2];
    const gw = t.grid[0];
    const gh = t.grid[1];
    if (gw < 2 || gh < 2) return this.anchor[2];
    const minX = this.bounds.min[0];
    const minY = this.bounds.min[1];
    // Terrain rectangle = anchor -/+ size/2 in the packs used by the webviewer
    // (exported scene.json: bounds match the terrain extents when hasTerrain).
    const fx = ((x - minX) / t.sizeMeters[0]) * (gw - 1);
    const fy = ((y - minY) / t.sizeMeters[1]) * (gh - 1);
    const cx = clamp(fx, 0, gw - 1);
    const cy = clamp(fy, 0, gh - 1);
    const x0 = Math.floor(cx);
    const y0 = Math.floor(cy);
    const x1 = Math.min(x0 + 1, gw - 1);
    const y1 = Math.min(y0 + 1, gh - 1);
    const tx = cx - x0;
    const ty = cy - y0;
    const h00 = this.heights[y0 * gw + x0];
    const h10 = this.heights[y0 * gw + x1];
    const h01 = this.heights[y1 * gw + x0];
    const h11 = this.heights[y1 * gw + x1];
    const top = h00 + (h10 - h00) * tx;
    const bot = h01 + (h11 - h01) * tx;
    const n = clamp(top + (bot - top) * ty, 0, 1);
    return this.anchor[2] + t.heightRangeMeters[0] + n * (t.heightRangeMeters[1] - t.heightRangeMeters[0]);
  }

  pointVisible(x, y, z) {
    if (this.core) return this.core.pointVisible(x, y, z);
    if (x < this.bounds.min[0] || x > this.bounds.max[0] || y < this.bounds.min[1] || y > this.bounds.max[1]) return false;
    for (const layer of this.layers) {
      const poly = layer.polygon || [];
      if (z < layer.minZ || z > layer.maxZ) continue;
      if (!poly.length || pointInPolygon(poly, x, y)) return true;
    }
    return false;
  }

  _initState() {
    const cx = (this.bounds.min[0] + this.bounds.max[0]) / 2;
    const cy = (this.bounds.min[1] + this.bounds.max[1]) / 2;
    let sx = NaN;
    let sy = NaN;
    const tryPoint = (px, py) => {
      const g = this.groundZAt(px, py);
      if (this.pointVisible(px, py, g)) { sx = px; sy = py; return true; }
      return false;
    };
    if (!tryPoint(cx, cy)) {
      const probe = 48;
      let best = Infinity;
      for (let iy = 0; iy <= probe; ++iy) {
        for (let ix = 0; ix <= probe; ++ix) {
          const px = this.bounds.min[0] + ((this.bounds.max[0] - this.bounds.min[0]) * ix) / probe;
          const py = this.bounds.min[1] + ((this.bounds.max[1] - this.bounds.min[1]) * iy) / probe;
          const g = this.groundZAt(px, py);
          if (!this.pointVisible(px, py, g)) continue;
          const d = (px - cx) ** 2 + (py - cy) ** 2;
          if (d < best) { best = d; sx = px; sy = py; }
        }
      }
    }
    if (!Number.isFinite(sx)) { sx = cx; sy = cy; }
    return {
      x: sx, y: sy, z: this.groundZAt(sx, sy), yaw: 0, pitch: 0,
      vv: 0, onGround: true, flying: false, sitting: false, seatId: '', seq: 0,
    };
  }

  _emptyInput() {
    return { moveForward: 0, moveStrafe: 0, run: false, lookDyaw: 0, lookDpitch: 0, vertical: 0, jump: false, toggleFly: false };
  }

  // ---- transport API (same shape as NetClient) ----
  connect() {
    this.closedByUser = false;
    // Deliver handshake asynchronously like a real socket.
    setTimeout(() => {
      if (this.closedByUser) return;
      this.send({ type: 'hello', protocol: PROTOCOL });
      this.lastTick = performance.now();
      this.timer = setInterval(() => this._tick(), TICK_MS);
    }, 0);
  }

  close() {
    this.closedByUser = true;
    this.handshaken = false;
    clearInterval(this.timer);
  }

  // ---- helpers ----
  _stateMsg() {
    const s = this.state;
    return {
      type: 'state',
      seq: s.seq,
      serverTimeMs: performance.now(),
      pos: [s.x, s.y, s.z],
      yaw: s.yaw,
      pitch: s.pitch,
      onGround: s.onGround,
      flying: s.flying,
      sitting: s.sitting,
      seatId: s.seatId,
      eyeHeight: this.eyeHeight,
      groundZ: this.groundZAt(s.x, s.y),
    };
  }

  _helloOk() {
    const s = this.state;
    return {
      type: 'hello_ok',
      protocol: PROTOCOL,
      serverTimeMs: performance.now(),
      tickRate: 30,
      session: { mode: 'standalone', playerMode: 'player', readOnly: true },
      player: { name: this.playerName },
      wallet: { currency: this.wallet.currency, balance: this.wallet.balance },
      scene: { id: this.scene.scene.id, title: this.scene.scene.title, formatVersion: this.scene.scene.formatVersion },
      spawn: { x: s.x, y: s.y, z: s.z, yaw: s.yaw },
      world: {
        anchor: this.anchor,
        bounds: this.bounds,
        eyeHeight: this.eyeHeight,
        ceilingZ: this.ceilingZ,
      },
      layers: this.layers,
    };
  }

  _err(code, message) { this.handlers.onError?.(code, message); }

  _chat(fromObject, entity, name, text) {
    const entry = {
      type: 'chat', channel: 'local', from: fromObject ? 'object' : 'player',
      ...(fromObject ? { entity } : {}), name, text, timeMs: performance.now(),
    };
    this.chatLog.push(entry);
    if (this.chatLog.length > 60) this.chatLog.shift();
    this.handlers.onChat?.(entry);
  }

  send(msg) {
    if (!msg || typeof msg !== 'object') { this._err('bad_json', 'message is not a JSON object'); return false; }
    const type = msg.type;
    if (type === 'hello') {
      if (msg.protocol !== PROTOCOL) { this._err('bad_protocol', `expected protocol ${PROTOCOL}`); return true; }
      this.handshaken = true;
      this.handlers.onHelloOk?.(this._helloOk());
      this.handlers.onState?.(this._stateMsg());
      this.handlers.onChatLog?.(this.chatLog.slice());
      return true;
    }
    if (type === 'ping') {
      this.handlers.onPong?.({ type: 'pong', t: msg.t });
      return true;
    }
    if (!this.handshaken) { this._err('handshake_required', 'send hello before other messages'); return true; }
    if (type === 'input') { this._handleInput(msg); return true; }
    if (type === 'chat') { this._handleChat(msg); return true; }
    if (type === 'touch') { this._handleTouch(msg); return true; }
    if (type === 'sit') { this._handleSit(msg); return true; }
    if (type === 'stand') { this._handleStand(); return true; }
    if (type === 'pay') { this._handlePay(msg); return true; }
    this._err('read_only', `Player mode is read-only: message type '${type}' is not permitted`);
    return true;
  }

  _handleInput(msg) {
    const p = this.pending;
    const fin = (v) => typeof v === 'number' && Number.isFinite(v);
    if (msg.move !== undefined) {
      if (!Array.isArray(msg.move) || msg.move.length !== 2 || !fin(msg.move[0]) || !fin(msg.move[1])) {
        this._err('bad_input', 'input fields have invalid types or values');
        return;
      }
      p.moveForward = clamp(msg.move[0], -1, 1);
      p.moveStrafe = clamp(msg.move[1], -1, 1);
    }
    if (typeof msg.run === 'boolean') p.run = msg.run;
    if (msg.look !== undefined) {
      if (!Array.isArray(msg.look) || msg.look.length !== 2 || !fin(msg.look[0]) || !fin(msg.look[1])) {
        this._err('bad_input', 'input fields have invalid types or values');
        return;
      }
      p.lookDyaw += clamp(msg.look[0], -10, 10);
      p.lookDpitch += clamp(msg.look[1], -10, 10);
    }
    if (typeof msg.vertical === 'number' && Number.isFinite(msg.vertical)) p.vertical = clamp(msg.vertical, -1, 1);
    if (msg.jump === true) p.jump = true;
    if (msg.fly === true) p.toggleFly = true;
  }

  _handleChat(msg) {
    if (typeof msg.text !== 'string') { this._err('bad_chat', 'chat.text must be a string'); return; }
    const text = sanitizeChatText(msg.text, 240).trim();
    if (!text) { this._err('bad_chat', 'chat text is empty'); return; }
    const now = performance.now();
    if (now - this.lastChatAt < 250) { this._err('chat_too_fast', 'please wait a moment between messages'); return; }
    this.lastChatAt = now;
    this._chat(false, '', this.playerName, text);
  }

  _handleTouch(msg) {
    const s = this.state;
    const eye = [s.x, s.y, s.z + this.eyeHeight];
    const deliver = (t, dist) => {
      this.handlers.onTouchResult?.({
        type: 'touch_result', ok: true, action: 'touch', entity: t.entity, label: t.label, say: t.say || '', distance: dist,
      });
      if (t.say) this._chat(true, t.entity, t.label, t.say);
    };
    const fail = (reason, entity = '', label = '', dist = 0) => {
      this.handlers.onTouchResult?.({
        type: 'touch_result', ok: false, action: 'touch', reason,
        ...(entity ? { entity } : {}), ...(label ? { label } : {}), distance: dist,
      });
    };
    if (msg.entity !== undefined && typeof msg.entity !== 'string') {
      this._err('bad_input', 'touch.entity must be a string');
      return;
    }
    if (this.core) {
      const res = this.core.touch(msg.entity || null);
      this.handlers.onTouchResult?.({ type: 'touch_result', ...res });
      if (res.ok && res.say) this._chat(true, res.entity, res.label, res.say);
      return;
    }
    if (msg.entity !== undefined) {
      if (msg.entity) {
        const t = this.touchables.find((x) => x.entity === msg.entity);
        if (!t) { fail('not_touchable', msg.entity); return; }
        let dist = 0;
        if (t.bounds) dist = distanceToBox(eye, t.bounds.min, t.bounds.max);
        else dist = Math.hypot(eye[0] - t.center[0], eye[1] - t.center[1], eye[2] - t.center[2]);
        if (dist > (t.distance ?? 10)) { fail('out_of_reach', t.entity, t.label, dist); return; }
        deliver(t, dist);
        return;
      }
    }
    const cp = Math.cos(s.pitch);
    const dir = [cp * Math.cos(s.yaw), cp * Math.sin(s.yaw), Math.sin(s.pitch)];
    let best = null;
    let bestT = Infinity;
    for (const t of this.touchables) {
      if (!t.bounds) continue;
      const th = rayBox(eye, dir, t.bounds.min, t.bounds.max, t.distance ?? 10);
      if (th !== null && th < bestT) { best = t; bestT = th; }
    }
    if (!best) { fail('nothing_in_reach'); return; }
    deliver(best, bestT);
  }

  _sitAt(seat) {
    if (this.core) {
      const err = this.core.sitAt(seat);
      if (err) {
        this._err('sit_failed', err);
        return false;
      }
      this._syncFromCore();
      this.pending = this._emptyInput();
      return true;
    }
    const s = this.state;
    if (!this.pointVisible(seat.pos[0], seat.pos[1], seat.pos[2])) {
      this._err('sit_failed', 'seat target is outside the scene layer bounds');
      return false;
    }
    s.x = seat.pos[0]; s.y = seat.pos[1]; s.z = seat.pos[2];
    s.yaw = wrapAngle(seat.yaw || 0); s.pitch = 0;
    s.vv = 0; s.flying = false; s.onGround = false; s.sitting = true; s.seatId = seat.seatId;
    this.eyeHeight = clamp(seat.eyeHeight ?? 0.85, 0.3, 2.5);
    this.pending = this._emptyInput();
    s.seq += 1;
    return true;
  }

  _standUp() {
    if (this.core) {
      const ok = this.core.stand();
      if (ok) {
        this._syncFromCore();
        this.pending = this._emptyInput();
      }
      return ok;
    }
    const s = this.state;
    if (!s.sitting) return false;
    let bx = s.x - Math.cos(s.yaw) * 0.45;
    let by = s.y - Math.sin(s.yaw) * 0.45;
    let g = this.groundZAt(bx, by);
    if (!this.pointVisible(bx, by, g)) {
      bx = s.x; by = s.y; g = this.groundZAt(bx, by);
      if (!this.pointVisible(bx, by, g)) return false;
    }
    s.x = bx; s.y = by; s.z = g; s.vv = 0; s.onGround = true; s.flying = false; s.sitting = false; s.seatId = '';
    this.eyeHeight = EYE;
    this.pending = this._emptyInput();
    s.seq += 1;
    return true;
  }

  _handleSit(msg) {
    const s = this.state;
    let seat = null;
    if (typeof msg.seat === 'string' && msg.seat) {
      seat = this.seats.find((x) => x.seatId === msg.seat || x.entity === msg.seat) || null;
      if (!seat) { this._err('unknown_seat', `no such seat: ${msg.seat}`); return; }
      const dist = Math.hypot(seat.pos[0] - s.x, seat.pos[1] - s.y);
      if (dist > (seat.range ?? 2.5) && s.seatId !== seat.seatId) { this._err('seat_out_of_range', 'too far from seat'); return; }
    } else {
      let best = Infinity;
      for (const c of this.seats) {
        if (s.sitting && s.seatId === c.seatId) { seat = c; break; }
        const dist = Math.hypot(c.pos[0] - s.x, c.pos[1] - s.y);
        if (dist <= (c.range ?? 2.5) && dist < best) { best = dist; seat = c; }
      }
      if (!seat) { this._err('no_seat_in_range', 'no seat within range'); return; }
    }
    if (!this._sitAt(seat)) return;
    this.handlers.onSitResult?.({ type: 'sit_result', ok: true, seatId: seat.seatId, entity: seat.entity, label: seat.label });
    this.handlers.onState?.(this._stateMsg());
  }

  _handleStand() {
    const ok = this._standUp();
    this.handlers.onStandResult?.({ type: 'stand_result', ok, ...(ok ? {} : { reason: 'not_sitting' }) });
    this.handlers.onState?.(this._stateMsg());
  }

  _handlePay(msg) {
    const fail = (reason, message) => this.handlers.onPayResult?.({
      type: 'pay_result', ok: false, reason, message, currency: this.wallet.currency, balance: this.wallet.balance,
    });
    if (this.core) {
      const chk = this.core.payCheck(typeof msg.entity === 'string' ? msg.entity : '', msg.amount, this.wallet.balance);
      if (!chk.ok) {
        const messages = {
          not_payable: 'this object does not accept payments',
          bad_amount: 'amount must be a whole number within the allowed range',
          insufficient_funds: `not enough ${this.wallet.currency}`,
        };
        fail(chk.reason, messages[chk.reason] || 'payment rejected');
        return;
      }
      const amount = msg.amount;
      this.wallet.balance -= amount;
      this._saveWallet();
      this.payReceiptSeq += 1;
      const receiptId = `rcpt_${String(this.payReceiptSeq).padStart(6, '0')}`;
      this.handlers.onPayResult?.({
        type: 'pay_result', ok: true, receiptId, entity: chk.entity, label: chk.label, amount,
        currency: this.wallet.currency, balance: this.wallet.balance, timeMs: performance.now(),
      });
      this.handlers.onWallet?.({ type: 'wallet', currency: this.wallet.currency, balance: this.wallet.balance });
      const thanks = (chk.thank || '').replaceAll('%amount', String(amount));
      if (thanks) this._chat(true, chk.entity, chk.label, thanks);
      return;
    }
    const target = typeof msg.entity === 'string' ? this.payTargets.find((p) => p.entity === msg.entity) : null;
    if (!target) { fail('not_payable', 'this object does not accept payments'); return; }
    const maxAmount = target.maxAmount ?? 100000;
    const amount = msg.amount;
    if (typeof amount !== 'number' || !Number.isFinite(amount) || amount < 1 || amount > maxAmount || !Number.isInteger(amount)) {
      fail('bad_amount', `amount must be a whole number between 1 and ${maxAmount}`);
      return;
    }
    if (amount > this.wallet.balance) { fail('insufficient_funds', `not enough ${this.wallet.currency}`); return; }
    this.wallet.balance -= amount;
    this._saveWallet();
    this.payReceiptSeq += 1;
    const receiptId = `rcpt_${String(this.payReceiptSeq).padStart(6, '0')}`;
    this.handlers.onPayResult?.({
      type: 'pay_result', ok: true, receiptId, entity: target.entity, label: target.label, amount,
      currency: this.wallet.currency, balance: this.wallet.balance, timeMs: performance.now(),
    });
    this.handlers.onWallet?.({ type: 'wallet', currency: this.wallet.currency, balance: this.wallet.balance });
    const thanks = (target.thank || '').replaceAll('%amount', String(amount));
    if (thanks) this._chat(true, target.entity, target.label, thanks);
  }

  // ---- 30 Hz authoritative step (mirrors PlayerWorld::step) ----
  _tick() {
    if (!this.handshaken) return;
    const now = performance.now();
    const rawDt = (now - this.lastTick) / 1000;
    this.lastTick = now;
    const dt = Math.min(0.1, Math.max(0.001, rawDt));
    this._step(dt);
    this.handlers.onState?.(this._stateMsg());
  }

  _step(dt) {
    if (this.core) {
      const p = this.pending;
      this.core.queueInput(p);
      this.core.step(dt);
      p.lookDyaw = 0;
      p.lookDpitch = 0;
      p.jump = false;
      p.toggleFly = false;
      this._syncFromCore();
      return;
    }
    const s = this.state;
    const p = this.pending;

    s.yaw = wrapAngle(s.yaw + p.lookDyaw);
    s.pitch = clamp(s.pitch + p.lookDpitch, -1.45, 1.45);
    p.lookDyaw = 0;
    p.lookDpitch = 0;

    if (s.sitting) {
      const wantsMove = Math.abs(p.moveForward) > 0.01 || Math.abs(p.moveStrafe) > 0.01 || p.jump;
      p.toggleFly = false; p.jump = false; p.vertical = 0;
      if (!wantsMove) { s.seq += 1; return; }
      p.moveForward = 0; p.moveStrafe = 0; p.run = false;
      if (!this._standUp()) { s.seq += 1; return; }
    }

    if (p.toggleFly) {
      s.flying = !s.flying;
      s.vv = 0;
      if (s.flying) s.onGround = false;
      p.toggleFly = false;
    }

    let mf = clamp(p.moveForward, -1, 1);
    let ms = clamp(p.moveStrafe, -1, 1);
    const len = Math.hypot(mf, ms);
    if (len > 1) { mf /= len; ms /= len; }
    const cy = Math.cos(s.yaw);
    const sy = Math.sin(s.yaw);
    const vx = cy * mf + sy * ms;
    const vy = sy * mf - cy * ms;
    const speed = s.flying ? (p.run ? FLY * 1.6 : FLY) : (p.run ? RUN : WALK);
    const nx = s.x + vx * speed * dt;
    const ny = s.y + vy * speed * dt;
    if (this.pointVisible(nx, ny, s.z)) { s.x = nx; s.y = ny; }
    else {
      if (this.pointVisible(nx, s.y, s.z)) s.x = nx;
      if (this.pointVisible(s.x, ny, s.z)) s.y = ny;
    }

    const ground = this.groundZAt(s.x, s.y);
    if (s.flying) {
      s.onGround = false;
      s.vv = 0;
      const top = Math.max(this.ceilingZ, ground);
      let nz = s.z + p.vertical * FLY * dt;
      if (p.jump) nz += FLY * dt * 0.5;
      s.z = clamp(nz, ground, top);
      p.jump = false;
      s.seq += 1;
      return;
    }
    if (s.onGround) {
      if (p.jump) { s.vv = JUMP; s.onGround = false; }
      else { s.z = ground; s.vv = 0; }
    }
    p.jump = false;
    if (!s.onGround) {
      s.vv -= GRAVITY * dt;
      s.z += s.vv * dt;
      if (s.z <= ground) { s.z = ground; s.vv = 0; s.onGround = true; }
    }
    s.z = Math.max(s.z, this.floorZ);
    s.seq += 1;
  }
}