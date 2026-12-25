"""Verify the Research Preview distribution and its local log contract."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest

from labdojo.cli.core import Core
from labdojo.cli.fingerprint import (
    cli_evaluation_version, cli_fingerprint_files, cli_public_evaluation_version, fingerprint_files,
)
from labdojo.cli.replay import ReplayError, replay_jsonl
from labdojo.cli.session import Session
from labdojo.paths import ROOT

# Freeze the research preview separately from official evaluations.
PREVIEW_FILES = 409
PREVIEW_SHA256 = "8a18ddef3417d189ef328fa8ca8bc72eeeb606d05e68dd15150fda59abed3b31"
DISPATCH_SHA256 = "27c8ad55938efa86b8054c65d0d2620846ad71535a10ded4bf5a705fa5f220db"


def validate_release(files, read):
    if len(files) != PREVIEW_FILES or len(set(files)) != PREVIEW_FILES:
        raise ValueError("Runtime file list differs from the preview release")
    digest = hashlib.sha256()
    for name in sorted(files):
        data = read(name)
        digest.update(name.encode() + bytes([0]) + hashlib.sha256(data).digest())
    if digest.hexdigest() != PREVIEW_SHA256:
        raise ValueError("Runtime content differs from the preview release")


class SourceChecks(unittest.TestCase):
    def test_frozen_identity(self):
        files = cli_fingerprint_files()
        validate_release(files, lambda name: (ROOT / name).read_bytes())
        self.assertEqual(cli_evaluation_version(), PREVIEW_SHA256)
        self.assertEqual(cli_public_evaluation_version(), PREVIEW_SHA256)

    def test_missing_and_tampered_input(self):
        files = cli_fingerprint_files()
        with self.assertRaisesRegex(ValueError, "file list"):
            validate_release(files[1:], lambda name: (ROOT / name).read_bytes())
        with self.assertRaisesRegex(ValueError, "content"):
            validate_release(files, lambda name: b"changed" if name == "cli/core.py" else (ROOT / name).read_bytes())

    def test_train_runtime_and_teaching_task(self):
        modules = {
            "train/__init__.py", "train/__main__.py", "train/batch.py", "train/cli.py",
            "train/demo.py", "train/dispatch.py", "train/env.py", "train/pool.py",
            "train/rewards.py", "train/rollout.py", "train/sampler.py", "train/traces.py",
            "train/adapters/__init__.py", "train/adapters/dialogue.py", "train/adapters/recipe.py",
            "train/adapters/verl.py", "train/adapters/verl_grpo.py",
            "train/data_cli.py", "train/demonstrations.py", "train/scenarios.py",
            "train/selection.py", "train/sft_data.py", "train/teacher.py",
            "train/adapters/local_chat.py", "train/adapters/sft.py",
            "train/adapters/trl_env.py", "train/adapters/trl_sft.py",
        }
        files = cli_fingerprint_files()
        self.assertEqual({name for name in files if name.startswith("train/")}, modules)
        with self.assertRaisesRegex(ValueError, "content"):
            validate_release(files, lambda name: b"changed" if name == "train/env.py" else (ROOT / name).read_bytes())

        # Teaching files are verified separately and stay out of the Harbor runtime.
        task = "train/tasks/dispatch/"
        names = ("instruction.md", "instruction.zh.md", "task.py", "task.toml")
        found = {p.relative_to(ROOT).as_posix() for p in (ROOT / "train").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(found, modules | {task + name for name in names})
        digest = hashlib.sha256()
        for name in names:
            content = (ROOT / task / name).read_bytes()
            digest.update(name.encode() + bytes([0]) + hashlib.sha256(content).digest())
        self.assertEqual(digest.hexdigest(), DISPATCH_SHA256)

    def test_private_config_does_not_change_public_digest(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.toml"

            def fingerprints(label, seed):
                path.write_text(f"[public]\nlabel = '{label}'\n[hidden]\nseed = {seed}\n", encoding="utf-8")
                return fingerprint_files([path]), fingerprint_files([path], public_only=True)

            content, public = fingerprints("a", 1)
            other, other_public = fingerprints("a", 2)
            self.assertNotEqual(content, other)
            self.assertEqual(public, other_public)
            self.assertNotEqual(public, fingerprints("b", 2)[1])

    def test_reader_example_only(self):
        expected = {"__init__.py", "reader.py", "reader_profile.py", "reader_timing.py"}
        package = ROOT / "calibration"
        actual = {p.relative_to(package).as_posix() for p in package.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(actual, expected)
        self.assertTrue({"calibration/" + name for name in expected} <= set(cli_fingerprint_files()))
        for relative in ("simulator/parameters", "simulator/calibrated"):
            self.assertFalse((ROOT / relative).exists(), relative)

    def test_preview_inputs(self):
        for relative in ("cli/scenarios", "cli/layouts", "specs/task_briefs.json", "evaluation", "pilots", "task_plugins"):
            self.assertFalse((ROOT / relative).exists(), relative)
        for path in ROOT.rglob("*.toml"):
            with path.open("rb") as src:
                self.assertNotIn("hidden", tomllib.load(src), path.name)

    def test_receipts_and_strict_replay(self):
        session = Session()
        for tokens in (["task"], ["describe", "reader", "--available"], ["status"]):
            self.assertTrue(Core.execute(session, tokens, interface="cli").ok)
        session.close()
        public = session.log.public_entries()
        self.assertTrue(public)
        for row in public:
            self.assertFalse(set(row) & {"hidden_state", "input_manifest", "final_state"})
            self.assertNotIn("seed", row["source"])
            self.assertEqual(row["source"]["evaluation_version"], PREVIEW_SHA256)
        log = session.evaluator_jsonl()
        self.assertEqual(replay_jsonl(log).task, "preview")
        records = [json.loads(line) for line in log.splitlines()]
        records[0]["source"]["evaluation_version"] = "0" * 64
        with self.assertRaises(ReplayError):
            replay_jsonl("\n".join(map(json.dumps, records)) + "\n")


if __name__ == "__main__":
    unittest.main()
