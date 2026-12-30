"""为命令的公开投影生成 JSON 或文本回执。"""

from copy import deepcopy
import json

from labdojo._canonical_json import _normalize_zero, canonical_json


DEFAULT_LIMIT = 10
EXIT_OK = 0
EXIT_VALIDATION_ERROR = 2
EXIT_EXECUTION_ERROR = 3
EXIT_INTERNAL_ERROR = 4
EXIT_COMMUNICATION_ERROR = 5
EXIT_UNSUPPORTED_ACTION = 6


class Receipt:
    """保存命令核心已完成公开投影的回执，供客户端或日志读取。"""

    def __init__(self, payload: dict, exit_code: int):
        self._payload = deepcopy(payload)
        self._exit_code = exit_code
        self._payload["ok"] = self.ok

    @property
    def exit_code(self) -> int:
        return self._exit_code

    @property
    def ok(self) -> bool:
        return self.exit_code == EXIT_OK

    def to_dict(self) -> dict:
        return deepcopy(self._payload)

    def to_json(self) -> str:
        return canonical_json(self._payload)

    def to_text(self) -> str:
        result = self._payload.get("result")
        if (self._payload.get("layout_id") in ("full-v1", "full-v2")
                or (self._payload.get("error") or {}).get("error_id") == "AmbiguousName"
                or (isinstance(result, dict) and "page" in result and "summary" in result)):
            return format_receipt(self._payload)
        lines = ["OK" if self.ok else "ERROR"]
        for name, value in sorted(self._payload.items()):
            if name != "ok":
                lines.append(f"{name}={canonical_json(value)}")
        return "\n".join(lines)


def _number(n):
    return f"{n:g}" if type(n) in (int, float) else "?"


