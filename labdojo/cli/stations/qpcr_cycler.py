"""qPCR 扩增、停止和重分析。反应由已装载板上的通用合成模板生成。"""

from math import isfinite
from weakref import WeakKeyDictionary, ref

from labdojo.simulator import sample_types
from labdojo.simulator.device_commands import QPCR_ANALYSIS_ARGS, ValidationError, arg
from labdojo.simulator.nucleic_acid_devices import value

from .common import Station, StationAction, reject, require_seal


_ASSET = "qpcr_cycler"
_RUN = "run_protocol"
_TARGET = "template"
_SETTINGS = ("protocol", "block_max_volume", "lid_temperature")
# start 只接收内核对象。按实例绑定名义账本与本会话配置，避免让隐藏量进入公开设置。
_CONTEXTS = WeakKeyDictionary()
_RUN_ARGS = {
    "panel": arg("string", "label for the set of reactions"),
    "wells": arg("wells", "distinct reaction wells in acquisition order"),
    "control": arg("well", "designated no-template control well"),
    "standards": arg("object", 'optional JSON map of standard wells to nominal amounts in ng, e.g. {"B1": 40}',
                     required=False) | {"fields": {
        f"{row}{column}": arg("number", "nominal standard amount", unit="ng", required=False, exclusive_minimum=0)
        for row in "ABCDEFGH" for column in range(1, 13)
    }},
    "replicates": arg("integer", "simulated replicates per well", minimum=1, required=False) | {"default": 1},
}
_ANALYSIS_ARGS = {"job": QPCR_ANALYSIS_ARGS["job_id"],
                  **{name: QPCR_ANALYSIS_ARGS[name] for name in ("baseline_window", "threshold_rfu")}}
_FIELDS = {
    "panel": {"description": "reaction panel label"},
    "threshold_rfu": {"unit": "RFU", "description": "fluorescence threshold used"},
    "baseline_window[]": {"unit": "cycles", "description": "inclusive baseline cycle window, if supplied"},
    "cycles_completed": {"unit": "cycles", "description": "number of acquired cycles"},
    "measurements": {"description": "fluorescence and analysis for each reaction and the designated control"},
    "measurements[].well": {"description": "well position"},
    "measurements[].target": {"description": "simulated reaction target"},
    "measurements[].status": {"description": "ok or undetermined if the threshold was not crossed"},
    "measurements[].ct": {"unit": "cycles", "description": "threshold crossing, averaged over the replicates"},
    "measurements[].replicate_ct[]": {"unit": "cycles", "description": "threshold crossing per replicate"},
    "measurements[].raw_rfu[]": {"unit": "RFU", "description": "raw fluorescence per cycle, beginning at cycle zero"},
    "measurements[].corrected_rfu[]": {"unit": "RFU", "description": "baseline-corrected fluorescence per cycle"},
    "measurements[].melt_curve.temperature_c[]": {"unit": "°C", "description": "temperatures sampled during the melt"},
    "measurements[].melt_curve.negative_derivative[]": {"unit": "RFU/°C", "description": "negative derivative of melt fluorescence"},
    "standard_curve.status": {"description": "fit status"},
    "standard_curve.slope": {"unit": "cycles/decade", "description": "slope of Ct against log10 nominal amount"},
    "standard_curve.intercept": {"unit": "cycles", "description": "fitted Ct at 1 ng"},
    "standard_curve.efficiency": {"unit": "1", "description": "amplification efficiency estimated from the slope"},
    "standard_curve.r2": {"unit": "1", "description": "coefficient of determination"},
    "standard_curve.points": {"unit": "1", "description": "number of standards used in the fit"},
    "standard_curve.efficiency_in_range": {"description": "whether fitted efficiency is within the model's QC range"},
}


def _configure(device, layout, workflow, config):
    initial_wells = workflow["initial_wells"]
    for well, components in config.get("components_by_well", {}).items():
        if well not in initial_wells:
            raise ValueError(f"{device}: components_by_well references unknown well {well} not in initial_wells")
        initial = initial_wells[well]
        initial["components"] = initial.get("components", {}) | components


