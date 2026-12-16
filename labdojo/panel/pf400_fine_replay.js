// Pure ES module for frame-by-frame 3D panel replay of PF400 fine_ops trajectories.
// Zero external imports so it runs both in the browser panel and directly under Node.js.
// Compatible with labdojo/panel/arm_retarget.js createArmRetarget(...).pose(joints)
// and scene.js PF400 joint/finger conventions.
//
// Orthogonal variant model:
// 1. ARM_VARIANTS defines the 6 concrete PF400 body specifications
//    (Z stroke 400 / 750 / 1160 mm x standard 225+210 mm / extended 302+289 mm).
// 2. Optional 5th-axis linear rail is configured orthogonally via rail_stroke_mm
//    (null when unmounted, or 1000 / 1500 / 2000 mm when mounted).

export const FINE_OPS_SCHEMA_VERSION = 1;

export const SUPPORTED_RAIL_STROKES_MM = Object.freeze([1000, 1500, 2000]);

const SHARED_PF400_TOOL_KINEMATICS = Object.freeze({
  tool_m: 0.144,
  rest_tcp_height_m: 0.03157,
  bear_gap_m: 0.11946,
  jaw_closed_gap_m: 0.0856,
  jaw_open_gap_m: 0.11946,
});

function makeArmVariant({ id, arm_class, upper_m, forearm_m, reach_mm, z_stroke_mm, column_height_mm }) {
  return Object.freeze({
    id,
    arm_class,
    upper_m,
    forearm_m,
    tool_m: SHARED_PF400_TOOL_KINEMATICS.tool_m,
    rest_tcp_height_m: SHARED_PF400_TOOL_KINEMATICS.rest_tcp_height_m,
    bear_gap_m: SHARED_PF400_TOOL_KINEMATICS.bear_gap_m,
    jaw_closed_gap_m: SHARED_PF400_TOOL_KINEMATICS.jaw_closed_gap_m,
    jaw_open_gap_m: SHARED_PF400_TOOL_KINEMATICS.jaw_open_gap_m,
    reach_mm,
    z_stroke_mm,
    column_height_mm,
    lift_window_m: Object.freeze([0.0, z_stroke_mm / 1000]),
  });
}

export const ARM_VARIANTS = Object.freeze({
  pf400_z400: makeArmVariant({
    id: "pf400_z400",
    arm_class: "standard",
    upper_m: 0.225,
    forearm_m: 0.210,
    reach_mm: 579,
    z_stroke_mm: 400,
    column_height_mm: 679,
  }),
  pf400_z750: makeArmVariant({
    id: "pf400_z750",
    arm_class: "standard",
    upper_m: 0.225,
    forearm_m: 0.210,
    reach_mm: 579,
    z_stroke_mm: 750,
    column_height_mm: 1029,
  }),
  pf400_z1160: makeArmVariant({
    id: "pf400_z1160",
    arm_class: "standard",
    upper_m: 0.225,
    forearm_m: 0.210,
    reach_mm: 579,
    z_stroke_mm: 1160,
    column_height_mm: 1439,
  }),
  pf400_ext_z400: makeArmVariant({
    id: "pf400_ext_z400",
    arm_class: "extended",
    upper_m: 0.302,
    forearm_m: 0.289,
    reach_mm: 734,
    z_stroke_mm: 400,
    column_height_mm: 679,
  }),
  pf400_ext_z750: makeArmVariant({
    id: "pf400_ext_z750",
    arm_class: "extended",
    upper_m: 0.302,
    forearm_m: 0.289,
    reach_mm: 734,
    z_stroke_mm: 750,
    column_height_mm: 1029,
  }),
  pf400_ext_z1160: makeArmVariant({
    id: "pf400_ext_z1160",
    arm_class: "extended",
    upper_m: 0.302,
    forearm_m: 0.289,
    reach_mm: 734,
    z_stroke_mm: 1160,
    column_height_mm: 1439,
  }),
});

export const SUPPORTED_ARM_VARIANTS = Object.freeze(Object.keys(ARM_VARIANTS));

export const DEFAULT_KINEMATICS = Object.freeze({
  upper_m: ARM_VARIANTS.pf400_z750.upper_m,
  forearm_m: ARM_VARIANTS.pf400_z750.forearm_m,
  tool_m: SHARED_PF400_TOOL_KINEMATICS.tool_m,
  rest_tcp_height_m: SHARED_PF400_TOOL_KINEMATICS.rest_tcp_height_m,
  bear_gap_m: SHARED_PF400_TOOL_KINEMATICS.bear_gap_m,
  jaw_closed_gap_m: SHARED_PF400_TOOL_KINEMATICS.jaw_closed_gap_m,
  jaw_open_gap_m: SHARED_PF400_TOOL_KINEMATICS.jaw_open_gap_m,
});

const SBS_BASE_SIZE_M = Object.freeze([0.12776, 0.01435, 0.08548]);

const RAW_LABWARE_SPECS = Object.freeze({
  microplate_96: Object.freeze({
    id: "microplate_96",
    label: "96-well SBS microplate",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.01435, 0.08548]),
    has_lid: false,
    lid_height_m: 0.0,
    is_lid_only: false,
    default_grip_side: "short",
  }),
  deep_well_plate_96: Object.freeze({
    id: "deep_well_plate_96",
    label: "96-well deep well plate",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.044, 0.08548]),
    has_lid: false,
    lid_height_m: 0.0,
    is_lid_only: false,
    default_grip_side: "short",
  }),
  lidded_microplate_96: Object.freeze({
    id: "lidded_microplate_96",
    label: "Lidded 96-well SBS microplate",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.0175, 0.08548]),
    has_lid: true,
    lid_height_m: 0.0085,
    is_lid_only: false,
    default_grip_side: "short",
  }),
  plate_lid: Object.freeze({
    id: "plate_lid",
    label: "SBS microplate lid",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.0085, 0.08548]),
    has_lid: false,
    lid_height_m: 0.0085,
    is_lid_only: true,
    default_grip_side: "short",
  }),
  tube_rack: Object.freeze({
    id: "tube_rack",
    label: "SBS-footprint tube rack",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.052, 0.08548]),
    has_lid: false,
    lid_height_m: 0.0,
    is_lid_only: false,
    default_grip_side: "short",
  }),
  vial_rack: Object.freeze({
    id: "vial_rack",
    label: "SBS-footprint vial rack",
    shape: "box",
    size_m: Object.freeze([0.12776, 0.038, 0.08548]),
    has_lid: false,
    lid_height_m: 0.0,
    is_lid_only: false,
    default_grip_side: "short",
  }),
  screw_cap_tube: Object.freeze({
    id: "screw_cap_tube",
    label: "Screw-cap sample tube",
    shape: "cylinder",
    size_m: Object.freeze([0.016, 0.082, 0.016]),
    radius_m: 0.008,
    has_lid: false,
    lid_height_m: 0.0,
    is_lid_only: false,
    default_grip_side: "diameter",
  }),
});

export const SUPPORTED_LABWARE_IDS = Object.freeze(Object.keys(RAW_LABWARE_SPECS));

const LID_STATE_PLATE = new Set(["on_plate", "closed", "covered", "relid", "relidded"]);
const LID_STATE_GRIPPER = new Set(["held", "lifted", "in_gripper", "delidding", "relidding"]);
const LID_STATE_PARK = new Set(["parked", "lid_park", "off_plate", "delid", "delidded", "open"]);
const LID_STATE_NONE = new Set(["", "none"]);

const EPS_M = 1e-6;
const EPS_MM = 1e-4;

function assertFiniteNumber(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new RangeError(`${label} must be a finite number, got ${String(value)}`);
  }
  return value;
}

