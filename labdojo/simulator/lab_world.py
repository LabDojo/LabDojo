"""Phase 2 unified LabWorld core: slots, carriers, devices, UnifiedLabClock, deadlines, lineage, and transactions.

This module integrates the Phase 2 kernel slices into one authoritative ``LabWorld`` entrypoint:
1. Exclusive slot occupancy, carrier location projection, and physical host observation via ``WorldSlotIndex``.
2. Device load/unload interlock guards reusing ``station_protocol`` contracts
   (``DualView``, ``CarrierHost``, ``EventDrivenDevice``, ``DeviceFault``, and ``DEVICE_STATES``).
3. Shared registrable sample evolution via ``UnifiedLabClock`` with automatic condition handoff
   on carrier registration, migration, confirmation, and device/slot condition changes.
4. Monotonic microsecond-aligned public deadline scheduling via ``WorldDeadlineScheduler``.
5. Single world-wide ``LineageLog`` supporting ``lineage=False | True | "internal"`` with zero
   ``external`` cross-log edges and evaluator-only ``ComponentReceipt`` recording.
6. Atomic inert liquid transactions (``transfer_liquid``, ``exchange_well_liquid``, ``aliquot``)
   and declared S2 public error receipt conversion via ``world_transactions``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import inspect as py_inspect
from math import isfinite
import re
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator import theta as theta_mod
from labdojo.simulator.labware import FOOTPRINTS, SEALS, Carrier, CarrierFormat, Plate, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.world_theta import (
    WorldThetaRegistry,
    consumable_owner_id,
    extract_theta_specs,
    fault_owner_id,
    filter_theta_specs,
    instrument_owner_id,
    lab_owner_id,
    truth_owner_id,
)
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    CarrierHost,
    DeviceFault,
    DeviceState,
    DualView,
    EventDrivenDevice,
    check_monotonic_time,
    is_valid_device_state,
)
from labdojo.simulator.unified_lab_clock import ProcessHook, UnifiedLabClock
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    AdvanceReport,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    WorldDeadlineScheduler,
    check_time_us,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import (
    OCCUPIED,
    SLOT_ERRORS,
    UNCERTAIN,
    CarrierRecord,
    SlotError,
    SlotKey,
    SlotStatus,
    TransferPlan,
    TransferReceipt,
    WorldSlotIndex,
    normalize_slot,
)
from labdojo.simulator.world_topology import (
    TimedTransferReceipt,
    TransitEdge,
    ZoneTopology,
)
from labdojo.simulator.world_transactions import (
    BatchTransferReceipt,
    DECLARED_WORLD_ERRORS,
    TransactionReceipt,
    _serialize_component_receipt,
    execute_aliquot,
    execute_transfer_liquid,
    execute_transfer_plate_batch,
    public_error_receipt,
    world_transaction,
)


UNREGISTERED_LOCATION: tuple[str, None] = ("bench", None)

DEVICE_GUARD_ERRORS: dict[str, str] = {
    **SLOT_ERRORS,
    "PositionUnknown": "The named slot does not belong to the target device.",
    "WrongFormat": "The carrier format is not accepted by the target device slot.",
    "DeviceFaulted": "The device is faulted and cannot perform the requested carrier operation.",
    "DoorClosed": "The device access door or lid must be open before loading or unloading.",
}


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _copy_plain_public_value(value: object, *, path: str = "public") -> Any:
    """Validate and copy JSON-plain values so public views cannot leak simulator objects."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_copy_plain_public_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value)]
    if isinstance(value, tuple):
        return tuple(_copy_plain_public_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value))
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} keys must be strings")
            out[key] = _copy_plain_public_value(item, path=f"{path}.{key}")
        return out
    raise TypeError(f"{path} only accepts plain public values, got {type(value).__name__}")


def _copy_hidden_mapping(value: Mapping[str, Any] | None, *, name: str = "hidden_meta") -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping or None")
    for key in value:
        if not isinstance(key, str):
            raise ValueError(f"{name} keys must be strings")
    return deepcopy(dict(value))


def _resolve_slot_arg(slot_or_device: SlotKey | str, slot_id: str | None = None) -> SlotKey:
    if slot_id is not None:
        if not isinstance(slot_or_device, str):
            raise ValueError("when slot_id is given, the first slot argument must be a device_id string")
        return normalize_slot((slot_or_device, slot_id))
    return normalize_slot(slot_or_device)


def _format_slot(slot: SlotKey) -> str:
    return f"{slot[0]}.{slot[1]}"


def _sanitize_public_device_error(
    exc: BaseException,
    *,
    op: str,
    carrier_id: str | None = None,
    slot: SlotKey | None = None,
    uncertain_slots: tuple[SlotKey, ...] = (),
) -> DeviceFault:
    """Convert any raw host, guard, or inspect exception into a sanitized declared DeviceFault/SlotError.

    Callers MUST raise the returned exception AFTER exiting the ``except`` block so ``__context__``
    is ``None`` and neither public fields, ``payload()``, formatted tracebacks, nor ``__context__``
    can retain raw host strings.
    """
    who = f"carrier {carrier_id}" if carrier_id is not None else "carrier"
    if uncertain_slots:
        slots_text = ", ".join(_format_slot(item) for item in uncertain_slots)
        return SlotError(
            "CommandRejected",
            f"Operation {op} could not confirm physical placement for {who}; locked slots: {slots_text}",
            f"restore observation on {slots_text} and call confirm_carrier_slot for {who}",
        )

    raw_id = exc.error_id if isinstance(exc, DeviceFault) else None
    declared_id = raw_id if (isinstance(raw_id, str) and raw_id in DEVICE_GUARD_ERRORS) else "CommandRejected"
    where = f"slot {_format_slot(slot)}" if slot is not None else "device slot"
    if declared_id == "DoorClosed":
        return DeviceFault(
            "DoorClosed",
            f"{where} access is closed and blocks {op} for {who}",
            f"open access for {where} and retry {op}",
        )
    if declared_id == "WrongFormat":
        return DeviceFault(
            "WrongFormat",
            f"{where} does not accept the format of {who}",
            f"choose a slot compatible with {who}",
        )
    if declared_id == "DeviceFaulted":
        return DeviceFault(
            "DeviceFaulted",
            f"{where} device is faulted and cannot perform {op} for {who}",
            f"recover the device owning {where} before retrying {op}",
        )
    if declared_id == "PositionUnknown":
        return DeviceFault(
            "PositionUnknown",
            f"{where} is not a valid device position for {op}",
            "specify a declared device slot",
        )
    if declared_id == "DeviceBusy":
        return SlotError(
            "DeviceBusy",
            f"{where} is busy and cannot perform {op} for {who}",
            f"wait for active device work on {where} to finish and retry {op}",
        )
    if declared_id == "PositionOccupied":
        return SlotError(
            "PositionOccupied",
            f"{where} is occupied and cannot accept {who}",
            f"clear {where} or choose another slot",
        )
    if declared_id == "CarrierMissing":
        return SlotError(
            "CarrierMissing",
            f"{who} is missing from {where} during {op}",
            f"refresh {who} location before retrying {op}",
        )
    return SlotError(
        "CommandRejected",
        f"Device rejected {op} for {who} at {where}",
        f"verify device state and observation on {where} before retrying {op}",
    )


@dataclass(frozen=True)
class CarrierDescriptor:
    """Strictly public, immutable carrier summary passed to device guards and CarrierHost hooks.

    Exposes only public static carrier metadata and never exposes ``Plate``, ``Well`` contents,
    true volumes, dye amounts, raw seal leakage, or ``hidden_meta``.
    """

    carrier_id: str
    format: str
    category: str
    label: str
    sealed: bool
    well_count: int
    well_capacity_ul: float
    well_area_mm2: float | None
    well_names: tuple[str, ...]
    footprint: str = "sbs"

    @property
    def id(self) -> str:
        """Alias matching ``station_protocol.CarrierHost`` expectations."""
        return self.carrier_id

    @classmethod
    def from_carrier(cls, carrier: Carrier) -> "CarrierDescriptor":
        if not isinstance(carrier, Carrier):
            raise TypeError("carrier must be a labware.Carrier instance")
        return cls(
            carrier_id=carrier.id,
            format=carrier.format,
            category=carrier.format_spec.category,
            label=carrier.label,
            sealed=carrier.sealed,
            well_count=carrier.format_spec.well_count,
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            well_names=carrier.well_names,
            footprint=carrier.footprint,
        )


@dataclass(frozen=True)
class SlotCapability:
    """Static public capability and interlock policy for one device slot."""

    slot_id: str
    accepted_formats: tuple[str, ...] = ()
    allow_while_running: bool = False
    allow_unload_while_faulted: bool = True
    require_access_open: bool = False
    access_field: str = "access_open"
    description: str = ""

    def __post_init__(self) -> None:
        _check_nonempty_str(self.slot_id, name="slot_id")
        if isinstance(self.accepted_formats, (str, bytes)):
            raise TypeError("accepted_formats must be a sequence of carrier format names")
        normalized_formats = tuple(
            dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in self.accepted_formats)
        )
        object.__setattr__(self, "accepted_formats", normalized_formats)
        for flag_name in ("allow_while_running", "allow_unload_while_faulted", "require_access_open"):
            if not isinstance(getattr(self, flag_name), bool):
                raise TypeError(f"{flag_name} must be a bool")
        _check_nonempty_str(self.access_field, name="access_field")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")

    def accepts_format(self, fmt: str) -> bool:
        return not self.accepted_formats or fmt in self.accepted_formats

    def inspect(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "accepted_formats": list(self.accepted_formats),
            "allow_while_running": self.allow_while_running,
            "allow_unload_while_faulted": self.allow_unload_while_faulted,
            "require_access_open": self.require_access_open,
            "access_field": self.access_field,
            "description": self.description,
        }


@runtime_checkable
class CarrierSlotGuard(Protocol):
    """Side-effect-free device load/unload guard reusing ``station_protocol.DeviceFault``."""

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        ...

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        ...


@runtime_checkable
class WorldDevice(DualView, CarrierHost, CarrierSlotGuard, Protocol):
    """Phase 2.1 world device contract composing station_protocol DualView and CarrierHost."""


def _normalize_capabilities(slots: Iterable[str | SlotCapability]) -> tuple[SlotCapability, ...]:
    if isinstance(slots, (str, bytes)):
        raise TypeError("slots must be an iterable of slot_id strings or SlotCapability instances")
    out: list[SlotCapability] = []
    seen: set[str] = set()
    for item in slots:
        if isinstance(item, SlotCapability):
            cap = item
        elif isinstance(item, str):
            cap = SlotCapability(slot_id=item)
        else:
            raise TypeError("each slot must be a slot_id string or SlotCapability")
        if cap.slot_id in seen:
            raise ValueError(f"Duplicate slot_id {cap.slot_id!r}")
        seen.add(cap.slot_id)
        out.append(cap)
    return tuple(out)


def _check_station_public_state(device_id: str, public_view: Mapping[str, Any]) -> str | None:
    if "state" not in public_view:
        return None
    state = public_view["state"]
    if not is_valid_device_state(state):
        raise DeviceFault(
            "CommandRejected",
            f"Device {device_id!r} reported invalid station_protocol state {state!r}",
            f"device state must be one of {', '.join(DEVICE_STATES)}",
        )
    return state


def check_station_load_guard(
    device_id: str,
    capability: SlotCapability,
    public_view: Mapping[str, Any],
    carrier: CarrierDescriptor,
) -> None:
    """Apply standard station_protocol load interlocks using strictly public device and carrier data."""
    if not capability.accepts_format(carrier.format):
        raise DeviceFault(
            "WrongFormat",
            f"{device_id}.{capability.slot_id} accepts {', '.join(capability.accepted_formats)}, not {carrier.format}",
            "use a carrier whose format is accepted by this slot",
        )
    state = _check_station_public_state(device_id, public_view)
    if state == "faulted":
        raise DeviceFault(
            "DeviceFaulted",
            f"{device_id} is faulted and cannot accept carrier {carrier.carrier_id}",
            "recover the device before loading a carrier",
        )
    if state == "running" and not capability.allow_while_running:
        raise DeviceFault(
            "DeviceBusy",
            f"{device_id} is running and {capability.slot_id} does not allow loading while running",
            "wait for the active job to finish or stop before loading",
        )
    if capability.require_access_open and public_view.get(capability.access_field) is not True:
        raise DeviceFault(
            "DoorClosed",
            f"{device_id} requires {capability.access_field}=True before loading {capability.slot_id}",
            "open device access before loading",
        )


def check_station_unload_guard(
    device_id: str,
    capability: SlotCapability,
    public_view: Mapping[str, Any],
    carrier: CarrierDescriptor,
) -> None:
    """Apply standard station_protocol unload interlocks using strictly public device data."""
    state = _check_station_public_state(device_id, public_view)
    if state == "faulted" and not capability.allow_unload_while_faulted:
        raise DeviceFault(
            "DeviceFaulted",
            f"{device_id} is faulted and locks unloading of {carrier.carrier_id} from {capability.slot_id}",
            "recover the device before unloading",
        )
    if state == "running" and not capability.allow_while_running:
        raise DeviceFault(
            "DeviceBusy",
            f"{device_id} is running and {capability.slot_id} does not allow unloading while running",
            "wait for the active job to finish or stop before unloading",
        )
    if capability.require_access_open and public_view.get(capability.access_field) is not True:
        raise DeviceFault(
            "DoorClosed",
            f"{device_id} requires {capability.access_field}=True before unloading {capability.slot_id}",
            "open device access before unloading",
        )


