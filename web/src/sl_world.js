// Live Second Life region overlay for three.js (Stage 3).
//
// Consumes prioritized JSON snapshots from GET /sl-api/sl/world/snapshot
// (decoded from real SL ObjectUpdate / ObjectUpdateCompressed /
// ImprovedTerseObjectUpdate / CoarseLocationUpdate / KillObject packets)
// and renders them into a lightweight THREE.Group using shared geometries and
// materials so mobile GPUs stay smooth.

import * as THREE from 'three';
import { enforceBackfaceCulling } from './world/backface_cull.js';
import {
  DEFAULT_PROXY_THRESHOLD_M,
  createDistantProxyCloud,
  shouldUseDistantProxy,
} from './world/distant_proxy.js';
import { SlLabelManager } from './world/sl_labels.js';

const TIER_COLORS = {
  P0: 0x38bdf8, // nearby avatar (cyan)
  P1: 0xf59e0b, // interactive / clickable prim (amber)
  P2: 0x94a3b8, // near building / structure (slate)
  P3: 0x64748b, // mid decor (muted slate)
  P4: 0x475569, // far silhouette
};

export class SlWorldOverlay {
  constructor(scene, { fetchTextureBlob = null, fetchMeshJson = null, maxTextures = 64, maxMeshes = 48 } = {}) {
    this.scene = scene;
    this.fetchTextureBlob = fetchTextureBlob;
    this.fetchMeshJson = fetchMeshJson;
    this.maxTextures = maxTextures;
    this.maxMeshes = maxMeshes;
    this._texCache = new Map();     // `${texId}_${tier}` -> THREE.Texture
    this._texInflight = new Set();  // `${texId}_${tier}`
    this._texMaterials = new Map(); // `${texId}_${tier}` -> THREE.MeshStandardMaterial
    this._meshGeoCache = new Map(); // `${meshId}_${tier}` -> THREE.BufferGeometry
    this._meshInflight = new Set(); // `${meshId}_${tier}`
    this._raycaster = new THREE.Raycaster();
    this._raycaster.far = 64;
    this.group = new THREE.Group();
    this.group.name = 'SlLiveWorld';
    this.group.visible = false;
    this.proxyThresholdM = DEFAULT_PROXY_THRESHOLD_M;
    this._proxyIds = new Set();
    this.proxyCloud = createDistantProxyCloud(THREE);
    this.group.add(this.proxyCloud.object);
    this.labels = new SlLabelManager(THREE, this.group);
    this.scene.add(this.group);

    this.meshes = new Map();       // localId -> THREE.Mesh
    this.coarseMeshes = new Map(); // agentId -> THREE.Mesh
    this.terrainMesh = null;
    this.waterMesh = null;
    this.lastTerrainRev = -1;
    this.lastRevision = -1;
    this.origin = [128, 128, 25];

    // Shared lightweight geometries & materials (minimizes GPU memory on mobile)
    this._boxGeo = new THREE.BoxGeometry(1, 1, 1);
    this._avatarGeo = new THREE.CylinderGeometry(0.32, 0.36, 1.75, 10);
    // Rotate cylinder so its height axis aligns with Z-up (matching WorldRenderer)
    this._avatarGeo.rotateX(Math.PI / 2);
    // Lightweight segmented humanoid parts (shared across all avatars)
    this._avHeadGeo = new THREE.SphereGeometry(0.15, 10, 8);
    this._avTorsoGeo = new THREE.BoxGeometry(0.38, 0.22, 0.56);
    this._avLimbGeo = new THREE.BoxGeometry(0.11, 0.11, 0.58);
    this._avLimbGeo.translate(0, 0, -0.26); // pivot at shoulder / hip

    this._materials = {};
    for (const [tier, hex] of Object.entries(TIER_COLORS)) {
      this._materials[tier] = new THREE.MeshStandardMaterial({
      side: THREE.FrontSide,
        color: hex,
        roughness: 0.72,
        metalness: 0.08,
      });
    }
    this._coarseMat = new THREE.MeshStandardMaterial({
      color: 0x22d3ee,
      roughness: 0.5,
      metalness: 0.1,
      transparent: true,
      opacity: 0.85,
    });
  }