function degToRad(deg) {
  return (deg * Math.PI) / 180;
}

export function armVariantSpec(armAsset) {
  const key = String(armAsset ?? "");
  const spec = ARM_VARIANTS[key];
  if (!spec) {
    throw new RangeError(
      `Unsupported arm_asset variant: ${key} (expected one of ${SUPPORTED_ARM_VARIANTS.join(", ")})`,
    );
  }
  return {
    ...spec,
    lift_window_m: [...spec.lift_window_m],
  };
}

function normalizeRailStrokeMm(rawRailStroke) {
  if (rawRailStroke == null) {
    return null;
  }
  const stroke = assertFiniteNumber(rawRailStroke, "rail_stroke_mm");
  if (!SUPPORTED_RAIL_STROKES_MM.includes(stroke)) {
    throw new RangeError(
      `Unsupported rail_stroke_mm: ${stroke} (expected null or one of ${SUPPORTED_RAIL_STROKES_MM.join(", ")})`,
    );
  }
  return stroke;
}

function normalizeFrame(raw, index, variant, railStrokeMm) {
  if (!raw || typeof raw !== "object") {
    throw new TypeError(`frames[${index}] must be an object`);
  }
  const t = assertFiniteNumber(raw.t, `frames[${index}].t`);
  if (!Array.isArray(raw.joints) || raw.joints.length !== 4) {
    throw new RangeError(`frames[${index}].joints must be a 4-element numeric array`);
  }
  const joints = raw.joints.map((v, j) => assertFiniteNumber(v, `frames[${index}].joints[${j}]`));
  const [minLiftM, maxLiftM] = variant.lift_window_m;
  if (joints[0] < minLiftM - EPS_M || joints[0] > maxLiftM + EPS_M) {
    throw new RangeError(
      `frames[${index}].joints[0] lift_m=${joints[0]} out of range [${minLiftM}, ${maxLiftM}] for ${variant.id}`,
    );
  }
  const gripper_width_mm = assertFiniteNumber(
    raw.gripper_width_mm ?? variant.jaw_open_gap_m * 1000,
    `frames[${index}].gripper_width_mm`,
  );
  if (gripper_width_mm < 0) {
    throw new RangeError(`frames[${index}].gripper_width_mm cannot be negative`);
  }
  const grip_force_n = assertFiniteNumber(raw.grip_force_n ?? 0, `frames[${index}].grip_force_n`);
  if (grip_force_n < 0) {
    throw new RangeError(`frames[${index}].grip_force_n cannot be negative`);
  }
  const rail_mm = assertFiniteNumber(raw.rail_mm ?? 0, `frames[${index}].rail_mm`);
  if (railStrokeMm === null) {
    if (Math.abs(rail_mm) > EPS_MM) {
      throw new RangeError(
        `frames[${index}].rail_mm=${rail_mm} is non-zero while optional rail base is not mounted (rail_stroke_mm=null)`,
      );
    }
  } else if (rail_mm < -EPS_MM || rail_mm > railStrokeMm + EPS_MM) {
    throw new RangeError(
      `frames[${index}].rail_mm=${rail_mm} out of mounted rail stroke [0, ${railStrokeMm}]`,
    );
  }
  const holding = Boolean(raw.holding);
  const held_labware = raw.held_labware == null || raw.held_labware === "" ? null : String(raw.held_labware);
  if (held_labware !== null && !Object.prototype.hasOwnProperty.call(RAW_LABWARE_SPECS, held_labware)) {
    throw new RangeError(`frames[${index}].held_labware unknown labware: ${held_labware}`);
  }
  const a1_orientation_deg = assertFiniteNumber(
    raw.a1_orientation_deg ?? 0,
    `frames[${index}].a1_orientation_deg`,
  );
  const lid_state = raw.lid_state == null ? "none" : String(raw.lid_state);
  resolveLidDisplayState(lid_state);
  return {
    t,
    joints,
    gripper_width_mm,
    grip_force_n,
    rail_mm,
    holding,
    held_labware,
    a1_orientation_deg,
    lid_state,
  };
}

export function validateFineOpsTrajectory(trajectory, options = {}) {
  if (!trajectory || typeof trajectory !== "object") {
    throw new TypeError("trajectory must be an object");
  }
  if (trajectory.schema_version !== FINE_OPS_SCHEMA_VERSION) {
    throw new RangeError(
      `Unsupported fine_ops schema_version: ${String(trajectory.schema_version)} (expected ${FINE_OPS_SCHEMA_VERSION})`,
    );
  }
  if (!Array.isArray(trajectory.frames) || trajectory.frames.length === 0) {
    throw new RangeError("trajectory.frames must be a non-empty array");
  }
  const armAsset = trajectory.arm_asset ? String(trajectory.arm_asset) : "pf400_z750";
  const variant = armVariantSpec(armAsset);
  const rawKin = trajectory.kinematics && typeof trajectory.kinematics === "object" ? trajectory.kinematics : {};

  // Orthogonal optional linear rail base stroke (null when unmounted; 1000 / 1500 / 2000 mm when mounted).
  const rawRailStroke = trajectory.rail_stroke_mm ?? rawKin.rail_stroke_mm ?? options.railStrokeMm ?? null;
  const railStrokeMm = normalizeRailStrokeMm(rawRailStroke);

  const frames = [];
  let prevT = -Infinity;
  for (let i = 0; i < trajectory.frames.length; i += 1) {
    const f = normalizeFrame(trajectory.frames[i], i, variant, railStrokeMm);
    if (f.t < prevT) {
      throw new RangeError(`trajectory.frames timestamps must be monotonic non-decreasing at index ${i}`);
    }
    prevT = f.t;
    frames.push(f);
  }
  const kinematics = {
    upper_m: assertFiniteNumber(rawKin.upper_m ?? variant.upper_m, "kinematics.upper_m"),
    forearm_m: assertFiniteNumber(rawKin.forearm_m ?? variant.forearm_m, "kinematics.forearm_m"),
    tool_m: assertFiniteNumber(rawKin.tool_m ?? variant.tool_m, "kinematics.tool_m"),
    rest_tcp_height_m: assertFiniteNumber(
      rawKin.rest_tcp_height_m ?? variant.rest_tcp_height_m,
      "kinematics.rest_tcp_height_m",
    ),
    bear_gap_m: assertFiniteNumber(rawKin.bear_gap_m ?? variant.bear_gap_m, "kinematics.bear_gap_m"),
    jaw_closed_gap_m: assertFiniteNumber(
      rawKin.jaw_closed_gap_m ?? variant.jaw_closed_gap_m,
      "kinematics.jaw_closed_gap_m",
    ),
    jaw_open_gap_m: assertFiniteNumber(
      rawKin.jaw_open_gap_m ?? variant.jaw_open_gap_m,
      "kinematics.jaw_open_gap_m",
    ),
    z_stroke_mm: variant.z_stroke_mm,
    column_height_mm: variant.column_height_mm,
    reach_mm: variant.reach_mm,
    lift_window_m: [...variant.lift_window_m],
    rail_stroke_mm: railStrokeMm,
  };
  return {
    schema_version: FINE_OPS_SCHEMA_VERSION,
    arm_asset: variant.id,
    arm_variant: variant,
    rail_stroke_mm: railStrokeMm,
    kinematics,
    frames,
  };
}

export function labwareVisualSpec(heldLabware) {
  if (heldLabware == null || heldLabware === "") {
    return null;
  }
  const key = String(heldLabware);
  const spec = RAW_LABWARE_SPECS[key];
  if (!spec) {
    throw new RangeError(`Unknown held_labware profile: ${key}`);
  }
  const [width_m, height_m, depth_m] = spec.size_m;
  return {
    id: spec.id,
    label: spec.label,
    shape: spec.shape,
    size_m: [width_m, height_m, depth_m],
    width_m,
    height_m,
    depth_m,
    radius_m: spec.radius_m ?? null,
    has_lid: spec.has_lid,
    lid_height_m: spec.lid_height_m,
    is_lid_only: spec.is_lid_only,
    default_grip_side: spec.default_grip_side,
  };
}

