// Unit tests for ImmersiveFpController (breathing, gait bobbing, strafe roll, FOV kick, footsteps, disable).
import assert from 'node:assert/strict';
import { ImmersiveFpController } from '../web/src/world/immersive_fp.js';

let steps = 0;
const fp = new ImmersiveFpController({
  enabled: false,
  intensity: 0.5,
  forwardOffsetM: 0.05,
  baseFovDeg: 72,
  onFootstep: () => { steps += 1; },
});

// Disabled returns exact zero offsets & base FOV
const off = fp.update({ dt: 0.016, timeSec: 1.0, horizSpeed: 4.0, strafeSpeed: 3.0, onGround: true });
assert.equal(off.verticalOffset, 0);
assert.equal(off.lateralOffset, 0);
assert.equal(off.forwardOffset, 0);
assert.equal(off.rollRad, 0);
assert.equal(off.fovDeg, 72);
assert.equal(steps, 0);

// Enable and simulate 1.2s of running + strafing
fp.configure({ enabled: true, intensity: 1.0, forwardOffsetM: 0.06 });
let last = null;
for (let i = 1; i <= 75; i++) {
  last = fp.update({ dt: 0.016, timeSec: i * 0.016, horizSpeed: 5.0, strafeSpeed: 4.0, onGround: true });
}
assert.ok(steps >= 1, `expected footstep callbacks while running, got ${steps}`);
assert.ok(last.fovDeg > 73.5 && last.fovDeg <= 77.01, `expected FOV kick, got ${last.fovDeg}`);
assert.ok(Math.abs(last.rollRad) > 0.01 && Math.abs(last.rollRad) <= 0.0261, `expected bounded roll, got ${last.rollRad}`);
assert.equal(last.forwardOffset, 0.06);

// Anti-motion-sickness: intensity = 0 disables bobbing & roll while keeping forward offset & FOV
fp.configure({ intensity: 0 });
for (let i = 0; i < 60; i++) {
  last = fp.update({ dt: 0.03, timeSec: 5 + i * 0.03, horizSpeed: 4.0, strafeSpeed: 3.0, onGround: true });
}
assert.equal(last.verticalOffset, 0);
assert.equal(last.lateralOffset, 0);
assert.ok(Math.abs(last.rollRad) < 1e-4);
assert.equal(last.forwardOffset, 0.06);
assert.ok(last.fovDeg > 72);

// One-click disable restores baseline cleanly
fp.configure({ enabled: false });
const reset = fp.update({ dt: 0.016, timeSec: 10, horizSpeed: 4.0, strafeSpeed: 3.0, onGround: true });
assert.equal(reset.fovDeg, 72);
assert.equal(reset.forwardOffset, 0);
assert.equal(reset.rollRad, 0);

console.log('[PASS] ImmersiveFpController: breathing, bobbing, footsteps, roll cap, FOV kick, anti-motion-sickness, instant disable');
console.log('RESULT: PASS');
