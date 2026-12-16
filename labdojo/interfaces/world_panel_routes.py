"""Shared explicit public snapshot projection helpers for live panel routes and offline replay.

This module provides the single shared §4.1 public projection seam consumed by both:
1. Live HTTP routes in ``labdojo/interfaces/serve_panel.py`` (``WorldPanelSource`` and
   ``WorldPanelRegistry``), and
2. Offline JSON snapshot replay in ``labdojo/evaluation/replay_runs.py``
   (``project_world_panel_prefix`` / ``project_committed_world_panel_scene``).

Design invariants:
- Opt-in only: requires BOTH an explicit committed public world snapshot (or live ``LabWorld``
  accessed exclusively through ``.inspect()``) AND an explicit ``WorldPanelStageBinding``.
  Never guesses bindings, never synthesizes snapshots from historical workcells, and never
  reads ``.truth()`` or hidden metadata.
- Single projection source of truth: delegates ``world_stage`` exclusively to
  ``labdojo.interfaces.world_panel_stage.project_world_inspect_to_panel_stage``.
- Strict public mechanical extraction: extracts only whitelisted boolean door/tray/access fields
  and device lamp state from ``world_inspect["devices"]`` for bound devices; rejects any hidden
  or truth key injected inside ``devices`` and never copies raw ``positions``, ``tray``, or
  ``plate_id`` into panel stage state.
- Atomic world switching: ``WorldPanelSource.switch_world`` validates the new binding and
  projects the new snapshot before swapping state, preventing cross-world leakage or partial
  corruption on invalid inputs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
import json
from math import isfinite
from threading import Lock
from typing import Any

from labdojo.interfaces.panel_views import (
    PANEL_STAGE_SCHEMA_VERSION,
    PanelSlotMappingError,
    canonical_panel_stage_bytes,
    verify_panel_stage_invariants,
)
from labdojo.interfaces.world_panel_stage import (
    WorldPanelStageBinding,
    load_panel_stage_binding_from_layout_spec,
    project_world_inspect_to_panel_stage,
)

WORLD_PANEL_STATE_SCHEMA_VERSION = 1

# Whitelisted public mechanical access booleans matching official_ops_bindings.js and bindReader.
WORLD_PANEL_ALLOWED_ACCESS_FIELDS = frozenset({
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

# Hidden or truth keys strictly forbidden anywhere inside world_inspect["devices"].
WORLD_PANEL_FORBIDDEN_DEVICE_KEYS = frozenset({
    "actual_stock_ul",
    "actual_stock_volumes",
    "armed_unconfirmed_slots",
    "clock",
    "components",
    "delivered_ul",
    "exact_chamber",
    "fault_on_read",
    "faults",
    "gain",
    "ground_truth",
    "hidden_meta",
    "hidden_state",
    "internal_state",
    "lineage_truth",
    "physical_positions",
    "plate_lot_od",
    "plate_lot_rfu",
    "sample_id",
    "samples",
    "secret",
    "secret_seed",
    "stray_light",
    "temperature_offset_c",
    "theta",
    "true_concentration_mg_l",
    "true_volume_ul",
    "truth",
    "unconfirmed_slots",
    "waste_components",
    "waste_ul",
    "well_offsets_od",
    "wells",
})


def _require_nonempty_str(value: object, *, name: str, error_id: str = "InvalidSnapshot") -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise PanelSlotMappingError(
            error_id,
            f"{name} must be a non-empty string without surrounding whitespace",
            details={"field": name},
        )
    return value


def canonical_world_panel_bytes(payload: Mapping[str, Any]) -> bytes:
    """Serialize a public panel route or replay payload to canonical UTF-8 JSON bytes."""
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def coerce_world_panel_binding(
    binding: WorldPanelStageBinding | Mapping[str, Any] | None,
) -> WorldPanelStageBinding:
    """Validate and return an explicit ``WorldPanelStageBinding`` (never guesses defaults)."""
    if binding is None:
        raise PanelSlotMappingError(
            "MissingBinding",
            "explicit world_panel_binding is required for unified-world panel projection",
        )
    if isinstance(binding, WorldPanelStageBinding):
        return binding
    if isinstance(binding, Mapping):
        return load_panel_stage_binding_from_layout_spec(binding)
    raise PanelSlotMappingError(
        "InvalidPortSpec",
        f"world_panel_binding must be WorldPanelStageBinding or Mapping, got {type(binding).__name__}",
    )


def _read_committed_snapshot(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception:
        pass
    # Raise outside the provider exception handler so the public error has no private context.
    raise PanelSlotMappingError("SnapshotUnavailable", "Unable to read a committed public world snapshot")


def resolve_committed_world_inspect(source: Any) -> Mapping[str, Any]:
    """Resolve an explicit live ``LabWorld`` (via ``.inspect()`` only) or public snapshot mapping."""
    if source is None:
        raise PanelSlotMappingError(
            "MissingSnapshot",
            "explicit committed public world snapshot or LabWorld source is required",
        )
    if isinstance(source, Mapping):
        return source
    inspect_fn = getattr(source, "inspect", None)
    if callable(inspect_fn):
        snapshot = _read_committed_snapshot(inspect_fn)
        if not isinstance(snapshot, Mapping):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"source.inspect() must return a mapping, got {type(snapshot).__name__}",
            )
        return snapshot
    if callable(source):
        resolved = _read_committed_snapshot(source)
        if resolved is None or callable(resolved) and not hasattr(resolved, "inspect"):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                "snapshot provider must return a committed public snapshot mapping or LabWorld",
            )
        return resolve_committed_world_inspect(resolved)
    raise PanelSlotMappingError(
        "InvalidSnapshot",
        f"world source must be a committed public snapshot mapping or LabWorld, got {type(source).__name__}",
    )


def _scan_forbidden_device_keys(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if not isinstance(key, str):
                raise PanelSlotMappingError(
                    "InvalidSnapshot",
                    f"non-string key {key!r} inside {path}",
                    details={"path": path},
                )
            if key in WORLD_PANEL_FORBIDDEN_DEVICE_KEYS:
                raise PanelSlotMappingError(
                    "ForbiddenSnapshotKey",
                    f"forbidden hidden or truth key {key!r} inside {path}",
                    details={"path": path, "key": key},
                )
            _scan_forbidden_device_keys(nested, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _scan_forbidden_device_keys(item, f"{path}[{idx}]")


def _bound_devices(binding: WorldPanelStageBinding) -> set[str]:
    devices: set[str] = set(binding.device_internal_meshes.keys())
    for spec in binding.slot_port_map.values():
        if spec.device is not None:
            devices.add(spec.device)
    return devices


def extract_public_device_controls(
    world_inspect: Mapping[str, Any],
    binding: WorldPanelStageBinding,
    *,
    reject_non_public_keys: bool = True,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Extract strictly whitelisted public mechanical/status controls for bound devices.

    Never reads or forwards ``positions``, ``tray``, ``plate_id``, ``wells``, ``hidden_meta``,
    or ``truth``. Carrier presence stays strictly governed by ``world_stage``.
    """
    if "devices" not in world_inspect or world_inspect["devices"] is None:
        return {}, {}
    raw_devices = world_inspect["devices"]
    if not isinstance(raw_devices, Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "world_inspect['devices'] must be a mapping or None")
    if reject_non_public_keys:
        _scan_forbidden_device_keys(raw_devices, "world_inspect.devices")

    bound = _bound_devices(binding)
    readers_out: dict[str, dict[str, Any]] = {}
    devices_out: dict[str, dict[str, Any]] = {}

    for dev_id in sorted(raw_devices.keys()):
        if not isinstance(dev_id, str) or dev_id not in bound:
            continue
        entry = raw_devices[dev_id]
        if not isinstance(entry, Mapping):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"world_inspect['devices'][{dev_id!r}] must be a mapping",
                details={"device_id": dev_id},
            )
        public_view = entry["public"] if "public" in entry and isinstance(entry["public"], Mapping) else entry
        state_val = public_view.get("state")
        clean_state = state_val if isinstance(state_val, str) and state_val else None

        access_flags: dict[str, bool] = {}
        for field in sorted(WORLD_PANEL_ALLOWED_ACCESS_FIELDS):
            val = public_view.get(field)
            if isinstance(val, bool):
                access_flags[field] = val

        is_reader = public_view.get("asset") == "absorbance_reader" or "tray_open" in access_flags
        if is_reader:
            reader_ctrl: dict[str, Any] = {}
            if clean_state is not None:
                reader_ctrl["state"] = clean_state
            if "tray_open" in access_flags:
                reader_ctrl["tray_open"] = access_flags["tray_open"]
            if reader_ctrl:
                readers_out[dev_id] = reader_ctrl

        non_tray_access = {k: v for k, v in access_flags.items() if k != "tray_open" or not is_reader}
        if non_tray_access:
            devices_out[dev_id] = {"public_state": non_tray_access}

    return readers_out, devices_out


