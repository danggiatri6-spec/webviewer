// WasmCore — JS wrapper around web/wasm/wvcore.{js,wasm}, the Emscripten build
// of the SAME C++ modules used by the native host: SceneRuntime (pack loader +
// heightmap + visibility policy), PlayerWorld (movement / sit / stand) and
// InteractionMap (touch / pay validation). Used by the standalone web mode so
// the browser no longer re-implements the rules in JS.
//
// Loaded lazily from main.js: if anything fails (missing files, no WebAssembly)
// LocalHost falls back to its pure-JS simulation.

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = src;
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => reject(new Error(`failed to load ${src}`));
    document.head.appendChild(s);
  });
}

export async function createWasmCore(bundle, bundleBase) {
  if (typeof WebAssembly === 'undefined') throw new Error('WebAssembly unsupported');
  const wasmInfo = bundle.wasm || {};
  const coreUrl = new URL(wasmInfo.core || '../wasm/wvcore.js', new URL(bundleBase, location.href)).href;
  const packUrl = new URL(wasmInfo.pack || 'pack.inrealm', new URL(bundleBase, location.href)).href;
  const interName = wasmInfo.interactions || '';
  const interUrl = interName ? new URL(interName, new URL(bundleBase, location.href)).href : '';

  const [packBuf, interText] = await Promise.all([
    fetch(packUrl, { cache: 'no-store' }).then((r) => { if (!r.ok) throw new Error(`pack ${r.status}`); return r.arrayBuffer(); }),
    interUrl ? fetch(interUrl, { cache: 'no-store' }).then((r) => (r.ok ? r.text() : '')).catch(() => '') : Promise.resolve(''),
  ]);
  if (!window.createWvCore) await loadScript(coreUrl);
  if (typeof window.createWvCore !== 'function') throw new Error('createWvCore missing');
  const coreBase = coreUrl.slice(0, coreUrl.lastIndexOf('/') + 1);
  const M = await window.createWvCore({ locateFile: (p) => coreBase + p });
  const c = M.cwrap;
  const fns = {
    load: c('wv_load', 'number', ['string', 'string', 'string']),
    lastError: c('wv_last_error', 'string', []),
    sceneJson: c('wv_scene_json', 'string', []),
    interactionsJson: c('wv_interactions_json', 'string', []),
    initPlayer: c('wv_init_player', 'string', ['number', 'number', 'number']),
    queueInput: c('wv_queue_input', null, ['number', 'number', 'number', 'number', 'number', 'number', 'number', 'number']),
    clearInput: c('wv_clear_input', null, []),
    step: c('wv_step', null, ['number']),
    stateJson: c('wv_state_json', 'string', []),
    sitAt: c('wv_sit_at', 'number', ['number', 'number', 'number', 'number', 'number', 'string']),
    stand: c('wv_stand', 'number', []),
    groundZ: c('wv_ground_z', 'number', ['number', 'number']),
    visible: c('wv_point_visible', 'number', ['number', 'number', 'number']),
    touch: c('wv_touch', 'string', ['number', 'string']),
    payCheck: c('wv_pay_check', 'string', ['string', 'number', 'number']),
  };

  // Write the pack (and optional sidecar) into MEMFS and load.
  M.FS.mkdirTree('/wv/lib');
  M.FS.writeFile('/wv/pack.inrealm', new Uint8Array(packBuf));
  let interPath = '';
  if (interText) {
    M.FS.writeFile('/wv/interactions.json', interText);
    interPath = '/wv/interactions.json';
  }
  if (fns.load('/wv/pack.inrealm', interPath, '/wv/lib') !== 0) {
    throw new Error(`wv_load: ${fns.lastError()}`);
  }

  const core = {
    kind: 'wasm',
    sceneJson: () => fns.sceneJson(),
    interactionsJson: () => fns.interactionsJson(),
    initPlayer() {
      const raw = fns.initPlayer(NaN, NaN, 0);
      if (!raw) throw new Error(`wv_init_player: ${fns.lastError()}`);
      return JSON.parse(raw);
    },
    queueInput(p) {
      fns.queueInput(p.moveForward || 0, p.moveStrafe || 0, p.run ? 1 : 0, p.lookDyaw || 0, p.lookDpitch || 0,
        p.vertical || 0, p.jump ? 1 : 0, p.toggleFly ? 1 : 0);
    },
    clearInput() { fns.clearInput(); },
    step(dt) { fns.step(dt); },
    state() { return JSON.parse(fns.stateJson()); },
    sitAt(seat) {
      const ok = fns.sitAt(seat.pos[0], seat.pos[1], seat.pos[2], seat.yaw || 0, seat.eyeHeight ?? 0.85, seat.seatId || '');
      return ok === 0 ? null : (fns.lastError() || 'sit failed');
    },
    stand() { return fns.stand() !== 0; },
    groundZAt(x, y) { return fns.groundZ(x, y); },
    pointVisible(x, y, z) { return fns.visible(x, y, z) !== 0; },
    touch(entity) {
      const has = entity !== null && entity !== undefined && entity !== '';
      const raw = fns.touch(has ? 1 : 0, has ? String(entity) : '');
      try { return JSON.parse(raw); } catch (_) { return { ok: false, action: 'touch', reason: 'nothing_in_reach', distance: 0 }; }
    },
    payCheck(entity, amount, balance) {
      const raw = fns.payCheck(String(entity || ''), Number(amount), balance | 0);
      try { return JSON.parse(raw); } catch (_) { return { ok: false, reason: 'not_payable' }; }
    },
  };
  return core;
}