// Display-only workcell placement overrides for the 3D panel.
// The simulation and evaluation still use the layout TOML unchanged.
//
// Why this exists:
// 1. In "qpcr_quantification" (virtual_lab/examples/qpcr_workcell.toml), the absorbance reader model
//    overlaps the Flex model and its open tray would cross the arm column.
// 2. In "dye-workcell-extended" (labdojo/examples/extended_workcell.toml), display-only overrides align
//    the dual instrument rows around the central linear rail and elevated side benches per
//    docs/design/workcell_rail_carriage_spec.md while preserving exact simulation TOML coordinates.
export const WORKCELL_PLACEMENTS = {
  "qpcr_quantification": {
    "arm": {
      "position_m": [0.02, 0.0, 0.46]
    },
    "reader": {
      "position_m": [0.05, 0.0, -0.12]
    }
  },
  "dye-workcell-extended": {
    "arm": {
      "position_m": [0.345, 0.181, 0.8],
      "yaw_rad": 0.0
    },
    "flex": {
      "position_m": [-0.48, 0.175, 0.22],
      "yaw_rad": 0.0
    },
    "reader": {
      "position_m": [0.51, 0.175, 0.15],
      "yaw_rad": 0.0
    },
    "shaker": {
      "position_m": [1.1, 0.175, 0.35],
      "yaw_rad": 0.0
    },
    "heated_shaker": {
      "position_m": [1.7, 0.175, 0.245],
      "yaw_rad": 0.0
    },
    "incubator": {
      "position_m": [2.48, 0.175, 0.24],
      "yaw_rad": 0.0
    },
    "centrifuge": {
      "position_m": [1.1, 0.175, 1.35],
      "yaw_rad": 3.141592653589793
    },
    "sealer": {
      "position_m": [1.7, 0.175, 1.48],
      "yaw_rad": 3.141592653589793
    },
    "peeler": {
      "position_m": [2.48, 0.175, 1.42],
      "yaw_rad": 3.141592653589793
    }
  }
};

