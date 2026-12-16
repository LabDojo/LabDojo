"""CLI 请求解析、参数规范化与批处理信封子系统（从 labdojo.cli.core 拆出）。

本模块承载 Request、_Envelope、_RequestRecord、命令语法表及全部请求解析、参数校验、
规范化与批处理预检辅助函数。为保证零循环导入并兼容既有测试对 labdojo.cli.core.<symbol>
的 monkeypatch，所有跨模块与内部引用均经薄门面 _core_attr / _resolve 动态解析，且不修改本模块全局。
"""

from dataclasses import dataclass
from hashlib import sha256
import json
import re
import shlex
import sys

from labdojo.simulator import device_commands as _device_commands
from labdojo.simulator.device_commands import ValidationError, check_value

from . import devices, receipt as _receipt, units as _units, visibility
from .errors import UnsupportedAction
from .receipt import Receipt, canonical_json
from .session import Job
from .units import parse_quantity


def _core_attr(name):
    mod = sys.modules.get("labdojo.cli.core")
    if mod is None:
        from . import core as mod
    return getattr(mod, name)


def _resolve(name):
    local = globals()[name]
    mod = sys.modules.get("labdojo.cli.core")
    if mod is not None and hasattr(mod, name):
        from_core = getattr(mod, name)
        if from_core is not _ORIGINALS.get(name):
            return from_core
    return local


def _resolve_imported(name, source_mod):
    orig = _ORIGINALS.get(name)
    mod = sys.modules.get("labdojo.cli.core")
    if mod is not None and hasattr(mod, name):
        from_core = getattr(mod, name)
        if from_core is not orig:
            return from_core
    if hasattr(source_mod, name):
        from_src = getattr(source_mod, name)
        if from_src is not orig:
            return from_src
    return globals()[name]


_COMMANDS = {
    "task": "task",
    "list": "list [--kind devices|plates|ports] [--inventory]",
    "describe": "describe DEVICE [ACTION]",
    "read": "read DEVICE [FIELD ...]",
    "set": "set DEVICE --FIELD VALUE ...",
    "call": "call DEVICE ACTION [--ARG VALUE ...] [--args JSON]",
    "status": "status [JOB]",
    "result": "result JOB",
    "wait": "wait JOB [--max T] | wait T",
    "cancel": "cancel JOB",
    "recover": "recover DEVICE",
    "time": "time",
    "log": "log [--last N]",
    "note": "note TEXT",
    "submit": "submit --answer JSON",
    "batch": "batch --text TEXT [--dry-run]",
    "help": "help [COMMAND]",
}


_READ_FIELDS = frozenset(("device", "asset", "time_s", "state", "public_state", "settings", "active_job", "jobs",
                          "hardware", "device_id", "plate_id", "tray_open", "plate_seal", "lid_open", "door_open",
                          "hood_open", "tip_mounted", "plate_location", "counterbalance_loaded", "pending_dispense"))


@dataclass(frozen=True)
class Request:
    command: str
    canonical: str

    @property
    def arguments(self):
        """Each consumer gets its own copy of the normalized arguments."""
        return json.loads(self.canonical)["arguments"]


def _invalid(parameter, message, fix):
    raise ValidationError(parameter, message, fix)


def _json(text, parameter):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            key.encode("utf-8")
            if key in result:
                _resolve('_invalid')(key, "Duplicate JSON parameter", "give each parameter once")
            result[key] = value
        return result

    try:
        value = json.loads(text, object_pairs_hook=object_pairs)
        _resolve_imported("canonical_json", _receipt)(value).encode("utf-8")
        return value
    except (ValueError, RecursionError):
        _resolve('_invalid')(parameter, "Invalid JSON value", "give finite, valid UTF-8 JSON")


def _json_object(text, parameter):
    value = _resolve('_json')(text, parameter)
    if not isinstance(value, dict):
        _resolve('_invalid')(parameter, "Expected a JSON object", "give an object with named fields")
    return value


