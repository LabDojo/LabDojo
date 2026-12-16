"""Read-only formal unified-world Session panel provider and explicit layout binder.

Connects a live host-owned ``labdojo.cli.session.Session`` running the formal
two-family empty-carrier unified backend (``[public].world = "unified"``) into the
existing ``WorldPanelSource`` / ``WorldPanelRegistry`` HTTP surface without copying
a second ``LabWorld``, without exposing host truth or hidden configuration, and
without guessing 3D coordinates for unmeasured or unmapped slots.

Design invariants:
1. Explicit opt-in only: requires BOTH a unified ``Session`` (or on-disk unified
   scenario TOML) AND an explicit panel layout with deterministic slot-to-port
   mappings and explicit finite 3D coordinates.
2. Single live world & lock safety: ``FormalWorldSessionSnapshotReader`` holds a
   direct reference to the live ``Session`` and acquires ``session.lock`` before
   reading a deep-copied committed public ``session.world.inspect()`` snapshot.
   It never clones a second ``LabWorld``, never mutates the ``Session``, and never
   calls ``truth()``, ``host_truth()``, ``evaluator_state()``, or reads
   ``_hidden_config``.
3. Fail-closed registration with sanitized refusals: validates device IDs, asset
   types, permanent internal meshes, measured adapter anchors, bench slot
   coverage, carrier format compatibility, and initial public projection before
   registering into ``WorldPanelRegistry``. Refusal text never echoes hidden
   scenario values, seeds, faults, or raw host tracebacks.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
import json
from math import cos, isfinite, sin
from pathlib import Path
from typing import TYPE_CHECKING, Any

from labdojo.cli.session import Session
from labdojo.cli.unified_world import (
    UNIFIED_WORLD_BACKEND,
    UnifiedWorldConfigError,
    resolve_world_backend,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError, panel_view
from labdojo.interfaces.world_panel_gridion import (
    GRIDION_ASSET_ID,
    GRIDION_FAMILY,
    GRIDION_FORBIDDEN_METADATA_KEYS,
    GRIDION_SLOT_IDS,
    WorldGridIONEmptyAdapter,
    canonical_gridion_empty_monitor_descriptor,
    extract_gridion_device_public_metadata,
    gridion_monitor_enabled,
    is_gridion_model_url,
    parse_gridion_device_metadata,
    resolve_gridion_monitor_view,
    scan_gridion_forbidden_device_keys,
    slot_public_accepts,
    validate_gridion_layout_device,
    validate_gridion_layout_isolation,
    validate_gridion_projected_scene,
    validate_gridion_public_snapshot,
    validate_gridion_session_opt_in,
)
from labdojo.interfaces.world_panel_hplc import (
    HPLC1260_ACCEPTED_FORMATS,
    HPLC1260_ASSET_ID,
    HPLC1260_FAMILY,
    HPLC1260_FORBIDDEN_METADATA_KEYS,
    HPLC1260_SLOT_IDS,
    HPLC1260_SLOT_ID_SET,
    VIAL_2ML_FORMAT,
    WorldHPLC1260Adapter,
    canonical_hplc_empty_custody_descriptor,
    extract_hplc_device_public_metadata,
    hplc1260_custody_enabled,
    is_hplc_model_url,
    parse_hplc_device_metadata,
    resolve_hplc_custody_view,
    scan_hplc_forbidden_device_keys,
    validate_hplc_layout_device,
    validate_hplc_layout_isolation,
    validate_hplc_projected_scene,
    validate_hplc_public_snapshot,
    validate_hplc_session_opt_in,
)
from labdojo.interfaces.world_panel_mya4 import (
    MYA4_ACCEPTED_FORMATS,
    MYA4_ASSET_ID,
    MYA4_FAMILY,
    MYA4_FORBIDDEN_METADATA_KEYS,
    MYA4_SLOT_IDS,
    MYA4_SLOT_ID_SET,
    MYA4_VESSEL_10ML_FORMAT,
    WorldMya4Adapter,
    canonical_mya4_empty_custody_descriptor,
    extract_mya4_device_public_metadata,
    is_mya4_model_url,
    mya4_custody_enabled,
    parse_mya4_device_metadata,
    resolve_mya4_custody_view,
    scan_mya4_forbidden_device_keys,
    validate_mya4_layout_device,
    validate_mya4_layout_isolation,
    validate_mya4_projected_scene,
    validate_mya4_public_snapshot,
    validate_mya4_session_opt_in,
)
from labdojo.interfaces.world_panel_routes import (
    WORLD_PANEL_FORBIDDEN_DEVICE_KEYS,
    WorldPanelRegistry,
    WorldPanelSource,
    coerce_world_panel_binding,
    project_committed_world_panel_scene,
)
from labdojo.interfaces.world_panel_shaker import (
    SHAKER_ASSET_ID,
    SHAKER_FORBIDDEN_METADATA_KEYS,
    WorldPlateShakerAdapter,
    extract_shaker_device_public_metadata,
    parse_shaker_device_metadata,
    scan_shaker_forbidden_device_keys,
    shaker_custody_enabled,
    validate_shaker_initial_inspect_device,
    validate_shaker_layout_device,
    validate_shaker_layout_slot,
    validate_shaker_session_opt_in,
)
from labdojo.interfaces.world_panel_stage import (
    WorldPanelStageBinding,
    load_panel_stage_binding_from_layout_spec,
)
from labdojo.simulator.station_catalog import all_instruments
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, WorldKBFAdapter
from labdojo.simulator.world_reader_adapter import READER_ASSET_ID, WorldAbsorbanceReaderAdapter


if TYPE_CHECKING:
    from labdojo.interfaces.world_panel_transport import RemoteFormalWorldSessionReader


_STANDALONE_BUILTIN_CONTRACTS: dict[str, dict[str, str]] = {
    "labware_sbs96_standard": {
        "model": "models/sbs96-standard.glb",
        "node": "sbs96_plate",
        "carrier_format": "microplate_96",
    },
    "labware_stability_vial": {
        "model": "models/stability-vial.glb",
        "node": "stability_vial",
        "carrier_format": "stability_vial",
    },
    "labware_vial_2ml": {
        "model": "models/vial-2ml.glb",
        "node": "vial_2ml",
        "carrier_format": "vial_2ml",
    },
}
_READER_NATIVE_MESH_NODE = "bmg_clariostarplus__microplate"
_TWO_FAMILY_ASSETS = frozenset((READER_ASSET_ID, KBF_ASSET_ID))
_TWO_FAMILY_NAMES = frozenset(("physchem", "workcell"))
_COORD_TOL_M = 1e-6
_YAW_TOL_RAD = 1e-6
_FORBIDDEN_METADATA_KEYS = WORLD_PANEL_FORBIDDEN_DEVICE_KEYS | SHAKER_FORBIDDEN_METADATA_KEYS | GRIDION_FORBIDDEN_METADATA_KEYS | HPLC1260_FORBIDDEN_METADATA_KEYS | MYA4_FORBIDDEN_METADATA_KEYS | frozenset({
    "_hidden_config",
    "evaluator_log",
    "evaluator_state",
    "hidden",
    "host_hidden_config",
    "host_input_manifest",
    "host_truth",
    "secret_token",
    "seed",
    "token",
})


def _scan_forbidden_metadata_keys(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string metadata key inside {path}")
            if key in _FORBIDDEN_METADATA_KEYS:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden non-public key {key!r} inside {path}",
                )
            _scan_forbidden_metadata_keys(nested, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _scan_forbidden_metadata_keys(item, f"{path}[{idx}]")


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


def _vectors_close(left: list[float] | tuple[float, float, float], right: list[float] | tuple[float, float, float]) -> bool:
    return all(abs(float(left[i]) - float(right[i])) <= _COORD_TOL_M for i in range(3))


def _load_layout_mapping(panel_layout: Path | str | Mapping[str, Any] | None) -> dict[str, Any]:
    if panel_layout is None:
        raise _fail(
            "MissingBinding",
            "explicit panel_layout is required for formal unified-world panel registration",
        )
    if isinstance(panel_layout, Mapping):
        if not panel_layout:
            raise _fail("MissingBinding", "explicit panel_layout mapping must not be empty")
        return deepcopy(dict(panel_layout))
    if isinstance(panel_layout, (Path, str)):
        path = Path(panel_layout)
        if not path.is_file():
            raise _fail("MissingBinding", "explicit panel layout file was not found")
        parsed: Any = None
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            parsed = None
        if not isinstance(parsed, Mapping):
            raise _fail("InvalidPortSpec", "explicit panel layout file must contain a JSON object")
        return deepcopy(dict(parsed))
    raise _fail(
        "InvalidPortSpec",
        f"panel_layout must be a Path, str, or Mapping, got {type(panel_layout).__name__}",
    )


def _extract_geometry_entries(raw_layout: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    section: Mapping[str, Any] = raw_layout
    if isinstance(raw_layout.get("projection_inputs"), Mapping):
        section = raw_layout["projection_inputs"]
    elif isinstance(raw_layout.get("projection_example"), Mapping):
        section = raw_layout["projection_example"]
    entries = section.get("slot_port_map_entries")
    if not isinstance(entries, list):
        return {}
    by_slot: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        raw_slot = entry.get("slot")
        geom = entry.get("geometry_binding")
        if isinstance(raw_slot, (list, tuple)) and len(raw_slot) == 2 and isinstance(geom, Mapping):
            slot_key = (_require_str(raw_slot[0], field="slot[0]"), _require_str(raw_slot[1], field="slot[1]"))
            by_slot[slot_key] = deepcopy(dict(geom))
    return by_slot


def load_formal_world_panel_layout(
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    device_cli_modes: Mapping[str, str | None] | None = None,
) -> tuple[WorldPanelStageBinding, dict[str, Any], dict[tuple[str, str], dict[str, Any]]]:
    """Load and validate an explicit panel layout JSON/mapping and its deterministic slot binding.

    Returns ``(binding, normalized_panel_layout, geometry_bindings_by_slot)``. Never guesses
    coordinates or device bindings when omitted.
    """
    raw = _load_layout_mapping(panel_layout)
    resolved_binding = (
        coerce_world_panel_binding(binding)
        if binding is not None
        else load_panel_stage_binding_from_layout_spec(raw)
    )
    raw_devices = raw.get("devices")
    if not isinstance(raw_devices, Mapping) or not raw_devices:
        raise _fail("InvalidPortSpec", "explicit panel layout must declare a non-empty 'devices' mapping")
    all_unmapped_only_devices = all(
        isinstance(cfg, Mapping) and cfg.get("asset") in (GRIDION_ASSET_ID, HPLC1260_ASSET_ID, MYA4_ASSET_ID)
        for cfg in raw_devices.values()
    )
    if not resolved_binding.slot_port_map and not all_unmapped_only_devices:
        raise _fail("MissingBinding", "explicit panel layout must declare at least one slot-to-port mapping")
    raw_models = raw.get("models") if isinstance(raw.get("models"), Mapping) else {}
    raw_ports = raw.get("ports") if isinstance(raw.get("ports"), Mapping) else {}
    geom_by_slot = _extract_geometry_entries(raw)

    instruments = all_instruments()
    cli_modes = dict(device_cli_modes or {})
    devices_out: dict[str, dict[str, Any]] = {}
    for raw_dev_id in sorted(raw_devices.keys()):
        dev_id = _require_str(raw_dev_id, field="layout.devices key")
        dev_cfg = raw_devices[raw_dev_id]
        if not isinstance(dev_cfg, Mapping):
            raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] must be a mapping")
        asset = _require_str(dev_cfg.get("asset"), field=f"layout.devices[{dev_id!r}].asset")
        if asset not in instruments:
            raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] references unknown asset {asset!r}")
        position_m = _require_vec3(dev_cfg.get("position_m"), field=f"layout.devices[{dev_id!r}].position_m")
        yaw_rad = 0.0 if dev_cfg.get("yaw_rad") is None else _require_num(
            dev_cfg.get("yaw_rad"), field=f"layout.devices[{dev_id!r}].yaw_rad"
        )
        inst = instruments[asset]
        if asset == GRIDION_ASSET_ID:
            if cli_modes.get(dev_id) is not None:
                raise _fail(
                    "UnsupportedLayout",
                    f"layout.devices[{dev_id!r}] ({GRIDION_ASSET_ID}) does not support cli_mode={cli_modes.get(dev_id)!r}",
                )
            view_out = resolve_gridion_monitor_view(inst.get("view"))
        elif asset == HPLC1260_ASSET_ID:
            if cli_modes.get(dev_id) is not None:
                raise _fail(
                    "UnsupportedLayout",
                    f"layout.devices[{dev_id!r}] ({HPLC1260_ASSET_ID}) does not support cli_mode={cli_modes.get(dev_id)!r}",
                )
            view_out = resolve_hplc_custody_view(inst.get("view"))
        elif asset == MYA4_ASSET_ID:
            if cli_modes.get(dev_id) is not None:
                raise _fail(
                    "UnsupportedLayout",
                    f"layout.devices[{dev_id!r}] ({MYA4_ASSET_ID}) does not support cli_mode={cli_modes.get(dev_id)!r}",
                )
            view_out = resolve_mya4_custody_view(inst.get("view"))
        else:
            view_out = panel_view(asset, inst["view"], inst.get("parameters"), cli_mode=cli_modes.get(dev_id))
        supplied_view = dev_cfg.get("view")
        if supplied_view is not None:
            if not isinstance(supplied_view, Mapping):
                raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}].view must be a mapping")
            declared_model = _normalize_model_url(supplied_view.get("model"))
            resolved_model = _normalize_model_url(view_out.get("model"))
            if not declared_model or declared_model != resolved_model:
                raise _fail(
                    "InvalidPortSpec", f"layout.devices[{dev_id!r}].view model disagrees with the catalogued device view",
                )
            if any(
                key != "model" and (key not in view_out or value != view_out[key])
                for key, value in supplied_view.items()
            ):
                raise _fail(
                    "InvalidPortSpec", f"layout.devices[{dev_id!r}].view fields disagree with the catalogued device view",
                )

        model_key = dev_cfg.get("model_key")
        if model_key is not None:
            mk = _require_str(model_key, field=f"layout.devices[{dev_id!r}].model_key")
            model_info = raw_models.get(mk)
            if isinstance(model_info, Mapping):
                declared_model = _normalize_model_url(model_info.get("path"))
                resolved_model = _normalize_model_url(view_out.get("model"))
                if declared_model and resolved_model and declared_model != resolved_model:
                    raise _fail(
                        "InvalidPortSpec",
                        f"layout.devices[{dev_id!r}] model_key {mk!r} disagrees with resolved panel view model",
                    )

        devices_out[dev_id] = {
            "asset": asset,
            "position_m": position_m,
            "yaw_rad": yaw_rad,
            "view": view_out,
        }
        if asset == SHAKER_ASSET_ID:
            validate_shaker_layout_device(dev_id, dev_cfg, devices_out[dev_id], raw_models)
        elif asset == GRIDION_ASSET_ID:
            devices_out[dev_id]["empty_monitor"] = canonical_gridion_empty_monitor_descriptor()
            validate_gridion_layout_device(
                dev_id,
                dev_cfg,
                devices_out[dev_id],
                raw_models,
                cli_mode=cli_modes.get(dev_id),
            )
        elif asset == HPLC1260_ASSET_ID:
            devices_out[dev_id]["empty_custody"] = canonical_hplc_empty_custody_descriptor()
            validate_hplc_layout_device(
                dev_id,
                dev_cfg,
                devices_out[dev_id],
                raw_models,
                cli_mode=cli_modes.get(dev_id),
            )
        elif asset == MYA4_ASSET_ID:
            devices_out[dev_id]["empty_custody"] = canonical_mya4_empty_custody_descriptor()
            validate_mya4_layout_device(
                dev_id,
                dev_cfg,
                devices_out[dev_id],
                raw_models,
                cli_mode=cli_modes.get(dev_id),
            )

    gridion_device_ids = [dev_id for dev_id, d in devices_out.items() if d["asset"] == GRIDION_ASSET_ID]
    hplc_device_ids = [dev_id for dev_id, d in devices_out.items() if d["asset"] == HPLC1260_ASSET_ID]
    mya4_device_ids = [dev_id for dev_id, d in devices_out.items() if d["asset"] == MYA4_ASSET_ID]
    raw_proj_early = raw.get("projection_inputs")
    raw_carrier_assets_early = raw.get("carrier_model_assets") if isinstance(raw.get("carrier_model_assets"), Mapping) else None
    raw_carrier_asset_refs_early = (
        raw_proj_early.get("carrier_model_asset_refs")
        if isinstance(raw_proj_early, Mapping) and isinstance(raw_proj_early.get("carrier_model_asset_refs"), Mapping)
        else None
    )
    validate_gridion_layout_isolation(
        gridion_device_ids,
        slot_port_map=resolved_binding.slot_port_map,
        raw_ports=raw_ports,
        geom_by_slot=geom_by_slot,
        carrier_models=resolved_binding.carrier_models,
        raw_carrier_assets=raw_carrier_assets_early,
        raw_carrier_asset_refs=raw_carrier_asset_refs_early,
        raw_models=raw_models,
        device_internal_meshes=resolved_binding.device_internal_meshes,
    )
    validate_hplc_layout_isolation(
        hplc_device_ids,
        slot_port_map=resolved_binding.slot_port_map,
        raw_ports=raw_ports,
        geom_by_slot=geom_by_slot,
        carrier_models=resolved_binding.carrier_models,
        raw_carrier_assets=raw_carrier_assets_early,
        raw_carrier_asset_refs=raw_carrier_asset_refs_early,
        raw_models=raw_models,
        device_internal_meshes=resolved_binding.device_internal_meshes,
    )
    validate_mya4_layout_isolation(
        mya4_device_ids,
        slot_port_map=resolved_binding.slot_port_map,
        raw_ports=raw_ports,
        geom_by_slot=geom_by_slot,
        carrier_models=resolved_binding.carrier_models,
        raw_carrier_assets=raw_carrier_assets_early,
        raw_carrier_asset_refs=raw_carrier_asset_refs_early,
        raw_models=raw_models,
        device_internal_meshes=resolved_binding.device_internal_meshes,
    )

    # Build explicit panel ports strictly from declared geometry_binding and/or layout.ports (never guessed).
    ports_out: dict[str, dict[str, Any]] = {}
    for slot_key, spec in sorted(resolved_binding.slot_port_map.items(), key=lambda item: item[1].port_id):
        port_id = spec.port_id
        geom = geom_by_slot.get(slot_key)
        raw_port = raw_ports.get(port_id)
        if raw_port is not None and not isinstance(raw_port, Mapping):
            raise _fail("InvalidPortSpec", f"layout.ports[{port_id!r}] must be a mapping")

        geom_pos: list[float] | None = None
        geom_yaw: float | None = None
        if geom is not None:
            rel_yaw = 0.0 if geom.get("carrier_relative_yaw_rad") is None else _require_num(
                geom.get("carrier_relative_yaw_rad"), field=f"{port_id}.carrier_relative_yaw_rad"
            )
            bound_dev = geom.get("bound_to_device")
            if bound_dev is not None:
                bdev = _require_str(bound_dev, field=f"{port_id}.bound_to_device")
                if bdev not in devices_out:
                    raise _fail("InvalidPortTransform", f"port {port_id!r} references unknown device {bdev!r}")
                if spec.device is not None and bdev != spec.device:
                    raise _fail("InvalidPortTransform", f"port {port_id!r} bound_to_device disagrees with port_spec.device")
                local_raw = geom.get("device_local_yup_m")
                if local_raw is None:
                    local_raw = geom.get("device_local_open_yup_m")
                local_yup = _require_vec3(local_raw, field=f"{port_id}.device_local_yup_m")
                dev = devices_out[bdev]
                geom_pos = _apply_device_world_pose_once(local_yup, dev["position_m"], dev["yaw_rad"])
                declared_world = geom.get("world_yup_m")
                if declared_world is None:
                    declared_world = geom.get("world_open_yup_m")
                if declared_world is not None:
                    expected_vec = _require_vec3(declared_world, field=f"{port_id}.world_yup_m")
                    if not _vectors_close(geom_pos, expected_vec):
                        raise _fail(
                            "InvalidPortTransform",
                            f"port {port_id!r} world coordinate disagrees with single device-pose transform",
                        )
                geom_yaw = dev["yaw_rad"] + rel_yaw
            else:
                geom_pos = _require_vec3(geom.get("world_yup_m"), field=f"{port_id}.world_yup_m")
                geom_yaw = rel_yaw

        explicit_pos: list[float] | None = None
        explicit_yaw: float | None = None
        if raw_port is not None:
            if "native" in raw_port and (
                type(raw_port["native"]) is not bool or raw_port["native"] != bool(spec.native_mesh)
            ):
                raise _fail(
                    "InvalidPortSpec",
                    f"layout.ports[{port_id!r}].native disagrees with slot_port_map native_mesh",
                )
            if "device" in raw_port and raw_port["device"] != spec.device:
                raise _fail(
                    "InvalidPortSpec",
                    f"layout.ports[{port_id!r}].device disagrees with slot_port_map device",
                )
            if "position_m" in raw_port:
                explicit_pos = _require_vec3(raw_port.get("position_m"), field=f"layout.ports[{port_id!r}].position_m")
            if raw_port.get("yaw_rad") is not None:
                explicit_yaw = _require_num(raw_port.get("yaw_rad"), field=f"layout.ports[{port_id!r}].yaw_rad")

        if geom_pos is not None and explicit_pos is not None:
            if not _vectors_close(geom_pos, explicit_pos):
                raise _fail(
                    "InvalidPortTransform",
                    f"port {port_id!r} geometry_binding disagrees with layout.ports[{port_id!r}].position_m",
                )
            port_pos = geom_pos
        elif geom_pos is not None:
            port_pos = geom_pos
        elif explicit_pos is not None:
            port_pos = explicit_pos
        else:
            raise _fail(
                "InvalidPortTransform",
                f"mapped port {port_id!r} lacks explicit 3D position_m or geometry_binding coordinates",
            )

        if geom_yaw is not None and explicit_yaw is not None and abs(geom_yaw - explicit_yaw) > _YAW_TOL_RAD:
            raise _fail(
                "InvalidPortTransform",
                f"port {port_id!r} geometry_binding yaw disagrees with layout.ports[{port_id!r}].yaw_rad",
            )
        port_yaw = geom_yaw if geom_yaw is not None else (explicit_yaw if explicit_yaw is not None else 0.0)
        port_entry: dict[str, Any] = {
            "device": spec.device,
            "slot_kind": spec.slot_kind,
            "native": bool(spec.native_mesh),
            "position_m": port_pos,
            "yaw_rad": port_yaw,
        }
        if raw_port is not None and isinstance(raw_port.get("fixture"), str) and raw_port["fixture"].strip():
            port_entry["fixture"] = raw_port["fixture"].strip()
        elif spec.device is None and spec.slot_kind == "bench":
            port_entry["fixture"] = "none"
        if raw_port is not None and isinstance(raw_port.get("label"), str) and raw_port["label"].strip():
            port_entry["label"] = raw_port["label"].strip()
        if spec.device_mesh_node is not None:
            port_entry["device_mesh_node"] = spec.device_mesh_node
        if spec.device_mesh_field is not None:
            port_entry["device_mesh_field"] = spec.device_mesh_field
        ports_out[port_id] = port_entry

    # A shaker session uses an independent stage plate, separate from every native fixture.
    has_shaker = any(device["asset"] == SHAKER_ASSET_ID for device in devices_out.values())
    native_mesh_refs = {
        (spec.device, spec.device_mesh_node)
        for spec in resolved_binding.slot_port_map.values()
        if spec.native_mesh
    }
    # Validate builtin standalone carrier_models, carrier_model_assets, and projection_inputs refs.
    for fmt, ref in sorted(resolved_binding.carrier_models.items()):
        dev = ref["device"]
        node = ref["node"]
        builtin = _STANDALONE_BUILTIN_CONTRACTS.get(dev)
        stage_device = devices_out.get(dev)
        if (gridion_device_ids or hplc_device_ids or mya4_device_ids) and (stage_device is not None or (dev, node) in native_mesh_refs):
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] must use an independent standalone asset")
        if has_shaker and stage_device is not None and (
            stage_device["asset"] == SHAKER_ASSET_ID or fmt == "microplate_96" or (dev, node) in native_mesh_refs
        ):
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] must use an independent standalone asset")
        if builtin is None and stage_device is None:
            raise _fail("UnmappedCarrierFormat", f"carrier_models[{fmt!r}] has no registered panel asset")
        if builtin is not None:
            if builtin["carrier_format"] != fmt:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"carrier_models[{fmt!r}] binds mismatched standalone asset {dev!r}",
                )
            if builtin["node"] != node:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_models[{fmt!r}] references mismatched root node {node!r} for {dev!r}",
                )

    raw_asset_map = raw.get("carrier_model_assets")
    if isinstance(raw_asset_map, Mapping):
        for dev, entry in sorted(raw_asset_map.items()):
            if isinstance(entry, Mapping) and is_gridion_model_url(entry.get("model")):
                raise _fail("InvalidPortSpec", f"carrier_model_assets[{dev!r}] cannot bind GridION chassis GLB")
            if isinstance(entry, Mapping) and is_hplc_model_url(entry.get("model")):
                raise _fail("InvalidPortSpec", f"carrier_model_assets[{dev!r}] cannot bind agilent_hplc1260 chassis GLB")
            if isinstance(entry, Mapping) and is_mya4_model_url(entry.get("model")):
                raise _fail("InvalidPortSpec", f"carrier_model_assets[{dev!r}] cannot bind radleys_mya4 GLB")
            builtin = _STANDALONE_BUILTIN_CONTRACTS.get(str(dev))
            if builtin is None or not isinstance(entry, Mapping):
                continue
            declared_model = _normalize_model_url(entry.get("model"))
            if declared_model and declared_model != builtin["model"]:
                raise _fail("InvalidPortSpec", f"carrier_model_assets[{dev!r}] model disagrees with builtin asset")
            declared_node = entry.get("node")
            if isinstance(declared_node, str) and declared_node.strip() and declared_node.strip() != builtin["node"]:
                raise _fail("InvalidPortSpec", f"carrier_model_assets[{dev!r}] node disagrees with builtin asset")
            declared_fmt = entry.get("carrier_format")
            if isinstance(declared_fmt, str) and declared_fmt.strip() and declared_fmt.strip() != builtin["carrier_format"]:
                raise _fail("IncompatibleCarrierFormat", f"carrier_model_assets[{dev!r}] format disagrees with builtin asset")

    raw_proj = raw.get("projection_inputs")
    raw_asset_refs = raw_proj.get("carrier_model_asset_refs") if isinstance(raw_proj, Mapping) else None
    if isinstance(raw_asset_refs, Mapping):
        for dev, entry in sorted(raw_asset_refs.items()):
            if isinstance(entry, Mapping):
                mkey_check = entry.get("model_key")
                minfo_check = raw_models.get(mkey_check) if isinstance(mkey_check, str) else None
                if isinstance(minfo_check, Mapping) and is_gridion_model_url(minfo_check.get("path")):
                    raise _fail("InvalidPortSpec", f"carrier_model_asset_refs[{dev!r}] cannot bind GridION chassis GLB")
                if isinstance(minfo_check, Mapping) and is_hplc_model_url(minfo_check.get("path")):
                    raise _fail("InvalidPortSpec", f"carrier_model_asset_refs[{dev!r}] cannot bind agilent_hplc1260 chassis GLB")
                if isinstance(minfo_check, Mapping) and is_mya4_model_url(minfo_check.get("path")):
                    raise _fail("InvalidPortSpec", f"carrier_model_asset_refs[{dev!r}] cannot bind radleys_mya4 GLB")
            builtin = _STANDALONE_BUILTIN_CONTRACTS.get(str(dev))
            if builtin is None or not isinstance(entry, Mapping):
                continue
            declared_node = entry.get("node")
            if isinstance(declared_node, str) and declared_node.strip() and declared_node.strip() != builtin["node"]:
                raise _fail("InvalidPortSpec", f"carrier_model_asset_refs[{dev!r}] node disagrees with builtin asset")
            mkey = entry.get("model_key")
            model_info = raw_models.get(mkey) if isinstance(mkey, str) else None
            if isinstance(model_info, Mapping):
                declared_model = _normalize_model_url(model_info.get("path"))
                if declared_model and declared_model != builtin["model"]:
                    raise _fail("InvalidPortSpec", f"carrier_model_asset_refs[{dev!r}] model disagrees with builtin asset")
                declared_fmt = model_info.get("carrier_format")
                if isinstance(declared_fmt, str) and declared_fmt.strip() and declared_fmt.strip() != builtin["carrier_format"]:
                    raise _fail("IncompatibleCarrierFormat", f"carrier_model_asset_refs[{dev!r}] format disagrees with builtin asset")

    layout_id = resolved_binding.layout_id
    if layout_id is None:
        raw_id = raw.get("id") or raw.get("layout_id")
        if raw_id is not None:
            layout_id = _require_str(raw_id, field="layout.id")
        else:
            raise _fail("InvalidPortSpec", "explicit panel layout must declare 'id' or 'layout_id'")

    layout_out: dict[str, Any] = {
        "id": layout_id,
        "devices": devices_out,
        "ports": ports_out,
        "carrier_models": deepcopy(resolved_binding.carrier_models),
        "device_internal_meshes": {dev: list(nodes) for dev, nodes in sorted(resolved_binding.device_internal_meshes.items())},
    }
    return resolved_binding, layout_out, geom_by_slot


class FormalWorldSessionSnapshotReader:
    """Thread-safe read-only snapshot reader bound to ONE live formal unified ``Session``.

    Acquires ``session.lock`` on every read and returns a deep copy of
    ``session.world.inspect()``. Never duplicates ``LabWorld``, never mutates the
    session, and never touches ``truth()``, ``host_truth()``, ``evaluator_state()``,
    or ``_hidden_config``.
    """

    def __init__(
        self,
        session: Session,
        *,
        binding: WorldPanelStageBinding | None = None,
        require_non_mya4_carrier_model: bool = False,
    ) -> None:
        if getattr(session, "world_backend", None) != UNIFIED_WORLD_BACKEND:
            raise _fail("WrongWorldBackend", "Formal world panel provider requires a unified Session")
        if getattr(session, "unified_session", None) is None or getattr(session, "world", None) is None:
            raise _fail("WrongWorldBackend", "Unified Session is missing an initialized LabWorld")
        if getattr(session, "lock", None) is None:
            raise _fail("InvalidSnapshot", "Unified Session is missing a session lock")
        self._session = session
        self._binding = binding
        self._require_non_mya4_carrier_model = bool(require_non_mya4_carrier_model)

    @property
    def session(self) -> Session:
        return self._session

    def inspect(self) -> dict[str, Any]:
        with self._session.lock:
            if getattr(self._session, "world_backend", None) != UNIFIED_WORLD_BACKEND:
                raise _fail("WrongWorldBackend", "Session is not running the unified world backend")
            world = getattr(self._session, "world", None)
            inspect_fn = getattr(world, "inspect", None)
            if world is None or not callable(inspect_fn):
                raise _fail("MissingSnapshot", "Unified Session has no inspectable LabWorld")
            us = getattr(self._session, "unified_session", None)
            gridion_opt_in = gridion_monitor_enabled(us)
            expected_gridion = sorted(
                dev_id
                for dev_id, adapter in getattr(us, "adapters", {}).items()
                if isinstance(adapter, WorldGridIONEmptyAdapter)
            )
            hplc_opt_in = hplc1260_custody_enabled(us)
            expected_hplc = sorted(
                dev_id
                for dev_id, adapter in getattr(us, "adapters", {}).items()
                if isinstance(adapter, WorldHPLC1260Adapter)
            )
            mya4_opt_in = mya4_custody_enabled(us)
            expected_mya4 = sorted(
                dev_id
                for dev_id, adapter in getattr(us, "adapters", {}).items()
                if isinstance(adapter, WorldMya4Adapter)
            )
            snap = deepcopy(inspect_fn())
            scan_shaker_forbidden_device_keys(snap.get("devices"), "world_inspect.devices")
            validate_gridion_public_snapshot(
                snap,
                gridion_empty_monitor=gridion_opt_in,
                expected_device_ids=expected_gridion,
            )
            validate_hplc_public_snapshot(
                snap,
                hplc1260_empty_custody=hplc_opt_in,
                expected_device_ids=expected_hplc,
            )
            validate_mya4_public_snapshot(
                snap,
                mya4_empty_custody=mya4_opt_in,
                expected_device_ids=expected_mya4,
                binding=self._binding,
                require_non_mya4_carrier_model=self._require_non_mya4_carrier_model,
            )
            return snap

    def session_identity(self) -> dict[str, Any]:
        with self._session.lock:
            if getattr(self._session, "world_backend", None) != UNIFIED_WORLD_BACKEND:
                raise _fail("WrongWorldBackend", "Session is not running the unified world backend")
            us = getattr(self._session, "unified_session", None)
            world = getattr(self._session, "world", None)
            if us is None or world is None:
                raise _fail("WrongWorldBackend", "Unified Session is missing an initialized LabWorld")
            snap = self.inspect()
            return {
                "session_id": _require_str(getattr(self._session, "session_id", None), field="session_id", error_id="InvalidSnapshot"),
                "world_id": _require_str(snap.get("world_id"), field="world_id", error_id="InvalidSnapshot"),
                "layout_id": _require_str(getattr(us, "layout_id", None), field="layout_id", error_id="InvalidSnapshot"),
                "task_id": _require_str(getattr(self._session, "task", None), field="task_id", error_id="InvalidSnapshot"),
                "task_version": int(getattr(self._session, "task_version", 0)),
                "world_backend": UNIFIED_WORLD_BACKEND,
                "transport": "in_process",
            }


class _ValidatedRemoteSnapshotReader:
    """Check every live remote snapshot using the formal panel's public-device rules."""

    def __init__(
        self,
        reader: RemoteFormalWorldSessionReader,
        *,
        gridion_empty_monitor: bool = False,
        expected_gridion_devices: Iterable[str] = (),
        hplc1260_empty_custody: bool = False,
        expected_hplc_devices: Iterable[str] = (),
        mya4_empty_custody: bool = False,
        expected_mya4_devices: Iterable[str] = (),
        binding: WorldPanelStageBinding | None = None,
        require_non_mya4_carrier_model: bool = False,
    ) -> None:
        self._reader = reader
        self._gridion_empty_monitor = bool(gridion_empty_monitor)
        self._expected_gridion_devices = tuple(sorted(expected_gridion_devices))
        self._hplc1260_empty_custody = bool(hplc1260_empty_custody)
        self._expected_hplc_devices = tuple(sorted(expected_hplc_devices))
        self._mya4_empty_custody = bool(mya4_empty_custody)
        self._expected_mya4_devices = tuple(sorted(expected_mya4_devices))
        self._binding = binding
        self._require_non_mya4_carrier_model = bool(require_non_mya4_carrier_model)

    def inspect(self) -> dict[str, Any]:
        snapshot = self._reader.inspect()
        scan_shaker_forbidden_device_keys(snapshot.get("devices"), "world_inspect.devices")
        validate_gridion_public_snapshot(
            snapshot,
            gridion_empty_monitor=self._gridion_empty_monitor,
            expected_device_ids=self._expected_gridion_devices,
        )
        validate_hplc_public_snapshot(
            snapshot,
            hplc1260_empty_custody=self._hplc1260_empty_custody,
            expected_device_ids=self._expected_hplc_devices,
        )
        validate_mya4_public_snapshot(
            snapshot,
            mya4_empty_custody=self._mya4_empty_custody,
            expected_device_ids=self._expected_mya4_devices,
            binding=self._binding,
            require_non_mya4_carrier_model=self._require_non_mya4_carrier_model,
        )
        return snapshot

    def session_identity(self) -> dict[str, Any]:
        return self._reader.session_identity()


