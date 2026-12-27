// GLB models referenced by the Scene Pack (v1 content.models or v2
// content.models / objects.optionalGlb), loaded with three.js GLTFLoader and
// placed at anchor + relative transform.

import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { enforceBackfaceCulling } from './backface_cull.js';
import { withAssetToken } from './pixels.js';

export async function buildModels(sceneDesc, onModelError) {
  const group = new THREE.Group();
  group.name = 'inrealm-models';
  const loader = new GLTFLoader();
  const anchor = sceneDesc.world.anchor;
  const models = sceneDesc.models || [];
  const assetBase = sceneDesc.assetBase || '/assets/';

  for (const spec of models) {
    try {
      const gltf = await loader.loadAsync(withAssetToken(`${assetBase}${spec.asset}`));
      const root = gltf.scene;
      root.name = spec.id;
      root.userData.entityId = spec.id;
      root.position.set(anchor[0] + spec.position[0], anchor[1] + spec.position[1], anchor[2] + spec.position[2]);
      const [qx, qy, qz, qw] = spec.rotation;
      root.quaternion.set(qx, qy, qz, qw);
      root.scale.set(spec.scale[0], spec.scale[1], spec.scale[2]);
      root.traverse((obj) => {
        obj.userData.entityId = spec.id;
        if (obj.isMesh && obj.material) {
          const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
          for (const m of mats) {
            m.metalness = Math.min(m.metalness ?? 0, 0.1);
            m.roughness = Math.max(m.roughness ?? 0.8, 0.6);
            enforceBackfaceCulling(m, { frontSide: THREE.FrontSide, backSide: THREE.BackSide });
          }
        }
      });
      group.add(root);
    } catch (err) {
      console.warn(`model ${spec.id} failed to load`, err);
      onModelError?.(`模型 ${spec.name || spec.id} 加载失败`);
    }
  }
  return group;
}