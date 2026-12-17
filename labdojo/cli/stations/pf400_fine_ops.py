"""PF400 fine-manipulation CLI station adapter (mode="fine_ops", opt-in).

Registers all 6 concrete Brooks PreciseFlex 400 arm variants from ARM_VARIANTS
(pf400_z400, pf400_z750, pf400_z1160, pf400_ext_z400, pf400_ext_z750, pf400_ext_z1160)
with orthogonal optional 5th-axis linear rail (rail_stroke_mm: None or 1000/1500/2000).
Legacy pf400.py / rail_arm.py / move_plate behavior remains completely untouched.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
from math import degrees, dist, isfinite, radians
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import plate_devices, transport_devices
from labdojo.simulator.arm_motion import Box
from labdojo.simulator.device_commands import ValidationError, arg
from labdojo.simulator.pf400_fine_kinematics import (
    ARM_VARIANTS,
    LABWARE_PROFILES,
    VALID_DOOR_FLAGS,
    DoorObstacleSpec,
    MotionBlocked,
    PF400FineController,
    build_door_obstacles,
)
from labdojo.simulator.pf400_mujoco_collision import (
    VALID_COLLISION_BACKENDS,
    assert_snapshot_collision_free as assert_mujoco_collision_free,
    is_available as mujoco_collision_is_available,
)
from labdojo.simulator.pf400_visual_obs import (
    DEFAULT_IMAGE_HEIGHT,
    DEFAULT_IMAGE_WIDTH,
    MAX_IMAGE_DIM,
    MIN_IMAGE_DIM,
    VALID_CAMERA_VIEWS,
    VALID_RENDER_BACKENDS,
    VisualSceneSnapshot,
    render_visual_observation,
    resolve_render_backend,
    snapshot_from_controller,
)
from labdojo.simulator.run_workcell import Workcell, load_toml

from ..errors import StationFault
from . import STATIONS, register
from .common import Station, StationAction, StationTiming, reject


MODE = "fine_ops"
ASSETS = tuple(ARM_VARIANTS.keys())
DEFAULT_APPROACH_MM = 30.0
PORT_SNAP_TOLERANCE_M = 0.005
OBSERVE_VIEW_OPTIONS = ("overview", "wrist", "side", "both", "all")
VISUAL_FIRST_HIDDEN_STATE_FIELDS = ("a1_orientation_deg", "lidded_plates", "parked_lids", "held_labware")

FAULTS = {
    "slip_drop": {
        "description": "Gripper closing force was too low for the carrier and it slipped during pick.",
        "fix": "recover <device>, inspect the carrier, and retry pick with higher force_n",
    },
    "crush_fault": {
        "description": "Gripper closing force exceeded the carrier safe limit and triggered a crush fault.",
        "fix": "recover <device>, inspect the carrier, and retry pick with lower force_n",
    },
    "tray_side_clearance_violation": {
        "description": "Gripper release opening width exceeded the slot lateral clearance ceiling while placing.",
        "fix": "recover <device>, then place with a narrower release_width_mm",
    },
}


@dataclass(frozen=True)
class PortPose:
    port_id: str
    tcp_m: tuple[float, float, float]
    gripper_yaw_deg: float | None = None
    approach: str = "vertical"
    allowed_approaches: tuple[str, ...] = ("vertical", "along", "across")
    expected_a1_deg: float | None = None
    slot_max_open_width_mm: float | None = None
    is_lid_park: bool = False
    readable_barcode_orientations_deg: tuple[float, ...] = (0.0, 180.0)


@dataclass
class CarrierRecord:
    item_id: str
    labware_type: str
    mass_g: float | None = None
    a1_orientation_deg: float = 0.0
    barcode: str | None = None
    barcode_present: bool = True
    is_workcell_plate: bool = False


@dataclass
class FineArm:
    device: str
    cell: Workcell
    gripper_port: str
    ctrl: PF400FineController
    port_poses: dict[str, PortPose]
    door_specs: tuple[DoorObstacleSpec, ...]
    items_by_port: dict[str, CarrierRecord] = field(default_factory=dict)
    plate_meta: dict[str, CarrierRecord] = field(default_factory=dict)
    held_record: CarrierRecord | None = None
    lidded_plates: set[str] = field(default_factory=set)
    parked_lids: dict[str, str] = field(default_factory=dict)
    current_port: str | None = None
    speed_pct: float = 50.0
    accel_g: float = 0.5
    motion_mode: str = "linear"
    part_present: bool = False
    faulted: bool = False
    fault_code: str | None = None
    last_splash: dict[str, Any] = field(default_factory=dict)
    auto_observe_views: tuple[str, ...] = ()
    visual_obs_width: int = DEFAULT_IMAGE_WIDTH
    visual_obs_height: int = DEFAULT_IMAGE_HEIGHT
    visual_obs_backend: str = "software"
    visual_first_obs: bool = False
    collision_backend: str = "kinematics"
    collision_ignored_ports: tuple[str, ...] = ()

    def export_replay_frames(self) -> dict[str, Any]:
        """Export the frozen schema_version=1 replay frame JSON for pf400_fine_replay.js."""
        return self.ctrl.export_replay_frames()


def export_replay_frames(session, device: str) -> dict[str, Any]:
    """Public helper to export frozen fine_ops replay frames from a Session and device ID."""
    arm = session.station_object(device)
    if not isinstance(arm, FineArm):
        raise ValueError(f"Device {device!r} is not a PF400 fine_ops station")
    return arm.export_replay_frames()


def _expand_view_option(view: str) -> tuple[str, ...]:
    if view == "both":
        return ("overview", "wrist")
    if view == "all":
        return VALID_CAMERA_VIEWS
    if view in VALID_CAMERA_VIEWS:
        return (view,)
    raise ValueError(f"Unknown camera view {view!r}; expected one of {OBSERVE_VIEW_OPTIONS}")


def _resolve_views(views: Sequence[str]) -> tuple[str, ...]:
    if isinstance(views, str) or not isinstance(views, Sequence):
        raise ValueError("views must be a sequence of camera view names")
    out: list[str] = []
    for item in views:
        if not isinstance(item, str):
            raise ValueError(f"Camera view must be a string, got {item!r}")
        for resolved in _expand_view_option(item):
            if resolved not in out:
                out.append(resolved)
    if not out:
        raise ValueError("At least one camera view is required")
    return tuple(out)


def _parse_visual_dim(value: Any, name: str, default: int) -> int:
    if value is None:
        return default
    if type(value) is not int or not (MIN_IMAGE_DIM <= value <= MAX_IMAGE_DIM):
        raise ValueError(f"{name} must be an integer in [{MIN_IMAGE_DIM}, {MAX_IMAGE_DIM}], got {value!r}")
    return value


def _parse_auto_observe_views(device: str, raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValueError(f"{device}.parameters.auto_observe_views must be a list of camera views")
    if not raw:
        return ()
    return _resolve_views(raw)


def capture_visual_snapshot(session, device: str) -> VisualSceneSnapshot:
    """Build a strictly public VisualSceneSnapshot from live PF400 fine_ops session state."""
    arm = session.station_object(device)
    if not isinstance(arm, FineArm):
        raise ValueError(f"Device {device!r} is not a PF400 fine_ops station")

    ports = {
        pid: {"position_m": [round(c, 6) for c in pose.tcp_m], "is_lid_park": bool(pose.is_lid_park)}
        for pid, pose in sorted(arm.port_poses.items())
    }
    items: dict[str, dict[str, Any]] = {}
    for pid in sorted(arm.port_poses):
        occ = _occupant_record(arm, pid)
        if occ is None or occ.item_id == arm.ctrl.holding:
            continue
        items[pid] = {
            "item_id": occ.item_id,
            "port": pid,
            "labware_type": occ.labware_type,
            "a1_orientation_deg": round(occ.a1_orientation_deg % 360.0, 3),
            "lidded": occ.item_id in arm.lidded_plates,
        }

    door_states: dict[str, dict[str, bool]] = {}
    for spec in arm.door_specs:
        dev_id = spec.device_id
        if dev_id not in door_states and dev_id in session.workcell.devices:
            raw_flags = _read_device_flags(session, dev_id)
            door_states[dev_id] = {
                flag: bool(raw_flags[flag])
                for flag in sorted(VALID_DOOR_FLAGS)
                if flag in raw_flags
            }

    return snapshot_from_controller(
        arm.ctrl,
        ports=ports,
        items=items,
        lidded_plates=tuple(sorted(arm.lidded_plates)),
        parked_lids=dict(sorted(arm.parked_lids.items())),
        door_states=door_states,
        door_obstacles=arm.door_specs,
        static_obstacles=arm.ctrl.obstacles,
        sim_time_s=round(float(session.workcell.time_s), 6),
    )


def _parse_visual_backend(device: str, raw: Any) -> str:
    if raw is None:
        return "software"
    if type(raw) is not str or raw not in VALID_RENDER_BACKENDS:
        raise ValueError(
            f"{device}.parameters.visual_obs_backend must be one of {VALID_RENDER_BACKENDS}, got {raw!r}"
        )
    return raw


def _parse_collision_backend(device: str, raw: Any) -> str:
    if raw is None:
        return "kinematics"
    if type(raw) is not str or raw not in VALID_COLLISION_BACKENDS:
        raise ValueError(
            f"{device}.parameters.collision_backend must be one of {VALID_COLLISION_BACKENDS}, got {raw!r}"
        )
    return raw


def _make_mujoco_collision_hook(session, arm: FineArm):
    """Build a pose-level real-GLB MuJoCo collision hook bound to live session state."""

    def _hook(
        fk,
        joints: tuple[float, float, float, float],
        rail_mm: float,
        _extra_obstacles: Sequence[Box],
    ) -> None:
        ports = {
            pid: {"position_m": [round(c, 6) for c in pose.tcp_m], "is_lid_park": bool(pose.is_lid_park)}
            for pid, pose in sorted(arm.port_poses.items())
        }
        items: dict[str, dict[str, Any]] = {}
        for pid in sorted(arm.port_poses):
            occ = _occupant_record(arm, pid)
            if occ is None or occ.item_id == arm.ctrl.holding:
                continue
            items[pid] = {
                "item_id": occ.item_id,
                "port": pid,
                "labware_type": occ.labware_type,
                "a1_orientation_deg": round(occ.a1_orientation_deg % 360.0, 3),
                "lidded": occ.item_id in arm.lidded_plates,
            }
        door_states: dict[str, dict[str, bool]] = {}
        for spec in arm.door_specs:
            dev_id = spec.device_id
            if dev_id not in door_states and dev_id in session.workcell.devices:
                raw_flags = _read_device_flags(session, dev_id)
                door_states[dev_id] = {
                    flag: bool(raw_flags[flag])
                    for flag in sorted(VALID_DOOR_FLAGS)
                    if flag in raw_flags
                }
        snap = VisualSceneSnapshot(
            arm_asset=arm.ctrl.variant.asset_id,
            joints=joints,
            fk=fk,
            gripper_width_mm=arm.ctrl.gripper_width_mm,
            rail_mm=float(rail_mm),
            rail_stroke_mm=arm.ctrl.rail_stroke_mm,
            rail_axis=arm.ctrl.rail_axis,
            base_m=arm.ctrl.base_m,
            base_yaw_rad=arm.ctrl.base_yaw_rad,
            holding=arm.ctrl.holding,
            held_labware=arm.ctrl.held_labware,
            a1_orientation_deg=arm.ctrl.a1_orientation_deg,
            ports=ports,
            items=items,
            lidded_plates=tuple(sorted(arm.lidded_plates)),
            parked_lids=dict(sorted(arm.parked_lids.items())),
            door_states=door_states,
            door_obstacles=arm.door_specs,
            static_obstacles=arm.ctrl.obstacles,
            sim_time_s=round(float(session.workcell.time_s), 6),
        )
        ignored = tuple(sorted({p for p in (arm.current_port, *arm.collision_ignored_ports) if p}))
        assert_mujoco_collision_free(snap, ignored_ports=ignored)

    return _hook


def render_visual_observations(
    session,
    device: str,
    *,
    views: Sequence[str] = ("overview",),
    width: int = DEFAULT_IMAGE_WIDTH,
    height: int = DEFAULT_IMAGE_HEIGHT,
    include_base64: bool = True,
    backend: str | None = None,
) -> list[dict[str, Any]]:
    """Render deterministic PNG visual observations for the requested camera views."""
    arm = session.station_object(device)
    if not isinstance(arm, FineArm):
        raise ValueError(f"Device {device!r} is not a PF400 fine_ops station")
    resolved_views = _resolve_views(views)
    w = _parse_visual_dim(width, "width", DEFAULT_IMAGE_WIDTH)
    h = _parse_visual_dim(height, "height", DEFAULT_IMAGE_HEIGHT)
    use_backend = arm.visual_obs_backend if backend is None else backend
    resolved_backend = resolve_render_backend(use_backend)
    snapshot = capture_visual_snapshot(session, device)
    return [
        render_visual_observation(
            snapshot,
            view=view,
            width=w,
            height=h,
            include_base64=include_base64,
            backend=resolved_backend,
        )
        for view in resolved_views
    ]


def _catalog(asset: str) -> dict[str, Any]:
    spec = ARM_VARIANTS[asset]
    instruments = load_toml(ROOT / "transport_assets.toml")["instruments"]
    if asset in instruments:
        base_entry = deepcopy(instruments[asset])
        base_manual = transport_devices.cli_manual(asset)
    else:
        base_entry = deepcopy(instruments["pf400_z750"])
        base_manual = deepcopy(transport_devices.cli_manual("pf400_z750"))
        arm_kind = "extended links" if spec.geometry_name == "pf400_extended" else "standard links"
        base_entry["label"] = (
            f"Brooks PreciseFlex 400 plate transfer arm "
            f"({int(spec.z_stroke_mm)} mm Z stroke, {arm_kind})"
        )
        base_entry["specifications"] = {
            "arm_z_stroke_mm": int(spec.z_stroke_mm),
            "robot_height_mm": int(spec.column_height_mm),
            "arm_links_mm": [int(spec.upper_mm), int(spec.forearm_mm)],
            "arm_horizontal_reach_mm": int(spec.horizontal_reach_mm),
            "joint_limits_deg": {"j2": int(spec.j2_limit_deg), "j3": int(spec.j3_limit_deg)},
            "max_payload_g": int(spec.max_payload_g),
            "repeatability_mm": spec.repeatability_mm,
        }
        # Some variants share a display mesh. Keep stroke and joint limits on the variant.
        from labdojo.simulator.pf400_visual_wgpu import PF400_GLB_BY_VARIANT

        view = dict(base_entry.get("view", {}))
        view["model"] = f"models/{PF400_GLB_BY_VARIANT[asset]}"
        view["display_name"] = f"PreciseFlex 400 ({int(spec.z_stroke_mm)} mm Z, {arm_kind})"
        base_entry["view"] = view
        base_manual["asset"] = asset
        base_manual["label"] = base_entry["label"]
    manual = base_manual | {
        "purpose": (
            f"Fine-grained 4-axis SCARA manipulation for {asset} "
            f"({int(spec.z_stroke_mm)} mm Z stroke, {int(spec.horizontal_reach_mm)} mm horizontal reach, "
            f"{int(spec.max_payload_g)} g max payload) with optional orthogonal linear rail."
        ),
        "principle": (
            f"Brooks PreciseFlex 400 ({asset}) in fine_ops mode: joint-space and Cartesian IK motion, "
            f"servo gripper width/force control, dynamic instrument door collision checks, "
            f"transit splash physics on unlidded/unsealed liquid plates, lid delid/relid evaporation "
            f"coupling, and barcode inspection."
        ),
    }
    return base_entry | {
        "implementation": "cli_station",
        "states": ["idle", "faulted"],
        "initial_state": "idle",
        "capabilities": list(_ACTION_NAMES),
        "parameters": {"gripper_capacity": 1},
        "ports": {"gripper": {"accepts": ["microplate_96"], "capacity": 1}},
        "manual": manual,
    }


def _finite_number(value: Any, name: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _vec3(value: Any, name: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must be a 3-element numeric sequence")
    return (_finite_number(value[0], f"{name}[0]"),
            _finite_number(value[1], f"{name}[1]"),
            _finite_number(value[2], f"{name}[2]"))


def _parse_port_poses(cell: Workcell, device: str, params: Mapping[str, Any]) -> dict[str, PortPose]:
    poses: dict[str, PortPose] = {}
    lid_parks = set(params.get("lid_park_ports") or ())
    raw_poses = params.get("port_poses_mm") or {}
    if not isinstance(raw_poses, Mapping):
        raise ValueError(f"{device}.parameters.port_poses_mm must be a mapping")

    # Seed defaults from Workcell ports (excluding gripper ports).
    for port_id, port in cell.ports.items():
        if port.get("asset_port") == "gripper":
            continue
        pos_m = port.get("position_m")
        if isinstance(pos_m, (list, tuple)) and len(pos_m) == 3:
            poses[port_id] = PortPose(
                port_id=port_id,
                tcp_m=_vec3(pos_m, f"ports.{port_id}.position_m"),
                is_lid_park=(port_id in lid_parks),
            )

    # Apply explicit per-port fine_ops pose overrides and constraints.
    for port_id, spec in raw_poses.items():
        if not isinstance(spec, Mapping):
            raise ValueError(f"{device}.parameters.port_poses_mm.{port_id} must be a mapping")
        base_tcp = poses[port_id].tcp_m if port_id in poses else None
        if all(key in spec for key in ("x_mm", "y_mm", "z_mm")):
            tcp_m = (
                _finite_number(spec["x_mm"], f"{port_id}.x_mm") / 1000.0,
                _finite_number(spec["y_mm"], f"{port_id}.y_mm") / 1000.0,
                _finite_number(spec["z_mm"], f"{port_id}.z_mm") / 1000.0,
            )
        elif base_tcp is not None:
            tcp_m = base_tcp
        else:
            raise ValueError(f"{device}.parameters.port_poses_mm.{port_id} requires x_mm, y_mm, z_mm")
        approach = str(spec.get("approach", "vertical"))
        if approach not in ("vertical", "along", "across"):
            raise ValueError(f"{port_id}.approach must be vertical, along, or across")
        allowed_raw = spec.get("allowed_approaches", ("vertical", "along", "across"))
        allowed = tuple(str(item) for item in allowed_raw)
        if not allowed or any(item not in ("vertical", "along", "across") for item in allowed):
            raise ValueError(f"{port_id}.allowed_approaches contains invalid axis")
        yaw = None if spec.get("gripper_yaw_deg") is None else _finite_number(spec["gripper_yaw_deg"], f"{port_id}.gripper_yaw_deg")
        exp_a1 = None if spec.get("expected_a1_deg") is None else _finite_number(spec["expected_a1_deg"], f"{port_id}.expected_a1_deg")
        slot_max = (
            None if spec.get("slot_max_open_width_mm") is None
            else _finite_number(spec["slot_max_open_width_mm"], f"{port_id}.slot_max_open_width_mm")
        )
        readable_raw = spec.get("barcode_orientations_deg", (0.0, 180.0))
        readable = tuple(_finite_number(v, f"{port_id}.barcode_orientations_deg") for v in readable_raw)
        poses[port_id] = PortPose(
            port_id=port_id,
            tcp_m=tcp_m,
            gripper_yaw_deg=yaw,
            approach=approach,
            allowed_approaches=allowed,
            expected_a1_deg=exp_a1,
            slot_max_open_width_mm=slot_max,
            is_lid_park=bool(spec.get("is_lid_park", port_id in lid_parks)),
            readable_barcode_orientations_deg=readable,
        )
    return poses


def _parse_door_specs(
    session,
    device: str,
    params: Mapping[str, Any],
    port_poses: Mapping[str, PortPose],
) -> tuple[DoorObstacleSpec, ...]:
    specs: list[DoorObstacleSpec] = []
    explicit_pairs: set[tuple[str, str]] = set()
    raw_doors = params.get("door_obstacles") or ()
    if not isinstance(raw_doors, (list, tuple)):
        raise ValueError(f"{device}.parameters.door_obstacles must be a list")
    for idx, entry in enumerate(raw_doors):
        if not isinstance(entry, Mapping):
            raise ValueError(f"{device}.parameters.door_obstacles[{idx}] must be a mapping")
        dev_id = str(entry["device"])
        flag = str(entry["flag"])
        if flag not in VALID_DOOR_FLAGS:
            raise ValueError(f"Unsupported door flag {flag!r} for {dev_id}")
        part_name = str(entry.get("part_name") or f"{dev_id}.{flag.removesuffix('_open')}")
        closed_raw = entry["closed_box_m"]
        if not isinstance(closed_raw, (list, tuple)) or len(closed_raw) != 2:
            raise ValueError(f"{part_name}: closed_box_m must be [[lx,ly,lz], [hx,hy,hz]]")
        closed_box = Box(part_name, _vec3(closed_raw[0], f"{part_name}.min"), _vec3(closed_raw[1], f"{part_name}.max"))
        open_box = None
        if entry.get("open_box_m") is not None:
            open_raw = entry["open_box_m"]
            if not isinstance(open_raw, (list, tuple)) or len(open_raw) != 2:
                raise ValueError(f"{part_name}: open_box_m must be [[lx,ly,lz], [hx,hy,hz]]")
            open_box = Box(
                f"{part_name}_open",
                _vec3(open_raw[0], f"{part_name}.open.min"),
                _vec3(open_raw[1], f"{part_name}.open.max"),
            )
        specs.append(DoorObstacleSpec(dev_id, flag, part_name, closed_box, open_box))
        explicit_pairs.add((dev_id, flag))

    # Auto-derive closed door boxes around ports of other Workcell instruments exposing door/lid/hood/tray flags.
    cell = session.workcell
    for other_dev, instance in sorted(cell.devices.items()):
        if other_dev == device:
            continue
        state = _read_device_flags(session, other_dev)
        station = STATIONS.get(instance["asset"])
        candidate_flags: list[str] = []
        if station is not None and station.access is not None:
            candidate_flags.append(f"{station.access}_open")
        for flag in sorted(VALID_DOOR_FLAGS):
            if flag in state and flag not in candidate_flags:
                candidate_flags.append(flag)
        if not candidate_flags:
            continue
        dev_ports = [pid for pid, port in cell.ports.items() if port.get("device") == other_dev and pid in port_poses]
        if not dev_ports:
            continue
        for flag in candidate_flags:
            if (other_dev, flag) in explicit_pairs or flag not in VALID_DOOR_FLAGS:
                continue
            part_name = f"{other_dev}.{flag.removesuffix('_open')}"
            px, py, pz = port_poses[dev_ports[0]].tcp_m
            closed_box = Box(part_name, (px - 0.09, py - 0.02, pz - 0.07), (px + 0.09, py + 0.14, pz + 0.07))
            specs.append(DoorObstacleSpec(other_dev, flag, part_name, closed_box))
            explicit_pairs.add((other_dev, flag))
    return tuple(specs)


def _read_device_flags(session, device_id: str) -> dict[str, Any]:
    state: dict[str, Any] = {}
    kernel_obj = session.device_object(device_id)
    if kernel_obj is not None and hasattr(kernel_obj, "inspect"):
        inspected = kernel_obj.inspect()
        if isinstance(inspected, Mapping):
            state.update(inspected)
    asset = session.workcell.devices[device_id]["asset"]
    station = STATIONS.get(asset)
    if station is not None and station.public_state is not None:
        st_obj = session.station_object(device_id)
        if st_obj is not None:
            pub = station.public_state(st_obj)
            if isinstance(pub, Mapping):
                state.update(pub)
    return state


def _live_door_obstacles(session, arm: FineArm) -> tuple[Box, ...]:
    if not arm.door_specs:
        return ()
    states: dict[str, dict[str, Any]] = {}
    for spec in arm.door_specs:
        if spec.device_id not in states and spec.device_id in session.workcell.devices:
            states[spec.device_id] = _read_device_flags(session, spec.device_id)
    return build_door_obstacles(states, arm.door_specs)


def _parse_static_obstacles(device: str, params: Mapping[str, Any]) -> tuple[Box, ...]:
    raw = params.get("static_obstacles_m") or ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"{device}.parameters.static_obstacles_m must be a list")
    boxes: list[Box] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise ValueError(f"{device}.parameters.static_obstacles_m[{idx}] must be a mapping")
        name = str(entry["name"])
        boxes.append(Box(name, _vec3(entry["min_m"], f"{name}.min_m"), _vec3(entry["max_m"], f"{name}.max_m")))
    return tuple(boxes)


def _setup(session, device: str) -> FineArm:
    cell = session.workcell
    instance = cell.devices[device]
    asset = instance["asset"]
    params = dict(instance.get("parameters") or {})
    gripper_port = f"{device}.gripper"
    port_def = cell.ports.get(gripper_port, {})
    if port_def.get("device") != device or port_def.get("asset_port") != "gripper":
        raise ValueError(f"Missing gripper port binding {gripper_port!r} for {device}")

    base_m = _vec3(params.get("base_m", instance.get("position_m", (0.0, 0.0, 0.0))), f"{device}.base_m")
    base_yaw_rad = _finite_number(params.get("base_yaw_rad", instance.get("yaw_rad", 0.0)), f"{device}.base_yaw_rad")
    elbow_sign = int(params.get("elbow_sign", 1))
    rail_stroke_raw = params.get("rail_stroke_mm")
    rail_stroke_mm = None if rail_stroke_raw is None else _finite_number(rail_stroke_raw, f"{device}.rail_stroke_mm")
    rail_axis = _vec3(params.get("rail_axis", (1.0, 0.0, 0.0)), f"{device}.rail_axis")
    initial_rail_mm = _finite_number(params.get("initial_rail_mm", 0.0), f"{device}.initial_rail_mm")
    initial_joints = params.get("initial_joints")
    initial_width = params.get("initial_gripper_width_mm")
    legacy_j2 = bool(params.get("legacy_j2_limit", False))
    obstacles = _parse_static_obstacles(device, params)

    ctrl = PF400FineController(
        variant=asset,
        base_m=base_m,
        base_yaw_rad=base_yaw_rad,
        elbow_sign=elbow_sign,
        rail_stroke_mm=rail_stroke_mm,
        rail_axis=rail_axis,
        initial_joints=initial_joints,
        initial_rail_mm=initial_rail_mm,
        initial_gripper_width_mm=initial_width,
        obstacles=obstacles,
        legacy_j2_limit=legacy_j2,
    )
    port_poses = _parse_port_poses(cell, device, params)
    door_specs = _parse_door_specs(session, device, params, port_poses)

    auto_observe_views = _parse_auto_observe_views(device, params.get("auto_observe_views"))
    visual_obs_width = _parse_visual_dim(params.get("visual_obs_width"), f"{device}.visual_obs_width", DEFAULT_IMAGE_WIDTH)
    visual_obs_height = _parse_visual_dim(params.get("visual_obs_height"), f"{device}.visual_obs_height", DEFAULT_IMAGE_HEIGHT)
    visual_obs_backend = _parse_visual_backend(device, params.get("visual_obs_backend"))
    collision_backend = _parse_collision_backend(device, params.get("collision_backend"))
    if collision_backend == "mujoco" and not mujoco_collision_is_available():
        raise RuntimeError(
            f"{device}.parameters.collision_backend='mujoco' requires optional MuJoCo dependencies. "
            "Install with: pip install -e '.[visual-mujoco]'"
        )
    visual_first_raw = params.get("visual_first_obs", False)
    if type(visual_first_raw) is not bool:
        raise ValueError(f"{device}.parameters.visual_first_obs must be a boolean")

    arm = FineArm(
        device=device,
        cell=cell,
        gripper_port=gripper_port,
        ctrl=ctrl,
        port_poses=port_poses,
        door_specs=door_specs,
        speed_pct=_finite_number(params.get("speed_pct", 50.0), f"{device}.speed_pct"),
        accel_g=_finite_number(params.get("accel_g", 0.5), f"{device}.accel_g"),
        motion_mode=str(params.get("motion_mode", "linear")),
        auto_observe_views=auto_observe_views,
        visual_obs_width=visual_obs_width,
        visual_obs_height=visual_obs_height,
        visual_obs_backend=visual_obs_backend,
        visual_first_obs=visual_first_raw,
        collision_backend=collision_backend,
    )
    if collision_backend == "mujoco":
        arm.ctrl.pose_collision_hook = _make_mujoco_collision_hook(session, arm)

    # Register Workcell plate metadata and initial lid states.
    default_a1 = params.get("default_plate_a1_deg") or {}
    default_mass = params.get("default_plate_mass_g") or {}
    initial_lidded = set(params.get("initial_lidded_plates") or ())
    for pid in cell.plate_ids():
        plate = cell.plate_by_id(pid)
        lidded = pid in initial_lidded or bool(getattr(plate, "lidded", False))
        if lidded:
            plate_devices.set_plate_lidded(plate, True)
            arm.lidded_plates.add(pid)
        labware_type = plate.format if plate.format in LABWARE_PROFILES else "microplate_96"
        arm.plate_meta[pid] = CarrierRecord(
            item_id=pid,
            labware_type=labware_type,
            mass_g=None if pid not in default_mass else _finite_number(default_mass[pid], f"default_plate_mass_g.{pid}"),
            a1_orientation_deg=_finite_number(default_a1.get(pid, 0.0), f"default_plate_a1_deg.{pid}") % 360.0,
            barcode=pid,
            barcode_present=True,
            is_workcell_plate=True,
        )

    # Register non-plate labware or per-port overrides from initial_items.
    raw_items = params.get("initial_items") or {}
    if not isinstance(raw_items, Mapping):
        raise ValueError(f"{device}.parameters.initial_items must be a mapping")
    for port_id, item_cfg in raw_items.items():
        if not isinstance(item_cfg, Mapping):
            raise ValueError(f"{device}.parameters.initial_items.{port_id} must be a mapping")
        item_id = str(item_cfg["item_id"])
        labware_type = str(item_cfg.get("labware_type", "microplate_96"))
        if labware_type not in LABWARE_PROFILES:
            raise ValueError(f"Unknown labware_type {labware_type!r} for {item_id}")
        mass_g = None if item_cfg.get("mass_g") is None else _finite_number(item_cfg["mass_g"], f"{item_id}.mass_g")
        a1_deg = _finite_number(item_cfg.get("a1_orientation_deg", 0.0), f"{item_id}.a1_orientation_deg") % 360.0
        barcode = str(item_cfg.get("barcode", item_id))
        barcode_present = bool(item_cfg.get("barcode_present", True))
        if item_id in arm.plate_meta:
            rec = arm.plate_meta[item_id]
            rec.labware_type = labware_type
            if mass_g is not None:
                rec.mass_g = mass_g
            rec.a1_orientation_deg = a1_deg
            rec.barcode = barcode
            rec.barcode_present = barcode_present
            if item_cfg.get("lidded"):
                plate_devices.set_plate_lidded(cell.plate_by_id(item_id), True)
                arm.lidded_plates.add(item_id)
        else:
            arm.items_by_port[port_id] = CarrierRecord(
                item_id=item_id,
                labware_type=labware_type,
                mass_g=mass_g,
                a1_orientation_deg=a1_deg,
                barcode=barcode,
                barcode_present=barcode_present,
                is_workcell_plate=False,
            )
            if item_cfg.get("lidded"):
                arm.lidded_plates.add(item_id)
    return arm


def _public_state(arm: FineArm) -> dict[str, Any]:
    fk = arm.ctrl.current_fk
    lift_m, j2_rad, j3_rad, j4_rad = arm.ctrl.joints
    state = {
        "state": "faulted" if arm.faulted else "idle",
        "variant": arm.ctrl.variant.asset_id,
        "lift_mm": round(lift_m * 1000.0, 3),
        "joints_deg": {
            "j2_deg": round(degrees(j2_rad), 3),
            "j3_deg": round(degrees(j3_rad), 3),
            "j4_deg": round(degrees(j4_rad), 3),
        },
        "gripper_yaw_deg": round(fk.gripper_yaw_deg, 3),
        "gripper_width_mm": round(arm.ctrl.gripper_width_mm, 3),
        "measured_width_mm": round(arm.ctrl.measured_width_mm, 3),
        "grip_force_n": round(arm.ctrl.grip_force_n, 3),
        "part_present": bool(arm.part_present or arm.ctrl.holding is not None),
        "rail_stroke_mm": arm.ctrl.rail_stroke_mm,
        "rail_mm": round(arm.ctrl.rail_mm, 3),
        "tcp_mm": [round(coord * 1000.0, 3) for coord in fk.tcp_m],
        "elbow_sign": int(arm.ctrl.elbow_sign),
        "speed_pct": round(arm.speed_pct, 3),
        "motion_mode": arm.motion_mode,
        "holding": arm.ctrl.holding,
        "held_labware": arm.ctrl.held_labware,
        "held_mass_g": round(arm.ctrl.held_mass_g, 3),
        "a1_orientation_deg": round(arm.ctrl.a1_orientation_deg % 360.0, 3),
        "lidded_plates": sorted(arm.lidded_plates),
        "parked_lids": dict(sorted(arm.parked_lids.items())),
        "fault_code": arm.fault_code,
    }
    if arm.visual_first_obs:
        for hidden_field in VISUAL_FIRST_HIDDEN_STATE_FIELDS:
            state.pop(hidden_field, None)
        state["visual_first_obs"] = True
        state["camera_views"] = list(VALID_CAMERA_VIEWS)
        state["visual_obs_backend"] = arm.visual_obs_backend
    if arm.collision_backend != "kinematics":
        state["collision_backend"] = arm.collision_backend
    return state


def _evaluator_state(arm: FineArm | None) -> dict[str, Any]:
    if arm is None:
        return {}
    return {
        "variant": arm.ctrl.variant.asset_id,
        "rail_stroke_mm": arm.ctrl.rail_stroke_mm,
        "frame_count": len(arm.ctrl.export_replay_frames()["frames"]),
        "fault_code": arm.fault_code,
        "last_splash": dict(arm.last_splash),
    }


def _held_workcell_plate(arm: FineArm):
    holding = arm.ctrl.holding
    if holding is None or holding not in arm.plate_meta:
        return None
    return arm.cell.plate_by_id(holding)


def _advance_workcell(session, duration_s: float) -> None:
    if duration_s <= 0.0:
        return
    with session.synchronous_clock(duration_s=duration_s):
        session.workcell.time_s += duration_s
        session.workcell.settle()


def _detect_port_at_tcp(arm: FineArm) -> str | None:
    tcp = arm.ctrl.current_fk.tcp_m
    best_port, best_dist = None, PORT_SNAP_TOLERANCE_M
    for port_id, pose in arm.port_poses.items():
        d = dist(tcp, pose.tcp_m)
        if d <= best_dist:
            best_port, best_dist = port_id, d
    return best_port


def _occupant_record(arm: FineArm, port: str) -> CarrierRecord | None:
    pid = arm.cell.occupant(port)
    if pid is not None and pid in arm.plate_meta:
        return arm.plate_meta[pid]
    return arm.items_by_port.get(port)


def _carrier_mass_g(arm: FineArm, rec: CarrierRecord) -> float:
    if rec.mass_g is not None:
        return rec.mass_g
    profile = LABWARE_PROFILES[rec.labware_type]
    mass = profile.empty_mass_g
    if rec.is_workcell_plate:
        plate = arm.cell.plate_by_id(rec.item_id)
        liquid_ul = sum(float(w.volume_ul) for w in plate.wells.values())
        mass += liquid_ul * 0.001
    if rec.item_id in arm.lidded_plates and rec.labware_type != "lidded_microplate_96":
        mass += LABWARE_PROFILES["plate_lid"].empty_mass_g
    return round(mass, 4)


def _transfer_plate_to_gripper(cell: Workcell, pid: str, source_port: str, gripper_port: str) -> None:
    cell.settle()
    plate = cell.plate_by_id(pid)
    port_info = cell.ports.get(source_port, {})
    owner = port_info.get("device")
    asset_port = port_info.get("asset_port")
    if owner is not None:
        seat = (owner, asset_port) if (owner, asset_port) in cell.seat_methods else None
        if owner in cell.plate_devices:
            dev = cell.plate_devices[owner]
            dev.advance_to(cell.time_s)
            if seat is not None:
                _, unload_name = cell.seat_methods[seat]
                getattr(dev, unload_name)(asset_port)
            else:
                dev.unload_plate()
        elif owner in cell.readers:
            reader = cell.readers[owner]
            reader.advance_to(cell.time_s)
            if seat is not None:
                _, unload_name = cell.seat_methods[seat]
                getattr(reader, unload_name)(asset_port)
            else:
                reader.unload_plate()
    if pid in cell.extra_plates:
        cell.extra_locations[pid] = gripper_port
    else:
        cell.location = gripper_port


def _transfer_plate_to_port(cell: Workcell, pid: str, target_port: str) -> None:
    cell.settle()
    plate = cell.plate_by_id(pid)
    if target_port in cell.ports:
        cell.require_plate_port(target_port, plate=plate)
    if pid in cell.extra_plates:
        cell.extra_locations[pid] = target_port
    else:
        cell.location = target_port
    port_info = cell.ports.get(target_port, {})
    owner = port_info.get("device")
    asset_port = port_info.get("asset_port")
    if owner is not None:
        seat = (owner, asset_port) if (owner, asset_port) in cell.seat_methods else None
        if owner in cell.plate_devices:
            dev = cell.plate_devices[owner]
            dev.advance_to(cell.time_s)
            if seat is not None:
                load_name, _ = cell.seat_methods[seat]
                getattr(dev, load_name)(plate, asset_port)
            else:
                dev.load_plate(plate)
        elif owner in cell.readers:
            reader = cell.readers[owner]
            reader.advance_to(cell.time_s)
            if seat is not None:
                load_name, _ = cell.seat_methods[seat]
                getattr(reader, load_name)(plate, asset_port)
            else:
                if cell.extra_plates:
                    reader.bind_plate(plate)
                reader.load_plate(plate.id)


def _raise_motion_blocked(err: Exception) -> None:
    reject(
        "CommandRejected",
        f"motion_blocked: {err}",
        "open blocking instrument doors/lids/trays, stay within variant reach/Z/joint limits, or choose a collision-free pose",
    )


def _raise_fault(arm: FineArm, code: str, message: str) -> None:
    arm.faulted = True
    arm.fault_code = code
    definition = FAULTS[code]
    raise StationFault(code, message, definition["fix"].replace("<device>", arm.device))


def _record_splash(arm: FineArm, move_res: Mapping[str, Any]) -> None:
    if move_res.get("spilled_ul", 0.0) > 0.0:
        arm.last_splash = {
            "spilled_ul": move_res["spilled_ul"],
            "cross_contamination_risk": bool(move_res.get("cross_contamination_risk", False)),
            "cross_contamination_wells": list(move_res.get("cross_contamination_wells", ())),
        }


def _move_to_port_internal(
    session,
    arm: FineArm,
    port: str,
    *,
    gripper_yaw_deg: float | None = None,
    approach: str | None = None,
    approach_mm: float | None = None,
    elbow_sign: int | None = None,
    rail_mm: float | None = None,
    speed_pct: float | None = None,
    accel_g: float | None = None,
    motion_mode: str | None = None,
) -> dict[str, Any]:
    if port not in arm.port_poses:
        reject("CommandRejected", f"Unknown port {port!r}", f"use one of {', '.join(sorted(arm.port_poses))}")
    pose = arm.port_poses[port]
    use_speed = arm.speed_pct if speed_pct is None else float(speed_pct)
    use_accel = arm.accel_g if accel_g is None else float(accel_g)
    use_mode = arm.motion_mode if motion_mode is None else str(motion_mode)
    use_approach = pose.approach if approach is None else str(approach)
    already_here = dist(arm.ctrl.current_fk.tcp_m, pose.tcp_m) <= PORT_SNAP_TOLERANCE_M
    use_approach_mm = 0.0 if (approach_mm is None and already_here) else (DEFAULT_APPROACH_MM if approach_mm is None else float(approach_mm))
    use_yaw = pose.gripper_yaw_deg if gripper_yaw_deg is None else float(gripper_yaw_deg)
    extra_obstacles = _live_door_obstacles(session, arm)
    held_plate = _held_workcell_plate(arm)
    arm.cell.settle()
    prev_ignored = arm.collision_ignored_ports
    arm.collision_ignored_ports = (port,)
    try:
        res = arm.ctrl.move_to(
            pose.tcp_m,
            gripper_yaw_deg=use_yaw,
            elbow_sign=elbow_sign,
            rail_mm=rail_mm,
            approach=use_approach,
            approach_mm=use_approach_mm,
            motion_mode=use_mode,
            speed_pct=use_speed,
            accel_g=use_accel,
            extra_obstacles=extra_obstacles,
            held_plate=held_plate,
        )
    except (MotionBlocked, ValueError) as err:
        _raise_motion_blocked(err)
    finally:
        arm.collision_ignored_ports = prev_ignored
    arm.current_port = port
    arm.speed_pct = use_speed
    arm.accel_g = use_accel
    arm.motion_mode = use_mode
    _record_splash(arm, res)
    return res


# ---------------------------------------------------------------------------
# Action specifications and handlers (10 fine_ops actions + recover)
# ---------------------------------------------------------------------------

def _args_move_joints(_device, _parameters, _plate):
    return {
        "lift_mm": arg("number", "target J1 vertical lift position", unit="mm", required=False),
        "j2_deg": arg("number", "target J2 shoulder angle", unit="deg", required=False),
        "j3_deg": arg("number", "target J3 elbow angle", unit="deg", required=False),
        "j4_deg": arg("number", "target J4 wrist angle", unit="deg", required=False),
        "rail_mm": arg("number", "target optional 5th-axis linear rail position", unit="mm", required=False),
        "speed_pct": arg("number", "motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
        "accel_g": arg("number", "motion acceleration in g", minimum=0.05, maximum=1.5, required=False),
        "motion_mode": arg("string", "motion interpolation mode", enum=["joint"], required=False),
    }


def _validate_move_joints(_view, values):
    if not any(k in values for k in ("lift_mm", "j2_deg", "j3_deg", "j4_deg", "rail_mm")):
        raise ValidationError("lift_mm", "Provide at least one axis target (lift_mm, j2_deg, j3_deg, j4_deg, or rail_mm)",
                              "specify one or more joint or rail targets")


def _apply_move_joints(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if "rail_mm" in values and arm.ctrl.rail_stroke_mm is None:
        reject("CommandRejected", f"rail_not_configured: {device} has no linear rail configured",
               "omit rail_mm or configure rail_stroke_mm on this arm")
    use_speed = float(values.get("speed_pct", arm.speed_pct))
    use_accel = float(values.get("accel_g", arm.accel_g))
    extra_obstacles = _live_door_obstacles(session, arm)
    held_plate = _held_workcell_plate(arm)
    arm.cell.settle()
    try:
        res = arm.ctrl.move_joints(
            lift_mm=values.get("lift_mm"),
            j2_deg=values.get("j2_deg"),
            j3_deg=values.get("j3_deg"),
            j4_deg=values.get("j4_deg"),
            rail_mm=values.get("rail_mm"),
            speed_pct=use_speed,
            accel_g=use_accel,
            extra_obstacles=extra_obstacles,
            held_plate=held_plate,
        )
    except (MotionBlocked, ValueError) as err:
        _raise_motion_blocked(err)
    arm.speed_pct = use_speed
    arm.accel_g = use_accel
    arm.motion_mode = "joint"
    arm.current_port = _detect_port_at_tcp(arm)
    _record_splash(arm, res)
    _advance_workcell(session, float(res["duration_s"]))
    return {
        **res,
        "tcp_mm": [round(v * 1000.0, 3) for v in res["tcp_m"]],
        "lift_mm": round(arm.ctrl.joints[0] * 1000.0, 3),
    }


def _args_move_to(_device, _parameters, _plate):
    return {
        "port": arg("string", "named destination port anchor", required=False),
        "x_mm": arg("number", "target TCP X coordinate", unit="mm", required=False),
        "y_mm": arg("number", "target TCP Y coordinate", unit="mm", required=False),
        "z_mm": arg("number", "target TCP Z coordinate", unit="mm", required=False),
        "gripper_yaw_deg": arg("number", "target gripper yaw heading", unit="deg", required=False),
        "approach": arg("string", "approach axis", enum=["vertical", "along", "across"], required=False),
        "approach_mm": arg("number", "pre-approach standoff distance", unit="mm", minimum=0.0, required=False),
        "elbow_sign": arg("integer", "IK elbow branch sign", enum=[-1, 1], required=False),
        "rail_mm": arg("number", "target optional 5th-axis linear rail position", unit="mm", required=False),
        "speed_pct": arg("number", "motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
        "accel_g": arg("number", "motion acceleration in g", minimum=0.05, maximum=1.5, required=False),
        "motion_mode": arg("string", "trajectory interpolation mode", enum=["linear", "joint"], required=False),
    }


def _validate_move_to(_view, values):
    has_port = "port" in values
    xyz = [k for k in ("x_mm", "y_mm", "z_mm") if k in values]
    if has_port and xyz:
        raise ValidationError("port", "Specify either port or (x_mm, y_mm, z_mm), not both",
                              "pass only --port or all three of --x_mm --y_mm --z_mm")
    if not has_port and len(xyz) != 3:
        raise ValidationError("port", "Specify either port or all three of x_mm, y_mm, z_mm",
                              "provide --port PORT or --x_mm X --y_mm Y --z_mm Z")


def _apply_move_to(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if "rail_mm" in values and arm.ctrl.rail_stroke_mm is None:
        reject("CommandRejected", f"rail_not_configured: {device} has no linear rail configured",
               "omit rail_mm or configure rail_stroke_mm on this arm")
    if "port" in values:
        res = _move_to_port_internal(
            session,
            arm,
            values["port"],
            gripper_yaw_deg=values.get("gripper_yaw_deg"),
            approach=values.get("approach"),
            approach_mm=values.get("approach_mm"),
            elbow_sign=values.get("elbow_sign"),
            rail_mm=values.get("rail_mm"),
            speed_pct=values.get("speed_pct"),
            accel_g=values.get("accel_g"),
            motion_mode=values.get("motion_mode"),
        )
    else:
        target_m = (float(values["x_mm"]) / 1000.0, float(values["y_mm"]) / 1000.0, float(values["z_mm"]) / 1000.0)
        use_speed = float(values.get("speed_pct", arm.speed_pct))
        use_accel = float(values.get("accel_g", arm.accel_g))
        use_mode = str(values.get("motion_mode", arm.motion_mode))
        extra_obstacles = _live_door_obstacles(session, arm)
        held_plate = _held_workcell_plate(arm)
        arm.cell.settle()
        try:
            res = arm.ctrl.move_to(
                target_m,
                gripper_yaw_deg=values.get("gripper_yaw_deg"),
                elbow_sign=values.get("elbow_sign"),
                rail_mm=values.get("rail_mm"),
                approach=str(values.get("approach", "vertical")),
                approach_mm=float(values.get("approach_mm", 0.0)),
                motion_mode=use_mode,
                speed_pct=use_speed,
                accel_g=use_accel,
                extra_obstacles=extra_obstacles,
                held_plate=held_plate,
            )
        except (MotionBlocked, ValueError) as err:
            _raise_motion_blocked(err)
        arm.speed_pct = use_speed
        arm.accel_g = use_accel
        arm.motion_mode = use_mode
        arm.current_port = _detect_port_at_tcp(arm)
        _record_splash(arm, res)
    _advance_workcell(session, float(res["duration_s"]))
    return {
        **res,
        "port": arm.current_port,
        "tcp_mm": [round(v * 1000.0, 3) for v in res["tcp_m"]],
    }


def _args_set_gripper(_device, _parameters, _plate):
    return {
        "width_mm": arg("number", "target gripper finger gap", unit="mm", minimum=6.0, maximum=138.0),
        "force_n": arg("number", "servo gripper force", unit="N", minimum=2.0, maximum=23.0, required=False),
    }


def _apply_set_gripper(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    slot_max = None
    object_width_mm = None
    if arm.current_port and arm.current_port in arm.port_poses:
        slot_max = arm.port_poses[arm.current_port].slot_max_open_width_mm
        occ = _occupant_record(arm, arm.current_port)
        if occ is not None and arm.ctrl.holding is None:
            object_width_mm = LABWARE_PROFILES[occ.labware_type].target_grip_width_mm("short")
    elif arm.ctrl.holding is not None and arm.ctrl.held_labware in LABWARE_PROFILES:
        object_width_mm = LABWARE_PROFILES[arm.ctrl.held_labware].target_grip_width_mm(arm.ctrl.held_grip_side)

    extra_obstacles = _live_door_obstacles(session, arm)
    try:
        res = arm.ctrl.set_gripper(
            float(values["width_mm"]),
            force_n=values.get("force_n"),
            object_width_mm=object_width_mm,
            slot_max_open_width_mm=slot_max,
            extra_obstacles=extra_obstacles,
        )
    except (MotionBlocked, ValueError) as err:
        _raise_motion_blocked(err)

    arm.part_present = res["grasp_status"] in ("gripped", "holding")
    if res["grasp_status"] in ("dropped", "released"):
        arm.held_record = None
        arm.part_present = False
    _advance_workcell(session, 0.25)
    return {**res, "part_present": arm.part_present}


def _args_rotate_gripper(_device, _parameters, _plate):
    return {
        "yaw_deg": arg("number", "target gripper yaw angle (subject to +/-960 deg J4 limit)", unit="deg"),
        "speed_pct": arg("number", "rotation speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
    }


def _apply_rotate_gripper(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    target_yaw = float(values["yaw_deg"])
    use_speed = float(values.get("speed_pct", arm.speed_pct))
    cur_yaw = arm.ctrl.current_fk.gripper_yaw_deg
    delta_deg = target_yaw - cur_yaw
    extra_obstacles = _live_door_obstacles(session, arm)
    try:
        res = arm.ctrl.rotate_gripper(delta_deg=delta_deg, speed_pct=use_speed, extra_obstacles=extra_obstacles)
    except (MotionBlocked, ValueError) as err:
        _raise_motion_blocked(err)
    arm.speed_pct = use_speed
    _advance_workcell(session, float(res["duration_s"]))
    return {
        **res,
        "gripper_yaw_deg": round(arm.ctrl.current_fk.gripper_yaw_deg, 3),
    }


def _args_pick(_device, _parameters, _plate):
    return {
        "port": arg("string", "source port ID"),
        "item_id": arg("string", "expected carrier or plate ID at port", required=False),
        "grip_axis": arg("string", "carrier grip side", enum=["short", "long"], required=False),
        "grip_width_mm": arg("number", "jaw closing width override", unit="mm", minimum=6.0, maximum=138.0, required=False),
        "force_n": arg("number", "servo gripper closing force", unit="N", minimum=2.0, maximum=23.0, required=False),
        "grip_height_mm": arg("number", "jaw contact height above carrier base", unit="mm", minimum=0.0, maximum=100.0, required=False),
        "scan_barcode": arg("boolean", "scan barcode after picking", required=False),
        "approach": arg("string", "approach axis into source port", enum=["vertical", "along", "across"], required=False),
        "approach_mm": arg("number", "pre-approach standoff distance", unit="mm", minimum=0.0, required=False),
        "speed_pct": arg("number", "motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
        "accel_g": arg("number", "motion acceleration in g", minimum=0.05, maximum=1.5, required=False),
    }


def _apply_pick(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if arm.ctrl.holding is not None:
        reject("CommandRejected", f"Gripper already holds {arm.ctrl.holding!r}", "place the held carrier before picking another")
    port = str(values["port"])
    move_res = _move_to_port_internal(
        session,
        arm,
        port,
        approach=values.get("approach"),
        approach_mm=values.get("approach_mm"),
        speed_pct=values.get("speed_pct"),
        accel_g=values.get("accel_g"),
    )
    move_dur = float(move_res["duration_s"])
    occ = _occupant_record(arm, port)
    requested_id = values.get("item_id")
    if occ is None:
        _advance_workcell(session, move_dur)
        arm.ctrl.pick_carrier(
            str(requested_id or "none"),
            "microplate_96",
            grip_width_mm=float(values.get("grip_width_mm", 85.5)),
            grip_force_n=float(values.get("force_n", 10.0)),
            grip_height_mm=float(values.get("grip_height_mm", 10.0)),
            object_present=False,
        )
        arm.part_present = False
        reject("CommandRejected", f"empty_grasp: no carrier found at port {port!r}", "verify port occupancy before pick")
    if requested_id is not None and requested_id != occ.item_id:
        _advance_workcell(session, move_dur)
        reject("CommandRejected", f"Port {port!r} holds {occ.item_id!r}, not {requested_id!r}", "pass the matching item_id or omit it")

    grip_side = str(values.get("grip_axis", "short"))
    profile = LABWARE_PROFILES[occ.labware_type]
    width_mm = float(values.get("grip_width_mm", profile.target_grip_width_mm(grip_side)))
    default_force = round(0.5 * (profile.min_safe_force_n + profile.max_safe_force_n), 2)
    force_n = float(values.get("force_n", default_force))
    height_mm = float(values.get("grip_height_mm", profile.default_grip_height_mm))
    mass_g = _carrier_mass_g(arm, occ)
    wc_plate = arm.cell.plate_by_id(occ.item_id) if occ.is_workcell_plate else None

    pick_res = arm.ctrl.pick_carrier(
        occ.item_id,
        occ.labware_type,
        grip_width_mm=width_mm,
        grip_force_n=force_n,
        grip_height_mm=height_mm,
        grip_side=grip_side,
        mass_g=mass_g,
        object_present=True,
        a1_orientation_deg=occ.a1_orientation_deg,
        plate=wc_plate,
    )
    if not pick_res.ok:
        _advance_workcell(session, move_dur + 0.25)
        arm.part_present = False
        if pick_res.error_code in FAULTS:
            _raise_fault(arm, pick_res.error_code, pick_res.message)
        reject("CommandRejected", f"{pick_res.error_code}: {pick_res.message}",
               "adjust grip_width_mm, grip_height_mm, force_n, or reduce payload <= 500 g")

    if occ.is_workcell_plate:
        _transfer_plate_to_gripper(arm.cell, occ.item_id, port, arm.gripper_port)
    else:
        arm.items_by_port.pop(port, None)
    arm.held_record = occ
    arm.part_present = True
    _advance_workcell(session, move_dur + 0.25)

    receipt: dict[str, Any] = {
        "port": port,
        "item_id": occ.item_id,
        "labware_type": occ.labware_type,
        "grip_axis": grip_side,
        "measured_width_mm": round(pick_res.measured_width_mm, 3),
        "grip_force_n": round(force_n, 3),
        "held_mass_g": round(pick_res.mass_g, 3),
        "a1_orientation_deg": round(arm.ctrl.a1_orientation_deg % 360.0, 3),
        "duration_s": round(move_dur + 0.25, 4),
    }
    if values.get("scan_barcode"):
        pose = arm.port_poses[port]
        scan = arm.ctrl.scan_barcode(
            occ.barcode or occ.item_id,
            barcode_present=occ.barcode_present,
            readable_orientations_deg=pose.readable_barcode_orientations_deg,
        )
        receipt["barcode_scan"] = {
            **scan,
            "item_id": occ.item_id,
            "item_type": occ.labware_type,
        }
    return receipt


def _args_place(_device, _parameters, _plate):
    return {
        "port": arg("string", "destination port ID"),
        "target_yaw_deg": arg("number", "target gripper yaw heading before releasing", unit="deg", required=False),
        "release_width_mm": arg("number", "jaw opening width for carrier release", unit="mm", minimum=6.0, maximum=138.0, required=False),
        "approach": arg("string", "approach axis into target port", enum=["vertical", "along", "across"], required=False),
        "approach_mm": arg("number", "pre-approach standoff distance", unit="mm", minimum=0.0, required=False),
        "speed_pct": arg("number", "motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
        "accel_g": arg("number", "motion acceleration in g", minimum=0.05, maximum=1.5, required=False),
        "motion_mode": arg("string", "trajectory interpolation mode", enum=["linear", "joint"], required=False),
    }


def _apply_place(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if arm.ctrl.holding is None or arm.ctrl.held_labware is None:
        reject("CommandRejected", "nothing_held: gripper is empty", "pick a carrier before calling place")
    port = str(values["port"])
    if port not in arm.port_poses:
        reject("CommandRejected", f"Unknown port {port!r}", f"use one of {', '.join(sorted(arm.port_poses))}")
    if _occupant_record(arm, port) is not None or port in arm.parked_lids:
        reject("CommandRejected", f"port_occupied: destination port {port!r} is already occupied",
               "choose an empty destination port")

    pose = arm.port_poses[port]
    use_approach = str(values.get("approach", pose.approach))
    move_res = _move_to_port_internal(
        session,
        arm,
        port,
        gripper_yaw_deg=values.get("target_yaw_deg"),
        approach=use_approach,
        approach_mm=values.get("approach_mm"),
        speed_pct=values.get("speed_pct"),
        accel_g=values.get("accel_g"),
        motion_mode=values.get("motion_mode"),
    )
    move_dur = float(move_res["duration_s"])
    held_id = arm.ctrl.holding
    held_type = arm.ctrl.held_labware
    profile = LABWARE_PROFILES[held_type]
    body_w = profile.target_grip_width_mm(arm.ctrl.held_grip_side)
    release_w = float(values.get("release_width_mm", min(138.0, body_w + 6.0)))
    final_a1 = round(arm.ctrl.a1_orientation_deg % 360.0, 3)
    wc_plate = _held_workcell_plate(arm)

    place_res = arm.ctrl.place_carrier(
        release_width_mm=release_w,
        expected_a1_deg=pose.expected_a1_deg,
        approach=use_approach,
        allowed_approaches=pose.allowed_approaches,
        slot_max_open_width_mm=pose.slot_max_open_width_mm,
        plate=wc_plate,
        lid_park=pose.is_lid_park,
    )
    if not place_res.ok:
        _advance_workcell(session, move_dur)
        if place_res.error_code in FAULTS:
            _raise_fault(arm, place_res.error_code, place_res.message)
        reject("CommandRejected", f"{place_res.error_code}: {place_res.message}",
               "rotate_gripper to match expected A1 orientation or adjust approach/release_width_mm")

    rec = arm.held_record
    if rec is not None:
        rec.a1_orientation_deg = final_a1
        if rec.is_workcell_plate:
            _transfer_plate_to_port(arm.cell, rec.item_id, port)
        else:
            arm.items_by_port[port] = rec
    arm.held_record = None
    arm.part_present = False
    _advance_workcell(session, move_dur + 0.25)
    return {
        "port": port,
        "item_id": held_id,
        "labware_type": held_type,
        "approach": use_approach,
        "release_width_mm": round(release_w, 3),
        "a1_orientation_deg": final_a1,
        "duration_s": round(move_dur + 0.25, 4),
        "spilled_ul": move_res["spilled_ul"],
        "cross_contamination_risk": move_res["cross_contamination_risk"],
        "cross_contamination_wells": move_res["cross_contamination_wells"],
    }


def _args_lid(_device, _parameters, _plate):
    return {
        "port": arg("string", "plate port ID"),
        "park_port": arg("string", "lid parking port ID"),
        "force_n": arg("number", "gripper closing force for plate lid", unit="N", minimum=2.0, maximum=23.0, required=False),
        "speed_pct": arg("number", "motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
    }


def _apply_delid(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if arm.ctrl.holding is not None:
        reject("CommandRejected", f"Gripper already holds {arm.ctrl.holding!r}", "place the held carrier before delid")
    port = str(values["port"])
    park_port = str(values["park_port"])
    if port not in arm.port_poses or park_port not in arm.port_poses:
        reject("CommandRejected", f"Unknown port or park_port ({port!r}, {park_port!r})", "use configured port IDs")
    occ = _occupant_record(arm, port)
    if occ is None:
        reject("CommandRejected", f"No plate at port {port!r}", "place a lidded plate at the port first")
    if occ.item_id not in arm.lidded_plates:
        reject("CommandRejected", f"plate_not_lidded: {occ.item_id!r} does not have a lid on", "verify lidded_plates first")
    if park_port in arm.parked_lids or _occupant_record(arm, park_port) is not None:
        reject("CommandRejected", f"park_port_occupied: lid park {park_port!r} is occupied", "choose an empty lid park port")

    use_force = float(values.get("force_n", 6.0))
    use_speed = float(values.get("speed_pct", arm.speed_pct))
    arm.cell.settle()
    m1 = _move_to_port_internal(session, arm, port, speed_pct=use_speed)
    _advance_workcell(session, float(m1["duration_s"]))

    wc_plate = arm.cell.plate_by_id(occ.item_id) if occ.is_workcell_plate else None
    lid_prof = LABWARE_PROFILES["plate_lid"]
    pick_res = arm.ctrl.pick_carrier(
        f"{occ.item_id}:lid",
        "plate_lid",
        grip_width_mm=lid_prof.short_side_grip_width_mm,
        grip_force_n=use_force,
        grip_height_mm=lid_prof.default_grip_height_mm,
        grip_side="short",
        a1_orientation_deg=occ.a1_orientation_deg,
        plate=wc_plate,
    )
    if not pick_res.ok:
        _advance_workcell(session, 0.25)
        if pick_res.error_code in FAULTS:
            _raise_fault(arm, pick_res.error_code, pick_res.message)
        reject("CommandRejected", f"{pick_res.error_code}: {pick_res.message}", "use safe lid grip force (3 to 10 N)")
    arm.lidded_plates.discard(occ.item_id)
    arm.part_present = True
    _advance_workcell(session, 0.25)

    m2 = _move_to_port_internal(session, arm, park_port, speed_pct=use_speed)
    place_res = arm.ctrl.place_carrier(release_width_mm=92.0, lid_park=True)
    if not place_res.ok:
        _advance_workcell(session, float(m2["duration_s"]))
        reject("CommandRejected", f"{place_res.error_code}: {place_res.message}", "verify lid park clearance")
    arm.parked_lids[park_port] = occ.item_id
    arm.part_present = False
    total_dur = float(m1["duration_s"]) + 0.25 + float(m2["duration_s"]) + 0.25
    _advance_workcell(session, float(m2["duration_s"]) + 0.25)
    return {
        "port": port,
        "park_port": park_port,
        "plate_id": occ.item_id,
        "lidded": False,
        "duration_s": round(total_dur, 4),
    }


def _apply_relid(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if arm.ctrl.holding is not None:
        reject("CommandRejected", f"Gripper already holds {arm.ctrl.holding!r}", "place the held carrier before relid")
    port = str(values["port"])
    park_port = str(values["park_port"])
    if port not in arm.port_poses or park_port not in arm.port_poses:
        reject("CommandRejected", f"Unknown port or park_port ({port!r}, {park_port!r})", "use configured port IDs")
    occ = _occupant_record(arm, port)
    if occ is None:
        reject("CommandRejected", f"No plate at port {port!r}", "place an unlidded plate at the port first")
    if occ.item_id in arm.lidded_plates:
        reject("CommandRejected", f"plate_already_lidded: {occ.item_id!r} already has a lid", "delid first if needed")
    if park_port not in arm.parked_lids:
        reject("CommandRejected", f"no_parked_lid: no lid parked at {park_port!r}", "specify a park_port holding a lid")

    use_force = float(values.get("force_n", 6.0))
    use_speed = float(values.get("speed_pct", arm.speed_pct))
    arm.cell.settle()
    m1 = _move_to_port_internal(session, arm, park_port, speed_pct=use_speed)
    _advance_workcell(session, float(m1["duration_s"]))

    lid_prof = LABWARE_PROFILES["plate_lid"]
    pick_res = arm.ctrl.pick_carrier(
        f"{occ.item_id}:lid",
        "plate_lid",
        grip_width_mm=lid_prof.short_side_grip_width_mm,
        grip_force_n=use_force,
        grip_height_mm=lid_prof.default_grip_height_mm,
        grip_side="short",
        a1_orientation_deg=occ.a1_orientation_deg,
    )
    if not pick_res.ok:
        _advance_workcell(session, 0.25)
        if pick_res.error_code in FAULTS:
            _raise_fault(arm, pick_res.error_code, pick_res.message)
        reject("CommandRejected", f"{pick_res.error_code}: {pick_res.message}", "use safe lid grip force (3 to 10 N)")
    arm.parked_lids.pop(park_port, None)
    arm.part_present = True
    _advance_workcell(session, 0.25)

    m2 = _move_to_port_internal(session, arm, port, speed_pct=use_speed)
    wc_plate = arm.cell.plate_by_id(occ.item_id) if occ.is_workcell_plate else None
    place_res = arm.ctrl.place_carrier(release_width_mm=92.0, plate=wc_plate, lid_park=False)
    if not place_res.ok:
        _advance_workcell(session, float(m2["duration_s"]))
        reject("CommandRejected", f"{place_res.error_code}: {place_res.message}", "verify plate orientation and clearance")
    arm.lidded_plates.add(occ.item_id)
    arm.part_present = False
    total_dur = float(m1["duration_s"]) + 0.25 + float(m2["duration_s"]) + 0.25
    _advance_workcell(session, float(m2["duration_s"]) + 0.25)
    return {
        "port": port,
        "park_port": park_port,
        "plate_id": occ.item_id,
        "lidded": True,
        "duration_s": round(total_dur, 4),
    }


def _args_move_rail(_device, _parameters, _plate):
    return {
        "rail_mm": arg("number", "target linear rail carriage position", unit="mm", minimum=0.0),
        "speed_pct": arg("number", "rail motion speed percentage", unit="%", minimum=1.0, maximum=100.0, required=False),
        "accel_g": arg("number", "motion acceleration in g", minimum=0.05, maximum=1.5, required=False),
    }


def _apply_move_rail(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    if arm.ctrl.rail_stroke_mm is None:
        reject(
            "CommandRejected",
            f"rail_not_configured: {device} has no linear rail installed (rail_stroke_mm is None)",
            "configure rail_stroke_mm (1000, 1500, or 2000 mm) on this arm instance",
        )
    use_speed = float(values.get("speed_pct", arm.speed_pct))
    use_accel = float(values.get("accel_g", arm.accel_g))
    extra_obstacles = _live_door_obstacles(session, arm)
    held_plate = _held_workcell_plate(arm)
    arm.cell.settle()
    try:
        res = arm.ctrl.move_joints(
            rail_mm=float(values["rail_mm"]),
            speed_pct=use_speed,
            accel_g=use_accel,
            extra_obstacles=extra_obstacles,
            held_plate=held_plate,
        )
    except (MotionBlocked, ValueError) as err:
        _raise_motion_blocked(err)
    arm.speed_pct = use_speed
    arm.accel_g = use_accel
    arm.current_port = _detect_port_at_tcp(arm)
    _record_splash(arm, res)
    _advance_workcell(session, float(res["duration_s"]))
    return {
        "rail_mm": res["rail_mm"],
        "rail_stroke_mm": arm.ctrl.rail_stroke_mm,
        "tcp_mm": [round(v * 1000.0, 3) for v in res["tcp_m"]],
        "duration_s": res["duration_s"],
        "spilled_ul": res["spilled_ul"],
        "cross_contamination_risk": res["cross_contamination_risk"],
    }


def _args_scan_barcode(_device, _parameters, _plate):
    return {
        "port": arg("string", "optional port to inspect; defaults to held carrier or current port", required=False),
        "expected_barcode": arg("string", "optional expected barcode ID", required=False),
    }


def _apply_scan_barcode(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    port = values.get("port")
    expected = values.get("expected_barcode")
    readable = (0.0, 180.0)
    if port is None and arm.held_record is not None:
        rec = arm.held_record
        if arm.current_port and arm.current_port in arm.port_poses:
            readable = arm.port_poses[arm.current_port].readable_barcode_orientations_deg
        scan = arm.ctrl.scan_barcode(
            rec.barcode or rec.item_id,
            expected_barcode=expected,
            barcode_present=rec.barcode_present,
            readable_orientations_deg=readable,
        )
    else:
        target_port = str(port) if port is not None else arm.current_port
        if target_port is None or target_port not in arm.port_poses:
            reject("CommandRejected", "No carrier held and no valid port specified for scan_barcode",
                   "pass --port PORT or move_to a port first")
        rec = _occupant_record(arm, target_port)
        if rec is None:
            reject("CommandRejected", f"No carrier present at port {target_port!r}", "verify port occupancy")
        readable = arm.port_poses[target_port].readable_barcode_orientations_deg
        saved_a1 = arm.ctrl.a1_orientation_deg
        try:
            arm.ctrl.a1_orientation_deg = rec.a1_orientation_deg
            scan = arm.ctrl.scan_barcode(
                rec.barcode or rec.item_id,
                expected_barcode=expected,
                barcode_present=rec.barcode_present,
                readable_orientations_deg=readable,
            )
        finally:
            arm.ctrl.a1_orientation_deg = saved_a1
    _advance_workcell(session, 0.15)
    return {
        "item_id": rec.item_id,
        "item_type": rec.labware_type,
        "a1_orientation_deg": scan["a1_orientation_deg"],
        "ok": scan["ok"],
        "barcode": scan["barcode"],
        "reason": scan["reason"],
    }


def _recover_station(session, device: str) -> None:
    arm = session.station_object(device)
    arm.faulted = False
    arm.fault_code = None
    _advance_workcell(session, 0.5)


def _recover_require(view, _values, _checks) -> None:
    if view["state"]["state"] != "faulted":
        reject("CommandRejected", f"{view['device']} is not faulted", "no recovery needed when idle")


def _apply_recover_action(session, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    cleared = arm.fault_code
    _recover_station(session, device)
    return {
        "state": "idle",
        "cleared_fault": cleared,
        "holding": arm.ctrl.holding,
        "held_labware": arm.ctrl.held_labware,
        "held_mass_g": round(arm.ctrl.held_mass_g, 3),
    }


def _project_noop(view, _values, checks) -> None:
    checks.append("Fine manipulation kinematics, collisions, and carrier physics are verified at runtime.")


def _project_recover(view, _values, _checks) -> None:
    view["state"]["state"] = "idle"
    view["state"]["fault_code"] = None


def _args_observe(_device, _parameters, _plate):
    return {
        "view": arg("string", "camera view or preset (overview, wrist, side, both, all)", enum=list(OBSERVE_VIEW_OPTIONS), required=False),
        "width": arg("integer", "image width in pixels", minimum=MIN_IMAGE_DIM, maximum=MAX_IMAGE_DIM, required=False),
        "height": arg("integer", "image height in pixels", minimum=MIN_IMAGE_DIM, maximum=MAX_IMAGE_DIM, required=False),
        "backend": arg("string", "visual render backend (auto, wgpu, mujoco, software)", enum=list(VALID_RENDER_BACKENDS), required=False),
    }


def _apply_observe(session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    arm = session.station_object(device)
    view_opt = str(values.get("view", "overview"))
    views = _expand_view_option(view_opt)
    width = int(values.get("width", arm.visual_obs_width))
    height = int(values.get("height", arm.visual_obs_height))
    requested_backend = str(values.get("backend", arm.visual_obs_backend))
    try:
        resolved_backend = resolve_render_backend(requested_backend)
    except RuntimeError as err:
        reject("CommandRejected", str(err), "install the requested visual extra or pass --backend software or --backend auto")
    observations = render_visual_observations(
        session,
        device,
        views=views,
        width=width,
        height=height,
        include_base64=True,
        backend=resolved_backend,
    )
    return {
        "views": list(views),
        "backend": resolved_backend,
        "visual_observations": observations,
    }


def _project_observe(_view, _values, checks) -> None:
    checks.append("Camera PNG observations are rendered from live workcell state at runtime.")


def _with_auto_visual(handler, session, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    receipt = handler(session, device, values)
    arm = session.station_object(device)
    if arm.auto_observe_views and isinstance(receipt, dict):
        try:
            resolved_backend = resolve_render_backend(arm.visual_obs_backend)
        except RuntimeError as err:
            reject("CommandRejected", str(err), "install the requested visual extra or set visual_obs_backend to software or auto")
        receipt = dict(receipt)
        receipt["visual_observations"] = render_visual_observations(
            session,
            device,
            views=arm.auto_observe_views,
            width=arm.visual_obs_width,
            height=arm.visual_obs_height,
            include_base64=True,
            backend=resolved_backend,
        )
    return receipt


def _timing_default(_view, _values) -> StationTiming:
    return StationTiming(nominal_s=0.5, upper_bound_s=0.5)


_ACTION_NAMES = (
    "move_joints",
    "move_to",
    "set_gripper",
    "rotate_gripper",
    "pick",
    "place",
    "delid",
    "relid",
    "move_rail",
    "scan_barcode",
    "observe",
    "recover",
)


def _build_actions() -> dict[str, StationAction]:
    return {
        "move_joints": StationAction(
            name="move_joints",
            description="Move PF400 axes directly in joint space with full-path collision checking.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_move_joints, validate=_validate_move_joints,
            timing=_timing_default, apply=partial(_with_auto_visual, _apply_move_joints), project=_project_noop,
            preconditions="arm idle; target within variant Z/J2/J3/J4 and optional rail limits; clear of doors.",
            returns={
                "tcp_mm": {"description": "resulting TCP position in mm"},
                "lift_mm": {"description": "resulting J1 lift in mm"},
                "rail_mm": {"description": "resulting rail position in mm"},
                "duration_s": {"description": "motion duration in seconds"},
                "spilled_ul": {"description": "liquid spilled during transit (uL)"},
            },
        ),
        "move_to": StationAction(
            name="move_to",
            description="Move PF400 TCP to a named port anchor or Cartesian (x_mm, y_mm, z_mm) target.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_move_to, validate=_validate_move_to,
            timing=_timing_default, apply=partial(_with_auto_visual, _apply_move_to), project=_project_noop,
            preconditions="arm idle; reachable target within variant envelope; blocking instrument doors open.",
            returns={
                "port": {"description": "resolved port name if at a configured anchor"},
                "tcp_mm": {"description": "resulting TCP position in mm"},
                "duration_s": {"description": "motion duration in seconds"},
                "spilled_ul": {"description": "liquid spilled during transit (uL)"},
            },
        ),
        "set_gripper": StationAction(
            name="set_gripper",
            description="Actuate the servo gripper jaws to width_mm with optional force_n and encoder readback.",
            synchronous=True, category="actions", needs_plate=False,
            arguments=_args_set_gripper, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_set_gripper), project=_project_noop,
            preconditions="arm idle; width_mm within [6, 138] mm and slot lateral clearance.",
            returns={
                "measured_width_mm": {"description": "encoder-measured finger gap in mm"},
                "part_present": {"description": "whether carrier contact resistance was detected"},
                "grasp_status": {"description": "gripped, holding, open, empty_grasp, released, or dropped"},
            },
        ),
        "rotate_gripper": StationAction(
            name="rotate_gripper",
            description="Rotate wrist J4 to target gripper yaw_deg (+/-960 deg J4 limit) and update held A1 orientation.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_rotate_gripper, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_rotate_gripper), project=_project_noop,
            preconditions="arm idle; target rotation within +/-960 deg J4 wrist limit.",
            returns={
                "gripper_yaw_deg": {"description": "resulting gripper yaw heading in deg"},
                "a1_orientation_deg": {"description": "updated held carrier A1 orientation in deg"},
            },
        ),
        "pick": StationAction(
            name="pick",
            description="Move to port and pick a microplate or supported labware with payload, width, height, and force checks.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_pick, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_pick), project=_project_noop,
            preconditions="arm idle, gripper empty, carrier present, payload <= 500 g, blocking doors open.",
            returns={
                "item_id": {"description": "picked carrier or plate ID"},
                "measured_width_mm": {"description": "encoder grip width in mm"},
                "held_mass_g": {"description": "total grasped mass in grams"},
                "a1_orientation_deg": {"description": "carrier A1 orientation in deg"},
            },
        ),
        "place": StationAction(
            name="place",
            description="Move to destination port and release the held carrier with A1, approach, door, and clearance checks.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_place, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_place), project=_project_noop,
            preconditions="arm idle, holding a carrier, target port empty and doors open, matching A1 orientation.",
            returns={
                "port": {"description": "destination port ID"},
                "item_id": {"description": "placed carrier or plate ID"},
                "a1_orientation_deg": {"description": "placed carrier A1 orientation in deg"},
                "spilled_ul": {"description": "liquid spilled during transit (uL)"},
            },
        ),
        "delid": StationAction(
            name="delid",
            description="Remove the lid from a lidded plate at port and park it at park_port, updating evaporation state.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_lid, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_delid), project=_project_noop,
            preconditions="arm idle, gripper empty, lidded plate at port, empty park_port.",
            returns={
                "plate_id": {"description": "delidded plate ID"},
                "park_port": {"description": "port holding the parked lid"},
                "lidded": {"description": "false after lid removal"},
            },
        ),
        "relid": StationAction(
            name="relid",
            description="Retrieve a parked lid from park_port and replace it on the plate at port, restoring lidded evaporation.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_lid, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_relid), project=_project_noop,
            preconditions="arm idle, gripper empty, unlidded plate at port, parked lid at park_port.",
            returns={
                "plate_id": {"description": "relidded plate ID"},
                "park_port": {"description": "source lid park port"},
                "lidded": {"description": "true after lid placement"},
            },
        ),
        "move_rail": StationAction(
            name="move_rail",
            description="Translate the optional 5th-axis linear rail carriage to rail_mm.",
            synchronous=True, category="moves", needs_plate=False,
            arguments=_args_move_rail, timing=_timing_default,
            apply=partial(_with_auto_visual, _apply_move_rail), project=_project_noop,
            preconditions="arm idle; linear rail configured via rail_stroke_mm (1000, 1500, or 2000 mm).",
            returns={
                "rail_mm": {"description": "resulting rail carriage position in mm"},
                "tcp_mm": {"description": "resulting TCP position in mm"},
                "duration_s": {"description": "rail motion duration in seconds"},
            },
        ),
        "scan_barcode": StationAction(
            name="scan_barcode",
            description="Read barcode identity and A1 orientation for the held carrier or carrier at port.",
            synchronous=True, category="actions", needs_plate=False,
            arguments=_args_scan_barcode, timing=_timing_default,
            apply=_apply_scan_barcode, project=_project_noop,
            preconditions="arm idle; carrier held in gripper or present at port.",
            returns={
                "item_id": {"description": "carrier or plate ID"},
                "item_type": {"description": "labware profile name"},
                "a1_orientation_deg": {"description": "carrier A1 orientation in deg"},
                "ok": {"description": "whether barcode scan succeeded"},
                "barcode": {"description": "decoded barcode string or null"},
                "reason": {"description": "ok, no_label, barcode_orientation_unreadable, or barcode_mismatch"},
            },
        ),
        "observe": StationAction(
            name="observe",
            description="Render deterministic live PNG camera observations (overview, wrist, side, both, or all).",
            synchronous=True, category="actions", needs_plate=False, allow_faulted=True,
            arguments=_args_observe, apply=_apply_observe, project=_project_observe,
            preconditions="none (available when idle or faulted).",
            returns={
                "views": {"description": "list of rendered camera view names"},
                "backend": {"description": "resolved visual render backend name (wgpu, mujoco, or software)"},
                "visual_observations": {"description": "list of PNG observation objects with backend, camera_pose, sha256, and png_base64"},
            },
        ),
        "recover": StationAction(
            name="recover",
            description="Clear faulted state while preserving true physical gripper holding state.",
            synchronous=True, category="actions", needs_plate=False, allow_faulted=True,
            require=_recover_require, timing=_timing_default,
            apply=_apply_recover_action, project=_project_recover,
            preconditions="arm is in faulted state.",
            returns={
                "state": {"description": "idle after recovery"},
                "cleared_fault": {"description": "fault code cleared by recovery"},
                "holding": {"description": "preserved held carrier ID or null"},
            },
        ),
    }


_ACTIONS = _build_actions()

for _asset in ASSETS:
    register(
        Station(
            _asset,
            explicit_only=False,
            layout_opt_in=True,
            settings=(),
            catalog_entry=partial(_catalog, _asset),
            setup=_setup,
            public_state=_public_state,
            evaluator_state=_evaluator_state,
            faults=FAULTS,
            recover=_recover_station,
            actions=_ACTIONS,
        ),
        mode=MODE,
    )
