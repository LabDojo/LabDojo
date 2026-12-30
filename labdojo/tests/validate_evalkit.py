"""End-to-end tests for the authoring API, CLI and the Harbor handoff."""

import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

from labdojo import REQUIRED_CHECKS
from labdojo.calibration.reader import demo
from labdojo.evalkit import cli, driver, server, storage
from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import ROOT, Task, canonical, digest, init, parse, read_files

MEASURE = {"op": "act", "id": "m", "action": {"command": "weigh"}}


def example(name="balance"):
    return Task.load(read_files(ROOT / "examples" / name))


class Evaluation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "author"
        self.run_dir = self.root / "trial"
        init(self.task, "balance")

    def invoke(self, *args, rc=0):
        with redirect_stdout(StringIO()) as out:
            actual = cli.main(list(map(str, args)))
        self.assertEqual(actual, rc, out.getvalue()[:300])
        return parse(out.getvalue())

    def test_installed_entry_and_exact_package(self):
        files = {"__init__", "task", "engine", "driver", "client", "server", "storage", "harbor", "cli"}
        expected = {f"{m}.py" for m in files} | {"README.md", "README.zh.md"}
        entries = {"balance", "colorimeter", "queue", "reader", "labworld-transfer"}
        expected |= {f"examples/{name}/{file}" for name in entries for file in
                     ("task.py", "task.toml", "instruction.md", "instruction.zh.md")}
        expected |= {f"world/{m}.py" for m in (
            "__init__", "audit", "cli", "client", "faults", "harbor", "recovery", "reference", "runtime", "server",
            "spec", "swatches", "trial",
        )} | {"world/dual-reader-v1.toml", "world/catalog-98-v1.toml"}
        actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(actual, expected)
        for relative in expected:
            self.assertGreater((ROOT / relative).stat().st_size, 0)
        cmd = [sys.executable, "-B", "-m", "labdojo", "eval"]
        output = subprocess.check_output(cmd + ["list"], cwd=ROOT.parent.parent)
        self.assertEqual({t["id"] for t in parse(output)["examples"]}, entries)

    def test_examples_and_replay(self):
        statuses = set()
        for name in ("balance", "colorimeter", "queue", "reader"):
            task = example(name)
            self.assertNotEqual(task.brief("en"), task.brief("zh"))
            for seed in (0, 1, 11, 18):
                with self.subTest(name=name, seed=seed):
                    run = driver.play(Trial(task, seed=seed, lang="zh"))
                    self.assertTrue(run.grade()["strict_pass"])
                    self.assertEqual(Trial.replay(run.record()).record(), run.record())
                    if name == "queue":
                        statuses.add(run.events[0]["observation"]["s2_status"])
                        self.assertEqual(run.used["time_s"], max(run.answer["finish_times_s"].values()))
                    if name == "colorimeter":
                        self.assertEqual(run.used, {"actions": 2, "time_s": 16, "reads": 6})
                        self.assertEqual([e["observation"]["finished_s"] for e in run.events], [8, 16])
        self.assertEqual(statuses, {"ready", "drifted"})

    def test_no_credit_for_guessing(self):
        for name in ("balance", "colorimeter", "queue", "reader"):
            run = Trial(example(name), seed=11)
            correct = driver.play(Trial(run.task, seed=11)).answer
            run.request({"op": "submit", "id": "blind", "answer": correct})
            self.assertFalse(run.grade()["strict_pass"])
            self.assertEqual(run.grade()["score"], 0)

    def test_labworld_requires_the_registered_package_before_execution(self):
        folder = self.root / "world"
        init(folder, "labworld-transfer")
        original = read_files(folder)
        self.assertTrue(Task.load(original).native_world)
        for name in original:
            changed = {**original, name: original[name] + "\n"}
            if name == "task.py":
                changed[name] = "raise AssertionError('unregistered code ran')\n"
            path = folder / name
            path.write_bytes(changed[name].encode())
            for trust in (None, folder):
                with self.subTest(name=name, trust=trust), self.assertRaisesRegex(ValueError, "exact registered"):
                    Task.load(changed, trust=trust)
            path.write_bytes(original[name].encode())
        with self.assertRaisesRegex(ValueError, "trust-task"):
            Task.load({**original, "task.toml": original["task.toml"].replace("labworld-transfer", "other")})

    def test_native_transfer_resume_and_replay(self):
        task = self.root / "world"
        self.invoke("init", task, "--example", "labworld-transfer")
        initial = self.invoke("open", task, "--out", self.run_dir, "--seed", 11)
        self.assertTrue({"identity", "world", "state", "carrier_ports", "files"}.isdisjoint(initial))
        target = {"carrier": "P1", "to": "clariostar_2.tray"}
        args = ("--run", self.run_dir)
        self.invoke("act", canonical({"command": "path", **target}), *args)
        move = ("act", canonical({"command": "transfer", **target}), "--id", "move", *args)
        receipt = self.invoke(*move)
        self.assertEqual(self.invoke(*move), receipt)
        cost = receipt["event"]["cost"]
        self.assertEqual((cost["actions"], cost["moves"], cost["time_s"]), (6, 6, 10.25))
        self.assertEqual(len(self.invoke("resume", *args)["events"]), 2)
        self.invoke("submit", canonical(target), *args)
        result = self.invoke("verify", self.run_dir)
        self.assertTrue(result["strict_pass"])
        record = parse((self.run_dir / "record.json").read_bytes())
        record["identity"]["world"]["layout_sha256"] = "0" * 64
        del record["sha256"]
        record["sha256"] = digest(record)
        with self.assertRaisesRegex(ValueError, "task or protocol version mismatch"):
            Trial.replay(record)

    def test_native_transfer_requires_arrival_and_discards_late_move(self):
        task = example("labworld-transfer")
        preview = Trial(task, seed=11)
        self.addCleanup(preview.close)
        preview.request(driver.request(driver.reference(preview), "route"))
        preview.request({"op": "submit", "id": "guess", "answer": task.parameters})
        self.assertFalse(preview.grade()["strict_pass"])
        move = {"op": "act", "id": "move", "action": {"command": "transfer", **task.parameters}}
        limited = Trial(task, seed=11, overrides={"moves": 5})
        self.addCleanup(limited.close)
        before = digest(limited.state)
        self.assertEqual(limited.request(move)["error"], "budget")
        self.assertEqual((digest(limited.state), sum(limited.used.values())), (before, 0))
        late = Trial(task, seed=11, overrides={"wall_s": 1}, started_ms=0)
        self.addCleanup(late.close)
        with patch("labdojo.evalkit.engine.now_ms", side_effect=[0, 1000]):
            receipt = late.request(move)
        self.assertEqual(receipt["resource"], "wall_s")
        self.assertEqual(late.state["carrier_ports"]["P1"], ["bench", "start"])
        self.assertEqual((late.events, sum(late.used.values())), ([], 0))
        replayed = Trial.replay(late.record())
        self.addCleanup(replayed.close)
        self.assertEqual(replayed.record(), late.record())

    def test_stage_retry_resume_and_seal(self):
        trial = self.run_dir
        initial = self.invoke("open", self.task, "--seed", 11, "--out", trial, "--lang", "zh")
        self.assertTrue({"seed", "grade", "state", "files", "answer"}.isdisjoint(initial))
        args = ("--run", trial)
        self.assertFalse(self.invoke("act", "{}", "--id", "bad", *args, rc=2)["ok"])
        first = self.invoke("act", '{"command":"weigh"}', "--id", "w", *args)
        self.invoke("stage", "report", "--id", "s", *args)
        self.assertEqual(first, self.invoke("act", '{"command":"weigh"}', "--id", "w", *args))
        self.assertIn("already used", self.invoke("act", "{}", "--id", "w", *args, rc=2)["error"])
        view = self.invoke("resume", *args)
        self.assertEqual((view["stage"], len(view["events"])), ("report", 1))
        self.assertEqual(self.invoke("budget", *args)["remaining"]["reads"], 1)
        self.invoke("verify", trial, rc=2)
        send = ("submit", '{"offset_mg":0}', "--id", "final", *args)
        receipt = self.invoke(*send)
        self.assertEqual(set(receipt), {"ok", "id", "status"})
        before = (trial / "record.json").read_bytes()
        self.assertEqual(receipt, self.invoke(*send))
        self.invoke("stage", "retry", *args, rc=2)
        self.invoke("submit", "{}", *args, rc=2)
        result = self.invoke("verify", trial)
        self.assertTrue(result["strict_pass"])
        self.assertEqual(result, self.invoke("verify", trial, "--expected", result["sha256"]))
        self.invoke("verify", trial, "--expected", "0" * 64, rc=2)
        self.assertEqual((trial / "record.json").read_bytes(), before)
        if os.name == "posix":
            self.assertFalse((trial / "record.json").stat().st_mode & 0o077)

    def test_task_description_is_a_snapshot(self):
        task = example()
        saved = parse(canonical(task.description("en")))
        view = task.description("en")
        view["task"]["id"] = "edited"
        view["budget"]["reads"] = 0
        view["parameters"]["weight_mg"] = 0
        self.assertEqual(task.description("en"), saved)

    def test_record_snapshot_survives_later_requests(self):
        run = Trial(example(), seed=11)
        first = run.record()
        expected = parse(canonical(first))
        self.assertTrue(run.request(MEASURE)["ok"])
        self.assertEqual(first, expected)
        self.assertEqual(Trial.replay(first).record(), expected)
        self.assertEqual(run.record(), Trial.replay(run.record()).record())

    def test_trial_snapshots_do_not_mutate_live_state(self):
        run = driver.play(Trial(example(), seed=11))
        expected = parse(canonical(run.record()))
        record = run.record()
        record["identity"]["seed"] = 18
        record["files"]["instruction.md"] = "changed"
        record["journal"][0]["receipt"]["event"]["observation"]["reading_mg"] = 5
        report = run.grade()
        report["task"]["id"] = "changed"
        report["resources"]["limits"]["reads"] = 0
        budget = run.budget()
        budget["limits"]["time_s"] = 1
        self.assertEqual(run.record(), expected)
        self.assertEqual(Trial.replay(run.record()).record(), expected)

    def test_trial_freezes_budget_overrides(self):
        overrides = {"reads": 1}
        run = Trial(example(), seed=11, overrides=overrides)
        overrides["reads"] = 0
        self.assertTrue(run.request(MEASURE)["ok"])
        self.assertEqual(run.identity["overrides"], {"reads": 1})
        self.assertEqual(run.record(), Trial.replay(run.record()).record())

    def test_loaded_task_freezes_input_files(self):
        files = read_files(ROOT / "examples" / "balance")
        task = Task.load(files)
        original = dict(files)
        files["instruction.md"] = "changed"
        self.assertEqual(task.files, original)

    def test_replayed_trial_freezes_input_files(self):
        run = driver.play(Trial(example(), seed=11))
        record = run.record()
        expected = parse(canonical(record))
        resumed = Trial.replay(record)
        record["files"]["instruction.md"] = "changed again"
        self.assertEqual(resumed.record(), expected)
        self.assertEqual(run.record(), expected)

    def test_rejected_step_rolls_back_even_after_mutation(self):
        run = Trial(example("queue"), overrides={"reads": 0})
        before = digest(run.state)
        result = run.request({**MEASURE, "action": {"type": "inspect"}})
        self.assertEqual(result["resource"], "reads")
        self.assertTrue({"event", "_next"}.isdisjoint(result))
        self.assertEqual(digest(run.state), before)
        self.assertEqual(sum(run.used.values()), 0)
        action = {"type": "run", "carrier": "C1", "station": "S1"}
        self.assertTrue(run.request({"id": "r", "op": "act", "action": action})["ok"])
        self.assertEqual(run.used["actions"], 1)
        self.assertEqual(run.state["clock"], run.used["time_s"])
        self.assertEqual(run.record(), Trial.replay(run.record()).record())
        for resource, limit in (("time_s", 1), ("actions", 1)):
            trial = Trial(example(), overrides={resource: limit})
            if resource == "actions":
                trial.request(MEASURE)
            self.assertEqual(trial.request({**MEASURE, "id": "two"})["resource"], resource)

    def test_time_spent_between_stages_counts(self):
        with patch("labdojo.evalkit.engine.now_ms", return_value=100):
            run = Trial(example(), overrides={"wall_s": 1})
            run.request({"op": "stage", "id": "s", "name": "continue"})
        with patch("labdojo.evalkit.engine.now_ms", return_value=1100):
            self.assertEqual(run.request(MEASURE)["resource"], "wall_s")
        self.assertEqual((run.status, run.used["reads"], run.grade()["score"]), ("timeout", 0, 0))
        self.assertEqual(Trial.replay(run.record()).record(), run.record())

    def test_grade_and_charges_are_host_validated(self):
        task = example()
        for cost in ({"unknown": 0}, {"time_s": -1}, {"reads": True}, {"actions": 0}, {"wall_s": 1},
                     {"time_s": True}, {"time_s": float("nan")}, {"time_s": float("inf")},
                     {"time_s": "1"}, {"time_s": -0.5}, {"reads": 0.5}):
            task.code.step = lambda s, a: (s, {}, cost)
            with self.assertRaisesRegex(ValueError, "resource charge"):
                Trial(task).request(MEASURE)
        for score in (True, 2, -0.1, float("nan")):
            task.code.grade = lambda s, e, a: {"passed": True, "score": score, "details": {}}
            run = Trial(task)
            run.request({"op": "submit", "id": "s", "answer": {}})
            with self.assertRaises(ValueError):
                run.record()

    def test_fractional_time_accumulates_exactly(self):
        task = example()
        task.code.step = lambda s, a: (s, {}, {"time_s": 0.1})
        trial = Trial(task, overrides={"actions": 12, "time_s": 1})
        for i in range(10):
            self.assertTrue(trial.request({**MEASURE, "id": str(i)})["ok"])
        self.assertEqual(trial.budget()["remaining"]["time_s"], 0)
        task.code.step = lambda s, a: (s, {}, {"time_s": 0.000001})
        self.assertEqual(trial.request(MEASURE)["resource"], "time_s")
        self.assertEqual(trial.used["actions"], 10)

    def test_forged_receipt_grade_and_runtime(self):
        trial = driver.play(Trial(example()))
        for field in ("receipt", "score", "clock", "runtime", "state"):
            doc = trial.record()
            doc = parse(canonical(doc))
            if field == "receipt":
                doc["journal"][0]["receipt"]["event"]["observation"]["reading_mg"] += 1
            elif field == "score":
                doc["report"]["score"] = 0.1
            elif field == "clock":
                doc["journal"][-1]["at_ms"] = -1
            elif field == "runtime":
                doc["identity"]["runtime"] = "1" * 64
            else:
                doc["state_sha256"] = "2" * 64
            del doc["sha256"]
            doc["sha256"] = digest(doc)
            with self.subTest(field=field), self.assertRaises(ValueError):
                Trial.replay(doc)

    def test_reviewed_custom_grader_and_private_counter(self):
        code, cfg = (self.task / name for name in ("task.py", "task.toml"))
        code.write_text(code.read_text().replace("int(passed)", "0.75 if passed else 0")
                        .replace('"reads": 1', '"reads": 1, "tickets": 1'))
        cfg.write_text(cfg.read_text().replace("[budget]", "[budget]\ntickets = 1")
                       .replace('"balance"', '"my_balance"'))
        trust = ("--trust-task", self.task)
        self.assertIn("--trust-task", self.invoke("check", self.task, rc=2)["error"])
        self.assertEqual(self.invoke("check", self.task, *trust)["task"]["id"], "my_balance")
        report = self.invoke("run", self.task, "--out", self.run_dir, *trust)
        self.assertEqual(report["resources"]["remaining"]["tickets"], 0)
        self.assertEqual(report["score"], 0.75)
        self.assertEqual(self.invoke("verify", self.run_dir, *trust), report)
        self.invoke("verify", self.run_dir, rc=2)
        code.write_text("raise SystemExit('a different module must never execute')\n")
        self.assertIn("differs", self.invoke("verify", self.run_dir, *trust, rc=2)["error"])

    def test_invalid_inputs_and_sealed_no_submission(self):
        for payload in ('{"x":1,"x":2}', '[NaN]', '1e999'):
            with self.assertRaises(ValueError):
                parse(payload)
        for item in ("time_s=0", "wall_s=-1", "new_field=2", "model_calls=1"):
            self.invoke("open", self.task, "--limit", item, "--out", self.run_dir, rc=2)
        self.assertFalse(self.run_dir.exists())
        self.invoke("open", self.task, "--out", self.run_dir)
        self.invoke("open", self.task, "--out", self.run_dir, rc=2)
        report = self.invoke("verify", self.run_dir, "--finish")
        self.assertEqual((report["status"], report["strict_pass"]), ("no_submission", False))
        self.assertEqual(report, self.invoke("verify", self.run_dir, "--finish"))

    def test_scripts_verify_metrics_and_reject_mixed_runs(self):
        script = self.root / "decisions.jsonl"
        script.write_text('{"action":{"command":"weigh"}}\n{"submit":{"offset_mg":0}}\n')
        a, b = self.run_dir, self.root / "second"
        for seed, folder in ((11, a), (18, b)):
            result = self.invoke("run", self.task, "--seed", seed, "--out", folder, "--actions", script)
            self.assertEqual(result["strict_pass"], seed == 11)
        summary = self.invoke("metrics", a, b)
        self.assertEqual((summary["n"], summary["passed"], summary["pass_rate"]), (2, 1, 0.5))
        self.invoke("metrics", a, a, rc=2)
        self.assertIn("cannot pool", self.invoke("metrics", a, self._reference(), rc=2)["error"])
        script.write_text('{"submit":{}}\n{"action":{}}\n')
        self.invoke("run", self.task, "--out", self.root / "trailing", "--actions", script, rc=2)

    def _reference(self):
        folder = self.root / "reference"
        self.invoke("run", self.task, "--out", folder)
        return folder

    def test_command_meter_and_adapter_error(self):
        agent = self.root / "one turn.py"
        agent.write_text('''import json, sys
v = json.load(sys.stdin)
assert "seed" not in v and "state" not in v
if not v["events"]:
    print('{"action":{"command":"weigh"}}')
else:
    print(json.dumps({"submit": {"offset_mg": v["events"][0]["observation"]["reading_mg"]
                                    - v["parameters"]["weight_mg"]}}))
''')
        command = shlex.join([sys.executable, "-I", "-B", str(agent)])
        args = ("run", self.task, "--agent-command", command)
        self.invoke(*args, "--out", self.run_dir, rc=2)
        for limit in (0, 1, 2):
            folder = self.root / str(limit)
            report = self.invoke(*args, "--model", "example/v1", "--out", folder,
                                 "--limit", f"model_calls={limit}")
            self.assertEqual(report["strict_pass"], limit == 2)
            self.assertEqual(report["adapter_calls"], limit)
            self.assertEqual(report["status"], "call_limit" if limit < 2 else "submitted")
            self.assertNotIn(command, (folder / "record.json").read_text())
        agent.write_text("raise SystemExit(5)\n")
        self.invoke(*args, "--out", self.run_dir, "--model", "example/v2", rc=2)
        self.assertIsNone(storage.load(self.run_dir).record()["report"])
        self.invoke("verify", self.run_dir, rc=2)

    def test_adapter_launch_failure_does_not_spend_a_call(self):
        missing = self.root / "absent adapter"
        args = ("run", self.task, "--agent-command", shlex.join([str(missing)]),
                "--model", "demo/v1", "--out", self.run_dir, "--limit", "model_calls=2")
        self.invoke(*args, rc=2)
        trial = storage.load(self.run_dir)
        self.assertEqual(trial.status, "open")
        self.assertEqual(trial.journal, [])
        self.assertEqual(trial.budget()["remaining"]["model_calls"], 2)
        report = self.invoke("verify", self.run_dir, "--finish")
        self.assertEqual(report["status"], "no_submission")
        self.assertEqual(report["adapter_calls"], 0)
        self.assertEqual(report["resources"]["used"]["model_calls"], 0)
        self.assertEqual(report, self.invoke("verify", self.run_dir))

    def test_adapter_budget_denied_before_launch_and_charged_before_input(self):
        agent = self.root / "adapter.py"
        marker = self.root / "started"
        agent.write_text("""import json, pathlib, sys
marker, record = map(pathlib.Path, sys.argv[1:])
with marker.open("a") as f:
    f.write("x")
view = json.load(sys.stdin)
assert view["budget"]["used"]["model_calls"] == 1
assert json.loads(record.read_bytes())["journal"][-1]["request"]["op"] == "call"
raise SystemExit(5)
""")
        command = shlex.join([sys.executable, "-I", "-B", str(agent), str(marker),
                              str(self.run_dir / "record.json")])
        args = ("run", self.task, "--agent-command", command, "--model", "demo/v1")
        denied = self.invoke(*args, "--limit", "model_calls=0", "--out", self.root / "denied")
        self.assertEqual((denied["status"], denied["adapter_calls"]), ("call_limit", 0))
        self.assertFalse(marker.exists())
        failure = self.invoke(*args, "--limit", "model_calls=1", "--out", self.run_dir, rc=2)
        self.assertIn("adapter exited 5", failure["error"])
        self.assertEqual(marker.read_text(), "x")
        self.assertIsNone(storage.load(self.run_dir).record()["report"])
        report = self.invoke("verify", self.run_dir, "--finish")
        self.assertEqual(report["adapter_calls"], 1)
        self.assertEqual(report["resources"]["remaining"]["model_calls"], 0)
        self.assertEqual(report, self.invoke("verify", self.run_dir))

    def test_started_adapter_timeout_is_charged_once(self):
        agent, lock = self.root / "wrapper.py", self.root / "worker.lock"
        agent.write_text("""import os, subprocess, sys, time
if os.name == "posix" and len(sys.argv) == 2:
    subprocess.run([sys.executable, "-I", "-B", __file__, sys.argv[1], "worker"], check=True)
else:
    with open(sys.argv[1], "w") as output:
        if os.name == "posix":
            import fcntl
            fcntl.flock(output, fcntl.LOCK_EX)
        print("started", file=output, flush=True)
        time.sleep(5)
""")
        cmd = shlex.join([sys.executable, "-I", "-B", str(agent), str(lock)])
        result = self.invoke("run", self.task, "--agent-command", cmd, "--model", "demo/v1",
                             "--out", self.run_dir, "--limit", "model_calls=2", "--limit", "wall_s=1")
        self.assertEqual((result["status"], result["adapter_calls"]), ("timeout", 1))
        self.assertEqual(result["resources"]["remaining"]["model_calls"], 1)
        self.assertEqual(lock.read_text().strip(), "started")
        if os.name == "posix":
            # A worker that outlives its wrapper retains the lock after the timeout.
            import fcntl
            import time
            with lock.open("r+") as handle:
                deadline = time.monotonic() + 1
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            self.fail("adapter worker survived the timeout")
                        time.sleep(0.01)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("adapter ran during replay")):
            self.assertEqual(result, self.invoke("verify", self.run_dir))

    def test_no_reference_and_optional_translation(self):
        path = self.task / "task.py"
        path.write_text(path.read_text().split("def reference(")[0])
        (self.task / "instruction.zh.md").unlink()
        trust = ("--trust-task", self.task)
        result = self.invoke("check", self.task, "--lang", "zh", *trust)
        self.assertFalse(result["reference"])
        self.assertEqual(result["instructions"], (self.task / "instruction.md").read_text())
        self.invoke("run", self.task, "--out", self.run_dir, *trust, rc=2)
        self.assertFalse(self.run_dir.exists())
        self.invoke("open", self.task, "--out", self.run_dir, "--seed", 11, *trust)
        self.invoke("act", '{"command":"weigh"}', "--run", self.run_dir, *trust)
        self.invoke("submit", '{"offset_mg":0}', "--run", self.run_dir, *trust)
        self.assertTrue(self.invoke("verify", self.run_dir, *trust)["strict_pass"])
        if "evalkit" in REQUIRED_CHECKS:
            out = self.root / "no-oracle"
            self.assertFalse(self.invoke("export-harbor", self.task, "--out", out, *trust)["oracle"])
            self.assertFalse((out / "solution").exists())
            self.assertEqual((out / ".gitignore").read_text().splitlines(), ["*"])
            self.assertEqual(tomllib.loads((out / "task.toml").read_text())["metadata"]["labdojo_model"],
                             "external")

    def test_server_rejects_host_operations_and_verifies_record(self):
        trial = Trial(example(), mode="harbor")
        for op in ("verify", "call", "finish", "unknown"):
            with self.assertRaises(ValueError):
                server.dispatch(trial, {"op": op, "id": "bad", "token": "wrong"}, "secret")
        self.assertFalse(trial.journal)
        msg = {"op": "verify", "token": "secret"}
        record = server.dispatch(trial, msg, "secret")
        self.assertEqual(record["report"]["status"], "no_submission")
        self.assertEqual(server.dispatch(trial, msg, "secret"), record)

    def test_partial_message_cannot_delay_verification(self):
        async def check():
            trial = Trial(example(), mode="harbor")

            async def connect():
                host, peer = socket.socketpair()
                reader, writer = await asyncio.open_connection(sock=host)
                work = asyncio.create_task(server.handle(reader, writer, trial=trial, token="secret"))
                client_reader, client_writer = await asyncio.open_connection(sock=peer)
                return client_reader, client_writer, work

            slow, sender, first = await connect()
            verification, verifier, second = await connect()
            try:
                sender.write(b'{"op":"act",')
                await sender.drain()
                verifier.write(b'{"op":"verify","token":"secret"}\n')
                reply = parse(await asyncio.wait_for(verification.readline(), 2))
                self.assertEqual(reply["report"]["status"], "no_submission")
                self.assertFalse(first.done())
                sender.write(b'"id":"late","action":{"command":"weigh"}}\n')
                self.assertFalse(parse(await asyncio.wait_for(slow.readline(), 2))["ok"])
                self.assertEqual(trial.record(), reply)
            finally:
                sender.close()
                verifier.close()
                await asyncio.gather(first, second, sender.wait_closed(), verifier.wait_closed())
        asyncio.run(check())

    def test_harbor_export_boundaries(self):
        folder = self.root / "task-out"
        args = ("export-harbor", self.task, "--out", folder, "--lang", "zh")
        if "evalkit" not in REQUIRED_CHECKS:
            self.assertIn("Research Preview", self.invoke(*args, rc=2)["error"])
            self.assertFalse(folder.exists())
            return
        (self.task / "unrelated.txt").write_text("do not export")
        out = self.invoke(*args)
        self.assertTrue(out["oracle"])
        self.assertEqual((folder / ".gitignore").read_text().splitlines(), ["*"])
        # Git is optional for an installed preview. Exercise an ordinary new repository when available.
        if shutil.which("git"):
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=self.root, env=env, text=True)

            git("init", "--quiet")
            (self.root / "notes.txt").write_text("visible alongside the export")
            self.assertEqual(git("status", "--porcelain", "--untracked-files=all",
                                 "--", folder.name, "notes.txt"), "?? notes.txt\n")
        config = tomllib.loads((folder / "task.toml").read_text())
        self.assertEqual(config["agent"]["user"], "agent")
        self.assertEqual(config["metadata"]["labdojo_protocol"], "0.1")
        self.assertIn("砝码", (folder / "instruction.md").read_text(encoding="utf-8"))
        env = folder / "environment"
        host = env / "engine"
        self.assertEqual({p.name for p in (host / "task").iterdir()}, set(read_files(self.task)))
        self.assertEqual((env / ".dockerignore").read_text().splitlines(), ["*", "!Dockerfile", "!labdojo"])
        self.assertNotIn(parse((host / "host.json").read_bytes())["token"], (env / "labdojo").read_text())
        with tarfile.open(host / "runtime.tar") as tar:
            manifest = {f.name: sha256(tar.extractfile(f).read()).hexdigest() for f in tar}
        self.assertEqual(manifest, parse((host / "runtime.json").read_bytes()))
        self.assertIn("labdojo/evalkit/server.py", manifest)
        self.assertFalse(any(p.startswith(("labdojo/evaluation/", "labdojo/pilots/", "labdojo/tests/"))
                             for p in manifest))
        self.invoke(*args, rc=2)


