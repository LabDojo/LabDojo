"""Panel-only Flex deck geometry, tip placement, and motion keyframes from existing transfer counters."""

import re

from labdojo.interfaces.panel_views import FLEX_CHANNELS
from labdojo.simulator import liquid_model


# Opentrons/opentrons, edge, shared-data/labware/definitions/2/opentrons_flex_96_tiprack_200ul/1.json:
# rows/columns from ordering, size from dimensions, and pitch from successive well centers.
ROWS = "ABCDEFGH"
RACK_COLUMNS = 12
RACK_CAPACITY = len(ROWS) * RACK_COLUMNS
TIP_RACK_MM = {
    "size": (127.75, 85.75, 99.0),  # dimensions
    "a1_xy": (14.38, 74.38),  # wells.A1.x/y, measured from the front left bottom corner
    "pitch": 9.0,  # wells.A2.x minus wells.A1.x, or wells.A1.y minus wells.B1.y
    "well_bottom_z": 1.5,  # wells.A1.z
    "well_depth": 97.5,  # wells.A1.depth
}
TIP_MM = {
    "length": 58.35,  # parameters.tipLength, also liquid/single_channel/p1000/default/3_5.json t200.defaultTipLength
    "overlap": 10.5,  # parameters.tipOverlap
    "upper_diameter": 5.59,  # wells.A1.diameter, used as a proxy for the upper outer diameter
    "lower_diameter_estimate": 1.0,  # preview estimate, lower outer diameter unavailable
    "straight_upper_length_estimate": 6.0,  # preview estimate, wall profile unavailable
}
TIP_MM["exposed_length"] = round(TIP_MM["length"] - TIP_MM["overlap"], 2)

# Opentrons/opentrons, edge, shared-data/labware/definitions/2/nest_1_reservoir_290ml/1.json.
RESERVOIR_MM = {
    "size": (127.76, 85.47, 44.4),  # dimensions
    "opening_xy": (106.8, 71.2),  # wells.A1.xDimension/yDimension
    "well_bottom_z": 4.85,  # wells.A1.z
    "well_depth": 39.55,  # wells.A1.depth
}

# Opentrons/opentrons, edge, shared-data/deck/definitions/5/ot3_standard.json.
OEM_SLOT_MM = {
    "size_xy": (128.0, 86.0),  # locations.addressableAreas D1.boundingBox
    "pitch_xy": (164.0, 107.0),  # locations.cutouts D2 minus D1, C1 minus D1
}
TRASH_MM = {
    "addressable_size": (225.0, 78.0, 40.0),  # movableTrashA1.boundingBox; proxy for bin exterior
    "offset_from_cutout_xy": (-90.25, 4.0),  # movableTrashA1.offsetFromCutoutFixture
}
TRASH_CENTER_XY_MM = tuple(round(offset + (extent - slot_extent) / 2, 2) for offset, extent, slot_extent in zip(
    TRASH_MM["offset_from_cutout_xy"], TRASH_MM["addressable_size"], OEM_SLOT_MM["size_xy"]))

# Opentrons/opentrons, edge, shared-data/labware/definitions/2/opentrons_flex_96_tiprack_adapter/1.json
# dimensions; stacking offset is in the tip rack definition's stackingOffsetWithLabware.
ADAPTER_MM = {"size": (156.5, 93.0, 132.0), "stacking_offset_z": 121.0}

# Opentrons/opentrons, edge, shared-data/pipette/definitions/2/geometry/
# {single,eight,ninety_six}_channel/p1000/3_5.json: nozzleMap and pipetteBoundingBoxOffsets.
# These reference dimensions are relative to the OEM mount. Use the GLB nodes as the render anchors.
OEM_HEADS_MM = {
    1: {"size_xy": (49.5, 64.0), "nozzle_a1_xy": (-8.0, -22.0)},
    8: {"size_xy": (50.0, 95.0), "nozzle_a1_xy": (-8.0, -16.0), "nozzle_h1_xy": (-8.0, -79.0)},
    96: {"size_xy": (161.0, 113.0), "nozzle_a1_xy": (-36.0, -25.5),
         "nozzle_h1_xy": (-36.0, -88.5), "nozzle_a12_xy": (63.0, -25.5)},
}

