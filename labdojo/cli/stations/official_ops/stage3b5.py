"""Stage 3B Wave 5 official_ops CLI station adapters (OPT_IN_MODES, 61 -> 68).

Registers explicit ``cli_mode = "official_ops"`` stations for the seven Wave 3B-5
universal microplate and liquid-handling instruments:
  1. absorbance_reader (BMG LABTECH Reader Control / MARS)
  2. centrifuge        (Eppendorf 5910 Ri / 5810 R Plate Centrifuge)
  3. incubated_shaker  (IKA KS 4000 i control)
  4. plate_incubator   (Thermo Scientific Heracell VIOS / Cytomat)
  5. plate_shaker      (QInstruments BioShake 3000 / elm Orbital Shaker)
  6. plate_washer      (Agilent BioTek 405 TS / LHC)
  7. liquid_handler    (Opentrons Flex Main Workstation)

Default ``cli_mode = None`` stations and pilot behavior remain 100% untouched.
Zero simulator modules are imported at module top level so cold-import isolation
locks remain intact.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import START_COMMANDS, arg

from .. import absorbance_reader_tray, centrifuge, incubated_shaker, plate_incubator, plate_washer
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
    require_door_closed,
    require_flag,
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables

_READER_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The microplate reader tray is open.",
        "call close_tray before optical self-test, dark calibration, autofocus, or reads",
    ),
    "DeviceInStandby": fault_spec(
        "The microplate reader is in standby.",
        "call self_test_optics to wake from standby",
    ),
    "PlateMissing": fault_spec(
        "No microplate is seated on the reader tray.",
        "move a microplate onto the reader tray before auto_focus_z",
    ),
}

_CENTRIFUGE_OFFICIAL_FAULTS = {
    "LidOpen": fault_spec(
        "The centrifuge lid is open.",
        "call close_lid before verifying rotor balance, precooling, or spinning",
    ),
    "DeviceInStandby": fault_spec(
        "The centrifuge is in standby.",
        "call verify_rotor_balance or precool_chamber to wake from standby",
    ),
    "CarrierMissing": fault_spec(
        "No microplate is loaded in the centrifuge rotor.",
        "open_lid and load a microplate before verifying balance",
    ),
    "RotorImbalance": fault_spec(
        "No counterbalance is loaded in the centrifuge rotor.",
        "open_lid and call load_counterbalance before verifying balance or spinning",
    ),
}

_INC_SHAKER_OFFICIAL_FAULTS = {
    "HoodOpen": fault_spec(
        "The incubated shaker hood is open.",
        "call close_hood before verifying clamp lock, preheating, or shaking",
    ),
    "DeviceInStandby": fault_spec(
        "The incubated shaker is in standby.",
        "call verify_clamp_lock or preheat_chamber to wake from standby",
    ),
    "CarrierMissing": fault_spec(
        "No microplate is seated on the incubated shaker platform.",
        "load a microplate before calling verify_clamp_lock",
    ),
    "TemperatureOutOfRange": fault_spec(
        "The requested preheat temperature is outside the heated shaker setpoint range.",
        "choose a target_temperature_c within the heated setpoint range",
    ),
}

_INCUBATOR_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The plate incubator door is open.",
        "call close_door before checking water pan, equilibrating, or incubating",
    ),
    "DeviceInStandby": fault_spec(
        "The plate incubator is in standby.",
        "call check_water_pan or equilibrate_chamber to wake from standby",
    ),
}

_SHAKER_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The orbital plate shaker is in standby.",
        "call home_shaker to wake from standby",
    ),
    "CarrierMissing": fault_spec(
        "No microplate is seated on the orbital plate shaker.",
        "move a microplate to the shaker before locking the plate clamp",
    ),
    "ClampUnlocked": fault_spec(
        "The BioShake plate clamp is unlocked.",
        "call lock_plate_clamp before shaking",
    ),
    "ClampLocked": fault_spec(
        "The BioShake plate clamp is locked around the seated plate.",
        "call unlock_plate_clamp before moving the plate off the shaker",
    ),
}

_WASHER_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The plate washer is in standby.",
        "call verify_manifold_nozzles or prime_manifold to wake from standby",
    ),
}

_FLEX_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The Opentrons Flex front safety door is open.",
        "call close_door before gantry homing, deck calibration, tip ops, or transfers",
    ),
    "DeviceInStandby": fault_spec(
        "The Opentrons Flex is in standby.",
        "call home_gantry to wake from standby",
    ),
    "GantryNotHomed": fault_spec(
        "The Opentrons Flex gantry has not been homed.",
        "call home_gantry before deck calibration, tip ops, or transfers",
    ),
    "NoTipMounted": fault_spec(
        "No pipette tip is mounted on the Opentrons Flex pipette.",
        "call pick_up_tip or use --tip-policy new before transferring",
    ),
    "TipAlreadyMounted": fault_spec(
        "A pipette tip is already mounted on the Opentrons Flex pipette.",
        "call drop_tip before picking up a new tip",
    ),
    "TipRackExhausted": fault_spec(
        "The Opentrons Flex tip rack has no remaining tips.",
        "replenish the tip rack before picking up a tip",
    ),
}


# ---------------------------------------------------------------- shared helpers

_READER_STATE_FIELDS = (
    "optics_tested",
    "dark_calibrated",
    "z_focused",
    "recommended_focal_height_mm",
    "standby",
)
_CENTRIFUGE_STATE_FIELDS = (
    "balance_verified",
    "chamber_precooled",
    "chamber_temperature_c",
    "standby",
)
_INC_SHAKER_STATE_FIELDS = (
    "clamp_locked",
    "chamber_preheated",
    "chamber_temperature_c",
    "standby",
)
_INCUBATOR_STATE_FIELDS = (
    "water_pan_checked",
    "water_pan_ok",
    "chamber_equilibrated",
    "chamber_temperature_c",
    "co2_pct",
    "humidity_rh",
    "standby",
)
_SHAKER_STATE_FIELDS = ("clamp_locked", "shaker_homed", "standby")
_WASHER_STATE_FIELDS = (
    "nozzles_verified",
    "nozzles_clear",
    "clogged_nozzles",
    "manifold_primed",
    "standby",
)
_FLEX_STATE_FIELDS = (
    "door_open",
    "gantry_homed",
    "deck_calibrated",
    "tip_mounted",
    "tip_dirty",
    "tips_remaining",
    "ejected_tips",
    "carryover_events",
    "standby",
)


def _translate_official_error(error):
    error_id = getattr(error, "error_id", None) or "CommandRejected"
    fix = getattr(error, "fix", None) or "inspect read <device> before retrying"
    reject_official(error_id, str(error), fix)


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def combined(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return combined


def _dur_args(default_s, low_s, high_s, label, _device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            f"{label} duration (default {default_s:g} s)",
            unit="s",
            minimum=low_s,
            maximum=high_s,
            required=False,
        ) | {"default": default_s},
    }


def _pd_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.inspect()["time_s"]):
        obj.advance_to(native_s)


def _pd_job_record(obj, _device, kernel_id):
    return obj.job_result(kernel_id)


def _pd_job_end(obj, _device, kernel_id):
    return float(obj.job_result(kernel_id)["expected_finish_s"])


def _pd_stop(obj, _device, _kernel_id):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.cancel(now_s=float(obj.inspect()["time_s"]))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _nested_ops_public_state(fields, preview_base, preview_ops, obj):
    if obj is None:
        return preview_state(preview_base, preview_ops)
    ops = obj.inspect().get("official_ops") or {}
    return pick(ops, fields)


def _prep_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and "elapsed_s" not in out and elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


def _wrap_pd_start(start_fn, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return start_fn(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _pd_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.standby(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby",))


# ---------------------------------------------------------------- 1. absorbance_reader

def _reader_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _reader_job_record(obj, _device, kernel_id):
    return obj.read_result(kernel_id)


def _reader_job_end(obj, _device, kernel_id):
    return float(obj.read_result(kernel_id)["expected_finish_s"])


_reader_require_closed = require_door_closed(
    action_label="operate microplate reader",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} tray is open",
    fix="call close_tray first",
    check="Verify that the tray of {device} is closed.",
)
_reader_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call self_test_optics to wake from standby",
)


def _reader_require_plate(view, _values, checks):
    if view["state"].get("plate_id") is None:
        reject_official(
            "PlateMissing",
            f"{view['device']} has no plate loaded",
            "move a plate onto the reader tray before auto_focus_z",
        )


def _reader_autofocus_args(_device, _parameters, _plate):
    return {
        "reference_well": arg(
            "string",
            "optional 96-well reference position for Z focal sweep",
            required=False,
        ),
        "duration_s": arg(
            "number",
            "auto_focus_z sweep duration (default 30 s)",
            unit="s",
            minimum=10.0,
            maximum=120.0,
            required=False,
        ) | {"default": 30.0},
    }


def _reader_start_method(method_name, obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    kwargs = {"now_s": float(obj.inspect()["time_s"])}
    if "duration_s" in values:
        kwargs["duration_s"] = float(values["duration_s"])
    if method_name == "auto_focus_z" and values.get("reference_well") is not None:
        kwargs["reference_well"] = values["reference_well"]
    try:
        return getattr(obj, method_name)(**kwargs)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_reader_official():
    base = absorbance_reader_tray.STATION
    actions = dict(base.actions)
    actions["open_tray"] = replace(
        actions["open_tray"],
        project=_chain_projects(
            actions["open_tray"].project,
            project_updates({"z_focused": False, "recommended_focal_height_mm": None}),
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Power down reader lamp/optics and enter standby (clears optics, dark, and Z focus states).",
        apply=_pd_standby_apply,
        project=project_updates({
            "standby": True,
            "optics_tested": False,
            "dark_calibrated": False,
            "z_focused": False,
            "recommended_focal_height_mm": None,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the reader is in standby"}},
    )
    actions["self_test_optics"] = StationAction(
        name="self_test_optics",
        description="Wake standby and run xenon lamp energy and monochromator self-test.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 45.0, 10.0, 180.0, "optics self-test"),
        require=_reader_require_closed,
        start=partial(_reader_start_method, "self_test_optics"),
        result=partial(_prep_result, ("optics_tested", "lamp_ok", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("optics_tested",),
            "Verify optics_tested on {device} after self_test_optics.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray closed. Cancellable.",
        returns={
            "optics_tested": {"description": "Whether xenon lamp and monochromator self-test passed"},
            "lamp_ok": {"description": "Whether lamp intensity check passed"},
            "standby": {"description": "Whether the reader remains in standby"},
            "elapsed_s": {"description": "Elapsed self-test duration", "unit": "s"},
        },
    )
    actions["calibrate_dark_reference"] = StationAction(
        name="calibrate_dark_reference",
        description="Zero closed-shutter dark current offset for absorbance and fluorescence channels.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 30.0, 10.0, 120.0, "dark reference calibration"),
        require=chain_requires(_reader_require_closed, _reader_require_awake),
        start=partial(_reader_start_method, "calibrate_dark_reference"),
        result=partial(_prep_result, ("dark_calibrated", "dark_offset_od", "elapsed_s")),
        project_end=project_end_runtime(
            ("dark_calibrated",),
            "Verify dark_calibrated on {device} after calibrate_dark_reference.",
        ),
        preconditions="Device idle, recovered, awake, and tray closed. Cancellable.",
        returns={
            "dark_calibrated": {"description": "Whether dark current calibration completed"},
            "dark_offset_od": {"description": "Residual public dark OD offset (0.0 when calibrated, else null)"},
            "elapsed_s": {"description": "Elapsed dark calibration duration", "unit": "s"},
        },
    )
    actions["auto_focus_z"] = StationAction(
        name="auto_focus_z",
        description="Sweep Z focal height on the seated plate to disclose the optimal fluorescence focal height.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_reader_autofocus_args,
        require=chain_requires(_reader_require_closed, _reader_require_awake, _reader_require_plate),
        start=partial(_reader_start_method, "auto_focus_z"),
        result=partial(_prep_result, ("z_focused", "recommended_focal_height_mm", "elapsed_s")),
        project_end=project_end_runtime(
            ("z_focused", "recommended_focal_height_mm"),
            "Verify z_focused and recommended_focal_height_mm on {device} after auto_focus_z.",
        ),
        preconditions="Device idle, recovered, awake, tray closed, and microplate seated. Cancellable.",
        returns={
            "z_focused": {"description": "Whether Z focal height sweep completed"},
            "recommended_focal_height_mm": {
                "description": "Recommended fluorescence focal height disclosed after completion, or null",
                "unit": "mm",
            },
            "elapsed_s": {"description": "Elapsed autofocus duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        explicit_only=False,
        reader_kernel="absorbance_reader",
        setup=_reader_setup,
        advance=_pd_advance,
        job_record=_reader_job_record,
        job_end=_reader_job_end,
        stop=_pd_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=partial(
            _nested_ops_public_state,
            _READER_STATE_FIELDS,
            {"tray_open": False, "plate_id": None},
            {
                "optics_tested": False,
                "dark_calibrated": False,
                "z_focused": False,
                "recommended_focal_height_mm": None,
                "standby": False,
            },
        ),
        faults=_READER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 2. centrifuge

def _centrifuge_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


_cent_require_closed = require_door_closed(
    action_label="operate centrifuge",
    field="lid_open",
    error_id="LidOpen",
    message="{device} lid is open",
    fix="call close_lid first",
    check="Verify that the lid of {device} is closed.",
)
_cent_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call verify_rotor_balance or precool_chamber first",
)


def _cent_require_plate_and_cb(view, _values, checks):
    state = view["state"]
    if state.get("plate_id") is None:
        reject_official("CarrierMissing", f"{view['device']} has no plate loaded", "load a plate first")
    if not state.get("counterbalance_loaded"):
        reject_official(
            "RotorImbalance",
            f"{view['device']} has no counterbalance loaded",
            "call open_lid and load_counterbalance before verifying balance",
        )


def _cent_precool_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "chamber precool target temperature (default 4 C)",
            unit="C",
            minimum=4.0,
            maximum=25.0,
            required=False,
        ) | {"default": 4.0},
        "duration_s": arg(
            "number",
            "chamber precool duration (default 90 s)",
            unit="s",
            minimum=15.0,
            maximum=300.0,
            required=False,
        ) | {"default": 90.0},
    }


def _cent_start_verify(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.verify_rotor_balance(
            duration_s=float(values.get("duration_s", 20.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _cent_start_precool(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.precool_chamber(
            target_temperature_c=float(values.get("target_temperature_c", 4.0)),
            duration_s=float(values.get("duration_s", 90.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_centrifuge_official():
    base = centrifuge.STATION
    actions = dict(base.actions)
    actions["open_lid"] = replace(
        actions["open_lid"],
        project=_chain_projects(
            actions["open_lid"].project,
            project_updates({"balance_verified": False, "chamber_precooled": False}),
        ),
    )
    spin = actions["spin"]
    actions["spin"] = replace(
        spin,
        require=chain_requires(_cent_require_closed, _cent_require_awake, spin.require),
        start=partial(_wrap_pd_start, spin.start),
        preconditions=(
            f"{spin.preconditions} Awake with lid closed; complete verify_rotor_balance and "
            "precool_chamber for full droplet recovery and cold thermal protection."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the centrifuge into standby (clears balance verification and chamber precooling).",
        apply=_pd_standby_apply,
        project=project_updates({
            "standby": True,
            "balance_verified": False,
            "chamber_precooled": False,
            "chamber_temperature_c": 22.0,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the centrifuge is in standby"}},
    )
    actions["verify_rotor_balance"] = StationAction(
        name="verify_rotor_balance",
        description="Verify rotor bucket seating and counterbalance pairing before high-g centrifugation.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 20.0, 5.0, 60.0, "rotor balance verification"),
        require=chain_requires(_cent_require_closed, _cent_require_plate_and_cb),
        start=_cent_start_verify,
        result=partial(_prep_result, ("balance_verified", "counterbalance_loaded", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("balance_verified",),
            "Verify balance_verified on {device} after verify_rotor_balance.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, lid closed, plate and counterbalance loaded. Cancellable.",
        returns={
            "balance_verified": {"description": "Whether rotor balance verification passed"},
            "counterbalance_loaded": {"description": "Whether counterbalance is seated"},
            "standby": {"description": "Whether the centrifuge remains in standby"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["precool_chamber"] = StationAction(
        name="precool_chamber",
        description="Precool the centrifuge rotor chamber to protect temperature-sensitive samples.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_cent_precool_args,
        require=_cent_require_closed,
        start=_cent_start_precool,
        result=partial(_prep_result, ("chamber_precooled", "chamber_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("chamber_precooled", "chamber_temperature_c"),
            "Verify chamber_precooled and chamber_temperature_c on {device} after precool_chamber.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and lid closed. Cancellable.",
        returns={
            "chamber_precooled": {"description": "Whether chamber precooling reached setpoint"},
            "chamber_temperature_c": {"description": "Settled chamber temperature", "unit": "C"},
            "standby": {"description": "Whether the centrifuge remains in standby"},
            "elapsed_s": {"description": "Elapsed precool duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        setup=_centrifuge_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=partial(
            _nested_ops_public_state,
            _CENTRIFUGE_STATE_FIELDS,
            {"lid_open": False, "plate_id": None, "counterbalance_loaded": False},
            {
                "balance_verified": False,
                "chamber_precooled": False,
                "chamber_temperature_c": 22.0,
                "standby": False,
            },
        ),
        faults=_CENTRIFUGE_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 3. incubated_shaker

def _inc_shaker_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


_is_require_closed = require_door_closed(
    action_label="operate incubated shaker",
    field="hood_open",
    error_id="HoodOpen",
    message="{device} hood is open",
    fix="call close_hood first",
    check="Verify that the hood of {device} is closed.",
)
_is_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call verify_clamp_lock or preheat_chamber first",
)


def _is_require_plate(view, _values, checks):
    if view["state"].get("plate_id") is None:
        reject_official("CarrierMissing", f"{view['device']} has no plate loaded", "load a plate first")


def _is_preheat_args(_device, parameters, _plate):
    lo = float(parameters.get("ambient_temperature_c", 22.0)) + float(parameters.get("min_above_ambient_c", 5.0))
    lo = max(lo, float(parameters.get("min_temperature_c", lo)))
    hi = float(parameters.get("max_temperature_c", 80.0))
    return {
        "target_temperature_c": arg(
            "number",
            f"heated shaker chamber target temperature ({lo:g} to {hi:g} C, default 37 C)",
            unit="C",
            required=False,
        ) | {"default": 37.0},
        "duration_s": arg(
            "number",
            "chamber preheat duration (default 120 s)",
            unit="s",
            minimum=15.0,
            maximum=600.0,
            required=False,
        ) | {"default": 120.0},
    }


def _is_start_clamp(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.verify_clamp_lock(
            duration_s=float(values.get("duration_s", 20.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _is_start_preheat(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.preheat_chamber(
            target_temperature_c=float(values.get("target_temperature_c", 37.0)),
            duration_s=float(values.get("duration_s", 120.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_inc_shaker_official():
    base = incubated_shaker.STATION
    actions = dict(base.actions)
    actions["open_hood"] = replace(
        actions["open_hood"],
        project=_chain_projects(
            actions["open_hood"].project,
            project_updates({"clamp_locked": False, "chamber_preheated": False, "chamber_temperature_c": 22.0}),
        ),
    )
    shk = actions["shake"]
    actions["shake"] = replace(
        shk,
        require=chain_requires(_is_require_closed, _is_require_awake, shk.require),
        start=partial(_wrap_pd_start, shk.start),
        preconditions=(
            f"{shk.preconditions} Awake with hood closed; complete verify_clamp_lock and "
            "preheat_chamber for full shear mixing and zero thermal lag."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the incubated shaker into standby (clears clamp lock and preheat state).",
        apply=_pd_standby_apply,
        project=project_updates({
            "standby": True,
            "clamp_locked": False,
            "chamber_preheated": False,
            "chamber_temperature_c": 22.0,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the incubated shaker is in standby"}},
    )
    actions["verify_clamp_lock"] = StationAction(
        name="verify_clamp_lock",
        description="Verify microplate clamp engagement on the heated orbital shaker platform.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 20.0, 5.0, 60.0, "clamp lock verification"),
        require=chain_requires(_is_require_closed, _is_require_plate),
        start=_is_start_clamp,
        result=partial(_prep_result, ("clamp_locked", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("clamp_locked",),
            "Verify clamp_locked on {device} after verify_clamp_lock.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, hood closed, and plate loaded. Cancellable.",
        returns={
            "clamp_locked": {"description": "Whether plate clamp lock verification passed"},
            "standby": {"description": "Whether the shaker remains in standby"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["preheat_chamber"] = StationAction(
        name="preheat_chamber",
        description="Preheat the incubated shaker hood chamber to target temperature.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_is_preheat_args,
        require=_is_require_closed,
        start=_is_start_preheat,
        result=partial(_prep_result, ("chamber_preheated", "chamber_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("chamber_preheated", "chamber_temperature_c"),
            "Verify chamber_preheated and chamber_temperature_c on {device} after preheat_chamber.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and hood closed. Cancellable.",
        returns={
            "chamber_preheated": {"description": "Whether chamber preheating reached threshold"},
            "chamber_temperature_c": {"description": "Settled chamber temperature", "unit": "C"},
            "standby": {"description": "Whether the shaker remains in standby"},
            "elapsed_s": {"description": "Elapsed preheat duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        setup=_inc_shaker_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=partial(
            _nested_ops_public_state,
            _INC_SHAKER_STATE_FIELDS,
            {"hood_open": False, "plate_id": None},
            {
                "clamp_locked": False,
                "chamber_preheated": False,
                "chamber_temperature_c": 22.0,
                "standby": False,
            },
        ),
        faults=_INC_SHAKER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 4. plate_incubator

def _incubator_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


_inc_require_closed = require_door_closed(
    action_label="operate plate incubator",
    field="door_open",
    error_id="DoorOpen",
    message="{device} door is open",
    fix="call close_door first",
    check="Verify that the door of {device} is closed.",
)
_inc_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call check_water_pan or equilibrate_chamber first",
)


def _inc_eq_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "incubator target temperature (default 37 C)",
            unit="C",
            minimum=25.0,
            maximum=50.0,
            required=False,
        ) | {"default": 37.0},
        "target_co2_pct": arg(
            "number",
            "incubator target CO2 percentage (default 5%)",
            unit="%",
            minimum=0.0,
            maximum=20.0,
            required=False,
        ) | {"default": 5.0},
        "duration_s": arg(
            "number",
            "chamber equilibration duration (default 150 s)",
            unit="s",
            minimum=20.0,
            maximum=600.0,
            required=False,
        ) | {"default": 150.0},
    }


def _inc_start_check_water(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.check_water_pan(
            duration_s=float(values.get("duration_s", 15.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _inc_start_refill(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.refill_water_pan(
            duration_s=float(values.get("duration_s", 45.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _inc_start_eq(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.equilibrate_chamber(
            target_temperature_c=float(values.get("target_temperature_c", 37.0)),
            target_co2_pct=float(values.get("target_co2_pct", 5.0)),
            duration_s=float(values.get("duration_s", 150.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_incubator_official():
    base = plate_incubator.STATION
    actions = dict(base.actions)
    actions["open_door"] = replace(
        actions["open_door"],
        project=_chain_projects(
            actions["open_door"].project,
            project_updates({"chamber_equilibrated": False}),
        ),
    )
    inc = actions["incubate"]
    actions["incubate"] = replace(
        inc,
        require=chain_requires(_inc_require_closed, _inc_require_awake, inc.require),
        start=partial(_wrap_pd_start, inc.start),
        preconditions=(
            f"{inc.preconditions} Awake with door closed; check/refill water pan and complete "
            "equilibrate_chamber for full humidity and growth stability."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the plate incubator into standby (clears chamber equilibration and CO2).",
        apply=_pd_standby_apply,
        project=project_updates({"standby": True, "chamber_equilibrated": False, "co2_pct": 0.04}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the plate incubator is in standby"}},
    )
    actions["check_water_pan"] = StationAction(
        name="check_water_pan",
        description="Inspect humidification water pan level to detect dry-pan evaporation risk.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 15.0, 5.0, 45.0, "water pan check"),
        require=_inc_require_closed,
        start=_inc_start_check_water,
        result=partial(_prep_result, ("water_pan_checked", "water_pan_ok", "humidity_rh", "elapsed_s")),
        project_end=project_end_runtime(
            ("water_pan_checked", "water_pan_ok", "humidity_rh"),
            "Verify water_pan_ok on {device} after check_water_pan.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and door closed. Cancellable.",
        returns={
            "water_pan_checked": {"description": "Whether water pan inspection completed"},
            "water_pan_ok": {"description": "Whether humidification water pan is filled, or null"},
            "humidity_rh": {"description": "Observed chamber relative humidity", "unit": "%RH"},
            "elapsed_s": {"description": "Elapsed inspection duration", "unit": "s"},
        },
    )
    actions["refill_water_pan"] = StationAction(
        name="refill_water_pan",
        description="Refill the sterile humidification water pan (permitted with door open or closed).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 45.0, 15.0, 120.0, "water pan refill"),
        start=_inc_start_refill,
        result=partial(_prep_result, ("water_pan_ok", "elapsed_s")),
        project_end=project_end_runtime(
            ("water_pan_ok", "water_pan_checked", "chamber_equilibrated"),
            "Verify water_pan_ok on {device} after refill_water_pan.",
        ),
        preconditions="Device idle and recovered (door may be open or closed). Cancellable.",
        returns={
            "water_pan_ok": {"description": "Whether water pan refill completed"},
            "elapsed_s": {"description": "Elapsed refill duration", "unit": "s"},
        },
    )
    actions["equilibrate_chamber"] = StationAction(
        name="equilibrate_chamber",
        description="Equilibrate incubator chamber temperature, CO2 percentage, and relative humidity.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_inc_eq_args,
        require=_inc_require_closed,
        start=_inc_start_eq,
        result=partial(
            _prep_result,
            ("chamber_equilibrated", "chamber_temperature_c", "co2_pct", "humidity_rh", "standby", "elapsed_s"),
        ),
        project_end=project_end_runtime(
            ("chamber_equilibrated", "chamber_temperature_c", "co2_pct", "humidity_rh"),
            "Verify chamber_equilibrated on {device} after equilibrate_chamber.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and door closed; refill water pan first for full RH. Cancellable.",
        returns={
            "chamber_equilibrated": {"description": "Whether chamber reached temperature, CO2, and RH targets"},
            "chamber_temperature_c": {"description": "Settled chamber temperature", "unit": "C"},
            "co2_pct": {"description": "Settled CO2 concentration", "unit": "%"},
            "humidity_rh": {"description": "Settled relative humidity", "unit": "%RH"},
            "standby": {"description": "Whether the incubator remains in standby"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        setup=_incubator_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=partial(
            _nested_ops_public_state,
            _INCUBATOR_STATE_FIELDS,
            {"door_open": False, "plate_id": None},
            {
                "water_pan_checked": False,
                "water_pan_ok": None,
                "chamber_equilibrated": False,
                "chamber_temperature_c": 22.0,
                "co2_pct": 0.04,
                "humidity_rh": 50.0,
                "standby": False,
            },
        ),
        faults=_INCUBATOR_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 5. plate_shaker

_SHAKER_START = START_COMMANDS["plate_shaker"]["shake"]


def _shaker_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _shaker_move_require(state, _port, role, _checks):
    if role == "source" and state.get("clamp_locked"):
        reject_official(
            "ClampLocked",
            "The plate shaker clamp is locked around the plate.",
            "call unlock_plate_clamp before moving the plate off the shaker",
        )


_shaker_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call home_shaker to wake from standby",
)
_shaker_require_clamped = require_flag(
    "clamp_locked",
    False,
    error_id="ClampUnlocked",
    message="{device} plate clamp is unlocked",
    fix="call lock_plate_clamp before shaking",
    check="Verify clamp_locked on {device} before shaking.",
)


def _shaker_require_plate(view, _values, _checks):
    if view["state"].get("plate_id") is None:
        reject_official("CarrierMissing", f"{view['device']} has no plate loaded", "load a plate before locking clamp")


def _shaker_lock_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.lock_plate_clamp()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("clamp_locked",))


def _shaker_unlock_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.unlock_plate_clamp()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("clamp_locked",))


def _shaker_home_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.home_shaker(
            duration_s=float(values.get("duration_s", 20.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _shaker_shake_args(_device, _parameters, _plate):
    return _SHAKER_START.arguments


def _shaker_shake_start(device_obj, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.shake(values["speed"], values["duration"])
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _shaker_shake_result(_record, elapsed_s):
    return {"shaken_s": elapsed_s} if elapsed_s is not None else {}


def _register_shaker_official():
    base = Station(
        "plate_shaker",
        settings=(),
        setup=_shaker_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        move_require=_shaker_move_require,
        allow_plate_device_external=True,
    )
    actions = {
        "lock_plate_clamp": immediate_action(
            "lock_plate_clamp",
            "Lock the BioShake ELM plate clamp around the seated microplate.",
            require=_shaker_require_plate,
            apply=_shaker_lock_apply,
            project=project_updates({"clamp_locked": True}),
            preconditions="Device idle, recovered, and a microplate seated on the shaker.",
            returns={"clamp_locked": {"description": "Whether the plate clamp is locked"}},
        ),
        "unlock_plate_clamp": immediate_action(
            "unlock_plate_clamp",
            "Unlock the BioShake ELM plate clamp before unloading the plate.",
            apply=_shaker_unlock_apply,
            project=project_updates({"clamp_locked": False}),
            preconditions="Device idle and recovered.",
            returns={"clamp_locked": {"description": "Whether the plate clamp is locked"}},
        ),
        "home_shaker": StationAction(
            name="home_shaker",
            description="Zero the eccentric orbital axis encoder and wake from standby.",
            synchronous=False,
            external=True,
            needs_plate=False,
            cancel="cancel",
            arguments=partial(_dur_args, 20.0, 5.0, 60.0, "shaker axis homing"),
            start=_shaker_home_start,
            result=partial(_prep_result, ("shaker_homed", "standby", "elapsed_s")),
            project_end=project_end_runtime(
                ("shaker_homed",),
                "Verify shaker_homed on {device} after home_shaker.",
                updates={"standby": False},
            ),
            preconditions="Device idle and recovered. Cancellable.",
            returns={
                "shaker_homed": {"description": "Whether the orbital axis reached home position"},
                "standby": {"description": "Whether the shaker remains in standby"},
                "elapsed_s": {"description": "Elapsed homing duration", "unit": "s"},
            },
        ),
        "standby": immediate_action(
            "standby",
            "Place the orbital plate shaker into standby (clears shaker_homed).",
            apply=_pd_standby_apply,
            project=project_updates({"standby": True, "shaker_homed": False}),
            preconditions="Device idle and recovered.",
            returns={"standby": {"description": "Whether the shaker is in standby"}},
        ),
        "shake": StationAction(
            name="shake",
            description=_SHAKER_START.description,
            synchronous=False,
            kernel_action=_SHAKER_START.action,
            arguments=_shaker_shake_args,
            require=chain_requires(_shaker_require_awake, _shaker_require_clamped),
            start=_shaker_shake_start,
            cancel="stop_shake",
            partial="shaken_s",
            duration=lambda values: values["duration"],
            result=_shaker_shake_result,
            preconditions=(
                "Plate seated, device idle and awake, clamp_locked=True; complete home_shaker "
                "to avoid unhomed splash and mixing loss. Cancellable."
            ),
            returns={"shaken_s": {"description": "actual time shaken once terminal", "unit": "s"}},
        ),
    }
    return register_official_station(
        base,
        public_state=partial(
            _nested_ops_public_state,
            _SHAKER_STATE_FIELDS,
            {"plate_id": None},
            {"clamp_locked": False, "shaker_homed": False, "standby": False},
        ),
        faults=_SHAKER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 6. plate_washer

def _washer_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


_washer_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call verify_manifold_nozzles or prime_manifold first",
)


def _washer_prime_args(_device, _parameters, _plate):
    return {
        "volume_ml": arg(
            "number",
            "manifold priming buffer volume (default 25 mL)",
            unit="mL",
            minimum=5.0,
            maximum=100.0,
            required=False,
        ) | {"default": 25.0},
        "duration_s": arg(
            "number",
            "manifold priming duration (default 60 s)",
            unit="s",
            minimum=15.0,
            maximum=240.0,
            required=False,
        ) | {"default": 60.0},
    }


def _washer_start_verify(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.verify_manifold_nozzles(
            duration_s=float(values.get("duration_s", 30.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _washer_start_flush(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.maintenance_flush(
            duration_s=float(values.get("duration_s", 90.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _washer_start_prime(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.prime_manifold(
            volume_ml=float(values.get("volume_ml", 25.0)),
            duration_s=float(values.get("duration_s", 60.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_washer_official():
    base = plate_washer.STATION
    actions = dict(base.actions)
    wash = actions["wash"]
    actions["wash"] = replace(
        wash,
        require=chain_requires(_washer_require_awake, wash.require),
        start=partial(_wrap_pd_start, wash.start),
        preconditions=(
            f"{wash.preconditions} Awake; run verify_manifold_nozzles, maintenance_flush if clogged, "
            "and prime_manifold for uniform aspiration and dispensing."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the plate washer into standby (clears manifold_primed).",
        apply=_pd_standby_apply,
        project=project_updates({"standby": True, "manifold_primed": False}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the plate washer is in standby"}},
    )
    actions["verify_manifold_nozzles"] = StationAction(
        name="verify_manifold_nozzles",
        description="Probe 96-channel manifold nozzles to disclose any clogged well positions.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 30.0, 10.0, 120.0, "manifold nozzle verification"),
        start=_washer_start_verify,
        result=partial(_prep_result, ("nozzles_verified", "clogged_nozzles", "nozzles_clear", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("nozzles_verified", "clogged_nozzles", "nozzles_clear"),
            "Verify nozzles_clear on {device} after verify_manifold_nozzles.",
            updates={"standby": False},
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "nozzles_verified": {"description": "Whether nozzle verification completed"},
            "clogged_nozzles": {"description": "List of detected clogged well nozzles, or null before completion"},
            "nozzles_clear": {"description": "Whether all 96 manifold nozzles are clear, or null"},
            "standby": {"description": "Whether the washer remains in standby"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["maintenance_flush"] = StationAction(
        name="maintenance_flush",
        description="Run high-pressure maintenance flush to clear clogged aspirate/dispense manifold nozzles.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 90.0, 20.0, 300.0, "maintenance flush"),
        require=_washer_require_awake,
        start=_washer_start_flush,
        result=partial(_prep_result, ("nozzles_clear", "manifold_primed", "elapsed_s")),
        project_end=project_end_runtime(
            ("nozzles_clear", "clogged_nozzles", "manifold_primed"),
            "Verify nozzles_clear on {device} after maintenance_flush (re-prime afterwards).",
        ),
        preconditions="Device idle, recovered, and awake. Cancellable.",
        returns={
            "nozzles_clear": {"description": "Whether all manifold clogs cleared"},
            "manifold_primed": {"description": "Whether manifold remains primed (False after flush)"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    actions["prime_manifold"] = StationAction(
        name="prime_manifold",
        description="Prime the 96-channel manifold with wash buffer to purge air bubbles.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_washer_prime_args,
        start=_washer_start_prime,
        result=partial(_prep_result, ("manifold_primed", "primed_volume_ml", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("manifold_primed",),
            "Verify manifold_primed on {device} after prime_manifold.",
            updates={"standby": False},
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "manifold_primed": {"description": "Whether manifold priming met duration and volume thresholds"},
            "primed_volume_ml": {"description": "Delivered priming buffer volume", "unit": "mL"},
            "standby": {"description": "Whether the washer remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        setup=_washer_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=partial(
            _nested_ops_public_state,
            _WASHER_STATE_FIELDS,
            {"plate_id": None},
            {
                "nozzles_verified": False,
                "nozzles_clear": None,
                "clogged_nozzles": None,
                "manifold_primed": False,
                "standby": False,
            },
        ),
        faults=_WASHER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 7. liquid_handler (Opentrons Flex)

def _flex_setup(session, device):
    from labdojo.simulator.plr_devices import FlexLiquidHandler

    cfg = session.station_config(device)
    return FlexLiquidHandler(
        device_id=device,
        seed=int(cfg.get("seed", 0)),
        tips_remaining=int(cfg.get("tips_remaining", 96)),
        door_open=bool(cfg.get("door_open", False)),
        official_ops=True,
    )


def _flex_public_state(obj):
    if obj is None:
        return preview_state(
            {"tip_mounted": False},
            {
                "door_open": False,
                "gantry_homed": False,
                "deck_calibrated": False,
                "tip_dirty": False,
                "tips_remaining": 96,
                "ejected_tips": 0,
                "carryover_events": 0,
                "standby": False,
            },
        )
    view = obj.inspect()
    ops = view.get("official_ops") or {}
    return {"state": view["state"]} | pick(ops, _FLEX_STATE_FIELDS)


def _flex_evaluator_state(obj):
    return {"liquid_handler": obj.truth()}


_flex_require_closed = require_door_closed(
    action_label="operate Opentrons Flex",
    field="door_open",
    error_id="DoorOpen",
    message="{device} front safety door is open",
    fix="call close_door first",
    check="Verify that the front safety door of {device} is closed.",
)
_flex_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call home_gantry to wake from standby",
)
_flex_require_homed = require_flag(
    "gantry_homed",
    False,
    error_id="GantryNotHomed",
    message="{device} gantry has not been homed",
    fix="call home_gantry first",
    check="Verify gantry_homed on {device} before proceeding.",
)


def _flex_open_door(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    try:
        return pick(obj.open_door(), ("door_open",))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_close_door(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    try:
        return pick(obj.close_door(), ("door_open",))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_pick_up_tip(session, device, values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    try:
        return pick(obj.pick_up_tip(tip_rack=values.get("tip_rack")), ("tip_mounted", "tips_remaining"))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_drop_tip(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    try:
        return pick(obj.drop_tip(), ("tip_mounted", "ejected_tips"))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_standby(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    try:
        return pick(obj.standby(now_s=session.workcell.time_s), ("standby",))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_start_home(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.home_gantry(
            duration_s=float(values.get("duration_s", 20.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_start_cal(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.verify_deck_calibration(
            duration_s=float(values.get("duration_s", 30.0)),
            now_s=float(obj.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _flex_pick_args(_device, _parameters, _plate):
    return {
        "tip_rack": arg("string", "optional tip rack slot label", required=False),
    }


def _flex_transfer_args(_device, _parameters, _plate):
    return {
        "source": arg("string", "source well ID on the seated microplate (e.g. A1)", required=True),
        "destination": arg("string", "destination well ID on the seated microplate (e.g. B1)", required=True),
        "volume_ul": arg("number", "requested transfer volume", unit="µL", minimum=1.0, maximum=1000.0, required=True),
        "liquid_class": arg(
            "string",
            "liquid handling class: aqueous, viscous, or volatile (default aqueous)",
            enum=("aqueous", "viscous", "volatile"),
            required=False,
        ) | {"default": "aqueous"},
        "pre_wetting": arg("boolean", "whether to pre-wet the tip before viscous aspiration", required=False) | {"default": False},
        "viscous": arg("boolean", "whether the source liquid is viscous", required=False) | {"default": False},
        "tip_policy": arg(
            "string",
            "tip handling policy: mounted or new (default mounted)",
            enum=("mounted", "new"),
            required=False,
        ) | {"default": "mounted"},
    }


def _flex_transfer_runtime_check(view, _values, checks):
    checks.append(f"Confirm transfer completion and any tip change on {view['device']} during execution.")


def _flex_transfer_apply(session, device, values):
    from labdojo.simulator import plate_devices as pd

    obj = session.station_object(device)
    cell = session.workcell
    plate = cell.plate
    if getattr(session, "multi_plate", False):
        for port, spec in cell.ports.items():
            if spec.get("device") == device:
                occ = cell.occupant(port)
                if occ is not None and occ in cell.plates:
                    plate = cell.plates[occ]
                    break
    try:
        res = obj.transfer(
            plate,
            values["source"],
            values["destination"],
            float(values["volume_ul"]),
            liquid_class=str(values.get("liquid_class", "aqueous")),
            pre_wetting=bool(values.get("pre_wetting", False)),
            viscous=bool(values.get("viscous", False)),
            tip_policy=str(values.get("tip_policy", "mounted")),
        )
    except pd.OfficialOpsError as error:
        # Keep the operator-visible failure and completed tip changes without relaying
        # the simulator's diagnosis of how much free liquid is in the source.
        if error.error_id == "CommandRejected":
            reject_official(
                "CommandRejected",
                "The transfer did not complete.",
                f"inspect read {device} and verify the source, destination, and tip state before retrying",
            )
        _translate_official_error(error)
    return pick(
        res,
        ("source", "destination", "requested_volume_ul", "liquid_class", "tip_mounted", "tip_dirty", "carryover_events"),
    )


def _register_flex_official():
    base = Station(
        "liquid_handler",
        settings=(),
        setup=_flex_setup,
        advance=_pd_advance,
        job_record=_pd_job_record,
        job_end=_pd_job_end,
        stop=_pd_stop,
        evaluator_state=_flex_evaluator_state,
    )
    actions = {
        "open_door": immediate_action(
            "open_door",
            "Open the Opentrons Flex front safety door (clears deck_calibrated).",
            allow_faulted=True,
            apply=_flex_open_door,
            project=project_updates({"door_open": True, "deck_calibrated": False}),
            preconditions="Device idle (faulted allowed).",
            returns={"door_open": {"description": "Whether the front safety door is open"}},
        ),
        "close_door": immediate_action(
            "close_door",
            "Close the Opentrons Flex front safety door before gantry motion or transfers.",
            allow_faulted=True,
            apply=_flex_close_door,
            project=project_updates({"door_open": False}),
            preconditions="Device idle (faulted allowed).",
            returns={"door_open": {"description": "Whether the front safety door is open"}},
        ),
        "home_gantry": StationAction(
            name="home_gantry",
            description="Wake standby and home Opentrons Flex X/Y/Z gantry and pipette plunger.",
            synchronous=False,
            external=True,
            needs_plate=False,
            cancel="cancel",
            arguments=partial(_dur_args, 20.0, 5.0, 60.0, "gantry homing"),
            require=_flex_require_closed,
            start=_flex_start_home,
            result=partial(_prep_result, ("gantry_homed", "standby", "elapsed_s")),
            project_end=project_end_runtime(
                ("gantry_homed",),
                "Verify gantry_homed on {device} after home_gantry.",
                updates={"standby": False},
            ),
            preconditions="Device idle, recovered, and front safety door closed. Cancellable.",
            returns={
                "gantry_homed": {"description": "Whether X/Y/Z gantry homing completed"},
                "standby": {"description": "Whether the Flex remains in standby"},
                "elapsed_s": {"description": "Elapsed homing duration", "unit": "s"},
            },
        ),
        "verify_deck_calibration": StationAction(
            name="verify_deck_calibration",
            description="Verify Opentrons Flex deck slot offset calibration to eliminate volume under-delivery.",
            synchronous=False,
            external=True,
            needs_plate=False,
            cancel="cancel",
            arguments=partial(_dur_args, 30.0, 10.0, 120.0, "deck calibration verification"),
            require=chain_requires(_flex_require_closed, _flex_require_awake, _flex_require_homed),
            start=_flex_start_cal,
            result=partial(_prep_result, ("deck_calibrated", "offset_ok", "elapsed_s")),
            project_end=project_end_runtime(
                ("deck_calibrated",),
                "Verify deck_calibrated on {device} after verify_deck_calibration.",
            ),
            preconditions="Device idle, recovered, awake, door closed, and gantry_homed=True. Cancellable.",
            returns={
                "deck_calibrated": {"description": "Whether deck calibration verification passed"},
                "offset_ok": {"description": "Whether slot offset calibration passed"},
                "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
            },
        ),
        "pick_up_tip": immediate_action(
            "pick_up_tip",
            "Pick up a clean pipette tip from the Opentrons Flex tip rack.",
            arguments=_flex_pick_args,
            require=chain_requires(_flex_require_closed, _flex_require_awake, _flex_require_homed),
            apply=_flex_pick_up_tip,
            project=project_updates({"tip_mounted": True, "tip_dirty": False}),
            preconditions="Device idle, recovered, awake, door closed, gantry_homed=True, no tip mounted.",
            returns={
                "tip_mounted": {"description": "Whether a tip is mounted"},
                "tips_remaining": {"description": "Remaining tips in rack"},
            },
        ),
        "drop_tip": immediate_action(
            "drop_tip",
            "Eject the mounted pipette tip into the Opentrons Flex waste chute.",
            require=chain_requires(_flex_require_closed, _flex_require_awake, _flex_require_homed),
            apply=_flex_drop_tip,
            project=project_updates({"tip_mounted": False, "tip_dirty": False}),
            preconditions="Device idle, recovered, awake, door closed, gantry_homed=True, and tip mounted.",
            returns={
                "tip_mounted": {"description": "Whether a tip remains mounted"},
                "ejected_tips": {"description": "Cumulative ejected tips count"},
            },
        ),
        "standby": immediate_action(
            "standby",
            "Place the Opentrons Flex into standby (clears gantry_homed and deck_calibrated).",
            apply=_flex_standby,
            project=project_updates({"standby": True, "gantry_homed": False, "deck_calibrated": False}),
            preconditions="Device idle and recovered.",
            returns={"standby": {"description": "Whether the Flex is in standby"}},
        ),
        "transfer": immediate_action(
            "transfer",
            "Execute a single-channel well-to-well transfer on the Opentrons Flex with liquid class and tip policy.",
            arguments=_flex_transfer_args,
            require=chain_requires(
                _flex_require_closed, _flex_require_awake, _flex_require_homed, _flex_transfer_runtime_check,
            ),
            apply=_flex_transfer_apply,
            preconditions=(
                "Device idle, recovered, awake, door closed, gantry_homed=True; mount a tip or use "
                "--tip-policy new, and verify_deck_calibration for full volume accuracy."
            ),
            returns={
                "source": {"description": "Source well ID"},
                "destination": {"description": "Destination well ID"},
                "requested_volume_ul": {"description": "Requested transfer volume", "unit": "µL"},
                "liquid_class": {"description": "Applied liquid class"},
                "tip_mounted": {"description": "Whether a tip remains mounted"},
                "tip_dirty": {"description": "Whether the mounted tip carries liquid residue"},
                "carryover_events": {"description": "Cumulative dirty-tip cross-source carryover events"},
            },
        ),
    }
    return register_official_station(
        base,
        public_state=_flex_public_state,
        faults=_FLEX_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- registration

STAGE3B5_STATIONS = ()


def register_stage3b5():
    """Register all seven Stage 3B Wave 5 official_ops stations in OPT_IN_MODES."""
    global STAGE3B5_STATIONS
    STAGE3B5_STATIONS = (
        _register_reader_official(),
        _register_centrifuge_official(),
        _register_inc_shaker_official(),
        _register_incubator_official(),
        _register_shaker_official(),
        _register_washer_official(),
        _register_flex_official(),
    )
    return STAGE3B5_STATIONS


register_stage3b5()
