"""Opt-in simulated empty-chamber KBF program, equilibration, and public settings on ``LabWorld``.

Enabled strictly via explicit ``[public]`` opt-in switches on a unified ``LabWorld`` scenario:
- ``[public].kbf_empty_program = true`` enables ``call <kbf> run_program`` and KBF ``recover``.
- ``[public].kbf_empty_equilibrate = true`` enables ``call <kbf> equilibrate``, public ``set <kbf>``,
  and KBF ``recover`` (requires a ``binder_kbf`` device with ``official_ops = true``).

Default, explicit legacy, reader-only, and program-only unified scenarios stay byte-identical.
Reuses ``WorldKBFAdapter.run_program``, ``WorldKBFAdapter.equilibrate``, ``WorldKBFAdapter.set_parameters``,
its clock, section/duration bounds, door interlocks, cancellation settlement, recovery, and settled public
outputs without modifying ``core.py``, ``server.py``, or simulator adapters.

Visibility and release boundaries (matching legacy ``binder_kbf`` public contract):
- Both ``run_program`` and ``equilibrate`` are non-measurement (``measurement=False``, zero ``reads``
  charge, no ``measurement_id``, no ``ActionLog`` ``release`` record).
- Acceptance, ``status``, ``wait``, failed jobs, in-batch ``cancel``, in-batch ``result``, and
  ``--dry-run`` NEVER expose ``log``, ``mean_kinetic_temperature_c``, or settled chamber readouts.
- Standalone ``result`` on completed or cancelled jobs and standalone ``cancel`` expose the adapter's
  settled public output.
- Failed jobs (``instrument_fault``) raise ``StationFault("instrument_fault", ...)`` on ``wait`` and
  ``result`` without leaking hidden fault labels or chamber/logger readouts.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
from math import isfinite
from typing import Any, NoReturn

from labdojo.simulator.device_commands import (
    DEFINED_ERRORS,
    DefinedExecutionError,
    FrameworkError,
    ValidationError,
)
from labdojo.simulator.lab_world import DeviceFault, SlotError
from labdojo.simulator.physchem.instruments_process import ClimateChamber, KBF_EQUILIBRATE_S
from labdojo.simulator.physchem.runtime import check as _check_physchem_spec
from labdojo.simulator.world_deadlines import DeadlineError, seconds_to_us, us_to_seconds
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, WorldKBFAdapter

from .errors import StationFault, UnsupportedAction
from .units import MAX_TIME_US, parse_quantity, to_seconds

_SECTION_KEYS = frozenset(("duration", "temperature", "humidity"))
_LOG_ROW_FIELDS = ("time_s", "temperature_c", "humidity_rh")
_EQUILIBRATE_DURATION_BOUNDS = (
    float(ClimateChamber.OFFICIAL_OPS_COMMANDS["equilibrate"]["arguments"]["duration_s"]["minimum"]),
    float(ClimateChamber.OFFICIAL_OPS_COMMANDS["equilibrate"]["arguments"]["duration_s"]["maximum"]),
)


@dataclass
class UnifiedKbfJob:
    """Host-tracked handle metadata for an opt-in unified KBF empty-chamber job."""

    handle: str
    device: str
    action: str = "run_program"
    measurement: bool = False
    released_seq: int | None = None


def _invalid(parameter: str, message: str, fix: str) -> NoReturn:
    raise ValidationError(parameter, message, fix)


def _exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)


def kbf_program_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``kbf_empty_program``."""
    if isinstance(source, Mapping):
        return bool(source.get("kbf_empty_program", False))
    us = getattr(source, "unified_session", None)
    return bool(getattr(us, "kbf_empty_program", False))


