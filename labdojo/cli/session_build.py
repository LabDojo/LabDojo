"""CLI 会话场景构建、清单、配置与工站校验子系统（从 labdojo.cli.session 拆出）。

本模块承载会话常量、清单/时钟/配置辅助函数、Job 数据结构，以及从 Session 初始化、
工站配置、Workcell 构建、初板入座与工站作业登记校验拆出的无状态构建辅助。
严禁顶层导入 labdojo.cli.session（零循环依赖），并通过 _session_attr / _resolve /
_resolve_imported 薄门面动态解析，全面兼容既有测试对 labdojo.cli.session.<symbol>
及其源模块符号的 monkeypatch，且绝不污染本模块全局。
"""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
from math import isfinite
from pathlib import Path
import subprocess as _subprocess
from subprocess import DEVNULL, CalledProcessError, check_output
import sys
import tomllib
from typing import Generator

from labdojo.paths import ROOT
from labdojo.simulator import liquid_model, pipetting, run_workcell as _run_workcell, sample_clock
from labdojo.simulator.device_commands import DefinedExecutionError
from labdojo.simulator.run_workcell import Workcell, load_toml

from . import fingerprint as _fingerprint, stations, units as _units
from .fingerprint import cli_evaluation_version, cli_fingerprint_files
from .log import ActionLog
from .stations import common as _station_common
from .stations.common import CONFIGURABLE_WORKFLOW, WORKCELL_FACTORIES, StationAction
from .unified_world import (
    UNIFIED_WORLD_BACKEND,
    UNIFIED_WORLD_SCHEMA_VERSION,
    UnifiedWorldConfigError,
    build_unified_world_session,
    load_raw_toml,
    resolve_layout_path,
)
from .units import MAX_TIME_US, to_microseconds, to_seconds


def _session_attr(name):
    mod = sys.modules.get("labdojo.cli.session")
    if mod is None:
        from . import session as mod
    return getattr(mod, name)


def _resolve(name):
    local = globals()[name]
    mod = sys.modules.get("labdojo.cli.session")
    if mod is not None and hasattr(mod, name):
        from_sess = getattr(mod, name)
        if from_sess is not _ORIGINALS.get(name):
            return from_sess
    return local


def _resolve_imported(name, source_mod):
    orig = _ORIGINALS.get(name)
    mod = sys.modules.get("labdojo.cli.session")
    if mod is not None and hasattr(mod, name):
        from_sess = getattr(mod, name)
        if from_sess is not orig:
            return from_sess
    if hasattr(source_mod, name):
        from_src = getattr(source_mod, name)
        if from_src is not orig:
            return from_src
    return globals()[name]


def load_session_toml(path, *, label):
    """Classify failures only while reading a caller-supplied input file."""
    try:
        return _resolve_imported("load_toml", _run_workcell)(path)
    except FileNotFoundError:
        raise UnifiedWorldConfigError("MissingConfig", f"{label} file not found") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise UnifiedWorldConfigError("InvalidToml", f"Failed to parse {label} TOML") from None
    except OSError:
        raise UnifiedWorldConfigError("InvalidConfig", f"Cannot read {label} file") from None


class LegacySessionConfigError(UnifiedWorldConfigError):
    """Mark an existing legacy configuration rejection without changing its text."""

    def __init__(self, message):
        super().__init__("InvalidConfig", message)

    def __str__(self):
        return self.message


def validate_legacy_scenario(public, hidden):
    required = {"id", "version", "brief", "layout", "clock", "start_port", "plate", "stocks", "initial_wells"}
    if not required <= public.keys() or not isinstance(hidden, Mapping) or "seed" not in hidden:
        raise UnifiedWorldConfigError("MissingConfig", "Scenario is missing required fields")


def validate_legacy_layout(layout):
    if not {"schema_version", "id", "devices", "ports", "routes"} <= layout.keys():
        raise UnifiedWorldConfigError("MissingConfig", "Layout is missing required fields")
    if type(layout["schema_version"]) is not int or layout["schema_version"] != 1:
        raise LegacySessionConfigError("Unsupported workcell or workflow schema version")
    if not isinstance(layout["devices"], Mapping) or not isinstance(layout["ports"], Mapping):
        raise UnifiedWorldConfigError("InvalidConfig", "Invalid layout schema")


DEFAULT_SCENARIO = ROOT / "examples" / "preview.toml"
COUNTERS = ("actions", "reads", "moves", "recovery_attempts", "time_s", "tips", "inventory", "batches")
PILOT_ASSETS = frozenset(("liquid_handler", "plate_mover", "absorbance_reader", "rgb_imager", "plate_shaker"))
CLOSE_REASONS = frozenset(("submitted", "disconnected", "timeout", "budget_exhausted", "internal_error"))


