"""Compound management cell, instrument layer and generated manuals."""

from copy import deepcopy
import json
from math import isfinite

from labdojo.simulator import lineage, sample_state
from labdojo.simulator.compound_management.constants import P, SOLVENT
from labdojo.simulator.compound_management.instruments import ASSETS, DEVICE_TYPES, PowderDosingStation, ReagentDispenser
from labdojo.simulator.compound_management.runtime import (
    OFFICIAL_STATION_ERRORS, STATION_ERRORS, Exposure, GridClock, StationError, _has_contents, _lineage_tag,
)
from labdojo.simulator.compound_management.settings import (
    COMMANDS, GENERIC, INFO, JOB_FIELDS, OFFICIAL_COMMANDS, SETTINGS, _check, device_commands, validate_step,
)
from labdojo.simulator.device_commands import (
    FRAMEWORK_ERRORS, UNDEFINED_ERROR, FrameworkError, SilaError, UndefinedExecutionError, ValidationError, arg,
)


# ---------------------------------------------------------------- the cell

class CompoundManagementCell:
    """Global sample state, clock and devices of the compound-management workstations."""

    def __init__(self, *, seed=0, relative_humidity=None, temperature_c=None, steps=None, hygroscopicity=None,
                 official_ops=False):
        self.seed = seed
        if isinstance(official_ops, dict):
            self._official_ops_spec = {str(key): bool(val) for key, val in official_ops.items()}
            self.official_ops = any(self._official_ops_spec.values())
        elif isinstance(official_ops, (set, frozenset, list, tuple)):
            self._official_ops_spec = {str(key): True for key in official_ops}
            self.official_ops = bool(self._official_ops_spec)
        else:
            self._official_ops_spec = bool(official_ops)
            self.official_ops = bool(official_ops)
        self.relative_humidity = P("cell.relative_humidity") if relative_humidity is None else relative_humidity
        self.temperature_c = P("cell.temperature_c") if temperature_c is None else temperature_c
        self.time_s = 0.0
        self.clock = GridClock(steps)
        self.clock.hygroscopicity = dict(hygroscopicity or {})
        self.labware, self.location, self.devices = {}, {}, {}
        self.waste = {}

    def _device_official_ops(self, asset, device_id):
        if isinstance(self._official_ops_spec, dict):
            if device_id in self._official_ops_spec:
                return self._official_ops_spec[device_id]
            return self._official_ops_spec.get(asset, False)
        return bool(self._official_ops_spec)

    def add_device(self, asset, device_id, **kwargs):
        official_ops = kwargs.pop("official_ops", self._device_official_ops(asset, device_id))
        self.devices[device_id] = DEVICE_TYPES[asset](
            self, device_id, seed=kwargs.pop("seed", self.seed), official_ops=official_ops, **kwargs
        )
        return self.devices[device_id]

    def add_labware(self, labware):
        if labware.id in self.labware:
            raise ValueError(f"labware {labware.id} exists")
        self.labware[labware.id] = labware
        self.location[labware.id] = None
        self.clock.track(labware, lambda lw=labware: self._exposure(lw))
        return labware

    def _exposure(self, labware):
        ambient_evap = (
            self._official_ops_spec is True
            or (isinstance(self._official_ops_spec, dict) and self._official_ops_spec.get("tube_decapper", False))
            or any(d.key == "tube_decapper" and getattr(d, "official_ops", False) for d in self.devices.values())
        )
        base = Exposure(self.relative_humidity, self.temperature_c, labware.exposure(),
                        ambient_evap=ambient_evap)
        where = self.location[labware.id]
        return base if where is None else self.devices[where[0]].exposure(labware, base)

    def to_waste(self, portion):
        for name, amount in sample_state.amounts(portion).items():
            self.waste[name] = self.waste.get(name, 0.0) + amount

    # -- lineage hooks (simulator/lineage.py); only called while the cell carries a log
    def lineage_saved(self):
        """The sample state a job's effect may change (labware, device state, waste, clock ledger), to restore
        when the effect raises part way."""
        return ({labware_id: deepcopy(vars(labware)) for labware_id, labware in self.labware.items()},
                {device_id: deepcopy({key: value for key, value in vars(device).items() if key != "cell"})
                 for device_id, device in self.devices.items()},
                deepcopy(self.waste), deepcopy(self.clock.ledger), dict(self.location))

    def lineage_restore(self, saved):
        labware, devices, waste, ledger, location = saved
        for labware_id, state in labware.items():
            vars(self.labware[labware_id]).update(state)
        for device_id, state in devices.items():
            vars(self.devices[device_id]).update(state)
        self.waste, self.location = waste, location
        self.clock.ledger.clear()
        self.clock.ledger.update(ledger)

    def lineage_sample(self, log, holder, position, well, time_s):
        """The lineage node at a labware position. Contents from before the log: a stock origin for a bottle or
        dosing head (labelled with its labware id), a plate origin (tube-N) for a plate or rack position."""
        single = len(holder.positions) == 1
        return lineage.held(log, holder.id, position, well, time_s=time_s, origin="stock" if single else "plate",
                            label=holder.id if single and not lineage.SAMPLE_ID.fullmatch(holder.id) else None,
                            instrument="bench")

    def lineage_waste(self, log, instrument, time_s, sample_id, volume_ul):
        """Liquid of a sample discarded to the cell waste: consume, no output, the whole volume is the loss."""
        log.record("consume", instrument=instrument, time_s=time_s, inputs=[(sample_id, volume_ul)],
                   params={"to": "waste"}, loss_ul=volume_ul)

    def lineage_transfer(self, log, instrument, time_s, source, destination, taken_ul, spilled_ul, *, params,
                         set_volume_ul):
        """A dispense of ``taken_ul`` from source into destination, each given as (labware, position, well before):
        into an empty position a child of the source (transfer), into a filled one a merge of both. The output row
        holds the well's actual volume after the dispense; what ran over the rim is the loss. Returns the new node."""
        source_holder, source_position, source_well = source
        holder, position, prior = destination
        sample = self.lineage_sample(log, source_holder, source_position, source_well, time_s)
        inputs, parents, op = [(sample, taken_ul)], [sample], "transfer"
        if _has_contents(prior):
            held = self.lineage_sample(log, holder, position, prior, time_s)
            inputs.insert(0, (held, prior.volume_ul))
            parents.insert(0, held)
            op = "merge"
        made = log.new_node(parents)
        log.record(op, instrument=instrument, time_s=time_s, inputs=inputs,
                   outputs=[(made, (holder.id, position), holder.well(position).volume_ul)], params=params,
                   set_volume_ul=set_volume_ul, loss_ul=spilled_ul)
        _lineage_tag(source_holder, source_position, sample)
        _lineage_tag(holder, position, made)
        return made

    def totals(self):
        """Every component over labware, device lines, waste and the concentrator's trap (conservation checks)."""
        out = {}

        def add(well):
            for name, amount in sample_state.amounts(well).items():
                out[name] = out.get(name, 0.0) + amount
        for labware in self.labware.values():
            for well in labware.wells.values():
                add(well)
        for device in self.devices.values():
            if isinstance(device, ReagentDispenser):
                add(device.line)
        for name, amount in self.waste.items():
            out[name] = out.get(name, 0.0) + amount
        for name, amount in self.clock.ledger["removed"].items():
            out[name] = out.get(name, 0.0) + amount
        out[SOLVENT["water"]] = out.get(SOLVENT["water"], 0.0) - self.clock.ledger["absorbed_water_ul"]
        return out

    # -- time
    def advance_to(self, time_s):
        """Advance the clock and every device to ``time_s``; job ends and in-job condition changes are events."""
        if type(time_s) not in (int, float) or not isfinite(time_s) or time_s < self.time_s:
            raise ValueError("The cell clock must advance monotonically")
        while True:
            events = []
            for device in self.devices.values():
                end = device.finish_time()
                if end is not None and end <= time_s:
                    events.append((end, 1, device.id))
                events += [(t, 0, device.id) for t in device.event_times() if self.time_s < t <= time_s]
            if not events:
                break
            when, kind, device_id = min(events)
            # The clock closes the piece before the event with the conditions that held until it.
            self.clock.advance_to(when)
            self.time_s = float(when)
            for event_s, event_kind, event_device in events:
                if event_s == when and event_kind == 0:
                    device = self.devices[event_device]
                    if isinstance(device, PowderDosingStation):
                        device.start_dose_cycle()
            if kind == 1:
                self.devices[device_id].finish(when)
        self.clock.advance_to(time_s)
        self.time_s = float(time_s)

    # -- protocol layer
    def start(self, step):
        """Start one validated step on its device; returns the job id (synchronous steps finish at once)."""
        device, verb, step = validate_step(self, step)
        action = step["action"]
        if action == "load_labware":
            labware = self.labware.get(step["labware_id"])
            if labware is None:
                raise ValidationError("labware_id", f"unknown labware {step['labware_id']!r}", f"use one of {', '.join(self.labware)}")
            if self.location[labware.id] is not None:
                raise StationError("PortOccupied", f"{labware.id} is at {self.location[labware.id]}", "unload it first")
            device.check_load(step["port"], labware)
            device.held[step["port"]] = labware.id
            self.location[labware.id] = (device.id, step["port"])
            if isinstance(device, PowderDosingStation) and step["port"] == "dosing_head":
                device.load_head(labware)
            if hasattr(device, "on_labware_changed"):
                device.on_labware_changed()
            return self._synchronous(device, verb, step, {"labware_id": labware.id, "port": step["port"], "loaded": dict(device.held)})
        if action == "unload_labware":
            if step["port"] not in device.ports:
                raise ValidationError("port", f"{device.id} has no position {step['port']!r}", f"use one of {', '.join(device.ports)}")
            device.check_unload(step["port"])
            labware_id = device.held[step["port"]]
            self.clock.advance_to(self.time_s)
            device.held[step["port"]] = None
            self.location[labware_id] = None
            if hasattr(device, "on_labware_changed"):
                device.on_labware_changed()
            return self._synchronous(device, verb, step, {"labware_id": labware_id, "port": step["port"], "loaded": dict(device.held)})
        if action == "recover":
            device.recover()
            return self._synchronous(device, verb, step, {"state": device.state})
        if action == "zero_balance":
            return self._synchronous(device, verb, step, device.zero_balance())
        if action == "echo_home_transducer":
            return self._synchronous(device, verb, step, device.home_transducer())
        if action == "multidrop_empty_cassette":
            return self._synchronous(device, verb, step, device.empty_cassette())
        if action == "intellixcap_verify_cap_presence":
            return self._synchronous(device, verb, step, device.verify_cap_presence())
        if action in ("open_draft_shield", "close_draft_shield"):
            device.set_access(action == "open_draft_shield")
            return self._synchronous(device, verb, step, {"state": device.state})
        if action == "mivac_lid":
            device.set_access(step["open"])
            return self._synchronous(device, verb, step, {"lid_open": device.access_open})
        handler = {"echo_survey": "survey", "echo_transfer": "transfer", "echo_degas_coupling_fluid": "degas_coupling_fluid",
                   "multidrop_prime": "prime", "multidrop_dispense": "dispense", "multidrop_flush_cassette": "flush_cassette",
                   "quantos_dose": "dose", "intellixcap_cycle": "cycle", "intellixcap_calibrate_torque": "calibrate_torque",
                   "mivac_run": "run", "mivac_precool_cold_trap": "precool_cold_trap", "mivac_vent_chamber": "vent_chamber"}[action]
        parameters = {key: value for key, value in step.items() if key not in ("device", "action")}
        return getattr(device, handler)(parameters)

    def _synchronous(self, device, verb, step, result):
        number = len(device._jobs) + 1
        job_id = f"{device.id}/{verb}-{number}"
        device._jobs[job_id] = {"job_id": job_id, "device": device.id, "command": verb, "status": "completed",
                                "parameters": {k: v for k, v in step.items() if k not in ("device", "action")},
                                "started_s": self.time_s, "expected_finish_s": self.time_s, "finished_s": self.time_s,
                                "elapsed_s": 0.0, "result": deepcopy(result)}
        device._truth[job_id] = {}
        return job_id

    def run_protocol(self, steps):
        """Protocol layer: run each step to its end; returns the job records."""
        records = []
        for step in steps:
            job_id = self.start(step)
            device = self.devices[step["device"]]
            end = device.finish_time()
            if end is not None and device._active == job_id:
                self.advance_to(end)
            records.append(deepcopy(device.job(job_id)))
        return records

    def cancel(self, device_id):
        device = self.devices[device_id]
        cancellable_ops = getattr(device, "official_cancellable_commands", ()) if getattr(device, "official_ops", False) else ()
        if not device.cancellable and not cancellable_ops:
            raise StationError("CancelNotSupported", f"{device_id} cannot stop a job early", "wait until the job ends")
        if device._active is None:
            raise StationError("NoActiveJob", f"{device_id} has no running job", "nothing to cancel")
        if not device.cancellable and device._jobs[device._active]["command"] not in cancellable_ops:
            raise StationError("CancelNotSupported", f"{device_id} cannot stop {device._jobs[device._active]['command']} early",
                               "wait until the job ends")
        self.clock.advance_to(self.time_s)
        device.finish(self.time_s, status="cancelled")


