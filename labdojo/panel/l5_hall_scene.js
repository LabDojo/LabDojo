// L5 Hall standalone asset preview scene (M2b + Track F3 studio hardware parity).
// Loads l5_hall_mother_layout.json, models/workcells/l5_biofoundry_hall/l5_hall_parts.json, and models/workcells/l5_biofoundry_hall/l5_lods.json:
// - Real Blender-built 13 legged 175 mm lab benches (zero synthetic gray bench proxies)
// - 252 legged 122 mm Blender maglev track base tiles + 252 instanced stators (1 draw call) + east manual table
// - Variable-length segmented modular rails (strict unit scale [1, 1, 1], y=0..0.110 m)
// - 6 island +/-90 deg native rail carriages (0..0.150 m): 4x 6-seat dual-arm (A1/A2/C1/C2: twin trucks +
//   l5_dual_arm_6seat_deck + 6x dna_empty_seat + front PF400 + rear uFactory xArm 6 + xarm_gripper) and
//   2x 4-seat single-arm (B1/D1: dna_empty_deck + 4x dna_empty_seat + front PF400), posed in aisle-folded transit_stow at 0.181 m
// - StageLighting studio lighting (AgX, PMREM environment, PCFSoftShadowMap, cyclorama shadow receiver)
// - Per-slot Far/Mid replacement in mid_campaign_b mode (keeps all 50 non-Campaign-B instruments & A1/C1 visible)
// - 4-carrier interactive SBS payload switching on the A2 dock mover + 4-format preview fleet across all 4 movers

import {
  Box3,
  Color,
  DoubleSide,
  Group,
  Mesh,
  MeshStandardMaterial,
  PerspectiveCamera,
  PlaneGeometry,
  Quaternion,
  Scene,
  SRGBColorSpace,
  Vector3,
  WebGLRenderer,
} from "three";
import { OrbitControls } from "./vendor/three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "./vendor/three/examples/jsm/loaders/GLTFLoader.js";
import { MeshoptDecoder } from "./vendor/meshoptimizer/meshopt_decoder.module.js";
import { StageLighting } from "./workcell_lighting.js";
import { createAdaptiveRender } from "./adaptive_render.js";
import { assemblePf400Variant, pf400VariantForKey } from "./pf400_parts.js";
import { buildInstancedModularRails, MODULAR_RAIL_PARTS } from "./l5_modular_rail.js";
import {
  buildMaglevSystem,
  createMaglevCarrierPayloadController,
  L5_STATOR_TOP_Y_M,
  MAGLEV_CARRIER_MODELS,
  normalizeMaglevCarrierType,
} from "./l5_maglev.js";

const FLOOR_STANDING = new Set(["liconic_stx44_dc2sa", "liconic_stx44_dfsa"]);
const CARRIAGE_DECK_Y_M = 0.181;
const CARRIAGE_DECK_MOUNT_Y_M = 0.151;
const CARRIAGE_DECK_SCALE_Z = 0.70;
const CARRIAGE_SEAT_DATUM_OFFSET_Y_M = 0.024;
const GRIPPER_ZERO_GAP_M = 0.116;
const DEFAULT_DECK_SEATS = [
  { seat_id: "deck_seat_0", local_offset_m: [0.275, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1] },
  { seat_id: "deck_seat_1", local_offset_m: [0.275, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1] },
  { seat_id: "deck_seat_2", local_offset_m: [0.450, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1] },
  { seat_id: "deck_seat_3", local_offset_m: [0.450, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1] },
];
const DEFAULT_DUAL_ARM_ISLANDS = ["A1", "A2", "C1", "C2"];
const DEFAULT_DUAL_DECK_SEATS = [
  ...DEFAULT_DECK_SEATS,
  { seat_id: "deck_seat_4", local_offset_m: [0.625, CARRIAGE_DECK_Y_M, -0.069], scale: [1, 1, 1] },
  { seat_id: "deck_seat_5", local_offset_m: [0.625, CARRIAGE_DECK_Y_M, 0.069], scale: [1, 1, 1] },
];
const DEFAULT_DUAL_CARRIAGES = [
  { id: "front", local_offset_m: [0, 0, 0], scale: [1, 1, 1] },
  { id: "rear", local_offset_m: [0.98, 0, 0], scale: [1, 1, 1] },
];
const XARM6_JOINT_NAMES = ["xarm6__j1", "xarm6__j2", "xarm6__j3", "xarm6__j4", "xarm6__j5", "xarm6__j6"];

const ZONE_STRIP_COLORS = {
  A: 0x3b82f6,
  B: 0x0ea5e9,
  C: 0x10b981,
  D: 0xf59e0b,
};

function enableShadows(root, { cast = true, receive = true } = {}) {
  if (!root) return;
  root.traverse((obj) => {
    if (!obj.isMesh) return;
    obj.castShadow = cast;
    obj.receiveShadow = receive;
  });
}

function buildHallArchitecture(layout) {
  const group = new Group();
  group.name = "l5_hall_architecture";
  const hallW = Number(layout.hall.length_x);
  const fenceZ = Number(layout.spine.fence ?? 0.7);

  // Seamless studio cyclorama: StageLighting.attach provides the full soft shadow receiver on y=0
  // matching home-maglev-cover-16x9.png with zero visible floor slab edges.
  const bandMat = new MeshStandardMaterial({ color: 0xf1f3f6, roughness: 0.94, metalness: 0.0, side: DoubleSide });
  const spineCorridor = new Mesh(new PlaneGeometry(hallW - 0.8, fenceZ * 2), bandMat);
  spineCorridor.name = "l5_spine_corridor_subtle";
  spineCorridor.rotation.x = -Math.PI / 2;
  spineCorridor.position.y = 0.0004;
  spineCorridor.receiveShadow = true;
  group.add(spineCorridor);

  return group;
}