export function gripperFingerOffsetM(widthMm, kinematics = DEFAULT_KINEMATICS) {
  const width = assertFiniteNumber(widthMm, "widthMm");
  if (width < 0) {
    throw new RangeError(`widthMm must be non-negative, got ${width}`);
  }
  const kin = kinematics && typeof kinematics === "object" ? kinematics : DEFAULT_KINEMATICS;
  const zeroGapM = assertFiniteNumber(
    kin.bear_gap_m ?? kin.jaw_open_gap_m ?? DEFAULT_KINEMATICS.bear_gap_m,
    "kinematics.bear_gap_m",
  );
  let widthM = width / 1000;
  if (kin.jaw_min_gap_m != null) {
    widthM = Math.max(assertFiniteNumber(kin.jaw_min_gap_m, "kinematics.jaw_min_gap_m"), widthM);
  }
  if (kin.jaw_max_gap_m != null) {
    widthM = Math.min(assertFiniteNumber(kin.jaw_max_gap_m, "kinematics.jaw_max_gap_m"), widthM);
  }
  // Symmetric finger displacement along local Y:
  // fingers[0].position.y = fingerRestY[0] + offset, fingers[1].position.y = fingerRestY[1] - offset.
  return (widthM - zeroGapM) / 2;
}

export function resolveLidDisplayState(lidState) {
  const normalized = lidState == null ? "none" : String(lidState).trim().toLowerCase();
  if (LID_STATE_NONE.has(normalized)) {
    return {
      lid_state: "none",
      location: "none",
      plate_lid_visible: false,
      park_lid_visible: false,
      held_lid_visible: false,
    };
  }
  if (LID_STATE_PLATE.has(normalized)) {
    return {
      lid_state: normalized,
      location: "plate",
      plate_lid_visible: true,
      park_lid_visible: false,
      held_lid_visible: false,
    };
  }
  if (LID_STATE_GRIPPER.has(normalized)) {
    return {
      lid_state: normalized,
      location: "gripper",
      plate_lid_visible: false,
      park_lid_visible: false,
      held_lid_visible: true,
    };
  }
  if (LID_STATE_PARK.has(normalized)) {
    return {
      lid_state: normalized,
      location: "lid_park",
      plate_lid_visible: false,
      park_lid_visible: true,
      held_lid_visible: false,
    };
  }
  throw new RangeError(`Unsupported lid_state: ${String(lidState)}`);
}

function lerp(a, b, alpha) {
  return a + (b - a) * alpha;
}

export function sampleFineOpsFrame(trajectory, t, options = {}) {
  const validated = validateFineOpsTrajectory(trajectory, options);
  const queryT = assertFiniteNumber(t, "t");
  const { frames } = validated;

  if (queryT <= frames[0].t) {
    const f = frames[0];
    return {
      ...f,
      joints: [...f.joints],
      t: queryT,
      clamped_t: f.t,
      alpha: 0,
      segment_index: 0,
      a1_orientation_rad: degToRad(f.a1_orientation_deg),
    };
  }
  const lastIdx = frames.length - 1;
  if (queryT >= frames[lastIdx].t) {
    const f = frames[lastIdx];
    return {
      ...f,
      joints: [...f.joints],
      t: queryT,
      clamped_t: f.t,
      alpha: 1,
      segment_index: Math.max(0, lastIdx - 1),
      a1_orientation_rad: degToRad(f.a1_orientation_deg),
    };
  }

  // Binary search for largest index lo such that frames[lo].t <= queryT.
  let lo = 0;
  let hi = lastIdx;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid].t <= queryT) {
      lo = mid;
    } else {
      hi = mid;
    }
  }
  const a = frames[lo];
  const b = frames[hi];
  const span = b.t - a.t;
  if (span <= 0) {
    return {
      ...b,
      joints: [...b.joints],
      t: queryT,
      clamped_t: b.t,
      alpha: 1,
      segment_index: lo,
      a1_orientation_rad: degToRad(b.a1_orientation_deg),
    };
  }
  const alpha = (queryT - a.t) / span;
  const discreteSource = alpha >= 1 ? b : a;
  return {
    t: queryT,
    clamped_t: queryT,
    alpha,
    segment_index: lo,
    joints: [
      lerp(a.joints[0], b.joints[0], alpha),
      lerp(a.joints[1], b.joints[1], alpha),
      lerp(a.joints[2], b.joints[2], alpha),
      lerp(a.joints[3], b.joints[3], alpha),
    ],
    gripper_width_mm: lerp(a.gripper_width_mm, b.gripper_width_mm, alpha),
    grip_force_n: lerp(a.grip_force_n, b.grip_force_n, alpha),
    rail_mm: lerp(a.rail_mm, b.rail_mm, alpha),
    holding: discreteSource.holding,
    held_labware: discreteSource.held_labware,
    a1_orientation_deg: discreteSource.a1_orientation_deg,
    a1_orientation_rad: degToRad(discreteSource.a1_orientation_deg),
    lid_state: discreteSource.lid_state,
  };
}

function setNodePosition(node, vec) {
  if (!node || !node.position || !vec) return;
  if (Array.isArray(vec)) {
    node.position.x = vec[0];
    node.position.y = vec[1];
    node.position.z = vec[2];
  } else {
    node.position.x = vec.x;
    node.position.y = vec.y;
    node.position.z = vec.z;
  }
}