# Kernel event times are booked at the nearest microsecond, so they sit within
# half a microsecond of the ledger point plus float rounding. Three quarters
# keeps every other ledger point strictly on its own side of the event.
KERNEL_EVENT_TOLERANCE_S = 0.75e-6


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat()


def _input_manifest(scenario, layout, catalog):
    """Bind the effective configuration, including instances outside the source tree."""
    def encode(value):
        # Preserve input mapping order through the sorted action log serialization.
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def digest(value):
        return sha256(value.encode("utf-8")).hexdigest()

    scenario_json = encode(scenario)
    layout_manifest = {"path": scenario["public"]["layout"], "sha256": digest(encode(layout))}
    if any("cli_enabled" in instance for instance in layout["devices"].values()):
        layout_manifest["schema_version"] = layout["schema_version"]
    manifest = {
        "fingerprint_algorithm": "sha256-path-nul-file-sha256",
        "fingerprint_files": _resolve_imported("cli_fingerprint_files", _fingerprint)(),
        "scenario_json": scenario_json,
        "scenario_sha256": digest(scenario_json),
        "layout": layout_manifest,
        "catalog": {"path": "instrument_assets.toml", "sha256": digest(encode(catalog))},
    }
    inert_rcf = scenario["public"].get("inert_bead_rcf") is True
    if inert_rcf:
        # The new opt-in model binds the exact implementation even when the
        # public CLI version is equivalent for all existing scenarios.
        manifest["inert_bead_rcf_source_sha256"] = _fingerprint.fingerprint_files(manifest["fingerprint_files"])
    if scenario.get("hidden", {}).get("inert_depth_draw_v1"):
        raise ValueError("Pilot-only extensions are unavailable in the research preview")
    return manifest


def source_revision():
    """Never use a Git parent of a virtual environment as the simulator revision."""
    if (ROOT.parent / ".git").exists() and (ROOT.parent / "pyproject.toml").is_file():
        try:
            return _resolve_imported("check_output", _subprocess)(
                ("git", "rev-parse", "HEAD"), cwd=ROOT, encoding="ascii", stderr=DEVNULL,
            ).strip()
        except (OSError, CalledProcessError):
            pass
    # A wheel has no Git tree. Use its public content identity.
    return _fingerprint.cli_public_evaluation_version()


def clock_difference(end_us, start_us):
    """Whole-microsecond difference, converted once for a receipt."""
    return _resolve_imported("to_seconds", _units)(end_us - start_us)


def kernel_duration_target(now_us, native_time_s, duration):
    """Return the ledger target and native time of a predicted kernel end."""
    native_target = native_time_s + duration
    max_time_us = _resolve_imported("MAX_TIME_US", _units)
    if not isfinite(native_target) or native_target > _resolve_imported("to_seconds", _units)(max_time_us):
        raise DefinedExecutionError("BudgetExhausted", "time_s budget exhausted",
                                    "stay within representable simulation time")
    return max(now_us, _resolve_imported("to_microseconds", _units)(native_target)), native_target


def _whitelisted_factory(factory):
    """H4：工厂必须是白名单里某个公开名字指向的对象。只导入名字与工厂所在模块一致的条目。"""
    module_name = getattr(factory, "__module__", None)
    for module, name in _resolve_imported("WORKCELL_FACTORIES", _station_common):
        if module == module_name and getattr(import_module(module), name, None) is factory:
            return True
    return False


def hidden_station_configs(hidden, devices):
    """H2：核对场景 [hidden.stations] 并返回副本。设备必须在布局里，seed 是保留键。"""
    configs = hidden.get("stations", {})
    if not isinstance(configs, dict):
        raise LegacySessionConfigError("hidden.stations must be a table of device tables")
    for device, config in configs.items():
        if device not in devices:
            raise LegacySessionConfigError(f"Unknown device in scenario hidden stations: {device}")
        if not isinstance(config, dict):
            raise LegacySessionConfigError(f"hidden.stations.{device} must be a table")
        if "seed" in config:
            raise LegacySessionConfigError(f"hidden.stations.{device}.seed is reserved; station_config adds the scenario seed")
    return deepcopy(configs)


def _json_record(value, message):
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(message) from None
    return deepcopy(value)


def _clock_workflow_options(public):
    options = {}
    clock = public["clock"]
    if "content_history" in public:
        value = public["content_history"]
        if type(value) is not str or value not in sample_clock.CONTENT_HISTORIES:
            raise LegacySessionConfigError("content_history must be 'legacy' or 'event_settled'")
        if value == "event_settled" and clock != "integrated":
            raise LegacySessionConfigError("content_history 'event_settled' requires clock 'integrated'")
        options["content_history"] = value
    if "time_model" in public:
        value = public["time_model"]
        if type(value) is not int or value not in sample_clock.MODELS:
            raise LegacySessionConfigError("time_model must be 1 or 2")
        if value == 2 and clock != "integrated":
            raise LegacySessionConfigError("time_model 2 requires clock 'integrated'")
        options["time_model"] = value
    for option in ("inert_bead_resuspension", "inert_bead_rcf"):
        if option in public:
            options[option] = public[option]
    return options


