"""Agent 输出的字段白名单，参照已有协议和仪器契约。

公开状态只引用名义账本、公开设备状态和本会话作业信息。
设备快照和测量记录均需逐层投影后才能放入回执或日志。
"""

from copy import deepcopy
import json

from labdojo.simulator.device_commands import DEVICE_ERRORS

from .session import clock_difference
from .stations.common import LABWARE_FIELDS, StationAction
from .units import MAX_TIME_US, to_seconds


_SPEC_FIELDS = ("type", "unit", "minimum", "maximum", "exclusive_minimum", "exclusive_maximum", "enum", "items",
                "required", "default", "description", "repetitions_minimum", "repetitions_maximum", "effect",
                # H5、H6：结构化设置（热程序、二选一表）的显示字段，现有规格没有这些键。
                "temperature", "max_rate", "hold_seconds", "repeats", "min_rate", "melt_min_increment_c", "choices")
_DEVICE_FIELDS = ("device_id", "state", "plate_id", "tray_open", "plate_seal", "lid_open", "door_open", "hood_open",
                  "counterbalance_loaded")
_READER_FIELDS = ("mode", "plate_id", "wells", "wavelength_nm", "excitation_nm", "emission_nm", "gain")
_READ_OPTIONS = ("flashes", "read_order", "pathcheck", "focal_height_mm")
_MEASUREMENT_FIELDS = ("well", "status", "absorbance_od", "fluorescence_rfu", "read_time_s", "path_length_cm")
_CAPTURE_FIELDS = ("well", "width", "height", "encoding", "rows")
_RECEIPT_FIELDS = ("ok", "request_id", "time_s", "device", "action", "job", "measurement_id",
                   "result", "parameters", "done", "budget_delta", "budget_remaining", "release_seq")


def _pick(source, keys):
    return {key: deepcopy(source[key]) for key in keys if key in source}


def public_spec(source):
    spec = _pick(source, _SPEC_FIELDS)
    if spec.get("unit") in ("s", "ms"):
        min_nonzero = "0.000001s" if spec["unit"] == "s" else "0.001ms"
        note = (f"Resolution: 1 µs (0.000001s). Minimum nonzero value: {min_nonzero}. "
                "Range is checked on the converted value.")
        base = spec.get("description")
        spec["description"] = f"{base} {note}" if base else note
    return spec


def synchronous_side_effect_fields(effects, ports):
    """验证同步动作登记的部分效果，返回合法字段名。"""
    if not isinstance(effects, dict) or effects.keys() - {"elapsed_s", "port"}:
        raise ValueError("Invalid synchronous side effect fields")
    if "elapsed_s" in effects:
        elapsed = effects["elapsed_s"]
        if type(elapsed) not in (int, float) or not 0 <= elapsed <= to_seconds(MAX_TIME_US):
            raise ValueError("Invalid synchronous side effect elapsed_s")
    if "port" in effects:
        port = effects["port"]
        if port is not None and (type(port) is not str or port not in ports):
            raise ValueError("Invalid synchronous side effect port")
    return set(effects)


def public_job(job, *, include_plate_id=False, include_commanded_speed=True, session=None):
    view = {"job": job.handle, "device": job.device, "action": job.action, "status": job.status,
            "started_s": to_seconds(job.started_at), "expected_finish_s": to_seconds(job.planned_at)}
    if job.ended_at is not None:
        view.update(finished_s=to_seconds(job.ended_at))
        if "elapsed_s" in job.record:
            view["elapsed_s"] = clock_difference(job.ended_at, job.started_at)
    if job.measurement:
        view["measurement_id"] = job.handle
    if job.status == "failed" and (job.record.get("error") in DEVICE_ERRORS
                                   or (job.faults and job.record.get("error") in job.faults)):
        # H9：外部作业的故障 ID 也可以来自本设备登记的故障表（job.faults，其他作业为 None）。
        view["error_id"] = job.record["error"]
    if include_commanded_speed and job.commanded_speed_rpm is not None:
        view["commanded_speed_rpm"] = job.commanded_speed_rpm
    if include_plate_id:
        view.update(_pick(job.record, ("plate_id",)))
    if (session is not None and job.status == "running"
            and isinstance(job.spec, StationAction) and job.spec.job_status is not None):
        extra = job.spec.job_status(session, job)
        if extra:
            view.update(extra)
    return view


