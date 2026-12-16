"""Batch 4 physchem stations: ClimateClock, Container, PhyschemCell, setting schema helpers, and Station base."""

from copy import deepcopy
from dataclasses import dataclass, replace
from math import floor, isfinite, log
from random import Random

from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import device_commands as dc
from labdojo.simulator import labware
from labdojo.simulator import lineage
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.physchem.constants import (
    ETHANOL, EXCIPIENT, HEADSPACE, ICE, MATERIALS, SOLIDS, StationError,
    WATER, _register, lineage_guard, lineage_label,
)
from labdojo.simulator.physchem.thermodynamics import (
    _with, climate_step, solid_mass_mg, vapour_density_mg_ml,
)


# ---------------------------------------------------------------- integrated clock with climate exposure

def _climate_active(conditions):
    return conditions.temperature_c is not None and conditions.relative_humidity is not None


CLOCK_STEP_S = _register("clock.step_s", value=3600.0, unit="s", evidence="assumption",
                         source="numerical resolution of this project: one-hour grid, short against sorption time "
                                "constants of hours and degradation of weeks; exposure is exact inside each piece",
                         affects="稳定性箱与存放暴露的积分网格；事件处精确结算")


class ClimateClock(sample_clock.IntegratedClock):
    """IntegratedClock whose reaction grid applies climate_step to solid containers.

    The reaction process runs on pieces with both an air temperature and a humidity. commit(plate) applies the
    pending pieces up to now before an event changes a container, and later grid steps skip that time."""

    def __init__(self, *, seed, step_s=CLOCK_STEP_S):
        super().__init__(seed=seed, steps={name: step_s for name in sample_clock.PROCESS_ORDER})
        self._committed = {}

    def track(self, plate, conditions):
        out = super().track(plate, conditions)
        self._committed[plate.id] = self.time_s
        return out

    def _climate_pieces(self, tracked, low, high):
        low = max(low, self._committed.get(tracked.plate.id, low))
        return [piece for piece in self._pieces(tracked, low, high) if _climate_active(piece[1])] if high > low else []

    def _climate(self, wells, pieces):
        for name in sorted(wells):
            well = wells[name]
            for duration, conditions, seal in pieces:
                well = climate_step(well, duration, conditions.temperature_c, conditions.relative_humidity, seal == "none")
            wells[name] = well

    def _apply(self, name, target, tracked, low, high):
        if name != "reaction":
            return super()._apply(name, target, tracked, low, high)
        self._climate(target.plate.wells, self._climate_pieces(tracked, low, high))

    def _next_active(self, tracked, name, k, time_s):
        if name != "reaction":
            return super()._next_active(tracked, name, k, time_s)
        step = self.steps[name]
        low = (k - 1) * step
        for start, end, conditions, _ in tracked.history:
            if end <= low or not _climate_active(conditions):
                continue
            first = max(start, low)
            return max(k, floor(first / step) + 1 if first > 0 else 1)
        return None

    def commit(self, plate):
        """Apply the exposure since the last grid step or commit to plate.wells, up to the clock time."""
        tracked = self._plates[plate.id]
        step = self.steps["reaction"]
        self._climate(tracked.plate.wells, self._climate_pieces(tracked, tracked.done["reaction"] * step, self.time_s))
        self._committed[plate.id] = self.time_s


# ---------------------------------------------------------------- containers and the cell

_PHYSCHEM_CARRIER_FORMATS = labware.family_carrier_formats("physchem")
CONTAINER_FORMATS = {
    # format: (description, capacity µL or mg, default seal, headspace mL)
    name: (spec.description, spec.well_capacity_ul, spec.default_seal, spec.headspace_ml)
    for name, spec in _PHYSCHEM_CARRIER_FORMATS.items()
}
SEALING_AIR = {"temperature_c": 22.0, "relative_humidity": 0.45}
_register("cell.sealing_air", value=SEALING_AIR, unit="°C, 1", evidence="assumption",
          source="laboratory air assumed when a sealed vial is closed and the cell has no environment",
          affects="密封进样瓶顶空水分（卡尔费休空白）")


@dataclass
class Container:
    id: str
    format: str
    plate: Plate
    label: str = ""
    weighed_mg: float | None = None  # public: mass weighed in (balance reading); None for liquids and blanks
    location: tuple = ("bench", None)

    @property
    def well(self):
        return self.plate.wells["A1"]

    @well.setter
    def well(self, value):
        self.plate.wells["A1"] = value

    def public(self):
        return {"container_id": self.id, "format": self.format, "label": self.label,
                "sample_mass_mg": self.weighed_mg, "sealed": self.plate.seal != "none"}