def _valid_access_duration(value, label):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise LegacySessionConfigError(f"Invalid {label}: must be a finite nonnegative number")
    return float(value)


def _require_multi_plate_layout(layout):
    # MC3-2：全部七个专用转运站均已支持多板转运，保留入口供布局准入扩展。
    _ = layout


def log_budget(values):
    """Schema v1 requires eight numeric keys. Zero fills omitted, unlimited counters."""
    return {key: values.get(key, 0) for key in _resolve("COUNTERS")}


@dataclass
class Job:
    handle: str
    device: str
    action: str
    measurement: bool
    generator: Generator | None
    record: dict
    kernel_id: str
    # Whole microseconds on the session ledger.
    started_at: int
    planned_at: int
    due_at: int
    # The kernel's own float for the due event, within 1 us of due_at.
    native_due_s: float
    ended_at: int | None = None
    restore_reader: object = None
    status: str = "running"
    released_seq: int | None = None
    # 动作登记（试点 Action 或 StationAction）：停止方法、部分效果字段和结果投影都从它取。
    spec: object = None
    # 受理时的规范化入参和设置副本，只交给 StationAction.settle。
    values: dict | None = None
    settings: dict | None = None
    # H9：外部作业所在设备登记的故障表，失败作业的 error 在这里时公开为 error_id。其他作业为 None。
    faults: dict | None = None
    # Progressive jobs can publish successive cumulative snapshots, including delayed request retries.
    progress_releases: dict[int, int] = field(default_factory=dict)
    commanded_speed_rpm: float | None = None

    @property
    def progress_count(self):
        if isinstance(self.spec, StationAction) and self.spec.progress_result is not None:
            if not isinstance(self.record, dict):
                return None
            items = self.record.get(self.spec.progress_result)
            if isinstance(items, (list, tuple)):
                return len(items)
        return None


def is_external(job):
    """H9：作业是否跑在适配器自己的调用层上。"""
    return isinstance(job.spec, StationAction) and job.spec.external


def _parse_handling_config(public, hidden, clock_options):
    handling = public.get("handling", {})
    if not isinstance(handling, dict):
        raise LegacySessionConfigError("Invalid handling configuration")
    access = handling.get("access", "implicit")
    if access not in ("implicit", "explicit"):
        raise LegacySessionConfigError("Invalid handling access mode")
    staged = handling.get("staged_transfer", False)
    if type(staged) is not bool:
        raise LegacySessionConfigError("handling.staged_transfer must be a boolean")
    fail_dispense = hidden.get("fail_dispense")
    if fail_dispense is not None:
        if not staged:
            raise LegacySessionConfigError("hidden.fail_dispense requires public.handling.staged_transfer = true")
        if type(fail_dispense) is not int or fail_dispense < 1:
            raise LegacySessionConfigError("hidden.fail_dispense must be a positive integer")
    if staged:
        for option in ("inert_bead_resuspension", "inert_bead_rcf"):
            if clock_options.get(option):
                raise LegacySessionConfigError(f"handling.staged_transfer does not support {option}")
        if "environment" not in public:
            raise LegacySessionConfigError("handling.staged_transfer requires public.environment")
        if clock_options.get("content_history") != "event_settled":
            raise LegacySessionConfigError("handling.staged_transfer requires content_history = 'event_settled'")
        if clock_options.get("time_model", 1) != 1:
            raise LegacySessionConfigError("handling.staged_transfer requires time_model = 1")
    return access, staged, fail_dispense


