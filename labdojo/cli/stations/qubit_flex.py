"""Qubit Flex 的显式 CLI 站点，按布局选择启用。"""

from dataclasses import replace
from functools import partial

from labdojo.simulator.device_commands import arg
from labdojo.simulator.dna_chain_devices import catalog_entry

from .common import Station, StationAction, access_actions, reject, require_access


_ASSET = "qubit_flex"
_PORT = "strip_seat"
_FORMAT = "qubit_flex_strip_8"
_OPTICS = ("binding_k_per_s", "standard_factor", "working_solution_factor", "salt_quench_per_m",
           "warm_drift_fraction", "noise_cv")
_FAULTS = {
    "calibration_failed": {
        "description": "The two standards did not yield a usable calibration.",
        "fix": "Check the assay and the standards in tubes A1 and B1, then repeat calibration.",
    },
}
_RETURNS = {
    "assay": {"description": "assay used for this acquisition"},
    "tubes": {"description": "tube IDs mapped to measurements in the selected positions"},
    "tubes.rfu": {"unit": "RFU", "description": "measured fluorescence"},
}
_SAMPLE_RETURNS = _RETURNS | {
    "tubes.tube_conc_ng_ml": {"unit": "ng/mL", "description": "estimated concentration in the assay tube, or null"},
    "tubes.sample_conc_ng_ul": {
        "unit": "ng/µL",
        "description": "original sample concentration using a nominal 200 µL assay volume, or null",
    },
    "tubes.range_flag": {"description": "ok, too_low or too_high. Both concentrations are null outside the range."},
}


def _model():
    from labdojo.simulator import dna_qc_devices

    return dna_qc_devices


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


def _catalog():
    entry = catalog_entry(_ASSET)
    entry.update(implementation="behavior_model", initial_state="idle", states=["idle", "reading"],
                 ports={_PORT: {"accepts": [_FORMAT], "capacity": 1}})
    entry["fidelity"]["note"] = "荧光采集模型，支持按 assay 保存两点校准及并行读样。"
    entry["manual"]["principle"] += " 标准管和样品管均使用带对应定量试剂的预制管。混匀后建议等待 120 秒再采集。"
    return entry


def _strip_for(strips, config):
    selected_id = config.get("strip_id")
    matches = [strip for strip_id, strip in strips if selected_id is None or strip_id == selected_id]
    if len(matches) != 1:
        raise ValueError("Qubit contents require one declared tube strip. Use strip_id to identify it.")
    return matches[0]


def _configure(device, layout, workflow, config):
    unknown = config.keys() - {*_OPTICS, "seed", "strip_id", "components_by_tube", "actual_volumes_ul"}
    if unknown:
        raise ValueError("Unsupported Qubit configuration")
    contents = config.get("components_by_tube", {})
    volumes = config.get("actual_volumes_ul", {})
    if not isinstance(contents, dict) or not isinstance(volumes, dict):
        raise ValueError("Invalid Qubit tube configuration")
    if not (contents or volumes or "strip_id" in config):
        return
    primary = workflow["plate"] | {"initial_wells": workflow["initial_wells"]}
    strips = ((entry["id"], entry) for entry in (primary, *workflow.get("extra_plates", ()))
              if entry["format"] == _FORMAT)
    strip = _strip_for(strips, config)
    wells = strip["initial_wells"]
    if (contents.keys() | volumes.keys()) - wells.keys():
        raise ValueError("Qubit contents require declared initial tubes")
    for tube, volume in volumes.items():
        if (type(volume) not in (float, int) or not 0 < volume <= strip["well_capacity_ul"]
                or volume < wells[tube].get("droplet_ul", 0)):
            raise ValueError("Invalid Qubit tube liquid configuration")
    for tube, components in contents.items():
        if not isinstance(components, dict):
            raise ValueError("Invalid Qubit tube contents")
        initial = wells[tube]
        wells[tube] = initial | {"components": initial.get("components", {}) | components}


def _prepare(device, instance, faults):
    if faults:
        raise ValueError("Qubit does not accept injected device faults")


def _setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    if volumes := config.get("actual_volumes_ul"):
        strips = ((plate.id, plate) for plate in map(cell.plate_by_id, cell.plate_ids()) if plate.format == _FORMAT)
        strip = _strip_for(strips, config)
        # 在样品钟登记初态，保留 Workcell 在构造时建立的名义体积账本。
        with cell.clock.settled(strip, volumes) as wells:
            strip.wells.update({tube: replace(wells[tube], volume_ul=volume) for tube, volume in volumes.items()})
    qubit = _model().QubitFlex(
        session.catalog[_ASSET], {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}", clock=cell.clock,
        **{field: config[field] for field in _OPTICS if field in config},
    )
    cell.plate_devices[device] = qubit
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == _PORT:
            if (plate_id := cell.occupant(port)) is not None:
                qubit.open_lid()
                qubit.load_plate(cell.plate_by_id(plate_id))
                qubit.close_lid()
    return qubit


def _public_state(qubit):
    # assay 保存在通用 settings 中，真实执行和名义推演共用同一公开字段。
    records = qubit.inspect()["calibrations"]
    return {"calibrations": {assay: _pick(records[assay], ("calibrated", "calibrated_s"))
                             for assay in _model().QUBIT_ASSAYS}}


def _pick(record, fields):
    return {key: record[key] for key in fields}


