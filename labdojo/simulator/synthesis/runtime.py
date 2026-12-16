"""合成工作站的载具、样品状态和作业基类。"""

from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import ceil, exp, isfinite
from random import Random

from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.synthesis.constants import (
    AMBIENT_C, ATM_BAR, BENCH_TAU_S, CONTAINER_FORMATS, MW_EFFICIENCY_SCALE, MW_POWER_DENSITY,
    ReactionClock, SOLVENTS, SynthesisError, _resolve_facade, dominant, mix_solvents, react, spec,
    vapour_pressure_bar,
)


STATIONS = {}  # Populated by layer after the station classes are defined.


@dataclass
class Container(pc.Container):
    solvent: dict = field(default_factory=dict)  # public label: volume fractions of named solvents
    temperature_c: float | None = None             # liquid temperature (°C); None: ambient

    def public(self):
        return {"container_id": self.id, "format": self.format, "label": self.label,
                "volume_ml": round(self.well.volume_ul / 1000.0, 4), "solvent": dict(self.solvent),
                "sealed": self.plate.seal != "none"}


def _lineage_label(name):
    """The agent's name of a container as a lineage label (None: numbered tube-N)."""
    return name if isinstance(name, str) and name and not lineage.SAMPLE_ID.fullmatch(name) else None


def _has_contents(well):
    return well.volume_ul > 0 or bool(well.components)


