"""Local observer checks with virtual color standards and inert calibration beads."""

from http.client import HTTPConnection
from itertools import permutations
import json
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
import unittest

from labdojo.cli.client import send_request
from labdojo.cli.session import DEFAULT_SCENARIO, Session
from labdojo.cli.stations.simready_sbs_stations import LIQUID_HANDLER_R1_ASSETS
from labdojo.interfaces.panel_views import PIPETTING_DECKS, catalogue_view, pipetting_deck_view
from labdojo.interfaces.pipetting_panel import ObservedService, PipettingObserver
from labdojo.labworld import deck_layout, transport
from labdojo.labworld.connected import FLEX_STATIONS, deck_entries, installed
from labdojo.paths import ROOT
from labdojo.simulator.sample_state import CALIBRATION_BEADS
from labdojo.simulator.station_catalog import all_instruments

STATIONS = (*FLEX_STATIONS, *LIQUID_HANDLER_R1_ASSETS)
HEADERS = {"X-LabDojo-Observer": "1"}
PATH = "/api/pipetting/state"


def fetch(port, headers=HEADERS, *, path=PATH):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def scenario(*, full=False):
    spec = transport.default_scenario(DEFAULT_SCENARIO)
    layout = installed()
    for i, station in enumerate(STATIONS):
        entries = deck_entries(layout, station)
        for j, slot in enumerate(entries if full else entries[:2]):
            plate = f"P{1 + i * 2 + j}" if j < 2 else f"Extra{i}_{j}"
            spec["public"]["carriers"][plate] = {"format": "microplate_96", "slot": slot}
            hidden = {"extinction_per_mM_cm": {"450": 1.2, "600": 0.05}}
            if not j:
                hidden["wells"] = {"A1": {"volume_ul": 100, "dye_nmol": 20,
                                          "components": {CALIBRATION_BEADS: 10000}}}
            spec["hidden"]["carriers"][plate] = hidden
    return spec


def single(device, src, dst):
    return ["call", device, "transfer_liquid", "--src-carrier", src, "--src-well", "A1",
            "--dst-carrier", dst, "--dst-well", "B2", "--volume-ul", "5"]


