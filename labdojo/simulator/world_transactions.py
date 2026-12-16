"""Phase 2.3/2.4 transactional liquid operations, unified rollback, and S2 receipts for LabWorld.

Scope of this slice:
1. Full world-layer transactional snapshot and rollback coordinating:
   - ``UnifiedLabClock`` (time, tracked plates/wells/conditions, hooks, ledgers, dynamic attrs)
   - ``WorldSlotIndex`` (slots, carriers, reservations, source/uncertain locks, transfer history)
   - ``WorldDeadlineScheduler`` (unpublished job mutations inside a commit boundary while
     preserving all previously published jobs)
   - Single ``LineageLog`` (checkpoint/rollback, clearing ``log.pending``, preserving monotonic
     ``_serial`` without reusing internal IDs, and zero ``external`` edges)
   - World carrier registry, original ``Plate`` object identity, ``Plate.seal``, and cleaning
     dangling ``sample_id`` tags on aborted new carriers.
2. Pure-water, inert-dye, and empty-carrier ``transfer_liquid`` (including same-well equal-volume
   exchange with ``(retained_ul, added_ul)`` declarations) and ``aliquot`` (creating and seating
   a new target ``Carrier``).
3. Strict S2 separation:
   - Public pre-checks inspect ONLY observable interlocks, formats, slots, and declared inputs
     (never peeking true ``Well.volume_ul``, ``dye_nmol``, ``droplet_ul``, or ``components``).
   - ``lineage=False`` and ``lineage="internal"`` produce identical public ``inspect()`` views
     while ``lineage="internal"`` records full evaluator truth and ``ComponentReceipt`` ledgers.
   - Device exceptions convert into declared JSON-plain public error receipts without leaking
     internal secrets or undeclared identifiers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import dataclass
from math import isfinite
from typing import Any

from labdojo.simulator import lineage as lin
from labdojo.simulator import liquid_model as lm
from labdojo.simulator import sample_state as ss
from labdojo.simulator.labware import Carrier, CarrierFormat, Plate, Well, carrier_format, require_well_area_mm2
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DualView,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    DEADLINE_ERRORS,
    MAX_TIME_US,
    SettlementEvent,
    _ActiveJobEntry,
    seconds_to_us,
)
from labdojo.simulator.world_host_rollback import (
    execute_host_rollback_passes,
    reconcile_world_after_host_rollback,
)
from labdojo.simulator.world_slots import (
    OCCUPIED,
    SLOT_ERRORS,
    UNCERTAIN,
    CarrierRecord,
    SlotError,
    SlotKey,
)


DECLARED_WORLD_ERRORS: dict[str, str] = {
    **SLOT_ERRORS,
    **DEADLINE_ERRORS,
    "PositionUnknown": "The named slot does not belong to the target device.",
    "WrongFormat": "The carrier format is not accepted by the target device slot.",
    "DeviceFaulted": "The device is faulted and cannot perform the requested operation.",
    "DoorClosed": "The device access door or lid must be open before accessing the slot.",
    "InvalidParameter": "One or more declared command parameters are invalid.",
}


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0.0):
        raise ValueError(f"{name} must be a finite positive real number, got {value!r}")
    return float(value)


def _check_nonnegative_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value >= 0.0):
        raise ValueError(f"{name} must be a finite nonnegative real number, got {value!r}")
    return float(value)


def _copy_plain_public_value(value: object, *, path: str = "public") -> Any:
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


def _format_slot(slot: SlotKey) -> str:
    return f"{slot[0]}.{slot[1]}"


def _serialize_component_receipt(receipt: lin.ComponentReceipt) -> dict[str, Any]:
    return {
        "event_seq": receipt.event_seq,
        "sample_id": receipt.sample_id,
        "role": receipt.role,
        "component": receipt.component,
        "unit": receipt.unit,
        "amount": receipt.amount,
        "properties": dict(receipt.properties),
    }


def _serialize_settlement_event(event: SettlementEvent) -> dict[str, Any]:
    return {
        "job_id": event.job_id,
        "device_id": event.device_id,
        "admission_seq": event.admission_seq,
        "settlement_seq": event.settlement_seq,
        "deadline_us": event.deadline_us,
        "settled_at_us": event.settled_at_us,
        "status": event.status,
        "applied": event.applied,
        "duplicate": event.duplicate,
        "stale": event.stale,
    }


def public_error_receipt(
    exc: BaseException,
    *,
    op: str,
    time_s: float,
    time_us: int,
    status: str = "rejected",
    device_id: str | None = None,
    job_id: str | None = None,
    carrier_id: str | None = None,
    slot: SlotKey | None = None,
    set_volume_ul: float | None = None,
    aspirate_height_mm: float | None = None,
) -> dict[str, Any]:
    """Convert a device or world exception into a declared JSON-plain S2-safe public error receipt.

    Declared ``DeviceFault`` subclasses keep their declared ``error_id``, message, and fix.
    Undeclared ``DeviceFault`` codes or unexpected internal exceptions are mapped to declared
    ``CommandRejected`` / ``DeviceFaulted`` receipts without exposing raw internal exception text.
    """
    _check_nonempty_str(op, name="op")
    if status not in ("rejected", "failed"):
        raise ValueError(f"error receipt status must be 'rejected' or 'failed', got {status!r}")

    if isinstance(exc, DeviceFault):
        if exc.error_id in DECLARED_WORLD_ERRORS:
            error_id = exc.error_id
            message = str(exc.message)
            fix = str(exc.fix) if exc.fix is not None else None
        else:
            error_id = "DeviceFaulted" if status == "failed" else "CommandRejected"
            parts = [f"Operation {op!r} did not complete"]
            if device_id is not None:
                parts.append(f"on device {device_id}")
            if carrier_id is not None:
                parts.append(f"for carrier {carrier_id}")
            if slot is not None:
                parts.append(f"at slot {_format_slot(slot)}")
            message = " ".join(parts)
            fix = DECLARED_WORLD_ERRORS[error_id]
    elif isinstance(exc, (ValueError, TypeError)):
        error_id = "InvalidParameter"
        parts = [f"Operation {op!r} received invalid declared parameters"]
        if carrier_id is not None:
            parts.append(f"for carrier {carrier_id}")
        if slot is not None:
            parts.append(f"at slot {_format_slot(slot)}")
        message = " ".join(parts)
        fix = DECLARED_WORLD_ERRORS["InvalidParameter"]
    else:
        error_id = "DeviceFaulted" if status == "failed" else "CommandRejected"
        parts = [f"Operation {op!r} failed"]
        if device_id is not None:
            parts.append(f"on device {device_id}")
        if carrier_id is not None:
            parts.append(f"for carrier {carrier_id}")
        if slot is not None:
            parts.append(f"at slot {_format_slot(slot)}")
        message = " ".join(parts)
        fix = DECLARED_WORLD_ERRORS[error_id]

    error_payload: dict[str, Any] = {
        "type": "DefinedExecutionError",
        "error_id": error_id,
        "message": message,
    }
    if fix is not None:
        error_payload["fix"] = fix

    receipt: dict[str, Any] = {
        "status": status,
        "ok": False,
        "op": op,
        "time_s": float(time_s),
        "time_us": int(time_us),
        "error": error_payload,
    }
    if device_id is not None:
        receipt["device_id"] = device_id
    if job_id is not None:
        receipt["job_id"] = job_id
    if carrier_id is not None:
        receipt["carrier_id"] = carrier_id
    if slot is not None:
        receipt["slot"] = slot
    if set_volume_ul is not None:
        receipt["set_volume_ul"] = float(set_volume_ul)
    if aspirate_height_mm is not None:
        receipt["aspirate_height_mm"] = float(aspirate_height_mm)
    return receipt


@dataclass(frozen=True)
class TransactionReceipt:
    """DualView receipt for committed ``transfer_liquid`` / ``aliquot`` / exchange transactions.

    ``inspect()`` exposes only public operator facts (commanded volumes, containers, opaque
    agent label when ``lineage=True``). ``truth()`` exposes evaluator-only actual volumes,
    losses, internal sample IDs, and per-component receipts.
    """

    op: str
    status: str
    time_s: float
    time_us: int
    instrument: str
    source: tuple[str, str]
    target: tuple[str, str]
    set_volume_ul: float
    remove_volume_ul: float = 0.0
    aspirate_height_mm: float | None = None
    target_carrier_id: str | None = None
    target_format: str | None = None
    target_slot: SlotKey | None = None
    sample_label: str = ""
    params: tuple[tuple[str, Any], ...] = ()
    # Evaluator-only fields (never projected into inspect()).
    actual_volume_ul: float = 0.0
    delivered_volume_ul: float = 0.0
    removed_volume_ul: float = 0.0
    retained_volume_ul: float = 0.0
    added_volume_ul: float = 0.0
    loss_ul: float = 0.0
    overflow_loss_ul: float = 0.0
    short_draw: bool = False
    event_seq: int | None = None
    source_sample_id: str = ""
    target_sample_id: str = ""
    component_receipts: tuple[lin.ComponentReceipt, ...] = ()
    settled_before_end: tuple[SettlementEvent, ...] = ()

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public receipt (never leaks actual volumes, dye, or internal IDs)."""
        out: dict[str, Any] = {
            "status": self.status,
            "ok": self.status == "completed",
            "op": self.op,
            "time_s": self.time_s,
            "time_us": self.time_us,
            "instrument": self.instrument,
            "source": [self.source[0], self.source[1]],
            "target": [self.target[0], self.target[1]],
            "set_volume_ul": self.set_volume_ul,
        }
        if self.remove_volume_ul > 0.0:
            out["remove_volume_ul"] = self.remove_volume_ul
        if self.aspirate_height_mm is not None:
            out["aspirate_height_mm"] = self.aspirate_height_mm
        if self.target_carrier_id is not None:
            out["carrier_id"] = self.target_carrier_id
        if self.target_format is not None:
            out["target_format"] = self.target_format
        if self.target_slot is not None:
            out["target_slot"] = [self.target_slot[0], self.target_slot[1]]
        if self.sample_label:
            out["sample_label"] = self.sample_label
        if self.params:
            out["params"] = {k: deepcopy(v) for k, v in self.params}
        return out

    def truth(self) -> dict[str, Any]:
        """Evaluator-only transaction ledger including actual volumes, IDs, and component receipts."""
        return {
            **self.inspect(),
            "actual_volume_ul": self.actual_volume_ul,
            "delivered_volume_ul": self.delivered_volume_ul,
            "removed_volume_ul": self.removed_volume_ul,
            "retained_volume_ul": self.retained_volume_ul,
            "added_volume_ul": self.added_volume_ul,
            "loss_ul": self.loss_ul,
            "overflow_loss_ul": self.overflow_loss_ul,
            "short_draw": self.short_draw,
            "event_seq": self.event_seq,
            "source_sample_id": self.source_sample_id,
            "target_sample_id": self.target_sample_id,
            "component_receipts": [_serialize_component_receipt(r) for r in self.component_receipts],
            "settled_before_end": [_serialize_settlement_event(ev) for ev in self.settled_before_end],
        }


