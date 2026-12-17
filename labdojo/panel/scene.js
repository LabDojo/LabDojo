import {
  Box3, BoxGeometry, BufferGeometry, CurvePath, CylinderGeometry,
  GridHelper, Group, Line, LineBasicMaterial, LineCurve3,
  Mesh, MeshStandardMaterial, PerspectiveCamera, Scene as ThreeScene,
  Vector3, WebGLRenderer,
} from "three";
import { GLTFLoader } from "./vendor/three/examples/jsm/loaders/GLTFLoader.js";
import { MeshoptDecoder } from "./vendor/meshoptimizer/meshopt_decoder.module.js";
import { OrbitControls } from "./vendor/three/examples/jsm/controls/OrbitControls.js";
import { Assembly, fetchAssembly, inspectionPart } from "./assembly.js";
import { batchOverviewMaglev, InstrumentOverview, labLights } from "./instrument_overview.js";
import { contactShadowMesh, contactShadowResources, meshBoxes, shadowOnSupport } from "./contact_shadows.js";
import { createArmRetarget } from "./arm_retarget.js";
import { placementFor, portOverrideFor, portYawFor, railSpecFor } from "./workcell_placements.js";
import { createAdaptiveRender } from "./adaptive_render.js";
import { resolveLightingMode, StageLighting } from "./workcell_lighting.js";
import { bindFlexStation, FLEX_ASSETS } from "./flex_station.js";
import { loadSbs96Plate, makeSbs96Plate } from "./sbs96_plate.js";
import { loadPanelModel } from "./sbs96_preview_models.js";
import {
  applyStandaloneOfficialOps,
  applyWorkcellAccessState,
  createStandaloneOfficialOps,
  createWorkcellAccessController,
  readerViewWithoutOfficialClaims,
  stepStandaloneOfficialOps,
  stepWorkcellAccess,
} from "./official_ops_bindings.js";
import {
  collectStandaloneCarrierSpecs,
  hasWorldStageProjection,
  planWorldStageRender,
  sanitizeReaderStateForWorldStage,
} from "./world_stage.js";

const lampColors = { idle: 0x39af70, running: 0x399dff, faulted: 0xff3a25 };
export const ARM_PLAYBACK_MS = 1750;
// Minimum orbit distance (metres) so close-up inspection can reach ~0.1 m from a plate seat or pipetting head.
const MIN_ZOOM_M = 0.10;
// Dynamic camera near plane: scales with orbit distance to avoid close-up clipping in overview while keeping
// today's default near values (0.045 m in overview, 0.005 m elsewhere) to prevent depth fighting at range.
const NEAR_MIN_M = 0.005;
const NEAR_DEFAULT_M = 0.005;
const NEAR_OVERVIEW_M = 0.045;
const NEAR_DISTANCE_RATIO = 0.01;

export function stageUrl(path) {
  const url = new URL(path, location.href);
  const current = new URLSearchParams(location.search);
  for (const name of ["lighting", "lightingTier", "perf"]) {
    if (current.has(name)) url.searchParams.set(name, current.get(name));
  }
  return url.pathname + url.search;
}

// Keep this visual configuration in JSON form for the independent mesh check. The -62 degree
// inspection pose is approximate. Saved replay layouts and the hashed catalogue use the existing view.
const NANODROP = {
  "model": "models/microvolume_uv.glb",
  "dock": "models/microvolume_uv_project_dock.glb",
  "hostOffsetM": 0.186,
  "inspection": {
    "open_label": "抬起点样臂",
    "close_label": "放下点样臂",
    "parts": [{ "node": "SampleAccess", "axis": [1, 0, 0], "radians": -1.0821041362364843 }]
  }
};

function dispose(root, overview = false) {
  const resources = new Set();
  root.traverse((node) => {
    if (!node.isMesh && !node.isLine) return;
    if (overview && node.isInstancedMesh) resources.add(node);
    if (node.geometry && !node.geometry.userData?.sharedAsset) resources.add(node.geometry);
    for (const material of [node.material].flat()) {
      if (!material || material.userData?.sharedAsset) continue;
      resources.add(material);
      for (const value of Object.values(material)) {
        if (value?.isTexture && !value.userData?.sharedAsset) resources.add(value);
      }
    }
  });
  for (const resource of resources) resource.dispose();
}

// Look up a GLB node that the catalogue binds to state. A missing node never stops the model from
// showing: the name goes into `missing`, the binding is skipped, and the caller reports it as a
// small notice (validate_panel_assets.py checks every binding against the GLBs offline).
function findNode(model, name, missing) {
  if (!name) return null;
  const node = model.getObjectByName(name);
  if (!node) missing.add(name);
  return node || null;
}

// Local inspection poses only. The VSpin mast meets the motor at 42 mm,
// the Tecan carriages share a beam, and the chamber lid lifts out of its rim.
// Interpolate the latch, door and internal movement in separate phases.
const inspectionLimits = new Map([
  ["pneumatic_front_door_pivot", { stage: 1 }],
  ["loader_shuttle_fork_pivot", { translation_m: [0, 0, -.035], stage: 2 }],
  ["Link_access_clamshell_door", { stage: 1 }],
  ["Link_rotor_spindle", { stage: 2 }],
  ["fca_x_carriage_pivot", { translation_m: [.065, 0, 0] }],
  ["fca_z_head_pivot", { translation_m: [0, -.05, 0] }],
  ["rga_x_carriage_pivot", { translation_m: [-.055, 0, 0] }],
  ["deck_stage_x", { translation_m: [.016, 0, 0] }],
  ["Link_odtc_sliding_lid", { translation_m: [0, 0, .085] }],
  ["chamber_seal_lid", { translation_m: [0, .025, 0] }],
  ["outer_service_door", { radians: 1.91986 }],
]);

function bindInspection(model, definition, missing) {
  const node = findNode(model, definition?.node, missing);
  const limit = inspectionLimits.get(node?.name);
  if (limit) definition = { ...definition, ...limit };
  return node ? inspectionPart(node, definition) : null;
}

function bindPeeler(model, missing) {
  // Same pickup and peel poses as the XPeel station in the magnetic line.
  const shuttle = bindInspection(model, { node: "PlateStage", translation_m: [0, 0, -.161] }, missing);
  const seat = findNode(model, "InspectionPlate", missing);
  return shuttle && seat ? { shuttle, seat } : null;
}

function settledInspection(part) {
  return part.node.position.equals(part.open ? part.openPosition : part.position)
    && part.node.quaternion.angleTo(part.open ? part.openQuaternion : part.quaternion) < .004;
}

// Staged inspection: opening moves the parts stage by stage in ascending order (a door before the carriers
// behind it), closing in descending order. Parts without a stage share stage 0 and move together.
function inspectionWaits(part, parts) {
  return parts.some((other) => other.secondary === part.secondary
    && (part.open ? other.stage < part.stage : other.stage > part.stage)
    && !settledInspection(other));
}

function updateInspection(part, immediate) {
  const position = part.open ? part.openPosition : part.position;
  const quaternion = part.open ? part.openQuaternion : part.quaternion;
  const node = part.node;
  if (immediate || node.position.distanceToSquared(position) < 1e-8) node.position.copy(position);
  else node.position.lerp(position, .22);
  if (immediate || node.quaternion.angleTo(quaternion) < .004) node.quaternion.copy(quaternion);
  else node.quaternion.slerp(quaternion, .22);
  // Entering the tolerance during slerp still needs a frame to copy and draw the target.
  return !node.position.equals(position) || !node.quaternion.equals(quaternion);
}

export function preparePanelMaterials({ scene }) {
  // Brushed metal needs a tangent frame. Without tangents or UVs the shader
  // can produce black patches or clipped highlights instead of reflections.
  const fallback = new Map();
  function compatible(material) {
    if (!(material?.anisotropy > 0)) return material;
    if (!fallback.has(material)) {
      const satin = material.clone();
      satin.anisotropy = 0;
      fallback.set(material, satin);
    }
    return fallback.get(material);
  }
  scene.traverse(node => {
    const attrs = node.geometry?.attributes;
    if (!node.isMesh || !attrs || attrs.tangent || attrs.uv) return;
    node.material = Array.isArray(node.material) ? node.material.map(compatible) : compatible(node.material);
  });
}

function bindReader(model, view, missing) {
  const tray = findNode(model, view.tray_node, missing);
  const plate = findNode(model, view.plate_node, missing);
  const lamp = findNode(model, view.lamp_node, missing);
  const cover = findNode(model, view.cover_node, missing);
  const fractions = findNode(model, view.fraction_node, missing);
  const visibleParts = Object.entries(view.visible_parts || {})
    .map(([node, field]) => [findNode(model, node, missing), field]).filter(([node]) => node);
  for (const name of view.template_nodes || []) {
    const template = findNode(model, name, missing);
    if (template) template.visible = false;
  }
  if (lamp && view.lamp_scale) lamp.scale.multiplyScalar(view.lamp_scale);
  return {
    tray, plate, lamp, fractions, visibleParts, trayState: view.tray_state || "tray_open",
    closed: tray?.position.clone(), goal: tray?.position.clone(),
    travel: tray ? new Vector3(...view.tray_open_m) : null,
    cover: cover && {
      node: cover, axis: view.cover_axis, travel: view.cover_open_rad,
      closed: cover.rotation[view.cover_axis], goal: cover.rotation[view.cover_axis],
    },
  };
}

function bindArm(model, nodes, missing, kinematics) {
  const arm = {
    model,
    joints: nodes.joints.map((name) => findNode(model, name, missing)),
    fingers: nodes.fingers.map((name) => findNode(model, name, missing)),
    tcp: findNode(model, nodes.tcp, missing),
  };
  // A partial arm cannot be posed: without every joint the arm stays in its modelled pose.
  if (![...arm.joints, ...arm.fingers, arm.tcp].every(Boolean)) return null;
  arm.fingerRestY = arm.fingers.map((frame) => frame.position.y);
  const root = model.getObjectByName("pf400__root");
  arm.retarget = root && kinematics ? createArmRetarget(root, arm, kinematics) : null;
  return arm;
}

function reportMissing(model, missing) {
  const names = [...missing];
  if (names.length) console.warn(`GLB ${model} 缺少状态绑定部件：${names.join("、")}`);
  return names;
}

function poseArm(arm, joints, grip, trajectory) {
  const solved = arm.retarget ? arm.retarget.pose(joints) : joints;
  if (!solved) return;
  const [lift, shoulder, elbow, wrist] = arm.joints;
  lift.position.z = solved[0];
  shoulder.rotation.z = solved[1];
  elbow.rotation.z = solved[2];
  wrist.rotation.z = solved[3];
  // Pose each complete slider assembly. At home the GLB already depicts the open jaws.
  let fingerOffset = 0;
  if (trajectory?.jaw_open_gap_m != null) {
    const { jaw_open_gap_m: open, jaw_closed_gap_m: closed } = trajectory;
    const zeroGap = trajectory.bear_gap_m ?? .116;
    fingerOffset = (open + (closed - open) * grip - zeroGap) / 2;
  } else if (trajectory) {
    // Old replay trajectories encode only the normalized grip.
    fingerOffset = .012 - .006 * grip;
  }
  arm.fingers[0].position.y = arm.fingerRestY[0] + fingerOffset;
  arm.fingers[1].position.y = arm.fingerRestY[1] - fingerOffset;
}

function updateReader(binding, state, immediate, showNativePlate) {
  const { tray, plate, lamp, cover, fractions, closed, goal, travel, visibleParts, trayState } = binding;
  if (tray) {
    const allowTray = !cover || trayState !== "cassette_extended" || state?.tray_open;
    goal.copy(closed).addScaledVector(travel, allowTray && state?.[trayState] ? 1 : 0);
    if (immediate) tray.position.copy(goal);
  }
  if (cover) {
    cover.goal = cover.closed + (state?.tray_open ? cover.travel : 0);
    if (immediate) cover.node.rotation[cover.axis] = cover.goal;
  }
  if (plate) plate.visible = showNativePlate && Boolean(state?.plate_id);
  if (fractions) fractions.visible = showNativePlate && Boolean(state?.collector_id);
  for (const [part, field] of visibleParts) part.visible = showNativePlate && Boolean(state?.[field]);
  const color = lampColors[state?.state || "idle"];
  lamp?.traverse((mesh) => {
    if (!mesh.isMesh) return;
    for (const material of [mesh.material].flat()) {
      material.color.setHex(color);
      material.emissive?.setHex(color);
      if (material.emissive) material.emissiveIntensity = 0.48;
    }
  });
}

// A cassette can receive a second state while the door is still moving.
// Gate travel on the drawn pose, including reversals, not the latest request.
function advanceReader({ tray, goal, closed, cover, trayState }, redraw) {
  const staged = tray && cover && trayState === "cassette_extended";
  const waitForDoor = staged && !goal.equals(closed) && cover.node.rotation[cover.axis] !== cover.goal;
  let moved = false;
  if (tray && !waitForDoor && !tray.position.equals(goal)) {
    moved = true;
    tray.position.lerp(goal, .22);
    if (tray.position.distanceToSquared(goal) < 1e-7) tray.position.copy(goal);
  }
  const waitForTray = staged && cover.goal === cover.closed && !tray.position.equals(closed);
  if (cover && !waitForTray) {
    const rotation = cover.node.rotation;
    const remaining = cover.goal - rotation[cover.axis];
    moved ||= remaining !== 0;
    rotation[cover.axis] = Math.abs(remaining) < .001 ? cover.goal : rotation[cover.axis] + .22 * remaining;
  }
  // The last door frame still needs to wake a waiting tray.
  if ((tray && !tray.position.equals(goal)) || (cover && cover.node.rotation[cover.axis] !== cover.goal)) redraw();
  return moved;
}

function makeWorkcellPlate(template, size = [.128, .013, .086], yaw = 0) {
  return makeSbs96Plate(template, { size, yaw, emissive: 0x7b4100 });
}

