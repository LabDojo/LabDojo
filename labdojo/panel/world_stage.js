// Explicit public unified-world stage projection validator and deterministic render planner.
// Kept pure (no three/DOM/WebGL imports) so scene.js and offline Node verification share one contract.

export const WORLD_STAGE_SCHEMA_VERSION = 1;

export const ALLOWED_WORLD_STAGE_TOP_KEYS = Object.freeze([
  "schema_version",
  "ports",
  "carrier_locations",
  "stage_carrier_locations",
  "carrier_formats",
  "carriers",
  "device_native_meshes",
  "device_mesh_state",
  "device_internal_meshes",
  "unmapped_slots",
]);

const ALLOWED_TOP_KEY_SET = new Set(ALLOWED_WORLD_STAGE_TOP_KEYS);

const ALLOWED_PORT_KEYS = new Set([
  "port_id",
  "slot",
  "device",
  "slot_kind",
  "native",
  "occupied",
  "carrier_id",
  "device_mesh_node",
]);

const ALLOWED_CARRIER_KEYS = new Set([
  "carrier_id",
  "port_id",
  "slot",
  "format",
  "label",
  "sealed",
  "mesh_owner",
  "device_mesh_node",
  "visual",
]);

const ALLOWED_NATIVE_MESH_KEYS = new Set([
  "port_id",
  "slot",
  "visible",
  "carrier_id",
]);

const ALLOWED_UNMAPPED_SLOT_KEYS = new Set([
  "slot",
  "carrier_id",
  "reason",
]);

const ALLOWED_VISUAL_KEYS = Object.freeze({
  device_native: new Set(["kind", "device", "node"]),
  glb_node: new Set(["kind", "device", "node"]),
  placeholder: new Set(["kind", "format", "reason"]),
});

// Synchronized with labdojo/interfaces/panel_views.py _FORBIDDEN_STAGE_LEAK_KEYS.
export const FORBIDDEN_STAGE_LEAK_KEYS = new Set([
  "wells",
  "components",
  "plate",
  "truth",
  "hidden_meta",
  "public_meta",
  "theta",
  "faults",
  "sample_id",
  "samples",
  "true_volume_ul",
  "true_concentration_mg_l",
  "actual_stock_ul",
  "actual_stock_volumes",
  "temperature_offset_c",
  "delivered_ul",
  "waste_ul",
  "waste_components",
  "hidden_state",
  "fault_on_read",
]);

export const GRIDION_MONITOR_ASSET_ID = "gridion_mk1";
export const GRIDION_MONITOR_MODEL_URL = "models/oxford_nanopore_gridion_mk1.glb";
export const GRIDION_MONITOR_OPS_MODEL_URL = "models/oxford_nanopore_gridion_mk1_ops.glb";
export const GRIDION_MONITOR_SLOT_IDS = Object.freeze(["X1", "X2", "X3", "X4", "X5"]);
export const GRIDION_MONITOR_STATE = "idle";
export const GRIDION_MONITOR_HANDOFF_MODE = "read_only_empty_monitor";
export const GRIDION_INTERNAL_MESHES = Object.freeze([
  "Cabinet",
  "Empty position X1",
  "Empty position X2",
  "Empty position X3",
  "Empty position X4",
  "Empty position X5",
  "Parked sliding lid",
  "Rear service panel",
  "Top housing",
  "oxford_nanopore_gridion_mk1",
]);

export const GRIDION_FORBIDDEN_KEYS = new Set([
  "armed_synthetic_faults",
  "armed_unconfirmed_slots",
  "basecall",
  "basecalling",
  "consumables",
  "fastq",
  "flow_cell",
  "flow_cell_id",
  "flowcell",
  "flowcell_id",
  "hardware_endpoint",
  "hidden_note",
  "job_ledger",
  "measurements",
  "minknow",
  "pod5",
  "raw_signal",
  "real_hardware",
  "sequences",
  "slot_run_counts",
  "usb_device",
]);

const GRIDION_LAYOUT_DEVICE_ALLOWED_KEYS = new Set([
  "asset",
  "empty_monitor",
  "label",
  "model_key",
  "native_up_axis",
  "position_m",
  "up_axis",
  "view",
  "yaw_rad",
]);

const GRIDION_EMPTY_MONITOR_ALLOWED_KEYS = new Set([
  "mode",
  "slot_states",
  "slots",
  "state",
  "unmapped_logical_slots",
]);

const GRIDION_FORBIDDEN_VIEW_KEYS = new Set([
  "arm_nodes",
  "cover_node",
  "inspection",
  "preview_labware_node",
  "tray_node",
  "workcell_access_node",
  "workcell_state_bindings",
]);

export const HPLC1260_CUSTODY_ASSET_ID = "agilent_hplc1260";
export const HPLC1260_CUSTODY_MODEL_URL = "models/agilent_hplc1260.glb";
export const HPLC1260_PREVIEW_LABWARE_NODE = "hplc1260__sample_vial";
export const HPLC1260_CUSTODY_STATE = "idle";
export const HPLC1260_CUSTODY_HANDOFF_MODE = "logical_vial_tray";
export const HPLC1260_SLOT_COUNT = 132;
export const HPLC1260_SLOT_IDS = Object.freeze(Array.from({ length: HPLC1260_SLOT_COUNT }, (_, idx) => String(idx + 1)));
const HPLC1260_SLOT_ID_SET = new Set(HPLC1260_SLOT_IDS);
export const HPLC1260_INTERNAL_MESHES = Object.freeze([
  "hplc1260__root",
  "hplc1260__chassis",
  "hplc1260__feet",
  "hplc1260__pump_module",
  "hplc1260__pump_controls",
  "hplc1260__injector_module",
  "hplc1260__injector_door",
  "hplc1260__sample_slot",
  "hplc1260__column_oven_module",
  "hplc1260__column_holder",
  "hplc1260__detector_module",
  "hplc1260__solvent_tray",
  "hplc1260__fluid_tubing",
  "hplc1260__status_display",
  "hplc1260__rear_ports",
]);

export const HPLC1260_FORBIDDEN_KEYS = new Set([
  "absorbance_mau",
  "acquisition",
  "analyte",
  "analytes",
  "armed_faults",
  "chromatogram",
  "column_oven_slot",
  "column_temp_c",
  "detector_wavelength_nm",
  "flow_rate_ml_min",
  "gradient",
  "hardware_endpoint",
  "injection_volume_ul",
  "injections",
  "lc_sequence",
  "mobile_phase",
  "oven_slot",
  "oven_target_c",
  "oven_temp_c",
  "peaks",
  "pressure_bar",
  "real_hardware",
  "retention_time_min",
  "sequence_runs",
  "sequence_table",
  "trajectories",
  "trajectory",
  "vial_contents",
]);

const HPLC1260_LAYOUT_DEVICE_ALLOWED_KEYS = new Set([
  "asset",
  "empty_custody",
  "label",
  "model_key",
  "native_up_axis",
  "position_m",
  "up_axis",
  "view",
  "yaw_rad",
]);

const HPLC1260_EMPTY_CUSTODY_ALLOWED_KEYS = new Set([
  "accepted_formats",
  "mode",
  "showcase_vial_hidden",
  "slot_count",
  "slot_range",
  "state",
  "unmapped_logical_slots",
]);

const HPLC1260_FORBIDDEN_VIEW_KEYS = new Set([
  "arm_nodes",
  "cover_node",
  "inspection",
  "tray_node",
  "workcell_access_node",
  "workcell_state_bindings",
]);

export const MYA4_CUSTODY_ASSET_ID = "radleys_mya4";
export const MYA4_CUSTODY_MODEL_URL = "models/radleys_mya4.glb";
export const MYA4_OPS_MODEL_URL = "models/radleys_mya4_ops.glb";
export const MYA4_PREVIEW_LABWARE_NODE = "radleys_mya4__zone_1_vessel";
export const MYA4_CUSTODY_STATE = "idle";
export const MYA4_CUSTODY_HANDOFF_MODE = "manual_zone_vessels";
export const MYA4_VESSEL_10ML_FORMAT = "mya_vessel_10ml";
export const MYA4_BENCH_VISUAL_POLICY = "placeholder_only";
export const MYA4_SLOT_COUNT = 4;
export const MYA4_SLOT_IDS = Object.freeze(["1", "2", "3", "4"]);
const MYA4_SLOT_ID_SET = new Set(MYA4_SLOT_IDS);
export const MYA4_INTERNAL_MESHES = Object.freeze([
  "radleys_mya4__root",
  "radleys_mya4__brand",
  "radleys_mya4__brand_mark",
  "radleys_mya4__control_panel",
  "radleys_mya4__cooling_manifold",
  "radleys_mya4__display",
  "radleys_mya4__display_power",
  "radleys_mya4__display_status_1",
  "radleys_mya4__display_status_2",
  "radleys_mya4__display_status_3",
  "radleys_mya4__display_status_4",
  "radleys_mya4__display_title",
  "radleys_mya4__display_zone_1",
  "radleys_mya4__display_zone_2",
  "radleys_mya4__display_zone_3",
  "radleys_mya4__display_zone_4",
  "radleys_mya4__feet",
  "radleys_mya4__hot_warning",
  "radleys_mya4__housing",
  "radleys_mya4__model_label",
  "radleys_mya4__model_subtitle",
  "radleys_mya4__rear_connections",
  "radleys_mya4__reflux_head",
  "radleys_mya4__support_posts",
  "radleys_mya4__worktop",
  "radleys_mya4__zone_1_block",
  "radleys_mya4__zone_1_label",
  "radleys_mya4__zone_2_block",
  "radleys_mya4__zone_2_label",
  "radleys_mya4__zone_3_block",
  "radleys_mya4__zone_3_label",
  "radleys_mya4__zone_4_block",
  "radleys_mya4__zone_4_label",
]);

export const MYA4_OPS_FORBIDDEN_NODES = Object.freeze([
  "radleys_mya4__inert_led",
  "radleys_mya4__safety_shield_hinge",
]);

export const MYA4_HIDDEN_SHOWCASE_NODES = Object.freeze([
  "radleys_mya4__zone_1_vessel",
  "radleys_mya4__zone_2_vessel",
  "radleys_mya4__zone_3_vessel",
  "radleys_mya4__zone_4_vessel",
  "radleys_mya4__zone_1_cap",
  "radleys_mya4__zone_1_liquid",
  "radleys_mya4__zone_1_probe",
  "radleys_mya4__zone_1_rotor",
  "radleys_mya4__zone_2_cap",
  "radleys_mya4__zone_2_liquid",
  "radleys_mya4__zone_2_probe",
  "radleys_mya4__zone_2_rotor",
  "radleys_mya4__zone_3_cap",
  "radleys_mya4__zone_3_liquid",
  "radleys_mya4__zone_3_probe",
  "radleys_mya4__zone_3_rotor",
  "radleys_mya4__zone_4_cap",
  "radleys_mya4__zone_4_liquid",
  "radleys_mya4__zone_4_probe",
  "radleys_mya4__zone_4_rotor",
]);

const MYA4_HIDDEN_SHOWCASE_NODE_SET = new Set(MYA4_HIDDEN_SHOWCASE_NODES);
const MYA4_FORBIDDEN_PROP_NODE_SET = new Set([
  ...MYA4_HIDDEN_SHOWCASE_NODES,
  ...MYA4_OPS_FORBIDDEN_NODES,
]);

export const MYA4_FORBIDDEN_KEYS = new Set([
  "armed_faults",
  "armed_unconfirmed_slots",
  "block_temp_c",
  "block_temperature_c",
  "cool_down",
  "coolant_limit_c",
  "cooling",
  "hardware_endpoint",
  "heating",
  "inert_gas",
  "inert_purged",
  "liquid",
  "liquid_volume_ul",
  "max_delta_t",
  "physical_positions",
  "purge_inert_gas",
  "purged_zones",
  "reaction_temp_c",
  "reaction_temperature_c",
  "reagents",
  "real_hardware",
  "reflux",
  "rpm",
  "safe_to_unload",
  "setpoint_c",
  "solvent",
  "start_experiment",
  "stir_rpm",
  "stirring_rpm",
  "storage_interval",
  "target_temperature_c",
  "trajectories",
  "trajectory",
  "unconfirmed_slots",
  "vessel_contents",
  "zone_1_liquid",
  "zone_2_liquid",
  "zone_3_liquid",
  "zone_4_liquid",
  "zone_temperatures_c",
]);

const MYA4_DEVICE_FORBIDDEN_ACCESS_KEYS = new Set([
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

const MYA4_LAYOUT_DEVICE_ALLOWED_KEYS = new Set([
  "asset",
  "empty_custody",
  "label",
  "model_key",
  "native_up_axis",
  "position_m",
  "up_axis",
  "view",
  "yaw_rad",
]);

const MYA4_EMPTY_CUSTODY_ALLOWED_KEYS = new Set([
  "accepted_formats",
  "bench_visual_policy",
  "hidden_showcase_nodes",
  "mode",
  "slot_count",
  "slot_names",
  "standalone_carrier_model_available",
  "state",
  "unmapped_logical_slots",
]);

const MYA4_FORBIDDEN_VIEW_KEYS = new Set([
  "animations",
  "arm_nodes",
  "cover_node",
  "inert_led_node",
  "inspection",
  "shield_node",
  "tray_node",
  "workcell_access_node",
  "workcell_state_bindings",
]);

// Non-confirmed slot/carrier transfer and uncertainty keys that must never enter or drive rendering.
export const UNCONFIRMED_STATE_KEYS = new Set([
  "reserved_by_transfer",
  "reserved_for_carrier",
  "source_lock_transfer",
  "source_lock_carrier",
  "uncertain_carrier",
  "candidate_slots",
  "confirmed_slot",
  "location",
]);

const UNMAPPED_POLICIES = new Set(["error", "report"]);

// Checked-in standalone empty labware GLB assets (native Y-up, bottom-center origin).
export const STANDALONE_CARRIER_ASSETS = Object.freeze({
  labware_sbs96_standard: Object.freeze({
    model: "models/sbs96-standard.glb",
    node: "sbs96_plate",
    carrier_format: "microplate_96",
    up_axis: "Y",
  }),
  labware_stability_vial: Object.freeze({
    model: "models/stability-vial.glb",
    node: "stability_vial",
    carrier_format: "stability_vial",
    up_axis: "Y",
  }),
  labware_vial_2ml: Object.freeze({
    model: "models/vial-2ml.glb",
    node: "vial_2ml",
    carrier_format: "vial_2ml",
    up_axis: "Y",
  }),
});

export class WorldStageRenderError extends Error {
  constructor(errorId, message, details = {}) {
    super(`${errorId}: ${message}`);
    this.name = "WorldStageRenderError";
    this.errorId = errorId;
    this.details = details;
  }
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requireNonEmptyString(value, field, errorId = "InvalidStageSchema") {
  if (typeof value !== "string" || value.length === 0 || value !== value.trim()) {
    throw new WorldStageRenderError(
      errorId,
      `${field} must be a non-empty string without surrounding whitespace`,
      { field },
    );
  }
  return value;
}

function requireSlotPair(value, field) {
  if (!Array.isArray(value) || value.length !== 2) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      `${field} must be a 2-element [device_id, slot_id] array`,
      { field },
    );
  }
  return [
    requireNonEmptyString(value[0], `${field}[0]`),
    requireNonEmptyString(value[1], `${field}[1]`),
  ];
}

function requireFiniteVec3(value, field) {
  if (!Array.isArray(value) || value.length !== 3 || !value.every((v) => typeof v === "number" && Number.isFinite(v))) {
    throw new WorldStageRenderError(
      "InvalidPortTransform",
      `${field} must be a finite 3-element [x, y, z] array`,
      { field },
    );
  }
  return [value[0], value[1], value[2]];
}

function requireFiniteNumber(value, field) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new WorldStageRenderError(
      "InvalidPortTransform",
      `${field} must be a finite number`,
      { field },
    );
  }
  return value;
}

