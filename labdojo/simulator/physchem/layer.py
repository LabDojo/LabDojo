"""Batch 4 physchem stations: STATIONS registry, StationLayer, manuals, demo, and CLI entrypoint."""

import argparse
from copy import deepcopy
import json
import sys
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator.physchem.constants import (
    AMORPHOUS, CARGO, ETHANOL, EXCIPIENT, FORM_I, IMPURITY, LIPID,
    OFFICIAL_STATION_ERRORS, PARAMETERS, SOLVENT, STATION_ERRORS, StationError, WATER,
)
from labdojo.simulator.physchem.runtime import (
    CONTAINER_FORMATS, PhyschemCell, check, public_spec, spec,
)
from labdojo.simulator.physchem.instruments_titration_thermal import (
    KarlFischerOven, MeltingPoint, OmnisTitrator, ThermoGravimetric,
)
from labdojo.simulator.physchem.instruments_solid_state import (
    PowderDiffraction, VapourSorption,
)
from labdojo.simulator.physchem.instruments_process import (
    ClimateChamber, FreezeDryer, NanoAssemblr,
)


STATIONS = {cls.KEY: cls for cls in (OmnisTitrator, KarlFischerOven, MeltingPoint, ThermoGravimetric, VapourSorption,
                                     PowderDiffraction, FreezeDryer, ClimateChamber, NanoAssemblr)}
for _cls in STATIONS.values():
    PARAMETERS.update(_cls.evidence())

# Catalogue of the stations (physchem_assets.toml, schema of instrument_assets.toml; kept out of the shared catalogue
# so that existing outputs stay byte-identical). The panel entries follow serve_panel.catalogue.
ASSET_FILE = ROOT / "physchem_assets.toml"
with ASSET_FILE.open("rb") as _file:
    CATALOG = tomllib.load(_file)["instruments"]


def catalogue():
    """Panel catalogue rows of the batch 4 stations, in the shape of serve_panel.catalogue."""
    return [{"id": key, "label": asset["label"], "implementation": asset["implementation"],
             "fidelity": asset.get("fidelity", {}), "capabilities": asset.get("capabilities", []),
             "view": asset.get("view", {}), "specifications": asset.get("specifications", {}),
             "states": asset.get("states", []), "commands": list(asset.get("commands", {})),
             "faults": asset.get("simulation", {}).get("faults", [])} for key, asset in CATALOG.items()]


# ---------------------------------------------------------------- instrument layer

GENERIC = {
    "set_parameters": "change settings of this station; they apply to later jobs",
    "get_status": "station state, loaded containers, settings and the running job",
    "get_results": "record of a finished job (argument job_id)",
    "wait": "let simulated time pass: until this station's job ends, or for duration_s",
    "cancel": "stop the running job early where the station allows it; the partial effect stays",
    "recover": "reset a faulted station",
}


