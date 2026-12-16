"""Stage 3.4a official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the three Stage 3A-4a
non-biological automation instruments (aligned with docs/design/official_instrument_cli_plan.md
Section 10.1, docs/design/official_ops_stage3c4b_eval_spec.md, and strict validate_cli_guard
public-only lazy-import rules):
  - agilent_hs8697: synchronous open_hood/close_hood (oven_hood_open), AccessOpen interlock,
    cancellable leak_check and vent_loop
  - vacuum_concentrator: AccessLocked vacuum lid interlock on open_lid, cancellable
    precool_cold_trap and vent_chamber
  - tube_decapper: cancellable calibrate_torque (S2 hides torque drift/wear) and synchronous
    verify_cap_presence with auto-reset of caps_checked on load/unload/cycle
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import batch_analytical, batch_compound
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
    reject_official,
    require_door_closed,
)


# ---------------------------------------------------------------- field projections & fault tables

_HS_HOOD_FIELDS = ("oven_hood_open",)
_HS_LEAK_FIELDS = (
    "completed",
    "leak_checked",
    "leak_passed",
    "pressure_decay_psi_min",
    "limit_psi_min",
    "elapsed_s",
)
_HS_VENT_FIELDS = (
    "completed",
    "loop_vented",
    "loop_vented_s",
    "elapsed_s",
)

_MIVAC_PRECOOL_FIELDS = (
    "cold_trap_temp_c",
    "cold_trap_ready",
    "target_temperature_c",
    "elapsed_s",
)
_MIVAC_VENT_FIELDS = (
    "chamber_vented",
    "chamber_pressure_kpa",
    "elapsed_s",
)

# S2 anti-leak boundary: never expose hidden torque drift or driver wear fields.
_DECAP_CALIBRATE_FIELDS = (
    "torque_calibrated",
    "cycle_s",
)
_DECAP_VERIFY_FIELDS = (
    "tube_id",
    "cap_present",
    "closure",
    "holding_cap",
    "caps_checked",
)

_HS_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The 8697 headspace oven hood is open.",
        "call close_hood before leak_check, vent_loop, or run_sequence",
    ),
    "DeviceInStandby": fault_spec(
        "The connected 8890B GC is in standby.",
        "call condition_column on the GC before running headspace",
    ),
}

_MIVAC_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The vacuum concentrator lid is open.",
        "call close_lid before start_run",
    ),
    "AccessLocked": fault_spec(
        "The vacuum concentrator chamber is still under vacuum or running.",
        "wait for the run to end and call vent_chamber before open_lid",
    ),
}


# ---------------------------------------------------------------- lazy kernel constants & helpers

@cache
def _hs_constants():
    from labdojo.simulator.analytical import constants

    params = constants.PARAMETERS
    return (
        float(params["hs.leak_check_default_pressure_psi"]["value"]),
        float(params["hs.vent_loop_min_s"]["value"]),
    )


@cache
def _mivac_constants():
    from labdojo.simulator.compound_management import constants

    params = constants.PARAMETERS
    lo, hi = params["mivac.cold_trap_target_range_c"]["range"]
    return (
        float(lo),
        float(hi),
        float(params["mivac.cold_trap_default_c"]["value"]),
        float(params["mivac.cold_trap_ready_c"]["value"]),
        float(params["mivac.atmospheric_pressure_pa"]["value"]) / 1000.0,
    )


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def project(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return project


def _pick_nested_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in out and elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


# ---------------------------------------------------------------- agilent_hs8697

def _hs8697_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "oven_hood_open": False,
                "leak_checked": False,
                "leak_passed": False,
                "loop_vented": False,
                "loop_vented_s": 0.0,
            },
        )
    state = batch_analytical.public_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    state.update({
        "oven_hood_open": bool(ops["oven_hood_open"]),
        "leak_checked": bool(ops["leak_checked"]),
        "leak_passed": bool(ops["leak_passed"]),
        "loop_vented": bool(ops["loop_vented"]),
        "loop_vented_s": float(ops["loop_vented_s"]),
    })
    return state


def _hs8697_open_hood_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "open_hood", {})
    return pick(raw, _HS_HOOD_FIELDS)


def _hs8697_close_hood_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "close_hood", {})
    return pick(raw, _HS_HOOD_FIELDS)


_hs8697_require_hood_closed = require_door_closed(
    action_label="operation",
    field="oven_hood_open",
    error_id="AccessOpen",
    message="the oven hood of {device} is open",
    fix="call close_hood first",
    check="Verify that the oven hood of {device} is closed before starting.",
)


def _hs8697_leak_args(device, parameters, plate):
    default_psi, _ = _hs_constants()
    return {
        "pressure_psi": arg(
            "number",
            "headspace pneumatic leak-check test pressure",
            unit="psi",
            minimum=10.0,
            maximum=75.0,
            required=False,
        ) | {"default": default_psi},
    }


def _hs8697_vent_args(device, parameters, plate):
    _, default_s = _hs_constants()
    return {
        "duration_s": arg(
            "number",
            "sample loop and vent-line depressurization purge duration",
            unit="s",
            minimum=5.0,
            maximum=600.0,
            required=False,
        ) | {"default": default_s},
    }


def _hs8697_leak_result(record, elapsed_s):
    return pick(record, _HS_LEAK_FIELDS)


def _hs8697_vent_result(record, elapsed_s):
    return pick(record, _HS_VENT_FIELDS)


def _hs8697_run_require(view, values, checks):
    state = view["state"]
    if state.get("leak_passed") is not True:
        checks.append(
            f"Verify that leak_check has passed on {view['device']} to avoid pneumatic area loss and RSD drift."
        )
    if state.get("loop_vented") is not True:
        checks.append(
            f"Verify that vent_loop has completed on {view['device']} to clear sample-loop vapor carryover."
        )


def _register_hs8697_official():
    base = stations.OPT_IN_STATIONS["agilent_hs8697"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_hs8697_require_hood_closed, run_seq.require, _hs8697_run_require),
        preconditions=(
            "Sampler and connected GC idle and recovered, oven hood closed, GC method configured and not in standby; "
            "run leak_check and vent_loop before run_sequence for leak-free and carryover-free headspace injections."
        ),
    )
    actions["open_hood"] = immediate_action(
        "open_hood",
        "Open the 8697 headspace oven hood for inspection or service access.",
        apply=_hs8697_open_hood_apply,
        project=project_updates({"oven_hood_open": True}),
        preconditions="Device idle.",
        returns={"oven_hood_open": {"description": "Whether the oven hood is open"}},
    )
    actions["close_hood"] = immediate_action(
        "close_hood",
        "Close the 8697 headspace oven hood before leak testing, venting, or running a sequence.",
        apply=_hs8697_close_hood_apply,
        project=project_updates({"oven_hood_open": False}),
        preconditions="Device idle.",
        returns={"oven_hood_open": {"description": "Whether the oven hood is open"}},
    )
    actions["leak_check"] = external_job(
        "leak_check",
        "Run automated pneumatic pressure-decay leak check on the headspace flow path.",
        measurement=False,
        cancellable=True,
        arguments=_hs8697_leak_args,
        require=_hs8697_require_hood_closed,
        result=_hs8697_leak_result,
        project_end=project_end_runtime(
            ("leak_checked", "leak_passed"),
            "Verify leak_checked and leak_passed on {device} after leak_check completes or is cancelled.",
        ),
        preconditions="Device idle, recovered, and oven hood closed.",
        returns={
            "completed": {"description": "Whether the leak check completed full duration"},
            "leak_checked": {"description": "Whether a full leak check has completed"},
            "leak_passed": {"description": "Whether measured pressure decay passed the limit"},
            "pressure_decay_psi_min": {"description": "Measured pressure decay rate", "unit": "psi/min"},
            "limit_psi_min": {"description": "Maximum allowed pressure decay rate", "unit": "psi/min"},
            "elapsed_s": {"description": "Elapsed leak-check duration", "unit": "s"},
        },
    )
    actions["vent_loop"] = external_job(
        "vent_loop",
        "Depressurize and purge the headspace sample loop and vent line to clear residual analyte vapor.",
        measurement=False,
        cancellable=True,
        arguments=_hs8697_vent_args,
        require=_hs8697_require_hood_closed,
        result=_hs8697_vent_result,
        project_end=project_end_runtime(
            ("loop_vented", "loop_vented_s"),
            "Verify loop_vented and loop_vented_s on {device} after vent_loop completes or is cancelled.",
        ),
        preconditions="Device idle, recovered, and oven hood closed.",
        returns={
            "completed": {"description": "Whether the vent purge completed full requested duration"},
            "loop_vented": {"description": "Whether cumulative loop venting reached threshold"},
            "loop_vented_s": {"description": "Cumulative loop vent duration", "unit": "s"},
            "elapsed_s": {"description": "Elapsed vent duration for this job", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=_hs8697_public_state,
        faults=_HS_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- vacuum_concentrator

def _mivac_public_state(obj):
    if obj is None:
        _, _, _, _, atm_kpa = _mivac_constants()
        return preview_state(
            {
                "loaded": {str(pos): None for pos in range(1, 7)},
                "lid_open": True,
            },
            {
                "cold_trap_temp_c": 22.0,
                "cold_trap_ready": False,
                "chamber_vented": True,
                "chamber_pressure_kpa": atm_kpa,
            },
        )
    raw = batch_compound.public_state(obj)
    return {
        "state": raw["state"],
        "loaded": raw["loaded"],
        "lid_open": bool(raw["lid_open"]),
        "cold_trap_temp_c": float(raw["cold_trap_temp_c"]),
        "cold_trap_ready": bool(raw["cold_trap_ready"]),
        "chamber_vented": bool(raw["chamber_vented"]),
        "chamber_pressure_kpa": float(raw["chamber_pressure_kpa"]),
    }


def _mivac_precool_args(device, parameters, plate):
    lo, hi, default_c, _, _ = _mivac_constants()
    return {
        "target_temperature_c": arg(
            "number",
            "cold trap target temperature",
            unit="°C",
            minimum=lo,
            maximum=hi,
            required=False,
        ) | {"default": default_c},
    }


def _mivac_require_vented_for_open(view, values, checks):
    vented = view["state"].get("chamber_vented")
    if vented is False:
        reject_official(
            "AccessLocked",
            f"the chamber of {view['device']} is still under vacuum",
            "call vent_chamber before open_lid",
        )
    if vented is None:
        checks.append(
            f"Verify chamber_vented is true on {view['device']} before open_lid to avoid AccessLocked."
        )


def _mivac_start_require(view, values, checks):
    if view["state"].get("cold_trap_ready") is not True:
        checks.append(
            f"Verify precool_cold_trap has cooled {view['device']} below -40 °C to prevent bumping and exhaust loss."
        )


def _register_mivac_official():
    base = stations.OPT_IN_STATIONS["vacuum_concentrator"]
    actions = dict(base.actions)
    open_lid = actions["open_lid"]
    actions["open_lid"] = replace(
        open_lid,
        require=chain_requires(open_lid.require, _mivac_require_vented_for_open),
        preconditions="No run active and chamber vented to atmospheric pressure (call vent_chamber first if under vacuum).",
    )
    start_run = actions["start_run"]
    start_returns = start_run.returns | {
        "cold_trap_ready": {"description": "Whether cold trap was ready during the run"},
        "chamber_vented": {"description": "Whether the chamber is vented after the run"},
    }
    actions["start_run"] = replace(
        start_run,
        require=chain_requires(start_run.require, _mivac_start_require),
        project_end=_chain_projects(
            start_run.project_end,
            project_end_runtime(
                ("chamber_vented", "chamber_pressure_kpa"),
                "Verify chamber_vented and call vent_chamber on {device} before open_lid after start_run.",
            ),
        ),
        result=partial(_pick_nested_result, tuple(start_returns)),
        returns=start_returns,
        preconditions=(
            "Device idle, lid closed, at least one unsealed plate loaded, both baskets balanced (else Er07); "
            "run precool_cold_trap first to prevent bumping loss and call vent_chamber after run before open_lid."
        ),
    )
    actions["precool_cold_trap"] = external_job(
        "precool_cold_trap",
        "Precool the SpeedTrap cold trap condenser coils before vacuum concentration.",
        measurement=False,
        cancellable=True,
        arguments=_mivac_precool_args,
        result=partial(_pick_nested_result, _MIVAC_PRECOOL_FIELDS),
        project_end=project_end_runtime(
            ("cold_trap_temp_c", "cold_trap_ready"),
            "Verify cold_trap_temp_c and cold_trap_ready on {device} after precool_cold_trap.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "cold_trap_temp_c": {"description": "Cold trap temperature after cooling", "unit": "°C"},
            "cold_trap_ready": {"description": "Whether cold trap reached condensing threshold"},
            "target_temperature_c": {"description": "Requested cold trap target temperature", "unit": "°C"},
            "elapsed_s": {"description": "Elapsed precooling duration", "unit": "s"},
        },
    )
    actions["vent_chamber"] = external_job(
        "vent_chamber",
        "Vent the vacuum chamber to atmospheric pressure to release the lid vacuum interlock.",
        measurement=False,
        cancellable=True,
        result=partial(_pick_nested_result, _MIVAC_VENT_FIELDS),
        project_end=project_end_runtime(
            ("chamber_vented", "chamber_pressure_kpa"),
            "Verify chamber_vented and chamber_pressure_kpa on {device} after vent_chamber.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "chamber_vented": {"description": "Whether the chamber reached atmospheric pressure"},
            "chamber_pressure_kpa": {"description": "Chamber pressure after venting", "unit": "kPa"},
            "elapsed_s": {"description": "Elapsed venting duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=_mivac_public_state,
        faults=_MIVAC_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- tube_decapper

def _decapper_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "loaded": {"tube": None},
                "holding_cap": False,
            },
            {
                "torque_calibrated": False,
                "caps_checked": False,
            },
        )
    raw = batch_compound.public_state(obj)
    # S2 anti-leak boundary: expose only torque_calibrated and caps_checked, never hidden drift or wear.
    return {
        "state": raw["state"],
        "loaded": raw["loaded"],
        "holding_cap": bool(raw["holding_cap"]),
        "torque_calibrated": bool(raw["torque_calibrated"]),
        "caps_checked": bool(raw["caps_checked"]),
    }


def _decapper_verify_apply(session, device, values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, "verify_cap_presence")
    return pick(reply["result"], _DECAP_VERIFY_FIELDS)


def _decapper_cycle_require(view, values, checks):
    if view["state"].get("torque_calibrated") is not True:
        checks.append(
            f"Verify calibrate_torque has completed on {view['device']} before cycling to avoid leaky cap seals."
        )
    if view["state"].get("caps_checked") is not True:
        checks.append(
            f"Verify verify_cap_presence has been run on {view['device']} for the currently loaded tube."
        )


def _decapper_reset_caps_project(view, values, checks):
    view["state"]["caps_checked"] = False


def _register_decapper_official():
    base = stations.OPT_IN_STATIONS["tube_decapper"]
    actions = dict(base.actions)
    for verb in ("load_labware", "unload_labware"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            project=_chain_projects(act.project, _decapper_reset_caps_project),
        )
    cycle = actions["cycle"]
    actions["cycle"] = replace(
        cycle,
        require=chain_requires(cycle.require, _decapper_cycle_require),
        project_end=_chain_projects(cycle.project_end, _decapper_reset_caps_project),
        returns=cycle.returns | {
            "torque_calibrated": {"description": "Whether driver torque was calibrated before cycling"},
            "caps_checked": {"description": "Cap presence verification state after cycle (auto-reset to false)"},
        },
        preconditions=(
            "Device idle, screw-cap tube loaded at tube (cap diameter 11 to 40 mm); "
            "run calibrate_torque before cycling and verify_cap_presence after loading or cycling."
        ),
    )
    actions["calibrate_torque"] = external_job(
        "calibrate_torque",
        "Calibrate the cap driver torque to factory specification before decapping or recapping.",
        measurement=False,
        cancellable=False,
        result=partial(_pick_nested_result, _DECAP_CALIBRATE_FIELDS),
        project_end=project_end_runtime(
            ("torque_calibrated",),
            "Verify torque_calibrated on {device} after calibrate_torque completes.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "torque_calibrated": {"description": "Whether driver torque calibration completed"},
            "cycle_s": {"description": "Elapsed torque calibration duration", "unit": "s"},
        },
    )
    actions["verify_cap_presence"] = immediate_action(
        "verify_cap_presence",
        "Inspect the loaded screw-cap tube to verify cap presence and closure state.",
        apply=_decapper_verify_apply,
        project=project_updates({"caps_checked": True}),
        preconditions="Device idle, recovered, and a screw-cap tube loaded at tube.",
        returns={
            "tube_id": {"description": "Inspected tube ID"},
            "cap_present": {"description": "Whether a cap is currently seated on the tube"},
            "closure": {"description": "Tube closure state: capped, open, or loose"},
            "holding_cap": {"description": "Whether the decapper gripper currently holds a cap"},
            "caps_checked": {"description": "Whether cap presence verification completed for the current tube state"},
        },
    )
    return register_official_station(
        base,
        public_state=_decapper_public_state,
        faults={},
        actions=actions,
    )


def register_stage34a():
    """Register all three Stage 3.4a official_ops stations in OPT_IN_MODES."""
    return (
        _register_hs8697_official(),
        _register_mivac_official(),
        _register_decapper_official(),
    )


STAGE34A_STATIONS = register_stage34a()
