"""培养箱的门操作和 incubate 作业。接口说明见 common.py。"""

from labdojo.simulator.device_commands import START_COMMANDS

from .common import Station, StationAction, access_actions, require_access, require_setting


_START = START_COMMANDS["plate_incubator"]["incubate"]


def _arguments(device, parameters, plate):
    return _START.arguments


def _require(view, values, checks):
    device = view["device"]
    require_access(view, "door", False, f"call {device} close_door first")
    require_setting(view, "temperature", "Incubation requires a temperature", f"set {device} --temperature VALUE")


def _start(device_obj, values, settings):
    return device_obj.incubate(settings["temperature"], values["duration"])


def _result(record, elapsed_s):
    if elapsed_s is None:
        return {}
    result = {"incubated_s": elapsed_s}
    warning = record.get("result", {}).get("warning")
    # cli_cancel uses this projection too. Its contract only lists the partial duration.
    if record["status"] != "stopped" and warning == "setpoint_not_held":
        result["warning"] = warning
    return result


STATION = Station("plate_incubator", access="door", actions={
    **access_actions("door"),
    "incubate": StationAction(
        name="incubate", description=_START.description, synchronous=False, kernel_action=_START.action,
        arguments=_arguments, require=_require, start=_start, cancel="stop_incubation", partial="incubated_s",
        duration=lambda values: values["duration"], result=_result,
        preconditions=("plate seated at this device, device idle, door closed. Set temperature first. "
                       "cancel stops early and keeps the time so far."),
        returns={
            "incubated_s": {"description": "actual time incubated once terminal", "unit": "s"},
            "warning": {"description": "setpoint_not_held when the setpoint could not be held on completion"},
        }),
})