function assertAllowedKeys(obj, allowed, context) {
  for (const key of Object.keys(obj)) {
    if (UNCONFIRMED_STATE_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `${context} contains non-confirmed or raw location key ${JSON.stringify(key)}`,
        { context, key },
      );
    }
    if (FORBIDDEN_STAGE_LEAK_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `${context} contains forbidden non-public key ${JSON.stringify(key)}`,
        { context, key },
      );
    }
    if (!allowed.has(key)) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `${context} contains unsupported key ${JSON.stringify(key)}`,
        { context, key },
      );
    }
  }
}

function scanForbiddenKeys(value, path) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) {
      scanForbiddenKeys(value[i], `${path}[${i}]`);
    }
    return;
  }
  if (!isPlainObject(value)) return;
  for (const [key, nested] of Object.entries(value)) {
    if (FORBIDDEN_STAGE_LEAK_KEYS.has(key) || GRIDION_FORBIDDEN_KEYS.has(key) || HPLC1260_FORBIDDEN_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `forbidden key ${JSON.stringify(key)} leaked into world stage at ${path}`,
        { path, key },
      );
    }
    if (UNCONFIRMED_STATE_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `non-confirmed or raw location key ${JSON.stringify(key)} appeared at ${path}`,
        { path, key },
      );
    }
    scanForbiddenKeys(nested, `${path}.${key}`);
  }
}

// Archived references are lookup keys, never URLs to fetch from the local bundle.
const archivedModelUrls = new Map([
  ["chemlab-assets", "agilent_hplc1260.glb"],
  ["chemlab-assets", "radleys_mya4.glb"],
  ["chemlab-derived", "oxford_nanopore_gridion_mk1_ops.glb"],
  ["chemlab-derived", "radleys_mya4_ops.glb"],
  ["labware", "sbs96-standard.glb"],
  ["labware", "stability-vial.glb"],
  ["labware", "vial-2ml.glb"],
].map(([folder, file]) => [`models/${folder}/${file}`, `models/${file}`]));

function normalizePanelModelUrl(modelPath) {
  if (typeof modelPath !== "string" || !modelPath.trim()) return null;
  const trimmed = modelPath.trim();
  const path = trimmed.startsWith("labdojo/panel/")
    ? trimmed.slice("labdojo/panel/".length)
    : trimmed.replace(/^\/+/, "");
  return archivedModelUrls.get(path) ?? path;
}

export function isGridionModelUrl(modelPath) {
  const normalized = normalizePanelModelUrl(modelPath);
  return normalized === GRIDION_MONITOR_MODEL_URL || normalized === GRIDION_MONITOR_OPS_MODEL_URL;
}

export function isHplcModelUrl(modelPath) {
  return normalizePanelModelUrl(modelPath) === HPLC1260_CUSTODY_MODEL_URL;
}

export function isMya4OpsModelUrl(modelPath) {
  const normalized = normalizePanelModelUrl(modelPath);
  if (!normalized) return false;
  const base = normalized.split("/").pop();
  return normalized === MYA4_OPS_MODEL_URL || base === "radleys_mya4_ops.glb";
}

export function isMya4ModelUrl(modelPath) {
  const normalized = normalizePanelModelUrl(modelPath);
  if (!normalized) return false;
  if (normalized === MYA4_CUSTODY_MODEL_URL || normalized === MYA4_OPS_MODEL_URL) return true;
  const base = normalized.split("/").pop() || "";
  return base.startsWith("radleys_mya4") && base.endsWith(".glb");
}

function scanMya4ForbiddenKeys(value, path) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      scanMya4ForbiddenKeys(value[i], `${path}[${i}]`);
    }
    return;
  }
  if (!isPlainObject(value)) return;
  for (const [key, nested] of Object.entries(value)) {
    if (
      MYA4_FORBIDDEN_KEYS.has(key)
      || MYA4_DEVICE_FORBIDDEN_ACCESS_KEYS.has(key)
      || FORBIDDEN_STAGE_LEAK_KEYS.has(key)
    ) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `forbidden non-public or operational Mya 4 key ${JSON.stringify(key)} at ${path}`,
        { path, key },
      );
    }
    scanMya4ForbiddenKeys(nested, `${path}.${key}`);
  }
}

function scanHplcForbiddenKeys(value, path) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      scanHplcForbiddenKeys(value[i], `${path}[${i}]`);
    }
    return;
  }
  if (!isPlainObject(value)) return;
  for (const [key, nested] of Object.entries(value)) {
    if (HPLC1260_FORBIDDEN_KEYS.has(key) || FORBIDDEN_STAGE_LEAK_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `forbidden non-public HPLC key ${JSON.stringify(key)} at ${path}`,
        { path, key },
      );
    }
    scanHplcForbiddenKeys(nested, `${path}.${key}`);
  }
}

function scanGridionForbiddenKeys(value, path) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      scanGridionForbiddenKeys(value[i], `${path}[${i}]`);
    }
    return;
  }
  if (!isPlainObject(value)) return;
  for (const [key, nested] of Object.entries(value)) {
    if (GRIDION_FORBIDDEN_KEYS.has(key)) {
      throw new WorldStageRenderError(
        "ForbiddenStageKey",
        `forbidden non-public GridION key ${JSON.stringify(key)} at ${path}`,
        { path, key },
      );
    }
    scanGridionForbiddenKeys(nested, `${path}.${key}`);
  }
}

export function validateGridionMonitorLayout(layout, context = "layout") {
  if (!isPlainObject(layout)) return [];

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      if (isPlainObject(ref) && isGridionModelUrl(ref.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] cannot bind GridION chassis GLB as a carrier template`,
          { format: fmt },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const [dev, entry] of Object.entries(layout.carrier_model_assets)) {
      if (isPlainObject(entry) && isGridionModelUrl(entry.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_model_assets[${dev}] cannot bind GridION chassis GLB as a carrier template`,
          { device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    const models = isPlainObject(layout.models) ? layout.models : {};
    for (const [dev, entry] of Object.entries(layout.projection_inputs.carrier_model_asset_refs)) {
      const mkey = isPlainObject(entry) && typeof entry.model_key === "string" ? entry.model_key : null;
      const minfo = mkey && isPlainObject(models[mkey]) ? models[mkey] : null;
      if (minfo && isGridionModelUrl(minfo.path)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind GridION chassis GLB`,
          { device: dev },
        );
      }
    }
  }

  const rawDevices = isPlainObject(layout.devices) ? layout.devices : {};
  const gridionIds = [];
  for (const devId of Object.keys(rawDevices).sort()) {
    const dev = rawDevices[devId];
    if (!isPlainObject(dev) || dev.asset !== GRIDION_MONITOR_ASSET_ID) continue;
    requireNonEmptyString(devId, `${context}.devices key`);
    scanGridionForbiddenKeys(dev, `${context}.devices[${devId}]`);
    for (const key of Object.keys(dev)) {
      if (!GRIDION_LAYOUT_DEVICE_ALLOWED_KEYS.has(key)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}] contains unsupported GridION field ${JSON.stringify(key)}`,
          { device: devId, key },
        );
      }
    }
    if (dev.position_m !== undefined) {
      requireFiniteVec3(dev.position_m, `${context}.devices[${devId}].position_m`);
    }
    if (dev.yaw_rad !== undefined) {
      requireFiniteNumber(dev.yaw_rad, `${context}.devices[${devId}].yaw_rad`);
    }
    for (const axisKey of ["up_axis", "native_up_axis"]) {
      if (dev[axisKey] !== undefined && dev[axisKey] !== null && dev[axisKey] !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].${axisKey} must remain native Y-up`,
          { device: devId, axis: dev[axisKey] },
        );
      }
    }
    if (dev.view !== undefined && dev.view !== null) {
      if (!isPlainObject(dev.view)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].view must be an object`, { device: devId });
      }
      if (normalizePanelModelUrl(dev.view.model) !== GRIDION_MONITOR_MODEL_URL) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.model must resolve to ${GRIDION_MONITOR_MODEL_URL}`,
          { device: devId, model: dev.view.model },
        );
      }
      if (dev.view.up_axis !== undefined && dev.view.up_axis !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].view.up_axis must remain native Y-up`,
          { device: devId, up_axis: dev.view.up_axis },
        );
      }
      for (const badKey of GRIDION_FORBIDDEN_VIEW_KEYS) {
        if (Object.prototype.hasOwnProperty.call(dev.view, badKey)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].view forbids operational binding key ${JSON.stringify(badKey)}`,
            { device: devId, key: badKey },
          );
        }
      }
    }
    if (dev.empty_monitor !== undefined && dev.empty_monitor !== null) {
      const mon = dev.empty_monitor;
      if (!isPlainObject(mon)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor must be an object`, { device: devId });
      }
      for (const key of Object.keys(mon)) {
        if (!GRIDION_EMPTY_MONITOR_ALLOWED_KEYS.has(key)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].empty_monitor contains unsupported key ${JSON.stringify(key)}`,
            { device: devId, key },
          );
        }
      }
      if (mon.mode !== undefined && mon.mode !== GRIDION_MONITOR_HANDOFF_MODE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.mode is invalid`, { device: devId });
      }
      if (mon.state !== GRIDION_MONITOR_STATE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.state must be 'idle'`, { device: devId });
      }
      if (
        !Array.isArray(mon.slots)
        || mon.slots.length !== GRIDION_MONITOR_SLOT_IDS.length
        || mon.slots.some((slotId, idx) => slotId !== GRIDION_MONITOR_SLOT_IDS[idx])
      ) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.slots must equal X1..X5`, { device: devId });
      }
      if (!isPlainObject(mon.slot_states)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.slot_states must be an object`, { device: devId });
      }
      const stateKeys = Object.keys(mon.slot_states).sort();
      if (
        stateKeys.length !== GRIDION_MONITOR_SLOT_IDS.length
        || stateKeys.some((k, idx) => k !== GRIDION_MONITOR_SLOT_IDS[idx] || mon.slot_states[k] !== GRIDION_MONITOR_STATE)
      ) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.slot_states must be idle for X1..X5`, { device: devId });
      }
      if (mon.unmapped_logical_slots !== undefined && mon.unmapped_logical_slots !== true) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_monitor.unmapped_logical_slots must be true`, { device: devId });
      }
    }
    gridionIds.push(devId);
  }

  if (!gridionIds.length) return [];
  const gset = new Set(gridionIds);

  if (isPlainObject(layout.device_internal_meshes)) {
    for (const devId of gridionIds) {
      const declared = Array.isArray(layout.device_internal_meshes[devId]) ? new Set(layout.device_internal_meshes[devId]) : new Set();
      const missing = GRIDION_INTERNAL_MESHES.filter((node) => !declared.has(node));
      if (missing.length) {
        throw new WorldStageRenderError(
          "DuplicateInternalMesh",
          `${context}.device_internal_meshes[${devId}] missing permanent GridION meshes`,
          { device: devId, missing },
        );
      }
    }
  }

  if (isPlainObject(layout.ports)) {
    for (const [portId, port] of Object.entries(layout.ports)) {
      if (gridionIds.some((devId) => portId === devId || portId.startsWith(`${devId}.`))) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] forbids forged 3D port on read-only GridION monitor`,
          { port_id: portId },
        );
      }
      if (isPlainObject(port) && typeof port.device === "string" && gset.has(port.device)) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] cannot bind to read-only GridION device ${JSON.stringify(port.device)}`,
          { port_id: portId, device: port.device },
        );
      }
    }
  }

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      const dev = isPlainObject(ref) && typeof ref.device === "string" ? ref.device.trim() : "";
      if (isHostedLayoutDevice(dev, layout)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] must use an independent standalone asset`,
          { format: fmt, device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const dev of Object.keys(layout.carrier_model_assets)) {
      if (gset.has(dev)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_model_assets[${dev}] cannot bind carrier template to GridION chassis`,
          { device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    for (const dev of Object.keys(layout.projection_inputs.carrier_model_asset_refs)) {
      if (gset.has(dev)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind carrier template to GridION chassis`,
          { device: dev },
        );
      }
    }
  }

  return gridionIds;
}

