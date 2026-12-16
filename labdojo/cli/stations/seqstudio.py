"""SeqStudio 的显式 CLI 站点，预览布局继续使用只读登记。"""

from dataclasses import replace
from functools import cache, partial
from weakref import WeakKeyDictionary, ref

from labdojo.simulator.device_commands import arg
from labdojo.simulator.dna_chain_devices import catalog_entry
from labdojo.simulator.plate_devices import public_seal

from .common import Station, StationAction, access_actions, reject, require_access, require_seal


_ASSET = "seqstudio"
_PORT = "sample_tray"
_FACTORS = ("injection_gain", "dye_gain", "queue_decay")
_CLOCK_SCHEDULERS = WeakKeyDictionary()
_CARTRIDGE = ("installed_s", "expires_s", "remaining")
_PLAN = ("plate_id", "module", "preparation", "started_s", "groups_started", "groups_completed")
_READ = {
    "status": "per-well read status",
    "crl_qv20_bp": "contiguous read length at QV20 in bp",
    "mean_qv": "mean quality value",
    "early_mean_qv": "mean quality value in the early trace",
    "trace_score": "trace quality score",
    "signal_rfu": "signal by dye channel in RFU",
    "mixed_base_fraction": "estimated fraction of mixed bases",
    "dye_blob": "estimated local dye interference",
    "basecalls": "called bases",
}
_LEGACY_V1_READ = _READ | {
    "identity_to_reference": "identity fraction relative to the synthetic reference",
    "coverage_bp": "base coverage in bp",
}
_RESULTS = {"groups_completed": {"description": "number of settled injection groups"},
            "wells": {"description": "settled wells with status, quality, signal and base calls"}} | {
    f"wells.{name}": {"description": description} for name, description in _READ.items()
}
_JOB_RESULTS = _RESULTS | {"plate_id": {"description": "plate used by the job"}}
_LEGACY_V1_JOB_RESULTS = _JOB_RESULTS | {
    f"wells.{name}": {"description": description}
    for name, description in _LEGACY_V1_READ.items()
    if name not in _READ
}
_STATE = {
    "cartridge": {"description": "installation time, expiration time and remaining injections, or null"},
    "septa_plates": {"description": "IDs of plates with septa fitted on this sequencer"},
    "sequence_jobs": {"description": "public group plans and progress keyed by CLI job handle"},
}


def _model():
    from labdojo.simulator import dna_seq_devices

    return dna_seq_devices


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


def _value(name):
    return _model().PARAMETERS[f"seq.{name}"]["value"]


def _pick(data, fields):
    return {key: data[key] for key in fields if key in data}


def _catalog():
    entry = catalog_entry(_ASSET)
    entry.update(implementation="behavior_model", initial_state="idle", states=["idle", "running", "faulted"],
                 ports={_PORT: {"accepts": ["microplate_96"], "capacity": 1}})
    entry["fidelity"]["note"] = "可执行的分组进样与测序质控仿真，读数使用合成参考序列。"
    return entry


def _configure(device, layout, workflow, config):
    if config.keys() - {*_FACTORS, "seed", "faults", "components_by_well"}:
        raise ValueError("Unsupported SeqStudio configuration")
    for well, contents in config.get("components_by_well", {}).items():
        if well not in workflow["initial_wells"]:
            raise ValueError("SeqStudio components require a declared initial well")
        initial = workflow["initial_wells"][well]
        workflow["initial_wells"][well] = initial | {"components": initial.get("components", {}) | contents}


def _prepare(device, instance, faults):
    if faults:
        raise ValueError("Configure SeqStudio faults under hidden.stations")


class _DeadlineScheduler:
    """共享样品钟越过截止前，先按同一时点结算活动的进样组。"""

    def __init__(self):
        self.stations = []
        self.settling = False

    def advance_to(self, now_s, advance):
        self.settling = True
        try:
            while due := [(station.next_deadline_s, station) for reference in self.stations
                          if (station := reference()) is not None
                          and station.next_deadline_s is not None and station.next_deadline_s <= now_s]:
                deadline, station = min(due, key=lambda item: item[0])
                station.advance_to(deadline)
            advance(now_s)
        finally:
            self.settling = False


@cache
def _clock_type():
    from labdojo.simulator.dna_chain_workcell import DnaChainClock

    class SequencerClock(DnaChainClock):
        def advance_to(self, now_s):
            scheduler = _CLOCK_SCHEDULERS.get(self)
            if scheduler is None or scheduler.settling:
                return super().advance_to(now_s)
            scheduler.advance_to(now_s, super().advance_to)

    return SequencerClock


