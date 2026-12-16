// Explicit unified-world panel client controller (live /api/world/state and offline prefix replay).
// Kept pure (no three/DOM/WebGL imports; imports only ./world_stage.js) so panel.js, replay.js,
// and offline Node verification share one validation, discrimination, and state-transition contract.

import {
  FORBIDDEN_STAGE_LEAK_KEYS,
  GRIDION_FORBIDDEN_KEYS,
  GRIDION_MONITOR_ASSET_ID,
  GRIDION_MONITOR_HANDOFF_MODE,
  GRIDION_MONITOR_SLOT_IDS,
  GRIDION_MONITOR_STATE,
  HPLC1260_CUSTODY_ASSET_ID,
  HPLC1260_CUSTODY_HANDOFF_MODE,
  HPLC1260_CUSTODY_MODEL_URL,
  HPLC1260_CUSTODY_STATE,
  HPLC1260_FORBIDDEN_KEYS,
  HPLC1260_PREVIEW_LABWARE_NODE,
  HPLC1260_SLOT_COUNT,
  MYA4_BENCH_VISUAL_POLICY,
  MYA4_CUSTODY_ASSET_ID,
  MYA4_CUSTODY_HANDOFF_MODE,
  MYA4_CUSTODY_MODEL_URL,
  MYA4_CUSTODY_STATE,
  MYA4_FORBIDDEN_KEYS,
  MYA4_HIDDEN_SHOWCASE_NODES,
  MYA4_PREVIEW_LABWARE_NODE,
  MYA4_SLOT_COUNT,
  MYA4_SLOT_IDS,
  UNCONFIRMED_STATE_KEYS,
  WorldStageRenderError,
  hasWorldStageProjection,
  validateGridionMonitorLayout,
  validateGridionStageAgreement,
  validateHplcCustodyLayout,
  validateHplcStageAgreement,
  validateMya4CustodyLayout,
  validateMya4StageAgreement,
  validateWorldStageProjection,
} from "./world_stage.js";

export const WORLD_PANEL_STATE_SCHEMA_VERSION = 1;

export const WORLD_PANEL_ENVELOPE_ALLOWED_KEYS = Object.freeze([
  "schema_version",
  "world_key",
  "world_id",
  "layout_id",
  "layout",
  "state",
  "world_stage",
]);

export const WORLD_PANEL_STATE_ALLOWED_KEYS = Object.freeze([
  "schema_version",
  "world_id",
  "layout_id",
  "time_s",
  "readers",
  "devices",
  "world_stage",
]);

export const WORLD_REPLAY_ALLOWED_TOP_KEYS = Object.freeze([
  "schema_version",
  "layout_id",
  "layout",
  "initial_scene",
  "steps",
  "world_id",
  "world_key",
  "title",
]);

export const WORLD_REPLAY_STEP_ALLOWED_KEYS = Object.freeze([
  "index",
  "step_id",
  "label",
  "time_s",
  "scene",
  "world_stage",
]);

// Whitelisted public mechanical access flags synchronized with world_panel_routes.py.
export const WORLD_PANEL_ALLOWED_ACCESS_FIELDS = new Set([
  "arm_open",
  "cell_lid_open",
  "compartment_open",
  "cover_open",
  "deck_cover_open",
  "door_open",
  "draft_shield_open",
  "drawer_open",
  "enclosure_open",
  "front_door_open",
  "gate_open",
  "head_door_open",
  "hood_open",
  "lid_open",
  "plate_carrier_open",
  "plate_door_open",
  "shield_open",
  "transfer_gate_open",
  "tray_open",
]);

export const LEGACY_DEMO_TOP_KEYS = new Set([
  "events",
  "jobs",
  "done",
  "wavelengths_nm",
  "assets",
  "reader_asset",
  "protein_asset",
  "workflow_id",
]);

export const LEGACY_REPLAY_TOP_KEYS = new Set([
  "record",
  "task",
  "hidden",
  "plates",
  "initial",
  "reads",
  "lanes",
  "trace",
  "fidelity",
]);

// Forbidden hidden, truth, unconfirmed, or host-blocking leakage keys in unified-world payloads.
export const FORBIDDEN_CLIENT_HIDDEN_KEYS = new Set([
  ...FORBIDDEN_STAGE_LEAK_KEYS,
  ...GRIDION_FORBIDDEN_KEYS,
  ...HPLC1260_FORBIDDEN_KEYS,
  ...MYA4_FORBIDDEN_KEYS,
  ...UNCONFIRMED_STATE_KEYS,
  "hidden",
  "ground_truth",
  "analysis_truth",
  "lineage_truth",
  "internal_state",
  "secret",
  "secret_seed",
  "stray_light",
  "well_offsets_od",
  "plate_lot_od",
  "plate_lot_rfu",
  "exact_chamber",
  "physical_positions",
  "unconfirmed_slots",
  "armed_unconfirmed_slots",
  "block_reason",
  "blocked_by",
  "host_occupant",
  "gain",
]);

// Layout-level hidden/truth key scan (excludes benign public device spec fields such as parameters.wells).
export const FORBIDDEN_LAYOUT_HIDDEN_KEYS = new Set([
  ...GRIDION_FORBIDDEN_KEYS,
  ...HPLC1260_FORBIDDEN_KEYS,
  ...MYA4_FORBIDDEN_KEYS,
  "truth",
  "hidden",
  "hidden_meta",
  "hidden_state",
  "ground_truth",
  "analysis_truth",
  "lineage_truth",
  "internal_state",
  "secret",
  "secret_seed",
  "temperature_offset_c",
  "true_volume_ul",
  "true_concentration_mg_l",
  "actual_stock_ul",
  "actual_stock_volumes",
  "fault_on_read",
  "block_reason",
  "blocked_by",
  "host_occupant",
]);

const ENVELOPE_ALLOWED_SET = new Set(WORLD_PANEL_ENVELOPE_ALLOWED_KEYS);
const STATE_ALLOWED_SET = new Set(WORLD_PANEL_STATE_ALLOWED_KEYS);
const REPLAY_TOP_ALLOWED_SET = new Set(WORLD_REPLAY_ALLOWED_TOP_KEYS);
const REPLAY_STEP_ALLOWED_SET = new Set(WORLD_REPLAY_STEP_ALLOWED_KEYS);

const ACCESS_LABELS = {
  arm_open: "机械臂门",
  cell_lid_open: "检测舱盖",
  compartment_open: "舱门",
  cover_open: "上盖",
  deck_cover_open: "台面盖",
  door_open: "箱门",
  draft_shield_open: "防风罩",
  drawer_open: "抽屉",
  enclosure_open: "外罩",
  front_door_open: "前门",
  gate_open: "交接门",
  head_door_open: "机头门",
  hood_open: "防护罩",
  lid_open: "盖板",
  plate_carrier_open: "板托架",
  plate_door_open: "板门",
  shield_open: "护罩",
  transfer_gate_open: "转运门",
  tray_open: "托盘",
};

const FORMAT_LABELS = {
  microplate_96: "96 孔板",
  stability_vial: "稳定性空瓶",
  vial_2ml: "2 mL 进样空瓶",
  mya_vessel_10ml: "10 mL Mya 4 反应空管",
};

export class WorldPanelControllerError extends Error {
  constructor(errorId, message, details = {}) {
    super(`${errorId}: ${message}`);
    this.name = "WorldPanelControllerError";
    this.errorId = errorId;
    this.details = details;
  }
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requireNonEmptyString(value, field, errorId = "InvalidWorldEnvelope") {
  if (typeof value !== "string" || value.length === 0 || value !== value.trim()) {
    throw new WorldPanelControllerError(
      errorId,
      `${field} must be a non-empty string without surrounding whitespace`,
      { field },
    );
  }
  return value;
}

function requireOptionalNonEmptyString(value, field, errorId = "InvalidWorldEnvelope") {
  if (value === undefined || value === null) return null;
  return requireNonEmptyString(value, field, errorId);
}

function canonicalSort(value) {
  if (Array.isArray(value)) return value.map(canonicalSort);
  if (!isPlainObject(value)) return value;
  const out = {};
  for (const key of Object.keys(value).sort()) {
    out[key] = canonicalSort(value[key]);
  }
  return out;
}

export function canonicalJson(value) {
  return JSON.stringify(canonicalSort(value));
}

function scanForbiddenKeys(value, forbiddenSet, path) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      scanForbiddenKeys(value[i], forbiddenSet, `${path}[${i}]`);
    }
    return;
  }
  if (!isPlainObject(value)) return;
  for (const [key, nested] of Object.entries(value)) {
    if (forbiddenSet.has(key)) {
      throw new WorldPanelControllerError(
        "ForbiddenHiddenKey",
        `forbidden non-public key ${JSON.stringify(key)} at ${path}`,
        { path, key },
      );
    }
    scanForbiddenKeys(nested, forbiddenSet, `${path}.${key}`);
  }
}