class SynthesisCell:
    """Bench, stations, containers and the integrated clock of the batch 5b stations."""

    def __init__(self, *, seed=0, ambient_c=AMBIENT_C, faults=None, official_ops=False):
        self.seed = seed
        self.ambient_c = float(ambient_c)
        self.official_ops = bool(official_ops)
        self.time_s = 0.0
        self.clock = _resolve_facade("ReactionClock", ReactionClock)(self, seed=seed)
        self.containers = {}
        self.stations = {}
        self.ledger = {"waste": {}, "system": {}, "cartridge": {}, "exported": {}, "supplied": {}, "diluent_ul": 0.0}
        self._faults = dict(faults or {})
        self._counter = 0

    # ------------------------------------------------------------- stations
    def add_station(self, key, device_id=None, *, official_ops=None):
        cls = _resolve_facade("STATIONS", STATIONS)[key]
        device_id = device_id or cls.DEFAULT_ID
        if device_id in self.stations:
            raise ValueError(f"device {device_id} exists")
        enabled = self.official_ops if official_ops is None else bool(official_ops)
        kw = {"official_ops": enabled} if (cls.OFFICIAL_OPS_COMMANDS or cls.OFFICIAL_OPS_IMMEDIATE or cls.OFFICIAL_OPS_SETTINGS) else {}
        self.stations[device_id] = cls(self, device_id, faults=self._faults.get(device_id), **kw)
        return self.stations[device_id]

    def _station(self, device_id):
        if device_id not in self.stations:
            raise dc.ValidationError("device", f"unknown device {device_id!r}", f"use one of {', '.join(self.stations)}")
        return self.stations[device_id]

    # ------------------------------------------------------------- exposure on the clock
    def _conditions(self, container_id):
        container = self.containers[container_id]
        where, position = container.location
        station = self.stations.get(where)
        if station is not None:
            conditions = station.container_conditions(position)
            if conditions is not None:
                return conditions
        return sample_clock.Conditions(temperature_c=self.ambient_c)

    def expose(self, container, duration_s, surroundings_c):
        """Relax the liquid temperature towards surroundings_c (first order, BENCH_TAU_S) and react meanwhile."""
        well = container.well
        start = surroundings_c if container.temperature_c is None else container.temperature_c
        if well.volume_ul <= 0:
            container.temperature_c = surroundings_c + (start - surroundings_c) * _resolve_facade("exp", exp)(-duration_s / BENCH_TAU_S)
            return
        pieces = 1 if start == surroundings_c else max(1, _resolve_facade("ceil", ceil)(duration_s / 60.0))
        h = duration_s / pieces
        temperature = start
        for _ in range(pieces):
            after = surroundings_c + (temperature - surroundings_c) * _resolve_facade("exp", exp)(-h / BENCH_TAU_S)
            well = _resolve_facade("react", react)(well, h, (temperature + after) / 2)
            temperature = after
        if abs(temperature - surroundings_c) < 1e-6:
            temperature = surroundings_c
        container.well = well
        container.temperature_c = temperature

    # ------------------------------------------------------------- containers (human handling)
    def new_container(self, fmt, components=None, *, volume_ul=0.0, label="", solvent=None, seal=None,
                      temperature_c=None, container_id=None):
        if fmt not in CONTAINER_FORMATS:
            raise ValueError(f"unknown container format {fmt}")
        description, capacity, default_seal = CONTAINER_FORMATS[fmt]
        if volume_ul > capacity:
            raise ValueError(f"{fmt} holds at most {capacity} µL")
        for name in solvent or {}:
            if name not in SOLVENTS:
                raise ValueError(f"unknown solvent {name}")
        self._counter += 1
        container_id = container_id or f"{fmt}-{self._counter}"
        if container_id in self.containers:
            raise ValueError(f"container {container_id} exists")
        plate = _resolve_facade("Plate", Plate)(container_id, fmt, 50.0, capacity, {}, {}, seal=default_seal if seal is None else seal)
        plate.wells["A1"] = _resolve_facade("Well", Well)(float(volume_ul), 0.0, components=sample_state.components(components or {}))
        container_type = _resolve_facade("Container", Container)
        container = container_type(container_id, fmt, plate, label=label, solvent=dict(solvent or {}),
                                   temperature_c=self.ambient_c if temperature_c is None else temperature_c)
        self.containers[container_id] = container
        self.clock.track(plate, lambda cid=container_id: self._conditions(cid))
        return container_id

    def _touch(self, *container_ids):
        for container_id in container_ids:
            self.clock.commit(self.containers[container_id].plate)

    def _free(self, container_id):
        where = self.containers[container_id].location[0]
        station = self.stations.get(where)
        if station is not None and station.active is not None:
            raise pc.StationError("DeviceBusy", f"{container_id} is in {where}, which is running", "wait for the job")

    def transfer(self, source_id, target_id, volume_ul):
        """Pipette volume_ul from source into target (ideal pipetting at the mean composition)."""
        self._transfer(source_id, target_id, volume_ul, "transfer", self.containers[target_id].label
                       if target_id in self.containers else None)

    def _transfer(self, source_id, target_id, volume_ul, op, name):
        self.sync()
        self._free(source_id)
        self._free(target_id)
        self._touch(source_id, target_id)
        source, target = self.containers[source_id], self.containers[target_id]
        if not 0 < volume_ul <= source.well.volume_ul:
            raise ValueError("transfer needs a liquid source holding at least the requested volume")
        if target.well.volume_ul + volume_ul > target.plate.well_capacity_ul:
            raise ValueError("the target container would overflow")
        log = lineage.active(self)
        wells = (source.well, target.well) if log is not None else None
        kept, taken = sample_state.split(source.well.components, volume_ul / source.well.volume_ul)
        source.well = _resolve_facade("replace", replace)(source.well, volume_ul=source.well.volume_ul - volume_ul, components=kept)
        t_source = source.temperature_c if source.temperature_c is not None else self.ambient_c
        t_target = target.temperature_c if target.temperature_c is not None else self.ambient_c
        before = target.well.volume_ul
        target.solvent = _resolve_facade("mix_solvents", mix_solvents)([(before, target.solvent), (volume_ul, source.solvent)])
        target.well = _resolve_facade("replace", replace)(target.well, volume_ul=before + volume_ul,
                              components=sample_state.combine(target.well.components, taken))
        target.temperature_c = (t_target * before + t_source * volume_ul) / (before + volume_ul)
        if log is not None:
            self._lineage_move(log, op, source_id, target_id, wells, volume_ul, name)

    def aliquot(self, source_id, volume_ul, fmt, *, label="", container_id=None):
        target = self.new_container(fmt, label=label or self.containers[source_id].label, container_id=container_id)
        self._transfer(source_id, target, volume_ul, "aliquot", label)
        return target

    def dry_load(self, source_id, *, label=""):
        """Adsorb a whole solution onto a Samplet (human step: the solvent is evaporated, components stay)."""
        self.sync()
        self._free(source_id)
        self._touch(source_id)
        source = self.containers[source_id]
        samplet = self.new_container("selekt_samplet", dict(source.well.components), label=label or source.label)
        self.ledger["waste"]["liquid_ul"] = self.ledger["waste"].get("liquid_ul", 0.0) + source.well.volume_ul
        log = lineage.active(self)
        before = source.well if log is not None else None
        source.well = _resolve_facade("replace", replace)(source.well, volume_ul=0.0, components=sample_state.EMPTY)
        if log is not None:
            self._lineage_dry_load(log, source_id, samplet, before, label)
        return samplet

    def to_analytical(self, source_id, volume_ul, station, vial_id, *, dilute_to_ul=None):
        """Hand an aliquot to a batch 1 AnalyticalStation vial (optionally diluted with sample solvent)."""
        self.sync()
        self._free(source_id)
        self._touch(source_id)
        source = self.containers[source_id]
        if not 0 < volume_ul <= source.well.volume_ul:
            raise ValueError("to_analytical needs at least the requested volume")
        kept, taken = sample_state.split(source.well.components, volume_ul / source.well.volume_ul)
        log = lineage.active(self)
        before = source.well if log is not None else None
        source.well = _resolve_facade("replace", replace)(source.well, volume_ul=source.well.volume_ul - volume_ul, components=kept)
        final = max(volume_ul, dilute_to_ul or volume_ul)
        self.ledger["diluent_ul"] += final - volume_ul
        for name, item in taken.items():
            self.ledger["exported"][name] = self.ledger["exported"].get(name, 0.0) + item.amount
        self.ledger["exported"]["liquid_ul"] = self.ledger["exported"].get("liquid_ul", 0.0) + volume_ul
        vial = station.add_vial(vial_id, final, {name: item.amount for name, item in taken.items()},
                                capacity_ul=max(2000.0, final))
        if log is not None:
            self._lineage_export(log, source_id, before, volume_ul, vial, dilute_to_ul)
        return vial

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

    def place_new(self, device_id, position, container_id):
        """Station-made container (fraction, collection) placed directly at a station position."""
        self._station(device_id).tray[position] = container_id
        self.containers[container_id].location = (device_id, position)

    def book(self, account, components, liquid_ul=0.0):
        ledger = self.ledger[account]
        for name, item in components.items():
            amount = item.amount if hasattr(item, "amount") else item
            if amount:
                ledger[name] = ledger.get(name, 0.0) + amount
        if liquid_ul:
            ledger["liquid_ul"] = ledger.get("liquid_ul", 0.0) + liquid_ul

    # ------------------------------------------------------------- lineage hooks (simulator/lineage.py)
    def lineage_sample(self, log, container_id, well, time_s):
        """The lineage node held in a container (one well, position A1); contents prepared on the bench before the
        log saw them become a stock origin named by the container label."""
        return lineage.held(log, container_id, "A1", well, time_s=time_s, origin="stock",
                            label=_resolve_facade("_lineage_label", _lineage_label)(self.containers[container_id].label), instrument="bench")

    def _lineage_move(self, log, op, source_id, target_id, before, volume_ul, name):
        """A bench transfer: into an empty container a child of the source (op transfer or aliquot), into a filled
        one a merge of both. Ideal pipetting: the taken volume is the commanded one."""
        before_source, before_target = before
        source = self.lineage_sample(log, source_id, before_source, self.time_s)
        inputs = [(source, volume_ul)]
        if _resolve_facade("_has_contents", _has_contents)(before_target):
            prior = self.lineage_sample(log, target_id, before_target, self.time_s)
            inputs.insert(0, (prior, before_target.volume_ul))
            made, op = log.new_node([prior, source], label=_resolve_facade("_lineage_label", _lineage_label)(name)), "merge"
        else:
            made = log.new_node([source], label=_resolve_facade("_lineage_label", _lineage_label)(name))
        target = self.containers[target_id]
        log.record(op, instrument="bench", time_s=self.time_s, inputs=inputs,
                   outputs=[(made, (target_id, "A1"), target.well.volume_ul)], params={"command": op},
                   set_volume_ul=volume_ul, loss_ul=sum(volume for _, volume in inputs) - target.well.volume_ul)
        self.containers[source_id].well = lineage.tag(self.containers[source_id].well, source)
        target.well = lineage.tag(target.well, made)

    def _lineage_dry_load(self, log, source_id, samplet, before, label):
        """The whole solution adsorbed on a Samplet: a child node without liquid; the evaporated solvent is the loss."""
        source = self.lineage_sample(log, source_id, before, self.time_s)
        made = log.new_node([source], label=_resolve_facade("_lineage_label", _lineage_label)(label))
        log.record("transfer", instrument="bench", time_s=self.time_s, inputs=[(source, before.volume_ul)],
                   outputs=[(made, (samplet, "A1"), 0.0)], params={"command": "dry_load"}, loss_ul=before.volume_ul)
        self.containers[source_id].well = lineage.tag(self.containers[source_id].well, source)
        self.containers[samplet].well = lineage.tag(self.containers[samplet].well, made)

    def _lineage_export(self, log, source_id, before, volume_ul, vial, dilute_to_ul):
        """An aliquot handed to an analytical station vial: a child of the exported sample at that vial (named by the
        agent's vial id). The diluent is a parent too: the agent chose to add it (dilute_to_ul), so it is a visible
        stock origin, as every material the agent adds (sample_lineage_plan.md section 8). The vial's well carries the
        child's ID, so the analytical side's log links its own root to it (``external``)."""
        source = self.lineage_sample(log, source_id, before, self.time_s)
        inputs, parents = [(source, volume_ul)], [source]
        diluent = vial.well.volume_ul - volume_ul
        if diluent > 0:
            supply = log.at("stock", "diluent")
            if not supply:
                supply = log.new_node(origin="stock", label="diluent")
                log.record("origin", instrument="bench", time_s=self.time_s, outputs=[(supply, ("stock", "diluent"), 0.0)])
            inputs.append((supply, diluent))
            parents.append(supply)
        made = log.new_node(parents, label=_resolve_facade("_lineage_label", _lineage_label)(vial.id))
        log.record("aliquot", instrument="bench", time_s=self.time_s, inputs=inputs,
                   outputs=[(made, ("analytical", vial.id), vial.well.volume_ul)],
                   params={"command": "to_analytical", "to": "analytical", "vial_id": vial.id,
                           "dilute_to_ul": dilute_to_ul}, set_volume_ul=volume_ul)
        self.containers[source_id].well = lineage.tag(self.containers[source_id].well, source)
        vial.well = lineage.tag(vial.well, made)

    # ------------------------------------------------------------- time
    def sync(self):
        self.clock.advance_to(self.time_s)

    def advance_to(self, time_s):
        if not _resolve_facade("isfinite", isfinite)(time_s) or time_s < self.time_s:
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
        commands = station.active_commands()
        if verb not in commands:
            raise dc.ValidationError("action", f"{station.device_id} has no action {verb!r}",
                                     f"use one of {', '.join(commands)}")
        settings = station.resolve_settings(step.get("settings", {}))
        arguments = {key: value for key, value in step.items() if key not in ("action", "device", "settings")}
        job_id = station.start(verb, arguments, settings)
        self.advance_to(station.jobs[job_id]["expected_finish_s"])
        return _resolve_facade("deepcopy", deepcopy)(station.jobs[job_id])

    # ------------------------------------------------------------- evaluator view
    def truth(self):
        self.sync()
        out = {}
        for container_id, container in sorted(self.containers.items()):
            self._touch(container_id)
            well = container.well
            out[container_id] = {"volume_ul": well.volume_ul, "location": list(container.location),
                                 "temperature_c": container.temperature_c, "solvent": dict(container.solvent),
                                 "components": {name: item.amount for name, item in well.components.items()}}
        return {"time_s": self.time_s, "containers": out, "ledger": _resolve_facade("deepcopy", deepcopy)(self.ledger),
                "stations": {device_id: station.hidden() for device_id, station in self.stations.items()}}