function posePf400TransitStow(armScene, stowPose) {
  const z = Number(stowPose?.z ?? 0.35);
  const j1 = Number(stowPose?.j1 ?? 0.55);
  const j2 = Number(stowPose?.j2 ?? -1.10);
  const j3 = Number(stowPose?.j3 ?? 0.55);
  const gripper = Number(stowPose?.gripper_open ?? stowPose?.gripper ?? 0.11946);
  const j1Z = armScene.getObjectByName("pf400__j1_z");
  const j2Sh = armScene.getObjectByName("pf400__j2_shoulder");
  const j3El = armScene.getObjectByName("pf400__j3_elbow");
  const j4Wr = armScene.getObjectByName("pf400__j4_wrist");
  const fLeft = armScene.getObjectByName("pf400__finger_left_frame");
  const fRight = armScene.getObjectByName("pf400__finger_right_frame");
  if (j1Z) j1Z.position.z = z;
  if (j2Sh) j2Sh.rotation.z = j1;
  if (j3El) j3El.rotation.z = j2;
  if (j4Wr) j4Wr.rotation.z = j3;
  const fingerOffset = (gripper - GRIPPER_ZERO_GAP_M) * 0.5;
  if (fLeft) fLeft.position.y += fingerOffset;
  if (fRight) fRight.position.y -= fingerOffset;
  return { z, j1, j2, j3, gripper };
}

function poseXarm6StateA(xarm6Scene, xarm6MountGroup, da) {
  const raw = da?.interlock_states?.pf400_active || {};
  const yawDeg = Number(raw.xarm6_yaw_deg ?? 0.0);
  const jointsDeg = raw.xarm6_joints_deg || { xarm6__j2: -6.0, xarm6__j3: 12.0 };
  const rawAxis = Array.isArray(da?.rear_arm_joint_axis) && da.rear_arm_joint_axis.length === 3
    ? da.rear_arm_joint_axis.map(Number)
    : [0, 0, 1];
  const axisVec = new Vector3(rawAxis[0], rawAxis[1], rawAxis[2]).normalize();
  const deltaQ = new Quaternion();
  xarm6MountGroup.rotation.y = (yawDeg * Math.PI) / 180;
  for (const jn of XARM6_JOINT_NAMES) {
    const deg = Number(jointsDeg[jn] ?? 0);
    if (Math.abs(deg) <= 1e-6) continue;
    const jNode = xarm6Scene.getObjectByName(jn);
    if (!jNode) continue;
    deltaQ.setFromAxisAngle(axisVec, (deg * Math.PI) / 180);
    jNode.quaternion.multiply(deltaQ);
  }
  return { yawDeg, jointsDeg };
}

