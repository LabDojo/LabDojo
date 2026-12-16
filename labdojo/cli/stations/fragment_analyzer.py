"""Agilent 5400 的显式 CLI 站点，预览布局继续使用默认登记。"""

from dataclasses import replace
from functools import partial
import json

from labdojo.simulator.device_commands import ValidationError, arg
from labdojo.simulator.dna_chain_devices import catalog_entry

from .common import Station, StationAction, access_actions, reject, require_access


_ASSET = "agilent_5400"
_PORT = "sample_drawer"
_GEL_STATE = ("gel", "gel_installed_s", "gel_remaining", "conditioned")
_STATE = (*_GEL_STATE, "array_injections", "array_injections_max", "buffer_remaining", "marker_plate_remaining")
_NOISE_OPTIONS = ("size_offset", "size_stretch", "capillary_efficiency", "detector_gain",
                  "calibration_noise_log_sd", "signal_noise_cv")
_FAULTS = {
    "injection_failed": {"description": "Injection failed and no electropherogram was collected.",
                         "fix": "Recover the analyzer and check the plate before starting a new run."},
    "capillary_clog": {"description": "A capillary was blocked. A blocked ladder prevents sizing.",
                       "fix": "Inspect per-well flags and repeat with a valid ladder after clearing the blockage."},
}
_RESULTS = {
    "size_unit": {"description": "bp for DNA, nt for RNA, or null when ladder calibration is unavailable"},
    "ladder_calibration": {"description": "ladder check, or null if calibration is unavailable"},
    "ladder_calibration.well": {"description": "ladder well"},
    "ladder_calibration.reference_sizes[]": {"description": "method ladder sizes in size_unit"},
    "ladder_calibration.residuals[]": {"description": "signed calibration residuals in size_unit"},
    "ladder_calibration.residual_rms": {"description": "root mean square ladder residual in size_unit"},
    "wells": {"description": "sample well IDs mapped to their measurements"},
    "wells.peaks": {"description": "detected peaks with size, concentration, molarity and percent of total"},
    "wells.smear": {"description": "interval bounds, concentration and percent of total. Defaults to the method range."},
    "wells.flags": {"description": "per-well flags for capillary, calibration, markers, range and saturation"},
    "wells.electropherogram": {"description": "parallel calibrated size and RFU arrays, or null without calibration"},
    "wells.marker_peak_areas": {"description": "lower and upper marker peak areas"},
}


def _model():
    from labdojo.simulator import dna_qc_devices

    return dna_qc_devices


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


def _catalog():
    entry = catalog_entry(_ASSET)
    entry.update(implementation="behavior_model", initial_state="idle", states=["idle", "running", "faulted"],
                 ports={_PORT: {"accepts": ["microplate_96"], "capacity": 1}})
    entry["fidelity"]["note"] = "可执行的毛细管电泳模型，公开结果包括梯标校准、峰表及电泳图谱。"
    return entry


def _configure(device, layout, workflow, config):
    unknown = config.keys() - {*_NOISE_OPTIONS, "seed", "faults", "components_by_well"}
    if unknown:
        raise ValueError("Unsupported fragment analyzer configuration")
    for well, contents in config.get("components_by_well", {}).items():
        if well not in workflow["initial_wells"]:
            raise ValueError("Analyzer components require a declared initial well")
        initial = workflow["initial_wells"][well]
        workflow["initial_wells"][well] = initial | {"components": initial.get("components", {}) | contents}


def _prepare(device, instance, faults):
    if faults:
        raise ValueError("Configure fragment analyzer faults under hidden.stations")


def _setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    analyzer = _model().FragmentAnalyzer(
        session.catalog[_ASSET], {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}", clock=cell.clock,
        faults={int(number): fault for number, fault in config.get("faults", {}).items()},
        **_pick(config, _NOISE_OPTIONS),
    )
    # Workcell 管理载具交接与样品时钟，Station 的作业钩子管理含空抽屉调理的两个作业。
    cell.plate_devices[device] = analyzer
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == _PORT:
            plate_id = cell.occupant(port)
            if plate_id is not None:
                analyzer.open_drawer()
                analyzer.load_plate(cell.plate_by_id(plate_id))
                analyzer.close_drawer()
    return analyzer


def _pick(data, fields):
    return {key: data[key] for key in fields if key in data}


def _public_state(analyzer):
    return _pick(analyzer.inspect(), _STATE)