# ---------------------------------------------------------------- station base

def _s(kind, description, *, evidence, source, affects, **keys):
    return _resolve_facade("spec", spec)(kind, description, evidence=evidence, source=source, affects=affects, **keys)


class Station(pc.Station):
    """physchem_devices.Station with a job-keyed noise stream (a partial re-run reproduces the same draws)."""

    STATUS = {}
    LINEAGE_OP = "transform"  # lineage operation of a job (simulator/lineage.py)
    LINEAGE_VESSELS = None    # tray positions whose contents react in place; None: every container the job changes

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._draw = _resolve_facade("Random", Random)(f"{cell.seed}:{device_id}:draw")

    def start(self, verb, arguments, settings):
        self.cell.sync()
        command = self.active_commands().get(verb)
        if self.state == "faulted" and command and command.get("allow_faulted", False) and self.active is None:
            self.state = "idle"
            try:
                job_id = super().start(verb, arguments, settings)
            except Exception:
                self.state = "faulted"
                raise
            self._hidden[job_id]["resume_state"] = "faulted"
            self._hidden[job_id]["fault_s"] = None
            self._hidden[job_id]["fault"] = None
            return job_id
        return super().start(verb, arguments, settings)

    def _end(self, job_id, status, error):
        resume_state = self._hidden[job_id].get("resume_state", "idle")
        super()._end(job_id, status, error)
        if status != "failed" and resume_state != "idle":
            self.state = resume_state

    @classmethod
    def evidence(cls):
        rows = super().evidence()
        if cls.OFFICIAL_OPS_SETTINGS or cls.OFFICIAL_OPS_COMMANDS or cls.OFFICIAL_OPS_IMMEDIATE:
            official = set(cls.OFFICIAL_OPS_SETTINGS) | set(cls.OFFICIAL_OPS_COMMANDS) | set(cls.OFFICIAL_OPS_IMMEDIATE)
            prefixes = tuple(f"{cls.KEY}.{name}." for name in official)
            return {k: v for k, v in rows.items() if not k.startswith(prefixes)}
        return rows

    def job_rng(self, tag=""):
        return _resolve_facade("Random", Random)(f"{self.cell.seed}:{self.device_id}:{self._count + (0 if self.active else 1)}:{tag}")

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        if not error and elapsed_s >= plan["duration_s"] - 1e-6 and "outcome" in plan:
            outcome = plan["outcome"]
        else:
            outcome = self.simulate(plan, stop_s=elapsed_s)
        log = lineage.active(self.cell)
        before = self._lineage_before(outcome) if log is not None else None
        self.apply(outcome)
        if log is not None:
            self._lineage_job(log, job_id, outcome, before)
        self._hidden[job_id]["truth"] = outcome.get("truth", {})
        return None if error else outcome["result"]

    # ------------------------------------------------------------- lineage (one event per job)
    def _lineage_before(self, outcome):
        """Contents before the job's effect: the containers it changes and the tray positions it fills."""
        cell = self.cell
        changed = {container_id: cell.containers[container_id].well for container_id in outcome.get("wells", {})}
        filled = {position: (self.tray[position], cell.containers[self.tray[position]].well)
                  for position in outcome.get("new", {}) if position in self.tray}
        return changed, filled

    def _lineage_job(self, log, job_id, outcome, before):
        """One event for the whole job (LINEAGE_OP): vessels reacted in place become new nodes whose parent is the
        sample before the reaction; containers the job draws from (reservoirs, reagent bottles, the injected sample)
        are inputs with the volume taken; every vessel the instrument fills is its own node and output row (the
        parents are the drawn samples, plus the earlier contents of a tube it adds to). Liquid the instrument
        supplies itself (eluent) is an input from a station node the agent does not see. time_s is the job start;
        params are the agent's command (its name, arguments and settings)."""
        cell, job = self.cell, self.jobs[job_id]
        changed, filled = before
        time_s = job["started_s"]
        mark = log.checkpoint()
        try:
            vessels = set(changed) if self.LINEAGE_VESSELS is None else \
                {self.tray[position] for position in self.LINEAGE_VESSELS if position in self.tray}
            inputs, outputs, drawn, tags = [], [], [], {}
            for container_id, well in changed.items():
                container = cell.containers[container_id]
                after = container.well
                if container_id in vessels:
                    sample = cell.lineage_sample(log, container_id, well, time_s)
                    made = log.new_node([sample], label=_resolve_facade("_lineage_label", _lineage_label)(container.label))
                    inputs.append((sample, well.volume_ul))
                    outputs.append((made, (container_id, "A1"), after.volume_ul))
                    tags[container_id] = made
                elif well.volume_ul != after.volume_ul or well.components != after.components:
                    sample = cell.lineage_sample(log, container_id, well, time_s)
                    inputs.append((sample, well.volume_ul - after.volume_ul))
                    drawn.append(sample)
                    tags[container_id] = sample
            supplied = outcome.get("ledger", {}).get("supplied", ({}, 0.0))[1]
            if supplied > 0:
                supply = log.new_node(origin="station", visible=False)
                log.record("origin", instrument=self.device_id, time_s=time_s,
                           outputs=[(supply, (self.device_id, "solvent"), supplied)])
                inputs.append((supply, supplied))
            for position, (_, _, _, _, label) in outcome.get("new", {}).items():
                container_id = self.tray[position]
                parents, name = list(drawn), label
                if position in filled:
                    name = _resolve_facade("_lineage_label", _lineage_label)(cell.containers[container_id].label)
                    prior_well = filled[position][1]
                    if _resolve_facade("_has_contents", _has_contents)(prior_well):
                        prior = cell.lineage_sample(log, container_id, prior_well, time_s)
                        inputs.append((prior, prior_well.volume_ul))
                        parents.insert(0, prior)
                made = log.new_node(parents, label=name) if parents else log.new_node(origin="station", label=name)
                outputs.append((made, (container_id, "A1"), cell.containers[container_id].well.volume_ul))
                tags[container_id] = made
            if not inputs and not outputs:
                return
            log.record(self.LINEAGE_OP, instrument=self.device_id, time_s=time_s, inputs=inputs, outputs=outputs,
                       params={"command": job["command"], **job["parameters"]["arguments"],
                               **job["parameters"]["settings"]},
                       loss_ul=sum(volume for _, volume in inputs) - sum(volume for _, _, volume in outputs))
            for container_id, sample in tags.items():
                cell.containers[container_id].well = lineage.tag(cell.containers[container_id].well, sample)
        except Exception:
            log.rollback(mark)
            raise

    def simulate(self, plan, stop_s=None):
        raise NotImplementedError

    def apply(self, outcome):
        cell = self.cell
        for container_id, (well, temperature, solvent) in outcome.get("wells", {}).items():
            container = cell.containers[container_id]
            container.well = well
            if temperature is not None:
                container.temperature_c = temperature
            if solvent is not None:
                container.solvent = solvent
        for position, (fmt, well, temperature, solvent, label) in outcome.get("new", {}).items():
            if position in self.tray:
                container = cell.containers[self.tray[position]]
                before = container.well.volume_ul
                container.solvent = _resolve_facade("mix_solvents", mix_solvents)([(before, container.solvent), (well.volume_ul, solvent)])
                container.well = _resolve_facade("replace", replace)(container.well, volume_ul=before + well.volume_ul,
                                         components=sample_state.combine(container.well.components, well.components))
                container.temperature_c = temperature
                continue
            container_id = cell.new_container(fmt, dict(well.components), volume_ul=well.volume_ul, label=label,
                                              solvent=solvent, temperature_c=temperature)
            cell.place_new(self.device_id, position, container_id)
        for account, (components, liquid) in outcome.get("ledger", {}).items():
            cell.book(account, components, liquid)

    def hidden(self):
        out = super().hidden()
        out["draws"] = self.draws() if hasattr(self, "draws") else {}
        return out


