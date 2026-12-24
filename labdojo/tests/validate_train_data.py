"""Offline integration checks for verified synthetic dispatch demonstrations."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from labdojo.evalkit.task import canonical, digest
from labdojo.train.demonstrations import DataPlan, assess, generate, verify_data
from labdojo.train.scenarios import scripted_teacher
from labdojo.train.sft_data import prepare_rl, prepare_sft
from labdojo.train.traces import read_json


def _store(path, document):
    document["sha256"] = digest({k: v for k, v in document.items() if k != "sha256"})
    path.write_text(canonical(document) + "\n", encoding="utf-8")


class DataTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.archive = self.root / "train"
        self.plan = DataPlan(4, 2)

    def test_separate_splits_and_reproducible_messages(self):
        first = generate(self.archive, self.plan)
        self.assertEqual(verify_data(self.archive, first["manifest_sha256"]), first)
        self.assertEqual((first["verified"], first["selected"], first["redundant"]), (16, 4, 4))
        self.assertEqual(first["failed"] + first["duplicate"], 8)
        self.assertEqual(first["by_policy"]["total_time"]["passed"], 4)
        samples = self.archive / "samples.jsonl"
        other = self.root / "again"
        second = generate(other, self.plan, strategies=["total_time"])
        self.assertEqual(first["data_sha256"], second["data_sha256"])
        self.assertEqual(samples.read_bytes(), (other / "samples.jsonl").read_bytes())
        for line in samples.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            self.assertEqual(set(row), {"messages"})
            messages = row["messages"]
            self.assertEqual([m["role"] for m in messages], ["user", "assistant"] * 2)
            self.assertTrue(all(set(m) == {"role", "content"} for m in messages))
            self.assertFalse(any(x in line for x in ("trial_id", "seed", "report", "sha256", "teacher_id")))
            self.assertEqual(json.loads(messages[1]["content"]), {"action": {"type": "inspect"}})
            receipt = json.loads(messages[2]["content"])
            routes = receipt["receipt"]["event"]["observation"]["routes"]
            faster = min(routes, key=lambda r: sum(routes[r].values()))
            self.assertEqual(json.loads(messages[3]["content"]), {"submit": {"route": faster}})
        validation = self.root / "assessment"
        report = assess(self.archive, validation, strategies=["total_time"])
        self.assertEqual((report["partition"], report["passed"]), ("validation", 2))
        self.assertEqual(report, verify_data(validation))
        scores = report["by_policy"]["total_time"]
        self.assertEqual((scores["submitted"], scores["inspected"]), (2, 2))
        self.assertEqual(sum(scores["route_counts"].values()), 2)
        fixed = assess(self.archive, self.root / "fixed", strategies=["always_a"])["by_policy"]["always_a"]
        self.assertEqual(fixed["route_counts"], {"A": 2, "B": 0, "other": 0})
        invalid = assess(self.archive, self.root / "empty", teacher=lambda _: None, teacher_id="idle")
        idle = invalid["by_policy"]["idle"]
        self.assertEqual((idle["submitted"], idle["inspected"], sum(idle["route_counts"].values())), (0, 0, 0))
        self.assertFalse((validation / "samples.jsonl").exists())
        with self.assertRaisesRegex(ValueError, "validation runs"):
            prepare_sft(validation, self.root / "bad")
        with self.assertRaisesRegex(ValueError, "validation runs"):
            assess(validation, self.root / "bad")
        (validation / "samples.jsonl").write_bytes(samples.read_bytes())
        with self.assertRaisesRegex(ValueError, "validation runs"):
            verify_data(validation)

    def test_replay_rejects_rewritten_archives_and_wrong_pins(self):
        summary = generate(self.archive, DataPlan(1, 1), teacher=scripted_teacher("total_time"),
                           teacher_id="teacher", attempts=2)
        self.assertEqual((summary["selected"], summary["duplicate"]), (1, 1))
        manifest = self.archive / "manifest.json"
        original = manifest.read_bytes()
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            verify_data(self.archive, "0" * 64)
        for field in ("report", "split", "records"):
            data = read_json(manifest)
            if field == "report":
                data["report"]["passed"] = 0
            elif field == "split":
                data["split"]["validation"] = data["split"]["train"]
            else:
                data["records"][0]["dialogue"] = "0" * 64
            _store(manifest, data)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "differs from replay"):
                verify_data(self.archive)
            manifest.write_bytes(original)
        first, second = [self.archive / "private" / f"{i}.json" for i in (0, 1)]
        second.write_bytes(first.read_bytes())
        data = read_json(manifest)
        data["records"][1] = data["records"][0]
        _store(manifest, data)
        with self.assertRaisesRegex(ValueError, "duplicate demonstration episode"):
            verify_data(self.archive)

    def test_rejects_extra_files_swapped_observations_and_incorrect_scores(self):
        generate(self.archive, self.plan, strategies=["total_time"])
        extra = self.archive / "private" / "foreign.json"
        extra.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "extra private"):
            verify_data(self.archive)
        extra.unlink()
        samples = self.archive / "samples.jsonl"
        original = samples.read_bytes()
        samples.write_bytes(b"".join(reversed(original.splitlines(keepends=True))))
        with self.assertRaisesRegex(ValueError, "verified observations"):
            verify_data(self.archive)
        samples.write_bytes(original)
        record_path = self.archive / "private" / "0.json"
        record = read_json(record_path)
        record["report"]["status"] = "no_submission"
        _store(record_path, record)
        data = read_json(self.archive / "manifest.json")
        data["records"][0]["sha256"] = record["sha256"]
        _store(self.archive / "manifest.json", data)
        with self.assertRaises(ValueError):
            verify_data(self.archive)

    def test_rejected_turns_stay_in_host_evidence(self):
        policy = scripted_teacher("total_time")

        def recover(messages):
            if len(messages) == 1:
                messages[0]["content"] = "agent mutation"
                return None
            self.assertNotIn("agent mutation", canonical(messages))
            self.assertIn("invalid_decision", messages[2]["content"])
            return policy(messages)

        report = generate(self.archive, DataPlan(1, 1), teacher=recover, teacher_id="recover")
        self.assertEqual(report, verify_data(self.archive))
        self.assertEqual((report["passed"], report["redundant"], report["selected"]), (1, 1, 0))
        self.assertEqual(report["by_policy"]["recover"]["decisions"], 3)
        with self.assertRaisesRegex(ValueError, "no eligible"):
            prepare_sft(self.archive, self.root / "bad")
        failed = generate(self.root / "invalid", DataPlan(1, 1), teacher=lambda _: None, teacher_id="invalid")
        self.assertEqual(failed["by_policy"]["invalid"]["decisions"], 4)
        self.assertEqual(failed["failed"], 1)

    def test_command_budget_and_verification_never_restart_teacher(self):
        script = self.root / "trusted teacher.py"
        counter = self.root / "calls"
        script.write_text("""import json, sys
