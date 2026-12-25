"""Local Train integration, causal samples, group isolation and archive validation."""

from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from labdojo.calibration.reader_profile import ReaderProfile, Scope
from labdojo.evalkit.task import canonical, digest, parse
from labdojo.train import EpisodeSpec, TrainEnv, verify_reward
from labdojo.train.adapters.dialogue import begin, decision, row
from labdojo.train.batch import BatchSpec, collect, members
from labdojo.train.dispatch import INSPECT, _probe, dispatch_split, evaluate
from labdojo.train.pool import IsolatedResult
from labdojo.train.rollout import check_solvable, example_policy, rollout
from labdojo.train.traces import read_json, training_sample, verify_batch


def _write(path, data):
    path.write_text(canonical(data) + "\n", encoding="utf-8")


def _resign(root, manifest):
    data = {k: v for k, v in manifest.items() if k != "sha256"}
    _write(root / "manifest.json", {**data, "sha256": digest(data)})


def _local(worker, jobs, **kwargs):
    return [IsolatedResult(True, worker(job), None, 1, .01, 11) for job in jobs]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "episodes"
        self.spec = BatchSpec("dispatch", [0, 1], group_size=2, policy="random")

    def test_parallel_collect_verify_and_tamper(self):
        report = collect(self.spec, self.root, workers=2)
        self.assertEqual((report["verified"], report["groups"], report["excluded"]), (4, 2, 0))
        self.assertGreater(report["rollouts_per_s"], 0)
        self.assertEqual(verify_batch(self.root, report["manifest_sha256"])["passed"], report["passed"])
        self.assertEqual((self.root / ".gitignore").read_text(), "*\n")
        with self.assertRaises(FileExistsError):
            collect(self.spec, self.root)
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            verify_batch(self.root, "0" * 64)
        path = self.root / "samples.jsonl"
        content = path.read_text()
        samples = [parse(line) for line in content.splitlines()]
        self.assertEqual(len({r["rollout_id"] for r in samples}), 4)
        for sample in samples:
            self.assertEqual(set(sample), {"initial", "turns", "reward", "group_id", "rollout_id"})
            self.assertNotIn('"routes":', canonical(sample["initial"]))
            self.assertIsNone(sample["turns"][0]["previous"])
            self.assertIn("routes", sample["turns"][1]["previous"]["event"]["observation"])
            self.assertEqual(sample["turns"][1]["used"]["reads"], 1)
            for key in ("expected_route", "trial_id", "seed", "report", "journal", "files", "profile"):
                self.assertNotIn(f'"{key}":', canonical(sample))
        path.write_text(content + "extra")
        with self.assertRaisesRegex(ValueError, "extra training"):
            verify_batch(self.root)
        samples[0]["reward"] = 1 - samples[0]["reward"]
        path.write_text("".join(canonical(s) + "\n" for s in samples))
        with self.assertRaisesRegex(ValueError, "sequence differs"):
            verify_batch(self.root)
        path.write_text(content)
        manifest = read_json(self.root / "manifest.json")
        manifest["items"].reverse()
        _write(self.root / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            verify_batch(self.root)
        _resign(self.root, manifest)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            verify_batch(self.root)

    def test_invalid_pool_options_do_not_create_output(self):
        for index, (options, message) in enumerate((
            ({"workers": 0}, "workers must"),
            ({"retries": -1}, "retries must"),
            ({"timeout_s": 0}, "timeout_s must"),
            ({"timeout_s": float("nan")}, "timeout_s must"),
            ({"timeout_s": float("inf")}, "timeout_s must"),
        )):
            with self.subTest(options=options):
                out = self.root.with_name(f"invalid-{index}")
                with self.assertRaisesRegex(ValueError, message):
                    collect(self.spec, out, **options)
                self.assertFalse(out.exists())
        command = [sys.executable, "-B", "-m", "labdojo", "train", "collect",
                   "--task", "dispatch", "--seeds", "0", "--group-size", "2",
                   "--out", str(self.root)]
        failed = subprocess.run([*command, "--workers", "0"], capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertIn("workers must be a positive integer", failed.stderr)
        self.assertFalse(self.root.exists())
        retried = subprocess.run([*command, "--workers", "1"], capture_output=True, text=True)
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(parse(retried.stdout)["verified"], 2)
        self.assertEqual(verify_batch(self.root)["passed"], 2)

    def test_failure_excludes_whole_group_but_replays_sibling(self):
        def interrupted(worker, jobs, **kwargs):
            results = _local(worker, jobs)
            results[0] = IsolatedResult(False, None, "timeout", 2, .05, 12)
            return results

        with patch("labdojo.train.batch.run_isolated", interrupted):
            report = collect(self.spec, self.root, retries=1)
        self.assertEqual((report["verified"], report["excluded"], report["excluded_groups"]), (2, 2, 1))
        self.assertEqual(len((self.root / "samples.jsonl").read_text().splitlines()), 2)
        sibling = self.root / "private/1.json"
        record = read_json(sibling)
        record["report"]["strict_pass"] = not record["report"]["strict_pass"]
        record.pop("sha256")
        record["sha256"] = digest(record)
        _write(sibling, record)
        manifest = read_json(self.root / "manifest.json")
        manifest["items"][1]["sha256"] = record["sha256"]
        _resign(self.root, manifest)
        with self.assertRaisesRegex(ValueError, "replayed trial"):
            verify_batch(self.root)

    def test_duplicate_trial_is_not_independent(self):
        with patch("labdojo.train.batch.run_isolated", _local):
            collect(replace(self.spec, policy="reference"), self.root)
        record = read_json(self.root / "private/0.json")
        _write(self.root / "private/1.json", record)
        manifest = read_json(self.root / "manifest.json")
        manifest["items"][1]["sha256"] = record["sha256"]
        _resign(self.root, manifest)
        with self.assertRaisesRegex(ValueError, "duplicate training episode"):
            verify_batch(self.root)

    def test_all_task_baselines_and_profile_limits(self):
        scope = Scope("dye-workcell", "reader", "absorbance_reader", "fixed", "s", 5.0)
        profile = ReaderProfile(scope, "synthetic", 5.5).as_dict()
        calibrated = BatchSpec("reader", [11], group_size=2, limits={"time_s": 11}, profile=profile)
        self.assertNotEqual(members(calibrated)[0].group_id, members(replace(calibrated, profile=None))[0].group_id)
        with self.assertRaisesRegex(ValueError, "reference cannot complete"):
            collect(replace(calibrated, limits={"time_s": 10}), self.root)
        self.assertFalse(self.root.exists())
        with patch("labdojo.train.batch.run_isolated", _local):
            for task in ("balance", "queue", "reader", "colorimeter", "dispatch"):
                spec = calibrated if task == "reader" else BatchSpec(task, [11], group_size=2)
                result = collect(spec, self.root / task)
                self.assertEqual((result["verified"], result["passed"]), (2, 2))
                self.assertNotIn('"profile":', (self.root / task / "samples.jsonl").read_text())
        with self.assertRaisesRegex(ValueError, "reference cannot complete"):
            check_solvable(EpisodeSpec("queue", 1, max_turns=1))

    def test_policy_rejection_and_causality(self):
        spec = EpisodeSpec("dispatch", 3)
        seen = []

        def policy(view, previous):
            self.assertNotIn("state", view)
            self.assertNotIn("seed", view)
            seen.append(previous)
            view["events"].clear()
            return [{"action": {"type": "bad"}}, INSPECT, {"submit": {"route": "B"}}][len(seen) - 1]

        run = rollout(spec, policy)
        self.assertEqual(seen[1]["error"], "invalid_action")
        sample = training_sample(run.record, spec, "group", "sample")
        self.assertEqual(sample["turns"][1]["previous"], seen[1])
        self.assertEqual(sample["turns"][1]["used"]["actions"], 0)
        self.assertEqual(len(run.turns[-1]["view"]["events"]), 1)
        with self.assertRaisesRegex(ValueError, "selected policy"):
            training_sample(run.record, spec, "group", "sample", policy=example_policy(spec, "fixed", 0))

    def test_malformed_turn_is_bound_to_archive_and_replay(self):
        spec = EpisodeSpec("dispatch", 11, max_turns=3)
        env = TrainEnv()
        self.addCleanup(env.close)
        env.reset(spec)
        bad = env.step(None, request_id="bad")
        self.assertEqual(env.step(None, request_id="bad"), bad)
        routes = env.step(INSPECT).receipt["event"]["observation"]["routes"]
        choice = min(routes, key=lambda name: sum(routes[name].values()))
        env.step({"submit": {"route": choice}})
        record = env.finish()
        self.assertEqual(verify_reward(record, spec)["reward"], 1)
        turns = training_sample(record, spec, "g", "r")["turns"]
        self.assertEqual(len(turns), 3)
        self.assertIsNone(turns[0]["decision"])
        self.assertEqual(turns[1]["previous"], bad.receipt)
        shorter = replace(spec, max_turns=2)
        with self.assertRaisesRegex(ValueError, "turn limit"):
            verify_reward(record, shorter)
        env.reset(shorter)
        env.step(None)
        self.assertTrue(env.step(INSPECT).truncated)
        self.assertEqual(verify_reward(env.finish(), shorter)["reward"], 0)
        for index, value in ((0, True), (1, False)):
            changed = parse(canonical(record))
            changed["training"]["turns"][index]["receipt"]["ok"] = value
            del changed["sha256"]
            changed["sha256"] = digest(changed)
            with self.assertRaisesRegex(ValueError, "refusal|differs"):
                verify_reward(changed, spec)

    def test_held_out_delay_and_controls(self):
        split = dispatch_split(32, 16)
        self.assertEqual(split, dispatch_split(32, 16))
        self.assertFalse(set(split.train) & set(split.validation))
        keys = set()
        for seed in split.train + split.validation:
            case = _probe(seed)
            self.assertEqual(max(r[2] for r in case) >= 26, seed in split.validation)
            keys.add(tuple(sorted(case)))
        self.assertEqual(len(keys), 48)
        self.assertEqual(evaluate(split.validation, None)["passed"], 16)
        self.assertLess(evaluate(split.validation, lambda _: "A")["passed"], 16)
        with self.assertRaises(ValueError):
            evaluate([0, 0], None)

    def test_json_contract_and_minimal_imports(self):
        for raw in ('{"action": {}, "action": {}}', '["bad"]', '{"stage":"extra"}',
                    '{"score":NaN}', '{"action":{},"submit":{}}'):
            self.assertIsNone(decision(raw))
        self.assertEqual(decision(canonical(INSPECT)), INSPECT)
        sample = row(2, 0, "train")
        sample["extra_info"]["runtime"] = "stale"
        with self.assertRaisesRegex(ValueError, "runtime mismatch"):
            begin(TrainEnv(), sample["prompt"], sample["extra_info"])
        cmd = [sys.executable, "-B", "-S", "-c",
               "import labdojo.train.cli,sys; assert not {'verl','torch','ray','trl'} & set(sys.modules)"]
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    unittest.main()