def _amounts(well, names=None):
    return {name: item.amount for name, item in well.components.items() if names is None or name in names}


def _range_check(name, value, low, high, unit):
    if not low <= value <= high:
        raise dc.ValidationError(name, f"{name}={value!r} is outside the allowed range",
                                 f"use {low} to {high} {unit}".strip())


def _downsample(rows, limit=600):
    if len(rows) <= limit:
        return rows
    stride = _resolve_facade("ceil", ceil)(len(rows) / limit)
    return rows[::stride] + ([rows[-1]] if (len(rows) - 1) % stride else [])


def _mw_vent_simulate(station, plan, stop_s, atm_bar, unlock_spec):
    dur = plan["duration_s"]
    used = dur if stop_s is None else max(0.0, min(dur, stop_s))
    k = _resolve_facade("exp", exp)(-used / 25.0)
    ambient = station.cell.ambient_c
    t_after = ambient + (station._cavity_temperature_c - ambient) * k
    p_after = atm_bar + (station._cavity_pressure_bar - atm_bar) * k
    wells = {}
    cid = station._cavity_container_id if station._cavity_container_id in station.tray.values() else None
    if cid in station.cell.containers:
        cont = station.cell.containers[cid]
        wells[cont.id] = (cont.well, t_after, None)
    safe = t_after <= unlock_spec["temperature_c"] + 1e-6 and p_after <= unlock_spec["pressure_bar"] + 1e-6
    return {"wells": wells, "duration_s": round(used, 6), "_cavity": (t_after, p_after, cid),
            "result": {"cavity_temperature_c": round(t_after, 2), "cavity_pressure_bar": round(p_after, 3),
                       "unlock_safe": safe, "elapsed_s": round(used, 3)}}


