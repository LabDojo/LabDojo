"""Validation tests for synthetic dispatch demonstration selection."""

import ast
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from labdojo.evalkit.task import canonical, parse
from labdojo.train import EpisodeSpec, TrainEnv, verify_reward
from labdojo.train.adapters.dialogue import decision, feedback, prompt
from labdojo.train.dispatch import INSPECT, ROUTES, _probe
from labdojo.train.selection import select_demonstrations

SELECTION_PATH = Path(__file__).resolve().parents[1] / "train" / "selection.py"


def _best_route(routes):
    return min(ROUTES, key=lambda name: sum(routes[name].values()))


def _run_dispatch_candidate(
    seed,
    *,
    scenario=None,
    lang="en",
    turns=None,
    inspect_text=None,
    submit_text_fn=None,
    wrong_route=False,
    max_turns=4,
    limits=None,
):
    """Run a real dry-run dispatch episode and return a verified candidate dict."""
    spec = EpisodeSpec("dispatch", seed, lang=lang, limits=limits, max_turns=max_turns)
    env = TrainEnv()
    try:
        view = env.reset(spec)
        messages = list(prompt(view))
        if turns is None:
            first_text = canonical(INSPECT) if inspect_text is None else inspect_text
            step1 = env.step(decision(first_text))
            messages.append({"role": "assistant", "content": first_text})
            messages.append(feedback(step1))
            routes = step1.receipt["event"]["observation"]["routes"]
            route = _best_route(routes)
            if wrong_route:
                route = "B" if route == "A" else "A"
            second_text = (
                canonical({"submit": {"route": route}})
                if submit_text_fn is None
                else submit_text_fn(route)
            )
            step2 = env.step(decision(second_text))
            messages.append({"role": "assistant", "content": second_text})
            if not step2.terminated:
                raise AssertionError("expected two-step dispatch episode to terminate on submit")
        else:
            for turn_fn in turns:
                text = turn_fn(view)
                step = env.step(decision(text))
                messages.append({"role": "assistant", "content": text})
                if step.terminated or step.truncated:
                    break
                view = step.view
                messages.append(feedback(step))
        record = env.finish()
        grade = verify_reward(record, spec)
    finally:
        env.close()

    return {
        "scenario": f"dispatch:{seed}" if scenario is None else scenario,
        "passed": bool(grade["strict_pass"]),
        "messages": messages,
    }


def _find_distinct_seeds():
    """Find real dev seeds covering A winner, B winner, and a service_s counterexample."""
    a_win = None
    b_win = None
    counterexample = None
    for seed in range(200):
        a_vals, b_vals = _probe(seed)
        total_a, total_b = sum(a_vals), sum(b_vals)
        best = "A" if total_a < total_b else "B"
        if best == "A" and a_win is None:
            a_win = seed
        if best == "B" and b_win is None:
            b_win = seed
        if counterexample is None and seed not in (a_win, b_win):
            if (best == "A" and a_vals[1] > b_vals[1]) or (best == "B" and b_vals[1] > a_vals[1]):
                counterexample = seed
        if a_win is not None and b_win is not None and counterexample is not None:
            return a_win, b_win, counterexample
    raise AssertionError("failed to find expected dispatch seeds")


class TrainSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_a, cls.seed_b, cls.seed_counter = _find_distinct_seeds()

    def test_real_dry_run_selection_ordering_and_counts(self):
        # Empty iterator returns empty rows and zeroed counts.
        empty_rows, empty_counts = select_demonstrations(iter(()))
        self.assertEqual(empty_rows, [])
        self.assertEqual(
            empty_counts,
            {"verified": 0, "failed": 0, "redundant": 0, "duplicate": 0, "selected": 0},
        )

        # Failed rollouts: blind submit, wrong route after inspect, malformed timeout.
        blind_fail = _run_dispatch_candidate(
            self.seed_a,
            turns=[lambda _v: canonical({"submit": {"route": "A"}})],
        )
        self.assertFalse(blind_fail["passed"])

        wrong_fail = _run_dispatch_candidate(self.seed_b, wrong_route=True)
        self.assertFalse(wrong_fail["passed"])

        bad_syntax_fail = _run_dispatch_candidate(
            self.seed_a,
            turns=[lambda _v: "not json", lambda _v: "still bad", lambda _v: "{}", lambda _v: "[]"],
        )
        self.assertFalse(bad_syntax_fail["passed"])

        # Redundant passing rollouts: double inspect, and invalid action recovered.
        double_inspect = _run_dispatch_candidate(
            self.seed_a,
            turns=[
                lambda _v: canonical(INSPECT),
                lambda _v: canonical(INSPECT),
                lambda v: canonical({"submit": {"route": _best_route(v["events"][-1]["observation"]["routes"])}}),
            ],
        )
        self.assertTrue(double_inspect["passed"])
        self.assertEqual(len(double_inspect["messages"]), 6)

        recovered_bad_turn = _run_dispatch_candidate(
            self.seed_b,
            turns=[
                lambda _v: "let me inspect first",
                lambda _v: canonical({"action": {"type": "move"}}),
                lambda _v: canonical(INSPECT),
                lambda v: canonical({"submit": {"route": _best_route(v["events"][-1]["observation"]["routes"])}}),
            ],
        )
        self.assertTrue(recovered_bad_turn["passed"])
        self.assertEqual(len(recovered_bad_turn["messages"]), 8)

        # Qualified two-step rollouts (A winner, B winner, service_s counterexample, zh prompt).
        good_b = _run_dispatch_candidate(
            self.seed_b,
            inspect_text='  { "action" : { "type" : "inspect" } } \n',
            submit_text_fn=lambda r: f'{{\n  "submit": {{"route": "{r}"}}\n}}',
        )
        good_b_dup = _run_dispatch_candidate(self.seed_b)
        good_a = _run_dispatch_candidate(self.seed_a)
        good_counter = _run_dispatch_candidate(
            self.seed_counter,
            scenario=f"dispatch:{self.seed_counter}:zh",
            lang="zh",
        )
        # Tight budget override where remaining is all zeros after one inspect.
        tight_seed = max(self.seed_a, self.seed_b, self.seed_counter) + 1
        good_tight = _run_dispatch_candidate(
            tight_seed,
            limits={"actions": 1, "reads": 1, "time_s": 2, "wall_s": 600},
        )
        self.assertTrue(
            all(c["passed"] for c in (good_b, good_b_dup, good_a, good_counter, good_tight))
        )

        stream = [
            blind_fail,
            double_inspect,
            good_b,
            wrong_fail,
            good_b_dup,
            recovered_bad_turn,
            good_a,
            bad_syntax_fail,
            good_counter,
            good_tight,
        ]
        # Pass a true one-pass generator to ensure iterator support.
        rows, counts = select_demonstrations(item for item in stream)

        self.assertEqual(
            counts,
            {"verified": 10, "failed": 3, "redundant": 2, "duplicate": 1, "selected": 4},
        )
        self.assertTrue(all(type(v) is int for v in counts.values()))
        self.assertEqual(
            counts["failed"] + counts["redundant"] + counts["duplicate"] + counts["selected"],
            counts["verified"],
        )
        self.assertEqual(len(rows), 4)

        # Verify output schema, normalization, and stable input order.
        expected_sources = [good_b, good_a, good_counter, good_tight]
        for row, src in zip(rows, expected_sources, strict=True):
            self.assertEqual(set(row), {"messages"})
            msgs = row["messages"]
            self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user", "assistant"])
            self.assertEqual(msgs[0]["content"], src["messages"][0]["content"])
            self.assertEqual(msgs[1]["content"], canonical(INSPECT))
            self.assertEqual(msgs[2]["content"], src["messages"][2]["content"])
            obs_routes = parse(msgs[2]["content"])["receipt"]["event"]["observation"]["routes"]
            self.assertEqual(msgs[3]["content"], canonical({"submit": {"route": _best_route(obs_routes)}}))

    def test_immutability_and_deduplication_with_normalization(self):
        cand1 = _run_dispatch_candidate(
            self.seed_a,
            inspect_text='{\n  "action": { "type": "inspect" }\n}',
            submit_text_fn=lambda r: f'  {{"submit": {{"route": "\\u{ord(r):04x}"}}}}  ',
        )
        cand2 = _run_dispatch_candidate(self.seed_a)
        cand3 = _run_dispatch_candidate(
            self.seed_a,
            inspect_text='{"action": {"type": "inspect"}}',
            submit_text_fn=lambda r: f'{{"submit": {{"route": "{r}"}}}}',
        )
        snapshot = copy.deepcopy([cand1, cand2, cand3])

        rows, counts = select_demonstrations([cand1, cand2, cand3])
        self.assertEqual([cand1, cand2, cand3], snapshot)
        self.assertEqual(
            counts,
            {"verified": 3, "failed": 0, "redundant": 0, "duplicate": 2, "selected": 1},
        )
        self.assertEqual(rows[0]["messages"][1]["content"], canonical(INSPECT))
        self.assertEqual(
            rows[0]["messages"][3]["content"],
            canonical({"submit": {"route": "A"}}),
        )

        # Mutating returned rows must not affect original inputs.
        rows[0]["messages"][0]["content"] = "mutated"
        rows[0]["messages"].append({"role": "user", "content": "extra"})
        self.assertEqual(cand1, snapshot[0])

    def test_wrong_actions_and_non_optimal_routes_rejected(self):
        base = _run_dispatch_candidate(self.seed_counter)
        obs_routes = parse(base["messages"][2]["content"])["receipt"]["event"]["observation"]["routes"]
        best = _best_route(obs_routes)
        wrong = "B" if best == "A" else "A"

        bad_turn1_texts = [
            '{"action":{"type":"move"}}',
            '{"action":{"type":"inspect","extra":1}}',
            '{"action":{"type":"inspect"},"extra":1}',
            '{"submit":{"route":"A"}}',
            '```json\n{"action":{"type":"inspect"}}\n```',
            '{"action":{"type":"inspect"}} trailing',
            '{"action":{"type":"inspect"},"action":{"type":"inspect"}}',
            "inspect",
            "",
        ]
        for text in bad_turn1_texts:
            with self.subTest(bad_turn1=text):
                cand = copy.deepcopy(base)
                cand["messages"][1]["content"] = text
                with self.assertRaises(ValueError):
                    select_demonstrations([cand])

        bad_turn3_texts = [
            canonical({"submit": {"route": wrong}}),  # slower route (includes service_s counterexample)
            canonical(INSPECT),
            '{"submit":{"route":"C"}}',
            f'{{"submit":{{"route":"{best.lower()}"}}}}',
            f'{{"submit":{{"route":"{best}","extra":1}}}}',
            f'{{"submit":{{"choice":"{best}"}}}}',
            f'{{"submit":{{"route":"{best}"}},"extra":1}}',
            f'```json\n{{"submit":{{"route":"{best}"}}}}\n```',
            f'{{"submit":{{"route":"{best}"}},"submit":{{"route":"{best}"}}}}',
            "",
        ]
        for text in bad_turn3_texts:
            with self.subTest(bad_turn3=text):
                cand = copy.deepcopy(base)
                cand["messages"][3]["content"] = text
                with self.assertRaises(ValueError):
                    select_demonstrations([cand])

    def test_public_receipt_contract_validation(self):
        base = _run_dispatch_candidate(self.seed_a)
        valid_payload = parse(base["messages"][2]["content"])

        def mutate(fn):
            payload = copy.deepcopy(valid_payload)
            fn(payload)
            cand = copy.deepcopy(base)
            cand["messages"][2]["content"] = canonical(payload)
            return cand

        cases = [
            ("bare_receipt", lambda p: p.pop("remaining")),
            ("extra_top_key", lambda p: p.__setitem__("extra", 1)),
            ("wall_s_leak", lambda p: p["remaining"].__setitem__("wall_s", 599)),
            ("negative_remaining", lambda p: p["remaining"].__setitem__("actions", -1)),
            ("bool_remaining", lambda p: p["remaining"].__setitem__("reads", True)),
            ("float_remaining", lambda p: p["remaining"].__setitem__("time_s", 2.0)),
            ("ok_false", lambda p: p["receipt"].__setitem__("ok", False)),
            ("ok_int", lambda p: p["receipt"].__setitem__("ok", 1)),
            ("status_submitted", lambda p: p["receipt"].__setitem__("status", "submitted")),
            ("bad_id", lambda p: p["receipt"].__setitem__("id", "bad id!")),
            ("empty_id", lambda p: p["receipt"].__setitem__("id", "")),
            ("wrong_event_action", lambda p: p["receipt"]["event"]["action"].__setitem__("type", "wait")),
            ("cost_actions_2", lambda p: p["receipt"]["event"]["cost"].__setitem__("actions", 2)),
            ("cost_reads_0", lambda p: p["receipt"]["event"]["cost"].__setitem__("reads", 0)),
            ("cost_time_0", lambda p: p["receipt"]["event"]["cost"].__setitem__("time_s", 0)),
            ("cost_time_bool", lambda p: p["receipt"]["event"]["cost"].__setitem__("time_s", True)),
            ("cost_time_float", lambda p: p["receipt"]["event"]["cost"].__setitem__("time_s", 2.0)),
            ("extra_obs_key", lambda p: p["receipt"]["event"]["observation"].__setitem__("seed", 0)),
            ("missing_route_b", lambda p: p["receipt"]["event"]["observation"]["routes"].pop("B")),
            (
                "extra_route_c",
                lambda p: p["receipt"]["event"]["observation"]["routes"].__setitem__(
                    "C", {"wait_s": 1, "service_s": 1, "delay_s": 1}
                ),
            ),
            ("missing_delay", lambda p: p["receipt"]["event"]["observation"]["routes"]["A"].pop("delay_s")),
            ("extra_field", lambda p: p["receipt"]["event"]["observation"]["routes"]["A"].__setitem__("total_s", 1)),
            ("negative_duration", lambda p: p["receipt"]["event"]["observation"]["routes"]["A"].__setitem__("wait_s", -1)),
            ("bool_duration", lambda p: p["receipt"]["event"]["observation"]["routes"]["A"].__setitem__("wait_s", True)),
            ("float_duration", lambda p: p["receipt"]["event"]["observation"]["routes"]["A"].__setitem__("wait_s", 1.0)),
            (
                "tied_totals",
                lambda p: p["receipt"]["event"]["observation"]["routes"].update(
                    {
                        "A": {"wait_s": 10, "service_s": 5, "delay_s": 5},
                        "B": {"wait_s": 8, "service_s": 7, "delay_s": 5},
                    }
                ),
            ),
        ]
        for name, mutator in cases:
            with self.subTest(receipt_case=name):
                with self.assertRaises(ValueError):
                    select_demonstrations([mutate(mutator)])

        # Raw JSON errors in feedback content (non-JSON, NaN, duplicate key).
        for bad_raw in (
            "not json",
            '{"receipt": {}, "receipt": {}, "remaining": {}}',
            '{"receipt": NaN, "remaining": {}}',
        ):
            with self.subTest(bad_feedback_raw=bad_raw):
                cand = copy.deepcopy(base)
                cand["messages"][2]["content"] = bad_raw
                with self.assertRaises(ValueError):
                    select_demonstrations([cand])

    def test_illegal_structures_rejected(self):
        base = _run_dispatch_candidate(self.seed_a)

        # Invalid outer containers.
        for bad_candidates in (None, 123, "abc", b"abc", base):
            with self.subTest(bad_candidates=type(bad_candidates).__name__):
                with self.assertRaises(ValueError):
                    select_demonstrations(bad_candidates)

        # Invalid candidate records.
        bad_items = [
            "not a dict",
            {"scenario": "s1", "passed": True},
            {**base, "extra": 1},
            {**base, "scenario": ""},
            {**base, "scenario": "   "},
            {**base, "scenario": 123},
            {**base, "scenario": "bad\ud800"},
            {**base, "passed": 1},
            {**base, "passed": 0},
            {**base, "passed": "true"},
            {**base, "passed": None},
            {**base, "messages": "not a list"},
            {**base, "messages": []},
            {"scenario": "s1", "passed": False, "messages": []},
        ]
        for idx, item in enumerate(bad_items):
            with self.subTest(bad_item=idx):
                with self.assertRaises(ValueError):
                    select_demonstrations([item])

        # Invalid message structures and turn counts.
        bad_message_lists = [
            ["not a dict"],
            [{"role": "user"}],
            [{"role": "user", "content": "p", "extra": 1}],
            [{"role": "system", "content": "p"}, {"role": "assistant", "content": "{}"}],
            [{"role": "assistant", "content": "{}"}, {"role": "user", "content": "p"}],
            [{"role": "user", "content": "p"}, {"role": "user", "content": "p2"}],
            [{"role": "user", "content": "   "}, {"role": "assistant", "content": "{}"}],
            [{"role": "user", "content": 123}, {"role": "assistant", "content": "{}"}],
            [{"role": "user", "content": "p\ud800"}, {"role": "assistant", "content": "{}"}],
            # Passing trajectories cannot have 1 turn (2 messages) or odd message counts.
            base["messages"][:1],
            base["messages"][:2],
            base["messages"][:3],
            base["messages"] + [{"role": "user", "content": "extra feedback"}],
        ]
        for idx, msgs in enumerate(bad_message_lists):
            with self.subTest(bad_messages=idx):
                with self.assertRaises(ValueError):
                    select_demonstrations([{"scenario": "s1", "passed": True, "messages": msgs}])

        # Non-alternating or invalid messages inside a failed rollout also fail validation.
        with self.assertRaises(ValueError):
            select_demonstrations(
                [{"scenario": "s1", "passed": False, "messages": [{"role": "assistant", "content": "x"}]}]
            )

        # A valid 1-message failed rollout (prompt only, no reply) counts cleanly as failed.
        rows, counts = select_demonstrations(
            [{"scenario": "s1", "passed": False, "messages": [base["messages"][0]]}]
        )
        self.assertEqual(rows, [])
        self.assertEqual(counts, {"verified": 1, "failed": 1, "redundant": 0, "duplicate": 0, "selected": 0})

    def test_conflicting_scenarios_and_cross_scenario_observation_reuse(self):
        cand_a = _run_dispatch_candidate(self.seed_a, scenario="scenario-1")
        cand_b_same_name = _run_dispatch_candidate(self.seed_b, scenario="scenario-1")

        # Same scenario with different observations (different winner).
        with self.assertRaisesRegex(ValueError, "conflicting"):
            select_demonstrations([cand_a, cand_b_same_name])

        # Same scenario with different observations (even when winner is the same).
        alt_same_winner = copy.deepcopy(cand_a)
        alt_payload = parse(alt_same_winner["messages"][2]["content"])
        alt_payload["receipt"]["event"]["observation"]["routes"]["B"]["delay_s"] += 5
        alt_same_winner["messages"][2]["content"] = canonical(alt_payload)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            select_demonstrations([cand_a, alt_same_winner])

        # Same scenario with different prompt language (en vs zh).
        cand_a_zh = _run_dispatch_candidate(self.seed_a, scenario="scenario-1", lang="zh")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            select_demonstrations([cand_a, cand_a_zh])

        # Same scenario with different remaining budget or receipt id.
        diff_remaining = copy.deepcopy(cand_a)
        rem_payload = parse(diff_remaining["messages"][2]["content"])
        rem_payload["remaining"]["actions"] = 0
        diff_remaining["messages"][2]["content"] = canonical(rem_payload)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            select_demonstrations([cand_a, diff_remaining])

        diff_id = copy.deepcopy(cand_a)
        id_payload = parse(diff_id["messages"][2]["content"])
        id_payload["receipt"]["id"] = "turn.99"
        diff_id["messages"][2]["content"] = canonical(id_payload)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            select_demonstrations([cand_a, diff_id])

        # Different scenarios reusing the exact same observation must raise.
        cand_a_renamed = _run_dispatch_candidate(self.seed_a, scenario="scenario-2")
        with self.assertRaisesRegex(ValueError, "reuse the same observation"):
            select_demonstrations([cand_a, cand_a_renamed])

        # Different scenarios reusing the same observation with different prompt language must also raise.
        cand_a_renamed_zh = _run_dispatch_candidate(self.seed_a, scenario="scenario-2", lang="zh")
        with self.assertRaisesRegex(ValueError, "reuse the same observation"):
            select_demonstrations([cand_a, cand_a_renamed_zh])

        # Merely reversing A/B labels cannot create another training sample.
        swapped = copy.deepcopy(cand_a)
        swapped["scenario"] = "scenario-swapped"
        swapped_payload = parse(swapped["messages"][2]["content"])
        routes = swapped_payload["receipt"]["event"]["observation"]["routes"]
        routes["A"], routes["B"] = routes["B"], routes["A"]
        swapped["messages"][2]["content"] = canonical(swapped_payload)
        swapped["messages"][3]["content"] = canonical({"submit": {"route": _best_route(routes)}})
        with self.assertRaisesRegex(ValueError, "reuse the same observation"):
            select_demonstrations([cand_a, swapped])

    def test_pure_stdlib_implementation(self):
        tree = ast.parse(SELECTION_PATH.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "selection.py must not use relative imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        self.assertTrue(imported <= sys.stdlib_module_names, f"non-stdlib imports: {imported}")

        # Verify standalone loading under -S pulls in no labdojo or third-party packages.
        code = (
            "import importlib.util, sys; "
            f"spec = importlib.util.spec_from_file_location('selection_standalone', {json.dumps(str(SELECTION_PATH))}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "rows, counts = mod.select_demonstrations([]); "
            "assert rows == [] and counts['verified'] == 0; "
            "assert not {'labdojo', 'torch', 'verl', 'ray', 'numpy'} & set(sys.modules)"
        )
        subprocess.run([sys.executable, "-B", "-S", "-c", code], check=True)


if __name__ == "__main__":
    unittest.main()
