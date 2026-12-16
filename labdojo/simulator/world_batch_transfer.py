"""Atomic batch true-physics liquid transfer primitive for LabWorld (P0-3).

Delegates each transfer in a batch to ``labdojo.simulator.liquid_model.transfer``
so systematic bias, random CV, viscous lag, liquid-class wall film, and tip
discard waste are computed by the canonical liquid model. A single
``capture_world_snapshot`` wraps the entire batch so any error mid-batch rolls
back every carrier, clock settlement, and lineage event atomically.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from typing import Any

from labdojo.simulator import lineage as lin
from labdojo.simulator import liquid_model as lm
from labdojo.simulator import pipetting
from labdojo.simulator import sample_state as ss
from labdojo.simulator.labware import Well
from labdojo.simulator.world_deadlines import MAX_TIME_US, SettlementEvent, seconds_to_us
from labdojo.simulator.world_slots import SlotError
from labdojo.simulator.world_transactions import (
    _check_carrier_accessible_for_liquid,
    _check_nonempty_str,
    _check_nonnegative_finite,
    _check_positive_finite,
    _check_well_declared,
    _clean_agent_label,
    _normalize_public_params,
    capture_world_snapshot,
    restore_world_snapshot,
)


@dataclass(frozen=True)
class BatchTransferReceipt:
    """DualView receipt for ``LabWorld.transfer_plate_batch`` (S2-clean inspect, full truth)."""

    op: str
    status: str
    time_s: float
    time_us: int
    instrument: str
    liquid_class: str
    tip_policy: str
    transfer_count: int
    total_commanded_ul: float
    pairs: tuple[dict[str, Any], ...]
    params: Mapping[str, Any]
    # Evaluator-only host truth fields:
    step_truths: tuple[dict[str, Any], ...]
    total_aspirated_ul: float
    total_delivered_ul: float
    total_waste_ul: float
    total_overflow_ul: float
    waste_components: Mapping[str, float]
    event_seqs: tuple[int, ...]
    settled_before_end: tuple[SettlementEvent, ...] = ()

    def inspect(self) -> dict[str, Any]:
        """Public S2-safe receipt exposing only nominal commanded parameters."""
        return {
            "op": self.op,
            "status": self.status,
            "time_s": self.time_s,
            "time_us": self.time_us,
            "instrument": self.instrument,
            "liquid_class": self.liquid_class,
            "tip_policy": self.tip_policy,
            "transfer_count": self.transfer_count,
            "total_commanded_ul": round(self.total_commanded_ul, 6),
            "pairs": [dict(p) for p in self.pairs],
            "params": dict(self.params),
        }

    def truth(self) -> dict[str, Any]:
        """Host-only truth including actual aspirated/delivered volumes and tip film waste."""
        return {
            **self.inspect(),
            "step_truths": [deepcopy(s) for s in self.step_truths],
            "total_aspirated_ul": self.total_aspirated_ul,
            "total_delivered_ul": self.total_delivered_ul,
            "total_waste_ul": self.total_waste_ul,
            "total_overflow_ul": self.total_overflow_ul,
            "waste_components": dict(self.waste_components),
            "event_seqs": list(self.event_seqs),
            "settled_before_end_count": len(self.settled_before_end),
        }


def _parse_transfer_item(
    raw: Any,
    *,
    default_liquid: str,
    default_tip: str,
    idx: int,
) -> tuple[str, str, str, str, float, str, str | None, Mapping[str, Any] | None]:
    if isinstance(raw, Mapping):
        src_cid = _check_nonempty_str(
            raw.get("src_carrier_id", raw.get("source_carrier")), name=f"transfers[{idx}].src_carrier_id"
        )
        src_w = _check_nonempty_str(
            raw.get("src_well", raw.get("source_well")), name=f"transfers[{idx}].src_well"
        )
        dst_cid = _check_nonempty_str(
            raw.get("dst_carrier_id", raw.get("target_carrier")), name=f"transfers[{idx}].dst_carrier_id"
        )
        dst_w = _check_nonempty_str(
            raw.get("dst_well", raw.get("target_well")), name=f"transfers[{idx}].dst_well"
        )
        vol_ul = _check_positive_finite(raw.get("volume_ul"), name=f"transfers[{idx}].volume_ul")
        liq = str(raw.get("liquid_class", raw.get("liquid", default_liquid)))
        tip_ov = raw.get("tip")
        knobs_ov = raw.get("knobs")
        return src_cid, src_w, dst_cid, dst_w, vol_ul, liq, (str(tip_ov) if tip_ov is not None else None), knobs_ov
    if isinstance(raw, (tuple, list)) and len(raw) == 5:
        src_cid = _check_nonempty_str(raw[0], name=f"transfers[{idx}][0]")
        src_w = _check_nonempty_str(raw[1], name=f"transfers[{idx}][1]")
        dst_cid = _check_nonempty_str(raw[2], name=f"transfers[{idx}][2]")
        dst_w = _check_nonempty_str(raw[3], name=f"transfers[{idx}][3]")
        vol_ul = _check_positive_finite(raw[4], name=f"transfers[{idx}][4]")
        return src_cid, src_w, dst_cid, dst_w, vol_ul, default_liquid, None, None
    raise ValueError(
        f"transfers[{idx}] must be a 5-tuple (src_carrier, src_well, dst_carrier, dst_well, volume_ul) or mapping"
    )


def _valid_liquid_classes() -> frozenset[str]:
    return frozenset((*lm.LIQUIDS, *pipetting.LIQUID_TYPES))


def execute_transfer_plate_batch(
    world: Any,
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
    """Execute a batch of true-physics transfers via ``liquid_model.transfer`` with atomic rollback."""
    instrument_name = _check_nonempty_str(device_id, name="device_id")
    if not transfers or isinstance(transfers, (str, bytes)):
        raise ValueError("transfers must be a non-empty sequence of transfer specifications")
    allowed_liquids = _valid_liquid_classes()
    base_liquid = _check_nonempty_str(liquid_class, name="liquid_class")
    if base_liquid not in allowed_liquids:
        raise ValueError(f"Unknown liquid_class {base_liquid!r}; allowed: {sorted(allowed_liquids)}")
    if tip_policy not in ("new", "reuse"):
        raise ValueError(f"tip_policy must be 'new' or 'reuse', got {tip_policy!r}")
    dur_s = _check_nonnegative_finite(duration_s, name="duration_s")
    dur_us = seconds_to_us(dur_s, name="duration_s")
    if world.time_us + dur_us > MAX_TIME_US:
        raise ValueError(f"duration_s ({dur_s}) exceeds MAX_TIME_US from {world.time_s} s")
    clean_label = _clean_agent_label(label)
    frozen_params = _normalize_public_params(params)
    if _after_step_hook is not None and not callable(_after_step_hook):
        raise TypeError("_after_step_hook must be callable or None")

    # 1. Public pre-checks across the whole batch (zero peeking at hidden well volumes).
    parsed_items = [
        _parse_transfer_item(item, default_liquid=base_liquid, default_tip=tip_policy, idx=idx)
        for idx, item in enumerate(transfers)
    ]
    for idx, (src_cid, src_w, dst_cid, dst_w, vol_ul, step_liq, step_tip, step_knobs_ov) in enumerate(parsed_items):
        if step_liq not in allowed_liquids:
            raise ValueError(f"transfers[{idx}] unknown liquid_class {step_liq!r}")
        if step_tip is not None and step_tip not in ("new", "reuse"):
            raise ValueError(f"transfers[{idx}] tip must be 'new' or 'reuse', got {step_tip!r}")
        src_carrier, _ = _check_carrier_accessible_for_liquid(world, src_cid, role="source")
        dst_carrier, _ = _check_carrier_accessible_for_liquid(world, dst_cid, role="target")
        _check_well_declared(src_carrier, src_w, role="source")
        _check_well_declared(dst_carrier, dst_w, role="target")
        if src_carrier.id == dst_carrier.id and src_w == dst_w:
            raise SlotError(
                "CommandRejected",
                f"Self-transfer on {src_carrier.id}:{src_w} is not permitted in transfer_plate_batch",
                "specify distinct source and destination wells",
            )
        if vol_ul > dst_carrier.well_capacity_ul:
            raise ValueError(
                f"transfers[{idx}] volume_ul ({vol_ul}) exceeds destination capacity ({dst_carrier.well_capacity_ul} uL)"
            )
        if step_knobs_ov is not None:
            lm.validate_knobs(dict(step_knobs_ov))

    seed_int = world.seed if isinstance(world.seed, int) and not isinstance(world.seed, bool) else 0
    resolved_machine = dict(machine) if machine is not None else lm.sample_machine(seed_int)
    base_knobs = lm.validate_knobs(dict(knobs) if knobs is not None else {"tip": "new"})

    # 2. Advance accepted batch duration before atomic commit.
    settled_before_end: tuple[SettlementEvent, ...] = ()
    if dur_us > 0:
        adv_report = world.advance_by_us(dur_us)
        settled_before_end = adv_report.settled
        for src_cid, _sw, dst_cid, _dw, *_ in parsed_items:
            _check_carrier_accessible_for_liquid(world, src_cid, role="source")
            _check_carrier_accessible_for_liquid(world, dst_cid, role="target")

    # 3. Single atomic snapshot & execution across the entire batch.
    tx_snap = capture_world_snapshot(world)
    try:
        clock = world._clock
        log = world._lineage
        now_s = world.time_s
        now_us = world.time_us

        tip: lm.Tip | None = None
        pairs: list[dict[str, Any]] = []
        step_truths: list[dict[str, Any]] = []
        event_seqs: list[int] = []
        total_commanded_ul = 0.0
        total_aspirated_ul = 0.0
        total_delivered_ul = 0.0
        total_waste_ul = 0.0
        total_overflow_ul = 0.0
        waste_comp_totals: dict[str, float] = {}

        def _acc_waste(vol: float, comps: Mapping[str, ss.ComponentState]) -> None:
            nonlocal total_waste_ul
            total_waste_ul += float(vol)
            for cname, item in comps.items():
                waste_comp_totals[cname] = waste_comp_totals.get(cname, 0.0) + float(item.amount)

        for idx, (src_cid, src_w, dst_cid, dst_w, vol_ul, step_liq, step_tip, step_knobs_ov) in enumerate(parsed_items):
            src_carrier = world.get_carrier(src_cid)
            dst_carrier = world.get_carrier(dst_cid)
            if src_w not in src_carrier.plate.wells:
                src_carrier.plate.wells[src_w] = Well(0.0, 0.0)
            if dst_w not in dst_carrier.plate.wells:
                dst_carrier.plate.wells[dst_w] = Well(0.0, 0.0)

            same_plate = src_carrier.plate is dst_carrier.plate
            if same_plate:
                settled = clock.settle_wells(src_carrier.plate, (src_w, dst_w))
                settled_src, settled_dst = settled[src_w], settled[dst_w]
            else:
                settled_src = clock.settle_wells(src_carrier.plate, (src_w,))[src_w]
                settled_dst = clock.settle_wells(dst_carrier.plate, (dst_w,))[dst_w]

            step_knobs = lm.validate_knobs(dict(step_knobs_ov)) if step_knobs_ov is not None else dict(base_knobs)
            if step_tip is not None:
                step_knobs["tip"] = step_tip
            elif tip_policy == "new" or tip is None:
                step_knobs["tip"] = "new"
            else:
                step_knobs["tip"] = "reuse"

            area = float(dst_carrier.well_area_mm2 or src_carrier.well_area_mm2 or 34.8)
            event_key = (instrument_name, now_us, idx, src_carrier.id, src_w, dst_carrier.id, dst_w)
            prev_tip = tip
            tr = lm.transfer(
                settled_src,
                settled_dst,
                tip,
                vol_ul,
                step_knobs,
                resolved_machine,
                well_area_mm2=area,
                event_key=event_key,
                liquid=step_liq,
                aspirate_column=aspirate_column,
            )
            tip = tr.tip
            rec = tr.record
            aspirated_ul = float(rec["aspirated_ul"])
            delivered_ul = float(rec["dispensed_ul"])
            discarded_ul = float(rec["discarded_tip_ul"])
            dripped_ul = float(rec.get("pipetting", {}).get("dripped_ul", 0.0))
            discarded_comps: Mapping[str, ss.ComponentState] = (
                ss.combine(prev_tip.film_components, prev_tip.surface_components)
                if (step_knobs["tip"] == "new" and prev_tip is not None)
                else ss.EMPTY
            )
            new_src = tr.source
            new_dst = tr.dest

            # Clamp destination to carrier capacity; account overflow strictly as waste.
            overflow_ul = 0.0
            overflow_comps: Mapping[str, ss.ComponentState] = ss.EMPTY
            if new_dst.volume_ul > dst_carrier.well_capacity_ul + 1e-12:
                overflow_ul = new_dst.volume_ul - dst_carrier.well_capacity_ul
                ov_frac = min(1.0, overflow_ul / new_dst.volume_ul)
                kept_c, overflow_comps = ss.split(new_dst.components, ov_frac)
                new_dst = replace(
                    new_dst,
                    volume_ul=dst_carrier.well_capacity_ul,
                    dye_nmol=new_dst.dye_nmol * (1.0 - ov_frac),
                    droplet_ul=min(new_dst.droplet_ul, dst_carrier.well_capacity_ul),
                    components=kept_c,
                )
            total_overflow_ul += overflow_ul

            _acc_waste(discarded_ul + dripped_ul, discarded_comps)
            if overflow_ul > 0.0:
                _acc_waste(overflow_ul, overflow_comps)

            # Per-event lineage volume deficit matches exact inputs - outputs
            # ((settled_dst + aspirated_ul) - new_dst == (aspirated_ul - delivered_ul) + overflow_ul);
            # aspirated_ul - delivered_ul already accounts for this step's drip and tip film, so
            # adding prior-tip discarded_ul or dripped_ul here would double-count losses.
            step_loss_ul = max(0.0, (settled_dst.volume_ul + aspirated_ul) - new_dst.volume_ul)
            ev_seq: int | None = None
            if log is not None:
                src_sid = lin.held(
                    log,
                    src_carrier.id,
                    src_w,
                    settled_src,
                    time_s=now_s,
                    origin="plate",
                    visible=log.agent_view,
                )
                carried_dst = getattr(settled_dst, "sample_id", "")
                existing_dst = carried_dst if log.owns(carried_dst) else log.at(dst_carrier.id, dst_w)
                if existing_dst:
                    parents = tuple(dict.fromkeys((existing_dst, src_sid)))
                    op_name = "merge" if len(parents) > 1 else "transfer"
                    inputs_arg = [(existing_dst, settled_dst.volume_ul), (src_sid, aspirated_ul)]
                else:
                    has_hidden = (
                        settled_dst.volume_ul > 0.0
                        or settled_dst.dye_nmol > 0.0
                        or bool(settled_dst.components)
                    )
                    if has_hidden:
                        prev_dst = log.new_node(origin="plate", visible=False)
                        log.record(
                            "origin",
                            instrument="plate",
                            time_s=now_s,
                            outputs=[(prev_dst, (dst_carrier.id, dst_w), settled_dst.volume_ul)],
                        )
                        parents = tuple(dict.fromkeys((prev_dst, src_sid)))
                        inputs_arg = [(prev_dst, settled_dst.volume_ul), (src_sid, aspirated_ul)]
                    else:
                        parents = (src_sid,)
                        inputs_arg = [(src_sid, aspirated_ul)]
                    op_name = "transfer"
                dst_sid = log.new_node(parents, label=clean_label, visible=log.agent_view)
                ev = log.record(
                    op_name,
                    instrument=instrument_name,
                    time_s=now_s,
                    inputs=inputs_arg,
                    outputs=[(dst_sid, (dst_carrier.id, dst_w), new_dst.volume_ul)],
                    params={
                        **dict(frozen_params),
                        "batch_index": idx,
                        "liquid_class": step_liq,
                        "tip": step_knobs["tip"],
                    },
                    set_volume_ul=vol_ul,
                    loss_ul=step_loss_ul,
                )
                ev_seq = ev.seq
                event_seqs.append(ev_seq)
                new_src = lin.tag(new_src, src_sid)
                log.place(src_sid, src_carrier.id, src_w)
                new_dst = lin.tag(new_dst, dst_sid)
                if new_dst.components:
                    lin.record_well_component_receipts(log, ev.seq, dst_sid, "target", new_dst)

            src_carrier.plate.wells[src_w] = new_src
            dst_carrier.plate.wells[dst_w] = new_dst
            if same_plate:
                clock.commit_settlements(src_carrier.plate)
            else:
                clock.commit_settlements(src_carrier.plate)
                clock.commit_settlements(dst_carrier.plate)

            total_commanded_ul += vol_ul
            total_aspirated_ul += aspirated_ul
            total_delivered_ul += delivered_ul
            pairs.append(
                {
                    "index": idx,
                    "source": [src_carrier.id, src_w],
                    "target": [dst_carrier.id, dst_w],
                    "set_volume_ul": vol_ul,
                    "liquid_class": step_liq,
                    "tip": step_knobs["tip"],
                }
            )
            st = {
                "index": idx,
                "source": [src_carrier.id, src_w],
                "target": [dst_carrier.id, dst_w],
                "set_volume_ul": vol_ul,
                "aspirated_ul": aspirated_ul,
                "delivered_ul": delivered_ul,
                "tip_film_ul": float(tip.film_ul) if tip is not None else 0.0,
                "discarded_ul": discarded_ul,
                "overflow_ul": overflow_ul,
                "conditions": list(rec.get("conditions", ())),
                "event_seq": ev_seq,
            }
            step_truths.append(st)
            if _after_step_hook is not None:
                _after_step_hook(idx, st)

        # Discard final tip residual film into waste accounting for exact mass/volume balance.
        if drop_final_tip and tip is not None and (tip.film_ul > 0.0 or tip.film_components or tip.surface_components):
            final_comps = ss.combine(tip.film_components, tip.surface_components)
            _acc_waste(tip.film_ul, final_comps)

        receipt = BatchTransferReceipt(
            op="transfer_plate_batch",
            status="completed",
            time_s=now_s,
            time_us=now_us,
            instrument=instrument_name,
            liquid_class=base_liquid,
            tip_policy=tip_policy,
            transfer_count=len(parsed_items),
            total_commanded_ul=total_commanded_ul,
            pairs=tuple(pairs),
            params=frozen_params,
            step_truths=tuple(step_truths),
            total_aspirated_ul=total_aspirated_ul,
            total_delivered_ul=total_delivered_ul,
            total_waste_ul=total_waste_ul,
            total_overflow_ul=total_overflow_ul,
            waste_components=dict(waste_comp_totals),
            event_seqs=tuple(event_seqs),
            settled_before_end=settled_before_end,
        )
        world._public_receipts.append(receipt.inspect())
        world._host_transactions.append(receipt.truth())
        if log is not None:
            log.pending = None
        return receipt
    except BaseException:
        restore_world_snapshot(world, tx_snap)
        raise


__all__ = [
    "BatchTransferReceipt",
    "execute_transfer_plate_batch",
]
