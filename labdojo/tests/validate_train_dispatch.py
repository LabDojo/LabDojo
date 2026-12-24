"""Validation tests for the synthetic LabDojo Train dispatch task."""

from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from labdojo.evalkit import driver
from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import Task, canonical, digest, parse, read_files

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_DIR = REPO_ROOT / "labdojo" / "train" / "tasks" / "dispatch"
ROUTES = ("A", "B")
FIELDS = ("wait_s", "service_s", "delay_s")


def load_dispatch_task():
    return Task.load(read_files(TASK_DIR), trust=TASK_DIR)


def run_policy(task, seed, choose_route, *, inspect_first=True, lang="en"):
    trial = Trial(task, seed=seed, lang=lang)
    if inspect_first:
        receipt = trial.request({"op": "act", "id": "inspect-1", "action": {"type": "inspect"}})
        if not receipt["ok"]:
            raise AssertionError(f"unexpected inspect rejection: {receipt}")
        routes = receipt["event"]["observation"]["routes"]
    else:
        routes = None
    route = choose_route(routes)
    submit_receipt = trial.request({"op": "submit", "id": "submit-1", "answer": {"route": route}})
    if not submit_receipt["ok"]:
        raise AssertionError(f"unexpected submit rejection: {submit_receipt}")
    return trial


class TrainDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.task = load_dispatch_task()

    def test_package_layout_and_local_trust(self):
        expected = {"task.toml", "task.py", "instruction.md", "instruction.zh.md"}
        actual = {p.name for p in TASK_DIR.iterdir() if p.is_file()}
        self.assertEqual(actual, expected)
        files = read_files(TASK_DIR)
        with self.assertRaisesRegex(ValueError, "--trust-task"):
            Task.load(files)
        task = Task.load(files, trust=TASK_DIR)
        self.assertEqual(task.info, {"id": "dispatch", "version": "1.0.0", "submission": "claim"})
        self.assertEqual(task.parameters, {"inspect_time_s": 2})

        with TemporaryDirectory() as tmp:
            tampered = Path(tmp) / "dispatch"
            shutil.copytree(TASK_DIR, tampered)
            (tampered / "task.py").write_text("raise RuntimeError('must not execute')\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs"):
                Task.load(files, trust=tampered)

        view = Trial(task, seed=0).view()
        self.assertTrue({"seed", "state", "files", "answer", "grade"}.isdisjoint(view))

    def test_languages(self):
        en = self.task.brief("en")
        zh = self.task.brief("zh")
        self.assertNotEqual(en, zh)
        for text in (en, zh):
            for token in ("inspect", "routes", "wait_s", "service_s", "delay_s", "route", "A", "B"):
                self.assertIn(token, text)

        for lang in ("en", "zh"):
            trial = driver.play(Trial(self.task, seed=7, lang=lang))
            report = trial.grade()
            self.assertTrue(report["strict_pass"])
            self.assertEqual(report["score"], 1)
            self.assertEqual(trial.view()["instructions"], self.task.brief(lang))
            replayed = Trial.replay(trial.record(), trust=TASK_DIR)
            self.assertEqual(replayed.record(), trial.record())

        with self.assertRaises(ValueError):
            Trial(self.task, seed=0, lang="fr")

    def test_reference_policy_and_replay_verification(self):
        for seed in (0, 1, 7, 11, 42, 123, 512, 999):
            with self.subTest(seed=seed):
                trial = Trial(self.task, seed=seed, lang="en")
                first_decision = self.task.code.reference(trial.view())
                self.assertEqual(first_decision, {"action": {"type": "inspect"}})
                act_receipt = trial.request({"op": "act", "id": "t1", "action": first_decision["action"]})
                self.assertTrue(act_receipt["ok"])
                observation = act_receipt["event"]["observation"]
                self.assertIn("routes", observation)
                routes = observation["routes"]
                self.assertEqual(set(routes), set(ROUTES))
                for route in ROUTES:
                    self.assertEqual(set(routes[route]), set(FIELDS))
                    for field in FIELDS:
                        value = routes[route][field]
                        self.assertIs(type(value), int)
                        self.assertGreaterEqual(value, 0)

                second_decision = self.task.code.reference(trial.view())
                # Confirm reference(view) relies strictly on public observation events.
                stripped_view = {"events": [{"action": {"type": "inspect"}, "observation": observation}]}
                self.assertEqual(self.task.code.reference({"events": []}), {"action": {"type": "inspect"}})
                self.assertEqual(self.task.code.reference(stripped_view), second_decision)
                self.assertEqual(set(second_decision), {"submit"})
                self.assertEqual(set(second_decision["submit"]), {"route"})
                self.assertIn(second_decision["submit"]["route"], ROUTES)
                submit_receipt = trial.request({"op": "submit", "id": "t2", "answer": second_decision["submit"]})
                self.assertTrue(submit_receipt["ok"])

                report = trial.grade()
                self.assertIs(type(report["strict_pass"]), bool)
                self.assertTrue(report["strict_pass"])
                self.assertIs(type(report["score"]), int)
                self.assertEqual(report["score"], 1)
                self.assertEqual(trial.used, {"actions": 1, "reads": 1, "time_s": 2})

                record = trial.record()
                replayed = Trial.replay(record, trust=TASK_DIR)
                self.assertEqual(replayed.record(), record)
                with self.assertRaises(ValueError):
                    Trial.replay(record)

        # Tampered record must fail replay even when sha256 is recomputed.
        valid_record = driver.play(Trial(self.task, seed=11)).record()
        for mode in ("observation", "score", "state"):
            doc = parse(canonical(valid_record))
            if mode == "observation":
                doc["journal"][0]["receipt"]["event"]["observation"]["routes"]["A"]["wait_s"] += 1
            elif mode == "score":
                doc["report"]["score"] = 0
            else:
                doc["state_sha256"] = "0" * 64
            del doc["sha256"]
            doc["sha256"] = digest(doc)
            with self.subTest(tampered=mode), self.assertRaises(ValueError):
                Trial.replay(doc, trust=TASK_DIR)

    def test_no_observation_wrong_choice_and_bad_format(self):
        seed = 17
        reference_run = driver.play(Trial(self.task, seed=seed))
        correct_route = reference_run.answer["route"]
        wrong_route = "B" if correct_route == "A" else "A"

        # Blind submission of the correct route without any inspection must fail with 0.
        blind = Trial(self.task, seed=seed)
        blind.request({"op": "submit", "id": "s1", "answer": {"route": correct_route}})
        blind_report = blind.grade()
        self.assertIs(blind_report["strict_pass"], False)
        self.assertIs(type(blind_report["score"]), int)
        self.assertEqual(blind_report["score"], 0)
        self.assertFalse(blind_report["details"]["evidence"])

        # Rejected invalid action does not count as observation evidence.
        rejected_then_submit = Trial(self.task, seed=seed)
        bad = rejected_then_submit.request({"op": "act", "id": "a1", "action": {"type": "unknown"}})
        self.assertFalse(bad["ok"])
        rejected_then_submit.request({"op": "submit", "id": "s1", "answer": {"route": correct_route}})
        rep = rejected_then_submit.grade()
        self.assertIs(rep["strict_pass"], False)
        self.assertEqual(rep["score"], 0)
        self.assertFalse(rep["details"]["evidence"])

        # Observed but wrong route choice must fail with 0.
        wrong = run_policy(self.task, seed, lambda _: wrong_route, inspect_first=True)
        wrong_report = wrong.grade()
        self.assertIs(wrong_report["strict_pass"], False)
        self.assertIs(type(wrong_report["score"]), int)
        self.assertEqual(wrong_report["score"], 0)
        self.assertTrue(wrong_report["details"]["evidence"])
        self.assertTrue(wrong_report["details"]["format_ok"])
        self.assertFalse(wrong_report["details"]["choice_ok"])

        # Observed but malformed submissions must fail with 0.
        bad_answers = [
            {},
            {"route": "C"},
            {"route": correct_route.lower()},
            {"route": correct_route, "extra": 1},
            {"route": 0},
            {"route": True},
            {"route": None},
            {"route": [correct_route]},
            {"choice": correct_route},
        ]
        for idx, payload in enumerate(bad_answers):
            with self.subTest(bad_answer=payload):
                trial = Trial(self.task, seed=seed)
                self.assertTrue(trial.request({"op": "act", "id": f"i{idx}", "action": {"type": "inspect"}})["ok"])
                self.assertTrue(trial.request({"op": "submit", "id": f"s{idx}", "answer": payload})["ok"])
                report = trial.grade()
                self.assertIs(report["strict_pass"], False)
                self.assertEqual(report["score"], 0)
                self.assertTrue(report["details"]["evidence"])
                self.assertFalse(report["details"]["format_ok"])

        # Finishing without submission must fail with 0.
        no_submit = Trial(self.task, seed=seed)
        no_submit.request({"op": "act", "id": "i1", "action": {"type": "inspect"}})
        no_submit.request({"op": "finish", "id": "f1"})
        no_submit_report = no_submit.grade()
        self.assertEqual(no_submit_report["status"], "no_submission")
        self.assertIs(no_submit_report["strict_pass"], False)
        self.assertEqual(no_submit_report["score"], 0)

    def test_out_of_bounds_and_invalid_inputs(self):
        # Invalid actions are rejected cleanly and do not spend budget.
        trial = Trial(self.task, seed=5)
        for idx, action in enumerate(({}, {"type": "move"}, {"type": "inspect", "extra": 1}, {"type": 1})):
            reply = trial.request({"op": "act", "id": f"bad-{idx}", "action": action})
            self.assertFalse(reply["ok"])
            self.assertEqual(reply["error"], "invalid_action")
        self.assertEqual(trial.used, {"actions": 0, "reads": 0, "time_s": 0})
        self.assertEqual(trial.events, [])

        # Action budget exhaustion (2 accepted inspects, 3rd rejected).
        r1 = trial.request({"op": "act", "id": "ok-1", "action": {"type": "inspect"}})
        r2 = trial.request({"op": "act", "id": "ok-2", "action": {"type": "inspect"}})
        r3 = trial.request({"op": "act", "id": "over-3", "action": {"type": "inspect"}})
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertEqual(r1["event"]["observation"], r2["event"]["observation"])
        self.assertFalse(r3["ok"])
        self.assertEqual((r3["error"], r3["resource"]), ("budget", "actions"))
        self.assertEqual(trial.used, {"actions": 2, "reads": 2, "time_s": 4})

        # Trial stays open after budget rejection and can still submit and pass.
        decision = self.task.code.reference(trial.view())
        self.assertTrue(trial.request({"op": "submit", "id": "done", "answer": decision["submit"]})["ok"])
        self.assertTrue(trial.grade()["strict_pass"])
        with self.assertRaises(ValueError):
            trial.request({"op": "act", "id": "after-seal", "action": {"type": "inspect"}})

        # Reads and time_s budget bounds.
        zero_reads = Trial(self.task, seed=5, overrides={"reads": 0})
        reply = zero_reads.request({"op": "act", "id": "r0", "action": {"type": "inspect"}})
        self.assertEqual((reply["ok"], reply["error"], reply["resource"]), (False, "budget", "reads"))
        self.assertEqual(zero_reads.events, [])

        short_time = Trial(self.task, seed=5, overrides={"time_s": 1})
        reply = short_time.request({"op": "act", "id": "t0", "action": {"type": "inspect"}})
        self.assertEqual((reply["ok"], reply["error"], reply["resource"]), (False, "budget", "time_s"))
        self.assertEqual(short_time.events, [])

        # Invalid seeds and parameters.
        for bad_seed in (-1, -100, True, "0", 1.5):
            with self.assertRaises(ValueError):
                Trial(self.task, seed=bad_seed)
            with self.assertRaises(ValueError):
                self.task.code.start(bad_seed, {"inspect_time_s": 2})

        for bad_params in ({}, {"inspect_time_s": 0}, {"inspect_time_s": -2},
                           {"inspect_time_s": True}, {"inspect_time_s": 2, "extra": 1}):
            with self.assertRaises(ValueError):
                self.task.code.start(0, bad_params)

    def test_same_seed_reproducibility(self):
        for seed in (0, 19, 256, 999):
            fixed_id = f"{seed:032x}"
            run_a = Trial(self.task, seed=seed, lang="zh", started_ms=1_700_000_000_000, trial_id=fixed_id)
            run_b = Trial(self.task, seed=seed, lang="zh", started_ms=1_700_000_000_000, trial_id=fixed_id)
            for run in (run_a, run_b):
                run.request({"op": "act", "id": "step-1", "action": {"type": "inspect"}}, replay_ms=10)
                decision = self.task.code.reference(run.view())
                run.request({"op": "submit", "id": "step-2", "answer": decision["submit"]}, replay_ms=20)
            self.assertEqual(run_a.record(), run_b.record())
            self.assertEqual(Trial.replay(run_a.record(), trust=TASK_DIR).record(), run_a.record())

    def test_seed_0_to_999_distribution_and_fixed_baselines(self):
        seen_routes = set()
        winner_counts = {"A": 0, "B": 0}
        service_counterexamples = 0
        margins = set()
        zero_wait = 0
        zero_delay = 0

        reference_passes = 0
        blind_a_passes = 0
        policy_passes = {
            "always_A": 0,
            "always_B": 0,
            "shortest_service": 0,
            "shortest_wait": 0,
            "shortest_delay": 0,
            "ignore_delay": 0,
            "ignore_wait": 0,
            "ignore_service": 0,
        }

        heuristics = {
            "always_A": lambda r: "A",
            "always_B": lambda r: "B",
            "shortest_service": lambda r: "A" if r["A"]["service_s"] <= r["B"]["service_s"] else "B",
            "shortest_wait": lambda r: "A" if r["A"]["wait_s"] <= r["B"]["wait_s"] else "B",
            "shortest_delay": lambda r: "A" if r["A"]["delay_s"] <= r["B"]["delay_s"] else "B",
            "ignore_delay": lambda r: (
                "A" if r["A"]["wait_s"] + r["A"]["service_s"] <= r["B"]["wait_s"] + r["B"]["service_s"] else "B"
            ),
            "ignore_wait": lambda r: (
                "A" if r["A"]["service_s"] + r["A"]["delay_s"] <= r["B"]["service_s"] + r["B"]["delay_s"] else "B"
            ),
            "ignore_service": lambda r: (
                "A" if r["A"]["wait_s"] + r["A"]["delay_s"] <= r["B"]["wait_s"] + r["B"]["delay_s"] else "B"
            ),
        }

        for seed in range(1000):
            ref_trial = driver.play(Trial(self.task, seed=seed))
            ref_report = ref_trial.grade()
            self.assertIs(type(ref_report["strict_pass"]), bool)
            self.assertIs(type(ref_report["score"]), int)
            self.assertIn(ref_report["score"], (0, 1))
            if ref_report["strict_pass"] and ref_report["score"] == 1:
                reference_passes += 1

            routes = ref_trial.events[0]["observation"]["routes"]
            seen_routes.add(canonical(routes))
            for route in ROUTES:
                self.assertEqual(set(routes[route]), set(FIELDS))
                for field in FIELDS:
                    val = routes[route][field]
                    self.assertIs(type(val), int)
                    self.assertGreaterEqual(val, 0)
                if routes[route]["wait_s"] == 0:
                    zero_wait += 1
                if routes[route]["delay_s"] == 0:
                    zero_delay += 1

            total_a = sum(routes["A"].values())
            total_b = sum(routes["B"].values())
            self.assertNotEqual(total_a, total_b, f"seed {seed} produced tied route totals")
            margins.add(abs(total_a - total_b))

            best = "A" if total_a < total_b else "B"
            other = "B" if best == "A" else "A"
            self.assertEqual(ref_trial.answer["route"], best)
            winner_counts[best] += 1

            if routes[best]["service_s"] > routes[other]["service_s"]:
                service_counterexamples += 1

            for name, fn in heuristics.items():
                choice = fn(routes)
                if choice == best:
                    policy_passes[name] += 1

            # Spot-check fixed policies and blind guessing directly through Trial on a 100-seed slice.
            if seed < 100:
                blind_trial = run_policy(self.task, seed, lambda _: "A", inspect_first=False)
                if blind_trial.grade()["strict_pass"]:
                    blind_a_passes += 1
                for name in ("always_A", "always_B", "shortest_service"):
                    fixed_trial = run_policy(self.task, seed, heuristics[name], inspect_first=True)
                    fixed_report = fixed_trial.grade()
                    self.assertEqual(fixed_report["strict_pass"], heuristics[name](routes) == best)
                    self.assertEqual(fixed_report["score"], int(fixed_report["strict_pass"]))

        # Reference achieves 100% pass rate across all 1000 seeds.
        self.assertEqual(reference_passes, 1000)
        self.assertEqual(blind_a_passes, 0)

        # High observation diversity and nonnegative boundary coverage.
        self.assertGreaterEqual(len(seen_routes), 990)
        self.assertGreaterEqual(len(margins), 20)
        self.assertIn(1, margins)
        self.assertGreater(zero_wait, 0)
        self.assertGreater(zero_delay, 0)

        # Balanced optimal labels between A and B.
        self.assertGreaterEqual(winner_counts["A"], 420)
        self.assertGreaterEqual(winner_counts["B"], 420)

        # Substantial counterexamples where shortest total route != shortest service_s.
        self.assertGreaterEqual(service_counterexamples, 200)

        # Every fixed / partial-sum heuristic strictly underperforms reference(view).
        self.assertEqual(policy_passes["always_A"] + policy_passes["always_B"], 1000)
        self.assertLess(policy_passes["always_A"], 600)
        self.assertLess(policy_passes["always_B"], 600)
        self.assertLess(policy_passes["shortest_service"], 800)
        self.assertLess(policy_passes["shortest_wait"], 800)
        self.assertLess(policy_passes["shortest_delay"], 800)
        self.assertLess(policy_passes["ignore_delay"], 900)
        self.assertLess(policy_passes["ignore_wait"], 900)
        self.assertLess(policy_passes["ignore_service"], 900)


if __name__ == "__main__":
    unittest.main()
