// Variable-length modular PF400 linear rail assembler for L5 service islands.
// Assembles any target length >= 0.20 m from discrete Blender-built modular segments
// (end caps + 1000/250/50 mm bolted modules + 10 mm flush trim spacers) strictly at
// unit scale [1, 1, 1] so bolt pitch stays a constant 50 mm with zero X-axis distortion,
// zero visible gaps, and zero overlaps. Uses InstancedMesh across all islands so every
// variable-length rail in the hall shares GPU buffers and minimizes draw calls.

import {
  Box3,
  BufferGeometry,
  Float32BufferAttribute,
  Group,
  InstancedMesh,
  Matrix4,
  Quaternion,
  Vector3,
} from "three";

export const MODULAR_RAIL_DIR = "models/workcells/shared";
export const MODULAR_RAIL_BOLT_PITCH_M = 0.05;
export const MODULAR_RAIL_MAX_ERROR_MM = 5.0;

export const MODULAR_RAIL_PARTS = Object.freeze({
  rail_end_neg: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_end_neg.glb`, lengthM: 0.05 }),
  rail_end_pos: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_end_pos.glb`, lengthM: 0.05 }),
  rail_mid_1000: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_mid_1000.glb`, lengthM: 1.0 }),
  rail_mid_250: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_mid_250.glb`, lengthM: 0.25 }),
  rail_mid_50: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_mid_50.glb`, lengthM: 0.05 }),
  rail_trim_10: Object.freeze({ file: `${MODULAR_RAIL_DIR}/rail_trim_10.glb`, lengthM: 0.01 }),
});

/**
 * Deterministically decompose targetLengthM into discrete modular rail segments.
 * Mirrors labdojo/tools/build_modular_rail.py:plan_modular_rail (round to nearest 10 mm,
 * half-up at exact 5 mm boundary, symmetric 10 mm trim spacers adjacent to end caps,
 * greedy 1000/250/50 mm bolted segments in the continuous interior).
 */
export function planModularRail(targetLengthM) {
  if (!Number.isFinite(targetLengthM) || targetLengthM < 0.2) {
    throw new RangeError(`Modular rail targetLengthM must be >= 0.20 m, got ${targetLengthM}`);
  }
  const targetMm = targetLengthM * 1000.0;
  // Round to nearest 10 mm, half-up on exact 5 mm tie
  const roundedMm = Math.floor(targetMm / 10.0 + 0.5 + 1e-9) * 10;
  const endMm = 50;
  const interiorMm = Math.max(0, roundedMm - 2 * endMm);
  const boltedMm = Math.floor(interiorMm / 50) * 50;
  const trimCount = Math.round((interiorMm - boltedMm) / 10);
  const leftTrim = Math.floor(trimCount / 2);
  const rightTrim = trimCount - leftTrim;

  let rem = boltedMm;
  const n1000 = Math.floor(rem / 1000);
  rem -= n1000 * 1000;
  const n250 = Math.floor(rem / 250);
  rem -= n250 * 250;
  const n50 = Math.floor(rem / 50);

  const orderedParts = ["rail_end_neg"];
  for (let i = 0; i < leftTrim; i++) orderedParts.push("rail_trim_10");
  for (let i = 0; i < n1000; i++) orderedParts.push("rail_mid_1000");
  for (let i = 0; i < n250; i++) orderedParts.push("rail_mid_250");
  for (let i = 0; i < n50; i++) orderedParts.push("rail_mid_50");
  for (let i = 0; i < rightTrim; i++) orderedParts.push("rail_trim_10");
  orderedParts.push("rail_end_pos");

  const segments = [];
  let cursorMm = 0;
  for (const part of orderedParts) {
    const lenMm = Math.round(MODULAR_RAIL_PARTS[part].lengthM * 1000);
    segments.push({
      part,
      xStartM: cursorMm / 1000.0,
      xEndM: (cursorMm + lenMm) / 1000.0,
      lengthM: lenMm / 1000.0,
      scale: [1, 1, 1],
    });
    cursorMm += lenMm;
  }
  const assembledLengthM = cursorMm / 1000.0;
  const errorMm = Math.round((assembledLengthM - targetLengthM) * 1000.0 * 1000.0) / 1000.0;
  return {
    targetLengthM,
    assembledLengthM,
    errorMm,
    boltPitchM: MODULAR_RAIL_BOLT_PITCH_M,
    maxGapMm: 0.0,
    maxOverlapMm: 0.0,
    segments,
  };
}

function ensureFloat32(geo, name) {
  const attr = geo.getAttribute(name);
  if (!attr || attr.array instanceof Float32Array) return;
  const out = new Float32Array(attr.count * attr.itemSize);
  for (let i = 0; i < attr.count; i++) {
    out[i * attr.itemSize] = attr.getX(i);
    if (attr.itemSize > 1) out[i * attr.itemSize + 1] = attr.getY(i);
    if (attr.itemSize > 2) out[i * attr.itemSize + 2] = attr.getZ(i);
    if (attr.itemSize > 3) out[i * attr.itemSize + 3] = attr.getW(i);
  }
  geo.setAttribute(name, new Float32BufferAttribute(out, attr.itemSize));
}

function extractPartPrimitives(scene) {
  scene.updateMatrixWorld(true);
  const prims = [];
  scene.traverse((obj) => {
    if (!obj.isMesh || !obj.geometry) return;
    const geo = obj.geometry.clone();
    ensureFloat32(geo, "position");
    ensureFloat32(geo, "normal");
    geo.applyMatrix4(obj.matrixWorld);
    geo.computeBoundingBox();
    geo.computeBoundingSphere();
    prims.push({ geometry: geo, material: obj.material });
  });
  return prims;
}

/**
 * Load all 6 modular rail part GLBs using the caller-provided loadFn(relativeModelPath) -> Promise<{ scene }>.
 */
export async function loadModularRailParts(loadFn) {
  const entries = Object.entries(MODULAR_RAIL_PARTS);
  const loaded = await Promise.all(
    entries.map(async ([partName, spec]) => {
      const gltf = await loadFn(spec.file);
      return [partName, gltf.scene];
    }),
  );
  return Object.fromEntries(loaded);
}

/**
 * Assemble one or more variable-length rails into shared InstancedMesh batches across the whole hall.
 * Every segment transform uses strict unit scale (1, 1, 1) and centers the assembled length on [start, end].
 *
 * @param {Record<string, import("three").Object3D>} partScenesByName
 * @param {Array<{ id: string, start: [number, number, number], end: [number, number, number], targetLengthM?: number }>} railSpecs
 */
export function buildInstancedModularRails(partScenesByName, railSpecs) {
  const group = new Group();
  group.name = "l5_modular_rails";

  const matricesByPart = new Map();
  for (const partName of Object.keys(MODULAR_RAIL_PARTS)) {
    matricesByPart.set(partName, []);
  }

  const plans = [];
  const pStart = new Vector3();
  const pEnd = new Vector3();
  const dir = new Vector3();
  const unitScale = new Vector3(1, 1, 1);
  const up = new Vector3(0, 1, 0);
  const segPos = new Vector3();
  const quat = new Quaternion();

  for (const spec of railSpecs) {
    pStart.set(spec.start[0], spec.start[1], spec.start[2]);
    pEnd.set(spec.end[0], spec.end[1], spec.end[2]);
    dir.subVectors(pEnd, pStart);
    const geomLen = dir.length();
    const targetLen = Number.isFinite(spec.targetLengthM) ? spec.targetLengthM : geomLen;
    if (geomLen < 1e-6) {
      throw new Error(`Rail ${spec.id} has degenerate start/end span`);
    }
    dir.divideScalar(geomLen);
    // Align local +X axis to dir in XZ plane
    const yaw = Math.atan2(-dir.z, dir.x);
    quat.setFromAxisAngle(up, yaw);

    const plan = planModularRail(targetLen);
    // Center any sub-5mm rounding difference symmetrically at both ends
    const offsetAlongDir = (geomLen - plan.assembledLengthM) * 0.5;
    for (const seg of plan.segments) {
      segPos.copy(pStart).addScaledVector(dir, offsetAlongDir + seg.xStartM);
      const mat = new Matrix4().compose(segPos, quat, unitScale);
      matricesByPart.get(seg.part).push(mat);
    }
    plans.push({ id: spec.id, ...plan, yawRad: yaw });
  }

  let drawCalls = 0;
  let totalInstances = 0;
  for (const [partName, matrices] of matricesByPart.entries()) {
    if (!matrices.length) continue;
    const scene = partScenesByName[partName];
    if (!scene) throw new Error(`Missing loaded modular rail part scene: ${partName}`);
    const prims = extractPartPrimitives(scene);
    prims.forEach((prim, pIdx) => {
      const im = new InstancedMesh(prim.geometry, prim.material, matrices.length);
      im.name = `modular_rail__${partName}__p${pIdx}`;
      im.castShadow = false;
      im.receiveShadow = true;
      for (let i = 0; i < matrices.length; i++) {
        im.setMatrixAt(i, matrices[i]);
      }
      im.instanceMatrix.needsUpdate = true;
      im.computeBoundingSphere();
      group.add(im);
      drawCalls += 1;
    });
    totalInstances += matrices.length;
  }

  // Expose overall assembled bounding box for verification
  const bounds = new Box3().setFromObject(group);
  return {
    group,
    plans,
    drawCalls,
    totalInstances,
    bounds,
  };
}