def extract_formal_session_public_metadata(session: Session) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ONLY public non-secret metadata and an initial committed snapshot under ``session.lock``.

    Reuses ``FormalWorldSessionSnapshotReader`` and never calls ``truth()``, ``host_truth()``,
    ``evaluator_state()``, or reads hidden scenario configuration.
    """
    if getattr(session, "world_backend", None) != UNIFIED_WORLD_BACKEND:
        raise _fail("WrongWorldBackend", "Formal world panel registration requires a unified Session")
    if getattr(session, "unified_session", None) is None or getattr(session, "world", None) is None:
        raise _fail("WrongWorldBackend", "Unified Session is missing an initialized LabWorld")
    if getattr(session, "lock", None) is None:
        raise _fail("InvalidSnapshot", "Unified Session is missing a session lock")

    reader = FormalWorldSessionSnapshotReader(session)
    with session.lock:
        us = session.unified_session
        world = session.world
        adapters = us.adapters
        capabilities = us.device_capabilities
        initial_inspect = reader.inspect()

        session_id = _require_str(getattr(session, "session_id", None), field="session_id", error_id="InvalidSnapshot")
        world_id = _require_str(initial_inspect.get("world_id"), field="world_id", error_id="InvalidSnapshot")
        task_id = _require_str(getattr(session, "task", None), field="task_id", error_id="InvalidSnapshot")
        raw_task_version = getattr(session, "task_version", None)
        if type(raw_task_version) is not int or raw_task_version < 1:
            raise _fail("InvalidSnapshot", "Unified Session task_version must be a positive integer")
        layout_id = _require_str(getattr(us, "layout_id", None), field="layout_id", error_id="InvalidSnapshot")

        shaker_opt_in = shaker_custody_enabled(us)
        gridion_opt_in = gridion_monitor_enabled(us)
        hplc_opt_in = hplc1260_custody_enabled(us)
        mya4_opt_in = mya4_custody_enabled(us)
        devices_meta: dict[str, dict[str, Any]] = {}
        for dev_id in sorted(capabilities.keys()):
            cap = capabilities[dev_id]
            adapter = adapters.get(dev_id)
            if isinstance(adapter, WorldPlateShakerAdapter):
                devices_meta[dev_id] = extract_shaker_device_public_metadata(
                    dev_id,
                    cap,
                    adapter,
                    shaker_empty_custody=shaker_opt_in,
                )
                continue
            if isinstance(adapter, WorldGridIONEmptyAdapter):
                devices_meta[dev_id] = extract_gridion_device_public_metadata(
                    dev_id,
                    cap,
                    adapter,
                    gridion_empty_monitor=gridion_opt_in,
                )
                continue
            if isinstance(adapter, WorldHPLC1260Adapter):
                devices_meta[dev_id] = extract_hplc_device_public_metadata(
                    dev_id,
                    cap,
                    adapter,
                    hplc1260_empty_custody=hplc_opt_in,
                )
                continue
            if isinstance(adapter, WorldMya4Adapter):
                devices_meta[dev_id] = extract_mya4_device_public_metadata(
                    dev_id,
                    cap,
                    adapter,
                    mya4_empty_custody=mya4_opt_in,
                )
                continue
            if isinstance(adapter, WorldAbsorbanceReaderAdapter):
                adapter_kind = READER_ASSET_ID
                measured_slots = [list(adapter.slot_key)]
                measured_stage_anchors: list[dict[str, Any]] = []
            elif isinstance(adapter, WorldKBFAdapter):
                adapter_kind = KBF_ASSET_ID
                anchor_keys = sorted(adapter.panel_stage_anchor_map().keys())
                measured_slots = [list(slot_key) for slot_key in anchor_keys]
                measured_stage_anchors = [
                    {
                        "slot": list(slot_key),
                        "local_yup_m": [float(v) for v in adapter.stage_anchor.static_display_position_panel_m],
                    }
                    for slot_key in anchor_keys
                ]
            else:
                raise _fail("UnsupportedLayout", f"Unsupported unified device adapter for {dev_id!r}")
            anchor = getattr(adapter, "stage_anchor", None)
            internal_meshes = list(getattr(anchor, "internal_meshes", ())) if anchor is not None else []
            devices_meta[dev_id] = {
                "asset": cap.asset,
                "official_ops": bool(cap.official_ops),
                "adapter_kind": adapter_kind,
                "internal_meshes": internal_meshes,
                "measured_slots": measured_slots,
                "measured_stage_anchors": measured_stage_anchors,
            }

        world_slots_sorted = sorted(world.slot_keys())
        device_ids = set(adapters.keys())
        slot_accepted_formats: list[dict[str, Any]] = []
        for slot_key in world_slots_sorted:
            if slot_key[0] in device_ids:
                cap = world.slot_capability(slot_key)
                accepted = slot_public_accepts(
                    slot_key[0],
                    adapters,
                    sorted(cap.accepted_formats) if cap is not None else [],
                )
            else:
                accepted = sorted(us._bench_port_accepts.get(slot_key, ()))
            slot_accepted_formats.append({"slot": [slot_key[0], slot_key[1]], "accepts": accepted})

        carrier_locations: dict[str, list[str] | None] = {}
        for cid in sorted(world.carrier_ids()):
            loc = world.carrier_location(cid)
            carrier_locations[cid] = [loc[0], loc[1]] if loc is not None else None

        metadata: dict[str, Any] = {
            "world_backend": UNIFIED_WORLD_BACKEND,
            "session_id": session_id,
            "world_id": world_id,
            "task_id": task_id,
            "task_version": raw_task_version,
            "layout_id": layout_id,
            "shaker_empty_custody": shaker_opt_in,
            **({"gridion_empty_monitor": True} if gridion_opt_in else {}),
            **({"hplc1260_empty_custody": True} if hplc_opt_in else {}),
            **({"mya4_empty_custody": True} if mya4_opt_in else {}),
            "families": sorted(us.families),
            "devices": devices_meta,
            "world_slots": [[owner, sid] for owner, sid in world_slots_sorted],
            "slot_accepted_formats": slot_accepted_formats,
            "carrier_locations": carrier_locations,
        }
        _scan_forbidden_metadata_keys(metadata, "metadata")
        return metadata, initial_inspect


def _parse_slot_pair(raw: object, *, field: str) -> tuple[str, str]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise _fail("InvalidSnapshot", f"{field} must be a [owner, slot_id] pair")
    return (
        _require_str(raw[0], field=f"{field}[0]", error_id="InvalidSnapshot"),
        _require_str(raw[1], field=f"{field}[1]", error_id="InvalidSnapshot"),
    )


def validate_formal_metadata_panel_binding(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[WorldPanelStageBinding, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Validate an explicit panel layout strictly against public formal session metadata and initial snapshot.

    Shared single source of truth for BOTH in-process and cross-process formal unified Session registration.
    Returns ``(resolved_binding, normalized_panel_layout, initial_projected_scene, session_identity)``.
    """
    if not isinstance(metadata, Mapping) or not isinstance(initial_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Formal session metadata and initial snapshot must be mappings")
    _scan_forbidden_metadata_keys(metadata, "metadata")
    scan_shaker_forbidden_device_keys(initial_inspect.get("devices"), "initial_inspect.devices")
    scan_gridion_forbidden_device_keys(initial_inspect.get("devices"), "initial_inspect.devices")
    scan_hplc_forbidden_device_keys(initial_inspect.get("devices"), "initial_inspect.devices")
    scan_mya4_forbidden_device_keys(initial_inspect.get("devices"), "initial_inspect.devices")
    shaker_opt_in = validate_shaker_session_opt_in(metadata, initial_inspect)
    gridion_opt_in = validate_gridion_session_opt_in(metadata, initial_inspect)
    hplc_opt_in = validate_hplc_session_opt_in(metadata, initial_inspect)
    mya4_opt_in = validate_mya4_session_opt_in(metadata, initial_inspect)
    if not shaker_opt_in and isinstance(initial_inspect.get("devices"), Mapping):
        for raw_dev_id, dev_entry in sorted(initial_inspect["devices"].items()):
            if isinstance(dev_entry, Mapping):
                pub = dev_entry.get("public") if isinstance(dev_entry.get("public"), Mapping) else dev_entry
                if pub.get("asset") == SHAKER_ASSET_ID:
                    raise _fail(
                        "UnsupportedLayout",
                        f"plate_shaker device {raw_dev_id!r} requires explicit [public].shaker_empty_custody = true",
                    )
    if not gridion_opt_in and isinstance(initial_inspect.get("devices"), Mapping):
        for raw_dev_id, dev_entry in sorted(initial_inspect["devices"].items()):
            if isinstance(dev_entry, Mapping):
                pub = dev_entry.get("public") if isinstance(dev_entry.get("public"), Mapping) else dev_entry
                if pub.get("asset") == GRIDION_ASSET_ID or pub.get("asset_id") == GRIDION_ASSET_ID:
                    raise _fail(
                        "UnsupportedLayout",
                        f"gridion_mk1 device {raw_dev_id!r} requires explicit [public].gridion_empty_monitor = true",
                    )
    if not hplc_opt_in and isinstance(initial_inspect.get("devices"), Mapping):
        for raw_dev_id, dev_entry in sorted(initial_inspect["devices"].items()):
            if isinstance(dev_entry, Mapping):
                pub = dev_entry.get("public") if isinstance(dev_entry.get("public"), Mapping) else dev_entry
                if pub.get("asset") == HPLC1260_ASSET_ID or pub.get("asset_id") == HPLC1260_ASSET_ID:
                    raise _fail(
                        "UnsupportedLayout",
                        f"agilent_hplc1260 device {raw_dev_id!r} requires explicit [public].hplc1260_empty_custody = true",
                    )
    if not mya4_opt_in and isinstance(initial_inspect.get("devices"), Mapping):
        for raw_dev_id, dev_entry in sorted(initial_inspect["devices"].items()):
            if isinstance(dev_entry, Mapping):
                pub = dev_entry.get("public") if isinstance(dev_entry.get("public"), Mapping) else dev_entry
                if pub.get("asset") == MYA4_ASSET_ID or pub.get("asset_id") == MYA4_ASSET_ID:
                    raise _fail(
                        "UnsupportedLayout",
                        f"radleys_mya4 device {raw_dev_id!r} requires explicit [public].mya4_empty_custody = true",
                    )

    if metadata.get("world_backend") != UNIFIED_WORLD_BACKEND:
        raise _fail("WrongWorldBackend", "Formal world panel registration requires a unified Session")

    session_id = _require_str(metadata.get("session_id"), field="session_id", error_id="InvalidSnapshot")
    world_id = _require_str(metadata.get("world_id"), field="world_id", error_id="InvalidSnapshot")
    inspect_world_id = _require_str(initial_inspect.get("world_id"), field="initial_inspect.world_id", error_id="InvalidSnapshot")
    if inspect_world_id != world_id:
        raise _fail("SessionIdentityMismatch", "Session metadata world_id disagrees with initial public snapshot")
    task_id = _require_str(metadata.get("task_id"), field="task_id", error_id="InvalidSnapshot")
    task_version = metadata.get("task_version")
    if type(task_version) is not int or task_version < 1:
        raise _fail("InvalidSnapshot", "Session metadata task_version must be a positive integer")
    layout_id = _require_str(metadata.get("layout_id"), field="layout_id", error_id="InvalidSnapshot")

    raw_families = metadata.get("families")
    if not isinstance(raw_families, (list, tuple)) or not raw_families:
        raise _fail("InvalidSnapshot", "Session metadata must include non-empty families")
    families = {_require_str(item, field="families[]", error_id="InvalidSnapshot") for item in raw_families}

    raw_devices = metadata.get("devices")
    if not isinstance(raw_devices, Mapping) or not raw_devices:
        raise _fail("InvalidSnapshot", "Session metadata must include non-empty devices")

    session_devices: dict[str, str] = {}
    device_cli_modes: dict[str, str | None] = {}
    device_adapter_kinds: dict[str, str] = {}
    device_internal_meshes: dict[str, tuple[str, ...]] = {}
    measured_device_slots: set[tuple[str, str]] = set()
    kbf_measured_anchors: dict[tuple[str, str], list[float]] = {}
    shaker_measured_anchors: dict[tuple[str, str], dict[str, Any]] = {}
    gridion_devices: set[str] = set()
    hplc_devices: set[str] = set()
    mya4_devices: set[str] = set()

    for dev_id, raw_dev in sorted(raw_devices.items()):
        dev_name = _require_str(dev_id, field="devices key", error_id="InvalidSnapshot")
        if not isinstance(raw_dev, Mapping):
            raise _fail("InvalidSnapshot", f"Session metadata for device {dev_name!r} must be a mapping")
        asset = _require_str(raw_dev.get("asset"), field=f"devices.{dev_name}.asset", error_id="InvalidSnapshot")
        official_ops = raw_dev.get("official_ops")
        if type(official_ops) is not bool:
            raise _fail("InvalidSnapshot", f"devices.{dev_name}.official_ops must be a boolean")
        adapter_kind = _require_str(
            raw_dev.get("adapter_kind"),
            field=f"devices.{dev_name}.adapter_kind",
            error_id="InvalidSnapshot",
        )
        if adapter_kind not in (READER_ASSET_ID, KBF_ASSET_ID, SHAKER_ASSET_ID, GRIDION_ASSET_ID, HPLC1260_ASSET_ID, MYA4_ASSET_ID):
            raise _fail("UnsupportedLayout", f"Unsupported unified device adapter for {dev_name!r}")
        if adapter_kind != asset:
            raise _fail("InvalidSnapshot", f"devices.{dev_name}.adapter_kind disagrees with device asset")

        raw_internal = raw_dev.get("internal_meshes", [])
        if not isinstance(raw_internal, (list, tuple)):
            raise _fail("InvalidSnapshot", f"devices.{dev_name}.internal_meshes must be a list")
        internal_tuple = tuple(
            _require_str(node, field=f"devices.{dev_name}.internal_meshes[]", error_id="InvalidSnapshot")
            for node in raw_internal
        )

        if adapter_kind == GRIDION_ASSET_ID:
            parse_gridion_device_metadata(
                dev_name,
                raw_dev,
                internal_tuple,
                official_ops=official_ops,
                gridion_empty_monitor=gridion_opt_in,
            )
            gridion_devices.add(dev_name)
        elif adapter_kind == HPLC1260_ASSET_ID:
            parse_hplc_device_metadata(
                dev_name,
                raw_dev,
                internal_tuple,
                official_ops=official_ops,
                hplc1260_empty_custody=hplc_opt_in,
            )
            hplc_devices.add(dev_name)
        elif adapter_kind == MYA4_ASSET_ID:
            parse_mya4_device_metadata(
                dev_name,
                raw_dev,
                internal_tuple,
                official_ops=official_ops,
                mya4_empty_custody=mya4_opt_in,
            )
            mya4_devices.add(dev_name)
        else:
            raw_measured = raw_dev.get("measured_slots")
            if not isinstance(raw_measured, (list, tuple)) or not raw_measured:
                raise _fail("InvalidSnapshot", f"devices.{dev_name}.measured_slots must be a non-empty list")
            dev_measured_slots: set[tuple[str, str]] = set()
            for entry in raw_measured:
                sk = _parse_slot_pair(entry, field=f"devices.{dev_name}.measured_slots[]")
                if sk[0] != dev_name:
                    raise _fail("InvalidSnapshot", f"Measured slot {list(sk)!r} does not belong to device {dev_name!r}")
                dev_measured_slots.add(sk)
                measured_device_slots.add(sk)

            if adapter_kind == KBF_ASSET_ID:
                raw_anchors = raw_dev.get("measured_stage_anchors")
                if not isinstance(raw_anchors, (list, tuple)) or not raw_anchors:
                    raise _fail("InvalidSnapshot", f"KBF device {dev_name!r} metadata missing measured_stage_anchors")
                for anchor_entry in raw_anchors:
                    if not isinstance(anchor_entry, Mapping):
                        raise _fail("InvalidSnapshot", f"KBF device {dev_name!r} measured anchor entry must be a mapping")
                    sk = _parse_slot_pair(anchor_entry.get("slot"), field=f"devices.{dev_name}.measured_stage_anchors.slot")
                    if sk not in dev_measured_slots:
                        raise _fail("InvalidSnapshot", f"KBF anchor slot {list(sk)!r} is not in measured_slots")
                    kbf_measured_anchors[sk] = _require_vec3(
                        anchor_entry.get("local_yup_m"),
                        field=f"devices.{dev_name}.measured_stage_anchors.local_yup_m",
                    )
                if set(kbf_measured_anchors.keys()) & dev_measured_slots != dev_measured_slots:
                    raise _fail("InvalidSnapshot", f"KBF device {dev_name!r} measured_stage_anchors incomplete")
            elif adapter_kind == SHAKER_ASSET_ID:
                shaker_measured_anchors.update(
                    parse_shaker_device_metadata(
                        dev_name,
                        raw_dev,
                        dev_measured_slots,
                        internal_tuple,
                        official_ops=official_ops,
                        shaker_empty_custody=shaker_opt_in,
                    )
                )
                validate_shaker_initial_inspect_device(dev_name, initial_inspect)

        session_devices[dev_name] = asset
        device_cli_modes[dev_name] = "official_ops" if official_ops else None
        device_adapter_kinds[dev_name] = adapter_kind
        device_internal_meshes[dev_name] = internal_tuple

    shaker_present = SHAKER_ASSET_ID in session_devices.values()
    if shaker_opt_in and not shaker_present:
        raise _fail(
            "UnsupportedLayout",
            "shaker_empty_custody=true requires at least one hosted plate_shaker device",
        )
    if not shaker_opt_in and shaker_present:
        raise _fail(
            "UnsupportedLayout",
            "plate_shaker device requires explicit [public].shaker_empty_custody = true",
        )

    gridion_present = GRIDION_ASSET_ID in session_devices.values()
    if gridion_opt_in and not gridion_present:
        raise _fail(
            "UnsupportedLayout",
            "gridion_empty_monitor=true requires at least one hosted gridion_mk1 device",
        )
    if not gridion_opt_in and gridion_present:
        raise _fail(
            "UnsupportedLayout",
            "gridion_mk1 device requires explicit [public].gridion_empty_monitor = true",
        )
    validate_gridion_public_snapshot(
        initial_inspect,
        gridion_empty_monitor=gridion_opt_in,
        expected_device_ids=sorted(gridion_devices),
    )

    hplc_present = HPLC1260_ASSET_ID in session_devices.values()
    if hplc_opt_in and not hplc_present:
        raise _fail(
            "UnsupportedLayout",
            "hplc1260_empty_custody=true requires at least one hosted agilent_hplc1260 device",
        )
    if not hplc_opt_in and hplc_present:
        raise _fail(
            "UnsupportedLayout",
            "agilent_hplc1260 device requires explicit [public].hplc1260_empty_custody = true",
        )
    validate_hplc_public_snapshot(
        initial_inspect,
        hplc1260_empty_custody=hplc_opt_in,
        expected_device_ids=sorted(hplc_devices),
    )

    mya4_present = MYA4_ASSET_ID in session_devices.values()
    if mya4_opt_in and not mya4_present:
        raise _fail(
            "UnsupportedLayout",
            "mya4_empty_custody=true requires at least one hosted radleys_mya4 device",
        )
    if not mya4_opt_in and mya4_present:
        raise _fail(
            "UnsupportedLayout",
            "radleys_mya4 device requires explicit [public].mya4_empty_custody = true",
        )
    validate_mya4_public_snapshot(
        initial_inspect,
        mya4_empty_custody=mya4_opt_in,
        expected_device_ids=sorted(mya4_devices),
    )

    if require_two_family:
        expected_families = (
            _TWO_FAMILY_NAMES
            | ({GRIDION_FAMILY} if gridion_opt_in else set())
            | ({HPLC1260_FAMILY} if hplc_opt_in else set())
            | ({MYA4_FAMILY} if mya4_opt_in else set())
        )
        expected_assets = (
            _TWO_FAMILY_ASSETS
            | ({SHAKER_ASSET_ID} if shaker_opt_in else set())
            | ({GRIDION_ASSET_ID} if gridion_opt_in else set())
            | ({HPLC1260_ASSET_ID} if hplc_opt_in else set())
            | ({MYA4_ASSET_ID} if mya4_opt_in else set())
        )
        if families != expected_families or set(session_devices.values()) != expected_assets:
            detail = ", ".join(sorted(expected_assets))
            raise _fail(
                "UnsupportedLayout",
                f"Formal world panel registration requires {detail} devices",
            )

    raw_world_slots = metadata.get("world_slots")
    if not isinstance(raw_world_slots, (list, tuple)) or not raw_world_slots:
        raise _fail("InvalidSnapshot", "Session metadata must declare non-empty world_slots")
    world_slots = {_parse_slot_pair(entry, field="world_slots[]") for entry in raw_world_slots}

    raw_accepts = metadata.get("slot_accepted_formats")
    if not isinstance(raw_accepts, (list, tuple)):
        raise _fail("InvalidSnapshot", "Session metadata must declare slot_accepted_formats")
    slot_accepts_map: dict[tuple[str, str], set[str]] = {}
    for entry in raw_accepts:
        if not isinstance(entry, Mapping):
            raise _fail("InvalidSnapshot", "slot_accepted_formats entry must be a mapping")
        sk = _parse_slot_pair(entry.get("slot"), field="slot_accepted_formats.slot")
        raw_fmts = entry.get("accepts")
        if not isinstance(raw_fmts, (list, tuple)):
            raise _fail("InvalidSnapshot", "slot_accepted_formats.accepts must be a list")
        slot_accepts_map[sk] = {
            _require_str(fmt, field="slot_accepted_formats.accepts[]", error_id="InvalidSnapshot")
            for fmt in raw_fmts
        }
    if not world_slots.issubset(slot_accepts_map.keys()):
        raise _fail("InvalidSnapshot", "Session metadata slot_accepted_formats does not cover all world_slots")

    for gdev in sorted(gridion_devices):
        g_world_slots = {sk for sk in world_slots if sk[0] == gdev}
        expected_g_slots = {(gdev, sid) for sid in GRIDION_SLOT_IDS}
        if g_world_slots != expected_g_slots:
            raise _fail(
                "InvalidSnapshot",
                f"GridION device {gdev!r} world_slots must equal {[list(s) for s in sorted(expected_g_slots)]!r}",
            )
        for sk in sorted(expected_g_slots):
            if slot_accepts_map.get(sk):
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Read-only GridION slot {list(sk)!r} must expose empty accepted formats",
                )

    for hdev in sorted(hplc_devices):
        h_world_slots = {sk for sk in world_slots if sk[0] == hdev}
        expected_h_slots = {(hdev, sid) for sid in HPLC1260_SLOT_IDS}
        if h_world_slots != expected_h_slots:
            raise _fail(
                "InvalidSnapshot",
                f"HPLC device {hdev!r} world_slots must cover exact 132 tray slots '1'..'132'",
            )
        expected_h_accepts = set(HPLC1260_ACCEPTED_FORMATS)
        for sk in sorted(expected_h_slots):
            if slot_accepts_map.get(sk) != expected_h_accepts:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"HPLC slot {list(sk)!r} must accept {list(HPLC1260_ACCEPTED_FORMATS)!r}",
                )

    for mdev in sorted(mya4_devices):
        m_world_slots = {sk for sk in world_slots if sk[0] == mdev}
        expected_m_slots = {(mdev, sid) for sid in MYA4_SLOT_IDS}
        if m_world_slots != expected_m_slots:
            raise _fail(
                "InvalidSnapshot",
                f"Mya 4 device {mdev!r} world_slots must cover exact 4 zone slots '1'..'4'",
            )
        expected_m_accepts = set(MYA4_ACCEPTED_FORMATS)
        for sk in sorted(expected_m_slots):
            if slot_accepts_map.get(sk) != expected_m_accepts:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Mya 4 slot {list(sk)!r} must accept {list(MYA4_ACCEPTED_FORMATS)!r}",
                )

    raw_carrier_locs = metadata.get("carrier_locations")
    if not isinstance(raw_carrier_locs, Mapping):
        raise _fail("InvalidSnapshot", "Session metadata must declare carrier_locations mapping")
    carrier_locations: dict[str, tuple[str, str] | None] = {}
    for raw_cid, raw_loc in sorted(raw_carrier_locs.items()):
        cid = _require_str(raw_cid, field="carrier_locations key", error_id="InvalidSnapshot")
        parsed_loc = None if raw_loc is None else _parse_slot_pair(raw_loc, field=f"carrier_locations.{cid}")
        if parsed_loc is not None and parsed_loc[0] in gridion_devices:
            raise _fail(
                "InvalidSnapshot",
                f"Initial carrier {cid!r} cannot occupy read-only GridION slot {list(parsed_loc)!r}",
            )
        carrier_locations[cid] = parsed_loc

    resolved_binding, layout_out, geom_by_slot = load_formal_world_panel_layout(
        panel_layout,
        binding=binding,
        device_cli_modes=device_cli_modes,
    )

    # 1. Exact device ID and asset agreement between Session metadata and explicit panel layout.
    layout_devices = {dev_id: spec["asset"] for dev_id, spec in layout_out["devices"].items()}
    if set(layout_devices.keys()) != set(session_devices.keys()):
        missing_devs = sorted(set(session_devices) - set(layout_devices))
        extra_devs = sorted(set(layout_devices) - set(session_devices))
        raise _fail(
            "DeviceMismatch",
            f"Explicit panel layout devices disagree with session devices (missing={missing_devs}, extra={extra_devs})",
        )
    for dev_id, session_asset in sorted(session_devices.items()):
        if layout_devices[dev_id] != session_asset:
            raise _fail(
                "DeviceMismatch",
                f"Explicit panel layout asset for device {dev_id!r} disagrees with session device asset",
            )

    # 2. Permanent structural internal meshes must remain locked in device_internal_meshes.
    for dev_id, internal_meshes in sorted(device_internal_meshes.items()):
        declared_internal = set(resolved_binding.device_internal_meshes.get(dev_id, ()))
        missing_internal = sorted(set(internal_meshes) - declared_internal)
        if missing_internal:
            raise _fail(
                "DuplicateInternalMesh",
                f"Explicit panel layout must lock internal meshes {missing_internal} for device {dev_id!r}",
            )

    # 3. Exact slot existence, measured-anchor enforcement, bench coverage, and format agreement.
    device_ids = set(session_devices.keys())
    session_bench_slots = {sk for sk in world_slots if sk[0] not in device_ids}

    stage_formats: set[str] = set()
    for slot_key, spec in sorted(resolved_binding.slot_port_map.items()):
        if slot_key not in world_slots:
            raise _fail(
                "UnknownSlot",
                f"Explicit panel layout maps slot {list(slot_key)!r} that does not exist in the Session",
            )
        if spec.port_id not in layout_out["ports"]:
            raise _fail(
                "UnmappedLayoutPort",
                f"Explicit panel layout ports missing mapped port {spec.port_id!r}",
            )
        owner, _sid = slot_key
        if owner in device_ids:
            if spec.device != owner:
                raise _fail(
                    "InvalidPortSpec",
                    f"Explicit panel layout slot {list(slot_key)!r} declares mismatched device {spec.device!r}",
                )
            if slot_key not in measured_device_slots:
                raise _fail(
                    "UnmeasuredSlotMapping",
                    f"Explicit panel layout maps unmeasured device slot {list(slot_key)!r}",
                )
            accepted = slot_accepts_map.get(slot_key, set())
            if spec.accepts and not set(spec.accepts).issubset(accepted):
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Explicit panel layout slot {list(slot_key)!r} accepts formats unsupported by device slot",
                )
            if not spec.native_mesh:
                stage_formats.update(accepted)
            adapter_kind = device_adapter_kinds[owner]
            if adapter_kind == READER_ASSET_ID:
                if not spec.native_mesh or spec.device_mesh_node != _READER_NATIVE_MESH_NODE:
                    raise _fail(
                        "InvalidPortSpec",
                        f"Reader slot {list(slot_key)!r} must bind native mesh {_READER_NATIVE_MESH_NODE!r}",
                    )
            elif adapter_kind == KBF_ASSET_ID:
                if spec.native_mesh:
                    raise _fail(
                        "InvalidPortSpec",
                        f"KBF anchor slot {list(slot_key)!r} must use stage mesh expression (native_mesh=false)",
                    )
                dev_layout = layout_out["devices"][owner]
                measured_local = kbf_measured_anchors[slot_key]
                expected_world = _apply_device_world_pose_once(
                    measured_local,
                    dev_layout["position_m"],
                    dev_layout["yaw_rad"],
                )
                actual_world = layout_out["ports"][spec.port_id]["position_m"]
                if not _vectors_close(actual_world, expected_world):
                    raise _fail(
                        "InvalidPortTransform",
                        f"KBF anchor slot {list(slot_key)!r} position disagrees with measured KBF stage anchor",
                    )
                geom = geom_by_slot.get(slot_key)
                if geom is not None and geom.get("device_local_yup_m") is not None:
                    local_declared = _require_vec3(geom.get("device_local_yup_m"), field=f"{spec.port_id}.device_local_yup_m")
                    if not _vectors_close(local_declared, measured_local):
                        raise _fail(
                            "InvalidPortTransform",
                            f"KBF anchor slot {list(slot_key)!r} local anchor disagrees with measured KBF stage anchor",
                        )
            elif adapter_kind == SHAKER_ASSET_ID:
                validate_shaker_layout_slot(
                    slot_key,
                    spec,
                    layout_out["devices"][owner],
                    layout_out["ports"][spec.port_id],
                    geom_by_slot.get(slot_key),
                    expected_anchor=shaker_measured_anchors[slot_key],
                    declared_internal_meshes=resolved_binding.device_internal_meshes.get(owner, ()),
                )
        else:
            if spec.device is not None:
                raise _fail(
                    "InvalidPortSpec",
                    f"Bench slot {list(slot_key)!r} must declare device=null in explicit panel layout",
                )
            if spec.native_mesh:
                raise _fail(
                    "InvalidPortSpec",
                    f"Bench slot {list(slot_key)!r} cannot use native_mesh=true",
                )
            bench_accepts = slot_accepts_map.get(slot_key, set())
            stage_formats.update(bench_accepts)
            if spec.accepts and bench_accepts and not bench_accepts.issubset(set(spec.accepts)):
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Bench slot {list(slot_key)!r} panel accepts disagree with session bench slot formats",
                )

    missing_bench = sorted(session_bench_slots - set(resolved_binding.slot_port_map.keys()))
    if missing_bench:
        raise _fail(
            "UnmappedSlot",
            f"Explicit panel layout is missing session bench slot(s): {[list(s) for s in missing_bench]}",
        )
    missing_measured = sorted(measured_device_slots - set(resolved_binding.slot_port_map.keys()))
    if missing_measured:
        raise _fail(
            "UnmappedSlot",
            f"Explicit panel layout is missing measured device slot(s): {[list(s) for s in missing_measured]}",
        )

    # 4. Dry-run initial committed public projection before allowing registration.
    raw_carriers = initial_inspect.get("carriers")
    if not isinstance(raw_carriers, Mapping):
        raise _fail("InvalidSnapshot", "initial_inspect['carriers'] must be a mapping")
    if require_carrier_model:
        carrier_formats = {
            carrier["format"]
            for carrier in raw_carriers.values()
            if isinstance(carrier, Mapping) and isinstance(carrier.get("format"), str)
        }
        required_stage_formats = carrier_formats & stage_formats
        if hplc_devices and VIAL_2ML_FORMAT in stage_formats:
            required_stage_formats = required_stage_formats | {VIAL_2ML_FORMAT}
        if mya4_devices:
            required_stage_formats = required_stage_formats - {MYA4_VESSEL_10ML_FORMAT}
        missing_models = required_stage_formats - resolved_binding.carrier_models.keys()
        if missing_models:
            raise _fail(
                "UnmappedCarrierFormat", f"Explicit panel layout lacks stage models for {sorted(missing_models)}",
            )
    for cid, loc in sorted(carrier_locations.items()):
        if loc is not None and loc not in resolved_binding.slot_port_map:
            is_hplc_unmapped = unmapped_policy == "report" and loc[0] in hplc_devices and loc[1] in HPLC1260_SLOT_ID_SET
            is_mya4_unmapped = unmapped_policy == "report" and loc[0] in mya4_devices and loc[1] in MYA4_SLOT_ID_SET
            if not (is_hplc_unmapped or is_mya4_unmapped):
                raise _fail(
                    "UnmappedSlot",
                    f"Initial carrier {cid!r} is seated on unmapped slot {list(loc)!r}",
                )
    raw_slots = initial_inspect.get("slots")
    if isinstance(raw_slots, Mapping):
        for owner, dev_slots in sorted(raw_slots.items()):
            if not isinstance(owner, str) or not isinstance(dev_slots, Mapping):
                continue
            for sid, slot_info in sorted(dev_slots.items()):
                if not isinstance(sid, str) or not isinstance(slot_info, Mapping):
                    continue
                occupant = slot_info.get("occupant")
                if isinstance(occupant, str) and occupant and (owner, sid) not in resolved_binding.slot_port_map:
                    is_hplc_unmapped = unmapped_policy == "report" and owner in hplc_devices and sid in HPLC1260_SLOT_ID_SET
                    is_mya4_unmapped = unmapped_policy == "report" and owner in mya4_devices and sid in MYA4_SLOT_ID_SET
                    if not (is_hplc_unmapped or is_mya4_unmapped):
                        raise _fail(
                            "UnmappedSlot",
                            f"Initial carrier {occupant!r} is seated on unmapped slot {[owner, sid]!r}",
                        )
    effective_require_carrier_model = False if mya4_devices else require_carrier_model
    initial_projected = project_committed_world_panel_scene(
        initial_inspect,
        resolved_binding,
        unmapped_policy=unmapped_policy,
        require_carrier_model=effective_require_carrier_model,
        reject_non_public_keys=True,
    )
    validate_gridion_projected_scene(initial_projected, gridion_devices)
    validate_hplc_projected_scene(initial_projected, hplc_devices)
    validate_mya4_projected_scene(
        initial_projected,
        mya4_devices,
        require_non_mya4_carrier_model=require_carrier_model,
    )
    session_identity = {
        "session_id": session_id,
        "world_id": world_id,
        "layout_id": layout_id,
        "task_id": task_id,
        "task_version": task_version,
        "world_backend": UNIFIED_WORLD_BACKEND,
    }
    return resolved_binding, layout_out, initial_projected, session_identity