def _resolve_layout_stations(layout, access, staged_transfer):
    stations_mod = _resolve("stations")
    pilot_assets = _resolve("PILOT_ASSETS")
    valid_dur = _resolve("_valid_access_duration")
    registered, enabled_devices, asset_modes = {}, set(), {}
    cli_modes = {}
    multi_plate_transfer_devices = set()
    for device, instance in layout["devices"].items():
        if not isinstance(instance, Mapping) or not isinstance(instance.get("asset"), str):
            raise LegacySessionConfigError("Invalid layout device definition")
        asset = instance["asset"]
        if "multi_plate_transfer" in instance:
            mpt = instance["multi_plate_transfer"]
            if type(mpt) is not bool:
                raise LegacySessionConfigError(f"{device}.multi_plate_transfer must be a boolean")
            if mpt:
                if asset != "liquid_handler":
                    raise LegacySessionConfigError(f"{device}.multi_plate_transfer is only supported on liquid_handler")
                if staged_transfer:
                    raise LegacySessionConfigError("multi_plate_transfer does not support staged_transfer")
                multi_plate_transfer_devices.add(device)
        enabled = instance.get("cli_enabled", False)
        if type(enabled) is not bool:
            raise LegacySessionConfigError(f"{device}.cli_enabled must be a boolean")
        mode = None
        if "cli_mode" in instance:
            mode = instance["cli_mode"]
            if not isinstance(mode, str) or not mode.strip():
                raise LegacySessionConfigError(f"{device}.cli_mode must be a nonempty string")
            if not enabled:
                raise LegacySessionConfigError(f"{device}.cli_mode requires cli_enabled = true")
            mode = cli_modes[device] = mode.strip()
            if stations_mod.registered_for(asset, opt_in=True, mode=mode) is None:
                raise LegacySessionConfigError(f"Unknown cli_mode {mode!r} for {device} ({asset})")
        prior = asset_modes.setdefault(asset, (enabled, mode))
        if prior != (enabled, mode) and (prior[1] is not None or mode is not None):
            raise LegacySessionConfigError(f"Conflicting CLI modes for instances of {asset}")
        if enabled:
            if stations_mod.station_for(asset, access, opt_in=True, mode=mode) is None:
                raise LegacySessionConfigError(f"No opt-in CLI station for {device} in {access} mode")
            enabled_devices.add(device)
        station = stations_mod.registered_for(asset, opt_in=enabled, mode=mode)
        if asset not in pilot_assets and station is None:
            raise LegacySessionConfigError(f"Unsupported pilot asset {asset}")
        registered[device] = station
    access_durations = {}
    for device, instance in layout["devices"].items():
        if "access_duration_s" in instance:
            access_durations[device] = valid_dur(
                instance["access_duration_s"], f"{device}.access_duration_s",
            )
        station = registered[device]
        if station is not None and station.access_duration_s is not None:
            valid_dur(station.access_duration_s, f"{station.asset}.access_duration_s")
    return (
        registered,
        frozenset(enabled_devices),
        cli_modes,
        frozenset(multi_plate_transfer_devices),
        access_durations,
        asset_modes,
    )


def _load_session_catalog(layout, registered, enabled_devices, asset_modes):
    from .devices import validate_device_bounds

    stations_mod = _resolve("stations")
    catalog = _resolve_imported("load_toml", _run_workcell)(ROOT / "instrument_assets.toml")["instruments"]
    # 只补当前布局用到的额外条目，不覆盖内置目录。
    used_assets = {instance["asset"] for instance in layout["devices"].values()}
    enabled_assets = {layout["devices"][device]["asset"] for device in enabled_devices}
    for asset in sorted(used_assets - catalog.keys()):
        # Workcell 共用每个资产的物理目录。启用实例需要可执行登记的端口与能力。
        candidates = (stations_mod.registered_for(asset, opt_in=True, mode=asset_modes[asset][1])
                      if asset in enabled_assets else None,
                      stations_mod.registered_for(asset))
        entry = next((station.catalog_entry for station in candidates
                      if station is not None and station.catalog_entry is not None), None)
        if entry is not None:
            catalog[asset] = deepcopy(entry())
    # 在生成清单和初始化内核前报出具体界限，避免非有限值先触发通用序列化错误。
    for device, instance in layout["devices"].items():
        validate_device_bounds(device, instance, catalog, registered[device])
    return catalog


def _parse_budget_and_pricing(public):
    counters = _resolve("COUNTERS")
    for field in ("budget", "pricing"):
        if field in public and not isinstance(public[field], Mapping):
            raise LegacySessionConfigError(f"{field} must be a table")
    limits = dict(public.get("budget", {}))
    for key, limit in limits.items():
        if (key not in counters or key == "batches"
                or type(limit) not in ((int, float) if key == "time_s" else (int,))
                or not isfinite(limit) or limit < 0):
            raise LegacySessionConfigError(f"Invalid budget counter {key}")
    if "max_batches" in public:
        limit = public["max_batches"]
        if type(limit) is not int or limit < 0:
            raise LegacySessionConfigError("max_batches must be a nonnegative integer")
        limits["batches"] = limit
    pricing = {"set_actions": False, "cancel_actions": False, "wait_actions": 0,
               "transfer_actions": "command"} | public.get("pricing", {})
    if (type(pricing["set_actions"]) is not bool or type(pricing["cancel_actions"]) is not bool
            or type(pricing["wait_actions"]) is not int or pricing["wait_actions"] < 0
            or pricing["transfer_actions"] not in ("command", "dispense")):
        raise LegacySessionConfigError("Invalid pilot pricing")
    return limits, pricing


