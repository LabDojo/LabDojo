"""Apply a validated single-plate water/dye transfer in two physical stages."""
from copy import deepcopy
from dataclasses import dataclass, replace

from labdojo.simulator import liquid_model, sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.liquid_model import Tip


class DispenseInterrupted(ValueError):
    """The tip contains liquid and the destination has not been changed."""


def settle_transfer_wells(clock, plate, commands):
    """Settle the destinations and any plate sources for one pipette batch."""
    if clock is not None and clock.content_history == "event_settled":
        names = {name for command in commands for key, name in command.items() if key in ("well", "source_well")}
        clock.settle_wells(plate, names)


@dataclass
class Transfer:
    command: dict
    knobs: dict
    source_after: object
    dest_after: object
    tip_after: Tip
    loaded_tip: Tip
    stock_drawn_ul: float
    aspirate_s: float
    dispense_s: float
    record: dict | None = None


@dataclass(kw_only=True)
class SettledTransfer(Transfer):
    """An inert staged transfer whose physical writes use the integrated sample clock."""

    source_before: Well | None
    dest_before: Well
    incoming_temperature_c: float | None
    dispense_inhomogeneity: float | None
    non_target_components: frozenset[str] = frozenset()

    def apply_to(self, current, tip, capacity_ul):
        if tip != self.loaded_tip:
            raise ValueError("The loaded tip changed after aspiration")
        current = current if current is not None else Well(0, 0)
        if current == self.dest_before:
            # Well equality excludes its lineage tag, which the completion hook reads from the actual well.
            return replace(self.dest_after, sample_id=current.sample_id), self.record
        strength = self.dispense_inhomogeneity
        if strength is None:
            raise ValueError("The target changed after preflight and this dispense requires its original contents")

        # A plain dispense does not sample the target into the tip. The already loaded tip and its
        # fixed residual determine the delivery even when the target now holds different inert liquid.
        record = self.record
        if record is None:
            if current.droplet_ul or current.strata:
                raise ValueError("The changed target must have no droplets or continuous profile")
            delivered_ul = tip.film_ul - self.tip_after.film_ul
            delivered_dye = tip.film_dye_nmol - self.tip_after.film_dye_nmol
        else:
            delivered_ul = record["dispensed_ul"]
            delivered_dye = record["dye_dispensed_nmol"]
        _, delivered_components = liquid_model._split_held(tip.film_components, tip.film_ul, self.tip_after.film_ul)
        total_ul = current.volume_ul + delivered_ul
        if total_ul > capacity_ul:
            raise ValueError("The changed target has insufficient capacity for the loaded tip")
        total_dye = current.dye_nmol + delivered_dye
        if record is None:
            u = ((strength * delivered_ul + current.inhomogeneity * current.volume_ul) / total_ul
                 if strength and total_ul else 0.0)
        elif current.volume_ul > 0 and total_ul > 0:
            c_in = liquid_model._concentration(delivered_ul, delivered_dye)
            c_well = liquid_model._concentration(current.volume_ul, current.dye_nmol)
            top = max(c_in, c_well)
            contrast = abs(c_in - c_well) / top if top > 0 else 0.0
            contrast = liquid_model._solute_contrast(contrast, delivered_components, delivered_ul, current)
            u = strength * contrast * (delivered_ul / total_ul) + current.inhomogeneity * (current.volume_ul / total_ul)
        else:
            u = 0.0
        u = min(1.0, max(0.0, u))
        if record is not None:
            # The standard receipt includes a zero row for components present only in the destination.
            record = record | {"u_after_dispense": u, "u_after_mix": u}
            previous_rows = record.pop("components", {})
            names = self.non_target_components | current.components.keys()
            if names:
                record["components"] = {
                    name: previous_rows[name] if name in previous_rows else
                    dict.fromkeys(("aspirated", "dispensed", "source_drawn", "discarded_tip"), 0.0)
                    for name in sorted(names)
                }
        lateral = current.lateral_contrast * (current.dye_nmol / total_dye) if total_dye else 0.0
        temperature = sample_state.mix_temperature(
            current.volume_ul, current.temperature_c, delivered_ul, self.incoming_temperature_c)
        return replace(current, volume_ul=total_ul, dye_nmol=total_dye, inhomogeneity=u,
                       components=sample_state.combine(current.components, delivered_components),
                       lateral_contrast=lateral, temperature_c=temperature), record


