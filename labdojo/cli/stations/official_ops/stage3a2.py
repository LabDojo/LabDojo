"""Stage 3A-2 official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the four Stage 3A-2
non-biological instruments (aligned with docs/design/official_instrument_cli_plan.md
Section 7.0 and 7.5 to 7.8, with strict validate_cli_guard public-only access):
  - thermo_dionexintegrion (Chromeleon): cancellable purge, equilibrate, plus
    suppressor_on, suppressor_off, standby
  - agilent_1260sfc (OpenLab CDS): cancellable purge, equilibrate, plus standby
  - shimadzu_icpms2030 (LabSolutions ICPMS): cancellable ignite_plasma, auto_tune,
    plus extinguish_plasma, standby
  - ta_tga5500 (TRIOS): open_cell_lid, close_cell_lid (faulted-safe), standby,
    plus cancellable equilibrate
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
    physchem_official_args,
    physchem_official_validate,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    require_door_closed,
    require_flag,
    require_not_standby,
)


# ---------------------------------------------------------------- field projections & fault tables

_IC_PURGE_FIELDS = ("purged_volume_ml", "lines_primed")
_IC_EQUILIBRATE_FIELDS = ("column_volumes", "equilibrated", "standby")
_IC_STANDBY_FIELDS = ("mode", "standby", "suppressor_on", "equilibrated")

_SFC_PURGE_FIELDS = ("purged_volume_ml", "lines_primed")
_SFC_EQUILIBRATE_FIELDS = ("column_volumes", "equilibrated", "standby")
_SFC_STANDBY_FIELDS = ("mode", "standby", "equilibrated")

_ICP_IGNITE_FIELDS = ("plasma_ignited", "standby", "elapsed_s")
_ICP_TUNE_FIELDS = ("tuned", "tuned_s", "elapsed_s")
_ICP_EXTINGUISH_FIELDS = ("plasma_ignited", "tuned")
_ICP_STANDBY_FIELDS = ("mode", "standby", "plasma_ignited", "tuned")

_TGA_LID_FIELDS = ("cell_lid_open", "purged", "equilibrated", "standby", "furnace_temperature_c")
_TGA_STANDBY_FIELDS = ("standby", "equilibrated")
_TGA_EQUILIBRATE_FIELDS = ("furnace_temperature_c", "purged", "equilibrated", "standby")

_IC_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The Dionex Integrion HPIC is in standby.",
        "call equilibrate before running a sequence or enabling the suppressor",
    ),
}

_SFC_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The 1260 Infinity III SFC is in standby.",
        "call equilibrate before running a sequence",
    ),
}

_ICP_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The Shimadzu ICPMS-2030 is in standby.",
        "call ignite_plasma before running",
    ),
    "PlasmaNotIgnited": fault_spec(
        "The argon ICP plasma is not ignited.",
        "call ignite_plasma before running",
    ),
}

_TGA_OFFICIAL_FAULTS = {
    "CellLidOpen": fault_spec(
        "The TGA furnace lid is open.",
        "call close_cell_lid first",
    ),
    "DeviceInStandby": fault_spec(
        "The TGA furnace is in standby.",
        "call equilibrate before running",
    ),
}


@cache
def _ic_suppressor_actuation_s():
    from labdojo.simulator.analytical_extra import constants

    return float(constants.PARAMETERS["ic.suppressor_actuation_s"]["value"])


@cache
def _tga_constants():
    from labdojo.simulator.physchem import instruments_titration_thermal as phy_tt

    return (float(phy_tt.TGA_LID_ACTUATION_S), 22.0)


# ---------------------------------------------------------------- thermo_dionexintegrion

_IC_TELEMETRY_FIELDS = ("system_pressure_psi", "conductivity_us_cm", "suppressor_current_ma")


def _legacy_ic_v1_v2(session):
    return (
        getattr(session, "task", None) == "official_ops_ic_suppress_v1"
        and getattr(session, "task_version", 1) <= 2
    )


def _ic_setup(base_setup, session, device):
    obj = base_setup(session, device)
    obj.expose_ic_telemetry = not _legacy_ic_v1_v2(session)
    return obj


def _ic_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "lines_primed": False,
                "equilibrated": False,
                "equilibrated_cv": 0.0,
                "suppressor_on": False,
                "standby": False,
                "system_pressure_psi": 0.0,
                "conductivity_us_cm": 0.0,
                "suppressor_current_ma": 0.0,
            },
        )
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update({
        "lines_primed": bool(ops["lines_primed"]),
        "equilibrated": bool(ops["equilibrated"]),
        "equilibrated_cv": float(ops["equilibrated_cv"]),
        "suppressor_on": bool(ops["suppressor_on"]),
        "standby": bool(ops["standby"]),
    })
    if getattr(obj, "expose_ic_telemetry", True):
        state.update(pick(ops, _IC_TELEMETRY_FIELDS))
    return state


def _ic_purge_args(device, parameters, plate):
    return {
        "flow": arg("number", "purge flow rate", unit="mL/min",
                    minimum=0.1, maximum=5.0, required=False) | {"default": 2.0},
        "duration_min": arg("number", "purge duration", unit="min",
                            minimum=0.1, maximum=60.0, required=False) | {"default": 2.0},
    }


def _ic_equilibrate_args(device, parameters, plate):
    return {
        "duration_min": arg("number", "equilibration duration", unit="min",
                            minimum=0.1, maximum=120.0, required=False) | {"default": 10.0},
    }


def _ic_equilibrate_require(view, values, checks):
    checks.append(f"Verify that equilibration pressure on {view['device']} stays within PressureLimit.")


def _ic_purge_result(record, elapsed_s):
    return pick(record, _IC_PURGE_FIELDS)


def _ic_equilibrate_result(record, elapsed_s):
    return pick(record, _IC_EQUILIBRATE_FIELDS)


def _ic_suppressor_duration(values):
    return _ic_suppressor_actuation_s()


def _ic_suppressor_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return {"suppressor_on": bool(raw["suppressor_on"])}


_ic_suppressor_on_apply = partial(_ic_suppressor_apply, "suppressor_on")
_ic_suppressor_off_apply = partial(_ic_suppressor_apply, "suppressor_off")


def _ic_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _IC_STANDBY_FIELDS)


_ic_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate before running a sequence or enabling the suppressor",
    check="Verify that {device} is out of standby before running.",
)


def _register_ic_official():
    base = stations.OPT_IN_STATIONS["thermo_dionexintegrion"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_ic_require_not_standby, run_seq.require),
        returns={
            **run_seq.returns,
            "injections": {"description": (
                "Run labdojo result JOB for per-injection records. Each row has a calibration array. "
                "Each curve has analyte, points (concentration in mg/L and response from the integrated CD peak in "
                "µS·min/cm), slope in peak-area units per mg/L, intercept in peak-area units, and dimensionless "
                "r_squared. The row also reports the modeled max_pressure_psi and the start-of-run "
                "background_conductivity_us_cm."
            )},
        },
        preconditions=(
            "Device idle, recovered and not in standby; vials in the tray; "
            "purge lines, equilibrate column, and enable the suppressor for low-background conductivity."
        ),
    )
    actions["purge"] = external_job(
        "purge",
        "Prime and purge the Integrion HPIC pump and EGC lines to remove entrained air bubbles.",
        measurement=False,
        cancellable=True,
        arguments=_ic_purge_args,
        result=_ic_purge_result,
        project_end=project_end_runtime(
            ("lines_primed", "equilibrated", "equilibrated_cv"),
            "Verify lines_primed, equilibrated, and equilibrated_cv on {device} after purge.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "purged_volume_ml": {"description": "Volume pumped during this purge", "unit": "mL"},
            "lines_primed": {"description": "Whether pump and EGC lines reached priming threshold"},
        },
    )
    actions["equilibrate"] = external_job(
        "equilibrate",
        "Equilibrate the IonPac AS18 column at the active flow, KOH concentration, and column temperature.",
        measurement=False,
        cancellable=True,
        arguments=_ic_equilibrate_args,
        require=_ic_equilibrate_require,
        result=_ic_equilibrate_result,
        project_end=project_end_runtime(
            ("standby", "equilibrated", "equilibrated_cv"),
            "Verify standby, equilibrated, and equilibrated_cv on {device} after equilibrate.",
        ),
        preconditions="Device idle, recovered, and column pressure within PressureLimit.",
        returns={
            "column_volumes": {"description": "Cumulative column volumes flushed at current method"},
            "equilibrated": {"description": "Whether the column reached equilibration threshold"},
            "standby": {"description": "Whether the IC remains in standby"},
        },
    )
    actions["suppressor_on"] = immediate_action(
        "suppressor_on",
        "Enable the ADRS 600 electrolytic suppressor to reduce KOH eluent background conductivity. "
        "The suppressor_current method setting is a setpoint in mA.",
        require=_ic_require_not_standby,
        apply=_ic_suppressor_on_apply,
        duration=_ic_suppressor_duration,
        project=project_updates({"suppressor_on": True}),
        preconditions="Device idle, recovered, and not in standby.",
        returns={"suppressor_on": {"description": "Whether the electrolytic suppressor is enabled"}},
    )
    actions["suppressor_off"] = immediate_action(
        "suppressor_off",
        "Disable the ADRS 600 electrolytic suppressor.",
        apply=_ic_suppressor_off_apply,
        duration=_ic_suppressor_duration,
        project=project_updates({"suppressor_on": False}),
        preconditions="Device idle and recovered.",
        returns={"suppressor_on": {"description": "Whether the electrolytic suppressor is enabled"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Enter standby, disable the suppressor, and clear equilibration. "
        "Use read to check standby, suppressor_on, equilibrated, equilibrated_cv, "
        "system_pressure_psi, conductivity_us_cm, and suppressor_current_ma.",
        apply=_ic_standby_apply,
        project=project_updates({
            "standby": True,
            "suppressor_on": False,
            "equilibrated": False,
            "equilibrated_cv": 0.0,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Operating mode entered"},
            "standby": {"description": "Whether the IC is in standby"},
            "suppressor_on": {"description": "Whether the electrolytic suppressor remains enabled"},
            "equilibrated": {"description": "Whether the column remains equilibrated"},
        },
    )
    station = replace(base, setup=partial(_ic_setup, base.setup))
    return register_official_station(
        station,
        public_state=_ic_public_state,
        faults=_IC_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- agilent_1260sfc

def _sfc_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "lines_primed": False,
                "equilibrated": False,
                "equilibrated_cv": 0.0,
                "standby": False,
            },
        )
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update({
        "lines_primed": bool(ops["lines_primed"]),
        "equilibrated": bool(ops["equilibrated"]),
        "equilibrated_cv": float(ops["equilibrated_cv"]),
        "standby": bool(ops["standby"]),
    })
    return state


def _sfc_purge_args(device, parameters, plate):
    return {
        "flow": arg("number", "purge flow rate", unit="mL/min",
                    minimum=0.001, maximum=5.0, required=False) | {"default": 2.0},
        "duration_min": arg("number", "purge duration", unit="min",
                            minimum=0.1, maximum=60.0, required=False) | {"default": 2.0},
        "purge_valve": arg("boolean", "open bypass purge valve (false routes through column)",
                           required=False) | {"default": True},
    }


def _sfc_purge_require(view, values, checks):
    if values.get("purge_valve", True) is False:
        checks.append(
            f"Verify that closed-valve purge pressure on {view['device']} stays within PressureLimit."
        )


def _sfc_equilibrate_args(device, parameters, plate):
    return {
        "duration_min": arg("number", "equilibration duration", unit="min",
                            minimum=0.1, maximum=120.0, required=False) | {"default": 5.0},
    }


def _sfc_equilibrate_require(view, values, checks):
    checks.append(f"Verify that equilibration pressure on {view['device']} stays within PressureLimit.")


def _sfc_purge_result(record, elapsed_s):
    return pick(record, _SFC_PURGE_FIELDS)


def _sfc_equilibrate_result(record, elapsed_s):
    return pick(record, _SFC_EQUILIBRATE_FIELDS)


def _sfc_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _SFC_STANDBY_FIELDS)


_sfc_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate before running a sequence",
    check="Verify that {device} is out of standby before running.",
)


def _register_sfc_official():
    base = stations.OPT_IN_STATIONS["agilent_1260sfc"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_sfc_require_not_standby, run_seq.require),
        preconditions=(
            "Device idle, recovered and not in standby; vials in the tray; "
            "purge pumps and equilibrate CO2 density, BPR, and modifier composition before injecting."
        ),
    )
    actions["purge"] = external_job(
        "purge",
        "Prime and purge the SFC CO2 and modifier pumps to eliminate entrained gas noise.",
        measurement=False,
        cancellable=True,
        arguments=_sfc_purge_args,
        require=_sfc_purge_require,
        result=_sfc_purge_result,
        project_end=project_end_runtime(
            ("lines_primed", "equilibrated", "equilibrated_cv"),
            "Verify lines_primed, equilibrated, and equilibrated_cv on {device} after purge.",
        ),
        preconditions="Device idle and recovered (open purge_valve to avoid column overpressure).",
        returns={
            "purged_volume_ml": {"description": "Volume pumped during this purge", "unit": "mL"},
            "lines_primed": {"description": "Whether pump lines reached priming threshold"},
        },
    )
    actions["equilibrate"] = external_job(
        "equilibrate",
        "Equilibrate supercritical CO2 density, back pressure regulator, and modifier composition.",
        measurement=False,
        cancellable=True,
        arguments=_sfc_equilibrate_args,
        require=_sfc_equilibrate_require,
        result=_sfc_equilibrate_result,
        project_end=project_end_runtime(
            ("standby", "equilibrated", "equilibrated_cv"),
            "Verify standby, equilibrated, and equilibrated_cv on {device} after equilibrate.",
        ),
        preconditions="Device idle, recovered, and system pressure within PressureLimit.",
        returns={
            "column_volumes": {"description": "Cumulative column volumes flushed at current method"},
            "equilibrated": {"description": "Whether the column reached equilibration threshold"},
            "standby": {"description": "Whether the SFC remains in standby"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Enter SFC standby and clear equilibration. Read standby to confirm the device state. "
        "The state and command receipt carry no live pressure or depressurization confirmation.",
        apply=_sfc_standby_apply,
        project=project_updates({
            "standby": True,
            "equilibrated": False,
            "equilibrated_cv": 0.0,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Operating mode entered"},
            "standby": {"description": "Whether the SFC is in standby"},
            "equilibrated": {"description": "Whether the column remains equilibrated"},
        },
    )
    return register_official_station(
        base,
        public_state=_sfc_public_state,
        faults=_SFC_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- shimadzu_icpms2030

def _icp_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "plasma_ignited": False,
                "tuned": False,
                "tuned_s": 0.0,
                "standby": False,
            },
        )
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update({
        "plasma_ignited": bool(ops["plasma_ignited"]),
        "tuned": bool(ops["tuned"]),
        "tuned_s": float(ops["tuned_s"]),
        "standby": bool(ops["standby"]),
    })
    return state


def _icp_tune_args(device, parameters, plate):
    return {
        "duration_s": arg("number", "auto-tune duration", unit="s",
                          minimum=10.0, maximum=300.0, required=False) | {"default": 60.0},
    }


def _icp_ignite_result(record, elapsed_s):
    return pick(record, _ICP_IGNITE_FIELDS)


def _icp_tune_result(record, elapsed_s):
    return pick(record, _ICP_TUNE_FIELDS)


def _icp_extinguish_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "extinguish_plasma", {})
    return pick(raw, _ICP_EXTINGUISH_FIELDS)


def _icp_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _ICP_STANDBY_FIELDS)


_icp_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call ignite_plasma before running",
    check="Verify that {device} is out of standby before running.",
)
_icp_require_plasma_ignited = require_flag(
    "plasma_ignited",
    False,
    error_id="PlasmaNotIgnited",
    message="{device} plasma is not ignited",
    fix="call ignite_plasma before running",
    check="Verify that argon plasma is ignited on {device} before running.",
)


def _register_icp_official():
    base = stations.OPT_IN_STATIONS["shimadzu_icpms2030"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_icp_require_not_standby, _icp_require_plasma_ignited, run_seq.require),
        preconditions=(
            "Device idle, recovered, not in standby, and plasma ignited; vials in the tray; "
            "run auto_tune after ignition or RF/gas changes for full sensitivity and oxide suppression."
        ),
    )
    actions["ignite_plasma"] = external_job(
        "ignite_plasma",
        "Purge the torch and ignite the argon ICP plasma (must run to completion to ignite).",
        measurement=False,
        cancellable=True,
        result=_icp_ignite_result,
        project_end=project_end_runtime(
            ("plasma_ignited", "standby"),
            "Verify plasma_ignited and standby on {device} after ignite_plasma completes or is cancelled.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "plasma_ignited": {"description": "Whether the argon ICP plasma is ignited"},
            "standby": {"description": "Whether the ICP-MS remains in standby"},
            "elapsed_s": {"description": "Elapsed ignition duration", "unit": "s"},
        },
    )
    actions["extinguish_plasma"] = immediate_action(
        "extinguish_plasma",
        "Extinguish the argon ICP plasma and clear lens tuning state.",
        apply=_icp_extinguish_apply,
        project=project_updates({
            "plasma_ignited": False,
            "tuned": False,
            "tuned_s": 0.0,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "plasma_ignited": {"description": "Whether the argon ICP plasma remains ignited"},
            "tuned": {"description": "Whether lens tuning remains valid"},
        },
    )
    actions["auto_tune"] = external_job(
        "auto_tune",
        "Optimize torch alignment and ion lens voltages for full sensitivity and oxide suppression.",
        measurement=False,
        cancellable=True,
        arguments=_icp_tune_args,
        require=_icp_require_plasma_ignited,
        result=_icp_tune_result,
        project_end=project_end_runtime(
            ("tuned", "tuned_s"),
            "Verify tuned and tuned_s on {device} after auto_tune.",
        ),
        preconditions="Device idle, recovered, and plasma ignited.",
        returns={
            "tuned": {"description": "Whether auto-tune reached the required duration"},
            "tuned_s": {"description": "Cumulative tuning time at active RF/gas settings", "unit": "s"},
            "elapsed_s": {"description": "Elapsed auto-tune duration", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Extinguish plasma and put the ICP-MS into standby.",
        apply=_icp_standby_apply,
        project=project_updates({
            "standby": True,
            "plasma_ignited": False,
            "tuned": False,
            "tuned_s": 0.0,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Operating mode entered"},
            "standby": {"description": "Whether the ICP-MS is in standby"},
            "plasma_ignited": {"description": "Whether the argon ICP plasma remains ignited"},
            "tuned": {"description": "Whether lens tuning remains valid"},
        },
    )
    return register_official_station(
        base,
        public_state=_icp_public_state,
        faults=_ICP_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- ta_tga5500

def _tga_setup(base_setup, session, device):
    obj = base_setup(session, device)
    obj.expose_tga_v2_readout = getattr(session, "task_version", 1) >= 2
    return obj


def _tga_public_state(obj):
    if obj is None:
        _, ambient_c = _tga_constants()
        return preview_state(
            {"tray": {}},
            {
                "cell_lid_open": True,
                "purged": False,
                "equilibrated": False,
                "standby": False,
                "furnace_temperature_c": ambient_c,
                "weight_mg": None,
                "sample_purge_flow_ml_min": 0.0,
                "balance_purge_flow_ml_min": 10.0,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "cell_lid_open": bool(raw["cell_lid_open"]),
        "purged": bool(raw["purged"]),
        "equilibrated": bool(raw["equilibrated"]),
        "standby": bool(raw["standby"]),
        "furnace_temperature_c": float(raw["furnace_temperature_c"]),
    })
    if getattr(obj, "expose_tga_v2_readout", False):
        state.update({
            "weight_mg": raw["weight_mg"],
            "sample_purge_flow_ml_min": raw["sample_purge_flow_ml_min"],
            "balance_purge_flow_ml_min": raw["balance_purge_flow_ml_min"],
        })
    return state


def _tga_lid_duration(values):
    lid_s, _ = _tga_constants()
    return lid_s


def _tga_lid_apply(verb, session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return pick(raw, _TGA_LID_FIELDS)


_tga_open_lid_apply = partial(_tga_lid_apply, "open_cell_lid")
_tga_close_lid_apply = partial(_tga_lid_apply, "close_cell_lid")


def _tga_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _TGA_STANDBY_FIELDS)


def _tga_equilibrate_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return pick(raw, _TGA_EQUILIBRATE_FIELDS)


_tga_require_lid_closed = require_door_closed(
    action_label="equilibrate",
    field="cell_lid_open",
    error_id="CellLidOpen",
    message="{device} furnace lid is open; close before equilibrating",
    fix="call close_cell_lid first",
)
_tga_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate before running",
    check="Verify that {device} is out of standby before running.",
)
def _tga_project_telemetry(base_project, updates):
    def project(view, values, checks):
        base_project(view, values, checks)
        if "weight_mg" in view["state"]:
            view["state"].update(updates)
    return project


def _tga_project_end_telemetry(base_project_end):
    def project_end(view, checks):
        base_project_end(view, checks)
        if "weight_mg" in view["state"]:
            view["state"]["weight_mg"] = None
            view["state"]["sample_purge_flow_ml_min"] = None
            view["state"]["balance_purge_flow_ml_min"] = None
    return project_end


_tga_equilibrate_project_end = _tga_project_end_telemetry(project_end_runtime(
    ("furnace_temperature_c", "purged", "equilibrated", "standby"),
    "Verify furnace_temperature_c, purged, equilibrated, and standby on {device} after equilibrate.",
))


def _tga_official_actions(base_station):
    base_actions = dict(base_station.actions)
    run_seq = base_actions["run_sequence"]
    base_actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_tga_require_not_standby, run_seq.require),
        preconditions=(
            "Device idle, recovered and not in standby; pans loaded at every requested position; "
            "close furnace lid and equilibrate under configured purge gas to avoid oxidation and buoyancy drift."
        ),
    )
    base_actions["open_cell_lid"] = immediate_action(
        "open_cell_lid",
        "Open the TGA furnace lid (resets purged and equilibrated; allowed when faulted).",
        allow_faulted=True,
        apply=_tga_open_lid_apply,
        duration=_tga_lid_duration,
        project=_tga_project_telemetry(
            project_updates({"cell_lid_open": True, "purged": False, "equilibrated": False}),
            {"weight_mg": None, "sample_purge_flow_ml_min": 0.0, "balance_purge_flow_ml_min": None},
        ),
        preconditions="Device idle (faulted allowed).",
        returns={
            "cell_lid_open": {"description": "Whether the TGA furnace lid is open"},
            "purged": {"description": "Whether inert purge atmosphere is active"},
            "equilibrated": {"description": "Whether thermal and purge equilibrium is active"},
            "standby": {"description": "Whether the TGA furnace is in standby"},
            "furnace_temperature_c": {"description": "Current furnace temperature", "unit": "°C"},
        },
    )
    base_actions["close_cell_lid"] = immediate_action(
        "close_cell_lid",
        "Close the TGA furnace lid before purging and equilibrating (allowed when faulted).",
        allow_faulted=True,
        apply=_tga_close_lid_apply,
        duration=_tga_lid_duration,
        project=_tga_project_telemetry(
            project_updates({"cell_lid_open": False}),
            {"weight_mg": None, "sample_purge_flow_ml_min": None, "balance_purge_flow_ml_min": None},
        ),
        preconditions="Device idle (faulted allowed).",
        returns={
            "cell_lid_open": {"description": "Whether the TGA furnace lid is open"},
            "purged": {"description": "Whether inert purge atmosphere is active"},
            "equilibrated": {"description": "Whether thermal and purge equilibrium is active"},
            "standby": {"description": "Whether the TGA furnace is in standby"},
            "furnace_temperature_c": {"description": "Current furnace temperature", "unit": "°C"},
        },
    )
    base_actions["standby"] = immediate_action(
        "standby",
        "Put the TGA furnace into standby (returns to ambient and clears purge and equilibration).",
        apply=_tga_standby_apply,
        project=_tga_project_telemetry(
            project_updates(
                {"standby": True, "purged": False, "equilibrated": False},
                runtime_fields=("furnace_temperature_c",),
                check_template="Verify furnace_temperature_c returned to ambient on {device} after standby.",
            ),
            {"weight_mg": None, "sample_purge_flow_ml_min": 0.0, "balance_purge_flow_ml_min": 0.0},
        ),
        preconditions="Device idle and recovered.",
        returns={
            "standby": {"description": "Whether the TGA furnace is in standby"},
            "equilibrated": {"description": "Whether thermal equilibrium remains active"},
        },
    )
    base_actions["equilibrate"] = external_job(
        "equilibrate",
        "Equilibrate the closed TGA furnace at temperature while purging with the configured purge gas.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "ta_tga5500", "equilibrate"),
        validate=partial(physchem_official_validate, "ta_tga5500", "equilibrate"),
        require=_tga_require_lid_closed,
        result=_tga_equilibrate_result,
        project_end=_tga_equilibrate_project_end,
        preconditions="Device idle, recovered, and furnace lid closed.",
        returns={
            "furnace_temperature_c": {"description": "Furnace temperature after equilibration", "unit": "°C"},
            "purged": {"description": "Whether inert purge atmosphere succeeded"},
            "equilibrated": {"description": "Whether furnace reached thermal and purge equilibrium"},
            "standby": {"description": "Whether the TGA furnace remains in standby"},
        },
    )
    return base_actions


def _register_tga_official():
    base = stations.OPT_IN_STATIONS["ta_tga5500"]
    return register_official_station(
        replace(base, setup=partial(_tga_setup, base.setup)),
        public_state=_tga_public_state,
        faults=_TGA_OFFICIAL_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_tga_official_actions, base)),
    )


def register_stage3a2():
    return (
        _register_ic_official(),
        _register_sfc_official(),
        _register_icp_official(),
        _register_tga_official(),
    )


STAGE3A2_STATIONS = register_stage3a2()