from pathlib import Path
request = json.load(sys.stdin)
assert list(request) == ["messages"]
with Path(sys.argv[1]).open("a") as count:
    count.write("1")
if len(request["messages"]) == 1:
    print('{"action":{"type":"inspect"}}')
else:
    event = json.loads(request["messages"][-1]["content"])["receipt"]["event"]
    routes = event["observation"]["routes"]
    print(json.dumps({"submit": {"route": min(routes, key=lambda r: sum(routes[r].values()))}}))
""", encoding="utf-8")
        command = shlex.join([sys.executable, "-B", "-S", str(script), str(counter)])
        cli = [sys.executable, "-B", "-S", "-m", "labdojo", "data"]
        arguments = ["generate", "--train-size", "1", "--validation-size", "1", "--teacher-command", command]
        partial = self.root / "incomplete"
        run = subprocess.run([*cli, *arguments, "--out", str(partial), "--max-calls", "1"],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertIn("limit exhausted", run.stderr)
        self.assertEqual(counter.read_text(), "1")
        self.assertFalse((partial / "manifest.json").exists())
        with self.assertRaises(ValueError):
            verify_data(partial)
        result = subprocess.check_output([*cli, *arguments, "--out", str(self.archive), "--max-calls", "2"])
        self.assertEqual(json.loads(result)["selected"], 1)
        self.assertNotIn(str(script), (self.archive / "manifest.json").read_text())
        script.unlink()
        self.assertEqual(result, subprocess.check_output([*cli, "verify", str(self.archive)]))
        self.assertEqual(counter.read_text(), "111")

    def test_invalid_options_and_existing_directories(self):
        with self.assertRaises(FileExistsError):
            generate(self.root, self.plan)
        with self.assertRaises(ValueError):
            generate(self.archive, self.plan, teacher=lambda _: {}, teacher_id="total_time")
        with self.assertRaises(ValueError):
            generate(self.archive, self.plan, strategies=["repeat", "repeat"])
        with self.assertRaises(ValueError):
            generate(self.archive, self.plan, attempts=2)
        with self.assertRaises(ValueError):
            prepare_rl(None, self.root, "0" * 64)
        with self.assertRaises(ValueError):
            prepare_rl(self.archive, self.root, plan=self.plan)
        for plan in (DataPlan(True, 2), DataPlan(0, 1), DataPlan(2, 0), DataPlan(2, 1, -1)):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                plan.split()


if __name__ == "__main__":
    unittest.main()
