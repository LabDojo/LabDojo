"""根据公开快照和资源互锁检查批次，并推演前序步骤通过后的名义状态。

已受理作业的名义结算：推演开始前已经受理、尚未结束的登记作业（动作同时声明了 settle 和 project），
真实执行在作业终点由 settle 写名义效果，公开快照里还没有这部分。core 把这些作业受理时的规范化
入参和设置副本经 pending 传进来（都是 agent 自己给的公开量），只放在推演对象的私有字段里，
不进 state_after 或任何逐条结果。推演每经过一次耗时步骤，就对可能已经结束的这类作业调用一次
project：时间已知时按公开的 expected_finish_s 判断是否到期，等待该作业时以等待能到的最晚时点为界，
时间未知时一律视为可能已结束。每个作业至多结算一次，取消后不再结算。作业状态仍按原口径给
runtime_check 和核对提示。

StoreX 存取时长公开，推演只在到期后结算。停留校验使用公开入库时点和可保证的相对推进量。
"""

from copy import deepcopy

from labdojo.simulator.device_commands import DEVICE_ERRORS, DefinedExecutionError, FrameworkError, ValidationError

from . import devices, move_checks, visibility
from .stations import common as station_common, single_channel_multi_plate, storex
from .errors import EXECUTION_REJECTIONS, SessionSealed, StationFault, error_payload
from .session import kernel_duration_target
from .units import MAX_TIME_US, limit_microseconds, remaining_seconds, to_microseconds, to_seconds


_READER_ACTIONS = frozenset(("read_absorbance", "read_fluorescence"))
_MEASUREMENTS = _READER_ACTIONS | {"capture"}


def _reject(error_id, message, fix):
    raise DefinedExecutionError(error_id, message, fix)


def _budget_exhausted(key):
    _reject("BudgetExhausted", f"{key} budget exhausted", f"stay within the remaining {key} budget")


def _unreleased():
    raise FrameworkError("CommandExecutionNotFinished", "Measurements are released after the batch ends",
                         "request result after the enclosing batch returns")


def _unknown_job():
    raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle",
                         "use a job handle returned by call or status")


def _sync_device_states(records):
    """名义效果可以改 public_state，同步各记录的顶层状态。"""
    for record in records.values():
        record["state"] = record["public_state"]["state"]


def _validate_route(plate, ports, routes, device, target):
    allowed = sorted(route["to"] for route in routes if route["from"] == plate["port"] and route["device"] == device)
    devices.validate_move_destination(allowed, target, ports, plate["format"])


def _index_plates(state):
    if "plates" in state:
        state["plate"] = state["plates"][0]
    return {plate["id"]: plate for plate in state.get("plates", [state["plate"]])}


def _project_move_seating(snapshot, plate, target, primary_ends, secondary_ends=()):
    plate["port"] = target
    for end in primary_ends:
        owner = snapshot["ports"][end].get("device")
        if owner is None:
            continue
        state = snapshot["devices"][owner]["public_state"]
        if "plate_id" in state:
            state["plate_id"] = plate["id"] if end == target else None
        if "plate_seal" in state:
            seal = {True: "sealed", False: "none", None: "runtime_check"}[plate["sealed"]]
            state["plate_seal"] = seal if end == target else None
    for end in secondary_ends:
        owner = snapshot["ports"][end].get("device")
        if owner is None:
            continue
        state = snapshot["devices"][owner]["public_state"]
        if "secondary_plate_id" in state:
            state["secondary_plate_id"] = plate["id"] if end == target else None


def _action_optics(snapshot, catalog, device, action):
    if "plates" not in snapshot:
        return catalog[device]["optics"]
    plate = visibility.device_plate(device, snapshot, asset_port="tray" if action in _READER_ACTIONS else None)
    return catalog[device]["plate_optics"][plate["id"]]


def _transfer_plan(plate, inventory, values, settings, bounds):
    stocks = {name: stock["volume_ul"] for name, stock in inventory.items()}
    return list(devices.nominal_dispenses(values, settings, bounds, plate["well_volume_ul"],
                                         stocks, plate["well_capacity_ul"]))


def _apply_transfer(plate, inventory, plan):
    wells = plate["well_volume_ul"]
    for dispense, _ in plan:
        volume = dispense["volume_ul"]
        if "stock" in dispense:
            inventory[dispense["stock"]]["volume_ul"] -= volume
        else:
            wells[dispense["source_well"]] -= volume
        target = dispense["well"]
        wells[target] = wells.get(target, 0.0) + volume


def _preflight_jobs(snapshot, pending):
    jobs = {}
    for record in snapshot["devices"].values():
        active = record["active_job"]
        if active is None or active["status"] != "running":
            continue
        handle = active["job"]
        accepted = (pending or {}).get(handle)
        # 实跑批次同样经过参数预检。它可从 StoreX 的公开交接计划恢复槽位。
        if accepted is None and storex.transfer_duration_us(record["public_state"], active["action"]) is not None:
            accepted = {"values": {"slot": record["public_state"]["transfer_job"]["slot"]}}
        if accepted is not None:
            finish = active.get("expected_finish_s")
            jobs[handle] = (active["device"], active["action"], accepted["values"],
                            to_microseconds(finish) if finish is not None else None)
    return jobs