class PhyschemCell:
    """Bench, stations, containers and the integrated clock of the batch 4 stations."""

    def __init__(self, *, seed=0, environment=None, faults=None, official_ops=False):
        self.seed = seed
        self.environment = dict(environment) if environment else None
        self.official_ops = official_ops
        self.time_s = 0.0
        self.clock = ClimateClock(seed=seed)
        self.containers = {}
        self.stations = {}
        self.ledger = {"waste": {}, "evolved": {}, "condenser_water_mg": 0.0, "vapour_exchange_mg": 0.0}
        self._faults = dict(faults or {})
        self._counter = 0

    # ------------------------------------------------------------- stations
    def _official_ops_enabled(self, key, device_id):
        if isinstance(self.official_ops, dict):
            return bool(self.official_ops.get(key, self.official_ops.get(device_id, False)))
        if isinstance(self.official_ops, (set, frozenset, tuple, list)):
            return key in self.official_ops or device_id in self.official_ops
        return bool(self.official_ops)

    def add_station(self, key, device_id=None, *, official_ops=None):
        from labdojo.simulator.physchem.layer import STATIONS

        cls = STATIONS[key]
        device_id = device_id or cls.DEFAULT_ID
        if device_id in self.stations:
            raise ValueError(f"device {device_id} exists")
        enabled = self._official_ops_enabled(key, device_id) if official_ops is None else bool(official_ops)
        if cls.OFFICIAL_OPS_SETTINGS or cls.OFFICIAL_OPS_COMMANDS or cls.OFFICIAL_OPS_IMMEDIATE:
            station = cls(self, device_id, faults=self._faults.get(device_id), official_ops=enabled)
        else:
            station = cls(self, device_id, faults=self._faults.get(device_id))
        self.stations[device_id] = station
        return station

    # ------------------------------------------------------------- containers (human and robot handling)
    def _conditions(self, container_id):
        container = self.containers[container_id]
        where, position = container.location
        station = self.stations.get(where)
        if station is not None:
            conditions = station.container_conditions(position)
            if conditions is not None:
                return conditions
        well = container.well
        if self.environment and well.volume_ul <= 0 and well.amount(ICE) <= 0:
            return sample_clock.Conditions(temperature_c=self.environment["temperature_c"],
                                           relative_humidity=self.environment["relative_humidity"])
        return sample_clock.Conditions()

    def new_container(self, fmt, components=None, *, volume_ul=0.0, label="", seal=None, weighed_mg=None,
                      container_id=None):
        container = self._build_container(fmt, components, volume_ul=volume_ul, label=label, seal=seal,
                                          weighed_mg=weighed_mg, container_id=container_id)
        return self._register_container(container)

    def _build_container(self, fmt, components, *, volume_ul, label, container_id, seal=None, weighed_mg=None,
                         dye_nmol=0.0):
        if fmt not in CONTAINER_FORMATS:
            raise ValueError(f"unknown container format {fmt}")
        _, capacity, default_seal, headspace_ml = CONTAINER_FORMATS[fmt]
        if volume_ul < 0:
            raise ValueError(f"volume {volume_ul} uL cannot be negative")
        container_id = container_id or f"{fmt}-{self._counter + 1}"
        if container_id in self.containers:
            raise ValueError(f"container {container_id} exists")
        components = dict(components or {})
        seal = default_seal if seal is None else seal
        if headspace_ml and seal == "sealed":
            air = self.environment or SEALING_AIR
            air_water = headspace_ml * vapour_density_mg_ml(air["temperature_c"], air["relative_humidity"])
            headspace = components.get(HEADSPACE, 0.0)
            if isinstance(headspace, dict):
                headspace = sample_state.components({HEADSPACE: headspace}).get(HEADSPACE, 0.0)
            if isinstance(headspace, sample_state.ComponentState):
                components[HEADSPACE] = replace(headspace, amount=headspace.amount + air_water)
            else:
                components[HEADSPACE] = headspace + air_water
        # Solids have no liquid volume: the well is set after construction (Plate refuses components at 0 µL).
        carrier_spec = _PHYSCHEM_CARRIER_FORMATS.get(fmt)
        area_mm2 = carrier_spec.well_area_mm2 if carrier_spec is not None else 50.0
        well_name = carrier_spec.single_well_name if carrier_spec is not None else "A1"
        plate = Plate(container_id, fmt, area_mm2, capacity, {}, {}, seal=seal)
        plate.wells[well_name] = Well(volume_ul, dye_nmol, components=components)
        if container_id in self.clock.tracked():
            raise ValueError(f"Another plate with ID {container_id} is already tracked")
        return Container(container_id, fmt, plate, label=label, weighed_mg=weighed_mg)

    def _register_container(self, container):
        container_id = container.id
        self.clock.track(container.plate, lambda cid=container_id: self._conditions(cid))
        self.containers[container_id] = container
        self._counter += 1
        return container_id

    def _touch(self, *container_ids):
        for container_id in container_ids:
            self.clock.commit(self.containers[container_id].plate)

    @lineage_guard()
    def weigh_aliquot(self, source_id, mass_mg, fmt, *, label="", seal=None, container_id=None):
        """Weigh mass_mg of a solid lot into a new container at the mean composition (the balance reading is public)."""
        if fmt not in CONTAINER_FORMATS:
            raise ValueError(f"unknown container format {fmt}")
        resolved_id = container_id or f"{fmt}-{self._counter + 1}"
        if resolved_id in self.containers:
            raise ValueError(f"container {resolved_id} exists")
        if resolved_id in self.clock.tracked():
            raise ValueError(f"Another plate with ID {resolved_id} is already tracked")
        source = self.containers[source_id]
        if (isinstance(mass_mg, bool) or not isinstance(mass_mg, (int, float)) or (isinstance(mass_mg, float) and not isfinite(mass_mg))
                or source.well.volume_ul > 0 or not 0 < mass_mg <= solid_mass_mg(source.well)):
            raise ValueError("weigh_aliquot needs a solid source holding at least the requested mass")

        well_snapshot = source.well
        weighed_snapshot = source.weighed_mg
        counter_snapshot = self._counter
        containers_snapshot = dict(self.containers)
        clock_snapshot = lineage._snapshot_clock(self.clock)
        try:
            self._touch(source_id)
            before = source.well
            total = solid_mass_mg(before)
            if before.volume_ul > 0 or not 0 < mass_mg <= total:
                raise ValueError("weigh_aliquot needs a solid source holding at least the requested mass")
            kept, taken = sample_state.split(before.components, mass_mg / total)
            target = self._build_container(
                fmt, dict(taken), volume_ul=0.0, label=label or source.label,
                container_id=resolved_id, seal=seal, weighed_mg=round(mass_mg, 4),
            )
            source.well = replace(before, components=kept)
            if source.weighed_mg is not None:
                source.weighed_mg = round(max(0.0, source.weighed_mg - mass_mg), 6)
            made = self._register_container(target)
            self._lineage_aliquot(source_id, before, made, label=label, params={"mass_mg": mass_mg, "format": fmt})
            return made
        except Exception:
            source.well = well_snapshot
            source.weighed_mg = weighed_snapshot
            self._counter = counter_snapshot
            self.containers.clear()
            self.containers.update(containers_snapshot)
            lineage._restore_clock(self.clock, clock_snapshot)
            raise

    @lineage_guard()
    def pipette_aliquot(self, source_id, volume_ul, fmt, *, label="", container_id=None):
        """Transfer volume_ul of a solution into a new container (ideal pipetting)."""
        source = self.containers[source_id]
        # Climate settlement does not change solutions. Validate the transfer before committing the clock.
        well = source.well
        if fmt not in CONTAINER_FORMATS:
            raise ValueError(f"unknown container format {fmt}")
        _, capacity, default_seal, headspace_ml = CONTAINER_FORMATS[fmt]
        if (isinstance(volume_ul, bool) or not isinstance(volume_ul, (int, float)) or (isinstance(volume_ul, float) and not isfinite(volume_ul))
                or not 0 < volume_ul <= well.volume_ul):
            raise ValueError("pipette_aliquot needs a solution holding at least the requested volume")
        if volume_ul > capacity:
            raise ValueError(f"volume {volume_ul} uL exceeds {fmt} capacity {capacity} uL")
        kept, taken = sample_state.split(well.components, volume_ul / well.volume_ul)
        remainder = replace(well, volume_ul=well.volume_ul - volume_ul, components=kept)
        target = self._build_container(fmt, taken, volume_ul=volume_ul, label=label or source.label,
                                       container_id=container_id)
        counter_snapshot = self._counter
        containers_snapshot = dict(self.containers)
        clock_snapshot = lineage._snapshot_clock(self.clock)
        try:
            self._touch(source_id)
            source.well = remainder
            made = self._register_container(target)
            self._lineage_aliquot(source_id, well, made, label=label, params={"format": fmt}, set_volume_ul=volume_ul)
            return made
        except Exception:
            source.well = well
            self._counter = counter_snapshot
            self.containers.clear()
            self.containers.update(containers_snapshot)
            lineage._restore_clock(self.clock, clock_snapshot)
            raise

    def receive_aliquot(self, sender, source_container, source_position, volume_ul, fmt, *, label="", seal=None,
                        container_id=None, registry=None):
        """Host-side atomic liquid aliquot into a new container of this cell."""
        return lineage.host_aliquot(
            sender, source_container, source_position, volume_ul, self,
            target_format=fmt, target_id=container_id, label=label, seal=seal, registry=registry,
        )

    # ------------------------------------------------------------- lineage hooks (simulator/lineage.py)
    def _lineage_held(self, log, container_id, well=None, *, time_s=None):
        """The lineage node of a container's contents (``well``: the contents before the command changed them);
        contents that predate the log become a station origin named after the container's label."""
        container = self.containers[container_id]
        return lineage.held(log, container_id, "A1", container.well if well is None else well,
                            time_s=self.time_s if time_s is None else time_s, origin="station",
                            label=lineage_label(container.label))

    def _lineage_aliquot(self, source_id, before, made, *, label, params, set_volume_ul=None):
        """An aliquot into a new container: a child node of the source, named only if the agent named it."""
        log = lineage.active(self)
        if log is None:
            return
        source, target = self.containers[source_id], self.containers[made]
        parent = self._lineage_held(log, source_id, before)
        source.well = lineage.tag(source.well, parent)
        child = log.new_node([parent], label=lineage_label(label))
        taken = before.volume_ul - source.well.volume_ul
        ev = log.record("aliquot", instrument="bench", time_s=self.time_s, inputs=[(parent, taken)],
                        outputs=[(child, (made, "A1"), target.well.volume_ul)], params=params, set_volume_ul=set_volume_ul,
                        loss_ul=taken - target.well.volume_ul)
        if log._exact_location_fields and source.well.volume_ul <= 0 and (
            set_volume_ul is not None or solid_mass_mg(source.well) <= 0
        ):
            log.clear(source_id, "A1")
            source.well = lineage.tag(source.well, "")
        target.well = lineage.tag(target.well, child)
        if log._host_receipts:
            if source.well.components or source.well.dye_nmol > 0:
                lineage.record_well_component_receipts(log, ev.seq, parent, "source", source.well)
            lineage.record_well_component_receipts(log, ev.seq, child, "target", target.well)
            lineage.record_well_component_receipts(log, ev.seq, child, "transferred", target.well)

    def _lineage_waste(self, container_id, well, contents, instrument, time_s):
        """Material that leaves the record: the container's contents, or a portion that carries a node of this
        log. A portion without one (untagged, another log's tag, a rolled-back node) is its caller's to record: an
        instrument that consumed what it drew records that itself."""
        log = lineage.active(self)
        if log is None:
            return
        time_s = self.time_s if time_s is None else time_s
        if contents:
            sample_id = self._lineage_held(log, container_id, well, time_s=time_s)
        elif log.owns(well.sample_id):
            sample_id = well.sample_id
        else:
            return
        log.record("consume", instrument=instrument or "bench", time_s=time_s, inputs=[(sample_id, well.volume_ul)],
                   loss_ul=well.volume_ul, params={"to": "waste"})
        if log.at(container_id, "A1") == sample_id:
            log.clear(container_id, "A1")

    def prefreeze(self, container_ids, freezer_temperature_c=-50.0):
        """External freezing (Lyovapor manual 3.1.1: separate freezer): water freezes except the unfrozen water
        that the freeze-concentrated solids retain."""
        if not -90.0 <= freezer_temperature_c <= -20.0:
            raise ValueError("freezer temperature must be from -90 to -20 °C")
        for container_id in container_ids:
            self._touch(container_id)
            container = self.containers[container_id]
            well = container.well
            water = well.volume_ul - well.amount(ETHANOL)
            if well.volume_ul <= 0 or well.amount(ETHANOL):
                raise ValueError("prefreeze needs an aqueous solution")
            unfrozen = min(water, sum(well.amount(name) for name in SOLIDS)
                           * MATERIALS[EXCIPIENT]["unfrozen_water_g_g"])
            container.well = replace(_with(well, **{ICE: well.amount(ICE) + water - unfrozen,
                                                    WATER: well.amount(WATER) + unfrozen}), volume_ul=0.0)

    def load(self, device_id, position, container_id):
        self.sync()
        station = self._station(device_id)
        station.accept(position, self.containers[container_id])
        self._touch(container_id)
        station.tray[position] = container_id
        self.containers[container_id].location = (device_id, position)

    def unload(self, device_id, position):
        self.sync()
        station = self._station(device_id)
        container_id = station.release(position)
        self._touch(container_id)
        del station.tray[position]
        self.containers[container_id].location = ("bench", None)
        return container_id

    def _station(self, device_id):
        if device_id not in self.stations:
            raise dc.ValidationError("device", f"unknown device {device_id!r}", f"use one of {', '.join(self.stations)}")
        return self.stations[device_id]

    def to_waste(self, container_id, well=None, *, contents=False, instrument=None, time_s=None):
        """Book ``well`` (default: the container's contents) as waste. Lineage only: ``contents`` says the given
        well is the container's own contents as the instrument changed them; ``instrument`` and ``time_s`` (the
        command's start) name the event."""
        container = self.containers[container_id]
        contents = contents or well is None
        well = container.well if well is None else well
        for name, amount in sample_state.amounts(well).items():
            self.ledger["waste"][name] = self.ledger["waste"].get(name, 0.0) + amount
        if well.volume_ul:
            self.ledger["waste"]["liquid_ul"] = self.ledger["waste"].get("liquid_ul", 0.0) + well.volume_ul
        self._lineage_waste(container_id, well, contents, instrument, time_s)

    def add_evolved(self, evolved):
        for name, amount in evolved.items():
            if amount:
                self.ledger["evolved"][name] = self.ledger["evolved"].get(name, 0.0) + amount

    # ------------------------------------------------------------- time
    def sync(self):
        self.clock.advance_to(self.time_s)

    def advance_to(self, time_s):
        if not isfinite(time_s) or time_s < self.time_s:
            raise ValueError("cell time must advance monotonically")
        while True:
            events = [(station.next_event(self.time_s, time_s), device_id) for device_id, station in self.stations.items()]
            events = [(t, device_id) for t, device_id in events if t is not None and t <= time_s]
            if not events:
                break
            t, device_id = min(events)
            self.time_s = t
            self.sync()
            self.stations[device_id].on_event(t)
        self.time_s = float(time_s)
        self.sync()

    def wait(self, duration_s):
        self.advance_to(self.time_s + duration_s)

    # ------------------------------------------------------------- protocol layer
    def dispatch(self, step):
        """Protocol layer: one self-contained step {action, device, settings?, arguments...}; waits for the job."""
        if not isinstance(step, dict) or "action" not in step or "device" not in step:
            raise dc.ValidationError("step", "a protocol step needs action and device", 'give {"action": ..., "device": ...}')
        station = self._station(step["device"])
        verb = step["action"]
        immediate = station.active_immediate_commands()
        if verb in immediate:
            arguments = {key: value for key, value in step.items() if key not in ("action", "device")}
            result = station.execute_immediate(verb, arguments)
            return {"device": station.device_id, "action": verb, "time_s": self.time_s, **result}
        commands = station.active_commands()
        if verb not in commands:
            allowed = list(commands) + list(immediate)
            raise dc.ValidationError("action", f"{station.device_id} has no action {verb!r}",
                                     f"use one of {', '.join(allowed)}")
        settings = station.resolve_settings(step.get("settings", {}))
        arguments = {key: value for key, value in step.items() if key not in ("action", "device", "settings")}
        job_id = station.start(verb, arguments, settings)
        self.advance_to(station.jobs[job_id]["expected_finish_s"])
        return deepcopy(station.jobs[job_id])

    # ------------------------------------------------------------- evaluator view
    def truth(self):
        self.sync()
        out = {}
        for container_id, container in sorted(self.containers.items()):
            self._touch(container_id)
            well = container.well
            out[container_id] = {"volume_ul": well.volume_ul, "location": list(container.location),
                                 "components": {name: {"amount": item.amount, **dict(item.properties)}
                                                for name, item in well.components.items()}}
        return {"time_s": self.time_s, "containers": out, "ledger": deepcopy(self.ledger),
                "stations": {device_id: station.hidden() for device_id, station in self.stations.items()}}


