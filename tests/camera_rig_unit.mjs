import assert from 'node:assert/strict';
import { SpringArmCameraRig } from '../web/src/world/camera_rig.js';

// 1. Default first-person: zero offset, self avatar hidden
const rig = new SpringArmCameraRig({ mode: 'first', targetDistance: 3.2, wallMargin: 0.25, autoFirstPersonDist: 0.55 });
let out = rig.update({ dt: 0.016, eyePos: [10, 20, 2], lookDir: [1, 0, 0] });
assert.equal(out.effectiveFirstPerson, true);
assert.equal(out.showSelfAvatar, false);
assert.deepEqual(out.camPos, [10, 20, 2]);

// 2. Toggle to third-person with no wall behind -> full 3.2m arm
assert.equal(rig.toggleMode(), 'third');
out = rig.update({ dt: 0.016, eyePos: [10, 20, 2], lookDir: [1, 0, 0], raycastDistance: () => null });
assert.equal(out.effectiveFirstPerson, false);
assert.equal(out.showSelfAvatar, true);
assert.equal(out.occludedByWall, false);
assert.ok(Math.abs(out.distance - 3.2) < 1e-4);
assert.ok(out.camPos[0] < 10); // camera is behind avatar (+X lookDir -> -X camera)

// 3. White wall 1.5m behind avatar -> instant pull-in to 1.25m (no wall clipping)
out = rig.update({ dt: 0.016, eyePos: [10, 20, 2], lookDir: [1, 0, 0], raycastDistance: () => 1.5 });
assert.equal(out.occludedByWall, true);
assert.equal(out.effectiveFirstPerson, false);
assert.ok(Math.abs(out.distance - 1.25) < 1e-4);

// 4. Moving away from wall -> smooth relax-out (not an instant jump back to 3.2m)
const relax1 = rig.update({ dt: 0.016, eyePos: [10, 20, 2], lookDir: [1, 0, 0], raycastDistance: () => null });
assert.ok(relax1.distance > 1.25 && relax1.distance < 2.0);
for (let i = 0; i < 60; i++) {
  out = rig.update({ dt: 0.05, eyePos: [10, 20, 2], lookDir: [1, 0, 0], raycastDistance: () => null });
}
assert.ok(Math.abs(out.distance - 3.2) < 0.01);

// 5. Pressed tightly against a white wall (0.6m behind -> 0.35m < 0.55m) -> auto-1P fallback
out = rig.update({ dt: 0.016, eyePos: [10, 20, 2], lookDir: [1, 0, 0], raycastDistance: () => 0.6 });
assert.equal(out.occludedByWall, true);
assert.equal(out.effectiveFirstPerson, true);
assert.equal(out.showSelfAvatar, false);
assert.deepEqual(out.camPos, [10, 20, 2]);

// 6. Scroll wheel zoom switches smoothly between 3P and 1P
rig.setMode('third');
rig.targetDistance = 1.2;
assert.equal(rig.adjustDistance(-0.5), 'first');
assert.equal(rig.adjustDistance(0.4), 'third');
assert.ok(rig.targetDistance >= 1.0);

console.log('[PASS] SpringArmCameraRig: 1P/3P toggle, instant wall pull-in, smooth relax-out, auto-1P fallback, wheel zoom');
console.log('RESULT: PASS');
