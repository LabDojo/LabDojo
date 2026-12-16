"""Stage 1 official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the three Stage 1
benchmark instruments while leaving default and cli_enabled registrations intact:
  - agilent_hplc1260 (OpenLab CDS): purge, equilibrate, standby, switch_column_valve
  - buchi_lyo (Infinite-Control): open_door, close_door, pre_cool, leak_test, aerate, defrost
  - rigaku_xrd (SmartLab Studio II): unlock_door, open_door, close_door, lock_door,
    warmup, standby, plus official settings scan_mode, divergence_slit, soller_slit
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import batch_physchem
from ..batch_common import _apply_settings as _forward_settings
from ..batch_common import external_job
from .common import (
    MODE,
    chain_requires,
    fault_spec,
    immediate_action,
    physchem_official_args,
    physchem_official_apply_settings,
    physchem_official_settings_source,
    physchem_official_validate,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    reject_official,
    require_door_closed,
    require_door_locked,
    require_door_open,
    require_flag,
    require_not_standby,
)


# ---------------------------------------------------------------- field & fault tables

_HPLC_PURGE_FIELDS = (
    "channel",
    "flow_ml_min",
    "duration_min",
    "purge_valve",
    "purged_volume_ml",
    "pressure_bar",
    "lines_primed",
)
_HPLC_EQUILIBRATE_FIELDS = (
    "duration_min",
    "column_volumes",
    "equilibrated",
    "pressure_bar",
)
_HPLC_STANDBY_FIELDS = (
    "mode",
    "flow_ml_min",
    "lamp_on",
    "equilibrated",
)
_HPLC_VALVE_FIELDS = (
    "position",
    "equilibrated",
)

_HPLC_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The HPLC is in standby with the VWD lamp off.",
        "call equilibrate on the HPLC before running a sequence",
    ),
}

_LYO_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The freeze dryer chamber door is open.",
        "call close_door before starting vacuum operations",
    ),
    "DoorClosed": fault_spec(
        "The freeze dryer chamber door is closed.",
        "call open_door before loading or unloading vials",
    ),
    "CondenserNotReady": fault_spec(
        "The freeze dryer condenser has not reached readiness temperature.",
        "call pre_cool until the condenser reaches target temperature",
    ),
    "ChamberUnderVacuum": fault_spec(
        "The freeze dryer chamber is under vacuum.",
        "call aerate to vent the chamber to atmospheric pressure first",
    ),
    "DefrostRequired": fault_spec(
        "Condenser ice load reached the defrost threshold.",
        "call defrost to clear condenser ice before continuing",
    ),
}

_XRD_OFFICIAL_FAULTS = {
    "DoorNotLocked": fault_spec(
        "The radiation safety door is not closed and locked.",
        "call close_door and lock_door before energizing the X-ray tube",
    ),
    "DoorLocked": fault_spec(
        "The radiation safety door is locked.",
        "call unlock_door and open_door before accessing the sample changer",
    ),
    "DoorClosed": fault_spec(
        "The radiation enclosure door is closed.",
        "call open_door before loading or unloading holders",
    ),
    "DoorOpen": fault_spec(
        "The radiation enclosure door is open.",
        "call close_door before locking the radiation safety door",
    ),
    "WarmupRequired": fault_spec(
        "The X-ray tube is cold or below required power.",
        "call warmup with target_kv and target_ma first",
    ),
}


@cache
def _hplc_constants():
    from labdojo.simulator.analytical import constants

    return (
        tuple(constants.PARAMETERS["hplc.column_valve_positions"]["value"]),
        float(constants.PARAMETERS["hplc.valve_switch_time_s"]["value"]),
    )


@cache
def _lyo_door_duration_s():
    from labdojo.simulator.physchem import instruments_process

    return float(instruments_process.LYO_DOOR_ACTUATION_S)


@cache
def _xrd_constants():
    from labdojo.simulator.physchem import instruments_solid_state

    standby = instruments_solid_state.XRD_STANDBY_POWER
    return (
        float(instruments_solid_state.XRD_DOOR_ACTUATION_S),
        float(standby["voltage_kv"]),
        float(standby["current_ma"]),
    )


# ---------------------------------------------------------------- agilent_hplc1260

def _hplc_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "purge_valve_open": False,
                "lines_purged": [],
                "lines_primed": False,
                "equilibrated": False,
                "standby": False,
                "lamp_on": True,
                "column_valve_position": 1,
            },
        )
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    return {
        "state": view["state"],
        "positions": {pos: vial["vial_id"] for pos, vial in view["positions"].items()},
        "purge_valve_open": bool(ops["purge_valve_open"]),
        "lines_purged": list(ops["purged_channels"]),
        "lines_primed": bool(ops["lines_primed"]),
        "equilibrated": bool(ops["equilibrated"]),
        "standby": bool(ops["standby"]),
        "lamp_on": bool(ops["lamp_on"]),
        "column_valve_position": int(ops["column_valve_position"]),
    }


def _hplc_purge_args(device, parameters, plate):
    return {
        "channel": arg("string", "solvent channel to purge (A, B, C or D)",
                       enum=["A", "B", "C", "D"], required=False) | {"default": "A"},
        "flow": arg("number", "purge flow rate", unit="mL/min",
                    minimum=0.001, maximum=10.0, required=False) | {"default": 5.0},
        "duration_min": arg("number", "purge duration", unit="min",
                            minimum=0.1, maximum=60.0, required=False) | {"default": 5.0},
        "purge_valve": arg("boolean", "True opens the purge valve to waste; False routes through the column",
                           enum=[False, True], required=False) | {"default": True},
    }


def _hplc_purge_require(view, values, checks):
    if values.get("purge_valve", True) is False:
        checks.append(
            f"Verify whether closed-valve purge flow on {view['device']} stays within PressureLimit."
        )


def _hplc_purge_apply(session, device, values):
    obj = session.station_object(device)
    payload = {
        "channel": values.get("channel", "A"),
        "flow": float(values.get("flow", 5.0)),
        "duration_min": float(values.get("duration_min", 5.0)),
        "purge_valve": bool(values.get("purge_valve", True)),
    }
    raw = obj.layer.call(obj.layer_device, "purge", payload)
    return pick(raw, _HPLC_PURGE_FIELDS)


def _hplc_purge_project(view, values, checks):
    state = view["state"]
    state["purge_valve_open"] = False
    state["equilibrated"] = False
    if values.get("purge_valve", True):
        channel = values.get("channel", "A")
        purged = set(state.get("lines_purged", ()))
        purged.add(channel)
        state["lines_purged"] = sorted(purged)
        checks.append(
            f"Verify whether cumulative purge volume on {view['device']} reached the priming threshold."
        )


def _hplc_equilibrate_args(device, parameters, plate):
    return {
        "duration_min": arg("number", "equilibration duration", unit="min",
                            minimum=0.1, maximum=120.0, required=False) | {"default": 10.0},
    }


def _hplc_equilibrate_require(view, values, checks):
    checks.append(
        f"Verify that equilibration pressure on {view['device']} stays within PressureLimit."
    )


def _hplc_equilibrate_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "equilibrate", {"duration_min": float(values.get("duration_min", 10.0))})
    return pick(raw, _HPLC_EQUILIBRATE_FIELDS)


_hplc_equilibrate_project = project_updates(
    {"standby": False, "lamp_on": True},
    check_template="Verify whether column equilibration volumes on {device} reached the equilibrated threshold.",
)


def _hplc_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _HPLC_STANDBY_FIELDS)


_hplc_standby_project = project_updates({"standby": True, "lamp_on": False, "equilibrated": False})


def _hplc_valve_args(device, parameters, plate):
    positions, _ = _hplc_constants()
    return {
        "position": arg("integer", "target column selection valve position (1 to 4)",
                        enum=list(positions), required=True),
    }


def _hplc_valve_duration(values):
    _, switch_s = _hplc_constants()
    return switch_s


def _hplc_valve_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "switch_column_valve", {"position": int(values["position"])})
    return pick(raw, _HPLC_VALVE_FIELDS)


def _hplc_valve_project(view, values, checks):
    state = view["state"]
    target = int(values["position"])
    if state.get("column_valve_position") != target:
        state["column_valve_position"] = target
        state["equilibrated"] = False


_hplc_require_sequence = require_not_standby(
    message="{device} is in standby (lamp off)",
    fix="call equilibrate on the HPLC before running a sequence",
)


def _register_hplc_official():
    base = stations.OPT_IN_STATIONS["agilent_hplc1260"]
    run_seq = base.actions["run_sequence"]
    run_seq = replace(
        run_seq,
        require=chain_requires(_hplc_require_sequence, run_seq.require),
        preconditions=(
            "Device idle, recovered and not in standby (lamp on); vials in the sample tray; "
            "lines purged and column equilibrated for drift-free results."
        ),
    )
    extra_actions = {
        "purge": immediate_action(
            "purge",
            "Prime or purge one quaternary pump solvent channel.",
            arguments=_hplc_purge_args,
            require=_hplc_purge_require,
            apply=_hplc_purge_apply,
            duration=lambda values: float(values.get("duration_min", 5.0)) * 60.0,
            project=_hplc_purge_project,
            preconditions="Device idle and recovered; open purge_valve for high-flow priming.",
            returns={
                "channel": {"description": "Purged solvent channel"},
                "flow_ml_min": {"description": "Purge flow rate", "unit": "mL/min"},
                "duration_min": {"description": "Purge duration", "unit": "min"},
                "purge_valve": {"description": "Whether the purge valve was open during purging"},
                "purged_volume_ml": {"description": "Volume pumped during this purge", "unit": "mL"},
                "pressure_bar": {"description": "Observed purge pressure", "unit": "bar"},
                "lines_primed": {"description": "Whether cumulative purge volume reached priming readiness"},
            },
        ),
        "equilibrate": immediate_action(
            "equilibrate",
            "Equilibrate the active column at the current method settings and exit standby.",
            arguments=_hplc_equilibrate_args,
            require=_hplc_equilibrate_require,
            apply=_hplc_equilibrate_apply,
            duration=lambda values: float(values.get("duration_min", 10.0)) * 60.0,
            project=_hplc_equilibrate_project,
            preconditions="Device idle and recovered, with method pressure within limits.",
            returns={
                "duration_min": {"description": "Equilibration duration", "unit": "min"},
                "column_volumes": {"description": "Cumulative column volumes flushed at current method"},
                "equilibrated": {"description": "Whether the column reached equilibration readiness"},
                "pressure_bar": {"description": "Observed column pressure", "unit": "bar"},
            },
        ),
        "standby": immediate_action(
            "standby",
            "Put the pump and VWD lamp into low-flow standby.",
            apply=_hplc_standby_apply,
            project=_hplc_standby_project,
            preconditions="Device idle and recovered.",
            returns={
                "mode": {"description": "Current pump/detector operating mode"},
                "flow_ml_min": {"description": "Standby pump flow rate", "unit": "mL/min"},
                "lamp_on": {"description": "Whether the VWD lamp is on"},
                "equilibrated": {"description": "Whether the column remains equilibrated"},
            },
        ),
        "switch_column_valve": immediate_action(
            "switch_column_valve",
            "Switch the multicolumn thermostat column selection valve (positions 1 to 4).",
            arguments=_hplc_valve_args,
            apply=_hplc_valve_apply,
            duration=_hplc_valve_duration,
            project=_hplc_valve_project,
            preconditions="Device idle and recovered.",
            returns={
                "position": {"description": "Active column valve position (1 to 4)"},
                "equilibrated": {"description": "Whether the selected column is equilibrated"},
            },
        ),
    }
    return register_official_station(
        base,
        public_state=_hplc_public_state,
        faults=_HPLC_OFFICIAL_FAULTS,
        actions=base.actions | {"run_sequence": run_seq} | extra_actions,
    )


# ---------------------------------------------------------------- buchi_lyo

def _lyo_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "door_open": False,
                "chamber_vacuum": False,
                "chamber_pressure_mbar": 1013.25,
                "condenser_temp_c": 22.0,
                "condenser_ready": False,
                "defrost_required": False,
                "last_leak_rate_mbar_min": None,
                "last_aeration_gas": "air",
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "door_open": bool(raw["door_open"]),
        "chamber_vacuum": bool(raw["under_vacuum"]),
        "chamber_pressure_mbar": float(raw["chamber_pressure_mbar"]),
        "condenser_temp_c": float(raw["condenser_temperature_c"]),
        "condenser_ready": bool(raw["pre_cooled"]),
        "defrost_required": bool(raw["defrost_required"]),
        "last_leak_rate_mbar_min": raw["last_leak_rate_mbar_min"],
        "last_aeration_gas": raw["atmosphere_gas"],
    })
    return state


def _lyo_door_duration(values):
    return _lyo_door_duration_s()


def _lyo_require_atmospheric(view, values, checks, *, action_label):
    require_flag(
        "chamber_vacuum",
        True,
        error_id="ChamberUnderVacuum",
        message=f"{{device}} chamber is under vacuum; cannot {action_label}",
        fix="call aerate to vent the chamber to atmospheric pressure first",
        check=f"Verify that {{device}} chamber is at atmospheric pressure before {action_label}.",
    )(view, values, checks)


def _lyo_door_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {"door_open": bool(raw["door_open"]), "chamber_pressure_mbar": float(raw["chamber_pressure_mbar"])}


_lyo_open_door_apply = partial(_lyo_door_apply, "open_door")
_lyo_close_door_apply = partial(_lyo_door_apply, "close_door")
_lyo_open_door_project = project_updates({"door_open": True})
_lyo_close_door_project = project_updates({"door_open": False})

_lyo_require_load = require_door_open(
    action_label="load vials",
    message="{device} chamber door is closed; cannot load vials",
    fix="call open_door before loading or unloading vials",
)
_lyo_require_unload = chain_requires(
    partial(_lyo_require_atmospheric, action_label="unload vials"),
    require_door_open(
        action_label="unload vials",
        message="{device} chamber door is closed; cannot unload vials",
        fix="call open_door before loading or unloading vials",
    ),
)
_lyo_require_start_method = chain_requires(
    require_door_closed(
        action_label="start_method",
        message="{device} chamber door is open; cannot start_method",
        fix="call close_door before starting vacuum operations",
    ),
    require_flag(
        "condenser_ready",
        False,
        error_id="CondenserNotReady",
        message="{device} condenser has not reached readiness temperature",
        fix="call pre_cool until the condenser reaches target temperature",
        check="Verify condenser_ready on {device} before start_method.",
    ),
    require_flag(
        "defrost_required",
        True,
        error_id="DefrostRequired",
        message="{device} condenser ice load reached the defrost threshold",
        fix="call defrost to clear condenser ice before starting another run",
        check="Verify defrost_required on {device} before start_method.",
    ),
)
_lyo_start_method_project_end = project_end_runtime(
    ("chamber_vacuum", "defrost_required"),
    "Verify chamber_vacuum and defrost_required on {device} after start_method.",
)
_lyo_require_pre_cool = require_flag(
    "defrost_required",
    True,
    error_id="DefrostRequired",
    message="{device} condenser ice load reached the defrost threshold",
    fix="call defrost to clear condenser ice before pre-cooling",
    check="Verify defrost_required on {device} before pre_cool.",
)
_lyo_pre_cool_project_end = project_end_runtime(
    ("condenser_ready",),
    "Verify condenser_temp_c and condenser_ready on {device} after pre_cool completes or is cancelled.",
)
_lyo_leak_test_project_end = project_end_runtime(
    ("chamber_vacuum",),
    "Verify leak_test completion, leak_rate_mbar_min, and chamber_vacuum on {device} at runtime.",
)
_lyo_aerate_project_end = project_end_runtime(
    ("chamber_vacuum",),
    "Verify aerate completion, chamber_pressure_mbar, and chamber_vacuum on {device} at runtime.",
)


def _lyo_pre_cool_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "condenser_temp_c": float(raw["condenser_temperature_c"]),
        "condenser_ready": bool(raw["pre_cooled"]),
    }


def _lyo_require_leak_test(view, values, checks):
    require_door_closed(
        action_label="run leak_test",
        message="{device} chamber door is open; cannot run leak_test",
        fix="call close_door before starting vacuum operations",
    )(view, values, checks)
    checks.append(f"Verify leak_test pressure rise rate and pass/fail result on {view['device']} at runtime.")


def _lyo_leak_test_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "leak_rate_mbar_min": raw["pressure_rise_mbar_per_min"],
        "start_pressure_mbar": float(raw["start_pressure_mbar"]),
        "end_pressure_mbar": float(raw["end_pressure_mbar"]),
        "limit_mbar_min": float(raw["limit_mbar_per_min"]),
        "passed": bool(raw["passed"]),
        "completed": bool(raw["completed"]),
    }


def _lyo_aerate_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "gas": raw["gas"],
        "chamber_pressure_mbar": float(raw["chamber_pressure_mbar"]),
        "chamber_vacuum": bool(raw["under_vacuum"]),
    }


def _lyo_defrost_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "condenser_temp_c": float(raw["condenser_temperature_c"]),
        "defrost_required": bool(raw["defrost_required"]),
    }


def _lyo_defrost_project_end(view, checks):
    state = view["state"]
    # A partial defrost only warms the condenser. A cold condenser can still be ready when stopped.
    if view["awaited_to_end"]:
        state["condenser_ready"] = False
        state["defrost_required"] = False
    else:
        if state["condenser_ready"] is True:
            state["condenser_ready"] = None
        if state["defrost_required"] is True:
            state["defrost_required"] = None
    state["condenser_temp_c"] = None
    checks.append(
        f"Verify condenser_temp_c, defrost_required, and condenser_ready on {view['device']} "
        "after defrost completes or stops."
    )


def _lyo_official_actions(base_station):
    base_actions = dict(base_station.actions)
    load = base_actions["load_labware"]
    unload = base_actions["unload_labware"]
    start_method = base_actions["start_method"]
    door_returns = {
        "door_open": {"description": "Whether the chamber door is open"},
        "chamber_pressure_mbar": {"description": "Current chamber pressure", "unit": "mbar"},
    }
    base_actions["load_labware"] = replace(load, require=chain_requires(_lyo_require_load, load.require))
    base_actions["unload_labware"] = replace(unload, require=chain_requires(_lyo_require_unload, unload.require))
    base_actions["start_method"] = replace(
        start_method,
        require=chain_requires(_lyo_require_start_method, start_method.require),
        project_end=_lyo_start_method_project_end,
        preconditions=(
            "Chamber door closed, condenser pre-cooled, ice load below defrost threshold, "
            "all loaded vials frozen and at least one primary drying step."
        ),
    )
    base_actions["open_door"] = immediate_action(
        "open_door",
        "Open the freeze dryer chamber door (requires atmospheric pressure).",
        allow_faulted=True,
        require=partial(_lyo_require_atmospheric, action_label="open the door"),
        apply=_lyo_open_door_apply,
        duration=_lyo_door_duration,
        project=_lyo_open_door_project,
        preconditions="Device idle and chamber vented to atmospheric pressure.",
        returns=door_returns,
    )
    base_actions["close_door"] = immediate_action(
        "close_door",
        "Close and seal the freeze dryer chamber door.",
        allow_faulted=True,
        apply=_lyo_close_door_apply,
        duration=_lyo_door_duration,
        project=_lyo_close_door_project,
        preconditions="Device idle.",
        returns=door_returns,
    )
    base_actions["pre_cool"] = external_job(
        "pre_cool",
        "Pre-cool the ice condenser to target_temp_c before freeze drying.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "buchi_lyo", "pre_cool"),
        validate=partial(physchem_official_validate, "buchi_lyo", "pre_cool"),
        require=_lyo_require_pre_cool,
        result=_lyo_pre_cool_result,
        project_end=_lyo_pre_cool_project_end,
        preconditions="Device idle, recovered, and condenser ice load below defrost threshold.",
        returns={
            "condenser_temp_c": {"description": "Condenser temperature after pre_cool", "unit": "°C"},
            "condenser_ready": {"description": "Whether the condenser reached readiness temperature"},
        },
    )
    base_actions["leak_test"] = external_job(
        "leak_test",
        "Evacuate the closed chamber and measure the vacuum pressure rise rate.",
        measurement=True,
        charge_reads=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "buchi_lyo", "leak_test"),
        validate=partial(physchem_official_validate, "buchi_lyo", "leak_test"),
        require=_lyo_require_leak_test,
        result=_lyo_leak_test_result,
        project_end=_lyo_leak_test_project_end,
        preconditions="Device idle, recovered, and chamber door closed.",
        returns={
            "leak_rate_mbar_min": {"description": "Measured pressure rise rate (null if cancelled at 0 s)", "unit": "mbar/min"},
            "start_pressure_mbar": {"description": "Pressure at isolation start", "unit": "mbar"},
            "end_pressure_mbar": {"description": "Pressure at test end", "unit": "mbar"},
            "limit_mbar_min": {"description": "Maximum allowed pressure rise rate", "unit": "mbar/min"},
            "passed": {"description": "Whether the leak test completed within the pressure rise limit"},
            "completed": {"description": "Whether the full leak test duration completed"},
        },
    )
    base_actions["aerate"] = external_job(
        "aerate",
        "Vent the freeze dryer chamber back to atmospheric pressure with air or nitrogen.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "buchi_lyo", "aerate"),
        validate=partial(physchem_official_validate, "buchi_lyo", "aerate"),
        result=_lyo_aerate_result,
        project_end=_lyo_aerate_project_end,
        preconditions="Device idle and recovered.",
        returns={
            "gas": {"description": "Venting gas used to aerate the chamber"},
            "chamber_pressure_mbar": {"description": "Chamber pressure after aeration", "unit": "mbar"},
            "chamber_vacuum": {"description": "Whether the chamber remains under vacuum"},
        },
    )
    base_actions["defrost"] = external_job(
        "defrost",
        "Hot-gas defrost accumulated ice from the ice condenser.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "buchi_lyo", "defrost"),
        validate=partial(physchem_official_validate, "buchi_lyo", "defrost"),
        require=partial(_lyo_require_atmospheric, action_label="defrost the condenser"),
        result=_lyo_defrost_result,
        project_end=_lyo_defrost_project_end,
        preconditions="Device idle, recovered, and chamber at atmospheric pressure.",
        returns={
            "condenser_temp_c": {"description": "Condenser temperature after defrost", "unit": "°C"},
            "defrost_required": {"description": "Whether the condenser has reached the defrost warning threshold"},
        },
    )
    return base_actions


def _register_lyo_official():
    base = stations.OPT_IN_STATIONS["buchi_lyo"]
    return register_official_station(
        base,
        public_state=_lyo_public_state,
        faults=_LYO_OFFICIAL_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_lyo_official_actions, base)),
    )


# ---------------------------------------------------------------- rigaku_xrd

def _xrd_public_state(obj):
    if obj is None:
        _, standby_kv, standby_ma = _xrd_constants()
        return preview_state(
            {"tray": {}},
            {
                "door_open": False,
                "door_locked": True,
                "tube_warmed_up": False,
                "tube_standby": True,
                "active_kv": standby_kv,
                "active_ma": standby_ma,
                "warmed_max_kv": standby_kv,
                "warmed_max_ma": standby_ma,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "door_open": bool(raw["door_open"]),
        "door_locked": bool(raw["door_locked"]),
        "tube_warmed_up": bool(raw["tube_warmed_up"]),
        "tube_standby": bool(raw["standby"]),
        "active_kv": float(raw["tube_voltage_kv"]),
        "active_ma": float(raw["tube_current_ma"]),
        "warmed_max_kv": float(raw["warmed_up_kv"]),
        "warmed_max_ma": float(raw["warmed_up_ma"]),
    })
    return state


_xrd_settings_source = physchem_official_settings_source("rigaku_xrd")


def _xrd_apply_settings(apply, session, device, values):
    physchem_official_apply_settings("rigaku_xrd", apply)(session, device, values)


def _xrd_door_duration(values):
    door_s, _, _ = _xrd_constants()
    return door_s


def _xrd_door_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {"door_open": bool(raw["door_open"]), "door_locked": bool(raw["door_locked"])}


_xrd_unlock_apply = partial(_xrd_door_apply, "unlock_door")
_xrd_open_apply = partial(_xrd_door_apply, "open_door")
_xrd_close_apply = partial(_xrd_door_apply, "close_door")
_xrd_lock_apply = partial(_xrd_door_apply, "lock_door")

_xrd_open_require = require_flag(
    "door_locked",
    True,
    error_id="DoorLocked",
    message="{device} radiation safety door is locked; cannot open door",
    fix="call unlock_door first",
)
_xrd_lock_require = require_door_closed(
    action_label="engage lock",
    message="{device} safety door is open; cannot engage lock",
    fix="call close_door before locking the radiation safety door",
)
_xrd_require_access_open = chain_requires(
    require_flag(
        "door_locked",
        True,
        error_id="DoorLocked",
        message="{device} radiation safety door is locked",
        fix="call unlock_door and open_door before accessing the sample changer",
    ),
    require_door_open(
        action_label="access holders",
        message="{device} radiation enclosure door is closed",
        fix="call open_door before loading or unloading holders",
    ),
)


def _xrd_require_door_locked(view, values, checks, *, action_label):
    require_door_locked(action_label=action_label)(view, values, checks)


def _xrd_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return {
        "active_kv": float(raw["tube_voltage_kv"]),
        "active_ma": float(raw["tube_current_ma"]),
        "tube_standby": bool(raw["standby"]),
    }


def _xrd_standby_project(view, values, checks):
    _, standby_kv, standby_ma = _xrd_constants()
    state = view["state"]
    state["tube_standby"] = True
    state["tube_warmed_up"] = False
    state["active_kv"] = standby_kv
    state["active_ma"] = standby_ma
    state["warmed_max_kv"] = standby_kv
    state["warmed_max_ma"] = standby_ma


def _xrd_require_measure(view, values, checks):
    _xrd_require_door_locked(view, values, checks, action_label="measure")
    _, standby_kv, standby_ma = _xrd_constants()
    settings = view["settings"]
    req_kv = float(settings.get("tube_voltage", 40.0))
    req_ma = float(settings.get("tube_current", 15.0))
    if req_kv <= standby_kv + 1e-9 and req_ma <= standby_ma + 1e-9:
        return
    warmed_kv = view["state"].get("warmed_max_kv")
    warmed_ma = view["state"].get("warmed_max_ma")
    if isinstance(warmed_kv, (int, float)) and isinstance(warmed_ma, (int, float)):
        if req_kv > warmed_kv + 1e-9 or req_ma > warmed_ma + 1e-9:
            reject_official(
                "WarmupRequired",
                f"{view['device']} tube not warmed up for {req_kv:g} kV / {req_ma:g} mA "
                f"(warmed up to {warmed_kv:g} kV / {warmed_ma:g} mA)",
                "call warmup with target_kv and target_ma first",
            )
    else:
        checks.append(
            f"Verify that {view['device']} tube warmup reached {req_kv:g} kV / {req_ma:g} mA before measure."
        )


def _xrd_warmup_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    _, standby_kv, standby_ma = _xrd_constants()
    warmed_kv = float(raw["warmed_up_kv"])
    warmed_ma = float(raw["warmed_up_ma"])
    return {
        "active_kv": float(raw["tube_voltage_kv"]),
        "active_ma": float(raw["tube_current_ma"]),
        "warmed_max_kv": warmed_kv,
        "warmed_max_ma": warmed_ma,
        "tube_standby": bool(raw["standby"]),
        "tube_warmed_up": warmed_kv > standby_kv + 1e-9 or warmed_ma > standby_ma + 1e-9,
    }


_xrd_warmup_project_end = project_end_runtime(
    ("tube_warmed_up", "warmed_max_kv", "warmed_max_ma"),
    "Verify warmup completion and active_kv/active_ma on {device} at runtime.",
)


def _xrd_official_actions(base_station):
    base_actions = dict(base_station.actions)
    load = base_actions["load_labware"]
    unload = base_actions["unload_labware"]
    measure = base_actions["measure"]
    door_returns = {
        "door_open": {"description": "Whether the enclosure door is open"},
        "door_locked": {"description": "Whether the radiation safety door lock is engaged"},
    }
    base_actions["load_labware"] = replace(load, require=chain_requires(_xrd_require_access_open, load.require))
    base_actions["unload_labware"] = replace(unload, require=chain_requires(_xrd_require_access_open, unload.require))
    base_actions["measure"] = replace(
        measure,
        require=chain_requires(_xrd_require_measure, measure.require),
        preconditions=(
            "Radiation safety door closed and locked, tube warmed up for requested kV/mA, "
            "holders loaded at requested positions, and stop_angle above start_angle."
        ),
    )
    base_actions["unlock_door"] = immediate_action(
        "unlock_door",
        "Release the radiation safety door interlock.",
        allow_faulted=True,
        apply=_xrd_unlock_apply,
        duration=_xrd_door_duration,
        project=project_updates({"door_locked": False}),
        preconditions="Device idle.",
        returns=door_returns,
    )
    base_actions["open_door"] = immediate_action(
        "open_door",
        "Open the radiation enclosure door (requires unlocked door).",
        allow_faulted=True,
        require=_xrd_open_require,
        apply=_xrd_open_apply,
        duration=_xrd_door_duration,
        project=project_updates({"door_open": True}),
        preconditions="Device idle and radiation door unlocked.",
        returns=door_returns,
    )
    base_actions["close_door"] = immediate_action(
        "close_door",
        "Close the radiation enclosure door.",
        allow_faulted=True,
        apply=_xrd_close_apply,
        duration=_xrd_door_duration,
        project=project_updates({"door_open": False}),
        preconditions="Device idle.",
        returns=door_returns,
    )
    base_actions["lock_door"] = immediate_action(
        "lock_door",
        "Engage the radiation safety door interlock (requires closed door).",
        allow_faulted=True,
        require=_xrd_lock_require,
        apply=_xrd_lock_apply,
        duration=_xrd_door_duration,
        project=project_updates({"door_locked": True}),
        preconditions="Device idle and enclosure door closed.",
        returns=door_returns,
    )
    base_actions["standby"] = immediate_action(
        "standby",
        "Return the X-ray tube to safe standby (20 kV / 2 mA).",
        apply=_xrd_standby_apply,
        project=_xrd_standby_project,
        preconditions="Device idle and recovered.",
        returns={
            "active_kv": {"description": "Standby tube voltage", "unit": "kV"},
            "active_ma": {"description": "Standby tube current", "unit": "mA"},
            "tube_standby": {"description": "Whether the X-ray tube is in standby"},
        },
    )
    base_actions["warmup"] = external_job(
        "warmup",
        "Condition and warm up the X-ray tube from standby (20 kV / 2 mA) to target power.",
        measurement=False,
        cancellable=False,
        arguments=partial(physchem_official_args, "rigaku_xrd", "warmup"),
        validate=partial(physchem_official_validate, "rigaku_xrd", "warmup"),
        require=partial(_xrd_require_door_locked, action_label="warmup"),
        result=_xrd_warmup_result,
        project_end=_xrd_warmup_project_end,
        preconditions="Device idle, recovered, and radiation safety door closed and locked.",
        returns={
            "active_kv": {"description": "Active tube voltage after warmup", "unit": "kV"},
            "active_ma": {"description": "Active tube current after warmup", "unit": "mA"},
            "warmed_max_kv": {"description": "Highest warmed-up tube voltage", "unit": "kV"},
            "warmed_max_ma": {"description": "Highest warmed-up tube current", "unit": "mA"},
            "tube_standby": {"description": "Whether the X-ray tube remains in standby"},
            "tube_warmed_up": {"description": "Whether the tube is warmed up above standby"},
        },
    )
    return base_actions


def _register_xrd_official():
    base = stations.OPT_IN_STATIONS["rigaku_xrd"]
    return register_official_station(
        base,
        public_state=_xrd_public_state,
        faults=_XRD_OFFICIAL_FAULTS,
        settings_source=_xrd_settings_source,
        apply_settings=partial(_xrd_apply_settings, _forward_settings),
        actions=batch_physchem.DeferredActions(partial(_xrd_official_actions, base)),
    )


def register_stage1():
    """Register all three Stage 1 official_ops stations in OPT_IN_MODES."""
    return (
        _register_hplc_official(),
        _register_lyo_official(),
        _register_xrd_official(),
    )


STAGE1_STATIONS = register_stage1()