def _prepare_device_faults(layout, hidden, registered):
    reader_optics = {}
    faults = deepcopy(hidden.get("faults", {}))
    for device, instance in layout["devices"].items():
        asset = instance["asset"]
        configured = faults.pop(device, {})
        station = registered[device]
        if asset == "absorbance_reader" or (station is not None and station.reader_kernel == "absorbance_reader"):
            if len(configured) > 1 or any(value != "read_failed" for value in configured.values()):
                raise ValueError("The pilot reader supports one indexed read fault")
            reader_optics[device] = {"timed": True}
            if instance.get("cli_mode") == "official_ops" and asset == "absorbance_reader":
                reader_optics[device]["official_ops"] = True
                station_hidden = (hidden.get("stations") or {}).get(device) or {}
                opt_z = station_hidden.get("optimal_focal_height_mm", instance.get("optimal_focal_height_mm"))
                if opt_z is not None:
                    reader_optics[device]["optimal_focal_height_mm"] = float(opt_z)
            if configured:
                index = int(next(iter(configured)))
                if index < 1:
                    raise ValueError("Invalid reader fault index")
                reader_optics[device]["fault_on_read"] = index
        elif station is not None and station.prepare is not None:
            station.prepare(device, instance, configured)
        elif configured:
            if asset not in ("rgb_imager", "plate_shaker") and station is None:
                raise ValueError("This device does not support configured pilot faults")
            instance["faults"] = configured
    if faults:
        raise ValueError("Unknown device in scenario faults")
    return reader_optics


def _build_workflow_dict(task, public, hidden, clock_options, staged_transfer, reader_optics):
    workflow = {name: public[name] for name in ("start_port", "clock", "plate", "stocks", "initial_wells")}
    if clock_options.get("inert_bead_resuspension") is True:
        for name, actual_ul in hidden.get("actual_stock_ul", {}).items():
            declared_ul = public["stocks"].get(name, {}).get("volume_ul")
            if (type(actual_ul) in (int, float) and type(declared_ul) in (int, float)
                    and actual_ul > declared_ul):
                raise ValueError("inert_bead_resuspension stock inventory must not exceed declared volume")
    if "environment" in public:
        workflow["environment"] = public["environment"]
    workflow.update(clock_options)
    if "extra_plates" in public:
        if staged_transfer:
            raise ValueError("staged_transfer does not support extra_plates")
        workflow["extra_plates"] = public["extra_plates"]
    if staged_transfer:
        liquid = {"model": "error", "machine": "mild"}
    else:
        machine = pipetting.with_pipetting(liquid_model.sample_machine(hidden["seed"], "mild"))
        liquid = {"model": "error", "machine": machine}
    workflow.update(id=task, schema_version=1, seed=hidden["seed"], steps=[], reader_optics=reader_optics,
                    liquid=liquid)
    return workflow


def _configure_stations_impl(layout, workflow, registered, station_config_fn):
    """H3：在建内核之前调用 Station.configure，核对它只改了允许的部分，返回评估方记录。"""
    configurable = _resolve_imported("CONFIGURABLE_WORKFLOW", _station_common)
    json_rec = _resolve("_json_record")
    configured = {}
    for device in sorted(layout["devices"]):
        station = registered[device]
        if station is None or station.configure is None:
            continue
        fixed_layout = deepcopy({key: value for key, value in layout.items() if key != "devices"})
        other_devices = deepcopy({key: value for key, value in layout["devices"].items() if key != device})
        fixed_workflow = deepcopy({key: value for key, value in workflow.items()
                                   if key not in configurable})
        record = station.configure(device, layout, workflow, station_config_fn(device))
        if (deepcopy({key: value for key, value in layout.items() if key != "devices"}) != fixed_layout
                or {key: value for key, value in layout["devices"].items() if key != device} != other_devices
                or device not in layout["devices"]
                or {key: value for key, value in workflow.items() if key not in configurable}
                != fixed_workflow):
            raise ValueError(f"Station configure for {device} ({station.asset}) may only change the workflow keys "
                             f"{', '.join(configurable)} and its own layout instance")
        if record is not None:
            if not isinstance(record, dict):
                raise ValueError(f"Station configure for {device} ({station.asset}) must return a dict or None")
            configured[device] = json_rec(
                record, f"Station configure for {device} ({station.asset}) must return a JSON-serializable record")
    return configured


_WORKCELL_OFFICIAL_OPS_ASSETS = frozenset((
    "qpcr_cycler",
    "microvolume_uv",
    "protein_bli",
    "protein_nanodsf",
    "protein_sec",
    "cell_imager",
    "centrifuge",
    "incubated_shaker",
    "plate_incubator",
    "plate_shaker",
    "plate_washer",
))


