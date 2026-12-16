"""DNA 链设备的目录说明和只读预览状态。"""

from copy import deepcopy
from functools import cache
import json
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.device_commands import ValidationError


_MANUALS = {
    "mermade_192e": (
        "合成寡核苷酸的台式设备。",
        "固相合成在独立柱中进行。柱夹、试剂瓶和收集板分别承载固相、试剂和产物。",
    ),
    "agilent_5400": (
        "分析核酸片段的大小分布。",
        "毛细管电泳按片段迁移率分离样品，荧光检测产生电泳图谱。电动抽屉接收全裙边 PCR 板。",
    ),
    "qubit_flex": (
        "以荧光定量核酸等样品。",
        "检测样品与定量试剂的荧光信号，并用标准确定浓度。带盖测量腔接收专用管条。",
    ),
    "seqstudio": (
        "使用 Sanger 测序读取核酸片段。",
        "毛细管电泳分离荧光标记片段，再从信号判定碱基。弹出式进样台接收带隔膜的板或管条。",
    ),
    "gridion_mk1": (
        "使用纳米孔测序读取核酸分子。",
        "核酸通过纳米孔时改变离子电流，测序软件由电流信号推断碱基。设备使用独立的 flow cell。",
    ),
    "liconic_stx44_dc2sa": (
        "在冷藏柜中自动存取样品板。",
        "传递站经自动门接收样品板，内部 cassette 提供存放槽位。本条目的配置为 4 °C。",
    ),
    "liconic_stx44_dfsa": (
        "在冷冻柜中自动存取样品板。",
        "传递站经自动门接收样品板，内部 cassette 提供存放槽位。本条目的配置为 -20 °C。",
    ),
}
ASSETS = tuple(_MANUALS)
QUERY_ASSETS = tuple(asset for asset in ASSETS if asset != "gridion_mk1")

_STATUS = "This asset is available for preview queries."
_STATUS_FIELDS = {
    "state": "固定为 preview，表示预览状态。",
    "display_only": "固定为 true，表示只提供目录和状态查询。",
    "status": "预览状态的文字说明。",
}
_VALIDATION_ERROR = "设备 ID、命令或参数无效。"


@cache
def _catalogue():
    with (ROOT / "dna_chain_assets.toml").open("rb") as source:
        return tomllib.load(source)["instruments"]


def manual(asset):
    purpose, principle = _MANUALS[asset]
    entry = _catalogue()[asset]
    return {
        "asset": asset, "label": entry["label"], "status": _STATUS,
        "purpose": purpose, "principle": principle,
        "operation": [entry["fidelity"]["note"], "用 get_status 查询预览状态。"],
        "preconditions": ["查询无需样品或设备设置。"], "positions": {}, "settings": {},
        "commands": {"get_status": {"kind": "generic", "description": "查询预览状态。", "arguments": {},
                                    "returns": dict(_STATUS_FIELDS)}},
        "returns": {"get_status": dict(_STATUS_FIELDS)},
        "errors": {"ValidationError": _VALIDATION_ERROR},
    }


def manual_text(asset):
    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


def catalog_entry(asset):
    return deepcopy(_catalogue()[asset]) | {"manual": manual(asset)}


def get_status():
    return {"state": "preview", "display_only": True, "status": _STATUS}


class PreviewLayer:
    """批次设备的说明和目录状态查询。"""

    def __init__(self):
        self.devices = {asset: asset for asset in ASSETS}

    def describe(self):
        return {"devices": {device: {"asset": asset, "manual": manual(asset)}
                            for device, asset in self.devices.items()},
                "errors": {"ValidationError": _VALIDATION_ERROR}}

    def call(self, device, command, arguments=None):
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if command != "get_status":
            raise ValidationError("command", f"{device} has no command {command!r}", "use one of get_status")
        if arguments:
            raise ValidationError("arguments", "get_status takes no arguments", "pass {}")
        return get_status()


def preview_layer(_seed=0):
    layer = PreviewLayer()
    return layer, dict(layer.devices)