def _flag_values(tokens, *, object_args=False, switches=(), aliases=None, literal=()):
    aliases = aliases or {}
    values = {}
    used_args = False

    def add(name, value):
        name = name.replace("-", "_")
        name = aliases.get(name, name)
        if name in values:
            _resolve('_invalid')(name, "Duplicate parameter", "give each parameter once")
        values[name] = value

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.startswith("--") or not token[2:]:
            _resolve('_invalid')("arguments", "Expected a named parameter", "use --name value")
        name = token[2:]
        if name in switches:
            add(name, True)
            index += 1
            continue
        if index + 1 == len(tokens) or (tokens[index + 1].startswith("--") and name not in literal):
            _resolve('_invalid')(name, "Missing parameter value", f"give a value after --{name}")
        raw = tokens[index + 1]
        if name == "args" and object_args:
            if used_args:
                _resolve('_invalid')(name, "Duplicate parameter", "give --args once")
            used_args = True
            for key, value in _resolve('_json_object')(raw, name).items():
                add(key, value)
        else:
            add(name, raw)
        index += 2
    return values


def _check_names(values, allowed):
    for name in values:
        if name not in allowed:
            _resolve('_invalid')(name, "Unknown parameter", f"use only {', '.join(allowed) or 'the documented arguments'}")


def _count(command, tokens, low, high):
    if not low <= len(tokens) <= high or any(value.startswith("--") for value in tokens):
        _resolve('_invalid')("arguments", "Incorrect positional arguments", _resolve('_COMMANDS')[command])


def _number(name, raw, spec):
    value = _resolve_imported("parse_quantity", _units)(
        raw,
        spec.get("unit") or "1",
        parameter=name,
        minimum=spec.get("minimum"),
        exclusive_minimum=spec.get("exclusive_minimum"),
        maximum=spec.get("maximum"),
        exclusive_maximum=spec.get("exclusive_maximum"),
    )
    if spec["type"] == "integer":
        if not value.is_integer():
            _resolve('_invalid')(name, "Expected a whole number", "give an integer in the declared unit")
        value = int(value)
    exclusive_maximum = spec.get("exclusive_maximum")
    if exclusive_maximum is not None and value >= exclusive_maximum:
        _resolve('_invalid')(name, f"{name}={value!r} is outside the allowed range", f"use a value below {exclusive_maximum}")
    return value


def _parameter(params, name, raw, spec, specifications=None):
    kind = spec["type"]
    value = raw
    if kind == _resolve('devices').NATIVE_KIND:
        # H11：调用层专有的结构。字符串按 JSON 解析，取值由适配器的 validate 或调用层校验。
        return _resolve('_json')(raw, name) if isinstance(raw, str) else raw
    # H5：结构化类型的字符串值按 JSON 解析，和 mix 一样。--args 给出的已经是对象，不再解析。
    if kind in _resolve('devices').STRUCTURED_KINDS and isinstance(raw, str):
        value = _resolve('_json')(raw, name)
    elif kind in ("number", "integer"):
        value = _resolve('_number')(name, raw, spec)
    elif kind == "boolean" and isinstance(raw, str):
        value = {"true": True, "false": False}.get(raw)
    elif kind in ("wells", "numbers") and isinstance(raw, str):
        if raw.lstrip().startswith("["):
            value = _resolve('_json')(raw, name)
        else:
            value = [item.strip() for item in raw.split(",")]
    elif kind == "mix":
        value = _resolve('_json')(raw, name) if isinstance(raw, str) else raw
        if isinstance(value, dict):
            value = dict(value)
            if "volume" in value:
                value["volume"] = _resolve('_number')(f"{name}.volume", value["volume"], {"type": "number", "unit": "µL"})
            if "repetitions" in value:
                value["repetitions"] = _resolve('_number')(f"{name}.repetitions", value["repetitions"], {"type": "integer"})
    if kind == "numbers":
        if not isinstance(value, list) or not value:
            _resolve('_invalid')(name, "Expected a nonempty number list", "give a list of values")
        spec = spec | {"type": "number"}
        return [_resolve_imported("check_value", _device_commands)(
            f"{name}[{index}]", spec, _resolve('_number')(name, item, spec), lambda _: None,
        ) for index, item in enumerate(value)]
    if (kind == "string" and not isinstance(value, str)) or (kind == "boolean" and type(value) is not bool):
        _resolve('_invalid')(name, f"Expected {kind}", "use the declared parameter type")
    return _resolve_imported("check_value", _device_commands)(
        name, spec, value, lambda path: _resolve('devices').reference_value(params, specifications, path),
    )