class StationLayer:
    """Instrument layer over a PhyschemCell. call() raises SiLA 2 errors (device_commands classes)."""

    def __init__(self, cell):
        self.cell = cell
        self.ledger = []

    def call(self, device, command, arguments=None):
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.cell.time_s, "device": device, "command": command}
        self.ledger.append(entry)
        try:
            result = self._call(device, command, arguments)
        except dc.SilaError as error:
            entry["outcome"] = error.kind
            raise
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as error:
            entry["outcome"] = "UndefinedExecutionError"
            raise dc.UndefinedExecutionError(f"{dc.UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        return result

    def _call(self, device, command, arguments):
        station = self.cell._station(device)
        if not isinstance(arguments, dict):
            raise dc.ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        commands = list(GENERIC) + list(station.active_commands()) + list(station.active_immediate_commands())
        if command not in commands:
            raise dc.ValidationError("command", f"{device} has no command {command!r}", f"use one of {', '.join(commands)}")
        base = {"device": device, "command": command}
        if command == "set_parameters":
            if not arguments:
                raise dc.ValidationError("arguments", "set_parameters needs at least one setting",
                                         f"set one of {', '.join(station.active_settings())}")
            settings = station.set_parameters(arguments)
            return base | {"time_s": self.cell.time_s, "settings": deepcopy(settings)}
        if command == "get_status":
            self._no_arguments(arguments)
            active = station.active
            return base | {"time_s": self.cell.time_s, "asset": station.KEY, "public_state": station.public_state(),
                           "settings": deepcopy(station.settings),
                           "active_job": self._progress(station, active) if active else None,
                           "jobs": list(station.jobs)}
        if command == "get_results":
            job_id = check("job_id", spec("string", "job"), arguments.get("job_id"))
            if set(arguments) - {"job_id"}:
                raise dc.ValidationError(sorted(set(arguments) - {"job_id"})[0], "unknown argument", "give only job_id")
            record = station.jobs.get(job_id)
            if record is None:
                raise dc.FrameworkError("InvalidCommandExecutionUUID", f"no job {job_id!r} on {device}",
                                        "use a job_id returned by a start command")
            if record["status"] == "running":
                raise dc.FrameworkError("CommandExecutionNotFinished", f"{job_id} is still running",
                                        f"call wait on {device} (expected_finish_s {record['expected_finish_s']})")
            if record["status"] == "failed":
                raise StationError("JobFailed", f"{job_id} ended with {record['error']}", "call recover, then rerun",
                                   job=deepcopy(record))
            return base | {"job_id": job_id, "status": record["status"], "job": deepcopy(record)}
        if command == "wait":
            if set(arguments) - {"duration_s"}:
                raise dc.ValidationError(sorted(set(arguments) - {"duration_s"})[0], "unknown argument",
                                         "give only duration_s")
            before = self.cell.time_s
            if "duration_s" in arguments:
                duration = check("duration_s", spec("number", "time", unit="s", minimum=0.0), arguments["duration_s"])
                self.cell.advance_to(before + duration)
            else:
                if station.active is None:
                    raise StationError("NoActiveJob", f"{device} has no running job",
                                       "start a job first, or pass duration_s")
                job_id = station.active
                self.cell.advance_to(station.next_event(before, float("inf")))
                while station.active == job_id:
                    self.cell.advance_to(station.next_event(self.cell.time_s, float("inf")))
            return base | {"time_s": self.cell.time_s, "waited_s": round(self.cell.time_s - before, 6)}
        if command == "cancel":
            self._no_arguments(arguments)
            job_id = station.cancel()
            return base | {"time_s": self.cell.time_s, "job_id": job_id, "status": station.jobs[job_id]["status"]}
        if command == "recover":
            self._no_arguments(arguments)
            station.recover()
            return base | {"time_s": self.cell.time_s, "state": station.state}
        if command in station.active_immediate_commands():
            result = station.execute_immediate(command, arguments)
            return base | {"time_s": self.cell.time_s, **result}
        job_id = station.start(command, arguments, station.resolve_settings({}))
        record = station.jobs[job_id]
        return base | {"time_s": self.cell.time_s, "job_id": job_id, "status": record["status"],
                       "started_s": record["started_s"], "expected_finish_s": record["expected_finish_s"]}

    @staticmethod
    def _no_arguments(arguments):
        if arguments:
            raise dc.ValidationError(sorted(arguments)[0], "this command takes no arguments", "pass {}")

    @staticmethod
    def _progress(station, job_id):
        record = station.jobs[job_id]
        return {"job_id": job_id, "command": record["command"], "started_s": record["started_s"],
                "expected_finish_s": record["expected_finish_s"],
                "elapsed_s": round(station.cell.time_s - record["started_s"], 6)}

    # ------------------------------------------------------------- agent-visible documentation
    def describe(self):
        errors = dict(STATION_ERRORS)
        if any(station.official_ops for station in self.cell.stations.values()):
            errors |= OFFICIAL_STATION_ERRORS
        return {"time_s": self.cell.time_s,
                "devices": {device: describe_station(type(station), official_ops=station.official_ops)
                            for device, station in self.cell.stations.items()},
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors,
                           "UndefinedExecutionError": dc.UNDEFINED_ERROR, "FrameworkError": dict(dc.FRAMEWORK_ERRORS)}}

    def manual(self, device):
        station = self.cell._station(device)
        return manual(type(station), official_ops=station.official_ops)


COMMON_RESULTS = {"job_id": "job ID", "device": "station", "command": "start command", "status":
                  "running, completed, failed or cancelled", "parameters": "arguments and the full settings of the job",
                  "started_s": "start time (s)", "expected_finish_s": "planned end (s)", "finished_s": "end time (s)",
                  "error": "fault name once the job failed", "result": "the station's result (null on failure)"}