assert issubclass(TransactionReceipt, DualView)


# ------------------------------------------------------------------ world snapshot & rollback


@dataclass
class _CarrierSnapEntry:
    carrier: Carrier
    plate: Plate
    wells: dict[str, Well]
    seal: str
    location: tuple[str, str | None]
    hidden_meta: dict[str, Any]


@dataclass
class _SchedulerSnapshot:
    now_us: int
    active: dict[str, _ActiveJobEntry]
    in_flight: dict[str, _ActiveJobEntry]
    terminal: dict[str, Any]
    terminal_events: dict[str, SettlementEvent]
    admission_seq: int
    settlement_seq: int
    advancing: bool
    refresh_pending: bool


@dataclass
class WorldTransactionSnapshot:
    """Complete atomic rollback snapshot covering clock, slots, carriers, scheduler, and lineage."""

    clock_snap: dict[str, Any]
    slot_index_snap: dict[str, Any]
    scheduler_snap: _SchedulerSnapshot
    carriers_snap: dict[str, _CarrierSnapEntry]
    plate_refs_snap: dict[str, Plate]
    ambient_conditions: Callable[[], Any]
    slot_conditions: dict[SlotKey, Callable[[], Any]]
    device_conditions: dict[str, Any]
    lineage_mark: object
    public_receipts_len: int
    host_transactions_len: int
    carrier_seq: int
    theta_snap: dict[str, Any]


def _snapshot_scheduler(scheduler: Any) -> _SchedulerSnapshot:
    return _SchedulerSnapshot(
        now_us=scheduler._now_us,
        active={jid: copy(entry) for jid, entry in scheduler._active.items()},
        in_flight={jid: copy(entry) for jid, entry in scheduler._in_flight.items()},
        terminal=dict(scheduler._terminal),
        terminal_events=dict(scheduler._terminal_events),
        admission_seq=scheduler._admission_seq,
        settlement_seq=scheduler._settlement_seq,
        advancing=scheduler._advancing,
        refresh_pending=scheduler._refresh_pending,
    )


def _restore_scheduler(scheduler: Any, snap: _SchedulerSnapshot) -> None:
    scheduler._now_us = snap.now_us
    scheduler._active.clear()
    scheduler._active.update({jid: copy(entry) for jid, entry in snap.active.items()})
    scheduler._in_flight.clear()
    scheduler._in_flight.update({jid: copy(entry) for jid, entry in snap.in_flight.items()})
    scheduler._terminal.clear()
    scheduler._terminal.update(snap.terminal)
    scheduler._terminal_events.clear()
    scheduler._terminal_events.update(snap.terminal_events)
    scheduler._admission_seq = snap.admission_seq
    scheduler._settlement_seq = snap.settlement_seq
    scheduler._advancing = snap.advancing
    scheduler._refresh_pending = snap.refresh_pending


def _restore_slot_index(slot_index: Any, snap: Mapping[str, Any]) -> None:
    slot_index._slots.clear()
    slot_index._slots.update(snap["slots"])
    slot_index._carriers.clear()
    slot_index._carriers.update(snap["carriers"])
    slot_index._reservations.clear()
    slot_index._reservations.update(snap["reservations"])
    slot_index._source_locks.clear()
    slot_index._source_locks.update(snap["source_locks"])
    slot_index._uncertain_locks.clear()
    slot_index._uncertain_locks.update(snap["uncertain_locks"])
    slot_index._blocked_slots.clear()
    slot_index._blocked_slots.update(snap.get("blocked_slots", {}))
    slot_index._active_transfers.clear()
    slot_index._active_transfers.update(snap["active_transfers"])
    slot_index._transfer_history.clear()
    slot_index._transfer_history.update(snap["transfer_history"])
    slot_index._transfer_seq = int(snap["transfer_seq"])


def capture_world_snapshot(world: Any) -> WorldTransactionSnapshot:
    """Capture an exact pre-commit snapshot across all LabWorld subsystems."""
    log = world._lineage
    lineage_mark = None
    if log is not None:
        lineage_mark = log.checkpoint()
        log.pending = lineage_mark

    carriers_snap: dict[str, _CarrierSnapEntry] = {}
    for cid, carrier in world._carriers.items():
        carriers_snap[cid] = _CarrierSnapEntry(
            carrier=carrier,
            plate=carrier.plate,
            wells=dict(carrier.plate.wells),
            seal=carrier.plate.seal,
            location=carrier.location,
            hidden_meta=deepcopy(carrier._hidden_meta),
        )

    return WorldTransactionSnapshot(
        clock_snap=world._clock.snapshot(),
        slot_index_snap=world._slot_index.snapshot(),
        scheduler_snap=_snapshot_scheduler(world._scheduler),
        carriers_snap=carriers_snap,
        plate_refs_snap=dict(world._plate_refs),
        ambient_conditions=world._ambient_conditions,
        slot_conditions=dict(world._slot_conditions),
        device_conditions=dict(world._device_conditions),
        lineage_mark=lineage_mark,
        public_receipts_len=len(world._public_receipts),
        host_transactions_len=len(world._host_transactions),
        carrier_seq=world._carrier_seq,
        theta_snap=world._theta.snapshot(),
    )


