"""Read-only empty-vial custody panel contract for formal ``agilent_hplc1260`` sessions.

Provides the pinned Y-up chassis GLB witness (referencing
``docs/evidence/unified_lab_world_phase3/hplc1260_empty_vial_panel_anchor.md``),
independent ``vial_2ml`` GLB contract (``vial_2ml_asset.md``), permanent
15-node internal-mesh locking, triple-match opt-in guards, and shared
registration/per-frame public-snapshot validation consumed by both in-process
and cross-process formal unified ``Session`` panel paths in
``world_panel_session.py``.

Design invariants:
1. Opt-in only: enabled strictly when ``[public].hplc1260_empty_custody = true``
   is active on a formal unified ``LabWorld`` session hosting one or more real
   ``WorldHPLC1260Adapter`` instances (``official_ops=False``).
2. Chassis-only Y-up GLB placement with hidden showcase prop: reuses
   ``models/agilent_hplc1260.glb`` (native Y-up, pinned SHA-256
   and byte size) placed strictly from explicit panel layout coordinates, keeps
   ``preview_labware_node = "hplc1260__sample_vial"`` so ``scene.js`` hides the
   oversized showcase prop, strips all operational door/inspection bindings,
   and locks all 15 structural internal meshes in ``device_internal_meshes``.
3. Logical unmapped 132 tray slots only: slots ``"1"``..``"132"`` remain
   unmapped logical slots (``0 / 132`` mapped, ``132 / 132`` unmapped). Empty
   ``vial_2ml`` carriers render on mapped bench ports using the independent
   registered GLB ``models/vial-2ml.glb`` (node ``vial_2ml``); when
   seated in any unmapped HPLC tray slot they expose only confirmed slot
   custody and unmapped-slot notice, and re-appear on bench once unloaded.
4. Strictly read-only empty custody: rejects showcase-vial spoofing, unmeasured
   slot coordinates, cross-device carrier templates, hidden/truth keys, liquid
   contents, analytical/oven/trajectory fields, and device action controls.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from labdojo.cli.unified_hplc1260_custody import (
    HPLC1260_ACCEPTED_FORMATS,
    HPLC1260_ASSET_ID,
    HPLC1260_FAMILY,
    HPLC1260_HANDOFF_MODE,
    HPLC1260_SLOT_COUNT,
    HPLC1260_SLOT_IDS,
    WorldHPLC1260Adapter,
    hplc1260_custody_enabled,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError
from labdojo.interfaces.panel_views import normalize_panel_model_url as _normalize_model_url
from labdojo.simulator.world_hplc1260_adapter import HPLC1260_CHEM_ID


HPLC1260_MODEL_URL: str = "models/agilent_hplc1260.glb"
HPLC1260_MODEL_SHA256: str = "93c2d8956eea4a8424ee9b1957cc601a135f32104ccc51be0bab1f9d71ecfe93"
HPLC1260_MODEL_BYTES: int = 1975704
# The finish update in 8e6fba9c preserved the chassis geometry and motion.
_HPLC1260_CHASSIS_REVISIONS = (
    (HPLC1260_MODEL_SHA256, HPLC1260_MODEL_BYTES),
    ("f7e46d383e82093a138753205ac8fef33dc32e0e8d626d8c894d3050f5107242", 1975504),
)
HPLC1260_NATIVE_UP_AXIS: str = "Y"
HPLC1260_PREVIEW_LABWARE_NODE: str = "hplc1260__sample_vial"
HPLC1260_CUSTODY_STATE: str = "idle"
HPLC1260_SLOT_ID_SET: frozenset[str] = frozenset(HPLC1260_SLOT_IDS)

VIAL_2ML_FORMAT: str = "vial_2ml"
VIAL_2ML_ASSET_KEY: str = "labware_vial_2ml"
VIAL_2ML_MODEL_URL: str = "models/vial-2ml.glb"
VIAL_2ML_MODEL_NODE: str = "vial_2ml"
VIAL_2ML_MODEL_SHA256: str = "98f4ce2ca7a375a8538ce4c8889be01042103c0df1523e177369da07cead43eb"
VIAL_2ML_MODEL_BYTES: int = 700252
VIAL_2ML_NATIVE_UP_AXIS: str = "Y"

HPLC1260_INTERNAL_MESHES: tuple[str, ...] = (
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
)

HPLC1260_TRUTH_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "armed_faults",
    "chromatogram",
    "column_oven_slot",
    "column_temp_c",
    "detector_wavelength_nm",
    "flow_rate_ml_min",
    "injection_volume_ul",
    "lc_sequence",
    "mobile_phase",
    "oven_slot",
    "oven_target_c",
    "oven_temp_c",
    "peaks",
    "pressure_bar",
    "retention_time_min",
    "sequence_runs",
    "sequence_table",
    "trajectories",
    "trajectory",
})

HPLC1260_FORBIDDEN_METADATA_KEYS: frozenset[str] = HPLC1260_TRUTH_FORBIDDEN_KEYS | frozenset({
    "absorbance_mau",
    "acquisition",
    "analyte",
    "analytes",
    "components",
    "gradient",
    "hardware_endpoint",
    "hidden_meta",
    "hidden_state",
    "injections",
    "real_hardware",
    "sample_id",
    "samples",
    "vial_contents",
    "wells",
})

_HPLC1260_FORBIDDEN_ACCESS_KEYS: frozenset[str] = frozenset({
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
})

_HPLC1260_LAYOUT_DEVICE_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_HPLC1260_EMPTY_CUSTODY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "mode",
    "showcase_vial_hidden",
    "slot_count",
    "slot_range",
    "state",
    "unmapped_logical_slots",
})

_HPLC1260_DEVICE_ENTRY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "device_id",
    "public",
    "slot_capabilities",
    "slots",
})

_HPLC1260_SLOT_CAP_ALLOWED_KEYS: frozenset[str] = frozenset({
    "access_field",
    "accepted_formats",
    "allow_unload_while_faulted",
    "allow_while_running",
    "description",
    "require_access_open",
    "slot_id",
})

_HPLC1260_PUBLIC_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "asset",
    "asset_id",
    "attached",
    "catalog_id",
    "device_id",
    "display_name",
    "label",
    "occupied_positions",
    "positions",
    "public_meta",
    "slot_count",
    "slot_range",
    "state",
    "world_id",
})

_HPLC1260_WORLD_SLOT_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_HPLC1260_NON_CONFIRMED_LOCK_KEYS: tuple[str, ...] = (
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
    "tray_node",
    "workcell_access_node",
    "workcell_state_bindings",
})

_FORBIDDEN_CARRIER_LIQUID_KEYS: frozenset[str] = frozenset({
    "components",
    "hidden_meta",
    "hidden_state",
    "sample_id",
    "samples",
    "true_concentration_mg_l",
    "true_volume_ul",
    "vial_contents",
    "wells",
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


def is_hplc_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` resolves to the ``agilent_hplc1260`` chassis GLB."""
    return _normalize_model_url(model_path) == HPLC1260_MODEL_URL