def _values(params, supplied, specs, specifications=None):
    _resolve('_check_names')(supplied, specs)
    normalized = {}
    for name, spec in specs.items():
        if name in supplied:
            normalized[name] = _resolve('_parameter')(params, name, supplied[name], spec, specifications)
        elif spec.get("required", True):
            _resolve('_invalid')(name, "Missing required parameter", f"add --{name} VALUE")
    return normalized


def _device_identifier(session, name, catalog):
    if catalog is None:
        return _resolve('devices').device_id(session, name)
    if name not in catalog:
        _resolve('_invalid')("device", "Unknown device", "use a device ID from list --kind devices")
    return name


def _argument_specs(session, device, action, catalog):
    if catalog is None:
        return _resolve('devices').argument_specs(session, device, _resolve('devices').action_spec(session, device, action))
    choices = catalog[device]["actions"]
    if action not in choices:
        fix = f"use one of {', '.join(choices)}" if choices else "This device is query-only. Use describe, read or list."
        raise UnsupportedAction("Device action is unsupported", fix)
    return choices[action] | catalog[device].get("check_specs", {}).get("actions", {}).get(action, {})


def _normalize_device(session, command, tokens, catalog):
    positionals = 2 if command == "call" else 1
    _resolve('_count')(command, tokens[:positionals], positionals, positionals)
    device = _resolve('_device_identifier')(session, tokens[0], catalog)
    params = _resolve('devices').device_parameters(session, device) if catalog is None else catalog[device]["bounds"]
    specifications = (_resolve('devices').device_specifications(session, device) if catalog is None
                      else catalog[device].get("specifications"))
    if command == "set":
        specs = (_resolve('devices').settings_spec(session, device) if catalog is None else
                 catalog[device]["settings"] | catalog[device].get("check_specs", {}).get("settings", {}))
        if not specs:
            _resolve('_invalid')("arguments", "This device has no settable parameters", "give parameters to its device action")
        supplied = _resolve('_flag_values')(tokens[1:], object_args=True)
        if not supplied:
            _resolve('_invalid')("arguments", "Set needs at least one setting", f"use describe {device} set")
        return {"device": device, "values": _resolve('_values')(params, supplied, specs, specifications)}
    action = tokens[1]
    # 试点动作的别名和默认值只在它没有被注册表里的同名动作替换时生效。
    pilot = (_resolve('devices').pilot_action(session, device, action) if catalog is None
             else action not in catalog[device]["station_actions"])
    aliases = {"source_vol": "volume"} if action == "transfer" and pilot else {}
    supplied = _resolve('_flag_values')(tokens[2:], object_args=True, aliases=aliases)
    specs = _resolve('_argument_specs')(session, device, action, catalog)
    if action == "move_plate" and pilot:
        known_targets = specs["to"]["enum"]
        # A registered destination can become reachable after an earlier move.
        # An unknown destination is a static parameter error.
        target = supplied.get("to")
        if isinstance(target, str) and target not in known_targets:
            reachable = (_resolve('devices').destinations(session, device) if catalog is None
                         else catalog[device]["destinations"])
            _resolve('_invalid')("to", "Unknown destination port", f"use a reachable port: {', '.join(reachable) or 'none'}")
        specs = specs | {"to": {key: value for key, value in specs["to"].items() if key != "enum"}}
    values = _resolve('_values')(params, supplied, specs, specifications)
    if action == "transfer" and pilot:
        values.setdefault("tip", specs["tip"]["default"])
        _resolve('devices').validate_transfer_flows(values)
    return {"device": device, "action": action, "values": values}


_LABWARE_LIST_USAGE = "list [--kind devices|plates|ports|labware] [--inventory]"


