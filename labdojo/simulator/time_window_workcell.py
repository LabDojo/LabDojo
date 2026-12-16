"""H4 workcell factory for opt-in time-window development layouts."""

from collections import defaultdict

from labdojo.simulator.culture_devices import CultureImager, CultureIncubator
from labdojo.simulator.device_commands import DefinedExecutionError
from labdojo.simulator.run_workcell import Workcell
from labdojo.simulator.sample_clock import Conditions


def pre_dispense_well(clock, plate, name):
    """Return the settled pre-edit well, or None if it was absent at settlement."""
    tracked = clock._plates.get(plate.id)
    if tracked is not None and tracked.plate is plate:
        if name in tracked.pending:
            return tracked.pending[name][1]
        if name not in tracked.seen:
            return None
    raise RuntimeError(f"No pending settlement for plate {plate.id}, well {name} before dispense")


def _time_window_process(layout):
    declarations = []
    for device, instance in layout["devices"].items():
        if "process" not in instance:
            continue
        process = instance["process"]
        if process == "pellet":
            raise NotImplementedError(f"{device}: time-window process {process!r} is not implemented")
        if process not in ("tmb", "culture"):
            raise ValueError(f"{device}: unknown time-window process {process!r}")
        declarations.append(process)
    if len(declarations) > 1:
        raise ValueError("At most one device may declare a time-window process")
    return declarations[0] if declarations else None


def _culture_workflow(workflow):
    # Import the prototype and its components before Workcell decodes any wells.
    from labdojo.simulator.culture_clock import seeded_components

    initial = {}
    for name, spec in workflow.get("initial_wells", {}).items():
        well = dict(spec)
        seeded = well.pop("culture_seeded", False)
        if type(seeded) is not bool:
            raise ValueError(f"{name}: culture_seeded must be a boolean")
        if seeded:
            well["components"] = dict(well.get("components", {})) | seeded_components(workflow["seed"], name)
        initial[name] = well
    return workflow | {"initial_wells": initial}


class TimeWindowWorkcell(Workcell):
    EXTRA_DEVICE_TYPES = Workcell.EXTRA_DEVICE_TYPES | {
        CultureIncubator.key: CultureIncubator,
        CultureImager.key: CultureImager,
    }

    def __init__(self, catalog, layout, workflow):
        process = _time_window_process(layout)
        if process == "tmb":
            # Register TMB components before Workcell decodes the initial wells from TOML.
            from labdojo.simulator import tmb_color_development  # noqa: F401
        elif process == "culture":
            workflow = _culture_workflow(workflow)
        super().__init__(catalog, layout, workflow)
        self.allows_well_transfer = process is None
        if process is not None:
            self._clock_swap_pending = True
            try:
                if process == "tmb":
                    self._install_tmb_clock(workflow)
                else:
                    self._install_culture_clock(workflow)
            finally:
                del self._clock_swap_pending

    def _require_clock_swap(self, label):
        if (not getattr(self, "_clock_swap_pending", False) or self.time_s != 0.0
                or (self.clock is not None and self.clock.time_s != 0.0)):
            raise RuntimeError(f"{label} clock can only be installed during construction at t = 0")
        if self.clock is None:
            raise ValueError(f"{label} requires an integrated workcell clock")

    def _track_clock(self):
        self.track_plates(self.clock)
        for device in (*self.plate_devices.values(), *self.readers.values()):
            device.clock = self.clock

    def _install_tmb_clock(self, workflow):
        self._require_clock_swap("TMB")

        from labdojo.simulator import tmb_color_development as tmb

        self.ambient = Conditions(temperature_c=tmb.parameter("room_temperature"))
        self.clock = tmb.TMBClock(
            seed=workflow["seed"], profile="room", content_history="event_settled",
            model=self.clock.model, seal_factors=workflow.get("seal_factors"),
            temperature_tau_s=workflow.get("plate_thermal_tau_s"),
        )
        self._track_clock()
        self._substrate_doses = {}

    def _install_culture_clock(self, workflow):
        self._require_clock_swap("Culture")

        from labdojo.simulator.culture_clock import CultureClock

        self.ambient = Conditions(temperature_c=22.0)
        self.clock = CultureClock(
            seed=workflow["seed"], model=self.clock.model, seal_factors=workflow.get("seal_factors"),
            temperature_tau_s=workflow.get("plate_thermal_tau_s"), content_history="event_settled",
        )
        self._track_clock()

    def pipette(self, step):
        if not self.allows_well_transfer and any("source_well" in dispense for dispense in step["dispenses"]):
            raise DefinedExecutionError(
                "CommandRejected", "Well to well transfers are not available in this layout.",
                fix="Dispense from a reservoir stock instead.",
            )

        self._pipette_started_s = self.time_s
        try:
            yield from super().pipette(step)
        finally:
            del self._pipette_started_s

    def _after_pipette_write(self, step):
        super()._after_pipette_write(step)
        if not hasattr(self, "_substrate_doses"):
            return

        plate = self.plate
        dispenses = step["dispenses"]
        commanded_ul = defaultdict(float)
        for dispense in dispenses:
            commanded_ul[dispense["well"]] += float(dispense["volume_ul"])
        delivered_ul = {}
        for well in commanded_ul:
            baseline = pre_dispense_well(self.clock, plate, well)
            baseline_ul = baseline.volume_ul if baseline is not None else 0.0
            delivered_ul[well] = max(0.0, plate.wells[well].volume_ul - baseline_ul)
        for dispense in dispenses:
            well = dispense["well"]
            volume_ul = float(dispense["volume_ul"])
            share = delivered_ul[well] * (volume_ul / commanded_ul[well]) if commanded_ul[well] else 0.0
            receipt = {"source": dispense.get("stock"), "volume_ul": volume_ul, "applied_s": self._pipette_started_s}
            self.after_dispense(plate, [well], receipt, {well: share})

    def default_acid_volume_ul(self, well):
        """Return the nominal stop volume for a well commanded to receive substrate."""
        from labdojo.simulator import tmb_color_development as tmb

        return self._substrate_doses[well] * tmb.parameter("stop_to_substrate_volume_ratio")

    def after_dispense(self, plate, wells, receipt, delivered_ul):
        """Update retained reagent doses within the caller's active settlement.

        wells contains all target well names. receipt has the public source,
        commanded volume_ul per well and applied_s. delivered_ul maps well names
        to actual delivered microlitres, with absent wells treated as zero.
        """
        substrate_doses = getattr(self, "_substrate_doses", None)
        if substrate_doses is None or plate is not self.plate:
            return

        from labdojo.simulator import tmb_color_development as tmb

        components = self.stocks.get(receipt["source"], {}).get("components", {})
        is_substrate = tmb.TMB in components
        if not is_substrate and tmb.ACID not in components:
            return
        doses = {}
        updates = {}
        for name in wells:
            dose = substrate_doses.get(name)
            if is_substrate and dose is None:
                doses[name] = dose = receipt["volume_ul"]
            if delivered_ul.get(name, 0.0) > 0:
                updates[name] = tmb.update_pool_after_dispense(plate.wells[name], nominal_substrate_ul=dose)
        plate.wells.update(updates)
        substrate_doses.update(doses)


WORKCELL = TimeWindowWorkcell
