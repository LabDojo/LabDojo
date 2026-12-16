"""StoreX 的显式存取站点。目录查询和空载查询沿用各自的登记。"""

from functools import cache, partial
from weakref import WeakKeyDictionary, ref

from labdojo.simulator.device_commands import ValidationError, arg
from labdojo.simulator.dna_chain_devices import catalog_entry

from ..units import to_microseconds, to_seconds
from . import register
from .common import Station, StationAction, reject


_ASSETS = ("liconic_stx44_dc2sa", "liconic_stx44_dfsa")
_PORT = "transfer_station"
_FAULT = "climate_alarm"
_CLIMATE = ("temperature_bias_c", "ramp_c_s")
_TRUTH = (*_CLIMATE, "freeze_thaw_count", "lineage")
_SCHEDULERS = WeakKeyDictionary()
_RESULTS = {"slot": {"description": "Storage slot used by the completed transfer"},
            "plate_id": {"description": "Plate moved by the completed transfer"}}


def _model():
    from labdojo.simulator import dna_storage

    return dna_storage


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


def _value(name):
    return _model().PARAMETERS[f"storage.{name}"]["value"]


def _duration(action):
    return _value("load_s" if action == "store" else "unload_s")


def transfer_duration_us(state, action):
    """返回该站点存取动作的公开时长，其他动作返回 None。"""
    if "stored_since_s" in state and action in ("store", "retrieve"):
        return to_microseconds(_duration(action))
    return None


def _catalog(asset):
    entry = catalog_entry(asset)
    entry.update(
        implementation="behavior_model", initial_state="idle", states=["idle", "running", "faulted"],
        capabilities=["store", "retrieve"],
        ports={_PORT: {"accepts": ["microplate_96"], "capacity": _value("transfer_capacity")}},
    )
    entry["fidelity"]["note"] = "可执行的冷柜存取和温控模型。内部槽位经传递站交接。"
    return entry


def _prepare(_device, _instance, faults):
    if faults:
        raise ValueError("Configure StoreX faults under hidden.stations")


def _configure(_device, _layout, workflow, config):
    if config.keys() - {*_CLIMATE, "seed", "faults", "components_by_plate"}:
        raise ValueError("Unsupported StoreX configuration")
    samples = {workflow["plate"]["id"]: workflow["initial_wells"]}
    samples.update((plate["id"], plate.get("initial_wells", {})) for plate in workflow.get("extra_plates", ()))
    components = config.get("components_by_plate", {})
    if not isinstance(components, dict) or any(not isinstance(wells, dict) for wells in components.values()):
        raise ValueError("Invalid StoreX initial sample configuration")
    for pid, wells in components.items():
        for name, contents in wells.items():
            if pid not in samples or name not in samples[pid] or not isinstance(contents, dict):
                raise ValueError("StoreX components require a declared initial well")
            initial = samples[pid][name]
            samples[pid][name] = initial | {"components": initial.get("components", {}) | contents}


def _storage_port(transfer_port, slot):
    return f"{transfer_port}.{slot}"


@cache
def _device_type():
    class WorkcellStoreX(_model().StoreX):
        """让内核成功提交存取的时刻同时提交工作站板位。"""

        def attach(self, cell, session, transfer_port):
            self._cell = cell
            self._session = ref(session)
            self.transfer_port = transfer_port

        def require_duration(self, duration):
            self._session().require_kernel_duration(duration)

        def advance_to(self, now_s):
            # 工作站搬板或恢复时会直接调用设备。实际推进仍由同一只钟调度。
            self.clock.advance_to(now_s)
            return self.inspect()

        def settle_at_clock(self):
            # 共享钟已结算这一时点的所有板。内核在同刻提交设备作业。
            job_id = self._active
            self._time_s = self.clock.time_s
            super().advance_to(self._time_s)
            if job_id is None:
                return
            job = self.job_result(job_id)
            if job["status"] != "completed" or (result := job.get("result")) is None:
                return
            pid = result["plate_id"]
            port = (_storage_port(self.transfer_port, result["slot"]) if job["command"] == "store"
                    else self.transfer_port)
            if pid == self._cell.plate.id:
                self._cell.location = port
            else:
                self._cell.extra_locations[pid] = port

        def check_idle_hold(self, now_s):
            if self._active is None:
                self.check_hold(now_s)

        def check_hold(self, now_s):
            self._check_hold(now_s)

        def active_deadline(self):
            return None if self._active is None else self.job_result(self._active)["expected_finish_s"]

        def watched_plates(self):
            if self._plate is not None and self._plate.wells:
                yield self._plate
            for stored in self._slots.values():
                if stored is not None and stored.plate.wells:
                    yield stored.plate

        def observe_plate(self, plate, now_s):
            self._observe_plate(plate, now_s)

        def stored_since_map(self):
            return {slot: to_seconds(to_microseconds(stored.stored_s))
                    for slot, stored in self._slots.items() if stored is not None}

        def transfer_job_info(self):
            if self._active is None:
                return None
            job = self.job_result(self._active)
            active = self._session().active_job(self.id)
            return {"slot": job["parameters"]["slot"], "plate_id": job["plate_id"],
                    "job": active.handle if active is not None else None}

    return WorkcellStoreX


