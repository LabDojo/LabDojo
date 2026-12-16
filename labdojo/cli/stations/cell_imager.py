"""细胞成像工作站的载物台和测量接口。"""

from dataclasses import dataclass

from .common import Station, StationAction, access_actions, require_access


_ASSET = "cell_imager"
_PRECONDITIONS = ("plate seated at this device, device idle, and tray closed. "
                  "Select distinct wells. The job cannot be cancelled.")
_FIELDS = {
    "well": {"description": "well position"},
    "confluence": {"unit": "1", "description": "estimated fraction of the field covered by attached cells"},
    "apparent_count": {"unit": "cells", "description": "apparent count per well extrapolated from the field"},
    "count_saturated": {"description": "whether the unrounded count estimate reaches or exceeds the simulated counting ceiling"},
}


@dataclass
class ImagerStage:
    cell: object
    tray_open: bool = False


def _configure(device, _layout, workflow, config):
    from labdojo.simulator import sample_state

    initial_wells = workflow["initial_wells"]
    for well, population in config.get("cells_by_well", {}).items():
        if well not in initial_wells:
            raise ValueError(f"{device}: cells_by_well references unknown well {well} not in initial_wells")
        initial = initial_wells[well]
        cells = sample_state.cell_population(batch_seed=workflow["seed"], **population)
        initial["components"] = initial.get("components", {}) | {sample_state.CELLS: cells}


def _setup(session, _device):
    return ImagerStage(session.workcell)


def _evaluator_state(stage):
    from labdojo.simulator import sample_state, sample_types

    return {"adherent_counts": {
        name: sum(sample_state.amount(well, cells) * sample_state.property_of(well, cells, "adherent_fraction")
                  for cells in (sample_state.CELLS, sample_types.CELLS))
        for name, well in sorted(stage.cell.plate.wells.items())
    }}


def _public_state(stage):
    return {"tray_open": stage.tray_open}


def _open_tray(session, device, _values):
    session.station_object(device).tray_open = True


def _close_tray(session, device, _values):
    session.station_object(device).tray_open = False


def _manual(catalog):
    manual = catalog[_ASSET]["manual"]
    return manual | {
        "principle": (manual["principle"] + " The simulation only records exposure time and focal height. "
                      "These settings have no effect and are unavailable in the CLI."),
    }


def _arguments(_device, _parameters, _plate):
    from labdojo.simulator.device_commands import START_COMMANDS

    return START_COMMANDS[_ASSET]["capture"].arguments


def _require_closed_tray(view, _values, _checks):
    require_access(view, "tray", False, f"call {view['device']} close_tray")


def _start(device_obj, values, _settings):
    return device_obj.start_capture(tuple(values["wells"]))


def _result(record, _elapsed_s):
    rows = record.get("result", {}).get("measurements")
    if rows is None:
        return {}
    return {"measurements": [{key: row[key] for key in _FIELDS} for row in rows]}


STATION = Station(
    _ASSET, access="tray", explicit_only=True, settings=(), manual=_manual, configure=_configure,
    setup=_setup, public_state=_public_state, evaluator_state=_evaluator_state,
    actions={
        **access_actions("tray", apply_open=_open_tray, apply_close=_close_tray),
        "capture": StationAction(
            name="capture", description="image one field per well and estimate confluence and cell count",
            synchronous=False, kernel_action="capture_cells", measurement=True, budget=("reads",),
            arguments=_arguments, require=_require_closed_tray, start=_start, result=_result,
            preconditions=_PRECONDITIONS,
            returns={"measurements": {"description": "per-well results in selection order"},
                     **{f"measurements[].{key}": spec for key, spec in _FIELDS.items()}},
        ),
    },
)