export function createFineOpsPlayer(rig, trajectory, options = {}) {
  if (!rig || typeof rig !== "object") {
    throw new TypeError("rig must be an object");
  }
  const validated = validateFineOpsTrajectory(trajectory, options);
  const { kinematics, frames, arm_asset: armAsset, arm_variant: armVariant, rail_stroke_mm: railStrokeMm } = validated;

  const jointsNodes = Array.isArray(rig.joints) ? rig.joints : null;
  const fingerNodes = Array.isArray(rig.fingers) && rig.fingers.length === 2 ? rig.fingers : null;
  const fingerRestY = fingerNodes
    ? (Array.isArray(rig.fingerRestY) && rig.fingerRestY.length === 2
      ? [...rig.fingerRestY]
      : [fingerNodes[0].position.y, fingerNodes[1].position.y])
    : null;

  const railNode = rig.railNode ?? rig.baseNode ?? null;
  const railAxis = options.railAxis ?? "x";
  if (railAxis !== "x" && railAxis !== "y" && railAxis !== "z") {
    throw new RangeError(`options.railAxis must be 'x', 'y', or 'z', got ${String(railAxis)}`);
  }
  const railSign = assertFiniteNumber(options.railSign ?? 1, "options.railSign");
  const railRest = railNode && railNode.position ? railNode.position[railAxis] : 0;

  const payloadNode = rig.payloadNode ?? rig.heldPayloadNode ?? null;
  const a1Axis = options.a1Axis ?? "y";
  if (a1Axis !== "x" && a1Axis !== "y" && a1Axis !== "z") {
    throw new RangeError(`options.a1Axis must be 'x', 'y', or 'z', got ${String(a1Axis)}`);
  }
  const payloadBaseSizeM = Array.isArray(options.payloadBaseSizeM) && options.payloadBaseSizeM.length === 3
    ? options.payloadBaseSizeM.map((v, idx) => assertFiniteNumber(v, `options.payloadBaseSizeM[${idx}]`))
    : [...SBS_BASE_SIZE_M];
  const payloadRestRot = payloadNode && payloadNode.rotation ? payloadNode.rotation[a1Axis] : 0;
  const followTcp = Boolean(options.followTcp);
  const keepUnheldPayloadVisible = Boolean(options.keepUnheldPayloadVisible);
  const unheldPosition = options.unheldPosition ?? null;
  let tcpGripOffsetM = [0, 0, 0];
  if (typeof options.tcpGripOffsetM === "number") {
    tcpGripOffsetM = [0, assertFiniteNumber(options.tcpGripOffsetM, "options.tcpGripOffsetM"), 0];
  } else if (Array.isArray(options.tcpGripOffsetM) && options.tcpGripOffsetM.length === 3) {
    tcpGripOffsetM = options.tcpGripOffsetM.map((v, idx) => assertFiniteNumber(v, `options.tcpGripOffsetM[${idx}]`));
  }

  const plateLidNode = rig.plateLidNode ?? null;
  const parkLidNode = rig.parkLidNode ?? null;
  const heldLidNode = rig.heldLidNode ?? null;
  const movableLidNode = rig.lidNode ?? null;
  const plateTopPosition = options.plateTopPosition ?? null;
  const lidParkPosition = options.lidParkPosition ?? null;

  const cameraNode = options.camera ?? rig.camera ?? null;
  const controlsNode = options.controls ?? rig.controls ?? null;
  let cameraBaseM = resolveVec3(options.baseM ?? options.base_m ?? rig.baseM ?? rig.base_m, "options.baseM", [0, 0, 0]);
  let cameraBaseYawRad = assertFiniteNumber(
    options.baseYawRad ?? options.base_yaw_rad ?? rig.baseYawRad ?? rig.base_yaw_rad ?? 0,
    "options.baseYawRad",
  );
  let cameraSceneBounds = options.sceneBounds ?? options.scene_bounds_m ?? null;
  let activeCameraView = options.cameraView ?? options.camera_view ?? null;
  if (activeCameraView !== null) {
    assertValidCameraView(activeCameraView);
  }

  const startTime = frames[0].t;
  const endTime = frames[frames.length - 1].t;
  const duration = endTime - startTime;

  let currentTime = startTime;
  let lastSolvedJoints = null;
  let lastFrame = null;
  let lastState = null;

  function readTcpPosition() {
    const tcp = rig.tcp;
    if (!tcp) return null;
    if (typeof tcp.getWorldPosition === "function") {
      const target = {
        x: 0,
        y: 0,
        z: 0,
        set(x, y, z) {
          this.x = x;
          this.y = y;
          this.z = z;
          return this;
        },
        setFromMatrixPosition(m) {
          const e = m && m.elements ? m.elements : null;
          if (e && e.length >= 15) {
            this.x = e[12];
            this.y = e[13];
            this.z = e[14];
          }
          return this;
        },
      };
      const out = tcp.getWorldPosition(target) || target;
      return [Number(out.x) || 0, Number(out.y) || 0, Number(out.z) || 0];
    }
    if (tcp.position) {
      return [Number(tcp.position.x) || 0, Number(tcp.position.y) || 0, Number(tcp.position.z) || 0];
    }
    return null;
  }

  function applyFrame(frame) {
    const rawJoints = frame.joints;
    let modelJoints = rawJoints;
    let retargetFallback = false;
    if (rig.retarget && typeof rig.retarget.pose === "function") {
      const solved = rig.retarget.pose(rawJoints);
      if (solved && Array.isArray(solved) && solved.length === 4) {
        modelJoints = solved;
        lastSolvedJoints = [...solved];
      } else {
        retargetFallback = true;
        modelJoints = lastSolvedJoints ? [...lastSolvedJoints] : null;
      }
    } else {
      lastSolvedJoints = [...rawJoints];
    }

    if (jointsNodes && jointsNodes.length === 4 && modelJoints) {
      const [lift, shoulder, elbow, wrist] = jointsNodes;
      lift.position.z = modelJoints[0];
      shoulder.rotation.z = modelJoints[1];
      elbow.rotation.z = modelJoints[2];
      wrist.rotation.z = modelJoints[3];
    }

    const fingerOffsetM = gripperFingerOffsetM(frame.gripper_width_mm, kinematics);
    if (fingerNodes && fingerRestY) {
      fingerNodes[0].position.y = fingerRestY[0] + fingerOffsetM;
      fingerNodes[1].position.y = fingerRestY[1] - fingerOffsetM;
    }

    const railOffsetM = railStrokeMm === null ? 0.0 : (frame.rail_mm / 1000) * railSign;
    if (railNode && railNode.position) {
      railNode.position[railAxis] = railRest + railOffsetM;
    }

    const spec = labwareVisualSpec(frame.held_labware);
    const a1Rad = degToRad(frame.a1_orientation_deg);
    const payloadVisible = Boolean(frame.holding && spec);
    const tcpPositionM = followTcp ? readTcpPosition() : null;
    if (payloadNode) {
      payloadNode.visible = payloadVisible || keepUnheldPayloadVisible;
      if (payloadVisible && spec) {
        if (payloadNode.scale) {
          payloadNode.scale.x = spec.width_m / payloadBaseSizeM[0];
          payloadNode.scale.y = spec.height_m / payloadBaseSizeM[1];
          payloadNode.scale.z = spec.depth_m / payloadBaseSizeM[2];
        }
        if (payloadNode.rotation) {
          payloadNode.rotation[a1Axis] = payloadRestRot + a1Rad;
        }
        if (tcpPositionM && payloadNode.position) {
          setNodePosition(payloadNode, [
            tcpPositionM[0] - tcpGripOffsetM[0],
            tcpPositionM[1] - tcpGripOffsetM[1],
            tcpPositionM[2] - tcpGripOffsetM[2],
          ]);
        }
        if (payloadNode.userData && typeof payloadNode.userData === "object") {
          payloadNode.userData.fineOpsPayload = {
            held_labware: spec.id,
            shape: spec.shape,
            size_m: [...spec.size_m],
            a1_orientation_deg: frame.a1_orientation_deg,
          };
        }
      } else if (!payloadVisible && keepUnheldPayloadVisible && unheldPosition && payloadNode.position) {
        setNodePosition(payloadNode, unheldPosition);
      }
    }

    const lidDisplay = resolveLidDisplayState(frame.lid_state);
    if (plateLidNode) {
      plateLidNode.visible = lidDisplay.plate_lid_visible;
    }
    if (parkLidNode) {
      parkLidNode.visible = lidDisplay.park_lid_visible;
    }
    if (heldLidNode) {
      heldLidNode.visible = lidDisplay.held_lid_visible;
    }
    if (movableLidNode) {
      if (lidDisplay.location === "plate") {
        movableLidNode.visible = true;
        if (plateTopPosition) setNodePosition(movableLidNode, plateTopPosition);
      } else if (lidDisplay.location === "lid_park") {
        movableLidNode.visible = true;
        if (lidParkPosition) setNodePosition(movableLidNode, lidParkPosition);
      } else {
        movableLidNode.visible = false;
      }
    }

    let cameraPose = null;
    if (activeCameraView !== null) {
      const camOpts = {
        armAsset,
        kinematics,
        baseM: cameraBaseM,
        baseYawRad: cameraBaseYawRad,
        railAxis,
        railSign,
        sceneBounds: cameraSceneBounds,
      };
      if (cameraNode) {
        cameraPose = applyFineOpsCameraView(cameraNode, controlsNode, frame, activeCameraView, camOpts);
      } else {
        cameraPose = computeFineOpsCameraPose(frame, activeCameraView, camOpts);
      }
    }

    lastFrame = frame;
    lastState = {
      t: frame.t,
      arm_asset: armAsset,
      rail_stroke_mm: railStrokeMm,
      joints: [...rawJoints],
      model_joints: modelJoints ? [...modelJoints] : null,
      retarget_fallback: retargetFallback,
      gripper_width_mm: frame.gripper_width_mm,
      grip_force_n: frame.grip_force_n,
      finger_offset_m: fingerOffsetM,
      rail_mm: frame.rail_mm,
      rail_offset_m: railOffsetM,
      holding: frame.holding,
      held_labware: frame.held_labware,
      labware_spec: spec,
      a1_orientation_deg: frame.a1_orientation_deg,
      a1_orientation_rad: a1Rad,
      tcp_position_m: tcpPositionM ? [...tcpPositionM] : null,
      camera_view: activeCameraView,
      camera_pose: cameraPose,
      lid_state: frame.lid_state,
      lid_display: lidDisplay,
    };
    return lastState;
  }

  function setCameraView(view, viewOptions = {}) {
    if (view === null || view === undefined) {
      activeCameraView = null;
      if (lastState) {
        lastState = { ...lastState, camera_view: null, camera_pose: null };
      }
      return null;
    }
    assertValidCameraView(view);
    activeCameraView = view;
    if (viewOptions.baseM !== undefined || viewOptions.base_m !== undefined) {
      cameraBaseM = resolveVec3(viewOptions.baseM ?? viewOptions.base_m, "viewOptions.baseM", cameraBaseM);
    }
    if (viewOptions.baseYawRad !== undefined || viewOptions.base_yaw_rad !== undefined) {
      cameraBaseYawRad = assertFiniteNumber(
        viewOptions.baseYawRad ?? viewOptions.base_yaw_rad,
        "viewOptions.baseYawRad",
      );
    }
    if (viewOptions.sceneBounds !== undefined || viewOptions.scene_bounds_m !== undefined) {
      cameraSceneBounds = viewOptions.sceneBounds ?? viewOptions.scene_bounds_m ?? null;
    }
    if (lastFrame) {
      const updated = applyFrame(lastFrame);
      return updated.camera_pose;
    }
    return null;
  }

  function seek(t) {
    const queryT = assertFiniteNumber(t, "t");
    currentTime = Math.max(startTime, Math.min(endTime, queryT));
    const frame = sampleFineOpsFrame(validated, queryT);
    return applyFrame(frame);
  }

  function step(dt) {
    const delta = assertFiniteNumber(dt, "dt");
    return seek(currentTime + delta);
  }

  function reset() {
    lastSolvedJoints = null;
    return seek(startTime);
  }

  return {
    arm_asset: armAsset,
    arm_variant: { ...armVariant, lift_window_m: [...armVariant.lift_window_m] },
    rail_stroke_mm: railStrokeMm,
    kinematics: { ...kinematics, lift_window_m: [...kinematics.lift_window_m] },
    start_time: startTime,
    end_time: endTime,
    duration,
    sample: (t) => sampleFineOpsFrame(validated, t),
    applyFrame,
    seek,
    step,
    reset,
    setCameraView,
    getCameraView: () => activeCameraView,
    getCameraPose: () => lastState?.camera_pose ?? null,
    getState: () => lastState,
  };
}

