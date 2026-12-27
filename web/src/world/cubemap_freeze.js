// Stationary distant-backdrop Cubemap freezer (mobile thermal / draw-call saver).
//
// When the player stands or sits still (camera translation < 0.05m for >= 2s,
// even while turning to look around), distant static meshes (> 15m) have zero
// parallax. We capture them into a lightweight 256x256 CubeCamera render target,
// hide those meshes, and show the cubemap backdrop. The instant the player moves
// again, all hidden meshes are restored in < 1ms.

export const FREEZE_DEFAULTS = {
  idleDelayMs: 2000,
  moveThresholdM: 0.05,
  farDistanceM: 15.0,
  cubeResolution: 256,
};

/**
 * Pure state machine for stationary-freeze detection (unit-testable in Node
 * without WebGL/three.js).
 */
export class FreezeStateMachine {
  constructor(opts = {}) {
    this.idleDelayMs = opts.idleDelayMs ?? FREEZE_DEFAULTS.idleDelayMs;
    this.moveThresholdM = opts.moveThresholdM ?? FREEZE_DEFAULTS.moveThresholdM;
    this.enabled = opts.enabled ?? true;
    this.frozen = false;
    this._anchor = null;
    this._stillSince = null;
  }

  setEnabled(v) {
    this.enabled = !!v;
    if (!this.enabled) {
      this.frozen = false;
      this._stillSince = null;
    }
  }

  /**
   * Advance state machine with current camera position (x, y, z) and timestamp (ms).
   * Returns 'freeze' | 'unfreeze' | 'none'.
   */
  update(pos, nowMs) {
    if (!this.enabled || !pos) {
      if (this.frozen) {
        this.frozen = false;
        return 'unfreeze';
      }
      return 'none';
    }
    const x = Number(pos.x) || 0;
    const y = Number(pos.y) || 0;
    const z = Number(pos.z) || 0;
    if (!this._anchor) {
      this._anchor = { x, y, z };
      this._stillSince = nowMs;
      return 'none';
    }
    const moved = Math.hypot(x - this._anchor.x, y - this._anchor.y, z - this._anchor.z);
    if (moved > this.moveThresholdM) {
      this._anchor = { x, y, z };
      this._stillSince = nowMs;
      if (this.frozen) {
        this.frozen = false;
        return 'unfreeze';
      }
      return 'none';
    }
    if (!this.frozen && this._stillSince != null && (nowMs - this._stillSince) >= this.idleDelayMs) {
      this.frozen = true;
      return 'freeze';
    }
    return 'none';
  }

  forceUnfreeze() {
    this._stillSince = null;
    if (this.frozen) {
      this.frozen = false;
      return true;
    }
    return false;
  }
}

/**
 * Three.js WebGL driver wrapping FreezeStateMachine.
 */
export class StaticBackdropFreezer {
  constructor(THREE, renderer, scene, camera, opts = {}) {
    this.THREE = THREE;
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.farDistanceM = opts.farDistanceM ?? FREEZE_DEFAULTS.farDistanceM;
    this.cubeResolution = opts.cubeResolution ?? FREEZE_DEFAULTS.cubeResolution;
    this.sm = new FreezeStateMachine(opts);
    this._hiddenMeshes = [];
    this._savedBackground = null;
    this._cubeTarget = null;
    this._cubeCamera = null;
    this._tmpPos = new THREE.Vector3();
  }

  setEnabled(v) {
    this.sm.setEnabled(v);
    if (!v) this._restore();
  }

  isFrozen() {
    return this.sm.frozen;
  }

  hiddenCount() {
    return this._hiddenMeshes.length;
  }

  update(camPos, nowMs, candidateGroups = []) {
    const action = this.sm.update(camPos, nowMs);
    if (action === 'freeze') {
      this._captureAndHide(candidateGroups);
    } else if (action === 'unfreeze') {
      this._restore();
    }
    return this.sm.frozen;
  }

  _captureAndHide(candidateGroups) {
    const THREE = this.THREE;
    const farSq = this.farDistanceM * this.farDistanceM;
    const camPos = this.camera.position;
    const toHide = [];
    for (const grp of candidateGroups) {
      if (!grp || !grp.visible) continue;
      grp.traverse((obj) => {
        if (!obj.isMesh || !obj.visible) return;
        // Keep nearby avatars & interactive objects live
        if (obj.userData?.slAgentId || obj.userData?.isAvatar) return;
        obj.getWorldPosition(this._tmpPos);
        if (this._tmpPos.distanceToSquared(camPos) > farSq) {
          toHide.push(obj);
        }
      });
    }
    if (toHide.length < 4) {
      // Not enough distant meshes to justify a cubemap capture
      this.sm.frozen = false;
      return;
    }
    if (!this._cubeTarget) {
      this._cubeTarget = new THREE.WebGLCubeRenderTarget(this.cubeResolution, {
        generateMipmaps: false,
        minFilter: THREE.LinearFilter,
        magFilter: THREE.LinearFilter,
      });
      this._cubeCamera = new THREE.CubeCamera(this.farDistanceM * 0.85, 2000, this._cubeTarget);
    }
    this._cubeCamera.position.copy(camPos);
    this._cubeCamera.update(this.renderer, this.scene);
    this._savedBackground = this.scene.background;
    this.scene.background = this._cubeTarget.texture;
    for (const obj of toHide) {
      obj.visible = false;
    }
    this._hiddenMeshes = toHide;
  }

  _restore() {
    if (this._hiddenMeshes.length) {
      for (const obj of this._hiddenMeshes) obj.visible = true;
      this._hiddenMeshes = [];
    }
    if (this._savedBackground !== null || this.scene.background === this._cubeTarget?.texture) {
      this.scene.background = this._savedBackground;
      this._savedBackground = null;
    }
  }

  dispose() {
    this._restore();
    this._cubeTarget?.dispose();
    this._cubeTarget = null;
    this._cubeCamera = null;
  }
}
