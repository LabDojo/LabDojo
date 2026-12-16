"""布局显式选用 weighing 模式时接入独立分析天平。"""

from functools import partial

from labdojo.simulator.device_commands import arg

from . import register
from .common import Station, StationAction


_ASSET = "analytical_balance"
_MODE = "weighing"
_PAN_RESULT = {"labware_id": {"description": "Vial ID on the pan, or null if empty."}}
_SHIELD_RESULT = {"draft_shield_open": {"description": "Whether the draft shield is open."}}
_READING = _PAN_RESULT | {
    "gross_mg": {"unit": "mg", "description": "Displayed gross load before applying tare."},
    "tare_mg": {"unit": "mg", "description": "Stored tare offset, shown at display resolution."},
    "net_mg": {"unit": "mg", "description": "Displayed load after subtracting the stored tare."},
    "stable": {"description": "Whether the balance indicated a stable reading."},
}
_SETTINGS = {
    "antistatic": {"type": "boolean", "default": False, "effect": "modelled",
                   "description": "Enable the simulated ionizer to reduce electrostatic interference."},
}
_FAULTS = {
    "AccessOpen": {"description": "The draft shield is in the wrong position.", "fix": "check the draft shield"},
    "CarrierMissing": {"description": "The required vial is unavailable.", "fix": "check the vial ID and pan"},
    "Overload": {"description": "The load exceeds balance capacity.", "fix": "reduce the load"},
    "CalibrationFailed": {"description": "The balance reports a calibration fault.", "fix": "recover the balance"},
    "WeighingFailed": {"description": "The balance reports a weighing fault.", "fix": "recover the balance"},
}


def _model():
    from labdojo.simulator import analytical_balance_model

    return analytical_balance_model


def _catalog_entry():
    return {
        "label": "分析天平",
        "implementation": "behavior_model",
        "states": ["idle", "running", "faulted"],
        "initial_state": "idle",
        "capabilities": list(_ACTIONS),
        "parameters": {},
        "ports": {},
        "view": {"display_name": "分析天平"},
        "settings": _SETTINGS,
        "manual": {
            "purpose": "Weigh vials and transfer a requested dry powder mass into a vial on the pan.",
            "principle": "The balance measures the gross load up to 220 g at 0.01 mg resolution. "
                         "Tare stores the current indication and persists across vial exchanges. "
                         "Close the draft shield before weighing. Use the ionizer to reduce static on plastic vials.",
        },
    }


def _setup(session, device):
    session.settings[device]["antistatic"] = _SETTINGS["antistatic"]["default"]
    return _model().AnalyticalBalance(**({"containers": {}} | session.station_config(device)))


def _inspect(obj):
    return obj.inspect()


def _truth(obj):
    return {"balance": obj.truth()}


def _advance(obj, time_s):
    obj.advance_to(time_s)


def _recover(session, device):
    session.station_object(device).recover()


def _set(session, device, values):
    if "antistatic" in values:
        session.station_object(device).set_antistatic(values["antistatic"])


def _require(action, view, values, checks):
    _model().require_action(view["state"], action, source_id=values.get("source_id"))
    if action == "load_labware":
        checks.append("Verify that the requested vial is available and within balance capacity.")
    if action == "weigh_transfer":
        checks.append("Verify source availability, remaining mass, compound compatibility and balance capacity during transfer.")


def _project(action, view, values, checks):
    state = view["state"]
    if action in ("open_draft_shield", "close_draft_shield"):
        state["draft_shield_open"] = action == "open_draft_shield"
    else:
        state["labware_id"] = values.get("labware_id")


def _load_arguments(device, parameters, plate):
    return {"labware_id": arg("string", "ID of a vial at the bench.")}


def _transfer_arguments(device, parameters, plate):
    return {"source_id": arg("string", "ID of the source vial at the bench."),
            "mass_mg": arg("number", "Requested dry powder withdrawal in mg.", unit="mg", exclusive_minimum=0)}


def _validate_transfer(view, values):
    _model().validate_mass(values["mass_mg"])


def _settling_time(view, values):
    return _model().parameter("settling_s")


def _apply(action, timed, session, device, values):
    method = getattr(session.station_object(device), action)
    if timed:
        reading = method(**values, elapse=lambda seconds: session.advance_to(session.wait_target(seconds)))
        return {field: value for field, value in reading.items() if field != "drift_mg_per_min"}
    return method(**values)


def _action(name, description, preconditions, returns, *, arguments=None, timed=False, validate=None):
    return StationAction(
        name, description, preconditions=preconditions, returns=returns, arguments=arguments, validate=validate,
        synchronous=True, needs_plate=False, require=partial(_require, name), apply=partial(_apply, name, timed),
        timing=_settling_time if timed else None, project=None if timed else partial(_project, name),
        returns_state=() if timed else tuple(returns),
    )


_ACTIONS = {
    "open_draft_shield": _action("open_draft_shield", "Open the draft shield.", "balance idle", _SHIELD_RESULT),
    "close_draft_shield": _action("close_draft_shield", "Close the draft shield.", "balance idle", _SHIELD_RESULT),
    "load_labware": _action("load_labware", "Seat a vial on the weighing pan.", "shield open and pan empty",
                            _PAN_RESULT, arguments=_load_arguments),
    "unload_labware": _action("unload_labware", "Return the vial to the bench.", "shield open and vial seated",
                              _PAN_RESULT),
    "tare": _action("tare", "Store the current gross indication as tare.", "shield closed and balance idle",
                    _READING, timed=True),
    "weigh": _action("weigh", "Measure the current pan load.", "shield closed and balance idle",
                     _READING, timed=True),
    "weigh_transfer": _action("weigh_transfer", "Transfer dry powder and report the receiver's indication.",
                              "shield closed, balance idle and a separate receiver on the pan", _READING,
                              arguments=_transfer_arguments, timed=True, validate=_validate_transfer),
}


register(Station(
    _ASSET, _ACTIONS, layout_opt_in=True, explicit_only=False, settings=("antistatic",), faults=_FAULTS,
    catalog_entry=_catalog_entry, setup=_setup, public_state=_inspect, evaluator_state=_truth, advance=_advance,
    apply_settings=_set, recover=_recover,
), mode=_MODE)
