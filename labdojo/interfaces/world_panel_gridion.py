"""Read-only empty-slot monitor panel contract for formal ``gridion_mk1`` sessions.

Provides the pinned chassis GLB metadata, permanent internal-mesh locking,
triple-match opt-in guards, and shared live/registration public-snapshot
validation used by both in-process and cross-process formal unified ``Session``
panel paths in ``world_panel_session.py``.

Design invariants:
1. Opt-in only: enabled strictly when ``[public].gridion_empty_monitor = true``
   is active on a formal unified ``LabWorld`` session hosting one or more real
   ``WorldGridIONEmptyAdapter`` instances (``official_ops=False``).
2. Chassis-only GLB placement: reuses ``models/oxford_nanopore_gridion_mk1.glb``
   (native Y-up, pinned SHA-256 and byte size) placed strictly from explicit
   panel layout coordinates, with zero ``official_ops`` lid/LED bindings, zero
   ``preview_labware_node``, and all structural chassis/empty-bay meshes locked
   in ``device_internal_meshes``.
3. Logical unmapped empty slots only: ``X1``..``X5`` remain unmapped logical
   empty slots with ``idle`` state only. Never invents 3D slot coordinates,
   forged layout ports, carrier meshes, LED/lamp states, load/unload controls,
   run controls, measurements, jobs, consumables, samples, sequences, or real
   hardware interfaces.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from math import isfinite
from typing import Any

from labdojo.cli.unified_gridion_monitor import (
    GRIDION_ACCEPTED_FORMATS,
    GRIDION_ASSET_ID,
    GRIDION_FAMILY,
    GRIDION_HANDOFF_MODE,
    GRIDION_SLOT_IDS,
    WorldGridIONEmptyAdapter,
    gridion_monitor_enabled,
    slot_public_accepts,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError
from labdojo.interfaces.panel_views import normalize_panel_model_url as _normalize_model_url
from labdojo.simulator.world_gridion_empty_adapter import (
    GRIDION_EMPTY_FIXTURE_FORMAT_NAME,
    GRIDION_SIMULATION_MODE,
    GRIDION_SLOT_COUNT,
)


GRIDION_MODEL_URL: str = "models/oxford_nanopore_gridion_mk1.glb"
GRIDION_OPS_MODEL_URL: str = "models/oxford_nanopore_gridion_mk1_ops.glb"
GRIDION_MODEL_SHA256: str = "77b4f1114054276005ee7df1c8d93973c6baafc7a9b70a9fe8cf5da6571a5943"
GRIDION_MODEL_BYTES: int = 1493460
# The finish update in 8e6fba9c preserved the chassis geometry and motion.
_GRIDION_CHASSIS_REVISIONS = (
    (GRIDION_MODEL_SHA256, GRIDION_MODEL_BYTES),
    ("9b035aed9e9ee57d7e431f06d3fd41d2fbad210f91a06504e1cda1dc465841cc", 1493868),
)
GRIDION_NATIVE_UP_AXIS: str = "Y"
GRIDION_MONITOR_STATE: str = "idle"

GRIDION_INTERNAL_MESHES: tuple[str, ...] = (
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
)

GRIDION_TRUTH_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "armed_synthetic_faults",
    "armed_unconfirmed_slots",
    "hidden_note",
    "job_ledger",
    "slot_run_counts",
})

GRIDION_FORBIDDEN_METADATA_KEYS: frozenset[str] = GRIDION_TRUTH_FORBIDDEN_KEYS | frozenset({
    "basecall",
    "basecalling",
    "consumables",
    "fastq",
    "flow_cell",
    "flow_cell_id",
    "flowcell",
    "flowcell_id",
    "hardware_endpoint",
    "measurements",
    "minknow",
    "pod5",
    "raw_signal",
    "real_hardware",
    "sequences",
    "usb_device",
})

_GRIDION_LAYOUT_DEVICE_ALLOWED_KEYS: frozenset[str] = frozenset({
    "asset",
    "empty_monitor",
    "label",
    "model_key",
    "native_up_axis",
    "position_m",
    "up_axis",
    "view",
    "yaw_rad",
})

_GRIDION_EMPTY_MONITOR_ALLOWED_KEYS: frozenset[str] = frozenset({
    "mode",
    "slot_states",
    "slots",
    "state",
    "unmapped_logical_slots",
})

_GRIDION_DEVICE_ENTRY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "device_id",
    "public",
    "slot_capabilities",
    "slots",
})

_GRIDION_SLOT_CAP_ALLOWED_KEYS: frozenset[str] = frozenset({
    "access_field",
    "accepted_formats",
    "allow_unload_while_faulted",
    "allow_while_running",
    "description",
    "require_access_open",
    "slot_id",
})

_GRIDION_PUBLIC_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "active_jobs",
    "asset",
    "asset_id",
    "attached",
    "confirmed_positions",
    "device_id",
    "display_name",
    "faulted_slots",
    "label",
    "mode",
    "next_public_deadline_s",
    "occupied_positions",
    "pending_confirmation_slots",
    "public_meta",
    "slot_count",
    "slot_faults",
    "slot_names",
    "slot_states",
    "slots",
    "state",
    "time_s",
    "world_id",
})

_GRIDION_WORLD_SLOT_ALLOWED_KEYS: frozenset[str] = frozenset({
    "available",
    "block_reason",
    "blocked",
    "occupant",
    "reserved_by_transfer",
    "reserved_for_carrier",
    "slot",
    "source_lock_carrier",
    "source_lock_transfer",
    "uncertain_carrier",
})

_GRIDION_NON_CONFIRMED_LOCK_KEYS: tuple[str, ...] = (
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
)

_FORBIDDEN_VIEW_KEYS: frozenset[str] = frozenset({
    "arm_nodes",
    "cover_node",
    "inspection",
    "preview_labware_node",
    "tray_node",
    "workcell_access_node",
    "workcell_state_bindings",
})


def _fail(error_id: str, message: str, *, details: Mapping[str, Any] | None = None) -> PanelSlotMappingError:
    err = PanelSlotMappingError(error_id, message, details=dict(details) if details else None)
    err.__cause__ = None
    err.__context__ = None
    return err


def _require_str(value: object, *, field: str, error_id: str = "InvalidPortSpec") -> str:
    if type(value) is not str or not value or value != value.strip():
        raise _fail(error_id, f"{field} must be a non-empty string without surrounding whitespace")
    return value


def is_gridion_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` resolves to either the GridION chassis or derived ops GLB."""
    normalized = _normalize_model_url(model_path)
    return normalized in (GRIDION_MODEL_URL, GRIDION_OPS_MODEL_URL)