# ---------------------------------------------------------------- argument and setting specs

def spec(kind, description, *, unit=None, minimum=None, maximum=None, enum=None, default=None, required=True,
         fields=None, min_items=None, max_items=None, evidence=None, source=None, affects=None, exclusive_maximum=None):
    return {key: value for key, value in {
        "type": kind, "unit": unit, "minimum": minimum, "maximum": maximum, "exclusive_maximum": exclusive_maximum,
        "enum": enum, "default": default, "required": required, "fields": fields, "min_items": min_items,
        "max_items": max_items, "description": description, "evidence": evidence, "source": source,
        "affects": affects}.items() if value is not None}


PRIVATE_SPEC_KEYS = ("evidence", "source", "affects")


def public_spec(value):
    out = {key: deepcopy(item) for key, item in value.items() if key not in PRIVATE_SPEC_KEYS}
    if "fields" in out:
        out["fields"] = {name: public_spec(field) for name, field in value["fields"].items()}
    return out


def check(name, spec_, value, positions=()):
    """Validate one value against a spec; raises device_commands.ValidationError naming the parameter."""
    kind = spec_["type"]
    if kind in ("number", "integer", "string", "boolean"):
        plain = {key: item for key, item in spec_.items() if key in ("type", "unit", "minimum", "maximum", "enum")}
        value = dc.check_value(name, plain, value, lambda reference: None)
        if "exclusive_maximum" in spec_ and value >= spec_["exclusive_maximum"]:
            raise dc.ValidationError(name, f"{name}={value!r} is outside the allowed range",
                                     f"use a value below {spec_['exclusive_maximum']} {spec_.get('unit', '')}".strip())
        return value
    if kind == "positions":
        if (not isinstance(value, list) or not value or len(set(map(repr, value))) != len(value)
                or any(item not in positions for item in value)):
            raise dc.ValidationError(name, f"{name} must be a list of distinct positions of this station",
                                     f"choose from {', '.join(map(str, positions))}")
        return list(value)
    if kind in ("number_list", "records"):
        low, high = spec_.get("min_items", 1), spec_.get("max_items", 100)
        if not isinstance(value, list) or not low <= len(value) <= high:
            raise dc.ValidationError(name, f"{name} must be a list of {low} to {high} items",
                                     f"give between {low} and {high} items")
        if kind == "number_list":
            item = {key: spec_[key] for key in ("unit", "minimum", "maximum") if key in spec_} | {"type": "number"}
            return [check(f"{name}[{index}]", item, entry) for index, entry in enumerate(value)]
        out = []
        for index, entry in enumerate(value):
            where = f"{name}[{index}]"
            fields = spec_["fields"]
            if not isinstance(entry, dict) or set(entry) - set(fields):
                raise dc.ValidationError(where, f"{where} must be an object with fields {', '.join(fields)}",
                                         f"use only {', '.join(fields)}")
            record = {}
            for field, field_spec in fields.items():
                if field in entry:
                    record[field] = check(f"{where}.{field}", field_spec, entry[field])
                elif field_spec.get("required", True) and "default" not in field_spec:
                    raise dc.ValidationError(f"{where}.{field}", f"missing {where}.{field}", f"add {field}")
                else:
                    record[field] = deepcopy(field_spec.get("default"))
            out.append(record)
        return out
    raise AssertionError(f"unknown spec type {kind}")