@cache
def _tray_type():
    class TraySequencer(_model().SeqStudio):
        """工作站先交接实体板，装好 septa 后才交给内核进样位。"""

        def __init__(self, cell, *args, **kwargs):
            super().__init__(*args, clock=cell.clock, **kwargs)
            self.cell = cell
            self.seated = None
            self.plans = {}
            self.active_plan = None

        def inspect(self):
            state = super().inspect()
            if self.seated is not None:
                state.update(plate_id=self.seated.id, plate_seal=public_seal(self.seated.seal))
            return state

        def load_plate(self, plate):
            self.require_state("load_plate")
            self.require_access(True)
            if self.seated is not None:
                reject("CommandRejected", "The sample tray already holds a plate", "Unload the seated plate first")
            self.check_labware(plate)
            if self.has_septa(plate):
                self._load_septa_plate(plate)
            self.seated = plate
            return self.inspect()

        def _load_septa_plate(self, plate):
            super().load_plate(plate, nominal_well_ul=self.cell.public_well_volumes_of(plate.id))

        def unload_plate(self):
            self.require_state("unload_plate")
            self.require_access(True)
            plate = self.seated
            if self.has_loaded_plate:
                super().unload_plate()
            self.seated = None
            return plate

        def change_septa(self, apply):
            plate = self.seated
            with self.clock.settled(plate):
                if apply:
                    self.apply_septa(plate)
                    self._load_septa_plate(plate)
                else:
                    self.remove_septa(plate)
                    super().unload_plate()

        def update_plan(self, kernel_id):
            record = self.job_result(kernel_id)
            completed = record["result"]["groups_completed"]
            plan = self.active_plan
            wells = self.cell.public_well_volumes_of(plan["plate_id"])
            _debit(plan, wells, completed, int(record["status"] == "running"))
            self.cell.set_nominal_wells(plan["plate_id"], wells)
            if record["status"] != "running":
                self.active_plan = None

        def advance_to(self, now_s):
            kernel_id = self.active_plan["kernel_id"] if self.active_plan is not None else None
            state = super().advance_to(now_s)
            if kernel_id is not None:
                self.update_plan(kernel_id)
            return state

    return TraySequencer


def _setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    sequencer = _tray_type()(
        cell, session.catalog[_ASSET], {"id": device, "parameters": session.station_parameters()[device]},
        seed=f"{config['seed']}:{device}",
        faults={int(number): fault for number, fault in config.get("faults", {}).items()},
        **_pick(config, _FACTORS),
    )
    # 作业由 CLI 调用层登记，实体板交接仍由 Workcell 管理。
    cell.plate_devices[device] = sequencer
    sequencer.session = ref(session)
    for port, binding in cell.ports.items():
        if binding.get("device") == device and binding["asset_port"] == _PORT:
            if (plate_id := cell.occupant(port)) is not None:
                sequencer.open_door()
                sequencer.load_plate(cell.plate_by_id(plate_id))
                sequencer.close_door()
    scheduler = _CLOCK_SCHEDULERS.get(cell.clock)
    if scheduler is None:
        # 保留所有设备对这只钟的引用。复制时钟的预检没有登记，不能调用正式作业。
        cell.clock.__class__ = _clock_type()
        scheduler = _CLOCK_SCHEDULERS[cell.clock] = _DeadlineScheduler()
    scheduler.stations.append(ref(sequencer))
    return sequencer


def _public_state(seq):
    cartridge = seq.inspect()["cartridge"]
    return {
        "cartridge": _pick(cartridge, _CARTRIDGE) if cartridge is not None else None,
        "septa_plates": sorted(pid for pid in seq.cell.plate_ids() if seq.has_septa(seq.cell.plate_by_id(pid))),
        "sequence_jobs": {handle: _pick(plan, _PLAN) | {"groups": [list(group) for group in plan["groups"]]}
                          for handle, plan in seq.plans.items()},
    }


