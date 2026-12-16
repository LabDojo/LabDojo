"""Unified CLI/MCP full-family live dispatch, async job routing, and pure public dry-run.

Companion module to ``unified_family_registry.py`` keeping every ``labdojo/cli/*.py``
file under the 1000-line split gate while maintaining zero circular imports and zero
private simulator attribute accesses.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
import json
from math import isfinite
from typing import Any

from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError
from labdojo.simulator.lab_world import DeviceFault, LabWorld, SlotError

from .errors import UnsupportedAction
from . import unified_family_registry as _reg
from .units import to_microseconds, to_seconds


# ------------------------------------------------------------------ argument normalization


def _parse_num(raw: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(raw, bool):
        raise ValidationError(name, f"{name} must be a finite number", f"pass a numeric --{name.replace('_', '-')}")
    try:
        val = float(raw)
    except (TypeError, ValueError):
        raise ValidationError(name, f"{name} must be a finite number", f"pass a numeric --{name.replace('_', '-')}") from None
    if not isfinite(val) or (minimum is not None and val < minimum):
        raise ValidationError(name, f"{name} is out of range ({val!r})", f"pass a number >= {minimum}")
    return val


def _parse_json_val(raw: Any, name: str, expected: type) -> Any:
    if isinstance(raw, expected):
        return deepcopy(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise ValidationError(name, f"{name} must be valid JSON", f"pass valid JSON for --{name}") from None
        if isinstance(parsed, expected):
            return parsed
    kind = "object" if expected is dict else "array"
    raise ValidationError(name, f"{name} must be a JSON {kind}", f"pass a JSON {kind} for --{name}")


def normalize_family_call_arguments(
    schema: Mapping[str, Any],
    supplied: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and normalize arguments for full-family world and device actions."""
    arg_specs = schema.get("arguments", {})
    allowed = set(arg_specs)
    extra = set(supplied) - allowed
    if extra:
        bad = sorted(extra)[0]
        raise ValidationError(bad, f"Unknown parameter {bad!r}", f"use only {', '.join(sorted(allowed)) or 'no arguments'}")
    out: dict[str, Any] = {}
    for key, spec in arg_specs.items():
        if key not in supplied:
            if spec.get("required", False):
                raise ValidationError(key, f"Missing required parameter {key!r}", f"add --{key.replace('_', '-')} VALUE")
            continue
        raw = supplied[key]
        kind = spec["type"]
        if kind == "number":
            out[key] = _parse_num(raw, key, minimum=spec.get("minimum"))
        elif kind == "object":
            out[key] = _parse_json_val(raw, key, dict)
        elif kind == "array":
            out[key] = _parse_json_val(raw, key, list)
        else:
            if type(raw) is not str or not raw or raw != raw.strip():
                raise ValidationError(key, f"{key} must be a non-empty string", f"give a valid --{key.replace('_', '-')}")
            if "enum" in spec and raw not in spec["enum"]:
                raise ValidationError(key, f"{key}={raw!r} must be one of {spec['enum']}", f"use one of {', '.join(spec['enum'])}")
            out[key] = raw
    return out


# ------------------------------------------------------------------ live execution helpers


def _family_jobs_table(session: Any) -> dict[str, dict[str, Any]]:
    tbl = getattr(session, "unified_family_jobs", None)
    if tbl is None:
        tbl = {}
        session.unified_family_jobs = tbl
    return tbl