# Measured from the ChemLab-Assets opentrons_flex.glb slot nodes and inset mesh, design sections 0 and 2.
PREVIEW_SLOT_MM = {"pitch_xy": (180.0, 140.0), "seating_offset_z": 3.5}
RACK_SLOTS = ("B1", "A2")
RESERVOIR_SLOTS = ("C1", "D1")

# Motion chain and rest pose measured from ChemLab-Assets opentrons_flex.glb (Z-up, +Y rear, meters).
MOTION_NODES = ("flex__gantry_y", "flex__carriage_x", "flex__carriage_z")
REST_POSE_M = {"gantry_y": 0.0, "carriage_x": 0.0, "carriage_z": -0.22}
REST_NOZZLE_Z_M = 0.264
DECK_SLOT_Z_M = 0.165
DECK_SEATING_Z_M = round(DECK_SLOT_Z_M + PREVIEW_SLOT_MM["seating_offset_z"] / 1000.0, 6)
DECK_SLOT_XY_M = {
    f"{row}{col}": (round(-0.23 + (col - 1) * 0.18, 6), round(0.21 - row_idx * 0.14, 6))
    for row_idx, row in enumerate("ABCD")
    for col in (1, 2, 3)
}
# Panel sample plate geometry (panel/scene.js makePlate: 13 mm height seated at flex.destination Z = 0.170 m).
PLATE_PORT_Z_M = 0.170
PANEL_PLATE_HEIGHT_M = 0.013
WELL_PITCH_M = TIP_RACK_MM["pitch"] / 1000.0
# Preview Z estimates (design section 4.2): travel height clears tip rack top (0.2675 m) by 6.65 mm with a mounted
# 200 uL tip and stays 9 mm below the gantry beam (0.622 m) for the tallest 96-channel head (0.555 m at rest).
# Reservoir 1 mm bottom clearance and plate 9 mm below-top dispense depth are preview estimates.
TRAVEL_NOZZLE_Z_ESTIMATE_M = 0.322
RESERVOIR_BOTTOM_CLEARANCE_ESTIMATE_M = 0.001
PLATE_WELL_DISPENSE_DEPTH_ESTIMATE_M = 0.009
PICKUP_NOZZLE_Z_M = round(DECK_SEATING_Z_M + (TIP_RACK_MM["size"][2] - TIP_MM["overlap"]) / 1000.0, 6)
RESERVOIR_ASPIRATE_NOZZLE_Z_ESTIMATE_M = round(
    DECK_SEATING_Z_M + (RESERVOIR_MM["well_bottom_z"] + TIP_MM["exposed_length"]) / 1000.0
    + RESERVOIR_BOTTOM_CLEARANCE_ESTIMATE_M,
    6,
)
PLATE_WELL_NOZZLE_Z_ESTIMATE_M = round(
    PLATE_PORT_Z_M + PANEL_PLATE_HEIGHT_M - PLATE_WELL_DISPENSE_DEPTH_ESTIMATE_M
    + TIP_MM["exposed_length"] / 1000.0,
    6,
)
EJECT_NOZZLE_Z_ESTIMATE_M = TRAVEL_NOZZLE_Z_ESTIMATE_M

_WELL_RE = re.compile(r"^([A-H])([1-9]|1[0-2])$")
_COL_RE = re.compile(r"^A([1-9]|1[0-2]):H\1$")


def z_key_values_m():
    """Return the Z key values (nozzle face in Flex GLB meters), marking preview estimates."""
    return {
        "rest_nozzle": REST_NOZZLE_Z_M,
        "travel_nozzle_estimate": TRAVEL_NOZZLE_Z_ESTIMATE_M,
        "pickup_nozzle": PICKUP_NOZZLE_Z_M,
        "reservoir_aspirate_nozzle_estimate": RESERVOIR_ASPIRATE_NOZZLE_Z_ESTIMATE_M,
        "plate_well_nozzle_estimate": PLATE_WELL_NOZZLE_Z_ESTIMATE_M,
        "eject_nozzle_estimate": TRAVEL_NOZZLE_Z_ESTIMATE_M,
    }