def _evaluator_state(seq):
    truth = seq.truth()
    jobs = {}
    for plan in seq.plans.values():
        key = plan["kernel_id"]
        record = truth["jobs"][key]
        wells = [well for group in plan["groups"] for well in group]
        injections = [
            _pick(row, ("started_s", "waiting_s")) | {
                "actual_ul": _pick(row["actual_ul"], wells),
                "well_volume_ul": _pick(row["well_volume_ul"], wells),
            } for row in record["injections"]
        ]
        jobs[key] = _pick(record, ("fault", "fault_s")) | {
            "injections": injections,
            "capillary_failures": {str(group): list(channels)
                                   for group, channels in record["capillary_failures"].items()},
        }
    totals = ("spilled_ul", "spilled_dye_nmol", "evaporated_ul", "film_removed_ul", "film_removed_dye_nmol")
    return {"seqstudio": _pick(truth, _FACTORS) | {
        "jobs": jobs, "totals": _pick(truth["totals"], totals),
        "pending_faults": {str(number): {str(group): list(channels) for group, channels in groups.items()}
                           for number, groups in truth["pending_faults"].items()},
    }}


def _measurements(data, *, read_fields=_READ):
    return {"groups_completed": data["groups_completed"], "wells": {
        well: _pick(row, read_fields) | {"signal_rfu": _pick(row["signal_rfu"], "ACGT")
                                         if row["signal_rfu"] is not None else None}
        for well, row in data["wells"].items() if _model().well_name(well)
    }}


def _job_result(record, elapsed_s, *, read_fields=_READ):
    return _pick(record, ("plate_id",)) | _measurements(record["result"], read_fields=read_fields)


def _require_seated(view):
    if view["state"]["plate_id"] != view["plate"]["id"]:
        reject("CommandRejected", "No sample plate is seated", "Load a sample plate into the sample tray")


def _require_septa(view, needed, checks):
    plate = view["plate"]
    message = "The sample plate requires pierceable septa"
    fix = "Remove other seals and apply supported septa"
    if needed:
        if plate["sealed"] is None:
            checks.append("Verify that the seated plate has pierceable septa.")
        elif not plate["sealed"] or plate["id"] not in view["state"]["septa_plates"]:
            reject("CommandRejected", message, fix)
    else:
        require_seal(view, False, checks, "The sample plate is already sealed", "Remove the existing seal first")


def _change_require(view, values, checks, *, apply):
    require_access(view, "door", True, "open the sample door")
    _require_seated(view)
    _require_septa(view, not apply, checks)


def _project_septa(view, values, checks, *, apply):
    plate = view["plate"]
    plate["sealed"] = apply
    view["state"]["plate_seal"] = "sealed" if apply else "none"
    plates = set(view["state"]["septa_plates"])
    (plates.add if apply else plates.discard)(plate["id"])
    view["state"]["septa_plates"] = sorted(plates)


def _change_septa(session, device, values, *, apply):
    session.station_object(device).change_septa(apply)


def _install_args(device, parameters, plate):
    return {
        "remaining": arg("integer", "remaining v2 injections at installation, expressed as a whole number", minimum=0,
                         maximum=_value("cartridge_limit"), required=False),
        "expires_s": arg("number", "package expiration as a numeric simulation timestamp in seconds. A duration literal such as 3600s is also accepted.",
                         unit="s",
                         minimum=0, required=False),
    }


def _install_require(view, values, checks):
    require_access(view, "door", True, "open the sample door")
    now = view["devices"][view["device"]]["time_s"]
    if now is not None and "expires_s" in values and values["expires_s"] <= now:
        reject("CommandRejected", "The cartridge has expired", "Install an unexpired cartridge v2")


def _install(session, device, values):
    session.station_object(device).install_cartridge(**values)


def _project_install(view, values, checks):
    now = view["devices"][view["device"]]["time_s"]
    days = _value("cartridge_life_months") * _value("cartridge_month_days")
    expires = min(now + days * 86400, values.get("expires_s", float("inf"))) if now is not None else None
    if now is None:
        checks.append("Verify cartridge expiration at the actual installation time.")
    view["state"]["cartridge"] = {"installed_s": now, "expires_s": expires,
                                  "remaining": values.get("remaining", _value("cartridge_limit"))}


def _sequence_args(device, parameters, plate, *, reinject):
    modules = _value("run_s")
    choices = ", ".join(f"{name} ({seconds} s per group)" for name, seconds in modules.items())
    return {
        "wells": arg("wells", "distinct 96-well positions. Use --wells A1,B1 or a JSON array under --args. "
                     "The CLI also normalizes comma-separated string values inside --args."),
        "module": arg("string", f"{choices}. Omit to use " + ("the source module." if reinject else "ShortSeq."),
                      enum=list(modules), required=False),
    } | (_job_args(device, parameters, plate) if reinject else {
        "preparation": arg("string", "sample preparation: hidi or xterminator. Omit to use hidi.",
                           enum=list(_value("min_well_ul")), required=False),
    })


