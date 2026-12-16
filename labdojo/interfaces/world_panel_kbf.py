"""Read-only public slot panel bridge for formal ``binder_kbf`` sessions.

Modeled after ``labdojo.interfaces.world_panel_mya4``, this module provides the
pinned Z-up BINDER KBF 115 GLB witness (referencing
``docs/evidence/unified_lab_world_phase3/kbf_panel_anchor.md`` and Phase 2
``docs/evidence/unified_lab_world_phase2/kbf_shelf_anchor_evidence.md``),
permanent internal-mesh locking (including ``binder_kbf115__shelves``), single
measured lower-shelf static display anchor enforcement (``1 / 24`` mapped slot,
``23 / 24`` explicitly unmapped logical slots), S2/theta zero-leakage scanning,
and read-only public slot projection through ``world_panel_stage.py``.

Design invariants:
1. Pinned Z-up GLB & standalone ``stability-vial.glb`` contract: permits ONLY
   ``binder_kbf115.glb`` (3,358,604 B, pinned SHA-256) or
   ``binder_kbf115_inspection.glb`` (4,147,012 B, pinned SHA-256) with native
   ``up_axis = "Z"`` and ``preview_labware_node = "binder_kbf115__shelves"``,
   and maps ``stability_vial`` strictly to ``labware_stability_vial``
   (``models/stability-vial.glb``, 769,236 B, pinned SHA-256).
2. Single verified static display anchor only: enforces the exact Phase 2 /
   Wave V5 measured anchor ``virtual_kbf_lower_shelf_center_v1`` at panel Y-up
   ``[-0.00205, 0.5968, 0.144] m`` (raw Z-up ``[-0.00205, -0.144, 0.5968] m``)
   on the single designated anchor slot (default ``"1"``). All remaining 23
   logical slots MUST remain unmapped (no fabricated multi-slot 3D coordinates
   or robotic grasp coordinates; ``automated_grasp_supported`` remains False).
3. Permanent shelf & chamber locking: ``binder_kbf115__shelves``,
   ``binder_kbf115__interior_chamber``, ``binder_kbf115__rack_supports``, and
   ``binder_kbf115__cabinet`` are locked in ``device_internal_meshes`` and can
   never be bound as carrier meshes.
4. Zero S2 / theta leakage: recursively rejects ``kbf_logger_temperature_offset_c``,
   ``theta``, ``hidden_meta``, ``true_temperature_c``, ``true_humidity_rh``,
   non-confirmed transfer/uncertainty locks, and forged robotic grasp fields.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from math import isfinite
from typing import Any

from labdojo.interfaces.panel_views import PanelPortSpec, PanelSlotMappingError
from labdojo.interfaces.world_panel_stage import (
    WorldPanelStageBinding,
    project_world_inspect_to_panel_stage,
)
from labdojo.simulator.world_kbf_adapter import (
    KBF_ASSET_ID,
    KBF_CHEM_ID,
    KBF_DEFAULT_ANCHOR_SLOT_ID,
    KBF_INERT_FORMATS,
    KBF_SLOT_IDS,
    KBF_STATIC_DISPLAY_ANCHOR_ID,
    KBF_STATIC_DISPLAY_POSITION_PANEL_M,
    STABILITY_VIAL_ROOT_NODE,
    WorldKBFAdapter,
)


KBF_SOURCE_MODEL_URL: str = "models/binder_kbf115.glb"
KBF_SOURCE_MODEL_SHA256: str = "28f32fa4fc3e2912d8aa449a244d50c147a8705925aa758e98739740b984cf77"
KBF_SOURCE_MODEL_BYTES: int = 3358604

KBF_INSPECTION_MODEL_URL: str = "models/binder_kbf115_inspection.glb"
KBF_INSPECTION_MODEL_SHA256: str = "3b952d437af491d1b8aeefef3a5f8a3436431bb49b9ac84f2dcee2811341bf8a"
KBF_INSPECTION_MODEL_BYTES: int = 4147012

KBF_STABILITY_VIAL_MODEL_URL: str = "models/stability-vial.glb"
KBF_STABILITY_VIAL_SHA256: str = "9accbd1d13c5d136d73db9d0eccddb546c586694a5667f0c982d0b67a0643bc4"
KBF_STABILITY_VIAL_BYTES: int = 769236
KBF_STABILITY_VIAL_FORMAT: str = "stability_vial"
KBF_STABILITY_VIAL_BUILTIN_KEY: str = "labware_stability_vial"

KBF_NATIVE_UP_AXIS: str = "Z"
KBF_PREVIEW_LABWARE_NODE: str = "binder_kbf115__shelves"
KBF_WORKCELL_ACCESS_NODE: str = "binder_kbf115__outer_door"
KBF_SLOT_COUNT: int = len(KBF_SLOT_IDS)
KBF_SLOT_ID_SET: frozenset[str] = frozenset(KBF_SLOT_IDS)
KBF_STATIC_DISPLAY_POSITION_RAW_ZUP_M: tuple[float, float, float] = (-0.00205, -0.144, 0.5968)

KBF_PANEL_INTERNAL_MESHES: tuple[str, ...] = (
    "binder_kbf115__cabinet",
    "binder_kbf115__interior_chamber",
    "binder_kbf115__rack_supports",
    "binder_kbf115__shelves",
)
KBF_PANEL_INTERNAL_MESH_SET: frozenset[str] = frozenset(KBF_PANEL_INTERNAL_MESHES)

KBF_TRUTH_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "armed_faults",
    "armed_unconfirmed_slots",
    "hidden_meta",
    "hidden_state",
    "instrument.kbf_logger_temperature_offset_c",
    "kbf_logger_temperature_offset_c",
    "logger_offset_c",
    "logger_temp_offset_c",
    "pending_faults",
    "physical_positions",
    "raw_fault_schedule",
    "theta",
    "theta_values",
    "true_chamber_humidity_rh",
    "true_chamber_temperature_c",
    "true_humidity_rh",
    "true_temperature_c",
    "unconfirmed_slots",
})

KBF_FORBIDDEN_METADATA_KEYS: frozenset[str] = KBF_TRUTH_FORBIDDEN_KEYS | frozenset({
    "components",
    "hardware_endpoint",
    "physical_grasp_trajectory",
    "reagents",
    "real_hardware",
    "robot_grasp_pose",
    "sample_truth",
    "true_concentration_mg_l",
    "true_volume_ul",
    "wells",
})

_KBF_WORLD_SLOT_ALLOWED_KEYS: frozenset[str] = frozenset({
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

_KBF_NON_CONFIRMED_LOCK_KEYS: tuple[str, ...] = (
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
)

_KBF_LAYOUT_DEVICE_ALLOWED_KEYS: frozenset[str] = frozenset({
    "anchor_slot_id",
    "asset",
    "label",
    "model_key",
    "native_up_axis",
    "official_ops",
    "position_m",
    "stage_anchor",
    "up_axis",
    "view",
    "yaw_rad",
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


def is_kbf_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` points to the BINDER KBF 115 source or inspection GLB."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    if normalized in (KBF_SOURCE_MODEL_URL, KBF_INSPECTION_MODEL_URL):
        return True
    basename = normalized.rsplit("/", 1)[-1]
    return basename.startswith("binder_kbf115") and basename.endswith(".glb")


def is_kbf_inspection_model_url(model_path: object) -> bool:
    """Return True if ``model_path`` references ``binder_kbf115_inspection.glb``."""
    normalized = _normalize_model_url(model_path)
    if normalized is None:
        return False
    basename = normalized.rsplit("/", 1)[-1]
    return normalized == KBF_INSPECTION_MODEL_URL or basename == "binder_kbf115_inspection.glb"


def scan_kbf_forbidden_device_keys(
    value: Any,
    path: str,
    *,
    include_domain_keys: bool = False,
) -> None:
    """Reject hidden/truth/theta keys and fabricated robotic grasp keys."""
    forbidden = KBF_FORBIDDEN_METADATA_KEYS if include_domain_keys else KBF_TRUTH_FORBIDDEN_KEYS
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if type(key) is not str:
                raise _fail("InvalidSnapshot", f"non-string key inside {path}")
            if key in forbidden:
                raise _fail(
                    "ForbiddenSnapshotKey",
                    f"forbidden binder_kbf non-public or truth key {key!r} inside {path}",
                )
            scan_kbf_forbidden_device_keys(nested, f"{path}.{key}", include_domain_keys=include_domain_keys)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            scan_kbf_forbidden_device_keys(item, f"{path}[{idx}]", include_domain_keys=include_domain_keys)


def canonical_kbf_anchor_descriptor(
    anchor_slot_id: str = KBF_DEFAULT_ANCHOR_SLOT_ID,
    *,
    official_ops: bool = True,
) -> dict[str, Any]:
    """Return the normalized single-anchor static display descriptor for ``binder_kbf``."""
    sid = _require_str(anchor_slot_id, field="anchor_slot_id")
    if sid not in KBF_SLOT_ID_SET:
        raise _fail("InvalidPortSpec", f"anchor_slot_id must be in '1'..'24', got {sid!r}")
    return {
        "anchor_id": KBF_STATIC_DISPLAY_ANCHOR_ID,
        "anchor_slot_id": sid,
        "mapped_slot_count": 1,
        "unmapped_slot_count": KBF_SLOT_COUNT - 1,
        "accepted_formats": list(KBF_INERT_FORMATS),
        "static_display_position_panel_m": list(KBF_STATIC_DISPLAY_POSITION_PANEL_M),
        "static_display_position_raw_zup_m": list(KBF_STATIC_DISPLAY_POSITION_RAW_ZUP_M),
        "physical_grasp_coordinates_m": None,
        "automated_grasp_supported": False,
        "official_ops": bool(official_ops),
        "internal_meshes": list(KBF_PANEL_INTERNAL_MESHES),
    }


def resolve_kbf_panel_view(
    raw_view: Mapping[str, Any] | None,
    *,
    official_ops: bool = True,
) -> dict[str, Any]:
    """Build a strictly pinned Z-up panel view for read-only ``binder_kbf`` projection."""
    if not isinstance(raw_view, Mapping):
        raise _fail("InvalidPortSpec", "binder_kbf catalog view is missing")
    model_url = _normalize_model_url(raw_view.get("model"))
    expected_url = KBF_INSPECTION_MODEL_URL if official_ops else KBF_SOURCE_MODEL_URL
    if model_url not in (KBF_SOURCE_MODEL_URL, KBF_INSPECTION_MODEL_URL):
        raise _fail("InvalidPortSpec", f"binder_kbf view must resolve to pinned KBF GLB, got {raw_view.get('model')!r}")
    if official_ops is False and model_url == KBF_INSPECTION_MODEL_URL:
        raise _fail("InvalidPortSpec", "binder_kbf default mode forbids derived inspection GLB")
    if raw_view.get("up_axis") != KBF_NATIVE_UP_AXIS:
        raise _fail("InvalidPortTransform", f"binder_kbf view must preserve native {KBF_NATIVE_UP_AXIS}-up axis")
    preview_node = raw_view.get("preview_labware_node")
    if preview_node != KBF_PREVIEW_LABWARE_NODE:
        raise _fail("InvalidPortSpec", f"binder_kbf view must preserve preview_labware_node={KBF_PREVIEW_LABWARE_NODE!r}")
    display_name = raw_view.get("display_name")
    if type(display_name) is not str or not display_name.strip():
        display_name = "BINDER KBF 115"
    catalog_id = raw_view.get("catalog_id")
    if type(catalog_id) is not str or not catalog_id.strip():
        catalog_id = KBF_CHEM_ID
    elif catalog_id.strip() != KBF_CHEM_ID:
        raise _fail("InvalidPortSpec", f"binder_kbf catalog_id must be {KBF_CHEM_ID!r}")
    return {
        "model": expected_url if official_ops and model_url == KBF_INSPECTION_MODEL_URL else model_url,
        "catalog_id": catalog_id.strip(),
        "display_name": display_name.strip(),
        "up_axis": KBF_NATIVE_UP_AXIS,
        "preview_labware_node": KBF_PREVIEW_LABWARE_NODE,
        "workcell_access_node": KBF_WORKCELL_ACCESS_NODE,
    }


def extract_kbf_device_public_metadata(dev_id: str, adapter: WorldKBFAdapter) -> dict[str, Any]:
    """Extract read-only public metadata for a hosted ``WorldKBFAdapter``."""
    pub = adapter.inspect()
    anchor = pub["stage_anchor"]
    anchor_slot_id = str(anchor["anchor_slot"][1])
    if anchor_slot_id not in KBF_SLOT_ID_SET:
        raise _fail("InvalidSnapshot", f"binder_kbf {dev_id!r} anchor_slot_id {anchor_slot_id!r} out of range")
    return {
        "asset": KBF_ASSET_ID,
        "catalog_id": KBF_CHEM_ID,
        "official_ops": bool(pub["official_ops"]),
        "internal_meshes": list(KBF_PANEL_INTERNAL_MESHES),
        "measured_slots": [anchor_slot_id],
        "measured_stage_anchors": [
            {
                "slot_id": anchor_slot_id,
                "anchor_id": KBF_STATIC_DISPLAY_ANCHOR_ID,
                "position_panel_m": list(KBF_STATIC_DISPLAY_POSITION_PANEL_M),
            }
        ],
        "slot_count": KBF_SLOT_COUNT,
        "accepted_formats": list(KBF_INERT_FORMATS),
        "automated_grasp_supported": False,
    }


def validate_kbf_layout_device(
    dev_id: str,
    raw_dev_cfg: Mapping[str, Any],
    dev_layout: Mapping[str, Any],
    raw_models: Mapping[str, Any],
    *,
    official_ops: bool = True,
) -> None:
    """Validate explicit panel layout declaration for a ``binder_kbf`` device."""
    scan_kbf_forbidden_device_keys(raw_dev_cfg, f"layout.devices[{dev_id!r}]", include_domain_keys=True)
    extra = sorted(set(raw_dev_cfg.keys()) - _KBF_LAYOUT_DEVICE_ALLOWED_KEYS)
    if extra:
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] contains unsupported KBF field(s): {extra}")
    view_out = dev_layout.get("view")
    if not isinstance(view_out, Mapping):
        raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] missing resolved panel view")
    resolve_kbf_panel_view(view_out, official_ops=official_ops)
    if "model_key" in raw_dev_cfg and raw_dev_cfg["model_key"] is not None:
        mk = _require_str(raw_dev_cfg["model_key"], field=f"layout.devices[{dev_id!r}].model_key")
        info = raw_models.get(mk)
        if not isinstance(info, Mapping):
            raise _fail("InvalidPortSpec", f"layout.devices[{dev_id!r}] references unknown model_key {mk!r}")
        mpath = _normalize_model_url(info.get("path"))
        if mpath == KBF_SOURCE_MODEL_URL:
            exp_sha, exp_bytes = KBF_SOURCE_MODEL_SHA256, KBF_SOURCE_MODEL_BYTES
        elif mpath == KBF_INSPECTION_MODEL_URL:
            exp_sha, exp_bytes = KBF_INSPECTION_MODEL_SHA256, KBF_INSPECTION_MODEL_BYTES
        else:
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].path is not a pinned KBF GLB")
        if "sha256" in info and info["sha256"] != exp_sha:
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].sha256 disagrees with pinned KBF digest")
        if "bytes" in info and (type(info["bytes"]) is not int or info["bytes"] != exp_bytes):
            raise _fail("InvalidPortSpec", f"layout.models[{mk!r}].bytes disagrees with pinned KBF size")


def validate_kbf_layout_isolation(
    kbf_device_ids: Iterable[str],
    *,
    anchor_slot_by_dev: Mapping[str, str],
    slot_port_map: Mapping[tuple[str, str], Any],
    raw_ports: Mapping[str, Any],
    carrier_models: Mapping[str, Mapping[str, str]],
    device_internal_meshes: Mapping[str, Iterable[str]],
) -> None:
    """Enforce single verified static anchor slot, locked shelves, and standalone stability-vial model."""
    kset = set(kbf_device_ids)
    for fmt, ref in sorted(carrier_models.items()):
        if not isinstance(ref, Mapping):
            continue
        dev = ref.get("device")
        node = ref.get("node")
        if dev in kset or node in KBF_PANEL_INTERNAL_MESH_SET or is_kbf_model_url(ref.get("model")):
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] cannot borrow binder_kbf chassis or shelves")
        if fmt == KBF_STABILITY_VIAL_FORMAT and (
            dev != KBF_STABILITY_VIAL_BUILTIN_KEY or node != STABILITY_VIAL_ROOT_NODE
        ):
            raise _fail(
                "IncompatibleCarrierFormat",
                f"carrier_models['stability_vial'] must bind {KBF_STABILITY_VIAL_BUILTIN_KEY}/{STABILITY_VIAL_ROOT_NODE}",
            )
        if kset and dev not in _STANDALONE_BUILTIN_KEYS:
            raise _fail("InvalidPortSpec", f"carrier_models[{fmt!r}] must use an independent builtin labware asset")

    if not kset:
        return

    for dev_id in sorted(kset):
        declared = set(device_internal_meshes.get(dev_id, ()))
        missing = sorted(KBF_PANEL_INTERNAL_MESH_SET - declared)
        if missing:
            raise _fail(
                "DuplicateInternalMesh",
                f"Panel layout must lock internal meshes {missing} for binder_kbf device {dev_id!r}",
            )

    for slot_key, spec in sorted(slot_port_map.items()):
        owner, sid = slot_key
        if getattr(spec, "device_mesh_node", None) in KBF_PANEL_INTERNAL_MESH_SET:
            raise _fail("DuplicateInternalMesh", f"Slot {list(slot_key)!r} cannot bind KBF internal mesh")
        if owner in kset:
            allowed_slot = anchor_slot_by_dev.get(owner, KBF_DEFAULT_ANCHOR_SLOT_ID)
            if sid != allowed_slot:
                raise _fail(
                    "UnmeasuredSlotMapping",
                    f"binder_kbf {owner!r} forbids mapping unmeasured logical slot {sid!r} (only {allowed_slot!r} is verified)",
                )
            if getattr(spec, "native_mesh", False):
                raise _fail("InvalidPortSpec", f"binder_kbf anchor slot {owner}.{sid} must use standalone stability_vial, not native_mesh")

    for raw_port_id, raw_port in sorted(raw_ports.items()):
        if isinstance(raw_port, Mapping) and raw_port.get("device") in kset:
            dev_id = str(raw_port["device"])
            allowed_slot = anchor_slot_by_dev.get(dev_id, KBF_DEFAULT_ANCHOR_SLOT_ID)
            if raw_port_id != f"{dev_id}.{allowed_slot}":
                raise _fail(
                    "UnmeasuredSlotMapping",
                    f"binder_kbf {dev_id!r} forbids forged port {raw_port_id!r} outside verified anchor {dev_id}.{allowed_slot}",
                )


def _entry_is_kbf(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    pub = entry.get("public") if isinstance(entry.get("public"), Mapping) else entry
    return pub.get("asset") == KBF_ASSET_ID or pub.get("asset_id") == KBF_ASSET_ID


def _validate_single_kbf_device_snapshot(
    dev_id: str,
    entry: Mapping[str, Any],
    *,
    expected_anchor_slot: str | None = None,
) -> tuple[dict[str, str], str]:
    scan_kbf_forbidden_device_keys(entry, f"world_inspect.devices[{dev_id!r}]", include_domain_keys=True)
    pub = entry.get("public")
    if not isinstance(pub, Mapping):
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} missing public state mapping")
    if pub.get("asset") != KBF_ASSET_ID and pub.get("asset_id") != KBF_ASSET_ID:
        raise _fail("DeviceMismatch", f"KBF device {dev_id!r} asset disagrees with {KBF_ASSET_ID!r}")
    if "chem_id" in pub and pub["chem_id"] != KBF_CHEM_ID:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} chem_id must be {KBF_CHEM_ID!r}")
    if pub.get("automated_grasp_supported") is not False:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} must report automated_grasp_supported=False")

    positions = pub.get("positions")
    if not isinstance(positions, Mapping) or set(positions.keys()) != KBF_SLOT_ID_SET:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} public.positions must cover exact slots '1'..'24'")
    occupied: dict[str, str] = {}
    seen: set[str] = set()
    for sid in KBF_SLOT_IDS:
        val = positions[sid]
        if val is None:
            continue
        cid = _require_str(val, field=f"devices.{dev_id}.public.positions[{sid!r}]", error_id="InvalidSnapshot")
        if cid in seen:
            raise _fail("DuplicateCarrier", f"KBF device {dev_id!r} claims carrier {cid!r} in multiple slots")
        seen.add(cid)
        occupied[sid] = cid

    anchor = pub.get("stage_anchor")
    if not isinstance(anchor, Mapping):
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} missing stage_anchor metadata")
    if anchor.get("anchor_id") != KBF_STATIC_DISPLAY_ANCHOR_ID:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} anchor_id disagrees with {KBF_STATIC_DISPLAY_ANCHOR_ID!r}")
    if anchor.get("physical_grasp_coordinates_m") is not None or anchor.get("automated_grasp_supported") is not False:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} forbids fabricated physical_grasp_coordinates_m")
    pos_panel = anchor.get("static_display_position_panel_m")
    if (
        not isinstance(pos_panel, (list, tuple))
        or len(pos_panel) != 3
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v)) for v in pos_panel)
        or max(abs(float(a) - b) for a, b in zip(pos_panel, KBF_STATIC_DISPLAY_POSITION_PANEL_M)) > 1e-6
    ):
        raise _fail(
            "InvalidPortTransform",
            f"KBF device {dev_id!r} static_display_position_panel_m disagrees with verified GLB anchor",
        )
    raw_anchor_slot = anchor.get("anchor_slot")
    if (
        not isinstance(raw_anchor_slot, (list, tuple))
        or len(raw_anchor_slot) != 2
        or raw_anchor_slot[0] != dev_id
        or raw_anchor_slot[1] not in KBF_SLOT_ID_SET
    ):
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} stage_anchor.anchor_slot is invalid")
    anchor_slot_id = str(raw_anchor_slot[1])
    if expected_anchor_slot is not None and anchor_slot_id != expected_anchor_slot:
        raise _fail("InvalidSnapshot", f"KBF device {dev_id!r} anchor_slot disagrees with expected {expected_anchor_slot!r}")

    return occupied, anchor_slot_id


def validate_kbf_public_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    expected_device_ids: Iterable[str] | None = None,
    anchor_slot_by_dev: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Validate read-only ``binder_kbf`` invariants on a public ``LabWorld.inspect()`` snapshot.

    Returns ``{device_id: anchor_slot_id}`` for every validated KBF device.
    """
    if not isinstance(world_inspect, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot must be a mapping")
    raw_devices = world_inspect.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, Mapping):
            raise _fail("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
        scan_kbf_forbidden_device_keys(raw_devices, "world_inspect.devices", include_domain_keys=False)

    scan_kbf_forbidden_device_keys(world_inspect.get("public_meta"), "world_inspect.public_meta", include_domain_keys=True)
    discovered = sorted(
        _require_str(k, field="world_inspect.devices key", error_id="InvalidSnapshot")
        for k, v in (raw_devices or {}).items()
        if _entry_is_kbf(v)
    )
    target_ids = sorted(set(expected_device_ids)) if expected_device_ids is not None else discovered
    if not target_ids:
        return {}
    if discovered != target_ids:
        raise _fail("DeviceMismatch", f"Snapshot binder_kbf devices {discovered!r} disagree with expected {target_ids!r}")

    raw_slots = world_inspect.get("slots")
    raw_carriers = world_inspect.get("carriers")
    if not isinstance(raw_slots, Mapping) or not isinstance(raw_carriers, Mapping):
        raise _fail("InvalidSnapshot", "Public world snapshot missing slots or carriers mapping")

    anchors_out: dict[str, str] = {}
    occupied_by_carrier: dict[str, tuple[str, str]] = {}
    for dev_id in target_ids:
        exp_slot = anchor_slot_by_dev.get(dev_id) if anchor_slot_by_dev else None
        occ_map, anchor_slot_id = _validate_single_kbf_device_snapshot(
            dev_id,
            raw_devices[dev_id],
            expected_anchor_slot=exp_slot,
        )
        anchors_out[dev_id] = anchor_slot_id
        dev_slots = raw_slots.get(dev_id)
        if not isinstance(dev_slots, Mapping) or set(dev_slots.keys()) != KBF_SLOT_ID_SET:
            raise _fail("InvalidSnapshot", f"Snapshot slots[{dev_id!r}] must contain exact slots '1'..'24'")
        for sid in KBF_SLOT_IDS:
            se = dev_slots[sid]
            if not isinstance(se, Mapping):
                raise _fail("InvalidSnapshot", f"KBF slot {dev_id}.{sid} must be a mapping")
            extra_s = sorted(set(se.keys()) - _KBF_WORLD_SLOT_ALLOWED_KEYS)
            if extra_s:
                raise _fail("ForbiddenSnapshotKey", f"KBF slot {dev_id}.{sid} has unsupported key(s): {extra_s}")
            for lk in _KBF_NON_CONFIRMED_LOCK_KEYS:
                if se.get(lk) is not None:
                    raise _fail("InvalidSnapshot", f"KBF slot {dev_id}.{sid} holds non-confirmed lock {lk!r}")
            occ = se.get("occupant")
            if occ != occ_map.get(sid):
                raise _fail("InvalidSnapshot", f"KBF slot {dev_id}.{sid} occupant disagrees with device positions")
            if isinstance(occ, str):
                if occ in occupied_by_carrier:
                    raise _fail("DuplicateCarrier", f"Carrier {occ!r} occupies multiple KBF slots")
                occupied_by_carrier[occ] = (dev_id, sid)
                centry = raw_carriers.get(occ)
                if not isinstance(centry, Mapping) or centry.get("format") not in KBF_INERT_FORMATS:
                    raise _fail("IncompatibleCarrierFormat", f"Carrier {occ!r} seated in KBF must be stability_vial")
                scan_kbf_forbidden_device_keys(centry, f"world_inspect.carriers[{occ!r}]", include_domain_keys=True)

    return anchors_out


def validate_kbf_projected_scene(
    projected_scene: Mapping[str, Any],
    kbf_device_ids: Iterable[str],
    *,
    anchor_slot_by_dev: Mapping[str, str] | None = None,
) -> None:
    """Assert projected scene has exact 1 mapped KBF anchor port, 23 unmapped KBF slots, and zero S2 leaks."""
    kset = set(kbf_device_ids)
    if not kset:
        return
    scan_kbf_forbidden_device_keys(projected_scene, "projected_scene", include_domain_keys=False)
    ws = projected_scene.get("world_stage")
    if not isinstance(ws, Mapping):
        raise _fail("InvalidSnapshot", "Projected scene missing world_stage")

    ports = ws.get("ports") or {}
    for dev_id in sorted(kset):
        anchor_slot = (anchor_slot_by_dev or {}).get(dev_id, KBF_DEFAULT_ANCHOR_SLOT_ID)
        expected_port_id = f"{dev_id}.{anchor_slot}"
        dev_ports = [pid for pid, p in ports.items() if isinstance(p, Mapping) and p.get("device") == dev_id]
        if dev_ports != [expected_port_id]:
            raise _fail(
                "UnmeasuredSlotMapping",
                f"Projected world_stage for binder_kbf {dev_id!r} must map only [{expected_port_id!r}], got {dev_ports!r}",
            )

    stage_cids: set[str] = set()
    for cid, carrier in (ws.get("carriers") or {}).items():
        if not isinstance(carrier, Mapping):
            continue
        stage_cids.add(str(cid))
        slot = carrier.get("slot")
        visual = carrier.get("visual")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in kset:
            if not isinstance(visual, Mapping) or visual.get("device") != KBF_STABILITY_VIAL_BUILTIN_KEY:
                raise _fail(
                    "IncompatibleCarrierFormat",
                    f"Projected KBF carrier {cid!r} must render using {KBF_STABILITY_VIAL_BUILTIN_KEY!r}",
                )

    by_dev: dict[str, list[str]] = {d: [] for d in kset}
    for entry in ws.get("unmapped_slots") or ():
        if not isinstance(entry, Mapping):
            continue
        slot = entry.get("slot")
        if isinstance(slot, (list, tuple)) and len(slot) == 2 and slot[0] in kset:
            occ = entry.get("carrier_id")
            if isinstance(occ, str) and occ in stage_cids:
                raise _fail("DuplicateCarrier", f"Carrier {occ!r} appears both on stage and in unmapped KBF slot")
            by_dev[slot[0]].append(str(slot[1]))
    for dev_id in sorted(kset):
        anchor_slot = (anchor_slot_by_dev or {}).get(dev_id, KBF_DEFAULT_ANCHOR_SLOT_ID)
        expected_unmapped = KBF_SLOT_ID_SET - {anchor_slot}
        if set(by_dev[dev_id]) != expected_unmapped or len(by_dev[dev_id]) != KBF_SLOT_COUNT - 1:
            raise _fail(
                "InvalidSnapshot",
                f"Projected unmapped_slots for {dev_id!r} must contain exact 23 logical slots excluding {anchor_slot!r}",
            )


def project_kbf_world_stage(
    world_inspect: Mapping[str, Any],
    *,
    device_ids: Iterable[str] | None = None,
    anchor_slot_by_dev: Mapping[str, str] | None = None,
    bench_slot_port_map: Mapping[tuple[str, str], PanelPortSpec] | None = None,
) -> dict[str, Any]:
    """Read-only public slot projection bridge for ``binder_kbf`` on ``LabWorld``."""
    anchors = validate_kbf_public_snapshot(
        world_inspect,
        expected_device_ids=device_ids,
        anchor_slot_by_dev=anchor_slot_by_dev,
    )
    target_ids = sorted(anchors.keys())
    slot_port_map: dict[tuple[str, str], PanelPortSpec] = dict(bench_slot_port_map or {})
    for dev_id in target_ids:
        sid = anchors[dev_id]
        slot_port_map[(dev_id, sid)] = PanelPortSpec(
            port_id=f"{dev_id}.{sid}",
            device=dev_id,
            slot_kind="incubator",
            native_mesh=False,
            accepts=KBF_INERT_FORMATS,
        )
    carrier_models = {
        KBF_STABILITY_VIAL_FORMAT: {
            "device": KBF_STABILITY_VIAL_BUILTIN_KEY,
            "node": STABILITY_VIAL_ROOT_NODE,
        }
    }
    internal_meshes = {dev_id: KBF_PANEL_INTERNAL_MESHES for dev_id in target_ids}
    validate_kbf_layout_isolation(
        target_ids,
        anchor_slot_by_dev=anchors,
        slot_port_map=slot_port_map,
        raw_ports={},
        carrier_models=carrier_models,
        device_internal_meshes=internal_meshes,
    )
    binding = WorldPanelStageBinding(
        slot_port_map=slot_port_map,
        carrier_models=carrier_models,
        device_internal_meshes=internal_meshes,
        layout_id="binder_kbf_readonly_single_anchor_v1",
    )
    world_stage = project_world_inspect_to_panel_stage(
        world_inspect,
        binding,
        unmapped_policy="report",
        require_carrier_model=True,
    )
    public_devices: dict[str, dict[str, Any]] = {}
    for dev_id in target_ids:
        pub = world_inspect["devices"][dev_id]["public"]
        public_devices[dev_id] = {
            "asset_id": KBF_ASSET_ID,
            "catalog_id": KBF_CHEM_ID,
            "state": pub["state"],
            "official_ops": bool(pub["official_ops"]),
            "door_open": bool(pub.get("door_open", False)),
            "chamber_temperature_c": float(pub["chamber_temperature_c"]),
            "chamber_humidity_rh": float(pub["chamber_humidity_rh"]),
            "anchor_slot_id": anchors[dev_id],
            "anchor_id": KBF_STATIC_DISPLAY_ANCHOR_ID,
            "static_display_position_panel_m": list(KBF_STATIC_DISPLAY_POSITION_PANEL_M),
            "unmapped_slot_count": KBF_SLOT_COUNT - 1,
            "automated_grasp_supported": False,
        }
    projected = {"world_stage": world_stage, "kbf_devices": public_devices}
    validate_kbf_projected_scene(projected, target_ids, anchor_slot_by_dev=anchors)
    return projected


__all__ = [
    "KBF_ASSET_ID",
    "KBF_CHEM_ID",
    "KBF_DEFAULT_ANCHOR_SLOT_ID",
    "KBF_FORBIDDEN_METADATA_KEYS",
    "KBF_INERT_FORMATS",
    "KBF_INSPECTION_MODEL_BYTES",
    "KBF_INSPECTION_MODEL_SHA256",
    "KBF_INSPECTION_MODEL_URL",
    "KBF_NATIVE_UP_AXIS",
    "KBF_PANEL_INTERNAL_MESHES",
    "KBF_PANEL_INTERNAL_MESH_SET",
    "KBF_PREVIEW_LABWARE_NODE",
    "KBF_SLOT_COUNT",
    "KBF_SLOT_IDS",
    "KBF_SLOT_ID_SET",
    "KBF_SOURCE_MODEL_BYTES",
    "KBF_SOURCE_MODEL_SHA256",
    "KBF_SOURCE_MODEL_URL",
    "KBF_STABILITY_VIAL_BUILTIN_KEY",
    "KBF_STABILITY_VIAL_BYTES",
    "KBF_STABILITY_VIAL_FORMAT",
    "KBF_STABILITY_VIAL_MODEL_URL",
    "KBF_STABILITY_VIAL_SHA256",
    "KBF_STATIC_DISPLAY_ANCHOR_ID",
    "KBF_STATIC_DISPLAY_POSITION_PANEL_M",
    "KBF_STATIC_DISPLAY_POSITION_RAW_ZUP_M",
    "KBF_TRUTH_FORBIDDEN_KEYS",
    "KBF_WORKCELL_ACCESS_NODE",
    "STABILITY_VIAL_ROOT_NODE",
    "WorldKBFAdapter",
    "canonical_kbf_anchor_descriptor",
    "extract_kbf_device_public_metadata",
    "is_kbf_inspection_model_url",
    "is_kbf_model_url",
    "project_kbf_world_stage",
    "resolve_kbf_panel_view",
    "scan_kbf_forbidden_device_keys",
    "validate_kbf_layout_device",
    "validate_kbf_layout_isolation",
    "validate_kbf_projected_scene",
    "validate_kbf_public_snapshot",
]