def public_result(job, *, defer_progress=False, session=None):
    view = public_job(job)
    if isinstance(job.spec, StationAction):
        if job.spec.result is not None:
            elapsed = clock_difference(job.ended_at, job.started_at) if job.ended_at is not None else None
            view.update(job.spec.result(deepcopy(job.record), elapsed))
            if defer_progress and job.progress_count and job.released_seq is None:
                view.pop(job.spec.progress_result)
        if session is not None and job.spec.result_extra is not None:
            extra = job.spec.result_extra(session, job)
            if extra:
                view.update(extra)
    elif job.action in ("read_absorbance", "read_fluorescence"):
        view.update(_pick(job.record, _READER_FIELDS))
        if "options" in job.record:
            view["options"] = _pick(job.record["options"], _READ_OPTIONS)
        if "measurements" in job.record:
            view["measurements"] = [_pick(row, _MEASUREMENT_FIELDS) for row in job.record["measurements"]]
    elif job.action == "capture":
        view.update(_pick(job.record.get("result", {}), _CAPTURE_FIELDS))
    elif job.action == "shake" and "shaken_s" in job.record.get("result", {}):
        view["shaken_s"] = clock_difference(job.ended_at, job.started_at)
    return view


def public_accept(job):
    """call 受理作业时的回执：作业视图加适配器声明的受理字段。"""
    view = public_job(job)
    if isinstance(job.spec, StationAction) and job.spec.accept is not None:
        view.update(job.spec.accept(deepcopy(job.record)))
    return view


def public_device(session, device):
    cell = session.workcell
    asset = cell.devices[device]["asset"]
    obj = session.device_object(device)
    station = session.station(device)
    hook = station.public_state if station is not None else None
    if obj is not None:
        state = _pick(obj.inspect(), _DEVICE_FIELDS)
    elif asset == "liquid_handler":
        state = {"state": "idle", "tip_mounted": cell.tip is not None}
        if getattr(session, "staged_transfer", False):
            executor = cell.transfer_execution
            state["pending_dispense"] = deepcopy(executor.inspect()) if executor is not None else None
    elif hook is not None:
        # 没有内核设备对象的登记资产：公开状态全部由适配器给出，缺省 idle。
        state = {"state": "idle"}
    else:
        state = {"state": "faulted" if cell.transfer_failed else "idle", "plate_location": cell.location}
    if hook is not None:
        state.update(deepcopy(hook(session.station_object(device))))
    active = session.active_job(device)
    result = {"device": device, "asset": asset, "time_s": session.time_s, "state": state["state"],
              "public_state": state, "settings": deepcopy(session.settings[device]),
              "active_job": (public_job(active, include_commanded_speed=session.exposes_shaker_commanded_speed(),
                                        session=session)
                             if active else None),
              "jobs": [job.handle for job in session.jobs.values() if job.device == device]}
    if obj is not None and "orbit_diameter_mm" in obj.parameters:
        result["hardware"] = {"orbit_diameter_mm": obj.parameters["orbit_diameter_mm"]}
    return result


def labware_devices(session):
    """H12：登记了 labware 钩子的设备，排好序。没有则为空列表。"""
    return [device for device in sorted(session.workcell.devices)
            if (station := session.station(device)) is not None and station.labware is not None]


def public_labware(session):
    """H12：全部声明设备的载具公开清单。每条只留 LABWARE_FIELDS，内容相同的记录只列一次。"""
    records = {}
    for device in labware_devices(session):
        for item in session.station(device).labware(session.station_object(device)):
            record = {key: deepcopy(item[key]) for key in LABWARE_FIELDS if key in item}
            records.setdefault(json.dumps(record, sort_keys=True, ensure_ascii=False), record)
    return sorted(records.values(), key=lambda record: (str(record.get("id")), str(record.get("device")),
                                                         str(record.get("position"))))