def _job_args(device, parameters, plate):
    return {"job": arg("string", "CLI handle of a settled sequencing job, such as job-1")}


def _source_job(view, values, checks):
    handle = values["job"]
    plan = view["state"]["sequence_jobs"].get(handle)
    job = view["jobs"].get(handle)
    if plan is None or job is None or job["status"] not in ("completed", "stopped", "cancelled", "runtime_check"):
        reject("CommandRejected", "The job has no settled sequencing result", "Wait for a sequencing job or stop it")
    if job["status"] == "runtime_check":
        checks.append(f"Verify that {handle} has settled.")
    return plan, job["status"]


def _sequence_options(state, values):
    source = state["sequence_jobs"][values["job"]] if "job" in values else {}
    return values.get("module", source.get("module", "ShortSeq")), values.get("preparation", source.get("preparation", "hidi"))


def _require_sequence(view, values, checks):
    state, plate = view["state"], view["plate"]
    require_access(view, "door", False, "close the sample door")
    _require_seated(view)
    _require_septa(view, True, checks)
    if "job" in values:
        source, status = _source_job(view, values, checks)
        if source["plate_id"] != plate["id"]:
            reject("CommandRejected", "The source job used a different plate", "Load the source plate")
        groups = source["groups"] if status == "runtime_check" else source["groups"][:source["groups_completed"]]
        if set(values["wells"]) - {well for group in groups for well in group}:
            reject("CommandRejected", "The selected wells have no settled injection", "Select wells settled in the source job")
    module, preparation = _sequence_options(state, values)
    count = len(_model().groups(values["wells"]))
    if module == "LongSeq" and count > _value("long_max_groups"):
        reject("CommandRejected", "LongSeq exceeds the injection group limit", "Select at most 12 physical groups")
    cartridge = state["cartridge"]
    if cartridge is None:
        reject("CommandRejected", "The cartridge is unavailable", "Install an unexpired cartridge v2")
    now = view["devices"][view["device"]]["time_s"]
    if now is None or cartridge["expires_s"] is None:
        checks.append("Verify that the cartridge lasts through the final injection.")
    elif now + _value("run_s")[module] * (count - 1) >= cartridge["expires_s"]:
        reject("CommandRejected", "The cartridge expires before injection", "Install an unexpired cartridge v2")
    if cartridge["remaining"] < count:
        reject("CommandRejected", "The cartridge has insufficient injections", "Install a cartridge with enough injections")
    for well in values["wells"]:
        if plate["well_volume_ul"].get(well, 0.0) + 1e-12 < _value("min_well_ul")[preparation]:
            reject("CommandRejected", f"Well {well} has insufficient nominal liquid",
                   "Prepare the well to the sample volume minimum")


def _plan(plate, started_s, state, values):
    module, preparation = _sequence_options(state, values)
    return dict(plate_id=plate, started_s=started_s, module=module, preparation=preparation,
                groups=[list(group) for group in _model().groups(values["wells"])],
                groups_started=0, groups_completed=0)


def _debit(plan, wells, completed, active):
    started = min(len(plan["groups"]), completed + active)
    previous = plan["groups_started"]
    for group in plan["groups"][previous:started]:
        for well in group:
            wells[well] = max(0.0, wells[well] - _value("injection_ul"))
    plan.update(groups_started=max(previous, started), groups_completed=max(plan["groups_completed"], completed))
    return max(0, started - previous)


def _start(seq, device, values, settings):
    options = values.copy()
    if "job" in options:
        kernel_id = seq.reinject(seq.plans[options.pop("job")]["kernel_id"], **options)
    else:
        kernel_id = seq.run(**options)
    record = seq.job_result(kernel_id)
    params = record["parameters"]
    plan = _plan(record["plate_id"], record["started_s"], {}, params) | {"kernel_id": kernel_id}
    # The session owns the global handle order across all stations.
    handle = f"job-{len(seq.session().jobs) + 1}"
    seq.plans[handle] = seq.active_plan = plan
    seq.update_plan(kernel_id)
    return kernel_id


def _project_progress(view, job, completed, *, active):
    state = view["state"]
    plan = state["sequence_jobs"][job["job"]]
    debit = _debit(plan, view["plate"]["well_volume_ul"], completed, int(active))
    state["cartridge"]["remaining"] -= debit


