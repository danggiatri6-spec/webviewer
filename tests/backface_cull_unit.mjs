import assert from 'node:assert/strict';
import {
  SIDE_BACK,
  SIDE_DOUBLE,
  SIDE_FRONT,
  applyBackfaceCullingToObject,
  enforceBackfaceCulling,
} from '../web/src/world/backface_cull.js';

// 1. Opaque DoubleSide wall material -> forced to FrontSide
const whiteWall = { side: SIDE_DOUBLE, transparent: false, alphaTest: 0, needsUpdate: false };
assert.equal(enforceBackfaceCulling(whiteWall), true);
assert.equal(whiteWall.side, SIDE_FRONT);
assert.equal(whiteWall.needsUpdate, true);

// 2. Already FrontSide -> idempotent no-op
const normalWall = { side: SIDE_FRONT, transparent: false, alphaTest: 0, needsUpdate: false };
assert.equal(enforceBackfaceCulling(normalWall), false);
assert.equal(normalWall.side, SIDE_FRONT);

// 3. Skybox BackSide -> preserved
const skyMat = { side: SIDE_BACK, transparent: false, alphaTest: 0, needsUpdate: false };
assert.equal(enforceBackfaceCulling(skyMat), false);
assert.equal(skyMat.side, SIDE_BACK);

// 4. Cutout foliage / translucent glass -> preserved
const leafMat = { side: SIDE_DOUBLE, transparent: false, alphaTest: 0.5, needsUpdate: false };
assert.equal(enforceBackfaceCulling(leafMat), false);
assert.equal(leafMat.side, SIDE_DOUBLE);

const glassMat = { side: SIDE_DOUBLE, transparent: true, alphaTest: 0, needsUpdate: false };
assert.equal(enforceBackfaceCulling(glassMat), false);
assert.equal(glassMat.side, SIDE_DOUBLE);

// 5. Tree traversal counts updated opaque meshes
const fakeRoot = {
  traverse(fn) {
    fn({ isMesh: true, material: { side: SIDE_DOUBLE, transparent: false, alphaTest: 0 } });
    fn({ isMesh: true, material: [{ side: SIDE_DOUBLE, transparent: false, alphaTest: 0 }, leafMat] });
    fn({ isMesh: false });
  },
};
assert.equal(applyBackfaceCullingToObject(fakeRoot), 2);

console.log('[PASS] Backface culling: opaque walls forced to FrontSide, skybox & cutouts preserved');
console.log('RESULT: PASS');