def kbf_equilibrate_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``kbf_empty_equilibrate``."""
    if isinstance(source, Mapping):
        return bool(source.get("kbf_empty_equilibrate", False))
    us = getattr(source, "unified_session", None)
    return bool(getattr(us, "kbf_empty_equilibrate", False))


def kbf_any_enabled(source: Any) -> bool:
    """Return True iff either ``kbf_empty_program`` or ``kbf_empty_equilibrate`` is enabled."""
    return kbf_program_enabled(source) or kbf_equilibrate_enabled(source)


def any_unified_jobs_enabled(source: Any) -> bool:
    """Return True iff any unified async job mode (reader blank, KBF, or full-family/inert-depth) is enabled."""
    if isinstance(source, Mapping):
        return bool(
            source.get("reader_blank_jobs", False)
            or source.get("kbf_empty_program", False)
            or source.get("kbf_empty_equilibrate", False)
            or source.get("unified_full_families", False)
            or source.get("inert_depth_sampling", False)
        )
    us = getattr(source, "unified_session", None)
    return bool(
        getattr(us, "reader_blank_jobs", False)
        or getattr(us, "kbf_empty_program", False)
        or getattr(us, "kbf_empty_equilibrate", False)
        or getattr(us, "unified_full_families", False)
        or getattr(us, "inert_depth_sampling", False)
    )


def kbf_fault_error(device: str) -> StationFault:
    """S2-safe public runtime fault matching legacy ``binder_kbf`` ``instrument_fault``."""
    return StationFault(
        "instrument_fault",
        "The instrument encountered a runtime fault during the job.",
        f"call recover on {device} before starting a new program",
    )


def _batch_result_error() -> FrameworkError:
    return FrameworkError(
        "CommandExecutionNotFinished",
        "Measurements are released after the batch ends",
        "request result after the enclosing batch returns",
    )


def _raw_kbf_setting_specs(official_ops: bool) -> dict[str, dict[str, Any]]:
    if official_ops:
        return dict(ClimateChamber.SETTINGS) | dict(ClimateChamber.OFFICIAL_OPS_SETTINGS)
    return dict(ClimateChamber.SETTINGS)


def kbf_settings_schema(dev_snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Public ``describe`` settings schema matching legacy ``ClimateChamber`` specs."""
    specs = _raw_kbf_setting_specs(bool(dev_snapshot.get("official_ops", False)))
    out: dict[str, dict[str, Any]] = {}
    for name, item in specs.items():
        entry = {
            k: deepcopy(item[k])
            for k in ("type", "unit", "minimum", "maximum", "enum", "default", "description")
            if k in item
        }
        entry["effect"] = "modelled"
        out[name] = entry
    return out


