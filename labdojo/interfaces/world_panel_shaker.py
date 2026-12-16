"""Explicit empty-plate panel binding contract for formal ``plate_shaker`` custody sessions.

Provides the measured geometry, native-mesh ownership, internal-mesh locking, and
triple-match opt-in guards shared by in-process and cross-process formal unified
``Session`` panel registration in ``world_panel_session.py``.

Design invariants:
1. Triple-match opt-in only: ``plate_shaker`` panel binding is enabled strictly when
   (a) the formal session opts into ``[public].shaker_empty_custody = true``,
   (b) the live session hosts a real ``WorldPlateShakerAdapter`` (``official_ops=False``),
   and (c) the explicit panel layout declares matching asset, model, native Y-up axis,
   measured ``("shaker", "nest")`` anchor, native ``InspectionPlate`` binding, and all
   eight permanent structural internal meshes.
2. Native Y-up & rigid following: ``plate_shaker.glb`` is native Y-up (no Z-up axis
   rotation) with ``InspectionPlate`` parented directly under ``OrbitalDeck`` at local
   bottom-center ``[0.0, 0.0482, 0.0]`` m and ``carrier_relative_yaw_rad = 0.0``.
3. Empty-carrier custody only: never fabricates clamp telemetry, never permits
   ``official_ops=True`` bindings on ``WorldPlateShakerAdapter``, and rejects shaker
   evaluator-truth keys before registration or projection.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from math import cos, isfinite, sin
from typing import Any

from labdojo.cli.unified_shaker_custody import (
    SHAKER_ACCEPTED_FORMATS,
    SHAKER_ASSET_ID,
    SHAKER_SLOT_ID,
    WorldPlateShakerAdapter,
    shaker_custody_enabled,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError


SHAKER_MODEL_URL: str = "models/plate_shaker.glb"
SHAKER_MODEL_SHA256: str = "89eb16b8849146445917fb80b13ef34f76f8518bed112b640899c4961f661c9a"
SHAKER_MODEL_BYTES: int = 223512
SHAKER_NATIVE_UP_AXIS: str = "Y"
SHAKER_NATIVE_MESH_NODE: str = "InspectionPlate"
SHAKER_NATIVE_MESH_FIELD: str = "plate_id"
SHAKER_MEASURED_LOCAL_ANCHOR_YUP_M: tuple[float, float, float] = (0.0, 0.0482, 0.0)
SHAKER_CARRIER_RELATIVE_YAW_RAD: float = 0.0
SHAKER_INTERNAL_MESHES: tuple[str, ...] = (
    "OrbitalDeck",
    "MachinedDeck",
    "ELMFront",
    "ELMRear",
    "ELMLockingPin",
    "ELMLockingPin.001",
    "ELMLockingPin.002",
    "ELMLockingPin.003",
)
SHAKER_FORBIDDEN_METADATA_KEYS: frozenset[str] = frozenset({
    "armed_faults",
    "inner_jobs",
    "shaker_time_s",
    "totals",
    "unhomed_mix_penalty",
    "unhomed_splash_scale",
})
_FORBIDDEN_ZUP_GEOM_KEYS: tuple[str, ...] = (
    "device_local_raw_zup_m",
    "device_local_open_raw_zup_m",
    "device_local_closed_raw_zup_m",
)
_COORD_TOL_M: float = 1e-6
_YAW_TOL_RAD: float = 1e-6


def _fail(error_id: str, message: str, *, details: Mapping[str, Any] | None = None) -> PanelSlotMappingError:
    err = PanelSlotMappingError(error_id, message, details=dict(details) if details else None)
    err.__cause__ = None
    err.__context__ = None
    return err


def _require_str(value: object, *, field: str, error_id: str = "InvalidPortSpec") -> str:
    if type(value) is not str or not value or value != value.strip():
        raise _fail(error_id, f"{field} must be a non-empty string without surrounding whitespace")
    return value


def _require_vec3(value: object, *, field: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise _fail("InvalidPortTransform", f"{field} must be a finite 3-element [x, y, z] vector")
    out: list[float] = []
    for item in value:
        if type(item) not in (int, float) or not isfinite(item):
            raise _fail("InvalidPortTransform", f"{field} must contain finite numeric coordinates")
        out.append(float(item))
    return out


def _require_num(value: object, *, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise _fail("InvalidPortTransform", f"{field} must be a finite number")
    return float(value)


def _normalize_model_url(model_path: object) -> str | None:
    if type(model_path) is not str or not model_path.strip():
        return None
    trimmed = model_path.strip()
    if trimmed.startswith("labdojo/panel/"):
        return trimmed[len("labdojo/panel/"):]
    return trimmed.lstrip("/")


def _apply_device_world_pose_once(
    local_yup: list[float] | tuple[float, float, float],
    device_pos: list[float] | tuple[float, float, float],
    device_yaw: float,
) -> list[float]:
    lx, ly, lz = local_yup
    bx, by, bz = device_pos
    c = cos(device_yaw)
    s = sin(device_yaw)
    return [
        bx + lx * c + lz * s,
        by + ly,
        bz - lx * s + lz * c,
    ]


def _vectors_close(
    left: list[float] | tuple[float, float, float],
    right: list[float] | tuple[float, float, float],
) -> bool:
    return all(abs(float(left[i]) - float(right[i])) <= _COORD_TOL_M for i in range(3))


def scan_shaker_forbidden_device_keys(value: Any, path: str) -> None:
    """Reject shaker evaluator-truth keys anywhere inside a public device payload."""
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in SHAKER_FORBIDDEN_METADATA_KEYS:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden non-public shaker key {key!r} inside {path}",
                )
            scan_shaker_forbidden_device_keys(nested, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_shaker_forbidden_device_keys(item, f"{path}[{idx}]")


def extract_shaker_device_public_metadata(
    dev_id: str,
    cap: Any,
    adapter: Any,
    *,
    shaker_empty_custody: bool,
) -> dict[str, Any]:
    """Extract strictly public metadata for a live ``WorldPlateShakerAdapter`` when opted in."""
    if not shaker_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"plate_shaker device {dev_id!r} requires explicit [public].shaker_empty_custody = true",
        )
    if not isinstance(adapter, WorldPlateShakerAdapter) or getattr(cap, "asset", None) != SHAKER_ASSET_ID:
        raise _fail(
            "UnsupportedLayout",
            f"Device {dev_id!r} does not host a compatible WorldPlateShakerAdapter",
        )
    if bool(getattr(cap, "official_ops", False)):
        raise _fail(
            "UnsupportedLayout",
            f"plate_shaker device {dev_id!r} does not support official_ops=true in formal custody panel binding",
        )
    expected_slot = (dev_id, SHAKER_SLOT_ID)
    if getattr(adapter, "slot_key", None) != expected_slot:
        raise _fail(
            "InvalidSnapshot",
            f"plate_shaker device {dev_id!r} slot_key disagrees with measured slot {list(expected_slot)!r}",
        )
    return {
        "asset": SHAKER_ASSET_ID,
        "official_ops": False,
        "adapter_kind": SHAKER_ASSET_ID,
        "internal_meshes": list(SHAKER_INTERNAL_MESHES),
        "measured_slots": [list(expected_slot)],
        "measured_stage_anchors": [
            {
                "slot": list(expected_slot),
                "local_yup_m": list(SHAKER_MEASURED_LOCAL_ANCHOR_YUP_M),
                "carrier_relative_yaw_rad": SHAKER_CARRIER_RELATIVE_YAW_RAD,
                "native_mesh_node": SHAKER_NATIVE_MESH_NODE,
                "native_up_axis": SHAKER_NATIVE_UP_AXIS,
            }
        ],
    }


def validate_shaker_session_opt_in(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
) -> bool:
    """Validate and cross-check the formal ``shaker_empty_custody`` opt-in flag."""
    if "shaker_empty_custody" in metadata:
        raw_flag = metadata["shaker_empty_custody"]
        if type(raw_flag) is not bool:
            raise _fail("InvalidSnapshot", "Session metadata shaker_empty_custody must be a boolean")
        enabled = raw_flag
    else:
        enabled = False

    raw_pub_meta = initial_inspect.get("public_meta")
    if raw_pub_meta is not None:
        if not isinstance(raw_pub_meta, Mapping):
            raise _fail("InvalidSnapshot", "initial_inspect['public_meta'] must be a mapping or None")
        if "shaker_empty_custody" in raw_pub_meta and type(raw_pub_meta["shaker_empty_custody"]) is not bool:
            raise _fail("InvalidSnapshot", "initial_inspect.public_meta.shaker_empty_custody must be a boolean")
        inspect_enabled = bool(raw_pub_meta.get("shaker_empty_custody", False))
        if inspect_enabled != enabled:
            raise _fail(
                "UnsupportedLayout",
                "Session metadata shaker_empty_custody disagrees with initial public world snapshot",
            )
    elif enabled:
        raise _fail(
            "UnsupportedLayout",
            "shaker_empty_custody=true requires matching public_meta.shaker_empty_custody in initial snapshot",
        )
    return enabled


def parse_shaker_device_metadata(
    dev_name: str,
    raw_dev: Mapping[str, Any],
    dev_measured_slots: set[tuple[str, str]],
    internal_tuple: tuple[str, ...],
    *,
    official_ops: bool,
    shaker_empty_custody: bool,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Validate public metadata for one hosted ``plate_shaker`` device."""
    if not shaker_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"plate_shaker device {dev_name!r} requires explicit [public].shaker_empty_custody = true",
        )
    if official_ops:
        raise _fail(
            "UnsupportedLayout",
            f"plate_shaker device {dev_name!r} cannot enable official_ops=true in custody panel binding",
        )
    expected_slot = (dev_name, SHAKER_SLOT_ID)
    if dev_measured_slots != {expected_slot}:
        raise _fail(
            "InvalidSnapshot",
            f"plate_shaker device {dev_name!r} measured_slots must equal {[list(expected_slot)]!r}",
        )
    missing_internal = sorted(set(SHAKER_INTERNAL_MESHES) - set(internal_tuple))
    if missing_internal:
        raise _fail(
            "DuplicateInternalMesh",
            f"plate_shaker device {dev_name!r} metadata missing permanent internal meshes {missing_internal}",
        )
    raw_anchors = raw_dev.get("measured_stage_anchors")
    if not isinstance(raw_anchors, (list, tuple)) or len(raw_anchors) != 1:
        raise _fail(
            "InvalidSnapshot",
            f"plate_shaker device {dev_name!r} metadata must declare exactly one measured_stage_anchors entry",
        )
    anchor_entry = raw_anchors[0]
    if not isinstance(anchor_entry, Mapping):
        raise _fail(
            "InvalidSnapshot",
            f"plate_shaker device {dev_name!r} measured anchor entry must be a mapping",
        )
    raw_slot = anchor_entry.get("slot")
    if not isinstance(raw_slot, (list, tuple)) or len(raw_slot) != 2 or tuple(raw_slot) != expected_slot:
        raise _fail(
            "InvalidSnapshot",
            f"plate_shaker device {dev_name!r} measured anchor slot must equal {list(expected_slot)!r}",
        )
    local_yup = _require_vec3(
        anchor_entry.get("local_yup_m"),
        field=f"devices.{dev_name}.measured_stage_anchors.local_yup_m",
    )
    if not _vectors_close(local_yup, SHAKER_MEASURED_LOCAL_ANCHOR_YUP_M):
        raise _fail(
            "InvalidPortTransform",
            f"plate_shaker device {dev_name!r} measured local anchor disagrees with measured Y-up datum",
        )
    raw_rel_yaw = anchor_entry.get("carrier_relative_yaw_rad", SHAKER_CARRIER_RELATIVE_YAW_RAD)
    rel_yaw = _require_num(
        raw_rel_yaw,
        field=f"devices.{dev_name}.measured_stage_anchors.carrier_relative_yaw_rad",
    )
    if abs(rel_yaw - SHAKER_CARRIER_RELATIVE_YAW_RAD) > _YAW_TOL_RAD:
        raise _fail(
            "InvalidPortTransform",
            f"plate_shaker device {dev_name!r} carrier_relative_yaw_rad disagrees with measured datum",
        )
    raw_node = anchor_entry.get("native_mesh_node", SHAKER_NATIVE_MESH_NODE)
    node = _require_str(
        raw_node,
        field=f"devices.{dev_name}.measured_stage_anchors.native_mesh_node",
        error_id="InvalidPortSpec",
    )
    if node != SHAKER_NATIVE_MESH_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"plate_shaker device {dev_name!r} native_mesh_node must be {SHAKER_NATIVE_MESH_NODE!r}",
        )
    raw_axis = anchor_entry.get("native_up_axis", SHAKER_NATIVE_UP_AXIS)
    axis = _require_str(
        raw_axis,
        field=f"devices.{dev_name}.measured_stage_anchors.native_up_axis",
        error_id="InvalidPortTransform",
    )
    if axis != SHAKER_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"plate_shaker device {dev_name!r} must remain native {SHAKER_NATIVE_UP_AXIS}-up",
        )
    return {
        expected_slot: {
            "local_yup_m": list(SHAKER_MEASURED_LOCAL_ANCHOR_YUP_M),
            "carrier_relative_yaw_rad": SHAKER_CARRIER_RELATIVE_YAW_RAD,
            "native_mesh_node": SHAKER_NATIVE_MESH_NODE,
            "native_up_axis": SHAKER_NATIVE_UP_AXIS,
        }
    }