export function validateGridionStageAgreement(worldStage, layout, validated = null) {
  const gridionIds = validateGridionMonitorLayout(layout, "layout");
  if (!gridionIds.length) return [];
  const gset = new Set(gridionIds);
  const stageCheck = validated || validateWorldStageProjection(worldStage, {
    layoutInternalMeshes: layout?.device_internal_meshes ?? null,
  });

  for (const devId of gridionIds) {
    const locked = new Set(stageCheck.internalMeshes?.[devId] || []);
    const missing = GRIDION_INTERNAL_MESHES.filter((node) => !locked.has(node));
    if (missing.length) {
      throw new WorldStageRenderError(
        "DuplicateInternalMesh",
        `world_stage.device_internal_meshes[${devId}] missing permanent GridION meshes`,
        { device: devId, missing },
      );
    }
  }

  for (const [portId, port] of Object.entries(worldStage.ports || {})) {
    if (gset.has(port.device) || (Array.isArray(port.slot) && gset.has(port.slot[0]))) {
      throw new WorldStageRenderError(
        "UnmeasuredSlotMapping",
        `world_stage.ports[${portId}] forbids forged GridION port`,
        { port_id: portId },
      );
    }
  }
  for (const devId of gridionIds) {
    if (Object.prototype.hasOwnProperty.call(worldStage.device_native_meshes || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_native_meshes cannot include read-only GridION device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(worldStage.device_mesh_state || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_mesh_state cannot include read-only GridION device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  for (const [cid, carrier] of Object.entries(worldStage.carriers || {})) {
    if (
      (Array.isArray(carrier.slot) && gset.has(carrier.slot[0]))
      || (isPlainObject(carrier.visual) && gset.has(carrier.visual.device))
    ) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] cannot occupy or bind to read-only GridION chassis`,
        { carrier_id: cid },
      );
    }
    if (carrier.visual?.kind === "glb_node" && isHostedLayoutDevice(carrier.visual.device, layout)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] must use an independent standalone asset`,
        { carrier_id: cid },
      );
    }
  }

  const slotsByDevice = new Map(gridionIds.map((devId) => [devId, []]));
  for (const entry of stageCheck.unmappedSlots || []) {
    const devId = entry.slot[0];
    if (!gset.has(devId)) continue;
    if (entry.carrier_id !== null) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `read-only GridION slot ${devId}.${entry.slot[1]} cannot be occupied`,
        { device: devId, slot: entry.slot },
      );
    }
    if (entry.reason !== "unmapped_slot") {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `read-only GridION slot ${devId}.${entry.slot[1]} must report reason='unmapped_slot'`,
        { device: devId, slot: entry.slot, reason: entry.reason },
      );
    }
    slotsByDevice.get(devId).push(entry.slot[1]);
  }

  for (const devId of gridionIds) {
    const seen = slotsByDevice.get(devId).slice().sort();
    if (
      seen.length !== GRIDION_MONITOR_SLOT_IDS.length
      || seen.some((slotId, idx) => slotId !== GRIDION_MONITOR_SLOT_IDS[idx])
    ) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.unmapped_slots for GridION device ${JSON.stringify(devId)} must cover exact empty slots X1..X5`,
        { device: devId, slots: seen },
      );
    }
  }

  return gridionIds;
}

export function validateHplcCustodyLayout(layout, context = "layout") {
  if (!isPlainObject(layout)) return [];

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      if (isPlainObject(ref) && (isHplcModelUrl(ref.model) || ref.node === HPLC1260_PREVIEW_LABWARE_NODE)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] cannot bind agilent_hplc1260 chassis or showcase prop as a carrier template`,
          { format: fmt },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const [dev, entry] of Object.entries(layout.carrier_model_assets)) {
      if (isPlainObject(entry) && (isHplcModelUrl(entry.model) || entry.node === HPLC1260_PREVIEW_LABWARE_NODE)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_model_assets[${dev}] cannot bind agilent_hplc1260 chassis or showcase prop`,
          { device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    const models = isPlainObject(layout.models) ? layout.models : {};
    for (const [dev, entry] of Object.entries(layout.projection_inputs.carrier_model_asset_refs)) {
      if (isPlainObject(entry) && entry.node === HPLC1260_PREVIEW_LABWARE_NODE) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind showcase prop`,
          { device: dev },
        );
      }
      const mkey = isPlainObject(entry) && typeof entry.model_key === "string" ? entry.model_key : null;
      const minfo = mkey && isPlainObject(models[mkey]) ? models[mkey] : null;
      if (minfo && isHplcModelUrl(minfo.path)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind agilent_hplc1260 chassis GLB`,
          { device: dev },
        );
      }
    }
  }

  const rawDevices = isPlainObject(layout.devices) ? layout.devices : {};
  const hplcIds = [];
  for (const devId of Object.keys(rawDevices).sort()) {
    const dev = rawDevices[devId];
    if (!isPlainObject(dev) || dev.asset !== HPLC1260_CUSTODY_ASSET_ID) continue;
    requireNonEmptyString(devId, `${context}.devices key`);
    scanHplcForbiddenKeys(dev, `${context}.devices[${devId}]`);
    for (const key of Object.keys(dev)) {
      if (!HPLC1260_LAYOUT_DEVICE_ALLOWED_KEYS.has(key)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}] contains unsupported HPLC field ${JSON.stringify(key)}`,
          { device: devId, key },
        );
      }
    }
    if (dev.position_m !== undefined) {
      requireFiniteVec3(dev.position_m, `${context}.devices[${devId}].position_m`);
    }
    if (dev.yaw_rad !== undefined) {
      requireFiniteNumber(dev.yaw_rad, `${context}.devices[${devId}].yaw_rad`);
    }
    for (const axisKey of ["up_axis", "native_up_axis"]) {
      if (dev[axisKey] !== undefined && dev[axisKey] !== null && dev[axisKey] !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].${axisKey} must remain native Y-up`,
          { device: devId, axis: dev[axisKey] },
        );
      }
    }
    if (dev.view !== undefined && dev.view !== null) {
      if (!isPlainObject(dev.view)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].view must be an object`, { device: devId });
      }
      if (normalizePanelModelUrl(dev.view.model) !== HPLC1260_CUSTODY_MODEL_URL) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.model must resolve to ${HPLC1260_CUSTODY_MODEL_URL}`,
          { device: devId, model: dev.view.model },
        );
      }
      if (dev.view.up_axis !== undefined && dev.view.up_axis !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].view.up_axis must remain native Y-up`,
          { device: devId, up_axis: dev.view.up_axis },
        );
      }
      if (dev.view.preview_labware_node !== HPLC1260_PREVIEW_LABWARE_NODE) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.preview_labware_node must remain ${JSON.stringify(HPLC1260_PREVIEW_LABWARE_NODE)} to keep the showcase prop hidden`,
          { device: devId, preview_labware_node: dev.view.preview_labware_node },
        );
      }
      for (const badKey of HPLC1260_FORBIDDEN_VIEW_KEYS) {
        if (Object.prototype.hasOwnProperty.call(dev.view, badKey)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].view forbids operational binding key ${JSON.stringify(badKey)}`,
            { device: devId, key: badKey },
          );
        }
      }
    }
    if (dev.empty_custody !== undefined && dev.empty_custody !== null) {
      const cust = dev.empty_custody;
      if (!isPlainObject(cust)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody must be an object`, { device: devId });
      }
      for (const key of Object.keys(cust)) {
        if (!HPLC1260_EMPTY_CUSTODY_ALLOWED_KEYS.has(key)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].empty_custody contains unsupported key ${JSON.stringify(key)}`,
            { device: devId, key },
          );
        }
      }
      if (cust.mode !== undefined && cust.mode !== HPLC1260_CUSTODY_HANDOFF_MODE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.mode is invalid`, { device: devId });
      }
      if (cust.state !== undefined && cust.state !== HPLC1260_CUSTODY_STATE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.state must be 'idle'`, { device: devId });
      }
      if (cust.slot_count !== undefined && cust.slot_count !== HPLC1260_SLOT_COUNT) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.slot_count must be 132`, { device: devId });
      }
      if (
        cust.slot_range !== undefined
        && (!Array.isArray(cust.slot_range) || cust.slot_range.length !== 2 || cust.slot_range[0] !== "1" || cust.slot_range[1] !== "132")
      ) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.slot_range must equal ['1', '132']`, { device: devId });
      }
      if (
        cust.accepted_formats !== undefined
        && (!Array.isArray(cust.accepted_formats) || cust.accepted_formats.length !== 1 || cust.accepted_formats[0] !== "vial_2ml")
      ) {
        throw new WorldStageRenderError("CarrierFormatMismatch", `${context}.devices[${devId}].empty_custody.accepted_formats must equal ['vial_2ml']`, { device: devId });
      }
      if (cust.unmapped_logical_slots !== undefined && cust.unmapped_logical_slots !== true) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.unmapped_logical_slots must be true`, { device: devId });
      }
      if (cust.showcase_vial_hidden !== undefined && cust.showcase_vial_hidden !== true) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.showcase_vial_hidden must be true`, { device: devId });
      }
    }
    hplcIds.push(devId);
  }

  if (!hplcIds.length) return [];
  const hset = new Set(hplcIds);
  const models = isPlainObject(layout.models) ? layout.models : {};
  const isStandaloneLabware = (device, model) => {
    if (isHostedLayoutDevice(device, layout) || !Object.hasOwn(STANDALONE_CARRIER_ASSETS, device)) return false;
    return model === undefined || model === null
      || normalizePanelModelUrl(model) === STANDALONE_CARRIER_ASSETS[device].model;
  };

  if (isPlainObject(layout.device_internal_meshes)) {
    for (const devId of hplcIds) {
      const declared = Array.isArray(layout.device_internal_meshes[devId]) ? new Set(layout.device_internal_meshes[devId]) : new Set();
      const missing = HPLC1260_INTERNAL_MESHES.filter((node) => !declared.has(node));
      if (missing.length) {
        throw new WorldStageRenderError(
          "DuplicateInternalMesh",
          `${context}.device_internal_meshes[${devId}] missing permanent HPLC internal meshes`,
          { device: devId, missing },
        );
      }
    }
  }

  if (isPlainObject(layout.ports)) {
    for (const [portId, port] of Object.entries(layout.ports)) {
      if (hplcIds.some((devId) => portId === devId || portId.startsWith(`${devId}.`))) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] forbids forged 3D port on unmapped HPLC logical tray`,
          { port_id: portId },
        );
      }
      if (isPlainObject(port) && typeof port.device === "string" && hset.has(port.device)) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] cannot bind to unmapped HPLC device ${JSON.stringify(port.device)}`,
          { port_id: portId, device: port.device },
        );
      }
      if (isPlainObject(port) && port.device_mesh_node === HPLC1260_PREVIEW_LABWARE_NODE) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.ports[${portId}] cannot bind static showcase prop ${JSON.stringify(HPLC1260_PREVIEW_LABWARE_NODE)}`,
          { port_id: portId },
        );
      }
    }
  }

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      const dev = isPlainObject(ref) && typeof ref.device === "string" ? ref.device.trim() : "";
      const node = isPlainObject(ref) && typeof ref.node === "string" ? ref.node.trim() : "";
      if (!isStandaloneLabware(dev, ref?.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] must use an independent standalone asset`,
          { format: fmt, device: dev },
        );
      }
      if (fmt === "vial_2ml" && (dev !== "labware_vial_2ml" || node !== "vial_2ml")) {
        throw new WorldStageRenderError(
          dev === "labware_stability_vial" || dev === "labware_sbs96_standard" ? "CarrierFormatMismatch" : "InvalidStageSchema",
          `${context}.carrier_models[vial_2ml] must bind independent labware_vial_2ml::vial_2ml`,
          { format: fmt, device: dev, node },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const [dev, entry] of Object.entries(layout.carrier_model_assets)) {
      if (!isStandaloneLabware(dev, entry?.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_model_assets[${dev}] must use an independent standalone asset`,
          { device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    for (const [dev, entry] of Object.entries(layout.projection_inputs.carrier_model_asset_refs)) {
      if (!isStandaloneLabware(dev, models[entry?.model_key]?.path)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] must use an independent standalone asset`,
          { device: dev },
        );
      }
    }
  }

  return hplcIds;
}