function makeCarrier(template, standardPlate) {
  if (!template) return makeWorkcellPlate(standardPlate);
  const carrier = template.clone();
  const geometries = new Map();
  const materials = new Map();
  carrier.position.set(0, 0, 0);
  carrier.visible = true;
  carrier.traverse((node) => {
    if (!node.isMesh) return;
    if (!geometries.has(node.geometry)) geometries.set(node.geometry, node.geometry.clone());
    if (!materials.has(node.material)) materials.set(node.material, node.material.clone());
    node.geometry = geometries.get(node.geometry);
    node.material = materials.get(node.material);
  });
  return carrier;
}

function cloneCarrierTemplate(template) {
  const carrier = template.clone();
  const geometries = new Map();
  const materials = new Map();
  carrier.position.set(0, 0, 0);
  carrier.rotation.set(0, 0, 0);
  carrier.visible = true;
  carrier.traverse((node) => {
    if (!node.isMesh) return;
    if (node.geometry) {
      if (!geometries.has(node.geometry)) geometries.set(node.geometry, node.geometry.clone());
      node.geometry = geometries.get(node.geometry);
    }
    if (Array.isArray(node.material)) {
      node.material = node.material.map((material) => {
        if (!materials.has(material)) materials.set(material, material.clone());
        return materials.get(material);
      });
    } else if (node.material) {
      if (!materials.has(node.material)) materials.set(node.material, node.material.clone());
      node.material = materials.get(node.material);
    }
  });
  return carrier;
}

function makeWorldCarrierPlaceholder(command) {
  const group = new Group();
  const format = String(command.visual?.format || command.format || "unknown");
  const reason = String(command.visual?.reason || "unmapped_carrier_format");
  const isVialLike = /vial|tube/i.test(format);
  const bodyMaterial = new MeshStandardMaterial({
    color: isVialLike ? 0x4ca3c7 : 0x6c88a8,
    roughness: 0.45,
    metalness: 0.05,
    transparent: true,
    opacity: 0.72,
  });
  const baseMaterial = new MeshStandardMaterial({
    color: 0x2f4858,
    roughness: 0.65,
  });
  if (isVialLike) {
    const body = new Mesh(new CylinderGeometry(0.014, 0.014, 0.061, 16), bodyMaterial);
    body.position.y = 0.0305;
    const collar = new Mesh(new CylinderGeometry(0.016, 0.016, 0.003, 16), baseMaterial);
    collar.position.y = 0.0015;
    group.add(body, collar);
  } else {
    const body = new Mesh(new BoxGeometry(0.12776, 0.0144, 0.08548), bodyMaterial);
    body.position.y = 0.0072;
    const base = new Mesh(new BoxGeometry(0.130, 0.002, 0.088), baseMaterial);
    base.position.y = 0.001;
    group.add(body, base);
  }
  group.name = `world_stage_placeholder__${command.carrier_id}`;
  group.userData.worldStagePlaceholder = {
    carrier_id: command.carrier_id,
    format,
    reason,
  };
  return group;
}

function makeWorldStageCarrierMesh(command, {
  worldCarrierTemplates,
  workcellModels,
  carrierTemplates,
  standardPlate,
  internalMeshes,
}) {
  if (command.visual.kind === "placeholder") {
    const mesh = makeWorldCarrierPlaceholder(command);
    mesh.userData.worldStageCarrier = {
      carrier_id: command.carrier_id,
      visual_kind: "placeholder",
      format: command.format,
      port_id: command.port_id,
    };
    return { mesh, renderKind: "placeholder" };
  }
  const { device, node, template_key: templateKey } = command.visual;
  const blocked = new Set(internalMeshes?.[device] || []);
  let template = worldCarrierTemplates?.get(templateKey) || null;
  if (!template && !blocked.has(node)) {
    const devModel = workcellModels?.get(device);
    if (devModel) template = devModel.getObjectByName(node) || null;
  }
  if (!template && !blocked.has(node) && carrierTemplates?.has(command.format)) {
    const candidate = carrierTemplates.get(command.format);
    if (candidate && candidate.name === node) template = candidate;
  }
  if (template) {
    const mesh = cloneCarrierTemplate(template);
    mesh.name = `world_stage_carrier__${command.carrier_id}`;
    mesh.userData.worldStageCarrier = {
      carrier_id: command.carrier_id,
      visual_kind: "glb_node",
      device,
      node,
      format: command.format,
      port_id: command.port_id,
    };
    return { mesh, renderKind: "glb_node" };
  }
  if (device === "labware_sbs96_standard" && standardPlate) {
    const mesh = makeWorkcellPlate(standardPlate);
    mesh.name = `world_stage_carrier__${command.carrier_id}`;
    mesh.userData.worldStageCarrier = {
      carrier_id: command.carrier_id,
      visual_kind: "glb_node",
      device,
      node,
      format: command.format,
      port_id: command.port_id,
    };
    return { mesh, renderKind: "glb_node" };
  }
  const fallback = makeWorldCarrierPlaceholder({
    ...command,
    visual: { kind: "placeholder", format: command.format, reason: "missing_glb_template" },
  });
  fallback.userData.worldStageCarrier = {
    carrier_id: command.carrier_id,
    visual_kind: "placeholder_fallback",
    device,
    node,
    format: command.format,
    port_id: command.port_id,
  };
  return { mesh: fallback, renderKind: "placeholder_fallback" };
}

function makeStand(kind, height) {
  const group = new Group();
  const baseMaterial = new MeshStandardMaterial({ color: 0xaeb7bd });
  const guideMaterial = new MeshStandardMaterial({ color: 0x53636c });
  const add = (size, position, material, parent = group) => {
    const piece = new Mesh(new BoxGeometry(...size), material);
    piece.position.set(...position);
    parent.add(piece);
  };
  kind ||= "plate_nest";
  if (kind === "vial") {
    const socket = new Mesh(new CylinderGeometry(.017, .017, .012, 16), guideMaterial);
    add([.090, .009, .064], [0, .004, 0], baseMaterial);
    socket.position.y = .007;
    group.add(socket);
    return group;
  }
  const rack = new Group();
  const narrow = kind === "lid_nest" || kind === "chip_stack";
  group.add(rack);
  if (kind === "tilt") group.userData.cradle = rack;
  add(narrow ? [.086, .012, .149] : [.17, .012, .109], [0, -.006, 0], guideMaterial, rack);
  for (const x of narrow ? [-.041, .041] : [-.078, .078]) {
    add([.009, kind === "chip_stack" ? .024 : .012, narrow ? .144 : .109], [x, .002, 0], baseMaterial, rack);
  }
  add(narrow ? [.077, .008, .008] : [.147, .008, .008], [0, 0, narrow ? -.071 : -.050], baseMaterial, rack);
  if (kind === "tilt") {
    add([.142, .015, .009], [0, .004, .048], baseMaterial, rack);
    for (const x of [-.088, .088]) {
      add([.014, .071, .053], [x, -.021, 0], baseMaterial);
      const pivot = new Mesh(new CylinderGeometry(.014, .014, .012, 16).rotateZ(Math.PI / 2), guideMaterial);
      pivot.position.set(x, 0, 0);
      group.add(pivot);
    }
    add([.205, .018, .119], [0, -.056, 0], guideMaterial);
  } else {
    const baseH = height < 0.0465 ? Math.min(0.035, Math.max(0.006, height - 0.012)) : 0.035;
    const baseY = height < 0.0465 ? -(0.012 + baseH / 2) : -0.029;
    add(narrow ? [.084, baseH, .149] : [.117, baseH, .092], [0, baseY, 0], baseMaterial);
  }
  const riser = height - (kind === "tilt" ? .065 : .046);
  if (riser > 0) {
    add([narrow ? .070 : .106, riser, .082], [0, -.046 - riser / 2, 0], baseMaterial);
    add([.157, .008, .114], [0, -height + .004, 0], guideMaterial);
  }
  return group;
}

const RAIL_JAW_PARAMS = { jaw_open_gap_m: 0.11946, jaw_closed_gap_m: 0.0856, bear_gap_m: 0.11946 };