function assertAllowedKeys(obj, allowedSet, context, errorId, forbiddenSet = FORBIDDEN_CLIENT_HIDDEN_KEYS) {
  for (const key of Object.keys(obj)) {
    if (forbiddenSet.has(key)) {
      throw new WorldPanelControllerError(
        "ForbiddenHiddenKey",
        `${context} contains forbidden non-public key ${JSON.stringify(key)}`,
        { context, key },
      );
    }
    if (!allowedSet.has(key)) {
      throw new WorldPanelControllerError(
        errorId,
        `${context} contains unsupported key ${JSON.stringify(key)}`,
        { context, key },
      );
    }
  }
}

function rethrowGridionValidationError(error, defaultErrorId) {
  if (error instanceof WorldPanelControllerError) throw error;
  if (error instanceof WorldStageRenderError) {
    const mappedId = error.errorId === "ForbiddenStageKey"
      ? "ForbiddenHiddenKey"
      : (
        error.errorId === "DuplicateInternalMesh"
        || error.errorId === "DuplicateMeshOwner"
        || error.errorId === "UnmeasuredSlotMapping"
        || error.errorId === "InvalidPortTransform"
        || error.errorId === "InvalidStageSchema"
        || error.errorId === "CarrierFormatMismatch"
        || error.errorId === "MissingCarrierAsset"
        || error.errorId === "ModelNodeNotFound"
      )
        ? error.errorId
        : defaultErrorId;
    throw new WorldPanelControllerError(mappedId, error.message, error.details);
  }
  throw error;
}

function validatePublicLayout(layout, context) {
  if (layout === undefined || layout === null) return null;
  if (!isPlainObject(layout)) {
    throw new WorldPanelControllerError("InvalidWorldLayout", `${context} must be an object or null`);
  }
  scanForbiddenKeys(layout, FORBIDDEN_LAYOUT_HIDDEN_KEYS, context);
  if (!isPlainObject(layout.devices) || !isPlainObject(layout.ports)) {
    throw new WorldPanelControllerError(
      "InvalidWorldLayout",
      `${context} must define devices and ports objects`,
    );
  }
  try {
    validateGridionMonitorLayout(layout, context);
    validateHplcCustodyLayout(layout, context);
    validateMya4CustodyLayout(layout, context);
  } catch (error) {
    rethrowGridionValidationError(error, "InvalidWorldLayout");
  }
  return layout;
}

