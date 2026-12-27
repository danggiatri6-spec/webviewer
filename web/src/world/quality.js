// Mobile-first render quality policy + dynamic resolution scaling (DRS).
//
// Pure module (no DOM / three.js imports) so the policy can be unit-tested
// with plain Node and reused by WorldRenderer and future host-side tiers.
//
// Key rules:
//   * desktop keeps the old cap (min(devicePixelRatio, 2));
//   * mobile caps DPR at 1.5 (1.25 on low-end devices) to cut wasted shading;
//   * while the camera turns fast (> 0.8 rad/s) DPR is scaled by 0.65, then
//     restored after 500 ms of calm with hysteresis (avoids toggling on
//     inertia tails);
//   * mobile draw distance is 96 m (64 m low-end) and fog is pulled in to match.

export const QUALITY = Object.freeze({
  DESKTOP_MAX_DPR: 2,
  MAX_MOBILE_DPR: 1.5,
  LOW_END_MOBILE_DPR: 1.25,
  DRS_MIN_SCALE: 0.65,
  DRS_ANGULAR_VEL_RAD: 0.8,       // enter degraded mode above this angular speed
  DRS_RECOVER_DELAY_MS: 500,      // calm time before restoring full DPR
  DRS_RECOVER_HYSTERESIS: 0.5,    // restore only below threshold * hysteresis
  MOBILE_DRAW_DIST_M: 96,
  LOW_END_DRAW_DIST_M: 64,
});

/**
 * Classify the client and pick initial render parameters.
 * env: { coarsePointer, touch, deviceMemory, hardwareConcurrency, devicePixelRatio }
 */
export function detectQuality(env = {}) {
  const coarsePointer = !!env.coarsePointer;
  const touch = !!env.touch;
  const dpr = Number(env.devicePixelRatio) > 0 ? Number(env.devicePixelRatio) : 1;
  const mobile = coarsePointer || touch;
  const cores = Number(env.hardwareConcurrency) || 0;
  const memory = Number(env.deviceMemory) || 0;
  const lowEnd = mobile && ((memory > 0 && memory <= 4) || (cores > 0 && cores <= 4));
  const cap = mobile ? (lowEnd ? QUALITY.LOW_END_MOBILE_DPR : QUALITY.MAX_MOBILE_DPR) : QUALITY.DESKTOP_MAX_DPR;
  const baseDpr = Math.max(0.5, Math.min(dpr, cap));
  const drawDistance = mobile ? (lowEnd ? QUALITY.LOW_END_DRAW_DIST_M : QUALITY.MOBILE_DRAW_DIST_M) : 0; // 0 = no cap
  return {
    mobile,
    lowEnd,
    baseDpr,
    drawDistance,
    drsEnabled: mobile,
    shadowMap: mobile ? 1024 : 2048,
    drsScale: QUALITY.DRS_MIN_SCALE,
    drsAngularVel: QUALITY.DRS_ANGULAR_VEL_RAD,
    drsRecoverMs: QUALITY.DRS_RECOVER_DELAY_MS,
  };
}

/**
 * Dynamic resolution controller.
 *
 *   const ctrl = new DprController({ baseDpr: 1.5 });
 *   const ratio = ctrl.update(nowMs, angularVelRadPerSec); // number = active DPR
 *
 * `update` returns the DPR that should be applied. It is pure with respect to
 * `now` (the caller passes timestamps), so it is deterministic under test.
 */
export class DprController {
  constructor(options = {}) {
    this.baseDpr = Math.max(0.5, Number(options.baseDpr) || 1);
    this.scale = options.scale ?? QUALITY.DRS_MIN_SCALE;
    this.threshold = options.threshold ?? QUALITY.DRS_ANGULAR_VEL_RAD;
    this.recoverMs = options.recoverMs ?? QUALITY.DRS_RECOVER_DELAY_MS;
    this.hysteresis = options.hysteresis ?? QUALITY.DRS_RECOVER_HYSTERESIS;
    this.degraded = false;
    this._calmSince = 0;
  }

  get ratio() {
    return this.degraded ? this.baseDpr * this.scale : this.baseDpr;
  }

  /** Feed current camera angular speed (rad/s); returns the DPR to use. */
  update(nowMs, angularVelRadPerSec) {
    const vel = Number.isFinite(angularVelRadPerSec) ? Math.abs(angularVelRadPerSec) : 0;
    if (vel >= this.threshold) {
      this.degraded = true;
      this._calmSince = 0;
      return this.ratio;
    }
    if (!this.degraded) return this.ratio;
    if (vel <= this.threshold * this.hysteresis) {
      if (!this._calmSince) this._calmSince = nowMs;
      if (nowMs - this._calmSince >= this.recoverMs) {
        this.degraded = false;
        this._calmSince = 0;
      }
    } else {
      this._calmSince = 0; // still moving above the calm band: restart the timer
    }
    return this.ratio;
  }
}

/** Shortest signed angular delta in radians. */
export function shortestAngle(delta) {
  return Math.atan2(Math.sin(delta), Math.cos(delta));
}