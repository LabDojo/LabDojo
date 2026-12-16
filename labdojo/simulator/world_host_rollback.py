"""Unified three-state CarrierHost rollback planner and slot-index reconciler for LabWorld.

Separates physical host observation into strictly three epistemic states:
1. ``confirmed_empty``: host telemetry is observable and confirms the slot is empty.
2. ``confirmed_occupied``: host telemetry is observable and reports a specific occupant.
3. ``unobserved``: host telemetry is unavailable or inconsistent.

Core invariants enforced across every multi-host, multi-slot, and nested rollback:
- Unobserved touched host slots are never released, never blindly re-seated, and remain
  locked against unconfirmed carrier confirmations until observation is restored.
- A carrier confirmed or suspected on any host slot is never duplicated onto another host
  slot during Pass B re-seating.
- Partial-write or observation-loss failures during Pass B re-seating preserve the real
  risk as ``UNCERTAIN`` with consistent locks rather than dropping locks or falsely
  claiming clean ``OCCUPIED`` occupancy.
- All affected pre-existing carriers (including displaced carriers in full worlds and
  pre-existing ``UNCERTAIN`` carriers) remain registered with intact materials, Plate
  identity, and lineage; no carrier borrows a confirmed-impossible slot or leaves
  dangling uncertain locks. When no plausible slot remains, the carrier enters recovery
  ``UNCERTAIN`` with ``candidate_slots=()`` (no known location) until legally confirmed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from labdojo.simulator.labware import Carrier, Well
from labdojo.simulator.world_slots import OCCUPIED, UNCERTAIN, CarrierRecord, SlotKey

OBS_CONFIRMED_EMPTY: Literal["confirmed_empty"] = "confirmed_empty"
OBS_CONFIRMED_OCCUPIED: Literal["confirmed_occupied"] = "confirmed_occupied"
OBS_UNOBSERVED: Literal["unobserved"] = "unobserved"
HostObservationState = Literal["confirmed_empty", "confirmed_occupied", "unobserved"]


@dataclass(frozen=True)
class HostSlotObservation:
    """Single-slot epistemic observation of a registered CarrierHost."""

    slot_key: SlotKey
    state: HostObservationState
    occupant: str | None = None


@dataclass
class HostRollbackContext:
    """Pre-rollback world facts and physical recovery outcomes for one snapshot restore."""

    pre_rb_records: dict[str, CarrierRecord]
    pre_rb_slots: dict[SlotKey, str | None]
    pre_rb_uncertain: dict[SlotKey, str]
    pre_rb_blocked: dict[SlotKey, str]
    pre_rb_passive_history: dict[str, tuple[SlotKey, ...]]
    aborted_by_id: dict[str, Carrier]
    touched_host_slots: set[SlotKey] = field(default_factory=set)
    host_observations: dict[SlotKey, HostSlotObservation] = field(default_factory=dict)
    mandatory_host_locks: dict[SlotKey, tuple[str, str]] = field(default_factory=dict)
    foreign_blocked_slots: dict[SlotKey, str] = field(default_factory=dict)


def _is_carrier_host_slot(world: Any, slot_key: SlotKey) -> bool:
    dev_rec = world._device_records.get(slot_key[0])
    return dev_rec is not None and dev_rec.is_carrier_host


def observe_host_slot(world: Any, dev_rec: Any, slot_name: str) -> HostSlotObservation:
    """Classify a CarrierHost slot into confirmed_empty, confirmed_occupied, or unobserved."""
    slot_key = (dev_rec.device_id, slot_name)
    obs, occ = world._observed_host_slot_occupant(dev_rec, slot_name)
    if not obs:
        return HostSlotObservation(slot_key=slot_key, state=OBS_UNOBSERVED, occupant=None)
    if occ is None:
        return HostSlotObservation(slot_key=slot_key, state=OBS_CONFIRMED_EMPTY, occupant=None)
    return HostSlotObservation(slot_key=slot_key, state=OBS_CONFIRMED_OCCUPIED, occupant=occ)


def _collect_passive_history(world: Any, snap: Any) -> dict[str, tuple[SlotKey, ...]]:
    """Collect passive (non-host) slots genuinely occupied by each carrier during the aborted tx."""
    snap_history = snap.slot_index_snap["transfer_history"]
    per_carrier: dict[str, list[SlotKey]] = {}

    def _add(cid: str, slot_key: SlotKey | None) -> None:
        if slot_key is None or _is_carrier_host_slot(world, slot_key):
            return
        if slot_key not in world._slot_index._slots:
            return
        bucket = per_carrier.setdefault(cid, [])
        if slot_key not in bucket:
            bucket.append(slot_key)

    for cid, rec in world._slot_index._carriers.items():
        if rec.slot is not None:
            _add(cid, rec.slot)
        for cand in rec.candidate_slots:
            _add(cid, cand)

    new_transfers = [
        tr for tid, tr in world._slot_index._transfer_history.items() if tid not in snap_history
    ]
    for tr in reversed(new_transfers):
        _add(tr.carrier_id, tr.target_slot)
        _add(tr.carrier_id, tr.source_slot)

    return {cid: tuple(slots) for cid, slots in per_carrier.items()}


def _known_carrier(cid: str | None, snap: Any, aborted_by_id: Mapping[str, Carrier]) -> bool:
    return cid is not None and (cid in snap.carriers_snap or cid in aborted_by_id)


def execute_host_rollback_passes(
    world: Any,
    snap: Any,
    *,
    aborted_new_carriers: Iterable[Carrier] = (),
    placed_new_hosts: Iterable[tuple[Any, str, str]] = (),
) -> HostRollbackContext:
    """Run Pass A (three-state-gated removal) and Pass B (zero-duplication re-seat) before restoring snap."""
    from labdojo.simulator.lab_world import CarrierDescriptor

    aborted_by_id: dict[str, Carrier] = {}
    for cid, carrier in list(world._carriers.items()):
        if cid not in snap.carriers_snap:
            aborted_by_id[cid] = carrier
    for carrier in aborted_new_carriers:
        if carrier.id not in snap.carriers_snap:
            aborted_by_id[carrier.id] = carrier

    ctx = HostRollbackContext(
        pre_rb_records=dict(world._slot_index._carriers),
        pre_rb_slots=dict(world._slot_index._slots),
        pre_rb_uncertain=dict(world._slot_index._uncertain_locks),
        pre_rb_blocked=dict(world._slot_index._blocked_slots),
        pre_rb_passive_history=_collect_passive_history(world, snap),
        aborted_by_id=aborted_by_id,
    )

    snap_slots: Mapping[SlotKey, str | None] = snap.slot_index_snap["slots"]
    snap_uncertain: Mapping[SlotKey, str] = snap.slot_index_snap["uncertain_locks"]
    snap_blocked: Mapping[SlotKey, str] = snap.slot_index_snap.get("blocked_slots", {})

    placed_list = list(reversed(tuple(placed_new_hosts)))
    placed_host_map: dict[SlotKey, str] = {}
    for dev_rec, slot_name, expected_cid in placed_list:
        slot_key = (dev_rec.device_id, slot_name)
        placed_host_map.setdefault(slot_key, expected_cid)

    # Enumerate all registered CarrierHost slots with placed_new_hosts handled first in reverse order.
    ordered_host_slots: list[tuple[Any, str, SlotKey]] = []
    seen_slots: set[SlotKey] = set()
    for dev_rec, slot_name, _ in placed_list:
        slot_key = (dev_rec.device_id, slot_name)
        if slot_key not in seen_slots:
            seen_slots.add(slot_key)
            ordered_host_slots.append((dev_rec, slot_name, slot_key))
    for dev_id, dev_rec in world._device_records.items():
        if not dev_rec.is_carrier_host:
            continue
        for _, slot_name in dev_rec.slot_keys:
            slot_key = (dev_id, slot_name)
            if slot_key not in seen_slots:
                seen_slots.add(slot_key)
                ordered_host_slots.append((dev_rec, slot_name, slot_key))

    def _slot_owners(slot_key: SlotKey) -> tuple[str | None, str | None, bool]:
        snap_occ = snap_slots.get(slot_key)
        snap_unc = snap_uncertain.get(slot_key)
        snap_owner = snap_occ if snap_occ is not None else snap_unc
        pre_occ = ctx.pre_rb_slots.get(slot_key)
        pre_unc = ctx.pre_rb_uncertain.get(slot_key)
        pre_owner = placed_host_map.get(slot_key) or pre_occ or pre_unc
        touched = (
            slot_key in placed_host_map
            or snap_occ != pre_occ
            or snap_unc != pre_unc
            or (slot_key in snap_blocked) != (slot_key in ctx.pre_rb_blocked)
        )
        return snap_owner, pre_owner, touched

    def _pick_suspected_owner(slot_key: SlotKey, snap_owner: str | None, pre_owner: str | None) -> str | None:
        for candidate in (placed_host_map.get(slot_key), pre_owner, snap_owner):
            if _known_carrier(candidate, snap, aborted_by_id):
                return candidate
        return None

    # Pass A: Remove any unwanted occupant from observable host slots; lock unobserved touched slots.
    for dev_rec, slot_name, slot_key in ordered_host_slots:
        snap_owner, pre_owner, touched = _slot_owners(slot_key)
        if touched:
            ctx.touched_host_slots.add(slot_key)
        obs = observe_host_slot(world, dev_rec, slot_name)
        ctx.host_observations[slot_key] = obs

        if obs.state == OBS_UNOBSERVED:
            if slot_key in ctx.pre_rb_blocked:
                ctx.foreign_blocked_slots[slot_key] = ctx.pre_rb_blocked[slot_key]
            elif touched:
                suspected = _pick_suspected_owner(slot_key, snap_owner, pre_owner)
                if suspected is not None:
                    reason = (
                        "aliquot_host_observation_lost"
                        if slot_key in placed_host_map
                        else "transaction_host_observation_lost"
                    )
                    ctx.mandatory_host_locks[slot_key] = (suspected, reason)
                else:
                    ctx.foreign_blocked_slots[slot_key] = "transaction_host_observation_lost"
            continue

        if obs.state == OBS_CONFIRMED_EMPTY:
            if slot_key in ctx.pre_rb_blocked:
                ctx.foreign_blocked_slots[slot_key] = ctx.pre_rb_blocked[slot_key]
            continue

        actual = obs.occupant
        assert actual is not None
        if slot_key not in placed_host_map and actual == snap_owner:
            continue

        if not _known_carrier(actual, snap, aborted_by_id):
            ctx.foreign_blocked_slots[slot_key] = ctx.pre_rb_blocked.get(
                slot_key, "transaction_host_unknown_occupant"
            )
            continue

        is_placed_new = slot_key in placed_host_map
        prefix = "aliquot" if is_placed_new else "transaction"
        try:
            dev_rec.device.remove(slot_name)
        except Exception as rb_exc:
            obs_after = observe_host_slot(world, dev_rec, slot_name)
            ctx.host_observations[slot_key] = obs_after
            if obs_after.state == OBS_CONFIRMED_OCCUPIED:
                occ_now = obs_after.occupant
                if _known_carrier(occ_now, snap, aborted_by_id):
                    assert occ_now is not None
                    ctx.mandatory_host_locks[slot_key] = (
                        occ_now,
                        f"{prefix}_rollback_failed:{type(rb_exc).__name__}",
                    )
                else:
                    ctx.foreign_blocked_slots[slot_key] = (
                        f"{prefix}_rollback_failed:{type(rb_exc).__name__}"
                    )
            elif obs_after.state == OBS_UNOBSERVED:
                owner = actual if _known_carrier(actual, snap, aborted_by_id) else _pick_suspected_owner(
                    slot_key, snap_owner, pre_owner
                )
                if owner is not None:
                    ctx.mandatory_host_locks[slot_key] = (
                        owner,
                        f"{prefix}_rollback_unobserved:{type(rb_exc).__name__}",
                    )
                else:
                    ctx.foreign_blocked_slots[slot_key] = (
                        f"{prefix}_rollback_unobserved:{type(rb_exc).__name__}"
                    )
            continue

        obs_after = observe_host_slot(world, dev_rec, slot_name)
        ctx.host_observations[slot_key] = obs_after
        if obs_after.state == OBS_CONFIRMED_EMPTY:
            if slot_key in ctx.pre_rb_blocked:
                ctx.foreign_blocked_slots[slot_key] = ctx.pre_rb_blocked[slot_key]
            continue
        if obs_after.state == OBS_CONFIRMED_OCCUPIED:
            occ_now = obs_after.occupant
            if _known_carrier(occ_now, snap, aborted_by_id):
                assert occ_now is not None
                ctx.mandatory_host_locks[slot_key] = (occ_now, f"{prefix}_rollback_unconfirmed")
            else:
                ctx.foreign_blocked_slots[slot_key] = f"{prefix}_rollback_unconfirmed"
        else:
            owner = actual if _known_carrier(actual, snap, aborted_by_id) else _pick_suspected_owner(
                slot_key, snap_owner, pre_owner
            )
            if owner is not None:
                ctx.mandatory_host_locks[slot_key] = (owner, f"{prefix}_rollback_observation_lost")
            else:
                ctx.foreign_blocked_slots[slot_key] = f"{prefix}_rollback_observation_lost"

    # Zero-duplication barrier: any carrier confirmed or suspected on any host slot cannot be re-seated.
    carriers_cannot_reseat: set[str] = {cid for cid, _ in ctx.mandatory_host_locks.values()}
    for obs in ctx.host_observations.values():
        if obs.state == OBS_CONFIRMED_OCCUPIED and obs.occupant is not None:
            carriers_cannot_reseat.add(obs.occupant)

    # Pass B: Re-seat pre-existing carriers ONLY onto confirmed_empty host slots when not present elsewhere.
    for dev_rec, slot_name, slot_key in ordered_host_slots:
        if slot_key in ctx.mandatory_host_locks or slot_key in ctx.foreign_blocked_slots:
            continue
        snap_occ = snap_slots.get(slot_key)
        if snap_occ is None or snap_occ not in snap.carriers_snap:
            continue
        if snap_occ in carriers_cannot_reseat:
            continue

        obs = observe_host_slot(world, dev_rec, slot_name)
        ctx.host_observations[slot_key] = obs
        if obs.state == OBS_CONFIRMED_OCCUPIED and obs.occupant == snap_occ:
            continue
        if obs.state == OBS_UNOBSERVED:
            if slot_key in ctx.touched_host_slots:
                ctx.mandatory_host_locks[slot_key] = (snap_occ, "transaction_reseat_unobserved")
                carriers_cannot_reseat.add(snap_occ)
            continue
        if obs.state == OBS_CONFIRMED_OCCUPIED:
            occ_now = obs.occupant
            if _known_carrier(occ_now, snap, aborted_by_id):
                assert occ_now is not None
                ctx.mandatory_host_locks[slot_key] = (occ_now, "transaction_reseat_slot_occupied")
                carriers_cannot_reseat.add(occ_now)
            else:
                ctx.foreign_blocked_slots[slot_key] = "transaction_reseat_slot_occupied"
            continue

        # obs.state == OBS_CONFIRMED_EMPTY
        orig_carrier = snap.carriers_snap[snap_occ].carrier
        try:
            dev_rec.device.place(slot_name, CarrierDescriptor.from_carrier(orig_carrier))
        except Exception as rb_exc:
            obs_after = observe_host_slot(world, dev_rec, slot_name)
            ctx.host_observations[slot_key] = obs_after
            if obs_after.state == OBS_CONFIRMED_OCCUPIED and obs_after.occupant != snap_occ:
                occ_now = obs_after.occupant
                if _known_carrier(occ_now, snap, aborted_by_id):
                    assert occ_now is not None
                    ctx.mandatory_host_locks[slot_key] = (
                        occ_now,
                        f"transaction_reseat_failed:{type(rb_exc).__name__}",
                    )
                    carriers_cannot_reseat.add(occ_now)
                else:
                    ctx.foreign_blocked_slots[slot_key] = (
                        f"transaction_reseat_failed:{type(rb_exc).__name__}"
                    )
            else:
                # Preserve real risk (partial-write-then-throw, obs loss, or closed door) under UNCERTAIN lock.
                ctx.mandatory_host_locks[slot_key] = (
                    snap_occ,
                    f"transaction_reseat_failed:{type(rb_exc).__name__}",
                )
                carriers_cannot_reseat.add(snap_occ)
            continue

        obs_after = observe_host_slot(world, dev_rec, slot_name)
        ctx.host_observations[slot_key] = obs_after
        if obs_after.state == OBS_CONFIRMED_OCCUPIED and obs_after.occupant == snap_occ:
            continue
        if obs_after.state == OBS_CONFIRMED_OCCUPIED and obs_after.occupant != snap_occ:
            occ_now = obs_after.occupant
            if _known_carrier(occ_now, snap, aborted_by_id):
                assert occ_now is not None
                ctx.mandatory_host_locks[slot_key] = (occ_now, "transaction_reseat_unconfirmed")
                carriers_cannot_reseat.add(occ_now)
            else:
                ctx.foreign_blocked_slots[slot_key] = "transaction_reseat_unconfirmed"
        else:
            ctx.mandatory_host_locks[slot_key] = (snap_occ, "transaction_reseat_unconfirmed")
            carriers_cannot_reseat.add(snap_occ)

    return ctx


def reconcile_world_after_host_rollback(
    world: Any,
    snap: Any,
    ctx: HostRollbackContext,
) -> None:
    """Apply one unified, conflict-free recovery plan to WorldSlotIndex, carriers, and clock."""
    snap_carriers: Mapping[str, CarrierRecord] = snap.slot_index_snap["carriers"]
    slot_index = world._slot_index

    # 1. Collect every carrier affected by mandatory host locks, foreign blocks, or host-state mismatches.
    #    Close to a fixed point so no affected carrier ever drops a host slot it physically occupies
    #    or an unobserved host slot it previously locked.
    mandatory_locks: dict[SlotKey, tuple[str, str]] = dict(ctx.mandatory_host_locks)
    affected_cids: set[str] = {cid for cid, _ in mandatory_locks.values()}
    reason_by_cid: dict[str, str] = {}
    for _, (cid, reason) in mandatory_locks.items():
        reason_by_cid.setdefault(cid, reason)

    changed = True
    while changed:
        changed = False
        for cid, snap_rec in snap_carriers.items():
            claimed_slots: list[SlotKey] = []
            if snap_rec.slot is not None:
                claimed_slots.append(snap_rec.slot)
            claimed_slots.extend(snap_rec.candidate_slots)
            for slot_key in claimed_slots:
                if slot_key in mandatory_locks and mandatory_locks[slot_key][0] != cid:
                    if cid not in affected_cids:
                        affected_cids.add(cid)
                        changed = True
                    reason_by_cid.setdefault(cid, "transaction_rollback_displaced_by_host_lock")
                    continue
                if slot_key in ctx.foreign_blocked_slots:
                    if cid not in affected_cids:
                        affected_cids.add(cid)
                        changed = True
                    reason_by_cid.setdefault(cid, "transaction_rollback_displaced_by_foreign_host_slot")
                    continue
                obs = ctx.host_observations.get(slot_key)
                if obs is None:
                    continue
                if snap_rec.state == OCCUPIED and snap_rec.slot == slot_key:
                    if obs.state == OBS_CONFIRMED_EMPTY:
                        if cid not in affected_cids:
                            affected_cids.add(cid)
                            changed = True
                        reason_by_cid.setdefault(cid, "transaction_rollback_host_slot_empty")
                    elif obs.state == OBS_CONFIRMED_OCCUPIED and obs.occupant != cid:
                        if cid not in affected_cids:
                            affected_cids.add(cid)
                            changed = True
                        reason_by_cid.setdefault(cid, "transaction_rollback_host_slot_conflict")
                    elif obs.state == OBS_UNOBSERVED and slot_key in ctx.touched_host_slots:
                        if cid not in affected_cids:
                            affected_cids.add(cid)
                            changed = True
                        reason_by_cid.setdefault(cid, "transaction_rollback_host_slot_unobserved")

        for slot_key, obs in ctx.host_observations.items():
            if slot_key in mandatory_locks or slot_key in ctx.foreign_blocked_slots:
                continue
            if obs.state == OBS_CONFIRMED_OCCUPIED and obs.occupant in affected_cids:
                assert obs.occupant is not None
                mandatory_locks[slot_key] = (obs.occupant, "host_slot_physically_occupied")
                reason_by_cid.setdefault(obs.occupant, "host_slot_physically_occupied")
                changed = True
            elif obs.state == OBS_UNOBSERVED:
                snap_holder = snap.slot_index_snap["slots"].get(slot_key)
                if snap_holder is None:
                    snap_holder = snap.slot_index_snap["uncertain_locks"].get(slot_key)
                if snap_holder in affected_cids:
                    assert snap_holder is not None
                    mandatory_locks[slot_key] = (snap_holder, "host_slot_unobserved_retained")
                    reason_by_cid.setdefault(snap_holder, "host_slot_unobserved_retained")
                    changed = True

    if not affected_cids and not ctx.foreign_blocked_slots:
        return

    # 2. Release ALL old slot and uncertain-lock claims of affected carriers so no stale/dangling locks remain.
    for cid in sorted(affected_cids):
        rec = slot_index._carriers.get(cid)
        if rec is None:
            continue
        if rec.slot is not None and slot_index._slots.get(rec.slot) == cid:
            slot_index._slots[rec.slot] = None
        for held in rec.candidate_slots:
            if slot_index._uncertain_locks.get(held) == cid:
                del slot_index._uncertain_locks[held]

    # 3. Allocate candidate slots globally across 3 priority layers (zero starvation, zero borrowed impossible slots).
    plan_candidates: dict[str, list[SlotKey]] = {cid: [] for cid in affected_cids}
    allocated: dict[SlotKey, str] = {}

    def _slot_available_for_plan(slot_key: SlotKey, cid: str, *, allow_empty_host: bool) -> bool:
        if slot_key not in slot_index._slots:
            return False
        if slot_key in allocated:
            return False
        if slot_key in ctx.foreign_blocked_slots or slot_key in slot_index._blocked_slots:
            return False
        if slot_key in mandatory_locks and mandatory_locks[slot_key][0] != cid:
            return False
        occ = slot_index._slots[slot_key]
        if occ is not None and occ != cid:
            return False
        if slot_key in slot_index._reservations or slot_key in slot_index._source_locks:
            return False
        unc_owner = slot_index._uncertain_locks.get(slot_key)
        if unc_owner is not None and unc_owner != cid:
            return False
        obs = ctx.host_observations.get(slot_key)
        if obs is not None:
            if not allow_empty_host:
                return False
            return obs.state == OBS_CONFIRMED_EMPTY
        return True

    # Layer 1: Mandatory host locks (confirmed stuck, unobserved touched, or failed re-seat).
    for slot_key, (cid, _) in mandatory_locks.items():
        plan_candidates[cid].append(slot_key)
        allocated[slot_key] = cid

    # Layer 2: Displaced / prior-uncertain pre-existing carriers with no mandatory host lock
    #          reclaim ONLY their own surviving pre-tx candidate slots or genuine passive slots
    #          they actually occupied during the aborted tx (never borrowing unrelated or
    #          confirmed-empty host slots).
    for cid in sorted(affected_cids):
        if plan_candidates[cid] or cid not in snap.carriers_snap:
            continue
        snap_rec = snap_carriers.get(cid)
        if snap_rec is not None and snap_rec.state == UNCERTAIN:
            for prev_cand in snap_rec.candidate_slots:
                if _slot_available_for_plan(prev_cand, cid, allow_empty_host=False):
                    plan_candidates[cid].append(prev_cand)
                    allocated[prev_cand] = cid
        if not plan_candidates[cid]:
            for passive_slot in ctx.pre_rb_passive_history.get(cid, ()):
                if _slot_available_for_plan(passive_slot, cid, allow_empty_host=False):
                    plan_candidates[cid].append(passive_slot)
                    allocated[passive_slot] = cid
                    break

    # Layer 3: Pre-existing carriers with mandatory host locks may also retain their own still-free
    #          pre-tx slot(s) (e.g., source bench slot or confirmed-empty source host slot) so
    #          operator confirmation releases source locks cleanly without starving Layer 2 carriers.
    for cid in sorted(affected_cids):
        if not plan_candidates[cid] or cid not in snap.carriers_snap:
            continue
        snap_rec = snap_carriers.get(cid)
        if snap_rec is None:
            continue
        extra_slots: list[SlotKey] = []
        if snap_rec.state == OCCUPIED and snap_rec.slot is not None:
            if snap_rec.slot not in plan_candidates[cid] and _slot_available_for_plan(
                snap_rec.slot, cid, allow_empty_host=True
            ):
                extra_slots.append(snap_rec.slot)
                allocated[snap_rec.slot] = cid
        elif snap_rec.state == UNCERTAIN:
            for prev_cand in snap_rec.candidate_slots:
                if prev_cand not in plan_candidates[cid] and _slot_available_for_plan(
                    prev_cand, cid, allow_empty_host=True
                ):
                    extra_slots.append(prev_cand)
                    allocated[prev_cand] = cid
        if extra_slots:
            plan_candidates[cid] = [*extra_slots, *plan_candidates[cid]]

    # 4. Commit affected carriers and persistent foreign host blocks atomically.
    for slot_key in mandatory_locks:
        slot_index._blocked_slots.pop(slot_key, None)

    for cid in sorted(affected_cids):
        if cid in ctx.aborted_by_id:
            carrier = ctx.aborted_by_id[cid]
            for well_name in list(carrier.plate.wells):
                carrier.plate.wells[well_name] = Well(0.0, 0.0)
        else:
            carrier = snap.carriers_snap[cid].carrier
        candidates = tuple(dict.fromkeys(plan_candidates[cid]))
        reason = reason_by_cid.get(cid, "transaction_rollback_uncertain")
        record = slot_index.set_recovery_uncertain(cid, candidates, reason=reason)
        world._carriers[cid] = carrier
        world._plate_refs[cid] = carrier.plate
        carrier._set_location(record.projected_location)
        if cid not in world._clock._plates:
            cond_provider = (
                world._conditions_provider_for_slot(candidates[0])
                if candidates
                else world._read_ambient_conditions
            )
            world._clock.track(carrier.plate, cond_provider)

    for slot_key, reason in sorted(ctx.foreign_blocked_slots.items()):
        if slot_key in mandatory_locks or slot_key not in slot_index._slots:
            continue
        slot_index.block_slot(slot_key, reason=reason)


__all__ = [
    "HostObservationState",
    "HostRollbackContext",
    "HostSlotObservation",
    "OBS_CONFIRMED_EMPTY",
    "OBS_CONFIRMED_OCCUPIED",
    "OBS_UNOBSERVED",
    "execute_host_rollback_passes",
    "observe_host_slot",
    "reconcile_world_after_host_rollback",
]
