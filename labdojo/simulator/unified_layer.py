"""One entry point to the instrument layer and the instrument manual of every simulated device.

The project has three kinds of workcells, and each already speaks the same SiLA 2 instrument layer (the error
classes of device_commands.py, call(device, command, arguments), describe(), manual(device)):

    BenchmarkSession            the task workcells: device_commands.InstrumentLayer (instrument_assets.toml and the
                                task plugin's CATALOG)
    ProteinPipeline             the SEC, BLI and nanoDSF carrier workcell: device_commands.CarrierLayer
    workstation batches         the 42 stations of station_catalog.py (analytical, analytical extra, biophysics,
                                cell and bead, compound management, physchem, synthesis): each batch module's own
                                layer over its own cell

layer_for(cell) returns the layer of any of them, station_layer(module) builds a batch's workcell with every station
and returns its layer, and asset_manual(asset) gives the manual of any asset id in one normalized form (purpose,
principle, commands, settings, returns, errors), from the same schema the layer of that asset uses. Batch stations
keep their own catalogue files and manuals (station_catalog.py); nothing is added to instrument_assets.toml.
tests/validate_instrument_manual.py checks that every catalogued asset has a manual and that each batch layer offers
exactly the commands its manual lists.
"""

from importlib import import_module

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator import station_catalog


# How each batch module builds a workcell holding all of its stations, and the layer over it.
def _demo_station(module, seed):
    station = module.demo_station(seed)
    return station, {device: device for device in station.devices}


def _cell_with_stations(module, seed, cell_type, layer_type):
    cell = getattr(module, cell_type)(seed=seed)
    for key in module.STATIONS:
        cell.add_station(key)
    return getattr(module, layer_type)(cell), {device: station.KEY for device, station in cell.stations.items()}


def _compound_cell(module, seed):
    cell = module.CompoundManagementCell(seed=seed)
    for asset in module.ASSETS:
        cell.add_device(asset, asset)
    return module.StationLayer(cell), {device: obj.key for device, obj in cell.devices.items()}


def _preview_builder(module, seed):
    return module.preview_layer(seed)


_SBS_PLATE_CATALOG = ROOT / "sbs_plate_assets.toml"

STATION_BUILDERS = {
    "labdojo.simulator.analytical_station": _demo_station,
    "labdojo.simulator.analytical_extra_devices": _demo_station,
    "labdojo.simulator.biophysics_devices": _demo_station,
    "labdojo.simulator.cell_bead_devices":
        lambda module, seed: _cell_with_stations(module, seed, "CellBeadCell", "StationLayer"),
    "labdojo.simulator.physchem_devices":
        lambda module, seed: _cell_with_stations(module, seed, "PhyschemCell", "StationLayer"),
    "labdojo.simulator.synthesis_devices":
        lambda module, seed: _cell_with_stations(module, seed, "SynthesisCell", "SynthesisLayer"),
    "labdojo.simulator.compound_management_devices": _compound_cell,
    # Display-only transport assets (transport_assets.toml): a read-only preview layer that answers get_status.
    "labdojo.simulator.transport_devices": lambda module, seed: module.preview_layer(seed),
    "labdojo.simulator.dna_chain_devices": lambda module, seed: module.preview_layer(seed),
    **(
        {"labdojo.simulator.sbs_plate_devices": _preview_builder}
        if _SBS_PLATE_CATALOG.is_file()
        else {}
    ),
    "labdojo.simulator.simready_sbs_stations": lambda module, seed: module.station_layer(seed),
}

_STAGED_STATION_BUILDERS = {
    "labdojo.simulator.sbs_plate_devices": _preview_builder,
}


def station_layer(module, seed=0):
    """(layer, {device ID: asset}) of a workstation batch with every one of its stations."""
    module = import_module(module) if isinstance(module, str) else module
    builder = STATION_BUILDERS.get(module.__name__) or _STAGED_STATION_BUILDERS.get(module.__name__)
    if builder is None:
        raise ValueError(f"no workcell builder for the station batch {module.__name__}")
    return builder(module, seed)


def layer_for(cell):
    """The instrument layer of a task session, the protein pipeline or a batch layer (returned unchanged)."""
    from labdojo.simulator.protein_pipeline import ProteinPipeline

    if hasattr(cell, "workcell") and hasattr(cell, "task"):
        return dc.InstrumentLayer(cell)
    if isinstance(cell, ProteinPipeline):
        return cell.layer
    if callable(getattr(cell, "call", None)) and callable(getattr(cell, "describe", None)):
        return cell
    raise TypeError(f"no instrument layer for {type(cell).__name__}")


# ---------------------------------------------------------------- one manual form for every asset

def catalog_assets():
    """Every asset id with a manual: instrument_assets.toml entries with commands, the task plugins' stations and
    the workstation batches."""
    from labdojo.task_registry import task_plugins

    plugins = {key for plugin in task_plugins().values() for key in getattr(plugin, "CATALOG", {})}
    return sorted(set(dc.ASSETS) | plugins | station_catalog.manual_assets())


def asset_manual(asset):
    """The manual of one asset in the common form: purpose, principle, commands, settings, returns, errors, and the
    batch's own fields (operation, positions, preconditions) where it has them."""
    module = station_catalog.manual_module(asset)
    if module is not None:
        raw = module.manual(asset)
        returns = raw.get("returns") or raw.get("results") or {"job_record": raw.get("job_record", {})}
        return {"asset": asset, "batch": module.__name__.rsplit(".", 1)[-1], "purpose": raw["purpose"],
                "principle": raw["principle"], "commands": raw["commands"], "settings": raw.get("settings", {}),
                "returns": returns, "errors": raw.get("errors", {}),
                **{key: raw[key] for key in ("operation", "positions", "preconditions", "protocol_actions") if key in raw}}
    from labdojo.simulator.instrument_manual import catalog_manual

    return catalog_manual(asset)