/**
 * Valid homologous PF400 camera views shared with labdojo.simulator.pf400_visual_obs.
 */
export const VALID_FINE_OPS_CAMERA_VIEWS = Object.freeze(["overview", "wrist", "side"]);

function assertValidCameraView(view) {
  if (typeof view !== "string" || !VALID_FINE_OPS_CAMERA_VIEWS.includes(view)) {
    throw new RangeError(
      `Unsupported PF400 fine_ops camera view '${String(view)}'; expected one of ${VALID_FINE_OPS_CAMERA_VIEWS.join(", ")}`,
    );
  }
  return view;
}

function resolveVec3(value, label, fallback = [0, 0, 0]) {
  if (value === undefined || value === null) return [...fallback];
  if (Array.isArray(value) && value.length === 3) {
    return [
      assertFiniteNumber(value[0], `${label}[0]`),
      assertFiniteNumber(value[1], `${label}[1]`),
      assertFiniteNumber(value[2], `${label}[2]`),
    ];
  }
  if (typeof value === "object" && "x" in value && "y" in value && "z" in value) {
    return [
      assertFiniteNumber(value.x, `${label}.x`),
      assertFiniteNumber(value.y, `${label}.y`),
      assertFiniteNumber(value.z, `${label}.z`),
    ];
  }
  throw new TypeError(`${label} must be a 3-element array or {x, y, z} vector`);
}

function normalizeRailAxisVector(railAxis = "x", railSign = 1) {
  const sign = assertFiniteNumber(railSign, "railSign");
  if (railAxis === "x") return [sign, 0, 0];
  if (railAxis === "y") return [0, sign, 0];
  if (railAxis === "z") return [0, 0, sign];
  if (Array.isArray(railAxis) && railAxis.length === 3) {
    const ax = assertFiniteNumber(railAxis[0], "railAxis[0]");
    const ay = assertFiniteNumber(railAxis[1], "railAxis[1]");
    const az = assertFiniteNumber(railAxis[2], "railAxis[2]");
    const norm = Math.hypot(ax, ay, az);
    if (norm <= 1e-12) {
      throw new RangeError("railAxis vector must be non-zero");
    }
    return [(ax / norm) * sign, (ay / norm) * sign, (az / norm) * sign];
  }
  throw new RangeError(`railAxis must be 'x', 'y', 'z', or a 3-element vector, got ${String(railAxis)}`);
}

