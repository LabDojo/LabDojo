"""Analytical QC station: the six batch-1 instruments behind a protocol layer and an instrument layer.

The station owns the shared sample state: every vial (absorbance_reader.Well with sample_state components) lives
on the bench or in one tray position of one instrument. Instruments are analytical_devices.py classes.

Protocol layer (``dispatch``): place_vial, remove_vial, run_sequence (set the method, run the sequence to its end
and return the job record) and wait.

Instrument layer (``call``): the generic verbs set_parameters, get_status, get_results, wait, cancel and recover,
and one start command per instrument (run_sequence; run_blank on the GC, whose sample runs come from the headspace
sampler). A start command returns a job_id at once; the job runs on the station clock, which only wait advances.
A protocol run_sequence and the same instrument-layer commands give identical records
(tests/validate_analytical_devices.py).

Settings are the method parameters of the vendor software (ChemStation and OpenLab for the Agilent LC, GC and
headspace, Xcalibur method editor for the Orbitrap and Vanquish, 32 Karat for the PA 800 Plus) with their units,
settable ranges and defaults; each carries its effect (modelled, or recorded only with the reason), evidence level
and source. ``SETTING_EVIDENCE`` hands the literal values to tools/parameter_registry.py.

Errors follow SiLA 2 with the classes of device_commands.py: ValidationError (argument outside its range, names
the parameter and a fix), DefinedExecutionError with the identifiers of ``ERRORS``, FrameworkError for job handles
and UndefinedExecutionError for anything unexpected. ``mcp_error`` maps them to MCP tool errors.

``manual(asset)`` is the agent-visible instrument manual, generated from the same schemas: purpose and principle,
operation and preconditions, every command and argument, every setting with unit, range and default, every
returned field. It holds no hidden parameter or instance value.

No benchmark task uses this station yet (expansion plan, batch 1): nothing here is part of an existing task's
workcell, prompt or tool list.

    python3 -B -m labdojo.simulator.analytical_station            demo sequence on every instrument
    python3 -B -m labdojo.simulator.analytical_station --manual agilent_hplc1260
"""

import argparse
from copy import deepcopy
import json
from math import isfinite
import tomllib

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.analytical_station_specs import (
    ASSETS, AnalyticalError, CATALOG, CATALOG_FILE, CE_DEFAULT_PROGRAM, COMMON_RECORD, ERRORS, GC_RECORD,
    GENERIC, JOB_FIELDS, LC_ROW, MAX_ROWS, OPERATION, PEAK_FIELDS, PROTOCOL_ACTIONS, PROTOCOL_RESULT_FIELDS,
    PURPOSE, RESULT_FIELDS, ROW, S, SETTINGS, SIGNAL, START, STATUS_FIELDS, _CDS, _HS_OP_SRC, _LCHELP_STOP,
    _RECORDED_MS, _ORBI_INJECTION_SETUP, _ORBI_SPRAY_SETUP, _p_value, _range, _source, _src, ce_settings, gc_settings,
    hplc_settings, hs_settings, lc_settings, lcms_settings, sec_settings,
)
from labdojo.paths import ROOT

ValidationError, FrameworkError, UndefinedExecutionError = dc.ValidationError, dc.FrameworkError, dc.UndefinedExecutionError
mcp_error = dc.mcp_error


# ---------------------------------------------------------------- validation helpers

def _check_number(name, spec, value):
    kind = spec["type"]
    if kind == "number":
        ok = type(value) in (int, float) and isfinite(value)
    else:
        ok = type(value) is int
    if not ok:
        raise ValidationError(name, f"{name} must be a finite {kind}", _range_fix(spec))
    if "enum" in spec:
        if not any(abs(value - choice) < 1e-9 for choice in spec["enum"]):
            raise ValidationError(name, f"{name}={value!r} is not a setting of this instrument",
                                  f"use one of {', '.join(json.dumps(c) for c in spec['enum'])}")
        return next(choice for choice in spec["enum"] if abs(value - choice) < 1e-9)
    low, high = spec.get("minimum"), spec.get("maximum")
    if (low is not None and value < low - 1e-12) or (high is not None and value > high + 1e-12):
        raise ValidationError(name, f"{name}={value!r} is outside the allowed range", _range_fix(spec))
    step = spec.get("step")
    if step and abs(round(value / step) * step - value) > 1e-9 * max(1.0, abs(value)):
        raise ValidationError(name, f"{name}={value!r} is not a multiple of {step}", f"round {name} to {step} {spec['unit']}")
    return value


def _range_fix(spec):
    unit = "" if spec["unit"] in ("-", "1") else f" {spec['unit']}"
    if "enum" in spec:
        return f"use one of {', '.join(json.dumps(c) for c in spec['enum'])}"
    return f"use a value from {spec.get('minimum')} to {spec.get('maximum')}{unit}"


def _number(name, value, low, high, unit):
    return _check_number(name, {"type": "number", "unit": unit, "minimum": low, "maximum": high}, value)


