"""Public bridge from ``LabWorld.inspect()`` JSON snapshots to §4.1 panel stage projections.

This module connects device-grouped public world snapshots produced by
``LabWorld.inspect()`` (live in-memory dicts or JSON-deserialized replay dicts) to
``labdojo.interfaces.panel_views.project_world_slots_to_panel_stage()``.

Design invariants:
1. Reads ONLY strictly whitelisted public slot occupancy and carrier visual fields.
   Never reads ``devices`` internal or public state, well contents, sample metadata,
   ground truth, or hidden metadata.
2. Only confirmed slot occupancy (``occupant`` with exclusive slot state and carrier
   ``state == "occupied"`` when declared) projects as a seated carrier. Reserved,
   in-transit (source-locked), and uncertain-location states never prematurely render
   a carrier.
3. Never guesses or backfills slot occupancy from ``carriers[cid]["location"]``,
   ``confirmed_slot``, or ``candidate_slots``.
4. Reuses ``PanelPortSpec``, ``normalize_slot_port_map``,
   ``project_world_slots_to_panel_stage``, ``canonical_panel_stage_bytes``, and
   ``verify_panel_stage_invariants`` from ``labdojo.interfaces.panel_views`` without
   modifying runtime server routes or historical replay paths.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from labdojo.interfaces.panel_views import (
    PANEL_STAGE_SCHEMA_VERSION,
    PanelPortSpec,
    PanelSlotMappingError,
    canonical_panel_stage_bytes,
    normalize_slot_port_map,
    project_world_slots_to_panel_stage,
    verify_panel_stage_invariants,
)

WORLD_INSPECT_ALLOWED_TOP_KEYS = frozenset({
    "world_id",
    "public_meta",
    "carriers",
    "devices",
    "slots",
    "time_s",
    "time_us",
    "next_deadline_s",
    "active_jobs",
    "terminal_jobs",
    "receipts",
    "lineage",
})
WORLD_SLOT_ALLOWED_KEYS = frozenset({
    "slot",
    "available",
    "occupant",
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
    "blocked",
    "block_reason",
})
WORLD_NON_CONFIRMED_LOCK_KEYS = (
    "reserved_by_transfer",
    "reserved_for_carrier",
    "source_lock_transfer",
    "source_lock_carrier",
    "uncertain_carrier",
)
WORLD_CARRIER_ALLOWED_KEYS = frozenset({
    "id",
    "carrier_id",
    "format",
    "category",
    "label",
    "location",
    "sealed",
    "well_count",
    "well_capacity_ul",
    "well_area_mm2",
    "public_meta",
    "state",
    "confirmed_slot",
    "candidate_slots",
})
_CONFIRMED_CARRIER_STATE = "occupied"


def _require_nonempty_str(value: object, *, name: str, error_id: str = "InvalidSnapshot") -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise PanelSlotMappingError(
            error_id,
            f"{name} must be a non-empty string without surrounding whitespace",
            details={"field": name},
        )
    return value


def _coerce_slot_pair(value: object, *, name: str) -> tuple[str, str]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"{name} must be a 2-element (device_id, slot_id) tuple or list",
            details={"field": name},
        )
    return (
        _require_nonempty_str(value[0], name=f"{name}[0]"),
        _require_nonempty_str(value[1], name=f"{name}[1]"),
    )


@dataclass(frozen=True)
class WorldPanelStageBinding:
    """Validated reusable panel stage binding for live and replay world projections."""

    slot_port_map: dict[tuple[str, str], PanelPortSpec]
    carrier_models: dict[str, dict[str, str]]
    device_internal_meshes: dict[str, tuple[str, ...]]
    layout_id: str | None = None

    def __post_init__(self) -> None:
        normalized_internal: dict[str, tuple[str, ...]] = {}
        for dev in sorted(self.device_internal_meshes):
            dev_name = _require_nonempty_str(dev, name="device", error_id="InvalidPortSpec")
            nodes = self.device_internal_meshes[dev]
            if isinstance(nodes, str) or not isinstance(nodes, Iterable):
                raise PanelSlotMappingError("InvalidPortSpec", f"internal meshes for {dev_name!r} must be an iterable")
            seen: set[str] = set()
            clean_nodes: list[str] = []
            for raw_node in nodes:
                node = _require_nonempty_str(raw_node, name="internal mesh node", error_id="InvalidPortSpec")
                if node in seen:
                    raise PanelSlotMappingError(
                        "DuplicateInternalMesh",
                        f"device {dev_name!r} declares internal mesh {node!r} more than once",
                        details={"device": dev_name, "node": node},
                    )
                seen.add(node)
                clean_nodes.append(node)
            normalized_internal[dev_name] = tuple(sorted(clean_nodes))

        normalized_map = normalize_slot_port_map(
            self.slot_port_map,
            device_internal_meshes=normalized_internal,
        )

        normalized_models: dict[str, dict[str, str]] = {}
        for fmt in sorted(self.carrier_models):
            fmt_name = _require_nonempty_str(fmt, name="carrier format", error_id="InvalidPortSpec")
            spec = self.carrier_models[fmt]
            if not isinstance(spec, Mapping):
                raise PanelSlotMappingError("InvalidPortSpec", f"carrier model for {fmt_name!r} must be a mapping")
            device = _require_nonempty_str(spec.get("device"), name="carrier_models.device", error_id="InvalidPortSpec")
            node = _require_nonempty_str(spec.get("node"), name="carrier_models.node", error_id="InvalidPortSpec")
            if node in normalized_internal.get(device, ()):
                raise PanelSlotMappingError(
                    "DuplicateInternalMesh",
                    f"carrier format {fmt_name!r} cannot reuse internal device mesh {device}.{node}",
                    details={"format": fmt_name, "device": device, "node": node},
                )
            normalized_models[fmt_name] = {"device": device, "node": node}

        if self.layout_id is not None:
            _require_nonempty_str(self.layout_id, name="layout_id", error_id="InvalidPortSpec")

        object.__setattr__(self, "slot_port_map", normalized_map)
        object.__setattr__(self, "carrier_models", normalized_models)
        object.__setattr__(self, "device_internal_meshes", normalized_internal)


def load_panel_stage_binding_from_layout_spec(
    layout_spec: Mapping[str, Any] | Path | str,
) -> WorldPanelStageBinding:
    """Load a validated ``WorldPanelStageBinding`` from a Phase 2 stage layout JSON or mapping."""
    if isinstance(layout_spec, (str, Path)):
        raw = json.loads(Path(layout_spec).read_text(encoding="utf-8"))
    elif isinstance(layout_spec, Mapping):
        raw = layout_spec
    else:
        raise PanelSlotMappingError(
            "InvalidPortSpec",
            f"layout_spec must be a Mapping, Path, or str, got {type(layout_spec).__name__}",
        )

    if "projection_inputs" in raw and isinstance(raw["projection_inputs"], Mapping):
        section = raw["projection_inputs"]
    elif "projection_example" in raw and isinstance(raw["projection_example"], Mapping):
        section = raw["projection_example"]
    else:
        section = raw

    if "slot_port_map_entries" in section:
        entries = section["slot_port_map_entries"]
        if not isinstance(entries, list):
            raise PanelSlotMappingError("InvalidPortSpec", "slot_port_map_entries must be a list")
        slot_port_map: dict[tuple[str, str], Any] = {}
        for idx, entry in enumerate(entries):
            if not isinstance(entry, Mapping) or "slot" not in entry or "port_spec" not in entry:
                raise PanelSlotMappingError(
                    "InvalidPortSpec",
                    f"slot_port_map_entries[{idx}] must be a mapping with 'slot' and 'port_spec'",
                )
            slot_key = _coerce_slot_pair(entry["slot"], name=f"slot_port_map_entries[{idx}].slot")
            if slot_key in slot_port_map:
                raise PanelSlotMappingError(
                    "InvalidPortSpec",
                    f"duplicate slot {slot_key} in slot_port_map_entries",
                    details={"slot": list(slot_key)},
                )
            slot_port_map[slot_key] = entry["port_spec"]
    elif "slot_port_map" in section and isinstance(section["slot_port_map"], Mapping):
        slot_port_map = dict(section["slot_port_map"])
    else:
        raise PanelSlotMappingError(
            "InvalidPortSpec",
            "layout_spec must contain 'slot_port_map_entries' or 'slot_port_map'",
        )

    carrier_models = section.get("carrier_models") or {}
    device_internal_meshes = section.get("device_internal_meshes") or {}
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), Mapping) else {}
    layout_id = metadata.get("example_layout_id") or section.get("example_layout_id") or raw.get("layout_id")

    return WorldPanelStageBinding(
        slot_port_map=slot_port_map,
        carrier_models=carrier_models,
        device_internal_meshes=device_internal_meshes,
        layout_id=layout_id,
    )


def extract_public_world_slot_snapshot(
    world_inspect: Mapping[str, Any],
    *,
    reject_non_public_keys: bool = True,
) -> dict[str, Any]:
    """Extract a flat public ``{slots, carriers}`` panel input from ``LabWorld.inspect()``.

    Reads only slots and carrier display fields. Public clock, job, receipt, lineage,
    device, and metadata values do not affect the stage. Only confirmed occupants
    without conflicting reservation, source-lock, or uncertain markers are projected.
    """
    if not isinstance(world_inspect, Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "world_inspect must be a mapping")

    if reject_non_public_keys:
        extra_top = sorted(set(world_inspect.keys()) - WORLD_INSPECT_ALLOWED_TOP_KEYS)
        if extra_top:
            raise PanelSlotMappingError(
                "ForbiddenSnapshotKey",
                f"world_inspect contains non-public top-level key(s): {extra_top}",
                details={"keys": extra_top},
            )

    if "slots" not in world_inspect or not isinstance(world_inspect["slots"], Mapping):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            "world_inspect must contain a device-grouped 'slots' mapping",
        )

    raw_slots_by_device = world_inspect["slots"]
    raw_carriers = world_inspect["carriers"] if "carriers" in world_inspect else {}
    if raw_carriers is None:
        raw_carriers = {}
    if not isinstance(raw_carriers, Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "world_inspect['carriers'] must be a mapping or None")

    # Validate key safety across all carrier entries without reading non-visual or hidden fields.
    for raw_cid in sorted(raw_carriers.keys()):
        cid_key = _require_nonempty_str(raw_cid, name="carrier_id")
        c_entry = raw_carriers[raw_cid]
        if not isinstance(c_entry, Mapping):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"carrier entry {cid_key!r} must be a mapping",
                details={"carrier_id": cid_key},
            )
        if reject_non_public_keys:
            extra_c = sorted(set(c_entry.keys()) - WORLD_CARRIER_ALLOWED_KEYS)
            if extra_c:
                raise PanelSlotMappingError(
                    "ForbiddenSnapshotKey",
                    f"carrier {cid_key!r} contains non-public key(s): {extra_c}",
                    details={"carrier_id": cid_key, "keys": extra_c},
                )
        if "id" in c_entry and c_entry["id"] != cid_key:
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"carrier {cid_key!r} id field {c_entry['id']!r} does not match mapping key",
                details={"carrier_id": cid_key},
            )
        if "carrier_id" in c_entry and c_entry["carrier_id"] != cid_key:
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"carrier {cid_key!r} carrier_id field {c_entry['carrier_id']!r} does not match mapping key",
                details={"carrier_id": cid_key},
            )

    flat_slots: dict[tuple[str, str], str | None] = {}
    confirmed_occupants: dict[str, tuple[str, str]] = {}

    for raw_device_id in sorted(raw_slots_by_device.keys()):
        device_id = _require_nonempty_str(raw_device_id, name="device_id")
        device_slots = raw_slots_by_device[raw_device_id]
        if not isinstance(device_slots, Mapping):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"slots[{device_id!r}] must be a mapping of slot_id -> slot status",
                details={"device_id": device_id},
            )
        for raw_slot_id in sorted(device_slots.keys()):
            slot_id = _require_nonempty_str(raw_slot_id, name="slot_id")
            slot_key = (device_id, slot_id)
            entry = device_slots[raw_slot_id]
            if not isinstance(entry, Mapping):
                raise PanelSlotMappingError(
                    "InvalidSnapshot",
                    f"slots[{device_id!r}][{slot_id!r}] must be a slot status mapping",
                    details={"slot": [device_id, slot_id]},
                )
            if reject_non_public_keys:
                extra_s = sorted(set(entry.keys()) - WORLD_SLOT_ALLOWED_KEYS)
                if extra_s:
                    raise PanelSlotMappingError(
                        "ForbiddenSnapshotKey",
                        f"slot {slot_key} contains non-public key(s): {extra_s}",
                        details={"slot": [device_id, slot_id], "keys": extra_s},
                    )
            if "slot" in entry:
                declared = _coerce_slot_pair(entry["slot"], name=f"slots[{device_id!r}][{slot_id!r}].slot")
                if declared != slot_key:
                    raise PanelSlotMappingError(
                        "InvalidSnapshot",
                        f"slot entry {declared} does not match grouped key {slot_key}",
                        details={"declared_slot": list(declared), "slot": [device_id, slot_id]},
                    )
            if "occupant" not in entry:
                raise PanelSlotMappingError(
                    "InvalidSnapshot",
                    f"slot {slot_key} status mapping must contain 'occupant'",
                    details={"slot": [device_id, slot_id]},
                )
            occupant = entry["occupant"]
            if occupant is not None:
                occupant = _require_nonempty_str(occupant, name="occupant")

            active_non_confirmed_locks: list[str] = []
            for lock_key in WORLD_NON_CONFIRMED_LOCK_KEYS:
                if lock_key in entry and entry[lock_key] is not None:
                    _require_nonempty_str(entry[lock_key], name=lock_key)
                    active_non_confirmed_locks.append(lock_key)

            if occupant is not None and active_non_confirmed_locks:
                raise PanelSlotMappingError(
                    "InvalidSnapshot",
                    f"slot {slot_key} cannot declare both confirmed occupant {occupant!r} "
                    f"and non-confirmed lock(s) {active_non_confirmed_locks}",
                    details={"slot": [device_id, slot_id], "occupant": occupant, "locks": active_non_confirmed_locks},
                )

            # Read ONLY the optional public boolean 'blocked'; never read or forward 'block_reason'.
            blocked = False
            if "blocked" in entry:
                raw_blocked = entry["blocked"]
                if not isinstance(raw_blocked, bool):
                    raise PanelSlotMappingError(
                        "InvalidSnapshot",
                        f"slot {slot_key} 'blocked' field must be a bool",
                        details={"slot": [device_id, slot_id], "field": "blocked"},
                    )
                blocked = raw_blocked

            if occupant is not None and blocked:
                raise PanelSlotMappingError(
                    "InvalidSnapshot",
                    f"slot {slot_key} cannot declare both confirmed occupant {occupant!r} and blocked=True",
                    details={"slot": [device_id, slot_id], "occupant": occupant, "blocked": True},
                )

            if occupant is None:
                # Empty, reserved, in-transit (source-locked), uncertain, and blocked slots all project as empty.
                flat_slots[slot_key] = None
                continue

            if occupant in confirmed_occupants:
                raise PanelSlotMappingError(
                    "DuplicateCarrier",
                    f"carrier {occupant!r} is confirmed in both {confirmed_occupants[occupant]} and {slot_key}",
                    details={"carrier_id": occupant, "slots": [list(confirmed_occupants[occupant]), list(slot_key)]},
                )

            if occupant in raw_carriers:
                c_entry = raw_carriers[occupant]
                if "state" in c_entry:
                    state_val = _require_nonempty_str(c_entry["state"], name="carrier.state")
                    if state_val != _CONFIRMED_CARRIER_STATE:
                        raise PanelSlotMappingError(
                            "InvalidSnapshot",
                            f"slot {slot_key} lists occupant {occupant!r} whose carrier state is "
                            f"{state_val!r}, not {_CONFIRMED_CARRIER_STATE!r}",
                            details={"slot": [device_id, slot_id], "carrier_id": occupant, "state": state_val},
                        )
                if "confirmed_slot" in c_entry:
                    if c_entry["confirmed_slot"] is None:
                        raise PanelSlotMappingError(
                            "InvalidSnapshot",
                            f"slot {slot_key} lists occupant {occupant!r} but carrier confirmed_slot is None",
                            details={"slot": [device_id, slot_id], "carrier_id": occupant},
                        )
                    confirmed_pair = _coerce_slot_pair(
                        c_entry["confirmed_slot"],
                        name=f"carriers[{occupant!r}].confirmed_slot",
                    )
                    if confirmed_pair != slot_key:
                        raise PanelSlotMappingError(
                            "InvalidSnapshot",
                            f"slot {slot_key} lists occupant {occupant!r} but carrier confirmed_slot is {confirmed_pair}",
                            details={
                                "slot": [device_id, slot_id],
                                "carrier_id": occupant,
                                "confirmed_slot": list(confirmed_pair),
                            },
                        )

            confirmed_occupants[occupant] = slot_key
            flat_slots[slot_key] = occupant

    # Extract strictly whitelisted visual fields ONLY for confirmed seated carriers.
    # Carrier location/candidate_slots are never used to infer or backfill slot occupancy.
    flat_carriers: dict[str, dict[str, Any]] = {}
    for cid in sorted(confirmed_occupants):
        if cid not in raw_carriers:
            continue
        c_entry = raw_carriers[cid]
        visual_meta: dict[str, Any] = {"carrier_id": cid}
        if "format" in c_entry:
            visual_meta["format"] = _require_nonempty_str(c_entry["format"], name="carrier.format")
        if "category" in c_entry and c_entry["category"] is not None:
            visual_meta["category"] = _require_nonempty_str(c_entry["category"], name="carrier.category")
        if "label" in c_entry:
            if not isinstance(c_entry["label"], str):
                raise PanelSlotMappingError("InvalidSnapshot", f"carrier {cid!r} label must be a string")
            visual_meta["label"] = c_entry["label"]
        if "sealed" in c_entry:
            if not isinstance(c_entry["sealed"], bool):
                raise PanelSlotMappingError("InvalidSnapshot", f"carrier {cid!r} sealed must be a bool")
            visual_meta["sealed"] = c_entry["sealed"]
        flat_carriers[cid] = visual_meta

    return {"slots": flat_slots, "carriers": flat_carriers}


def project_world_inspect_to_panel_stage(
    world_inspect: Mapping[str, Any],
    binding_or_slot_port_map: WorldPanelStageBinding | Mapping[tuple[str, str], PanelPortSpec | Mapping | str],
    *,
    carrier_models: Mapping[str, Mapping] | None = None,
    device_internal_meshes: Mapping[str, Iterable[str]] | None = None,
    unmapped_policy: str = "error",
    require_carrier_model: bool = False,
    reject_non_public_keys: bool = True,
    verify_invariants: bool = True,
) -> dict[str, Any]:
    """Project a public ``LabWorld.inspect()`` mapping (live or JSON replay) to a panel stage dict."""
    if isinstance(binding_or_slot_port_map, WorldPanelStageBinding):
        slot_port_map = binding_or_slot_port_map.slot_port_map
        effective_models = (
            binding_or_slot_port_map.carrier_models if carrier_models is None else carrier_models
        )
        effective_internal = (
            binding_or_slot_port_map.device_internal_meshes
            if device_internal_meshes is None
            else device_internal_meshes
        )
    else:
        slot_port_map = binding_or_slot_port_map
        effective_models = carrier_models
        effective_internal = device_internal_meshes

    flat_snapshot = extract_public_world_slot_snapshot(
        world_inspect,
        reject_non_public_keys=reject_non_public_keys,
    )
    stage = project_world_slots_to_panel_stage(
        flat_snapshot,
        slot_port_map,
        carrier_models=effective_models,
        device_internal_meshes=effective_internal,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
        reject_non_public_keys=True,
    )
    if verify_invariants:
        verify_panel_stage_invariants(stage)
    return stage


def project_lab_world_to_panel_stage(
    world: Any,
    binding_or_slot_port_map: WorldPanelStageBinding | Mapping[tuple[str, str], PanelPortSpec | Mapping | str],
    *,
    carrier_models: Mapping[str, Mapping] | None = None,
    device_internal_meshes: Mapping[str, Iterable[str]] | None = None,
    unmapped_policy: str = "error",
    require_carrier_model: bool = False,
    reject_non_public_keys: bool = True,
    verify_invariants: bool = True,
) -> dict[str, Any]:
    """Project a live ``LabWorld`` instance exclusively through its public ``inspect()`` view."""
    inspect_fn = getattr(world, "inspect", None)
    if not callable(inspect_fn):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"world object of type {type(world).__name__} does not provide a public inspect() method",
        )
    return project_world_inspect_to_panel_stage(
        inspect_fn(),
        binding_or_slot_port_map,
        carrier_models=carrier_models,
        device_internal_meshes=device_internal_meshes,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
        reject_non_public_keys=reject_non_public_keys,
        verify_invariants=verify_invariants,
    )


__all__ = [
    "PANEL_STAGE_SCHEMA_VERSION",
    "WORLD_CARRIER_ALLOWED_KEYS",
    "WORLD_INSPECT_ALLOWED_TOP_KEYS",
    "WORLD_NON_CONFIRMED_LOCK_KEYS",
    "WORLD_SLOT_ALLOWED_KEYS",
    "WorldPanelStageBinding",
    "canonical_panel_stage_bytes",
    "extract_public_world_slot_snapshot",
    "load_panel_stage_binding_from_layout_spec",
    "project_lab_world_to_panel_stage",
    "project_world_inspect_to_panel_stage",
    "verify_panel_stage_invariants",
]