def _evidence_rows(key, name, spec_):
    """Registry entries for one setting or argument: its range or choices and its default."""
    base = {"unit": spec_.get("unit", "-"), "evidence": spec_["evidence"], "source": spec_["source"],
            "affects": spec_["affects"]}
    rows = {}
    if "minimum" in spec_ or "maximum" in spec_ or "exclusive_maximum" in spec_:
        rows[f"{key}.{name}.range"] = base | {"range": (spec_.get("minimum"), spec_.get("maximum",
                                                                                         spec_.get("exclusive_maximum")))}
    elif "enum" in spec_:
        rows[f"{key}.{name}.choices"] = base | {"choices": tuple(spec_["enum"]), "unit": "-"}
    if "default" in spec_ and spec_["type"] not in ("records", "number_list"):
        rows[f"{key}.{name}.default"] = base | {"value": spec_["default"]}
    if spec_["type"] == "number_list" and "default" in spec_:
        rows[f"{key}.{name}.default"] = base | {"value": tuple(spec_["default"])}
    for field, field_spec in spec_.get("fields", {}).items():
        rows.update(_evidence_rows(key, f"{name}.{field}", field_spec))
    return rows


# ---------------------------------------------------------------- station base

class Station:
    KEY = ""
    DEFAULT_ID = ""
    CHEM_ID = ""
    LABEL = ""
    POSITIONS = ()
    FORMATS = ()
    SETTINGS = {}
    OFFICIAL_OPS_SETTINGS = {}
    COMMANDS = {}          # verb -> {"arguments": {...}, "description": str, "returns": str}
    OFFICIAL_OPS_COMMANDS = {}
    OFFICIAL_OPS_IMMEDIATE = {}
    RESULTS = {}           # result path -> description (agent-visible job result fields)
    STATUS = {}            # extra public_state fields -> description
    CANCEL = False
    MANUAL = {}
    FIDELITY = {}
    FAULT = "instrument_fault"
    FAULT_FRACTION = 0.5

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        self.cell, self.device_id = cell, device_id
        self.official_ops = bool(official_ops)
        self.state = "idle"
        self.tray = {}
        self.settings = {}
        self.jobs = {}
        self.active = None
        self._count = 0
        self._faults = dict(faults or {})
        self._rng = Random(f"{cell.seed}:{device_id}:noise")
        self._hidden = {}

    def active_settings(self):
        return (self.SETTINGS | self.OFFICIAL_OPS_SETTINGS) if self.official_ops else self.SETTINGS

    def active_commands(self):
        return (self.COMMANDS | self.OFFICIAL_OPS_COMMANDS) if self.official_ops else self.COMMANDS

    def active_immediate_commands(self):
        return self.OFFICIAL_OPS_IMMEDIATE if self.official_ops else {}

    # ------------------------------------------------------------- loading
    def accept(self, position, container):
        if position not in self.POSITIONS:
            raise dc.ValidationError("position", f"{position!r} is not a position of {self.device_id}",
                                     f"use one of {', '.join(map(str, self.POSITIONS))}")
        if self.active is not None and not self.loading_while_running():
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}", "wait for the job to end")
        if position in self.tray:
            raise StationError("PositionOccupied", f"position {position} of {self.device_id} holds {self.tray[position]}",
                               "unload it first")
        if container.format not in self.FORMATS:
            raise dc.ValidationError("container", f"{self.device_id} does not take {container.format} containers",
                                     f"use {', '.join(self.FORMATS)}")
        if container.location[0] != "bench":
            raise StationError("CommandRejected", f"{container.id} is loaded in {container.location[0]}", "unload it first")

    def release(self, position):
        if self.active is not None and not self.loading_while_running():
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}", "wait for the job to end")
        if position not in self.tray:
            raise StationError("CarrierMissing", f"position {position} of {self.device_id} is empty", "nothing to unload")
        return self.tray[position]

    def loading_while_running(self):
        return False

    def container_conditions(self, position):
        """Conditions of a container at a position (None: the bench rule of the cell)."""
        return sample_clock.Conditions() if self.active is not None else None

    def container(self, position):
        if position not in self.tray:
            raise StationError("CarrierMissing", f"position {position} of {self.device_id} is empty",
                               "load a container at that position")
        return self.cell.containers[self.tray[position]]

    # ------------------------------------------------------------- settings
    def resolve_settings(self, given):
        if not isinstance(given, dict):
            raise dc.ValidationError("settings", "settings must be an object", "pass {} or named settings")
        specs = self.active_settings()
        unknown = sorted(set(given) - set(specs))
        if unknown:
            raise dc.ValidationError(unknown[0], f"unknown setting {unknown[0]!r}", f"use only {', '.join(specs)}")
        out = {name: deepcopy(item.get("default")) for name, item in specs.items()}
        out.update(self.settings)
        for name, value in given.items():
            out[name] = check(name, specs[name], value, self.POSITIONS)
        self.check_settings(out)
        return out

    def check_settings(self, settings):
        """Cross-field checks (start below end and the like); raises ValidationError."""

    def set_parameters(self, given):
        if self.active is not None:
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}",
                               f"wait for {self.active} or cancel it, then change settings")
        merged = self.resolve_settings({**self.settings, **given})
        self.settings.update({name: merged[name] for name in given})
        return dict(self.settings)

    # ------------------------------------------------------------- jobs
    def _validate_command_arguments(self, command, arguments):
        if not isinstance(arguments, dict):
            raise dc.ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        unknown = sorted(set(arguments) - set(command["arguments"]))
        if unknown:
            raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}",
                                     f"use only {', '.join(command['arguments']) or 'no arguments'}")
        args = {}
        for name, item in command["arguments"].items():
            if name in arguments:
                args[name] = check(name, item, arguments[name], self.POSITIONS)
            elif item.get("required", True) and "default" not in item:
                raise dc.ValidationError(name, f"missing argument {name!r}", f"add {name}")
            elif "default" in item:
                args[name] = deepcopy(item["default"])
        return args

    def execute_immediate(self, verb, arguments):
        self.cell.sync()
        command = self.active_immediate_commands()[verb]
        if self.state == "faulted" and not command.get("allow_faulted", False):
            raise StationError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        if self.active is not None and not command.get("allow_running", False):
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}", "wait for it to end or cancel it")
        args = self._validate_command_arguments(command, arguments)
        return self.run_immediate(verb, args)

    def run_immediate(self, verb, args):
        raise NotImplementedError

    def start(self, verb, arguments, settings):
        self.cell.sync()
        if self.state == "faulted":
            raise StationError("DeviceFaulted", f"{self.device_id} is faulted", "call recover first")
        if self.active is not None:
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}", "wait for it to end or cancel it")
        command = self.active_commands()[verb]
        args = self._validate_command_arguments(command, arguments)
        plan = self.plan(verb, args, settings)
        for container_id in plan.get("containers", ()):
            self.cell._touch(container_id)
        self._count += 1
        job_id = f"{self.device_id}/{verb}-{self._count}"
        now = self.cell.time_s
        fault = self._faults.get(self._count)
        duration = plan["duration_s"]
        record = {"job_id": job_id, "device": self.device_id, "command": verb, "status": "running",
                  "parameters": {"arguments": deepcopy(args), "settings": deepcopy(settings)},
                  "started_s": now, "expected_finish_s": round(now + duration, 6), "finished_s": None,
                  "result": None, "error": None}
        self.jobs[job_id] = record
        self._hidden[job_id] = {"plan": plan, "fault_s": None if fault is None else round(now + duration * self.FAULT_FRACTION, 6),
                                "fault": fault}
        self.active = job_id
        self.state = "running"
        self.on_start(job_id, plan)
        return job_id

    def plan(self, verb, args, settings):
        raise NotImplementedError

    def on_start(self, job_id, plan):
        """Hook at job start (after the containers were committed)."""

    def finish(self, job_id, elapsed_s, error):
        """Apply the job's effect for elapsed_s; returns the public result (None on error)."""
        raise NotImplementedError

    def next_event(self, now, until):
        if self.active is None:
            return None
        hidden = self._hidden[self.active]
        end = hidden["fault_s"] if hidden["fault_s"] is not None else self.jobs[self.active]["expected_finish_s"]
        return max(end, now)

    def on_event(self, time_s):
        job_id = self.active
        record, hidden = self.jobs[job_id], self._hidden[job_id]
        faulted = hidden["fault_s"] is not None
        self._end(job_id, "failed" if faulted else "completed", self.FAULT if faulted else None)

    def _end(self, job_id, status, error):
        record = self.jobs[job_id]
        elapsed = self.cell.time_s - record["started_s"]
        result = self.finish(job_id, elapsed, error is not None)
        record.update(status=status, finished_s=round(self.cell.time_s, 6), error=error,
                      result=None if status == "failed" else result)
        self.active = None
        self.state = "faulted" if status == "failed" else "idle"
        for container_id in self._hidden[job_id]["plan"].get("containers", ()):
            if container_id in self.cell.containers:
                self.cell._touch(container_id)

    def can_cancel(self):
        return bool(self.CANCEL)

    def cancel(self):
        if not self.can_cancel():
            raise StationError("CancelNotSupported", f"{self.device_id} cannot stop a job early", "wait for it to end")
        if self.active is None:
            raise StationError("NoActiveJob", f"{self.device_id} has no running job", "nothing to cancel")
        job_id = self.active
        self.cell.sync()
        self._end(job_id, "cancelled", None)
        return job_id

    def recover(self):
        if self.state != "faulted":
            raise StationError("CommandRejected", f"{self.device_id} is not faulted", "recover only a faulted device")
        self.state = "idle"

    # ------------------------------------------------------------- views
    def public_state(self):
        return {"state": self.state, "tray": {str(position): self.cell.containers[cid].public()
                                              for position, cid in sorted(self.tray.items(), key=lambda kv: str(kv[0]))},
                **self.extra_state()}

    def extra_state(self):
        return {}

    def hidden(self):
        return {"jobs": {job_id: {"fault_s": h["fault_s"], "fault": h["fault"], **h.get("truth", {})}
                         for job_id, h in self._hidden.items()}}

    def inspect(self):
        """DualView alias of public_state() (public operator state only)."""
        return self.public_state()

    def truth(self):
        """DualView alias of hidden() (evaluator-only ledger and hidden draws)."""
        return self.hidden()

    def noise(self, sd):
        return self._rng.gauss(0.0, sd) if sd > 0 else 0.0

    def _lineage_params(self, job, **extra):
        """Lineage parameters of a job: the agent's command and its settings (public), plus ``extra``."""
        return {"command": job["command"], **job["parameters"]["settings"], **extra}

    @classmethod
    def evidence(cls):
        rows = {}
        for table in (cls.SETTINGS, cls.OFFICIAL_OPS_SETTINGS):
            for name, item in table.items():
                rows.update(_evidence_rows(cls.KEY, name, item))
        for table in (cls.COMMANDS, cls.OFFICIAL_OPS_COMMANDS, cls.OFFICIAL_OPS_IMMEDIATE):
            for verb, command in table.items():
                for name, item in command["arguments"].items():
                    if "evidence" in item:
                        rows.update(_evidence_rows(cls.KEY, f"{verb}.{name}", item))
        return rows


def _s(kind, description, *, evidence, source, affects, **keys):
    return spec(kind, description, evidence=evidence, source=source, affects=affects, **keys)
