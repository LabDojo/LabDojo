"""Stage 2 (Batch 2) official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the four Batch 2
instruments (aligned with docs/design/official_instrument_cli_plan.md Section 6):
  - ta_dsc2500 (TRIOS): open_cell_lid, close_cell_lid, equilibrate, standby,
    plus official settings purge_gas, purge_flow_ml_min, pan_type
  - metrohm_omnis (OMNIS): prime_burette, condition_electrode, calibrate_ph,
    determine_titer, cancellable runs, plus official settings stirrer_speed, electrode_id
  - biotage_extrahera (Extrahera UI): open_door, close_door, prime_head, run_cleaning
  - binder_kbf (APT.line / E7): open_door, close_door (allow_running=True, 2.0 s),
    equilibrate, plus official settings condensation_guard, door_recovery_mode
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg
from labdojo.simulator.station_protocol import DeviceFault

from .. import batch_analytical, batch_biophysics, batch_physchem
from ..batch_common import _apply_settings as _forward_settings
from ..batch_common import external_job
from .common import (
    chain_requires,
    fault_spec,
    immediate_action,
    physchem_official_apply_settings,
    physchem_official_args,
    physchem_official_settings_source,
    physchem_official_validate,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    reject_official,
    require_door_closed,
    require_door_open,
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables & constants

_DSC_OFFICIAL_FAULTS = {
    "CellLidOpen": fault_spec(
        "The DSC cell lid is open.",
        "call close_cell_lid first",
    ),
    "DeviceInStandby": fault_spec(
        "The DSC cell is in standby.",
        "call equilibrate before running a sequence",
    ),
}

_EXTRAHERA_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The Extrahera safety enclosure door is open.",
        "call close_door first",
    ),
    "DoorClosed": fault_spec(
        "The Extrahera safety enclosure door is closed.",
        "call open_door first",
    ),
}

_KBF_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The climate chamber door is open.",
        "call close_door first",
    ),
    "DoorClosed": fault_spec(
        "The climate chamber door is closed.",
        "call open_door first",
    ),
}


@cache
def _dsc_constants():
    from labdojo.simulator.biophysics import constants

    return (
        float(constants.PARAMETERS["dsc.lid_actuation_s"]["value"]),
        float(constants.PARAMETERS["lab.ambient_temperature_c"]["value"]),
    )


@cache
def _extrahera_constants():
    from labdojo.simulator.analytical_extra import constants

    return (
        float(constants.PARAMETERS["spe.door_actuation_s"]["value"]),
        float(constants.PARAMETERS["spe.unprimed_dead_ul"]["value"]),
    )


@cache
def _kbf_door_duration_s():
    from labdojo.simulator.physchem import instruments_process

    return float(instruments_process.KBF_DOOR_ACTUATION_S)


# ---------------------------------------------------------------- ta_dsc2500

def _dsc_setup(base_setup, session, device):
    obj = base_setup(session, device)
    obj.expose_dsc_v2_readout = getattr(session, "task_version", 1) >= 2
    return obj


def _dsc_public_state(obj):
    if obj is None:
        _, ambient_c = _dsc_constants()
        return preview_state(
            {"positions": {}},
            {
                "cell_lid_open": True,
                "purged": False,
                "equilibrated": False,
                "standby": False,
                "cell_temperature_c": ambient_c,
                "heat_flow_uw": None,
                "cell_purge_ml_min": 0.0,
                "base_purge_ml_min": 0.0,
            },
        )
    state = batch_biophysics.public_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    state.update({
        "cell_lid_open": bool(ops["cell_lid_open"]),
        "purged": bool(ops["purged"]),
        "equilibrated": bool(ops["equilibrated"]),
        "standby": bool(ops["standby"]),
        "cell_temperature_c": float(ops["cell_temperature_c"]),
    })
    if getattr(obj, "expose_dsc_v2_readout", False):
        state.update({
            "heat_flow_uw": ops["heat_flow_uw"],
            "cell_purge_ml_min": ops["cell_purge_ml_min"],
            "base_purge_ml_min": ops["base_purge_ml_min"],
        })
    if "cell" in ops:
        state["cell"] = ops["cell"]
    if "autosampler_origins" in ops:
        state["autosampler_origins"] = ops["autosampler_origins"]
    return state


def _dsc_lid_duration(values):
    lid_s, _ = _dsc_constants()
    return lid_s


def _dsc_lid_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {"cell_lid_open": bool(raw["cell_lid_open"])}


_dsc_open_lid_apply = partial(_dsc_lid_apply, "open_cell_lid")
_dsc_close_lid_apply = partial(_dsc_lid_apply, "close_cell_lid")


def _dsc_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return {"standby": bool(raw["standby"]), "equilibrated": bool(raw["equilibrated"])}


def _dsc_equilibrate_args(device, parameters, plate):
    return {
        "temperature": arg("number", "target equilibration temperature", unit="°C",
                           minimum=-40.0, maximum=400.0, required=False) | {"default": 25.0},
        "duration_s": arg("number", "equilibration duration", unit="s",
                          minimum=10.0, maximum=3600.0, required=False) | {"default": 120.0},
    }


def _dsc_equilibrate_result(record, elapsed_s):
    return pick(record, ("cell_temperature_c", "purged", "equilibrated", "standby"))


_dsc_require_lid_closed = require_door_closed(
    action_label="equilibrate",
    field="cell_lid_open",
    error_id="CellLidOpen",
    message="{device} cell lid is open; close it before equilibrating",
    fix="call close_cell_lid first",
)
_dsc_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate before running a sequence",
)
def _dsc_project_telemetry(base_project, updates):
    def project(view, values, checks):
        base_project(view, values, checks)
        if "heat_flow_uw" in view["state"]:
            view["state"].update(updates)
    return project


def _dsc_project_end_telemetry(base_project_end):
    def project_end(view, checks):
        base_project_end(view, checks)
        if "heat_flow_uw" in view["state"]:
            view["state"]["heat_flow_uw"] = None
            view["state"]["cell_purge_ml_min"] = None
            view["state"]["base_purge_ml_min"] = None
    return project_end


_dsc_equilibrate_project_end = _dsc_project_end_telemetry(project_end_runtime(
    ("cell_temperature_c", "purged", "equilibrated"),
    "Verify cell_temperature_c, purged, and equilibrated on {device} after equilibrate completes or is cancelled.",
    updates={"standby": False},
))


def _dsc_require_labware(loading, view, values, checks):
    state = view["state"]
    cell = state.get("cell")
    if cell is None:
        return
    position = values["position"]
    tray = state["positions"]
    seats = {"sample_cell": cell["sample_pan_id"], "reference_cell": cell["reference_pan_id"]}
    if position in seats:
        if state["state"] == "running":
            reject_official("DeviceBusy", "The DSC cell is in use.", "wait for the job to end or cancel it")
        if state["cell_lid_open"] is False:
            reject_official("CommandRejected", "The DSC cell lid is closed.", "call open_cell_lid first")
    if loading:
        pan = values["labware"]
        if pan not in tray.formats or pan in tray.values() or pan in seats.values():
            reject_official("CarrierMissing", "The requested carrier is not on the bench.",
                            "use list --kind labware and unload it first if seated")
        if seats.get(position) is not None or position in tray:
            reject_official("PositionOccupied", "The DSC position already holds a carrier.", "unload that position first")
        allowed = batch_biophysics.positions(batch_biophysics.DSC, view["device"], view["parameters"])[position]
        if tray.formats[pan] not in allowed:
            reject_official("WrongFormat", "The DSC position requires a compatible pan.", "use a pan of an accepted format")
    elif seats.get(position) is None and position not in tray:
        reject_official("CarrierMissing", "The DSC position is empty.", "name an occupied position")


def _dsc_project_load(loading, view, values, checks):
    if "cell" in view["state"]:
        batch_biophysics.project_labware("ta_dsc2500", loading, view, values)


def _dsc_require_empty_cell(view, values, checks):
    cell = view["state"].get("cell")
    if cell and (cell["sample_pan_id"] is not None or cell["reference_pan_id"] is not None):
        description = ("A seated pan occupies the DSC cell." if "autosampler_origins" in view["state"]
                       else "A manually loaded pan occupies the DSC cell.")
        reject_official("PositionOccupied", description, "unload the cell positions before running a tray sequence")


def _dsc_autosampler_args(loading, device, parameters, plate):
    from labdojo.simulator.biophysics.instruments_calorimetry import DSC_CELL_POSITIONS, DSC_TRAY_POSITIONS

    args = {"cell_position": arg("string", "DSC sample or reference seat", enum=list(DSC_CELL_POSITIONS))}
    if loading:
        args["tray_position"] = arg("string", "source slot on the 54-position pan tray", enum=list(DSC_TRAY_POSITIONS))
    return args


def _dsc_autosampler_check(view, values, checks):
    from labdojo.simulator.biophysics.instruments_calorimetry import dsc_autosampler_route

    state = view["state"]
    try:
        return dsc_autosampler_route(state, state["positions"].formats,
                                     view["parameters"]["dsc_cell_pans"], **values)
    except DeviceFault as exc:
        reject_official(exc.error_id, exc.message, exc.fix)


def _dsc_autosampler_apply(session, device, values):
    obj = session.station_object(device)
    try:
        return obj.layer.devices[obj.layer_device].autosampler_transfer(**values)
    except DeviceFault as exc:
        reject_official(exc.error_id, exc.message, exc.fix)


def _dsc_autosampler_project(view, values, checks):
    from labdojo.simulator.biophysics.instruments_calorimetry import dsc_cell_view

    source, target, pan = _dsc_autosampler_check(view, values, checks)
    state = view["state"]
    tray, cell = state["positions"], state["cell"]
    seats = {"sample_cell": cell["sample_pan_id"], "reference_cell": cell["reference_pan_id"]}
    cell_position = values["cell_position"]
    if "tray_position" in values:
        tray.pop(source)
        seats[target] = pan
    else:
        seats[source] = None
        tray[target] = pan
    state["autosampler_origins"][cell_position] = values.get("tray_position")
    state["cell"] = dsc_cell_view(seats["sample_cell"], seats["reference_cell"],
                                  view["parameters"]["dsc_cell_pans"])


def _dsc_autosampler_action(loading):
    name = "autosampler_load_pan" if loading else "autosampler_unload_pan"
    direction = (
        "seat an empty pan from a numbered tray slot in the cell" if loading
        else "return an empty pan from the cell to its recorded source tray slot"
    )
    # TA Discovery DSC Getting Started Guide Rev. C, pp. 12 to 14, 16, 20 and 54.
    # https://storage.ventipix.com/asset_manager_documents/17563/DSC_Getting_Started.pdf
    # https://www.tainstruments.com/unlocking-the-power-of-trios-a-software-guide-dsc/
    # LabDojo requires an open lid and returns to the recorded origin slot.
    return immediate_action(
        name, f"Use LabDojo autosampler seating to {direction}.",
        apply=_dsc_autosampler_apply,
        arguments=partial(_dsc_autosampler_args, loading),
        require=_dsc_autosampler_check,
        project=_dsc_autosampler_project,
        preconditions="Device idle and recovered, lid open, compatible pan declared empty, destination vacant.",
        returns={
            "labware": {"description": "ID of the transferred pan"},
            "dsc_source_position": {"description": "Tray slot or cell seat vacated by the pan"},
            "dsc_target_position": {"description": "Tray slot or cell seat occupied by the pan"},
        },
    )


def _register_dsc_official():
    base = stations.OPT_IN_STATIONS["ta_dsc2500"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_dsc_require_not_standby, _dsc_require_empty_cell, run_seq.require),
        preconditions=(
            "Device idle, recovered and not in standby; separate loaded sample and reference pans; "
            "close cell lid and equilibrate with inert purge gas for oxidation-free baselines."
        ),
    )
    for verb in ("load_labware", "unload_labware"):
        action = actions[verb]
        actions[verb] = replace(action, require=chain_requires(partial(_dsc_require_labware, verb == "load_labware"), action.require),
                                project=partial(_dsc_project_load, verb == "load_labware"))
    actions["open_cell_lid"] = immediate_action(
        "open_cell_lid",
        "Open the DSC cell lid (resets purged and equilibrated status).",
        allow_faulted=True,
        apply=_dsc_open_lid_apply,
        duration=_dsc_lid_duration,
        project=_dsc_project_telemetry(
            project_updates({"cell_lid_open": True, "purged": False, "equilibrated": False}),
            {"heat_flow_uw": None, "cell_purge_ml_min": 0.0, "base_purge_ml_min": 0.0},
        ),
        preconditions="Device idle.",
        returns={"cell_lid_open": {"description": "Whether the DSC cell lid is open"}},
    )
    actions["close_cell_lid"] = immediate_action(
        "close_cell_lid",
        "Close the DSC cell lid before purging and equilibrating.",
        allow_faulted=True,
        apply=_dsc_close_lid_apply,
        duration=_dsc_lid_duration,
        project=_dsc_project_telemetry(
            project_updates({"cell_lid_open": False}),
            {"heat_flow_uw": None, "cell_purge_ml_min": None, "base_purge_ml_min": None},
        ),
        preconditions="Device idle.",
        returns={"cell_lid_open": {"description": "Whether the DSC cell lid is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Put the DSC cell and cooler into standby (resets purge and equilibration).",
        apply=_dsc_standby_apply,
        project=_dsc_project_telemetry(
            project_updates(
                {"standby": True, "purged": False, "equilibrated": False},
                runtime_fields=("cell_temperature_c",),
                check_template="Verify cell_temperature_c returned to ambient on {device} after standby.",
            ),
            {"heat_flow_uw": None, "cell_purge_ml_min": 0.0, "base_purge_ml_min": 0.0},
        ),
        preconditions="Device idle and recovered.",
        returns={
            "standby": {"description": "Whether the DSC is in standby"},
            "equilibrated": {"description": "Whether the DSC remains equilibrated"},
        },
    )
    actions["equilibrate"] = external_job(
        "equilibrate",
        "Equilibrate the closed DSC cell at the target temperature while purging with the configured gas.",
        measurement=False,
        cancellable=True,
        arguments=_dsc_equilibrate_args,
        require=_dsc_require_lid_closed,
        result=_dsc_equilibrate_result,
        project_end=_dsc_equilibrate_project_end,
        preconditions="Device idle, recovered, and cell lid closed.",
        returns={
            "cell_temperature_c": {"description": "Cell temperature after equilibration", "unit": "°C"},
            "purged": {"description": "Whether cell atmosphere purge succeeded"},
            "equilibrated": {"description": "Whether cell reached thermal and purge equilibrium"},
            "standby": {"description": "Whether the DSC remains in standby"},
        },
    )
    station = register_official_station(
        replace(base, setup=partial(_dsc_setup, base.setup)),
        public_state=_dsc_public_state,
        faults=_DSC_OFFICIAL_FAULTS,
        actions=actions,
    )
    autosampler_actions = (_dsc_autosampler_action(True), _dsc_autosampler_action(False))
    stations.register(
        replace(
            station,
            actions=station.actions | {action.name: action for action in autosampler_actions},
            instance_actions=("open_cell_lid", "close_cell_lid", "load_labware", "unload_labware",
                              *(action.name for action in autosampler_actions), "recover"),
            instance_state_fields=("positions", "cell_lid_open", "cell", "autosampler_origins"),
        ),
        mode=batch_biophysics.DSC_AUTOSAMPLER_MODE,
    )
    return station


# ---------------------------------------------------------------- metrohm_omnis

def _omnis_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "burette_primed": False,
                "electrode_conditioned": False,
                "calibrated_ph": False,
                "titer_determined": False,
                "titer_factor": None,
                "electrode_id": "ll_unitrode_ph",
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "burette_primed": bool(raw["burette_primed"]),
        "electrode_conditioned": bool(raw["electrode_conditioned"]),
        "calibrated_ph": bool(raw["calibrated_ph"]),
        "titer_determined": bool(raw["titer_determined"]),
        "titer_factor": raw["titer_factor"],
        "electrode_id": raw["electrode_id"],
    })
    return state


def _omnis_evaluator_state(obj):
    evidence = batch_physchem.evaluator_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    evidence["station_hidden"]["preparation"] = pick(raw, (
        "burette_primed", "residual_bubble_ml", "electrode_conditioned",
        "calibrated_ph", "titer_determined",
    ))
    return evidence


_omnis_settings_source = physchem_official_settings_source("metrohm_omnis")
_omnis_apply_settings = physchem_official_apply_settings("metrohm_omnis", _forward_settings)


def _omnis_prime_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {"burette_primed": bool(raw["burette_primed"])}


def _omnis_condition_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "electrode_id": raw["electrode_id"],
        "electrode_conditioned": bool(raw["electrode_conditioned"]),
    }


def _omnis_calibrate_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "electrode_id": raw["electrode_id"],
        "buffers": list(raw["buffers"]),
        "calibrated_ph": bool(raw["calibrated_ph"]),
        "slope_percent": float(raw["slope_percent"]),
    }


def _omnis_titer_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "titer_determined": bool(raw["titer_determined"]),
        "titer_factor": raw["titer_factor"],
        "actual_concentration_mol_l": raw["actual_concentration_mol_l"],
    }


def _omnis_official_actions(base_station):
    base_actions = dict(base_station.actions)
    for verb in ("titrate", "measure"):
        if verb in base_actions:
            base_actions[verb] = replace(base_actions[verb], cancel="cancel")
    base_actions["prime_burette"] = external_job(
        "prime_burette",
        "Purge trapped air bubbles from the dosing cylinder unit and tubing.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "metrohm_omnis", "prime_burette"),
        validate=partial(physchem_official_validate, "metrohm_omnis", "prime_burette"),
        result=_omnis_prime_result,
        project_end=project_end_runtime(
            ("burette_primed",),
            "Verify burette_primed on {device} after prime_burette.",
        ),
        preconditions="Device idle and recovered. Repeat preparation after changing the cylinder.",
        returns={"burette_primed": {"description": "Whether burette preparation is complete"}},
    )
    base_actions["condition_electrode"] = external_job(
        "condition_electrode",
        "Condition the active pH glass electrode before calibration or titration.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "metrohm_omnis", "condition_electrode"),
        validate=partial(physchem_official_validate, "metrohm_omnis", "condition_electrode"),
        result=_omnis_condition_result,
        project_end=project_end_runtime(
            ("electrode_conditioned",),
            "Verify electrode_conditioned on {device} after condition_electrode.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "electrode_id": {"description": "Conditioned pH electrode identifier"},
            "electrode_conditioned": {"description": "Whether the electrode is conditioned"},
        },
    )
    base_actions["calibrate_ph"] = external_job(
        "calibrate_ph",
        "Calibrate the pH electrode zero point (E0) and slope against reference buffers.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "metrohm_omnis", "calibrate_ph"),
        validate=partial(physchem_official_validate, "metrohm_omnis", "calibrate_ph"),
        result=_omnis_calibrate_result,
        project_end=project_end_runtime(
            ("calibrated_ph",),
            "Verify calibrated_ph and electrode slope on {device} after calibrate_ph.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "electrode_id": {"description": "Calibrated pH electrode identifier"},
            "buffers": {"description": "Reference buffer pH values used"},
            "calibrated_ph": {"description": "Whether pH calibration completed"},
            "slope_percent": {"description": "Calibrated Nernst slope", "unit": "%"},
        },
    )
    base_actions["determine_titer"] = external_job(
        "determine_titer",
        "Standardize the titrant concentration against a primary standard.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "metrohm_omnis", "determine_titer"),
        validate=partial(physchem_official_validate, "metrohm_omnis", "determine_titer"),
        result=_omnis_titer_result,
        project_end=project_end_runtime(
            ("titer_determined", "titer_factor"),
            "Verify titer_determined and titer_factor on {device} after determine_titer.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "titer_determined": {"description": "Whether titrant standardization completed"},
            "titer_factor": {"description": "Measured titer factor (null if cancelled early)"},
            "actual_concentration_mol_l": {"description": "Standardized titrant molarity", "unit": "mol/L"},
        },
    )
    return base_actions


def _register_omnis_official():
    base = replace(stations.OPT_IN_STATIONS["metrohm_omnis"], evaluator_state=_omnis_evaluator_state)
    return register_official_station(
        base,
        public_state=_omnis_public_state,
        faults={},
        settings_source=_omnis_settings_source,
        apply_settings=_omnis_apply_settings,
        actions=batch_physchem.DeferredActions(partial(_omnis_official_actions, base)),
    )


# ---------------------------------------------------------------- biotage_extrahera

_EXTRAHERA_PREPARATION_FIELDS = ("door_open", "head_primed")
_EXTRAHERA_PRIVATE_VOLUME = "unprimed_dead_ul"
_EXTRAHERA_PRIVATE_FIELDS = ("dirty", _EXTRAHERA_PRIVATE_VOLUME)


def _extrahera_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = dict.fromkeys(_EXTRAHERA_PREPARATION_FIELDS, False)
        if legacy:
            defaults["dirty"] = False
            _, defaults[_EXTRAHERA_PRIVATE_VOLUME] = _extrahera_constants()
        return preview_state({"positions": {}}, defaults)
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update(pick(ops, _EXTRAHERA_PREPARATION_FIELDS))
    if legacy:
        state.update(pick(ops, _EXTRAHERA_PRIVATE_FIELDS))
    return state


def _extrahera_evaluator_state(obj):
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    return batch_analytical.evaluator_state(obj) | {
        "station_hidden": {
            "preparation": pick(ops, (*_EXTRAHERA_PREPARATION_FIELDS, *_EXTRAHERA_PRIVATE_FIELDS)),
        },
    }


def _extrahera_door_duration(values):
    door_s, _ = _extrahera_constants()
    return door_s


def _extrahera_door_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {"door_open": bool(raw["door_open"])}


_extrahera_open_door_apply = partial(_extrahera_door_apply, "open_door")
_extrahera_close_door_apply = partial(_extrahera_door_apply, "close_door")

_extrahera_require_door_open = require_door_open(
    action_label="access vials",
    message="{device} safety enclosure door is closed; open before accessing vials",
    fix="call open_door first",
)
_extrahera_require_door_closed = require_door_closed(
    action_label="run",
    message="{device} safety enclosure door is open; close before running",
    fix="call close_door first",
)


def _extrahera_prime_result(record, elapsed_s, *, legacy=False):
    fields = ("head_primed", _EXTRAHERA_PRIVATE_VOLUME) if legacy else ("head_primed",)
    return pick(record, fields)


def _extrahera_clean_result(record, elapsed_s):
    return pick(record, ("cleaned", "dirty"))


def _extrahera_official_actions(base, *, legacy=False):
    actions = dict(base.actions)
    load = actions["load_labware"]
    unload = actions["unload_labware"]
    run_method = actions["run_method"]
    actions["load_labware"] = replace(load, require=chain_requires(_extrahera_require_door_open, load.require))
    actions["unload_labware"] = replace(unload, require=chain_requires(_extrahera_require_door_open, unload.require))
    actions["run_method"] = replace(
        run_method,
        require=chain_requires(_extrahera_require_door_closed, run_method.require),
        project_end=project_end_runtime(
            ("dirty",), "Verify dirty carryover status on {device} after run_method.",
        ) if legacy else None,
        preconditions=(
            "Device idle, recovered, and safety door closed; sample, collection and solvent vials loaded; "
            "prime head and clean between batches to avoid dead-volume loss and carryover."
        ),
    )
    actions["open_door"] = immediate_action(
        "open_door",
        "Open the Extrahera safety enclosure door for loading or unloading labware.",
        allow_faulted=True,
        apply=_extrahera_open_door_apply,
        duration=_extrahera_door_duration,
        project=project_updates({"door_open": True}),
        preconditions="Device idle.",
        returns={"door_open": {"description": "Whether the safety enclosure door is open"}},
    )
    actions["close_door"] = immediate_action(
        "close_door",
        "Close the Extrahera safety enclosure door before fluidic operations.",
        allow_faulted=True,
        apply=_extrahera_close_door_apply,
        duration=_extrahera_door_duration,
        project=project_updates({"door_open": False}),
        preconditions="Device idle.",
        returns={"door_open": {"description": "Whether the safety enclosure door is open"}},
    )
    prime_fields = ("head_primed",)
    prime_check = "Verify head_primed on {device} after prime_head."
    prime_returns = {"head_primed": {"description": "Whether the simulated priming cycle reached readiness"}}
    clean_returns = {"status": {"description": "Cleaning job execution status"}}
    if legacy:
        prime_fields = (*prime_fields, _EXTRAHERA_PRIVATE_VOLUME)
        prime_check = "Verify head_primed and unprimed_dead_ul on {device} after prime_head."
        prime_returns = {
            "head_primed": {"description": "Whether the head is fully primed"},
            "unprimed_dead_ul": {"description": "Remaining unprimed dead volume", "unit": "µL"},
        }
        clean_returns = {
            "cleaned": {"description": "Whether cross-batch carryover was fully cleared"},
            "dirty": {"description": "Whether carryover residue still remains"},
        }
    actions["prime_head"] = external_job(
        "prime_head",
        "Prime the liquid-handling head to clear transfer-line dead volume.",
        measurement=False,
        cancellable=True,
        require=_extrahera_require_door_closed,
        result=partial(_extrahera_prime_result, legacy=legacy),
        project_end=project_end_runtime(prime_fields, prime_check),
        preconditions="Device idle, recovered, and safety enclosure door closed.",
        returns=prime_returns,
    )
    actions["run_cleaning"] = external_job(
        "run_cleaning",
        "Clean nozzles and transfer lines to flush cross-batch carryover to waste.",
        measurement=False,
        cancellable=True,
        require=_extrahera_require_door_closed,
        result=_extrahera_clean_result if legacy else None,
        project_end=project_end_runtime(
            ("dirty",), "Verify dirty carryover status on {device} after run_cleaning.",
        ) if legacy else None,
        preconditions="Device idle, recovered, and safety enclosure door closed.",
        returns=clean_returns,
    )
    return actions


def _register_extrahera_official():
    base = stations.OPT_IN_STATIONS["biotage_extrahera"]
    return register_official_station(
        replace(base, evaluator_state=_extrahera_evaluator_state),
        public_state=_extrahera_public_state,
        faults=_EXTRAHERA_OFFICIAL_FAULTS,
        actions=_extrahera_official_actions(base),
    )


def extrahera_spe_legacy_station(station):
    base = batch_analytical.with_legacy_spe_result(stations.OPT_IN_STATIONS["biotage_extrahera"])
    return replace(
        station,
        public_state=partial(_extrahera_public_state, legacy=True),
        evaluator_state=base.evaluator_state,
        actions=_extrahera_official_actions(base, legacy=True),
    )


# ---------------------------------------------------------------- binder_kbf

def _kbf_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "chamber_temperature_c": 25.0,
                "chamber_humidity_rh": 60.0,
                "door_open": False,
                "equilibrated": True,
                "condensation_events": 0,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "door_open": bool(raw["door_open"]),
        "equilibrated": bool(raw["equilibrated"]),
        "condensation_events": int(raw["condensation_events"]),
    })
    return state


_kbf_settings_source = physchem_official_settings_source("binder_kbf")
_kbf_apply_settings = physchem_official_apply_settings("binder_kbf", _forward_settings)


def _kbf_door_duration(values):
    return _kbf_door_duration_s()


def _kbf_door_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {
        "door_open": bool(raw["door_open"]),
        "chamber_temperature_c": float(raw["chamber_temperature_c"]),
        "chamber_humidity_rh": float(raw["chamber_humidity_rh"]),
        "equilibrated": bool(raw["equilibrated"]),
        "condensation_events": int(raw["condensation_events"]),
    }


_kbf_open_door_apply = partial(_kbf_door_apply, "open_door")
_kbf_close_door_apply = partial(_kbf_door_apply, "close_door")

_kbf_require_door_open = require_door_open(
    action_label="access samples",
    message="{device} chamber door is closed; open before accessing samples",
    fix="call open_door first",
)
_kbf_require_door_closed = require_door_closed(
    action_label="start climate operation",
    message="{device} chamber door is open; close before running",
    fix="call close_door first",
)


def _kbf_equilibrate_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "chamber_temperature_c": float(raw["chamber_temperature_c"]),
        "chamber_humidity_rh": float(raw["chamber_humidity_rh"]),
        "equilibrated": bool(raw["equilibrated"]),
    }


def _kbf_official_actions(base_station):
    base_actions = dict(base_station.actions)
    load = base_actions["load_labware"]
    unload = base_actions["unload_labware"]
    run_program = base_actions["run_program"]
    door_returns = {
        "door_open": {"description": "Whether the chamber door is open"},
        "chamber_temperature_c": {"description": "Current chamber temperature", "unit": "°C"},
        "chamber_humidity_rh": {"description": "Current chamber relative humidity", "unit": "%RH"},
        "equilibrated": {"description": "Whether the chamber is equilibrated at setpoint"},
        "condensation_events": {"description": "Cumulative condensation events observed"},
    }
    base_actions["load_labware"] = replace(load, require=chain_requires(_kbf_require_door_open, load.require))
    base_actions["unload_labware"] = replace(unload, require=chain_requires(_kbf_require_door_open, unload.require))
    base_actions["run_program"] = replace(
        run_program,
        require=chain_requires(_kbf_require_door_closed, run_program.require),
        project_end=project_end_runtime(
            ("chamber_temperature_c", "chamber_humidity_rh", "equilibrated", "condensation_events"),
            "Verify chamber_temperature_c, chamber_humidity_rh, equilibrated, and condensation_events on {device} after run_program.",
        ),
        preconditions="Device idle, recovered, and chamber door closed.",
    )
    base_actions["open_door"] = immediate_action(
        "open_door",
        "Open the climate chamber door (disturbs T/RH toward ambient; allowed while running or faulted).",
        allow_faulted=True,
        allow_running=True,
        apply=_kbf_open_door_apply,
        duration=_kbf_door_duration,
        project=project_updates(
            {"door_open": True, "equilibrated": False},
            runtime_fields=("chamber_temperature_c", "chamber_humidity_rh"),
            check_template="Verify ambient air disturbance on chamber_temperature_c and chamber_humidity_rh for {device}.",
        ),
        preconditions="Allowed while idle, running, or faulted.",
        returns=door_returns,
    )
    base_actions["close_door"] = immediate_action(
        "close_door",
        "Close the climate chamber door (allowed while running or faulted).",
        allow_faulted=True,
        allow_running=True,
        apply=_kbf_close_door_apply,
        duration=_kbf_door_duration,
        project=project_updates({"door_open": False}),
        preconditions="Allowed while idle, running, or faulted.",
        returns=door_returns,
    )
    base_actions["equilibrate"] = external_job(
        "equilibrate",
        "Recover chamber temperature and humidity to the fixed-value setpoints after door closure.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "binder_kbf", "equilibrate"),
        validate=partial(physchem_official_validate, "binder_kbf", "equilibrate"),
        require=_kbf_require_door_closed,
        result=_kbf_equilibrate_result,
        project_end=project_end_runtime(
            ("chamber_temperature_c", "chamber_humidity_rh", "equilibrated", "condensation_events"),
            "Verify chamber_temperature_c, chamber_humidity_rh, equilibrated, and condensation_events on {device} after equilibrate.",
        ),
        preconditions="Device idle, recovered, and chamber door closed.",
        returns={
            "chamber_temperature_c": {"description": "Chamber temperature after equilibration", "unit": "°C"},
            "chamber_humidity_rh": {"description": "Chamber humidity after equilibration", "unit": "%RH"},
            "equilibrated": {"description": "Whether chamber T/RH converged within tolerance"},
        },
    )
    return base_actions


def _register_kbf_official():
    base = stations.OPT_IN_STATIONS["binder_kbf"]
    return register_official_station(
        base,
        public_state=_kbf_public_state,
        faults=_KBF_OFFICIAL_FAULTS,
        settings_source=_kbf_settings_source,
        apply_settings=_kbf_apply_settings,
        actions=batch_physchem.DeferredActions(partial(_kbf_official_actions, base)),
    )


def register_stage2():
    """Register all four Batch 2 official_ops stations in OPT_IN_MODES."""
    return (
        _register_dsc_official(),
        _register_omnis_official(),
        _register_extrahera_official(),
        _register_kbf_official(),
    )


STAGE2_STATIONS = register_stage2()