def public_plate(session, plate_id=None):
    cell = session.workcell
    pid = cell.plate.id if plate_id is None else plate_id
    plate = cell.plate_by_id(pid)
    view = {"id": pid, "format": plate.format, "port": cell.port_of(pid),
            "sealed": plate.seal != "none", "well_volume_ul": cell.public_well_volumes_of(pid),
            "well_capacity_ul": plate.well_capacity_ul}
    if session.multi_plate and pid in session.same_consumable_as:
        view["same_consumable_as"] = session.same_consumable_as[pid]
    return view


def device_plate(device, snapshot, *, asset_port=None):
    """Return the plate at a device port, falling back to the primary plate."""
    primary = snapshot["plate"]
    if "plates" not in snapshot:
        return primary
    ports = snapshot["ports"]
    candidates = []
    for plate in snapshot["plates"]:
        port = ports.get(plate["port"], {})
        if port.get("device") == device and (asset_port is None or port.get("asset_port") == asset_port):
            candidates.append(plate)
    seated_id = snapshot["devices"][device]["public_state"].get("plate_id")
    return next((plate for plate in candidates if plate["id"] == seated_id),
                candidates[0] if candidates else primary)


def port_occupant(plates, port):
    return next((plate["id"] for plate in plates if plate["port"] == port), None)


def public_inventory(session):
    return {name: {"volume_ul": volume} for name, volume in sorted(session.workcell.stock_volumes.items())}


def secondary_ports(session):
    cell = session.workcell
    return {port_id for port_id, port in cell.ports.items()
            if (port.get("device"), port.get("asset_port")) in cell.seat_methods}


def enclosed_secondary_ports(session):
    cell = session.workcell
    enclosed = set()
    for port_id in secondary_ports(session):
        owner = cell.ports[port_id].get("device")
        station = session.station(owner) if owner is not None else None
        if station is not None and station.secondary_seat_requires_access:
            enclosed.add(port_id)
    return enclosed


def station_inputs(session):
    """配置来源仅供适配器视图使用，独立于对外公开快照和命令目录。"""
    return {"registrations": {device: session.station(device) for device in session.workcell.devices},
            "routes": [_pick(route, ("source", "target", "mover", "duration_s"))
                       for _, route in sorted(session.workcell.routes.items())],
            "parameters": session.station_parameters(),
            "secondary_ports": secondary_ports(session),
            "enclosed_secondary_ports": enclosed_secondary_ports(session),
            # H8：测量是否已通过 result、含读数的 cancel 或批次回执交给 agent。
            "released": {job.handle: job.released_seq is not None for job in session.jobs.values()},
            "well_transfer": (getattr(session.workcell, "allows_well_transfer", True) is not False
                              and not getattr(session, "staged_transfer", False)),
            "multi_plate_transfer": session.multi_plate_transfer_devices()}


def pending_settlements(session):
    """dry-run 用：已受理、尚未结束且会由 settle 写名义效果的登记作业，{句柄: 受理时的 values 和 settings}。

    两项都是 agent 受理时自己给的规范化入参和当时的设置副本，与 settle 看到的 job["values"]、
    job["settings"] 相同。只交给 dryrun.simulate，不进公开快照、回执或日志，不含读数和隐藏配置。
    """
    return {job.handle: {"values": deepcopy(job.values), "settings": deepcopy(job.settings)}
            for job in session.jobs.values()
            if job.status == "running" and isinstance(job.spec, StationAction)
            and job.spec.settle is not None and job.spec.project is not None}


def station_view(device, snapshot, inputs):
    """从当前快照或名义投影构造同形的适配器视图。"""
    devices = snapshot["devices"]
    record = devices[device]
    view = {"device": device, "asset": record["asset"], "state": record["public_state"],
            "settings": record["settings"], "plate": snapshot["plate"], "inventory": snapshot["inventory"],
            "devices": devices, "ports": deepcopy(snapshot["ports"]), "routes": deepcopy(inputs["routes"]),
            "parameters": deepcopy(inputs["parameters"][device])}
    if "plates" in snapshot:
        view["plate"] = device_plate(device, snapshot)
        view["plates"] = snapshot["plates"]
    registration = inputs["registrations"].get(device)
    if registration is not None and registration.view_jobs:
        # H8：声明 view_jobs 的登记看到本会话全部作业的公开状态和测量释放情况。
        released = inputs.get("released", {})
        view["jobs"] = {handle: {"device": job["device"], "action": job["action"], "status": job["status"],
                                 "released": released.get(handle, False)}
                        for handle, job in snapshot["jobs"].items()}
    if inputs.get("well_transfer", True) is False:
        view["well_transfer"] = False
    return view