def _evaluator_state(analyzer):
    return {"fragment_analyzer": analyzer.truth()}


def _gel_arguments(device, parameters, plate):
    return {"gel": arg("string", "gel compatible with the chosen method", enum=sorted(_model().GELS))}


def _run_arguments(device, parameters, plate):
    methods = _model().METHOD_SPECS
    choices = "; ".join(f"{name}: {method.gel}, {method.duration} seconds, "
                        f"{method.limits[0]} to {method.limits[1]} {method.unit}" for name, method in methods.items())
    return {
        "method": arg("string", f"33 cm array method. {choices}", enum=list(methods)),
        "wells": arg("wells", "distinct sample wells, excluding the ladder well"),
        "ladder": arg("well", "well containing the selected method's ladder"),
    }


def _validate_run(view, values):
    if values["ladder"] in values["wells"]:
        raise ValidationError("wells", "The ladder well is also listed as a sample", "Use distinct wells")


def _require_condition(view, values, checks):
    require_access(view, "tray", False, "close the sample drawer")
    if not view["state"]["gel_remaining"]:
        reject("CommandRejected", "The conditioning gel is unavailable", "Install a gel with remaining uses")


def _require_run(view, values, checks):
    state = view["state"]
    require_access(view, "tray", False, "close the sample drawer")
    if state["plate_id"] is None:
        reject("CommandRejected", "No sample plate is seated", "Load a sample plate")
    if state["gel"] != _model().METHOD_SPECS[values["method"]].gel:
        reject("CommandRejected", "The installed gel does not match the method", "Install the matching gel")
    if state["conditioned"] is False:
        reject("CommandRejected", "The array has not been conditioned", "Complete conditioning after changing gel")
    if state["conditioned"] is None:
        checks.append("Verify that conditioning has completed.")
    if state["array_injections"] >= state["array_injections_max"]:
        reject("CommandRejected", "The array injection limit is reached", "Replace the capillary array")
    if min(state["gel_remaining"], state["buffer_remaining"], state["marker_plate_remaining"]) <= 0:
        reject("CommandRejected", "A required consumable is exhausted", "Check gel, buffer and marker plate supplies")
    if checks is not None:
        checks.append("Verify liquid availability and ladder contents at injection time.")


def _access(session, device, values, *, opened):
    analyzer = session.device_object(device)
    (analyzer.open_drawer if opened else analyzer.close_drawer)()


def _drawer_action(opened):
    verb = "open" if opened else "close"
    # PlateDevice.inspect 以 tray_open 表示抽屉状态。搬板和名义推演共用同一字段。
    action = access_actions("tray", **{f"apply_{verb}": partial(_access, opened=opened)})[f"{verb}_tray"]
    return replace(action, name=f"{verb}_drawer", description=f"{verb} the sample drawer",
                   allow_faulted=False, preconditions=f"idle and drawer {'closed' if opened else 'open'}",
                   returns={"tray_open": {"description": "whether the sample drawer is open"}})


def _install(session, device, values):
    session.device_object(device).install_gel(**values)


def _project_gel(view, values, checks):
    capacity = view["parameters"].get("gel_runs", _model().PARAMETERS["fa.gel_runs"]["value"])
    now = view["devices"][view["device"]]["time_s"]
    view["state"].update(gel=values["gel"], gel_installed_s=now, gel_remaining=capacity, conditioned=False)


def _project_condition(view, values, checks):
    view["state"]["gel_remaining"] -= 1
    view["state"]["conditioned"] = False


def _project_condition_end(view, checks):
    view["state"]["conditioned"] = None


def _project_run(view, values, checks):
    state = view["state"]
    state["array_injections"] += 1
    for key in ("gel_remaining", "buffer_remaining", "marker_plate_remaining"):
        state[key] -= 1


def _start_condition(analyzer, device, values, settings):
    return analyzer.condition()


def _start_run(analyzer, device, values, settings):
    return analyzer.run(**values)


def _job_record(analyzer, device, job):
    return analyzer.job_result(job)


def _job_end(analyzer, device, job):
    return analyzer.job_result(job)["expected_finish_s"]