def _declares_labware(session, catalog):
    """H12：本会话是否有设备登记了 labware 钩子。dry-run 规范化时从命令目录读。"""
    if catalog is not None:
        return any(spec.get("labware") for spec in catalog.values())
    return bool(_resolve('visibility').labware_devices(session))


def _usage(command, labware):
    """命令用法。只有登记了载具清单时 list 的用法才多出 labware，其余与 _COMMANDS 相同。"""
    return _resolve('_LABWARE_LIST_USAGE') if command == "list" and labware else _resolve('_COMMANDS')[command]


def _positive_time(raw, name):
    """Seconds on the microsecond grid. Shorter positive times are rejected by the parser."""
    value = _resolve_imported("parse_quantity", _units)(raw, "s", parameter=name, exclusive_minimum=0)
    if value <= 0:
        _resolve('_invalid')(name, "Wait duration must be positive", "give a positive time")
    return value


def _normalize(session, command, tokens, *, catalog=None):
    if command in ("call", "set"):
        return _resolve('_normalize_device')(session, command, tokens, catalog)
    if command == "batch":
        options = _resolve('_flag_values')(tokens, switches=("dry-run",), literal=("text",))
        _resolve('_check_names')(options, ("text", "dry_run"))
        if "text" not in options:
            _resolve('_invalid')("text", "Missing batch text", "give --text with the whole batch file")
        return options
    if command in ("task", "time"):
        _resolve('_count')(command, tokens, 0, 0)
        return {}
    if command == "list":
        options = _resolve('_flag_values')(tokens, switches=("inventory",))
        _resolve('_check_names')(options, ("kind", "inventory"))
        labware = _resolve('_declares_labware')(session, catalog)
        if options.get("kind") not in (None, "devices", "plates", "ports", *(("labware",) if labware else ())):
            _resolve('_invalid')("kind", "Unknown list kind", _resolve('_usage')(command, labware))
        return options
    if command == "describe" and len(tokens) == 2 and tokens[1] in ("--instance", "--available"):
        _resolve('_count')(command, tokens[:1], 1, 1)
        return {"device": _resolve('_device_identifier')(session, tokens[0], catalog), tokens[1][2:]: True}
    if command in ("describe", "read", "recover"):
        high = {"describe": 2, "read": len(tokens), "recover": 1}[command]
        _resolve('_count')(command, tokens, 1, high)
        device = _resolve('_device_identifier')(session, tokens[0], catalog)
        if command == "describe" and len(tokens) == 2:
            if tokens[1] not in _core_attr('_ACTION_OPTIONS'):
                _resolve('_argument_specs')(session, device, tokens[1], catalog)
            return {"device": device, "action": tokens[1]}
        if command == "read" and len(tokens) > 1:
            fields = tokens[1:]
            # 适配器 public_state 钩子给出的字段也可以点名读取。
            extra = _resolve('devices').state_fields(session, device) if catalog is None else catalog[device]["state_fields"]
            for name in fields:
                if name not in _resolve('_READ_FIELDS') and name not in extra:
                    _resolve('_invalid')("field", "Unknown state field", f"use read {device} to list its state fields")
            if len(set(fields)) != len(fields):
                _resolve('_invalid')("field", "Duplicate state field", "request each field once")
            return {"device": device, "fields": sorted(fields)}
        return {"device": device}
    if command in ("status", "result", "cancel"):
        _resolve('_count')(command, tokens, int(command != "status"), 1)
        return {"job": tokens[0]} if tokens else {}
    if command == "wait":
        _resolve('_count')(command, tokens[:1], 1, 1)
        if tokens[0].startswith("job-"):
            options = _resolve('_flag_values')(tokens[1:])
            _resolve('_check_names')(options, ("max",))
            return {"job": tokens[0], **({"max": _resolve('_positive_time')(options["max"], "max")} if "max" in options else {})}
        _resolve('_count')(command, tokens, 1, 1)
        return {"duration": _resolve('_positive_time')(tokens[0], "duration")}
    if command == "log":
        options = _resolve('_flag_values')(tokens)
        _resolve('_check_names')(options, ("last",))
        if "last" in options:
            last = _resolve('_number')("last", options["last"], {"type": "integer"})
            if last < 0:
                _resolve('_invalid')("last", "Log length must be nonnegative", "give zero or a positive integer")
            return {"last": last}
        return {}
    if command == "note":
        _resolve('_count')(command, tokens, 1, 1)
        if not tokens[0].strip():
            _resolve('_invalid')("text", "Note text is empty", "give a nonempty observation")
        return {"text": tokens[0]}
    if command == "submit":
        options = _resolve('_flag_values')(tokens)
        _resolve('_check_names')(options, ("answer",))
        if "answer" not in options:
            _resolve('_invalid')("answer", "Missing answer", "give --answer with a JSON object")
        return {"answer": _resolve('_json_object')(options["answer"], "answer")}
    if command == "help" and tuple(tokens) == ("describe", "--available"):
        return {"topic": "describe", "available": True}
    _resolve('_count')(command, tokens, 0, 1)
    if tokens and tokens[0] not in _resolve('_COMMANDS'):
        _resolve('_invalid')("command", "Unknown help command", "use help to list commands")
    return {"topic": tokens[0]} if tokens else {}


