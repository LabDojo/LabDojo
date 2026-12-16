"""合成设备登记、仪器调用层、说明书和演示。"""

import json
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator.synthesis.constants import (
    A, CONTAINER_FORMATS, OFFICIAL_STATION_ERRORS, PARAMETERS, R, RESIN, STATION_ERRORS, SUPPORT, _resolve_facade,
    oligo, peptide,
)
from labdojo.simulator.synthesis.runtime import STATIONS, SynthesisCell
from labdojo.simulator.synthesis.reactors import AsiaDiscovery, Monowave, Mya4
from labdojo.simulator.synthesis.purification import Selekt
from labdojo.simulator.synthesis.biopolymer import LibertyBlue, Oligosynt


# ---------------------------------------------------------------- registry, catalogue, instrument layer, manuals

STATIONS.update((cls.KEY, cls) for cls in (Monowave, AsiaDiscovery, Mya4, Selekt, LibertyBlue, Oligosynt))
for _cls in STATIONS.values():
    PARAMETERS.update(_cls.evidence())

ASSET_FILE = ROOT / "synthesis_assets.toml"
ASSETS = tuple(STATIONS)  # station ids of synthesis_assets.toml (station_catalog reads them)


def catalogue():
    """Panel catalogue rows of the batch 5b stations, in the shape of serve_panel.catalogue."""
    with _resolve_facade("ASSET_FILE", ASSET_FILE).open("rb") as source:
        catalog = tomllib.load(source)["instruments"]
    return [{"id": key, "label": asset["label"], "implementation": asset["implementation"],
             "fidelity": asset.get("fidelity", {}), "capabilities": asset.get("capabilities", []),
             "view": asset.get("view", {}), "specifications": asset.get("specifications", {}),
             "states": asset.get("states", []), "commands": list(asset.get("commands", {})),
             "faults": asset.get("simulation", {}).get("faults", [])} for key, asset in catalog.items()]


class SynthesisLayer(pc.StationLayer):
    """Instrument layer over a SynthesisCell (physchem_devices.StationLayer with this batch's errors and manuals)."""

    def describe(self):
        errors = dict(_resolve_facade("STATION_ERRORS", STATION_ERRORS))
        if any(station.official_ops for station in self.cell.stations.values()):
            errors |= OFFICIAL_STATION_ERRORS
        return {"time_s": self.cell.time_s,
                "devices": {device: pc.describe_station(type(station), official_ops=station.official_ops)
                            for device, station in self.cell.stations.items()},
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                           "DefinedExecutionError": errors,
                           "UndefinedExecutionError": dc.UNDEFINED_ERROR, "FrameworkError": dict(dc.FRAMEWORK_ERRORS)}}

    def manual(self, device):
        station = self.cell._station(device)
        fn = _resolve_facade("manual", manual)
        return fn(type(station), official_ops=True) if station.official_ops else fn(type(station))


