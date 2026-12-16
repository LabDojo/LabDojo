"""Stage 3B Wave 1 official_ops CLI station adapters (OPT_IN_MODES, 38 -> 44).

Registers explicit ``cli_mode = "official_ops"`` stations for the six Wave 3B-1
biological instruments aligned with docs/design/official_ops_stage3b_wave1_spec.md:
  - qpcr_cycler (Bio-Rad CFX Maestro): open_lid/close_lid, cancellable preheat_lid
    and verify_optics, synchronous check_lid_seal, AccessOpen interlock, and lid
    evaporation / optical drift traps.
  - microvolume_uv (Thermo NanoDrop One): open_arm/close_arm, cancellable
    clean_pedestal, synchronous check_pedestal, AccessOpen interlock, and pedestal
    carryover trap.
  - cem_libertyblue (CEM Liberty Blue 2.0): open_hood/close_hood, labware loading,
    cancellable prime_reagents/purge_nitrogen/calibrate_microwave/clean_vessel and
    start_synthesis, CoverOpen interlock.
  - cytiva_oligosynt (Cytiva AKTA oligosynt): open_enclosure/close_enclosure,
    labware loading, cancellable prime_amidites/flush_acetonitrile/pressure_test_column
    and start_synthesis, CoverOpen & PressureLimitExceeded interlocks.
  - ignite (Cytiva NanoAssemblr Ignite): open_lid/close_lid, labware loading,
    load_cartridge/eject_cartridge/verify_cartridge, cancellable prime_lines/
    purge_bubbles/start_run, single-use cartridge & AccessOpen/DoorClosed interlocks.
  - gridion_mk1 (Oxford Nanopore MinKNOW GridION Mk1): 5-slot (X1..X5) standalone
    nanopore sequencing kernel with open_slot_lid/close_slot_lid, load/unload_flow_cell,
    load_library, cancellable check_flow_cell/prime_flow_cell/start_sequencing/
    wash_flow_cell, stop_sequencing, and SlotLidOpen/SlotLidClosed interlocks.
"""

from copy import deepcopy
from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError, arg

from .. import batch_physchem, gridion_empty, microvolume_uv, qpcr_cycler
from ..batch_common import external_job
from ..common import Station, StationAction
from .common import (
    MODE,
    chain_requires,
    fault_spec,
    immediate_action,
    merge_faults,
    physchem_official_args,
    physchem_official_validate,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    reject_official,
    require_door_closed,
    require_door_open,
)


# ---------------------------------------------------------------- field projections & fault tables

_QPCR_LEGACY_STATE_FIELDS = (
    "lid_open",
    "lid_preheated",
    "lid_temperature_c",
    "optics_verified",
    "lid_seal_checked",
)
_QPCR_STATE_FIELDS = (
    *_QPCR_LEGACY_STATE_FIELDS,
    "current_cycle",
    "stage",
    "block_temperature_c",
)
_QPCR_PREHEAT_FIELDS = ("lid_temperature_c", "lid_preheated", "target_temperature_c", "elapsed_s")
_QPCR_OPTICS_FIELDS = ("optics_verified", "elapsed_s")
_QPCR_SEAL_FIELDS = ("plate_id", "plate_seal", "lid_seal_checked")

_UV_STATE_FIELDS = ("arm_open", "blank_measured")
_UV_LEGACY_STATE_FIELDS = ("arm_open", "pedestal_clean", "blank_measured", "pedestal_checked")
_UV_CLEAN_FIELDS = ("wipe_cycles", "elapsed_s")
_UV_CHECK_FIELDS = ("pedestal_clean", "pedestal_checked", "status")

_LB_STATE_FIELDS = (
    "hood_open",
    "reagents_primed",
    "primed_ml",
    "nitrogen_purged",
    "purged_s",
    "microwave_calibrated",
    "vessel_clean",
    "clean_wash_ml",
)
_LB_PRIME_FIELDS = ("reagents_primed", "primed_ml", "elapsed_s")
_LB_PURGE_FIELDS = ("nitrogen_purged", "purged_s", "elapsed_s")
_LB_CAL_FIELDS = ("microwave_calibrated", "elapsed_s")
_LB_CLEAN_FIELDS = ("vessel_clean", "clean_wash_ml", "elapsed_s")

_OLIGO_STATE_FIELDS = (
    "enclosure_open",
    "amidites_primed",
    "primed_ml",
    "lines_flushed",
    "flushed_cv",
    "pressure_tested",
    "last_test_pressure_bar",
)
_OLIGO_PRIME_FIELDS = ("amidites_primed", "primed_ml", "elapsed_s")
_OLIGO_FLUSH_FIELDS = ("lines_flushed", "flushed_cv", "elapsed_s")
_OLIGO_PTEST_FIELDS = ("pressure_tested", "measured_pressure_bar", "elapsed_s")

_IGNITE_STATE_FIELDS = (
    "lid_open",
    "cartridge_loaded",
    "cartridge_id",
    "cartridge_type",
    "cartridge_used",
    "cartridge_verified",
    "lines_primed",
    "primed_volume_ml",
    "bubbles_purged",
    "purged_volume_ml",
)
_IGNITE_LOAD_CART_FIELDS = ("cartridge_loaded", "cartridge_id", "cartridge_type")
_IGNITE_EJECT_CART_FIELDS = ("cartridge_loaded", "ejected_cartridge_id")
_IGNITE_VERIFY_CART_FIELDS = (
    "cartridge_id",
    "cartridge_type",
    "cartridge_verified",
    "total_flow_rate_ml_min",
    "flow_rate_ratio",
)
_IGNITE_PRIME_FIELDS = ("lines_primed", "primed_volume_ml", "elapsed_s")
_IGNITE_PURGE_FIELDS = ("bubbles_purged", "purged_volume_ml", "elapsed_s")

_GRIDION_SLOTS = ("X1", "X2", "X3", "X4", "X5")
_GRIDION_FLOW_CELL_TYPES = ("FLO-MIN114", "FLO-MIN106D")
_GRIDION_KITS = ("SQK-LSK114", "SQK-RBK114")
_GRIDION_CHECK_FIELDS = (
    "position",
    "flow_cell_id",
    "pores_checked",
    "active_pores",
    "warranty_passed",
    "elapsed_s",
)
_GRIDION_PRIME_FIELDS = ("position", "primed", "primed_volume_ul", "elapsed_s")
_GRIDION_WASH_FIELDS = ("position", "washed", "elapsed_s")
_GRIDION_SEQ_FIELDS = (
    "position",
    "flow_cell_id",
    "kit",
    "reads_total",
    "reads_passed",
    "pass_bases_mb",
    "mean_qscore",
    "n50_bp",
    "pore_occupancy_pct",
    "elapsed_h",
    "duration_s",
)

_QPCR_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The heated lid of the qPCR cycler is open.",
        "call close_lid before preheating, verifying optics, checking seal, or running qPCR",
    ),
    "CarrierMissing": fault_spec(
        "No PCR plate is seated in the qPCR block.",
        "open_lid and move a sealed PCR plate into the nest first",
    ),
    "DeviceBusy": fault_spec(
        "The qPCR cycler is already running a job.",
        "wait for the active job to finish or cancel it",
    ),
    "NoActiveJob": fault_spec(
        "The qPCR cycler has no active job to cancel.",
        "check status before cancelling",
    ),
}

_UV_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The microvolume UV sampling arm is raised open.",
        "call close_arm before checking the pedestal, blanking, or measuring UV",
    ),
    "CarrierMissing": fault_spec(
        "No plate is seated at the microvolume UV station.",
        "move an unsealed plate into the nest first",
    ),
    "DeviceBusy": fault_spec(
        "The microvolume UV instrument is already running a job.",
        "wait for the active job to finish or cancel it",
    ),
    "NoActiveJob": fault_spec(
        "The microvolume UV instrument has no active job to cancel.",
        "check status before cancelling",
    ),
}

_SYNTHESIS_COVER_FAULTS = {
    "CoverOpen": fault_spec(
        "The safety hood or column enclosure is open.",
        "close the hood or enclosure before priming, calibrating, testing, or starting synthesis",
    ),
}

_IGNITE_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The Ignite top lid is open.",
        "call close_lid before verifying cartridge, priming lines, purging bubbles, or starting a run",
    ),
    "DoorClosed": fault_spec(
        "The Ignite top lid is closed.",
        "call open_lid before loading or unloading cartridges or syringes",
    ),
    "CartridgeMissing": fault_spec(
        "No disposable microfluidic mixing cartridge is installed.",
        "open_lid and call load_cartridge first",
    ),
    "CartridgeAlreadyUsed": fault_spec(
        "The installed single-use cartridge has already been used.",
        "open_lid, call eject_cartridge, and load a fresh cartridge",
    ),
    "CartridgeNotVerified": fault_spec(
        "The installed cartridge has not been verified since loading.",
        "call verify_cartridge with the lid closed before start_run",
    ),
}