def _object(name, value, keys, required):
    if not isinstance(value, dict) or set(value) - set(keys) or not set(required) <= set(value):
        raise ValidationError(name, f"{name} must be an object with {', '.join(required)}"
                              + (f" (optional {', '.join(sorted(set(keys) - set(required)))})" if set(keys) - set(required) else ""),
                              f"give {{{', '.join(f'{k!r}: ...' for k in required)}}}")
    return value


def check_setting(name, spec, value, positions=()):
    kind = spec["type"]
    if kind in ("number", "integer"):
        return _check_number(name, spec, value)
    if kind in ("string", "boolean"):
        if (kind == "string" and not isinstance(value, str)) or (kind == "boolean" and type(value) is not bool):
            raise ValidationError(name, f"{name} must be a {kind}", _range_fix(spec))
        if value not in spec["enum"]:
            raise ValidationError(name, f"{name}={value!r} is not available", _range_fix(spec))
        return value
    if kind == "timetable":
        if not isinstance(value, list) or len(value) > spec["max_rows"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_rows']} rows", 'give [{"time": 5, "solvent_b": 95}]')
        out, last = [], 0.0
        for index, row in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, row, ("time", "solvent_b"), ("time", "solvent_b"))
            time = _number(f"{where}.time", row["time"], 0.0, spec["time_maximum"], "min")
            if time <= last and index:
                raise ValidationError(f"{where}.time", f"{where}.time must be later than the previous row", "list rows by increasing time")
            last = time
            out.append({"time": time, "solvent_b": _check_number(f"{where}.solvent_b", {"type": "number", "unit": "%", "minimum": 0.0,
                                                                                       "maximum": 100.0, "step": 0.1}, row["solvent_b"])})
        return out
    if kind == "mz_list":
        if not isinstance(value, list) or len(value) > spec["max_items"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_items']} m/z values", "give [311.149]")
        return [_number(f"{name}[{i}]", v, 40.0, 3000.0, "m/z") for i, v in enumerate(value)]
    if kind == "calibration":
        if not isinstance(value, list) or len(value) > 30:
            raise ValidationError(name, f"{name} must be a list of at most 30 points", f'give [{{"{spec["x_key"]}": 7.6, "molar_mass": 150}}]')
        out = []
        for index, point in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, point, (spec["x_key"], "molar_mass"), (spec["x_key"], "molar_mass"))
            out.append({spec["x_key"]: _number(f"{where}.{spec['x_key']}", point[spec["x_key"]], 1e-6, 1e5, spec["x_unit"]),
                        "molar_mass": _number(f"{where}.molar_mass", point["molar_mass"], 1e-3, 1e5, "kDa")})
        if len(out) in (1, 2):
            raise ValidationError(name, f"{name} needs three or more points (or none)", "add points or pass []")
        xs = [p[spec["x_key"]] for p in out]
        if len(set(xs)) != len(xs):
            raise ValidationError(name, f"{name} lists one {spec['x_key']} twice", "use distinct points")
        if out:
            ordered = sorted(out, key=lambda p: p[spec["x_key"]])
            if any(b["molar_mass"] >= a["molar_mass"] for a, b in zip(ordered, ordered[1:])):
                raise ValidationError(name, f"molar mass must fall as {spec['x_key']} grows", "check the standards' assignments")
        return out
    if kind == "oven_ramps":
        if not isinstance(value, list) or len(value) > spec["max_rows"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_rows']} ramps",
                                  'give [{"rate": 10, "value": 240, "hold": 5}]')
        out = []
        for index, ramp in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, ramp, ("rate", "value", "hold"), ("rate", "value", "hold"))
            out.append({"rate": _number(f"{where}.rate", ramp["rate"], *spec["rate"], "°C/min"),
                        "value": _number(f"{where}.value", ramp["value"], *spec["value"], "°C"),
                        "hold": _number(f"{where}.hold", ramp["hold"], *spec["hold"], "min")})
        return out
    if kind == "time_program":
        return _check_program(name, spec, value, positions)
    raise AssertionError(kind)