def _project_finish(view, job, plan):
    _project_progress(view, job, len(plan["groups"]), active=False)
    job["status"] = "completed"
    if plan["started_s"] is not None:
        duration = len(plan["groups"]) * _value("run_s")[plan["module"]]
        job.update(finished_s=plan["started_s"] + duration, elapsed_s=duration)
    view["devices"][view["device"]]["active_job"] = None
    view["state"]["state"] = "idle"


def _project_sequence(view, values, checks):
    record = view["devices"][view["device"]]
    job = record["active_job"]
    if job is None:
        return
    plans = view["state"]["sequence_jobs"]
    if job["job"] in plans:
        # pending_settlements 调用时，投影已到公开的整单截止上界。
        if job["status"] == "runtime_check" and "expected_finish_s" in job:
            _project_finish(view, job, plans[job["job"]])
        return
    plan = _plan(view["plate"]["id"], record["time_s"], view["state"], values)
    plans[job["job"]] = plan
    _project_progress(view, job, 0, active=True)


def _project_end(view, checks):
    record = view["devices"][view["device"]]
    job = record["active_job"]
    plan = view["state"]["sequence_jobs"][job["job"]]
    now, start = record["time_s"], plan["started_s"]
    if now is None or start is None:
        return
    group_count = len(plan["groups"])
    duration_s = _value("run_s")[plan["module"]]
    completed = plan["groups_completed"]
    # 与内核同样从作业起点计算每组截止，乘法先于加法。
    while completed < group_count and start + duration_s * (completed + 1) <= now:
        completed += 1
    if completed == group_count:
        _project_finish(view, job, plan)
    else:
        _project_progress(view, job, completed, active=True)
        job["status"] = view["state"]["state"] = "running"


def _settle(session, device, job):
    # 名义孔账本在各组进样时已经提交。此登记也让 dry-run 在整单截止时补齐余组。
    seq = session.station_object(device)
    if seq.active_plan is not None:
        seq.update_plan(seq.plans[job["job"]]["kernel_id"])


def _stop(seq, device, kernel_id):
    record = seq.stop()
    # 进行中的那组已扣样，停止时保留该次进样。
    seq.active_plan = None
    return record


def _stop_require(view, values, checks):
    if view["devices"][view["device"]]["active_job"] is None:
        reject("CommandRejected", "There is no active sequencing job", "Start a sequencing job first")


def _stop_call(session, device, values):
    job = session.active_job(device)
    _stop(session.station_object(device), device, job.kernel_id)
    session.finish(job, cancelled=True)
    return {"job": job.handle, "status": job.status}


def _project_stop(view, values, checks):
    device = view["devices"][view["device"]]
    job = device["active_job"]
    job["status"] = "cancelled"
    if device["time_s"] is not None and "started_s" in job:
        job["finished_s"] = device["time_s"]
    device["active_job"] = None
    view["state"]["state"] = "idle"


def _analyze(session, device, values, *, read_fields=_READ):
    job = session.job(values["job"])
    result = session.station_object(device).analyze(job.kernel_id)
    return {"job": job.handle, "status": job.status, "plate_id": result["plate_id"]} | _measurements(
        result, read_fields=read_fields
    )


def _recover_require(view, values, checks):
    from labdojo.cli.devices import require_recovery_ready

    require_recovery_ready(view["state"]["state"])


def _recover(session, device, values):
    session.station_object(device).recover()


def _project_recover(view, values, checks):
    view["state"]["state"] = "idle"


def _septa_action(apply):
    name = "apply_septa" if apply else "remove_septa"
    return StationAction(
        name, f"{'fit' if apply else 'remove'} pierceable septa on the seated plate", synchronous=True,
        needs_plate=False, require=partial(_change_require, apply=apply),
        apply=partial(_change_septa, apply=apply), project=partial(_project_septa, apply=apply),
        returns_state=("plate_seal",),
        preconditions=f"Idle, door open, and seated plate {'unsealed' if apply else 'fitted with septa'}.",
        returns={"plate_seal": {"description": "seal state after fitting or removing septa"}},
    )


