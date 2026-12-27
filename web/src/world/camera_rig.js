// Spring-arm camera rig for seamless First-Person <-> Third-Person switching
// with automatic wall collision pull-in and close-wall auto-1P fallback.
//
// Pure math + injectable raycaster callback so it can be unit-tested in Node
// without WebGL/three.js.

export class SpringArmCameraRig {
  constructor({
    mode = 'first', // 'first' | 'third'
    targetDistance = 3.2,
    minDistance = 1.0,
    maxDistance = 6.5,
    wallMargin = 0.25,
    autoFirstPersonDist = 0.55,
    shoulderLift = 0.18,
    relaxSpeed = 6.0,
  } = {}) {
    this.mode = mode === 'third' ? 'third' : 'first';
    this.targetDistance = this._clampDist(targetDistance, minDistance, maxDistance);
    this.minDistance = minDistance;
    this.maxDistance = maxDistance;
    this.wallMargin = wallMargin;
    this.autoFirstPersonDist = autoFirstPersonDist;
    this.shoulderLift = shoulderLift;
    this.relaxSpeed = relaxSpeed;
    this.currentDistance = this.mode === 'third' ? this.targetDistance : 0;
    this.occludedByWall = false;
  }

  _clampDist(d, minD = this.minDistance, maxD = this.maxDistance) {
    return Math.max(minD, Math.min(maxD, Number(d) || 3.2));
  }

  getMode() {
    return this.mode;
  }

  setMode(mode) {
    const next = mode === 'third' ? 'third' : 'first';
    if (next === this.mode) return this.mode;
    this.mode = next;
    if (next === 'first') {
      this.currentDistance = 0;
      this.occludedByWall = false;
    } else if (this.currentDistance < this.minDistance) {
      this.currentDistance = this.targetDistance;
    }
    return this.mode;
  }

  toggleMode() {
    return this.setMode(this.mode === 'first' ? 'third' : 'first');
  }

  // Mouse wheel / pinch zoom: scrolling in past minDistance seamlessly enters
  // first-person; scrolling out from first-person enters third-person.
  adjustDistance(deltaMeters) {
    const delta = Number(deltaMeters) || 0;
    if (this.mode === 'first') {
      if (delta > 0.05) {
        this.mode = 'third';
        this.targetDistance = this._clampDist(this.minDistance + delta);
        this.currentDistance = this.targetDistance;
      }
      return this.mode;
    }
    const next = this.targetDistance + delta;
    if (next < this.minDistance - 0.15) {
      this.setMode('first');
    } else {
      this.targetDistance = this._clampDist(next);
    }
    return this.mode;
  }

  /**
   * Compute final camera position and look-at target for the current frame.
   *
   * @param {object} params
   * @param {number} params.dt              frame delta seconds
   * @param {[number,number,number]} params.eyePos   avatar eye/head world position
   * @param {[number,number,number]} params.lookDir  normalized forward look vector
   * @param {(origin: number[], dir: number[], maxDist: number) => number|null} [params.raycastDistance]
   */
  update({ dt = 1 / 60, eyePos, lookDir, raycastDistance = null }) {
    const [ex, ey, ez] = eyePos;
    const [dx, dy, dz] = lookDir;

    if (this.mode === 'first') {
      this.currentDistance = 0;
      this.occludedByWall = false;
      return {
        camPos: [ex, ey, ez],
        lookAt: [ex + dx, ey + dy, ez + dz],
        distance: 0,
        effectiveFirstPerson: true,
        showSelfAvatar: false,
        occludedByWall: false,
      };
    }

    // Desired arm direction: straight behind lookDir with slight upward lift
    const armRawX = -dx;
    const armRawY = -dy;
    const armRawZ = -dz + (this.shoulderLift / Math.max(1.0, this.targetDistance));
    const armLen = Math.hypot(armRawX, armRawY, armRawZ) || 1;
    const ax = armRawX / armLen;
    const ay = armRawY / armLen;
    const az = armRawZ / armLen;

    let allowedDist = this.targetDistance;
    let hitWall = false;
    if (typeof raycastDistance === 'function') {
      const hitDist = raycastDistance([ex, ey, ez], [ax, ay, az], this.targetDistance + this.wallMargin);
      if (typeof hitDist === 'number' && Number.isFinite(hitDist) && hitDist >= 0 && hitDist < this.targetDistance + this.wallMargin) {
        allowedDist = Math.max(0, hitDist - this.wallMargin);
        hitWall = true;
      }
    }
    this.occludedByWall = hitWall;

    // Fast pull-in (instant clamp to stay in front of wall), smooth relax-out
    if (allowedDist <= this.currentDistance) {
      this.currentDistance = allowedDist;
    } else {
      const k = 1 - Math.exp(-Math.max(0.001, dt) * this.relaxSpeed);
      this.currentDistance += (allowedDist - this.currentDistance) * k;
      if (Math.abs(allowedDist - this.currentDistance) < 0.005) {
        this.currentDistance = allowedDist;
      }
    }

    const effectiveFirstPerson = this.currentDistance < this.autoFirstPersonDist;
    if (effectiveFirstPerson) {
      return {
        camPos: [ex, ey, ez],
        lookAt: [ex + dx, ey + dy, ez + dz],
        distance: 0,
        effectiveFirstPerson: true,
        showSelfAvatar: false,
        occludedByWall: hitWall,
      };
    }

    const cx = ex + ax * this.currentDistance;
    const cy = ey + ay * this.currentDistance;
    const cz = ez + az * this.currentDistance;
    return {
      camPos: [cx, cy, cz],
      lookAt: [ex + dx * 4.0, ey + dy * 4.0, ez + dz * 4.0],
      distance: this.currentDistance,
      effectiveFirstPerson: false,
      showSelfAvatar: true,
      occludedByWall: hitWall,
    };
  }
}
