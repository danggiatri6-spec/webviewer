// WorldRenderer: owns the three.js scene/camera/renderer and applies the
// authoritative Player state received from the C++ host (with light
// interpolation between the 30 Hz state ticks).

import * as THREE from 'three';
import { buildSky } from './sky.js';
import { buildTerrain } from './terrain.js';
import { buildWater } from './water.js';
import { buildModels } from './models.js';
import { DprController, detectQuality, shortestAngle } from './quality.js';

const EYE_DEFAULT = 1.7;

export class WorldRenderer {
  constructor(canvas, sceneDesc, options = {}) {
    this.canvas = canvas;
    this.sceneDesc = sceneDesc;
    this.onToast = options.onToast || (() => {});

    // Render quality policy (desktop cap 2; mobile cap 1.5 / low-end 1.25 + DRS + draw distance)
    this.quality = options.quality || detectQuality({
      coarsePointer: matchMedia('(pointer: coarse)').matches,
      touch: 'ontouchstart' in window,
      deviceMemory: navigator.deviceMemory,
      hardwareConcurrency: navigator.hardwareConcurrency,
      devicePixelRatio: window.devicePixelRatio || 1,
    });
    this.dprController = this.quality.drsEnabled
      ? new DprController({ baseDpr: this.quality.baseDpr })
      : null;
    this.currentPixelRatio = this.quality.baseDpr;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(this.currentPixelRatio);
    this.renderer.setSize(window.innerWidth, window.innerHeight, false);
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = Math.max(0.3, Math.min(3, sceneDesc.environment?.exposure ?? 1.0));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(72, window.innerWidth / window.innerHeight, 0.08, 4000);
    this.camera.up.set(0, 0, 1);

    // Shared shader uniforms (same objects referenced by terrain / sky / water).
    this.shared = {
      sunDir: { value: new THREE.Vector3(0.42, 0.62, 0.66).normalize() },
      sunColor: { value: new THREE.Color(1, 1, 1) },
      ambientSky: { value: new THREE.Color(0.5, 0.6, 0.75) },
      ambientGround: { value: new THREE.Color(0.2, 0.22, 0.17) },
      fogColor: { value: new THREE.Color(0.78, 0.86, 0.94) },
      fogNear: { value: 180 },
      fogFar: { value: 900 },
    };

    this.water = null;
    this.modelsGroup = null;
    this.raycaster = new THREE.Raycaster();
    this.raycaster.far = 200;
    this.eyeHeight = EYE_DEFAULT;
    this.hasState = false;
    this.current = { x: 0, y: 0, z: 0, yaw: 0, pitch: 0 };
    this.target = { x: 0, y: 0, z: 0, yaw: 0, pitch: 0 };
    this._lastFrame = performance.now();
    this._clock = 0;
    this._prevYaw = 0;
    this._prevPitch = 0;
    this.frameCount = 0;
    this.paused = false;
    if (document.body) {
      document.body.dataset.quality = this.quality.mobile ? (this.quality.lowEnd ? 'mobile-low' : 'mobile') : 'desktop';
      document.body.dataset.dpr = String(this.currentPixelRatio);
    }

    window.addEventListener('resize', () => this.resize());
  }

  async init(onProgress = () => {}) {
    const desc = this.sceneDesc;
    onProgress('构建天空与光照…');
    await buildSky(desc, this.shared, this.scene);
    onProgress('加载地形高度图…');
    const terrain = await buildTerrain(desc, this.shared);
    if (terrain) this.scene.add(terrain);
    onProgress('生成海面…');
    this.water = buildWater(desc, this.shared);
    if (this.water) this.scene.add(this.water);
    onProgress('加载场景模型…');
    this.modelsGroup = await buildModels(desc, (msg) => this.onToast(msg));
    this.scene.add(this.modelsGroup);
    // Mobile draw distance: pull the fog far plane in so the 64/96 m cut is soft.
    if (this.quality.drawDistance > 0 && this.scene.fog) {
      const far = Math.min(this.scene.fog.far, this.quality.drawDistance);
      const near = Math.min(this.scene.fog.near, far * 0.45);
      this.scene.fog.near = near;
      this.scene.fog.far = far;
      this.shared.fogNear.value = near;
      this.shared.fogFar.value = far;
    }
    onProgress('场景就绪');
  }

  // Client-side pick for the crosshair (used to choose which entity to ask the
  // host to touch / pay). The host still validates reach and touchability.
  pickCenter() {
    if (!this.modelsGroup) return null;
    this.camera.updateMatrixWorld();
    this.raycaster.setFromCamera(new THREE.Vector2(0, 0), this.camera);
    const hits = this.raycaster.intersectObjects(this.modelsGroup.children, true);
    if (!hits.length) return null;
    let obj = hits[0].object;
    while (obj && !obj.userData.entityId) obj = obj.parent;
    return obj ? obj.userData.entityId : null;
  }

