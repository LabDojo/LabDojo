"""Batch 3 biophysics workstation dispatch, instrument manuals, and CLI demo."""

import argparse
from copy import deepcopy
import json
from math import isfinite

from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.biophysics.constants import ASSETS, FORMATS, LIGAND, PROTEIN, REGENERATION, _p
from labdojo.simulator.biophysics.settings import (
    BiophysicsError, ERRORS, FrameworkError, GENERIC, HANDLERS, JOB_FIELDS, OFFICIAL_ERRORS, OFFICIAL_SETTINGS,
    OPERATION, PROTOCOL_ACTIONS, PROTOCOL_RESULT_FIELDS, PURPOSE, RESULT_FIELDS, SETTINGS, START, STATUS_FIELDS,
    UndefinedExecutionError, ValidationError, _arg, _check_object, check_setting, public_settings,
)
from labdojo.simulator.biophysics.runtime import Carrier, DeviceFault, StationClock
from labdojo.simulator.biophysics.instruments_spr import BiacoreT200
from labdojo.simulator.biophysics.instruments_calorimetry import DSC2500, PeaqITCAutomated
from labdojo.simulator.biophysics.instruments_optical import DynaProPR3, Maurice, Uncle

DEVICES = {cls.asset: cls for cls in (BiacoreT200, DSC2500, PeaqITCAutomated, DynaProPR3, Uncle, Maurice)}

# ================================================================ station

class Job:
    def __init__(self, device, verb, job_id):
        self.device, self.verb, self.job_id = device, verb, job_id