def official_ops_device_options(layout, hidden):
    """Build public Workcell device_options kwargs for opt-in official_ops plate devices."""
    options = {}
    stations_hidden = hidden.get("stations") or {}
    for device, instance in layout["devices"].items():
        if instance.get("cli_mode") != "official_ops":
            continue
        asset = instance["asset"]
        if asset not in _WORKCELL_OFFICIAL_OPS_ASSETS:
            continue
        station_cfg = stations_hidden.get(device) or {}
        opts = {"official_ops": True}
        if asset == "plate_incubator":
            opts["water_pan_empty"] = bool(
                station_cfg.get("water_pan_empty", instance.get("water_pan_empty", True))
            )
        elif asset == "plate_washer" and "clogged_nozzles" in station_cfg:
            opts["clogged_nozzles"] = station_cfg["clogged_nozzles"]
        elif asset == "cell_imager":
            for key in ("defocus_um", "illumination_bias"):
                if key in station_cfg and key not in instance:
                    instance[key] = station_cfg[key]
        options[device] = opts
    return options


def _build_workcell_impl(catalog, layout, workflow, registered, device_options=None):
    """H4：允许多台设备共用同一个白名单 workcell_factory。"""
    workcell_cls = _resolve_imported("Workcell", _run_workcell)
    whitelisted = _resolve("_whitelisted_factory")
    factories = _resolve_imported("WORKCELL_FACTORIES", _station_common)
    declared = sorted(device for device, station in registered.items()
                      if station is not None and station.workcell_factory is not None)
    if not declared:
        if device_options:
            return workcell_cls(catalog, layout, workflow, device_options=device_options)
        return workcell_cls(catalog, layout, workflow)
    factory, *others = [registered[device].workcell_factory() for device in declared]
    if others and (any(other is not factory for other in others) or not whitelisted(factory)):
        raise ValueError(f"At most one device may declare a workcell factory; found {', '.join(declared)}")
    device = declared[0]
    station = registered[device]
    if not others and not whitelisted(factory):
        allowed = ", ".join(f"{module}.{name}" for module, name in factories)
        raise ValueError(f"Workcell factory for {device} ({station.asset}) is not whitelisted: "
                         f"{getattr(factory, '__module__', None)}.{getattr(factory, '__qualname__', factory)!s}; "
                         f"allowed: {allowed}")
    cell = factory(catalog, layout, workflow)
    if not isinstance(cell, workcell_cls):
        raise ValueError(f"Workcell factory for {device} ({station.asset}) did not return a Workcell")
    if device_options:
        for dev_id, opts in device_options.items():
            existing = cell.plate_devices.get(dev_id)
            if existing is None or getattr(existing, "official_ops", False):
                continue
            instance = layout["devices"][dev_id]
            asset_id = instance["asset"]
            faults = {int(number): name for number, name in instance.get("faults", {}).items()}
            rebuilt = type(existing)(
                catalog[asset_id],
                {**instance, "id": dev_id},
                seed=f"{workflow['seed']}:{dev_id}",
                faults=faults,
                **opts,
            )
            if hasattr(existing, "clock"):
                rebuilt.clock = existing.clock
            cell.plate_devices[dev_id] = rebuilt
    return cell


def _seat_plate_impl(cell, pid):
    workcell_cls = _resolve_imported("Workcell", _run_workcell)
    start_port = cell.port_of(pid)
    port = cell.ports[start_port]
    device = cell.plate_devices.get(port.get("device"))
    if device is None:
        return
    if port["asset_port"] != device.port:
        seat = (port["device"], port["asset_port"])
        if seat not in cell.seat_methods:
            raise ValueError(f"Initial plate port {start_port} is not the device's plate seat")
        if getattr(device, "secondary_plate_id", None) == pid:
            return
        load_name, _ = cell.seat_methods[seat]
        loader = getattr(device, load_name)
        try:
            opened = workcell_cls.set_access(device, True)
            try:
                loader(cell.plate_by_id(pid), port["asset_port"])
            finally:
                if opened:
                    workcell_cls.set_access(device, False)
        except Exception as error:
            raise ValueError(f"Cannot load initial plate at {start_port}: {error}") from error
        return
    if device.inspect().get("plate_id") == pid:
        # H4 的工厂可能在构造时已经把板装进这台设备。
        return
    try:
        opened = workcell_cls.set_access(device, True)
        try:
            device.load_plate(cell.plate_by_id(pid))
        finally:
            if opened:
                workcell_cls.set_access(device, False)
    except Exception as error:
        raise ValueError(f"Cannot load initial plate at {start_port}: {error}") from error


