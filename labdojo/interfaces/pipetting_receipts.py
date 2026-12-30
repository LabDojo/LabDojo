"""Public command previews for the opt-in local pipetting observer.

Project validated workstation fields, never a session log, argv dump or generic
receipt. A formatted command is a display string, not an executable UI action.
"""

import json
import re
import shlex

from labdojo.labworld.deck_layout import ACTION as CONFIGURE_DECK


# Order flags as in the CLI guide, independently of JSON object ordering.
_FLAGS = {
    CONFIGURE_DECK: ("placements", "preset"),
    "transfer_liquid": ("src_carrier", "src_well", "dst_carrier", "dst_well", "volume_ul"),
    "transfer_batch": ("transfers", "liquid_class", "tip_policy"),
    "load_plate": ("carrier", "to"), "unload_plate": ("carrier", "to"),
    "move_carrier": ("carrier", "to"), "open_access": (), "close_access": (),
    "reload_consumables": ("count",),
}
_BUDGET = "actions tips moves reads time_s recovery_attempts"
_TRIP = "carrier transport_mode from to moves duration_s"


def _only(data, fields):
    return {k: data[k] for k in fields.split() if k in data}


def _value(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return v if isinstance(v, str) else json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _station_result(action, result):
    if action == CONFIGURE_DECK:
        fields = "status placements changed"
    elif action == "transfer_batch":
        fields = ("status started_s finished_s duration_s channels mechanism waves transfer_count "
                  "total_commanded_ul liquid_class tip_policy consumable_kind consumables_used")
    elif action == "transfer_liquid":
        fields = "status source target set_volume_ul from_port to_port started_s finished_s duration_s"
    else:
        fields = "status carrier from_port to_port duration_s"
    public = _only(result, "device action ok op time_s time_us instrument " + fields)
    if "batch_receipt" in result:
        batch = result["batch_receipt"]
        public["batch_receipt"] = {
            **_only(batch, "op status time_s time_us instrument liquid_class tip_policy transfer_count total_commanded_ul"),
            "pairs": [_only(p, "index source target set_volume_ul liquid_class tip") for p in batch.get("pairs", ())],
        }
    if action in ("open_access", "close_access", "reload_consumables"):
        public["result"] = _only(result.get("result", {}), "state shield_open consumable_kind consumable_remaining")
    return public


def exchange(command, tokens, receipt, result, op, session_name):
    """Keep the CLI's submitted site spelling, alongside the resolved port in Return.

    Caller flags, request IDs and batch text are not display fields. Batch
    children have individual receipts and no independent outer invocation.
    """
    verb = command if command in {
        "call", "describe", "read", "transfer", "time", "wait", "list", "lab", "status",
        "note", "submit", "task", "batch", "log", "help", "result", "recover", "cancel", "set",
    } else "unknown"
    device, action = op["device"], op["action"]
    args = ["labdojo", verb]
    reply = _only(receipt, "ok time_s layout_id")
    public = {}
    complete = False
    if verb == "call" and device and action in _FLAGS:
        # A mover can deliver a plate to a station without being that station.
        issuer = receipt.get("device") if op["ok"] else None
        args.extend((issuer or device, action))
        reply.update(_only(receipt, "device action"))
        if op["ok"]:
            public = _station_result(action, result)
            params = receipt.get("parameters") or {}
            for key in _FLAGS[action]:
                if key in params:
                    value = params[key]["value"]
                    args.extend(("--" + key.replace("_", "-"), _value(value)))
                    reply.setdefault("parameters", {})[key] = {"value": value}
            complete = not (params.keys() - set(_FLAGS[action]))
        else:
            # A rejected value can be arbitrary client text, even for a known flag.
            complete = not _FLAGS[action] and not receipt.get("parameters") and len(tokens) == 3
    elif verb == "transfer" and op["ok"] and op["carrier"] and "to" in result:
        args.append(op["carrier"])
        if len(tokens) == 4 and tokens[2] == "--to":
            args.extend(("--to", tokens[3]))
            complete = True
        public = _only(result, _TRIP)
        public["steps"] = [_only(s, "device action carrier from to duration_s time_s") for s in result.get("steps", ())]
    elif verb == "read" and device and op["ok"]:
        args.append(device)
        # Read with no fields also returns a deck. Do not invent a deck argument.
        args.extend(key for key in tokens[2:] if key in result)
        public = _only(result, "device asset state shield_open consumable_kind consumable_remaining")
        if "deck" in result:
            public["deck"] = _only(result["deck"], "state slots layout entries routes "
                                   "shield_open consumable_kind consumable_remaining")
        complete = len(args) == len(tokens) + 1
    elif verb == "describe" and device and op["ok"]:
        args.append(device)
        if result.get("action") in _FLAGS:
            args.append(result["action"])
        elif len(tokens) == 3 and tokens[2] in ("--available", "--instance"):
            args.append(tokens[2])
        public = _only(result, "device asset action call_actions operations")
        complete = len(args) == len(tokens) + 1
    elif verb in ("list", "lab"):
        if "summary" in result:
            public["summary"] = _only(result["summary"], "devices plates ports routes carriers")
        if verb == "list" and op["ok"] and all(
                t in ("--kind", "--inventory", "devices", "plates", "carriers", "ports", "slots") for t in tokens[1:]):
            args.extend(tokens[1:])
        complete = len(args) == len(tokens) + 1
    elif verb in ("time", "wait") and op["ok"]:
        public = _only(result, "time_s time_us waited_s duration_s")
        if verb == "wait" and len(tokens) == 2 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:ms|s|m|h)?", tokens[1]):
            args.append(tokens[1])
        complete = len(args) == len(tokens) + 1
    if public:
        reply["result"] = public
    if not op["ok"]:
        error = receipt.get("error") or {}
        fields = _only(error, "class error_id")
        if error.get("parameter") in _FLAGS.get(action, ()):
            fields["parameter"] = error["parameter"]
        reply["error"] = fields
    for key in ("budget_delta", "budget_remaining"):
        if receipt.get(key):
            reply[key] = _only(receipt[key], _BUDGET)
    # Bind copies to the observed local lab after checking the submitted arguments.
    # An explicit session also prevents a paste from targeting a host-assigned lab.
    args[1:1] = ["--session", session_name]
    return {"cli": shlex.join(args), "reply": reply, "partial": not complete}