def _preflight_wait(args, now, waiting, projected, catalog, station_inputs):
    handle = args.get("job")
    if handle is None:
        now += to_microseconds(args["duration"])
    elif handle in waiting:
        deadline = waiting[handle][3]
        cap = args.get("max")
        if deadline is not None:
            now = deadline if cap is None else min(deadline, now + to_microseconds(cap))
        elif cap is not None:
            now += to_microseconds(cap)
    for ident in sorted(waiting, key=lambda key: waiting[key][3] if waiting[key][3] is not None else now):
        device, action, values, deadline = waiting[ident]
        if deadline is None:
            if handle not in (None, ident):
                continue
        elif deadline > now:
            continue
        waiting.pop(ident)
        if action not in catalog[device]["station_actions"]:
            continue
        spec = station_inputs["registrations"][device].actions[action]
        if spec.preflight_project is not None:
            spec.preflight_project(visibility.station_view(device, projected, station_inputs), values)
            _sync_device_states(projected["devices"])
    return now


def batch_parameter_failure(snapshot, commands, *, catalog, cached, outer_id, explicit_access, station_inputs,
                            pending=None):
    """Find the first public parameter error assuming earlier steps succeed."""
    projected = deepcopy(snapshot)
    plates = _index_plates(projected)
    plate = projected["plate"]
    inventory = projected["inventory"]
    records = projected["devices"]
    known_jobs = set(snapshot["jobs"])
    waiting = _preflight_jobs(projected, pending)
    preflight_time = to_microseconds(snapshot["time_s"])
    seen = set(cached)
    if outer_id is not None:
        seen.add(outer_id)
    for index, command, args, request_id, _ in commands:
        if request_id is not None and command != "result":
            if request_id in seen:
                continue
            seen.add(request_id)
        device = args.get("device")
        try:
            if command == "set":
                records[device]["settings"].update(args["values"])
            elif command == "read" and "fields" in args:
                record = records[device]
                if any(field not in record and field not in record["public_state"] for field in args["fields"]):
                    raise ValidationError("field", "State field is unavailable on this device",
                                          f"use read {device} to see its fields")
            elif command == "call":
                action, values = args["action"], args["values"]
                record = records[device]
                spec = (station_inputs["registrations"][device].actions[action]
                        if action in catalog[device]["station_actions"] else None)
                if spec is not None:
                    duration = storex.transfer_duration_us(record["public_state"], action)
                    if spec.validate is not None or spec.preflight_project is not None:
                        view = visibility.station_view(device, projected, station_inputs)
                        if spec.validate is not None:
                            spec.validate(view, values)
                        # StoreX 在等待到期后才变更板位。其他站点沿用既有参数预检。
                        if spec.preflight_project is not None and duration is None:
                            spec.preflight_project(view, values)
                            _sync_device_states(records)
                    if not spec.synchronous:
                        handle = f"job-{len(known_jobs) + 1}"
                        known_jobs.add(handle)
                        if duration is not None:
                            waiting[handle] = (device, action, values, preflight_time + duration)
                elif action == "transfer":
                    if single_channel_multi_plate.is_enabled(station_inputs, device):
                        single_channel_multi_plate.preflight_project(
                            projected, device, values, record["settings"], catalog[device]["bounds"],
                        )
                        continue
                    plan = _transfer_plan(plate, inventory, values, record["settings"], catalog[device]["bounds"])
                    if "plates" in projected:
                        destination = visibility.device_plate(device, projected, asset_port="destination")
                        if destination["id"] != plate["id"]:
                            # The execution check will reject this transfer without changing the projected plate.
                            continue
                    _apply_transfer(plate, inventory, plan)
                elif action == "move_plate":
                    # 已停止的显式搬板交给执行或投影阶段拒绝，避免从未知板位校验路线。
                    if not explicit_access or record["state"] != "faulted":
                        moved, target = plates[values["plate"]], values["to"]
                        _validate_route(moved, snapshot["ports"], snapshot["routes"], device, target)
                        if "plates" in projected and visibility.port_occupant(plates.values(), target) is not None:
                            # Keep scanning public arguments without simulating a blocked handoff.
                            continue
                        if "plates" in projected:
                            ends = (moved["port"], target)
                            secondary = station_inputs["secondary_ports"]
                            primary_ends = tuple(end for end in ends if end not in secondary)
                            secondary_ends = tuple(end for end in ends if end in secondary)
                            _project_move_seating(projected, moved, target, primary_ends, secondary_ends)
                        else:
                            moved["port"] = target
                else:
                    if action in _MEASUREMENTS:
                        devices.validate_public_optics(_action_optics(projected, catalog, device, action), action,
                                                       values)
                    known_jobs.add(f"job-{len(known_jobs) + 1}")
            elif command in ("wait", "status", "cancel", "result") and "job" in args and args["job"] not in known_jobs:
                _unknown_job()
            elif command == "wait":
                preflight_time = _preflight_wait(args, preflight_time, waiting, projected, catalog, station_inputs)
            elif command == "cancel":
                waiting.pop(args["job"], None)
        except (ValidationError, FrameworkError) as error:
            return index, error
    return None