def describe_station(cls, *, official_ops=False):
    commands = {verb: {"kind": "generic", "description": text} for verb, text in GENERIC.items()}
    commands["get_results"]["arguments"] = {"job_id": {"type": "string", "description": "job_id of a start command"}}
    commands["wait"]["arguments"] = {"duration_s": {"type": "number", "unit": "s", "minimum": 0.0, "required": False,
                                                    "description": "time to let pass; without it, until the job ends"}}
    commands["cancel"]["available"] = cls.CANCEL or (official_ops and getattr(cls, "OFFICIAL_OPS_CANCEL", False))
    start_cmds = (cls.COMMANDS | cls.OFFICIAL_OPS_COMMANDS) if official_ops else cls.COMMANDS
    for verb, command in start_cmds.items():
        commands[verb] = {"kind": "start", "description": command["description"],
                          "arguments": {name: public_spec(item) | ({"enum": list(cls.POSITIONS)} if item["type"] == "positions" else {})
                                        for name, item in command["arguments"].items()}}
    if official_ops:
        for verb, command in cls.OFFICIAL_OPS_IMMEDIATE.items():
            commands[verb] = {"kind": "immediate", "description": command["description"],
                              "arguments": {name: public_spec(item) for name, item in command["arguments"].items()}}
    settings = (cls.SETTINGS | cls.OFFICIAL_OPS_SETTINGS) if official_ops else cls.SETTINGS
    return {"asset": cls.KEY, "catalog_id": cls.CHEM_ID, "label": cls.LABEL, "fidelity": dict(cls.FIDELITY),
            "positions": list(cls.POSITIONS), "containers": list(cls.FORMATS), "commands": commands,
            "settings": {name: public_spec(item) for name, item in settings.items()},
            "results": {"job": dict(COMMON_RESULTS), "result": dict(cls.RESULTS)},
            "status": dict(cls.STATUS)}


ASSETS = tuple(STATIONS)  # station ids of physchem_assets.toml (station_catalog reads them)


def manual(asset, *, official_ops=False):
    """Agent-visible manual of a station (asset id or Station class): purpose and principle, operation and
    preconditions, every command, argument, setting and returned field, generated from the same schemas the
    station validates against."""
    cls = STATIONS[asset] if isinstance(asset, str) else asset

    def line(name, item):
        parts = [name, f"({item['type']}{', ' + item['unit'] if item.get('unit') else ''})"]
        if "minimum" in item or "maximum" in item or "exclusive_maximum" in item:
            high = item.get("maximum", item.get("exclusive_maximum"))
            parts.append(f"range {item.get('minimum')} to {'below ' if 'exclusive_maximum' in item else ''}{high}")
        if "enum" in item:
            parts.append(f"one of {', '.join(map(json.dumps, item['enum']))}")
        if "default" in item:
            parts.append(f"default {json.dumps(item['default'])}")
        parts.append(f"- {item['description']}")
        rows = [" ".join(parts)]
        for field, field_spec in item.get("fields", {}).items():
            rows += ["    " + row for row in line(f"{name}[].{field}", field_spec)]
        return rows

    text = {"device": cls.LABEL, "catalog_id": cls.CHEM_ID, **cls.MANUAL,
            "containers": [f"{name}: {CONTAINER_FORMATS[name][0]}" for name in cls.FORMATS],
            "positions": list(cls.POSITIONS)}
    cmd_table = (cls.COMMANDS | cls.OFFICIAL_OPS_COMMANDS | cls.OFFICIAL_OPS_IMMEDIATE) if official_ops else cls.COMMANDS
    text["commands"] = {verb: {"description": command["description"],
                               "arguments": [row for name, item in command["arguments"].items() for row in line(name, item)]}
                        for verb, command in cmd_table.items()}
    text["commands"].update({verb: {"description": description} for verb, description in GENERIC.items()})
    setting_table = (cls.SETTINGS | cls.OFFICIAL_OPS_SETTINGS) if official_ops else cls.SETTINGS
    text["settings"] = [row for name, item in setting_table.items() for row in line(name, item)]
    text["returns"] = {f"job.{name}": description for name, description in COMMON_RESULTS.items()}
    text["returns"].update({f"result.{name}": description for name, description in cls.RESULTS.items()})
    text["returns"].update({f"public_state.{name}": description for name, description in cls.STATUS.items()})
    text["errors"] = dict(STATION_ERRORS) | (dict(OFFICIAL_STATION_ERRORS) if official_ops else {})
    return text


