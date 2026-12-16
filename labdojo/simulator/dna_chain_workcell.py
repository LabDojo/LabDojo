"""DNA chain workcell (H4 factory) and its integrated clock (docs/design/dna_chain_design.md sections 2.0 and 3.2).

The kernel builds an IntegratedClock in Workcell.__init__ (run_workcell.py, inside the evaluation fingerprint)
and offers no construction hook, so DnaChainWorkcell replaces the clock after super().__init__ in the four steps
of design section 2.0:

1. build a DnaChainClock from the same arguments the parent passed to IntegratedClock and assign self.clock;
2. point every plate device and reader (the parent's set, run_workcell.py "for device in (...)") at it;
3. track the first plate again; self.ambient depends on self.environment only and is left alone;
4. all of this at time 0, before any job, so the parent's tracking leaves no partial history behind.

Reaction steps send the wells holding DNA chain rule components (dna_samples) to the operator tuples of
DnaChainClock and settle the CFX block window (dna_process); every other component goes through the parent's
time_rule and exposure paths, with the block temperature inside a CFX window. B1a step 2 added the PCR operators,
step 3 the IVT, DNase, ExoSAP, RNA degradation and XTerminator ones (dna_ivt).
"""

from dataclasses import replace

from labdojo.simulator import dna_ivt
from labdojo.simulator import dna_process
from labdojo.simulator import dna_samples
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.run_workcell import Workcell


# Design section 2.0 (review item 7): DNA layouts need well and chamber temperature (time model 2) and additions
# cut at their entry time inside a grid step (event_settled). Not physical parameters: interface constraints.
REQUIRED_CLOCK_OPTIONS = (("clock", "integrated"), ("time_model", 2), ("content_history", "event_settled"))


def check_clock_options(workflow):
    """Raise ValueError unless the workflow sets the three clock options DNA layouts require."""
    for key, required in REQUIRED_CLOCK_OPTIONS:
        if key not in workflow or workflow[key] != required or type(workflow[key]) is not type(required):
            raise ValueError(f"DNA chain workflows need {key} = {required!r}; got {workflow.get(key, '(unset)')!r}")


