"""Track D2 empty-slot software simulation adapter for ``gridion_mk1`` on ``LabWorld``.

This module connects the five catalog positions of ``gridion_mk1`` (``X1`` to ``X5``)
into ``LabWorld`` strictly as an empty-load software simulation:

1. Single carrier ownership: ``LabWorld`` and ``WorldSlotIndex`` own every
   ``Carrier``, ``Plate``, and slot confirmation state. This adapter stores only
   slot occupancy IDs for ``("X1", "X2", "X3", "X4", "X5")`` and never copies
   ``Carrier`` or ``Plate`` objects or maintains a second carrier ledger.
2. Explicit zero-well abstract fixture: empty fixtures use the module-local
   explicit ``CarrierFormat`` constant ``GRIDION_EMPTY_FIXTURE_FORMAT``
   (``well_names=()``, ``well_capacity_ul=0.0``, ``well_area_mm2=None``,
   ``category="fixture"``) without mutating ``labware.CARRIER_FORMATS`` or
   ``labware.py``. Historical ``gridion_empty`` preview entrypoints, catalogs,
   and CLI/MCP layers remain read-only.
3. Per-slot independent interlocks and concurrent jobs: each of the five slots
   keeps its own independent lifecycle state (``"idle"``, ``"running"``, or
   ``"faulted"``) and active synthetic job on ``LabWorld``'s shared integer-microsecond
   ``WorldDeadlineScheduler``. A running or faulted slot locks only itself while
   the remaining slots stay independently usable.
4. Pure clock and state-transition jobs: jobs advance only the shared simulation
   clock and slot/job state machine, returning synthetic sequence-free terminal
   receipts (no real hardware I/O, no sequences, no raw signals, no genomes, no
   samples, no device settings, no protocols, and no sample preparation).
5. S2/S18 isolation and atomic refusals: public queries and error payloads never
   expose ``hidden_meta`` or armed synthetic fault schedules; ``next_deadline_s()``
   exposes only public planned finish times; rejected commands leave the world
   clock, slot states, and carrier custody unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
import tomllib
from types import MappingProxyType
from typing import Any, Literal

from labdojo.paths import ROOT
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import Carrier, CarrierFormat
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import OCCUPIED, SlotKey, TransferReceipt


GRIDION_ASSET_ID: str = "gridion_mk1"
GRIDION_DEFAULT_DEVICE_ID: str = "gridion"
GRIDION_LABEL: str = "Oxford Nanopore GridION Mk1"
GRIDION_SLOT_COUNT: int = 5
GRIDION_SLOT_IDS: tuple[str, ...] = ("X1", "X2", "X3", "X4", "X5")
GRIDION_SIMULATION_MODE: str = "empty_software_simulation"

GRIDION_EMPTY_FIXTURE_FORMAT_NAME: str = "gridion_empty_fixture"
GRIDION_EMPTY_FIXTURE_FORMAT: CarrierFormat = CarrierFormat(
    name=GRIDION_EMPTY_FIXTURE_FORMAT_NAME,
    well_names=(),
    well_capacity_ul=0.0,
    well_area_mm2=None,
    default_seal="none",
    headspace_ml=0.0,
    category="fixture",
    description="Abstract zero-well empty fixture for GridION Mk1 software slot simulation",
)

GRIDION_DEFAULT_SYNTHETIC_FAULT_CODE: str = "synthetic_slot_fault"

GRIDION_EMPTY_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The GridION slot already holds a fixture; unload it first.",
    "CarrierMissing": "The GridION slot is empty or does not hold the expected fixture.",
    "PositionUnknown": "The named slot is not one of the five GridION positions ('X1' to 'X5').",
    "WrongFormat": "The carrier is not an empty zero-well gridion_empty_fixture carrier.",
    "DeviceBusy": "The targeted GridION slot is currently running a synthetic job.",
    "DeviceFaulted": "The targeted GridION slot is faulted; call recover before loading or starting a job.",
    "NoActiveJob": "The targeted GridION slot or job_id has no active running job.",
    "InvalidParameter": "One or more synthetic empty-job arguments are invalid.",
    "CommandRejected": "The GridION empty-slot operation is not permitted in the current world or slot state.",
}


class GridIONEmptyAdapterError(DeviceFault):
    """Declared GridION empty-world refusal preserving ``station_protocol.DeviceFault`` semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in GRIDION_EMPTY_DECLARED_ERRORS:
            raise AssertionError(f"undeclared GridION empty adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def load_gridion_catalog_entry(asset_id: str = GRIDION_ASSET_ID) -> dict[str, Any]:
    """Read an immutable copy of the ``gridion_mk1`` catalog entry from ``dna_chain_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "dna_chain_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown DNA-chain catalog asset {key!r}")
    entry = deepcopy(instruments[key])
    specs = entry.get("specifications")
    if not isinstance(specs, Mapping):
        raise ValueError(f"Catalog asset {key!r} must declare specifications")
    positions = specs.get("flow_cell_positions")
    if isinstance(positions, bool) or not isinstance(positions, int) or positions != GRIDION_SLOT_COUNT:
        raise ValueError(
            f"Catalog asset {key!r} must declare flow_cell_positions={GRIDION_SLOT_COUNT}, got {positions!r}"
        )
    return entry


def make_empty_fixture(
    fixture_id: str,
    *,
    label: str = "",
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create an explicit zero-well abstract empty fixture ``Carrier`` without modifying ``labware.py``."""
    cid = _check_nonempty_str(fixture_id, name="fixture_id")
    return Carrier.from_format(
        cid,
        GRIDION_EMPTY_FIXTURE_FORMAT,
        wells={},
        well_area_mm2=None,
        seal="none",
        label=label,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def _is_valid_empty_fixture_descriptor(carrier: CarrierDescriptor) -> bool:
    return (
        carrier.format == GRIDION_EMPTY_FIXTURE_FORMAT_NAME
        and carrier.well_count == 0
        and carrier.well_names == ()
        and carrier.well_capacity_ul == 0.0
    )


@dataclass(frozen=True)
class _ArmedSyntheticFault:
    error_code: str
    at_elapsed_us: int | None
    run_number: int | None
    hidden_note: str | None = None


@dataclass
class _ActiveSlotJob:
    job_id: str
    slot_id: str
    carrier_id: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    run_number: int
    fault_us: int | None = None
    fault_code: str | None = None
    fault_hidden_note: str | None = None
    settled: bool = False


class WorldGridIONEmptyAdapter:
    """Unified ``LabWorld`` five-slot empty-load software simulation adapter for ``gridion_mk1``.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
    and ``LifecycleControl`` across the five catalog positions ``("X1", "X2", "X3", "X4", "X5")``.
    """

    KEY = GRIDION_ASSET_ID
    SLOT_IDS = GRIDION_SLOT_IDS

    def __init__(
        self,
        device_id: str = GRIDION_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        catalog_entry: Mapping[str, Any] | None = None,
        asset_id: str = GRIDION_ASSET_ID,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        resolved_entry = (
            deepcopy(dict(catalog_entry))
            if catalog_entry is not None
            else load_gridion_catalog_entry(self._asset_id)
        )
        specs = resolved_entry.get("specifications")
        if not isinstance(specs, Mapping):
            raise ValueError(f"Catalog entry for {self._asset_id!r} must declare specifications")
        positions = specs.get("flow_cell_positions")
        if isinstance(positions, bool) or not isinstance(positions, int) or positions != GRIDION_SLOT_COUNT:
            raise ValueError(
                f"Catalog entry for {self._asset_id!r} must declare flow_cell_positions={GRIDION_SLOT_COUNT}, "
                f"got {positions!r}"
            )
        view_meta = resolved_entry.get("view", {})
        self._label: str = str(resolved_entry.get("label", GRIDION_LABEL))
        self._display_name: str = str(view_meta.get("display_name", self._label))
        self._slot_ids: tuple[str, ...] = GRIDION_SLOT_IDS
        self._accepted_formats: tuple[str, ...] = (GRIDION_EMPTY_FIXTURE_FORMAT_NAME,)
        self._conditions = conditions
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # allow_while_running=True and allow_unload_while_faulted=True delegate per-slot
        # DeviceBusy and DeviceFaulted interlocks to check_load/check_unload so an active or
        # faulted slot locks only itself without blocking the other four independent slots.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=True,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"GridION Mk1 abstract empty fixture slot {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._slot_states: dict[str, DeviceState] = {slot_id: "idle" for slot_id in self._slot_ids}
        self._slot_faults: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._active_jobs: dict[str, _ActiveSlotJob | None] = {slot_id: None for slot_id in self._slot_ids}
        self._slot_run_counts: dict[str, int] = {slot_id: 0 for slot_id in self._slot_ids}
        self._armed_synthetic_faults: dict[str, list[_ArmedSyntheticFault]] = {
            slot_id: [] for slot_id in self._slot_ids
        }
        self._armed_unconfirmed_slots: set[str] = set()
        self._unconfirmed_slots: set[str] = set()

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = GRIDION_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldGridIONEmptyAdapter":
        """Create a ``WorldGridIONEmptyAdapter``, register and attach it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"GridION empty adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldGridIONEmptyAdapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id or use the registered device instance",
                )
            slot_keys = tuple((self._device_id, slot_id) for slot_id in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def bind_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Bind an adapter already registered on ``world`` via ``world.register_device``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if not world.has_device(self._device_id) or world.get_device(self._device_id) is not self:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"GridION empty adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"GridION empty adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed slot operations",
            )
        return self._world

    # ------------------------------------------------------------------ public properties & queries

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def state(self) -> DeviceState:
        """Aggregate device state preserving independent per-slot operation.

        Returns ``"running"`` if any slot is active, ``"faulted"`` if every slot
        is faulted, and ``"idle"`` otherwise (per-slot states are always visible
        through ``slot_states`` and ``faulted_slots``).
        """
        if any(st == "running" for st in self._slot_states.values()):
            return "running"
        if all(st == "faulted" for st in self._slot_states.values()):
            return "faulted"
        return "idle"

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def attached_world(self) -> LabWorld | None:
        return self._world if self.attached else None

    @property
    def attached(self) -> bool:
        return (
            self._world is not None
            and self._world.has_device(self._device_id)
            and self._world.get_device(self._device_id) is self
        )

    @property
    def is_attached(self) -> bool:
        return self.attached

    @property
    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_keys if self.attached else ()

    @property
    def accepted_formats(self) -> tuple[str, ...]:
        return self._accepted_formats

    @property
    def conditions(self) -> Conditions | Callable[..., Conditions] | None:
        return self._conditions

    @property
    def positions(self) -> Mapping[str, str | None]:
        """Observable host slot occupancies for ``LabWorld`` confirmation reconciliation."""
        return MappingProxyType(
            {
                slot_id: self._positions[slot_id]
                for slot_id in self._slot_ids
                if slot_id not in self._unconfirmed_slots
            }
        )

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def slot_state(self, slot_id: str) -> DeviceState:
        self._require_slot_capability(slot_id)
        return self._slot_states[slot_id]

    def active_job_for_slot(self, slot_id: str) -> str | None:
        self._require_slot_capability(slot_id)
        ctx = self._active_jobs[slot_id]
        return ctx.job_id if ctx is not None else None

    def carrier_at(self, position: str) -> str | None:
        """Return world-confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        world = self.attached_world
        pending: list[str] = []
        for slot_id in self._slot_ids:
            is_world_uncertain = (
                world is not None
                and world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
            )
            if is_world_uncertain or slot_id in self._unconfirmed_slots:
                pending.append(slot_id)
        return pending

    def public_fixture_at(self, position: str) -> dict[str, Any] | None:
        """Return strictly S2-safe public carrier metadata for the world-confirmed occupant at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_fixtures(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for all world-confirmed slot occupants."""
        out: list[dict[str, Any]] = []
        for slot_id in self._slot_ids:
            row = self.public_fixture_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    # ------------------------------------------------------------------ manual observation hooks

    def arm_unconfirmed_placement(self, slot_id: str) -> None:
        """Require manual inspection on the next placement into ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(self, slot_id: str, *, present: bool = True) -> str | None:
        """Restore physical slot observation after manual inspection of an unconfirmed slot."""
        self._require_slot_capability(slot_id)
        if not isinstance(present, bool):
            raise TypeError("present must be a bool")
        world = self.attached_world
        if world is None:
            pending = slot_id in self._unconfirmed_slots
        else:
            pending = world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
        if not pending:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is not awaiting confirmation",
                "inspect pending_confirmation_slots and select a slot awaiting confirmation",
            )
        self._armed_unconfirmed_slots.discard(slot_id)
        self._unconfirmed_slots.discard(slot_id)
        if not present:
            self._positions[slot_id] = None
        return self._positions[slot_id]

    # ------------------------------------------------------------------ evaluator-only synthetic fault injection

    def arm_synthetic_fault(
        self,
        slot_id: str,
        *,
        at_elapsed_s: float | int | None = None,
        error_code: str = GRIDION_DEFAULT_SYNTHETIC_FAULT_CODE,
        run_number: int | None = None,
        hidden_note: str | None = None,
    ) -> None:
        """Arm a hidden synthetic mid-run fault for ``slot_id`` (evaluator-only; invisible to public views)."""
        self._require_slot_capability(slot_id)
        code = _check_nonempty_str(error_code, name="error_code")
        at_elapsed_us: int | None = None
        if at_elapsed_s is not None:
            if isinstance(at_elapsed_s, bool) or not isinstance(at_elapsed_s, (int, float)) or not isfinite(at_elapsed_s):
                raise ValueError(f"at_elapsed_s must be a positive finite real number, got {at_elapsed_s!r}")
            if at_elapsed_s <= 0:
                raise ValueError(f"at_elapsed_s must be strictly positive, got {at_elapsed_s!r}")
            at_elapsed_us = seconds_to_us(at_elapsed_s, name="at_elapsed_s")
            if at_elapsed_us <= 0:
                raise ValueError(f"at_elapsed_s ({at_elapsed_s!r}) must round to at least 1 microsecond")
        if run_number is not None:
            if isinstance(run_number, bool) or not isinstance(run_number, int) or run_number <= 0:
                raise ValueError(f"run_number must be a positive int or None, got {run_number!r}")
        if hidden_note is not None and not isinstance(hidden_note, str):
            raise TypeError("hidden_note must be a str or None")
        self._armed_synthetic_faults[slot_id].append(
            _ArmedSyntheticFault(
                error_code=code,
                at_elapsed_us=at_elapsed_us,
                run_number=run_number,
                hidden_note=hidden_note,
            )
        )

    def _consume_armed_fault(self, slot_id: str, run_number: int) -> _ArmedSyntheticFault | None:
        queue = self._armed_synthetic_faults[slot_id]
        for idx, item in enumerate(queue):
            if item.run_number is None or item.run_number == run_number:
                return queue.pop(idx)
        return None

    # ------------------------------------------------------------------ world-managed empty fixture custody

    def register_empty_fixture(
        self,
        fixture_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        label: str = "",
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register an explicit zero-well abstract empty fixture in the attached ``LabWorld``."""
        world = self._require_world()
        carrier = make_empty_fixture(
            fixture_id,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_fixture(
        self,
        carrier_id: str,
        position: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered empty fixture into ``(device_id, position)`` via ``LabWorld``."""
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        self._require_slot_capability(position)
        target_key: SlotKey = (self._device_id, position)
        if world.has_carrier(cid):
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != position:
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"Fixture {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{position}",
                    f"unload {self._device_id}.{cur_loc[1]} to a free slot before loading {self._device_id}.{position}",
                )
        return world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_fixture(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed empty fixture seated at ``(device_id, position)`` to ``target`` via ``LabWorld``."""
        world = self._require_world()
        self._require_slot_capability(position)
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"Fixture location at {self._device_id}.{position} is pending confirmation",
                    "confirm the slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise GridIONEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise GridIONEmptyAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot position {slot_id!r}",
                "use one of the five GridION positions ('X1' to 'X5')",
            )
        return self._capabilities[slot_id]

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free per-slot load guard using strictly public carrier metadata."""
        self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if not _is_valid_empty_fixture_descriptor(carrier):
            raise GridIONEmptyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{slot_id} accepts only zero-well {GRIDION_EMPTY_FIXTURE_FORMAT_NAME}, "
                f"not {carrier.format!r} (well_count={carrier.well_count})",
                f"use make_empty_fixture to create a zero-well {GRIDION_EMPTY_FIXTURE_FORMAT_NAME} carrier",
            )
        if slot_id in self._unconfirmed_slots:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before loading another fixture",
            )
        slot_st = self._slot_states[slot_id]
        if slot_st == "faulted":
            raise GridIONEmptyAdapterError(
                "DeviceFaulted",
                f"{self._device_id}.{slot_id} is faulted and cannot accept fixture {carrier.carrier_id}",
                f"call recover({slot_id!r}) before loading {self._device_id}.{slot_id}",
            )
        if slot_st == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} is running a synthetic job and locks loading",
                f"wait for {self._device_id}.{slot_id} to settle or cancel its job first",
            )
        if self._positions[slot_id] is not None:
            raise GridIONEmptyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds fixture {self._positions[slot_id]}",
                f"unload {self._device_id}.{slot_id} before loading another fixture",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free per-slot unload guard allowing unload on idle/faulted slots and locking running slots."""
        self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise GridIONEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        if occupant != carrier.carrier_id:
            raise GridIONEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        if self._slot_states[slot_id] == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} is running a synthetic job and locks unloading of {carrier.carrier_id}",
                f"wait for {self._device_id}.{slot_id} to finish or cancel its job before unloading",
            )

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat an empty fixture ID into ``position``, refusing duplicate occupancy across slots."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise GridIONEmptyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                f"pass a CarrierDescriptor or Carrier with zero-well format {GRIDION_EMPTY_FIXTURE_FORMAT_NAME}",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"Fixture {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot} "
                    f"and cannot simultaneously occupy {self._device_id}.{position}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the GridION slot, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed empty fixture ID seated at ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise GridIONEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format=GRIDION_EMPTY_FIXTURE_FORMAT_NAME,
            category=GRIDION_EMPTY_FIXTURE_FORMAT.category,
            label="",
            sealed=False,
            well_count=0,
            well_capacity_ul=0.0,
            well_area_mm2=None,
            well_names=(),
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    # ------------------------------------------------------------------ synthetic empty jobs

    def _resolve_new_job_id(self, world: LabWorld, slot_id: str, explicit_job_id: str | None) -> tuple[str, int | None]:
        if explicit_job_id is not None:
            try:
                jid = _check_nonempty_str(explicit_job_id, name="job_id")
            except ValueError as exc:
                raise GridIONEmptyAdapterError(
                    "InvalidParameter",
                    str(exc),
                    "provide a non-empty job_id string without surrounding whitespace",
                ) from None
            if world.has_job(jid) or jid in self._public_jobs:
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"Job {jid!r} is already registered",
                    "use a unique job_id",
                )
            return jid, None
        seq = self._job_seq + 1
        while True:
            candidate = f"{self._device_id}/{slot_id}/empty-{seq}"
            if not world.has_job(candidate) and candidate not in self._public_jobs:
                return candidate, seq
            seq += 1

    def _validate_duration_us(self, duration_s: object, *, started_us: int) -> tuple[float, int]:
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s):
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                f"duration_s must be a positive finite real number, got {duration_s!r}",
                "provide a positive finite synthetic duration in seconds",
            )
        if duration_s <= 0:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                f"duration_s ({duration_s!r}) must be strictly positive",
                "provide a positive synthetic duration in seconds",
            )
        try:
            dur_us = seconds_to_us(duration_s, name="duration_s")
        except ValueError as exc:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                str(exc),
                "provide a positive duration within the world clock horizon",
            ) from None
        if dur_us <= 0:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                f"duration_s ({duration_s!r}) must round to at least 1 microsecond",
                "provide a duration of at least 1e-6 seconds",
            )
        if started_us + dur_us > MAX_TIME_US:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                f"Planned deadline exceeds world clock maximum ({MAX_TIME_US} us)",
                "choose a shorter synthetic duration",
            )
        return us_to_seconds(dur_us), dur_us

    def _build_public_job_receipt(
        self,
        ctx: _ActiveSlotJob,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        finished_s = us_to_seconds(finished_us) if finished_us is not None else None
        elapsed_us = (finished_us - ctx.started_us) if finished_us is not None else None
        elapsed_s = us_to_seconds(elapsed_us) if elapsed_us is not None else None
        terminal_receipt: dict[str, Any] | None = None
        if status != "running":
            assert elapsed_us is not None and elapsed_s is not None
            terminal_receipt = {
                "kind": "synthetic_empty_terminal",
                "slot_id": ctx.slot_id,
                "carrier_id": ctx.carrier_id,
                "outcome": status,
                "elapsed_s": elapsed_s,
                "elapsed_us": elapsed_us,
                "sequence_data": None,
            }
        receipt = {
            "ok": ok,
            "job_id": ctx.job_id,
            "device_id": self._device_id,
            "slot_id": ctx.slot_id,
            "carrier_id": ctx.carrier_id,
            "carrier_format": GRIDION_EMPTY_FIXTURE_FORMAT_NAME,
            "op": "empty_slot_cycle",
            "mode": GRIDION_SIMULATION_MODE,
            "status": status,
            "started_s": ctx.started_s,
            "started_us": ctx.started_us,
            "planned_duration_s": ctx.planned_duration_s,
            "planned_duration_us": ctx.planned_duration_us,
            "expected_finish_s": ctx.deadline_s,
            "expected_finish_us": ctx.deadline_us,
            "finished_s": finished_s,
            "finished_us": finished_us,
            "elapsed_s": elapsed_s,
            "elapsed_us": elapsed_us,
            "terminal_receipt": terminal_receipt,
            "error": error,
        }
        return _copy_plain_public_value(receipt, path=f"gridion.{self._device_id}.job_receipt")

    def _record_job_views(self, ctx: _ActiveSlotJob, receipt: Mapping[str, Any]) -> None:
        self._public_jobs[ctx.job_id] = deepcopy(dict(receipt))
        self._job_ledger[ctx.job_id] = {
            **deepcopy(dict(receipt)),
            "run_number": ctx.run_number,
            "armed_fault_us": ctx.fault_us,
            "armed_fault_code": ctx.fault_code,
            "armed_fault_hidden_note": ctx.fault_hidden_note,
        }

    def start_empty_job(
        self,
        slot_id: str,
        duration_s: float | int,
        *,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a synthetic empty-slot clock/state job on ``slot_id`` via ``LabWorld.admit_job``."""
        world = self._require_world()
        self._require_slot_capability(slot_id)
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        planned_s, dur_us = self._validate_duration_us(duration_s, started_us=started_us)

        slot_key: SlotKey = (self._device_id, slot_id)
        if slot_id in self._unconfirmed_slots or world.slot_status(slot_key).uncertain_carrier is not None:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is pending confirmation and cannot start a job",
                "confirm the carrier slot with LabWorld.confirm_carrier_slot first",
            )
        slot_st = self._slot_states[slot_id]
        if slot_st == "faulted":
            raise GridIONEmptyAdapterError(
                "DeviceFaulted",
                f"{self._device_id}.{slot_id} is faulted and cannot start a synthetic job",
                f"call recover({slot_id!r}) before starting a job on {self._device_id}.{slot_id}",
            )
        if slot_st == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} already has an active synthetic job",
                f"wait for {self._device_id}.{slot_id} to complete or cancel it first",
            )

        world_occ = world.occupant(slot_key)
        host_occ = self._positions[slot_id]
        if world_occ is None or host_occ is None or world_occ != host_occ:
            raise GridIONEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} has no confirmed empty fixture",
                f"load a zero-well {GRIDION_EMPTY_FIXTURE_FORMAT_NAME} fixture into {self._device_id}.{slot_id} first",
            )
        rec = world.carrier_record(world_occ)
        if rec.state != OCCUPIED or rec.slot != slot_key:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"Fixture {world_occ!r} is not confirmed seated at {self._device_id}.{slot_id}",
                "confirm carrier placement before starting a job",
            )
        carrier = world.get_carrier(world_occ)
        descriptor = CarrierDescriptor.from_carrier(carrier)
        if not _is_valid_empty_fixture_descriptor(descriptor) or bool(carrier.wells):
            raise GridIONEmptyAdapterError(
                "WrongFormat",
                f"Carrier {world_occ!r} at {self._device_id}.{slot_id} is not an empty zero-well "
                f"{GRIDION_EMPTY_FIXTURE_FORMAT_NAME}",
                f"seat an empty zero-well {GRIDION_EMPTY_FIXTURE_FORMAT_NAME} before starting a job",
            )

        world_job_id, next_seq = self._resolve_new_job_id(world, slot_id, job_id)
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        next_run_number = self._slot_run_counts[slot_id] + 1

        # Snapshot armed fault queue before consumption so any scheduler error rolls back atomically.
        prev_fault_queue = list(self._armed_synthetic_faults[slot_id])
        prev_last_step_s = self._last_step_s
        armed_fault = self._consume_armed_fault(slot_id, next_run_number)

        fault_us: int | None = None
        fault_code: str | None = None
        fault_note: str | None = None
        phase_specs: tuple[tuple[int, Callable[[DeadlineJob, int], object]], ...] | None = None
        if armed_fault is not None:
            offset_us = (
                armed_fault.at_elapsed_us
                if armed_fault.at_elapsed_us is not None
                else max(1, dur_us // 2)
            )
            fault_us = min(deadline_us, started_us + offset_us)
            fault_code = armed_fault.error_code
            fault_note = armed_fault.hidden_note

        ctx = _ActiveSlotJob(
            job_id=world_job_id,
            slot_id=slot_id,
            carrier_id=world_occ,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=planned_s,
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            run_number=next_run_number,
            fault_us=fault_us,
            fault_code=fault_code,
            fault_hidden_note=fault_note,
        )
        if fault_us is not None:
            phase_specs = ((fault_us, self._make_fault_phase_callback(ctx)),)

        public_metadata = {
            "op": "empty_slot_cycle",
            "mode": GRIDION_SIMULATION_MODE,
            "device_id": self._device_id,
            "slot_id": slot_id,
            "carrier_id": world_occ,
            "planned_duration_s": planned_s,
        }

        try:
            self._active_jobs[slot_id] = ctx
            self._slot_states[slot_id] = "running"
            self._slot_run_counts[slot_id] = next_run_number
            self._last_step_s = max(self._last_step_s, started_s)
            world.admit_job(
                world_job_id,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata=public_metadata,
                phases=phase_specs,
            )
        except BaseException:
            self._active_jobs[slot_id] = None
            self._slot_states[slot_id] = "idle"
            self._slot_run_counts[slot_id] = next_run_number - 1
            self._armed_synthetic_faults[slot_id] = prev_fault_queue
            self._last_step_s = prev_last_step_s
            raise

        if next_seq is not None:
            self._job_seq = next_seq

        receipt = self._build_public_job_receipt(ctx, status="running", ok=True)
        self._record_job_views(ctx, receipt)
        return receipt

    def _make_fault_phase_callback(
        self,
        ctx: _ActiveSlotJob,
    ) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _on_fault_phase(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_jobs.get(ctx.slot_id) is not ctx:
                return None
            ctx.settled = True
            self._active_jobs[ctx.slot_id] = None
            self._slot_states[ctx.slot_id] = "faulted"
            err_code = ctx.fault_code or GRIDION_DEFAULT_SYNTHETIC_FAULT_CODE
            self._slot_faults[ctx.slot_id] = err_code
            self._last_step_s = max(self._last_step_s, us_to_seconds(phase_us))
            receipt = self._build_public_job_receipt(
                ctx,
                status="failed",
                ok=False,
                finished_us=phase_us,
                error=err_code,
            )
            self._record_job_views(ctx, receipt)
            return SettlementOutcome(status="failed", result=receipt)

        return _on_fault_phase

    def _on_job_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx: _ActiveSlotJob | None = None
        for active in self._active_jobs.values():
            if active is not None and active.job_id == job.job_id:
                ctx = active
                break
        if ctx is None or ctx.settled:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id} has no matching active job {job.job_id!r} to settle",
                "verify scheduler and slot state",
            )
        ctx.settled = True
        self._active_jobs[ctx.slot_id] = None
        self._slot_states[ctx.slot_id] = "idle"
        self._slot_faults[ctx.slot_id] = None
        self._last_step_s = max(self._last_step_s, us_to_seconds(due_us))
        receipt = self._build_public_job_receipt(
            ctx,
            status="completed",
            ok=True,
            finished_us=due_us,
        )
        self._record_job_views(ctx, receipt)
        return SettlementOutcome(status="completed", result=receipt)

    def cancel(
        self,
        slot_or_job_id: str,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
    ) -> dict[str, Any]:
        """Cancel the active synthetic job identified by ``slot_id`` or ``job_id`` at current world time."""
        world = self._require_world()
        if status not in ("cancelled", "stopped"):
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                f"cancel status must be 'cancelled' or 'stopped', got {status!r}",
                "pass status='cancelled' or status='stopped'",
            )
        try:
            target = _check_nonempty_str(slot_or_job_id, name="slot_or_job_id")
        except ValueError as exc:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                str(exc),
                "pass a valid slot_id ('X1' to 'X5') or active job_id",
            ) from None

        ctx: _ActiveSlotJob | None = None
        if target in self._capabilities:
            ctx = self._active_jobs[target]
            if ctx is None:
                raise GridIONEmptyAdapterError(
                    "NoActiveJob",
                    f"{self._device_id}.{target} has no active synthetic job to cancel",
                    f"start a job on {self._device_id}.{target} before cancelling",
                )
        else:
            for active in self._active_jobs.values():
                if active is not None and active.job_id == target:
                    ctx = active
                    break
            if ctx is None:
                raise GridIONEmptyAdapterError(
                    "NoActiveJob",
                    f"{self._device_id} has no active synthetic job matching {target!r}",
                    "pass an active slot_id ('X1' to 'X5') or running job_id",
                )

        settled_receipt: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            assert ctx is not None
            ctx.settled = True
            self._active_jobs[ctx.slot_id] = None
            self._slot_states[ctx.slot_id] = "idle"
            self._slot_faults[ctx.slot_id] = None
            self._last_step_s = max(self._last_step_s, us_to_seconds(cancel_us))
            receipt = self._build_public_job_receipt(
                ctx,
                status=status,
                ok=False,
                finished_us=cancel_us,
            )
            self._record_job_views(ctx, receipt)
            settled_receipt.update(receipt)
            return receipt

        try:
            event: SettlementEvent = world.cancel_job(
                ctx.job_id,
                status=status,
                on_cancel=_on_cancel,
                allow_terminal=False,
            )
        except DeadlineError as exc:
            raise GridIONEmptyAdapterError(
                exc.error_id if exc.error_id in GRIDION_EMPTY_DECLARED_ERRORS else "CommandRejected",
                exc.message,
                exc.fix,
            ) from None

        return deepcopy(settled_receipt) if settled_receipt else deepcopy(event.result)

    cancel_slot_job = cancel

    def recover(self, slot_id: str | None = None) -> dict[str, Any]:
        """Recover a faulted slot (or all faulted slots when ``slot_id=None``) back to ``"idle"``."""
        if slot_id is not None:
            self._require_slot_capability(slot_id)
            if self._slot_states[slot_id] != "faulted":
                raise GridIONEmptyAdapterError(
                    "CommandRejected",
                    f"{self._device_id}.{slot_id} is {self._slot_states[slot_id]!r} and does not require recovery",
                    f"only call recover({slot_id!r}) when {self._device_id}.{slot_id} is faulted",
                )
            self._slot_states[slot_id] = "idle"
            self._slot_faults[slot_id] = None
            return self.inspect()

        faulted = [sid for sid in self._slot_ids if self._slot_states[sid] == "faulted"]
        if not faulted:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id} has no faulted slots requiring recovery",
                "only call recover when at least one GridION slot is faulted",
            )
        for sid in faulted:
            self._slot_states[sid] = "idle"
            self._slot_faults[sid] = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        """Return a defensive S2-safe copy of the public synthetic job receipt."""
        try:
            jid = _check_nonempty_str(job_id, name="job_id")
        except ValueError as exc:
            raise GridIONEmptyAdapterError(
                "InvalidParameter",
                str(exc),
                "pass a valid job_id string",
            ) from None
        record = self._public_jobs.get(jid)
        if record is None:
            raise GridIONEmptyAdapterError(
                "CommandRejected",
                f"Unknown synthetic job {jid!r} on {self._device_id}",
                "pass a job_id returned by start_empty_job",
            )
        return deepcopy(record)

    # ------------------------------------------------------------------ EventDrivenDevice (S18)

    def next_deadline_s(self) -> float | None:
        """Earliest public planned completion time across active slots (never peeks hidden faults)."""
        deadlines = [ctx.deadline_s for ctx in self._active_jobs.values() if ctx is not None]
        return min(deadlines) if deadlines else None

    def step_to(self, time_s: float) -> None:
        """Validate monotonic time progression for ``EventDrivenDevice`` compliance."""
        target_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target_s

    # ------------------------------------------------------------------ DualView (S2)

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection omitting ``hidden_meta`` and armed fault schedules."""
        is_attached = self.attached
        confirmed = self.confirmed_positions()
        occupied = {slot_id: cid for slot_id, cid in confirmed.items() if cid is not None}
        active_jobs = {
            slot_id: ctx.job_id
            for slot_id in self._slot_ids
            if (ctx := self._active_jobs[slot_id]) is not None
        }
        faulted_slots = [slot_id for slot_id in self._slot_ids if self._slot_states[slot_id] == "faulted"]
        slot_faults = {
            slot_id: self._slot_faults[slot_id]
            for slot_id in self._slot_ids
            if self._slot_states[slot_id] == "faulted" and self._slot_faults[slot_id] is not None
        }
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self._label,
            "display_name": self._display_name,
            "mode": GRIDION_SIMULATION_MODE,
            "state": self.state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "slot_states": dict(self._slot_states),
            "active_jobs": active_jobs,
            "faulted_slots": faulted_slots,
            "slot_faults": slot_faults,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"gridion.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta``, armed faults, and job ledger."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
                "slot_run_counts": dict(self._slot_run_counts),
                "armed_synthetic_faults": {
                    slot_id: [
                        {
                            "error_code": item.error_code,
                            "at_elapsed_us": item.at_elapsed_us,
                            "run_number": item.run_number,
                            "hidden_note": item.hidden_note,
                        }
                        for item in items
                    ]
                    for slot_id, items in self._armed_synthetic_faults.items()
                    if items
                },
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


def attach_gridion_empty_to_world(
    world: LabWorld,
    *,
    device_id: str = GRIDION_DEFAULT_DEVICE_ID,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldGridIONEmptyAdapter:
    """Create and attach a ``WorldGridIONEmptyAdapter`` to ``world`` in one step."""
    return WorldGridIONEmptyAdapter(
        device_id=device_id,
        world=world,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "GRIDION_ASSET_ID",
    "GRIDION_DEFAULT_DEVICE_ID",
    "GRIDION_DEFAULT_SYNTHETIC_FAULT_CODE",
    "GRIDION_EMPTY_DECLARED_ERRORS",
    "GRIDION_EMPTY_FIXTURE_FORMAT",
    "GRIDION_EMPTY_FIXTURE_FORMAT_NAME",
    "GRIDION_LABEL",
    "GRIDION_SIMULATION_MODE",
    "GRIDION_SLOT_COUNT",
    "GRIDION_SLOT_IDS",
    "GridIONEmptyAdapterError",
    "WorldGridIONEmptyAdapter",
    "attach_gridion_empty_to_world",
    "load_gridion_catalog_entry",
    "make_empty_fixture",
]