def kbf_run_program_action_schema(dev_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Public ``describe`` schema for opt-in unified ``call <kbf> run_program``."""
    official_ops = bool(dev_snapshot.get("official_ops", True))
    precond = (
        "Device idle, recovered, and both outer and inner glass chamber doors fully closed (empty chamber or empty stability_vial only)."
        if official_ops
        else "Device idle and recovered (empty chamber or empty stability_vial only)."
    )
    return {
        "description": ClimateChamber.COMMANDS["run_program"]["description"],
        "arguments": {
            "sections": {
                "type": "native",
                "required": True,
                "description": "program sections in order (JSON array of 1 to 100 objects with fields: duration [1..359999 s], temperature [10..70 C], humidity [10..80 %RH])",
            },
        },
        "preconditions": precond,
        "synchronous": False,
        "measurement": False,
        "cancel_supported": True,
        "budget": ["actions"],
        "returns": {path: {"description": desc} for path, desc in ClimateChamber.RESULTS.items()},
    }


def kbf_equilibrate_action_schema(dev_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Public ``describe`` schema for opt-in unified ``call <kbf> equilibrate``."""
    _ = dev_snapshot
    lo, hi = _EQUILIBRATE_DURATION_BOUNDS
    return {
        "description": "Recover chamber temperature and humidity to the fixed-value setpoints after door closure.",
        "arguments": {
            "duration_s": {
                "type": "number",
                "unit": "s",
                "minimum": lo,
                "maximum": hi,
                "required": False,
                "description": "equilibration duration (defaults to door_recovery_mode cycle: fast=180s, standard=360s, gentle=600s)",
            },
        },
        "preconditions": "Device idle, recovered, official_ops=true, and both outer and inner glass chamber doors fully closed (empty chamber or empty stability_vial only).",
        "synchronous": False,
        "measurement": False,
        "cancel_supported": True,
        "budget": ["actions"],
        "returns": {
            "chamber_temperature_c": {"description": "Chamber temperature after equilibration", "unit": "°C"},
            "chamber_humidity_rh": {"description": "Chamber humidity after equilibration", "unit": "%RH"},
            "equilibrated": {"description": "Whether chamber T/RH converged within tolerance"},
            "duration_s": {"description": "Time the equilibration job ran", "unit": "s"},
        },
    }


def normalize_kbf_run_program_call(supplied: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize ``call <kbf> run_program`` purely from public request arguments."""
    if extra := (set(supplied) - {"sections"}):
        _invalid(next(iter(extra)), "Unknown parameter", "use only sections")
    if "sections" not in supplied:
        _invalid("sections", "Missing required parameter", "add --sections '[{\"duration\":60,\"temperature\":40,\"humidity\":75}]'")
    raw = supplied["sections"]
    items: Any = raw
    if isinstance(raw, str):
        try:
            items = json.loads(raw)
        except ValueError:
            _invalid("sections", "Invalid JSON sections list", "pass a non-empty JSON array of {duration, temperature, humidity} objects")
    if not isinstance(items, list) or not items:
        _invalid("sections", "sections must be a non-empty list of section objects", "pass 1 to 100 {duration, temperature, humidity} objects")

    plain_sections: list[dict[str, float]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, Mapping):
            _invalid("sections", f"sections[{idx}] must be an object with duration, temperature, and humidity", "pass JSON objects for each section")
        if set(entry) != _SECTION_KEYS:
            _invalid("sections", f"sections[{idx}] must define exactly duration, temperature, and humidity", "use only duration, temperature, and humidity")
        clean_row: dict[str, float] = {}
        for key in ("duration", "temperature", "humidity"):
            val = entry[key]
            if type(val) is bool or not isinstance(val, (int, float)) or not isfinite(val):
                _invalid("sections", f"sections[{idx}].{key} must be a finite real number", "use finite numeric values")
            clean_row[key] = float(val)
        plain_sections.append(clean_row)

    sections_spec = ClimateChamber.COMMANDS["run_program"]["arguments"]["sections"]
    try:
        checked = _check_physchem_spec("sections", sections_spec, plain_sections)
    except ValidationError as exc:
        msg = getattr(exc, "message", None) or str(exc)
        fix = getattr(exc, "fix", None) or "check section duration, temperature, and humidity bounds"
        _invalid("sections", str(msg), str(fix))
    except (TypeError, ValueError, OverflowError):
        _invalid("sections", "Invalid section parameters", "use valid numeric duration, temperature, and humidity values")

    normalized: list[dict[str, float]] = []
    total_us = 0
    for sec in checked:
        dur_s = float(sec["duration"])
        try:
            dur_us = seconds_to_us(dur_s, name="section.duration")
        except (ValueError, OverflowError):
            _invalid("sections", "Section duration is outside representable simulation time", "use shorter section durations")
        total_us += dur_us
        if total_us > MAX_TIME_US:
            _invalid("sections", "Total program duration exceeds representable simulation time", "use shorter section durations")
        normalized.append({
            "duration": dur_s,
            "temperature": float(sec["temperature"]),
            "humidity": float(sec["humidity"]),
        })
    return {"sections": normalized}


def normalize_kbf_equilibrate_call(supplied: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize ``call <kbf> equilibrate`` purely from public request arguments."""
    if extra := (set(supplied) - {"duration_s"}):
        _invalid(next(iter(extra)), "Unknown parameter", "use only optional --duration-s VALUE")
    if "duration_s" not in supplied:
        return {}
    raw = supplied["duration_s"]
    if type(raw) is bool:
        _invalid("duration_s", "duration_s must be a finite duration in seconds", "pass a number between 10 and 3600 s")
    lo, hi = _EQUILIBRATE_DURATION_BOUNDS
    val = float(parse_quantity(raw, "s", parameter="duration_s", minimum=lo, maximum=hi))
    if not (lo <= val <= hi):
        _invalid("duration_s", f"duration_s must be between {lo} and {hi} s", f"pass a duration in [{lo}, {hi}] s")
    return {"duration_s": val}


def _parse_kbf_setting_value(name: str, spec: Mapping[str, Any], raw: Any) -> Any:
    kind = spec["type"]
    if kind == "boolean":
        if type(raw) is bool:
            return raw
        if isinstance(raw, str) and raw.strip() in ("true", "false"):
            return raw.strip() == "true"
        _invalid(name, f"{name} must be true or false", f"pass --{name.replace('_', '-')} true or false")
    if kind == "string":
        allowed = list(spec["enum"])
        if type(raw) is not str or raw not in allowed:
            _invalid(name, f"{name} must be one of {', '.join(allowed)}", f"choose from {', '.join(allowed)}")
        return raw
    if type(raw) is bool:
        _invalid(name, f"{name} must be a finite number", f"provide a numeric value for {name}")
    lo, hi = spec.get("minimum"), spec.get("maximum")
    val = float(parse_quantity(raw, spec.get("unit") or "1", parameter=name, minimum=lo, maximum=hi))
    if (lo is not None and val < float(lo)) or (hi is not None and val > float(hi)):
        unit = f" {spec['unit']}" if spec.get("unit") else ""
        _invalid(name, f"{name} must be between {lo} and {hi}{unit}", f"choose a value in [{lo}, {hi}]{unit}")
    return val


def normalize_kbf_set_call(snapshot: Mapping[str, Any], rest: list[str]) -> dict[str, Any]:
    """Normalize ``set DEVICE --FIELD VALUE ... [--args JSON]`` when ``kbf_empty_equilibrate`` is enabled."""
    from .request_parse import _flag_values

    if not kbf_equilibrate_enabled(snapshot):
        raise UnsupportedAction("Command 'set' is not enabled in the Phase 4 empty-carrier slice", "use help to list commands")
    if not rest or rest[0].startswith("--"):
        _invalid("arguments", "set requires a device ID and at least one setting", "set DEVICE --FIELD VALUE ...")
    device = rest[0]
    if device not in snapshot["devices"]:
        _invalid("device", "Unknown device", "use a device ID from list --kind devices")
    dev = snapshot["devices"][device]
    if dev["asset"] != KBF_ASSET_ID:
        raise UnsupportedAction(f"set is not supported on {device!r}", "set applies only to opt-in binder_kbf devices")
    supplied = _flag_values(rest[1:], object_args=True)
    if not supplied:
        _invalid("arguments", "set requires at least one setting", f"use describe {device} to list valid settings")
    specs = kbf_settings_schema(dev)
    if extra := (set(supplied) - set(specs)):
        _invalid(next(iter(extra)), "Unknown setting", f"use only {', '.join(sorted(specs))}")
    values = {k: _parse_kbf_setting_value(k, specs[k], supplied[k]) for k in sorted(supplied)}
    return {"device": device, "values": values}


def _check_kbf_settings_cross(current: Mapping[str, Any], official_ops: bool, values: Mapping[str, Any]) -> dict[str, Any]:
    """Check cross-field KBF constraints matching ``WorldKBFAdapter.resolve_settings``."""
    specs = _raw_kbf_setting_specs(official_ops)
    merged = {name: deepcopy(item.get("default")) for name, item in specs.items()}
    merged.update(current)
    merged.update(values)
    if merged["humidity_control"] and float(merged["temperature"]) < 10.0:
        _invalid("temperature", "humidity control needs at least 10 °C", "raise the temperature or switch humidity_control off")
    return merged


def sections_duration_us(sections: list[Mapping[str, Any]]) -> int:
    """Compute exact microsecond duration matching ``WorldKBFAdapter.run_program``."""
    total_us = 0
    for sec in sections:
        total_us += seconds_to_us(float(sec["duration"]), name="section.duration")
    return total_us


def equilibrate_duration_us(settings: Mapping[str, Any], values: Mapping[str, Any]) -> int:
    """Compute exact microsecond duration matching ``WorldKBFAdapter.equilibrate`` from public state."""
    if "duration_s" in values:
        dur_s = float(values["duration_s"])
    else:
        mode = str(settings.get("door_recovery_mode", "standard"))
        dur_s = float(KBF_EQUILIBRATE_S[mode])
    return seconds_to_us(dur_s, name="duration_s")


def public_kbf_job_from_receipt(job: UnifiedKbfJob, rec: Mapping[str, Any]) -> dict[str, Any]:
    """Build strictly S2-safe KBF job metadata view (NEVER includes logger or chamber readouts)."""
    status = str(rec["status"])
    view: dict[str, Any] = {
        "job": job.handle,
        "device": job.device,
        "action": job.action,
        "status": status,
        "started_s": float(rec["started_s"]),
        "expected_finish_s": float(rec["expected_finish_s"]),
    }
    if status != "running" and rec.get("finished_s") is not None:
        view["finished_s"] = float(rec["finished_s"])
    if status == "failed":
        view["error_id"] = "instrument_fault"
    return view


def public_kbf_job(session: Any, job: UnifiedKbfJob) -> dict[str, Any]:
    """Return S2-safe public status view for a live ``UnifiedKbfJob``."""
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldKBFAdapter)
    return public_kbf_job_from_receipt(job, adapter.job_receipt(job.handle))


def public_kbf_result(session: Any, job: UnifiedKbfJob) -> dict[str, Any]:
    """Strictly whitelisted settled KBF public output for completed or cancelled jobs."""
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldKBFAdapter)
    rec = adapter.job_receipt(job.handle)
    assert rec["status"] in ("completed", "cancelled")
    view = public_kbf_job_from_receipt(job, rec)
    if job.action == "equilibrate":
        if "chamber_temperature_c" in rec:
            view["chamber_temperature_c"] = float(rec["chamber_temperature_c"])
        if "chamber_humidity_rh" in rec:
            view["chamber_humidity_rh"] = float(rec["chamber_humidity_rh"])
        if "equilibrated" in rec:
            view["equilibrated"] = bool(rec["equilibrated"])
        if "duration_s" in rec:
            view["duration_s"] = float(rec["duration_s"])
        return view
    if "log" in rec:
        view["log"] = [
            {field: float(row[field]) for field in _LOG_ROW_FIELDS if field in row}
            for row in rec["log"]
        ]
    if "mean_kinetic_temperature_c" in rec:
        view["mean_kinetic_temperature_c"] = float(rec["mean_kinetic_temperature_c"])
    if "duration_s" in rec:
        view["duration_s"] = float(rec["duration_s"])
    return view


