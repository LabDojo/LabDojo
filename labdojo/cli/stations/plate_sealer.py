"""封膜机：seal 作业。接口说明见 common.py。

温度可以随动作给，也可以取 temperature 设置，两者都没有时报 SettingRequired。
作业时长是压合时间加内核的装卸时间，由内核决定。封膜质量是隐藏量，
公开结果只取内核的公开封膜状态（sealed 或 none）。
"""

from labdojo.simulator.device_commands import START_COMMANDS

from .common import Station, StationAction, mark_seal_unknown, require_seal, require_setting


_START = START_COMMANDS["plate_sealer"]["seal"]


def _arguments(device, parameters, plate):
    return _START.arguments


def _require(view, values, checks):
    require_seal(view, False, checks, "The plate is already sealed", "peel the plate before sealing it again")
    if "temperature" not in values:
        require_setting(view, "temperature", "Sealing requires a platen temperature",
                        f"set {view['device']} --temperature VALUE or pass --temperature")


def _start(device_obj, values, settings):
    temperature = values["temperature"] if "temperature" in values else settings["temperature"]
    return device_obj.seal(temperature, values["duration"])


def _result(record, elapsed_s):
    seal = record.get("result", {}).get("seal")
    return {"seal": seal} if seal in ("sealed", "none") else {}


STATION = Station("plate_sealer", actions={"seal": StationAction(
    name="seal", description=_START.description, synchronous=False, kernel_action=_START.action,
    arguments=_arguments, require=_require, start=_start, project_end=mark_seal_unknown, result=_result,
    preconditions=("plate seated at this device, device idle, plate unsealed. Give --temperature or set it first. "
                   "A seal cannot be cancelled."),
    returns={"seal": {"description": "sealed or none as the sealer reports it, once terminal"}})})