def _setup(session, device):
    config = session.station_config(device)
    efficiency = config.get("base_efficiency", 1.0)
    susceptibility = config.get("susceptibility", 1.0)
    if type(efficiency) not in (int, float) or not isfinite(efficiency) or not 0 < efficiency <= 1:
        raise ValueError(f"{device}: base_efficiency must be in (0, 1]")
    if type(susceptibility) not in (int, float) or not isfinite(susceptibility) or susceptibility < 0:
        raise ValueError(f"{device}: susceptibility must be finite and nonnegative")
    obj = session.device_object(device)
    session.settings[device].update({name: session.catalog[_ASSET]["settings"][name]["default"] for name in _SETTINGS})
    obj.amplify_non_read_cycles = True
    _CONTEXTS[obj] = ref(session.workcell), efficiency, susceptibility


def _settings_specs(specs, parameters, specifications):
    protocol = specs["protocol"]
    low, high = (specifications[reference.split(".", 1)[1]] for reference in protocol["temperature_from"])
    protocol.update(
        allow_melt=True, temperature=[low, high], max_rate=specifications[protocol["rate_from"].split(".", 1)[1]],
        hold_seconds=[protocol["hold_minimum_s"], protocol["hold_maximum_s"]],
        repeats=[protocol["repeats_minimum"], protocol["repeats_maximum"]],
        min_rate=value("qpcr.min_ramp_rate_c_s"), melt_min_increment_c=value("qpcr.melt_min_increment_c"),
    )
    return specs


def _validate_run(view, values):
    wells = values["wells"]
    if values["control"] in wells:
        raise ValidationError("control", "The control well is also a reaction well",
                              "choose a control well outside the reaction wells")
    if not values.get("standards", {}).keys() <= set(wells):
        raise ValidationError("standards", "Each standard must name a selected reaction well",
                              "use only wells from --wells")


def _selected_wells(values):
    return (*values["wells"], values["control"])


def _require_run(view, values, checks):
    sealer = next((device for device, record in sorted(view["devices"].items())
                   if record["asset"] == "plate_sealer"), None)
    fix = f"move the plate to {sealer} and call {sealer} seal first" if sealer else "use a sealed plate"
    require_seal(view, True, checks, "The plate must be sealed for qPCR", fix)
    volumes = view["plate"]["well_volume_ul"]
    for well in _selected_wells(values):
        if volumes.get(well, 0) <= 0:
            reject("CommandRejected", f"Well {well} has no nominal reaction volume", "select a prepared well")
        if volumes[well] > view["settings"]["block_max_volume"]:
            reject("CommandRejected", f"Well {well} exceeds block_max_volume",
                   "reduce the nominal reaction volume or raise block_max_volume within the device limits")


def _start(device_obj, values, settings):
    workcell, efficiency, susceptibility = _CONTEXTS[device_obj]
    volumes = workcell().public_well_volumes()
    wells = _selected_wells(values)
    device_obj.protocol = settings["protocol"]
    device_obj.parameters["block_max_volume"] = settings["block_max_volume"]

    def template(well, assay):
        amount = well.amount(sample_types.DNA) * well.property(sample_types.DNA, "integrity")
        return amount, sample_types.pcr_efficiency(well, efficiency, susceptibility)

    return device_obj.run_template_qpcr(
        [(well, _TARGET) for well in wells], template=template, panel=values["panel"],
        standards={(well, _TARGET): amount for well, amount in values.get("standards", {}).items()},
        replicates=values.get("replicates", 1), nominal_volume_ul=max(volumes[well] for well in wells),
    )


def _pick(data, fields):
    return {name: data[name] for name in fields if name in data}