function wrapAngle(angle) {
  return ((angle + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
}

function smoothstep(u) {
  const t = Math.max(0, Math.min(1, u));
  return t * t * (3 - 2 * t);
}

function lerpJoints(a, b, u) {
  const s = smoothstep(u);
  return [
    a[0] + (b[0] - a[0]) * s,
    a[1] + wrapAngle(b[1] - a[1]) * s,
    a[2] + wrapAngle(b[2] - a[2]) * s,
    a[3] + wrapAngle(b[3] - a[3]) * s,
  ];
}

function evalJointPath(points, u) {
  if (!points?.length) return [0, 0, 0, 0];
  if (points.length === 1) return points[0];
  const t = Math.max(0, Math.min(1, u));
  const segments = points.length - 1;
  const scaled = t * segments;
  const index = Math.min(segments - 1, Math.floor(scaled));
  return lerpJoints(points[index], points[index + 1], scaled - index);
}

function solveRailArmIk(portWorld, carriageX, toolDirXZ, railSpec, preferredElbowSign = 0) {
  const arm = railSpec.arm_mount;
  const l1 = arm.upper_arm_m;
  const l2 = arm.forearm_m;
  const lt = arm.tool_m;
  const [sx, sy, sz] = portWorld;
  const [tx, tz] = toolDirXZ;
  const toolAngle = Math.atan2(-tz, tx);
  const tcpX = sx + arm.tcp_offset_m * tx;
  const tcpZ = sz + arm.tcp_offset_m * tz;
  const wristX = (tcpX - lt * tx) - carriageX;
  const wristY = -(tcpZ - lt * tz - railSpec.rail.axis_z_m);
  const r = Math.hypot(wristX, wristY);
  if (r > l1 + l2 - 1e-6 || r < Math.abs(l1 - l2) + 1e-6) return null;
  const c3 = (r * r - l1 * l1 - l2 * l2) / (2 * l1 * l2);
  if (Math.abs(c3) > 1) return null;
  const lift = sy + arm.grip_height_m - railSpec.deck.work_surface_world_y_m - arm.tcp_rest_y_m;
  if (lift < arm.lift_range_m[0] - 1e-6 || lift > arm.lift_range_m[1] + 1e-6) return null;
  let best = null;
  const signs = preferredElbowSign ? [preferredElbowSign, -preferredElbowSign] : [-1, 1];
  for (const sign of signs) {
    const j3 = sign * Math.acos(Math.max(-1, Math.min(1, c3)));
    const j2 = wrapAngle(Math.atan2(wristY, wristX) - Math.atan2(l2 * Math.sin(j3), l1 + l2 * Math.cos(j3)));
    const j4 = wrapAngle(toolAngle - j2 - j3);
    if (Math.abs(j2) <= arm.j2_limit_rad + 1e-6 && Math.abs(j3) <= arm.j3_limit_rad + 1e-6) {
      if (preferredElbowSign && sign === preferredElbowSign) return [lift, j2, j3, j4];
      if (!best || Math.abs(j2) < Math.abs(best[1])) best = [lift, j2, j3, j4];
    }
  }
  return best;
}

function makeRailSideBenches(railSpec) {
  const group = new Group();
  group.name = "rail_side_benches";
  const topMat = new MeshStandardMaterial({ color: 0xe6e9ef, roughness: 0.72, metalness: 0.04 });
  const pedMat = new MeshStandardMaterial({ color: 0xc8cfd9, roughness: 0.84, metalness: 0.06 });
  for (const box of railSpec.side_benches.boxes) {
    const isTop = box.name.endsWith("_top");
    const mesh = new Mesh(new BoxGeometry(...box.size_m), isTop ? topMat : pedMat);
    mesh.name = box.name;
    mesh.position.fromArray(box.center_m);
    group.add(mesh);
  }
  return group;
}

// The bench every workcell stands on: one slab whose top is y = 0, covering every device and fixture
// with a margin, so nests and plates read as bench positions rather than loose parts on the floor.
function makeBench(content) {
  const bounds = new Box3().setFromObject(content);
  const margin = .12, thickness = .04;
  const width = bounds.max.x - bounds.min.x + 2 * margin;
  const depth = bounds.max.z - bounds.min.z + 2 * margin;
  const bench = new Mesh(new BoxGeometry(width, thickness, depth),
    new MeshStandardMaterial({ color: 0xdedfe4, roughness: .9 }));
  bench.position.set((bounds.min.x + bounds.max.x) / 2, -thickness / 2 - .001, (bounds.min.z + bounds.max.z) / 2);
  bench.name = "bench";
  return bench;
}

export class Scene {
  constructor(canvas, { contactShadows = false, lighting = resolveLightingMode() } = {}) {
    this.canvas = canvas;
    this.contactShadowsEnabled = contactShadows;
    this.renderer = new WebGLRenderer({ canvas, alpha: true, antialias: true });
    this.scene = new ThreeScene();
    this.lighting = new StageLighting(this.renderer, this.scene, lighting);
    this.camera = new PerspectiveCamera(41, 1, 0.005, 20);
    this.loader = new GLTFLoader();
    this.loader.register?.(() => ({ name: "LabDojoPanelMaterials", afterRoot: preparePanelMaterials }));
    this.loader.setMeshoptDecoder?.(MeshoptDecoder);
    this.reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
    this.onMotionChange = () => this.updatePlayback();
    this.reducedMotion.addEventListener?.("change", this.onMotionChange);
    this.requestId = 0;
    this.lastLoopFrame = -Infinity;
    this.defaultFrame = null;
    this.previousWorkcellView = null;
    this.resetBindings();
    this.controls = new OrbitControls(this.camera, canvas);
    this.adaptive = createAdaptiveRender(this.renderer, this.scene, this.camera, this.controls);
    this.controls.enablePan = true;
    this.controls.screenSpacePanning = false;
    // Zoom towards the point under the cursor; the orbit pivot follows, so turning after a zoom turns about that spot.
    this.controls.zoomToCursor = true;
    this.controls.minPolarAngle = 0.20;
    this.controls.maxPolarAngle = Math.PI / 2 - 0.035;
    this.controls.listenToKeyEvents(canvas);
    this.controls.addEventListener("change", () => {
      this.updateCameraNear();
      this.drawSoon();
    });

    this.grid = new GridHelper(3, 30, 0xccc3b6, 0xdcd4c8);
    this.grid.material.transparent = true;
    this.grid.material.opacity = 0.9;
    this.grid.position.y = -0.002;
    this.previewLights = new Group();
    this.previewLights.add(...labLights());
    this.scene.add(this.previewLights, this.grid);

    this.center = new Vector3();
    this.size = 0.35;
    this.insets = { left: 0, right: 0, top: 0, bottom: 0 };
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(canvas);
    this.resize();
    if (new URLSearchParams(location.search).get("perf") === "1") {
      Object.defineProperty(globalThis, "labStage", { value: this, configurable: true });
    }
  }

  resize() {
    const { clientWidth: width, clientHeight: height } = this.canvas;
    if (!width || !height) return;
    this.updatePixelRatio();
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    // Centre the view in the free area: shift the frustum by half the difference of the insets.
    const { left, right, top, bottom } = this.insets;
    if (left || right || top || bottom) {
      this.camera.setViewOffset(width, height, (right - left) / 2, (bottom - top) / 2, width, height);
    } else {
      this.camera.clearViewOffset();
    }
    this.camera.updateProjectionMatrix();
    this.lighting.retier(width);
    this.updateContactShadows();
    this.drawSoon();
  }

  updatePixelRatio() {
    const ratio = Math.min(devicePixelRatio || 1, this.lighting.pixelRatioLimit);
    if (this.renderer.getPixelRatio() !== ratio) this.renderer.setPixelRatio(ratio);
  }

  // The part of the canvas (CSS px from each edge) that floating cards cover; the model is framed in
  // the rest. A page whose canvas nothing covers never calls this.
  setInsets(insets) {
    const next = { left: 0, right: 0, top: 0, bottom: 0, ...insets };
    if (Object.keys(next).every((key) => Math.abs(next[key] - this.insets[key]) < .5)) return;
    this.insets = next;
    this.resize();
    if (this.model && this.isDefaultView()) this.resetView();
  }

  // The free area in normalized device coordinates: its centre and half extent on each axis.
  freeArea() {
    const { clientWidth: width, clientHeight: height } = this.canvas;
    const { left, right, top, bottom } = this.insets;
    if (!width || !height) return { cx: 0, cy: 0, hx: 1, hy: 1, aspect: this.camera.aspect };
    const freeWidth = Math.max(width - left - right, width * .25);
    const freeHeight = Math.max(height - top - bottom, height * .25);
    return {
      cx: (left - right) / width, cy: (bottom - top) / height,
      hx: freeWidth / width, hy: freeHeight / height, aspect: freeWidth / freeHeight,
    };
  }

  // Every per-view binding in one place. A new view starts from here, so nothing of the previous
  // instrument or workcell (inspection parts, readers, arms, layout, plates) carries over.
  // The run state itself (this.state) is kept: the caller replaces it with setState or clear().
  resetBindings() {
    this.lighting.detach();
    if (this.routeLine) {
      this.routeLine.removeFromParent();
      dispose(this.routeLine);
    }
    this.layout = null;
    this.overview = null;
    this.overviewFrame = null;
    this.readers = new Map();
    this.arms = new Map();
    this.inspection = [];
    this.standaloneOfficialOps = { groups: [], extraGroups: [], extraParts: [] };
    this.fitInspection = false;
    this.fitMargin = null;
    this.fitDirection = null;
    this.inspectionOrbit = null;
    this.workcellAccess = new Map();
    this.workcellPeelers = new Map();
    this.workcellModels = new Map();
    for (const root of this.worldCarrierRoots || []) dispose(root);
    this.worldCarrierRoots = [];
    this.worldCarrierTemplates = new Map();
    this.worldStageMeshes = new Map();
    this.worldStageNativeNodes = new Set();
    this.worldStagePlan = null;
    this.worldStageActive = false;
    this.carrierTemplates = new Map();
    this.otherPlates = new Map();
    this.otherPlateLocations = null;
    this.stands = new Map();
    this.cradle = null;
    this.cradleAngle = 0;
    this.samplePlate = null;
    this.routeLine = null;
    this.motion = null;
    this.railWorkcell = null;
    this.activeFormat = undefined;
    this.focusedDevice = null;
    // Assembly playback: a loop renders continuously from the wall clock (or at a frozen playbackTime).
    this.assembly = null;
    this.continuous = false;
    this.playStart = null;
    this.playbackTime = null;
    this.onClipFrame = null;
    for (const station of this.flexStations?.values() || []) station.dispose();
    this.flexStations = new Map();
    for (const hook of this.fineOpsHooks?.values() || []) hook.onDetach?.();
    this.fineOpsHooks = new Map();
  }

  removeMounted() {
    this.adaptive?.cancel();
    for (const object of [this.model, this.contactShadows, this.overviewGround]) {
      if (!object) continue;
      this.scene.remove(object);
      if (object === this.assembly?.root) {
        this.assembly.dispose();
        this.assembly = this.playStart = this.playbackTime = null;
        this.continuous = false;
      } else dispose(object, object === this.model && Boolean(this.overviewGround));
    }
    this.model = this.contactShadows = this.overviewGround = null;
  }

  // Tear down listeners and GPU resources while the old context still owns
  // them. A new renderer can then reuse this canvas after context restoration.
  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.requestId++;
    if (this.frame) cancelAnimationFrame(this.frame);
    this.frame = null;
    this.resizeObserver.disconnect();
    this.loopVisibilityObserver?.disconnect();
    this.reducedMotion.removeEventListener?.("change", this.onMotionChange);
    this.controls.dispose();
    this.removeMounted();
    this.resetBindings();
    this.adaptive.dispose();
    this.lighting.environment?.dispose();
    this.lighting.key.shadow.dispose();
    dispose(this.grid);
    this.renderer.dispose();
    if (globalThis.labStage === this) delete globalThis.labStage;
  }

  // Drop the shown model and invalidate pending loads. A workcell refresh can leave its
  // camera in place until the loader knows whether the incoming devices are the same.
  clear({ keepWorkcellView = false } = {}) {
    if (!keepWorkcellView) this.previousWorkcellView = null;
    else if (this.layout && !this.isDefaultView()) {
      this.previousWorkcellView = { layout: this.layout, focusedDevice: this.focusedDevice };
    }
    this.requestId++;
    this.removeMounted();
    this.resetBindings();
    this.lighting.attach({ kind: "empty" });
    this.updatePixelRatio();
    this.state = null;
    this.bounds = null;
    this.controls.enablePan = true;
    this.controls.screenSpacePanning = false;
    this.controls.mouseButtons = { LEFT: 0, MIDDLE: 1, RIGHT: 2 };  // rotate, dolly, pan (three's MOUSE values)
    this.controls.touches = { ONE: 0, TWO: 2 };  // rotate, dolly + pan
    if (!this.previousWorkcellView) {
      this.defaultFrame = null;
      this.camera.near = NEAR_DEFAULT_M;
      this.camera.far = 20;
      this.camera.updateProjectionMatrix();
    }
    this.previewLights.visible = true;
    this.grid.visible = true;
    this.drawSoon();
  }

  // Load one instrument. Resolves to null when a later show/clear superseded this load (the caller
  // then does nothing), otherwise to { missing } with the bound node names the GLB lacks.
  async show(view, { assetId = null } = {}) {
    const id = ++this.requestId;
    const { scene: model } = await loadPanelModel(this.loader, view.model);
    if (id !== this.requestId) {
      dispose(model);
      return null;
    }
    const missing = new Set();
    const reader = bindReader(model, readerViewWithoutOfficialClaims(view), missing);
    // The catalogue controls use the same view object after show() resolves.
    if (view.model === NANODROP.model) view.inspection ??= NANODROP.inspection;
    const inspection = (view.inspection?.parts || []).map((part) => bindInspection(model, part, missing)).filter(Boolean);
    for (const definition of view.inspection?.secondary?.parts || []) {
      const part = bindInspection(model, definition, missing);
      if (part) inspection.push({ ...part, secondary: true });
    }
    const standaloneOfficialOps = createStandaloneOfficialOps({
      model,
      assetId,
      view,
      inspectionParts: inspection,
      bindPart: bindInspection,
      missing,
    });
    const orbit = view.inspection?.orbit;
    const deck = findNode(model, orbit?.node, missing);
    if (view.up_axis === "Z") model.rotation.x = -Math.PI / 2;
    this.resetBindings();
    this.inspection = inspection;
    this.standaloneOfficialOps = standaloneOfficialOps;
    this.fitInspection = Boolean(view.inspection?.fit_view);
    if (deck && orbit.diameter_m > 0) {
      this.inspectionOrbit = { deck, rest: deck.position.clone(), radius: orbit.diameter_m / 2, pending: false, started: null };
    }
    this.readers = new Map([["reader", reader]]);
    const preview = findNode(model, view.preview_node, missing);
    if (view.preview_node && !preview) {
      dispose(model);
      throw new Error(`找不到预览部件：${view.preview_node}`);
    }
    if (preview) {
      // Keep the ancestry for world transforms and disposal, but frame and cast shadows from the accessory alone.
      for (let node = preview; node !== model; node = node.parent) {
        for (const sibling of node.parent.children) {
          if (sibling !== node) sibling.visible = false;
        }
      }
      model.updateWorldMatrix(true, true);
    }
    const frameBounds = preview ? new Box3().setFromObject(preview) : undefined;
    this.mount(model, [["instrument", [preview || model]]], null, { frameBounds });
    return { missing: reportMissing(view.model, missing) };
  }

  // Load an assembly manifest (view.assembly). Same supersession rule as show(); a loop plays from the wall clock,
  // stages drive the inspection parts and the plate holds.
  async showAssembly(view, { build, onClipFrame, fitMargin } = {}) {
    const id = ++this.requestId;
    let assembly;
    if (build) {
      assembly = await build(this.loader, view);
    } else {
      const manifest = await fetchAssembly(view);
      if (id !== this.requestId) return null;
      if (view.playback !== manifest.kind) {
        throw new Error(`装配清单 ${manifest.id} 是 ${manifest.kind} 类型，与 playback = ${view.playback} 不一致`);
      }
      assembly = await Assembly.build(manifest, this.loader);
    }
    if (id !== this.requestId) {
      assembly.dispose();
      return null;
    }
    this.resetBindings();
    this.assembly = assembly;
    this.fitDirection = view.fit_direction;
    const { manifest } = assembly;
    if (assembly.kind === "loop") {
      if (!this.loopVisibilityObserver) {
        // A positive threshold distinguishes a visible canvas from one just touching the viewport.
        this.loopVisibilityObserver = new IntersectionObserver((entries) => {
          this.loopCanvasVisible = entries.at(-1).intersectionRatio > 0;
          if (this.loopCanvasVisible && this.continuous) this.drawSoon();
        }, { threshold: Number.EPSILON });
        this.loopVisibilityObserver.observe(this.canvas);
      }
      this.playStart = performance.now();
      this.onClipFrame = onClipFrame || null;
      if (this.onClipFrame) this.playbackTime = 0;
      assembly.evaluate(0);
    } else {
      this.inspection = assembly.inspectionParts();
      this.fitInspection = Boolean(view.inspection?.fit_view);
    }
    const dynamicRoots = assembly.kind === "loop" ? assembly.dynamicRoots() : undefined;
    const frameBounds = assembly.framingBounds?.();
    const contactRoots = assembly.contactShadowRoots?.();
    this.mount(assembly.root, [["instrument", contactRoots ?? [assembly.root]]], null,
      { dynamicRoots, frameBounds, fitMargin });
    this.updatePlayback();
    return {
      missing: reportMissing(`装配 ${manifest.id}`, assembly.missing),
      hasChemlab: Object.values(manifest.parts).some(({ license }) => license === "chemlab"),
    };
  }

  // Freeze the loop at `seconds` (tests, screenshots), or resume wall-clock playback with null.
  setPlaybackTime(seconds) {
    if (this.onClipFrame && seconds == null && this.playbackTime !== null) {
      const offset = this.playbackTime >= this.assembly.period ? 0 : this.playbackTime;
      this.playStart = performance.now() - offset * 1000;
    }
    this.playbackTime = seconds ?? null;
    this.updatePlayback();
  }

  playClip({ restart = false } = {}) {
    if (!this.onClipFrame) return;
    if (restart) this.playbackTime = 0;
    this.setPlaybackTime(null);
  }

  pauseClip() {
    if (this.onClipFrame) this.setPlaybackTime(this.playbackSeconds());
  }

  updatePlayback() {
    this.continuous = this.assembly?.kind === "loop" && this.playbackTime === null &&
      (Boolean(this.onClipFrame) || !this.reducedMotion.matches);
    this.drawSoon();
  }

  playbackSeconds() {
    if (this.playbackTime !== null) return this.playbackTime;
    const elapsed = (performance.now() - this.playStart) / 1000;
    if (this.onClipFrame) return Math.min(elapsed, this.assembly.period);
    return this.reducedMotion.matches ? 0 : elapsed;
  }

  async showOverview(groups, onProgress, onFrame) {
    const id = ++this.requestId;
    const groundColor = getComputedStyle(this.canvas).getPropertyValue("--ground").trim();
    const overview = new InstrumentOverview(groups, groundColor);
    this.resetBindings();
    this.overview = overview;
    this.overviewFrame = onFrame;
    this.controls.enablePan = true;
    // Same as the other views: drag turns the view, right drag (or two fingers) slides it over the ground.
    this.controls.screenSpacePanning = false;
    this.controls.mouseButtons = { LEFT: 0, MIDDLE: 1, RIGHT: 2 };  // rotate, dolly, pan (three's MOUSE values)
    this.controls.touches = { ONE: 0, TWO: 2 };  // rotate, dolly + pan
    this.camera.near = NEAR_OVERVIEW_M;
    this.camera.far = 250;
    this.camera.updateProjectionMatrix();
    this.mount(overview.root);

    const pending = [...overview.entries.values()].filter(({ status }) => status === "loading");
    onProgress(overview);
    let next = 0;
    let completed = 0;
    let notified = 0;
    let lastDrawMs = 0;
    const notifyOverview = () => {
      const now = performance.now();
      if (lastDrawMs && now - lastDrawMs < 120) return;
      lastDrawMs = now;
      notified = completed;
      this.drawSoon();
      onProgress(overview);
    };
    // Leave some browser bandwidth for navigation and cap concurrent GLB decodes.
    await Promise.all(Array.from({ length: Math.min(4, pending.length) }, async () => {
      while (id === this.requestId && next < pending.length) {
        const entry = pending[next++];
        let model, mountedAssembly;
        try {
          if (entry.view.assembly) {
            // A static composition: the loop at t = 0, stages at rest. Nothing plays in the overview.
            const manifest = await fetchAssembly(entry.view);
            if (id !== this.requestId) return;
            const assembly = await Assembly.build(manifest, this.loader);
            if (id !== this.requestId) {
              assembly.dispose();
              return;
            }
            dispose(overview.setModel(entry, assembly.root, "ready"));
            mountedAssembly = assembly;
          } else {
            ({ scene: model } = await loadPanelModel(this.loader, entry.view.model));
            if (id !== this.requestId) {
              dispose(model);
              return;
            }
            if (entry.view.up_axis === "Z") model.rotation.x = -Math.PI / 2;
            // Catalogue template nodes are construction aids for other views.
            for (const name of entry.view.template_nodes || []) {
              const node = model.getObjectByName(name);
              if (node) node.visible = false;
            }
            dispose(overview.setModel(entry, model, "ready"));
          }
        } catch {
          if (id !== this.requestId) return;
          if (model) dispose(model);
          entry.status = "failed";
        }
        if (mountedAssembly && entry.id === "maglev_line") {
          try {
            batchOverviewMaglev(mountedAssembly);
          } catch (error) {
            console.warn("仪器总览中的磁悬浮环线合批失败，保留原网格", error);
          }
        }
        completed += 1;
        notifyOverview();
      }
    }));
    if (id === this.requestId) {
      this.lighting.finishOverview(Array.from(overview.entries.values(), ({ model }) => model));
      this.updateContactShadows();
      this.drawSoon();
      if (notified < completed) onProgress(overview);
    }
  }

  overviewViewport() {
    const rect = this.canvas.getBoundingClientRect();
    return { width: rect.width, height: rect.height };
  }

  projectOverview(point, bounds, viewport = null) {
    const { width, height } = viewport || this.canvas.getBoundingClientRect();
    const projected = point.clone().project(this.camera);
    const x = (projected.x + 1) * width / 2;
    const y = (1 - projected.y) * height / 2;
    const { left, right, top, bottom } = this.insets;
    if (projected.z < -1 || projected.z > 1 || x <= left || x >= width - right || y >= height - bottom) return null;
    if (!bounds) return y >= top ? { x, y } : null;
    // An isometric projection can place the model's back edge above its world-space top centre.
    const corner = new Vector3();
    let topY = y;
    for (let mask = 0; mask < 8; mask++) {
      corner.set(mask & 1 ? bounds.max.x : bounds.min.x, mask & 2 ? bounds.max.y : bounds.min.y,
        mask & 4 ? bounds.max.z : bounds.min.z).project(this.camera);
      if (corner.z >= -1 && corner.z <= 1) topY = Math.min(topY, (1 - corner.y) * height / 2);
    }
    return { x, y: Math.max(top + 26, topY - 6) };
  }

  pickOverview(clientX, clientY) {
    if (!this.overview) return null;
    const rect = this.canvas.getBoundingClientRect();
    const x = 2 * (clientX - rect.left) / rect.width - 1;
    const y = 1 - 2 * (clientY - rect.top) / rect.height;
    return this.overview.pick(x, y, this.camera);
  }

  selectOverview(id, locate = false) {
    const entry = this.overview?.select(id);
    if (entry && locate) {
      const center = entry.bounds.getCenter(new Vector3());
      this.controls.target.copy(center);
      this.controls.minDistance = MIN_ZOOM_M;
      this.fit(entry.bounds, center, new Vector3(.22, 1, 1.8), .50);
      this.controls.update();
    }
    this.drawSoon();
    return entry;
  }

  // A mounted world projection belongs to its originating scene. A new mount must supply its own.
  async showWorkcell(layout, { state = hasWorldStageProjection(this.state) ? null : this.state } = {}) {
    const id = ++this.requestId;
    const railSpec = railSpecFor(layout.id);
    const standardPlate = await loadSbs96Plate(this.loader);
    if (id !== this.requestId) return null;
    const root = new Group();
    const readers = new Map();
    const arms = new Map();
    const flexStations = new Map();
    const models = new Map();
    const access = new Map();
    const peelers = new Map();
    const missing = new Set();
    let railArmId = null;
    let railArmModel = null;
    const loaded = await Promise.allSettled(Object.entries(layout.devices).map(async ([deviceId, device]) => {
      const { view } = device;
      if (!view.model) return;
      const { scene: model } = await loadPanelModel(this.loader, view.model);
      const { position_m, yaw_rad } = placementFor(layout.id, deviceId, device);
      root.add(model);
      model.rotation.order = "YXZ";
      if (view.up_axis === "Z") model.rotation.x = -Math.PI / 2;
      model.rotation.y = yaw_rad;
      model.position.fromArray(position_m);
      models.set(deviceId, model);
      if (device.asset === "microvolume_uv" && view.model === NANODROP.model) {
        const dockPort = Object.values(layout.ports)
          .find((port) => port.device === deviceId && port.asset_port === "nest");
        if (dockPort) {
          const { scene: dock } = await loadPanelModel(this.loader, NANODROP.dock);
          const station = new Group();
          station.name = "NanoDropWorkcell";
          root.add(station);
          station.add(model, dock);
          model.position.add(new Vector3(NANODROP.hostOffsetM, 0, 0).applyQuaternion(model.quaternion));
          // The GLB origin is the top of the support rails. Plate seating and transfer endpoints
          // continue to use the same replay port, including its world height.
          dock.position.fromArray(this.portPosition(dockPort, layout));
          models.set(deviceId, station);
        }
      }
      const labware = findNode(model, view.preview_labware_node, missing);
      if (labware) labware.visible = false;
      const controller = createWorkcellAccessController({
        model,
        deviceId,
        device,
        view,
        bindPart: bindInspection,
        missing,
      });
      if (controller) access.set(deviceId, controller);
      if (device.asset === "plate_peeler") {
        const peeler = bindPeeler(model, missing);
        if (peeler) peelers.set(deviceId, peeler);
      }
      if (view.tray_node || view.cover_node) {
        readers.set(deviceId, bindReader(model, readerViewWithoutOfficialClaims(view), missing));
      }
      if (view.arm_nodes) {
        const arm = bindArm(model, view.arm_nodes, missing, railSpec ? null : layout.panel_arm_kinematics?.[deviceId]);
        if (arm) {
          arms.set(deviceId, arm);
          if (railSpec && !railArmId) {
            railArmId = deviceId;
            railArmModel = model;
          }
        }
      }
      if (FLEX_ASSETS.has(device.asset)) {
        const station = bindFlexStation(model, deviceId, device, missing);
        if (station) flexStations.set(deviceId, station);
      }
    }));
    if (id !== this.requestId) {
      for (const station of flexStations.values()) station.dispose();
      dispose(root);
      return null;
    }
    const failure = loaded.find((result) => result.status === "rejected");
    if (failure) {
      for (const station of flexStations.values()) station.dispose();
      dispose(root);
      throw failure.reason;
    }
    let railWorkcell = null;
    if (railSpec) {
      const transportUrls = [
        railSpec.rail.model,
        railSpec.carriage.model,
        railSpec.deck.model,
        railSpec.deck_seats.deck_seat_a.seat_model,
      ];
      const loadedTransport = await Promise.allSettled(
        transportUrls.map(async (url) => (await loadPanelModel(this.loader, url)).scene),
      );
      if (id !== this.requestId) {
        for (const res of loadedTransport) if (res.status === "fulfilled") dispose(res.value);
        for (const station of flexStations.values()) station.dispose();
        dispose(root);
        return null;
      }
      const transportFailure = loadedTransport.find((res) => res.status === "rejected");
      if (transportFailure) {
        for (const res of loadedTransport) if (res.status === "fulfilled") dispose(res.value);
        for (const station of flexStations.values()) station.dispose();
        dispose(root);
        throw transportFailure.reason;
      }
      const [railModel, carriageModel, deckModel, seatAModel] = loadedTransport.map((res) => res.value);
      railModel.position.fromArray(railSpec.rail.position_m);
      railModel.scale.fromArray(railSpec.rail.scale);
      railModel.rotation.y = railSpec.rail.yaw_rad;
      root.add(railModel);

      const carriageRoot = new Group();
      carriageRoot.name = "rail_carriage_assembly";
      carriageRoot.position.set(railSpec.rail.default_park_x_m, 0, railSpec.rail.axis_z_m);
      carriageModel.scale.fromArray(railSpec.carriage.scale);
      carriageModel.rotation.y = railSpec.carriage.yaw_rad;
      carriageRoot.add(carriageModel);

      deckModel.position.fromArray(railSpec.deck.offset_from_carriage_m);
      deckModel.scale.fromArray(railSpec.deck.scale);
      deckModel.rotation.y = railSpec.deck.yaw_rad;
      carriageRoot.add(deckModel);

      // Seats and PF400 attach directly under carriageRoot (unscaled in Z) so their geometry stays true-to-scale.
      seatAModel.position.fromArray(railSpec.deck_seats.deck_seat_a.seat_offset_from_carriage_m);
      carriageRoot.add(seatAModel);
      const seatBModel = cloneCarrierTemplate(seatAModel);
      seatBModel.position.fromArray(railSpec.deck_seats.deck_seat_b.seat_offset_from_carriage_m);
      carriageRoot.add(seatBModel);

      const seatAPlateAnchor = new Group();
      seatAPlateAnchor.name = "deck_seat_a_plate_anchor";
      seatAPlateAnchor.position.fromArray(railSpec.deck_seats.deck_seat_a.plate_origin_local_to_carriage_m);
      carriageRoot.add(seatAPlateAnchor);

      if (railArmModel) {
        railArmModel.rotation.set(0, railSpec.arm_mount.yaw_rad, 0);
        railArmModel.position.fromArray(railSpec.arm_mount.offset_from_carriage_m);
        carriageRoot.add(railArmModel);
      }
      root.add(carriageRoot);
      const sideBenches = makeRailSideBenches(railSpec);
      root.add(sideBenches);
      const deviceAccessParts = new Map();
      const deviceAccessReused = new Set();
      for (const [deviceId, defs] of Object.entries(railSpec.device_access_parts || {})) {
        const model = models.get(deviceId);
        if (!model || !Array.isArray(defs) || !defs.length) continue;
        const existingByNode = new Map();
        for (const part of access.get(deviceId)?.allParts || []) {
          if (part?.node?.name && !existingByNode.has(part.node.name)) {
            existingByNode.set(part.node.name, part);
          }
        }
        const bound = [];
        for (const def of defs) {
          if (!def?.node) continue;
          const reused = existingByNode.get(def.node);
          if (reused) {
            const railPose = inspectionPart(reused.node, def);
            reused.openPosition.copy(railPose.openPosition);
            reused.openQuaternion.copy(railPose.openQuaternion);
            bound.push(reused);
            deviceAccessReused.add(reused);
          } else {
            const part = bindInspection(model, def, missing);
            if (part) {
              existingByNode.set(def.node, part);
              bound.push(part);
            }
          }
        }
        if (bound.length) deviceAccessParts.set(deviceId, bound);
      }
      const portMounts = new Map();
      const sealerParts = deviceAccessParts.get("sealer") || [];
      const sealerCarrier = sealerParts.find((part) => part.node?.name === "ahs__plate_adapter__00")
        || sealerParts.find((part) => !part.openPosition.equals(part.position));
      const sealerPortId = "sealer.carrier";
      const sealerOpenWorld = portOverrideFor(layout.id, sealerPortId)?.position_m
        || railSpec.station_stops?.[sealerPortId]?.port_world_m;
      if (sealerCarrier?.node && sealerOpenWorld) {
        const savedPos = sealerCarrier.node.position.clone();
        const savedQuat = sealerCarrier.node.quaternion.clone();
        sealerCarrier.node.position.copy(sealerCarrier.openPosition);
        sealerCarrier.node.quaternion.copy(sealerCarrier.openQuaternion);
        root.updateMatrixWorld(true);
        const anchor = new Group();
        anchor.name = "sealer_carrier_plate_anchor";
        anchor.position.copy(sealerCarrier.node.worldToLocal(new Vector3(...sealerOpenWorld)));
        sealerCarrier.node.add(anchor);
        sealerCarrier.node.position.copy(savedPos);
        sealerCarrier.node.quaternion.copy(savedQuat);
        root.updateMatrixWorld(true);
        portMounts.set(sealerPortId, anchor);
      }
      railWorkcell = {
        spec: railSpec,
        railModel,
        carriageRoot,
        seatAPlateAnchor,
        armId: railArmId,
        currentX: railSpec.rail.default_park_x_m,
        deviceAccessParts,
        deviceAccessReused,
        portMounts,
      };
    }
    const carriers = new Map();
    for (const [format, { device, node }] of Object.entries(layout.carrier_models || {})) {
      const template = models.get(device) && findNode(models.get(device), node, missing);
      if (template) carriers.set(format, template);
    }
    const worldCarrierTemplates = new Map();
    const worldCarrierRoots = [];
    const standaloneSpecs = collectStandaloneCarrierSpecs(layout);
    if (standaloneSpecs.length) {
      const uniqueModels = [...new Set(standaloneSpecs.map((spec) => spec.model))].sort();
      const loadedStandalone = await Promise.allSettled(
        uniqueModels.map(async (modelUrl) => [modelUrl, (await loadPanelModel(this.loader, modelUrl)).scene]),
      );
      if (id !== this.requestId) {
        for (const result of loadedStandalone) {
          if (result.status === "fulfilled") dispose(result.value[1]);
        }
        for (const station of flexStations.values()) station.dispose();
        dispose(root);
        return null;
      }
      const standaloneFailure = loadedStandalone.find((result) => result.status === "rejected");
      if (standaloneFailure) {
        for (const result of loadedStandalone) {
          if (result.status === "fulfilled") dispose(result.value[1]);
        }
        for (const station of flexStations.values()) station.dispose();
        dispose(root);
        throw standaloneFailure.reason;
      }
      const sceneByModel = new Map(loadedStandalone.map((result) => result.value));
      for (const scene of sceneByModel.values()) worldCarrierRoots.push(scene);
      for (const spec of standaloneSpecs) {
        const assetScene = sceneByModel.get(spec.model);
        const template = assetScene && findNode(assetScene, spec.node, missing);
        if (!template) continue;
        worldCarrierTemplates.set(spec.templateKey, template);
        for (const fmt of spec.formats) {
          if (!carriers.has(fmt)) carriers.set(fmt, template);
        }
      }
    }
    const previous = this.previousWorkcellView || (this.layout && !this.isDefaultView()
      ? { layout: this.layout, focusedDevice: this.focusedDevice } : null);
    this.previousWorkcellView = null;
    const preserveView = Boolean(previous && previous.layout.id === layout.id
      && Object.keys(previous.layout.devices).length === Object.keys(layout.devices).length
      && Object.entries(layout.devices).every(([deviceId, device]) => {
        const before = previous.layout.devices[deviceId];
        return before?.asset === device.asset && before?.view.model === device.view.model;
      }));
    this.resetBindings();
    this.cradle = null;
    for (const [portId, port] of Object.entries(layout.ports)) {
      if ((port.device && !port.fixture) || port.fixture === "none") continue;
      const override = portOverrideFor(layout.id, portId);
      const position = this.portPosition(port, layout, portId);
      const standHeight = override?.stand_base_y_m != null ? position[1] - override.stand_base_y_m : position[1];
      const stand = makeStand(port.fixture, standHeight);
      stand.position.fromArray(position);
      if (port.fixture === "tilt") {
        this.cradle = stand.userData.cradle;
        this.cradleRaiseAngle = port.tilt_rad;
      }
      root.add(stand);
      this.stands.set(portId, stand);
    }
    const bench = makeBench(root);
    root.add(bench);
    this.layout = layout;
    this.railWorkcell = railWorkcell;
    this.workcellAccess = access;
    this.workcellPeelers = peelers;
    this.workcellModels = models;
    this.worldCarrierTemplates = worldCarrierTemplates;
    this.worldCarrierRoots = worldCarrierRoots;
    this.carrierTemplates = carriers;
    this.standardPlate = standardPlate;
    this.readers = readers;
    this.arms = arms;
    this.flexStations = flexStations;
    for (const station of flexStations.values()) this.scene.add(station.helpers);
    this.focusedDevice = preserveView && models.has(previous.focusedDevice) ? previous.focusedDevice : null;
    this.state = state;
    const shadowCasters = Array.from(models, ([device, model]) => [device, [model]])
      .filter(([device]) => !railWorkcell || device !== railWorkcell.armId);
    if (railWorkcell) {
      shadowCasters.push(["rail_track", [railWorkcell.railModel]]);
    }
    this.mount(root, shadowCasters, bench, { preserveView });
    this.samplePlate = makeWorkcellPlate(standardPlate, this.state?.transfer?.trajectory?.plate_size_m,
      this.state?.transfer?.trajectory?.plate_yaw_rad);
    this.routeLine = new Line(new BufferGeometry(), new LineBasicMaterial({
      color: 0xffc869, transparent: true, opacity: .68,
    }));
    this.scene.add(this.routeLine);
    root.add(this.samplePlate);
    this.lighting.mark(this.samplePlate, true);
    this.setState(this.state, { immediate: true });
    return { missing: reportMissing(`工作站 ${layout.id || ""}`.trim(), missing) };
  }

  setInspection(open, { secondary = false } = {}) {
    const immediate = this.reducedMotion.matches;
    const orbit = this.inspectionOrbit;
    if (orbit) {
      orbit.deck.position.copy(orbit.rest);
      orbit.started = null;
      orbit.pending = !open && !immediate && this.inspection.some((part) => part.open);
    }
    for (const part of this.inspection) {
      if (Boolean(part.secondary) !== secondary) continue;
      part.open = open;
      if (immediate) updateInspection(part, true);
    }
    if (this.inspection.length && this.model) {
      const currentBounds = new Box3().setFromObject(this.model);
      const poses = this.inspection.map(({ node }) => [node, node.position.clone(), node.quaternion.clone()]);
      for (const part of this.inspection) updateInspection(part, true);
      this.assembly?.applyStageHolds(this.inspection, open);
      const targetBounds = new Box3().setFromObject(this.model);
      if (this.fitInspection) {
        this.bounds = targetBounds;
        targetBounds.getCenter(this.center);
        this.size = Math.max(...targetBounds.getSize(new Vector3()).toArray());
      }
      for (const [node, position, quaternion] of poses) {
        node.position.copy(position);
        node.quaternion.copy(quaternion);
      }
      this.assembly?.applyStageHolds(this.inspection, open);
      this.lighting.refit(currentBounds.union(targetBounds));
      if (this.fitInspection && this.isDefaultView()) this.resetView();
    }
    this.drawSoon();
  }

  updateInspectionOrbit(now) {
    const orbit = this.inspectionOrbit;
    if (!orbit?.pending || !this.inspection.every(settledInspection)) return false;
    if (this.reducedMotion.matches) {
      const changed = !orbit.deck.position.equals(orbit.rest);
      orbit.deck.position.copy(orbit.rest);
      orbit.pending = false;
      return changed;
    }
    orbit.started ??= now;
    const seconds = (now - orbit.started) / 1000;
    const radius = orbit.radius * Math.max(0, Math.min(1, seconds * 4, (2 - seconds) * 4));
    const phase = seconds * 2 * Math.PI;
    orbit.deck.position.copy(orbit.rest);
    orbit.deck.position.x += radius * Math.cos(phase);
    orbit.deck.position.z += radius * Math.sin(phase);
    orbit.pending = seconds < 2;
    if (orbit.pending) this.drawSoon();
    return true;
  }

  mount(model, casters = [], support = null, { preserveView = false, dynamicRoots, frameBounds, fitMargin } = {}) {
    const bounds = frameBounds || this.overview?.bounds || new Box3().setFromObject(model);
    this.bounds = bounds;
    this.fitMargin = fitMargin;
    bounds.getCenter(this.center);
    const span = bounds.getSize(new Vector3());
    this.size = Math.max(...span.toArray());
    this.removeMounted();
    this.model = model;
    this.grid.position.y = bounds.min.y - 0.003;
    this.grid.scale.setScalar(this.size / (this.layout ? 2 : .65));
    // The overview supplies its own ground and lights. A workcell stands on its own bench.
    this.grid.visible = !this.overview && !model.getObjectByName("bench");
    const kind = this.overview ? "overview" : this.layout ? "workcell" : this.assembly?.kind || "instrument";
    const profile = this.lighting.profileFor(kind);
    this.previewLights.visible = !this.overview && !profile.studio;
    this.scene.add(model);
    if (this.contactShadowsEnabled || profile.studio) this.mountContactShadows(casters, support);
    this.lighting.attach({ kind, model, bounds, support, contactShadows: this.contactShadows, dynamicRoots });
    this.updateContactShadows();
    if (this.overview) {
      this.overviewGround = this.overview.ground;
      this.scene.add(this.overviewGround);
    }
    this.updatePixelRatio();
    this.setState(this.state, { immediate: true });
    if (preserveView) this.updateWorkcellVisibility();
    else this.resetView();
  }

  updateContactShadows() {
    if (this.contactShadows) this.contactShadows.visible = this.lighting.usesContactShadows();
    this.overview?.setLighting(this.lighting);
  }

  mountContactShadows(casters, support) {
    const surface = support && new Box3().setFromObject(support);
    const group = new Group();
    let resources;
    for (const [name, objects] of casters) {
      const footprint = shadowOnSupport(objects.flatMap(meshBoxes), surface);
      if (!footprint) continue;
      resources ||= contactShadowResources();
      const shadow = contactShadowMesh(resources);
      shadow.name = name;
      shadow.position.set(footprint.x, footprint.y, footprint.z);
      shadow.scale.set(footprint.width, footprint.depth, 1);
      group.add(shadow);
    }
    if (!resources) return;
    // Keep the planes outside the model tree so they never affect framing or part inspection.
    this.contactShadows = group;
    this.scene.add(group);
  }

  clearWorldStageRender() {
    if (this.worldStageMeshes?.size) {
      for (const entry of this.worldStageMeshes.values()) {
        this.lighting.unmark(entry.mesh);
        this.model?.remove(entry.mesh);
        dispose(entry.mesh);
      }
      this.worldStageMeshes.clear();
    }
    if (this.worldStageNativeNodes?.size) {
      for (const node of this.worldStageNativeNodes) node.visible = false;
      this.worldStageNativeNodes.clear();
    }
    this.worldStagePlan = null;
    this.worldStageActive = false;
  }

  applyWorldStagePlan(plan, { immediate = false, state = this.state } = {}) {
    if (!this.layout || !this.model) return plan;
    if (this.otherPlates?.size) {
      for (const [id, mesh] of this.otherPlates) {
        this.lighting.unmark(mesh);
        this.model.remove(mesh);
        dispose(mesh);
        this.otherPlates.delete(id);
      }
    }
    if (this.samplePlate) this.samplePlate.visible = false;
    if (this.routeLine) this.routeLine.visible = false;
    this.motion = null;

    this.worldStageMeshes ??= new Map();
    const desiredById = new Map(
      plan.stage_carriers.map((cmd) => [cmd.carrier_id, { cmd, signature: JSON.stringify(cmd.visual) }]),
    );
    for (const [cid, entry] of [...this.worldStageMeshes.entries()]) {
      const next = desiredById.get(cid);
      if (next && next.signature === entry.visualSignature) continue;
      this.lighting.unmark(entry.mesh);
      this.model.remove(entry.mesh);
      dispose(entry.mesh);
      this.worldStageMeshes.delete(cid);
    }

    for (const cmd of plan.stage_carriers) {
      const signature = desiredById.get(cmd.carrier_id).signature;
      let entry = this.worldStageMeshes.get(cmd.carrier_id);
      if (!entry) {
        const built = makeWorldStageCarrierMesh(cmd, {
          worldCarrierTemplates: this.worldCarrierTemplates,
          workcellModels: this.workcellModels,
          carrierTemplates: this.carrierTemplates,
          standardPlate: this.standardPlate,
          internalMeshes: plan.device_internal_meshes,
        });
        this.model.add(built.mesh);
        this.lighting.mark(built.mesh, true);
        entry = {
          mesh: built.mesh,
          portId: cmd.port_id,
          visualSignature: signature,
          renderKind: built.renderKind,
          command: cmd,
        };
        this.worldStageMeshes.set(cmd.carrier_id, entry);
      } else {
        entry.portId = cmd.port_id;
        entry.command = cmd;
        if (entry.mesh.userData?.worldStageCarrier) {
          entry.mesh.userData.worldStageCarrier.port_id = cmd.port_id;
        }
      }
      entry.mesh.visible = cmd.visible;
      entry.mesh.position.fromArray(cmd.position_m);
      entry.mesh.rotation.y = cmd.yaw_rad;
      entry.mesh.rotation.x = cmd.tilt_fixture && this.cradle ? this.cradle.rotation.x : 0;
    }

    for (const [id, binding] of this.readers || []) {
      const effectiveReaderState = sanitizeReaderStateForWorldStage(plan, id, state?.readers?.[id], binding);
      updateReader(binding, effectiveReaderState, immediate, true);
    }
    this.worldStageNativeNodes ??= new Set();
    const nextNativeNodes = new Set();
    for (const nativeCmd of plan.device_native_meshes) {
      const deviceModel = this.workcellModels?.get(nativeCmd.device);
      const node = deviceModel?.getObjectByName(nativeCmd.node);
      if (node) {
        node.visible = nativeCmd.visible;
        nextNativeNodes.add(node);
      }
    }
    for (const staleNode of this.worldStageNativeNodes) {
      if (!nextNativeNodes.has(staleNode)) staleNode.visible = false;
    }
    this.worldStageNativeNodes = nextNativeNodes;

    this.worldStagePlan = plan;
    this.worldStageActive = true;
    this.lighting.invalidate();
    return plan;
  }

  setWorldStage(worldStage, { immediate = false, readers, devices, unmappedPolicy = "report" } = {}) {
    if (worldStage == null) {
      this.clearWorldStageRender();
      this.setState(null, { immediate });
      return null;
    }
    const nextState = {
      ...(readers !== undefined ? { readers } : {}),
      ...(devices !== undefined ? { devices } : {}),
      world_stage: worldStage,
    };
    this.setState(nextState, { immediate, unmappedPolicy });
    return this.worldStagePlan;
  }

  setState(state, { immediate = false, unmappedPolicy = "report" } = {}) {
    const snap = immediate || this.reducedMotion.matches;
    const hasWorldStage = Boolean(this.layout && hasWorldStageProjection(state));
    const worldPlan = hasWorldStage
      ? planWorldStageRender(state.world_stage, this.layout, {
        unmappedPolicy,
        portPosition: (port, layout) => this.portPosition(port, layout),
        placementFor,
        portInView: (portId) => this.portInView(portId),
      })
      : null;

    this.state = state;
    if (!hasWorldStage && this.worldStageActive) {
      this.clearWorldStageRender();
    }
    if (!this.layout && this.standaloneOfficialOps?.groups?.length) {
      applyStandaloneOfficialOps(this.standaloneOfficialOps.groups, state, { snap, updatePart: updateInspection });
    }
    const transferReaders = [];
    const useRailTransfer = Boolean(
      !hasWorldStage
      && this.railWorkcell
      && state?.transfer
      && this.arms.get(this.railWorkcell.armId)
      && this.railWorkcell.spec.station_stops[state.transfer.source]
      && this.railWorkcell.spec.station_stops[state.transfer.target]
    );
    const railSrcDev = useRailTransfer ? this.layout?.ports?.[state.transfer.source]?.device : null;
    const officialControlled = new Set();
    for (const [id, access] of this.workcellAccess || []) {
      if (useRailTransfer) {
        this.applyRailDeviceDoor(id, !snap && id === railSrcDev ? "open" : "settled", true);
        continue;
      }
      const atDevice = (port) => this.layout?.ports?.[port]?.device === id;
      const transfer = state?.transfer;
      const inTransfer = transfer && (atDevice(transfer.source) || atDevice(transfer.target));
      const inNest = !hasWorldStage
        && (atDevice(state?.plate_location) || Object.values(state?.carrier_locations || {}).some(atDevice));
      const legacyOpen = Boolean(inTransfer || (inNest && state?.plate_devices?.[id]?.state !== "running"));
      const accessResult = applyWorkcellAccessState(access, state, {
        legacyOpen,
        snap,
        inTransfer: Boolean(inTransfer),
        updatePart: updateInspection,
      });
      if (accessResult?.controlledCount > 0) officialControlled.add(id);
    }
    for (const [id, { shuttle }] of this.workcellPeelers) {
      if (useRailTransfer) {
        this.applyRailDeviceDoor(id, !snap && id === railSrcDev ? "open" : "settled", true);
        continue;
      }
      const transfer = state?.transfer;
      const inTransfer = transfer
        && [transfer.source, transfer.target].some((port) => this.layout.ports[port]?.device === id);
      shuttle.open = !inTransfer && state?.plate_devices?.[id]?.state === "running";
      if (snap || inTransfer) updateInspection(shuttle, true);
    }
    if (this.cradle) {
      this.cradleAngle = state?.rai_tilted ? this.cradleRaiseAngle : 0;
      if (snap || state?.transfer) this.cradle.rotation.x = this.cradleAngle;
    }
    if (!hasWorldStage) {
      for (const [id, binding] of this.readers) {
        const transfer = state?.transfer;
        const isSourceReader = Boolean(transfer && this.layout?.ports?.[transfer.source]?.device === id);
        const isTargetReader = Boolean(transfer && this.layout?.ports?.[transfer.target]?.device === id);
        if (useRailTransfer) {
          this.applyRailDeviceDoor(id, !snap && isSourceReader ? "open" : "settled", true);
          continue;
        }
        const bindsPort = Boolean(
          transfer
          && (transfer.trajectory || this.layout?.carrier_formats)
          && (isSourceReader || isTargetReader)
        );
        const openForTransfer = !snap && bindsPort;
        const readerState = openForTransfer
          ? { ...(state?.readers?.[id] || {}), [binding.trayState]: true, tray_open: true }
          : (this.layout ? state?.readers?.[id] : state);
        if (openForTransfer) transferReaders.push(id);
        updateReader(binding, readerState, snap || bindsPort,
          !this.layout || Boolean(this.layout.carrier_formats));
      }
      for (const [id, parts] of this.railWorkcell?.deviceAccessParts || []) {
        if (useRailTransfer) {
          if (!this.workcellAccess?.has(id) && !this.workcellPeelers?.has(id) && !this.readers?.has(id)) {
            this.applyRailDeviceDoor(id, !snap && id === railSrcDev ? "open" : "settled", true);
          }
        } else if (!officialControlled.has(id)) {
          for (const part of parts) {
            part.open = false;
            if (snap) updateInspection(part, true);
          }
        }
      }
    }
    if (!hasWorldStage && this.railWorkcell) {
      const spec = this.railWorkcell.spec;
      const railArm = this.arms.get(this.railWorkcell.armId);
      const parkPort = state?.transfer?.target || state?.plate_location;
      const parkX = spec.station_stops[parkPort]?.carriage_x_m ?? spec.rail.default_park_x_m;
      if (!useRailTransfer || snap) {
        this.setRailCarriageX(parkX);
        if (railArm) poseArm(railArm, spec.arm_mount.transit_stow_joints, 0, RAIL_JAW_PARAMS);
      }
    } else {
      for (const [id, arm] of this.arms) {
        const home = state?.arm_home?.[id];
        if (home) poseArm(arm, home, 0, state.transfer?.mover === id ? state.transfer.trajectory : undefined);
      }
    }
    for (const [id, station] of this.flexStations) {
      station.setState(state?.panel_flex?.[id], { immediate: snap, stateIsStart: state?.event === "pipette_started" });
    }
    if (hasWorldStage) {
      this.applyWorldStagePlan(worldPlan, { immediate: snap, state });
    } else if (this.samplePlate) {
      const transfer = state?.transfer;
      if (this.layout.carrier_formats) {
        const parked = Object.entries(state?.carrier_locations || {})
          .filter(([, portId]) => !this.layout.ports[portId]?.native);
        this.setOtherPlates(Object.fromEntries(parked));
        const format = this.layout.carrier_formats[transfer?.carrier];
        if (format && format !== this.activeFormat) {
          this.lighting.unmark(this.samplePlate);
          this.model.remove(this.samplePlate);
          dispose(this.samplePlate);
          this.samplePlate = makeCarrier(this.carrierTemplates.get(format), this.standardPlate);
          this.model.add(this.samplePlate);
          this.lighting.mark(this.samplePlate, true);
          this.activeFormat = format;
        }
      } else {
        const { plate_size_m: size, plate_yaw_rad: yaw } = transfer?.trajectory ?? {};
        if (size?.some((value, index) => value !== this.samplePlate.userData.plateSizeM[index])) {
          this.lighting.unmark(this.samplePlate);
          this.model.remove(this.samplePlate);
          dispose(this.samplePlate);
          this.samplePlate = makeWorkcellPlate(this.standardPlate, size, yaw);
          this.model.add(this.samplePlate);
          this.lighting.mark(this.samplePlate, true);
        }
        this.samplePlate.rotation.y = yaw ?? 0;
      }
      this.routeLine.visible = !useRailTransfer && this.showRouteLine(transfer);
      if (useRailTransfer && !snap) {
        const spec = this.railWorkcell.spec;
        const armSpec = spec.arm_mount;
        const deckA = spec.deck_seats.deck_seat_a;
        const railArm = this.arms.get(this.railWorkcell.armId);
        const srcStop = spec.station_stops[transfer.source];
        const tgtStop = spec.station_stops[transfer.target];
        const shortTransfer = Math.abs(srcStop.carriage_x_m - tgtStop.carriage_x_m) < spec.animation.short_transfer_threshold_m;
        const midX = (srcStop.carriage_x_m + tgtStop.carriage_x_m) / 2;
        const srcX = shortTransfer ? midX : srcStop.carriage_x_m;
        const tgtX = shortTransfer ? midX : tgtStop.carriage_x_m;
        const srcIk = (shortTransfer && solveRailArmIk(
          srcStop.port_world_m, midX, srcStop.tool_dir_xz, spec, Math.sign(srcStop.ik_joints[2]),
        )) || srcStop.ik_joints;
        const tgtIk = (shortTransfer && solveRailArmIk(
          tgtStop.port_world_m, midX, tgtStop.tool_dir_xz, spec, Math.sign(tgtStop.ik_joints[2]),
        )) || tgtStop.ik_joints;
        const liftMax = armSpec.lift_range_m[1];
        const clear = armSpec.approach_clearance_m;
        const above = (ik, minLift = 0.24) => [Math.min(liftMax, Math.max(ik[0] + clear, minLift)), ik[1], ik[2], ik[3]];
        const stopRow = (stop) => stop.row || (stop.port_world_m[2] < spec.rail.axis_z_m ? "rear" : "front");
        const srcRow = stopRow(srcStop);
        const tgtRow = stopRow(tgtStop);
        const stowIk = armSpec.transit_stow_joints;
        const srcApproach = srcStop.approach_waypoints?.length ? srcStop.approach_waypoints : [above(srcIk, 0.24)];
        const tgtApproach = tgtStop.approach_waypoints?.length ? tgtStop.approach_waypoints : [above(tgtIk, 0.24)];
        const deckSrcIk = deckA.ik_by_side?.[srcRow] || deckA.ik_joints;
        const deckTgtIk = deckA.ik_by_side?.[tgtRow] || deckA.ik_joints;
        const deckSrcApproach = deckA.approach_by_side?.[srcRow]?.length
          ? deckA.approach_by_side[srcRow]
          : [above(deckSrcIk, 0.24)];
        const deckTgtApproach = deckA.approach_by_side?.[tgtRow]?.length
          ? deckA.approach_by_side[tgtRow]
          : [above(deckTgtIk, 0.24)];
        const srcDev = this.layout?.ports?.[transfer.source]?.device;
        const tgtDev = this.layout?.ports?.[transfer.target]?.device;
        this.setRailCarriageX(srcX);
        this.motion = {
          kind: "rail_transfer",
          shortTransfer,
          started: performance.now(),
          duration: shortTransfer ? spec.animation.short_transfer_playback_ms : spec.animation.playback_ms,
          arm: railArm,
          source: transfer.source,
          target: transfer.target,
          srcX,
          tgtX,
          srcIk,
          tgtIk,
          deckSrcIk,
          deckTgtIk,
          stowIk,
          srcEnterPath: [stowIk, ...srcApproach, srcIk],
          srcExitPath: [srcIk, ...srcApproach.slice().reverse(), stowIk],
          deckSrcEnterPath: [stowIk, ...deckSrcApproach, deckSrcIk],
          deckSrcExitPath: [deckSrcIk, ...deckSrcApproach.slice().reverse(), stowIk],
          deckTgtEnterPath: [stowIk, ...deckTgtApproach, deckTgtIk],
          deckTgtExitPath: [deckTgtIk, ...deckTgtApproach.slice().reverse(), stowIk],
          tgtEnterPath: [stowIk, ...tgtApproach, tgtIk],
          tgtExitPath: [tgtIk, ...tgtApproach.slice().reverse(), stowIk],
          srcDev: srcDev || null,
          tgtDev: tgtDev || null,
          srcDoorClosed: false,
          tgtDoorOpened: false,
          tgtDoorForcedOpen: false,
          tgtDoorSettled: false,
        };
      } else if (transfer && !useRailTransfer) {
        const { source, target, waypoints_m, trajectory, mover } = transfer;
        const arm = this.arms.get(mover);
        const armMotion = Boolean(arm && trajectory);
        const path = new CurvePath();
        if (!armMotion) {
          const points = (trajectory?.carry_path_m || [
            this.portPosition(this.layout.ports[source], this.layout, source),
            ...waypoints_m,
            this.portPosition(this.layout.ports[target], this.layout, target),
          ]).map((point) => new Vector3(...point));
          this.routeLine.geometry.dispose();
          this.routeLine.geometry = new BufferGeometry().setFromPoints(points);
          for (let index = 1; index < points.length; index++) {
            path.add(new LineCurve3(points[index - 1], points[index]));
          }
        }
        this.motion = {
          path, started: performance.now(), duration: snap ? 0 : armMotion ? ARM_PLAYBACK_MS : 800,
          arm, trajectory, source, target,
          transferReaders, readersSettled: false,
        };
      } else {
        this.motion = null;
      }
    }
    if (this.lighting.profile.dynamicShadows) this.lighting.invalidate();
    this.drawSoon();
  }

  updatePlate(now) {
    if (!this.samplePlate) return false;
    if (this.worldStageActive) {
      this.samplePlate.visible = false;
      return false;
    }
    if (this.fineOpsHooks?.size && !this.motion) {
      return false;
    }
    this.samplePlate.visible = Boolean(this.state?.plate_id)
      && (!this.layout.carrier_formats || this.showTransfer(this.state.transfer));
    if (this.motion?.kind === "rail_transfer") {
      return this.updateRailTransfer(now);
    }
    if (this.motion) {
      const { path, started, duration, arm, trajectory, source, target } = this.motion;
      const fraction = duration ? Math.max(0, Math.min(1, (now - started) / duration)) : 1;
      if (arm && trajectory) {
        const { frames, grasp_at, release_at, grip_height_m = .05, tool_heading_rad = 0,
          plate_tcp_offset_m = 0 } = trajectory;
        const index = Math.max(1, frames.findIndex((frame) => frame.t >= fraction));
        const a = frames[index - 1], b = frames[index];
        const blend = (fraction - a.t) / (b.t - a.t);
        const interpolate = (start, end) => start + (end - start) * blend;
        poseArm(arm, a.joints.map((value, i) => interpolate(value, b.joints[i])),
          interpolate(a.grip, b.grip), trajectory);
        if (fraction >= grasp_at && fraction < release_at) {
          arm.tcp.getWorldPosition(this.samplePlate.position);
          this.samplePlate.position.x += plate_tcp_offset_m * Math.cos(tool_heading_rad);
          this.samplePlate.position.y -= grip_height_m;
          this.samplePlate.position.z -= plate_tcp_offset_m * Math.sin(tool_heading_rad);
        } else {
          this.seatPlate(fraction < grasp_at ? source : target);
        }
      } else if (fraction >= 1) {
        this.seatPlate(this.state?.plate_location || target);
      } else {
        this.samplePlate.position.copy(path.getPoint(fraction));
      }
      if (fraction >= 1 && !this.motion.readersSettled && this.motion.transferReaders?.length) {
        this.motion.readersSettled = true;
        for (const id of this.motion.transferReaders) {
          const binding = this.readers.get(id);
          if (binding) {
            updateReader(binding, this.state?.readers?.[id], false,
              !this.layout || Boolean(this.layout.carrier_formats));
          }
        }
        this.drawSoon();
      }
      if (fraction < 1) this.drawSoon();
      const moved = this.motion.lastFraction !== fraction;
      this.motion.lastFraction = fraction;
      return moved;
    }
    this.seatPlate(this.state?.plate_location);
    return false;
  }

  setRailCarriageX(x) {
    if (!this.railWorkcell) return;
    const [minX, maxX] = this.railWorkcell.spec.rail.carriage_travel_x_m;
    const clamped = Math.max(minX, Math.min(maxX, x));
    this.railWorkcell.carriageRoot.position.x = clamped;
    this.railWorkcell.currentX = clamped;
    this.railWorkcell.carriageRoot.updateMatrixWorld(true);
  }

  applyRailDeviceDoor(deviceId, mode, immediate) {
    if (!deviceId) return;
    const state = this.state;
    const showNative = !this.layout || Boolean(this.layout.carrier_formats);
    const open = mode === "open";
    const reader = this.readers?.get(deviceId);
    if (reader) {
      const base = state?.readers?.[deviceId];
      const readerState = open
        ? { ...(base || {}), [reader.trayState]: true, tray_open: true }
        : (this.layout ? base : state);
      updateReader(reader, readerState, immediate, showNative);
    }
    const access = this.workcellAccess?.get(deviceId);
    if (access) {
      const atDevice = (port) => this.layout?.ports?.[port]?.device === deviceId;
      const inNest = Boolean(
        atDevice(state?.plate_location) || Object.values(state?.carrier_locations || {}).some(atDevice),
      );
      const legacyOpen = open || Boolean(inNest && state?.plate_devices?.[deviceId]?.state !== "running");
      applyWorkcellAccessState(access, state, {
        legacyOpen,
        snap: immediate,
        inTransfer: open,
        updatePart: updateInspection,
      });
    }
    const peeler = this.workcellPeelers?.get(deviceId);
    if (peeler?.shuttle) {
      peeler.shuttle.open = !open && state?.plate_devices?.[deviceId]?.state === "running";
      if (immediate) updateInspection(peeler.shuttle, true);
    }
    const railParts = this.railWorkcell?.deviceAccessParts?.get(deviceId);
    if (railParts?.length) {
      for (const part of railParts) {
        part.open = open;
        if (immediate) updateInspection(part, true);
      }
    }
    if (!immediate) this.drawSoon();
  }

  updateRailTransfer(now) {
    const m = this.motion;
    const rail = this.railWorkcell;
    if (!m || !rail) return false;
    const armSpec = rail.spec.arm_mount;
    const fraction = m.duration ? Math.max(0, Math.min(1, (now - m.started) / m.duration)) : 1;

    // Monotonic top-level door/tray triggers: immune to frame jumps (including 0 -> 1.0).
    const srcCloseAt = m.shortTransfer ? 0.44 : 0.16;
    const tgtOpenAt = m.shortTransfer ? 0.34 : 0.60;
    const tgtEntryAt = m.shortTransfer ? 0.44 : 0.84;
    if (fraction >= srcCloseAt && !m.srcDoorClosed && m.srcDev && m.srcDev !== m.tgtDev) {
      m.srcDoorClosed = true;
      this.applyRailDeviceDoor(m.srcDev, "settled", false);
    }
    if (fraction >= tgtEntryAt && fraction < 1 && !m.tgtDoorForcedOpen && m.tgtDev) {
      m.tgtDoorOpened = true;
      m.tgtDoorForcedOpen = true;
      this.applyRailDeviceDoor(m.tgtDev, "open", true);
    } else if (fraction >= tgtOpenAt && fraction < 1 && !m.tgtDoorOpened && m.tgtDev) {
      m.tgtDoorOpened = true;
      this.applyRailDeviceDoor(m.tgtDev, "open", false);
    }

    let carriageX = m.tgtX;
    let joints = m.stowIk;
    let grip = 0;
    let plateMode = "target";

    if (m.shortTransfer) {
      carriageX = m.srcX;
      if (fraction < 0.18) {
        joints = evalJointPath(m.srcEnterPath, fraction / 0.18);
        grip = 0;
        plateMode = "source";
      } else if (fraction < 0.24) {
        joints = m.srcIk;
        grip = smoothstep((fraction - 0.18) / 0.06);
        plateMode = "source";
      } else if (fraction < 0.44) {
        joints = evalJointPath(m.srcExitPath, (fraction - 0.24) / 0.20);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.64) {
        joints = evalJointPath(m.tgtEnterPath, (fraction - 0.44) / 0.20);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.70) {
        joints = m.tgtIk;
        grip = 1 - smoothstep((fraction - 0.64) / 0.06);
        plateMode = "target";
      } else {
        joints = evalJointPath(m.tgtExitPath, (fraction - 0.70) / 0.30);
        grip = 0;
        plateMode = "target";
      }
    } else if (fraction < 0.30) {
      // Phase 1 (0.00 -> 0.30): approach src via waypoints, close jaws, retract to stow, approach deck_a (srcRow), open, retract to stow.
      carriageX = m.srcX;
      if (fraction < 0.08) {
        joints = evalJointPath(m.srcEnterPath, fraction / 0.08);
        grip = 0;
        plateMode = "source";
      } else if (fraction < 0.10) {
        joints = m.srcIk;
        grip = smoothstep((fraction - 0.08) / 0.02);
        plateMode = "source";
      } else if (fraction < 0.16) {
        joints = evalJointPath(m.srcExitPath, (fraction - 0.10) / 0.06);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.22) {
        joints = evalJointPath(m.deckSrcEnterPath, (fraction - 0.16) / 0.06);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.24) {
        joints = m.deckSrcIk;
        grip = 1 - smoothstep((fraction - 0.22) / 0.02);
        plateMode = "deck_a";
      } else {
        joints = evalJointPath(m.deckSrcExitPath, (fraction - 0.24) / 0.06);
        grip = 0;
        plateMode = "deck_a";
      }
    } else if (fraction < 0.70) {
      // Phase 2 (0.30 -> 0.70): plate rides seated on deck_seat_a while carriage slides along the central rail.
      const u = (fraction - 0.30) / 0.40;
      carriageX = m.srcX + (m.tgtX - m.srcX) * smoothstep(u);
      joints = m.stowIk;
      grip = 0;
      plateMode = "deck_a";
    } else {
      // Phase 3 (0.70 -> 1.00): approach deck_a (tgtRow), close jaws, retract to stow, approach tgt via waypoints, open, retract to stow.
      carriageX = m.tgtX;
      if (fraction < 0.76) {
        joints = evalJointPath(m.deckTgtEnterPath, (fraction - 0.70) / 0.06);
        grip = 0;
        plateMode = "deck_a";
      } else if (fraction < 0.78) {
        joints = m.deckTgtIk;
        grip = smoothstep((fraction - 0.76) / 0.02);
        plateMode = "deck_a";
      } else if (fraction < 0.84) {
        joints = evalJointPath(m.deckTgtExitPath, (fraction - 0.78) / 0.06);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.90) {
        joints = evalJointPath(m.tgtEnterPath, (fraction - 0.84) / 0.06);
        grip = 1;
        plateMode = "tcp";
      } else if (fraction < 0.92) {
        joints = m.tgtIk;
        grip = 1 - smoothstep((fraction - 0.90) / 0.02);
        plateMode = "target";
      } else {
        joints = evalJointPath(m.tgtExitPath, (fraction - 0.92) / 0.08);
        grip = 0;
        plateMode = "target";
      }
    }

    this.setRailCarriageX(carriageX);
    poseArm(m.arm, joints, grip, RAIL_JAW_PARAMS);
    m.arm.model.updateMatrixWorld(true);

    if (plateMode === "source") {
      this.seatPlate(m.source);
    } else if (plateMode === "deck_a") {
      this.samplePlate.rotation.set(0, 0, 0);
      rail.seatAPlateAnchor.getWorldPosition(this.samplePlate.position);
    } else if (plateMode === "tcp") {
      const toolAngle = joints[1] + joints[2] + joints[3];
      this.samplePlate.rotation.set(0, toolAngle, 0);
      m.arm.tcp.getWorldPosition(this.samplePlate.position);
      this.samplePlate.position.x -= armSpec.tcp_offset_m * Math.cos(toolAngle);
      this.samplePlate.position.y -= armSpec.grip_height_m;
      this.samplePlate.position.z += armSpec.tcp_offset_m * Math.sin(toolAngle);
    } else {
      this.seatPlate(m.target);
    }

    if (fraction >= 1) {
      if (!m.srcDoorClosed && m.srcDev) {
        m.srcDoorClosed = true;
        this.applyRailDeviceDoor(m.srcDev, "settled", false);
      }
      if (!m.tgtDoorSettled && m.tgtDev) {
        m.tgtDoorSettled = true;
        this.applyRailDeviceDoor(m.tgtDev, "settled", false);
      }
    }
    if (fraction < 1) this.drawSoon();
    const moved = m.lastFraction !== fraction;
    m.lastFraction = fraction;
    return moved;
  }

  portPosition(port, layout = this.layout, portId = null) {
    const resolvedId = portId ?? Object.entries(layout?.ports || {}).find(([, candidate]) => candidate === port)?.[0];
    const override = resolvedId ? portOverrideFor(layout?.id, resolvedId) : null;
    if (override?.position_m) return override.position_m;
    const device = port.device && layout?.devices?.[port.device];
    if (!device) return port.position_m;
    const shown = placementFor(layout.id, port.device, device);
    const [bx, by, bz] = device.position_m;
    const [sx, sy, sz] = shown.position_m;
    const deltaYaw = shown.yaw_rad - (device.yaw_rad ?? 0);
    if (bx === sx && by === sy && bz === sz && deltaYaw === 0) return port.position_m;
    const dx = port.position_m[0] - bx;
    const dy = port.position_m[1] - by;
    const dz = port.position_m[2] - bz;
    if (deltaYaw === 0) return [sx + dx, sy + dy, sz + dz];
    const cos = Math.cos(deltaYaw);
    const sin = Math.sin(deltaYaw);
    return [sx + dx * cos + dz * sin, sy + dy, sz - dx * sin + dz * cos];
  }

  seatPlate(portId) {
    const port = this.layout.ports[portId];
    if (!port) return;
    if (this.railWorkcell) {
      this.samplePlate.rotation.set(0, portYawFor(this.layout?.id, portId), 0);
    }
    const mount = this.readers.get(port.device)?.plate
      || this.workcellPeelers.get(port.device)?.seat
      || this.railWorkcell?.portMounts?.get(portId);
    if (mount) {
      mount.parent?.updateMatrixWorld(true);
      mount.getWorldPosition(this.samplePlate.position);
    } else {
      this.samplePlate.position.fromArray(this.portPosition(port, this.layout, portId));
    }
  }

  // Plates other than the one the current step moves (multi-plate replays): parked at their ports.
  setOtherPlates(locations = {}) {
    if (!this.layout || !this.model) return;
    this.otherPlateLocations = { ...locations };
    this.otherPlates ??= new Map();
    for (const [id, mesh] of this.otherPlates) {
      if (id in locations) continue;
      this.lighting.unmark(mesh);
      this.model.remove(mesh);
      dispose(mesh);
      this.otherPlates.delete(id);
    }
    for (const [id, portId] of Object.entries(locations)) {
      let mesh = this.otherPlates.get(id);
      if (!mesh) {
        mesh = makeCarrier(this.carrierTemplates?.get(this.layout.carrier_formats?.[id]), this.standardPlate);
        this.model.add(mesh);
        this.lighting.mark(mesh, true);
        this.otherPlates.set(id, mesh);
      }
      const port = this.layout.ports[portId];
      mesh.visible = Boolean(port) && this.portInView(portId);
      if (!port) continue;
      const mount = this.readers.get(port.device)?.plate
        || this.workcellPeelers.get(port.device)?.seat
        || this.railWorkcell?.portMounts?.get(portId);
      if (mount) {
        mount.parent?.updateMatrixWorld(true);
        mount.getWorldPosition(mesh.position);
      } else {
        mesh.position.fromArray(this.portPosition(port, this.layout, portId));
      }
      mesh.rotation.x = port.fixture === "tilt" ? this.cradle.rotation.x : 0;
      if (this.railWorkcell) {
        mesh.rotation.y = portYawFor(this.layout?.id, portId);
      }
    }
    this.lighting.invalidate();
    this.drawSoon();
  }

  // Orbit, pan and cursor zoom change the camera position or the orbit target.
  isDefaultView() {
    const frame = this.defaultFrame;
    return !this.focusedDevice && (!frame || (this.camera.position.distanceToSquared(frame.position) < 1e-18
      && this.controls.target.distanceToSquared(frame.target) < 1e-18 && this.camera.zoom === frame.zoom));
  }

  resetView() {
    if (!this.model) return;
    this.focusedDevice = null;
    this.updateWorkcellVisibility();
    if (this.overview?.defaultCamera) {
      const { frame_bounds_m: fb, frame_regions_m: regions, direction: dir, fit_margin: margin } = this.overview.defaultCamera;
      const frameBounds = new Box3(new Vector3(fb[0], fb[1], fb[2]), new Vector3(fb[3], fb[4], fb[5]));
      const frameRegions = regions?.length ? regions.map(([x0, y0, z0, x1, y1, z1]) =>
        new Box3(new Vector3(x0, y0, z0), new Vector3(x1, y1, z1))) : undefined;
      const target = frameBounds.getCenter(new Vector3());
      this.controls.target.copy(target);
      this.fit(frameBounds, target, new Vector3(...dir), margin, frameRegions);
      if (this.viewScale) {
        this.camera.position.sub(target).multiplyScalar(this.viewScale).add(target);
      }
      this.controls.minDistance = MIN_ZOOM_M;
      this.controls.maxDistance = Math.max(this.size * 6, this.camera.position.distanceTo(target));
      this.finishDefaultView();
      return;
    }
    this.controls.target.copy(this.center);
    const direction = this.fitDirection ? new Vector3(...this.fitDirection)
      : this.overview ? new Vector3(-.025, 2.25, 1.55)
      : this.railWorkcell ? new Vector3(.08, .92, 1.18)
      : this.layout ? new Vector3(.12, .5, 1.10) : new Vector3(1.2, .96, 2.16);
    const margin = this.fitMargin ?? (this.overview ? .96 : this.railWorkcell ? .95 : this.layout ? .92 : .58);
    this.fit(this.bounds, this.center, direction, margin);
    if (this.viewScale) {
      this.camera.position.sub(this.center).multiplyScalar(this.viewScale).add(this.center);
    }
    this.controls.minDistance = MIN_ZOOM_M;
    this.controls.maxDistance = Math.max(this.size * 6, this.camera.position.distanceTo(this.center));
    this.camera.far = Math.max(this.overview ? 250 : 20, this.controls.maxDistance + this.size);
    this.camera.updateProjectionMatrix();
    this.finishDefaultView();
  }

  finishDefaultView() {
    this.controls.update();
    this.defaultFrame = { position: this.camera.position.clone(), target: this.controls.target.clone(), zoom: this.camera.zoom };
    this.drawSoon();
  }

  updateCameraNear() {
    const distance = this.camera.position.distanceTo(this.controls.target);
    const maxNear = this.overview ? NEAR_OVERVIEW_M : NEAR_DEFAULT_M;
    const near = Math.min(maxNear, Math.max(NEAR_MIN_M, distance * NEAR_DISTANCE_RATIO));
    if (Math.abs(near - this.camera.near) <= 1e-6) return;
    this.camera.near = near;
    this.camera.updateProjectionMatrix();
  }

  // Place the camera along `direction` from `center` at the distance where the box's corners fill
  // `margin` of the viewport (NDC) on the tighter axis. Projection is close to 1 / distance, so a few
  // rescaling passes converge.
  fit(bounds, center, direction, margin, regions = [bounds]) {
    if (!bounds || bounds.isEmpty()) return;
    const unit = direction.clone().normalize();
    const corners = regions.flatMap(({ min, max }) => [0, 1, 2, 3, 4, 5, 6, 7].map((i) => new Vector3(
      i & 1 ? max.x : min.x, i & 2 ? max.y : min.y, i & 4 ? max.z : min.z)));
    const free = this.freeArea();
    let distance = Math.max(this.size, .1) * 2;
    for (let pass = 0; pass < 6; pass++) {
      this.camera.position.copy(center).addScaledVector(unit, distance);
      this.camera.lookAt(center);
      this.camera.updateMatrixWorld();
      let worst = 0;
      for (const corner of corners) {
        const point = corner.clone().project(this.camera);
        worst = Math.max(worst, Math.abs(point.x - free.cx) / free.hx, Math.abs(point.y - free.cy) / free.hy);
      }
      distance *= worst / margin;
    }
    this.camera.position.copy(center).addScaledVector(unit, distance);
  }

  focusDevice(id) {
    const model = this.workcellModels?.get(id);
    if (!model) return;
    this.focusedDevice = id;
    this.updateWorkcellVisibility();
    const bounds = new Box3().setFromObject(model);
    const motion = this.readers.get(id);
    if (id === "panta" && motion?.tray) {
      const { tray, closed, travel } = motion;
      const extension = tray.position.distanceTo(closed);
      bounds.max.z += Math.max(0, travel.z - extension);
      for (const [port, stand] of this.stands) {
        if (this.layout.ports[port].near === id) bounds.union(new Box3().setFromObject(stand));
      }
    }
    const center = bounds.getCenter(new Vector3());
    const size = Math.max(...bounds.getSize(new Vector3()).toArray());
    const padding = size * Math.max(1, 1.08 / this.freeArea().aspect);
    this.controls.target.copy(center);
    const direction = id === "panta" ? new Vector3(.32, .93, 1.35) : new Vector3(.45, .64, 1.93);
    this.camera.position.copy(center).addScaledVector(direction, padding);
    this.controls.minDistance = MIN_ZOOM_M;
    this.controls.maxDistance = Math.max(size * 5, 2 * padding);
    this.controls.update();
    this.drawSoon();
  }

  portInView(id) {
    const port = this.layout?.ports[id];
    return !this.focusedDevice || port?.device === this.focusedDevice || port?.near === this.focusedDevice;
  }

  showTransfer(transfer) {
    return Boolean(transfer) && (this.portInView(transfer.source) || this.portInView(transfer.target));
  }

  showRouteLine(transfer) {
    return this.showTransfer(transfer) && !(transfer.trajectory && this.arms.has(transfer.mover));
  }

  updateWorkcellVisibility() {
    for (const [id, device] of this.workcellModels || []) device.visible = !this.focusedDevice || id === this.focusedDevice;
    for (const shadow of this.contactShadows?.children || []) {
      shadow.visible = !this.focusedDevice || shadow.name === this.focusedDevice;
    }
    for (const [port, stand] of this.stands || []) stand.visible = this.portInView(port);
    for (const [carrier, mesh] of this.otherPlates || []) {
      mesh.visible = this.portInView(this.state?.carrier_locations?.[carrier]);
    }
    for (const entry of this.worldStageMeshes?.values() || []) {
      entry.mesh.visible = this.portInView(entry.portId);
    }
    if (this.routeLine) this.routeLine.visible = !this.worldStageActive && this.showRouteLine(this.state?.transfer);
    this.lighting.invalidate();
  }

  // A recorded run can hold the same pose for seconds between commands.
  setPlaybackActive(playing) {
    if (this.playbackActive === playing) return;
    this.playbackActive = playing;
    if (this.model) this.drawSoon();
  }

  drawSoon() {
    if (this.disposed || this.frame) return;
    this.frame = requestAnimationFrame((now) => {
      this.frame = null;
      if (this.continuous) {
        if (this.loopCanvasVisible === false) return; // unknown until the observer reports: keep playing
        // A playing loop keeps requesting frames but renders at most 30 per second.
        this.drawSoon();
        if (now - this.lastLoopFrame < 1000 / 30 - 2) return;
        this.lastLoopFrame = now;
      }
      let moved = false;
      if (this.assembly?.kind === "stages") {
        if (this.assembly.advanceStages(updateInspection)) {
          moved = true;
          this.drawSoon();
        }
      } else {
        for (const part of this.inspection) {
          if (inspectionWaits(part, this.inspection)) this.drawSoon();
          else {
            const position = part.open ? part.openPosition : part.position;
            const quaternion = part.open ? part.openQuaternion : part.quaternion;
            moved ||= !part.node.position.equals(position) || !part.node.quaternion.equals(quaternion);
            if (updateInspection(part, false)) this.drawSoon();
          }
        }
        if (this.updateInspectionOrbit(now)) moved = true;
        if (this.assembly) {
          const seconds = this.playbackSeconds();
          this.assembly.evaluate(seconds);
          if (this.onClipFrame) {
            if (this.continuous && seconds >= this.assembly.period) this.setPlaybackTime(seconds);
            this.onClipFrame(seconds, this.continuous, this.assembly.period);
          }
        }
      }
      const isPartAtTarget = (part) => {
        const position = part.open ? part.openPosition : part.position;
        const quaternion = part.open ? part.openQuaternion : part.quaternion;
        return part.node.position.equals(position) && part.node.quaternion.equals(quaternion);
      };
      const animateWorkcellPart = (part) => {
        moved ||= !isPartAtTarget(part);
        if (updateInspection(part, false)) this.drawSoon();
      };
      if (this.standaloneOfficialOps?.extraGroups?.length || this.standaloneOfficialOps?.extraParts?.length) {
        const step = stepStandaloneOfficialOps(this.standaloneOfficialOps, {
          settled: settledInspection,
          isAtTarget: isPartAtTarget,
          updatePart: updateInspection,
        });
        moved ||= step.moved;
        if (step.needsDraw) this.drawSoon();
      }
      for (const access of this.workcellAccess.values()) {
        const step = stepWorkcellAccess(access, {
          settled: settledInspection,
          isAtTarget: isPartAtTarget,
          updatePart: updateInspection,
        });
        moved ||= step.moved;
        if (step.needsDraw) this.drawSoon();
      }
      for (const { shuttle } of this.workcellPeelers.values()) {
        animateWorkcellPart(shuttle);
      }
      for (const parts of this.railWorkcell?.deviceAccessParts?.values() || []) {
        for (const part of parts) {
          if (this.railWorkcell.deviceAccessReused?.has(part)) continue;
          animateWorkcellPart(part);
        }
      }
      if (this.railWorkcell?.portMounts?.size && this.otherPlates?.size && this.otherPlateLocations) {
        for (const [plateId, mesh] of this.otherPlates) {
          const portId = this.otherPlateLocations[plateId];
          const railMount = portId && this.railWorkcell.portMounts.get(portId);
          if (railMount) {
            railMount.parent?.updateMatrixWorld(true);
            railMount.getWorldPosition(mesh.position);
          }
        }
      }
      for (const reader of this.readers.values()) {
        if (advanceReader(reader, () => this.drawSoon())) moved = true;
      }
      if (this.cradle && this.cradle.rotation.x !== this.cradleAngle) {
        moved = true;
        const delta = this.cradleAngle - this.cradle.rotation.x;
        this.cradle.rotation.x = Math.abs(delta) < .001 ? this.cradleAngle : this.cradle.rotation.x + delta * .22;
        const plate = this.otherPlates?.get("rai_plate");
        if (plate && this.layout.ports[this.state?.carrier_locations?.rai_plate]?.fixture === "tilt") {
          plate.rotation.x = this.cradle.rotation.x;
        }
        if (this.cradle.rotation.x !== this.cradleAngle) this.drawSoon();
      }
      for (const station of this.flexStations.values()) {
        if (station.update(now)) {
          moved = true;
          this.drawSoon();
        }
      }
      let fineOpsMoved = false;
      if (this.fineOpsHooks?.size) {
        for (const hook of this.fineOpsHooks.values()) {
          if (hook.update?.(now)) {
            fineOpsMoved = true;
            this.drawSoon();
          }
        }
      }
      const plateMoved = this.updatePlate(now);
      if ((moved || plateMoved || fineOpsMoved) && this.lighting.profile.dynamicShadows) this.lighting.invalidate();
      if (this.adaptive && this.model && this.lighting.mode !== "baseline") {
        this.adaptive.render(Boolean(this.continuous || this.frame || this.playbackActive));
      } else {
        this.renderer.render(this.scene, this.camera);
      }
      this.overviewFrame?.(this.overview);
    });
  }

  setFineOpsHook(hook, { deviceId = "default" } = {}) {
    this.fineOpsHooks ??= new Map();
    const key = String(deviceId || "default");
    const previous = this.fineOpsHooks.get(key);
    if (previous && previous !== hook) previous.onDetach?.();
    if (hook) this.fineOpsHooks.set(key, hook);
    else this.fineOpsHooks.delete(key);
    if (this.lighting?.profile?.dynamicShadows) this.lighting.invalidate();
    this.drawSoon();
    return hook || null;
  }

  clearFineOpsHook(deviceId = null) {
    if (!this.fineOpsHooks?.size) return;
    if (deviceId == null) {
      for (const hook of this.fineOpsHooks.values()) hook.onDetach?.();
      this.fineOpsHooks.clear();
    } else {
      const key = String(deviceId);
      const existing = this.fineOpsHooks.get(key);
      if (existing) {
        existing.onDetach?.();
        this.fineOpsHooks.delete(key);
      }
    }
    if (this.lighting?.profile?.dynamicShadows) this.lighting.invalidate();
    this.drawSoon();
  }

  getFineOpsRig(deviceId = null, options = {}) {
    let resolvedId = deviceId;
    if (!resolvedId && options.armAsset && this.layout?.devices) {
      for (const [id, device] of Object.entries(this.layout.devices)) {
        if (device?.asset === options.armAsset && this.arms?.has(id)) {
          resolvedId = id;
          break;
        }
      }
    }
    if (!resolvedId && this.arms?.size) {
      resolvedId = this.arms.keys().next().value;
    }
    const arm = resolvedId ? this.arms?.get(resolvedId) || null : null;
    const deviceModel = resolvedId ? this.workcellModels?.get(resolvedId) || arm?.model || null : null;
    const payloadNode = options.payloadNode ?? this.samplePlate ?? null;
    const payloadBaseSizeM = options.payloadBaseSizeM
      ?? payloadNode?.userData?.plateSizeM
      ?? null;
    const findNamed = (name) => (name && this.model?.getObjectByName?.(name))
      || (name && deviceModel?.getObjectByName?.(name))
      || null;
    const portPos = (portId) => {
      if (!portId || !this.layout?.ports?.[portId]) return null;
      return this.portPosition(this.layout.ports[portId]);
    };
    const deviceSpec = resolvedId ? this.layout?.devices?.[resolvedId] || null : null;
    const devicePlacement = deviceSpec && this.layout?.id
      ? placementFor(this.layout.id, resolvedId, deviceSpec)
      : deviceSpec;
    return {
      deviceId: resolvedId || "default",
      arm,
      joints: arm?.joints || null,
      fingers: arm?.fingers || null,
      fingerRestY: arm?.fingerRestY || null,
      tcp: arm?.tcp || null,
      retarget: options.retarget ?? arm?.retarget ?? null,
      model: deviceModel,
      railNode: options.railNode ?? arm?.railNode ?? deviceModel ?? null,
      payloadNode,
      payloadBaseSizeM,
      camera: options.camera ?? this.camera ?? null,
      controls: options.controls ?? this.controls ?? null,
      baseM: options.baseM ?? devicePlacement?.position_m ?? null,
      baseYawRad: options.baseYawRad ?? devicePlacement?.yaw_rad ?? 0,
      lidNode: options.lidNode ?? findNamed(options.lidNodeName || "fine_ops_lid"),
      plateLidNode: options.plateLidNode ?? findNamed(options.plateLidNodeName || "plate_lid"),
      parkLidNode: options.parkLidNode ?? findNamed(options.parkLidNodeName || "lid_park_lid"),
      heldLidNode: options.heldLidNode ?? findNamed(options.heldLidNodeName || "held_lid"),
      plateTopPosition: options.plateTopPosition ?? portPos(options.platePort) ?? null,
      lidParkPosition: options.lidParkPosition ?? portPos(options.lidParkPort || "lid_park") ?? null,
    };
  }

  getCameraRig() {
    const hasBounds = Boolean(this.bounds && typeof this.bounds.isEmpty === "function" && !this.bounds.isEmpty());
    return {
      camera: this.camera || null,
      controls: this.controls || null,
      sceneBounds: hasBounds
        ? {
          min: [this.bounds.min.x, this.bounds.min.y, this.bounds.min.z],
          max: [this.bounds.max.x, this.bounds.max.y, this.bounds.max.z],
        }
        : null,
    };
  }

  flexPlaybackMs() {
    return Math.max(0, ...[...this.flexStations.values()].map((station) => station.playbackMs()));
  }
}