function resolveSceneBoundsCenter(sceneBounds) {
  if (sceneBounds === undefined || sceneBounds === null) return null;
  if (Array.isArray(sceneBounds)) {
    if (sceneBounds.length === 6) {
      const vals = sceneBounds.map((v, i) => assertFiniteNumber(v, `sceneBounds[${i}]`));
      return [(vals[0] + vals[3]) / 2, (vals[1] + vals[4]) / 2, (vals[2] + vals[5]) / 2];
    }
    if (sceneBounds.length === 2) {
      const min = resolveVec3(sceneBounds[0], "sceneBounds[0]");
      const max = resolveVec3(sceneBounds[1], "sceneBounds[1]");
      return [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
    }
  }
  if (typeof sceneBounds === "object" && sceneBounds.min && sceneBounds.max) {
    const min = resolveVec3(sceneBounds.min, "sceneBounds.min");
    const max = resolveVec3(sceneBounds.max, "sceneBounds.max");
    return [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
  }
  throw new TypeError("sceneBounds must be {min, max}, [min, max], or [x0, y0, z0, x1, y1, z1]");
}

function resolveCameraKinematics(frame, kinematics, options = {}) {
  const armAsset = options.armAsset ?? options.arm_asset ?? frame?.arm_asset ?? null;
  const variant = armAsset && ARM_VARIANTS[armAsset] ? ARM_VARIANTS[armAsset] : null;
  const base = variant
    ? {
      upper_m: variant.upper_m,
      forearm_m: variant.forearm_m,
      tool_m: variant.tool_m,
      rest_tcp_height_m: DEFAULT_KINEMATICS.rest_tcp_height_m,
    }
    : DEFAULT_KINEMATICS;
  const src = kinematics && typeof kinematics === "object"
    ? kinematics
    : (options.kinematics && typeof options.kinematics === "object" ? options.kinematics : {});
  return {
    upper_m: assertFiniteNumber(src.upper_m ?? base.upper_m, "kinematics.upper_m"),
    forearm_m: assertFiniteNumber(src.forearm_m ?? base.forearm_m, "kinematics.forearm_m"),
    tool_m: assertFiniteNumber(src.tool_m ?? base.tool_m, "kinematics.tool_m"),
    rest_tcp_height_m: assertFiniteNumber(src.rest_tcp_height_m ?? base.rest_tcp_height_m, "kinematics.rest_tcp_height_m"),
  };
}

function setVec3OnTarget(target, vec) {
  if (!target) return;
  if (typeof target.set === "function") {
    target.set(vec[0], vec[1], vec[2]);
  } else {
    target.x = vec[0];
    target.y = vec[1];
    target.z = vec[2];
  }
}

/**
 * Compute exact Y-up world TCP coordinates [x, y, z] in metres from a PF400
 * fine_ops frame, matching labdojo.simulator.pf400_fine_kinematics.forward_kinematics.
 */
export function computeFineOpsTcpM(frame, kinematics = null, options = {}) {
  if (!frame || typeof frame !== "object") {
    throw new TypeError("frame must be an object");
  }
  if (!Array.isArray(frame.joints) || frame.joints.length !== 4) {
    throw new RangeError("frame.joints must be a 4-element array [lift_m, j2_rad, j3_rad, j4_rad]");
  }
  const liftM = assertFiniteNumber(frame.joints[0], "frame.joints[0]");
  const j2Rad = assertFiniteNumber(frame.joints[1], "frame.joints[1]");
  const j3Rad = assertFiniteNumber(frame.joints[2], "frame.joints[2]");
  const j4Rad = assertFiniteNumber(frame.joints[3], "frame.joints[3]");
  const kin = resolveCameraKinematics(frame, kinematics, options);
  const [bx, by, bz] = resolveVec3(options.baseM ?? options.base_m, "options.baseM", [0, 0, 0]);
  const baseYawRad = assertFiniteNumber(options.baseYawRad ?? options.base_yaw_rad ?? 0, "options.baseYawRad");
  const railMm = assertFiniteNumber(frame.rail_mm ?? 0, "frame.rail_mm");
  const [ax, ay, az] = normalizeRailAxisVector(options.railAxis ?? options.rail_axis ?? "x", options.railSign ?? 1);
  const shiftM = railMm / 1000;
  const effBx = bx + shiftM * ax;
  const effBy = by + shiftM * ay;
  const effBz = bz + shiftM * az;

  const tcpY = effBy + kin.rest_tcp_height_m + liftM;
  const shoulderWorld = baseYawRad + j2Rad;
  const elbowX = effBx + kin.upper_m * Math.cos(shoulderWorld);
  const elbowZ = effBz - kin.upper_m * Math.sin(shoulderWorld);
  const forearmWorld = shoulderWorld + j3Rad;
  const wristX = elbowX + kin.forearm_m * Math.cos(forearmWorld);
  const wristZ = elbowZ - kin.forearm_m * Math.sin(forearmWorld);
  const toolHeading = forearmWorld + j4Rad;
  const tcpX = wristX + kin.tool_m * Math.cos(toolHeading);
  const tcpZ = wristZ - kin.tool_m * Math.sin(toolHeading);
  return [tcpX, tcpY, tcpZ];
}

/**
 * Compute homologous camera extrinsics ({view, eye_m, target_m, up_m, fov_deg})
 * matching labdojo.simulator.pf400_visual_obs.compute_camera_pose.
 */
export function computeFineOpsCameraPose(frame, view = "overview", options = {}) {
  assertValidCameraView(view);
  const [bx, by, bz] = resolveVec3(options.baseM ?? options.base_m, "options.baseM", [0, 0, 0]);
  const baseYawRad = assertFiniteNumber(options.baseYawRad ?? options.base_yaw_rad ?? 0, "options.baseYawRad");
  const railMm = assertFiniteNumber(frame?.rail_mm ?? 0, "frame.rail_mm");
  const [ax, ay, az] = normalizeRailAxisVector(options.railAxis ?? options.rail_axis ?? "x", options.railSign ?? 1);
  const shiftM = railMm / 1000;
  const effBx = bx + shiftM * ax;
  const effBy = by + shiftM * ay;
  const effBz = bz + shiftM * az;
  const defaultCenter = [effBx + 0.28, effBy + 0.24, effBz];
  const boundsCenter = resolveSceneBoundsCenter(options.sceneBounds ?? options.scene_bounds_m);

  if (view === "overview") {
    const [tx, ty, tz] = boundsCenter ?? defaultCenter;
    return {
      view,
      eye_m: [tx + 0.72, ty + 0.68, tz + 0.82],
      target_m: [tx, ty, tz],
      up_m: [0, 1, 0],
      fov_deg: 42,
    };
  }

  if (view === "wrist") {
    const tcp = options.tcpM !== undefined || options.tcp_m !== undefined
      ? resolveVec3(options.tcpM ?? options.tcp_m, "options.tcpM")
      : computeFineOpsTcpM(frame, options.kinematics ?? null, options);
    const [tcpX, tcpY, tcpZ] = tcp;
    let yawRad;
    const explicitYawDeg = options.gripperYawDeg ?? options.gripper_yaw_deg ?? frame?.gripper_yaw_deg;
    if (explicitYawDeg !== undefined && explicitYawDeg !== null) {
      yawRad = degToRad(assertFiniteNumber(explicitYawDeg, "gripper_yaw_deg"));
    } else if (Array.isArray(frame?.joints) && frame.joints.length === 4) {
      const j2 = assertFiniteNumber(frame.joints[1], "frame.joints[1]");
      const j3 = assertFiniteNumber(frame.joints[2], "frame.joints[2]");
      const j4 = assertFiniteNumber(frame.joints[3], "frame.joints[3]");
      yawRad = baseYawRad + j2 + j3 + j4;
    } else {
      yawRad = baseYawRad;
    }
    const hx = Math.cos(yawRad);
    const hz = -Math.sin(yawRad);
    return {
      view,
      eye_m: [tcpX - 0.04 * hx, tcpY + 0.26, tcpZ - 0.04 * hz],
      target_m: [tcpX, tcpY - 0.02, tcpZ],
      up_m: [hx, 0, hz],
      fov_deg: 52,
    };
  }

  const [cx, cy, cz] = boundsCenter ?? defaultCenter;
  return {
    view,
    eye_m: [cx, cy + 0.08, cz + 1.15],
    target_m: [cx, cy + 0.04, cz],
    up_m: [0, 1, 0],
    fov_deg: 38,
  };
}

/**
 * Apply a homologous PF400 camera view ('overview', 'wrist', or 'side') to a
 * Three.js PerspectiveCamera (and optional OrbitControls) and return the pose.
 */
export function applyFineOpsCameraView(camera, controls, frame, view = "overview", options = {}) {
  const pose = computeFineOpsCameraPose(frame, view, options);
  if (camera) {
    setVec3OnTarget(camera.up, pose.up_m);
    setVec3OnTarget(camera.position, pose.eye_m);
    if ("fov" in camera && camera.fov !== pose.fov_deg) {
      camera.fov = pose.fov_deg;
      if (typeof camera.updateProjectionMatrix === "function") {
        camera.updateProjectionMatrix();
      }
    }
  }
  if (controls) {
    if (controls.target) {
      setVec3OnTarget(controls.target, pose.target_m);
    }
    if (typeof controls.update === "function") {
      controls.update();
    }
  }
  if (camera) {
    setVec3OnTarget(camera.up, pose.up_m);
    setVec3OnTarget(camera.position, pose.eye_m);
    if (typeof camera.lookAt === "function") {
      camera.lookAt(pose.target_m[0], pose.target_m[1], pose.target_m[2]);
    }
    if (typeof camera.updateMatrixWorld === "function") {
      camera.updateMatrixWorld(true);
    }
  }
  return pose;
}

/**
 * Lightweight structural guard to distinguish frozen schema_version=1 PF400
 * fine_ops trajectories from legacy simplified transfer trajectories.
 */
export function isFineOpsTrajectory(candidate) {
  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
    return false;
  }
  return candidate.schema_version === FINE_OPS_SCHEMA_VERSION
    && typeof candidate.arm_asset === "string"
    && Array.isArray(candidate.frames)
    && candidate.frames.length > 0;
}

/**
 * Extract an optional fine_ops trajectory from a panel or workcell state object
 * without intercepting legacy transfer trajectories.
 */
export function extractFineOpsTrajectory(state) {
  if (!state || typeof state !== "object") return null;
  if (isFineOpsTrajectory(state.fine_ops_trajectory)) {
    return state.fine_ops_trajectory;
  }
  if (isFineOpsTrajectory(state.transfer?.fine_ops_trajectory)) {
    return state.transfer.fine_ops_trajectory;
  }
  if (isFineOpsTrajectory(state.transfer?.trajectory)) {
    return state.transfer.trajectory;
  }
  return null;
}

/**
 * Validate and summarize a fine_ops trajectory for panel previews and diagnostics.
 */
export function summarizeFineOpsTrajectory(trajectory, options = {}) {
  const validated = validateFineOpsTrajectory(trajectory, options);
  const { frames, arm_asset: armAsset, arm_variant: armVariant, rail_stroke_mm: railStrokeMm } = validated;
  const labwareSeen = [];
  const lidStatesSeen = [];
  let minLiftM = Infinity;
  let maxLiftM = -Infinity;
  let minRailMm = Infinity;
  let maxRailMm = -Infinity;
  let minWidthMm = Infinity;
  let maxWidthMm = -Infinity;
  for (const frame of frames) {
    if (frame.held_labware && !labwareSeen.includes(frame.held_labware)) {
      labwareSeen.push(frame.held_labware);
    }
    if (!lidStatesSeen.includes(frame.lid_state)) {
      lidStatesSeen.push(frame.lid_state);
    }
    minLiftM = Math.min(minLiftM, frame.joints[0]);
    maxLiftM = Math.max(maxLiftM, frame.joints[0]);
    minRailMm = Math.min(minRailMm, frame.rail_mm);
    maxRailMm = Math.max(maxRailMm, frame.rail_mm);
    minWidthMm = Math.min(minWidthMm, frame.gripper_width_mm);
    maxWidthMm = Math.max(maxWidthMm, frame.gripper_width_mm);
  }
  const startTime = frames[0].t;
  const endTime = frames[frames.length - 1].t;
  return {
    schema_version: FINE_OPS_SCHEMA_VERSION,
    arm_asset: armAsset,
    arm_variant: { ...armVariant, lift_window_m: [...armVariant.lift_window_m] },
    rail_stroke_mm: railStrokeMm,
    frame_count: frames.length,
    start_time: startTime,
    end_time: endTime,
    duration: endTime - startTime,
    labware_seen: labwareSeen,
    lid_states_seen: lidStatesSeen,
    min_lift_m: minLiftM,
    max_lift_m: maxLiftM,
    min_rail_mm: minRailMm,
    max_rail_mm: maxRailMm,
    min_gripper_width_mm: minWidthMm,
    max_gripper_width_mm: maxWidthMm,
  };
}

/**
 * Normalize either a raw rig object or a Scene workcell instance into the rig
 * and player options consumed by createFineOpsPlayer.
 */
export function resolveSceneFineOpsRig(sceneOrRig, options = {}) {
  if (!sceneOrRig || typeof sceneOrRig !== "object") {
    throw new TypeError("sceneOrRig must be an object");
  }
  const isSceneLike = typeof sceneOrRig.getFineOpsRig === "function"
    || sceneOrRig.arms instanceof Map;
  if (!isSceneLike) {
    return {
      deviceId: String(options.deviceId || "default"),
      isScene: false,
      rig: sceneOrRig,
      playerOptions: {},
    };
  }

  let resolved;
  if (typeof sceneOrRig.getFineOpsRig === "function") {
    resolved = sceneOrRig.getFineOpsRig(options.deviceId ?? null, options) || {};
  } else {
    let deviceId = options.deviceId ?? null;
    if (!deviceId && options.armAsset && sceneOrRig.layout?.devices) {
      for (const [id, device] of Object.entries(sceneOrRig.layout.devices)) {
        if (device?.asset === options.armAsset && sceneOrRig.arms.has(id)) {
          deviceId = id;
          break;
        }
      }
    }
    if (!deviceId && sceneOrRig.arms.size > 0) {
      deviceId = sceneOrRig.arms.keys().next().value;
    }
    const arm = deviceId ? sceneOrRig.arms.get(deviceId) || null : null;
    const deviceModel = deviceId ? sceneOrRig.workcellModels?.get(deviceId) || arm?.model || null : null;
    const payloadNode = options.payloadNode ?? sceneOrRig.samplePlate ?? null;
    const findNamed = (name) => (name && sceneOrRig.model?.getObjectByName?.(name))
      || (name && deviceModel?.getObjectByName?.(name))
      || null;
    const portPos = (portId) => {
      if (!portId || !sceneOrRig.layout?.ports?.[portId]) return null;
      if (typeof sceneOrRig.portPosition === "function") {
        return sceneOrRig.portPosition(sceneOrRig.layout.ports[portId]);
      }
      return sceneOrRig.layout.ports[portId].position_m ?? null;
    };
    resolved = {
      deviceId: deviceId || "default",
      arm,
      joints: arm?.joints || null,
      fingers: arm?.fingers || null,
      fingerRestY: arm?.fingerRestY || null,
      tcp: arm?.tcp || null,
      retarget: options.retarget ?? arm?.retarget ?? null,
      model: deviceModel,
      railNode: options.railNode ?? arm?.railNode ?? deviceModel ?? null,
      payloadNode,
      payloadBaseSizeM: options.payloadBaseSizeM ?? payloadNode?.userData?.plateSizeM ?? null,
      lidNode: options.lidNode ?? findNamed(options.lidNodeName || "fine_ops_lid"),
      plateLidNode: options.plateLidNode ?? findNamed(options.plateLidNodeName || "plate_lid"),
      parkLidNode: options.parkLidNode ?? findNamed(options.parkLidNodeName || "lid_park_lid"),
      heldLidNode: options.heldLidNode ?? findNamed(options.heldLidNodeName || "held_lid"),
      plateTopPosition: options.plateTopPosition ?? portPos(options.platePort) ?? null,
      lidParkPosition: options.lidParkPosition ?? portPos(options.lidParkPort || "lid_park") ?? null,
    };
  }

  const cameraRig = typeof sceneOrRig.getCameraRig === "function"
    ? sceneOrRig.getCameraRig()
    : { camera: sceneOrRig.camera ?? null, controls: sceneOrRig.controls ?? null, sceneBounds: null };

  const rig = {
    joints: options.joints ?? resolved.joints ?? null,
    fingers: options.fingers ?? resolved.fingers ?? null,
    fingerRestY: options.fingerRestY ?? resolved.fingerRestY ?? null,
    tcp: options.tcp ?? resolved.tcp ?? null,
    retarget: options.retarget ?? resolved.retarget ?? null,
    railNode: options.railNode ?? resolved.railNode ?? null,
    payloadNode: options.payloadNode ?? resolved.payloadNode ?? null,
    lidNode: options.lidNode ?? resolved.lidNode ?? null,
    plateLidNode: options.plateLidNode ?? resolved.plateLidNode ?? null,
    parkLidNode: options.parkLidNode ?? resolved.parkLidNode ?? null,
    heldLidNode: options.heldLidNode ?? resolved.heldLidNode ?? null,
    camera: options.camera ?? resolved.camera ?? cameraRig?.camera ?? null,
    controls: options.controls ?? resolved.controls ?? cameraRig?.controls ?? null,
    baseM: options.baseM ?? options.base_m ?? resolved.baseM ?? null,
    baseYawRad: options.baseYawRad ?? options.base_yaw_rad ?? resolved.baseYawRad ?? 0,
  };

  const playerOptions = {};
  const payloadBaseSizeM = options.payloadBaseSizeM ?? resolved.payloadBaseSizeM ?? null;
  if (Array.isArray(payloadBaseSizeM) && payloadBaseSizeM.length === 3) {
    playerOptions.payloadBaseSizeM = payloadBaseSizeM;
  }
  const plateTopPosition = options.plateTopPosition ?? resolved.plateTopPosition ?? null;
  if (plateTopPosition) playerOptions.plateTopPosition = plateTopPosition;
  const lidParkPosition = options.lidParkPosition ?? resolved.lidParkPosition ?? null;
  if (lidParkPosition) playerOptions.lidParkPosition = lidParkPosition;
  if (options.sceneBounds === undefined && options.scene_bounds_m === undefined && options.useSceneBounds && cameraRig?.sceneBounds) {
    playerOptions.sceneBounds = cameraRig.sceneBounds;
  }
  if (options.followTcp === undefined && rig.tcp && rig.payloadNode) {
    playerOptions.followTcp = true;
  }

  return {
    deviceId: String(options.deviceId || resolved.deviceId || "default"),
    isScene: true,
    rig,
    playerOptions,
  };
}

function defaultNowMs() {
  if (typeof performance !== "undefined" && typeof performance.now === "function") {
    return performance.now();
  }
  return Date.now();
}

/**
 * Attach a validated schema_version=1 PF400 fine_ops trajectory to a Scene
 * workcell (or standalone rig) with frame scrubbing and animation-loop playback.
 */
export function attachFineOpsReplay(sceneOrRig, trajectory, options = {}) {
  const validated = validateFineOpsTrajectory(trajectory, options);
  const { deviceId, isScene, rig, playerOptions } = resolveSceneFineOpsRig(sceneOrRig, {
    ...options,
    armAsset: validated.arm_asset,
  });
  const player = createFineOpsPlayer(rig, validated, {
    ...playerOptions,
    ...options,
  });

  let playing = false;
  let detached = false;
  let playbackSpeed = assertFiniteNumber(options.speed ?? 1, "options.speed");
  if (playbackSpeed <= 0) {
    throw new RangeError(`options.speed must be > 0, got ${playbackSpeed}`);
  }
  let loopPlayback = Boolean(options.loop);
  let playbackTimeS = player.start_time;
  let startedMs = null;
  let startOffsetS = 0;
  let lastAppliedTimeS = null;

  function notifyScene() {
    if (!isScene || detached) return;
    if (sceneOrRig.lighting?.profile?.dynamicShadows) {
      sceneOrRig.lighting.invalidate?.();
    }
    sceneOrRig.drawSoon?.();
  }

  function seek(t, { keepPlaying = false, nowMs } = {}) {
    const queryT = assertFiniteNumber(t, "t");
    const clamped = Math.max(player.start_time, Math.min(player.end_time, queryT));
    playbackTimeS = clamped;
    lastAppliedTimeS = clamped;
    if (!keepPlaying) {
      playing = false;
      startedMs = null;
    } else if (playing) {
      startedMs = nowMs ?? defaultNowMs();
      startOffsetS = clamped - player.start_time;
    }
    const state = player.seek(clamped);
    notifyScene();
    return state;
  }

  function step(dt) {
    const delta = assertFiniteNumber(dt, "dt");
    return seek(playbackTimeS + delta);
  }

  function play({ restart = false, nowMs, speed, loop } = {}) {
    if (speed !== undefined) {
      const nextSpeed = assertFiniteNumber(speed, "speed");
      if (nextSpeed <= 0) {
        throw new RangeError(`speed must be > 0, got ${nextSpeed}`);
      }
      playbackSpeed = nextSpeed;
    }
    if (loop !== undefined) {
      loopPlayback = Boolean(loop);
    }
    if (restart || playbackTimeS >= player.end_time) {
      playbackTimeS = player.start_time;
    }
    startOffsetS = playbackTimeS - player.start_time;
    startedMs = nowMs ?? defaultNowMs();
    playing = player.duration > 0;
    const state = player.seek(playbackTimeS);
    lastAppliedTimeS = playbackTimeS;
    notifyScene();
    return state;
  }

  function pause() {
    playing = false;
    startedMs = null;
    return player.getState();
  }

  function reset() {
    playing = false;
    startedMs = null;
    startOffsetS = 0;
    playbackTimeS = player.start_time;
    lastAppliedTimeS = player.start_time;
    const state = player.reset();
    notifyScene();
    return state;
  }

  function update(nowMs) {
    if (detached || !playing) return false;
    const clockMs = nowMs ?? defaultNowMs();
    if (startedMs === null) {
      startedMs = clockMs;
    }
    const elapsedS = Math.max(0, (clockMs - startedMs) / 1000) * playbackSpeed;
    let nextT = player.start_time + startOffsetS + elapsedS;
    if (player.duration <= 0) {
      nextT = player.end_time;
      playing = false;
    } else if (nextT >= player.end_time) {
      if (loopPlayback) {
        const wrapped = (startOffsetS + elapsedS) % player.duration;
        nextT = player.start_time + wrapped;
      } else {
        nextT = player.end_time;
        playing = false;
      }
    }
    const changed = lastAppliedTimeS === null || Math.abs(nextT - lastAppliedTimeS) > 1e-9;
    playbackTimeS = nextT;
    if (changed) {
      player.seek(nextT);
      lastAppliedTimeS = nextT;
    }
    return changed || playing;
  }

  function onDetach() {
    detached = true;
    playing = false;
    startedMs = null;
  }

  function detach() {
    if (detached) return;
    onDetach();
    if (isScene && typeof sceneOrRig.clearFineOpsHook === "function") {
      sceneOrRig.clearFineOpsHook(deviceId);
    }
  }

  const controller = {
    device_id: deviceId,
    arm_asset: player.arm_asset,
    arm_variant: player.arm_variant,
    rail_stroke_mm: player.rail_stroke_mm,
    kinematics: player.kinematics,
    start_time: player.start_time,
    end_time: player.end_time,
    duration: player.duration,
    player,
    sample: (t) => player.sample(t),
    applyFrame: (frame) => {
      const state = player.applyFrame(frame);
      notifyScene();
      return state;
    },
    seek,
    step,
    play,
    pause,
    reset,
    update,
    getState: () => player.getState(),
    setCameraView: (view, viewOptions = {}) => {
      const pose = player.setCameraView(view, viewOptions);
      notifyScene();
      return pose;
    },
    getCameraView: () => player.getCameraView(),
    getCameraPose: () => player.getCameraPose(),
    getPlaybackTime: () => playbackTimeS,
    isPlaying: () => playing,
    isDetached: () => detached,
    getSummary: () => summarizeFineOpsTrajectory(validated),
    onDetach,
    detach,
    dispose: detach,
  };

  if (options.applyInitial !== false) {
    const initT = options.initialTime !== undefined ? options.initialTime : player.start_time;
    seek(initT);
  }
  if (options.autoplay === true) {
    play({ nowMs: options.nowMs, speed: playbackSpeed, loop: loopPlayback });
  }
  if (isScene && typeof sceneOrRig.setFineOpsHook === "function") {
    sceneOrRig.setFineOpsHook(controller, { deviceId });
  }

  return controller;
}