class DnaChainClock(sample_clock.IntegratedClock):
    """Integrated clock whose reaction and exposure steps send DNA components to well-level operators and settle the
    CFX block window (dna_process.BlockConditions) on the same grid.

    One step function for both places (design sections 2.1.1 and 2.1.2): a reaction step [low, high] of a well is
    a time-ordered list of entries built from the recorded history, a Span per piece outside the block (at the
    well temperature, or the piece's air temperature for a well without one) and, inside a CFX window, the block
    program's spans at the block temperature plus its cycle-end and plate-read events (dna_process.block_entries).
    Non-DNA reaction rules run component by component over the spans, as in IntegratedClock._step_reaction; the
    DNA operators run in time order over the entries, each operator tuple in its own order:

        REACTION_OPERATORS  per span      (well, elapsed_s, temperature_c, conditions)  Taq heat decay, IVT, DNase,
                                                                                         ExoSAP
        EXPOSURE_OPERATORS  per span, after the reaction operators of the same span       RNA degradation, XTerminator
        CYCLE_OPERATORS     per cycle end (well, cycle, activation, conditions)          the PCR engine

    The DNA exposure operators run inside the reaction step, not through the kernel's exposure ledger
    (_Tracked.exposure). That ledger only learns of a component at an event (_record); RNA that IVT makes during a
    long advance would not degrade until the next event, so one wait of 7200 s and ten of 720 s would differ (S18).
    In the reaction step they see every component the moment it exists, on the same grid and with the same
    event_settled entry cuts (IntegratedClock._apply). The exposure path keeps the non-DNA exposure rules only.

    A BlockConditions piece recorded past its window end (a clock that runs ahead of the cycler) is cut at end_s and
    its remainder recorded with the surroundings after the window.
    """

    REACTION_OPERATORS = (dna_process.TAQ_HEAT_DECAY, *dna_ivt.REACTION)
    CYCLE_OPERATORS = (dna_process.PCR_CYCLE,)
    EXPOSURE_OPERATORS = dna_ivt.EXPOSURE
    DNA_RULE_COMPONENTS = dna_samples.REACTION_COMPONENTS | dna_samples.EXPOSURE_COMPONENTS
    _step_bounds = None  # (tracked, low, high) of the reaction step being applied

    # ------------------------------------------------------------------ history

    def _record(self, tracked, time_s):
        conditions = tracked.conditions()
        if not (isinstance(conditions, dna_process.BlockConditions) and conditions.end_s < time_s):
            return super()._record(tracked, time_s)
        source = tracked.conditions
        try:
            if tracked.since < conditions.end_s:
                tracked.conditions = lambda: conditions
                super()._record(tracked, conditions.end_s)
            after = conditions.after if conditions.after is not None else sample_clock.Conditions()
            tracked.conditions = lambda: after
            super()._record(tracked, time_s)
        finally:
            tracked.conditions = source

    def _apply_step(self, name, target, tracked, low, high, *, skip_empty=False):
        if name != "reaction":
            return super()._apply_step(name, target, tracked, low, high, skip_empty=skip_empty)
        outer, self._step_bounds = self._step_bounds, (tracked, low, high)
        try:
            return super()._apply_step(name, target, tracked, low, high, skip_empty=skip_empty)
        finally:
            self._step_bounds = outer

    @staticmethod
    def _history_entries(tracked, low, high):
        """Entries of [low, high] with the clock spans still to be given a well temperature (temperature None)."""
        out = []
        for start, end, conditions, _ in tracked.history:
            if end <= low:
                continue
            if start >= high:
                break
            a, b = max(start, low), min(end, high)
            if b <= a:
                continue
            if isinstance(conditions, dna_process.BlockConditions):
                out += dna_process.block_entries(conditions, a, b)
            else:
                out.append(dna_process.Span(a, b, None, conditions))
        return dna_process.merge_spans(out)

    @staticmethod
    def _for_well(entries, well):
        """Fill the clock spans with the temperature IntegratedClock gives a piece of this well."""
        own = getattr(well, "temperature_c", None)
        return [replace(entry, temperature_c=entry.conditions.temperature_c if own is None else own)
                if isinstance(entry, dna_process.Span) and not entry.on_block else entry for entry in entries]

    @staticmethod
    def _has_block(entries):
        return any(not isinstance(entry, dna_process.Span) or entry.on_block for entry in entries)

    # ------------------------------------------------------------------ reaction

    def _step_reaction(self, tracked, pieces):
        wells = self._wells(tracked)
        if self._step_bounds is None:  # called outside _apply_step: plain pieces, no block window
            history = [dna_process.Span(0.0, duration, None, conditions) for duration, conditions, _ in pieces]
        else:
            history = self._history_entries(*self._step_bounds)
        block = self._has_block(history)
        for name in sorted(wells):
            well = wells[name]
            entries = self._for_well(history, well)
            spans = [entry for entry in entries if isinstance(entry, dna_process.Span)]
            present = getattr(well, "components", sample_state.EMPTY)
            # Same loop as IntegratedClock._step_reaction for every component outside dna_samples.REACTION_COMPONENTS.
            for component in sorted(present):
                if component in dna_samples.REACTION_COMPONENTS or "reaction" not in sample_state.component_type(component).rules:
                    continue
                rule = sample_state.time_rule(component, "reaction")
                for span in spans:
                    well = rule.apply(well, elapsed_s=span.duration, temperature_c=span.temperature_c)
            # A well enters the DNA operators only while it holds a DNA rule component (or sits on the block):
            # a component that has left the well no longer opens the path, as in the parent's exposure step.
            if self.DNA_RULE_COMPONENTS.intersection(present) or (block and well.volume_ul > 0):
                well = self._dna_operators(name, well, entries)
            wells[name] = well

    def _dna_operators(self, name, well, entries):
        for entry in entries:
            if isinstance(entry, dna_process.Span):
                for operator in (*self.REACTION_OPERATORS, *self.EXPOSURE_OPERATORS):
                    well = operator.apply(well, elapsed_s=entry.duration, temperature_c=entry.temperature_c,
                                          conditions=entry.conditions)
            elif isinstance(entry, dna_process.CycleEnd):
                for operator in self.CYCLE_OPERATORS:
                    well = operator.apply(well, cycle=entry.cycle, activation=entry.activation,
                                          conditions=entry.conditions)
            elif entry.conditions.reads is not None:
                dna_process.read_point(entry.conditions.reads, name, entry.index, well)
        return well

    # ------------------------------------------------------------------ exposure

    def _step_sample_types(self, process, tracked, wells, exposure, low, high):
        # DNA exposure components are settled by the reaction step (class docstring); the rest as in the parent,
        # with the CFX window at block temperature.
        others = {key: value for key, value in exposure.items() if key[1] not in dna_samples.EXPOSURE_COMPONENTS}
        if process == "reaction" and self._has_block(self._history_entries(tracked, low, high)):
            return self._block_exposure(tracked, wells, others, low, high)
        return super()._step_sample_types(process, tracked, wells, others, low, high)

    def _block_exposure(self, tracked, wells, exposure, low, high):
        """IntegratedClock._step_sample_types for the reaction process, with the CFX window at block temperature
        (design section 2.1.1 item 2: every exposure rule, not only the DNA ones, is settled inside the window)."""
        for (well_name, component), (_, started) in sorted(exposure.items()):
            well = wells[well_name]
            if component not in well.components or well.volume_ul <= 0:
                continue
            if self.content_history == "event_settled":
                started = tracked.entered.get(well_name, low)
            rule = sample_state.time_rule(component, "exposure")
            for entry in self._for_well(self._history_entries(tracked, max(low, started), high), well):
                if not isinstance(entry, dna_process.Span):
                    continue
                conditions = entry.conditions
                well = rule.apply(well, elapsed_s=entry.duration, temperature_c=entry.temperature_c,
                                  culture=conditions.culture, shaking_accel_m_s2=conditions.shaking_accel_m_s2,
                                  foam_fraction=sample_types.foam_fraction(well))
            wells[well_name] = well


