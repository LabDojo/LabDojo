"""Stage 3.4b batch 2 official_ops CLI station adapters (OPT_IN_MODES, 35 -> 38).

Registers explicit ``cli_mode = "official_ops"`` stations for the final three
non-biological automation instruments (strictly excluding cell_imager and all
biological workflows):
  - rgb_imager (Molecular Devices ImageXpress Pico non-bio transmitted RGB dye imaging):
    opt-in base capture plus official_ops cancellable calibrate_white_balance, synchronous
    autofocus_plate, cancellable capture with PlateSealed interlock, and strict S2 hiding
    of white_level_offset_dn / effective_white_level_offset_dn / defocus_blend.
  - acoustic_dispenser (Beckman Coulter Echo 650): synchronous home_transducer,
    cancellable degas_coupling_fluid, TransducerNotHomed/SurveyRequired interlocks,
    source-swap survey_valid invalidation, and strict S2 hiding of bubble_attenuation /
    cv_multiplier / delivered_ul / true_volume_ul.
  - reagent_dispenser (Thermo Scientific Multidrop Combi): synchronous empty_cassette,
    cancellable flush_cassette, cassette_primed/cassette_clean state exposure, and strict
    S2 hiding of line_ul / line_components / clog / carryover / delivered_ul.
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import START_COMMANDS, ValidationError, arg

from .. import batch_compound
from ..batch_common import external_job
from ..common import Station, StationAction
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
    require_flag,
)


# ---------------------------------------------------------------- field projections & fault tables

_RGB_STATE_FIELDS = ("white_balance_calibrated", "focus_locked")
_RGB_WB_FIELDS = ("white_balance_calibrated",)
_RGB_AUTOFOCUS_FIELDS = ("plate_id", "focus_locked")
_RGB_CAPTURE_FIELDS = ("well", "width", "height", "encoding", "rows", "cancelled")
_RGB_BASE_CAPTURE_FIELDS = ("well", "width", "height", "encoding", "rows")

_ECHO_HOME_FIELDS = ("transducer_homed",)
_ECHO_DEGAS_FIELDS = ("coupling_degassed", "coupling_degas_s")

_MD_EMPTY_FIELDS = ("cassette_primed", "cassette_clean")
_MD_FLUSH_FIELDS = ("cassette_primed", "cassette_clean", "flushed_volume_ul")

_RGB_OFFICIAL_FAULTS = {
    "PlateSealed": fault_spec(
        "The microplate is sealed and cannot be imaged in transmitted RGB mode.",
        "peel the plate seal before capturing",
    ),
    "CarrierMissing": fault_spec(
        "No microplate is seated on the RGB imager nest.",
        "move an unsealed plate to the imager nest first",
    ),
}

_ECHO_OFFICIAL_FAULTS = {
    "TransducerNotHomed": fault_spec(
        "The acoustic transducer XY stage has not been homed.",
        "call home_transducer before survey or transfer",
    ),
    "SurveyRequired": fault_spec(
        "The loaded Echo source plate has not been surveyed since loading.",
        "call survey after loading the source plate",
    ),
}


# ---------------------------------------------------------------- lazy kernel constants

@cache
def _rgb_wb_duration_s():
    from labdojo.simulator import plate_devices as pd

    return float(pd.OFFICIAL_OPS_PARAMETERS["rgb_imager.white_balance_duration_s"]["value"])


@cache
def _echo_degas_default_s():
    from labdojo.simulator.compound_management import constants as cm_const

    return float(cm_const.PARAMETERS["echo.degas_duration_s"]["value"])


@cache
def _md_flush_default_ul():
    from labdojo.simulator.compound_management import constants as cm_const

    return float(cm_const.PARAMETERS["multidrop.flush_min_volume_ul"]["value"])


def _translate_plate_official_error(error):
    error_id = getattr(error, "error_id", None) or "CommandRejected"
    fix = getattr(error, "fix", None) or "inspect read <device> before retrying"
    reject_official(error_id, str(error), fix)


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def combined(*args):
        for hook in active:
            hook(*args)

    return combined


def _pick_nested_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


# ---------------------------------------------------------------- rgb_imager (opt-in base & official_ops)

_RGB_START = START_COMMANDS["rgb_imager"]["capture"]


def _rgb_capture_args(_device, _parameters, _plate):
    return _RGB_START.arguments


def _rgb_base_capture_start(device_obj, values, _settings):
    return device_obj.start_capture(values["well"])


def _rgb_base_capture_result(record, _elapsed_s):
    raw = record.get("result")
    return pick(raw, _RGB_BASE_CAPTURE_FIELDS) if isinstance(raw, dict) else {}


def _build_rgb_base_station():
    """Register opt-in non-official base station for rgb_imager (leaves pilot mode untouched)."""
    return Station(
        "rgb_imager",
        layout_opt_in=True,
        actions={
            "capture": StationAction(
                name="capture",
                description=_RGB_START.description,
                synchronous=False,
                category="reads",
                measurement=True,
                budget=("reads",),
                kernel_action=_RGB_START.action,
                arguments=_rgb_capture_args,
                start=_rgb_base_capture_start,
                result=_rgb_base_capture_result,
                preconditions="Plate seated at this device and device idle.",
                returns={
                    "well": {"description": "Imaged well position"},
                    "width": {"description": "Image width in pixels"},
                    "height": {"description": "Image height in pixels"},
                    "encoding": {"description": "Pixel row encoding format"},
                    "rows": {"description": "Hex-encoded RGB8 image rows"},
                },
            ),
        },
    )


def _rgb_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _rgb_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.inspect()["time_s"]):
        obj.advance_to(native_s)


def _rgb_job_record(obj, _device, kernel_id):
    return obj.job_result(kernel_id)


def _rgb_job_end(obj, _device, kernel_id):
    return float(obj.job_result(kernel_id)["expected_finish_s"])


def _rgb_stop(obj, _device, _kernel_id):
    return obj.cancel(now_s=float(obj.inspect()["time_s"]))


def _rgb_public_state(obj):
    if obj is None:
        return preview_state(
            {"plate_id": None, "plate_seal": None},
            {
                "white_balance_calibrated": False,
                "focus_locked": False,
            },
        )
    # S2 boundary: never expose white_level_offset_dn, effective_white_level_offset_dn, or defocus_blend.
    return pick(obj.inspect(), _RGB_STATE_FIELDS)


def _rgb_wb_args(_device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            "white-balance calibration duration",
            unit="s",
            exclusive_minimum=0.0,
            maximum=600.0,
            required=False,
        ) | {"default": _rgb_wb_duration_s()},
    }


def _rgb_wb_start(device_obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.calibrate_white_balance(duration_s=values.get("duration_s"))
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)


def _rgb_wb_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _RGB_WB_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _rgb_autofocus_require(view, _values, checks):
    state = view["state"]
    plate_id = state.get("plate_id")
    if plate_id is None:
        reject_official(
            "CarrierMissing",
            f"{view['device']} has no plate loaded",
            "move a plate to the imager nest before autofocus_plate",
        )
    elif plate_id == "runtime_check":
        checks.append(f"Verify a plate is seated on {view['device']} before autofocus_plate.")


def _rgb_autofocus_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.autofocus_plate(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)
    return pick(raw, _RGB_AUTOFOCUS_FIELDS)


def _rgb_capture_require_official(view, _values, checks):
    device = view["device"]
    state = view["state"]
    sealed = view["plate"].get("sealed")
    plate_seal = state.get("plate_seal")
    if sealed is True or plate_seal == "sealed":
        reject_official(
            "PlateSealed",
            f"{device} cannot image a sealed plate",
            "peel the plate seal before capturing",
        )
    elif sealed is None or plate_seal == "runtime_check":
        checks.append(f"Verify the plate on {device} is unsealed before capturing.")
    if state.get("white_balance_calibrated") is not True:
        checks.append(
            f"Verify calibrate_white_balance has completed on {device} to eliminate white-level bias."
        )
    if state.get("focus_locked") is not True:
        checks.append(
            f"Verify autofocus_plate has locked focus on {device} for the currently loaded plate."
        )


def _rgb_capture_start_official(device_obj, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.start_capture(values["well"])
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)


def _rgb_capture_result_official(record, _elapsed_s):
    raw = record.get("result")
    return pick(raw, _RGB_CAPTURE_FIELDS) if isinstance(raw, dict) else {}


def _register_rgb_imager_official():
    base = _build_rgb_base_station()
    stations.register(base)
    actions = dict(base.actions)
    actions["capture"] = replace(
        actions["capture"],
        cancel="cancel",
        require=_rgb_capture_require_official,
        start=_rgb_capture_start_official,
        result=_rgb_capture_result_official,
        preconditions=(
            "Unsealed plate seated at this device and device idle; run calibrate_white_balance "
            "and autofocus_plate after loading a plate for unbiased sharp RGB imaging. Cancellable."
        ),
    )
    actions["calibrate_white_balance"] = StationAction(
        name="calibrate_white_balance",
        description="Run transmitted white-field and dark-field calibration to clear white-level bias.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_rgb_wb_args,
        start=_rgb_wb_start,
        result=_rgb_wb_result,
        project_end=project_end_runtime(
            ("white_balance_calibrated",),
            "Verify white_balance_calibrated on {device} after calibrate_white_balance.",
        ),
        preconditions="Device idle and recovered (may run empty or with a plate seated). Cancellable.",
        returns={
            "white_balance_calibrated": {"description": "Whether cumulative white-balance calibration reached threshold"},
            "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
        },
    )
    actions["autofocus_plate"] = immediate_action(
        "autofocus_plate",
        "Lock optical autofocus onto the seated microplate bottom (resets on plate unload or swap).",
        require=_rgb_autofocus_require,
        apply=_rgb_autofocus_apply,
        project=project_updates({"focus_locked": True}),
        preconditions="Device idle, recovered, and a microplate seated on the imager nest.",
        returns={
            "plate_id": {"description": "Microplate ID locked in focus"},
            "focus_locked": {"description": "Whether optical autofocus is now locked"},
        },
    )
    station = replace(
        base,
        setup=_rgb_setup,
        advance=_rgb_advance,
        job_record=_rgb_job_record,
        job_end=_rgb_job_end,
        stop=_rgb_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_rgb_public_state,
        faults=_RGB_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- acoustic_dispenser (Echo 650)

def _echo_public_state(obj):
    if obj is None:
        return preview_state(
            {"loaded": {"source": None, "destination": None}},
            {
                "transducer_homed": False,
                "coupling_degassed": False,
                "coupling_degas_s": 0.0,
                "survey_valid": False,
            },
        )
    raw = batch_compound.public_state(obj)
    return {
        "state": raw["state"],
        "loaded": raw["loaded"],
        "transducer_homed": bool(raw["transducer_homed"]),
        "coupling_degassed": bool(raw["coupling_degassed"]),
        "coupling_degas_s": float(raw["coupling_degas_s"]),
        "survey_valid": bool(raw["survey_valid"]),
    }


def _echo_home_apply(session, device, _values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, "home_transducer")
    return pick(reply["result"], _ECHO_HOME_FIELDS)


def _echo_degas_args(_device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            "coupling fluid degassing duration",
            unit="s",
            minimum=1.0,
            maximum=600.0,
            required=False,
        ) | {"default": _echo_degas_default_s()},
    }


_echo_require_homed = require_flag(
    "transducer_homed",
    False,
    error_id="TransducerNotHomed",
    message="{device} acoustic transducer is not homed",
    fix="call home_transducer before survey or transfer",
    check="Verify transducer_homed on {device} before starting.",
)

_echo_require_survey = require_flag(
    "survey_valid",
    False,
    error_id="SurveyRequired",
    message="{device} source plate has not been surveyed",
    fix="call survey after loading the source plate",
    check="Verify survey_valid on {device} before transfer.",
)


def _echo_transfer_degas_check(view, _values, checks):
    if view["state"].get("coupling_degassed") is not True:
        checks.append(
            f"Verify degas_coupling_fluid has completed on {view['device']} to prevent microbubble underdelivery."
        )


def _echo_invalidate_source_survey_project(view, values, _checks):
    if values.get("position") == "source":
        view["state"]["survey_valid"] = False


def _register_echo_official():
    base = stations.OPT_IN_STATIONS["acoustic_dispenser"]
    actions = dict(base.actions)
    for verb in ("load_labware", "unload_labware"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            project=_chain_projects(act.project, _echo_invalidate_source_survey_project),
        )
    survey = actions["survey"]
    actions["survey"] = replace(
        survey,
        require=chain_requires(_echo_require_homed, survey.require),
        project_end=_chain_projects(
            survey.project_end,
            project_end_runtime(
                ("survey_valid",),
                "Verify survey_valid on {device} after survey completes.",
            ),
        ),
        preconditions=(
            "Device idle, transducer homed via home_transducer, source plate loaded at source, "
            "and source_plate_type matches the loaded source plate."
        ),
    )
    transfer = actions["transfer"]
    actions["transfer"] = replace(
        transfer,
        require=chain_requires(
            _echo_require_homed,
            transfer.require,
            _echo_require_survey,
            _echo_transfer_degas_check,
        ),
        preconditions=(
            "Device idle, transducer homed, source and destination plates loaded, source plate surveyed, "
            "source_plate_type matches source plate; run degas_coupling_fluid before transfer to avoid "
            "microbubble underdelivery and elevated CV."
        ),
    )
    actions["home_transducer"] = immediate_action(
        "home_transducer",
        "Home the acoustic transducer XY stage to reference origin before survey or transfer.",
        apply=_echo_home_apply,
        project=project_updates({"transducer_homed": True}),
        preconditions="Device idle and recovered.",
        returns={"transducer_homed": {"description": "Whether the acoustic transducer XY stage is homed"}},
    )
    actions["degas_coupling_fluid"] = external_job(
        "degas_coupling_fluid",
        "Recirculate and degas the acoustic coupling fluid to purge microbubbles before transfer.",
        measurement=False,
        cancellable=True,
        arguments=_echo_degas_args,
        result=partial(_pick_nested_result, _ECHO_DEGAS_FIELDS),
        project_end=project_end_runtime(
            ("coupling_degassed", "coupling_degas_s"),
            "Verify coupling_degassed and coupling_degas_s on {device} after degas_coupling_fluid.",
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "coupling_degassed": {"description": "Whether cumulative degassing reached the 90 s threshold"},
            "coupling_degas_s": {"description": "Cumulative degas duration completed", "unit": "s"},
            "elapsed_s": {"description": "Elapsed degas duration for this job", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=_echo_public_state,
        faults=_ECHO_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- reagent_dispenser (Multidrop Combi)

def _md_public_state(obj):
    if obj is None:
        return preview_state(
            {"loaded": {"plate": None, "bottle": None}, "primed": False},
            {
                "cassette_primed": False,
                "cassette_clean": True,
            },
        )
    raw = batch_compound.public_state(obj)
    return {
        "state": raw["state"],
        "loaded": raw["loaded"],
        "primed": bool(raw["primed"]),
        "cassette_primed": bool(raw["cassette_primed"]),
        "cassette_clean": bool(raw["cassette_clean"]),
    }


def _md_empty_apply(session, device, _values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, "empty_cassette")
    return pick(reply["result"], _MD_EMPTY_FIELDS)


def _md_flush_args(_device, _parameters, _plate):
    return {
        "volume_ul": arg(
            "number",
            "wash fluid flush volume",
            unit="µL",
            minimum=100.0,
            maximum=20000.0,
            required=False,
        ) | {"default": _md_flush_default_ul()},
    }


def _md_prime_args(_device, _parameters, _plate):
    from labdojo.simulator.compound_management.constants import P

    limits = P("multidrop.official_prime_ul")
    standard, small = limits["standard"], limits["small"]
    return {"volume_ul": arg(
        "number",
        ("FILLit Prime volume per step. "
         f"Standard cassette: {standard['minimum']:g} to {limits['maximum']:g} µL in "
         f"{standard['increment']:g} µL increments. "
         f"Small cassette: {small['minimum']:g} to {limits['maximum']:g} µL in "
         f"{small['increment']:g} µL increments."),
        unit="µL", minimum=small["minimum"], maximum=limits["maximum"],
    )}


def _md_prime_validate(validate, view, values):
    from labdojo.simulator.compound_management.constants import P
    from labdojo.simulator.compound_management.settings import SETTINGS

    validate(view, values)
    default = SETTINGS["reagent_dispenser"]["cassette"]["default"]
    cassette = view["settings"].get("cassette", default)
    limits = P("multidrop.official_prime_ul")
    minimum, increment = (limits[cassette][key] for key in ("minimum", "increment"))
    maximum = limits["maximum"]
    volume = values["volume_ul"]
    if not minimum <= volume <= maximum or volume % increment:
        raise ValidationError(
            "volume_ul", f"Prime volume is not available on the {cassette} cassette",
            f"use {minimum:g} to {maximum:g} µL in {increment:g} µL increments",
        )


def _md_prime_clean_check(view, _values, checks):
    if view["state"].get("cassette_clean") is False:
        checks.append(
            f"Verify flush_cassette has cleaned {view['device']} before priming a new reagent to prevent carryover."
        )


def _register_multidrop_official():
    base = stations.OPT_IN_STATIONS["reagent_dispenser"]
    actions = dict(base.actions)
    prime = actions["prime"]
    actions["prime"] = replace(
        prime,
        arguments=_md_prime_args,
        validate=partial(_md_prime_validate, prime.validate),
        require=chain_requires(prime.require, _md_prime_clean_check),
        project_end=_chain_projects(
            prime.project_end,
            project_end_runtime(
                ("primed", "cassette_primed", "cassette_clean"),
                "Verify cassette_primed and cassette_clean on {device} after prime.",
            ),
        ),
        preconditions=(
            "Device idle, reagent bottle loaded at bottle with sufficient volume. "
            "The first prime for a bottle and cassette must cover the modeled tubing dead volume. "
            "Run flush_cassette between distinct reagents to eliminate tubing carryover."
        ),
    )
    actions["empty_cassette"] = immediate_action(
        "empty_cassette",
        "Empty reagent from the dispensing cassette tubing back to waste (leaves wall-film residue until flushed).",
        apply=_md_empty_apply,
        project=project_updates(
            {"primed": False, "cassette_primed": False},
            runtime_fields=("cassette_clean",),
            check_template="Verify cassette_clean on {device} after empty_cassette; run flush_cassette before switching reagents.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "cassette_primed": {"description": "Whether the cassette tubing is primed"},
            "cassette_clean": {"description": "Whether the cassette tubing is free of reagent residue"},
        },
    )
    actions["flush_cassette"] = external_job(
        "flush_cassette",
        "Flush the dispensing cassette tubing with wash fluid to eliminate carryover before switching reagents.",
        measurement=False,
        cancellable=True,
        arguments=_md_flush_args,
        result=partial(_pick_nested_result, _MD_FLUSH_FIELDS),
        project_end=project_end_runtime(
            ("primed", "cassette_primed", "cassette_clean"),
            "Verify cassette_primed and cassette_clean on {device} after flush_cassette.",
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "cassette_primed": {"description": "Whether the cassette is primed after flushing"},
            "cassette_clean": {"description": "Whether cumulative flush volume cleared residual carryover"},
            "flushed_volume_ul": {"description": "Wash fluid volume delivered during this flush job", "unit": "µL"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=_md_public_state,
        faults={},
        actions=actions,
    )


def register_stage34b2():
    """Register the final three non-bio Stage 3.4b batch 2 official_ops stations in OPT_IN_MODES."""
    return (
        _register_rgb_imager_official(),
        _register_echo_official(),
        _register_multidrop_official(),
    )


STAGE34B2_STATIONS = register_stage34b2()
