// Assemble Brooks PreciseFlex 400 display variants at runtime from shared part GLBs under
// models/ so pf400_standard, pf400_extended, pf400_z750, pf400_z1160
// and pf400_ext_z1160 share identical part geometries and materials in memory and over HTTP.
// Kinematic constants mirror labdojo/tools/build_pf400.py verbatim.

import { Group, Quaternion } from "three";

const Z_UP = new Quaternion(-Math.SQRT1_2, 0, 0, Math.SQRT1_2);
const TOOL_M = 0.144;
const TCP_Z_M = -0.046;
const Z_ORIGIN_MM = 30;
const GRIPPER_WRIST_JOINT_MM = [35.0, 67.0, 37.5];
const JAW_XZ_MM = [91.6, -3.2];
const JAW_SIZE_Y_MM = 43.2;
const FINGER_SIZE_Y_MM = 11.5;
const FINGER_LEFT_ON_JAW_MM = [2.0, 32.2, -16.6];
const FINGER_RIGHT_ON_JAW_MM = [
  FINGER_LEFT_ON_JAW_MM[0],
  JAW_SIZE_Y_MM - FINGER_SIZE_Y_MM - FINGER_LEFT_ON_JAW_MM[1],
  FINGER_LEFT_ON_JAW_MM[2],
];
const TCP_Y_MM = 0.0;
const GRIPPER_ZERO_GAP_MM = 116.0;

function mmToM(coords) {
  return coords.map((v) => Math.round((v / 1000.0) * 1e9) / 1e9);
}

function computeGripperPartPositions() {
  const [wx, wy, wz] = GRIPPER_WRIST_JOINT_MM;
  const [jawX, jawZ] = JAW_XZ_MM;
  const leftFacingY = wy + TCP_Y_MM + GRIPPER_ZERO_GAP_MM / 2.0;
  const rightFacingY = wy + TCP_Y_MM - GRIPPER_ZERO_GAP_MM / 2.0;
  const fingerLeftY = leftFacingY;
  const jawLeftY = fingerLeftY - FINGER_LEFT_ON_JAW_MM[1];
  const fingerRightY = rightFacingY - FINGER_SIZE_Y_MM;
  const jawRightY = fingerRightY - FINGER_RIGHT_ON_JAW_MM[1];
  const jawLeft = [jawX - wx, jawLeftY - wy, jawZ - wz];
  const fingerLeft = [
    jawLeft[0] + FINGER_LEFT_ON_JAW_MM[0],
    fingerLeftY - wy,
    jawLeft[2] + FINGER_LEFT_ON_JAW_MM[2],
  ];
  const jawRight = [jawX - wx, jawRightY - wy, jawZ - wz];
  const fingerRight = [
    jawRight[0] + FINGER_RIGHT_ON_JAW_MM[0],
    fingerRightY - wy,
    jawRight[2] + FINGER_RIGHT_ON_JAW_MM[2],
  ];
  return {
    jawLeft: mmToM(jawLeft),
    fingerLeft: mmToM(fingerLeft),
    jawRight: mmToM(jawRight),
    fingerRight: mmToM(fingerRight),
  };
}

const GRIPPER_BODY_POS = mmToM(GRIPPER_WRIST_JOINT_MM.map((v) => -v));
const GRIPPER_POS = computeGripperPartPositions();

export const PF400_VARIANTS = Object.freeze({
  "pf400_standard.glb": Object.freeze({
    column: "brooks_pf400_z_column_400mm.glb",
    link_1: "brooks_pf400_link_1_standard.glb",
    link_2: "brooks_pf400_link_2_standard.glb",
    z_stroke_mm: 400,
    links_m: Object.freeze([0.225, 0.210]),
  }),
  "pf400_extended.glb": Object.freeze({
    column: "brooks_pf400_z_column_400mm.glb",
    link_1: "brooks_pf400_link_1_extended.glb",
    link_2: "brooks_pf400_link_2_extended.glb",
    z_stroke_mm: 400,
    links_m: Object.freeze([0.302, 0.289]),
  }),
  "pf400_z750.glb": Object.freeze({
    column: "brooks_pf400_z_column_750mm.glb",
    link_1: "brooks_pf400_link_1_standard.glb",
    link_2: "brooks_pf400_link_2_standard.glb",
    z_stroke_mm: 750,
    links_m: Object.freeze([0.225, 0.210]),
  }),
  "pf400_z1160.glb": Object.freeze({
    column: "brooks_pf400_z_column_1160mm.glb",
    link_1: "brooks_pf400_link_1_standard.glb",
    link_2: "brooks_pf400_link_2_standard.glb",
    z_stroke_mm: 1160,
    links_m: Object.freeze([0.225, 0.210]),
  }),
  "pf400_ext_z1160.glb": Object.freeze({
    column: "brooks_pf400_z_column_1160mm.glb",
    link_1: "brooks_pf400_link_1_extended.glb",
    link_2: "brooks_pf400_link_2_extended.glb",
    z_stroke_mm: 1160,
    links_m: Object.freeze([0.302, 0.289]),
  }),
});

