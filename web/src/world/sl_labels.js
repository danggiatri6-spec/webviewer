// Lightweight 3D Avatar Nameplates & LSL Hover Text (llSetText) for SL WebViewer.
//
// Uses cached canvas-backed THREE.Sprite billboards with an LRU texture cap so
// mobile GPUs stay smooth and never re-rasterize unchanged labels.

export const MAX_OBJECT_LABEL_DIST_M = 32;
export const MAX_AVATAR_LABEL_DIST_M = 64;

const POSE_BADGE = {
  sit: ' [坐]',
  fly: ' [飞]',
  typing: ' [打字]',
};

/**
 * Pure label formatter: returns `{ text, kind }` or `null` if no label should show.
 */
export function formatSlLabelText(obj, { maxChars = 48 } = {}) {
  if (!obj) return null;
  const dist = Number(obj.distance);
  if (obj.isAvatar) {
    if (Number.isFinite(dist) && dist > MAX_AVATAR_LABEL_DIST_M) return null;
    const rawName = String(obj.name || '').trim() || (obj.fullId ? String(obj.fullId).slice(0, 8) : '');
    if (!rawName) return null;
    const badge = POSE_BADGE[obj.pose] || '';
    const text = (rawName + badge).slice(0, maxChars);
    return { text, kind: 'avatar' };
  }
  const hover = String(obj.text || '').trim();
  if (!hover) return null;
  if (Number.isFinite(dist) && dist > MAX_OBJECT_LABEL_DIST_M) return null;
  const lines = hover.split(/\r?\n/).map((s) => s.trim()).filter(Boolean).slice(0, 2);
  if (!lines.length) return null;
  const joined = lines.join('\n');
  const clipped = joined.length > maxChars ? `${joined.slice(0, maxChars - 1)}…` : joined;
  return { text: clipped, kind: 'hover' };
}

function makeLabelTexture(THREE, text, kind) {
  if (typeof document === 'undefined') return null;
  const lines = String(text).split('\n').slice(0, 2);
  const canvas = document.createElement('canvas');
  canvas.width = 256;
  canvas.height = lines.length > 1 ? 80 : 52;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  const w = canvas.width;
  const h = canvas.height;
  const r = 12;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = kind === 'avatar' ? 'rgba(15, 23, 42, 0.82)' : 'rgba(24, 24, 27, 0.76)';
  ctx.beginPath();
  ctx.moveTo(r, 2);
  ctx.lineTo(w - r, 2);
  ctx.quadraticCurveTo(w - 2, 2, w - 2, r);
  ctx.lineTo(w - 2, h - r);
  ctx.quadraticCurveTo(w - 2, h - 2, w - r, h - 2);
  ctx.lineTo(r, h - 2);
  ctx.quadraticCurveTo(2, h - 2, 2, h - r);
  ctx.lineTo(2, r);
  ctx.quadraticCurveTo(2, 2, r, 2);
  ctx.closePath();
  ctx.fill();

  ctx.strokeStyle = kind === 'avatar' ? 'rgba(56, 189, 248, 0.6)' : 'rgba(253, 224, 71, 0.45)';
  ctx.lineWidth = 2;
  ctx.stroke();

  ctx.font = '600 20px system-ui, -apple-system, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillStyle = kind === 'avatar' ? '#bae6fd' : '#fef08a';
  if (lines.length === 1) {
    ctx.fillText(lines[0], w / 2, h / 2, w - 20);
  } else {
    ctx.fillText(lines[0], w / 2, h * 0.34, w - 20);
    ctx.fillText(lines[1], w / 2, h * 0.70, w - 20);
  }

  const tex = new THREE.CanvasTexture(canvas);
  tex.needsUpdate = true;
  return { tex, aspect: w / h };
}

export class SlLabelManager {
  constructor(THREE, parentGroup, { maxTextures = 48 } = {}) {
    this.THREE = THREE;
    this.group = new THREE.Group();
    this.group.name = 'slLabels';
    parentGroup.add(this.group);
    this.maxTextures = maxTextures;
    this._texCache = new Map();   // key -> { tex, mat, aspect }
    this._sprites = new Map();    // localId -> { sprite, key }
  }

  _getMaterial(text, kind) {
    const key = `${kind}:${text}`;
    const hit = this._texCache.get(key);
    if (hit) return { key, ...hit };
    const built = makeLabelTexture(this.THREE, text, kind);
    if (!built) return null;
    if (this._texCache.size >= this.maxTextures) {
      const oldestKey = this._texCache.keys().next().value;
      const oldest = this._texCache.get(oldestKey);
      oldest?.mat?.dispose?.();
      oldest?.tex?.dispose?.();
      this._texCache.delete(oldestKey);
    }
    const mat = new this.THREE.SpriteMaterial({
      map: built.tex,
      transparent: true,
      depthTest: true,
      depthWrite: false,
    });
    const entry = { tex: built.tex, mat, aspect: built.aspect };
    this._texCache.set(key, entry);
    return { key, ...entry };
  }

  sync(objects, origin, anchor) {
    const ox = Number(origin?.[0]) || 128;
    const oy = Number(origin?.[1]) || 128;
    const oz = Number(origin?.[2]) || 25;
    const ax = Number(anchor?.x) || 0;
    const ay = Number(anchor?.y) || 0;
    const az = Number(anchor?.z) || 2;
    const seen = new Set();

    for (const o of objects || []) {
      const lid = o.localId;
      if (lid == null) continue;
      const spec = formatSlLabelText(o);
      if (!spec) continue;
      const matInfo = this._getMaterial(spec.text, spec.kind);
      if (!matInfo) continue;

      seen.add(lid);
      let rec = this._sprites.get(lid);
      if (!rec) {
        const sprite = new this.THREE.Sprite(matInfo.mat);
        sprite.raycast = () => {}; // never intercept center-crosshair picking
        this.group.add(sprite);
        rec = { sprite, key: matInfo.key };
        this._sprites.set(lid, rec);
      } else if (rec.key !== matInfo.key) {
        rec.sprite.material = matInfo.mat;
        rec.key = matInfo.key;
      }

      const pos = Array.isArray(o.position) ? o.position : [ox, oy, oz];
      const scaleZ = o.isAvatar ? 1.8 : Math.max(0.2, Math.min(20, Number(o.scale?.[2]) || 1));
      const zOffset = o.isAvatar ? 1.25 : (scaleZ * 0.5 + 0.55);
      rec.sprite.position.set(
        ax + (Number(pos[0]) - ox),
        ay + (Number(pos[1]) - oy),
        az + (Number(pos[2]) - oz) + zOffset,
      );
      const h = spec.kind === 'avatar' ? 0.42 : 0.52;
      rec.sprite.scale.set(h * matInfo.aspect, h, 1);
    }

    for (const [lid, rec] of this._sprites.entries()) {
      if (!seen.has(lid)) {
        this.group.remove(rec.sprite);
        this._sprites.delete(lid);
      }
    }
  }

  clear() {
    for (const rec of this._sprites.values()) this.group.remove(rec.sprite);
    this._sprites.clear();
  }

  dispose() {
    this.clear();
    for (const entry of this._texCache.values()) {
      entry.mat?.dispose?.();
      entry.tex?.dispose?.();
    }
    this._texCache.clear();
  }
}
