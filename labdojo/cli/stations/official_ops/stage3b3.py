"""Stage 3B Wave 3 official_ops CLI station adapters (OPT_IN_MODES, 52 -> 56).

Registers explicit ``cli_mode = "official_ops"`` stations for the four Wave 3B-3
DNA synthesis and QC/sequencing instruments (backed by
``labdojo/simulator/dna_qc_official_ops.py``):
  1. mermade_192e (LGC Biosearch MerMade 192E Control Software)
  2. agilent_5400 (Agilent ProSize / Fragment Analyzer 5400 Control Software)
  3. qubit_flex (Thermo Scientific Qubit Flex Fluorometer OS)
  4. seqstudio (Applied Biosystems SeqStudio Instrument Software)

Default ``cli_mode = None`` stations and legacy DNA chain tests remain 100% untouched.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from functools import partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import fragment_analyzer, mermade, qubit_flex, seqstudio
from ..batch_common import PHYSCHEM, Batch, _setup as _batch_setup, external_job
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
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables

_MERMADE_OFFICIAL_FAULTS = {
    "HeadDoorOpen": fault_spec(
        "The MerMade 192E injection head access door is open.",
        "call close_head_door before priming, flushing, checking vacuum, or synthesizing",
    ),
    "DeviceInStandby": fault_spec(
        "The MerMade 192E is in standby.",
        "call prime_reagent_lines or flush_manifolds before vacuum_check or synthesis",
    ),
    "InsufficientReagent": fault_spec(
        "A reagent or wash bottle holds insufficient liquid for the preparation step.",
        "refill the depleted bottle before priming or flushing",
    ),
}

_FA_OFFICIAL_FAULTS = {
    "DrawerOpen": fault_spec(
        "The Agilent 5400 sample drawer is open.",
        "call close_drawer before flushing capillaries, checking optics, conditioning, or running",
    ),
    "DeviceInStandby": fault_spec(
        "The Agilent 5400 capillaries are parked in standby.",
        "call flush_capillaries before check_optics, condition, or run",
    ),
}

_QUBIT_OFFICIAL_FAULTS = {
    "LidOpen": fault_spec(
        "The Qubit Flex sample lid is open.",
        "call close_lid before verifying optics, incubating strip, or reading",
    ),
    "DeviceInStandby": fault_spec(
        "The Qubit Flex fluorometer is in standby.",
        "call verify_optics before incubating strip or reading",
    ),
    "CarrierMissing": fault_spec(
        "No Qubit tube strip is seated in the fluorometer.",
        "open_lid and move a tube strip into strip_seat first",
    ),
}

_SEQ_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The SeqStudio sample door is open.",
        "call close_door before priming polymer, spatial calibration, preheating oven, or sequencing",
    ),
    "DeviceInStandby": fault_spec(
        "The SeqStudio instrument is in standby.",
        "call prime_polymer or preheat_oven before spatial_calibration or sequencing",
    ),
    "CartridgeMissing": fault_spec(
        "No valid unexpired SeqStudio v2 cartridge is installed.",
        "open_door and call install_cartridge first",
    ),
}


# ---------------------------------------------------------------- shared helpers

_MERMADE_OPS_FIELDS = (
    "lines_primed", "manifolds_flushed", "vacuum_checked", "plate_vacuum_ok", "standby",
)
_FA_OPS_FIELDS = (
    "capillaries_flushed", "optics_checked", "standby",
)
_FA_PROGRESS_FIELDS = ("run_stage", "progress_pct")
_QUBIT_OPS_FIELDS = (
    "optics_verified", "strip_incubated", "incubated_s", "standby",
)
_SEQ_OPS_FIELDS = (
    "polymer_primed", "spatially_calibrated", "oven_ready", "oven_temperature_c", "standby",
)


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


def _duration_args(default_s, low_s, high_s, label, _device, _parameters, _plate):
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


def _nested_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and "elapsed_s" not in out and elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


# ---------------------------------------------------------------- 1. mermade_192e

def _mermade_official_build(session, members):
    ds, syn = mermade.model(), mermade.syn()
    ordered = sorted(members)
    configs = {device: session.station_config(device) for device in ordered}
    faults = {}
    for device in ordered:
        raw = configs[device].get("faults") or {}
        if raw:
            faults[device] = {int(index): name for index, name in raw.items()}
    cell = syn.SynthesisCell(seed=configs[ordered[0]]["seed"], faults=faults)
    for device in ordered:
        ds.add_station(
            cell,
            device,
            official_ops=True,
            leaky_plate=configs[device].get("leaky_plate"),
        )
    layer = syn.SynthesisLayer(cell)
    for device in ordered:
        for item in configs[device].get("labware", ()):
            kwargs = {
                "volume_ul": float(item.get("volume_ul", 0.0)),
                "label": item.get("label", item["id"]),
                "container_id": item["id"],
            }
            if "solvent" in item:
                kwargs["solvent"] = dict(item["solvent"])
            if "seal" in item:
                kwargs["seal"] = item["seal"]
            if item["format"] == ds.PLATE_FORMAT:
                container_id = ds.new_column_plate(cell, label=kwargs["label"], container_id=item["id"])
            else:
                container_id = cell.new_container(item["format"], item.get("components"), **kwargs)
            for column, spec in (item.get("columns") or {}).items():
                ds.fill_column(
                    cell,
                    container_id,
                    column,
                    support_mg=float(spec.get("support_mg", 0.2)),
                    support_type=spec.get("support_type", "Standard"),
                )
            if item.get("device") is not None:
                PHYSCHEM.load(layer, item["device"], container_id, str(item["position"]))
    return layer


MERMADE_OFFICIAL_BATCH = Batch("dna_synthesis_official", PHYSCHEM, frozenset(("mermade_192e",)), _mermade_official_build)


def _mermade_official_setup(session, device):
    handle = _batch_setup(MERMADE_OFFICIAL_BATCH)(session, device)
    specs = mermade.settings_specs()
    session.settings[device].update(
        {name: deepcopy(spec["default"]) for name, spec in specs.items() if "default" in spec}
    )
    return handle


def _mermade_public_state(obj):
    if obj is None:
        return preview_state(
            {"head_door_open": False, "plate_positions": {}, "columns": {}},
            {
                "lines_primed": False,
                "manifolds_flushed": False,
                "vacuum_checked": False,
                "plate_vacuum_ok": None,
                "standby": False,
            },
        )
    state = mermade.public_state(obj)
    ops = mermade.station(obj).public_state().get("official_ops") or {}
    state.update(pick(ops, _MERMADE_OPS_FIELDS))
    return state


_mermade_require_closed = require_door_closed(
    action_label="operate MerMade 192E",
    field="head_door_open",
    error_id="HeadDoorOpen",
    message="{device} head door is open",
    fix="call close_head_door first",
    check="Verify that the head door of {device} is closed.",
)
_mermade_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_reagent_lines or flush_manifolds first",
)


def _mermade_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    station = mermade.station(session.station_object(device))
    try:
        raw = station.standby()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby", "lines_primed", "manifolds_flushed"))


def _mermade_vacuum_args(_device, _parameters, _plate):
    return {
        "plate": arg(
            "string",
            "optional target column plate position (left or right; defaults to all loaded plates)",
            enum=["left", "right"],
            required=False,
        ),
        "duration_s": arg(
            "number",
            "vacuum seal check duration (default 45 s)",
            unit="s",
            minimum=10.0,
            maximum=120.0,
            required=False,
        ) | {"default": 45.0},
    }


def _mermade_start_wrapped(base_start, obj, device, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(obj, device, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _mermade_official_ext_job(verb, description, *, arguments, require, result_fields, project_end, preconditions, returns):
    raw_job = external_job(
        verb,
        description,
        measurement=False,
        cancellable=True,
        arguments=arguments,
        require=require,
        result=partial(_nested_result, result_fields),
        project_end=project_end,
        preconditions=preconditions,
        returns=returns,
    )
    return replace(raw_job, start=partial(_mermade_start_wrapped, raw_job.start))


def _register_mermade_official():
    base = mermade.STATION
    actions = dict(base.actions)
    open_act = actions["open_head_door"]
    actions["open_head_door"] = replace(
        open_act,
        project=_chain_projects(
            open_act.project,
            project_updates({"vacuum_checked": False, "plate_vacuum_ok": None}),
        ),
    )
    load_act = actions["load_plate"]
    actions["load_plate"] = replace(
        load_act,
        project=_chain_projects(
            load_act.project,
            project_updates({"vacuum_checked": False, "plate_vacuum_ok": None}),
        ),
    )
    syn_act = actions["start_synthesis"]
    actions["start_synthesis"] = replace(
        syn_act,
        require=chain_requires(_mermade_require_closed, _mermade_require_awake, syn_act.require),
        start=partial(_mermade_start_wrapped, syn_act.start),
        preconditions=(
            f"{syn_act.preconditions}; instrument awake; complete prime_reagent_lines, "
            "flush_manifolds, and vacuum_check for full-length oligonucleotide synthesis."
        ),
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the MerMade 192E into standby (resets lines_primed and manifolds_flushed).",
        apply=_mermade_standby_apply,
        project=project_updates({"standby": True, "lines_primed": False, "manifolds_flushed": False}),
        preconditions="Device idle and recovered.",
        returns={
            "standby": {"description": "Whether the MerMade 192E is in standby"},
            "lines_primed": {"description": "Whether reagent lines remain primed"},
            "manifolds_flushed": {"description": "Whether manifolds remain flushed"},
        },
    )
    actions["prime_reagent_lines"] = _mermade_official_ext_job(
        "prime_reagent_lines",
        "Prime all seven MerMade reagent delivery lines to expel air (consumes 1.2 mL per bottle booked to waste).",
        arguments=partial(_duration_args, 120.0, 20.0, 300.0, "reagent line priming"),
        require=_mermade_require_closed,
        result_fields=("lines_primed", "standby", "elapsed_s"),
        project_end=project_end_runtime(
            ("lines_primed",),
            "Verify lines_primed on {device} after prime_reagent_lines.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, head door closed, and reagent bottles sufficiently filled. Cancellable.",
        returns={
            "lines_primed": {"description": "Whether reagent line priming reached >= 90 s threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["flush_manifolds"] = _mermade_official_ext_job(
        "flush_manifolds",
        "Flush synthesis manifolds and vacuum chamber with anhydrous acetonitrile wash solvent (3.0 mL to waste).",
        arguments=partial(_duration_args, 90.0, 15.0, 300.0, "manifold flush"),
        require=_mermade_require_closed,
        result_fields=("manifolds_flushed", "standby", "elapsed_s"),
        project_end=project_end_runtime(
            ("manifolds_flushed",),
            "Verify manifolds_flushed on {device} after flush_manifolds.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, head door closed, and wash bottle sufficiently filled. Cancellable.",
        returns={
            "manifolds_flushed": {"description": "Whether anhydrous manifold flush reached >= 60 s threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    actions["vacuum_check"] = _mermade_official_ext_job(
        "vacuum_check",
        "Check column plate vacuum seal integrity (reveals plate_vacuum_ok only upon full completion).",
        arguments=_mermade_vacuum_args,
        require=chain_requires(_mermade_require_closed, _mermade_require_awake),
        result_fields=("vacuum_checked", "plate_vacuum_ok", "elapsed_s"),
        project_end=project_end_runtime(
            ("vacuum_checked", "plate_vacuum_ok"),
            "Verify vacuum_checked and plate_vacuum_ok on {device} after vacuum_check.",
        ),
        preconditions="Device idle, recovered, awake, head door closed, and at least one column plate loaded. Cancellable.",
        returns={
            "vacuum_checked": {"description": "Whether vacuum seal test completed >= 30 s threshold"},
            "plate_vacuum_ok": {"description": "Map of checked plate positions to vacuum seal pass booleans (null on early cancel)"},
            "elapsed_s": {"description": "Elapsed vacuum check duration", "unit": "s"},
        },
    )
    station = replace(base, setup=_mermade_official_setup)
    return register_official_station(
        station,
        public_state=_mermade_public_state,
        faults=_MERMADE_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 2. agilent_5400 (Fragment Analyzer)

def _legacy_fa_v1(session):
    return (
        getattr(session, "task", None) == "official_ops_agilent_5400_fa_v1"
        and getattr(session, "task_version", 1) <= 1
    )


def _legacy_fa_v2(session):
    return (
        getattr(session, "task", None) == "official_ops_agilent_5400_fa_v1"
        and getattr(session, "task_version", 1) <= 2
    )


def _fa_official_setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    analyzer = fragment_analyzer.model().FragmentAnalyzer(
        session.catalog["agilent_5400"],
        {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}",
        clock=cell.clock,
        faults={int(number): fault for number, fault in config.get("faults", {}).items()},
        official_ops=True,
        defer_sample_prechecks=not _legacy_fa_v2(session),
        **fragment_analyzer.pick_options(config, fragment_analyzer.NOISE_OPTIONS),
    )
    analyzer.expose_fa_progress = not _legacy_fa_v1(session)
    cell.plate_devices[device] = analyzer
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == fragment_analyzer.PORT:
            plate_id = cell.occupant(port)
            if plate_id is not None:
                analyzer.open_drawer()
                analyzer.load_plate(cell.plate_by_id(plate_id))
                analyzer.close_drawer()
    return analyzer


def _fa_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "plate_id": None,
                "tray_open": False,
                "gel": None,
                "gel_installed_s": None,
                "gel_remaining": 0,
                "conditioned": False,
                "array_injections": 0,
                "array_injections_max": 1000,
                "buffer_remaining": 0,
                "marker_plate_remaining": 0,
            },
            {
                "capillaries_flushed": False,
                "optics_checked": False,
                "standby": False,
                "run_stage": None,
                "progress_pct": None,
            },
        )
    state = fragment_analyzer.public_state(obj)
    ops = obj.inspect().get("official_ops") or {}
    fields = (
        (*_FA_OPS_FIELDS, *_FA_PROGRESS_FIELDS)
        if getattr(obj, "expose_fa_progress", True)
        else _FA_OPS_FIELDS
    )
    state.update(pick(ops, fields))
    return state


def _fa_run_job_status(session, job):
    from labdojo.cli.units import to_seconds
    from labdojo.simulator import dna_qc_official_ops as _ops

    analyzer = session.station_object(job.device)
    if analyzer is None or not getattr(analyzer, "expose_fa_progress", True):
        return {}
    return _ops.fa_run_progress(
        to_seconds(job.started_at),
        to_seconds(job.planned_at),
        session.time_s,
    )


_fa_require_closed = require_door_closed(
    action_label="operate Agilent 5400",
    field="tray_open",
    error_id="DrawerOpen",
    message="{device} sample drawer is open",
    fix="call close_drawer first",
    check="Verify that the sample drawer of {device} is closed.",
)
_fa_require_awake = require_not_standby(
    message="{device} capillaries are parked in standby",
    fix="call flush_capillaries first",
)


def _fa_stop(analyzer, _device, _kernel_id):
    return analyzer.cancel(now_s=float(analyzer.inspect()["time_s"]))


def _fa_flush_start(analyzer, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return analyzer.flush_capillaries(duration_s=values.get("duration_s", 90.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _fa_optics_start(analyzer, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return analyzer.check_optics(duration_s=values.get("duration_s", 45.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _fa_start_wrapped(base_start, analyzer, device, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(analyzer, device, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _fa_park_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    analyzer = session.device_object(device)
    try:
        raw = analyzer.park_capillaries(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby", "parked", "capillaries_flushed", "optics_checked", "conditioned"))


def _fa_condition_result(record, elapsed_s):
    raw = record.get("result") or {}
    out = pick(raw, ("conditioned", "elapsed_s"))
    return out


def _fa_run_result(record, elapsed_s):
    if record.get("status") == "cancelled":
        raw = record.get("result") or {}
        return pick(raw, ("size_unit", "ladder_calibration", "wells", "elapsed_s"))
    return fragment_analyzer.run_result(record, elapsed_s)


def _register_fa_official():
    base = fragment_analyzer.STATION
    actions = dict(base.actions)
    gel_act = actions["install_gel"]
    actions["install_gel"] = replace(
        gel_act,
        project=_chain_projects(gel_act.project, project_updates({"capillaries_flushed": False})),
    )
    cond_act = actions["condition"]
    actions["condition"] = replace(
        cond_act,
        cancel="cancel",
        require=chain_requires(_fa_require_closed, _fa_require_awake, cond_act.require),
        start=partial(_fa_start_wrapped, cond_act.start),
        result=_fa_condition_result,
        preconditions="Idle, awake, sample drawer closed, and gel available. Cancellable.",
    )
    run_act = actions["run"]
    actions["run"] = replace(
        run_act,
        cancel="cancel",
        require=chain_requires(_fa_require_closed, _fa_require_awake, run_act.require),
        start=partial(_fa_start_wrapped, run_act.start),
        result=_fa_run_result,
        job_status=_fa_run_job_status,
        preconditions=(
            "Idle, awake, sample drawer closed, seated plate, matching gel, conditioned array, and consumables; "
            "complete flush_capillaries and check_optics for unbiased sizing and concentration. Cancellable."
        ),
    )
    actions["flush_capillaries"] = StationAction(
        name="flush_capillaries",
        description="Flush residual gel and dye from the 96-capillary array (wakes from standby).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 90.0, 15.0, 300.0, "capillary flush"),
        require=_fa_require_closed,
        start=_fa_flush_start,
        result=partial(_nested_result, ("capillaries_flushed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("capillaries_flushed",),
            "Verify capillaries_flushed on {device} after flush_capillaries.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and sample drawer closed. Cancellable.",
        returns={
            "capillaries_flushed": {"description": "Whether capillary flush reached >= 60 s threshold"},
            "standby": {"description": "Whether the analyzer remains in standby"},
            "elapsed_s": {"description": "Elapsed flush duration", "unit": "s"},
        },
    )
    actions["check_optics"] = StationAction(
        name="check_optics",
        description="Calibrate LED excitation intensity and CCD dark/gain baseline.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 45.0, 10.0, 180.0, "optics check"),
        require=chain_requires(_fa_require_closed, _fa_require_awake),
        start=_fa_optics_start,
        result=partial(_nested_result, ("optics_checked", "ccd_ready", "elapsed_s")),
        project_end=project_end_runtime(
            ("optics_checked",),
            "Verify optics_checked on {device} after check_optics.",
        ),
        preconditions="Device idle, recovered, awake, and sample drawer closed. Cancellable.",
        returns={
            "optics_checked": {"description": "Whether optical baseline check reached >= 30 s threshold"},
            "ccd_ready": {"description": "Whether CCD calibration succeeded"},
            "elapsed_s": {"description": "Elapsed optics check duration", "unit": "s"},
        },
    )
    actions["park_capillaries"] = immediate_action(
        "park_capillaries",
        "Park the capillary array in standby storage buffer (resets capillaries_flushed, optics_checked, and conditioned).",
        apply=_fa_park_apply,
        project=project_updates({
            "standby": True,
            "capillaries_flushed": False,
            "optics_checked": False,
            "conditioned": False,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "standby": {"description": "Whether the analyzer is in standby"},
            "parked": {"description": "Whether capillaries are parked"},
            "capillaries_flushed": {"description": "Whether capillaries remain flushed"},
            "optics_checked": {"description": "Whether optics remain checked"},
            "conditioned": {"description": "Whether array remains conditioned"},
        },
    )
    station = replace(
        base,
        setup=_fa_official_setup,
        stop=_fa_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_fa_public_state,
        faults=_FA_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 3. qubit_flex

def _legacy_qubit_v1(session):
    return (
        getattr(session, "task", None) == "official_ops_qubit_flex_quant_v1"
        and getattr(session, "task_version", 1) <= 1
    )


def _qubit_official_setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    if volumes := config.get("actual_volumes_ul"):
        strips = (
            (plate.id, plate)
            for plate in map(cell.plate_by_id, cell.plate_ids())
            if plate.format == qubit_flex.FORMAT
        )
        strip = qubit_flex.strip_for(strips, config)
        with cell.clock.settled(strip, volumes) as wells:
            strip.wells.update({tube: replace(wells[tube], volume_ul=volume) for tube, volume in volumes.items()})
    qubit = qubit_flex.model().QubitFlex(
        session.catalog["qubit_flex"],
        {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}",
        clock=cell.clock,
        official_ops=True,
        defer_sample_prechecks=not _legacy_qubit_v1(session),
        **{field: config[field] for field in qubit_flex.OPTICS if field in config},
    )
    cell.plate_devices[device] = qubit
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == qubit_flex.PORT:
            if (plate_id := cell.occupant(port)) is not None:
                qubit.open_lid()
                qubit.load_plate(cell.plate_by_id(plate_id))
                qubit.close_lid()
    return qubit


def _qubit_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "plate_id": None,
                "lid_open": False,
                "calibrations": {
                    "1X dsDNA HS": {"calibrated": False, "calibrated_s": None},
                    "RNA HS": {"calibrated": False, "calibrated_s": None},
                },
            },
            {
                "optics_verified": False,
                "strip_incubated": False,
                "incubated_s": 0.0,
                "standby": False,
            },
        )
    state = qubit_flex.public_state(obj)
    ops = obj.inspect().get("official_ops") or {}
    state.update(pick(ops, _QUBIT_OPS_FIELDS))
    return state


_qubit_require_closed = require_door_closed(
    action_label="operate Qubit Flex",
    field="lid_open",
    error_id="LidOpen",
    message="{device} sample lid is open",
    fix="call close_lid first",
    check="Verify that the sample lid of {device} is closed.",
)
_qubit_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call verify_optics first",
)


def _qubit_require_strip(view, _values, checks):
    plate_id = view["state"].get("plate_id")
    if plate_id is None:
        reject_official("CarrierMissing", f"no tube strip seated on {view['device']}", "load a tube strip first")
    elif plate_id == "runtime_check":
        checks.append(f"Verify a tube strip is seated on {view['device']}.")


def _qubit_stop(qubit, _device, _kernel_id):
    return qubit.cancel(now_s=float(qubit.inspect()["time_s"]))


def _qubit_verify_start(qubit, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return qubit.verify_optics(duration_s=values.get("duration_s", 30.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _qubit_incubate_start(qubit, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return qubit.incubate_strip(duration_s=values.get("duration_s", 120.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _qubit_start_wrapped(base_start, qubit, device, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(qubit, device, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _qubit_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    qubit = session.device_object(device)
    try:
        raw = qubit.standby(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby", "optics_verified"))


def _qubit_meas_result(record, elapsed_s):
    if record.get("status") == "cancelled":
        raw = record.get("result") or {}
        return pick(raw, ("assay", "tubes", "elapsed_s"))
    return qubit_flex.measurements(record, elapsed_s)


def _register_qubit_official():
    base = qubit_flex.STATION
    actions = dict(base.actions)
    for verb in ("read_standards", "read_samples"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            cancel="cancel",
            require=chain_requires(_qubit_require_closed, _qubit_require_awake, act.require),
            start=partial(_qubit_start_wrapped, act.start),
            result=_qubit_meas_result,
            preconditions=(
                f"{act.preconditions} Instrument awake; complete verify_optics and "
                "incubate_strip (>= 120 s cumulative) for unbiased fluorometric quantification. Cancellable."
            ),
        )
    actions["verify_optics"] = StationAction(
        name="verify_optics",
        description="Verify Qubit Flex LED excitation and photodiode reference baseline (wakes from standby).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 30.0, 10.0, 120.0, "optics verification"),
        require=_qubit_require_closed,
        start=_qubit_verify_start,
        result=partial(_nested_result, ("optics_verified", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("optics_verified",),
            "Verify optics_verified on {device} after verify_optics.",
            updates={"standby": False},
        ),
        preconditions="Device idle and sample lid closed. Cancellable.",
        returns={
            "optics_verified": {"description": "Whether LED/photodiode verification reached >= 20 s threshold"},
            "standby": {"description": "Whether the fluorometer remains in standby"},
            "elapsed_s": {"description": "Elapsed verification duration", "unit": "s"},
        },
    )
    actions["incubate_strip"] = StationAction(
        name="incubate_strip",
        description="Incubate the seated tube strip in the dark chamber for Qubit dye binding (>= 120 s cumulative).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 120.0, 15.0, 300.0, "strip incubation"),
        require=chain_requires(_qubit_require_closed, _qubit_require_awake, _qubit_require_strip),
        start=_qubit_incubate_start,
        result=partial(_nested_result, ("strip_incubated", "incubated_s", "elapsed_s")),
        project_end=project_end_runtime(
            ("strip_incubated", "incubated_s"),
            "Verify strip_incubated and incubated_s on {device} after incubate_strip.",
        ),
        preconditions="Device idle, awake, sample lid closed, and tube strip seated. Cancellable (cumulative).",
        returns={
            "strip_incubated": {"description": "Whether cumulative incubation reached >= 120 s threshold"},
            "incubated_s": {"description": "Cumulative dark incubation duration for this strip", "unit": "s"},
            "elapsed_s": {"description": "Elapsed incubation duration in this job", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Qubit Flex fluorometer into standby (resets optics_verified).",
        apply=_qubit_standby_apply,
        project=project_updates({"standby": True, "optics_verified": False}),
        preconditions="Device idle.",
        returns={
            "standby": {"description": "Whether the fluorometer is in standby"},
            "optics_verified": {"description": "Whether optics remain verified"},
        },
    )
    station = replace(
        base,
        setup=_qubit_official_setup,
        stop=_qubit_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_qubit_public_state,
        faults=_QUBIT_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 4. seqstudio

def _seq_official_setup(session, device):
    from weakref import ref

    cell = session.workcell
    config = session.station_config(device)
    sequencer = seqstudio.tray_type()(
        cell,
        session.catalog["seqstudio"],
        {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}",
        faults={int(number): fault for number, fault in config.get("faults", {}).items()},
        official_ops=True,
        **seqstudio.pick_options(config, seqstudio.FACTORS),
    )
    cell.plate_devices[device] = sequencer
    sequencer.session = ref(session)
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == seqstudio.PORT:
            if (plate_id := cell.occupant(port)) is not None:
                sequencer.open_door()
                sequencer.load_plate(cell.plate_by_id(plate_id))
                sequencer.close_door()
    seqstudio.register_deadline_scheduler(cell, sequencer)
    return sequencer


def _seq_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "plate_id": None,
                "door_open": False,
                "cartridge": None,
                "septa_plates": [],
                "sequence_jobs": {},
            },
            {
                "polymer_primed": False,
                "spatially_calibrated": False,
                "oven_ready": False,
                "oven_temperature_c": 22.0,
                "standby": False,
            },
        )
    state = seqstudio.public_state(obj)
    ops = obj.inspect().get("official_ops") or {}
    state.update(pick(ops, _SEQ_OPS_FIELDS))
    return state


_seq_require_closed = require_door_closed(
    action_label="operate SeqStudio",
    field="door_open",
    error_id="DoorOpen",
    message="{device} sample door is open",
    fix="call close_door first",
    check="Verify that the sample door of {device} is closed.",
)
_seq_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_polymer or preheat_oven first",
)


def _seq_require_cartridge(view, _values, checks):
    cart = view["state"].get("cartridge")
    if cart is None:
        reject_official(
            "CartridgeMissing",
            f"no SeqStudio v2 cartridge installed on {view['device']}",
            "open_door and call install_cartridge first",
        )
    elif cart == "runtime_check":
        checks.append(f"Verify a valid unexpired cartridge is installed on {view['device']}.")


def _seq_official_stop(seq, device, kernel_id):
    rec = seq.job_result(kernel_id)
    if rec.get("command") in ("prime_polymer", "spatial_calibration", "preheat_oven"):
        return seq.cancel(now_s=float(seq.clock.time_s))
    return seqstudio.stop(seq, device, kernel_id)


def _seq_prime_start(seq, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return seq.prime_polymer(duration_s=values.get("duration_s", 120.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _seq_spatial_start(seq, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return seq.spatial_calibration(duration_s=values.get("duration_s", 90.0))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _seq_preheat_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target capillary oven temperature (default 60 C; nominal 60 +- 2 C)",
            unit="°C",
            minimum=35.0,
            maximum=65.0,
            required=False,
        ) | {"default": 60.0},
        "duration_s": arg(
            "number",
            "oven preheat duration (default 90 s)",
            unit="s",
            minimum=15.0,
            maximum=300.0,
            required=False,
        ) | {"default": 90.0},
    }


def _seq_preheat_start(seq, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return seq.preheat_oven(
            target_temperature_c=values.get("target_temperature_c", 60.0),
            duration_s=values.get("duration_s", 90.0),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _seq_start_wrapped(base_start, seq, device, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(seq, device, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _seq_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    seq = session.station_object(device)
    try:
        raw = seq.standby(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return pick(raw, ("standby", "oven_ready", "polymer_primed", "oven_temperature_c"))


def _register_seq_official():
    base = seqstudio.STATION
    actions = dict(base.actions)
    inst_act = actions["install_cartridge"]
    actions["install_cartridge"] = replace(
        inst_act,
        project=_chain_projects(
            inst_act.project,
            project_updates({"polymer_primed": False, "spatially_calibrated": False}),
        ),
    )
    for verb in ("run", "reinject"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            require=chain_requires(_seq_require_closed, _seq_require_awake, act.require),
            start=partial(_seq_start_wrapped, act.start),
            preconditions=(
                f"{act.preconditions} Instrument awake; complete prime_polymer, spatial_calibration, "
                "and preheat_oven (60 C) for full read length and QV."
            ),
        )
    actions["prime_polymer"] = StationAction(
        name="prime_polymer",
        description="Fill the 4-capillary SeqStudio array with bubble-free POP-1 polymer (wakes from standby).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 120.0, 20.0, 300.0, "polymer priming"),
        require=chain_requires(_seq_require_closed, _seq_require_cartridge),
        start=_seq_prime_start,
        result=partial(_nested_result, ("polymer_primed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("polymer_primed",),
            "Verify polymer_primed on {device} after prime_polymer.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, sample door closed, and valid cartridge installed. Cancellable.",
        returns={
            "polymer_primed": {"description": "Whether POP-1 polymer priming reached >= 90 s threshold"},
            "standby": {"description": "Whether the sequencer remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["spatial_calibration"] = StationAction(
        name="spatial_calibration",
        description="Align the 4-capillary optical array and dye matrix to prevent spectral pull-up.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=partial(_duration_args, 90.0, 15.0, 240.0, "spatial calibration"),
        require=chain_requires(_seq_require_closed, _seq_require_awake, _seq_require_cartridge),
        start=_seq_spatial_start,
        result=partial(_nested_result, ("spatially_calibrated", "capillaries_aligned", "elapsed_s")),
        project_end=project_end_runtime(
            ("spatially_calibrated",),
            "Verify spatially_calibrated on {device} after spatial_calibration.",
        ),
        preconditions="Device idle, recovered, awake, sample door closed, and valid cartridge installed. Cancellable.",
        returns={
            "spatially_calibrated": {"description": "Whether spatial calibration reached >= 60 s threshold"},
            "capillaries_aligned": {"description": "Whether all 4 capillaries aligned"},
            "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
        },
    )
    actions["preheat_oven"] = StationAction(
        name="preheat_oven",
        description="Preheat and stabilize the capillary electrophoresis oven to nominal 60 C (wakes from standby).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_seq_preheat_args,
        require=_seq_require_closed,
        start=_seq_preheat_start,
        result=partial(_nested_result, ("oven_ready", "oven_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("oven_ready", "oven_temperature_c"),
            "Verify oven_ready and oven_temperature_c on {device} after preheat_oven.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and sample door closed. Cancellable.",
        returns={
            "oven_ready": {"description": "Whether oven reached nominal 60 +- 2 C after >= 60 s"},
            "oven_temperature_c": {"description": "Capillary oven temperature after preheat", "unit": "°C"},
            "standby": {"description": "Whether the sequencer remains in standby"},
            "elapsed_s": {"description": "Elapsed preheat duration", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the SeqStudio into standby (resets oven_ready, polymer_primed, and cools oven to ambient).",
        apply=_seq_standby_apply,
        project=project_updates({
            "standby": True,
            "oven_ready": False,
            "polymer_primed": False,
            "oven_temperature_c": 22.0,
        }),
        preconditions="Device idle and recovered.",
        returns={
            "standby": {"description": "Whether the sequencer is in standby"},
            "oven_ready": {"description": "Whether the oven remains ready"},
            "polymer_primed": {"description": "Whether polymer remains primed"},
            "oven_temperature_c": {"description": "Capillary oven temperature after standby", "unit": "°C"},
        },
    )
    station = replace(
        base,
        setup=_seq_official_setup,
        stop=_seq_official_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_seq_public_state,
        faults=_SEQ_OFFICIAL_FAULTS,
        actions=actions,
    )


MERMADE_OFFICIAL = _register_mermade_official()
FA_OFFICIAL = _register_fa_official()
QUBIT_OFFICIAL = _register_qubit_official()
SEQSTUDIO_OFFICIAL = _register_seq_official()


def register_stage3b3():
    """Return the four Wave 3B-3 official_ops stations (already registered on import)."""
    return (
        MERMADE_OFFICIAL,
        FA_OFFICIAL,
        QUBIT_OFFICIAL,
        SEQSTUDIO_OFFICIAL,
    )


STAGE3B3_STATIONS = register_stage3b3()