class _Projection:
    def __init__(self, snapshot, catalog, exact_time, native_time, time_limit, planned_times, *,
                 explicit_access, station_inputs, pending=None):
        self.state = deepcopy(snapshot)
        self.plates = _index_plates(self.state)
        self.plate = self.state["plate"]
        self.devices = self.state["devices"]
        self.jobs = self.state["jobs"]
        self.budget = self.state["budget_remaining"]
        self.pricing = self.state["pricing"]
        self.catalog = catalog
        self.station_inputs = station_inputs
        self.explicit_access = explicit_access
        self.planned_times = dict(planned_times)
        self.time_floor = exact_time
        # 内核余量只用于时间准入，不进入公开快照或适配器视图。
        self.native_time_floor = native_time
        self.time_known = True
        self.time_limit = time_limit
        self.time_limit_us = None if time_limit is None else limit_microseconds(time_limit)
        for device in self.devices.values():
            if active := device["active_job"]:
                device["active_job"] = self.jobs[active["job"]]
            # StoreX display and alarm are live observations, never predicted by dry-run.
            state = device["public_state"]
            if "climate_alarm_active" in state:
                state.pop("climate_alarm_active")
                state.pop("displayed_temperature_c", None)
        # 已受理、尚未结算名义效果的作业：{句柄: 受理时的 values 和 settings}。只供 project 用，不进快照。
        self.pending = {handle: deepcopy(accepted) for handle, accepted in (pending or {}).items()
                        if self.jobs.get(handle, {}).get("status") == "running"}
        self._storex_jobs = {}
        for record in self.devices.values():
            if (job := record["active_job"]) is not None:
                duration = storex.transfer_duration_us(record["public_state"], job["action"])
                if duration is not None:
                    started = to_microseconds(job["started_s"])
                    self._storex_jobs[job["job"]] = (duration, started, 0)
        # 相对轴只累计可保证的推进量，用于绝对入库时刻未知的板。
        self._job_waited_us = {handle: max(0, exact_time - started)
                               for handle, (_, started, _) in self._storex_jobs.items()}
        self._storex_elapsed_epoch = 0
        self._storex_elapsed_us = 0
        self._storex_relative_since = {}

    def _check_budget(self, costs):
        for key, amount in costs.items():
            if key in self.budget and amount > self.budget[key]:
                _budget_exhausted(key)

    def _charge(self, costs):
        self._check_budget(costs)
        for key, amount in costs.items():
            if key in self.budget:
                self.budget[key] -= amount

    def _check_time(self, target):
        """The same whole-microsecond admission as Session.require_time_target."""
        if target > MAX_TIME_US:
            _reject("BudgetExhausted", "time_s budget exhausted", "stay within representable simulation time")
        if self.time_limit_us is not None and target > self.time_limit_us:
            _budget_exhausted("time_s")

    def _timed_targets(self, nominal, admission, checks):
        try:
            target, native_target = kernel_duration_target(self.time_floor, self.native_time_floor, admission)
            self._check_time(target)
        except DefinedExecutionError as error:
            error.fields["parameter"] = "time_s"
            raise
        if not self.time_known and self.time_limit is not None:
            checks.append("Verify the time budget at the actual start of the action.")
        exact = nominal == admission
        if not exact:
            checks.append("Verify the actual duration of this action.")
            # 名义耗时不是下界，后续准入要在真实起点核对。
            return self.time_floor, None, exact
        return target, native_target, exact

    def _station_timing(self, spec, view, values, checks):
        duration, admission = station_common.timing_values(spec.timing(view, values))
        if duration is None:
            return None, self.time_floor, None, True
        return duration, *self._timed_targets(duration, admission, checks)

    def _action_duration(self, device, spec, values):
        if spec is None or spec.duration is None:
            return None
        if spec.duration is station_common.access_duration:
            station = self.station_inputs["registrations"].get(device)
            if station is not None and station.access_duration_s is not None:
                return float(station.access_duration_s)
            return float(station_common.access_duration())
        return spec.duration(values)

    def _spec(self, device, action):
        """注册表里的动作登记。目录已按场景过滤，试点动作返回 None。"""
        if action not in self.catalog[device]["station_actions"]:
            return None
        return self.station_inputs["registrations"][device].actions[action]

    def _view(self, device):
        return visibility.station_view(device, self.state, self.station_inputs)

    @staticmethod
    def _set_status(record, status):
        record["state"] = record["public_state"]["state"] = status

    def _job(self, handle):
        if handle not in self.jobs:
            _unknown_job()
        return self.jobs[handle]

    @staticmethod
    def _occupancy(record, checks, *, moving=False):
        if active := record["active_job"]:
            handle = active["job"]
            if active["status"] == "running":
                devices.require_unoccupied(handle, moving=moving)
            checks.append(f"Verify whether {handle} still occupies the plate or device.")

    def _idle(self, device, checks):
        record = self.devices[device]
        self._occupancy(record, checks)
        devices.require_not_faulted(device, record["state"])
        if record["state"] == "runtime_check":
            checks.append(f"Verify whether {device} needs recovery.")

    def _settle_pending(self, upper, checks):
        """对可能已经结束的已受理作业写一次名义效果。upper 是当前时点的已知上界（整微秒），None 为未知。

        与 Session.advance_to 一样按到期点、再按受理顺序结算。
        """
        order = sorted(self.pending, key=lambda handle: self.planned_times.get(handle, -1))
        for handle in order:
            if handle in self._storex_jobs:
                continue
            planned = self.planned_times.get(handle)
            if upper is not None and planned is not None and planned > upper:
                continue
            accepted = self.pending.pop(handle)
            job = self.jobs[handle]
            spec = self._spec(job["device"], job["action"])
            if spec is None or spec.project is None:
                continue
            # 设置用受理时的副本，与真实 settle 看到的 job["settings"] 一致。
            view = self._view(job["device"]) | {"settings": deepcopy(accepted["settings"])}
            spec.project(view, deepcopy(accepted["values"]), checks)
            _sync_device_states(self.devices)

    def _plan_storex(self, target, elapsed, *, awaited, cap):
        """先在作业截止点校验并投影槽位，再校验等待尾段。"""
        stored = {device: dict(record["public_state"]["stored_since_s"])
                  for device, record in self.devices.items() if "stored_since_s" in record["public_state"]}
        if not stored:
            return {}, {}, {}, False
        has_stored = any(stored.values())
        relative = self._storex_relative_since.copy()
        waited = {}
        events = []
        for handle, (duration, started, _) in self._storex_jobs.items():
            before = self._job_waited_us[handle]
            remaining = max(0, duration - before)
            advance = elapsed
            if handle == awaited and cap is not None:
                advance = max(elapsed, min(remaining, cap))
            waited[handle] = before + advance
            deadline = self.planned_times.get(handle)
            if deadline is not None:
                if deadline <= target:
                    offset = min(elapsed, max(0, deadline - self.time_floor))
                    events.append((offset, deadline, handle, deadline))
            elif waited[handle] >= duration or (handle == awaited and cap is None):
                events.append((min(elapsed, remaining), started + duration, handle, None))

        def check_hold(when, offset):
            for slots in stored.values():
                storex.check_projected_hold(slots.values(), to_seconds(when))
            if relative:
                storex.check_projected_hold(
                    (to_seconds(since) for since in relative.values()),
                    to_seconds(self._storex_elapsed_us + offset),
                )

        finished = {}
        for offset, when, handle, deadline in sorted(events, key=lambda event: event[:2]):
            check_hold(when, offset)
            job = self.jobs[handle]
            device = job["device"]
            slot = self.devices[device]["public_state"]["transfer_job"]["slot"]
            finish = to_seconds(deadline) if deadline is not None else None
            if job["action"] == "store":
                stored[device][slot] = finish
                if finish is None:
                    relative[device, slot] = self._storex_elapsed_us + offset
            else:
                stored[device].pop(slot)
                relative.pop((device, slot), None)
            finished[handle] = finish
        check_hold(target, elapsed)
        return finished, waited, relative, has_stored or any(stored.values())

    def _elapse(self, target, *, exact, checks, native_target=None, upper=None, costs=None, awaited=None, cap=None):
        elapsed = target - self.time_floor if exact else 0
        finished, waited, relative, has_stored = self._plan_storex(target, elapsed, awaited=awaited, cap=cap)
        if costs is not None:
            self._charge(costs)
        self._job_waited_us.update(waited)
        self._storex_relative_since = relative
        self._storex_elapsed_us += elapsed
        if not exact:
            self._storex_elapsed_epoch += 1
        self.time_floor = target
        self.time_known = self.time_known and exact
        if not self.time_known and has_stored:
            checks.append("Verify that each StoreX plate remains within the 72 h hold limit.")
        ledger_time_s = to_seconds(target)
        if native_target is not None:
            self.native_time_floor = max(self.native_time_floor, native_target)
        self.native_time_floor = max(self.native_time_floor, ledger_time_s)
        time_s = ledger_time_s if self.time_known else None
        self.state["time_s"] = time_s
        for record in self.devices.values():
            record["time_s"] = time_s
        for record in self.devices.values():
            active = record["active_job"]
            if active is not None:
                active["status"] = "runtime_check"
                self._set_status(record, "runtime_check")
                checks.append(f"Verify progress and possible faults for {active['job']}.")
                spec = self._spec(active["device"], active["action"])
                if spec is not None and spec.project_end is not None:
                    view = self._view(active["device"])
                    # A later batch step after an uncapped wait is conditional on that job
                    # having reached its end without failing the wait. Elapsing time alone is not.
                    view["awaited_to_end"] = active["job"] == awaited and cap is None
                    if active["job"] in finished:
                        view["storex_finished_s"] = finished[active["job"]]
                    spec.project_end(view, checks)
                    _sync_device_states(self.devices)
        for handle in finished:
            self._storex_jobs.pop(handle)
            self._job_waited_us.pop(handle)
            self.pending.pop(handle, None)
        if self.pending:
            self._settle_pending(target if self.time_known else upper, checks)

    def _move(self, device, values, checks):
        plate = self.plates[values["plate"]]
        source, target = plate["port"], values["to"]
        ports = self.state["ports"]
        halted = self.devices[device]["state"] == "faulted"
        if self.explicit_access:
            devices.require_mover_ready(halted)
        _validate_route(plate, ports, self.state["routes"], device, target)
        self._charge({"actions": 1, "moves": 1})
        for record in self.devices.values():
            self._occupancy(record, checks, moving=True)
        if not self.explicit_access:
            devices.require_mover_ready(halted)
        if "plates" in self.state:
            occupant = visibility.port_occupant(self.plates.values(), target)
            move_checks.require_free_target(occupant, target, plate["id"])
        for end in (source, target):
            if (owner := ports[end].get("device")) is not None:
                self._idle(owner, checks)
        # 显式场景：门盖必须已经开着，搬完保持开着（封闭腔体次级座同主座一并校验）。
        secondary = self.station_inputs["secondary_ports"]
        enclosed_secondary = self.station_inputs.get("enclosed_secondary_ports", frozenset())
        primary_ends = tuple(end for end in (source, target) if end not in secondary)
        secondary_ends = tuple(end for end in (source, target) if end in secondary)
        access_ends = tuple(end for end in (source, target) if end not in secondary or end in enclosed_secondary)
        explicit = set()
        for end in access_ends:
            owner = ports[end].get("device")
            if owner is not None and (flag := self.catalog[owner]["move_access"]) is not None:
                station_common.require_move_access(owner, self.devices[owner]["public_state"], flag)
                explicit.add(owner)
        # H13：与 devices._move 同一个端点互锁，用推演中的公开状态。
        station_common.require_move_endpoints(ports, (source, target), self.station_inputs["registrations"],
                                              lambda owner: self.devices[owner]["public_state"], checks)
        _project_move_seating(self.state, plate, target, primary_ends, secondary_ends)
        for end in primary_ends:
            if (owner := ports[end].get("device")) is None:
                continue
            state = self.devices[owner]["public_state"]
            for door in ("tray_open", "lid_open", "door_open", "hood_open"):
                if door in state and owner not in explicit:
                    state[door] = False
        for record in self.devices.values():
            if record["asset"] == "plate_mover":
                record["public_state"]["plate_location"] = self.plate["port"]
        checks.append("Verify motion feasibility, plate seating and move duration.")
        self._elapse(self.time_floor, exact=False, checks=checks)

    def _transfer(self, device, values, checks):
        if single_channel_multi_plate.is_enabled(self.station_inputs, device):
            return single_channel_multi_plate.project_transfer(
                self.state, self.devices, self.catalog, self.pricing, self.station_inputs,
                device, values, checks,
                check_budget=self._check_budget, charge=self._charge,
                finish_delivery=self._check_delivery_at_runtime,
            )
        record = self.devices[device]
        hardware = record["public_state"]
        inventory = self.state["inventory"]
        plan = _transfer_plan(self.plate, inventory, values, record["settings"], self.catalog[device]["bounds"])
        tip = values["tip"]
        attempts = {"actions": len(plan) if self.pricing["transfer_actions"] == "dispense" else 1}
        self._check_budget(attempts)
        try:
            if "plates" in self.state:
                destination = visibility.device_plate(device, self.state, asset_port="destination")
                devices.require_primary_transfer(self.plate, destination)
            devices.require_transfer_ready(self.state["ports"], device, self.plate,
                                           tip_mounted=hardware["tip_mounted"], tip=tip,
                                           fix=self.catalog[device]["sealed_fix"],
                                           source=values["source"],
                                           well_transfer=self.station_inputs.get("well_transfer", True))
        except DefinedExecutionError:
            self._charge(attempts)
            raise
        if self.plate["sealed"] is None:
            checks.append(station_common.SEAL_CHECK)
        self._charge(attempts | {"tips": int(tip == "new"), "inventory": len(plan) if "stock" in plan[0][0] else 0})
        _apply_transfer(self.plate, inventory, plan)
        hardware["tip_mounted"] = True
        self._check_delivery_at_runtime("transfer", checks)

    def _check_delivery_at_runtime(self, action, checks):
        checks.append(f"Verify actual {action} delivery and duration.")
        self._elapse(self.time_floor, exact=False, checks=checks)

    def _start(self, device, action, values, checks):
        spec = self._spec(device, action)
        if spec is None and action in _MEASUREMENTS:
            devices.validate_public_optics(_action_optics(self.state, self.catalog, device, action), action, values)
        record = self.devices[device]
        if spec is not None and spec.synchronous:
            self._station_call(device, record, spec, values, checks)
            return
        measurement = spec.measurement if spec is not None else action in _MEASUREMENTS
        # 与 devices._start 相同的扣费顺序。reserve 为 None 是原有口径。
        attempt, reserve = (spec.admission(values, self.pricing) if spec is not None
                            else ({"actions": 1, "reads": int(measurement)}, None))
        if reserve is None:
            self._charge(attempt)
        else:
            self._check_budget(attempt)
        external = spec is not None and spec.external
        try:
            if not external:
                asset_port = "tray" if action in _READER_ACTIONS else None
                plate = visibility.device_plate(device, self.state, asset_port=asset_port)
                devices.require_plate(self.state["ports"], device, plate, record["public_state"], asset_port=asset_port)
            self._idle(device, checks)
            if action in _READER_ACTIONS:
                devices.require_reader_ready(
                    device, action, record["public_state"], record["settings"],
                    explicit_tray=devices.explicit_tray(self.catalog[device]["station_actions"]))
            view = self._view(device)
            if spec is not None and spec.require is not None:
                spec.require(view, values, checks)
        except EXECUTION_REJECTIONS:
            if reserve is not None:
                self._charge(attempt)
            raise
        if reserve is not None:
            self._charge(station_common.combined(attempt, reserve))
        handle = f"job-{len(self.jobs) + 1}"
        job = {"job": handle, "device": device, "action": action, "status": "running"}
        storage_duration = storex.transfer_duration_us(record["public_state"], action)
        if storage_duration is not None:
            self._storex_jobs[handle] = (storage_duration, self.time_floor, self._storex_elapsed_epoch)
            self._job_waited_us[handle] = 0
        if measurement:
            job["measurement_id"] = handle
        if self.time_known:
            job["started_s"] = to_seconds(self.time_floor)
            duration = self._action_duration(device, spec, values)
            if action == "shake" and spec is None:
                duration = values["duration"]
            if duration is not None or storage_duration is not None:
                planned = self.time_floor + (storage_duration if storage_duration is not None else to_microseconds(duration))
                self.planned_times[handle] = planned
                job["expected_finish_s"] = to_seconds(planned)
        self.jobs[handle] = record["active_job"] = job
        record["jobs"].append(handle)
        self._set_status(record, "running")
        checks.append(f"Verify job admission and future outcome for {handle}.")
        if external:
            # H9：dry-run 不预演调用层，外部作业的时长和结束时点都在运行时核对。
            checks.append(station_common.EXTERNAL_DURATION_CHECK.format(job=handle))
        if spec is not None and spec.project is not None:
            spec.project(view, values, checks)
            _sync_device_states(self.devices)

    def _station_call(self, device, record, spec, values, checks):
        """注册表里的同步动作：与 devices._station_call 同样的检查顺序和扣费。

        先核对尝试费额度，互锁拒绝扣尝试费，再核对预留量和可推演的时长，最后扣费。
        真实执行里生效量由 apply 扣，这里按预留量扣名义生效量。
        """
        view = self._view(device)
        attempt, reserve = spec.admission(values, self.pricing, view)
        self._check_budget(attempt)
        plan = self._station_timing(spec, view, values, checks) if spec.time_budget_first else None
        try:
            if spec.needs_plate:
                devices.require_plate(self.state["ports"], device, view["plate"], record["public_state"])
            # H8：allow_running 的同步动作不看本设备的作业占用，与 devices._station_call 共用判断。
            if devices.blocks_while_running(spec):
                self._occupancy(record, checks)
            if not spec.allow_faulted:
                devices.require_not_faulted(device, record["state"])
                if record["state"] == "runtime_check":
                    checks.append(f"Verify whether {device} needs recovery.")
            if spec.require is not None:
                spec.require(view, values, checks)
        except EXECUTION_REJECTIONS:
            self._charge(attempt)
            raise
        total = station_common.combined(attempt, reserve)
        self._check_budget(total)
        target, native_target, exact = self.time_floor, None, True
        if spec.timing is not None:
            duration, target, native_target, exact = plan or self._station_timing(spec, view, values, checks)
        else:
            duration = self._action_duration(device, spec, values) or 0.0
            target = self.time_floor + to_microseconds(duration)
            if duration and self.time_known:
                self._check_time(target)
        if duration or not exact:
            self._elapse(target, exact=exact, checks=checks, native_target=native_target, costs=total)
        else:
            self._charge(total)
        if spec.project is not None:
            spec.project(view, values, checks)
            _sync_device_states(self.devices)
        if spec.nominal_duration is not None:
            self._check_delivery_at_runtime(spec.name, checks)

    def _await_job(self, job, limit, checks):
        handle, status = job["job"], job["status"]
        costs = {"actions": self.pricing["wait_actions"]}
        if status == "failed":
            self._charge(costs)
            error_id = job.get("error_id", "JobFailed")
            station = self.station_inputs["registrations"].get(job["device"])
            if station is not None and error_id in station.faults and error_id not in DEVICE_ERRORS:
                # H9：外部作业的故障 ID 来自站点登记的故障表，和真实执行一样按站点故障报告。
                raise StationFault(error_id, station.faults[error_id]["description"],
                                   station.faults[error_id]["fix"])
            details = DEVICE_ERRORS.get(error_id, {"description": "The device job failed",
                                                   "fix": "inspect the device and recover if faulted"})
            _reject(error_id, details["description"], details["fix"])
        if status not in ("running", "runtime_check"):
            self._charge(costs)
            return
        planned = self.planned_times.get(handle)
        if handle in self._storex_jobs:
            duration, started, epoch = self._storex_jobs[handle]
            deadline = planned if planned is not None else started + duration
            cap = to_microseconds(limit) if limit is not None else None
            target = max(self.time_floor, deadline if cap is None else min(deadline, self.time_floor + cap))
            exact = self.time_known
            if not exact and epoch == self._storex_elapsed_epoch:
                # 绝对起点未知，但若受理后每段耗时已知，剩余时长仍可确定。
                remaining = duration - self._job_waited_us[handle]
                target = self.time_floor + (remaining if cap is None else min(remaining, cap))
                exact = True
            self._check_time(target)
            checks.append(f"Verify when {handle} stops, whether it succeeds and the wait duration.")
            self._elapse(target, exact=exact, checks=checks, costs=costs, awaited=handle, cap=cap)
            return
        upper = None
        if status == "running" and self.time_known and planned is not None:
            target = planned if limit is None else min(planned, self.time_floor + to_microseconds(limit))
            self._check_time(target)
            # 等待最晚停在 target，到期点在它之后的已受理作业仍在运行。
            upper = target
        checks.append(f"Verify when {handle} stops, whether it succeeds and the wait duration.")
        self._elapse(self.time_floor, exact=False, checks=checks, upper=upper, costs=costs,
                     awaited=handle if limit is None else None)

    def _wait(self, args, checks):
        if "job" in args:
            self._await_job(self._job(args["job"]), args.get("max"), checks)
            return
        target = self.time_floor + to_microseconds(args["duration"])
        if target > MAX_TIME_US:
            raise ValidationError("duration", "Duration is outside the representable simulation time",
                                  "give a smaller duration")
        self._check_time(target)
        if not self.time_known:
            checks.append("Verify the wait duration at the actual start time.")
            if self.time_limit is not None:
                checks.append("Verify the time budget at the actual start of the wait.")
        self._elapse(target, exact=True, checks=checks, costs={"actions": self.pricing["wait_actions"]})

    def _cancel(self, job, checks):
        handle = job["job"]
        self._charge({"actions": int(self.pricing["cancel_actions"])})
        devices.require_cancel_ready(job["action"] in self.catalog[job["device"]]["cancel"], job["status"], handle)
        if job["status"] == "runtime_check":
            checks.append(f"Verify whether {handle} can still be stopped.")
        if job["status"] == "running":
            job["status"] = "cancelled"
            if self.time_known:
                job["finished_s"] = to_seconds(self.time_floor)
        # 取消后的作业不再按完成结算名义效果。
        # 即使真实取消会交付部分读数，也要等外层批次回执交付，批内投影始终只用之前的释放记录。
        self.pending.pop(handle, None)
        record = self.devices[job["device"]]
        record["active_job"] = None
        self._set_status(record, "idle")

    def _recover(self, device, checks):
        from .stations.batch_query_only import QUERY_ONLY_ASSETS

        record = self.devices[device]
        if record["asset"] in QUERY_ONLY_ASSETS:
            raise devices.UnsupportedAction(
                "Device action is unsupported",
                "This device is query-only. Use describe, read or list.",
            )
        runtime_check = record["state"] == "runtime_check"
        command_spec = self.catalog[device]
        costs = {"recovery_attempts": 1}
        if command_spec.get("station_recovery"):
            station = self.station_inputs["registrations"][device]
            self._check_budget(costs)
            try:
                devices.require_recovery_ready(record["state"])
            except EXECUTION_REJECTIONS:
                self._charge(costs)
                raise
            view = self._view(device)
            duration, admission = devices.recovery_timing(station, view)
            target, native_target, exact = (self._timed_targets(duration, admission, checks)
                                            if duration is not None else (self.time_floor, None, True))
            if duration or not exact:
                self._elapse(target, exact=exact, checks=checks, native_target=native_target, costs=costs)
            else:
                self._charge(costs)
            if station.recover_project is not None:
                station.recover_project(view, checks)
                _sync_device_states(self.devices)
        else:
            self._charge(costs)
            devices.require_recovery_ready(record["state"] if command_spec["recoverable"] else None)
        if runtime_check:
            checks.append(f"Verify whether {device} is faulted and can be recovered.")
        record["active_job"] = None
        self._set_status(record, "idle")

    def step(self, command, args, checks):
        device = args.get("device")
        if command == "call":
            action = args["action"]
            # 注册表里的动作优先，同名时替换试点实现。
            if self._spec(device, action) is not None:
                self._start(device, action, args["values"], checks)
            elif action == "move_plate":
                self._move(device, args["values"], checks)
            elif action == "transfer":
                self._transfer(device, args["values"], checks)
            else:
                self._start(device, action, args["values"], checks)
        elif command == "set":
            self._charge({"actions": int(self.pricing["set_actions"])})
            self._occupancy(self.devices[device], checks)
            if self.catalog[device].get("forwards_settings"):
                # H11：调用层在设置生效时才做交叉校验，dry-run 只能提示核对。
                checks.append(station_common.SETTINGS_FORWARD_CHECK.format(device=device))
            self.devices[device]["settings"].update(deepcopy(args["values"]))
        elif command == "recover":
            self._recover(device, checks)
        elif command == "cancel":
            self._cancel(self._job(args["job"]), checks)
        elif command == "wait":
            self._wait(args, checks)
        elif command == "result":
            self._job(args["job"])
            _unreleased()
        elif command == "status" and "job" in args:
            self._job(args["job"])

    def state_after(self):
        if self.time_limit is not None:
            self.budget["time_s"] = remaining_seconds(self.time_limit, self.time_floor) if self.time_known else None
        return self.state