export function validateHplcStageAgreement(worldStage, layout, validated = null) {
  const hplcIds = validateHplcCustodyLayout(layout, "layout");
  if (!hplcIds.length) return [];
  const hset = new Set(hplcIds);
  const stageCheck = validated || validateWorldStageProjection(worldStage, {
    layoutInternalMeshes: layout?.device_internal_meshes ?? null,
  });

  for (const devId of hplcIds) {
    const locked = new Set(stageCheck.internalMeshes?.[devId] || []);
    const missing = HPLC1260_INTERNAL_MESHES.filter((node) => !locked.has(node));
    if (missing.length) {
      throw new WorldStageRenderError(
        "DuplicateInternalMesh",
        `world_stage.device_internal_meshes[${devId}] missing permanent HPLC internal meshes`,
        { device: devId, missing },
      );
    }
  }

  for (const [portId, port] of Object.entries(worldStage.ports || {})) {
    if (
      hset.has(port.device)
      || (Array.isArray(port.slot) && hset.has(port.slot[0]))
      || port.device_mesh_node === HPLC1260_PREVIEW_LABWARE_NODE
    ) {
      throw new WorldStageRenderError(
        "UnmeasuredSlotMapping",
        `world_stage.ports[${portId}] forbids forged HPLC port`,
        { port_id: portId },
      );
    }
  }
  for (const devId of hplcIds) {
    if (Object.prototype.hasOwnProperty.call(worldStage.device_native_meshes || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_native_meshes cannot include custody-only HPLC device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(worldStage.device_mesh_state || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_mesh_state cannot include custody-only HPLC device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  const mappedCarrierIds = new Set(Object.keys(worldStage.carriers || {}));
  for (const [cid, carrier] of Object.entries(worldStage.carriers || {})) {
    if (
      (Array.isArray(carrier.slot) && hset.has(carrier.slot[0]))
      || (isPlainObject(carrier.visual) && (hset.has(carrier.visual.device) || carrier.visual.node === HPLC1260_PREVIEW_LABWARE_NODE))
    ) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] cannot occupy or bind to HPLC chassis or showcase prop`,
        { carrier_id: cid },
      );
    }
    if (carrier.visual?.kind === "glb_node" && isHostedLayoutDevice(carrier.visual.device, layout)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] must use an independent standalone asset`,
        { carrier_id: cid },
      );
    }
  }

  const slotsByDevice = new Map(hplcIds.map((devId) => [devId, new Set()]));
  const occupiedUnmappedCarriers = new Set();
  for (const entry of stageCheck.unmappedSlots || []) {
    const devId = entry.slot[0];
    if (!hset.has(devId)) continue;
    const slotId = entry.slot[1];
    if (!HPLC1260_SLOT_ID_SET.has(slotId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `unmapped HPLC slot ${devId}.${slotId} is outside numbered tray slots 1..132`,
        { device: devId, slot: entry.slot },
      );
    }
    if (entry.reason !== "unmapped_slot") {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `unmapped HPLC slot ${devId}.${slotId} must report reason='unmapped_slot'`,
        { device: devId, slot: entry.slot, reason: entry.reason },
      );
    }
    const devSeen = slotsByDevice.get(devId);
    if (devSeen.has(slotId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `duplicate unmapped HPLC slot entry ${devId}.${slotId}`,
        { device: devId, slot: entry.slot },
      );
    }
    devSeen.add(slotId);
    if (entry.carrier_id !== null) {
      if (mappedCarrierIds.has(entry.carrier_id) || occupiedUnmappedCarriers.has(entry.carrier_id)) {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `carrier ${JSON.stringify(entry.carrier_id)} cannot simultaneously occupy mapped stage and/or multiple HPLC slots`,
          { carrier_id: entry.carrier_id, slot: entry.slot },
        );
      }
      occupiedUnmappedCarriers.add(entry.carrier_id);
    }
  }

  for (const devId of hplcIds) {
    const seen = slotsByDevice.get(devId);
    if (seen.size !== HPLC1260_SLOT_COUNT) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.unmapped_slots for HPLC device ${JSON.stringify(devId)} must cover exact 132 slots 1..132 (got ${seen.size})`,
        { device: devId, count: seen.size },
      );
    }
  }

  return hplcIds;
}

export function validateMya4CustodyLayout(layout, context = "layout") {
  if (!isPlainObject(layout)) return [];

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      if (fmt === MYA4_VESSEL_10ML_FORMAT) {
        throw new WorldStageRenderError(
          "CarrierFormatMismatch",
          `${context}.carrier_models[${fmt}] is forbidden: no standalone 10 mL Mya 4 vessel GLB exists; use neutral placeholder only`,
          { format: fmt },
        );
      }
      if (isPlainObject(ref) && (isMya4ModelUrl(ref.model) || MYA4_FORBIDDEN_PROP_NODE_SET.has(ref.node))) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] cannot bind radleys_mya4 GLB or baked zone prop as a carrier template`,
          { format: fmt },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const [dev, entry] of Object.entries(layout.carrier_model_assets)) {
      if (isPlainObject(entry)) {
        if (entry.carrier_format === MYA4_VESSEL_10ML_FORMAT) {
          throw new WorldStageRenderError(
            "CarrierFormatMismatch",
            `${context}.carrier_model_assets[${dev}] cannot register a substitute GLB for ${MYA4_VESSEL_10ML_FORMAT}`,
            { device: dev, format: MYA4_VESSEL_10ML_FORMAT },
          );
        }
        if (isMya4ModelUrl(entry.model) || MYA4_FORBIDDEN_PROP_NODE_SET.has(entry.node)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.carrier_model_assets[${dev}] cannot bind radleys_mya4 GLB or baked zone prop`,
            { device: dev },
          );
        }
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    const models = isPlainObject(layout.models) ? layout.models : {};
    for (const [dev, entry] of Object.entries(layout.projection_inputs.carrier_model_asset_refs)) {
      if (isPlainObject(entry) && MYA4_FORBIDDEN_PROP_NODE_SET.has(entry.node)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind Mya 4 baked zone prop`,
          { device: dev },
        );
      }
      const mkey = isPlainObject(entry) && typeof entry.model_key === "string" ? entry.model_key : null;
      const minfo = mkey && isPlainObject(models[mkey]) ? models[mkey] : null;
      if (minfo) {
        if (minfo.carrier_format === MYA4_VESSEL_10ML_FORMAT) {
          throw new WorldStageRenderError(
            "CarrierFormatMismatch",
            `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot register a substitute GLB for ${MYA4_VESSEL_10ML_FORMAT}`,
            { device: dev, format: MYA4_VESSEL_10ML_FORMAT },
          );
        }
        if (isMya4ModelUrl(minfo.path)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.projection_inputs.carrier_model_asset_refs[${dev}] cannot bind radleys_mya4 GLB`,
            { device: dev },
          );
        }
      }
    }
  }

  const rawDevices = isPlainObject(layout.devices) ? layout.devices : {};
  const mya4Ids = [];
  for (const devId of Object.keys(rawDevices).sort()) {
    const dev = rawDevices[devId];
    if (!isPlainObject(dev) || dev.asset !== MYA4_CUSTODY_ASSET_ID) continue;
    requireNonEmptyString(devId, `${context}.devices key`);
    scanMya4ForbiddenKeys(dev, `${context}.devices[${devId}]`);
    for (const key of Object.keys(dev)) {
      if (!MYA4_LAYOUT_DEVICE_ALLOWED_KEYS.has(key)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}] contains unsupported Mya 4 field ${JSON.stringify(key)}`,
          { device: devId, key },
        );
      }
    }
    if (dev.position_m !== undefined) {
      requireFiniteVec3(dev.position_m, `${context}.devices[${devId}].position_m`);
    }
    if (dev.yaw_rad !== undefined) {
      requireFiniteNumber(dev.yaw_rad, `${context}.devices[${devId}].yaw_rad`);
    }
    for (const axisKey of ["up_axis", "native_up_axis"]) {
      if (dev[axisKey] !== undefined && dev[axisKey] !== null && dev[axisKey] !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].${axisKey} must remain native Y-up`,
          { device: devId, axis: dev[axisKey] },
        );
      }
    }
    if (dev.view !== undefined && dev.view !== null) {
      if (!isPlainObject(dev.view)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].view must be an object`, { device: devId });
      }
      if (isMya4OpsModelUrl(dev.view.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.model forbids derived operational model ${MYA4_OPS_MODEL_URL}`,
          { device: devId, model: dev.view.model },
        );
      }
      if (normalizePanelModelUrl(dev.view.model) !== MYA4_CUSTODY_MODEL_URL) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.model must resolve to ${MYA4_CUSTODY_MODEL_URL}`,
          { device: devId, model: dev.view.model },
        );
      }
      if (dev.view.up_axis !== undefined && dev.view.up_axis !== "Y") {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `${context}.devices[${devId}].view.up_axis must remain native Y-up`,
          { device: devId, up_axis: dev.view.up_axis },
        );
      }
      if (dev.view.preview_labware_node !== MYA4_PREVIEW_LABWARE_NODE) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.devices[${devId}].view.preview_labware_node must remain ${JSON.stringify(MYA4_PREVIEW_LABWARE_NODE)}`,
          { device: devId, preview_labware_node: dev.view.preview_labware_node },
        );
      }
      for (const badKey of MYA4_FORBIDDEN_VIEW_KEYS) {
        if (Object.prototype.hasOwnProperty.call(dev.view, badKey)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].view forbids operational binding key ${JSON.stringify(badKey)}`,
            { device: devId, key: badKey },
          );
        }
      }
    }
    if (dev.empty_custody !== undefined && dev.empty_custody !== null) {
      const cust = dev.empty_custody;
      if (!isPlainObject(cust)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody must be an object`, { device: devId });
      }
      for (const key of Object.keys(cust)) {
        if (!MYA4_EMPTY_CUSTODY_ALLOWED_KEYS.has(key)) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].empty_custody contains unsupported key ${JSON.stringify(key)}`,
            { device: devId, key },
          );
        }
      }
      if (cust.mode !== undefined && cust.mode !== MYA4_CUSTODY_HANDOFF_MODE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.mode is invalid`, { device: devId });
      }
      if (cust.state !== undefined && cust.state !== MYA4_CUSTODY_STATE) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.state must be 'idle'`, { device: devId });
      }
      if (cust.slot_count !== undefined && cust.slot_count !== MYA4_SLOT_COUNT) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.slot_count must be 4`, { device: devId });
      }
      if (
        cust.slot_names !== undefined
        && (!Array.isArray(cust.slot_names) || cust.slot_names.length !== MYA4_SLOT_COUNT
          || cust.slot_names.some((sid, idx) => sid !== MYA4_SLOT_IDS[idx]))
      ) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.slot_names must equal ['1','2','3','4']`, { device: devId });
      }
      if (
        cust.accepted_formats !== undefined
        && (!Array.isArray(cust.accepted_formats) || cust.accepted_formats.length !== 1 || cust.accepted_formats[0] !== MYA4_VESSEL_10ML_FORMAT)
      ) {
        throw new WorldStageRenderError("CarrierFormatMismatch", `${context}.devices[${devId}].empty_custody.accepted_formats must equal ['mya_vessel_10ml']`, { device: devId });
      }
      if (cust.unmapped_logical_slots !== undefined && cust.unmapped_logical_slots !== true) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.unmapped_logical_slots must be true`, { device: devId });
      }
      if (cust.standalone_carrier_model_available !== undefined && cust.standalone_carrier_model_available !== false) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.standalone_carrier_model_available must be false`, { device: devId });
      }
      if (cust.bench_visual_policy !== undefined && cust.bench_visual_policy !== MYA4_BENCH_VISUAL_POLICY) {
        throw new WorldStageRenderError("InvalidStageSchema", `${context}.devices[${devId}].empty_custody.bench_visual_policy must be 'placeholder_only'`, { device: devId });
      }
      if (cust.hidden_showcase_nodes !== undefined) {
        if (
          !Array.isArray(cust.hidden_showcase_nodes)
          || cust.hidden_showcase_nodes.length !== MYA4_HIDDEN_SHOWCASE_NODES.length
          || new Set(cust.hidden_showcase_nodes).size !== MYA4_HIDDEN_SHOWCASE_NODES.length
          || cust.hidden_showcase_nodes.some((n) => !MYA4_HIDDEN_SHOWCASE_NODE_SET.has(n))
        ) {
          throw new WorldStageRenderError(
            "InvalidStageSchema",
            `${context}.devices[${devId}].empty_custody.hidden_showcase_nodes must declare exact 20 baked Mya 4 zone nodes`,
            { device: devId },
          );
        }
      }
    }
    mya4Ids.push(devId);
  }

  if (!mya4Ids.length) return [];
  const mset = new Set(mya4Ids);
  const models = isPlainObject(layout.models) ? layout.models : {};
  const isStandaloneLabware = (device, model) => {
    if (isHostedLayoutDevice(device, layout) || !Object.hasOwn(STANDALONE_CARRIER_ASSETS, device)) return false;
    return model === undefined || model === null
      || normalizePanelModelUrl(model) === STANDALONE_CARRIER_ASSETS[device].model;
  };

  if (isPlainObject(layout.device_internal_meshes)) {
    for (const devId of mya4Ids) {
      const declared = Array.isArray(layout.device_internal_meshes[devId]) ? new Set(layout.device_internal_meshes[devId]) : new Set();
      const missing = MYA4_INTERNAL_MESHES.filter((node) => !declared.has(node));
      if (missing.length) {
        throw new WorldStageRenderError(
          "DuplicateInternalMesh",
          `${context}.device_internal_meshes[${devId}] missing permanent Mya 4 internal meshes`,
          { device: devId, missing },
        );
      }
    }
  }

  if (isPlainObject(layout.ports)) {
    for (const [portId, port] of Object.entries(layout.ports)) {
      if (mya4Ids.some((devId) => portId === devId || portId.startsWith(`${devId}.`))) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] forbids forged 3D port on unmapped Mya 4 logical zone`,
          { port_id: portId },
        );
      }
      if (isPlainObject(port) && typeof port.device === "string" && mset.has(port.device)) {
        throw new WorldStageRenderError(
          "UnmeasuredSlotMapping",
          `${context}.ports[${portId}] cannot bind to unmapped Mya 4 device ${JSON.stringify(port.device)}`,
          { port_id: portId, device: port.device },
        );
      }
      if (isPlainObject(port) && MYA4_FORBIDDEN_PROP_NODE_SET.has(port.device_mesh_node)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.ports[${portId}] cannot bind Mya 4 baked zone prop or ops node`,
          { port_id: portId },
        );
      }
    }
  }

  if (isPlainObject(layout.carrier_models)) {
    for (const [fmt, ref] of Object.entries(layout.carrier_models)) {
      const dev = isPlainObject(ref) && typeof ref.device === "string" ? ref.device.trim() : "";
      if (!isStandaloneLabware(dev, ref?.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_models[${fmt}] must use an independent standalone asset`,
          { format: fmt, device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const [dev, entry] of Object.entries(layout.carrier_model_assets)) {
      if (!isStandaloneLabware(dev, entry?.model)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.carrier_model_assets[${dev}] must use an independent standalone asset`,
          { device: dev },
        );
      }
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    for (const [dev, entry] of Object.entries(layout.projection_inputs.carrier_model_asset_refs)) {
      if (!isStandaloneLabware(dev, models[entry?.model_key]?.path)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `${context}.projection_inputs.carrier_model_asset_refs[${dev}] must use an independent standalone asset`,
          { device: dev },
        );
      }
    }
  }

  return mya4Ids;
}

export function validateMya4StageAgreement(worldStage, layout, validated = null) {
  const mya4Ids = validateMya4CustodyLayout(layout, "layout");
  if (!mya4Ids.length) return [];
  const mset = new Set(mya4Ids);
  const stageCheck = validated || validateWorldStageProjection(worldStage, {
    layoutInternalMeshes: layout?.device_internal_meshes ?? null,
  });

  for (const devId of mya4Ids) {
    const locked = new Set(stageCheck.internalMeshes?.[devId] || []);
    const missing = MYA4_INTERNAL_MESHES.filter((node) => !locked.has(node));
    if (missing.length) {
      throw new WorldStageRenderError(
        "DuplicateInternalMesh",
        `world_stage.device_internal_meshes[${devId}] missing permanent Mya 4 internal meshes`,
        { device: devId, missing },
      );
    }
  }

  for (const [portId, port] of Object.entries(worldStage.ports || {})) {
    if (
      mset.has(port.device)
      || (Array.isArray(port.slot) && mset.has(port.slot[0]))
      || MYA4_FORBIDDEN_PROP_NODE_SET.has(port.device_mesh_node)
    ) {
      throw new WorldStageRenderError(
        "UnmeasuredSlotMapping",
        `world_stage.ports[${portId}] forbids forged Mya 4 port`,
        { port_id: portId },
      );
    }
  }
  for (const devId of mya4Ids) {
    if (Object.prototype.hasOwnProperty.call(worldStage.device_native_meshes || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_native_meshes cannot include custody-only Mya 4 device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
    if (Object.prototype.hasOwnProperty.call(worldStage.device_mesh_state || {}, devId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.device_mesh_state cannot include custody-only Mya 4 device ${JSON.stringify(devId)}`,
        { device: devId },
      );
    }
  }
  const mappedCarrierIds = new Set(Object.keys(worldStage.carriers || {}));
  for (const [cid, carrier] of Object.entries(worldStage.carriers || {})) {
    if (
      (Array.isArray(carrier.slot) && mset.has(carrier.slot[0]))
      || (
        isPlainObject(carrier.visual)
        && (
          mset.has(carrier.visual.device)
          || MYA4_FORBIDDEN_PROP_NODE_SET.has(carrier.visual.node)
          || isMya4ModelUrl(carrier.visual.model)
        )
      )
    ) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] cannot occupy or bind to Mya 4 chassis or baked zone prop`,
        { carrier_id: cid },
      );
    }
    if (carrier.format === MYA4_VESSEL_10ML_FORMAT) {
      if (
        !isPlainObject(carrier.visual)
        || carrier.visual.kind !== "placeholder"
        || carrier.visual.format !== MYA4_VESSEL_10ML_FORMAT
        || typeof carrier.visual.reason !== "string"
        || !carrier.visual.reason.trim()
      ) {
        throw new WorldStageRenderError(
          "CarrierFormatMismatch",
          `world_stage.carriers[${cid}] (${MYA4_VESSEL_10ML_FORMAT}) must render strictly via neutral placeholder visual`,
          { carrier_id: cid, format: carrier.format },
        );
      }
    } else if (
      carrier.visual?.kind === "glb_node"
      && (isHostedLayoutDevice(carrier.visual.device, layout) || !Object.hasOwn(STANDALONE_CARRIER_ASSETS, carrier.visual.device))
    ) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.carriers[${cid}] must use an independent standalone asset`,
        { carrier_id: cid },
      );
    }
  }

  const unmappedSlots = stageCheck.unmappedSlots || [];
  const unmappedCarrierCounts = new Map();
  for (const { carrier_id: carrierId } of unmappedSlots) {
    if (carrierId !== null) {
      unmappedCarrierCounts.set(carrierId, (unmappedCarrierCounts.get(carrierId) ?? 0) + 1);
    }
  }
  const slotsByDevice = new Map(mya4Ids.map((devId) => [devId, new Set()]));
  for (const entry of unmappedSlots) {
    const devId = entry.slot[0];
    if (!mset.has(devId)) continue;
    const slotId = entry.slot[1];
    if (!MYA4_SLOT_ID_SET.has(slotId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `unmapped Mya 4 slot ${devId}.${slotId} is outside numbered zone slots 1..4`,
        { device: devId, slot: entry.slot },
      );
    }
    if (entry.reason !== "unmapped_slot") {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `unmapped Mya 4 slot ${devId}.${slotId} must report reason='unmapped_slot'`,
        { device: devId, slot: entry.slot, reason: entry.reason },
      );
    }
    const devSeen = slotsByDevice.get(devId);
    if (devSeen.has(slotId)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `duplicate unmapped Mya 4 slot entry ${devId}.${slotId}`,
        { device: devId, slot: entry.slot },
      );
    }
    devSeen.add(slotId);
    if (
      entry.carrier_id !== null
      && (mappedCarrierIds.has(entry.carrier_id) || unmappedCarrierCounts.get(entry.carrier_id) > 1)
    ) {
      throw new WorldStageRenderError(
        "DuplicateMeshOwner",
        `carrier ${JSON.stringify(entry.carrier_id)} occupies a Mya 4 zone and another world slot`,
        { carrier_id: entry.carrier_id, slot: entry.slot },
      );
    }
  }

  for (const devId of mya4Ids) {
    const seen = slotsByDevice.get(devId);
    if (seen.size !== MYA4_SLOT_COUNT) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage.unmapped_slots for Mya 4 device ${JSON.stringify(devId)} must cover exact 4 zones 1..4 (got ${seen.size})`,
        { device: devId, count: seen.size },
      );
    }
  }

  return mya4Ids;
}

