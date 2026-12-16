"""Batch 5a analytical station: AnalyticalExtraStation, manuals, demo station, and CLI entrypoint."""

import argparse
from copy import deepcopy
import json
from math import isfinite

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import analytical_station as st
from labdojo.simulator import device_commands as dc
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.analytical_extra.constants import (
    ANIONS, ASSETS, CARBON_STANDARD, CHNS_STANDARD, INTERNAL_STANDARDS, ISOTOPES, METHANOL, WATER, _p,
)
from labdojo.simulator.analytical_extra.instruments_chromatography import (
    ICPMS2030, IntegrionIC, SFC1260,
)
from labdojo.simulator.analytical_extra.instruments_elemental_spe import (
    CHNS_MODES, Capsule, Extrahera, FORMATS, MEDIA, TOCL, TOC_CHANNELS, VarioELCube,
)
from labdojo.simulator.analytical_extra.settings import (
    ALL_SETTINGS, ALL_START, AnalyticalExtraError, ERRORS, OFFICIAL_ERRORS, OPERATION, PURPOSE, RESULT_FIELDS,
    SETTINGS, SPE_JOB_FIELDS, STANDARD_KEYS, START, STATUS_FIELDS,
    UndefinedExecutionError, ValidationError, _RECORDED, check_setting, public_settings,
)


DEVICES = {cls.key: cls for cls in (IntegrionIC, SFC1260, ICPMS2030, VarioELCube, TOCL, Extrahera)}


# ---------------------------------------------------------------- station

