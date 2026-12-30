"""Phase 4 unified world CLI/MCP routing, managed empty-carrier execution, and pure public dry-run.

Decoupled from ``labdojo.cli.core``, ``labdojo.cli.session``, ``labdojo.cli.request_parse``,
and ``labdojo.cli.visibility`` at import time (zero circular imports, strictly < 1000 lines).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import shlex
from traceback import format_exc
from typing import Any, Literal

from labdojo.labworld import FULL_LAYOUT_IDS, transfer, transport
from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, FrameworkError, ValidationError
from labdojo.simulator.lab_world import DeviceFault, SlotError
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, KBF_DOOR_ACTUATION_S, WorldKBFAdapter
from labdojo.simulator.world_reader_adapter import READER_ASSET_ID, WorldAbsorbanceReaderAdapter

from . import unified_dsc2500_custody as _dc
from . import unified_family_dispatch as _fd
from . import unified_family_registry as _fr
from . import unified_material as _um
from . import unified_gridion_monitor as _gm
from . import unified_hplc1260_custody as _hc
from . import unified_kbf_program as _kp
from . import unified_mya4_custody as _mc
from . import unified_reader_blank as _rb
from . import unified_shaker_custody as _sc
from . import unified_world_positions as _wp
from .errors import SessionSealed, StationFault, UnsupportedAction, error_payload
from .log import reply_evidence as _reply_evidence
from .receipt import EXIT_INTERNAL_ERROR, EXIT_OK, Receipt, canonical_json
from .session_build import COUNTERS, clock_difference, close_unified_session, log_budget, unified_evaluator_state, utc_timestamp
from .unified_world import UNIFIED_WORLD_BACKEND, UNIFIED_WORLD_SCHEMA_VERSION
from .units import MAX_TIME_US, limit_microseconds, remaining_seconds, to_microseconds, to_seconds

UNIFIED_COMMANDS: dict[str, str] = {
    "task": "task", "list": "list [--kind devices|plates|carriers|ports|slots] [--inventory]",
    "describe": "describe DEVICE|world [ACTION|--available|--instance]", "read": "read DEVICE|world [FIELD ...]",
    "call": "call DEVICE|world ACTION [--ARG VALUE ...] [--args JSON]", "status": "status [JOB]",
    "time": "time", "log": "log [--last N]", "note": "note TEXT", "submit": "submit --answer JSON",
    "batch": "batch --text TEXT [--dry-run]", "help": "help [COMMAND]",
}
_BATCH_CHARGED = frozenset(("call", "transfer", "batch"))
_BATCH_CHARGED_JOBS = frozenset(("call", "transfer", "wait", "cancel", "recover", "batch"))
_BATCH_CHARGED_SET_JOBS = frozenset(("call", "transfer", "set", "wait", "cancel", "recover", "batch"))
_MUTATIONS = frozenset(("call", "transfer", "note", "submit"))
_MUTATIONS_JOBS = frozenset(("call", "transfer", "wait", "cancel", "recover", "note", "submit"))
_MUTATIONS_SET_JOBS = frozenset(("call", "transfer", "set", "wait", "cancel", "recover", "note", "submit"))
_LOG_RECEIPT_FIELDS = ("device", "job", "measurement_id", "done", "release_seq", "side_effects", "state_after")
_WORLD_TARGET = "world"
_UnifiedEnvelope, _parse_envelope, _parse_fraction = _rb.UnifiedEnvelope, _rb.parse_unified_envelope, _rb.parse_fraction
_replay_token, _budget_delta_dict, _kbf_door_result = _rb.replay_token, _rb.budget_delta_dict, _rb.kbf_door_result

@dataclass(frozen=True)
class UnifiedRequest:
    command: str
    canonical: str

    @property
    def arguments(self) -> dict[str, Any]:
        return json.loads(self.canonical)["arguments"]

@dataclass
class _UnifiedCachedRequest:
    identity: str
    request: dict[str, Any]
    reply: Receipt | None = None
    receipt: dict[str, Any] | None = None
    error: Exception | None = None
    pending_release: Any = None

def _help_commands(snapshot):
    cmds = _gm.gridion_help_commands(snapshot, _rb.unified_help_commands(UNIFIED_COMMANDS, _kp.any_unified_jobs_enabled(snapshot), set_enabled=_kp.kbf_equilibrate_enabled(snapshot)))
    if snapshot.get("layout_id") in FULL_LAYOUT_IDS:
        from labdojo.labworld.catalog import catalog_help
        if snapshot.get("transport_mode") in ("auto", "direct"):
            cmds["transfer"] = transport.usage(snapshot.get("task_version"))
        return {**cmds, **catalog_help(snapshot["layout_id"], snapshot.get("task_version"))}
    return cmds


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()

def _invalid(parameter: str, message: str, fix: str) -> None:
    raise ValidationError(parameter, message, fix)

def _exec_error(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)

def _device_call_actions(
    adapter: Any, blank_enabled: bool = False, kbf_enabled: bool = False, kbf_eq_enabled: bool = False,
) -> list[str]:
    if _fr.is_full_family_adapter(adapter):
        return sorted(_fr.full_family_device_action_schemas(getattr(adapter, "asset_id", getattr(adapter, "KEY", "")), adapter))
    if isinstance(adapter, WorldAbsorbanceReaderAdapter):
        return ["close_tray", "open_tray", "read_absorbance"] if blank_enabled else ["close_tray", "open_tray"]
    if isinstance(adapter, _dc.WorldDSC2500Adapter):
        return list(_dc.DSC2500_CALL_ACTIONS)
    if isinstance(adapter, (_sc.WorldPlateShakerAdapter, _gm.WorldGridIONEmptyAdapter, _hc.WorldHPLC1260Adapter, _mc.WorldMya4Adapter)):
        return []
    actions = ["close_door", "open_door", "set_door_fractions"] if adapter.official_ops else []
    actions.extend([*(["run_program"] if kbf_enabled else []), *(["equilibrate"] if (kbf_eq_enabled and adapter.official_ops) else [])])
    return sorted(actions)

def unified_public_snapshot(session: Any, *, include_command_specs: bool = False) -> dict[str, Any]:
    """Build an S2-clean public snapshot for a unified session (zero hidden values)."""
    _ = include_command_specs
    us = session.unified_session
    world = us.world
    session.sync_unified_time_us(world.time_us)
    blank_on, kbf_on, eq_on = _rb.reader_blank_enabled(session), _kp.kbf_program_enabled(session), _kp.kbf_equilibrate_enabled(session)
    w_inspect, time_s = world.inspect(), to_seconds(world.time_us)
    base = us.public_snapshot(_view=w_inspect)

    jobs = _rb.snapshot_unified_jobs(session)
    devices_pub: dict[str, dict[str, Any]] = {}
    for dev_id in sorted(us.adapters):
        adapter, cap, raw_dev = us.adapters[dev_id], us.device_capabilities[dev_id], w_inspect["devices"][dev_id]
        pub_state = deepcopy(base["devices"][dev_id]["public"])
        active_job, dev_jobs = _rb.device_job_fields(session, dev_id, jobs)
        devices_pub[dev_id] = {
            "device": dev_id, "asset": cap.asset, "family": cap.family, "official_ops": cap.official_ops,
            "handoff_mode": cap.handoff_mode, "time_s": time_s, "state": str(pub_state.get("state", "idle")),
            "public_state": pub_state, "capabilities": list(cap.capabilities),
            "call_actions": (sorted(cap.capabilities) if world.material_version == 2 and _fr.is_full_family_adapter(adapter)
                             else _device_call_actions(adapter, blank_on, kbf_on, eq_on)), "slots": list(raw_dev["slots"]),
            **_um.device_options(us, dev_id),
            **({"zone": us.zones[dev_id]} if dev_id in us.zones else {}),
            "active_job": active_job, "jobs": dev_jobs,
        }

    slots_pub: dict[str, dict[str, Any]] = {}
    slot_manual: dict[tuple[str, str], bool] = {}
    for sk in sorted(world.slot_keys()):
        owner, sid = sk
        pid = us.slot_to_port.get(sk, f"{owner}.{sid}")
        st, cap_obj, adapter = world.slot_status(sk), world.slot_capability(sk), us.adapters.get(owner)
        acc_field = cap_obj.access_field if cap_obj is not None else None
        raw_open = devices_pub[owner]["public_state"].get(acc_field) if (acc_field and owner in devices_pub) else None
        manual = bool(isinstance(adapter, WorldKBFAdapter) and devices_pub[owner]["public_state"].get("requires_manual_position_confirmation", False))
        slot_manual[sk] = manual
        slots_pub[pid] = {
            "slot": [owner, sid], "port_id": pid, "owner": owner, "slot_id": sid,
            **_um.metered.slot_flags(st), "accepts": list(base["slots"][pid]["accepts"]),
            "require_access_open": bool(cap_obj.require_access_open) if cap_obj is not None else False,
            "access_field": acc_field, "access_open": raw_open if isinstance(raw_open, bool) else None,
            "requires_manual_position_confirmation": manual,
        }
        if owner in devices_pub:
            _um.metered.project_exchange_slot(devices_pub[owner], slots_pub[pid])

    carriers_pub: dict[str, dict[str, Any]] = {}
    for cid in sorted(world.carrier_ids()):
        rec, cview = us.slot_index.carrier_record(cid), w_inspect["carriers"][cid]
        sk = rec.slot
        carriers_pub[cid] = {
            "id": cid, "format": cview["format"], "category": cview["category"], "label": cview["label"],
            "sealed": bool(cview["sealed"]), "slot": [sk[0], sk[1]] if sk is not None else None,
            "port_id": us.slot_to_port.get(sk) if sk is not None else None, "state": rec.state,
            "confirmed": rec.state == "occupied" and sk is not None, "uncertain": rec.state == "uncertain",
            "candidate_slots": [[s[0], s[1]] for s in rec.candidate_slots],
            "requires_manual_position_confirmation": bool(sk is not None and slot_manual.get(sk, False)),
        }

    if transport.carriers_enabled(us.layout_id, us.task_version):
        from labdojo.labworld.carrier_rules import annotate
        annotate(devices_pub, carriers_pub, version=us.task_version)
    return {
        "world_backend": UNIFIED_WORLD_BACKEND, "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION,
        "task_id": us.task_id, "task_version": us.task_version, "brief": us.brief, **transport.fields(us.public_manifest),
        **({"material_version": 2} if world.material_version == 2 else {}),
        **({"catalog_scope": _digest(session.session_id)} if us.layout_id in FULL_LAYOUT_IDS else {}),
        "layout_id": us.layout_id, "families": list(us.families), "time_s": time_s, "time_us": world.time_us,
        "sealed": bool(session.sealed), "budget_remaining": session.remaining(), "pricing": dict(session.pricing),
        "devices": devices_pub, "carriers": carriers_pub, "slots": slots_pub,
        "locations": us.public_locations(), "inventory": {}, "jobs": jobs,
        **({"reader_blank_jobs": True} if blank_on else {}), **({"kbf_empty_program": True} if kbf_on else {}),
        **({"kbf_empty_equilibrate": True} if eq_on else {}), **({"shaker_empty_custody": True} if _sc.shaker_custody_enabled(session) else {}),
        **({"gridion_empty_monitor": True} if _gm.gridion_monitor_enabled(session) else {}), **({"hplc1260_empty_custody": True} if _hc.hplc1260_custody_enabled(session) else {}),
        **({"mya4_empty_custody": True} if _mc.mya4_custody_enabled(session) else {}),
        **({"dsc2500_empty_custody": True} if _dc.dsc2500_custody_enabled(session) else {}),
        **({"unified_full_families": True} if _fr.full_families_enabled(session) else {}),
        **({"inert_depth_sampling": True} if _fr.inert_depth_enabled(session) else {}),
    }

def _check_target(snapshot: Mapping[str, Any], target: str) -> str:
    if target != _WORLD_TARGET and target not in snapshot["devices"]:
        _invalid("device", "Unknown device", "use a device ID from list --kind devices or 'world'")
    return target

def _describe_target_schema(snapshot: Mapping[str, Any], target: str, action: str | None = None) -> dict[str, Any]:
    if target == _WORLD_TARGET:
        actions: dict[str, dict[str, Any]] = {
            "move_carrier": {"description": "Move a carrier between known slots enforcing format and interlocks.", "arguments": {"carrier": {"type": "string", "required": True}, "to": {"type": "string", "required": True}}, "preconditions": "carrier confirmed, target free and format-compatible, source/target access open", "synchronous": True, "budget": ["actions", "moves"]},
            "confirm_carrier_slot": {"description": "Confirm the physical slot of an uncertain carrier.", "arguments": {"carrier": {"type": "string", "required": True}, "slot": {"type": "string", "required": True}}, "preconditions": "carrier is currently in uncertain state", "synchronous": True, "budget": ["actions"]},
            **_fr.extra_world_action_schemas(snapshot),
        }
        actions = _um.world_schemas(snapshot, actions)
        if action is not None:
            if action not in actions:
                raise UnsupportedAction("World action is unsupported", "use describe world to list available actions")
            return {"device": _WORLD_TARGET, "asset": "unified_world", "action": action, **actions[action]}
        return {"device": _WORLD_TARGET, "asset": "unified_world", "world_backend": UNIFIED_WORLD_BACKEND, "families": list(snapshot["families"]), "slots": sorted(snapshot["slots"]), "actions": actions, "settings": {}}

    dev = snapshot["devices"][_check_target(snapshot, target)]
    if _fr.full_families_enabled(snapshot) and dev["asset"] not in (READER_ASSET_ID, KBF_ASSET_ID):
        return _fr.describe_full_family_target(snapshot, target, action)
    if dev["asset"] == _gm.GRIDION_ASSET_ID:
        return _gm.gridion_describe_schema(snapshot, target, action)
    actions = {}
    if dev["asset"] == READER_ASSET_ID:
        actions = {
            "open_tray": {"description": "Extend reader robot tray for empty microplate_96 access.", "arguments": {}, "preconditions": "reader idle", "synchronous": True, "budget": ["actions"]},
            "close_tray": {"description": "Retract reader robot tray.", "arguments": {}, "preconditions": "reader idle", "synchronous": True, "budget": ["actions"]},
            **({"read_absorbance": _um.reader_action(snapshot, _rb.reader_blank_action_schema(dev))} if _rb.reader_blank_enabled(snapshot) else {}),
        }
        if snapshot.get("material_version") == 2:
            actions["open_tray"]["description"] = "Extend the reader tray for microplate_96 access."
    elif dev["asset"] == _dc.DSC2500_ASSET_ID:
        actions = _dc.dsc2500_action_schemas()
    elif dev["asset"] == KBF_ASSET_ID:
        if dev["official_ops"]:
            actions = {
                "open_door": {"description": "Fully open outer and inner glass doors (100%).", "arguments": {}, "preconditions": "KBF official_ops=true", "synchronous": True, "duration_s": KBF_DOOR_ACTUATION_S, "budget": ["actions", "time_s"]},
                "close_door": {"description": "Fully close inner glass and outer doors (0%).", "arguments": {}, "preconditions": "KBF official_ops=true", "synchronous": True, "duration_s": KBF_DOOR_ACTUATION_S, "budget": ["actions", "time_s"]},
                "set_door_fractions": {"description": "Set explicit outer and inner glass door opening fractions in [0.0, 1.0].", "arguments": {"outer": {"type": "number", "minimum": 0.0, "maximum": 1.0, "required": True}, "glass": {"type": "number", "minimum": 0.0, "maximum": 1.0, "required": True}}, "preconditions": "KBF official_ops=true; handoff requires both doors at 1.0", "synchronous": True, "budget": ["actions"]},
            }
        if _kp.kbf_program_enabled(snapshot):
            actions["run_program"] = _kp.kbf_run_program_action_schema(dev)
        if _kp.kbf_equilibrate_enabled(snapshot) and dev["official_ops"]:
            actions["equilibrate"] = _kp.kbf_equilibrate_action_schema(dev)
    if action is not None:
        if action not in actions:
            raise UnsupportedAction(f"Action {action!r} is not enabled on {target!r} in the Phase 4 empty-carrier slice", f"use describe {target} to list enabled actions")
        return {"device": target, "asset": dev["asset"], "action": action, **actions[action]}
    settings_pub = _kp.kbf_settings_schema(dev) if (dev["asset"] == KBF_ASSET_ID and _kp.kbf_equilibrate_enabled(snapshot)) else {}
    return {"device": target, "asset": dev["asset"], "family": dev["family"], "official_ops": dev["official_ops"], "handoff_mode": dev["handoff_mode"], "capabilities": list(dev["capabilities"]), "slots": list(dev["slots"]), "actions": actions, "settings": settings_pub}

def _require_pos_count(tokens: list[str], lo: int, hi: int, usage: str) -> None:
    if not (lo <= len(tokens) <= hi) or any(t.startswith("--") for t in tokens):
        _invalid("arguments", "Incorrect positional arguments", usage)

def _normalize_from_snapshot(snapshot: Mapping[str, Any], env: _UnifiedEnvelope) -> UnifiedRequest:
    from .request_parse import _flag_values, _json_object

    if env.error is not None:
        raise env.error
    if not env.tokens:
        _invalid("command", "Expected a command token list", "use help to list commands")
    try:
        for tok in env.tokens:
            tok.encode("utf-8")
    except UnicodeEncodeError:
        _invalid("arguments", "Command tokens must be valid UTF-8", "use valid UTF-8 text")

    if env.tokens[0] == "transfer" and "transport_mode" in snapshot:
        args = transfer.arguments(snapshot, env.tokens[1:])
        return UnifiedRequest("transfer", canonical_json({"command": "transfer", "arguments": args}))
    cmd, rest, catalog = _um.catalog_command(snapshot, env)
    if catalog is not None:
        return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": {"catalog": catalog}}))
    if cmd == "unknown":
        raise UnsupportedAction("Unknown command", "use help to list commands")
    if cmd == "set":
        return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": _kp.normalize_kbf_set_call(snapshot, rest)}))
    if cmd == "wait":
        return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": _dc.guard_dsc2500_wait(snapshot, _mc.guard_mya4_wait(snapshot, _hc.guard_hplc_wait(snapshot, _gm.guard_gridion_wait(snapshot, _rb.normalize_unified_wait(snapshot, rest)))))}))
    if cmd == "recover":
        return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": _dc.guard_dsc2500_recover(snapshot, _mc.guard_mya4_recover(snapshot, _hc.guard_hplc_recover(snapshot, _gm.guard_gridion_recover(snapshot, _rb.normalize_unified_recover(snapshot, rest)))))}))
    if cmd in ("result", "cancel"):
        _require_pos_count(rest, 1, 1, f"{cmd} JOB")
        return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": _dc.guard_dsc2500_job_handle(snapshot, cmd, _mc.guard_mya4_job_handle(snapshot, cmd, _hc.guard_hplc_job_handle(snapshot, cmd, _gm.guard_gridion_job_handle(snapshot, cmd, {"job": rest[0]}))))}))

    args: dict[str, Any] = {}
    if cmd in ("task", "time"):
        _require_pos_count(rest, 0, 0, UNIFIED_COMMANDS[cmd])
    elif cmd == "status":
        _require_pos_count(rest, 0, 1, _gm.gridion_status_usage(snapshot, UNIFIED_COMMANDS["status"]))
        if rest:
            args["job"] = rest[0]
    elif cmd == "list":
        opts = _flag_values(rest, switches=("inventory",))
        if extra := (set(opts) - {"kind", "inventory"}):
            _invalid(next(iter(extra)), "Unknown parameter", UNIFIED_COMMANDS["list"])
        if opts.get("kind") not in (None, "devices", "plates", "carriers", "ports", "slots"):
            _invalid("kind", "Unknown list kind", UNIFIED_COMMANDS["list"])
        args = opts
    elif cmd == "describe":
        if len(rest) == 2 and rest[1] in ("--available", "--instance"):
            args = {"device": _check_target(snapshot, rest[0]), rest[1][2:]: True}
        else:
            _require_pos_count(rest, 1, 2, UNIFIED_COMMANDS["describe"])
            args = {"device": _check_target(snapshot, rest[0])}
            if len(rest) == 2:
                _describe_target_schema(snapshot, rest[0], rest[1])
                args["action"] = rest[1]
    elif cmd == "read":
        _require_pos_count(rest, 1, max(1, len(rest)), UNIFIED_COMMANDS["read"])
        args = {"device": _check_target(snapshot, rest[0])}
        if len(rest) > 1:
            if len(set(rest[1:])) != len(rest[1:]):
                _invalid("field", "Duplicate state field", "request each field once")
            args["fields"] = sorted(rest[1:])
    elif cmd == "call":
        _require_pos_count(rest[:2], 2, 2, UNIFIED_COMMANDS["call"])
        target, action = _check_target(snapshot, rest[0]), rest[1]
        schema = _describe_target_schema(snapshot, target, action)
        aliases = ({"to": "slot"} if (target == _WORLD_TARGET and action == "confirm_carrier_slot")
                   else {"wavelength_nm": "wavelength"} if action == "read_absorbance"
                   else {"outer_open_fraction": "outer", "glass_open_fraction": "glass"} if action == "set_door_fractions" else {})
        supplied = _flag_values(rest[2:], object_args=True, aliases=aliases)
        if action == "read_absorbance":
            values = _rb.normalize_reader_blank_call(snapshot["devices"][target], supplied)
        elif action == "run_program":
            values = _kp.normalize_kbf_run_program_call(supplied)
        elif action == "equilibrate":
            values = _kp.normalize_kbf_equilibrate_call(supplied)
        elif (target == _WORLD_TARGET and action in _fr.FULL_FAMILY_WORLD_ACTIONS) or (_fr.full_families_enabled(snapshot) and target != _WORLD_TARGET and snapshot["devices"][target]["asset"] not in (READER_ASSET_ID, KBF_ASSET_ID)):
            values = _um.parse_family_values(snapshot, schema, supplied)
        else:
            allowed = set(schema["arguments"])
            if extra := (set(supplied) - allowed):
                _invalid(next(iter(extra)), "Unknown parameter", f"use only {', '.join(sorted(allowed)) or 'no arguments'}")
            values = {}
            for k, spec in schema["arguments"].items():
                if k not in supplied:
                    _invalid(k, "Missing required parameter", f"add --{k} VALUE")
                raw = supplied[k]
                values[k] = _parse_fraction(raw, k) if spec["type"] == "number" else (raw if (type(raw) is str and raw and raw == raw.strip()) else _invalid(k, f"{k} must be a non-empty string", f"give a valid --{k} value"))
        action, values = _um.validate_values(snapshot, target, action, values)
        guarded = _gm.guard_gridion_world_call(snapshot, target, action, values)
        guarded = _hc.guard_hplc_world_call(snapshot, target, action, guarded, check_occupancy=False)
        guarded = _mc.guard_mya4_world_call(snapshot, target, action, guarded, check_occupancy=False)
        guarded = _dc.guard_dsc2500_world_call(snapshot, target, action, guarded, check_occupancy=False)
        args = {"device": target, "action": action, "values": guarded}
    elif cmd == "log":
        opts = _flag_values(rest)
        if extra := (set(opts) - {"last"}):
            _invalid(next(iter(extra)), "Unknown parameter", UNIFIED_COMMANDS["log"])
        if "last" in opts:
            try:
                last_val = int(opts["last"])
            except (TypeError, ValueError):
                _invalid("last", "Expected a whole number", "give a nonnegative integer")
            if last_val < 0:
                _invalid("last", "Log length must be nonnegative", "give zero or a positive integer")
            args["last"] = last_val
    elif cmd == "note":
        _require_pos_count(rest, 1, 1, UNIFIED_COMMANDS["note"])
        if not rest[0].strip():
            _invalid("text", "Note text is empty", "give a nonempty observation")
        args["text"] = rest[0]
    elif cmd == "submit":
        opts = _flag_values(rest)
        if set(opts) - {"answer"} or "answer" not in opts:
            _invalid("answer", "Missing or invalid answer parameter", "give --answer with a JSON object")
        args["answer"] = _json_object(opts["answer"], "answer")
    elif cmd == "batch":
        opts = _flag_values(rest, switches=("dry-run",), literal=("text",))
        if set(opts) - {"text", "dry_run"} or "text" not in opts:
            _invalid("text", "Missing or invalid batch parameters", "give --text with the whole batch file")
        args = opts
    elif cmd == "help":
        _require_pos_count(rest, 0, 1, UNIFIED_COMMANDS["help"])
        if rest:
            if rest[0] not in _help_commands(snapshot):
                _invalid("command", "Unknown help command", "use help to list commands")
            args["topic"] = rest[0]
    return UnifiedRequest(cmd, canonical_json({"command": cmd, "arguments": args}))

def normalize_unified(session: Any, tokens: list[str]) -> UnifiedRequest:
    with session.lock:
        return _normalize_from_snapshot(unified_public_snapshot(session), _parse_envelope(tokens))

def _parse_batch_frames(snapshot: Mapping[str, Any], text: str) -> list[tuple[_UnifiedEnvelope, UnifiedRequest]]:
    frames: list[tuple[_UnifiedEnvelope, UnifiedRequest]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            _invalid("text", f"Invalid quoting on batch line {line_no}", "fix the quoting on that line")
        if tokens and tokens[0] == "lab":
            tokens = tokens[1:]
        env = _parse_envelope(tokens)
        if env.dry_run:
            _invalid("dry_run", "Nested --dry-run is not permitted inside a batch", "place --dry-run on the outer batch")
        if env.command in ("batch", "submit"):
            _invalid("text", f"{env.command} is not allowed inside a batch (line {line_no})", "run batch/submit separately")
        frames.append((env, _normalize_from_snapshot(snapshot, env)))
    if not frames:
        _invalid("text", "Batch contains no commands", "provide at least one command line")
    return frames

_resolve_slot_port = _wp.resolve_slot_port

def _query_from_snapshot(snapshot: Mapping[str, Any], cmd: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
    if cmd == "task":
        return {"id": snapshot["task_id"], "version": snapshot["task_version"], "brief": snapshot["brief"],
                **transport.fields(snapshot),
                "world_backend": UNIFIED_WORLD_BACKEND, "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION,
                "layout_id": snapshot["layout_id"], "families": list(snapshot["families"]),
                **({"material_version": 2} if snapshot.get("material_version") == 2 else {}),
                "budget_remaining": deepcopy(snapshot["budget_remaining"]), "pricing": deepcopy(snapshot["pricing"]), "answer_type": "object"}
    if cmd == "time":
        return {"time_s": snapshot["time_s"], "time_us": snapshot["time_us"]}
    if cmd in ("result", "cancel"):
        raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "no async jobs are active")
    if cmd == "status":
        return _gm.gridion_status_query(snapshot, args)
    if cmd == "list":
        return _um.list_result(snapshot, args)
    if cmd == "describe":
        target = args["device"]
        if args.get("available"):
            schema = _describe_target_schema(snapshot, target)
            is_kbf_eq = schema["asset"] == KBF_ASSET_ID and _kp.kbf_equilibrate_enabled(snapshot)
            can_rec = (schema["asset"] == READER_ASSET_ID and _rb.reader_blank_enabled(snapshot)) or (schema["asset"] == KBF_ASSET_ID and _kp.kbf_any_enabled(snapshot))
            ops = ["read", *(["set"] if is_kbf_eq else []), *(["recover"] if can_rec else [])]
            return {"device": target, "asset": schema["asset"], "call_actions": sorted(schema["actions"]), "operations": ops, "set_fields": sorted(schema["settings"])}
        if args.get("instance"):
            schema = _describe_target_schema(snapshot, target)
            return {"device": target, "asset": schema["asset"], "schema": schema, "state": _query_from_snapshot(snapshot, "read", {"device": target})}
        return _describe_target_schema(snapshot, target, args.get("action"))
    if cmd == "read":
        return _um.read_result(snapshot, args)
    if cmd == "help":
        topic = args.get("topic")
        cmds = _help_commands(snapshot)
        return {"usage": cmds[topic]} if topic else {
            "world_backend": UNIFIED_WORLD_BACKEND, "commands": cmds,
            "managed_target": _um.help_target(snapshot),
            "dry_run": "Use batch --dry-run --text ... or --dry-run with a single command for zero-side-effect projection.",
            "request_id": "--request-id ID repeats an earlier request for this caller",
            **_gm.gridion_help_extras(snapshot),
        }
    return None

def _execute_live_call(session: Any, args: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    us, world = session.unified_session, session.unified_session.world
    target, action, values = args["device"], args["action"], args["values"]
    out.update(device=target, action=action)
    if values:
        out["parameters"] = {k: {"value": v} for k, v in values.items()}
    snap = unified_public_snapshot(session)
    if snap.get("material_version") == 2:
        _describe_target_schema(snap, target, action)
        if action == _um.deck_layout.ACTION:
            return _um.deck_layout.configure(session, snap, target, values, project=False)
        if action in _um.metered.ACTIONS:
            return _um.metered.execute(session, snap, target, action, values)
    if target == _WORLD_TARGET:
        if action in _fr.FULL_FAMILY_WORLD_ACTIONS:
            return _fd.execute_live_family_world_call(session, action, values, _resolve_slot_port, snap)
        cid = values["carrier"]
        if cid not in snap["carriers"]:
            _invalid("carrier", f"Unknown carrier {cid!r}", "use a carrier ID from list --kind carriers")
        param = "to" if action == "move_carrier" else "slot"
        pid, target_slot = _resolve_slot_port(snap["slots"], values[param], param)
        _gm.guard_gridion_world_call(snap, target, action, values)
        costs = {"actions": 1, "moves": 1} if action == "move_carrier" else {"actions": 1}
        session.require_budget(costs)
        session.charge(costs)
        try:
            if action == "move_carrier":
                c_before = snap["carriers"][cid]
                if target_slot[0] not in us.adapters and c_before["format"] not in snap["slots"][pid]["accepts"]:
                    raise _exec_error("WrongFormat", f"Slot {pid!r} does not accept carrier {cid!r} format {c_before['format']!r}", "choose a format-compatible slot")
                receipt = world.move_carrier(cid, target_slot)
                c_after = unified_public_snapshot(session)["carriers"][cid]
                return {"carrier": cid, "format": c_after["format"], "from_slot": [receipt.source_slot[0], receipt.source_slot[1]],
                        "from_port": us.slot_to_port.get(receipt.source_slot), "to_slot": [receipt.target_slot[0], receipt.target_slot[1]],
                        "to_port": pid, "confirmed": c_after["confirmed"], "requires_manual_position_confirmation": c_after["requires_manual_position_confirmation"]}
            world.confirm_carrier_slot(cid, target_slot)
            c_after = unified_public_snapshot(session)["carriers"][cid]
            return {"carrier": cid, "format": c_after["format"], "slot": c_after["slot"], "port_id": pid, "confirmed": c_after["confirmed"], "state": c_after["state"]}
        except (SlotError, DeviceFault) as exc:
            raise _exec_error(exc.error_id, exc.message, exc.fix) from None

    adapter = us.adapters[target]
    if _fr.is_full_family_adapter(adapter):
        return _fd.execute_live_full_family_device_call(session, target, action, values, adapter, out)
    if isinstance(adapter, WorldAbsorbanceReaderAdapter):
        if action == "read_absorbance":
            return _rb.execute_live_read_absorbance(session, target, values, out)
        session.require_budget({"actions": 1})
        session.charge({"actions": 1})
        try:
            st = adapter.open_tray() if action == "open_tray" else adapter.close_tray()
        except (SlotError, DeviceFault) as exc:
            raise _exec_error(exc.error_id, exc.message, exc.fix) from None
        return {"device": target, "action": action, "tray_open": bool(st["tray_open"]), "state": st["state"]}
    if isinstance(adapter, _sc.WorldPlateShakerAdapter):
        _sc.refuse_shaker_device_call(target, action)
    elif isinstance(adapter, _gm.WorldGridIONEmptyAdapter):
        _gm.refuse_gridion_device_call(target, action)
    elif isinstance(adapter, _hc.WorldHPLC1260Adapter):
        _hc.refuse_hplc_device_call(target, action)
    elif isinstance(adapter, _mc.WorldMya4Adapter):
        _mc.refuse_mya4_device_call(target, action)
    elif isinstance(adapter, _dc.WorldDSC2500Adapter):
        return _dc.execute_live_dsc2500_call(session, target, action, adapter)

    if action == "run_program":
        return _kp.execute_live_kbf_run_program(session, target, values, out)
    if action == "equilibrate":
        return _kp.execute_live_kbf_equilibrate(session, target, values, out)

    if action in ("open_door", "close_door"):
        session.require_time_target(world.time_us + to_microseconds(KBF_DOOR_ACTUATION_S))
        session.require_budget({"actions": 1})
        session.charge({"actions": 1})
        try:
            res = adapter.open_door() if action == "open_door" else adapter.close_door()
        except (SlotError, DeviceFault) as exc:
            raise _exec_error(exc.error_id, exc.message, exc.fix) from None
        session.sync_unified_time_us(world.time_us)
        return _kbf_door_result(target, action, world.time_s, res)

    session.require_budget({"actions": 1})
    session.charge({"actions": 1})
    try:
        res = adapter.set_door_fractions(outer_open_fraction=values["outer"], glass_open_fraction=values["glass"])
    except (SlotError, DeviceFault) as exc:
        raise _exec_error(exc.error_id, exc.message, exc.fix) from None
    return _kbf_door_result(target, action, world.time_s, res)

def _finish_live_request(session: Any, req: UnifiedRequest, interface: str, out: dict[str, Any], *, request_seq: int, batch_receive_seq: int | None = None) -> tuple[dict[str, Any], Any]:
    from .visibility import public_log

    cmd, args, jobs_on = req.command, req.arguments, _kp.any_unified_jobs_enabled(session)
    if cmd == "call":
        return _execute_live_call(session, args, out), None
    if cmd == "set":
        return _kp.execute_live_kbf_set(session, args, out), None
    if cmd in ("status", "wait", "cancel", "result", "recover") and (jobs_on or cmd in ("wait", "recover")):
        if (fres := _fd.dispatch_family_job_cmd(session, cmd, args)) is not None:
            return fres, None
    if cmd == "status" and jobs_on:
        return _gm.execute_live_gridion_or_job_status(session, unified_public_snapshot(session), args, out, _rb.execute_live_status), None
    if cmd == "wait":
        return _rb.execute_live_wait(session, args, out), None
    if cmd == "cancel" and jobs_on:
        return _rb.execute_live_cancel(session, args, out, batch_receive_seq=batch_receive_seq), None
    if cmd == "result" and jobs_on:
        return _rb.execute_live_result(session, args, out, batch_receive_seq=batch_receive_seq)
    if cmd == "recover":
        return _rb.execute_live_recover(session, args, out), None
    if cmd == "log":
        return {"entries": public_log(session.log.public_entries(last=args.get("last"), exclude_seq=request_seq), session.limits)}, None
    if cmd == "note":
        entry = session.log.append("note", time_s=session.time_s, interface=interface, note_id=f"note-{request_seq}", text=args["text"], kind="observation")
        return {k: entry[k] for k in ("note_id", "kind", "seq", "event_id")}, None
    if cmd == "submit":
        answer, outstanding = args["answer"], _rb.outstanding_running_jobs(session)
        entry = session.log.append("submit", time_s=session.time_s, interface=interface, sealed_at=utc_timestamp(),
                                   outstanding_jobs=outstanding, answer=answer, answer_sha256=_digest(canonical_json(answer)))
        session.answer, session.sealed = answer, True
        return {"sealed": True, "outstanding_jobs": outstanding, "seq": entry["seq"], "event_id": entry["event_id"]}, None
    res = _query_from_snapshot(unified_public_snapshot(session), cmd, args)
    assert res is not None
    return res, None

def _log_request(
    session: Any, env: _UnifiedEnvelope, req: UnifiedRequest | None, request_id: str, interface: str, caller: str,
    *, batch_receive_seq: int | None = None, replay: _UnifiedCachedRequest | None = None, received_seq: int | None = None,
) -> dict[str, Any]:
    if replay is not None:
        prior = replay.request
        data = {k: prior[k] for k in ("command", "arguments", "batch_text", "batch_sha256") if k in prior}
        data["replay_of_seq"], time_s = prior["seq"], prior["time_s"]
    else:
        data, time_s = {"command": env.command}, session.time_s
        if req is not None:
            data.update({"command": req.command, "arguments": req.arguments})
            if req.command == "batch":
                data["arguments"].pop("text", None)
        else:
            data["arguments"] = {"raw_tokens": [t.encode("utf-8", "backslashreplace").decode("utf-8") for t in env.tokens]}
        if env.command == "batch" and env.batch_text is not None:
            try:
                data.update(batch_text=env.batch_text, batch_sha256=_digest(env.batch_text))
            except UnicodeEncodeError:
                pass
    data["arguments"] = dict(data.get("arguments", {}))
    data["arguments"]["_cli_request"] = {
        "argv": [_replay_token(t) for t in env.argv] if env.argv is not None else None,
        "caller": caller, "explicit": env.request_id is not None, "batch_child": batch_receive_seq is not None,
    }
    return session.log.append("request", time_s=time_s, interface=interface, request_id=request_id,
                              batch_receive_seq=batch_receive_seq, received_seq=received_seq, **data)

def _receipt_log_fields(payload: dict[str, Any], code: int, error: Exception | None, stack: str | None,
                        session: Any, cmd: str, *, in_batch: bool, replay: bool = False) -> dict[str, Any]:
    fields: dict[str, Any] = {k: payload[k] for k in _LOG_RECEIPT_FIELDS if k in payload}
    if "action" in payload:
        fields["device_action"] = payload["action"]
    if "result" in payload:
        fields["result"] = payload["result"]
    if "budget_delta" in payload or in_batch:
        delta = {} if (replay or in_batch or cmd == "batch") else payload["budget_delta"]
        fields.update(budget_delta=log_budget(delta), budget_remaining=log_budget(session.remaining()))
    if error is not None:
        fields["error_class"] = payload["error"]["class"]
        for k in ("error_id", "parameter", "fix"):
            if payload["error"][k] is not None:
                fields[k] = payload["error"][k]
        if not replay and code == EXIT_INTERNAL_ERROR and stack is not None:
            fields["error_stack"] = stack
        if not replay and isinstance(error, SessionSealed):
            fields["rejected_after_seal"] = True
    return fields

def _dispatch_unified(
    session: Any, env: _UnifiedEnvelope, req: UnifiedRequest | None, interface: str, caller: str, request_id: str,
    *, frames: list[tuple[_UnifiedEnvelope, UnifiedRequest]] | None = None, batch_receive_seq: int | None = None,
    received_seq: int | None = None, error: Exception | None = None, stack: str | None = None,
    publish: Callable[[Receipt], bool | None] | None = None,
) -> tuple[Receipt, Exception | None]:
    cmd = req.command if req is not None else env.command
    jobs_on, eq_on = _kp.any_unified_jobs_enabled(session), _kp.kbf_equilibrate_enabled(session)
    batch_charged = _BATCH_CHARGED_SET_JOBS if eq_on else (_BATCH_CHARGED_JOBS if jobs_on else _BATCH_CHARGED)
    mutations = _MUTATIONS_SET_JOBS if eq_on else (_MUTATIONS_JOBS if jobs_on else _MUTATIONS)
    cache_key = (caller, env.request_id) if env.request_id is not None else None
    identity = req.canonical if req is not None else canonical_json(env.tokens)
    original = session.request_cache.get(cache_key) if cache_key is not None else None
    if original is not None and not isinstance(error, SessionSealed):
        if identity == original.identity and original.reply is not None and env.error is None:
            rec = _log_request(session, env, req, request_id, interface, caller,
                               batch_receive_seq=batch_receive_seq, replay=original, received_seq=received_seq)
            with session.log.publication():
                reply = original.reply
                if original.pending_release is not None:
                    reply, delivered = _rb.publish_unified_reply(session, reply.to_dict(), reply.exit_code, interface, original.pending_release, publish=publish)
                    if delivered:
                        original.reply, original.pending_release = reply, None
                else:
                    delivered = True if publish is None else publish(reply)
                payload = reply.to_dict()
                fields = _receipt_log_fields(payload, reply.exit_code, original.error, None, session, cmd, in_batch=False, replay=True)
                session.log.append("receipt", time_s=session.time_s, interface=interface, request_seq=rec["seq"],
                                   request_id=request_id, ok=payload["ok"], exit_code=reply.exit_code,
                                   replay_of_seq=original.receipt["seq"],
                                   hidden_state=unified_evaluator_state(session) | _reply_evidence(payload, delivered), **fields)
            return reply, original.error
        error = ValidationError("request_id", "Request ID already belongs to another request", "use the original content or a new ID")

    record = _log_request(session, env, req, request_id, interface, caller, batch_receive_seq=batch_receive_seq, received_seq=received_seq)
    cached = _UnifiedCachedRequest(identity, record) if (cache_key is not None and original is None and not isinstance(error, SessionSealed) and env.error is None) else None
    if cached is not None:
        session.request_cache[cache_key] = cached

    out: dict[str, Any] = {"request_id": request_id}
    if session.unified_session.layout_id in FULL_LAYOUT_IDS:
        out["layout_id"] = session.unified_session.layout_id
    before_spent, time_before = dict(session.spent), session.exact_time()
    public_before = unified_public_snapshot(session) if (cmd in mutations or cmd == "batch") else None
    batch_items: list[dict[str, Any]] | None = None
    release_job: Any = None
    try:
        if error is None and req is not None:
            if req.command == "call":
                _hc.guard_hplc_call_request(public_before, req)
                _mc.guard_mya4_call_request(public_before, req)
                _dc.guard_dsc2500_call_request(public_before, req)
            if batch_receive_seq is None and cmd in batch_charged:
                session.admit_batch()
            if cmd == "batch":
                batch_items, first_err, stop_state = [], None, None
                for idx, (c_env, c_req) in enumerate(frames or (), 1):
                    c_rid = c_env.request_id or f"req-child-{record['seq']}-{idx}"
                    item: dict[str, Any] = {"index": idx, "command": c_req.command, "request_id": c_rid}
                    if first_err is not None:
                        item.update(status="not_run", state_after=stop_state)
                    else:
                        c_reply, c_err = _dispatch_unified(session, c_env, c_req, interface, caller, c_rid, batch_receive_seq=record["receive_seq"])
                        item.update(status="ok" if c_reply.ok else "failed", receipt=c_reply.to_dict())
                        if not c_reply.ok:
                            first_err, stop_state = c_err, _um.state_after(unified_public_snapshot(session))
                            item["state_after"] = stop_state
                    batch_items.append(item)
                out["result"], error = {"receive_seq": record["receive_seq"], "items": batch_items, "releases": []}, first_err
            elif cmd == "transfer":
                out["result"] = transfer.run(session, public_before, req.arguments, live_out=out)
            else:
                out["result"], release_job = _finish_live_request(session, req, interface, out, request_seq=record["seq"], batch_receive_seq=batch_receive_seq)
                if release_job is not None:
                    out.pop("result", None)
    except Exception as exc:
        error, stack = exc, format_exc()

    session.sync_unified_time_us()
    if session.exact_time() != time_before:
        session.spent["time_s"] = session.time_s
    out.update(ok=error is None, time_s=session.time_s)
    if cmd in batch_charged:
        out["budget_delta"] = _budget_delta_dict(before_spent, session.spent, time_before, session.exact_time())
        out["budget_remaining"] = session.remaining()

    code = EXIT_OK
    if error is not None:
        code, out["error"] = error_payload(error)
        after_pub = unified_public_snapshot(session)
        effects: dict[str, Any] = out.get("side_effects", {})
        if public_before is not None and not isinstance(error, SessionSealed):
            if session.exact_time() != time_before:
                effects["time_s"] = after_pub["time_s"]
            if after_pub["locations"] != public_before["locations"]:
                effects["locations"] = after_pub["locations"]
        out["state_after"] = {"sealed": True} if isinstance(error, SessionSealed) else _um.state_after(after_pub)
        out["side_effects"] = effects
        if cmd != "batch":
            out.pop("result", None)
        release_job = None

    with session.log.publication():
        reply, delivered = _rb.publish_unified_reply(session, out, code, interface, release_job, publish=publish)
        if batch_items is not None:
            log_items = [
                {**{k: item[k] for k in ("index", "command", "request_id", "status")},
                 **({"error_class": item["receipt"]["error"]["class"],
                     **({"error_id": item["receipt"]["error"]["error_id"]} if item["receipt"]["error"]["error_id"] is not None else {})}
                    if item["status"] == "failed" else {})}
                for item in batch_items
            ]
            session.log.append("batch", time_s=session.time_s, interface=interface, receive_seq=record["receive_seq"], batch_text=record["batch_text"], batch_sha256=record["batch_sha256"], items=log_items, budget_delta=log_budget(out["budget_delta"]), budget_remaining=log_budget(session.remaining()))
        payload = reply.to_dict()
        fields = _receipt_log_fields(payload, code, error, stack, session, cmd, in_batch=batch_receive_seq is not None)
        receipt_rec = session.log.append("receipt", time_s=session.time_s, interface=interface, request_seq=record["seq"], request_id=record["request_id"], ok=payload["ok"], exit_code=code, hidden_state=unified_evaluator_state(session) | _reply_evidence(payload, delivered), **fields)
        if cmd == "submit" and payload["ok"]:
            close_unified_session(session, reason="submitted", interface=interface)
        if cached is not None:
            cached.reply, cached.receipt = reply, receipt_rec
            if not delivered and release_job is not None:
                cached.pending_release = release_job
            if error is not None:
                cached.error = error.with_traceback(None)
        return reply, error

class _UnifiedDryProjection:
    """Pure public-state projection for unified dry-run (zero hidden access, zero live side effects)."""

    def __init__(self, snapshot: Mapping[str, Any], *, time_limit: float | None) -> None:
        self.state = deepcopy(dict(snapshot))
        self.budget = self.state["budget_remaining"]
        self.time_us = int(self.state["time_us"])
        self.time_limit_us = None if time_limit is None else limit_microseconds(time_limit)
        self.spent: dict[str, Any] = {k: 0 for k in COUNTERS} | {"time_s": 0.0}

    def require_budget(self, costs: Mapping[str, int]) -> None:
        for k, amt in costs.items():
            if k in self.budget and amt > self.budget[k]:
                raise DefinedExecutionError("BudgetExhausted", f"{k} budget exhausted", f"stay within the remaining {k} budget")

    def charge(self, costs: Mapping[str, int]) -> None:
        self.require_budget(costs)
        for k, amt in costs.items():
            if k in self.budget:
                self.budget[k] -= amt
            self.spent[k] = self.spent.get(k, 0) + amt

    def require_time_target(self, target: int) -> None:
        if target > MAX_TIME_US or (self.time_limit_us is not None and target > self.time_limit_us):
            raise DefinedExecutionError("BudgetExhausted", "time_s budget exhausted", "stay within the remaining time_s budget")

    def advance_us(self, delta_us: int) -> list[dict[str, Any]]:
        target = self.time_us + delta_us
        self.require_time_target(target)
        self.time_us, t_s = target, to_seconds(target)
        self.state["time_us"], self.state["time_s"] = target, t_s
        for dev in self.state["devices"].values():
            _gm.sync_dry_device_time(dev, t_s)
        if "time_s" in self.budget and self.time_limit_us is not None:
            self.budget["time_s"] = remaining_seconds(to_seconds(self.time_limit_us), target)
        return _rb.settle_dry_due_jobs(self)

    def _sync_slot(self, pid: str) -> None:
        _wp.sync_slot_availability(self.state["slots"][pid])

    def _apply_call(self, args: Mapping[str, Any]) -> dict[str, Any]:
        target, action, values = args["device"], args["action"], args["values"]
        if self.state.get("material_version") == 2:
            _describe_target_schema(self.state, target, action)
            if action == _um.deck_layout.ACTION:
                return _um.deck_layout.configure(self, self.state, target, values, project=True)
            if action in _um.metered.ACTIONS:
                return _um.metered.project(self, target, action, values)
            if action == "start_operation" and _um.generic_station(asset := self.state["devices"][target]["asset"]):
                _um.require_seated(self.state, target, _um.station.operation_kwargs(asset, values))
        if target == _WORLD_TARGET:
            if action in _fr.FULL_FAMILY_WORLD_ACTIONS:
                return _fd.dry_apply_family_world_call(self, action, values, _resolve_slot_port)
            cid = values["carrier"]
            if cid not in self.state["carriers"]:
                _invalid("carrier", f"Unknown carrier {cid!r}", "use a carrier ID from list --kind carriers")
            param = "to" if action == "move_carrier" else "slot"
            pid, target_slot = _resolve_slot_port(self.state["slots"], values[param], param)
            _gm.guard_gridion_world_call(self.state, target, action, values)
            _hc.guard_hplc_world_call(self.state, target, action, values, check_occupancy=True)
            _mc.guard_mya4_world_call(self.state, target, action, values, check_occupancy=True)
            _dc.guard_dsc2500_world_call(self.state, target, action, values, check_occupancy=True)
            self.charge({"actions": 1, "moves": 1} if action == "move_carrier" else {"actions": 1})
            if action == "confirm_carrier_slot":
                return _wp.dry_apply_confirm_carrier_slot(self, cid, pid, target_slot, exec_error=_exec_error)
            return _wp.dry_apply_move_carrier(
                self, cid, pid, target_slot, exec_error=_exec_error, check_device_idle=_rb.dry_check_reader_idle,
            )

        dev = self.state["devices"][target]
        ps = dev["public_state"]
        if _fr.full_families_enabled(self.state) and dev["asset"] not in (READER_ASSET_ID, KBF_ASSET_ID):
            return _fd.dry_apply_full_family_device_call(self, target, action, values)
        if dev["asset"] == READER_ASSET_ID:
            if action == "read_absorbance":
                return _rb.dry_apply_read_absorbance(self, target, values)
            self.charge({"actions": 1})
            _rb.dry_check_reader_idle(self, target, action)
            is_open = (action == "open_tray")
            ps["tray_open"] = is_open
            for sv in self.state["slots"].values():
                if sv["owner"] == target:
                    sv["access_open"] = is_open
            return {"device": target, "action": action, "tray_open": is_open, "state": dev["state"]}
        if dev["asset"] == _sc.SHAKER_ASSET_ID:
            _sc.refuse_shaker_device_call(target, action)
        if dev["asset"] == _gm.GRIDION_ASSET_ID:
            _gm.refuse_gridion_device_call(target, action)
        if dev["asset"] == _hc.HPLC1260_ASSET_ID:
            _hc.refuse_hplc_device_call(target, action)
        if dev["asset"] == _mc.MYA4_ASSET_ID:
            _mc.refuse_mya4_device_call(target, action)
        if dev["asset"] == _dc.DSC2500_ASSET_ID:
            return _dc.dry_apply_dsc2500_call(self, target, action)

        if action == "run_program":
            return _kp.dry_apply_kbf_run_program(self, target, values)
        if action == "equilibrate":
            return _kp.dry_apply_kbf_equilibrate(self, target, values)
        if not dev["official_ops"]:
            raise DefinedExecutionError("CommandRejected", f"{target} does not expose door control when official_ops=False", "enable official_ops on KBF")
        if action in ("open_door", "close_door"):
            delta_us = to_microseconds(KBF_DOOR_ACTUATION_S)
            if self.time_us + delta_us > MAX_TIME_US or (self.time_limit_us is not None and self.time_us + delta_us > self.time_limit_us):
                raise DefinedExecutionError("BudgetExhausted", "time_s budget exhausted", "stay within the remaining time_s budget")
            self.charge({"actions": 1})
            self.advance_us(delta_us)
            outer = glass = 1.0 if action == "open_door" else 0.0
        else:
            self.charge({"actions": 1})
            outer, glass = float(values["outer"]), float(values["glass"])
        fully_open, fully_closed = (outer == 1.0 and glass == 1.0), (outer == 0.0 and glass == 0.0)
        ps.update(outer_door_open_fraction=outer, glass_door_open_fraction=glass, door_open=fully_open, doors_fully_open=fully_open, doors_fully_closed=fully_closed)
        for sv in self.state["slots"].values():
            if sv["owner"] == target:
                sv["access_open"] = fully_open
        return _kbf_door_result(target, action, self.state["time_s"], ps)

    def step(self, req: UnifiedRequest, *, in_batch: bool) -> dict[str, Any]:
        cmd, args, jobs_on = req.command, req.arguments, _kp.any_unified_jobs_enabled(self.state)
        if cmd == "transfer":
            return transfer.run(self, self.state, args)
        if cmd == "call":
            return self._apply_call(args)
        if cmd == "set":
            return _kp.dry_apply_kbf_set(self, args)
        if cmd == "status" and jobs_on:
            return _gm.dry_gridion_or_job_status(self, args, _rb.dry_apply_status)
        if cmd == "wait":
            return _rb.dry_apply_wait(self, args)
        if cmd == "cancel" and jobs_on:
            return _rb.dry_apply_cancel(self, args)
        if cmd == "result" and jobs_on:
            return _rb.dry_apply_result(self, args, in_batch=in_batch)
        if cmd == "recover":
            return _rb.dry_apply_recover(self, args)
        if cmd == "log":
            return {"entries": []}
        if cmd == "note":
            return {"note_id": "dry-note", "kind": "observation"}
        res = _query_from_snapshot(self.state, cmd, args)
        assert res is not None
        return res

def simulate_unified_projection(
    snapshot: Mapping[str, Any], commands: list[tuple[int, UnifiedRequest, str | None]],
    *, time_limit: float | None, charge_batch: bool = False, in_batch: bool = False, cached=None, outer_id=None,
) -> tuple[dict[str, Any], Exception | None]:
    """Pure public-state simulation for unified dry-run batches or single commands."""
    proj = _UnifiedDryProjection(snapshot, time_limit=time_limit)
    start_us = proj.time_us
    if charge_batch and "batches" in proj.budget:
        try:
            proj.charge({"batches": 1})
        except DefinedExecutionError as exc:
            return {"dry_run": True, "world_backend": UNIFIED_WORLD_BACKEND, "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION, "items": [], "state_after": deepcopy(_um.state_after(proj.state)), "budget_delta": {}, "budget_remaining": deepcopy(proj.budget)}, exc
    from .dryrun import project_unified_items
    items, first_err = project_unified_items(proj, commands, in_batch, cached, outer_id)
    return {"dry_run": True, "world_backend": UNIFIED_WORLD_BACKEND, "unified_world_schema_version": UNIFIED_WORLD_SCHEMA_VERSION, "items": items, "state_after": deepcopy(_um.state_after(proj.state)), "budget_delta": _budget_delta_dict({k: 0 for k in COUNTERS}, proj.spent, start_us, proj.time_us), "budget_remaining": deepcopy(proj.budget)}, first_err


def dry_run_unified(session: Any, env: _UnifiedEnvelope, caller: str) -> Receipt:
    """Zero-side-effect dry-run for both ``batch --dry-run`` and single-command ``--dry-run``."""
    from .dryrun import simulate_unified
    from .visibility import public_receipt

    raw = (env.batch_text or " ".join(env.tokens)).encode("utf-8", "backslashreplace")
    output: dict[str, Any] = {"request_id": env.request_id or f"dry-{sha256(raw).hexdigest()[:12]}", "time_s": session.time_s}
    snap, error = None, None
    try:
        snap = unified_public_snapshot(session)
        if snap["sealed"]:
            raise SessionSealed()
        req = _normalize_from_snapshot(snap, env)
        if req.command == "batch":
            text = req.arguments["text"]
            if env.request_id is not None:
                key = (caller, env.request_id)
                prev = session.dry_request_ids.get(key)
                if prev is not None and prev != text:
                    _invalid("request_id", "Request ID already belongs to another request", "use a new request ID")
                session.dry_request_ids[key] = text
            frames = _parse_batch_frames(snap, text)
            cmds = [(i, r, e.request_id) for i, (e, r) in enumerate(frames, 1)]
            from .request_parse import _cached_batch_requests
            output["result"], error = simulate_unified(
                snap, cmds, time_limit=session.limits.get("time_s"), charge_batch=True, in_batch=True,
                cached=_cached_batch_requests(session, caller), outer_id=env.request_id,
            )
        else:
            if req.command == "submit":
                raise UnsupportedAction("submit cannot be simulated with --dry-run", "run submit without --dry-run")
            _hc.guard_hplc_call_request(snap, req)
            _mc.guard_mya4_call_request(snap, req)
            _dc.guard_dsc2500_call_request(snap, req)
            eq_on = _kp.kbf_equilibrate_enabled(snap)
            batch_charged = _BATCH_CHARGED_SET_JOBS if eq_on else (_BATCH_CHARGED_JOBS if _kp.any_unified_jobs_enabled(snap) else _BATCH_CHARGED)
            output["result"], error = simulate_unified(snap, [(1, req, env.request_id)], time_limit=session.limits.get("time_s"), charge_batch=(req.command in batch_charged))
    except Exception as exc:
        error = exc
    code = EXIT_OK
    output["ok"] = error is None
    if error is not None:
        code, output["error"] = error_payload(error)
        output["side_effects"] = {}
        output["state_after"] = {"sealed": True} if isinstance(error, SessionSealed) else _um.state_after(snap or unified_public_snapshot(session))
    return Receipt(public_receipt(output), code)


def execute_unified(
    session: Any, tokens: list[str], *, interface: Literal["cli", "mcp"], caller: str = "agent",
    received_seq: int | None = None, publish: Callable[[Receipt], bool | None] | None = None,
) -> Receipt:
    """Shared unified execution entrypoint invoked by ``Core.execute`` for both CLI and MCP."""
    if interface not in ("cli", "mcp"):
        raise ValueError("interface must be cli or mcp")
    if not isinstance(caller, str) or not caller:
        raise ValueError("caller must be a nonempty string")
    caller.encode("utf-8")
    env = _parse_envelope(tokens)
    if not env.dry_run and received_seq is None:
        received_seq = session.log.reserve_request(session.time_s)
    with session.lock:
        if env.dry_run:
            reply = dry_run_unified(session, env, caller)
            if publish is not None:
                publish(reply)
            return reply
        session.open_log(interface)
        session.request_count += 1
        request_id = env.request_id or f"req-auto-{session.request_count}"
        req, frames, error, stack = None, None, None, None
        try:
            if session.sealed:
                raise SessionSealed()
            snap = unified_public_snapshot(session)
            req = _normalize_from_snapshot(snap, env)
            if req.command == "batch":
                frames = _parse_batch_frames(snap, req.arguments["text"])
        except Exception as exc:
            error, stack = exc, format_exc()
        return _dispatch_unified(session, env, req, interface, caller, request_id, frames=frames,
                                 received_seq=received_seq, error=error, stack=stack, publish=publish)[0]