def _asia_prep_simulate(station, plan, stop_s):
    args, dur = plan["args"], plan["duration_s"]
    used = dur if stop_s is None else max(0.0, min(dur, stop_s))
    kind = plan["kind"]
    if kind == "prime_pumps":
        ml = float(args["volume_ml"]) * (used / dur) if dur > 0 else 0.0
        chs = ("a", "b") if args["channels"] == "both" else (args["channels"],)
        primed = dict(station._primed_ml)
        for ch in chs:
            primed[ch] += ml
        ready = all(v >= 0.5 - 1e-9 for v in primed.values())
        ul = len(chs) * ml * 1000.0
        ledger = {"supplied": ({}, ul), "waste": ({}, ul)} if ul > 0 else {}
        return {"duration_s": round(used, 6), "ledger": ledger, "_primed": (primed, ready),
                "result": {"pumps_primed": ready, "primed_ml": {k: round(v, 3) for k, v in primed.items()},
                           "elapsed_s": round(used, 3)}}
    ml = float(args["volume_ml"]) * (used / dur) if dur > 0 else 0.0
    flushed = station._flushed_ml + ml
    clean = flushed >= 2.0 - 1e-9
    frac = 0.0 if ml <= 0 else (1.0 if clean else 1.0 - _resolve_facade("exp", exp)(-ml / 0.5))
    washed = {k: v * frac for k, v in station._reactor_residue.items() if v > 0}
    rem = {k: v - washed.get(k, 0.0) for k, v in station._reactor_residue.items() if v - washed.get(k, 0.0) > 1e-12}
    ul = ml * 1000.0
    ledger = {"supplied": ({}, ul), "waste": (washed, ul),
              "system": ({k: -v for k, v in washed.items()}, 0.0)} if (ul > 0 or washed) else {}
    return {"duration_s": round(used, 6), "ledger": ledger, "_flush": (rem, clean, flushed),
            "result": {"reactor_clean": clean, "flushed_ml": round(flushed, 3), "elapsed_s": round(used, 3)}}