class ReaderProfileTests(unittest.TestCase):
    invoke = Evaluation.invoke

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = self.root / "demo/profile.json"
        self.data = demo(self.profile.parent)["profile"]
        self.task = self.root / "reader"
        self.out = self.root / "out"
        init(self.task, "reader")

    def test_direct_cli_run_and_verify_without_profile_file(self):
        def command(*args):
            cmd = [sys.executable, "-B", "-m", "labdojo", "eval", *map(str, args)]
            return parse(subprocess.check_output(cmd, cwd=ROOT.parent.parent))

        task = self.root / "new"
        command("init", task, "--example", "reader")
        check = command("check", task, "--profile", self.profile)
        report = command("run", "--profile", self.profile, task, "--out", self.out,
                         "--seed", 11, "--limit", "time_s=11")
        self.assertTrue(report["strict_pass"])
        self.assertEqual(report["profile_sha256"], digest(self.data))
        self.assertEqual(report["profile_schema"], "labdojo.reader-profile.v1")
        self.assertEqual(report["profile_source"], "synthetic")
        self.assertEqual(check["profile_sha256"], report["profile_sha256"])
        record = parse((self.out / "record.json").read_bytes())
        self.assertEqual(record["identity"]["profile"], self.data)
        self.assertNotIn(str(self.profile), canonical(record))
        self.profile.unlink()
        self.assertEqual(command("verify", self.out, "--expected", report["sha256"]), report)
        self.assertEqual(command("metrics", self.out)["profile_sha256"], digest(self.data))

    def test_same_plate_different_timing_and_budget_boundary(self):
        task = example("reader")
        runs = [driver.play(Trial(task, seed=11, profile=p, overrides={"time_s": limit}))
                for p, limit in ((None, 10), (self.data, 11), (self.data, 10), (None, 10))]
        for run, duration, n in zip(runs, [5, 5.5, 5.5, 5], [2, 2, 1, 2]):
            self.assertEqual(run.grade()["strict_pass"], n == 2)
            self.assertEqual(run.used, {"actions": n, "reads": 3 * n, "time_s": n * duration})
            for event in run.events:
                job = event["observation"]
                self.assertEqual(job["finished_s"] - job["started_s"], duration)
                self.assertEqual(event["cost"]["time_s"], duration)
                self.assertEqual(job["measurements"], runs[0].events[0]["observation"]["measurements"])
            self.assertEqual(Trial.replay(run.record()).record(), run.record())
        self.assertEqual(runs[0].events, runs[-1].events)
        self.assertNotIn("profile", runs[0].identity)
        self.assertEqual(runs[2].journal[1]["receipt"]["resource"], "time_s")
        self.assertNotIn("event", runs[2].journal[1]["receipt"])
        self.assertEqual(runs[2].state["completed"], 1)

    def test_workcell_identity_tracks_the_layout_used_by_sim(self):
        from labdojo.simulator.run_workcell import DEFAULT_LAYOUT

        task = example("reader")
        original = driver.play(Trial(task, seed=11, profile=self.data))
        pending = Trial(task, seed=11, profile=self.data)
        alternate = self.root / "alternate.toml"
        alternate.write_text(DEFAULT_LAYOUT.read_text().replace("noise_sd_od = 0.0", "noise_sd_od = 0.01"))
        open_path = Path.open

        def replace_layout(path, *args, **kwargs):
            return open_path(alternate if path == DEFAULT_LAYOUT else path, *args, **kwargs)

        with patch.object(Path, "open", replace_layout):
            changed = driver.play(Trial(task, seed=11, profile=self.data))
            self.assertNotEqual(original.answer, changed.answer)
            self.assertNotEqual(original.identity["runtime"], changed.identity["runtime"])
            self.assertEqual(original.profile_info(), changed.profile_info())
            with self.assertRaisesRegex(ValueError, "runtime mismatch"):
                Trial.replay(original.record())
            with self.assertRaisesRegex(ValueError, "runtime changed"):
                pending.request({"op": "act", "id": "first", "action": {"command": "read_absorbance"}})
            self.assertEqual(pending.used["actions"], 0)
            self.assertFalse(pending.journal)
            with self.assertRaisesRegex(ValueError, "cannot pool"):
                driver.metrics([original, changed])
        self.assertEqual(Trial.replay(original.record()).answer, original.answer)

    def test_sub_microsecond_overrun_cannot_round_down_to_a_pass(self):
        for seconds, allowed in ((5.4999999, True), (5.5, True), (5.5000001, False)):
            trial = driver.play(Trial(example("reader"), overrides={"time_s": 11},
                                      profile={**self.data, "seconds_per_read": seconds}))
            self.assertEqual(trial.grade()["strict_pass"], allowed)
            self.assertEqual(trial.used["time_s"], seconds * (2 if allowed else 1))
            self.assertEqual(Trial.replay(trial.record()).used, trial.used)

    def test_interactive_resume_uses_snapshot_and_keeps_host_data_private(self):
        view = self.invoke("open", self.task, "--profile", self.profile, "--out", self.out)
        self.profile.write_text("null")
        self.assertNotIn("profile", canonical(view))
        action = ("act", '{"command":"read_absorbance"}', "--run", self.out, "--id", "first")
        receipt = self.invoke(*action)
        self.assertEqual(self.invoke(*action), receipt)
        self.assertEqual(receipt["event"]["cost"]["time_s"], 5.5)
        self.invoke("stage", "repeat", "--run", self.out)
        resumed = self.invoke("resume", "--run", self.out)
        self.assertEqual(resumed["budget"]["remaining"]["time_s"], 6.5)
        for private in ("profile", "synthetic", "seconds_per_read", digest(self.data)):
            self.assertNotIn(private, canonical(resumed))
        self.invoke(*action[:-1], "second")
        self.assertEqual(self.invoke("budget", "--run", self.out)["used"]["time_s"], 11)
        self.assertFalse(self.invoke("verify", self.out, "--finish")["strict_pass"])

    def test_invalid_profile_and_unsupported_task_fail_before_creating_trial(self):
        scope = self.data["scope"]
        for field, wrong in (("layout_id", "other"), ("device_id", "other"), ("asset", "other"),
                             ("mode", "timed"), ("unit", "ms"), ("baseline_seconds_per_read", 8)):
            with self.subTest(field=field):
                self.profile.write_text(canonical({**self.data, "scope": {**scope, field: wrong}}))
                self.invoke("run", self.task, "--profile", self.profile, "--out", self.out, rc=2)
                self.assertFalse(self.out.exists())
        for text in ("null", "[]", '{"x":1,"x":2}', '{"x":NaN}',
                     canonical({**self.data, "schema": "unknown"}),
                     canonical({**self.data, "seconds_per_read": True})):
            self.profile.write_text(text)
            self.invoke("check", self.task, "--profile", self.profile, rc=2)
        self.profile.write_text(canonical(self.data))
        for name in ("colorimeter", "balance", "queue"):
            error = self.invoke("open", ROOT / "examples" / name, "--profile", self.profile,
                                "--out", self.out, rc=2)
            self.assertIn("does not support", error["error"])
            self.assertFalse(self.out.exists())

    def test_tampering_and_pooling(self):
        task = example("reader")
        run = driver.play(Trial(task, profile=self.data))
        for update_digest in (False, True):
            record = parse(canonical(run.record()))
            identity = record["identity"]
            identity["profile"]["seconds_per_read"] = 5.75
            if update_digest:
                identity["profile_sha256"] = digest(identity["profile"])
                record["report"]["profile_sha256"] = identity["profile_sha256"]
            del record["sha256"]
            record["sha256"] = digest(record)
            with self.assertRaisesRegex(ValueError, "replayed trial|profile digest"):
                Trial.replay(record)
        for other in (None, {**self.data, "source": "local"}, {**self.data, "seconds_per_read": 5}):
            with self.assertRaisesRegex(ValueError, "different calibration"):
                driver.metrics([run, driver.play(Trial(task, seed=1, profile=other))])
        result = driver.metrics([run, driver.play(Trial(task, seed=1, profile=self.data))])
        self.assertEqual((result["n"], result["profile_sha256"]), (2, digest(self.data)))

    def test_profile_is_private_and_pinned_for_harbor(self):
        args = ("export-harbor", self.task, "--profile", self.profile, "--out", self.out)
        if "evalkit" not in REQUIRED_CHECKS:
            self.assertIn("Research Preview", self.invoke(*args, rc=2)["error"])
            self.assertFalse(self.out.exists())
            return
        meta = self.invoke(*args)
        expected = digest(self.data)
        self.assertEqual(meta["profile_sha256"], expected)
        self.assertIn(expected, (self.out / "tests/test.sh").read_text())
        for name in ("environment/labdojo", "task.toml", "instruction.md", "solution/solve.sh"):
            public = (self.out / name).read_text()
            self.assertNotIn(expected, public)
            self.assertNotIn("seconds_per_read", public)
            self.assertNotIn(str(self.profile), public)
        self.profile.unlink()
        private = self.out / "environment/engine"
        host = parse((private / "host.json").read_bytes())
        task = Task.load(read_files(private / "task"))
        trial = driver.play(server.host_trial(host, task))
        self.assertEqual(trial.used["time_s"], 11)
        self.assertEqual(trial.identity["profile"], self.data)
        host["options"]["profile"]["seconds_per_read"] = 6
        with self.assertRaisesRegex(ValueError, "sidecar reader profile"):
            server.host_trial(host, task)
        del host["options"]["profile"]
        with self.assertRaisesRegex(ValueError, "sidecar reader profile"):
            server.host_trial(host, task)