def _measurements(data):
    calibration = data["ladder_calibration"]
    wells = {}
    for name, row in data["wells"].items():
        trace = row["electropherogram"]
        wells[name] = {
            "flags": list(row["flags"]),
            "marker_peak_areas": _pick(row["marker_peak_areas"], ("lower", "upper")),
            "peaks": [_pick(peak, ("size", "conc_ng_ul", "molarity_nmol_l", "percent_total"))
                      for peak in row["peaks"]] if calibration is not None else [],
            "smear": [_pick(region, ("region", "percent", "conc_ng_ul"))
                      for region in row["smear"]] if calibration is not None else [],
            "electropherogram": _pick(trace, ("size", "rfu")) if calibration is not None and trace is not None else None,
        }
    return {"size_unit": data["size_unit"] if calibration is not None else None,
            "ladder_calibration": (_pick(calibration, ("well", "reference_sizes", "residuals", "residual_rms"))
                                   if calibration is not None else None), "wells": wells}


def _run_result(record, elapsed_s):
    return _measurements(record["result"]) if record.get("result") is not None else {}


def _condition_result(record, elapsed_s):
    return _pick(record.get("result") or {}, ("conditioned",))


def _require_analysis(view, values, checks):
    handle = values["job"]
    job = view["jobs"].get(handle)
    if job is None or job["device"] != view["device"] or job["action"] != "run" or job["status"] != "completed":
        reject("CommandRejected", "This job has no completed electropherogram", "Use a completed run")
    if not job["released"]:
        reject("CommandRejected", "Release the measurement before analyzing it", f"Request result {handle} first")


def _project_analysis(view, values, checks):
    checks.append("Verify that the released run has valid ladder calibration.")


def _smear_value(values):
    raw = values.get("smear")
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return raw


def _analyze(session, device, values):
    return _measurements(session.device_object(device).analyze(
        session.job(values["job"]).kernel_id, smear=_smear_value(values)))


STATION = Station(
    _ASSET, layout_opt_in=True, explicit_only=True, access="tray", settings=(), view_jobs=True,
    workcell_factory=_workcell_factory, catalog_entry=_catalog, prepare=_prepare, configure=_configure, setup=_setup,
    public_state=_public_state, evaluator_state=_evaluator_state, faults=_FAULTS,
    job_record=_job_record, job_end=_job_end, advance=lambda analyzer, now_s: analyzer.advance_to(now_s),
    actions={
        "open_drawer": _drawer_action(True),
        "close_drawer": _drawer_action(False),
        "install_gel": StationAction(
            "install_gel", "install a gel and reset the conditioning state", synchronous=True, needs_plate=False,
            arguments=_gel_arguments, apply=_install, project=_project_gel, returns_state=_GEL_STATE,
            preconditions="Idle. The selected gel must match the intended method.",
            returns={key: {"description": description} for key, description in (
                ("gel", "installed gel"), ("gel_installed_s", "gel installation time in seconds"),
                ("gel_remaining", "remaining gel uses"), ("conditioned", "whether conditioning is complete"))},
        ),
        "condition": StationAction(
            "condition", "condition the capillary array for 360 seconds", synchronous=False,
            external=True, needs_plate=False, require=_require_condition, start=_start_condition,
            project=_project_condition, project_end=_project_condition_end, result=_condition_result,
            preconditions="Idle, sample drawer closed and gel available.",
            returns={"conditioned": {"description": "whether the array is conditioned"}},
        ),
        "run": StationAction(
            "run", "inject selected sample wells and a ladder, then acquire electropherograms",
            synchronous=False, external=True, needs_plate=False, measurement=True, budget=("reads",),
            arguments=_run_arguments, validate=_validate_run, require=_require_run, start=_start_run,
            project=_project_run, result=_run_result, returns=_RESULTS,
            preconditions="Idle with a seated plate, closed drawer, matching gel, conditioned array and consumables.",
        ),
        "analyze": StationAction(
            "analyze", "recalculate smear regions using the released run", synchronous=True,
            needs_plate=False, allow_running=True, allow_faulted=True,
            arguments=lambda device, parameters, plate: {
                "job": arg("string", "released run handle"),
                "smear": arg("string", 'positive increasing bounds as a string, e.g. "50-1500", "[100,600]" '
                             'or "[[100,600],[700,900]]" (pass a JSON string under --args). '
                             "Omit for the method range.", required=False),
            },
            validate=lambda view, values: _model().regions(_smear_value(values)),
            require=_require_analysis, apply=_analyze, project=_project_analysis, returns=_RESULTS,
            preconditions="Completed released run from this analyzer with valid ladder calibration.",
        ),
    },
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
model = _model
pick_options = _pick
NOISE_OPTIONS = _NOISE_OPTIONS
PORT = _PORT
public_state = _public_state
run_result = _run_result
