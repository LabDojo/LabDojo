"""DNA 链预览资产的 CLI 查询登记。"""

from functools import partial

from labdojo.simulator import dna_chain_devices

from . import STATIONS, register
from .common import Station


def _public_state(_obj):
    return dna_chain_devices.get_status()


for _asset in dna_chain_devices.QUERY_ASSETS:
    # 保留已登记的专用适配器，后加载的专用适配器也可以覆盖本登记。
    if _asset not in STATIONS:
        register(Station(
            _asset, settings=(), recoverable=False,
            catalog_entry=partial(dna_chain_devices.catalog_entry, _asset), public_state=_public_state,
        ))
