// Unit tests for stationary distant-backdrop Cubemap FreezeStateMachine.
import assert from 'node:assert/strict';
import { FreezeStateMachine } from '../web/src/world/cubemap_freeze.js';

const sm = new FreezeStateMachine({ idleDelayMs: 2000, moveThresholdM: 0.05, enabled: true });

// Initial anchor does not freeze
assert.equal(sm.update({ x: 10, y: 20, z: 2 }, 0), 'none');
assert.equal(sm.frozen, false);

// Micro-jitter (< 0.05m) before 2000ms stays unfrozen
assert.equal(sm.update({ x: 10.02, y: 20.01, z: 2 }, 1500), 'none');
assert.equal(sm.frozen, false);

// After 2000ms standing/sitting still -> triggers 'freeze'
assert.equal(sm.update({ x: 10.02, y: 20.01, z: 2 }, 2001), 'freeze');
assert.equal(sm.frozen, true);

// Looking around without translating keeps frozen
assert.equal(sm.update({ x: 10.02, y: 20.01, z: 2 }, 5000), 'none');
assert.equal(sm.frozen, true);

// Stepping > 0.05m immediately unfreezes
assert.equal(sm.update({ x: 10.2, y: 20.01, z: 2 }, 5050), 'unfreeze');
assert.equal(sm.frozen, false);

// Standing still again re-freezes after 2s, then disabling unfreezes
assert.equal(sm.update({ x: 10.2, y: 20.01, z: 2 }, 7060), 'freeze');
assert.equal(sm.frozen, true);
sm.setEnabled(false);
assert.equal(sm.frozen, false);

console.log('[PASS] FreezeStateMachine: idle freeze, jitter tolerance, instant unfreeze, disable');
console.log('RESULT: PASS');