def manual(asset, *, official_ops=False):
    """Agent-visible manual of a station (asset id or Station class), generated from the station schemas."""
    cls = _resolve_facade("STATIONS", STATIONS)[asset] if isinstance(asset, str) else asset

    def line(name, item):
        parts = [name, f"({item['type']}{', ' + item['unit'] if item.get('unit') else ''})"]
        if "minimum" in item or "maximum" in item:
            parts.append(f"range {item.get('minimum')} to {item.get('maximum')}")
        if "enum" in item:
            parts.append(f"one of {', '.join(map(json.dumps, item['enum']))}")
        if "default" in item:
            parts.append(f"default {json.dumps(item['default'], ensure_ascii=False)}")
        parts.append(f"- {item['description']}")
        rows = [" ".join(parts)]
        for field_name, field_spec in item.get("fields", {}).items():
            rows += ["    " + row for row in line(f"{name}[].{field_name}", field_spec)]
        return rows

    formats = _resolve_facade("CONTAINER_FORMATS", CONTAINER_FORMATS)
    tray_fields = _resolve_facade("TRAY_FIELDS", TRAY_FIELDS)
    text = {"device": cls.LABEL, "catalog_id": cls.CHEM_ID, **cls.MANUAL,
            "containers": [f"{name}: {formats[name][0]}" for name in cls.FORMATS],
            "positions": list(cls.POSITIONS)}
    cmd_table = (cls.COMMANDS | cls.OFFICIAL_OPS_COMMANDS | cls.OFFICIAL_OPS_IMMEDIATE) if official_ops else cls.COMMANDS
    text["commands"] = {verb: {"description": command["description"],
                               "arguments": [row for name, item in command["arguments"].items() for row in line(name, item)]}
                        for verb, command in cmd_table.items()}
    text["commands"].update({verb: {"description": description} for verb, description in pc.GENERIC.items()})
    setting_table = (cls.SETTINGS | cls.OFFICIAL_OPS_SETTINGS) if official_ops else cls.SETTINGS
    text["settings"] = [row for name, item in setting_table.items() for row in line(name, item)]
    text["returns"] = {f"job.{name}": description for name, description in pc.COMMON_RESULTS.items()}
    text["returns"].update({f"result.{name}": description for name, description in cls.RESULTS.items()})
    text["returns"].update({f"public_state.tray.<position>.{name}": description for name, description in tray_fields.items()})
    errors = dict(_resolve_facade("STATION_ERRORS", STATION_ERRORS))
    if official_ops:
        errors |= OFFICIAL_STATION_ERRORS
    text["errors"] = errors
    return text


TRAY_FIELDS = {"container_id": "container ID", "format": "container format", "label": "label given when it was made",
               "volume_ml": "liquid volume (mL)", "solvent": "solvent label: volume fractions of named solvents",
               "sealed": "whether the container is closed"}


def manual_text(asset):
    """The manual as plain text (the panel and the agent resource)."""
    data = _resolve_facade("manual", manual)(asset)
    lines = [f"# {data['device']} ({data['catalog_id']})", "", "## Purpose", data["purpose"], "", "## Principle",
             data["principle"], "", "## Operation", data["operation"], "", "## Preconditions"]
    lines += [f"- {row}" for row in data["preconditions"]]
    lines += ["", "## Containers and positions"] + [f"- {row}" for row in data["containers"]]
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

def reaction_mixture(cell, fmt, volume_ul, *, solvent="ethanol", a_molar=0.5, r_molar=0.55, label="reaction"):
    """A vessel with compound A and reagent R dissolved in one solvent (concentrations in mol/L)."""
    nmol_per_ul = 1.0  # 1 nmol/µL = 1 mmol/L
    return cell.new_container(fmt, {A: a_molar * 1000 * nmol_per_ul * volume_ul, R: r_molar * 1000 * nmol_per_ul * volume_ul},
                              volume_ul=volume_ul, label=label, solvent={solvent: 1.0})


def resin(cell, mass_mg=200.0, loading_mmol_g=0.5):
    return cell.new_container("lb_reaction_vessel", {RESIN: mass_mg, _resolve_facade("peptide", peptide)(0): mass_mg * loading_mmol_g * 1000.0},
                              label="resin")


def support(cell, fmt="oligo_column_6_3ml", mass_mg=1000.0, loading_umol_g=100.0):
    return cell.new_container(fmt, {SUPPORT: mass_mg, _resolve_facade("oligo", oligo)(1): mass_mg * loading_umol_g}, label="support")


def bottle(cell, fmt, volume_ml, label, solvent="acetonitrile"):
    return cell.new_container(fmt, volume_ul=volume_ml * 1000.0, label=label, solvent={solvent: 1.0})


