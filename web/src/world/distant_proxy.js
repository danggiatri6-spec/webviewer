// Distant 3DGS-style Splat Proxy Cloud for Second Life WebViewer.
//
// Collapses distant non-avatar SL objects (P4 or >= thresholdM, default 64m /
// 48m on low-end mobile) into a SINGLE draw-call THREE.Points cloud rendered
// with a soft radial Gaussian-falloff sprite texture, skipping per-object
// mesh/texture downloads until the player walks closer (with hysteresis).

export const DEFAULT_PROXY_THRESHOLD_M = 64;
export const LOW_END_PROXY_THRESHOLD_M = 48;
export const PROXY_HYSTERESIS_M = 6;

const TIER_RGB = {
  P0: [0.35, 0.85, 0.98],
  P1: [0.98, 0.72, 0.28],
  P2: [0.55, 0.78, 0.62],
  P3: [0.52, 0.60, 0.72],
  P4: [0.42, 0.48, 0.60],
};

/**
 * Pure decision: should an SL object be collapsed into the distant proxy cloud?
 * Avatars and interactive click-action objects near the player always stay 3D.
 */
export function shouldUseDistantProxy(obj, {
  thresholdM = DEFAULT_PROXY_THRESHOLD_M,
  hysteresisM = PROXY_HYSTERESIS_M,
  wasProxy = false,
} = {}) {
  if (!obj || obj.isAvatar) return false;
  const dist = Number(obj.distance);
  if (!Number.isFinite(dist)) return obj.priority === 'P4';
  const enterDist = Math.max(16, Number(thresholdM) || DEFAULT_PROXY_THRESHOLD_M);
  const exitDist = Math.max(8, enterDist - Math.max(0, Number(hysteresisM) || 0));
  if (wasProxy) {
    return dist >= exitDist;
  }
  return dist >= enterDist || (obj.priority === 'P4' && dist >= exitDist);
}

/**
 * Pack distant objects into flat Float32Arrays for THREE.BufferGeometry.
 */
export function buildProxyBufferData(objects, origin = [128, 128, 25], anchor = { x: 0, y: 0, z: 2 }) {
  const list = Array.isArray(objects) ? objects : [];
  const count = list.length;
  const positions = new Float32Array(count * 3);
  const colors = new Float32Array(count * 3);
  const ox = Number(origin?.[0]) || 128;
  const oy = Number(origin?.[1]) || 128;
  const oz = Number(origin?.[2]) || 25;
  const ax = Number(anchor?.x) || 0;
  const ay = Number(anchor?.y) || 0;
  const az = Number(anchor?.z) || 2;

  for (let i = 0; i < count; i++) {
    const o = list[i];
    const pos = Array.isArray(o.position) ? o.position : [ox, oy, oz];
    positions[i * 3 + 0] = ax + (Number(pos[0]) - ox);
    positions[i * 3 + 1] = ay + (Number(pos[1]) - oy);
    positions[i * 3 + 2] = az + (Number(pos[2]) - oz);

    if (Array.isArray(o.color) && o.color.length >= 3) {
      colors[i * 3 + 0] = Math.max(0.08, Math.min(1, Number(o.color[0]) || 0.5));
      colors[i * 3 + 1] = Math.max(0.08, Math.min(1, Number(o.color[1]) || 0.5));
      colors[i * 3 + 2] = Math.max(0.08, Math.min(1, Number(o.color[2]) || 0.5));
    } else {
      const rgb = TIER_RGB[o.priority] || TIER_RGB.P4;
      colors[i * 3 + 0] = rgb[0];
      colors[i * 3 + 1] = rgb[1];
      colors[i * 3 + 2] = rgb[2];
    }
  }
  return { count, positions, colors };
}

function makeGaussianSpriteTexture(THREE) {
  if (typeof document === 'undefined') return null;
  const size = 64;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  const half = size / 2;
  const grad = ctx.createRadialGradient(half, half, 1, half, half, half);
  grad.addColorStop(0.0, 'rgba(255, 255, 255, 0.95)');
  grad.addColorStop(0.45, 'rgba(255, 255, 255, 0.55)');
  grad.addColorStop(1.0, 'rgba(255, 255, 255, 0.0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(canvas);
  tex.needsUpdate = true;
  return tex;
}

/**
 * Single-draw-call distant proxy cloud mounted inside the SL world group.
 */
export function createDistantProxyCloud(THREE) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(0), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(0), 3));

  const spriteTex = makeGaussianSpriteTexture(THREE);
  const mat = new THREE.PointsMaterial({
    size: 4.2,
    sizeAttenuation: true,
    vertexColors: true,
    transparent: true,
    opacity: 0.78,
    depthWrite: false,
    ...(spriteTex ? { map: spriteTex } : {}),
  });

  const points = new THREE.Points(geo, mat);
  points.name = 'slDistantProxyCloud';
  points.frustumCulled = false;
  points.visible = false;

  return {
    object: points,
    count: 0,
    update(objects, origin, anchor) {
      const { count, positions, colors } = buildProxyBufferData(objects, origin, anchor);
      this.count = count;
      geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
      geo.computeBoundingSphere();
      points.visible = count > 0;
    },
    clear() {
      this.count = 0;
      geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(0), 3));
      geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(0), 3));
      points.visible = false;
    },
    dispose() {
      geo.dispose();
      mat.dispose();
      if (spriteTex) spriteTex.dispose();
    },
  };
}
