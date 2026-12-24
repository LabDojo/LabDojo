"""Train environment checks using only the built-in Eval examples."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from labdojo.calibration.reader_profile import ReaderProfile, Scope
from labdojo.evalkit import driver
from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import ROOT, Task, clone, digest, read_files
from labdojo.train.env import EpisodeSpec, TrainEnv
from labdojo.train.rewards import verify_reward


WEIGH = {"action": {"command": "weigh"}}


def _example(name):
    return Task.load(read_files(ROOT / "examples" / name))


def _resign(record):
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    return record


def _play(env, spec, transform=None):
    policy = _example(spec.task).code.reference
    view = env.reset(spec)
    while True:
        decision = policy(view)
        output = env.step(transform(decision) if transform else decision)
        if output.terminated or output.truncated:
            return env.finish()
        view = output.view


class TrainEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.env = TrainEnv()
        self.addCleanup(self.env.close)
        self.spec = EpisodeSpec("balance", 11)

    @patch("labdojo.evalkit.engine.now_ms", return_value=100_000)
    def test_public_transitions_match_eval(self, _clock):
        for name in ("balance", "queue", "reader", "colorimeter"):
            for seed in (0, 1, 11, 18):
                with self.subTest(task=name, seed=seed):
                    spec = EpisodeSpec(name, seed, "zh")
                    direct = Trial(_example(name), seed=seed, lang="zh")
                    initial = self.env.reset(spec)
                    self.assertEqual(initial, direct.view())
                    self.assertTrue({"identity", "seed", "state", "files", "journal", "report",
                                     "profile", "reward", "strict_pass"}.isdisjoint(initial))
                    while direct.status == "open":
                        decision = driver.reference(direct)
                        result = self.env.step(decision)
                        expected = direct.request(driver.request(decision, result.receipt["id"]))
                        self.assertEqual(result.receipt, expected)
                        self.assertEqual(result.view, direct.view())
                        self.assertFalse(result.truncated)
                    self.assertTrue(result.terminated)
                    record = self.env.finish()
                    self.assertEqual(record["journal"], direct.journal)
                    self.assertEqual(verify_reward(record, spec), {
                        "reward": 1, "score": 1, "strict_pass": True, "status": "submitted",
                    })

    @patch("labdojo.evalkit.engine.now_ms", return_value=10)
    def test_rejection_retry_and_reset(self, _clock):
        self.env.reset(self.spec)
        malformed = self.env.step({"submit": 1}, request_id="malformed")
        self.assertEqual(malformed.receipt["error"], "invalid_decision")
        rejected = self.env.step({"action": {}}, request_id="bad")
        self.assertEqual(rejected.receipt["error"], "invalid_action")
        result = self.env.step(WEIGH, request_id="good")
        self.assertFalse(result.terminated or result.truncated)
        self.assertEqual(result.view["budget"]["used"]["actions"], 1)
        result.view["events"].clear()
        result.receipt["ok"] = False

        stage = self.env.step({"stage": "report"})
        self.assertEqual(stage.view["stage"], "report")
        self.assertEqual(self.env.step({"submit": 1}, request_id="malformed"), malformed)
        self.assertEqual(self.env.step({"action": {}}, request_id="bad"), rejected)
        retry = self.env.step(WEIGH, request_id="good")
        self.assertTrue(retry.receipt["ok"])
        self.assertEqual(len(retry.view["events"]), 1)
        self.assertEqual(retry.view["stage"], "")
        with self.assertRaisesRegex(ValueError, "different payload"):
            self.env.step({"action": {}}, request_id="good")

        wrong = {"submit": {"offset_mg": 2}}
        final = self.env.step(wrong, request_id="submit")
        self.assertTrue(final.terminated)
        self.assertFalse(final.truncated)
        self.assertEqual(self.env.step(wrong, request_id="submit"), final)
        self.assertEqual(verify_reward(self.env.finish(), self.spec)["reward"], 0)
        with self.assertRaisesRegex(ValueError, "sealed"):
            self.env.step(WEIGH)
        fresh = self.env.reset(replace(self.spec, seed=2000))
        self.assertEqual(fresh["events"], [])
        self.assertEqual(fresh["stage"], "")
        self.assertEqual(self.env.step(WEIGH, request_id="good").view["budget"]["used"]["actions"], 1)
        self.env.close()
        self.env.close()
        with self.assertRaisesRegex(ValueError, "reset"):
            self.env.finish()

    def test_budget_rejection_allows_submission_on_turn_limit(self):
        spec = replace(self.spec, limits={"reads": 0}, max_turns=2)
        self.env.reset(spec)
        result = self.env.step(WEIGH)
        self.assertEqual(result.receipt["resource"], "reads")
        self.assertEqual(result.view["budget"]["used"]["actions"], 0)
        self.assertEqual(result.view["events"], [])
        self.assertFalse(result.terminated or result.truncated)
        final = self.env.step({"submit": {}})
        self.assertTrue(final.terminated)
        self.assertFalse(final.truncated)
        self.assertEqual(verify_reward(self.env.finish(), spec)["reward"], 0)

    def test_truncation_and_finish(self):
        spec = replace(self.spec, max_turns=1)
        self.env.reset(spec)
        result = self.env.step(WEIGH, request_id="turn.1")
        self.assertFalse(result.terminated)
        self.assertTrue(result.truncated)
        self.assertEqual(self.env.step(WEIGH, request_id="turn.1"), result)
        record = self.env.finish()
        self.assertEqual([x["request"]["op"] for x in record["journal"]], ["act", "finish"])
        self.assertEqual(record, self.env.finish())
        self.assertEqual(verify_reward(record, spec)["status"], "no_submission")

        self.env.reset(spec)
        invalid = self.env.step({"not_an_operation": True})
        self.assertTrue(invalid.truncated)
        self.assertEqual(verify_reward(self.env.finish(), spec)["reward"], 0)

        self.env.reset(self.spec)
        record = self.env.finish()
        self.assertEqual(verify_reward(record, self.spec)["status"], "no_submission")
        record["journal"].clear()
        self.assertEqual(len(self.env.finish()["journal"]), 1)

        spec = replace(self.spec, limits={"wall_s": 1})
        with patch("labdojo.evalkit.engine.now_ms", return_value=1000) as clock:
            self.env.reset(spec)
            clock.return_value = 2000
            result = self.env.step(WEIGH)
            self.assertTrue(result.truncated)
            self.assertEqual(result.receipt["resource"], "wall_s")
            self.assertEqual(result.view["events"], [])
            self.assertEqual(verify_reward(self.env.finish(), spec)["status"], "timeout")

    def test_reward_compares_configuration_and_full_replay(self):
        spec = EpisodeSpec("queue", 11)
        record = _play(self.env, spec, lambda d: {"submit": {}} if "submit" in d else d)
        reward = verify_reward(record, spec)
        self.assertEqual(reward, {"reward": 0, "score": 0.75, "strict_pass": False, "status": "submitted"})
        for wrong in (replace(spec, seed=12), replace(spec, lang="zh"),
                      replace(spec, limits={"reads": 0}), replace(spec, max_turns=1), self.spec):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                verify_reward(record, wrong)

        for section, key, value in (
            ("report", "score", 1),
            ("identity", "runtime", "different version"),
            ("identity", "protocol", "different protocol"),
            ("files", "instruction.md", "different instructions"),
        ):
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                tampered = clone(record)
                tampered[section][key] = value
                verify_reward(_resign(tampered), spec)
        tampered = clone(record)
        tampered["journal"][0]["receipt"]["ok"] = False
        with self.assertRaisesRegex(ValueError, "replayed trial differs"):
            verify_reward(_resign(tampered), spec)
        with self.assertRaisesRegex(ValueError, "sealed"):
            verify_reward(Trial(_example("queue"), seed=11).record(), spec)

    def test_foreign_source_and_seed_are_rejected(self):
        record = _play(self.env, self.spec)
        for invalid in (replace(self.spec, task="../balance"), replace(self.spec, seed=10000),
                        replace(self.spec, seed=2**31), replace(self.spec, seed=True),
                        replace(self.spec, limits={"model_calls": 0}), replace(self.spec, max_turns=0)):
            with self.subTest(spec=invalid):
                with self.assertRaises(ValueError):
                    self.env.reset(invalid)
                with self.assertRaises(ValueError):
                    verify_reward(record, invalid)
        foreign = clone(record)
        foreign["files"]["task.py"] = 'raise AssertionError("external source executed")'
        foreign["identity"]["task_sha256"] = digest(foreign["files"])
        with patch.object(Trial, "replay", side_effect=AssertionError("replay should not run")):
            with self.assertRaisesRegex(ValueError, "built-in task"):
                verify_reward(_resign(foreign), self.spec)

    def test_profile_matches_replayed_measurement_budget(self):
        scope = Scope("dye-workcell", "reader", "absorbance_reader", "fixed", "s", 5.0)
        profile = ReaderProfile(scope, "synthetic", 5.5).as_dict()
        spec = EpisodeSpec("reader", 11, limits={"time_s": 11}, profile=profile)
        record = _play(self.env, spec)
        self.assertEqual(record["report"]["resources"]["used"]["time_s"], 11)
        self.assertEqual(verify_reward(record, spec)["reward"], 1)
        with self.assertRaisesRegex(ValueError, "specification"):
            verify_reward(record, replace(spec, profile=None))


if __name__ == "__main__":
    unittest.main()
