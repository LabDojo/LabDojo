"""撕膜机：peel 作业。接口说明见 common.py。

撕膜固定一个通用循环，不开放 peel_set 和 adhere_code 设置，说明书取自
plate_devices.vendor_catalog。作业时长由内核决定（peel_time_s），不可取消。
公开结果只投影内核的公开封膜状态（sealed 或 none），不暴露被膜带走的液滴。
"""

from labdojo.simulator.device_commands import START_COMMANDS
from labdojo.simulator.plate_devices import vendor_catalog

from .common import Station, StationAction, mark_seal_unknown, require_seal


_START = START_COMMANDS["plate_peeler"]["peel"]


def _manual(catalog):
    entry = vendor_catalog(catalog)["plate_peeler"]["manual"]
    return {"purpose": entry["purpose"], "principle": entry["principle"]}


def _require(view, values, checks):
    require_seal(view, True, checks, "The plate has no seal to remove", "seal the plate first or skip the peel")


def _start(device_obj, values, settings):
    return device_obj.peel()


def _result(record, elapsed_s):
    seal = record.get("result", {}).get("seal")
    return {"seal": seal} if seal in ("sealed", "none") else {}


STATION = Station(
    "plate_peeler",
    actions={"peel": StationAction(
        name="peel", description=_START.description, synchronous=False, kernel_action=_START.action,
        require=_require, start=_start, project_end=mark_seal_unknown, result=_result,
        preconditions="plate seated at this device, device idle, plate sealed. A peel cannot be cancelled.",
        returns={"seal": {"description": "sealed or none as the peeler reports it, once terminal"}})},
    settings=(),
    manual=_manual,
    unseal_fix="move the plate to {device} and call {device} peel",
)