def _evaluator_state(qubit):
    truth = qubit.truth()
    jobs = {}
    for job, record in truth["jobs"].items():
        details = _pick(record, ("fault", "fault_s"))
        if "optical_inputs" in record:
            details["optical_inputs"] = {
                tube: _pick(row, ("binding", "warm_gain", "salt_quench", "equivalent_ng", "noise"))
                for tube, row in record["optical_inputs"].items()
            }
        jobs[job] = details
    return {"qubit_flex": {
        "jobs": jobs,
        "totals": _pick(truth["totals"], ("spilled_ul", "spilled_dye_nmol", "evaporated_ul", "film_removed_ul",
                                          "film_removed_dye_nmol")),
        "optics": {assay: _pick(truth["optics"][assay], _OPTICS) for assay in _model().QUBIT_ASSAYS},
    }}


def _settings_source(session, device):
    return {"assay": arg("string", "fluorometric assay. Set before reading standards or samples.",
                         enum=list(_model().QUBIT_ASSAYS)) | {"effect": "modelled"}}


def _apply_settings(session, device, values):
    session.device_object(device).set(**values)


def _sample_arguments(device, parameters, plate):
    low, high = _model().QUBIT_SAMPLE_VOLUME_UL
    return {
        "tubes": arg("wells", 'distinct tube positions A1 through H1. Use --tubes C1,D1 or pass a JSON array '
                     'such as ["C1","D1"] in --args.'),
        "sample_volume_ul": arg("number", "original sample volume per tube. Pass a number in µL under --args.",
                                unit="µL", minimum=low, maximum=high),
    }


def _validate_samples(view, values):
    _model().qubit_tubes(values["tubes"])


def _require_read(view, values, checks, *, standards):
    state = view["state"]
    require_access(view, "lid", False, "Close the sample lid")
    if state["plate_id"] is None:
        reject("CommandRejected", "No tube strip is seated", "Load a tube strip")
    assay = view["settings"].get("assay")
    if assay is None:
        reject("CommandRejected", "No assay is selected", "Select an assay with set")
    if not standards:
        calibrated = state["calibrations"][assay]["calibrated"]
        if calibrated is False:
            reject("CommandRejected", "The selected assay is not calibrated", "Read its standards first")
        if calibrated is None:
            checks.append("Verify calibration of the selected assay.")
    checks.append("Verify that the selected tubes contain sufficient liquid.")


class _ProjectedCalibrations(dict):
    # 作业标记只保留在推演中，公开校准字典仍只有各 assay 的状态。
    __slots__ = ("projected_job",)


def _project_standards_end(view, checks):
    job = view["devices"][view["device"]]["active_job"]["job"]
    calibrations = view["state"]["calibrations"]
    # 首次完成投影前，运行中的作业阻止 set。之后重复调用不能改到新选择的 assay。
    if getattr(calibrations, "projected_job", None) == job:
        return
    calibrations = _ProjectedCalibrations(calibrations)
    calibrations.projected_job = job
    view["state"]["calibrations"] = calibrations
    record = calibrations[view["settings"]["assay"]]
    # 失败时保留既有校准。成功与校准时刻均由实际采集确定。
    record.update(calibrated=True if record["calibrated"] is True else None, calibrated_s=None)
    checks.append("Verify that the two standards produce a usable calibration.")


def _start_standards(qubit, device, values, settings):
    return qubit.read_standards()


def _start_samples(qubit, device, values, settings):
    return qubit.read_samples(**values)


def _job_record(qubit, device, job):
    return qubit.job_result(job)


def _job_end(qubit, device, job):
    return qubit.job_result(job)["expected_finish_s"]


def _measurements(record, elapsed_s):
    if record["status"] != "completed":
        return {}
    data = record["result"]
    standards = record["command"] == "read_standards"
    fields = ("rfu",) if standards else ("rfu", "tube_conc_ng_ml", "sample_conc_ng_ul", "range_flag")
    result = {"assay": data["assay"],
              "tubes": {tube: _pick(data["tubes"][tube], fields) for tube in record["parameters"]["tubes"]}}
    if standards:
        result["calibrated"] = data["calibrated"]
    return result


STATION = Station(
    _ASSET, layout_opt_in=True, explicit_only=True, access="lid", settings=("assay",), recoverable=False,
    workcell_factory=_workcell_factory, catalog_entry=_catalog, prepare=_prepare, configure=_configure, setup=_setup,
    public_state=_public_state, evaluator_state=_evaluator_state, faults=_FAULTS,
    settings_source=_settings_source, apply_settings=_apply_settings,
    job_record=_job_record, job_end=_job_end, advance=lambda qubit, now_s: qubit.advance_to(now_s),
    actions={
        **access_actions("lid"),
        "read_standards": StationAction(
            "read_standards", "measure Standard 1 in A1 and Standard 2 in B1 in 3 seconds and save calibration",
            synchronous=False, external=True, needs_plate=False, measurement=True, budget=("reads",),
            require=partial(_require_read, standards=True), start=_start_standards,
            project_end=_project_standards_end,
            result=_measurements, preconditions="Idle with a seated strip, closed lid, selected assay and both standards.",
            returns=_RETURNS | {"calibrated": {"description": "whether the two-point calibration succeeded"}},
        ),
        "read_samples": StationAction(
            "read_samples", "measure selected tubes in parallel in 3 seconds",
            synchronous=False, external=True, needs_plate=False, measurement=True, budget=("reads",),
            arguments=_sample_arguments, validate=_validate_samples, require=partial(_require_read, standards=False),
            start=_start_samples, result=_measurements, returns=_SAMPLE_RETURNS,
            preconditions="Idle with a seated strip, closed lid, calibrated assay and prepared sample tubes.",
        ),
    },
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
FORMAT = _FORMAT
strip_for = _strip_for
model = _model
OPTICS = _OPTICS
PORT = _PORT
public_state = _public_state
measurements = _measurements
