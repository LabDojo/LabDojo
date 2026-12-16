"""五台试点设备的单动作适配。

动作要求板已在设备端口。显式搬板使用 Workcell.move_plate，
保留内核负责的门盖和托盘动作，目标读板仪的托盘在装板后关闭。
阶段 2 的设备经 stations 注册表接入：资产在注册表里就按 StationAction 分发。
场景带 access = "explicit" 时，搬板前检查两端设备的门盖，搬完后恢复成开着。
没有这个开关的场景走上面的试点路径。

Core 持有会话锁时调用本模块。公开参数校验在扣批前进行。设备拒绝
计动作尝试费，搬板另计搬运，读板与成像另计读数。同步动作在执行
前核对时间预算。移液按内核已完成笔数与已取枪头结算名义资源。
set 和 cancel 遵循场景的动作定价。恢复在检查设备状态前扣尝试费。
物理设备在锁内检查和占用，异步作业的设备占用延续到作业终态。
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite

from labdojo.simulator import lineage, liquid_model, pipetting
from labdojo.simulator.absorbance_reader import READ_OPTIONS, WELL_ID, Well
from labdojo.simulator.arm_motion import MotionBlocked
from labdojo.simulator.device_commands import (
    DEFINED_ERRORS, DEVICE_ERRORS, KNOB_FIELDS, M2_KNOBS, READER_OPTION_SETTINGS, START_COMMANDS,
    DefinedExecutionError, ValidationError, arg,
)
from labdojo.simulator.plate_devices import InertBeadSplashRisk, splash_threshold_rpm
from labdojo.simulator.transfer_execution import DispenseInterrupted

from . import move_checks, visibility
from .errors import EXECUTION_REJECTIONS, StationFault, UnsupportedAction
from .move_checks import (
    charge_rejected_attempt as _charge_rejected_attempt,
    require_mover_ready, require_not_faulted, require_unoccupied, validate_move_destination,
)
from .stations import common as station_common
from .stations import single_channel_multi_plate
from .stations.common import StationAction
from .device_describe import (
    _ACTION_OPTIONS,
    _ERROR_HELP,
    _GENERIC_FAULTS,
    _GENERIC_RETURNS,
    _describe,
    _describe_available,
)
from .device_guards import (
    ALLOWED_ADDED_SPEC_FIELDS,
    NATIVE_KIND,
    STRUCTURED_KINDS,
    WELL_TRANSFER_UNAVAILABLE,
    _LOWER_BOUNDS,
    _UPPER_BOUNDS,
    _compatible_ports,
    _fault,
    _reader_options,
    _reject,
    _require_idle,
    _require_lineage_shake_safe,
    _require_no_running_job,
    _resolve_action_specs,
    _resolve_specs,
    _station_specs,
    _transfer_dispenses,
    _validate_bound,
    argument_specs,
    blocks_while_running,
    check_specs,
    check_tightened_specs,
    destinations,
    device_specifications,
    explicit_tray,
    job_failure,
    move_access,
    nominal_dispenses,
    port_names,
    public_optics,
    reference_value,
    require_cancel_ready,
    require_plate,
    require_primary_transfer,
    require_reader_ready,
    require_recovery_ready,
    require_transfer_ready,
    sealed_fix,
    settings_spec,
    station_action_names,
    validate_device_bounds,
    validate_pre_wetting,
    validate_public_call,
    validate_public_optics,
    validate_transfer_flows,
    well_transfer_allowed,
)


@dataclass(frozen=True)
class Action:
    name: str
    kernel_action: str
    description: str
    synchronous: bool
    category: str
    measurement: bool = False
    cancel: str | None = None
    partial: str | None = None


_ACTION_NAMES = {
    "liquid_handler": ("transfer",),
    "plate_mover": ("move",),
    "absorbance_reader": ("read_absorbance", "read_fluorescence"),
    "rgb_imager": ("capture",),
    "plate_shaker": ("shake",),
}
_CATEGORY = {"move": "moves", "capture": "reads", "read_absorbance": "reads", "read_fluorescence": "reads"}
# 试点作业的登记：启动函数和部分效果字段。停止方法取 START_COMMANDS 的 cancel。
_PILOT_STARTS = {
    "capture": lambda device_obj, values: device_obj.start_capture(values["well"]),
    "shake": lambda device_obj, values: device_obj.shake(values["speed"], values["duration"]),
}
_PILOT_PARTIAL = {"shake": "shaken_s"}


def _starts(asset, station=None):
    if station is not None and station.reader_kernel == "absorbance_reader":
        asset = "absorbance_reader"
    return {name: START_COMMANDS[asset][name] for name in _ACTION_NAMES.get(asset, ())}


def _station(session, device):
    return session.station(device)


def actions(session, device):
    asset = session.workcell.devices[device]["asset"]
    station = _station(session, device)
    result = {}
    for kernel_name, start in _starts(asset, station).items():
        name = "move_plate" if kernel_name == "move" else kernel_name
        category = _CATEGORY.get(kernel_name, "actions")
        result[name] = Action(name, start.action, start.description, start.synchronous, category,
                              category == "reads", start.cancel, _PILOT_PARTIAL.get(kernel_name))
    if asset == "liquid_handler" and getattr(session, "staged_transfer", False):
        result["resume_dispense"] = Action(
            "resume_dispense",
            "resume_dispense",
            "dispense from the interrupted transfer's loaded tip",
            True,
            "actions",
        )
        result["discard_loaded_tip"] = Action(
            "discard_loaded_tip",
            "discard_loaded_tip",
            "discard the interrupted transfer's loaded tip and contents",
            True,
            "actions",
        )
    if station is not None:
        result.update(station.actions)
    return result


def device_id(session, name):
    if name not in session.workcell.devices:
        raise ValidationError("device", "Unknown device", "use a device ID from list --kind devices")
    return name


def action_spec(session, device, name):
    options = actions(session, device)
    if name not in options:
        fix = f"use one of {', '.join(options)}" if options else "This device is query-only. Use describe, read or list."
        raise UnsupportedAction("Device action is unsupported", fix)
    return options[name]


def device_parameters(session, device):
    obj = session.device_object(device)
    return obj.parameters if obj is not None else session.workcell.devices[device]["parameters"]


# H5：结构化入参和设置类型。命令行的字符串值按 JSON 解析，dry-run 规范化用完整规格校验。
# H11：调用层原生类型。字符串按 JSON 解析，不经 check_value，取值由 validate 或 apply_settings 交给调用层校验。


def station_view(session, device):
    """适配器互锁能看到的公开视图。字段说明见 stations/common.py。"""
    return visibility.station_view(device, visibility.public_snapshot(session), visibility.station_inputs(session))


# H6：settings_specs 允许新增的字段白名单。前六项是热程序显示字段，allow_melt 是唯一允许的语义字段
# （使热程序接受 melt 键，与旧仪器层 device_commands.py 一致）。


def _confirmed_move_port(session, source, target, plate_id=None):
    cell = session.workcell
    pid = cell.plate.id if plate_id is None else plate_id
    seated = []
    passive = []
    secondary = visibility.secondary_ports(session)
    for port in (source, target):
        obj = session.device_object(cell.ports[port].get("device"))
        # inspect 用 plate_id 报告主座，次级座仅可通过公开的 secondary_plate_id 确认。
        if port in secondary:
            if obj is not None and obj.inspect().get("secondary_plate_id") == pid:
                seated.append(port)
            continue
        if obj is None:
            passive.append(port)
        elif obj.inspect().get("plate_id") == pid:
            seated.append(port)
    if len(seated) == 1:
        return seated[0]
    # 内核会先写目的端口，再装板。只有被动端口能单凭内核板位确认。
    position = cell.port_of(pid)
    if not seated and position in passive:
        return position
    return None


def _retain_confirmed_port(session, source, target, pid):
    cell = session.workcell
    port = _confirmed_move_port(session, source, target, pid)
    if pid == cell.plate.id:
        cell.location = port
    else:
        cell.extra_locations[pid] = port
    return port


def _move(session, device, values):
    cell = session.workcell
    pid = values["plate"] if session.multi_plate else cell.plate.id
    source = cell.port_of(pid)
    target = values["to"]
    ends = (source, target)
    secondary = visibility.secondary_ports(session)
    enclosed_secondary = visibility.enclosed_secondary_ports(session)
    primary_ends = tuple(end for end in ends if end not in secondary)
    access_ends = tuple(end for end in ends if end not in secondary or end in enclosed_secondary)
    explicit_access = session.access == "explicit"
    if explicit_access:
        require_mover_ready(cell.transfer_failed)
    costs = {"actions": 1, "moves": 1}
    with _charge_rejected_attempt(session, costs):
        if job := session.active_job():
            require_unoccupied(job.handle, moving=True)
        if not explicit_access:
            require_mover_ready(cell.transfer_failed)
        if session.multi_plate:
            move_checks.require_free_target(cell.occupant(target), target, pid)
        move_checks.require_endpoints_idle(cell.ports, ends, lambda owner: _require_idle(session, owner))
        try:
            route = cell.plan_transfer(source, target)
        except MotionBlocked:
            raise DefinedExecutionError("CommandRejected", "The arm cannot complete that route",
                                        "inspect the plate position and choose an available route") from None
        # 显式场景：两端设备的门盖必须已由 agent 打开（封闭腔体次级座同主座一并校验）。
        explicit = {owner: _station(session, owner) for owner in move_checks.endpoint_owners(cell.ports, access_ends)
                    if move_access(session, owner) is not None}

        def public_state(owner):
            return visibility.public_device(session, owner)["public_state"]

        guarded = station_common.before_move(session, explicit, access_ends, public_state)
        # H13：端点设备登记的搬板互锁，在门盖检查之后、内核搬板之前。
        registrations = {owner: _station(session, owner) for owner in move_checks.endpoint_owners(cell.ports, ends)}
        station_common.require_move_endpoints(cell.ports, ends, registrations, public_state, [])
    move_checks.charge_timed_attempt(session, costs, route["duration_s"])
    try:
        with session.synchronous_clock():
            _consume(cell.move_plate(target, plate_id=pid) if session.multi_plate else cell.move_plate(target))
        if not cell.transfer_failed:
            # 内核搬完会关上两端的门盖。显式场景里恢复成开着，由 agent 自己关。
            station_common.after_move(session, guarded)
            # The pilot finishes the reader tray handoff here.
            target_owner = cell.ports[target].get("device")
            if target in primary_ends and target_owner not in explicit:
                target_reader = cell.readers.get(target_owner)
                if target_reader is not None and target_reader.inspect()["tray_open"]:
                    target_reader.close_tray()
    except Exception as error:
        if not explicit_access:
            raise
        cell.transfer_failed = True
        port = _retain_confirmed_port(session, source, target, pid)
        cell.transfer = None
        position = (f"The plate is confirmed at {port}." if port is not None
                    else "The plate position could not be confirmed.")
        raise DefinedExecutionError(
            "placement_failed", f"The plate handoff was interrupted. {position} The workcell has stopped moving plates.",
            "use list --kind plates and read the handoff devices",
        ) from error
    if cell.transfer_failed:
        if explicit_access:
            _retain_confirmed_port(session, source, target, pid)
        raise _fault("placement_failed")
    return {"plate": pid, "port": cell.port_of(pid)}


def _transfer_duration(session, dispenses):
    # The kernel uses commanded knobs and a fixed tip-change duration. Evaluate
    # the same timing model on a reference sample with no true volume input.
    reference = (liquid_model.IDEAL if getattr(session, "staged_transfer", False)
                 else pipetting.with_pipetting(liquid_model.IDEAL))
    tip = liquid_model.Tip()
    elapsed = 0.0
    for dispense, knobs in dispenses:
        prediction = liquid_model.transfer(liquid_model.Reservoir(0, "water"), Well(0, 0), tip,
                                           dispense["volume_ul"], knobs, reference,
                                           well_area_mm2=session.workcell.plate.well_area_mm2,
                                           event_key="cli_nominal_timing")
        elapsed += prediction.elapsed_s
    return elapsed


def _consume(generator):
    for _ in generator:
        pass


def _transfer(session, device, values):
    if session.multi_plate_transfer_enabled(device):
        return single_channel_multi_plate.execute_transfer(session, device, values)
    cell = session.workcell
    count = len(values["targets"])
    attempt = {"actions": count if session.pricing["transfer_actions"] == "dispense" else 1}
    with _charge_rejected_attempt(session, attempt):
        primary = visibility.public_plate(session)
        if session.multi_plate:
            snapshot = visibility.public_snapshot(session)
            require_primary_transfer(primary, visibility.device_plate(device, snapshot, asset_port="destination"))
        port = require_transfer_ready(cell.ports, device, primary,
                                      tip_mounted=cell.tip is not None, tip=values["tip"], fix=sealed_fix(session),
                                      source=values["source"], well_transfer=well_transfer_allowed(session))
    dispenses = list(_transfer_dispenses(session, device, values))
    tips = int(values["tip"] == "new")
    inventory = count if "stock" in dispenses[0][0] else 0
    session.require_budget({"tips": tips, "inventory": inventory})
    session.require_kernel_duration(_transfer_duration(session, dispenses))
    # Actions count admitted attempts. Nominal stock and physical tips count effects
    # that actually reached the kernel ledgers.
    session.charge(attempt)
    tips_before = cell.tips_used
    transfers_before = cell.transfer_count
    try:
        with session.synchronous_clock():
            _consume(cell.pipette({"action": "pipette", "port": port,
                                  "dispenses": [dispense for dispense, _ in dispenses]}))
    except DispenseInterrupted as error:
        if not getattr(session, "staged_transfer", False):
            raise
        raise StationFault(
            "dispense_interrupted",
            str(error),
            f"inspect read {device}, then call {device} resume_dispense or discard_loaded_tip",
        ) from None
    except ValueError as error:
        if not getattr(session, "staged_transfer", False):
            raise
        raise DefinedExecutionError("CommandRejected", str(error), f"inspect read {device} and plate state") from None
    finally:
        session.charge({"tips": cell.tips_used - tips_before,
                        "inventory": cell.transfer_count - transfers_before if inventory else 0})
    return {"transfers": count, "tip_mounted": cell.tip is not None}


def _resume_dispense(session, device):
    cell = session.workcell
    executor = cell.transfer_execution
    attempt = {"actions": 1}
    with _charge_rejected_attempt(session, attempt):
        if executor is None or executor.pending is None:
            _reject("CommandRejected", "No interrupted dispense", f"inspect read {device} before resuming")
        require_plate(cell.ports, device, visibility.public_plate(session), {}, asset_port="destination")
    session.require_kernel_duration(executor.pending.dispense_s)
    session.charge(attempt)
    try:
        with session.synchronous_clock():
            _consume(cell.execute_steps([{"action": "resume_dispense"}]))
    except ValueError as error:
        raise DefinedExecutionError(
            "CommandRejected", str(error), f"call {device} discard_loaded_tip"
        ) from None
    return {
        "transfers": 1,
        "tip_mounted": cell.tip is not None,
        "pending_dispense": deepcopy(executor.inspect()),
    }


def _discard_loaded_tip(session, device):
    cell = session.workcell
    executor = cell.transfer_execution
    attempt = {"actions": 1}
    with _charge_rejected_attempt(session, attempt):
        if executor is None or executor.pending is None:
            _reject("CommandRejected", "No interrupted dispense", f"inspect read {device} before discarding")
    session.charge(attempt)
    with session.synchronous_clock():
        _consume(cell.execute_steps([{"action": "discard_loaded_tip"}]))
    return {
        "tip_mounted": cell.tip is not None,
        "pending_dispense": deepcopy(executor.inspect()),
    }


def _reader_generator(session, device, action, values, port):
    from labdojo.simulator.time_window_devices import fork_read_sample

    cell = session.workcell
    reader = cell.readers[device]
    original = cell.plate_by_id(cell.occupant(port)) if session.multi_plate else cell.plate
    options = _reader_options(session, device, action.name, values)
    step = {"port": port, "wells": values["wells"], **options}
    if action.name == "read_absorbance":
        step["wavelength_nm"] = values["wavelength"]
        generator = cell.read_absorbance(step)
    else:
        step.update(excitation_nm=values["excitation_wavelength"], emission_nm=values["emission_wavelength"],
                    gain=session.settings[device]["gain"])
        generator = cell.read_fluorescence(step)

    def isolate_read_clock():
        # The reader computes a completed sweep in one pass. Fork its sample clock
        # at start so midpoint samples can still be read after intermediate waits
        # have settled the authoritative plate past those midpoints.
        wavelength = step.get("wavelength_nm")
        if original is cell.plate:
            clock, plate = fork_read_sample(cell, wavelength)
        else:
            memo = {id(cell): cell}
            if wavelength is not None and not original.has_dye_optics(wavelength):
                blank = replace(original, wells=deepcopy(original.wells), dye_spectrum="",
                                extinction_per_mM_cm=original.extinction_per_mM_cm | {str(wavelength): 0.0})
                memo.update({id(original): blank, id(original.wells): blank.wells})
            clock, plate = deepcopy((cell.clock, original), memo)
        reader.replace_plate(plate)
        reader.clock = clock

        def restore():
            reader.replace_plate(original)
            reader.clock = cell.clock

        return restore

    return generator, isolate_read_clock


def _start(session, device, action, values):
    cell = session.workcell
    obj = session.device_object(device)
    state = obj.inspect()
    # reserve 为 None 是原有口径：先扣尝试费再检查。声明了 charges 的动作先核对额度，
    # 拒绝时扣尝试费，通过全部互锁后核对预留量，再一并扣除。
    reserve = None
    if isinstance(action, StationAction):
        attempt, reserve = action.admission(values, session.pricing)
    else:
        attempt = {"actions": 1, **({"reads": 1} if action.measurement else {})}
    if reserve is None:
        session.charge(attempt)
    else:
        session.require_budget(attempt)
    isolate_read_clock = None
    staged_shake = False
    try:
        asset_port = "tray" if device in cell.readers else None
        plate = (visibility.device_plate(device, visibility.public_snapshot(session), asset_port=asset_port)
                 if session.multi_plate else visibility.public_plate(session))
        port = require_plate(cell.ports, device, plate, state, asset_port=asset_port)
        _require_idle(session, device)
        if device in cell.readers:
            require_reader_ready(device, action.name, state, session.settings[device],
                                 explicit_tray=explicit_tray(station_action_names(session, device)))
            if state.get("official_ops", {}).get("standby"):
                raise StationFault("DeviceInStandby", f"{device} is in standby",
                                   "call self_test_optics to wake from standby")
            generator, isolate_read_clock = _reader_generator(session, device, action, values, port)
            duration = None  # The kernel derives the read time from the wells and options.
        else:
            step = {"port": port, "action": action.kernel_action}
            staged_shake = (getattr(session, "staged_transfer", False)
                            and cell.devices[device]["asset"] == "plate_shaker"
                            and action.name == "shake")
            if isinstance(action, StationAction):
                if action.require is not None:
                    action.require(station_view(session, device), values, [])
                # None 表示时长由内核决定。
                duration = (session.access_duration_s(device) if action.duration is station_common.access_duration
                            else action.duration(values) if action.duration is not None else None)
                settings = deepcopy(session.settings[device])

                def start(device_obj):
                    return action.start(device_obj, values, settings)
            else:
                # A device parameter fixes the exposure. Parsing already quantized
                # a commanded duration to whole microseconds.
                duration = None if action.name == "capture" else values["duration"]
                if staged_shake:
                    step["speed_rpm"] = values["speed"]

                def start(device_obj):
                    return _PILOT_STARTS[action.name](device_obj, values)
            if not staged_shake and action.kernel_action in ("shake_plate", "heated_shake"):
                _require_lineage_shake_safe(session, obj, port, values)
            generator = (cell.native_lineage_shake(step, start) if staged_shake
                         else cell.device_job(step, action.kernel_action, start))
    except EXECUTION_REJECTIONS:
        if reserve is not None:
            session.charge(attempt)
        raise
    if reserve is not None:
        session.charge(station_common.combined(attempt, reserve))
    restore = isolate_read_clock() if isolate_read_clock is not None else None
    registered = False
    try:
        for event, record in generator:
            if "job_id" in event:
                kernel_id = event["job_id"]
                pending = record if record is not None else obj.job_result(kernel_id)
                job = session.register_job(device, action.name, action.measurement, generator, pending, kernel_id,
                                           duration, restore, spec=action, values=values,
                                           settings=session.settings[device])
                registered = True
                restore = None  # Job owns cleanup once registered.
                if pending["status"] != "running" or job.due_at <= session.exact_time():
                    session.finish(job)
                    if job.status == "failed":
                        raise job_failure(job)
                return job
        raise RuntimeError("No job start event")
    except ValueError as error:
        if restore is not None:
            restore()
        generator.close()
        if not registered and isinstance(error, InertBeadSplashRisk):
            raise DefinedExecutionError("CommandRejected", str(error), "retry at a lower shaker speed") from None
        if not registered and staged_shake:
            raise DefinedExecutionError(
                "CommandRejected",
                str(error),
                "seal the plate or shake at a lower speed",
            ) from None
        raise
    except Exception:
        if restore is not None:
            restore()
        generator.close()
        raise


def _start_external(session, device, action, values):
    """H9：调用层上的作业。检查顺序和扣费口径见 stations/common.py 的 external。"""
    attempt, reserve = action.admission(values, session.pricing)
    if reserve is None:
        session.charge(attempt)
    else:
        session.require_budget(attempt)
    try:
        view = station_view(session, device)
        _require_no_running_job(session, device)
        require_not_faulted(device, view["state"]["state"])
        if action.require is not None:
            action.require(view, values, [])
        if reserve is not None:
            # 调用层的启动会改状态，生效量在启动前核对。
            session.require_budget(station_common.combined(attempt, reserve))
        settings = deepcopy(session.settings[device])
        kernel_id = action.start(session.station_object(device), device, values, settings)
    except EXECUTION_REJECTIONS:
        if reserve is not None:
            session.charge(attempt)
        raise
    if reserve is not None:
        session.charge(station_common.combined(attempt, reserve))
    job = session.register_external_job(device, action, kernel_id, values=values, settings=settings)
    # 新作业可能改变同一调用层上其他作业的结束点，也可能在受理时就已结束。
    session.refresh_external_jobs(exclude=job.handle)
    if job.status == "failed":
        raise job_failure(job)
    return job


def refresh_after(session, device):
    """H9：本设备登记了 job_end（调用层设备）时，动作之后重算外部作业的到期点。"""
    station = _station(session, device)
    if station is not None and station.job_end is not None:
        session.refresh_external_jobs()


def call_device(session, device, name, values):
    action = action_spec(session, device, name)
    # 注册表里的动作优先，同名时替换试点实现。
    if isinstance(action, StationAction):
        if action.synchronous:
            return _station_call(session, device, action, values)
        if action.external:
            return _start_external(session, device, action, values)
        return _start(session, device, action, values)
    if name == "move_plate":
        return _move(session, device, values)
    if name == "transfer":
        return _transfer(session, device, values)
    if name == "resume_dispense":
        return _resume_dispense(session, device)
    if name == "discard_loaded_tip":
        return _discard_loaded_tip(session, device)
    return _start(session, device, action, values)


def _station_call(session, device, action, values):
    """注册表里的同步动作。拒绝扣 1 次尝试费，检查顺序同作业动作。"""
    cell = session.workcell
    view = station_view(session, device)
    # reserve 只在动作声明了 charges 时不为 None：互锁通过后预检，生效量由 apply 自己扣。
    costs, reserve = action.admission(values, session.pricing, view)
    if action.time_budget_first:
        session.require_budget(costs)
        _admit_station_timing(session, action, view, values)
    with _charge_rejected_attempt(session, costs):
        if action.needs_plate:
            require_plate(cell.ports, device, view["plate"], view["state"])
        if blocks_while_running(action):
            _require_no_running_job(session, device)
        if not action.allow_faulted:
            require_not_faulted(device, view["state"]["state"])
        if action.require is not None:
            action.require(view, values, [])
    if reserve is not None:
        session.require_budget(station_common.combined(costs, reserve))
    duration = (session.access_duration_s(device) if action.duration is station_common.access_duration
                else action.duration(values) if action.duration is not None else None) or 0.0
    if action.timing is not None and not action.time_budget_first:
        _admit_station_timing(session, action, view, values)
    elif action.nominal_duration is not None:
        move_checks.require_kernel_time(session, action.nominal_duration(values), parameter="time_s")
    elif duration:
        session.require_time_target(session.wait_target(duration))
    session.charge(costs)
    result = None
    if action.timing is not None:
        with session.station_clock():
            result = action.apply(session, device, values)
    elif action.apply is not None:
        result = action.apply(session, device, values)
    else:
        _consume(cell.device_command({"device": device, "command": action.kernel_action or action.name}))
    refresh_after(session, device)
    if duration:
        session.advance_to(session.wait_target(duration))
    if result is not None:
        return result
    state = visibility.public_device(session, device)["public_state"]
    return {key: state[key] for key in action.returns_state}


def _admit_station_timing(session, action, view, values):
    _, duration = station_common.timing_values(action.timing(view, values))
    if duration is not None:
        move_checks.require_kernel_time(session, duration, parameter="time_s")


def state_fields(session, device):
    """适配器 public_state 钩子给出的字段名，read DEVICE FIELD 额外接受它们。"""
    station = _station(session, device)
    if station is None or station.public_state is None:
        return []
    return sorted(station.public_state(session.station_object(device)))


def pilot_action(session, device, name):
    """动作是否走试点实现（没有被注册表里的同名动作替换）。"""
    return not isinstance(actions(session, device).get(name), StationAction)


def forwards_settings(session, device):
    """H11：set 是否转给调用层（登记了 apply_settings）。"""
    station = _station(session, device)
    return station is not None and station.apply_settings is not None


def set_device(session, device, values):
    session.charge({"actions": int(session.pricing["set_actions"])})
    _require_no_running_job(session, device)
    station = _station(session, device)
    if station is not None and station.apply_settings is not None:
        # H11：调用层先校验并生效，拒绝时 session.settings 不变。
        station.apply_settings(session, device, deepcopy(values))
        refresh_after(session, device)
    session.settings[device].update(deepcopy(values))
    specs = settings_spec(session, device)
    return {"settings": deepcopy(session.settings[device]), "effects": {key: specs[key]["effect"] for key in values}}


def cancel_job(session, job):
    action = action_spec(session, job.device, job.action)
    session.charge({"actions": int(session.pricing["cancel_actions"])})
    require_cancel_ready(action.cancel is not None, job.status, job.handle)
    if isinstance(action, StationAction) and action.external:
        # H9：调用层已在账本时点，由 Station.stop 停下，再重算同层其他作业。
        _station(session, job.device).stop(session.station_object(job.device), job.device, job.kernel_id)
        session.finish(job, cancelled=True)
        session.refresh_external_jobs()
        return
    obj = session.device_object(job.device)
    # The ledger is before the job's due point, so the kernel is before its own deadline.
    getattr(obj, action.cancel)(now_s=session.workcell.time_s)
    session.finish(job, cancelled=True)


def station_recovery(session, device):
    """无内核对象且启用自定义恢复的站点登记，其余设备走原路径。"""
    station = _station(session, device)
    if (station is not None and station.recoverable and station.recover is not None
            and session.device_object(device) is None):
        return station
    return None


def recoverable(session, device):
    if session.device_object(device) is None:
        return station_recovery(session, device) is not None
    station = _station(session, device)
    return station is None or station.recoverable


def recovery_timing(station, view):
    timing = station.recover_timing(view) if station.recover_timing is not None else None
    return station_common.timing_values(timing)


def recover_device(session, device):
    from .stations.batch_query_only import QUERY_ONLY_ASSETS

    if session.workcell.devices[device]["asset"] in QUERY_ONLY_ASSETS:
        raise UnsupportedAction("Device action is unsupported", "This device is query-only. Use describe, read or list.")
    costs = {"recovery_attempts": 1}
    if (station := station_recovery(session, device)) is not None:
        with _charge_rejected_attempt(session, costs):
            view = station_view(session, device)
            require_recovery_ready(view["state"]["state"])
        _, duration = recovery_timing(station, view)
        if duration is not None:
            move_checks.require_kernel_time(session, duration, parameter="time_s")
        session.charge(costs)
        with session.station_clock():
            station.recover(session, device)
        refresh_after(session, device)
        return

    obj = session.device_object(device)
    session.charge(costs)
    require_recovery_ready(obj.inspect()["state"] if recoverable(session, device) else None)
    _consume(session.workcell.recover_device({"device": device}))