def manual_text(asset):
    """The manual as plain text (the panel and the agent resource)."""
    data = manual(asset)
    lines = [f"# {data['device']} ({data['catalog_id']})", "", "## Purpose", data["purpose"], "", "## Principle",
             data["principle"], "", "## Operation", data["operation"], "", "## Preconditions"]
    lines += [f"- {line}" for line in data["preconditions"]]
    lines += ["", "## Containers and positions"] + [f"- {line}" for line in data["containers"]]
    lines.append(f"- positions: {', '.join(map(str, data['positions']))}")
    lines += ["", "## Commands"]
    for verb, command in data["commands"].items():
        lines.append(f"- {verb}: {command['description']}")
        lines += [f"  - {row}" for row in command.get("arguments", [])]
    lines += ["", "## Settings (set_parameters)"] + [f"- {row}" for row in data["settings"]]
    lines += ["", "## Returned fields"] + [f"- {name}: {text}" for name, text in data["returns"].items()]
    lines += ["", "## Errors (SiLA 2 DefinedExecutionError identifiers)"]
    lines += [f"- {name}: {text}" for name, text in data["errors"].items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- demonstration

def demo_lot(cell, label="lot-1"):
    """A synthetic lot of compound A: 90 % form I, 7 % amorphous, 0.5 % impurity B, sorbed water and solvent S."""
    return cell.new_container("stock_vial", {FORM_I: 900.0, AMORPHOUS: 70.0, IMPURITY: 5.0, WATER: 4.0, SOLVENT: 3.0},
                              label=label, weighed_mg=982.0)


def _resolve_facade(name, fallback):
    facade = sys.modules.get("labdojo.simulator.physchem_devices")
    return getattr(facade, name, fallback) if facade is not None else fallback


def _resolve_physchem_cell():
    return _resolve_facade("PhyschemCell", PhyschemCell)


def demo(seed=0):
    cell = _resolve_physchem_cell()(seed=seed, environment={"temperature_c": 22.0, "relative_humidity": 0.45})
    for key in _resolve_facade("STATIONS", STATIONS):
        cell.add_station(key)
    lot = _resolve_facade("demo_lot", demo_lot)(cell)
    out = {}
    cell.load("kf", 1, cell.new_container("kf_oven_vial", label="blank"))
    cell.load("kf", 2, cell.weigh_aliquot(lot, 50.0, "kf_oven_vial"))
    out["kf"] = cell.dispatch({"action": "determine", "device": "kf", "positions": [1, 2]})
    cell.load("tga", 1, cell.weigh_aliquot(lot, 10.0, "tga_pan"))
    out["tga"] = cell.dispatch({"action": "run_sequence", "device": "tga", "positions": [1]})
    cell.load("mp70", 1, cell.weigh_aliquot(lot, 3.0, "mp_capillary"))
    out["mp70"] = cell.dispatch({"action": "start_analysis", "device": "mp70",
                                 "settings": {"start_temperature": 150, "end_temperature": 175}})
    cell.load("xrd", 1, cell.weigh_aliquot(lot, 20.0, "xrd_holder"))
    out["xrd"] = cell.dispatch({"action": "measure", "device": "xrd", "positions": [1]})
    cell.load("dvs", 1, cell.weigh_aliquot(lot, 20.0, "dvs_pan"))
    out["dvs"] = cell.dispatch({"action": "start_method", "device": "dvs",
                                "settings": {"rh_steps": [0, 40, 80, 40, 0], "max_stage_time": 120}})
    beaker = cell.weigh_aliquot(lot, 100.0, "titration_beaker")
    cell.load("omnis", 1, beaker)
    out["omnis"] = cell.dispatch({"action": "titrate", "device": "omnis", "positions": [1]})
    cell.load("kbf", 1, cell.weigh_aliquot(lot, 200.0, "stability_dish"))
    out["kbf"] = cell.dispatch({"action": "run_program", "device": "kbf",
                                "sections": [{"duration": 86400.0, "temperature": 40.0, "humidity": 75.0}]})
    for position in (1, 2):
        vial = cell.new_container("lyo_vial", {EXCIPIENT: 50.0}, volume_ul=1000.0, label="placebo")
        cell.prefreeze([vial])
        cell.load("lyo", position, vial)
    out["lyo"] = cell.dispatch({"action": "start_method", "device": "lyo"})
    cell.load("ignite", "aqueous", cell.new_container("ignite_syringe", {CARGO: 2.0}, volume_ul=3000.0))
    cell.load("ignite", "organic", cell.new_container("ignite_syringe", {LIPID: 20.0, ETHANOL: 1000.0}, volume_ul=1000.0))
    cell.load("ignite", "collection", cell.new_container("ignite_tube"))
    out["ignite"] = cell.dispatch({"action": "start_run", "device": "ignite"})
    summary = {
        "kf_water_percent": out["kf"]["result"]["samples"][1]["water_percent"],
        "kf_blank_ug": out["kf"]["result"]["samples"][0]["water_ug"],
        "tga_steps": out["tga"]["result"]["samples"][0]["steps"],
        "mp70": {k: out["mp70"]["result"]["capillaries"][0][k] for k in ("onset_c", "melting_point_c", "melting_range_c")},
        "xrd_peaks": out["xrd"]["result"]["samples"][0]["peaks"][:5],
        "dvs_isotherm": out["dvs"]["result"]["isotherm"], "dvs_class": out["dvs"]["result"]["hygroscopicity"],
        "omnis_endpoints": out["omnis"]["result"]["samples"][0]["endpoints"],
        "kbf_mkt_c": out["kbf"]["result"]["mean_kinetic_temperature_c"],
        "lyo_events": out["lyo"]["result"]["events"],
        "ignite": out["ignite"]["result"],
        "time_h": round(cell.time_s / 3600.0, 3),
    }
    return summary


def main(argv=None, *, description=None):
    parser = argparse.ArgumentParser(description=description or __doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    print(json.dumps(demo(args.seed), ensure_ascii=False, indent=2, allow_nan=False))
