"""SBS 96 孔板原生设备的目录说明和只读预览状态。"""

from copy import deepcopy
import json
from pathlib import Path
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.device_commands import ValidationError


_MANUALS = {
    "unchained_sunscreen": (
        "在 96 孔 SBS 微孔板上自动完成高通量脂质纳米颗粒（LNP）微流控配制。",
        "经 Sunny 微流控芯片按设定总流速与水相/有机相流速比混合水相与有机相，将配制后的 LNP 收集至 96 孔板，支持管路预充与跨配方洗路。",
    ),
    "unchained_lunatic": (
        "在 96 孔 SBS 微孔板上以 2 uL 微量体系测定核酸与蛋白的 UV/Vis 吸光度与浓度。",
        "固定双光程微流控芯片（0.5 mm 标准模式或 0.7/0.1 mm 高浓度模式）消除蒸发并覆盖 0.03 至 275 OD 宽动态范围，输出 260/280 与 260/230 纯度比。",
    ),
    "unchained_stunner": (
        "在 96 孔 SBS 微孔板上以 2 uL 微量体系同步完成 UV/Vis 定量与 660 nm DLS/SLS 粒径及聚集分析。",
        "结合双光程 UV/Vis 浊度解卷积与 660 nm 动态/静态光散射，一次读取载荷浓度、Z-平均粒径、PDI 与聚集信号。",
    ),
    "unchained_aunty": (
        "在 96 孔 SBS 石英微孔板上以 8 uL 体系开展高通量蛋白热稳定性与胶体稳定性筛选。",
        "在 15 至 95 C 升温区间（0.1 至 10 C/min）每分钟同步采集全谱荧光（280/470 nm）与 660 nm SLS/DLS，测定 Tm、Tonset、Tagg、Tsize 与 kD。",
    ),
    "malvern_peaqdsc_automated": (
        "基于 6 板位温控自动进样仓开展全自动高通量毛细管差示扫描量热（DSC）测定。",
        "从 4 至 40 C 温控 96 孔 SBS 板吸取 325 uL 样品注入 130 uL 钽合金毛细管池，在 2 至 130 C 扫描测定 Tm、解折叠焓 dH、热容差 dCp 与 Tonset，并支持自动洗池。",
    ),
    "hte_96well_reactor": (
        "在 SBS 96 孔压紧密封铝块反应器内开展高通量平行有机合成与催化筛选。",
        "1 mL 玻璃反应管阵列配四螺栓压缩密封压盖与滚筒磁力搅拌，支持 -78 至 150 C（高压版 180 C）平行温控反应、主动降温及取样送检。",
    ),
}
ASSETS = tuple(_MANUALS)

_STATUS = "This asset is available for preview queries."
_STATUS_FIELDS = {
    "state": "固定为 preview，表示预览状态。",
    "display_only": "固定为 true，表示只提供目录和状态查询。",
    "status": "预览状态的文字说明。",
}
_VALIDATION_ERROR = "设备 ID、命令或参数无效。"

_CATALOG_PATH = ROOT / "sbs_plate_assets.toml"
_STAGING_PATHS = (
    ROOT / "sbs_plate_batch1_assets.toml.staging",
    ROOT / "sbs_plate_batch2_assets.toml.staging",
)
_CACHE_SIG: tuple[tuple[str, int, int], ...] | None = None
_CACHE_DATA: dict[str, dict] | None = None


def _active_catalog_paths() -> tuple[Path, ...]:
    if _CATALOG_PATH.is_file():
        return (_CATALOG_PATH,)
    return tuple(path for path in _STAGING_PATHS if path.is_file())


def _catalogue() -> dict[str, dict]:
    global _CACHE_SIG, _CACHE_DATA
    paths = _active_catalog_paths()
    if not paths:
        raise FileNotFoundError(
            f"Missing SBS plate catalogue ({_CATALOG_PATH} and staging files {_STAGING_PATHS})"
        )
    sig = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    if _CACHE_SIG == sig and _CACHE_DATA is not None:
        return _CACHE_DATA
    merged: dict[str, dict] = {}
    for path in paths:
        with path.open("rb") as source:
            instruments = tomllib.load(source).get("instruments", {})
        for key, entry in instruments.items():
            if key in merged:
                raise ValueError(f"Duplicate SBS plate asset {key!r} across catalogue files")
            merged[key] = entry
    _CACHE_SIG = sig
    _CACHE_DATA = merged
    return merged


def manual(asset: str) -> dict:
    purpose, principle = _MANUALS[asset]
    entry = _catalogue()[asset]
    return {
        "asset": asset,
        "label": entry["label"],
        "status": _STATUS,
        "purpose": purpose,
        "principle": principle,
        "operation": [entry["fidelity"]["note"], "用 get_status 查询预览状态。"],
        "preconditions": ["查询无需样品或设备设置。"],
        "positions": {},
        "settings": {},
        "commands": {
            "get_status": {
                "kind": "generic",
                "description": "查询预览状态。",
                "arguments": {},
                "returns": dict(_STATUS_FIELDS),
            }
        },
        "returns": {"get_status": dict(_STATUS_FIELDS)},
        "errors": {"ValidationError": _VALIDATION_ERROR},
    }


def manual_text(asset: str) -> str:
    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


def catalog_entry(asset: str) -> dict:
    return deepcopy(_catalogue()[asset]) | {"manual": manual(asset)}


def get_status() -> dict:
    return {"state": "preview", "display_only": True, "status": _STATUS}


class PreviewLayer:
    """SBS 96 孔板批次设备的说明和目录状态查询。"""

    def __init__(self) -> None:
        self.devices = {asset: asset for asset in ASSETS}

    def describe(self) -> dict:
        return {
            "devices": {
                device: {"asset": asset, "manual": manual(asset)}
                for device, asset in self.devices.items()
            },
            "errors": {"ValidationError": _VALIDATION_ERROR},
        }

    def call(self, device: str, command: str, arguments=None) -> dict:
        if device not in self.devices:
            raise ValidationError(
                "device",
                f"unknown device {device!r}",
                f"use one of {', '.join(self.devices)}",
            )
        if command != "get_status":
            raise ValidationError(
                "command",
                f"{device} has no command {command!r}",
                "use one of get_status",
            )
        if arguments:
            raise ValidationError("arguments", "get_status takes no arguments", "pass {}")
        return get_status()


def preview_layer(_seed: int = 0) -> tuple[PreviewLayer, dict[str, str]]:
    layer = PreviewLayer()
    return layer, dict(layer.devices)


__all__ = [
    "ASSETS",
    "PreviewLayer",
    "catalog_entry",
    "get_status",
    "manual",
    "manual_text",
    "preview_layer",
]