async function buildRailCarriageAssemblies(
  islands,
  {
    loader,
    carriageScene,
    deckScene,
    dualArmDeckScene = null,
    seatScene,
    xarm6Scene = null,
    xarm6GripperScene = null,
    kinematics = null,
  },
) {
  const group = new Group();
  group.name = "l5_island_carriages_and_arms";

  const ca = kinematics?.carriage_assembly || {};
  const da = ca.dual_arm_6seat || null;
  const dualArmSet = new Set(
    Array.isArray(da?.dual_arm_islands) && da.dual_arm_islands.length
      ? da.dual_arm_islands
      : DEFAULT_DUAL_ARM_ISLANDS,
  );
  const rcOff = ca.rail_carriage?.local_offset_m || [0, 0, 0];
  const rcScale = ca.rail_carriage?.scale || [1, 1, 1];
  const dkOff = ca.deck?.local_offset_m || [0, CARRIAGE_DECK_MOUNT_Y_M, 0];
  const dkScale = ca.deck?.scale || [1, 1, CARRIAGE_DECK_SCALE_Z];
  const armOff = ca.arm?.local_offset_m || ca.arm_mount?.local_offset_m || [0, CARRIAGE_DECK_Y_M, 0];
  const armScale = ca.arm?.scale || ca.arm_mount?.scale || [1, 1, 1];
  const singleSeatSpecs = Array.isArray(ca.deck_seats) && ca.deck_seats.length === 4 ? ca.deck_seats : DEFAULT_DECK_SEATS;
  const dualSeatSpecs = Array.isArray(da?.deck_seats) && da.deck_seats.length === 6 ? da.deck_seats : DEFAULT_DUAL_DECK_SEATS;
  const dualCarriageSpecs = Array.isArray(da?.rail_carriages) && da.rail_carriages.length >= 2
    ? da.rail_carriages
    : DEFAULT_DUAL_CARRIAGES;
  const dualDeckOff = da?.deck?.local_offset_m || [0, 0, 0];
  const dualDeckScale = da?.deck?.scale || [1, 1, 1];
  const dualFrontArmOff = da?.front_arm_local_offset_m || [0, CARRIAGE_DECK_Y_M, 0];
  const dualRearArmOff = da?.rear_arm_local_offset_m || [0.98, CARRIAGE_DECK_Y_M, 0];
  const rearGripperNodeName = da?.rear_arm_gripper_mount_node || "xarm6__j6";
  const fence = Number(kinematics?.fence_z_m ?? 0.7);

  // Assemble all 6 islands' real variant PF400 arms in parallel from shared part GLBs
  const loadGlbFn = (ldr, url) => ldr.loadAsync(url);
  const assembledArms = await Promise.all(
    islands.map(async (isl) => {
      const kinIsl = kinematics?.islands?.[isl.id] || null;
      const armAsset = kinIsl?.arm_asset || isl.arm?.asset || isl.arm_asset || "pf400_z1160";
      const variantKey = `${armAsset}.glb`;
      const variant = pf400VariantForKey(variantKey) || pf400VariantForKey("pf400_z1160.glb");
      const variantUrl = `./models/${armAsset}.glb`;
      const { scene: armScene } = await assemblePf400Variant(loader, variantUrl, variant, loadGlbFn);
      return { isl, kinIsl, armAsset, armScene };
    }),
  );

  const summaries = {};
  let totalSeats = 0;
  let dualArmCount = 0;
  let singleArmCount = 0;
  let xarm6Count = 0;

  for (const { isl, kinIsl, armAsset, armScene } of assembledArms) {
    const sgn = isl.side === "N" ? -1 : 1;
    const isDualArm = Boolean(dualArmDeckScene && xarm6Scene && dualArmSet.has(isl.id));
    if (isDualArm) dualArmCount += 1;
    else singleArmCount += 1;
    const carriageYaw = Number(
      ca.yaw_by_side_rad?.[isl.side] ?? (isl.side === "N" ? Math.PI / 2 : -Math.PI / 2),
    );
    const defaultU = Number(kinIsl?.dock_pick_place?.rail_u ?? 0.65);

    const carriageRoot = new Group();
    carriageRoot.name = `l5_carriage_assembly_${isl.id}`;
    carriageRoot.rotation.y = carriageYaw;
    carriageRoot.position.set(Number(isl.center_x), 0, sgn * (fence + defaultU));

    // 1. Native rail_carriage.glb (twin synchronized trucks at X=0 & X=+0.98 on A1/A2/C1/C2; single on B1/D1)
    const carriageGroup = new Group();
    carriageGroup.name = `l5_rail_carriage_${isl.id}`;
    const rcList = isDualArm ? dualCarriageSpecs : [{ id: "single", local_offset_m: rcOff, scale: rcScale }];
    for (const rcSpec of rcList) {
      const carriageMesh = carriageScene.clone(true);
      carriageMesh.name = `l5_rail_carriage_${isl.id}_${rcSpec.id || "main"}`;
      const off = rcSpec.local_offset_m || [0, 0, 0];
      const sc = rcSpec.scale || [1, 1, 1];
      carriageMesh.position.set(Number(off[0]), Number(off[1]), Number(off[2]));
      carriageMesh.scale.set(Number(sc[0]), Number(sc[1]), Number(sc[2]));
      enableShadows(carriageMesh);
      carriageGroup.add(carriageMesh);
    }
    carriageRoot.add(carriageGroup);

    // 2. Carriage deck (unified 1393 mm 6-seat dual-arm deck on A/C; 4-seat dna_empty_deck on B1/D1, top 0.181 m)
    const deckMesh = (isDualArm ? dualArmDeckScene : deckScene).clone(true);
    deckMesh.name = `l5_carriage_deck_${isl.id}`;
    const activeDeckOff = isDualArm ? dualDeckOff : dkOff;
    const activeDeckScale = isDualArm ? dualDeckScale : dkScale;
    deckMesh.position.set(Number(activeDeckOff[0]), Number(activeDeckOff[1]), Number(activeDeckOff[2]));
    deckMesh.scale.set(Number(activeDeckScale[0]), Number(activeDeckScale[1]), Number(activeDeckScale[2]));
    enableShadows(deckMesh);
    carriageRoot.add(deckMesh);

    // 3. Onboard dna_empty_seat.glb nests (6 seats on A1/A2/C1/C2; 4 seats on B1/D1; PlateDatum y=0.205 m)
    const seatSpecs = isDualArm ? dualSeatSpecs : singleSeatSpecs;
    for (const s of seatSpecs) {
      const off = s.local_offset_m || [0.275, CARRIAGE_DECK_Y_M, -0.069];
      const sc = s.scale || [1, 1, 1];
      const seatMesh = seatScene.clone(true);
      seatMesh.name = `l5_carriage_${isl.id}_${s.seat_id}`;
      seatMesh.position.set(Number(off[0]), Number(off[1]), Number(off[2]));
      seatMesh.scale.set(Number(sc[0]), Number(sc[1]), Number(sc[2]));
      enableShadows(seatMesh);
      carriageRoot.add(seatMesh);
      totalSeats += 1;
    }

    // 4. Front articulated PF400 arm seated flush at y = 0.181 m and folded high in canonical transit_stow
    const ikArm = (isDualArm ? da?.pf400_deck_seat_ik : null) || ca.deck_seat_ik?.[armAsset];
    const stowPose = ikArm?.transit_stow?.neg_z_elbow || { z: 0.35, j1: 0.55, j2: -1.10, j3: 0.55, gripper_open: 0.11946 };
    const appliedStow = posePf400TransitStow(armScene, stowPose);

    const mountGroup = new Group();
    mountGroup.name = `l5_pf400_mount_${isl.id}_${armAsset}`;
    const activeArmOff = isDualArm ? dualFrontArmOff : armOff;
    mountGroup.position.set(Number(activeArmOff[0]), Number(activeArmOff[1]), Number(activeArmOff[2]));
    mountGroup.scale.set(Number(armScale[0]), Number(armScale[1]), Number(armScale[2]));
    enableShadows(armScene);
    mountGroup.add(armScene);
    carriageRoot.add(mountGroup);

    // 4b. Rear UFactory xArm 6 + parallel gripper on dual-arm islands (A1/A2/C1/C2) seated at [0.98, 0.181, 0] in State A
    let rearArmMinY = null;
    let rearArmDeckGapMm = null;
    let rearGripperMounted = false;
    if (isDualArm) {
      const xarm6MountGroup = new Group();
      xarm6MountGroup.name = `l5_xarm6_mount_${isl.id}`;
      xarm6MountGroup.position.set(
        Number(dualRearArmOff[0]),
        Number(dualRearArmOff[1]),
        Number(dualRearArmOff[2]),
      );
      const xarmInst = xarm6Scene.clone(true);
      xarmInst.name = `l5_xarm6_arm_${isl.id}`;
      enableShadows(xarmInst);
      xarm6MountGroup.add(xarmInst);
      const j6Node = xarmInst.getObjectByName(rearGripperNodeName);
      if (j6Node && xarm6GripperScene) {
        const gripInst = xarm6GripperScene.clone(true);
        gripInst.name = `l5_xarm6_gripper_${isl.id}`;
        gripInst.position.set(0, 0, 0);
        gripInst.rotation.set(0, 0, 0);
        gripInst.scale.set(1, 1, 1);
        enableShadows(gripInst);
        j6Node.add(gripInst);
        rearGripperMounted = true;
      }
      poseXarm6StateA(xarmInst, xarm6MountGroup, da);
      carriageRoot.add(xarm6MountGroup);
      xarm6Count += 1;

      carriageRoot.updateMatrixWorld(true);
      const xBox = new Box3().setFromObject(xarmInst);
      rearArmMinY = Math.round(xBox.min.y * 1e4) / 1e4;
      rearArmDeckGapMm = Math.round(Math.abs(xBox.min.y - CARRIAGE_DECK_Y_M) * 1e4) / 10;
    }

    group.add(carriageRoot);
    carriageRoot.updateMatrixWorld(true);
    const rcBox = new Box3().setFromObject(carriageGroup);
    const dkBox = new Box3().setFromObject(deckMesh);
    const armBox = new Box3().setFromObject(armScene);
    summaries[isl.id] = {
      side: isl.side,
      isDualArm,
      railCarriageCount: rcList.length,
      armAsset,
      rearArmAsset: isDualArm ? da?.rear_arm || "ufactory_xarm6" : null,
      rearGripperMounted,
      carriageYawRad: Math.round(carriageYaw * 1e6) / 1e6,
      railCarriageMaxY: Math.round(rcBox.max.y * 1e4) / 1e4,
      deckMinY: Math.round(dkBox.min.y * 1e4) / 1e4,
      deckMaxY: Math.round(dkBox.max.y * 1e4) / 1e4,
      armMinY: Math.round(armBox.min.y * 1e4) / 1e4,
      armDeckGapMm: Math.round(Math.abs(armBox.min.y - CARRIAGE_DECK_Y_M) * 1e4) / 10,
      rearArmMinY,
      rearArmDeckGapMm,
      transitStow: appliedStow,
      seatCount: seatSpecs.length,
      seatDatumY: Math.round((CARRIAGE_DECK_Y_M + CARRIAGE_SEAT_DATUM_OFFSET_Y_M) * 1e4) / 1e4,
    };
  }

  return {
    group,
    summaries,
    deckCount: islands.length,
    dualArmCount,
    singleArmCount,
    xarm6Count,
    seatCount: totalSeats,
  };
}

