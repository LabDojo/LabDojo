// L5 Full-Hall 3D Studio Stage for site/replays.html (Tab 5, Campaign B siRNA-LNP Recorded Replay).
// Assembles the complete Blender-built 4-zone industrial hall with StageLighting soft studio shadows,
// 252 legged maglev track base tiles + stators, 13 legged island workbenches, east manual table,
// 6 rails, shared articulated arms and 23 assembled instrument close-ups.
// Recorded events drive the presentation. Interpolated motion and idle movers
// are visual guides, not recorded joint trajectories.
// Pure ES module without host-specific meta URLs for Node ESM parity.

import {
  Box3,
  BoxGeometry,
  Color,
  Float32BufferAttribute,
  Group,
  Matrix4,
  Mesh,
  MeshStandardMaterial,
  PerspectiveCamera,
  Quaternion,
  Scene,
  SRGBColorSpace,
  Vector3,
  WebGLRenderer,
} from "three";
import { OrbitControls } from "./vendor/three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "./vendor/three/examples/jsm/loaders/GLTFLoader.js";
import { MeshoptDecoder } from "./vendor/meshoptimizer/meshopt_decoder.module.js";
import { buildInstancedModularRails, MODULAR_RAIL_PARTS } from "./l5_modular_rail.js";
import {
  buildMaglevSystem,
  buildTileCoordinateMap,
  DEFAULT_BG_MOVER_CARRIER_TYPES,
  L5_SEAT_H_M,
  L5_STATOR_TOP_Y_M,
  MAGLEV_CARRIER_MODELS,
  MAGLEV_CARRIER_TYPES,
  MAGLEV_HOVER_GAP_M,
  mergeSceneToSingleVertexColorGeometry,
  normalizeMaglevCarrierType,
  planOrthogonalIslandTiles,
  resolveCollisionFreeBgPositions,
  resolveMaglevCarrierTypeForId,
  resolveMaglevCarrierTypeForStep,
  sampleTileSequence,
  selectSafeCompanionSeat,
} from "./l5_maglev.js";
import { assemblePf400Variant, pf400VariantForKey } from "./pf400_parts.js";
import { makeSbs96Plate, SBS96_SIZE_M } from "./sbs96_plate.js";
import { evaluateMechanicalState } from "./mechanical_replay.js";
import { StageLighting } from "./workcell_lighting.js";
import { createAdaptiveRender } from "./adaptive_render.js";

const GRIPPER_ZERO_GAP_M = 0.116;
const PF400_GRIP_HEIGHT_M = 0.0213;
const PF400_LANDSCAPE_OPEN_M = 0.11946;
const PF400_LANDSCAPE_CLOSED_M = 0.0856;
const PF400_PORTRAIT_OPEN_M = 0.138;
const PF400_PORTRAIT_CLOSED_M = 0.128;

const STATION_DUMMY_PLATE_EXACT_NAMES = Object.freeze({
  absorbance_reader: Object.freeze(["bmg_clariostarplus__microplate"]),
  agilent_5400: Object.freeze(["agilent_5400__sample_plate"]),
  bd_facsariaiii: Object.freeze(["LoaderPlate"]),
  cell_imager: Object.freeze(["InspectionPlate"]),
  centrifuge: Object.freeze(["C5910InspectionPlate"]),
  kingfisher_flex: Object.freeze(["SamplePlate"]),
  liconic_stx44_dfsa: Object.freeze(["liconic_stx44_dfsa__sample_plate"]),
  mermade_192e: Object.freeze(["mermade_192e__column_plate_1"]),
  plate_incubator: Object.freeze(["C170iInspectionPlate"]),
  plate_peeler: Object.freeze(["InspectionPlate", "PreviewLabware"]),
  plate_sealer: Object.freeze(["ahs__sample_frame"]),
  plate_shaker: Object.freeze(["InspectionPlate"]),
  rgb_imager: Object.freeze(["InspectionPlate"]),
  vacuum_concentrator: Object.freeze([
    "genevac_mivac2__plate_0",
    "genevac_mivac2__plate_1",
    "genevac_mivac2__plate_2",
    "genevac_mivac2__plate_3",
    "genevac_mivac2__plate_4",
    "genevac_mivac2__plate_5",
  ]),
  wyatt_dynapro_pr3: Object.freeze(["SamplePlate"]),
});

function normalizeAngleRad(angle) {
  let a = Number(angle || 0);
  while (a > Math.PI) a -= Math.PI * 2;
  while (a <= -Math.PI) a += Math.PI * 2;
  return a;
}

function collectStationDummyNodes(assetId, inst) {
  if (!inst) return [];
  const exact = new Set(STATION_DUMMY_PLATE_EXACT_NAMES[assetId] || []);
  const nodes = [];
  const seen = new Set();
  inst.traverse((obj) => {
    const nm = obj?.name || "";
    if (!nm || seen.has(obj)) return;
    const isSealerExtra = assetId === "plate_sealer" && nm.startsWith("ahs__external_plate__");
    if (exact.has(nm) || isSealerExtra) {
      seen.add(obj);
      nodes.push(obj);
    }
  });
  return nodes;
}
const RAIL_TOP_Y_M = 0.110;
const CARRIAGE_TOP_Y_M = 0.150;
const DECK_MOUNT_Y_M = 0.151;
const DECK_SCALE_Z = 0.70;
const CARRIAGE_DECK_Y_M = 0.181;
const ARM_MOUNT_Y_M = 0.181;
const CARRIAGE_SEAT_H_M = 0.205;
const DECK_SEAT_DATUM_OFFSET_Y_M = 0.024;
const BENCH_TOP_Y_M = 0.175;
const INTRA_ISLAND_TRANSIT_THRESHOLD_M = 0.08;
const DECK_SEAT_IDS = Object.freeze(["deck_seat_0", "deck_seat_1", "deck_seat_2", "deck_seat_3"]);
const DUAL_ARM_DECK_SEAT_IDS = Object.freeze([
  "deck_seat_0",
  "deck_seat_1",
  "deck_seat_2",
  "deck_seat_3",
  "deck_seat_4",
  "deck_seat_5",
]);
export const DUAL_ARM_INTERLOCK_MODES = Object.freeze(["pf400_active", "xarm6_active"]);
const XARM6_JOINT_NAMES = Object.freeze([
  "xarm6__j1",
  "xarm6__j2",
  "xarm6__j3",
  "xarm6__j4",
  "xarm6__j5",
  "xarm6__j6",
]);
const DEFAULT_DUAL_ARM_ISLANDS = Object.freeze(["A1", "A2", "C1", "C2"]);
const DEFAULT_DUAL_ARM_INTERLOCKS = Object.freeze({
  pf400_active: Object.freeze({
    state: "State A",
    xarm6_yaw_deg: 0.0,
    xarm6_joints_deg: Object.freeze({ xarm6__j2: -6.0, xarm6__j3: 12.0 }),
    pf400_high_stow_pose: null,
  }),
  xarm6_active: Object.freeze({
    state: "State B",
    xarm6_yaw_deg: 171.0,
    xarm6_joints_deg: Object.freeze({ xarm6__j2: 8.0, xarm6__j3: 28.0, xarm6__j5: -8.0 }),
    pf400_high_stow_pose: Object.freeze({ z: 0.96, j1: 1.05, j2: -2.1, j3: 1.05 }),
  }),
});

// Opentrons Flex process keyframes aligned directly over Slot D3 wells (centered at cx=+0.130, gy=-0.1924)
// and smoothly starting/ending at the exact access.open park pose (cx=0, gy=+0.160, cz=0) with zero jump.
const FLEX_D3_PROCESS_MOTIONS = Object.freeze([
  Object.freeze({
    node: "flex__gantry_y",
    channel: "translate",
    axis: Object.freeze([0, 1, 0]),
    keyframes: Object.freeze([
      [0.16, 0.0],
      [-0.214, 0.2],
      [-0.214, 0.42],
      [-0.171, 0.58],
      [-0.171, 0.8],
      [0.16, 1.0],
    ]),
  }),
  Object.freeze({
    node: "flex__carriage_x",
    channel: "translate",
    axis: Object.freeze([1, 0, 0]),
    keyframes: Object.freeze([
      [0.0, 0.0],
      [0.108, 0.2],
      [0.108, 0.42],
      [0.152, 0.58],
      [0.152, 0.8],
      [0.0, 1.0],
    ]),
  }),
  Object.freeze({
    node: "flex__carriage_z",
    channel: "translate",
    axis: Object.freeze([0, 0, 1]),
    keyframes: Object.freeze([
      [0.0, 0.0],
      [0.0, 0.22],
      [-0.074, 0.34],
      [0.0, 0.48],
      [0.0, 0.58],
      [-0.074, 0.7],
      [0.0, 0.84],
      [0.0, 1.0],
    ]),
  }),
]);
const BENCH_STAGING_PADS = Object.freeze({
  A2: Object.freeze([-0.72, BENCH_TOP_Y_M, -1.84]),
  B1: Object.freeze([2.86, BENCH_TOP_Y_M, -1.26]),
  C2: Object.freeze([-0.72, BENCH_TOP_Y_M, 1.26]),
  D1: Object.freeze([2.86, BENCH_TOP_Y_M, 1.26]),
  C2_QUARANTINE: Object.freeze([-0.46, BENCH_TOP_Y_M, 1.26]),
});

export const CARRIER_ROUTE_COLORS = Object.freeze({
  P1: 0x426bc0,
  P2: 0x148574,
  P3: 0x2a9d8f,
  P4: 0xd9822b,
  P5: 0x7c5cbf,
  P6: 0xb84a62,
  P7: 0x2f855a,
  P8: 0xc05621,
  "oligo-plate-01": 0x426bc0,
  "sirna-backup-plate-01": 0x2a9d8f,
  "lnp-batch-01": 0xd9822b,
  "lnp-batch-02": 0xd9822b,
  "dls-plate-01": 0xd9822b,
  "cell-plate-d1": 0x2a9d8f,
  "rna-plate-d1": 0x426bc0,
  "qpcr-plate-01": 0x426bc0,
  quarantined: 0xd14343,
});

// Solved PF400 Z750 pick/place keyframes for D1_rack bench staging pad [2.86, 0.175, 1.26] at rail_u=0.5.
const OPTICS_D1_RACK_PICK_PLACE = Object.freeze({
  rail_u: 0.5,
  row: "R",
  keyframes: Object.freeze([
    Object.freeze({ phase: "stow", rail_u: 0.5, z: 0.35, j1: 0.0, j2: 0.0, j3: 0.0, gripper: 0.11946 }),
    Object.freeze({ phase: "approach", rail_u: 0.5, z: 0.085, j1: 0.67544, j2: 1.47827, j3: -0.58292, gripper: 0.11946 }),
    Object.freeze({ phase: "grasp", rail_u: 0.5, z: 0.0, j1: 0.67544, j2: 1.47827, j3: -0.58292, gripper: 0.0856 }),
    Object.freeze({ phase: "depart", rail_u: 0.5, z: 0.085, j1: 0.67544, j2: 1.47827, j3: -0.58292, gripper: 0.0856 }),
    Object.freeze({ phase: "stow_carry", rail_u: 0.5, z: 0.35, j1: 0.0, j2: 0.0, j3: 0.0, gripper: 0.0856 }),
  ]),
});

// 2x4 staging layout for P1..P8 on D1_R bench front staging pad (kept clear of D1-10 plate_incubator at z=1.51).
const OPTICS_D1_RACK_POSITIONS = Object.freeze({
  P1: Object.freeze([2.86, BENCH_TOP_Y_M, 1.26]),
  P2: Object.freeze([2.74, BENCH_TOP_Y_M, 1.17]),
  P3: Object.freeze([2.90, BENCH_TOP_Y_M, 1.17]),
  P4: Object.freeze([3.06, BENCH_TOP_Y_M, 1.17]),
  P5: Object.freeze([3.22, BENCH_TOP_Y_M, 1.17]),
  P6: Object.freeze([3.02, BENCH_TOP_Y_M, 1.27]),
  P7: Object.freeze([3.18, BENCH_TOP_Y_M, 1.27]),
  P8: Object.freeze([3.34, BENCH_TOP_Y_M, 1.27]),
});

// Assembled-hall close-ups in degrees [azimuth from +Z, elevation, vertical FOV].
// An optional fourth entry lifts the target (metres) to include an open lid.
// Check both recordings with neighbours and carriages still visible.
const HALL_CLOSEUPS = Object.freeze({
  absorbance_reader: [68, 29, 32.2],
  agilent_5400: [-68, 29, 37.9],
  agilent_hplc1260: [-135, 34, 46],
  bd_facsariaiii: [-112, 29, 31],
  cedex_hires: [112, 34, 37],
  cell_imager: [-68, 29, 37.5],
  centrifuge: [68, 40, 49, 0.2],
  ignite: [90, 47, 55, 0.15],
  kingfisher_flex: [-66, 29, 33.3],
  liconic_stx44_dfsa: [-112, 55, 43],
  liquid_handler: [-100, 33, 40],
  mermade_192e: [-112, 40, 35],
  microvolume_uv: [112, 29, 32],
  plate_incubator: [-45, 49, 46],
  plate_peeler: [-112, 29, 36.7],
  plate_sealer: [-29, 29, 36],
  plate_shaker: [-68, 44, 12],
  powder_dosing_station: [112, 29, 42.8],
  protein_sec: [135, 49, 44],
  qpcr_cycler: [68, 29, 42],
  qubit_flex: [68, 34, 22],
  vacuum_concentrator: [-112, 40, 46],
  wyatt_dynapro_pr3: [-68, 44, 46.1],
});

// At B1-07 the standard aisle view looks through a support column.
// Keep the real rig visible and frame the plate from the open bench corner.
const OPTICS_SHAKER_VIEW = Object.freeze([-48, 35, 13]);
const OPTICS_FAR_STATION_CAMERAS = Object.freeze({
  rgb_imager: Object.freeze({
    azimuthDeg: 110,
    elevationDeg: 48,
    radiusM: 1.55,
    fovDeg: 38,
    targetYOffsetM: 0.215,
  }),
});
const OPTICS_TRANSPORT_CORRIDOR_VIEW = Object.freeze({
  position: Object.freeze([-1.15, 3.55, 1.55]),
  target: Object.freeze([2.05, 0.20, 0.0]),
  fovDeg: 35,
});

function hallDevicePose(asset, view, profile = HALL_CLOSEUPS[asset]) {
  const target = new Vector3(...view.target);
  const pos = new Vector3(...view.position);
  if (!profile) return { pos, target, fov: Number(view.fov_deg || 40) };
  const [azimuth, elevation, fov, lift = 0] = profile;
  const rad = Math.PI / 180;
  const radius = pos.distanceTo(target);
  pos.setFromSphericalCoords(radius, (90 - elevation) * rad, azimuth * rad).add(target);
  target.y += lift;
  return { pos, target, fov };
}

const L5_STAGE_TEXT = Object.freeze({
  en: Object.freeze({
    camLabel: "Hall cameras",
    camPanorama: "Hall Panorama",
    camIsland: "Island View",
    camDevice: "Device Close-up",
    autoCamOn: "Auto camera: ON",
    autoCamOff: "Auto camera: OFF",
    loadCore: "Loading the hall and carriers",
    loadStream: "Streaming remaining islands",
  }),
  zh: Object.freeze({
    camLabel: "车间视角",
    camPanorama: "车间全景",
    camIsland: "工区视图",
    camDevice: "设备近景",
    autoCamOn: "自动镜头：开",
    autoCamOff: "自动镜头：关",
    loadCore: "正在加载车间和载具",
    loadStream: "正在加载其余工区和仪器",
  }),
});

export function ticketStateForProgress(progress) {
  const p = Math.max(0, Math.min(1, Number(progress) || 0));
  if (p < 0.15) return "staged";
  if (p < 0.75) return "in_transit";
  if (p < 0.92) return "arrived";
  return "closed";
}

function clamp01(v) {
  return Math.max(0, Math.min(1, Number(v) || 0));
}

