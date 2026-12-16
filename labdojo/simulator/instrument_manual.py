"""Instrument manual: what an operator of each real instrument knows, generated from the instrument-layer schema.

One manual per device of a workcell (the liquid handler, the reader, every plate device, the plate mover, task
stations and the protein instruments). It is built from the same schema the instrument layer uses
(device_commands.py: start commands, argument specs, settings, the generic fields, DEVICE_ERRORS) and from the
manual tables of instrument_assets.toml (purpose, principle, preconditions, returned fields, status fields,
limitations, sources), so the manual cannot describe a command, argument or field the layer does not have.

Agents read it in both command layers: mcp_server.py offers the read-only tool instrument_manual and the
resource labloop://workcell/instrument-manual on every task version with the manual surface
(task_versions.MANUAL_VERSIONS), also when the task offers only the protocol layer; each start command then
names the protocol step with the same meaning. The manual holds no hidden parameter, instance value or
development note: it depends only on the task (tests/validate_instrument_manual.py builds it for several seeds
and checks that it is identical, and that every command, argument, setting and returned field has an entry).

    python3 -B -m labdojo.simulator.instrument_manual --task warm_incubation [--device sealer]
"""

import argparse
from copy import deepcopy
import json

from labdojo.simulator import device_commands as dc


ABOUT = ("Instrument manual of this workcell. For every device: what it is for, how it measures or acts, its "
         "commands with their preconditions, the parameters you can set (name, unit, range, default, source), the "
         "fields each command returns with their unit and meaning, the faults it can report with a fix, and the "
         "known limits of this simulation. Commands are those of the instrument layer (describe_instruments, "
         "instrument_command), available when command_layers includes instrument; protocol_step names the protocol step "
         "that does the same where the task offers one. "
         "Settings marked recorded only are accepted and logged but change no simulated result.")
RECOVER = ("The device reports a fault (get_status state faulted). recover clears the fault without moving the "
           "plate; check what the failed job already did before starting it again.")
SYNTHETIC_NOTE = ("Synthetic station defined by this task: it stands for no real instrument, and its values are "
                  "unitless simulation quantities.")


def _source(spec, asset_source):
    """The source of a value shown to agents: a vendor citation, or the plain statement that it is a choice."""
    if spec.get("evidence") == "spec" and spec.get("source"):
        return spec["source"]
    if spec.get("evidence"):
        return "simulation choice; no vendor value checked"
    return f"instrument limits of this workcell ({asset_source})" if asset_source else "instrument limits of this workcell"


def _parameter(layer, device, name, spec, asset_source, kind):
    view = layer._spec_view(name, spec, device, static=True)
    view["kind"] = kind
    view.setdefault("unit", "-")  # dimensionless codes and switches
    view["source"] = _source(spec, asset_source)
    if "evidence" in spec:
        view["evidence"] = spec["evidence"]
    return view