def deck_slot_xy(slot):
    return DECK_SLOT_XY_M[slot]


def trash_xy():
    base_x, base_y = deck_slot_xy("A1")
    return (
        round(base_x + TRASH_CENTER_XY_MM[0] / 1000.0, 6),
        round(base_y + TRASH_CENTER_XY_MM[1] / 1000.0, 6),
    )


def well_xy(center_xy, row_index, column):
    cx, cy = center_xy
    return (
        round(cx + (column - 6.5) * WELL_PITCH_M, 6),
        round(cy + (3.5 - row_index) * WELL_PITCH_M, 6),
    )


def pickup_target_xy(channels, rack_slot, slots):
    rack_x, rack_y = deck_slot_xy(rack_slot)
    if channels == RACK_CAPACITY:
        return rack_x, rack_y
    first = slots[0]
    row_index = first % len(ROWS)
    column = first // len(ROWS) + 1
    if channels == len(ROWS):
        return round(rack_x + (column - 6.5) * WELL_PITCH_M, 6), rack_y
    return well_xy((rack_x, rack_y), row_index, column)


def plate_target_xy(channels, target):
    plate_xy = deck_slot_xy("D3")
    if channels == RACK_CAPACITY:
        return plate_xy
    if channels == len(ROWS):
        match = _COL_RE.fullmatch(target)
        if not match:
            raise ValueError(f"Invalid 8-channel column target: {target!r}")
        column = int(match.group(1))
        return round(plate_xy[0] + (column - 6.5) * WELL_PITCH_M, 6), plate_xy[1]
    match = _WELL_RE.fullmatch(target)
    if not match:
        raise ValueError(f"Invalid single-channel well target: {target!r}")
    row_index = ROWS.index(match.group(1))
    column = int(match.group(2))
    return well_xy(plate_xy, row_index, column)


def _source_target_xy_z(channels, dispense, deck):
    if dispense["source_kind"] == "stock":
        slot = next(
            (item["slot"] for item in deck["reservoirs"] if item["stock"] == dispense["source"]),
            None,
        )
        if slot is None:
            raise ValueError(f"Unknown Flex reservoir stock: {dispense['source']!r}")
        return deck_slot_xy(slot), RESERVOIR_ASPIRATE_NOZZLE_Z_ESTIMATE_M
    return plate_target_xy(channels, dispense["source"]), PLATE_WELL_NOZZLE_Z_ESTIMATE_M


def pose_for(x_m, y_m, nozzle_z_m):
    """Convert target head-center XY and nozzle-face Z (Flex GLB meters) to motion node translations."""
    return {
        "gantry_y": round(REST_POSE_M["gantry_y"] + y_m, 6),
        "carriage_x": round(REST_POSE_M["carriage_x"] + x_m, 6),
        "carriage_z": round(REST_POSE_M["carriage_z"] + (nozzle_z_m - REST_NOZZLE_Z_M), 6),
    }


def idle_flex_motion():
    return {
        "state": "idle",
        "rest_pose": dict(REST_POSE_M),
        "frames": [],
        "events": [],
        "segments": [],
        "timing": None,
        "z_key_m": z_key_values_m(),
    }


def _frame(t_s, x_m, y_m, nozzle_z_m, phase, dispense_index=None):
    return {
        "t_s": t_s,
        **pose_for(x_m, y_m, nozzle_z_m),
        "phase": phase,
        "dispense_index": dispense_index,
    }