export function hasWorldStageProjection(state) {
  return Boolean(state && typeof state === "object" && state.world_stage !== undefined && state.world_stage !== null);
}

function isHostedLayoutDevice(device, layout) {
  return Boolean(
    device
    && isPlainObject(layout?.devices)
    && Object.prototype.hasOwnProperty.call(layout.devices, device),
  );
}

function optionalTrimmedString(obj, key, sourceLabel, errorId = "MissingCarrierAsset") {
  if (!isPlainObject(obj) || !Object.prototype.hasOwnProperty.call(obj, key)) return null;
  const raw = obj[key];
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== "string" || !raw.trim()) {
    throw new WorldStageRenderError(
      errorId,
      `${sourceLabel}.${key} must be a non-empty string`,
      { source: sourceLabel, field: key },
    );
  }
  return raw.trim();
}

function optionalNormalizedModel(obj, key, sourceLabel) {
  if (!isPlainObject(obj) || !Object.prototype.hasOwnProperty.call(obj, key)) return null;
  const raw = obj[key];
  if (raw === undefined || raw === null) return null;
  const normalized = normalizePanelModelUrl(raw);
  if (!normalized) {
    throw new WorldStageRenderError(
      "MissingCarrierAsset",
      `${sourceLabel}.${key} must be a non-empty model path`,
      { source: sourceLabel, field: key },
    );
  }
  return normalized;
}

function assertBuiltinAssetAgreement(builtin, device, sourceLabel, { model = null, node = null, format = null } = {}) {
  if (model && model !== builtin.model) {
    throw new WorldStageRenderError(
      "MissingCarrierAsset",
      `${sourceLabel} model ${JSON.stringify(model)} disagrees with builtin standalone asset ${JSON.stringify(device)} (expected ${JSON.stringify(builtin.model)})`,
      { source: sourceLabel, device, declared_model: model, expected_model: builtin.model },
    );
  }
  if (node && node !== builtin.node) {
    throw new WorldStageRenderError(
      "MissingCarrierAsset",
      `${sourceLabel} node ${JSON.stringify(node)} disagrees with builtin standalone asset ${JSON.stringify(device)} (expected ${JSON.stringify(builtin.node)})`,
      { source: sourceLabel, device, declared_node: node, expected_node: builtin.node },
    );
  }
  if (format && format !== builtin.carrier_format) {
    throw new WorldStageRenderError(
      "CarrierFormatMismatch",
      `${sourceLabel} format ${JSON.stringify(format)} disagrees with builtin standalone asset ${JSON.stringify(device)} (expected ${JSON.stringify(builtin.carrier_format)})`,
      { source: sourceLabel, device, declared_format: format, expected_format: builtin.carrier_format },
    );
  }
}

function resolveStandaloneCarrierAssetRecord(ref, layout = null) {
  if (!ref || typeof ref !== "object") return null;
  const device = typeof ref.device === "string" ? ref.device.trim() : "";
  if (!device) return null;
  // Device-hosted carrier templates always take priority over standalone asset resolution.
  if (isHostedLayoutDevice(device, layout)) {
    return null;
  }

  const builtin = Object.prototype.hasOwnProperty.call(STANDALONE_CARRIER_ASSETS, device)
    ? STANDALONE_CARRIER_ASSETS[device]
    : null;

  const explicitModel = optionalNormalizedModel(ref, "model", `standalone_ref[${device}]`);
  const explicitNode = optionalTrimmedString(ref, "node", `standalone_ref[${device}]`, "MissingCarrierAsset");
  const explicitFormat = optionalTrimmedString(ref, "carrier_format", `standalone_ref[${device}]`, "CarrierFormatMismatch");

  const rawAssetEntry = layout?.carrier_model_assets?.[device];
  if (rawAssetEntry !== undefined && !isPlainObject(rawAssetEntry)) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      `layout.carrier_model_assets[${device}] must be an object`,
      { device },
    );
  }
  const assetEntry = isPlainObject(rawAssetEntry) ? rawAssetEntry : null;
  const assetModel = optionalNormalizedModel(assetEntry, "model", `layout.carrier_model_assets[${device}]`);
  const assetNode = optionalTrimmedString(assetEntry, "node", `layout.carrier_model_assets[${device}]`, "MissingCarrierAsset");
  const assetFormat = optionalTrimmedString(assetEntry, "carrier_format", `layout.carrier_model_assets[${device}]`, "CarrierFormatMismatch");

  const rawRefEntry = layout?.projection_inputs?.carrier_model_asset_refs?.[device];
  if (rawRefEntry !== undefined && !isPlainObject(rawRefEntry)) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      `layout.projection_inputs.carrier_model_asset_refs[${device}] must be an object`,
      { device },
    );
  }
  const refEntry = isPlainObject(rawRefEntry) ? rawRefEntry : null;
  const refEntryNode = optionalTrimmedString(refEntry, "node", `layout.projection_inputs.carrier_model_asset_refs[${device}]`, "MissingCarrierAsset");
  const refModelKey = optionalTrimmedString(refEntry, "model_key", `layout.projection_inputs.carrier_model_asset_refs[${device}]`, "MissingCarrierAsset");
  let refModelEntry = null;
  if (refModelKey) {
    const rawModelEntry = layout?.models?.[refModelKey];
    if (rawModelEntry !== undefined && !isPlainObject(rawModelEntry)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `layout.models[${refModelKey}] must be an object`,
        { device, model_key: refModelKey },
      );
    }
    if (isPlainObject(rawModelEntry)) {
      refModelEntry = rawModelEntry;
    } else if (builtin && isPlainObject(layout?.models)) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `layout.projection_inputs.carrier_model_asset_refs[${device}] references unknown model_key ${JSON.stringify(refModelKey)}`,
        { device, model_key: refModelKey },
      );
    }
  }
  const refModel = optionalNormalizedModel(refModelEntry, "path", `layout.models[${refModelKey}]`);
  const refModelFormat = optionalTrimmedString(refModelEntry, "carrier_format", `layout.models[${refModelKey}]`, "CarrierFormatMismatch");

  const carrierModelEntries = [];
  if (isPlainObject(layout?.carrier_models)) {
    for (const fmt of Object.keys(layout.carrier_models).sort()) {
      const entry = layout.carrier_models[fmt];
      if (!isPlainObject(entry)) continue;
      const entryDevice = typeof entry.device === "string" ? entry.device.trim() : "";
      if (entryDevice !== device) continue;
      const entryLabel = `layout.carrier_models[${fmt}]`;
      carrierModelEntries.push({
        format: fmt,
        label: entryLabel,
        model: optionalNormalizedModel(entry, "model", entryLabel),
        node: optionalTrimmedString(entry, "node", entryLabel, "MissingCarrierAsset"),
      });
    }
  }

  // Independently check every declared path/node/format source for builtin assets so one valid source cannot mask another conflict.
  if (builtin) {
    assertBuiltinAssetAgreement(builtin, device, `standalone_ref[${device}]`, {
      model: explicitModel,
      node: explicitNode,
      format: explicitFormat,
    });
    if (assetEntry) {
      assertBuiltinAssetAgreement(builtin, device, `layout.carrier_model_assets[${device}]`, {
        model: assetModel,
        node: assetNode,
        format: assetFormat,
      });
    }
    if (refEntry) {
      assertBuiltinAssetAgreement(builtin, device, `layout.projection_inputs.carrier_model_asset_refs[${device}]`, {
        model: refModel,
        node: refEntryNode,
        format: refModelFormat,
      });
    }
    for (const cm of carrierModelEntries) {
      assertBuiltinAssetAgreement(builtin, device, cm.label, {
        model: cm.model,
        node: cm.node,
        format: cm.format,
      });
    }
    return {
      device,
      model: builtin.model,
      node: builtin.node,
      carrier_format: builtin.carrier_format,
      up_axis: builtin.up_axis,
    };
  }

  // Non-builtin custom standalone asset: preserve path-only carrier_model_assets + carrier_models node layouts while rejecting cross-source conflicts.
  const modelSources = [
    ["standalone_ref", explicitModel],
    ["carrier_model_assets", assetModel],
    ["carrier_model_asset_refs", refModel],
    ...carrierModelEntries.map((cm) => [cm.label, cm.model]),
  ].filter(([, m]) => Boolean(m));
  const model = modelSources.length ? modelSources[0][1] : null;
  if (!model) return null;
  for (const [src, candidate] of modelSources) {
    if (candidate !== model) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${src} model ${JSON.stringify(candidate)} disagrees with ${modelSources[0][0]} model ${JSON.stringify(model)} for standalone asset ${JSON.stringify(device)}`,
        { device, source: src, declared_model: candidate, expected_model: model },
      );
    }
  }

  const declaredNodeSources = [
    ["carrier_model_assets", assetNode],
    ["carrier_model_asset_refs", refEntryNode],
  ].filter(([, n]) => Boolean(n));
  const declaredNode = declaredNodeSources.length ? declaredNodeSources[0][1] : null;
  for (const [src, candidate] of declaredNodeSources) {
    if (candidate !== declaredNode) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${src} node ${JSON.stringify(candidate)} disagrees with ${declaredNodeSources[0][0]} node ${JSON.stringify(declaredNode)} for standalone asset ${JSON.stringify(device)}`,
        { device, source: src, declared_node: candidate, expected_node: declaredNode },
      );
    }
  }
  if (declaredNode && explicitNode && explicitNode !== declaredNode) {
    throw new WorldStageRenderError(
      "MissingCarrierAsset",
      `standalone_ref[${device}] node ${JSON.stringify(explicitNode)} disagrees with declared asset root node ${JSON.stringify(declaredNode)}`,
      { device, declared_node: explicitNode, expected_node: declaredNode },
    );
  }
  for (const cm of carrierModelEntries) {
    if (declaredNode && cm.node && cm.node !== declaredNode) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${cm.label} node ${JSON.stringify(cm.node)} disagrees with declared asset root node ${JSON.stringify(declaredNode)}`,
        { device, source: cm.label, declared_node: cm.node, expected_node: declaredNode },
      );
    }
  }

  const declaredFormatSources = [
    ["standalone_ref", explicitFormat],
    ["carrier_model_assets", assetFormat],
    ["carrier_model_asset_refs", refModelFormat],
  ].filter(([, f]) => Boolean(f));
  const declaredFormat = declaredFormatSources.length ? declaredFormatSources[0][1] : null;
  for (const [src, candidate] of declaredFormatSources) {
    if (candidate !== declaredFormat) {
      throw new WorldStageRenderError(
        "CarrierFormatMismatch",
        `${src} format ${JSON.stringify(candidate)} disagrees with ${declaredFormatSources[0][0]} format ${JSON.stringify(declaredFormat)} for standalone asset ${JSON.stringify(device)}`,
        { device, source: src, declared_format: candidate, expected_format: declaredFormat },
      );
    }
  }
  for (const cm of carrierModelEntries) {
    if (declaredFormat && cm.format !== declaredFormat) {
      throw new WorldStageRenderError(
        "CarrierFormatMismatch",
        `${cm.label} maps format ${JSON.stringify(cm.format)} to standalone asset ${JSON.stringify(device)} (expected format ${JSON.stringify(declaredFormat)})`,
        { device, source: cm.label, format: cm.format, expected_format: declaredFormat },
      );
    }
  }

  return {
    device,
    model,
    node: declaredNode,
    carrier_format: declaredFormat,
    up_axis: (typeof assetEntry?.up_axis === "string" && assetEntry.up_axis.trim())
      || (typeof refModelEntry?.native_up_axis === "string" && refModelEntry.native_up_axis.trim())
      || "Y",
  };
}

export function resolveStandaloneCarrierModelPath(ref, layout = null) {
  const record = resolveStandaloneCarrierAssetRecord(ref, layout);
  return record ? record.model : null;
}

export function collectStandaloneCarrierSpecs(layout) {
  if (!isPlainObject(layout)) return [];
  validateGridionMonitorLayout(layout, "layout");
  validateHplcCustodyLayout(layout, "layout");
  validateMya4CustodyLayout(layout, "layout");
  const layoutDevices = isPlainObject(layout.devices) ? layout.devices : {};
  const byTemplateKey = new Map();

  const register = (format, ref, sourceLabel) => {
    if (!isPlainObject(ref)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `${sourceLabel} must be an object`,
        { source: sourceLabel },
      );
    }
    const device = typeof ref.device === "string" ? ref.device.trim() : "";
    const node = typeof ref.node === "string" ? ref.node.trim() : "";
    if (!device) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${sourceLabel} is missing carrier asset device ID`,
        { source: sourceLabel, format },
      );
    }
    if (isHostedLayoutDevice(device, layout)) return;
    if (!node) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${sourceLabel} for standalone carrier asset ${JSON.stringify(device)} is missing GLB root node`,
        { source: sourceLabel, format, device },
      );
    }
    const assetRecord = resolveStandaloneCarrierAssetRecord({ ...ref, device, node }, layout);
    if (!assetRecord) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${sourceLabel} references unknown or missing standalone carrier asset ${JSON.stringify(device)}`,
        { source: sourceLabel, format, device, node },
      );
    }
    if (isGridionModelUrl(assetRecord.model)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `${sourceLabel} cannot use GridION chassis GLB as a standalone carrier template`,
        { source: sourceLabel, format, device },
      );
    }
    if (isHplcModelUrl(assetRecord.model)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `${sourceLabel} cannot use agilent_hplc1260 chassis GLB as a standalone carrier template`,
        { source: sourceLabel, format, device },
      );
    }
    if (isMya4ModelUrl(assetRecord.model)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `${sourceLabel} cannot use radleys_mya4 GLB as a standalone carrier template`,
        { source: sourceLabel, format, device },
      );
    }
    if (assetRecord.node && assetRecord.node !== node) {
      throw new WorldStageRenderError(
        "MissingCarrierAsset",
        `${sourceLabel} references unknown node ${JSON.stringify(node)} on standalone carrier asset ${JSON.stringify(device)} (expected ${JSON.stringify(assetRecord.node)})`,
        { source: sourceLabel, format, device, node, expected_node: assetRecord.node },
      );
    }
    if (format && assetRecord.carrier_format && assetRecord.carrier_format !== format) {
      throw new WorldStageRenderError(
        "CarrierFormatMismatch",
        `${sourceLabel} maps format ${JSON.stringify(format)} to standalone carrier asset ${JSON.stringify(device)} (expected format ${JSON.stringify(assetRecord.carrier_format)})`,
        { source: sourceLabel, format, device, expected_format: assetRecord.carrier_format },
      );
    }
    const templateKey = `${device}::${node}`;
    const existing = byTemplateKey.get(templateKey);
    if (existing) {
      if (format && !existing.formats.includes(format)) {
        existing.formats.push(format);
        existing.formats.sort();
      }
      return;
    }
    byTemplateKey.set(templateKey, {
      templateKey,
      device,
      node,
      model: assetRecord.model,
      carrier_format: assetRecord.carrier_format,
      up_axis: assetRecord.up_axis,
      formats: format ? [format] : [],
    });
  };

  if (isPlainObject(layout.carrier_models)) {
    for (const format of Object.keys(layout.carrier_models).sort()) {
      register(format, layout.carrier_models[format], `layout.carrier_models[${format}]`);
    }
  }
  if (isPlainObject(layout.carrier_model_assets)) {
    for (const device of Object.keys(layout.carrier_model_assets).sort()) {
      if (isHostedLayoutDevice(device, layout)) continue;
      const entry = layout.carrier_model_assets[device];
      if (!isPlainObject(entry)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `layout.carrier_model_assets[${device}] must be an object`,
          { device },
        );
      }
      const entryLabel = `layout.carrier_model_assets[${device}]`;
      const entryNode = optionalTrimmedString(entry, "node", entryLabel, "MissingCarrierAsset");
      const entryFormat = optionalTrimmedString(entry, "carrier_format", entryLabel, "CarrierFormatMismatch");
      const builtinNode = Object.prototype.hasOwnProperty.call(STANDALONE_CARRIER_ASSETS, device)
        ? STANDALONE_CARRIER_ASSETS[device].node
        : null;
      const effectiveNode = entryNode || builtinNode;
      if (!effectiveNode) {
        // Legacy path-only custom entry: carrier_models supplies the node while carrier_model_assets supplies the path.
        resolveStandaloneCarrierAssetRecord(
          { device, model: entry.model, carrier_format: entryFormat },
          layout,
        );
        continue;
      }
      register(
        entryFormat,
        {
          device,
          node: effectiveNode,
          model: entry.model,
        },
        entryLabel,
      );
    }
  }
  if (isPlainObject(layout.projection_inputs?.carrier_model_asset_refs)) {
    for (const device of Object.keys(layout.projection_inputs.carrier_model_asset_refs).sort()) {
      if (isHostedLayoutDevice(device, layout)) continue;
      const entry = layout.projection_inputs.carrier_model_asset_refs[device];
      if (!isPlainObject(entry)) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `layout.projection_inputs.carrier_model_asset_refs[${device}] must be an object`,
          { device },
        );
      }
      resolveStandaloneCarrierAssetRecord({ device, node: entry.node }, layout);
    }
  }

  return [...byTemplateKey.values()].sort((a, b) => a.templateKey.localeCompare(b.templateKey));
}