def parameter_failure_items(commands, index, error):
    items = [{"index": number, "command": command, "status": "not_run"}
             for number, command, _, _, _ in commands]
    items[index - 1].update(status="failed", error=error_payload(error)[1])
    return items


def simulate(snapshot: dict, commands, *, catalog, cached, outer_id, exact_time, native_time,
             time_limit, planned_times, explicit_access, station_inputs,
             pending=None, check_pending_transfer=None) -> tuple[dict, Exception | None]:
    """先扫描批次的公开参数，再逐步推演设备状态与预算。

    pending 是 visibility.pending_settlements 给出的已受理作业入参和设置，见模块文档。
    check_pending_transfer 只使用挂起检查需要的板 ID 和设备动作绑定。保留不随时间推演解除。
    """
    if failure := batch_parameter_failure(snapshot, commands, catalog=catalog, cached=cached, outer_id=outer_id,
                                          explicit_access=explicit_access, station_inputs=station_inputs, pending=pending):
        index, error = failure
        return {"items": parameter_failure_items(commands, index, error), "state_after": snapshot}, error
    projection = _Projection(snapshot, catalog, exact_time, native_time, time_limit, planned_times,
                             explicit_access=explicit_access, station_inputs=station_inputs, pending=pending)
    error = None
    items = []
    identities = dict(cached)
    if outer_id is not None and outer_id not in identities:
        identities[outer_id] = (None, None)
    for index, command, args, request_id, identity in commands:
        item = {"index": index, "command": command, "status": "not_run"}
        items.append(item)
        if error is not None:
            continue
        checks = []
        try:
            if snapshot["sealed"]:
                raise SessionSealed()
            if projection.budget.get("batches", 1) < 1:
                _budget_exhausted("batches")
            prior = identities.get(request_id) if command != "result" else None
            if prior is not None:
                original, failure = prior
                if original != identity:
                    raise ValidationError("request_id", "Request ID already belongs to another request",
                                          "use the original content or supply a new request ID")
                if failure is not None:
                    error = failure
                    item.update(status="failed", error=error_payload(failure)[1])
                    continue
            else:
                if command == "call" and check_pending_transfer is not None:
                    check_pending_transfer(args)
                projection.step(command, args, checks)
                if request_id is not None and command != "result":
                    identities[request_id] = (identity, None)
            item["status"] = "runtime_check" if checks else "ok"
        except (ValidationError, FrameworkError, SessionSealed, *EXECUTION_REJECTIONS) as exc:
            error = exc
            item.update(status="failed", error=error_payload(exc)[1])
        if checks:
            item["runtime_checks"] = list(dict.fromkeys(checks))
    return {"items": items, "state_after": projection.state_after()}, error


