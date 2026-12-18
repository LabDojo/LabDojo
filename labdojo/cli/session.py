"""单板试点会话、预算和由虚拟时间驱动的作业。

会话时钟是一本整数微秒账本，分辨率 1 µs，取整规则见 units.py。等待、
同步动作、作业的启动、计划到期、实际到期和终止时点都是整数微秒。准入、
到期判断、时限检查、预算余额和部分结算只做整数比较和整数加减。公开秒数
字段由整数微秒换算成最邻近的 float。

内核仍用浮点时间。账本时点 n 对应的内核时点固定为 float(Decimal(n) / 10**6)。
每次等待都把内核直接设到目标时点的换算值，不在内核时钟上累加等待时长，
所以同一个终点无论怎样拆分，交给内核的浮点值都相同。内核自己算出的
时点（同步动作的结束、作业的到期和中途故障）按最邻近整微秒记账，与账本
换算值的差小于 1 µs。账本相邻两点相距 1 µs，所以账本上早于作业到期的
任何时点，其内核时点都不晚于内核的作业到期点，晚于到期的时点都在其后。
作业到期时先让内核在它自己的到期点结算，再把内核推进到账本换算值，
两者取较大的一个。运行中的作业因此总是和不拆分时一样，在同一个内核
时点、以同一串样品网格边界结束。
"""

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
from math import isfinite
from pathlib import Path
from subprocess import DEVNULL, CalledProcessError, check_output
from threading import RLock
from typing import Generator
from uuid import uuid4

from labdojo.paths import ROOT
from labdojo.simulator import liquid_model, pipetting, sample_clock
from labdojo.simulator.device_commands import DefinedExecutionError, FrameworkError
from labdojo.simulator.run_workcell import Workcell, load_toml

from . import stations
from .stations import common as station_common
from .stations.common import (
    CONFIGURABLE_WORKFLOW, SETTLED_STATUSES, STOPPED_STATUSES, WORKCELL_FACTORIES, StationAction,
)
from .fingerprint import cli_evaluation_version, cli_fingerprint_files
from .log import ActionLog
from .move_checks import require_kernel_time
from .session_build import (
    LegacySessionConfigError,
    CLOSE_REASONS,
    COUNTERS,
    Job,
    KERNEL_EVENT_TOLERANCE_S,
    PILOT_ASSETS,
    DEFAULT_SCENARIO,
    _build_workcell_impl,
    _build_workflow_dict,
    _clock_workflow_options,
    _configure_stations_impl,
    _input_manifest,
    _json_record,
    _load_session_catalog,
    _parse_budget_and_pricing,
    _parse_handling_config,
    _prepare_device_faults,
    _require_multi_plate_layout,
    _resolve_layout_stations,
    _seat_plate_impl,
    _valid_access_duration,
    _validate_external_action_impl,
    _validate_station_jobs_impl,
    _whitelisted_factory,
    clock_difference,
    close_unified_session,
    hidden_station_configs,
    init_unified_session,
    is_external,
    kernel_duration_target,
    load_session_toml,
    log_budget,
    official_ops_device_options,
    source_revision,
    unified_evaluator_state,
    utc_timestamp,
    validate_legacy_layout,
    validate_legacy_scenario,
)
from .unified_routing import unified_public_snapshot
from .unified_world import UNIFIED_WORLD_BACKEND, resolve_layout_path, resolve_world_backend
from .units import MAX_TIME_US, limit_microseconds, remaining_seconds, to_microseconds, to_seconds


