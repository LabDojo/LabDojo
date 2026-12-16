"""设备与动作说明书及可用命令发现（从 labdojo.cli.devices 拆出）。

本模块承载 _ACTION_OPTIONS、_GENERIC_RETURNS、_GENERIC_FAULTS、_ERROR_HELP、
_describe 与 _describe_available。为保证零循环导入并兼容既有测试对
labdojo.cli.devices.<symbol> 的 monkeypatch，所有对 devices 的引用均通过
_devices_attr / _resolve 动态解析。
"""

import sys

from labdojo.simulator.device_commands import DEFINED_ERRORS, DEVICE_ERRORS

from . import visibility
from .errors import UnsupportedAction
from .stations.common import StationAction


def _devices_attr(name):
    mod = sys.modules.get("labdojo.cli.devices")
    if mod is None:
        from . import devices as mod
    return getattr(mod, name)


def _resolve(name):
    local = globals()[name]
    mod = sys.modules.get("labdojo.cli.devices")
    if mod is not None and hasattr(mod, name):
        from_dev = getattr(mod, name)
        if from_dev is not _ORIGINALS.get(name):
            return from_dev
    return local


_ACTION_OPTIONS = {
    "read": ("get_status", "read the public device status"),
    "set": ("set_parameters", "set parameters for later actions"),
    "recover": ("recover", "reset a faulted device"),
}
_GENERIC_RETURNS = {
    "read": {"device": "device ID", "asset": "asset type", "time_s": "current simulation time",
             "state": "device operating state", "public_state": "operator-visible device fields",
             "settings": "current parameter values", "active_job": "running job or null",
             "jobs": "job handles for this device", "hardware": "public hardware specifications when available"},
    "set": {"settings": "updated parameter values", "effects": "whether each changed parameter is modelled"},
    "recover": {"state": "device state after resetting the fault"},
}
_GENERIC_FAULTS = {
    "read": ("ValidationError", "UndefinedExecutionError"),
    "set": ("ValidationError", "DeviceBusy", "BudgetExhausted", "UndefinedExecutionError"),
    "recover": ("ValidationError", "CommandRejected", "BudgetExhausted", "UndefinedExecutionError"),
}
_ERROR_HELP = {
    "ValidationError": ("A public argument is invalid.", "use the documented fields, types and limits"),
    "UndefinedExecutionError": ("An internal operation failed.", "inspect the public state before retrying"),
}


