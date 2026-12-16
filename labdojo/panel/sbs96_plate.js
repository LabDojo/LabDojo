import { BoxGeometry, Float32BufferAttribute, Group, Mesh, MeshStandardMaterial } from "three";
import { isReleaseBundle, loadDecodedGlb, resolvePanelModelUrl } from "./release_models.js";

export const SBS96_SIZE_M = [.12776, .0144, .08548];
const MODEL_URL = "/models/sbs96-standard.glb";
const HOLE_FIELD_X = .0536;
const HOLE_FIELD_Z = .0356;
let templatePromise;

function ensureFloat32Attribute(geometry, name) {
  const attr = geometry.getAttribute(name);
  if (!attr || attr.array instanceof Float32Array) return;
  const values = new Float32Array(attr.count * attr.itemSize);
  for (let i = 0; i < attr.count; i++) {
    values[i * attr.itemSize] = attr.getX(i);
    if (attr.itemSize > 1) values[i * attr.itemSize + 1] = attr.getY(i);
    if (attr.itemSize > 2) values[i * attr.itemSize + 2] = attr.getZ(i);
    if (attr.itemSize > 3) values[i * attr.itemSize + 3] = attr.getW(i);
  }
  geometry.setAttribute(name, new Float32BufferAttribute(values, attr.itemSize));
}

function loadSbs96FromUrl(loader, resolvedUrl) {
  return loadDecodedGlb(loader, resolvedUrl).then(({ scene }) => {
    const surfaces = [];
    scene.updateWorldMatrix(true, true);
    scene.traverse(node => {
      if (!node.isMesh) return;
      const geometry = node.geometry.clone();
      // Dequantize integer KHR_mesh_quantization attributes before baking matrixWorld and resizing.
      ensureFloat32Attribute(geometry, "position");
      ensureFloat32Attribute(geometry, "normal");
      geometry.applyMatrix4(node.matrixWorld);
      surfaces.push({
        geometry,
        role: node.material.name.toLowerCase(),
        color: node.material.color.clone(),
      });
    });
    if (!surfaces.length) throw new Error("标准 96 孔板没有可用网格");
    return surfaces;
  }).catch(error => {
    const baseHref = globalThis.location?.href ?? "http://localhost/";
    const expectedHref = new URL(MODEL_URL, baseHref).href;
    const resolvedHref = new URL(resolvedUrl, baseHref).href;
    if (!isReleaseBundle() && error?.response?.status === 404 &&
        (error.response.url === expectedHref || error.response.url === resolvedHref)) {
      templatePromise = undefined;
      console.warn("标准 96 孔板模型未找到，使用备用预览", MODEL_URL);
      return null;
    }
    throw error;
  });
}

export function loadSbs96Plate(loader) {
  templatePromise ??= (
    isReleaseBundle()
      ? resolvePanelModelUrl(MODEL_URL).then((resolvedUrl) => loadSbs96FromUrl(loader, resolvedUrl))
      : loadSbs96FromUrl(loader, MODEL_URL)
  ).catch(error => {
    templatePromise = undefined;
    throw error;
  });
  return templatePromise;
}

// Keep the hole grid unchanged when reconciling the slightly different SBS
// footprints in historical workcell replays. Only the unperforated skirt
// changes width. A geometry instance owns its buffers and can be disposed.
function resizeOuter(value, field, sourceHalf, targetHalf) {
  if (targetHalf <= field) return value * targetHalf / sourceHalf;
  const distance = Math.abs(value);
  if (distance <= field) return value;
  return Math.sign(value) * (field + (distance - field) * (targetHalf - field) / (sourceHalf - field));
}

export function makeSbs96Plate(template, {
  size = SBS96_SIZE_M, yaw = 0, color = 0xffbe48, emissive, surface,
  bottomColor = 0x623f25, stretchGrid = false,
} = {}) {
  const [length, height, depth] = size;
  const [standardLength, standardHeight, standardDepth] = SBS96_SIZE_M;
  const plate = new Group();
  plate.userData.plateSizeM = size;
  plate.rotation.y = yaw;
  const body = surface?.clone() ?? new MeshStandardMaterial({ color, roughness: .55, emissiveIntensity: .3 });
  if (!surface) {
    if (emissive === undefined) body.emissive.copy(body.color).multiplyScalar(.48);
    else body.emissive.set(emissive);
  }
  if (!template) {
    const geometry = new BoxGeometry(length, height, depth).translate(0, height / 2, 0);
    plate.add(new Mesh(geometry, body));
    return plate;
  }
  const walls = body.clone();
  walls.color.multiplyScalar(.72);
  walls.emissive?.multiplyScalar(.45);
  const bottom = new MeshStandardMaterial({ color: bottomColor, roughness: .7 });

  for (const { geometry: source, role, color: sourceColor } of template) {
    const geometry = source.clone();
    if (length !== standardLength || height !== standardHeight || depth !== standardDepth) {
      const points = geometry.getAttribute("position");
      for (let index = 0; index < points.count; index++) {
        points.setXYZ(index, stretchGrid ? points.getX(index) * length / standardLength
          : resizeOuter(points.getX(index), HOLE_FIELD_X, standardLength / 2, length / 2),
          points.getY(index) * height / standardHeight,
          stretchGrid ? points.getZ(index) * depth / standardDepth
            : resizeOuter(points.getZ(index), HOLE_FIELD_Z, standardDepth / 2, depth / 2));
      }
      geometry.computeVertexNormals();
      geometry.computeBoundingBox();
      geometry.computeBoundingSphere();
    }
    const material = /a1/.test(role)
      ? new MeshStandardMaterial({ color: sourceColor, roughness: .56 })
      : /floor|bottom/.test(role) ? bottom : /wall|interior/.test(role) ? walls : body;
    plate.add(new Mesh(geometry, material));
  }
  return plate;
}
