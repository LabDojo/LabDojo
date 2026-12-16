"""Oxford Nanopore GridION Mk1 虚拟空载占位与状态只读查询适配器。

仅在布局实例 [devices.<id>] 显式设置 cli_enabled = true 时通过 OPT_IN_STATIONS 启用；
未设置或为 false 时不在 STATIONS 登记，会话启动按未支持资产拒绝。
"""

from functools import partial

from labdojo.simulator import dna_chain_devices

from . import register
from .common import Station


_ASSET = "gridion_mk1"
_EMPTY_STATUS = "This asset is available for virtual empty-load placeholder queries."


def _public_state(_obj):
    return {
        "state": "preview",
        "display_only": True,
        "status": _EMPTY_STATUS,
    }


STATION = Station(
    _ASSET,
    actions={},
    explicit_only=False,
    layout_opt_in=True,
    settings=(),
    recoverable=False,
    catalog_entry=partial(dna_chain_devices.catalog_entry, _ASSET),
    public_state=_public_state,
)