def _check_program(name, spec, value, positions):
    if not isinstance(value, list) or not 1 <= len(value) <= spec["max_rows"]:
        raise ValidationError(name, f"{name} must be a list of 1 to {spec['max_rows']} steps", "see the manual for the step format")
    out, injects, separates = [], 0, 0

    def position(where, text, trays):
        if not isinstance(text, str) or text not in positions or text.split(":")[0] not in trays:
            raise ValidationError(where, f"{where}={text!r} is not a {' or '.join(trays)} position", f"use e.g. {trays[0]}:A1")
        return text

    for index, step in enumerate(value):
        where = f"{name}[{index}]"
        if not isinstance(step, dict) or step.get("type") not in ("rinse", "inject", "separate", "wait"):
            raise ValidationError(f"{where}.type", f"{where} must have type rinse, inject, separate or wait", 'give {"type": "rinse", ...}')
        kind = step["type"]
        if kind == "rinse":
            _object(where, step, ("type", "pressure", "duration", "inlet", "outlet"), ("type", "pressure", "duration", "inlet", "outlet"))
            entry = {"type": kind, "pressure": _number(f"{where}.pressure", step["pressure"], *spec["pressure"], "psi"),
                     "duration": _number(f"{where}.duration", step["duration"], 0.01, 600.0, "min"),
                     "inlet": position(f"{where}.inlet", step["inlet"], ("BI", "SI")),
                     "outlet": position(f"{where}.outlet", step["outlet"], ("BO", "SO"))}
        elif kind == "inject":
            injects += 1
            mode = step.get("mode")
            if mode == "voltage":
                _object(where, step, ("type", "mode", "voltage", "duration", "polarity", "outlet"),
                        ("type", "mode", "voltage", "duration", "polarity", "outlet"))
                entry = {"type": kind, "mode": mode,
                         "voltage": _check_number(f"{where}.voltage", {"type": "number", "unit": "kV", "minimum": spec["voltage"][0],
                                                                     "maximum": spec["voltage"][1], "step": 0.1}, step["voltage"])}
                entry["polarity"] = _polarity(f"{where}.polarity", step["polarity"])
            elif mode == "pressure":
                _object(where, step, ("type", "mode", "pressure", "duration", "outlet"), ("type", "mode", "pressure", "duration", "outlet"))
                entry = {"type": kind, "mode": mode,
                         "pressure": _number(f"{where}.pressure", step["pressure"], 0.1, spec["pressure"][1], "psi")}
            else:
                raise ValidationError(f"{where}.mode", f"{where}.mode must be voltage or pressure", "set mode")
            entry["duration"] = _number(f"{where}.duration", step["duration"], 0.1, 999.0, "s")
            entry["outlet"] = position(f"{where}.outlet", step["outlet"], ("BO", "SO"))
        elif kind == "separate":
            separates += 1
            _object(where, step, ("type", "voltage", "duration", "ramp", "polarity", "inlet", "outlet"),
                    ("type", "voltage", "duration", "polarity", "inlet", "outlet"))
            entry = {"type": kind,
                     "voltage": _check_number(f"{where}.voltage", {"type": "number", "unit": "kV", "minimum": spec["voltage"][0],
                                                                 "maximum": spec["voltage"][1], "step": 0.1}, step["voltage"]),
                     "duration": _number(f"{where}.duration", step["duration"], 0.01, 600.0, "min"),
                     "ramp": _number(f"{where}.ramp", step.get("ramp", 0.17), 0.0, 2.0, "min"),
                     "polarity": _polarity(f"{where}.polarity", step["polarity"]),
                     "inlet": position(f"{where}.inlet", step["inlet"], ("BI", "SI")),
                     "outlet": position(f"{where}.outlet", step["outlet"], ("BO", "SO"))}
        else:
            _object(where, step, ("type", "duration", "inlet", "outlet"), ("type", "duration"))
            entry = {"type": kind, "duration": _number(f"{where}.duration", step["duration"], 0.01, 600.0, "min")}
        out.append(entry)
    if injects != 1 or separates < 1:
        raise ValidationError(name, f"{name} needs exactly one inject step and at least one separate step after it",
                              "add one inject step followed by a separate step")
    if [s["type"] for s in out].index("separate") < [s["type"] for s in out].index("inject"):
        raise ValidationError(name, "the separate step must come after the inject step", "reorder the steps")
    return out


def _polarity(where, value):
    if value not in ("normal", "reverse"):
        raise ValidationError(where, f"{where} must be normal or reverse", "use reverse for SDS-protein complexes")
    return value


# ---------------------------------------------------------------- station

class Job:
    def __init__(self, device, verb, job_id):
        self.device, self.verb, self.job_id = device, verb, job_id