def build_flex_motion(channels, deck, operation, tip_changes):
    """Generate time-aligned motion keyframes and discrete tip events for one Flex transfer step."""
    dispenses = operation["dispenses"]
    elapsed_s = operation["elapsed_s"]
    if not dispenses or elapsed_s is None or elapsed_s <= 0:
        return idle_flex_motion()
    started_s = float(operation["started_s"])
    travel_z = TRAVEL_NOZZLE_Z_ESTIMATE_M
    frames = []
    events = []
    segments = []

    if channels in (len(ROWS), RACK_CAPACITY):
        tip = dispenses[0]["tip"]
        knobs = liquid_model.validate_knobs({"tip": tip})
        asp_flow = float(knobs["aspirate_flow_ul_s"])
        disp_flow = float(knobs["dispense_flow_ul_s"])
        delay_s = float(knobs["delay_s"])
        tip_change_s = float(liquid_model.PARAMETERS["tip_change_s"]["value"]) if tip == "new" else 0.0

        t = started_s
        frames.append(_frame(t, 0.0, 0.0, REST_NOZZLE_Z_M, "rest", None))

        if tip_change_s > 0.0:
            t_end = t + tip_change_s
            segments.append({
                "kind": "tip_change", "started_s": t, "finished_s": t_end,
                "duration_s": tip_change_s, "dispense_index": 0,
            })
            eject_change = next((c for c in tip_changes if "eject" in c), None)
            pick_change = next((c for c in tip_changes if "pick" in c), None)
            frames.append(_frame(t + 0.12 * tip_change_s, 0.0, 0.0, travel_z, "lift", 0))
            if eject_change is not None:
                tx, ty = trash_xy()
                frames.append(_frame(t + 0.35 * tip_change_s, tx, ty, travel_z, "travel", 0))
                t_eject = t + 0.40 * tip_change_s
                frames.append(_frame(t_eject, tx, ty, travel_z, "eject", 0))
                events.append({
                    "t_s": t_eject, "dispense_index": 0,
                    "eject": eject_change["eject"], "mounted": list(eject_change["mounted"]),
                })
                pick_travel_f, pick_down_f = 0.65, 0.80
            else:
                pick_travel_f, pick_down_f = 0.45, 0.75
            if pick_change is not None:
                pick = pick_change["pick"]
                px, py = pickup_target_xy(channels, pick["rack"], pick["slots"])
                frames.append(_frame(t + pick_travel_f * tip_change_s, px, py, travel_z, "travel", 0))
                t_pick = t + pick_down_f * tip_change_s
                frames.append(_frame(t_pick, px, py, PICKUP_NOZZLE_Z_M, "pick", 0))
                events.append({
                    "t_s": t_pick, "dispense_index": 0,
                    "pick": pick, "mounted": list(pick_change["mounted"]),
                })
                frames.append(_frame(t_end, px, py, travel_z, "lift", 0))
            t = t_end

        for idx, dispense in enumerate(dispenses):
            src_xy, asp_z = _source_target_xy_z(channels, dispense, deck)
            dst_xy = plate_target_xy(channels, dispense["target"])
            asp_dur = float(dispense["volume_ul"]) / asp_flow
            disp_dur = float(dispense["volume_ul"]) / disp_flow
            del_dur = delay_s

            # Aspirate segment
            t_asp_end = t + asp_dur
            segments.append({
                "kind": "aspirate", "started_s": t, "finished_s": t_asp_end,
                "duration_s": asp_dur, "dispense_index": idx,
            })
            if idx == 0 and tip_change_s == 0.0:
                frames.append(_frame(t + 0.10 * asp_dur, 0.0, 0.0, travel_z, "lift", idx))
                frames.append(_frame(t + 0.35 * asp_dur, src_xy[0], src_xy[1], travel_z, "travel", idx))
                frames.append(_frame(t + 0.55 * asp_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
                frames.append(_frame(t + 0.80 * asp_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
                frames.append(_frame(t_asp_end, src_xy[0], src_xy[1], travel_z, "lift", idx))
            else:
                frames.append(_frame(t + 0.30 * asp_dur, src_xy[0], src_xy[1], travel_z, "travel", idx))
                frames.append(_frame(t + 0.50 * asp_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
                frames.append(_frame(t + 0.80 * asp_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
                frames.append(_frame(t_asp_end, src_xy[0], src_xy[1], travel_z, "lift", idx))
            t = t_asp_end

            # Dispense segment
            t_disp_end = t + disp_dur
            segments.append({
                "kind": "dispense", "started_s": t, "finished_s": t_disp_end,
                "duration_s": disp_dur, "dispense_index": idx,
            })
            frames.append(_frame(t + 0.35 * disp_dur, dst_xy[0], dst_xy[1], travel_z, "travel", idx))
            frames.append(_frame(t + 0.60 * disp_dur, dst_xy[0], dst_xy[1], PLATE_WELL_NOZZLE_Z_ESTIMATE_M, "dispense", idx))
            frames.append(_frame(t_disp_end, dst_xy[0], dst_xy[1], PLATE_WELL_NOZZLE_Z_ESTIMATE_M, "dispense", idx))
            t = t_disp_end

            # Delay segment
            t_del_end = t + del_dur
            segments.append({
                "kind": "delay", "started_s": t, "finished_s": t_del_end,
                "duration_s": del_dur, "dispense_index": idx,
            })
            if idx < len(dispenses) - 1:
                frames.append(_frame(t_del_end, dst_xy[0], dst_xy[1], travel_z, "lift", idx))
            else:
                frames.append(_frame(t + 0.35 * del_dur, dst_xy[0], dst_xy[1], travel_z, "lift", idx))
                frames.append(_frame(t + 0.75 * del_dur, 0.0, 0.0, travel_z, "travel", idx))
                frames.append(_frame(t_del_end, 0.0, 0.0, REST_NOZZLE_Z_M, "home", idx))
            t = t_del_end

        return {
            "state": "moving",
            "rest_pose": dict(REST_POSE_M),
            "frames": frames,
            "events": events,
            "segments": segments,
            "timing": {
                "mode": "nominal_transfer_duration",
                "intra_segment_timing": "panel_convention",
                "started_s": started_s,
                "finished_s": t,
                "elapsed_s": t - started_s,
            },
            "z_key_m": z_key_values_m(),
        }

    # Single-channel: even split across dispenses (matches B2 even_split_approximation).
    count = len(dispenses)
    per_dur = float(elapsed_s) / count
    by_index = {}
    for change in tip_changes:
        by_index.setdefault(change["dispense_index"], []).append(change)

    frames.append(_frame(started_s, 0.0, 0.0, REST_NOZZLE_Z_M, "rest", None))
    for idx, dispense in enumerate(dispenses):
        t0 = started_s + idx * per_dur
        t1 = started_s + (idx + 1) * per_dur
        segments.append({
            "kind": "transfer", "started_s": t0, "finished_s": t1,
            "duration_s": per_dur, "dispense_index": idx,
        })
        changes_i = by_index.get(idx, [])
        pre_eject = None
        pick_change = None
        post_eject = None
        for ch in changes_i:
            if "pick" in ch:
                pick_change = ch
            elif "eject" in ch:
                if pick_change is None and dispense["tip"] == "new":
                    pre_eject = ch
                else:
                    post_eject = ch

        if idx == 0:
            frames.append(_frame(t0 + 0.04 * per_dur, 0.0, 0.0, travel_z, "lift", idx))
        if pre_eject is not None:
            tx, ty = trash_xy()
            frames.append(_frame(t0 + 0.08 * per_dur, tx, ty, travel_z, "travel", idx))
            t_ej = t0 + 0.10 * per_dur
            frames.append(_frame(t_ej, tx, ty, travel_z, "eject", idx))
            events.append({
                "t_s": t_ej, "dispense_index": idx,
                "eject": pre_eject["eject"], "mounted": list(pre_eject["mounted"]),
            })
        if pick_change is not None:
            pick = pick_change["pick"]
            px, py = pickup_target_xy(channels, pick["rack"], pick["slots"])
            frames.append(_frame(t0 + 0.16 * per_dur, px, py, travel_z, "travel", idx))
            t_pk = t0 + 0.22 * per_dur
            frames.append(_frame(t_pk, px, py, PICKUP_NOZZLE_Z_M, "pick", idx))
            events.append({
                "t_s": t_pk, "dispense_index": idx,
                "pick": pick, "mounted": list(pick_change["mounted"]),
            })
            frames.append(_frame(t0 + 0.28 * per_dur, px, py, travel_z, "lift", idx))

        src_xy, asp_z = _source_target_xy_z(channels, dispense, deck)
        dst_xy = plate_target_xy(channels, dispense["target"])
        frames.append(_frame(t0 + 0.36 * per_dur, src_xy[0], src_xy[1], travel_z, "travel", idx))
        frames.append(_frame(t0 + 0.41 * per_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
        frames.append(_frame(t0 + 0.46 * per_dur, src_xy[0], src_xy[1], asp_z, "aspirate", idx))
        frames.append(_frame(t0 + 0.50 * per_dur, src_xy[0], src_xy[1], travel_z, "lift", idx))

        frames.append(_frame(t0 + 0.60 * per_dur, dst_xy[0], dst_xy[1], travel_z, "travel", idx))
        frames.append(_frame(t0 + 0.66 * per_dur, dst_xy[0], dst_xy[1], PLATE_WELL_NOZZLE_Z_ESTIMATE_M, "dispense", idx))
        frames.append(_frame(t0 + 0.72 * per_dur, dst_xy[0], dst_xy[1], PLATE_WELL_NOZZLE_Z_ESTIMATE_M, "dispense", idx))
        frames.append(_frame(t0 + 0.76 * per_dur, dst_xy[0], dst_xy[1], travel_z, "lift", idx))

        if post_eject is not None:
            tx, ty = trash_xy()
            frames.append(_frame(t0 + 0.84 * per_dur, tx, ty, travel_z, "travel", idx))
            t_ej = t0 + 0.86 * per_dur
            frames.append(_frame(t_ej, tx, ty, travel_z, "eject", idx))
            events.append({
                "t_s": t_ej, "dispense_index": idx,
                "eject": post_eject["eject"], "mounted": list(post_eject["mounted"]),
            })
        if idx == count - 1:
            frames.append(_frame(t0 + 0.94 * per_dur, 0.0, 0.0, travel_z, "travel", idx))
            frames.append(_frame(t1, 0.0, 0.0, REST_NOZZLE_Z_M, "home", idx))

    finished_s = started_s + float(elapsed_s)
    return {
        "state": "moving",
        "rest_pose": dict(REST_POSE_M),
        "frames": frames,
        "events": events,
        "segments": segments,
        "timing": {
            "mode": operation.get("per_transfer_timing") or "even_split_approximation",
            "intra_segment_timing": "panel_convention",
            "started_s": started_s,
            "finished_s": finished_s,
            "elapsed_s": float(elapsed_s),
        },
        "z_key_m": z_key_values_m(),
    }


def _deck_item(slot, kind):
    return {"slot": slot, "slot_node": f"flex__slot_{slot.lower()}", "node": f"flex_deck__{kind}_{slot.lower()}"}


def _nozzle_nodes(channels):
    if channels == 1:
        return ["flex__pipette__nozzle"]
    if channels == 8:
        return [f"flex__pipette_8ch__nozzle_{row.lower()}1" for row in ROWS]
    return [f"flex__pipette_96ch__nozzle_{row.lower()}{column:02d}"
            for column in range(1, RACK_COLUMNS + 1) for row in ROWS]


def _deck(channels, racks, stocks, plate_port):
    return {
        "kind": "preview",
        "tip_racks": [_deck_item(slot, "tip_rack") for slot in racks],
        "reservoirs": [_deck_item(slot, "reservoir") | {"stock": stock}
                       for slot, stock in zip(RESERVOIR_SLOTS, stocks)],
        "trash": _deck_item("A1", "trash") | {"center_offset_xy_mm": TRASH_CENTER_XY_MM},
        "plate": {"slot": "D3", "slot_node": "flex__slot_d3", "port": plate_port},
        "geometry_mm": {
            "tip": TIP_MM, "tip_rack": TIP_RACK_MM, "reservoir": RESERVOIR_MM, "trash": TRASH_MM,
            "oem_slot": OEM_SLOT_MM, "preview_slot": PREVIEW_SLOT_MM, "oem_head": OEM_HEADS_MM[channels],
            "oem_96_adapter": ADAPTER_MM | {"rendered": False},
        },
    }


def _pickup(rack_empty, head_channels, selected):
    """Return a rack and zero-based hole indices in channel order."""
    for rack, empty in rack_empty.items():
        if head_channels == 1:
            candidates = ((slot,) for slot in range(RACK_CAPACITY))
        elif head_channels == RACK_CAPACITY:
            candidates = (tuple(channel - 1 for channel in selected),)
        else:
            # All the selected nozzles must fit across the rows of one physical column.
            candidates = (tuple(column * len(ROWS) + channel - 1 for channel in selected)
                          for column in range(RACK_COLUMNS))
        for slots in candidates:
            if empty.isdisjoint(slots):
                return rack, slots
    raise ValueError("No Flex tip rack fits the selected channels")


class FlexTipState:
    """Project holes and mounted tips from public or workcell counters."""

    def __init__(self, asset, initial_tips, stocks, plate_port):
        if not 0 <= initial_tips <= len(RACK_SLOTS) * RACK_CAPACITY:
            raise ValueError("Flex preview tip inventory exceeds deck capacity")
        self.channels = FLEX_CHANNELS[asset]
        self.initial_tips = initial_tips
        rack_count = max(1, (initial_tips + RACK_CAPACITY - 1) // RACK_CAPACITY)
        self.rack_empty = {
            slot: set(range(max(0, initial_tips - index * RACK_CAPACITY), RACK_CAPACITY))
            for index, slot in enumerate(RACK_SLOTS[:rack_count])
        }
        self.mounted = []
        self.deck = _deck(self.channels, self.rack_empty, stocks, plate_port)
        self.head = {
            "node": "flex__pipette", "tips_node": "flex_head__tips",
            "nozzle_nodes": _nozzle_nodes(self.channels),
        }

    @property
    def remaining(self):
        return sum(RACK_CAPACITY - len(empty) for empty in self.rack_empty.values())

    def _project(self, selected, policies, *, discard_after=False):
        empty = {rack: slots.copy() for rack, slots in self.rack_empty.items()}
        mounted = set(self.mounted)
        changes = []

        def eject(channels, index):
            removed = mounted.intersection(channels)
            if removed:
                mounted.difference_update(removed)
                changes.append({"dispense_index": index, "eject": {"channels": sorted(removed)},
                                "mounted": sorted(mounted)})

        for index, policy in enumerate(policies):
            if policy == "new":
                eject(selected, index)
                rack, slots = _pickup(empty, self.channels, selected)
                empty[rack].update(slots)
                mounted.update(selected)
                changes.append({"dispense_index": index,
                                "pick": {"rack": rack, "slots": list(slots), "channels": list(selected)},
                                "mounted": sorted(mounted)})
            if discard_after:
                eject(selected, index)
        return empty, mounted, changes

    def plan_tip_changes(self, selected, policies, *, discard_after=False):
        """Project tip changes without mutating state (for pipette_started motion keyframes)."""
        _, _, changes = self._project(selected, policies, discard_after=discard_after)
        return changes

    def advance(self, selected, policies, *, tips_used, remaining, public_mounted, discard_after=False):
        """Apply one transfer receipt or workflow step, checking the projection before publishing it."""
        empty, mounted, changes = self._project(selected, policies, discard_after=discard_after)
        projected_remaining = sum(RACK_CAPACITY - len(slots) for slots in empty.values())
        if self.remaining - projected_remaining != tips_used or projected_remaining != remaining:
            raise ValueError("rack count mismatch: Flex rack holes disagree with the transfer tip counters")
        if sorted(mounted) != sorted(public_mounted):
            raise ValueError("mounted channels mismatch: Flex head differs from the transfer state")
        self.rack_empty = empty
        self.mounted = sorted(mounted)
        return changes

    def snapshot(self, *, tips_used=0, tip_changes=(), operation=None, receipt=None, public_state=None, motion=None):
        return {
            "channels": self.channels, "deck": self.deck, "head": self.head,
            "rack_empty": {rack: sorted(empty) for rack, empty in self.rack_empty.items()},
            "mounted": self.mounted, "tip_changes": list(tip_changes),
            "initial_tips": self.initial_tips, "tips_used": tips_used,
            "tips_used_total": self.initial_tips - self.remaining, "tips_remaining": self.remaining,
            "operation": operation, "receipt": receipt, "public_state": public_state,
            "motion": idle_flex_motion() if motion is None else motion,
        }