  _buildAvatarRig(mat) {
    const grp = new THREE.Group();
    const head = new THREE.Mesh(this._avHeadGeo, mat);
    head.position.set(0, 0, 0.72);
    const torso = new THREE.Mesh(this._avTorsoGeo, mat);
    torso.position.set(0, 0, 0.28);
    const armL = new THREE.Mesh(this._avLimbGeo, mat);
    armL.position.set(0, 0.25, 0.50);
    const armR = new THREE.Mesh(this._avLimbGeo, mat);
    armR.position.set(0, -0.25, 0.50);
    const legL = new THREE.Mesh(this._avLimbGeo, mat);
    legL.position.set(0, 0.11, -0.02);
    const legR = new THREE.Mesh(this._avLimbGeo, mat);
    legR.position.set(0, -0.11, -0.02);
    grp.add(head, torso, armL, armR, legL, legR);
    grp.userData.parts = { head, torso, armL, armR, legL, legR };
    grp.userData.torso = torso;
    return grp;
  }

  updateAnimations(timeSec) {
    if (!this.group.visible) return;
    const t = Number(timeSec) || 0;
    for (const obj of this.meshes.values()) {
      if (!obj.userData?.slIsAvatar || !obj.userData.parts) continue;
      const { torso, armL, armR, legL, legR } = obj.userData.parts;
      const pose = obj.userData.slPose || 'stand';
      if (pose === 'walk' || pose === 'run') {
        const freq = pose === 'run' ? 11.0 : 6.5;
        const amp = pose === 'run' ? 0.85 : 0.45;
        const sw = Math.sin(t * freq) * amp;
        armL.rotation.y = sw;
        armR.rotation.y = -sw;
        legL.rotation.y = -sw;
        legR.rotation.y = sw;
        torso.position.z = 0.28 + Math.abs(Math.cos(t * freq)) * 0.03;
      } else if (pose === 'sit') {
        armL.rotation.y = -0.3;
        armR.rotation.y = -0.3;
        legL.rotation.y = -1.45;
        legR.rotation.y = -1.45;
        torso.position.z = 0.20;
      } else if (pose === 'fly') {
        const bob = Math.sin(t * 2.5) * 0.08;
        armL.rotation.y = 0.35;
        armR.rotation.y = 0.35;
        legL.rotation.y = 0.25;
        legR.rotation.y = 0.15;
        torso.position.z = 0.34 + bob;
      } else if (pose === 'typing') {
        const tap = Math.sin(t * 14.0) * 0.12;
        armL.rotation.y = -0.95 + tap;
        armR.rotation.y = -0.95 - tap;
        legL.rotation.y = 0;
        legR.rotation.y = 0;
        torso.position.z = 0.28;
      } else {
        const breath = Math.sin(t * 1.8) * 0.015;
        armL.rotation.y = breath;
        armR.rotation.y = -breath;
        legL.rotation.y = 0;
        legR.rotation.y = 0;
        torso.position.z = 0.28 + breath * 0.5;
      }
    }
  }

  setProxyThreshold(meters) {
    const m = Number(meters);
    if (Number.isFinite(m) && m >= 16) this.proxyThresholdM = m;
  }

  setVisible(v) {
    this.group.visible = !!v;
  }

  isVisible() {
    return this.group.visible;
  }