class AnalyticalStation:
    """The batch-1 instruments around one shared sample state and one clock."""

    def __init__(self, *, seed=0, assets=ASSETS, ambient_c=None, faults=None, official_ops=False, orbitrap_tune_v2=False):
        self.time_s = 0.0
        self.ambient_c = ad._p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
        self.official_ops = official_ops
        faults = faults or {}
        self.devices = {}
        for asset in assets:
            cls = ad.DEVICES[asset]
            enabled = (bool(official_ops.get(asset, False)) if isinstance(official_ops, dict)
                       else (asset in official_ops if isinstance(official_ops, (set, frozenset, tuple, list)) else bool(official_ops)))
            options = {"instance_id": asset, "seed": seed, "faults": faults.get(asset), "ambient_c": self.ambient_c,
                       "official_ops": enabled}
            if asset == "agilent_hs8697":
                options["gc"] = self.devices.get("agilent_gc8890b")
            if asset == "thermo_orbitrapexploris" and orbitrap_tune_v2:
                options["tune_v2"] = True
            self.devices[asset] = cls(**options)
        self.specs = {device: SETTINGS[device](self.ambient_c) for device in self.devices}
        self.settings = {device: {} for device in self.devices}
        self.bench = {}
        self.jobs = {}
        self.ledger = []
        self._initial = {}

    # ---------------------------------------------------------- host side: prepared samples
    def add_vial(self, vial_id, volume_ul, components=None, *, capacity_ul=None, sample_id=""):
        """Put a prepared vial on the bench (host or upstream workstation); its contents join the shared sample state.
        ``sample_id``: the lineage node of a sample handed over from another cell's log (simulator/lineage.py); the
        station's log then links its root to it (external). Empty, nothing changes."""
        if vial_id in self.bench or any(v is not None and v.id == vial_id for d in self.devices.values() for v in d.positions.values()):
            raise ValueError(f"vial {vial_id} exists already")
        volume = float(volume_ul)
        if capacity_ul is not None:
            cap = float(capacity_ul)
            if not isfinite(cap) or cap <= 0 or volume > cap:
                raise ValueError(f"vial {vial_id} volume {volume} uL exceeds capacity {cap} uL")
        else:
            cap = max(volume, 2000.0)
        well = Well(volume, 0.0, components=sample_state.components(components or {}), sample_id=sample_id)
        vial = ad.Vial(vial_id, well, cap)
        self.bench[vial_id] = vial
        for name, item in well.components.items():
            self._initial[name] = self._initial.get(name, 0.0) + item.amount
        return vial

    def receive_aliquot(self, sender, source_container, source_position, volume_ul, vial_id, *, capacity_ul=None, label="", registry=None):
        """Host-side atomic liquid aliquot handover from sender into a new vial on this station's bench."""
        return ad.hand_over_aliquot(sender, source_container, source_position, volume_ul, self, vial_id,
                                    capacity_ul=capacity_ul, label=label, registry=registry)

    def totals(self):
        """Evaluator-only conservation view: per component, amount in vials and in every device ledger."""
        vials = {}
        for vial in self._all_vials():
            for name, item in vial.well.components.items():
                vials[name] = vials.get(name, 0.0) + item.amount
        devices = {}
        for device in self.devices.values():
            for name, value in device.ledger_amounts().items():
                devices[name] = devices.get(name, 0.0) + value
        return {"initial": dict(self._initial), "vials": vials, "devices": devices}

    def _all_vials(self):
        yield from self.bench.values()
        for device in self.devices.values():
            yield from (vial for vial in device.positions.values() if vial is not None)

    def method(self, device):
        """Defaults plus the settings the agent has set."""
        specs = self.specs[device]
        out = {name: deepcopy(spec["default"]) for name, spec in specs.items()}
        out.update(deepcopy(self.settings[device]))
        return out

    # ---------------------------------------------------------- clock
    def advance(self, target_s):
        target_s = max(self.time_s, target_s)
        for device in self.devices.values():
            device.advance_to(target_s)
        self.time_s = target_s

    # ---------------------------------------------------------- instrument layer
    def _map_fault(self, fault):
        if fault.error_id in ERRORS:
            return AnalyticalError(fault.error_id, fault.message, fault.fix)
        err = AnalyticalError("CommandRejected", fault.message, fault.fix)
        if any(obj.official_ops for obj in self.devices.values()) and fault.error_id in ad.OFFICIAL_ERRORS:
            err.fields["error_id"] = fault.error_id
        return err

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
        except ad.DeviceFault as fault:
            entry["outcome"] = "DefinedExecutionError"
            raise self._map_fault(fault) from None
        except Exception as error:
            entry["outcome"] = "UndefinedExecutionError"
            raise UndefinedExecutionError(f"{dc.UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        return result

    def commands(self, device):
        verb = START[device][0]
        return list(GENERIC) + [verb] + list(self.devices[device].official_commands())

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
        if command in obj.official_commands():
            result = obj.execute_official(command, arguments, method=self.method(device), now_s=self.time_s)
            if "job_id" in result:
                self.jobs[result["job_id"]] = Job(device, command, result["job_id"])
            self.advance(obj._time_s)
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
            raise AnalyticalError("DeviceBusy", f"{device} is running {self.devices[device]._active}",
                                  "wait for the sequence to end or cancel it, then change the method")
        positions = self.devices[device].position_names()
        values = {name: check_setting(name, specs[name], value, positions) for name, value in arguments.items()}
        candidate = self.method(device) | values
        self._check_method(device, candidate)
        self.settings[device].update(deepcopy(values))
        self.devices[device].on_method_changed(candidate)
        return {"device": device, "command": "set_parameters", "time_s": self.time_s,
                "settings": deepcopy(self.settings[device]),
                "effects": {name: specs[name]["effect"] if specs[name]["effect"] == "modelled"
                            else f"recorded, {specs[name]['affects'].removeprefix('recorded only: ')}" for name in values}}

    def _check_method(self, device, method):
        """Cross-setting rules of the vendor software (each names the setting to change)."""
        if device == "thermo_orbitrapexploris":
            first, last = method["scan_range_first_mz"], method["scan_range_last_mz"]
            if last <= first:
                raise ValidationError("scan_range_last_mz", "last mass must be above first mass", "raise scan_range_last_mz")
            if last > ad._p("ms.last_to_first_mass_ratio") * first:
                raise ValidationError("scan_range_last_mz", f"last mass {last} exceeds 15 x first mass {first}",
                                      f"use scan_range_last_mz at most {15 * first}")
        if device == "agilent_1290infinity" and method["flow"] > ad._p("sec.rid_max_flow_ml_min"):
            raise ValidationError("flow", f"flow {method['flow']} mL/min exceeds the RID sample cell limit of 1 mL/min",
                                  "use a flow of at most 1 mL/min")
        if device in ("agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity"):
            last = method["timetable"][-1]["time"] if method.get("timetable") else 0.0
            if last > method["stoptime"]:
                raise ValidationError("timetable", f"the last timetable row ({last} min) is after the stoptime",
                                      "lengthen stoptime or shorten the gradient")
        if device == "agilent_gc8890b":
            gc = self.devices[device]
            saved = gc.method
            gc.method = method
            try:
                runtime = gc.program_length_min()
                temperatures = [method["oven_initial_temperature"]] + [r["value"] for r in method["oven_ramps"]]
                pressure = max(gc.inlet_pressure_psi(t) for t in temperatures)
            finally:
                gc.method = saved
                gc._oven_cache = None
            if runtime > ad._p("gc.max_run_time_min"):
                raise ValidationError("oven_ramps", f"the oven program runs {runtime:.2f} min, above 999.99 min", "shorten holds or ramps")
            if pressure > ad._p("gc.inlet_pressure_max_psi"):
                raise ValidationError("column_flow", f"column flow {method['column_flow']} mL/min needs {pressure:.1f} psig head "
                                      "pressure, above 100 psig", "lower column_flow")

    def get_status(self, device, arguments):
        self._no_arguments(arguments)
        obj = self.devices[device]
        view = obj.inspect()
        status = {"device": device, "command": "get_status", "asset": device, "time_s": self.time_s, "state": view["state"],
                  "settings": deepcopy(self.settings[device]), "method": self.method(device), "positions": view["positions"],
                  "active_job": None, "jobs": [job_id for job_id, job in self.jobs.items() if job.device == device]}
        if "capillary_filled_with" in view:
            status["capillary_filled_with"] = view["capillary_filled_with"]
        if "official_ops" in view:
            status["official_ops"] = view["official_ops"]
        if obj._active is not None and obj._active in self.jobs:
            raw = obj._jobs[obj._active]
            status["active_job"] = {"job_id": raw["job_id"], "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"]}
        elif getattr(obj, "_held_by", None):  # the GC while the headspace sampler runs its sequence
            raw = self.devices["agilent_hs8697"]._jobs[obj._held_by]
            status["active_job"] = {"job_id": raw["job_id"], "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"]}
        return status

    def _record(self, device, job_id):
        return self.devices[device].job_result(job_id)

    def get_results(self, device, arguments):
        self._no_arguments(arguments, ("job_id",))
        if "job_id" not in arguments:
            raise ValidationError("job_id", "missing argument 'job_id'", "add job_id")
        job = self.jobs.get(arguments["job_id"]) if isinstance(arguments["job_id"], str) else None
        if job is None or job.device != device:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {arguments['job_id']!r} on {device}",
                                 "use a job_id returned by a start command on this device (get_status lists them)")
        record = self._record(device, job.job_id)
        if record["status"] == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job.job_id} is still running",
                                 f"call wait on {device} (expected_finish_s {record['expected_finish_s']})")
        if record["status"] == "failed":
            raise AnalyticalError("JobFailed", f"{job.job_id} ended with {record.get('error')}",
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
            if obj._active is None or obj._active not in obj._jobs:
                raise AnalyticalError("NoActiveJob", f"{device} has no running job", "start a sequence first, or pass duration_s")
            self.advance(obj._jobs[obj._active]["expected_finish_s"])
            while obj._active is not None and obj._active in obj._jobs:  # a fault may end the job early; it never runs late
                self.advance(obj._jobs[obj._active]["expected_finish_s"])
        jobs = [job for job in self.jobs.values() if job.device == device]
        last = self._record(device, jobs[-1].job_id) if jobs else None
        return {"device": device, "command": "wait", "time_s": self.time_s, "waited_s": round(self.time_s - before, 9),
                "job": ({"job_id": last["job_id"], "status": last["status"], "finished_s": last.get("finished_s"),
                         "expected_finish_s": last["expected_finish_s"]} if last else None)}

    def cancel(self, device, arguments):
        self._no_arguments(arguments)
        obj = self.devices[device]
        if obj._active is None or obj._active not in obj._jobs:
            raise AnalyticalError("NoActiveJob", f"{device} has no running job", "nothing to cancel")
        record = obj.cancel(now_s=self.time_s)
        return {"device": device, "command": "cancel", "time_s": self.time_s, "job_id": record["job_id"], "status": record["status"]}

    def recover(self, device, arguments):
        self._no_arguments(arguments)
        view = self.devices[device].recover()
        return {"device": device, "command": "recover", "time_s": self.time_s, "state": view["state"]}

    def _rows(self, device, arguments):
        verb, _, row_spec = START[device]
        if row_spec is None:
            self._no_arguments(arguments)
            return [{}]
        self._no_arguments(arguments, ("rows",))
        rows = arguments.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
            raise ValidationError("rows", f"rows must be a list of 1 to {MAX_ROWS} sequence rows", 'give [{"position": "1"}]')
        positions = self.devices[device].position_names()
        method = self.method(device)
        out = []
        for index, row in enumerate(rows):
            where = f"rows[{index}]"
            if not isinstance(row, dict) or "position" not in row or set(row) - set(row_spec):
                raise ValidationError(where, f"{where} must be an object with position (optional {', '.join(k for k in row_spec if k != 'position')})",
                                      'give {"position": "1"}')
            if row["position"] not in positions or (device == "sciex_pa800" and not str(row["position"]).startswith("SI:")):
                raise ValidationError(f"{where}.position", f"{row['position']!r} is not a sample position of {device}",
                                      f"use one of {positions[0]} to {positions[-1]}" if device != "sciex_pa800" else "use SI:A1 to SI:F8")
            if "sample_name" in row and not isinstance(row["sample_name"], str):
                raise ValidationError(f"{where}.sample_name", "sample_name must be a string", "give a short label")
            injections = row.get("injections", 1)
            if type(injections) is not int or not 1 <= injections <= 99:
                raise ValidationError(f"{where}.injections", "injections must be an integer from 1 to 99", "give 1")
            clean = {"position": row["position"], "sample_name": row.get("sample_name", "")}
            if "injection_volume" in row:
                clean["injection_volume"] = check_setting(f"{where}.injection_volume", self.specs[device]["injection_volume"],
                                                          row["injection_volume"])
            out += [clean] * injections
        if len(out) > MAX_ROWS:
            raise ValidationError("rows", f"the sequence expands to {len(out)} injections, above {MAX_ROWS}", "split the sequence")
        return out

    def start(self, device, verb, arguments):
        rows = self._rows(device, arguments)
        obj = self.devices[device]
        method = self.method(device)
        self._check_method(device, method)
        if device in ("agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity"):
            obj.method = method
            pressure, limit = obj.run_pressure_profile(), obj.pressure_limit_bar()
            if pressure > limit:
                raise AnalyticalError("PressureLimit", f"the method needs {pressure:.1f} bar, above the limit of {limit:.1f} bar "
                                      "(max_pressure, pump and column limits)", "lower the flow, raise the temperature or change max_pressure")
        if device == "agilent_hs8697":
            gc = self.devices.get("agilent_gc8890b")
            if gc is None:
                raise AnalyticalError("NotConnected", "the headspace sampler has no GC", "use a station with the 8890B GC")
            gc.method = self.method("agilent_gc8890b")
            gc._oven_cache = None
        if device == "agilent_gc8890b":
            obj._oven_cache = None
        job_id = obj.start_sequence(rows, method, now_s=self.time_s, command=verb)
        self.jobs[job_id] = Job(device, verb, job_id)
        raw = obj._jobs[job_id]
        return {"device": device, "command": verb, "time_s": self.time_s, "job_id": job_id, "status": raw["status"],
                "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"], "rows": len(rows)}

    # ---------------------------------------------------------- protocol layer
    def dispatch(self, step):
        """One protocol step: place_vial, remove_vial, run_sequence (method, start, wait, results) or wait."""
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
            if action == "place_vial":
                return self._place(step)
            if action == "remove_vial":
                return self._remove(step)
            if action == "wait":
                duration = step["duration_s"]
                if type(duration) not in (int, float) or not isfinite(duration) or duration <= 0:
                    raise ValidationError("duration_s", "duration_s must be a positive number", "give seconds above 0")
                self.advance(self.time_s + duration)
                return {"action": "wait", "time_s": self.time_s}
        except ad.DeviceFault as fault:
            raise self._map_fault(fault) from None
        device = step["device"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if step.get("settings"):
            self.call(device, "set_parameters", step["settings"])
        arguments = {"rows": step["rows"]} if START[device][2] is not None else {}
        started = self.call(device, START[device][0], arguments)
        self.call(device, "wait", {})
        record = self.devices[device].job_result(started["job_id"])
        return {"action": "run_sequence", "device": device, "time_s": self.time_s, "job_id": started["job_id"],
                "status": record["status"], "job": record}

    def _place(self, step):
        vial_id, device, position = step["vial_id"], step["device"], step["position"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        vial = self.bench.get(vial_id)
        if vial is None:
            raise AnalyticalError("VialMissing", f"vial {vial_id!r} is not on the bench", "name a vial from the bench list")
        self.devices[device].place(position, vial)
        del self.bench[vial_id]
        return {"action": "place_vial", "time_s": self.time_s, "vial_id": vial_id, "device": device, "position": position}

    def _remove(self, step):
        device, position = step["device"], step["position"]
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        vial = self.devices[device].remove(position)
        self.bench[vial.id] = vial
        return {"action": "remove_vial", "time_s": self.time_s, "vial_id": vial.id, "device": device, "position": position}

    def bench_view(self):
        return {vial_id: vial.view() for vial_id, vial in sorted(self.bench.items())}

    # ---------------------------------------------------------- description and manual
    def describe(self):
        devices = {}
        for device in self.devices:
            commands = command_specs(device) | self.devices[device].official_command_specs()
            devices[device] = {"asset": device, "commands": commands, "settings": public_settings(self.specs[device]),
                               "positions": [self.devices[device].position_names()[0], self.devices[device].position_names()[-1]]
                               if self.devices[device].position_names() else []}
        errors = dict(ERRORS) | (dict(ad.OFFICIAL_ERRORS) if any(obj.official_ops for obj in self.devices.values()) else {})
        return {"time_s": self.time_s, "devices": devices, "protocol_actions": deepcopy(PROTOCOL_ACTIONS),
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors, "UndefinedExecutionError": dc.UNDEFINED_ERROR,
                           "FrameworkError": dict(dc.FRAMEWORK_ERRORS)}}

    def manual(self, device):
        return manual(device, self.ambient_c, official_ops=self.devices[device].official_ops)


def public_settings(specs):
    out = {}
    for name, spec in specs.items():
        view = {key: deepcopy(spec[key]) for key in ("type", "unit", "description", "default", "minimum", "maximum", "enum", "step")
                if key in spec}
        view["effect"] = spec["effect"] if spec["effect"] == "modelled" else f"recorded only ({spec['affects'].removeprefix('recorded only: ')})"
        for key in ("voltage", "pressure", "rate", "value", "hold", "max_rows", "max_items", "x_key", "x_unit", "time_maximum"):
            if key in spec:
                view[key] = deepcopy(spec[key])
        out[name] = view
    return out


def command_specs(device):
    verb, description, row = START[device]
    commands = {name: {"kind": name, "description": text, "uses_command": False} for name, text in GENERIC.items()}
    commands["get_results"]["arguments"] = {"job_id": {"type": "string", "required": True, "description": "job_id from the start command"}}
    commands["wait"]["arguments"] = {"duration_s": {"type": "number", "unit": "s", "required": False,
                                                    "description": "time to let pass; without it, until this instrument's job ends"}}
    commands[verb] = {"kind": "start", "description": description, "uses_command": True,
                      "arguments": ({"rows": {"type": "array", "required": True, "description": f"1 to {MAX_ROWS} sequence rows",
                                              "items": deepcopy(row)}} if row else {})}
    return commands


def manual(device, ambient_c=None, *, official_ops=False):
    """Agent-visible manual of one instrument, generated from the command, setting and result schemas."""
    ambient_c = ad._p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
    purpose, principle = PURPOSE[device]
    start = command_specs(device) | (ad.DEVICES[device](official_ops=True).official_command_specs() if official_ops else {})
    errors = dict(ERRORS) | (dict(ad.OFFICIAL_ERRORS) if official_ops else {})
    return {"asset": device, "purpose": purpose, "principle": principle, "operation": list(OPERATION[device]),
            "protocol_actions": deepcopy(PROTOCOL_ACTIONS), "commands": start,
            "settings": public_settings(SETTINGS[device](ambient_c)),
            "returns": {"job": dict(JOB_FIELDS), "injection_record": dict(RESULT_FIELDS[device]), "get_status": dict(STATUS_FIELDS),
                        "protocol": dict(PROTOCOL_RESULT_FIELDS)},
            "errors": errors}


def manual_text(device, ambient_c=None):
    """The manual as plain text (the panel and the agent resource)."""
    data = manual(device, ambient_c)
    lines = [f"# {device}", "", "## Purpose", data["purpose"], "", "## Principle", data["principle"], "", "## Operation"]
    lines += [f"- {line}" for line in data["operation"]]
    lines += ["", "## Commands"]
    for name, spec in data["commands"].items():
        args = spec.get("arguments", {})
        lines.append(f"- {name}({', '.join(args)}): {spec['description']}")
        for arg, arg_spec in args.items():
            lines.append(f"  - {arg} ({arg_spec['type']}{', required' if arg_spec.get('required') else ''}): {arg_spec['description']}")
            for item, item_spec in arg_spec.get("items", {}).items():
                lines.append(f"    - {item}: {item_spec['description']}")
    lines += ["", "## Settings (set_parameters)"]
    for name, spec in data["settings"].items():
        span = (f"one of {', '.join(json.dumps(v) for v in spec['enum'])}" if "enum" in spec else
                f"{spec.get('minimum')} to {spec.get('maximum')}" if "minimum" in spec else "see description")
        lines.append(f"- {name} [{spec['unit']}] {span}; default {json.dumps(spec['default'], ensure_ascii=False)}; "
                     f"{spec['effect']}. {spec['description']}")
    lines += ["", "## Returned fields"]
    for group, fields in data["returns"].items():
        lines.append(f"### {group}")
        lines += [f"- {name}: {text}" for name, text in fields.items()]
    lines += ["", "## Errors (SiLA 2 DefinedExecutionError identifiers)"]
    lines += [f"- {name}: {text}" for name, text in data["errors"].items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- evidence of the literal setting values

def _setting_evidence():
    table = {}
    ambient = ad._p("lab.ambient_temperature_c")
    for device, factory in SETTINGS.items():
        for name, spec in factory(ambient).items():
            base = {"unit": spec["unit"], "evidence": spec["evidence"], "source": spec["source"], "affects": spec["affects"]}
            key = f"{device}.{name}"
            if "enum" in spec:
                table[key] = base | {"choices": tuple(spec["enum"])}
            elif "minimum" in spec:
                table[key] = base | {"range": (spec["minimum"], spec["maximum"])}
            if not isinstance(spec["default"], (list, dict)):
                table[f"{key}.default"] = base | {"value": spec["default"]}
    return table


SETTING_EVIDENCE = _setting_evidence()


# ---------------------------------------------------------------- demo

def demo_station(seed=0):
    """A loaded station: one standard per instrument on the bench, placed, methods set."""
    station = AnalyticalStation(seed=seed)
    station.add_vial("std-A", 1500.0, {"compound_A": 30.0, "impurity_B": 0.6, "degradant_C": 0.3})
    station.add_vial("std-MS", 1000.0, {"compound_A": 3.0, "impurity_B": 0.3, "degradant_C": 0.1}, capacity_ul=1500.0)
    station.add_vial("std-P1", 1000.0, {"protein_P1": 1000.0, "protein_P1_HMW": 30.0, "protein_P1_LMW": 15.0})
    station.add_vial("ce-P1", 100.0, {"protein_P1": 100.0, "protein_P1_LMW": 2.0}, capacity_ul=1500.0)
    station.add_vial("ce-rinse", 1400.0, {"ce_rinse_solution": 1400.0}, capacity_ul=1500.0)
    station.add_vial("ce-gel", 1400.0, {"sds_gel_buffer": 1400.0}, capacity_ul=1500.0)
    station.add_vial("ce-gel-run", 1400.0, {"sds_gel_buffer": 1400.0}, capacity_ul=1500.0)
    for name in ("ce-waste-1", "ce-waste-2", "ce-out"):
        station.add_vial(name, 0.0, {}, capacity_ul=1500.0)
    station.add_vial("hs-1", 5000.0, {"volatile_E": 500.0, "volatile_F": 50.0}, capacity_ul=20000.0)
    for vial, device, position in (
        ("std-A", "agilent_hplc1260", "1"), ("std-MS", "thermo_orbitrapexploris", "R:A1"),
        ("std-P1", "agilent_1290infinity", "D1F-A1"), ("ce-P1", "sciex_pa800", "SI:A1"),
        ("ce-rinse", "sciex_pa800", "BI:A1"), ("ce-gel", "sciex_pa800", "BI:B1"), ("ce-gel-run", "sciex_pa800", "BI:C1"),
        ("ce-waste-1", "sciex_pa800", "BO:A1"), ("ce-waste-2", "sciex_pa800", "BO:B1"), ("ce-out", "sciex_pa800", "BO:C1"),
        ("hs-1", "agilent_hs8697", "1"),
    ):
        station.dispatch({"action": "place_vial", "vial_id": vial, "device": device, "position": position})
    station.call("agilent_hplc1260", "set_parameters", {"timetable": [{"time": 8.0, "solvent_b": 95.0}], "stoptime": 12.0, "posttime": 3.0})
    station.call("thermo_orbitrapexploris", "set_parameters", {"timetable": [{"time": 8.0, "solvent_b": 95.0}], "stoptime": 10.0, "xic_targets": [311.14887, 327.14378]})
    station.call("agilent_gc8890b", "set_parameters", {"oven_ramps": [{"rate": 15.0, "value": 200.0, "hold": 1.0}]})
    return station


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manual", choices=ASSETS, help="print one instrument manual and exit")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    if args.manual:
        print(manual_text(args.manual), end="")
        return 0
    station, summary = demo_station(args.seed), {}
    peak_keys = ("retention_time_min", "elution_volume_ml", "migration_time_min", "area_percent",
                 "mass_error_ppm", "corrected_area_percent", "target_mz")
    for device, rows in (("agilent_hplc1260", [{"position": "1", "sample_name": "standard"}]),
                         ("thermo_orbitrapexploris", [{"position": "R:A1"}]),
                         ("agilent_1290infinity", [{"position": "D1F-A1"}]), ("sciex_pa800", [{"position": "SI:A1"}]),
                         ("agilent_hs8697", [{"position": "1"}])):
        result = station.dispatch({"action": "run_sequence", "device": device, "rows": rows})
        record = result["job"]["injections"][0]
        summary[device] = {"status": result["status"], "time_s": result["time_s"],
                           "peaks": [{k: v for k, v in peak.items() if k in peak_keys} for peak in record.get("peaks", [])]}
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