def _asia_prep_plan(verb, args, active_bpr, resistance, pump_limit):
    flow = float(args["flow_ul_min"])
    pump = active_bpr + flow / 1000.0 * (resistance["common"] + resistance["branch"])
    if pump > pump_limit:
        raise _resolve_facade("SynthesisError", SynthesisError)(
            "PressureLimitExceeded", f"{verb} pump would reach {pump:.2f} bar", "lower flow_ul_min or back_pressure")
    dur = round(float(args["volume_ml"]) * 1000.0 / (flow / 60.0), 6)
    return {"kind": verb, "args": args, "duration_s": dur, "containers": []}


def _mw_immediate(station, verb):
    if verb == "close_cover":
        station._cover_open = False
        return {"cover_open": False}
    if not station._safe_to_unlock():
        raise _resolve_facade("SynthesisError", SynthesisError)(
            "CoverLocked", f"cavity at {station._cavity_temperature_c:.1f} °C / {station._cavity_pressure_bar:.2f} bar",
            "call vent_cavity first", official=True)
    station._cover_open = True
    return {"cover_open": True, "cavity_temperature_c": round(station._cavity_temperature_c, 2),
            "cavity_pressure_bar": round(station._cavity_pressure_bar, 3)}


def _selekt_prep_plan(verb, args, settings, cartridges):
    cv = cartridges[settings["cartridge"]][0]
    flow = float(args["flow_rate"])
    if verb == "prime_lines":
        dur = round(float(args["volume_ml"]) / flow * 60.0, 6)
        return {"kind": "prime_lines", "args": args, "duration_s": dur, "containers": [], "cv_ml": cv}
    vol_ml = float(args["column_volumes"]) * cv
    dur = round(vol_ml / flow * 60.0, 6)
    return {"kind": "flush_column", "args": args, "duration_s": dur, "containers": [], "cv_ml": cv}


