// Soft contact planes shared by the catalogue and the live instrument views.
import { Box3, DataTexture, LinearFilter, Mesh, MeshBasicMaterial, PlaneGeometry, Vector3 } from "three";

export function contactShadowResources() {
  // Each instrument shares this soft mask. Its footprint is fitted to the geometry near the floor.
  const size = 64;
  const pixels = new Uint8Array(size * size * 4).fill(255);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const u = (x + .5) / size * 2 - 1;
      const v = (y + .5) / size * 2 - 1;
      const radius = Math.cbrt(Math.abs(u) ** 3 + Math.abs(v) ** 3);
      const edge = Math.max(0, Math.min(1, (1 - radius) / .56));
      pixels[(y * size + x) * 4 + 3] = Math.round(255 * edge ** 2 * (3 - 2 * edge));
    }
  }
  const map = new DataTexture(pixels, size, size);
  map.minFilter = map.magFilter = LinearFilter;
  map.needsUpdate = true;
  const material = new MeshBasicMaterial({ color: 0x382d23, map, transparent: true, opacity: .48, depthWrite: false });
  return { geometry: new PlaneGeometry(1, 1), material };
}

export function contactShadowMesh({ geometry, material }) {
  const shadow = new Mesh(geometry, material);
  shadow.rotation.x = -Math.PI / 2;
  return shadow;
}

export function meshBoxes(model) {
  model.updateWorldMatrix(true, true);
  const boxes = [];
  model.traverseVisible((node) => {
    if (!node.isMesh) return;
    const source = node.boundingBox !== undefined ? node : node.geometry;
    if (!source.boundingBox) source.computeBoundingBox();
    if (!source.boundingBox.isEmpty()) boxes.push(source.boundingBox.clone().applyMatrix4(node.matrixWorld));
  });
  return boxes;
}

export function lowerFootprint(boxes, cutoff) {
  const base = new Box3();
  for (const box of boxes) if (box.min.y <= cutoff) base.union(box);
  return base;
}

// Only the bottom band casts contact shadows. Fit to each device's scale and clip to the
// horizontal support so the feathered plane stays on the tabletop, even at its edges.
export function shadowOnSupport(boxes, support) {
  const bounds = new Box3();
  for (const box of boxes) bounds.union(box);
  if (bounds.isEmpty()) return null;
  const size = Math.max(...bounds.getSize(new Vector3()).toArray());
  const spread = Math.max(.035, Math.min(.16, size * .26));
  const base = lowerFootprint(boxes, bounds.min.y + Math.min(.02, size * .04));
  const padding = spread / 2;
  const offsetX = spread * .105, offsetZ = -spread * .08;
  const left = Math.max(base.min.x - padding + offsetX, support?.min.x ?? -Infinity);
  const right = Math.min(base.max.x + padding + offsetX, support?.max.x ?? Infinity);
  const near = Math.max(base.min.z - padding + offsetZ, support?.min.z ?? -Infinity);
  const far = Math.min(base.max.z + padding + offsetZ, support?.max.z ?? Infinity);
  if (right <= left || far <= near) return null;
  const y = support ? support.max.y + .001 : base.min.y - .001;
  return { x: (left + right) / 2, y, z: (near + far) / 2, width: right - left, depth: far - near };
}