def public_snapshot(session, *, include_command_specs=False):
    """独立的公开快照，仅使用公开状态。对外使用 Session.public_snapshot() 持锁。"""
    cell = session.workcell
    snapshot = {"time_s": session.time_s, "sealed": session.sealed, "plate": public_plate(session),
            "inventory": public_inventory(session), "budget_remaining": session.remaining(),
            "pricing": dict(session.pricing),
            "jobs": {job.handle: public_job(job, include_commanded_speed=session.exposes_shaker_commanded_speed())
                     for job in session.jobs.values()},
            "devices": {device: public_device(session, device) for device in sorted(cell.devices)},
            "ports": {name: _pick(port, ("device", "asset_port", "accepts", "capacity"))
                      for name, port in sorted(cell.ports.items())},
            "routes": [{"from": source, "to": target, "device": route["mover"]}
                       for (source, target), route in sorted(cell.routes.items())]}
    if session.multi_plate:
        snapshot["plates"] = [snapshot["plate"], *(public_plate(session, pid) for pid in cell.plate_ids()[1:])]
    if include_command_specs:
        from . import devices

        snapshot["command_specs"] = {
            name: {
                "bounds": _pick(devices.device_parameters(session, name), ("min_transfer_ul", "tip_capacity_ul")),
                "destinations": devices.destinations(session, name),
                "optics": devices.public_optics(session, name),
                **({"plate_optics": {pid: devices.public_optics(session, name, plate_id=pid)
                                    for pid in cell.plate_ids()}} if session.multi_plate else {}),
                "move_access": devices.move_access(session, name),
                "recoverable": devices.recoverable(session, name),
                "station_recovery": devices.station_recovery(session, name) is not None,
                "station_actions": devices.station_action_names(session, name),
                # H11、H12：只供 dry-run 规范化和推演用，不进公开快照。
                "forwards_settings": devices.forwards_settings(session, name),
                "labware": name in labware_devices(session),
                "state_fields": devices.state_fields(session, name),
                "sealed_fix": devices.sealed_fix(session),
                "cancel": sorted(verb for verb, action in devices.actions(session, name).items()
                                 if action.cancel is not None),
                "settings": {key: public_spec(spec) for key, spec in devices.settings_spec(session, name).items()},
                "specifications": devices.device_specifications(session, name),
                "check_specs": devices.check_specs(session, name),
                "actions": {verb: {key: public_spec(spec) for key, spec in
                                   devices.argument_specs(session, name, action).items()}
                            for verb, action in devices.actions(session, name).items()},
            } for name in cell.devices
        }
    return snapshot


def public_request(command, arguments):
    """入口规范化后只传入公开参数。失败的原始输入在评估方日志单独标记。"""
    return {"command": command, "arguments": deepcopy(arguments)}


def public_log(entries, limits):
    """日志来源和内部计数占位保留在评估方记录。"""
    rows = deepcopy(entries)
    for row in rows:
        row["source"].pop("interface", None)
        if "budget_remaining" in row:
            row["budget_remaining"] = _pick(row["budget_remaining"], limits)
        if "budget_delta" in row and "batches" not in limits:
            row["budget_delta"].pop("batches", None)
    return rows


def public_receipt(data):
    result = _pick(data, _RECEIPT_FIELDS)
    if not data["ok"]:
        result.update(error=_pick(data["error"], ("class", "error_id", "parameter", "fix", "message")),
                      side_effects=deepcopy(data["side_effects"]), state_after=deepcopy(data["state_after"]))
    return result
