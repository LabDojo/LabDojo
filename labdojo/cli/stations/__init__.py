"""阶段 2 设备适配器注册表：资产类型到 Station。

本目录下每个模块导出 STATION（一个 Station），包导入时自动扫描并经 register 登记，
接入新资产只需新增模块文件，不改本文件。第一批已知的新资产在模块还没写时先登记
一个没有动作的占位，布局里可以放这台设备，板可以搬进搬出。第二批的四台目录设备同样先登记
占位，供 cli/layouts/wash_shake_workcell.toml 和 nucleic_workcell.toml 加载。接口说明见 common.py。
"""

from importlib import import_module
from pkgutil import iter_modules

from .common import Station, StationAction


# 第一批的新资产。模块还没写时登记占位。
_PLACEHOLDER_ASSETS = ("plate_sealer", "plate_peeler", "centrifuge", "plate_incubator")
# 第二批的目录设备（加热摇床、洗板机、微量紫外、qPCR）。适配器模块写好后自动覆盖这些占位。
_PLACEHOLDER_ASSETS += ("incubated_shaker", "plate_washer", "microvolume_uv", "qpcr_cycler")

STATIONS = {}
OPT_IN_STATIONS = {}
OPT_IN_MODES = {}


def register(station, *, mode=None):
    """按资产登记 Station。命名模式有独立的显式启用表。"""
    if not isinstance(station, Station):
        raise TypeError("register expects a Station")
    if mode is not None:
        if not isinstance(mode, str) or not mode.strip():
            raise ValueError("CLI station mode must be a nonempty string")
        if station.layout_opt_in is not True:
            raise ValueError("A named CLI station mode requires layout_opt_in=True")
        OPT_IN_MODES[station.asset, mode.strip()] = station
        return station
    registry = OPT_IN_STATIONS if station.layout_opt_in else STATIONS
    registry[station.asset] = station
    return station


for _asset in _PLACEHOLDER_ASSETS:
    register(Station(_asset, settings=()))
for _info in sorted(iter_modules(__path__), key=lambda item: item.name):
    if _info.name != "common" and not _info.name.startswith("_") and _info.name.isidentifier():
        _station = getattr(import_module(f"{__name__}.{_info.name}"), "STATION", None)
        if _station is not None:
            register(_station)


def registered_for(asset, *, opt_in=False, mode=None):
    """查找资产默认登记或布局显式启用的可执行登记。"""
    if mode is not None:
        return OPT_IN_MODES.get((asset, mode.strip())) if opt_in and isinstance(mode, str) else None
    return (OPT_IN_STATIONS if opt_in else STATIONS).get(asset)


def station_for(asset, access, *, opt_in=False, mode=None):
    """本场景下生效的登记，access 是场景的搬板模式。"""
    station = registered_for(asset, opt_in=opt_in, mode=mode)
    if station is None or (station.explicit_only and access != "explicit"):
        return None
    return station


def lookup(asset, name):
    """资产的某个动作登记，没有则为 None。调用方已按场景过滤过动作表。"""
    station = STATIONS.get(asset)
    return station.actions.get(name) if station is not None else None
