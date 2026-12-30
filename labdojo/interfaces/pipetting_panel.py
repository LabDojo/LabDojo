"""A read-only observer for explicitly enabled, non-blind local LabWorld runs.

Never mounted by the agent socket, formal public world adapter or evaluation host.
Only the local host opts in. Capture the committed plate contents while the native
CLI still holds the session lock. Browser refreshes only ever read immutable bytes.
"""

from collections import deque
from contextlib import contextmanager
import json
import shlex
from threading import Thread
from uuid import uuid4

from labdojo.cli.server import Service
from labdojo.cli.stations.simready_sbs_stations import LIQUID_HANDLER_R1_ASSETS
from labdojo.cli.unified_metered import deck_view
from labdojo.cli.unified_reader_blank import parse_unified_envelope
from labdojo.labworld import CONNECTED_LAYOUT_ID
from labdojo.labworld.connected import FLEX_STATIONS
from labdojo.labworld.named_commands import log_names
from labdojo.labworld.named_fields import project
from labdojo.labworld.transport import DECK_VERSION
from labdojo.simulator.sample_state import component_type
from labdojo.labworld.deck_layout import ACTION as CONFIGURE_DECK
from .panel_views import FLEX_CHANNELS, pipetting_deck_view
from .pipetting_receipts import exchange

_WORKSTATIONS = (*FLEX_STATIONS, *LIQUID_HANDLER_R1_ASSETS)


def _well(well):
    # Concentration in the native amount unit per µL, averaged over all liquid.
    return {"volume_ul": well.volume_ul, "components": {
        name: {"amount": amount, "unit": component_type(name).unit,
               "concentration": well.concentration(name) if well.volume_ul else None}
        for name, amount in well.amounts().items() if amount
    }}


def _plates(session, names, formats):
    result = {}
    world = session.unified_session
    for key, carrier in world.world.carriers.items():
        spec = carrier.format_spec
        if carrier.format not in formats or spec.category != "plate" or not spec.rows or not spec.columns:
            continue
        port = world.slot_to_port.get(carrier.location)
        result[key] = {
            "port": names.public(port) if port else None, "format": carrier.format,
            "rows": spec.rows, "columns": spec.columns, "capacity_ul": carrier.well_capacity_ul,
            "sealed": carrier.sealed,
            # Plates are sparse. Absent entries are empty wells, not missing measurements.
            "wells": {pos: _well(w) for pos, w in carrier.wells.items() if w.volume_ul or w.amounts()},
        }
    return result


def _stations(snapshot, names):
    for key in _WORKSTATIONS:
        device = snapshot["devices"][key]
        public = device["public_state"]
        deck = deck_view(snapshot, key)
        layout = deck.get("layout")
        flags = {}
        if layout:
            flags["configurable"] = layout["configurable"]
            flags["customized"] = any(deck["slots"][k]["site"] != site for k, site in layout["defaults"].items())
        yield {**flags, "id": names.public(key), "asset": device["asset"], "state": deck["state"],
               "slots": deck["slots"], "consumables": deck.get("consumable_remaining"),
               "channels": public.get("channels", FLEX_CHANNELS.get(device["asset"])),
               "supply_kind": public.get("consumable_kind"),
               "supplies_used": public.get("consumables_used_total"),
               "shield_open": deck.get("shield_open")}


def _changes(previous, plates):
    """Include both ends, including a well that has just become empty."""
    changes = {}
    for key, plate in plates.items():
        old = previous.get(key, {}).get("wells", {})
        new = plate["wells"]
        for well in sorted(old.keys() | new.keys()):
            if old.get(well) != new.get(well):
                changes.setdefault(key, {})[well] = old.get(well)
    return changes


def _pairs(result):
    if result.get("action") == "transfer_liquid":
        rows = [result]
    elif result.get("action") == "transfer_batch":
        rows = result.get("batch_receipt", {}).get("pairs", [])
    else:
        return []
    return [{key: row[key] for key in ("source", "target", "set_volume_ul")} for row in rows]


