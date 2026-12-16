"""Stage 3.3d official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the final seven
non-biological instruments (aligned with docs/design/official_instrument_cli_plan.md
Section 9.0 to 9.7, with strict validate_cli_guard public-only access and S2
hiding of mt_mp70 temperature_offset_c and multichannel waste_* solute fields):
  - metrohm_899: cancellable condition_cell and cancellable determine
  - mt_mp70: cancellable verify_temperature_standard (temp_verified only),
    indicated furnace_temperature_c in °C, and cancellable start_analysis
  - sms_dvs: cancellable tare_pan, dry_purge, and load/unload state resets
  - elementar_varioel: cancellable run_blank_conditioning
  - shimadzu_tocl: cancellable sparge_purge
  - liquid_handler_8ch: synchronous home_head, load_tips, eject_tips (no waste_*),
    and interlocked transfer
  - liquid_handler_96: synchronous home_head, load_tips, eject_tips (no waste_*),
    and interlocked transfer
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import ValidationError, arg

from .. import batch_analytical, batch_physchem, multichannel as cli_multichannel
from ..batch_common import external_job
from ..common import StationAction
from .common import (
    chain_requires,
    fault_spec,
    merge_faults,
    physchem_official_args,
    physchem_official_validate,
    pick,
    preview_state,
    project_end_runtime,
    register_official_station,
    reject_official,
)


# ---------------------------------------------------------------- field projections & fault tables

_KF_CONDITION_FIELDS = ("cell_conditioned", "drift_ug_min")
_MP70_VERIFY_FIELDS = ("standard", "temp_verified")
_EA_PREPARATION_FIELDS = ("blank_conditioned", "conditioned_s")
_EA_CONDITION_FIELDS = (*_EA_PREPARATION_FIELDS, "elapsed_s")
_DVS_LEGACY_TARE_FIELDS = ("pan_tared", "balance_offset_mg")
_DVS_LEGACY_PURGE_FIELDS = ("chamber_purged", "residual_moisture_mg")
_TOC_PURGE_FIELDS = ("sparge_purged", "sparge_purged_s", "elapsed_s")
_TOC_LEGACY_PURGE_FIELDS = ("sparge_purged", "sparge_purged_s", "ic_carryover_mg_l", "elapsed_s")

_LH_HOME_FIELDS = ("homed", "elapsed_s", "total_elapsed_s")
_LH_LOAD_FIELDS = ("channels", "tips_used", "tips_remaining", "elapsed_s", "total_elapsed_s")
_LH_EJECT_FIELDS = ("channels", "ejected_tips", "elapsed_s", "total_elapsed_s")

_LH_OFFICIAL_FAULTS = {
    "HeadNotHomed": fault_spec(
        "The multichannel pipette gantry and plungers have not been homed.",
        "call home_head first",
    ),
    "TipsAlreadyMounted": fault_spec(
        "One or more selected channels already have mounted tips.",
        "call eject_tips first or use tip=reuse",
    ),
    "TipRackExhausted": fault_spec(
        "Insufficient tips or full tip racks remain for this command.",
        "reduce channels or check tips_remaining",
    ),
    "NoTipsMounted": fault_spec(
        "One or more selected channels have no mounted tips.",
        "call load_tips first",
    ),
}


# ---------------------------------------------------------------- lazy kernel constants

@cache
def _ea_constants():
    from labdojo.simulator.analytical_extra import constants

    raw = constants.PARAMETERS["ea.unconditioned_blank_mg"]["value"]
    return (
        float(constants.PARAMETERS["ea.blank_conditioning_s"]["value"]),
        {"C": float(raw["C"]), "N": float(raw["N"])},
    )


@cache
def _dvs_constants():
    from labdojo.simulator.physchem import instruments_solid_state as phy_ss

    return (
        float(phy_ss.DVS_UNTARED_OFFSET_MG),
        float(phy_ss.DVS_UNPURGED_CHAMBER_WATER_MG),
    )


@cache
def _toc_constants():
    from labdojo.simulator.analytical_extra import constants

    return (
        float(constants.PARAMETERS["toc.sparge_purge_s"]["value"]),
        float(constants.PARAMETERS["toc.unpurged_ic_carryover_mg_l"]["value"]),
    )


@cache
def _toc_purge_duration():
    return _toc_constants()[0]


@cache
def _lh_durations():
    from labdojo.simulator import multichannel as sim_mc

    params = sim_mc.MULTICHANNEL_PARAMETERS
    return (
        float(params["multichannel.home_duration_s"]["value"]),
        float(params["multichannel.tip_pickup_s"]["value"]),
        float(params["multichannel.tip_eject_s"]["value"]),
    )


# ---------------------------------------------------------------- metrohm_899

def _kf_public_state(obj):
    if obj is None:
        return preview_state({"tray": {}}, {"cell_conditioned": False})
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state["cell_conditioned"] = bool(raw["cell_conditioned"])
    return state


def _kf_evaluator_state(obj):
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    return batch_physchem.evaluator_state(obj) | {
        "conditioning": pick(raw, ("cell_conditioned", "excess_drift_ug_min")),
    }


def _kf_condition_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return pick(raw, _KF_CONDITION_FIELDS)


def _kf_determine_require(view, values, checks):
    if view["state"].get("cell_conditioned") is not True:
        checks.append(
            f"Verify that the measured drift on {view['device']} is below start_drift before determining."
        )


def _kf_official_actions(base_station):
    actions = dict(base_station.actions)
    determine = actions["determine"]
    actions["determine"] = replace(
        determine,
        cancel="cancel",
        require=chain_requires(_kf_determine_require, determine.require),
        preconditions=(
            "Device idle and recovered; vials loaded at every requested position; "
            "run condition_cell first so background drift is below start_drift."
        ),
    )
    actions["condition_cell"] = external_job(
        "condition_cell",
        "Condition the coulometric KF cell and dry carrier-gas path until background drift reaches baseline.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "metrohm_899", "condition_cell"),
        validate=partial(physchem_official_validate, "metrohm_899", "condition_cell"),
        result=_kf_condition_result,
        project_end=project_end_runtime(
            ("cell_conditioned",),
            "Verify cell_conditioned and the measured drift in the condition_cell result on {device}.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "cell_conditioned": {"description": "Whether cell conditioning is complete"},
            "drift_ug_min": {"description": "Total measured background drift", "unit": "µg/min"},
        },
    )
    return actions


def _register_kf_official():
    base = replace(stations.OPT_IN_STATIONS["metrohm_899"], evaluator_state=_kf_evaluator_state)
    return register_official_station(
        base,
        public_state=_kf_public_state,
        faults={},
        actions=batch_physchem.DeferredActions(partial(_kf_official_actions, base)),
    )


# ---------------------------------------------------------------- mt_mp70

def _mp70_public_state(obj):
    if obj is None:
        return preview_state({"tray": {}}, {"temp_verified": False, "furnace_temperature_c": None})
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    # Project the nominal instrument indication; keep the sensor offset and sample temperature private.
    state["temp_verified"] = bool(raw["temp_verified"])
    state["furnace_temperature_c"] = raw["furnace_temperature_c"]
    return state


def _mp70_verify_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    # S2 anti-shortcut boundary: suppress temperature_offset_c from agent-visible receipts.
    return pick(raw, _MP70_VERIFY_FIELDS)


def _mp70_start_require(view, values, checks):
    if view["state"].get("temp_verified") is not True:
        checks.append(
            f"Verify that verify_temperature_standard has completed on {view['device']} before start_analysis."
        )


def _mp70_official_actions(base_station):
    actions = dict(base_station.actions)
    start_analysis = actions["start_analysis"]
    actions["start_analysis"] = replace(
        start_analysis,
        cancel="cancel",
        require=chain_requires(_mp70_start_require, start_analysis.require),
        project_end=project_end_runtime(
            ("furnace_temperature_c",),
            "Verify furnace_temperature_c on {device} after start_analysis completes or is cancelled.",
        ),
        preconditions=(
            "Device idle and recovered; at least one capillary loaded; end_temperature above start_temperature; "
            "run verify_temperature_standard first for calibrated furnace readings."
        ),
    )
    actions["verify_temperature_standard"] = external_job(
        "verify_temperature_standard",
        "Verify and adjust the MP70 furnace temperature scale against a certified melting-point reference standard.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "mt_mp70", "verify_temperature_standard"),
        validate=partial(physchem_official_validate, "mt_mp70", "verify_temperature_standard"),
        result=_mp70_verify_result,
        project_end=project_end_runtime(
            ("temp_verified", "furnace_temperature_c"),
            "Verify temp_verified and furnace_temperature_c on {device} after verify_temperature_standard completes or is cancelled.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "standard": {"description": "Certified melting-point reference standard used"},
            "temp_verified": {"description": "Whether furnace temperature scale verification succeeded"},
        },
    )
    return actions


def _register_mp70_official():
    base = stations.OPT_IN_STATIONS["mt_mp70"]
    return register_official_station(
        base,
        public_state=_mp70_public_state,
        faults={},
        actions=batch_physchem.DeferredActions(partial(_mp70_official_actions, base)),
    )


# ---------------------------------------------------------------- sms_dvs

def _dvs_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = {"pan_tared": False, "chamber_purged": False}
        if legacy:
            untared_mg, unpurged_mg = _dvs_constants()
            defaults.update(balance_offset_mg=untared_mg, residual_moisture_mg=unpurged_mg)
        return preview_state({"tray": {}}, defaults)
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update(pan_tared=bool(raw["pan_tared"]), chamber_purged=bool(raw["chamber_purged"]))
    if legacy:
        state.update(
            balance_offset_mg=float(raw["balance_offset_mg"]),
            residual_moisture_mg=float(raw["residual_moisture_mg"]),
        )
    return state


def _dvs_evaluator_state(obj):
    evidence = batch_physchem.evaluator_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    evidence["station_hidden"]["preparation"] = pick(raw, ("balance_offset_mg", "residual_moisture_mg"))
    return evidence


def _dvs_tare_result(record, elapsed_s, *, legacy=False):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return pick(raw, _DVS_LEGACY_TARE_FIELDS if legacy else ("pan_tared",))


def _dvs_purge_result(record, elapsed_s, *, legacy=False):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    return pick(raw, _DVS_LEGACY_PURGE_FIELDS if legacy else ("chamber_purged",))


def _dvs_start_require(view, values, checks):
    state = view["state"]
    if state.get("pan_tared") is not True or state.get("chamber_purged") is not True:
        checks.append(
            f"Verify that tare_pan and dry_purge have completed on {view['device']} before start_method."
        )


def _dvs_project_load(base_project, view, values, checks, *, legacy=False):
    if base_project is not None:
        base_project(view, values, checks)
    view["state"]["chamber_purged"] = False
    if legacy:
        _, unpurged_mg = _dvs_constants()
        view["state"]["residual_moisture_mg"] = unpurged_mg


def _dvs_project_unload(base_project, view, values, checks, *, legacy=False):
    if base_project is not None:
        base_project(view, values, checks)
    view["state"].update(pan_tared=False, chamber_purged=False)
    if legacy:
        untared_mg, unpurged_mg = _dvs_constants()
        view["state"].update(balance_offset_mg=untared_mg, residual_moisture_mg=unpurged_mg)


def _dvs_official_actions(base_station, *, legacy=False):
    actions = dict(base_station.actions)
    load = actions["load_labware"]
    actions["load_labware"] = replace(
        load,
        project=partial(_dvs_project_load, load.project, legacy=legacy),
    )
    unload = actions["unload_labware"]
    actions["unload_labware"] = replace(
        unload,
        project=partial(_dvs_project_unload, unload.project, legacy=legacy),
    )
    start_method = actions["start_method"]
    actions["start_method"] = replace(
        start_method,
        cancel="cancel",
        require=chain_requires(_dvs_start_require, start_method.require),
        preconditions=(
            "Device idle and recovered; sample loaded on the pan; max_stage_time >= min_stage_time; "
            "run tare_pan and dry_purge before start_method to avoid balance offset and residual moisture bias."
        ),
    )
    tare_fields = _DVS_LEGACY_TARE_FIELDS if legacy else ("pan_tared",)
    tare_check = (
        "Verify pan_tared and balance_offset_mg on {device} after tare_pan."
        if legacy
        else "Verify pan_tared on {device} after tare_pan."
    )
    tare_returns = {
        "pan_tared": {"description": "Whether the microbalance pan tare completed"},
    }
    if legacy:
        tare_returns["balance_offset_mg"] = {"description": "Remaining balance zero offset", "unit": "mg"}
    actions["tare_pan"] = external_job(
        "tare_pan",
        "Zero and tare the DVS microbalance pan offset before sorption measurement.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "sms_dvs", "tare_pan"),
        validate=partial(physchem_official_validate, "sms_dvs", "tare_pan"),
        result=partial(_dvs_tare_result, legacy=legacy),
        project_end=project_end_runtime(tare_fields, tare_check),
        preconditions="Device idle and recovered.",
        returns=tare_returns,
    )
    purge_fields = _DVS_LEGACY_PURGE_FIELDS if legacy else ("chamber_purged",)
    purge_check = (
        "Verify chamber_purged and residual_moisture_mg on {device} after dry_purge."
        if legacy
        else "Verify chamber_purged on {device} after dry_purge."
    )
    purge_returns = {
        "chamber_purged": {"description": "Whether chamber and pan residual moisture cleared"},
    }
    if legacy:
        purge_returns["residual_moisture_mg"] = {"description": "Remaining pre-adsorbed moisture", "unit": "mg"}
    actions["dry_purge"] = external_job(
        "dry_purge",
        "Purge the DVS chamber and pan with dry nitrogen (0 %RH) to remove residual pre-adsorbed moisture.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "sms_dvs", "dry_purge"),
        validate=partial(physchem_official_validate, "sms_dvs", "dry_purge"),
        result=partial(_dvs_purge_result, legacy=legacy),
        project_end=project_end_runtime(purge_fields, purge_check),
        preconditions="Device idle and recovered.",
        returns=purge_returns,
    )
    return actions


def _dvs_station(*, legacy=False):
    raw_base = stations.OPT_IN_STATIONS["sms_dvs"]
    base = raw_base if legacy else replace(raw_base, evaluator_state=_dvs_evaluator_state)
    return replace(
        base,
        layout_opt_in=True,
        public_state=partial(_dvs_public_state, legacy=legacy),
        faults=merge_faults(base.faults, {}),
        actions=batch_physchem.DeferredActions(partial(_dvs_official_actions, base, legacy=legacy)),
    )


def _register_dvs_official():
    return stations.register(_dvs_station(legacy=False), mode="official_ops")


@cache
def dvs_sorption_v1_station():
    """Reproduce the frozen version 1 DVS projection without advertising it as a CLI mode."""
    return _dvs_station(legacy=True)


# ---------------------------------------------------------------- elementar_varioel

def _ea_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = {"blank_conditioned": False, "conditioned_s": 0.0}
        if legacy:
            _, blank_mg = _ea_constants()
            defaults["residual_blank_mg"] = dict(blank_mg)
        return preview_state({"positions": {}}, defaults)
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update(pick(ops, _EA_PREPARATION_FIELDS))
    if legacy:
        state.update(pick(ops, ("residual_blank_mg",)))
    return state


def _ea_evaluator_state(obj):
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    return batch_analytical.evaluator_state(obj) | {
        "station_hidden": {"preparation": pick(ops, (*_EA_PREPARATION_FIELDS, "residual_blank_mg"))},
    }


def _ea_cond_args(device, parameters, plate):
    default_s, _ = _ea_constants()
    return {
        "duration_s": arg("number", "blank conditioning duration", unit="s",
                          minimum=30.0, maximum=1200.0, required=False) | {"default": default_s},
    }


def _ea_cond_result(record, elapsed_s, *, legacy=False):
    fields = (*_EA_CONDITION_FIELDS, "residual_blank_mg") if legacy else _EA_CONDITION_FIELDS
    return pick(record, fields)


def _ea_run_require(view, values, checks):
    if view["state"].get("blank_conditioned") is not True:
        checks.append(
            f"Verify that run_blank_conditioning has completed on {view['device']} to clear C/N blank bias."
        )


def _ea_station(*, legacy=False):
    base = stations.OPT_IN_STATIONS["elementar_varioel"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_ea_run_require, run_seq.require),
        preconditions=(
            "Device idle and recovered; prepared tin capsules loaded within sample limits; "
            "run run_blank_conditioning first to clear combustion and reduction tube C/N blank."
        ),
    )
    state_fields = _EA_PREPARATION_FIELDS
    check = "Verify blank_conditioned and conditioned_s on {device} after run_blank_conditioning."
    returns = {
        "blank_conditioned": {"description": "Whether tube blank conditioning reached threshold"},
        "conditioned_s": {"description": "Cumulative blank conditioning duration", "unit": "s"},
        "elapsed_s": {"description": "Elapsed conditioning duration", "unit": "s"},
    }
    if legacy:
        state_fields = (*state_fields, "residual_blank_mg")
        check = "Verify blank_conditioned, conditioned_s, and residual_blank_mg on {device} after run_blank_conditioning."
        returns["residual_blank_mg"] = {"description": "Remaining unconditioned C and N blank mass", "unit": "mg"}
    actions["run_blank_conditioning"] = external_job(
        "run_blank_conditioning",
        "Run high-temperature blank conditioning cycles on the combustion and reduction tubes to remove C/N background.",
        measurement=False,
        cancellable=True,
        arguments=_ea_cond_args,
        result=partial(_ea_cond_result, legacy=legacy),
        project_end=project_end_runtime(state_fields, check),
        preconditions="Device idle and recovered.",
        returns=returns,
    )
    return replace(
        base,
        public_state=partial(_ea_public_state, legacy=legacy),
        evaluator_state=base.evaluator_state if legacy else _ea_evaluator_state,
        actions=actions,
    )


def _register_ea_official():
    return stations.register(_ea_station(), mode="official_ops")


@cache
def ea_chns_v1_station():
    """Reproduce the frozen task projection without advertising it as a CLI mode."""
    return _ea_station(legacy=True)


# ---------------------------------------------------------------- shimadzu_tocl

def _toc_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = {"sparge_purged": False, "sparge_purged_s": 0.0}
        if legacy:
            _, carryover = _toc_constants()
            defaults["ic_carryover_mg_l"] = carryover
        return preview_state({"positions": {}}, defaults)
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update(sparge_purged=bool(ops["sparge_purged"]), sparge_purged_s=float(ops["sparge_purged_s"]))
    if legacy:
        state["ic_carryover_mg_l"] = float(ops["ic_carryover_mg_l"])
    return state


def _toc_evaluator_state(obj):
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    return batch_analytical.evaluator_state(obj) | {
        "station_hidden": {
            "preparation": pick(ops, ("sparge_purged", "sparge_purged_s", "ic_carryover_mg_l")),
        },
    }


def _toc_purge_args(device, parameters, plate):
    default_s = _toc_purge_duration()
    return {
        "duration_s": arg("number", "pre-sequence sparge purge duration", unit="s",
                          minimum=15.0, maximum=900.0, required=False) | {"default": default_s},
    }


def _toc_purge_result(record, elapsed_s, *, legacy=False):
    return pick(record, _TOC_LEGACY_PURGE_FIELDS if legacy else _TOC_PURGE_FIELDS)


def _toc_run_require(view, values, checks):
    if view["state"].get("sparge_purged") is not True:
        checks.append(
            f"Verify that sparge_purge has completed on {view['device']} to clear residual IC carryover."
        )


def _toc_station(*, legacy=False):
    raw_base = stations.OPT_IN_STATIONS["shimadzu_tocl"]
    base = raw_base if legacy else replace(raw_base, evaluator_state=_toc_evaluator_state)
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_toc_run_require, run_seq.require),
        description=(
            run_seq.description
            + " For NPOC or TOC, use sparge_purge before the sequence and verify sparge_purged to reduce carryover."
            " The simulator accepts unconditioned sequences, which may yield biased results."
            " The NPOC method setting sparge_time controls sample sparging during the sequence."
        ),
    )
    purge_state_fields = ("sparge_purged", "sparge_purged_s", "ic_carryover_mg_l") if legacy else (
        "sparge_purged", "sparge_purged_s",
    )
    purge_check = (
        "Verify sparge_purged, sparge_purged_s, and ic_carryover_mg_l on {device} after sparge_purge."
        if legacy
        else "Verify sparge_purged and sparge_purged_s on {device} after sparge_purge."
    )
    purge_returns = {
        "sparge_purged": {"description": "Whether pre-sequence sparge purge reached threshold"},
        "sparge_purged_s": {"description": "Cumulative sparge purge duration", "unit": "s"},
        "elapsed_s": {"description": "Elapsed sparge purge duration", "unit": "s"},
    }
    if legacy:
        purge_returns["ic_carryover_mg_l"] = {"description": "Remaining inorganic carbon carryover", "unit": "mg/L"}
    actions["sparge_purge"] = external_job(
        "sparge_purge",
        "Condition the simulated sparge-gas line and acidification chamber to reduce inorganic carbon carryover.",
        measurement=False,
        cancellable=True,
        arguments=_toc_purge_args,
        result=partial(_toc_purge_result, legacy=legacy),
        project_end=project_end_runtime(purge_state_fields, purge_check),
        preconditions="Device idle and recovered.",
        returns=purge_returns,
    )
    return replace(
        base,
        layout_opt_in=True,
        public_state=partial(_toc_public_state, legacy=legacy),
        faults=merge_faults(base.faults, {}),
        actions=actions,
    )


def _register_toc_official():
    return stations.register(_toc_station(legacy=False), mode="official_ops")


@cache
def tocl_npoc_v1_station():
    """Reproduce the frozen version 1 TOC-L projection without advertising it as a CLI mode."""
    return _toc_station(legacy=True)


# ---------------------------------------------------------------- liquid_handler_8ch & liquid_handler_96

def _lh_public_state(obj):
    if obj is None:
        return preview_state(
            {"tips_remaining": 0, "mounted_channels": []},
            {
                "homed": False,
                "tips_loaded": [],
                "tips_dirty": [],
                "carryover_events": 0,
                "ejected_tips": 0,
            },
        )
    state = cli_multichannel.public_state(obj)
    status = obj.kernel.get_status()
    # S2 anti-leak boundary: never expose waste_ul, waste_dye_nmol, or waste_components.
    state.update({
        "homed": bool(status["homed"]),
        "tips_loaded": list(status["tips_loaded"]),
        "tips_dirty": list(status["tips_dirty"]),
        "carryover_events": int(status["carryover_events"]),
        "ejected_tips": int(status["ejected_tips"]),
    })
    return state


def _lh_channel_args(count, device, parameters, plate):
    if count == 96:
        return {}
    return {
        "channels": arg("string", "channel range or comma-separated channel numbers from 1 to 8",
                        required=False) | {"default": "1-8"},
    }


# Opentrons Python API §Partial Tip Pickup: 8-channel SINGLE, PARTIAL_COLUMN, and ALL layouts.
_LH8_PICKUP_SELECTION = (
    "Use 1-8 for all nozzles, 1 (A1) or 8 (H1) for a single nozzle, or "
    "2 to 7 consecutive nozzles ending at 8 (H1), for example 5-8."
)


def _lh_load_channel_args(count, device, parameters, plate):
    specs = _lh_channel_args(count, device, parameters, plate)
    if count == 8:
        specs["channels"]["description"] = (
            "Channel range or comma-separated channel numbers. " + _LH8_PICKUP_SELECTION
            + " Partial pickup uses a compatible tip rack placed directly on the deck."
        )
    return specs


def _lh_validate_load_layout(count, _view, values):
    if count != 8:
        return
    try:
        selected = cli_multichannel.channels_from_arg(count, values)
    except ValidationError:
        raise ValidationError("channels", "Invalid Flex 8-channel pickup layout", _LH8_PICKUP_SELECTION) from None
    if selected != (1,) and selected != tuple(range(selected[0], 9)):
        raise ValidationError("channels", "Unsupported Flex 8-channel pickup layout", _LH8_PICKUP_SELECTION)


def _lh_validate_channels(count, view, values):
    cli_multichannel.channels_from_arg(count, values)


def _lh_home_duration(values):
    home_s, _, _ = _lh_durations()
    return home_s


def _lh_load_duration(values):
    _, pickup_s, _ = _lh_durations()
    return pickup_s


def _lh_eject_duration(values):
    _, _, eject_s = _lh_durations()
    return eject_s


def _lh_load_charges(count, values, pricing, view=None):
    selected = cli_multichannel.channels_from_arg(count, values)
    return {"actions": 1}, {"tips": len(selected)}


def _lh_require_homed(view):
    if view["state"].get("homed") is not True:
        reject_official(
            "HeadNotHomed",
            f"{view['device']} head has not been homed",
            "call home_head first",
        )


def _lh_require_load_tips(count, view, values, checks):
    _lh_require_homed(view)
    selected = cli_multichannel.channels_from_arg(count, values)
    state = view["state"]
    loaded = set(state.get("tips_loaded", ()))
    already = [ch for ch in selected if ch in loaded]
    if already:
        reject_official(
            "TipsAlreadyMounted",
            f"channels {', '.join(map(str, already))} already have mounted tips",
            "call eject_tips first or use tip=reuse",
        )
    if int(state.get("tips_remaining", 0)) < len(selected):
        reject_official(
            "TipRackExhausted",
            f"need {len(selected)} tips, {state.get('tips_remaining', 0)} remaining",
            "reduce channels or check tips_remaining",
        )


def _lh_require_eject_tips(count, view, values, checks):
    _lh_require_homed(view)
    selected = cli_multichannel.channels_from_arg(count, values)
    loaded = set(view["state"].get("tips_loaded", ()))
    missing = [ch for ch in selected if ch not in loaded]
    if missing:
        reject_official(
            "NoTipsMounted",
            f"channels {', '.join(map(str, missing))} have no mounted tips",
            "call load_tips first",
        )


def _lh_require_transfer(count, view, values, checks):
    _lh_require_homed(view)
    if values.get("tip", "new") == "new":
        selected = cli_multichannel.channels_from_arg(count, values)
        state = view["state"]
        mounted = set(state.get("tips_loaded", ())) | set(state.get("mounted_channels", ()))
        already = [ch for ch in selected if ch in mounted]
        if already:
            reject_official(
                "TipsAlreadyMounted",
                f"channels {', '.join(map(str, already))} already have mounted tips",
                "call eject_tips first or use tip=reuse",
            )


def _lh_project_home(view, values, _checks=None):
    view["state"]["homed"] = True


def _lh_project_load(count, view, values, _checks=None):
    selected = cli_multichannel.channels_from_arg(count, values)
    state = view["state"]
    state["tips_remaining"] = max(0, int(state.get("tips_remaining", 0)) - len(selected))
    loaded = set(state.get("tips_loaded", ())) | set(selected)
    mounted = set(state.get("mounted_channels", ())) | set(selected)
    dirty = set(state.get("tips_dirty", ())) - set(selected)
    state["tips_loaded"] = sorted(loaded)
    state["mounted_channels"] = sorted(mounted)
    state["tips_dirty"] = sorted(dirty)


def _lh_project_eject(count, view, values, _checks=None):
    selected = cli_multichannel.channels_from_arg(count, values)
    selected_set = set(selected)
    state = view["state"]
    state["tips_loaded"] = sorted(set(state.get("tips_loaded", ())) - selected_set)
    state["mounted_channels"] = sorted(set(state.get("mounted_channels", ())) - selected_set)
    state["tips_dirty"] = sorted(set(state.get("tips_dirty", ())) - selected_set)
    state["ejected_tips"] = int(state.get("ejected_tips", 0)) + len(selected)


def _lh_project_transfer(count, base_project, view, values, checks=None):
    if base_project is not None:
        if checks is None:
            base_project(view, values)
        else:
            base_project(view, values, checks)
    selected = cli_multichannel.channels_from_arg(count, values)
    state = view["state"]
    loaded = set(state.get("tips_loaded", ()))
    dirty = set(state.get("tips_dirty", ()))
    dirty_at_start = [ch for ch in selected if ch in dirty]
    if values.get("tip", "new") == "new":
        loaded.update(selected)
    dirty.update(selected)
    state["tips_loaded"] = sorted(loaded)
    state["tips_dirty"] = sorted(dirty)
    state["carryover_events"] = int(state.get("carryover_events", 0)) + len(dirty_at_start)


def _lh_home_apply(session, device, values):
    from labdojo.simulator import multichannel as sim_mc

    workcell = session.workcell
    obj = session.station_object(device)
    before_time_s = workcell.time_s
    kernel_mark = obj.kernel.snapshot()
    try:
        with session.synchronous_clock():
            try:
                raw = obj.kernel.home_head()
            except sim_mc.OfficialOpsError as error:
                raise cli_multichannel.translate_official_error(error) from None
            workcell.time_s += float(raw["elapsed_s"])
    except Exception:
        obj.kernel.restore(kernel_mark)
        workcell.time_s = before_time_s
        raise
    return pick(raw, _LH_HOME_FIELDS)


def _lh_load_apply(count, session, device, values):
    from labdojo.simulator import multichannel as sim_mc

    selected = cli_multichannel.channels_from_arg(count, values)
    workcell = session.workcell
    obj = session.station_object(device)
    before_time_s = workcell.time_s
    before_tips = obj.tips_remaining
    before_mounted = obj.mounted_channels
    kernel_mark = obj.kernel.snapshot()
    tips_used = 0
    try:
        with session.synchronous_clock():
            try:
                raw = obj.kernel.load_tips(list(selected) if count == 8 else None)
            except sim_mc.OfficialOpsError as error:
                raise cli_multichannel.translate_official_error(error) from None
            tips_used = int(raw["tips_used"])
            obj.tips_remaining = int(raw["tips_remaining"])
            obj.mounted_channels = obj.mounted_channels.union(raw["channels"])
            workcell.time_s += float(raw["elapsed_s"])
    except Exception:
        obj.kernel.restore(kernel_mark)
        obj.tips_remaining = before_tips
        obj.mounted_channels = before_mounted
        workcell.time_s = before_time_s
        tips_used = 0
        raise
    finally:
        session.charge({"tips": tips_used})
    return pick(raw, _LH_LOAD_FIELDS)


def _lh_eject_apply(count, session, device, values):
    from labdojo.simulator import multichannel as sim_mc

    selected = cli_multichannel.channels_from_arg(count, values)
    workcell = session.workcell
    obj = session.station_object(device)
    before_time_s = workcell.time_s
    before_mounted = obj.mounted_channels
    kernel_mark = obj.kernel.snapshot()
    try:
        with session.synchronous_clock():
            try:
                raw = obj.kernel.eject_tips(list(selected) if count == 8 else None)
            except sim_mc.OfficialOpsError as error:
                raise cli_multichannel.translate_official_error(error) from None
            obj.mounted_channels = obj.mounted_channels - set(raw["channels"])
            workcell.time_s += float(raw["elapsed_s"])
    except Exception:
        obj.kernel.restore(kernel_mark)
        obj.mounted_channels = before_mounted
        workcell.time_s = before_time_s
        raise
    # S2 anti-leak boundary: never expose waste_ul, waste_dye_nmol, or waste_components.
    return pick(raw, _LH_EJECT_FIELDS)


def _register_multichannel_official(asset, count):
    base = stations.STATIONS[asset]
    actions = dict(base.actions)
    transfer = actions["transfer"]
    actions["transfer"] = replace(
        transfer,
        require=chain_requires(partial(_lh_require_transfer, count), transfer.require),
        project=partial(_lh_project_transfer, count, transfer.project),
        preflight_project=partial(_lh_project_transfer, count, transfer.preflight_project),
        preconditions=(
            "Head homed with home_head; fresh tips loaded via load_tips (use tip=reuse) or mount with tip=new "
            "only when selected channels have no mounted tips; eject dirty tips via eject_tips before changing "
            "reagents to avoid wall-film carryover. " + transfer.preconditions
        ),
    )
    actions["home_head"] = StationAction(
        name="home_head",
        description="Home the multichannel pipette gantry and plungers before tip pickup or liquid transfer.",
        synchronous=True,
        needs_plate=False,
        nominal_duration=_lh_home_duration,
        preflight_project=_lh_project_home,
        project=_lh_project_home,
        apply=_lh_home_apply,
        preconditions="Device idle.",
        returns={
            "homed": {"description": "Whether the pipette gantry and plungers are homed"},
            "elapsed_s": {"description": "Homing cycle duration", "unit": "s"},
            "total_elapsed_s": {"description": "Cumulative official_ops elapsed time on this head", "unit": "s"},
        },
    )
    actions["load_tips"] = StationAction(
        name="load_tips",
        description=(
            "Mount fresh tips onto selected channels of the 8-channel head."
            if count == 8
            else "Mount a full rack of 96 fresh tips onto all nozzles of the 96-channel head."
        ),
        synchronous=True,
        needs_plate=False,
        arguments=partial(_lh_load_channel_args, count),
        validate=partial(_lh_validate_load_layout, count),
        charges=partial(_lh_load_charges, count),
        budget=("tips",),
        nominal_duration=_lh_load_duration,
        require=partial(_lh_require_load_tips, count),
        preflight_project=partial(_lh_project_load, count),
        project=partial(_lh_project_load, count),
        apply=partial(_lh_load_apply, count),
        preconditions="Head homed, selected channels empty, and enough tips available.",
        returns={
            "channels": {"description": "Channel numbers onto which fresh tips were mounted"},
            "tips_used": {"description": "Tips consumed by this pickup"},
            "tips_remaining": {"description": "Tips remaining after this pickup"},
            "elapsed_s": {"description": "Tip pickup duration", "unit": "s"},
            "total_elapsed_s": {"description": "Cumulative official_ops elapsed time on this head", "unit": "s"},
        },
    )
    actions["eject_tips"] = StationAction(
        name="eject_tips",
        description=(
            "Eject mounted tips from selected channels into waste and clear dirty tip state."
            if count == 8
            else "Eject all 96 mounted tips into waste and clear dirty tip state."
        ),
        synchronous=True,
        needs_plate=False,
        arguments=partial(_lh_channel_args, count),
        validate=partial(_lh_validate_channels, count),
        nominal_duration=_lh_eject_duration,
        require=partial(_lh_require_eject_tips, count),
        preflight_project=partial(_lh_project_eject, count),
        project=partial(_lh_project_eject, count),
        apply=partial(_lh_eject_apply, count),
        preconditions="Head homed and all selected channels currently have mounted tips.",
        returns={
            "channels": {"description": "Channel numbers whose tips were ejected"},
            "ejected_tips": {"description": "Number of tips ejected by this command"},
            "elapsed_s": {"description": "Tip ejection duration", "unit": "s"},
            "total_elapsed_s": {"description": "Cumulative official_ops elapsed time on this head", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=_lh_public_state,
        faults=_LH_OFFICIAL_FAULTS,
        actions=actions,
    )


def register_stage3d():
    """Register all seven Stage 3.3d official_ops stations in OPT_IN_MODES."""
    return (
        _register_kf_official(),
        _register_mp70_official(),
        _register_dvs_official(),
        _register_ea_official(),
        _register_toc_official(),
        _register_multichannel_official("liquid_handler_8ch", 8),
        _register_multichannel_official("liquid_handler_96", 96),
    )


STAGE3D_STATIONS = register_stage3d()
