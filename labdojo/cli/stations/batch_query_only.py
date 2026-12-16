"""理化和合成目录中只提供查询的设备。"""

from functools import partial

from labdojo.paths import ROOT
from labdojo.simulator.run_workcell import load_toml

from . import register
from .batch_physchem import prepare_station, public_labware, public_state
from .common import Station


def _catalog_entry(stem, asset):
    entry = load_toml(ROOT / f"{stem}_assets.toml")["instruments"][asset]
    return {
        "label": entry["label"],
        "manual": {
            "purpose": entry["label"],
            "principle": "Run commands for this instrument are deferred in this CLI release.",
        },
        "parameters": {},
        "ports": {},
        "capabilities": [],
        "view": entry["view"],
    }


_QUERY_ONLY_ENTRIES = (
    ("physchem", "ignite"),
    ("synthesis", "cem_libertyblue"),
    ("synthesis", "cytiva_oligosynt"),
)
QUERY_ONLY_ASSETS = frozenset(asset for _, asset in _QUERY_ONLY_ENTRIES)

for _stem, _asset in _QUERY_ONLY_ENTRIES:
    register(Station(
        _asset,
        settings=(),
        recoverable=False,
        catalog_entry=partial(_catalog_entry, _stem, _asset),
        prepare=prepare_station,
        public_state=public_state,
        labware=public_labware,
    ))