def kbf_job_envelope(job: UnifiedKbfJob) -> dict[str, Any]:
    """Receipt envelope fields for KBF jobs (no ``measurement_id``)."""
    return {"device": job.device, "action": job.action, "job": job.handle}


def _assert_kbf_carriers_empty(us: Any, target: str) -> None:
    """Defensively verify that any carrier seated inside ``target`` holds zero liquid or sample content."""
    world = us.world
    for slot_key in world.device_slots(target):
        cid = world.occupant(slot_key)
        if cid is None:
            continue
        carrier = world.get_carrier(cid)
        for well in carrier.plate.wells.values():
            if (
                float(getattr(well, "volume_ul", 0.0) or 0.0) > 0.0
                or float(getattr(well, "total_volume_ul", 0.0) or 0.0) > 0.0
                or bool(getattr(well, "components", None))
            ):
                raise _exec_err(
                    "CommandRejected",
                    f"Carrier {cid!r} in {target} contains liquid or sample content unsupported by empty-chamber KBF operation",
                    "run empty-chamber KBF operations only on an empty chamber or empty carriers",
                )


def execute_live_kbf_set(session: Any, args: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """Apply validated public KBF fixed-value settings via ``WorldKBFAdapter.set_parameters``."""
    target, values = args["device"], args["values"]
    out.update(device=target, action="set", parameters={k: {"value": v} for k, v in values.items()})
    adapter = session.unified_session.adapters[target]
    assert isinstance(adapter, WorldKBFAdapter)
    price = {"actions": int(session.pricing.get("set_actions", 0))}
    session.require_budget(price)
    if adapter.active_job_id is not None:
        session.charge(price)
        raise _exec_err(
            "DeviceBusy",
            f"{target} is running {adapter.active_job_id}",
            f"wait for {adapter.active_job_id} or cancel it, then change settings",
        )
    _check_kbf_settings_cross(adapter.inspect().get("settings", {}), adapter.official_ops, values)
    try:
        updated = adapter.set_parameters(values)
    except (SlotError, DeviceFault) as exc:
        if exc.error_id == "InvalidParameter":
            _invalid("temperature" if "10" in exc.message else "arguments", exc.message, exc.fix or "check KBF setting ranges")
        session.charge(price)
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    session.charge(price)
    return {
        "device": target,
        "settings": deepcopy(updated),
        "effects": {k: "modelled" for k in sorted(updated)},
    }


def execute_live_kbf_run_program(
    session: Any, target: str, values: Mapping[str, Any], out: dict[str, Any]
) -> dict[str, Any]:
    """Admit a simulated empty-chamber KBF ``run_program`` job via ``WorldKBFAdapter``."""
    us = session.unified_session
    adapter = us.adapters[target]
    assert isinstance(adapter, WorldKBFAdapter)
    dur_us = sections_duration_us(values["sections"])
    if us.world.time_us + dur_us > MAX_TIME_US:
        _invalid("sections", "Program finish exceeds representable simulation time", "use shorter section durations")
    session.require_budget({"actions": 1})
    try:
        _assert_kbf_carriers_empty(us, target)
        acc = adapter.run_program(values["sections"])
    except (SlotError, DeviceFault, DeadlineError) as exc:
        session.charge({"actions": 1})
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    except (DefinedExecutionError, StationFault):
        session.charge({"actions": 1})
        raise
    except ValueError as exc:
        session.charge({"actions": 1})
        raise _exec_err("CommandRejected", str(exc), f"inspect read {target} before starting run_program") from None
    session.charge({"actions": 1})
    job_id = str(acc["job_id"])
    job = UnifiedKbfJob(handle=job_id, device=target, action="run_program")
    session.jobs[job_id] = job
    out.update(kbf_job_envelope(job))
    return public_kbf_job_from_receipt(job, acc)


def execute_live_kbf_equilibrate(
    session: Any, target: str, values: Mapping[str, Any], out: dict[str, Any]
) -> dict[str, Any]:
    """Admit a simulated empty-chamber KBF ``equilibrate`` job via ``WorldKBFAdapter``."""
    us = session.unified_session
    adapter = us.adapters[target]
    assert isinstance(adapter, WorldKBFAdapter)
    dur_us = equilibrate_duration_us(adapter.inspect().get("settings", {}), values)
    if us.world.time_us + dur_us > MAX_TIME_US:
        _invalid("duration_s", "Equilibration finish exceeds representable simulation time", "use a shorter duration_s")
    session.require_budget({"actions": 1})
    try:
        _assert_kbf_carriers_empty(us, target)
        acc = adapter.equilibrate(duration_s=values.get("duration_s"))
    except (SlotError, DeviceFault, DeadlineError) as exc:
        session.charge({"actions": 1})
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    except (DefinedExecutionError, StationFault):
        session.charge({"actions": 1})
        raise
    except ValueError as exc:
        session.charge({"actions": 1})
        raise _exec_err("CommandRejected", str(exc), f"inspect read {target} before starting equilibrate") from None
    session.charge({"actions": 1})
    job_id = str(acc["job_id"])
    job = UnifiedKbfJob(handle=job_id, device=target, action="equilibrate")
    session.jobs[job_id] = job
    out.update(kbf_job_envelope(job))
    return public_kbf_job_from_receipt(job, acc)


def execute_live_kbf_cancel(
    session: Any, job: UnifiedKbfJob, out: dict[str, Any], *, batch_receive_seq: int | None
) -> dict[str, Any]:
    """Cancel a running KBF job at current world time respecting standalone vs in-batch release boundaries."""
    out.update(device=job.device, action="cancel", job=job.handle)
    price = {"actions": int(session.pricing.get("cancel_actions", 0))}
    session.require_budget(price)
    session.charge(price)
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldKBFAdapter)
    cur = adapter.job_receipt(job.handle)
    if cur["status"] != "running":
        raise _exec_err("CommandRejected", f"Job {job.handle} is already {cur['status']}", "only running jobs can be cancelled")
    try:
        cancelled = adapter.cancel(job.handle)
    except (SlotError, DeviceFault, DeadlineError) as exc:
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    session.sync_unified_time_us()
    if batch_receive_seq is not None:
        return public_kbf_job_from_receipt(job, cancelled)
    return public_kbf_result(session, job)