def _validate_external_action_impl(workcell, device, station, action, prefix):
    """H9：外部作业的登记约束，见 stations/common.py 的 external。"""
    if action.needs_plate:
        raise ValueError(prefix + "external jobs require needs_plate=False")
    if action.allow_faulted:
        raise ValueError(prefix + "job actions require allow_faulted=False")
    if action.duration is not None:
        raise ValueError(prefix + "external jobs take their duration from the call layer")
    if action.start is None:
        raise ValueError(prefix + "external jobs require start")
    # A station declaring reader_kernel owns the external job while its Workcell reader owns the tray and optics.
    kernel_reader = device in workcell.readers and station.reader_kernel != "absorbance_reader"
    if (device in workcell.plate_devices and not getattr(station, "allow_plate_device_external", False)) or kernel_reader:
        raise ValueError(prefix + "external jobs require a device without a Workcell kernel object")
    missing = [name for name in ("job_record", "job_end", "advance") if getattr(station, name) is None]
    if action.cancel is not None and station.stop is None:
        missing.append("stop")
    if missing:
        raise ValueError(prefix + f"external jobs require Station.{', Station.'.join(missing)}")


def _validate_station_jobs_impl(workcell, cli_enabled, cli_modes, validate_external_fn):
    stations_mod = _resolve("stations")
    # 核对布局中的动作登记。Workcell 建好后才能核对实例能否走 device_job。
    for device, instance in workcell.devices.items():
        asset = instance["asset"]
        station = stations_mod.registered_for(asset, opt_in=device in cli_enabled,
                                              mode=cli_modes.get(device))
        if station is None:
            continue
        for name, action in station.actions.items():
            if action.measurement and action.charges_reads and "reads" not in action.budget:
                raise ValueError(
                    f"Invalid budget for action {asset}.{name}: measurement actions must declare reads in budget"
                )
            if action.settle is not None and action.synchronous:
                raise ValueError(f"Invalid settle for action {asset}.{name}: settle requires a job action")
            if action.allow_running and not action.synchronous:
                raise ValueError(f"Invalid allow_running for action {asset}.{name}: "
                                 "allow_running requires a synchronous action")
            if action.time_budget_first and action.timing is None:
                raise ValueError(f"Invalid timing for action {asset}.{name}: time_budget_first requires timing")
            if action.timing is not None:
                prefix = f"Invalid timing for action {asset}.{name}: "
                if not action.synchronous:
                    raise ValueError(prefix + "timing requires a synchronous action")
                if action.apply is None:
                    raise ValueError(prefix + "timing requires apply")
                if action.duration is not None or action.nominal_duration is not None:
                    raise ValueError(prefix + "timing is mutually exclusive with duration and nominal_duration")
            if action.nominal_duration is not None:
                prefix = f"Invalid nominal duration for action {asset}.{name}: "
                if not action.synchronous:
                    raise ValueError(prefix + "nominal_duration requires a synchronous action")
                if action.apply is None:
                    raise ValueError(prefix + "nominal_duration requires apply")
                if action.duration is not None:
                    raise ValueError(prefix + "nominal_duration and duration are mutually exclusive")
            if action.external and action.synchronous:
                raise ValueError(f"Invalid external action {asset}.{name}: external requires a job action")
            if action.synchronous:
                continue
            prefix = f"Invalid job action {asset}.{name}: "
            if action.external:
                validate_external_fn(device, station, action, prefix)
                continue
            if not action.needs_plate:
                raise ValueError(prefix + "job actions require needs_plate=True")
            if action.allow_faulted:
                raise ValueError(prefix + "job actions require allow_faulted=False")
            if device not in workcell.plate_devices:
                raise ValueError(prefix + "job actions require a kernel device supported by Workcell.device_job")


def _unified_log_seed(raw_seed):
    if type(raw_seed) is int:
        return raw_seed
    return int(sha256(str(raw_seed).encode("utf-8")).hexdigest()[:15], 16)


def _unified_replay_source_inputs(scenario_input, raw_scenario, layout_ref):
    """Capture evaluator-only raw replay sources (scenario TOML/JSON and raw layout TOML)."""
    extra = {}
    if isinstance(scenario_input, Path):
        extra["scenario_toml"] = scenario_input.read_bytes().decode("utf-8")
    elif isinstance(scenario_input, bytes):
        extra["scenario_toml"] = scenario_input.decode("utf-8")
    elif isinstance(scenario_input, str):
        extra["scenario_toml"] = scenario_input
    elif isinstance(scenario_input, Mapping):
        extra["scenario_json"] = json.dumps(
            raw_scenario, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        )
    if isinstance(layout_ref, str) and layout_ref:
        resolved = resolve_layout_path(scenario_input, layout_ref)
        if resolved.is_file():
            extra["layout_toml"] = resolved.read_bytes().decode("utf-8")
    return extra


