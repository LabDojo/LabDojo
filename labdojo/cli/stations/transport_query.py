"""转运展示资产的只查询登记。"""

from functools import partial

from labdojo.paths import ROOT
from labdojo.simulator import transport_devices
from labdojo.simulator.run_workcell import load_toml

from . import STATIONS, register
from .common import Station


def _catalog_entry(asset):
    entry = load_toml(ROOT / "transport_assets.toml")["instruments"][asset]
    if asset == "plate_hotel":
        return entry | {"manual": transport_devices.manual(asset)}
    return entry | {"manual": transport_devices.cli_manual(asset)}


def _hotel_preview_manual(_catalog):
    return transport_devices.manual("plate_hotel")


def _setup_arx_manual(session, _device):
    # describe 目前先读目录里的 manual。ARX 已在主目录里，
    # catalog_entry 不会覆盖它，因此只在含 ARX 的会话中补齐这个键。
    session.catalog["arx_x5"].setdefault("manual", transport_devices.cli_manual("arx_x5"))


def _public_state(_obj):
    return {"state": "preview", "display_only": True, "status": "This asset is available for preview queries."}


for _asset in (*transport_devices.ASSETS, "arx_x5"):
    # 为其他站点模块保留优先权，无论该模块在本模块之前还是之后被扫描。
    if _asset not in STATIONS:
        _is_arx = _asset == "arx_x5"
        register(Station(
            _asset,
            settings=(),
            recoverable=False,
            catalog_entry=None if _is_arx else partial(_catalog_entry, _asset),
            manual=_hotel_preview_manual if _asset == "plate_hotel" else None,
            setup=_setup_arx_manual if _is_arx else None,
            public_state=_public_state,
        ))