def _replayed(prior, receipt, names):
    """The initial reply is cached only after publication. A conflicting ID
    produces a new rejection, distinct from the cached, publicly named reply."""
    if prior is None or prior.reply is None:
        return False
    return receipt.get("ok") or project(prior.reply.to_dict(), names) == receipt


def _batch_tokens(tokens):
    """Match the CLI's one-based item indexes, including retries and skipped items.

    Auto-numbered children have no request cache entry. Use the submitted
    text for spelling only. Never use it as the source of executed operations.
    """
    text = parse_unified_envelope(tokens).batch_text or ""
    commands = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            raw = shlex.split(line)
        except ValueError:
            return {}
        env = parse_unified_envelope(raw[1:] if raw[:1] == ["lab"] else raw)
        commands[len(commands) + 1] = env.tokens
    return commands


def _operations(command, receipt, stations, cache, names, session_name, tokens):
    result = receipt.get("result")
    if not isinstance(result, dict):
        result = {}
    if command == "batch" and "items" in result:
        seen = set()
        commands = _batch_tokens(tokens)
        for item in result["items"]:
            if "receipt" not in item:
                continue
            # Child requests may reuse this batch's or a previous run step's
            # receipt. The parent and all its new children share receive_seq.
            rid = item["request_id"]
            prior = cache.get(("agent", rid))
            reused = prior and (rid in seen or prior.request["receive_seq"] != result["receive_seq"])
            if reused and _replayed(prior, item["receipt"], names):
                continue
            seen.add(rid)
            child_tokens = commands.get(item["index"], [])
            if child_tokens[:1] != [item["command"]]:
                child_tokens = []
            for child in _operations(item["command"], item["receipt"], stations, cache, names,
                                     session_name, child_tokens):
                child["batch_index"] = item["index"]
                yield child
        return
    # Never send raw argv, files, measurements, arbitrary errors or submitted answers.
    # On rejection the native command retains device/action but drops result.
    device = receipt.get("device", result.get("device"))
    if not isinstance(device, str):
        device = None
    if (device not in stations and command in ("call", "read", "describe", "set", "recover")
            and len(tokens) > 1 and tokens[1] in stations):
        device = tokens[1]
    action = "read deck" if command == "read" and "deck" in result else command
    if command == "call":
        action = result.get("action") or receipt.get("action") or command
    if device not in stations:
        for field in ("to", "to_port", "from", "from_port"):
            port = result.get(field)
            if isinstance(port, str) and port.partition(".")[0] in stations:
                device = port.partition(".")[0]
                break
    if command == "call" and len(tokens) > 2 and tokens[2] in ("transfer_batch", "transfer_liquid", CONFIGURE_DECK):
        action = tokens[2]
    error = receipt.get("error") or {}
    pairs = _pairs(result) if command == "call" and device in stations and receipt.get("ok") else []
    placement = {}
    if action == CONFIGURE_DECK and command == "call" and device in stations and receipt.get("ok"):
        placement["changed"] = result["changed"]
    op = {
        **placement, "device": device if device in stations else None, "action": action,
        "error": error.get("error_id") or error.get("class"), "ok": bool(receipt.get("ok")),
        "pairs": pairs, "duration_s": result.get("duration_s") if pairs else None,
        "tip_charge": receipt.get("budget_delta", {}).get("tips") if pairs else None,
        "carrier": result.get("carrier") if action in ("transfer", "move_carrier", "load_plate", "unload_plate") else None,
    }
    op["exchange"] = exchange(command, tokens, receipt, result, op, session_name)
    yield op


