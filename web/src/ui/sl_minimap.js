// Compact 256m x 256m Second Life Region Minimap / Radar (Official Viewer parity).
//
// Shows self position + heading arrow, nearby avatars (cyan), and interactive
// objects (amber). Tapping the radar prefills Teleport (X, Y) without
// accidentally triggering a teleport on a stray touch.

export const SL_REGION_SIZE = 256;

export function regionToMinimap(x, y, size = 116) {
  const s = Math.max(16, Number(size) || 116);
  const cx = Math.max(0, Math.min(SL_REGION_SIZE, Number(x) || 0));
  const cy = Math.max(0, Math.min(SL_REGION_SIZE, Number(y) || 0));
  return {
    px: (cx / SL_REGION_SIZE) * s,
    py: s - (cy / SL_REGION_SIZE) * s,
  };
}

export function minimapToRegion(px, py, size = 116) {
  const s = Math.max(16, Number(size) || 116);
  const x = Math.max(0, Math.min(255, Math.round((Number(px) / s) * SL_REGION_SIZE)));
  const y = Math.max(0, Math.min(255, Math.round(((s - Number(py)) / s) * SL_REGION_SIZE)));
  return { x, y };
}

export class SlMinimap {
  constructor({ onPickCoords = () => {} } = {}) {
    this.onPickCoords = onPickCoords;
    this.root = document.getElementById('slMinimap');
    this.canvas = document.getElementById('slMinimapCanvas');
    this.label = document.getElementById('slMinimapLabel');
    this.ctx = this.canvas ? this.canvas.getContext('2d') : null;
    this.visible = false;
    this.lastSnap = null;
    this.lastYaw = 0;

    this.canvas?.addEventListener('click', (ev) => {
      if (!this.canvas) return;
      const rect = this.canvas.getBoundingClientRect();
      const px = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * this.canvas.width;
      const py = ((ev.clientY - rect.top) / Math.max(1, rect.height)) * this.canvas.height;
      const { x, y } = minimapToRegion(px, py, this.canvas.width);
      this.onPickCoords(x, y);
    });
  }

  setVisible(vis) {
    this.visible = !!vis;
    this.root?.classList.toggle('hidden', !this.visible);
  }

  update(snap, yawRad = 0) {
    if (!snap || !snap.ok) return;
    this.lastSnap = snap;
    this.lastYaw = Number(yawRad) || 0;
    if (!this.visible || !this.ctx || !this.canvas) return;

    const size = this.canvas.width;
    const ctx = this.ctx;
    ctx.clearRect(0, 0, size, size);

    // Background + 64m grid
    ctx.fillStyle = 'rgba(15, 23, 42, 0.86)';
    ctx.fillRect(0, 0, size, size);
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.16)';
    ctx.lineWidth = 1;
    for (let g = 64; g < SL_REGION_SIZE; g += 64) {
      const p = (g / SL_REGION_SIZE) * size;
      ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, size); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(0, p); ctx.lineTo(size, p); ctx.stroke();
    }

    // Interactive P1 objects (amber dots)
    ctx.fillStyle = 'rgba(245, 158, 11, 0.72)';
    for (const o of snap.objects || []) {
      if (o.isAvatar || o.priority !== 'P1' || !Array.isArray(o.position)) continue;
      const pt = regionToMinimap(o.position[0], o.position[1], size);
      ctx.fillRect(pt.px - 1.5, pt.py - 1.5, 3, 3);
    }

    // Nearby avatars (cyan dots)
    ctx.fillStyle = '#38bdf8';
    for (const av of snap.avatars || []) {
      if (av.isSelf || !Array.isArray(av.position)) continue;
      const pt = regionToMinimap(av.position[0], av.position[1], size);
      ctx.beginPath();
      ctx.arc(pt.px, pt.py, 2.8, 0, Math.PI * 2);
      ctx.fill();
    }

    // Self position + heading arrow
    const pos = Array.isArray(snap.position) ? snap.position : [128, 128, 25];
    const me = regionToMinimap(pos[0], pos[1], size);
    ctx.save();
    ctx.translate(me.px, me.py);
    ctx.rotate(-this.lastYaw);
    ctx.fillStyle = '#4ade80';
    ctx.beginPath();
    ctx.moveTo(0, -5);
    ctx.lineTo(3.5, 4);
    ctx.lineTo(0, 2);
    ctx.lineTo(-3.5, 4);
    ctx.closePath();
    ctx.fill();
    ctx.restore();

    if (this.label) {
      const rname = snap.regionName || 'SL Region';
      this.label.textContent = `${rname} (${Math.round(pos[0])},${Math.round(pos[1])},${Math.round(pos[2])})`;
    }
  }
}
