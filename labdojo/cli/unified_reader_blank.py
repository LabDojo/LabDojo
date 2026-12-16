"""Phase 4 opt-in simulated empty-microplate absorbance blank job execution and dry-run.

Enabled strictly when ``[public].reader_blank_jobs = true`` on a unified ``LabWorld``
scenario. Default and existing unified scenarios stay completely unchanged. Reuses the
real ``WorldAbsorbanceReaderAdapter`` and ``LabWorld`` deadline timeline without modifying
``core.py``, ``server.py``, or simulator adapters.

Measurement release invariant:
- Acceptance (``call reader read_absorbance``), in-progress ``status``/``wait``, ``cancel``,
  and failed/faulted receipts NEVER emit measurements or write ``ActionLog`` ``release`` records.
- Measurements are released ONLY on ``result JOB`` after successful settlement, using the
  standard ``ActionLog`` ``release`` + ``release_seq`` publication boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
from math import isfinite
import re
from typing import Any

from labdojo.simulator.absorbance_reader import (
    FLASH_RANGE,
    MODEL_PARAMETERS,
    READ_ORDERS,
    plate_read_seconds,
)
from labdojo.simulator.device_commands import (
    DEFINED_ERRORS,
    DefinedExecutionError,
    FrameworkError,
    ValidationError,
)
from labdojo.simulator.lab_world import DeviceFault, SlotError
from labdojo.simulator.world_deadlines import DeadlineError, seconds_to_us, us_to_seconds
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, WorldKBFAdapter
from labdojo.simulator.world_reader_adapter import READER_ASSET_ID, WorldAbsorbanceReaderAdapter

from . import unified_kbf_program as _kp
from .errors import StationFault, UnsupportedAction
from .receipt import Receipt
from .session_build import COUNTERS, clock_difference
from .units import MAX_TIME_US, parse_quantity, to_microseconds, to_seconds

_WELL_ID_RE = re.compile(r"^[A-H](?:[1-9]|1[0-2])$")
_RESERVED_DRY_RE = re.compile(r"dry-[0-9a-f]{12}")
_KNOWN_UNIFIED_COMMANDS = frozenset((
    "task", "list", "describe", "read", "call", "status", "time", "log",
    "note", "submit", "batch", "help", "set", "result", "wait", "cancel", "recover",
))
_READ_OPTIONS_PUBLIC = ("flashes", "read_order", "pathcheck")
_MEASUREMENT_PUBLIC_FIELDS = ("well", "status", "absorbance_od", "read_time_s")
_UNIFIED_READER_EXTRA_USAGE: dict[str, str] = {
    "result": "result JOB",
    "wait": "wait JOB [--max DURATION] | wait DURATION",
    "cancel": "cancel JOB",
    "recover": "recover DEVICE",
}


@dataclass
class UnifiedEnvelope:
    tokens: list[str]
    request_id: str | None = None
    dry_run: bool = False
    batch_text: str | None = None
    error: Exception | None = None
    argv: list[str] | None = None

    @property
    def command(self) -> str:
        return self.tokens[0] if self.tokens and self.tokens[0] in _KNOWN_UNIFIED_COMMANDS else "unknown"


def parse_unified_envelope(tokens: Any) -> UnifiedEnvelope:
    if not isinstance(tokens, list) or not all(isinstance(t, str) for t in tokens):
        return UnifiedEnvelope([], error=ValidationError("command", "Expected a command token list", "use help"), argv=tokens if isinstance(tokens, list) else None)
    env, idx, supplied_id = UnifiedEnvelope([], argv=list(tokens)), 0, False
    while idx < len(tokens):
        tok, nxt = tokens[idx], (tokens[idx + 1] if idx + 1 < len(tokens) else None)
        if tok == "--json":
            idx += 1
        elif tok == "--request-id":
            if supplied_id:
                env.error = ValidationError("request_id", "Duplicate request ID", "give --request-id once")
            supplied_id = True
            if nxt and not nxt.startswith("--"):
                try:
                    nxt.encode("utf-8")
                except UnicodeEncodeError:
                    env.error = ValidationError("request_id", "Invalid request ID", "give a UTF-8 ID")
                else:
                    if nxt.startswith(("req-auto-", "req-child-")) or _RESERVED_DRY_RE.fullmatch(nxt):
                        env.error = ValidationError("request_id", "Request ID uses a reserved prefix", "choose another ID")
                    else:
                        env.request_id = nxt
                idx += 2
            else:
                env.error = ValidationError("request_id", "Missing request ID", "give --request-id ID")
                idx += 1
        elif tok == "--dry_run":
            env.error, idx = ValidationError("dry_run", "Unknown parameter", "use the outer --dry-run switch"), idx + 1
        elif tok == "--dry-run":
            env.dry_run = True
            if env.command == "batch":
                env.tokens.append(tok)
            idx += 1
        else:
            cmd = env.command
            env.tokens.append(tok)
            if (tok.startswith("--") and tok not in ("--inventory", "--available", "--instance") and nxt is not None
                    and (not nxt.startswith("--") or (cmd == "batch" and tok == "--text"))):
                if cmd == "batch" and tok == "--text" and env.batch_text is None:
                    env.batch_text = nxt
                env.tokens.append(nxt)
                idx += 2
            else:
                idx += 1
    return env


def parse_fraction(raw: Any, name: str) -> float:
    val = float(raw) if type(raw) in (int, float) else None
    if val is None and isinstance(raw, str):
        try:
            val = float(raw.strip())
        except ValueError:
            val = None
    if val is None or not isfinite(val) or not (0.0 <= val <= 1.0):
        _invalid(name, f"{name} must be a finite number in [0.0, 1.0]", "pass a value between 0.0 and 1.0")
    return val


def replay_token(value: str) -> Any:
    try:
        value.encode("utf-8")
        return value
    except UnicodeEncodeError:
        return {"utf8_surrogate_hex": value.encode("utf-8", "surrogatepass").hex()}


def budget_delta_dict(before: Mapping[str, Any], after_spent: Mapping[str, Any], before_us: int, after_us: int) -> dict[str, Any]:
    delta = {k: after_spent[k] - before[k] for k in COUNTERS if k != "time_s" and after_spent[k] != before[k]}
    if after_us != before_us:
        delta["time_s"] = clock_difference(after_us, before_us)
    return delta


def kbf_door_result(target: str, action: str, time_s: float, res: Mapping[str, Any]) -> dict[str, Any]:
    return {"device": target, "action": action, "time_s": time_s,
            **{k: res[k] for k in ("outer_door_open_fraction", "glass_door_open_fraction", "door_open", "doors_fully_open", "doors_fully_closed")}}


@dataclass
class UnifiedBlankJob:
    """Host-tracked handle metadata for an opt-in unified absorbance blank job."""
    handle: str
    device: str
    action: str = "read_absorbance"
    measurement: bool = True
    released_seq: int | None = None


def _invalid(parameter: str, message: str, fix: str) -> None:
    raise ValidationError(parameter, message, fix)


def _exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)


def reader_blank_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``reader_blank_jobs``."""
    if isinstance(source, Mapping):
        return bool(source.get("reader_blank_jobs", False))
    us = getattr(source, "unified_session", None)
    return bool(getattr(us, "reader_blank_jobs", False))