_GRIDION_OFFICIAL_FAULTS = {
    "thermal_fault": fault_spec(
        "A GridION sequencing slot encountered a thermal control fault.",
        "call recover and inspect slot status before restarting",
    ),
    "SlotLidOpen": fault_spec(
        "The target sequencing slot lid is open.",
        "call close_slot_lid on the slot before QC or sequencing",
    ),
    "SlotLidClosed": fault_spec(
        "The target sequencing slot lid is closed.",
        "call open_slot_lid on the slot before loading or unloading a flow cell",
    ),
    "FlowCellMissing": fault_spec(
        "No flow cell is installed in the target slot.",
        "open_slot_lid and call load_flow_cell first",
    ),
    "LibraryNotLoaded": fault_spec(
        "No sequencing library is loaded in the target slot.",
        "call load_library on the slot before start_sequencing",
    ),
    "SlotBusy": fault_spec(
        "The target sequencing slot already has an active job.",
        "wait for the slot job to complete or cancel it",
    ),
    "InvalidSlot": fault_spec(
        "Unknown GridION sequencing slot position.",
        "use one of X1, X2, X3, X4, or X5",
    ),
    "PositionOccupied": fault_spec(
        "The target slot or flow cell ID is already occupied.",
        "unload the existing flow cell first",
    ),
    "DeviceFaulted": fault_spec(
        "The GridION device is in a faulted state.",
        "call recover first",
    ),
    "NoActiveJob": fault_spec(
        "No active job is running on the target slot.",
        "check status before cancelling or stopping",
    ),
    "CommandRejected": fault_spec(
        "The GridION refused the operation in its current state.",
        "inspect read <device> before retrying",
    ),
}


# ---------------------------------------------------------------- shared lazy helpers

def _translate_official_error(error):
    error_id = getattr(error, "error_id", None) or "CommandRejected"
    fix = getattr(error, "fix", None) or "inspect read <device> before retrying"
    reject_official(error_id, str(error), fix)


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def project(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return project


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


def _physchem_immediate_args(asset, verb, device, parameters, plate):
    cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
    cmd = cls.OFFICIAL_OPS_IMMEDIATE[verb]
    return {
        name: batch_physchem.to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=False)
        for name, spec in cmd["arguments"].items()
    }


def _physchem_immediate_validate(asset, verb, view, values):
    cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
    cmd = cls.OFFICIAL_OPS_IMMEDIATE[verb]
    for name, spec in cmd["arguments"].items():
        if name in values:
            batch_physchem.checked_native(name, spec, values[name], cls.POSITIONS)


@cache
def _qpcr_ambient_c():
    from labdojo.simulator import nucleic_acid_devices as nad

    return float(nad.OFFICIAL_OPS_DEFAULTS["qpcr.lid_ambient_c"]["value"])


@cache
def _uv_max_wipes():
    from labdojo.simulator import nucleic_acid_devices as nad

    return int(nad.OFFICIAL_OPS_DEFAULTS["uv.pedestal_max_wipe_cycles"]["value"])


def _plate_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.inspect()["time_s"]):
        obj.advance_to(native_s)


def _plate_job_record(obj, _device, kernel_id):
    return obj.job_result(kernel_id)


def _plate_job_end(obj, _device, kernel_id):
    return float(obj.job_result(kernel_id)["expected_finish_s"])


def _plate_stop(obj, _device, _kernel_id):
    return obj.cancel(now_s=float(obj.inspect()["time_s"]))


# ---------------------------------------------------------------- 1. qpcr_cycler (CFX Maestro)

@cache
def _qpcr_thermal_constants():
    from labdojo.simulator import nucleic_acid_devices as nad

    return (
        float(nad.INSTRUMENT_PARAMETERS["qpcr.start_temperature_c"]["value"]),
        float(nad.INSTRUMENT_PARAMETERS["qpcr.denature_min_c"]["value"]),
    )


def _qpcr_stage_name(stage_index, repeats, step, hot_c, *, in_read=False):
    if in_read:
        return "plate_read"
    if repeats <= 1 and stage_index == 0 and step["temperature"] >= hot_c:
        return "initial_denaturation"
    if repeats > 1:
        return "denaturation" if step["temperature"] >= hot_c else "annealing_extension"
    return "hold"


def _qpcr_thermal_telemetry_at(protocol, specifications, elapsed_s):
    """Pure nominal thermal block telemetry from public protocol, specs, and elapsed_s."""
    block_c, hot_c = _qpcr_thermal_constants()
    now_s = 0.0
    average_rate = float(specifications["average_ramp_rate_c_s"])
    scan_s = float(specifications["scan_single_channel_s"])
    target_elapsed = max(0.0, float(elapsed_s))
    completed_cycles = 0

    for stage_index, stage in enumerate(protocol["stages"]):
        steps = stage["steps"]
        repeats = int(stage["repeats"])
        is_cycling = repeats > 1 or any(step.get("plate_read") for step in steps)
        for repeat in range(repeats):
            cycle_num = (completed_cycles + repeat + 1) if is_cycling else completed_cycles
            for step in steps:
                target_c = float(step["temperature"])
                hold_s = float(step["hold_seconds"])
                rate = float(step.get("rate", average_rate))
                ramp_s = abs(target_c - block_c) / rate if rate > 0 else 0.0
                stage_label = _qpcr_stage_name(stage_index, repeats, step, hot_c)
                if ramp_s > 0.0 and target_elapsed < now_s + ramp_s:
                    frac = (target_elapsed - now_s) / ramp_s
                    cur_c = block_c + (target_c - block_c) * frac
                    return cycle_num, stage_label, round(cur_c, 2)
                now_s += ramp_s
                block_c = target_c
                if target_elapsed <= now_s + hold_s:
                    return cycle_num, stage_label, round(block_c, 2)
                now_s += hold_s
                if step.get("plate_read"):
                    if target_elapsed <= now_s + scan_s:
                        return cycle_num, "plate_read", round(block_c, 2)
                    now_s += scan_s
        if is_cycling:
            completed_cycles += repeats

    if melt := protocol.get("melt"):
        low, high, increment = (float(melt[name]) for name in ("start_temperature", "end_temperature", "increment"))
        count = int((high - low) / increment + 1e-9)
        melt_rate = float(melt.get("rate", average_rate))
        melt_hold = float(melt["hold_seconds"])
        for index in range(count + 1):
            target_c = round(low + index * increment, 9)
            ramp_s = abs(target_c - block_c) / melt_rate if melt_rate > 0 else 0.0
            if ramp_s > 0.0 and target_elapsed < now_s + ramp_s:
                frac = (target_elapsed - now_s) / ramp_s
                cur_c = block_c + (target_c - block_c) * frac
                return completed_cycles, "melt", round(cur_c, 2)
            now_s += ramp_s
            block_c = target_c
            if target_elapsed <= now_s + melt_hold + scan_s:
                return completed_cycles, "melt", round(block_c, 2)
            now_s += melt_hold + scan_s

    return completed_cycles, "hold", round(block_c, 2)


def _qpcr_setup(session, device):
    qpcr_cycler.setup(session, device)
    dev = session.device_object(device)
    dev.official_ops = True
    dev.qpcr_specs = dict(session.catalog["qpcr_cycler"]["specifications"])
    dev.legacy_qpcr_v1 = (
        getattr(session, "task", None) == "official_ops_qpcr_cfx_v1"
        and getattr(session, "task_version", 1) == 1
    )
    return dev


def _qpcr_public_state(obj):
    if obj is None:
        return preview_state(
            {"plate_id": None, "plate_seal": None},
            {
                "lid_open": False,
                "lid_preheated": False,
                "lid_temperature_c": _qpcr_ambient_c(),
                "optics_verified": False,
                "lid_seal_checked": False,
                "current_cycle": None,
                "stage": "idle",
                "block_temperature_c": _qpcr_ambient_c(),
            },
        )
    view = obj.inspect()
    out = pick(view, _QPCR_LEGACY_STATE_FIELDS)
    if getattr(obj, "legacy_qpcr_v1", False):
        return out
    current_cycle = None
    stage = "idle"
    block_temp_c = round(_qpcr_ambient_c(), 2)
    active_id = view.get("active_job")
    if active_id is not None:
        job = obj.job_result(active_id)
        if job.get("command") in ("run_protocol", "run_qpcr", "run_thermal_program"):
            protocol = (job.get("parameters") or {}).get("protocol") or obj.protocol
            elapsed = max(0.0, float(view["time_s"]) - float(job["started_s"]))
            specs = getattr(obj, "qpcr_specs", None)
            if specs:
                current_cycle, stage, block_temp_c = _qpcr_thermal_telemetry_at(protocol, specs, elapsed)
    out.update(
        current_cycle=current_cycle,
        stage=stage,
        block_temperature_c=block_temp_c,
    )
    return out


_qpcr_require_lid_closed = require_door_closed(
    action_label="operate qPCR cycler",
    field="lid_open",
    error_id="AccessOpen",
    message="{device} heated lid is open",
    fix="call close_lid first",
    check="Verify that the heated lid of {device} is closed.",
)


def _qpcr_open_lid_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.open_lid(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"lid_open": bool(raw["lid_open"]), "lid_seal_checked": bool(raw["lid_seal_checked"])}


def _qpcr_close_lid_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.close_lid(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"lid_open": bool(raw["lid_open"])}


def _qpcr_preheat_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target heated lid temperature (defaults to 105 C)",
            unit="°C",
            minimum=30.0,
            maximum=110.0,
            required=False,
        ),
    }