def validate_shaker_initial_inspect_device(
    dev_name: str,
    initial_inspect: Mapping[str, Any],
) -> None:
    """Verify the initial public snapshot device entry matches custody-only ``plate_shaker``."""
    raw_devices = initial_inspect.get("devices")
    if not isinstance(raw_devices, Mapping) or dev_name not in raw_devices:
        raise _fail(
            "DeviceMismatch",
            f"Initial public snapshot is missing hosted plate_shaker device {dev_name!r}",
        )
    entry = raw_devices[dev_name]
    if not isinstance(entry, Mapping):
        raise _fail("InvalidSnapshot", f"initial_inspect.devices[{dev_name!r}] must be a mapping")
    raw_slots = entry.get("slots")
    if raw_slots is not None and (not isinstance(raw_slots, (list, tuple)) or list(raw_slots) != [SHAKER_SLOT_ID]):
        raise _fail(
            "InvalidSnapshot",
            f"Hosted plate_shaker device {dev_name!r} must expose only slot {SHAKER_SLOT_ID!r}",
        )
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    if pub.get("asset") not in (None, SHAKER_ASSET_ID):
        raise _fail(
            "DeviceMismatch",
            f"Initial snapshot device {dev_name!r} asset disagrees with {SHAKER_ASSET_ID!r}",
        )
    if "clamp_locked" in pub or "clamp_open" in pub:
        raise _fail(
            "InvalidSnapshot",
            f"Custody-only plate_shaker device {dev_name!r} must not fabricate clamp telemetry fields",
        )