def _selekt_prep_simulate(station, plan, stop_s, min_prime_ml, min_flush_cv):
    args, dur = plan["args"], plan["duration_s"]
    used = dur if stop_s is None else max(0.0, min(dur, stop_s))
    frac_time = (used / dur) if dur > 0 else 0.0
    if plan["kind"] == "prime_lines":
        ml = float(args["volume_ml"]) * frac_time
        primed_ml = station._primed_ml + ml
        ready = primed_ml >= min_prime_ml - 1e-9
        ul = ml * 1000.0
        ledger = {"supplied": ({}, ul), "waste": ({}, ul)} if ul > 0 else {}
        return {"duration_s": round(used, 6), "ledger": ledger, "_selekt_prime": (primed_ml, ready),
                "result": {"lines_primed": ready, "primed_ml": round(primed_ml, 3), "elapsed_s": round(used, 3)}}
    cv_added = float(args["column_volumes"]) * frac_time
    flushed_cv = station._flushed_cv + cv_added
    clean = flushed_cv >= min_flush_cv - 1e-9
    wash_frac = 0.0 if cv_added <= 0 else (1.0 if clean else 1.0 - _resolve_facade("exp", exp)(-cv_added))
    washed = {k: v * wash_frac for k, v in station._column_residue.items() if v > 0}
    rem = {k: v - washed.get(k, 0.0) for k, v in station._column_residue.items() if v - washed.get(k, 0.0) > 1e-12}
    ul = cv_added * plan["cv_ml"] * 1000.0
    ledger = {"supplied": ({}, ul), "waste": (washed, ul),
              "cartridge": ({k: -v for k, v in washed.items()}, 0.0)} if (ul > 0 or washed) else {}
    return {"duration_s": round(used, 6), "ledger": ledger, "_selekt_flush": (rem, clean or not rem, flushed_cv),
            "result": {"column_clean": clean or not rem, "flushed_cv": round(flushed_cv, 3), "elapsed_s": round(used, 3)}}


def _mya4_prep_plan(station, verb, args, min_purge_s, cool_rate_c_s):
    loaded = [z for z in station.POSITIONS if z in station.tray]
    zones = list(args.get("zones") or loaded or list(station.POSITIONS))
    if verb == "purge_inert_gas":
        dur = float(args["duration_s"])
        return {"kind": "purge_inert_gas", "zones": zones, "duration_s": dur, "min_duration_s": min_purge_s, "containers": []}
    target = float(args["target_temperature_c"])
    max_delta = 0.0
    cids = []
    for z in zones:
        t_cur = station._zone_temps.get(z, station.cell.ambient_c)
        if z in station.tray:
            cont = station.cell.containers[station.tray[z]]
            cids.append(cont.id)
            if cont.temperature_c is not None:
                t_cur = max(t_cur, cont.temperature_c)
        max_delta = max(max_delta, t_cur - target)
    dur = max(1.0, round(max_delta / cool_rate_c_s, 6))
    return {"kind": "cool_down", "zones": zones, "target_temperature_c": target, "rate_c_s": cool_rate_c_s,
            "duration_s": dur, "containers": cids}


def _mya4_prep_simulate(station, plan, stop_s):
    dur = plan["duration_s"]
    used = dur if stop_s is None else max(0.0, min(dur, stop_s))
    if plan["kind"] == "purge_inert_gas":
        ok = used >= plan["min_duration_s"] - 1e-9
        purged = set(station._purged_zones) | (set(plan["zones"]) if ok else set())
        return {"duration_s": round(used, 6), "_mya_purged": purged,
                "result": {"zones": list(plan["zones"]), "purged": ok, "purged_zones": sorted(purged),
                           "elapsed_s": round(used, 3)}}
    target = plan["target_temperature_c"]
    rate = plan["rate_c_s"]
    new_temps = dict(station._zone_temps)
    wells = {}
    for z in plan["zones"]:
        t_cur = new_temps.get(z, station.cell.ambient_c)
        if z in station.tray:
            cont = station.cell.containers[station.tray[z]]
            if cont.temperature_c is not None:
                t_cur = max(t_cur, cont.temperature_c)
        t_after = max(target, t_cur - rate * used) if t_cur > target else t_cur
        new_temps[z] = t_after
        if z in station.tray:
            cont = station.cell.containers[station.tray[z]]
            wells[cont.id] = (cont.well, t_after, None)
    return {"wells": wells, "duration_s": round(used, 6), "_mya_temps": new_temps,
            "result": {"zones": list(plan["zones"]), "target_temperature_c": target,
                       "zone_temperatures_c": {str(z): round(t, 2) for z, t in new_temps.items()},
                       "elapsed_s": round(used, 3)}}