export async function mountL5HallPreview({
  canvas,
  hudEl = null,
  layoutUrl = null,
  onModeChange = null,
  onModeLoading = null,
  onCameraChange = null,
  onCarrierChange = null,
} = {}) {
  const params = new URLSearchParams(globalThis.location?.search || "");
  const defaultLayoutUrl = "./models/workcells/l5_biofoundry_hall/l5_hall_mother_layout.json";
  const resolvedLayoutUrl = layoutUrl || params.get("layout") || defaultLayoutUrl;
  const manifestUrl = params.get("lods") || "./models/workcells/l5_biofoundry_hall/l5_lods.json";
  const hallPartsManifestUrl = "./models/workcells/l5_biofoundry_hall/l5_hall_parts.json";
  const kinematicsUrl = "./models/workcells/l5_biofoundry_hall/l5_station_kinematics.json";

  const renderer = new WebGLRenderer({
    canvas,
    antialias: true,
    powerPreference: "high-performance",
    preserveDrawingBuffer: true,
  });
  renderer.setPixelRatio(Math.min(globalThis.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = SRGBColorSpace;

  const scene = new Scene();
  scene.background = new Color(0xf5f6f8);

  const width = canvas.clientWidth || 1440;
  const height = canvas.clientHeight || 900;
  renderer.setSize(width, height, false);

  const camera = new PerspectiveCamera(36, width / height, 0.05, 120);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.maxPolarAngle = Math.PI * 0.485;

  // Enable unified StageLighting studio profile (AgX + PMREM scene.environment + PCFSoftShadowMap + cyclorama)
  const lighting = new StageLighting(renderer, scene, "studio", 0);

  const hallRoot = new Group();
  hallRoot.name = "l5_preview_hall_root";
  scene.add(hallRoot);

  await MeshoptDecoder.ready;
  const loader = new GLTFLoader();
  loader.setMeshoptDecoder(MeshoptDecoder);
  const loadGlb = (relPath) =>
    loader.loadAsync(
      relPath.startsWith("/") ||
        relPath.startsWith("./") ||
        relPath.startsWith("../") ||
        relPath.startsWith("http://") ||
        relPath.startsWith("https://")
        ? relPath
        : `./${relPath}`,
    );

  const layoutResp = await fetch(resolvedLayoutUrl);
  if (!layoutResp.ok) {
    throw new Error(`Failed to fetch L5 mother layout JSON (${layoutResp.status})`);
  }

  const [layout, lodManifest, hallPartsManifest, kinematics] = await Promise.all([
    layoutResp.json(),
    fetch(manifestUrl).then((r) => {
      if (!r.ok) throw new Error(`Failed to fetch L5 LOD manifest (${r.status})`);
      return r.json();
    }),
    fetch(hallPartsManifestUrl).then((r) => {
      if (!r.ok) throw new Error(`Failed to fetch L5 hall parts manifest (${r.status})`);
      return r.json();
    }),
    fetch(kinematicsUrl)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null),
  ]);

  const islands = layout.zones.flatMap((z) => z.islands);
  hallRoot.add(buildHallArchitecture(layout));

  // Load real Blender hardware, modular rails, 4-seat rail carriages, and Far island bundles in parallel
  const transportMap = lodManifest.transport || {};
  const transportPath = (key, fallback) => transportMap[key]?.file || fallback;
  const railPartNames = Object.keys(MODULAR_RAIL_PARTS);
  const benchSpecs = hallPartsManifest.benches || [];

  const [
    trackBaseGltf,
    manualTableGltf,
    benchGltfs,
    farIslandGltfs,
    railPartGltfs,
    statorGltf,
    moverGltf,
    carriageGltf,
    deckGltf,
    dualArmDeckGltf,
    seatGltf,
    xarm6Gltf,
    xarm6GripperGltf,
    panTrayGltf,
    vialRackGltf,
    tubeRackGltf,
  ] = await Promise.all([
    loadGlb("models/workcells/l5_biofoundry_hall/l5_maglev_track_base_tile.glb"),
    loadGlb("models/workcells/shared/maglev_manual_table.glb"),
    Promise.all(
      benchSpecs.map(async (b) => {
        const fname = b.model.split("/").pop();
        return [b, (await loadGlb(`models/workcells/l5_biofoundry_hall/${fname}`)).scene];
      }),
    ),
    Promise.all(islands.map((isl) => loadGlb(lodManifest.far_islands[isl.id].file))),
    Promise.all(
      railPartNames.map((partName) =>
        loadGlb(transportPath(`modular_rail/${partName}.glb`, MODULAR_RAIL_PARTS[partName].file)),
      ),
    ),
    loadGlb(transportPath("maglev_stator.glb", "models/workcells/shared/maglev_stator.glb")),
    loadGlb(transportPath("maglev_mover.glb", "models/workcells/shared/maglev_mover.glb")),
    loadGlb("models/workcells/shared/rail_carriage.glb"),
    loadGlb("models/workcells/shared/dna_empty_deck.glb"),
    loadGlb("models/workcells/shared/l5_dual_arm_6seat_deck.glb"),
    loadGlb("models/workcells/shared/dna_empty_seat.glb"),
    loadGlb("models/xarm6.glb"),
    loadGlb("models/workcells/l5_biofoundry_hall/xarm6_parallel_gripper.glb"),
    loadGlb(MAGLEV_CARRIER_MODELS.sbs_pan_tray),
    loadGlb(MAGLEV_CARRIER_MODELS.sbs_vial_rack_48),
    loadGlb(MAGLEV_CARRIER_MODELS.sbs_tube_rack_24),
  ]);

  // 1. Mount all 13 Blender-built 175 mm island workbenches
  const benchesGroup = new Group();
  benchesGroup.name = "l5_blender_island_benches";
  for (const [bSpec, bScene] of benchGltfs) {
    bScene.name = `l5_bench_${bSpec.id}`;
    bScene.position.set(Number(bSpec.position[0]), Number(bSpec.position[1]), Number(bSpec.position[2]));
    bScene.rotation.y = Number(bSpec.yaw || 0);
    enableShadows(bScene);
    benchesGroup.add(bScene);
  }
  hallRoot.add(benchesGroup);

  // 2. Mount east manual table ([6.3, 0, 0])
  const manualTableObj = manualTableGltf.scene;
  manualTableObj.name = "l5_east_manual_table";
  const mtPos = hallPartsManifest.manual_table?.position || [6.3, 0, 0];
  manualTableObj.position.set(Number(mtPos[0]), Number(mtPos[1]), Number(mtPos[2]));
  manualTableObj.rotation.y = Number(hallPartsManifest.manual_table?.yaw || 0);
  enableShadows(manualTableObj);
  hallRoot.add(manualTableObj);

  // 3. Mount Far island proxies (indexed by island id for per-slot Mid replacement)
  const farGroup = new Group();
  farGroup.name = "l5_far_islands";
  const farByIsland = new Map();
  islands.forEach((isl, idx) => {
    const root = farIslandGltfs[idx].scene;
    root.name = `far_island_${isl.id}`;
    root.position.set(Number(isl.center_x), 0, 0);
    enableShadows(root);
    farGroup.add(root);
    farByIsland.set(isl.id, root);
  });
  hallRoot.add(farGroup);

  // 4. Mount instanced variable-length modular rails across all 6 islands (strict scale [1, 1, 1])
  const partScenesByName = Object.fromEntries(
    railPartNames.map((partName, idx) => [partName, railPartGltfs[idx].scene]),
  );
  const railSpecs = islands.map((isl) => ({
    id: isl.id,
    start: isl.rail.start,
    end: isl.rail.end,
    targetLengthM: Number(isl.rail.length),
  }));
  const railBuilt = buildInstancedModularRails(partScenesByName, railSpecs);
  enableShadows(railBuilt.group);
  hallRoot.add(railBuilt.group);

  // 5. Mount instanced maglev system: 252 Blender 122 mm track base tiles + 252 stators (1 call) + docks + 4 movers
  const maglevBuilt = buildMaglevSystem(layout, {
    statorScene: statorGltf.scene,
    moverScene: moverGltf.scene,
    trackBaseScene: trackBaseGltf.scene,
    statorTopY: L5_STATOR_TOP_Y_M,
  });
  hallRoot.add(maglevBuilt.group);

  // 6. Dynamic 4-carrier payload switcher on A2 dock mover + 3 static companion formats on B1/spine movers
  const dockByIsland = Object.fromEntries(maglevBuilt.docks.map((d) => [d.island, d]));
  const a2Dock = dockByIsland.A2 || maglevBuilt.docks[0];
  const carrierGroup = new Group();
  carrierGroup.name = "l5_preview_maglev_carrier_payload";
  if (a2Dock) carrierGroup.position.set(a2Dock.x, 0, a2Dock.z);
  hallRoot.add(carrierGroup);
  const carrierController = createMaglevCarrierPayloadController({
    loader,
    parent: carrierGroup,
    seatY: maglevBuilt.moverSeatY,
    resolveUrl: (carrierType) => `./${MAGLEV_CARRIER_MODELS[normalizeMaglevCarrierType(carrierType)]}`,
    onCarrierChanged: () => {
      renderFrame();
    },
  });

  // Mount the other 3 SBS carrier formats on the remaining 3 preview movers so all 4 formats are live on the spine
  const eastZ = Number(layout.spine.lanes?.eastbound ?? -0.12);
  const westZ = Number(layout.spine.lanes?.westbound ?? 0.12);
  const staticShowcase = [
    { name: "l5_preview_mover_b1_vial_rack", x: dockByIsland.B1?.x ?? 1.98, z: dockByIsland.B1?.z ?? -1.56, scene: vialRackGltf.scene },
    { name: "l5_preview_mover_east_tube_rack", x: -2.4, z: eastZ, scene: tubeRackGltf.scene },
    { name: "l5_preview_mover_west_pan_tray", x: 1.6, z: westZ, scene: panTrayGltf.scene },
  ];
  for (const item of staticShowcase) {
    const obj = item.scene.clone(true);
    obj.name = item.name;
    obj.updateMatrixWorld(true);
    const b = new Box3().setFromObject(obj);
    const c = b.getCenter(new Vector3());
    obj.position.set(item.x - c.x, maglevBuilt.moverSeatY - b.min.y, item.z - c.z);
    enableShadows(obj);
    hallRoot.add(obj);
  }

  // 7. Mount +/-90 deg carriages: A1/A2/C1/C2 6-seat dual-arm (PF400 + xArm 6 State A); B1/D1 4-seat single-arm
  const armsBuilt = await buildRailCarriageAssemblies(islands, {
    loader,
    carriageScene: carriageGltf.scene,
    deckScene: deckGltf.scene,
    dualArmDeckScene: dualArmDeckGltf.scene,
    seatScene: seatGltf.scene,
    xarm6Scene: xarm6Gltf.scene,
    xarm6GripperScene: xarm6GripperGltf.scene,
    kinematics,
  });
  hallRoot.add(armsBuilt.group);

  // 8. On-demand Campaign B Mid LOD layer (replaces ONLY matching slot_code nodes inside Far islands)
  const midGroup = new Group();
  midGroup.name = "l5_mid_campaign_b";
  midGroup.visible = false;
  hallRoot.add(midGroup);

  // Attach StageLighting studio rig across the full hall bounds
  hallRoot.updateMatrixWorld(true);
  const hallBounds = new Box3().setFromObject(hallRoot);
  hallBounds.min.y = 0.0;
  lighting.attach({
    kind: "loop",
    model: hallRoot,
    bounds: hallBounds,
  });
  lighting.invalidate();

  let currentMode = "far";
  let currentCameraPreset = "overview";
  let modeToken = 0;
  let midLoadPromise = null;
  let midLoaded = false;
  let midLoadedCount = 0;
  let midPreservedMovableCount = 0;
  const midReplacedSlots = []; // { islandId, slotCode }

  async function ensureMidLoaded() {
    if (midLoaded) return;
    if (midLoadPromise) return midLoadPromise;
    midLoadPromise = (async () => {
      const cbEntries = Object.entries(lodManifest.mid_campaign_b || {});
      const uniqueFiles = [...new Set(cbEntries.map(([, e]) => e.mid))];
      const loadedByFile = new Map();
      const results = await Promise.all(uniqueFiles.map(async (f) => [f, await loadGlb(f)]));
      if (disposed) return;
      for (const [f, gltf] of results) loadedByFile.set(f, gltf.scene);

      const topY = Number(layout.parameters?.bench_top_y ?? 0.175);
      const cbSet = new Set(layout.campaigns.B.assets);
      for (const isl of islands) {
        for (const slot of isl.slots) {
          if (!cbSet.has(slot.asset)) continue;
          const entry = lodManifest.mid_campaign_b[slot.asset];
          if (!entry) continue;
          const srcScene = loadedByFile.get(entry.mid);
          if (!srcScene) continue;
          const inst = srcScene.clone(true);
          if (entry.up_axis === "Z") inst.rotation.x = -Math.PI / 2;
          inst.updateMatrixWorld(true);
          const box = new Box3().setFromObject(inst);
          const center = new Vector3();
          box.getCenter(center);
          const wrapper = new Group();
          wrapper.name = `mid_${slot.code}_${slot.asset}`;
          inst.position.set(-center.x, -box.min.y, -center.z);
          enableShadows(inst);
          wrapper.add(inst);
          const baseY = FLOOR_STANDING.has(slot.asset) ? 0.0 : topY;
          wrapper.position.set(Number(slot.position[0]), baseY, Number(slot.position[2]));
          wrapper.rotation.y = Number(slot.yaw);
          midGroup.add(wrapper);
          midReplacedSlots.push({ islandId: isl.id, slotCode: slot.code });
          midLoadedCount += 1;

          for (const nm of entry.preserved_movable_nodes || []) {
            if (inst.getObjectByName(nm)) midPreservedMovableCount += 1;
          }
        }
      }
      midLoaded = true;
    })();
    try {
      await midLoadPromise;
    } finally {
      midLoadPromise = null;
    }
  }

  function syncReplacedFarVisibility(hideReplaced) {
    for (const { islandId, slotCode } of midReplacedSlots) {
      const farRoot = farByIsland.get(islandId);
      const node = farRoot?.getObjectByName(slotCode);
      if (node) node.visible = !hideReplaced;
    }
  }

  const adaptiveRender = createAdaptiveRender(renderer, scene, camera, controls);
  let applyingPreset = false;
  let manualView = false;
  let updatingControls = false;
  let disposed = false;
  let rafId = null;
  let sceneDrawCalls = 0;
  let sceneTriangles = 0;
  const isHidden = () => canvas.hidden || globalThis.document?.hidden;

  function updateControls() {
    updatingControls = true;
    try {
      return controls.update();
    } finally {
      updatingControls = false;
    }
  }

  function drawFrame(moving = false) {
    lighting.beforeRender?.(camera);
    adaptiveRender.render(moving);
    // The synchronous first render is the hall, before any idle fullscreen pass.
    sceneDrawCalls = renderer.info.render.calls;
    sceneTriangles = renderer.info.render.triangles;
  }

  function renderFrame() {
    if (disposed) return;
    if (isHidden()) {
      stopDampingLoop();
      adaptiveRender.cancel();
      return;
    }
    if (!applyingPreset && updateControls()) startDampingLoop();
    drawFrame(rafId !== null);
  }

  // Fit the visible hardware to both sides of the perspective frustum. The
  // embedded stage can be much narrower than the browser window. Use mesh
  // bounds so empty corners of the hall and the studio floor do not set the zoom.
  function frameHall() {
    const eye = new Vector3(9.2, 10.6, 11.4).normalize();
    const right = new Vector3(0, 1, 0).cross(eye).normalize();
    const up = eye.clone().cross(right);
    const center = hallBounds.getCenter(new Vector3());
    const slopeY = .91 * Math.tan(camera.fov * Math.PI / 360);
    const slopeX = slopeY * camera.aspect;
    const point = new Vector3();
    let left = Infinity, bottom = Infinity, top = -Infinity, rightEdge = -Infinity;
    hallRoot.updateMatrixWorld(true);
    hallRoot.traverseVisible(obj => {
      if (!obj.isMesh) return;
      const source = obj.isInstancedMesh ? obj : obj.geometry;
      if (!source.boundingBox) source.computeBoundingBox();
      if (source.boundingBox.isEmpty()) return;
      const { min, max } = source.boundingBox;
      for (let i = 0; i < 8; i++) {
        point.set(i & 1 ? max.x : min.x, i & 2 ? max.y : min.y, i & 4 ? max.z : min.z)
          .applyMatrix4(obj.matrixWorld).sub(center);
        const x = point.dot(right), y = point.dot(up), z = point.dot(eye);
        left = Math.min(left, x - slopeX * z);
        rightEdge = Math.max(rightEdge, x + slopeX * z);
        bottom = Math.min(bottom, y - slopeY * z);
        top = Math.max(top, y + slopeY * z);
      }
    });
    const distance = Math.max((rightEdge - left) / (2 * slopeX), (top - bottom) / (2 * slopeY));
    controls.target.copy(center).addScaledVector(right, (rightEdge + left) / 2)
      .addScaledVector(up, (top + bottom) / 2);
    camera.position.copy(controls.target).addScaledVector(eye, distance);
    camera.far = Math.max(120, distance + hallBounds.getSize(point).length());
  }

  function setCameraPreset(name) {
    if (disposed) return;
    const preset = ["overview", "rail_closeup", "maglev_docks", "campaign_b_mid"].includes(name)
      ? name
      : "overview";
    currentCameraPreset = preset;
    manualView = false;
    applyingPreset = true;
    const prevDamp = controls.enableDamping;
    controls.enableDamping = false;
    if (preset === "rail_closeup") {
      // Unobstructed aisle-contained elevated 3/4 oblique close-up onto Island A2 dual-arm 6-seat carriage:
      // shifted slightly -X inside the 600 mm aisle so rear xArm 6 sits cleanly to the upper corner while all 6 deck seats and PF400 are clear (0/5 column & bench occlusion)
      camera.fov = 40;
      camera.position.set(-1.42, 1.28, -2.66);
      controls.target.set(-1.18, 0.24, -1.86);
    } else if (preset === "maglev_docks") {
      // Close-up on Blender track base tiles, maglev spine, A2/B1 docks, and 4-format movers
      camera.fov = 38;
      camera.position.set(-0.2, 2.25, 1.95);
      controls.target.set(0.2, 0.18, -0.85);
    } else if (preset === "campaign_b_mid") {
      // Medium-range focus on Island B1 & A2 Campaign B instruments
      camera.fov = 38;
      camera.position.set(5.4, 3.6, -6.2);
      controls.target.set(1.8, 0.45, -3.0);
    } else {
      camera.fov = 36;
      frameHall();
    }
    camera.updateProjectionMatrix();
    controls.update();
    controls.enableDamping = prevDamp;
    applyingPreset = false;
    renderFrame();
    onCameraChange?.(preset);
    updateHud();
  }

  async function setMode(mode) {
    if (disposed) return;
    const reqToken = ++modeToken;
    if (mode === "mid_campaign_b") {
      onModeLoading?.(true);
      try {
        await ensureMidLoaded();
      } finally {
        if (reqToken === modeToken) onModeLoading?.(false);
      }
      if (disposed || reqToken !== modeToken) return;
      // Keep farGroup visible so all 50 non-Campaign-B instruments (including A1/C1 & 6 Wave S3 machines) stay rendered
      farGroup.visible = true;
      syncReplacedFarVisibility(true);
      midGroup.visible = true;
      currentMode = "mid_campaign_b";
    } else {
      onModeLoading?.(false);
      farGroup.visible = true;
      syncReplacedFarVisibility(false);
      midGroup.visible = false;
      currentMode = "far";
    }
    onModeChange?.(currentMode);
    lighting.invalidate();
    renderFrame();
    updateHud();
  }

  async function setCarrierType(carrierType) {
    if (disposed) return;
    const res = await carrierController.setCarrierType(carrierType);
    if (disposed) {
      carrierController.dispose();
      return;
    }
    onCarrierChange?.(res);
    updateHud();
    return res;
  }

  function getMetrics() {
    let visibleFarSlots = 0;
    for (const isl of islands) {
      const farRoot = farByIsland.get(isl.id);
      if (!farRoot || !farGroup.visible) continue;
      for (const s of isl.slots) {
        const node = farRoot.getObjectByName(s.code);
        if (node && node.visible) visibleFarSlots += 1;
      }
    }
    return {
      mode: currentMode,
      calls: sceneDrawCalls,
      triangles: sceneTriangles,
      geometries: renderer.info.memory.geometries,
      textures: renderer.info.memory.textures,
      statorCount: maglevBuilt.statorCount,
      statorDrawCalls: maglevBuilt.statorDrawCalls,
      trackBaseTiles: maglevBuilt.trackBaseGroup ? maglevBuilt.statorCount : 0,
      benchesCount: benchesGroup.children.length,
      manualTableLoaded: Boolean(manualTableObj),
      carriageDeckCount: armsBuilt.deckCount,
      dualArmCarriageCount: armsBuilt.dualArmCount,
      singleArmCarriageCount: armsBuilt.singleArmCount,
      xarm6Count: armsBuilt.xarm6Count,
      carriageSeatCount: armsBuilt.seatCount,
      carriageSummaries: armsBuilt.summaries,
      stageLightingEnabled: Boolean(renderer.shadowMap.enabled),
      pmremEnvironmentEnabled: Boolean(scene.environment),
      activeCameraPreset: currentCameraPreset,
      dockCount: maglevBuilt.dockCount,
      moverCount: maglevBuilt.moverCount,
      railCount: railBuilt.plans.length,
      railDrawCalls: railBuilt.drawCalls,
      railInstances: railBuilt.totalInstances,
      railPlans: railBuilt.plans.map((p) => ({
        id: p.id,
        targetLengthM: p.targetLengthM,
        assembledLengthM: p.assembledLengthM,
        errorMm: p.errorMm,
        segments: p.segments.length,
      })),
      farIslandCount: islands.length,
      visibleFarSlots,
      midLoadedCount,
      midPreservedMovableCount,
      lodSummary: lodManifest.summary,
      activeCarrierType: carrierController.getActiveCarrierType(),
      loadedCarrierTypes: carrierController.getLoadedCarrierTypes(),
      moverSeatY: maglevBuilt.moverSeatY,
      maglevHoverGapM: maglevBuilt.hoverGapM,
    };
  }

  function updateHud() {
    if (!hudEl) return;
    const m = getMetrics();
    hudEl.textContent =
      `Mode: ${m.mode} | Benches: ${m.benchesCount} | Stators: ${m.statorCount} (${m.statorDrawCalls} call) | ` +
      `Decks: ${m.dualArmCarriageCount}x6 dual + ${m.singleArmCarriageCount}x4 | Far/Mid: ${m.visibleFarSlots}+${m.mode === "mid_campaign_b" ? m.midLoadedCount : 0} | ` +
      `Calls: ${m.calls}`;
  }

  function dampingFrame() {
    rafId = null;
    if (disposed) return;
    if (isHidden()) {
      adaptiveRender.cancel();
      return;
    }
    const moving = updateControls();
    drawFrame(moving);
    if (moving) startDampingLoop();
  }

  function startDampingLoop() {
    if (rafId !== null || disposed || isHidden()) return;
    rafId = globalThis.requestAnimationFrame?.(dampingFrame) ?? null;
  }

  function stopDampingLoop() {
    if (rafId !== null) globalThis.cancelAnimationFrame?.(rafId);
    rafId = null;
  }

  function onControlsChange() {
    if (disposed || applyingPreset || updatingControls || isHidden()) return;
    manualView = true;
    drawFrame(true);
    startDampingLoop();
  }

  function onControlsEnd() {
    if (!applyingPreset) updateHud();
  }

  function onVisibilityChange() {
    renderFrame();
  }

  function onResize() {
    const w = canvas.clientWidth || 1440;
    const h = canvas.clientHeight || 900;
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h, false);
    if (currentCameraPreset === "overview" && !manualView) {
      setCameraPreset("overview");
    } else {
      renderFrame();
    }
  }

  function onPageHide(event) {
    if (!event.persisted) dispose();
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    ++modeToken;
    stopDampingLoop();
    controls.removeEventListener("start", startDampingLoop);
    controls.removeEventListener("change", onControlsChange);
    controls.removeEventListener("end", onControlsEnd);
    globalThis.removeEventListener("resize", onResize);
    globalThis.removeEventListener("pagehide", onPageHide);
    globalThis.document?.removeEventListener("visibilitychange", onVisibilityChange);
    adaptiveRender.dispose();
    carrierController.dispose();
    lighting.detach();
    controls.dispose();
    renderer.dispose();
    if (globalThis.l5HallDebug?.renderer === renderer) delete globalThis.l5HallDebug;
  }

  controls.addEventListener("start", startDampingLoop);
  controls.addEventListener("change", onControlsChange);
  controls.addEventListener("end", onControlsEnd);
  globalThis.addEventListener("resize", onResize);
  globalThis.addEventListener("pagehide", onPageHide);
  globalThis.document?.addEventListener("visibilitychange", onVisibilityChange);
  try {
    // The default A2 dock mover carries a standard microplate in the first composed view.
    await setCarrierType(params.get("carrier") || "microplate_96");
    setCameraPreset(params.get("cam") || "overview");
    if (params.get("mode") === "mid_campaign_b") {
      await setMode("mid_campaign_b");
    } else if (!disposed) {
      onModeChange?.("far");
      updateHud();
    }
  } catch (error) {
    dispose();
    throw error;
  }

  const api = {
    ready: true,
    scene,
    camera,
    renderer,
    controls,
    lighting,
    setMode,
    setCameraPreset,
    setCarrierType,
    getMetrics,
    renderFrame,
    dispose,
    captureCanvasDataUrl: () => renderer.domElement.toDataURL("image/png"),
  };
  globalThis.l5HallDebug = api;
  return api;
}