export function pf400VariantForKey(key) {
  return PF400_VARIANTS[key?.replace(/^pylabrobot-pf400\//, "")] ?? null;
}

// Cache decoded part scenes per loader so all PF400 variants share identical GPU BufferGeometry
// and Material instances. Mark shared GPU resources with userData.sharedAsset = true so scene
// disposal across tab/view switches does not dispose shared part buffers.
const partCaches = new WeakMap();

function partCacheFor(loader) {
  let cache = partCaches.get(loader);
  if (!cache) {
    cache = new Map();
    partCaches.set(loader, cache);
  }
  return cache;
}

function markSharedResources(root) {
  root.traverse((node) => {
    if (!node.isMesh && !node.isLine) return;
    if (node.geometry) {
      node.geometry.userData = { ...node.geometry.userData, sharedAsset: true };
    }
    for (const mat of [node.material].flat()) {
      if (!mat) continue;
      mat.userData = { ...mat.userData, sharedAsset: true };
      for (const value of Object.values(mat)) {
        if (value?.isTexture) {
          value.userData = { ...value.userData, sharedAsset: true };
        }
      }
    }
  });
}

function loadSharedPart(loader, partUrl, loadGlbFn) {
  const cache = partCacheFor(loader);
  let pending = cache.get(partUrl);
  if (!pending) {
    pending = loadGlbFn(loader, partUrl)
      .then(({ scene }) => {
        markSharedResources(scene);
        return scene;
      })
      .catch((error) => {
        cache.delete(partUrl);
        throw error;
      });
    cache.set(partUrl, pending);
  }
  return pending;
}

function makeNode(name, { parent = null, translation = null, rotation = null, extras = null } = {}) {
  const group = new Group();
  group.name = name;
  group.userData = { ...(extras || {}), name };
  if (translation) group.position.set(translation[0], translation[1], translation[2]);
  if (rotation) group.quaternion.copy(rotation);
  if (parent) parent.add(group);
  return group;
}

function attachPartClone(parent, templateScene) {
  // Clone the Object3D hierarchy (keeps BufferGeometry and Material references shared).
  const cloned = templateScene.clone(true);
  for (const child of [...cloned.children]) {
    parent.add(child);
  }
}

export async function assemblePf400Variant(loader, variantUrl, variant, loadGlbFn) {
  const baseHref = new URL(variantUrl, globalThis.location?.href ?? "http://localhost/").href;
  // Portable website bundles and archived variant URLs keep their parts subdirectory.
  const nested = /\/(?:pf400|pylabrobot-pf400)\/[^/]+$/.test(new URL(baseHref).pathname);
  const partUrl = (file) => new URL(nested ? `parts/${file}` : file, baseHref).href;

  const partFiles = [
    "brooks_pf400_base_plate.glb",
    variant.column,
    "brooks_pf400_z_carriage.glb",
    variant.link_1,
    variant.link_2,
    "brooks_pf400_gripper_body_s23.glb",
    "brooks_pf400_gripper_jaw_left.glb",
    "brooks_pf400_gripper_finger_s23_left.glb",
    "brooks_pf400_gripper_jaw_right.glb",
    "brooks_pf400_gripper_finger_s23_right.glb",
  ];
  const [
    basePart,
    columnPart,
    carriagePart,
    link1Part,
    link2Part,
    gripperPart,
    jawLeftPart,
    fingerLeftPart,
    jawRightPart,
    fingerRightPart,
  ] = await Promise.all(partFiles.map((file) => loadSharedPart(loader, partUrl(file), loadGlbFn)));

  const [l1, l2] = variant.links_m;
  const sceneRoot = new Group();
  sceneRoot.name = "Scene";

  const root = makeNode("pf400__root", {
    parent: sceneRoot,
    rotation: Z_UP,
    extras: {
      z_stroke_mm: variant.z_stroke_mm,
      links_m: [l1, l2],
      tool_m: TOOL_M,
    },
  });

  attachPartClone(makeNode("pf400__base_frame", { parent: root, translation: [-0.201, -0.1175, 0] }), basePart);
  attachPartClone(makeNode("pf400__column_frame", { parent: root, translation: [-0.192, -0.09075, 0.0096] }), columnPart);

  const j1 = makeNode("pf400__j1_z", {
    parent: root,
    translation: [0, 0, 0],
    extras: { z_stroke_mm: variant.z_stroke_mm, z_origin_mm: Z_ORIGIN_MM },
  });
  attachPartClone(makeNode("pf400__lift_carriage", { parent: j1, translation: [-0.0675, -0.055, 0.16637] }), carriagePart);

  const j2 = makeNode("pf400__j2_shoulder", { parent: j1, translation: [0, 0, 0.07757] });
  attachPartClone(makeNode("pf400__upper_arm", { parent: j2, translation: [-0.057, -0.057, 0.0315] }), link1Part);

  const j3 = makeNode("pf400__j3_elbow", { parent: j2, translation: [l1, 0, 0] });
  attachPartClone(makeNode("pf400__forearm", { parent: j3, translation: [-0.056, -0.056, 0] }), link2Part);

  const j4 = makeNode("pf400__j4_wrist", { parent: j3, translation: [l2, 0, 0] });
  attachPartClone(makeNode("pf400__gripper", { parent: j4, translation: GRIPPER_BODY_POS }), gripperPart);

  const leftFrame = makeNode("pf400__finger_left_frame", { parent: j4, translation: [0, 0, 0] });
  attachPartClone(makeNode("pf400__jaw_left", { parent: leftFrame, translation: GRIPPER_POS.jawLeft }), jawLeftPart);
  attachPartClone(makeNode("pf400__finger_left", { parent: leftFrame, translation: GRIPPER_POS.fingerLeft }), fingerLeftPart);

  const rightFrame = makeNode("pf400__finger_right_frame", { parent: j4, translation: [0, 0, 0] });
  attachPartClone(makeNode("pf400__jaw_right", { parent: rightFrame, translation: GRIPPER_POS.jawRight }), jawRightPart);
  attachPartClone(makeNode("pf400__finger_right", { parent: rightFrame, translation: GRIPPER_POS.fingerRight }), fingerRightPart);

  makeNode("pf400__tcp", { parent: j4, translation: [TOOL_M, 0, TCP_Z_M] });

  return { scene: sceneRoot, parser: null };
}