def project_committed_world_panel_scene(
    world_or_inspect: Any,
    binding: WorldPanelStageBinding | Mapping[str, Any] | None,
    *,
    unmapped_policy: str = "error",
    require_carrier_model: bool = True,
    reject_non_public_keys: bool = True,
) -> dict[str, Any]:
    """Project one explicit committed public snapshot (live or JSON replay) into panel scene state."""
    resolved_binding = coerce_world_panel_binding(binding)
    world_inspect = resolve_committed_world_inspect(world_or_inspect)

    world_stage = project_world_inspect_to_panel_stage(
        world_inspect,
        resolved_binding,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
        reject_non_public_keys=reject_non_public_keys,
        verify_invariants=True,
    )
    readers_public, devices_public = extract_public_device_controls(
        world_inspect,
        resolved_binding,
        reject_non_public_keys=reject_non_public_keys,
    )

    world_id = world_inspect.get("world_id")
    if world_id is not None:
        world_id = _require_nonempty_str(world_id, name="world_id")

    raw_time = world_inspect.get("time_s")
    time_s: float | None = None
    if raw_time is not None:
        if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)) or not isfinite(raw_time):
            raise PanelSlotMappingError("InvalidSnapshot", "time_s must be a finite number")
        time_s = float(raw_time)

    return {
        "schema_version": WORLD_PANEL_STATE_SCHEMA_VERSION,
        "world_id": world_id,
        "layout_id": resolved_binding.layout_id,
        "time_s": time_s,
        "readers": readers_public,
        "devices": devices_public,
        "world_stage": world_stage,
    }


