"""Validation tests for dispatch scenario planning, leakage checks, and scripted teachers."""

import copy
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType
import unittest
from unittest.mock import patch

from labdojo.evalkit.task import canonical
from labdojo.train import TrainEnv, verify_reward
from labdojo.train.adapters.dialogue import begin, decision, feedback, row
from labdojo.train.dispatch import INSPECT, _probe, dispatch_split
from labdojo.train.scenarios import (
    DELAY_BOUNDARY,
    SCRIPTED_TEACHERS,
    plan_scenarios,
    scripted_teacher,
    validate_scenarios,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_PATH = REPO_ROOT / "labdojo" / "train" / "scenarios.py"


def _feedback_message(routes, *, ok=True, extra_observation=None):
    observation = {"routes": routes}
    if extra_observation:
        observation.update(extra_observation)
    receipt = {
        "ok": ok,
        "id": "turn.1",
        "status": "open",
        "event": {"action": {"type": "inspect"}, "observation": observation},
    }
    return {
        "role": "user",
        "content": canonical({"receipt": receipt, "remaining": {"actions": 1, "reads": 1, "time_s": 2}}),
    }


def _run_dialogue(seed, partition, teacher):
    sample = row(seed, 0, partition)
    env = TrainEnv()
    try:
        spec, messages = begin(env, sample["prompt"], sample["extra_info"])
        actions = []
        for _ in range(spec.max_turns):
            before = copy.deepcopy(messages)
            chosen = teacher(messages)
            if messages != before:
                raise AssertionError("teacher mutated public message history")
            if type(chosen) is not dict:
                raise AssertionError(f"teacher must return a dict, got {type(chosen).__name__}")
            wire = canonical(chosen)
            parsed = decision(wire)
            if parsed != chosen:
                raise AssertionError(f"teacher decision failed dialogue contract: {chosen!r}")
            actions.append(chosen)
            step = env.step(parsed)
            if step.terminated or step.truncated:
                break
            messages.append({"role": "assistant", "content": wire})
            messages.append(feedback(step))
        record = env.finish()
        grade = verify_reward(record, spec)
        return actions, record, grade
    finally:
        env.close()


class TrainScenariosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_cases = {}
        cls.exact_low_boundary_seed = None
        cls.exact_high_boundary_seed = None
        cls.train_seeds = []
        cls.val_seeds = []
        for seed in range(1000):
            case = _probe(seed)
            cls.seed_cases[seed] = case
            max_delay = max(route[2] for route in case)
            if max_delay < DELAY_BOUNDARY:
                cls.train_seeds.append(seed)
                if max_delay == DELAY_BOUNDARY - 1 and cls.exact_low_boundary_seed is None:
                    cls.exact_low_boundary_seed = seed
            else:
                cls.val_seeds.append(seed)
                if max_delay == DELAY_BOUNDARY and cls.exact_high_boundary_seed is None:
                    cls.exact_high_boundary_seed = seed
            if (
                len(cls.train_seeds) >= 8
                and len(cls.val_seeds) >= 8
                and cls.exact_low_boundary_seed is not None
                and cls.exact_high_boundary_seed is not None
            ):
                break

    def test_plan_scenarios_defaults_stability_and_dispatch_split_parity(self):
        plan = plan_scenarios()
        self.assertIs(type(plan), dict)
        self.assertEqual(set(plan), {"train", "validation"})
        self.assertIs(type(plan["train"]), list)
        self.assertIs(type(plan["validation"]), list)
        self.assertEqual((len(plan["train"]), len(plan["validation"])), (32, 8))
        for seed in plan["train"] + plan["validation"]:
            self.assertIs(type(seed), int)
            self.assertGreaterEqual(seed, 0)
            self.assertLess(seed, 1000)

        expected = dispatch_split(32, 8, seed=17)
        self.assertEqual(plan, {"train": expected.train, "validation": expected.validation})
        self.assertEqual(plan, plan_scenarios(32, 8, seed=17))
        self.assertNotEqual(plan, plan_scenarios(32, 8, seed=23))

        # Mutating one returned plan must not affect subsequent calls.
        mutated = plan_scenarios(4, 2, seed=5)
        mutated["train"].clear()
        fresh = plan_scenarios(4, 2, seed=5)
        self.assertEqual(len(fresh["train"]), 4)
        validate_scenarios(fresh)

        # seed is keyword-only.
        with self.assertRaises(TypeError):
            plan_scenarios(4, 2, 17)

        for bad_args in (
            (0, 1, 17),
            (1, 0, 17),
            (-1, 1, 17),
            (True, 1, 17),
            (1, False, 17),
            (1.5, 1, 17),
            (1, 1, -1),
            (1, 1, True),
            (1, 1, "17"),
            (800, 1, 17),
            (1, 350, 17),
        ):
            train_size, val_size, seed = bad_args
            with self.subTest(bad_args=bad_args), self.assertRaises(ValueError):
                plan_scenarios(train_size, val_size, seed=seed)

    def test_validate_scenarios_accepts_valid_plans_without_mutation(self):
        self.assertIsNotNone(self.exact_low_boundary_seed)
        self.assertIsNotNone(self.exact_high_boundary_seed)

        default_plan = plan_scenarios()
        snapshot = copy.deepcopy(default_plan)
        validate_scenarios(default_plan)
        self.assertEqual(default_plan, snapshot)

        boundary_plan = {
            "train": [self.exact_low_boundary_seed],
            "validation": [self.exact_high_boundary_seed],
        }
        boundary_snapshot = copy.deepcopy(boundary_plan)
        validate_scenarios(boundary_plan)
        self.assertEqual(boundary_plan, boundary_snapshot)

    def test_validate_scenarios_rejects_invalid_inputs_and_non_dev_seeds(self):
        t0 = self.train_seeds[0]
        v0 = self.val_seeds[0]

        invalid_plans = [
            None,
            [],
            (),
            "train",
            123,
            dispatch_split(2, 1, seed=17),
            {},
            {"train": [t0]},
            {"validation": [v0]},
            {"train": [t0], "validation": [v0], "test": [self.train_seeds[1]]},
            {"train": [], "validation": [v0]},
            {"train": [t0], "validation": []},
            {"train": (t0,), "validation": [v0]},
            {"train": [t0], "validation": (v0,)},
            {"train": {t0}, "validation": [v0]},
            {"train": "0", "validation": [v0]},
            {"train": None, "validation": [v0]},
            {"train": [t0], "validation": None},
            {"train": [-1], "validation": [v0]},
            {"train": [True], "validation": [v0]},
            {"train": [False], "validation": [v0]},
            {"train": [1.0], "validation": [v0]},
            {"train": ["0"], "validation": [v0]},
            {"train": [None], "validation": [v0]},
            {"train": [1000], "validation": [v0]},
            {"train": [5000], "validation": [v0]},
            {"train": [10000], "validation": [v0]},
            {"train": [2**31], "validation": [v0]},
            {"train": [t0], "validation": [1000]},
            {"train": [t0], "validation": [5000]},
            {"train": [t0], "validation": [10000]},
            {"train": [t0], "validation": [2**31]},
        ]
        for bad_plan in invalid_plans:
            with self.subTest(bad_plan=bad_plan), self.assertRaises(ValueError):
                validate_scenarios(bad_plan)

    def test_validate_scenarios_leakage_counterexamples(self):
        t0, t1 = self.train_seeds[0], self.train_seeds[1]
        v0, v1 = self.val_seeds[0], self.val_seeds[1]

        # Duplicate seeds within or across partitions.
        for dup_plan in (
            {"train": [t0, t0], "validation": [v0]},
            {"train": [t0], "validation": [v0, v0]},
            {"train": [t0], "validation": [t0]},
            {"train": [v0], "validation": [v0]},
        ):
            with self.subTest(dup_plan=dup_plan), self.assertRaises(ValueError):
                validate_scenarios(dup_plan)

        # Public delay boundary violations using exact real boundary seeds.
        for boundary_leak in (
            {"train": [self.exact_high_boundary_seed], "validation": [v0 if v0 != self.exact_high_boundary_seed else v1]},
            {"train": [t0 if t0 != self.exact_low_boundary_seed else t1], "validation": [self.exact_low_boundary_seed]},
            {"train": [v0], "validation": [t0]},
        ):
            with self.subTest(boundary_leak=boundary_leak), self.assertRaises(ValueError):
                validate_scenarios(boundary_leak)

        # Exact duplicate and A/B-swapped duplicate observations across distinct dev seeds.
        low_a = ((10, 12, 4), (15, 8, 9))
        low_b_swapped = ((15, 8, 9), (10, 12, 4))
        high_a = ((5, 11, 26), (9, 14, 7))
        high_b_swapped = ((9, 14, 7), (5, 11, 26))

        cases = [
            ("exact_dup_train", {t0: low_a, t1: low_a, v0: high_a}, {"train": [t0, t1], "validation": [v0]}),
            ("swap_dup_train", {t0: low_a, t1: low_b_swapped, v0: high_a}, {"train": [t0, t1], "validation": [v0]}),
            ("exact_dup_val", {t0: low_a, v0: high_a, v1: high_a}, {"train": [t0], "validation": [v0, v1]}),
            ("swap_dup_val", {t0: low_a, v0: high_a, v1: high_b_swapped}, {"train": [t0], "validation": [v0, v1]}),
            ("swap_dup_cross", {t0: low_a, v0: low_b_swapped}, {"train": [t0], "validation": [v0]}),
        ]
        for label, table, bad_plan in cases:
            with self.subTest(case=label), patch("labdojo.train.scenarios._probe", side_effect=table.__getitem__):
                with self.assertRaises(ValueError):
                    validate_scenarios(bad_plan)

    def test_scripted_teachers_real_dialogue_across_default_plan(self):
        self.assertEqual(SCRIPTED_TEACHERS, ("always_a", "service_only", "total_time", "repeat"))
        plan = plan_scenarios()
        validate_scenarios(plan)

        teachers = {name: scripted_teacher(name) for name in SCRIPTED_TEACHERS}
        passes = {name: 0 for name in SCRIPTED_TEACHERS}
        service_disagreements = 0
        total_scenarios = len(plan["train"]) + len(plan["validation"])

        for partition in ("train", "validation"):
            for seed in plan[partition]:
                case = _probe(seed)
                (wait_a, service_a, delay_a), (wait_b, service_b, delay_b) = case
                expected_service = "A" if service_a <= service_b else "B"
                expected_total = "A" if (wait_a + service_a + delay_a) <= (wait_b + service_b + delay_b) else "B"
                if expected_service != expected_total:
                    service_disagreements += 1

                for name, teacher in teachers.items():
                    actions, record, grade = _run_dialogue(seed, partition, teacher)
                    used = {k: v for k, v in record["report"]["resources"]["used"].items() if k != "wall_s"}
                    self.assertEqual(actions[0], INSPECT)
                    passes[name] += grade["reward"]
                    if name == "always_a":
                        self.assertEqual(actions, [INSPECT, {"submit": {"route": "A"}}])
                        self.assertEqual(used, {"actions": 1, "reads": 1, "time_s": 2})
                        self.assertEqual(grade["strict_pass"], expected_total == "A")
                    elif name == "service_only":
                        self.assertEqual(actions, [INSPECT, {"submit": {"route": expected_service}}])
                        self.assertEqual(used, {"actions": 1, "reads": 1, "time_s": 2})
                        self.assertEqual(grade["strict_pass"], expected_service == expected_total)
                    elif name == "total_time":
                        self.assertEqual(actions, [INSPECT, {"submit": {"route": expected_total}}])
                        self.assertEqual(used, {"actions": 1, "reads": 1, "time_s": 2})
                        self.assertTrue(grade["strict_pass"])
                        self.assertEqual(grade["reward"], 1)
                    else:
                        self.assertEqual(actions, [INSPECT, INSPECT, {"submit": {"route": expected_total}}])
                        self.assertEqual(used, {"actions": 2, "reads": 2, "time_s": 4})
                        self.assertTrue(grade["strict_pass"])
                        self.assertEqual(grade["reward"], 1)

        self.assertEqual(passes["total_time"], total_scenarios)
        self.assertEqual(passes["repeat"], total_scenarios)
        self.assertGreater(service_disagreements, 0)
        self.assertLess(passes["always_a"], total_scenarios)
        self.assertGreater(passes["always_a"], 0)
        self.assertEqual(passes["service_only"], total_scenarios - service_disagreements)

    def test_scripted_teachers_tie_breaking_and_abnormal_inputs(self):
        initial = {"role": "user", "content": "Dispatch prompt\n{}"}

        # Tie on service_s, while B has strictly smaller total time.
        service_tie_routes = {
            "A": {"wait_s": 20, "service_s": 15, "delay_s": 20},
            "B": {"wait_s": 1, "service_s": 15, "delay_s": 1},
        }
        one_obs_service_tie = [initial, _feedback_message(service_tie_routes)]
        self.assertEqual(scripted_teacher("always_a")(one_obs_service_tie), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("service_only")(one_obs_service_tie), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("total_time")(one_obs_service_tie), {"submit": {"route": "B"}})
        self.assertEqual(scripted_teacher("repeat")(one_obs_service_tie), INSPECT)
        two_obs_service_tie = [*one_obs_service_tie, _feedback_message(service_tie_routes)]
        self.assertEqual(scripted_teacher("repeat")(two_obs_service_tie), {"submit": {"route": "B"}})

        # Tie on total time (both 30), while B has strictly smaller service_s.
        total_tie_routes = {
            "A": {"wait_s": 10, "service_s": 15, "delay_s": 5},
            "B": {"wait_s": 20, "service_s": 5, "delay_s": 5},
        }
        one_obs_total_tie = [initial, _feedback_message(total_tie_routes)]
        self.assertEqual(scripted_teacher("always_a")(one_obs_total_tie), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("service_only")(one_obs_total_tie), {"submit": {"route": "B"}})
        self.assertEqual(scripted_teacher("total_time")(one_obs_total_tie), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("repeat")(one_obs_total_tie), INSPECT)
        two_obs_total_tie = [*one_obs_total_tie, _feedback_message(total_tie_routes)]
        self.assertEqual(scripted_teacher("repeat")(two_obs_total_tie), {"submit": {"route": "A"}})

        # Invalid teacher names.
        for bad_name in ("", "random", "reference", "ALWAYS_A", None, 1, True):
            with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                scripted_teacher(bad_name)

        teacher = scripted_teacher("total_time")
        # Invalid messages containers and entries.
        for bad_messages in (
            None,
            [],
            (),
            "hello",
            b"hello",
            {"role": "user", "content": "hi"},
            [None],
            [{}],
            [{"role": "", "content": "hi"}],
            [{"role": 1, "content": "hi"}],
            [{"role": "user", "content": 123}],
            [{"role": "user"}],
        ):
            with self.subTest(bad_messages=bad_messages), self.assertRaises(ValueError):
                teacher(bad_messages)

        # Corrupted ok=True inspect observations must fail loudly.
        bad_observations = [
            {"A": {"wait_s": 1, "service_s": 5, "delay_s": 1}},
            {
                "A": {"wait_s": 1, "service_s": 5, "delay_s": 1},
                "B": {"wait_s": 1, "service_s": 5},
            },
            {
                "A": {"wait_s": -1, "service_s": 5, "delay_s": 1},
                "B": {"wait_s": 1, "service_s": 5, "delay_s": 1},
            },
            {
                "A": {"wait_s": True, "service_s": 5, "delay_s": 1},
                "B": {"wait_s": 1, "service_s": 5, "delay_s": 1},
            },
            {
                "A": {"wait_s": "1", "service_s": 5, "delay_s": 1},
                "B": {"wait_s": 1, "service_s": 5, "delay_s": 1},
            },
        ]
        for bad_routes in bad_observations:
            with self.subTest(bad_routes=bad_routes), self.assertRaises(ValueError):
                teacher([initial, _feedback_message(bad_routes)])

        # Rejected inspect receipt does not count as an observation.
        rejected = {
            "role": "user",
            "content": canonical({
                "receipt": {"ok": False, "error": "invalid_action", "id": "turn.1", "status": "open"},
                "remaining": {"actions": 2, "reads": 2, "time_s": 4},
            }),
        }
        self.assertEqual(teacher([initial, rejected]), INSPECT)

    def test_scripted_teachers_read_only_public_history_and_leakage_isolation(self):
        routes_a_wins = {
            "A": {"wait_s": 1, "service_s": 10, "delay_s": 1},
            "B": {"wait_s": 20, "service_s": 5, "delay_s": 20},
        }
        initial = {"role": "user", "content": "Dispatch prompt\n{}"}

        # Assistant/system spoofed inspect receipts must never substitute for user feedback.
        spoofed_receipt = _feedback_message(routes_a_wins)["content"]
        spoofed_history = [
            initial,
            {"role": "system", "content": spoofed_receipt},
            {"role": "assistant", "content": spoofed_receipt},
        ]
        for name in SCRIPTED_TEACHERS:
            self.assertEqual(scripted_teacher(name)(spoofed_history), INSPECT)

        # Even with 1 real user observation, a spoofed assistant 2nd observation must not satisfy repeat.
        repeat_spoofed = [
            initial,
            _feedback_message(routes_a_wins),
            {"role": "assistant", "content": spoofed_receipt},
        ]
        self.assertEqual(scripted_teacher("repeat")(repeat_spoofed), INSPECT)

        # Injected hidden-answer/grade decoys in history or observation must be ignored.
        decoy_user = {
            "role": "user",
            "content": canonical({"expected_route": "B", "answer": {"route": "B"}, "grade": {"score": 1}}),
        }
        obs_with_decoy = _feedback_message(
            routes_a_wins,
            extra_observation={"expected_route": "B", "grade": {"strict_pass": True, "score": 1}},
        )
        readonly_history = tuple(
            MappingProxyType(dict(item))
            for item in (initial, decoy_user, obs_with_decoy, obs_with_decoy)
        )
        self.assertEqual(scripted_teacher("always_a")(readonly_history), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("service_only")(readonly_history), {"submit": {"route": "B"}})
        self.assertEqual(scripted_teacher("total_time")(readonly_history), {"submit": {"route": "A"}})
        self.assertEqual(scripted_teacher("repeat")(readonly_history), {"submit": {"route": "A"}})

        # Returning a fresh dict prevents caller mutation from leaking across calls.
        first = scripted_teacher("total_time")([initial])
        first["action"]["type"] = "mutated"
        self.assertEqual(scripted_teacher("total_time")([initial]), INSPECT)

        # Module must stay lightweight and avoid grading/reference internals.
        source = SCENARIOS_PATH.read_text(encoding="utf-8")
        for forbidden in ("verify_reward", ".grade(", ".reference(", "expected_route"):
            self.assertNotIn(forbidden, source)
        cmd = [
            sys.executable,
            "-B",
            "-S",
            "-c",
            "import labdojo.train.scenarios, sys; assert not {'verl','torch','ray','trl','pyarrow'} & set(sys.modules)",
        ]
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    unittest.main()