def _sequence_action(reinject):
    name = "reinject" if reinject else "run"
    description = "repeat selected wells from a settled job on the same plate" if reinject else "sequence selected wells"
    return StationAction(
        name, description, synchronous=False, external=True, needs_plate=False, measurement=True,
        budget=("reads",), cancel="stop", arguments=partial(_sequence_args, reinject=reinject),
        require=_require_sequence, start=_start, result=_job_result, returns=_JOB_RESULTS,
        project=_project_sequence, project_end=_project_end, settle=_settle,
        preconditions="Idle, door closed, seated plate with septa, sufficient nominal liquid and cartridge capacity.",
    )


def _door_action(opened):
    name = "open_door" if opened else "close_door"

    def apply(session, device, values):
        getattr(session.station_object(device), name)()

    key = "apply_open" if opened else "apply_close"
    return replace(access_actions("door", **{key: apply})[name], allow_faulted=False)


STATION = Station(
    _ASSET, layout_opt_in=True, explicit_only=True, access="door", settings=(), view_jobs=True,
    workcell_factory=_workcell_factory, catalog_entry=_catalog, configure=_configure, prepare=_prepare, setup=_setup,
    public_state=_public_state, evaluator_state=_evaluator_state,
    job_record=lambda seq, device, job: seq.job_result(job), job_end=lambda seq, device, job: seq.job_result(job)["expected_finish_s"],
    advance=lambda seq, now_s: seq.clock.advance_to(now_s), stop=_stop,
    actions={
        "open_door": _door_action(True),
        "close_door": _door_action(False),
        "apply_septa": _septa_action(True),
        "remove_septa": _septa_action(False),
        "install_cartridge": StationAction(
            "install_cartridge", "install a SeqStudio v2 cartridge", synchronous=True, needs_plate=False,
            arguments=_install_args, require=_install_require, apply=_install, project=_project_install,
            returns_state=("cartridge",), returns=_pick(_STATE, ("cartridge",)), preconditions="Idle and door open.",
        ),
        "run": _sequence_action(False),
        "reinject": _sequence_action(True),
        "stop": StationAction(
            "stop", "stop the active job and retain settled groups", synchronous=True, needs_plate=False,
            allow_running=True, require=_stop_require, apply=_stop_call, project=_project_stop,
            returns={"job": {"description": "stopped CLI job handle"},
                     "status": {"description": "cancelled if the active job was stopped"}},
            preconditions="A sequencing job is running. Use result with the returned handle for partial measurements.",
        ),
        "analyze": StationAction(
            "analyze", "retrieve quality and base calls from settled groups", synchronous=True, needs_plate=False,
            allow_running=True, allow_faulted=True, arguments=_job_args, require=_source_job, apply=_analyze,
            returns=_JOB_RESULTS | {"job": {"description": "source CLI job handle"},
                                    "status": {"description": "source job status"}},
            preconditions="The source job has completed or stopped on this sequencer.",
        ),
        "recover": StationAction(
            "recover", "reset a faulted sequencer", synchronous=True, needs_plate=False, allow_faulted=True,
            require=_recover_require, apply=_recover, project=_project_recover, returns_state=("state",),
            returns={"state": {"description": "instrument state after recovery"}}, preconditions="Faulted sequencer.",
        ),
    },
)


def register_deadline_scheduler(cell, sequencer):
    """Attach a SeqStudio instance to the workcell clock's deadline scheduler."""
    from weakref import ref

    scheduler = _CLOCK_SCHEDULERS.get(cell.clock)
    if scheduler is None:
        cell.clock.__class__ = _clock_type()
        scheduler = _CLOCK_SCHEDULERS[cell.clock] = _DeadlineScheduler()
    scheduler.stations.append(ref(sequencer))
    return scheduler


# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
tray_type = _tray_type
pick_options = _pick
FACTORS = _FACTORS
PORT = _PORT
public_state = _public_state
stop = _stop


def with_legacy_v1_results(station):
    """Restore version 1 SeqStudio well fields (identity_to_reference, coverage_bp) for frozen replay."""
    actions = dict(station.actions)
    legacy_job_result = partial(_job_result, read_fields=_LEGACY_V1_READ)
    for verb in ("run", "reinject"):
        if verb in actions:
            actions[verb] = replace(actions[verb], result=legacy_job_result, returns=_LEGACY_V1_JOB_RESULTS)
    if "analyze" in actions:
        actions["analyze"] = replace(
            actions["analyze"],
            apply=partial(_analyze, read_fields=_LEGACY_V1_READ),
            returns=_LEGACY_V1_JOB_RESULTS | {
                "job": {"description": "source CLI job handle"},
                "status": {"description": "source job status"},
            },
        )
    return replace(station, actions=actions)