def _setup(session, device):
    cell = session.workcell
    config = session.station_config(device)
    if any(key in config and config[key] is None for key in _CLIMATE):
        raise ValueError("Invalid StoreX climate configuration")
    faults = config.get("faults", {})
    if not isinstance(faults, dict) or any(
            type(index) is not str or not index.isascii() or not index.isdecimal() or int(index) < 1
            or name != _FAULT for index, name in faults.items()):
        raise ValueError("Invalid StoreX fault schedule")
    official_ops = session.cli_mode(device) == "official_ops"
    obj = _device_type()(
        cell.devices[device]["asset"], {"id": device}, clock=cell.clock, seed=f"{config['seed']}:{device}",
        faults={int(index): name for index, name in faults.items()},
        official_ops=official_ops,
        **{key: config[key] for key in _CLIMATE if key in config},
    )
    transfer_ports = [port for port, binding in cell.ports.items()
                      if binding.get("device") == device and binding["asset_port"] == _PORT]
    if len(transfer_ports) != 1:
        raise ValueError(f"{device}: storage mode requires one transfer_station port")
    obj.attach(cell, session, transfer_ports[0])
    for slot in _model().SLOTS:
        port = _storage_port(obj.transfer_port, slot)
        if port in cell.ports:
            raise ValueError(f"StoreX internal port conflicts with layout port {port}")
        cell.ports[port] = cell.ports[obj.transfer_port] | {"asset_port": slot}
    if (pid := cell.occupant(obj.transfer_port)) is not None:
        obj.load_plate(cell.plate_by_id(pid))
    cell.plate_devices[device] = obj
    session.settings[device]["temperature"] = float(obj.inspect()["setpoint_c"])
    return obj