def _wipe_aborted_carrier(
    carrier: Carrier,
    unregistered_location: tuple[str, None],
    *,
    injected_theta_ids: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Strip uncommitted sample_id tags, world-injected theta metadata, and reset location on an aborted Carrier."""
    for name, well in list(carrier.plate.wells.items()):
        if getattr(well, "sample_id", ""):
            carrier.plate.wells[name] = lin.tag(well, "")
    if carrier.id in injected_theta_ids:
        carrier._hidden_meta.pop("theta", None)
    carrier._set_location(unregistered_location)


def restore_world_snapshot(
    world: Any,
    snap: WorldTransactionSnapshot,
    *,
    aborted_new_carriers: Iterable[Carrier] = (),
    placed_new_hosts: Iterable[tuple[Any, str, str]] = (),
    unregistered_location: tuple[str, None] = ("bench", None),
) -> None:
    """Atomically roll back all unpublished increments since ``snap`` was captured.

    Preserves exact ``Plate`` object identity, restores ``Plate.wells`` and ``Plate.seal`` in-place,
    restores ``UnifiedLabClock`` metadata/conditions/dynamic attrs, rolls back ``WorldSlotIndex``
    and ``WorldDeadlineScheduler`` to the commit boundary, rolls back ``LineageLog`` (clearing
    ``pending`` while keeping internal ``_serial`` monotonic), reconciles CarrierHost slots via a
    unified three-state (confirmed_empty / confirmed_occupied / unobserved) recovery plan without
    duplicating carriers, borrowing impossible slots, deleting pre-existing carriers, or leaving
    dangling locks, and clears dangling uncommitted ``sample_id`` tags on aborted new carriers.
    """
    # 1. Roll back LineageLog and clear stale pending marker.
    log = world._lineage
    if log is not None and snap.lineage_mark is not None:
        log.rollback(snap.lineage_mark)
        log.pending = None

    # 2. Run unified three-state CarrierHost rollback passes (Pass A removal + Pass B zero-duplication re-seat).
    host_ctx = execute_host_rollback_passes(
        world,
        snap,
        aborted_new_carriers=aborted_new_carriers,
        placed_new_hosts=placed_new_hosts,
    )

    # 3. Clean any carriers newly created inside the aborted transaction (not in snap).
    injected_theta_ids = set(world._theta._carrier_injected_theta)
    seen_aborted: set[int] = set()
    for carrier in host_ctx.aborted_by_id.values():
        if id(carrier) not in seen_aborted:
            seen_aborted.add(id(carrier))
            _wipe_aborted_carrier(carrier, unregistered_location, injected_theta_ids=injected_theta_ids)

    # 4. Restore UnifiedLabClock (restores tracked Plate.wells, tracked.conditions, membership,
    #    hooks, hook ledgers, and prunes dynamic clock.__dict__ attributes).
    world._clock.restore(snap.clock_snap)

    # 5. Restore pre-existing carriers, Plate.wells (in-place), Plate.seal, hidden_meta, and locations.
    world._carriers.clear()
    world._plate_refs.clear()
    for cid, entry in snap.carriers_snap.items():
        entry.plate.wells.clear()
        entry.plate.wells.update(entry.wells)
        if entry.plate.seal != entry.seal:
            object.__setattr__(entry.plate, "seal", entry.seal)
        entry.carrier._hidden_meta.clear()
        entry.carrier._hidden_meta.update(deepcopy(entry.hidden_meta))
        entry.carrier._set_location(entry.location)
        world._carriers[cid] = entry.carrier
        world._plate_refs[cid] = snap.plate_refs_snap[cid]

    # 6. Restore WorldSlotIndex, WorldDeadlineScheduler, WorldThetaRegistry, condition providers, and ledgers.
    _restore_slot_index(world._slot_index, snap.slot_index_snap)
    _restore_scheduler(world._scheduler, snap.scheduler_snap)
    world._theta.restore(snap.theta_snap)
    world._ambient_conditions = snap.ambient_conditions
    world._slot_conditions.clear()
    world._slot_conditions.update(snap.slot_conditions)
    world._device_conditions.clear()
    world._device_conditions.update(snap.device_conditions)
    del world._public_receipts[snap.public_receipts_len:]
    del world._host_transactions[snap.host_transactions_len:]
    world._carrier_seq = snap.carrier_seq

    # 7. Reconcile any host rollback/re-seat failures or unobserved slots against physical facts.
    reconcile_world_after_host_rollback(world, snap, host_ctx)


@contextmanager
def world_transaction(world: Any):
    """Context manager guaranteeing atomic rollback of all unpublished world increments on error."""
    snap = capture_world_snapshot(world)
    try:
        yield snap
    except BaseException:
        restore_world_snapshot(world, snap)
        raise
    else:
        if world._lineage is not None:
            world._lineage.pending = None


# ------------------------------------------------------------------ liquid pre-check helpers


def _check_carrier_accessible_for_liquid(world: Any, carrier_id: str, *, role: str) -> tuple[Carrier, SlotKey]:
    """Strictly public pre-check: carrier exists, is OCCUPIED, and its host slot is publicly accessible."""
    rec = world._slot_index.carrier_record(carrier_id)
    if rec.state != OCCUPIED or rec.slot is None:
        if rec.state == "in_transit":
            raise SlotError(
                "DeviceBusy",
                f"Carrier {rec.carrier_id!r} ({role}) is currently in transit and cannot be pipetted",
                "wait for the active transfer to finish before liquid handling",
            )
        raise SlotError(
            "CommandRejected",
            f"Carrier {rec.carrier_id!r} ({role}) is in state {rec.state!r} and must be confirmed before liquid handling",
            "confirm the carrier slot before liquid handling",
        )
    slot = rec.slot
    carrier = world._carriers[rec.carrier_id]
    dev_rec = world._device_records.get(slot[0])
    if dev_rec is not None:
        cap = dev_rec.capabilities.get(slot[1])
        if cap is None:
            raise DeviceFault(
                "PositionUnknown",
                f"{slot[0]} has no slot {slot[1]!r}",
                f"use one of {', '.join(dev_rec.capabilities)}",
            )
        pub = world._validated_device_public_view(slot[0], dev_rec.device)
        state = pub.get("state")
        if state == "faulted":
            raise DeviceFault(
                "DeviceFaulted",
                f"{slot[0]} is faulted and cannot access carrier {carrier.id} at {slot[1]}",
                "recover the device before liquid handling",
            )
        if state == "running" and not cap.allow_while_running:
            raise DeviceFault(
                "DeviceBusy",
                f"{slot[0]} is running and {slot[1]} does not allow access while running",
                "wait for the active job to finish or stop before liquid handling",
            )
        if cap.require_access_open and pub.get(cap.access_field) is not True:
            raise DeviceFault(
                "DoorClosed",
                f"{slot[0]} requires {cap.access_field}=True before accessing {slot[1]}",
                "open device access before liquid handling",
            )
    return carrier, slot


def _check_well_declared(carrier: Carrier, well_name: object, *, role: str) -> str:
    name = _check_nonempty_str(well_name, name=f"{role}_well")
    if name not in carrier.format_spec.well_names:
        raise ValueError(
            f"Well {name!r} is not declared for carrier {carrier.id!r} format {carrier.format!r}"
        )
    return name


def _clean_agent_label(label: object) -> str | None:
    if label is None or label == "":
        return None
    if not isinstance(label, str) or label != label.strip():
        raise ValueError("label must be a non-empty string without surrounding whitespace, or empty/None")
    if lin.SAMPLE_ID.fullmatch(label):
        raise ValueError("agent sample label cannot look like an internal sample_id")
    return label


def _record_transferred_receipts(
    log: lin.LineageLog,
    event_seq: int,
    sample_id: str,
    *,
    dye_nmol: float,
    components: Mapping[str, ss.ComponentState],
    reference_well: Well,
) -> None:
    if components:
        lin.record_component_mapping_receipts(
            log,
            event_seq,
            sample_id,
            "transferred",
            components,
            reference_well=reference_well,
        )
    if dye_nmol > 0.0:
        log.record_component_receipt(
            event_seq,
            sample_id,
            "transferred",
            ss.DYE,
            ss.component_type(ss.DYE).unit,
            dye_nmol,
        )


def _split_well_portion(
    well: Well,
    draw_ul: float,
) -> tuple[Well, float, float, ss.FrozenMap, float]:
    """Split ``draw_ul`` out of the drawable liquid column while keeping wall droplets intact.

    Wall droplets (``well.droplet_ul``) remain in the non-drawable liquid phase inside the
    source well, conserving total volume, dye, and components without violating
    ``droplet_ul <= volume_ul``.

    Returns ``(remaining_well, drawn_ul, taken_dye_nmol, taken_components, source_temp_or_none)``.
    """
    total_ul = well.volume_ul
    droplet_ul = getattr(well, "droplet_ul", 0.0)
    accessible_ul = max(0.0, total_ul - droplet_ul)
    if total_ul <= 0.0 or accessible_ul <= 0.0 or draw_ul <= 0.0:
        return well, 0.0, 0.0, ss.EMPTY, well.temperature_c
    drawn_ul = min(draw_ul, accessible_ul)
    full_drain = droplet_ul == 0.0 and drawn_ul >= total_ul
    fraction = 1.0 if full_drain else min(1.0, drawn_ul / total_ul)
    kept_comps, taken_comps = ss.split(well.components, fraction)
    taken_dye = well.dye_nmol if full_drain else (well.dye_nmol * fraction)
    kept_dye = 0.0 if full_drain else max(0.0, well.dye_nmol - taken_dye)
    rem_vol = 0.0 if full_drain else max(droplet_ul, total_ul - drawn_ul)
    remaining = ss.drained(
        well,
        volume_ul=rem_vol,
        dye_nmol=kept_dye,
        components=kept_comps,
    )
    return remaining, drawn_ul, taken_dye, taken_comps, well.temperature_c


def _apply_transfer_loss(
    drawn_ul: float,
    taken_dye: float,
    taken_comps: ss.FrozenMap,
    loss_ul: float,
) -> tuple[float, float, ss.FrozenMap, float]:
    """Apply transfer-path liquid loss (e.g., dead/evaporation loss) conserving solutes proportionally."""
    if drawn_ul <= 0.0 or loss_ul <= 0.0:
        return drawn_ul, taken_dye, taken_comps, 0.0
    effective_loss = min(drawn_ul, loss_ul)
    delivered_ul = max(0.0, drawn_ul - effective_loss)
    if delivered_ul <= 0.0:
        return 0.0, 0.0, ss.EMPTY, effective_loss
    keep_fraction = delivered_ul / drawn_ul
    kept_comps, _ = ss.split(taken_comps, 1.0 - keep_fraction)
    delivered_dye = taken_dye * keep_fraction
    return delivered_ul, delivered_dye, kept_comps, effective_loss


def _combine_into_well(
    base_well: Well,
    *,
    added_ul: float,
    added_dye_nmol: float,
    added_components: ss.FrozenMap,
    added_temp_c: float | None,
    well_capacity_ul: float,
) -> tuple[Well, float, float, float]:
    """Merge an incoming portion into ``base_well``, capping overflow cleanly if needed.

    Returns ``(new_well, overflow_ul, final_retained_ul, final_added_ul)``.
    """
    retained_ul = base_well.volume_ul
    total_ul = retained_ul + added_ul
    combined_dye = base_well.dye_nmol + added_dye_nmol
    combined_comps = ss.combine(base_well.components, added_components)
    mixed_temp = ss.mix_temperature(retained_ul, base_well.temperature_c, added_ul, added_temp_c)

    if total_ul <= well_capacity_ul:
        new_well = ss.drained(
            base_well,
            volume_ul=total_ul,
            dye_nmol=combined_dye,
            components=combined_comps,
            temperature_c=mixed_temp,
        )
        return new_well, 0.0, retained_ul, added_ul

    overflow_ul = total_ul - well_capacity_ul
    keep_fraction = well_capacity_ul / total_ul
    kept_comps, _ = ss.split(combined_comps, 1.0 - keep_fraction)
    kept_dye = combined_dye * keep_fraction
    final_retained = retained_ul * keep_fraction
    final_added = added_ul * keep_fraction
    new_well = ss.drained(
        base_well,
        volume_ul=well_capacity_ul,
        dye_nmol=kept_dye,
        components=kept_comps,
        temperature_c=mixed_temp,
    )
    return new_well, overflow_ul, final_retained, final_added


def _validate_exchange_volumes_preflight(
    exchange_volumes: Any,
    *,
    max_capacity_ul: float,
) -> tuple[float, float] | None:
    """Validate public syntax and static capacity bounds for explicit ``exchange_volumes`` before time advance."""
    if exchange_volumes is None:
        return None
    if isinstance(exchange_volumes, (str, bytes)):
        raise ValueError("invalid exchange_volumes: must be a 2-tuple of (retained_ul, added_ul)")
    try:
        items = tuple(exchange_volumes)
    except TypeError as exc:
        raise ValueError("invalid exchange_volumes: must be a 2-tuple of (retained_ul, added_ul)") from exc
    if len(items) != 2:
        raise ValueError("invalid exchange_volumes: must contain exactly (retained_ul, added_ul)")
    retained_raw, added_raw = items
    if (
        isinstance(retained_raw, bool)
        or isinstance(added_raw, bool)
        or not isinstance(retained_raw, (int, float))
        or not isinstance(added_raw, (int, float))
    ):
        raise ValueError("invalid exchange_volumes: retained_ul and added_ul must be real numbers")
    retained_ul = float(retained_raw)
    added_ul = float(added_raw)
    if not (isfinite(retained_ul) and isfinite(added_ul)) or retained_ul < 0.0 or added_ul < 0.0:
        raise ValueError("invalid exchange_volumes: retained_ul and added_ul must be finite and nonnegative")
    if (
        retained_ul > max_capacity_ul + 1e-6
        or added_ul > max_capacity_ul + 1e-6
        or (retained_ul + added_ul) > max_capacity_ul + 1e-6
    ):
        raise ValueError(
            f"invalid exchange_volumes: ({retained_ul}, {added_ul}) exceeds destination well capacity ({max_capacity_ul} uL)"
        )
    return (retained_ul, added_ul)


def _ensure_nonempty_exchange_pair(
    exchange_volumes: tuple[float, float] | None,
    *,
    computed_retained: float,
    computed_added: float,
) -> tuple[float, float]:
    if exchange_volumes is None:
        return (computed_retained, computed_added)
    return exchange_volumes


def _normalize_public_params(params: Mapping[str, Any] | None) -> tuple[tuple[str, Any], ...]:
    if params is None:
        return ()
    if not isinstance(params, Mapping):
        raise TypeError("params must be a mapping or None")
    copied = _copy_plain_public_value(params, path="params")
    return tuple(sorted(copied.items()))


def _validate_aspirate_height_value(
    aspirate_height_mm: object,
    *,
    frozen_params: tuple[tuple[str, Any], ...],
) -> float | None:
    """Validate public syntax of ``aspirate_height_mm`` without peeking at hidden well contents."""
    if aspirate_height_mm is None:
        return None
    checked = _check_nonnegative_finite(aspirate_height_mm, name="aspirate_height_mm")
    for key, val in frozen_params:
        if key == "aspirate_height_mm":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not isfinite(val) or float(val) != checked:
                raise ValueError("params['aspirate_height_mm'] conflicts with aspirate_height_mm")
    return checked


# ------------------------------------------------------------------ transfer_liquid


def execute_transfer_liquid(
    world: Any,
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
    """Execute a pure-water / inert-dye well-to-well transfer or same-well liquid exchange.

    Public pre-checks inspect ONLY observable carrier state, device interlocks, declared well
    names, and static format capacities (zero pre-check oracle on hidden well liquid volumes).
    If ``src == dst``, ``remove_volume_ul > 0`` performs a same-well remove-and-refill exchange
    with fresh water (and optional ``add_dye_nmol``) while declaring ``(retained_ul, added_ul)``
    to ``UnifiedLabClock.commit_settlements``.
    """
    # 1. Public pre-checks (ZERO mutation, ZERO time advance, ZERO peeking at Well contents).
    instrument_name = _check_nonempty_str(instrument, name="instrument")
    cmd_volume_ul = _check_positive_finite(volume_ul, name="volume_ul")
    dur_s = _check_nonnegative_finite(duration_s, name="duration_s")
    dur_us = seconds_to_us(dur_s, name="duration_s")
    if world.time_us + dur_us > MAX_TIME_US:
        raise ValueError(f"duration_s ({dur_s}) exceeds MAX_TIME_US from {world.time_s} s")
    eff_volume_ul = (
        cmd_volume_ul if actual_volume_ul is None else _check_nonnegative_finite(actual_volume_ul, name="actual_volume_ul")
    )
    eff_loss_ul = _check_nonnegative_finite(loss_ul, name="loss_ul")
    cmd_remove_ul = _check_nonnegative_finite(remove_volume_ul, name="remove_volume_ul")
    eff_remove_ul = (
        cmd_remove_ul
        if actual_remove_volume_ul is None
        else _check_nonnegative_finite(actual_remove_volume_ul, name="actual_remove_volume_ul")
    )
    fresh_dye_nmol = _check_nonnegative_finite(add_dye_nmol, name="add_dye_nmol")
    clean_label = _clean_agent_label(label)
    frozen_params = _normalize_public_params(params)
    checked_height_mm = _validate_aspirate_height_value(aspirate_height_mm, frozen_params=frozen_params)
    if _after_receipt_hook is not None and not callable(_after_receipt_hook):
        raise TypeError("_after_receipt_hook must be callable or None")

    src_carrier, _ = _check_carrier_accessible_for_liquid(world, src_carrier_id, role="source")
    dst_carrier, _ = _check_carrier_accessible_for_liquid(world, dst_carrier_id, role="target")
    src_w = _check_well_declared(src_carrier, src_well, role="source")
    dst_w = _check_well_declared(dst_carrier, dst_well, role="target")
    src_area_mm2 = (
        require_well_area_mm2(src_carrier, operation="depth-dependent aspiration")
        if checked_height_mm is not None
        else None
    )

    same_well = src_carrier.id == dst_carrier.id and src_w == dst_w
    if same_well and cmd_remove_ul <= 0.0:
        raise SlotError(
            "CommandRejected",
            f"Self-transfer on {src_carrier.id}:{src_w} requires positive remove_volume_ul for exchange",
            "specify a distinct destination well or pass remove_volume_ul > 0 for same-well exchange",
        )
    if not same_well and fresh_dye_nmol > 0.0:
        raise ValueError("add_dye_nmol is only supported for same-well fresh refill exchanges")
    if cmd_volume_ul > dst_carrier.well_capacity_ul:
        raise ValueError(
            f"Commanded volume_ul ({cmd_volume_ul}) exceeds destination capacity ({dst_carrier.well_capacity_ul} uL)"
        )
    if cmd_remove_ul > dst_carrier.well_capacity_ul:
        raise ValueError(
            f"Commanded remove_volume_ul ({cmd_remove_ul}) exceeds destination capacity ({dst_carrier.well_capacity_ul} uL)"
        )
    checked_exchange_volumes = _validate_exchange_volumes_preflight(
        exchange_volumes,
        max_capacity_ul=dst_carrier.well_capacity_ul,
    )

    # 2. Accepted time advancement (any intermediate public deadlines settle and publish BEFORE commit).
    settled_before_end: tuple[SettlementEvent, ...] = ()
    if dur_us > 0:
        adv_report = world.advance_by_us(dur_us)
        settled_before_end = adv_report.settled
        # Re-verify public accessibility if intermediate deadline jobs changed device/carrier state.
        src_carrier, _ = _check_carrier_accessible_for_liquid(world, src_carrier.id, role="source")
        dst_carrier, _ = _check_carrier_accessible_for_liquid(world, dst_carrier.id, role="target")
        if checked_height_mm is not None:
            src_area_mm2 = require_well_area_mm2(src_carrier, operation="depth-dependent aspiration")

    # 3. Atomic commit transaction at world.time_s (rolls back ONLY this unpublished increment on error).
    tx_snap = capture_world_snapshot(world)
    try:
        clock = world._clock
        log = world._lineage
        now_s = world.time_s
        now_us = world.time_us

        if same_well:
            if src_w not in src_carrier.plate.wells:
                src_carrier.plate.wells[src_w] = Well(0.0, 0.0)
            settled_well = clock.settle_wells(src_carrier.plate, (src_w,))[src_w]

            if checked_height_mm is None:
                retained_well, removed_ul, _, _, _ = _split_well_portion(settled_well, eff_remove_ul)
                short_draw = removed_ul < eff_remove_ul - 1e-12
            else:
                retained_well, removed_ul, _, _, _ = lm.draw_inert_depth(
                    settled_well,
                    eff_remove_ul,
                    aspirate_height_mm=checked_height_mm,
                    well_area_mm2=src_area_mm2,
                    dead_volume=True,
                )
                short_draw = removed_ul < eff_remove_ul - 1e-12 or (eff_remove_ul > 0.0 and removed_ul == 0.0)
            added_ul = max(0.0, eff_volume_ul - min(eff_volume_ul, eff_loss_ul))
            transfer_loss_ul = min(eff_volume_ul, eff_loss_ul)
            new_well, overflow_ul, final_retained_ul, final_added_ul = _combine_into_well(
                retained_well,
                added_ul=added_ul,
                added_dye_nmol=fresh_dye_nmol,
                added_components=ss.EMPTY,
                added_temp_c=None,
                well_capacity_ul=dst_carrier.well_capacity_ul,
            )
            total_loss_ul = removed_ul + transfer_loss_ul + overflow_ul

            src_sample_id = ""
            target_sample_id = ""
            event_seq: int | None = None
            sample_label = ""
            ev_receipts: tuple[lin.ComponentReceipt, ...] = ()

            if log is not None:
                src_sample_id = lin.held(
                    log,
                    src_carrier.id,
                    src_w,
                    settled_well,
                    time_s=now_s,
                    origin="plate",
                    visible=log.agent_view,
                )
                refill_sample_id = log.new_node(origin="stock", visible=False)
                target_sample_id = log.new_node(
                    [src_sample_id],
                    label=clean_label,
                    visible=log.agent_view,
                )
                inputs_arg = [
                    (src_sample_id, settled_well.volume_ul),
                    (refill_sample_id, eff_volume_ul),
                ]
                outputs_arg = [(target_sample_id, (dst_carrier.id, dst_w), new_well.volume_ul)]
                ev_params = dict(frozen_params) | {"exchange": True, "remove_volume_ul": cmd_remove_ul}
                if checked_height_mm is not None:
                    ev_params["aspirate_height_mm"] = checked_height_mm
                ev = log.record(
                    "transfer",
                    instrument=instrument_name,
                    time_s=now_s,
                    inputs=inputs_arg,
                    outputs=outputs_arg,
                    params=ev_params,
                    set_volume_ul=cmd_volume_ul,
                    loss_ul=total_loss_ul,
                )
                event_seq = ev.seq
                new_well = lin.tag(new_well, target_sample_id)
                sample_label = log.label(target_sample_id) if log.agent_view else ""

            src_carrier.plate.wells[src_w] = new_well
            exch_decl = _ensure_nonempty_exchange_pair(
                checked_exchange_volumes,
                computed_retained=final_retained_ul,
                computed_added=final_added_ul,
            )
            clock.commit_settlements(src_carrier.plate, exchanges={src_w: exch_decl})

            if log is not None and event_seq is not None and target_sample_id and log.owns(target_sample_id):
                if src_sample_id and log.owns(src_sample_id) and (
                    retained_well.components or retained_well.dye_nmol > 0.0
                ):
                    lin.record_well_component_receipts(log, event_seq, src_sample_id, "source", retained_well)
                lin.record_well_component_receipts(log, event_seq, target_sample_id, "target", new_well)
                if fresh_dye_nmol > 0.0:
                    _record_transferred_receipts(
                        log,
                        event_seq,
                        target_sample_id,
                        dye_nmol=fresh_dye_nmol,
                        components=ss.EMPTY,
                        reference_well=new_well,
                    )
                ev_receipts = log.component_receipts(event_seq=event_seq)

            receipt = TransactionReceipt(
                op="transfer_liquid",
                status="completed",
                time_s=now_s,
                time_us=now_us,
                instrument=instrument_name,
                source=(src_carrier.id, src_w),
                target=(dst_carrier.id, dst_w),
                set_volume_ul=cmd_volume_ul,
                remove_volume_ul=cmd_remove_ul,
                aspirate_height_mm=checked_height_mm,
                sample_label=sample_label,
                params=frozen_params,
                actual_volume_ul=eff_volume_ul,
                delivered_volume_ul=added_ul,
                removed_volume_ul=removed_ul,
                retained_volume_ul=final_retained_ul,
                added_volume_ul=final_added_ul,
                loss_ul=total_loss_ul,
                overflow_loss_ul=overflow_ul,
                short_draw=short_draw,
                event_seq=event_seq,
                source_sample_id=src_sample_id,
                target_sample_id=target_sample_id,
                component_receipts=ev_receipts,
                settled_before_end=settled_before_end,
            )
        else:
            same_plate = src_carrier.plate is dst_carrier.plate
            if same_plate:
                if src_w not in src_carrier.plate.wells:
                    src_carrier.plate.wells[src_w] = Well(0.0, 0.0)
                if dst_w not in dst_carrier.plate.wells:
                    dst_carrier.plate.wells[dst_w] = Well(0.0, 0.0)
                settled_both = clock.settle_wells(src_carrier.plate, (src_w, dst_w))
                settled_src = settled_both[src_w]
                settled_dst = settled_both[dst_w]
            else:
                if src_w not in src_carrier.plate.wells:
                    src_carrier.plate.wells[src_w] = Well(0.0, 0.0)
                if dst_w not in dst_carrier.plate.wells:
                    dst_carrier.plate.wells[dst_w] = Well(0.0, 0.0)
                settled_src = clock.settle_wells(src_carrier.plate, (src_w,))[src_w]
                settled_dst = clock.settle_wells(dst_carrier.plate, (dst_w,))[dst_w]

            if checked_height_mm is None:
                remaining_src, drawn_ul, taken_dye, taken_comps, src_temp = _split_well_portion(
                    settled_src, eff_volume_ul
                )
                short_draw = drawn_ul < eff_volume_ul - 1e-12
            else:
                remaining_src, drawn_ul, taken_dye, taken_comps, _ = lm.draw_inert_depth(
                    settled_src,
                    eff_volume_ul,
                    aspirate_height_mm=checked_height_mm,
                    well_area_mm2=src_area_mm2,
                    dead_volume=True,
                )
                src_temp = settled_src.temperature_c
                short_draw = drawn_ul < eff_volume_ul - 1e-12 or (eff_volume_ul > 0.0 and drawn_ul == 0.0)
            delivered_ul, delivered_dye, delivered_comps, transfer_loss_ul = _apply_transfer_loss(
                drawn_ul, taken_dye, taken_comps, eff_loss_ul
            )

            removed_ul = 0.0
            dst_base = settled_dst
            if eff_remove_ul > 0.0:
                dst_base, removed_ul, _, _, _ = _split_well_portion(settled_dst, eff_remove_ul)

            had_retained = (
                dst_base.volume_ul > 0.0 or dst_base.dye_nmol > 0.0 or bool(dst_base.components)
            )
            new_dst, overflow_ul, final_retained_ul, final_added_ul = _combine_into_well(
                dst_base,
                added_ul=delivered_ul,
                added_dye_nmol=delivered_dye,
                added_components=delivered_comps,
                added_temp_c=src_temp,
                well_capacity_ul=dst_carrier.well_capacity_ul,
            )
            total_loss_ul = removed_ul + transfer_loss_ul + overflow_ul

            src_sample_id = ""
            target_sample_id = ""
            event_seq = None
            sample_label = ""
            ev_receipts = ()

            if log is not None:
                src_sample_id = lin.held(
                    log,
                    src_carrier.id,
                    src_w,
                    settled_src,
                    time_s=now_s,
                    origin="plate",
                    visible=log.agent_view,
                )
                carried_dst = getattr(settled_dst, "sample_id", "")
                existing_dst_id = carried_dst if log.owns(carried_dst) else log.at(dst_carrier.id, dst_w)
                if existing_dst_id:
                    dst_prev_id = existing_dst_id
                    parents = tuple(dict.fromkeys((dst_prev_id, src_sample_id)))
                    op_name = "merge" if len(parents) > 1 else "transfer"
                    inputs_arg = [(dst_prev_id, settled_dst.volume_ul), (src_sample_id, drawn_ul)]
                else:
                    has_hidden_dst = (
                        settled_dst.volume_ul > 0.0
                        or settled_dst.dye_nmol > 0.0
                        or bool(settled_dst.components)
                    )
                    if has_hidden_dst:
                        dst_prev_id = log.new_node(origin="plate", visible=False)
                        log.record(
                            "origin",
                            instrument="plate",
                            time_s=now_s,
                            outputs=[(dst_prev_id, (dst_carrier.id, dst_w), settled_dst.volume_ul)],
                        )
                        parents = (
                            tuple(dict.fromkeys((dst_prev_id, src_sample_id)))
                            if had_retained
                            else (src_sample_id,)
                        )
                        inputs_arg = [(dst_prev_id, settled_dst.volume_ul), (src_sample_id, drawn_ul)]
                    else:
                        dst_prev_id = ""
                        parents = (src_sample_id,)
                        inputs_arg = [(src_sample_id, drawn_ul)]
                    op_name = "transfer"

                target_sample_id = log.new_node(parents, label=clean_label, visible=log.agent_view)
                outputs_arg = [(target_sample_id, (dst_carrier.id, dst_w), new_dst.volume_ul)]
                ev_params = dict(frozen_params) | ({"remove_volume_ul": cmd_remove_ul} if cmd_remove_ul > 0 else {})
                if checked_height_mm is not None:
                    ev_params["aspirate_height_mm"] = checked_height_mm
                ev = log.record(
                    op_name,
                    instrument=instrument_name,
                    time_s=now_s,
                    inputs=inputs_arg,
                    outputs=outputs_arg,
                    params=ev_params,
                    set_volume_ul=cmd_volume_ul,
                    loss_ul=total_loss_ul,
                )
                event_seq = ev.seq

                sample_label = log.label(target_sample_id) if (target_sample_id and log.agent_view) else ""
                remaining_src = lin.tag(remaining_src, src_sample_id)
                log.place(src_sample_id, src_carrier.id, src_w)
                new_dst = lin.tag(new_dst, target_sample_id)

            src_carrier.plate.wells[src_w] = remaining_src
            dst_carrier.plate.wells[dst_w] = new_dst

            dst_exchanges = None
            if eff_remove_ul > 0.0 or checked_exchange_volumes is not None:
                exch_pair = _ensure_nonempty_exchange_pair(
                    checked_exchange_volumes,
                    computed_retained=final_retained_ul,
                    computed_added=final_added_ul,
                )
                dst_exchanges = {dst_w: exch_pair}

            if same_plate:
                clock.commit_settlements(src_carrier.plate, exchanges=dst_exchanges)
            else:
                clock.commit_settlements(src_carrier.plate)
                clock.commit_settlements(dst_carrier.plate, exchanges=dst_exchanges)

            if log is not None and event_seq is not None:
                if src_sample_id and log.owns(src_sample_id) and (
                    remaining_src.components or remaining_src.dye_nmol > 0.0
                ):
                    lin.record_well_component_receipts(log, event_seq, src_sample_id, "source", remaining_src)
                if target_sample_id and log.owns(target_sample_id):
                    lin.record_well_component_receipts(log, event_seq, target_sample_id, "target", new_dst)
                    if delivered_ul > 0.0:
                        _record_transferred_receipts(
                            log,
                            event_seq,
                            target_sample_id,
                            dye_nmol=delivered_dye,
                            components=delivered_comps,
                            reference_well=new_dst,
                        )
                ev_receipts = log.component_receipts(event_seq=event_seq)

            receipt = TransactionReceipt(
                op="transfer_liquid",
                status="completed",
                time_s=now_s,
                time_us=now_us,
                instrument=instrument_name,
                source=(src_carrier.id, src_w),
                target=(dst_carrier.id, dst_w),
                set_volume_ul=cmd_volume_ul,
                remove_volume_ul=cmd_remove_ul,
                aspirate_height_mm=checked_height_mm,
                sample_label=sample_label,
                params=frozen_params,
                actual_volume_ul=drawn_ul,
                delivered_volume_ul=delivered_ul,
                removed_volume_ul=removed_ul,
                retained_volume_ul=final_retained_ul,
                added_volume_ul=final_added_ul,
                loss_ul=total_loss_ul,
                overflow_loss_ul=overflow_ul,
                short_draw=short_draw,
                event_seq=event_seq,
                source_sample_id=src_sample_id,
                target_sample_id=target_sample_id,
                component_receipts=ev_receipts,
                settled_before_end=settled_before_end,
            )

        if _after_receipt_hook is not None:
            _after_receipt_hook(receipt.truth())

        world._public_receipts.append(receipt.inspect())
        world._host_transactions.append(receipt.truth())
        if log is not None:
            log.pending = None
        return receipt
    except BaseException:
        restore_world_snapshot(world, tx_snap)
        raise


# ------------------------------------------------------------------ aliquot


def execute_aliquot(
    world: Any,
    src_carrier_id: str,
    src_well: str,
    volume_ul: float,
    target_format: str | CarrierFormat,
    target_slot: SlotKey,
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
    """Create and seat a new target ``Carrier`` and atomically aliquot liquid into it.

    Public pre-checks verify source accessibility, declared format/well/capacity, unique target ID,
    target slot availability, and target device load guards WITHOUT peeking at hidden source well
    volumes. On any internal commit error, only this unpublished transaction is rolled back.
    """
    from labdojo.simulator.lab_world import CarrierDescriptor, UNREGISTERED_LOCATION

    # 1. Public pre-checks (ZERO mutation, ZERO time advance, ZERO peeking at Well contents).
    instrument_name = _check_nonempty_str(instrument, name="instrument")
    cmd_volume_ul = _check_positive_finite(volume_ul, name="volume_ul")
    dur_s = _check_nonnegative_finite(duration_s, name="duration_s")
    dur_us = seconds_to_us(dur_s, name="duration_s")
    if world.time_us + dur_us > MAX_TIME_US:
        raise ValueError(f"duration_s ({dur_s}) exceeds MAX_TIME_US from {world.time_s} s")
    eff_volume_ul = (
        cmd_volume_ul if actual_volume_ul is None else _check_nonnegative_finite(actual_volume_ul, name="actual_volume_ul")
    )
    eff_loss_ul = _check_nonnegative_finite(loss_ul, name="loss_ul")
    if not isinstance(label, str):
        raise TypeError("label must be a string")
    clean_node_label = _clean_agent_label(label)
    frozen_params = _normalize_public_params(params)
    checked_height_mm = _validate_aspirate_height_value(aspirate_height_mm, frozen_params=frozen_params)
    if _after_receipt_hook is not None and not callable(_after_receipt_hook):
        raise TypeError("_after_receipt_hook must be callable or None")

    spec = carrier_format(target_format)
    if spec.well_count <= 0:
        raise ValueError(f"Target format {spec.name!r} has no wells and cannot receive liquid aliquots")
    dst_w = spec.well_names[0] if target_well is None else _check_nonempty_str(target_well, name="target_well")
    if dst_w not in spec.well_names:
        raise ValueError(f"Well {dst_w!r} is not declared for target format {spec.name!r}")

    eff_capacity = (
        spec.well_capacity_ul
        if well_capacity_ul is None
        else _check_positive_finite(well_capacity_ul, name="well_capacity_ul")
    )
    if eff_capacity > spec.well_capacity_ul:
        raise ValueError(
            f"well_capacity_ul ({eff_capacity}) exceeds format {spec.name!r} maximum ({spec.well_capacity_ul} uL)"
        )
    if cmd_volume_ul > eff_capacity:
        raise ValueError(f"Commanded volume_ul ({cmd_volume_ul}) exceeds {spec.name!r} capacity ({eff_capacity} uL)")

    src_carrier, _ = _check_carrier_accessible_for_liquid(world, src_carrier_id, role="source")
    src_w = _check_well_declared(src_carrier, src_well, role="source")
    src_area_mm2 = (
        require_well_area_mm2(src_carrier, operation="depth-dependent aspiration")
        if checked_height_mm is not None
        else None
    )

    if target_id is None:
        candidate_seq = world._carrier_seq + 1
        while True:
            resolved_target_id = f"{spec.name}-{candidate_seq}"
            if not world.has_carrier(resolved_target_id):
                break
            candidate_seq += 1
        next_carrier_seq: int | None = candidate_seq
    else:
        resolved_target_id = _check_nonempty_str(target_id, name="target_id")
        next_carrier_seq = None

    # Validate target slot availability and device load guard BEFORE advancing time or mutating anything.
    world._slot_index.check_register_carrier(resolved_target_id, target_slot)
    preview_carrier = Carrier.from_format(
        resolved_target_id,
        spec,
        wells={dst_w: Well(0.0, 0.0)},
        well_capacity_ul=eff_capacity,
        seal=seal,
        label=label,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )
    preview_desc = CarrierDescriptor.from_carrier(preview_carrier)
    prepared_lot = world._theta.prepare_carrier_lot_binding(
        resolved_target_id,
        preview_carrier._hidden_meta,
        lot_id=lot_id,
        consumable_specs=consumable_specs,
        consumable_drifts=consumable_drifts,
        consumable_overrides=consumable_overrides,
        consumable_faults=consumable_faults,
    )
    if target_slot[0] in world._device_records:
        world._slot_index._run_guard(
            world._run_device_load_guard, target_slot[0], target_slot[1], preview_desc
        )

    # 2. Accepted time advancement (any intermediate public deadlines settle and publish BEFORE commit).
    settled_before_end: tuple[SettlementEvent, ...] = ()
    if dur_us > 0:
        adv_report = world.advance_by_us(dur_us)
        settled_before_end = adv_report.settled
        src_carrier, _ = _check_carrier_accessible_for_liquid(world, src_carrier.id, role="source")
        if checked_height_mm is not None:
            src_area_mm2 = require_well_area_mm2(src_carrier, operation="depth-dependent aspiration")
        world._slot_index.check_register_carrier(resolved_target_id, target_slot)
        prepared_lot = world._theta.prepare_carrier_lot_binding(
            resolved_target_id,
            preview_carrier._hidden_meta,
            lot_id=lot_id,
            consumable_specs=consumable_specs,
            consumable_drifts=consumable_drifts,
            consumable_overrides=consumable_overrides,
            consumable_faults=consumable_faults,
        )
        if target_slot[0] in world._device_records:
            world._slot_index._run_guard(
                world._run_device_load_guard, target_slot[0], target_slot[1], preview_desc
            )

    # 3. Atomic commit transaction at world.time_s.
    from labdojo.simulator.lab_world import _sanitize_public_device_error

    tx_snap = capture_world_snapshot(world)
    new_carrier: Carrier | None = None
    placed_hosts: list[tuple[Any, str, str]] = []
    host_place_error: BaseException | None = None
    try:
        clock = world._clock
        log = world._lineage
        now_s = world.time_s
        now_us = world.time_us

        if src_w not in src_carrier.plate.wells:
            src_carrier.plate.wells[src_w] = Well(0.0, 0.0)
        settled_src = clock.settle_wells(src_carrier.plate, (src_w,))[src_w]

        if checked_height_mm is None:
            remaining_src, drawn_ul, taken_dye, taken_comps, src_temp = _split_well_portion(settled_src, eff_volume_ul)
            short_draw = drawn_ul < eff_volume_ul - 1e-12
        else:
            remaining_src, drawn_ul, taken_dye, taken_comps, _ = lm.draw_inert_depth(
                settled_src,
                eff_volume_ul,
                aspirate_height_mm=checked_height_mm,
                well_area_mm2=src_area_mm2,
                dead_volume=True,
            )
            src_temp = settled_src.temperature_c
            short_draw = drawn_ul < eff_volume_ul - 1e-12 or (eff_volume_ul > 0.0 and drawn_ul == 0.0)
        delivered_ul, delivered_dye, delivered_comps, transfer_loss_ul = _apply_transfer_loss(
            drawn_ul, taken_dye, taken_comps, eff_loss_ul
        )

        new_carrier = preview_carrier
        if next_carrier_seq is not None:
            world._carrier_seq = next_carrier_seq

        dst_initial = new_carrier.plate.wells[dst_w]
        new_dst, overflow_ul, final_retained_ul, final_added_ul = _combine_into_well(
            dst_initial,
            added_ul=delivered_ul,
            added_dye_nmol=delivered_dye,
            added_components=delivered_comps,
            added_temp_c=src_temp,
            well_capacity_ul=eff_capacity,
        )
        total_loss_ul = transfer_loss_ul + overflow_ul

        # Seat new carrier in WorldSlotIndex, CarrierHost (if any), World tables, and UnifiedLabClock.
        rec = world._slot_index.register_carrier(new_carrier.id, target_slot)
        dev_rec = world._device_records.get(target_slot[0])
        if dev_rec is not None and dev_rec.is_carrier_host:
            placed_hosts.append((dev_rec, target_slot[1], new_carrier.id))
            try:
                dev_rec.device.place(target_slot[1], preview_desc)
            except Exception as place_exc:
                host_place_error = place_exc
                raise
        world._carriers[new_carrier.id] = new_carrier
        world._plate_refs[new_carrier.id] = new_carrier.plate
        new_carrier._set_location(rec.projected_location)
        world._theta.commit_carrier_lot_binding(new_carrier, prepared_lot)
        clock.track(new_carrier.plate, world._conditions_provider_for_slot(target_slot))
        clock.settle_wells(new_carrier.plate, (dst_w,))

        src_sample_id = ""
        target_sample_id = ""
        event_seq: int | None = None
        sample_label = ""
        ev_receipts: tuple[lin.ComponentReceipt, ...] = ()

        if log is not None:
            src_sample_id = lin.held(
                log,
                src_carrier.id,
                src_w,
                settled_src,
                time_s=now_s,
                origin="plate",
                visible=log.agent_view,
            )
            target_sample_id = log.new_node(
                [src_sample_id],
                label=clean_node_label,
                visible=log.agent_view,
            )
            ev_params = dict(frozen_params) | {"format": spec.name}
            if checked_height_mm is not None:
                ev_params["aspirate_height_mm"] = checked_height_mm
            outputs_arg = [(target_sample_id, (new_carrier.id, dst_w), new_dst.volume_ul)]
            ev = log.record(
                "aliquot",
                instrument=instrument_name,
                time_s=now_s,
                inputs=[(src_sample_id, drawn_ul)],
                outputs=outputs_arg,
                params=ev_params,
                set_volume_ul=cmd_volume_ul,
                loss_ul=total_loss_ul,
            )
            event_seq = ev.seq
            sample_label = log.label(target_sample_id) if log.agent_view else ""
            remaining_src = lin.tag(remaining_src, src_sample_id)
            log.place(src_sample_id, src_carrier.id, src_w)
            new_dst = lin.tag(new_dst, target_sample_id)

        src_carrier.plate.wells[src_w] = remaining_src
        new_carrier.plate.wells[dst_w] = new_dst
        clock.commit_settlements(src_carrier.plate)
        clock.commit_settlements(new_carrier.plate)

        if log is not None and event_seq is not None:
            if src_sample_id and log.owns(src_sample_id) and (
                remaining_src.components or remaining_src.dye_nmol > 0.0
            ):
                lin.record_well_component_receipts(log, event_seq, src_sample_id, "source", remaining_src)
            if target_sample_id and log.owns(target_sample_id):
                lin.record_well_component_receipts(log, event_seq, target_sample_id, "target", new_dst)
                if delivered_ul > 0.0:
                    _record_transferred_receipts(
                        log,
                        event_seq,
                        target_sample_id,
                        dye_nmol=delivered_dye,
                        components=delivered_comps,
                        reference_well=new_dst,
                    )
            ev_receipts = log.component_receipts(event_seq=event_seq)

        receipt = TransactionReceipt(
            op="aliquot",
            status="completed",
            time_s=now_s,
            time_us=now_us,
            instrument=instrument_name,
            source=(src_carrier.id, src_w),
            target=(new_carrier.id, dst_w),
            set_volume_ul=cmd_volume_ul,
            aspirate_height_mm=checked_height_mm,
            target_carrier_id=new_carrier.id,
            target_format=spec.name,
            target_slot=target_slot,
            sample_label=sample_label,
            params=frozen_params,
            actual_volume_ul=drawn_ul,
            delivered_volume_ul=delivered_ul,
            retained_volume_ul=final_retained_ul,
            added_volume_ul=final_added_ul,
            loss_ul=total_loss_ul,
            overflow_loss_ul=overflow_ul,
            short_draw=short_draw,
            event_seq=event_seq,
            source_sample_id=src_sample_id,
            target_sample_id=target_sample_id,
            component_receipts=ev_receipts,
            settled_before_end=settled_before_end,
        )

        if _after_receipt_hook is not None:
            _after_receipt_hook(receipt.truth())

        world._public_receipts.append(receipt.inspect())
        world._host_transactions.append(receipt.truth())
        if log is not None:
            log.pending = None
        return receipt
    except BaseException:
        aborted = (new_carrier,) if new_carrier is not None else ()
        restore_world_snapshot(
            world,
            tx_snap,
            aborted_new_carriers=aborted,
            placed_new_hosts=placed_hosts,
            unregistered_location=UNREGISTERED_LOCATION,
        )
        if host_place_error is None:
            raise
    uncertain_slots: tuple[SlotKey, ...] = ()
    if new_carrier is not None and world.has_carrier(new_carrier.id):
        uncertain_slots = world.carrier_record(new_carrier.id).candidate_slots
    raise _sanitize_public_device_error(
        host_place_error,
        op="aliquot",
        carrier_id=resolved_target_id,
        slot=target_slot,
        uncertain_slots=uncertain_slots,
    )


from labdojo.simulator.world_batch_transfer import (
    BatchTransferReceipt,
    execute_transfer_plate_batch,
)


__all__ = [
    "BatchTransferReceipt",
    "DECLARED_WORLD_ERRORS",
    "TransactionReceipt",
    "WorldTransactionSnapshot",
    "capture_world_snapshot",
    "execute_aliquot",
    "execute_transfer_liquid",
    "execute_transfer_plate_batch",
    "public_error_receipt",
    "restore_world_snapshot",
    "world_transaction",
]