function smoothstep(t) {
  const x = clamp01(t);
  return x * x * (3 - 2 * x);
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

function lerpAngle(a, b, t) {
  const d = (((b - a + Math.PI) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
  return a + d * t;
}

function sampleScalarKeyframes(keyframes, t) {
  if (!Array.isArray(keyframes) || !keyframes.length) return 0;
  const x = clamp01(t);
  if (x <= keyframes[0][1]) return Number(keyframes[0][0]);
  const last = keyframes[keyframes.length - 1];
  if (x >= last[1]) return Number(last[0]);
  for (let i = 0; i < keyframes.length - 1; i++) {
    const [v0, t0] = keyframes[i];
    const [v1, t1] = keyframes[i + 1];
    if (x >= t0 && x <= t1) {
      const span = t1 - t0;
      const f = span > 1e-6 ? smoothstep((x - t0) / span) : 0;
      return lerp(Number(v0), Number(v1), f);
    }
  }
  return Number(last[0]);
}

/**
 * Select the same-sign aisle-folded elbow branch matching a station/dock approach j2 angle
 * so the PF400 unfolds directly into the target half-space without crossing j2=0 into neighbors.
 */
export function elbowKeyForKeyframes(keyframes, fallback = "neg_z_elbow") {
  if (!Array.isArray(keyframes) || !keyframes.length) return fallback;
  const ap = keyframes.find((k) => k.phase === "approach") || keyframes[1] || keyframes[0];
  const j2 = Number(ap?.j2);
  if (!Number.isFinite(j2)) return fallback;
  return j2 >= 0 ? "pos_z_elbow" : "neg_z_elbow";
}

/**
 * Pure kinematic evaluator for PF400 pick/place keyframes ([stow, approach, grasp, depart, stow_carry])
 * at normalized progress u in [0, 1].
 * When stowPose (aisle-folded transit_stow) is provided, executes a collision-free SCARA portal path:
 *   stowPose (z=stowZ) -> vertical lift to zSafe -> horizontal unfold at zSafe -> vertical descend
 *   -> grasp/release -> vertical lift to zSafe -> horizontal fold back to stowPose -> vertical to stowZ.
 */
export function interpolatePf400Keyframes(
  keyframes,
  u,
  { direction = "place", stowPose = null, armAsset = null, openGripM = null, closedGripM = null } = {},
) {
  if (!Array.isArray(keyframes) || !keyframes.length) {
    return { rail_u: 0.716, z: 0.35, j1: 0, j2: 0, j3: 0, gripper: PF400_LANDSCAPE_OPEN_M, carrying: false };
  }
  const byPhase = Object.fromEntries(keyframes.map((k) => [k.phase, k]));
  const stow = byPhase.stow || keyframes[0];
  const approach = byPhase.approach || keyframes[1] || stow;
  const grasp = byPhase.grasp || keyframes[2] || approach;
  const depart = byPhase.depart || keyframes[3] || approach;
  const stowCarry = byPhase.stow_carry || keyframes[keyframes.length - 1] || stow;

  const openGrip = Number(
    openGripM ?? stowPose?.gripper_open ?? stowPose?.gripper ?? approach.gripper ?? stow.gripper ?? PF400_LANDSCAPE_OPEN_M,
  );
  const closedGrip = Number(
    closedGripM ?? stowPose?.gripper_closed ?? grasp.gripper ?? PF400_LANDSCAPE_CLOSED_M,
  );
  const railU = Number(grasp.rail_u ?? approach.rail_u ?? stow.rail_u ?? 0.65);

  let seq;
  if (stowPose) {
    const stowZ = Number(stowPose.z ?? 0.35);
    const j2Sign = Number(approach.j2) >= 0 ? 1 : -1;
    const stowJ2 = Number(stowPose.j2 ?? 0);
    const sameSignElbow = stowJ2 === 0 || Math.sign(stowJ2) === j2Sign;
    const supportsExtendedLift = armAsset === "pf400_ext_z1160" || armAsset === "pf400_z1160";
    const isDeepDockSwing =
      supportsExtendedLift &&
      railU < 0.70 &&
      Math.abs(Number(approach.j1)) < 0.05 &&
      Math.abs(Number(approach.j2)) > 1.75 &&
      Math.abs(Number(approach.j2)) < 1.95;
    // Elevate portal horizontal swing +80 mm above transit_stow (0.43 m, within pf400_z750 0.750 m & pf400_ext_z1160 1.160 m stroke),
    // and smoothly lift pf400_ext_z1160 deep maglev dock swings to 0.618 m across foldedSafe -> pivot
    // so the carried carrier clears the 0.804 m C2-01 roof cleanly while keeping smoothstep 1 ms Z steps < 95 mm.
    const zBaseSafe = Math.max(stowZ + 0.08, Number(stow.z ?? stowZ), Number(approach.z ?? stowZ), Number(depart.z ?? stowZ));
    const zSafe = isDeepDockSwing ? Math.max(zBaseSafe, 0.618) : zBaseSafe;
    const zHalfSafe = isDeepDockSwing ? 0.5 * (zBaseSafe + zSafe) : zBaseSafe;
    const foldedOpen = {
      rail_u: railU,
      z: stowZ,
      j1: Number(stowPose.j1 ?? 0),
      j2: Number(stowPose.j2 ?? 0),
      j3: Number(stowPose.j3 ?? 0),
      gripper: openGrip,
    };
    const foldedCarry = { ...foldedOpen, gripper: closedGrip };
    const foldedSafeOpen = { ...foldedOpen, z: zBaseSafe };
    const foldedSafeCarry = { ...foldedCarry, z: zBaseSafe };
    const highApproachOpen = { ...approach, rail_u: railU, z: zSafe, gripper: openGrip };
    const highApproachCarry = { ...approach, rail_u: railU, z: zSafe, gripper: closedGrip };
    const highDepartOpen = { ...depart, rail_u: railU, z: zSafe, gripper: openGrip };
    const highDepartCarry = { ...depart, rail_u: railU, z: zSafe, gripper: closedGrip };

    // Mid-aisle centerline-symmetric compact pivot: enforce j1 = -0.5 * pivotJ2 and j3 = pivotJ1 so
    // wrist lateral offset (L1*sin(j1) + L2*sin(j1+j2)) === 0.000 m and carried SBS yaw (j1+j2+j3) === 0.000 rad
    // across the entire aisle fold and elbow-sign flip, keeping elbow links and carried SBS carriers clear (0.00 mm).
    const pivotAbsJ2 = Math.min(Math.max(Math.abs(Number(approach.j2)), 1.56), 1.68);
    const pivotJ2 = j2Sign * pivotAbsJ2;
    const pivotJ1 = -0.5 * pivotJ2;
    const pivotJ3 = pivotJ1;
    const pivotOpen = { rail_u: railU, z: zSafe, j1: pivotJ1, j2: pivotJ2, j3: pivotJ3, gripper: openGrip };
    const pivotCarry = { ...pivotOpen, gripper: closedGrip };
    // Centerline aisle pass-through + target-sign centerline fold when flipping elbow sign:
    // every sample from foldedSafe -> centerFlip -> targetFold satisfies j1 = -0.5*j2 & j1+j2+j3 = 0.
    const centerFlipOpen = { rail_u: railU, z: zHalfSafe, j1: 0, j2: 0, j3: 0, gripper: openGrip };
    const centerFlipCarry = { ...centerFlipOpen, gripper: closedGrip };
    const targetFoldOpen = {
      rail_u: railU,
      z: zSafe,
      j1: pivotJ1,
      j2: pivotJ2,
      j3: pivotJ3,
      gripper: openGrip,
    };
    const targetFoldCarry = { ...targetFoldOpen, gripper: closedGrip };

    const tPivot1 = isDeepDockSwing ? 0.14 : 0.16;
    const tHighApprSame = isDeepDockSwing ? 0.23 : 0.28;
    const tCenter1 = isDeepDockSwing ? 0.105 : 0.11;
    const tTarget1 = isDeepDockSwing ? 0.200 : 0.21;
    const tHighApprFlip = isDeepDockSwing ? 0.252 : 0.30;
    const tAppr = isDeepDockSwing ? 0.456 : 0.43;
    const tGraspOpen = isDeepDockSwing ? 0.486 : 0.48;
    const tGraspClose = isDeepDockSwing ? 0.514 : 0.52;
    const tDep = isDeepDockSwing ? 0.544 : 0.57;
    const tHighDepSame = isDeepDockSwing ? 0.77 : 0.72;
    const tPivot2 = isDeepDockSwing ? 0.86 : 0.84;
    const tHighDepFlip = isDeepDockSwing ? 0.748 : 0.70;
    const tTarget2 = isDeepDockSwing ? 0.800 : 0.79;
    const tCenter2 = isDeepDockSwing ? 0.895 : 0.89;

    if (direction === "pick") {
      seq = sameSignElbow
        ? [
            { kf: foldedOpen, t: 0.0, carrying: false },
            { kf: foldedSafeOpen, t: 0.04, carrying: false },
            { kf: pivotOpen, t: tPivot1, carrying: false },
            { kf: highApproachOpen, t: tHighApprSame, carrying: false },
            { kf: { ...approach, rail_u: railU, gripper: openGrip }, t: tAppr, carrying: false },
            { kf: { ...grasp, rail_u: railU, gripper: openGrip }, t: tGraspOpen, carrying: false },
            { kf: { ...grasp, rail_u: railU, gripper: closedGrip }, t: tGraspClose, carrying: true },
            { kf: { ...depart, rail_u: railU, gripper: closedGrip }, t: tDep, carrying: true },
            { kf: highDepartCarry, t: tHighDepSame, carrying: true },
            { kf: pivotCarry, t: tPivot2, carrying: true },
            { kf: foldedSafeCarry, t: 0.96, carrying: true },
            { kf: foldedCarry, t: 1.0, carrying: true },
          ]
        : [
            { kf: foldedOpen, t: 0.0, carrying: false },
            { kf: foldedSafeOpen, t: 0.04, carrying: false },
            { kf: centerFlipOpen, t: tCenter1, carrying: false },
            { kf: targetFoldOpen, t: tTarget1, carrying: false },
            { kf: highApproachOpen, t: tHighApprFlip, carrying: false },
            { kf: { ...approach, rail_u: railU, gripper: openGrip }, t: tAppr, carrying: false },
            { kf: { ...grasp, rail_u: railU, gripper: openGrip }, t: tGraspOpen, carrying: false },
            { kf: { ...grasp, rail_u: railU, gripper: closedGrip }, t: tGraspClose, carrying: true },
            { kf: { ...depart, rail_u: railU, gripper: closedGrip }, t: tDep, carrying: true },
            { kf: highDepartCarry, t: tHighDepFlip, carrying: true },
            { kf: targetFoldCarry, t: tTarget2, carrying: true },
            { kf: centerFlipCarry, t: tCenter2, carrying: true },
            { kf: foldedSafeCarry, t: 0.96, carrying: true },
            { kf: foldedCarry, t: 1.0, carrying: true },
          ];
    } else {
      seq = sameSignElbow
        ? [
            { kf: foldedCarry, t: 0.0, carrying: true },
            { kf: foldedSafeCarry, t: 0.04, carrying: true },
            { kf: pivotCarry, t: tPivot1, carrying: true },
            { kf: highApproachCarry, t: tHighApprSame, carrying: true },
            { kf: { ...approach, rail_u: railU, gripper: closedGrip }, t: tAppr, carrying: true },
            { kf: { ...grasp, rail_u: railU, gripper: closedGrip }, t: tGraspOpen, carrying: true },
            { kf: { ...grasp, rail_u: railU, gripper: openGrip }, t: tGraspClose, carrying: false },
            { kf: { ...depart, rail_u: railU, gripper: openGrip }, t: tDep, carrying: false },
            { kf: highDepartOpen, t: tHighDepSame, carrying: false },
            { kf: pivotOpen, t: tPivot2, carrying: false },
            { kf: foldedSafeOpen, t: 0.96, carrying: false },
            { kf: foldedOpen, t: 1.0, carrying: false },
          ]
        : [
            { kf: foldedCarry, t: 0.0, carrying: true },
            { kf: foldedSafeCarry, t: 0.04, carrying: true },
            { kf: centerFlipCarry, t: tCenter1, carrying: true },
            { kf: targetFoldCarry, t: tTarget1, carrying: true },
            { kf: highApproachCarry, t: tHighApprFlip, carrying: true },
            { kf: { ...approach, rail_u: railU, gripper: closedGrip }, t: tAppr, carrying: true },
            { kf: { ...grasp, rail_u: railU, gripper: closedGrip }, t: tGraspOpen, carrying: true },
            { kf: { ...grasp, rail_u: railU, gripper: openGrip }, t: tGraspClose, carrying: false },
            { kf: { ...depart, rail_u: railU, gripper: openGrip }, t: tDep, carrying: false },
            { kf: highDepartOpen, t: tHighDepFlip, carrying: false },
            { kf: targetFoldOpen, t: tTarget2, carrying: false },
            { kf: centerFlipOpen, t: tCenter2, carrying: false },
            { kf: foldedSafeOpen, t: 0.96, carrying: false },
            { kf: foldedOpen, t: 1.0, carrying: false },
          ];
    }
  } else if (direction === "pick") {
    // Legacy fallback without stowPose
    seq = [
      { kf: stow, t: 0.0, carrying: false },
      { kf: approach, t: 0.32, carrying: false },
      { kf: { ...grasp, gripper: approach.gripper }, t: 0.50, carrying: false },
      { kf: grasp, t: 0.62, carrying: true },
      { kf: depart, t: 0.80, carrying: true },
      { kf: stowCarry, t: 1.0, carrying: true },
    ];
  } else {
    seq = [
      { kf: stowCarry, t: 0.0, carrying: true },
      { kf: { ...approach, gripper: grasp.gripper }, t: 0.30, carrying: true },
      { kf: grasp, t: 0.50, carrying: true },
      { kf: { ...grasp, gripper: approach.gripper }, t: 0.62, carrying: false },
      { kf: { ...depart, gripper: approach.gripper }, t: 0.80, carrying: false },
      { kf: stow, t: 1.0, carrying: false },
    ];
  }

  const x = clamp01(u);
  for (let i = 0; i < seq.length - 1; i++) {
    const a = seq[i];
    const b = seq[i + 1];
    if (x >= a.t && x <= b.t) {
      const f = b.t > a.t ? smoothstep((x - a.t) / (b.t - a.t)) : 0;
      return {
        rail_u: lerp(Number(a.kf.rail_u), Number(b.kf.rail_u), f),
        z: lerp(Number(a.kf.z), Number(b.kf.z), f),
        j1: lerp(Number(a.kf.j1), Number(b.kf.j1), f),
        j2: lerp(Number(a.kf.j2), Number(b.kf.j2), f),
        j3: lerpAngle(Number(a.kf.j3), Number(b.kf.j3), f),
        gripper: lerp(Number(a.kf.gripper), Number(b.kf.gripper), f),
        carrying: f < 0.5 ? a.carrying : b.carrying,
      };
    }
  }
  const end = seq[seq.length - 1];
  return {
    rail_u: Number(end.kf.rail_u),
    z: Number(end.kf.z),
    j1: Number(end.kf.j1),
    j2: Number(end.kf.j2),
    j3: Number(end.kf.j3),
    gripper: Number(end.kf.gripper),
    carrying: end.carrying,
  };
}

/**
 * Pure kinematic evaluator for onboard 2x2 carriage deck seat pick/place waypoints
 * ([transit_stow, high_clear, approach, grasp, depart, transit_stow_carry]) at u in [0, 1].
 */
export function interpolateDeckSeatKeyframes(
  waypoints,
  u,
  { direction = "place", openGripM = null, closedGripM = null, wristOffsetRad = 0 } = {},
) {
  if (!Array.isArray(waypoints) || !waypoints.length) {
    return { z: 0.35, j1: 0, j2: 0, j3: 0, gripper: Number(openGripM ?? PF400_LANDSCAPE_OPEN_M), carrying: direction === "pick" };
  }
  const byPhase = Object.fromEntries(waypoints.map((k) => [k.phase, k]));
  const stowOpen = byPhase.transit_stow || waypoints[0];
  const highClear = byPhase.high_clear || waypoints[1] || stowOpen;
  const approach = byPhase.approach || waypoints[2] || highClear;
  const grasp = byPhase.grasp || waypoints[3] || approach;
  const depart = byPhase.depart || waypoints[4] || approach;
  const stowCarry = byPhase.transit_stow_carry || waypoints[waypoints.length - 1] || stowOpen;

  const openGrip = Number(openGripM ?? stowOpen.gripper ?? PF400_LANDSCAPE_OPEN_M);
  const closedGrip = Number(closedGripM ?? grasp.gripper ?? PF400_LANDSCAPE_CLOSED_M);
  const wOff = Number(wristOffsetRad || 0);
  const withWrist = (kf) => ({ ...kf, j3: Number(kf.j3 ?? 0) + wOff });
  let seq;
  if (direction === "pick") {
    seq = [
      { kf: { ...stowOpen, gripper: openGrip }, t: 0.0, carrying: false },
      { kf: { ...withWrist(highClear), gripper: openGrip }, t: 0.24, carrying: false },
      { kf: { ...withWrist(approach), gripper: openGrip }, t: 0.38, carrying: false },
      { kf: { ...withWrist(grasp), gripper: openGrip }, t: 0.48, carrying: false },
      { kf: { ...withWrist(grasp), gripper: closedGrip }, t: 0.58, carrying: true },
      { kf: { ...withWrist(depart), gripper: closedGrip }, t: 0.68, carrying: true },
      { kf: { ...withWrist(highClear), gripper: closedGrip }, t: 0.78, carrying: true },
      { kf: { ...stowCarry, gripper: closedGrip }, t: 1.0, carrying: true },
    ];
  } else {
    seq = [
      { kf: { ...stowCarry, gripper: closedGrip }, t: 0.0, carrying: true },
      { kf: { ...withWrist(highClear), gripper: closedGrip }, t: 0.22, carrying: true },
      { kf: { ...withWrist(approach), gripper: closedGrip }, t: 0.36, carrying: true },
      { kf: { ...withWrist(grasp), gripper: closedGrip }, t: 0.46, carrying: true },
      { kf: { ...withWrist(grasp), gripper: openGrip }, t: 0.56, carrying: false },
      { kf: { ...withWrist(depart), gripper: openGrip }, t: 0.66, carrying: false },
      { kf: { ...withWrist(highClear), gripper: openGrip }, t: 0.78, carrying: false },
      { kf: { ...stowOpen, gripper: openGrip }, t: 1.0, carrying: false },
    ];
  }

  const x = clamp01(u);
  for (let i = 0; i < seq.length - 1; i++) {
    const a = seq[i];
    const b = seq[i + 1];
    if (x >= a.t && x <= b.t) {
      const f = b.t > a.t ? smoothstep((x - a.t) / (b.t - a.t)) : 0;
      return {
        z: lerp(Number(a.kf.z), Number(b.kf.z), f),
        j1: lerp(Number(a.kf.j1), Number(b.kf.j1), f),
        j2: lerp(Number(a.kf.j2), Number(b.kf.j2), f),
        j3: lerpAngle(Number(a.kf.j3), Number(b.kf.j3), f),
        gripper: lerp(Number(a.kf.gripper), Number(b.kf.gripper), f),
        carrying: f < 0.5 ? a.carrying : b.carrying,
      };
    }
  }
  const end = seq[seq.length - 1];
  return {
    z: Number(end.kf.z),
    j1: Number(end.kf.j1),
    j2: Number(end.kf.j2),
    j3: Number(end.kf.j3),
    gripper: Number(end.kf.gripper),
    carrying: end.carrying,
  };
}

/**
 * Pure 3-phase intra-island rail carriage transport evaluator (workcell_rail_carriage_spec.md §5).
 * Strictly enforces:
 * - Zero arm motion during any rail translation (transit_glide or standby_retreat): carriage moves ONLY when folded in transit_stow inside the 600 mm aisle.
 * - Zero joint/TCP discontinuity at every phase boundary: all station/dock trajectories start and end on the exact same aisle-folded transit_stow / transit_stow_carry endpoints as deck_seat_ik.
 */
export function evaluateIntraIslandTransport({
  srcRailU,
  dstRailU,
  parkRailU = null,
  srcKeyframes,
  dstKeyframes,
  srcDeckWaypoints,
  dstDeckWaypoints,
  srcTransitStow,
  dstTransitStow,
  srcGrip = null,
  dstGrip = null,
  armAsset = null,
  progress,
  thresholdM = INTRA_ISLAND_TRANSIT_THRESHOLD_M,
} = {}) {
  const t = clamp01(progress);
  const deltaU = Math.abs(Number(dstRailU) - Number(srcRailU));
  const useThreePhase =
    Number.isFinite(deltaU) &&
    deltaU >= thresholdM &&
    Array.isArray(srcKeyframes) &&
    srcKeyframes.length > 0 &&
    Array.isArray(dstKeyframes) &&
    dstKeyframes.length > 0 &&
    Array.isArray(srcDeckWaypoints) &&
    srcDeckWaypoints.length > 0 &&
    Array.isArray(dstDeckWaypoints) &&
    dstDeckWaypoints.length > 0;

  const sStow = srcTransitStow || srcDeckWaypoints?.[0] || null;
  const dStow = dstTransitStow || dstDeckWaypoints?.[0] || sStow || null;
  const resolvedParkU = parkRailU !== null && Number.isFinite(Number(parkRailU)) ? Number(parkRailU) : Number(dstRailU);
  const resolveGrip = (g) => ({
    mode: g?.gripMode === "portrait" ? "portrait" : "landscape",
    openGripM: Number(
      g?.gripOpenM ?? (g?.gripMode === "portrait" ? PF400_PORTRAIT_OPEN_M : PF400_LANDSCAPE_OPEN_M),
    ),
    closedGripM: Number(
      g?.gripClosedM ?? (g?.gripMode === "portrait" ? PF400_PORTRAIT_CLOSED_M : PF400_LANDSCAPE_CLOSED_M),
    ),
    tcpYawOffsetRad: Number(g?.tcpPlateYawOffsetRad ?? 0),
  });
  const sGrip = resolveGrip(srcGrip);
  const dGrip = resolveGrip(dstGrip);

  const foldedPoseAt = (stow, railU, { carrying = false, grip = dGrip } = {}) => ({
    rail_u: Number(railU),
    z: Number(stow?.z ?? 0.35),
    j1: Number(stow?.j1 ?? 0),
    j2: Number(stow?.j2 ?? 0),
    j3: Number(stow?.j3 ?? 0),
    gripper: carrying
      ? Number(grip?.closedGripM ?? stow?.gripper_closed ?? PF400_LANDSCAPE_CLOSED_M)
      : Number(grip?.openGripM ?? stow?.gripper_open ?? stow?.gripper ?? PF400_LANDSCAPE_OPEN_M),
    carrying,
  });

  if (!useThreePhase) {
    // Short-distance direct transfer:
    //   [0.00, 0.86]: stationary at dstRailU, portal place from dStow -> dst -> fully folded back to dStow
    //   [0.86, 1.00]: arm locked strictly at aisle-folded dStow, pure linear glide dstRailU -> parkRailU
    if (t < 0.86) {
      const subU = t / 0.86;
      const pose = interpolatePf400Keyframes(dstKeyframes, subU, {
        direction: "place",
        stowPose: dStow,
        armAsset,
        openGripM: dGrip.openGripM,
        closedGripM: dGrip.closedGripM,
      });
      return {
        mode: "direct",
        transportPhase: "direct_place",
        subProgress: subU,
        plateState: pose.carrying ? "pf400_tcp" : "at_dst",
        gripMode: dGrip.mode,
        tcpPlateYawOffsetRad: dGrip.tcpYawOffsetRad,
        rail_u: Number(dstRailU ?? pose.rail_u),
        z: pose.z,
        j1: pose.j1,
        j2: pose.j2,
        j3: pose.j3,
        gripper: pose.gripper,
        carrying: pose.carrying,
      };
    }
    const g = smoothstep((t - 0.86) / 0.14);
    const railU = lerp(Number(dstRailU), resolvedParkU, g);
    return {
      mode: "direct",
      transportPhase: "standby_retreat",
      subProgress: g,
      plateState: "at_dst",
      gripMode: dGrip.mode,
      tcpPlateYawOffsetRad: dGrip.tcpYawOffsetRad,
      ...foldedPoseAt(dStow, railU, { carrying: false, grip: dGrip }),
    };
  }

  // Phase 1a [0.00, 0.15]: stationary at srcRailU, portal pick from source -> aisle-folded sStow (carrying)
  if (t < 0.15) {
    const subU = t / 0.15;
    const pose = interpolatePf400Keyframes(srcKeyframes, subU, {
      direction: "pick",
      stowPose: sStow,
      armAsset,
      openGripM: sGrip.openGripM,
      closedGripM: sGrip.closedGripM,
    });
    return {
      mode: "three_phase",
      transportPhase: "src_pick",
      subProgress: subU,
      plateState: pose.carrying ? "pf400_tcp" : "at_src",
      gripMode: sGrip.mode,
      tcpPlateYawOffsetRad: sGrip.tcpYawOffsetRad,
      rail_u: Number(srcRailU),
      z: pose.z,
      j1: pose.j1,
      j2: pose.j2,
      j3: pose.j3,
      gripper: pose.gripper,
      carrying: pose.carrying,
    };
  }
  // Phase 1b [0.15, 0.31]: stationary at srcRailU, place plate onto onboard 2x2 deck_seat & fold to sStow
  if (t < 0.31) {
    const subU = (t - 0.15) / 0.16;
    const pose = interpolateDeckSeatKeyframes(srcDeckWaypoints, subU, {
      direction: "place",
      openGripM: sGrip.openGripM,
      closedGripM: sGrip.closedGripM,
      wristOffsetRad: -sGrip.tcpYawOffsetRad,
    });
    return {
      mode: "three_phase",
      transportPhase: "deck_place",
      subProgress: subU,
      plateState: pose.carrying ? "pf400_tcp" : "on_deck_seat",
      gripMode: sGrip.mode,
      tcpPlateYawOffsetRad: sGrip.tcpYawOffsetRad,
      rail_u: Number(srcRailU),
      z: pose.z,
      j1: pose.j1,
      j2: pose.j2,
      j3: pose.j3,
      gripper: pose.gripper,
      carrying: pose.carrying,
    };
  }
  // Phase 2 [0.31, 0.59]: glide carriage srcRailU -> dstRailU with plate seated on deck_seat and arm folded high in aisle
  if (t < 0.59) {
    const g = smoothstep((t - 0.31) / 0.28);
    const railU = lerp(Number(srcRailU), Number(dstRailU), g);
    const sameElbow = Math.sign(Number(sStow?.j1 || 0)) === Math.sign(Number(dStow?.j1 || 0));
    let j1;
    let j2;
    let j3;
    if (sameElbow) {
      j1 = lerp(Number(sStow.j1), Number(dStow.j1), g);
      j2 = lerp(Number(sStow.j2), Number(dStow.j2), g);
      j3 = lerp(Number(sStow.j3), Number(dStow.j3), g);
    } else if (g < 0.5) {
      const f = smoothstep(g / 0.5);
      j1 = lerp(Number(sStow.j1), 0, f);
      j2 = lerp(Number(sStow.j2), 0, f);
      j3 = lerp(Number(sStow.j3), 0, f);
    } else {
      const f = smoothstep((g - 0.5) / 0.5);
      j1 = lerp(0, Number(dStow.j1), f);
      j2 = lerp(0, Number(dStow.j2), f);
      j3 = lerp(0, Number(dStow.j3), f);
    }
    return {
      mode: "three_phase",
      transportPhase: "transit_glide",
      subProgress: g,
      plateState: "on_deck_seat",
      gripMode: dGrip.mode,
      tcpPlateYawOffsetRad: 0,
      rail_u: railU,
      z: lerp(Number(sStow?.z ?? 0.35), Number(dStow?.z ?? 0.35), g),
      j1,
      j2,
      j3,
      gripper: lerp(sGrip.openGripM, dGrip.openGripM, g),
      carrying: false,
    };
  }
  // Phase 3a [0.59, 0.74]: stationary at dstRailU, pick plate from onboard deck_seat -> dStow (carrying)
  if (t < 0.74) {
    const subU = (t - 0.59) / 0.15;
    const pose = interpolateDeckSeatKeyframes(dstDeckWaypoints, subU, {
      direction: "pick",
      openGripM: dGrip.openGripM,
      closedGripM: dGrip.closedGripM,
      wristOffsetRad: -dGrip.tcpYawOffsetRad,
    });
    return {
      mode: "three_phase",
      transportPhase: "deck_pick",
      subProgress: subU,
      plateState: pose.carrying ? "pf400_tcp" : "on_deck_seat",
      gripMode: dGrip.mode,
      tcpPlateYawOffsetRad: dGrip.tcpYawOffsetRad,
      rail_u: Number(dstRailU),
      z: pose.z,
      j1: pose.j1,
      j2: pose.j2,
      j3: pose.j3,
      gripper: pose.gripper,
      carrying: pose.carrying,
    };
  }
  // Phase 3b [0.74, 0.90]: stationary at dstRailU, portal place into destination & fully fold back to dStow
  if (t < 0.90) {
    const subU = (t - 0.74) / 0.16;
    const pose = interpolatePf400Keyframes(dstKeyframes, subU, {
      direction: "place",
      stowPose: dStow,
      armAsset,
      openGripM: dGrip.openGripM,
      closedGripM: dGrip.closedGripM,
    });
    return {
      mode: "three_phase",
      transportPhase: "dst_place",
      subProgress: subU,
      plateState: pose.carrying ? "pf400_tcp" : "at_dst",
      gripMode: dGrip.mode,
      tcpPlateYawOffsetRad: dGrip.tcpYawOffsetRad,
      rail_u: Number(dstRailU),
      z: pose.z,
      j1: pose.j1,
      j2: pose.j2,
      j3: pose.j3,
      gripper: pose.gripper,
      carrying: pose.carrying,
    };
  }
  // Phase 3c [0.90, 1.00]: arm strictly locked in aisle-folded dStow, pure linear retreat dstRailU -> parkRailU
  const g = smoothstep((t - 0.90) / 0.10);
  const railU = lerp(Number(dstRailU), resolvedParkU, g);
  return {
    mode: "three_phase",
    transportPhase: "standby_retreat",
    subProgress: g,
    plateState: "at_dst",
    gripMode: dGrip.mode,
    tcpPlateYawOffsetRad: dGrip.tcpYawOffsetRad,
    ...foldedPoseAt(dStow, railU, { carrying: false, grip: dGrip }),
  };
}

/**
 * Pure evaluator returning per-node motion deltas for any station in l5_station_kinematics.json
 * given step phase p in [0, 1]. Guarantees C1-continuous transitions across access/process
 * boundaries (p=0.26 and p=0.84) with zero hard-cut jumps on shared nodes.
 */
export function evaluateStationMotions(stationSpec, phase) {
  const p = clamp01(phase);
  const accessList = stationSpec?.access_motions || [];
  const rawProcList = stationSpec?.process_motions || [];
  const procList = stationSpec?.asset === "liquid_handler" ? FLEX_D3_PROCESS_MOTIONS : rawProcList;
  const procNodes = new Set(procList.map((m) => m.node));
  const accessByNodeChan = new Map();
  for (const m of accessList) {
    accessByNodeChan.set(`${m.node}|${m.channel}`, m);
  }

  // Phase schedule:
  //   0.00..0.26: access opens (0 -> 1) while PF400 places plate onto seat
  //   0.26..0.84: process_motions execute smoothly from procT = 0 -> 1 with seamless edge blend
  //   0.84..1.00: access opens/holds ready for pickup
  let accessWeight = 0;
  let inProcess = false;
  let procT = 0;

  if (p < 0.26) {
    accessWeight = smoothstep(p / 0.14);
  } else if (p <= 0.84) {
    inProcess = true;
    procT = (p - 0.26) / (0.84 - 0.26);
    if (procT < 0.14) {
      accessWeight = 1.0 - smoothstep(procT / 0.14);
    } else if (procT > 0.86) {
      accessWeight = smoothstep((procT - 0.86) / 0.14);
    } else {
      accessWeight = 0.0;
    }
  } else {
    accessWeight = 1.0;
  }

  const actions = [];
  for (const m of accessList) {
    if (inProcess && procNodes.has(m.node)) continue;
    const val = lerp(Number(m.rest ?? 0), Number(m.open ?? 0), accessWeight);
    actions.push({
      node: m.node,
      channel: m.channel,
      axis: m.axis || [0, 1, 0],
      value: val,
      source: "access",
    });
  }
  if (inProcess) {
    for (const m of procList) {
      let val = sampleScalarKeyframes(m.keyframes, procT);
      // Smoothly cross-fade shared access/process nodes at procT edges so zero jump occurs at p=0.26 or p=0.84
      const sharedAcc = accessByNodeChan.get(`${m.node}|${m.channel}`);
      if (sharedAcc) {
        const openVal = Number(sharedAcc.open ?? 0);
        if (procT < 0.14) {
          val = lerp(openVal, val, smoothstep(procT / 0.14));
        } else if (procT > 0.86) {
          val = lerp(val, openVal, smoothstep((procT - 0.86) / 0.14));
        }
      }
      actions.push({
        node: m.node,
        channel: m.channel,
        axis: m.axis || [0, 1, 0],
        value: val,
        source: "process",
      });
    }
  } else if (p > 0.84) {
    // Hold completed non-access process nodes (such as SupplyTapeHub / SealCollectionReel) at their end state so reels never snap back 90 deg at p=0.84
    for (const m of procList) {
      if (accessByNodeChan.has(`${m.node}|${m.channel}`)) continue;
      const endVal = sampleScalarKeyframes(m.keyframes, 1.0);
      if (Math.abs(endVal) > 1e-6) {
        actions.push({
          node: m.node,
          channel: m.channel,
          axis: m.axis || [0, 1, 0],
          value: endVal,
          source: "process_hold",
        });
      }
    }
  }
  return { accessWeight, inProcess, procT, actions };
}

/**
 * Resolve exact orthogonal 0.2400 m maglev tile path for a recorded handoff,
 * strictly prioritizing kinematics primary_carrier.variants[variantName]
 * (13 adaptive + 10 blind), then island_pair_routes (30 directed routes),
 * with deterministic Manhattan fallback.
 */
export function resolveHandoffTiles(kinematics, layout, variantName, ho) {
  const src = ho?.src_island;
  const dst = ho?.dst_island;
  const sched = kinematics?.maglev_schedule || {};
  const variantRaw = sched.primary_carrier?.variants?.[variantName] ?? sched.variants?.[variantName];
  const variantList = Array.isArray(variantRaw)
    ? variantRaw
    : Array.isArray(variantRaw?.handoffs)
      ? variantRaw.handoffs
      : null;
  const candidateLists = [variantList, sched.primary_carrier?.handoffs].filter(Array.isArray);

  // 1. Exact match on (handoff_id, src_island, dst_island) within active variant first
  for (const list of candidateLists) {
    const exact = list.find(
      (h) =>
        h.handoff_id === ho?.handoff_id &&
        (!src || h.src_island === src) &&
        (!dst || h.dst_island === dst) &&
        Array.isArray(h.tiles) &&
        h.tiles.length,
    );
    if (exact) return { tiles: exact.tiles, source: "variant_exact" };
  }
  // 2. Exact directed route from kinematics island_pair_routes
  if (src && dst) {
    const pairEntry = sched.island_pair_routes?.[`${src}->${dst}`];
    if (Array.isArray(pairEntry?.tiles) && pairEntry.tiles.length) {
      return { tiles: pairEntry.tiles, source: "island_pair_routes" };
    }
    for (const list of candidateLists) {
      const byPair = list.find(
        (h) => h.src_island === src && h.dst_island === dst && Array.isArray(h.tiles) && h.tiles.length,
      );
      if (byPair) return { tiles: byPair.tiles, source: "pair_match" };
    }
    // 3. Deterministic exact Manhattan 0.2400 m tile path matching l5_hall_kinematics.py
    const planned = planOrthogonalIslandTiles(layout, src, dst);
    if (planned.length) return { tiles: planned, source: "orthogonal_fallback" };
  }
  return { tiles: null, source: "none" };
}

export function resolveDualArmInterlockSpec(kinematics, mode = "pf400_active") {
  if (!DUAL_ARM_INTERLOCK_MODES.includes(mode)) {
    throw new Error(`Invalid dual-arm interlock mode: ${String(mode)} (expected pf400_active or xarm6_active)`);
  }
  const da = kinematics?.carriage_assembly?.dual_arm_6seat || {};
  const fallback = DEFAULT_DUAL_ARM_INTERLOCKS[mode];
  const raw = da.interlock_states?.[mode] || fallback;
  const xarm6YawDeg = Number(raw.xarm6_yaw_deg ?? fallback.xarm6_yaw_deg);
  const rawJointsDeg = raw.xarm6_joints_deg || fallback.xarm6_joints_deg || {};
  const xarm6JointsDeg = {};
  const xarm6JointsRad = {};
  for (const jn of XARM6_JOINT_NAMES) {
    const deg = Number(rawJointsDeg[jn] ?? 0);
    xarm6JointsDeg[jn] = deg;
    xarm6JointsRad[jn] = (deg * Math.PI) / 180;
  }
  const rawAxis = Array.isArray(da.rear_arm_joint_axis) && da.rear_arm_joint_axis.length === 3
    ? da.rear_arm_joint_axis.map(Number)
    : [0, 0, 1];
  const rawStow = mode === "xarm6_active" ? raw.pf400_high_stow_pose || fallback.pf400_high_stow_pose : null;
  const pf400HighStowPose = rawStow
    ? {
        z: Number(rawStow.z ?? 0.96),
        j1: Number(rawStow.j1 ?? 1.05),
        j2: Number(rawStow.j2 ?? -2.1),
        j3: Number(rawStow.j3 ?? 1.05),
      }
    : null;
  return {
    mode,
    state: String(raw.state || fallback.state),
    xarm6YawDeg,
    xarm6YawRad: (xarm6YawDeg * Math.PI) / 180,
    xarm6JointsDeg,
    xarm6JointsRad,
    xarm6JointAxis: rawAxis,
    pf400HighStowPose,
  };
}

export function computeXarm6NodeQuaternions(restQuatsByJoint, jointsRad, axis = [0, 0, 1]) {
  const axisVec = new Vector3(Number(axis[0] ?? 0), Number(axis[1] ?? 0), Number(axis[2] ?? 1)).normalize();
  const deltaQ = new Quaternion();
  const out = {};
  for (const jn of XARM6_JOINT_NAMES) {
    const rest = restQuatsByJoint?.[jn];
    if (!rest) continue;
    const baseQ = rest instanceof Quaternion
      ? rest.clone()
      : new Quaternion(Number(rest[0] ?? 0), Number(rest[1] ?? 0), Number(rest[2] ?? 0), Number(rest[3] ?? 1));
    const rad = Number(jointsRad?.[jn] ?? 0);
    if (Math.abs(rad) > 1e-9) {
      deltaQ.setFromAxisAngle(axisVec, rad);
      baseQ.multiply(deltaQ);
    }
    out[jn] = baseQ;
  }
  return out;
}

function ensureFloat32Attr(geometry, name) {
  const attr = geometry.getAttribute(name);
  if (!attr || attr.array instanceof Float32Array) return;
  const out = new Float32Array(attr.count * attr.itemSize);
  for (let i = 0; i < attr.count; i++) {
    out[i * attr.itemSize] = attr.getX(i);
    if (attr.itemSize > 1) out[i * attr.itemSize + 1] = attr.getY(i);
    if (attr.itemSize > 2) out[i * attr.itemSize + 2] = attr.getZ(i);
    if (attr.itemSize > 3) out[i * attr.itemSize + 3] = attr.getW(i);
  }
  geometry.setAttribute(name, new Float32BufferAttribute(out, attr.itemSize));
}

async function loadSbs96TemplateFromUrl(loader, url) {
  const { scene } = await loader.loadAsync(url);
  const surfaces = [];
  scene.updateWorldMatrix(true, true);
  scene.traverse((node) => {
    if (!node.isMesh || !node.geometry) return;
    const geometry = node.geometry.clone();
    ensureFloat32Attr(geometry, "position");
    ensureFloat32Attr(geometry, "normal");
    geometry.applyMatrix4(node.matrixWorld);
    surfaces.push({
      geometry,
      role: String(node.material?.name || "").toLowerCase(),
      color: node.material?.color ? node.material.color.clone() : new Color(0xd8e0ec),
    });
  });
  return surfaces.length ? surfaces : null;
}

function carrierHexColor(carrierId, quarantined = false) {
  if (quarantined) return CARRIER_ROUTE_COLORS.quarantined;
  return CARRIER_ROUTE_COLORS[carrierId] ?? 0x426bc0;
}

function buildQuarantineFrameMesh() {
  const g = new Group();
  g.name = "l5_c2_quarantine_pad";
  const w = 0.16;
  const d = 0.12;
  const t = 0.009;
  const h = 0.003;
  const mat = new MeshStandardMaterial({
    color: 0xd14343,
    emissive: 0x991b1b,
    emissiveIntensity: 0.35,
    roughness: 0.45,
    metalness: 0.1,
  });
  const bars = [
    [w, h, t, 0, h * 0.5, d * 0.5 - t * 0.5],
    [w, h, t, 0, h * 0.5, -d * 0.5 + t * 0.5],
    [t, h, d - t * 2, w * 0.5 - t * 0.5, h * 0.5, 0],
    [t, h, d - t * 2, -w * 0.5 + t * 0.5, h * 0.5, 0],
  ];
  for (const [bw, bh, bd, bx, by, bz] of bars) {
    const m = new Mesh(new BoxGeometry(bw, bh, bd), mat);
    m.position.set(bx, by, bz);
    g.add(m);
  }
  const [qx, qy, qz] = BENCH_STAGING_PADS.C2_QUARANTINE;
  g.position.set(qx, qy + 0.0005, qz);
  return g;
}

function buildOpticsStationMarkerMesh() {
  const g = new Group();
  g.name = "l5_optics_station_marker";
  g.visible = false;
  const geo = new BoxGeometry(1, 1, 1);
  const mat = new MeshStandardMaterial({
    color: 0x2658b8,
    emissive: 0x1d4ed8,
    emissiveIntensity: 0.28,
    roughness: 0.42,
    metalness: 0.12,
  });
  const bars = [];
  for (let i = 0; i < 4; i++) {
    const m = new Mesh(geo, mat);
    m.name = `l5_optics_marker_bar_${i}`;
    m.castShadow = false;
    m.receiveShadow = false;
    g.add(m);
    bars.push(m);
  }
  g.userData.bars = bars;
  g.userData.dispose = () => {
    geo.dispose();
    mat.dispose();
  };
  return g;
}

function buildOpticsCalibrationBeaconMesh() {
  const g = new Group();
  g.name = "l5_optics_calibration_beacon";
  g.visible = false;
  const barGeo = new BoxGeometry(1, 1, 1);
  const frameMat = new MeshStandardMaterial({
    color: 0x99f6e4,
    emissive: 0x0d9488,
    emissiveIntensity: 0.75,
    transparent: true,
    opacity: 0.65,
    depthWrite: false,
    roughness: 0.35,
  });
  const sweepMat = new MeshStandardMaterial({
    color: 0xccfbf1,
    emissive: 0x2dd4bf,
    emissiveIntensity: 1.05,
    transparent: true,
    opacity: 0.8,
    depthWrite: false,
    roughness: 0.25,
  });
  // Perimeter soft halo over rgb_imager D1-06 opening (outer ~0.16 x 0.11 m).
  const frameBars = [
    { sx: 0.16, sy: 0.0035, sz: 0.005, x: 0, z: -0.0525 },
    { sx: 0.16, sy: 0.0035, sz: 0.005, x: 0, z: 0.0525 },
    { sx: 0.005, sy: 0.0035, sz: 0.10, x: -0.0775, z: 0 },
    { sx: 0.005, sy: 0.0035, sz: 0.10, x: 0.0775, z: 0 },
  ].map((cfg, idx) => {
    const m = new Mesh(barGeo, frameMat);
    m.name = `l5_optics_calib_frame_${idx}`;
    m.scale.set(cfg.sx, cfg.sy, cfg.sz);
    m.position.set(cfg.x, 0, cfg.z);
    m.castShadow = false;
    m.receiveShadow = false;
    g.add(m);
    return m;
  });
  const sweepBar = new Mesh(barGeo, sweepMat);
  sweepBar.name = "l5_optics_calib_sweep";
  sweepBar.scale.set(0.146, 0.0035, 0.011);
  sweepBar.position.set(0, 0.001, 0);
  sweepBar.castShadow = false;
  sweepBar.receiveShadow = false;
  g.add(sweepBar);
  g.userData = {
    frameBars,
    sweepBar,
    frameMat,
    sweepMat,
    dispose: () => {
      barGeo.dispose();
      frameMat.dispose();
      sweepMat.dispose();
    },
  };
  return g;
}

export class L5HallReplayStage {
  constructor(canvas, { overlayRoot = null, lang = "en", onCameraChange = null, showGuide = false } = {}) {
    if (!canvas) throw new Error("L5HallReplayStage requires a canvas element");
    if (
      typeof globalThis.location !== "undefined" &&
      new URLSearchParams(globalThis.location.search).get("nowebgl") === "1"
    ) {
      throw new Error("WebGL disabled via ?nowebgl=1");
    }

    this.canvas = canvas;
    this.overlayRoot = overlayRoot || canvas.parentElement;
    this.lang = lang === "zh" ? "zh" : "en";
    this.onCameraChange = onCameraChange;

    this.renderer = new WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
    this.renderer.setPixelRatio(Math.min(globalThis.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = SRGBColorSpace;

    this.scene = new Scene();
    this.scene.background = new Color(0xf1f4f8);

    const w = Math.max(320, canvas.clientWidth || 880);
    const h = Math.max(240, canvas.clientHeight || 480);
    this.renderer.setSize(w, h, false);

    this.camera = new PerspectiveCamera(36, w / h, 0.05, 140);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = false;
    this.controls.maxPolarAngle = Math.PI * 0.485;
    this._adaptiveRender = createAdaptiveRender(this.renderer, this.scene, this.camera, this.controls);
    this._rendering = false;
    this._renderMoving = false;
    this._renderHidden = false;
    this._sceneDrawCalls = 0;
    this._sceneTriangles = 0;
    this._onRenderVisibility = () => {
      if (this._isHidden()) {
        this._lastFrameMs = null;
        this._lastSimMs = null;
      }
      if (this._renderHidden || this._isHidden()) this.renderFrame();
    };
    globalThis.document?.addEventListener("visibilitychange", this._onRenderVisibility);
    this.controls.addEventListener("change", () => {
      if (this._applyingCamera || this._rendering) return;
      // A click alone should not freeze a transition half way.
      if (this.loadState?.stage1Ready) {
        this._camTween = null;
        this._userOrbit = true;
        if (this.autoCamera) this.setAutoCamera(false);
      }
      this.renderFrame({ fromControls: true });
    });
    // Studio lighting rig identical to maglev_line hero cover (AgX + PMREM + PCFSoftShadowMap)
    this.lighting = new StageLighting(this.renderer, this.scene, "studio", 0);

    this.loader = new GLTFLoader();
    this.loader.setMeshoptDecoder?.(MeshoptDecoder);

    this.ready = false;
    this.disposed = false;
    this.layout = null;
    this.kinematics = null;
    this.hallPartsManifest = null;
    this.lodManifest = null;
    this.assetsBaseUrl = "assets/l5-hall";
    this.replayData = null;
    this.variantName = "adaptive";
    this.activeVariant = null;
    this.tileMap = null;

    this.hallRoot = new Group();
    this.hallRoot.name = "l5_hall_world_root";
    this.scene.add(this.hallRoot);

    this.islands = [];
    this.islandById = new Map();
    this.slotByAsset = new Map();
    this.slotByCode = new Map();
    this.deviceToAsset = new Map();

    this.farIslandRoots = new Map();
    this.midStations = new Map(); // asset -> { wrapper, inst, spec, restNodes, seatAnchor }
    this.arms = new Map(); // islandId -> { mountGroup, carriage, armScene, joints, fingers, fingerRestY, tcp, spec, pose }
    this.benchesGroup = new Group();
    this.benchesGroup.name = "l5_blender_island_benches";
    this.hallRoot.add(this.benchesGroup);
    this.manualTableObj = null;

    this.maglev = null;
    this.railBuilt = null;
    this.sbs96Template = null;
    this.carrierTemplates = new Map(); // carrierType -> GLTF scene template

    this.mainMover = null;
    this.mainMoverPlateSlot = null;
    this.activeCarrierType = "microplate_96";
    this._carrierOverrideType = null;
    this.bgMovers = []; // { id, color, carrierType, tiles, group, seatSlot, plate }
    this.carrierPlates = new Map(); // carrierId -> { carrierId, carrierType, mesh, quarantined, colorHex, parentKind }
    this.companionCarriers = new Map(); // islandId -> { primary: { mesh, carrierType, seatId }, secondary: { mesh, carrierType, seatId } }
    this.quarantinePad = null;
    this.opticsMover = null;
    this.opticsRoutes = null;
    this.opticsMarker = null;
    this.opticsCalibrationBeacon = null;
    this._opticsMoverAccentDispose = null;
    this._opticsMarkerSeat = null;
    this._opticsLastActiveStation = null;
    this._opticsParkedStationCount = -1;

    // 2-stage progressive loading state
    this.loadState = {
      stage1Ready: false,
      streamingComplete: false,
      streamState: "idle",
      loadedCount: 0,
      totalCount: 0,
      progress: 0,
      stage1FirstFrameMs: null,
      streamCompleteMs: null,
    };
    this._streamDonePromise = Promise.resolve();
    this._resolveStreamDone = null;
    this._loadHideTimer = null;

    // Camera & animation state
    this.cameraMode = "panorama";
    this.autoCamera = true;
    this._camTween = null;
    this._applyingCamera = false;
    this._userOrbit = false;
    this._rafId = null;
    this._lastFrameMs = null;
    this._lastSimMs = null;

    this.currentStepIndex = 0;
    this.stepPhase = 0.52;
    this.bgTimeSec = 6.0;
    this.frozen = false;
    this.playing = false;
    this.playbackSpeed = 1;
    this._shadowTick = 0;

    this.overlayWrap = null;
    this.camBarEl = null;
    this.loadBarEl = null;
    this.loadBarTextEl = null;
    this.loadBarFillEl = null;
    this._buildCleanCameraBar(showGuide);
  }

  _isOptics() {
    return this.variantName === "optics";
  }

  _isOpticsTransportStep(step) {
    return Boolean(step && (step.kind === "transport" || step.asset === "planar_motor_platform" || step.maglev_handoff));
  }

  _autoCameraModeForStep(step) {
    if (!step) return "panorama";
    if (this._isOptics()) {
      return this._isOpticsTransportStep(step) ? "island" : "device";
    }
    return step.maglev_handoff ? "panorama" : "device";
  }

  _resolveOpticsSlot(step, { assetOverride = null, seatOverride = null } = {}) {
    const seat = seatOverride || step?.seat || step?.target?.seat || step?.source?.seat || null;
    if (seat && this.slotByCode.has(seat)) {
      return this.slotByCode.get(seat);
    }
    const targetAsset =
      assetOverride ||
      (step?.kind === "handling" ? step?.target?.asset || step?.source?.asset || null : null) ||
      (step?.asset !== "pf400_z750" ? step?.asset : null) ||
      null;
    if (targetAsset && this.slotByAsset.has(targetAsset)) {
      return this.slotByAsset.get(targetAsset);
    }
    return null;
  }

  _getFarSlotNode(islandId, slotCode) {
    if (!islandId || !slotCode) return null;
    const farScene = this.farIslandRoots.get(islandId);
    return farScene ? farScene.getObjectByName(slotCode) : null;
  }

  _ensureFarNodeVisible(islandId, slotCode) {
    if (!islandId || !slotCode) return null;
    const farScene = this.farIslandRoots.get(islandId);
    if (!farScene) return null;
    const node = farScene.getObjectByName(slotCode);
    if (!node) return null;
    for (let cur = node; cur; cur = cur.parent) {
      cur.visible = true;
      if (cur === farScene) break;
    }
    return node;
  }

  _isObjectTreeVisible(obj) {
    if (!obj) return false;
    for (let cur = obj; cur; cur = cur.parent) {
      if (!cur.visible) return false;
    }
    return true;
  }

  _resolveOpticsStationAnchor(step) {
    const st = step?.asset ? this.kinematics?.stations?.[step.asset] : null;
    if (st?.camera_closeup?.target) {
      return new Vector3(...st.camera_closeup.target);
    }
    const slotInfo = this._resolveOpticsSlot(step);
    const slot = slotInfo?.slot;
    if (!slot?.position) return null;
    const cfg = OPTICS_FAR_STATION_CAMERAS[step?.asset || slot.asset];
    const yOff = Number(cfg?.targetYOffsetM ?? 0.215);
    return new Vector3(Number(slot.position[0]), BENCH_TOP_Y_M + yOff, Number(slot.position[2]));
  }

  _updateOpticsStationMarker(slotInfo) {
    const slot = slotInfo?.slot;
    if (!this.opticsMarker || !slot?.position || !slot?.size) {
      if (this.opticsMarker) this.opticsMarker.visible = false;
      this._opticsMarkerSeat = null;
      return;
    }
    const cx = Number(slot.position[0]);
    const cz = Number(slot.position[2]);
    const yaw = Number(slot.yaw || 0);
    const absCos = Math.abs(Math.cos(yaw));
    const absSin = Math.abs(Math.sin(yaw));
    const halfX = 0.5 * (Number(slot.size[0]) * absCos + Number(slot.size[1]) * absSin);
    const halfZ = 0.5 * (Number(slot.size[0]) * absSin + Number(slot.size[1]) * absCos);
    const pad = 0.024;
    let minX = cx - halfX - pad;
    let maxX = cx + halfX + pad;
    let minZ = cz - halfZ - pad;
    let maxZ = cz + halfZ + pad;
    let baseY = BENCH_TOP_Y_M;

    const benches = this.hallPartsManifest?.benches || [];
    for (const b of benches) {
      if (!Array.isArray(b.position) || !Array.isArray(b.size_m)) continue;
      const bMinX = Number(b.position[0]) - Number(b.size_m[0]) * 0.5;
      const bMaxX = Number(b.position[0]) + Number(b.size_m[0]) * 0.5;
      const bMinZ = Number(b.position[2]) - Number(b.size_m[2]) * 0.5;
      const bMaxZ = Number(b.position[2]) + Number(b.size_m[2]) * 0.5;
      if (cx >= bMinX - 0.05 && cx <= bMaxX + 0.05 && cz >= bMinZ - 0.05 && cz <= bMaxZ + 0.05) {
        minX = Math.max(minX, bMinX + 0.002);
        maxX = Math.min(maxX, bMaxX - 0.002);
        minZ = Math.max(minZ, bMinZ + 0.002);
        maxZ = Math.min(maxZ, bMaxZ - 0.002);
        if (Number.isFinite(Number(b.maxY))) baseY = Number(b.maxY);
        break;
      }
    }

    const spanX = Math.max(0.06, maxX - minX);
    const spanZ = Math.max(0.06, maxZ - minZ);
    const midX = (minX + maxX) * 0.5;
    const midZ = (minZ + maxZ) * 0.5;
    const barW = Math.min(0.014, Math.max(0.009, Math.min(spanX, spanZ) * 0.08));
    const barH = 0.0045;
    const y = baseY + 0.0015 + barH * 0.5;
    const [northBar, southBar, eastBar, westBar] = this.opticsMarker.userData.bars;
    northBar.scale.set(spanX, barH, barW);
    northBar.position.set(midX, y, minZ + barW * 0.5);
    southBar.scale.set(spanX, barH, barW);
    southBar.position.set(midX, y, maxZ - barW * 0.5);
    const innerZ = Math.max(0.01, spanZ - 2 * barW);
    eastBar.scale.set(barW, barH, innerZ);
    eastBar.position.set(maxX - barW * 0.5, y, midZ);
    westBar.scale.set(barW, barH, innerZ);
    westBar.position.set(minX + barW * 0.5, y, midZ);
    this.opticsMarker.visible = true;
    this._opticsMarkerSeat = slot.code || null;
  }

  _text() {
    return L5_STAGE_TEXT[this.lang] || L5_STAGE_TEXT.en;
  }

  _buildReplayGuide(wrap) {
    // One projected locator, with the same track sequence used by the mover.
    // Keep the annotation out of the scene geometry and the camera fit.
    const layer = document.createElement("div");
    layer.className = "rs-l5-guide";
    layer.setAttribute("aria-hidden", "true");
    layer.hidden = true;
    layer.innerHTML =
      '<svg width="100%" height="100%"><polyline class="route-edge"/><polyline class="route-line"/>' +
      '<circle class="route-dot is-start" r="4" hidden/><circle class="route-dot is-end" r="4" hidden/></svg>' +
      '<span class="rs-l5-locator"><span></span></span>';
    wrap.appendChild(layer);
    const pin = layer.querySelector(".rs-l5-locator");
    const startDot = layer.querySelector(".route-dot.is-start");
    const endDot = layer.querySelector(".route-dot.is-end");
    this.guide = {
      layer,
      pin,
      label: pin.firstElementChild,
      lines: layer.querySelectorAll("polyline"),
      startDot,
      endDot,
    };
  }

  _updateReplayGuide() {
    const guide = this.guide;
    if (!guide) return;
    const step = this._currentStep();
    const { layer, pin, label, lines, startDot, endDot } = guide;
    const isOptics = this._isOptics();
    const ho = step?.maglev_handoff;
    const isHandling = Boolean(isOptics && !ho && (step?.kind === "handling" || step?.action === "arm_transfer"));
    const routeKind = ho ? "maglev" : isHandling ? "none" : "station";
    if (step) layer.dataset.routeKind = routeKind;
    else delete layer.dataset.routeKind;

    if (step && (guide.step !== step || guide.lang !== this.lang)) {
      guide.step = step;
      guide.lang = this.lang;
      guide.route = [];
      if (ho) {
        const tiles = this._findHandoffTiles(ho) || [];
        for (const key of tiles) {
          const tile = this.tileMap.get(key);
          if (!tile) {
            guide.route = [];
            break;
          }
          guide.route.push(new Vector3(tile.x, L5_SEAT_H_M, tile.z));
        }
      }

      if (isHandling) {
        label.textContent = "";
      } else {
        const slot =
          (isOptics ? this._resolveOpticsSlot(step)?.slot : null) ||
          this.slotByAsset.get(step.asset)?.slot;
        const title = ho
          ? `${ho.src_island} \u2192 ${ho.dst_island}`
          : slot?.code || step.seat || step.island || "";
        label.textContent =
          guide.parked || (isOptics && ho && step.carrier_id) ? `${step.carrier_id} \u00b7 ${title}` : title;
      }

      if (guide.parked) {
        guide.otherId = Object.keys(step.before).find((id) => id !== step.carrier_id);
        guide.parked.firstElementChild.textContent = `${guide.otherId} \u00b7 ${step.before[guide.otherId]}`;
        guide.layer.dataset.plate = step.carrier_id;
      }
    } else if (!step) {
      guide.step = null;
      guide.route = [];
      label.textContent = "";
    }

    const visible = Boolean(
      step &&
        !isHandling &&
        !this._camTween &&
        this.loadState.stage1Ready &&
        (isOptics ? this.cameraMode !== "device" || Boolean(ho) : this.cameraMode !== "device"),
    );
    if (layer.hidden !== !visible) layer.hidden = !visible;
    if (!visible) {
      for (const line of lines) line.setAttribute("points", "");
      if (startDot) startDot.hidden = true;
      if (endDot) endDot.hidden = true;
      if (pin) pin.hidden = true;
      guide.drawnRoute = null;
      return;
    }

    this.camera.updateMatrixWorld();
    const { clientWidth: w, clientHeight: h } = this.canvas;
    const project = (point) => {
      const v = point.clone().project(this.camera);
      if (!Number.isFinite(v.x + v.y + v.z) || Math.abs(v.z) > 1) return null;
      return [((1 + v.x) * w) / 2, ((1 - v.y) * h) / 2];
    };
    const drawRoute = Boolean(
      guide.route.length >= 2 &&
        (this.cameraMode === "panorama" || guide.parked || (isOptics && Boolean(ho))),
    );
    // Moving the carrier does not require re-projecting an unchanged track.
    if (
      guide.route !== guide.drawnRoute ||
      guide.drawRoute !== drawRoute ||
      guide.mode !== this.cameraMode ||
      guide.width !== w ||
      guide.height !== h ||
      !guide.view?.equals(this.camera.matrixWorldInverse) ||
      !guide.projection?.equals(this.camera.projectionMatrix)
    ) {
      const projected = drawRoute ? guide.route.map(project) : [];
      const valid = projected.length >= 2 && projected.every(Boolean);
      const points = valid ? projected.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ") : "";
      for (const line of lines) line.setAttribute("points", points);
      if (startDot && endDot) {
        if (valid) {
          const [sx, sy] = projected[0];
          const [ex, ey] = projected[projected.length - 1];
          startDot.setAttribute("cx", sx.toFixed(1));
          startDot.setAttribute("cy", sy.toFixed(1));
          endDot.setAttribute("cx", ex.toFixed(1));
          endDot.setAttribute("cy", ey.toFixed(1));
          startDot.hidden = false;
          endDot.hidden = false;
        } else {
          startDot.hidden = true;
          endDot.hidden = true;
        }
      }
      guide.drawnRoute = guide.route;
      guide.drawRoute = drawRoute;
      guide.mode = this.cameraMode;
      guide.width = w;
      guide.height = h;
      (guide.view ??= new Matrix4()).copy(this.camera.matrixWorldInverse);
      (guide.projection ??= new Matrix4()).copy(this.camera.projectionMatrix);
    }

    const station = this.midStations.get(step.asset);
    const aim = station?.spec.camera_closeup?.target;
    const carrier = this.carrierPlates.get(step.carrier_id)?.mesh;
    let anchor = null;
    if (ho) {
      if (carrier?.parent) {
        anchor = carrier.getWorldPosition(new Vector3());
      } else if (isOptics && this.opticsMover?.group.visible) {
        anchor = this.opticsMover.group.getWorldPosition(new Vector3());
        anchor.y = L5_SEAT_H_M;
      }
    } else if (aim) {
      anchor = new Vector3(...aim);
    } else if (isOptics) {
      anchor = this._resolveOpticsStationAnchor(step);
    }
    const pos = anchor && project(anchor);
    const hidePin = !pos || !label.textContent || pos[0] < 44 || pos[0] > w - 44 || pos[1] < 60 || pos[1] > h - 52;
    if (pin.hidden !== hidePin) pin.hidden = hidePin;
    if (!pin.hidden) {
      pin.style.transform = `translate(${pos[0]}px, ${pos[1]}px)`;
      pin.classList.toggle("is-below", pos[1] < 96);
    }
    if (guide.parked) {
      const other = guide.otherId;
      const point = project(this.carrierPlates.get(other).mesh.getWorldPosition(new Vector3()));
      const otherPin = guide.parked;
      const offscreen = !point || point[0] < 40 || point[0] > w - 40 || point[1] < 50 || point[1] > h - 50;
      if (otherPin.hidden !== offscreen) otherPin.hidden = offscreen;
      if (!offscreen) {
        otherPin.style.transform = `translate(${point[0]}px, ${point[1]}px)`;
        const close = pos && Math.abs(pos[0] - point[0]) < 125 && Math.abs(pos[1] - point[1]) < 45;
        otherPin.classList.toggle("is-below", close ? !pin.classList.contains("is-below") : point[1] < 96);
      }
    }
  }

  _buildCleanCameraBar(showGuide) {
    if (!this.overlayRoot) return;
    const wrap = document.createElement("div");
    wrap.className = "rs-l5-overlay";
    wrap.setAttribute("data-l5-overlay", "true");
    if (showGuide) this._buildReplayGuide(wrap);

    const camBar = document.createElement("div");
    camBar.className = "rs-l5-cam-bar";
    camBar.setAttribute("role", "group");
    // Keep the nodes stable across step and language changes for keyboard focus.
    for (const mode of ["panorama", "island", "device", "auto"]) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "rs-l5-cam-btn";
      if (mode === "auto") {
        button.dataset.l5Auto = "1";
        button.classList.add("rs-l5-cam-auto");
        button.addEventListener("click", () => this.setAutoCamera(!this.autoCamera));
      } else {
        button.dataset.l5Cam = mode;
        button.addEventListener("click", () => this.setCameraMode(mode, { manual: true }));
      }
      camBar.appendChild(button);
    }
    wrap.appendChild(camBar);

    const loadBar = document.createElement("div");
    loadBar.className = "rs-l5-load-bar";
    loadBar.setAttribute("data-l5-load-bar", "true");
    loadBar.setAttribute("role", "progressbar");
    loadBar.setAttribute("aria-valuemin", "0");
    loadBar.setAttribute("aria-valuemax", "100");
    loadBar.setAttribute("aria-valuenow", "0");
    loadBar.hidden = true;
    loadBar.innerHTML =
      `<span class="rs-l5-load-text"></span>` +
      `<div class="rs-l5-load-track"><div class="rs-l5-load-fill"></div></div>`;
    wrap.appendChild(loadBar);

    this.overlayRoot.appendChild(wrap);
    this.overlayWrap = wrap;
    this.camBarEl = camBar;
    this.loadBarEl = loadBar;
    this.loadBarTextEl = loadBar.querySelector(".rs-l5-load-text");
    this.loadBarFillEl = loadBar.querySelector(".rs-l5-load-fill");
    this._renderCameraBar();
  }

  _updateLoadBar(label, progress, { visible = true, done = false } = {}) {
    const pct = Math.max(0, Math.min(100, Math.round((Number(progress) || 0) * 100)));
    this.loadState.progress = Math.round(clamp01(progress) * 1000) / 1000;
    if (!this.loadBarEl) return;
    if (this._loadHideTimer) {
      globalThis.clearTimeout?.(this._loadHideTimer);
      this._loadHideTimer = null;
    }
    if (this.loadBarTextEl) {
      this.loadBarTextEl.textContent = `${label} (${pct}%)`;
    }
    if (this.loadBarFillEl) {
      this.loadBarFillEl.style.width = `${pct}%`;
    }
    this.loadBarEl.setAttribute("aria-valuenow", String(pct));
    if (done) {
      this.loadBarEl.classList.add("is-done");
      this._loadHideTimer = globalThis.setTimeout?.(() => {
        if (this.loadBarEl) this.loadBarEl.hidden = true;
      }, 320);
    } else if (visible) {
      this.loadBarEl.classList.remove("is-done");
      this.loadBarEl.hidden = false;
    } else {
      this.loadBarEl.hidden = true;
    }
  }

  _renderCameraBar() {
    if (!this.camBarEl) return;
    const t = this._text();
    this.camBarEl.setAttribute("aria-label", t.camLabel);
    const labels = {
      panorama: t.camPanorama,
      island: this.variantName === "dispatch" ? (this.lang === "zh" ? "交接点俯视" : "Dock view") : t.camIsland,
      device: t.camDevice,
      auto: this.autoCamera ? t.autoCamOn : t.autoCamOff,
    };
    for (const button of this.camBarEl.children) {
      const mode = button.dataset.l5Cam || "auto";
      button.hidden = this.variantName === "dispatch" && (mode === "auto" || mode === "device");
      const active = mode === "auto" ? this.autoCamera : this.cameraMode === mode;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
      if (button.textContent !== labels[mode]) button.textContent = labels[mode];
    }
  }

  setLang(lang) {
    const next = lang === "zh" ? "zh" : "en";
    if (next === this.lang) return;
    this.lang = next;
    this._renderCameraBar();
  }

  _isHidden() {
    return Boolean(this.canvas?.hidden) || Boolean(globalThis.document?.hidden);
  }

  _isSimulationActive() {
    return Boolean(this.playing) && !this.frozen;
  }

  setPlaying(isPlaying, speed = 1) {
    const wasActive = this._isSimulationActive();
    this.playing = Boolean(isPlaying);
    const parsedSpeed = Number(speed);
    this.playbackSpeed = Number.isFinite(parsedSpeed) && parsedSpeed > 0 ? parsedSpeed : 1;
    if (this.playing) this.frozen = false;
    const nowActive = this._isSimulationActive();
    if (!nowActive || !wasActive) {
      this._lastSimMs = null;
    }
    if (wasActive && !nowActive && this._renderMoving && !this._camTween) {
      this.renderFrame();
    }
  }

  setVariant(variantName, { stepIndex = 0, immediate = true } = {}) {
    if (!this.replayData?.variants?.[variantName]) return;
    this.variantName = variantName;
    this.activeVariant = this.replayData.variants[variantName];
    return this.applyStep(stepIndex, { immediate });
  }

  setFreeze(flag) {
    const wasActive = this._isSimulationActive();
    this.frozen = Boolean(flag);
    const nowActive = this._isSimulationActive();
    if (!nowActive || !wasActive) {
      this._lastSimMs = null;
    }
    if (wasActive && !nowActive && this._renderMoving && !this._camTween) {
      this.renderFrame();
    }
  }

  setPhase(phase, { bgTime = null, updateShadow = true } = {}) {
    this.stepPhase = clamp01(phase);
    if (typeof bgTime === "number" && Number.isFinite(bgTime)) {
      this.bgTimeSec = bgTime;
    }
    this._lastSimMs = null;
    this._evaluateCurrentFrame({ updateShadow });
    this.renderFrame();
  }

  setBgTime(sec) {
    this.bgTimeSec = Number(sec) || 0;
    this._lastSimMs = null;
    this._updateBackgroundMovers(this.bgTimeSec);
    this.lighting?.invalidate?.();
    this.renderFrame();
  }

  async _loadGlb(url) {
    return this.loader.loadAsync(url);
  }

  async init({
    assetsBaseUrl = "assets/l5-hall",
    replayData = null,
    variantName = "adaptive",
    onStage1Ready = null,
  } = {}) {
    if (this.ready || this.disposed) return;
    const tInitStart = globalThis.performance?.now?.() ?? Date.now();
    this._streamDonePromise = new Promise((resolve) => {
      this._resolveStreamDone = resolve;
    });
    this.loadState = {
      stage1Ready: false,
      streamingComplete: false,
      streamState: "stage1_core",
      loadedCount: 0,
      totalCount: 1,
      progress: 0.02,
      stage1FirstFrameMs: null,
      streamCompleteMs: null,
    };
    this._updateLoadBar(this._text().loadCore, 0.02, { visible: true, done: false });

    await MeshoptDecoder.ready;
    if (this.disposed) return;
    const base = assetsBaseUrl.replace(/\/+$/, "");
    this.assetsBaseUrl = base;

    const [layout, kinematics, hallPartsManifest, lodManifest] = await Promise.all([
      fetch("./models/workcells/l5_biofoundry_hall/l5_hall_mother_layout.json", { cache: "no-cache" }).then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status} layout`);
        return r.json();
      }),
      fetch("./models/workcells/l5_biofoundry_hall/l5_station_kinematics.json", { cache: "no-cache" }).then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status} kinematics`);
        return r.json();
      }),
      fetch(`${base}/workcells/l5_biofoundry_hall/l5_hall_parts.json`, { cache: "no-cache" }).then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status} hall-parts manifest`);
        return r.json();
      }),
      fetch(`${base}/workcells/l5_biofoundry_hall/l5_lods.json`, { cache: "no-cache" }).then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status} lods manifest`);
        return r.json();
      }),
    ]);

    if (this.disposed) return;
    this.layout = layout;
    this.kinematics = kinematics;
    this.hallPartsManifest = hallPartsManifest;
    this.lodManifest = lodManifest;
    this.replayData = replayData;
    const fallbackVariant = replayData?.variants?.adaptive
      ? "adaptive"
      : replayData?.variants?.optics
        ? "optics"
        : "adaptive";
    this.variantName = replayData?.variants?.[variantName] ? variantName : fallbackVariant;
    this.activeVariant = replayData?.variants?.[this.variantName] || replayData;
    this.tileMap = buildTileCoordinateMap(layout);

    this.islands = layout.zones.flatMap((z) => z.islands);
    this.slotByCode.clear();
    for (const isl of this.islands) {
      this.islandById.set(isl.id, isl);
      for (const slot of isl.slots) {
        if (slot.code) this.slotByCode.set(slot.code, { island: isl, slot });
        if (!this.slotByAsset.has(slot.asset) || slot.campaign_b_replay) {
          this.slotByAsset.set(slot.asset, { island: isl, slot });
        }
      }
    }
    for (const dev of replayData?.layout?.devices || []) {
      this.deviceToAsset.set(dev.device_id, dev.asset);
    }

    const railEntries = Object.entries(MODULAR_RAIL_PARTS);
    const benchEntries = hallPartsManifest.benches || [];
    const farIds = Object.keys(lodManifest.far_islands || {});
    const stationEntries = Object.entries(kinematics.stations || {});
    const midIslands = new Set(stationEntries.map(([, st]) => st.island));

    const firstStep = this.activeVariant?.steps?.[0] || null;
    const firstStepIsland =
      firstStep?.island ||
      (this._isOptics() ? firstStep?.maglev_handoff?.src_island : null) ||
      null;
    const priorityIsland =
      (firstStepIsland && this.islandById.has(firstStepIsland) ? firstStepIsland : null) ||
      (this.islandById.has("A2") ? "A2" : farIds[0] || "A2");
    const stage1FarIds = farIds.filter((iid) => iid === priorityIsland);
    const stage2FarIds = farIds.filter((iid) => iid !== priorityIsland);
    const stage1Stations = stationEntries.filter(([, st]) => st.island === priorityIsland);
    const stage2Stations = stationEntries.filter(([, st]) => st.island !== priorityIsland);
    const extraCarrierTypes = MAGLEV_CARRIER_TYPES.filter((ct) => ct !== "microplate_96");

    const totalAssets =
      10 + // track base, stator, mover, carriage, 4-seat deck, 6-seat dual deck, seat, xArm 6, xArm 6 gripper, manual table
      1 + // sbs96 plate
      extraCarrierTypes.length +
      railEntries.length +
      benchEntries.length +
      1 + // 6 PF400 arms assembly
      farIds.length +
      stationEntries.length;
    this.loadState.totalCount = totalAssets;
    this.loadState.loadedCount = 0;

    const bumpProgress = (stageKey) => {
      if (this.disposed) return;
      this.loadState.loadedCount = Math.min(totalAssets, this.loadState.loadedCount + 1);
      const frac = this.loadState.loadedCount / Math.max(1, totalAssets);
      const label = stageKey === "stream" ? this._text().loadStream : this._text().loadCore;
      this._updateLoadBar(label, frac, { visible: true, done: false });
    };
    const trackCore = (promise) =>
      promise.then((val) => {
        bumpProgress("core");
        return val;
      });
    const trackStream = (promise) =>
      promise.then((val) => {
        bumpProgress("stream");
        return val;
      });

    // STAGE 1: Load critical core hall hardware + 4 SBS carriers + 6 modular rails + 13 benches + active island
    const [
      trackBaseGltf,
      statorGltf,
      moverGltf,
      carriageGltf,
      deckGltf,
      dualArmDeckGltf,
      seatGltf,
      xarm6Gltf,
      xarm6GripperGltf,
      manualTableGltf,
      sbs96Template,
      extraCarrierArr,
      railPartsArr,
      benchGltfs,
      stage1FarGltfs,
      stage1MidGltfs,
    ] = await Promise.all([
      trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/l5_maglev_track_base_tile.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/l5_lod_maglev_stator.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/l5_lod_maglev_mover.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/shared/rail_carriage.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/shared/dna_empty_deck.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/shared/l5_dual_arm_6seat_deck.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/shared/dna_empty_seat.glb`)),
      trackCore(this._loadGlb(`${base}/xarm6.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/xarm6_parallel_gripper.glb`)),
      trackCore(this._loadGlb(`${base}/workcells/shared/maglev_manual_table.glb`)),
      trackCore(loadSbs96TemplateFromUrl(this.loader, `${base}/sbs96-standard.glb`)),
      Promise.all(
        extraCarrierTypes.map(async (ct) => [
          ct,
          (await trackCore(this._loadGlb(this._resolveCarrierModelUrl(ct)))).scene,
        ]),
      ),
      Promise.all(
        railEntries.map(async ([partName]) => [
          partName,
          (await trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/l5_lod_${partName}.glb`))).scene,
        ]),
      ),
      Promise.all(
        benchEntries.map(async (b) => {
          const fname = b.model.split("/").pop();
          return [b, (await trackCore(this._loadGlb(`${base}/workcells/l5_biofoundry_hall/${fname}`))).scene];
        }),
      ),
      Promise.all(
        stage1FarIds.map(async (iid) => {
          const sub = lodManifest.far_islands[iid].file.replace(/^models\//, "");
          return [iid, (await trackCore(this._loadGlb(`${base}/${sub}`))).scene];
        }),
      ),
      Promise.all(
        stage1Stations.map(async ([aid, st]) => {
          const sub = st.mid_glb.replace(/^models\//, "");
          return [aid, st, (await trackCore(this._loadGlb(`${base}/${sub}`))).scene];
        }),
      ),
    ]);

    if (this.disposed) return;
    this.sbs96Template = sbs96Template;
    this.carrierTemplates.set("microplate_96", sbs96Template);
    this._carrierSharedMat = new MeshStandardMaterial({
      vertexColors: true,
      metalness: 0.22,
      roughness: 0.42,
    });
    for (const [ct, cScene] of extraCarrierArr) {
      // Bake multi-node SBS rack GLBs (up to 537 nodes) once into 1 compact centered vertex-colored geometry
      // so every clone on movers, PF400 TCP, and 2x2 carriage decks costs 1 draw call and 1 scene node.
      const mergedGeo = mergeSceneToSingleVertexColorGeometry(cScene, { alignBottomToY: 0 });
      mergedGeo.computeBoundingBox();
      if (mergedGeo.boundingBox) {
        const c = mergedGeo.boundingBox.getCenter(new Vector3());
        mergedGeo.translate(-c.x, 0, -c.z);
        mergedGeo.computeBoundingBox();
        mergedGeo.computeBoundingSphere();
      }
      this.carrierTemplates.set(ct, { geometry: mergedGeo, material: this._carrierSharedMat });
    }

    // Mount 252 legged Blender maglev track base tiles (0..0.122 m) + 252 stators (seat=0.206 m) + 6 dock highlights
    this.maglev = buildMaglevSystem(layout, {
      statorScene: statorGltf.scene,
      moverScene: moverGltf.scene,
      trackBaseScene: trackBaseGltf.scene,
      statorTopY: L5_STATOR_TOP_Y_M,
      includeStaticMovers: false,
    });
    this.hallRoot.add(this.maglev.group);

    // Mount all 13 legged Blender island workbenches (y=0.000..0.175 m)
    for (const [bSpec, bScene] of benchGltfs) {
      bScene.name = `l5_bench_${bSpec.id}`;
      bScene.position.set(bSpec.position[0], bSpec.position[1], bSpec.position[2]);
      bScene.rotation.y = Number(bSpec.yaw || 0);
      this.benchesGroup.add(bScene);
    }

    // Mount east manual table ([6.3, 0, 0])
    this.manualTableObj = manualTableGltf.scene;
    this.manualTableObj.name = "l5_east_manual_table";
    const mtPos = hallPartsManifest.manual_table?.position || [6.3, 0, 0];
    this.manualTableObj.position.set(mtPos[0], mtPos[1], mtPos[2]);
    this.manualTableObj.rotation.y = Number(hallPartsManifest.manual_table?.yaw || 0);
    this.hallRoot.add(this.manualTableObj);

    // Mount 6 variable-length modular rails (y=0.000..0.110 m)
    const railParts = Object.fromEntries(railPartsArr);
    const railSpecs = this.islands.map((isl) => ({
      id: isl.id,
      start: isl.rail.start,
      end: isl.rail.end,
      targetLengthM: Number(isl.rail.length),
    }));
    this.railBuilt = buildInstancedModularRails(railParts, railSpecs);
    this.hallRoot.add(this.railBuilt.group);

    const mountFarIsland = (iid, farScene) => {
      const isl = this.islandById.get(iid);
      farScene.name = `l5_far_island_${iid}`;
      farScene.position.set(Number(isl?.center_x ?? 0), 0, 0);
      this.hallRoot.add(farScene);
      this.farIslandRoots.set(iid, farScene);
      this._hideReplacedFarNodes();
      if (this._isOptics() && this.loadState.stage1Ready) {
        const curStep = this._currentStep();
        if (curStep && !this._isOpticsTransportStep(curStep)) {
          const curSlot = this._resolveOpticsSlot(curStep);
          if (curSlot?.island?.id === iid && !this.midStations.has(curStep.asset)) {
            this._ensureFarNodeVisible(iid, curSlot.slot.code);
          }
        }
      }
      if (this.loadState.stage1Ready) {
        this.lighting.mark(farScene, true);
      }
    };

    for (const [iid, farScene] of stage1FarGltfs) {
      mountFarIsland(iid, farScene);
    }
    for (const [aid, stSpec, midScene] of stage1MidGltfs) {
      this._mountArticulatedStation(aid, stSpec, midScene);
    }

    // Assemble 6 REAL articulated carriages (A1/A2/C1/C2 dual-arm 6-seat PF400 + xArm 6; B1/D1 single-arm 4-seat PF400)
    await this._mountSixPf400Arms(base, carriageGltf.scene, deckGltf.scene, seatGltf.scene, {
      dualArmDeckTemplate: dualArmDeckGltf.scene,
      xarm6Template: xarm6Gltf.scene,
      xarm6GripperTemplate: xarm6GripperGltf.scene,
    });
    if (this.disposed) return;
    bumpProgress("core");

    // Mount collision-free companion carriers on the 2x2 carriage decks
    if (this.variantName !== "dispatch" && !this._isOptics()) this._mountCompanionCarriers();

    // Calibrate handoff orientations for Stage 1 mounted stations & all 6 docks
    this._calibrateHandoffOrientations();

    // Mount main campaign maglev mover + 6 mixed 4-format cruising background movers
    this._mountMovers(moverGltf.scene);

    if (!this.dispatchMovers && !this.opticsMover) {
      this.quarantinePad = buildQuarantineFrameMesh();
      this.hallRoot.add(this.quarantinePad);
    }

    // Attach StageLighting studio profile with full hall bounds so Stage 2 streaming causes zero shadow pop
    const hallLenX = Number(layout.hall?.length_x ?? 14.2);
    const hallWidZ = Number(layout.hall?.width_z ?? 15.1);
    const initialBounds = new Box3(
      new Vector3(-hallLenX * 0.5, 0.0, -hallWidZ * 0.5),
      new Vector3(hallLenX * 0.5, 2.4, hallWidZ * 0.5),
    );
    this.lighting.attach({
      kind: "loop",
      model: this.hallRoot,
      bounds: initialBounds,
    });
    this.lighting.invalidate();

    // Render Stage 1 interactive first frame immediately (single shadow bake; defer loop shadow ticks until Stage 2 finishes)
    this.currentStepIndex = 0;
    this.stepPhase = this.dispatchMovers ? 1 : this._isOptics() ? 0 : 0.52;
    this._evaluateCurrentFrame({ updateShadow: true });
    const stage1CamMode = this._isOptics() ? this._autoCameraModeForStep(this._currentStep()) : "panorama";
    this.setCameraMode(stage1CamMode, { immediate: true, manual: false });

    const tStage1 = globalThis.performance?.now?.() ?? Date.now();
    this.loadState.stage1Ready = true;
    this.loadState.streamState = "stage2_streaming";
    this.loadState.stage1FirstFrameMs = Math.round(tStage1 - tInitStart);
    onStage1Ready?.(this);

    // STAGE 2: Stream remaining 5 Far islands and remaining Mid articulated instruments in parallel
    // while updating the smooth progress bar live (avoid per-GLB synchronous software-WebGL render stalls).
    await Promise.all([
      ...stage2FarIds.map(async (iid) => {
        const sub = lodManifest.far_islands[iid].file.replace(/^models\//, "");
        const gltf = await trackStream(this._loadGlb(`${base}/${sub}`));
        if (this.disposed) return;
        mountFarIsland(iid, gltf.scene);
      }),
      ...stage2Stations.map(async ([aid, st]) => {
        const sub = st.mid_glb.replace(/^models\//, "");
        const gltf = await trackStream(this._loadGlb(`${base}/${sub}`));
        if (this.disposed) return;
        this._mountArticulatedStation(aid, st, gltf.scene);
      }),
    ]);

    if (this.disposed) return;

    // Finalize handoff calibration across all 23 stations + 6 docks and refresh StageLighting shadow map once
    // (Stage 1 already attached StageLighting with exact full-hall bounds and Stage 2 marked nodes incrementally).
    this._calibrateHandoffOrientations();
    this.hallRoot.updateMatrixWorld(true);
    this.lighting.invalidate();

    const tDone = globalThis.performance?.now?.() ?? Date.now();
    this.loadState.loadedCount = totalAssets;
    this.loadState.streamingComplete = true;
    this.loadState.streamState = "complete";
    this.loadState.streamCompleteMs = Math.round(tDone - tInitStart);
    this._updateLoadBar(this._text().loadStream, 1, { visible: false, done: true });

    this.ready = true;
    this._resolveStreamDone?.();
    this._resolveStreamDone = null;

    // Finish streaming without overwriting a camera already adjusted during loading.
    this._evaluateCurrentFrame({ updateShadow: true });
    await this._syncCarrierPayloadForStep(this._currentStep());
    if (this.disposed) return;
    if (!this._userOrbit && this.autoCamera) {
      const readyCamMode = this._isOptics() ? this._autoCameraModeForStep(this._currentStep()) : "panorama";
      this.setCameraMode(readyCamMode, { immediate: true, manual: false });
    } else {
      this.renderFrame();
    }
    this._startLoop();
  }

  getLoadState() {
    return { ...this.loadState };
  }

  waitUntilStreamComplete() {
    return this._streamDonePromise;
  }

  _mountArticulatedStation(assetId, stSpec, srcScene) {
    const slotInfo = this.slotByAsset.get(assetId);
    if (!slotInfo) return;
    const { slot } = slotInfo;
    const inst = srcScene.clone(true);
    if (stSpec.up_axis === "Z") {
      inst.rotation.x = -Math.PI / 2;
    }
    const off = stSpec.model_center_offset_m;
    if (Array.isArray(off) && off.length === 3) {
      inst.position.set(Number(off[0]), Number(off[1]), Number(off[2]));
    } else {
      inst.updateMatrixWorld(true);
      const b = new Box3().setFromObject(inst);
      const c = b.getCenter(new Vector3());
      inst.position.set(-c.x, -b.min.y, -c.z);
    }

    const wrapper = new Group();
    wrapper.name = `l5_mid_${stSpec.slot_code}_${assetId}`;
    wrapper.add(inst);
    wrapper.position.set(Number(slot.position[0]), Number(stSpec.base_y_m), Number(slot.position[2]));
    wrapper.rotation.y = Number(slot.yaw || 0);
    this.hallRoot.add(wrapper);

    // Cache exact rest transforms for every referenced movable node
    const restNodes = new Map();
    const allMotions = [...(stSpec.access_motions || []), ...(stSpec.process_motions || [])];
    for (const m of allMotions) {
      if (!m?.node || restNodes.has(m.node)) continue;
      const node = inst.getObjectByName(m.node);
      if (!node) continue;
      restNodes.set(m.node, {
        node,
        restPos: node.position.clone(),
        restQuat: node.quaternion.clone(),
        restVisible: node.visible,
      });
    }

    // Create seatAnchor attached to parent_node at open/handoff world pose so physical plates ride moving trays
    const seatAnchor = new Group();
    seatAnchor.name = `l5_seat_${assetId}`;
    const seatSpec = stSpec.plate_seat || {};
    const targetWorldArr =
      seatSpec.handoff_mode === "extended_handoff_seat"
        ? seatSpec.handoff_world_m || seatSpec.open_world_m
        : seatSpec.open_world_m || seatSpec.handoff_world_m;

    const dummyPlateNodes = collectStationDummyNodes(assetId, inst);
    const record = {
      asset: assetId,
      island: stSpec.island,
      slotCode: stSpec.slot_code,
      slotYaw: Number(slot.yaw || 0),
      wrapper,
      inst,
      spec: stSpec,
      restNodes,
      seatAnchor,
      seatParentNode: null,
      graspLocalQuat: null,
      alignedLocalQuat: null,
      gripMode: "landscape",
      gripOpenM: PF400_LANDSCAPE_OPEN_M,
      gripClosedM: PF400_LANDSCAPE_CLOSED_M,
      tcpPlateYawOffsetRad: 0,
      dummyPlateNodes,
      dummyPlateNode: dummyPlateNodes[0] || null,
    };

    // Temporarily put instrument into open pose (access = 1.0) to calibrate seatAnchor inside parent_node
    this._applyStationMotionPhase(record, 0.16);
    wrapper.updateMatrixWorld(true);

    const parentName = seatSpec.parent_node;
    const parentNode = parentName ? inst.getObjectByName(parentName) : null;
    let targetWorld =
      Array.isArray(targetWorldArr) && targetWorldArr.length === 3
        ? new Vector3(
            Number(targetWorldArr[0]),
            Number(targetWorldArr[1]),
            Number(targetWorldArr[2]),
          )
        : null;
    if (assetId === "vacuum_concentrator") {
      const basketNode = inst.getObjectByName("genevac_mivac2__basket_left");
      const plate0Node = inst.getObjectByName("genevac_mivac2__plate_0");
      if (basketNode) {
        const basketBox = new Box3().setFromObject(basketNode);
        const plate0Box = plate0Node ? new Box3().setFromObject(plate0Node) : null;
        if (!basketBox.isEmpty()) {
          const basketCenter = basketBox.getCenter(new Vector3());
          const floorY =
            plate0Box && !plate0Box.isEmpty() ? plate0Box.min.y : basketBox.min.y + 0.00274;
          targetWorld = new Vector3(basketCenter.x, floorY, basketCenter.z);
        }
      }
    }
    if (targetWorld) {
      const desiredWorldQuat = new Quaternion().setFromAxisAngle(
        new Vector3(0, 1, 0),
        Number(slot.yaw || 0) + (seatSpec.long_axis === "z" ? Math.PI / 2 : 0),
      );
      if (parentNode) {
        const parentInv = parentNode.matrixWorld.clone().invert();
        const localPos = targetWorld.clone().applyMatrix4(parentInv);
        const parentWorldQuat = new Quaternion();
        parentNode.getWorldQuaternion(parentWorldQuat);
        seatAnchor.position.copy(localPos);
        seatAnchor.quaternion.copy(parentWorldQuat).invert().multiply(desiredWorldQuat);
        parentNode.add(seatAnchor);
        record.seatParentNode = parentNode;
      } else {
        seatAnchor.position.copy(wrapper.worldToLocal(targetWorld.clone()));
        seatAnchor.rotation.y = seatSpec.long_axis === "z" ? Math.PI / 2 : 0;
        wrapper.add(seatAnchor);
      }
      record.alignedLocalQuat = seatAnchor.quaternion.clone();
      record.graspLocalQuat = seatAnchor.quaternion.clone();
    }

    // Reset station back to clean rest pose
    this._resetStationNodes(record);
    this._setStationDummiesVisible(record, false);
    this.midStations.set(assetId, record);
    this._hideFarNodeForSlot(stSpec.island, stSpec.slot_code || slot.code);
    if (this.loadState.stage1Ready) {
      this.lighting.mark(wrapper, true);
    }
  }

  _hideFarNodeForSlot(islandId, slotCode) {
    if (!islandId || !slotCode) return;
    const farScene = this.farIslandRoots.get(islandId);
    if (!farScene) return;
    const node = farScene.getObjectByName(slotCode);
    if (node) node.visible = false;
  }

  _hideReplacedFarNodes() {
    for (const stRec of this.midStations.values()) {
      const slotCode = stRec.spec?.slot_code || this.slotByAsset.get(stRec.asset)?.slot?.code;
      this._hideFarNodeForSlot(stRec.island, slotCode);
    }
  }

  _calibrateHandoffOrientations() {
    const tmpQ = new Quaternion();
    const parentQ = new Quaternion();
    const xAxis = new Vector3();
    const upY = new Vector3(0, 1, 0);

    const horizontalYawQuatFromTcp = (armRec) => {
      armRec.carriageRoot.updateMatrixWorld(true);
      armRec.tcpPlateAnchor.getWorldQuaternion(tmpQ);
      xAxis.set(1, 0, 0).applyQuaternion(tmpQ);
      const yaw = Math.atan2(-xAxis.z, xAxis.x);
      return new Quaternion().setFromAxisAngle(upY, yaw);
    };

    // Calibrate dock grasp yaw per island so mover-to-PF400 handoff has 0 deg orientation jump
    this.dockGraspQuat = new Map();
    for (const [islId, armRec] of this.arms.entries()) {
      const graspKf = armRec.spec?.dock_pick_place?.keyframes?.find((k) => k.phase === "grasp");
      if (graspKf) {
        this._poseArm(armRec, graspKf);
        this.dockGraspQuat.set(islId, horizontalYawQuatFromTcp(armRec));
      }
      // Also calibrate each of the 4 onboard deck_seat anchors against exact deck_seat_ik grasp orientation
      const ca = this.kinematics?.carriage_assembly || {};
    const ikArm = (armRec.isDualArm ? ca.dual_arm_6seat?.pf400_deck_seat_ik : null) || ca.deck_seat_ik?.[armRec.armAsset];
      const defaultElbow = armRec.spec?.deck_seat_elbow_by_row?.L || "neg_z_elbow";
      for (const [seatId, seatRec] of armRec.deckSeats.entries()) {
        const seatIk = ikArm?.seats?.[seatId]?.[defaultElbow];
        const seatGrasp = seatIk?.approach_waypoints?.find((k) => k.phase === "grasp");
        if (seatGrasp) {
          this._poseArm(armRec, { ...seatGrasp, rail_u: armRec.defaultRailU });
          const tcpWorldQ = horizontalYawQuatFromTcp(armRec);
          armRec.carriageRoot.getWorldQuaternion(parentQ);
          seatRec.anchor.quaternion.copy(parentQ).invert().multiply(tcpWorldQ);
        }
      }
      this._poseArmToTransitStow(armRec, armRec.defaultRailU);
    }

    // Preserve each station's true bay orientation (alignedLocalQuat) and classify dual-state PF400
    // grip mode (portrait 128 mm vs landscape 85.6 mm) + exact TCP local yaw compensation (0.00 deg jump).
    for (const stRec of this.midStations.values()) {
      if (stRec.alignedLocalQuat) {
        stRec.graspLocalQuat = stRec.alignedLocalQuat.clone();
        stRec.seatAnchor.quaternion.copy(stRec.alignedLocalQuat);
      }
      const armRec = this.arms.get(stRec.island);
      const graspKf = stRec.spec?.pf400_pick_place?.keyframes?.find((k) => k.phase === "grasp");
      if (!armRec || !graspKf) continue;

      this._applyStationMotionPhase(stRec, 0.16);
      stRec.wrapper.updateMatrixWorld(true);
      this._poseArm(armRec, graspKf);
      const tcpWorldQ = horizontalYawQuatFromTcp(armRec);

      xAxis.set(1, 0, 0).applyQuaternion(tcpWorldQ);
      const graspYaw = Math.atan2(-xAxis.z, xAxis.x);

      stRec.seatAnchor.getWorldQuaternion(tmpQ);
      xAxis.set(1, 0, 0).applyQuaternion(tmpQ);
      const alignedYaw = Math.atan2(-xAxis.z, xAxis.x);

      const rawDelta = normalizeAngleRad(alignedYaw - graspYaw);
      const absModPi = Math.abs(((rawDelta % Math.PI) + Math.PI) % Math.PI);
      const acuteDiff = Math.min(absModPi, Math.PI - absModPi);
      if (acuteDiff > Math.PI / 4) {
        stRec.gripMode = "portrait";
        stRec.gripOpenM = PF400_PORTRAIT_OPEN_M;
        stRec.gripClosedM = PF400_PORTRAIT_CLOSED_M;
        stRec.tcpPlateYawOffsetRad = rawDelta;
      } else {
        stRec.gripMode = "landscape";
        stRec.gripOpenM = PF400_LANDSCAPE_OPEN_M;
        stRec.gripClosedM = PF400_LANDSCAPE_CLOSED_M;
        stRec.tcpPlateYawOffsetRad = 0;
      }

      this._resetStationNodes(stRec);
      this._setStationDummiesVisible(stRec, false);
      this._poseArmToTransitStow(armRec, armRec.defaultRailU);
    }
  }

  _setStationDummiesVisible(record, visible) {
    if (!record) return;
    const list = record.dummyPlateNodes || (record.dummyPlateNode ? [record.dummyPlateNode] : []);
    for (const node of list) {
      if (node) node.visible = Boolean(visible);
    }
  }

  _resetStationNodes(record) {
    for (const info of record.restNodes.values()) {
      info.node.position.copy(info.restPos);
      info.node.quaternion.copy(info.restQuat);
      info.node.visible = info.restVisible;
    }
  }

  _applyStationMotionPhase(record, phase) {
    this._resetStationNodes(record);
    const evalRes = evaluateStationMotions(record.spec, phase);
    const axisVec = new Vector3();
    const deltaQ = new Quaternion();
    for (const act of evalRes.actions) {
      const info = record.restNodes.get(act.node);
      if (!info) continue;
      if (act.channel === "translate") {
        axisVec.set(Number(act.axis[0]), Number(act.axis[1]), Number(act.axis[2]));
        info.node.position.addScaledVector(axisVec, act.value);
      } else if (act.channel === "rotate") {
        axisVec.set(Number(act.axis[0]), Number(act.axis[1]), Number(act.axis[2])).normalize();
        deltaQ.setFromAxisAngle(axisVec, act.value);
        info.node.quaternion.multiply(deltaQ);
      } else if (act.channel === "visibility") {
        info.node.visible = act.value >= 0.5;
      }
    }
    return evalRes;
  }

  async _mountSixPf400Arms(
    assetsBaseUrl,
    carriageTemplate,
    deckTemplate,
    seatTemplate,
    { dualArmDeckTemplate = null, xarm6Template = null, xarm6GripperTemplate = null } = {},
  ) {
    const loadGlbFn = (loader, url) => loader.loadAsync(url);
    const fence = Number(this.layout.spine.fence ?? 0.7);
    const ca = this.kinematics.carriage_assembly || {};
    const da = ca.dual_arm_6seat || null;
    const dualArmSet = new Set(
      Array.isArray(da?.dual_arm_islands) && da.dual_arm_islands.length
        ? da.dual_arm_islands
        : DEFAULT_DUAL_ARM_ISLANDS,
    );
    const rcOff = ca.rail_carriage?.local_offset_m || [0, 0, 0];
    const rcScale = ca.rail_carriage?.scale || [1, 1, 1];
    const dkOff = ca.deck?.local_offset_m || [0, DECK_MOUNT_Y_M, 0];
    const dkScale = ca.deck?.scale || [1, 1, DECK_SCALE_Z];
    const armOff = ca.arm?.local_offset_m || [0, ARM_MOUNT_Y_M, 0];
    const armScale = ca.arm?.scale || [1, 1, 1];
    const singleSeatSpecs = Array.isArray(ca.deck_seats) && ca.deck_seats.length
      ? ca.deck_seats
      : [
          { seat_id: "deck_seat_0", local_offset_m: [0.275, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1], plate_datum_local_m: [0.275, CARRIAGE_SEAT_H_M, -0.069] },
          { seat_id: "deck_seat_1", local_offset_m: [0.275, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1], plate_datum_local_m: [0.275, CARRIAGE_SEAT_H_M, 0.069] },
          { seat_id: "deck_seat_2", local_offset_m: [0.45, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1], plate_datum_local_m: [0.45, CARRIAGE_SEAT_H_M, -0.069] },
          { seat_id: "deck_seat_3", local_offset_m: [0.45, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1], plate_datum_local_m: [0.45, CARRIAGE_SEAT_H_M, 0.069] },
        ];
    const dualSeatSpecs = Array.isArray(da?.deck_seats) && da.deck_seats.length
      ? da.deck_seats
      : [
          ...singleSeatSpecs,
          { seat_id: "deck_seat_4", local_offset_m: [0.625, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1], plate_datum_local_m: [0.625, CARRIAGE_SEAT_H_M, -0.069] },
          { seat_id: "deck_seat_5", local_offset_m: [0.625, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1], plate_datum_local_m: [0.625, CARRIAGE_SEAT_H_M, 0.069] },
        ];
    const dualCarriageSpecs = Array.isArray(da?.rail_carriages) && da.rail_carriages.length >= 2
      ? da.rail_carriages
      : [
          { id: "front", local_offset_m: [0, 0, 0], scale: [1, 1, 1] },
          { id: "rear", local_offset_m: [0.98, 0, 0], scale: [1, 1, 1] },
        ];
    const dualDeckOff = da?.deck?.local_offset_m || [0, 0, 0];
    const dualDeckScale = da?.deck?.scale || [1, 1, 1];
    const dualFrontArmOff = da?.front_arm_local_offset_m || [0, ARM_MOUNT_Y_M, 0];
    const dualRearArmOff = da?.rear_arm_local_offset_m || [0.98, ARM_MOUNT_Y_M, 0];
    const rearGripperNodeName = da?.rear_arm_gripper_mount_node || "xarm6__j6";

    const enableShadows = (obj) => {
      obj.traverse((o) => {
        if (o.isMesh) {
          o.castShadow = true;
          o.receiveShadow = true;
        }
      });
    };

    const assembledList = await Promise.all(
      this.islands.map(async (isl) => {
        const kinIsl = this.kinematics.islands[isl.id];
        const armAsset = kinIsl?.arm_asset || isl.arm?.asset || "pf400_z1160";
        const variantKey = `${armAsset}.glb`;
        const variant = pf400VariantForKey(variantKey);
        if (!variant) throw new Error(`Unknown PF400 variant for island ${isl.id}: ${armAsset}`);
        const variantUrl = `${assetsBaseUrl}/${armAsset}.glb`;
        const { scene: armScene } = await assemblePf400Variant(this.loader, variantUrl, variant, loadGlbFn);
        return { isl, kinIsl, armAsset, armScene };
      }),
    );

    if (this.disposed) return;
    for (const { isl, kinIsl, armAsset, armScene } of assembledList) {
      const sgn = isl.side === "N" ? -1 : 1;
      const isDualArm = Boolean(dualArmDeckTemplate && xarm6Template && dualArmSet.has(isl.id));
      const carriageYaw = Number(
        ca.yaw_by_side_rad?.[isl.side] ??
          kinIsl?.arm_mount_yaw_rad ??
          (sgn < 0 ? Math.PI / 2 : -Math.PI / 2),
      );
      const defaultU = Number(kinIsl?.dock_pick_place?.rail_u ?? 0.65);

      // Unified rigid carriage assembly root rotated +/-90 deg around world +Y so local +X points along +u
      const carriageRoot = new Group();
      carriageRoot.name = `l5_carriage_assembly_${isl.id}`;
      carriageRoot.rotation.y = carriageYaw;
      carriageRoot.position.set(Number(isl.center_x), 0, sgn * (fence + defaultU));
      this.hallRoot.add(carriageRoot);

      // 1. Native rail_carriage.glb (2 synchronized carriages at X=0 & X=0.98 on dual-arm islands; 1 on B1/D1)
      const carriageGroup = new Group();
      carriageGroup.name = `l5_rail_carriage_${isl.id}`;
      const rcList = isDualArm ? dualCarriageSpecs : [{ id: "single", local_offset_m: rcOff, scale: rcScale }];
      for (const rcSpec of rcList) {
        const carriageMesh = carriageTemplate.clone(true);
        carriageMesh.name = `l5_rail_carriage_${isl.id}_${rcSpec.id || "main"}`;
        const off = rcSpec.local_offset_m || [0, 0, 0];
        const sc = rcSpec.scale || [1, 1, 1];
        carriageMesh.position.set(Number(off[0]), Number(off[1]), Number(off[2]));
        carriageMesh.scale.set(Number(sc[0]), Number(sc[1]), Number(sc[2]));
        enableShadows(carriageMesh);
        carriageGroup.add(carriageMesh);
      }
      carriageRoot.add(carriageGroup);

      // 2. Carriage deck (unified 1393 mm 6-seat deck on A1/A2/C1/C2; 4-seat dna_empty_deck scale [1,1,0.70] on B1/D1)
      const deckGroup = new Group();
      deckGroup.name = `l5_carriage_deck_${isl.id}`;
      const deckMesh = (isDualArm ? dualArmDeckTemplate : deckTemplate).clone(true);
      const activeDeckOff = isDualArm ? dualDeckOff : dkOff;
      const activeDeckScale = isDualArm ? dualDeckScale : dkScale;
      deckMesh.position.set(Number(activeDeckOff[0]), Number(activeDeckOff[1]), Number(activeDeckOff[2]));
      deckMesh.scale.set(Number(activeDeckScale[0]), Number(activeDeckScale[1]), Number(activeDeckScale[2]));
      enableShadows(deckMesh);
      deckGroup.add(deckMesh);
      carriageRoot.add(deckGroup);

      // 3. Front onboard PF400 arm mounted on deck top at [0, 0.181, 0], yaw=0, scale [1, 1, 1]
      const mountGroup = new Group();
      mountGroup.name = `l5_pf400_mount_${isl.id}_${armAsset}`;
      const activeFrontArmOff = isDualArm ? dualFrontArmOff : armOff;
      mountGroup.position.set(Number(activeFrontArmOff[0]), Number(activeFrontArmOff[1]), Number(activeFrontArmOff[2]));
      mountGroup.rotation.y = 0;
      mountGroup.scale.set(Number(armScale[0]), Number(armScale[1]), Number(armScale[2]));
      enableShadows(armScene);
      mountGroup.add(armScene);
      carriageRoot.add(mountGroup);

      // 3b. Rear UFactory xArm 6 + parallel gripper on dual-arm islands (A1, A2, C1, C2) at [0.98, 0.181, 0]
      let xarm6MountGroup = null;
      let xarm6Scene = null;
      let xarm6Gripper = null;
      const xarm6Joints = new Map();
      if (isDualArm) {
        xarm6MountGroup = new Group();
        xarm6MountGroup.name = `l5_xarm6_mount_${isl.id}`;
        xarm6MountGroup.position.set(
          Number(dualRearArmOff[0]),
          Number(dualRearArmOff[1]),
          Number(dualRearArmOff[2]),
        );
        xarm6MountGroup.scale.set(1, 1, 1);
        xarm6Scene = xarm6Template.clone(true);
        xarm6Scene.name = `l5_xarm6_arm_${isl.id}`;
        enableShadows(xarm6Scene);
        xarm6MountGroup.add(xarm6Scene);

        const j6Node = xarm6Scene.getObjectByName(rearGripperNodeName);
        if (j6Node && xarm6GripperTemplate) {
          xarm6Gripper = xarm6GripperTemplate.clone(true);
          xarm6Gripper.name = `l5_xarm6_gripper_${isl.id}`;
          xarm6Gripper.position.set(0, 0, 0);
          xarm6Gripper.rotation.set(0, 0, 0);
          xarm6Gripper.scale.set(1, 1, 1);
          enableShadows(xarm6Gripper);
          j6Node.add(xarm6Gripper);
        }
        for (const jn of XARM6_JOINT_NAMES) {
          const jNode = xarm6Scene.getObjectByName(jn);
          if (jNode) {
            xarm6Joints.set(jn, { node: jNode, restQuat: jNode.quaternion.clone() });
          }
        }
        carriageRoot.add(xarm6MountGroup);
      }

      // 4. Onboard dna_empty_seat.glb nests at y=0.181 m (PlateDatum y=0.205 m): 6 seats on A/C, 4 seats on B1/D1
      const seatSpecs = isDualArm ? dualSeatSpecs : singleSeatSpecs;
      const deckSeats = new Map();
      for (const s of seatSpecs) {
        const seatId = s.seat_id;
        const off = s.local_offset_m || [0.275, CARRIAGE_DECK_Y_M, -0.069];
        const sc = s.scale || [1, 1, 1];
        const datum = s.plate_datum_local_m || [off[0], Number(off[1]) + DECK_SEAT_DATUM_OFFSET_Y_M, off[2]];
        const seatMesh = seatTemplate.clone(true);
        seatMesh.name = `l5_carriage_${isl.id}_${seatId}`;
        seatMesh.position.set(Number(off[0]), Number(off[1]), Number(off[2]));
        seatMesh.scale.set(Number(sc[0]), Number(sc[1]), Number(sc[2]));
        enableShadows(seatMesh);
        carriageRoot.add(seatMesh);

        const anchor = new Group();
        anchor.name = `l5_carriage_${isl.id}_${seatId}_anchor`;
        anchor.position.set(Number(datum[0]), Number(datum[1]), Number(datum[2]));
        carriageRoot.add(anchor);
        deckSeats.set(seatId, { spec: s, mesh: seatMesh, anchor, datumLocalPos: datum });
      }

      const joints = [
        armScene.getObjectByName("pf400__j1_z"),
        armScene.getObjectByName("pf400__j2_shoulder"),
        armScene.getObjectByName("pf400__j3_elbow"),
        armScene.getObjectByName("pf400__j4_wrist"),
      ];
      const fingers = [
        armScene.getObjectByName("pf400__finger_left_frame"),
        armScene.getObjectByName("pf400__finger_right_frame"),
      ];
      const tcp = armScene.getObjectByName("pf400__tcp");
      const fingerRestY = fingers.map((f) => (f ? f.position.y : 0));

      // Plate anchor inside pf400__tcp at exact -GRIP_HEIGHT_M (-21.3 mm) matching l5_hall_kinematics.py
      const tcpPlateAnchor = new Group();
      tcpPlateAnchor.name = `l5_pf400_tcp_plate_${isl.id}`;
      tcpPlateAnchor.rotation.x = Math.PI / 2;
      tcpPlateAnchor.position.set(0, 0, -PF400_GRIP_HEIGHT_M);
      if (tcp) tcp.add(tcpPlateAnchor);

      const dockTargetX = Number(kinIsl?.dock_pick_place?.target_world_m?.[0] ?? isl.center_x);
      const dockRow = dockTargetX < Number(isl.center_x) ? "L" : "R";

      const armRec = {
        island: isl.id,
        side: isl.side,
        sgn,
        centerX: Number(isl.center_x),
        fence,
        isDualArm,
        railCarriageCount: rcList.length,
        armAsset,
        rearArmAsset: isDualArm ? da?.rear_arm || "ufactory_xarm6" : null,
        dualArmMode: isDualArm ? "pf400_active" : "single_arm",
        carriageYaw,
        mountYaw: carriageYaw,
        defaultRailU: defaultU,
        dockRow,
        carriageRoot,
        carriageGroup,
        deckGroup,
        mountGroup,
        xarm6MountGroup,
        xarm6Scene,
        xarm6Gripper,
        xarm6Joints,
        xarm6YawDeg: 0,
        xarm6JointsDeg: {},
        deckSeats,
        armScene,
        joints,
        fingers,
        fingerRestY,
        tcp,
        tcpPlateAnchor,
        spec: kinIsl,
        pose: { rail_u: defaultU, z: 0.35, j1: 0, j2: 0, j3: 0, gripper: 0.11946 },
      };
      this.arms.set(isl.id, armRec);
      if (isDualArm) {
        this._applyXarm6InterlockPose(armRec, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
      }
      this._poseArmToTransitStow(armRec, defaultU);
    }
  }

  _applyXarm6InterlockPose(armRec, spec) {
    if (!armRec?.isDualArm || !armRec.xarm6MountGroup || !spec) return;
    armRec.xarm6MountGroup.rotation.y = spec.xarm6YawRad;
    const restMap = {};
    for (const [jn, rec] of armRec.xarm6Joints.entries()) {
      restMap[jn] = rec.restQuat;
    }
    const quats = computeXarm6NodeQuaternions(restMap, spec.xarm6JointsRad, spec.xarm6JointAxis);
    for (const [jn, rec] of armRec.xarm6Joints.entries()) {
      if (quats[jn]) rec.node.quaternion.copy(quats[jn]);
    }
    armRec.xarm6YawDeg = spec.xarm6YawDeg;
    armRec.xarm6JointsDeg = { ...spec.xarm6JointsDeg };
  }

  setDualArmMode(islandId, mode = "pf400_active") {
    const spec = resolveDualArmInterlockSpec(this.kinematics, mode);
    const armRec = this.arms.get(islandId);
    if (!armRec || !armRec.isDualArm) {
      throw new Error(`Island ${String(islandId)} does not have a dual-arm 6-seat carriage`);
    }
    armRec.dualArmMode = spec.mode;
    this._applyXarm6InterlockPose(armRec, spec);
    if (spec.mode === "xarm6_active" && spec.pf400HighStowPose) {
      this._poseArm(armRec, {
        rail_u: armRec.pose.rail_u,
        z: spec.pf400HighStowPose.z,
        j1: spec.pf400HighStowPose.j1,
        j2: spec.pf400HighStowPose.j2,
        j3: spec.pf400HighStowPose.j3,
        gripper: 0.11946,
      });
    } else {
      this._poseArmToTransitStow(armRec, armRec.pose.rail_u);
    }
    this.lighting?.invalidate?.();
    this.renderFrame();
    return {
      island: armRec.island,
      mode: armRec.dualArmMode,
      state: spec.state,
      xarm6YawDeg: armRec.xarm6YawDeg,
      xarm6JointsDeg: { ...armRec.xarm6JointsDeg },
      pf400Pose: { ...armRec.pose },
    };
  }

  getDualArmMode(islandId) {
    return this.arms.get(islandId)?.dualArmMode || null;
  }

  _transitStowForArm(armRec, elbowKey = null) {
    const ca = this.kinematics?.carriage_assembly || {};
    const ikArm = (armRec.isDualArm ? ca.dual_arm_6seat?.pf400_deck_seat_ik : null) || ca.deck_seat_ik?.[armRec.armAsset];
    const dockFallback = elbowKeyForKeyframes(
      armRec.spec?.dock_pick_place?.keyframes,
      armRec.spec?.deck_seat_elbow_by_row?.[armRec.dockRow] || "neg_z_elbow",
    );
    const key = elbowKey || dockFallback;
    const stow = ikArm?.transit_stow?.[key] || ikArm?.transit_stow?.neg_z_elbow;
    if (stow) {
      return {
        z: Number(stow.z ?? 0.35),
        j1: Number(stow.j1 ?? 0.55),
        j2: Number(stow.j2 ?? -1.1),
        j3: Number(stow.j3 ?? 0.55),
        gripper: Number(stow.gripper_open ?? stow.gripper ?? 0.11946),
        gripper_open: Number(stow.gripper_open ?? stow.gripper ?? 0.11946),
        gripper_closed: Number(stow.gripper_closed ?? 0.0856),
      };
    }
    return { z: 0.35, j1: 0, j2: 0, j3: 0, gripper: 0.11946, gripper_open: 0.11946, gripper_closed: 0.0856 };
  }

  _safeProcessParkRailU(armRec, dstRailU) {
    const ca = this.kinematics?.carriage_assembly || {};
    const margins = (armRec.isDualArm ? ca.dual_arm_6seat?.rail_end_margins_m : null) || ca.rail_end_margins_m || {};
    const padMin = Number(margins.u_min_pad ?? 0.235);
    const padMax = Number(margins.u_max_pad ?? (armRec.isDualArm ? 1.164 : 0.725));
    const isl = this.islandById.get(armRec.island);
    const uRange = isl?.rail?.u_range || [0.1, 3.0];
    const uMin = Number(uRange[0]) + padMin;
    const uMax = Math.max(uMin, Number(uRange[1]) - padMax);
    const clampU = (v) => Math.max(uMin, Math.min(uMax, v));
    const dockU = clampU(armRec.defaultRailU);
    if (Math.abs(dstRailU - dockU) >= 0.85) return dockU;
    const candHi = clampU(dstRailU + 1.05);
    const candLo = clampU(dstRailU - 1.05);
    return Math.abs(candHi - dstRailU) >= Math.abs(candLo - dstRailU) ? candHi : candLo;
  }

  _poseArmToTransitStow(armRec, railU = null, elbowKey = null) {
    const st = this._transitStowForArm(armRec, elbowKey);
    this._poseArm(armRec, {
      rail_u: railU !== null && Number.isFinite(Number(railU)) ? Number(railU) : armRec.defaultRailU,
      ...st,
    });
  }

  _poseArm(armRec, pose) {
    if (!armRec || !pose) return;
    const u = Number(pose.rail_u ?? armRec.pose.rail_u);
    const maxStrokeZ = armRec.armAsset === "pf400_z750" ? 0.750 : 1.160;
    const z = Math.max(0, Math.min(maxStrokeZ, Number(pose.z ?? 0.35)));
    const j1 = Number(pose.j1 ?? 0);
    const j2 = Number(pose.j2 ?? 0);
    const j3 = Number(pose.j3 ?? 0);
    const gripper = Number(pose.gripper ?? 0.11946);

    const worldZ = armRec.sgn * (armRec.fence + u);
    armRec.carriageRoot.position.set(armRec.centerX, 0, worldZ);

    const [lift, shoulder, elbow, wrist] = armRec.joints;
    if (lift) lift.position.z = z;
    if (shoulder) shoulder.rotation.z = j1;
    if (elbow) elbow.rotation.z = j2;
    if (wrist) wrist.rotation.z = j3;

    const fingerOffset = (gripper - GRIPPER_ZERO_GAP_M) * 0.5;
    if (armRec.fingers[0]) armRec.fingers[0].position.y = armRec.fingerRestY[0] + fingerOffset;
    if (armRec.fingers[1]) armRec.fingers[1].position.y = armRec.fingerRestY[1] - fingerOffset;

    armRec.pose = { rail_u: u, z, j1, j2, j3, gripper };
  }

  _makePhysicalPlate(colorHex, name) {
    const plate = makeSbs96Plate(this.sbs96Template, {
      color: colorHex,
      emissive: new Color(colorHex).multiplyScalar(0.14).getHex(),
    });
    plate.name = name;
    plate.userData.carrierType = "microplate_96";
    plate.traverse((o) => {
      if (o.isMesh) {
        o.castShadow = true;
        o.receiveShadow = true;
      }
    });
    return plate;
  }

  _makePhysicalCarrier(carrierType, colorHex, name, { quarantined = false } = {}) {
    const normType = normalizeMaglevCarrierType(carrierType);
    if (normType === "microplate_96" || !this.carrierTemplates.has(normType)) {
      return this._makePhysicalPlate(colorHex, name);
    }
    const tpl = this.carrierTemplates.get(normType);
    const root = new Group();
    root.name = name;
    root.userData.carrierType = normType;

    if (tpl?.geometry) {
      const inst = new Mesh(tpl.geometry, tpl.material || this._carrierSharedMat);
      inst.name = `${name}__body`;
      inst.castShadow = true;
      inst.receiveShadow = true;
      root.add(inst);
    } else {
      const inst = tpl.clone(true);
      inst.updateMatrixWorld(true);
      const b = new Box3().setFromObject(inst);
      const c = b.getCenter(new Vector3());
      // Seat flush at local y=0 centered in XZ matching ANSI/SLAS 127.76 x 85.48 mm datum
      inst.position.set(-c.x, -b.min.y, -c.z);
      inst.traverse((o) => {
        if (o.isMesh) {
          o.castShadow = true;
          o.receiveShadow = true;
        }
      });
      root.add(inst);
    }

    // Subtle 2 mm bottom-skirt routing/quarantine collar strictly within ANSI/SLAS footprint (zero extra envelope)
    const accentHex = quarantined ? CARRIER_ROUTE_COLORS.quarantined : colorHex;
    const collarMat = new MeshStandardMaterial({
      color: accentHex,
      emissive: new Color(accentHex).multiplyScalar(quarantined ? 0.35 : 0.14),
      roughness: 0.42,
      metalness: 0.18,
    });
    const collar = new Mesh(new BoxGeometry(0.1272, 0.0022, 0.0850), collarMat);
    collar.name = `${name}__route_collar`;
    collar.position.set(0, 0.0012, 0);
    collar.castShadow = false;
    collar.receiveShadow = true;
    root.add(collar);
    return root;
  }

  _mountCompanionCarriers() {
    this.companionCarriers.clear();
    const palette = [
      { primaryType: "microplate_96", primaryColor: 0x5478a8, secondaryType: "sbs_vial_rack_48", secondaryColor: 0xd9822b },
      { primaryType: "microplate_96", primaryColor: 0x2a9d8f, secondaryType: "sbs_pan_tray", secondaryColor: 0x64748b },
      { primaryType: "microplate_96", primaryColor: 0x426bc0, secondaryType: "sbs_vial_rack_48", secondaryColor: 0xd9822b },
      { primaryType: "microplate_96", primaryColor: 0x2a9d8f, secondaryType: "sbs_tube_rack_24", secondaryColor: 0x5478a8 },
      { primaryType: "microplate_96", primaryColor: 0x5478a8, secondaryType: "sbs_pan_tray", secondaryColor: 0x64748b },
      { primaryType: "microplate_96", primaryColor: 0x426bc0, secondaryType: "sbs_vial_rack_48", secondaryColor: 0xd9822b },
    ];
    let idx = 0;
    for (const [iid, armRec] of this.arms.entries()) {
      const cfg = palette[idx % palette.length];
      idx += 1;
      const primaryMesh = this._makePhysicalCarrier(
        cfg.primaryType,
        cfg.primaryColor,
        `l5_companion_${iid}_primary`,
      );
      primaryMesh.userData.companionCarrier = true;
      const secondaryMesh = this._makePhysicalCarrier(
        cfg.secondaryType,
        cfg.secondaryColor,
        `l5_companion_${iid}_secondary`,
      );
      secondaryMesh.userData.companionCarrier = true;
      this.companionCarriers.set(iid, {
        primary: { mesh: primaryMesh, carrierType: cfg.primaryType, seatId: null },
        secondary: { mesh: secondaryMesh, carrierType: cfg.secondaryType, seatId: null },
      });
    }
  }

  _updateCompanionCarriers(activeIslId, activeRes, activePlan) {
    const safeMatrix = this.kinematics?.carriage_assembly?.companion_safe_seats || null;
    const universalSafeByTarget =
      this.kinematics?.carrier_clearances?.companion_parking_audit?.universal_safe_companion_seats_by_target || null;
    for (const [iid, comp] of this.companionCarriers.entries()) {
      const armRec = this.arms.get(iid);
      if (!armRec) continue;
      const isActiveTransport = Boolean(iid === activeIslId && activeRes && activePlan);
      if (isActiveTransport) {
        const elbow = activePlan.dstElbow || activePlan.srcElbow || "neg_z_elbow";
        const safeSeatId = selectSafeCompanionSeat(activePlan.seatId || "deck_seat_0", elbow, {
          armAsset: armRec.armAsset,
          companionSafeSeats: safeMatrix,
          universalSafeByTarget,
        });
        const seatRec = armRec.deckSeats.get(safeSeatId);
        if (seatRec?.anchor) {
          seatRec.anchor.add(comp.primary.mesh);
          comp.primary.mesh.position.set(0, 0, 0);
          comp.primary.mesh.rotation.set(0, 0, 0);
          comp.primary.mesh.visible = true;
          comp.primary.seatId = safeSeatId;
        } else {
          comp.primary.mesh.removeFromParent();
          comp.primary.seatId = null;
        }
        comp.secondary.mesh.removeFromParent();
        comp.secondary.seatId = null;
      } else {
        // Standby or process phase: arm sits folded high at transit_stow (z=0.35 m), both outer seats clear
        const s2 = armRec.deckSeats.get("deck_seat_2");
        const s3 = armRec.deckSeats.get("deck_seat_3");
        if (s2?.anchor) {
          s2.anchor.add(comp.primary.mesh);
          comp.primary.mesh.position.set(0, 0, 0);
          comp.primary.mesh.rotation.set(0, 0, 0);
          comp.primary.mesh.visible = true;
          comp.primary.seatId = "deck_seat_2";
        }
        if (s3?.anchor) {
          s3.anchor.add(comp.secondary.mesh);
          comp.secondary.mesh.position.set(0, 0, 0);
          comp.secondary.mesh.rotation.set(0, 0, 0);
          comp.secondary.mesh.visible = true;
          comp.secondary.seatId = "deck_seat_3";
        }
      }
    }
  }

  _mountMovers(moverTemplate) {
    const skirtMat = new MeshStandardMaterial({
      color: 0x262f3d,
      roughness: 0.44,
      metalness: 0.34,
    });
    const bumperMat = new MeshStandardMaterial({
      color: 0x161c24,
      roughness: 0.72,
      metalness: 0.08,
    });
    const makeMoverGroup = (name) => {
      const grp = new Group();
      grp.name = name;
      const body = moverTemplate.clone(true);
      body.updateMatrixWorld(true);
      const b = new Box3().setFromObject(body);
      const c = b.getCenter(new Vector3());
      // Seat mover bottom at statorTopY + levitation_gap = 0.192 + 0.002 = 0.194 m (top seat = 0.206 m)
      body.position.set(-c.x, L5_STATOR_TOP_Y_M + 0.002 - b.min.y, -c.z);
      body.traverse((o) => {
        if (o.isMesh) {
          o.castShadow = true;
          o.receiveShadow = true;
        }
      });
      grp.add(body);

      // High-contrast industrial chassis trim & corner bumpers (y=0.194..0.2055 m) for crisp panorama depth
      const chassis = new Mesh(new BoxGeometry(0.156, 0.011, 0.156), skirtMat);
      chassis.position.set(0, L5_STATOR_TOP_Y_M + 0.002 + 0.0055, 0);
      chassis.castShadow = true;
      chassis.receiveShadow = true;
      grp.add(chassis);
      for (const sx of [-0.074, 0.074]) {
        for (const sz of [-0.074, 0.074]) {
          const bump = new Mesh(new BoxGeometry(0.014, 0.012, 0.014), bumperMat);
          bump.position.set(sx, L5_STATOR_TOP_Y_M + 0.002 + 0.006, sz);
          bump.castShadow = true;
          bump.receiveShadow = true;
          grp.add(bump);
        }
      }

      const seatSlot = new Group();
      seatSlot.name = `${name}__plate_seat`;
      seatSlot.position.set(0, L5_SEAT_H_M, 0);
      grp.add(seatSlot);
      return { group: grp, seatSlot };
    };

    if (this.variantName === "dispatch") {
      this._mountDispatchMovers(makeMoverGroup);
      return;
    }
    if (this._isOptics()) {
      this._mountOpticsMover(makeMoverGroup);
      return;
    }
    // Main campaign mover
    const main = makeMoverGroup("l5_main_maglev_mover");
    const dockA2 = this.islandById.get("A2")?.maglev_dock?.position || [-1.62, 0, -1.56];
    main.group.position.set(dockA2[0], 0, dockA2[2]);
    this.hallRoot.add(main.group);
    this.mainMover = main.group;
    this.mainMoverPlateSlot = main.seatSlot;

    // 6 background cruising movers with 4-format mixed SBS carrier fleet seated flush at L5_SEAT_H_M = 0.206 m
    const bgLoop = this.kinematics?.maglev_schedule?.background_loop;
    const bgList = bgLoop?.movers || [];
    bgList.forEach((mSpec, idx) => {
      const mv = makeMoverGroup(`l5_${mSpec.mover_id}`);
      const colorHex = new Color(mSpec.plate_color || "#426bc0").getHex();
      const carrierType = normalizeMaglevCarrierType(
        mSpec.carrier_type || DEFAULT_BG_MOVER_CARRIER_TYPES[idx % DEFAULT_BG_MOVER_CARRIER_TYPES.length],
      );
      const plate = this._makePhysicalCarrier(carrierType, colorHex, `l5_carrier_${mSpec.mover_id}_${carrierType}`);
      mv.seatSlot.add(plate);
      this.hallRoot.add(mv.group);
      this.bgMovers.push({
        id: mSpec.mover_id,
        color: mSpec.plate_color || "#426bc0",
        carrierType,
        tiles: mSpec.tiles || [],
        group: mv.group,
        seatSlot: mv.seatSlot,
        plate,
      });
    });
    this._updateBackgroundMovers(this.bgTimeSec);
  }

  _mountDispatchMovers(makeMoverGroup) {
    // A dedicated mover for each empty carrier. No idle traffic or arm actions.
    this.dispatchMovers = new Map();
    for (const id of Object.keys(this.activeVariant.start)) {
      const mover = makeMoverGroup(`dispatch_${id}`);
      const record = this._ensureCarrierPlate(id, false, "microplate_96");
      mover.seatSlot.add(record.mesh);
      record.parentKind = "maglev_mover";
      this.hallRoot.add(mover.group);
      this.dispatchMovers.set(id, mover);
    }
    // Require an unbroken route to the two recorded docks before playback.
    this.dispatchRoutes = new Map();
    for (const step of this.activeVariant.steps) {
      const { src_island, dst_island } = step.maglev_handoff;
      const tiles = this._findHandoffTiles(step.maglev_handoff);
      if (!tiles || tiles.length < 2 || tiles.some(key => !this.tileMap.has(key))) {
        throw new Error("Dispatch route missing");
      }
      const trip = this.layout.trips.find(({ src_island: src, dst_island: dst }) =>
        (src === src_island && dst === dst_island) || (src === dst_island && dst === src_island));
      if (!trip || trip.derived_s !== step.receipt.duration_s) {
        throw new Error("Dispatch time disagrees with the simulated link");
      }
      const pitch = this.layout.spine.tile;
      for (let i = 1; i < tiles.length; i++) {
        const a = this.tileMap.get(tiles[i - 1]);
        const b = this.tileMap.get(tiles[i]);
        const dx = Math.abs(a.x - b.x);
        const dz = Math.abs(a.z - b.z);
        if (Math.min(dx, dz) > 1e-5 || Math.abs(Math.max(dx, dz) - pitch) > 1e-5) {
          throw new Error("Dispatch route has a discontinuous tile");
        }
      }
      for (const [island, end] of [[src_island, 0], [dst_island, 1]]) {
        const dock = this.islandById.get(island)?.maglev_dock?.position;
        const pt = sampleTileSequence(tiles, end, this.tileMap, { closed: false });
        if (!dock || Math.hypot(dock[0] - pt.x, dock[2] - pt.z) > 1e-4) {
          throw new Error("Dispatch route misses the recorded dock");
        }
      }
      this.dispatchRoutes.set(step, tiles);
    }
    if (this.guide) {
      const parked = this.guide.pin.cloneNode(true);
      parked.classList.add("is-parked");
      this.guide.layer.appendChild(parked);
      this.guide.parked = parked;
    }
  }

  _placeDispatch(step) {
    const tiles = this.dispatchRoutes.get(step);
    for (const [id, mover] of this.dispatchMovers) {
      const origin = step.before[id];
      const dock = this.islandById.get(origin).maglev_dock.position;
      const yaw = this.dockGraspQuat.get(origin);
      if (yaw) mover.seatSlot.quaternion.copy(yaw);
      if (id === step.carrier_id) {
        const pt = sampleTileSequence(tiles, this.stepPhase, this.tileMap, { closed: false });
        mover.group.position.set(pt.x, 0, pt.z);
        const target = this.dockGraspQuat.get(step.after[id]);
        if (target) mover.seatSlot.quaternion.slerp(target, this.stepPhase);
        this.mainMover = mover.group;
        this.mainMoverPlateSlot = mover.seatSlot;
      } else {
        mover.group.position.set(dock[0], 0, dock[2]);
      }
    }
  }

  _mountOpticsMover(makeMoverGroup) {
    // One persistent chassis. Only the payload leaves when the arm unloads.
    // No background cruising traffic, no companion carriers, no fabricated arm moves.
    const mover = makeMoverGroup("l5_optics_maglev_mover");
    const dockD1 = this.islandById.get("D1")?.maglev_dock?.position || [1.98, 0, 1.56];
    mover.group.position.set(dockD1[0], 0, dockD1[2]);
    this.hallRoot.add(mover.group);
    this.opticsMover = mover;
    this.mainMover = mover.group;
    this.mainMoverPlateSlot = mover.seatSlot;

    // Add high-contrast industrial cobalt side bands strictly within the 0.156 m chassis & < L5_SEAT_H_M (0.206 m).
    const accentGeo = new BoxGeometry(1, 1, 1);
    const accentMat = new MeshStandardMaterial({
      color: 0x1d4ed8,
      emissive: 0x0f2e8a,
      emissiveIntensity: 0.48,
      roughness: 0.34,
      metalness: 0.22,
    });
    const bandY = L5_STATOR_TOP_Y_M + 0.002 + 0.0075;
    for (const [sx, sy, sz, x, z] of [
      [0.16, 0.0044, 0.0032, 0, -0.0785],
      [0.16, 0.0044, 0.0032, 0, 0.0785],
      [0.0032, 0.0044, 0.1536, -0.0785, 0],
      [0.0032, 0.0044, 0.1536, 0.0785, 0],
    ]) {
      const strip = new Mesh(accentGeo, accentMat);
      strip.name = "l5_optics_mover_contrast_band";
      strip.scale.set(sx, sy, sz);
      strip.position.set(x, bandY, z);
      strip.castShadow = false;
      strip.receiveShadow = false;
      mover.group.add(strip);
    }
    this._opticsMoverAccentDispose = () => {
      accentGeo.dispose();
      accentMat.dispose();
    };

    this.opticsRoutes = new Map();
    // Index the last arrival, including instrument-only steps. A cold seek
    // must show the same empty chassis as uninterrupted playback.
    this.opticsDocks = new Map();
    let dock = "D1";
    for (const step of this.activeVariant?.steps || []) {
      this.opticsDocks.set(step, dock);
      if (!this._isOpticsTransportStep(step) || !step.maglev_handoff) continue;
      dock = step.maglev_handoff.dst_island;
      const tiles = this._findHandoffTiles(step.maglev_handoff);
      if (Array.isArray(tiles) && tiles.length >= 2 && tiles.every((key) => this.tileMap.has(key))) {
        this.opticsRoutes.set(step, tiles);
      }
    }

    this.opticsMarker = buildOpticsStationMarkerMesh();
    this.hallRoot.add(this.opticsMarker);
    this.opticsCalibrationBeacon = buildOpticsCalibrationBeaconMesh();
    this.hallRoot.add(this.opticsCalibrationBeacon);
    this._opticsMarkerSeat = null;
    this._opticsLastActiveStation = null;
    this._opticsParkedStationCount = -1;
  }

  _applyOpticsNodeTransforms(stRec, actionList) {
    const axisVec = new Vector3();
    const deltaQ = new Quaternion();
    for (const act of actionList) {
      const info = stRec.restNodes.get(act.node);
      if (!info) continue;
      if (act.channel === "translate") {
        axisVec.set(Number(act.axis[0]), Number(act.axis[1]), Number(act.axis[2]));
        info.node.position.addScaledVector(axisVec, act.value);
      } else if (act.channel === "rotate") {
        axisVec.set(Number(act.axis[0]), Number(act.axis[1]), Number(act.axis[2])).normalize();
        deltaQ.setFromAxisAngle(axisVec, act.value);
        info.node.quaternion.multiply(deltaQ);
      } else if (act.channel === "visibility") {
        info.node.visible = act.value >= 0.5;
      }
    }
  }

  _resolveOpticsEndpoint(armRec, endpoint) {
    if (!endpoint) return null;
    if (endpoint.kind === "dock") {
      const dockPlan = armRec?.spec?.dock_pick_place;
      if (!dockPlan?.keyframes) return null;
      return {
        kind: "dock",
        railU: Number(dockPlan.rail_u ?? armRec.defaultRailU),
        keyframes: dockPlan.keyframes,
        row: armRec.dockRow || "L",
        station: null,
        dockId: endpoint.id || `${armRec.island}.maglev_dock`,
        island: armRec.island,
      };
    }
    if (endpoint.kind === "rack") {
      return {
        kind: "rack",
        railU: OPTICS_D1_RACK_PICK_PLACE.rail_u,
        keyframes: OPTICS_D1_RACK_PICK_PLACE.keyframes,
        row: OPTICS_D1_RACK_PICK_PLACE.row,
        station: null,
        rackId: endpoint.id || "D1_rack.P1",
      };
    }
    if (endpoint.kind === "station") {
      const assetId = endpoint.asset || this.deviceToAsset.get(endpoint.id) || endpoint.id;
      const stRec = assetId ? this.midStations.get(assetId) : null;
      const stPlan = stRec?.spec?.pf400_pick_place || this.kinematics?.stations?.[assetId]?.pf400_pick_place;
      if (!stPlan?.keyframes) return null;
      return {
        kind: "station",
        railU: Number(stPlan.rail_u),
        keyframes: stPlan.keyframes,
        row: stRec?.spec?.row || this.kinematics?.stations?.[assetId]?.row || "L",
        station: stRec,
        deviceId: endpoint.id || assetId,
        assetId,
      };
    }
    return null;
  }

  _buildOpticsArmPlan(armRec, armState) {
    const srcEp = this._resolveOpticsEndpoint(armRec, armState.source);
    const dstEp = this._resolveOpticsEndpoint(armRec, armState.target);
    if (!srcEp || !dstEp) return null;

    const ca = this.kinematics?.carriage_assembly || {};
    const ikArm =
      (armRec.isDualArm ? ca.dual_arm_6seat?.pf400_deck_seat_ik : null) ||
      ca.deck_seat_ik?.[armRec.armAsset];
    const elbowByRow = armRec.spec?.deck_seat_elbow_by_row || { L: "neg_z_elbow", R: "pos_z_elbow" };
    const srcElbow = elbowKeyForKeyframes(srcEp.keyframes, elbowByRow[srcEp.row] || "neg_z_elbow");
    const dstElbow = elbowKeyForKeyframes(dstEp.keyframes, elbowByRow[dstEp.row] || "pos_z_elbow");
    const preferredElbowBySeat =
      this.kinematics?.carrier_clearances?.companion_parking_audit?.preferred_aisle_elbow_by_seat || {
        deck_seat_0: "pos_z_elbow",
        deck_seat_1: "neg_z_elbow",
        deck_seat_2: "pos_z_elbow",
        deck_seat_3: "neg_z_elbow",
      };
    const pool = DECK_SEAT_IDS.filter((sid) => preferredElbowBySeat[sid] === dstElbow);
    const seatId = (pool.length ? pool : DECK_SEAT_IDS)[0];
    const deckElbow = preferredElbowBySeat[seatId] || dstElbow;

    const srcRailU = Number.isFinite(Number(armState.rail_u_src)) ? Number(armState.rail_u_src) : srcEp.railU;
    const dstRailU = Number.isFinite(Number(armState.rail_u_dst)) ? Number(armState.rail_u_dst) : dstEp.railU;

    const srcGrip = srcEp.station
      ? {
          gripMode: srcEp.station.gripMode,
          gripOpenM: srcEp.station.gripOpenM,
          gripClosedM: srcEp.station.gripClosedM,
          tcpPlateYawOffsetRad: srcEp.station.tcpPlateYawOffsetRad,
        }
      : {
          gripMode: "landscape",
          gripOpenM: PF400_LANDSCAPE_OPEN_M,
          gripClosedM: PF400_LANDSCAPE_CLOSED_M,
          tcpPlateYawOffsetRad: 0,
        };
    const dstGrip = dstEp.station
      ? {
          gripMode: dstEp.station.gripMode,
          gripOpenM: dstEp.station.gripOpenM,
          gripClosedM: dstEp.station.gripClosedM,
          tcpPlateYawOffsetRad: dstEp.station.tcpPlateYawOffsetRad,
        }
      : {
          gripMode: "landscape",
          gripOpenM: PF400_LANDSCAPE_OPEN_M,
          gripClosedM: PF400_LANDSCAPE_CLOSED_M,
          tcpPlateYawOffsetRad: 0,
        };

    return {
      srcEp,
      dstEp,
      srcRailU,
      dstRailU,
      srcKeyframes: srcEp.keyframes,
      dstKeyframes: dstEp.keyframes,
      seatId,
      srcElbow: deckElbow,
      dstElbow: deckElbow,
      srcGrip,
      dstGrip,
      srcDeckWaypoints: ikArm?.seats?.[seatId]?.[deckElbow]?.approach_waypoints || null,
      dstDeckWaypoints: ikArm?.seats?.[seatId]?.[deckElbow]?.approach_waypoints || null,
      srcTransitStow: ikArm?.transit_stow?.[deckElbow] || null,
      dstTransitStow: ikArm?.transit_stow?.[deckElbow] || null,
    };
  }

  _attachOpticsPlateToParent(rec, parentObj, parentKind, localPos = null, localYawRad = 0) {
    if (!rec?.mesh || !parentObj) return;
    parentObj.add(rec.mesh);
    if (localPos) {
      rec.mesh.position.set(Number(localPos[0]), Number(localPos[1]), Number(localPos[2]));
    } else {
      rec.mesh.position.set(0, 0, 0);
    }
    rec.mesh.rotation.set(0, Number(localYawRad || 0), 0);
    rec.mesh.visible = true;
    rec.parentKind = parentKind;
  }

  _mountOpticsPlateAtMountString(rec, cid, mountStr, moverSeatSlot, rackSlotPositions) {
    if (!mountStr) return false;
    if (mountStr.startsWith("station:")) {
      const devId = mountStr.slice("station:".length);
      const assetId = this.deviceToAsset.get(devId) || devId;
      const stRec = this.midStations.get(assetId);
      if (stRec?.seatAnchor) {
        this._attachOpticsPlateToParent(rec, stRec.seatAnchor, `station:${devId}`);
        return true;
      }
      return false;
    }
    if (mountStr.startsWith("dock:")) {
      const dockId = mountStr.slice("dock:".length);
      const islId = dockId.split(".")[0];
      if (moverSeatSlot) {
        this._attachOpticsPlateToParent(rec, moverSeatSlot, `dock:${islId}`);
        return true;
      }
      const dockPos = this.islandById.get(islId)?.maglev_dock?.position;
      if (dockPos) {
        this._attachOpticsPlateToParent(rec, this.hallRoot, `dock:${islId}`, [
          Number(dockPos[0]),
          L5_SEAT_H_M,
          Number(dockPos[2]),
        ]);
        return true;
      }
      return false;
    }
    if (mountStr.startsWith("mover:")) {
      if (moverSeatSlot) {
        this._attachOpticsPlateToParent(rec, moverSeatSlot, "maglev_mover");
        return true;
      }
      return false;
    }
    if (mountStr.startsWith("rack:")) {
      const slotKey = mountStr.split(".")[1] || cid;
      const pad = rackSlotPositions[slotKey] || rackSlotPositions[cid] || BENCH_STAGING_PADS.D1;
      if (pad) {
        this._attachOpticsPlateToParent(rec, this.hallRoot, `rack:${slotKey}`, [pad[0], pad[1], pad[2]]);
        return true;
      }
      return false;
    }
    return false;
  }

  _evaluateOpticsFrame(step, { updateShadow = false } = {}) {
    // 1. Reset all articulated stations and park arms in transit_stow before evaluating mechanical state.
    for (const stRec of this.midStations.values()) {
      this._resetStationNodes(stRec);
      if (stRec.alignedLocalQuat) stRec.seatAnchor.quaternion.copy(stRec.alignedLocalQuat);
      this._setStationDummiesVisible(stRec, false);
    }

    const opSlot = step && !this._isOpticsTransportStep(step) ? this._resolveOpticsSlot(step) : null;
    const opAsset = opSlot?.slot?.asset || (step?.asset && step.asset !== "pf400_z750" ? step.asset : null);
    const opStRec = opAsset ? this.midStations.get(opAsset) : null;
    for (const armRec of this.arms.values()) {
      if (armRec.isDualArm) {
        this._applyXarm6InterlockPose(armRec, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
      }
      const parkU =
        opStRec && opStRec.island === armRec.island && Number.isFinite(Number(opStRec.spec?.pf400_pick_place?.rail_u))
          ? this._safeProcessParkRailU(armRec, Number(opStRec.spec.pf400_pick_place.rail_u))
          : armRec.defaultRailU;
      this._poseArmToTransitStow(armRec, parkU);
    }

    for (const rec of this.carrierPlates.values()) {
      rec.mesh.removeFromParent();
      rec.mesh.visible = false;
      rec.parentKind = "hidden";
    }

    const steps = this.activeVariant?.steps || [];
    const stepIndex = Math.max(0, Math.min(steps.length - 1, this.currentStepIndex));
    const prevStep = stepIndex > 0 ? steps[stepIndex - 1] : null;
    const initialMounts =
      prevStep?.carrier_mounts_end ||
      this.activeVariant?.initial_carrier_mounts ||
      this.replayData?.initial_carrier_mounts ||
      {};
    const tStart = Number(step?.t_start_s ?? 0);
    const tEnd = Number(step?.t_end_s ?? tStart);
    const p = clamp01(this.stepPhase);
    const tSec = p >= 1 ? tEnd : lerp(tStart, tEnd, p);
    const events = Array.isArray(step?.mechanical_events) ? step.mechanical_events : [];

    let mechState;
    try {
      mechState = evaluateMechanicalState(events, tSec, { initial_mounts: initialMounts });
    } catch {
      mechState = { t_s: tSec, devices: {}, arms: {}, movers: {}, carrier_mounts: { ...initialMounts } };
    }
    this._lastOpticsMechState = mechState;

    // 2. Apply recorded mechanism_state access & process motions on all active/monitored instruments.
    const activeProcEventByDev = new Map();
    for (const ev of events) {
      if (ev?.kind !== "mechanism_state" || ev?.state !== "processing") continue;
      if (tSec >= Number(ev.t_start_s) && tSec <= Number(ev.t_end_s)) {
        activeProcEventByDev.set(ev.device, ev);
      }
    }

    for (const [devId, dstate] of Object.entries(mechState.devices || {})) {
      const assetId = this.deviceToAsset.get(devId) || devId;
      const stRec = this.midStations.get(assetId);
      if (!stRec) {
        const slotInfo = this._resolveOpticsSlot({ asset: assetId, seat: step?.seat });
        if (slotInfo) this._ensureFarNodeVisible(slotInfo.island?.id, slotInfo.slot?.code);
        continue;
      }
      this._setStationDummiesVisible(stRec, false);

      const actions = [];
      const openVal = clamp01(dstate.open);
      for (const m of stRec.spec?.access_motions || []) {
        actions.push({
          node: m.node,
          channel: m.channel,
          axis: m.axis || [0, 1, 0],
          value: lerp(Number(m.rest ?? 0), Number(m.open ?? 0), openVal),
        });
      }
      if (stRec.graspLocalQuat && stRec.alignedLocalQuat) {
        stRec.seatAnchor.quaternion.copy(stRec.alignedLocalQuat).slerp(stRec.graspLocalQuat, openVal);
      }

      if (dstate.state === "processing") {
        const procEv = activeProcEventByDev.get(devId);
        const procStart = Number(procEv?.t_start_s ?? tStart);
        const procEnd = Number(procEv?.t_end_s ?? tEnd);
        const rawProcT = procEnd > procStart ? clamp01((tSec - procStart) / (procEnd - procStart)) : p;

        if (assetId === "plate_shaker") {
          const env = rawProcT <= 0 || rawProcT >= 1 ? 0 : Math.min(1, rawProcT / 0.05, (1 - rawProcT) / 0.05);
          if (env > 0) {
            const cycT = (rawProcT * 8) % 1;
            for (const m of stRec.spec?.process_motions || []) {
              if (m.channel !== "translate") continue;
              actions.push({
                node: m.node,
                channel: m.channel,
                axis: m.axis || [0, 1, 0],
                value: sampleScalarKeyframes(m.keyframes, cycT) * env,
              });
            }
          }
        } else if (assetId === "absorbance_reader") {
          // Plate is already retracted inside at open=0; light the status LED during absorbance read.
          for (const m of stRec.spec?.process_motions || []) {
            if (m.channel !== "visibility") continue;
            actions.push({
              node: m.node,
              channel: m.channel,
              axis: m.axis || [0, 1, 0],
              value: sampleScalarKeyframes(m.keyframes, rawProcT),
            });
          }
        } else {
          for (const m of stRec.spec?.process_motions || []) {
            actions.push({
              node: m.node,
              channel: m.channel,
              axis: m.axis || [0, 1, 0],
              value: sampleScalarKeyframes(m.keyframes, rawProcT),
            });
          }
        }
      }
      this._applyOpticsNodeTransforms(stRec, actions);
    }

    // 3. Evaluate recorded PF400 rail_u + arm_pick_place kinematics.
    const armResults = new Map();
    for (const [armId, armState] of Object.entries(mechState.arms || {})) {
      const islId = armId.replace(/_pf400$/, "");
      const armRec = this.arms.get(islId);
      if (!armRec) continue;

      if (armState.active) {
        const plan = this._buildOpticsArmPlan(armRec, armState);
        if (plan) {
          const res = evaluateIntraIslandTransport({
            ...plan,
            armAsset: armRec.armAsset,
            progress: armState.u,
          });
          this._poseArm(armRec, res);
          armResults.set(armId, { armRec, islId, armState, plan, res });
          this._lastTransportState = {
            mode: res.mode,
            transportPhase: res.transportPhase,
            plateState: res.plateState,
            seatId: res.mode === "three_phase" ? plan.seatId : null,
            srcKind: plan.srcEp.kind,
            srcRailU: Math.round(plan.srcRailU * 1e4) / 1e4,
            dstRailU: Math.round(plan.dstRailU * 1e4) / 1e4,
            parkRailU: Math.round(plan.dstRailU * 1e4) / 1e4,
            deltaU: Math.round(Math.abs(plan.dstRailU - plan.srcRailU) * 1e4) / 1e4,
            srcElbow: plan.srcElbow,
            dstElbow: plan.dstElbow,
          };
        }
      } else {
        // Hold smoothly at pre-transfer src or post-transfer dst rail_u during access windows.
        const matchingArmEv = events.find((ev) => ev?.kind === "arm_pick_place" && ev?.arm_id === armId);
        if (matchingArmEv) {
          const holdU =
            tSec < Number(matchingArmEv.t_start_s)
              ? Number(matchingArmEv.rail_u_src ?? armRec.defaultRailU)
              : Number(matchingArmEv.rail_u_dst ?? armRec.defaultRailU);
          this._poseArmToTransitStow(armRec, holdU);
        }
      }
    }

    // 4. Evaluate maglev mover visibility & dock/tile pose before mounting carriers.
    const moverGroup = this.opticsMover?.group || this.mainMover;
    const moverSeatSlot = this.opticsMover?.seatSlot || this.mainMoverPlateSlot;
    const activeCid = step?.carrier_id || null;
    const moverEntry = Object.values(mechState.movers || {}).find((m) => m?.active) || null;

    if (moverEntry && Array.isArray(moverEntry.tiles) && moverEntry.tiles.length) {
      const srcIsl = String(moverEntry.src_dock || "D1.maglev_dock").split(".")[0];
      const dstIsl = String(moverEntry.dst_dock || "B1.maglev_dock").split(".")[0];
      const pt = sampleTileSequence(moverEntry.tiles, moverEntry.u, this.tileMap, { closed: false });
      if (moverGroup) moverGroup.position.set(pt.x, 0, pt.z);
      if (moverSeatSlot) {
        const qSrc = this.dockGraspQuat?.get(srcIsl);
        const qDst = this.dockGraspQuat?.get(dstIsl) || qSrc;
        if (qSrc) {
          moverSeatSlot.quaternion.copy(qSrc);
          if (qDst) moverSeatSlot.quaternion.slerp(qDst, moverEntry.u);
        }
      }
    } else if (this._isOpticsTransportStep(step)) {
      const ho = step?.maglev_handoff || {};
      const srcIsl = ho.src_island || "D1";
      const dstIsl = ho.dst_island || "B1";
      const tiles = this.opticsRoutes?.get(step) || this._findHandoffTiles(ho);
      const frac = smoothstep(p);
      const pt =
        Array.isArray(tiles) && tiles.length
          ? sampleTileSequence(tiles, frac, this.tileMap, { closed: false })
          : (() => {
              const sPos = this.islandById.get(srcIsl)?.maglev_dock?.position || [1.98, 0, 1.56];
              const dPos = this.islandById.get(dstIsl)?.maglev_dock?.position || [1.98, 0, -1.56];
              return { x: lerp(Number(sPos[0]), Number(dPos[0]), frac), z: lerp(Number(sPos[2]), Number(dPos[2]), frac) };
            })();
      if (moverGroup) moverGroup.position.set(pt.x, 0, pt.z);
      if (moverSeatSlot) {
        const qSrc = this.dockGraspQuat?.get(srcIsl);
        const qDst = this.dockGraspQuat?.get(dstIsl) || qSrc;
        if (qSrc) {
          moverSeatSlot.quaternion.copy(qSrc);
          if (qDst) moverSeatSlot.quaternion.slerp(qDst, frac);
        }
      }
    } else {
      const island = this.opticsDocks.get(step);
      const dock = this.islandById.get(island).maglev_dock.position;
      moverGroup.position.set(dock[0], 0, dock[2]);
      const yaw = this.dockGraspQuat.get(island);
      if (yaw) moverSeatSlot.quaternion.copy(yaw);
    }

    // 5. Attach every carrier exclusively to a single physical parent matching mechState + arm handoff.
    const armInfoByCarrier = new Map();
    for (const info of armResults.values()) {
      if (info.armState.carrier_id) armInfoByCarrier.set(info.armState.carrier_id, info);
    }

    const mounts = mechState.carrier_mounts || {};
    this.activeCarrierType = activeCid ? this._carrierTypeForStep(step, activeCid) : "microplate_96";
    for (const [cid, mountStr] of Object.entries(mounts)) {
      const cType = this._carrierTypeForStep(step, cid);
      const rec = this._ensureCarrierPlate(cid, false, cType);
      const armInfo = armInfoByCarrier.get(cid);
      if (armInfo) {
        const { armRec, islId, plan, res } = armInfo;
        const pState = res.plateState;
        if (pState === "pf400_tcp" && armRec.tcpPlateAnchor) {
          this._attachOpticsPlateToParent(
            rec,
            armRec.tcpPlateAnchor,
            `pf400_tcp:${islId}`,
            null,
            Number(res?.tcpPlateYawOffsetRad ?? 0),
          );
          continue;
        }
        if (pState === "on_deck_seat") {
          const seatRec = armRec.deckSeats.get(plan.seatId) || armRec.deckSeats.get("deck_seat_0");
          if (seatRec?.anchor) {
            this._attachOpticsPlateToParent(rec, seatRec.anchor, `carriage_deck:${islId}:${plan.seatId}`);
            continue;
          }
        }
        const ep = pState === "at_src" ? armInfo.armState.source : armInfo.armState.target;
        const epMount =
          ep?.kind === "station"
            ? `station:${ep.id}`
            : ep?.kind === "dock"
              ? `dock:${ep.id}`
              : ep?.kind === "rack"
                ? `rack:${ep.id}`
                : mountStr;
        if (this._mountOpticsPlateAtMountString(rec, cid, epMount, moverSeatSlot, OPTICS_D1_RACK_POSITIONS)) {
          continue;
        }
      }
      this._mountOpticsPlateAtMountString(rec, cid, mountStr, moverSeatSlot, OPTICS_D1_RACK_POSITIONS);
    }

    this._updateOpticsStationMarker(opSlot);
    this._updateOpticsCalibrationBeacon(step);

    if (updateShadow) {
      this.lighting?.invalidate?.();
    }
  }

  _updateOpticsCalibrationBeacon(step) {
    const beacon = this.opticsCalibrationBeacon;
    if (!beacon) return;
    const isBalance = Boolean(this._isOptics() && step?.action === "balance" && step?.asset === "rgb_imager");
    beacon.visible = isBalance;
    if (!isBalance) return;

    const stRec = this.midStations.get("rgb_imager");
    const doorNode = stRec?.inst?.getObjectByName("TopLoadingDoor");
    if (stRec?.seatAnchor) {
      stRec.seatAnchor.getWorldPosition(beacon.position);
      let topY = beacon.position.y + 0.04;
      if (doorNode) {
        stRec.wrapper?.updateMatrixWorld(true);
        const doorBox = new Box3().setFromObject(doorNode);
        if (!doorBox.isEmpty()) topY = Math.max(topY, doorBox.max.y + 0.004);
      }
      beacon.position.y = topY;
    } else {
      const slot = this.slotByAsset.get("rgb_imager")?.slot;
      const sx = Number(slot?.position?.[0] ?? 1.9225);
      const sz = Number(slot?.position?.[2] ?? 4.0867);
      beacon.position.set(sx, BENCH_TOP_Y_M + 0.355, sz);
    }
    const p = clamp01(this.stepPhase);
    const { sweepBar, frameMat, sweepMat } = beacon.userData || {};
    if (sweepBar) {
      sweepBar.position.z = Math.sin(p * Math.PI * 4) * 0.04;
    }
    if (frameMat) {
      frameMat.opacity = 0.56 + 0.16 * Math.sin(p * Math.PI * 6);
    }
    if (sweepMat) {
      sweepMat.opacity = 0.72 + 0.2 * Math.abs(Math.cos(p * Math.PI * 4));
    }
  }

  _updateBackgroundMovers(timeSec) {
    if (this.dispatchMovers || this.opticsMover) return;
    const period = Number(this.kinematics?.maglev_schedule?.background_loop?.period_s || 16.0);
    const phase = ((timeSec / period) % 1 + 1) % 1;
    const mainXZ = this.mainMover
      ? { x: this.mainMover.position.x, z: this.mainMover.position.z }
      : null;
    const resolved = resolveCollisionFreeBgPositions(this.bgMovers, phase, mainXZ, this.tileMap, {
      minSepM: 0.24,
      safeClearanceM: 0.34,
    });
    for (let i = 0; i < this.bgMovers.length; i++) {
      const pt = resolved[i];
      if (pt) this.bgMovers[i].group.position.set(pt.x, 0, pt.z);
    }
  }

  _carrierTypeForStep(step, carrierId) {
    const activeCid = step?.carrier_id || step?.scene?.active_carrier || null;
    if (this._carrierOverrideType && carrierId && carrierId === activeCid) {
      return this._carrierOverrideType;
    }
    return resolveMaglevCarrierTypeForId(step, carrierId);
  }

  _ensureCarrierPlate(carrierId, quarantined, carrierType = "microplate_96") {
    const normType = normalizeMaglevCarrierType(carrierType, { carrierId });
    const existing = this.carrierPlates.get(carrierId);
    const desiredHex = carrierHexColor(carrierId, quarantined);
    if (
      existing &&
      existing.colorHex === desiredHex &&
      existing.carrierType === normType &&
      Boolean(existing.quarantined) === Boolean(quarantined)
    ) {
      existing.quarantined = Boolean(quarantined);
      return existing;
    }
    if (existing) {
      existing.mesh.removeFromParent();
    }
    const mesh = this._makePhysicalCarrier(normType, desiredHex, `l5_carrier_${carrierId}_${normType}`, {
      quarantined: Boolean(quarantined),
    });
    const rec = {
      carrierId,
      carrierType: normType,
      mesh,
      quarantined: Boolean(quarantined),
      colorHex: desiredHex,
      parentKind: "none",
    };
    this.carrierPlates.set(carrierId, rec);
    return rec;
  }

  _placeCarrierAtStaticLocation(carrierRec, locStr) {
    if (!locStr) {
      carrierRec.mesh.removeFromParent();
      carrierRec.parentKind = "hidden";
      return;
    }
    // 1. Quarantine pad on Island C2
    if (locStr === "bench_c2:quarantine") {
      this.hallRoot.add(carrierRec.mesh);
      const [qx, qy, qz] = BENCH_STAGING_PADS.C2_QUARANTINE;
      carrierRec.mesh.position.set(qx, qy + 0.002, qz);
      carrierRec.mesh.rotation.set(0, 0, 0);
      carrierRec.parentKind = "quarantine_pad";
      return;
    }
    // 2. Island maglev dock
    const dockMatch = locStr.match(/^([A-D]\d)\.maglev_dock$/);
    if (dockMatch) {
      const isl = this.islandById.get(dockMatch[1]);
      if (isl?.maglev_dock?.position) {
        this.hallRoot.add(carrierRec.mesh);
        carrierRec.mesh.position.set(
          Number(isl.maglev_dock.position[0]),
          L5_SEAT_H_M,
          Number(isl.maglev_dock.position[2]),
        );
        carrierRec.mesh.rotation.set(0, 0, 0);
        carrierRec.parentKind = `dock:${dockMatch[1]}`;
        return;
      }
    }
    // 3. Bench staging pad (bench_a2:*, bench_b1:*, bench_c2:*, bench_d1:*)
    const benchMatch = locStr.match(/^bench_([a-d]\d):/);
    if (benchMatch) {
      const iid = benchMatch[1].toUpperCase();
      const pad = BENCH_STAGING_PADS[iid];
      if (pad) {
        this.hallRoot.add(carrierRec.mesh);
        carrierRec.mesh.position.set(pad[0], pad[1], pad[2]);
        carrierRec.mesh.rotation.set(0, 0, 0);
        carrierRec.parentKind = `bench:${iid}`;
        return;
      }
    }
    // 4. Known device seat (device_id:slot)
    const devId = locStr.split(":")[0];
    const assetId = this.deviceToAsset.get(devId);
    const stRec = assetId ? this.midStations.get(assetId) : null;
    if (stRec?.seatAnchor) {
      this._setStationDummiesVisible(stRec, false);
      stRec.seatAnchor.add(carrierRec.mesh);
      carrierRec.mesh.position.set(0, 0, 0);
      carrierRec.mesh.rotation.set(0, 0, 0);
      carrierRec.parentKind = `station:${assetId}`;
      return;
    }
    carrierRec.mesh.removeFromParent();
    carrierRec.parentKind = "hidden";
  }

  _findHandoffTiles(ho) {
    return resolveHandoffTiles(this.kinematics, this.layout, this.variantName, ho).tiles;
  }

  _currentStep() {
    const steps = this.activeVariant?.steps || [];
    if (!steps.length) return null;
    const idx = Math.max(0, Math.min(steps.length - 1, this.currentStepIndex));
    return steps[idx];
  }

  _resolveStepIntraIslandPlan(step, stRec, armRec) {
    if (!step || !stRec || !armRec) return null;
    const dstPlan = stRec.spec?.pf400_pick_place;
    if (!dstPlan?.keyframes) return null;
    const dstRailU = Number(dstPlan.rail_u);
    const dstRow = stRec.spec?.row || "R";
    const dockPlan = armRec.spec?.dock_pick_place;
    let srcKind = "dock";
    let srcStation = null;
    let srcRailU = Number(dockPlan?.rail_u ?? armRec.defaultRailU);
    let srcKeyframes = dockPlan?.keyframes || null;
    let srcRow = armRec.dockRow || "L";

    // Trace active carrier's previous recorded step to detect intra-island station-to-station transport
    const steps = this.activeVariant?.steps || [];
    const activeCid = step.carrier_id || step.scene?.active_carrier || null;
    if (activeCid && this.currentStepIndex > 0) {
      for (let i = this.currentStepIndex - 1; i >= 0; i--) {
        const prev = steps[i];
        if (!prev) continue;
        const prevCid = prev.carrier_id || prev.scene?.active_carrier || null;
        if (prevCid !== activeCid) continue;
        if (prev.maglev_handoff) {
          // Arrived via maglev at this island's dock
          srcKind = "dock";
          break;
        }
        const prevSt = prev.asset ? this.midStations.get(prev.asset) : null;
        if (prevSt && prevSt.island === stRec.island && prevSt.asset !== stRec.asset && prevSt.spec?.pf400_pick_place?.keyframes) {
          srcKind = "station";
          srcStation = prevSt;
          srcRailU = Number(prevSt.spec.pf400_pick_place.rail_u);
          srcKeyframes = prevSt.spec.pf400_pick_place.keyframes;
          srcRow = prevSt.spec.row || "R";
        }
        break;
      }
    }

    const ca = this.kinematics?.carriage_assembly || {};
    const ikArm = (armRec.isDualArm ? ca.dual_arm_6seat?.pf400_deck_seat_ik : null) || ca.deck_seat_ik?.[armRec.armAsset];
    const elbowByRow = armRec.spec?.deck_seat_elbow_by_row || { L: "neg_z_elbow", R: "pos_z_elbow" };
    // Match source/destination approach j2 sign so the arm unfolds cleanly in the target half-space
    const srcElbow = elbowKeyForKeyframes(srcKeyframes, elbowByRow[srcRow] || "neg_z_elbow");
    const dstElbow = elbowKeyForKeyframes(dstPlan.keyframes, elbowByRow[dstRow] || "pos_z_elbow");
    const parkRailU = this._safeProcessParkRailU(armRec, dstRailU);

    // Strictly obey F2 preferred_aisle_elbow_by_seat across all 3 PF400 arm variants so every
    // onboard deck_place / deck_pick stays tucked inside the central aisle with zero neighbor collision
    // (including 42/54 mm high SBS racks and Wave S3 instruments such as A2-04 unchained_sunscreen).
    const preferredElbowBySeat =
      this.kinematics?.carrier_clearances?.companion_parking_audit?.preferred_aisle_elbow_by_seat || {
        deck_seat_0: "pos_z_elbow",
        deck_seat_1: "neg_z_elbow",
        deck_seat_2: "pos_z_elbow",
        deck_seat_3: "neg_z_elbow",
      };
    const seatsMatchingDst = DECK_SEAT_IDS.filter((sid) => preferredElbowBySeat[sid] === dstElbow);
    const pool = seatsMatchingDst.length ? seatsMatchingDst : DECK_SEAT_IDS;
    let seatId;
    if (stRec.asset === "mermade_192e") {
      seatId = "deck_seat_3";
    } else if (stRec.asset === "liquid_handler") {
      seatId = pool[0];
    } else {
      seatId = pool[Math.abs(this.currentStepIndex) % pool.length];
    }
    // Always execute both deck_place and deck_pick using F2 preferred_aisle_elbow_by_seat[seatId]
    // so onboard 2x2 carriage access stays strictly inside the central aisle across all 73 hall slots.
    const preferredDeckElbow = preferredElbowBySeat[seatId] || dstElbow;
    const deckSrcElbow = preferredDeckElbow;
    const deckDstElbow = preferredDeckElbow;
    const srcDeckWaypoints = ikArm?.seats?.[seatId]?.[deckSrcElbow]?.approach_waypoints || null;
    const dstDeckWaypoints = ikArm?.seats?.[seatId]?.[deckDstElbow]?.approach_waypoints || null;
    const srcTransitStow = ikArm?.transit_stow?.[deckSrcElbow] || null;
    const dstTransitStow = ikArm?.transit_stow?.[deckDstElbow] || null;

    const srcGrip = srcStation
      ? {
          gripMode: srcStation.gripMode,
          gripOpenM: srcStation.gripOpenM,
          gripClosedM: srcStation.gripClosedM,
          tcpPlateYawOffsetRad: srcStation.tcpPlateYawOffsetRad,
        }
      : {
          gripMode: "landscape",
          gripOpenM: PF400_LANDSCAPE_OPEN_M,
          gripClosedM: PF400_LANDSCAPE_CLOSED_M,
          tcpPlateYawOffsetRad: 0,
        };
    const dstGrip = {
      gripMode: stRec.gripMode,
      gripOpenM: stRec.gripOpenM,
      gripClosedM: stRec.gripClosedM,
      tcpPlateYawOffsetRad: stRec.tcpPlateYawOffsetRad,
    };

    return {
      srcKind,
      srcStation,
      srcRailU,
      dstRailU,
      parkRailU,
      deltaU: Math.abs(dstRailU - srcRailU),
      srcKeyframes,
      dstKeyframes: dstPlan.keyframes,
      srcRow,
      dstRow,
      srcElbow: deckSrcElbow,
      dstElbow: deckDstElbow,
      srcGrip,
      dstGrip,
      seatId,
      srcDeckWaypoints,
      dstDeckWaypoints,
      srcTransitStow,
      dstTransitStow,
    };
  }

  // Only the campaign illustration has gaps between a delivery and the
  // next pickup. A return uses display time only, never a recorded command.
  _emptyApproach(step) {
    const prev = this.activeVariant?.steps?.[this.currentStepIndex - 1];
    const src = prev?.maglev_handoff?.dst_island || prev?.island;
    const dst = step?.maglev_handoff?.src_island || step?.island;
    if (!src || !dst || src === dst || this.dispatchMovers || this._isOptics()) return null;
    return this._findHandoffTiles({ src_island: src, dst_island: dst });
  }

  _evaluateCurrentFrame({ updateShadow = false } = {}) {
    const step = this._currentStep();
    if (!step) return;
    this._lastTransportState = null;
    if (this._isOptics()) {
      this._evaluateOpticsFrame(step, { updateShadow });
      return;
    }
    // The dock-only recording has no arm actions. Rebind the rest pose as
    // stations stream in, then move only the two carriers on subsequent frames.
    if (this.dispatchMovers && this._parkedStationCount === this.midStations.size) {
      this._placeDispatch(step);
      if (updateShadow) this.lighting?.invalidate?.();
      return;
    }

    // 1. Reset all stations to rest and all PF400 arms to folded high transit_stow at their dock rail_u
    for (const stRec of this.midStations.values()) {
      this._resetStationNodes(stRec);
      if (stRec.alignedLocalQuat) stRec.seatAnchor.quaternion.copy(stRec.alignedLocalQuat);
      this._setStationDummiesVisible(stRec, false);
    }
    for (const armRec of this.arms.values()) {
      if (armRec.isDualArm && armRec.dualArmMode === "xarm6_active") {
        const specB = resolveDualArmInterlockSpec(this.kinematics, "xarm6_active");
        this._applyXarm6InterlockPose(armRec, specB);
        if (specB.pf400HighStowPose) {
          this._poseArm(armRec, {
            rail_u: armRec.pose.rail_u,
            ...specB.pf400HighStowPose,
            gripper: 0.11946,
          });
        }
      } else {
        if (armRec.isDualArm) {
          this._applyXarm6InterlockPose(armRec, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
        }
        this._poseArmToTransitStow(armRec, armRec.defaultRailU);
      }
    }

    if (this.dispatchMovers) {
      this._parkedStationCount = this.midStations.size;
      this._placeDispatch(step);
      if (updateShadow) this.lighting?.invalidate?.();
      return;
    }

    // 2. Place all carriers at their step scene locations first
    const approach = this._emptyApproach(step);
    const returning = approach && this.stepPhase < 1 / 3;
    const poseStep = returning ? this.activeVariant.steps[this.currentStepIndex - 1] : step;
    const locs = poseStep.scene?.carrier_locations || {};
    const statuses = poseStep.scene?.carrier_status || {};
    const seenCarriers = new Set(Object.keys(locs));
    if (poseStep.carrier_id) seenCarriers.add(poseStep.carrier_id);

    for (const [cid, rec] of this.carrierPlates.entries()) {
      if (!seenCarriers.has(cid)) {
        rec.mesh.removeFromParent();
        rec.parentKind = "hidden";
      }
    }
    for (const cid of seenCarriers) {
      const isQ = statuses[cid] === "quarantined";
      const cType = this._carrierTypeForStep(poseStep, cid);
      const rec = this._ensureCarrierPlate(cid, isQ, cType);
      this._placeCarrierAtStaticLocation(rec, locs[cid]);
    }

    if (returning) {
      const pt = sampleTileSequence(approach, smoothstep(3 * this.stepPhase), this.tileMap, { closed: false });
      this.mainMover.position.set(pt.x, 0, pt.z);
      this._updateBackgroundMovers(this.bgTimeSec);
      this._updateCompanionCarriers(null, null, null);
      if (updateShadow) this.lighting?.invalidate?.();
      return;
    }

    const activeCid = step.carrier_id || step.scene?.active_carrier || null;
    const activeCarrierType = activeCid
      ? this._carrierTypeForStep(step, activeCid)
      : this._carrierOverrideType || resolveMaglevCarrierTypeForStep(step);
    this.activeCarrierType = activeCarrierType;
    const activePlate = activeCid
      ? this._ensureCarrierPlate(activeCid, statuses[activeCid] === "quarantined", activeCarrierType)
      : null;
    const p = approach ? (3 * this.stepPhase - 1) / 2 : this.stepPhase;
    let activeTransportIslId = null;
    let activeTransportRes = null;
    let activeTransportPlan = null;

    // 3. Animate active step FIRST (so mainMover XZ is finalized before resolving collision-free bg movers)
    const ho = step.maglev_handoff;
    if (ho) {
      const srcIsl = ho.src_island || "A2";
      const dstIsl = ho.dst_island || "B1";
      const srcArm = this.arms.get(srcIsl);
      const dstArm = this.arms.get(dstIsl);
      const tiles = this._findHandoffTiles(ho);

      const moveFraction = p < 0.24 ? 0 : p > 0.78 ? 1 : smoothstep((p - 0.24) / (0.78 - 0.24));
      if (tiles) {
        const sample = sampleTileSequence(tiles, moveFraction, this.tileMap, { closed: false });
        this.mainMover.position.set(sample.x, 0, sample.z);
      } else {
        const sPos = this.islandById.get(srcIsl)?.maglev_dock?.position || [-1.62, 0, -1.56];
        const dPos = this.islandById.get(dstIsl)?.maglev_dock?.position || [1.98, 0, -1.56];
        this.mainMover.position.set(lerp(sPos[0], dPos[0], moveFraction), 0, lerp(sPos[2], dPos[2], moveFraction));
      }

      // Smoothly slerp mainMoverPlateSlot orientation between src dock grasp yaw and dst dock grasp yaw (0 deg handoff jump)
      const qSrc = this.dockGraspQuat?.get(srcIsl) || new Quaternion();
      const qDst = this.dockGraspQuat?.get(dstIsl) || qSrc;
      this.mainMoverPlateSlot.quaternion.copy(qSrc).slerp(qDst, moveFraction);

      if (p < 0.24 && srcArm?.spec?.dock_pick_place?.keyframes) {
        if (srcArm.isDualArm && srcArm.dualArmMode !== "pf400_active") {
          srcArm.dualArmMode = "pf400_active";
          this._applyXarm6InterlockPose(srcArm, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
        }
        const dockElbow = elbowKeyForKeyframes(
          srcArm.spec.dock_pick_place.keyframes,
          srcArm.spec?.deck_seat_elbow_by_row?.[srcArm.dockRow] || "neg_z_elbow",
        );
        const dockStow = this._transitStowForArm(srcArm, dockElbow);
        const pose = interpolatePf400Keyframes(srcArm.spec.dock_pick_place.keyframes, p / 0.24, {
          direction: "place",
          stowPose: dockStow,
          armAsset: srcArm.armAsset,
        });
        this._poseArm(srcArm, pose);
        activeTransportIslId = srcIsl;
        activeTransportRes = { mode: "maglev_handoff", transportPhase: "dock_place", carrying: pose.carrying };
        activeTransportPlan = {
          seatId: dockElbow === "pos_z_elbow" ? "deck_seat_2" : "deck_seat_3",
          srcElbow: dockElbow,
          dstElbow: dockElbow,
        };
        if (activePlate) {
          if (pose.carrying && srcArm.tcpPlateAnchor) {
            srcArm.tcpPlateAnchor.add(activePlate.mesh);
            activePlate.mesh.position.set(0, 0, 0);
            activePlate.mesh.rotation.set(0, 0, 0);
            activePlate.parentKind = `pf400_tcp:${srcIsl}`;
          } else {
            this.mainMoverPlateSlot.add(activePlate.mesh);
            activePlate.mesh.position.set(0, 0, 0);
            activePlate.mesh.rotation.set(0, 0, 0);
            activePlate.parentKind = "maglev_mover";
          }
        }
      } else if (p <= 0.78) {
        if (activePlate) {
          this.mainMoverPlateSlot.add(activePlate.mesh);
          activePlate.mesh.position.set(0, 0, 0);
          activePlate.mesh.rotation.set(0, 0, 0);
          activePlate.parentKind = "maglev_mover";
        }
      } else if (dstArm?.spec?.dock_pick_place?.keyframes) {
        if (dstArm.isDualArm && dstArm.dualArmMode !== "pf400_active") {
          dstArm.dualArmMode = "pf400_active";
          this._applyXarm6InterlockPose(dstArm, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
        }
        const dockElbow = elbowKeyForKeyframes(
          dstArm.spec.dock_pick_place.keyframes,
          dstArm.spec?.deck_seat_elbow_by_row?.[dstArm.dockRow] || "neg_z_elbow",
        );
        const dockStow = this._transitStowForArm(dstArm, dockElbow);
        const pose = interpolatePf400Keyframes(dstArm.spec.dock_pick_place.keyframes, (p - 0.78) / 0.22, {
          direction: "pick",
          stowPose: dockStow,
          armAsset: dstArm.armAsset,
        });
        this._poseArm(dstArm, pose);
        activeTransportIslId = dstIsl;
        activeTransportRes = { mode: "maglev_handoff", transportPhase: "dock_pick", carrying: pose.carrying };
        activeTransportPlan = {
          seatId: dockElbow === "pos_z_elbow" ? "deck_seat_2" : "deck_seat_3",
          srcElbow: dockElbow,
          dstElbow: dockElbow,
        };
        if (activePlate) {
          if (pose.carrying && dstArm.tcpPlateAnchor) {
            dstArm.tcpPlateAnchor.add(activePlate.mesh);
            activePlate.mesh.position.set(0, 0, 0);
            activePlate.mesh.rotation.set(0, 0, 0);
            activePlate.parentKind = `pf400_tcp:${dstIsl}`;
          } else {
            this.mainMoverPlateSlot.add(activePlate.mesh);
            activePlate.mesh.position.set(0, 0, 0);
            activePlate.mesh.rotation.set(0, 0, 0);
            activePlate.parentKind = "maglev_mover";
          }
        }
      }
    } else {
      // Instrument or Agent step
      const stRec = this.midStations.get(step.asset);
      const islId = stRec?.island || step.island;
      const armRec = this.arms.get(islId);

      // Park main mover cleanly at active island's dock
      const dockPos = this.islandById.get(islId)?.maglev_dock?.position;
      if (dockPos) {
        this.mainMover.position.set(Number(dockPos[0]), 0, Number(dockPos[2]));
      }
      const qDock = this.dockGraspQuat?.get(islId);
      if (qDock) this.mainMoverPlateSlot.quaternion.copy(qDock);

      if (stRec) {
        this._applyStationMotionPhase(stRec, p);
        this._setStationDummiesVisible(stRec, false);

        const plan = this._resolveStepIntraIslandPlan(step, stRec, armRec);
        if (plan?.srcStation) {
          this._setStationDummiesVisible(plan.srcStation, false);
        }
        const isThreePhase = Boolean(plan && plan.deltaU >= INTRA_ISLAND_TRANSIT_THRESHOLD_M);

        // Smooth quaternion self-centering from exact PF400 grasp yaw to bay-aligned yaw after release
        if (stRec.graspLocalQuat && stRec.alignedLocalQuat) {
          const alignStart = isThreePhase ? 0.218 : 0.142;
          const alignEnd = isThreePhase ? 0.248 : 0.230;
          const alignT =
            p <= alignStart ? 0 : p >= alignEnd ? 1 : smoothstep((p - alignStart) / Math.max(0.01, alignEnd - alignStart));
          stRec.seatAnchor.quaternion.copy(stRec.graspLocalQuat).slerp(stRec.alignedLocalQuat, alignT);
        }

        if (armRec && plan && p < 0.26) {
          if (armRec.isDualArm && armRec.dualArmMode !== "pf400_active") {
            armRec.dualArmMode = "pf400_active";
            this._applyXarm6InterlockPose(armRec, resolveDualArmInterlockSpec(this.kinematics, "pf400_active"));
          }
          const res = evaluateIntraIslandTransport({
            ...plan,
            armAsset: armRec.armAsset,
            progress: p / 0.26,
          });
          activeTransportIslId = islId;
          activeTransportRes = res;
          activeTransportPlan = plan;
          this._poseArm(armRec, res);
          this._lastTransportState = {
            mode: res.mode,
            transportPhase: res.transportPhase,
            plateState: res.plateState,
            seatId: res.mode === "three_phase" ? plan.seatId : null,
            srcKind: plan.srcKind,
            srcRailU: Math.round(plan.srcRailU * 1e4) / 1e4,
            dstRailU: Math.round(plan.dstRailU * 1e4) / 1e4,
            parkRailU: Math.round(plan.parkRailU * 1e4) / 1e4,
            deltaU: Math.round(plan.deltaU * 1e4) / 1e4,
            srcElbow: plan.srcElbow,
            dstElbow: plan.dstElbow,
          };

          // Open source station access & symmetrically align seatAnchor to graspLocalQuat before grip closes (0.00 deg handoff)
          if (res.transportPhase === "src_pick" && plan.srcStation) {
            this._applyStationMotionPhase(plan.srcStation, 0.16);
            if (plan.srcStation.graspLocalQuat && plan.srcStation.alignedLocalQuat) {
              const subU = Number(res.subProgress ?? 0);
              const srcAlignT = subU >= 0.42 ? 1 : smoothstep(subU / 0.42);
              plan.srcStation.seatAnchor.quaternion
                .copy(plan.srcStation.alignedLocalQuat)
                .slerp(plan.srcStation.graspLocalQuat, srcAlignT);
            }
          }

          if (activePlate && !activePlate.quarantined) {
            if (res.plateState === "at_src") {
              if (plan.srcStation?.seatAnchor) {
                plan.srcStation.seatAnchor.add(activePlate.mesh);
                activePlate.mesh.position.set(0, 0, 0);
                activePlate.mesh.rotation.set(0, 0, 0);
                activePlate.parentKind = `station:${plan.srcStation.asset}`;
              } else {
                this.mainMoverPlateSlot.add(activePlate.mesh);
                activePlate.mesh.position.set(0, 0, 0);
                activePlate.mesh.rotation.set(0, 0, 0);
                activePlate.parentKind = "maglev_mover";
              }
            } else if (res.plateState === "pf400_tcp" && armRec.tcpPlateAnchor) {
              armRec.tcpPlateAnchor.add(activePlate.mesh);
              activePlate.mesh.position.set(0, 0, 0);
              activePlate.mesh.rotation.set(0, Number(res?.tcpPlateYawOffsetRad ?? 0), 0);
              activePlate.parentKind = `pf400_tcp:${islId}`;
            } else if (res.plateState === "on_deck_seat") {
              const seatRec = armRec.deckSeats.get(plan.seatId) || armRec.deckSeats.get("deck_seat_0");
              if (seatRec?.anchor) {
                seatRec.anchor.add(activePlate.mesh);
                activePlate.mesh.position.set(0, 0, 0);
                activePlate.mesh.rotation.set(0, 0, 0);
                activePlate.parentKind = `carriage_deck:${islId}:${plan.seatId}`;
              }
            } else {
              stRec.seatAnchor.add(activePlate.mesh);
              activePlate.mesh.position.set(0, 0, 0);
              activePlate.mesh.rotation.set(0, 0, 0);
              activePlate.parentKind = `station:${stRec.asset}`;
            }
          }
        } else {
          // Process phase (p >= 0.26): park carriage at safe unobstructed rail standby with arm folded high in transit_stow,
          // preserving State B (xarm6_active) high-stow interlock (z=0.96 m) when dual-arm State B is engaged.
          if (armRec && plan) {
            const parkU = this._safeProcessParkRailU(armRec, plan.dstRailU);
            if (armRec.isDualArm && armRec.dualArmMode === "xarm6_active") {
              const specB = resolveDualArmInterlockSpec(this.kinematics, "xarm6_active");
              this._applyXarm6InterlockPose(armRec, specB);
              if (specB.pf400HighStowPose) {
                this._poseArm(armRec, {
                  rail_u: parkU,
                  ...specB.pf400HighStowPose,
                  gripper: 0.11946,
                });
              }
            } else {
              this._poseArmToTransitStow(armRec, parkU, plan.dstElbow);
            }
            this._lastTransportState = {
              mode: isThreePhase ? "three_phase" : "direct",
              transportPhase: "station_process",
              plateState: "at_dst",
              seatId: null,
              srcKind: plan.srcKind,
              srcRailU: Math.round(plan.srcRailU * 1e4) / 1e4,
              dstRailU: Math.round(plan.dstRailU * 1e4) / 1e4,
              parkRailU: Math.round(parkU * 1e4) / 1e4,
              deltaU: Math.round(plan.deltaU * 1e4) / 1e4,
              srcElbow: plan.srcElbow,
              dstElbow: plan.dstElbow,
            };
          }
          if (activePlate && !activePlate.quarantined && stRec.seatAnchor) {
            stRec.seatAnchor.add(activePlate.mesh);
            activePlate.mesh.position.set(0, 0, 0);
            activePlate.mesh.rotation.set(0, 0, 0);
            activePlate.parentKind = `station:${stRec.asset}`;
          }
        }
      }
    }

    // 4. Resolve collision-free background cruising movers & 2x2 companion carriage carriers
    this._updateBackgroundMovers(this.bgTimeSec);
    this._updateCompanionCarriers(activeTransportIslId, activeTransportRes, activeTransportPlan);

    // Keep shadow map crisp on step changes / periodic animation ticks
    if (updateShadow) {
      this.lighting?.invalidate?.();
    }
  }

  _opticsDeviceCameraPose(asset, slotInfo) {
    const st = asset ? this.kinematics?.stations?.[asset] : null;
    if (st?.camera_closeup) {
      const profile = asset === "plate_shaker" ? OPTICS_SHAKER_VIEW : undefined;
      return hallDevicePose(asset, st.camera_closeup, profile);
    }
    const slot = slotInfo?.slot || (asset ? this.slotByAsset.get(asset)?.slot : null);
    if (slot?.position) {
      const cfg = OPTICS_FAR_STATION_CAMERAS[asset || slot.asset] || null;
      const facesPosX = slot.faces === "+X";
      const azDeg = cfg?.azimuthDeg ?? (facesPosX ? 110 : -70);
      const elDeg = cfg?.elevationDeg ?? 46;
      const radius = cfg?.radiusM ?? 1.55;
      const fov = cfg?.fovDeg ?? 38;
      const yOff = cfg?.targetYOffsetM ?? 0.215;
      const target = new Vector3(Number(slot.position[0]), BENCH_TOP_Y_M + yOff, Number(slot.position[2]));
      const rad = Math.PI / 180;
      const pos = new Vector3()
        .setFromSphericalCoords(radius, (90 - elDeg) * rad, azDeg * rad)
        .add(target);
      return { pos, target, fov };
    }
    const mp = this.opticsMover?.group.visible
      ? this.opticsMover.group.position
      : new Vector3(...OPTICS_TRANSPORT_CORRIDOR_VIEW.target);
    return {
      pos: new Vector3(mp.x - 1.55, 1.55, mp.z + 1.15),
      target: new Vector3(mp.x, 0.22, mp.z),
      fov: 36,
    };
  }

  _cameraPoseForMode(mode, { assetOverride = null, islandOverride = null } = {}) {
    const step = this._currentStep();
    const optics = this._isOptics();
    const explicitOpticsSlot =
      optics && assetOverride
        ? this.slotByCode.get(assetOverride) || this.slotByAsset.get(assetOverride) || null
        : null;
    const opticsSlot = optics ? explicitOpticsSlot || this._resolveOpticsSlot(step, { assetOverride }) : null;
    const asset = explicitOpticsSlot?.slot?.asset || assetOverride || step?.asset;
    const islId =
      islandOverride ||
      this.midStations.get(asset)?.island ||
      opticsSlot?.island?.id ||
      step?.maglev_handoff?.src_island ||
      (step?.island && step.island !== "spine" ? step.island : "A2");

    if (mode === "device") {
      if (optics) {
        // During a handoff the station close-up can exclude the entire carriage.
        // Frame the rail stroke side-on, with room for both the gripper and deck.
        if (!assetOverride && step?.kind === "handling") {
          const move = step.mechanical_events?.find(ev => ev.kind === "arm_pick_place");
          const arm = this.arms.get(step.island);
          if (arm && Number.isFinite(move?.rail_u_src) && Number.isFinite(move.rail_u_dst)) {
            const midU = (move.rail_u_src + move.rail_u_dst) / 2;
            const target = new Vector3(arm.centerX, 0.36, arm.sgn * (arm.fence + midU + 0.12));
            const span = Math.abs(move.rail_u_dst - move.rail_u_src) + 1.6;
            const aspect = Math.max(1.35, this.camera.aspect);
            const distance = Math.max(1.95, span / aspect) / (2 * Math.tan(Math.PI / 10));
            const side = opticsSlot?.slot?.faces === "-X" ? -1 : 1;
            const pos = new Vector3(side * 0.40, 1, 0.11).setLength(distance).add(target);
            return { pos, target, fov: 36 };
          }
        }
        const isTransport = !explicitOpticsSlot && !assetOverride && this._isOpticsTransportStep(step);
        if (!isTransport) {
          return this._opticsDeviceCameraPose(asset, opticsSlot);
        }
        return this._opticsDeviceCameraPose(null, null);
      }
      const st = this.kinematics?.stations?.[asset];
      if (st?.camera_closeup) return hallDevicePose(asset, st.camera_closeup);
      // Fallback for maglev handoff: follow active mover closely from elevated spine corridor
      const mp = this.mainMover?.position || new Vector3(0, 0, 0);
      return {
        pos: new Vector3(mp.x + 1.35, 1.35, mp.z + 1.85),
        target: new Vector3(mp.x, 0.25, mp.z),
        fov: 38,
      };
    }

    if (mode === "island") {
      if (this.dispatchMovers) {
        return { pos: new Vector3(0.18, 8.6, 2.9), target: new Vector3(0.18, 0.18, 0), fov: 32 };
      }
      if (optics && !islandOverride && !explicitOpticsSlot && this._isOpticsTransportStep(step)) {
        return {
          pos: new Vector3(...OPTICS_TRANSPORT_CORRIDOR_VIEW.position),
          target: new Vector3(...OPTICS_TRANSPORT_CORRIDOR_VIEW.target),
          fov: OPTICS_TRANSPORT_CORRIDOR_VIEW.fovDeg,
        };
      }
      // Look along the instrument's front normal, across the transfer rail.
      const isl = this.islandById.get(islId) || this.islandById.get("A2");
      if (!isl?.rail) return this._cameraPoseForMode("panorama");
      const cx = Number(isl.center_x);
      const length = Number(isl.rail.length);
      const cz = (isl.rail.start[2] + isl.rail.end[2]) / 2;
      const faces = opticsSlot?.slot?.faces || this.slotByAsset.get(asset)?.slot?.faces;
      const side = faces === "+X" ? 1 : -1;
      const distance = Math.max(1, length / 4.7);
      const target = new Vector3(cx, 0.45, cz);
      return {
        pos: new Vector3(4.05 * side, 5, 0.4).multiplyScalar(distance).add(target),
        target,
        fov: 33,
      };
    }

    // Frame both banks of instruments and the complete east end of the track.
    // Keep the panorama stable while higher-detail models finish streaming.
    return {
      pos: new Vector3(3.7, 10.4, 24.6),
      target: new Vector3(-0.49, 0.17, 1.26),
      fov: 18.6,
    };
  }

  setCameraMode(mode, { immediate = false, manual = false, asset = null, island = null } = {}) {
    if (!["panorama", "island", "device"].includes(mode)) return;
    this.cameraMode = mode;
    this._userOrbit = false;
    if (manual) this.autoCamera = false;
    this._renderCameraBar();

    const goal = this._cameraPoseForMode(mode, { assetOverride: asset, islandOverride: island });
    // Keep the same horizontal field on narrow split panes.
    const referenceAspect = mode === "panorama" ? 1.94 : mode === "island" ? 1.6 : 1.35;
    const scale = Math.max(1, referenceAspect / this.camera.aspect);
    goal.fov = 360 / Math.PI * Math.atan(Math.tan(goal.fov * Math.PI / 360) * scale);
    const unchanged = this.camera.position.distanceToSquared(goal.pos) < 1e-16 &&
      this.controls.target.distanceToSquared(goal.target) < 1e-16 && Math.abs(this.camera.fov - goal.fov) < 1e-8;
    if (immediate || unchanged) {
      this._camTween = null;
      this._applyingCamera = true;
      this.camera.fov = goal.fov;
      this.camera.updateProjectionMatrix();
      this.camera.position.copy(goal.pos);
      this.controls.target.copy(goal.target);
      this.controls.update();
      this._applyingCamera = false;
      this.renderFrame();
    } else {
      this._camTween = {
        startPos: this.camera.position.clone(),
        startTarget: this.controls.target.clone(),
        startFov: this.camera.fov,
        endPos: goal.pos,
        endTarget: goal.target,
        endFov: goal.fov,
        t: 0,
        duration: 0.55,
      };
    }
    this.onCameraChange?.(mode);
  }

  setAutoCamera(val) {
    this.autoCamera = Boolean(val);
    this._renderCameraBar();
    if (this.autoCamera) {
      const step = this._currentStep();
      const targetMode = this._isOptics()
        ? this._autoCameraModeForStep(step)
        : step?.maglev_handoff
          ? "panorama"
          : "device";
      this.setCameraMode(targetMode, { manual: false });
    }
  }

  resetView() {
    const mode = this._isOptics() ? this._autoCameraModeForStep(this._currentStep()) : "panorama";
    this.setCameraMode(mode, { immediate: false, manual: false });
  }

  focusStation(assetId, { phase = null, immediate = true } = {}) {
    const st = this.kinematics?.stations?.[assetId];
    const hasOpticsSlot = this._isOptics() && (this.slotByAsset.has(assetId) || this.slotByCode.has(assetId));
    if (!st && !hasOpticsSlot) return false;
    if (typeof phase === "number") {
      this.stepPhase = clamp01(phase);
      this._evaluateCurrentFrame({ updateShadow: true });
    }
    this.setCameraMode("device", { immediate, manual: true, asset: assetId });
    return true;
  }

  focusCarriage(islandId = null, { immediate = true, sideOffset = 0.16, height = null, alongOffset = null } = {}) {
    const step = this._currentStep();
    const targetIsl =
      islandId ||
      this.midStations.get(step?.asset)?.island ||
      step?.maglev_handoff?.src_island ||
      "B1";
    const armRec = this.arms.get(targetIsl);
    if (!armRec) return false;
    this.hallRoot.updateMatrixWorld(true);
    const carWorld = new Vector3();
    armRec.carriageRoot.getWorldPosition(carWorld);
    const sgn = armRec.sgn;
    const isDual = Boolean(armRec.isDualArm);
    const camHeight = height ?? (isDual ? 1.12 : 0.86);
    const camAlong = alongOffset ?? (isDual ? 1.62 : 1.05);
    const targetAlong = isDual ? 0.48 : 0.34;
    // Place unobstructed close-up camera strictly inside the 600 mm central aisle on the +u side of the
    // carriage deck so front PF400, shared SBS seats (active + companion carriers), and rear xArm 6 read clearly.
    const target = new Vector3(carWorld.x, 0.27, carWorld.z + sgn * targetAlong);
    const pos = new Vector3(
      carWorld.x + sideOffset,
      camHeight,
      carWorld.z + sgn * camAlong,
    );
    this.cameraMode = "device";
    this.autoCamera = false;
    this._renderCameraBar();
    this._camTween = null;
    this._applyingCamera = true;
    this.camera.fov = 38;
    this.camera.updateProjectionMatrix();
    this.camera.position.copy(pos);
    this.controls.target.copy(target);
    this.controls.update();
    this._applyingCamera = false;
    if (immediate) this.renderFrame();
    return true;
  }

  async applyStep(stepIndex, { immediate = false, phase = null, bgTime = null, freeze = null } = {}) {
    const steps = this.activeVariant?.steps || [];
    if (!steps.length) return;
    const nextIdx = Math.max(0, Math.min(steps.length - 1, Number(stepIndex) || 0));
    if (nextIdx !== this.currentStepIndex) {
      this._carrierOverrideType = null;
    }
    this.currentStepIndex = nextIdx;
    if (typeof freeze === "boolean") this.frozen = freeze;
    if (typeof phase === "number" && Number.isFinite(phase)) {
      this.stepPhase = clamp01(phase);
    } else if (this.playing) {
      this.stepPhase = 0.0;
    } else {
      // Land on an informative mid-motion pose when manually stepping
      // (ignite clears PF400 arm to dock stow at p=0.262 with lid still ~80 deg open and level plate visible;
      //  centrifuge sits inside rotor with lid open at p=0.47)
      const step = this._currentStep();
      if (this.dispatchMovers) {
        this.stepPhase = 1;
      } else if (this._isOptics()) {
        this.stepPhase = 0;
      } else if (step?.maglev_handoff) {
        this.stepPhase = 0.50;
      } else if (step?.asset === "ignite") {
        this.stepPhase = 0.262;
      } else if (step?.asset === "centrifuge") {
        this.stepPhase = 0.47;
      } else {
        this.stepPhase = 0.48;
      }
      if (this._emptyApproach(step)) this.stepPhase = (1 + 2 * this.stepPhase) / 3;
    }
    if (typeof bgTime === "number" && Number.isFinite(bgTime)) {
      this.bgTimeSec = bgTime;
    }
    this._lastSimMs = null;

    this._evaluateCurrentFrame({ updateShadow: true });
    await this._syncCarrierPayloadForStep(this._currentStep());
    if (this.disposed) return;

    if (this.autoCamera) {
      const step = this._currentStep();
      const desired = this._isOptics()
        ? this._autoCameraModeForStep(step)
        : step?.maglev_handoff || this._emptyApproach(step)
          ? "panorama"
          : this.currentStepIndex === 0
            ? "panorama"
            : "device";
      this.setCameraMode(desired, { immediate, manual: false });
    } else {
      this.renderFrame();
    }
  }

  _stepClockFrame(nowMs) {
    if (this.disposed) return false;
    const hidden = this._isHidden();
    if (hidden) {
      this._lastFrameMs = null;
      this._lastSimMs = null;
      if (hidden !== this._renderHidden) this.renderFrame();
      return false;
    }

    let dirty = false;
    if (this._camTween) {
      const camDt =
        this._lastFrameMs === null
          ? 0
          : Math.min(0.08, Math.max(0, (nowMs - this._lastFrameMs) / 1000));
      this._lastFrameMs = nowMs;
      const tw = this._camTween;
      tw.t = Math.min(1, tw.t + camDt / tw.duration);
      const f = smoothstep(tw.t);
      this._applyingCamera = true;
      this.camera.position.lerpVectors(tw.startPos, tw.endPos, f);
      this.controls.target.lerpVectors(tw.startTarget, tw.endTarget, f);
      this.camera.fov = lerp(tw.startFov, tw.endFov, f);
      this.camera.updateProjectionMatrix();
      this.controls.update();
      this._applyingCamera = false;
      if (tw.t >= 1) this._camTween = null;
      dirty = true;
    } else {
      this._lastFrameMs = null;
    }

    const simActive = this._isSimulationActive();
    // Both dispatch and optics UIs own their simulated clock and interpolated phase.
    if (simActive && !this.dispatchMovers && !this._isOptics()) {
      if (this._lastSimMs === null) {
        this._lastSimMs = nowMs;
      } else {
        const dt = Math.min(0.08, Math.max(0, (nowMs - this._lastSimMs) / 1000));
        this._lastSimMs = nowMs;
        if (dt > 0) {
          this.bgTimeSec += dt * this.playbackSpeed;
          const displaySeconds = this._emptyApproach(this._currentStep()) ? 3.3 : 2.2;
          this.stepPhase = Math.min(1.0, this.stepPhase + (dt * this.playbackSpeed) / displaySeconds);
          this._shadowTick = (this._shadowTick + 1) % 6;
          this._evaluateCurrentFrame({ updateShadow: this._shadowTick === 0 });
          dirty = true;
        }
      }
    } else {
      this._lastSimMs = null;
    }

    const settled = this._renderMoving && !simActive && !this._camTween;
    if (dirty || settled || hidden !== this._renderHidden) {
      this.renderFrame();
    }
    return dirty;
  }

  _startLoop() {
    if (this._rafId !== null || this.disposed) return;
    const tick = (nowMs) => {
      if (this.disposed) return;
      this._rafId = globalThis.requestAnimationFrame(tick);
      this._stepClockFrame(nowMs);
    };
    this._rafId = globalThis.requestAnimationFrame(tick);
  }

  resize() {
    if (!this.canvas || this.disposed) return;
    const w = Math.max(320, this.canvas.clientWidth || this.canvas.parentElement?.clientWidth || 880);
    const h = Math.max(240, this.canvas.clientHeight || this.canvas.parentElement?.clientHeight || 480);
    const refit = this.camera.aspect !== w / h && !this._userOrbit && this.loadState?.stage1Ready;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
    this.lighting?.retier?.(w);
    if (refit) this.setCameraMode(this.cameraMode, { immediate: true });
    else this.renderFrame();
  }

  renderFrame({ fromControls = false } = {}) {
    if (this.disposed || this._rendering) return;
    if (this._isHidden()) {
      if (!this._renderHidden) this._adaptiveRender.cancel();
      this._renderHidden = true;
      this._renderMoving = false;
      return;
    }
    this._renderHidden = false;
    this._rendering = true;
    try {
      if (!fromControls) this.controls.update();
      this._renderMoving = Boolean(this._camTween) || (this._rafId !== null && this._isSimulationActive());
      this._updateReplayGuide();
      this._adaptiveRender.render(this._renderMoving);
      // The idle refinement renders a separate fullscreen pass on this renderer.
      this._sceneDrawCalls = this.renderer.info.render.calls;
      this._sceneTriangles = this.renderer.info.render.triangles;
    } finally {
      this._rendering = false;
    }
  }

  getMotionSnapshot() {
    this.hallRoot.updateMatrixWorld(true);
    const step = this._currentStep();
    const asset = step?.asset || null;
    const optics = this._isOptics();
    const opticsSlot = optics && !this._isOpticsTransportStep(step) ? this._resolveOpticsSlot(step) : null;
    const opticsTargetAsset = opticsSlot?.slot?.asset || (asset && asset !== "pf400_z750" ? asset : null);
    const stRec = (optics ? opticsTargetAsset : asset) ? this.midStations.get(optics ? opticsTargetAsset : asset) : null;
    const islId =
      stRec?.island ||
      opticsSlot?.island?.id ||
      step?.maglev_handoff?.src_island ||
      step?.island ||
      "A2";
    const armRec = this.arms.get(islId) || this.arms.get("A2");
    const activeCid = step?.carrier_id || step?.scene?.active_carrier || null;
    const activePlate = activeCid ? this.carrierPlates.get(activeCid) : null;

    const vec = new Vector3();
    const round3 = (v) => [
      Math.round(v.x * 1e4) / 1e4,
      Math.round(v.y * 1e4) / 1e4,
      Math.round(v.z * 1e4) / 1e4,
    ];

    const stationNodes = {};
    if (stRec) {
      for (const [name, info] of stRec.restNodes.entries()) {
        info.node.getWorldPosition(vec);
        stationNodes[name] = {
          localPos: round3(info.node.position),
          localQuat: [
            Math.round(info.node.quaternion.x * 1e4) / 1e4,
            Math.round(info.node.quaternion.y * 1e4) / 1e4,
            Math.round(info.node.quaternion.z * 1e4) / 1e4,
            Math.round(info.node.quaternion.w * 1e4) / 1e4,
          ],
          worldPos: round3(vec),
          visible: Boolean(info.node.visible),
        };
      }
    }

    let activeArmSnap = null;
    if (armRec) {
      const tcpPos = new Vector3();
      armRec.tcp?.getWorldPosition(tcpPos);
      const carPos = new Vector3();
      armRec.carriageRoot.getWorldPosition(carPos);
      const mountPos = new Vector3();
      armRec.mountGroup.getWorldPosition(mountPos);
      const seatWorldY = {};
      for (const [sid, srec] of armRec.deckSeats.entries()) {
        srec.anchor.getWorldPosition(vec);
        seatWorldY[sid] = Math.round(vec.y * 1e4) / 1e4;
      }
      activeArmSnap = {
        island: armRec.island,
        asset: armRec.armAsset,
        carriageYawRad: Math.round(armRec.carriageYaw * 1e6) / 1e6,
        armMountWorldY: Math.round(mountPos.y * 1e4) / 1e4,
        deckSeatWorldY: seatWorldY,
        pose: { ...armRec.pose },
        carriageWorldPos: round3(carPos),
        tcpWorldPos: round3(tcpPos),
      };
    }

    const carriageSummary = {};
    for (const [iid, aRec] of this.arms.entries()) {
      const rcBox = new Box3().setFromObject(aRec.carriageGroup);
      const dkBox = new Box3().setFromObject(aRec.deckGroup);
      const mp = new Vector3();
      aRec.mountGroup.getWorldPosition(mp);
      const s0 = new Vector3();
      aRec.deckSeats.get("deck_seat_0")?.anchor.getWorldPosition(s0);
      carriageSummary[iid] = {
        side: aRec.side,
        isDualArm: Boolean(aRec.isDualArm),
        dualArmMode: aRec.dualArmMode,
        railCarriageCount: aRec.railCarriageCount || 1,
        frontArmAsset: aRec.armAsset,
        rearArmAsset: aRec.rearArmAsset || null,
        rearArmGripperMounted: Boolean(aRec.xarm6Gripper),
        xarm6YawDeg: aRec.isDualArm ? aRec.xarm6YawDeg : null,
        carriageYawRad: Math.round(aRec.carriageYaw * 1e6) / 1e6,
        railCarriageMinY: Math.round(rcBox.min.y * 1e4) / 1e4,
        railCarriageMaxY: Math.round(rcBox.max.y * 1e4) / 1e4,
        deckMinY: Math.round(dkBox.min.y * 1e4) / 1e4,
        deckMaxY: Math.round(dkBox.max.y * 1e4) / 1e4,
        deckWidthX: Math.round((dkBox.max.x - dkBox.min.x) * 1e4) / 1e4,
        armMountWorldY: Math.round(mp.y * 1e4) / 1e4,
        deckSeat0DatumY: Math.round(s0.y * 1e4) / 1e4,
        deckSeatCount: aRec.deckSeats.size,
      };
    }

    let activePlateSnap = null;
    if (activePlate) {
      activePlate.mesh.getWorldPosition(vec);
      activePlateSnap = {
        carrierId: activePlate.carrierId,
        carrierType: activePlate.carrierType,
        colorHex: `#${activePlate.colorHex.toString(16).padStart(6, "0")}`,
        quarantined: Boolean(activePlate.quarantined),
        parentKind: activePlate.parentKind,
        worldPos: round3(vec),
      };
    }

    const mainPos = new Vector3();
    this.mainMover?.getWorldPosition(mainPos);
    const bgSnaps = this.bgMovers.map((bg) => {
      bg.group.getWorldPosition(vec);
      const seatPos = new Vector3();
      bg.seatSlot?.getWorldPosition(seatPos);
      return {
        id: bg.id,
        color: bg.color,
        carrierType: bg.carrierType,
        seatWorldY: Math.round(seatPos.y * 1e4) / 1e4,
        worldPos: round3(vec),
      };
    });
    const companionSummary = {};
    for (const [iid, comp] of this.companionCarriers.entries()) {
      const items = [];
      for (const slot of [comp.primary, comp.secondary]) {
        if (slot.seatId && slot.mesh.parent) {
          slot.mesh.getWorldPosition(vec);
          items.push({
            seatId: slot.seatId,
            carrierType: slot.carrierType,
            worldY: Math.round(vec.y * 1e4) / 1e4,
          });
        }
      }
      companionSummary[iid] = items;
    }
    const allMoverXZ = [{ x: mainPos.x, z: mainPos.z }, ...bgSnaps.map((b) => ({ x: b.worldPos[0], z: b.worldPos[2] }))];
    let minMoverSeparationM = Infinity;
    for (let i = 0; i < allMoverXZ.length; i++) {
      for (let j = i + 1; j < allMoverXZ.length; j++) {
        const d = Math.hypot(allMoverXZ[i].x - allMoverXZ[j].x, allMoverXZ[i].z - allMoverXZ[j].z);
        if (d < minMoverSeparationM) minMoverSeparationM = d;
      }
    }

    let farMidOverlapCount = 0;
    for (const stRec of this.midStations.values()) {
      const slotCode = stRec.spec?.slot_code || this.slotByAsset.get(stRec.asset)?.slot?.code;
      const farScene = this.farIslandRoots.get(stRec.island);
      const farNode = farScene && slotCode ? farScene.getObjectByName(slotCode) : null;
      if (farNode && farNode.visible) {
        let vis = true;
        for (let cur = farNode.parent; cur; cur = cur.parent) {
          if (!cur.visible) {
            vis = false;
            break;
          }
        }
        if (vis) farMidOverlapCount += 1;
      }
    }

    const stationAlignmentAudit = {};
    const auditQ = new Quaternion();
    const auditAxis = new Vector3();
    for (const [aid, sRec] of this.midStations.entries()) {
      let yawErrorDeg = null;
      if (sRec.seatAnchor) {
        sRec.seatAnchor.getWorldQuaternion(auditQ);
        auditAxis.set(1, 0, 0).applyQuaternion(auditQ);
        const actualYaw = Math.atan2(-auditAxis.z, auditAxis.x);
        const expectedYaw =
          Number(sRec.slotYaw || 0) + (sRec.spec?.plate_seat?.long_axis === "z" ? Math.PI / 2 : 0);
        const diff = normalizeAngleRad(actualYaw - expectedYaw);
        const modPi = Math.abs(((diff % Math.PI) + Math.PI) % Math.PI);
        const acuteRad = Math.min(modPi, Math.PI - modPi);
        yawErrorDeg = Math.round(((acuteRad * 180) / Math.PI) * 1000) / 1000;
      }
      const dNodes = sRec.dummyPlateNodes || (sRec.dummyPlateNode ? [sRec.dummyPlateNode] : []);
      const visibleDummyCount = dNodes.filter((n) => n && (n.visible || this._isObjectTreeVisible(n))).length;
      stationAlignmentAudit[aid] = {
        slotCode: sRec.slotCode || null,
        gripMode: sRec.gripMode || "landscape",
        yawErrorDeg,
        visibleDummyCount,
        dummyNodeCount: dNodes.length,
      };
    }

    let opticsSnap = null;
    if (optics) {
      if (this.guide && !this.disposed) this._updateReplayGuide();
      const isTransport = this._isOpticsTransportStep(step);
      const seatCode = isTransport ? null : opticsSlot?.slot?.code || step?.seat || null;
      const opIsland = isTransport ? null : opticsSlot?.island?.id || stRec?.island || step?.island || null;
      const farNode = !isTransport && !stRec ? this._getFarSlotNode(opIsland, seatCode) : null;
      const farVisible = this._isObjectTreeVisible(farNode);
      let stationWorldPos = null;
      if (!isTransport) {
        if (stRec?.wrapper) {
          stRec.wrapper.getWorldPosition(vec);
          stationWorldPos = round3(vec);
        } else if (farNode) {
          farNode.getWorldPosition(vec);
          stationWorldPos = round3(vec);
        } else if (opticsSlot?.slot?.position) {
          stationWorldPos = [
            Math.round(Number(opticsSlot.slot.position[0]) * 1e4) / 1e4,
            Math.round(BENCH_TOP_Y_M * 1e4) / 1e4,
            Math.round(Number(opticsSlot.slot.position[2]) * 1e4) / 1e4,
          ];
        }
      }
      const visiblePlates = [];
      for (const rec of this.carrierPlates.values()) {
        if (rec?.mesh?.parent && rec.mesh.visible) {
          rec.mesh.getWorldPosition(vec);
          visiblePlates.push({
            carrierId: rec.carrierId,
            parentKind: rec.parentKind,
            parentName: rec.mesh.parent.name || null,
            worldPos: round3(vec),
          });
        }
      }
      const visiblePlateCount = visiblePlates.length;
      const moverVisible = Boolean((this.opticsMover?.group || this.mainMover)?.visible);
      const opticsArmSnaps = {};
      for (const iid of ["D1", "B1"]) {
        const aRec = this.arms.get(iid);
        if (!aRec) continue;
        const tPos = new Vector3();
        aRec.tcp?.getWorldPosition(tPos);
        const cPos = new Vector3();
        aRec.carriageRoot.getWorldPosition(cPos);
        const armMech = this._lastOpticsMechState?.arms?.[`${iid}_pf400`] || null;
        opticsArmSnaps[iid] = {
          island: iid,
          railU: Math.round(Number(aRec.pose?.rail_u ?? aRec.defaultRailU) * 1e4) / 1e4,
          pose: { ...aRec.pose },
          active: Boolean(armMech?.active),
          carrying: Boolean(armMech?.carrying),
          carrierId: armMech?.carrier_id || null,
          trajectoryRef: armMech?.trajectory_ref || null,
          carriageWorldPos: round3(cPos),
          tcpWorldPos: round3(tPos),
        };
      }
      const opticsDeviceSnaps = {};
      for (const devId of ["rgb_imager", "absorbance_reader", "plate_shaker"]) {
        const st = this.midStations.get(devId);
        const mDev = this._lastOpticsMechState?.devices?.[devId] || null;
        opticsDeviceSnaps[devId] = {
          mounted: Boolean(st),
          open: mDev ? Math.round(Number(mDev.open ?? 0) * 1e4) / 1e4 : 0,
          state: mDev?.state || "idle",
          processAction: mDev?.process_action || null,
          carrierId: mDev?.carrier_id || null,
          carrierMounted: Boolean(mDev?.carrier_mounted),
        };
      }
      opticsSnap = {
        kind: step?.kind || (isTransport ? "transport" : "operation"),
        action: step?.action || null,
        lot: step?.lot ?? null,
        tSec: this._lastOpticsMechState?.t_s ?? null,
        carrierId: activeCid,
        activeAsset: opticsTargetAsset || asset,
        activeIsland: opIsland,
        activeSeat: seatCode,
        modelKind: isTransport ? "mover" : stRec ? "mid" : farNode ? "far" : "none",
        modelVisible: isTransport ? moverVisible : stRec ? this._isObjectTreeVisible(stRec.wrapper) : farVisible,
        stationWorldPos,
        markerVisible: Boolean(this.opticsMarker?.visible),
        markerSeat: this.opticsMarker?.visible ? this._opticsMarkerSeat : null,
        moverVisible,
        moverWorldPos: moverVisible ? round3(mainPos) : null,
        arms: opticsArmSnaps,
        devices: opticsDeviceSnaps,
        carrierMounts: { ...(this._lastOpticsMechState?.carrier_mounts || {}) },
        visiblePlates,
        handoff:
          isTransport && step?.maglev_handoff
            ? {
                srcIsland: step.maglev_handoff.src_island || null,
                dstIsland: step.maglev_handoff.dst_island || null,
                durationS: Number.isFinite(Number(step.maglev_handoff.duration_s))
                  ? Number(step.maglev_handoff.duration_s)
                  : null,
              }
            : null,
        visiblePlateCount,
        guide: {
          visible: Boolean(this.guide && !this.guide.layer.hidden),
          kind: this.guide?.layer?.dataset?.routeKind || null,
          pointCount: Array.isArray(this.guide?.route) ? this.guide.route.length : 0,
          label: this.guide?.label?.textContent || "",
        },
      };
    }

    return {
      stepIndex: this.currentStepIndex,
      variant: this.variantName,
      phase: Math.round(this.stepPhase * 1e4) / 1e4,
      bgTimeSec: Math.round(this.bgTimeSec * 1e3) / 1e3,
      activeAsset: asset,
      activeIsland: islId,
      ...(optics ? { activeSeat: opticsSnap.activeSeat, optics: opticsSnap } : {}),
      cameraMode: this.cameraMode,
      cameraPos: round3(this.camera.position),
      cameraTarget: round3(this.controls.target),
      shadowMapEnabled: Boolean(this.renderer.shadowMap.enabled),
      minMoverSeparationM: Number.isFinite(minMoverSeparationM) ? Math.round(minMoverSeparationM * 1e4) / 1e4 : null,
      hardware: {
        trackBaseTiles: this.maglev?.statorCount || 0,
        benchesLoaded: this.benchesGroup.children.length,
        manualTableLoaded: Boolean(this.manualTableObj),
        pf400Arms: this.arms.size,
        dualArmCarriages: Array.from(this.arms.values()).filter((a) => a.isDualArm).length,
        xarm6Arms: Array.from(this.arms.values()).filter((a) => Boolean(a.xarm6Scene)).length,
        midStationsLoaded: this.midStations.size,
        farMidOverlapCount,
        bgMovers: this.bgMovers.length,
      },
      stationAlignmentAudit,
      activeArm: activeArmSnap,
      carriageAssembly: carriageSummary,
      companionCarriers: companionSummary,
      intraIslandTransport: this._lastTransportState || null,
      activeStation: stRec ? { asset: stRec.asset, island: stRec.island, nodes: stationNodes } : null,
      activePlate: activePlateSnap,
      movers: {
        main: { worldPos: round3(mainPos) },
        background: bgSnaps,
      },
      loadState: this.getLoadState(),
    };
  }

  _resolveCarrierModelUrl(rawType) {
    const carrierType = normalizeMaglevCarrierType(rawType);
    return MAGLEV_CARRIER_MODELS[carrierType] || MAGLEV_CARRIER_MODELS.microplate_96;
  }

  _syncMoverPlateVisibility() {
    // Active carriers render directly as their true 3D carrier GLB end-to-end across
    // maglev_mover -> pf400_tcp -> carriage_deck -> station.
    const optics = this._isOptics();
    for (const rec of this.carrierPlates.values()) {
      if (rec?.mesh) rec.mesh.visible = optics ? Boolean(rec.mesh.parent) : true;
    }
  }

  async _syncCarrierPayloadForStep(step) {
    const activeCid = step?.carrier_id || step?.scene?.active_carrier || null;
    const desired = activeCid
      ? this._carrierTypeForStep(step, activeCid)
      : this._carrierOverrideType || resolveMaglevCarrierTypeForStep(step);
    this.activeCarrierType = desired;
    this._syncMoverPlateVisibility();
  }

  async setActiveCarrierType(rawType) {
    if (rawType === null || rawType === undefined || rawType === "") {
      this._carrierOverrideType = null;
      this._evaluateCurrentFrame({ updateShadow: true });
      this._syncMoverPlateVisibility();
      this.renderFrame();
      return this.activeCarrierType;
    }
    const carrierType = normalizeMaglevCarrierType(rawType);
    this._carrierOverrideType = carrierType;
    this.activeCarrierType = carrierType;
    this._evaluateCurrentFrame({ updateShadow: true });
    this._syncMoverPlateVisibility();
    this.renderFrame();
    return this.activeCarrierType;
  }

  getActiveCarrierType() {
    return this.activeCarrierType;
  }

  getMetrics() {
    const snap = this.getMotionSnapshot();
    return {
      ready: this.ready,
      loadState: this.getLoadState(),
      variant: this.variantName,
      stepIndex: this.currentStepIndex,
      cameraMode: this.cameraMode,
      autoCamera: this.autoCamera,
      drawCalls: this._sceneDrawCalls,
      triangles: this._sceneTriangles,
      shadowMapEnabled: snap.shadowMapEnabled,
      hardware: snap.hardware,
      activeCarrierType: this.activeCarrierType,
      loadedCarrierTypes: [...this.carrierTemplates.keys()].sort(),
      bgCarrierTypes: this.bgMovers.map((b) => b.carrierType),
      companionCarriers: snap.companionCarriers,
      moverSeatY: this.maglev?.moverSeatY ?? L5_SEAT_H_M,
      maglevHoverGapM: this.maglev?.hoverGapM ?? MAGLEV_HOVER_GAP_M,
    };
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    if (this._loadHideTimer) {
      globalThis.clearTimeout?.(this._loadHideTimer);
      this._loadHideTimer = null;
    }
    if (this._rafId !== null) {
      globalThis.cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
    globalThis.document?.removeEventListener("visibilitychange", this._onRenderVisibility);
    this._adaptiveRender.dispose();
    this._resolveStreamDone?.();
    this._resolveStreamDone = null;
    this.lighting?.detach?.();
    this.opticsMarker?.userData?.dispose?.();
    this.opticsCalibrationBeacon?.userData?.dispose?.();
    this._opticsMoverAccentDispose?.();
    this.controls?.dispose?.();
    this.renderer?.dispose?.();
    this.overlayWrap?.remove?.();
  }
}