class AnalyticalExtraStation(st.AnalyticalStation):
    """The batch-5a instruments (and, on request, the batch-1 instruments) around one sample state and one clock."""

    def __init__(self, *, seed=0, assets=ASSETS, ambient_c=None, faults=None, official_ops=False):
        self.time_s = 0.0
        self.ambient_c = ad._p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
        self.official_ops = official_ops
        faults = faults or {}
        registry = dict(ad.DEVICES) | DEVICES  # batch-1 LC draws declare every component the vial holds
        self.devices = {}
        for asset in assets:
            enabled = (bool(official_ops.get(asset, False)) if isinstance(official_ops, dict)
                       else (asset in official_ops if isinstance(official_ops, (set, frozenset, tuple, list)) else bool(official_ops)))
            options = {"instance_id": asset, "seed": seed, "faults": faults.get(asset),
                       "ambient_c": self.ambient_c, "official_ops": enabled}
            if asset == "agilent_hs8697":
                options["gc"] = self.devices.get("agilent_gc8890b")
            self.devices[asset] = registry[asset](**options)
        self.specs = {device: ALL_SETTINGS[device](self.ambient_c) for device in self.devices}
        self.settings = {device: {} for device in self.devices}
        self.bench, self.jobs, self.ledger, self._initial = {}, {}, [], {}

    def add_capsule(self, capsule_id, components):
        """Weigh a solid sample into a tin capsule on the bench (host side); the balance reads to 0.001 mg."""
        if capsule_id in self.bench or any(v is not None and v.id == capsule_id for d in self.devices.values() for v in d.positions.values()):
            raise ValueError(f"capsule {capsule_id} exists already")
        mapping = sample_state.components(components or {})
        for name in mapping:
            if sample_state.component_type(name).unit != "mg":
                raise ValueError(f"{name} is not a solid in mg")
        capsule = Capsule(capsule_id, Well(0.0, 0.0, components=mapping), round(sum(i.amount for i in mapping.values()), 3))
        self.bench[capsule_id] = capsule
        for name, item in mapping.items():
            self._initial[name] = self._initial.get(name, 0.0) + item.amount
        return capsule

    def _map_fault(self, fault):
        if fault.error_id in ERRORS:
            return AnalyticalExtraError(fault.error_id, fault.message, fault.fix)
        if any(obj.official_ops for obj in self.devices.values()) and fault.error_id in OFFICIAL_ERRORS:
            return AnalyticalExtraError(fault.error_id, fault.message, fault.fix, official=True)
        return AnalyticalExtraError("CommandRejected", fault.message, fault.fix)

    # ---------------------------------------------------------- instrument layer
    def call(self, device, command, arguments=None):
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.time_s, "device": device, "command": command, "arguments": deepcopy(arguments)}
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
        return list(st.GENERIC) + [ALL_START[device][0]] + list(self.devices[device].official_commands())

    def _call(self, device, command, arguments):
        if not isinstance(device, str) or device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if not isinstance(arguments, dict):
            raise ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        if command not in self.commands(device):
            raise ValidationError("command", f"{device} has no command {command!r}", f"use one of {', '.join(self.commands(device))}")
        obj = self.devices[device]
        if command in getattr(obj, "official_start_commands", lambda: ())():
            job_id = obj.start_official(command, arguments, method=self.method(device), now_s=self.time_s)
            self.jobs[job_id] = st.Job(device, command, job_id)
            raw = obj._jobs[job_id]
            return {"device": device, "command": command, "time_s": self.time_s, "job_id": job_id,
                    "status": raw["status"], "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"]}
        return super()._call(device, command, arguments)

    def set_parameters(self, device, arguments):
        if device in st.SETTINGS:
            return super().set_parameters(device, arguments)
        specs = self.specs[device]
        if not arguments:
            raise ValidationError("arguments", "set_parameters needs at least one setting", f"set one of {', '.join(specs)}")
        unknown = sorted(set(arguments) - set(specs))
        if unknown:
            raise ValidationError(unknown[0], f"{device} has no setting {unknown[0]!r}", f"use one of {', '.join(specs)}")
        if self.devices[device]._state == "running":
            raise AnalyticalExtraError("DeviceBusy", f"{device} is running {self.devices[device]._active}",
                                       "wait for the job to end or cancel it, then change the method")
        values = {name: check_setting(name, specs[name], value) for name, value in arguments.items()}
        candidate = self.method(device) | values
        self._check_method(device, candidate)
        self.settings[device].update(deepcopy(values))
        getattr(self.devices[device], "on_method_changed", lambda _method: None)(candidate)
        return {"device": device, "command": "set_parameters", "time_s": self.time_s, "settings": deepcopy(self.settings[device]),
                "effects": {name: specs[name]["effect"] if specs[name]["effect"] == "modelled"
                            else f"recorded, {specs[name]['affects'].removeprefix(_RECORDED)}" for name in values}}

    def _check_method(self, device, method):
        if device in st.SETTINGS:
            return super()._check_method(device, method)
        if device == "thermo_dionexintegrion":
            low, high = _p("ic.rfic_flow_ml_min")
            if not low <= method["flow"] <= high:
                raise ValidationError("flow", f"flow {method['flow']} mL/min is outside the eluent generator range {low} to {high} mL/min",
                                      f"use a flow from {low} to {high} mL/min")
            ceiling = min(_p("ic.eluent_mm")[1], _p("ic.egc_max_mm_ml_min") / method["flow"])
            peak = max([method["eluent_concentration"]] + [r["concentration"] for r in method["timetable"]])
            if peak > ceiling + 1e-9:
                raise ValidationError("eluent_concentration" if peak == method["eluent_concentration"] else "timetable",
                                      f"{peak} mM is above the {ceiling:.1f} mM the eluent generator makes at {method['flow']} mL/min",
                                      "lower the concentration or the flow")
            if method["timetable"] and method["timetable"][-1]["time"] > method["run_time"]:
                raise ValidationError("timetable", "the last timetable row is after the run time", "lengthen run_time")
        if device == "agilent_1260sfc" and method.get("timetable") and method["timetable"][-1]["time"] > method["stoptime"]:
            raise ValidationError("timetable", "the last timetable row is after the stoptime", "lengthen stoptime or shorten the gradient")
        if device == "shimadzu_tocl":
            if method["max_injections"] < method["number_of_injections"]:
                raise ValidationError("max_injections", "max_injections must be at least number_of_injections", "raise max_injections")
        if device == "biotage_extrahera":
            media = MEDIA[method["extraction_media"]]
            if media["format"] != method["format"]:
                raise ValidationError("extraction_media", f"{method['extraction_media']} does not fit the {method['format']} format",
                                      f"use media of the {method['format']} format or change format")
            for index, step in enumerate(method["steps"]):
                if step.get("volume", 0.0) > media["reservoir_ul"]:
                    raise ValidationError(f"steps[{index}].volume", f"{step['volume']} µL exceeds the {media['reservoir_ul']} µL of a media well",
                                          "split the volume with repeat")

    def get_status(self, device, arguments):
        status = super().get_status(device, arguments)
        obj = self.devices[device]
        if hasattr(obj, "public_status"):
            status |= obj.public_status()
        return status

    def _rows(self, device, arguments):
        if device in st.START:
            return super()._rows(device, arguments)
        _, _, row_spec = START[device]
        self._no_arguments(arguments, ("rows",))
        rows = arguments.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= st.MAX_ROWS:
            raise ValidationError("rows", f"rows must be a list of 1 to {st.MAX_ROWS} rows", 'give [{"position": "1"}]')
        obj = self.devices[device]
        positions = obj.position_names()
        method = self.method(device)
        out = []
        for index, row in enumerate(rows):
            where = f"rows[{index}]"
            if not isinstance(row, dict) or "position" not in row or set(row) - set(row_spec):
                raise ValidationError(where, f"{where} must be an object with position (optional "
                                      f"{', '.join(k for k in row_spec if k != 'position')})", 'give {"position": "1"}')
            if device == "biotage_extrahera":
                rows_letters, columns = FORMATS[method["format"]]
                well = str(row["position"]).removeprefix("sample:")
                if not str(row["position"]).startswith("sample:") or well[:1] not in rows_letters or well[1:] not in [str(c) for c in range(1, columns + 1)]:
                    raise ValidationError(f"{where}.position", f"{row['position']!r} is not a sample well of the {method['format']} format",
                                          f"use sample:A1 to sample:{rows_letters[-1]}{columns}")
                if row["position"] in [r["position"] for r in out]:
                    raise ValidationError(f"{where}.position", f"{row['position']} is listed twice", "list each well once")
                out.append({"position": row["position"], "sample_name": str(row.get("sample_name", ""))})
                continue
            if row["position"] not in positions:
                raise ValidationError(f"{where}.position", f"{row['position']!r} is not a position of {device}",
                                      f"use one of {positions[0]} to {positions[-1]}")
            if "sample_name" in row and not isinstance(row["sample_name"], str):
                raise ValidationError(f"{where}.sample_name", "sample_name must be a string", "give a short label")
            injections = row.get("injections", 1)
            if type(injections) is not int or not 1 <= injections <= 99:
                raise ValidationError(f"{where}.injections", "injections must be an integer from 1 to 99", "give 1")
            clean = {"position": row["position"], "sample_name": row.get("sample_name", "")}
            if device == "agilent_1260sfc":
                if "injection_volume" in row:
                    clean["injection_volume"] = check_setting(f"{where}.injection_volume", self.specs[device]["injection_volume"], row["injection_volume"])
                out += [clean] * injections
                continue
            kind = row.get("sample_type", "sample")
            if kind not in ("sample", "blank", "standard"):
                raise ValidationError(f"{where}.sample_type", "sample_type must be sample, blank or standard", "give sample")
            clean["sample_type"] = kind
            standard = row.get("standard")
            if (kind == "standard") != (standard is not None) or (standard is not None and (not isinstance(standard, dict) or not standard)):
                raise ValidationError(f"{where}.standard", "standard rows need a non-empty standard object, other rows none",
                                      f"give standard with {STANDARD_KEYS[device]}")
            if standard:
                clean["standard"] = self._standard(device, f"{where}.standard", standard, method)
            if "dilution_factor" in row:
                clean["dilution_factor"] = st._number(f"{where}.dilution_factor", row["dilution_factor"], 1.0, 1e6, "1")
            if "weight_mg" in row:
                clean["weight_mg"] = st._number(f"{where}.weight_mg", row["weight_mg"], 0.001, 1500.0, "mg")
            if "analysis" in row:
                if row["analysis"] not in TOC_CHANNELS:
                    raise ValidationError(f"{where}.analysis", "analysis must be TC, IC, TOC or NPOC", "give NPOC")
                clean["analysis"] = row["analysis"]
            out += [clean] * injections
        if len(out) > st.MAX_ROWS:
            raise ValidationError("rows", f"the sequence expands to {len(out)} rows, above {st.MAX_ROWS}", "split the sequence")
        return out

    def _standard(self, device, where, standard, method):
        if device == "thermo_dionexintegrion":
            allowed, unit, top = [c["name"] for c in method["components"]], "mg/L", 1e5
        elif device == "shimadzu_icpms2030":
            allowed, unit, top = sorted({ISOTOPES[i][0] for i in method["isotopes"]} - set(INTERNAL_STANDARDS)), "µg/L", 1e7
        elif device == "elementar_varioel":
            allowed, unit, top = list(CHNS_MODES[method["mode"]]), "%", 100.0
        else:
            allowed, unit, top = ["TC", "IC", "NPOC"], "mg/L", 35000.0
        out = {}
        for key, value in standard.items():
            if key not in allowed:
                raise ValidationError(f"{where}.{key}", f"{key!r} is not a calibratable name of this method",
                                      f"use {', '.join(allowed) or 'names from the component table'}")
            out[key] = st._number(f"{where}.{key}", value, 0.0, top, unit)
        return out

    def start(self, device, verb, arguments):
        if device in st.START:
            return super().start(device, verb, arguments)
        rows = self._rows(device, arguments)
        obj = self.devices[device]
        method = self.method(device)
        self._check_method(device, method)
        obj.method = method
        if device == "thermo_dionexintegrion" and obj.pressure_psi() > method["max_pressure"]:
            raise AnalyticalExtraError("PressureLimit", f"the method needs {obj.pressure_psi():.0f} psi, above max_pressure "
                                       f"{method['max_pressure']} psi", "lower the flow or raise the column temperature")
        if device == "agilent_1260sfc":
            pressure, limit = obj.run_pressure_profile(), obj.pressure_limit_bar()
            if pressure > limit:
                raise AnalyticalExtraError("PressureLimit", f"the method needs {pressure:.1f} bar, above the limit of {limit:.1f} bar",
                                           "lower the flow or the back pressure")
        if device == "elementar_varioel":
            for row in rows:
                capsule = obj.positions.get(row["position"])
                if capsule is None:
                    continue
                masses = obj.element_masses({n: i.amount for n, i in capsule.well.components.items()})
                total = sum(i.amount for i in capsule.well.components.values())
                over = [e for e, limit in _p("ea.element_limits_mg").items() if masses[e] > limit]
                if total > _p("ea.organic_mass_max_mg") or over:
                    raise AnalyticalExtraError("SampleLimit", f"{capsule.id} holds {total:.3f} mg"
                                               + (f" with too much {', '.join(over)}" if over else ""), "weigh at most 20 mg of an organic sample")
        if device == "biotage_extrahera":
            self._check_spe(obj, rows, method)
        job_id = obj.start_sequence(rows, method, now_s=self.time_s, command=verb)
        self.jobs[job_id] = st.Job(device, verb, job_id)
        raw = obj._jobs[job_id]
        return {"device": device, "command": verb, "time_s": self.time_s, "job_id": job_id, "status": raw["status"],
                "started_s": raw["started_s"], "expected_finish_s": raw["expected_finish_s"], "rows": len(rows)}

    def _check_spe(self, obj, rows, method):
        wells = [row["position"].split(":")[1] for row in rows]
        need = {}
        for row in rows:
            if obj.positions.get(row["position"]) is None:
                raise AnalyticalExtraError("VialMissing", f"no sample at {row['position']}", "place the sample or remove the row")
        for step in method["steps"]:
            count = step["repeat"] * len(wells)
            if step["operation"] == "load":
                for row in rows:
                    if obj.positions[row["position"]].well.volume_ul < step["volume"] * step["repeat"] - 1e-9:
                        raise AnalyticalExtraError("NotEnoughSample", f"{row['position']} holds less than {step['volume'] * step['repeat']} µL",
                                                   "lower the load volume or add sample")
            elif step["operation"] != "dry":
                need[step["solvent"]] = need.get(step["solvent"], 0.0) + step["volume"] * count
            if step["collect"] != "waste":
                for well in wells:
                    if obj.positions.get(f"{step['collect']}:{well}") is None:
                        raise AnalyticalExtraError("VialMissing", f"no collection vial at {step['collect']}:{well}",
                                                   "place empty collection vials for every processed well")
        for bottle, volume in need.items():
            vial = obj.positions.get(bottle)
            if vial is None or vial.well.volume_ul - volume < _p("spe.reservoir_dead_ml") * 1000:
                raise AnalyticalExtraError("NotEnoughSolvent", f"{bottle} needs {volume / 1000:.2f} mL plus the 4 mL dead volume",
                                           f"fill the bottle at {bottle}")

    # ---------------------------------------------------------- protocol layer
    def dispatch(self, step):
        """One protocol step: place_vial, remove_vial, run_sequence (method, start, wait, results) or wait."""
        if not isinstance(step, dict) or step.get("action") not in st.PROTOCOL_ACTIONS:
            raise ValidationError("action", "unknown protocol action", f"use one of {', '.join(st.PROTOCOL_ACTIONS)}")
        action = step["action"]
        allowed = st.PROTOCOL_ACTIONS[action]["arguments"]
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
        arguments = {"rows": step["rows"]} if ALL_START[device][2] is not None else {}
        started = self.call(device, ALL_START[device][0], arguments)
        self.call(device, "wait", {})
        record = self.devices[device].job_result(started["job_id"])
        return {"action": "run_sequence", "device": device, "time_s": self.time_s, "job_id": started["job_id"],
                "status": record["status"], "job": record}

    def describe(self):
        devices = {}
        for device, obj in self.devices.items():
            names = obj.position_names()
            commands = command_specs(device) | obj.official_command_specs()
            devices[device] = {"asset": device, "commands": commands, "settings": public_settings(self.specs[device]),
                               "positions": [names[0], names[-1]] if names else []}
        errors = dict(ERRORS) | (dict(OFFICIAL_ERRORS) if any(obj.official_ops for obj in self.devices.values()) else {})
        return {"time_s": self.time_s, "devices": devices, "protocol_actions": deepcopy(st.PROTOCOL_ACTIONS),
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors, "UndefinedExecutionError": dc.UNDEFINED_ERROR,
                           "FrameworkError": dict(dc.FRAMEWORK_ERRORS)}}

    def manual(self, device):
        if device in SETTINGS:
            return manual(device, self.ambient_c, official_ops=self.devices[device].official_ops)
        return st.manual(device, self.ambient_c, official_ops=self.devices[device].official_ops)