def project_world_panel_prefix(
    public_snapshots: Sequence[Mapping[str, Any]],
    binding: WorldPanelStageBinding | Mapping[str, Any] | None,
    *,
    layout: Mapping[str, Any] | None = None,
    unmapped_policy: str = "error",
    require_carrier_model: bool = True,
    reject_non_public_keys: bool = True,
) -> dict[str, Any]:
    """Project an explicit committed sequence of public JSON snapshots for offline panel replay."""
    resolved_binding = coerce_world_panel_binding(binding)
    if isinstance(public_snapshots, (str, bytes, Mapping)) or not isinstance(public_snapshots, Sequence):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            "public_snapshots must be a sequence of committed public world_inspect snapshots",
        )
    if layout is not None and not isinstance(layout, Mapping):
        raise PanelSlotMappingError("InvalidPortSpec", "layout must be a mapping or None")

    steps: list[dict[str, Any]] = []
    for index, entry in enumerate(public_snapshots):
        if not isinstance(entry, Mapping):
            raise PanelSlotMappingError(
                "InvalidSnapshot",
                f"public_snapshots[{index}] must be a mapping",
                details={"index": index},
            )
        if "world_inspect" in entry:
            extra_wrapper = sorted(set(entry.keys()) - {"world_inspect", "step_id", "label", "index"})
            if reject_non_public_keys and extra_wrapper:
                raise PanelSlotMappingError(
                    "ForbiddenSnapshotKey",
                    f"public_snapshots[{index}] contains unsupported wrapper key(s): {extra_wrapper}",
                    details={"index": index, "keys": extra_wrapper},
                )
            snapshot = entry["world_inspect"]
            step_id = entry.get("step_id")
            if step_id is not None:
                step_id = _require_nonempty_str(step_id, name=f"public_snapshots[{index}].step_id")
        else:
            snapshot = entry
            step_id = None

        scene = project_committed_world_panel_scene(
            snapshot,
            resolved_binding,
            unmapped_policy=unmapped_policy,
            require_carrier_model=require_carrier_model,
            reject_non_public_keys=reject_non_public_keys,
        )
        step_out: dict[str, Any] = {
            "index": index,
            "time_s": scene["time_s"],
            "scene": scene,
            "world_stage": scene["world_stage"],
        }
        if step_id is not None:
            step_out["step_id"] = step_id
        steps.append(step_out)

    result: dict[str, Any] = {
        "schema_version": WORLD_PANEL_STATE_SCHEMA_VERSION,
        "layout_id": resolved_binding.layout_id,
        "initial_scene": steps[0]["scene"] if steps else None,
        "steps": steps,
    }
    if layout is not None:
        result["layout"] = deepcopy(dict(layout))
    return result