// Display-only central linear rail + carriage + dual-seat deck specification for multi-device workcells.
// Kept strictly synchronized with docs/design/workcell_rail_carriage_spec.md.
export const WORKCELL_RAIL_SPECS = {
  "dye-workcell-extended": {
    "rail": {
      "model": "models/workcells/dna_rail_automation/dna_empty_long_rail.glb",
      "position_m": [1.0, 0.0, 0.8],
      "scale": [1.0, 1.0, 1.0],
      "yaw_rad": 0.0,
      "axis_z_m": 0.8,
      "carriage_travel_x_m": [-0.55, 2.38],
      "default_park_x_m": 0.345
    },
    "carriage": {
      "model": "models/workcells/shared/rail_carriage.glb",
      "scale": [1.0, 1.0, 1.0],
      "yaw_rad": 0.0
    },
    "deck": {
      "model": "models/workcells/shared/dna_empty_deck.glb",
      "offset_from_carriage_m": [0.0, 0.151, 0.0],
      "scale": [1.0, 1.0, 0.7],
      "yaw_rad": 0.0,
      "work_surface_world_y_m": 0.181
    },
    "arm_mount": {
      "offset_from_carriage_m": [0.0, 0.181, 0.0],
      "yaw_rad": 0.0,
      "transit_stow_joints": [0.3, 0.0, 0.0, 0.0],
      "tcp_offset_m": 0.005,
      "grip_height_m": 0.0213,
      "approach_clearance_m": 0.06,
      "upper_arm_m": 0.225,
      "forearm_m": 0.21,
      "tool_m": 0.144,
      "tcp_rest_y_m": 0.03157,
      "lift_range_m": [0.0, 0.4],
      "j2_limit_rad": 1.5707963267948966,
      "j3_limit_rad": 2.9321531433504737
    },
    "deck_seats": {
      "deck_seat_a": {
        "seat_model": "models/workcells/shared/dna_empty_seat.glb",
        "seat_offset_from_carriage_m": [0.45, 0.181, 0.0],
        "plate_origin_local_to_carriage_m": [0.45, 0.205, 0.0],
        "plate_yaw_rad": 0.0,
        "tool_dir_xz": [1.0, 0.0],
        "ik_joints": [0.01373, 0.741087, -1.549673, 0.808586],
        "ik_by_side": {
          "rear": [0.01373, -0.741087, 1.549673, -0.808586],
          "front": [0.01373, 0.741087, -1.549673, 0.808586]
        },
        "approach_by_side": {
          "rear": [[0.3, -0.741087, 1.549673, -0.808586]],
          "front": [[0.3, 0.741087, -1.549673, 0.808586]]
        }
      },
      "deck_seat_b": {
        "seat_model": "models/workcells/shared/dna_empty_seat.glb",
        "seat_offset_from_carriage_m": [0.275, 0.181, 0.0],
        "plate_origin_local_to_carriage_m": [0.275, 0.205, 0.0],
        "plate_yaw_rad": 0.0,
        "tool_dir_xz": [1.0, 0.0],
        "ik_joints": [0.01373, 1.149614, -2.509269, 1.359655]
      }
    },
    "side_benches": {
      "bench_height_m": 0.175,
      "boxes": [
        { "name": "rear_bench_top", "center_m": [0.97, 0.165, 0.202], "size_m": [3.9, 0.02, 0.844] },
        { "name": "rear_bench_pedestal", "center_m": [0.97, 0.0775, 0.18], "size_m": [3.86, 0.155, 0.76] },
        { "name": "front_bench_top", "center_m": [1.26, 0.165, 1.41], "size_m": [3.1, 0.02, 0.82] },
        { "name": "front_bench_pedestal", "center_m": [1.26, 0.0775, 1.41], "size_m": [3.06, 0.155, 0.78] }
      ]
    },
    "device_access_parts": {
      "centrifuge": [
        { "node": "lid_hinge", "axis": [1, 0, 0], "radians": -1.5707963267948966 }
      ],
      "heated_shaker": [
        { "node": "ika_ks4000__hood", "axis": [1, 0, 0], "radians": -1.2 }
      ],
      "incubator": [
        { "node": "eppendorf_cellxpertc170i__outer_door", "axis": [0, 0, 1], "radians": -1.92 },
        { "node": "eppendorf_cellxpertc170i__inner_door_latch", "axis": [0, 1, 0], "radians": 1.5707963267948966 },
        { "node": "eppendorf_cellxpertc170i__inner_door", "axis": [0, 0, 1], "radians": -1.68 }
      ],
      "sealer": [
        { "node": "ahs__plate_carriage__00", "translation_m": [0.0, -0.13988, 0.0] },
        { "node": "ahs__plate_adapter__00", "translation_m": [0.0, -0.13988, 0.0] }
      ]
    },
    "port_display_overrides": {
      "buffer.in": { "position_m": [-0.12, 0.219, 1.22], "stand_base_y_m": 0.175 },
      "buffer.out": { "position_m": [0.2, 0.219, 1.22], "stand_base_y_m": 0.175 },
      "heated_shaker.platform": { "position_m": [1.7, 0.3855, 0.245] },
      "sealer.carrier": { "position_m": [1.7, 0.203, 1.17812] },
      "incubator.shelf": { "position_m": [2.48, 0.5853, 0.36] }
    },
    "station_stops": {
      "flex.destination": {
        "carriage_x_m": -0.46,
        "port_world_m": [-0.35, 0.345, 0.43],
        "tool_dir_xz": [0.0, -1.0],
        "plate_yaw_rad": 1.5707963267948966,
        "row": "rear",
        "ik_joints": [0.15373, 0.231015, 1.885644, -0.545863],
        "approach_waypoints": [
          [0.19873, -1.084759, 2.632236, 0.023319],
          [0.19873, 0.231015, 1.885644, -0.545863]
        ]
      },
      "buffer.in": {
        "carriage_x_m": -0.065,
        "port_world_m": [-0.12, 0.219, 1.22],
        "tool_dir_xz": [-1.0, 0.0],
        "plate_yaw_rad": 0.0,
        "row": "front",
        "ik_joints": [0.02773, -1.203907, -0.351224, -1.586461],
        "approach_waypoints": [
          [0.20873, 0.025124, -0.934011, -2.232705],
          [0.22, -1.203907, -0.351224, -1.586461]
        ]
      },
      "buffer.out": {
        "carriage_x_m": 0.255,
        "port_world_m": [0.2, 0.219, 1.22],
        "tool_dir_xz": [-1.0, 0.0],
        "plate_yaw_rad": 0.0,
        "row": "front",
        "ik_joints": [0.02773, -1.203907, -0.351224, -1.586461],
        "approach_waypoints": [
          [0.20873, 0.025124, -0.934011, -2.232705],
          [0.22, -1.203907, -0.351224, -1.586461]
        ]
      },
      "reader.tray": {
        "carriage_x_m": 0.345,
        "port_world_m": [0.405, 0.241, 0.51726],
        "tool_dir_xz": [-1.0, 0.0],
        "plate_yaw_rad": 0.0,
        "row": "rear",
        "ik_joints": [0.04973, 0.331324, 1.305056, 1.505212],
        "approach_waypoints": [
          [0.22873, -0.410906, 2.016333, 1.536166],
          [0.24, 0.331324, 1.305056, 1.505212]
        ]
      },
      "shaker.nest": {
        "carriage_x_m": 0.89,
        "port_world_m": [1.1, 0.2232, 0.35],
        "tool_dir_xz": [0.0, -1.0],
        "plate_yaw_rad": 1.5707963267948966,
        "row": "rear",
        "ik_joints": [0.03193, 0.46649, 1.061242, 0.043064],
        "approach_waypoints": [
          [0.24, 0.46649, 1.061242, 0.043064]
        ]
      },
      "centrifuge.rotor": {
        "carriage_x_m": 0.98,
        "port_world_m": [1.1, 0.475, 1.35],
        "tool_dir_xz": [0.0, 1.0],
        "plate_yaw_rad": -1.5707963267948966,
        "row": "front",
        "ik_joints": [0.28373, -1.115238, -0.355353, -0.100206],
        "approach_waypoints": [
          [0.39, 0.0, 0.0, 0.0],
          [0.39, -1.115238, -0.355353, -0.100206]
        ]
      },
      "sealer.carrier": {
        "carriage_x_m": 1.6,
        "port_world_m": [1.7, 0.203, 1.17812],
        "tool_dir_xz": [0.0, 1.0],
        "plate_yaw_rad": -1.5707963267948966,
        "row": "front",
        "ik_joints": [0.01173, -0.287927, -1.86659, 0.583721],
        "approach_waypoints": [
          [0.24, -0.287927, -1.86659, 0.583721]
        ]
      },
      "heated_shaker.platform": {
        "carriage_x_m": 1.6,
        "port_world_m": [1.7, 0.3855, 0.245],
        "tool_dir_xz": [0.0, -1.0],
        "plate_yaw_rad": 1.5707963267948966,
        "row": "rear",
        "ik_joints": [0.19423, 1.159558, 0.363327, 0.047911],
        "approach_waypoints": [
          [0.35, 0.0, 0.0, 0.0],
          [0.35, 1.159558, 0.363327, 0.047911]
        ]
      },
      "peeler.nest": {
        "carriage_x_m": 2.27,
        "port_world_m": [2.57, 0.268, 1.185],
        "tool_dir_xz": [1.0, 0.0],
        "plate_yaw_rad": 0.0,
        "row": "front",
        "ik_joints": [0.07673, -0.898511, -0.572713, 1.471224],
        "approach_waypoints": [
          [0.22873, 0.000044, -1.880529, 1.880485],
          [0.24, -0.898511, -0.572713, 1.471224]
        ]
      },
      "incubator.shelf": {
        "carriage_x_m": 2.375,
        "port_world_m": [2.48, 0.5853, 0.36],
        "tool_dir_xz": [0.0, -1.0],
        "plate_yaw_rad": 1.5707963267948966,
        "row": "rear",
        "ik_joints": [0.39403, 0.518345, 1.497705, -0.445253],
        "approach_waypoints": [
          [0.394, 0.0, 0.0, 0.0],
          [0.39403, -0.990764, 2.648869, -0.087308]
        ]
      }
    },
    "animation": {
      "playback_ms": 2200,
      "short_transfer_playback_ms": 1400,
      "short_transfer_threshold_m": 0.08
    }
  }
};

export function placementFor(layoutId, deviceId, device) {
  const override = WORKCELL_PLACEMENTS[layoutId]?.[deviceId];
  return {
    position_m: override?.position_m ?? device.position_m,
    yaw_rad: override?.yaw_rad ?? device.yaw_rad ?? 0,
  };
}

export function railSpecFor(layoutId) {
  return WORKCELL_RAIL_SPECS[layoutId] ?? null;
}

export function portOverrideFor(layoutId, portId) {
  return WORKCELL_RAIL_SPECS[layoutId]?.port_display_overrides?.[portId] ?? null;
}

export function portYawFor(layoutId, portId) {
  return WORKCELL_RAIL_SPECS[layoutId]?.station_stops?.[portId]?.plate_yaw_rad ?? 0;
}