def execute_live_kbf_result(
    session: Any, job: UnifiedKbfJob, out: dict[str, Any], *, batch_receive_seq: int | None
) -> tuple[dict[str, Any], None]:
    """Return settled KBF public output on completed/cancelled jobs, refusing running, failed, or in-batch calls."""
    if batch_receive_seq is not None:
        raise _batch_result_error()
    out.update(kbf_job_envelope(job))
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldKBFAdapter)
    rec = adapter.job_receipt(job.handle)
    status = rec["status"]
    if status == "running":
        raise FrameworkError("CommandExecutionNotFinished", "The job is still running", f"wait for {job.handle}")
    if status == "failed":
        raise kbf_fault_error(job.device)
    return public_kbf_result(session, job), None


# ------------------------------------------------------------------ pure public dry-run helpers

def _next_dry_kbf_job_id(proj: Any, target: str, action: str) -> str:
    dev = proj.state["devices"][target]
    existing = set(proj.state.get("jobs", {}))
    seq = len(dev.get("jobs", [])) + 1
    while f"{target}/{action}-{seq}" in existing:
        seq += 1
    return f"{target}/{action}-{seq}"


def _dry_admit_kbf_job(proj: Any, target: str, action: str, dur_us: int, *, require_official_ops: bool = False) -> dict[str, Any]:
    dev = proj.state["devices"][target]
    ps = dev["public_state"]
    try:
        if require_official_ops and not dev.get("official_ops", False):
            raise _exec_err("CommandRejected", f"{target} does not expose {action} when official_ops=False", "enable official_ops on KBF")
        if dev["state"] == "faulted":
            raise _exec_err("DeviceFaulted", f"{target} is faulted", f"call recover on {target} first")
        if dev["state"] == "running" or dev.get("active_job") is not None:
            raise _exec_err(
                "DeviceBusy",
                f"{target} is running {dev.get('active_job') or 'an active job'}",
                "wait for the active job to finish or cancel it first",
            )
        if dev.get("official_ops", True) and not ps.get("doors_fully_closed", True):
            raise _exec_err(
                "DoorOpen",
                f"{target} chamber doors are not fully closed; close both outer and glass doors before starting a chamber job",
                "call close_door first",
            )
    except Exception:
        proj.charge({"actions": 1})
        raise

    proj.charge({"actions": 1})
    started_s = us_to_seconds(proj.time_us)
    due_us = proj.time_us + dur_us
    due_s = to_seconds(due_us)
    job_id = _next_dry_kbf_job_id(proj, target, action)
    jview: dict[str, Any] = {
        "job": job_id,
        "device": target,
        "action": action,
        "status": "running",
        "started_s": started_s,
        "expected_finish_s": due_s,
    }
    proj.state["jobs"][job_id] = jview
    dev["state"] = "running"
    dev["active_job"] = job_id
    dev["jobs"] = [*dev.get("jobs", []), job_id]
    ps["state"] = "running"
    ps["active_job"] = job_id
    ps["jobs"] = [*ps.get("jobs", []), job_id]
    return deepcopy(jview)