def _parameter_echo(values, specs):
    parameters = {}
    for name, value in values.items():
        spec = specs[name]
        parameters[name] = {"value": value}
        if "unit" in spec:
            parameters[name]["unit"] = spec["unit"]
        elif spec["type"] == "mix":
            parameters[name]["units"] = {"volume": "µL", "repetitions": "cycles"}
    return parameters


@dataclass
class _Envelope:
    tokens: list[str]
    request_id: str | None = None
    dry_run: bool = False
    batch_text: str | None = None
    error: Exception | None = None
    argv: list | None = None

    @property
    def command(self):
        return self.tokens[0] if self.tokens and self.tokens[0] in _resolve('_COMMANDS') else "unknown"


@dataclass
class _RequestRecord:
    identity: str
    request: dict
    reply: Receipt | None = None
    receipt: dict | None = None
    error: Exception | None = None
    pending_releases: tuple[Job, ...] = ()


def _envelope(tokens):
    """Remove global request IDs while retaining literal option values."""
    if not isinstance(tokens, list) or not all(isinstance(token, str) for token in tokens):
        return _resolve('_Envelope')([], error=ValidationError("command", "Expected a command token list", "use help"),
                         argv=tokens if isinstance(tokens, list) else None)
    result = _resolve('_Envelope')([], argv=list(tokens))
    index = 0
    supplied_id = False
    while index < len(tokens):
        token = tokens[index]
        value = tokens[index + 1] if index + 1 < len(tokens) else None
        if token == "--json":
            index += 1
            continue
        if token == "--request-id":
            if supplied_id:
                result.error = ValidationError("request_id", "Duplicate request ID", "give --request-id once")
            supplied_id = True
            if value and not value.startswith("--"):
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:
                    result.error = ValidationError("request_id", "Invalid request ID", "give a UTF-8 ID")
                else:
                    if value.startswith(("req-auto-", "req-child-")) or re.fullmatch(r"dry-[0-9a-f]{12}", value):
                        result.error = ValidationError("request_id", "Request ID uses a reserved prefix",
                                                       "choose an ID outside the server-generated namespaces")
                    else:
                        result.request_id = value
                index += 2
                continue
            result.error = ValidationError("request_id", "Missing request ID", "give --request-id ID")
        elif token == "--dry_run":
            result.error = ValidationError("dry_run", "Unknown parameter", "use the outer --dry-run switch")
        else:
            command = result.command
            result.tokens.append(token)
            if command == "batch" and token == "--dry-run":
                result.dry_run = True
            elif (token.startswith("--") and token != "--inventory" and value is not None
                  and (not value.startswith("--") or (command == "batch" and token == "--text"))):
                if command == "batch" and token == "--text" and result.batch_text is None:
                    result.batch_text = value
                result.tokens.append(value)
                index += 2
                continue
        index += 1
    return result