function mergeInternalMeshes(stageInternal, layoutInternal) {
  const merged = new Map();
  const addSource = (source, label) => {
    if (source === undefined || source === null) return;
    if (!isPlainObject(source)) {
      throw new WorldStageRenderError("InvalidStageSchema", `${label} must be an object`, { label });
    }
    for (const dev of Object.keys(source).sort()) {
      const device = requireNonEmptyString(dev, `${label}.device`);
      const nodes = source[dev];
      if (!Array.isArray(nodes)) {
        throw new WorldStageRenderError("InvalidStageSchema", `${label}[${device}] must be an array`, { device });
      }
      const seenInSource = new Set();
      let set = merged.get(device);
      if (!set) {
        set = new Set();
        merged.set(device, set);
      }
      for (const rawNode of nodes) {
        const node = requireNonEmptyString(rawNode, `${label}[${device}][]`);
        if (seenInSource.has(node)) {
          throw new WorldStageRenderError(
            "DuplicateInternalMesh",
            `device ${JSON.stringify(device)} declares internal mesh ${JSON.stringify(node)} more than once`,
            { device, node },
          );
        }
        seenInSource.add(node);
        set.add(node);
      }
    }
  };
  addSource(stageInternal, "world_stage.device_internal_meshes");
  addSource(layoutInternal, "layout.device_internal_meshes");
  const out = {};
  for (const device of [...merged.keys()].sort()) {
    out[device] = [...merged.get(device)].sort();
  }
  return out;
}