def resolve_hplc_custody_view(base_view: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the strictly static Y-up custody view for ``agilent_hplc1260``.

    Keeps ``preview_labware_node = "hplc1260__sample_vial"`` so ``scene.js``
    hides the oversized static showcase prop in workcell mode, while omitting
    all operational door/inspection/state-binding controls.
    """
    view: dict[str, Any] = {
        "model": HPLC1260_MODEL_URL,
        "up_axis": HPLC1260_NATIVE_UP_AXIS,
        "preview_labware_node": HPLC1260_PREVIEW_LABWARE_NODE,
    }
    if isinstance(base_view, Mapping):
        for key in ("catalog_id", "display_name", "source_url"):
            val = base_view.get(key)
            if type(val) is str and val.strip():
                view[key] = val.strip()
    return view


def canonical_hplc_empty_custody_descriptor() -> dict[str, Any]:
    """Return the minimal public read-only descriptor attached to an HPLC layout device."""
    return {
        "mode": HPLC1260_HANDOFF_MODE,
        "state": HPLC1260_CUSTODY_STATE,
        "slot_count": HPLC1260_SLOT_COUNT,
        "slot_range": [HPLC1260_SLOT_IDS[0], HPLC1260_SLOT_IDS[-1]],
        "accepted_formats": list(HPLC1260_ACCEPTED_FORMATS),
        "unmapped_logical_slots": True,
        "showcase_vial_hidden": True,
    }


def scan_hplc_forbidden_device_keys(value: Any, path: str, *, include_domain_keys: bool = False) -> None:
    """Reject HPLC hidden/analytical/oven/trajectory keys inside a payload."""
    forbidden = (
        HPLC1260_FORBIDDEN_METADATA_KEYS | _HPLC1260_FORBIDDEN_ACCESS_KEYS
        if include_domain_keys
        else HPLC1260_TRUTH_FORBIDDEN_KEYS
    )
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in forbidden:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden non-public HPLC key {key!r} inside {path}",
                )
            scan_hplc_forbidden_device_keys(nested, f"{path}.{key}", include_domain_keys=include_domain_keys)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_hplc_forbidden_device_keys(item, f"{path}[{idx}]", include_domain_keys=include_domain_keys)


def _entry_is_hplc(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    return pub.get("asset_id") == HPLC1260_ASSET_ID or pub.get("asset") == HPLC1260_ASSET_ID


def extract_hplc_device_public_metadata(
    dev_id: str,
    cap: Any,
    adapter: Any,
    *,
    hplc1260_empty_custody: bool,
) -> dict[str, Any]:
    """Extract strictly public metadata for a live ``WorldHPLC1260Adapter`` when opted in."""
    if not hplc1260_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_id!r} requires explicit [public].hplc1260_empty_custody = true",
        )
    if not isinstance(adapter, WorldHPLC1260Adapter) or getattr(cap, "asset", None) != HPLC1260_ASSET_ID:
        raise _fail(
            "UnsupportedLayout",
            f"Device {dev_id!r} does not host a compatible WorldHPLC1260Adapter",
        )
    if bool(getattr(cap, "official_ops", False)):
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_id!r} does not support official_ops=true in empty custody panel binding",
        )
    if getattr(cap, "handoff_mode", None) != HPLC1260_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_id!r} must use handoff_mode={HPLC1260_HANDOFF_MODE!r}",
        )
    if tuple(getattr(cap, "capabilities", ())) != ():
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_id!r} must expose strictly empty operational capabilities",
        )
    if adapter.state != HPLC1260_CUSTODY_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"agilent_hplc1260 device {dev_id!r} state must be {HPLC1260_CUSTODY_STATE!r}",
        )
    if tuple(adapter.position_names()) != HPLC1260_SLOT_IDS:
        raise _fail(
            "InvalidSnapshot",
            f"agilent_hplc1260 device {dev_id!r} slots must equal '1'..'132'",
        )
    if tuple(adapter.accepted_formats) != HPLC1260_ACCEPTED_FORMATS:
        raise _fail(
            "IncompatibleCarrierFormat",
            f"agilent_hplc1260 device {dev_id!r} accepted_formats must equal {list(HPLC1260_ACCEPTED_FORMATS)!r}",
        )
    return {
        "asset": HPLC1260_ASSET_ID,
        "official_ops": False,
        "adapter_kind": HPLC1260_ASSET_ID,
        "handoff_mode": HPLC1260_HANDOFF_MODE,
        "internal_meshes": list(HPLC1260_INTERNAL_MESHES),
        "measured_slots": [],
        "measured_stage_anchors": [],
        "logical_slot_count": HPLC1260_SLOT_COUNT,
        "logical_slot_range": [HPLC1260_SLOT_IDS[0], HPLC1260_SLOT_IDS[-1]],
    }


def validate_hplc_session_opt_in(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
) -> bool:
    """Validate and cross-check the formal ``hplc1260_empty_custody`` opt-in flag."""
    if "hplc1260_empty_custody" in metadata:
        raw_flag = metadata["hplc1260_empty_custody"]
        if type(raw_flag) is not bool:
            raise _fail("InvalidSnapshot", "Session metadata hplc1260_empty_custody must be a boolean")
        enabled = raw_flag
    else:
        enabled = False

    raw_pub_meta = initial_inspect.get("public_meta")
    if raw_pub_meta is not None:
        if not isinstance(raw_pub_meta, Mapping):
            raise _fail("InvalidSnapshot", "initial_inspect['public_meta'] must be a mapping or None")
        if "hplc1260_empty_custody" in raw_pub_meta and type(raw_pub_meta["hplc1260_empty_custody"]) is not bool:
            raise _fail("InvalidSnapshot", "initial_inspect.public_meta.hplc1260_empty_custody must be a boolean")
        inspect_enabled = bool(raw_pub_meta.get("hplc1260_empty_custody", False))
        if inspect_enabled != enabled:
            raise _fail(
                "UnsupportedLayout",
                "Session metadata hplc1260_empty_custody disagrees with initial public world snapshot",
            )
    elif enabled:
        raise _fail(
            "UnsupportedLayout",
            "hplc1260_empty_custody=true requires matching public_meta.hplc1260_empty_custody in initial snapshot",
        )
    return enabled


def parse_hplc_device_metadata(
    dev_name: str,
    raw_dev: Mapping[str, Any],
    internal_tuple: tuple[str, ...],
    *,
    official_ops: bool,
    hplc1260_empty_custody: bool,
) -> None:
    """Validate public metadata for one hosted read-only ``agilent_hplc1260`` custody device."""
    if not hplc1260_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_name!r} requires explicit [public].hplc1260_empty_custody = true",
        )
    if official_ops:
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_name!r} cannot enable official_ops=true in empty custody panel binding",
        )
    handoff_mode = raw_dev.get("handoff_mode")
    if handoff_mode is not None and handoff_mode != HPLC1260_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"agilent_hplc1260 device {dev_name!r} handoff_mode must be {HPLC1260_HANDOFF_MODE!r}",
        )
    raw_measured = raw_dev.get("measured_slots")
    if not isinstance(raw_measured, (list, tuple)) or len(raw_measured) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"agilent_hplc1260 device {dev_name!r} must declare empty measured_slots (132 unmapped logical slots only)",
        )
    raw_anchors = raw_dev.get("measured_stage_anchors", [])
    if not isinstance(raw_anchors, (list, tuple)) or len(raw_anchors) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"agilent_hplc1260 device {dev_name!r} must declare empty measured_stage_anchors",
        )
    missing_internal = sorted(set(HPLC1260_INTERNAL_MESHES) - set(internal_tuple))
    if missing_internal:
        raise _fail(
            "DuplicateInternalMesh",
            f"agilent_hplc1260 device {dev_name!r} metadata missing permanent internal meshes {missing_internal}",
        )
    slot_count = raw_dev.get("logical_slot_count")
    if type(slot_count) is not int or slot_count != HPLC1260_SLOT_COUNT:
        raise _fail(
            "InvalidSnapshot",
            f"agilent_hplc1260 device {dev_name!r} logical_slot_count must equal {HPLC1260_SLOT_COUNT}",
        )
    slot_range = raw_dev.get("logical_slot_range")
    if not isinstance(slot_range, (list, tuple)) or list(slot_range) != [HPLC1260_SLOT_IDS[0], HPLC1260_SLOT_IDS[-1]]:
        raise _fail(
            "InvalidSnapshot",
            f"agilent_hplc1260 device {dev_name!r} logical_slot_range must equal ['1', '132']",
        )


def _validate_hplc_empty_custody_descriptor(raw: Any, field: str) -> None:
    if not isinstance(raw, Mapping):
        raise _fail("InvalidPortSpec", f"{field} must be a mapping")
    scan_hplc_forbidden_device_keys(raw, field, include_domain_keys=True)
    extra = sorted(set(raw.keys()) - _HPLC1260_EMPTY_CUSTODY_ALLOWED_KEYS)
    if extra:
        raise _fail("InvalidPortSpec", f"{field} contains unsupported key(s): {extra}")
    if "mode" in raw and raw["mode"] != HPLC1260_HANDOFF_MODE:
        raise _fail("InvalidPortSpec", f"{field}.mode must be {HPLC1260_HANDOFF_MODE!r}")
    if "state" in raw and raw["state"] != HPLC1260_CUSTODY_STATE:
        raise _fail("InvalidPortSpec", f"{field}.state must be {HPLC1260_CUSTODY_STATE!r}")
    if "slot_count" in raw and (type(raw["slot_count"]) is not int or raw["slot_count"] != HPLC1260_SLOT_COUNT):
        raise _fail("InvalidPortSpec", f"{field}.slot_count must be {HPLC1260_SLOT_COUNT}")
    if "slot_range" in raw:
        sr = raw["slot_range"]
        if not isinstance(sr, (list, tuple)) or list(sr) != [HPLC1260_SLOT_IDS[0], HPLC1260_SLOT_IDS[-1]]:
            raise _fail("InvalidPortSpec", f"{field}.slot_range must equal ['1', '132']")
    if "accepted_formats" in raw:
        af = raw["accepted_formats"]
        if not isinstance(af, (list, tuple)) or list(af) != list(HPLC1260_ACCEPTED_FORMATS):
            raise _fail("IncompatibleCarrierFormat", f"{field}.accepted_formats must equal {list(HPLC1260_ACCEPTED_FORMATS)!r}")
    if "unmapped_logical_slots" in raw and raw["unmapped_logical_slots"] is not True:
        raise _fail("InvalidPortSpec", f"{field}.unmapped_logical_slots must be true")
    if "showcase_vial_hidden" in raw and raw["showcase_vial_hidden"] is not True:
        raise _fail("InvalidPortSpec", f"{field}.showcase_vial_hidden must be true")


def validate_hplc_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
    *,
    cli_mode: str | None = None,
) -> None:
    """Validate explicit panel layout device declaration for read-only ``agilent_hplc1260`` custody."""
    if cli_mode is not None:
        raise _fail(
            "UnsupportedLayout",
            f"layout.devices[{dev_id!r}] ({HPLC1260_ASSET_ID}) does not support cli_mode={cli_mode!r}",
        )
    scan_hplc_forbidden_device_keys(raw_dev_cfg, f"layout.devices[{dev_id!r}]", include_domain_keys=True)
    extra_keys = sorted(set(raw_dev_cfg.keys()) - _HPLC1260_LAYOUT_DEVICE_ALLOWED_KEYS)
    if extra_keys:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] contains unsupported HPLC field(s): {extra_keys}",
        )
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    if _normalize_model_url(view_out.get("model")) != HPLC1260_MODEL_URL:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] model must resolve to {HPLC1260_MODEL_URL!r}",
        )
    if view_out.get("up_axis") != HPLC1260_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"layout.devices[{dev_id!r}] view up_axis must remain native {HPLC1260_NATIVE_UP_AXIS}-up",
        )
    if view_out.get("preview_labware_node") != HPLC1260_PREVIEW_LABWARE_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}].view.preview_labware_node must remain {HPLC1260_PREVIEW_LABWARE_NODE!r} so scene.js hides the showcase vial",
        )
    for bad_view_key in sorted(_FORBIDDEN_VIEW_KEYS):
        if bad_view_key in view_out:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view forbids operational binding key {bad_view_key!r}",
            )
    raw_supplied_view = raw_dev_cfg.get("view")
    if isinstance(raw_supplied_view, Mapping):
        if "preview_labware_node" in raw_supplied_view and raw_supplied_view["preview_labware_node"] != HPLC1260_PREVIEW_LABWARE_NODE:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view.preview_labware_node must remain {HPLC1260_PREVIEW_LABWARE_NODE!r}",
            )
        for bad_view_key in sorted(_FORBIDDEN_VIEW_KEYS):
            if bad_view_key in raw_supplied_view:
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
            if axis_val != HPLC1260_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.devices[{dev_id!r}].{axis_field} must be {HPLC1260_NATIVE_UP_AXIS!r}",
                )
    if "empty_custody" in raw_dev_cfg and raw_dev_cfg["empty_custody"] is not None:
        _validate_hplc_empty_custody_descriptor(
            raw_dev_cfg["empty_custody"],
            f"layout.devices[{dev_id!r}].empty_custody",
        )
    if "model_key" in raw_dev_cfg and raw_dev_cfg["model_key"] is not None:
        mk = _require_str(raw_dev_cfg["model_key"], field=f"layout.devices[{dev_id!r}].model_key")
        model_info = raw_models.get(mk)
        if not isinstance(model_info, Mapping):
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}] references unknown model_key {mk!r}",
            )
        if _normalize_model_url(model_info.get("path")) != HPLC1260_MODEL_URL:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].path disagrees with {HPLC1260_MODEL_URL!r}",
            )
        if "asset_id" in model_info and model_info["asset_id"] != HPLC1260_ASSET_ID:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].asset_id disagrees with {HPLC1260_ASSET_ID!r}",
            )
        for axis_key in ("native_up_axis", "up_axis"):
            if axis_key in model_info and model_info[axis_key] != HPLC1260_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.models[{mk!r}].{axis_key} must be {HPLC1260_NATIVE_UP_AXIS!r}",
                )
        matching_sizes = [
            size for digest, size in _HPLC1260_CHASSIS_REVISIONS
            if model_info.get("sha256", digest) == digest
        ]
        if not matching_sizes:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].sha256 disagrees with pinned agilent_hplc1260 chassis digest",
            )
        if "bytes" in model_info and (type(model_info["bytes"]) is not int or model_info["bytes"] not in matching_sizes):
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].bytes disagrees with pinned agilent_hplc1260 chassis size",
            )


def validate_hplc_layout_isolation(
    hplc_device_ids: Iterable[str],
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
    """Enforce zero forged HPLC ports, zero showcase-vial/chassis carrier templates, and locked internal meshes."""
    hset = set(hplc_device_ids)
    if not hset:
        return

    for dev_id in sorted(hset):
        declared = set(device_internal_meshes.get(dev_id, ()))
        missing = sorted(set(HPLC1260_INTERNAL_MESHES) - declared)
        if missing:
            raise _fail(
                "DuplicateInternalMesh",
                f"Explicit panel layout must lock internal meshes {missing} for device {dev_id!r}",
            )

    for slot_key, spec in sorted(slot_port_map.items()):
        owner, _sid = slot_key
        if owner in hset or getattr(spec, "device", None) in hset:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only HPLC custody forbids mapping logical tray slot {list(slot_key)!r} to a 3D panel port",
            )
        if getattr(spec, "device_mesh_node", None) == HPLC1260_PREVIEW_LABWARE_NODE:
            raise _fail(
                "InvalidPortSpec",
                f"Slot {list(slot_key)!r} cannot bind static showcase prop {HPLC1260_PREVIEW_LABWARE_NODE!r}",
            )

    for slot_key, geom in sorted(geom_by_slot.items()):
        if slot_key[0] in hset or (isinstance(geom, Mapping) and geom.get("bound_to_device") in hset):
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only HPLC custody forbids geometry_binding on {list(slot_key)!r}",
            )

    for raw_port_id, raw_port in sorted(raw_ports.items()):
        if type(raw_port_id) is str:
            for dev_id in sorted(hset):
                if raw_port_id == dev_id or raw_port_id.startswith(f"{dev_id}."):
                    raise _fail(
                        "UnmeasuredSlotMapping",
                        f"Read-only HPLC custody forbids forged layout port {raw_port_id!r}",
                    )
        if isinstance(raw_port, Mapping):
            if raw_port.get("device") in hset:
                raise _fail(
                    "UnmeasuredSlotMapping",
                    f"Read-only HPLC custody forbids layout port {raw_port_id!r} bound to device {raw_port.get('device')!r}",
                )
            if raw_port.get("device_mesh_node") == HPLC1260_PREVIEW_LABWARE_NODE:
                raise _fail(
                    "InvalidPortSpec",
                    f"layout.ports[{raw_port_id!r}] cannot bind static showcase prop {HPLC1260_PREVIEW_LABWARE_NODE!r}",
                )

    for fmt, ref in sorted(carrier_models.items()):
        if not isinstance(ref, Mapping):
            continue
        dev = ref.get("device")
        node = ref.get("node")
        if dev in hset or node == HPLC1260_PREVIEW_LABWARE_NODE:
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot borrow static showcase prop or HPLC chassis as a carrier template",
            )
        if is_hplc_model_url(ref.get("model")):
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot bind agilent_hplc1260 chassis GLB as a carrier template",
            )
        if fmt == VIAL_2ML_FORMAT and (dev != VIAL_2ML_ASSET_KEY or node != VIAL_2ML_MODEL_NODE):
            raise _fail(
                "IncompatibleCarrierFormat" if dev != VIAL_2ML_ASSET_KEY and dev in ("labware_stability_vial", "labware_sbs96_standard") else "InvalidPortSpec",
                f"carrier_models[{VIAL_2ML_FORMAT!r}] must use independent standalone asset {VIAL_2ML_ASSET_KEY!r}::{VIAL_2ML_MODEL_NODE!r}",
            )

    if isinstance(raw_carrier_assets, Mapping):
        for dev, entry in sorted(raw_carrier_assets.items()):
            if dev in hset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_assets[{dev!r}] cannot bind a carrier template to HPLC chassis",
                )
            if isinstance(entry, Mapping):
                if is_hplc_model_url(entry.get("model")) or entry.get("node") == HPLC1260_PREVIEW_LABWARE_NODE:
                    raise _fail(
                        "InvalidPortSpec",
                        f"carrier_model_assets[{dev!r}] cannot bind agilent_hplc1260 chassis or showcase prop",
                    )

    if isinstance(raw_carrier_asset_refs, Mapping):
        for dev, entry in sorted(raw_carrier_asset_refs.items()):
            if dev in hset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_asset_refs[{dev!r}] cannot bind a carrier template to HPLC chassis",
                )
            if isinstance(entry, Mapping):
                if entry.get("node") == HPLC1260_PREVIEW_LABWARE_NODE:
                    raise _fail(
                        "InvalidPortSpec",
                        f"carrier_model_asset_refs[{dev!r}] cannot bind showcase prop {HPLC1260_PREVIEW_LABWARE_NODE!r}",
                    )
                mkey = entry.get("model_key")
                model_info = raw_models.get(mkey) if type(mkey) is str else None
                if isinstance(model_info, Mapping):
                    if is_hplc_model_url(model_info.get("path")):
                        raise _fail(
                            "InvalidPortSpec",
                            f"carrier_model_asset_refs[{dev!r}] cannot bind agilent_hplc1260 chassis GLB",
                        )
                    if dev == VIAL_2ML_ASSET_KEY:
                        for axis_key in ("native_up_axis", "up_axis"):
                            if axis_key in model_info and model_info[axis_key] != VIAL_2ML_NATIVE_UP_AXIS:
                                raise _fail(
                                    "InvalidPortTransform",
                                    f"layout.models[{mkey!r}].{axis_key} must be {VIAL_2ML_NATIVE_UP_AXIS!r}",
                                )
                        if "sha256" in model_info and model_info["sha256"] != VIAL_2ML_MODEL_SHA256:
                            raise _fail(
                                "InvalidPortSpec",
                                f"layout.models[{mkey!r}].sha256 disagrees with pinned vial-2ml.glb digest",
                            )
                        if "bytes" in model_info and (type(model_info["bytes"]) is not int or model_info["bytes"] != VIAL_2ML_MODEL_BYTES):
                            raise _fail(
                                "InvalidPortSpec",
                                f"layout.models[{mkey!r}].bytes disagrees with pinned vial-2ml.glb size",
                            )


def _validate_single_hplc_device_snapshot(
    dev_id: str,
    entry: Mapping[str, Any],
    *,
    world_id: str | None,
) -> dict[str, str]:
    scan_hplc_forbidden_device_keys(entry, f"world_inspect.devices[{dev_id!r}]", include_domain_keys=True)
    extra_entry = sorted(set(entry.keys()) - _HPLC1260_DEVICE_ENTRY_ALLOWED_KEYS)
    if extra_entry:
        raise _fail(
            "InvalidSnapshot",
            f"HPLC device {dev_id!r} entry contains unsupported field(s): {extra_entry}",
        )
    if "device_id" in entry and entry["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"HPLC device entry {dev_id!r} device_id disagrees with key")
    raw_entry_slots = entry.get("slots")
    if raw_entry_slots is not None:
        if not isinstance(raw_entry_slots, (list, tuple)) or list(raw_entry_slots) != list(HPLC1260_SLOT_IDS):
            raise _fail(
                "InvalidSnapshot",
                f"HPLC device {dev_id!r} slots must equal '1'..'132'",
            )
    if "slot_capabilities" in entry and entry["slot_capabilities"] is not None:
        raw_caps = entry["slot_capabilities"]
        if not isinstance(raw_caps, Mapping) or set(raw_caps.keys()) != HPLC1260_SLOT_ID_SET:
            raise _fail(
                "InvalidSnapshot",
                f"HPLC device {dev_id!r} slot_capabilities must cover exact slots '1'..'132'",
            )
        for sid in HPLC1260_SLOT_IDS:
            cap_entry = raw_caps[sid]
            if not isinstance(cap_entry, Mapping):
                raise _fail("InvalidSnapshot", f"HPLC slot_capabilities[{dev_id!r}][{sid!r}] must be a mapping")
            extra_cap = sorted(set(cap_entry.keys()) - _HPLC1260_SLOT_CAP_ALLOWED_KEYS)
            if extra_cap:
                raise _fail("InvalidSnapshot", f"HPLC slot_capabilities[{dev_id!r}][{sid!r}] has unsupported key(s)")
            if cap_entry.get("slot_id") not in (None, sid):
                raise _fail("InvalidSnapshot", f"HPLC slot_capabilities[{dev_id!r}][{sid!r}].slot_id disagrees")
            if "require_access_open" in cap_entry and cap_entry["require_access_open"] is not False:
                raise _fail("InvalidSnapshot", f"HPLC slot_capabilities[{dev_id!r}][{sid!r}] cannot require door/access open")
            acc = cap_entry.get("accepted_formats")
            if acc is not None:
                if not isinstance(acc, (list, tuple)) or list(acc) != list(HPLC1260_ACCEPTED_FORMATS):
                    raise _fail(
                        "IncompatibleCarrierFormat",
                        f"HPLC slot_capabilities[{dev_id!r}][{sid!r}] must accept {list(HPLC1260_ACCEPTED_FORMATS)!r}",
                    )

    pub = entry.get("public")
    if not isinstance(pub, Mapping):
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} must provide a public state mapping")
    extra_pub = sorted(set(pub.keys()) - _HPLC1260_PUBLIC_ALLOWED_KEYS)
    if extra_pub:
        raise _fail(
            "InvalidSnapshot",
            f"HPLC device {dev_id!r} public state contains unsupported field(s): {extra_pub}",
        )
    if "device_id" in pub and pub["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"HPLC device {dev_id!r} public.device_id disagrees with device key")

    asset_id = pub.get("asset_id")
    asset = pub.get("asset")
    if asset_id is None and asset is None:
        raise _fail("DeviceMismatch", f"HPLC device {dev_id!r} public state missing asset_id")
    if asset_id is not None and asset_id != HPLC1260_ASSET_ID:
        raise _fail("DeviceMismatch", f"HPLC device {dev_id!r} public.asset_id disagrees with {HPLC1260_ASSET_ID!r}")
    if asset is not None and asset != HPLC1260_ASSET_ID:
        raise _fail("DeviceMismatch", f"HPLC device {dev_id!r} public.asset disagrees with {HPLC1260_ASSET_ID!r}")

    if "catalog_id" in pub and pub["catalog_id"] != HPLC1260_CHEM_ID:
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} catalog_id must be {HPLC1260_CHEM_ID!r}")
    if pub.get("state") != HPLC1260_CUSTODY_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"HPLC device {dev_id!r} state must be {HPLC1260_CUSTODY_STATE!r} in empty custody mode",
        )
    if "attached" in pub and pub["attached"] is not True:
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} must remain attached=true")
    if "world_id" in pub and pub["world_id"] is not None:
        pub_wid = _require_str(pub["world_id"], field=f"devices.{dev_id}.public.world_id", error_id="InvalidSnapshot")
        if world_id is not None and pub_wid != world_id:
            raise _fail("SessionIdentityMismatch", f"HPLC device {dev_id!r} world_id disagrees with snapshot world_id")
    if "slot_count" in pub and (type(pub["slot_count"]) is not int or pub["slot_count"] != HPLC1260_SLOT_COUNT):
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} slot_count must be {HPLC1260_SLOT_COUNT}")
    if "slot_range" in pub:
        sr = pub["slot_range"]
        if not isinstance(sr, (list, tuple)) or list(sr) != [HPLC1260_SLOT_IDS[0], HPLC1260_SLOT_IDS[-1]]:
            raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} slot_range must equal ['1', '132']")
    if "accepted_formats" in pub:
        acc_pub = pub["accepted_formats"]
        if not isinstance(acc_pub, (list, tuple)) or list(acc_pub) != list(HPLC1260_ACCEPTED_FORMATS):
            raise _fail("IncompatibleCarrierFormat", f"HPLC device {dev_id!r} public.accepted_formats must be ['vial_2ml']")
    if "public_meta" in pub and not isinstance(pub["public_meta"], Mapping):
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} public_meta must be a mapping")
    for text_field in ("label", "display_name"):
        if text_field in pub and (type(pub[text_field]) is not str or not pub[text_field].strip()):
            raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} public.{text_field} must be a non-empty string")

    raw_positions = pub.get("positions")
    if not isinstance(raw_positions, Mapping) or set(raw_positions.keys()) != HPLC1260_SLOT_ID_SET:
        raise _fail(
            "InvalidSnapshot",
            f"HPLC device {dev_id!r} public.positions must cover exact slots '1'..'132'",
        )
    occupied_from_positions: dict[str, str] = {}
    seen_carriers: set[str] = set()
    for sid in HPLC1260_SLOT_IDS:
        val = raw_positions[sid]
        if val is None:
            continue
        cid = _require_str(val, field=f"devices.{dev_id}.public.positions[{sid!r}]", error_id="InvalidSnapshot")
        if cid in seen_carriers:
            raise _fail("DuplicateCarrier", f"HPLC device {dev_id!r} positions claim carrier {cid!r} in multiple slots")
        seen_carriers.add(cid)
        occupied_from_positions[sid] = cid

    raw_occupied = pub.get("occupied_positions")
    if not isinstance(raw_occupied, Mapping):
        raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} public.occupied_positions must be a mapping")
    normalized_occupied: dict[str, str] = {}
    for raw_sid, raw_cid in raw_occupied.items():
        if raw_sid not in HPLC1260_SLOT_ID_SET:
            raise _fail("InvalidSnapshot", f"HPLC device {dev_id!r} occupied_positions contains invalid slot {raw_sid!r}")
        normalized_occupied[raw_sid] = _require_str(
            raw_cid,
            field=f"devices.{dev_id}.public.occupied_positions[{raw_sid!r}]",
            error_id="InvalidSnapshot",
        )
    if normalized_occupied != occupied_from_positions:
        raise _fail(
            "InvalidSnapshot",
            f"HPLC device {dev_id!r} occupied_positions disagrees with public.positions",
        )
    return occupied_from_positions


def _validate_single_hplc_world_slots(
    dev_id: str,
    raw_slots_by_device: Any,
    expected_occupied: Mapping[str, str],
) -> None:
    if not isinstance(raw_slots_by_device, Mapping) or dev_id not in raw_slots_by_device:
        raise _fail("InvalidSnapshot", f"Public world snapshot missing HPLC slot group {dev_id!r}")
    dev_slots = raw_slots_by_device[dev_id]
    if not isinstance(dev_slots, Mapping) or set(dev_slots.keys()) != HPLC1260_SLOT_ID_SET:
        raise _fail(
            "InvalidSnapshot",
            f"Public world snapshot slots[{dev_id!r}] must contain exact slots '1'..'132'",
        )
    for sid in HPLC1260_SLOT_IDS:
        entry = dev_slots[sid]
        if not isinstance(entry, Mapping):
            raise _fail("InvalidSnapshot", f"HPLC slot {dev_id}.{sid} status must be a mapping")
        scan_hplc_forbidden_device_keys(entry, f"world_inspect.slots[{dev_id!r}][{sid!r}]", include_domain_keys=True)
        extra = sorted(set(entry.keys()) - _HPLC1260_WORLD_SLOT_ALLOWED_KEYS)
        if extra:
            raise _fail("ForbiddenSnapshotKey", f"HPLC slot {dev_id}.{sid} contains unsupported key(s): {extra}")
        if "slot" in entry:
            raw_pair = entry["slot"]
            if not isinstance(raw_pair, (list, tuple)) or list(raw_pair) != [dev_id, sid]:
                raise _fail("InvalidSnapshot", f"HPLC slot {dev_id}.{sid} slot pair disagrees with key")
        if "occupant" not in entry:
            raise _fail("InvalidSnapshot", f"HPLC slot {dev_id}.{sid} missing occupant field")
        occupant = entry["occupant"]
        expected_cid = expected_occupied.get(sid)
        if occupant is None:
            if expected_cid is not None:
                raise _fail("InvalidSnapshot", f"HPLC slot {dev_id}.{sid} occupant disagrees with device occupied_positions")
            if "available" in entry and entry["available"] is not True:
                raise _fail("InvalidSnapshot", f"Empty HPLC slot {dev_id}.{sid} must report available=True")
        else:
            cid = _require_str(occupant, field=f"slots.{dev_id}.{sid}.occupant", error_id="InvalidSnapshot")
            if expected_cid != cid:
                raise _fail("InvalidSnapshot", f"HPLC slot {dev_id}.{sid} occupant {cid!r} disagrees with device positions")
            if "available" in entry and entry["available"] is not False:
                raise _fail("InvalidSnapshot", f"Occupied HPLC slot {dev_id}.{sid} must report available=False")
        if "blocked" in entry and entry["blocked"] is not False:
            raise _fail("InvalidSnapshot", f"HPLC custody slot {dev_id}.{sid} cannot be blocked")
        if "block_reason" in entry and entry["block_reason"] is not None:
            raise _fail("InvalidSnapshot", f"HPLC custody slot {dev_id}.{sid} cannot declare block_reason")
        for lock_key in _HPLC1260_NON_CONFIRMED_LOCK_KEYS:
            if lock_key in entry and entry[lock_key] is not None:
                raise _fail(
                    "InvalidSnapshot",
                    f"HPLC custody slot {dev_id}.{sid} cannot hold non-confirmed transfer/uncertainty lock {lock_key!r}",
                )


def _validate_hplc_carriers_and_no_jobs(
    hplc_ids: set[str],
    expected_by_dev: Mapping[str, Mapping[str, str]],
    world_inspect: Mapping[str, Any],
) -> None:
    raw_carriers = world_inspect.get("carriers")
    if not isinstance(raw_carriers, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot missing carriers mapping")

    occupied_carrier_slot: dict[str, tuple[str, str]] = {}
    for dev_id, occ_map in expected_by_dev.items():
        for sid, cid in occ_map.items():
            if cid in occupied_carrier_slot:
                raise _fail("DuplicateCarrier", f"Carrier {cid!r} occupies multiple HPLC slots")
            occupied_carrier_slot[cid] = (dev_id, sid)
            if cid not in raw_carriers or not isinstance(raw_carriers[cid], Mapping):
                raise _fail("InvalidSnapshot", f"HPLC occupied carrier {cid!r} missing from world_inspect.carriers")

    if occupied_carrier_slot:
        for owner, owner_slots in world_inspect["slots"].items():
            if owner in hplc_ids or not isinstance(owner_slots, Mapping):
                continue
            for slot in owner_slots.values():
                occupant = slot.get("occupant") if isinstance(slot, Mapping) else None
                if isinstance(occupant, str) and occupant in occupied_carrier_slot:
                    raise _fail("DuplicateCarrier", "A seated HPLC vial also occupies another world slot")

    for cid, centry in sorted(raw_carriers.items()):
        if not isinstance(centry, Mapping):
            continue
        fmt = centry.get("format")
        is_hplc_slot_carrier = cid in occupied_carrier_slot
        confirmed_slot = centry.get("confirmed_slot")
        location = centry.get("location")
        points_to_hplc = (
            (isinstance(confirmed_slot, (list, tuple)) and len(confirmed_slot) == 2 and confirmed_slot[0] in hplc_ids)
            or (isinstance(location, (list, tuple)) and len(location) == 2 and location[0] in hplc_ids)
        )
        if is_hplc_slot_carrier or points_to_hplc or fmt == VIAL_2ML_FORMAT:
            for bad_key in sorted(_FORBIDDEN_CARRIER_LIQUID_KEYS):
                if bad_key in centry:
                    raise _fail(
                        "ForbiddenSnapshotKey",
                        f"Empty vial carrier {cid!r} contains forbidden non-public or liquid key {bad_key!r}",
                    )
            scan_hplc_forbidden_device_keys(centry, f"world_inspect.carriers[{cid!r}]", include_domain_keys=True)
        if is_hplc_slot_carrier or points_to_hplc:
            if fmt != VIAL_2ML_FORMAT:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Carrier {cid!r} seated in HPLC tray must have format {VIAL_2ML_FORMAT!r}, got {fmt!r}",
                )
            if not is_hplc_slot_carrier:
                raise _fail(
                    "InvalidSnapshot",
                    f"Carrier {cid!r} claims HPLC slot not confirmed in device occupied_positions",
                )
            if centry.get("state", "occupied") != "occupied":
                raise _fail("InvalidSnapshot", "A seated HPLC vial must have confirmed occupied state")
            expected_pair = list(occupied_carrier_slot[cid])
            if "confirmed_slot" in centry and (not isinstance(confirmed_slot, (list, tuple)) or list(confirmed_slot) != expected_pair):
                raise _fail("InvalidSnapshot", f"Carrier {cid!r} confirmed_slot disagrees with HPLC tray slot {expected_pair!r}")
            if location is not None and (not isinstance(location, (list, tuple)) or list(location) != expected_pair):
                raise _fail("InvalidSnapshot", f"Carrier {cid!r} location disagrees with HPLC tray slot {expected_pair!r}")
            if "well_area_mm2" in centry and centry["well_area_mm2"] is not None:
                raise _fail("InvalidSnapshot", f"Empty vial_2ml carrier {cid!r} must preserve well_area_mm2=None")
        elif fmt == VIAL_2ML_FORMAT:
            if "well_area_mm2" in centry and centry["well_area_mm2"] is not None:
                raise _fail("InvalidSnapshot", f"Empty vial_2ml carrier {cid!r} must preserve well_area_mm2=None")
        cands = centry.get("candidate_slots")
        if isinstance(cands, (list, tuple)):
            for loc in cands:
                if isinstance(loc, (list, tuple)) and len(loc) == 2 and loc[0] in hplc_ids:
                    raise _fail(
                        "InvalidSnapshot",
                        f"Carrier {cid!r} cannot hold unconfirmed candidate_slots on HPLC device {loc[0]!r}",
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
            if job.get("device_id") in hplc_ids or job.get("device") in hplc_ids:
                raise _fail("InvalidSnapshot", f"Custody-only HPLC device cannot own jobs in {jobs_key}")
            slot_val = job.get("slot")
            if isinstance(slot_val, (list, tuple)) and len(slot_val) == 2 and slot_val[0] in hplc_ids:
                raise _fail("InvalidSnapshot", f"Custody-only HPLC device cannot own slot jobs in {jobs_key}")


def validate_hplc_public_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    hplc1260_empty_custody: bool | None = None,
    expected_device_ids: Iterable[str] | None = None,
) -> list[str]:
    """Validate public HPLC empty-vial custody invariants on any committed ``world_inspect`` snapshot.

    Shared by in-process registration/reads and cross-process registration/reads.
    Returns the sorted list of validated ``agilent_hplc1260`` device IDs (empty when inactive).
    """
    if not isinstance(world_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot must be a mapping")

    raw_devices = world_inspect.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, Mapping):
            raise _fail("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
        scan_hplc_forbidden_device_keys(raw_devices, "world_inspect.devices", include_domain_keys=False)

    raw_pub_meta = world_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "world_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "hplc1260_empty_custody" in raw_pub_meta:
        if type(raw_pub_meta["hplc1260_empty_custody"]) is not bool:
            raise _fail("InvalidSnapshot", "world_inspect.public_meta.hplc1260_empty_custody must be a boolean")
        inspect_enabled = raw_pub_meta["hplc1260_empty_custody"]
    else:
        inspect_enabled = False

    if hplc1260_empty_custody is not None:
        if inspect_enabled != bool(hplc1260_empty_custody):
            raise _fail(
                "UnsupportedLayout",
                "Snapshot public_meta.hplc1260_empty_custody disagrees with formal session opt-in",
            )
        effective_enabled = bool(hplc1260_empty_custody)
    else:
        effective_enabled = inspect_enabled

    discovered: set[str] = set()
    if isinstance(raw_devices, Mapping):
        for raw_dev_id, entry in sorted(raw_devices.items()):
            if _entry_is_hplc(entry):
                dev_id = _require_str(raw_dev_id, field="world_inspect.devices key", error_id="InvalidSnapshot")
                discovered.add(dev_id)

    expected_set = {str(d) for d in expected_device_ids} if expected_device_ids is not None else None

    if not effective_enabled:
        if discovered:
            raise _fail(
                "UnsupportedLayout",
                f"agilent_hplc1260 device(s) {sorted(discovered)!r} require explicit [public].hplc1260_empty_custody = true",
            )
        if expected_set:
            raise _fail(
                "UnsupportedLayout",
                "agilent_hplc1260 custody devices require explicit [public].hplc1260_empty_custody = true",
            )
        return []

    if expected_set is not None:
        if not expected_set:
            raise _fail("UnsupportedLayout", "hplc1260_empty_custody=true requires at least one agilent_hplc1260 device")
        if discovered != expected_set:
            raise _fail(
                "DeviceMismatch",
                f"Snapshot agilent_hplc1260 devices {sorted(discovered)!r} disagree with expected {sorted(expected_set)!r}",
            )
        target_ids = sorted(expected_set)
    else:
        if not discovered:
            raise _fail("UnsupportedLayout", "hplc1260_empty_custody=true requires at least one agilent_hplc1260 device")
        target_ids = sorted(discovered)

    scan_hplc_forbidden_device_keys(raw_pub_meta, "world_inspect.public_meta", include_domain_keys=True)
    assert isinstance(raw_devices, Mapping)
    raw_wid = world_inspect.get("world_id")
    world_id = raw_wid if type(raw_wid) is str and raw_wid.strip() else None

    expected_by_dev: dict[str, dict[str, str]] = {}
    for dev_id in target_ids:
        entry = raw_devices.get(dev_id)
        if not isinstance(entry, Mapping):
            raise _fail("DeviceMismatch", f"Public world snapshot missing HPLC device entry {dev_id!r}")
        occupied_map = _validate_single_hplc_device_snapshot(dev_id, entry, world_id=world_id)
        _validate_single_hplc_world_slots(dev_id, world_inspect.get("slots"), occupied_map)
        expected_by_dev[dev_id] = occupied_map

    _validate_hplc_carriers_and_no_jobs(set(target_ids), expected_by_dev, world_inspect)
    return target_ids


def validate_hplc_projected_scene(
    projected_scene: Mapping[str, Any],
    hplc_device_ids: Iterable[str],
) -> None:
    """Assert projected scene has zero HPLC ports/controls/native props and exact 132 unmapped slots."""
    hset = set(hplc_device_ids)
    if not hset:
        return
    readers = projected_scene.get("readers")
    devices = projected_scene.get("devices")
    if isinstance(readers, Mapping):
        for dev_id in sorted(hset):
            if dev_id in readers:
                raise _fail("InvalidSnapshot", f"Read-only HPLC device {dev_id!r} cannot appear in projected readers")
    if isinstance(devices, Mapping):
        for dev_id in sorted(hset):
            if dev_id in devices:
                raise _fail("InvalidSnapshot", f"Read-only HPLC device {dev_id!r} cannot expose door or action controls")
    ws = projected_scene.get("world_stage")
    if not isinstance(ws, Mapping):
        raise _fail("InvalidSnapshot", "Projected scene missing world_stage")
    for port_id, port in (ws.get("ports") or {}).items():
        if isinstance(port, Mapping) and (
            port.get("device") in hset
            or (isinstance(port.get("slot"), (list, tuple)) and len(port["slot"]) == 2 and port["slot"][0] in hset)
            or port.get("device_mesh_node") == HPLC1260_PREVIEW_LABWARE_NODE
        ):
            raise _fail("UnmeasuredSlotMapping", f"Projected world_stage forbids HPLC port {port_id!r}")
    for key in ("device_native_meshes", "device_mesh_state"):
        section = ws.get(key)
        if isinstance(section, Mapping):
            for dev_id in sorted(hset):
                if dev_id in section:
                    raise _fail("InvalidSnapshot", f"Projected world_stage.{key} cannot include HPLC device {dev_id!r}")
    for cid, carrier in (ws.get("carriers") or {}).items():
        if not isinstance(carrier, Mapping):
            continue
        slot = carrier.get("slot")
        visual = carrier.get("visual")
        if (
            (isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in hset)
            or (isinstance(visual, Mapping) and (visual.get("device") in hset or visual.get("node") == HPLC1260_PREVIEW_LABWARE_NODE))
        ):
            raise _fail("InvalidSnapshot", f"Projected carrier {cid!r} cannot bind to HPLC chassis or showcase prop")
    by_dev: dict[str, list[str]] = {dev_id: [] for dev_id in hset}
    for entry in ws.get("unmapped_slots") or ():
        if not isinstance(entry, Mapping):
            continue
        slot = entry.get("slot")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in hset:
            if entry.get("reason") != "unmapped_slot":
                raise _fail("InvalidSnapshot", f"Projected unmapped HPLC slot {list(slot)!r} must keep reason='unmapped_slot'")
            by_dev[slot[0]].append(str(slot[1]))
    for dev_id in sorted(hset):
        seen = by_dev[dev_id]
        if len(seen) != HPLC1260_SLOT_COUNT or set(seen) != HPLC1260_SLOT_ID_SET:
            raise _fail(
                "InvalidSnapshot",
                f"Projected world_stage.unmapped_slots for {dev_id!r} must contain exact 132 slots '1'..'132'",
            )


__all__ = [
    "HPLC1260_ACCEPTED_FORMATS",
    "HPLC1260_ASSET_ID",
    "HPLC1260_CHEM_ID",
    "HPLC1260_CUSTODY_STATE",
    "HPLC1260_FAMILY",
    "HPLC1260_FORBIDDEN_METADATA_KEYS",
    "HPLC1260_HANDOFF_MODE",
    "HPLC1260_INTERNAL_MESHES",
    "HPLC1260_MODEL_BYTES",
    "HPLC1260_MODEL_SHA256",
    "HPLC1260_MODEL_URL",
    "HPLC1260_NATIVE_UP_AXIS",
    "HPLC1260_PREVIEW_LABWARE_NODE",
    "HPLC1260_SLOT_COUNT",
    "HPLC1260_SLOT_IDS",
    "HPLC1260_SLOT_ID_SET",
    "HPLC1260_TRUTH_FORBIDDEN_KEYS",
    "VIAL_2ML_ASSET_KEY",
    "VIAL_2ML_FORMAT",
    "VIAL_2ML_MODEL_BYTES",
    "VIAL_2ML_MODEL_NODE",
    "VIAL_2ML_MODEL_SHA256",
    "VIAL_2ML_MODEL_URL",
    "VIAL_2ML_NATIVE_UP_AXIS",
    "WorldHPLC1260Adapter",
    "canonical_hplc_empty_custody_descriptor",
    "extract_hplc_device_public_metadata",
    "hplc1260_custody_enabled",
    "is_hplc_model_url",
    "parse_hplc_device_metadata",
    "resolve_hplc_custody_view",
    "scan_hplc_forbidden_device_keys",
    "validate_hplc_layout_device",
    "validate_hplc_layout_isolation",
    "validate_hplc_projected_scene",
    "validate_hplc_public_snapshot",
    "validate_hplc_session_opt_in",
]