class _StorageClock:
    def __init__(self, devices):
        self.devices = tuple(devices)
        self.advancing = False

    def check_idle_hold(self, now_s):
        for obj in self.devices:
            obj.check_idle_hold(now_s)

    def _deadline(self, target):
        return min((deadline for obj in self.devices if (deadline := obj.active_deadline()) is not None),
                   default=target)

    def advance_to(self, clock, target, advance):
        if target <= clock.time_s:
            return advance(target)
        self.advancing = True
        try:
            while clock.time_s < target:
                end = min(target, self._deadline(target))
                for obj in self.devices:
                    obj.check_hold(end)
                self._advance_window(clock, end, advance)
        finally:
            self.advancing = False

    def _advance_window(self, clock, end, advance):
        watched = [(obj, plate) for obj in self.devices for plate in obj.watched_plates()]
        if watched:
            step = clock.steps["temperature"]
            tick = int(clock.time_s // step) + 1
            while (boundary := tick * step) <= end:
                if boundary > clock.time_s:
                    advance(boundary)
                    for obj, plate in watched:
                        obj.observe_plate(plate, boundary)
                tick += 1
        advance(end)
        for obj in self.devices:
            obj.settle_at_clock()

@cache
def _clock_type(parent):
    class StoreXClock(parent):
        def advance_to(self, now_s):
            scheduler_ref = _SCHEDULERS.get(self)
            scheduler = scheduler_ref() if scheduler_ref is not None else None
            if scheduler is None or scheduler.advancing:
                return super().advance_to(now_s)
            return scheduler.advance_to(self, now_s, super().advance_to)

    return StoreXClock


def _conditions(cell, devices, plate):
    ambient = cell.ambient
    for obj in devices:
        conditions = obj.plate_conditions(ambient, plate=plate)
        if conditions is not ambient:
            return conditions
    if plate.id == cell.plate.id:
        return cell.plate_conditions()
    port = cell.ports.get(cell.port_of(plate.id), {})
    device = cell.plate_devices.get(port.get("device"))
    if device is not None and device.inspect().get("plate_id") == plate.id:
        return device.plate_conditions(ambient)
    return ambient


def bind_clock(session, modes):
    """在所有站点 setup 后扩展原时钟，保留已有调度和全体设备持有的引用。"""
    cell = session.workcell
    devices = tuple(session.station_object(device) for device, mode in modes.items()
                    if cell.devices[device]["asset"] in _ASSETS and mode in ("storage", "official_ops"))
    if not devices:
        return None
    clock = cell.clock
    if clock.time_s != 0:
        raise RuntimeError("StoreX must bind the shared clock before time advances")
    for pid in cell.plate_ids():
        plate = cell.plate_by_id(pid)
        clock.track(plate, partial(_conditions, cell, devices, plate))
    scheduler = _StorageClock(devices)
    clock.__class__ = _clock_type(type(clock))
    _SCHEDULERS[clock] = ref(scheduler)
    return scheduler


def _public_state(obj):
    state = obj.inspect()
    return {key: state[key] for key in ("auto_gate_open", "slots")} | {
        "stored_since_s": obj.stored_since_map(), "transfer_port": obj.transfer_port,
        "transfer_job": obj.transfer_job_info(),
    }


public_state = _public_state


def slots():
    return _model().SLOTS


def _evaluator_state(obj):
    truth = obj.truth()
    return {"storex": {key: truth[key] for key in _TRUTH}}


def _slot_args(_device, _parameters, _plate):
    return {"slot": arg("string", "Storage slot ID, L01..L22 or R01..R22.", enum=list(_model().SLOTS))}


def _require_transfer(view, values, checks, *, action):
    slot = values["slot"]
    state = view["state"]
    if action == "store":
        if state["slots"][slot] is not None:
            reject("CommandRejected", "Storage slot is occupied", "Choose an empty storage slot")
        if state["plate_id"] is None:
            reject("CommandRejected", "Transfer station has no plate", "Move a plate to the transfer station")
    else:
        if state["slots"][slot] is None:
            reject("CommandRejected", "Storage slot is empty", "Choose an occupied storage slot")
        if state["plate_id"] is not None:
            reject("CommandRejected", "Transfer station is occupied", "Move the seated plate out first")
    now = view["devices"][view["device"]]["time_s"]
    if now is not None:
        check_projected_hold(state["stored_since_s"].values(), now + _duration(action))
    elif state["stored_since_s"]:
        checks.append("Verify that the transfer finishes within the 72 h storage hold limit.")


def check_projected_hold(stored_since, end):
    """核对已知入库时点或相对时间轴上的最低停留时间。"""
    limit = _value("max_hold_s")
    if any(since is not None and end > since + limit for since in stored_since):
        raise ValidationError("hold_s", "StoreX storage would exceed the 72 h hold limit",
                              "Complete retrieval within the hold limit")


def _start(obj, _device, values, _settings, *, action):
    obj.require_duration(_duration(action))
    return getattr(obj, action)(values["slot"], now_s=obj.clock.time_s)


def _project_location(view, action, slot):
    state = view["state"]
    pid = state["plate_id"] if action == "store" else state["slots"][slot]
    if pid is None:
        return
    transfer = state["transfer_port"]
    plates = view.get("plates", (view["plate"],))
    plate = next(plate for plate in plates if plate["id"] == pid)
    plate["port"] = _storage_port(transfer, slot) if action == "store" else transfer
    if plate is plates[0]:
        for record in view["devices"].values():
            if record["asset"] == "plate_mover":
                record["public_state"]["plate_location"] = plate["port"]
    if action == "store":
        state.update(plate_id=None, plate_seal=None)
        state["slots"][slot] = pid
    else:
        state.update(plate_id=pid, plate_seal="sealed" if plate["sealed"] else "none")
        state["slots"][slot] = None


def _preflight_location(view, values, *, action):
    state, slot = view["state"], values["slot"]
    storing = action == "store"
    if (state["slots"][slot] is None) == storing and (state["plate_id"] is not None) == storing:
        _project_location(view, action, slot)


def _project_finish(view, job, finish, *, close_gate=True):
    record, state = view["devices"][view["device"]], view["state"]
    slot = state["transfer_job"]["slot"]
    _project_location(view, job["action"], slot)
    if job["action"] == "store":
        state["stored_since_s"][slot] = finish
    else:
        state["stored_since_s"].pop(slot, None)
    job["status"] = "completed"
    if finish is not None and "started_s" in job:
        start = to_microseconds(job["started_s"])
        job.update(finished_s=finish, elapsed_s=to_seconds(to_microseconds(finish) - start))
    record["active_job"] = None
    updates = {"state": "idle", "transfer_job": None}
    if close_gate:
        updates["auto_gate_open"] = False
    state.update(updates)


project_finish = _project_finish


def _project(view, values, checks):
    record, state = view["devices"][view["device"]], view["state"]
    job = record["active_job"]
    if job is None:
        return
    slot = values["slot"]
    state["auto_gate_open"] = True
    state["transfer_job"] = {"job": job["job"], "slot": slot, "plate_id": (
        state["plate_id"] if job["action"] == "store" else state["slots"][slot])}


def _project_end(view, checks):
    record, state = view["devices"][view["device"]], view["state"]
    job = record["active_job"]
    if "storex_finished_s" in view:
        _project_finish(view, job, view["storex_finished_s"])
    else:
        job["status"] = state["state"] = "running"


def _settle(_session, _device, _job):
    # 实体和板位已在内核回调中同刻提交。此钩子登记已受理作业的 dry-run 投影。
    return None


def _move_require(state, port, _role, checks):
    if port != state["transfer_port"]:
        reject("CommandRejected", "Stored plates require retrieval to the transfer station",
               "Retrieve the plate and wait for the transfer to finish")
    if state["auto_gate_open"]:
        reject("CommandRejected", "The automatic gate is busy", "Wait for the StoreX job to finish")


def _settings(asset, _session, _device):
    model = asset.rsplit("_", 1)[-1]
    low, high = _value(f"temperature_range_{model}_c")
    spec = arg("number", "Nominal chamber temperature setpoint.", unit="°C", minimum=low, maximum=high,
               required=False)
    return {"temperature": spec | {"default": _value(f"initial_setpoint_{model}_c"), "effect": "modelled"}}


def _apply_settings(session, device, values):
    from ..devices import require_not_faulted

    obj = session.station_object(device)
    require_not_faulted(device, obj.inspect()["state"])
    obj.set_temperature(values["temperature"])


def _job_result(record, _elapsed):
    result = record.get("result")
    return {key: result[key] for key in _RESULTS} if result is not None else {}


def _action(name):
    duration = "14.1 s" if name == "store" else "16.4 s"
    return StationAction(
        name, f"{name.capitalize()} a plate using the transfer station ({duration}).",
        synchronous=False, external=True, needs_plate=False, arguments=_slot_args,
        require=partial(_require_transfer, action=name), start=partial(_start, action=name),
        project=_project, project_end=_project_end, settle=_settle, result=_job_result, returns=_RESULTS,
        preflight_project=partial(_preflight_location, action=name),
        preconditions=("Idle, a plate at the transfer station and an empty storage slot." if name == "store"
                       else "Idle, an occupied storage slot and an empty transfer station."),
    )


# 站点表导入时不读 DNA 模型。公开动作的标称时长与内核参数在运行和验收时对齐。
for _asset in _ASSETS:
    register(Station(
        _asset, layout_opt_in=True, workcell_factory=_workcell_factory, catalog_entry=partial(_catalog, _asset),
        prepare=_prepare, configure=_configure, setup=_setup, public_state=_public_state,
        evaluator_state=_evaluator_state, settings_source=partial(_settings, _asset), apply_settings=_apply_settings,
        move_require=_move_require,
        faults={_FAULT: {"description": "StoreX reported a climate alarm.",
                         "fix": "Recover the cabinet, then check the slot and transfer station."}},
        job_record=lambda obj, device, job: obj.job_result(job),
        job_end=lambda obj, device, job: obj.job_result(job)["expected_finish_s"],
        advance=lambda obj, now_s: obj.clock.advance_to(max(obj.clock.time_s, now_s)),
        actions={name: _action(name) for name in ("store", "retrieve")},
    ), mode="storage")
