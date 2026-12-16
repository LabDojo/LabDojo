"""Exclusive world-level slot occupancy, carrier location, and transfer reservation index (Phase 2.1).

This module intentionally depends only on the Python standard library and
``labdojo.simulator.station_protocol`` so ``LabWorld`` can integrate it without
import side effects, clock coupling, or sample-state coupling.

Core invariants:
1. Every registered carrier is in strictly one of three states:
   - ``occupied``: seated at exactly one registered slot.
   - ``in_transit``: owned by one active transfer locking its source slot and
     reserving its destination slot (a reservation is NOT occupancy).
   - ``uncertain``: mid-flight placement could not be confirmed; candidate
     slot(s) remain protected against other carriers until explicitly confirmed.
2. Every registered slot has at most one active owner/lock at any time
   (occupancy, destination reservation, in-flight source lock, uncertain lock, or
   persistent host-slot block).
3. Transfers lock only the involved carrier and slots; disjoint transfers
   proceed concurrently without blocking each other.
4. Late or duplicate terminal receipts never double-commit or overwrite a
   finalized transfer state.
5. Every mutating entry accepts an optional ``guard`` callable (and pairs with
   read-only ``check_*`` pre-validators) so ``LabWorld`` can run device door,
   format, and load/unload interlocks before any state change; any refusal or
   guard exception leaves zero partial writes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from labdojo.simulator.station_protocol import DeviceFault


SlotKey = tuple[str, str]

OCCUPIED: Literal["occupied"] = "occupied"
IN_TRANSIT: Literal["in_transit"] = "in_transit"
UNCERTAIN: Literal["uncertain"] = "uncertain"
CARRIER_STATES: tuple[str, ...] = (OCCUPIED, IN_TRANSIT, UNCERTAIN)

TRANSFER_IN_TRANSIT: Literal["in_transit"] = "in_transit"
TRANSFER_COMPLETED: Literal["completed"] = "completed"
TRANSFER_CANCELLED: Literal["cancelled"] = "cancelled"
TRANSFER_UNCERTAIN: Literal["uncertain"] = "uncertain"
TRANSFER_STATES: tuple[str, ...] = (
    TRANSFER_IN_TRANSIT,
    TRANSFER_COMPLETED,
    TRANSFER_CANCELLED,
    TRANSFER_UNCERTAIN,
)

SLOT_ERRORS: dict[str, str] = {
    "PositionOccupied": "The slot already holds a carrier, active reservation, unconfirmed carrier lock, or host block.",
    "CarrierMissing": "The carrier is not registered or is not seated at the expected slot.",
    "DeviceBusy": "The carrier or slot is currently locked by an in-flight transfer.",
    "CommandRejected": "The slot or carrier operation is not permitted in the current state.",
}


class SlotError(DeviceFault):
    """Station-aligned slot and carrier location refusal with a declared error_id."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in SLOT_ERRORS:
            raise AssertionError(f"undeclared slot error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def normalize_slot(slot: object) -> SlotKey:
    """Validate and return a canonical ``(device_id, slot_id)`` slot key."""
    if not isinstance(slot, tuple) or len(slot) != 2:
        raise ValueError("slot must be a 2-tuple of (device_id, slot_id)")
    device_id = _check_nonempty_str(slot[0], name="device_id")
    slot_id = _check_nonempty_str(slot[1], name="slot_id")
    return (device_id, slot_id)


def _format_slot(slot: SlotKey) -> str:
    return f"{slot[0]}.{slot[1]}"


@dataclass(frozen=True)
class CarrierRecord:
    """Immutable view of a registered carrier's authoritative location state."""

    carrier_id: str
    state: Literal["occupied", "in_transit", "uncertain"]
    slot: SlotKey | None = None
    transfer_id: str | None = None
    source_slot: SlotKey | None = None
    target_slot: SlotKey | None = None
    candidate_slots: tuple[SlotKey, ...] = ()
    reason: str = ""

    @property
    def projected_location(self) -> tuple[str, str | None]:
        """Return a 2-tuple compatible with ``labware.Carrier._set_location``."""
        if self.state == OCCUPIED and self.slot is not None:
            return self.slot
        if self.state == IN_TRANSIT:
            return (IN_TRANSIT, self.transfer_id)
        return (UNCERTAIN, self.transfer_id)


@dataclass(frozen=True)
class TransferPlan:
    """Validated, pre-mutation transfer plan passed to world-layer interlock guards."""

    transfer_id: str
    carrier_id: str
    source_slot: SlotKey
    target_slot: SlotKey


@dataclass(frozen=True)
class TransferRecord:
    """Immutable record of an active or terminal transfer."""

    transfer_id: str
    carrier_id: str
    source_slot: SlotKey
    target_slot: SlotKey
    status: Literal["in_transit", "completed", "cancelled", "uncertain"]
    reason: str = ""
    candidate_slots: tuple[SlotKey, ...] = ()
    resolved_slot: SlotKey | None = None


@dataclass(frozen=True)
class TransferReceipt:
    """Result of a terminal receipt transition, distinguishing applied vs duplicate/stale."""

    transfer_id: str
    carrier_id: str
    source_slot: SlotKey
    target_slot: SlotKey
    status: Literal["completed", "cancelled", "uncertain"]
    applied: bool
    duplicate: bool
    stale: bool
    carrier_state: Literal["occupied", "in_transit", "uncertain"] | None
    confirmed_slot: SlotKey | None = None
    candidate_slots: tuple[SlotKey, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class SlotStatus:
    """Read-only availability and lock breakdown for a single registered slot."""

    slot: SlotKey
    occupant: str | None
    reserved_by_transfer: str | None
    reserved_for_carrier: str | None
    source_lock_transfer: str | None
    source_lock_carrier: str | None
    uncertain_carrier: str | None
    blocked: bool = False
    block_reason: str | None = None

    @property
    def available(self) -> bool:
        return (
            self.occupant is None
            and self.reserved_by_transfer is None
            and self.source_lock_transfer is None
            and self.uncertain_carrier is None
            and not self.blocked
        )


class WorldSlotIndex:
    """Authoritative exclusive slot occupancy, carrier location, and reservation index."""

    def __init__(self, slots: Iterable[SlotKey] = ()) -> None:
        self._slots: dict[SlotKey, str | None] = {}
        self._carriers: dict[str, CarrierRecord] = {}
        self._reservations: dict[SlotKey, str] = {}
        self._source_locks: dict[SlotKey, str] = {}
        self._uncertain_locks: dict[SlotKey, str] = {}
        self._blocked_slots: dict[SlotKey, str] = {}
        self._active_transfers: dict[str, TransferRecord] = {}
        self._transfer_history: dict[str, TransferRecord] = {}
        self._transfer_seq: int = 0
        self._guard_depth: int = 0
        if slots:
            self.register_slots(slots)

    # ------------------------------------------------------------------ slot management

    def register_slot(self, slot: SlotKey, *, exist_ok: bool = False) -> SlotKey:
        self._require_not_in_guard()
        key = normalize_slot(slot)
        if key in self._slots:
            if exist_ok:
                return key
            raise SlotError(
                "CommandRejected",
                f"Slot {_format_slot(key)} is already registered",
                "register each slot once or pass exist_ok=True",
            )
        self._slots[key] = None
        return key

    def register_slots(self, slots: Iterable[SlotKey], *, exist_ok: bool = False) -> tuple[SlotKey, ...]:
        self._require_not_in_guard()
        normalized = tuple(normalize_slot(item) for item in slots)
        seen: set[SlotKey] = set()
        for key in normalized:
            if key in seen or (not exist_ok and key in self._slots):
                raise SlotError(
                    "CommandRejected",
                    f"Slot {_format_slot(key)} is already registered",
                    "remove duplicate slot keys or pass exist_ok=True",
                )
            seen.add(key)
        for key in normalized:
            self._slots.setdefault(key, None)
        return normalized

    def unregister_slot(self, slot: SlotKey) -> None:
        self._require_not_in_guard()
        key = self._require_slot(slot)
        if self._slots[key] is not None:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(key)} currently holds carrier {self._slots[key]}",
                "move or unregister the carrier before removing the slot",
            )
        if key in self._reservations:
            raise SlotError(
                "DeviceBusy",
                f"Slot {_format_slot(key)} is reserved by active transfer {self._reservations[key]}",
                "wait for or cancel the transfer before removing the slot",
            )
        if key in self._source_locks:
            raise SlotError(
                "DeviceBusy",
                f"Slot {_format_slot(key)} is source-locked by active transfer {self._source_locks[key]}",
                "wait for or cancel the transfer before removing the slot",
            )
        if key in self._uncertain_locks:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(key)} is held pending confirmation for carrier {self._uncertain_locks[key]}",
                "confirm the carrier placement before removing the slot",
            )
        if key in self._blocked_slots:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(key)} is blocked by an unresolved host occupancy or recovery fault",
                "clear and confirm the blocked slot empty before removing the slot",
            )
        del self._slots[key]

    def has_slot(self, slot: SlotKey) -> bool:
        try:
            key = normalize_slot(slot)
        except ValueError:
            return False
        return key in self._slots

    def slot_keys(self) -> tuple[SlotKey, ...]:
        return tuple(self._slots)

    def device_slots(self, device_id: str) -> tuple[SlotKey, ...]:
        host = _check_nonempty_str(device_id, name="device_id")
        return tuple(key for key in self._slots if key[0] == host)

    # ------------------------------------------------------------------ carrier management

    def check_register_carrier(self, carrier_id: str, slot: SlotKey) -> tuple[str, SlotKey]:
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        key = self._require_slot(slot)
        if cid in self._carriers:
            raise SlotError(
                "CommandRejected",
                f"Carrier {cid!r} is already registered",
                "use a unique carrier_id",
            )
        self._require_slot_free(key)
        return cid, key

    def register_carrier(
        self,
        carrier_id: str,
        slot: SlotKey,
        *,
        guard: Callable[[str, SlotKey], object] | None = None,
    ) -> CarrierRecord:
        self._require_not_in_guard()
        cid, key = self.check_register_carrier(carrier_id, slot)
        self._run_guard(guard, cid, key)
        record = CarrierRecord(carrier_id=cid, state=OCCUPIED, slot=key)
        self._slots[key] = cid
        self._carriers[cid] = record
        return record

    def unregister_carrier(
        self,
        carrier_id: str,
        *,
        guard: Callable[[CarrierRecord], object] | None = None,
    ) -> CarrierRecord:
        self._require_not_in_guard()
        record = self._require_carrier(carrier_id)
        if record.state == IN_TRANSIT:
            raise SlotError(
                "DeviceBusy",
                f"Carrier {record.carrier_id!r} is in transit under transfer {record.transfer_id}",
                "complete or cancel the transfer before removing the carrier",
            )
        if record.state == UNCERTAIN:
            raise SlotError(
                "CommandRejected",
                f"Carrier {record.carrier_id!r} placement is uncertain and awaiting confirmation",
                "confirm the carrier slot before removing it",
            )
        self._run_guard(guard, record)
        assert record.slot is not None
        self._slots[record.slot] = None
        return self._carriers.pop(record.carrier_id)

    def has_carrier(self, carrier_id: str) -> bool:
        try:
            cid = _check_nonempty_str(carrier_id, name="carrier_id")
        except ValueError:
            return False
        return cid in self._carriers

    def carrier_ids(self) -> tuple[str, ...]:
        return tuple(self._carriers)

    def carrier_record(self, carrier_id: str) -> CarrierRecord:
        return self._require_carrier(carrier_id)

    def carrier_location(self, carrier_id: str) -> tuple[str, str | None]:
        return self._require_carrier(carrier_id).projected_location

    # ------------------------------------------------------------------ transfer lifecycle

    def check_reserve_transfer(
        self,
        carrier_id: str,
        target_slot: SlotKey,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferPlan:
        """Validate a transfer reservation without mutating index state."""
        record = self._require_carrier(carrier_id)
        target = self._require_slot(target_slot)
        expected = self._require_slot(expected_source) if expected_source is not None else None
        tid = (
            _check_nonempty_str(transfer_id, name="transfer_id")
            if transfer_id is not None
            else self._peek_next_transfer_id()[0]
        )
        if tid in self._active_transfers or tid in self._transfer_history:
            raise SlotError(
                "CommandRejected",
                f"Transfer {tid!r} is already registered",
                "supply an unused transfer_id",
            )
        if record.state == IN_TRANSIT:
            raise SlotError(
                "DeviceBusy",
                f"Carrier {record.carrier_id!r} is already in transit under transfer {record.transfer_id}",
                "wait for or cancel the active transfer before starting another move",
            )
        if record.state == UNCERTAIN:
            raise SlotError(
                "CommandRejected",
                f"Carrier {record.carrier_id!r} placement is uncertain and must be confirmed before moving",
                "call confirm_carrier_slot after verifying physical placement",
            )
        assert record.slot is not None
        source = record.slot
        if expected is not None and source != expected:
            raise SlotError(
                "CarrierMissing",
                f"Carrier {record.carrier_id!r} is at {_format_slot(source)}, not {_format_slot(expected)}",
                "refresh the carrier location before moving",
            )
        if source == target:
            raise SlotError(
                "CommandRejected",
                f"Carrier {record.carrier_id!r} is already seated at {_format_slot(target)}",
                "choose a different destination slot",
            )
        self._require_slot_free(target)
        return TransferPlan(transfer_id=tid, carrier_id=record.carrier_id, source_slot=source, target_slot=target)

    def reserve_transfer(
        self,
        carrier_id: str,
        target_slot: SlotKey,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
        guard: Callable[[TransferPlan], object] | None = None,
    ) -> TransferRecord:
        """Atomically move carrier to ``in_transit``, lock source slot, and reserve destination slot.

        If ``guard`` is supplied, it runs with the validated ``TransferPlan`` before any
        state mutation; any exception raised by ``guard`` leaves the index unchanged.
        """
        self._require_not_in_guard()
        next_seq = self._peek_next_transfer_id()[1] if transfer_id is None else None
        plan = self.check_reserve_transfer(
            carrier_id,
            target_slot,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )
        self._run_guard(guard, plan)
        if next_seq is not None:
            self._transfer_seq = next_seq
        transfer = TransferRecord(
            transfer_id=plan.transfer_id,
            carrier_id=plan.carrier_id,
            source_slot=plan.source_slot,
            target_slot=plan.target_slot,
            status=TRANSFER_IN_TRANSIT,
        )
        self._slots[plan.source_slot] = None
        self._source_locks[plan.source_slot] = plan.transfer_id
        self._reservations[plan.target_slot] = plan.transfer_id
        self._active_transfers[plan.transfer_id] = transfer
        self._carriers[plan.carrier_id] = CarrierRecord(
            carrier_id=plan.carrier_id,
            state=IN_TRANSIT,
            slot=None,
            transfer_id=plan.transfer_id,
            source_slot=plan.source_slot,
            target_slot=plan.target_slot,
        )
        return transfer

    def inspect_transfer(self, transfer_id: str) -> TransferRecord:
        """Return the active or terminal transfer record, or raise if unknown."""
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        record = self._active_transfers.get(tid) or self._transfer_history.get(tid)
        if record is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown transfer {tid!r}",
                "use an active or recorded transfer_id",
            )
        return record

    def complete_transfer(
        self,
        transfer_id: str,
        *,
        guard: Callable[[TransferRecord], object] | None = None,
        allow_stale: bool = True,
    ) -> TransferReceipt:
        """Seat an in-transit carrier at its reserved target slot.

        Duplicate or late receipts never double-commit and never invoke ``guard``.
        """
        self._require_not_in_guard()
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        terminal = self._handle_terminal_receipt(tid, requested=TRANSFER_COMPLETED, allow_stale=allow_stale)
        if terminal is not None:
            return terminal
        transfer = self._active_transfers[tid]
        self._run_guard(guard, transfer)
        del self._active_transfers[tid]
        del self._source_locks[transfer.source_slot]
        del self._reservations[transfer.target_slot]
        self._slots[transfer.target_slot] = transfer.carrier_id
        carrier = CarrierRecord(carrier_id=transfer.carrier_id, state=OCCUPIED, slot=transfer.target_slot)
        self._carriers[transfer.carrier_id] = carrier
        finished = TransferRecord(
            transfer_id=transfer.transfer_id,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_COMPLETED,
            resolved_slot=transfer.target_slot,
        )
        self._transfer_history[tid] = finished
        return TransferReceipt(
            transfer_id=tid,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_COMPLETED,
            applied=True,
            duplicate=False,
            stale=False,
            carrier_state=OCCUPIED,
            confirmed_slot=transfer.target_slot,
        )

    def cancel_transfer(
        self,
        transfer_id: str,
        *,
        reason: str = "",
        guard: Callable[[TransferRecord], object] | None = None,
        allow_stale: bool = True,
    ) -> TransferReceipt:
        """Abort an active transfer cleanly, releasing the target reservation and returning to source."""
        self._require_not_in_guard()
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string")
        terminal = self._handle_terminal_receipt(tid, requested=TRANSFER_CANCELLED, allow_stale=allow_stale)
        if terminal is not None:
            return terminal
        transfer = self._active_transfers[tid]
        self._run_guard(guard, transfer)
        del self._active_transfers[tid]
        del self._source_locks[transfer.source_slot]
        del self._reservations[transfer.target_slot]
        self._slots[transfer.source_slot] = transfer.carrier_id
        carrier = CarrierRecord(carrier_id=transfer.carrier_id, state=OCCUPIED, slot=transfer.source_slot)
        self._carriers[transfer.carrier_id] = carrier
        finished = TransferRecord(
            transfer_id=transfer.transfer_id,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_CANCELLED,
            reason=reason,
            resolved_slot=transfer.source_slot,
        )
        self._transfer_history[tid] = finished
        return TransferReceipt(
            transfer_id=tid,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_CANCELLED,
            applied=True,
            duplicate=False,
            stale=False,
            carrier_state=OCCUPIED,
            confirmed_slot=transfer.source_slot,
            reason=reason,
        )

    def mark_uncertain(
        self,
        transfer_id: str,
        *,
        reason: str = "",
        candidate_slots: Iterable[SlotKey] | None = None,
        guard: Callable[[TransferRecord, tuple[SlotKey, ...]], object] | None = None,
        allow_stale: bool = True,
    ) -> TransferReceipt:
        """Record an in-flight failure whose physical placement cannot be confirmed.

        The carrier transitions to ``uncertain`` and the specified involved candidate
        slot(s) (default: both source and target) stay protected against reuse by
        other carriers until ``confirm_carrier_slot`` resolves physical placement.
        """
        self._require_not_in_guard()
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string")
        terminal = self._handle_terminal_receipt(tid, requested=TRANSFER_UNCERTAIN, allow_stale=allow_stale)
        if terminal is not None:
            return terminal
        transfer = self._active_transfers[tid]
        allowed = (transfer.source_slot, transfer.target_slot)
        if candidate_slots is None:
            candidates = allowed
        else:
            candidates = tuple(dict.fromkeys(normalize_slot(slot) for slot in candidate_slots))
            if not candidates or any(slot not in allowed for slot in candidates):
                raise ValueError(
                    "candidate_slots must be a non-empty subset of the transfer's source and target slots"
                )
        self._run_guard(guard, transfer, candidates)
        del self._active_transfers[tid]
        del self._source_locks[transfer.source_slot]
        del self._reservations[transfer.target_slot]
        for slot in candidates:
            self._uncertain_locks[slot] = transfer.carrier_id
        self._carriers[transfer.carrier_id] = CarrierRecord(
            carrier_id=transfer.carrier_id,
            state=UNCERTAIN,
            slot=None,
            transfer_id=transfer.transfer_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            candidate_slots=candidates,
            reason=reason,
        )
        finished = TransferRecord(
            transfer_id=transfer.transfer_id,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_UNCERTAIN,
            reason=reason,
            candidate_slots=candidates,
        )
        self._transfer_history[tid] = finished
        return TransferReceipt(
            transfer_id=tid,
            carrier_id=transfer.carrier_id,
            source_slot=transfer.source_slot,
            target_slot=transfer.target_slot,
            status=TRANSFER_UNCERTAIN,
            applied=True,
            duplicate=False,
            stale=False,
            carrier_state=UNCERTAIN,
            confirmed_slot=None,
            candidate_slots=candidates,
            reason=reason,
        )

    def set_recovery_uncertain(
        self,
        carrier_id: str,
        candidate_slots: Iterable[SlotKey] = (),
        *,
        reason: str = "",
    ) -> CarrierRecord:
        """Transition or register a carrier into recovery ``uncertain`` state.

        Unlike active-transfer ``mark_uncertain``, recovery uncertainty allows
        ``candidate_slots=()`` to represent a registered carrier with no known
        safe slot when all physically plausible slots are held by other carriers,
        preserving carrier registration without borrowing impossible slots or
        leaving dangling uncertain locks.
        """
        self._require_not_in_guard()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string")
        candidates = tuple(dict.fromkeys(self._require_slot(slot) for slot in candidate_slots))
        prev = self._carriers.get(cid)
        if prev is not None and prev.state == IN_TRANSIT:
            raise SlotError(
                "DeviceBusy",
                f"Carrier {cid!r} is in transit under transfer {prev.transfer_id}",
                "resolve the active transfer before setting recovery uncertain state",
            )
        for slot in candidates:
            occ = self._slots[slot]
            if occ is not None and occ != cid:
                raise SlotError(
                    "PositionOccupied",
                    f"Slot {_format_slot(slot)} is occupied by carrier {occ}",
                    "choose a free candidate slot",
                )
            if slot in self._reservations:
                raise SlotError(
                    "DeviceBusy",
                    f"Slot {_format_slot(slot)} is reserved by transfer {self._reservations[slot]}",
                    "wait for or cancel the transfer before locking the slot",
                )
            if slot in self._source_locks:
                raise SlotError(
                    "DeviceBusy",
                    f"Slot {_format_slot(slot)} is source-locked by transfer {self._source_locks[slot]}",
                    "wait for or cancel the transfer before locking the slot",
                )
            unc_owner = self._uncertain_locks.get(slot)
            if unc_owner is not None and unc_owner != cid:
                raise SlotError(
                    "PositionOccupied",
                    f"Slot {_format_slot(slot)} is locked pending confirmation for carrier {unc_owner}",
                    "confirm the other uncertain carrier before locking this slot",
                )
            if slot in self._blocked_slots:
                raise SlotError(
                    "PositionOccupied",
                    f"Slot {_format_slot(slot)} is blocked by an unresolved host occupancy or recovery fault",
                    "clear and confirm the blocked slot empty before locking it for a carrier",
                )

        if prev is not None:
            if prev.slot is not None and self._slots.get(prev.slot) == cid:
                self._slots[prev.slot] = None
            for held in prev.candidate_slots:
                if self._uncertain_locks.get(held) == cid:
                    del self._uncertain_locks[held]
        for slot in candidates:
            if self._slots.get(slot) == cid:
                self._slots[slot] = None
            self._uncertain_locks[slot] = cid

        record = CarrierRecord(
            carrier_id=cid,
            state=UNCERTAIN,
            slot=None,
            transfer_id=None,
            source_slot=candidates[0] if candidates else None,
            target_slot=candidates[1] if len(candidates) > 1 else None,
            candidate_slots=candidates,
            reason=reason,
        )
        self._carriers[cid] = record
        return record

    def check_confirm_carrier_slot(self, carrier_id: str, slot: SlotKey) -> tuple[CarrierRecord, SlotKey]:
        """Validate confirming an ``uncertain`` carrier into ``slot`` without mutating state."""
        record = self._require_carrier(carrier_id)
        target = self._require_slot(slot)
        if record.state != UNCERTAIN:
            raise SlotError(
                "CommandRejected",
                f"Carrier {record.carrier_id!r} is in state {record.state!r}, not {UNCERTAIN!r}",
                "only uncertain carriers require slot confirmation",
            )
        self._require_slot_free(target, allow_uncertain_carrier=record.carrier_id)
        return record, target

    def confirm_carrier_slot(
        self,
        carrier_id: str,
        slot: SlotKey,
        *,
        guard: Callable[[CarrierRecord, SlotKey], object] | None = None,
    ) -> CarrierRecord:
        """Reconcile an ``uncertain`` carrier to a physically confirmed slot."""
        self._require_not_in_guard()
        record, target = self.check_confirm_carrier_slot(carrier_id, slot)
        self._run_guard(guard, record, target)
        for held in record.candidate_slots:
            if self._uncertain_locks.get(held) == record.carrier_id:
                del self._uncertain_locks[held]
        self._slots[target] = record.carrier_id
        confirmed = CarrierRecord(carrier_id=record.carrier_id, state=OCCUPIED, slot=target)
        self._carriers[record.carrier_id] = confirmed
        if record.transfer_id is not None and record.transfer_id in self._transfer_history:
            prev = self._transfer_history[record.transfer_id]
            self._transfer_history[record.transfer_id] = TransferRecord(
                transfer_id=prev.transfer_id,
                carrier_id=prev.carrier_id,
                source_slot=prev.source_slot,
                target_slot=prev.target_slot,
                status=prev.status,
                reason=prev.reason,
                candidate_slots=prev.candidate_slots,
                resolved_slot=target,
            )
        return confirmed

    def block_slot(
        self,
        slot: SlotKey,
        *,
        reason: str = "host_slot_blocked",
        guard: Callable[[SlotKey], object] | None = None,
    ) -> SlotStatus:
        """Persistently block a free (or already blocked) slot against reuse until explicitly cleared."""
        self._require_not_in_guard()
        key = self._require_slot(slot)
        clean_reason = _check_nonempty_str(reason, name="reason")
        occ = self._slots[key]
        if occ is not None:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(key)} currently holds carrier {occ}",
                "resolve or move the registered carrier before blocking the slot",
            )
        if key in self._reservations:
            raise SlotError(
                "DeviceBusy",
                f"Slot {_format_slot(key)} is reserved by active transfer {self._reservations[key]}",
                "wait for or cancel the transfer before blocking the slot",
            )
        if key in self._source_locks:
            raise SlotError(
                "DeviceBusy",
                f"Slot {_format_slot(key)} is source-locked by active transfer {self._source_locks[key]}",
                "wait for or cancel the transfer before blocking the slot",
            )
        if key in self._uncertain_locks:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(key)} is held pending confirmation for carrier {self._uncertain_locks[key]}",
                "reconcile the uncertain carrier before blocking the slot",
            )
        self._run_guard(guard, key)
        self._blocked_slots[key] = clean_reason
        return self.slot_status(key)

    def check_clear_blocked_slot(self, slot: SlotKey) -> SlotKey:
        """Validate clearing a persistent slot block without mutating index state."""
        key = self._require_slot(slot)
        if key not in self._blocked_slots:
            raise SlotError(
                "CommandRejected",
                f"Slot {_format_slot(key)} is not currently blocked",
                "only blocked slots require block clearance",
            )
        return key

    def clear_blocked_slot(
        self,
        slot: SlotKey,
        *,
        guard: Callable[[SlotKey], object] | None = None,
    ) -> SlotStatus:
        """Release a persistent slot block after an optional verification guard confirms it empty."""
        self._require_not_in_guard()
        key = self.check_clear_blocked_slot(slot)
        self._run_guard(guard, key)
        del self._blocked_slots[key]
        return self.slot_status(key)

    def move_carrier(
        self,
        carrier_id: str,
        target_slot: SlotKey,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
        guard: Callable[[TransferPlan], object] | None = None,
    ) -> TransferReceipt:
        """Synchronous atomic reserve-and-complete move with a pre-mutation guard."""
        transfer = self.reserve_transfer(
            carrier_id,
            target_slot,
            transfer_id=transfer_id,
            expected_source=expected_source,
            guard=guard,
        )
        return self.complete_transfer(transfer.transfer_id)

    # ------------------------------------------------------------------ read-only queries & audit

    def occupant(self, slot: SlotKey) -> str | None:
        key = self._require_slot(slot)
        return self._slots[key]

    def reservation(self, slot: SlotKey) -> TransferRecord | None:
        key = self._require_slot(slot)
        tid = self._reservations.get(key)
        return self._active_transfers[tid] if tid is not None else None

    def slot_status(self, slot: SlotKey) -> SlotStatus:
        key = self._require_slot(slot)
        res_tid = self._reservations.get(key)
        src_tid = self._source_locks.get(key)
        return SlotStatus(
            slot=key,
            occupant=self._slots[key],
            reserved_by_transfer=res_tid,
            reserved_for_carrier=self._active_transfers[res_tid].carrier_id if res_tid is not None else None,
            source_lock_transfer=src_tid,
            source_lock_carrier=self._active_transfers[src_tid].carrier_id if src_tid is not None else None,
            uncertain_carrier=self._uncertain_locks.get(key),
            blocked=key in self._blocked_slots,
            block_reason=self._blocked_slots.get(key),
        )

    def is_slot_available(self, slot: SlotKey) -> bool:
        return self.slot_status(slot).available

    def is_slot_blocked(self, slot: SlotKey) -> bool:
        return self.slot_status(slot).blocked

    def blocked_slots(self) -> dict[SlotKey, str]:
        return dict(self._blocked_slots)

    def active_transfer(self, transfer_id: str) -> TransferRecord | None:
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        return self._active_transfers.get(tid)

    def active_transfers(self) -> tuple[TransferRecord, ...]:
        return tuple(self._active_transfers.values())

    def transfer_record(self, transfer_id: str) -> TransferRecord | None:
        tid = _check_nonempty_str(transfer_id, name="transfer_id")
        return self._active_transfers.get(tid) or self._transfer_history.get(tid)

    def snapshot(self) -> dict[str, object]:
        """Plain immutable-content snapshot suitable for atomic rollback checks and inspection."""
        return {
            "slots": dict(self._slots),
            "carriers": dict(self._carriers),
            "reservations": dict(self._reservations),
            "source_locks": dict(self._source_locks),
            "uncertain_locks": dict(self._uncertain_locks),
            "blocked_slots": dict(self._blocked_slots),
            "active_transfers": dict(self._active_transfers),
            "transfer_history": dict(self._transfer_history),
            "transfer_seq": self._transfer_seq,
        }

    def check_invariants(self) -> None:
        """Assert every exclusivity, three-state partition, and lock-bijection invariant."""
        # 1. Slot exclusivity: each registered slot has at most one owner/lock across all 5 maps.
        for key, occ in self._slots.items():
            flags = [
                occ is not None,
                key in self._reservations,
                key in self._source_locks,
                key in self._uncertain_locks,
                key in self._blocked_slots,
            ]
            assert sum(flags) <= 1, f"Slot {key} violates exclusivity: {flags}"
        assert set(self._reservations) <= set(self._slots)
        assert set(self._source_locks) <= set(self._slots)
        assert set(self._uncertain_locks) <= set(self._slots)
        assert set(self._blocked_slots) <= set(self._slots)
        for key, reason in self._blocked_slots.items():
            assert isinstance(reason, str) and bool(reason) and reason == reason.strip(), (
                f"Blocked slot {key} must store a non-empty trimmed reason, got {reason!r}"
            )

        # 2. Carrier 3-state partition and bijections.
        occupied_from_carriers: dict[SlotKey, str] = {}
        active_carriers: dict[str, str] = {}
        uncertain_from_carriers: dict[SlotKey, str] = {}
        for cid, rec in self._carriers.items():
            assert rec.carrier_id == cid
            assert rec.state in CARRIER_STATES
            if rec.state == OCCUPIED:
                assert rec.slot is not None and rec.slot in self._slots
                assert rec.transfer_id is None and rec.candidate_slots == ()
                assert rec.slot not in occupied_from_carriers
                occupied_from_carriers[rec.slot] = cid
            elif rec.state == IN_TRANSIT:
                assert rec.slot is None and rec.transfer_id in self._active_transfers
                tr = self._active_transfers[rec.transfer_id]
                assert tr.carrier_id == cid
                assert tr.source_slot == rec.source_slot and tr.target_slot == rec.target_slot
                active_carriers[rec.transfer_id] = cid
            else:
                assert rec.state == UNCERTAIN and rec.slot is None
                if rec.transfer_id is not None:
                    assert rec.candidate_slots
                for held in rec.candidate_slots:
                    assert held in self._slots
                    assert held not in uncertain_from_carriers
                    uncertain_from_carriers[held] = cid

        actual_occupied = {slot: cid for slot, cid in self._slots.items() if cid is not None}
        assert actual_occupied == occupied_from_carriers
        assert self._uncertain_locks == uncertain_from_carriers
        assert set(active_carriers) == set(self._active_transfers)
        assert not (set(self._active_transfers) & set(self._transfer_history))

        # 3. Active transfers match source locks and destination reservations 1-to-1.
        expected_sources = {tr.source_slot: tid for tid, tr in self._active_transfers.items()}
        expected_targets = {tr.target_slot: tid for tid, tr in self._active_transfers.items()}
        assert self._source_locks == expected_sources
        assert self._reservations == expected_targets

    # ------------------------------------------------------------------ internal helpers

    def _require_slot(self, slot: SlotKey) -> SlotKey:
        key = normalize_slot(slot)
        if key not in self._slots:
            raise SlotError(
                "CommandRejected",
                f"Unknown slot {_format_slot(key)}",
                "register the slot before referencing it",
            )
        return key

    def _require_carrier(self, carrier_id: str) -> CarrierRecord:
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        record = self._carriers.get(cid)
        if record is None:
            raise SlotError(
                "CarrierMissing",
                f"Unknown carrier {cid!r}",
                "register the carrier before referencing it",
            )
        return record

    def _require_slot_free(self, slot: SlotKey, *, allow_uncertain_carrier: str | None = None) -> None:
        occupant = self._slots[slot]
        if occupant is not None:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(slot)} already holds carrier {occupant}",
                f"move carrier {occupant} off {_format_slot(slot)} first",
            )
        if slot in self._reservations:
            tid = self._reservations[slot]
            carrier = self._active_transfers[tid].carrier_id
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(slot)} is reserved by transfer {tid} for carrier {carrier}",
                f"wait for transfer {tid} or choose another slot",
            )
        if slot in self._source_locks:
            tid = self._source_locks[slot]
            carrier = self._active_transfers[tid].carrier_id
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(slot)} is locked as source of in-flight transfer {tid} for carrier {carrier}",
                f"wait for transfer {tid} to complete before using {_format_slot(slot)}",
            )
        if slot in self._uncertain_locks:
            holder = self._uncertain_locks[slot]
            if holder != allow_uncertain_carrier:
                raise SlotError(
                    "PositionOccupied",
                    f"Slot {_format_slot(slot)} is held pending placement confirmation for carrier {holder}",
                    f"confirm carrier {holder} placement before reusing {_format_slot(slot)}",
                )
        if slot in self._blocked_slots:
            raise SlotError(
                "PositionOccupied",
                f"Slot {_format_slot(slot)} is blocked by an unresolved host occupancy or recovery fault",
                f"clear {_format_slot(slot)} and confirm it empty before reusing it",
            )

    def _require_not_in_guard(self) -> None:
        if self._guard_depth > 0:
            raise SlotError(
                "CommandRejected",
                "Re-entrant slot index mutation inside an interlock guard is not allowed",
                "perform only read-only checks inside guard callbacks",
            )

    def _run_guard(self, guard: Callable[..., object] | None, *args: object) -> None:
        if guard is None:
            return
        self._guard_depth += 1
        try:
            guard(*args)
        finally:
            self._guard_depth -= 1

    def _peek_next_transfer_id(self) -> tuple[str, int]:
        seq = self._transfer_seq + 1
        while True:
            candidate = f"transfer-{seq}"
            if candidate not in self._active_transfers and candidate not in self._transfer_history:
                return candidate, seq
            seq += 1

    def _handle_terminal_receipt(
        self,
        transfer_id: str,
        *,
        requested: Literal["completed", "cancelled", "uncertain"],
        allow_stale: bool,
    ) -> TransferReceipt | None:
        if transfer_id in self._active_transfers:
            return None
        prior = self._transfer_history.get(transfer_id)
        if prior is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown transfer {transfer_id!r}",
                "use an active or recorded transfer_id",
            )
        is_duplicate = prior.status == requested
        is_stale = not is_duplicate
        if is_stale and not allow_stale:
            raise SlotError(
                "CommandRejected",
                f"Transfer {transfer_id!r} already finalized as {prior.status!r}; late {requested!r} receipt rejected",
                "inspect the recorded transfer status instead of reapplying",
            )
        carrier = self._carriers.get(prior.carrier_id)
        carrier_state = carrier.state if carrier is not None else None
        confirmed_slot = prior.resolved_slot
        return TransferReceipt(
            transfer_id=prior.transfer_id,
            carrier_id=prior.carrier_id,
            source_slot=prior.source_slot,
            target_slot=prior.target_slot,
            status=prior.status,
            applied=False,
            duplicate=is_duplicate,
            stale=is_stale,
            carrier_state=carrier_state,
            confirmed_slot=confirmed_slot,
            candidate_slots=prior.candidate_slots,
            reason=prior.reason,
        )