def compare_harbor():
    """Optional real Docker test. The default installation check never starts a container."""
    import argparse
    from labdojo.evalkit.harbor import export
    parser = argparse.ArgumentParser(description=compare_harbor.__doc__)
    parser.add_argument("--harbor", required=True, help="Harbor executable")
    parser.add_argument("--example", choices=["balance", "colorimeter", "queue", "reader", "labworld-transfer"], default="queue")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--limit", action="append", default=[], metavar="RESOURCE=INTEGER")
    parser.add_argument("--expect-budget-rejection", action="store_true")
    parser.add_argument("--out", type=Path, required=True, help="new host-only directory")
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, mode=0o700)
    task = example(args.example)
    options = dict(seed=args.seed, profile=cli.read_profile(args.profile), overrides=cli.overrides(args.limit))
    run = driver.play(Trial(task, **options))
    storage.create(out / "local", run)
    export(Trial(task, mode="harbor", **options), out / "example")
    solve = out / "example/solution/solve.sh"
    with solve.open("a", encoding="utf-8") as script:
        script.write('\ntest "$(id -u)" != 0\ntest ! -r /work/host.json\ntest ! -r /work/task/task.py\n'
                     'echo verified-oracle-completed\n')
    with (out / "harbor.log").open("wb") as log:
        subprocess.run([args.harbor, "run", "-p", str(out / "example"), "-a", "oracle", "-e", "docker",
                        "--jobs-dir", str(out / "jobs"), "--job-name", "paired", "-n", "1", "--max-retries", "0"],
                       check=True, stdout=log, stderr=subprocess.STDOUT)
    verifier, = (out / "jobs/paired").glob("*/verifier")
    job = verifier.parent
    status = parse((job / "result.json").read_bytes())
    observed = storage.load(verifier)
    reward = parse((verifier / "reward.json").read_bytes())
    if (status.get("exception_info") or (job / "exception.txt").exists()
            or "verified-oracle-completed" not in (job / "agent/oracle.txt").read_text()
            or status["verifier_result"]["rewards"] != reward):
        raise ValueError("Harbor agent or verifier did not finish cleanly")
    def comparable(trial):
        report = trial.grade()
        # Host-finish IDs contain a unique trial ID in Harbor. Agent IDs must match exactly.
        receipts = [row["receipt"] if row["request"]["op"] != "finish"
                    else {**row["receipt"], "id": "finish"} for row in trial.journal]
        return canonical([trial.events, trial.state, trial.answer, trial.used, trial.limits, trial.profile_info(),
                          receipts,
                          {k: report[k] for k in ("status", "strict_pass", "score", "details")}])
    expected = not args.expect_budget_rejection
    if args.expect_budget_rejection and not any(
            row["receipt"].get("error") == "budget" for row in run.journal):
        raise ValueError("missing budget rejection")
    if (run.grade()["strict_pass"] != expected or comparable(observed) != comparable(run)
            or reward != {"strict_pass": int(expected), "score": run.grade()["score"]}):
        raise ValueError("standalone and Harbor records differ")
    print(canonical({"example": args.example, "seed": args.seed, "matched": True, "reward": reward}))


if __name__ == "__main__":
    if "--harbor" in sys.argv[1:]:
        compare_harbor()
    else:
        unittest.main()
