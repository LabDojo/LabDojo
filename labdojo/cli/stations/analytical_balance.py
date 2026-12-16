"""分析天平虚拟空载占位与状态只读查询适配器。

仅在布局实例 [devices.<id>] 显式设置 cli_enabled = true 时通过 OPT_IN_STATIONS 启用；
未设置或为 false 时不在 STATIONS 登记，会话启动按未支持资产拒绝。
"""

from .common import Station


_ASSET = "analytical_balance"
_DISPLAY_NAME = "分析天平"
_EMPTY_STATUS = "This asset is available for virtual empty-load placeholder queries."
_MANUAL_PURPOSE = (
    "Virtual empty-load placeholder for an analytical balance; "
    "provides read-only catalog description and status queries only."
)
_MANUAL_PRINCIPLE = (
    "Display-only catalog placeholder with no weighing, taring, dosing, "
    "calibration, or physical hardware execution enabled."
)


def _catalog_entry():
    return {
        "label": _DISPLAY_NAME,
        "implementation": "catalog_only",
        "states": ["preview"],
        "initial_state": "preview",
        "capabilities": [],
        "parameters": {},
        "ports": {},
        "view": {"display_name": _DISPLAY_NAME},
        "manual": {
            "purpose": _MANUAL_PURPOSE,
            "principle": _MANUAL_PRINCIPLE,
        },
    }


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
    catalog_entry=_catalog_entry,
    public_state=_public_state,
)