def _advance_stage(cell, duration_s, well):
    cell.time_s += duration_s
    cell.settle()
    if well is not None:
        cell.clock.settle_wells(cell.plate, well)


class TransferExecution:
    lineage_tracers = None  # Also the default for executors restored from earlier snapshots.

    def __init__(self, devices, fail_dispense, *, lineage_tracers=None):
        self.devices = devices
        self.fail_dispense = fail_dispense
        if lineage_tracers is not None:
            self.lineage_tracers = lineage_tracers
            self.lineage_receipts = []
        self.waste_ul = 0.0
        self.waste_dye_nmol = 0.0
        self.waste_components = {}
        self.aspirations = 0
        self.pending = None
        self.completed_in_batch = 0

    def inspect(self):
        if not self.pending:
            return None
        command = self.pending.command
        return {"stage": "aspirated", "target_well": command["well"],
                "nominal_tip_ul": command["volume_ul"]}

    def _record_lineage_receipt(self, plate_id, transfer, stage, seq, actual):
        """Store physical details with the evaluator, linked to the committed lineage event."""
        command = transfer.command
        source = ("stock", command["stock"]) if "stock" in command else (plate_id, command["source_well"])
        receipt = {"seq": seq, "aspiration": self.aspirations, "stage": stage, "source": source,
                   "target": (plate_id, command["well"]), "actual": actual}
        if transfer.record is not None:
            receipt["liquid_record_key"] = transfer.record["event_key"]
        self.lineage_receipts.append(receipt)

    def run(self, cell, transfers, *, after_write=None):
        self.completed_in_batch = 0
        clock = cell.clock
        event_settled = clock is not None and clock.content_history == "event_settled"
        try:
            if self.devices:
                self.devices.check_tips(sum(t.knobs["tip"] == "new" for t in transfers))
            if not transfers or not isinstance(transfers[0], SettledTransfer):
                settle_transfer_wells(clock, cell.plate, (transfer.command for transfer in transfers))
            for transfer in transfers:
                command = transfer.command
                settled_stages = isinstance(transfer, SettledTransfer)
                source_well = command.get("source_well")
                if settled_stages:
                    if source_well is not None and cell.plate.wells.get(source_well) != transfer.source_before:
                        raise ValueError("The source well changed after preflight")
                    _advance_stage(cell, transfer.aspirate_s, source_well)
                    if source_well is not None and cell.plate.wells.get(source_well) != transfer.source_before:
                        raise ValueError("The source well changed during aspiration before the liquid was drawn")
                if self.devices:
                    self.devices.aspirate(transfer)
                if self.lineage_tracers is not None:
                    before_tip = cell.tip
                    before_source = (cell.actual_stock_volumes[command["stock"]] if "stock" in command else
                                     cell.plate.wells.get(command["source_well"]))
                if transfer.knobs["tip"] == "new":
                    cell.tips_used += 1
                if "stock" in command:
                    stock = command["stock"]
                    cell.stock_volumes[stock] -= command["volume_ul"]
                    cell.actual_stock_volumes[stock] -= transfer.stock_drawn_ul
                else:
                    source = command["source_well"]
                    cell.plate.wells[source] = transfer.source_after
                    if cell.error_model:
                        cell.nominal_ul[source] -= command["volume_ul"]
                cell.tip = transfer.loaded_tip
                if not settled_stages:
                    cell.time_s += transfer.aspirate_s
                if cell.error_model:
                    cell.transfer_count += 1
                self.aspirations += 1
                self.pending = transfer
                if self.lineage_tracers is not None:
                    seq, actual = cell._lineage_native_aspirated(transfer, before_source, before_tip)
                    self._record_lineage_receipt(cell.plate.id, transfer, "aspirate", seq, actual)
                self._finish(cell, interrupt=self.aspirations == self.fail_dispense)
                self.completed_in_batch += 1
            if event_settled and after_write is not None:
                after_write()
        finally:
            if event_settled:
                clock.commit_settlements(cell.plate)

    def discard(self, cell):
        if self.pending is None:
            raise ValueError("No interrupted dispense")
        if self.devices:
            self.devices.discard()
        transfer, tip = self.pending, cell.tip
        if isinstance(transfer, SettledTransfer):
            cell.settle()
        self.waste_ul += tip.film_ul
        self.waste_dye_nmol += tip.film_dye_nmol
        discarded = sample_state.combine(tip.film_components, tip.surface_components)
        for name, item in discarded.items():
            self.waste_components[name] = self.waste_components.get(name, 0.0) + item.amount
        cell.tip = None
        self.pending = None
        if self.lineage_tracers is not None:
            seq, actual = cell._lineage_native_discarded(transfer, tip, discarded)
            self._record_lineage_receipt(cell.plate.id, transfer, "discard", seq, actual)

    def finish(self, cell, interrupt=False):
        try:
            self._finish(cell, interrupt=interrupt)
        finally:
            if cell.clock is not None and cell.clock.content_history == "event_settled":
                cell.clock.commit_settlements(cell.plate)

    def _finish(self, cell, interrupt):
        transfer = self.pending
        if transfer is None:
            raise ValueError("No interrupted dispense")
        if self.devices:
            self.devices.dispense(transfer, interrupt=interrupt)
        elif interrupt:
            raise DispenseInterrupted("Dispense interrupted after aspiration; inspect the loaded tip")
        well = transfer.command["well"]
        clock = cell.clock
        settled_stages = isinstance(transfer, SettledTransfer)
        if settled_stages:
            cell._validate_native_lineage_inputs(self.lineage_tracers, dispense_well=well)
            before = cell.plate.wells.get(well)
            capacity_ul = cell.plate.well_capacity_ul
            if cell.environment is not None:
                # Preview the commit boundary on a copy. The fixed conditions callback
                # continues to read the original workcell.
                preview_clock, preview_plate = deepcopy((clock, cell.plate), {id(cell): cell})
                preview_clock.advance_to(cell.time_s + transfer.dispense_s)
                target = preview_clock.settle_wells(preview_plate, well).get(well)
                if target is not None and target.volume_ul == 0 and target.dye_nmol:
                    raise ValueError("Native transfer lineage with a bench environment cannot dispense into dry dye")
                preview, _ = transfer.apply_to(target, cell.tip, capacity_ul)
                if preview.volume_ul > capacity_ul:
                    raise ValueError("The changed target has insufficient capacity for the loaded tip")
            else:
                dest_after, record = transfer.apply_to(before, cell.tip, capacity_ul)
            _advance_stage(cell, transfer.dispense_s, well)
            settled = cell.plate.wells.get(well)
            if cell.environment is not None or settled != before:
                dest_after, record = transfer.apply_to(settled, cell.tip, capacity_ul)
            if settled is None:
                # A missing well has no settlement to commit until its empty base is registered.
                cell.plate.wells[well] = Well(0, 0)
                clock.settle_wells(cell.plate, well)
        else:
            dest_after, record = transfer.dest_after, transfer.record
        if not settled_stages and clock is not None and clock.content_history == "event_settled":
            # The ordinary adapter has no changing bench environment, so its precomputed result
            # still applies. The opt-in staged executor above settles at the physical write instead.
            clock.settle_wells(cell.plate, well)
        if self.lineage_tracers is not None:
            before_dest, before_tip = cell.plate.wells.get(well), cell.tip
        cell.plate.wells[well] = dest_after
        cell.tip = transfer.tip_after
        if cell.error_model:
            cell.nominal_ul[well] = cell.nominal_ul.get(well, 0) + transfer.command["volume_ul"]
            cell.liquid_records = getattr(cell, "liquid_records", [])
            cell.liquid_records.append(record)
        if not settled_stages:
            cell.time_s += transfer.dispense_s
        self.pending = None
        if self.lineage_tracers is not None:
            seq, actual = cell._lineage_native_dispensed(transfer, before_dest, before_tip, record)
            self._record_lineage_receipt(cell.plate.id, transfer, "dispense", seq, actual)