class Pipetting(unittest.TestCase):
    def start(self, spec=None):
        path = Path(self.enterContext(TemporaryDirectory(prefix="ldp-", dir="/tmp")))
        self.session = Session(spec)
        self.service = self.enterContext(ObservedService(path / "s", path / "t", session=self.session))
        self.port = self.enterContext(self.service.panel("local", 0))

    def send(self, args, ok=True):
        result, code = send_request(self.service.socket_path, self.service.token, args)
        self.assertEqual((code == 0, result["ok"]), (ok, ok), result.get("error"))
        return result

    def state(self):
        status, _, data = fetch(self.port)
        self.assertEqual(status, 200)
        return json.loads(data)

    def test_deck_positions_on_installed_models(self):
        self.start(scenario(full=True))
        frame = self.state()
        self.assertEqual(len(frame["plates"]), 27)
        instruments = all_instruments()
        self.assertEqual({station["asset"] for station in frame["stations"]}, set(PIPETTING_DECKS))
        self.assertEqual(len(frame["stations"]), 9)
        count = 0
        for station in frame["stations"]:
            key = station["asset"]
            instrument = instruments[key]
            view = catalogue_view(key, instrument["view"], instrument.get("parameters"))
            status, _, model = fetch(self.port, path="/" + view["model"])
            self.assertEqual(status, 200)
            self.assertEqual(model[:4], b"glTF")
            self.assertEqual(model, (ROOT / "panel" / view["model"]).read_bytes())
            self.assertEqual(station["slots"].keys(), frame["deck_layouts"][key]["seats"].keys())
            # Check every assignment, including adjacent plates and empty middle bays.
            spec = deck_layout.DECKS[key]
            movable = [port for port in spec.defaults if len(spec.choices(port)) > 1]
            for sites in permutations(spec.movable_sites, len(movable)):
                values = {**spec.defaults, **dict(zip(movable, sites))}
                slots = {port: {"site": site} for port, site in values.items()}
                seats = pipetting_deck_view(key, slots)["seats"]
                self.assertEqual({k: seat["label"] for k, seat in seats.items()}, values)
                self.assertEqual(len({seat["label"] for seat in seats.values()}), len(slots))
                count += 1
        self.assertEqual(count, 645)

    def test_observer_assets_are_served_from_the_installation(self):
        self.start()
        for filename in ("pipetting.css", "pipetting.js", "pipetting_deck.js", "pipetting_layout.js",
                         "pipetting_plan.js", "pipetting_record.js"):
            with self.subTest(filename=filename):
                status, _, payload = fetch(self.port, path="/" + filename)
                self.assertEqual(status, 200)
                self.assertEqual(payload, (ROOT / "panel" / filename).read_bytes())

    def test_deck_reconfiguration_follows_history(self):
        self.start()
        flex = "opentrons_flex"
        def deck(frame):
            return frame["deck_layouts"]["liquid_handler"]["seats"]["source"]
        first = self.state()
        action = ["--request-id", "assign", "call", flex, "configure_deck", "--placements", '{"source":"C2"}']
        self.send(["--dry-run", *action[2:]])
        self.assertEqual(self.state(), first)
        reply = self.send(action)
        changed = self.state()
        self.assertEqual(deck(first)["label"], "D2")
        self.assertEqual(deck(changed)["node"], "flex__slot_c2__insert")
        event = changed["events"][0]
        detail = event["operations"][0]["exchange"]
        self.assertEqual(shlex.split(detail["cli"]), ["labdojo", "--session", "local", *action[2:]])
        self.assertFalse(detail["partial"])
        self.assertEqual(detail["reply"]["result"], reply["result"])
        self.assertEqual(event["operations"][0]["changed"], {"source": ["D2", "C2"]})
        self.assertEqual(event["previous_deck_layouts"], {"liquid_handler": first["deck_layouts"]["liquid_handler"]})
        self.assertEqual(event["previous_stations"][0]["slots"]["source"]["site"], "D2")
        self.send(action)
        self.assertEqual(self.state(), changed)
        moved = self.send(["transfer", "P1", "--to", flex + ".C2"])
        self.send(["call", flex, "configure_deck", "--preset", "default"], ok=False)
        after = self.state()
        trip = after["events"][1]["operations"][0]["exchange"]
        self.assertEqual(trip["cli"], "labdojo --session local transfer P1 --to opentrons_flex.C2")
        self.assertEqual(trip["reply"]["result"], moved["result"])
        self.assertEqual(trip["reply"]["result"]["to"], flex + ".source")
        self.assertEqual(after["plates"]["P1"]["port"], flex + ".source")
        self.assertEqual(deck(after), deck(changed))
        self.assertFalse(after["events"][0]["previous_deck_layouts"])
        self.assertNotIn("changed", after["events"][0]["operations"][0])

    def test_all_nine_real_receipts_and_wells(self):
        self.start(scenario())
        initial = self.state()
        self.assertEqual(len(initial["stations"]), 9)
        self.assertEqual([s["channels"] for s in initial["stations"]], [1, 8, 96, 96, 96, 96, 96, 10, 16])
        for i, station in enumerate(initial["stations"]):
            with self.subTest(device=station["id"]):
                src, dst = f"P{1 + i*2}", f"P{2 + i*2}"
                device = station["id"]
                self.assertEqual([s["carrier"] for s in station["slots"].values()][:2], [src, dst])
                command = single(device, src, dst) if i < 3 else [
                    "call", device, "transfer_batch", "--transfers",
                    json.dumps([[src, "A1", dst, "B2", 5], [src, "A1", dst, "B3", 5]])]
                before = self.state()["plates"][src]["wells"]["A1"]
                reply = self.send(command)
                self.assertNotIn("actual_volume_ul", json.dumps(reply))
                self.assertNotIn(CALIBRATION_BEADS, json.dumps(reply))
                frame = self.state()
                self.assertEqual(frame["revision"], i + 1)
                event = frame["events"][0]
                self.assertEqual(event["changes"][src]["A1"], before)
                self.assertIsNone(event["changes"][dst]["B2"])
                self.assertEqual(event["time_s"], self.session.world.time_s)
                op, = event["operations"]
                self.assertEqual((op["device"], op["action"]), (device, command[2]))
                self.assertEqual(op["duration_s"], reply["result"]["duration_s"])
                detail = op["exchange"]
                self.assertFalse(detail["partial"])
                self.assertEqual(detail["reply"]["time_s"], reply["time_s"])
                self.assertEqual(detail["reply"]["result"]["status"], reply["result"]["status"])
                self.assertEqual(detail["reply"]["parameters"], reply["parameters"])
                self.assertNotIn(CALIBRATION_BEADS, json.dumps(detail))
                shown = shlex.split(detail["cli"])
                self.assertEqual(shown[:-1], ["labdojo", "--session", "local", *command[:-1]])
                self.assertEqual(json.loads(shown[-1]), json.loads(command[-1]))
                observed_station = frame["stations"][i]
                if i < 3:
                    self.assertEqual(observed_station["tip_charges"], reply["budget_delta"]["tips"])
                    self.assertIsNone(observed_station["supplies_used"])
                else:
                    self.assertEqual(observed_station["supplies_used"], reply["result"]["consumables_used"])
                    self.assertEqual(observed_station["supply_kind"], reply["result"]["consumable_kind"])
                    self.assertNotIn("tip_charges", observed_station)
                if station["consumables"] is not None:
                    self.assertEqual(observed_station["consumables"], station["consumables"] - observed_station["supplies_used"])
                else:
                    self.assertIsNone(observed_station["consumables"])
                self.assertEqual(len(op["pairs"]), 1 if i < 3 else 2)
                self.assertEqual(op["pairs"][0], {"source": [src, "A1"], "target": [dst, "B2"], "set_volume_ul": 5})
                for plate, well in [(src, "A1")] + [p["target"] for p in op["pairs"]]:
                    native = self.session.world.carriers[plate].wells[well]
                    observed = frame["plates"][plate]["wells"][well]
                    self.assertEqual(observed["volume_ul"], native.volume_ul)
                    self.assertGreater(observed["volume_ul"], 0)
                    for key, unit in (("dye", "nmol"), (CALIBRATION_BEADS, "count")):
                        part = observed["components"][key]
                        self.assertEqual((part["amount"], part["unit"]), (native.amounts()[key], unit))
                        self.assertEqual(part["concentration"], native.concentration(key))
        self.assertEqual([e["seq"] for e in self.state()["events"]], list(range(9, 0, -1)))
        # A read may follow any move and must remain a distinct event.
        read = self.send(["read", "opentrons_flex", "deck"])
        query = self.state()["events"][0]["operations"][0]["exchange"]
        self.assertEqual(query["cli"], "labdojo --session local read opentrons_flex deck")
        self.assertEqual(query["reply"]["result"], read["result"])

    def test_deck_moves_queries_rejections_and_idempotency(self):
        self.start()
        flex = "opentrons_flex"
        call = single(flex, "P1", "P2")
        self.assertIn("P1", self.state()["plates"])
        self.assertNotIn("deep_plate", self.state()["plates"])
        self.send(["describe", flex, "transfer_liquid"])
        described = self.state()
        event = described["events"][0]
        self.assertEqual((event["operations"][0]["action"], event["operations"][0]["pairs"]), ("describe", []))
        self.send(single(flex, "missing", "P2"), ok=False)
        event = self.state()["events"][0]
        self.assertFalse(event["operations"][0]["ok"])
        self.assertFalse(event["changes"])
        self.send(["transfer", "P1", "--to", flex + ".source"])
        frame = self.state()
        self.assertEqual(frame["plates"]["P1"]["port"], flex + ".source")
        self.assertEqual(frame["events"][0]["previous_locations"]["P1"]["port"], "bench.start")
        self.assertIsNone(frame["events"][0]["previous_stations"][0]["slots"]["source"]["carrier"])
        self.send(["transfer", "P2", "--to", flex + ".destination"])
        ready = self.state()
        self.send(["--dry-run", *call])
        self.assertEqual(self.state(), ready)
        self.send(["--request-id", "once", *call])
        once = self.state()
        self.send(["--request-id", "once", *call])
        self.assertEqual(self.state(), once)
        twice = "--request-id twice " + " ".join(call)
        self.send(["batch", "--text", "--request-id once " + " ".join(call) + "\n" + twice + "\n" + twice])
        final = self.state()
        self.assertEqual(len(final["events"][0]["operations"]), 1)
        self.assertEqual([f["stations"][0]["tip_charges"] for f in (ready, once, final)], [0, 1, 2])
        self.assertEqual(final["events"][0]["changes"]["P2"]["B2"], once["plates"]["P2"]["wells"]["B2"])
        self.assertEqual(final["revision"], once["revision"] + 1)

    def test_batch_preserves_requested_site_and_actual_port(self):
        self.start()
        commands = ("# private-comment\nlab transfer P1 --to opentrons_flex.D2\n"
                    "\n--request-id private-child transfer P2 --to opentrons_flex.destination")
        self.send(["batch", "--text", commands])
        row, = self.state()["events"]
        source, destination = [op["exchange"] for op in row["operations"]]
        self.assertEqual(source["cli"], "labdojo --session local transfer P1 --to opentrons_flex.D2")
        self.assertEqual(source["reply"]["result"]["to"], "opentrons_flex.source")
        self.assertFalse(source["partial"])
        self.assertEqual(destination["cli"], "labdojo --session local transfer P2 --to opentrons_flex.destination")
        self.assertNotIn("private-", json.dumps(row))

    def test_partial_batch_and_failed_retries(self):
        self.start(scenario())
        first = single("opentrons_flex", "P1", "P2")
        rejected = ["--request-id", "wrong", *single("opentrons_flex_8ch", "P1", "P2")]
        self.send(["batch", "--text", "\n".join(" ".join(c) for c in (first, rejected, first))], ok=False)
        frame = self.state()
        row, = frame["events"]
        self.assertFalse(row["ok"])
        done, failed = row["operations"]
        self.assertEqual([done["batch_index"], failed["batch_index"]], [1, 2])
        self.assertEqual(shlex.split(done["exchange"]["cli"]), ["labdojo", "--session", "local", *first])
        self.assertTrue(done["exchange"]["reply"]["ok"])
        self.assertFalse(failed["exchange"]["reply"]["ok"])
        self.assertTrue(failed["exchange"]["partial"])
        self.assertIn("error", failed["exchange"]["reply"])
        self.assertNotIn("--text", json.dumps(row))
        self.assertTrue(done["ok"])
        self.assertEqual([s["tip_charges"] for s in frame["stations"][:3]], [1, 0, 0])
        self.assertIsNone(failed["duration_s"])
        self.assertGreater(frame["plates"]["P2"]["wells"]["B2"]["volume_ul"], 0)
        self.assertFalse(failed["ok"])
        self.assertEqual((failed["device"], failed["action"], failed["pairs"]),
                         ("opentrons_flex_8ch", "transfer_liquid", []))
        self.send(["batch", "--text", " ".join(rejected)], ok=False)
        self.send(rejected, ok=False)
        self.assertEqual(self.state(), frame)
        self.send(["--request-id", "wrong", "list"], ok=False)
        self.assertEqual(self.state()["revision"], frame["revision"] + 1)

    def test_read_only_no_client_payloads_and_http_guards(self):
        self.start()
        self.send(["note", "private-note-must-not-appear"])
        self.send(["--request-id", "private-id", "call", "opentrons_flex", "configure_deck",
                   "--placements", '{"source":"private-rejected-input"}'], ok=False)
        self.send(["read", "opentrons_flex"])
        read, rejected, note = [row["operations"][0]["exchange"] for row in self.state()["events"]]
        self.assertEqual(read["cli"], "labdojo --session local read opentrons_flex")
        self.assertTrue(rejected["partial"])
        self.assertTrue(note["partial"])
        previous = self.session.evaluator_jsonl()
        status, headers, data = fetch(self.port)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        for field in [b"private-note-must-not-appear", b"private-id", b"private-rejected-input",
                      b"state_after", b"request_id", b"argv", b"hidden_state",
                      b"extinction_per_mM_cm", self.service.token.encode()]:
            self.assertNotIn(field, data)
        self.assertEqual(fetch(self.port, HEADERS | {"If-None-Match": headers["ETag"]})[::2], (304, b""))
        for headers in ({}, HEADERS | {"Origin": "https://example.org"}, HEADERS | {"Host": "example.org"},
                        HEADERS | {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(fetch(self.port, headers)[0], 403)
        self.assertEqual(self.session.evaluator_jsonl(), previous)
        self.assertEqual(self.state()["revision"], 3)

    def test_reject_layout_without_decks(self):
        spec = transport.default_scenario(DEFAULT_SCENARIO)
        spec["public"]["version"] = transport.DECK_VERSION - 1
        session = Session(spec)
        self.addCleanup(session.close)
        with self.assertRaises(ValueError):
            PipettingObserver(session, "old")


if __name__ == "__main__":
    unittest.main()