def project_unified_items(proj, commands, in_batch, cached, outer_id):
    """Simulate each batch child once without exposing previously delivered receipts."""
    from labdojo.labworld.transport import deck_layout_enabled
    from .unified_material import state_after
    from .unified_reader_blank import budget_delta_dict

    items, first_err = [], None
    deduplicate = in_batch and deck_layout_enabled(proj.state.get("layout_id"), proj.state.get("task_version"))
    identities = dict(cached or {}) if deduplicate else {}
    if outer_id is not None:
        identities[outer_id] = (None, None)
    for idx, req, rid in commands:
        item = {"index": idx, "command": req.command, "request_id": rid or f"dry-step-{idx}"}
        if first_err is not None:
            item["status"] = "not_run"
        else:
            b_spent, b_us = dict(proj.spent), proj.time_us
            try:
                prior = identities.get(rid) if deduplicate and rid is not None else None
                if prior is not None:
                    identity, failure = prior
                    if identity != req.canonical:
                        raise ValidationError("request_id", "Request ID already belongs to another request",
                                              "use the original content or a new ID")
                    # Never re-raise an exception owned by the live request cache.
                    first_err = failure
                    res = {"replayed": True}
                else:
                    res = proj.step(req, in_batch=in_batch)
                    if deduplicate and rid is not None:
                        identities[rid] = (req.canonical, None)
                if first_err is None:
                    item.update(status="ok", result=res, budget_remaining=deepcopy(proj.budget),
                                budget_delta=budget_delta_dict(b_spent, proj.spent, b_us, proj.time_us))
            except Exception as exc:
                first_err = exc
            if first_err is not None:
                item.update(status="failed", error=error_payload(first_err)[1], state_after=deepcopy(state_after(proj.state)))
        items.append(item)
    return items, first_err


def simulate_unified(snapshot, commands, *, time_limit=None, charge_batch=False, in_batch=False, cached=None, outer_id=None):
    """Pure public-state dry-run projection for unified ``LabWorld`` empty-carrier, custody, reader blank, and KBF sessions."""
    from .unified_routing import simulate_unified_projection

    return simulate_unified_projection(
        snapshot, commands, time_limit=time_limit, charge_batch=charge_batch, in_batch=in_batch,
        cached=cached, outer_id=outer_id,
    )
