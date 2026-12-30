"""新工单必须实际经过统一世界、原生收据和独立复验。全程只用合成惰性样品。"""

import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from labdojo.evalkit import cli as eval_entry
from labdojo.evalkit import driver
from labdojo.evalkit.task import canonical, clone, digest, parse
from labdojo.evalkit.world import audit, cli, harbor, reference, server
from labdojo.evalkit.world.spec import Task, init
from labdojo.evalkit.world.trial import Trial, _native, render
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.unified_lab_clock import UnifiedLabClock


def invoke(*args, rc=0):
    out = io.StringIO()
    with redirect_stdout(out):
        actual = eval_entry.main(list(map(str, args)))
    if actual != rc:
        raise AssertionError((actual, out.getvalue()[:256]))
    return parse(out.getvalue())


def rehash(record):
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    return record


def altered(task, before, after):
    text = task.files["task.toml"]
    if before not in text:
        raise AssertionError(before)
    return Task.load({**task.files, "task.toml": text.replace(before, after)})


class WorldTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.small = self.root / "small"
        init(self.small, layout="dual-reader-v1")
        self.task = Task.read(self.small)

    def test_grade_detaches_task_metadata(self):
        run = Trial(self.task, mode="reference", seed=11)
        self.addCleanup(run.session.close)
        reference.play(run)
        saved = run.record()
        self.assertTrue(saved["report"]["strict_pass"])
        run.grade()["task"]["id"] = "edited"
        self.assertEqual(run.record(), saved)
        replayed = Trial.replay(run.record())
        self.addCleanup(replayed.session.close)
        self.assertEqual(replayed.record(), saved)

    def test_builtin_examples_keep_their_entry(self):
        folder = self.root / "custom"
        invoke("init", folder, "--example", "balance")
        self.assertTrue((folder / "task.py").is_file())
        self.assertIn("examples", invoke("list"))
        self.assertIn("layouts", invoke("world", "list"))

    def test_authoring_defaults_and_fail_closed(self):
        folder = self.root / "new"
        info = invoke("init", folder, "--lang", "zh", "--goal", "screen")
        self.assertEqual(set(f.name for f in folder.iterdir()), {"task.toml", "instruction.md", "instruction.zh.md"})
        self.assertEqual(info["world"]["layout"], "full-v2")
        self.assertEqual(info["task"]["version"], "10.0.0")
        self.assertEqual(info["world"]["transport_mode"], "auto")
        with self.assertRaisesRegex(ValueError, "registered layout"):
            altered(Task.read(folder), 'layout = "full-v2"', "")
        self.assertIn("limit_od", info["instructions"])
        self.assertEqual(invoke("list")["world"]["backend"], "unified")
        for before, after in (('backend = "unified"', ''), ('"unified"', '"workcell"'),
                              ('"dual-reader-v1"', '"../other"'), ("reads = 2", "reads = true"),
                              ("requests = 60", "requests = 0"), ('"B3"', '"A1"'), ('"A1"', '"A13"'),
                              ("450", "42"), ('"peak"', '"raw"'), ("[parameters]", 'step = "task.py"\n[parameters]')):
            with self.subTest(after=after), self.assertRaises(ValueError):
                altered(self.task, before, after)
        (folder/"task.py").write_text('raise AssertionError("arbitrary task module was executed")')
        self.assertIn("task.py", invoke("check", folder, rc=2)["error"])
        with patch.object(Task, "scenario", return_value={"public": {}}), patch(
                "labdojo.evalkit.world.trial.Session") as factory:
            with self.assertRaisesRegex(ValueError, "legacy"):
                Trial(self.task)
            factory.assert_not_called()

    def test_full_world_native_reference_no_legacy(self):
        folder = self.root / "full"
        init(folder, goal="screen", transport_mode="explicit")
        run = reference.play(Trial(Task.read(folder), seed=67, lang="en", mode="reference"))
        self.assertIsInstance(run.world, LabWorld)
        self.assertIsInstance(run.world.clock, UnifiedLabClock)
        self.assertIsNone(run.session.workcell)
        self.assertIs(run.session.unified_session.world, run.world)
        self.assertEqual(run.session.log.input_manifest()["world_backend"], "unified")
        inventory = run.journal[0]["receipt"]["result"]
        self.assertEqual(inventory["summary"]["devices"], 182)
        self.assertEqual(set(inventory["devices"]), {"clariostar_1", "clariostar_2"})
        self.assertEqual(run.world.material_version, 2)
        self.assertEqual([row["argv"][:2] for row in run.journal[1:3]], [["lab", "path"]] * 2)
        self.assertEqual([row["argv"][1] for row in run.journal[3:10]],
                         ["planar_motor_platform"] + ["maglev_line"] * 5 + ["arm_clariostar_1"])
        self.assertEqual(run.journal[9]["time_us"], 9_500_000)
        self.assertEqual(run.grade()["budget"]["remaining"]["moves"], 5)
        self.assertEqual(run.world.time_us, 14_500_000)
        self.assertIn("release_seq", run.journal[-2]["receipt"])
        self.assertTrue(Trial.replay(run.record()).grade()["strict_pass"])
        with patch.object(run.session, "workcell", object()):
            with self.assertRaisesRegex(ValueError, "LabWorld"):
                _native(run.session)

    def test_init_budget_uses_native_dispatch_and_rejects_bad_input(self):
        folder = self.root / "bounded"
        info = invoke("init", folder, "--limit", "moves=1", "--limit=time_s=12")
        self.assertEqual(info["world"]["layout"], "full-v2")
        self.assertEqual(info["budget"]["time_s"], 12)
        self.assertEqual(info["budget"]["moves"], 1)
        self.assertFalse((folder / "task.py").exists())
        task = Task.read(folder)
        with self.assertRaisesRegex(ValueError, "version"):
            altered(task, task.info["version"], "1.0.2")
        for opts in (["--limit", "reads=3", "--limit", "reads=2"], ["--limit", "cost=1"],
                     ["--limit", "wall_s=0"], ["--limit", "requests=513"], ["--limit", "moves=-1"]):
            dst = self.root / "invalid"
            self.assertFalse(invoke("init", dst, *opts, rc=2)["ok"])
            self.assertFalse(dst.exists())

    def test_catalog_v1_and_native_routes(self):
        folder = self.root / "v1"
        init(folder, layout="catalog-98-v1")
        legacy = Task.read(folder)
        self.assertNotIn("layout =", legacy.files["task.toml"])
        self.assertEqual(legacy.world["layout"], "catalog-98-v1")
        old = reference.play(Trial(legacy, seed=17, mode="reference"))
        self.assertEqual(len(old.journal[0]["receipt"]["result"]["devices"]), 98)
        self.assertEqual(old.journal[2]["argv"][:3], ["call", "world", "move_carrier"])
        self.assertTrue(Trial.replay(old.record()).grade()["strict_pass"])

        full = self.root / "v2"
        init(full, transport_mode="explicit")
        task = Task.read(full)
        ref, checks = cli.preflight(task, 2, "zh")
        self.assertEqual(checks["devices"], 182)
        self.assertEqual(checks["material_version"], 2)
        self.assertEqual(ref.journal[10]["argv"][:3], ["call", "arm_clariostar_1", "move_carrier"])
        self.assertEqual(ref.journal[10]["time_us"], 10_000_000)
        self.assertEqual(ref.world.time_us, 15_000_000)
        self.assertEqual(checks["negative"], "missing_measurement")
        self.assertEqual(ref.session.task_version, 10)
        self.assertEqual(ref.journal[9]["argv"], ["wait", "0.5s"])
        job = "clariostar_1/read-1"
        self.assertEqual(ref.journal[-3]["argv"], ["wait", job])
        self.assertEqual(ref.journal[-2]["argv"], ["result", job])
        evidence = ref.journal[-2]["receipt"]
        self.assertEqual((evidence["result"]["job"], ref.session.answer["job"]), (job, job))
        self.assertEqual(evidence["result"]["plate_id"], "P1")
        self.assertEqual(evidence["result"]["wells"], ["A1", "B3", "C5", "D7"])
        native = parse(ref.native_jsonl.splitlines()[evidence["release_seq"] - 1])
        self.assertEqual((native["record_type"], native["job"]), ("release", "A/read-1"))
        self.assertEqual(native["readings"]["measurements"], evidence["result"]["measurements"])
        wrong_reader = {**ref.session.answer, "job": "clariostar_2/read-1"}
        self.assertEqual(reference.judge(task, ref.journal, wrong_reader), (False, "missing_measurement"))
        self.assertTrue(reference.matches_control(ref))
        answer = ref.journal[-1]["argv"]
        with patch.dict(ref.journal[-1], argv=[*answer[:2], "  " + answer[-1]]):
            self.assertTrue(reference.matches_control(ref))
        for wrong in ("{}", "not-json"):
            with patch.dict(ref.journal[-1], argv=[*answer[:2], wrong]):
                self.assertFalse(reference.matches_control(ref))
        alternative = reference.play(Trial(task, seed=2, mode="reference"), device="clariostar_2")
        self.assertTrue(alternative.grade()["strict_pass"])
        self.assertFalse(reference.matches_control(alternative))
        self.assertEqual(alternative.world.time_us, 16_250_000)
        self.assertEqual(alternative.journal[7]["argv"][:3], ["call", "arm_clariostar_2", "move_carrier"])
        v1 = self.root / "direct"
        init(v1, layout="full-v1")
        preserved = reference.play(Trial(Task.read(v1), seed=2, mode="reference"))
        self.assertEqual(preserved.journal[0]["receipt"]["result"]["summary"]["devices"], 99)
        self.assertEqual(preserved.journal[2]["argv"][:3], ["call", "armB", "move_carrier"])
        self.assertEqual(preserved.journal[2]["time_us"], 4_000_000)
        self.assertEqual(preserved.world.time_us, 10_000_000)

    def test_route_leaves_budget_for_readout_and_submission(self):
        for key in ("actions", "requests"):
            folder = self.root / key
            init(folder, transport_mode="explicit", overrides={key: {"actions": 8, "requests": 14}[key]})
            with self.subTest(key=key):
                run = reference.play(Trial(Task.read(folder), seed=11, mode="reference"))
                self.assertEqual(run.journal[8]["argv"][:3], ["call", "arm_clariostar_2", "move_carrier"])
                self.assertEqual(run.budget()["remaining"][key], 0)
                self.assertTrue(Trial.replay(run.record()).grade()["strict_pass"])
        for key, limit in (("actions", 7), ("requests", 13), ("time_s", 14), ("reads", 0)):
            folder = self.root / (key + "-short")
            init(folder, transport_mode="explicit", overrides={key: limit})
            trial = Trial(Task.read(folder), seed=11, mode="reference")
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "no accessible"):
                reference.play(trial)
            self.assertEqual(trial.world.time_us, 0)
            self.assertEqual(trial.budget()["remaining"]["moves"], 12)
            trial.finish()

    def test_paged_list_and_uncharged_shortcuts(self):
        folder = self.root / "v2"
        init(folder)
        run = Trial(Task.read(folder), seed=2)
        first = run.command(["list"], key="devices")
        page = first["receipt"]["result"]["page"]
        self.assertEqual((page["returned"], page["total"]), (10, 182))
        self.assertIn("Showing 1-10 of 182", render(first)["stdout"])
        self.assertIn(page["next_command"], render(first)["stdout"])
        following = run.command(shlex.split(page["next_command"]), key="more")
        self.assertEqual(following["receipt"]["result"]["page"]["offset"], 10)
        first100 = run.command(["list", "--limit", "100"], key="all")["receipt"]["result"]
        final = run.command(shlex.split(first100["page"]["next_command"]), key="last")["receipt"]["result"]
        self.assertFalse(final["page"]["has_more"])
        all_devices = {**first100["devices"], **final["devices"]}
        self.assertEqual(len(all_devices), 182)
        assets = [row["asset"] for row in all_devices.values()]
        self.assertEqual(len(set(assets)), 97)
        self.assertEqual(assets.count("pf400_z750"), 85)
        self.assertEqual(all_devices["arm_opentrons_flex"]["asset"], "pf400_z750")
        self.assertNotIn("arx_x5", assets)
        self.assertTrue({"clariostar_1", "clariostar_2", "arm_clariostar_1", "arm_clariostar_2"} <= all_devices.keys())
        self.assertFalse({"A", "B", "armA", "armB"} & all_devices.keys())
        stations = run.command(["lab", "stations", "--action", "read_absorbance"], key="stations")
        by_name = {row["id"]: row for row in stations["receipt"]["result"]["stations"]}
        self.assertEqual(set(by_name), {"clariostar_1", "clariostar_2"})
        reader = by_name["clariostar_2"]
        self.assertEqual(reader["arm"], "arm_clariostar_2")
        self.assertEqual(reader["dock"], "dock.clariostar_2")
        self.assertEqual(reader["entries"], ["clariostar_2.tray"])
        route = run.command(["lab", "path", "--carrier", "P1", "--to", reader["entries"][0]], key="preview")
        last = route["receipt"]["result"]["steps"][-1]
        self.assertEqual((last["device"], last["from"], last["to"]),
                         (reader["arm"], reader["dock"], reader["entries"][0]))
        help_text = render(run.command(["help"], key="help"))["stdout"]
        self.assertIn("lab routes", help_text)
        self.assertIn("lab path", help_text)
        self.assertNotIn("call world", help_text)
        before = run.session.remaining()
        for i, name in enumerate(("move_carrier", "transfer_liquid")):
            rejected = run.command(["call", "world", name, "--carrier", "P1", "--to", "B.tray"], key=f"d{i}")
            self.assertEqual(rejected["receipt"]["error"]["error_id"], "CommandNotAvailable")
        self.assertEqual(run.session.remaining(), before)
        self.assertEqual(run.world.time_us, 0)
        run.finish()
        self.assertFalse(Trial.replay(run.record()).grade()["strict_pass"])

    def test_choice_evidence_and_alternative_reader(self):
        run, checks = cli.preflight(self.task, 84, "zh")
        self.assertEqual(checks["negative"], "missing_measurement")
        other = reference.play(Trial(self.task, seed=84, mode="reference"), device="right")
        self.assertIsNot(run.world, other.world)
        self.assertNotEqual(run.session.answer["job"], other.session.answer["job"])
        self.assertTrue(other.grade()["strict_pass"])
        self.assertTrue(reference.matches_control(run))
        self.assertFalse(reference.matches_control(other))
        for journal, answer, reason in (
                ([], run.session.answer, "missing_measurement"),
                (run.journal[:-2], run.session.answer, "missing_measurement"),
                (run.journal, other.session.answer, "missing_measurement"),
                (run.journal, {**run.session.answer, "od": 0}, "wrong_claim")):
            self.assertEqual(reference.judge(self.task, journal, answer), (False, reason))
        for k, v in (("plate_id", "P77"), ("wavelength_nm", 440), ("measurements", [])):
            journal = clone(run.journal)
            journal[-2]["receipt"]["result"][k] = v
            self.assertEqual(reference.judge(self.task, journal, run.session.answer), (False, "missing_measurement"))
        with self.assertRaisesRegex(ValueError, "duplicate seed"):
            driver.metrics([run, other])

    def test_clock_budget_idempotence_and_seal(self):
        run = Trial(self.task)
        row = run.command(["call", "left", "open_tray"], key="c1")
        self.assertTrue(row["receipt"]["ok"])
        before = canonical(run.record())
        self.assertEqual(run.command(row["argv"], key="c1"), row)
        with self.assertRaisesRegex(ValueError, "reused"):
            run.command(["time"], key="c1")
        self.assertEqual(canonical(run.record()), before)
        for i, argv in enumerate((["call", "world", "transfer_liquid"], ["batch", "--text", "time"],
                                  ["--json", "--request-id", "a", "time"], ["call", "world", "create_carrier"])):
            reply = run.command(argv, key=f"rejected-{i}")
            self.assertEqual(reply["receipt"]["error"]["error_id"], "CommandNotAvailable")
        self.assertEqual(run.budget()["remaining"]["actions"], 15)
        self.assertEqual(run.budget()["remaining"]["requests"], 55)
        timed = run.command(["time"], key="timeout", replay_ms=900_000)
        self.assertEqual(timed["receipt"]["error"]["error_id"], "WallTimeExceeded")
        self.assertEqual(Trial.replay(run.record()).status, "timeout")
        with self.assertRaisesRegex(ValueError, "sealed"):
            run.command(["time"], key="after")
        run = Trial(altered(self.task, "requests = 60", "requests = 1"))
        run.command(["--bad"], key="bad")
        self.assertEqual(run.status, "request_limit")
        self.assertFalse(run.grade()["strict_pass"])
        unable = Trial(altered(self.task, "time_s = 90", "time_s = 7"), mode="reference")
        with self.assertRaisesRegex(ValueError, "wait"):
            reference.play(unable)
        self.assertEqual(unable.journal[-1]["receipt"]["error"]["error_id"], "BudgetExhausted")
        self.assertEqual(unable.world.time_us, 0)

    def test_rehash_not_a_proof(self):
        run = reference.play(Trial(self.task, seed=3, mode="reference"))
        record = run.record()
        with self.assertRaisesRegex(ValueError, "digest"):
            Trial.replay(record, expected="f"*64)
        with self.assertRaisesRegex(ValueError, "reviewed"):
            Trial.replay(record, task=altered(self.task, "moves = 4", "moves = 3"))
        for mutator in (lambda r: r["identity"].update(backend="workcell"),
                        lambda r: r["identity"].update(runtime="a"*64),
                        lambda r: r["journal"][-2]["receipt"].update(release_seq=0),
                        lambda r: r["report"].update(strict_pass=False),
                        lambda r: r.update(native_jsonl=r["native_jsonl"].replace('"world_backend":"unified"',
                                                                                 '"world_backend":"workcell"'))):
            bad = clone(record)
            mutator(bad)
            self.assertNotEqual(rehash(bad)["sha256"], record["sha256"])
            with self.assertRaises(ValueError):
                Trial.replay(bad)
        self.assertEqual(canonical(run.record()), canonical(record))

    def test_local_handoff(self):
        folder = self.root / "local"
        start = invoke("open", self.small, "--out", folder)
        self.assertEqual(start["world"]["backend"], "unified")
        first = invoke("exec", "--run", folder, "--id", "t1", "--", "budget")
        self.assertEqual(first["result"]["remaining"]["requests"], 59)
        self.assertEqual(first, invoke("exec", "--run", folder, "--id", "t1", "--", "budget"))
        self.assertIn("open trial", invoke("verify", folder, rc=2)["error"])
        report = invoke("verify", folder, "--finish")
        self.assertFalse(report["strict_pass"])
        self.assertEqual(invoke("verify", folder, "--task", self.small), report)
        self.assertIn("sealed", invoke("exec", "--run", folder, "--", "time", rc=2)["error"])
        self.assertIn("model", invoke("export-harbor", self.small, "--out", self.root / "bad", rc=2)["error"])
        self.assertFalse((self.root / "bad").exists())

    def test_device_and_job_queries_are_distinct(self):
        run = Trial(self.task)
        for lang in ("zh", "en"):
            guide = harbor.instruction(self.task, lang)
            self.assertIn("labdojo read ID", guide)
            self.assertIn("labdojo status [JOB]", guide)
            self.assertNotIn("status ID", guide)
        self.assertIn("status [JOB]", run.command(["help"], key="h")["receipt"]["result"]["commands"])
        result = run.command(["read", "left", "state"], key="r")["receipt"]["result"]
        self.assertEqual((result["device"], result["state"]), ("left", "idle"))
        self.assertFalse(run.command(["status", "left"], key="bad")["receipt"]["ok"])
        for i, cmd in enumerate(("call left open_tray", "call world move_carrier --carrier P1 --to left.tray",
                                 "call left close_tray", "call left read_absorbance --wavelength 450 --wells A1,B3")):
            row = run.command(cmd.split(), key=f"j{i}")
            self.assertTrue(row["receipt"]["ok"])
        job = row["receipt"]["result"]["job"]
        self.assertTrue(run.command(["status", job], key="s")["receipt"]["ok"])
        self.assertFalse(run.command(["read", job], key="wrong")["receipt"]["ok"])
        self.assertEqual(run.world.time_us, 0)
        run.finish()
        self.assertFalse(Trial.replay(run.record()).grade()["strict_pass"])

    def test_exported_runtime_and_client_socket(self):
        dest = self.root / "isolated"
        reference_run = reference.play(Trial(self.task, seed=11, mode="reference"))
        harbor.export(reference_run, dest, agent="terminal", model="test")
        self.assertFalse((dest / "solution").exists())
        self.assertEqual(dest.stat().st_mode & 0o077, 0)
        env = dest / "environment"
        self.assertEqual((env / ".dockerignore").read_text(), "*\n!Dockerfile\n!labdojo\n")
        self.assertEqual((dest / ".gitignore").read_text(), "*\n")
        self.assertIn('user = "agent"', (dest / "task.toml").read_text())
        self.assertIn('network_mode = "no-network"', (dest / "task.toml").read_text())
        self.assertIn("network_mode: none", (env / "docker-compose.yaml").read_text())
        engine = env / "engine"
        secret = parse((engine / "host.json").read_bytes())["token"]
        for file in (env / "labdojo", env / "Dockerfile", dest / "instruction.md", dest / "task.toml"):
            self.assertNotIn(secret, file.read_text())
            self.assertNotIn("CALIBRATION_BEADS", file.read_text())
        manifest = parse((engine / "runtime.json").read_bytes())
        with tarfile.open(engine / "runtime.tar") as bundle:
            self.assertEqual({m.name: sha256(bundle.extractfile(m).read()).hexdigest() for m in bundle}, manifest)
            self.assertFalse(any(p.startswith(("labdojo/tests/", "labdojo/evalkit/examples/")) for p in manifest))
            self.assertFalse(any(p.startswith("labdojo/evaluation/") for p in manifest))
            self.assertEqual({p for p in manifest if p.startswith("labdojo/validate/")},
                             {"labdojo/validate/__init__.py", "labdojo/validate/contract.py",
                              "labdojo/validate/faults.py"})
            for p in ("evalkit/world/server.py", "evalkit/world/catalog-98-v1.toml", "cli/session.py",
                      "labworld/layout.py", "labworld/catalog.py",
                      "labworld/carrier_mount.py", "labworld/rack_host.py",
                      "simulator/transfer_station.py",
                      "simulator/unified_lab_clock.py"):
                self.assertIn("labdojo/" + p, manifest)
            # Import and execute only the exported files, with neither the checkout
            # nor an editable installation on sys.path. A source-tree Service alone
            # cannot detect a missing transitive module in the private container.
            runtime = self.root / "unpacked"
            bundle.extractall(runtime, filter="data")
        isolated = subprocess.run([sys.executable, "-ISB", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from labdojo.evalkit.world.server import Service
from labdojo.evalkit.world import reference
from labdojo.evalkit.world.trial import Trial
assert Path(sys.modules["labdojo"].__file__).resolve().is_relative_to(Path.cwd())
service = Service(Path(sys.argv[1]))
run = reference.play(service.trial)
assert Trial.replay(run.record()).grade()["strict_pass"]

# The compact task does not exercise the full layout's optional imports.
from contextlib import closing
from labdojo.cli.session import DEFAULT_SCENARIO, Session
from labdojo.cli.fingerprint import material_fingerprint_files
from labdojo.labworld import named_commands, transport
assert "simulator/transfer_station.py" in set(material_fingerprint_files())
scenario = transport.default_scenario(DEFAULT_SCENARIO, "auto")
del scenario["hidden"]["carriers"]["P1"]["wells"]
with closing(Session(scenario)) as lab:
    for carrier, target in (("tube_rack.A1", "tube_decapper.tube"), ("tube_1", "tube_rack.A1"),
                            ("tube_rack", "staging.tube_rack")):
        result = named_commands.execute(lab, ["transfer", carrier, "--to", target], interface="cli")
        assert result.ok, result.to_dict().get("error")
        lab.world.check_invariants()
""", str(engine)], cwd=runtime, capture_output=True, text=True, timeout=120)
        self.assertEqual(isolated.returncode, 0, isolated.stderr[-1800:])
        service = server.Service(engine)
        self.assertEqual(service.request({"op": "verify", "token": "bad"}), server.rejected())
        self.assertEqual(service.trial.status, "open")

        async def exchange():
            with TemporaryDirectory(dir="/tmp") as temp:
                path = str(Path(temp) / "kit.sock")
                listener = await asyncio.start_unix_server(service.serve, path)
                async with listener:
                    _, slow = await asyncio.open_unix_connection(path)
                    slow.write(b'{"op":')
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            sys.executable, "-IB", "-c",
                            'import runpy,sys; m=runpy.run_path(sys.argv[1]); '
                            'm["main"].__globals__["SOCKET_PATH"]=sys.argv[2]; '
                            'sys.exit(m["main"](["--id","x1","list"]))', str(env / "labdojo"), path,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        out, err = await asyncio.wait_for(proc.communicate(), timeout=4)
                        self.assertEqual((proc.returncode, err), (0, b""))
                        self.assertIn(b"left\tabsorbance_reader", out)
                        self.assertEqual(len(service.trial.journal), 1)
                    finally:
                        slow.close()
                        await slow.wait_closed()
        asyncio.run(exchange())
        verified = service.request({"op": "verify", "token": secret})
        sealed = verified["record"]
        self.assertEqual(verified["post_seal"], [])
        self.assertFalse(sealed["report"]["strict_pass"])
        self.assertEqual(service.request({"op": "cli", "argv": ["time"], "id": "x2"}), server.rejected())
        self.assertEqual(canonical(sealed), canonical(service.trial.record()))
        self.assertEqual(service.request({"op": "verify", "token": secret}), verified)
        self.assertIn("delivery.json", (dest / "tests/test.sh").read_text())
        self.assertIn("sock.settimeout(300)", (dest / "tests/test.sh").read_text())
        self.assertIn("[verifier]\ntimeout_sec = 330.0", (dest / "task.toml").read_text())
        self.assertEqual((dest / "tests/test.sh").stat().st_mode & 0o777, 0o700)
        other = self.root / "oracle"
        old = os.umask(0o077)
        try:
            harbor.export(reference_run, other, agent="oracle", model=None)
        finally:
            os.umask(old)
        for obj in ("solution", "solution/solve.sh"):
            self.assertEqual((other / obj).stat().st_mode & 0o777, 0o755)
        self.assertEqual((dest / "instruction.md").read_bytes(), (other / "instruction.md").read_bytes())
        self.assertNotIn(canonical(reference_run.session.answer), (other / "solution/solve.sh").read_text())

    def test_post_seal_receipts_do_not_change_the_grade(self):
        for submitted in (False, True):
            spec = self.task if submitted else altered(self.task, "requests = 60", "requests = 1")
            run = Trial(spec, mode="harbor", model="test")
            if submitted:
                reference.play(run)
            else:
                run.command(["list"], key="only")
            frozen = run.record()
            self.assertEqual(run.status, "submitted" if submitted else "request_limit")
            service = server.Service.__new__(server.Service)
            service.trial, service.token, service.failed = run, "test", False
            service.post_seal, service.verified = [], False
            for n, args in enumerate((["time"], ["list"])):
                self.assertEqual(service.request(dict(op="cli", argv=args, id=f"extra{n}")), server.rejected())
            verified = service.request({"op": "verify", "token": "test"})
            self.assertEqual(verified["record"], frozen)
            self.assertEqual(verified["post_seal"], [digest(["time"]), digest(["list"])])
            self.assertEqual(run.grade()["strict_pass"], submitted)

    def test_harbor_audit_fails_closed(self):
        # 仅用记录夹具检查审计器。真实容器执行由宿主另验。
        run = reference.play(Trial(self.task, seed=91, mode="harbor", model="test"))
        control = reference.play(Trial(self.task, seed=91, mode="harbor", model="oracle"))
        self.assertEqual(audit.paired(run, control)["oracle_requests"], 8)
        with patch.dict(control.identity, seed=90), self.assertRaisesRegex(ValueError, "paired trials"):
            audit.paired(run, control)
        with patch.dict(control.identity, trial_id=run.identity["trial_id"]), self.assertRaisesRegex(
                ValueError, "paired trials"):
            audit.paired(run, control)
        agent = self.root / "agent"
        verifier = self.root / "verifier"
        agent.mkdir()
        verifier.mkdir()
        calls = [dict(seq=n, id=f"id{n}", command=shlex.join(["labdojo", *row["argv"]]), **render(row))
                 for n, row in enumerate(run.journal, 1)]
        text = "\n".join(map(canonical, calls)) + "\n"
        (agent / "terminal.jsonl").write_bytes(text.encode("utf-8"))
        (agent / "answer.txt").write_bytes(b"submitted")
        (verifier / "record.json").write_text(canonical(run.record()))
        delivered = dict(record_sha256=run.record()["sha256"], post_seal=[])
        evidence = verifier / "delivery.json"
        evidence.write_text(canonical(delivered))
        reward = {"strict_pass": 1, "score": 1.0}
        (verifier / "reward.json").write_text(canonical(reward))
        cfg = dict(agent=dict(name="labdojo.evalkit.world.terminal:TerminalAgent", model_name="openai/test"),
                   environment=dict(type="docker"), verifier=dict(disable=False))
        (self.root / "config.json").write_text(canonical(cfg))
        stages = {k: dict(started_at="1", finished_at="2") for k in
                  ("environment_setup", "agent_setup", "agent_execution", "verifier")}
        meta = dict(completed=True, model="test", commands=8, thread_sha="1"*64,
                    completed_ids_sha=digest([c["id"] for c in calls]),
                    instruction_sha=audit._hash(harbor.instruction(self.task, "zh").strip()),
                    answer_sha=audit._hash("submitted"), transcript_sha=audit._hash(text))
        result = dict(config=cfg, exception_info=None, reward_valid=True, task_name="labdojo/beads-peak",
                      agent_info=dict(name="labdojo-world-terminal", version="1.0.0", model_info=dict(name="test")),
                      agent_result=dict(metadata=meta), verifier_result=dict(rewards=reward), **stages)
        path = self.root / "result.json"
        path.write_text(canonical(result))
        external = ("local_host.driver:Agent", "example-adapter", "2.1")
        for flag in ("name", "import_path"):
            with patch.dict(cfg["agent"], name=None, import_path=None), patch.dict(
                    result["agent_info"], name=external[1], version=external[2]):
                cfg["agent"][flag] = external[0]
                (self.root / "config.json").write_text(canonical(cfg))
                path.write_text(canonical(result))
                with self.assertRaisesRegex(ValueError, "terminal evidence"):
                    audit.verify_harbor(self.root, self.task, "terminal", "test")
                for wrong in (("other.host:Agent", *external[1:]), (*external[:2], "2.0"),
                              (external[0], "oracle", "1"), ("../../file:Agent", "driver", "2")):
                    with self.assertRaises(ValueError):
                        audit.verify_harbor(self.root, self.task, "terminal", "test", terminal_adapter=wrong)
                verified = audit.verify_harbor(self.root, self.task, "terminal", "test", terminal_adapter=external)
                self.assertEqual(verified.grade(), run.grade())
                if flag == "import_path":
                    # A change to line endings alone invalidates external evidence.
                    for name, field, original in (("terminal.jsonl", "transcript_sha", text),
                                                  ("answer.txt", "answer_sha", "submitted\n")):
                        crlf = original.replace("\n", "\r\n").encode("utf-8")
                        data = agent / name
                        before = data.read_bytes()
                        try:
                            with patch.dict(meta, {field: audit._hash(crlf.decode("utf-8"))}):
                                data.write_bytes(crlf)
                                audit._terminal(self.root, run, result, "test", [], external)
                                data.write_bytes(original.encode("utf-8"))
                                with self.assertRaisesRegex(ValueError, "terminal evidence"):
                                    audit._terminal(self.root, run, result, "test", [], external)
                            data.write_bytes(crlf)
                            with patch.dict(meta, {field: audit._hash(original)}):
                                with self.assertRaisesRegex(ValueError, "terminal evidence"):
                                    audit._terminal(self.root, run, result, "test", [], external)
                        finally:
                            data.write_bytes(before)
                with self.assertRaisesRegex(ValueError, "terminal adapter"):
                    audit.verify_harbor(self.root, self.task, "oracle", terminal_adapter=external)
                cfg["agent"]["import_path" if flag == "name" else "name"] = external[0]
                (self.root / "config.json").write_text(canonical(cfg))
                path.write_text(canonical(result))
                with self.assertRaisesRegex(ValueError, "terminal evidence"):
                    audit.verify_harbor(self.root, self.task, "terminal", "test", terminal_adapter=external)
        (self.root / "config.json").write_text(canonical(cfg))
        path.write_text(canonical(result))
        with patch.object(Trial, "replay", return_value=run):
            self.assertEqual(audit.verify_harbor(self.root, self.task, "terminal", "test"), run)
            # Legacy receipts were recorded with universal newlines.
            (agent / "terminal.jsonl").write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
            self.assertEqual(audit.verify_harbor(self.root, self.task, "terminal", "test"), run)
            (agent / "terminal.jsonl").write_bytes(text.encode("utf-8"))
            with self.assertRaisesRegex(ValueError, "oracle"):
                audit.verify_harbor(self.root, self.task, "oracle")
            (verifier / "reward.json").write_text('{"strict_pass":0,"score":0}')
            with self.assertRaisesRegex(ValueError, "reward"):
                audit.verify_harbor(self.root, self.task, "terminal", "test")
            (verifier / "reward.json").write_text(canonical(reward))
            calls.append(dict(seq=9, id="after", command="labdojo time", **server.rejected()))
            text = "\n".join(map(canonical, calls)) + "\n"
            (agent / "terminal.jsonl").write_text(text)
            meta.update(commands=9, completed_ids_sha=digest([c["id"] for c in calls]),
                        transcript_sha=audit._hash(text))
            path.write_text(canonical(result))
            with self.assertRaisesRegex(ValueError, "incomplete terminal"):
                audit.verify_harbor(self.root, self.task, "terminal", "test")
            evidence.write_text(canonical({**delivered, "post_seal": [digest(["list"])]}))
            with self.assertRaisesRegex(ValueError, "output mismatch"):
                audit.verify_harbor(self.root, self.task, "terminal", "test")
            delivered["post_seal"] = [digest(["time"])]
            evidence.write_text(canonical(delivered))
            self.assertEqual(audit.verify_harbor(self.root, self.task, "terminal", "test"), run)
            calls[-1]["stdout"] = "forged"
            text = "\n".join(map(canonical, calls)) + "\n"
            (agent / "terminal.jsonl").write_text(text)
            meta["transcript_sha"] = audit._hash(text)
            path.write_text(canonical(result))
            with self.assertRaisesRegex(ValueError, "output mismatch"):
                audit.verify_harbor(self.root, self.task, "terminal", "test")
            calls[-1]["stdout"] = ""
            calls[0]["stdout"] = "forged"
            text = "\n".join(map(canonical, calls)) + "\n"
            (agent / "terminal.jsonl").write_text(text)
            meta["transcript_sha"] = audit._hash(text)
            path.write_text(canonical(result))
            with self.assertRaisesRegex(ValueError, "output mismatch"):
                audit.verify_harbor(self.root, self.task, "terminal", "test")


if __name__ == "__main__":
    unittest.main()