  /**
   * Apply a snapshot returned by GET /sl-api/sl/world/snapshot.
   * Positions are placed relative to the avatar's SL position around `anchor`
   * in the local three.js world so the user immediately sees the live region.
   */
  applySnapshot(snap, anchor = { x: 0, y: 0, z: 2 }) {
    if (!snap || !snap.ok) return;
    if (Array.isArray(snap.position) && snap.position.length >= 3) {
      this.origin = [Number(snap.position[0]) || 128, Number(snap.position[1]) || 128, Number(snap.position[2]) || 25];
    }
    const [ox, oy, oz] = this.origin;
    const ax = Number(anchor?.x) || 0;
    const ay = Number(anchor?.y) || 0;
    const az = Number(anchor?.z) || 2;

    const seenIds = new Set();
    const proxyObjects = [];
    const nextProxyIds = new Set();
    const objs = Array.isArray(snap.objects) ? snap.objects : [];
    for (const o of objs) {
      const lid = o.localId;
      if (lid == null) continue;
      const useProxy = shouldUseDistantProxy(o, {
        thresholdM: this.proxyThresholdM,
        wasProxy: this._proxyIds.has(lid),
      });
      if (useProxy) {
        nextProxyIds.add(lid);
        proxyObjects.push(o);
        continue;
      }
      seenIds.add(lid);
      let mesh = this.meshes.get(lid);
      const isAv = !!o.isAvatar;
      const tier = TIER_COLORS[o.priority] ? o.priority : (isAv ? 'P0' : 'P2');
      const mat = this._materials[tier];

      const bakedUpper = isAv && o.appearance?.upperTexId ? String(o.appearance.upperTexId) : '';
      const texId = isAv ? bakedUpper : (o.textureId ? String(o.textureId) : '');
      const texKey = texId ? `${texId}_${tier}` : '';
      const cachedTexMat = texKey ? this._texMaterials.get(texKey) : null;
      const targetMat = cachedTexMat || mat;

      if (!mesh) {
        mesh = isAv ? this._buildAvatarRig(targetMat) : new THREE.Mesh(this._boxGeo, targetMat);
        mesh.userData.slLocalId = lid;
        mesh.userData.slFullId = o.fullId || '';
        mesh.userData.slName = o.name || '';
        mesh.userData.slText = o.text || '';
        mesh.userData.slIsAvatar = isAv;
        mesh.userData.slPose = o.pose || 'stand';
        mesh.userData.slClickAction = Number(o.clickAction) || 0;
        mesh.userData.slTexKey = texKey;
        if (isAv) {
          mesh.traverse((child) => {
            child.userData.slLocalId = lid;
            child.userData.slFullId = o.fullId || '';
            child.userData.slName = o.name || '';
            child.userData.slIsAvatar = true;
          });
        }
        this.group.add(mesh);
        this.meshes.set(lid, mesh);
      } else {
        mesh.userData.slTexKey = texKey;
        if (isAv) {
          mesh.userData.slPose = o.pose || 'stand';
          if (cachedTexMat && mesh.userData.torso && mesh.userData.torso.material !== cachedTexMat) {
            mesh.userData.torso.material = cachedTexMat;
          }
        } else if (cachedTexMat && mesh.material !== cachedTexMat) {
          mesh.material = cachedTexMat;
        } else if (!texKey && mesh.material !== mat) {
          mesh.material = mat;
        }
      }

      if (texId && !cachedTexMat && this.fetchTextureBlob && !this._texInflight.has(texKey)) {
        this._loadTextureForKey(texId, tier, texKey, o.color);
      }
      const meshId = !isAv && o.meshId ? String(o.meshId) : '';
      const meshKey = meshId ? `${meshId}_${tier}` : '';
      mesh.userData.slMeshKey = meshKey;
      const cachedGeo = meshKey ? this._meshGeoCache.get(meshKey) : null;
      if (cachedGeo && mesh.geometry !== cachedGeo) {
        mesh.geometry = cachedGeo;
      } else if (meshId && !cachedGeo && this.fetchMeshJson && !this._meshInflight.has(meshKey)) {
        this._loadMeshForKey(meshId, tier, meshKey);
      }

      const pos = Array.isArray(o.position) ? o.position : [ox, oy, oz];
      mesh.position.set(
        ax + (Number(pos[0]) - ox),
        ay + (Number(pos[1]) - oy),
        az + (Number(pos[2]) - oz),
      );
      if (!isAv) {
        const sc = Array.isArray(o.scale) ? o.scale : [1, 1, 1];
        mesh.scale.set(
          Math.max(0.05, Math.min(64, Number(sc[0]) || 1)),
          Math.max(0.05, Math.min(64, Number(sc[1]) || 1)),
          Math.max(0.05, Math.min(64, Number(sc[2]) || 1)),
        );
        if (Array.isArray(o.rotation) && o.rotation.length === 4) {
          mesh.quaternion.set(o.rotation[0], o.rotation[1], o.rotation[2], o.rotation[3]);
        }
      }
    }

    // Remove killed / out-of-range objects
    for (const [lid, mesh] of this.meshes.entries()) {
      if (!seenIds.has(lid)) {
        this.group.remove(mesh);
        this.meshes.delete(lid);
      }
    }
    this._proxyIds = nextProxyIds;
    this.proxyCloud.update(proxyObjects, this.origin, { x: ax, y: ay, z: az });
    this.labels.sync(objs, this.origin, { x: ax, y: ay, z: az });

    // Coarse nearby avatars (excluding self)
    const seenAv = new Set();
    const avs = Array.isArray(snap.avatars) ? snap.avatars : [];
    for (const av of avs) {
      if (av.isSelf || !av.agentId) continue;
      seenAv.add(av.agentId);
      let mesh = this.coarseMeshes.get(av.agentId);
      if (!mesh) {
        mesh = new THREE.Mesh(this._avatarGeo, this._coarseMat);
        mesh.userData.slAgentId = av.agentId;
        this.group.add(mesh);
        this.coarseMeshes.set(av.agentId, mesh);
      }
      const p = Array.isArray(av.position) ? av.position : [ox, oy, oz];
      mesh.position.set(
        ax + (Number(p[0]) - ox),
        ay + (Number(p[1]) - oy),
        az + (Number(p[2]) - oz),
      );
    }
    for (const [aid, mesh] of this.coarseMeshes.entries()) {
      if (!seenAv.has(aid)) {
        this.group.remove(mesh);
        this.coarseMeshes.delete(aid);
      }
    }

    this.lastRevision = snap.revision ?? this.lastRevision;
  }