def device_manual(layer, device):
    asset = layer.devices[device]
    entry = layer.catalog[asset]
    manual = entry.get("manual", {})
    purpose = manual.get("purpose", "")
    if asset == "qpcr_cycler" and hasattr(layer, "session"):
        if not layer.session.workcell.plate_devices[device].amplify_non_read_cycles:
            purpose = manual["legacy_purpose"]
    fidelity = entry.get("fidelity", {})
    asset_source = fidelity.get("source", "")
    protocol = dc.PROTOCOL in layer.layer_names()
    allowed = dc.allowed_actions(layer.session) if hasattr(layer, "session") and protocol else set()
    commands = {}
    starts = layer.start_commands(device)
    for verb in layer.commands(device):
        if verb == "analyze":  # qPCR: reanalyze stored fluorescence (no new run, no command from the budget)
            commands[verb] = {"kind": "query", "description": "reanalyze stored fluorescence without a new run",
                              "preconditions": manual.get("preconditions", {}).get(verb, ""), "uses_command": False,
                              "arguments": {name: _parameter(layer, device, name, spec, asset_source, "argument")
                                            for name, spec in dc.QPCR_ANALYSIS_ARGS.items()},
                              "returns": dc.GENERIC_FIELDS["analyze"] | {
                                  f"result.{path}": field
                                  for path, field in dc.command_returns(layer.catalog, asset, verb).items()}}
            continue
        if verb in dc.GENERIC:
            commands[verb] = {"kind": "query" if verb in ("get_status", "get_results") else verb,
                              "description": dc.GENERIC[verb], "uses_command": False,
                              "arguments": deepcopy(dc.GENERIC_ARGUMENTS.get(verb, {})),
                              "returns": f"generic_returns.{verb}"}
            continue
        start = starts[verb]
        commands[verb] = {
            "kind": "start", "description": start.description,
            "preconditions": manual.get("preconditions", {}).get(verb, RECOVER if verb == "recover" else ""),
            "uses_command": layer.uses_command, "synchronous": start.synchronous,
            "vendor_equivalent": start.plr,
            "arguments": {name: _parameter(layer, device, name, spec, asset_source, "argument")
                          for name, spec in start.arguments.items()},
            "returns": dc.command_returns(layer.catalog, asset, verb),
        }
        step = start.action if start.runner != "recover" else "recover_device"
        if step in allowed:
            commands[verb]["protocol_step"] = step
    settings = {name: _parameter(layer, device, name, spec, asset_source, "setting")
                for name, spec in layer.settings_spec(device).items()}
    out = {
        "asset": asset, "label": entry["label"],
        "model": entry.get("view", {}).get("display_name", entry["label"]),
        "purpose": purpose, "principle": manual.get("principle", ""),
        "commands": commands, "settings": settings,
        "recorded_only": sorted(name for name, spec in layer.settings_spec(device).items()
                                if spec["effect"] != dc.MODELLED),
        "status_fields": dc.STATUS_FIELDS | deepcopy(manual.get("status", {})),
        "job_record": deepcopy(dc.JOB_FIELDS),
        "faults": {name: {"description": dc.DEVICE_ERRORS[name]["description"], "fix": dc.DEVICE_ERRORS[name]["fix"]}
                   for name in dc.device_faults(asset)},
        "limitations": list(manual.get("limitations", [])),
        "fidelity_note": fidelity.get("note", ""),
        "sources": list(dict.fromkeys([*manual.get("sources", []), *([asset_source] if asset_source else [])])),
    }
    if asset in dc.PLUGIN_ASSETS:
        out["synthetic"] = True
        out["limitations"] = [SYNTHETIC_NOTE, *out["limitations"]]
    return out


def build(layer, device=None):
    """The manual of every device of the layer's workcell, or of one device."""
    names = list(layer.devices) if device is None else [device]
    unknown = [name for name in names if name not in layer.devices]
    if unknown:
        raise dc.ValidationError("device", f"unknown device {unknown[0]!r}", f"use one of {', '.join(layer.devices)}")
    return {
        "about": ABOUT,
        "devices": {name: device_manual(layer, name) for name in names},
        "command_layers": layer.layer_names(),
        "start_response": deepcopy(dc.START_FIELDS),
        "generic_returns": deepcopy(dc.GENERIC_FIELDS),
        "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                   "DefinedExecutionError": {name: text for name, text in dc.LEGACY_DEFINED_ERRORS.items()
                                             if name != "JobFailed"},
                   "FrameworkError": dict(dc.FRAMEWORK_ERRORS), "UndefinedExecutionError": dc.UNDEFINED_ERROR},
    }


class _CatalogLayer:
    """A task-independent view of one catalogued asset (instrument_assets.toml or a task plugin's CATALOG): the
    ranges are the catalogue's parameters, task-defined choices are left open. Used for catalog_manual."""

    uses_command = True
    legacy = False

    def __init__(self, asset):
        from labdojo.task_registry import task_plugins

        self.catalog = dict(dc.CATALOG)
        for plugin in task_plugins().values():
            self.catalog |= getattr(plugin, "CATALOG", {})
        self.devices = {asset: asset}

    def layer_names(self):
        return [dc.PROTOCOL, dc.INSTRUMENT]

    def start_commands(self, device):
        return dict(dc.START_COMMANDS.get(self.devices[device], {}))

    def commands(self, device):
        return list(dc.GENERIC) + list(self.start_commands(device))

    def settings_spec(self, device):
        return dict(self.catalog[self.devices[device]].get("settings", {}))

    def _view(self, device, static=False):
        asset = self.devices[device]
        entry = self.catalog[asset]
        parameters, specifications = entry.get("parameters", {}), entry.get("specifications", {})

        def view(reference):
            if reference.startswith("limits."):
                return dc._limit(asset, reference, parameters)
            if reference == "rcf":
                return min(parameters["plate_rotor_max_rcf_g"], parameters["max_rcf_g"])
            if reference.startswith("plate."):
                return None  # depends on the plate of the task (describe_instruments gives it)
            section, name = reference.split(".", 1)
            return {"parameters": parameters, "specifications": specifications}[section].get(name)
        return view

    def _dynamic(self, device, spec):
        if isinstance(spec.get("enum"), str):
            spec = {key: value for key, value in spec.items() if key != "enum"} | {
                "description": spec["description"] + " (the values are defined by the task)"}
        if spec["type"] == "choices" and "choices" not in spec:
            spec = {key: value for key, value in spec.items() if key != "items"} | {"choices": {}}
        return spec

    _spec_view = dc.InstrumentLayer._spec_view
    _g_range = dc.InstrumentLayer._g_range