def _describe(session, device, name):
    asset = session.workcell.devices[device]["asset"]
    entry = session.catalog[asset]
    manual = entry["manual"]
    settings = {key: visibility.public_spec(spec)
                for key, spec in _devices_attr("settings_spec")(session, device).items()}
    device_actions = _devices_attr("actions")(session, device)
    station = session.station(device)
    fault_ids = entry.get("simulation", {}).get("faults", ()) if station is not None else None
    faults = {key: {"description": item["description"], "fix": item["fix"]} for key, item in DEVICE_ERRORS.items()
              if (key in fault_ids if fault_ids is not None else asset in item["assets"])}
    station_faults = ({key: {"description": item["description"], "fix": item["fix"]}
                       for key, item in station.faults.items()} if station is not None else {})
    faults.update(station_faults)
    if getattr(session, "staged_transfer", False) and asset == "liquid_handler":
        faults["dispense_interrupted"] = {
            "description": "Dispense interrupted after aspiration; inspect the loaded tip.",
            "fix": f"inspect read {device}, then call {device} resume_dispense or discard_loaded_tip",
        }
    action_options = _resolve("_ACTION_OPTIONS")
    generic_returns = _resolve("_GENERIC_RETURNS")
    generic_faults = _resolve("_GENERIC_FAULTS")
    error_help = _resolve("_ERROR_HELP")
    definitions = {}
    if name is None or name not in action_options:
        for verb, action in device_actions.items():
            old_name = "move" if verb == "move_plate" else verb
            if isinstance(action, StationAction):
                returns = {key: dict(spec) for key, spec in action.returns.items()}
            elif verb == "move_plate":
                returns = {"plate": {"description": "moved plate ID"}, "port": {"description": "final port"}}
            elif verb == "transfer":
                returns = {"transfers": {"description": "nominal completed dispenses"},
                           "tip_mounted": {"description": "tip attached"}}
            elif verb == "resume_dispense":
                returns = {"transfers": {"description": "nominal completed dispenses"},
                           "tip_mounted": {"description": "tip attached"},
                           "pending_dispense": {"description": "pending dispense after completion, or null"}}
            elif verb == "discard_loaded_tip":
                returns = {"tip_mounted": {"description": "tip attached"},
                           "pending_dispense": {"description": "pending dispense after discard, or null"}}
            else:
                returns = {key.removeprefix("result."): dict(spec)
                           for key, spec in manual["returns"][old_name].items()
                           if not key.startswith("parameters.") and key != "after_incubation_s"}
                if verb == "capture":
                    returns["rows[]"]["description"] = "one hex string per RGB8 image row"
            if asset == "plate_shaker" and verb == "shake" and session.exposes_shaker_commanded_speed():
                returns["commanded_speed_rpm"] = {"unit": "rpm", "description": "Target speed accepted for this job"}
            if not action.synchronous:
                returns = {"job": {"description": "session job handle"}, "status": {"description": "job status"},
                           "started_s": {"unit": "s", "description": "job start"},
                           "expected_finish_s": {"unit": "s", "description": "planned end"},
                           "finished_s": {"unit": "s", "description": "actual end, once terminal"},
                           **({"measurement_id": {"description": "measurement handle"}} if action.measurement else {}),
                           **returns}
            precondition = "plate seated at this device and device idle"
            if isinstance(action, StationAction):
                precondition = action.preconditions
            elif verb == "move_plate":
                precondition = "a direct route, the plate free, and source and target devices ready"
                if session.access == "explicit":
                    precondition += ". The lid, door, hood or tray of the source and target devices must be open."
            elif verb in ("read_absorbance", "read_fluorescence"):
                if _devices_attr("explicit_tray")(_devices_attr("station_action_names")(session, device)):
                    # 显式场景：托盘由 agent 自己关，不沿用"搬板后自动关"的说法。
                    precondition += (f". The reader tray must be closed: call {device} close_tray after the plate "
                                     "is on the tray. Moving the plate does not close the tray.")
                else:
                    precondition += ". The reader tray must be closed."
                if verb == "read_fluorescence":
                    precondition += " Set detector gain first."
            elif verb == "transfer":
                if getattr(session, "staged_transfer", False):
                    precondition += ". Single stock dispense only; nominal volume must fit."
                else:
                    precondition += ". Nominal volumes must fit. Tip reuse requires a mounted tip."
            elif verb == "resume_dispense":
                precondition = "plate seated at this device and an interrupted transfer with a loaded tip"
            elif verb == "discard_loaded_tip":
                precondition = "an interrupted transfer with a loaded tip"
            budget = ["actions"]
            if action.category != "actions":
                budget.append(action.category)
            if isinstance(action, StationAction):
                budget.extend(action.budget)
            elif verb == "transfer":
                budget.extend(("tips", "inventory"))
            if action.synchronous:
                budget.append("time_s")
            definitions[verb] = {
                "description": action.description if verb != "transfer" or isinstance(action, StationAction) else
                "sequential single-channel dispenses at the volume given per target",
                "arguments": {key: visibility.public_spec(spec) for key, spec in
                              _devices_attr("argument_specs")(session, device, action).items()},
                "preconditions": precondition, "synchronous": action.synchronous, "budget": budget,
                "returns": returns, "faults": faults,
            }
    strict_instance = station is not None and station.layout_opt_in and bool(station.instance_actions)
    for verb, (equivalent, description) in action_options.items():
        if strict_instance and verb == "set" and not settings:
            continue
        if verb == "recover" and not _devices_attr("recoverable")(session, device):
            if strict_instance:
                continue
            description = "report whether this pilot device has a recoverable fault. Its kernel exposes no reset."
        definitions[verb] = {"description": description, "equivalent": equivalent, "synchronous": True,
                             "arguments": settings if verb == "set" else {},
                             "preconditions": {"set": "a settable parameter and no running job", "read": "none",
                                               "recover": "device supports reset and is faulted"}[verb],
                             "budget": {"set": ["actions"] if session.pricing["set_actions"] else [], "read": [],
                                        "recover": ["recovery_attempts"]}[verb],
                             "returns": {field: {"description": details} for field, details in
                                         generic_returns[verb].items()},
                             "faults": {key: {"description": error_help.get(key, (DEFINED_ERRORS.get(key),))[0],
                                              "fix": error_help.get(key, (None, "inspect device and budget status"))[1]}
                                        for key in generic_faults[verb]}}
    if (recovery := _devices_attr("station_recovery")(session, device)) is not None:
        definitions["recover"]["faults"].update(station_faults)
        if recovery.recover_timing is not None:
            definitions["recover"]["budget"].append("time_s")
    common = {"device": device, "asset": asset}
    if name is not None:
        if name not in definitions:
            raise UnsupportedAction("Device action is unsupported", f"use describe {device} to see available actions")
        return common | {"action": name, **definitions[name]}
    if station is not None and station.manual is not None:
        manual = station.manual(session.catalog)
    principle = ("A SCARA arm picks up and seats the plate along a configured port-to-port route."
                 if asset == "plate_mover" else manual["principle"])
    return common | {"purpose": manual["purpose"], "principle": principle,
                     "ports": _devices_attr("port_names")(session, device), "actions": definitions,
                     "settings": settings, "faults": faults}


def _describe_available(session, device):
    """Discover enabled instance commands from the same registry used by dispatch."""
    settings = _devices_attr("settings_spec")(session, device)
    operations = ["read"]
    if settings:
        operations.append("set")
    if _devices_attr("recoverable")(session, device):
        operations.append("recover")
    return {
        "device": device,
        "asset": session.workcell.devices[device]["asset"],
        "call_actions": sorted(_devices_attr("actions")(session, device)),
        "operations": operations,
        "set_fields": sorted(settings),
    }


_EXPORTED_SYMBOLS = (
    "_ACTION_OPTIONS",
    "_ERROR_HELP",
    "_GENERIC_FAULTS",
    "_GENERIC_RETURNS",
    "_describe",
    "_describe_available",
)
_ORIGINALS = {name: globals()[name] for name in _EXPORTED_SYMBOLS}