def dry_apply_kbf_set(proj: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    """Pure public-state dry-run projection for ``set <kbf>`` (never emits chamber T/RH readouts)."""
    target, values = args["device"], args["values"]
    dev = proj.state["devices"][target]
    ps = dev["public_state"]
    price = {"actions": int(proj.state.get("pricing", {}).get("set_actions", 0))}
    proj.require_budget(price)
    if dev["state"] == "running" or dev.get("active_job") is not None:
        proj.charge(price)
        raise _exec_err(
            "DeviceBusy",
            f"{target} is running {dev.get('active_job') or 'an active job'}",
            "wait for the active job to finish or cancel it, then change settings",
        )
    _check_kbf_settings_cross(ps.get("settings", {}), bool(dev.get("official_ops", True)), values)
    proj.charge(price)
    updated = {**deepcopy(ps.get("settings", {})), **deepcopy(values)}
    ps["settings"] = updated
    return {
        "device": target,
        "settings": deepcopy(updated),
        "effects": {k: "modelled" for k in sorted(updated)},
    }


def dry_apply_kbf_run_program(proj: Any, target: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Pure public-state dry-run projection for ``call <kbf> run_program`` (zero logger values)."""
    dur_us = sections_duration_us(values["sections"])
    if proj.time_us + dur_us > MAX_TIME_US:
        _invalid("sections", "Program finish exceeds representable simulation time", "use shorter section durations")
    proj.require_budget({"actions": 1})
    return _dry_admit_kbf_job(proj, target, "run_program", dur_us)


def dry_apply_kbf_equilibrate(proj: Any, target: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Pure public-state dry-run projection for ``call <kbf> equilibrate`` (zero private chamber values)."""
    ps = proj.state["devices"][target]["public_state"]
    dur_us = equilibrate_duration_us(ps.get("settings", {}), values)
    if proj.time_us + dur_us > MAX_TIME_US:
        _invalid("duration_s", "Equilibration finish exceeds representable simulation time", "use a shorter duration_s")
    proj.require_budget({"actions": 1})
    return _dry_admit_kbf_job(proj, target, "equilibrate", dur_us, require_official_ops=True)


def dry_apply_kbf_result(jview: Mapping[str, Any]) -> NoReturn:
    """Pure public-state dry-run refusal for KBF ``result`` (never fabricates chamber/logger readouts)."""
    status = jview["status"]
    if status == "running":
        raise FrameworkError("CommandExecutionNotFinished", "The job is still running", f"wait for {jview['job']}")
    if status == "failed":
        raise kbf_fault_error(jview["device"])
    raise _batch_result_error()


def is_kbf_asset(dev_snapshot: Mapping[str, Any]) -> bool:
    return dev_snapshot.get("asset") == KBF_ASSET_ID


__all__ = [
    "UnifiedKbfJob",
    "any_unified_jobs_enabled",
    "dry_apply_kbf_equilibrate",
    "dry_apply_kbf_result",
    "dry_apply_kbf_run_program",
    "dry_apply_kbf_set",
    "equilibrate_duration_us",
    "execute_live_kbf_cancel",
    "execute_live_kbf_equilibrate",
    "execute_live_kbf_result",
    "execute_live_kbf_run_program",
    "execute_live_kbf_set",
    "is_kbf_asset",
    "kbf_any_enabled",
    "kbf_equilibrate_action_schema",
    "kbf_equilibrate_enabled",
    "kbf_fault_error",
    "kbf_job_envelope",
    "kbf_program_enabled",
    "kbf_run_program_action_schema",
    "kbf_settings_schema",
    "normalize_kbf_equilibrate_call",
    "normalize_kbf_run_program_call",
    "normalize_kbf_set_call",
    "public_kbf_job",
    "public_kbf_job_from_receipt",
    "public_kbf_result",
    "sections_duration_us",
]