def execute_live_family_world_call(
    session: Any,
    action: str,
    values: Mapping[str, Any],
    resolve_slot_port: Callable[[Mapping[str, Any], str, str], tuple[str, tuple[str, str]]],
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Execute opt-in unified ``world`` actions (transfer_liquid, aliquot, retained_vial, advance)."""
    us = session.unified_session
    world: LabWorld = us.world

    if action == "advance":
        dur_s = float(values["duration_s"])
        delta_us = to_microseconds(dur_s)
        session.require_time_target(world.time_us + delta_us)
        session.require_budget({"actions": 1})
        session.charge({"actions": 1})
        report = world.advance_by(dur_s)
        session.sync_unified_time_us(world.time_us)
        _sync_settled_family_jobs(session)
        return _reg.sanitize_public_payload({
            "action": "advance",
            "duration_s": dur_s,
            "time_s": world.time_s,
            "time_us": world.time_us,
            "settled_jobs": [ev.job_id for ev in report.settled],
        })

    dur_s = float(values.get("duration_s", 0.0))
    if dur_s > 0.0:
        session.require_time_target(world.time_us + to_microseconds(dur_s))
    session.require_budget({"actions": 1})

    try:
        if action == "transfer_liquid":
            session.charge({"actions": 1})
            tx = world.transfer_liquid(
                values["src_carrier"],
                values["src_well"],
                values["dst_carrier"],
                values["dst_well"],
                float(values["volume_ul"]),
                aspirate_height_mm=values.get("aspirate_height_mm"),
                duration_s=dur_s,
                label=values.get("label"),
            )
            session.sync_unified_time_us(world.time_us)
            return _reg.sanitize_public_payload(tx.inspect())

        if action == "aliquot":
            pid, target_slot = resolve_slot_port(snapshot["slots"], values["target_slot"], "target_slot")
            fmt = _reg.resolve_family_carrier_format(values["target_format"])
            default_seal = "sealed" if fmt.well_area_mm2 is None else None
            session.charge({"actions": 1})
            tx = world.aliquot(
                values["src_carrier"],
                values["src_well"],
                float(values["volume_ul"]),
                fmt,
                target_slot,
                target_id=values.get("target_id"),
                target_well=values.get("target_well"),
                seal=default_seal,
                aspirate_height_mm=values.get("aspirate_height_mm"),
                duration_s=dur_s,
                label=str(values.get("label", "")),
            )
            session.sync_unified_time_us(world.time_us)
            return _reg.sanitize_public_payload({**tx.inspect(), "target_port": pid})

        if action == "return_retained_vial":
            from labdojo.simulator.world_analytical_family_adapter import return_retained_vial
            session.charge({"actions": 1})
            tx = return_retained_vial(
                world,
                values["carrier"],
                values["dst_carrier"],
                values["dst_well"],
                float(values["volume_ul"]),
                target_family=values.get("target_family"),
                duration_s=dur_s,
                label=values.get("label"),
            )
            session.sync_unified_time_us(world.time_us)
            return _reg.sanitize_public_payload(tx.inspect())

        if action == "aliquot_retained_vial":
            from labdojo.simulator.world_analytical_family_adapter import aliquot_retained_vial
            pid, target_slot = resolve_slot_port(snapshot["slots"], values["target_slot"], "target_slot")
            fmt = _reg.resolve_family_carrier_format(values["target_format"])
            default_seal = "sealed" if fmt.well_area_mm2 is None else None
            session.charge({"actions": 1})
            tx = aliquot_retained_vial(
                world,
                values["carrier"],
                float(values["volume_ul"]),
                fmt,
                target_slot,
                target_id=values.get("target_id"),
                target_well=values.get("target_well"),
                target_family=values.get("target_family"),
                seal=default_seal,
                duration_s=dur_s,
                label=str(values.get("label", "")),
            )
            session.sync_unified_time_us(world.time_us)
            return _reg.sanitize_public_payload({**tx.inspect(), "target_port": pid})
    except (SlotError, DeviceFault) as exc:
        raise _reg.make_exec_err(exc.error_id, exc.message, exc.fix) from None
    except ValueError as exc:
        raise ValidationError("arguments", str(exc), "check carrier, slot, well, and volume arguments") from None

    raise UnsupportedAction(f"Unsupported unified world action {action!r}", "use describe world")


def _record_family_job(session: Any, device_id: str, adapter: Any, started: Mapping[str, Any], action: str) -> dict[str, Any]:
    job_id = str(started.get("job_id") or started.get("job"))
    jobs = _family_jobs_table(session)
    jobs[job_id] = {
        "job_id": job_id,
        "device_id": device_id,
        "action": action,
        "adapter": adapter,
        "started_s": float(started.get("started_s", session.unified_session.world.time_s)),
        "expected_finish_s": float(started.get("expected_finish_s", session.unified_session.world.time_s)),
    }
    return _reg.sanitize_public_payload({
        "job": job_id,
        "job_id": job_id,
        "device": device_id,
        "action": action,
        "status": str(started.get("status", "running")),
        "started_s": jobs[job_id]["started_s"],
        "expected_finish_s": jobs[job_id]["expected_finish_s"],
    })


def _sync_settled_family_jobs(session: Any) -> None:
    jobs = getattr(session, "unified_family_jobs", None)
    if not jobs:
        return
    for jid, rec in list(jobs.items()):
        adapter = rec["adapter"]
        if hasattr(adapter, "job_result"):
            try:
                res = adapter.job_result(jid)
                rec["last_public"] = _reg.sanitize_public_payload(res)
            except Exception:
                pass


def execute_live_full_family_device_call(
    session: Any,
    target: str,
    action: str,
    values: Mapping[str, Any],
    adapter: Any,
    out: dict[str, Any],
) -> dict[str, Any]:
    """Execute a live CLI/MCP ``call <device> <action>`` on any Wave U2 full-family adapter."""
    us = session.unified_session
    asset = us.device_capabilities[target].asset
    session.require_budget({"actions": 1})
    session.charge({"actions": 1})

    try:
        if action == "recover":
            res = adapter.recover(values["slot"]) if (asset == "gridion_mk1" and "slot" in values) else adapter.recover()
            return _reg.sanitize_public_payload({"device": target, "action": "recover", "state": getattr(adapter, "state", "idle"), "detail": res})

        if action == "set_parameters":
            res = adapter.set_parameters(values["params"])
            return _reg.sanitize_public_payload(res)

        if asset in _reg.ANALYTICAL_FAMILY_ASSETS:
            if action == "run_sequence":
                started = adapter.run_sequence(values["rows"])
            elif action == "run_blank":
                started = adapter.run_blank()
            elif action == "run_method":
                started = adapter.run_method(values["rows"])
            else:
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            return _record_family_job(session, target, adapter, started, action)

        if asset in _reg.SYNTHESIS_FAMILY_ASSETS:
            if action != "start_job":
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            started = adapter.start_job(
                values.get("command"),
                values.get("arguments"),
                settings=values.get("settings"),
            )
            return _record_family_job(session, target, adapter, started, action)

        if asset in _reg.BIOPHYSICS_FAMILY_ASSETS:
            if action != "run_assay":
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            method_name = _reg.BIOPHYSICS_PRIMARY_METHOD[asset]
            started = getattr(adapter, method_name)(**dict(values.get("arguments") or {}))
            if isinstance(started, Mapping) and ("job_id" in started or "job" in started):
                return _record_family_job(session, target, adapter, started, action)
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": started})

        if asset == "gridion_mk1":
            slot = values["slot"]
            if action == "open_slot_lid":
                return _reg.sanitize_public_payload(adapter.open_slot_lid(slot))
            if action == "close_slot_lid":
                return _reg.sanitize_public_payload(adapter.close_slot_lid(slot))
            if action == "load_library":
                kw: dict[str, Any] = {}
                if "volume_ul" in values:
                    kw["volume_ul"] = float(values["volume_ul"])
                return _reg.sanitize_public_payload(adapter.load_library(slot, values["carrier"], **kw))
            if action == "prime_flow_cell":
                kw = {"buffer_ul": float(values["buffer_ul"])} if "buffer_ul" in values else {}
                started = adapter.prime_flow_cell(slot, **kw)
                return _record_family_job(session, target, adapter, started, action)
            if action == "check_flow_cell":
                kw = {"duration_s": float(values["duration_s"])} if "duration_s" in values else {}
                started = adapter.check_flow_cell(slot, **kw)
                return _record_family_job(session, target, adapter, started, action)
            if action == "start_sequencing":
                kw = {"run_duration_h": float(values["run_duration_h"])} if "run_duration_h" in values else {}
                started = adapter.start_sequencing(slot, **kw)
                return _record_family_job(session, target, adapter, started, action)
            if action == "wash_flow_cell":
                kw = {"duration_s": float(values["duration_s"])} if "duration_s" in values else {}
                started = adapter.wash_flow_cell(slot, **kw)
                return _record_family_job(session, target, adapter, started, action)
            raise UnsupportedAction(f"Unsupported GridION action {action!r}", f"use describe {target}")

        if asset in _reg.DNA_FAMILY_ASSETS:
            if action != "run_assay":
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            method_name = _reg.DNA_PRIMARY_METHOD[asset]
            started = getattr(adapter, method_name)(**dict(values.get("arguments") or {}))
            if isinstance(started, Mapping) and ("job_id" in started or "job" in started):
                return _record_family_job(session, target, adapter, started, action)
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": started})

        if action == "open_access":
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": adapter.open_access()})
        if action == "close_access":
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": adapter.close_access()})

        if asset in _reg.PHYSCHEM_FAMILY_ASSETS:
            if action != "start_method":
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            started = adapter.start_method(**dict(values.get("arguments") or {}))
            if isinstance(started, Mapping) and ("job_id" in started or "job" in started):
                return _record_family_job(session, target, adapter, started, action)
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": started})

        if asset in _reg.CELL_BEAD_FAMILY_ASSETS:
            if action != "run_assay":
                raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")
            method_name = {"bd_facsariaiii": "record_data", "cedex_hires": "start_multi_run", "kingfisher_flex": "start_run"}[asset]
            started = getattr(adapter, method_name)(**dict(values.get("arguments") or {}))
            if isinstance(started, Mapping) and ("job_id" in started or "job" in started):
                return _record_family_job(session, target, adapter, started, action)
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": started})

        if action == "start_operation":
            op_args = dict(values.get("arguments") or {})
            if "operation" in values:
                op_args["operation"] = values["operation"]
            started = adapter.start_operation(**op_args)
            if isinstance(started, Mapping) and ("job_id" in started or "job" in started):
                return _record_family_job(session, target, adapter, started, action)
            return _reg.sanitize_public_payload({"device": target, "action": action, "result": started})
    except (SlotError, DeviceFault) as exc:
        raise _reg.make_exec_err(exc.error_id, exc.message, exc.fix) from None
    except (TypeError, ValueError) as exc:
        raise ValidationError("arguments", str(exc), f"check action arguments with describe {target} {action}") from None

    raise UnsupportedAction(f"Unsupported action {action!r} on {target}", f"use describe {target}")


def family_job_status(session: Any, job_id: str | None) -> dict[str, Any] | None:
    jobs = getattr(session, "unified_family_jobs", None) or {}
    if job_id is not None:
        if job_id not in jobs:
            return None
        _sync_settled_family_jobs(session)
        rec = jobs[job_id]
        pub = rec.get("last_public") or {}
        return _reg.sanitize_public_payload({
            "job": job_id,
            "device": rec["device_id"],
            "action": rec["action"],
            "status": str(pub.get("status", "running")),
            "started_s": rec["started_s"],
            "expected_finish_s": rec["expected_finish_s"],
        })
    return None


def family_job_result(session: Any, job_id: str) -> dict[str, Any] | None:
    jobs = getattr(session, "unified_family_jobs", None) or {}
    if job_id not in jobs:
        return None
    _sync_settled_family_jobs(session)
    rec = jobs[job_id]
    adapter = rec["adapter"]
    pub = _reg.sanitize_public_payload(adapter.job_result(job_id))
    if pub.get("status") == "running":
        raise DefinedExecutionError("JobNotFinished", f"Job {job_id!r} is still running", f"wait {job_id} first")
    return {"job": job_id, "device": rec["device_id"], "status": pub.get("status"), "result": pub}


def family_job_wait(session: Any, args: Mapping[str, Any]) -> dict[str, Any] | None:
    jobs = getattr(session, "unified_family_jobs", None) or {}
    world: LabWorld = session.unified_session.world
    job_id = args.get("job")
    if job_id is not None:
        if job_id not in jobs:
            return None
        rec = jobs[job_id]
        target_s = max(world.time_s, float(rec["expected_finish_s"]))
        max_lim = args.get("max", args.get("max_s"))
        if max_lim is not None:
            target_s = min(target_s, world.time_s + float(max_lim))
        target_us = max(world.time_us, to_microseconds(target_s))
        session.require_time_target(target_us)
        session.require_budget({"actions": 1})
        session.charge({"actions": 1})
        world.advance_to(to_seconds(target_us))
        session.sync_unified_time_us(world.time_us)
        _sync_settled_family_jobs(session)
        pub = rec.get("last_public") or {}
        return _reg.sanitize_public_payload({
            "job": job_id,
            "device": rec["device_id"],
            "status": str(pub.get("status", "completed")),
            "time_s": world.time_s,
            "done": str(pub.get("status", "completed")) != "running",
        })
    raw_dur = args.get("duration", args.get("duration_s"))
    if raw_dur is not None and _reg.any_family_extension_enabled(session):
        dur_s = float(raw_dur)
        delta_us = to_microseconds(dur_s)
        session.require_time_target(world.time_us + delta_us)
        session.require_budget({"actions": 1})
        session.charge({"actions": 1})
        report = world.advance_by(dur_s)
        session.sync_unified_time_us(world.time_us)
        _sync_settled_family_jobs(session)
        return _reg.sanitize_public_payload({
            "duration_s": dur_s,
            "time_s": world.time_s,
            "settled_jobs": [ev.job_id for ev in report.settled],
        })
    return None


def family_job_cancel(session: Any, job_id: str) -> dict[str, Any] | None:
    jobs = getattr(session, "unified_family_jobs", None) or {}
    if job_id not in jobs:
        return None
    rec = jobs[job_id]
    adapter = rec["adapter"]
    session.require_budget({"actions": 1})
    session.charge({"actions": 1})
    try:
        if hasattr(adapter, "cancel_job"):
            res = adapter.cancel_job(job_id)
        else:
            res = adapter.cancel(job_id)
    except (SlotError, DeviceFault) as exc:
        raise _reg.make_exec_err(exc.error_id, exc.message, exc.fix) from None
    rec["last_public"] = _reg.sanitize_public_payload(res if isinstance(res, Mapping) else {"status": "cancelled"})
    return _reg.sanitize_public_payload({"job": job_id, "device": rec["device_id"], "status": "cancelled"})


def dispatch_family_job_cmd(session: Any, cmd: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """Handle status/wait/cancel/result/recover when targeting a Wave U2 full-family job or device."""
    if cmd == "status":
        return family_job_status(session, args.get("job"))
    if cmd == "wait":
        return family_job_wait(session, args)
    if cmd == "cancel":
        return family_job_cancel(session, args["job"])
    if cmd == "result":
        return family_job_result(session, args["job"])
    if cmd == "recover":
        dev_id = args["device"]
        adapter = session.unified_session.adapters.get(dev_id)
        if adapter is not None and _reg.is_full_family_adapter(adapter):
            session.require_budget({"actions": 1})
            session.charge({"actions": 1})
            try:
                res = adapter.recover()
            except (SlotError, DeviceFault) as exc:
                raise _reg.make_exec_err(exc.error_id, exc.message, exc.fix) from None
            return _reg.sanitize_public_payload({"device": dev_id, "state": getattr(adapter, "state", "idle"), "detail": res})
    return None


# ------------------------------------------------------------------ pure public dry-run projections


def dry_apply_family_world_call(
    proj: Any,
    action: str,
    values: Mapping[str, Any],
    resolve_slot_port: Callable[[Mapping[str, Any], str, str], tuple[str, tuple[str, str]]],
) -> dict[str, Any]:
    """Pure public dry-run projection for full-family and inert-depth ``world`` actions."""
    if action == "advance":
        dur_s = float(values["duration_s"])
        delta_us = to_microseconds(dur_s)
        proj.require_time_target(proj.time_us + delta_us)
        proj.charge({"actions": 1})
        proj.advance_us(delta_us)
        return {"action": "advance", "duration_s": dur_s, "time_s": proj.state["time_s"], "time_us": proj.time_us, "settled_jobs": []}

    dur_s = float(values.get("duration_s", 0.0))
    delta_us = to_microseconds(dur_s) if dur_s > 0.0 else 0
    if delta_us > 0:
        proj.require_time_target(proj.time_us + delta_us)

    def _check_carrier_unlocked(cid: str, param: str) -> dict[str, Any]:
        if cid not in proj.state["carriers"]:
            raise ValidationError(param, f"Unknown carrier {cid!r}", "use a carrier ID from list --kind carriers")
        c = proj.state["carriers"][cid]
        slot = c.get("slot")
        if slot and slot[0] in proj.state["devices"] and proj.state["devices"][slot[0]]["state"] == "running":
            raise _reg.make_exec_err("DeviceBusy", f"Carrier {cid!r} is seated on running device {slot[0]!r}", "wait for active job")
        return c

    if action in ("transfer_liquid", "return_retained_vial"):
        src_key = "src_carrier" if action == "transfer_liquid" else "carrier"
        _check_carrier_unlocked(values[src_key], src_key)
        _check_carrier_unlocked(values["dst_carrier"], "dst_carrier")
        proj.charge({"actions": 1})
        if delta_us > 0:
            proj.advance_us(delta_us)
        out: dict[str, Any] = {
            "status": "completed",
            "ok": True,
            "op": "transfer_liquid",
            "time_s": proj.state["time_s"],
            "time_us": proj.time_us,
            "instrument": "pipette",
            "source": [values[src_key], values.get("src_well", "A1")],
            "target": [values["dst_carrier"], values["dst_well"]],
            "set_volume_ul": float(values["volume_ul"]),
        }
        if "aspirate_height_mm" in values:
            out["aspirate_height_mm"] = float(values["aspirate_height_mm"])
        return out

    if action in ("aliquot", "aliquot_retained_vial"):
        src_key = "src_carrier" if action == "aliquot" else "carrier"
        _check_carrier_unlocked(values[src_key], src_key)
        pid, target_slot = resolve_slot_port(proj.state["slots"], values["target_slot"], "target_slot")
        sv = proj.state["slots"][pid]
        if sv["occupant"] is not None:
            raise _reg.make_exec_err("PositionOccupied", f"Slot {pid!r} already holds {sv['occupant']!r}", "choose an empty slot")
        fmt = _reg.resolve_family_carrier_format(values["target_format"])
        if sv["accepts"] and fmt.name not in sv["accepts"]:
            raise _reg.make_exec_err("WrongFormat", f"Slot {pid!r} does not accept format {fmt.name!r}", "choose a format-compatible slot")
        proj.charge({"actions": 1})
        if delta_us > 0:
            proj.advance_us(delta_us)
        new_id = str(values.get("target_id") or f"dry-carrier-{len(proj.state['carriers']) + 1}")
        proj.state["carriers"][new_id] = {
            "id": new_id, "format": fmt.name, "category": fmt.category, "label": str(values.get("label", "")),
            "sealed": fmt.default_seal == "sealed", "slot": [target_slot[0], target_slot[1]], "port_id": pid,
            "state": "occupied", "confirmed": True, "uncertain": False, "candidate_slots": [],
            "requires_manual_position_confirmation": False,
        }
        sv["occupant"] = new_id
        sv["available"] = False
        proj.state["locations"][new_id] = {"slot": [target_slot[0], target_slot[1]], "port_id": pid}
        out = {
            "status": "completed", "ok": True, "op": "aliquot", "time_s": proj.state["time_s"], "time_us": proj.time_us,
            "instrument": "pipette", "source": [values[src_key], values.get("src_well", "A1")],
            "target": [new_id, values.get("target_well") or (fmt.single_well_name or "A1")],
            "set_volume_ul": float(values["volume_ul"]), "carrier_id": new_id,
            "target_format": fmt.name, "target_slot": [target_slot[0], target_slot[1]], "target_port": pid,
        }
        if "aspirate_height_mm" in values:
            out["aspirate_height_mm"] = float(values["aspirate_height_mm"])
        return out

    raise UnsupportedAction(f"Unsupported dry-run world action {action!r}", "use describe world")


def dry_apply_full_family_device_call(proj: Any, target: str, action: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Pure public dry-run projection for a Wave U2 full-family device call."""
    dev = proj.state["devices"][target]
    if action != "recover" and dev["state"] == "faulted":
        raise _reg.make_exec_err("DeviceFaulted", f"{target} is faulted", f"call recover on {target}")
    if action == "recover" and dev["state"] != "faulted":
        raise _reg.make_exec_err("NotFaulted", f"{target} is not faulted", "recover only clears a faulted device")
    proj.charge({"actions": 1})
    if action == "recover":
        dev["state"] = "idle"
        return {"device": target, "action": "recover", "state": "idle"}
    if action in ("open_access", "close_access"):
        is_open = action == "open_access"
        for sv in proj.state["slots"].values():
            if sv["owner"] == target:
                sv["access_open"] = is_open
        return {"device": target, "action": action, "access_open": is_open}
    if action == "set_parameters":
        return {"device": target, "action": "set_parameters", "settings": deepcopy(values["params"])}
    return {"device": target, "action": action, "status": "projected", "time_s": proj.state["time_s"]}


__all__ = [
    "dispatch_family_job_cmd",
    "dry_apply_family_world_call",
    "dry_apply_full_family_device_call",
    "execute_live_family_world_call",
    "execute_live_full_family_device_call",
    "family_job_cancel",
    "family_job_result",
    "family_job_status",
    "family_job_wait",
    "normalize_family_call_arguments",
]