def _mw_vial_run(station, container, settings, rng, stop_s, *, vials, noise, unlock):
    cell = station.cell
    well = container.well
    vial = vials[container.format]
    solvent = _resolve_facade("dominant", dominant)(container.solvent)
    props = SOLVENTS.get(solvent) if solvent is not None else None
    density = props["density_kg_m3"] if props is not None else 1000.0
    cp = props["cp_j_kg_k"] if props is not None else 2000.0
    loss = props["dielectric_loss"] if props is not None else None
    volume_ml = well.volume_ul / 1000.0
    heat_cap = volume_ml * 1e-6 * density * cp + vial["vial_j_k"]
    eta = 0.001 if loss is None else max(0.01, loss / (loss + MW_EFFICIENCY_SCALE))
    ambient = cell.ambient_c
    temperature = container.temperature_c if container.temperature_c is not None else ambient
    fill_c = temperature
    vp_fn = _resolve_facade("vapour_pressure_bar", vapour_pressure_bar)
    air0 = max(0.0, ATM_BAR - (vp_fn(solvent, fill_c) if props is not None else 0.0))
    deviation = station._ir_deviation * (1.0 + (1.0 - settings["stirring"] / 1200.0))
    ruby = settings["temperature_sensor"] == "Ruby"

    def pressure(t):
        vp = vp_fn(solvent, t) if props is not None else 0.0
        return air0 * (t + 273.15) / (fill_c + 273.15) + vp

    def ir(t):
        return ambient + (t - ambient) * (1 - deviation)

    def sensor(t):
        return t if ruby else ir(t)

    low, high = ambient, 400.0
    if pressure(400.0) <= settings["pressure_limit"]:
        plimit_t = 400.0
    else:
        for _ in range(60):
            middle = (low + high) / 2
            low, high = (middle, high) if pressure(middle) < settings["pressure_limit"] else (low, middle)
        plimit_t = low
    target = settings["temperature"] if ruby else ambient + (settings["temperature"] - ambient) / (1 - deviation)
    ua, cool_ua = vial["ua_w_k"], vial["cool_ua_w_k"]
    history, t, energy = [], 0.0, 0.0
    status = "completed"
    noise_t, noise_p = noise["temperature_k"], noise["pressure_bar"]
    stop = float("inf") if stop_s is None else stop_s

    def log(power):
        history.append({"time_s": round(t, 2), "temperature_ir_c": round(ir(temperature) + rng.gauss(0, noise_t), 2),
                        "temperature_ruby_c": round(temperature + rng.gauss(0, noise_t), 2) if ruby else None,
                        "pressure_bar": round(max(0.0, pressure(temperature) + rng.gauss(0, noise_p)), 3),
                        "power_w": round(power, 1)})

    log(0.0)
    start_sensor = sensor(temperature)
    dt = 0.5
    reached = False
    limited = False
    while t < stop:
        if settings["heating_mode"] == "heat_in_time":
            frac = min(1.0, (t + dt) / settings["heat_time"])
            setpoint = start_sensor + (settings["temperature"] - start_sensor) * frac
        else:
            setpoint = settings["temperature"]
        internal_sp = setpoint if ruby else ambient + (setpoint - ambient) / (1 - deviation)
        goal = min(internal_sp, plimit_t)
        if internal_sp > plimit_t and temperature >= plimit_t - 1.0:
            limited = True
        power = (heat_cap * (goal - temperature) / 2.0 + ua * (temperature - ambient)) / eta
        power = min(settings["max_power"], max(0.0, power))
        absorbed = min(eta * power, MW_POWER_DENSITY * volume_ml)
        after = temperature + (absorbed - ua * (temperature - ambient)) * dt / heat_cap
        well = _resolve_facade("react", react)(well, dt, (temperature + after) / 2)
        temperature, t, energy = after, t + dt, energy + power * dt
        if round(t / dt) % 4 == 0:
            log(power)
        if settings["heating_mode"] == "heat_in_time":
            if t >= settings["heat_time"]:
                reached = temperature >= min(target, plimit_t) - 2.0
                break
        elif temperature >= min(target, plimit_t) - 0.5:
            reached = True
            break
        if t >= 1800.0 and settings["heating_mode"] == "as_fast_as_possible":
            break
    heating_s = t
    if not reached and t < stop:
        status = "setpoint_not_reached"
    hold_t = min(target, plimit_t) if reached else temperature
    if reached:
        temperature = hold_t
    hold_power = min(settings["max_power"], ua * (hold_t - ambient) / eta)
    if (hold_power >= settings["max_power"] - 1e-9 or ua * (hold_t - ambient) > MW_POWER_DENSITY * volume_ml) and reached:
        status = "setpoint_not_reached"
    held = 0.0
    chunk = max(1.0, settings["hold_time"] / 500.0)
    while held < settings["hold_time"] - 1e-9 and t < stop:
        h = min(chunk, settings["hold_time"] - held, stop - t)
        well = _resolve_facade("react", react)(well, h, temperature)
        held, t, energy = held + h, t + h, energy + hold_power * h
        log(hold_power)
    cooled = 0.0
    while t < stop and cooled < 3600.0:
        if (sensor(temperature) <= settings["cool_to"] and temperature <= unlock["temperature_c"]
                and pressure(temperature) <= unlock["pressure_bar"]):
            break
        h = 1.0
        after = ambient + (temperature - ambient) * _resolve_facade("exp", exp)(-(ua + cool_ua) * h / heat_cap)
        well = _resolve_facade("react", react)(well, h, (temperature + after) / 2)
        temperature, t, cooled = after, t + h, cooled + h
        if round(cooled) % 2 == 0:
            log(0.0)
    if limited and status == "completed":
        status = "pressure_limited"
    result = {"status": status, "max_temperature_c": round(max(
        (row["temperature_ruby_c"] if ruby else row["temperature_ir_c"]) for row in history), 2),
              "max_pressure_bar": round(max(row["pressure_bar"] for row in history), 3),
              "heating_time_s": round(heating_s, 2), "hold_time_s": round(held, 2),
              "cooling_time_s": round(cooled, 2), "energy_kj": round(energy / 1000.0, 3),
              "history": _resolve_facade("_downsample", _downsample)(history)}
    truth = {"max_internal_c": round(max(hold_t, temperature), 3), "plimit_internal_c": round(plimit_t, 3)}
    return well, temperature, t, pressure(temperature), result, truth