def resolve_gridion_monitor_view(base_view: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the strictly static chassis-only panel view for read-only ``gridion_mk1`` monitor."""
    view: dict[str, Any] = {
        "model": GRIDION_MODEL_URL,
        "up_axis": GRIDION_NATIVE_UP_AXIS,
    }
    if isinstance(base_view, Mapping):
        for key in ("display_name", "source_url"):
            val = base_view.get(key)
            if type(val) is str and val.strip():
                view[key] = val.strip()
    return view


def canonical_gridion_empty_monitor_descriptor() -> dict[str, Any]:
    """Return the minimal public read-only empty-slot descriptor attached to a GridION layout device."""
    return {
        "mode": GRIDION_HANDOFF_MODE,
        "state": GRIDION_MONITOR_STATE,
        "slots": list(GRIDION_SLOT_IDS),
        "slot_states": {sid: GRIDION_MONITOR_STATE for sid in GRIDION_SLOT_IDS},
        "unmapped_logical_slots": True,
    }


def scan_gridion_forbidden_device_keys(value: Any, path: str, *, include_domain_keys: bool = False) -> None:
    """Reject GridION evaluator-truth (and optionally forbidden domain) keys inside a payload."""
    forbidden = GRIDION_FORBIDDEN_METADATA_KEYS if include_domain_keys else GRIDION_TRUTH_FORBIDDEN_KEYS
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in forbidden:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden non-public GridION key {key!r} inside {path}",
                )
            scan_gridion_forbidden_device_keys(nested, f"{path}.{key}", include_domain_keys=include_domain_keys)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_gridion_forbidden_device_keys(item, f"{path}[{idx}]", include_domain_keys=include_domain_keys)


def _entry_is_gridion(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    return pub.get("asset_id") == GRIDION_ASSET_ID or pub.get("asset") == GRIDION_ASSET_ID


def extract_gridion_device_public_metadata(
    dev_id: str,
    cap: Any,
    adapter: Any,
    *,
    gridion_empty_monitor: bool,
) -> dict[str, Any]:
    """Extract strictly public metadata for a live ``WorldGridIONEmptyAdapter`` when opted in."""
    if not gridion_empty_monitor:
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_id!r} requires explicit [public].gridion_empty_monitor = true",
        )
    if not isinstance(adapter, WorldGridIONEmptyAdapter) or getattr(cap, "asset", None) != GRIDION_ASSET_ID:
        raise _fail(
            "UnsupportedLayout",
            f"Device {dev_id!r} does not host a compatible WorldGridIONEmptyAdapter",
        )
    if bool(getattr(cap, "official_ops", False)):
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_id!r} does not support official_ops=true in empty monitor panel binding",
        )
    if getattr(cap, "handoff_mode", None) != GRIDION_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_id!r} must use handoff_mode={GRIDION_HANDOFF_MODE!r}",
        )
    if tuple(getattr(cap, "capabilities", ())) != ():
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_id!r} must expose strictly empty operational capabilities",
        )
    if adapter.state != GRIDION_MONITOR_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"gridion_mk1 device {dev_id!r} state must be {GRIDION_MONITOR_STATE!r}",
        )
    if tuple(adapter.position_names()) != GRIDION_SLOT_IDS:
        raise _fail(
            "InvalidSnapshot",
            f"gridion_mk1 device {dev_id!r} slots must equal {list(GRIDION_SLOT_IDS)!r}",
        )
    for sid in GRIDION_SLOT_IDS:
        if adapter.slot_state(sid) != GRIDION_MONITOR_STATE:
            raise _fail(
                "InvalidSnapshot",
                f"gridion_mk1 device {dev_id!r} slot {sid!r} state must be {GRIDION_MONITOR_STATE!r}",
            )
        if adapter.carrier_at(sid) is not None:
            raise _fail(
                "InvalidSnapshot",
                f"gridion_mk1 device {dev_id!r} slot {sid!r} must remain empty",
            )
    if adapter.pending_confirmation_slots():
        raise _fail(
            "InvalidSnapshot",
            f"gridion_mk1 device {dev_id!r} cannot hold pending confirmation slots",
        )
    return {
        "asset": GRIDION_ASSET_ID,
        "official_ops": False,
        "adapter_kind": GRIDION_ASSET_ID,
        "handoff_mode": GRIDION_HANDOFF_MODE,
        "internal_meshes": list(GRIDION_INTERNAL_MESHES),
        "measured_slots": [],
        "measured_stage_anchors": [],
        "logical_slots": [[dev_id, sid] for sid in GRIDION_SLOT_IDS],
    }


def validate_gridion_session_opt_in(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
) -> bool:
    """Validate and cross-check the formal ``gridion_empty_monitor`` opt-in flag."""
    if "gridion_empty_monitor" in metadata:
        raw_flag = metadata["gridion_empty_monitor"]
        if type(raw_flag) is not bool:
            raise _fail("InvalidSnapshot", "Session metadata gridion_empty_monitor must be a boolean")
        enabled = raw_flag
    else:
        enabled = False

    raw_pub_meta = initial_inspect.get("public_meta")
    if raw_pub_meta is not None:
        if not isinstance(raw_pub_meta, Mapping):
            raise _fail("InvalidSnapshot", "initial_inspect['public_meta'] must be a mapping or None")
        if "gridion_empty_monitor" in raw_pub_meta and type(raw_pub_meta["gridion_empty_monitor"]) is not bool:
            raise _fail("InvalidSnapshot", "initial_inspect.public_meta.gridion_empty_monitor must be a boolean")
        inspect_enabled = bool(raw_pub_meta.get("gridion_empty_monitor", False))
        if inspect_enabled != enabled:
            raise _fail(
                "UnsupportedLayout",
                "Session metadata gridion_empty_monitor disagrees with initial public world snapshot",
            )
    elif enabled:
        raise _fail(
            "UnsupportedLayout",
            "gridion_empty_monitor=true requires matching public_meta.gridion_empty_monitor in initial snapshot",
        )
    return enabled


def parse_gridion_device_metadata(
    dev_name: str,
    raw_dev: Mapping[str, Any],
    internal_tuple: tuple[str, ...],
    *,
    official_ops: bool,
    gridion_empty_monitor: bool,
) -> list[tuple[str, str]]:
    """Validate public metadata for one hosted read-only ``gridion_mk1`` monitor device."""
    if not gridion_empty_monitor:
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_name!r} requires explicit [public].gridion_empty_monitor = true",
        )
    if official_ops:
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_name!r} cannot enable official_ops=true in empty monitor panel binding",
        )
    handoff_mode = raw_dev.get("handoff_mode")
    if handoff_mode is not None and handoff_mode != GRIDION_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"gridion_mk1 device {dev_name!r} handoff_mode must be {GRIDION_HANDOFF_MODE!r}",
        )
    raw_measured = raw_dev.get("measured_slots")
    if not isinstance(raw_measured, (list, tuple)) or len(raw_measured) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"gridion_mk1 device {dev_name!r} must declare empty measured_slots (logical unmapped slots only)",
        )
    raw_anchors = raw_dev.get("measured_stage_anchors", [])
    if not isinstance(raw_anchors, (list, tuple)) or len(raw_anchors) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"gridion_mk1 device {dev_name!r} must declare empty measured_stage_anchors",
        )
    missing_internal = sorted(set(GRIDION_INTERNAL_MESHES) - set(internal_tuple))
    if missing_internal:
        raise _fail(
            "DuplicateInternalMesh",
            f"gridion_mk1 device {dev_name!r} metadata missing permanent internal meshes {missing_internal}",
        )
    expected_logical = [[dev_name, sid] for sid in GRIDION_SLOT_IDS]
    raw_logical = raw_dev.get("logical_slots")
    if not isinstance(raw_logical, (list, tuple)) or [list(item) if isinstance(item, (list, tuple)) else item for item in raw_logical] != expected_logical:
        raise _fail(
            "InvalidSnapshot",
            f"gridion_mk1 device {dev_name!r} logical_slots must equal {expected_logical!r}",
        )
    return [(dev_name, sid) for sid in GRIDION_SLOT_IDS]


def _validate_gridion_empty_monitor_descriptor(raw: Any, field: str) -> None:
    if not isinstance(raw, Mapping):
        raise _fail("InvalidPortSpec", f"{field} must be a mapping")
    scan_gridion_forbidden_device_keys(raw, field, include_domain_keys=True)
    extra = sorted(set(raw.keys()) - _GRIDION_EMPTY_MONITOR_ALLOWED_KEYS)
    if extra:
        raise _fail("InvalidPortSpec", f"{field} contains unsupported key(s): {extra}")
    if "mode" in raw and raw["mode"] != GRIDION_HANDOFF_MODE:
        raise _fail("InvalidPortSpec", f"{field}.mode must be {GRIDION_HANDOFF_MODE!r}")
    if "state" in raw and raw["state"] != GRIDION_MONITOR_STATE:
        raise _fail("InvalidPortSpec", f"{field}.state must be {GRIDION_MONITOR_STATE!r}")
    if "slots" in raw:
        raw_slots = raw["slots"]
        if not isinstance(raw_slots, (list, tuple)) or list(raw_slots) != list(GRIDION_SLOT_IDS):
            raise _fail("InvalidPortSpec", f"{field}.slots must equal {list(GRIDION_SLOT_IDS)!r}")
    if "slot_states" in raw:
        raw_states = raw["slot_states"]
        if not isinstance(raw_states, Mapping) or set(raw_states.keys()) != set(GRIDION_SLOT_IDS):
            raise _fail("InvalidPortSpec", f"{field}.slot_states must cover exact slots {list(GRIDION_SLOT_IDS)!r}")
        for sid in GRIDION_SLOT_IDS:
            if raw_states[sid] != GRIDION_MONITOR_STATE:
                raise _fail("InvalidPortSpec", f"{field}.slot_states[{sid!r}] must be {GRIDION_MONITOR_STATE!r}")
    if "unmapped_logical_slots" in raw and raw["unmapped_logical_slots"] is not True:
        raise _fail("InvalidPortSpec", f"{field}.unmapped_logical_slots must be true")


def validate_gridion_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
    *,
    cli_mode: str | None = None,
) -> None:
    """Validate explicit panel layout device declaration for read-only ``gridion_mk1`` monitor."""
    if cli_mode is not None:
        raise _fail(
            "UnsupportedLayout",
            f"layout.devices[{dev_id!r}] ({GRIDION_ASSET_ID}) does not support cli_mode={cli_mode!r}",
        )
    scan_gridion_forbidden_device_keys(raw_dev_cfg, f"layout.devices[{dev_id!r}]", include_domain_keys=True)
    extra_keys = sorted(set(raw_dev_cfg.keys()) - _GRIDION_LAYOUT_DEVICE_ALLOWED_KEYS)
    if extra_keys:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] contains unsupported GridION field(s): {extra_keys}",
        )
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    if _normalize_model_url(view_out.get("model")) != GRIDION_MODEL_URL:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] model must resolve to {GRIDION_MODEL_URL!r}",
        )
    if view_out.get("up_axis") != GRIDION_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"layout.devices[{dev_id!r}] view up_axis must remain native {GRIDION_NATIVE_UP_AXIS}-up",
        )
    for bad_view_key in sorted(_FORBIDDEN_VIEW_KEYS):
        if bad_view_key in view_out:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view forbids operational binding key {bad_view_key!r}",
            )
    for axis_field in ("up_axis", "native_up_axis"):
        if axis_field in raw_dev_cfg and raw_dev_cfg[axis_field] is not None:
            axis_val = _require_str(
                raw_dev_cfg[axis_field],
                field=f"layout.devices[{dev_id!r}].{axis_field}",
                error_id="InvalidPortTransform",
            )
            if axis_val != GRIDION_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.devices[{dev_id!r}].{axis_field} must be {GRIDION_NATIVE_UP_AXIS!r}",
                )
    if "empty_monitor" in raw_dev_cfg and raw_dev_cfg["empty_monitor"] is not None:
        _validate_gridion_empty_monitor_descriptor(
            raw_dev_cfg["empty_monitor"],
            f"layout.devices[{dev_id!r}].empty_monitor",
        )
    if "model_key" in raw_dev_cfg and raw_dev_cfg["model_key"] is not None:
        mk = _require_str(raw_dev_cfg["model_key"], field=f"layout.devices[{dev_id!r}].model_key")
        model_info = raw_models.get(mk)
        if not isinstance(model_info, Mapping):
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}] references unknown model_key {mk!r}",
            )
        if _normalize_model_url(model_info.get("path")) != GRIDION_MODEL_URL:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].path disagrees with {GRIDION_MODEL_URL!r}",
            )
        if "asset_id" in model_info and model_info["asset_id"] != GRIDION_ASSET_ID:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].asset_id disagrees with {GRIDION_ASSET_ID!r}",
            )
        for axis_key in ("native_up_axis", "up_axis"):
            if axis_key in model_info and model_info[axis_key] != GRIDION_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.models[{mk!r}].{axis_key} must be {GRIDION_NATIVE_UP_AXIS!r}",
                )
        matching_sizes = [
            size for digest, size in _GRIDION_CHASSIS_REVISIONS
            if model_info.get("sha256", digest) == digest
        ]
        if not matching_sizes:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].sha256 disagrees with pinned gridion_mk1 chassis digest",
            )
        if "bytes" in model_info and (type(model_info["bytes"]) is not int or model_info["bytes"] not in matching_sizes):
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].bytes disagrees with pinned gridion_mk1 chassis size",
            )


def validate_gridion_layout_isolation(
    gridion_device_ids: Iterable[str],
    *,
    slot_port_map: Mapping[tuple[str, str], Any],
    raw_ports: Mapping[str, Any],
    geom_by_slot: Mapping[tuple[str, str], Mapping[str, Any]],
    carrier_models: Mapping[str, Mapping[str, str]],
    raw_carrier_assets: Mapping[str, Any] | None,
    raw_carrier_asset_refs: Mapping[str, Any] | None,
    raw_models: Mapping[str, Any],
    device_internal_meshes: Mapping[str, Iterable[str]],
) -> None:
    """Enforce zero forged ports, zero carrier-template chassis bindings, and locked internal meshes."""
    gset = set(gridion_device_ids)
    if not gset:
        return

    for dev_id in sorted(gset):
        declared = set(device_internal_meshes.get(dev_id, ()))
        missing = sorted(set(GRIDION_INTERNAL_MESHES) - declared)
        if missing:
            raise _fail(
                "DuplicateInternalMesh",
                f"Explicit panel layout must lock internal meshes {missing} for device {dev_id!r}",
            )

    for slot_key, spec in sorted(slot_port_map.items()):
        owner, _sid = slot_key
        if owner in gset or getattr(spec, "device", None) in gset:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only GridION monitor forbids mapping logical slot {list(slot_key)!r} to a 3D panel port",
            )

    for slot_key, geom in sorted(geom_by_slot.items()):
        if slot_key[0] in gset or (isinstance(geom, Mapping) and geom.get("bound_to_device") in gset):
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only GridION monitor forbids geometry_binding on {list(slot_key)!r}",
            )

    for raw_port_id, raw_port in sorted(raw_ports.items()):
        if type(raw_port_id) is str:
            for dev_id in sorted(gset):
                if raw_port_id == dev_id or raw_port_id.startswith(f"{dev_id}."):
                    raise _fail(
                        "UnmeasuredSlotMapping",
                        f"Read-only GridION monitor forbids forged layout port {raw_port_id!r}",
                    )
        if isinstance(raw_port, Mapping) and raw_port.get("device") in gset:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only GridION monitor forbids layout port {raw_port_id!r} bound to device {raw_port.get('device')!r}",
            )

    for fmt, ref in sorted(carrier_models.items()):
        dev = ref.get("device") if isinstance(ref, Mapping) else None
        if dev in gset:
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot bind a carrier template to GridION chassis {dev!r}",
            )
        if isinstance(ref, Mapping) and is_gridion_model_url(ref.get("model")):
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot bind GridION chassis GLB as a carrier template",
            )

    if isinstance(raw_carrier_assets, Mapping):
        for dev, entry in sorted(raw_carrier_assets.items()):
            if dev in gset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_assets[{dev!r}] cannot bind a carrier template to GridION chassis",
                )
            if isinstance(entry, Mapping) and is_gridion_model_url(entry.get("model")):
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_assets[{dev!r}] cannot bind GridION chassis GLB as a carrier template",
                )

    if isinstance(raw_carrier_asset_refs, Mapping):
        for dev, entry in sorted(raw_carrier_asset_refs.items()):
            if dev in gset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_asset_refs[{dev!r}] cannot bind a carrier template to GridION chassis",
                )
            if isinstance(entry, Mapping):
                mkey = entry.get("model_key")
                model_info = raw_models.get(mkey) if type(mkey) is str else None
                if isinstance(model_info, Mapping) and is_gridion_model_url(model_info.get("path")):
                    raise _fail(
                        "InvalidPortSpec",
                        f"carrier_model_asset_refs[{dev!r}] cannot bind GridION chassis GLB as a carrier template",
                    )


def _validate_single_gridion_device_snapshot(
    dev_id: str,
    entry: Mapping[str, Any],
    *,
    world_id: str | None,
) -> None:
    scan_gridion_forbidden_device_keys(entry, f"world_inspect.devices[{dev_id!r}]", include_domain_keys=True)
    extra_entry = sorted(set(entry.keys()) - _GRIDION_DEVICE_ENTRY_ALLOWED_KEYS)
    if extra_entry:
        raise _fail(
            "InvalidSnapshot",
            f"GridION device {dev_id!r} entry contains unsupported field(s): {extra_entry}",
        )
    if "device_id" in entry and entry["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"GridION device entry {dev_id!r} device_id disagrees with key")
    raw_entry_slots = entry.get("slots")
    if raw_entry_slots is not None:
        if not isinstance(raw_entry_slots, (list, tuple)) or list(raw_entry_slots) != list(GRIDION_SLOT_IDS):
            raise _fail(
                "InvalidSnapshot",
                f"GridION device {dev_id!r} slots must equal {list(GRIDION_SLOT_IDS)!r}",
            )
    if "slot_capabilities" in entry and entry["slot_capabilities"] is not None:
        raw_caps = entry["slot_capabilities"]
        if not isinstance(raw_caps, Mapping) or set(raw_caps.keys()) != set(GRIDION_SLOT_IDS):
            raise _fail(
                "InvalidSnapshot",
                f"GridION device {dev_id!r} slot_capabilities must cover exact slots {list(GRIDION_SLOT_IDS)!r}",
            )
        for sid in GRIDION_SLOT_IDS:
            cap_entry = raw_caps[sid]
            if not isinstance(cap_entry, Mapping):
                raise _fail("InvalidSnapshot", f"GridION slot_capabilities[{dev_id!r}][{sid!r}] must be a mapping")
            extra_cap = sorted(set(cap_entry.keys()) - _GRIDION_SLOT_CAP_ALLOWED_KEYS)
            if extra_cap:
                raise _fail("InvalidSnapshot", f"GridION slot_capabilities[{dev_id!r}][{sid!r}] has unsupported key(s)")
            if cap_entry.get("slot_id") not in (None, sid):
                raise _fail("InvalidSnapshot", f"GridION slot_capabilities[{dev_id!r}][{sid!r}].slot_id disagrees")
            acc = cap_entry.get("accepted_formats")
            if acc is not None:
                if not isinstance(acc, (list, tuple)) or list(acc) not in ([], [GRIDION_EMPTY_FIXTURE_FORMAT_NAME]):
                    raise _fail(
                        "InvalidSnapshot",
                        f"GridION slot_capabilities[{dev_id!r}][{sid!r}] declares unsupported accepted_formats",
                    )

    pub = entry.get("public")
    if not isinstance(pub, Mapping):
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must provide a public state mapping")
    extra_pub = sorted(set(pub.keys()) - _GRIDION_PUBLIC_ALLOWED_KEYS)
    if extra_pub:
        raise _fail(
            "InvalidSnapshot",
            f"GridION device {dev_id!r} public state contains unsupported field(s): {extra_pub}",
        )
    if "device_id" in pub and pub["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"GridION device {dev_id!r} public.device_id disagrees with device key")

    asset_id = pub.get("asset_id")
    asset = pub.get("asset")
    if asset_id is None and asset is None:
        raise _fail("DeviceMismatch", f"GridION device {dev_id!r} public state missing asset_id")
    if asset_id is not None and asset_id != GRIDION_ASSET_ID:
        raise _fail("DeviceMismatch", f"GridION device {dev_id!r} public.asset_id disagrees with {GRIDION_ASSET_ID!r}")
    if asset is not None and asset != GRIDION_ASSET_ID:
        raise _fail("DeviceMismatch", f"GridION device {dev_id!r} public.asset disagrees with {GRIDION_ASSET_ID!r}")

    if "mode" in pub and pub["mode"] != GRIDION_SIMULATION_MODE:
        raise _fail(
            "InvalidSnapshot",
            f"GridION device {dev_id!r} mode must be {GRIDION_SIMULATION_MODE!r}",
        )
    if pub.get("state") != GRIDION_MONITOR_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"GridION device {dev_id!r} state must be {GRIDION_MONITOR_STATE!r}",
        )
    if "attached" in pub and pub["attached"] is not True:
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must remain attached=true")
    if "world_id" in pub and pub["world_id"] is not None:
        pub_wid = _require_str(pub["world_id"], field=f"devices.{dev_id}.public.world_id", error_id="InvalidSnapshot")
        if world_id is not None and pub_wid != world_id:
            raise _fail("SessionIdentityMismatch", f"GridION device {dev_id!r} world_id disagrees with snapshot world_id")
    if "time_s" in pub and (type(pub["time_s"]) not in (int, float) or not isfinite(pub["time_s"])):
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} public.time_s must be finite")
    if "slot_count" in pub and (type(pub["slot_count"]) is not int or pub["slot_count"] != GRIDION_SLOT_COUNT):
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} slot_count must be {GRIDION_SLOT_COUNT}")

    has_slot_list = raw_entry_slots is not None
    for slot_list_key in ("slots", "slot_names"):
        if slot_list_key in pub:
            has_slot_list = True
            val = pub[slot_list_key]
            if not isinstance(val, (list, tuple)) or list(val) != list(GRIDION_SLOT_IDS):
                raise _fail(
                    "InvalidSnapshot",
                    f"GridION device {dev_id!r} public.{slot_list_key} must equal {list(GRIDION_SLOT_IDS)!r}",
                )
    if not has_slot_list:
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must declare slots {list(GRIDION_SLOT_IDS)!r}")

    raw_slot_states = pub.get("slot_states")
    if not isinstance(raw_slot_states, Mapping) or set(raw_slot_states.keys()) != set(GRIDION_SLOT_IDS):
        raise _fail(
            "InvalidSnapshot",
            f"GridION device {dev_id!r} public.slot_states must cover exact slots {list(GRIDION_SLOT_IDS)!r}",
        )
    for sid in GRIDION_SLOT_IDS:
        if raw_slot_states[sid] != GRIDION_MONITOR_STATE:
            raise _fail(
                "InvalidSnapshot",
                f"GridION device {dev_id!r} slot {sid!r} state must be {GRIDION_MONITOR_STATE!r}",
            )

    if "confirmed_positions" in pub:
        conf = pub["confirmed_positions"]
        if not isinstance(conf, Mapping) or set(conf.keys()) != set(GRIDION_SLOT_IDS):
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} confirmed_positions must cover X1..X5")
        if any(conf[sid] is not None for sid in GRIDION_SLOT_IDS):
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} confirmed_positions must all be empty")
    if "occupied_positions" in pub:
        occ = pub["occupied_positions"]
        if not isinstance(occ, Mapping) or len(occ) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have zero occupied_positions")
    if "pending_confirmation_slots" in pub:
        pend = pub["pending_confirmation_slots"]
        if not isinstance(pend, (list, tuple)) or len(pend) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have zero pending_confirmation_slots")
    if "active_jobs" in pub:
        aj = pub["active_jobs"]
        if not isinstance(aj, Mapping) or len(aj) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have zero active_jobs")
    if "faulted_slots" in pub:
        fs = pub["faulted_slots"]
        if not isinstance(fs, (list, tuple)) or len(fs) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have zero faulted_slots")
    if "slot_faults" in pub:
        sf = pub["slot_faults"]
        if not isinstance(sf, Mapping) or len(sf) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have zero slot_faults")
    if "next_public_deadline_s" in pub and pub["next_public_deadline_s"] is not None:
        raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} must have next_public_deadline_s=None")
    if "public_meta" in pub:
        pm = pub["public_meta"]
        if not isinstance(pm, Mapping) or len(pm) != 0:
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} public_meta must be empty")
    if "accepted_formats" in pub:
        acc_pub = pub["accepted_formats"]
        if not isinstance(acc_pub, (list, tuple)) or list(acc_pub) not in ([], [GRIDION_EMPTY_FIXTURE_FORMAT_NAME]):
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} public.accepted_formats is unsupported")
    for text_field in ("label", "display_name"):
        if text_field in pub and (type(pub[text_field]) is not str or not pub[text_field].strip()):
            raise _fail("InvalidSnapshot", f"GridION device {dev_id!r} public.{text_field} must be a non-empty string")


def _validate_single_gridion_world_slots(dev_id: str, raw_slots_by_device: Any) -> None:
    if not isinstance(raw_slots_by_device, Mapping) or dev_id not in raw_slots_by_device:
        raise _fail("InvalidSnapshot", f"Public world snapshot missing GridION slot group {dev_id!r}")
    dev_slots = raw_slots_by_device[dev_id]
    if not isinstance(dev_slots, Mapping) or set(dev_slots.keys()) != set(GRIDION_SLOT_IDS):
        raise _fail(
            "InvalidSnapshot",
            f"Public world snapshot slots[{dev_id!r}] must contain exact slots {list(GRIDION_SLOT_IDS)!r}",
        )
    for sid in GRIDION_SLOT_IDS:
        entry = dev_slots[sid]
        if not isinstance(entry, Mapping):
            raise _fail("InvalidSnapshot", f"GridION slot {dev_id}.{sid} status must be a mapping")
        scan_gridion_forbidden_device_keys(entry, f"world_inspect.slots[{dev_id!r}][{sid!r}]", include_domain_keys=True)
        extra = sorted(set(entry.keys()) - _GRIDION_WORLD_SLOT_ALLOWED_KEYS)
        if extra:
            raise _fail("ForbiddenSnapshotKey", f"GridION slot {dev_id}.{sid} contains unsupported key(s): {extra}")
        if "slot" in entry:
            raw_pair = entry["slot"]
            if not isinstance(raw_pair, (list, tuple)) or list(raw_pair) != [dev_id, sid]:
                raise _fail("InvalidSnapshot", f"GridION slot {dev_id}.{sid} slot pair disagrees with key")
        if "occupant" not in entry or entry["occupant"] is not None:
            raise _fail("InvalidSnapshot", f"Read-only GridION slot {dev_id}.{sid} must remain empty (occupant=None)")
        if "available" in entry and entry["available"] is not True:
            raise _fail("InvalidSnapshot", f"Read-only GridION slot {dev_id}.{sid} must remain available=True")
        if "blocked" in entry and entry["blocked"] is not False:
            raise _fail("InvalidSnapshot", f"Read-only GridION slot {dev_id}.{sid} cannot be blocked")
        if "block_reason" in entry and entry["block_reason"] is not None:
            raise _fail("InvalidSnapshot", f"Read-only GridION slot {dev_id}.{sid} cannot declare block_reason")
        for lock_key in _GRIDION_NON_CONFIRMED_LOCK_KEYS:
            if lock_key in entry and entry[lock_key] is not None:
                raise _fail(
                    "InvalidSnapshot",
                    f"Read-only GridION slot {dev_id}.{sid} cannot hold non-confirmed transfer/uncertainty lock {lock_key!r}",
                )


def _validate_no_carriers_or_jobs_on_gridion(gridion_ids: set[str], world_inspect: Mapping[str, Any]) -> None:
    raw_carriers = world_inspect.get("carriers")
    if isinstance(raw_carriers, Mapping):
        for cid, centry in sorted(raw_carriers.items()):
            if not isinstance(centry, Mapping):
                continue
            for slot_field in ("confirmed_slot", "location"):
                loc = centry.get(slot_field)
                if isinstance(loc, (list, tuple)) and len(loc) == 2 and loc[0] in gridion_ids:
                    raise _fail(
                        "InvalidSnapshot",
                        f"Carrier {cid!r} cannot reference read-only GridION slot via {slot_field}",
                    )
            cands = centry.get("candidate_slots")
            if isinstance(cands, (list, tuple)):
                for loc in cands:
                    if isinstance(loc, (list, tuple)) and len(loc) == 2 and loc[0] in gridion_ids:
                        raise _fail(
                            "InvalidSnapshot",
                            f"Carrier {cid!r} cannot reference read-only GridION slot in candidate_slots",
                        )
    for jobs_key in ("active_jobs", "terminal_jobs"):
        raw_jobs = world_inspect.get(jobs_key)
        if raw_jobs is None:
            continue
        job_entries: list[Any] = []
        if isinstance(raw_jobs, Mapping):
            job_entries.extend(raw_jobs.values())
        elif isinstance(raw_jobs, (list, tuple)):
            job_entries.extend(raw_jobs)
        for job in job_entries:
            if not isinstance(job, Mapping):
                continue
            if job.get("device_id") in gridion_ids or job.get("device") in gridion_ids:
                raise _fail("InvalidSnapshot", f"Read-only GridION monitor cannot own jobs in {jobs_key}")
            slot_val = job.get("slot")
            if isinstance(slot_val, (list, tuple)) and len(slot_val) == 2 and slot_val[0] in gridion_ids:
                raise _fail("InvalidSnapshot", f"Read-only GridION monitor cannot own slot jobs in {jobs_key}")


def validate_gridion_public_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    gridion_empty_monitor: bool | None = None,
    expected_device_ids: Iterable[str] | None = None,
) -> list[str]:
    """Validate public GridION empty-monitor invariants on any committed ``world_inspect`` snapshot.

    Shared by in-process registration/reads, cross-process registration/reads, and stage projection.
    Returns the sorted list of validated ``gridion_mk1`` device IDs (empty when monitor is inactive).
    """
    if not isinstance(world_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot must be a mapping")

    raw_devices = world_inspect.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, Mapping):
            raise _fail("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
        scan_gridion_forbidden_device_keys(raw_devices, "world_inspect.devices", include_domain_keys=False)

    raw_pub_meta = world_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "world_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "gridion_empty_monitor" in raw_pub_meta:
        if type(raw_pub_meta["gridion_empty_monitor"]) is not bool:
            raise _fail("InvalidSnapshot", "world_inspect.public_meta.gridion_empty_monitor must be a boolean")
        inspect_enabled = raw_pub_meta["gridion_empty_monitor"]
    else:
        inspect_enabled = False

    if gridion_empty_monitor is not None:
        if inspect_enabled != bool(gridion_empty_monitor):
            raise _fail(
                "UnsupportedLayout",
                "Snapshot public_meta.gridion_empty_monitor disagrees with formal session opt-in",
            )
        effective_enabled = bool(gridion_empty_monitor)
    else:
        effective_enabled = inspect_enabled

    discovered: set[str] = set()
    if isinstance(raw_devices, Mapping):
        for raw_dev_id, entry in sorted(raw_devices.items()):
            if _entry_is_gridion(entry):
                dev_id = _require_str(raw_dev_id, field="world_inspect.devices key", error_id="InvalidSnapshot")
                discovered.add(dev_id)

    expected_set = {str(d) for d in expected_device_ids} if expected_device_ids is not None else None

    if not effective_enabled:
        if discovered:
            raise _fail(
                "UnsupportedLayout",
                f"gridion_mk1 device(s) {sorted(discovered)!r} require explicit [public].gridion_empty_monitor = true",
            )
        if expected_set:
            raise _fail(
                "UnsupportedLayout",
                "gridion_mk1 monitor devices require explicit [public].gridion_empty_monitor = true",
            )
        return []

    if expected_set is not None:
        if not expected_set:
            raise _fail("UnsupportedLayout", "gridion_empty_monitor=true requires at least one gridion_mk1 device")
        if discovered != expected_set:
            raise _fail(
                "DeviceMismatch",
                f"Snapshot gridion_mk1 devices {sorted(discovered)!r} disagree with expected {sorted(expected_set)!r}",
            )
        target_ids = sorted(expected_set)
    else:
        if not discovered:
            raise _fail("UnsupportedLayout", "gridion_empty_monitor=true requires at least one gridion_mk1 device")
        target_ids = sorted(discovered)

    assert isinstance(raw_devices, Mapping)
    raw_wid = world_inspect.get("world_id")
    world_id = raw_wid if type(raw_wid) is str and raw_wid.strip() else None

    for dev_id in target_ids:
        entry = raw_devices.get(dev_id)
        if not isinstance(entry, Mapping):
            raise _fail("DeviceMismatch", f"Public world snapshot missing GridION device entry {dev_id!r}")
        _validate_single_gridion_device_snapshot(dev_id, entry, world_id=world_id)
        _validate_single_gridion_world_slots(dev_id, world_inspect.get("slots"))

    _validate_no_carriers_or_jobs_on_gridion(set(target_ids), world_inspect)
    return target_ids


def validate_gridion_projected_scene(
    projected_scene: Mapping[str, Any],
    gridion_device_ids: Iterable[str],
) -> None:
    """Assert the projected scene contains zero GridION ports/controls and exact 5 unmapped empty slots."""
    gset = set(gridion_device_ids)
    if not gset:
        return
    readers = projected_scene.get("readers")
    devices = projected_scene.get("devices")
    if isinstance(readers, Mapping):
        for dev_id in sorted(gset):
            if dev_id in readers:
                raise _fail("InvalidSnapshot", f"Read-only GridION device {dev_id!r} cannot appear in projected readers")
    if isinstance(devices, Mapping):
        for dev_id in sorted(gset):
            if dev_id in devices:
                raise _fail("InvalidSnapshot", f"Read-only GridION device {dev_id!r} cannot expose access/lamp controls")
    ws = projected_scene.get("world_stage")
    if not isinstance(ws, Mapping):
        raise _fail("InvalidSnapshot", "Projected scene missing world_stage")
    for port_id, port in (ws.get("ports") or {}).items():
        if isinstance(port, Mapping) and (
            port.get("device") in gset
            or (isinstance(port.get("slot"), (list, tuple)) and len(port["slot"]) == 2 and port["slot"][0] in gset)
        ):
            raise _fail("UnmeasuredSlotMapping", f"Projected world_stage forbids GridION port {port_id!r}")
    for key in ("device_native_meshes", "device_mesh_state"):
        section = ws.get(key)
        if isinstance(section, Mapping):
            for dev_id in sorted(gset):
                if dev_id in section:
                    raise _fail("InvalidSnapshot", f"Projected world_stage.{key} cannot include GridION device {dev_id!r}")
    by_dev: dict[str, list[str]] = {dev_id: [] for dev_id in gset}
    for entry in ws.get("unmapped_slots") or ():
        if not isinstance(entry, Mapping):
            continue
        slot = entry.get("slot")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in gset:
            if entry.get("carrier_id") is not None:
                raise _fail("InvalidSnapshot", f"Projected unmapped GridION slot {list(slot)!r} must remain empty")
            if entry.get("reason") != "unmapped_slot":
                raise _fail("InvalidSnapshot", f"Projected unmapped GridION slot {list(slot)!r} must keep reason='unmapped_slot'")
            by_dev[slot[0]].append(str(slot[1]))
    for dev_id in sorted(gset):
        if sorted(by_dev[dev_id]) != list(GRIDION_SLOT_IDS) or len(by_dev[dev_id]) != GRIDION_SLOT_COUNT:
            raise _fail(
                "InvalidSnapshot",
                f"Projected world_stage.unmapped_slots for {dev_id!r} must contain exact empty slots X1..X5",
            )


__all__ = [
    "GRIDION_ACCEPTED_FORMATS",
    "GRIDION_ASSET_ID",
    "GRIDION_EMPTY_FIXTURE_FORMAT_NAME",
    "GRIDION_FAMILY",
    "GRIDION_FORBIDDEN_METADATA_KEYS",
    "GRIDION_HANDOFF_MODE",
    "GRIDION_INTERNAL_MESHES",
    "GRIDION_MODEL_BYTES",
    "GRIDION_MODEL_SHA256",
    "GRIDION_MODEL_URL",
    "GRIDION_MONITOR_STATE",
    "GRIDION_NATIVE_UP_AXIS",
    "GRIDION_OPS_MODEL_URL",
    "GRIDION_SIMULATION_MODE",
    "GRIDION_SLOT_COUNT",
    "GRIDION_SLOT_IDS",
    "GRIDION_TRUTH_FORBIDDEN_KEYS",
    "WorldGridIONEmptyAdapter",
    "canonical_gridion_empty_monitor_descriptor",
    "extract_gridion_device_public_metadata",
    "gridion_monitor_enabled",
    "is_gridion_model_url",
    "parse_gridion_device_metadata",
    "resolve_gridion_monitor_view",
    "scan_gridion_forbidden_device_keys",
    "slot_public_accepts",
    "validate_gridion_layout_device",
    "validate_gridion_layout_isolation",
    "validate_gridion_projected_scene",
    "validate_gridion_public_snapshot",
    "validate_gridion_session_opt_in",
]
