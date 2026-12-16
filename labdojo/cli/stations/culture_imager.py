"""Explicit tray access and per-well confluence capture."""

from labdojo.simulator.culture_devices import ASSETS, IMAGER_ASSET, imager_catalog
from labdojo.simulator.device_commands import arg

from .common import Station, StationAction, access_actions, require_access


def _open_tray(session, device, _values):
    session.device_object(device).open_tray()


def _close_tray(session, device, _values):
    session.device_object(device).close_tray()


def _require_closed_tray(view, _values, _checks):
    require_access(view, "tray", False, f"call {view['device']} close_tray")


def _result(record, _elapsed_s):
    rows = record["result"].get("measurements")
    if rows is None:
        return {}
    return {"measurements": [{"well": row["well"], "confluence": row["confluence"]} for row in rows]}


STATION = Station(
    IMAGER_ASSET, layout_opt_in=True, explicit_only=True, access="tray", settings=(),
    access_duration_s=ASSETS[IMAGER_ASSET]["access_duration_s"], catalog_entry=imager_catalog,
    actions={
        **access_actions("tray", apply_open=_open_tray, apply_close=_close_tray),
        "capture": StationAction(
            name="capture", description="Estimate confluence from one field per selected well.",
            synchronous=False, kernel_action="capture_cells", measurement=True, budget=("reads",),
            arguments=lambda device, parameters, plate: {"wells": arg("wells", "distinct wells to image")},
            require=_require_closed_tray, start=lambda obj, values, settings: obj.start_capture(values["wells"]),
            result=_result,
            preconditions="plate seated in the closed tray, device idle, and distinct wells selected",
            returns={
                "measurements": {"description": "one row per selected well, in selection order"},
                "measurements[].well": {"description": "well position"},
                "measurements[].confluence": {"unit": "1", "description": "estimated fraction covered by cells"},
            },
        ),
    },
)