  resize() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / Math.max(1, h);
    this.camera.updateProjectionMatrix();
  }

  _applyPixelRatio(ratio) {
    if (!Number.isFinite(ratio) || ratio <= 0) return;
    this.currentPixelRatio = ratio;
    this.renderer.setPixelRatio(ratio);
    this.renderer.setSize(window.innerWidth, window.innerHeight, false);
    if (document.body) document.body.dataset.dpr = String(Math.round(ratio * 1000) / 1000);
  }

  qualityInfo() {
    return {
      mobile: this.quality.mobile,
      lowEnd: this.quality.lowEnd,
      baseDpr: this.quality.baseDpr,
      pixelRatio: this.currentPixelRatio,
      drsEnabled: this.quality.drsEnabled,
      degraded: this.dprController ? this.dprController.degraded : false,
      drawDistance: this.quality.drawDistance,
      shadowMap: this.quality.shadowMap,
    };
  }

  // Called when resuming from Pocket Mode so the interpolation clock does not jump.
  resetClock() {
    this._lastFrame = performance.now();
    this._prevYaw = this.current.yaw;
    this._prevPitch = this.current.pitch;
  }

  setPaused(paused) {
    this.paused = !!paused;
  }

  setSpawn(spawn) {
    this.current.x = this.target.x = spawn.x;
    this.current.y = this.target.y = spawn.y;
    this.current.z = this.target.z = spawn.z;
    this.current.yaw = this.target.yaw = spawn.yaw;
    this.current.pitch = this.target.pitch = 0;
  }

  setState(state) {
    this.target.x = state.pos[0];
    this.target.y = state.pos[1];
    this.target.z = state.pos[2];
    this.target.yaw = state.yaw;
    this.target.pitch = state.pitch;
    if (typeof state.eyeHeight === 'number') this.eyeHeight = state.eyeHeight;
    if (!this.hasState) {
      this.current = { ...this.target };
      this.hasState = true;
    }
  }

  renderFrame() {
    if (this.paused) return;
    const now = performance.now();
    this.frameCount += 1;
    const dt = Math.min(0.1, Math.max(0.001, (now - this._lastFrame) / 1000));
    this._lastFrame = now;
    this._clock += dt;

    // Exponential smoothing toward the authoritative state (hides 30 Hz ticks).
    const k = 1 - Math.exp(-dt * 22);
    const cur = this.current;
    const tgt = this.target;
    cur.x += (tgt.x - cur.x) * k;
    cur.y += (tgt.y - cur.y) * k;
    cur.z += (tgt.z - cur.z) * k;
    const dyaw = Math.atan2(Math.sin(tgt.yaw - cur.yaw), Math.cos(tgt.yaw - cur.yaw));
    cur.yaw += dyaw * k;
    cur.pitch += (tgt.pitch - cur.pitch) * k;

    const ex = cur.x;
    const ey = cur.y;
    const ez = cur.z + this.eyeHeight;
    const cp = Math.cos(cur.pitch);
    const dx = cp * Math.cos(cur.yaw);
    const dy = cp * Math.sin(cur.yaw);
    const dz = Math.sin(cur.pitch);
    this.camera.position.set(ex, ey, ez);
    this.camera.lookAt(ex + dx, ey + dy, ez + dz);

    // Dynamic resolution scaling: drop DPR while turning fast, restore after calm.
    if (this.dprController) {
      const angVel = Math.hypot(shortestAngle(cur.yaw - this._prevYaw), cur.pitch - this._prevPitch) / dt;
      const ratio = this.dprController.update(now, angVel);
      if (Math.abs(ratio - this.currentPixelRatio) > 1e-4) this._applyPixelRatio(ratio);
    }
    this._prevYaw = cur.yaw;
    this._prevPitch = cur.pitch;

    if (this.water) {
      this.water.material.uniforms.uTime.value = this._clock;
    }

    this.renderer.render(this.scene, this.camera);
  }

  // Native World → Take Snapshot: grab the current WebGL frame as a PNG data URL.
  // Renders synchronously first so the drawing buffer is valid even without
  // preserveDrawingBuffer, and works while Pocket Mode has the RAF loop paused.
  captureSnapshot() {
    const wasPaused = this.paused;
    if (wasPaused) {
      this.paused = false;
      this._lastFrame = performance.now();
    }
    try {
      this.renderFrame();
      return this.renderer.domElement.toDataURL('image/png');
    } finally {
      if (wasPaused) {
        this.paused = true;
        this._lastFrame = performance.now();
      }
    }
  }
}