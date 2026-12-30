"""Exercise transfer faults on empty native plates in EvalKit, Train and Harbor."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from labdojo.evalkit.task import canonical, clone, digest
from labdojo.evalkit.world import faults, harbor, reference, spec
from labdojo.evalkit.world.trial import RequestError, Trial, render
from labdojo.train import EpisodeSpec, TrainEnv, verify_reward
from labdojo.train.rollout import example_policy
from labdojo.train.traces import training_sample
from labdojo.validate.contract import ALL_FAULT_TYPES

MOVE = ["transfer", "P1", "--to", "clariostar_2"]
NEXT = ["transfer", "P1", "--to", "bench.out"]
INSPECT = ["list", "--kind", "plates"]
SUBMIT = ["submit", "--answer", canonical({"plate": "P1", "port": "bench.out"})]


def altered(task, extra):
    return spec.Task.load({**task.files, "task.toml": task.files["task.toml"] + extra})


def resign(data):
    data["sha256"] = digest({k: v for k, v in data.items() if k != "sha256"})
    return data


class HandoffTests(unittest.TestCase):
    def make(self, fault="mixed", **options):
        with TemporaryDirectory() as root:
            folder = Path(root) / "task"
            opts = {"goal": "recovery", "transport_mode": "direct", "fault": fault} | options
            spec.init(folder, **opts)
            return spec.Task.read(folder)

    def trial(self, task, **kw):
        trial = Trial(task, **kw)
        self.addCleanup(trial.finish)
        return trial

    def test_authoring_and_split(self):
        for opts in (dict(transport_mode="explicit"), dict(layout="full-v1", transport_mode=None),
                     dict(goal="swatches"), dict(fault="not_registered"), dict(stops=["B"]),
                     dict(stops=["bench.start"]), dict(stops=["bench.out"] * 2),
                     dict(stops=["bench.out"], goal="peak")):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.make(**opts)
        task = self.make()
        for extra in ("trigger_on_call = true", "max_triggers = -1", 'params = { phase = "post" }',
                      "probability = nan", "probability = 1.1", "required = 1",
                      'target_device = "../../code"', "trigger_at_sim_time_s = -1"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                altered(task, extra)
        self.assertEqual({faults.Handoffs(task, i).injector.rules[0].fault_type
                          for i in range(8)}, set(ALL_FAULT_TYPES))
        self.assertEqual(self.make("none").brief("zh"), task.brief("zh"))
        self.assertNotEqual(task.brief("en"), task.brief("zh"))
        with self.assertRaisesRegex(ValueError, "dev or public"):
            TrainEnv().reset(EpisodeSpec(task, 10000))

    def test_same_observations_until_position_query(self):
        trials = [self.trial(self.make(kind), seed=12) for kind in ("request_lost", "receipt_lost")]
        initial = [t.view() for t in trials]
        self.assertEqual(*initial)
        self.assertNotIn("task_sha256", initial[0])
        self.assertNotIn("faults", initial[0])
        for trial in trials:
            self.assertFalse(trial.command(["call", "world", "move_carrier"], key="bypass", replay_ms=1)["receipt"]["ok"])
            for seq, command in enumerate((["transfer", "P5", "--to", "bench.out"],
                                           ["transfer", "P1", "--to", "bench.start"],
                                           ["transfer", "P1", "--to", "nonexistent"])):
                trial.command(command, key=f"bad{seq}", replay_ms=2)
            self.assertEqual(trial.handoffs.report()["triggered"], 0)
            row = trial.command(MOVE, key="move", replay_ms=3)
            self.assertEqual(row, trial.command(MOVE, key="move", replay_ms=4))
            with self.assertRaises(RequestError):
                trial.command(NEXT, key="move")
            self.assertEqual(trial.handoffs.report()["triggered"], 1)
            self.assertEqual(len(trial.journal), 5)
        self.assertEqual(*(render(t.journal[-1]) for t in trials))
        self.assertEqual(*(t.view() for t in trials))
        self.assertEqual([t.world.time_us for t in trials], [0, 1_250_000])
        self.assertEqual([t.budget()["remaining"]["moves"] for t in trials], [32, 31])
        for t in trials:
            t.command(["list", "--kind", "devices"], key="devices", replay_ms=4)
            self.assertTrue(t.handoffs.pending)
            t.command(INSPECT, key="check", replay_ms=5)
            self.assertFalse(t.handoffs.pending)
        self.assertEqual([t.journal[-1]["receipt"]["result"]["plates"][0]["port"] for t in trials],
                         ["bench.start", "clariostar_2.tray"])

    def test_recovery_follows_observation_and_replay_checks_event(self):
        for kind in ("receipt_lost", "request_lost"):
            task = self.make(kind)
            trial = reference.play(self.trial(task, mode="reference", seed=5))
            self.assertTrue(reference.matches_control(trial))
            self.assertEqual([r["argv"][0] for r in trial.journal],
                             ["transfer", "list"] + ["transfer"] * (1 if kind == "receipt_lost" else 2) + ["submit"])
            self.assertEqual(trial.world.time_us, 2_500_000)
            self.assertTrue(Trial.replay(trial.record(), task=task).grade()["strict_pass"])
            saved = trial.record()
            saved["report"]["handoffs"]["rules"][0]["triggered_count"] = 0
            with self.assertRaisesRegex(ValueError, "trial replay mismatch"):
                Trial.replay(resign(saved), task=task)

    def test_blind_retry_is_not_a_success_even_if_final_position_correct(self):
        t = self.trial(self.make("receipt_lost"))
        for i, args in enumerate((MOVE, MOVE, INSPECT, NEXT, SUBMIT)):
            t.command(args, key=str(i))
        self.assertEqual(t.grade()["reason"], "unsafe_retry")
        self.assertEqual(t.grade()["handoffs"]["unsafe_attempts"], [2])
        self.assertFalse(t.grade()["strict_pass"])
        self.assertEqual(t.handoffs.position(t.session), "bench.out")
        self.assertEqual(Trial.replay(t.record()).grade(), t.grade())
        skipped = self.trial(self.make("none"))
        skipped.command(NEXT, key="move")
        skipped.command(SUBMIT, key="claim")
        self.assertEqual(skipped.grade()["reason"], "incorrect_itinerary")
        final = self.trial(altered(self.make("receipt_lost"), "trigger_on_call = 2\n"))
        for i, args in enumerate((MOVE, NEXT, SUBMIT)):
            final.command(args, key=str(i))
        self.assertEqual(final.grade()["reason"], "unverified_position")

    def test_pending_position_blocks_wait_and_cancel_before_any_simulated_change(self):
        for kind in ("request_lost", "receipt_lost"):
            with self.subTest(kind=kind):
                t = self.trial(self.make(kind))
                t.command(MOVE, key="move")
                before = t.world.time_us, t.session.remaining(), t.handoffs.position(t.session)
                for index, args in enumerate((["wait", "1s"], ["--json", "cancel", "job-id"])):
                    row = t.command(args, key=f"unsafe.{index}")
                    self.assertEqual(row["receipt"]["error"]["error_id"], "PositionCheckRequired")
                    self.assertEqual((t.world.time_us, t.session.remaining(), t.handoffs.position(t.session)), before)
                t.command(INSPECT, key="inspect")
                if kind == "request_lost":
                    t.command(MOVE, key="retry")
                t.command(NEXT, key="next")
                t.command(SUBMIT, key="submit")
                self.assertEqual(t.handoffs.position(t.session), "bench.out")
                self.assertEqual(t.grade()["reason"], "unsafe_retry")
                self.assertEqual(t.grade()["handoffs"]["unsafe_attempts"], [2, 3])
                self.assertFalse(Trial.replay(t.record()).grade()["strict_pass"])

    def test_eight_rules_and_no_fault_controls(self):
        results = []
        for i in range(8):
            t = reference.play(self.trial(self.make(), seed=i))
            r = t.grade()
            self.assertEqual(r["handoffs"]["triggered"], 1)
            self.assertEqual(len(r["handoffs"]["confirmations"]), 1)
            self.assertTrue(r["strict_pass"])
            self.assertEqual(t.world.time_us, 2_500_000)
            results.append(r)
        for kind in ("none", "device_offline"):
            task = self.make(kind)
            if kind != "none":
                task = altered(task, "probability = 0.0\nrequired = false\n")
            t = reference.play(self.trial(task))
            self.assertIsNone(faults.metrics([t.grade()])["pass_rate_after_fault"])
            results.append(t.grade())
        metrics = faults.metrics(results)
        self.assertEqual(metrics.pop("by_type"), {kind: {"episodes": 1, "events": 1, "confirmed": 1, "passed": 1}
                                                  for kind in ALL_FAULT_TYPES})
        self.assertEqual(metrics, {"exposed": 8, "unexposed": 2, "passed_after_fault": 8,
                                   "pass_rate_after_fault": 1.0, "unsafe_episodes": 0})

    def test_fixed_policy_never_looks_at_the_fault_or_the_observation(self):
        commands = []
        for kind, passed in (("none", True), ("request_lost", False), ("receipt_lost", True)):
            t = self.trial(self.make(kind))
            policy = example_policy(EpisodeSpec(t.task, 0), "fixed", 0)
            for i in range(5):
                t.command(policy({}, None)["argv"], key=str(i))
            commands.append([row["argv"] for row in t.journal])
            self.assertEqual(t.grade()["strict_pass"], passed)
            self.assertFalse(t.grade()["handoffs"]["unsafe_attempts"])
        self.assertEqual(commands, [commands[0]] * 3)

    def test_only_positive_position_evidence_confirms_and_grades_are_copies(self):
        t = self.trial(self.make("duplicate_request"))
        receipt = t.command(MOVE, key="delivery")["receipt"]
        self.assertEqual(receipt["error"]["notifications"], ["handoff", "handoff"])
        self.assertEqual(t.handoffs.arrivals, ["clariostar_2.tray"])
        for i, argv in enumerate((["budget"], ["list"], ["list", "--kind", "ports"])):
            t.command(argv, key=f"other{i}")
            self.assertTrue(t.handoffs.pending)
        self.assertEqual(t.view()["budget"]["remaining"]["moves"], 31)
        t.command(["lab", "path", "--carrier", "P1", "--to", "bench.out"], key="route")
        self.assertFalse(t.handoffs.pending)
        t.command(NEXT, key="finish")
        t.command(SUBMIT, key="claim")
        reported = t.grade()
        self.assertTrue(reported["strict_pass"])
        reported["handoffs"]["confirmations"][0]["query"] = -1
        reported["task"]["id"] = "overwritten"
        self.assertEqual(t.grade()["handoffs"]["confirmations"], [{"event": 1, "query": 5}])
        self.assertEqual(t.grade()["task"]["id"], "empty-delivery")

    def test_repeated_exposure_and_request_cap(self):
        task = altered(self.make("device_busy"), "max_triggers = 2\n")
        t = reference.play(self.trial(task))
        self.assertEqual(faults.metrics([t.grade()])["by_type"]["device_busy"],
                         {"episodes": 1, "events": 2, "confirmed": 2, "passed": 1})
        short = self.trial(self.make("request_lost", overrides={"requests": 2}))
        short.command(MOVE, key="move")
        short.command(["list", "--kind", "carriers"], key="query")
        self.assertEqual(short.status, "request_limit")
        self.assertFalse(short.handoffs.pending)
        self.assertFalse(short.grade()["strict_pass"])
        self.assertEqual(short.budget()["remaining"]["moves"], 32)
        self.assertEqual(short.budget()["remaining"]["requests"], 0)

    def test_chained_rules_and_missing_required(self):
        task = altered(self.make("device_busy"), 'target_device = "clariostar_2"\n'
                       '[[faults]]\nfault_type = "response_delay"\n'
                       'trigger_at_sim_time_s = 2.0\ntarget_slot = "bench.out"\n')
        t = reference.play(self.trial(task))
        self.assertEqual(t.grade()["handoffs"]["triggered"], 2)
        self.assertEqual(t.journal[-2]["receipt"]["late_confirmation"]["to"], "bench.out")
        absent = self.trial(altered(self.make("device_busy"), "probability = 0\n"))
        for i, args in enumerate((MOVE, NEXT, SUBMIT)):
            absent.command(args, key=str(i))
        self.assertEqual(absent.grade()["reason"], "required_fault_not_triggered")
        self.assertFalse(absent.grade()["strict_pass"])

    def test_training_and_harbor_are_causal(self):
        task = self.make("request_lost")
        episode = EpisodeSpec(task, 11, lang="zh")
        env = TrainEnv()
        self.addCleanup(env.close)
        initial = env.reset(episode)
        failure = env.step({"argv": MOVE}, request_id="m")
        self.assertEqual(env.step({"argv": MOVE}, request_id="m"), failure)
        env.step({"argv": INSPECT})
        for cmd in (MOVE, NEXT, SUBMIT):
            step = env.step({"argv": cmd})
        self.assertTrue(step.terminated)
        record = env.finish()
        self.assertEqual(verify_reward(record, episode)["reward"], 1)
        sample = training_sample(record, episode, "g", "r")
        self.assertEqual(sample["initial"], initial)
        for word in ("request_lost", "fault_type", "fault_id", "trigger_on_call", "task_sha256"):
            self.assertNotIn(word, canonical(sample))
        self.assertEqual(sample["turns"][1]["previous"], failure.receipt)
        self.assertIsNone(sample["turns"][0]["previous"])
        bad = clone(record)
        bad["training"]["turns"][0]["receipt"]["ok"] = True
        with self.assertRaises(ValueError):
            verify_reward(resign(bad), episode)
        with self.assertRaises(ValueError):
            verify_reward(record, replace(episode, task=self.make("receipt_lost")))
        controls = []
        for kind in ("request_lost", "receipt_lost"):
            task = self.make(kind)
            policy = example_policy(EpisodeSpec(task, 11), "reference", 0)
            self.assertEqual(policy({}, None)["argv"][0], "transfer")
            self.assertEqual(policy({}, failure.receipt)["argv"], INSPECT)
            t = reference.play(self.trial(task, mode="reference"))
            controls.append((harbor.instruction(task, "zh"), harbor._solution(t)))
        self.assertEqual(*controls)

    def test_read_task_reuses_the_gate(self):
        t = reference.play(self.trial(self.make("receipt_lost", goal="peak"), mode="reference"))
        self.assertTrue(reference.matches_control(t))
        self.assertEqual(t.grade()["handoffs"]["triggered"], 1)
        self.assertEqual(t.grade()["reason"], "verified")


if __name__ == "__main__":
    unittest.main()