# ---------------------------------------------------------------- the instrument layer

class StationLayer:
    """Instrument commands of a CompoundManagementCell. call() raises SilaError subclasses."""

    def __init__(self, cell):
        self.cell = cell
        self.settings = {device_id: {} for device_id in cell.devices}
        self.ledger = []

    def describe(self):
        errors = dict(STATION_ERRORS)
        if any(d.key == "acoustic_dispenser" and getattr(d, "official_ops", False) for d in self.cell.devices.values()):
            errors |= OFFICIAL_STATION_ERRORS
        return {"time_s": self.cell.time_s,
                "devices": {device_id: {"asset": device.key,
                                        "manual": manual(device.key, official_ops=getattr(device, "official_ops", False))}
                            for device_id, device in self.cell.devices.items()},
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors, "UndefinedExecutionError": UNDEFINED_ERROR,
                           "FrameworkError": dict(FRAMEWORK_ERRORS)}}

    def call(self, device, command, arguments=None):
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.cell.time_s, "device": device, "command": command,
                 "arguments": deepcopy(arguments)}
        self.ledger.append(entry)
        try:
            result = self._call(device, command, arguments)
        except SilaError as error:
            entry["outcome"] = error.kind
            raise
        except Exception as error:
            entry.update(outcome="UndefinedExecutionError", exception=type(error).__name__)
            raise UndefinedExecutionError(f"{UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        return result

    def _call(self, device_id, command, arguments):
        device = self.cell.devices.get(device_id) if isinstance(device_id, str) else None
        if device is None:
            raise ValidationError("device", f"unknown device {device_id!r}", f"use one of {', '.join(self.cell.devices)}")
        if not isinstance(arguments, dict):
            raise ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        if command in GENERIC:
            return getattr(self, command)(device, arguments)
        active_commands = device_commands(device)
        if command not in active_commands:
            raise ValidationError("command", f"{device_id} has no command {command!r}",
                                  f"use one of {', '.join([*GENERIC, *active_commands])}")
        spec = active_commands[command]
        unknown = sorted(set(arguments) - set(spec.arguments))
        if unknown:
            raise ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", f"use only {', '.join(spec.arguments) or 'no arguments'}")
        step = {"device": device_id, "action": spec.action, **deepcopy(arguments)}
        if spec.action == "mivac_lid":
            step["open"] = command == "open_lid"
        for name in spec.settings:
            if name in self.settings[device_id]:
                step[name] = deepcopy(self.settings[device_id][name])
        job_id = self.cell.start(step)
        job = device.job(job_id)
        return {"device": device_id, "command": command, "time_s": self.cell.time_s, "job_id": job_id, "status": job["status"],
                **({"expected_finish_s": job["expected_finish_s"]} if job["status"] == "running" else {"result": deepcopy(job.get("result"))})}

    def _args(self, specs, arguments):
        unknown = sorted(set(arguments) - set(specs))
        if unknown:
            raise ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", f"use only {', '.join(specs) or 'no arguments'}")
        return {name: _check(name, spec, arguments[name]) for name, spec in specs.items() if name in arguments}

    def set_parameters(self, device, arguments):
        specs = SETTINGS[device.key]
        if not arguments:
            raise ValidationError("arguments", "set_parameters needs at least one setting", f"set one of {', '.join(specs)}")
        if device.state == "running":
            raise StationError("DeviceBusy", f"{device.id} is running {device._active}", "wait for the job or cancel it")
        values = self._args(specs, arguments)
        self.settings[device.id].update(deepcopy(values))
        return {"device": device.id, "command": "set_parameters", "time_s": self.cell.time_s,
                "settings": deepcopy(self.settings[device.id])}

    def get_status(self, device, arguments):
        self._args({}, arguments)
        return {"device": device.id, "command": "get_status", "time_s": self.cell.time_s, "public_state": device.inspect(),
                "settings": deepcopy(self.settings[device.id]), "jobs": list(device._jobs)}

    def get_results(self, device, arguments):
        args = self._args({"job_id": arg("string", "job")}, arguments)
        if "job_id" not in args:
            raise ValidationError("job_id", "missing argument 'job_id'", "add job_id")
        job = device._jobs.get(args["job_id"])
        if job is None:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {args['job_id']!r} on {device.id}", "use a job_id from a start command")
        if job["status"] == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job['job_id']} is still running",
                                 f"call wait on {device.id} (expected_finish_s {job['expected_finish_s']})")
        if job["status"] == "failed":
            raise StationError("JobFailed", f"{job['job_id']} ended with {job.get('error')}", "recover the device", job=deepcopy(job))
        return {"device": device.id, "command": "get_results", "job_id": job["job_id"], "status": job["status"], "job": deepcopy(job)}

    def wait(self, device, arguments):
        args = self._args({"duration_s": arg("number", "time", unit="s", exclusive_minimum=0)}, arguments)
        before = self.cell.time_s
        if "duration_s" in args:
            self.cell.advance_to(before + args["duration_s"])
        else:
            end = device.finish_time()
            if end is None:
                raise StationError("NoActiveJob", f"{device.id} has no running job", "start a job first, or pass duration_s")
            self.cell.advance_to(end)
        return {"device": device.id, "command": "wait", "time_s": self.cell.time_s, "waited_s": self.cell.time_s - before,
                "active_job": device._active}

    def cancel(self, device, arguments):
        self._args({}, arguments)
        job_id = device._active
        self.cell.cancel(device.id)
        return {"device": device.id, "command": "cancel", "time_s": self.cell.time_s, "job_id": job_id,
                "status": device.job(job_id)["status"]}