def demo(seed=0):
    cell = _resolve_facade("SynthesisCell", SynthesisCell)(seed=seed)
    make_mixture = _resolve_facade("reaction_mixture", reaction_mixture)
    make_bottle = _resolve_facade("bottle", bottle)
    make_resin = _resolve_facade("resin", resin)
    make_support = _resolve_facade("support", support)
    for key in _resolve_facade("STATIONS", STATIONS):
        cell.add_station(key)
    out = {}
    vial = make_mixture(cell, "g10_vial", 4000.0)
    cell.load("monowave", 1, vial)
    out["monowave"] = cell.dispatch({"action": "run_experiment", "device": "monowave", "positions": [1],
                                     "settings": {"temperature": 150.0, "hold_time": 600.0}})
    crude = cell.unload("monowave", 1)
    cell.load("asia", "reservoir_a", make_bottle(cell, "asia_reservoir", 100.0, "methanol", "methanol"))
    cell.load("asia", "reservoir_b", make_bottle(cell, "asia_reservoir", 100.0, "methanol", "methanol"))
    cell.load("asia", "loop_a", cell.new_container("asia_sample_vial", {A: 2000.0}, volume_ul=2000.0, solvent={"methanol": 1.0}))
    cell.load("asia", "loop_b", cell.new_container("asia_sample_vial", {R: 2400.0}, volume_ul=2000.0, solvent={"methanol": 1.0}))
    out["asia"] = cell.dispatch({"action": "start_run", "device": "asia", "collect": "all",
                                 "settings": {"reactor_temperature": 120.0, "back_pressure": 8.0, "flow_a": 50.0,
                                              "flow_b": 50.0}})
    cell.load("mya4", 1, make_mixture(cell, "mya_vessel_50ml", 20000.0, solvent="toluene"))
    out["mya4"] = cell.dispatch({"action": "start_experiment", "device": "mya4", "zones": [
        {"zone": 1, "steps": [{"duration": 30.0, "temperature_from": 22.0, "temperature_to": 100.0, "stirring": 500.0},
                              {"duration": 240.0, "temperature_from": 100.0, "temperature_to": 100.0, "stirring": 500.0}]}]})
    cell.load("selekt", "sample", cell.dry_load(crude))
    out["selekt"] = cell.dispatch({"action": "start_run", "device": "selekt", "settings": {"uv1_wavelength": 260.0}})
    cell.load("liberty", "reaction_vessel", make_resin(cell))
    for position in ("amino_acid_X", "activator", "activator_base", "deprotection", "main_wash"):
        cell.load("liberty", position, make_bottle(cell, "lb_reagent_bottle", 500.0, position, "dmso"))
    out["liberty"] = cell.dispatch({"action": "start_synthesis", "device": "liberty", "sequence": "X" * 12, "scale": 0.1})
    cell.load("oligosynt", "column", make_support(cell))
    for position in ("monomer_N", "activator", "oxidation", "cap_a", "cap_b", "detritylation", "wash"):
        cell.load("oligosynt", position, make_bottle(cell, "oligo_reagent_bottle",
                                                    5000.0 if position == "wash" else 1000.0, position))
    out["oligosynt"] = cell.dispatch({"action": "start_synthesis", "device": "oligosynt", "length": 20, "scale": 100.0,
                                      "settings": {"uv_wavelengths": [498.0, 400.0]}})
    vial_run = out["monowave"]["result"]["vials"][0]
    return {
        "monowave": {k: vial_run[k] for k in ("status", "max_temperature_c", "max_pressure_bar", "heating_time_s")},
        "asia": {k: out["asia"]["result"][k] for k in ("residence_time_s", "collections", "pressure_stable")},
        "mya4": out["mya4"]["result"]["zones"][0]["final_reaction_c"],
        "selekt_fractions": [(f["fraction"], f["volume_ml"], f["max_uv_mau"]) for f in out["selekt"]["result"]["fractions"]],
        "liberty": {k: out["liberty"]["result"][k] for k in ("completed_residues", "duration_s")},
        "oligosynt_average_stepwise_yield": out["oligosynt"]["result"]["average_stepwise_yield_percent"],
        "time_h": round(cell.time_s / 3600.0, 3),
    }