class WorldPanelSource:
    """Thread-safe explicit live unified-world provider compatible with ``serve_panel.PanelHandler``."""

    def __init__(
        self,
        source: Any,
        binding: WorldPanelStageBinding | Mapping[str, Any],
        *,
        layout: Mapping[str, Any] | None = None,
        unmapped_policy: str = "error",
        require_carrier_model: bool = True,
        reject_non_public_keys: bool = True,
    ) -> None:
        self._lock = Lock()
        self._binding = coerce_world_panel_binding(binding)
        if layout is not None and not isinstance(layout, Mapping):
            raise PanelSlotMappingError("InvalidPortSpec", "layout must be a mapping or None")
        if source is None:
            raise PanelSlotMappingError("MissingSnapshot", "WorldPanelSource requires an explicit source")
        self._source = source
        self._layout = deepcopy(dict(layout)) if layout is not None else None
        self._unmapped_policy = unmapped_policy
        self._require_carrier_model = require_carrier_model
        self._reject_non_public_keys = reject_non_public_keys

    @property
    def binding(self) -> WorldPanelStageBinding:
        with self._lock:
            return self._binding

    def switch_world(
        self,
        source: Any,
        binding: WorldPanelStageBinding | Mapping[str, Any],
        *,
        layout: Mapping[str, Any] | None = None,
        unmapped_policy: str | None = None,
        require_carrier_model: bool | None = None,
        reject_non_public_keys: bool | None = None,
    ) -> dict[str, Any]:
        """Atomically validate and switch to a new committed world source and binding."""
        next_binding = coerce_world_panel_binding(binding)
        if layout is not None and not isinstance(layout, Mapping):
            raise PanelSlotMappingError("InvalidPortSpec", "layout must be a mapping or None")
        with self._lock:
            eff_unmapped = self._unmapped_policy if unmapped_policy is None else unmapped_policy
            eff_require_model = self._require_carrier_model if require_carrier_model is None else require_carrier_model
            eff_reject_non_public = (
                self._reject_non_public_keys if reject_non_public_keys is None else reject_non_public_keys
            )
            # Validate and project the incoming world before committing the swap (fail-closed).
            projected = project_committed_world_panel_scene(
                source,
                next_binding,
                unmapped_policy=eff_unmapped,
                require_carrier_model=eff_require_model,
                reject_non_public_keys=eff_reject_non_public,
            )
            self._source = source
            self._binding = next_binding
            self._layout = deepcopy(dict(layout)) if layout is not None else None
            self._unmapped_policy = eff_unmapped
            self._require_carrier_model = eff_require_model
            self._reject_non_public_keys = eff_reject_non_public
            return self._envelope(projected, self._layout)

    @staticmethod
    def _envelope(projected: dict[str, Any], layout: dict[str, Any] | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema_version": WORLD_PANEL_STATE_SCHEMA_VERSION,
            "world_id": projected["world_id"],
            "layout_id": projected["layout_id"],
            "state": projected,
            "world_stage": projected["world_stage"],
        }
        if layout is not None:
            out["layout"] = deepcopy(layout)
        return out

    def state(self) -> dict[str, Any]:
        with self._lock:
            projected = project_committed_world_panel_scene(
                self._source,
                self._binding,
                unmapped_policy=self._unmapped_policy,
                require_carrier_model=self._require_carrier_model,
                reject_non_public_keys=self._reject_non_public_keys,
            )
            return self._envelope(projected, self._layout)

    def response(self, action: str | None = None) -> bytes:
        if action not in (None, "state"):
            raise ValueError(f"unsupported world panel action {action!r}; only read-only 'state' is permitted")
        return canonical_world_panel_bytes(self.state())