class Session:
    """Host-only state. Core holds lock while invoking the ledger and scheduler.

    Agent entry points use Core and public_snapshot().
    """

    def __init__(self, scenario=DEFAULT_SCENARIO, *, session_id=None, source_commit=None):
        scenario_input = scenario if isinstance(scenario, Mapping) else Path(scenario)
        backend_res = resolve_world_backend(scenario_input)
        if backend_res.backend == UNIFIED_WORLD_BACKEND:
            init_unified_session(self, scenario_input, session_id=session_id, source_commit=source_commit)
            return
        self.world_backend = backend_res.backend
        data = (deepcopy(dict(scenario_input)) if isinstance(scenario_input, Mapping)
                else load_session_toml(scenario_input, label="scenario"))
        public = data["public"]
        if "hidden" in data and "simulation_seed" in public:
            raise LegacySessionConfigError("Specify a single source of simulation settings")
        if "hidden" in data:
            hidden = data["hidden"]
        else:
            seed = public.get("simulation_seed")
            if type(seed) is not int or seed < 0:
                raise LegacySessionConfigError("Set public.simulation_seed to a nonnegative integer")
            hidden = {"seed": seed}
        validate_legacy_scenario(public, hidden)
        clock_options = _clock_workflow_options(public)
        if public["clock"] != "integrated":
            raise LegacySessionConfigError("The pilot requires an integrated clock")
        self.lock = RLock()
        self.session_id = session_id or uuid4().hex
        self.task = public["id"]
        self.task_version = public["version"]
        self.brief = public["brief"]
        layout_path = resolve_layout_path(scenario_input, public["layout"])
        layout = load_session_toml(layout_path, label="layout")
        validate_legacy_layout(layout)
        # explicit 时门盖由 agent 自己开关，搬板不再代劳。
        self.access, self.staged_transfer, fail_dispense = _parse_handling_config(public, hidden, clock_options)
        (
            registered,
            self._cli_enabled,
            self._cli_modes,
            self._multi_plate_transfer_devices,
            self._access_durations,
            asset_modes,
        ) = _resolve_layout_stations(layout, self.access, self.staged_transfer)
        self.catalog = _load_session_catalog(layout, registered, self._cli_enabled, asset_modes)
        input_manifest = _input_manifest(data, layout, self.catalog)
        self.limits, self.pricing = _parse_budget_and_pricing(public)
        # H2：场景 [hidden.stations.<设备 ID>] 是各设备的隐藏配置，由 station_config 取副本。
        self._seed = hidden["seed"]
        self._layout_devices = frozenset(layout["devices"])
        self._station_configs = hidden_station_configs(hidden, self._layout_devices)
        # 适配器只读取布局中声明的实例参数，prepare 可能把隐藏配置并入内核实例。
        self._station_parameters = {
            device: deepcopy(instance.get("parameters", {})) for device, instance in layout["devices"].items()
        }
        reader_optics = _prepare_device_faults(layout, hidden, registered)
        workflow = _build_workflow_dict(
            self.task, public, hidden, clock_options, self.staged_transfer, reader_optics,
        )
        self._configured = self._configure_stations(layout, workflow, registered)
        if workflow.get("extra_plates"):
            _require_multi_plate_layout(layout)
        device_options = official_ops_device_options(layout, hidden)
        self.workcell = self._build_workcell(layout, workflow, registered, device_options=device_options)
        if self._multi_plate_transfer_devices:
            self.workcell.multi_plate_transfer_devices = self._multi_plate_transfer_devices
        if self.multi_plate:
            self.same_consumable_as = {entry["id"]: entry["same_consumable_as"]
                                       for entry in workflow["extra_plates"] if "same_consumable_as" in entry}
        self._validate_station_jobs()
        self._seat_initial_plate()
        self.workcell.auto_transport = False
        # Workcell exposes distinct nominal and actual ledgers.
        for name, volume in hidden.get("actual_stock_ul", {}).items():
            if (name not in self.workcell.stock_volumes or type(volume) not in (int, float)
                    or not isfinite(volume) or volume < 0):
                raise ValueError("Invalid actual stock volume")
            self.workcell.actual_stock_volumes[name] = volume
        if self.staged_transfer:
            namespace = f"{self.task}.{self._seed}.v{self.task_version}.workcell"
            self.workcell.enable_native_transfer_lineage(namespace, fail_dispense=fail_dispense)

        self.settings = {device: {} for device in self.workcell.devices}
        self.jobs = {}
        self.spent = {key: 0 for key in COUNTERS} | {"time_s": 0.0}
        self._now_us = 0
        self._clock_overflow = False
        self.request_count = 0
        self.request_cache = {}
        self.dry_request_ids = {}
        self._synchronous_effects = None
        self.sealed = False
        self.answer = None
        self.opened_at = utc_timestamp()
        self.log = ActionLog(task=self.task, task_version=self.task_version,
                             evaluation_version=cli_evaluation_version(), source_commit=source_commit or source_revision(),
                             seed=hidden["seed"], input_manifest=input_manifest)
        self._hidden_config = deepcopy(hidden)
        self._opened = False
        self._closed = False
        # 注册表里的设备各自的会话级初始化。setup 的返回值是适配器自己的设备对象。
        self.station_objects = {}
        self._storex_clock = None
        # H10：声明了 advance 的设备，[设备 ID, 登记, 适配器对象, 已推进到的调用层秒数]。setup 之后才填。
        self._clock_hooks = []
        for device in sorted(self.workcell.devices):
            station = self.station(device)
            if station is not None and station.setup is not None:
                created = station.setup(self, device)
                if created is not None:
                    self.station_objects[device] = created
        from .stations.storex import bind_clock

        self._storex_clock = bind_clock(self, self._cli_modes)
        for device in sorted(self.workcell.devices):
            station = self.station(device)
            if station is not None and station.advance is not None:
                self._clock_hooks.append([device, station, self.station_object(device), 0.0])
        # H6：settings_specs 的收紧规则在加载时先核对一遍，违规时直接报错。
        from .devices import settings_spec

        for device in sorted(self.workcell.devices):
            station = self.station(device)
            if station is not None and station.settings_specs is not None:
                settings_spec(self, device)

    def initialize_unified_state(self, *, built, schema_version, limits, pricing, hidden_config, log):
        """Initialize unified-world runtime state owned by Session."""
        self.lock = RLock()
        self.world_backend = UNIFIED_WORLD_BACKEND
        self.unified_world_schema_version = schema_version
        self.unified_session = built
        self.world = built.world
        self.workcell = None
        self.session_id, self.task = built.session_id, built.task_id
        self.task_version, self.brief = built.task_version, built.brief
        self.limits, self.pricing = limits, pricing
        self.spent = {k: 0 for k in COUNTERS} | {"time_s": 0.0}
        self._now_us, self._clock_overflow = built.world.time_us, False
        self.jobs, self.settings = {}, {dev_id: {} for dev_id in built.adapters}
        self.request_count, self.request_cache, self.dry_request_ids = 0, {}, {}
        self._synchronous_effects, self.sealed, self.answer = None, False, None
        self.opened_at, self._opened, self._closed = utc_timestamp(), False, False
        self._storex_clock, self._clock_hooks, self.station_objects = None, [], {}
        self._hidden_config = hidden_config
        self.log = log

    def sync_unified_time_us(self, now_us=None):
        """Synchronize the session microsecond ledger with the attached LabWorld clock."""
        target = self.world.time_us if now_us is None else now_us
        if type(target) is not int or not self._now_us <= target <= MAX_TIME_US:
            raise ValueError("Invalid time target")
        self._now_us = target
        return target

    def finalize_close(self, *, reason="disconnected", interface="cli", build_final_state):
        """Atomically validate, seal, log session_close, and mark the session closed."""
        with self.lock:
            if self._closed:
                return
            if reason not in CLOSE_REASONS or interface not in ("cli", "mcp"):
                raise ValueError("Invalid session close reason or interface")
            self.open_log(interface)
            self.sealed = True
            final_state = build_final_state()
            self.log.append(
                "session_close", time_s=self.time_s, interface=interface, reason=reason,
                closed_at=utc_timestamp(), budget_remaining=log_budget(self.remaining()),
                final_state=final_state,
            )
            self._closed = True

    def _configure_stations(self, layout, workflow, registered):
        """H3：在建内核之前调用 Station.configure，核对它只改了允许的部分，返回评估方记录。"""
        return _configure_stations_impl(layout, workflow, registered, self.station_config)

    def _build_workcell(self, layout, workflow, registered, device_options=None):
        """H4：允许多台设备共用同一个白名单 workcell_factory。"""
        return _build_workcell_impl(self.catalog, layout, workflow, registered, device_options=device_options)

    @property
    def multi_plate(self):
        return bool(self.workcell.extra_plates)

    def _seat_initial_plate(self):
        """Load the legacy explicit single-plate start; Workcell seats multi-plate starts."""
        if self.access != "explicit" or self.multi_plate:
            return
        self._seat_plate(self.workcell.plate.id)

    def _seat_plate(self, pid):
        _seat_plate_impl(self.workcell, pid)

    def _validate_station_jobs(self):
        _validate_station_jobs_impl(
            self.workcell, self._cli_enabled, self._cli_modes, self._validate_external_action,
        )

    def _validate_external_action(self, device, station, action, prefix):
        """H9：外部作业的登记约束，见 stations/common.py 的 external。"""
        _validate_external_action_impl(self.workcell, device, station, action, prefix)

    @property
    def time_s(self):
        return to_seconds(self._now_us)

    @property
    def clock_overflow(self):
        """The kernel reached an unrepresentable time during a synchronous mutation."""
        return self._clock_overflow

    def remaining(self):
        remaining = {key: remaining_seconds(limit, self._now_us) if key == "time_s"
                     else max(0, limit - self.spent[key]) for key, limit in self.limits.items()}
        if self.clock_overflow and "time_s" in remaining:
            remaining["time_s"] = 0.0
        return remaining

    def require_budget(self, costs):
        for key, amount in costs.items():
            if key == "time_s":
                self.require_time_target(self.wait_target(amount))
                continue
            limit = self.limits.get(key)
            projected = self.spent[key] + amount
            if limit is not None and projected > limit:
                raise DefinedExecutionError("BudgetExhausted", f"{key} budget exhausted",
                                            f"stay within the remaining {key} budget")

    def require_time_target(self, target):
        """Admit a ledger target in whole microseconds. Only integers are compared."""
        if target > MAX_TIME_US:
            raise DefinedExecutionError("BudgetExhausted", "time_s budget exhausted",
                                        "stay within representable simulation time")
        limit = self.limits.get("time_s")
        if limit is not None and target > limit_microseconds(limit):
            raise DefinedExecutionError("BudgetExhausted", "time_s budget exhausted",
                                        "stay within the remaining time_s budget")
        if self._storex_clock is not None:
            self._storex_clock.check_idle_hold(to_seconds(target))

    def require_kernel_duration(self, duration):
        """Admit a synchronous action at the ledger point of its predicted kernel end."""
        target, _ = kernel_duration_target(self._now_us, self.workcell.time_s, duration)
        self.require_time_target(target)

    @contextmanager
    def synchronous_clock(self, *, duration_s=None):
        """Check an optional known segment before running it and book its actual end."""
        if duration_s is not None:
            if type(duration_s) not in (int, float) or not isfinite(duration_s) or duration_s < 0:
                raise ValueError("Station segment duration must be finite nonnegative seconds")
            require_kernel_time(self, duration_s, parameter="time_s")
        native_start = self.workcell.time_s
        try:
            yield
        finally:
            # An action that fails before the kernel moves leaves the ledger alone.
            if not self.clock_overflow and self.workcell.time_s > native_start:
                if self.workcell.time_s > to_seconds(MAX_TIME_US):
                    self._clock_overflow = True
                    self.sealed = True
                    error = DefinedExecutionError(
                        "BudgetExhausted", "The action exceeded representable simulation time",
                        "start a new session; check the failure receipt for committed effects",
                    )
                    error.fields["parameter"] = "time_s"
                    raise error
                self._set_time(max(self._now_us, to_microseconds(self.workcell.time_s)))

    @contextmanager
    def station_clock(self):
        """Reject overruns and retain effects already committed by a timed station."""
        cell = self.workcell
        native_start = cell.time_s
        plate_ids = cell.plate_ids() if self.multi_plate else (cell.plate.id,)
        ports_before = tuple(cell.port_of(pid) for pid in plate_ids)
        try:
            with self.synchronous_clock():
                try:
                    yield
                finally:
                    # A callback may use a kernel operation that advances its own clock.
                    if not self.clock_overflow:
                        require_kernel_time(self, 0.0, parameter="time_s")
        except DefinedExecutionError as error:
            if (self._synchronous_effects is not None and error.fields.get("parameter") == "time_s"
                    and (cell.time_s > native_start or tuple(cell.port_of(pid) for pid in plate_ids) != ports_before)):
                self._synchronous_effects.update(("elapsed_s", "port"))
            raise

    @contextmanager
    def capture_side_effects(self, effects: set[str] | None):
        """在当前同步站点调用内收集已生效的公开字段。调用方持有会话锁。"""
        previous = self._synchronous_effects
        self._synchronous_effects = effects
        try:
            yield
        finally:
            self._synchronous_effects = previous

    def side_effects(self, effects):
        """登记本同步站点调用失败时可公开的部分效果。"""
        from .visibility import synchronous_side_effect_fields

        with self.lock:
            if self._synchronous_effects is None:
                raise RuntimeError("No synchronous station call is executing")
            self._synchronous_effects.update(synchronous_side_effect_fields(effects, self.workcell.ports))

    def _set_time(self, now_us):
        """Move the ledger, then bring the kernel to the float of that ledger point.

        The kernel may already stand at its own event time, less than 1 us past it.
        """
        if type(now_us) is not int or not self._now_us <= now_us <= MAX_TIME_US:
            raise ValueError("Invalid time target")
        if self._storex_clock is not None:
            clock = self.workcell.clock
            clock.advance_to(max(self.workcell.time_s, clock.time_s, to_seconds(now_us)))
        self._now_us = now_us
        self.workcell.time_s = max(self.workcell.time_s, self.workcell.clock.time_s, to_seconds(now_us))
        self._advance_layers(to_seconds(now_us))

    def _advance_layers(self, native_s, devices=None):
        """H10：把声明了 advance 的调用层推进到 native_s（调用层秒数）。只传比上次更大的值。

        devices 为 None 时推进全部，否则只推进这些设备的登记。没有设备声明时什么也不做。
        """
        for hook in self._clock_hooks:
            device, station, obj, reached = hook
            if (devices is None or device in devices) and native_s > reached:
                station.advance(obj, native_s)
                hook[3] = native_s
                job = self.active_job(device)
                if job is not None and (previous_count := job.progress_count) is not None:
                    job.record = station.job_record(obj, device, job.kernel_id)
                    if (current_count := job.progress_count) is not None and current_count > previous_count:
                        job.released_seq = None

    def charge(self, costs):
        self.require_budget(costs)
        for key, amount in costs.items():
            self.spent[key] += amount

    def admit_batch(self):
        if "batches" in self.limits:
            self.charge({"batches": 1})

    def open_log(self, interface):
        if not self._opened:
            self.log.append("session_open", time_s=self.time_s, interface=interface, session_id=self.session_id,
                            opened_at=self.opened_at, budget_initial=log_budget(self.limits),
                            **({"max_batches": self.limits["batches"]} if "batches" in self.limits else {}))
            self._opened = True

    def close(self, *, reason="disconnected", interface="cli"):
        """Seal the session and freeze unfinished jobs at the current virtual time."""
        if getattr(self, "world_backend", "legacy") == UNIFIED_WORLD_BACKEND:
            close_unified_session(self, reason=reason, interface=interface)
            return
        from .visibility import public_result

        with self.lock:
            if self._closed:
                return
            if reason not in CLOSE_REASONS or interface not in ("cli", "mcp"):
                raise ValueError("Invalid session close reason or interface")
            self.open_log(interface)
            self.sealed = True
            if not self.clock_overflow:
                self.workcell.settle()
            interrupted = {}
            for job in self.jobs.values():
                if job.status != "running":
                    continue
                stop = job.spec.cancel if job.spec is not None else None
                if is_external(job):
                    # H9：可取消的外部作业由 Station.stop 在当前时点停下，不可取消的照原样冻结。
                    if stop is not None and not self.clock_overflow:
                        job.record = self.station(job.device).stop(self.station_object(job.device), job.device,
                                                                   job.kernel_id)
                elif stop is not None and not self.clock_overflow:
                    # The stop settles effects already applied at the cutoff,
                    # without a new action attempt or any future device effects.
                    job.record = getattr(self.device_object(job.device), stop)(now_s=self.workcell.time_s)
                if job.generator is not None:
                    job.generator.close()
                    job.generator = None
                # A running reader owns a detached plate view and forbids swapping
                # it out. Keep that view frozen while the Workcell retains the sample.
                job.restore_reader = None
                job.status = "aborted"
                job.ended_at = self.exact_time()
                interrupted[job.handle] = public_result(job)
            final_state = self.public_snapshot()
            final_state["interrupted_jobs"] = interrupted
            self.log.append("session_close", time_s=self.time_s, interface=interface, reason=reason,
                            closed_at=utc_timestamp(), budget_remaining=log_budget(self.remaining()),
                            final_state=final_state)
            self._closed = True

    def job(self, handle):
        if handle not in self.jobs:
            raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle",
                                 "use a job handle returned by call or status")
        return self.jobs[handle]

    def device_object(self, device):
        return self.workcell.readers.get(device) or self.workcell.plate_devices.get(device)

    def station_object(self, device):
        """适配器 setup 返回的设备对象，没有则为 None。"""
        return self.station_objects.get(device)

    @contextmanager
    def nominal_wells_at(self, device):
        """Edit the nominal wells of the plate seated for an in-kernel station job."""
        cell = self.workcell
        if not self.multi_plate:
            yield cell.nominal_ul
            return
        pid = self.device_object(device).inspect()["plate_id"]
        wells = cell.public_well_volumes_of(pid)
        yield wells
        cell.set_nominal_wells(pid, wells)

    def station(self, device):
        """Return this device instance's selected command and view registration."""
        asset = self.workcell.devices[device]["asset"]
        mode = self._cli_modes.get(device)
        station = stations.station_for(asset, self.access, opt_in=device in self._cli_enabled, mode=mode)
        if station is not None and device in self._access_durations:
            return replace(station, access_duration_s=self._access_durations[device])
        return station

    def cli_enabled(self, device):
        """Return True when this device instance opted into CLI station registration."""
        return device in self._cli_enabled

    def cli_mode(self, device):
        """Return this device instance's explicit layout cli_mode, or None."""
        return self._cli_modes.get(device)

    def exposes_shaker_commanded_speed(self):
        """Return True when plate_shaker shake jobs expose commanded_speed_rpm."""
        return True

    def multi_plate_transfer_enabled(self, device):
        """Return True when a single-channel liquid_handler opted into multi-plate transfer."""
        return device in self._multi_plate_transfer_devices

    def multi_plate_transfer_devices(self):
        """Sorted list of single-channel liquid_handler devices with multi-plate transfer enabled."""
        return sorted(self._multi_plate_transfer_devices)

    def access_duration_s(self, device):
        """开关门盖、托盘和装卸配重的耗时（秒）：实例键优先，其次 Station 字段，最后全局默认值。"""
        if device in self._access_durations:
            return self._access_durations[device]
        station = self.station(device)
        if station is not None and station.access_duration_s is not None:
            return float(station.access_duration_s)
        return float(station_common.access_duration())

    def active_job(self, device=None):
        return next((job for job in self.jobs.values()
                     if job.status == "running" and (device is None or job.device == device)), None)

    def exact_time(self):
        """Ledger time in whole microseconds."""
        return self._now_us

    def elapsed_since(self, start_us):
        """Tracked elapsed time, including a representable duration at terminal overflow."""
        if not self.clock_overflow or self._closed:
            return clock_difference(self._now_us, start_us)
        end = self.workcell.time_s
        if isfinite(end):
            elapsed_us = to_microseconds(end) - start_us
            if 0 <= elapsed_us <= MAX_TIME_US:
                return to_seconds(elapsed_us)
        return None

    def wait_target(self, duration_s):
        """Ledger point after a duration that the command boundary already quantized."""
        return self._now_us + to_microseconds(duration_s)

    def register_job(self, device, action, measurement, generator, record, kernel_id, duration, restore, *,
                     spec=None, values=None, settings=None):
        """Book a kernel job on the ledger.

        duration is the commanded duration in seconds when the caller fixes it,
        and None when the kernel derives it.
        """
        handle = f"job-{len(self.jobs) + 1}"
        start = self.exact_time()
        if duration is None:
            planned = max(start, to_microseconds(record["expected_finish_s"]))
        else:
            planned = self.wait_target(duration)
        due, native_due = planned, record["expected_finish_s"]
        if record["status"] != "running":
            due, native_due = start, record["finished_s"]
        elif device in self.workcell.plate_devices:
            obj = self.device_object(device)
            fault = obj.truth()["jobs"][kernel_id]
            if fault["fault"] in obj.midrun_faults:
                native_due = fault["fault_s"]
                # A mid-run fault is booked after the start point, at the latest at the planned end.
                due = min(planned, max(start + 1, to_microseconds(native_due)))
        # Every ledger point before due must map at or before the kernel event and
        # every later one after it. Whole microseconds are 1 us apart.
        if abs(native_due - to_seconds(due)) > KERNEL_EVENT_TOLERANCE_S:
            raise RuntimeError("Kernel job time disagrees with the microsecond ledger")
        commanded_speed = None
        if (action == "shake" and self.workcell.devices[device]["asset"] == "plate_shaker"
                and self.exposes_shaker_commanded_speed()):
            commanded_speed = record["parameters"]["speed_rpm"]
        job = Job(handle, device, action, measurement, generator, record, kernel_id, start, planned, due,
                  native_due, restore_reader=restore, spec=spec, values=deepcopy(values), settings=deepcopy(settings),
                  commanded_speed_rpm=commanded_speed)
        self.jobs[handle] = job
        return job

    def _external_times(self, job, record):
        """H9：外部作业的账本到期点、计划到期点和调用层结束秒数。运行中的作业用 job_end 在深拷贝上预演。"""
        station = self.station(job.device)
        if record["status"] == "running":
            native_end = station.job_end(self.station_object(job.device), job.device, job.kernel_id)
        else:
            native_end = record["finished_s"]
        due = to_microseconds(native_end)
        if due < self._now_us:
            raise RuntimeError("External job end is before the ledger point")
        if abs(native_end - to_seconds(due)) > KERNEL_EVENT_TOLERANCE_S:
            raise RuntimeError("Kernel job time disagrees with the microsecond ledger")
        planned = max(due, job.started_at, to_microseconds(record["expected_finish_s"]))
        return due, planned, native_end

    def register_external_job(self, device, action, kernel_id, *, values, settings):
        """H9：登记调用层上已经启动的作业。到期点由 Station.job_end 预演，见 stations/common.py。"""
        station = self.station(device)
        record = station.job_record(self.station_object(device), device, kernel_id)
        start = self.exact_time()
        job = Job(f"job-{len(self.jobs) + 1}", device, action.name, action.measurement, None, record, kernel_id,
                  start, start, start, float(record.get("finished_s") or 0.0), spec=action, values=deepcopy(values),
                  settings=deepcopy(settings), faults=deepcopy(station.faults))
        job.due_at, job.planned_at, job.native_due_s = self._external_times(job, record)
        self.jobs[job.handle] = job
        return job

    def refresh_external_jobs(self, *, exclude=None):
        """H9：调用层上有动作之后，重算全部运行中外部作业的到期点，结算已经到期的。没有外部作业时什么也不做。

        exclude 是刚登记、到期点已经算过的作业句柄，不再预演一次。
        """
        running = [job for job in self.jobs.values() if job.status == "running" and is_external(job)]
        if not running:
            return []
        for job in running:
            if job.handle == exclude:
                continue
            record = self.station(job.device).job_record(self.station_object(job.device), job.device, job.kernel_id)
            job.record = record
            job.due_at, job.planned_at, job.native_due_s = self._external_times(job, record)
        return self.advance_to(self._now_us)

    def _finish_external(self, job, cancelled):
        """H9：外部作业到期或取消。不走生成器：先把调用层推进到自己的结束点，再读终态记录。"""
        station = self.station(job.device)
        job.ended_at = self.exact_time() if cancelled else job.due_at
        try:
            if not cancelled:
                self._advance_layers(job.native_due_s, devices=(job.device,))
            job.record = station.job_record(self.station_object(job.device), job.device, job.kernel_id)
            status = job.record["status"]
            if status == "running":
                raise RuntimeError("External job did not end at its forecast end")
            job.status = "cancelled" if cancelled and status in STOPPED_STATUSES else status
        except Exception:
            job.status = "failed"
            raise
        finally:
            self._set_time(max(self._now_us, job.ended_at))

    def finish(self, job, *, cancelled=False):
        if is_external(job):
            self._finish_external(job, cancelled)
            spec = job.spec
            if spec.settle is not None and job.status in SETTLED_STATUSES:
                spec.settle(self, job.device, self.settled_job(job))
            return
        obj = self.device_object(job.device)
        native_time_before = self.workcell.time_s
        job.ended_at = self.exact_time() if cancelled else job.due_at
        try:
            if job.device in self.workcell.plate_devices and not cancelled:
                # Stop at a mid-run fault before the kernel generator considers its nominal deadline.
                obj.advance_to(job.native_due_s)
            for event, record in job.generator:
                if record is not None:
                    job.record = record
                elif "device_job" in event:
                    job.record = event["device_job"]
            job.status = "cancelled" if cancelled and job.record["status"] == "stopped" else job.record["status"]
        except Exception:
            job.status = "failed"
            raise
        finally:
            self.workcell.time_s = max(native_time_before, self.workcell.time_s)
            self._set_time(job.ended_at)
            job.generator = None
            if job.restore_reader is not None:
                job.restore_reader()
                job.restore_reader = None
        # H1：作业进入终态后调用一次 settle。内核生成器抛出内部异常时上面已经重新抛出，不调用。
        spec = job.spec
        if isinstance(spec, StationAction) and spec.settle is not None and job.status in SETTLED_STATUSES:
            spec.settle(self, job.device, self.settled_job(job))

    def settled_job(self, job):
        """交给 settle 的公开作业记录。测量作业只给作业视图，不给读数，名义账本不能先于释放依赖读数。"""
        from .visibility import public_job, public_result

        return {"job": job.handle, "device": job.device, "action": job.action, "status": job.status,
                "values": deepcopy(job.values), "settings": deepcopy(job.settings),
                "result": public_job(job) if job.measurement else public_result(job)}

    def advance_to(self, target):
        """Advance the ledger to a whole-microsecond target, settling jobs in due order.

        Jobs due at the same point settle in the order they were started.
        """
        if type(target) is not int or not self._now_us <= target <= MAX_TIME_US:
            raise ValueError("Invalid time target")
        finished = []
        # sorted is stable and jobs keeps registration order.
        pending = sorted((job for job in self.jobs.values() if job.status == "running"), key=lambda job: job.due_at)
        for job in pending:
            if job.due_at > target:
                break
            self.finish(job)
            finished.append(job.handle)
            self.workcell.settle()
        self._set_time(target)
        self.workcell.settle()
        return finished

    def evaluator_state(self):
        """Evaluator-only reference data and current true stock ledger."""
        if getattr(self, "world_backend", "legacy") == UNIFIED_WORLD_BACKEND:
            with self.lock:
                return unified_evaluator_state(self)
        with self.lock:
            state = {"configuration": deepcopy(self._hidden_config), "budget_limits": dict(self.limits),
                     "actual_stock_ul": dict(self.workcell.actual_stock_volumes)}
            if self.multi_plate:
                state["extra_plates"] = {pid: asdict(plate) for pid, plate in self.workcell.extra_plates.items()}
            # 适配器的评估方记录，只进评估方日志。没有适配器声明时不加这个键。
            records = {}
            for device in sorted(self.workcell.devices):
                station = self.station(device)
                if station is not None and station.evaluator_state is not None:
                    records[device] = deepcopy(station.evaluator_state(self.station_object(device)))
            # H3：configure 的返回值并入 stations[设备]["configured"]。
            for device, record in sorted(self._configured.items()):
                records[device] = {**records.get(device, {}), "configured": deepcopy(record)}
            if records:
                state["stations"] = records
            return state

    def public_snapshot(self, *, include_command_specs=False):
        if getattr(self, "world_backend", "legacy") == UNIFIED_WORLD_BACKEND:
            with self.lock:
                return unified_public_snapshot(self, include_command_specs=include_command_specs)
        from .visibility import public_snapshot

        with self.lock:
            return public_snapshot(self, include_command_specs=include_command_specs)

    def station_config(self, device):
        """H2：场景 [hidden.stations.<设备 ID>] 的副本，附场景种子 seed。没有这张表时只有 seed。

        只给适配器的 configure（经 config 参数）、setup、apply、settle 这类执行钩子用，结果不能进入 agent 可见输出。
        """
        if device not in self._layout_devices:
            raise KeyError(device)
        return deepcopy(self._station_configs.get(device, {})) | {"seed": self._seed}

    def station_parameters(self):
        """Layout instance parameters captured before hidden preparation."""
        return deepcopy(self._station_parameters)

    def evaluator_jsonl(self):
        with self.lock:
            return self.log.evaluator_jsonl()
