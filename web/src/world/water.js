// InRealm water layer for three.js: a Z-up plane at the water level with a
// cheap sum-of-sines wave displacement, depth-ish shallow/deep colour blend,
// Fresnel sky mix and sun specular.

import * as THREE from 'three';

export function buildWater(sceneDesc, shared) {
  const water = sceneDesc.water;
  if (!water || !water.present) return null;
  const anchor = sceneDesc.world.anchor;
  const [sx, sy] = water.sizeMeters;
  const levelZ = anchor[2] + water.localWaterLevelMeters;

  const geo = new THREE.PlaneGeometry(sx, sy, 128, 128); // XY plane, normal +Z
  geo.translate(anchor[0], anchor[1], levelZ);

  const uniforms = {
    uTime: { value: 0 },
    uAmp: { value: water.waveAmplitude },
    uFreq: { value: water.waveFrequency },
    uFlow: { value: new THREE.Vector2(water.flowDirection[0], water.flowDirection[1]) },
    uShallow: { value: new THREE.Vector4(...water.shallowColor) },
    uDeep: { value: new THREE.Vector4(...water.deepColor) },
    uSunDir: shared.sunDir,
    uSunColor: shared.sunColor,
    uSkyColor: shared.ambientSky,
    uFogColor: shared.fogColor,
    uFogNear: shared.fogNear,
    uFogFar: shared.fogFar,
  };

  const material = new THREE.ShaderMaterial({
    uniforms,
    transparent: true,
    depthWrite: false,
    side: THREE.FrontSide,
    vertexShader: /* glsl */`
      uniform float uTime, uAmp, uFreq;
      uniform vec2 uFlow;
      varying vec3 vWorldPos;
      varying vec3 vNormal;
      varying float vWave;

      float waveH(vec2 p) {
        vec2 d = normalize(uFlow + vec2(1e-5));
        float a = sin(dot(p, d) * uFreq * 0.085 + uTime * 1.15);
        float b = sin((p.x * 0.7 - p.y * 0.6) * uFreq * 0.21 - uTime * 1.85);
        float c = sin((p.x * 0.35 + p.y * 0.9) * uFreq * 0.43 + uTime * 2.6);
        return a * 0.60 + b * 0.30 + c * 0.15;
      }

      void main() {
        vec4 wp = modelMatrix * vec4(position, 1.0);
        float h = waveH(wp.xy) * uAmp;
        float e = 0.75;
        float hx = waveH(wp.xy + vec2(e, 0.0)) * uAmp;
        float hy = waveH(wp.xy + vec2(0.0, e)) * uAmp;
        vNormal = normalize(vec3(-(hx - h) / e, -(hy - h) / e, 1.0));
        wp.z += h;
        vWave = h;
        vWorldPos = wp.xyz;
        gl_Position = projectionMatrix * viewMatrix * wp;
      }
    `,
    fragmentShader: /* glsl */`
      uniform vec4 uShallow, uDeep;
      uniform vec3 uSunDir, uSunColor, uSkyColor, uFogColor;
      uniform float uFogNear, uFogFar, uAmp;
      varying vec3 vWorldPos;
      varying vec3 vNormal;
      varying float vWave;

      void main() {
        vec3 N = normalize(vNormal);
        vec3 V = normalize(cameraPosition - vWorldPos);
        float fres = pow(1.0 - max(dot(N, V), 0.0), 3.0);
        float crest = clamp(vWave / max(uAmp, 0.001) * 0.42 + 0.5, 0.0, 1.0);
        vec4 base = mix(uDeep, uShallow, crest * 0.70);
        vec3 H = normalize(uSunDir + V);
        float spec = pow(max(dot(N, H), 0.0), 220.0);
        vec3 col = mix(base.rgb, uSkyColor * 0.9, fres * 0.50) + uSunColor * spec * 1.6;
        float alpha = mix(base.a, 0.97, fres * 0.65);
        float dist = length(cameraPosition - vWorldPos);
        float fog = smoothstep(uFogNear, uFogFar, dist);
        gl_FragColor = vec4(mix(col, uFogColor, fog), mix(alpha, 1.0, fog));
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  });

  const mesh = new THREE.Mesh(geo, material);
  mesh.name = 'inrealm-water';
  mesh.renderOrder = 2;
  mesh.frustumCulled = false;
  return mesh;
}