def init_unified_session(session_obj, scenario_input, *, session_id=None, source_commit=None):
    """Initialize a ``Session`` instance on the unified ``LabWorld`` backend from raw TOML."""
    from uuid import uuid4

    sid = session_id or uuid4().hex
    built = build_unified_world_session(scenario_input, session_id=sid)
    raw_scenario, _ = load_raw_toml(scenario_input, label="scenario")
    limits, pricing, budget_err = None, None, False
    try:
        limits, pricing = _parse_budget_and_pricing(raw_scenario["public"])
    except ValueError:
        budget_err = True
    if budget_err or limits is None or pricing is None:
        raise UnifiedWorldConfigError("InvalidConfig", "Invalid [public.budget] or [public.pricing] configuration")

    hm = built.host_input_manifest
    eval_ver = cli_evaluation_version()
    log_manifest = {
        "world_backend": UNIFIED_WORLD_BACKEND,
        "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION,
        "world_backend_source": hm["world_backend_source"],
        "fingerprint_algorithm": "sha256-path-nul-file-sha256",
        "fingerprint_files": _resolve_imported("cli_fingerprint_files", _fingerprint)(),
        "evaluation_version": eval_ver,
        "task_id": built.task_id, "task_version": built.task_version,
        "layout_id": built.layout_id, "layout_ref": hm["layout_ref"],
        "public_scenario_sha256": hm["public_scenario_sha256"],
        "scenario_sha256": hm["scenario_sha256"], "layout_sha256": hm["layout_sha256"],
        "devices": deepcopy(hm["devices"]), "families": list(built.families),
        **({"reader_blank_jobs": True} if built.reader_blank_jobs else {}),
        **({"kbf_empty_program": True} if built.kbf_empty_program else {}),
        **({"kbf_empty_equilibrate": True} if built.kbf_empty_equilibrate else {}),
        **({"shaker_empty_custody": True} if built.shaker_empty_custody else {}),
        **({"gridion_empty_monitor": True} if built.gridion_empty_monitor else {}),
        **({"hplc1260_empty_custody": True} if built.hplc1260_empty_custody else {}),
        **({"mya4_empty_custody": True} if built.mya4_empty_custody else {}),
        **({"dsc2500_empty_custody": True} if built.dsc2500_empty_custody else {}),
        **_unified_replay_source_inputs(scenario_input, raw_scenario, hm["layout_ref"]),
    }

    log = ActionLog(
        task=built.task_id, task_version=built.task_version, evaluation_version=eval_ver,
        source_commit=source_commit or source_revision(),
        seed=_unified_log_seed(built.host_hidden_config["seed"]), input_manifest=log_manifest,
    )
    session_obj.initialize_unified_state(
        built=built, schema_version=UNIFIED_WORLD_SCHEMA_VERSION,
        limits=limits, pricing=pricing, hidden_config=built.host_hidden_config, log=log,
    )


def _json_safe_value(value):
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _json_safe_value(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {
            (f"{k[0]}.{k[1]}" if isinstance(k, tuple) and len(k) == 2 else str(k)): _json_safe_value(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_json_safe_value(item) for item in sorted(value, key=repr)]
    return value


def unified_evaluator_state(session):
    """Host-only evaluator state for a unified session, binding backend and schema version."""
    us = session.unified_session
    return {
        "world_backend": UNIFIED_WORLD_BACKEND,
        "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION,
        "host_input_manifest": us.host_input_manifest,
        "configuration": us.host_hidden_config,
        "budget_limits": dict(session.limits),
        "world_truth": _json_safe_value(us.host_truth()["world_truth"]),
    }


def close_unified_session(session, *, reason="disconnected", interface="cli"):
    from .unified_routing import unified_public_snapshot

    def _build_final_state():
        final_state = unified_public_snapshot(session)
        final_state["interrupted_jobs"] = {
            jid: deepcopy(jv) for jid, jv in final_state.get("jobs", {}).items() if jv.get("status") == "running"
        }
        return final_state

    session.finalize_close(reason=reason, interface=interface, build_final_state=_build_final_state)


_EXPORTED_SYMBOLS = (
    "CLOSE_REASONS",
    "COUNTERS",
    "Job",
    "KERNEL_EVENT_TOLERANCE_S",
    "PILOT_ASSETS",
    "DEFAULT_SCENARIO",
    "_clock_workflow_options",
    "_input_manifest",
    "_json_record",
    "_require_multi_plate_layout",
    "_valid_access_duration",
    "_whitelisted_factory",
    "clock_difference",
    "hidden_station_configs",
    "is_external",
    "kernel_duration_target",
    "log_budget",
    "source_revision",
    "utc_timestamp",
)
_ORIGINALS = {
    name: globals()[name]
    for name in (
        *_EXPORTED_SYMBOLS,
        "CONFIGURABLE_WORKFLOW",
        "MAX_TIME_US",
        "WORKCELL_FACTORIES",
        "Workcell",
        "check_output",
        "cli_fingerprint_files",
        "load_toml",
        "stations",
        "to_microseconds",
        "to_seconds",
    )
}
