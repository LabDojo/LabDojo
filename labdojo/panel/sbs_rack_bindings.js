// Wave S1 generic ANSI/SLAS SBS carrier rack bindings for the 3D panel.
// Registers model paths, exact footprint dimensions, slot array geometry, and carrier seating metadata
// for sbs_vial_rack_48, sbs_tube_rack_24, and sbs_pan_tray (matching labdojo/simulator/labware.py).

export const SBS_FOOTPRINT_M = Object.freeze({
  standard: "ANSI/SLAS 1-2004",
  width_m: 0.12776,
  depth_m: 0.08548,
});

export const SBS_RACK_BINDINGS = Object.freeze({
  sbs_vial_rack_48: Object.freeze({
    format: "sbs_vial_rack_48",
    model: "models/sbs_vial_rack_48.glb",
    root_node: "sbs_vial_rack_48",
    footprint: "sbs",
    category: "rack",
    accepted_child_footprints: Object.freeze(["vial"]),
    footprint_m: Object.freeze([0.12776, 0.08548]),
    height_m: 0.042,
    rows: 6,
    columns: 8,
    slot_count: 48,
    pitch_m: 0.0135,
    seat_origin_local_m: Object.freeze([0.0, 0.0, 0.0]),
    gripper_groove_y_m: 0.0085,
    maglev_carrier_offset_m: Object.freeze([0.0, 0.0, 0.0]),
    sample_slot_nodes: Object.freeze(["A01", "A08", "F01", "F08"]),
  }),
  sbs_tube_rack_24: Object.freeze({
    format: "sbs_tube_rack_24",
    model: "models/sbs_tube_rack_24.glb",
    root_node: "sbs_tube_rack_24",
    footprint: "sbs",
    category: "rack",
    accepted_child_footprints: Object.freeze(["tube"]),
    footprint_m: Object.freeze([0.12776, 0.08548]),
    height_m: 0.054,
    rows: 4,
    columns: 6,
    slot_count: 24,
    pitch_m: 0.0195,
    seat_origin_local_m: Object.freeze([0.0, 0.0, 0.0]),
    gripper_groove_y_m: 0.006,
    maglev_carrier_offset_m: Object.freeze([0.0, 0.0, 0.0]),
    sample_slot_nodes: Object.freeze(["A01", "A06", "D01", "D06"]),
  }),
  sbs_pan_tray: Object.freeze({
    format: "sbs_pan_tray",
    model: "models/sbs_pan_tray.glb",
    root_node: "sbs_pan_tray",
    footprint: "sbs",
    category: "rack",
    accepted_child_footprints: Object.freeze(["pan"]),
    footprint_m: Object.freeze([0.12776, 0.08548]),
    height_m: 0.022,
    rows: 4,
    columns: 6,
    slot_count: 24,
    pitch_m: 0.019,
    seat_origin_local_m: Object.freeze([0.0, 0.0, 0.0]),
    gripper_groove_y_m: 0.008,
    maglev_carrier_offset_m: Object.freeze([0.0, 0.0, 0.0]),
    sample_slot_nodes: Object.freeze(["A01", "A06", "D01", "D06"]),
  }),
});

export function sbsRackBindingFor(formatId) {
  return formatId ? (SBS_RACK_BINDINGS[formatId] ?? null) : null;
}

export function isSbsRackFormat(formatId) {
  return Boolean(sbsRackBindingFor(formatId));
}