def validate_shaker_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
) -> None:
    """Validate explicit panel layout device declaration for ``plate_shaker``."""
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    if _normalize_model_url(view_out.get("model")) != SHAKER_MODEL_URL:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] model must resolve to {SHAKER_MODEL_URL!r}",
        )
    if view_out.get("preview_labware_node") != SHAKER_NATIVE_MESH_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] preview_labware_node must be {SHAKER_NATIVE_MESH_NODE!r}",
        )
    if "workcell_state_bindings" in view_out:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] cannot bind official_ops clamp controls on custody-only plate_shaker",
        )
    view_up_axis = view_out.get("up_axis")
    if view_up_axis is not None and view_up_axis != SHAKER_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"layout.devices[{dev_id!r}] view up_axis must remain native {SHAKER_NATIVE_UP_AXIS}-up",
        )
    if raw_dev_cfg.get("official_ops") is True:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] cannot set official_ops=true on plate_shaker",
        )
    for axis_field in ("up_axis", "native_up_axis"):
        if axis_field in raw_dev_cfg and raw_dev_cfg[axis_field] is not None:
            axis_val = _require_str(
                raw_dev_cfg[axis_field],
                field=f"layout.devices[{dev_id!r}].{axis_field}",
                error_id="InvalidPortTransform",
            )
            if axis_val != SHAKER_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.devices[{dev_id!r}].{axis_field} must be {SHAKER_NATIVE_UP_AXIS!r}",
                )
    if "device_mesh_node" in raw_dev_cfg and raw_dev_cfg["device_mesh_node"] is not None:
        node_val = _require_str(
            raw_dev_cfg["device_mesh_node"],
            field=f"layout.devices[{dev_id!r}].device_mesh_node",
        )
        if node_val != SHAKER_NATIVE_MESH_NODE:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].device_mesh_node must be {SHAKER_NATIVE_MESH_NODE!r}",
            )
    if "device_mesh_field" in raw_dev_cfg and raw_dev_cfg["device_mesh_field"] is not None:
        field_val = _require_str(
            raw_dev_cfg["device_mesh_field"],
            field=f"layout.devices[{dev_id!r}].device_mesh_field",
        )
        if field_val != SHAKER_NATIVE_MESH_FIELD:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].device_mesh_field must be {SHAKER_NATIVE_MESH_FIELD!r}",
            )
    if "adapter_slot_key" in raw_dev_cfg and raw_dev_cfg["adapter_slot_key"] is not None:
        raw_sk = raw_dev_cfg["adapter_slot_key"]
        if not isinstance(raw_sk, (list, tuple)) or list(raw_sk) != [dev_id, SHAKER_SLOT_ID]:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].adapter_slot_key must equal {[dev_id, SHAKER_SLOT_ID]!r}",
            )
    if "model_key" in raw_dev_cfg and raw_dev_cfg["model_key"] is not None:
        mk = _require_str(raw_dev_cfg["model_key"], field=f"layout.devices[{dev_id!r}].model_key")
        model_info = raw_models.get(mk)
        if not isinstance(model_info, Mapping):
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}] references unknown model_key {mk!r}",
            )
        if _normalize_model_url(model_info.get("path")) != SHAKER_MODEL_URL:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].path disagrees with {SHAKER_MODEL_URL!r}",
            )
        if "asset_id" in model_info and model_info["asset_id"] != SHAKER_ASSET_ID:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].asset_id disagrees with {SHAKER_ASSET_ID!r}",
            )
        if "native_up_axis" in model_info and model_info["native_up_axis"] != SHAKER_NATIVE_UP_AXIS:
            raise _fail(
                "InvalidPortTransform",
                f"layout.models[{mk!r}].native_up_axis must be {SHAKER_NATIVE_UP_AXIS!r}",
            )
        if "sha256" in model_info and model_info["sha256"] != SHAKER_MODEL_SHA256:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].sha256 disagrees with pinned plate_shaker model digest",
            )
        if "bytes" in model_info and (type(model_info["bytes"]) is not int or model_info["bytes"] != SHAKER_MODEL_BYTES):
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].bytes disagrees with pinned plate_shaker model size",
            )


