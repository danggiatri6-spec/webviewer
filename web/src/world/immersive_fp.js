// Immersive First-Person camera controller for WebViewer (three.js).
//
// Implements procedural breathing, speed-coupled walk/run gait bobbing,
// strafe roll inertia (up to +/-1.5 deg), dynamic FOV kick, forward eye
// offset, and local footstep trough triggers — with anti-motion-sickness
// intensity/offset sliders and zero-overhead instant disable.

export const IMMERSIVE_FP_DEFAULTS = {
  enabled: false,
  intensity: 0.5,        // 0.0 .. 1.0 (0% = motion-sickness safe: keeps forward offset & FOV only)
  forwardOffsetM: 0.05,  // 0.00 .. 0.10 m
  baseFovDeg: 72,
  maxFovKickDeg: 5,
  walkSpeedRef: 3.2,     // SL standard walk speed (m/s)
};

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

export class ImmersiveFpController {
  constructor(opts = {}) {
    this.enabled = !!opts.enabled;
    this.intensity = clamp(opts.intensity ?? IMMERSIVE_FP_DEFAULTS.intensity, 0, 1);
    this.forwardOffsetM = clamp(opts.forwardOffsetM ?? IMMERSIVE_FP_DEFAULTS.forwardOffsetM, 0, 0.10);
    this.baseFovDeg = opts.baseFovDeg ?? IMMERSIVE_FP_DEFAULTS.baseFovDeg;
    this.maxFovKickDeg = opts.maxFovKickDeg ?? IMMERSIVE_FP_DEFAULTS.maxFovKickDeg;
    this.onFootstep = typeof opts.onFootstep === 'function' ? opts.onFootstep : null;

    this._walkPhase = 0;
    this._prevBobSin = 0;
    this._currentRoll = 0;
    this._currentFovOffset = 0;
  }

  configure({ enabled, intensity, forwardOffsetM } = {}) {
    if (typeof enabled === 'boolean') {
      this.enabled = enabled;
      if (!enabled) this.reset();
    }
    if (intensity != null && Number.isFinite(Number(intensity))) {
      this.intensity = clamp(Number(intensity), 0, 1);
    }
    if (forwardOffsetM != null && Number.isFinite(Number(forwardOffsetM))) {
      this.forwardOffsetM = clamp(Number(forwardOffsetM), 0, 0.10);
    }
  }

  reset() {
    this._walkPhase = 0;
    this._prevBobSin = 0;
    this._currentRoll = 0;
    this._currentFovOffset = 0;
  }

  /**
   * Compute per-frame procedural offsets.
   *
   * @param {object} p
   * @param {number} p.dt          Delta time in seconds
   * @param {number} p.timeSec     Elapsed clock in seconds
   * @param {number} p.horizSpeed  Horizontal ground speed (m/s)
   * @param {number} p.strafeSpeed Lateral speed along leftAxis (m/s)
   * @param {boolean} p.onGround   True when not flying/in-air/seated
   */
  update({ dt, timeSec, horizSpeed = 0, strafeSpeed = 0, onGround = true }) {
    if (!this.enabled) {
      return {
        verticalOffset: 0,
        lateralOffset: 0,
        forwardOffset: 0,
        rollRad: 0,
        fovDeg: this.baseFovDeg,
        footstep: false,
      };
    }

    const safeDt = clamp(Number(dt) || 0.016, 0.001, 0.1);
    const k = this.intensity;
    const speed = Math.max(0, Number(horizSpeed) || 0);

    // 1. Subtle idle breathing
    const breathZ = Math.sin(timeSec * 1.6) * 0.005 * k;

    // 2. Speed-coupled walk/run gait bobbing + footstep trough detection
    let bobVertical = 0;
    let bobHorizontal = 0;
    let footstep = false;
    if (onGround && speed > 0.25) {
      const speedFactor = clamp(speed / IMMERSIVE_FP_DEFAULTS.walkSpeedRef, 0, 1.8);
      this._walkPhase += safeDt * (6.5 + speedFactor * 3.5);
      const bobSin = Math.sin(this._walkPhase * 2.0);
      bobVertical = bobSin * 0.022 * speedFactor * k;
      bobHorizontal = Math.cos(this._walkPhase) * 0.014 * speedFactor * k;
      // Foot strikes ground near trough of sin(2*phase)
      if (this._prevBobSin > -0.85 && bobSin <= -0.85) {
        footstep = true;
        if (this.onFootstep) {
          try { this.onFootstep(speedFactor); } catch (_) { /* ignore */ }
        }
      }
      this._prevBobSin = bobSin;
    } else {
      this._walkPhase = 0;
      this._prevBobSin = 0;
    }

    // 3. Strafe roll inertia (capped at +/-1.5 deg = +/-0.026 rad)
    const targetRoll = clamp((Number(strafeSpeed) || 0) * 0.008, -0.026, 0.026) * k;
    const rollAlpha = clamp(safeDt * 8.0, 0, 1);
    this._currentRoll += (targetRoll - this._currentRoll) * rollAlpha;

    // 4. Dynamic FOV kick when running
    const targetFovOff = onGround && speed > 1.2
      ? clamp((speed - 1.2) / 4.5, 0, 1) * this.maxFovKickDeg
      : 0;
    const fovAlpha = clamp(safeDt * 6.0, 0, 1);
    this._currentFovOffset += (targetFovOff - this._currentFovOffset) * fovAlpha;

    return {
      verticalOffset: (breathZ + bobVertical) || 0,
      lateralOffset: bobHorizontal || 0,
      forwardOffset: this.forwardOffsetM,
      rollRad: this._currentRoll || 0,
      fovDeg: this.baseFovDeg + this._currentFovOffset,
      footstep,
    };
  }
}

/**
 * Tiny zero-asset procedural Web Audio footstep click (runs locally, 0ms lag).
 */
export function createLocalFootstepAudio() {
  let ctx = null;
  return function playStep(intensity = 1.0) {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!ctx) ctx = new AC();
      if (ctx.state === 'suspended') return;
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(115 + Math.random() * 25, now);
      osc.frequency.exponentialRampToValueAtTime(48, now + 0.055);
      const vol = clamp(0.035 * intensity, 0.01, 0.06);
      gain.gain.setValueAtTime(vol, now);
      gain.gain.exponentialRampToValueAtTime(0.0005, now + 0.06);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.065);
    } catch (_) {
      // Ignore Web Audio restrictions
    }
  };
}
