"""Configurable plate sites on the nine installed virtual workstations."""

from contextlib import closing
import json
import shlex
from unittest import TestCase, main
from unittest.mock import Mock

from labdojo.cli.replay import replay_jsonl
from labdojo.cli.session import DEFAULT_SCENARIO, Session
from labdojo.labworld import deck_layout, named_commands, transport
from labdojo.simulator.device_commands import DefinedExecutionError

FLEX, STAR = "opentrons_flex", "hamilton_microlab_star"
BECKMAN, TECAN = "beckman_biomek_i5_i7", "tecan_fluent_evo"
FIXED = ("integra_viaflo_96", "spt_dragonfly_discovery", "spt_mosquito_hv")
CHANGE = ("call", FLEX, "configure_deck", "--placements", '{"source":"C2","destination":"C3"}')
RESET = ("call", FLEX, "configure_deck", "--preset", "default")


class SiteBindings(TestCase):
    def start(self, mode="direct", version=10, max_batches=None, **limits):
        spec = transport.default_scenario(DEFAULT_SCENARIO, mode)
        spec["public"]["version"] = version
        if max_batches is not None:
            spec["public"]["max_batches"] = max_batches
        spec["public"]["budget"].update(limits)
        return self.enterContext(closing(Session(spec)))

    def run_cli(self, session, *args, ok=True):
        reply = named_commands.execute(session, list(args), interface="cli")
        self.assertEqual(reply.ok, ok, (args, reply.to_text()[:300]))
        self.assertNotEqual(reply.exit_code, 4, args)
        return reply.to_dict()["result" if ok else "error"]

    def read(self, s, device=FLEX):
        return self.run_cli(s, "read", device, "deck")["deck"]

    def test_discovery_and_installed_models(self):
        s = self.start()
        changes = {FLEX: {"source": "A3"}, FLEX + "_8ch": {"source": "B3"},
                   FLEX + "_96": {"destination": "A1"}, STAR: {"deck_1": "L1"},
                   BECKMAN: {"deck_4": "20"}, TECAN: {"deck_4": "F2"}}
        listed = self.run_cli(s, "instrument", "list", "--action", "configure_deck")
        self.assertEqual(set(listed["devices"]), changes.keys())
        for device, change in changes.items():
            deck = self.read(s, device)
            layout = deck["layout"]
            self.assertTrue(layout["configurable"])
            description = self.run_cli(s, "describe", device, "configure_deck")
            self.assertEqual(description["choices"], layout["choices"])
            result = self.run_cli(s, "call", device, "configure_deck", "--placements", json.dumps(change))
            self.assertEqual(result["placements"], {**layout["defaults"], **change})
            updated = self.read(s, device)["slots"]
            self.assertEqual({k: v["site"] for k, v in updated.items()}, result["placements"])
        for device in FIXED:
            layout = self.read(s, device)["layout"]
            self.assertFalse(layout["configurable"])
            self.assertEqual(layout["choices"], {k: [v] for k, v in layout["defaults"].items()})
            self.run_cli(s, "call", device, *RESET[2:], ok=False)
        self.assertEqual(self.read(s, TECAN)["layout"]["extensions"], ["F1", "F2", "F3"])
        self.run_cli(s, "call", TECAN, "configure_deck", "--placements", '{"deck_1":"F1"}', ok=False)
        self.assertEqual(self.read(s, FLEX)["slots"]["source"]["site"], "A3")
        self.assertEqual(self.read(self.start())["slots"]["source"]["site"], "D2")

    def test_swaps_fail_closed_and_budget(self):
        s = self.start(actions=2)
        before = self.read(s)
        for tail in ((), ("--preset", "other"), ("--preset", "default", *CHANGE[3:]),
                     *(("--placements", text) for text in (
                         '{}', '[]', '{"source":5}', '{"source":"D3"}', '{"source":"A1","source":"C1"}',
                         '{"source":"C2","extra":"C1"}', '{"source":"B2","destination":"B2"}',
                         '{"source":"A1","destination":"A4"}'))):
            self.run_cli(s, *CHANGE[:3], *tail, ok=False)
        self.assertEqual(self.read(s), before)
        self.assertEqual(s.remaining()["actions"], 2)
        swap = self.run_cli(s, *CHANGE[:-1], '{"source":"D3","destination":"D2"}')
        self.assertEqual(swap["changed"], {"source": ["D2", "D3"], "destination": ["D3", "D2"]})
        self.run_cli(s, *RESET)
        self.assertEqual(self.run_cli(s, *CHANGE, ok=False)["error_id"], "BudgetExhausted")
        self.assertEqual(self.read(s), before)
        self.assertEqual(s.world.time_us, 0)

    def test_projection_transport_and_replay(self):
        s = self.start()
        trip = ["transfer", "P1", "--to", FLEX + ".C2"]
        before = s.remaining()
        projected = self.run_cli(s, "batch", "--dry-run", "--text", shlex.join(CHANGE) + "\n" + shlex.join(trip))
        self.assertEqual(len(projected["items"]), 2)
        self.assertEqual(s.remaining(), before)
        self.assertEqual(self.read(s)["slots"]["source"]["site"], "D2")
        request = ("--request-id", "layout1", *CHANGE)
        result = self.run_cli(s, *request)
        self.assertEqual(result["changed"]["source"], ["D2", "C2"])
        self.assertEqual(s.remaining()["actions"], before["actions"] - 1)
        self.assertEqual(s.world.time_us, 0)
        self.run_cli(s, "lab", "path", "--carrier", "P1", "--to", FLEX + ".D2", ok=False)
        self.run_cli(s, "lab", "path", "--carrier", "P1", "--to", FLEX + ".C2")
        self.assertEqual(self.run_cli(s, *trip)["to"], FLEX + ".source")
        self.run_cli(s, *CHANGE[:-1], '{"destination":"B2"}')
        self.assertEqual(self.run_cli(s, *RESET, ok=False)["error_id"], "PositionOccupied")
        after = s.remaining()
        self.assertEqual(self.run_cli(s, *request), result)
        self.assertEqual(s.remaining(), after)
        slots = self.read(s)["slots"]
        self.assertEqual((slots["source"]["carrier"], slots["source"]["site"], slots["destination"]["site"]),
                         ("P1", "C2", "B2"))
        with closing(replay_jsonl(s.evaluator_jsonl())) as copy:
            self.assertEqual(copy.remaining(), s.remaining())
            self.assertEqual(copy.unified_session.deck_placements, s.unified_session.deck_placements)
            self.assertEqual(copy.unified_session.public_locations(), s.unified_session.public_locations())

    def test_manual_moves_and_automatic_loader(self):
        s = self.start("explicit")
        self.run_cli(s, *CHANGE)
        endpoint = FLEX + ".C2"
        steps = self.run_cli(s, "lab", "path", "--carrier", "P1", "--to", endpoint)["steps"]
        self.assertEqual(steps[-1]["to"], FLEX + ".source")
        for hop in steps:
            target = endpoint if hop is steps[-1] else hop["to"]
            self.run_cli(s, "call", hop["device"], hop["action"], "--carrier", "P1", "--to", target)
        self.assertEqual(self.read(s)["slots"]["source"]["carrier"], "P1")
        auto = self.start("auto")
        self.run_cli(auto, "call", STAR, "configure_deck", "--placements", '{"deck_1":"L1"}')
        self.run_cli(auto, "call", STAR, "open_access")
        self.run_cli(auto, "transfer", "P1", "--to", STAR + ".L1")
        slot = self.read(auto, STAR)["slots"]["deck_1"]
        self.assertEqual((slot["carrier"], slot["site"]), ("P1", "L1"))

    def test_batch_idempotence_preflight_matches_live(self):
        s = self.start(max_batches=4)
        request = ("--request-id", "same", *CHANGE)
        other = (*request[:-1], '{"source":"B2"}')
        text = "\n".join(shlex.join(row) for row in (request, RESET, request, other, CHANGE))
        batch = ["batch", "--text", text]
        before = s.remaining()
        dry = named_commands.execute(s, ["--dry-run", *batch], interface="cli")
        self.assertEqual(s.remaining(), before)
        live = named_commands.execute(s, batch, interface="cli")
        expected = ["ok", "ok", "ok", "failed", "not_run"]
        for reply in (dry, live):
            self.assertEqual(reply.exit_code, 2)
            self.assertEqual([i["status"] for i in reply.to_dict()["result"]["items"]], expected)
        projection = dry.to_dict()["result"]
        self.assertEqual(projection["items"][2]["budget_delta"], {})
        self.assertEqual(projection["budget_delta"], {"actions": 2, "batches": 1})
        self.assertEqual(projection["budget_remaining"], s.remaining())
        self.assertEqual(self.read(s)["slots"]["source"]["site"], "D2")
        # The previous batch already accepted this ID. Reuse its status, never its data.
        again = self.run_cli(s, "batch", "--dry-run", "--text", shlex.join(request))
        self.assertEqual(again["budget_delta"], {"batches": 1})
        self.assertEqual(again["items"][0]["result"], {"replayed": True})
        self.run_cli(s, "batch", "--dry-run", "--text", shlex.join(other), ok=False)
        self.run_cli(s, "--request-id", "outer", "batch", "--dry-run", "--text",
                     shlex.join(("--request-id", "outer", *RESET)), ok=False)
        # The failing ID remains a failed request even after the conflicting
        # slot is freed. Its projected retry must not consume another action.
        conflict = ("--request-id", "conflict", *CHANGE[:-1], '{"source":"D3"}')
        self.run_cli(s, *conflict, ok=False)
        self.run_cli(s, *CHANGE)
        retry = ["batch", "--text", shlex.join(conflict)]
        dry = named_commands.execute(s, ["--dry-run", *retry], interface="cli")
        live = named_commands.execute(s, retry, interface="cli")
        self.assertFalse(live.ok)
        self.assertEqual(dry.exit_code, live.exit_code)
        self.assertEqual(dry.to_dict()["result"]["budget_delta"], {"batches": 1})
        self.assertEqual(dry.to_dict()["result"]["budget_remaining"], s.remaining())

    def test_invalid_layout_never_starts_a_batch(self):
        s = self.start(max_batches=1)
        before = s.remaining()
        wrapped = json.dumps('{"source":"C2","source":"B2"}')
        for tail in ((), ("--preset", "default", *CHANGE[3:]),
                     ("--placements", wrapped), ("--args", json.dumps({"placements": wrapped})),
                     *(("--placements", v) for v in ('{}', '{"bad":"A1"}', '{"source":"D4"}',
                                                      '{"source":"A1","destination":"A1"}'))):
            invalid = (*CHANGE[:3], *tail)
            text = shlex.join(CHANGE) + "\n" + shlex.join(invalid)
            for row in (invalid, ("batch", "--text", text), ("batch", "--dry-run", "--text", text)):
                with self.subTest(row=row):
                    self.run_cli(s, *row, ok=False)
                    self.assertEqual(s.remaining(), before)
        self.assertEqual(self.read(s)["slots"]["source"]["site"], "D2")
        self.run_cli(s, *CHANGE[:3], "--args", '{"placements":{"source":"C2"}}')
        self.assertEqual(self.read(s)["slots"]["source"]["site"], "C2")
        self.assertEqual(s.remaining()["batches"], 0)

    def test_local_load_addresses_resolve_after_previous_batch_steps(self):
        s = self.start("explicit")
        for device in (STAR, TECAN, BECKMAN, *FIXED):
            choices = self.read(s, device)["layout"]["choices"]
            schema = self.run_cli(s, "describe", device, "load_plate")
            sites = set(choices).union(*choices.values())
            self.assertEqual(set(schema["arguments"]["to"]["enum"]), {device + "." + site for site in sites})
        self.run_cli(s, "call", STAR, "open_access")
        steps = self.run_cli(s, "lab", "path", "--carrier", "P1", "--to", STAR + ".deck_1")["steps"]
        self.assertEqual(steps[-1]["action"], "load_plate")
        for step in steps[:-1]:
            self.run_cli(s, "call", step["device"], step["action"], "--carrier", "P1", "--to", step["to"])
        load = ("call", STAR, "load_plate", "--carrier", "P1", "--to", STAR + ".L1")
        self.run_cli(s, *load, ok=False)
        configure = ("call", STAR, "configure_deck", "--placements", '{"deck_1":"L1"}')
        batch = ("batch", "--text", shlex.join(configure) + "\n" + shlex.join(load))
        projected = self.run_cli(s, "--dry-run", *batch)
        self.run_cli(s, *batch)
        self.assertEqual(projected["budget_remaining"], s.remaining())
        self.assertEqual(self.read(s, STAR)["slots"]["deck_1"]["carrier"], "P1")

    def test_blocked_and_uncertain_ports_in_projection(self):
        s = self.start()
        for reason in ("busy", "job", "blocked", "unconfirmed"):
            snap = s.public_snapshot()
            dev, slot = snap["devices"]["flex"], snap["slots"]["flex.source"]
            if reason == "busy":
                dev["state"] = "busy"
            elif reason == "job":
                dev["active_job"] = "pending"
            elif reason == "blocked":
                slot["block_reason"] = "blocked"
            else:
                slot["confirmed"] = False
            ledger = Mock()
            with self.subTest(reason=reason), self.assertRaises(DefinedExecutionError):
                deck_layout.configure(ledger, snap, "flex", {"placements": {"source": "B1"}}, project=True)
            ledger.charge.assert_not_called()
            self.assertEqual(dev["transport"]["placements"]["source"], "D2")

    def test_old_world_does_not_gain_new_addresses_or_actions(self):
        s = self.start(version=9)
        before = self.read(s)
        self.assertNotIn("layout", before)
        self.assertNotIn("site", before["slots"]["source"])
        self.run_cli(s, *CHANGE, ok=False)
        self.run_cli(s, "transfer", "P1", "--to", FLEX + ".D2", ok=False)
        self.run_cli(s, "transfer", "P1", "--to", FLEX + ".source")
        self.assertNotIn("deck_placements", s.unified_session.host_truth())
        with closing(replay_jsonl(s.evaluator_jsonl())) as old:
            self.assertEqual(old.task_version, 9)
            self.assertEqual(old.unified_session.deck_placements, {})


if __name__ == "__main__":
    main()
