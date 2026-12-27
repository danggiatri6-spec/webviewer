import assert from 'node:assert/strict';
import {
  MAX_AVATAR_LABEL_DIST_M,
  MAX_OBJECT_LABEL_DIST_M,
  formatSlLabelText,
} from '../web/src/world/sl_labels.js';
import { minimapToRegion, regionToMinimap } from '../web/src/ui/sl_minimap.js';

// 1. Avatar nameplate formatting with pose badges
assert.deepEqual(
  formatSlLabelText({ isAvatar: true, name: 'Luna', pose: 'sit', distance: 10 }),
  { text: 'Luna [坐]', kind: 'avatar' },
);
assert.deepEqual(
  formatSlLabelText({ isAvatar: true, name: 'Kai', pose: 'fly', distance: 20 }),
  { text: 'Kai [飞]', kind: 'avatar' },
);
assert.equal(
  formatSlLabelText({ isAvatar: true, name: 'FarAway', distance: MAX_AVATAR_LABEL_DIST_M + 5 }),
  null,
);

// 2. Object LSL hover text (llSetText) respects 32m distance cap & 2-line limit
assert.deepEqual(
  formatSlLabelText({ isAvatar: false, text: 'Line 1\nLine 2\nLine 3', distance: 12 }),
  { text: 'Line 1\nLine 2', kind: 'hover' },
);
assert.equal(
  formatSlLabelText({ isAvatar: false, text: 'Far Tip Jar', distance: MAX_OBJECT_LABEL_DIST_M + 2 }),
  null,
);
assert.equal(formatSlLabelText({ isAvatar: false, text: '   ', distance: 4 }), null);

// 3. Minimap coordinate mapping roundtrip & bounds clamping
const center = regionToMinimap(128, 128, 116);
assert.equal(center.px, 58);
assert.equal(center.py, 58);
const back = minimapToRegion(58, 58, 116);
assert.deepEqual(back, { x: 128, y: 128 });

// North-East corner (256, 256) -> (116, 0)
const ne = regionToMinimap(256, 256, 116);
assert.deepEqual(ne, { px: 116, py: 0 });
// Out-of-bounds clamped
const clamped = minimapToRegion(999, -50, 116);
assert.deepEqual(clamped, { x: 255, y: 255 });

console.log('[PASS] SlLabels & SlMinimap: nameplates, pose badges, 32m hover cutoff, 256m radar roundtrip\nRESULT: PASS');