def unified_help_commands(base_commands: Mapping[str, str], enabled: bool, *, set_enabled: bool = False) -> dict[str, str]:
    out = dict(base_commands)
    if set_enabled:
        out["set"] = "set DEVICE --FIELD VALUE [--FIELD VALUE ...] [--args JSON]"
    if enabled:
        out.update(_UNIFIED_READER_EXTRA_USAGE)
    return out


def reader_blank_action_schema(dev_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    ps = dev_snapshot["public_state"]
    wavelengths = list(ps.get("wavelengths_nm", [450, 600]))
    dur_s = float(ps.get("seconds_per_read", 8.0))
    return {
        "description": "Start a simulated empty-microplate blank absorbance read job on the seated plate.",
        "arguments": {
            "wavelength": {"type": "integer", "unit": "nm", "enum": wavelengths, "required": True},
            "wells": {"type": "wells", "required": True},
            "flashes": {"type": "integer", "minimum": FLASH_RANGE[0], "maximum": FLASH_RANGE[1], "required": False},
            "read_order": {"type": "string", "enum": list(READ_ORDERS), "required": False},
            "pathcheck": {"type": "boolean", "required": False},
        },
        "preconditions": "reader idle, tray closed, confirmed empty microplate_96 seated on tray",
        "synchronous": False,
        "measurement": True,
        "cancel_supported": True,
        "duration_s": dur_s,
        "budget": ["actions", "reads"],
    }


def _parse_wavelength(raw: Any, allowed: list[int]) -> int:
    if type(raw) is bool:
        _invalid("wavelength", "Expected an integer wavelength in nm", f"use one of {allowed}")
    val: int | None = None
    if type(raw) is int:
        val = raw
    elif isinstance(raw, str):
        num = parse_quantity(raw, "nm", parameter="wavelength")
        if num.is_integer():
            val = int(num)
    if val is None or val not in allowed:
        _invalid("wavelength", f"Unsupported wavelength {raw!r}", f"use one of {allowed}")
    return val


def _parse_wells(raw: Any) -> list[str]:
    items: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("["):
            try:
                items = json.loads(text)
            except ValueError:
                _invalid("wells", "Invalid JSON well list", "pass comma-separated wells like A1,A2 or a JSON list")
        else:
            items = [part.strip() for part in text.split(",") if part.strip()]
    if not isinstance(items, list) or not items:
        _invalid("wells", "Select one or more valid 96-well positions", "pass wells such as A1,A2")
    wells: list[str] = []
    for item in items:
        if type(item) is not str or not _WELL_ID_RE.fullmatch(item):
            _invalid("wells", f"Invalid 96-well position {item!r}", "use well IDs from A1 through H12")
        wells.append(item)
    if len(set(wells)) != len(wells):
        _invalid("wells", "Well positions must be unique", "remove duplicate well IDs")
    return wells


def _parse_flashes(raw: Any) -> int:
    lo, hi = FLASH_RANGE
    if type(raw) is bool:
        _invalid("flashes", f"flashes must be an integer from {lo} to {hi}", f"use an integer in [{lo}, {hi}]")
    val: int | None = None
    if type(raw) is int:
        val = raw
    elif isinstance(raw, str):
        try:
            val = int(raw.strip())
        except ValueError:
            val = None
    if val is None or not (lo <= val <= hi):
        _invalid("flashes", f"flashes must be an integer from {lo} to {hi}", f"use an integer in [{lo}, {hi}]")
    return val


def _parse_bool_flag(raw: Any, name: str) -> bool:
    if type(raw) is bool:
        return raw
    if isinstance(raw, str) and raw.strip() in ("true", "false"):
        return raw.strip() == "true"
    _invalid(name, f"{name} must be true or false", f"pass --{name} true or false")
    return False


def normalize_reader_blank_call(dev_snapshot: Mapping[str, Any], supplied: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize ``call <reader> read_absorbance`` arguments purely from public state."""
    allowed_keys = {"wavelength", "wells", *_READ_OPTIONS_PUBLIC}
    if extra := (set(supplied) - allowed_keys):
        _invalid(next(iter(extra)), "Unknown parameter", f"use only {', '.join(sorted(allowed_keys))}")
    if "wavelength" not in supplied:
        _invalid("wavelength", "Missing required parameter", "add --wavelength VALUE")
    if "wells" not in supplied:
        _invalid("wells", "Missing required parameter", "add --wells A1,A2")
    allowed_wls = [int(w) for w in dev_snapshot["public_state"].get("wavelengths_nm", [450, 600])]
    values: dict[str, Any] = {
        "wavelength": _parse_wavelength(supplied["wavelength"], allowed_wls),
        "wells": _parse_wells(supplied["wells"]),
    }
    if "flashes" in supplied:
        values["flashes"] = _parse_flashes(supplied["flashes"])
    if "read_order" in supplied:
        ro = supplied["read_order"]
        if type(ro) is not str or ro not in READ_ORDERS:
            _invalid("read_order", f"read_order must be one of {', '.join(READ_ORDERS)}", f"choose from {', '.join(READ_ORDERS)}")
        values["read_order"] = ro
    if "pathcheck" in supplied:
        values["pathcheck"] = _parse_bool_flag(supplied["pathcheck"], "pathcheck")
    return values


def normalize_unified_wait(snapshot: Mapping[str, Any], rest: list[str]) -> dict[str, Any]:
    """Normalize ``wait DURATION`` or ``wait JOB [--max DURATION]`` when unified jobs are enabled."""
    from .request_parse import _flag_values

    if not _kp.any_unified_jobs_enabled(snapshot):
        raise UnsupportedAction("Command 'wait' is not enabled in the Phase 4 empty-carrier slice", "use help to list commands")
    if not rest or rest[0].startswith("--"):
        _invalid("arguments", "wait requires a job handle or duration", "wait JOB [--max DURATION] | wait DURATION")
    first = rest[0]
    if len(rest) == 1:
        try:
            dur = parse_quantity(first, "s", parameter="duration", minimum=0.0)
        except ValidationError:
            if not first.strip():
                _invalid("job", "Invalid job handle", "give a job ID from call or status")
            return {"job": first}
        return {"duration": dur}
    opts = _flag_values(rest[1:])
    if set(opts) - {"max"} or "max" not in opts:
        _invalid("arguments", "Invalid wait options", "wait JOB [--max DURATION] | wait DURATION")
    return {"job": first, "max": parse_quantity(opts["max"], "s", parameter="max", minimum=0.0)}


def normalize_unified_recover(snapshot: Mapping[str, Any], rest: list[str]) -> dict[str, Any]:
    if not _kp.any_unified_jobs_enabled(snapshot):
        raise UnsupportedAction("Command 'recover' is not enabled in the Phase 4 empty-carrier slice", "use help to list commands")
    if len(rest) != 1 or rest[0].startswith("--"):
        _invalid("arguments", "recover requires a single device ID", "recover DEVICE")
    device = rest[0]
    if device not in snapshot["devices"]:
        _invalid("device", "Unknown device", "use a device ID from list --kind devices")
    return {"device": device}


def _public_job_from_adapter_record(job: UnifiedBlankJob, rec: Mapping[str, Any]) -> dict[str, Any]:
    """Build strictly S2-safe public job status view (NEVER includes measurements)."""
    view: dict[str, Any] = {
        "job": job.handle,
        "measurement_id": job.handle,
        "device": job.device,
        "action": job.action,
        "plate_id": rec["plate_id"],
        "status": rec["status"],
        "mode": rec["mode"],
        "wavelength_nm": rec["wavelength_nm"],
        "wells": list(rec["wells"]),
        "started_s": rec["started_s"],
        "expected_finish_s": rec["expected_finish_s"],
    }
    if "options" in rec:
        view["options"] = {k: deepcopy(rec["options"][k]) for k in _READ_OPTIONS_PUBLIC if k in rec["options"]}
    if "finished_s" in rec:
        view["finished_s"] = rec["finished_s"]
    if "elapsed_s" in rec:
        view["elapsed_s"] = rec["elapsed_s"]
    if rec["status"] == "failed":
        err = rec.get("error") or {}
        view["error_id"] = str(err.get("code") or err.get("error_id") or "read_failed")
    if job.released_seq is not None:
        view["released_seq"] = job.released_seq
    return view


def public_reader_job(session: Any, job_id: str) -> dict[str, Any]:
    job = _require_live_job(session, job_id)
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldAbsorbanceReaderAdapter)
    return _public_job_from_adapter_record(job, adapter.read_result(job.handle))


def public_reader_readings(session: Any, job_id: str) -> dict[str, Any]:
    """Strictly whitelisted measurement payload for a completed blank read job."""
    job = _require_live_job(session, job_id)
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldAbsorbanceReaderAdapter)
    rec = adapter.read_result(job.handle)
    assert rec["status"] == "completed"
    view = _public_job_from_adapter_record(job, rec)
    view["measurements"] = [
        {k: deepcopy(row[k]) for k in _MEASUREMENT_PUBLIC_FIELDS if k in row}
        for row in rec.get("measurements", ())
    ]
    return view


def public_unified_job(session: Any, job_id: str) -> dict[str, Any]:
    job = _require_live_job(session, job_id)
    if isinstance(job, _kp.UnifiedKbfJob):
        return _kp.public_kbf_job(session, job)
    return public_reader_job(session, job.handle)


def snapshot_reader_jobs(session: Any) -> dict[str, dict[str, Any]]:
    if not _kp.any_unified_jobs_enabled(session):
        return {}
    return {jid: public_unified_job(session, jid) for jid in session.jobs}


def device_job_fields(session: Any, dev_id: str) -> tuple[str | None, list[str]]:
    if not _kp.any_unified_jobs_enabled(session):
        return None, []
    adapter = session.unified_session.adapters.get(dev_id)
    if isinstance(adapter, WorldAbsorbanceReaderAdapter) and reader_blank_enabled(session):
        active = adapter.active_job_id
    elif isinstance(adapter, WorldKBFAdapter) and _kp.kbf_any_enabled(session):
        active = adapter.active_job_id
    else:
        active = None
    dev_jobs = [jid for jid, job in session.jobs.items() if job.device == dev_id]
    return active, dev_jobs


def outstanding_running_jobs(session: Any) -> list[str]:
    if not _kp.any_unified_jobs_enabled(session):
        return []
    out: list[str] = []
    for jid in session.jobs:
        if public_unified_job(session, jid)["status"] == "running":
            out.append(jid)
    return out


def _require_live_job(session: Any, job_id: str) -> UnifiedBlankJob | _kp.UnifiedKbfJob:
    job = session.jobs.get(job_id)
    if not isinstance(job, (UnifiedBlankJob, _kp.UnifiedKbfJob)):
        raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "use status to list session jobs")
    return job


def _job_envelope(job: UnifiedBlankJob | _kp.UnifiedKbfJob) -> dict[str, Any]:
    if isinstance(job, _kp.UnifiedKbfJob):
        return _kp.kbf_job_envelope(job)
    return {"device": job.device, "action": job.action, "job": job.handle, "measurement_id": job.handle}


def _read_failed_error(session: Any, job: UnifiedBlankJob) -> DefinedExecutionError:
    adapter = session.unified_session.adapters[job.device]
    fix = (
        f"call recover on {job.device} before starting a new read"
        if adapter.state == "faulted"
        else f"inspect {job.device} before starting a new read"
    )
    return DefinedExecutionError("read_failed", "The read failed and returned no values.", fix)


def execute_live_read_absorbance(session: Any, target: str, values: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """Admit a simulated empty-plate blank absorbance job via ``WorldAbsorbanceReaderAdapter``."""
    us = session.unified_session
    adapter = us.adapters[target]
    assert isinstance(adapter, WorldAbsorbanceReaderAdapter)
    session.require_budget({"actions": 1, "reads": 1})
    options = {k: values[k] for k in _READ_OPTIONS_PUBLIC if k in values}
    try:
        acc = adapter.start_read(values["wavelength"], values["wells"], **options)
    except (SlotError, DeviceFault, DeadlineError) as exc:
        session.charge({"actions": 1})
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    except ValueError as exc:
        session.charge({"actions": 1})
        raise _exec_err("CommandRejected", str(exc), f"inspect read {target} and plate state before starting a read") from None
    session.charge({"actions": 1, "reads": 1})
    job_id = str(acc["job_id"])
    job = UnifiedBlankJob(handle=job_id, device=target)
    session.jobs[job_id] = job
    out.update(_job_envelope(job))
    return _public_job_from_adapter_record(job, acc)


def execute_live_status(session: Any, args: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    if "job" in args:
        job = _require_live_job(session, args["job"])
        out.update(_job_envelope(job))
        return public_unified_job(session, job.handle)
    return {"jobs": [public_unified_job(session, jid) for jid in session.jobs]}


def execute_live_wait(session: Any, args: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """Advance ``LabWorld`` timeline monotonically without releasing any measurements or chamber logs."""
    world = session.unified_session.world
    before_us = world.time_us
    price = {"actions": int(session.pricing.get("wait_actions", 0))}
    if "job" in args:
        job = _require_live_job(session, args["job"])
        out.update(_job_envelope(job))
        adapter = session.unified_session.adapters[job.device]
        rec = adapter.job_receipt(job.handle) if isinstance(job, _kp.UnifiedKbfJob) else adapter.read_result(job.handle)
        if rec["status"] == "running":
            planned_us = int(rec["expected_finish_us"])
            if "max" in args:
                cap_us = to_microseconds(args["max"])
                target_us = min(planned_us, before_us + cap_us)
            else:
                target_us = planned_us
            if target_us > MAX_TIME_US:
                _invalid("max", "Wait target exceeds representable simulation time", "give a smaller --max duration")
            session.require_time_target(target_us)
            session.require_budget(price)
            session.charge(price)
            if target_us > before_us:
                world.advance_to_us(target_us)
        else:
            session.require_budget(price)
            session.charge(price)
        session.sync_unified_time_us(world.time_us)
        after_view = public_unified_job(session, job.handle)
        out["done"] = after_view["status"] != "running"
        if after_view["status"] == "failed":
            raise _kp.kbf_fault_error(job.device) if isinstance(job, _kp.UnifiedKbfJob) else _read_failed_error(session, job)
        return {"waited_s": clock_difference(world.time_us, before_us), "progress": after_view}

    dur_us = to_microseconds(args["duration"])
    target_us = before_us + dur_us
    if target_us > MAX_TIME_US:
        _invalid("duration", "Duration is outside the representable simulation time", "give a smaller duration")
    session.require_time_target(target_us)
    session.require_budget(price)
    session.charge(price)
    running_before = {jid for jid in session.jobs if public_unified_job(session, jid)["status"] == "running"}
    if target_us > before_us:
        world.advance_to_us(target_us)
    session.sync_unified_time_us(world.time_us)
    finished = [
        public_unified_job(session, jid)
        for jid in session.jobs
        if jid in running_before and public_unified_job(session, jid)["status"] != "running"
    ]
    return {"waited_s": clock_difference(world.time_us, before_us), "finished_jobs": finished}


def execute_live_cancel(
    session: Any, args: Mapping[str, Any], out: dict[str, Any], *, batch_receive_seq: int | None = None
) -> dict[str, Any]:
    job = _require_live_job(session, args["job"])
    if isinstance(job, _kp.UnifiedKbfJob):
        return _kp.execute_live_kbf_cancel(session, job, out, batch_receive_seq=batch_receive_seq)
    out.update(device=job.device, action="cancel", job=job.handle, measurement_id=job.handle)
    price = {"actions": int(session.pricing.get("cancel_actions", 0))}
    session.require_budget(price)
    session.charge(price)
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldAbsorbanceReaderAdapter)
    cur = adapter.read_result(job.handle)
    if cur["status"] != "running":
        raise _exec_err("CommandRejected", f"Job {job.handle} is already {cur['status']}", "only running jobs can be cancelled")
    try:
        cancelled = adapter.cancel(job.handle, status="cancelled", allow_terminal=False)
    except (SlotError, DeviceFault, DeadlineError) as exc:
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    session.sync_unified_time_us()
    return _public_job_from_adapter_record(job, cancelled)


def _batch_result_error() -> FrameworkError:
    return FrameworkError(
        "CommandExecutionNotFinished",
        "Measurements are released after the batch ends",
        "request result after the enclosing batch returns",
    )


def execute_live_result(
    session: Any, args: Mapping[str, Any], out: dict[str, Any], *, batch_receive_seq: int | None
) -> tuple[dict[str, Any], UnifiedBlankJob | None]:
    if batch_receive_seq is not None:
        raise _batch_result_error()
    job = _require_live_job(session, args["job"])
    if isinstance(job, _kp.UnifiedKbfJob):
        return _kp.execute_live_kbf_result(session, job, out, batch_receive_seq=batch_receive_seq)
    out.update(_job_envelope(job))
    adapter = session.unified_session.adapters[job.device]
    assert isinstance(adapter, WorldAbsorbanceReaderAdapter)
    rec = adapter.read_result(job.handle)
    status = rec["status"]
    if status == "running":
        raise FrameworkError("CommandExecutionNotFinished", "The job is still running", f"wait for {job.handle}")
    if status == "failed":
        raise _read_failed_error(session, job)
    if status in ("cancelled", "stopped"):
        return _public_job_from_adapter_record(job, rec), None
    readings = public_reader_readings(session, job.handle)
    return readings, (job if job.released_seq is None else None)


def _recover_unsupported(device: str, *, kbf_enabled: bool) -> UnsupportedAction:
    fix = "recover applies only to opt-in faulted devices"
    if not kbf_enabled:
        fix = "recover applies to faulted absorbance_reader devices"
    return UnsupportedAction(f"recover is not supported on {device!r}", fix)


def execute_live_recover(session: Any, args: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    device = args["device"]
    out.update(device=device, action="recover")
    adapter = session.unified_session.adapters[device]
    kbf_enabled = _kp.kbf_any_enabled(session)
    allowed = (
        (isinstance(adapter, WorldAbsorbanceReaderAdapter) and reader_blank_enabled(session))
        or (isinstance(adapter, WorldKBFAdapter) and kbf_enabled)
    )
    if not allowed:
        raise _recover_unsupported(device, kbf_enabled=kbf_enabled)
    session.require_budget({"recovery_attempts": 1})
    session.charge({"recovery_attempts": 1})
    try:
        st = adapter.recover()
    except (SlotError, DeviceFault) as exc:
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    return {"device": device, "state": str(st["state"])}


def publish_unified_reply(
    session: Any,
    out: dict[str, Any],
    code: int,
    interface: str,
    release_job: UnifiedBlankJob | None,
    *,
    publish: Callable[[Receipt], bool | None] | None,
) -> tuple[Receipt, bool | None]:
    """Publish a unified reply and commit an ``ActionLog`` ``release`` record iff delivered."""
    from .visibility import public_receipt

    payload = public_receipt(out)
    if release_job is None:
        reply = Receipt(payload, code)
        return reply, (True if publish is None else publish(reply))

    readings = public_reader_readings(session, release_job.handle)
    if release_job.released_seq is None:
        planned_seq = session.log.release_sequences(1)[0]
        payload["result"] = readings
        payload["release_seq"] = planned_seq
    else:
        planned_seq = None
        payload["result"] = readings

    reply = Receipt(payload, code)
    delivered = True if publish is None else publish(reply)
    if not delivered:
        return Receipt(public_receipt(out), code), delivered

    if planned_seq is not None:
        event = session.log.append(
            "release",
            time_s=session.time_s,
            interface=interface,
            job=release_job.handle,
            measurement_id=release_job.handle,
            readings=readings,
            visible_to="agent",
        )
        release_job.released_seq = int(event["release_seq"])
    return reply, True


# ------------------------------------------------------------------ pure public dry-run helpers

def project_read_duration_us(dev_snapshot: Mapping[str, Any], wells: list[str], options: Mapping[str, Any]) -> int:
    """Exact microsecond duration derived strictly from public reader state and request options."""
    ps = dev_snapshot["public_state"]
    timed = bool(ps.get("timed", False))
    if not (timed or options):
        raw_s = float(ps.get("seconds_per_read", 8.0))
    else:
        flashes = int(options.get("flashes", MODEL_PARAMETERS["flashes.reference"]["value"]))
        raw_s = len(wells) / 96.0 * plate_read_seconds(flashes)
    return seconds_to_us(raw_s, name="read_duration_s")


def dry_check_reader_idle(proj: Any, target: str, op: str) -> None:
    dev = proj.state["devices"].get(target)
    if dev is None or dev.get("asset") != READER_ASSET_ID:
        return
    st = dev["state"]
    if st == "faulted":
        raise _exec_err("DeviceFaulted", f"{target} is faulted and cannot execute {op}", f"call recover on {target} before {op}")
    if st == "running":
        raise _exec_err("DeviceBusy", f"{target} is running an active read job and cannot execute {op}", f"wait for the active read on {target} to settle or cancel it first")


def _next_dry_job_id(proj: Any, target: str) -> str:
    prefix = f"{target}/read-"
    existing = set(proj.state.get("jobs", {}))
    seq = 1
    while f"{prefix}{seq}" in existing:
        seq += 1
    return f"{prefix}{seq}"


def settle_dry_due_jobs(proj: Any) -> list[dict[str, Any]]:
    finished: list[dict[str, Any]] = []
    for jid, jview in proj.state.get("jobs", {}).items():
        if jview["status"] != "running":
            continue
        due_us = to_microseconds(jview["expected_finish_s"])
        if due_us <= proj.time_us:
            jview["status"] = "completed"
            jview["finished_s"] = to_seconds(due_us)
            dev = proj.state["devices"][jview["device"]]
            dev["state"] = "idle"
            dev["active_job"] = None
            dev["public_state"]["state"] = "idle"
            if _kp.is_kbf_asset(dev):
                dev["public_state"]["active_job"] = None
            else:
                dev["public_state"]["active_job_id"] = None
                dev["public_state"]["active_deadline_s"] = None
            finished.append(deepcopy(jview))
    return finished


def dry_apply_read_absorbance(proj: Any, target: str, values: Mapping[str, Any]) -> dict[str, Any]:
    proj.require_budget({"actions": 1, "reads": 1})
    dev = proj.state["devices"][target]
    ps = dev["public_state"]
    try:
        dry_check_reader_idle(proj, target, "start_read")
        if ps.get("tray_open"):
            raise _exec_err("CommandRejected", f"{target} tray is open and must be closed before start_read", f"call close_tray on {target} first")
        plate_id = ps.get("plate_id")
        if not plate_id:
            raise _exec_err("CarrierMissing", f"{target}.tray has no confirmed carrier for start_read", f"load a compatible carrier onto {target}.tray before start_read")
        carrier = proj.state["carriers"].get(plate_id)
        if carrier is None or not carrier.get("confirmed"):
            raise _exec_err("CommandRejected", f"Carrier {plate_id} is not confirmed seated at {target}.tray", "confirm carrier slot first")
    except Exception:
        proj.charge({"actions": 1})
        raise
    proj.charge({"actions": 1, "reads": 1})
    options = {k: values[k] for k in _READ_OPTIONS_PUBLIC if k in values}
    dur_us = project_read_duration_us(dev, values["wells"], options)
    started_s = us_to_seconds(proj.time_us)
    due_us = proj.time_us + dur_us
    due_s = us_to_seconds(due_us)
    job_id = _next_dry_job_id(proj, target)
    jview: dict[str, Any] = {
        "job": job_id,
        "measurement_id": job_id,
        "device": target,
        "action": "read_absorbance",
        "plate_id": plate_id,
        "status": "running",
        "mode": "absorbance",
        "wavelength_nm": values["wavelength"],
        "wells": list(values["wells"]),
        **({"options": deepcopy(options)} if options else {}),
        "started_s": started_s,
        "expected_finish_s": due_s,
    }
    proj.state["jobs"][job_id] = jview
    dev["state"] = "running"
    dev["active_job"] = job_id
    dev["jobs"] = [*dev.get("jobs", []), job_id]
    ps["state"] = "running"
    ps["active_job_id"] = job_id
    ps["active_deadline_s"] = due_s
    return deepcopy(jview)


def dry_apply_status(proj: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    if "job" in args:
        jview = proj.state["jobs"].get(args["job"])
        if jview is None:
            raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "use status to list session jobs")
        return deepcopy(jview)
    return {"jobs": [deepcopy(jv) for jv in proj.state["jobs"].values()]}


def dry_apply_wait(proj: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    before_us = proj.time_us
    price = {"actions": int(proj.state.get("pricing", {}).get("wait_actions", 0))}
    if "job" in args:
        jview = proj.state["jobs"].get(args["job"])
        if jview is None:
            raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "use status to list session jobs")
        if jview["status"] == "running":
            planned_us = to_microseconds(jview["expected_finish_s"])
            target_us = min(planned_us, before_us + to_microseconds(args["max"])) if "max" in args else planned_us
            if target_us > MAX_TIME_US:
                _invalid("max", "Wait target exceeds representable simulation time", "give a smaller --max duration")
            proj.require_time_target(target_us)
            proj.charge(price)
            if target_us > before_us:
                proj.advance_us(target_us - before_us)
        else:
            proj.charge(price)
        if jview["status"] == "failed":
            if _kp.is_kbf_asset(proj.state["devices"][jview["device"]]):
                raise _kp.kbf_fault_error(jview["device"])
            raise DefinedExecutionError("read_failed", "The read failed and returned no values.", f"call recover on {jview['device']} before starting a new read")
        return {"waited_s": clock_difference(proj.time_us, before_us), "progress": deepcopy(jview)}

    dur_us = to_microseconds(args["duration"])
    target_us = before_us + dur_us
    if target_us > MAX_TIME_US:
        _invalid("duration", "Duration is outside the representable simulation time", "give a smaller duration")
    proj.require_time_target(target_us)
    proj.charge(price)
    finished = proj.advance_us(target_us - before_us) if target_us > before_us else []
    return {"waited_s": clock_difference(proj.time_us, before_us), "finished_jobs": finished}


def dry_apply_cancel(proj: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    jview = proj.state["jobs"].get(args["job"])
    if jview is None:
        raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "use status to list session jobs")
    price = {"actions": int(proj.state.get("pricing", {}).get("cancel_actions", 0))}
    proj.charge(price)
    if jview["status"] != "running":
        raise _exec_err("CommandRejected", f"Job {jview['job']} is already {jview['status']}", "only running jobs can be cancelled")
    now_s = to_seconds(proj.time_us)
    dev = proj.state["devices"][jview["device"]]
    if _kp.is_kbf_asset(dev):
        jview.update(status="cancelled", finished_s=now_s)
        dev["public_state"]["active_job"] = None
    else:
        elapsed_s = clock_difference(proj.time_us, to_microseconds(jview["started_s"]))
        jview.update(status="cancelled", finished_s=now_s, elapsed_s=elapsed_s)
        dev["public_state"]["active_job_id"] = None
        dev["public_state"]["active_deadline_s"] = None
    dev["state"] = "idle"
    dev["active_job"] = None
    dev["public_state"]["state"] = "idle"
    return deepcopy(jview)


def dry_apply_result(proj: Any, args: Mapping[str, Any], *, in_batch: bool) -> dict[str, Any]:
    if in_batch:
        raise _batch_result_error()
    jview = proj.state["jobs"].get(args["job"])
    if jview is None:
        raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "use status to list session jobs")
    if _kp.is_kbf_asset(proj.state["devices"][jview["device"]]):
        _kp.dry_apply_kbf_result(jview)
    st = jview["status"]
    if st == "running":
        raise FrameworkError("CommandExecutionNotFinished", "The job is still running", f"wait for {jview['job']}")
    if st == "failed":
        raise DefinedExecutionError("read_failed", "The read failed and returned no values.", f"call recover on {jview['device']} before starting a new read")
    if st in ("cancelled", "stopped"):
        return deepcopy(jview)
    raise _batch_result_error()


def dry_apply_recover(proj: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    device = args["device"]
    dev = proj.state["devices"][device]
    kbf_enabled = _kp.kbf_any_enabled(proj.state)
    allowed = (
        (dev["asset"] == READER_ASSET_ID and reader_blank_enabled(proj.state))
        or (dev["asset"] == KBF_ASSET_ID and kbf_enabled)
    )
    if not allowed:
        raise _recover_unsupported(device, kbf_enabled=kbf_enabled)
    proj.charge({"recovery_attempts": 1})
    if dev["state"] != "faulted":
        subject = "the reader" if dev["asset"] == READER_ASSET_ID else device
        raise _exec_err(
            "CommandRejected",
            f"{device} is {dev['state']!r} and does not require recovery",
            f"only call recover when {subject} is faulted",
        )
    dev["state"] = "idle"
    dev["active_job"] = None
    dev["public_state"]["state"] = "idle"
    if _kp.is_kbf_asset(dev):
        dev["public_state"]["active_job"] = None
    else:
        dev["public_state"]["active_job_id"] = None
        dev["public_state"]["active_deadline_s"] = None
    return {"device": device, "state": "idle"}