function validateMya4SceneAgreement(sceneState, layout, context, defaultErrorId = "InvalidWorldEnvelope") {
  if (!isPlainObject(layout?.devices)) return [];
  let mya4Ids;
  try {
    mya4Ids = validateMya4StageAgreement(sceneState.world_stage, layout);
  } catch (error) {
    rethrowGridionValidationError(error, defaultErrorId);
  }
  if (!mya4Ids.length) return [];
  for (const devId of mya4Ids) {
    if (Object.prototype.hasOwnProperty.call(sceneState.readers || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.readers cannot include read-only Mya 4 custody device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(sceneState.devices || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.devices cannot expose shield, LED, or action controls for custody-only Mya 4 ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  return mya4Ids;
}

function validateHplcSceneAgreement(sceneState, layout, context, defaultErrorId = "InvalidWorldEnvelope") {
  if (!isPlainObject(layout?.devices)) return [];
  let hplcIds;
  try {
    hplcIds = validateHplcStageAgreement(sceneState.world_stage, layout);
  } catch (error) {
    rethrowGridionValidationError(error, defaultErrorId);
  }
  if (!hplcIds.length) return [];
  for (const devId of hplcIds) {
    if (Object.prototype.hasOwnProperty.call(sceneState.readers || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.readers cannot include read-only HPLC custody device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(sceneState.devices || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.devices cannot expose door or action controls for custody-only HPLC ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  return hplcIds;
}

function validateGridionSceneAgreement(sceneState, layout, context, defaultErrorId = "InvalidWorldEnvelope") {
  if (!isPlainObject(layout?.devices)) return [];
  let gridionIds;
  try {
    gridionIds = validateGridionStageAgreement(sceneState.world_stage, layout);
  } catch (error) {
    rethrowGridionValidationError(error, defaultErrorId);
  }
  if (!gridionIds.length) return [];
  for (const devId of gridionIds) {
    if (Object.prototype.hasOwnProperty.call(sceneState.readers || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.readers cannot include read-only GridION monitor ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(sceneState.devices || {}, devId)) {
      throw new WorldPanelControllerError(
        defaultErrorId,
        `${context}.devices cannot expose access/lamp controls for read-only GridION monitor ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  return gridionIds;
}

function validatePublicReaders(readers, context) {
  if (!isPlainObject(readers)) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context} must be an object`);
  }
  for (const [deviceId, entry] of Object.entries(readers)) {
    requireNonEmptyString(deviceId, `${context} device key`);
    if (!isPlainObject(entry)) {
      throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}[${deviceId}] must be an object`);
    }
    assertAllowedKeys(entry, new Set(["state", "tray_open"]), `${context}[${deviceId}]`, "InvalidWorldEnvelope");
    if (entry.state !== undefined && typeof entry.state !== "string") {
      throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}[${deviceId}].state must be a string`);
    }
    if (entry.tray_open !== undefined && typeof entry.tray_open !== "boolean") {
      throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}[${deviceId}].tray_open must be a boolean`);
    }
  }
}

function validatePublicDevices(devices, context) {
  if (!isPlainObject(devices)) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context} must be an object`);
  }
  for (const [deviceId, entry] of Object.entries(devices)) {
    requireNonEmptyString(deviceId, `${context} device key`);
    if (!isPlainObject(entry)) {
      throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}[${deviceId}] must be an object`);
    }
    assertAllowedKeys(entry, new Set(["public_state"]), `${context}[${deviceId}]`, "InvalidWorldEnvelope");
    if (entry.public_state !== undefined) {
      if (!isPlainObject(entry.public_state)) {
        throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}[${deviceId}].public_state must be an object`);
      }
      assertAllowedKeys(
        entry.public_state,
        WORLD_PANEL_ALLOWED_ACCESS_FIELDS,
        `${context}[${deviceId}].public_state`,
        "InvalidWorldEnvelope",
      );
      for (const [flag, val] of Object.entries(entry.public_state)) {
        if (typeof val !== "boolean") {
          throw new WorldPanelControllerError(
            "InvalidWorldEnvelope",
            `${context}[${deviceId}].public_state.${flag} must be a boolean`,
          );
        }
      }
    }
  }
}

export function validateWorldSceneState(sceneState, { layoutInternalMeshes = null, context = "state" } = {}) {
  if (!isPlainObject(sceneState)) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context} must be a plain object`);
  }
  scanForbiddenKeys(sceneState, FORBIDDEN_CLIENT_HIDDEN_KEYS, context);
  assertAllowedKeys(sceneState, STATE_ALLOWED_SET, context, "InvalidWorldEnvelope");

  if (sceneState.schema_version !== WORLD_PANEL_STATE_SCHEMA_VERSION) {
    throw new WorldPanelControllerError(
      "InvalidWorldEnvelope",
      `${context}.schema_version must be ${WORLD_PANEL_STATE_SCHEMA_VERSION}`,
      { schema_version: sceneState.schema_version },
    );
  }
  const worldId = requireOptionalNonEmptyString(sceneState.world_id, `${context}.world_id`);
  const layoutId = requireOptionalNonEmptyString(sceneState.layout_id, `${context}.layout_id`);
  if (sceneState.time_s !== null && (typeof sceneState.time_s !== "number" || !Number.isFinite(sceneState.time_s))) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", `${context}.time_s must be a finite number or null`);
  }
  validatePublicReaders(sceneState.readers, `${context}.readers`);
  validatePublicDevices(sceneState.devices, `${context}.devices`);
  validateWorldStageProjection(sceneState.world_stage, { layoutInternalMeshes });

  return {
    schema_version: WORLD_PANEL_STATE_SCHEMA_VERSION,
    world_id: worldId,
    layout_id: layoutId,
    time_s: sceneState.time_s,
    readers: sceneState.readers,
    devices: sceneState.devices,
    world_stage: sceneState.world_stage,
  };
}

export function validateWorldLiveEnvelope(envelope) {
  if (!isPlainObject(envelope)) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", "world panel response must be a JSON object");
  }
  const topKeys = Object.keys(envelope);
  const legacyHit = topKeys.find((key) => LEGACY_DEMO_TOP_KEYS.has(key) || LEGACY_REPLAY_TOP_KEYS.has(key));
  if (legacyHit) {
    throw new WorldPanelControllerError(
      "MixedPayloadSchema",
      `unified-world live envelope cannot include legacy key ${JSON.stringify(legacyHit)}`,
      { key: legacyHit },
    );
  }
  assertAllowedKeys(envelope, ENVELOPE_ALLOWED_SET, "world_envelope", "InvalidWorldEnvelope");
  if (envelope.schema_version !== WORLD_PANEL_STATE_SCHEMA_VERSION) {
    throw new WorldPanelControllerError(
      "InvalidWorldEnvelope",
      `world_envelope.schema_version must be ${WORLD_PANEL_STATE_SCHEMA_VERSION}`,
      { schema_version: envelope.schema_version },
    );
  }
  const worldKey = requireOptionalNonEmptyString(envelope.world_key, "world_envelope.world_key");
  const worldId = requireOptionalNonEmptyString(envelope.world_id, "world_envelope.world_id");
  const layoutId = requireOptionalNonEmptyString(envelope.layout_id, "world_envelope.layout_id");
  const layout = validatePublicLayout(envelope.layout, "world_envelope.layout");
  const layoutInternalMeshes = layout?.device_internal_meshes || null;

  const state = validateWorldSceneState(envelope.state, { layoutInternalMeshes, context: "world_envelope.state" });
  validateWorldStageProjection(envelope.world_stage, { layoutInternalMeshes });
  validateGridionSceneAgreement(state, layout, "world_envelope.state", "InvalidWorldEnvelope");
  validateHplcSceneAgreement(state, layout, "world_envelope.state", "InvalidWorldEnvelope");
  validateMya4SceneAgreement(state, layout, "world_envelope.state", "InvalidWorldEnvelope");

  if (canonicalJson(envelope.world_stage) !== canonicalJson(state.world_stage)) {
    throw new WorldPanelControllerError(
      "InvalidWorldEnvelope",
      "world_envelope.world_stage disagrees with world_envelope.state.world_stage",
    );
  }
  if (worldId !== state.world_id) {
    throw new WorldPanelControllerError(
      "InvalidWorldEnvelope",
      "world_envelope.world_id disagrees with world_envelope.state.world_id",
    );
  }
  if (layoutId !== state.layout_id) {
    throw new WorldPanelControllerError(
      "InvalidWorldEnvelope",
      "world_envelope.layout_id disagrees with world_envelope.state.layout_id",
    );
  }
  return {
    schema_version: WORLD_PANEL_STATE_SCHEMA_VERSION,
    world_key: worldKey,
    world_id: worldId,
    layout_id: layoutId,
    layout,
    state,
    world_stage: state.world_stage,
  };
}

export function classifyLivePayload(payload) {
  if (!isPlainObject(payload)) {
    throw new WorldPanelControllerError("InvalidWorldEnvelope", "payload must be an object");
  }
  const keys = Object.keys(payload);
  const hasWorldMarker = payload.schema_version === WORLD_PANEL_STATE_SCHEMA_VERSION
    || Object.prototype.hasOwnProperty.call(payload, "world_stage")
    || Object.prototype.hasOwnProperty.call(payload, "world_key")
    || hasWorldStageProjection(payload.state);
  const hasLegacyMarker = keys.some((key) => LEGACY_DEMO_TOP_KEYS.has(key) || LEGACY_REPLAY_TOP_KEYS.has(key));
  if (hasWorldMarker && hasLegacyMarker) {
    throw new WorldPanelControllerError(
      "MixedPayloadSchema",
      "payload mixes unified-world envelope markers with legacy demo or replay keys",
    );
  }
  if (hasWorldMarker) {
    validateWorldLiveEnvelope(payload);
    return "world_envelope";
  }
  if (hasLegacyMarker && isPlainObject(payload.state)) {
    return "legacy_demo";
  }
  throw new WorldPanelControllerError(
    "InvalidWorldEnvelope",
    "payload matches neither unified-world live envelope nor legacy demo structure",
  );
}

export function validateWorldReplayPayload(payload) {
  if (!isPlainObject(payload)) {
    throw new WorldPanelControllerError("InvalidWorldReplayPayload", "world replay payload must be a JSON object");
  }
  const topKeys = Object.keys(payload);
  const legacyHit = topKeys.find((key) => LEGACY_REPLAY_TOP_KEYS.has(key) || LEGACY_DEMO_TOP_KEYS.has(key));
  if (legacyHit) {
    throw new WorldPanelControllerError(
      "MixedPayloadSchema",
      `unified-world replay payload cannot include legacy key ${JSON.stringify(legacyHit)}`,
      { key: legacyHit },
    );
  }
  assertAllowedKeys(payload, REPLAY_TOP_ALLOWED_SET, "world_replay", "InvalidWorldReplayPayload");
  if (payload.schema_version !== WORLD_PANEL_STATE_SCHEMA_VERSION) {
    throw new WorldPanelControllerError(
      "InvalidWorldReplayPayload",
      `world_replay.schema_version must be ${WORLD_PANEL_STATE_SCHEMA_VERSION}`,
      { schema_version: payload.schema_version },
    );
  }
  if (!Array.isArray(payload.steps)) {
    throw new WorldPanelControllerError("InvalidWorldReplayPayload", "world_replay.steps must be an array");
  }
  const layoutId = requireOptionalNonEmptyString(payload.layout_id, "world_replay.layout_id", "InvalidWorldReplayPayload");
  const worldId = requireOptionalNonEmptyString(payload.world_id, "world_replay.world_id", "InvalidWorldReplayPayload");
  const worldKey = requireOptionalNonEmptyString(payload.world_key, "world_replay.world_key", "InvalidWorldReplayPayload");
  const title = requireOptionalNonEmptyString(payload.title, "world_replay.title", "InvalidWorldReplayPayload");
  const layout = validatePublicLayout(payload.layout, "world_replay.layout");
  const layoutInternalMeshes = layout?.device_internal_meshes || null;

  const validatedSteps = [];
  for (let i = 0; i < payload.steps.length; i += 1) {
    const rawStep = payload.steps[i];
    if (!isPlainObject(rawStep)) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        `world_replay.steps[${i}] must be an object`,
        { index: i },
      );
    }
    scanForbiddenKeys(rawStep, FORBIDDEN_CLIENT_HIDDEN_KEYS, `world_replay.steps[${i}]`);
    assertAllowedKeys(rawStep, REPLAY_STEP_ALLOWED_SET, `world_replay.steps[${i}]`, "InvalidWorldReplayPayload");
    if (rawStep.index !== i) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        `world_replay.steps[${i}].index must equal ${i}, got ${JSON.stringify(rawStep.index)}`,
        { index: i, declared: rawStep.index },
      );
    }
    const stepId = requireOptionalNonEmptyString(rawStep.step_id, `world_replay.steps[${i}].step_id`, "InvalidWorldReplayPayload");
    const label = requireOptionalNonEmptyString(rawStep.label, `world_replay.steps[${i}].label`, "InvalidWorldReplayPayload");
    const scene = validateWorldSceneState(rawStep.scene, {
      layoutInternalMeshes,
      context: `world_replay.steps[${i}].scene`,
    });
    validateWorldStageProjection(rawStep.world_stage, { layoutInternalMeshes });
    validateGridionSceneAgreement(scene, layout, `world_replay.steps[${i}].scene`, "InvalidWorldReplayPayload");
    validateHplcSceneAgreement(scene, layout, `world_replay.steps[${i}].scene`, "InvalidWorldReplayPayload");
    validateMya4SceneAgreement(scene, layout, `world_replay.steps[${i}].scene`, "InvalidWorldReplayPayload");
    if (canonicalJson(rawStep.world_stage) !== canonicalJson(scene.world_stage)) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        `world_replay.steps[${i}].world_stage disagrees with scene.world_stage`,
        { index: i },
      );
    }
    if (rawStep.time_s !== scene.time_s) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        `world_replay.steps[${i}].time_s disagrees with scene.time_s`,
        { index: i },
      );
    }
    validatedSteps.push({
      index: i,
      step_id: stepId,
      label,
      time_s: scene.time_s,
      scene,
      world_stage: scene.world_stage,
    });
  }

  let initialScene = null;
  if (validatedSteps.length === 0) {
    if (payload.initial_scene !== null && payload.initial_scene !== undefined) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        "empty world replay prefix must have initial_scene=null",
      );
    }
  } else {
    initialScene = validateWorldSceneState(payload.initial_scene, {
      layoutInternalMeshes,
      context: "world_replay.initial_scene",
    });
    if (canonicalJson(initialScene) !== canonicalJson(validatedSteps[0].scene)) {
      throw new WorldPanelControllerError(
        "InvalidWorldReplayPayload",
        "world_replay.initial_scene must match steps[0].scene",
      );
    }
  }

  return {
    schema_version: WORLD_PANEL_STATE_SCHEMA_VERSION,
    layout_id: layoutId,
    world_id: worldId || validatedSteps[0]?.scene?.world_id || null,
    world_key: worldKey,
    title,
    layout,
    initial_scene: initialScene,
    steps: validatedSteps,
  };
}

export function classifyReplayPayload(payload) {
  if (!isPlainObject(payload)) {
    throw new WorldPanelControllerError("InvalidWorldReplayPayload", "replay payload must be an object");
  }
  const keys = Object.keys(payload);
  const hasLegacyKeys = keys.some((key) => LEGACY_REPLAY_TOP_KEYS.has(key));
  const hasWorldMarker = payload.schema_version === WORLD_PANEL_STATE_SCHEMA_VERSION
    || hasWorldStageProjection(payload.initial_scene)
    || (Array.isArray(payload.steps) && payload.steps.some((step) => isPlainObject(step)
      && (Object.prototype.hasOwnProperty.call(step, "world_stage") || hasWorldStageProjection(step.scene))));

  if (hasWorldMarker && hasLegacyKeys) {
    throw new WorldPanelControllerError(
      "MixedPayloadSchema",
      "replay payload mixes unified-world prefix schema with legacy benchmark record keys",
    );
  }
  if (hasWorldMarker) {
    validateWorldReplayPayload(payload);
    return "world_prefix";
  }
  if (
    isPlainObject(payload.record)
    && isPlainObject(payload.task)
    && isPlainObject(payload.initial)
    && isPlainObject(payload.trace)
    && isPlainObject(payload.fidelity)
    && Array.isArray(payload.steps)
  ) {
    return "legacy_replay";
  }
  throw new WorldPanelControllerError(
    "InvalidWorldReplayPayload",
    "replay payload matches neither unified-world prefix nor legacy benchmark replay structure",
  );
}

export function isWorldReplayPayload(payload) {
  try {
    return classifyReplayPayload(payload) === "world_prefix";
  } catch {
    return false;
  }
}

export function validateWorldKey(worldKey) {
  const key = requireNonEmptyString(worldKey, "world_key", "InvalidWorldKey");
  if (key.includes("/") || key.includes("\\") || key.includes("..") || /[\u0000-\u001f]/.test(key)) {
    throw new WorldPanelControllerError(
      "InvalidWorldKey",
      `world_key ${JSON.stringify(key)} contains forbidden path characters`,
      { world_key: key },
    );
  }
  return key;
}

export function buildWorldStateUrl(worldKey = null) {
  if (worldKey === null || worldKey === undefined || worldKey === "") {
    return "/api/world/state";
  }
  const key = validateWorldKey(worldKey);
  return `/api/world/state?world=${encodeURIComponent(key)}`;
}

export function buildWorldSelectPayload(worldKey) {
  return { world: validateWorldKey(worldKey) };
}

export function validateSameOriginWorldReplayUrl(rawUrl) {
  const url = requireNonEmptyString(rawUrl, "world_url", "InvalidWorldReplayUrl");
  if (!url.startsWith("/") || url.startsWith("//") || url.includes("\\") || /[\u0000-\u001f]/.test(url)) {
    throw new WorldPanelControllerError(
      "InvalidWorldReplayUrl",
      "world_url must be a clean same-origin path starting with '/'",
      { world_url: url },
    );
  }
  const pathPart = url.split("?", 1)[0].split("#", 1)[0];
  if (pathPart.split("/").some((segment) => segment === "..")) {
    throw new WorldPanelControllerError(
      "InvalidWorldReplayUrl",
      "world_url must not contain '..' path segments",
      { world_url: url },
    );
  }
  return url;
}

export function parseWorldRunKey(rawKey) {
  const key = requireNonEmptyString(rawKey, "world_run", "InvalidWorldReplayUrl");
  const cut = key.lastIndexOf("#");
  if (cut <= 0 || cut >= key.length - 1) {
    throw new WorldPanelControllerError(
      "InvalidWorldReplayUrl",
      "world_run must follow '<file>#<index>' format",
      { world_run: key },
    );
  }
  const file = key.slice(0, cut);
  const indexRaw = key.slice(cut + 1);
  if (!/^\d+$/.test(indexRaw) || file.includes("..") || file.startsWith("/") || file.includes("\\")) {
    throw new WorldPanelControllerError(
      "InvalidWorldReplayUrl",
      "world_run contains an invalid file path or step index",
      { world_run: key },
    );
  }
  return {
    key,
    file,
    index: Number(indexRaw),
    url: `/api/replay/run?file=${encodeURIComponent(file)}&index=${encodeURIComponent(indexRaw)}`,
  };
}

export function prepareWorldLayoutForScene(layout, catalogue = null) {
  const validated = validatePublicLayout(layout, "layout");
  if (!validated) return null;
  const copy = JSON.parse(JSON.stringify(validated));
  const byId = new Map((Array.isArray(catalogue) ? catalogue : []).map((item) => [item.id, item]));
  for (const [deviceId, spec] of Object.entries(copy.devices)) {
    if (!isPlainObject(spec)) {
      throw new WorldPanelControllerError("InvalidWorldLayout", `layout.devices[${deviceId}] must be an object`);
    }
    if (!isPlainObject(spec.view)) {
      const cat = typeof spec.asset === "string" ? byId.get(spec.asset) : null;
      if (spec.asset === HPLC1260_CUSTODY_ASSET_ID) {
        const baseView = cat && isPlainObject(cat.view) ? cat.view : {};
        spec.view = {
          model: HPLC1260_CUSTODY_MODEL_URL,
          up_axis: "Y",
          preview_labware_node: HPLC1260_PREVIEW_LABWARE_NODE,
          ...(typeof baseView.catalog_id === "string" && baseView.catalog_id.trim() ? { catalog_id: baseView.catalog_id.trim() } : {}),
          ...(typeof baseView.display_name === "string" && baseView.display_name.trim() ? { display_name: baseView.display_name.trim() } : {}),
          ...(typeof baseView.source_url === "string" && baseView.source_url.trim() ? { source_url: baseView.source_url.trim() } : {}),
        };
      } else if (spec.asset === MYA4_CUSTODY_ASSET_ID) {
        const baseView = cat && isPlainObject(cat.view) ? cat.view : {};
        spec.view = {
          model: MYA4_CUSTODY_MODEL_URL,
          up_axis: "Y",
          preview_labware_node: MYA4_PREVIEW_LABWARE_NODE,
          ...(typeof baseView.catalog_id === "string" && baseView.catalog_id.trim() ? { catalog_id: baseView.catalog_id.trim() } : {}),
          ...(typeof baseView.display_name === "string" && baseView.display_name.trim() ? { display_name: baseView.display_name.trim() } : {}),
          ...(typeof baseView.source_url === "string" && baseView.source_url.trim() ? { source_url: baseView.source_url.trim() } : {}),
        };
      } else {
        spec.view = cat && isPlainObject(cat.view) ? JSON.parse(JSON.stringify(cat.view)) : {};
      }
    }
  }
  try {
    validateGridionMonitorLayout(copy, "layout");
    validateHplcCustodyLayout(copy, "layout");
    validateMya4CustodyLayout(copy, "layout");
  } catch (error) {
    rethrowGridionValidationError(error, "InvalidWorldLayout");
  }
  return copy;
}

export function layoutNeedsCatalogueHydration(layout) {
  if (!isPlainObject(layout) || !isPlainObject(layout.devices)) return false;
  return Object.values(layout.devices).some((spec) => isPlainObject(spec) && !isPlainObject(spec.view));
}

export const PUBLIC_ERROR_MESSAGES = Object.freeze({
  ForbiddenHiddenKey: "已拒绝包含隐藏量或非公开字段的快照（ForbiddenHiddenKey），舞台已清理。",
  ForbiddenSnapshotKey: "已拒绝包含隐藏量或非公开字段的快照（ForbiddenSnapshotKey），舞台已清理。",
  MixedPayloadSchema: "数据混入了统一世界 envelope 与旧记录字段（MixedPayloadSchema），已拒绝加载。",
  UnconfirmedCarrierState: "快照包含未确认槽位或载具状态不一致（UnconfirmedCarrierState），已拒绝渲染。",
  DuplicateMeshOwner: "快照存在重复载具或重复网格归属（DuplicateMeshOwner），已拒绝渲染。",
  DuplicateCarrier: "快照存在重复载具占用（DuplicateCarrier），已拒绝渲染。",
  DuplicateInternalMesh: "快照与设备常驻内部网格冲突（DuplicateInternalMesh），已拒绝渲染。",
  UnmappedSlot: "快照包含未映射槽位且服务端要求严格报错（UnmappedSlot），已停止显示载具。",
  InvalidSnapshot: "统一世界公开快照内容无效（InvalidSnapshot），已清理舞台。",
  SnapshotUnavailable: "统一世界公开快照暂不可用（SnapshotUnavailable），已清理舞台。",
  MissingSnapshot: "统一世界缺少已提交的公开快照（MissingSnapshot），已清理舞台。",
  MissingBinding: "统一世界缺少显式舞台绑定（MissingBinding），已清理舞台。",
  InvalidPortSpec: "统一世界端口绑定定义不合法（InvalidPortSpec），已清理舞台。",
  InvalidPortTransform: "统一世界端口坐标变换不合法（InvalidPortTransform），已清理舞台。",
  MissingWorldLayout: "统一世界响应缺少有效布局定义（MissingWorldLayout），无法挂载 3D 舞台。",
  InvalidWorldLayout: "统一世界布局定义不合法（InvalidWorldLayout），无法挂载 3D 舞台。",
  InvalidWorldReplayUrl: "统一世界回放入口参数不合法（InvalidWorldReplayUrl），已拒绝请求。",
  InvalidWorldKey: "统一世界标识参数不合法（InvalidWorldKey），已拒绝请求。",
  InvalidWorldEnvelope: "统一世界实时快照 envelope 校验未通过（InvalidWorldEnvelope），已清理舞台。",
  InvalidWorldReplayPayload: "统一世界回放前缀校验未通过（InvalidWorldReplayPayload），已清理舞台。",
  InvalidStageSchema: "统一世界舞台投影结构校验未通过（InvalidStageSchema），已清理舞台。",
  DeviceMismatch: "统一世界设备声明与受管会话不一致（DeviceMismatch），已清理舞台。",
  UnsupportedLayout: "统一世界布局或设备模式未启用或不受支持（UnsupportedLayout），已拒绝挂载。",
  UnmeasuredSlotMapping: "统一世界布局尝试映射未测量逻辑槽位（UnmeasuredSlotMapping），已拒绝挂载。",
  SessionIdentityMismatch: "统一世界公开快照会话身份发生变更（SessionIdentityMismatch），已停止渲染。",
  IncompatibleCarrierFormat: "统一世界载具格式与目标槽位不兼容（IncompatibleCarrierFormat），已拒绝渲染。",
  CarrierFormatMismatch: "统一世界载具模型格式声明不匹配（CarrierFormatMismatch），已拒绝渲染。",
  MissingCarrierAsset: "统一世界缺少有效的独立载具模型资产（MissingCarrierAsset），已拒绝渲染。",
  ModelNodeNotFound: "统一世界设备模型缺少约定的隐藏展示节点（ModelNodeNotFound），已拒绝渲染。",
});

export function normalizePublicErrorId(errorId) {
  return typeof errorId === "string" && Object.prototype.hasOwnProperty.call(PUBLIC_ERROR_MESSAGES, errorId)
    ? errorId
    : null;
}

export function sanitizePublicErrorMessage(error) {
  const errorId = normalizePublicErrorId(error?.errorId);
  const rawStatus = error?.status;
  const status = typeof rawStatus === "number" && Number.isInteger(rawStatus) && rawStatus >= 100 && rawStatus <= 599
    ? rawStatus
    : null;
  if (errorId) {
    return PUBLIC_ERROR_MESSAGES[errorId];
  }
  if (status === 404) {
    return "未找到已注册的统一世界会话或目标世界键（HTTP 404），可返回默认演示或切换可用世界。";
  }
  if (status !== null) {
    return `统一世界公开快照读取失败（HTTP ${status}），已清理舞台。`;
  }
  return "统一世界公开快照读取失败，已清理舞台。";
}

export function formatWorldTime(timeS) {
  if (timeS === null || timeS === undefined || !Number.isFinite(Number(timeS))) return "-";
  return `${Number(timeS).toFixed(1)} s`;
}

export function stepDisplayLabel(step, index) {
  if (step?.label) return step.label;
  if (step?.step_id) return step.step_id;
  return `第 ${index + 1} 步`;
}

export function summarizeWorldScene(sceneState, layout = null, { worldKey = null } = {}) {
  const ws = sceneState.world_stage;
  const ports = isPlainObject(layout?.ports) ? layout.ports : {};
  const portLabel = (portId) => ports[portId]?.label || portId;

  const confirmedCarriers = Object.keys(ws.carriers).sort().map((carrierId) => {
    const entry = ws.carriers[carrierId];
    return {
      carrier_id: entry.carrier_id,
      format: entry.format,
      format_label: FORMAT_LABELS[entry.format] || entry.format,
      label: entry.label || entry.carrier_id,
      port_id: entry.port_id,
      port_label: portLabel(entry.port_id),
      slot: [...entry.slot],
      slot_key: `${entry.slot[0]}.${entry.slot[1]}`,
      mesh_owner: entry.mesh_owner,
      sealed: entry.sealed,
    };
  });

  const unmappedSlots = ws.unmapped_slots
    .map((entry) => ({
      slot: [...entry.slot],
      slot_key: `${entry.slot[0]}.${entry.slot[1]}`,
      carrier_id: entry.carrier_id,
      reason: entry.reason,
    }))
    .sort((a, b) => a.slot_key.localeCompare(b.slot_key) || String(a.carrier_id || "").localeCompare(String(b.carrier_id || "")));
  const occupiedUnmappedSlots = unmappedSlots.filter((entry) => entry.carrier_id !== null);

  const deviceControls = [];
  const readerIds = Object.keys(sceneState.readers || {}).sort();
  for (const devId of readerIds) {
    const r = sceneState.readers[devId];
    const access = [];
    if (typeof r.tray_open === "boolean") access.push({ field: "tray_open", label: ACCESS_LABELS.tray_open, open: r.tray_open });
    deviceControls.push({ device_id: devId, state: r.state || null, access });
  }
  const devIds = Object.keys(sceneState.devices || {}).sort();
  for (const devId of devIds) {
    const pub = sceneState.devices[devId]?.public_state || {};
    const access = Object.keys(pub).sort().map((field) => ({
      field,
      label: ACCESS_LABELS[field] || field,
      open: Boolean(pub[field]),
    }));
    const existing = deviceControls.find((item) => item.device_id === devId);
    if (existing) existing.access.push(...access);
    else deviceControls.push({ device_id: devId, state: null, access });
  }
  deviceControls.sort((a, b) => a.device_id.localeCompare(b.device_id));

  const gridionIds = isPlainObject(layout?.devices)
    ? validateGridionSceneAgreement(sceneState, layout, "scene", "InvalidWorldEnvelope")
    : [];
  const gridionMonitors = gridionIds.map((devId) => ({
    device_id: devId,
    asset: GRIDION_MONITOR_ASSET_ID,
    mode: GRIDION_MONITOR_HANDOFF_MODE,
    state: GRIDION_MONITOR_STATE,
    logical: true,
    unmapped: true,
    slots: GRIDION_MONITOR_SLOT_IDS.map((slotId) => ({
      slot_id: slotId,
      slot_key: `${devId}.${slotId}`,
      state: GRIDION_MONITOR_STATE,
      logical: true,
      unmapped: true,
    })),
  }));

  const hplcIds = isPlainObject(layout?.devices)
    ? validateHplcSceneAgreement(sceneState, layout, "scene", "InvalidWorldEnvelope")
    : [];
  const hplcCustodies = hplcIds.map((devId) => {
    const devOccupied = occupiedUnmappedSlots
      .filter((entry) => entry.slot[0] === devId)
      .slice()
      .sort((a, b) => Number(a.slot[1]) - Number(b.slot[1]) || a.slot[1].localeCompare(b.slot[1]));
    return {
      device_id: devId,
      asset: HPLC1260_CUSTODY_ASSET_ID,
      mode: HPLC1260_CUSTODY_HANDOFF_MODE,
      state: HPLC1260_CUSTODY_STATE,
      slot_count: HPLC1260_SLOT_COUNT,
      slot_range: ["1", String(HPLC1260_SLOT_COUNT)],
      mapped_slot_count: 0,
      unmapped_slot_count: HPLC1260_SLOT_COUNT,
      occupied_count: devOccupied.length,
      occupied_slots: devOccupied.map((entry) => ({
        slot_id: entry.slot[1],
        slot_key: entry.slot_key,
        carrier_id: entry.carrier_id,
        reason: entry.reason,
      })),
      logical: true,
      unmapped: true,
      showcase_vial_hidden: true,
    };
  });

  const mya4Ids = isPlainObject(layout?.devices)
    ? validateMya4SceneAgreement(sceneState, layout, "scene", "InvalidWorldEnvelope")
    : [];
  const mya4Custodies = mya4Ids.map((devId) => {
    const devOccupied = occupiedUnmappedSlots
      .filter((entry) => entry.slot[0] === devId)
      .slice()
      .sort((a, b) => Number(a.slot[1]) - Number(b.slot[1]) || a.slot[1].localeCompare(b.slot[1]));
    return {
      device_id: devId,
      asset: MYA4_CUSTODY_ASSET_ID,
      mode: MYA4_CUSTODY_HANDOFF_MODE,
      state: MYA4_CUSTODY_STATE,
      slot_count: MYA4_SLOT_COUNT,
      slot_names: [...MYA4_SLOT_IDS],
      mapped_slot_count: 0,
      unmapped_slot_count: MYA4_SLOT_COUNT,
      occupied_count: devOccupied.length,
      occupied_slots: devOccupied.map((entry) => ({
        slot_id: entry.slot[1],
        slot_key: entry.slot_key,
        carrier_id: entry.carrier_id,
        reason: entry.reason,
      })),
      logical: true,
      unmapped: true,
      hidden_showcase_nodes_count: MYA4_HIDDEN_SHOWCASE_NODES.length,
      standalone_carrier_model_available: false,
      bench_visual_policy: MYA4_BENCH_VISUAL_POLICY,
    };
  });

  const carrierChipText = confirmedCarriers.length
    ? confirmedCarriers.map((c) => `${c.carrier_id} · ${c.port_label}`).join(" / ")
    : "";

  const unmappedWarningText = occupiedUnmappedSlots.length
    ? `未映射槽位 ${occupiedUnmappedSlots.length} 个（未显示载具）`
    : "";
  const unmappedWarningTitle = occupiedUnmappedSlots.length
    ? occupiedUnmappedSlots.map((u) => `${u.slot_key} (${u.carrier_id}): ${u.reason}`).join("；")
    : "";

  const propertyRows = [];
  if (worldKey) propertyRows.push(["世界键", worldKey]);
  if (sceneState.world_id) propertyRows.push(["世界标识", sceneState.world_id]);
  if (sceneState.layout_id) propertyRows.push(["布局标识", sceneState.layout_id]);
  propertyRows.push(["已确认载具", confirmedCarriers.length ? `${confirmedCarriers.length} 个` : "0 个（空台）"]);
  for (const carrier of confirmedCarriers) {
    const visualKind = ws.carriers?.[carrier.carrier_id]?.visual?.kind;
    const ownerLabel = visualKind === "placeholder"
      ? "中性占位（缺独立模型）"
      : (carrier.mesh_owner === "device" ? "设备原生网格" : "舞台独立网格");
    propertyRows.push([
      `载具 · ${carrier.carrier_id}`,
      `${carrier.format_label} · ${carrier.port_label} · ${ownerLabel}`,
    ]);
  }
  for (const dev of deviceControls) {
    const parts = [];
    if (dev.state) parts.push(`状态 ${dev.state}`);
    for (const acc of dev.access) {
      parts.push(`${acc.label}${acc.open ? "已打开" : "已关闭"}`);
    }
    if (parts.length) propertyRows.push([`设备 · ${dev.device_id}`, parts.join(" · ")]);
  }
  for (const mon of gridionMonitors) {
    const slotText = mon.slots.map((s) => `${s.slot_id}: ${s.state}`).join(" / ");
    propertyRows.push([
      `设备 · ${mon.device_id}`,
      `合成空槽只读监控（未映射逻辑槽） · 状态 ${mon.state} · ${slotText}`,
      { prose: true },
    ]);
  }
  for (const hplc of hplcCustodies) {
    const occText = hplc.occupied_count
      ? hplc.occupied_slots.map((s) => `${s.slot_key}: ${s.carrier_id}`).join(" / ")
      : "全空";
    propertyRows.push([
      `设备 · ${hplc.device_id}`,
      `合成空瓶只读托管（${hplc.slot_count} 个未映射逻辑槽） · 状态 ${hplc.state} · 托管空瓶 ${hplc.occupied_count} / ${hplc.slot_count}（${occText}）`,
      { prose: true },
    ]);
  }
  for (const mya4 of mya4Custodies) {
    const occText = mya4.occupied_count
      ? mya4.occupied_slots.map((s) => `${s.slot_key}: ${s.carrier_id}`).join(" / ")
      : "全空";
    propertyRows.push([
      `设备 · ${mya4.device_id}`,
      `合成 10 mL 空管只读托管（${mya4.slot_count} 个未映射逻辑槽） · 状态 ${mya4.state} · 托管空管 ${mya4.occupied_count} / ${mya4.slot_count}（${occText}）`,
      { prose: true },
    ]);
  }
  if (occupiedUnmappedSlots.length) {
    propertyRows.push([
      "未映射载具槽位（不显示载具）",
      occupiedUnmappedSlots.map((u) => `${u.slot_key}（${u.carrier_id}）`).join("，"),
      { prose: true },
    ]);
  } else if (unmappedSlots.length) {
    propertyRows.push(["未映射空槽位", `${unmappedSlots.length} 个（均空闲，无假显示）`]);
  }

  return {
    time_s: sceneState.time_s,
    timeText: formatWorldTime(sceneState.time_s),
    world_key: worldKey,
    world_id: sceneState.world_id,
    layout_id: sceneState.layout_id,
    confirmedCarriers,
    unmappedSlots,
    occupiedUnmappedSlots,
    deviceControls,
    carrierChipText,
    unmappedWarningText,
    unmappedWarningTitle,
    propertyRows,
    ...(gridionMonitors.length ? { gridionMonitors } : {}),
    ...(hplcCustodies.length ? { hplcCustodies } : {}),
    ...(mya4Custodies.length ? { mya4Custodies } : {}),
  };
}

// Enforce hiding of all declared static showcase/process-prop nodes (such as all 20 baked Mya 4
// zone vessels, caps, liquids, probes, and rotors) on loaded Three.js workcell models without
// modifying read-only scene.js. Fails closed if a loaded custody device model lacks expected nodes.
export function applyStaticHiddenDeviceNodes(scene, layout) {
  const hiddenByDevice = {};
  if (!scene || !isPlainObject(layout?.devices)) return hiddenByDevice;
  const models = scene.workcellModels;
  if (!models || typeof models.get !== "function") return hiddenByDevice;
  let changed = false;
  for (const devId of Object.keys(layout.devices).sort()) {
    const spec = layout.devices[devId];
    if (!isPlainObject(spec)) continue;
    let nodes = null;
    if (spec.asset === MYA4_CUSTODY_ASSET_ID) {
      nodes = MYA4_HIDDEN_SHOWCASE_NODES;
    } else if (Array.isArray(spec.empty_custody?.hidden_showcase_nodes)) {
      nodes = spec.empty_custody.hidden_showcase_nodes;
    }
    if (!nodes || !nodes.length) continue;
    const model = models.get(devId);
    if (!model || typeof model.getObjectByName !== "function") continue;
    const applied = [];
    for (const nodeName of nodes) {
      const obj = model.getObjectByName(nodeName);
      if (!obj) {
        throw new WorldPanelControllerError(
          "ModelNodeNotFound",
          `loaded device model ${JSON.stringify(devId)} is missing required hidden showcase node ${JSON.stringify(nodeName)}`,
          { device: devId, node: nodeName },
        );
      }
      if (obj.visible !== false) {
        obj.visible = false;
        changed = true;
      }
      applied.push(nodeName);
    }
    hiddenByDevice[devId] = applied;
  }
  if (changed) {
    scene.lighting?.invalidate?.();
    scene.drawSoon?.();
  }
  return hiddenByDevice;
}

function clearSceneWorldState(scene) {
  if (!scene) return;
  if (typeof scene.clear === "function") {
    scene.clear({ keepWorkcellView: false });
  } else if (typeof scene.clearWorldStageRender === "function") {
    scene.clearWorldStageRender();
  }
}

export function createLiveWorldController({
  fetchJson,
  scene = null,
  getCatalogue = null,
  onUpdate = () => {},
  onError = () => {},
  pollIntervalMs = 1000,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  let generation = 0;
  let active = false;
  let requestedWorldKey = null;
  let activeWorldKey = null;
  let worlds = [];
  let envelope = null;
  let preparedLayout = null;
  let layoutKey = null;
  let busy = false;
  let polling = false;
  let timer = null;
  let abortController = null;
  let lastError = null;
  let lastMissing = [];

  function stopPolling({ emit = false } = {}) {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    polling = false;
    if (emit && active && envelope) {
      emitSnapshot();
    }
  }

  function abortInFlight() {
    if (abortController) {
      try {
        abortController.abort();
      } catch { /* ignore abort errors */ }
      abortController = null;
    }
  }

  function snapshotView() {
    return {
      active,
      busy,
      polling,
      requestedWorldKey,
      worldKey: activeWorldKey || requestedWorldKey,
      worlds: [...worlds],
      envelope,
      preparedLayout,
      summary: envelope ? summarizeWorldScene(envelope.state, preparedLayout, { worldKey: activeWorldKey || requestedWorldKey }) : null,
      missing: [...lastMissing],
      error: lastError,
    };
  }

  function emitSnapshot() {
    onUpdate(snapshotView());
  }

  function failClosed(g, error) {
    if (g !== generation) return { status: "stale" };
    stopPolling();
    busy = false;
    activeWorldKey = null;
    envelope = null;
    preparedLayout = null;
    layoutKey = null;
    lastMissing = [];
    clearSceneWorldState(scene);
    const message = sanitizePublicErrorMessage(error);
    lastError = {
      errorId: normalizePublicErrorId(error?.errorId),
      status: error?.status || null,
      message,
      fallbackRoute: { view: "demo", id: "reader" },
    };
    onError({ ...lastError, worlds: [...worlds], requestedWorldKey });
    emitSnapshot();
    return { status: "error", error: lastError };
  }

  async function loadWorldsList(signal) {
    try {
      const listing = await fetchJson("/api/world/worlds", { method: "GET", signal });
      if (isPlainObject(listing) && Array.isArray(listing.worlds)) {
        return {
          worlds: listing.worlds.filter((item) => typeof item === "string" && item.trim().length > 0),
          active: typeof listing.active === "string" ? listing.active : null,
        };
      }
    } catch {
      // Optional discovery route: a bare /api/world/state source may omit /api/world/worlds.
    }
    return null;
  }

  async function runFetch({
    worldKey = requestedWorldKey,
    refreshWorlds = false,
    forceRemount = false,
    useSelectPost = false,
    clearBeforeFetch = false,
  } = {}) {
    const g = ++generation;
    abortInFlight();
    if (clearBeforeFetch) {
      stopPolling();
      activeWorldKey = null;
      envelope = null;
      preparedLayout = null;
      layoutKey = null;
      lastMissing = [];
      clearSceneWorldState(scene);
    }
    active = true;
    requestedWorldKey = worldKey ?? null;
    busy = true;
    lastError = null;
    emitSnapshot();

    const controller = typeof AbortController === "function" ? new AbortController() : null;
    abortController = controller;
    const signal = controller?.signal;

    let raw;
    try {
      const worldsPromise = refreshWorlds ? loadWorldsList(signal) : Promise.resolve(null);
      if (useSelectPost) {
        const body = buildWorldSelectPayload(worldKey);
        raw = await fetchJson("/api/world/select", { method: "POST", body, signal });
      } else {
        const url = buildWorldStateUrl(worldKey);
        raw = await fetchJson(url, { method: "GET", signal });
      }
      if (g !== generation) return { status: "stale" };
      const listing = await worldsPromise;
      if (g !== generation) return { status: "stale" };
      if (listing) worlds = listing.worlds;
    } catch (error) {
      if (g !== generation) return { status: "stale" };
      // Refresh world list best-effort on failure so user can still switch to another registered world.
      if (refreshWorlds) {
        const fallbackList = await loadWorldsList(undefined);
        if (g !== generation) return { status: "stale" };
        if (fallbackList) worlds = fallbackList.worlds;
      }
      return failClosed(g, error);
    } finally {
      if (abortController === controller) abortController = null;
    }

    let validated;
    try {
      validated = validateWorldLiveEnvelope(raw);
    } catch (error) {
      return failClosed(g, error);
    }

    const nextWorldKey = validated.world_key || requestedWorldKey;
    if (nextWorldKey && !worlds.includes(nextWorldKey)) {
      worlds = [...worlds, nextWorldKey].sort();
    }

    let nextLayout = validated.layout;
    if (!nextLayout) {
      if (preparedLayout && (!validated.layout_id || preparedLayout.id === validated.layout_id)) {
        nextLayout = preparedLayout;
      } else {
        return failClosed(
          g,
          new WorldPanelControllerError("MissingWorldLayout", "world envelope did not provide a layout"),
        );
      }
    }

    let hydratedLayout;
    try {
      const catalogue = layoutNeedsCatalogueHydration(nextLayout) && typeof getCatalogue === "function"
        ? await getCatalogue().catch(() => null)
        : null;
      if (g !== generation) return { status: "stale" };
      hydratedLayout = prepareWorldLayoutForScene(nextLayout, catalogue);
    } catch (error) {
      return failClosed(g, error);
    }

    const nextLayoutKey = canonicalJson(hydratedLayout);
    const switchingWorldKey = Boolean(activeWorldKey && nextWorldKey && activeWorldKey !== nextWorldKey);
    const needsMount = forceRemount || switchingWorldKey || nextLayoutKey !== layoutKey || !scene?.layout;

    try {
      if (scene) {
        if (needsMount) {
          clearSceneWorldState(scene);
          const result = await scene.showWorkcell(hydratedLayout, { state: validated.state });
          if (g !== generation || !result) return { status: "stale" };
          applyStaticHiddenDeviceNodes(scene, hydratedLayout);
          lastMissing = Array.isArray(result.missing) ? result.missing : [];
        } else {
          applyStaticHiddenDeviceNodes(scene, hydratedLayout);
          scene.setState(validated.state, { immediate: true, unmappedPolicy: "report" });
        }
      }
    } catch (error) {
      return failClosed(g, error);
    }

    if (g !== generation) return { status: "stale" };
    activeWorldKey = nextWorldKey;
    envelope = validated;
    preparedLayout = hydratedLayout;
    layoutKey = nextLayoutKey;
    busy = false;
    lastError = null;
    emitSnapshot();

    if (polling) {
      scheduleNextPoll(g);
    }
    return { status: "ok", view: snapshotView() };
  }

  function scheduleNextPoll(expectedGen) {
    if (timer !== null) clearTimer(timer);
    if (!polling || !active || expectedGen !== generation) return;
    timer = setTimer(async () => {
      timer = null;
      if (!polling || !active || expectedGen !== generation || busy) return;
      await runFetch({ worldKey: requestedWorldKey, refreshWorlds: false, forceRemount: false, clearBeforeFetch: false });
    }, pollIntervalMs);
  }

  return {
    getState: snapshotView,
    isActive: () => active,
    isReady: () => active && Boolean(envelope),
    isPolling: () => polling,
    isBusy: () => busy,
    getGeneration: () => generation,
    deactivate() {
      generation += 1;
      stopPolling();
      abortInFlight();
      active = false;
      busy = false;
      requestedWorldKey = null;
      activeWorldKey = null;
      envelope = null;
      preparedLayout = null;
      layoutKey = null;
      lastError = null;
      lastMissing = [];
      clearSceneWorldState(scene);
    },
    open({ worldKey = null } = {}) {
      return runFetch({
        worldKey,
        refreshWorlds: true,
        forceRemount: true,
        clearBeforeFetch: true,
      });
    },
    selectWorld(worldKey, { useSelectPost = false } = {}) {
      return runFetch({
        worldKey,
        refreshWorlds: true,
        forceRemount: true,
        useSelectPost,
        clearBeforeFetch: true,
      });
    },
    refresh() {
      if (!active) return Promise.resolve({ status: "inactive" });
      return runFetch({
        worldKey: requestedWorldKey,
        refreshWorlds: false,
        forceRemount: false,
        clearBeforeFetch: false,
      });
    },
    reset() {
      if (!active) return Promise.resolve({ status: "inactive" });
      stopPolling();
      return runFetch({
        worldKey: requestedWorldKey,
        refreshWorlds: true,
        forceRemount: true,
        clearBeforeFetch: true,
      });
    },
    setPolling(next) {
      if (!active) return;
      if (!next) {
        stopPolling({ emit: true });
        return;
      }
      if (!envelope) return;
      polling = true;
      emitSnapshot();
      if (!busy) scheduleNextPoll(generation);
    },
  };
}

export function createWorldReplayController({
  fetchJson,
  scene = null,
  getCatalogue = null,
  onUpdate = () => {},
  onError = () => {},
  stepDelayMs = 1200,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  let generation = 0;
  let active = false;
  let data = null;
  let preparedLayout = null;
  let stepIndex = -1;
  let playing = false;
  let timer = null;
  let sourceLabel = "";
  let abortController = null;
  let lastError = null;
  let lastMissing = [];

  function stopTimerOnly() {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    playing = false;
  }

  function abortInFlight() {
    if (abortController) {
      try {
        abortController.abort();
      } catch { /* ignore abort errors */ }
      abortController = null;
    }
  }

  function currentStep() {
    if (!data || stepIndex < 0 || stepIndex >= data.steps.length) return null;
    return data.steps[stepIndex];
  }

  function snapshotView() {
    const step = currentStep();
    const total = data?.steps?.length || 0;
    return {
      active,
      playing,
      sourceLabel,
      data,
      preparedLayout,
      stepIndex,
      stepCount: total,
      step,
      summary: step ? summarizeWorldScene(step.scene, preparedLayout, { worldKey: data?.world_key }) : null,
      canFirst: total > 0 && stepIndex > 0,
      canPrev: total > 0 && stepIndex > 0,
      canNext: total > 0 && stepIndex < total - 1,
      canPlay: total > 1,
      missing: [...lastMissing],
      error: lastError,
    };
  }

  function emitSnapshot() {
    onUpdate(snapshotView());
  }

  function failClosed(g, error) {
    if (g !== generation) return { status: "stale" };
    stopTimerOnly();
    data = null;
    preparedLayout = null;
    stepIndex = -1;
    lastMissing = [];
    clearSceneWorldState(scene);
    const message = sanitizePublicErrorMessage(error);
    lastError = {
      errorId: normalizePublicErrorId(error?.errorId),
      status: error?.status || null,
      message,
    };
    onError({ ...lastError, sourceLabel });
    emitSnapshot();
    return { status: "error", error: lastError };
  }

  async function commitValidatedPayload(g, rawPayload) {
    let validated;
    try {
      const kind = classifyReplayPayload(rawPayload);
      if (kind !== "world_prefix") {
        throw new WorldPanelControllerError(
          "MixedPayloadSchema",
          "explicit unified-world replay entry received a non-world replay record",
        );
      }
      validated = validateWorldReplayPayload(rawPayload);
    } catch (error) {
      return failClosed(g, error);
    }

    if (!validated.layout) {
      return failClosed(
        g,
        new WorldPanelControllerError("MissingWorldLayout", "world replay payload did not include layout"),
      );
    }

    let hydratedLayout;
    try {
      const catalogue = layoutNeedsCatalogueHydration(validated.layout) && typeof getCatalogue === "function"
        ? await getCatalogue().catch(() => null)
        : null;
      if (g !== generation) return { status: "stale" };
      hydratedLayout = prepareWorldLayoutForScene(validated.layout, catalogue);
    } catch (error) {
      return failClosed(g, error);
    }

    const initialIndex = validated.steps.length > 0 ? 0 : -1;
    const initialScene = initialIndex >= 0 ? validated.steps[0].scene : null;

    try {
      if (scene) {
        clearSceneWorldState(scene);
        const result = await scene.showWorkcell(hydratedLayout, { state: initialScene });
        if (g !== generation || !result) return { status: "stale" };
        applyStaticHiddenDeviceNodes(scene, hydratedLayout);
        lastMissing = Array.isArray(result.missing) ? result.missing : [];
        if (initialScene) {
          scene.setState(initialScene, { immediate: true, unmappedPolicy: "report" });
        }
      }
    } catch (error) {
      return failClosed(g, error);
    }

    if (g !== generation) return { status: "stale" };
    data = validated;
    preparedLayout = hydratedLayout;
    stepIndex = initialIndex;
    lastError = null;
    emitSnapshot();
    return { status: "ok", view: snapshotView() };
  }

  function showStep(index, { animate = false } = {}) {
    if (!active || !data || !data.steps.length) return false;
    const clamped = Math.max(0, Math.min(index, data.steps.length - 1));
    const step = data.steps[clamped];
    try {
      if (scene) {
        applyStaticHiddenDeviceNodes(scene, preparedLayout);
        scene.setState(step.scene, { immediate: !animate, unmappedPolicy: "report" });
      }
    } catch (error) {
      failClosed(generation, error);
      return false;
    }
    stepIndex = clamped;
    lastError = null;
    emitSnapshot();
    return true;
  }

  function scheduleNext(expectedGen) {
    if (timer !== null) clearTimer(timer);
    if (!playing || !active || !data || expectedGen !== generation) return;
    if (stepIndex >= data.steps.length - 1) {
      stopTimerOnly();
      emitSnapshot();
      return;
    }
    timer = setTimer(() => {
      timer = null;
      if (!playing || !active || !data || expectedGen !== generation) return;
      if (stepIndex >= data.steps.length - 1) {
        stopTimerOnly();
        emitSnapshot();
        return;
      }
      if (!showStep(stepIndex + 1, { animate: true })) return;
      if (stepIndex >= data.steps.length - 1) {
        stopTimerOnly();
        emitSnapshot();
        return;
      }
      scheduleNext(expectedGen);
    }, stepDelayMs);
  }

  return {
    getState: snapshotView,
    isActive: () => active,
    isPlaying: () => playing,
    getGeneration: () => generation,
    deactivate() {
      generation += 1;
      stopTimerOnly();
      abortInFlight();
      active = false;
      data = null;
      preparedLayout = null;
      stepIndex = -1;
      sourceLabel = "";
      lastError = null;
      lastMissing = [];
      clearSceneWorldState(scene);
    },
    async loadFromUrl(url, { sourceLabel: label = "" } = {}) {
      const g = ++generation;
      stopTimerOnly();
      abortInFlight();
      active = true;
      data = null;
      preparedLayout = null;
      stepIndex = -1;
      sourceLabel = label || url;
      lastError = null;
      lastMissing = [];
      clearSceneWorldState(scene);
      emitSnapshot();

      const controller = typeof AbortController === "function" ? new AbortController() : null;
      abortController = controller;
      let raw;
      try {
        raw = await fetchJson(url, { method: "GET", signal: controller?.signal });
      } catch (error) {
        if (g !== generation) return { status: "stale" };
        return failClosed(g, error);
      } finally {
        if (abortController === controller) abortController = null;
      }
      if (g !== generation) return { status: "stale" };
      return commitValidatedPayload(g, raw);
    },
    loadPayload(rawPayload, { sourceLabel: label = "inline-world-prefix" } = {}) {
      const g = ++generation;
      stopTimerOnly();
      abortInFlight();
      active = true;
      data = null;
      preparedLayout = null;
      stepIndex = -1;
      sourceLabel = label;
      lastError = null;
      lastMissing = [];
      clearSceneWorldState(scene);
      emitSnapshot();
      return commitValidatedPayload(g, rawPayload);
    },
    showStep,
    first() {
      stopTimerOnly();
      return showStep(0, { animate: false });
    },
    prev() {
      stopTimerOnly();
      return showStep(stepIndex - 1, { animate: false });
    },
    next() {
      stopTimerOnly();
      return showStep(stepIndex + 1, { animate: true });
    },
    stop() {
      stopTimerOnly();
      if (active) emitSnapshot();
    },
    play() {
      if (!active || !data || data.steps.length <= 1) return;
      if (playing || timer !== null) {
        stopTimerOnly();
        emitSnapshot();
        return;
      }
      if (stepIndex >= data.steps.length - 1) {
        if (!showStep(0, { animate: false })) return;
      }
      playing = true;
      emitSnapshot();
      scheduleNext(generation);
    },
  };
}