def _analysis_result(data):
    public = _pick(data, ("panel", "threshold_rfu", "baseline_window", "cycles_completed"))
    if "measurements" in data:
        public["measurements"] = []
        for row in data["measurements"]:
            measured = _pick(row, ("well", "target", "status", "ct", "replicate_ct", "raw_rfu", "corrected_rfu"))
            if "melt_curve" in row:
                measured["melt_curve"] = _pick(row["melt_curve"], ("temperature_c", "negative_derivative"))
            public["measurements"].append(measured)
    if "standard_curve" in data:
        public["standard_curve"] = _pick(
            data["standard_curve"], ("status", "slope", "intercept", "efficiency", "r2", "points", "efficiency_in_range"),
        )
    return public


def _result(record, elapsed_s):
    return _analysis_result(record.get("result", {}))


def _validate_analysis(view, values):
    window = values.get("baseline_window")
    # CLI 的 numbers 解析统一返回浮点数，先验证整值，再转换为内核要求的整数。
    if window is not None and (len(window) != 2 or any(cycle % 1 for cycle in window)
                               or not window[0] < window[1]):
        raise ValidationError("baseline_window", "The baseline window needs two increasing integer cycles",
                              "give the first and last baseline cycles, for example --baseline-window 1,4")


def _require_analysis(view, values, checks):
    handle = values["job"]
    job = view["jobs"].get(handle)
    if job is None or job["device"] != view["device"] or job["action"] != _RUN:
        reject("CommandRejected", "The job is not a qPCR run from this device",
               f"use a run_protocol job from {view['device']}")
    if job["status"] == "running":
        reject("CommandRejected", "The qPCR run is still running", f"wait for {handle} or cancel it")
    if not job["released"]:
        reject("CommandRejected", "The qPCR measurement must be released before analysis",
               f"request result {handle} outside the batch before analyzing it")
    # 防御性检查：qPCR 没有故障状态，作业不会进入 failed。
    if job["status"] not in ("completed", "cancelled"):
        reject("CommandRejected", "The qPCR run must be completed or cancelled", "use a completed or cancelled run")


def _project_analysis(view, values, checks):
    if view["jobs"][values["job"]]["status"] == "cancelled" or "baseline_window" in values:
        checks.append("Verify that the released run contains the cycles required for analysis.")


def _analyze(session, device, values):
    job = session.job(values["job"])
    cycles = job.record["result"]["cycles_completed"]
    if cycles == 0:
        reject("CommandRejected", "The qPCR run collected no fluorescence cycles",
               "use a run that collected fluorescence")
    window = values.get("baseline_window")
    if window is not None and window[1] > cycles:
        reject("CommandRejected", "The baseline window extends past the acquired cycles",
               f"choose an end cycle at or below {cycles}")
    result = session.device_object(device).analyze(
        job.kernel_id, baseline_window=tuple(map(int, window)) if window is not None else None,
        threshold_rfu=values.get("threshold_rfu"),
    )
    return _analysis_result(result)


STATION = Station(
    _ASSET, settings=_SETTINGS, configure=_configure, setup=_setup, settings_specs=_settings_specs,
    recoverable=False, view_jobs=True, actions={
        _RUN: StationAction(
            _RUN, "run the configured thermal program and acquire qPCR fluorescence",
            synchronous=False, measurement=True, budget=("reads",), kernel_action="run_qpcr",
            arguments=lambda device, parameters, plate: _RUN_ARGS, validate=_validate_run, require=_require_run,
            start=_start, cancel="stop_run", result=_result, returns=_FIELDS,
            preconditions=("plate seated at this device, device idle, plate sealed (CLI rule), and all selected "
                           "wells filled with nominal volumes at or below block_max_volume. "
                           "Use distinct reaction and control wells. Cancel stops future acquisition."),
        ),
        "analyze": StationAction(
            "analyze", "reanalyze previously released qPCR fluorescence with an optional baseline and threshold",
            synchronous=True, needs_plate=False, allow_running=True,
            arguments=lambda device, parameters, plate: _ANALYSIS_ARGS, validate=_validate_analysis,
            require=_require_analysis, project=_project_analysis, apply=_analyze, returns=_FIELDS,
            preconditions=("a completed or cancelled run_protocol job from this device with released fluorescence. "
                           "The baseline window, if given, must fit the acquired cycles."),
        ),
    },
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
setup = _setup
