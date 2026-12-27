import assert from 'node:assert/strict';
import {
  DEFAULT_PROXY_THRESHOLD_M,
  LOW_END_PROXY_THRESHOLD_M,
  buildProxyBufferData,
  shouldUseDistantProxy,
} from '../web/src/world/distant_proxy.js';

// 1. Avatars never collapse to static distant proxy
assert.equal(
  shouldUseDistantProxy({ isAvatar: true, distance: 90, priority: 'P4' }),
  false,
);

// 2. Near/mid objects stay 3D; far objects (>= 64m) collapse to proxy
assert.equal(shouldUseDistantProxy({ isAvatar: false, distance: 30, priority: 'P2' }), false);
assert.equal(shouldUseDistantProxy({ isAvatar: false, distance: 64, priority: 'P3' }), true);
assert.equal(shouldUseDistantProxy({ isAvatar: false, distance: 70, priority: 'P4' }), true);

// 3. Hysteresis prevents popping right on the boundary (64m enter, 58m exit)
assert.equal(
  shouldUseDistantProxy({ isAvatar: false, distance: 60, priority: 'P3' }, { wasProxy: false }),
  false,
);
assert.equal(
  shouldUseDistantProxy({ isAvatar: false, distance: 60, priority: 'P3' }, { wasProxy: true }),
  true,
);
assert.equal(
  shouldUseDistantProxy({ isAvatar: false, distance: 57, priority: 'P3' }, { wasProxy: true }),
  false,
);

// 4. Low-end mobile uses 48m threshold
assert.equal(DEFAULT_PROXY_THRESHOLD_M, 64);
assert.equal(LOW_END_PROXY_THRESHOLD_M, 48);
assert.equal(
  shouldUseDistantProxy({ isAvatar: false, distance: 50, priority: 'P3' }, { thresholdM: LOW_END_PROXY_THRESHOLD_M }),
  true,
);

// 5. Buffer packing produces exact relative positions & clamped colors
const buf = buildProxyBufferData(
  [
    { position: [138, 118, 30], color: [0.2, 0.4, 0.8], priority: 'P4' },
    { position: [128, 128, 25], priority: 'P3' },
  ],
  [128, 128, 25],
  { x: 1, y: 2, z: 3 },
);
assert.equal(buf.count, 2);
assert.equal(buf.positions.length, 6);
assert.equal(buf.positions[0], 11); // 1 + (138 - 128)
assert.equal(buf.positions[1], -8); // 2 + (118 - 128)
assert.equal(buf.positions[2], 8);  // 3 + (30 - 25)
assert.ok(Math.abs(buf.colors[0] - 0.2) < 1e-5);
assert.ok(buf.colors[3] > 0.4 && buf.colors[5] > 0.6);

console.log('[PASS] DistantProxyCloud: avatar exclusion, 64m/48m thresholds, hysteresis, buffer packing\nRESULT: PASS');
