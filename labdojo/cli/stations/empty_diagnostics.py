"""Opt-in diagnostics for empty, isolated simulator instances."""

from dataclasses import dataclass
from functools import partial

from . import register
from .batch_query_only import _QUERY_ONLY_ENTRIES, _catalog_entry
from .common import Station, StationAction, reject
from .gridion_empty import STATION as GRIDION_QUERY


_MODE = "empty_diagnostics"
_READY = "idle"
_COMPLETE = "diagnostic_complete"


@dataclass
class DiagnosticState:
    state: str = _READY


def _isolation_issue(device, ports, routes):
    if any(port.get("device") == device for port in ports.values()):
        return f"Empty diagnostics cannot bind a labware port to {device}"
    if any(route["mover"] == device for route in routes):
        return f"Empty diagnostics cannot bind a transport route to {device}"
    return None


def _setup(session, device):
    cell = session.workcell
    if issue := _isolation_issue(device, cell.ports, cell.routes.values()):
        raise ValueError(issue)
    return DiagnosticState()


def _public_state(diagnostics):
    return {"state": diagnostics.state}


def _transition(name, description, before, after, problem, fix):
    def require(view, _values, _checks):
        if issue := _isolation_issue(view["device"], view["ports"], view["routes"]):
            reject("CommandRejected", issue, "use an isolated diagnostic instance")
        if view["state"]["state"] != before:
            reject("CommandRejected", problem, fix)

    def apply(session, device, _values):
        session.station_object(device).state = after

    def project(view, _values, _checks):
        view["state"]["state"] = after

    return StationAction(
        name=name, description=description, synchronous=True, needs_plate=False,
        require=require, apply=apply, project=project, returns_state=("state",),
        preconditions=f"empty diagnostics mode, no active job, and state {before}",
        returns={"state": {"description": "simulator diagnostic state after the action"}},
    )


_RUN = _transition(
    "run_self_check", "Run the simulator's empty-instance self-check.",
    _READY, _COMPLETE, "A simulator self-check result already exists.",
    "clear the self-check result before running another check",
)
_CLEAR = _transition(
    "clear_self_check", "Clear the stored simulator self-check result.",
    _COMPLETE, _READY, "There is no simulator self-check result to clear.",
    "run the self-check to create a result",
)
_ACTIONS = {action.name: action for action in (_RUN, _CLEAR)}


def _diagnostics_catalog(base_catalog):
    entry = base_catalog()
    return entry | {
        "states": [_READY, _COMPLETE],
        "initial_state": _READY,
        "manual": entry["manual"] | {
            "principle": "Checks the isolated, empty simulator instance and retains its diagnostic state.",
        },
    }


def _register(asset, base_catalog):
    register(Station(
        asset,
        actions=_ACTIONS,
        layout_opt_in=True,
        settings=(),
        recoverable=False,
        catalog_entry=partial(_diagnostics_catalog, base_catalog),
        setup=_setup,
        public_state=_public_state,
        instance_actions=tuple(_ACTIONS),
    ), mode=_MODE)


for _group, _asset in _QUERY_ONLY_ENTRIES:
    _register(_asset, partial(_catalog_entry, _group, _asset))

_register(GRIDION_QUERY.asset, GRIDION_QUERY.catalog_entry)
