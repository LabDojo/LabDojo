"""加热摇床的开关罩和 shake 作业。接口说明见 common.py。"""

from labdojo.simulator.device_commands import START_COMMANDS

from .common import Station, StationAction, access_actions, require_access, require_setting


_START = START_COMMANDS["incubated_shaker"]["shake"]


def _arguments(device, parameters, plate):
    return _START.arguments


def _settings_specs(specs, parameters, specifications):
    floor = max(parameters["min_temperature_c"],
                parameters["ambient_temperature_c"] + parameters["min_above_ambient_c"])
    specs["temperature"]["minimum"] = max(specs["temperature"]["minimum"], floor)
    return specs


def _require(view, values, checks):
    device = view["device"]
    require_access(view, "hood", False, f"call {device} close_hood first")
    require_setting(view, "temperature", "Heated shaking requires a temperature", f"set {device} --temperature VALUE")


def _start(device_obj, values, settings):
    return device_obj.shake(values["speed"], values["duration"], settings["temperature"])


def _result(record, elapsed_s):
    if elapsed_s is None:
        return {}
    result = {"shaken_s": elapsed_s}
    warning = record.get("result", {}).get("warning")
    # cli_cancel uses this projection too. Its contract only lists the partial duration.
    if record["status"] != "stopped" and warning == "setpoint_below_ambient":
        result["warning"] = warning
    return result


STATION = Station("incubated_shaker", access="hood", settings_specs=_settings_specs, actions={
    **access_actions("hood"),
    "shake": StationAction(
        name="shake", description=_START.description, synchronous=False, kernel_action="shake_plate",
        arguments=_arguments, require=_require, start=_start, cancel="stop_shake", partial="shaken_s",
        duration=lambda values: values["duration"], result=_result,
        preconditions=("plate seated at this device, device idle, hood closed. Set temperature first. "
                       "cancel stops early and keeps the time so far."),
        returns={
            "shaken_s": {"description": "actual time shaken once terminal", "unit": "s"},
            "warning": {"description": "setpoint_below_ambient when the setpoint is below room temperature on completion"},
        }),
})