def catalog_manual(asset):
    """The task-independent manual of a catalogued asset, in the form of unified_layer.asset_manual."""
    layer = _CatalogLayer(asset)
    entry = device_manual(layer, asset)
    return entry | {"batch": "instrument_assets" if asset in dc.CATALOG else "task_plugin",
                    "returns": {verb: command["returns"] for verb, command in entry["commands"].items()
                                if command["kind"] == "start"} | {"job_record": entry["job_record"]},
                    "errors": entry["faults"]}


def text(manual):
    """Plain-text rendering of a manual (the MCP resource)."""
    lines = [manual["about"], ""]
    for device, entry in manual["devices"].items():
        lines.append(f"## {device}: {entry['model']} ({entry['asset']})")
        if entry.get("synthetic"):
            lines.append("Synthetic station.")
        lines += [f"Purpose: {entry['purpose']}", f"Principle: {entry['principle']}"]
        for verb, command in entry["commands"].items():
            if command["kind"] != "start":
                continue
            head = f"- {verb}" + (f" (protocol step {command['protocol_step']})" if "protocol_step" in command else "")
            lines.append(f"{head}: {command['description']}. {command['preconditions']}".rstrip())
            for name, argument in command["arguments"].items():
                lines.append(f"    {name}: {_spec_text(argument)}")
            for path, field in command["returns"].items():
                lines.append(f"    returns {path} [{field['unit']}]: {field['description']}")
        for name, setting in entry["settings"].items():
            lines.append(f"- setting {name}: {_spec_text(setting)}; {setting.get('effect', '')}")
        for name, fault in entry["faults"].items():
            lines.append(f"- fault {name}: {fault['description']} Fix: {fault['fix']}.")
        lines += [f"- limitation: {item}" for item in entry["limitations"]]
        lines += [f"Source: {source}" for source in entry["sources"]]
        lines.append("")
    lines.append("Generic commands on every device: " + "; ".join(f"{verb}: {text}" for verb, text in dc.GENERIC.items()))
    return "\n".join(lines)


def _spec_text(spec):
    parts = [spec["type"]]
    if "unit" in spec and spec["unit"] not in ("-", "1"):
        parts.append(spec["unit"])
    if "minimum" in spec or "maximum" in spec:
        parts.append(f"{spec.get('minimum', spec.get('exclusive_minimum', ''))} to {spec.get('maximum', '')}")
    if "enum" in spec:
        parts.append("one of " + ", ".join(json.dumps(value) for value in spec["enum"]))
    if "choices" in spec:
        parts.append("; ".join(f"{key}: {'|'.join(values)}" for key, values in spec["choices"].items()))
    if "items" in spec and spec["type"] == "objects":
        parts.append(f"{spec['items']} items")
    if "fields" in spec:
        fields = "; ".join(f"{key}: {_spec_text(field)}" for key, field in spec["fields"].items())
        parts.append(f"fields {{{fields}}}")
    if "default" in spec:
        parts.append(f"default {json.dumps(spec['default'])}")
    if spec.get("required") is False:
        parts.append("optional")
    return ", ".join(parts) + (f" ({spec['description']})" if spec.get("description") else "")


def main():
    from labdojo.simulator.unified_layer import asset_manual, catalog_assets
    parser = argparse.ArgumentParser(description="Show the manual for a simulated instrument.")
    parser.add_argument("asset", choices=catalog_assets())
    args = parser.parse_args()
    print(json.dumps(asset_manual(args.asset), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
