"""Stage 3A-1 official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the four Stage 3A-1
non-biological instruments (aligned with docs/design/official_instrument_cli_plan.md
Section 7.0 to 7.4 and strict validate_cli_guard public-only access rules):
  - agilent_1290infinity (OpenLab CDS): cancellable purge, equilibrate, zero_rid,
    plus standby and switch_column_valve
  - agilent_gc8890b (OpenLab CDS): cancellable condition_column, leak_check, plus standby
  - antonpaar_monowave400 (Monowave): open_cover, close_cover, faulted-safe vent_cavity
  - syrris_asiadiscovery (Asia Manager): set_back_pressure, prime_pumps, flush_reactor
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import batch_analytical, batch_physchem
from ..batch_common import external_job
from .common import (
    chain_requires,
    fault_spec,
    immediate_action,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    require_flag,
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables & public constants

_LC1290_PURGE_FIELDS = (
    "channel",
    "flow_ml_min",
    "duration_min",
    "purge_valve",
    "purged_volume_ml",
    "pressure_bar",
    "lines_primed",
)
_LC1290_EQUILIBRATE_FIELDS = (
    "duration_min",
    "column_volumes",
    "equilibrated",
    "pressure_bar",
)
_LC1290_ZERO_RID_FIELDS = (
    "rid_zeroed",
    "elapsed_s",
    "baseline_offset_nriu",
)
_LC1290_STANDBY_FIELDS = (
    "mode",
    "flow_ml_min",
    "lamp_on",
    "equilibrated",
)
_LC1290_VALVE_FIELDS = (
    "position",
    "equilibrated",
)

_GC_CONDITION_FIELDS = (
    "conditioned",
    "conditioned_s",
    "standby",
    "elapsed_s",
)
_GC_LEAK_FIELDS = (
    "completed",
    "leak_checked",
    "leak_passed",
    "pressure_decay_psi_min",
    "limit_psi_min",
    "elapsed_s",
)
_GC_STANDBY_FIELDS = (
    "mode",
    "standby",
    "conditioned",
)

_LC1290_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The 1290 Infinity II LC/RID is in standby.",
        "call equilibrate on the LC before running or zeroing the RID",
    ),
}

_GC_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The GC 8890B is in standby.",
        "call condition_column on the GC before running",
    ),
}

_MONOWAVE_OFFICIAL_FAULTS = {
    "CoverOpen": fault_spec(
        "The microwave cavity cover is open.",
        "call close_cover before run_experiment",
    ),
    "CoverLocked": fault_spec(
        "The microwave cavity cover is safety-interlocked above 50 °C or 1.2 bar.",
        "call vent_cavity first",
    ),
}


@cache
def _lc1290_constants():
    from labdojo.simulator.analytical import constants

    params = constants.PARAMETERS
    return (
        tuple(params["hplc.column_valve_positions"]["value"]),
        float(params["hplc.valve_switch_time_s"]["value"]),
    )


@cache
def _gc_constants():
    from labdojo.simulator.analytical import constants

    params = constants.PARAMETERS
    ambient = float(params["lab.ambient_temperature_c"]["value"])
    return (
        round(ambient + float(params["gc.oven_above_ambient_c"]["value"]), 1),
        float(params["gc.oven_max_c"]["value"]),
        float(params["gc.condition_default_temp_c"]["value"]),
        float(params["gc.inlet_pressure_max_psi"]["value"]),
    )


@cache
def _monowave_defaults():
    from labdojo.simulator.synthesis import constants

    return (
        float(constants.AMBIENT_C),
        float(constants.ATM_BAR),
    )


def _synthesis_official_args(asset, verb, device, parameters, plate):
    cls = batch_physchem.station_class(batch_physchem.synthesis_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS.get(verb) or cls.OFFICIAL_OPS_IMMEDIATE[verb]
    return {
        name: batch_physchem.to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=False)
        for name, spec in cmd["arguments"].items()
    }


def _synthesis_official_validate(asset, verb, view, values):
    cls = batch_physchem.station_class(batch_physchem.synthesis_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS.get(verb) or cls.OFFICIAL_OPS_IMMEDIATE[verb]
    for name, spec in cmd["arguments"].items():
        if name in values:
            batch_physchem.checked_native(name, spec, values[name], cls.POSITIONS)


# ---------------------------------------------------------------- agilent_1290infinity

def _lc1290_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "purge_valve_open": False,
                "lines_purged": [],
                "lines_primed": False,
                "equilibrated": False,
                "equilibrated_cv": 0.0,
                "lamp_on": True,
                "standby": False,
                "column_valve_position": 1,
                "rid_zeroed": False,
            },
        )
    state = batch_analytical.public_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    state.update({
        "purge_valve_open": bool(ops["purge_valve_open"]),
        "lines_purged": list(ops["purged_channels"]),
        "lines_primed": bool(ops["lines_primed"]),
        "equilibrated": bool(ops["equilibrated"]),
        "equilibrated_cv": float(ops["equilibrated_cv"]),
        "lamp_on": bool(ops["lamp_on"]),
        "standby": bool(ops["standby"]),
        "column_valve_position": int(ops["column_valve_position"]),
        "rid_zeroed": bool(ops["rid_zeroed"]),
    })
    return state


def _lc1290_purge_args(device, parameters, plate):
    return {
        "channel": arg("string", "solvent channel to purge (A, B, C or D)",
                       enum=["A", "B", "C", "D"], required=False) | {"default": "A"},
        "flow": arg("number", "purge flow rate", unit="mL/min",
                    minimum=0.001, maximum=5.0, required=False) | {"default": 5.0},
        "duration_min": arg("number", "purge duration", unit="min",
                            minimum=0.1, maximum=60.0, required=False) | {"default": 5.0},
        "purge_valve": arg("boolean", "True opens the purge valve to waste; False routes through the column",
                           enum=[False, True], required=False) | {"default": True},
    }


def _lc1290_purge_require(view, values, checks):
    if values.get("purge_valve", True) is False:
        checks.append(
            f"Verify whether closed-valve purge flow on {view['device']} stays within PressureLimit."
        )


def _lc1290_purge_result(record, elapsed_s):
    return pick(record, _LC1290_PURGE_FIELDS)


def _lc1290_equilibrate_args(device, parameters, plate):
    return {
        "duration_min": arg("number", "equilibration duration", unit="min",
                            minimum=0.1, maximum=120.0, required=False) | {"default": 10.0},
    }


def _lc1290_equilibrate_require(view, values, checks):
    checks.append(
        f"Verify that equilibration pressure on {view['device']} stays within PressureLimit."
    )


def _lc1290_equilibrate_result(record, elapsed_s):
    return pick(record, _LC1290_EQUILIBRATE_FIELDS)


def _lc1290_zero_rid_result(record, elapsed_s):
    return pick(record, _LC1290_ZERO_RID_FIELDS)


def _lc1290_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _LC1290_STANDBY_FIELDS)


def _lc1290_valve_args(device, parameters, plate):
    positions, _ = _lc1290_constants()
    return {
        "position": arg("integer", "target column selection valve position (1 to 4)",
                        enum=list(positions), required=True),
    }


def _lc1290_valve_duration(values):
    _, switch_s = _lc1290_constants()
    return switch_s


def _lc1290_valve_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "switch_column_valve", {"position": int(values["position"])})
    return pick(raw, _LC1290_VALVE_FIELDS)


def _lc1290_valve_project(view, values, checks):
    state = view["state"]
    target = int(values["position"])
    if state.get("column_valve_position") != target:
        state["column_valve_position"] = target
        state["equilibrated"] = False
        state["equilibrated_cv"] = 0.0
        state["rid_zeroed"] = False


_lc1290_require_not_standby = require_not_standby(
    message="{device} is in standby (lamp/RID optics off)",
    fix="call equilibrate on the LC before running or zeroing the RID",
    check="Verify that {device} is out of standby before running.",
)


def _register_lc1290_official():
    base = stations.OPT_IN_STATIONS["agilent_1290infinity"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_lc1290_require_not_standby, run_seq.require),
        preconditions=(
            "Device idle, recovered and not in standby; vials in the sample tray; "
            "purge lines, equilibrate column, and zero RID for drift-free baselines."
        ),
    )
    actions["purge"] = external_job(
        "purge",
        "Prime or purge one solvent channel on the 1290 Infinity II pump.",
        measurement=False,
        cancellable=True,
        arguments=_lc1290_purge_args,
        require=_lc1290_purge_require,
        result=_lc1290_purge_result,
        project_end=project_end_runtime(
            ("lines_primed", "equilibrated", "equilibrated_cv"),
            "Verify lines_primed, equilibrated, and equilibrated_cv on {device} after purge.",
            updates={"purge_valve_open": False},
        ),
        preconditions="Device idle and recovered; open purge_valve for high-flow priming.",
        returns={
            "channel": {"description": "Purged solvent channel"},
            "flow_ml_min": {"description": "Purge flow rate", "unit": "mL/min"},
            "duration_min": {"description": "Elapsed purge duration", "unit": "min"},
            "purge_valve": {"description": "Whether the purge valve was open"},
            "purged_volume_ml": {"description": "Volume pumped during this purge", "unit": "mL"},
            "pressure_bar": {"description": "Observed purge pressure", "unit": "bar"},
            "lines_primed": {"description": "Whether cumulative purge volume reached priming readiness"},
        },
    )
    actions["equilibrate"] = external_job(
        "equilibrate",
        "Equilibrate the active GPC/SEC column at current flow and temperature and wake from standby.",
        measurement=False,
        cancellable=True,
        arguments=_lc1290_equilibrate_args,
        require=_lc1290_equilibrate_require,
        result=_lc1290_equilibrate_result,
        project_end=project_end_runtime(
            ("standby", "lamp_on", "equilibrated", "equilibrated_cv"),
            "Verify standby, equilibrated, and equilibrated_cv on {device} after equilibrate.",
        ),
        preconditions="Device idle, recovered, and method pressure within limits.",
        returns={
            "duration_min": {"description": "Elapsed equilibration duration", "unit": "min"},
            "column_volumes": {"description": "Cumulative column volumes flushed"},
            "equilibrated": {"description": "Whether the column reached equilibration readiness"},
            "pressure_bar": {"description": "Observed column pressure", "unit": "bar"},
        },
    )
    actions["zero_rid"] = external_job(
        "zero_rid",
        "Perform G7162B RID optical autozero to clear the static refractive-index baseline offset.",
        measurement=False,
        cancellable=True,
        require=_lc1290_require_not_standby,
        result=_lc1290_zero_rid_result,
        project_end=project_end_runtime(
            ("rid_zeroed",),
            "Verify rid_zeroed and baseline offset on {device} after zero_rid completes or is cancelled.",
        ),
        preconditions="Device idle, recovered, and not in standby.",
        returns={
            "rid_zeroed": {"description": "Whether the RID baseline was autozeroed"},
            "elapsed_s": {"description": "Elapsed autozero time", "unit": "s"},
            "baseline_offset_nriu": {"description": "Remaining RID baseline offset", "unit": "nRIU"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Put the 1290 pump and RID detector into standby (re-equilibrate and re-zero required).",
        apply=_lc1290_standby_apply,
        project=project_updates({
            "standby": True,
            "lamp_on": False,
            "equilibrated": False,
            "equilibrated_cv": 0.0,
            "rid_zeroed": False,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Current operating mode"},
            "flow_ml_min": {"description": "Standby pump flow rate", "unit": "mL/min"},
            "lamp_on": {"description": "Whether optics remain powered"},
            "equilibrated": {"description": "Whether the column remains equilibrated"},
        },
    )
    actions["switch_column_valve"] = immediate_action(
        "switch_column_valve",
        "Switch the column thermostat selection valve (positions 1 to 4).",
        arguments=_lc1290_valve_args,
        apply=_lc1290_valve_apply,
        duration=_lc1290_valve_duration,
        project=_lc1290_valve_project,
        preconditions="Device idle and recovered.",
        returns={
            "position": {"description": "Active column valve position (1 to 4)"},
            "equilibrated": {"description": "Whether the selected column is equilibrated"},
        },
    )
    return register_official_station(
        base,
        public_state=_lc1290_public_state,
        faults=_LC1290_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- agilent_gc8890b

def _gc_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "conditioned": False,
                "conditioned_s": 0.0,
                "leak_checked": False,
                "leak_passed": False,
                "standby": False,
            },
        )
    state = batch_analytical.public_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    state.update({
        "conditioned": bool(ops["conditioned"]),
        "conditioned_s": float(ops["conditioned_s"]),
        "leak_checked": bool(ops["leak_checked"]),
        "leak_passed": bool(ops["leak_passed"]),
        "standby": bool(ops["standby"]),
    })
    return state


def _gc_condition_args(device, parameters, plate):
    lo_t, hi_t, default_t, _ = _gc_constants()
    return {
        "duration_min": arg("number", "column conditioning duration", unit="min",
                            minimum=0.5, maximum=120.0, required=False) | {"default": 10.0},
        "temperature_c": arg("number", "conditioning oven temperature", unit="°C",
                             minimum=lo_t, maximum=hi_t, required=False) | {"default": default_t},
    }


def _gc_leak_args(device, parameters, plate):
    _, _, _, hi_p = _gc_constants()
    return {
        "pressure_psi": arg("number", "inlet test hold pressure", unit="psi",
                            minimum=5.0, maximum=hi_p, required=False) | {"default": 25.0},
    }


def _gc_condition_result(record, elapsed_s):
    return pick(record, _GC_CONDITION_FIELDS)


def _gc_leak_result(record, elapsed_s):
    return pick(record, _GC_LEAK_FIELDS)


def _gc_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _GC_STANDBY_FIELDS)


_gc_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call condition_column on the GC before running",
    check="Verify that {device} is out of standby before running.",
)


def _register_gc_official():
    base = stations.OPT_IN_STATIONS["agilent_gc8890b"]
    actions = dict(base.actions)
    run_blank = actions["run_blank"]
    actions["run_blank"] = replace(
        run_blank,
        require=chain_requires(_gc_require_not_standby, run_blank.require),
        preconditions=(
            "GC idle, recovered, not in standby, with valid oven/inlet method; "
            "condition column and pass leak_check for low bleed and accurate retention."
        ),
    )
    actions["condition_column"] = external_job(
        "condition_column",
        "Bake out and condition the capillary column to reduce stationary-phase bleed (wakes from standby).",
        measurement=False,
        cancellable=True,
        arguments=_gc_condition_args,
        result=_gc_condition_result,
        project_end=project_end_runtime(
            ("standby", "conditioned", "conditioned_s"),
            "Verify standby, conditioned, and conditioned_s on {device} after condition_column.",
        ),
        preconditions="GC idle and recovered.",
        returns={
            "conditioned": {"description": "Whether capillary column conditioning reached threshold"},
            "conditioned_s": {"description": "Cumulative effective conditioning seconds", "unit": "s"},
            "standby": {"description": "Whether the GC remains in standby"},
            "elapsed_s": {"description": "Elapsed conditioning time", "unit": "s"},
        },
    )
    actions["leak_check"] = external_job(
        "leak_check",
        "Pressurize the GC inlet and measure pressure decay to verify carrier gas seal integrity.",
        measurement=True,
        charge_reads=False,
        cancellable=True,
        arguments=_gc_leak_args,
        result=_gc_leak_result,
        project_end=project_end_runtime(
            ("leak_checked", "leak_passed"),
            "Verify leak_checked, leak_passed, and pressure_decay_psi_min on {device} at runtime.",
        ),
        preconditions="GC idle and recovered.",
        returns={
            "completed": {"description": "Whether the full pressure-decay hold completed"},
            "leak_checked": {"description": "Whether an inlet leak check completed"},
            "leak_passed": {"description": "Whether measured pressure decay was within limit_psi_min"},
            "pressure_decay_psi_min": {"description": "Measured inlet pressure decay rate", "unit": "psi/min"},
            "limit_psi_min": {"description": "Pass threshold for inlet pressure decay", "unit": "psi/min"},
            "elapsed_s": {"description": "Elapsed leak-check time", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Put the GC oven, inlet, and FID into standby (call condition_column before next run).",
        apply=_gc_standby_apply,
        project=project_updates({"standby": True, "conditioned": False, "conditioned_s": 0.0}),
        preconditions="GC idle and recovered.",
        returns={
            "mode": {"description": "Current GC operating mode"},
            "standby": {"description": "Whether the GC is in standby"},
            "conditioned": {"description": "Whether the capillary column remains conditioned"},
        },
    )
    return register_official_station(
        base,
        public_state=_gc_public_state,
        faults=_GC_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- antonpaar_monowave400

def _monowave_public_state(obj):
    if obj is None:
        ambient_c, atm_bar = _monowave_defaults()
        return preview_state(
            {"tray": {}},
            {
                "cover_open": False,
                "cavity_temperature_c": ambient_c,
                "cavity_pressure_bar": round(atm_bar, 3),
                "unlock_safe": True,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "cover_open": bool(raw["cover_open"]),
        "cavity_temperature_c": float(raw["cavity_temperature_c"]),
        "cavity_pressure_bar": float(raw["cavity_pressure_bar"]),
        "unlock_safe": bool(raw["unlock_safe"]),
    })
    return state


def _monowave_open_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "open_cover", {})
    return {
        "cover_open": bool(raw["cover_open"]),
        "cavity_temperature_c": float(raw["cavity_temperature_c"]),
        "cavity_pressure_bar": float(raw["cavity_pressure_bar"]),
    }


def _monowave_close_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "close_cover", {})
    return {"cover_open": bool(raw["cover_open"])}


def _monowave_vent_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "cavity_temperature_c": float(raw["cavity_temperature_c"]),
        "cavity_pressure_bar": float(raw["cavity_pressure_bar"]),
        "unlock_safe": bool(raw["unlock_safe"]),
        "elapsed_s": float(raw["elapsed_s"]),
    }


_monowave_require_unlock_safe = require_flag(
    "unlock_safe",
    False,
    error_id="CoverLocked",
    message="{device} cavity cover is safety-interlocked above 50 °C or 1.2 bar",
    fix="call vent_cavity first",
    check="Verify that {device} cavity cooled and depressurized (unlock_safe) before opening or unloading.",
)
_monowave_require_cover_closed = require_flag(
    "cover_open",
    True,
    error_id="CoverOpen",
    message="{device} microwave cavity cover is open",
    fix="call close_cover before run_experiment",
    check="Verify that {device} cover_open is False before run_experiment.",
)


def _monowave_official_actions(base_station):
    base_actions = dict(base_station.actions)
    unload = base_actions["unload_labware"]
    run_exp = base_actions["run_experiment"]
    base_actions["unload_labware"] = replace(
        unload,
        require=chain_requires(_monowave_require_unlock_safe, unload.require),
    )
    base_actions["run_experiment"] = replace(
        run_exp,
        require=chain_requires(_monowave_require_cover_closed, run_exp.require),
        project_end=project_end_runtime(
            ("cavity_temperature_c", "cavity_pressure_bar", "unlock_safe"),
            "Verify cavity_temperature_c, cavity_pressure_bar, and unlock_safe on {device} after run_experiment.",
        ),
        preconditions=(
            "Device idle, recovered, and microwave cavity cover closed. "
            "For a sample-dependent temperature rejection, check the documented limits for the loaded "
            "sample and choose a compatible method."
        ),
    )
    base_actions["open_cover"] = immediate_action(
        "open_cover",
        "Open the microwave cavity cover once temperature <= 50 °C and pressure <= 1.2 bar (allowed while faulted).",
        allow_faulted=True,
        require=_monowave_require_unlock_safe,
        apply=_monowave_open_apply,
        project=project_updates({"cover_open": True}),
        preconditions="Device idle (faulted allowed) and unlock_safe=true.",
        returns={
            "cover_open": {"description": "Whether the microwave cavity cover is open"},
            "cavity_temperature_c": {"description": "Current cavity temperature", "unit": "°C"},
            "cavity_pressure_bar": {"description": "Current cavity pressure", "unit": "bar"},
        },
    )
    base_actions["close_cover"] = immediate_action(
        "close_cover",
        "Close the microwave cavity cover before heating (allowed while faulted).",
        allow_faulted=True,
        apply=_monowave_close_apply,
        project=project_updates({"cover_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"cover_open": {"description": "Whether the microwave cavity cover is open"}},
    )
    base_actions["vent_cavity"] = external_job(
        "vent_cavity",
        "Actively cool and depressurize the microwave cavity below the unlock thresholds (50 °C, 1.2 bar).",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "antonpaar_monowave400", "vent_cavity"),
        validate=partial(_synthesis_official_validate, "antonpaar_monowave400", "vent_cavity"),
        result=_monowave_vent_result,
        project_end=project_end_runtime(
            ("cavity_temperature_c", "cavity_pressure_bar", "unlock_safe"),
            "Verify cavity_temperature_c, cavity_pressure_bar, and unlock_safe on {device} after vent_cavity.",
        ),
        preconditions="Device idle and recovered (call recover first if faulted).",
        returns={
            "cavity_temperature_c": {"description": "Cavity temperature after cooling", "unit": "°C"},
            "cavity_pressure_bar": {"description": "Cavity pressure after venting", "unit": "bar"},
            "unlock_safe": {"description": "Whether temperature and pressure are within cover-unlock limits"},
            "elapsed_s": {"description": "Elapsed venting duration", "unit": "s"},
        },
    )
    return base_actions


def _register_monowave_official():
    base = stations.OPT_IN_STATIONS["antonpaar_monowave400"]
    return register_official_station(
        base,
        public_state=_monowave_public_state,
        faults=_MONOWAVE_OFFICIAL_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_monowave_official_actions, base)),
    )


# ---------------------------------------------------------------- syrris_asiadiscovery

def _asia_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = {
            "pumps_primed": False,
            "primed_ml": {"a": 0.0, "b": 0.0},
            "back_pressure_bar": 1.0,
        }
        if legacy:
            defaults["reactor_clean"] = True
        return preview_state({"tray": {}}, defaults)
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "pumps_primed": bool(raw["pumps_primed"]),
        "primed_ml": {k: float(v) for k, v in raw["primed_ml"].items()},
        "back_pressure_bar": float(raw["back_pressure_bar"]),
    })
    if legacy:
        state["reactor_clean"] = bool(raw["reactor_clean"])
    return state


def _asia_bpr_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "set_back_pressure", {"pressure_bar": float(values["pressure_bar"])})
    return {"back_pressure_bar": float(raw["back_pressure_bar"])}


def _asia_bpr_project(view, values, checks):
    view["state"]["back_pressure_bar"] = float(values["pressure_bar"])


def _asia_prime_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return {
        "pumps_primed": bool(raw["pumps_primed"]),
        "primed_ml": {k: float(v) for k, v in raw["primed_ml"].items()},
        "elapsed_s": float(raw["elapsed_s"]),
    }


def _asia_flush_result(record, elapsed_s, *, legacy=False):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    result = {"reactor_clean": bool(raw["reactor_clean"])} if legacy else {}
    return result | {
        "flushed_ml": float(raw["flushed_ml"]),
        "elapsed_s": float(raw["elapsed_s"]),
    }


def _asia_pressure_check(verb, view, values, checks):
    checks.append(
        f"Verify that {verb} flow and back pressure on {view['device']} stay within PressureLimitExceeded."
    )


def _asia_official_actions(base_station, *, legacy=False):
    base_actions = dict(base_station.actions)
    start_run = base_actions["start_run"]
    start_run_end = start_run.project_end
    if legacy:
        start_run_end = project_end_runtime(
            ("reactor_clean",),
            "Verify reactor_clean carryover status on {device} after start_run.",
        )
    base_actions["start_run"] = replace(
        start_run,
        project_end=start_run_end,
        preconditions=(
            "Device idle and recovered; prime pumps, set back pressure above solvent vapour pressure, "
            "and flush reactor between batches to avoid gas slugs and carryover."
        ),
    )
    base_actions["set_back_pressure"] = immediate_action(
        "set_back_pressure",
        "Actuate the back pressure regulator valve setpoint (1.0 to 20.0 bar).",
        arguments=partial(_synthesis_official_args, "syrris_asiadiscovery", "set_back_pressure"),
        apply=_asia_bpr_apply,
        project=_asia_bpr_project,
        preconditions="Device idle and recovered.",
        returns={"back_pressure_bar": {"description": "Active back pressure regulator setpoint", "unit": "bar"}},
    )
    base_actions["prime_pumps"] = external_job(
        "prime_pumps",
        "Purge air from the Asia syringe pumps to prevent gas-slug residence-time loss.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "syrris_asiadiscovery", "prime_pumps"),
        validate=partial(_synthesis_official_validate, "syrris_asiadiscovery", "prime_pumps"),
        require=partial(_asia_pressure_check, "prime_pumps"),
        result=_asia_prime_result,
        project_end=project_end_runtime(
            ("pumps_primed", "primed_ml"),
            "Verify pumps_primed and primed_ml on {device} after prime_pumps.",
        ),
        preconditions="Device idle, recovered, and priming pressure within pump limit.",
        returns={
            "pumps_primed": {"description": "Whether both pump channels reached priming volume"},
            "primed_ml": {"description": "Cumulative primed volume per channel (a, b)", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    flush_description = "Flush the flow reactor with solvent and report the operation progress."
    flush_projection = project_end_runtime(
        (),
        "Verify the flush job status and flushed_ml on {device}.",
    )
    flush_returns = {}
    if legacy:
        flush_description = "Flush the flow reactor with clean solvent to clear cross-batch carryover residue."
        flush_projection = project_end_runtime(
            ("reactor_clean",),
            "Verify reactor_clean and flushed_ml on {device} after flush_reactor.",
        )
        flush_returns["reactor_clean"] = {"description": "Whether cross-batch residue was cleared"}
    base_actions["flush_reactor"] = external_job(
        "flush_reactor",
        flush_description,
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "syrris_asiadiscovery", "flush_reactor"),
        validate=partial(_synthesis_official_validate, "syrris_asiadiscovery", "flush_reactor"),
        require=partial(_asia_pressure_check, "flush_reactor"),
        result=partial(_asia_flush_result, legacy=legacy),
        project_end=flush_projection,
        preconditions="Device idle, recovered, and flush pressure within pump limit.",
        returns=flush_returns | {
            "flushed_ml": {"description": "Cumulative clean solvent flushed", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    return base_actions


def _register_asia_official():
    base = stations.OPT_IN_STATIONS["syrris_asiadiscovery"]
    return register_official_station(
        base,
        public_state=_asia_public_state,
        faults={},
        actions=batch_physchem.DeferredActions(partial(_asia_official_actions, base)),
    )


@cache
def asia_flow_v1_station():
    """The frozen v1 view is selected by Session, outside the public mode registry."""
    asset = "syrris_asiadiscovery"
    return replace(
        stations.OPT_IN_MODES[asset, "official_ops"],
        public_state=partial(_asia_public_state, legacy=True),
        actions=batch_physchem.DeferredActions(
            partial(_asia_official_actions, stations.OPT_IN_STATIONS[asset], legacy=True),
        ),
    )


def register_stage3a1():
    """Register all four Stage 3A-1 official_ops stations in OPT_IN_MODES."""
    return (
        _register_lc1290_official(),
        _register_gc_official(),
        _register_monowave_official(),
        _register_asia_official(),
    )


STAGE3A1_STATIONS = register_stage3a1()