def command_specs(device):
    if device in st.START:
        return st.command_specs(device)
    verb, description, row = START[device]
    commands = {name: {"kind": name, "description": text, "uses_command": False} for name, text in st.GENERIC.items()}
    commands["get_results"]["arguments"] = {"job_id": {"type": "string", "required": True, "description": "job_id from the start command"}}
    commands["wait"]["arguments"] = {"duration_s": {"type": "number", "unit": "s", "required": False,
                                                    "description": "time to let pass; without it, until this instrument's job ends"}}
    commands[verb] = {"kind": "start", "description": description, "uses_command": True,
                      "arguments": {"rows": {"type": "array", "required": True, "description": f"1 to {st.MAX_ROWS} rows", "items": deepcopy(row)}}}
    return commands


def manual(device, ambient_c=None, *, official_ops=False):
    """Agent-visible manual of one instrument, generated from the command, setting and result schemas."""
    ambient_c = ad._p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
    purpose, principle = PURPOSE[device]
    record = {"job": dict(SPE_JOB_FIELDS)} if device == "biotage_extrahera" else {"job": dict(st.JOB_FIELDS),
                                                                                 "injection_record": dict(RESULT_FIELDS[device])}
    cmds = command_specs(device) | (DEVICES[device](official_ops=True).official_command_specs()
                                    if official_ops and device in DEVICES else {})
    errors = dict(ERRORS) | (dict(OFFICIAL_ERRORS) if official_ops else {})
    return {"asset": device, "purpose": purpose, "principle": principle, "operation": list(OPERATION[device]),
            "protocol_actions": deepcopy(st.PROTOCOL_ACTIONS), "commands": cmds,
            "settings": public_settings(SETTINGS[device](ambient_c)),
            "returns": record | {"get_status": dict(STATUS_FIELDS), "protocol": dict(st.PROTOCOL_RESULT_FIELDS)},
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
        span = (f"one of {', '.join(json.dumps(v, ensure_ascii=False) for v in spec['enum'])}" if "enum" in spec else
                f"{spec.get('minimum')} to {spec.get('maximum')}" if "minimum" in spec else "see description")
        fields = f" Fields: {', '.join(f'{k} [{u}]' for k, u in spec['fields'].items())}." if "fields" in spec else ""
        lines.append(f"- {name} [{spec['unit']}] {span}; default {json.dumps(spec['default'], ensure_ascii=False)}; "
                     f"{spec['effect']}. {spec['description']}.{fields}")
    lines += ["", "## Returned fields"]
    for group, fields in data["returns"].items():
        lines.append(f"### {group}")
        lines += [f"- {name}: {text}" for name, text in fields.items()]
    lines += ["", "## Errors (SiLA 2 DefinedExecutionError identifiers)"]
    lines += [f"- {name}: {text}" for name, text in data["errors"].items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- demo

ANION_DEMO = {"ion_fluoride": 1.0, "ion_chloride": 2.0, "ion_nitrite": 1.0, "ion_sulfate": 2.0, "ion_bromide": 1.0, "ion_nitrate": 2.0,
              "ion_phosphate": 1.0}


def demo_station(seed=0):
    """A loaded station with one sample per instrument and the 1260 LC for the SPE eluate."""
    station = AnalyticalExtraStation(seed=seed, assets=ASSETS + ("agilent_hplc1260",))
    # IC: anions at 1 or 2 mg/L in 1 mL
    station.add_vial("ic-std", 1000.0, {name: mg / ANIONS[name]["molar_mass_g_mol"] * 1e3 for name, mg in ANION_DEMO.items()})
    station.add_vial("sfc-rac", 1000.0, {"compound_G_enantiomer_1": 20.0, "compound_G_enantiomer_2": 20.0})
    station.add_vial("icp-blank", 10000.0, {"element_In": 100.0})
    station.add_vial("icp-std", 10000.0, {"element_In": 100.0, "element_As": 100.0, "element_Cd": 100.0, "element_Pb": 100.0})
    station.add_vial("icp-sample", 10000.0, {"element_In": 100.0, "element_As": 30.0, "element_Pb": 50.0, "ion_chloride": 5000.0})
    station.add_capsule("ea-blank", {})
    station.add_capsule("ea-std", {CHNS_STANDARD: 2.0})
    station.add_capsule("ea-A", {pc.FORM_I: 1.95, pc.WATER: 0.05})
    station.add_vial("toc-std", 20000.0, {CARBON_STANDARD: 20000.0 * 5.0 / 12.011})  # 5 mg/L C
    station.add_vial("toc-rinse", 20000.0, {"compound_A": 20.0, "inorganic_carbon": 2000.0})
    station.add_vial("spe-1", 1000.0, {"compound_A": 10.0, "impurity_B": 0.5, WATER: 1000.0}, capacity_ul=2000.0)
    station.add_vial("spe-out", 0.0, {}, capacity_ul=2000.0)
    station.add_vial("meoh", 200000.0, {METHANOL: 200000.0}, capacity_ul=500000.0)
    station.add_vial("water", 200000.0, {WATER: 200000.0}, capacity_ul=500000.0)
    station.add_vial("wash5", 200000.0, {WATER: 190000.0, METHANOL: 10000.0}, capacity_ul=500000.0)
    for vial, device, position in (("ic-std", "thermo_dionexintegrion", "1"), ("sfc-rac", "agilent_1260sfc", "D1F-A1"),
                                   ("icp-blank", "shimadzu_icpms2030", "1"), ("icp-std", "shimadzu_icpms2030", "2"),
                                   ("icp-sample", "shimadzu_icpms2030", "3"), ("ea-blank", "elementar_varioel", "1"),
                                   ("ea-std", "elementar_varioel", "2"), ("ea-A", "elementar_varioel", "3"),
                                   ("toc-std", "shimadzu_tocl", "1"), ("toc-rinse", "shimadzu_tocl", "2"),
                                   ("spe-1", "biotage_extrahera", "sample:A1"), ("spe-out", "biotage_extrahera", "A:A1"),
                                   ("meoh", "biotage_extrahera", "S1"), ("water", "biotage_extrahera", "S2"), ("wash5", "biotage_extrahera", "S3")):
        station.dispatch({"action": "place_vial", "vial_id": vial, "device": device, "position": position})
    return station


DEMO_ROWS = {
    "thermo_dionexintegrion": [{"position": "1", "sample_name": "seven anions"}],
    "agilent_1260sfc": [{"position": "D1F-A1", "sample_name": "racemate G"}],
    "shimadzu_icpms2030": [{"position": "1", "sample_type": "blank"}, {"position": "2", "sample_type": "standard",
                                                                      "standard": {"As": 10.0, "Cd": 10.0, "Pb": 10.0}},
                           {"position": "3"}],
    "elementar_varioel": [{"position": "1", "sample_type": "blank"}, {"position": "2", "sample_type": "standard",
                                                                     "standard": {"N": 8.09, "C": 41.61, "H": 4.07, "S": 18.51}},
                          {"position": "3", "sample_name": "compound A"}],
    "shimadzu_tocl": [{"position": "1", "sample_type": "standard", "standard": {"NPOC": 5.0}}, {"position": "2", "sample_name": "rinse"}],
    "biotage_extrahera": [{"position": "sample:A1"}],
}


def main(argv=None, *, description=None):
    parser = argparse.ArgumentParser(description=description or __doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manual", choices=ASSETS, help="print one instrument manual and exit")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    if args.manual:
        print(manual_text(args.manual), end="")
        return 0
    station = demo_station(args.seed)
    station.call("shimadzu_icpms2030", "set_parameters", {"isotopes": ["75As", "111Cd", "208Pb"]})
    summary = {}
    for device, rows in DEMO_ROWS.items():
        result = station.dispatch({"action": "run_sequence", "device": device, "rows": rows})
        job = result["job"]
        if device == "biotage_extrahera":
            summary[device] = {"status": job["status"], "collection": job["collection"]}
            continue
        last = job["injections"][-1]
        summary[device] = {"status": job["status"]} | {k: last[k] for k in ("c_percent", "h_percent", "n_percent", "s_percent", "npoc_mg_l")
                                                       if k in last}
        if "peaks" in last:
            summary[device]["peaks"] = [{k: p[k] for k in ("retention_time_min", "area_percent") if k in p} for p in last["peaks"]]
        if "isotopes" in last:
            summary[device]["isotopes"] = {i["isotope"]: i["concentration_ug_l"] for i in last["isotopes"]}
    station.dispatch({"action": "remove_vial", "device": "biotage_extrahera", "position": "A:A1"})
    station.dispatch({"action": "place_vial", "vial_id": "spe-out", "device": "agilent_hplc1260", "position": "1"})
    eluate = station.dispatch({"action": "run_sequence", "device": "agilent_hplc1260", "rows": [{"position": "1"}],
                               "settings": {"solvent_b": 60.0}})
    summary["agilent_hplc1260 (SPE eluate)"] = [{k: p[k] for k in ("retention_time_min", "area_mau_s")}
                                                for p in eluate["job"]["injections"][0]["peaks"]]
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0