def _qpcr_preheat_start(device_obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.preheat_lid(values.get("target_temperature_c"))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _qpcr_preheat_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _QPCR_PREHEAT_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _qpcr_verify_start(device_obj, _device, _values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.verify_optics()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _qpcr_verify_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _QPCR_OPTICS_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _qpcr_check_seal_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.check_lid_seal(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, _QPCR_SEAL_FIELDS)


def _qpcr_run_start(base_start, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_qpcr_official():
    base = qpcr_cycler.STATION
    actions = dict(base.actions)
    run_act = actions["run_protocol"]
    actions["run_protocol"] = replace(
        run_act,
        require=chain_requires(_qpcr_require_lid_closed, run_act.require),
        start=partial(_qpcr_run_start, run_act.start),
        preconditions=(
            "Plate seated at this device and sealed, heated lid closed, device idle; "
            "run preheat_lid, verify_optics, and check_lid_seal before starting for bias-free Ct."
        ),
    )
    actions["open_lid"] = immediate_action(
        "open_lid",
        "Open the motorized heated lid for plate loading or unloading.",
        apply=_qpcr_open_lid_apply,
        allow_faulted=True,
        project=project_updates({"lid_open": True, "lid_seal_checked": False}),
        preconditions="Device idle (faulted allowed). Invalidates lid_seal_checked.",
        returns={
            "lid_open": {"description": "Whether the heated lid is open"},
            "lid_seal_checked": {"description": "Whether lid seal pressure check is current"},
        },
    )
    actions["close_lid"] = immediate_action(
        "close_lid",
        "Close and clamp the motorized heated lid.",
        apply=_qpcr_close_lid_apply,
        allow_faulted=True,
        project=project_updates({"lid_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"lid_open": {"description": "Whether the heated lid is open"}},
    )
    actions["preheat_lid"] = StationAction(
        name="preheat_lid",
        description="Preheat the motorized heated lid to prevent reaction condensation and evaporation.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_qpcr_preheat_args,
        require=_qpcr_require_lid_closed,
        start=_qpcr_preheat_start,
        result=_qpcr_preheat_result,
        project_end=project_end_runtime(
            ("lid_temperature_c", "lid_preheated"),
            "Verify lid_temperature_c and lid_preheated on {device} after preheat_lid.",
        ),
        preconditions="Device idle and heated lid closed. Cancellable.",
        returns={
            "lid_temperature_c": {"description": "Heated lid temperature after preheat", "unit": "°C"},
            "lid_preheated": {"description": "Whether lid temperature reached anti-condensation threshold"},
            "target_temperature_c": {"description": "Requested target lid temperature", "unit": "°C"},
            "elapsed_s": {"description": "Elapsed preheat duration", "unit": "s"},
        },
    )
    actions["verify_optics"] = StationAction(
        name="verify_optics",
        description="Run LED excitation and photodiode dark-current/gain optical verification.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        require=_qpcr_require_lid_closed,
        start=_qpcr_verify_start,
        result=_qpcr_verify_result,
        project_end=project_end_runtime(
            ("optics_verified",),
            "Verify optics_verified on {device} after verify_optics.",
        ),
        preconditions="Device idle and heated lid closed. Cancellable.",
        returns={
            "optics_verified": {"description": "Whether optical channel verification completed"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["check_lid_seal"] = StationAction(
        name="check_lid_seal",
        description="Check heated lid clamping engagement and optical film seal on the seated PCR plate.",
        synchronous=True,
        needs_plate=True,
        require=_qpcr_require_lid_closed,
        apply=_qpcr_check_seal_apply,
        project=project_updates(
            {},
            runtime_fields=("lid_seal_checked",),
            check_template="Verify lid_seal_checked on {device} after check_lid_seal.",
        ),
        preconditions="Device idle, heated lid closed, and PCR plate seated in the block.",
        returns={
            "plate_id": {"description": "Seated plate ID"},
            "plate_seal": {"description": "Observed public plate seal state"},
            "lid_seal_checked": {"description": "Whether seated plate passed optical seal verification"},
        },
    )
    station = replace(
        base,
        access="lid",
        setup=_qpcr_setup,
        advance=_plate_advance,
        job_record=_plate_job_record,
        job_end=_plate_job_end,
        stop=_plate_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_qpcr_public_state,
        faults=_QPCR_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 2. microvolume_uv (NanoDrop One)

def _uv_setup(session, device):
    microvolume_uv.setup(session, device)
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _uv_public_state(obj, *, legacy=False):
    if obj is None:
        defaults = {
            "arm_open": False,
            "blank_measured": False,
        }
        if legacy:
            defaults.update(pedestal_clean=True, pedestal_checked=False)
        return preview_state(
            {"plate_id": None, "plate_seal": None},
            defaults,
        )
    return pick(obj.inspect(), _UV_LEGACY_STATE_FIELDS if legacy else _UV_STATE_FIELDS)


_uv_require_arm_closed = require_door_closed(
    action_label="operate microvolume UV pedestal",
    field="arm_open",
    error_id="AccessOpen",
    message="{device} sampling arm is open",
    fix="call close_arm first",
    check="Verify that the sampling arm of {device} is closed.",
)


def _uv_open_arm_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.open_arm(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"arm_open": bool(raw["arm_open"])}


def _uv_close_arm_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.close_arm(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"arm_open": bool(raw["arm_open"])}


def _uv_clean_args(_device, _parameters, _plate):
    return {
        "wipe_cycles": arg(
            "integer",
            "number of deionized-water pedestal wipe cycles (defaults to 1)",
            minimum=1,
            maximum=_uv_max_wipes(),
            required=False,
        ),
    }


def _uv_clean_start(device_obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    cycles = int(values.get("wipe_cycles", 1))
    try:
        return device_obj.clean_pedestal(wipe_cycles=cycles)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _uv_clean_result(record, elapsed_s, *, legacy=False):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _UV_CLEAN_FIELDS)
    if (legacy or record.get("status") == "completed") and "pedestal_clean" in raw:
        out["pedestal_clean"] = bool(raw["pedestal_clean"])
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _uv_check_pedestal_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.check_pedestal(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, _UV_CHECK_FIELDS)


def _uv_run_start(base_start, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _uv_station(*, legacy=False):
    base = microvolume_uv.STATION
    actions = dict(base.actions)
    blank_act = actions["blank"]
    actions["blank"] = replace(
        blank_act,
        require=chain_requires(_uv_require_arm_closed, blank_act.require),
        start=partial(_uv_run_start, blank_act.start),
        project_end=project_end_runtime(
            ("blank_measured",),
            "Verify blank_measured on {device} after blank.",
        ),
        preconditions=(
            "Plate seated and unsealed, sampling arm closed, device idle; "
            "run clean_pedestal after high-concentration samples before blanking."
        ),
    )
    measure_act = actions["measure_uv"]
    measure_end = (
        project_end_runtime(
            ("pedestal_clean",),
            "Verify pedestal_clean on {device} after measure_uv (high-concentration reads leave carryover).",
        )
        if legacy
        else project_end_runtime(
            (),
            "Use check_pedestal on {device} to verify the optical path after measure_uv.",
        )
    )
    actions["measure_uv"] = replace(
        measure_act,
        require=chain_requires(_uv_require_arm_closed, measure_act.require),
        start=partial(_uv_run_start, measure_act.start),
        project_end=measure_end,
        preconditions=(
            "Plate seated and unsealed, sampling arm closed, device idle; "
            "run clean_pedestal between high-concentration and low-concentration/blank reads."
        ),
    )
    actions["open_arm"] = immediate_action(
        "open_arm",
        "Raise the microvolume UV sampling arm for pedestal cleaning or sample handling.",
        apply=_uv_open_arm_apply,
        allow_faulted=True,
        project=project_updates({"arm_open": True}),
        preconditions="Device idle (faulted allowed).",
        returns={"arm_open": {"description": "Whether the sampling arm is raised open"}},
    )
    actions["close_arm"] = immediate_action(
        "close_arm",
        "Lower the microvolume UV sampling arm to form the optical measurement column.",
        apply=_uv_close_arm_apply,
        allow_faulted=True,
        project=project_updates({"arm_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"arm_open": {"description": "Whether the sampling arm is raised open"}},
    )
    clean_end = (
        project_end_runtime(
            ("pedestal_clean",),
            "Verify pedestal_clean on {device} after clean_pedestal.",
        )
        if legacy
        else project_end_runtime(
            (),
            "Inspect the completed clean_pedestal result on {device}.",
        )
    )
    clean_pedestal_desc = (
        "Whether pedestal carryover was fully cleared"
        if legacy
        else "Whether the completed cleaning cleared pedestal carryover"
    )
    actions["clean_pedestal"] = StationAction(
        name="clean_pedestal",
        description="Wipe upper and lower pedestals with deionized water to clear prior sample carryover.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_uv_clean_args,
        start=_uv_clean_start,
        result=partial(_uv_clean_result, legacy=legacy),
        project_end=clean_end,
        preconditions="Device idle. Cancellable (partial cancel leaves carryover).",
        returns={
            "wipe_cycles": {"description": "Requested number of pedestal wipe cycles"},
            "pedestal_clean": {"description": clean_pedestal_desc},
            "elapsed_s": {"description": "Elapsed cleaning duration", "unit": "s"},
        },
    )
    check_project = (
        project_updates(
            {"pedestal_checked": True},
            runtime_fields=("pedestal_clean",),
            check_template="Verify pedestal_clean status on {device} after check_pedestal.",
        )
        if legacy
        else project_updates(
            {},
            check_template="Inspect the check_pedestal receipt on {device} for the optical check result.",
        )
    )
    actions["check_pedestal"] = immediate_action(
        "check_pedestal",
        "Inspect the closed microvolume pedestal optical path for residual contamination.",
        require=_uv_require_arm_closed,
        apply=_uv_check_pedestal_apply,
        project=check_project,
        preconditions="Device idle and sampling arm closed.",
        returns={
            "pedestal_clean": {"description": "Whether pedestal absorbance is below contamination threshold"},
            "pedestal_checked": {"description": "Whether pedestal optical path check completed"},
            "status": {"description": "clean or contaminated"},
        },
    )
    station = replace(
        base,
        setup=_uv_setup,
        advance=_plate_advance,
        job_record=_plate_job_record,
        job_end=_plate_job_end,
        stop=_plate_stop,
        allow_plate_device_external=True,
    )
    return replace(
        station,
        layout_opt_in=True,
        public_state=partial(_uv_public_state, legacy=legacy),
        faults=merge_faults(station.faults, _UV_OFFICIAL_FAULTS),
        actions=actions,
    )


def _register_uv_official():
    return stations.register(_uv_station(legacy=False), mode=MODE)


@cache
def nanodrop_uv_v1_station():
    """Reproduce the frozen version 1 NanoDrop UV projection without advertising it as a CLI mode."""
    return _uv_station(legacy=True)


# ---------------------------------------------------------------- 3. cem_libertyblue (Liberty Blue 2.0)

def _lb_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "hood_open": False,
                "reagents_primed": False,
                "primed_ml": 0.0,
                "nitrogen_purged": False,
                "purged_s": 0.0,
                "microwave_calibrated": False,
                "vessel_clean": True,
                "clean_wash_ml": 0.0,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "hood_open": bool(raw["hood_open"]),
        "reagents_primed": bool(raw["reagents_primed"]),
        "primed_ml": float(raw["primed_ml"]),
        "nitrogen_purged": bool(raw["nitrogen_purged"]),
        "purged_s": float(raw["purged_s"]),
        "microwave_calibrated": bool(raw["microwave_calibrated"]),
        "vessel_clean": bool(raw["vessel_clean"]),
        "clean_wash_ml": float(raw["clean_wash_ml"]),
    })
    return state


_lb_require_hood_closed = require_door_closed(
    action_label="operate Liberty Blue",
    field="hood_open",
    error_id="CoverOpen",
    message="{device} protective hood is open",
    fix="call close_hood first",
    check="Verify that the protective hood of {device} is closed.",
)


def _lb_hood_apply(verb, session, device, _values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, verb, {})
    return {"hood_open": bool(reply["hood_open"])}


def _lb_prep_result(fields, record, elapsed_s):
    raw = record.get("result")
    return pick(raw, fields) if isinstance(raw, dict) else {}


def _lb_official_actions(base_station):
    actions = dict(batch_physchem.actions_with_labware(base_station, batch_physchem.synthesis_module, "cem_libertyblue"))
    start_syn = actions["start_synthesis"]
    actions["start_synthesis"] = replace(
        start_syn,
        require=chain_requires(_lb_require_hood_closed, start_syn.require),
        project_end=project_end_runtime(
            ("vessel_clean", "clean_wash_ml"),
            "Verify vessel_clean status on {device} after start_synthesis.",
        ),
        preconditions=(
            "Device idle, protective hood closed, resin vessel and reagent bottles loaded; "
            "complete prime_reagents, purge_nitrogen, and calibrate_microwave before synthesis."
        ),
    )
    actions["open_hood"] = immediate_action(
        "open_hood",
        "Open the microwave cavity protective hood for vessel and reagent access.",
        allow_faulted=True,
        apply=partial(_lb_hood_apply, "open_hood"),
        project=project_updates({"hood_open": True}),
        preconditions="Device idle (faulted allowed).",
        returns={"hood_open": {"description": "Whether the protective hood is open"}},
    )
    actions["close_hood"] = immediate_action(
        "close_hood",
        "Close and interlock the protective hood before fluidics or microwave steps.",
        allow_faulted=True,
        apply=partial(_lb_hood_apply, "close_hood"),
        project=project_updates({"hood_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"hood_open": {"description": "Whether the protective hood is open"}},
    )
    actions["prime_reagents"] = external_job(
        "prime_reagents",
        "Prime amino acid, activator, base, and deprotection delivery lines before synthesis.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cem_libertyblue", "prime_reagents"),
        validate=partial(_synthesis_official_validate, "cem_libertyblue", "prime_reagents"),
        require=_lb_require_hood_closed,
        result=partial(_lb_prep_result, _LB_PRIME_FIELDS),
        project_end=project_end_runtime(
            ("reagents_primed", "primed_ml"),
            "Verify reagents_primed and primed_ml on {device} after prime_reagents.",
        ),
        preconditions="Device idle, recovered, and protective hood closed. Cancellable.",
        returns={
            "reagents_primed": {"description": "Whether cumulative priming volume reached threshold"},
            "primed_ml": {"description": "Cumulative primed reagent volume", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["purge_nitrogen"] = external_job(
        "purge_nitrogen",
        "Purge the manifold and reaction vessel with dry nitrogen to remove moisture and oxygen.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cem_libertyblue", "purge_nitrogen"),
        validate=partial(_synthesis_official_validate, "cem_libertyblue", "purge_nitrogen"),
        require=_lb_require_hood_closed,
        result=partial(_lb_prep_result, _LB_PURGE_FIELDS),
        project_end=project_end_runtime(
            ("nitrogen_purged", "purged_s"),
            "Verify nitrogen_purged and purged_s on {device} after purge_nitrogen.",
        ),
        preconditions="Device idle, recovered, and protective hood closed. Cancellable.",
        returns={
            "nitrogen_purged": {"description": "Whether cumulative dry-nitrogen purge reached threshold"},
            "purged_s": {"description": "Cumulative purge duration", "unit": "s"},
            "elapsed_s": {"description": "Elapsed purge duration", "unit": "s"},
        },
    )
    actions["calibrate_microwave"] = external_job(
        "calibrate_microwave",
        "Calibrate the microwave power and fiber-optic temperature probe before synthesis.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cem_libertyblue", "calibrate_microwave"),
        validate=partial(_synthesis_official_validate, "cem_libertyblue", "calibrate_microwave"),
        require=_lb_require_hood_closed,
        result=partial(_lb_prep_result, _LB_CAL_FIELDS),
        project_end=project_end_runtime(
            ("microwave_calibrated",),
            "Verify microwave_calibrated on {device} after calibrate_microwave.",
        ),
        preconditions="Device idle, recovered, and protective hood closed. Cancellable.",
        returns={
            "microwave_calibrated": {"description": "Whether microwave temperature calibration succeeded"},
            "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
        },
    )
    actions["clean_vessel"] = external_job(
        "clean_vessel",
        "Wash the reaction vessel with DMF to clear residual peptide carryover between runs.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cem_libertyblue", "clean_vessel"),
        validate=partial(_synthesis_official_validate, "cem_libertyblue", "clean_vessel"),
        require=_lb_require_hood_closed,
        result=partial(_lb_prep_result, _LB_CLEAN_FIELDS),
        project_end=project_end_runtime(
            ("vessel_clean", "clean_wash_ml"),
            "Verify vessel_clean and clean_wash_ml on {device} after clean_vessel.",
        ),
        preconditions="Device idle, recovered, and protective hood closed. Cancellable.",
        returns={
            "vessel_clean": {"description": "Whether reaction vessel carryover was cleared"},
            "clean_wash_ml": {"description": "Cumulative wash solvent volume", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed wash duration", "unit": "s"},
        },
    )
    return actions


def _register_libertyblue_official():
    base = batch_physchem.make_station(
        "cem_libertyblue",
        batch_physchem.SYNTHESIS_BATCH,
        "synthesis",
        batch_physchem.synthesis_module,
        measurement_verbs=frozenset(),
        planned_duration=batch_physchem.planned_duration_synthesis,
        error_sanitizer=batch_physchem.sanitize_synthesis_error,
        extra_validator=batch_physchem.extra_validate_synthesis,
    )
    return register_official_station(
        base,
        public_state=_lb_public_state,
        faults=_SYNTHESIS_COVER_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_lb_official_actions, base)),
    )


# ---------------------------------------------------------------- 4. cytiva_oligosynt (AKTA oligosynt)

def _oligo_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "enclosure_open": False,
                "amidites_primed": False,
                "primed_ml": 0.0,
                "lines_flushed": False,
                "flushed_cv": 0.0,
                "pressure_tested": False,
                "last_test_pressure_bar": None,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "enclosure_open": bool(raw["enclosure_open"]),
        "amidites_primed": bool(raw["amidites_primed"]),
        "primed_ml": float(raw["primed_ml"]),
        "lines_flushed": bool(raw["lines_flushed"]),
        "flushed_cv": float(raw["flushed_cv"]),
        "pressure_tested": bool(raw["pressure_tested"]),
        "last_test_pressure_bar": (
            None if raw["last_test_pressure_bar"] is None else float(raw["last_test_pressure_bar"])
        ),
    })
    return state


_oligo_require_enclosure_closed = require_door_closed(
    action_label="operate AKTA oligosynt",
    field="enclosure_open",
    error_id="CoverOpen",
    message="{device} column enclosure is open",
    fix="call close_enclosure first",
    check="Verify that the column enclosure of {device} is closed.",
)


def _oligo_enclosure_apply(verb, session, device, _values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, verb, {})
    return {"enclosure_open": bool(reply["enclosure_open"])}


def _oligo_unload_reset_project(view, values, _checks):
    if str(values.get("position")) == "column":
        view["state"]["pressure_tested"] = False
        view["state"]["last_test_pressure_bar"] = None


def _oligo_official_actions(base_station):
    actions = dict(batch_physchem.actions_with_labware(base_station, batch_physchem.synthesis_module, "cytiva_oligosynt"))
    unload_act = actions["unload_labware"]
    actions["unload_labware"] = replace(
        unload_act,
        project=_chain_projects(unload_act.project, _oligo_unload_reset_project),
    )
    start_syn = actions["start_synthesis"]
    actions["start_synthesis"] = replace(
        start_syn,
        require=chain_requires(_oligo_require_enclosure_closed, start_syn.require),
        preconditions=(
            "Device idle, column enclosure closed, synthesis column and reagent bottles loaded; "
            "complete flush_acetonitrile, prime_amidites, and pressure_test_column before synthesis."
        ),
    )
    actions["open_enclosure"] = immediate_action(
        "open_enclosure",
        "Open the synthesis column compartment enclosure for column and bottle access.",
        allow_faulted=True,
        apply=partial(_oligo_enclosure_apply, "open_enclosure"),
        project=project_updates({"enclosure_open": True}),
        preconditions="Device idle (faulted allowed).",
        returns={"enclosure_open": {"description": "Whether the column enclosure is open"}},
    )
    actions["close_enclosure"] = immediate_action(
        "close_enclosure",
        "Close and interlock the synthesis column compartment enclosure.",
        allow_faulted=True,
        apply=partial(_oligo_enclosure_apply, "close_enclosure"),
        project=project_updates({"enclosure_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"enclosure_open": {"description": "Whether the column enclosure is open"}},
    )
    actions["prime_amidites"] = external_job(
        "prime_amidites",
        "Prime phosphoramidite monomer and activator inlet lines to eliminate dead volume.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cytiva_oligosynt", "prime_amidites"),
        validate=partial(_synthesis_official_validate, "cytiva_oligosynt", "prime_amidites"),
        require=_oligo_require_enclosure_closed,
        result=partial(_lb_prep_result, _OLIGO_PRIME_FIELDS),
        project_end=project_end_runtime(
            ("amidites_primed", "primed_ml"),
            "Verify amidites_primed and primed_ml on {device} after prime_amidites.",
        ),
        preconditions="Device idle, recovered, and column enclosure closed. Cancellable.",
        returns={
            "amidites_primed": {"description": "Whether cumulative amidite priming reached threshold"},
            "primed_ml": {"description": "Cumulative primed amidite volume", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["flush_acetonitrile"] = external_job(
        "flush_acetonitrile",
        "Flush fluidic lines with anhydrous acetonitrile to remove residual moisture.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cytiva_oligosynt", "flush_acetonitrile"),
        validate=partial(_synthesis_official_validate, "cytiva_oligosynt", "flush_acetonitrile"),
        require=_oligo_require_enclosure_closed,
        result=partial(_lb_prep_result, _OLIGO_FLUSH_FIELDS),
        project_end=project_end_runtime(
            ("lines_flushed", "flushed_cv"),
            "Verify lines_flushed and flushed_cv on {device} after flush_acetonitrile.",
        ),
        preconditions="Device idle, recovered, and column enclosure closed. Cancellable.",
        returns={
            "lines_flushed": {"description": "Whether cumulative anhydrous flush reached threshold"},
            "flushed_cv": {"description": "Cumulative flushed column volumes", "unit": "CV"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    actions["pressure_test_column"] = external_job(
        "pressure_test_column",
        "Run a steady-flow column backpressure check within the 25 bar system limit.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "cytiva_oligosynt", "pressure_test_column"),
        validate=partial(_synthesis_official_validate, "cytiva_oligosynt", "pressure_test_column"),
        require=_oligo_require_enclosure_closed,
        result=partial(_lb_prep_result, _OLIGO_PTEST_FIELDS),
        project_end=project_end_runtime(
            ("pressure_tested", "last_test_pressure_bar"),
            "Verify pressure_tested and last_test_pressure_bar on {device} after pressure_test_column.",
        ),
        preconditions="Device idle, recovered, column loaded, and enclosure closed. Cancellable.",
        returns={
            "pressure_tested": {"description": "Whether steady-flow column pressure test passed"},
            "measured_pressure_bar": {"description": "Measured system pressure during test", "unit": "bar"},
            "elapsed_s": {"description": "Elapsed pressure test duration", "unit": "s"},
        },
    )
    return actions


def _register_oligosynt_official():
    base = batch_physchem.make_station(
        "cytiva_oligosynt",
        batch_physchem.SYNTHESIS_BATCH,
        "synthesis",
        batch_physchem.synthesis_module,
        measurement_verbs=frozenset(("start_synthesis",)),
        uncharged_measurement_verbs=frozenset(("start_synthesis",)),
        planned_duration=batch_physchem.planned_duration_synthesis,
        error_sanitizer=batch_physchem.sanitize_synthesis_error,
        extra_validator=batch_physchem.extra_validate_synthesis,
    )
    return register_official_station(
        base,
        public_state=_oligo_public_state,
        faults=_SYNTHESIS_COVER_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_oligo_official_actions, base)),
    )


# ---------------------------------------------------------------- 5. ignite (NanoAssemblr Ignite)

def _ignite_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "lid_open": False,
                "cartridge_loaded": False,
                "cartridge_id": None,
                "cartridge_type": None,
                "cartridge_used": False,
                "cartridge_verified": False,
                "lines_primed": False,
                "primed_volume_ml": 0.0,
                "bubbles_purged": False,
                "purged_volume_ml": 0.0,
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "lid_open": bool(raw["lid_open"]),
        "cartridge_loaded": bool(raw["cartridge_loaded"]),
        "cartridge_id": raw["cartridge_id"],
        "cartridge_type": raw["cartridge_type"],
        "cartridge_used": bool(raw["cartridge_used"]),
        "cartridge_verified": bool(raw["cartridge_verified"]),
        "lines_primed": bool(raw["lines_primed"]),
        "primed_volume_ml": float(raw["primed_volume_ml"]),
        "bubbles_purged": bool(raw["bubbles_purged"]),
        "purged_volume_ml": float(raw["purged_volume_ml"]),
    })
    return state


_ignite_require_lid_open = require_door_open(
    action_label="handle cartridge or syringes",
    field="lid_open",
    error_id="DoorClosed",
    message="{device} top lid is closed",
    fix="call open_lid first",
    check="Verify that the top lid of {device} is open.",
)

_ignite_require_lid_closed = require_door_closed(
    action_label="operate Ignite fluidics",
    field="lid_open",
    error_id="AccessOpen",
    message="{device} top lid is open",
    fix="call close_lid first",
    check="Verify that the top lid of {device} is closed.",
)


def _ignite_require_cartridge_fresh(view, _values, checks):
    state = view["state"]
    loaded = state.get("cartridge_loaded")
    if loaded is False:
        reject_official("CartridgeMissing", f"{view['device']} has no cartridge installed",
                        "open_lid and call load_cartridge first")
    elif loaded is None:
        checks.append(f"Verify cartridge_loaded on {view['device']}.")
    used = state.get("cartridge_used")
    if used is True:
        reject_official("CartridgeAlreadyUsed", f"{view['device']} cartridge is already spent",
                        "open_lid, eject_cartridge, and load a fresh cartridge")
    elif used is None:
        checks.append(f"Verify cartridge_used is false on {view['device']}.")


def _ignite_require_cartridge_verified(view, _values, checks):
    verified = view["state"].get("cartridge_verified")
    if verified is False:
        reject_official("CartridgeNotVerified", f"{view['device']} cartridge has not been verified",
                        "call verify_cartridge with the lid closed before start_run")
    elif verified is None:
        checks.append(f"Verify cartridge_verified is true on {view['device']}.")


def _ignite_immediate_apply(verb, fields, session, device, values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, verb, dict(values))
    return pick(reply, fields)


def _ignite_labware_reset_project(view, values, _checks):
    if str(values.get("position")) in ("aqueous", "organic"):
        view["state"]["lines_primed"] = False
        view["state"]["primed_volume_ml"] = 0.0
        view["state"]["bubbles_purged"] = False
        view["state"]["purged_volume_ml"] = 0.0


def _ignite_load_cartridge_project(view, values, _checks):
    view["state"].update({
        "cartridge_loaded": True,
        "cartridge_id": values.get("cartridge_id"),
        "cartridge_type": values.get("cartridge_type", "NxGen"),
        "cartridge_used": False,
        "cartridge_verified": False,
        "lines_primed": False,
        "primed_volume_ml": 0.0,
        "bubbles_purged": False,
        "purged_volume_ml": 0.0,
    })


def _ignite_eject_cartridge_project(view, _values, _checks):
    view["state"].update({
        "cartridge_loaded": False,
        "cartridge_id": None,
        "cartridge_type": None,
        "cartridge_used": False,
        "cartridge_verified": False,
        "lines_primed": False,
        "primed_volume_ml": 0.0,
        "bubbles_purged": False,
        "purged_volume_ml": 0.0,
    })


def _ignite_run_result(record, elapsed_s):
    return pick(batch_physchem.job_result(record, elapsed_s), ("duration_s",))


def _ignite_official_actions(base_station, *, legacy=False):
    actions = dict(batch_physchem.actions_with_labware(base_station, batch_physchem.physchem_module, "ignite"))
    for verb in ("load_labware", "unload_labware"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            require=chain_requires(_ignite_require_lid_open, act.require),
            project=_chain_projects(act.project, _ignite_labware_reset_project),
        )
    start_run = actions["start_run"]
    start_run_updates = {
        "require": chain_requires(
            _ignite_require_lid_closed,
            _ignite_require_cartridge_fresh,
            _ignite_require_cartridge_verified,
            start_run.require,
        ),
        "project_end": project_end_runtime(
            ("cartridge_used",),
            "Verify cartridge_used is true on {device} after start_run.",
        ),
        "preconditions": (
            "Device idle, top lid closed, fresh cartridge loaded and verified, syringes and collection tube loaded; "
            "complete prime_lines and purge_bubbles before start_run to prevent air-slug LNP degradation."
        ),
    }
    if not legacy:
        start_run_updates["result"] = _ignite_run_result
        start_run_updates["returns"] = pick(start_run.returns, ("duration_s",))
    actions["start_run"] = replace(start_run, **start_run_updates)
    actions["open_lid"] = immediate_action(
        "open_lid",
        "Open the Ignite top lid for cartridge, syringe, and collection tube access.",
        allow_faulted=True,
        apply=partial(_ignite_immediate_apply, "open_lid", ("lid_open",)),
        project=project_updates({"lid_open": True}),
        preconditions="Device idle (faulted allowed).",
        returns={"lid_open": {"description": "Whether the Ignite top lid is open"}},
    )
    actions["close_lid"] = immediate_action(
        "close_lid",
        "Close and interlock the Ignite top lid before fluidic operations.",
        allow_faulted=True,
        apply=partial(_ignite_immediate_apply, "close_lid", ("lid_open",)),
        project=project_updates({"lid_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"lid_open": {"description": "Whether the Ignite top lid is open"}},
    )
    actions["load_cartridge"] = immediate_action(
        "load_cartridge",
        "Install a fresh single-use microfluidic mixing cartridge with the lid open.",
        arguments=partial(_physchem_immediate_args, "ignite", "load_cartridge"),
        require=_ignite_require_lid_open,
        apply=partial(_ignite_immediate_apply, "load_cartridge", _IGNITE_LOAD_CART_FIELDS),
        project=_ignite_load_cartridge_project,
        preconditions="Device idle, top lid open, and cartridge bay empty.",
        returns={
            "cartridge_loaded": {"description": "Whether a microfluidic cartridge is installed"},
            "cartridge_id": {"description": "Installed cartridge barcode"},
            "cartridge_type": {"description": "Cartridge model (NxGen or NxGen500)"},
        },
    )
    actions["load_cartridge"] = replace(
        actions["load_cartridge"],
        validate=partial(_physchem_immediate_validate, "ignite", "load_cartridge"),
    )
    actions["eject_cartridge"] = immediate_action(
        "eject_cartridge",
        "Eject the installed microfluidic mixing cartridge with the lid open.",
        allow_faulted=True,
        require=_ignite_require_lid_open,
        apply=partial(_ignite_immediate_apply, "eject_cartridge", _IGNITE_EJECT_CART_FIELDS),
        project=_ignite_eject_cartridge_project,
        preconditions="Device idle (faulted allowed), top lid open, and a cartridge installed.",
        returns={
            "cartridge_loaded": {"description": "Whether a microfluidic cartridge remains installed"},
            "ejected_cartridge_id": {"description": "Barcode of the ejected cartridge"},
        },
    )
    actions["verify_cartridge"] = immediate_action(
        "verify_cartridge",
        "Scan cartridge barcode, seating, and FRR/TFR compatibility with the lid closed.",
        require=chain_requires(_ignite_require_lid_closed, _ignite_require_cartridge_fresh),
        apply=partial(_ignite_immediate_apply, "verify_cartridge", _IGNITE_VERIFY_CART_FIELDS),
        project=project_updates({"cartridge_verified": True}),
        preconditions="Device idle, top lid closed, and a fresh cartridge installed.",
        returns={
            "cartridge_id": {"description": "Verified cartridge barcode"},
            "cartridge_type": {"description": "Verified cartridge model"},
            "cartridge_verified": {"description": "Whether cartridge verification succeeded"},
            "total_flow_rate_ml_min": {"description": "Configured total flow rate", "unit": "mL/min"},
            "flow_rate_ratio": {"description": "Configured aqueous-to-organic flow rate ratio"},
        },
    )
    actions["prime_lines"] = external_job(
        "prime_lines",
        "Prime aqueous and organic syringe lines through the cartridge to displace trapped air.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "ignite", "prime_lines"),
        validate=partial(physchem_official_validate, "ignite", "prime_lines"),
        require=chain_requires(_ignite_require_lid_closed, _ignite_require_cartridge_fresh),
        result=partial(_lb_prep_result, _IGNITE_PRIME_FIELDS),
        project_end=project_end_runtime(
            ("lines_primed", "primed_volume_ml"),
            "Verify lines_primed and primed_volume_ml on {device} after prime_lines.",
        ),
        preconditions="Device idle, top lid closed, fresh cartridge and aqueous/organic syringes loaded. Cancellable.",
        returns={
            "lines_primed": {"description": "Whether cumulative priming volume reached threshold"},
            "primed_volume_ml": {"description": "Cumulative primed volume sent to waste", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["purge_bubbles"] = external_job(
        "purge_bubbles",
        "Purge residual microbubbles from the cartridge mixing channels before formulation.",
        measurement=False,
        cancellable=True,
        arguments=partial(physchem_official_args, "ignite", "purge_bubbles"),
        validate=partial(physchem_official_validate, "ignite", "purge_bubbles"),
        require=chain_requires(_ignite_require_lid_closed, _ignite_require_cartridge_fresh),
        result=partial(_lb_prep_result, _IGNITE_PURGE_FIELDS),
        project_end=project_end_runtime(
            ("bubbles_purged", "purged_volume_ml"),
            "Verify bubbles_purged and purged_volume_ml on {device} after purge_bubbles.",
        ),
        preconditions="Device idle, top lid closed, fresh cartridge and aqueous/organic syringes loaded. Cancellable.",
        returns={
            "bubbles_purged": {"description": "Whether cumulative purge volume cleared microbubbles"},
            "purged_volume_ml": {"description": "Cumulative purge volume sent to waste", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed purge duration", "unit": "s"},
        },
    )
    return actions


def _ignite_station(*, legacy=False):
    base = batch_physchem.make_station(
        "ignite",
        batch_physchem.PHYSCHEM_BATCH,
        "physchem",
        batch_physchem.physchem_module,
        measurement_verbs=frozenset(),
        planned_duration=batch_physchem.planned_duration_physchem,
        error_sanitizer=batch_physchem.sanitize_physchem_error,
    )
    return replace(
        base,
        layout_opt_in=True,
        public_state=_ignite_public_state,
        faults=merge_faults(base.faults, _IGNITE_OFFICIAL_FAULTS),
        actions=batch_physchem.DeferredActions(partial(_ignite_official_actions, base, legacy=legacy)),
    )


def _register_ignite_official():
    return stations.register(_ignite_station(legacy=False), mode=MODE)


@cache
def ignite_lnp_v1_station():
    """Reproduce the frozen version 1 Ignite projection without advertising it as a CLI mode."""
    return _ignite_station(legacy=True)


# ---------------------------------------------------------------- 6. gridion_mk1 (Oxford Nanopore MinKNOW)

def _gridion_catalog_entry():
    from labdojo.simulator import dna_chain_devices

    entry = deepcopy(dna_chain_devices.catalog_entry("gridion_mk1"))
    view = dict(entry.get("view") or {})
    view.setdefault("model", "models/oxford_nanopore_gridion_mk1.glb")
    entry["view"] = view
    return entry


def _gridion_prepare(device, _instance, faults):
    if faults:
        raise ValueError(
            f"{device}: configure faults for gridion_mk1 under "
            f"[hidden.stations.{device}].faults instead of [hidden.faults.{device}]"
        )


def _gridion_setup(session, device):
    from labdojo.simulator.nanopore_devices import GridIONMk1

    config = session.station_config(device)
    seed = int(config.get("seed", 0))
    raw_faults = config.get("faults") or {}
    faults = {int(k): str(v) for k, v in raw_faults.items()}
    flow_cells = config.get("flow_cells")
    kernel = GridIONMk1(
        seed=seed,
        device_id=device,
        official_ops=True,
        flow_cells=flow_cells,
        faults=faults,
    )
    kernel.legacy_gridion_v1 = (
        getattr(session, "task", None) == "official_ops_gridion_seq_v1"
        and getattr(session, "task_version", 1) == 1
    )
    for pos, slot_cfg in (config.get("initial_slots") or {}).items():
        if not isinstance(slot_cfg, dict) or not slot_cfg.get("flow_cell_id"):
            continue
        kernel.open_slot_lid(pos)
        kernel.load_flow_cell(
            pos,
            str(slot_cfg["flow_cell_id"]),
            str(slot_cfg.get("flow_cell_type", "FLO-MIN114")),
        )
        if not slot_cfg.get("lid_open", False):
            kernel.close_slot_lid(pos)
    return kernel


def _gridion_advance(obj, native_s):
    if obj is None:
        return
    if native_s > obj.time_s:
        obj.advance_to(native_s)


def _gridion_job_record(obj, _device, kernel_id):
    return deepcopy(obj.jobs[kernel_id])


def _gridion_job_end(obj, _device, kernel_id):
    rec = obj.jobs[kernel_id]
    if rec["status"] != "running":
        return float(rec["finished_s"])
    clone = deepcopy(obj)
    target = float(rec["expected_finish_s"])
    clone.advance_to(target)
    done = clone.jobs[kernel_id]
    return float(done["finished_s"] if done["finished_s"] is not None else target)


def _gridion_stop(obj, _device, kernel_id):
    rec = obj.jobs[kernel_id]
    if rec["status"] == "running":
        obj.cancel(position=rec["position"])
    return deepcopy(obj.jobs[kernel_id])


def _gridion_recover(obj, _device):
    try:
        obj.recover()
    except DefinedExecutionError as error:
        _translate_official_error(error)


def _gridion_public_state(obj):
    if obj is None:
        empty_slot = {
            "lid_open": False,
            "flow_cell_id": None,
            "flow_cell_type": None,
            "pores_checked": False,
            "active_pores_reported": None,
            "warranty_passed": None,
            "primed": False,
            "primed_volume_ul": 0.0,
            "library_loaded": False,
            "library_id": None,
            "washed": False,
            "temperature_c": 22.0,
            "slot_state": "empty",
            "slot_temperature_c": 22.0,
            "reads_passed": 0,
            "pass_bases_mb": 0.0,
            "pore_occupancy_pct": 0.0,
        }
        return {
            "state": "preview",
            "lid_open": False,
            "active_slots": [],
            "slots": {pos: deepcopy(empty_slot) for pos in _GRIDION_SLOTS},
        }
    return obj.public_state()


def _gridion_evaluator_state(obj):
    return {} if obj is None else obj.truth()


def _gridion_pos_arg():
    return {"position": arg("string", "GridION sequencing slot position", enum=list(_GRIDION_SLOTS))}


def _gridion_sync_call(fn, session, device, values):
    obj = session.station_object(device)
    try:
        return fn(obj, values)
    except DefinedExecutionError as error:
        _translate_official_error(error)


def _gridion_start_call(fn, obj, _device, values, _settings):
    try:
        return fn(obj, values)
    except DefinedExecutionError as error:
        _translate_official_error(error)


def _gridion_require_slot(
    view,
    values,
    checks,
    *,
    need_lid_open=None,
    need_flow_cell=None,
    need_library=False,
):
    pos = values.get("position")
    slots = view["state"].get("slots")
    if not isinstance(slots, dict) or pos not in slots:
        checks.append(f"Verify slot {pos} state on {view['device']}.")
        return
    slot = slots[pos]
    if slot.get("slot_state") == "running":
        reject_official("SlotBusy", f"slot {pos} is active", "wait or cancel first")
    lid_open = slot.get("lid_open")
    if need_lid_open is True and lid_open is False:
        reject_official("SlotLidClosed", f"slot {pos} lid is closed", f"call open_slot_lid --position {pos} first")
    if need_lid_open is False and lid_open is True:
        reject_official("SlotLidOpen", f"slot {pos} lid is open", f"call close_slot_lid --position {pos} first")
    fc_id = slot.get("flow_cell_id")
    if need_flow_cell is True and fc_id is None:
        reject_official("FlowCellMissing", f"slot {pos} holds no flow cell", "call load_flow_cell first")
    if need_flow_cell is False and fc_id is not None:
        reject_official("PositionOccupied", f"slot {pos} already holds {fc_id!r}", "call unload_flow_cell first")
    if need_library and slot.get("library_loaded") is False:
        reject_official("LibraryNotLoaded", f"slot {pos} has no loaded library", "call load_library first")


def _gridion_project_lid(opened, view, values, _checks):
    pos = values.get("position")
    slots = view["state"].get("slots")
    if isinstance(slots, dict) and pos in slots:
        slots[pos]["lid_open"] = opened
        view["state"]["lid_open"] = any(bool(s.get("lid_open")) for s in slots.values())


def _gridion_project_load_fc(view, values, _checks):
    pos = values.get("position")
    slots = view["state"].get("slots")
    if isinstance(slots, dict) and pos in slots:
        slots[pos].update({
            "flow_cell_id": values.get("flow_cell_id"),
            "flow_cell_type": values.get("flow_cell_type", "FLO-MIN114"),
            "pores_checked": False,
            "active_pores_reported": None,
            "warranty_passed": None,
            "primed": False,
            "primed_volume_ul": 0.0,
            "library_loaded": False,
            "library_id": None,
            "washed": False,
            "slot_state": "idle",
        })
        if "slot_temperature_c" in slots[pos]:
            slots[pos].update({
                "slot_temperature_c": 22.0,
                "reads_passed": 0,
                "pass_bases_mb": 0.0,
                "pore_occupancy_pct": 0.0,
            })


def _gridion_project_unload_fc(view, values, _checks):
    pos = values.get("position")
    slots = view["state"].get("slots")
    if isinstance(slots, dict) and pos in slots:
        lid = slots[pos].get("lid_open", True)
        slots[pos].update({
            "lid_open": lid,
            "flow_cell_id": None,
            "flow_cell_type": None,
            "pores_checked": False,
            "active_pores_reported": None,
            "warranty_passed": None,
            "primed": False,
            "primed_volume_ul": 0.0,
            "library_loaded": False,
            "library_id": None,
            "washed": False,
            "slot_state": "empty",
        })
        if "slot_temperature_c" in slots[pos]:
            slots[pos].update({
                "slot_temperature_c": 22.0,
                "reads_passed": 0,
                "pass_bases_mb": 0.0,
                "pore_occupancy_pct": 0.0,
            })


def _gridion_project_load_lib(view, values, _checks):
    pos = values.get("position")
    slots = view["state"].get("slots")
    if isinstance(slots, dict) and pos in slots:
        slots[pos]["library_loaded"] = True
        slots[pos]["library_id"] = values.get("library_id")
        slots[pos]["washed"] = False


def _gridion_stop_seq_apply(session, device, values):
    obj = session.station_object(device)
    try:
        out = obj.stop_sequencing(values["position"])
    except DefinedExecutionError as error:
        _translate_official_error(error)
    session.refresh_external_jobs()
    raw = out.get("result") if isinstance(out, dict) else {}
    res = pick(raw if isinstance(raw, dict) else {}, _GRIDION_SEQ_FIELDS)
    if isinstance(out, dict) and "status" in out:
        res["status"] = out["status"]
    return res


def _gridion_job_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _register_gridion_official():
    base = gridion_empty.STATION
    actions = {
        "open_slot_lid": immediate_action(
            "open_slot_lid",
            "Open the lid of a GridION sequencing slot (X1..X5).",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg(),
            allow_faulted=True,
            allow_running=True,
            require=partial(_gridion_require_slot),
            apply=partial(_gridion_sync_call, lambda obj, v: obj.open_slot_lid(v["position"])),
            project=partial(_gridion_project_lid, True),
            preconditions="Target slot idle (other slots may run concurrently; faulted allowed).",
            returns={
                "position": {"description": "Target slot ID (X1..X5)"},
                "lid_open": {"description": "Whether the slot lid is open"},
            },
        ),
        "close_slot_lid": immediate_action(
            "close_slot_lid",
            "Close the lid of a GridION sequencing slot (X1..X5).",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg(),
            allow_faulted=True,
            allow_running=True,
            require=partial(_gridion_require_slot),
            apply=partial(_gridion_sync_call, lambda obj, v: obj.close_slot_lid(v["position"])),
            project=partial(_gridion_project_lid, False),
            preconditions="Target slot idle (other slots may run concurrently; faulted allowed).",
            returns={
                "position": {"description": "Target slot ID (X1..X5)"},
                "lid_open": {"description": "Whether the slot lid is open"},
            },
        ),
        "load_flow_cell": immediate_action(
            "load_flow_cell",
            "Install a nanopore flow cell into an open empty GridION slot.",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "flow_cell_id": arg("string", "unique flow cell identifier, e.g. FC-B02"),
                "flow_cell_type": arg(
                    "string",
                    "flow cell chemistry model (defaults to FLO-MIN114)",
                    enum=list(_GRIDION_FLOW_CELL_TYPES),
                    required=False,
                ),
            },
            allow_running=True,
            require=partial(_gridion_require_slot, need_lid_open=True, need_flow_cell=False),
            apply=partial(
                _gridion_sync_call,
                lambda obj, v: obj.load_flow_cell(
                    v["position"], v["flow_cell_id"], v.get("flow_cell_type", "FLO-MIN114")
                ),
            ),
            project=_gridion_project_load_fc,
            preconditions="Device recovered, target slot lid open, and slot empty.",
            returns={
                "position": {"description": "Target slot ID"},
                "flow_cell_id": {"description": "Installed flow cell ID"},
                "flow_cell_type": {"description": "Flow cell model"},
                "slot_state": {"description": "Updated slot state (idle)"},
            },
        ),
        "unload_flow_cell": immediate_action(
            "unload_flow_cell",
            "Remove a flow cell from an open idle GridION slot.",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg(),
            allow_faulted=True,
            allow_running=True,
            require=partial(_gridion_require_slot, need_lid_open=True, need_flow_cell=True),
            apply=partial(_gridion_sync_call, lambda obj, v: obj.unload_flow_cell(v["position"])),
            project=_gridion_project_unload_fc,
            preconditions="Target slot idle, lid open, and a flow cell installed.",
            returns={
                "position": {"description": "Target slot ID"},
                "unloaded_flow_cell_id": {"description": "ID of the removed flow cell"},
            },
        ),
        "load_library": immediate_action(
            "load_library",
            "Load a prepared sequencing library onto the SpotON port of an installed flow cell.",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "library_id": arg("string", "sequencing library identifier, e.g. lib-dna-1"),
                "volume_ul": arg("number", "library loading volume (defaults to 75 uL)", unit="µL",
                                 minimum=35.0, maximum=100.0, required=False),
            },
            allow_running=True,
            require=partial(_gridion_require_slot, need_flow_cell=True),
            apply=partial(
                _gridion_sync_call,
                lambda obj, v: obj.load_library(
                    v["position"], v["library_id"], float(v.get("volume_ul", 75.0))
                ),
            ),
            project=_gridion_project_load_lib,
            preconditions="Device recovered, target slot idle, and a flow cell installed.",
            returns={
                "position": {"description": "Target slot ID"},
                "flow_cell_id": {"description": "Flow cell ID receiving the library"},
                "library_id": {"description": "Loaded sequencing library ID"},
                "library_loaded": {"description": "Whether a library is loaded"},
                "volume_ul": {"description": "Loaded library volume", "unit": "µL"},
            },
        ),
        "stop_sequencing": immediate_action(
            "stop_sequencing",
            "Stop an active sequencing run on the target slot with partial yield settlement.",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg(),
            allow_running=True,
            apply=_gridion_stop_seq_apply,
            project=project_updates(
                {},
                runtime_fields=("active_slots", "slots"),
                check_template="Verify slot stop settlement on {device}.",
            ),
            preconditions="An active start_sequencing job is running on the target slot.",
            returns={
                "position": {"description": "Target slot ID"},
                "flow_cell_id": {"description": "Flow cell ID"},
                "kit": {"description": "Sequencing kit"},
                "reads_total": {"description": "Total reads acquired before stop"},
                "reads_passed": {"description": "Quality-filtered passed reads"},
                "pass_bases_mb": {"description": "Passed base yield", "unit": "Mb"},
                "mean_qscore": {"description": "Mean Phred quality score"},
                "n50_bp": {"description": "Read length N50", "unit": "bp"},
                "pore_occupancy_pct": {"description": "Active pore occupancy", "unit": "%"},
                "elapsed_h": {"description": "Elapsed sequencing duration", "unit": "h"},
                "duration_s": {"description": "Elapsed sequencing duration", "unit": "s"},
                "status": {"description": "Final stopped job status (cancelled)"},
            },
        ),
        "check_flow_cell": StationAction(
            name="check_flow_cell",
            description="Run MinKNOW hardware and multiplex active-pore platform QC on a closed slot.",
            synchronous=False,
            external=True,
            needs_plate=False,
            measurement=True,
            charges_reads=False,
            cancel="cancel",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "duration_s": arg("number", "platform QC scan duration (defaults to 60 s)", unit="s",
                                  minimum=10.0, maximum=300.0, required=False),
            },
            require=partial(_gridion_require_slot, need_lid_open=False, need_flow_cell=True),
            start=partial(
                _gridion_start_call,
                lambda obj, v: obj.check_flow_cell(v["position"], duration_s=float(v.get("duration_s", 60.0))),
            ),
            result=partial(_gridion_job_result, _GRIDION_CHECK_FIELDS),
            project_end=project_end_runtime(
                ("slots",),
                "Verify pores_checked and active_pores_reported on {device} after check_flow_cell.",
            ),
            preconditions="Device recovered, target slot idle, lid closed, and flow cell installed. Cancellable.",
            returns={
                "position": {"description": "Target slot ID"},
                "flow_cell_id": {"description": "Checked flow cell ID"},
                "pores_checked": {"description": "Whether platform QC completed"},
                "active_pores": {"description": "Reported active pore count (null if cancelled early)"},
                "warranty_passed": {"description": "Whether active pores met the >= 800 warranty threshold"},
                "elapsed_s": {"description": "Elapsed QC duration", "unit": "s"},
            },
        ),
        "prime_flow_cell": StationAction(
            name="prime_flow_cell",
            description="Flush and prime the flow cell fluidics to eliminate air bubbles before loading.",
            synchronous=False,
            external=True,
            needs_plate=False,
            cancel="cancel",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "volume_ul": arg("number", "priming flush volume (defaults to 800 uL)", unit="µL",
                                 minimum=200.0, maximum=1000.0, required=False),
            },
            require=partial(_gridion_require_slot, need_flow_cell=True),
            start=partial(
                _gridion_start_call,
                lambda obj, v: obj.prime_flow_cell(v["position"], volume_ul=float(v.get("volume_ul", 800.0))),
            ),
            result=partial(_gridion_job_result, _GRIDION_PRIME_FIELDS),
            project_end=project_end_runtime(
                ("slots",),
                "Verify primed and primed_volume_ul on {device} after prime_flow_cell.",
            ),
            preconditions="Device recovered, target slot idle, and flow cell installed. Cancellable.",
            returns={
                "position": {"description": "Target slot ID"},
                "primed": {"description": "Whether cumulative priming volume reached >= 800 uL"},
                "primed_volume_ul": {"description": "Cumulative priming flush volume", "unit": "µL"},
                "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
            },
        ),
        "start_sequencing": StationAction(
            name="start_sequencing",
            description="Start real-time nanopore sequencing on the target closed slot.",
            synchronous=False,
            external=True,
            needs_plate=False,
            measurement=True,
            charges_reads=False,
            cancel="cancel",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "kit": arg("string", "sequencing library kit (defaults to SQK-LSK114)",
                           enum=list(_GRIDION_KITS), required=False),
                "run_duration_h": arg("number", "target sequencing duration (defaults to 4.0 h)", unit="h",
                                      minimum=0.5, maximum=72.0, required=False),
                "min_qscore": arg("number", "minimum Phred Q-score pass filter (defaults to 9.0)",
                                  minimum=7.0, maximum=15.0, required=False),
                "bias_voltage_mv": arg("number", "transmembrane bias voltage (defaults to -180 mV)", unit="mV",
                                       minimum=-250.0, maximum=-160.0, required=False),
            },
            require=partial(_gridion_require_slot, need_lid_open=False, need_flow_cell=True, need_library=True),
            start=partial(
                _gridion_start_call,
                lambda obj, v: obj.start_sequencing(
                    v["position"],
                    kit=str(v.get("kit", "SQK-LSK114")),
                    run_duration_h=float(v.get("run_duration_h", 4.0)),
                    min_qscore=float(v.get("min_qscore", 9.0)),
                    bias_voltage_mv=float(v.get("bias_voltage_mv", -180.0)),
                ),
            ),
            result=partial(_gridion_job_result, _GRIDION_SEQ_FIELDS),
            project_end=project_end_runtime(
                ("active_slots", "slots"),
                "Verify sequencing completion on {device} after start_sequencing.",
            ),
            preconditions=(
                "Device recovered, target slot idle, lid closed, flow cell and library loaded; "
                "run check_flow_cell and prime_flow_cell before sequencing to avoid pore loss."
            ),
            returns={
                "position": {"description": "Target slot ID"},
                "flow_cell_id": {"description": "Flow cell ID"},
                "kit": {"description": "Sequencing kit"},
                "reads_total": {"description": "Total reads acquired"},
                "reads_passed": {"description": "Quality-filtered passed reads"},
                "pass_bases_mb": {"description": "Passed base yield", "unit": "Mb"},
                "mean_qscore": {"description": "Mean Phred quality score"},
                "n50_bp": {"description": "Read length N50", "unit": "bp"},
                "pore_occupancy_pct": {"description": "Active pore occupancy", "unit": "%"},
                "elapsed_h": {"description": "Elapsed sequencing duration", "unit": "h"},
                "duration_s": {"description": "Elapsed sequencing duration", "unit": "s"},
            },
        ),
        "wash_flow_cell": StationAction(
            name="wash_flow_cell",
            description="Perform a DNase flow cell wash to clear the previous library for reuse.",
            synchronous=False,
            external=True,
            needs_plate=False,
            cancel="cancel",
            arguments=lambda _d, _p, _pl: _gridion_pos_arg() | {
                "duration_s": arg("number", "DNase wash duration (defaults to 600 s)", unit="s",
                                  minimum=60.0, maximum=1800.0, required=False),
            },
            require=partial(_gridion_require_slot, need_flow_cell=True),
            start=partial(
                _gridion_start_call,
                lambda obj, v: obj.wash_flow_cell(v["position"], duration_s=float(v.get("duration_s", 600.0))),
            ),
            result=partial(_gridion_job_result, _GRIDION_WASH_FIELDS),
            project_end=project_end_runtime(
                ("slots",),
                "Verify washed and library_loaded on {device} after wash_flow_cell.",
            ),
            preconditions="Device recovered, target slot idle, and flow cell installed. Cancellable.",
            returns={
                "position": {"description": "Target slot ID"},
                "washed": {"description": "Whether DNase wash completed"},
                "elapsed_s": {"description": "Elapsed wash duration", "unit": "s"},
            },
        ),
    }
    station = Station(
        base.asset,
        actions=actions,
        explicit_only=False,
        layout_opt_in=True,
        settings=(),
        recoverable=True,
        catalog_entry=_gridion_catalog_entry,
        prepare=_gridion_prepare,
        setup=_gridion_setup,
        public_state=_gridion_public_state,
        evaluator_state=_gridion_evaluator_state,
        advance=_gridion_advance,
        job_record=_gridion_job_record,
        job_end=_gridion_job_end,
        stop=_gridion_stop,
        recover=_gridion_recover,
        faults=deepcopy(_GRIDION_OFFICIAL_FAULTS),
    )
    stations.register(station, mode=MODE)
    return station


# ---------------------------------------------------------------- package registration

def register_stage3b1():
    """Register all six Wave 3B-1 official_ops stations in OPT_IN_MODES."""
    return (
        _register_qpcr_official(),
        _register_uv_official(),
        _register_libertyblue_official(),
        _register_oligosynt_official(),
        _register_ignite_official(),
        _register_gridion_official(),
    )


STAGE3B1_STATIONS = register_stage3b1()