class BiophysicsStation:
    """The batch-3 instruments around one shared sample state and one integrated clock."""

    def __init__(self, *, seed=0, assets=ASSETS, ambient_c=None, faults=None, official_ops=False):
        self.time_s = 0.0
        self.ambient_c = _p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
        self.clock = StationClock(seed=seed)
        self.official_ops = official_ops
        faults = faults or {}
        self.devices = {}
        for asset in assets:
            enabled = (bool(official_ops.get(asset, False)) if isinstance(official_ops, dict)
                       else (asset in official_ops if isinstance(official_ops, (set, frozenset, tuple, list)) else bool(official_ops)))
            self.devices[asset] = DEVICES[asset](self, seed=seed, faults=faults.get(asset), official_ops=enabled)
        self.specs = {device: SETTINGS[device](self.ambient_c) | (OFFICIAL_SETTINGS[device](self.ambient_c)
                      if self.devices[device].official_ops and device in OFFICIAL_SETTINGS else {})
                      for device in self.devices}
        self.settings = {device: {} for device in self.devices}
        self.carriers = {}
        self.location = {}
        self.internal = {}
        self.jobs = {}
        self.ledger = []
        self._initial = {}

    # ---------------------------------------------------------- host side: prepared samples
    def add_carrier(self, carrier_id, fmt, wells=None):
        """Put a prepared carrier on the bench; wells maps well -> (volume µL, components). Its contents join the sample state."""
        if carrier_id in self.carriers:
            raise ValueError(f"carrier {carrier_id} exists already")
        if fmt not in FORMATS:
            raise ValueError(f"unknown format {fmt}")
        names, capacity = FORMATS[fmt][0], FORMATS[fmt][1]
        carrier = Carrier(carrier_id, fmt)
        for name, (volume, components) in (wells or {}).items():
            if name not in names or not 0 <= volume <= capacity:
                raise ValueError(f"{carrier_id}: well {name} with {volume} µL does not fit {fmt}")
            carrier.wells[name] = Well(float(volume), 0.0, components=sample_state.components(components or {}),
                                       temperature_c=self.ambient_c)
            for component, item in carrier.wells[name].components.items():
                self._initial[component] = self._initial.get(component, 0.0) + item.amount
        self.carriers[carrier_id] = carrier
        self.location[carrier_id] = (None, None)
        if names:
            self.clock.track(carrier, lambda c=carrier: self._conditions(c))
        return carrier

    def _conditions(self, carrier):
        if carrier.id in self.internal:
            return self.internal[carrier.id].conditions(None, carrier)
        device, position = self.location.get(carrier.id, (None, None))
        if device is None:
            return sample_clock.Conditions(temperature_c=self.ambient_c)
        return self.devices[device].conditions(position, carrier)

    def track_internal(self, carrier, device):
        self.internal[carrier.id] = device
        self.clock.track(carrier, lambda c=carrier: self._conditions(c))

    def untrack_internal(self, carrier):
        self.clock.untrack(carrier)
        self.internal.pop(carrier.id, None)

    def totals(self):
        """Evaluator-only conservation view: per component, amount in carriers, instrument cells and device ledgers."""
        carriers = {}
        for carrier in list(self.carriers.values()) + [d._cell for d in self.devices.values()
                                                         if isinstance(getattr(d, "_cell", None), Carrier)] + \
                [d._syringe for d in self.devices.values() if isinstance(getattr(d, "_syringe", None), Carrier)]:
            for well in carrier.wells.values():
                for name, item in well.components.items():
                    carriers[name] = carriers.get(name, 0.0) + item.amount
        devices = {}
        for device in self.devices.values():
            for name, value in device.ledger_amounts().items():
                devices[name] = devices.get(name, 0.0) + value
        return {"initial": dict(self._initial), "carriers": carriers, "devices": devices}

    def method(self, device):
        specs = self.specs[device]
        out = {name: deepcopy(spec["default"]) for name, spec in specs.items()}
        out.update(deepcopy(self.settings[device]))
        return out

    # ---------------------------------------------------------- clock
    def advance(self, target_s):
        """Move the station to target_s: the clock and every device event in time order (partition invariant)."""
        target_s = max(self.time_s, float(target_s))
        while True:
            pending = [t for t in (d.next_event() for d in self.devices.values()) if t is not None]
            nxt = min(pending) if pending else None
            t = target_s if nxt is None or nxt > target_s else max(nxt, self.time_s)
            self.clock.advance_to(t)
            self.time_s = t
            for device in self.devices.values():
                device.handle(t)
            pending = [x for x in (d.next_event() for d in self.devices.values()) if x is not None]
            if t >= target_s and not any(x <= target_s + 1e-9 for x in pending):
                break

    def _map_fault(self, fault):
        if fault.error_id in ERRORS:
            return BiophysicsError(fault.error_id, fault.message, fault.fix)
        if any(obj.official_ops for obj in self.devices.values()) and fault.error_id in OFFICIAL_ERRORS:
            return BiophysicsError(fault.error_id, fault.message, fault.fix, official=True)
        return BiophysicsError("CommandRejected", fault.message, fault.fix)

    # ---------------------------------------------------------- instrument layer
    def call(self, device, command, arguments=None):
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.time_s, "device": device, "command": command,
                 "arguments": deepcopy(arguments)}
        self.ledger.append(entry)
        try:
            result = self._call(device, command, arguments)
        except dc.SilaError as error:
            entry["outcome"] = error.kind
            raise
        except DeviceFault as fault:
            entry["outcome"] = "DefinedExecutionError"
            raise self._map_fault(fault) from None
        except Exception as error:
            entry["outcome"] = "UndefinedExecutionError"
            raise UndefinedExecutionError(f"{dc.UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        return result

    def commands(self, device):
        return list(GENERIC) + list(START[device]) + list(self.devices[device].official_commands())

    def _call(self, device, command, arguments):
        if not isinstance(device, str) or device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if not isinstance(arguments, dict):
            raise ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        if command not in self.commands(device):
            raise ValidationError("command", f"{device} has no command {command!r}", f"use one of {', '.join(self.commands(device))}")
        handler = {"set_parameters": self.set_parameters, "get_status": self.get_status, "get_results": self.get_results,
                   "wait": self.wait, "cancel": self.cancel, "recover": self.recover}.get(command)
        if handler:
            return handler(device, arguments)
        obj = self.devices[device]
        if command in obj.official_immediate_commands():
            result = obj.execute_official_immediate(command, arguments)
            return {"device": device, "command": command, "time_s": self.time_s, **result}
        return self.start(device, command, arguments)

    def _no_arguments(self, arguments, allowed=()):
        unknown = sorted(set(arguments) - set(allowed))
        if unknown:
            raise ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", f"use only {', '.join(allowed) or 'no arguments'}")

    def set_parameters(self, device, arguments):
        specs = self.specs[device]
        if not arguments:
            raise ValidationError("arguments", "set_parameters needs at least one setting", f"set one of {', '.join(specs)}")
        unknown = sorted(set(arguments) - set(specs))
        if unknown:
            raise ValidationError(unknown[0], f"{device} has no setting {unknown[0]!r}", f"use one of {', '.join(specs)}")
        if self.devices[device]._state == "running":
            raise BiophysicsError("DeviceBusy", f"{device} is running {self.devices[device]._active}",
                                  "wait for the job to end or cancel it, then change the method")
        values = {name: check_setting(name, specs[name], value) for name, value in arguments.items()}
        self.settings[device].update(deepcopy(values))
        self.devices[device].on_method_changed(self.method(device))
        return {"device": device, "command": "set_parameters", "time_s": self.time_s, "settings": deepcopy(self.settings[device]),
                "effects": {name: specs[name]["effect"] for name in values}}

    def get_status(self, device, arguments):
        self._no_arguments(arguments)
        obj = self.devices[device]
        status = {"device": device, "command": "get_status", "asset": device, "time_s": self.time_s, "state": obj._state,
                  "settings": deepcopy(self.settings[device]), "method": self.method(device),
                  "positions": {name: {"carrier_id": c.id, "format": c.format} for name, c in obj.positions.items() if c is not None},
                  "active_job": None, "jobs": [job_id for job_id, job in self.jobs.items() if job.device == device]}
        if isinstance(obj, BiacoreT200):
            extra = obj._extra_view()
            status["chip"] = extra["chip"]
            status["flow_cells"] = extra["flow_cells"]
        if isinstance(obj, Maurice) and obj.positions["cartridge"] is not None:
            status["cartridge_injections"] = obj.positions["cartridge"].injections
        view = obj.inspect()
        if "official_ops" in view:
            status["official_ops"] = view["official_ops"]
        if obj._active is not None:
            raw = obj._jobs[obj._active]
            status["active_job"] = {"job_id": raw["job_id"], "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"]}
        return status

    def get_results(self, device, arguments):
        self._no_arguments(arguments, ("job_id",))
        if "job_id" not in arguments:
            raise ValidationError("job_id", "missing argument 'job_id'", "add job_id")
        job = self.jobs.get(arguments["job_id"]) if isinstance(arguments["job_id"], str) else None
        if job is None or job.device != device:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {arguments['job_id']!r} on {device}",
                                 "use a job_id returned by a start command on this device (get_status lists them)")
        record = self.devices[device].job_result(job.job_id)
        if record["status"] == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job.job_id} is still running",
                                 f"call wait on {device} (expected_finish_s {record['expected_finish_s']})")
        if record["status"] == "failed":
            raise BiophysicsError("JobFailed", f"{job.job_id} ended with {record.get('error')}",
                                  "inspect the job record, then call recover", job=record)
        return {"device": device, "command": "get_results", "job_id": job.job_id, "status": record["status"], "job": record}

    def wait(self, device, arguments):
        self._no_arguments(arguments, ("duration_s",))
        before = self.time_s
        obj = self.devices[device]
        if "duration_s" in arguments:
            duration = arguments["duration_s"]
            if type(duration) not in (int, float) or not isfinite(duration) or duration <= 0:
                raise ValidationError("duration_s", "duration_s must be a positive number", "give seconds above 0")
            self.advance(self.time_s + duration)
        else:
            if obj._active is None:
                raise BiophysicsError("NoActiveJob", f"{device} has no running job", "start a job first, or pass duration_s")
            while obj._active is not None:
                self.advance(obj._jobs[obj._active]["expected_finish_s"])
        jobs = [job for job in self.jobs.values() if job.device == device]
        last = obj.job_result(jobs[-1].job_id) if jobs else None
        return {"device": device, "command": "wait", "time_s": self.time_s, "waited_s": round(self.time_s - before, 9),
                "job": ({"job_id": last["job_id"], "status": last["status"], "finished_s": last.get("finished_s"),
                         "expected_finish_s": last["expected_finish_s"]} if last else None)}

    def cancel(self, device, arguments):
        self._no_arguments(arguments)
        obj = self.devices[device]
        if obj._active is None:
            raise BiophysicsError("NoActiveJob", f"{device} has no running job", "nothing to cancel")
        record = obj.cancel()
        return {"device": device, "command": "cancel", "time_s": self.time_s, "job_id": record["job_id"], "status": record["status"]}

    def recover(self, device, arguments):
        self._no_arguments(arguments)
        self.devices[device].recover()
        return {"device": device, "command": "recover", "time_s": self.time_s, "state": self.devices[device]._state}

    def start(self, device, verb, arguments):
        obj = self.devices[device]
        if obj._state == "running":
            raise BiophysicsError("DeviceBusy", f"{device} is running {obj._active}", "wait for the job to end or cancel it")
        if obj._state == "faulted":
            raise BiophysicsError("DeviceFaulted", f"{device} is faulted", "call recover first")
        official_starts = obj.official_start_commands() if obj.official_ops else {}
        if verb in official_starts:
            _, arg_specs, handler_name = official_starts[verb]
            clean = _check_object("", arg_specs, arguments)
            method = self.method(device)
            job_id = getattr(obj, handler_name)(clean, method)
        else:
            clean = _check_object("", START[device][verb][1], arguments)
            method = self.method(device)
            job_id = getattr(obj, HANDLERS[device, verb])(clean, method)
        self.jobs[job_id] = Job(device, verb, job_id)
        raw = obj._jobs[job_id]
        return {"device": device, "command": verb, "time_s": self.time_s, "job_id": job_id, "status": raw["status"],
                "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"]}

    # ---------------------------------------------------------- protocol layer
    def dispatch(self, step):
        """One protocol step: place_carrier, remove_carrier, run_method (method, start, wait, results) or wait."""
        if not isinstance(step, dict) or step.get("action") not in PROTOCOL_ACTIONS:
            raise ValidationError("action", "unknown protocol action", f"use one of {', '.join(PROTOCOL_ACTIONS)}")
        action = step["action"]
        allowed = PROTOCOL_ACTIONS[action]["arguments"]
        unknown = sorted(set(step) - {"action"} - set(allowed))
        if unknown:
            raise ValidationError(unknown[0], f"unknown field {unknown[0]!r} for {action}", f"use only {', '.join(allowed)}")
        missing = [name for name, spec in allowed.items() if spec.get("required") and name not in step]
        if missing:
            raise ValidationError(missing[0], f"missing field {missing[0]!r}", f"add {missing[0]}")
        try:
            if action == "place_carrier":
                return self._place(step)
            if action == "remove_carrier":
                return self._remove(step)
            if action == "wait":
                duration = step["duration_s"]
                if type(duration) not in (int, float) or not isfinite(duration) or duration <= 0:
                    raise ValidationError("duration_s", "duration_s must be a positive number", "give seconds above 0")
                self.advance(self.time_s + duration)
                return {"action": "wait", "time_s": self.time_s}
        except DeviceFault as fault:
            raise self._map_fault(fault) from None
        device = step["device"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        obj = self.devices[device]
        allowed_starts = set(START[device]) | (set(obj.official_start_commands()) if obj.official_ops else set())
        if step["command"] not in allowed_starts:
            raise ValidationError("command", f"{device} has no start command {step['command']!r}", f"use one of {', '.join(sorted(allowed_starts))}")
        if step.get("settings"):
            self.call(device, "set_parameters", step["settings"])
        started = self.call(device, step["command"], step.get("arguments", {}))
        self.call(device, "wait", {})
        record = self.devices[device].job_result(started["job_id"])
        return {"action": "run_method", "device": device, "time_s": self.time_s, "job_id": started["job_id"],
                "status": record["status"], "job": record}

    def _place(self, step):
        carrier_id, device, position = step["carrier_id"], step["device"], step["position"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        carrier = self.carriers.get(carrier_id)
        if carrier is None or self.location[carrier_id][0] is not None:
            raise BiophysicsError("CarrierMissing", f"carrier {carrier_id!r} is not on the bench", "name a carrier from the bench list")
        self.devices[device].place(position, carrier)
        self.location[carrier_id] = (device, position)
        return {"action": "place_carrier", "time_s": self.time_s, "carrier_id": carrier_id, "device": device, "position": position}

    def _remove(self, step):
        device, position = step["device"], step["position"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        carrier = self.devices[device].remove(position)
        self.location[carrier.id] = (None, None)
        return {"action": "remove_carrier", "time_s": self.time_s, "carrier_id": carrier.id, "device": device, "position": position}

    def bench_view(self):
        return {cid: carrier.view() for cid, carrier in sorted(self.carriers.items()) if self.location[cid][0] is None}

    # ---------------------------------------------------------- description and manual
    def describe(self):
        devices = {}
        any_official = any(obj.official_ops for obj in self.devices.values())
        for device, obj in self.devices.items():
            cmds = command_specs(device) | (obj.official_command_specs() if obj.official_ops else {})
            devices[device] = {"asset": device, "commands": cmds, "settings": public_settings(self.specs[device]),
                               "positions": {name: list(formats) for name, formats in obj.positions_spec.items()}}
        errors = dict(ERRORS) | (dict(OFFICIAL_ERRORS) if any_official else {})
        return {"time_s": self.time_s, "devices": devices, "protocol_actions": deepcopy(PROTOCOL_ACTIONS),
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors, "UndefinedExecutionError": dc.UNDEFINED_ERROR,
                           "FrameworkError": dict(dc.FRAMEWORK_ERRORS)}}

    def manual(self, device):
        return manual(device, self.ambient_c, official_ops=self.devices[device].official_ops)

    def truth(self):
        """Evaluator view: device truth, conservation totals and the true state of every carrier."""
        return {"devices": {d: obj.truth() for d, obj in self.devices.items()}, "totals": self.totals(),
                "carriers": {cid: {well: {name: {"amount": item.amount, **item.properties} for name, item in w.components.items()}
                                   for well, w in c.wells.items()} for cid, c in self.carriers.items()}}


def command_specs(device):
    commands = {name: {"kind": name, "description": text, "uses_command": False} for name, text in GENERIC.items()}
    commands["get_results"]["arguments"] = {"job_id": _arg("string", "job_id from the start command")}
    commands["wait"]["arguments"] = {"duration_s": _arg("number", "time to let pass; without it, until this instrument's job ends",
                                                        required=False, unit="s")}
    for verb, (description, arguments) in START[device].items():
        commands[verb] = {"kind": "start", "description": description, "uses_command": True, "arguments": deepcopy(arguments)}
    return commands


def manual(device, ambient_c=None, *, official_ops=False):
    """Agent-visible manual of one instrument, generated from the command, setting and result schemas."""
    ambient_c = _p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
    purpose, principle = PURPOSE[device]
    cmds = command_specs(device) | (DEVICES[device](None, official_ops=True).official_command_specs() if official_ops else {})
    setting_specs = SETTINGS[device](ambient_c) | (OFFICIAL_SETTINGS[device](ambient_c)
                                                    if official_ops and device in OFFICIAL_SETTINGS else {})
    errors = dict(ERRORS) | (dict(OFFICIAL_ERRORS) if official_ops else {})
    return {"asset": device, "purpose": purpose, "principle": principle, "operation": list(OPERATION[device]),
            "positions": {name: list(formats) for name, formats in DEVICES[device].positions_spec.items()},
            "protocol_actions": deepcopy(PROTOCOL_ACTIONS), "commands": cmds,
            "settings": public_settings(setting_specs),
            "returns": {"job": dict(JOB_FIELDS), "results": dict(RESULT_FIELDS[device]), "get_status": dict(STATUS_FIELDS),
                        "protocol": dict(PROTOCOL_RESULT_FIELDS)},
            "errors": errors}


def _describe_arg(name, spec, indent="  "):
    unit = f" [{spec['unit']}]" if spec.get("unit") else ""
    span = f" {spec['minimum']} to {spec['maximum']}" if "minimum" in spec and "maximum" in spec else ""
    lines = [f"{indent}- {name} ({spec['type']}{', required' if spec.get('required') else ''}){unit}{span}: {spec['description']}"]
    if isinstance(spec.get("items"), dict):
        for item, item_spec in spec["items"].items():
            lines += _describe_arg(item, item_spec, indent + "  ")
    return lines


def manual_text(device, ambient_c=None):
    """The manual as plain text (the panel and the agent resource)."""
    data = manual(device, ambient_c)
    lines = [f"# {device}", "", "## Purpose", data["purpose"], "", "## Principle", data["principle"], "", "## Operation"]
    lines += [f"- {line}" for line in data["operation"]]
    lines += ["", "## Positions"]
    lines += [f"- {name}: {', '.join(formats)}" for name, formats in data["positions"].items()]
    lines += ["", "## Commands"]
    for name, spec in data["commands"].items():
        args = spec.get("arguments", {})
        lines.append(f"- {name}({', '.join(args)}): {spec['description']}")
        for arg, arg_spec in args.items():
            lines += _describe_arg(arg, arg_spec)
    lines += ["", "## Settings (set_parameters)"]
    for name, spec in data["settings"].items():
        if "enum" in spec:
            span = f"one of {', '.join(json.dumps(v, ensure_ascii=False) for v in spec['enum'])}"
        elif "minimum" in spec:
            span = f"{spec['minimum']} to {spec['maximum']}"
        else:
            span = (f"segment temperature {spec['temperature'][0]} to {spec['temperature'][1]} °C, time {spec['time'][0]} to "
                    f"{spec['time'][1]} min, rate {spec['rate'][0]} to {spec['rate'][1]} °C/min, at most {spec['max_segments']} segments")
        lines.append(f"- {name} [{spec['unit']}] {span}; default {json.dumps(spec['default'], ensure_ascii=False)}; "
                     f"{spec['effect']}. {spec['description']}")
    lines += ["", "## Returned fields"]
    for group, fields in data["returns"].items():
        lines.append(f"### {group}")
        lines += [f"- {name}: {text}" for name, text in fields.items()]
    lines += ["", "## Errors (SiLA 2 DefinedExecutionError identifiers)"]
    lines += [f"- {name}: {text}" for name, text in data["errors"].items()]
    return "\n".join(lines) + "\n"

# ================================================================ demo

def protein_a(amount_ng, **properties):
    return sample_state.state(PROTEIN, amount_ng, **properties)


def ligand_x(amount_nmol, **properties):
    return sample_state.state(LIGAND, amount_nmol, **properties)


def demo_station(seed=0):
    """A loaded station: one protein A lot (with some aggregate) and ligand X, placed on every instrument."""
    station = BiophysicsStation(seed=seed)
    lot = {"aggregated_fraction": 0.06, "intact_fraction": 0.97, "tm_c": 61.4, "binding_activity": 0.9}
    station.add_carrier("spr-plate", "microplate_96", {
        "A1": (300.0, {PROTEIN: protein_a(300.0 * 20.0, **lot)}),
        **{f"B{i}": (300.0, {LIGAND: ligand_x(300.0 * c * 1e-3)}) for i, c in enumerate((0.0, 1.0, 3.0, 10.0, 30.0), 1) if c} ,
        "B1": (300.0, {}), "H12": (300.0, {REGENERATION: 300.0})})
    station.add_carrier("pan-1", "tzero_hermetic_pan", {"A1": (20.0, {PROTEIN: protein_a(20.0 * 20000.0, **lot)})})
    station.add_carrier("pan-ref", "tzero_hermetic_pan", {"A1": (20.0, {})})
    station.add_carrier("itc-plate", "deepwell_96", {"A1": (400.0, {PROTEIN: protein_a(400.0 * 1000.0, **lot)}),
                                                     "A2": (120.0, {LIGAND: ligand_x(120.0 * 0.2)})})
    station.add_carrier("dls-plate", "microplate_384", {"A1": (30.0, {PROTEIN: protein_a(30.0 * 1000.0, **lot)}),
                                                         "A2": (10.0, {PROTEIN: protein_a(10.0 * 1000.0, **lot)})})
    station.add_carrier("uni-1", "uncle_uni", {"A1": (9.0, {PROTEIN: protein_a(9.0 * 1000.0, **lot)})})
    station.add_carrier("maurice-plate", "microplate_96", {"A1": (100.0, {PROTEIN: protein_a(100.0 * 500.0, **lot)})})
    station.add_carrier("cief-cartridge", "maurice_cief_cartridge")
    for carrier, device, position in (("spr-plate", "cytiva_biacoret200", "rack"), ("pan-1", "ta_dsc2500", "1"),
                                      ("pan-ref", "ta_dsc2500", "54"), ("itc-plate", "malvern_peaqitc_automated", "plate1"),
                                      ("dls-plate", "wyatt_dynapro_pr3", "plate"), ("uni-1", "unchained_uncle", "uni1"),
                                      ("maurice-plate", "proteinsimple_maurice", "plate"),
                                      ("cief-cartridge", "proteinsimple_maurice", "cartridge")):
        station.dispatch({"action": "place_carrier", "carrier_id": carrier, "device": device, "position": position})
    return station


DEMO_RUNS = (
    ("cytiva_biacoret200", "immobilize", {}, {"position": "A1", "aim_for_immobilized_level": 3000.0}),
    ("cytiva_biacoret200", "run_kinetics", {"contact_time": 60.0, "dissociation_time": 120.0},
     {"cycles": [{"position": "B1", "concentration": 0.0}, {"position": "B2", "concentration": 1e-6},
                 {"position": "B3", "concentration": 3e-6}, {"position": "B4", "concentration": 1e-5}],
      "regeneration_position": "H12"}),
    ("ta_dsc2500", "run_sequence", {"segments": [{"type": "Equilibrate", "temperature": 30.0},
                                                 {"type": "Ramp", "rate": 5.0, "temperature": 85.0}], "sampling_interval": 2.0},
     {"rows": [{"position": "1", "reference_position": "54", "sample_mass": 20.0}]}),
    ("malvern_peaqitc_automated", "run_experiments", {"number_of_injections": 13, "injection_volume": 3.0, "injection_spacing": 120.0},
     {"rows": [{"cell_position": "plate1:A1", "syringe_position": "plate1:A2", "cell_concentration": 20.0,
                "syringe_concentration": 200.0}]}),
    ("wyatt_dynapro_pr3", "read_plate", {}, {"wells": ["A1", "A2"]}),
    ("unchained_uncle", "run_experiment", {"start_temperature": 40.0, "end_temperature": 80.0, "ramp_rate": 2.0},
     {"samples": ["uni1:A1"]}),
    ("proteinsimple_maurice", "run_batch", {}, {"rows": [{"well": "A1"}]}),
)


def main(argv=None, *, description=None):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manual", choices=ASSETS, help="print one instrument manual and exit")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    if args.manual:
        print(manual_text(args.manual), end="")
        return 0
    station = demo_station(args.seed)
    summary = {}
    for device, command, settings, arguments in DEMO_RUNS:
        result = station.dispatch({"action": "run_method", "device": device, "command": command, "settings": settings,
                                   "arguments": arguments})
        job = result["job"]
        brief = {"status": result["status"], "time_s": result["time_s"]}
        if device == "cytiva_biacoret200":
            brief |= ({"immobilized_level_ru": job["immobilized_level_ru"]} if command == "immobilize"
                      else {k: job["kinetics"][k] for k in ("ka", "kd", "KD", "Rmax")})
        elif device == "ta_dsc2500":
            brief |= {k: job["runs"][0]["transitions"][0][k] for k in ("peak_temperature_c", "area_mj")}
        elif device == "malvern_peaqitc_automated":
            brief |= {k: job["experiments"][0]["fit"][k] for k in ("N", "KD_m", "dH_kcal_mol")}
        elif device == "wyatt_dynapro_pr3":
            brief |= {"radius_nm": [w["radius_nm"] for w in job["wells"]], "flags": [w["flags"] for w in job["wells"]]}
        elif device == "unchained_uncle":
            brief |= {k: job["samples"][0][k] for k in ("tm_c", "tagg_266_c")}
        else:
            brief |= job["injections"][0]["absorbance_280"]["summary"]
        summary[f"{device}.{command}"] = brief
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
