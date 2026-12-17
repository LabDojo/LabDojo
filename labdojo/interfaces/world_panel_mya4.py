"""Read-only empty-vessel custody panel contract for formal ``radleys_mya4`` sessions.

Provides the pinned Y-up chassis GLB witness (referencing
``docs/evidence/unified_lab_world_phase3/mya4_empty_vessel_panel_anchor.md``),
permanent 33-node internal-mesh locking, 20 baked showcase/prop hidden-node
declarations, strict neutral-placeholder policy for bench ``mya_vessel_10ml``
carriers (forbidding any carrier-template substitution), triple-match opt-in
guards, and shared registration/per-frame public-snapshot validation consumed
by both in-process and cross-process formal unified ``Session`` panel paths in
``world_panel_session.py``.

Design invariants:
1. Opt-in only: enabled strictly when ``[public].mya4_empty_custody = true``
   is active on a formal unified ``LabWorld`` session hosting one or more real
   ``WorldMya4Adapter`` instances (``official_ops=False``).
2. Static Y-up chassis GLB with all 20 baked showcase props hidden: reuses ONLY
   ``models/radleys_mya4.glb`` (native Y-up, 3,195,080 B, pinned
   SHA-256) placed strictly from explicit panel layout coordinates, rejects
   ``models/radleys_mya4_ops.glb`` and any substituted GLB,
   keeps ``preview_labware_node = "radleys_mya4__zone_1_vessel"`` and declares
   all 20 baked zone showcase nodes (``zone_{1..4}_{vessel,cap,liquid,probe,rotor}``)
   for hiding, strips all operational shield/LED/inspection bindings, and locks
   all 33 structural internal meshes in ``device_internal_meshes``.
3. Logical unmapped 4 zone slots only: slots ``"1"``..``"4"`` remain strictly
   unmapped logical slots (``0 / 4`` mapped, ``4 / 4`` unmapped). No standalone
   ``mya_vessel_10ml`` GLB exists in this checkout; empty ``mya_vessel_10ml``
   carriers on mapped bench ports MUST render strictly through the existing
   neutral missing-model placeholder (``visual.kind == "placeholder"``) or text
   summary, never substituting another carrier GLB or instrument prop.
4. Strictly read-only empty custody: rejects pending-confirmation states on
   both world slots and adapter public views, duplicate carrier occupancy,
   substituted device or carrier models, thermal/stirring/inert-gas/shield/LED
   controls, fake liquids, jobs, and hidden/truth keys.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from labdojo.cli.unified_mya4_custody import (
    MYA4_ACCEPTED_FORMATS,
    MYA4_ASSET_ID,
    MYA4_FAMILY,
    MYA4_HANDOFF_MODE,
    MYA4_SLOT_COUNT,
    MYA4_SLOT_IDS,
    WorldMya4Adapter,
    mya4_custody_enabled,
)
from labdojo.interfaces.panel_views import PanelSlotMappingError
from labdojo.interfaces.panel_views import normalize_panel_model_url as _normalize_model_url
from labdojo.simulator.world_mya4_adapter import MYA4_CHEM_ID


MYA4_MODEL_URL: str = "models/radleys_mya4.glb"
MYA4_MODEL_SHA256: str = "43d6aa4f8ae47a4ef72d6dc841f9c53bf85451b1fb1be35bd901b3c837cd1a70"
MYA4_MODEL_BYTES: int = 3195016
# The finish update in 8e6fba9c preserved the chassis geometry and motion.
_MYA4_CHASSIS_REVISIONS = (
    (MYA4_MODEL_SHA256, MYA4_MODEL_BYTES),
    ("82e5d2b92c3966701d13ba3003cd58245bf6dc071a3b925bb02ddf99a43f8e48", 3195080),
)
MYA4_OPS_MODEL_URL: str = "models/radleys_mya4_ops.glb"
MYA4_NATIVE_UP_AXIS: str = "Y"
MYA4_PREVIEW_LABWARE_NODE: str = "radleys_mya4__zone_1_vessel"
MYA4_CUSTODY_STATE: str = "idle"
MYA4_SLOT_ID_SET: frozenset[str] = frozenset(MYA4_SLOT_IDS)
MYA4_VESSEL_10ML_FORMAT: str = "mya_vessel_10ml"
MYA4_BENCH_VISUAL_POLICY: str = "placeholder_only"

MYA4_INTERNAL_MESHES: tuple[str, ...] = (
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
)

MYA4_OPS_FORBIDDEN_NODES: tuple[str, ...] = (
    "radleys_mya4__inert_led",
    "radleys_mya4__safety_shield_hinge",
)

MYA4_SHOWCASE_VESSEL_NODES: tuple[str, ...] = tuple(
    f"radleys_mya4__zone_{k}_vessel" for k in (1, 2, 3, 4)
)

MYA4_SHOWCASE_PROCESS_PROP_NODES: tuple[str, ...] = tuple(
    f"radleys_mya4__zone_{k}_{suffix}"
    for k in (1, 2, 3, 4)
    for suffix in ("cap", "liquid", "probe", "rotor")
)

MYA4_HIDDEN_SHOWCASE_NODES: tuple[str, ...] = (
    MYA4_SHOWCASE_VESSEL_NODES + MYA4_SHOWCASE_PROCESS_PROP_NODES
)
MYA4_HIDDEN_SHOWCASE_NODE_SET: frozenset[str] = frozenset(MYA4_HIDDEN_SHOWCASE_NODES)
MYA4_FORBIDDEN_PROP_NODE_SET: frozenset[str] = (
    MYA4_HIDDEN_SHOWCASE_NODE_SET | frozenset(MYA4_OPS_FORBIDDEN_NODES)
)

MYA4_TRUTH_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "armed_faults",
    "armed_unconfirmed_slots",
    "block_temp_c",
    "block_temperature_c",
    "cool_down",
    "coolant_limit_c",
    "cooling",
    "heating",
    "inert_gas",
    "inert_purged",
    "max_delta_t",
    "physical_positions",
    "purge_inert_gas",
    "purged_zones",
    "reaction_temp_c",
    "reaction_temperature_c",
    "reflux",
    "rpm",
    "safe_to_unload",
    "setpoint_c",
    "start_experiment",
    "stir_rpm",
    "stirring_rpm",
    "storage_interval",
    "target_temperature_c",
    "trajectories",
    "trajectory",
    "unconfirmed_slots",
    "zone_temperatures_c",
})

MYA4_FORBIDDEN_METADATA_KEYS: frozenset[str] = MYA4_TRUTH_FORBIDDEN_KEYS | frozenset({
    "components",
    "hardware_endpoint",
    "hidden_meta",
    "hidden_state",
    "liquid",
    "liquid_volume_ul",
    "reagents",
    "real_hardware",
    "sample_id",
    "samples",
    "solvent",
    "vessel_contents",
    "vial_contents",
    "wells",
    "zone_1_liquid",
    "zone_2_liquid",
    "zone_3_liquid",
    "zone_4_liquid",
})

_MYA4_FORBIDDEN_ACCESS_KEYS: frozenset[str] = frozenset({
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

_MYA4_LAYOUT_DEVICE_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_MYA4_EMPTY_CUSTODY_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_MYA4_DEVICE_ENTRY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "device_id",
    "public",
    "slot_capabilities",
    "slots",
})

_MYA4_SLOT_CAP_ALLOWED_KEYS: frozenset[str] = frozenset({
    "access_field",
    "accepted_formats",
    "allow_unload_while_faulted",
    "allow_while_running",
    "description",
    "require_access_open",
    "slot_id",
})

_MYA4_PUBLIC_ALLOWED_KEYS: frozenset[str] = frozenset({
    "accepted_formats",
    "asset",
    "asset_id",
    "attached",
    "catalog_id",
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

_MYA4_WORLD_SLOT_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_MYA4_NON_CONFIRMED_LOCK_KEYS: tuple[str, ...] = (
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
)

_FORBIDDEN_VIEW_KEYS: frozenset[str] = frozenset({
    "animations",
    "arm_nodes",
    "cover_node",
    "inert_led_node",
    "inspection",
    "shield_node",
    "tray_node",
    "workcell_access_node",
    "workcell_state_bindings",
})

_FORBIDDEN_CARRIER_LIQUID_KEYS: frozenset[str] = frozenset({
    "components",
    "hidden_meta",
    "hidden_state",
    "liquid",
    "liquid_volume_ul",
    "reagents",
    "sample_id",
    "samples",
    "solvent",
    "true_concentration_mg_l",
    "true_volume_ul",
    "vessel_contents",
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


def is_mya4_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` points to the Mya 4 chassis or derived ops GLB."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    if normalized in (MYA4_MODEL_URL, MYA4_OPS_MODEL_URL):
        return True
    basename = normalized.rsplit("/", 1)[-1]
    return basename.startswith("radleys_mya4") and basename.endswith(".glb")


def is_mya4_ops_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` references the derived ``radleys_mya4_ops.glb``."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    basename = normalized.rsplit("/", 1)[-1]
    return normalized == MYA4_OPS_MODEL_URL or basename == "radleys_mya4_ops.glb"


def scan_mya4_forbidden_device_keys(
    value: Any,
    path: str,
    *,
    include_domain_keys: bool = False,
) -> None:
    """Reject hidden/truth keys and Mya 4 thermal, stirring, gas, liquid, or access keys."""
    forbidden = (
        MYA4_FORBIDDEN_METADATA_KEYS | _MYA4_FORBIDDEN_ACCESS_KEYS
        if include_domain_keys
        else MYA4_TRUTH_FORBIDDEN_KEYS
    )
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in forbidden:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden Mya 4 non-public or unsupported operational key {key!r} inside {path}",
                )
            scan_mya4_forbidden_device_keys(nested, f"{path}.{key}", include_domain_keys=include_domain_keys)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_mya4_forbidden_device_keys(item, f"{path}[{idx}]", include_domain_keys=include_domain_keys)


def canonical_mya4_empty_custody_descriptor() -> dict[str, Any]:
    """Return the normalized read-only empty-vessel custody descriptor embedded in panel layout."""
    return {
        "mode": MYA4_HANDOFF_MODE,
        "state": MYA4_CUSTODY_STATE,
        "slot_count": MYA4_SLOT_COUNT,
        "slot_names": list(MYA4_SLOT_IDS),
        "accepted_formats": list(MYA4_ACCEPTED_FORMATS),
        "unmapped_logical_slots": True,
        "hidden_showcase_nodes": list(MYA4_HIDDEN_SHOWCASE_NODES),
        "standalone_carrier_model_available": False,
        "bench_visual_policy": MYA4_BENCH_VISUAL_POLICY,
    }


def resolve_mya4_custody_view(raw_view: Mapping[str, Any] | None) -> dict[str, Any]:
    """Build the strictly static Y-up panel view for read-only ``radleys_mya4`` custody.

    Reuses ONLY ``models/radleys_mya4.glb`` (never ``radleys_mya4_ops.glb``),
    keeps ``preview_labware_node = "radleys_mya4__zone_1_vessel"`` so ``scene.js`` hides zone 1
    on load while ``world_panel_controller.js`` hides all 20 baked showcase nodes, and strips
    all shield/LED/inspection/animation operational bindings.
    """
    if not isinstance(raw_view, Mapping):
        raise _fail("InvalidPortSpec", "radleys_mya4 catalog view is missing")
    raw_model = raw_view.get("model")
    if is_mya4_ops_model_url(raw_model):
        raise _fail(
            "InvalidPortSpec",
            f"radleys_mya4 custody mode forbids derived operational model {MYA4_OPS_MODEL_URL!r}",
        )
    model_url = _normalize_model_url(raw_model)
    if model_url != MYA4_MODEL_URL:
        raise _fail(
            "InvalidPortSpec",
            f"radleys_mya4 custody view must resolve to {MYA4_MODEL_URL!r}",
        )
    up_axis = raw_view.get("up_axis")
    if up_axis != MYA4_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"radleys_mya4 custody view must preserve native {MYA4_NATIVE_UP_AXIS}-up axis",
        )
    preview_node = raw_view.get("preview_labware_node")
    if preview_node != MYA4_PREVIEW_LABWARE_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"radleys_mya4 custody view must preserve preview_labware_node={MYA4_PREVIEW_LABWARE_NODE!r}",
        )
    for bad_key in sorted(_FORBIDDEN_VIEW_KEYS):
        if bad_key in raw_view:
            raise _fail(
                "InvalidPortSpec",
                f"radleys_mya4 custody view forbids operational binding key {bad_key!r}",
            )
    display_name = raw_view.get("display_name")
    if type(display_name) is not str or not display_name.strip():
        display_name = "Radleys Mya 4"
    catalog_id = raw_view.get("catalog_id")
    if type(catalog_id) is not str or not catalog_id.strip():
        catalog_id = MYA4_CHEM_ID
    elif catalog_id.strip() != MYA4_CHEM_ID:
        raise _fail("InvalidPortSpec", f"radleys_mya4 catalog_id must be {MYA4_CHEM_ID!r}")
    return {
        "model": MYA4_MODEL_URL,
        "catalog_id": catalog_id.strip(),
        "display_name": display_name.strip(),
        "up_axis": MYA4_NATIVE_UP_AXIS,
        "preview_labware_node": MYA4_PREVIEW_LABWARE_NODE,
    }


def extract_mya4_device_public_metadata(
    dev_id: str,
    cap: Any,
    adapter: WorldMya4Adapter,
    *,
    mya4_empty_custody: bool,
) -> dict[str, Any]:
    """Extract read-only public device metadata for a hosted ``WorldMya4Adapter``."""
    if not mya4_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_id!r} requires explicit [public].mya4_empty_custody = true",
        )
    if getattr(cap, "asset", None) != MYA4_ASSET_ID:
        raise _fail("InvalidSnapshot", f"radleys_mya4 device {dev_id!r} capability asset disagrees")
    if bool(getattr(cap, "official_ops", False)):
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_id!r} does not support official_ops=true in custody-only mode",
        )
    if tuple(getattr(cap, "capabilities", ())) != ():
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_id!r} must have empty capabilities in custody-only mode",
        )
    if getattr(cap, "handoff_mode", None) != MYA4_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_id!r} must use handoff_mode={MYA4_HANDOFF_MODE!r}",
        )
    if adapter.state != MYA4_CUSTODY_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"radleys_mya4 device {dev_id!r} must remain {MYA4_CUSTODY_STATE!r} in empty custody mode",
        )
    expected_slot_keys = tuple((dev_id, sid) for sid in MYA4_SLOT_IDS)
    if tuple(adapter.slot_keys) != expected_slot_keys:
        raise _fail("InvalidSnapshot", f"radleys_mya4 device {dev_id!r} slots must be '1'..'4'")
    if tuple(adapter.accepted_formats) != MYA4_ACCEPTED_FORMATS:
        raise _fail(
            "IncompatibleCarrierFormat",
            f"radleys_mya4 device {dev_id!r} accepted formats must be {list(MYA4_ACCEPTED_FORMATS)!r}",
        )
    return {
        "asset": MYA4_ASSET_ID,
        "official_ops": False,
        "adapter_kind": MYA4_ASSET_ID,
        "internal_meshes": list(MYA4_INTERNAL_MESHES),
        "measured_slots": [],
        "measured_stage_anchors": [],
        "slot_count": MYA4_SLOT_COUNT,
        "slot_names": list(MYA4_SLOT_IDS),
        "accepted_formats": list(MYA4_ACCEPTED_FORMATS),
        "handoff_mode": MYA4_HANDOFF_MODE,
    }


def validate_mya4_session_opt_in(
    metadata: Mapping[str, Any],
    initial_inspect: Mapping[str, Any],
) -> bool:
    """Validate and return the synchronized boolean ``mya4_empty_custody`` opt-in flag."""
    raw_meta_flag = metadata.get("mya4_empty_custody", False)
    if type(raw_meta_flag) is not bool:
        raise _fail("InvalidSnapshot", "Session metadata mya4_empty_custody must be a boolean")

    raw_pub_meta = initial_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "initial_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "mya4_empty_custody" in raw_pub_meta:
        raw_inspect_flag = raw_pub_meta["mya4_empty_custody"]
        if type(raw_inspect_flag) is not bool:
            raise _fail("InvalidSnapshot", "initial_inspect.public_meta.mya4_empty_custody must be a boolean")
        inspect_flag = raw_inspect_flag
    else:
        inspect_flag = False

    if raw_meta_flag != inspect_flag:
        raise _fail(
            "UnsupportedLayout",
            "Session metadata mya4_empty_custody disagrees with initial public snapshot public_meta",
        )
    return raw_meta_flag


def parse_mya4_device_metadata(
    dev_name: str,
    raw_dev: Mapping[str, Any],
    internal_tuple: tuple[str, ...],
    *,
    official_ops: bool,
    mya4_empty_custody: bool,
) -> None:
    """Validate formal session device metadata for one ``radleys_mya4`` custody device."""
    if not mya4_empty_custody:
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_name!r} requires explicit [public].mya4_empty_custody = true",
        )
    if official_ops:
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_name!r} does not support official_ops=true in custody-only mode",
        )
    missing_internal = sorted(set(MYA4_INTERNAL_MESHES) - set(internal_tuple))
    if missing_internal:
        raise _fail(
            "DuplicateInternalMesh",
            f"radleys_mya4 device {dev_name!r} metadata missing permanent internal meshes {missing_internal}",
        )
    raw_measured = raw_dev.get("measured_slots", [])
    if not isinstance(raw_measured, (list, tuple)) or len(raw_measured) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"radleys_mya4 device {dev_name!r} cannot declare measured_slots in unmapped custody mode",
        )
    raw_anchors = raw_dev.get("measured_stage_anchors", [])
    if not isinstance(raw_anchors, (list, tuple)) or len(raw_anchors) != 0:
        raise _fail(
            "UnmeasuredSlotMapping",
            f"radleys_mya4 device {dev_name!r} cannot declare measured_stage_anchors in unmapped custody mode",
        )
    if "slot_count" in raw_dev and (type(raw_dev["slot_count"]) is not int or raw_dev["slot_count"] != MYA4_SLOT_COUNT):
        raise _fail("InvalidSnapshot", f"radleys_mya4 device {dev_name!r} slot_count must be {MYA4_SLOT_COUNT}")
    if "slot_names" in raw_dev:
        sn = raw_dev["slot_names"]
        if not isinstance(sn, (list, tuple)) or list(sn) != list(MYA4_SLOT_IDS):
            raise _fail("InvalidSnapshot", f"radleys_mya4 device {dev_name!r} slot_names must equal ['1', '2', '3', '4']")
    if "accepted_formats" in raw_dev:
        af = raw_dev["accepted_formats"]
        if not isinstance(af, (list, tuple)) or list(af) != list(MYA4_ACCEPTED_FORMATS):
            raise _fail(
                "IncompatibleCarrierFormat",
                f"radleys_mya4 device {dev_name!r} accepted_formats must equal {list(MYA4_ACCEPTED_FORMATS)!r}",
            )
    if "handoff_mode" in raw_dev and raw_dev["handoff_mode"] != MYA4_HANDOFF_MODE:
        raise _fail(
            "UnsupportedLayout",
            f"radleys_mya4 device {dev_name!r} handoff_mode must be {MYA4_HANDOFF_MODE!r}",
        )


def _validate_mya4_empty_custody_descriptor(raw: Any, field: str) -> None:
    if not isinstance(raw, Mapping):
        raise _fail("InvalidPortSpec", f"{field} must be a mapping")
    extra = sorted(set(raw.keys()) - _MYA4_EMPTY_CUSTODY_ALLOWED_KEYS)
    if extra:
        raise _fail("InvalidPortSpec", f"{field} contains unsupported key(s): {extra}")
    if "mode" in raw and raw["mode"] != MYA4_HANDOFF_MODE:
        raise _fail("InvalidPortSpec", f"{field}.mode must be {MYA4_HANDOFF_MODE!r}")
    if "state" in raw and raw["state"] != MYA4_CUSTODY_STATE:
        raise _fail("InvalidPortSpec", f"{field}.state must be {MYA4_CUSTODY_STATE!r}")
    if "slot_count" in raw and (type(raw["slot_count"]) is not int or raw["slot_count"] != MYA4_SLOT_COUNT):
        raise _fail("InvalidPortSpec", f"{field}.slot_count must be {MYA4_SLOT_COUNT}")
    if "slot_names" in raw:
        sn = raw["slot_names"]
        if not isinstance(sn, (list, tuple)) or list(sn) != list(MYA4_SLOT_IDS):
            raise _fail("InvalidPortSpec", f"{field}.slot_names must equal ['1', '2', '3', '4']")
    if "accepted_formats" in raw:
        af = raw["accepted_formats"]
        if not isinstance(af, (list, tuple)) or list(af) != list(MYA4_ACCEPTED_FORMATS):
            raise _fail(
                "IncompatibleCarrierFormat",
                f"{field}.accepted_formats must equal {list(MYA4_ACCEPTED_FORMATS)!r}",
            )
    if "unmapped_logical_slots" in raw and raw["unmapped_logical_slots"] is not True:
        raise _fail("InvalidPortSpec", f"{field}.unmapped_logical_slots must be true")
    if "standalone_carrier_model_available" in raw and raw["standalone_carrier_model_available"] is not False:
        raise _fail("InvalidPortSpec", f"{field}.standalone_carrier_model_available must be false")
    if "bench_visual_policy" in raw and raw["bench_visual_policy"] != MYA4_BENCH_VISUAL_POLICY:
        raise _fail("InvalidPortSpec", f"{field}.bench_visual_policy must be {MYA4_BENCH_VISUAL_POLICY!r}")
    if "hidden_showcase_nodes" in raw:
        hsn = raw["hidden_showcase_nodes"]
        if (
            not isinstance(hsn, (list, tuple))
            or len(hsn) != len(MYA4_HIDDEN_SHOWCASE_NODES)
            or set(hsn) != MYA4_HIDDEN_SHOWCASE_NODE_SET
        ):
            raise _fail(
                "InvalidPortSpec",
                f"{field}.hidden_showcase_nodes must list all 20 baked Mya 4 zone showcase and prop nodes",
            )


def validate_mya4_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
    *,
    cli_mode: str | None = None,
) -> None:
    """Validate explicit panel layout device declaration for read-only ``radleys_mya4`` custody."""
    if cli_mode is not None:
        raise _fail(
            "UnsupportedLayout",
            f"layout.devices[{dev_id!r}] ({MYA4_ASSET_ID}) does not support cli_mode={cli_mode!r}",
        )
    scan_mya4_forbidden_device_keys(raw_dev_cfg, f"layout.devices[{dev_id!r}]", include_domain_keys=True)
    extra_keys = sorted(set(raw_dev_cfg.keys()) - _MYA4_LAYOUT_DEVICE_ALLOWED_KEYS)
    if extra_keys:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] contains unsupported Mya 4 field(s): {extra_keys}",
        )
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    if is_mya4_ops_model_url(view_out.get("model")):
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] forbids derived operational model {MYA4_OPS_MODEL_URL!r}",
        )
    if _normalize_model_url(view_out.get("model")) != MYA4_MODEL_URL:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}] model must resolve to {MYA4_MODEL_URL!r}",
        )
    if view_out.get("up_axis") != MYA4_NATIVE_UP_AXIS:
        raise _fail(
            "InvalidPortTransform",
            f"layout.devices[{dev_id!r}] view up_axis must remain native {MYA4_NATIVE_UP_AXIS}-up",
        )
    if view_out.get("preview_labware_node") != MYA4_PREVIEW_LABWARE_NODE:
        raise _fail(
            "InvalidPortSpec",
            f"layout.devices[{dev_id!r}].view.preview_labware_node must remain {MYA4_PREVIEW_LABWARE_NODE!r}",
        )
    for bad_view_key in sorted(_FORBIDDEN_VIEW_KEYS):
        if bad_view_key in view_out:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view forbids operational binding key {bad_view_key!r}",
            )
    raw_supplied_view = raw_dev_cfg.get("view")
    if isinstance(raw_supplied_view, Mapping):
        if is_mya4_ops_model_url(raw_supplied_view.get("model")):
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view forbids derived operational model {MYA4_OPS_MODEL_URL!r}",
            )
        if "preview_labware_node" in raw_supplied_view and raw_supplied_view["preview_labware_node"] != MYA4_PREVIEW_LABWARE_NODE:
            raise _fail(
                "InvalidPortSpec",
                f"layout.devices[{dev_id!r}].view.preview_labware_node must remain {MYA4_PREVIEW_LABWARE_NODE!r}",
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
            if axis_val != MYA4_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.devices[{dev_id!r}].{axis_field} must be {MYA4_NATIVE_UP_AXIS!r}",
                )
    if "empty_custody" in raw_dev_cfg and raw_dev_cfg["empty_custody"] is not None:
        _validate_mya4_empty_custody_descriptor(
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
        if is_mya4_ops_model_url(model_info.get("path")):
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].path forbids derived operational model {MYA4_OPS_MODEL_URL!r}",
            )
        if _normalize_model_url(model_info.get("path")) != MYA4_MODEL_URL:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].path disagrees with {MYA4_MODEL_URL!r}",
            )
        if "asset_id" in model_info and model_info["asset_id"] != MYA4_ASSET_ID:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].asset_id disagrees with {MYA4_ASSET_ID!r}",
            )
        for axis_key in ("native_up_axis", "up_axis"):
            if axis_key in model_info and model_info[axis_key] != MYA4_NATIVE_UP_AXIS:
                raise _fail(
                    "InvalidPortTransform",
                    f"layout.models[{mk!r}].{axis_key} must be {MYA4_NATIVE_UP_AXIS!r}",
                )
        matching_sizes = [
            size for digest, size in _MYA4_CHASSIS_REVISIONS
            if model_info.get("sha256", digest) == digest
        ]
        if not matching_sizes:
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].sha256 disagrees with pinned radleys_mya4 chassis digest",
            )
        if "bytes" in model_info and (type(model_info["bytes"]) is not int or model_info["bytes"] not in matching_sizes):
            raise _fail(
                "InvalidPortSpec",
                f"layout.models[{mk!r}].bytes disagrees with pinned radleys_mya4 chassis size",
            )


_STANDALONE_BUILTIN_KEYS: frozenset[str] = frozenset({
    "labware_sbs96_standard",
    "labware_stability_vial",
    "labware_vial_2ml",
})


def validate_mya4_layout_isolation(
    mya4_device_ids: Iterable[str],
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
    """Enforce zero Mya 4 ports, zero mya_vessel_10ml template substitution, and locked 33 internal meshes."""
    mset = set(mya4_device_ids)

    # Always forbid binding Mya 4 chassis/ops GLB or baked showcase/ops nodes as carrier templates,
    # and forbid substituting any carrier GLB for mya_vessel_10ml (no compliant standalone GLB exists).
    for fmt, ref in sorted(carrier_models.items()):
        if not isinstance(ref, Mapping):
            continue
        dev = ref.get("device")
        node = ref.get("node")
        if fmt == MYA4_VESSEL_10ML_FORMAT:
            raise _fail(
                "IncompatibleCarrierFormat",
                f"carrier_models[{MYA4_VESSEL_10ML_FORMAT!r}] is forbidden: no standalone 10 mL Mya 4 vessel GLB exists; bench rendering must use neutral placeholder only",
            )
        if dev in mset or node in MYA4_FORBIDDEN_PROP_NODE_SET:
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot borrow Mya 4 chassis or baked zone prop as a carrier template",
            )
        if is_mya4_model_url(ref.get("model")):
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] cannot bind radleys_mya4 chassis or ops GLB as a carrier template",
            )
        if mset and dev not in _STANDALONE_BUILTIN_KEYS:
            raise _fail(
                "InvalidPortSpec",
                f"carrier_models[{fmt!r}] must use an independent builtin standalone labware asset",
            )

    if isinstance(raw_carrier_assets, Mapping):
        for dev, entry in sorted(raw_carrier_assets.items()):
            if dev in mset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_assets[{dev!r}] cannot bind a carrier template to Mya 4 chassis",
                )
            if mset and dev not in _STANDALONE_BUILTIN_KEYS:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_assets[{dev!r}] must use an independent builtin standalone labware asset",
                )
            if isinstance(entry, Mapping):
                if entry.get("carrier_format") == MYA4_VESSEL_10ML_FORMAT:
                    raise _fail(
                        "IncompatibleCarrierFormat",
                        f"carrier_model_assets[{dev!r}] cannot register a substitute GLB for {MYA4_VESSEL_10ML_FORMAT!r}",
                    )
                if is_mya4_model_url(entry.get("model")) or entry.get("node") in MYA4_FORBIDDEN_PROP_NODE_SET:
                    raise _fail(
                        "InvalidPortSpec",
                        f"carrier_model_assets[{dev!r}] cannot bind radleys_mya4 GLB or baked zone prop",
                    )

    if isinstance(raw_carrier_asset_refs, Mapping):
        for dev, entry in sorted(raw_carrier_asset_refs.items()):
            if dev in mset:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_asset_refs[{dev!r}] cannot bind a carrier template to Mya 4 chassis",
                )
            if mset and dev not in _STANDALONE_BUILTIN_KEYS:
                raise _fail(
                    "InvalidPortSpec",
                    f"carrier_model_asset_refs[{dev!r}] must use an independent builtin standalone labware asset",
                )
            if isinstance(entry, Mapping):
                if entry.get("node") in MYA4_FORBIDDEN_PROP_NODE_SET:
                    raise _fail(
                        "InvalidPortSpec",
                        f"carrier_model_asset_refs[{dev!r}] cannot bind Mya 4 baked zone prop {entry.get('node')!r}",
                    )
                mkey = entry.get("model_key")
                model_info = raw_models.get(mkey) if type(mkey) is str else None
                if isinstance(model_info, Mapping):
                    if model_info.get("carrier_format") == MYA4_VESSEL_10ML_FORMAT:
                        raise _fail(
                            "IncompatibleCarrierFormat",
                            f"carrier_model_asset_refs[{dev!r}] cannot register a substitute GLB for {MYA4_VESSEL_10ML_FORMAT!r}",
                        )
                    if is_mya4_model_url(model_info.get("path")):
                        raise _fail(
                            "InvalidPortSpec",
                            f"carrier_model_asset_refs[{dev!r}] cannot bind radleys_mya4 GLB",
                        )

    if not mset:
        return

    for dev_id in sorted(mset):
        declared = set(device_internal_meshes.get(dev_id, ()))
        missing = sorted(set(MYA4_INTERNAL_MESHES) - declared)
        if missing:
            raise _fail(
                "DuplicateInternalMesh",
                f"Explicit panel layout must lock internal meshes {missing} for device {dev_id!r}",
            )

    for slot_key, spec in sorted(slot_port_map.items()):
        owner, _sid = slot_key
        if owner in mset or getattr(spec, "device", None) in mset:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only Mya 4 custody forbids mapping logical zone slot {list(slot_key)!r} to a 3D panel port",
            )
        if getattr(spec, "device_mesh_node", None) in MYA4_FORBIDDEN_PROP_NODE_SET:
            raise _fail(
                "InvalidPortSpec",
                f"Slot {list(slot_key)!r} cannot bind Mya 4 baked zone prop or ops node {spec.device_mesh_node!r}",
            )

    for slot_key, geom in sorted(geom_by_slot.items()):
        if slot_key[0] in mset or (isinstance(geom, Mapping) and geom.get("bound_to_device") in mset):
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Read-only Mya 4 custody forbids geometry_binding on {list(slot_key)!r}",
            )

    for raw_port_id, raw_port in sorted(raw_ports.items()):
        if type(raw_port_id) is str:
            for dev_id in sorted(mset):
                if raw_port_id == dev_id or raw_port_id.startswith(f"{dev_id}."):
                    raise _fail(
                        "UnmeasuredSlotMapping",
                        f"Read-only Mya 4 custody forbids forged layout port {raw_port_id!r}",
                    )
        if isinstance(raw_port, Mapping):
            if raw_port.get("device") in mset:
                raise _fail(
                    "UnmeasuredSlotMapping",
                    f"Read-only Mya 4 custody forbids layout port {raw_port_id!r} bound to device {raw_port.get('device')!r}",
                )
            if raw_port.get("device_mesh_node") in MYA4_FORBIDDEN_PROP_NODE_SET:
                raise _fail(
                    "InvalidPortSpec",
                    f"layout.ports[{raw_port_id!r}] cannot bind Mya 4 baked zone prop or ops node",
                )


def _entry_is_mya4(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    return pub.get("asset") == MYA4_ASSET_ID or pub.get("asset_id") == MYA4_ASSET_ID


def _validate_single_mya4_device_snapshot(
    dev_id: str,
    entry: Mapping[str, Any],
    *,
    world_id: str | None,
) -> dict[str, str]:
    scan_mya4_forbidden_device_keys(entry, f"world_inspect.devices[{dev_id!r}]", include_domain_keys=True)
    extra_entry = sorted(set(entry.keys()) - _MYA4_DEVICE_ENTRY_ALLOWED_KEYS)
    if extra_entry:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} entry contains unsupported field(s): {extra_entry}",
        )
    if "device_id" in entry and entry["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"Mya 4 device entry {dev_id!r} device_id disagrees with key")
    raw_entry_slots = entry.get("slots")
    if raw_entry_slots is not None:
        if not isinstance(raw_entry_slots, (list, tuple)) or list(raw_entry_slots) != list(MYA4_SLOT_IDS):
            raise _fail(
                "InvalidSnapshot",
                f"Mya 4 device {dev_id!r} slots must equal '1'..'4'",
            )
    if "slot_capabilities" in entry and entry["slot_capabilities"] is not None:
        raw_caps = entry["slot_capabilities"]
        if not isinstance(raw_caps, Mapping) or set(raw_caps.keys()) != MYA4_SLOT_ID_SET:
            raise _fail(
                "InvalidSnapshot",
                f"Mya 4 device {dev_id!r} slot_capabilities must cover exact slots '1'..'4'",
            )
        for sid in MYA4_SLOT_IDS:
            cap_entry = raw_caps[sid]
            if not isinstance(cap_entry, Mapping):
                raise _fail("InvalidSnapshot", f"Mya 4 slot_capabilities[{dev_id!r}][{sid!r}] must be a mapping")
            extra_cap = sorted(set(cap_entry.keys()) - _MYA4_SLOT_CAP_ALLOWED_KEYS)
            if extra_cap:
                raise _fail("InvalidSnapshot", f"Mya 4 slot_capabilities[{dev_id!r}][{sid!r}] has unsupported key(s)")
            if cap_entry.get("slot_id") not in (None, sid):
                raise _fail("InvalidSnapshot", f"Mya 4 slot_capabilities[{dev_id!r}][{sid!r}].slot_id disagrees")
            if "require_access_open" in cap_entry and cap_entry["require_access_open"] is not False:
                raise _fail("InvalidSnapshot", f"Mya 4 slot_capabilities[{dev_id!r}][{sid!r}] cannot require access open")
            acc = cap_entry.get("accepted_formats")
            if acc is not None:
                if not isinstance(acc, (list, tuple)) or list(acc) != list(MYA4_ACCEPTED_FORMATS):
                    raise _fail(
                        "IncompatibleCarrierFormat",
                        f"Mya 4 slot_capabilities[{dev_id!r}][{sid!r}] must accept {list(MYA4_ACCEPTED_FORMATS)!r}",
                    )

    pub = entry.get("public")
    if not isinstance(pub, Mapping):
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} must provide a public state mapping")
    extra_pub = sorted(set(pub.keys()) - _MYA4_PUBLIC_ALLOWED_KEYS)
    if extra_pub:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} public state contains unsupported field(s): {extra_pub}",
        )
    if "device_id" in pub and pub["device_id"] != dev_id:
        raise _fail("DeviceMismatch", f"Mya 4 device {dev_id!r} public.device_id disagrees with device key")

    asset_id = pub.get("asset_id")
    asset = pub.get("asset")
    if asset_id is None and asset is None:
        raise _fail("DeviceMismatch", f"Mya 4 device {dev_id!r} public state missing asset_id")
    if asset_id is not None and asset_id != MYA4_ASSET_ID:
        raise _fail("DeviceMismatch", f"Mya 4 device {dev_id!r} public.asset_id disagrees with {MYA4_ASSET_ID!r}")
    if asset is not None and asset != MYA4_ASSET_ID:
        raise _fail("DeviceMismatch", f"Mya 4 device {dev_id!r} public.asset disagrees with {MYA4_ASSET_ID!r}")

    if "catalog_id" in pub and pub["catalog_id"] != MYA4_CHEM_ID:
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} catalog_id must be {MYA4_CHEM_ID!r}")
    if pub.get("state") != MYA4_CUSTODY_STATE:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} state must be {MYA4_CUSTODY_STATE!r} in empty custody mode",
        )
    if "attached" in pub and pub["attached"] is not True:
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} must remain attached=true")
    if "world_id" in pub and pub["world_id"] is not None:
        pub_wid = _require_str(pub["world_id"], field=f"devices.{dev_id}.public.world_id", error_id="InvalidSnapshot")
        if world_id is not None and pub_wid != world_id:
            raise _fail("SessionIdentityMismatch", f"Mya 4 device {dev_id!r} world_id disagrees with snapshot world_id")
    if "slot_count" in pub and (type(pub["slot_count"]) is not int or pub["slot_count"] != MYA4_SLOT_COUNT):
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} slot_count must be {MYA4_SLOT_COUNT}")
    if "slot_names" in pub:
        sn = pub["slot_names"]
        if not isinstance(sn, (list, tuple)) or list(sn) != list(MYA4_SLOT_IDS):
            raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} slot_names must equal ['1', '2', '3', '4']")
    if "accepted_formats" in pub:
        acc_pub = pub["accepted_formats"]
        if not isinstance(acc_pub, (list, tuple)) or list(acc_pub) != list(MYA4_ACCEPTED_FORMATS):
            raise _fail("IncompatibleCarrierFormat", f"Mya 4 device {dev_id!r} public.accepted_formats must be ['mya_vessel_10ml']")
    if "public_meta" in pub and not isinstance(pub["public_meta"], Mapping):
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} public_meta must be a mapping")
    for text_field in ("label", "display_name"):
        if text_field in pub and (type(pub[text_field]) is not str or not pub[text_field].strip()):
            raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} public.{text_field} must be a non-empty string")

    # Adapter-side pending confirmation guard: fail closed whenever any zone slot is pending confirmation.
    if "pending_confirmation_slots" not in pub:
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} public state missing pending_confirmation_slots")
    pending_slots = pub["pending_confirmation_slots"]
    if not isinstance(pending_slots, (list, tuple)):
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} pending_confirmation_slots must be a list")
    if len(pending_slots) != 0:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} holds pending confirmation slot(s) and cannot project unconfirmed custody",
        )

    raw_confirmed = pub.get("confirmed_positions")
    if not isinstance(raw_confirmed, Mapping) or set(raw_confirmed.keys()) != MYA4_SLOT_ID_SET:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} public.confirmed_positions must cover exact slots '1'..'4'",
        )
    occupied_from_confirmed: dict[str, str] = {}
    seen_carriers: set[str] = set()
    for sid in MYA4_SLOT_IDS:
        val = raw_confirmed[sid]
        if val is None:
            continue
        cid = _require_str(val, field=f"devices.{dev_id}.public.confirmed_positions[{sid!r}]", error_id="InvalidSnapshot")
        if cid in seen_carriers:
            raise _fail("DuplicateCarrier", f"Mya 4 device {dev_id!r} confirmed_positions claim carrier {cid!r} in multiple zones")
        seen_carriers.add(cid)
        occupied_from_confirmed[sid] = cid

    raw_occupied = pub.get("occupied_positions")
    if not isinstance(raw_occupied, Mapping):
        raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} public.occupied_positions must be a mapping")
    normalized_occupied: dict[str, str] = {}
    for raw_sid, raw_cid in raw_occupied.items():
        if raw_sid not in MYA4_SLOT_ID_SET:
            raise _fail("InvalidSnapshot", f"Mya 4 device {dev_id!r} occupied_positions contains invalid zone slot {raw_sid!r}")
        normalized_occupied[raw_sid] = _require_str(
            raw_cid,
            field=f"devices.{dev_id}.public.occupied_positions[{raw_sid!r}]",
            error_id="InvalidSnapshot",
        )
    if normalized_occupied != occupied_from_confirmed:
        raise _fail(
            "InvalidSnapshot",
            f"Mya 4 device {dev_id!r} occupied_positions disagrees with public.confirmed_positions",
        )
    return occupied_from_confirmed


def _validate_single_mya4_world_slots(
    dev_id: str,
    raw_slots_by_device: Any,
    expected_occupied: Mapping[str, str],
) -> None:
    if not isinstance(raw_slots_by_device, Mapping) or dev_id not in raw_slots_by_device:
        raise _fail("InvalidSnapshot", f"Public world snapshot missing Mya 4 slot group {dev_id!r}")
    dev_slots = raw_slots_by_device[dev_id]
    if not isinstance(dev_slots, Mapping) or set(dev_slots.keys()) != MYA4_SLOT_ID_SET:
        raise _fail(
            "InvalidSnapshot",
            f"Public world snapshot slots[{dev_id!r}] must contain exact zone slots '1'..'4'",
        )
    for sid in MYA4_SLOT_IDS:
        entry = dev_slots[sid]
        if not isinstance(entry, Mapping):
            raise _fail("InvalidSnapshot", f"Mya 4 slot {dev_id}.{sid} status must be a mapping")
        scan_mya4_forbidden_device_keys(entry, f"world_inspect.slots[{dev_id!r}][{sid!r}]", include_domain_keys=True)
        extra = sorted(set(entry.keys()) - _MYA4_WORLD_SLOT_ALLOWED_KEYS)
        if extra:
            raise _fail("ForbiddenSnapshotKey", f"Mya 4 slot {dev_id}.{sid} contains unsupported key(s): {extra}")
        if "slot" in entry:
            raw_pair = entry["slot"]
            if not isinstance(raw_pair, (list, tuple)) or list(raw_pair) != [dev_id, sid]:
                raise _fail("InvalidSnapshot", f"Mya 4 slot {dev_id}.{sid} slot pair disagrees with key")
        if "occupant" not in entry:
            raise _fail("InvalidSnapshot", f"Mya 4 slot {dev_id}.{sid} missing occupant field")
        occupant = entry["occupant"]
        expected_cid = expected_occupied.get(sid)
        if occupant is None:
            if expected_cid is not None:
                raise _fail("InvalidSnapshot", f"Mya 4 slot {dev_id}.{sid} occupant disagrees with device occupied_positions")
            if "available" in entry and entry["available"] is not True:
                raise _fail("InvalidSnapshot", f"Empty Mya 4 slot {dev_id}.{sid} must report available=True")
        else:
            cid = _require_str(occupant, field=f"slots.{dev_id}.{sid}.occupant", error_id="InvalidSnapshot")
            if expected_cid != cid:
                raise _fail("InvalidSnapshot", f"Mya 4 slot {dev_id}.{sid} occupant {cid!r} disagrees with device confirmed_positions")
            if "available" in entry and entry["available"] is not False:
                raise _fail("InvalidSnapshot", f"Occupied Mya 4 slot {dev_id}.{sid} must report available=False")
        if "blocked" in entry and entry["blocked"] is not False:
            raise _fail("InvalidSnapshot", f"Mya 4 custody slot {dev_id}.{sid} cannot be blocked")
        if "block_reason" in entry and entry["block_reason"] is not None:
            raise _fail("InvalidSnapshot", f"Mya 4 custody slot {dev_id}.{sid} cannot declare block_reason")
        for lock_key in _MYA4_NON_CONFIRMED_LOCK_KEYS:
            if lock_key in entry and entry[lock_key] is not None:
                raise _fail(
                    "InvalidSnapshot",
                    f"Mya 4 custody slot {dev_id}.{sid} cannot hold non-confirmed transfer/uncertainty lock {lock_key!r}",
                )


def _validate_mya4_carriers_and_no_jobs(
    mya4_ids: set[str],
    expected_by_dev: Mapping[str, Mapping[str, str]],
    world_inspect: Mapping[str, Any],
    *,
    binding: Any = None,
    require_non_mya4_carrier_model: bool = False,
) -> None:
    raw_carriers = world_inspect.get("carriers")
    if not isinstance(raw_carriers, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot missing carriers mapping")
    raw_slots = world_inspect.get("slots")
    if not isinstance(raw_slots, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot missing slots mapping")

    occupied_carrier_slot: dict[str, tuple[str, str]] = {}
    for dev_id, occ_map in expected_by_dev.items():
        for sid, cid in occ_map.items():
            if cid in occupied_carrier_slot:
                raise _fail("DuplicateCarrier", f"Carrier {cid!r} occupies multiple Mya 4 zone slots")
            occupied_carrier_slot[cid] = (dev_id, sid)
            if cid not in raw_carriers or not isinstance(raw_carriers[cid], Mapping):
                raise _fail("InvalidSnapshot", f"Mya 4 occupied carrier {cid!r} missing from world_inspect.carriers")

    # Enforce global uniqueness and non-confirmed lock checks for any carrier touching Mya 4 or mya_vessel_10ml.
    mya_format_ids: set[str] = {
        cid
        for cid, centry in raw_carriers.items()
        if isinstance(centry, Mapping) and centry.get("format") == MYA4_VESSEL_10ML_FORMAT
    }
    seen_external_slots: dict[str, tuple[str, str]] = {}
    for owner, owner_slots in sorted(raw_slots.items()):
        if owner in mya4_ids or not isinstance(owner_slots, Mapping):
            continue
        for sid, slot in sorted(owner_slots.items()):
            if not isinstance(slot, Mapping):
                continue
            occupant = slot.get("occupant")
            if isinstance(occupant, str) and occupant in occupied_carrier_slot:
                raise _fail("DuplicateCarrier", "A seated Mya 4 vessel also occupies another world slot")
            if isinstance(occupant, str) and occupant in mya_format_ids:
                if occupant in seen_external_slots:
                    raise _fail("DuplicateCarrier", f"Vessel carrier {occupant!r} occupies multiple world slots")
                seen_external_slots[occupant] = (owner, sid)
                if "blocked" in slot and slot["blocked"] is not False:
                    raise _fail("InvalidSnapshot", f"Bench slot {owner}.{sid} holding a Mya 4 vessel cannot be blocked")
                if "block_reason" in slot and slot["block_reason"] is not None:
                    raise _fail("InvalidSnapshot", f"Bench slot {owner}.{sid} holding a Mya 4 vessel cannot declare block_reason")
                for lock_key in _MYA4_NON_CONFIRMED_LOCK_KEYS:
                    if lock_key in slot and slot[lock_key] is not None:
                        raise _fail(
                            "InvalidSnapshot",
                            f"Slot {owner}.{sid} holding a Mya 4 vessel cannot hold non-confirmed lock {lock_key!r}",
                        )
            for lock_key in _MYA4_NON_CONFIRMED_LOCK_KEYS:
                lock_val = slot.get(lock_key)
                if isinstance(lock_val, str) and (lock_val in mya_format_ids or lock_val in occupied_carrier_slot):
                    raise _fail(
                        "InvalidSnapshot",
                        f"Slot {owner}.{sid} holds non-confirmed lock {lock_key!r} referencing Mya 4 vessel {lock_val!r}",
                    )

    for cid, centry in sorted(raw_carriers.items()):
        if not isinstance(centry, Mapping):
            continue
        fmt = centry.get("format")
        is_mya4_slot_carrier = cid in occupied_carrier_slot
        confirmed_slot = centry.get("confirmed_slot")
        location = centry.get("location")
        points_to_mya4 = (
            (isinstance(confirmed_slot, (list, tuple)) and len(confirmed_slot) == 2 and confirmed_slot[0] in mya4_ids)
            or (isinstance(location, (list, tuple)) and len(location) == 2 and location[0] in mya4_ids)
        )
        if is_mya4_slot_carrier or points_to_mya4 or fmt == MYA4_VESSEL_10ML_FORMAT:
            for bad_key in sorted(_FORBIDDEN_CARRIER_LIQUID_KEYS):
                if bad_key in centry:
                    raise _fail(
                        "ForbiddenSnapshotKey",
                        f"Empty Mya 4 vessel carrier {cid!r} contains forbidden non-public or liquid key {bad_key!r}",
                    )
            scan_mya4_forbidden_device_keys(centry, f"world_inspect.carriers[{cid!r}]", include_domain_keys=True)
        if is_mya4_slot_carrier or points_to_mya4:
            if fmt != MYA4_VESSEL_10ML_FORMAT:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Carrier {cid!r} seated in Mya 4 zone must have format {MYA4_VESSEL_10ML_FORMAT!r}, got {fmt!r}",
                )
            if not is_mya4_slot_carrier:
                raise _fail(
                    "InvalidSnapshot",
                    f"Carrier {cid!r} claims Mya 4 zone slot not confirmed in device confirmed_positions",
                )
            if centry.get("state", "occupied") != "occupied":
                raise _fail("InvalidSnapshot", "A seated Mya 4 vessel must have confirmed occupied state")
            expected_pair = list(occupied_carrier_slot[cid])
            if "confirmed_slot" in centry and (not isinstance(confirmed_slot, (list, tuple)) or list(confirmed_slot) != expected_pair):
                raise _fail("InvalidSnapshot", f"Carrier {cid!r} confirmed_slot disagrees with Mya 4 zone slot {expected_pair!r}")
            if location is not None and (not isinstance(location, (list, tuple)) or list(location) != expected_pair):
                raise _fail("InvalidSnapshot", f"Carrier {cid!r} location disagrees with Mya 4 zone slot {expected_pair!r}")
            if "well_area_mm2" in centry and centry["well_area_mm2"] is not None:
                raise _fail("InvalidSnapshot", f"Empty mya_vessel_10ml carrier {cid!r} must preserve well_area_mm2=None")
        elif fmt == MYA4_VESSEL_10ML_FORMAT:
            if centry.get("state", "occupied") != "occupied":
                raise _fail("InvalidSnapshot", f"Empty mya_vessel_10ml carrier {cid!r} must have confirmed occupied state")
            if "well_area_mm2" in centry and centry["well_area_mm2"] is not None:
                raise _fail("InvalidSnapshot", f"Empty mya_vessel_10ml carrier {cid!r} must preserve well_area_mm2=None")
            if cid in seen_external_slots:
                ext_pair = list(seen_external_slots[cid])
                if "confirmed_slot" in centry and (not isinstance(confirmed_slot, (list, tuple)) or list(confirmed_slot) != ext_pair):
                    raise _fail("InvalidSnapshot", f"Carrier {cid!r} confirmed_slot disagrees with world slot {ext_pair!r}")
                if location is not None and (not isinstance(location, (list, tuple)) or list(location) != ext_pair):
                    raise _fail("InvalidSnapshot", f"Carrier {cid!r} location disagrees with world slot {ext_pair!r}")
        cands = centry.get("candidate_slots")
        if isinstance(cands, (list, tuple)):
            if fmt == MYA4_VESSEL_10ML_FORMAT and len(cands) != 0:
                raise _fail(
                    "InvalidSnapshot",
                    f"Empty mya_vessel_10ml carrier {cid!r} cannot hold unconfirmed candidate_slots",
                )
            for loc in cands:
                if isinstance(loc, (list, tuple)) and len(loc) == 2 and loc[0] in mya4_ids:
                    raise _fail(
                        "InvalidSnapshot",
                        f"Carrier {cid!r} cannot hold unconfirmed candidate_slots on Mya 4 device {loc[0]!r}",
                    )
        # Preserve strict model enforcement for all non-mya_vessel_10ml formats when bench placeholder mode is active.
        if (
            require_non_mya4_carrier_model
            and binding is not None
            and type(fmt) is str
            and fmt != MYA4_VESSEL_10ML_FORMAT
            and isinstance(location, (list, tuple))
            and len(location) == 2
        ):
            slot_key = (str(location[0]), str(location[1]))
            spec = binding.slot_port_map.get(slot_key)
            if spec is not None and not spec.native_mesh and fmt not in binding.carrier_models:
                raise _fail(
                    "UnmappedCarrierFormat",
                    f"Non-Mya4 carrier {cid!r} format {fmt!r} on mapped port {spec.port_id!r} lacks a registered carrier model",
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
            if job.get("device_id") in mya4_ids or job.get("device") in mya4_ids:
                raise _fail("InvalidSnapshot", f"Custody-only Mya 4 device cannot own jobs in {jobs_key}")
            slot_val = job.get("slot")
            if isinstance(slot_val, (list, tuple)) and len(slot_val) == 2 and slot_val[0] in mya4_ids:
                raise _fail("InvalidSnapshot", f"Custody-only Mya 4 device cannot own slot jobs in {jobs_key}")


def validate_mya4_public_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    mya4_empty_custody: bool | None = None,
    expected_device_ids: Iterable[str] | None = None,
    binding: Any = None,
    require_non_mya4_carrier_model: bool = False,
) -> list[str]:
    """Validate public Mya 4 empty-vessel custody invariants on any committed ``world_inspect`` snapshot.

    Shared by in-process registration/reads and cross-process registration/reads.
    Returns the sorted list of validated ``radleys_mya4`` device IDs (empty when inactive).
    """
    if not isinstance(world_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot must be a mapping")

    raw_devices = world_inspect.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, Mapping):
            raise _fail("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
        scan_mya4_forbidden_device_keys(raw_devices, "world_inspect.devices", include_domain_keys=False)

    raw_pub_meta = world_inspect.get("public_meta")
    if raw_pub_meta is not None and not isinstance(raw_pub_meta, Mapping):
        raise _fail("InvalidSnapshot", "world_inspect['public_meta'] must be a mapping or None")
    if isinstance(raw_pub_meta, Mapping) and "mya4_empty_custody" in raw_pub_meta:
        if type(raw_pub_meta["mya4_empty_custody"]) is not bool:
            raise _fail("InvalidSnapshot", "world_inspect.public_meta.mya4_empty_custody must be a boolean")
        inspect_enabled = raw_pub_meta["mya4_empty_custody"]
    else:
        inspect_enabled = False

    if mya4_empty_custody is not None:
        if inspect_enabled != bool(mya4_empty_custody):
            raise _fail(
                "UnsupportedLayout",
                "Snapshot public_meta.mya4_empty_custody disagrees with formal session opt-in",
            )
        effective_enabled = bool(mya4_empty_custody)
    else:
        effective_enabled = inspect_enabled

    discovered: set[str] = set()
    if isinstance(raw_devices, Mapping):
        for raw_dev_id, entry in sorted(raw_devices.items()):
            if _entry_is_mya4(entry):
                dev_id = _require_str(raw_dev_id, field="world_inspect.devices key", error_id="InvalidSnapshot")
                discovered.add(dev_id)

    expected_set = {str(d) for d in expected_device_ids} if expected_device_ids is not None else None

    if not effective_enabled:
        if discovered:
            raise _fail(
                "UnsupportedLayout",
                f"radleys_mya4 device(s) {sorted(discovered)!r} require explicit [public].mya4_empty_custody = true",
            )
        if expected_set:
            raise _fail(
                "UnsupportedLayout",
                "radleys_mya4 custody devices require explicit [public].mya4_empty_custody = true",
            )
        return []

    if expected_set is not None:
        if not expected_set:
            raise _fail("UnsupportedLayout", "mya4_empty_custody=true requires at least one radleys_mya4 device")
        if discovered != expected_set:
            raise _fail(
                "DeviceMismatch",
                f"Snapshot radleys_mya4 devices {sorted(discovered)!r} disagree with expected {sorted(expected_set)!r}",
            )
        target_ids = sorted(expected_set)
    else:
        if not discovered:
            raise _fail("UnsupportedLayout", "mya4_empty_custody=true requires at least one radleys_mya4 device")
        target_ids = sorted(discovered)

    scan_mya4_forbidden_device_keys(raw_pub_meta, "world_inspect.public_meta", include_domain_keys=True)
    assert isinstance(raw_devices, Mapping)
    raw_wid = world_inspect.get("world_id")
    world_id = raw_wid if type(raw_wid) is str and raw_wid.strip() else None

    expected_by_dev: dict[str, dict[str, str]] = {}
    for dev_id in target_ids:
        entry = raw_devices.get(dev_id)
        if not isinstance(entry, Mapping):
            raise _fail("DeviceMismatch", f"Public world snapshot missing Mya 4 device entry {dev_id!r}")
        occupied_map = _validate_single_mya4_device_snapshot(dev_id, entry, world_id=world_id)
        _validate_single_mya4_world_slots(dev_id, world_inspect.get("slots"), occupied_map)
        expected_by_dev[dev_id] = occupied_map

    _validate_mya4_carriers_and_no_jobs(
        set(target_ids),
        expected_by_dev,
        world_inspect,
        binding=binding,
        require_non_mya4_carrier_model=require_non_mya4_carrier_model,
    )
    return target_ids


def validate_mya4_projected_scene(
    projected_scene: Mapping[str, Any],
    mya4_device_ids: Iterable[str],
    *,
    require_non_mya4_carrier_model: bool = True,
) -> None:
    """Assert projected scene has zero Mya 4 ports/controls/native props, placeholder-only bench 10 mL vessels, and exact 4 unmapped slots."""
    mset = set(mya4_device_ids)
    if not mset:
        return
    readers = projected_scene.get("readers")
    devices = projected_scene.get("devices")
    if isinstance(readers, Mapping):
        for dev_id in sorted(mset):
            if dev_id in readers:
                raise _fail("InvalidSnapshot", f"Read-only Mya 4 device {dev_id!r} cannot appear in projected readers")
    if isinstance(devices, Mapping):
        for dev_id in sorted(mset):
            if dev_id in devices:
                raise _fail("InvalidSnapshot", f"Read-only Mya 4 device {dev_id!r} cannot expose shield, LED, or action controls")
    ws = projected_scene.get("world_stage")
    if not isinstance(ws, Mapping):
        raise _fail("InvalidSnapshot", "Projected scene missing world_stage")
    for port_id, port in (ws.get("ports") or {}).items():
        if isinstance(port, Mapping) and (
            port.get("device") in mset
            or (isinstance(port.get("slot"), (list, tuple)) and len(port["slot"]) == 2 and port["slot"][0] in mset)
            or port.get("device_mesh_node") in MYA4_FORBIDDEN_PROP_NODE_SET
        ):
            raise _fail("UnmeasuredSlotMapping", f"Projected world_stage forbids Mya 4 port {port_id!r}")
    for key in ("device_native_meshes", "device_mesh_state"):
        section = ws.get(key)
        if isinstance(section, Mapping):
            for dev_id in sorted(mset):
                if dev_id in section:
                    raise _fail("InvalidSnapshot", f"Projected world_stage.{key} cannot include Mya 4 device {dev_id!r}")

    stage_carrier_ids: set[str] = set()
    for cid, carrier in (ws.get("carriers") or {}).items():
        if not isinstance(carrier, Mapping):
            continue
        stage_carrier_ids.add(str(cid))
        slot = carrier.get("slot")
        visual = carrier.get("visual")
        fmt = carrier.get("format")
        if (
            (isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in mset)
            or (
                isinstance(visual, Mapping)
                and (
                    visual.get("device") in mset
                    or visual.get("node") in MYA4_FORBIDDEN_PROP_NODE_SET
                    or is_mya4_model_url(visual.get("model"))
                )
            )
        ):
            raise _fail("InvalidSnapshot", f"Projected carrier {cid!r} cannot bind to Mya 4 chassis or baked zone prop")
        if fmt == MYA4_VESSEL_10ML_FORMAT:
            if (
                not isinstance(visual, Mapping)
                or visual.get("kind") != "placeholder"
                or visual.get("format") != MYA4_VESSEL_10ML_FORMAT
                or type(visual.get("reason")) is not str
                or not visual["reason"].strip()
            ):
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Projected bench carrier {cid!r} ({MYA4_VESSEL_10ML_FORMAT}) must use neutral placeholder visual only",
                )
        elif require_non_mya4_carrier_model and isinstance(visual, Mapping) and visual.get("kind") == "placeholder":
            raise _fail(
                "UnmappedCarrierFormat",
                f"Projected non-Mya4 carrier {cid!r} ({fmt!r}) cannot degrade to placeholder when carrier models are required",
            )

    by_dev: dict[str, list[str]] = {dev_id: [] for dev_id in mset}
    for entry in ws.get("unmapped_slots") or ():
        if not isinstance(entry, Mapping):
            continue
        slot = entry.get("slot")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in mset:
            if entry.get("reason") != "unmapped_slot":
                raise _fail("InvalidSnapshot", f"Projected unmapped Mya 4 slot {list(slot)!r} must keep reason='unmapped_slot'")
            occ_cid = entry.get("carrier_id")
            if isinstance(occ_cid, str) and occ_cid in stage_carrier_ids:
                raise _fail(
                    "DuplicateCarrier",
                    f"Projected carrier {occ_cid!r} cannot appear simultaneously on stage and in unmapped Mya 4 slot {list(slot)!r}",
                )
            by_dev[slot[0]].append(str(slot[1]))
    for dev_id in sorted(mset):
        seen = by_dev[dev_id]
        if len(seen) != MYA4_SLOT_COUNT or set(seen) != MYA4_SLOT_ID_SET:
            raise _fail(
                "InvalidSnapshot",
                f"Projected world_stage.unmapped_slots for {dev_id!r} must contain exact 4 zone slots '1'..'4'",
            )


__all__ = [
    "MYA4_ACCEPTED_FORMATS",
    "MYA4_ASSET_ID",
    "MYA4_BENCH_VISUAL_POLICY",
    "MYA4_CHEM_ID",
    "MYA4_CUSTODY_STATE",
    "MYA4_FAMILY",
    "MYA4_FORBIDDEN_METADATA_KEYS",
    "MYA4_FORBIDDEN_PROP_NODE_SET",
    "MYA4_HANDOFF_MODE",
    "MYA4_HIDDEN_SHOWCASE_NODES",
    "MYA4_HIDDEN_SHOWCASE_NODE_SET",
    "MYA4_INTERNAL_MESHES",
    "MYA4_MODEL_BYTES",
    "MYA4_MODEL_SHA256",
    "MYA4_MODEL_URL",
    "MYA4_NATIVE_UP_AXIS",
    "MYA4_OPS_FORBIDDEN_NODES",
    "MYA4_OPS_MODEL_URL",
    "MYA4_PREVIEW_LABWARE_NODE",
    "MYA4_SHOWCASE_PROCESS_PROP_NODES",
    "MYA4_SHOWCASE_VESSEL_NODES",
    "MYA4_SLOT_COUNT",
    "MYA4_SLOT_IDS",
    "MYA4_SLOT_ID_SET",
    "MYA4_TRUTH_FORBIDDEN_KEYS",
    "MYA4_VESSEL_10ML_FORMAT",
    "WorldMya4Adapter",
    "canonical_mya4_empty_custody_descriptor",
    "extract_mya4_device_public_metadata",
    "is_mya4_model_url",
    "is_mya4_ops_model_url",
    "mya4_custody_enabled",
    "parse_mya4_device_metadata",
    "resolve_mya4_custody_view",
    "scan_mya4_forbidden_device_keys",
    "validate_mya4_layout_device",
    "validate_mya4_layout_isolation",
    "validate_mya4_projected_scene",
    "validate_mya4_public_snapshot",
    "validate_mya4_session_opt_in",
]
