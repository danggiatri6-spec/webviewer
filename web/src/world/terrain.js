// InRealm terrain layer for three.js: heightmap PNG -> Z-up grid mesh with
// per-vertex Sand/Grass/Rock splat weights. Same grid indexing, Z formula,
// normals and fallback splat heuristic as the Viewer's
// InRealmTerrainRenderer::buildTerrainMesh (X east, Y north, Z up).

import * as THREE from 'three';
import { loadImagePixels } from './pixels.js';

const COLOR_SAND = new THREE.Color(0xc9b276);
const COLOR_GRASS = new THREE.Color(0x3c7a36);
const COLOR_ROCK = new THREE.Color(0x6f6b63);

export async function buildTerrain(sceneDesc, shared) {
  const world = sceneDesc.world;
  if (!world.hasTerrain) return null;
  const terrain = world.terrain;
  const [sizeX, sizeY] = terrain.sizeMeters;
  const [hMin, hMax] = terrain.heightRangeMeters;
  const spanH = hMax - hMin;
  const anchor = world.anchor;
  const minX = world.bounds.min[0];
  const minY = world.bounds.min[1];

  const assetBase = sceneDesc.assetBase || '/assets/';
  const hm = await loadImagePixels(`${assetBase}${terrain.heightmap}`);
  const W = hm.width;
  const H = hm.height;
  if (W < 2 || H < 2) throw new Error('heightmap is too small');

  const heights = new Float32Array(W * H);
  for (let i = 0; i < W * H; i++) heights[i] = hm.data[i * 4] / 255;

  let splat = null;
  if (terrain.splatmap) {
    try {
      const sm = await loadImagePixels(`${assetBase}${terrain.splatmap}`);
      if (sm.width === W && sm.height === H) splat = sm;
    } catch (err) {
      console.warn('splatmap unavailable, using heuristic weights', err);
    }
  }

  const dx = sizeX / (W - 1);
  const dy = sizeY / (H - 1);
  const positions = new Float32Array(W * H * 3);
  const normals = new Float32Array(W * H * 3);
  const weights = new Float32Array(W * H * 3);

  const localZ = (gx, gy) => hMin + Math.max(0, Math.min(1, heights[gy * W + gx])) * spanH;

  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const idx = y * W + x;
      const xm = x > 0 ? x - 1 : x;
      const xp = x + 1 < W ? x + 1 : x;
      const ym = y > 0 ? y - 1 : y;
      const yp = y + 1 < H ? y + 1 : y;
      const dzdx = (localZ(xp, y) - localZ(xm, y)) / ((xp - xm) * dx);
      const dzdy = (localZ(x, yp) - localZ(x, ym)) / ((yp - ym) * dy);
      let nx = -dzdx;
      let ny = -dzdy;
      let nz = 1;
      const inv = 1 / Math.hypot(nx, ny, nz);
      nx *= inv; ny *= inv; nz *= inv;

      positions[idx * 3 + 0] = minX + x * dx;
      positions[idx * 3 + 1] = minY + y * dy;
      positions[idx * 3 + 2] = anchor[2] + localZ(x, y);
      normals[idx * 3 + 0] = nx;
      normals[idx * 3 + 1] = ny;
      normals[idx * 3 + 2] = nz;

      if (splat) {
        let s = splat.data[idx * 4] / 255;
        let g = splat.data[idx * 4 + 1] / 255;
        let r = splat.data[idx * 4 + 2] / 255;
        const sum = s + g + r;
        if (sum > 1e-4) { s /= sum; g /= sum; r /= sum; } else { s = 0; g = 1; r = 0; }
        weights[idx * 3 + 0] = s;
        weights[idx * 3 + 1] = g;
        weights[idx * 3 + 2] = r;
      } else {
        const n = Math.max(0, Math.min(1, heights[idx]));
        const slope = 1 - Math.max(0, Math.min(1, nz));
        const rock = Math.max(0, Math.min(1, Math.max(0, slope - 0.18) * 4.5 + Math.max(0, n - 0.72) * 2.5));
        const sand = Math.max(0, Math.min(1, (0.24 - n) * 5)) * (1 - rock);
        const grass = Math.max(0, 1 - rock - sand);
        const sum = sand + grass + rock;
        weights[idx * 3 + 0] = sum > 1e-5 ? sand / sum : 0;
        weights[idx * 3 + 1] = sum > 1e-5 ? grass / sum : 1;
        weights[idx * 3 + 2] = sum > 1e-5 ? rock / sum : 0;
      }
    }
  }

  const indices = new Uint32Array((W - 1) * (H - 1) * 6);
  let o = 0;
  for (let y = 0; y < H - 1; y++) {
    for (let x = 0; x < W - 1; x++) {
      const i0 = y * W + x;
      const i1 = i0 + 1;
      const i2 = i0 + W;
      const i3 = i2 + 1;
      indices[o++] = i0; indices[o++] = i1; indices[o++] = i2;
      indices[o++] = i1; indices[o++] = i3; indices[o++] = i2;
    }
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new THREE.BufferAttribute(normals, 3));
  geometry.setAttribute('aWeights', new THREE.BufferAttribute(weights, 3));
  geometry.setIndex(new THREE.BufferAttribute(indices, 1));
  geometry.computeBoundingSphere();

  const material = new THREE.ShaderMaterial({
    uniforms: {
      uSunDir: shared.sunDir,
      uSunColor: shared.sunColor,
      uAmbientSky: shared.ambientSky,
      uAmbientGround: shared.ambientGround,
      uFogColor: shared.fogColor,
      uFogNear: shared.fogNear,
      uFogFar: shared.fogFar,
      uColorSand: { value: COLOR_SAND },
      uColorGrass: { value: COLOR_GRASS },
      uColorRock: { value: COLOR_ROCK },
    },
    vertexShader: /* glsl */`
      attribute vec3 aWeights;
      varying vec3 vWorldPos;
      varying vec3 vNormal;
      varying vec3 vWeights;
      void main() {
        vWeights = aWeights;
        vNormal = normal;
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vWorldPos = wp.xyz;
        gl_Position = projectionMatrix * viewMatrix * wp;
      }
    `,
    fragmentShader: /* glsl */`
      uniform vec3 uSunDir, uSunColor, uAmbientSky, uAmbientGround, uFogColor;
      uniform vec3 uColorSand, uColorGrass, uColorRock;
      uniform float uFogNear, uFogFar;
      varying vec3 vWorldPos;
      varying vec3 vNormal;
      varying vec3 vWeights;

      float hash21(vec2 p) {
        p = fract(p * vec2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return fract(p.x * p.y);
      }
      float vnoise(vec2 p) {
        vec2 i = floor(p);
        vec2 f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        float a = hash21(i);
        float b = hash21(i + vec2(1.0, 0.0));
        float c = hash21(i + vec2(0.0, 1.0));
        float d = hash21(i + vec2(1.0, 1.0));
        return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
      }

      void main() {
        vec3 w = max(vWeights, vec3(0.0));
        w /= (w.x + w.y + w.z + 1e-5);
        float n1 = vnoise(vWorldPos.xy * 0.18);
        float n2 = vnoise(vWorldPos.xy * 1.3);
        float n3 = vnoise(vWorldPos.xy * 6.1);

        // Patchy transitions between sand / grass / rock.
        vec3 ww = w;
        ww.x *= 0.75 + 0.5 * n1;
        ww.y *= 0.85 + 0.3 * n2;
        ww.z *= 0.8 + 0.4 * n2;
        ww /= (ww.x + ww.y + ww.z + 1e-5);

        vec3 col = ww.x * uColorSand * (0.86 + 0.26 * n2)
                 + ww.y * uColorGrass * (0.78 + 0.36 * n2 + 0.10 * n3)
                 + ww.z * uColorRock * (0.80 + 0.30 * n3);

        vec3 N = normalize(vNormal);
        float ndl = max(dot(N, uSunDir), 0.0);
        vec3 amb = mix(uAmbientGround, uAmbientSky, clamp(N.z * 0.5 + 0.5, 0.0, 1.0));
        vec3 lit = col * (amb + uSunColor * ndl);

        // Wet darkening just above the waterline (anchor z + 0.55 m).
        float wet = smoothstep(0.9, 0.15, vWorldPos.z);
        lit *= mix(1.0, 0.62, wet * 0.8);

        float dist = length(cameraPosition - vWorldPos);
        float fog = smoothstep(uFogNear, uFogFar, dist);
        gl_FragColor = vec4(mix(lit, uFogColor, fog), 1.0);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  });

  const mesh = new THREE.Mesh(geometry, material);
  mesh.name = 'inrealm-terrain';
  mesh.frustumCulled = false;
  return mesh;
}