# ---------------------------------------------------------------- manual

def _public_spec(spec):
    return {key: spec[key] for key in ("type", "unit", "minimum", "maximum", "exclusive_minimum", "enum", "default",
                                       "required", "description", "items") if key in spec}


def manual(asset, *, official_ops=False):
    """Agent-visible manual of one asset: purpose, principle, operation, every command, argument, setting and result field."""
    info = INFO[asset]
    commands = {verb: {"kind": "generic", "description": text} for verb, text in GENERIC.items()}
    commands["get_results"]["arguments"] = {"job_id": {"type": "string", "required": True, "description": "job_id from a start command"}}
    commands["wait"]["arguments"] = {"duration_s": {"type": "number", "unit": "s", "required": False, "exclusive_minimum": 0,
                                                    "description": "time to let pass; without it, until this device's job ends"}}
    commands["get_status"]["returns"] = {"public_state": "device state, loaded labware and lid or shield state",
                                         "settings": "settings set so far", "jobs": "job ids of this device"}
    schema = COMMANDS[asset] | (OFFICIAL_COMMANDS.get(asset, {}) if official_ops else {})
    for verb, command in schema.items():
        commands[verb] = {"kind": "start", "description": command.description, "protocol_action": command.action,
                          "synchronous": command.synchronous,
                          "arguments": {name: _public_spec(spec) for name, spec in command.arguments.items()},
                          "uses_settings": list(command.settings), "returns": dict(command.results)}
    error_ids = set(STATION_ERRORS)
    if official_ops and asset == "acoustic_dispenser":
        error_ids |= set(OFFICIAL_STATION_ERRORS)
    return {"asset": asset, "label": DEVICE_TYPES[asset].label, "purpose": info["purpose"], "principle": info["principle"],
            "operation": list(info["operation"]), "preconditions": list(info["preconditions"]),
            "positions": {port: list(DEVICE_TYPES[asset].accepts.get(port, DEVICE_TYPES[asset].accepts.get("*", ())))
                          for port in DEVICE_TYPES[asset].ports},
            "settings": {name: _public_spec(spec) for name, spec in SETTINGS[asset].items()},
            "commands": commands, "job_record": dict(JOB_FIELDS),
            "errors": sorted(error_ids)}


def manual_text(asset):
    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Print the agent-visible manual of a compound management instrument.")
    parser.add_argument("--manual", choices=ASSETS, help="asset key (default: list the assets)")
    options = parser.parse_args(argv)
    if options.manual:
        print(manual_text(options.manual))
    else:
        for asset in ASSETS:
            print(f"{asset}: {DEVICE_TYPES[asset].label}")
