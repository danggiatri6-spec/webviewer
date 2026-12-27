// Sky + lighting for the webviewer Player mode.
//  * v1 packs: equirectangular image on a Z-up sky sphere (rotation + exposure).
//  * v2 packs: procedural SL-native-sky fallback (gradient dome + sun) with
//    weather presets (clear / overcast / light-rain / heavy-rain / snow).

import * as THREE from 'three';
import { withAssetToken } from './pixels.js';

const WEATHER = {
  clear:      { zenith: 0x2f6fd0, horizon: 0xc7ddf2, sun: 1.0,  fogNear: 170, fogFar: 900 },
  overcast:   { zenith: 0x6f7f8f, horizon: 0xbfc8d0, sun: 0.22, fogNear: 80,  fogFar: 560 },
  'light-rain': { zenith: 0x55616e, horizon: 0xa9b4bd, sun: 0.12, fogNear: 60, fogFar: 460 },
  'heavy-rain': { zenith: 0x3c4650, horizon: 0x8a96a1, sun: 0.05, fogNear: 45, fogFar: 380 },
  snow:       { zenith: 0x9aa7b3, horizon: 0xdfe6ec, sun: 0.25, fogNear: 55,  fogFar: 420 },
};

// Sun placed so the default spawn view (looking +X) is front-lit.
export const SUN_DIR = new THREE.Vector3(-0.36, 0.44, 0.72).normalize();

function mixColorHex(a, b, t) {
  const ca = new THREE.Color(a);
  const cb = new THREE.Color(b);
  return ca.lerp(cb, t);
}

export function weatherLook(env) {
  const name = WEATHER[env.weather] ? env.weather : 'clear';
  const base = WEATHER.clear;
  const target = WEATHER[name];
  const t = name === 'clear' ? 0 : Math.max(0, Math.min(1, env.weatherIntensity ?? 0.6));
  const zenith = mixColorHex(base.zenith, target.zenith, t);
  const horizon = mixColorHex(base.horizon, target.horizon, t);
  const sun = base.sun + (target.sun - base.sun) * t;
  const fogNear = base.fogNear + (target.fogNear - base.fogNear) * t;
  const fogFar = base.fogFar + (target.fogFar - base.fogFar) * t;
  return { zenith, horizon, sun, fogNear, fogFar, name };
}

export async function buildSky(sceneDesc, shared, scene) {
  const env = sceneDesc.environment || {};
  const look = weatherLook(env);

  shared.fogColor.value.copy(look.horizon);
  shared.fogNear.value = look.fogNear;
  shared.fogFar.value = look.fogFar;
  shared.sunDir.value.copy(SUN_DIR);
  shared.sunColor.value.setRGB(1.0, 0.93, 0.80).multiplyScalar(1.15 * Math.max(0.08, look.sun));
  shared.ambientSky.value.setRGB(0.36, 0.50, 0.72).multiplyScalar(0.52 + 0.22 * look.sun);
  shared.ambientGround.value.setRGB(0.13, 0.14, 0.10);

  scene.fog = new THREE.Fog(look.horizon.getHex(), look.fogNear, look.fogFar);

  // Lights for GLB models (MeshStandardMaterial); terrain/water use shared uniforms.
  const sunLight = new THREE.DirectionalLight(0xfff1dd, 2.2 * Math.max(0.15, look.sun));
  sunLight.position.copy(SUN_DIR).multiplyScalar(300);
  scene.add(sunLight);
  scene.add(sunLight.target);
  const hemi = new THREE.HemisphereLight(0xcfe2ff, 0x59684a, 1.1 * (0.45 + 0.55 * look.sun));
  scene.add(hemi);

  const skyGroup = new THREE.Group();
  skyGroup.name = 'sky';
  scene.add(skyGroup);

  if (env.equirect && env.image) {
    try {
      const tex = await new THREE.TextureLoader().loadAsync(withAssetToken(`${desc.assetBase || '/assets/'}${env.image}`));
      tex.colorSpace = THREE.SRGBColorSpace;
      const geo = new THREE.SphereGeometry(1400, 48, 32);
      const mat = new THREE.MeshBasicMaterial({ map: tex, side: THREE.BackSide, fog: false, depthWrite: false, toneMapped: false });
      const dome = new THREE.Mesh(geo, mat);
      dome.rotation.x = Math.PI / 2; // poles along Z
      dome.rotation.z = -THREE.MathUtils.degToRad(env.rotationDegrees || 0) * 0; // keep upright; yaw handled below
      dome.rotateOnWorldAxis(new THREE.Vector3(0, 0, 1), THREE.MathUtils.degToRad(env.rotationDegrees || 0));
      dome.frustumCulled = false;
      dome.renderOrder = -10;
      skyGroup.add(dome);
      return skyGroup;
    } catch (err) {
      console.warn('equirect environment failed, using procedural sky', err);
    }
  }

  const uniforms = {
    uZenith: { value: look.zenith },
    uHorizon: { value: look.horizon },
    uSunDir: shared.sunDir,
    uSunColor: { value: new THREE.Color(1.0, 0.92, 0.78) },
    uSunStrength: { value: 1.0 * look.sun },
  };
  const geo = new THREE.SphereGeometry(1400, 48, 32);
  const mat = new THREE.ShaderMaterial({
    uniforms,
    side: THREE.BackSide,
    depthWrite: false,
    fog: false,
    vertexShader: /* glsl */`
      varying vec3 vDir;
      void main() {
        vDir = normalize(position);
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_Position = projectionMatrix * mv;
        gl_Position.z = gl_Position.w; // push to far plane
      }
    `,
    fragmentShader: /* glsl */`
      uniform vec3 uZenith, uHorizon, uSunDir, uSunColor;
      uniform float uSunStrength;
      varying vec3 vDir;
      void main() {
        vec3 d = normalize(vDir);
        float h = clamp(d.z, 0.0, 1.0);
        vec3 col = mix(uHorizon, uZenith, pow(h, 0.55));
        // Below the horizon: hazy ground colour to blend with the sea.
        col = mix(col, uHorizon * 0.86, smoothstep(0.0, -0.25, d.z));
        float sd = max(dot(d, uSunDir), 0.0);
        col += uSunColor * (pow(sd, 700.0) * 9.0 + pow(sd, 28.0) * 0.45) * uSunStrength;
        gl_FragColor = vec4(col, 1.0);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  });
  const dome = new THREE.Mesh(geo, mat);
  dome.frustumCulled = false;
  dome.renderOrder = -10;
  skyGroup.add(dome);
  return skyGroup;
}