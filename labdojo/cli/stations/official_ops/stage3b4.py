"""Stage 3B Wave 4 official_ops CLI station adapters (OPT_IN_MODES, 56 -> 61).

Registers explicit ``cli_mode = "official_ops"`` stations for the five Wave 3B-4
cell, flow, and bead instruments:
  1. cell_imager (Molecular Devices ImageXpress Pico cell imager)
  2. bd_facsariaiii (BD FACSAria III flow cytometer)
  3. cedex_hires (Roche Cedex HiRes cell counter, coexisting with poisson_v1)
  4. kingfisher_flex (Thermo Scientific KingFisher Flex magnetic bead processor)
  5. nephelostar_plus (BMG LABTECH NEPHELOstar Plus nephelometer)

Default ``cli_mode = None`` stations and ``cedex_hires`` ``poisson_v1`` remain
100% untouched. Zero simulator modules are imported at module top level so
cold-import isolation locks remain intact.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import batch_cell_bead, cell_imager
from ..batch_common import external_job
from ..common import StationAction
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

_CELL_IMAGER_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The cell imager sample tray is open.",
        "call close_tray before autofocus_plate, calibrate_illumination, or capture",
    ),
    "DeviceInStandby": fault_spec(
        "The cell imager is in standby.",
        "call calibrate_illumination or autofocus_plate to wake before capture",
    ),
    "PlateMissing": fault_spec(
        "No microplate is seated on the cell imager stage.",
        "move a microplate into the imager tray before autofocus_plate or capture",
    ),
    "CaptureFailed": fault_spec(
        "The cell imager capture encountered a fault.",
        "recover the device and inspect read <device> before retrying",
    ),
}

_FLOW_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The BD FACSAria III fluidics system is in standby.",
        "call fluidics_startup to pressurize sheath fluidics and wake the instrument",
    ),
    "FluidicsNotReady": fault_spec(
        "Sheath fluidics are not pressurized and ready.",
        "complete fluidics_startup before running CS&T verification",
    ),
}

_CEDEX_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The Cedex HiRes cell counter is in standby.",
        "call prime_reagents to wake the instrument and prime trypan blue lines",
    ),
}

_KINGFISHER_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The KingFisher Flex front door is open.",
        "call close_door before verifying head, preheating, or starting a run",
    ),
    "DeviceInStandby": fault_spec(
        "The KingFisher Flex is in standby.",
        "call verify_head_and_comb or preheat_elution_block before start_run",
    ),
    "TipCombMissing": fault_spec(
        "No 96 deep-well tip comb is installed on the KingFisher Flex head.",
        "install the tip comb and run verify_head_and_comb before start_run",
    ),
}

_NEPHEL_OFFICIAL_FAULTS = {
    "PlateCarrierOpen": fault_spec(
        "The NEPHELOstar Plus plate carrier is open.",
        "call close_plate_carrier before laser warmup, auto_gain_check, or measurement",
    ),
    "DeviceInStandby": fault_spec(
        "The NEPHELOstar Plus 635 nm laser is in standby.",
        "call warmup_laser before auto_gain_check or start_measurement",
    ),
    "LaserNotReady": fault_spec(
        "The 635 nm forward-scatter laser has not completed warmup.",
        "complete warmup_laser before running auto_gain_check",
    ),
}


# ---------------------------------------------------------------- shared helpers

_CI_STATE_FIELDS = (
    "tray_open",
    "autofocused",
    "focal_offset_um",
    "illumination_calibrated",
    "standby",
)
_FLOW_LEGACY_STATE_FIELDS = ("fluidics_ready", "cst_passed", "flow_cell_clean", "standby")
_FLOW_STATE_FIELDS = (*_FLOW_LEGACY_STATE_FIELDS, "elapsed_s")
_CEDEX_STATE_FIELDS = ("reagents_primed", "chamber_clean", "optics_checked", "standby")
_KF_LEGACY_STATE_FIELDS = (
    "door_open",
    "head_verified",
    "tip_comb_installed",
    "heater_ready",
    "block_temperature_c",
    "standby",
)
_KF_STATE_FIELDS = (*_KF_LEGACY_STATE_FIELDS, "current_step")
_NEPH_STATE_FIELDS = (
    "plate_carrier_open",
    "laser_ready",
    "gain_checked",
    "recommended_gain",
    "recommended_laser_intensity",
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


def _cb_public_state(fields, preview_base, preview_ops, include_last_step, obj):
    if obj is None:
        return preview_state(preview_base, preview_ops)
    state = batch_cell_bead.read_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update(pick(view, fields))
    if include_last_step and "last_completed_step" not in state:
        state["last_completed_step"] = view.get("last_completed_step")
    return state


def _cb_immediate_apply(verb, fields, session, device, _values):
    from labdojo.simulator.device_commands import DefinedExecutionError

    obj = session.station_object(device)
    try:
        raw = obj.layer.call(obj.layer_device, verb, {})
    except DefinedExecutionError as error:
        _translate_official_error(error)
    return pick(raw, fields)


def _cb_start_wrap(start_fn, obj, device, values, settings):
    from labdojo.simulator.device_commands import DefinedExecutionError

    try:
        return start_fn(obj, device, values, settings)
    except DefinedExecutionError as error:
        _translate_official_error(error)


def _cb_prep_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and "elapsed_s" not in out and elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


# ---------------------------------------------------------------- 1. cell_imager

@dataclass
class _CellImagerOfficialStage:
    cell: object
    dev: object

    @property
    def tray_open(self) -> bool:
        return bool(self.dev.inspect().get("tray_open", False))


def _ci_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return _CellImagerOfficialStage(cell=session.workcell, dev=dev)


def _ci_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.dev.inspect()["time_s"]):
        obj.dev.advance_to(native_s)


def _ci_job_record(obj, _device, kernel_id):
    return obj.dev.job_result(kernel_id)


def _ci_job_end(obj, _device, kernel_id):
    return float(obj.dev.job_result(kernel_id)["expected_finish_s"])


def _ci_stop(obj, _device, _kernel_id):
    from labdojo.simulator import plate_devices as pd

    try:
        return obj.dev.cancel(now_s=float(obj.dev.inspect()["time_s"]))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _ci_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray_open": False},
            {
                "autofocused": False,
                "focal_offset_um": None,
                "illumination_calibrated": False,
                "standby": False,
            },
        )
    return pick(obj.dev.inspect(), _CI_STATE_FIELDS)


def _ci_open_tray(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    stage = session.station_object(device)
    try:
        raw = stage.dev.open_tray(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("tray_open",))


def _ci_close_tray(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    stage = session.station_object(device)
    try:
        raw = stage.dev.close_tray(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("tray_open",))


def _ci_standby(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    stage = session.station_object(device)
    try:
        raw = stage.dev.standby(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby",))


_ci_require_closed = require_door_closed(
    action_label="operate cell imager",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} tray is open",
    fix="call close_tray first",
    check="Verify that the sample tray of {device} is closed.",
)
_ci_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call calibrate_illumination or autofocus_plate first",
)


def _ci_require_plate(view, _values, checks):
    plate_id = view["state"].get("plate_id")
    if plate_id is None:
        reject_official(
            "PlateMissing",
            f"{view['device']} has no plate loaded",
            "move a plate to the imager tray before autofocus_plate or capture",
        )
    elif plate_id == "runtime_check":
        checks.append(f"Verify a microplate is seated on {view['device']} before proceeding.")


def _ci_autofocus_args(_device, _parameters, _plate):
    return {
        "wells": arg(
            "wells",
            "optional distinct 96-well positions for focal sweep (omit for default center focus)",
            required=False,
        ),
        "duration_s": arg(
            "number",
            "autofocus sweep duration (default 30 s)",
            unit="s",
            minimum=10.0,
            maximum=120.0,
            required=False,
        ) | {"default": 30.0},
    }


def _ci_autofocus_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    wells = values.get("wells")
    dur = float(values.get("duration_s", 30.0))
    try:
        return obj.dev.autofocus_plate(
            wells=tuple(wells) if wells is not None else None,
            duration_s=dur,
            now_s=float(obj.dev.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _ci_illum_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    dur = float(values.get("duration_s", 45.0))
    try:
        return obj.dev.calibrate_illumination(
            duration_s=dur,
            now_s=float(obj.dev.inspect()["time_s"]),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _ci_capture_start(device_obj, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return device_obj.start_capture(tuple(values["wells"]))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _ci_prep_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and "elapsed_s" not in out and elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


def _register_cell_imager_official():
    base = stations.STATIONS["cell_imager"]
    actions = dict(base.actions)
    actions["open_tray"] = replace(
        actions["open_tray"],
        apply=_ci_open_tray,
        project=_chain_projects(
            actions["open_tray"].project,
            project_updates({"autofocused": False, "focal_offset_um": None}),
        ),
    )
    actions["close_tray"] = replace(
        actions["close_tray"],
        apply=_ci_close_tray,
    )
    actions["capture"] = replace(
        actions["capture"],
        require=chain_requires(_ci_require_closed, _ci_require_awake, _ci_require_plate),
        start=_ci_capture_start,
        preconditions=(
            f"{actions['capture'].preconditions} Instrument awake with tray closed; "
            "complete calibrate_illumination and autofocus_plate after loading a plate for unbiased cell counts."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the cell imager into standby (clears autofocus and flatfield illumination calibration).",
        apply=_ci_standby,
        project=project_updates({
            "standby": True,
            "autofocused": False,
            "focal_offset_um": None,
            "illumination_calibrated": False,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the cell imager is in standby"}},
    )
    actions["autofocus_plate"] = StationAction(
        name="autofocus_plate",
        description="Run laser/image autofocus sweep on the seated microplate to eliminate defocus undercount.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_ci_autofocus_args,
        require=chain_requires(_ci_require_closed, _ci_require_plate),
        start=_ci_autofocus_start,
        result=partial(_ci_prep_result, ("autofocused", "focal_offset_um", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("autofocused", "focal_offset_um"),
            "Verify autofocused on {device} after autofocus_plate.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, tray closed, and microplate seated. Cancellable.",
        returns={
            "autofocused": {"description": "Whether autofocus sweep completed above threshold"},
            "focal_offset_um": {"description": "Residual public focal offset in micrometres (0.0 when focused, else null)"},
            "standby": {"description": "Whether the cell imager remains in standby"},
            "elapsed_s": {"description": "Elapsed autofocus duration", "unit": "s"},
        },
    )
    actions["calibrate_illumination"] = StationAction(
        name="calibrate_illumination",
        description="Run transmitted/fluorescence flatfield illumination calibration to remove background coverage bias.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_dur_args, 45.0, 10.0, 180.0, "illumination calibration"),
        require=_ci_require_closed,
        start=_ci_illum_start,
        result=partial(_ci_prep_result, ("illumination_calibrated", "flatfield_ok", "elapsed_s")),
        project_end=project_end_runtime(
            ("illumination_calibrated",),
            "Verify illumination_calibrated on {device} after calibrate_illumination.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray closed. Cancellable.",
        returns={
            "illumination_calibrated": {"description": "Whether illumination flatfield calibration completed"},
            "flatfield_ok": {"description": "Whether flatfield uniformity check passed"},
            "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
        },
    )
    station = replace(
        base,
        setup=_ci_setup,
        advance=_ci_advance,
        job_record=_ci_job_record,
        job_end=_ci_job_end,
        stop=_ci_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_ci_public_state,
        faults=_CELL_IMAGER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 2. bd_facsariaiii

_flow_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call fluidics_startup first",
)
_flow_require_fluidics = require_flag(
    "fluidics_ready",
    False,
    error_id="FluidicsNotReady",
    message="{device} fluidics are not ready",
    fix="complete fluidics_startup before run_cst",
    check="Verify fluidics_ready on {device} before run_cst.",
)


def _flow_official_setup(base_setup, session, device):
    obj = base_setup(session, device)
    task = getattr(session, "task", None)
    ver = getattr(session, "task_version", 1)
    legacy_v1 = task == "official_ops_facsaria_panel_v1" and ver == 1
    legacy_precheck = task == "official_ops_facsaria_panel_v1" and ver <= 2
    obj.legacy_facsaria_v1 = legacy_v1
    st = obj.layer.cell.stations[obj.layer_device]
    st.legacy_facsaria_v1 = legacy_v1
    st.defer_sample_prechecks = not legacy_precheck
    return obj


def _flow_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}},
            {
                "fluidics_ready": False,
                "cst_passed": False,
                "flow_cell_clean": False,
                "standby": False,
                "elapsed_s": None,
            },
        )
    fields = _FLOW_LEGACY_STATE_FIELDS if getattr(obj, "legacy_facsaria_v1", False) else _FLOW_STATE_FIELDS
    return _cb_public_state(fields, {"tray": {}}, {}, False, obj)


def _register_flow_official():
    base = stations.OPT_IN_STATIONS["bd_facsariaiii"]
    base = replace(base, setup=partial(_flow_official_setup, base.setup))
    actions = dict(base.actions)
    rec = actions["record_data"]
    actions["record_data"] = replace(
        rec,
        cancel="cancel",
        require=chain_requires(_flow_require_awake, rec.require),
        start=partial(_cb_start_wrap, rec.start),
        project_end=project_end_runtime(
            ("flow_cell_clean",),
            "Verify flow_cell_clean on {device} after record_data (requires clean_flow_cell before next sample).",
            updates={"flow_cell_clean": False},
        ),
        preconditions=(
            f"{rec.preconditions} Instrument awake; complete fluidics_startup, run_cst, and clean_flow_cell "
            "for low-abort, low-carryover acquisition. Cancellable."
        ),
    )
    for verb, desc in (
        ("fluidics_shutdown", "Depressurize BD FACSAria III sheath fluidics and enter standby."),
        ("standby", "Alias of fluidics_shutdown: depressurize fluidics and enter standby."),
    ):
        actions[verb] = immediate_action(
            verb,
            desc,
            apply=partial(_cb_immediate_apply, verb, ("standby", "fluidics_ready")),
            project=project_updates({"standby": True, "fluidics_ready": False, "cst_passed": False}),
            preconditions="Device idle and recovered.",
            returns={
                "standby": {"description": "Whether the BD FACSAria III is in standby"},
                "fluidics_ready": {"description": "Whether sheath fluidics remain pressurized"},
            },
        )
    fs = external_job(
        "fluidics_startup",
        "Pressurize sheath fluidics and clear air bubbles to wake from standby and stabilize laminar flow.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 180.0, 30.0, 600.0, "fluidics startup"),
        result=partial(_cb_prep_result, ("fluidics_ready", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("fluidics_ready",),
            "Verify fluidics_ready on {device} after fluidics_startup.",
            updates={"standby": False},
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "fluidics_ready": {"description": "Whether sheath fluidics reached laminar readiness"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed fluidics startup duration", "unit": "s"},
        },
    )
    actions["fluidics_startup"] = replace(fs, start=partial(_cb_start_wrap, fs.start))

    cst = external_job(
        "run_cst",
        "Run BD CS&T bead QC to calibrate PMT gain drift, laser alignment, and fluorescence spillover.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 120.0, 20.0, 300.0, "CS&T verification"),
        require=chain_requires(_flow_require_awake, _flow_require_fluidics),
        result=partial(
            _cb_prep_result,
            ("cst_passed", "laser_aligned", "laser_check_status", "bead_cv_summary", "elapsed_s"),
        ),
        project_end=project_end_runtime(
            ("cst_passed",),
            "Verify cst_passed on {device} after run_cst.",
        ),
        preconditions="Device idle, recovered, awake, and fluidics_ready=True. Cancellable.",
        returns={
            "cst_passed": {"description": "Whether CS&T verification passed"},
            "laser_aligned": {"description": "Whether optical laser alignment passed"},
            "laser_check_status": {"description": "Operator-visible laser check summary status (passed or incomplete)"},
            "bead_cv_summary": {"description": "Operator-visible CS&T bright-bead CV summary (%)"},
            "elapsed_s": {"description": "Elapsed CS&T duration", "unit": "s"},
        },
    )
    actions["run_cst"] = replace(cst, start=partial(_cb_start_wrap, cst.start))

    cln = external_job(
        "clean_flow_cell",
        "Flush the sample line and flow cell to purge residual positive-cell carryover.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 90.0, 15.0, 300.0, "flow cell cleaning"),
        require=_flow_require_awake,
        result=partial(_cb_prep_result, ("flow_cell_clean", "elapsed_s")),
        project_end=project_end_runtime(
            ("flow_cell_clean",),
            "Verify flow_cell_clean on {device} after clean_flow_cell.",
        ),
        preconditions="Device idle, recovered, and awake. Cancellable.",
        returns={
            "flow_cell_clean": {"description": "Whether carryover wash completed"},
            "elapsed_s": {"description": "Elapsed wash duration", "unit": "s"},
        },
    )
    actions["clean_flow_cell"] = replace(cln, start=partial(_cb_start_wrap, cln.start))

    return register_official_station(
        base,
        public_state=_flow_public_state,
        faults=_FLOW_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 3. cedex_hires

_cedex_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_reagents first",
)


def _cedex_official_setup(base_setup, session, device):
    obj = base_setup(session, device)
    legacy_precheck = (
        getattr(session, "task", None) == "official_ops_cedex_hires_viability_v1"
        and getattr(session, "task_version", 1) <= 1
    )
    obj.layer.cell.stations[obj.layer_device].defer_sample_prechecks = not legacy_precheck
    return obj


def _register_cedex_official():
    base = stations.OPT_IN_STATIONS["cedex_hires"]
    actions = dict(base.actions)
    run = actions["start_multi_run"]
    actions["start_multi_run"] = replace(
        run,
        cancel="cancel",
        require=chain_requires(_cedex_require_awake, run.require),
        start=partial(_cb_start_wrap, run.start),
        project_end=project_end_runtime(
            ("chamber_clean",),
            "Verify chamber_clean on {device} after start_multi_run.",
            updates={"chamber_clean": False},
        ),
        preconditions=(
            f"{run.preconditions} Instrument awake; complete prime_reagents, clean_flow_chamber, and "
            "check_optics_focus for accurate viability staining and cell sizing. Cancellable."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Enter pump and lamp standby on the Cedex HiRes (resets reagents_primed and optics_checked).",
        apply=partial(_cb_immediate_apply, "standby", ("standby",)),
        project=project_updates({"standby": True, "reagents_primed": False, "optics_checked": False}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Cedex HiRes is in standby"}},
    )
    pr = external_job(
        "prime_reagents",
        "Wake standby and prime trypan blue and wash reagent lines to prevent dead-cell understaining.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 120.0, 20.0, 300.0, "reagent priming"),
        result=partial(_cb_prep_result, ("reagents_primed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("reagents_primed",),
            "Verify reagents_primed on {device} after prime_reagents.",
            updates={"standby": False},
        ),
        preconditions="Device idle and recovered. Cancellable.",
        returns={
            "reagents_primed": {"description": "Whether trypan blue and wash lines reached priming threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["prime_reagents"] = replace(pr, start=partial(_cb_start_wrap, pr.start))

    cc = external_job(
        "clean_flow_chamber",
        "Deep-wash the Cedex HiRes imaging flow chamber and flush counter_residual to waste.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 90.0, 15.0, 300.0, "flow chamber cleaning"),
        require=_cedex_require_awake,
        result=partial(_cb_prep_result, ("chamber_clean", "elapsed_s")),
        project_end=project_end_runtime(
            ("chamber_clean",),
            "Verify chamber_clean on {device} after clean_flow_chamber.",
        ),
        preconditions="Device idle, recovered, and awake. Cancellable.",
        returns={
            "chamber_clean": {"description": "Whether imaging chamber cleaning completed"},
            "elapsed_s": {"description": "Elapsed cleaning duration", "unit": "s"},
        },
    )
    actions["clean_flow_chamber"] = replace(cc, start=partial(_cb_start_wrap, cc.start))

    co = external_job(
        "check_optics_focus",
        "Verify microscope objective focus and shading uniformity to clear diameter broadening.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 45.0, 10.0, 120.0, "optics focus check"),
        require=_cedex_require_awake,
        result=partial(_cb_prep_result, ("optics_checked", "focus_ok", "elapsed_s")),
        project_end=project_end_runtime(
            ("optics_checked",),
            "Verify optics_checked on {device} after check_optics_focus.",
        ),
        preconditions="Device idle, recovered, and awake. Cancellable.",
        returns={
            "optics_checked": {"description": "Whether objective focus check completed"},
            "focus_ok": {"description": "Whether microscope focus and shading passed"},
            "elapsed_s": {"description": "Elapsed focus check duration", "unit": "s"},
        },
    )
    actions["check_optics_focus"] = replace(co, start=partial(_cb_start_wrap, co.start))

    station = replace(base, setup=partial(_cedex_official_setup, base.setup))
    return register_official_station(
        station,
        public_state=partial(
            _cb_public_state,
            _CEDEX_STATE_FIELDS,
            {"tray": {}},
            {"reagents_primed": False, "chamber_clean": False, "optics_checked": False, "standby": False},
            False,
        ),
        faults=_CEDEX_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 4. kingfisher_flex

_kf_require_closed = require_door_closed(
    action_label="operate KingFisher Flex",
    field="door_open",
    error_id="DoorOpen",
    message="{device} front door is open",
    fix="call close_door first",
    check="Verify that the front door of {device} is closed.",
)
_kf_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call verify_head_and_comb or preheat_elution_block first",
)
_kf_require_comb = require_flag(
    "tip_comb_installed",
    False,
    error_id="TipCombMissing",
    message="{device} tip comb is missing",
    fix="install the tip comb and run verify_head_and_comb before start_run",
    check="Verify tip_comb_installed on {device} before start_run.",
)


def _kf_preheat_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "elution heater block target temperature (default 65 C)",
            unit="C",
            minimum=25.0,
            maximum=115.0,
            required=False,
        ) | {"default": 65.0},
        "duration_s": arg(
            "number",
            "elution block preheat duration (default 90 s)",
            unit="s",
            minimum=15.0,
            maximum=300.0,
            required=False,
        ) | {"default": 90.0},
    }


def _kf_official_setup(base_setup, session, device):
    obj = base_setup(session, device)
    task = getattr(session, "task", None)
    ver = getattr(session, "task_version", 1)
    obj.legacy_kingfisher_v1 = (
        (task == "official_ops_kingfisher_bead_purify_v1" and ver == 1)
        or (task == "official_ops_workcell_dna_qc_pipeline_v1" and ver <= 2)
    )
    return obj


def _kf_public_state(obj):
    if obj is None:
        return preview_state(
            {"tray": {}, "last_completed_step": None},
            {
                "door_open": False,
                "head_verified": False,
                "tip_comb_installed": True,
                "heater_ready": False,
                "block_temperature_c": 22.0,
                "standby": False,
                "current_step": None,
            },
        )
    fields = _KF_LEGACY_STATE_FIELDS if getattr(obj, "legacy_kingfisher_v1", False) else _KF_STATE_FIELDS
    return _cb_public_state(fields, {"tray": {}, "last_completed_step": None}, {}, True, obj)


def _register_kingfisher_official():
    base = stations.OPT_IN_STATIONS["kingfisher_flex"]
    base = replace(base, setup=partial(_kf_official_setup, base.setup))
    actions = dict(base.actions)
    run = actions["start_run"]
    actions["start_run"] = replace(
        run,
        cancel="cancel",
        require=chain_requires(_kf_require_closed, _kf_require_awake, _kf_require_comb, run.require),
        start=partial(_cb_start_wrap, run.start),
        preconditions=(
            f"{run.preconditions} Front door closed, awake, and tip comb installed; complete "
            "verify_head_and_comb and preheat_elution_block for full bead recovery and elution temperature. Cancellable."
        ),
    )
    actions["open_door"] = immediate_action(
        "open_door",
        "Open the KingFisher Flex front door (clears head_verified and heater_ready).",
        allow_faulted=True,
        apply=partial(_cb_immediate_apply, "open_door", ("door_open",)),
        project=project_updates({"door_open": True, "head_verified": False, "heater_ready": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"door_open": {"description": "Whether the front door is open"}},
    )
    actions["close_door"] = immediate_action(
        "close_door",
        "Close the KingFisher Flex front door before head verification, preheating, or bead runs.",
        allow_faulted=True,
        apply=partial(_cb_immediate_apply, "close_door", ("door_open",)),
        project=project_updates({"door_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"door_open": {"description": "Whether the front door is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Turn off the KingFisher Flex elution heater block and enter standby.",
        apply=partial(_cb_immediate_apply, "standby", ("standby",)),
        project=project_updates({
            "standby": True,
            "heater_ready": False,
            "head_verified": False,
            "block_temperature_c": 22.0,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the KingFisher Flex is in standby"}},
    )
    vh = external_job(
        "verify_head_and_comb",
        "Verify 96 deep-well magnetic head alignment and tip comb seating.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 30.0, 10.0, 120.0, "magnetic head and comb verification"),
        require=_kf_require_closed,
        result=partial(_cb_prep_result, ("head_verified", "head_type", "tip_comb_installed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("head_verified",),
            "Verify head_verified on {device} after verify_head_and_comb.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and front door closed. Cancellable.",
        returns={
            "head_verified": {"description": "Whether 96 deep-well magnetic head verification passed"},
            "head_type": {"description": "Installed magnetic head type"},
            "tip_comb_installed": {"description": "Whether the tip comb is seated"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["verify_head_and_comb"] = replace(vh, start=partial(_cb_start_wrap, vh.start))

    ph = external_job(
        "preheat_elution_block",
        "Preheat the KingFisher Flex elution heating block to the target temperature.",
        measurement=False,
        cancellable=True,
        arguments=_kf_preheat_args,
        require=_kf_require_closed,
        result=partial(_cb_prep_result, ("heater_ready", "block_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("heater_ready", "block_temperature_c"),
            "Verify heater_ready and block_temperature_c on {device} after preheat_elution_block.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and front door closed. Cancellable.",
        returns={
            "heater_ready": {"description": "Whether the elution heating block reached setpoint"},
            "block_temperature_c": {"description": "Settled heating block temperature", "unit": "C"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed preheat duration", "unit": "s"},
        },
    )
    actions["preheat_elution_block"] = replace(ph, start=partial(_cb_start_wrap, ph.start))

    return register_official_station(
        base,
        public_state=_kf_public_state,
        faults=_KINGFISHER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 5. nephelostar_plus

_neph_require_closed = require_door_closed(
    action_label="operate NEPHELOstar Plus",
    field="plate_carrier_open",
    error_id="PlateCarrierOpen",
    message="{device} plate carrier is open",
    fix="call close_plate_carrier first",
    check="Verify that the plate carrier of {device} is closed.",
)
_neph_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call warmup_laser first",
)
_neph_require_laser = require_flag(
    "laser_ready",
    False,
    error_id="LaserNotReady",
    message="{device} 635 nm laser is not warmed up",
    fix="complete warmup_laser before auto_gain_check",
    check="Verify laser_ready on {device} before auto_gain_check.",
)


def _neph_require_plate(view, _values, checks):
    if "plate" not in view["state"].get("tray", {}):
        reject_official(
            "CarrierMissing",
            f"{view['device']} has no microplate loaded",
            "load a microplate at position plate before auto_gain_check",
        )


def _neph_gain_args(_device, _parameters, _plate):
    return {
        "reference_well": arg(
            "string",
            "optional reference well ID for background scatter prescan",
            required=False,
        ),
        "duration_s": arg(
            "number",
            "auto gain prescan duration (default 45 s)",
            unit="s",
            minimum=10.0,
            maximum=180.0,
            required=False,
        ) | {"default": 45.0},
    }


def _neph_official_setup(base_setup, session, device):
    obj = base_setup(session, device)
    legacy_precheck = (
        getattr(session, "task", None) == "official_ops_nephelostar_solubility_v1"
        and getattr(session, "task_version", 1) <= 1
    )
    obj.layer.cell.stations[obj.layer_device].defer_sample_prechecks = not legacy_precheck
    return obj


def _register_nephelostar_official():
    base = stations.OPT_IN_STATIONS["nephelostar_plus"]
    actions = dict(base.actions)
    meas = actions["start_measurement"]
    actions["start_measurement"] = replace(
        meas,
        cancel="cancel",
        require=chain_requires(_neph_require_closed, _neph_require_awake, meas.require),
        start=partial(_cb_start_wrap, meas.start),
        preconditions=(
            f"{meas.preconditions} Plate carrier closed and 635 nm laser awake; complete warmup_laser "
            "and auto_gain_check for drift-free onset detection. Cancellable."
        ),
    )
    unload = actions["unload_labware"]
    actions["unload_labware"] = replace(
        unload,
        project=_chain_projects(
            unload.project,
            project_updates({
                "gain_checked": False,
                "recommended_gain": None,
                "recommended_laser_intensity": None,
            }),
        ),
    )
    actions["open_plate_carrier"] = immediate_action(
        "open_plate_carrier",
        "Open the NEPHELOstar Plus plate carrier (clears gain_checked and recommendations).",
        allow_faulted=True,
        apply=partial(_cb_immediate_apply, "open_plate_carrier", ("plate_carrier_open",)),
        project=project_updates({
            "plate_carrier_open": True,
            "gain_checked": False,
            "recommended_gain": None,
            "recommended_laser_intensity": None,
        }),
        preconditions="Device idle (faulted allowed).",
        returns={"plate_carrier_open": {"description": "Whether the plate carrier is open"}},
    )
    actions["close_plate_carrier"] = immediate_action(
        "close_plate_carrier",
        "Close the NEPHELOstar Plus plate carrier before laser warmup or readings.",
        allow_faulted=True,
        apply=partial(_cb_immediate_apply, "close_plate_carrier", ("plate_carrier_open",)),
        project=project_updates({"plate_carrier_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"plate_carrier_open": {"description": "Whether the plate carrier is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Power down the 635 nm laser and enter standby on the NEPHELOstar Plus.",
        apply=partial(_cb_immediate_apply, "standby", ("standby",)),
        project=project_updates({
            "standby": True,
            "laser_ready": False,
            "gain_checked": False,
            "recommended_gain": None,
            "recommended_laser_intensity": None,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the NEPHELOstar Plus is in standby"}},
    )
    wl = external_job(
        "warmup_laser",
        "Wake standby and stabilize 635 nm forward-scatter laser output.",
        measurement=False,
        cancellable=True,
        arguments=partial(_dur_args, 90.0, 15.0, 300.0, "635 nm laser warmup"),
        require=_neph_require_closed,
        result=partial(_cb_prep_result, ("laser_ready", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("laser_ready",),
            "Verify laser_ready on {device} after warmup_laser.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and plate carrier closed. Cancellable.",
        returns={
            "laser_ready": {"description": "Whether the 635 nm laser stabilized"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed warmup duration", "unit": "s"},
        },
    )
    actions["warmup_laser"] = replace(wl, start=partial(_cb_start_wrap, wl.start))

    ag = external_job(
        "auto_gain_check",
        "Prescan scatter background on the loaded plate to report safe detector gain and laser intensity.",
        measurement=False,
        cancellable=True,
        arguments=_neph_gain_args,
        require=chain_requires(_neph_require_closed, _neph_require_awake, _neph_require_laser, _neph_require_plate),
        result=partial(
            _cb_prep_result,
            ("gain_checked", "recommended_gain", "recommended_laser_intensity", "elapsed_s"),
        ),
        project_end=project_end_runtime(
            ("gain_checked", "recommended_gain", "recommended_laser_intensity"),
            "Verify gain_checked and recommendations on {device} after auto_gain_check.",
        ),
        preconditions="Device idle, recovered, carrier closed, laser_ready=True, and plate loaded. Cancellable.",
        returns={
            "gain_checked": {"description": "Whether auto gain prescan completed"},
            "recommended_gain": {"description": "Recommended detector gain disclosed after completion, or null"},
            "recommended_laser_intensity": {
                "description": "Recommended laser intensity percentage disclosed after completion, or null"
            },
            "elapsed_s": {"description": "Elapsed prescan duration", "unit": "s"},
        },
    )
    actions["auto_gain_check"] = replace(ag, start=partial(_cb_start_wrap, ag.start))

    station = replace(base, setup=partial(_neph_official_setup, base.setup))
    return register_official_station(
        station,
        public_state=partial(
            _cb_public_state,
            _NEPH_STATE_FIELDS,
            {"tray": {}},
            {
                "plate_carrier_open": False,
                "laser_ready": False,
                "gain_checked": False,
                "recommended_gain": None,
                "recommended_laser_intensity": None,
                "standby": False,
            },
            False,
        ),
        faults=_NEPHEL_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- registration

STAGE3B4_STATIONS = ()


def register_stage3b4():
    """Register all five Stage 3B Wave 4 official_ops stations in OPT_IN_MODES."""
    global STAGE3B4_STATIONS
    STAGE3B4_STATIONS = (
        _register_cell_imager_official(),
        _register_flow_official(),
        _register_cedex_official(),
        _register_kingfisher_official(),
        _register_nephelostar_official(),
    )
    return STAGE3B4_STATIONS


register_stage3b4()