class WorldPanelRegistry:
    """Thread-safe explicit registry of named ``WorldPanelSource`` instances for HTTP serving."""

    def __init__(
        self,
        worlds: Mapping[str, WorldPanelSource] | None = None,
        *,
        active: str | None = None,
    ) -> None:
        self._lock = Lock()
        self._worlds: dict[str, WorldPanelSource] = {}
        self._active: str | None = None
        if worlds is not None:
            for key in sorted(worlds.keys()):
                self.register(key, worlds[key])
        if active is not None:
            self.select(active)
        elif self._worlds:
            self._active = sorted(self._worlds)[0]

    def register(self, world_key: str, source: WorldPanelSource, *, activate: bool = False) -> None:
        key = _require_nonempty_str(world_key, name="world_key", error_id="InvalidPortSpec")
        if "/" in key or "\\" in key or ".." in key:
            raise PanelSlotMappingError("InvalidPortSpec", f"world_key {key!r} contains forbidden path characters")
        if not isinstance(source, WorldPanelSource):
            raise TypeError(f"source must be a WorldPanelSource, got {type(source).__name__}")
        with self._lock:
            self._worlds[key] = source
            if activate or self._active is None:
                self._active = key

    def unregister(self, world_key: str) -> None:
        with self._lock:
            if world_key not in self._worlds:
                raise KeyError(world_key)
            del self._worlds[world_key]
            if self._active == world_key:
                self._active = sorted(self._worlds)[0] if self._worlds else None

    def select(self, world_key: str) -> dict[str, Any]:
        key = _require_nonempty_str(world_key, name="world_key", error_id="InvalidSnapshot")
        with self._lock:
            if key not in self._worlds:
                raise KeyError(key)
            source = self._worlds[key]
            # Validate target world projects cleanly before changing active selection.
            payload = source.state()
            self._active = key
            return payload | {"world_key": key}

    def list_worlds(self) -> dict[str, Any]:
        with self._lock:
            return {"worlds": sorted(self._worlds), "active": self._active}

    def state(self, world_key: str | None = None) -> dict[str, Any]:
        with self._lock:
            resolved_key = self._active if world_key is None else world_key
            if resolved_key is None or resolved_key not in self._worlds:
                raise KeyError(str(resolved_key))
            source = self._worlds[resolved_key]
        return source.state() | {"world_key": resolved_key}


__all__ = [
    "PANEL_STAGE_SCHEMA_VERSION",
    "PanelSlotMappingError",
    "WORLD_PANEL_ALLOWED_ACCESS_FIELDS",
    "WORLD_PANEL_FORBIDDEN_DEVICE_KEYS",
    "WORLD_PANEL_STATE_SCHEMA_VERSION",
    "WorldPanelRegistry",
    "WorldPanelSource",
    "WorldPanelStageBinding",
    "canonical_panel_stage_bytes",
    "canonical_world_panel_bytes",
    "coerce_world_panel_binding",
    "extract_public_device_controls",
    "load_panel_stage_binding_from_layout_spec",
    "project_committed_world_panel_scene",
    "project_world_panel_prefix",
    "resolve_committed_world_inspect",
    "verify_panel_stage_invariants",
]
