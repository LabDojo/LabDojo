"""Read-only empty-pan custody panel bridge for formal ``ta_dsc2500`` sessions.

Modeled after ``labdojo.interfaces.world_panel_mya4``, this module provides the
pinned Z-up chassis/inspection GLB witness (referencing
``docs/evidence/unified_lab_world_phase3/dsc2500_panel_anchor.md``), permanent
internal-mesh locking, 16 baked showcase pan/charge hidden-node declarations,
strict neutral-placeholder policy for bench ``tzero_hermetic_pan`` carriers
(forbidding any carrier-template substitution), S2/truth zero-leakage scanning,
and read-only public slot projection through ``world_panel_stage.py``.

Design invariants:
1. Strict read-only empty manual custody: accepts only the 2 manual furnace
   seats ``("sample_cell", "reference_cell")`` with ``cell_lid_open`` state
   and empty ``tzero_hermetic_pan`` carriers (rejects autosampler tray slots
   ``"1".."54"``, thermal/heat-flow/purge/sequence fields, samples, and jobs).
2. Pinned Z-up GLB contract: permits ONLY ``ta_dsc2500.glb`` (876,300 B, pinned
   SHA-256, 16 baked showcase pan/charge nodes declared hidden) or
   ``ta_dsc2500_inspection.glb`` (3,941,968 B, pinned SHA-256, baked pans
   removed, autolid bound to ``cell_lid_open``), preserving ``up_axis = "Z"``
   and locking core chassis/sensor meshes in ``device_internal_meshes``.
3. Logical unmapped 2 furnace seats only: because no standalone
   ``tzero_hermetic_pan`` GLB exists and real-hardware furnace clearances are
   unmeasured, both furnace seats remain ``0 / 2`` mapped (``2 / 2`` explicitly
   unmapped), and bench ``tzero_hermetic_pan`` carriers render strictly as
   neutral placeholders (``visual.kind == "placeholder"``).
4. Zero S2 leakage and fail-closed confirmation: rejects hidden/truth keys,
   private physical occupancy fields, pending-confirmation slots, duplicate
   carrier occupancy, and unverified slots.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from labdojo.cli.unified_dsc2500_custody import (
    DSC2500_ACCEPTED_FORMATS,
    DSC2500_ASSET_ID,
    DSC2500_FAMILY,
    DSC2500_HANDOFF_MODE,
    DSC2500_SLOT_COUNT,
    DSC2500_SLOT_IDS,
    WorldDSC2500Adapter,
    dsc2500_custody_enabled,
)
from labdojo.interfaces.panel_views import PanelPortSpec, PanelSlotMappingError
from labdojo.interfaces.world_panel_stage import (
    WorldPanelStageBinding,
    project_world_inspect_to_panel_stage,
)
from labdojo.simulator.world_dsc2500_adapter import DSC2500_ACCESS_FIELD, DSC2500_CHEM_ID


DSC2500_SOURCE_MODEL_URL: str = "models/ta_dsc2500.glb"
DSC2500_SOURCE_MODEL_SHA256: str = "6512bc1d4f4b1c861c156715ff85bf25d63353917d5c765d35846b78f3174c8a"
DSC2500_SOURCE_MODEL_BYTES: int = 876300

DSC2500_INSPECTION_MODEL_URL: str = "models/ta_dsc2500_inspection.glb"
DSC2500_INSPECTION_MODEL_SHA256: str = "7c8a51801f27fa9329240466cd18bd751361461aacd120f32f162d439ed4729c"
DSC2500_INSPECTION_MODEL_BYTES: int = 3941968

DSC2500_NATIVE_UP_AXIS: str = "Z"
DSC2500_PREVIEW_LABWARE_NODE: str = "ta_dsc2500__tray_a"
DSC2500_CUSTODY_STATE: str = "idle"
DSC2500_SLOT_ID_SET: frozenset[str] = frozenset(DSC2500_SLOT_IDS)
DSC2500_PAN_FORMAT: str = "tzero_hermetic_pan"
DSC2500_BENCH_VISUAL_POLICY: str = "placeholder_only"

DSC2500_INTERNAL_MESHES: tuple[str, ...] = (
    "ta_dsc2500__furnace_mouth",
    "ta_dsc2500__housing",
    "ta_dsc2500__reference_sensor",
    "ta_dsc2500__root",
    "ta_dsc2500__sample_sensor",
    "ta_dsc2500__tray_a",
    "ta_dsc2500__tray_b",
)

DSC2500_BAKED_FURNACE_PAN_NODES: tuple[str, ...] = (
    "ta_dsc2500__reference_pan",
    "ta_dsc2500__reference_pan_rim",
    "ta_dsc2500__sample_charge",
    "ta_dsc2500__sample_pan",
    "ta_dsc2500__sample_pan_rim",
)

DSC2500_BAKED_TRAY_PAN_NODES: tuple[str, ...] = (
    "ta_dsc2500__tray_pan_01",
    "ta_dsc2500__tray_pan_02",
    "ta_dsc2500__tray_pan_08",
    "ta_dsc2500__tray_pan_12",
    "ta_dsc2500__tray_pan_17",
    "ta_dsc2500__tray_pan_26",
    "ta_dsc2500__tray_pan_28",
    "ta_dsc2500__tray_pan_36",
    "ta_dsc2500__tray_pan_40",
    "ta_dsc2500__tray_pan_48",
    "ta_dsc2500__tray_pan_54",
)

DSC2500_HIDDEN_SHOWCASE_NODES: tuple[str, ...] = (
    DSC2500_BAKED_FURNACE_PAN_NODES + DSC2500_BAKED_TRAY_PAN_NODES
)
DSC2500_HIDDEN_SHOWCASE_NODE_SET: frozenset[str] = frozenset(DSC2500_HIDDEN_SHOWCASE_NODES)

DSC2500_AUTOLID_NODES: tuple[str, ...] = (
    "ta_dsc2500__autolid_pickup",
    "ta_dsc2500__autolid_lift",
    "ta_dsc2500__autolid_slide",
)
DSC2500_FORBIDDEN_PROP_NODE_SET: frozenset[str] = (
    DSC2500_HIDDEN_SHOWCASE_NODE_SET | frozenset(DSC2500_INTERNAL_MESHES) | frozenset(DSC2500_AUTOLID_NODES)
)

DSC2500_TRUTH_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "armed_faults",
    "armed_unconfirmed_slots",
    "autosampler_queue",
    "baseline_drift_uw",
    "enthalpy_j_g",
    "furnace_temp_c",
    "furnace_temperature_c",
    "heat_flow_mw",
    "hidden_meta",
    "hidden_state",
    "melting_point_c",
    "physical_positions",
    "positions",
    "purge_flow_ml_min",
    "purge_gas",
    "reference_temp_c",
    "run_sequence",
    "sample_temp_c",
    "tg_c",
    "theta",
    "theta_values",
    "tm_c",
    "trajectories",
    "trajectory",
    "true_enthalpy_j_g",
    "true_tm_c",
    "unconfirmed_slots",
})

DSC2500_FORBIDDEN_METADATA_KEYS: frozenset[str] = DSC2500_TRUTH_FORBIDDEN_KEYS | frozenset({
    "components",
    "enable_tray",
    "hardware_endpoint",
    "liquid",
    "liquid_volume_ul",
    "reagents",
    "real_hardware",
    "sample_charge",
    "sample_id",
    "sample_mass_mg",
    "samples",
    "solvent",
    "tray_positions",
    "wells",
})

_DSC2500_LAYOUT_DEVICE_ALLOWED_KEYS: frozenset[str] = frozenset({
    "asset",
    "empty_custody",
    "label",
    "model_key",
    "native_up_axis",
    "position_m",
    "up_axis",
    "view",
    "yaw_rad",
})

_DSC2500_EMPTY_CUSTODY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "bench_visual_policy",
    "hidden_showcase_nodes",
    "mode",
    "slot_count",
    "slot_names",
    "standalone_carrier_model_available",
    "state",
    "unmapped_logical_slots",
})

_DSC2500_DEVICE_ENTRY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "device_id",
    "public",
    "slot_capabilities",
    "slots",
})

_DSC2500_SLOT_CAP_ALLOWED_KEYS: frozenset[str] = frozenset({
    "access_field",
    "accepted_formats",
    "allow_unload_while_faulted",
    "allow_while_running",
    "description",
    "require_access_open",
    "slot_id",
})

_DSC2500_PUBLIC_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "asset",
    "asset_id",
    "attached",
    "catalog_id",
    "cell",
    "cell_lid_open",
    "confirmed_positions",
    "device_id",
    "display_name",
    "label",
    "occupied_positions",
    "pending_confirmation_slots",
    "public_meta",
    "slot_count",
    "slot_names",
    "state",
    "world_id",
})

_DSC2500_WORLD_SLOT_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_DSC2500_NON_CONFIRMED_LOCK_KEYS: tuple[str, ...] = (
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
)

_FORBIDDEN_CARRIER_LIQUID_KEYS: frozenset[str] = frozenset({
    "components",
    "hidden_meta",
    "hidden_state",
    "liquid",
    "liquid_volume_ul",
    "reagents",
    "sample_id",
    "sample_mass_mg",
    "samples",
    "solvent",
    "true_concentration_mg_l",
    "true_volume_ul",
    "wells",
})

_STANDALONE_BUILTIN_KEYS: frozenset[str] = frozenset({
    "labware_sbs96_standard",
    "labware_stability_vial",
    "labware_vial_2ml",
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


def _normalize_model_url(model_path: object) -> str | None:
    if type(model_path) is not str or not model_path.strip():
        return None
    trimmed = model_path.strip()
    if trimmed.startswith("labdojo/panel/"):
        return trimmed[len("labdojo/panel/"):]
    return trimmed.lstrip("/")


def is_dsc2500_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` points to the TA DSC 2500 source or inspection GLB."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    if normalized in (DSC2500_SOURCE_MODEL_URL, DSC2500_INSPECTION_MODEL_URL):
        return True
    basename = normalized.rsplit("/", 1)[-1]
    return basename.startswith("ta_dsc2500") and basename.endswith(".glb")


def is_dsc2500_inspection_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` references ``ta_dsc2500_inspection.glb``."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    basename = normalized.rsplit("/", 1)[-1]
    return normalized == DSC2500_INSPECTION_MODEL_URL or basename == "ta_dsc2500_inspection.glb"


def scan_dsc2500_forbidden_device_keys(
    value: Any,
    path: str,
    *,
    include_domain_keys: bool = False,
) -> None:
    """Reject hidden/truth keys and forbidden DSC thermal, sample, or autosampler keys."""
    forbidden = DSC2500_FORBIDDEN_METADATA_KEYS if include_domain_keys else DSC2500_TRUTH_FORBIDDEN_KEYS
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in forbidden:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden ta_dsc2500 non-public or unsupported key {key!r} inside {path}",
                )
            scan_dsc2500_forbidden_device_keys(nested, f"{path}.{key}", include_domain_keys=include_domain_keys)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_dsc2500_forbidden_device_keys(item, f"{path}[{idx}]", include_domain_keys=include_domain_keys)


def canonical_dsc2500_empty_custody_descriptor() -> dict[str, Any]:
    """Return the normalized read-only empty-pan custody descriptor for ``ta_dsc2500``."""
    return {
        "mode": DSC2500_HANDOFF_MODE,
        "state": DSC2500_CUSTODY_STATE,
        "slot_count": DSC2500_SLOT_COUNT,
        "slot_names": list(DSC2500_SLOT_IDS),
        "accepted_formats": list(DSC2500_ACCEPTED_FORMATS),
        "unmapped_logical_slots": True,
        "hidden_showcase_nodes": list(DSC2500_HIDDEN_SHOWCASE_NODES),
        "standalone_carrier_model_available": False,
        "bench_visual_policy": DSC2500_BENCH_VISUAL_POLICY,
    }


def resolve_dsc2500_custody_view(
    raw_view: Mapping[str, Any] | None,
    *,
    allow_inspection_model: bool = True,
) -> dict[str, Any]:
    """Build a strictly pinned Z-up panel view for read-only ``ta_dsc2500`` custody."""
    if not isinstance(raw_view, Mapping):
        raise _fail("InvalidPortSpec", "ta_dsc2500 catalog view is missing")
    model_url = _normalize_model_url(raw_view.get("model"))
    allowed_urls = (
        (DSC2500_SOURCE_MODEL_URL, DSC2500_INSPECTION_MODEL_URL)
        if allow_inspection_model
        else (DSC2500_SOURCE_MODEL_URL,)
    )
    if model_url not in allowed_urls:
        raise _fail(
            "InvalidPortSpec",
            f"ta_dsc2500 custody view model must be one of {list(allowed_urls)!r}, got {raw_view.get('model')!r}",
        )
    if raw_view.get("up_axis") != DSC2500_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"ta_dsc2500 custody view must preserve native {DSC2500_NATIVE_UP_AXIS}-up axis",
        )
    display_name = raw_view.get("display_name")
    if type(display_name) is not str or not display_name.strip():
        display_name = "TA Instruments Discovery DSC 2500"
    catalog_id = raw_view.get("catalog_id")
    if type(catalog_id) is not str or not catalog_id.strip():
        catalog_id = DSC2500_CHEM_ID
    elif catalog_id.strip() != DSC2500_CHEM_ID:
        raise _fail("InvalidPortSpec", f"ta_dsc2500 catalog_id must be {DSC2500_CHEM_ID!r}")
    out: dict[str, Any] = {
        "model": model_url,
        "catalog_id": catalog_id.strip(),
        "display_name": display_name.strip(),
        "up_axis": DSC2500_NATIVE_UP_AXIS,
        "preview_labware_node": DSC2500_PREVIEW_LABWARE_NODE,
    }
    if model_url == DSC2500_INSPECTION_MODEL_URL:
        out["access_field"] = DSC2500_ACCESS_FIELD
        out["autolid_nodes"] = list(DSC2500_AUTOLID_NODES)
    else:
        out["hidden_showcase_nodes"] = list(DSC2500_HIDDEN_SHOWCASE_NODES)
    return out


def extract_dsc2500_device_public_metadata(
    dev_id: str,
    cap: Any,
    adapter: WorldDSC2500Adapter,
    *,
    dsc2500_empty_custody: bool,
) -> dict[str, Any]:
    """Extract read-only public metadata for a hosted ``WorldDSC2500Adapter``."""
    if not dsc2500_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"ta_dsc2500 device {dev_id!r} requires explicit [public].dsc2500_empty_custody = true",
        )
    if getattr(cap, "asset", None) != DSC2500_ASSET_ID:
        raise _fail("InvalidSnapshot", f"ta_dsc2500 device {dev_id!r} capability asset disagrees")
    if tuple(getattr(cap, "capabilities", ())) != ():
        raise _fail("UnsupportedLayout", f"ta_dsc2500 device {dev_id!r} must have empty capabilities in custody mode")
    if getattr(cap, "handoff_mode", None) != DSC2500_HANDOFF_MODE:
        raise _fail("UnsupportedLayout", f"ta_dsc2500 device {dev_id!r} must use handoff_mode={DSC2500_HANDOFF_MODE!r}")
    if adapter.position_names() != DSC2500_SLOT_IDS:
        raise _fail("InvalidSnapshot", f"ta_dsc2500 device {dev_id!r} must expose only ('sample_cell', 'reference_cell')")
    if tuple(adapter.accepted_formats) != DSC2500_ACCEPTED_FORMATS:
        raise _fail(
            "IncompatibleCarrierFormat",
            f"ta_dsc2500 device {dev_id!r} accepted formats must equal {list(DSC2500_ACCEPTED_FORMATS)!r}",
        )
    return {
        "asset": DSC2500_ASSET_ID,
        "adapter_kind": DSC2500_ASSET_ID,
        "internal_meshes": list(DSC2500_INTERNAL_MESHES),
        "measured_slots": [],
        "measured_stage_anchors": [],
        "slot_count": DSC2500_SLOT_COUNT,
        "slot_names": list(DSC2500_SLOT_IDS),
        "accepted_formats": list(DSC2500_ACCEPTED_FORMATS),
        "handoff_mode": DSC2500_HANDOFF_MODE,
        "access_field": DSC2500_ACCESS_FIELD,
    }


def validate_dsc2500_session_opt_in(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
) -> bool:
    """Validate and return synchronized boolean ``dsc2500_empty_custody`` opt-in."""
    raw_meta_flag = metadata.get("dsc2500_empty_custody", False)
    if type(raw_meta_flag) is not bool:
        raise _fail("InvalidSnapshot", "Session metadata dsc2500_empty_custody must be a boolean")
    raw_pub_meta = initial_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "initial_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "dsc2500_empty_custody" in raw_pub_meta:
        inspect_flag = raw_pub_meta["dsc2500_empty_custody"]
        if type(inspect_flag) is not bool:
            raise _fail("InvalidSnapshot", "initial_inspect.public_meta.dsc2500_empty_custody must be a boolean")
    else:
        inspect_flag = False
    if raw_meta_flag != inspect_flag:
        raise _fail(
            "UnsupportedLayout",
            "Session metadata dsc2500_empty_custody disagrees with initial public snapshot public_meta",
        )
    return raw_meta_flag


def validate_dsc2500_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
) -> None:
    """Validate explicit panel layout device declaration for read-only ``ta_dsc2500`` custody."""
    scan_dsc2500_forbidden_device_keys(raw_dev_cfg, f"layout.devices[{dev_id!r}]", include_domain_keys=True)
    extra_keys = sorted(set(raw_dev_cfg.keys()) - _DSC2500_LAYOUT_DEVICE_ALLOWED_KEYS)
    if extra_keys:
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] contains unsupported DSC field(s): {extra_keys}")
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    model_url = _normalize_model_url(view_out.get("model"))
    if model_url not in (DSC2500_SOURCE_MODEL_URL, DSC2500_INSPECTION_MODEL_URL):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] model must resolve to pinned ta_dsc2500 GLB")
    if view_out.get("up_axis") != DSC2500_NATIVE_UP_AXIS:
        raise _fail("InvalidPortTransform", f"layout.devices[{dev_id!r}] up_axis must remain native Z-up")
    if "model_key" in raw_dev_cfg and raw_dev_cfg["model_key"] is not None:
        mk = _require_str(raw_dev_cfg["model_key"], field=f"layout.devices[{dev_id!r}].model_key")
        info = raw_models.get(mk)
        if not isinstance(info, Mapping):
            raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] references unknown model_key {mk!r}")
        mpath = _normalize_model_url(info.get("path"))
        if mpath == DSC2500_SOURCE_MODEL_URL:
            exp_sha, exp_bytes = DSC2500_SOURCE_MODEL_SHA256, DSC2500_SOURCE_MODEL_BYTES
        elif mpath == DSC2500_INSPECTION_MODEL_URL:
            exp_sha, exp_bytes = DSC2500_INSPECTION_MODEL_SHA256, DSC2500_INSPECTION_MODEL_BYTES
        else:
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].path is not a pinned ta_dsc2500 GLB")
        if "sha256" in info and info["sha256"] != exp_sha:
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].sha256 disagrees with pinned ta_dsc2500 digest")
        if "bytes" in info and (type(info["bytes"]) is not int or info["bytes"] != exp_bytes):
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].bytes disagrees with pinned ta_dsc2500 size")


def validate_dsc2500_layout_isolation(
    dsc_device_ids: Iterable[str],
    *,
    slot_port_map: Mapping[tuple[str, str], Any],
    raw_ports: Mapping[str, Any],
    carrier_models: Mapping[str, Mapping[str, str]],
    device_internal_meshes: Mapping[str, Iterable[str]],
) -> None:
    """Enforce zero DSC 3D carrier ports, zero pan template substitution, and locked internal meshes."""
    dset = set(dsc_device_ids)
    for fmt, ref in sorted(carrier_models.items()):
        if not isinstance(ref, Mapping):
            continue
        if fmt == DSC2500_PAN_FORMAT:
            raise _fail(
                "IncompatibleCarrierFormat",
                "carrier_models['tzero_hermetic_pan'] is forbidden: no standalone tzero_hermetic_pan GLB exists",
            )
        dev = ref.get("device")
        node = ref.get("node")
        if dev in dset or node in DSC2500_FORBIDDEN_PROP_NODE_SET or is_dsc2500_model_url(ref.get("model")):
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] cannot borrow ta_dsc2500 chassis or baked pan")
        if dset and dev not in _STANDALONE_BUILTIN_KEYS:
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] must use an independent builtin labware asset")

    if not dset:
        return

    for dev_id in sorted(dset):
        declared = set(device_internal_meshes.get(dev_id, ()))
        missing = sorted(set(DSC2500_INTERNAL_MESHES) - declared)
        if missing:
            raise _fail(
                "DuplicateInternalMesh",
                f"Panel layout must lock internal meshes {missing} for ta_dsc2500 device {dev_id!r}",
            )

    for slot_key, spec in sorted(slot_port_map.items()):
        if slot_key[0] in dset or getattr(spec, "device", None) in dset:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only ta_dsc2500 custody forbids mapping logical slot {list(slot_key)!r} to a 3D port",
            )
        if getattr(spec, "device_mesh_node", None) in DSC2500_FORBIDDEN_PROP_NODE_SET:
            raise _fail(
                "InvalidPortSpec",
                f"Slot {list(slot_key)!r} cannot bind ta_dsc2500 structural/baked node {spec.device_mesh_node!r}",
            )

    for raw_port_id, raw_port in sorted(raw_ports.items()):
        if type(raw_port_id) is str:
            for dev_id in sorted(dset):
                if raw_port_id == dev_id or raw_port_id.startswith(f"{dev_id}."):
                    raise _fail("UnmeasuredSlotMapping", f"Read-only ta_dsc2500 forbids forged port {raw_port_id!r}")
        if isinstance(raw_port, Mapping) and raw_port.get("device") in dset:
            raise _fail("UnmeasuredSlotMapping", f"Read-only ta_dsc2500 forbids port {raw_port_id!r} on DSC device")


def _entry_is_dsc2500(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    return pub.get("asset") == DSC2500_ASSET_ID or pub.get("asset_id") == DSC2500_ASSET_ID


def _validate_single_dsc2500_device_snapshot(
    dev_id: str,
    entry: Mapping[str, Any],
    *,
    world_id: str | None,
) -> tuple[dict[str, str], bool, str]:
    scan_dsc2500_forbidden_device_keys(entry, f"world_inspect.devices[{dev_id!r}]", include_domain_keys=True)
    extra_entry = sorted(set(entry.keys()) - _DSC2500_DEVICE_ENTRY_ALLOWED_KEYS)
    if extra_entry:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} entry contains unsupported field(s): {extra_entry}")
    if "device_id" in entry and entry["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"DSC device entry {dev_id!r} device_id disagrees with key")
    if entry.get("slots") is not None and list(entry["slots"]) != list(DSC2500_SLOT_IDS):
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} slots must equal {list(DSC2500_SLOT_IDS)!r}")
    if "slot_capabilities" in entry and entry["slot_capabilities"] is not None:
        caps = entry["slot_capabilities"]
        if not isinstance(caps, Mapping) or set(caps.keys()) != DSC2500_SLOT_ID_SET:
            raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} slot_capabilities must cover sample_cell/reference_cell")
        for sid in DSC2500_SLOT_IDS:
            cap_entry = caps[sid]
            if not isinstance(cap_entry, Mapping):
                raise _fail("InvalidSnapshot", f"DSC slot_capabilities[{dev_id!r}][{sid!r}] must be a mapping")
            extra_cap = sorted(set(cap_entry.keys()) - _DSC2500_SLOT_CAP_ALLOWED_KEYS)
            if extra_cap:
                raise _fail("InvalidSnapshot", f"DSC slot_capabilities[{dev_id!r}][{sid!r}] has unsupported key(s)")
            if cap_entry.get("require_access_open") is not True or cap_entry.get("access_field") != DSC2500_ACCESS_FIELD:
                raise _fail("InvalidSnapshot", f"DSC slot_capabilities[{dev_id!r}][{sid!r}] must require cell_lid_open")
            if list(cap_entry.get("accepted_formats", ())) != list(DSC2500_ACCEPTED_FORMATS):
                raise _fail("IncompatibleCarrierFormat", f"DSC slot {sid!r} must accept ['tzero_hermetic_pan']")

    pub = entry.get("public")
    if not isinstance(pub, Mapping):
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} missing public state mapping")
    extra_pub = sorted(set(pub.keys()) - _DSC2500_PUBLIC_ALLOWED_KEYS)
    if extra_pub:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} public state has unsupported key(s): {extra_pub}")
    if "device_id" in pub and pub["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"DSC device {dev_id!r} public.device_id disagrees")
    if pub.get("asset_id") not in (None, DSC2500_ASSET_ID) or pub.get("asset") not in (None, DSC2500_ASSET_ID):
        raise _fail("DeviceMismatch", f"DSC device {dev_id!r} asset disagrees with {DSC2500_ASSET_ID!r}")
    if "catalog_id" in pub and pub["catalog_id"] != DSC2500_CHEM_ID:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} catalog_id must be {DSC2500_CHEM_ID!r}")
    state = pub.get("state")
    if state != DSC2500_CUSTODY_STATE:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} state must be {DSC2500_CUSTODY_STATE!r} in custody mode")
    cell_lid_open = pub.get("cell_lid_open")
    if type(cell_lid_open) is not bool:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} public.cell_lid_open must be a boolean")
    if "world_id" in pub and pub["world_id"] is not None and world_id is not None and pub["world_id"] != world_id:
        raise _fail("SessionIdentityMismatch", f"DSC device {dev_id!r} world_id disagrees with snapshot world_id")
    pending = pub.get("pending_confirmation_slots")
    if not isinstance(pending, (list, tuple)) or len(pending) != 0:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} holds pending confirmation slot(s)")

    raw_confirmed = pub.get("confirmed_positions")
    if not isinstance(raw_confirmed, Mapping) or set(raw_confirmed.keys()) != DSC2500_SLOT_ID_SET:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} confirmed_positions must cover sample_cell/reference_cell")
    occupied_from_confirmed: dict[str, str] = {}
    seen: set[str] = set()
    for sid in DSC2500_SLOT_IDS:
        val = raw_confirmed[sid]
        if val is None:
            continue
        cid = _require_str(val, field=f"devices.{dev_id}.public.confirmed_positions[{sid!r}]", error_id="InvalidSnapshot")
        if cid in seen:
            raise _fail("DuplicateCarrier", f"DSC device {dev_id!r} claims carrier {cid!r} in both furnace seats")
        seen.add(cid)
        occupied_from_confirmed[sid] = cid

    raw_occupied = pub.get("occupied_positions")
    if not isinstance(raw_occupied, Mapping) or dict(raw_occupied) != occupied_from_confirmed:
        raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} occupied_positions disagrees with confirmed_positions")

    raw_cell = pub.get("cell")
    if isinstance(raw_cell, Mapping):
        if raw_cell.get("sample_pan_id") != raw_confirmed["sample_cell"] or raw_cell.get("reference_pan_id") != raw_confirmed["reference_cell"]:
            raise _fail("InvalidSnapshot", f"DSC device {dev_id!r} public.cell disagrees with confirmed_positions")

    return occupied_from_confirmed, cell_lid_open, state


def validate_dsc2500_public_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    dsc2500_empty_custody: bool | None = None,
    expected_device_ids: Iterable[str] | None = None,
) -> list[str]:
    """Validate read-only ``ta_dsc2500`` custody invariants on a public ``LabWorld.inspect()`` snapshot."""
    if not isinstance(world_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot must be a mapping")
    raw_devices = world_inspect.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, Mapping):
            raise _fail("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
        scan_dsc2500_forbidden_device_keys(raw_devices, "world_inspect.devices", include_domain_keys=False)

    raw_pub_meta = world_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "world_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "dsc2500_empty_custody" in raw_pub_meta:
        inspect_enabled = raw_pub_meta["dsc2500_empty_custody"]
        if type(inspect_enabled) is not bool:
            raise _fail("InvalidSnapshot", "world_inspect.public_meta.dsc2500_empty_custody must be a boolean")
    else:
        inspect_enabled = None

    discovered = sorted(
        _require_str(k, field="world_inspect.devices key", error_id="InvalidSnapshot")
        for k, v in (raw_devices or {}).items()
        if _entry_is_dsc2500(v)
    )
    if dsc2500_empty_custody is False and discovered:
        raise _fail("UnsupportedLayout", f"ta_dsc2500 device(s) {discovered!r} require dsc2500_empty_custody=true")
    if dsc2500_empty_custody is True and inspect_enabled is False:
        raise _fail("UnsupportedLayout", "Snapshot public_meta.dsc2500_empty_custody disagrees with session opt-in")

    target_ids = sorted(set(expected_device_ids)) if expected_device_ids is not None else discovered
    if not target_ids:
        return []
    if discovered != target_ids:
        raise _fail("DeviceMismatch", f"Snapshot ta_dsc2500 devices {discovered!r} disagree with expected {target_ids!r}")

    scan_dsc2500_forbidden_device_keys(raw_pub_meta, "world_inspect.public_meta", include_domain_keys=True)
    world_id = world_inspect.get("world_id") if type(world_inspect.get("world_id")) is str else None
    raw_slots = world_inspect.get("slots")
    raw_carriers = world_inspect.get("carriers")
    if not isinstance(raw_slots, Mapping) or not isinstance(raw_carriers, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot missing slots or carriers mapping")

    occupied_by_carrier: dict[str, tuple[str, str]] = {}
    for dev_id in target_ids:
        occ_map, _lid_open, _state = _validate_single_dsc2500_device_snapshot(dev_id, raw_devices[dev_id], world_id=world_id)
        dev_slots = raw_slots.get(dev_id)
        if not isinstance(dev_slots, Mapping) or set(dev_slots.keys()) != DSC2500_SLOT_ID_SET:
            raise _fail("InvalidSnapshot", f"Snapshot slots[{dev_id!r}] must contain exact sample_cell/reference_cell")
        for sid in DSC2500_SLOT_IDS:
            se = dev_slots[sid]
            if not isinstance(se, Mapping):
                raise _fail("InvalidSnapshot", f"DSC slot {dev_id}.{sid} must be a mapping")
            extra_s = sorted(set(se.keys()) - _DSC2500_WORLD_SLOT_ALLOWED_KEYS)
            if extra_s:
                raise _fail("ForbiddenSnapshotKey", f"DSC slot {dev_id}.{sid} has unsupported key(s): {extra_s}")
            for lk in _DSC2500_NON_CONFIRMED_LOCK_KEYS:
                if se.get(lk) is not None:
                    raise _fail("InvalidSnapshot", f"DSC slot {dev_id}.{sid} holds non-confirmed lock {lk!r}")
            occ = se.get("occupant")
            if occ != occ_map.get(sid):
                raise _fail("InvalidSnapshot", f"DSC slot {dev_id}.{sid} occupant disagrees with device confirmed_positions")
            if isinstance(occ, str):
                if occ in occupied_by_carrier:
                    raise _fail("DuplicateCarrier", f"Pan {occ!r} occupies multiple DSC seats")
                occupied_by_carrier[occ] = (dev_id, sid)
                centry = raw_carriers.get(occ)
                if not isinstance(centry, Mapping) or centry.get("format") != DSC2500_PAN_FORMAT:
                    raise _fail("IncompatibleCarrierFormat", f"Carrier {occ!r} seated in DSC must be tzero_hermetic_pan")

    for cid, centry in sorted(raw_carriers.items()):
        if not isinstance(centry, Mapping):
            continue
        if cid in occupied_by_carrier or centry.get("format") == DSC2500_PAN_FORMAT:
            for bk in sorted(_FORBIDDEN_CARRIER_LIQUID_KEYS):
                if bk in centry:
                    raise _fail("ForbiddenSnapshotKey", f"DSC pan carrier {cid!r} leaks forbidden key {bk!r}")
            scan_dsc2500_forbidden_device_keys(centry, f"world_inspect.carriers[{cid!r}]", include_domain_keys=True)

    for jkey in ("active_jobs", "terminal_jobs"):
        jobs = world_inspect.get(jkey)
        entries = list(jobs.values()) if isinstance(jobs, Mapping) else (list(jobs) if isinstance(jobs, (list, tuple)) else [])
        for job in entries:
            if isinstance(job, Mapping) and (job.get("device_id") in target_ids or job.get("device") in target_ids):
                raise _fail("InvalidSnapshot", f"Custody-only ta_dsc2500 cannot own jobs in {jkey}")

    return target_ids


def validate_dsc2500_projected_scene(
    projected_scene: Mapping[str, Any],
    dsc_device_ids: Iterable[str],
) -> None:
    """Assert projected scene has zero DSC 3D ports, neutral bench pan placeholders, and 2 unmapped furnace seats."""
    dset = set(dsc_device_ids)
    if not dset:
        return
    ws = projected_scene.get("world_stage")
    if not isinstance(ws, Mapping):
        raise _fail("InvalidSnapshot", "Projected scene missing world_stage")
    for port_id, port in (ws.get("ports") or {}).items():
        if isinstance(port, Mapping) and (
            port.get("device") in dset or port.get("device_mesh_node") in DSC2500_FORBIDDEN_PROP_NODE_SET
        ):
            raise _fail("UnmeasuredSlotMapping", f"Projected world_stage forbids ta_dsc2500 port {port_id!r}")

    stage_cids: set[str] = set()
    for cid, carrier in (ws.get("carriers") or {}).items():
        if not isinstance(carrier, Mapping):
            continue
        stage_cids.add(str(cid))
        visual = carrier.get("visual")
        if carrier.get("format") == DSC2500_PAN_FORMAT:
            if not isinstance(visual, Mapping) or visual.get("kind") != "placeholder":
                raise _fail("IncompatibleCarrierFormat", f"Bench pan {cid!r} must use neutral placeholder visual only")

    by_dev: dict[str, list[str]] = {d: [] for d in dset}
    for entry in ws.get("unmapped_slots") or ():
        if not isinstance(entry, Mapping):
            continue
        slot = entry.get("slot")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in dset:
            occ = entry.get("carrier_id")
            if isinstance(occ, str) and occ in stage_cids:
                raise _fail("DuplicateCarrier", f"Pan {occ!r} appears both on stage and in unmapped DSC slot")
            by_dev[slot[0]].append(str(slot[1]))
    for dev_id in sorted(dset):
        if set(by_dev[dev_id]) != DSC2500_SLOT_ID_SET or len(by_dev[dev_id]) != DSC2500_SLOT_COUNT:
            raise _fail("InvalidSnapshot", f"Projected unmapped_slots for {dev_id!r} must cover exact sample_cell/reference_cell")


def project_dsc2500_world_stage(
    world_inspect: Mapping[str, Any],
    *,
    device_ids: Iterable[str] | None = None,
    bench_slot_port_map: Mapping[tuple[str, str], PanelPortSpec] | None = None,
    dsc2500_empty_custody: bool | None = None,
) -> dict[str, Any]:
    """Read-only public slot projection bridge for ``ta_dsc2500`` on ``LabWorld``."""
    target_ids = validate_dsc2500_public_snapshot(
        world_inspect,
        dsc2500_empty_custody=dsc2500_empty_custody,
        expected_device_ids=device_ids,
    )
    slot_port_map: dict[tuple[str, str], PanelPortSpec] = dict(bench_slot_port_map or {})
    internal_meshes = {dev_id: DSC2500_INTERNAL_MESHES for dev_id in target_ids}
    validate_dsc2500_layout_isolation(
        target_ids,
        slot_port_map=slot_port_map,
        raw_ports={},
        carrier_models={},
        device_internal_meshes=internal_meshes,
    )
    binding = WorldPanelStageBinding(
        slot_port_map=slot_port_map,
        carrier_models={},
        device_internal_meshes=internal_meshes,
        layout_id="ta_dsc2500_readonly_custody_v1",
    )
    world_stage = project_world_inspect_to_panel_stage(
        world_inspect,
        binding,
        unmapped_policy="report",
        require_carrier_model=False,
    )
    public_devices: dict[str, dict[str, Any]] = {}
    for dev_id in target_ids:
        pub = world_inspect["devices"][dev_id]["public"]
        public_devices[dev_id] = {
            "asset_id": DSC2500_ASSET_ID,
            "catalog_id": DSC2500_CHEM_ID,
            "state": pub["state"],
            "cell_lid_open": bool(pub["cell_lid_open"]),
            "confirmed_positions": dict(pub["confirmed_positions"]),
            "unmapped_logical_slots": list(DSC2500_SLOT_IDS),
            "hidden_showcase_nodes": list(DSC2500_HIDDEN_SHOWCASE_NODES),
            "bench_visual_policy": DSC2500_BENCH_VISUAL_POLICY,
        }
    projected = {"world_stage": world_stage, "dsc2500_devices": public_devices}
    validate_dsc2500_projected_scene(projected, target_ids)
    return projected


__all__ = [
    "DSC2500_ACCEPTED_FORMATS",
    "DSC2500_ACCESS_FIELD",
    "DSC2500_ASSET_ID",
    "DSC2500_AUTOLID_NODES",
    "DSC2500_BAKED_FURNACE_PAN_NODES",
    "DSC2500_BAKED_TRAY_PAN_NODES",
    "DSC2500_BENCH_VISUAL_POLICY",
    "DSC2500_CHEM_ID",
    "DSC2500_CUSTODY_STATE",
    "DSC2500_FAMILY",
    "DSC2500_FORBIDDEN_METADATA_KEYS",
    "DSC2500_FORBIDDEN_PROP_NODE_SET",
    "DSC2500_HANDOFF_MODE",
    "DSC2500_HIDDEN_SHOWCASE_NODES",
    "DSC2500_HIDDEN_SHOWCASE_NODE_SET",
    "DSC2500_INSPECTION_MODEL_BYTES",
    "DSC2500_INSPECTION_MODEL_SHA256",
    "DSC2500_INSPECTION_MODEL_URL",
    "DSC2500_INTERNAL_MESHES",
    "DSC2500_NATIVE_UP_AXIS",
    "DSC2500_PAN_FORMAT",
    "DSC2500_PREVIEW_LABWARE_NODE",
    "DSC2500_SLOT_COUNT",
    "DSC2500_SLOT_IDS",
    "DSC2500_SLOT_ID_SET",
    "DSC2500_SOURCE_MODEL_BYTES",
    "DSC2500_SOURCE_MODEL_SHA256",
    "DSC2500_SOURCE_MODEL_URL",
    "DSC2500_TRUTH_FORBIDDEN_KEYS",
    "WorldDSC2500Adapter",
    "canonical_dsc2500_empty_custody_descriptor",
    "dsc2500_custody_enabled",
    "extract_dsc2500_device_public_metadata",
    "is_dsc2500_inspection_model_url",
    "is_dsc2500_model_url",
    "project_dsc2500_world_stage",
    "resolve_dsc2500_custody_view",
    "scan_dsc2500_forbidden_device_keys",
    "validate_dsc2500_layout_device",
    "validate_dsc2500_layout_isolation",
    "validate_dsc2500_projected_scene",
    "validate_dsc2500_public_snapshot",
    "validate_dsc2500_session_opt_in",
]