class SlotDevice:
    """Reference station-protocol device implementing DualView, CarrierHost, and CarrierSlotGuard.

    Stores only confirmed carrier IDs per slot (never owns ``Plate`` objects or well contents)
    and enforces lifecycle-state, access/door, and carrier-format interlocks using
    ``station_protocol.DeviceFault``.
    """

    def __init__(
        self,
        device_id: str,
        slots: Iterable[str | SlotCapability],
        *,
        state: DeviceState = "idle",
        access_name: str | None = None,
        access_open: bool = True,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        caps = _normalize_capabilities(slots)
        if not caps:
            raise ValueError("SlotDevice requires at least one slot")
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        if access_name is not None:
            _check_nonempty_str(access_name, name="access_name")
        if not isinstance(access_open, bool):
            raise TypeError("access_open must be a bool")
        if public_meta is None:
            copied_public: dict[str, Any] = {}
        elif isinstance(public_meta, Mapping):
            copied_public = _copy_plain_public_value(public_meta, path="public_meta")
        else:
            raise TypeError("public_meta must be a mapping or None")
        copied_hidden = _copy_hidden_mapping(hidden_meta, name="hidden_meta")

        self._capabilities: dict[str, SlotCapability] = {cap.slot_id: cap for cap in caps}
        self._positions: dict[str, str | None] = {cap.slot_id: None for cap in caps}
        self._state: DeviceState = state
        self._access_name = access_name
        self._access_open = access_open
        self._public_meta = copied_public
        self._hidden_meta = copied_hidden

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def access_open(self) -> bool:
        return self._access_open

    @property
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(self._positions)

    def set_state(self, state: DeviceState) -> None:
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        self._state = state

    def set_access_open(self, is_open: bool) -> None:
        if not isinstance(is_open, bool):
            raise TypeError("is_open must be a bool")
        self._access_open = is_open

    def position_names(self) -> tuple[str, ...]:
        return tuple(self._positions)

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities.values())

    def _require_capability(self, slot_id: str) -> SlotCapability:
        cap = self._capabilities.get(slot_id)
        if cap is None:
            raise DeviceFault(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self._positions)}",
            )
        return cap

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_capability(slot_id)
        if self._positions[slot_id] is not None:
            raise DeviceFault(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds carrier {self._positions[slot_id]}",
                "unload the current carrier first",
            )
        check_station_load_guard(self._device_id, cap, self.inspect(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_capability(slot_id)
        occupant = self._positions[slot_id]
        if occupant is None:
            raise DeviceFault(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied slot",
            )
        if occupant != carrier.carrier_id:
            raise DeviceFault(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self.inspect(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        cap = self._require_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            cid = _check_nonempty_str(carrier, name="carrier_id")
            if cap.accepted_formats:
                raise DeviceFault(
                    "WrongFormat",
                    f"{self._device_id}.{position} requires a typed CarrierDescriptor to check accepted formats",
                    "pass a CarrierDescriptor or Carrier",
                )
            descriptor = CarrierDescriptor(
                carrier_id=cid,
                format="__untyped__",
                category="carrier",
                label="",
                sealed=False,
                well_count=0,
                well_capacity_ul=0.0,
                well_area_mm2=0.0,
                well_names=(),
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor, Carrier, or carrier_id string")
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        cap = self._require_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise DeviceFault(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied slot",
            )
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format="__loaded__",
            category="carrier",
            label="",
            sealed=False,
            well_count=0,
            well_capacity_ul=0.0,
            well_area_mm2=0.0,
            well_names=(),
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    def inspect(self) -> dict[str, Any]:
        """Strictly public operator view (never includes hidden_meta or Plate contents)."""
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "state": self._state,
            "positions": dict(self._positions),
            "public_meta": deepcopy(self._public_meta),
        }
        has_access_gate = self._access_name is not None or any(
            cap.require_access_open for cap in self._capabilities.values()
        )
        if has_access_gate:
            view["access_open"] = self._access_open
            if self._access_name is not None and self._access_name != "access":
                view[f"{self._access_name}_open"] = self._access_open
            for cap in self._capabilities.values():
                if cap.require_access_open:
                    view[cap.access_field] = self._access_open
        return view

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth view including hidden_meta."""
        return {
            **self.inspect(),
            "hidden_meta": deepcopy(self._hidden_meta),
        }


@dataclass(frozen=True)
class _DeviceRecord:
    device_id: str
    device: Any
    capabilities: Mapping[str, SlotCapability]
    slot_keys: tuple[SlotKey, ...]
    is_carrier_host: bool
    is_slot_guard: bool
    extra_guard: CarrierSlotGuard | None


def _extract_host_occupant_id(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    cid = getattr(value, "carrier_id", None)
    if isinstance(cid, str):
        return cid
    oid = getattr(value, "id", None)
    if isinstance(oid, str):
        return oid
    return repr(value)


def _sanitize_namespace_token(raw: str, *, fallback: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw.lower()).strip("_")
    return cleaned or fallback


def _coerce_zero_arg_conditions(
    value: Conditions | Callable[[], Conditions],
    *,
    name: str = "conditions",
) -> Callable[[], Conditions]:
    if isinstance(value, Conditions):
        return lambda _cond=value: _cond
    if callable(value):
        return value
    raise TypeError(f"{name} must be a Conditions instance or a callable returning Conditions")


def _coerce_device_conditions(
    device: Any,
    explicit: Conditions | Callable[..., Conditions] | None,
) -> Callable[[str], Conditions] | None:
    source = explicit
    if source is None:
        for attr in ("slot_conditions", "conditions_for_slot", "conditions"):
            candidate = getattr(device, attr, None)
            if callable(candidate) or isinstance(candidate, Conditions):
                source = candidate
                break
    if source is None:
        return None
    if isinstance(source, Conditions):
        return lambda _slot_id, _cond=source: _cond
    if not callable(source):
        raise TypeError("conditions must be a Conditions instance, callable, or None")
    try:
        sig = py_inspect.signature(source)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind in (py_inspect.Parameter.POSITIONAL_ONLY, py_inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == py_inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    except (TypeError, ValueError):
        params = []
        has_varargs = False
    if has_varargs or len(params) >= 1:
        return source  # type: ignore[return-value]
    return lambda _slot_id, _fn=source: _fn()


def _snapshot_wells_inventory(wells: Mapping[str, Well]) -> dict[str, Any]:
    """Summarize total volume, dye, solute components, and particulate/cell components across wells."""
    volume_ul = 0.0
    dye_nmol = 0.0
    solutes: dict[str, float] = {}
    particulates: dict[str, float] = {}
    for well in wells.values():
        volume_ul += float(well.volume_ul)
        dye_nmol += float(well.dye_nmol)
        for mapping in (well.components, getattr(well, "surface_components", ss.EMPTY)):
            for cname, item in mapping.items():
                amt = float(item.amount)
                if amt == 0.0:
                    continue
                kind = ss.component_type(cname).kind if cname in ss.REGISTRY else "solute"
                bucket = particulates if kind == "particulate" else solutes
                bucket[cname] = bucket.get(cname, 0.0) + amt
    return {
        "volume_ul": volume_ul,
        "dye_nmol": dye_nmol,
        "solutes": solutes,
        "particulates": particulates,
    }


def _merge_inventory_into(acc: dict[str, Any], inv: Mapping[str, Any]) -> None:
    acc["volume_ul"] += float(inv["volume_ul"])
    acc["dye_nmol"] += float(inv["dye_nmol"])
    for cname, amt in inv["solutes"].items():
        acc["solutes"][cname] = acc["solutes"].get(cname, 0.0) + float(amt)
    for cname, amt in inv["particulates"].items():
        acc["particulates"][cname] = acc["particulates"].get(cname, 0.0) + float(amt)


def _extract_device_consumables(dev_truth: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    candidates = [dev_truth.get("consumable_ledger")]
    hidden = dev_truth.get("hidden_meta")
    if isinstance(hidden, Mapping):
        candidates.append(hidden.get("consumable_ledger"))
    seen_keys: set[str] = set()
    for raw in candidates:
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                ks = str(k)
                if ks in seen_keys:
                    continue
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[ks] = float(v)
                    seen_keys.add(ks)
    return out


class _DeviceFaultCapturingProxy:
    """Wraps an EventDrivenDevice so DeviceFault raised during step_to converts into a declared failed receipt."""

    def __init__(self, device: EventDrivenDevice) -> None:
        self._device = device
        self.captured_fault: DeviceFault | None = None

    def next_deadline_s(self) -> float | None:
        return self._device.next_deadline_s()

    def step_to(self, time_s: float) -> None:
        self.captured_fault = None
        try:
            self._device.step_to(time_s)
        except DeviceFault as exc:
            if exc.error_id in DEVICE_GUARD_ERRORS:
                self.captured_fault = _sanitize_public_device_error(exc, op="step_to")
            else:
                self.captured_fault = exc


class LabWorld:
    """Phase 2 unified world core managing slots, carriers, devices, clock, deadlines, lineage, and transactions."""

    def __init__(
        self,
        *,
        world_id: str = "lab_world",
        slots: Iterable[SlotKey] = (),
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
        seed: Any = 0,
        ambient_conditions: Conditions | Callable[[], Conditions] | None = None,
        clock: UnifiedLabClock | None = None,
        lineage: bool | Literal["internal"] = False,
        lineage_namespace: str | None = None,
        lineage_task: str = "lab_world",
        lineage_version: int = 1,
        initial_time_us: int = 0,
        lab_theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        lab_theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        lab_theta_overrides: Mapping[str, Any] | None = None,
        lab_ambient_keys: tuple[str | None, str | None] | Mapping[str, str | None] | None = None,
        fault_theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        fault_theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        fault_theta_overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        truth_theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        truth_theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        truth_theta_overrides: Mapping[str, Any] | None = None,
        zone_topology: ZoneTopology | None = None,
    ) -> None:
        self._world_id = _check_nonempty_str(world_id, name="world_id")
        self._seed: Any = seed
        if public_meta is None:
            self._public_meta: dict[str, Any] = {}
        elif isinstance(public_meta, Mapping):
            self._public_meta = _copy_plain_public_value(public_meta, path="public_meta")
        else:
            raise TypeError("public_meta must be a mapping or None")
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(hidden_meta, name="hidden_meta")

        if lineage not in (False, True, "internal") or (isinstance(lineage, int) and not isinstance(lineage, bool)):
            raise ValueError(f"lineage must be False, True, or 'internal', got {lineage!r}")
        self._lineage_mode: bool | Literal["internal"] = lineage

        checked_init_us = check_time_us(initial_time_us, name="initial_time_us")
        if clock is None:
            self._clock = UnifiedLabClock(seed=seed)
            if checked_init_us > 0:
                self._clock.advance_to(us_to_seconds(checked_init_us))
            start_us = checked_init_us
        else:
            if not isinstance(clock, UnifiedLabClock):
                raise TypeError(f"clock must be a UnifiedLabClock instance, got {type(clock).__name__}")
            clock_us = seconds_to_us(clock.time_s, name="clock.time_s")
            if checked_init_us != 0 and checked_init_us != clock_us:
                raise ValueError(
                    f"initial_time_us ({checked_init_us}) disagrees with clock.time_s ({clock.time_s} s)"
                )
            self._clock = clock
            start_us = clock_us

        self._theta = WorldThetaRegistry(seed=seed)
        if lab_theta_specs is None and (
            lab_theta_drifts is not None or lab_theta_overrides is not None or lab_ambient_keys is not None
        ):
            raise ValueError("lab_theta_drifts/overrides/ambient_keys require lab_theta_specs")
        if fault_theta_specs is None and (fault_theta_drifts is not None or fault_theta_overrides is not None):
            raise ValueError("fault_theta_drifts/overrides require fault_theta_specs")
        if truth_theta_specs is None and (truth_theta_drifts is not None or truth_theta_overrides is not None):
            raise ValueError("truth_theta_drifts/overrides require truth_theta_specs")

        lab_faults: dict[str, Any] | None = None
        world_faults: dict[str, Any] | None = None
        if faults is not None:
            if not isinstance(faults, Mapping):
                raise ValueError("faults must be a mapping or None")
            if faults:
                if fault_theta_specs is not None and lab_theta_specs is None:
                    world_faults = dict(faults)
                elif lab_theta_specs is not None and fault_theta_specs is None:
                    lab_faults = dict(faults)
                elif lab_theta_specs is not None and fault_theta_specs is not None:
                    lab_keys, _ = extract_theta_specs(lab_theta_specs)
                    flt_keys, _ = extract_theta_specs(fault_theta_specs)
                    lab_faults = {}
                    world_faults = {}
                    for raw_k, raw_v in faults.items():
                        key = _check_nonempty_str(raw_k, name="fault override parameter name")
                        in_lab = key in lab_keys
                        in_flt = key in flt_keys
                        if in_lab and in_flt:
                            raise ValueError(f"fault override {key!r} is ambiguous between lab and fault theta specs")
                        if in_lab:
                            lab_faults[key] = raw_v
                        elif in_flt:
                            world_faults[key] = raw_v
                        else:
                            raise ValueError(f"fault override references undeclared parameter {key!r}")
                else:
                    raise ValueError("faults overrides require declared fault_theta_specs or lab_theta_specs")

        if lab_theta_specs is not None:
            self._theta.configure_lab(
                lab_theta_specs,
                drifts=lab_theta_drifts,
                overrides=lab_theta_overrides,
                faults=lab_faults,
                ambient_keys=lab_ambient_keys,
                time_s=us_to_seconds(start_us),
            )
        if fault_theta_specs is not None:
            self._theta.configure_fault(
                fault_theta_specs,
                drifts=fault_theta_drifts,
                overrides=fault_theta_overrides,
                faults=world_faults,
            )
        if truth_theta_specs is not None:
            self._theta.configure_truth(
                truth_theta_specs,
                drifts=truth_theta_drifts,
                overrides=truth_theta_overrides,
            )

        if ambient_conditions is not None:
            self._ambient_conditions: Callable[[], Conditions] = _coerce_zero_arg_conditions(
                ambient_conditions, name="ambient_conditions"
            )
        elif self._theta.ambient_conditions(time_s=us_to_seconds(start_us)) is not None:
            self._ambient_conditions = self._read_lab_theta_ambient_conditions
        else:
            self._ambient_conditions = _coerce_zero_arg_conditions(Conditions(), name="ambient_conditions")
        self._slot_conditions: dict[SlotKey, Callable[[], Conditions]] = {}
        self._device_conditions: dict[str, Callable[[str], Conditions]] = {}

        self._scheduler = WorldDeadlineScheduler(
            initial_time_us=start_us,
            on_advance=self._advance_sample_clock_to_us,
        )

        self._lineage: lin.LineageLog | None = None
        if lineage is not False:
            if lineage_namespace is not None:
                ns = _check_nonempty_str(lineage_namespace, name="lineage_namespace")
            else:
                seed_int = seed if (isinstance(seed, int) and not isinstance(seed, bool)) else 0
                if isinstance(lineage_version, bool) or not isinstance(lineage_version, int) or lineage_version < 0:
                    raise ValueError(f"lineage_version must be a nonnegative int, got {lineage_version!r}")
                task_slug = _sanitize_namespace_token(_check_nonempty_str(lineage_task, name="lineage_task"), fallback="lab_world")
                owner_slug = _sanitize_namespace_token(self._world_id, fallback="world")
                ns = lin.namespace(task_slug, seed_int, lineage_version, owner_slug)
            self._lineage = lin.LineageLog(
                ns,
                agent_view=(lineage is True),
                _exact_location_fields=True,
                _host_receipts=True,
            )

        self._slot_index = WorldSlotIndex(slots)
        self._carriers: dict[str, Carrier] = {}
        self._carriers_view: Mapping[str, Carrier] = MappingProxyType(self._carriers)
        self._plate_refs: dict[str, Plate] = {}
        self._carrier_initial_inventory: dict[str, dict[str, Any]] = {}
        self._carrier_exit_inventory: dict[str, dict[str, Any]] = {}
        self._retired_initial_inventory: dict[str, Any] = {
            "volume_ul": 0.0,
            "dye_nmol": 0.0,
            "solutes": {},
            "particulates": {},
        }
        self._retired_exit_inventory: dict[str, Any] = {
            "volume_ul": 0.0,
            "dye_nmol": 0.0,
            "solutes": {},
            "particulates": {},
        }
        self._exited_clock_evaporated_ul: float = 0.0
        self._devices: dict[str, Any] = {}
        self._devices_view: Mapping[str, Any] = MappingProxyType(self._devices)
        self._device_records: dict[str, _DeviceRecord] = {}
        self._public_receipts: list[dict[str, Any]] = []
        self._host_transactions: list[dict[str, Any]] = []
        self._tx_conservation_deltas: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._pre_commit_capture_hook: Callable[[], None] | None = None
        self._carrier_seq: int = 0
        if zone_topology is not None and not isinstance(zone_topology, ZoneTopology):
            raise TypeError(f"zone_topology must be a ZoneTopology or None, got {type(zone_topology).__name__}")
        self._zone_topology: ZoneTopology | None = zone_topology

    # ------------------------------------------------------------------ properties

    @property
    def zone_topology(self) -> ZoneTopology | None:
        return self._zone_topology

    def set_zone_topology(self, topology: ZoneTopology | None) -> None:
        if topology is not None and not isinstance(topology, ZoneTopology):
            raise TypeError(f"zone_topology must be a ZoneTopology or None, got {type(topology).__name__}")
        self._zone_topology = topology

    @property
    def world_id(self) -> str:
        return self._world_id

    @property
    def seed(self) -> Any:
        return self._seed

    @property
    def lab_theta(self) -> theta_mod.Theta | None:
        return self._theta.lab_theta

    @property
    def fault_theta(self) -> theta_mod.Theta | None:
        return self._theta.fault_theta

    @property
    def truth_theta(self) -> theta_mod.Theta | None:
        return self._theta.truth_theta

    @property
    def clock(self) -> UnifiedLabClock:
        return self._clock

    @property
    def scheduler(self) -> WorldDeadlineScheduler:
        return self._scheduler

    @property
    def slot_index(self) -> WorldSlotIndex:
        return self._slot_index

    @property
    def lineage(self) -> lin.LineageLog | None:
        return self._lineage

    @property
    def lineage_mode(self) -> bool | Literal["internal"]:
        return self._lineage_mode

    @property
    def time_us(self) -> int:
        return self._scheduler.now_us

    @property
    def time_s(self) -> float:
        return self._scheduler.now_s

    @property
    def carriers(self) -> Mapping[str, Carrier]:
        return self._carriers_view

    @property
    def devices(self) -> Mapping[str, Any]:
        return self._devices_view

    @property
    def slots(self) -> dict[SlotKey, str | None]:
        return {key: self._slot_index.occupant(key) for key in self._slot_index.slot_keys()}

    @property
    def public_meta(self) -> dict[str, Any]:
        return deepcopy(self._public_meta)

    @property
    def public_receipts(self) -> tuple[dict[str, Any], ...]:
        return tuple(deepcopy(item) for item in self._public_receipts)

    @property
    def host_transactions(self) -> tuple[dict[str, Any], ...]:
        return tuple(deepcopy(item) for item in self._host_transactions)

    # ------------------------------------------------------------------ clock hooks, conditions & theta owners

    def _read_lab_theta_ambient_conditions(self) -> Conditions:
        cond = self._theta.ambient_conditions(time_s=self.time_s)
        return cond if cond is not None else Conditions()

    def _read_ambient_conditions(self) -> Conditions:
        return self._ambient_conditions()

    def slot_conditions(self, slot: SlotKey | str, slot_id: str | None = None) -> Conditions:
        """Evaluate the active host/simulator ``Conditions`` currently broadcast to ``slot``."""
        key = _resolve_slot_arg(slot, slot_id)
        if not self._slot_index.has_slot(key):
            raise SlotError(
                "CommandRejected",
                f"Unknown slot {_format_slot(key)}",
                "register the slot before querying its conditions",
            )
        return self._conditions_provider_for_slot(key)()

    def configure_lab_theta(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        ambient_keys: tuple[str | None, str | None] | Mapping[str, str | None] | None = None,
        broadcast_ambient: bool = True,
        replace: bool = False,
        settle: bool = False,
    ) -> theta_mod.Theta:
        """Configure the world-unique ``lab`` theta owner and optionally broadcast ambient ``Conditions``."""
        if not isinstance(broadcast_ambient, bool):
            raise TypeError("broadcast_ambient must be a bool")
        theta_snap = self._theta.snapshot()
        clock_snap = self._clock.snapshot()
        prev_ambient = self._ambient_conditions
        try:
            drawn = self._theta.configure_lab(
                specs,
                drifts=drifts,
                overrides=overrides,
                faults=faults,
                ambient_keys=ambient_keys,
                replace=replace,
                time_s=self.time_s,
            )
            if broadcast_ambient and self._theta.ambient_conditions(time_s=self.time_s) is not None:
                for cid in sorted(self._carriers):
                    rec = self._slot_index.carrier_record(cid)
                    slot = rec.slot
                    if slot is not None and slot not in self._slot_conditions and slot[0] not in self._device_conditions:
                        self._clock.before_condition_change(self._carriers[cid].plate, settle=settle)
                self._ambient_conditions = self._read_lab_theta_ambient_conditions
            return drawn
        except Exception:
            self._theta.restore(theta_snap)
            self._clock.restore(clock_snap)
            self._ambient_conditions = prev_ambient
            raise

    def configure_fault_theta(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> theta_mod.Theta:
        """Configure the world-level ``fault`` theta owner via ``theta.sample_for``."""
        return self._theta.configure_fault(
            specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            replace=replace,
        )

    def configure_truth_theta(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> theta_mod.Theta:
        """Configure the evaluator-only world ``truth`` theta owner via ``theta.sample_for``."""
        return self._theta.configure_truth(
            specs,
            drifts=drifts,
            overrides=overrides,
            replace=replace,
        )

    def register_consumable_lot(
        self,
        lot_id: str,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        exist_ok: bool = False,
    ) -> theta_mod.Theta:
        """Register a lot-scoped ``consumable`` theta owner shared by all carriers of ``lot_id``."""
        return self._theta.register_consumable_lot(
            lot_id,
            specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            exist_ok=exist_ok,
        )

    def set_theta_overrides(
        self,
        scope: str,
        *,
        owner_id: str | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        settle: bool = False,
    ) -> theta_mod.Theta:
        """Apply legal explicit overrides/faults to a registered theta owner atomically."""
        if scope == "lab" and self._ambient_conditions == self._read_lab_theta_ambient_conditions:
            theta_snap = self._theta.snapshot()
            clock_snap = self._clock.snapshot()
            try:
                for cid in sorted(self._carriers):
                    rec = self._slot_index.carrier_record(cid)
                    slot = rec.slot
                    if slot is not None and slot not in self._slot_conditions and slot[0] not in self._device_conditions:
                        self._clock.before_condition_change(self._carriers[cid].plate, settle=settle)
                return self._theta.set_overrides(
                    scope,
                    owner_id=owner_id,
                    overrides=overrides,
                    faults=faults,
                    carriers=self._carriers,
                    time_s=self.time_s,
                )
            except Exception:
                self._theta.restore(theta_snap)
                self._clock.restore(clock_snap)
                raise
        return self._theta.set_overrides(
            scope,
            owner_id=owner_id,
            overrides=overrides,
            faults=faults,
            carriers=self._carriers,
            time_s=self.time_s,
        )

    def device_theta(self, device_id: str) -> theta_mod.Theta | None:
        return self._theta.instrument_theta(device_id)

    def device_theta_value(self, device_id: str, name: str, *, time_s: float | None = None) -> float:
        return self._theta.value("instrument", name, owner_id=device_id, time_s=self.time_s if time_s is None else time_s)

    def consumable_lot_theta(self, lot_id: str) -> theta_mod.Theta | None:
        return self._theta.consumable_lot_theta(lot_id)

    def carrier_lot_id(self, carrier_id: str) -> str | None:
        return self._theta.carrier_lot_id(carrier_id)

    def carrier_theta(self, carrier_id: str) -> theta_mod.Theta | None:
        return self._theta.carrier_theta(carrier_id)

    def carrier_theta_value(self, carrier_id: str, name: str, *, time_s: float | None = None) -> float:
        return self._theta.value("consumable", name, owner_id=carrier_id, time_s=self.time_s if time_s is None else time_s)

    def lab_theta_value(self, name: str, *, time_s: float | None = None) -> float:
        return self._theta.value("lab", name, time_s=self.time_s if time_s is None else time_s)

    def fault_theta_value(self, name: str, *, owner_id: str | None = None, time_s: float | None = None) -> float:
        return self._theta.value("fault", name, owner_id=owner_id, time_s=self.time_s if time_s is None else time_s)

    def truth_theta_value(self, name: str, *, time_s: float | None = None) -> float:
        return self._theta.value("truth", name, time_s=self.time_s if time_s is None else time_s)

    def theta_value(
        self,
        scope: str,
        name: str,
        *,
        owner_id: str | None = None,
        time_s: float | None = None,
    ) -> float:
        return self._theta.value(scope, name, owner_id=owner_id, time_s=self.time_s if time_s is None else time_s)

    def theta_class(self, scope: str, name: str, *, owner_id: str | None = None) -> str | None:
        return self._theta.cls(scope, name, owner_id=owner_id)

    def _conditions_provider_for_slot(self, slot: SlotKey) -> Callable[[], Conditions]:
        explicit = self._slot_conditions.get(slot)
        if explicit is not None:
            return explicit
        dev_provider = self._device_conditions.get(slot[0])
        if dev_provider is not None:
            return lambda _fn=dev_provider, _slot_id=slot[1]: _fn(_slot_id)
        return self._read_ambient_conditions

    def register_process_hook(self, hook: ProcessHook) -> ProcessHook:
        return self._clock.register_hook(hook)

    def unregister_process_hook(self, hook_id: str) -> ProcessHook:
        return self._clock.unregister_hook(hook_id)

    def process_hooks(self, *, stage: str | None = None) -> tuple[ProcessHook, ...]:
        return self._clock.hooks(stage=stage)

    def set_ambient_conditions(
        self,
        conditions: Conditions | Callable[[], Conditions],
        *,
        settle: bool = False,
    ) -> None:
        """Close old exposure on ambient-conditioned carriers and switch world ambient Conditions."""
        provider = _coerce_zero_arg_conditions(conditions, name="ambient_conditions")
        snap = self._clock.snapshot()
        try:
            for cid in sorted(self._carriers):
                rec = self._slot_index.carrier_record(cid)
                slot = rec.slot
                if slot is not None and slot not in self._slot_conditions and slot[0] not in self._device_conditions:
                    self._clock.before_condition_change(self._carriers[cid].plate, settle=settle)
            self._ambient_conditions = provider
        except Exception:
            self._clock.restore(snap)
            raise

    def set_slot_conditions(
        self,
        slot: SlotKey | str,
        conditions: Conditions | Callable[[], Conditions],
        slot_id: str | None = None,
        *,
        settle: bool = False,
    ) -> None:
        """Bind a Conditions provider to ``slot`` and close old exposure on any seated carrier."""
        key = _resolve_slot_arg(slot, slot_id)
        if not self._slot_index.has_slot(key):
            raise SlotError(
                "CommandRejected",
                f"Unknown slot {_format_slot(key)}",
                "register the slot before setting slot conditions",
            )
        provider = _coerce_zero_arg_conditions(conditions, name="conditions")
        occ = self._slot_index.occupant(key)
        if occ is not None:
            self._clock.set_conditions(self._carriers[occ].plate, provider, settle=settle)
        self._slot_conditions[key] = provider

    def clear_slot_conditions(
        self,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        settle: bool = False,
    ) -> None:
        """Remove an explicit slot Conditions override and revert seated carriers to device/ambient conditions."""
        key = _resolve_slot_arg(slot, slot_id)
        if not self._slot_index.has_slot(key):
            raise SlotError(
                "CommandRejected",
                f"Unknown slot {_format_slot(key)}",
                "register the slot before clearing slot conditions",
            )
        prev = self._slot_conditions.pop(key, None)
        occ = self._slot_index.occupant(key)
        if occ is not None:
            try:
                self._clock.set_conditions(
                    self._carriers[occ].plate,
                    self._conditions_provider_for_slot(key),
                    settle=settle,
                )
            except Exception:
                if prev is not None:
                    self._slot_conditions[key] = prev
                raise

    def notify_condition_change(
        self,
        device_or_slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        settle: bool = False,
    ) -> None:
        """Close old exposure on carriers seated on a device or slot before external condition mutation."""
        if isinstance(device_or_slot, tuple) or slot_id is not None:
            key = _resolve_slot_arg(device_or_slot, slot_id)
            if not self._slot_index.has_slot(key):
                raise SlotError("CommandRejected", f"Unknown slot {_format_slot(key)}", "register the slot first")
            target_slots: tuple[SlotKey, ...] = (key,)
        else:
            dev_id = _check_nonempty_str(device_or_slot, name="device_id")
            if dev_id not in self._device_records:
                raise SlotError("CommandRejected", f"Unknown device {dev_id!r}", "register the device first")
            target_slots = self._device_records[dev_id].slot_keys
        snap = self._clock.snapshot()
        try:
            for key in target_slots:
                occ = self._slot_index.occupant(key)
                if occ is not None:
                    self._clock.before_condition_change(self._carriers[occ].plate, settle=settle)
        except Exception:
            self._clock.restore(snap)
            raise

    def set_carrier_seal(self, carrier_id: str, seal: str) -> None:
        """Close old exposure before changing ``carrier.plate.seal``."""
        if seal not in SEALS:
            raise ValueError(f"seal must be one of {SEALS}, got {seal!r}")
        rec = self._slot_index.carrier_record(carrier_id)
        carrier = self._carriers[rec.carrier_id]
        if carrier.plate.seal == seal:
            return
        self._clock.before_seal_change(carrier.plate)
        object.__setattr__(carrier.plate, "seal", seal)

    # ------------------------------------------------------------------ time & public deadline scheduling

    def _advance_sample_clock_to_us(self, target_us: int) -> None:
        target_s = us_to_seconds(target_us)
        if target_s > self._clock.time_s:
            self._clock.advance_to(target_s)

    def _wrap_phase_callback(
        self,
        on_phase: Callable[[DeadlineJob, int], object],
        *,
        catch_device_fault: bool,
    ) -> Callable[[DeadlineJob, int], object]:
        if not callable(on_phase):
            raise TypeError(f"on_phase must be callable, got {type(on_phase).__name__}")
        if not catch_device_fault:
            return on_phase

        def _guarded_phase(job: DeadlineJob, phase_us: int, _cb=on_phase) -> object:
            try:
                return _cb(job, phase_us)
            except DeviceFault as exc:
                return SettlementOutcome(
                    status="failed",
                    result=public_error_receipt(
                        exc,
                        op="settle_job",
                        time_s=us_to_seconds(phase_us),
                        time_us=phase_us,
                        status="failed",
                        device_id=job.device_id,
                        job_id=job.job_id,
                    ),
                )

        return _guarded_phase

    def _prepare_phase_specs(
        self,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None,
        *,
        catch_device_fault: bool,
    ) -> tuple[tuple[int, Callable[[DeadlineJob, int], object]], ...] | None:
        if phases is None:
            return None
        if isinstance(phases, (str, bytes)) or not isinstance(phases, Sequence):
            raise TypeError(
                f"phases must be a sequence of (at_us, on_phase) pairs or None, got {type(phases).__name__}"
            )
        prepared: list[tuple[int, Callable[[DeadlineJob, int], object]]] = []
        for idx, spec in enumerate(phases):
            if isinstance(spec, (str, bytes)) or not isinstance(spec, Sequence) or len(spec) != 2:
                raise TypeError(f"phases[{idx}] must be a (at_us, on_phase) pair")
            raw_at_us, raw_cb = spec[0], spec[1]
            wrapped_cb = self._wrap_phase_callback(raw_cb, catch_device_fault=catch_device_fault)
            prepared.append((raw_at_us, wrapped_cb))
        return tuple(prepared)

    def admit_job(
        self,
        job_id: str,
        device_id: str,
        *,
        deadline_s: float | int | None = None,
        deadline_us: int | None = None,
        on_settle: Callable[[DeadlineJob, int], object] | None = None,
        deadline_source: Callable[[], int | None] | None = None,
        metadata: Mapping[str, object] | None = None,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None = None,
        catch_device_fault: bool = True,
    ) -> DeadlineJob:
        """Admit a scheduled job for a registered device into the shared ``WorldDeadlineScheduler``."""
        dev_id = _check_nonempty_str(device_id, name="device_id")
        if dev_id not in self._device_records:
            raise SlotError(
                "CommandRejected",
                f"Unknown device {dev_id!r}",
                "register the device before admitting jobs",
            )
        if deadline_s is not None and deadline_us is not None:
            raise ValueError("pass at most one of deadline_s or deadline_us")
        resolved_us = (
            seconds_to_us(deadline_s, name="deadline_s")
            if deadline_s is not None
            else deadline_us
        )
        if on_settle is not None and not callable(on_settle):
            raise TypeError(f"on_settle must be callable or None, got {type(on_settle).__name__}")
        if metadata is not None:
            _copy_plain_public_value(metadata, path="job.metadata")
        prepared_phases = self._prepare_phase_specs(phases, catch_device_fault=catch_device_fault)

        wrapped_settle = on_settle
        if catch_device_fault and on_settle is not None:
            def _guarded_settle(job: DeadlineJob, due_us: int, _cb=on_settle) -> object:
                try:
                    return _cb(job, due_us)
                except DeviceFault as exc:
                    return SettlementOutcome(
                        status="failed",
                        result=public_error_receipt(
                            exc,
                            op="settle_job",
                            time_s=us_to_seconds(due_us),
                            time_us=due_us,
                            status="failed",
                            device_id=job.device_id,
                            job_id=job.job_id,
                        ),
                    )
            wrapped_settle = _guarded_settle

        return self._scheduler.admit_job(
            job_id,
            dev_id,
            resolved_us,
            on_settle=wrapped_settle,
            deadline_source=deadline_source,
            metadata=metadata,
            phases=prepared_phases,
        )

    def admit_device_job(
        self,
        job_id: str,
        device_id: str,
        *,
        on_settle: Callable[[DeadlineJob, int], object] | None = None,
        metadata: Mapping[str, object] | None = None,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None = None,
        catch_device_fault: bool = True,
    ) -> DeadlineJob:
        """Admit a running job backed by a registered ``EventDrivenDevice``'s public ``next_deadline_s()``."""
        dev_id = _check_nonempty_str(device_id, name="device_id")
        dev_rec = self._device_records.get(dev_id)
        if dev_rec is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown device {dev_id!r}",
                "register the device before admitting jobs",
            )
        if not isinstance(dev_rec.device, EventDrivenDevice):
            raise TypeError(f"device {dev_id!r} must satisfy station_protocol.EventDrivenDevice")
        if on_settle is not None and not callable(on_settle):
            raise TypeError(f"on_settle must be callable or None, got {type(on_settle).__name__}")
        if metadata is not None:
            _copy_plain_public_value(metadata, path="job.metadata")
        prepared_phases = self._prepare_phase_specs(phases, catch_device_fault=catch_device_fault)

        if not catch_device_fault:
            return self._scheduler.admit_device_job(
                job_id,
                dev_id,
                dev_rec.device,
                on_settle=on_settle,
                metadata=metadata,
                phases=prepared_phases,
            )

        proxy = _DeviceFaultCapturingProxy(dev_rec.device)

        def _device_settle(job: DeadlineJob, due_us: int) -> object:
            if proxy.captured_fault is not None:
                fault = proxy.captured_fault
                return SettlementOutcome(
                    status="failed",
                    result=public_error_receipt(
                        fault,
                        op="settle_job",
                        time_s=us_to_seconds(due_us),
                        time_us=due_us,
                        status="failed",
                        device_id=job.device_id,
                        job_id=job.job_id,
                    ),
                )
            if on_settle is None:
                return None
            try:
                return on_settle(job, due_us)
            except DeviceFault as exc:
                return SettlementOutcome(
                    status="failed",
                    result=public_error_receipt(
                        exc,
                        op="settle_job",
                        time_s=us_to_seconds(due_us),
                        time_us=due_us,
                        status="failed",
                        device_id=job.device_id,
                        job_id=job.job_id,
                    ),
                )

        return self._scheduler.admit_device_job(
            job_id,
            dev_id,
            proxy,
            on_settle=_device_settle,
            metadata=metadata,
            phases=prepared_phases,
        )

    def schedule_job_phase(
        self,
        job_id: str,
        *,
        at_s: float | int | None = None,
        at_us: int | None = None,
        on_phase: Callable[[DeadlineJob, int], object],
        catch_device_fault: bool = True,
    ) -> None:
        """Attach one private internal phase callback to an active parent job."""
        if (at_s is None) == (at_us is None):
            raise ValueError("pass exactly one of at_s or at_us")
        resolved_us = seconds_to_us(at_s, name="at_s") if at_s is not None else at_us
        assert resolved_us is not None
        wrapped = self._wrap_phase_callback(on_phase, catch_device_fault=catch_device_fault)
        self._scheduler.schedule_job_phase(job_id, resolved_us, wrapped)

    def schedule_job_phases(
        self,
        job_id: str,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]],
        *,
        catch_device_fault: bool = True,
    ) -> None:
        """Atomically attach private internal phase callbacks to an active parent job."""
        if phases is None:
            raise TypeError("phases must be a sequence of (at_us, on_phase) pairs")
        prepared = self._prepare_phase_specs(phases, catch_device_fault=catch_device_fault)
        assert prepared is not None
        self._scheduler.schedule_job_phases(job_id, prepared)

    def clear_job_phases(self, job_id: str) -> None:
        """Remove all pending private internal phases attached to an active parent job."""
        self._scheduler.clear_job_phases(job_id)

    def update_job_deadline(
        self,
        job_id: str,
        *,
        deadline_s: float | int | None = None,
        deadline_us: int | None = None,
    ) -> DeadlineJob:
        if deadline_s is not None and deadline_us is not None:
            raise ValueError("pass at most one of deadline_s or deadline_us")
        resolved_us = seconds_to_us(deadline_s, name="deadline_s") if deadline_s is not None else deadline_us
        return self._scheduler.update_deadline(job_id, resolved_us)

    def cancel_job(
        self,
        job_id: str,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
        on_cancel: Callable[[DeadlineJob, int], object] | None = None,
        allow_terminal: bool = True,
    ) -> SettlementEvent:
        return self._scheduler.cancel_job(
            job_id,
            status=status,
            on_cancel=on_cancel,
            allow_terminal=allow_terminal,
        )

    def refresh_deadlines(self) -> tuple[DeadlineJob, ...]:
        return self._scheduler.refresh_deadlines()

    def has_job(self, job_id: str) -> bool:
        return self._scheduler.has_job(job_id)

    def job(self, job_id: str) -> DeadlineJob:
        return self._scheduler.job(job_id)

    def active_jobs(self) -> tuple[DeadlineJob, ...]:
        return self._scheduler.active_jobs()

    def terminal_jobs(self) -> tuple[DeadlineJob, ...]:
        return self._scheduler.terminal_jobs()

    def next_public_deadline_us(self) -> int | None:
        return self._scheduler.next_deadline_us()

    def next_public_deadline_s(self) -> float | None:
        return self._scheduler.next_deadline_s()

    def next_deadline_us(self) -> int | None:
        return self._scheduler.next_deadline_us()

    def next_deadline_s(self) -> float | None:
        return self._scheduler.next_deadline_s()

    def next_clock_grid_boundary_s(self, *, after_s: float | None = None) -> float | None:
        return self._clock.next_grid_boundary_s(after_s=after_s)

    def advance_to(self, target_s: float | int) -> AdvanceReport:
        """Advance monotonically to ``target_s``, settling due public deadlines and sample clock."""
        check_monotonic_time(self.time_s, target_s, name="target_s")
        return self._scheduler.advance_to_s(target_s)

    def advance_to_us(self, target_us: int) -> AdvanceReport:
        """Advance monotonically to exact integer-microsecond timestamp ``target_us``."""
        return self._scheduler.advance_to(target_us)

    def advance_by(self, duration_s: float | int) -> AdvanceReport:
        """Advance monotonically by a nonnegative finite duration in seconds."""
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s) or duration_s < 0:
            raise ValueError(f"duration_s must be a finite nonnegative real number, got {duration_s!r}")
        return self._scheduler.advance_by(seconds_to_us(duration_s, name="duration_s"))

    def advance_by_us(self, duration_us: int) -> AdvanceReport:
        """Advance monotonically by a nonnegative integer-microsecond duration."""
        report = self._scheduler.advance_by(duration_us)
        if self._pre_commit_capture_hook is not None:
            hook = self._pre_commit_capture_hook
            self._pre_commit_capture_hook = None
            hook()
        return report

    def step_to_next_deadline(
        self,
        *,
        max_s: float | int | None = None,
        max_us: int | None = None,
    ) -> AdvanceReport:
        """Advance to the next earliest public deadline (settling all same-tick jobs) or cap."""
        if max_s is not None and max_us is not None:
            raise ValueError("pass at most one of max_s or max_us")
        if max_s is not None:
            check_monotonic_time(self.time_s, max_s, name="max_s")
            cap_us: int | None = seconds_to_us(max_s, name="max_s")
        else:
            cap_us = max_us
        return self._scheduler.step_to_next_deadline(max_us=cap_us)

    # ------------------------------------------------------------------ transactions, liquid ops & lineage

    def transaction(self):
        """Atomic world transaction context manager rolling back unpublished increments on error."""
        return world_transaction(self)

    def _snapshot_well_refs_inventory(
        self,
        refs: Iterable[tuple[str, str]],
    ) -> dict[str, Any]:
        acc: dict[str, Any] = {
            "volume_ul": 0.0,
            "dye_nmol": 0.0,
            "solutes": {},
            "particulates": {},
        }
        seen: set[tuple[str, str]] = set()
        for cid, wname in refs:
            if not isinstance(cid, str) or not isinstance(wname, str):
                continue
            key = (cid, wname)
            if key in seen or cid not in self._carriers:
                continue
            seen.add(key)
            carrier = self._carriers[cid]
            wells_view = (
                self._clock.view(carrier.plate)
                if carrier.plate.id in self._clock.tracked()
                else carrier.plate.wells
            )
            well = wells_view.get(wname)
            if well is not None:
                _merge_inventory_into(acc, _snapshot_wells_inventory({wname: well}))
        return acc

    def _record_tx_conservation_delta(
        self,
        *,
        pre_inv: Mapping[str, Any],
        post_refs: Iterable[tuple[str, str]],
        receipt: Any,
        external_inflow_ul: float = 0.0,
        external_inflow_dye: float = 0.0,
    ) -> None:
        if not self._host_transactions:
            return
        tx_dict = self._host_transactions[-1]
        post_inv = self._snapshot_well_refs_inventory(post_refs)
        ext_ul = float(external_inflow_ul)
        ext_dye = float(external_inflow_dye)
        loss_ul = (float(pre_inv["volume_ul"]) + ext_ul) - float(post_inv["volume_ul"])
        loss_dye = (float(pre_inv["dye_nmol"]) + ext_dye) - float(post_inv["dye_nmol"])
        loss_solutes: dict[str, float] = {}
        for cname in set(pre_inv["solutes"]) | set(post_inv["solutes"]):
            diff = float(pre_inv["solutes"].get(cname, 0.0)) - float(post_inv["solutes"].get(cname, 0.0))
            if diff != 0.0:
                loss_solutes[cname] = diff
        loss_particulates: dict[str, float] = {}
        for cname in set(pre_inv["particulates"]) | set(post_inv["particulates"]):
            diff = float(pre_inv["particulates"].get(cname, 0.0)) - float(post_inv["particulates"].get(cname, 0.0))
            if diff != 0.0:
                loss_particulates[cname] = diff
        ev_seq = getattr(receipt, "event_seq", None)
        if ev_seq is not None:
            event_seqs: tuple[int, ...] = (int(ev_seq),)
        else:
            raw_seqs = getattr(receipt, "event_seqs", ()) or ()
            event_seqs = tuple(int(s) for s in raw_seqs if s is not None)
        self._tx_conservation_deltas[id(tx_dict)] = (
            tx_dict,
            {
                "external_inflow_ul": ext_ul,
                "external_inflow_dye": ext_dye,
                "loss_ul": loss_ul,
                "loss_dye": loss_dye,
                "loss_solutes": loss_solutes,
                "loss_particulates": loss_particulates,
                "event_seqs": event_seqs,
            },
        )
        if len(self._tx_conservation_deltas) > len(self._host_transactions):
            live_ids = {id(item) for item in self._host_transactions}
            for dead_key in [k for k in self._tx_conservation_deltas if k not in live_ids]:
                self._tx_conservation_deltas.pop(dead_key, None)

    def _run_liquid_tx_with_accounting(
        self,
        *,
        pre_refs: tuple[tuple[str, str], ...],
        run_tx: Callable[[], Any],
        post_refs_fn: Callable[[Any], Iterable[tuple[str, str]]],
        inflow_fn: Callable[[Any], tuple[float, float]],
    ) -> Any:
        pre_holder: list[dict[str, Any]] = [self._snapshot_well_refs_inventory(pre_refs)]

        def _capture_pre() -> None:
            pre_holder[0] = self._snapshot_well_refs_inventory(pre_refs)

        prev_hook = self._pre_commit_capture_hook
        self._pre_commit_capture_hook = _capture_pre
        try:
            receipt = run_tx()
        finally:
            self._pre_commit_capture_hook = prev_hook
        ext_ul, ext_dye = inflow_fn(receipt)
        self._record_tx_conservation_delta(
            pre_inv=pre_holder[0],
            post_refs=post_refs_fn(receipt),
            receipt=receipt,
            external_inflow_ul=ext_ul,
            external_inflow_dye=ext_dye,
        )
        return receipt

    def transfer_liquid(
        self,
        src_carrier_id: str,
        src_well: str,
        dst_carrier_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        actual_volume_ul: float | None = None,
        loss_ul: float = 0.0,
        remove_volume_ul: float = 0.0,
        actual_remove_volume_ul: float | None = None,
        add_dye_nmol: float = 0.0,
        exchange_volumes: tuple[float, float] | None = None,
        aspirate_height_mm: float | None = None,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
        _after_receipt_hook: Callable[[dict[str, Any]], object] | None = None,
    ) -> TransactionReceipt:
        """Atomically transfer inert liquid between wells or perform a same-well liquid exchange."""
        refs = ((src_carrier_id, src_well), (dst_carrier_id, dst_well))
        return self._run_liquid_tx_with_accounting(
            pre_refs=refs,
            run_tx=lambda: execute_transfer_liquid(
                self,
                src_carrier_id,
                src_well,
                dst_carrier_id,
                dst_well,
                volume_ul,
                instrument=instrument,
                duration_s=duration_s,
                actual_volume_ul=actual_volume_ul,
                loss_ul=loss_ul,
                remove_volume_ul=remove_volume_ul,
                actual_remove_volume_ul=actual_remove_volume_ul,
                add_dye_nmol=add_dye_nmol,
                exchange_volumes=exchange_volumes,
                aspirate_height_mm=aspirate_height_mm,
                label=label,
                params=params,
                _after_receipt_hook=_after_receipt_hook,
            ),
            post_refs_fn=lambda rec: (rec.source, rec.target),
            inflow_fn=lambda rec: (
                (float(rec.actual_volume_ul), float(add_dye_nmol))
                if rec.source == rec.target
                else (0.0, 0.0)
            ),
        )

    def transfer_plate_batch(
        self,
        device_id: str,
        transfers: Sequence[Any],
        *,
        liquid_class: str = "water",
        knobs: Mapping[str, Any] | None = None,
        machine: Mapping[str, Any] | None = None,
        tip_policy: str = "new",
        drop_final_tip: bool = True,
        duration_s: float = 0.0,
        aspirate_column: bool = False,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
        _after_step_hook: Callable[[int, dict[str, Any]], object] | None = None,
    ) -> BatchTransferReceipt:
        """Atomically execute a batch of true-physics transfers via ``liquid_model.transfer``."""
        batch_refs: list[tuple[str, str]] = []
        if isinstance(transfers, Sequence) and not isinstance(transfers, (str, bytes)):
            for item in transfers:
                if isinstance(item, Mapping):
                    s_cid = item.get("src_carrier_id", item.get("source_carrier"))
                    s_w = item.get("src_well", item.get("source_well"))
                    d_cid = item.get("dst_carrier_id", item.get("target_carrier"))
                    d_w = item.get("dst_well", item.get("target_well"))
                    if isinstance(s_cid, str) and isinstance(s_w, str):
                        batch_refs.append((s_cid, s_w))
                    if isinstance(d_cid, str) and isinstance(d_w, str):
                        batch_refs.append((d_cid, d_w))
                elif isinstance(item, (tuple, list)) and len(item) == 5:
                    if isinstance(item[0], str) and isinstance(item[1], str):
                        batch_refs.append((item[0], item[1]))
                    if isinstance(item[2], str) and isinstance(item[3], str):
                        batch_refs.append((item[2], item[3]))
        return self._run_liquid_tx_with_accounting(
            pre_refs=tuple(batch_refs),
            run_tx=lambda: execute_transfer_plate_batch(
                self,
                device_id,
                transfers,
                liquid_class=liquid_class,
                knobs=knobs,
                machine=machine,
                tip_policy=tip_policy,
                drop_final_tip=drop_final_tip,
                duration_s=duration_s,
                aspirate_column=aspirate_column,
                label=label,
                params=params,
                _after_step_hook=_after_step_hook,
            ),
            post_refs_fn=lambda rec: [
                ref
                for pair in rec.pairs
                for ref in (tuple(pair["source"]), tuple(pair["target"]))
            ],
            inflow_fn=lambda _rec: (0.0, 0.0),
        )

    def exchange_well_liquid(
        self,
        carrier_id: str,
        well: str,
        remove_volume_ul: float,
        add_volume_ul: float,
        *,
        add_dye_nmol: float = 0.0,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        actual_remove_volume_ul: float | None = None,
        actual_add_volume_ul: float | None = None,
        loss_ul: float = 0.0,
        exchange_volumes: tuple[float, float] | None = None,
        aspirate_height_mm: float | None = None,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
        _after_receipt_hook: Callable[[dict[str, Any]], object] | None = None,
    ) -> TransactionReceipt:
        """Atomically remove old liquid and refill the same well while declaring ``(retained_ul, added_ul)``."""
        return self._run_liquid_tx_with_accounting(
            pre_refs=((carrier_id, well),),
            run_tx=lambda: execute_transfer_liquid(
                self,
                carrier_id,
                well,
                carrier_id,
                well,
                add_volume_ul,
                instrument=instrument,
                duration_s=duration_s,
                actual_volume_ul=actual_add_volume_ul,
                loss_ul=loss_ul,
                remove_volume_ul=remove_volume_ul,
                actual_remove_volume_ul=actual_remove_volume_ul,
                add_dye_nmol=add_dye_nmol,
                exchange_volumes=exchange_volumes,
                aspirate_height_mm=aspirate_height_mm,
                label=label,
                params=params,
                _after_receipt_hook=_after_receipt_hook,
            ),
            post_refs_fn=lambda rec: (rec.target,),
            inflow_fn=lambda rec: (float(rec.actual_volume_ul), float(add_dye_nmol)),
        )

    def aliquot(
        self,
        src_carrier_id: str,
        src_well: str,
        volume_ul: float,
        target_format: str | CarrierFormat,
        target_slot: SlotKey | str,
        target_slot_id: str | None = None,
        *,
        target_id: str | None = None,
        target_well: str | None = None,
        label: str = "",
        seal: str | None = None,
        well_capacity_ul: float | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
        lot_id: str | None = None,
        consumable_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        consumable_drifts: Mapping[str, tuple[str, str]] | None = None,
        consumable_overrides: Mapping[str, Any] | None = None,
        consumable_faults: Mapping[str, Any] | None = None,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        actual_volume_ul: float | None = None,
        loss_ul: float = 0.0,
        aspirate_height_mm: float | None = None,
        params: Mapping[str, Any] | None = None,
        _after_receipt_hook: Callable[[dict[str, Any]], object] | None = None,
    ) -> TransactionReceipt:
        """Create and seat a new target Carrier and atomically aliquot inert liquid into it."""
        target_key = _resolve_slot_arg(target_slot, target_slot_id)
        return self._run_liquid_tx_with_accounting(
            pre_refs=((src_carrier_id, src_well),),
            run_tx=lambda: execute_aliquot(
                self,
                src_carrier_id,
                src_well,
                volume_ul,
                target_format,
                target_key,
                target_id=target_id,
                target_well=target_well,
                label=label,
                seal=seal,
                well_capacity_ul=well_capacity_ul,
                public_meta=public_meta,
                hidden_meta=hidden_meta,
                lot_id=lot_id,
                consumable_specs=consumable_specs,
                consumable_drifts=consumable_drifts,
                consumable_overrides=consumable_overrides,
                consumable_faults=consumable_faults,
                instrument=instrument,
                duration_s=duration_s,
                actual_volume_ul=actual_volume_ul,
                loss_ul=loss_ul,
                aspirate_height_mm=aspirate_height_mm,
                params=params,
                _after_receipt_hook=_after_receipt_hook,
            ),
            post_refs_fn=lambda rec: (rec.source, rec.target),
            inflow_fn=lambda _rec: (0.0, 0.0),
        )

    def public_error_receipt(
        self,
        exc: BaseException,
        *,
        op: str,
        status: str = "rejected",
        device_id: str | None = None,
        job_id: str | None = None,
        carrier_id: str | None = None,
        slot: SlotKey | None = None,
        set_volume_ul: float | None = None,
        aspirate_height_mm: float | None = None,
    ) -> dict[str, Any]:
        """Convert a device or world exception into a declared JSON-plain public error receipt."""
        return public_error_receipt(
            exc,
            op=op,
            time_s=self.time_s,
            time_us=self.time_us,
            status=status,
            device_id=device_id,
            job_id=job_id,
            carrier_id=carrier_id,
            slot=slot,
            set_volume_ul=set_volume_ul,
            aspirate_height_mm=aspirate_height_mm,
        )

    def execute_public(
        self,
        op: str,
        fn: Callable[..., Any],
        *args: Any,
        device_id: str | None = None,
        job_id: str | None = None,
        carrier_id: str | None = None,
        slot: SlotKey | None = None,
        set_volume_ul: float | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Run a world operation and convert ``DeviceFault``/declared errors into S2-safe public receipts."""
        _check_nonempty_str(op, name="op")
        if not callable(fn):
            raise TypeError("fn must be callable")
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            return self.public_error_receipt(
                exc,
                op=op,
                status="rejected",
                device_id=device_id,
                job_id=job_id,
                carrier_id=carrier_id,
                slot=slot,
                set_volume_ul=set_volume_ul,
            )
        if isinstance(result, TransactionReceipt):
            return result.inspect()
        if isinstance(result, DualView):
            return _copy_plain_public_value(result.inspect(), path=f"{op}.result")
        if isinstance(result, TransferReceipt):
            return {
                "status": result.status,
                "ok": result.status == "completed",
                "op": op,
                "time_s": self.time_s,
                "time_us": self.time_us,
                "transfer_id": result.transfer_id,
                "carrier_id": result.carrier_id,
                "source_slot": list(result.source_slot),
                "target_slot": list(result.target_slot),
                "confirmed_slot": list(result.confirmed_slot) if result.confirmed_slot is not None else None,
            }
        if isinstance(result, CarrierRecord):
            return {
                "status": "completed",
                "ok": True,
                "op": op,
                "time_s": self.time_s,
                "time_us": self.time_us,
                "carrier_id": result.carrier_id,
                "state": result.state,
                "confirmed_slot": list(result.slot) if result.slot is not None else None,
            }
        if isinstance(result, SlotStatus):
            return {
                "status": "completed",
                "ok": True,
                "op": op,
                "time_s": self.time_s,
                "time_us": self.time_us,
                "slot": list(result.slot),
                "available": result.available,
                "occupant": result.occupant,
                "blocked": result.blocked,
                "block_reason": result.block_reason,
            }
        return {
            "status": "completed",
            "ok": True,
            "op": op,
            "time_s": self.time_s,
            "time_us": self.time_us,
            "result": _copy_plain_public_value(result, path=f"{op}.result"),
        }

    def query_lineage(
        self,
        *,
        sample_id: str | None = None,
        location: tuple[str, str] | tuple[str, str, str] | None = None,
    ) -> dict[str, Any]:
        """Host-side read-only lineage query on the world's single ``LineageLog``."""
        if self._lineage is None:
            raise lin.UnregisteredSessionError("LabWorld does not have an active LineageLog")
        resolved_loc = None
        if location is not None:
            if not isinstance(location, tuple) or len(location) not in (2, 3):
                raise ValueError("location must be (carrier_id, well_name) or (owner, carrier_id, well_name)")
            if len(location) == 2:
                resolved_loc = (self._lineage.namespace, str(location[0]), str(location[1]))
            else:
                resolved_loc = location
        return lin.query_lineage([self._lineage], sample_id=sample_id, location=resolved_loc)

    # ------------------------------------------------------------------ passive slot management

    def register_slot(self, slot: SlotKey, *, exist_ok: bool = False) -> SlotKey:
        key = normalize_slot(slot)
        if key[0] in self._device_records:
            raise SlotError(
                "CommandRejected",
                f"Device {key[0]!r} owns its slot namespace; cannot register loose slot {_format_slot(key)}",
                "declare device slots when calling register_device",
            )
        return self._slot_index.register_slot(key, exist_ok=exist_ok)

    def register_slots(self, slots: Iterable[SlotKey], *, exist_ok: bool = False) -> tuple[SlotKey, ...]:
        normalized = tuple(normalize_slot(item) for item in slots)
        for key in normalized:
            if key[0] in self._device_records:
                raise SlotError(
                    "CommandRejected",
                    f"Device {key[0]!r} owns its slot namespace; cannot register loose slot {_format_slot(key)}",
                    "declare device slots when calling register_device",
                )
        return self._slot_index.register_slots(normalized, exist_ok=exist_ok)

    def unregister_slot(self, slot: SlotKey) -> None:
        key = normalize_slot(slot)
        if key[0] in self._device_records:
            raise SlotError(
                "CommandRejected",
                f"Slot {_format_slot(key)} belongs to registered device {key[0]!r}",
                "call unregister_device to remove a registered device and its slots",
            )
        self._slot_index.unregister_slot(key)
        self._slot_conditions.pop(key, None)

    # ------------------------------------------------------------------ device management

    def register_device(
        self,
        device_id: str,
        device: Any,
        *,
        slots: Iterable[str | SlotCapability] | None = None,
        guard: CarrierSlotGuard | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        theta_overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
    ) -> tuple[SlotKey, ...]:
        """Register a DualView device and atomically register its slots and optional instrument theta."""
        dev_id = _check_nonempty_str(device_id, name="device_id")
        if dev_id in self._device_records:
            raise SlotError(
                "CommandRejected",
                f"Device {dev_id!r} is already registered",
                "use a unique device_id",
            )
        if self._slot_index.device_slots(dev_id):
            raise SlotError(
                "CommandRejected",
                f"Slots already exist under host namespace {dev_id!r}",
                "register the device before referencing its slots or use a distinct device_id",
            )
        if not isinstance(device, DualView):
            raise TypeError(f"device {dev_id!r} must satisfy station_protocol.DualView (inspect() and truth())")
        if guard is not None and not isinstance(guard, CarrierSlotGuard):
            raise TypeError("guard must satisfy CarrierSlotGuard (check_load and check_unload)")
        cond_provider = _coerce_device_conditions(device, conditions)

        resolved_theta_specs = theta_specs
        resolved_theta_drifts = theta_drifts
        if resolved_theta_specs is None:
            attr_specs = getattr(device, "THETA_SPECS", None)
            if attr_specs is not None:
                resolved_theta_specs = attr_specs
                if resolved_theta_drifts is None:
                    resolved_theta_drifts = getattr(device, "THETA_DRIFTS", None)
        if resolved_theta_specs is None and (
            resolved_theta_drifts is not None or theta_overrides is not None or faults is not None
        ):
            raise ValueError(
                f"device {dev_id!r} theta_drifts/theta_overrides/faults require theta_specs or device.THETA_SPECS"
            )
        prepared_theta = (
            self._theta.prepare_instrument(
                dev_id,
                resolved_theta_specs,
                drifts=resolved_theta_drifts,
                overrides=theta_overrides,
                faults=faults,
            )
            if resolved_theta_specs is not None
            else None
        )

        # Validate device public view up front (rejects non-mapping, non-plain, or invalid station state).
        pub = self._validated_device_public_view(dev_id, device)
        _check_station_public_state(dev_id, pub)

        is_host = isinstance(device, CarrierHost)
        is_guard = isinstance(device, CarrierSlotGuard)
        capabilities = self._resolve_device_capabilities(dev_id, device, is_host=is_host, explicit_slots=slots)

        if is_host:
            preloaded: list[str] = []
            raw_positions = getattr(device, "positions", None)
            pub_positions = pub.get("positions") if isinstance(pub.get("positions"), Mapping) else None
            for cap in capabilities:
                val = None
                if isinstance(raw_positions, Mapping) and cap.slot_id in raw_positions:
                    val = raw_positions[cap.slot_id]
                elif pub_positions is not None and cap.slot_id in pub_positions:
                    val = pub_positions[cap.slot_id]
                if val is not None:
                    preloaded.append(cap.slot_id)
            if preloaded:
                raise SlotError(
                    "PositionOccupied",
                    f"Device {dev_id!r} already holds pre-loaded carriers at {preloaded}",
                    "register an empty device first, then register carriers through LabWorld.register_carrier",
                )

        slot_keys = tuple((dev_id, cap.slot_id) for cap in capabilities)
        if slot_keys:
            self._slot_index.register_slots(slot_keys)
        rec = _DeviceRecord(
            device_id=dev_id,
            device=device,
            capabilities=MappingProxyType({cap.slot_id: cap for cap in capabilities}),
            slot_keys=slot_keys,
            is_carrier_host=is_host,
            is_slot_guard=is_guard,
            extra_guard=guard,
        )
        self._devices[dev_id] = device
        self._device_records[dev_id] = rec
        if cond_provider is not None:
            self._device_conditions[dev_id] = cond_provider
        if prepared_theta is not None:
            self._theta.commit_instrument(prepared_theta)
        return slot_keys

    def unregister_device(self, device_id: str) -> Any:
        """Atomically unregister a device once all of its slots are free and no active jobs remain."""
        dev_id = _check_nonempty_str(device_id, name="device_id")
        rec = self._device_records.get(dev_id)
        if rec is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown device {dev_id!r}",
                "register the device before unregistering it",
            )
        if any(job.device_id == dev_id for job in self._scheduler.active_jobs()):
            raise SlotError(
                "DeviceBusy",
                f"Device {dev_id!r} still has active scheduled jobs",
                "complete or cancel active jobs before unregistering the device",
            )
        # Pre-check all slots so partial slot removal can never occur.
        for key in rec.slot_keys:
            status = self._slot_index.slot_status(key)
            if status.occupant is not None:
                raise SlotError(
                    "PositionOccupied",
                    f"Device {dev_id!r} slot {key[1]!r} still holds carrier {status.occupant}",
                    "move or unregister all carriers on the device before unregistering it",
                )
            if status.blocked:
                raise SlotError(
                    "PositionOccupied",
                    f"Device {dev_id!r} slot {key[1]!r} is blocked by an unresolved host occupancy or recovery fault",
                    "clear and confirm the blocked slot empty before unregistering the device",
                )
            if not status.available:
                raise SlotError(
                    "DeviceBusy",
                    f"Device {dev_id!r} slot {key[1]!r} is locked and cannot be removed",
                    "complete, cancel, or confirm active transfers before unregistering the device",
                )
            if rec.is_carrier_host:
                obs, occ = self._observed_host_slot_occupant(rec, key[1])
                if obs and occ is not None:
                    occ_desc = f"carrier {occ}" if occ in self._carriers else "an unresolved occupant"
                    raise SlotError(
                        "PositionOccupied",
                        f"Device {dev_id!r} slot {key[1]!r} physically reports {occ_desc}",
                        "clear the host slot before unregistering the device",
                    )
        for key in rec.slot_keys:
            self._slot_index.unregister_slot(key)
            self._slot_conditions.pop(key, None)
        self._device_conditions.pop(dev_id, None)
        self._theta.unregister_instrument(dev_id)
        del self._device_records[dev_id]
        return self._devices.pop(dev_id)

    def has_device(self, device_id: str) -> bool:
        try:
            dev_id = _check_nonempty_str(device_id, name="device_id")
        except ValueError:
            return False
        return dev_id in self._device_records

    def device_ids(self) -> tuple[str, ...]:
        return tuple(self._devices)

    def get_device(self, device_id: str) -> Any:
        dev_id = _check_nonempty_str(device_id, name="device_id")
        if dev_id not in self._devices:
            raise SlotError(
                "CommandRejected",
                f"Unknown device {dev_id!r}",
                "register the device before referencing it",
            )
        return self._devices[dev_id]

    def device_slots(self, device_id: str) -> tuple[SlotKey, ...]:
        return self._slot_index.device_slots(device_id)

    def slot_capability(self, slot: SlotKey | str, slot_id: str | None = None) -> SlotCapability | None:
        key = _resolve_slot_arg(slot, slot_id)
        if not self._slot_index.has_slot(key):
            raise SlotError(
                "CommandRejected",
                f"Unknown slot {_format_slot(key)}",
                "register the slot before referencing it",
            )
        rec = self._device_records.get(key[0])
        return rec.capabilities.get(key[1]) if rec is not None else None

    # ------------------------------------------------------------------ carrier management

    def register_carrier(
        self,
        carrier: Carrier,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        lot_id: str | None = None,
        consumable_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        consumable_drifts: Mapping[str, tuple[str, str]] | None = None,
        consumable_overrides: Mapping[str, Any] | None = None,
        consumable_faults: Mapping[str, Any] | None = None,
    ) -> CarrierRecord:
        """Register a Carrier into a free slot while enforcing uniqueness, identity, lot ownership, and device guards."""
        if not isinstance(carrier, Carrier):
            raise TypeError("carrier must be a labware.Carrier instance")
        key = _resolve_slot_arg(slot, slot_id)
        descriptor = CarrierDescriptor.from_carrier(carrier)
        prepared_lot = self._theta.prepare_carrier_lot_binding(
            carrier.id,
            carrier._hidden_meta,
            lot_id=lot_id,
            consumable_specs=consumable_specs,
            consumable_drifts=consumable_drifts,
            consumable_overrides=consumable_overrides,
            consumable_faults=consumable_faults,
        )

        def _guard(_cid: str, target_key: SlotKey) -> None:
            if any(existing is carrier.plate for existing in self._plate_refs.values()):
                raise SlotError(
                    "CommandRejected",
                    f"Plate object for carrier {carrier.id!r} is already owned by another registered carrier",
                    "each registered carrier must own a distinct Plate instance",
                )
            if self._lineage is not None:
                for well_name, well in carrier.plate.wells.items():
                    sid = getattr(well, "sample_id", "")
                    if sid and not self._lineage.owns(sid):
                        raise SlotError(
                            "CommandRejected",
                            f"Carrier {carrier.id!r} well {well_name!r} carries a foreign sample_id outside this world's LineageLog",
                            "register untagged carriers or samples belonging to this world's single LineageLog",
                        )
            if target_key[0] in self._device_records:
                self._run_device_load_guard(target_key[0], target_key[1], descriptor)

        record = self._slot_index.register_carrier(carrier.id, key, guard=_guard)

        dev_rec = self._device_records.get(key[0])
        if dev_rec is not None and dev_rec.is_carrier_host:
            public_err: DeviceFault | None = None
            try:
                dev_rec.device.place(key[1], descriptor)
            except Exception as exc:
                obs, occ = self._observed_host_slot_occupant(dev_rec, key[1])
                if obs and occ is None:
                    self._slot_index.unregister_carrier(carrier.id)
                    public_err = _sanitize_public_device_error(
                        exc, op="register_carrier", carrier_id=carrier.id, slot=key
                    )
                elif obs and occ == carrier.id:
                    rollback_failure: str | None = None
                    try:
                        dev_rec.device.remove(key[1])
                    except Exception as rb_exc:
                        rollback_failure = type(rb_exc).__name__
                    obs_after, occ_after = self._observed_host_slot_occupant(dev_rec, key[1])
                    unknown_occupant = (
                        obs_after
                        and occ_after is not None
                        and occ_after != carrier.id
                        and occ_after not in self._carriers
                    )
                    if unknown_occupant:
                        reason = f"register_rollback_unknown_occupant:{type(exc).__name__}"
                        if rollback_failure is not None:
                            reason += f":{rollback_failure}"
                        self._slot_index.unregister_carrier(carrier.id)
                        self._slot_index.block_slot(key, reason=reason)
                        public_err = _sanitize_public_device_error(
                            exc, op="register_carrier", carrier_id=carrier.id, slot=key
                        )
                    elif rollback_failure is None and obs_after and occ_after is None:
                        self._slot_index.unregister_carrier(carrier.id)
                        public_err = _sanitize_public_device_error(
                            exc, op="register_carrier", carrier_id=carrier.id, slot=key
                        )
                    else:
                        reason = f"register_rollback_unconfirmed:{type(exc).__name__}"
                        if rollback_failure is not None:
                            reason = f"register_rollback_failed:{type(exc).__name__}:{rollback_failure}"
                        self._mark_single_slot_uncertain(
                            carrier, key, reason=reason
                        )
                        public_err = _sanitize_public_device_error(
                            exc,
                            op="register_carrier",
                            carrier_id=carrier.id,
                            slot=key,
                            uncertain_slots=(key,),
                        )
                elif obs and occ is not None and occ != carrier.id and occ not in self._carriers:
                    self._slot_index.unregister_carrier(carrier.id)
                    self._slot_index.block_slot(
                        key,
                        reason=f"register_host_unknown_occupant:{type(exc).__name__}",
                    )
                    public_err = _sanitize_public_device_error(
                        exc, op="register_carrier", carrier_id=carrier.id, slot=key
                    )
                else:
                    self._mark_single_slot_uncertain(
                        carrier,
                        key,
                        reason=f"register_host_state_unconfirmed:{type(exc).__name__}",
                    )
                    public_err = _sanitize_public_device_error(
                        exc,
                        op="register_carrier",
                        carrier_id=carrier.id,
                        slot=key,
                        uncertain_slots=(key,),
                    )
            if public_err is not None:
                raise public_err

        self._carriers[carrier.id] = carrier
        self._plate_refs[carrier.id] = carrier.plate
        if carrier.id in self._carrier_exit_inventory:
            if carrier.id in self._carrier_initial_inventory:
                _merge_inventory_into(self._retired_initial_inventory, self._carrier_initial_inventory.pop(carrier.id))
            _merge_inventory_into(self._retired_exit_inventory, self._carrier_exit_inventory.pop(carrier.id))
        self._carrier_initial_inventory[carrier.id] = _snapshot_wells_inventory(carrier.plate.wells)
        carrier._set_location(record.projected_location)
        self._theta.commit_carrier_lot_binding(carrier, prepared_lot)
        self._clock.track(carrier.plate, self._conditions_provider_for_slot(key))
        return record

    def unregister_carrier(self, carrier_id: str) -> CarrierRecord:
        """Remove a seated carrier from the world after passing device unload guards."""
        existing = self._slot_index.carrier_record(carrier_id)
        carrier = self._carriers[existing.carrier_id]
        descriptor = CarrierDescriptor.from_carrier(carrier)

        def _guard(rec: CarrierRecord) -> None:
            assert rec.slot is not None
            if rec.slot[0] in self._device_records:
                self._run_device_unload_guard(rec.slot[0], rec.slot[1], descriptor)

        removed = self._slot_index.unregister_carrier(existing.carrier_id, guard=_guard)
        assert removed.slot is not None
        dev_rec = self._device_records.get(removed.slot[0])
        if dev_rec is not None and dev_rec.is_carrier_host:
            public_err: DeviceFault | None = None
            try:
                dev_rec.device.remove(removed.slot[1])
            except Exception as exc:
                obs, occ = self._observed_host_slot_occupant(dev_rec, removed.slot[1])
                if obs and occ == carrier.id:
                    self._slot_index.register_carrier(removed.carrier_id, removed.slot)
                    public_err = _sanitize_public_device_error(
                        exc, op="unregister_carrier", carrier_id=carrier.id, slot=removed.slot
                    )
                elif obs and occ is None:
                    try:
                        dev_rec.device.place(removed.slot[1], descriptor)
                    except Exception as rb_exc:
                        obs_rb, occ_rb = self._observed_host_slot_occupant(dev_rec, removed.slot[1])
                        if (
                            obs_rb
                            and occ_rb is not None
                            and occ_rb != carrier.id
                            and occ_rb not in self._carriers
                        ):
                            reason = f"unregister_rollback_unknown_occupant:{type(exc).__name__}:{type(rb_exc).__name__}"
                            rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                            self._slot_index.block_slot(removed.slot, reason=reason)
                            carrier._set_location(rec.projected_location)
                            public_err = _sanitize_public_device_error(
                                exc, op="unregister_carrier", carrier_id=carrier.id, slot=removed.slot
                            )
                        else:
                            self._mark_single_slot_uncertain(
                                carrier,
                                removed.slot,
                                reason=f"unregister_rollback_failed:{type(exc).__name__}:{type(rb_exc).__name__}",
                            )
                            public_err = _sanitize_public_device_error(
                                exc,
                                op="unregister_carrier",
                                carrier_id=carrier.id,
                                slot=removed.slot,
                                uncertain_slots=(removed.slot,),
                            )
                    else:
                        obs_after, occ_after = self._observed_host_slot_occupant(dev_rec, removed.slot[1])
                        if obs_after and occ_after == carrier.id:
                            self._slot_index.register_carrier(removed.carrier_id, removed.slot)
                            public_err = _sanitize_public_device_error(
                                exc, op="unregister_carrier", carrier_id=carrier.id, slot=removed.slot
                            )
                        elif (
                            obs_after
                            and occ_after is not None
                            and occ_after != carrier.id
                            and occ_after not in self._carriers
                        ):
                            reason = f"unregister_rollback_unknown_occupant:{type(exc).__name__}"
                            rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                            self._slot_index.block_slot(removed.slot, reason=reason)
                            carrier._set_location(rec.projected_location)
                            public_err = _sanitize_public_device_error(
                                exc, op="unregister_carrier", carrier_id=carrier.id, slot=removed.slot
                            )
                        else:
                            self._mark_single_slot_uncertain(
                                carrier,
                                removed.slot,
                                reason=f"unregister_rollback_unconfirmed:{type(exc).__name__}",
                            )
                            public_err = _sanitize_public_device_error(
                                exc,
                                op="unregister_carrier",
                                carrier_id=carrier.id,
                                slot=removed.slot,
                                uncertain_slots=(removed.slot,),
                            )
                elif obs and occ is not None and occ != carrier.id and occ not in self._carriers:
                    reason = f"unregister_host_unknown_occupant:{type(exc).__name__}"
                    rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                    self._slot_index.block_slot(removed.slot, reason=reason)
                    carrier._set_location(rec.projected_location)
                    public_err = _sanitize_public_device_error(
                        exc, op="unregister_carrier", carrier_id=carrier.id, slot=removed.slot
                    )
                else:
                    self._mark_single_slot_uncertain(
                        carrier,
                        removed.slot,
                        reason=f"unregister_host_state_unconfirmed:{type(exc).__name__}",
                    )
                    public_err = _sanitize_public_device_error(
                        exc,
                        op="unregister_carrier",
                        carrier_id=carrier.id,
                        slot=removed.slot,
                        uncertain_slots=(removed.slot,),
                    )
            if public_err is not None:
                raise public_err

        if self._clock.tracked() and carrier.plate.id in self._clock.tracked():
            settled_exit_wells = self._clock.view(carrier.plate)
            pending_exit_evap = sum(
                max(0.0, float(raw_w.volume_ul) - float(settled_exit_wells[wn].volume_ul))
                for wn, raw_w in carrier.plate.wells.items()
                if wn in settled_exit_wells
            )
        else:
            settled_exit_wells = carrier.plate.wells
            pending_exit_evap = 0.0
        self._carrier_exit_inventory[removed.carrier_id] = _snapshot_wells_inventory(settled_exit_wells)
        plate_clock_ledger = self._clock.ledger().get("plates", {}).get(carrier.plate.id, {})
        self._exited_clock_evaporated_ul += pending_exit_evap + sum(
            float(v) for v in plate_clock_ledger.get("evaporated_ul", {}).values()
        )
        del self._carriers[removed.carrier_id]
        del self._plate_refs[removed.carrier_id]
        self._theta.unbind_carrier(carrier)
        self._clock.untrack(carrier.plate)
        if self._lineage is not None:
            for well_name in carrier.format_spec.well_names:
                self._lineage.clear(removed.carrier_id, well_name)
        carrier._set_location(UNREGISTERED_LOCATION)
        return removed

    def has_carrier(self, carrier_id: str) -> bool:
        return self._slot_index.has_carrier(carrier_id)

    def carrier_ids(self) -> tuple[str, ...]:
        return self._slot_index.carrier_ids()

    def get_carrier(self, carrier_id: str) -> Carrier:
        rec = self._slot_index.carrier_record(carrier_id)
        return self._carriers[rec.carrier_id]

    def carrier_record(self, carrier_id: str) -> CarrierRecord:
        return self._slot_index.carrier_record(carrier_id)

    def carrier_location(self, carrier_id: str) -> tuple[str, str | None]:
        return self._slot_index.carrier_location(carrier_id)

    def carrier_at(self, slot: SlotKey | str, slot_id: str | None = None) -> Carrier | None:
        key = _resolve_slot_arg(slot, slot_id)
        cid = self._slot_index.occupant(key)
        return self._carriers[cid] if cid is not None else None

    # ------------------------------------------------------------------ synchronous moves

    def check_move_carrier(
        self,
        carrier_id: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferPlan:
        """Read-only validation of a synchronous move, including slot index and device guards."""
        target_key = _resolve_slot_arg(target, target_slot)
        plan = self._slot_index.check_reserve_transfer(
            carrier_id,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )
        descriptor = CarrierDescriptor.from_carrier(self._carriers[plan.carrier_id])
        self._run_move_guards(plan, descriptor)
        return plan

    def move_carrier(
        self,
        carrier_id: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Synchronously and atomically move a carrier to a free slot while enforcing device guards.

        Refusals by slot occupancy checks or device interlock guards leave zero side effects.
        """
        target_key = _resolve_slot_arg(target, target_slot)
        plan = self._slot_index.check_reserve_transfer(
            carrier_id,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )
        carrier = self._carriers[plan.carrier_id]
        descriptor = CarrierDescriptor.from_carrier(carrier)

        transfer = self._slot_index.reserve_transfer(
            plan.carrier_id,
            plan.target_slot,
            transfer_id=transfer_id,
            expected_source=expected_source,
            guard=lambda active_plan: self._run_move_guards(active_plan, descriptor),
        )

        src_rec = self._device_records.get(transfer.source_slot[0])
        dst_rec = self._device_records.get(transfer.target_slot[0])
        removed_from_src = False

        if src_rec is not None and src_rec.is_carrier_host:
            src_err: DeviceFault | None = None
            try:
                src_rec.device.remove(transfer.source_slot[1])
            except Exception as exc:
                src_obs, src_occ = self._observed_host_slot_occupant(src_rec, transfer.source_slot[1])
                if src_obs and src_occ == carrier.id:
                    self._slot_index.cancel_transfer(
                        transfer.transfer_id,
                        reason=f"source_remove_failed:{type(exc).__name__}",
                    )
                    carrier._set_location(self._slot_index.carrier_location(carrier.id))
                    src_err = _sanitize_public_device_error(
                        exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                    )
                elif src_obs and src_occ is None:
                    try:
                        src_rec.device.place(transfer.source_slot[1], descriptor)
                    except Exception as rb_exc:
                        src_obs_rb, src_occ_rb = self._observed_host_slot_occupant(src_rec, transfer.source_slot[1])
                        if (
                            src_obs_rb
                            and src_occ_rb is not None
                            and src_occ_rb != carrier.id
                            and src_occ_rb not in self._carriers
                        ):
                            reason = f"source_rollback_unknown_occupant:{type(exc).__name__}:{type(rb_exc).__name__}"
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=(transfer.source_slot,),
                                reason=reason,
                            )
                            rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                            self._slot_index.block_slot(transfer.source_slot, reason=reason)
                            carrier._set_location(rec.projected_location)
                            src_err = _sanitize_public_device_error(
                                exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                            )
                        else:
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=(transfer.source_slot,),
                                reason=f"source_rollback_failed:{type(exc).__name__}:{type(rb_exc).__name__}",
                            )
                            carrier._set_location(self._slot_index.carrier_location(carrier.id))
                            src_err = _sanitize_public_device_error(
                                exc,
                                op="move_carrier",
                                carrier_id=carrier.id,
                                slot=transfer.source_slot,
                                uncertain_slots=(transfer.source_slot,),
                            )
                    else:
                        src_obs2, src_occ2 = self._observed_host_slot_occupant(src_rec, transfer.source_slot[1])
                        if src_obs2 and src_occ2 == carrier.id:
                            self._slot_index.cancel_transfer(
                                transfer.transfer_id,
                                reason=f"source_remove_rolled_back:{type(exc).__name__}",
                            )
                            carrier._set_location(self._slot_index.carrier_location(carrier.id))
                            src_err = _sanitize_public_device_error(
                                exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                            )
                        elif (
                            src_obs2
                            and src_occ2 is not None
                            and src_occ2 != carrier.id
                            and src_occ2 not in self._carriers
                        ):
                            reason = f"source_rollback_unknown_occupant:{type(exc).__name__}"
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=(transfer.source_slot,),
                                reason=reason,
                            )
                            rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                            self._slot_index.block_slot(transfer.source_slot, reason=reason)
                            carrier._set_location(rec.projected_location)
                            src_err = _sanitize_public_device_error(
                                exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                            )
                        else:
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=(transfer.source_slot,),
                                reason=f"source_state_unconfirmed:{type(exc).__name__}",
                            )
                            carrier._set_location(self._slot_index.carrier_location(carrier.id))
                            src_err = _sanitize_public_device_error(
                                exc,
                                op="move_carrier",
                                carrier_id=carrier.id,
                                slot=transfer.source_slot,
                                uncertain_slots=(transfer.source_slot,),
                            )
                elif src_obs and src_occ is not None and src_occ != carrier.id and src_occ not in self._carriers:
                    reason = f"source_host_unknown_occupant:{type(exc).__name__}"
                    self._slot_index.mark_uncertain(
                        transfer.transfer_id,
                        candidate_slots=(transfer.source_slot,),
                        reason=reason,
                    )
                    rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=reason)
                    self._slot_index.block_slot(transfer.source_slot, reason=reason)
                    carrier._set_location(rec.projected_location)
                    src_err = _sanitize_public_device_error(
                        exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                    )
                else:
                    self._slot_index.mark_uncertain(
                        transfer.transfer_id,
                        candidate_slots=(transfer.source_slot,),
                        reason=f"source_state_unconfirmed:{type(exc).__name__}",
                    )
                    carrier._set_location(self._slot_index.carrier_location(carrier.id))
                    src_err = _sanitize_public_device_error(
                        exc,
                        op="move_carrier",
                        carrier_id=carrier.id,
                        slot=transfer.source_slot,
                        uncertain_slots=(transfer.source_slot,),
                    )
            if src_err is not None:
                raise src_err
            removed_from_src = True

        if dst_rec is not None and dst_rec.is_carrier_host:
            dst_err: DeviceFault | None = None
            try:
                dst_rec.device.place(transfer.target_slot[1], descriptor)
            except Exception as exc:
                dst_obs, dst_occ = self._observed_host_slot_occupant(dst_rec, transfer.target_slot[1])
                dst_clean = False
                dst_foreign_reason: str | None = None
                if dst_obs and dst_occ is None:
                    dst_clean = True
                elif dst_obs and dst_occ == carrier.id:
                    try:
                        dst_rec.device.remove(transfer.target_slot[1])
                    except Exception as rb_exc:
                        dst_obs_rb, dst_occ_rb = self._observed_host_slot_occupant(dst_rec, transfer.target_slot[1])
                        if (
                            dst_obs_rb
                            and dst_occ_rb is not None
                            and dst_occ_rb != carrier.id
                            and dst_occ_rb not in self._carriers
                        ):
                            dst_foreign_reason = (
                                f"destination_rollback_unknown_occupant:{type(exc).__name__}:{type(rb_exc).__name__}"
                            )
                        else:
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                reason=f"destination_rollback_failed:{type(exc).__name__}:{type(rb_exc).__name__}",
                            )
                            carrier._set_location(self._slot_index.carrier_location(carrier.id))
                            dst_err = _sanitize_public_device_error(
                                exc,
                                op="move_carrier",
                                carrier_id=carrier.id,
                                slot=transfer.target_slot,
                                uncertain_slots=(transfer.source_slot, transfer.target_slot),
                            )
                    else:
                        dst_obs2, dst_occ2 = self._observed_host_slot_occupant(dst_rec, transfer.target_slot[1])
                        if dst_obs2 and dst_occ2 is None:
                            dst_clean = True
                        elif (
                            dst_obs2
                            and dst_occ2 is not None
                            and dst_occ2 != carrier.id
                            and dst_occ2 not in self._carriers
                        ):
                            dst_foreign_reason = f"destination_rollback_unknown_occupant:{type(exc).__name__}"
                elif dst_obs and dst_occ is not None and dst_occ != carrier.id and dst_occ not in self._carriers:
                    dst_foreign_reason = f"destination_host_unknown_occupant:{type(exc).__name__}"

                if dst_err is None and not dst_clean and dst_foreign_reason is None:
                    self._slot_index.mark_uncertain(
                        transfer.transfer_id,
                        reason=f"destination_state_unconfirmed:{type(exc).__name__}",
                    )
                    carrier._set_location(self._slot_index.carrier_location(carrier.id))
                    dst_err = _sanitize_public_device_error(
                        exc,
                        op="move_carrier",
                        carrier_id=carrier.id,
                        slot=transfer.target_slot,
                        uncertain_slots=(transfer.source_slot, transfer.target_slot),
                    )

                if dst_err is None and removed_from_src and src_rec is not None:
                    src_rb_ok = False
                    src_foreign_reason: str | None = None
                    src_rb_exc: Exception | None = None
                    try:
                        src_rec.device.place(transfer.source_slot[1], descriptor)
                    except Exception as rb_exc:
                        src_rb_exc = rb_exc
                        src_obs2, src_occ2 = self._observed_host_slot_occupant(src_rec, transfer.source_slot[1])
                        if (
                            src_obs2
                            and src_occ2 is not None
                            and src_occ2 != carrier.id
                            and src_occ2 not in self._carriers
                        ):
                            src_foreign_reason = (
                                f"source_rollback_unknown_occupant:{type(exc).__name__}:{type(rb_exc).__name__}"
                            )
                    else:
                        src_obs2, src_occ2 = self._observed_host_slot_occupant(src_rec, transfer.source_slot[1])
                        if src_obs2 and src_occ2 == carrier.id:
                            src_rb_ok = True
                        elif (
                            src_obs2
                            and src_occ2 is not None
                            and src_occ2 != carrier.id
                            and src_occ2 not in self._carriers
                        ):
                            src_foreign_reason = f"source_rollback_unknown_occupant:{type(exc).__name__}"

                    if not src_rb_ok:
                        if src_foreign_reason is not None:
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=(transfer.source_slot,),
                                reason=src_foreign_reason,
                            )
                            rec = self._slot_index.set_recovery_uncertain(carrier.id, (), reason=src_foreign_reason)
                            self._slot_index.block_slot(transfer.source_slot, reason=src_foreign_reason)
                            if dst_foreign_reason is not None:
                                self._slot_index.block_slot(transfer.target_slot, reason=dst_foreign_reason)
                            carrier._set_location(rec.projected_location)
                            dst_err = _sanitize_public_device_error(
                                exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.source_slot
                            )
                        else:
                            cands = (
                                (transfer.source_slot,)
                                if dst_foreign_reason is not None
                                else (transfer.source_slot, transfer.target_slot)
                            )
                            rb_reason = (
                                f"source_rollback_failed:{type(exc).__name__}:{type(src_rb_exc).__name__}"
                                if src_rb_exc is not None
                                else f"source_rollback_unconfirmed:{type(exc).__name__}"
                            )
                            self._slot_index.mark_uncertain(
                                transfer.transfer_id,
                                candidate_slots=cands,
                                reason=rb_reason,
                            )
                            if dst_foreign_reason is not None:
                                self._slot_index.block_slot(transfer.target_slot, reason=dst_foreign_reason)
                            carrier._set_location(self._slot_index.carrier_location(carrier.id))
                            dst_err = _sanitize_public_device_error(
                                exc,
                                op="move_carrier",
                                carrier_id=carrier.id,
                                slot=transfer.source_slot,
                                uncertain_slots=cands,
                            )

                if dst_err is None:
                    cancel_reason = (
                        dst_foreign_reason
                        if dst_foreign_reason is not None
                        else f"destination_place_rolled_back:{type(exc).__name__}"
                    )
                    self._slot_index.cancel_transfer(
                        transfer.transfer_id,
                        reason=cancel_reason,
                    )
                    if dst_foreign_reason is not None:
                        self._slot_index.block_slot(transfer.target_slot, reason=dst_foreign_reason)
                    carrier._set_location(self._slot_index.carrier_location(carrier.id))
                    dst_err = _sanitize_public_device_error(
                        exc, op="move_carrier", carrier_id=carrier.id, slot=transfer.target_slot
                    )
            if dst_err is not None:
                raise dst_err

        receipt = self._slot_index.complete_transfer(transfer.transfer_id)
        assert receipt.confirmed_slot is not None
        carrier._set_location(receipt.confirmed_slot)
        self._clock.migrate_plate(carrier.plate, self._conditions_provider_for_slot(receipt.confirmed_slot))
        return receipt

    def move_carrier_timed(
        self,
        carrier_id: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transport_id: str = "maglev_line",
        duration_s: float | None = None,
        transit_conditions: Conditions | None = None,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TimedTransferReceipt:
        """Move a carrier with timed transit on UnifiedLabClock while holding mutual-exclusion slot locks.

        Pre-checks slot occupancy and device guards BEFORE advancing time so any refusal
        (including ``PositionOccupied``) leaves zero clock advance and zero state pollution.
        """
        transport_name = _check_nonempty_str(transport_id, name="transport_id")
        target_key = _resolve_slot_arg(target, target_slot)
        plan = self._slot_index.check_reserve_transfer(
            carrier_id,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )
        carrier = self._carriers[plan.carrier_id]
        descriptor = CarrierDescriptor.from_carrier(carrier)

        if self._zone_topology is not None:
            resolved_dur_s, src_zone, dst_zone, resolved_cond = self._zone_topology.resolve_transit(
                plan.source_slot,
                plan.target_slot,
                transport_id=transport_name,
                duration_s=duration_s,
                transit_conditions=transit_conditions,
            )
        else:
            src_zone = None
            dst_zone = None
            resolved_cond = transit_conditions
            if duration_s is None:
                resolved_dur_s = 0.0
            else:
                if (
                    isinstance(duration_s, bool)
                    or not isinstance(duration_s, (int, float))
                    or not isfinite(duration_s)
                    or float(duration_s) < 0.0
                ):
                    raise ValueError(f"duration_s must be finite and >= 0, got {duration_s!r}")
                resolved_dur_s = float(duration_s)

        dur_us = seconds_to_us(resolved_dur_s, name="duration_s")
        if self.time_us + dur_us > MAX_TIME_US:
            raise ValueError(f"duration_s ({resolved_dur_s}) exceeds MAX_TIME_US from {self.time_s} s")

        transfer = self._slot_index.reserve_transfer(
            plan.carrier_id,
            plan.target_slot,
            transfer_id=transfer_id,
            expected_source=expected_source,
            guard=lambda active_plan: self._run_move_guards(active_plan, descriptor),
        )

        src_rec = self._device_records.get(transfer.source_slot[0])
        dst_rec = self._device_records.get(transfer.target_slot[0])
        removed_from_src = False

        if src_rec is not None and src_rec.is_carrier_host:
            try:
                src_rec.device.remove(transfer.source_slot[1])
            except Exception as exc:
                self._slot_index.cancel_transfer(
                    transfer.transfer_id,
                    reason=f"timed_source_remove_failed:{type(exc).__name__}",
                )
                carrier._set_location(self._slot_index.carrier_location(carrier.id))
                raise _sanitize_public_device_error(
                    exc, op="move_carrier_timed", carrier_id=carrier.id, slot=transfer.source_slot
                ) from None
            removed_from_src = True

        started_s = self.time_s
        transit_provider = (
            _coerce_zero_arg_conditions(resolved_cond, name="transit_conditions")
            if resolved_cond is not None
            else self._ambient_conditions
        )
        self._clock.migrate_plate(carrier.plate, transit_provider)

        settled_during: tuple[SettlementEvent, ...] = ()
        try:
            if dur_us > 0:
                adv = self.advance_by_us(dur_us)
                settled_during = adv.settled
            if dst_rec is not None and dst_rec.is_carrier_host:
                dst_rec.device.place(transfer.target_slot[1], descriptor)
        except Exception as exc:
            if removed_from_src and src_rec is not None and src_rec.is_carrier_host:
                try:
                    src_rec.device.place(transfer.source_slot[1], descriptor)
                except Exception:
                    pass
            self._slot_index.cancel_transfer(
                transfer.transfer_id,
                reason=f"timed_transit_failed:{type(exc).__name__}",
            )
            carrier._set_location(self._slot_index.carrier_location(carrier.id))
            self._clock.migrate_plate(carrier.plate, self._conditions_provider_for_slot(transfer.source_slot))
            raise _sanitize_public_device_error(
                exc, op="move_carrier_timed", carrier_id=carrier.id, slot=transfer.target_slot
            ) from None

        receipt = self._slot_index.complete_transfer(transfer.transfer_id)
        assert receipt.confirmed_slot is not None
        carrier._set_location(receipt.confirmed_slot)
        self._clock.migrate_plate(carrier.plate, self._conditions_provider_for_slot(receipt.confirmed_slot))
        arrived_s = self.time_s
        return TimedTransferReceipt(
            receipt=receipt,
            transport_id=transport_name,
            started_s=started_s,
            arrived_s=arrived_s,
            duration_s=resolved_dur_s,
            source_zone=src_zone,
            target_zone=dst_zone,
            settled_during_transit=settled_during,
        )

    def confirm_carrier_slot(
        self,
        carrier_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
    ) -> CarrierRecord:
        """Reconcile an ``uncertain`` carrier to a physically confirmed slot without creating split-brain."""
        target_key = _resolve_slot_arg(slot, slot_id)
        record, target_key = self._slot_index.check_confirm_carrier_slot(carrier_id, target_key)
        carrier = self._carriers[record.carrier_id]
        descriptor = CarrierDescriptor.from_carrier(carrier)

        # Every candidate CarrierHost slot about to be released MUST be physically verified empty.
        for held in record.candidate_slots:
            if held == target_key:
                continue
            held_rec = self._device_records.get(held[0])
            if held_rec is not None and held_rec.is_carrier_host:
                obs, occ = self._observed_host_slot_occupant(held_rec, held[1])
                if not obs:
                    raise SlotError(
                        "CommandRejected",
                        f"Host {_format_slot(held)} cannot be verified empty before releasing lock for carrier {carrier.id}",
                        f"restore observation on {_format_slot(held)} and verify it is empty before confirming {carrier.id}",
                    )
                if occ == carrier.id:
                    raise SlotError(
                        "CommandRejected",
                        f"Host {_format_slot(held)} still reports carrier {carrier.id}; "
                        f"confirm at {_format_slot(held)} or clear that slot first",
                        f"confirm {carrier.id} at {_format_slot(held)} or clear the stuck host slot",
                    )
                if occ is not None:
                    occ_desc = f"carrier {occ}" if occ in self._carriers else "another occupant"
                    raise SlotError(
                        "PositionOccupied",
                        f"Host {_format_slot(held)} still reports {occ_desc} and cannot be released while confirming carrier {carrier.id}",
                        f"clear or reconcile {_format_slot(held)} before confirming {carrier.id} at {_format_slot(target_key)}",
                    )

        tgt_rec = self._device_records.get(target_key[0])
        needs_host_place = False
        if tgt_rec is not None:
            cap = tgt_rec.capabilities.get(target_key[1])
            if cap is None:
                raise DeviceFault(
                    "PositionUnknown",
                    f"{target_key[0]} has no slot {target_key[1]!r}",
                    f"use one of {', '.join(tgt_rec.capabilities)}",
                )
            if tgt_rec.is_carrier_host:
                obs, occ = self._observed_host_slot_occupant(tgt_rec, target_key[1])
                if not obs:
                    raise SlotError(
                        "CommandRejected",
                        f"Host {_format_slot(target_key)} cannot be observed while confirming carrier {carrier.id}",
                        f"restore observation on {_format_slot(target_key)} before confirming {carrier.id}",
                    )
                if occ == carrier.id:
                    if not cap.accepts_format(carrier.format):
                        raise DeviceFault(
                            "WrongFormat",
                            f"{_format_slot(target_key)} does not accept format {carrier.format}",
                            "move or clear the incompatible carrier",
                        )
                elif occ is not None:
                    occ_desc = f"carrier {occ}" if occ in self._carriers else "another occupant"
                    raise SlotError(
                        "PositionOccupied",
                        f"Host {_format_slot(target_key)} already holds {occ_desc}",
                        "clear the host slot or choose another slot",
                    )
                else:
                    self._slot_index._run_guard(self._run_device_load_guard, target_key[0], target_key[1], descriptor)
                    needs_host_place = True

        if needs_host_place and tgt_rec is not None:
            confirm_place_err: SlotError | None = None
            try:
                tgt_rec.device.place(target_key[1], descriptor)
            except Exception as exc:
                obs, occ = self._observed_host_slot_occupant(tgt_rec, target_key[1])
                foreign_reason: str | None = None
                if obs and occ == carrier.id:
                    try:
                        tgt_rec.device.remove(target_key[1])
                    except Exception as rb_exc:
                        obs_rb, occ_rb = self._observed_host_slot_occupant(tgt_rec, target_key[1])
                        if obs_rb and occ_rb is not None and occ_rb != carrier.id and occ_rb not in self._carriers:
                            foreign_reason = (
                                f"confirm_rollback_unknown_occupant:{type(exc).__name__}:{type(rb_exc).__name__}"
                            )
                        else:
                            self._extend_uncertain_candidate_slot(
                                carrier,
                                target_key,
                                reason=f"confirm_rollback_failed:{type(exc).__name__}:{type(rb_exc).__name__}",
                            )
                    else:
                        obs_after, occ_after = self._observed_host_slot_occupant(tgt_rec, target_key[1])
                        if (
                            obs_after
                            and occ_after is not None
                            and occ_after != carrier.id
                            and occ_after not in self._carriers
                        ):
                            foreign_reason = f"confirm_rollback_unknown_occupant:{type(exc).__name__}"
                        elif not (obs_after and occ_after is None):
                            self._extend_uncertain_candidate_slot(
                                carrier,
                                target_key,
                                reason=f"confirm_rollback_unconfirmed:{type(exc).__name__}",
                            )
                elif obs and occ is not None and occ != carrier.id and occ not in self._carriers:
                    foreign_reason = f"confirm_host_unknown_occupant:{type(exc).__name__}"
                elif not obs or occ is not None:
                    self._extend_uncertain_candidate_slot(
                        carrier,
                        target_key,
                        reason=f"confirm_host_state_unconfirmed:{type(exc).__name__}",
                    )
                if foreign_reason is not None:
                    self._block_host_slot_from_uncertain_carrier(carrier, target_key, reason=foreign_reason)
                    confirm_place_err = SlotError(
                        "PositionOccupied",
                        f"Host {_format_slot(target_key)} is blocked by an unresolved occupant during confirmation",
                        f"clear {_format_slot(target_key)} and confirm it empty before reusing it",
                    )
                else:
                    confirm_place_err = SlotError(
                        "CommandRejected",
                        f"Host {_format_slot(target_key)} failed to place carrier {carrier.id} during confirmation",
                        f"verify {_format_slot(target_key)} observation before confirming {carrier.id}",
                    )
            if confirm_place_err is not None:
                raise confirm_place_err
            obs_post, occ_post = self._observed_host_slot_occupant(tgt_rec, target_key[1])
            if not (obs_post and occ_post == carrier.id):
                if obs_post and occ_post is not None and occ_post != carrier.id and occ_post not in self._carriers:
                    self._block_host_slot_from_uncertain_carrier(
                        carrier, target_key, reason="confirm_place_unknown_occupant"
                    )
                    raise SlotError(
                        "PositionOccupied",
                        f"Host {_format_slot(target_key)} is blocked by an unresolved occupant during confirmation",
                        f"clear {_format_slot(target_key)} and confirm it empty before reusing it",
                    )
                if not obs_post or occ_post is not None:
                    self._extend_uncertain_candidate_slot(
                        carrier,
                        target_key,
                        reason="confirm_place_unconfirmed",
                    )
                raise SlotError(
                    "CommandRejected",
                    f"Host {_format_slot(target_key)} did not confirm carrier {carrier.id} after placement",
                    f"verify {_format_slot(target_key)} observation before confirming {carrier.id}",
                )

        confirm_guard = (
            (lambda _rec, _slot: self._run_device_load_guard(target_key[0], target_key[1], descriptor))
            if (tgt_rec is not None and not tgt_rec.is_carrier_host)
            else None
        )
        confirmed = self._slot_index.confirm_carrier_slot(carrier.id, target_key, guard=confirm_guard)
        carrier._set_location(confirmed.projected_location)
        assert confirmed.slot is not None
        self._clock.migrate_plate(carrier.plate, self._conditions_provider_for_slot(confirmed.slot))
        return confirmed

    def clear_blocked_slot(
        self,
        slot: SlotKey | str,
        slot_id: str | None = None,
    ) -> SlotStatus:
        """Clear a persistent slot block only after host telemetry explicitly confirms the slot is empty."""
        target_key = _resolve_slot_arg(slot, slot_id)

        def _verify_host_empty(key: SlotKey) -> None:
            dev_rec = self._device_records.get(key[0])
            if dev_rec is None or not dev_rec.is_carrier_host:
                return
            obs, occ = self._observed_host_slot_occupant(dev_rec, key[1])
            if not obs:
                raise SlotError(
                    "CommandRejected",
                    f"Host {_format_slot(key)} cannot be observed empty while clearing blocked slot",
                    f"restore observation on {_format_slot(key)} and verify it is empty before clearing the block",
                )
            if occ is not None:
                occ_desc = f"carrier {occ}" if occ in self._carriers else "an unresolved occupant"
                raise SlotError(
                    "PositionOccupied",
                    f"Host {_format_slot(key)} still reports {occ_desc} and cannot clear block",
                    f"clear {_format_slot(key)} physically before confirming it empty",
                )

        return self._slot_index.clear_blocked_slot(target_key, guard=_verify_host_empty)

    # ------------------------------------------------------------------ slot queries

    def has_slot(self, slot: SlotKey | str, slot_id: str | None = None) -> bool:
        try:
            key = _resolve_slot_arg(slot, slot_id)
        except ValueError:
            return False
        return self._slot_index.has_slot(key)

    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_index.slot_keys()

    def occupant(self, slot: SlotKey | str, slot_id: str | None = None) -> str | None:
        return self._slot_index.occupant(_resolve_slot_arg(slot, slot_id))

    def slot_status(self, slot: SlotKey | str, slot_id: str | None = None) -> SlotStatus:
        return self._slot_index.slot_status(_resolve_slot_arg(slot, slot_id))

    def is_slot_available(self, slot: SlotKey | str, slot_id: str | None = None) -> bool:
        return self._slot_index.is_slot_available(_resolve_slot_arg(slot, slot_id))

    def is_slot_blocked(self, slot: SlotKey | str, slot_id: str | None = None) -> bool:
        return self._slot_index.is_slot_blocked(_resolve_slot_arg(slot, slot_id))

    def blocked_slots(self) -> dict[SlotKey, str]:
        return self._slot_index.blocked_slots()

    # ------------------------------------------------------------------ DualView & invariants

    def inspect(self) -> dict[str, Any]:
        """S2-safe public projection built exclusively from public inputs and confirmed state."""
        carriers_view: dict[str, Any] = {}
        for cid in sorted(self._carriers):
            carrier = self._carriers[cid]
            rec = self._slot_index.carrier_record(cid)
            carrier_pub = carrier.inspect()
            carrier_pub["location"] = rec.projected_location
            carrier_pub["state"] = rec.state
            carrier_pub["confirmed_slot"] = rec.slot
            carrier_pub["candidate_slots"] = rec.candidate_slots
            carriers_view[cid] = carrier_pub

        devices_view: dict[str, Any] = {}
        for dev_id in sorted(self._device_records):
            dev_rec = self._device_records[dev_id]
            devices_view[dev_id] = {
                "device_id": dev_id,
                "slots": [slot_name for _, slot_name in dev_rec.slot_keys],
                "slot_capabilities": {
                    slot_name: cap.inspect() for slot_name, cap in dev_rec.capabilities.items()
                },
                "public": self._public_device_view(dev_rec),
            }

        grouped_slots: dict[str, list[str]] = {}
        for dev_id, slot_name in self._slot_index.slot_keys():
            grouped_slots.setdefault(dev_id, []).append(slot_name)
        slots_view: dict[str, dict[str, Any]] = {}
        for dev_id in sorted(grouped_slots):
            slots_view[dev_id] = {}
            for slot_name in sorted(grouped_slots[dev_id]):
                key = (dev_id, slot_name)
                status = self._slot_index.slot_status(key)
                slots_view[dev_id][slot_name] = {
                    "slot": key,
                    "available": status.available,
                    "occupant": status.occupant,
                    "reserved_by_transfer": status.reserved_by_transfer,
                    "reserved_for_carrier": status.reserved_for_carrier,
                    "source_lock_transfer": status.source_lock_transfer,
                    "source_lock_carrier": status.source_lock_carrier,
                    "uncertain_carrier": status.uncertain_carrier,
                    "blocked": status.blocked,
                    "block_reason": status.block_reason,
                }

        active_jobs_view: list[dict[str, Any]] = []
        for job in self._scheduler.active_jobs():
            active_jobs_view.append(
                {
                    "job_id": job.job_id,
                    "device_id": job.device_id,
                    "admission_seq": job.admission_seq,
                    "admitted_at_us": job.admitted_at_us,
                    "admitted_at_s": us_to_seconds(job.admitted_at_us),
                    "deadline_us": job.deadline_us,
                    "deadline_s": us_to_seconds(job.deadline_us) if job.deadline_us is not None else None,
                    "status": job.status,
                    "metadata": _copy_plain_public_value(dict(job.metadata), path=f"active_jobs.{job.job_id}.metadata"),
                }
            )

        terminal_jobs_view: list[dict[str, Any]] = []
        for job in self._scheduler.terminal_jobs():
            job_entry: dict[str, Any] = {
                "job_id": job.job_id,
                "device_id": job.device_id,
                "admission_seq": job.admission_seq,
                "settlement_seq": job.settlement_seq,
                "admitted_at_us": job.admitted_at_us,
                "admitted_at_s": us_to_seconds(job.admitted_at_us),
                "deadline_us": job.deadline_us,
                "deadline_s": us_to_seconds(job.deadline_us) if job.deadline_us is not None else None,
                "settled_at_us": job.settled_at_us,
                "settled_at_s": us_to_seconds(job.settled_at_us) if job.settled_at_us is not None else None,
                "status": job.status,
                "metadata": _copy_plain_public_value(dict(job.metadata), path=f"terminal_jobs.{job.job_id}.metadata"),
            }
            ev = self._scheduler._terminal_events.get(job.job_id)
            if ev is not None and ev.result is not None:
                job_entry["result"] = _copy_plain_public_value(
                    ev.result, path=f"terminal_jobs.{job.job_id}.result"
                )
            terminal_jobs_view.append(job_entry)

        view: dict[str, Any] = {
            "world_id": self._world_id,
            "time_s": self.time_s,
            "time_us": self.time_us,
            "next_deadline_s": self.next_public_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
            "carriers": carriers_view,
            "devices": devices_view,
            "slots": slots_view,
            "active_jobs": active_jobs_view,
            "terminal_jobs": terminal_jobs_view,
            "receipts": [deepcopy(item) for item in self._public_receipts],
        }
        if self._lineage is not None and self._lineage.agent_view:
            view["lineage"] = self._lineage.notebook()
        return view

    def _build_conservation_report(
        self,
        *,
        tolerance: float = 1e-9,
        devices_truth_map: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Compute evaluator-only 4D conservation ledger (volume, solutes, particulates/cells, consumables)."""
        tol = float(tolerance)
        if not isfinite(tol) or tol < 0.0:
            raise ValueError("tolerance must be a finite nonnegative float")

        # 1. Initial and exited carrier inventories (active + exited + retired cycles; aborted rollbacks excluded).
        initial_acc: dict[str, Any] = {
            "volume_ul": float(self._retired_initial_inventory["volume_ul"]),
            "dye_nmol": float(self._retired_initial_inventory["dye_nmol"]),
            "solutes": dict(self._retired_initial_inventory["solutes"]),
            "particulates": dict(self._retired_initial_inventory["particulates"]),
        }
        exit_acc: dict[str, Any] = {
            "volume_ul": float(self._retired_exit_inventory["volume_ul"]),
            "dye_nmol": float(self._retired_exit_inventory["dye_nmol"]),
            "solutes": dict(self._retired_exit_inventory["solutes"]),
            "particulates": dict(self._retired_exit_inventory["particulates"]),
        }
        active_or_exited_ids = set(self._carriers) | set(self._carrier_exit_inventory)
        for cid in sorted(active_or_exited_ids):
            init_inv = self._carrier_initial_inventory.get(cid)
            if init_inv is not None:
                _merge_inventory_into(initial_acc, init_inv)
        for cid in sorted(self._carrier_exit_inventory):
            _merge_inventory_into(exit_acc, self._carrier_exit_inventory[cid])

        # 2. Current settled inventory across all active carriers.
        current_acc: dict[str, Any] = {
            "volume_ul": 0.0,
            "dye_nmol": 0.0,
            "solutes": {},
            "particulates": {},
        }
        tracked_ids = self._clock.tracked()
        pending_clock_evap_ul = 0.0
        for cid in sorted(self._carriers):
            carrier = self._carriers[cid]
            if carrier.plate.id in tracked_ids:
                wells_now = self._clock.view(carrier.plate)
                pending_clock_evap_ul += sum(
                    max(0.0, float(raw_w.volume_ul) - float(wells_now[wname].volume_ul))
                    for wname, raw_w in carrier.plate.wells.items()
                    if wname in wells_now
                )
            else:
                wells_now = carrier.plate.wells
            _merge_inventory_into(current_acc, _snapshot_wells_inventory(wells_now))

        # 3. Evaporation ledger from UnifiedLabClock (includes passive evaporation, sub-step tail, + vacuum_evaporation).
        clock_ledger = self._clock.ledger()
        evaporated_ul = float(self._exited_clock_evaporated_ul) + float(pending_clock_evap_ul)
        for plate_entry in clock_ledger.get("plates", {}).values():
            evaporated_ul += sum(float(v) for v in plate_entry.get("evaporated_ul", {}).values())

        # 4. External inflows, transfer/exchange losses, and non-transaction lineage consumption receipts.
        external_inflow_ul = 0.0
        external_inflow_dye = 0.0
        transfer_loss_solutes: dict[str, float] = {}
        transfer_loss_particulates: dict[str, float] = {}
        transfer_loss_dye = 0.0
        tx_loss_ul = 0.0
        accounted_tx_event_seqs: set[int] = set()
        for tx in self._host_transactions:
            entry = self._tx_conservation_deltas.get(id(tx))
            if entry is not None and entry[0] is tx:
                delta = entry[1]
                external_inflow_ul += float(delta["external_inflow_ul"])
                external_inflow_dye += float(delta["external_inflow_dye"])
                tx_loss_ul += float(delta["loss_ul"])
                transfer_loss_dye += float(delta["loss_dye"])
                for cname, amt in delta["loss_solutes"].items():
                    transfer_loss_solutes[cname] = transfer_loss_solutes.get(cname, 0.0) + float(amt)
                for cname, amt in delta["loss_particulates"].items():
                    transfer_loss_particulates[cname] = transfer_loss_particulates.get(cname, 0.0) + float(amt)
                accounted_tx_event_seqs.update(delta["event_seqs"])
                continue

            # Fallback for any synthetic or legacy host transaction record without a captured boundary delta.
            op = tx.get("op")
            is_exchange = (
                "removed_volume_ul" in tx
                and "added_volume_ul" in tx
                and tx.get("source") == tx.get("target")
            )
            ev_seq_single = tx.get("event_seq")
            if ev_seq_single is not None:
                accounted_tx_event_seqs.add(int(ev_seq_single))
            for ev_seq_item in tx.get("event_seqs") or ():
                if ev_seq_item is not None:
                    accounted_tx_event_seqs.add(int(ev_seq_item))
            if is_exchange:
                inflow_ul = float(tx.get("actual_volume_ul", tx.get("added_volume_ul", 0.0)) or 0.0)
                if inflow_ul > 0.0:
                    external_inflow_ul += inflow_ul
                for rec in tx.get("component_receipts", ()):
                    if rec.get("role") == "transferred" and rec.get("component") == ss.DYE:
                        external_inflow_dye += float(rec.get("amount", 0.0) or 0.0)
            tx_l = float(tx.get("loss_ul", tx.get("total_waste_ul", 0.0)) or 0.0)
            if tx_l > 0.0:
                tx_loss_ul += tx_l
                deliv = float(tx.get("delivered_volume_ul", 0.0) or 0.0)
                if not is_exchange and deliv > 0.0 and op in ("transfer_liquid", "aliquot"):
                    ratio = tx_l / deliv
                    for rec in tx.get("component_receipts", ()):
                        if rec.get("role") != "transferred":
                            continue
                        comp = str(rec.get("component", ""))
                        amt = float(rec.get("amount", 0.0) or 0.0) * ratio
                        if amt <= 0.0:
                            continue
                        if comp == ss.DYE:
                            transfer_loss_dye += amt
                        else:
                            kind = ss.component_type(comp).kind if comp in ss.REGISTRY else "solute"
                            bucket = transfer_loss_particulates if kind == "particulate" else transfer_loss_solutes
                            bucket[comp] = bucket.get(comp, 0.0) + amt

        non_tx_lineage_loss_ul = 0.0
        consumed_solutes: dict[str, float] = {}
        consumed_particulates: dict[str, float] = {}
        consumed_dye = 0.0
        if self._lineage is not None:
            for ev in self._lineage.events:
                ev_params = dict(ev.params) if ev.params else {}
                # vacuum_evaporation records volume loss in clock.record_evaporation() AND LineageLog;
                # skip it here so it is counted exactly once under evaporated_ul.
                if ev_params.get("op") == "vacuum_evaporation":
                    continue
                # Host transaction volume losses are already accounted once under tx_loss_ul.
                if ev.seq in accounted_tx_event_seqs:
                    continue
                if ev.loss_ul > 0.0:
                    non_tx_lineage_loss_ul += float(ev.loss_ul)
            for receipt in self._lineage.component_receipts():
                if receipt.role not in ("consumed", "waste", "lost"):
                    continue
                comp = receipt.component
                amt = float(receipt.amount)
                if amt <= 0.0:
                    continue
                if comp == ss.DYE:
                    consumed_dye += amt
                else:
                    kind = ss.component_type(comp).kind if comp in ss.REGISTRY else "solute"
                    bucket = consumed_particulates if kind == "particulate" else consumed_solutes
                    bucket[comp] = bucket.get(comp, 0.0) + amt
        lineage_loss_ul = tx_loss_ul + non_tx_lineage_loss_ul

        # 5. Device consumable ledgers across all registered devices.
        consumables_by_device: dict[str, dict[str, float]] = {}
        consumable_totals: dict[str, float] = {}
        consumables_nonnegative = True
        for dev_id in sorted(self._device_records):
            if devices_truth_map is not None and dev_id in devices_truth_map:
                dev_truth = devices_truth_map[dev_id]
            else:
                dev_truth = self._device_records[dev_id].device.truth()
            dev_cons = _extract_device_consumables(dev_truth)
            if dev_cons:
                consumables_by_device[dev_id] = dict(sorted(dev_cons.items()))
                for kind_name, amount in dev_cons.items():
                    if not isfinite(amount) or amount < 0.0:
                        consumables_nonnegative = False
                    consumable_totals[kind_name] = consumable_totals.get(kind_name, 0.0) + float(amount)
        total_cons_units = sum(consumable_totals.values())
        device_sum_cons_units = sum(sum(m.values()) for m in consumables_by_device.values())
        consumable_residual = abs(total_cons_units - device_sum_cons_units)
        consumables_conserved = consumables_nonnegative and (consumable_residual <= tol)

        # Dimension 1: Liquid volume conservation.
        vol_in = initial_acc["volume_ul"] + external_inflow_ul
        vol_accounted = current_acc["volume_ul"] + exit_acc["volume_ul"] + evaporated_ul + lineage_loss_ul
        vol_residual = abs(vol_in - vol_accounted)
        vol_conserved = vol_residual <= tol

        # Dimension 2: Solutes (dye_nmol + kind=="solute" components).
        solute_species: dict[str, dict[str, Any]] = {}
        dye_in = initial_acc["dye_nmol"] + external_inflow_dye
        dye_accounted = current_acc["dye_nmol"] + exit_acc["dye_nmol"] + consumed_dye + transfer_loss_dye
        dye_residual = abs(dye_in - dye_accounted)
        if dye_in > 0.0 or dye_accounted > 0.0:
            solute_species[ss.DYE] = {
                "unit": "nmol",
                "initial": dye_in,
                "current": current_acc["dye_nmol"],
                "unregistered_exit": exit_acc["dye_nmol"],
                "consumed_or_waste": consumed_dye,
                "transfer_loss": transfer_loss_dye,
                "accounted": dye_accounted,
                "residual": dye_residual,
                "conserved": dye_residual <= tol,
            }
        all_solute_names = sorted(
            set(initial_acc["solutes"])
            | set(current_acc["solutes"])
            | set(exit_acc["solutes"])
            | set(consumed_solutes)
            | set(transfer_loss_solutes)
        )
        for cname in all_solute_names:
            c_init = initial_acc["solutes"].get(cname, 0.0)
            c_curr = current_acc["solutes"].get(cname, 0.0)
            c_exit = exit_acc["solutes"].get(cname, 0.0)
            c_cons = consumed_solutes.get(cname, 0.0)
            c_tloss = transfer_loss_solutes.get(cname, 0.0)
            c_acc = c_curr + c_exit + c_cons + c_tloss
            c_res = abs(c_init - c_acc)
            unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "unit"
            solute_species[cname] = {
                "unit": unit,
                "initial": c_init,
                "current": c_curr,
                "unregistered_exit": c_exit,
                "consumed_or_waste": c_cons,
                "transfer_loss": c_tloss,
                "accounted": c_acc,
                "residual": c_res,
                "conserved": c_res <= tol,
            }
        solutes_max_residual = max((s["residual"] for s in solute_species.values()), default=0.0)
        solutes_conserved = all(s["conserved"] for s in solute_species.values())

        # Dimension 3: Particulates & cells (kind=="particulate").
        particulate_species: dict[str, dict[str, Any]] = {}
        all_part_names = sorted(
            set(initial_acc["particulates"])
            | set(current_acc["particulates"])
            | set(exit_acc["particulates"])
            | set(consumed_particulates)
            | set(transfer_loss_particulates)
        )
        for cname in all_part_names:
            c_init = initial_acc["particulates"].get(cname, 0.0)
            c_curr = current_acc["particulates"].get(cname, 0.0)
            c_exit = exit_acc["particulates"].get(cname, 0.0)
            c_cons = consumed_particulates.get(cname, 0.0)
            c_tloss = transfer_loss_particulates.get(cname, 0.0)
            c_acc = c_curr + c_exit + c_cons + c_tloss
            c_res = abs(c_init - c_acc)
            unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "count"
            particulate_species[cname] = {
                "unit": unit,
                "initial": c_init,
                "current": c_curr,
                "unregistered_exit": c_exit,
                "consumed_or_waste": c_cons,
                "transfer_loss": c_tloss,
                "accounted": c_acc,
                "residual": c_res,
                "conserved": c_res <= tol,
            }
        particulates_max_residual = max((s["residual"] for s in particulate_species.values()), default=0.0)
        particulates_conserved = all(s["conserved"] for s in particulate_species.values())

        all_conserved = vol_conserved and solutes_conserved and particulates_conserved and consumables_conserved
        max_residual = max(vol_residual, solutes_max_residual, particulates_max_residual, consumable_residual)
        return {
            "tolerance": tol,
            "all_conserved": all_conserved,
            "max_residual": max_residual,
            "liquid_volume_ul": {
                "initial_ul": vol_in,
                "current_ul": current_acc["volume_ul"],
                "unregistered_exit_ul": exit_acc["volume_ul"],
                "evaporated_ul": evaporated_ul,
                "lineage_loss_ul": lineage_loss_ul,
                "accounted_ul": vol_accounted,
                "residual_ul": vol_residual,
                "conserved": vol_conserved,
            },
            "solutes": {
                "species": solute_species,
                "max_residual": solutes_max_residual,
                "conserved": solutes_conserved,
            },
            "particulates_and_cells": {
                "species": particulate_species,
                "max_residual": particulates_max_residual,
                "conserved": particulates_conserved,
            },
            "consumables": {
                "by_device": consumables_by_device,
                "totals": dict(sorted(consumable_totals.items())),
                "total_units": total_cons_units,
                "residual": consumable_residual,
                "nonnegative": consumables_nonnegative,
                "conserved": consumables_conserved,
            },
        }

    def conservation_report(self, *, tolerance: float = 1e-9) -> dict[str, Any]:
        """Return evaluator-only 4D conservation report (volume, solutes, particulates/cells, consumables).

        Strictly evaluator-only: included in ``LabWorld.truth()`` and never leaked to ``LabWorld.inspect()``.
        """
        return self._build_conservation_report(tolerance=tolerance)

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including Plate well contents, hidden_meta, clock, scheduler, and lineage."""
        carriers_truth: dict[str, Any] = {}
        for cid in sorted(self._carriers):
            carrier = self._carriers[cid]
            rec = self._slot_index.carrier_record(cid)
            carrier_truth = carrier.truth()
            carrier_truth["location"] = rec.projected_location
            carrier_truth["state"] = rec.state
            carrier_truth["confirmed_slot"] = rec.slot
            carrier_truth["candidate_slots"] = rec.candidate_slots
            bound_lot = self._theta.carrier_lot_id(cid)
            if bound_lot is not None:
                carrier_truth["lot_id"] = bound_lot
            carriers_truth[cid] = carrier_truth

        devices_truth: dict[str, Any] = {}
        raw_dev_truths: dict[str, Mapping[str, Any]] = {}
        for dev_id in sorted(self._device_records):
            dev_rec = self._device_records[dev_id]
            dev_truth_payload = deepcopy(dev_rec.device.truth())
            raw_dev_truths[dev_id] = dev_truth_payload
            dev_entry: dict[str, Any] = {
                "device_id": dev_id,
                "slots": [slot_name for _, slot_name in dev_rec.slot_keys],
                "public": self._public_device_view(dev_rec),
                "truth": dev_truth_payload,
            }
            if dev_id in self._theta._instruments:
                dev_entry["theta"] = self._theta._instruments[dev_id].as_truth(time_s=self.time_s)
            devices_truth[dev_id] = dev_entry

        return {
            "world_id": self._world_id,
            "time_s": self.time_s,
            "time_us": self.time_us,
            "next_deadline_s": self.next_public_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
            "hidden_meta": deepcopy(self._hidden_meta),
            "theta": self._theta.truth(time_s=self.time_s),
            "carriers": carriers_truth,
            "devices": devices_truth,
            "slot_index": self._slot_index.snapshot(),
            "clock": self._clock.ledger(),
            "scheduler": self._scheduler.snapshot(),
            "lineage_mode": self._lineage_mode,
            "lineage": self._lineage.truth() if self._lineage is not None else None,
            "component_receipts": (
                [_serialize_component_receipt(r) for r in self._lineage.component_receipts()]
                if self._lineage is not None
                else []
            ),
            "transactions": [deepcopy(item) for item in self._host_transactions],
            "conservation_report": self._build_conservation_report(devices_truth_map=raw_dev_truths),
        }

    def check_invariants(self) -> None:
        """Assert WorldSlotIndex, UnifiedLabClock, WorldDeadlineScheduler, LineageLog, and CarrierHost sync."""
        self._slot_index.check_invariants()
        self._scheduler.check_invariants()
        self._theta.check_invariants(carriers=self._carriers, device_ids=self._device_records.keys())
        assert abs(self._clock.time_s - self._scheduler.now_s) <= 1e-9, (
            f"UnifiedLabClock time_s ({self._clock.time_s}) diverged from scheduler now_s ({self._scheduler.now_s})"
        )

        index_cids = set(self._slot_index.carrier_ids())
        assert set(self._carriers) == index_cids, "carriers map diverged from WorldSlotIndex"
        assert set(self._plate_refs) == index_cids, "plate identity map diverged from WorldSlotIndex"
        assert set(self._clock.tracked()) == index_cids, "UnifiedLabClock tracked set diverged from WorldSlotIndex"
        assert len({id(plate) for plate in self._plate_refs.values()}) == len(self._plate_refs), (
            "duplicate Plate identity across carriers"
        )

        for cid, carrier in self._carriers.items():
            assert carrier.id == cid, f"carrier.id {carrier.id!r} != key {cid!r}"
            assert carrier.plate is self._plate_refs[cid], f"Plate object identity changed for carrier {cid!r}"
            assert self._clock._plates[cid].plate is carrier.plate, (
                f"UnifiedLabClock plate identity diverged for carrier {cid!r}"
            )
            rec = self._slot_index.carrier_record(cid)
            assert carrier.location == rec.projected_location, (
                f"carrier {cid!r} location {carrier.location!r} != index {rec.projected_location!r}"
            )
            if rec.state == OCCUPIED:
                assert rec.slot is not None and self._slot_index.occupant(rec.slot) == cid
            if self._lineage is not None:
                for well_name, well in carrier.plate.wells.items():
                    sid = getattr(well, "sample_id", "")
                    if sid:
                        assert self._lineage.owns(sid), (
                            f"carrier {cid!r} well {well_name!r} has unowned sample_id {sid!r}"
                        )

        if self._lineage is not None:
            assert self._lineage.pending is None, "LineageLog has stale pending checkpoint outside a transaction"
            for sid, node in self._lineage.nodes.items():
                assert not node.external, f"Single-world LineageLog node {sid!r} cannot carry external link {node.external!r}"

        for dev_id, dev_rec in self._device_records.items():
            assert self._devices.get(dev_id) is dev_rec.device
            assert tuple(self._slot_index.device_slots(dev_id)) == dev_rec.slot_keys
            if dev_rec.is_carrier_host:
                for _, slot_name in dev_rec.slot_keys:
                    observable, actual = self._observed_host_slot_occupant(dev_rec, slot_name)
                    if not observable:
                        continue
                    status = self._slot_index.slot_status((dev_id, slot_name))
                    if status.occupant is not None:
                        assert actual == status.occupant, (
                            f"CarrierHost {dev_id}.{slot_name} holds {actual!r}, expected occupant {status.occupant!r}"
                        )
                    elif status.uncertain_carrier is not None:
                        assert actual in (None, status.uncertain_carrier), (
                            f"CarrierHost {dev_id}.{slot_name} holds {actual!r}, "
                            f"expected None or uncertain carrier {status.uncertain_carrier!r}"
                        )
                    elif status.source_lock_carrier is not None:
                        assert actual in (None, status.source_lock_carrier), (
                            f"CarrierHost {dev_id}.{slot_name} holds {actual!r}, "
                            f"expected None or in-transit source carrier {status.source_lock_carrier!r}"
                        )
                    elif status.reserved_for_carrier is not None:
                        assert actual in (None, status.reserved_for_carrier), (
                            f"CarrierHost {dev_id}.{slot_name} holds {actual!r}, "
                            f"expected None or reserved carrier {status.reserved_for_carrier!r}"
                        )
                    elif status.blocked:
                        assert actual is None or actual not in self._carriers, (
                            f"CarrierHost {dev_id}.{slot_name} holds registered carrier {actual!r} "
                            f"while slot is marked blocked"
                        )
                    else:
                        assert actual is None, (
                            f"CarrierHost {dev_id}.{slot_name} holds {actual!r}, expected empty free slot"
                        )

    # ------------------------------------------------------------------ internal helpers

    def _observed_host_slot_occupant(self, dev_rec: _DeviceRecord, slot_id: str) -> tuple[bool, str | None]:
        """Observe a CarrierHost's current slot occupant via .positions and/or public inspect()['positions']."""
        attr_present = False
        attr_occ: str | None = None
        try:
            raw_positions = getattr(dev_rec.device, "positions")
        except AttributeError:
            raw_positions = None
        except Exception:
            return False, None

        if raw_positions is not None:
            if not isinstance(raw_positions, Mapping):
                return False, None
            try:
                if slot_id not in raw_positions:
                    return False, None
                attr_occ = _extract_host_occupant_id(raw_positions[slot_id])
            except Exception:
                return False, None
            attr_present = True

        pub_present = False
        pub_occ: str | None = None
        try:
            pub = dev_rec.device.inspect()
            if not isinstance(pub, Mapping):
                return False, None
            if "positions" in pub:
                pub_positions = pub["positions"]
                if not isinstance(pub_positions, Mapping) or slot_id not in pub_positions:
                    return False, None
                pub_occ = _extract_host_occupant_id(pub_positions[slot_id])
                pub_present = True
        except Exception:
            return False, None

        if attr_present and pub_present:
            if attr_occ != pub_occ:
                return False, None
            return True, attr_occ
        if attr_present:
            return True, attr_occ
        if pub_present:
            return True, pub_occ
        return False, None

    def _mark_single_slot_uncertain(self, carrier: Carrier, slot: SlotKey, *, reason: str) -> CarrierRecord:
        """Transition a single-slot carrier whose host commit/rollback failed into WorldSlotIndex UNCERTAIN."""
        cid = carrier.id
        if self._slot_index._slots.get(slot) == cid:
            self._slot_index._slots[slot] = None
        self._slot_index._uncertain_locks[slot] = cid
        record = CarrierRecord(
            carrier_id=cid,
            state=UNCERTAIN,
            slot=None,
            transfer_id=None,
            source_slot=slot,
            target_slot=None,
            candidate_slots=(slot,),
            reason=reason,
        )
        self._slot_index._carriers[cid] = record
        self._carriers[cid] = carrier
        self._plate_refs[cid] = carrier.plate
        carrier._set_location(record.projected_location)
        if cid not in self._clock._plates:
            self._clock.track(carrier.plate, self._conditions_provider_for_slot(slot))
        return record

    def _extend_uncertain_candidate_slot(self, carrier: Carrier, extra_slot: SlotKey, *, reason: str) -> CarrierRecord:
        """Include ``extra_slot`` in an existing UNCERTAIN carrier's candidate locks if confirmation rollback failed."""
        cid = carrier.id
        prev = self._slot_index.carrier_record(cid)
        assert prev.state == UNCERTAIN
        candidates = prev.candidate_slots if extra_slot in prev.candidate_slots else (*prev.candidate_slots, extra_slot)
        self._slot_index._uncertain_locks[extra_slot] = cid
        updated = CarrierRecord(
            carrier_id=cid,
            state=UNCERTAIN,
            slot=None,
            transfer_id=prev.transfer_id,
            source_slot=prev.source_slot,
            target_slot=prev.target_slot,
            candidate_slots=candidates,
            reason=reason,
        )
        self._slot_index._carriers[cid] = updated
        carrier._set_location(updated.projected_location)
        return updated

    def _block_host_slot_from_uncertain_carrier(
        self,
        carrier: Carrier,
        blocked_slot: SlotKey,
        *,
        reason: str,
    ) -> None:
        """Release an uncertain carrier's lock on ``blocked_slot`` (if any) and persistently block the slot."""
        cid = carrier.id
        prev = self._slot_index.carrier_record(cid)
        if blocked_slot in prev.candidate_slots:
            remaining = tuple(slot for slot in prev.candidate_slots if slot != blocked_slot)
            updated = self._slot_index.set_recovery_uncertain(cid, remaining, reason=reason)
            carrier._set_location(updated.projected_location)
        self._slot_index.block_slot(blocked_slot, reason=reason)

    def _public_device_view(self, dev_rec: _DeviceRecord) -> dict[str, Any]:
        """Return a validated device public view with unregistered host occupant IDs redacted."""
        pub = self._validated_device_public_view(dev_rec.device_id, dev_rec.device)
        if dev_rec.is_carrier_host and isinstance(pub.get("positions"), dict):
            redacted = dict(pub["positions"])
            for slot_name, raw_val in list(redacted.items()):
                if raw_val is None:
                    continue
                occ_id = _extract_host_occupant_id(raw_val)
                if occ_id is not None and occ_id not in self._carriers:
                    redacted[slot_name] = "<blocked>"
            pub["positions"] = redacted
        return pub

    def _validated_device_public_view(self, device_id: str, device: Any) -> dict[str, Any]:
        inspect_failed = False
        raw: Any = None
        try:
            raw = device.inspect()
        except Exception:
            inspect_failed = True
        if inspect_failed:
            raise SlotError(
                "CommandRejected",
                f"Device {device_id!r} public view is temporarily unavailable",
                f"restore device {device_id!r} observation and retry inspect",
            )
        if not isinstance(raw, Mapping):
            raise TypeError(f"device {device_id!r}.inspect() must return a mapping")
        return _copy_plain_public_value(raw, path=f"devices.{device_id}.inspect()")

    def _resolve_device_capabilities(
        self,
        device_id: str,
        device: Any,
        *,
        is_host: bool,
        explicit_slots: Iterable[str | SlotCapability] | None,
    ) -> tuple[SlotCapability, ...]:
        host_positions: tuple[str, ...] | None = None
        if is_host:
            raw_names = device.position_names()
            if isinstance(raw_names, (str, bytes)):
                raise TypeError(f"device {device_id!r}.position_names() must return an iterable of strings")
            host_positions = tuple(_check_nonempty_str(name, name="position_name") for name in raw_names)
            if len(set(host_positions)) != len(host_positions):
                raise ValueError(f"device {device_id!r}.position_names() contains duplicate slot names")

        if explicit_slots is not None:
            caps = _normalize_capabilities(explicit_slots)
            if host_positions is not None and {cap.slot_id for cap in caps} != set(host_positions):
                raise ValueError(
                    f"explicit slots for device {device_id!r} must match CarrierHost.position_names() {host_positions}"
                )
            return caps

        cap_hook = getattr(device, "slot_capabilities", None)
        if callable(cap_hook):
            caps = _normalize_capabilities(cap_hook())
            if host_positions is not None and {cap.slot_id for cap in caps} != set(host_positions):
                raise ValueError(
                    f"device {device_id!r}.slot_capabilities() must match position_names() {host_positions}"
                )
            return caps

        if host_positions is not None:
            return tuple(SlotCapability(slot_id=name) for name in host_positions)

        pos_hook = getattr(device, "position_names", None)
        if callable(pos_hook):
            raw_names = pos_hook()
            if isinstance(raw_names, (str, bytes)):
                raise TypeError(f"device {device_id!r}.position_names() must return an iterable of strings")
            return _normalize_capabilities(raw_names)

        raise ValueError(
            f"device {device_id!r} must implement station_protocol.CarrierHost or pass explicit slots"
        )

    def _run_device_load_guard(self, device_id: str, slot_id: str, descriptor: CarrierDescriptor) -> None:
        dev_rec = self._device_records[device_id]
        cap = dev_rec.capabilities.get(slot_id)
        if cap is None:
            raise DeviceFault(
                "PositionUnknown",
                f"{device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(dev_rec.capabilities)}",
            )
        pub = self._validated_device_public_view(device_id, dev_rec.device)
        check_station_load_guard(device_id, cap, pub, descriptor)
        guard_err: DeviceFault | None = None
        try:
            if dev_rec.is_slot_guard:
                dev_rec.device.check_load(slot_id, descriptor)
            if dev_rec.extra_guard is not None:
                dev_rec.extra_guard.check_load(slot_id, descriptor)
        except Exception as exc:
            guard_err = _sanitize_public_device_error(
                exc, op="load_guard", carrier_id=descriptor.carrier_id, slot=(device_id, slot_id)
            )
        if guard_err is not None:
            raise guard_err

    def _run_device_unload_guard(self, device_id: str, slot_id: str, descriptor: CarrierDescriptor) -> None:
        dev_rec = self._device_records[device_id]
        cap = dev_rec.capabilities.get(slot_id)
        if cap is None:
            raise DeviceFault(
                "PositionUnknown",
                f"{device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(dev_rec.capabilities)}",
            )
        pub = self._validated_device_public_view(device_id, dev_rec.device)
        check_station_unload_guard(device_id, cap, pub, descriptor)
        guard_err: DeviceFault | None = None
        try:
            if dev_rec.is_slot_guard:
                dev_rec.device.check_unload(slot_id, descriptor)
            if dev_rec.extra_guard is not None:
                dev_rec.extra_guard.check_unload(slot_id, descriptor)
        except Exception as exc:
            guard_err = _sanitize_public_device_error(
                exc, op="unload_guard", carrier_id=descriptor.carrier_id, slot=(device_id, slot_id)
            )
        if guard_err is not None:
            raise guard_err

    def _run_move_guards(self, plan: TransferPlan, descriptor: CarrierDescriptor) -> None:
        tracked = self._clock._plates.get(plan.carrier_id)
        if tracked is not None and tracked.pending:
            raise SlotError(
                "CommandRejected",
                f"Carrier {plan.carrier_id!r} has uncommitted pending settlements and cannot be moved",
                "commit or roll back pending settlements before moving the carrier",
            )
        if plan.source_slot[0] in self._device_records:
            self._run_device_unload_guard(plan.source_slot[0], plan.source_slot[1], descriptor)
        if plan.target_slot[0] in self._device_records:
            self._run_device_load_guard(plan.target_slot[0], plan.target_slot[1], descriptor)


__all__ = [
    "BatchTransferReceipt",
    "CarrierDescriptor",
    "CarrierSlotGuard",
    "DECLARED_WORLD_ERRORS",
    "DEVICE_GUARD_ERRORS",
    "LabWorld",
    "SlotCapability",
    "SlotDevice",
    "TimedTransferReceipt",
    "TransactionReceipt",
    "TransitEdge",
    "UNREGISTERED_LOCATION",
    "WorldDevice",
    "WorldThetaRegistry",
    "ZoneTopology",
    "check_station_load_guard",
    "check_station_unload_guard",
    "consumable_owner_id",
    "extract_theta_specs",
    "fault_owner_id",
    "filter_theta_specs",
    "instrument_owner_id",
    "lab_owner_id",
    "public_error_receipt",
    "truth_owner_id",
]