def _request(session, envelope, *, catalog=None):
    if envelope.error is not None:
        raise envelope.error
    if not envelope.tokens:
        _resolve('_invalid')("command", "Expected a command token list", "use help to list commands")
    try:
        for token in envelope.tokens:
            token.encode("utf-8")
    except UnicodeEncodeError:
        _resolve('_invalid')("arguments", "Command tokens must be valid UTF-8", "use valid UTF-8 text")
    command = envelope.command
    if command == "unknown":
        raise UnsupportedAction("Unknown command", "use help to list commands")
    arguments = _resolve('_normalize')(session, command, envelope.tokens[1:], catalog=catalog)
    return _resolve('Request')(
        command,
        _resolve_imported("canonical_json", _receipt)(_resolve('visibility').public_request(command, arguments)),
    )


def _batch_lines(session, text, *, catalog=None):
    entries = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            _resolve('_invalid')("text", f"Invalid quoting on batch line {line_number}", "fix the quoting on that line")
        if tokens and tokens[0] == "lab":
            tokens = tokens[1:]
        envelope = _resolve('_envelope')(tokens)
        if envelope.command in ("batch", "submit"):
            _resolve('_invalid')("text", f"{envelope.command} is forbidden in a batch on line {line_number}",
                     "remove the forbidden command before running the batch")
        request = _resolve('_request')(session, envelope, catalog=catalog)
        entries.append((envelope, request))
    if not entries:
        _resolve('_invalid')("text", "Batch contains no commands", "give at least one ordinary command")
    return entries


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _batch_commands(frames):
    return [(index, child.command, child.arguments, item.request_id, child.canonical)
            for index, (item, child) in enumerate(frames, 1)]


def _cached_batch_requests(session, caller):
    return {ident: (value.identity, value.error) for (owner, ident), value in session.request_cache.items()
            if owner == caller and value.reply is not None}


def _public_batch_parameters(session, frames, caller, outer_id, out):
    from .dryrun import batch_parameter_failure, parameter_failure_items

    snapshot = session.public_snapshot(include_command_specs=True)
    catalog = snapshot.pop("command_specs")
    commands = _resolve('_batch_commands')(frames)
    failure = batch_parameter_failure(snapshot, commands, catalog=catalog,
                                      cached=_resolve('_cached_batch_requests')(session, caller), outer_id=outer_id,
                                      explicit_access=session.access == "explicit",
                                      station_inputs=_resolve('visibility').station_inputs(session))
    if failure is not None:
        index, error = failure
        out["result"] = {"items": parameter_failure_items(commands, index, error), "releases": []}
        raise error
    return snapshot


def _is_batch_exempt_query(session, request):
    if request is None or request.command != "call":
        return False
    device = request.arguments.get("device")
    if device not in session.workcell.devices or request.arguments.get("action") != "query_slot":
        return False
    station = session.station(device)
    return (
        station is not None
        and station.layout_opt_in
        and station.asset in ("liconic_stx44_dc2sa", "liconic_stx44_dfsa")
        and "query_slot" in station.actions
    )


def _public_parameters(session, request):
    command, arguments = request.command, request.arguments
    if command == "call":
        _resolve('devices').validate_public_call(session, arguments["device"], arguments["action"], arguments["values"])
    if "job" in arguments and command in ("wait", "cancel", "result", "status"):
        session.job(arguments["job"])

_EXPORTED_SYMBOLS = (
    'Request',
    '_COMMANDS',
    '_Envelope',
    '_LABWARE_LIST_USAGE',
    '_READ_FIELDS',
    '_RequestRecord',
    '_argument_specs',
    '_batch_commands',
    '_batch_lines',
    '_cached_batch_requests',
    '_check_names',
    '_count',
    '_declares_labware',
    '_device_identifier',
    '_digest',
    '_envelope',
    '_flag_values',
    '_invalid',
    '_is_batch_exempt_query',
    '_json',
    '_json_object',
    '_normalize',
    '_normalize_device',
    '_number',
    '_parameter',
    '_parameter_echo',
    '_positive_time',
    '_public_batch_parameters',
    '_public_parameters',
    '_request',
    '_usage',
    '_values',
)
_ORIGINALS = {
    name: globals()[name]
    for name in (*_EXPORTED_SYMBOLS, "devices", "visibility", "parse_quantity", "check_value", "canonical_json")
}