def validate_shaker_layout_slot(
    slot_key: tuple[str, str],
    spec: Any,
    dev_layout: Mapping[str, Any],
    port_layout: Mapping[str, Any],
    geom: Mapping[str, Any] | None,
    *,
    expected_anchor: Mapping[str, Any],
    declared_internal_meshes: Iterable[str],
) -> None:
    """Validate explicit panel slot binding, native mesh ownership, and measured Y-up anchor."""
    dev_id, slot_id = slot_key
    if slot_id != SHAKER_SLOT_ID:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"plate_shaker device {dev_id!r} only supports measured slot {SHAKER_SLOT_ID!r}",
        )
    internal_set = set(declared_internal_meshes)
    missing_internal = sorted(set(SHAKER_INTERNAL_MESHES) - internal_set)
    if missing_internal:
        raise _fail(
            "DuplicateInternalMesh",
            f"Explicit panel layout must lock internal meshes {missing_internal} for device {dev_id!r}",
        )
    if not spec.native_mesh or spec.device_mesh_node != SHAKER_NATIVE_MESH_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"Shaker slot {list(slot_key)!r} must bind native mesh {SHAKER_NATIVE_MESH_NODE!r} (native_mesh=true)",
        )
    if spec.device_mesh_node in internal_set:
        raise _fail(
            "DuplicateInternalMesh",
            f"Shaker slot {list(slot_key)!r} cannot bind permanent internal mesh {spec.device_mesh_node!r}",
        )
    if spec.device_mesh_field is not None and spec.device_mesh_field != SHAKER_NATIVE_MESH_FIELD:
        raise _fail(
            "InvalidPortSpec",
            f"Shaker slot {list(slot_key)!r} device_mesh_field must be {SHAKER_NATIVE_MESH_FIELD!r}",
        )
    if spec.accepts and set(spec.accepts) != set(SHAKER_ACCEPTED_FORMATS):
        raise _fail(
            "IncompatibleCarrierFormat",
            f"Shaker slot {list(slot_key)!r} must accept {list(SHAKER_ACCEPTED_FORMATS)!r}",
        )

    measured_local = expected_anchor["local_yup_m"]
    expected_rel_yaw = float(expected_anchor["carrier_relative_yaw_rad"])
    expected_world = _apply_device_world_pose_once(
        measured_local,
        dev_layout["position_m"],
        float(dev_layout["yaw_rad"]),
    )
    actual_world = _require_vec3(port_layout.get("position_m"), field=f"{spec.port_id}.position_m")
    if not _vectors_close(actual_world, expected_world):
        raise _fail(
            "InvalidPortTransform",
            f"Shaker slot {list(slot_key)!r} position disagrees with measured Y-up OrbitalDeck anchor",
        )
    expected_world_yaw = float(dev_layout["yaw_rad"]) + expected_rel_yaw
    actual_world_yaw = _require_num(port_layout.get("yaw_rad"), field=f"{spec.port_id}.yaw_rad")
    if abs(actual_world_yaw - expected_world_yaw) > _YAW_TOL_RAD:
        raise _fail(
            "InvalidPortTransform",
            f"Shaker slot {list(slot_key)!r} yaw disagrees with measured carrier_relative_yaw_rad=0.0",
        )

    if geom is not None:
        bound_dev = geom.get("bound_to_device")
        if bound_dev != dev_id:
            raise _fail(
                "InvalidPortTransform",
                f"Shaker slot {list(slot_key)!r} geometry_binding must set bound_to_device={dev_id!r}",
            )
        for zup_key in _FORBIDDEN_ZUP_GEOM_KEYS:
            if zup_key in geom and geom[zup_key] is not None:
                raise _fail(
                    "InvalidPortTransform",
                    f"Shaker slot {list(slot_key)!r} is native Y-up and forbids Z-up field {zup_key!r}",
                )
        for axis_key in ("native_up_axis", "up_axis"):
            if axis_key in geom and geom[axis_key] is not None:
                axis_val = _require_str(
                    geom[axis_key],
                    field=f"{spec.port_id}.{axis_key}",
                    error_id="InvalidPortTransform",
                )
                if axis_val != SHAKER_NATIVE_UP_AXIS:
                    raise _fail(
                        "InvalidPortTransform",
                        f"Shaker slot {list(slot_key)!r} geometry_binding must remain native Y-up",
                    )
        local_raw = geom.get("device_local_yup_m")
        if local_raw is None:
            raise _fail(
                "InvalidPortTransform",
                f"Shaker slot {list(slot_key)!r} geometry_binding must declare device_local_yup_m",
            )
        local_declared = _require_vec3(local_raw, field=f"{spec.port_id}.device_local_yup_m")
        if not _vectors_close(local_declared, measured_local):
            raise _fail(
                "InvalidPortTransform",
                f"Shaker slot {list(slot_key)!r} local anchor disagrees with measured [0.0, 0.0482, 0.0] m",
            )
        rel_yaw = 0.0 if geom.get("carrier_relative_yaw_rad") is None else _require_num(
            geom.get("carrier_relative_yaw_rad"),
            field=f"{spec.port_id}.carrier_relative_yaw_rad",
        )
        if abs(rel_yaw - expected_rel_yaw) > _YAW_TOL_RAD:
            raise _fail(
                "InvalidPortTransform",
                f"Shaker slot {list(slot_key)!r} carrier_relative_yaw_rad disagrees with measured 0.0 rad",
            )


__all__ = [
    "SHAKER_ACCEPTED_FORMATS",
    "SHAKER_ASSET_ID",
    "SHAKER_CARRIER_RELATIVE_YAW_RAD",
    "SHAKER_FORBIDDEN_METADATA_KEYS",
    "SHAKER_INTERNAL_MESHES",
    "SHAKER_MEASURED_LOCAL_ANCHOR_YUP_M",
    "SHAKER_MODEL_BYTES",
    "SHAKER_MODEL_SHA256",
    "SHAKER_MODEL_URL",
    "SHAKER_NATIVE_MESH_FIELD",
    "SHAKER_NATIVE_MESH_NODE",
    "SHAKER_NATIVE_UP_AXIS",
    "SHAKER_SLOT_ID",
    "WorldPlateShakerAdapter",
    "extract_shaker_device_public_metadata",
    "parse_shaker_device_metadata",
    "scan_shaker_forbidden_device_keys",
    "shaker_custody_enabled",
    "validate_shaker_initial_inspect_device",
    "validate_shaker_layout_device",
    "validate_shaker_layout_slot",
    "validate_shaker_session_opt_in",
]