class PipettingObserver:
    """One writer under Session.lock. HTTP readers never lock or advance the world."""

    def __init__(self, session, name):
        if (getattr(getattr(session, "unified_session", None), "layout_id", None) != CONNECTED_LAYOUT_ID
                or session.task_version < DECK_VERSION):
            raise ValueError("Pipetting requires a connected LabWorld with workstation decks")
        self.name = name
        self.run = uuid4().hex
        self.names = log_names(session)
        self.plates = {}
        self.stations = []
        self.layouts = {}
        self.events = deque(maxlen=40)
        self.revision = 0
        self.capture(session)

    def capture(self, session, tokens=None, receipt=None):
        if receipt is not None:
            env = parse_unified_envelope(tokens)
            if env.dry_run:
                return
            # A retry using the same request ID returns the cached receipt.
            prior = session.request_cache.get(("agent", env.request_id))
            if _replayed(prior, receipt, self.names):
                return
        snapshot = session.public_snapshot()
        stations = list(_stations(snapshot, self.names))
        layouts = {s["asset"]: pipetting_deck_view(s["asset"], s["slots"]) for s in stations}
        # Flex reports a budget debit, not a rack inventory or a count of
        # physical tips. Retain it across history eviction, once per new receipt.
        charges = {s["id"]: s["tip_charges"] for s in self.stations if "tip_charges" in s}
        for station in stations:
            if station["asset"] in FLEX_CHANNELS:
                station["tip_charges"] = charges.get(station["id"], 0)
        formats = {fmt for key in _WORKSTATIONS for port in snapshot["devices"][key]["transport"]["entries"]
                   for fmt in snapshot["slots"][port]["accepts"]}
        plates = _plates(session, self.names, formats)
        if receipt is not None:
            ids = {station["id"] for station in stations}
            command = env.tokens[0] if env.tokens and env.tokens[0] in ("transfer", "lab") else env.command
            operations = list(_operations(command, receipt, ids, session.request_cache, self.names,
                                          self.name, env.tokens))
            if not operations:
                return
            for station in stations:
                if "tip_charges" in station:
                    station["tip_charges"] += sum(op["tip_charge"] or 0 for op in operations
                                                   if op["device"] == station["id"])
            # Reverse deltas let the browser inspect any recent command, even
            # when several arrived between polls. No invented intra-batch steps.
            previous = {key: {"port": old["port"], "sealed": old["sealed"]}
                        for key, old in self.plates.items() if key in plates
                        and (old["port"], old["sealed"]) != (plates[key]["port"], plates[key]["sealed"])}
            self.revision += 1
            self.events.appendleft({"seq": self.revision, "time_s": session.world.time_s, "ok": receipt["ok"],
                                    "operations": operations, "changes": _changes(self.plates, plates),
                                    "previous_locations": previous,
                                    "previous_deck_layouts": {k: v for k, v in self.layouts.items() if layouts[k] != v},
                                    "previous_stations": [old for old, new in zip(self.stations, stations) if old != new]})
        self.plates, self.stations, self.layouts = plates, stations, layouts
        data = {"run": self.run, "session": self.name, "revision": self.revision, "time_s": session.world.time_s,
                "stations": stations, "plates": plates, "events": list(self.events),
                "deck_layouts": layouts}
        self.current = (f'"{self.run}-{self.revision}"',
                        json.dumps(data, separators=(",", ":"), allow_nan=False).encode())


class ObservedService(Service):
    """Local-session integration without extending the CLI or evaluator protocol."""

    observer = None

    def panel(self, name, port):
        from .serve_panel import build_panel_argument_parser, make_panel_server

        self.observer = PipettingObserver(self.session, name)
        server = make_panel_server(build_panel_argument_parser().parse_args(["--port", str(port)]))
        server.pipetting = self.observer
        return _running(server)

    def handle_request(self, message, *, publish=None):
        def observe(response):
            # Service authenticates the request first. Its publish callback runs
            # under the same session lock as the command, before the next action.
            if self.observer is not None:
                try:
                    self.observer.capture(self.session, message["argv"], response["receipt"])
                except Exception:
                    # A failed display must never fail the agent's command or
                    # leave the previous frame labelled as live.
                    self.observer.current = (None, None)
            return publish(response) if publish else True

        return super().handle_request(message, publish=observe)


@contextmanager
def _running(server):
    with server:
        worker = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()
