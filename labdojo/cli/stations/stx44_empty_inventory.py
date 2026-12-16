"""LiCONiC StoreX STX44 (DC2SA / DFSA) 虚拟空载库存与槽位只读查询适配器。

仅在布局实例 [devices.<id>] 显式设置 cli_enabled = true 时生效；
未设置或为 false 时保持 dna_chain_query.py 在 STATIONS 中的原预览登记不变。
"""

from functools import partial

from labdojo.simulator import dna_chain_devices
from labdojo.simulator.device_commands import arg

from . import register
from .common import Station, StationAction


STOREX_ASSETS = ("liconic_stx44_dc2sa", "liconic_stx44_dfsa")
SYNTHETIC_SLOTS = tuple(f"S{rack}{level:02d}" for rack in ("A", "B") for level in range(1, 23))

_EMPTY_STATUS = "This asset is available for virtual empty-load inventory and slot queries."


def _public_state(_obj):
    return {
        "state": "preview",
        "display_only": True,
        "status": _EMPTY_STATUS,
        "plate_slot": None,
        "occupied_slots": [],
        "reserved_slots": [],
    }


def _slot_arguments(_device, _parameters, _plate):
    return {
        "slot": arg(
            "string",
            "Synthetic storage slot ID (SA01..SA22 or SB01..SB22).",
            enum=list(SYNTHETIC_SLOTS),
        ),
    }


def _zero_costs(_values):
    return {}


def _apply_query_slot(_session, _device, values):
    return {
        "slot": values["slot"],
        "plate": None,
        "state": "empty",
    }


_QUERY_SLOT = StationAction(
    name="query_slot",
    description="Query the virtual empty-load status of a synthetic storage slot.",
    synchronous=True,
    needs_plate=False,
    allow_faulted=False,
    arguments=_slot_arguments,
    costs=_zero_costs,
    duration=None,
    apply=_apply_query_slot,
    preconditions="Opt-in empty-load query mode enabled via cli_enabled = true.",
    returns={
        "slot": {"description": "queried synthetic storage slot ID"},
        "plate": {"description": "plate ID seated in this slot, always null in empty-load mode"},
        "state": {"description": "slot occupancy state, always empty in empty-load mode"},
    },
)


for _asset in STOREX_ASSETS:
    register(Station(
        _asset,
        actions={"query_slot": _QUERY_SLOT},
        explicit_only=False,
        layout_opt_in=True,
        settings=(),
        recoverable=False,
        catalog_entry=partial(dna_chain_devices.catalog_entry, _asset),
        public_state=_public_state,
    ))