def validate_formal_session_panel_binding(
    session: Session,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[WorldPanelStageBinding, dict[str, Any], dict[str, Any]]:
    """Validate that an explicit panel layout strictly matches a live formal unified ``Session``.

    Runs under ``session.lock`` using ONLY public session/world/adapter contracts.
    Returns ``(resolved_binding, normalized_panel_layout, initial_projected_scene)``.
    """
    if getattr(session, "world_backend", None) != UNIFIED_WORLD_BACKEND:
        raise _fail("WrongWorldBackend", "Formal world panel registration requires a unified Session")
    if getattr(session, "unified_session", None) is None or getattr(session, "world", None) is None:
        raise _fail("WrongWorldBackend", "Unified Session is missing an initialized LabWorld")
    if getattr(session, "lock", None) is None:
        raise _fail("InvalidSnapshot", "Unified Session is missing a session lock")

    with session.lock:
        metadata, initial_inspect = extract_formal_session_public_metadata(session)
        resolved_binding, layout_out, initial_projected, _ = validate_formal_metadata_panel_binding(
            metadata,
            initial_inspect,
            panel_layout,
            binding=binding,
            require_two_family=require_two_family,
            unmapped_policy=unmapped_policy,
            require_carrier_model=require_carrier_model,
        )
        return resolved_binding, layout_out, initial_projected


def build_formal_world_panel_source(
    session: Session,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> WorldPanelSource:
    """Validate and wrap one live formal unified ``Session`` into a read-only ``WorldPanelSource``."""
    resolved_binding, layout_out, _ = validate_formal_session_panel_binding(
        session,
        panel_layout,
        binding=binding,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    has_mya4 = any(dev_spec.get("asset") == MYA4_ASSET_ID for dev_spec in layout_out["devices"].values())
    effective_require_carrier_model = False if has_mya4 else require_carrier_model
    reader = FormalWorldSessionSnapshotReader(
        session,
        binding=resolved_binding if has_mya4 else None,
        require_non_mya4_carrier_model=bool(require_carrier_model and has_mya4),
    )
    return WorldPanelSource(
        reader,
        resolved_binding,
        layout=layout_out,
        unmapped_policy=unmapped_policy,
        require_carrier_model=effective_require_carrier_model,
        reject_non_public_keys=True,
    )


def register_formal_world_session(
    registry: WorldPanelRegistry,
    session: Session,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    world_key: str | None = None,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    activate: bool = True,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[str, WorldPanelSource]:
    """Fail-closed registration of a live formal unified ``Session`` into ``WorldPanelRegistry``."""
    if not isinstance(registry, WorldPanelRegistry):
        raise _fail("InvalidPortSpec", "registry must be a WorldPanelRegistry instance")
    source = build_formal_world_panel_source(
        session,
        panel_layout,
        binding=binding,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    resolved_key = world_key
    if resolved_key is None:
        with session.lock:
            resolved_key = str(getattr(session, "task", "") or "").strip() or "formal_world"
    resolved_key = _require_str(resolved_key, field="world_key")
    registry.register(resolved_key, source, activate=activate)
    return resolved_key, source


def _sanitize_unified_config_error(exc: UnifiedWorldConfigError) -> tuple[str, str]:
    msg = exc.message
    if exc.error_id == "MissingConfig" and "file not found:" in msg:
        msg = "Referenced formal unified configuration file was not found"
    return exc.error_id, msg


def open_formal_world_panel_session(
    scenario_path: Path | str,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    world_key: str | None = None,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    registry: WorldPanelRegistry | None = None,
    session_id: str | None = None,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[Session, WorldPanelRegistry, str]:
    """Construct ONE formal two-family empty ``Session`` from disk and register it read-only.

    Validates backend declaration, explicit panel layout, and slot/anchor bindings
    before committing registration. Refusal messages never disclose ``[hidden]``
    scenario contents or raw host exceptions.
    """
    if scenario_path is None:
        raise _fail("MissingConfig", "explicit formal unified scenario path is required")
    sc_path = Path(scenario_path)
    if not sc_path.is_file():
        raise _fail("MissingConfig", "explicit formal unified scenario file was not found")

    backend_err: tuple[str, str] | None = None
    backend_value: str | None = None
    try:
        backend_value = resolve_world_backend(sc_path).backend
    except UnifiedWorldConfigError as exc:
        backend_err = _sanitize_unified_config_error(exc)
    except Exception:
        backend_err = ("InvalidConfig", "Unable to parse formal unified scenario configuration")
    if backend_err is not None:
        raise _fail(backend_err[0], backend_err[1])
    if backend_value != UNIFIED_WORLD_BACKEND:
        raise _fail(
            "WrongWorldBackend",
            "Formal world panel opt-in requires a scenario declaring [public].world = 'unified'",
        )

    session: Session | None = None
    build_err: tuple[str, str] | None = None
    try:
        session = Session(sc_path, session_id=session_id)
    except UnifiedWorldConfigError as exc:
        build_err = _sanitize_unified_config_error(exc)
    except Exception:
        build_err = ("InvalidConfig", "Unable to build formal unified Session from supplied scenario")
    if build_err is not None or session is None:
        err_id, err_msg = build_err or ("InvalidConfig", "Unable to build formal unified Session")
        raise _fail(err_id, err_msg)

    target_registry = registry if registry is not None else WorldPanelRegistry()
    resolved_key, _ = register_formal_world_session(
        target_registry,
        session,
        panel_layout,
        world_key=world_key,
        binding=binding,
        activate=True,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    return session, target_registry, resolved_key


def build_remote_formal_world_panel_source(
    panel_socket: Path | str,
    panel_token_file: Path | str,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    expected_session_id: str | None = None,
    timeout_s: float = 5.0,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[WorldPanelSource, dict[str, Any]]:
    """Validate and wrap one remote local-process formal unified ``Session`` into a ``WorldPanelSource``."""
    from labdojo.interfaces.world_panel_transport import RemoteFormalWorldSessionReader

    if panel_layout is None:
        raise _fail(
            "MissingBinding",
            "explicit panel_layout is required for cross-process formal unified-world panel registration",
        )
    reader = RemoteFormalWorldSessionReader(
        panel_socket,
        panel_token_file,
        expected_session_id=expected_session_id,
        timeout_s=timeout_s,
    )
    metadata, initial_inspect = reader.handshake()
    resolved_binding, layout_out, _, session_identity = validate_formal_metadata_panel_binding(
        metadata,
        initial_inspect,
        panel_layout,
        binding=binding,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    # Confirm live snapshot transport succeeds and preserves pinned session identity before committing.
    gridion_opt_in = bool(metadata.get("gridion_empty_monitor", False))
    expected_gridion_devices = [
        dev_id for dev_id, dev_spec in sorted(layout_out["devices"].items())
        if dev_spec.get("asset") == GRIDION_ASSET_ID
    ]
    hplc_opt_in = bool(metadata.get("hplc1260_empty_custody", False))
    expected_hplc_devices = [
        dev_id for dev_id, dev_spec in sorted(layout_out["devices"].items())
        if dev_spec.get("asset") == HPLC1260_ASSET_ID
    ]
    mya4_opt_in = bool(metadata.get("mya4_empty_custody", False))
    expected_mya4_devices = [
        dev_id for dev_id, dev_spec in sorted(layout_out["devices"].items())
        if dev_spec.get("asset") == MYA4_ASSET_ID
    ]
    has_mya4 = bool(expected_mya4_devices)
    effective_require_carrier_model = False if has_mya4 else require_carrier_model
    validated_reader = _ValidatedRemoteSnapshotReader(
        reader,
        gridion_empty_monitor=gridion_opt_in,
        expected_gridion_devices=expected_gridion_devices,
        hplc1260_empty_custody=hplc_opt_in,
        expected_hplc_devices=expected_hplc_devices,
        mya4_empty_custody=mya4_opt_in,
        expected_mya4_devices=expected_mya4_devices,
        binding=resolved_binding if has_mya4 else None,
        require_non_mya4_carrier_model=bool(require_carrier_model and has_mya4),
    )
    live_inspect = validated_reader.inspect()
    live_projected = project_committed_world_panel_scene(
        live_inspect,
        resolved_binding,
        unmapped_policy=unmapped_policy,
        require_carrier_model=effective_require_carrier_model,
        reject_non_public_keys=True,
    )
    validate_gridion_projected_scene(live_projected, expected_gridion_devices)
    validate_hplc_projected_scene(live_projected, expected_hplc_devices)
    validate_mya4_projected_scene(
        live_projected,
        expected_mya4_devices,
        require_non_mya4_carrier_model=require_carrier_model,
    )
    source = WorldPanelSource(
        validated_reader,
        resolved_binding,
        layout=layout_out,
        unmapped_policy=unmapped_policy,
        require_carrier_model=effective_require_carrier_model,
        reject_non_public_keys=True,
    )
    return source, session_identity | {"transport": "unix_socket"}


def register_remote_formal_world_session(
    registry: WorldPanelRegistry,
    panel_socket: Path | str,
    panel_token_file: Path | str,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    world_key: str | None = None,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    expected_session_id: str | None = None,
    activate: bool = True,
    timeout_s: float = 5.0,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[str, WorldPanelSource, dict[str, Any]]:
    """Fail-closed registration of a cross-process formal unified ``Session`` into ``WorldPanelRegistry``."""
    if not isinstance(registry, WorldPanelRegistry):
        raise _fail("InvalidPortSpec", "registry must be a WorldPanelRegistry instance")
    source, identity = build_remote_formal_world_panel_source(
        panel_socket,
        panel_token_file,
        panel_layout,
        binding=binding,
        expected_session_id=expected_session_id,
        timeout_s=timeout_s,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    resolved_key = world_key if world_key is not None else (identity.get("task_id") or "formal_world")
    resolved_key = _require_str(resolved_key, field="world_key")
    registry.register(resolved_key, source, activate=activate)
    return resolved_key, source, identity


def open_remote_formal_world_panel_session(
    panel_socket: Path | str,
    panel_token_file: Path | str,
    panel_layout: Path | str | Mapping[str, Any] | None,
    *,
    world_key: str | None = None,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None = None,
    registry: WorldPanelRegistry | None = None,
    expected_session_id: str | None = None,
    timeout_s: float = 5.0,
    require_two_family: bool = True,
    unmapped_policy: str = "report",
    require_carrier_model: bool = True,
) -> tuple[WorldPanelRegistry, str, dict[str, Any]]:
    """Connect to an existing local formal unified ``Session`` snapshot socket and register it read-only."""
    target_registry = registry if registry is not None else WorldPanelRegistry()
    resolved_key, _, identity = register_remote_formal_world_session(
        target_registry,
        panel_socket,
        panel_token_file,
        panel_layout,
        world_key=world_key,
        binding=binding,
        expected_session_id=expected_session_id,
        activate=True,
        timeout_s=timeout_s,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )
    return target_registry, resolved_key, identity


def world_panel_session_identity(
    registry: WorldPanelRegistry,
    world_key: str | None = None,
) -> dict[str, Any]:
    """Return live-verified public session identity for a registered ``WorldPanelSource``."""
    live_state = registry.state(world_key)
    resolved_key = live_state["world_key"]
    with registry._lock:
        source = registry._worlds.get(resolved_key)
    if source is None:
        raise KeyError(resolved_key)
    with source._lock:
        provider = source._source
    identity_fn = getattr(provider, "session_identity", None)
    if callable(identity_fn):
        ident: dict[str, Any] | None = None
        try:
            raw_ident = identity_fn()
            if isinstance(raw_ident, Mapping):
                ident = dict(raw_ident)
        except Exception:
            ident = None
        if ident is None or ident.get("world_id") != live_state["world_id"]:
            raise _fail("SnapshotUnavailable", "Unable to verify consistent public world session identity")
        return {
            "world_key": resolved_key,
            "session_id": ident.get("session_id"),
            "world_id": live_state["world_id"],
            "layout_id": live_state["layout_id"],
            "session_layout_id": ident.get("layout_id"),
            "task_id": ident.get("task_id"),
            "task_version": ident.get("task_version"),
            "world_backend": ident.get("world_backend"),
            "transport": ident.get("transport"),
        }
    return {
        "world_key": resolved_key,
        "session_id": None,
        "world_id": live_state["world_id"],
        "layout_id": live_state["layout_id"],
        "session_layout_id": None,
        "task_id": None,
        "task_version": None,
        "world_backend": None,
        "transport": "direct",
    }


__all__ = [
    "FormalWorldSessionSnapshotReader",
    "build_formal_world_panel_source",
    "build_remote_formal_world_panel_source",
    "extract_formal_session_public_metadata",
    "load_formal_world_panel_layout",
    "open_formal_world_panel_session",
    "open_remote_formal_world_panel_session",
    "register_formal_world_session",
    "register_remote_formal_world_session",
    "validate_formal_metadata_panel_binding",
    "validate_formal_session_panel_binding",
    "world_panel_session_identity",
]
