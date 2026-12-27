// Hardware backface culling helper (THREE.FrontSide).
//
// Forces opaque walls, buildings, terrain, and SL prims/meshes to cull back
// faces so that:
//   1. A camera backing into a thin white wall sees cleanly through the wall's
//      backface instead of getting blocked by a solid white plane.
//   2. Mobile GPUs skip fragment shading for back-facing triangles.
//
// Sky domes (BackSide) and foliage/cutout/translucent sheets (alphaTest > 0 or
// transparent) are preserved so leaves, glass, and skyboxes stay intact.

export const SIDE_FRONT = 0;  // THREE.FrontSide
export const SIDE_BACK = 1;   // THREE.BackSide
export const SIDE_DOUBLE = 2; // THREE.DoubleSide

export function enforceBackfaceCulling(material, {
  frontSide = SIDE_FRONT,
  backSide = SIDE_BACK,
  preserveCutouts = true,
} = {}) {
  if (!material || typeof material !== 'object') return false;
  // Never override skybox / inverted dome materials.
  if (material.side === backSide) return false;
  // Preserve alpha-tested foliage / fences / curtains and translucent glass.
  if (preserveCutouts && (material.transparent || (Number(material.alphaTest) || 0) > 0)) {
    return false;
  }
  if (material.side !== frontSide) {
    material.side = frontSide;
    material.needsUpdate = true;
    return true;
  }
  return false;
}

export function applyBackfaceCullingToObject(root, options = {}) {
  let updated = 0;
  if (!root || typeof root.traverse !== 'function') return updated;
  root.traverse((obj) => {
    if (!obj || !obj.isMesh || !obj.material) return;
    const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
    for (const m of mats) {
      if (enforceBackfaceCulling(m, options)) updated += 1;
    }
  });
  return updated;
}