export function validateWorldStageProjection(worldStage, { layoutInternalMeshes = null } = {}) {
  if (!isPlainObject(worldStage)) {
    throw new WorldStageRenderError("InvalidStageSchema", "world_stage must be a plain object");
  }
  scanForbiddenKeys(worldStage, "world_stage");
  assertAllowedKeys(worldStage, ALLOWED_TOP_KEY_SET, "world_stage");

  for (const requiredKey of ALLOWED_WORLD_STAGE_TOP_KEYS) {
    if (!Object.prototype.hasOwnProperty.call(worldStage, requiredKey)) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `world_stage is missing required key ${JSON.stringify(requiredKey)}`,
        { key: requiredKey },
      );
    }
  }
  if (worldStage.schema_version !== WORLD_STAGE_SCHEMA_VERSION) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      `world_stage.schema_version must be ${WORLD_STAGE_SCHEMA_VERSION}, got ${JSON.stringify(worldStage.schema_version)}`,
      { schema_version: worldStage.schema_version },
    );
  }

  const {
    ports,
    carrier_locations: carrierLocations,
    stage_carrier_locations: stageCarrierLocations,
    carrier_formats: carrierFormats,
    carriers,
    device_native_meshes: deviceNativeMeshes,
    device_mesh_state: deviceMeshState,
    device_internal_meshes: stageInternalMeshes,
    unmapped_slots: unmappedSlots,
  } = worldStage;

  for (const [name, obj] of [
    ["ports", ports],
    ["carrier_locations", carrierLocations],
    ["stage_carrier_locations", stageCarrierLocations],
    ["carrier_formats", carrierFormats],
    ["carriers", carriers],
    ["device_native_meshes", deviceNativeMeshes],
    ["device_mesh_state", deviceMeshState],
    ["device_internal_meshes", stageInternalMeshes],
  ]) {
    if (!isPlainObject(obj)) {
      throw new WorldStageRenderError("InvalidStageSchema", `world_stage.${name} must be an object`, { field: name });
    }
  }
  if (!Array.isArray(unmappedSlots)) {
    throw new WorldStageRenderError("InvalidStageSchema", "world_stage.unmapped_slots must be an array");
  }

  const internalMeshes = mergeInternalMeshes(stageInternalMeshes, layoutInternalMeshes);
  const internalSets = new Map(Object.entries(internalMeshes).map(([dev, nodes]) => [dev, new Set(nodes)]));

  const carrierIdsFromLocations = new Set(Object.keys(carrierLocations));
  const carrierIdsFromCarriers = new Set(Object.keys(carriers));
  const carrierIdsFromFormats = new Set(Object.keys(carrierFormats));
  if (
    carrierIdsFromLocations.size !== carrierIdsFromCarriers.size
    || carrierIdsFromLocations.size !== carrierIdsFromFormats.size
    || [...carrierIdsFromLocations].some((cid) => !carrierIdsFromCarriers.has(cid) || !carrierIdsFromFormats.has(cid))
  ) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      "carrier_locations, carriers, and carrier_formats must contain identical carrier ID sets",
    );
  }

  const occupiedPorts = new Map();
  const occupiedCarrierPort = new Map();
  for (const rawPortId of Object.keys(ports).sort()) {
    const portId = requireNonEmptyString(rawPortId, "ports key");
    const entry = ports[rawPortId];
    if (!isPlainObject(entry)) {
      throw new WorldStageRenderError("InvalidStageSchema", `ports[${portId}] must be an object`, { port_id: portId });
    }
    assertAllowedKeys(entry, ALLOWED_PORT_KEYS, `world_stage.ports[${portId}]`);
    if (entry.port_id !== portId) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `ports[${portId}].port_id must match key`,
        { port_id: portId, declared: entry.port_id },
      );
    }
    requireSlotPair(entry.slot, `ports[${portId}].slot`);
    if (entry.device !== null) requireNonEmptyString(entry.device, `ports[${portId}].device`);
    requireNonEmptyString(entry.slot_kind, `ports[${portId}].slot_kind`);
    if (typeof entry.native !== "boolean") {
      throw new WorldStageRenderError("InvalidStageSchema", `ports[${portId}].native must be a boolean`, { port_id: portId });
    }
    if (typeof entry.occupied !== "boolean") {
      throw new WorldStageRenderError("InvalidStageSchema", `ports[${portId}].occupied must be a boolean`, { port_id: portId });
    }
    if (entry.native) {
      if (entry.device === null) {
        throw new WorldStageRenderError("InvalidStageSchema", `native port ${portId} must declare device`, { port_id: portId });
      }
      const meshNode = requireNonEmptyString(entry.device_mesh_node, `ports[${portId}].device_mesh_node`);
      if (internalSets.get(entry.device)?.has(meshNode)) {
        throw new WorldStageRenderError(
          "DuplicateInternalMesh",
          `native port ${portId} collides with permanent internal mesh ${entry.device}.${meshNode}`,
          { port_id: portId, device: entry.device, node: meshNode },
        );
      }
    } else if (entry.device_mesh_node !== undefined && entry.device_mesh_node !== null) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `non-native port ${portId} must not declare device_mesh_node`,
        { port_id: portId },
      );
    }

    if (!entry.occupied) {
      if (entry.carrier_id !== null) {
        throw new WorldStageRenderError(
          "UnconfirmedCarrierState",
          `unoccupied port ${portId} must have carrier_id=null, got ${JSON.stringify(entry.carrier_id)}`,
          { port_id: portId, carrier_id: entry.carrier_id },
        );
      }
    } else {
      const cid = requireNonEmptyString(entry.carrier_id, `ports[${portId}].carrier_id`, "UnconfirmedCarrierState");
      if (occupiedCarrierPort.has(cid)) {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `carrier ${JSON.stringify(cid)} occupies both ${occupiedCarrierPort.get(cid)} and ${portId}`,
          { carrier_id: cid, ports: [occupiedCarrierPort.get(cid), portId] },
        );
      }
      occupiedCarrierPort.set(cid, portId);
      occupiedPorts.set(portId, cid);
    }
  }

  for (const [portId, cid] of occupiedPorts.entries()) {
    if (!carrierIdsFromLocations.has(cid) || carrierLocations[cid] !== portId) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `occupied port ${portId} carrier ${JSON.stringify(cid)} disagrees with carrier_locations`,
        { port_id: portId, carrier_id: cid },
      );
    }
  }

  for (const [cid, portId] of Object.entries(carrierLocations)) {
    requireNonEmptyString(cid, "carrier_locations key");
    requireNonEmptyString(portId, `carrier_locations[${cid}]`);
    if (!Object.prototype.hasOwnProperty.call(ports, portId)) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `carrier ${JSON.stringify(cid)} references unknown port ${JSON.stringify(portId)}`,
        { carrier_id: cid, port_id: portId },
      );
    }
    if (occupiedPorts.get(portId) !== cid) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `carrier ${JSON.stringify(cid)} is listed at ${JSON.stringify(portId)} which is not confirmed occupied by it`,
        { carrier_id: cid, port_id: portId },
      );
    }
  }

  const activeNativeCarriers = new Map();
  const seenNativePort = new Map();
  for (const rawDevice of Object.keys(deviceNativeMeshes).sort()) {
    const device = requireNonEmptyString(rawDevice, "device_native_meshes device");
    const nodesMap = deviceNativeMeshes[rawDevice];
    if (!isPlainObject(nodesMap)) {
      throw new WorldStageRenderError("InvalidStageSchema", `device_native_meshes[${device}] must be an object`, { device });
    }
    for (const rawNode of Object.keys(nodesMap).sort()) {
      const node = requireNonEmptyString(rawNode, `device_native_meshes[${device}] node`);
      if (internalSets.get(device)?.has(node)) {
        throw new WorldStageRenderError(
          "DuplicateInternalMesh",
          `native carrier mesh overlaps permanent device mesh ${device}.${node}`,
          { device, node },
        );
      }
      const entry = nodesMap[rawNode];
      if (!isPlainObject(entry)) {
        throw new WorldStageRenderError("InvalidStageSchema", `device_native_meshes[${device}][${node}] must be an object`);
      }
      assertAllowedKeys(entry, ALLOWED_NATIVE_MESH_KEYS, `world_stage.device_native_meshes[${device}][${node}]`);
      const portId = requireNonEmptyString(entry.port_id, `device_native_meshes[${device}][${node}].port_id`);
      const slot = requireSlotPair(entry.slot, `device_native_meshes[${device}][${node}].slot`);
      if (typeof entry.visible !== "boolean") {
        throw new WorldStageRenderError("InvalidStageSchema", `device_native_meshes[${device}][${node}].visible must be boolean`);
      }
      if (seenNativePort.has(portId)) {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `port ${JSON.stringify(portId)} is claimed by multiple native meshes`,
          { port_id: portId, existing: seenNativePort.get(portId), current: `${device}.${node}` },
        );
      }
      seenNativePort.set(portId, `${device}.${node}`);
      const port = ports[portId];
      if (!port || !port.native || port.device !== device || port.device_mesh_node !== node) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `device_native_meshes[${device}][${node}] does not match ports[${portId}]`,
          { device, node, port_id: portId },
        );
      }
      if (port.slot[0] !== slot[0] || port.slot[1] !== slot[1]) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `device_native_meshes[${device}][${node}].slot disagrees with ports[${portId}].slot`,
          { device, node, port_id: portId },
        );
      }
      if (entry.visible) {
        const cid = requireNonEmptyString(entry.carrier_id, `device_native_meshes[${device}][${node}].carrier_id`, "UnconfirmedCarrierState");
        if (activeNativeCarriers.has(cid)) {
          throw new WorldStageRenderError(
            "DuplicateMeshOwner",
            `carrier ${JSON.stringify(cid)} is visible on multiple native meshes`,
            { carrier_id: cid, meshes: [activeNativeCarriers.get(cid), { device, node }] },
          );
        }
        if (!port.occupied || port.carrier_id !== cid) {
          throw new WorldStageRenderError(
            "UnconfirmedCarrierState",
            `native mesh ${device}.${node} claims visible carrier ${JSON.stringify(cid)} without confirmed port occupancy`,
            { device, node, port_id: portId, carrier_id: cid },
          );
        }
        activeNativeCarriers.set(cid, { device, node, port_id: portId });
      } else {
        if (entry.carrier_id !== null) {
          throw new WorldStageRenderError(
            "UnconfirmedCarrierState",
            `hidden native mesh ${device}.${node} must have carrier_id=null`,
            { device, node, carrier_id: entry.carrier_id },
          );
        }
        if (port.occupied) {
          throw new WorldStageRenderError(
            "UnconfirmedCarrierState",
            `native port ${portId} is occupied by ${JSON.stringify(port.carrier_id)} while ${device}.${node} is hidden`,
            { device, node, port_id: portId, carrier_id: port.carrier_id },
          );
        }
      }
    }
  }

  for (const rawDevice of Object.keys(deviceMeshState).sort()) {
    const device = requireNonEmptyString(rawDevice, "device_mesh_state device");
    const fields = deviceMeshState[rawDevice];
    if (!isPlainObject(fields)) {
      throw new WorldStageRenderError("InvalidStageSchema", `device_mesh_state[${device}] must be an object`, { device });
    }
    for (const rawField of Object.keys(fields).sort()) {
      const field = requireNonEmptyString(rawField, `device_mesh_state[${device}] field`);
      const cid = fields[rawField];
      if (cid === null) continue;
      requireNonEmptyString(cid, `device_mesh_state[${device}][${field}]`, "UnconfirmedCarrierState");
      const owner = activeNativeCarriers.get(cid);
      if (!owner || owner.device !== device) {
        throw new WorldStageRenderError(
          "UnconfirmedCarrierState",
          `device_mesh_state[${device}][${field}] references unconfirmed or non-native carrier ${JSON.stringify(cid)}`,
          { device, field, carrier_id: cid },
        );
      }
    }
  }

  const stageCarriers = new Map();
  for (const rawCid of Object.keys(stageCarrierLocations).sort()) {
    const cid = requireNonEmptyString(rawCid, "stage_carrier_locations key");
    const portId = requireNonEmptyString(stageCarrierLocations[rawCid], `stage_carrier_locations[${cid}]`);
    if (activeNativeCarriers.has(cid)) {
      throw new WorldStageRenderError(
        "DuplicateMeshOwner",
        `carrier ${JSON.stringify(cid)} is expressed by both stage (${portId}) and device native mesh (${activeNativeCarriers.get(cid).device}.${activeNativeCarriers.get(cid).node})`,
        { carrier_id: cid, stage_port: portId, native_owner: activeNativeCarriers.get(cid) },
      );
    }
    if (!carrierIdsFromLocations.has(cid) || carrierLocations[cid] !== portId) {
      throw new WorldStageRenderError(
        "UnconfirmedCarrierState",
        `stage_carrier_locations[${cid}] = ${JSON.stringify(portId)} disagrees with confirmed carrier_locations`,
        { carrier_id: cid, port_id: portId },
      );
    }
    const port = ports[portId];
    if (!port || port.native || !port.occupied || port.carrier_id !== cid) {
      throw new WorldStageRenderError(
        "DuplicateMeshOwner",
        `stage carrier ${JSON.stringify(cid)} cannot bind to native or unoccupied port ${JSON.stringify(portId)}`,
        { carrier_id: cid, port_id: portId },
      );
    }
    stageCarriers.set(cid, portId);
  }

  for (const cid of carrierIdsFromLocations) {
    const inStage = stageCarriers.has(cid);
    const inNative = activeNativeCarriers.has(cid);
    if (inStage === inNative) {
      throw new WorldStageRenderError(
        "DuplicateMeshOwner",
        `carrier ${JSON.stringify(cid)} must have strictly one mesh owner (stage=${inStage}, device=${inNative})`,
        { carrier_id: cid, in_stage: inStage, in_device: inNative },
      );
    }
  }

  for (const rawCid of Object.keys(carriers).sort()) {
    const cid = requireNonEmptyString(rawCid, "carriers key");
    const entry = carriers[rawCid];
    if (!isPlainObject(entry)) {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}] must be an object`, { carrier_id: cid });
    }
    assertAllowedKeys(entry, ALLOWED_CARRIER_KEYS, `world_stage.carriers[${cid}]`);
    if (entry.carrier_id !== cid) {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].carrier_id must match key`, { carrier_id: cid });
    }
    const portId = requireNonEmptyString(entry.port_id, `carriers[${cid}].port_id`);
    if (carrierLocations[cid] !== portId) {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].port_id disagrees with carrier_locations`);
    }
    const slot = requireSlotPair(entry.slot, `carriers[${cid}].slot`);
    const port = ports[portId];
    if (port.slot[0] !== slot[0] || port.slot[1] !== slot[1]) {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].slot disagrees with ports[${portId}].slot`);
    }
    const format = requireNonEmptyString(entry.format, `carriers[${cid}].format`);
    if (carrierFormats[cid] !== format) {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].format disagrees with carrier_formats`);
    }
    if (typeof entry.label !== "string") {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].label must be a string`);
    }
    if (typeof entry.sealed !== "boolean") {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].sealed must be a boolean`);
    }
    if (!isPlainObject(entry.visual) || typeof entry.visual.kind !== "string") {
      throw new WorldStageRenderError("InvalidStageSchema", `carriers[${cid}].visual must be an object with kind`);
    }
    const allowedVisualKeys = ALLOWED_VISUAL_KEYS[entry.visual.kind];
    if (!allowedVisualKeys) {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `carriers[${cid}].visual.kind ${JSON.stringify(entry.visual.kind)} is unsupported`,
        { carrier_id: cid, kind: entry.visual.kind },
      );
    }
    assertAllowedKeys(entry.visual, allowedVisualKeys, `world_stage.carriers[${cid}].visual`);

    if (entry.mesh_owner === "device") {
      const nativeOwner = activeNativeCarriers.get(cid);
      if (!nativeOwner || stageCarriers.has(cid)) {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `carrier ${JSON.stringify(cid)} declares mesh_owner='device' without exclusive device native ownership`,
          { carrier_id: cid },
        );
      }
      if (
        entry.visual.kind !== "device_native"
        || entry.visual.device !== nativeOwner.device
        || entry.visual.node !== nativeOwner.node
        || entry.device_mesh_node !== nativeOwner.node
      ) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `carrier ${JSON.stringify(cid)} device_native visual disagrees with device_native_meshes`,
          { carrier_id: cid },
        );
      }
    } else if (entry.mesh_owner === "stage") {
      if (!stageCarriers.has(cid) || activeNativeCarriers.has(cid)) {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `carrier ${JSON.stringify(cid)} declares mesh_owner='stage' without exclusive stage ownership`,
          { carrier_id: cid },
        );
      }
      if (entry.device_mesh_node !== null) {
        throw new WorldStageRenderError(
          "InvalidStageSchema",
          `stage carrier ${JSON.stringify(cid)} must have device_mesh_node=null`,
          { carrier_id: cid },
        );
      }
      if (entry.visual.kind === "glb_node") {
        const vdev = requireNonEmptyString(entry.visual.device, `carriers[${cid}].visual.device`);
        const vnode = requireNonEmptyString(entry.visual.node, `carriers[${cid}].visual.node`);
        if (internalSets.get(vdev)?.has(vnode)) {
          throw new WorldStageRenderError(
            "DuplicateInternalMesh",
            `stage carrier ${JSON.stringify(cid)} references permanent internal device mesh ${vdev}.${vnode}`,
            { carrier_id: cid, device: vdev, node: vnode },
          );
        }
        if (Object.prototype.hasOwnProperty.call(STANDALONE_CARRIER_ASSETS, vdev)) {
          const builtin = STANDALONE_CARRIER_ASSETS[vdev];
          if (builtin.carrier_format && builtin.carrier_format !== format) {
            throw new WorldStageRenderError(
              "CarrierFormatMismatch",
              `stage carrier ${JSON.stringify(cid)} format ${JSON.stringify(format)} disagrees with standalone asset ${JSON.stringify(vdev)} (expected ${JSON.stringify(builtin.carrier_format)})`,
              { carrier_id: cid, format, device: vdev, expected_format: builtin.carrier_format },
            );
          }
          if (builtin.node && builtin.node !== vnode) {
            throw new WorldStageRenderError(
              "MissingCarrierAsset",
              `stage carrier ${JSON.stringify(cid)} references unknown node ${JSON.stringify(vnode)} on standalone asset ${JSON.stringify(vdev)} (expected ${JSON.stringify(builtin.node)})`,
              { carrier_id: cid, device: vdev, node: vnode, expected_node: builtin.node },
            );
          }
        }
      } else if (entry.visual.kind === "placeholder") {
        const vfmt = requireNonEmptyString(entry.visual.format, `carriers[${cid}].visual.format`);
        requireNonEmptyString(entry.visual.reason, `carriers[${cid}].visual.reason`);
        if (vfmt !== format) {
          throw new WorldStageRenderError(
            "CarrierFormatMismatch",
            `stage carrier ${JSON.stringify(cid)} format ${JSON.stringify(format)} disagrees with placeholder visual.format ${JSON.stringify(vfmt)}`,
            { carrier_id: cid, format, visual_format: vfmt },
          );
        }
      } else {
        throw new WorldStageRenderError(
          "DuplicateMeshOwner",
          `stage carrier ${JSON.stringify(cid)} cannot use visual.kind='device_native'`,
          { carrier_id: cid },
        );
      }
    } else {
      throw new WorldStageRenderError(
        "InvalidStageSchema",
        `carriers[${cid}].mesh_owner must be 'stage' or 'device', got ${JSON.stringify(entry.mesh_owner)}`,
        { carrier_id: cid, mesh_owner: entry.mesh_owner },
      );
    }
  }

  const normalizedUnmappedSlots = [];
  for (let i = 0; i < unmappedSlots.length; i++) {
    const item = unmappedSlots[i];
    if (!isPlainObject(item)) {
      throw new WorldStageRenderError("InvalidStageSchema", `unmapped_slots[${i}] must be an object`);
    }
    assertAllowedKeys(item, ALLOWED_UNMAPPED_SLOT_KEYS, `world_stage.unmapped_slots[${i}]`);
    const slot = requireSlotPair(item.slot, `unmapped_slots[${i}].slot`);
    const cid = item.carrier_id === null ? null : requireNonEmptyString(item.carrier_id, `unmapped_slots[${i}].carrier_id`);
    const reason = requireNonEmptyString(item.reason, `unmapped_slots[${i}].reason`);
    normalizedUnmappedSlots.push({ slot, carrier_id: cid, reason });
  }
  normalizedUnmappedSlots.sort((a, b) => {
    const ka = `${a.slot[0]}\0${a.slot[1]}\0${a.carrier_id ?? ""}`;
    const kb = `${b.slot[0]}\0${b.slot[1]}\0${b.carrier_id ?? ""}`;
    return ka.localeCompare(kb);
  });

  return {
    internalMeshes,
    activeNativeCarriers,
    stageCarriers,
    unmappedSlots: normalizedUnmappedSlots,
  };
}

export function resolvePortWorldPose(portId, layout, { portPosition = null, placementFor = null } = {}) {
  const port = layout?.ports?.[portId];
  if (!isPlainObject(port)) return null;
  const rawPos = typeof portPosition === "function" ? portPosition(port, layout) : port.position_m;
  const position_m = requireFiniteVec3(rawPos, `layout.ports[${portId}].position_m`);
  let yaw_rad = 0;
  if (port.device && layout?.devices?.[port.device]) {
    const device = layout.devices[port.device];
    const baseDeviceYaw = device.yaw_rad === undefined ? 0 : requireFiniteNumber(device.yaw_rad, `layout.devices[${port.device}].yaw_rad`);
    const shown = typeof placementFor === "function" ? placementFor(layout.id, port.device, device) : device;
    const shownYaw = shown?.yaw_rad === undefined ? baseDeviceYaw : requireFiniteNumber(shown.yaw_rad, `shown[${port.device}].yaw_rad`);
    const deltaYaw = shownYaw - baseDeviceYaw;
    if (port.yaw_rad !== undefined) {
      yaw_rad = requireFiniteNumber(port.yaw_rad, `layout.ports[${portId}].yaw_rad`) + deltaYaw;
    } else {
      const relYaw = port.carrier_relative_yaw_rad === undefined
        ? 0
        : requireFiniteNumber(port.carrier_relative_yaw_rad, `layout.ports[${portId}].carrier_relative_yaw_rad`);
      yaw_rad = shownYaw + relYaw;
    }
  } else if (port.yaw_rad !== undefined) {
    yaw_rad = requireFiniteNumber(port.yaw_rad, `layout.ports[${portId}].yaw_rad`);
  } else if (port.carrier_relative_yaw_rad !== undefined) {
    yaw_rad = requireFiniteNumber(port.carrier_relative_yaw_rad, `layout.ports[${portId}].carrier_relative_yaw_rad`);
  }
  return { position_m, yaw_rad };
}

export function planWorldStageRender(worldStage, layout, {
  unmappedPolicy = "report",
  portPosition = null,
  placementFor = null,
  portInView = null,
} = {}) {
  if (!UNMAPPED_POLICIES.has(unmappedPolicy)) {
    throw new WorldStageRenderError(
      "InvalidStageSchema",
      `unmappedPolicy must be 'error' or 'report', got ${JSON.stringify(unmappedPolicy)}`,
      { unmappedPolicy },
    );
  }
  const validated = validateWorldStageProjection(worldStage, {
    layoutInternalMeshes: layout?.device_internal_meshes ?? null,
  });
  validateGridionStageAgreement(worldStage, layout, validated);
  validateHplcStageAgreement(worldStage, layout, validated);
  validateMya4StageAgreement(worldStage, layout, validated);

  if (validated.unmappedSlots.length > 0 && unmappedPolicy === "error") {
    throw new WorldStageRenderError(
      "UnmappedSlot",
      `world_stage reports ${validated.unmappedSlots.length} unmapped slot(s)`,
      { unmapped_slots: validated.unmappedSlots },
    );
  }

  const stageCarriers = [];
  const unmappedLayoutPorts = [];
  const activeOwners = {};
  let placeholderCount = 0;

  for (const cid of Object.keys(worldStage.stage_carrier_locations).sort()) {
    const portId = worldStage.stage_carrier_locations[cid];
    const carrier = worldStage.carriers[cid];
    const layoutPort = layout?.ports?.[portId];
    if (!isPlainObject(layoutPort)) {
      if (unmappedPolicy === "error") {
        throw new WorldStageRenderError(
          "UnmappedLayoutPort",
          `layout.ports is missing mapped stage port ${JSON.stringify(portId)} for carrier ${JSON.stringify(cid)}`,
          { carrier_id: cid, port_id: portId },
        );
      }
      unmappedLayoutPorts.push({
        carrier_id: cid,
        port_id: portId,
        slot: [...carrier.slot],
        reason: "missing_layout_port",
      });
      continue;
    }
    const pose = resolvePortWorldPose(portId, layout, { portPosition, placementFor });
    const visible = typeof portInView === "function" ? Boolean(portInView(portId)) : true;
    let visual;
    if (carrier.visual.kind === "glb_node") {
      let standaloneModel = null;
      if (!isHostedLayoutDevice(carrier.visual.device, layout)) {
        const assetRecord = resolveStandaloneCarrierAssetRecord(carrier.visual, layout);
        if (!assetRecord) {
          throw new WorldStageRenderError(
            "MissingCarrierAsset",
            `stage carrier ${JSON.stringify(cid)} references unknown or missing carrier asset ${JSON.stringify(carrier.visual.device)}`,
            { carrier_id: cid, format: carrier.format, device: carrier.visual.device, node: carrier.visual.node },
          );
        }
        if (assetRecord.carrier_format && assetRecord.carrier_format !== carrier.format) {
          throw new WorldStageRenderError(
            "CarrierFormatMismatch",
            `stage carrier ${JSON.stringify(cid)} format ${JSON.stringify(carrier.format)} disagrees with standalone asset ${JSON.stringify(carrier.visual.device)} (expected ${JSON.stringify(assetRecord.carrier_format)})`,
            {
              carrier_id: cid,
              format: carrier.format,
              device: carrier.visual.device,
              expected_format: assetRecord.carrier_format,
            },
          );
        }
        if (assetRecord.node && assetRecord.node !== carrier.visual.node) {
          throw new WorldStageRenderError(
            "MissingCarrierAsset",
            `stage carrier ${JSON.stringify(cid)} references unknown node ${JSON.stringify(carrier.visual.node)} on standalone asset ${JSON.stringify(carrier.visual.device)} (expected ${JSON.stringify(assetRecord.node)})`,
            {
              carrier_id: cid,
              device: carrier.visual.device,
              node: carrier.visual.node,
              expected_node: assetRecord.node,
            },
          );
        }
        standaloneModel = assetRecord.model;
      }
      const declaredModel = layout?.carrier_models?.[carrier.format];
      if (isPlainObject(declaredModel)) {
        const declaredDev = typeof declaredModel.device === "string" ? declaredModel.device.trim() : "";
        const declaredNode = typeof declaredModel.node === "string" ? declaredModel.node.trim() : "";
        if (
          (declaredDev && declaredDev !== carrier.visual.device)
          || (declaredNode && declaredNode !== carrier.visual.node)
        ) {
          throw new WorldStageRenderError(
            "CarrierFormatMismatch",
            `stage carrier ${JSON.stringify(cid)} visual ${carrier.visual.device}::${carrier.visual.node} disagrees with layout.carrier_models[${JSON.stringify(carrier.format)}] (${declaredDev}::${declaredNode})`,
            {
              carrier_id: cid,
              format: carrier.format,
              visual: { device: carrier.visual.device, node: carrier.visual.node },
              declared: { device: declaredDev, node: declaredNode },
            },
          );
        }
      }
      visual = {
        kind: "glb_node",
        device: carrier.visual.device,
        node: carrier.visual.node,
        template_key: `${carrier.visual.device}::${carrier.visual.node}`,
        standalone_model: standaloneModel,
      };
    } else {
      placeholderCount += 1;
      visual = {
        kind: "placeholder",
        format: carrier.visual.format,
        reason: carrier.visual.reason,
      };
    }
    stageCarriers.push({
      carrier_id: cid,
      port_id: portId,
      slot: [...carrier.slot],
      format: carrier.format,
      label: carrier.label,
      sealed: carrier.sealed,
      mesh_owner: "stage",
      visual,
      position_m: pose.position_m,
      yaw_rad: pose.yaw_rad,
      visible,
      tilt_fixture: layoutPort.fixture === "tilt",
    });
    activeOwners[cid] = {
      owner: "stage",
      port_id: portId,
      visual_kind: visual.kind,
    };
  }

  const deviceNativeMeshes = [];
  let visibleNativeCarrierCount = 0;
  for (const device of Object.keys(worldStage.device_native_meshes).sort()) {
    const nodesMap = worldStage.device_native_meshes[device];
    for (const node of Object.keys(nodesMap).sort()) {
      const entry = nodesMap[node];
      deviceNativeMeshes.push({
        device,
        node,
        port_id: entry.port_id,
        slot: [...entry.slot],
        visible: entry.visible,
        carrier_id: entry.carrier_id,
        mesh_owner: "device",
      });
      if (entry.visible && entry.carrier_id !== null) {
        visibleNativeCarrierCount += 1;
        activeOwners[entry.carrier_id] = {
          owner: "device",
          port_id: entry.port_id,
          device,
          node,
          visual_kind: "device_native",
        };
      }
    }
  }

  const deviceMeshState = {};
  for (const device of Object.keys(worldStage.device_mesh_state).sort()) {
    const fields = worldStage.device_mesh_state[device];
    const copy = {};
    for (const field of Object.keys(fields).sort()) {
      copy[field] = fields[field];
    }
    deviceMeshState[device] = copy;
  }

  const sortedActiveOwners = {};
  for (const cid of Object.keys(activeOwners).sort()) {
    sortedActiveOwners[cid] = activeOwners[cid];
  }

  return {
    schema_version: WORLD_STAGE_SCHEMA_VERSION,
    stage_carriers: stageCarriers,
    device_native_meshes: deviceNativeMeshes,
    device_mesh_state: deviceMeshState,
    device_internal_meshes: validated.internalMeshes,
    unmapped_slots: validated.unmappedSlots,
    unmapped_layout_ports: unmappedLayoutPorts,
    active_owners: sortedActiveOwners,
    summary: {
      schema_version: WORLD_STAGE_SCHEMA_VERSION,
      stage_carrier_count: stageCarriers.length,
      visible_native_carrier_count: visibleNativeCarrierCount,
      placeholder_count: placeholderCount,
      unmapped_slot_count: validated.unmappedSlots.length,
      unmapped_layout_port_count: unmappedLayoutPorts.length,
    },
  };
}

// Sanitize a reader device state so mechanical/status fields (tray_open, lamp state) continue to work
// while carrier native-mesh visibility fields are driven strictly by the validated world stage plan.
export function sanitizeReaderStateForWorldStage(plan, deviceId, rawReaderState = null, binding = null) {
  const sanitized = {};
  const trayField = binding?.trayState || "tray_open";
  if (isPlainObject(rawReaderState)) {
    if (typeof rawReaderState.state === "string") sanitized.state = rawReaderState.state;
    if (typeof rawReaderState.tray_open === "boolean") sanitized.tray_open = rawReaderState.tray_open;
    if (typeof rawReaderState[trayField] === "boolean") sanitized[trayField] = rawReaderState[trayField];
  }
  const meshFields = plan?.device_mesh_state?.[deviceId];
  if (isPlainObject(meshFields)) {
    for (const [field, value] of Object.entries(meshFields)) {
      sanitized[field] = value;
    }
  }
  return sanitized;
}

function applyDeviceWorldPoseOnce(localYup, devicePos, deviceYaw) {
  const [lx, ly, lz] = requireFiniteVec3(localYup, "device_local_yup_m");
  const [bx, by, bz] = requireFiniteVec3(devicePos, "device.position_m");
  const psi = requireFiniteNumber(deviceYaw, "device.yaw_rad");
  const cos = Math.cos(psi);
  const sin = Math.sin(psi);
  return [
    bx + lx * cos + lz * sin,
    by + ly,
    bz - lx * sin + lz * cos,
  ];
}

// Convert a checked-in combined_stage_layout.json spec (+ device panel_view dicts) into a standard
// Scene.showWorkcell(layout) layout object with single-transform verified port coordinates.
export function buildCombinedStageWorkcellLayout(combinedStageSpec, deviceViews = {}) {
  if (!isPlainObject(combinedStageSpec)) {
    throw new WorldStageRenderError("InvalidStageSchema", "combinedStageSpec must be an object");
  }
  const rawDevices = combinedStageSpec.devices;
  const rawModels = combinedStageSpec.models || {};
  const inputs = combinedStageSpec.projection_inputs;
  if (!isPlainObject(rawDevices) || !isPlainObject(inputs) || !Array.isArray(inputs.slot_port_map_entries)) {
    throw new WorldStageRenderError("InvalidStageSchema", "combinedStageSpec missing devices or projection_inputs");
  }

  const devices = {};
  for (const deviceId of Object.keys(rawDevices).sort()) {
    const dev = rawDevices[deviceId];
    const modelInfo = rawModels[dev.model_key] || {};
    const fallbackModel = normalizePanelModelUrl(modelInfo.path);
    const suppliedView = deviceViews[deviceId] || deviceViews[dev.asset] || {};
    const view = {
      model: suppliedView.model || fallbackModel,
      up_axis: suppliedView.up_axis || modelInfo.native_up_axis || "Z",
      ...suppliedView,
    };
    devices[deviceId] = {
      asset: dev.asset,
      position_m: requireFiniteVec3(dev.position_m, `devices.${deviceId}.position_m`),
      yaw_rad: dev.yaw_rad === undefined ? 0 : requireFiniteNumber(dev.yaw_rad, `devices.${deviceId}.yaw_rad`),
      view,
    };
  }

  const ports = {};
  for (const entry of inputs.slot_port_map_entries) {
    const spec = entry.port_spec;
    const geom = entry.geometry_binding;
    const portId = requireNonEmptyString(spec.port_id, "port_spec.port_id");
    let position_m;
    let yaw_rad = geom.carrier_relative_yaw_rad === undefined
      ? 0
      : requireFiniteNumber(geom.carrier_relative_yaw_rad, `${portId}.carrier_relative_yaw_rad`);
    if (geom.bound_to_device) {
      const dev = devices[geom.bound_to_device];
      if (!dev) {
        throw new WorldStageRenderError(
          "InvalidPortTransform",
          `port ${portId} references unknown device ${geom.bound_to_device}`,
          { port_id: portId, device: geom.bound_to_device },
        );
      }
      const localYup = geom.device_local_yup_m ?? geom.device_local_open_yup_m;
      const expectedWorld = geom.world_yup_m ?? geom.world_open_yup_m;
      position_m = applyDeviceWorldPoseOnce(localYup, dev.position_m, dev.yaw_rad);
      if (expectedWorld) {
        const expectedVec = requireFiniteVec3(expectedWorld, `${portId}.world_yup_m`);
        for (let axis = 0; axis < 3; axis++) {
          if (Math.abs(position_m[axis] - expectedVec[axis]) > 1e-6) {
            throw new WorldStageRenderError(
              "InvalidPortTransform",
              `port ${portId} world coordinate drift on axis ${axis}: computed ${position_m[axis]} vs declared ${expectedVec[axis]}`,
              { port_id: portId, computed: position_m, declared: expectedVec },
            );
          }
        }
      }
      yaw_rad = dev.yaw_rad + yaw_rad;
    } else {
      position_m = requireFiniteVec3(geom.world_yup_m, `${portId}.world_yup_m`);
    }

    const portOut = {
      device: spec.device ?? null,
      slot_kind: spec.slot_kind,
      native: Boolean(spec.native_mesh),
      position_m,
      yaw_rad,
    };
    if (!spec.device && spec.slot_kind === "bench") {
      // Flush bench staging port on Y=0 plane: do not add a legacy plate-nest riser under it.
      portOut.fixture = "none";
    }
    if (spec.device_mesh_node) portOut.device_mesh_node = spec.device_mesh_node;
    if (spec.device_mesh_field) portOut.device_mesh_field = spec.device_mesh_field;
    ports[portId] = portOut;
  }

  const carrier_model_assets = {};
  for (const [assetRefId, ref] of Object.entries(inputs.carrier_model_asset_refs || {})) {
    const modelEntry = rawModels[ref.model_key];
    carrier_model_assets[assetRefId] = {
      model: normalizePanelModelUrl(modelEntry?.path),
      node: ref.node,
      carrier_format: modelEntry?.carrier_format || null,
    };
  }

  const carrier_models = {};
  for (const [format, ref] of Object.entries(inputs.carrier_models || {})) {
    carrier_models[format] = {
      device: ref.device,
      node: ref.node,
      ...(carrier_model_assets[ref.device]?.model ? { model: carrier_model_assets[ref.device].model } : {}),
    };
  }

  const device_internal_meshes = mergeInternalMeshes(inputs.device_internal_meshes || {}, null);
  const layoutId = combinedStageSpec.metadata?.example_layout_id || "combined_stage_layout";

  return {
    id: layoutId,
    devices,
    ports,
    carrier_models,
    carrier_model_assets,
    device_internal_meshes,
  };
}

function canonicalizeValue(value) {
  if (Array.isArray(value)) return value.map(canonicalizeValue);
  if (isPlainObject(value)) {
    const out = {};
    for (const key of Object.keys(value).sort()) {
      out[key] = canonicalizeValue(value[key]);
    }
    return out;
  }
  return value;
}

export function canonicalWorldStagePlanJson(plan) {
  return JSON.stringify(canonicalizeValue(plan));
}