def _table(headers, rows):
    cells = [headers, *[[str(x) if x is not None else "?" for x in row] for row in rows]]
    widths = [max(map(len, col)) for col in zip(*cells)]
    return ["   ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in cells]


def _deck_choices(choices):
    groups = {}
    for slot, sites in choices.items():
        groups.setdefault(tuple(sites), []).append(slot)
    return ["  " + ", ".join(names) + "   " + " ".join(sites) for sites, names in groups.items()]


def _carrier_stations(result, rows):
    selected = result["selected_carrier"]
    lines = [f"Carrier   {selected}"]
    targets = []
    for row in rows:
        for port in row["destinations"]:
            parking = port == row.get("buffer", row["dock"])
            via = row.get("lane", row["dock"]) if parking else row.get("via", row["dock"])
            action = "move_carrier" if parking else row.get("load", "move_carrier")
            ok = "yes" if port in row["available_destinations"] else "no"
            targets.append((row["id"], port, via, row["arm"], action, ok))
    lines += _table(["Device", "Destination", "Via", "Arm", "Last action", "Ready"], targets)
    if result.get("handoff_location") == "dock":
        lines.append("Ready includes the route and budget. Racks stay on the mover at the dock.")
    else:
        lines.append("Ready includes the route and budget. A bay is a front buffer, not a device entry.")
    lines.append(f"Preview: labdojo lab path --carrier {selected} --to PORT")
    return lines


def _page_text(result):
    page = result["page"]
    kind = page["kind"]
    rows = result[kind]
    if kind == "devices":
        headers = ["ID", "Instrument", "Status", "Zone"]
        readings = any("seconds_per_read" in v for v in rows.values())
        if readings:
            headers.extend(["Ready at", "Read time"])
        body = []
        for name, v in rows.items():
            row = [name, v["asset"], v.get("state"), v.get("zone", "-")]
            if readings:
                deadline, seconds = v.get("active_deadline_s"), v.get("seconds_per_read")
                ready = "now" if v["available"] else (f"{deadline:g} s" if deadline is not None else "-")
                row.extend([ready, f"{seconds:g} s" if seconds is not None else "-"])
            body.append(row)
        lines = _table(headers, body)
        if result.get("station_query"):
            lines.insert(0, f'{result["models"]} models   {result["summary"]["devices"]} instances'
                         f'   Workstations: labdojo {result["station_query"]}')
        if result.get("plates"):
            p = result["plates"][0]
            lines.append(f'{p["id"]}   {p["port"]}   ' + ("sealed" if p["sealed"] else "unsealed"))
        elif result["summary"]["plates"]:
            lines.append(f'Plates: {result["summary"]["plates"]}   labdojo list --kind plates')
        if "carriers" in result["summary"]:
            lines.append(f'Carriers: {result["summary"]["carriers"]}   labdojo list --kind carriers')
    elif kind == "stations" and "selected_carrier" in result:
        lines = _carrier_stations(result, rows)
    elif kind == "stations":
        show_dock = "path_query" in result
        docked = result.get("handoff_location") == "dock"
        headers = ["Stop", "Device", *(["Dock"] if show_dock else []), "Arm",
                   "Queue" if docked else "Front buffer", "96-well entry", "Ready"]
        lines = _table(headers, [
            (r["stop"], r["id"], *([r["dock"]] if show_dock else []), r["arm"], r["queue" if docked else "buffer"],
             ", ".join(r["entries"]) or ("dock only" if docked else "front only"),
             "yes" if r["available"] else "no" if r["entries"] else "-") for r in rows])
        if docked:
            lines.append("Travel on lane.*. Wait at queue.*. A mover at dock.* can hand off directly to the station.")
            for row in rows:
                if row.get("load") == "store_plate":
                    lines.append(f'{row["id"]} via {row["via"]} ({row["load"]} / {row["unload"]}).')
        for load, unload in (("load_plate", "unload_plate"), ("load_item", "unload_item"),
                             ("load_special", "unload_special")):
            names = [r["id"] for r in rows if r.get("load") == load]
            if names:
                place = "at dock" if docked else "via front buffer"
                lines.append(f"Simulated handoff {place} ({load} / {unload}): " + ", ".join(names))
        if "carriers" in result["summary"]:
            lines.append("96-well entry and Ready refer to standard plates. For other formats: labdojo lab stations --carrier ID")
        query = result.get("path_query", "lab path --carrier ID --to PORT")
        lines.append("Ready indicates local plate access. Check the full trip with labdojo " + query)
    elif kind == "routes":
        lines = _table(["Device", "From", "To", "Action", "Time", "Ready"],
                       [(r["device"], r["from"], r["to"], r["action"], _number(r["duration_s"]) + " s",
                         "yes" if r["available"] else "no") for r in rows])
    elif kind == "ports":
        lines = _table(["Port", "Owner", "Occupant", "Ready"],
                       [(r["id"], r["owner"], r["occupant"] or "empty", r["available"]) for r in rows])
    elif kind == "carriers" and "carriers" in result["summary"]:
        lines = _table(["ID", "Port", "Format", "State", "Rack location", "Home"],
                       [(r["id"], r["port"], r["format"], "locked" if r.get("packed") is False else r["state"],
                         r.get("rack_port", "-"), r.get("home", r.get("staging", "-"))) for r in rows])
    else:
        lines = _table(["ID", "Port", "Format", "State"],
                       [(r["id"], r["port"], r["format"], r["state"]) for r in rows])
    first = page["offset"] + 1 if page["total"] else 0
    lines.append(f'Showing {first}-{page["offset"] + page["returned"]} of {page["total"]}')
    if page["next_command"]:
        lines.append("Next: labdojo " + page["next_command"])
    return lines


def _job_text(job):
    detail = [str(job.get("job", "?")), str(job.get("status", "?"))]
    if "started_s" in job:
        detail.append(f'started {_number(job["started_s"])} s')
    if job.get("finished_s") is not None:
        detail.append(f'finished {_number(job["finished_s"])} s')
    elif job.get("status") == "running" and "expected_finish_s" in job:
        detail.append(f'expected finish {_number(job["expected_finish_s"])} s')
    return "   ".join(detail)


def _transfer_text(trip):
    route = f'{trip["carrier"]}   {trip["from"] or "?"} -> {trip["to"] or "unconfirmed"}'
    if "transport_mode" in trip:
        route += f'   {trip["transport_mode"]}'
    if "within_budget" in trip:
        state = "ready" if trip["available"] else f'blocked ({trip["blocked"]})'
        lines = [f"{route}   {state}"]
        if trip["duration_s"] is not None:
            lines.append(f'{trip["moves"]} moves   {_number(trip["duration_s"])} s travel only   No reservation')
    else:
        lines = [route, f'{trip["moves"]} completed   {_number(trip["duration_s"])} s elapsed']
        if "failed_step" in trip:
            lines.append(f'Stopped on step {trip["failed_step"]} toward {trip["destination"]}')
        if "rack" in trip:
            lines.append(f'Rack   {trip["rack"]} at {trip["rack_port"] or "unconfirmed"}')
    if trip["steps"]:
        mixed = any("carrier" in p for p in trip["steps"])
        lines += _table(["#", *(["Carrier"] if mixed else []), "Device", "Action", "From", "To", "Time"],
                        [(i, *([p.get("carrier", trip["carrier"])] if mixed else []),
                          p["device"], p["action"], p["from"], p["to"], _number(p["duration_s"]) + " s")
                         for i, p in enumerate(trip["steps"], 1)])
    return lines


def format_receipt(payload):
    """Render only the public result or actionable error, without echoing the full host state."""
    r = payload.get("result") or {}
    tag = ".".join(str(payload[k]) for k in ("device", "action") if payload.get(k))
    if not payload.get("ok"):
        err = payload.get("error", {})
        reason = err.get("error_id") or err.get("class", "Unknown")
        lines = [f'ERROR {tag} {reason}   {err.get("message", "")}']
        if err.get("fix"):
            lines.append("Fix: " + err["fix"])
        progress = (payload.get("side_effects") or {}).get("transfer")
        if progress:
            lines += _transfer_text(progress)
    elif {"carrier", "from", "to", "steps", "moves", "duration_s"} <= r.keys():
        lines = _transfer_text(r)
    elif r.get("action") in ("transfer_liquid", "transfer_batch") and "started_s" in r and "finished_s" in r:
        pairs = r.get("batch_receipt", {}).get("pairs", [r])
        lines = [f'{r["device"]}   {r["status"]}   {_number(r["started_s"])} to {_number(r["finished_s"])} s']
        lines += _table(["From", "To", "Set (uL)"],
                        [(".".join(p["source"]), ".".join(p["target"]), _number(p["set_volume_ul"])) for p in pairs])
        if "consumables_used" in r:
            lines.append(f'Used   {r["consumables_used"]} {r["consumable_kind"]}')
    elif r.get("action") == "configure_deck" and "placements" in r:
        lines = [f'{r["device"]}   {r["status"]}']
        lines += _table(["Slot", "Before", "Site"],
                        [(key, r["changed"].get(key, [site])[0], site) for key, site in r["placements"].items()])
    elif set(r) == {"device", "deck"}:
        deck = r["deck"]
        lines = [f'{r["device"]}   {deck["state"]}']
        if "shield_open" in deck:
            lines[0] += "   shield " + ("open" if deck["shield_open"] else "closed")
        if deck.get("consumable_remaining") is not None:
            lines[0] += f'   {deck["consumable_kind"]} {deck["consumable_remaining"]}'
        layout = deck.get("layout")
        lines += _table(["Slot", *(["Site"] if layout else []), "Plate", "Role", "Position", "Blocked by"],
                        [(name, *([s["site"]] if layout else []), s["carrier"] or "empty", s["role"],
                          "confirmed" if s["confirmed"] else "uncertain",
                          s["block_reason"] or "") for name, s in deck["slots"].items()])
        if layout:
            if layout["configurable"]:
                lines.append(f'Allowed sites   describe {r["device"]} configure_deck')
                lines += _deck_choices(layout["choices"])
            else:
                lines.append("Fixed platform")
            if layout["extensions"]:
                lines.append("Simulated extensions   " + ", ".join(layout["extensions"]))
        lines.append("Entries   " + ", ".join(p.split(".")[-1] for p in deck["entries"]))
        if len(deck["routes"]) == len(deck["slots"]) ** 2:
            lines.append("On deck   Any two slots or different wells on one plate")
        else:
            for src in deck["entries"]:
                dest = [d.split(".")[-1] for s, d in deck["routes"] if s == src]
                if dest:
                    lines.append(f'On deck   {src.split(".")[-1]} -> {", ".join(dest)}')
    elif "page" in r:
        lines = _page_text(r)
    elif "brief" in r and "budget_remaining" in r:
        lines = [f'{r["id"]}   {r["layout_id"]}', r["brief"]]
        if r.get("transport_mode"):
            lines.append("Plate transport: " + r["transport_mode"])
        if r.get("pricing") and r.get("transport_mode") and isinstance(r.get("version"), int) and r["version"] >= 5:
            pricing = r["pricing"]
            costs = [f"{k.removesuffix('_actions')} {int(v)}" for k, v in pricing.items() if type(v) in (bool, int)]
            lines.append("Action costs: " + "   ".join(costs + ["plate transport 1 per hop"]))
        elif r.get("pricing"):
            lines.append("Prices: " + "   ".join(f"{k} {_number(v)}" for k, v in r["pricing"].items()))
    elif set(r) == {"time_s", "time_us"}:
        lines = [f'Simulation time: {_number(r["time_s"])} s']
    elif set(r) == {"jobs"}:
        lines = [_job_text(job) for job in r["jobs"]] or ["No jobs in this session."]
    elif "waited_s" in r and "finished_jobs" in r:
        lines = [f'Waited {_number(r["waited_s"])} s']
        lines.extend(_job_text(job) for job in r["finished_jobs"])
    elif r.get("sealed") and "outstanding_jobs" in r:
        lines = [f'Submitted   {r["event_id"]}   {len(r["outstanding_jobs"])} outstanding jobs']
    elif set(r) == {"entries"}:
        events = r["entries"]
        lines = _table(["Event", "Time (s)", "Type", "Request", "Command"],
                       [(e.get("event_id"), _number(e.get("time_s")), e.get("record_type"),
                         e.get("request_id", ""), e.get("command", "")) for e in events[-DEFAULT_LIMIT:]])
        lines.append(f"Showing {min(len(events), DEFAULT_LIMIT)} of {len(events)} events. Full log: labdojo --json log")
    elif "measurements" in r or ("well" in r and "value" in r):
        lines = [f'{r.get("job", payload.get("job", ""))}   {_number(r.get("wavelength_nm"))} nm']
        for row in r.get("measurements", [r]):
            name = r.get("plate_id", r.get("carrier", "?"))
            value = row.get("absorbance_od", row.get("value"))
            lines.append(f'{name} / {row.get("well")}   {_number(value)} {row.get("unit", "OD")}')
        if "release_seq" in payload:
            lines.append("Release: " + str(payload["release_seq"]))
    elif r.get("device") == "world" and "summary" in r:
        summary = r["summary"]
        lines = [f'{r["layout_id"]}   {r["models"]} models   {summary["devices"]} devices',
                 f'{summary["plates"]} plates   {summary["ports"]} ports   {summary["routes"]} routes',
                 *([f'{summary["carriers"]} carriers including plates'] if "carriers" in summary else []),
                 *(f"  labdojo {q}" for q in r["queries"])]
    elif isinstance(r.get("actions"), dict) and "device" in r:
        lines = [r["device"] + "   " + r.get("asset", "")]
        for name, spec in r["actions"].items():
            lines.append(f'  {name}   {spec.get("description", "")}')
    elif "arguments" in r and "action" in r and "device" in r:
        lines = [f'{r["device"]}.{r["action"]}   {r.get("description", "")}']
        for name, arg in r["arguments"].items():
            requirement = "required" if arg.get("required") else "optional"
            kind = arg.get("type", "value")
            choices = " / ".join(map(str, arg.get("enum", ())))
            lines.append(f'  --{name}   {kind}   {requirement}   {choices} {arg.get("unit", "")}'.rstrip())
            if name in ("transfers", "placements") and arg.get("description"):
                lines.append("    " + arg["description"])
        if r["action"] == "configure_deck":
            lines += _deck_choices(r["choices"])
        if r.get("preconditions"):
            lines.append(str(r["preconditions"]))
    elif r.get("action") in ("move_carrier", "store_plate", "retrieve_plate", "load_plate", "unload_plate") and "to_port" in r:
        lines = [f'{r["device"]}   {r["carrier"]}   {r["from_port"]} -> {r["to_port"]}   '
                 f'{_number(r.get("duration_s"))} s']
    elif "waited_s" in r and isinstance(r.get("progress"), dict):
        lines = [_job_text(r["progress"]) + f'   waited {_number(r["waited_s"])} s']
    elif "job" in r and "status" in r and "expected_finish_s" in r:
        lines = [_job_text(r)]
    elif "commands" in r and isinstance(r["commands"], dict):
        lines = [f"  {usage}" for usage in r["commands"].values()]
    else:
        lines = [json.dumps(r, ensure_ascii=False, indent=2)]
    if "request_id" in payload:
        footer = str(payload["request_id"])
        if set(r) != {"time_s", "time_us"}:
            footer += f'   {_number(payload.get("time_s"))} s'
        lines.append(footer)
    remaining = payload.get("budget_remaining") or r.get("budget_remaining")
    if remaining:
        lines.append("Remaining: " + "   ".join(f"{k} {_number(v)}" for k, v in remaining.items()))
    return "\n".join(lines)