class DnaChainWorkcell(Workcell):
    """Single-plate DNA chain workcell; its qpcr_cycler is a dna_process.PreparativeCycler (B1a step 2), the other DNA
    devices join in later batches. It does not override move_plate, device_job
    or settle (validate_cli_station_hooks_b2)."""

    EXTRA_DEVICE_TYPES = {"qpcr_cycler": dna_process.PreparativeCycler}

    def __init__(self, catalog, layout, workflow):
        check_clock_options(workflow)
        super().__init__(catalog, layout, workflow)
        self._replace_clock(workflow)

    def _replace_clock(self, workflow):
        # Plate devices expose their jobs through the public evaluator ledger truth()["jobs"]. AbsorbanceReader has
        # no public job list (inspect() shows its state only), so the reader check reads its private _jobs dict
        # (absorbance_reader.AbsorbanceReader.__init__); a reader without that attribute counts as job-free.
        busy = [device_id for device_id, device in self.plate_devices.items() if device.truth()["jobs"]]
        busy += [device_id for device_id, device in self.readers.items() if getattr(device, "_jobs", None)]
        if self.time_s != 0 or self.clock.time_s != 0 or self.active_device is not None or busy:
            raise RuntimeError("The DNA chain clock must replace the kernel clock at time 0, before any job")
        # Step 1: the arguments run_workcell.Workcell.__init__ passes to IntegratedClock. check_clock_options has
        # already required time_model and content_history in the workflow, so no default is needed here.
        self.clock = DnaChainClock(seed=workflow["seed"], model=workflow["time_model"],
                                   content_history=workflow["content_history"],
                                   seal_factors=workflow.get("seal_factors"),
                                   temperature_tau_s=workflow.get("plate_thermal_tau_s"))
        # Step 2: the same device set the parent points at its clock.
        for device in (*self.plate_devices.values(), *self.readers.values()):
            device.clock = self.clock
        # Step 3. Track every workcell plate on the replacement clock (design section 8 item 11).
        self.track_plates(self.clock)

    def receive_stock(self, name, volume_ul, components, *, temperature_c=None, align=None):
        """Material handoff into a reagent stock (design section 2.3): settle the workcell, let ``align(time_s)``
        bring the batch layer to the same moment, then create the stock. A stock that has been drawn from is never
        overwritten; the handoff must use a new name."""
        if not isinstance(name, str) or not name:
            raise ValueError("A received stock needs a name")
        if type(volume_ul) not in (int, float) or not volume_ul > 0 or volume_ul == float("inf"):
            raise ValueError(f"Invalid {name} volume_ul: {volume_ul!r}")
        if name in self.stocks:
            original = self.stocks[name]["volume_ul"]
            if self.stock_volumes.get(name) != original or self.actual_stock_volumes.get(name) != original:
                raise ValueError(f"Stock {name} has been drawn from; receive the handoff into a new stock name")
        contents = sample_state.components(components)
        if temperature_c is not None:
            sample_state.check_temperature(temperature_c)
        self.settle()
        if align is not None:
            align(self.time_s)
        stock = {"volume_ul": float(volume_ul), "dye_mM": 0.0, "components": contents}
        room = self.environment["temperature_c"] if self.environment is not None else None
        if temperature_c is not None or room is not None:
            stock["temperature_c"] = temperature_c if temperature_c is not None else room
        self.stocks = {**self.stocks, name: stock}
        self.stock_volumes[name] = float(volume_ul)
        self.actual_stock_volumes[name] = float(volume_ul)
        return stock


WORKCELL = DnaChainWorkcell