  applyTerrain(terrainSnap, anchor = { x: 0, y: 0, z: 2 }) {
    if (!terrainSnap || !terrainSnap.ok || !Array.isArray(terrainSnap.heights)) return;
    if (terrainSnap.patchesDecoded === 0) return;
    if (terrainSnap.revision === this.lastTerrainRev && this.terrainMesh) return;

    const n = Number(terrainSnap.gridSize) || 64;
    const regionSize = Number(terrainSnap.regionSize) || 256;
    const heights = terrainSnap.heights;
    if (heights.length < n * n) return;

    const [ox, oy, oz] = this.origin;
    const ax = Number(anchor?.x) || 0;
    const ay = Number(anchor?.y) || 0;
    const az = Number(anchor?.z) || 2;
    const waterH = Number(terrainSnap.waterHeight) || 20;

    if (this.terrainMesh) {
      this.group.remove(this.terrainMesh);
      this.terrainMesh.geometry.dispose();
      this.terrainMesh.material.dispose();
      this.terrainMesh = null;
    }
    if (this.waterMesh) {
      this.group.remove(this.waterMesh);
      this.waterMesh.geometry.dispose();
      this.waterMesh.material.dispose();
      this.waterMesh = null;
    }

    const geo = new THREE.PlaneGeometry(regionSize, regionSize, n - 1, n - 1);
    const posAttr = geo.attributes.position;
    const colors = new Float32Array(posAttr.count * 3);
    const c = new THREE.Color();
    for (let gy = 0; gy < n; gy++) {
      for (let gx = 0; gx < n; gx++) {
        // PlaneGeometry rows go from +Y (top) to -Y (bottom); flip gy so SL Y=0 is south
        const vIdx = (n - 1 - gy) * n + gx;
        const h = Number(heights[gy * n + gx]) || waterH;
        posAttr.setZ(vIdx, h - oz);
        if (h < waterH + 1.0) c.setHex(0xc2b280);       // sand
        else if (h < waterH + 14.0) c.setHex(0x4d7c4f); // grass
        else c.setHex(0x78716c);                         // stone
        colors[vIdx * 3] = c.r;
        colors[vIdx * 3 + 1] = c.g;
        colors[vIdx * 3 + 2] = c.b;
      }
    }
    geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    geo.computeVertexNormals();

    const mat = new THREE.MeshStandardMaterial({
      vertexColors: true,
      roughness: 0.92,
      metalness: 0.02,
      side: THREE.FrontSide,
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(ax + (regionSize * 0.5 - ox), ay + (regionSize * 0.5 - oy), az);
    this.group.add(mesh);
    this.terrainMesh = mesh;
    if (this.waterMesh) {
      this.group.remove(this.waterMesh);
      this.waterMesh.geometry.dispose();
      this.waterMesh.material.dispose();
      this.waterMesh = null;
    }
    const wGeo = new THREE.PlaneGeometry(regionSize, regionSize, 1, 1);
    const wMat = new THREE.MeshStandardMaterial({
      color: 0x0ea5e9,
      roughness: 0.22,
      metalness: 0.15,
      transparent: true,
      opacity: 0.62,
      side: THREE.FrontSide,
      depthWrite: false,
    });
    const water = new THREE.Mesh(wGeo, wMat);
    water.name = 'slWaterPlane';
    water.position.set(ax + (regionSize * 0.5 - ox), ay + (regionSize * 0.5 - oy), az + (waterH - oz));
    this.group.add(water);
    this.waterMesh = water;
    this.lastTerrainRev = terrainSnap.revision;
  }

  clear() {
    for (const mesh of this.meshes.values()) this.group.remove(mesh);
    for (const mesh of this.coarseMeshes.values()) this.group.remove(mesh);
    if (this.terrainMesh) {
      this.group.remove(this.terrainMesh);
      this.terrainMesh.geometry.dispose();
      this.terrainMesh.material.dispose();
      this.terrainMesh = null;
    }
    this.meshes.clear();
    this._proxyIds.clear();
    this.proxyCloud.clear();
    this.labels.clear();
    this.coarseMeshes.clear();
    this.lastTerrainRev = -1;
    this.lastRevision = -1;
  }

  async _loadTextureForKey(texId, tier, texKey, color) {
    this._texInflight.add(texKey);
    try {
      const blob = await this.fetchTextureBlob(texId, tier);
      if (!blob) return;
      const bitmap = await createImageBitmap(blob);
      const tex = new THREE.Texture(bitmap);
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.needsUpdate = true;
      const matOpts = { map: tex, roughness: 0.78, metalness: 0.04 };
      if (Array.isArray(color) && color.length >= 4) {
        matOpts.color = new THREE.Color(color[0], color[1], color[2]);
        if (color[3] < 0.98) {
          matOpts.transparent = true;
          matOpts.opacity = Math.max(0.08, color[3]);
        }
      }
      const mat = new THREE.MeshStandardMaterial(matOpts);
      // Bounded LRU eviction for mobile GPU memory safety
      if (this._texCache.size >= this.maxTextures) {
        const oldestKey = this._texCache.keys().next().value;
        this._texCache.get(oldestKey)?.dispose();
        this._texCache.delete(oldestKey);
        this._texMaterials.get(oldestKey)?.dispose();
        this._texMaterials.delete(oldestKey);
      }
      this._texCache.set(texKey, tex);
      this._texMaterials.set(texKey, mat);
      for (const m of this.meshes.values()) {
        if (m.userData.slTexKey === texKey) m.material = mat;
      }
    } catch (_) {
      // Ignore individual texture fetch/decode failures; fallback color stays visible
    } finally {
      this._texInflight.delete(texKey);
    }
  }

  async _loadMeshForKey(meshId, tier, meshKey) {
    this._meshInflight.add(meshKey);
    try {
      const data = await this.fetchMeshJson(meshId, tier);
      if (!data || !data.ok || !Array.isArray(data.faces) || !data.faces.length) return;
      // Merge submesh faces into a single lightweight BufferGeometry
      const positions = [];
      const uvs = [];
      const indices = [];
      let vertOffset = 0;
      for (const f of data.faces) {
        if (!Array.isArray(f.positions) || !Array.isArray(f.indices)) continue;
        const nVerts = Math.floor(f.positions.length / 3);
        for (let i = 0; i < f.positions.length; i++) positions.push(f.positions[i]);
        if (Array.isArray(f.uvs) && f.uvs.length >= nVerts * 2) {
          for (let i = 0; i < nVerts * 2; i++) uvs.push(f.uvs[i]);
        } else {
          for (let i = 0; i < nVerts * 2; i++) uvs.push(0);
        }
        for (let i = 0; i < f.indices.length; i++) indices.push(f.indices[i] + vertOffset);
        vertOffset += nVerts;
      }
      if (!positions.length || !indices.length) return;
      const geo = new THREE.BufferGeometry();
      geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
      geo.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
      geo.setIndex(indices);
      geo.computeVertexNormals();
      if (this._meshGeoCache.size >= this.maxMeshes) {
        const oldest = this._meshGeoCache.keys().next().value;
        this._meshGeoCache.get(oldest)?.dispose();
        this._meshGeoCache.delete(oldest);
      }
      this._meshGeoCache.set(meshKey, geo);
      for (const m of this.meshes.values()) {
        if (m.userData.slMeshKey === meshKey) m.geometry = geo;
      }
    } catch (_) {
      // Fallback box geometry remains intact
    } finally {
      this._meshInflight.delete(meshKey);
    }
  }

  pickCenter(camera, { magneticRadius = 0.085, vibrate = true } = {}) {
    if (!this.group.visible || !camera || this.meshes.size === 0) return null;
    camera.updateMatrixWorld();
    this._raycaster.setFromCamera(new THREE.Vector2(0, 0), camera);
    const hits = this._raycaster.intersectObjects(Array.from(this.meshes.values()), false);
    let chosen = hits.length ? hits[0].object : null;

    // Mobile magnetic crosshair: if center ray missed, snap to nearest interactive
    // SL prim within magneticRadius (NDC) in front of the camera.
    if (!chosen && magneticRadius > 0) {
      const proj = new THREE.Vector3();
      let bestScore = Infinity;
      for (const m of this.meshes.values()) {
        if (!(m.userData.slClickAction > 0 || m.userData.slText)) continue;
        proj.copy(m.position).project(camera);
        if (proj.z < -1 || proj.z > 1) continue;
        const ndcDist = Math.hypot(proj.x, proj.y);
        if (ndcDist <= magneticRadius && ndcDist < bestScore) {
          bestScore = ndcDist;
          chosen = m;
        }
      }
    }

    if (!chosen || !chosen.userData?.slLocalId) {
      this._lastMagneticId = null;
      return null;
    }
    if (vibrate && chosen.userData.slLocalId !== this._lastMagneticId) {
      this._lastMagneticId = chosen.userData.slLocalId;
      try { if (navigator?.vibrate) navigator.vibrate(15); } catch (_) { /* ignore */ }
    }
    return {
      localId: chosen.userData.slLocalId,
      fullId: chosen.userData.slFullId || '',
      name: chosen.userData.slName || chosen.userData.slText || `SL Object #${chosen.userData.slLocalId}`,
    };
  }

  dispose() {
    this.clear();
    this.labels.dispose();
    this.proxyCloud.dispose();
    this.scene.remove(this.group);
    this._boxGeo.dispose();
    this._avatarGeo.dispose();
    for (const m of Object.values(this._materials)) m.dispose();
    for (const t of this._texCache.values()) t.dispose();
    for (const m of this._texMaterials.values()) m.dispose();
    for (const g of this._meshGeoCache.values()) g.dispose();
    this._texCache.clear();
    this._texMaterials.clear();
    this._meshGeoCache.clear();
    this._coarseMat.dispose();
  }
}
