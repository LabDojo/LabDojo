"""惰性合成板工单的版本、转运权限、原生计费与复验。"""

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from labdojo.evalkit import cli as eval_entry
from labdojo.evalkit.task import digest, parse
from labdojo.evalkit.world import harbor, reference
from labdojo.evalkit.world.spec import Task, init
from labdojo.evalkit.world.trial import Trial, _route
from labdojo.train.world import reference_policy


def _edit(task, old, new):
    text = task.files["task.toml"]
    if text.count(old) != 1:
        raise AssertionError(old)
    return Task.load({**task.files, "task.toml": text.replace(old, new)})


class _Packages(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def package(self, name, **kwargs):
        folder = self.root / name
        init(folder, **kwargs)
        return Task.read(folder)

    def v3(self):
        task = self.package("base")
        files = task.files.copy()
        files["task.toml"] = files["task.toml"].replace('transport_mode = "auto"\n', "").replace("10.0.0", "3.0.0")
        return Task.load(files)


class AuthoringTests(_Packages):
    def test_auto_waits_before_dispatch_and_reserves_submission(self):
        # 第一台在第 8 秒空闲。目录、预览、等待、整程转运和后续五条共需九次请求。
        for requests in (8, 9):
            task = self.package(str(requests), overrides={"requests": requests})
            trial = Trial(task, mode="reference", seed=2)
            self.addCleanup(trial.finish)
            policy = reference.decisions(task, device="clariostar_1")
            listing = trial.command(next(policy), key="list")["receipt"]["result"]
            path = policy.send(listing)
            self.assertEqual(path, ["lab", "path", "--carrier", "P1", "--to", "clariostar_1"])
            preview = trial.command(path, key="preview")["receipt"]["result"]
            if requests == 8:
                with self.assertRaisesRegex(ValueError, "no accessible"):
                    policy.send(preview)
                self.assertEqual(trial.world.time_us, 0)
            else:
                wait = policy.send(preview)
                self.assertEqual(wait, ["wait", "8.0s"])
                ready = trial.command(wait, key="ready")["receipt"]["result"]
                self.assertEqual(trial.world.time_us, 8_000_000)
                self.assertEqual(policy.send(ready), ["transfer", "P1", "--to", "clariostar_1"])
            self.assertEqual(trial.budget()["remaining"]["moves"], 12)
            trial.finish()

    def test_init_defaults_cli_and_native_scenario(self):
        default = self.package("default")
        for mode in ("auto", "direct", "explicit"):
            with self.subTest(mode=mode):
                folder = self.root / mode
                with redirect_stdout(io.StringIO()) as output:
                    rc = eval_entry.main(["init", str(folder), "--transport-mode", mode, "--lang", "zh"])
                self.assertEqual(rc, 0)
                response = parse(output.getvalue())
                task = Task.read(folder)
                self.assertEqual(response["task"]["version"], "10.0.0")
                self.assertEqual(response["world"]["transport_mode"], mode)
                self.assertEqual(response["task_sha256"], digest(task.files))
                self.assertEqual(default.files == task.files, mode == "auto")
                for lang in ("en", "zh"):
                    scenario = task.scenario(11, lang)
                    self.assertEqual(scenario["public"]["version"], 10)
                    self.assertEqual(scenario["public"]["transport_mode"], mode)
                    self.assertIn(mode, scenario["public"]["brief"])
                    self.assertEqual(scenario["hidden"], default.scenario(11, lang)["hidden"])
                    guide = harbor.instruction(task, lang)
                    self.assertIn("labdojo lab path", guide)
                    self.assertIn("labdojo help", guide)
                    self.assertIn("完整作业号" if lang == "zh" else "complete job ID", guide)
                    for forbidden in ("--request-id", "labdojo start", "labdojo stop"):
                        self.assertNotIn(forbidden, guide)
                    self.assertEqual("labdojo transfer" in guide, mode != "explicit")

    def test_reject_unknown_missing_or_misplaced_modes(self):
        folder = self.root / "invalid"
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            eval_entry.main(["init", str(folder), "--transport-mode", "other"])
        self.assertEqual(error.exception.code, 2)
        for mode in ("", True, "AUTO", "unknown"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                init(folder, transport_mode=mode)
        self.assertFalse(folder.exists())
        task = self.package("default")
        for package in (task, *(_edit(task, "10.0.0", f"{n}.0.0") for n in (9, 8, 7, 6, 5, 4))):
            for value in ("", "transport_mode = true", 'transport_mode = "other"', 'mode = "auto"'):
                with self.subTest(version=package.info["version"], value=value), self.assertRaises(ValueError):
                    _edit(package, 'transport_mode = "auto"', value)
        for version in ("1.0.1", "2.0.0", "3.0.0", "3.99.1", "11.0.0", "50.0.0"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                _edit(task, "10.0.0", version)
        for layout in ("catalog-98-v1", "dual-reader-v1", "full-v1"):
            with self.subTest(layout=layout):
                with redirect_stdout(io.StringIO()):
                    rc = eval_entry.main(["init", str(folder), "--layout", layout, "--transport-mode=auto"])
                self.assertEqual(rc, 2)
                self.assertFalse(folder.exists())
                old = self.package(layout, layout=layout)
                self.assertNotIn("transport_mode", old.world)
                with self.assertRaises(ValueError):
                    _edit(old, "[world]", '[world]\ntransport_mode = "explicit"')
                if layout == "catalog-98-v1":
                    old = _edit(old, "[world]", '[world]\nlayout = "catalog-98-v1"')
                with self.assertRaisesRegex(ValueError, "version"):
                    _edit(old, old.info["version"], "10.0.0")
                with self.assertRaises(ValueError):
                    _edit(task, "full-v2", layout)

    def test_rack_permissions_require_v8(self):
        task = self.package("rack", transport_mode="direct")
        prior = _edit(task, "10.0.0", "7.0.0")
        for name, action in (("arm_agilent_hplc1260", "pick_item"), ("arm_agilent_hplc1260", "return_item"),
                             ("agilent_hplc1260", "load_item"), ("agilent_hplc1260", "unload_item"),
                             ("kingfisher_flex", "load_special"), ("kingfisher_flex", "unload_special")):
            tokens = ["call", name, action]
            self.assertIsNone(_route(tokens, task=prior))
            self.assertEqual(_route(tokens, task=task), tokens)
            self.assertIsNone(_route(["call", "world", action], task=task))
        trial = Trial(task)
        self.addCleanup(trial.finish)
        row = trial.command("lab stations --carrier vial_rack.A1 --available".split(), key="stations")
        seats = row["receipt"]["result"]["stations"]
        self.assertIn("agilent_hplc1260.1", {port for seat in seats for port in seat["available_destinations"]})

    def test_fixed_permissions_and_no_per_command_override(self):
        for mode in ("auto", "direct", "explicit"):
            trial = Trial(self.package(mode, transport_mode=mode))
            self.addCleanup(trial.finish)
            before = trial.session.remaining()
            commands = trial.command(["help"], key="help")["receipt"]["result"]["commands"]
            self.assertEqual(any(c.startswith("transfer ") for c in commands), mode != "explicit")
            self.assertIn("lab path --carrier CARRIER|RACK.SLOT --to PORT|ID|home", commands)
            for target in ("clariostar_2", "clariostar_2.tray", "B", "B.tray"):
                args = ["transfer", "P1", "--to", target]
                self.assertEqual(_route(args, task=trial.task), args if mode != "explicit" else None)
            rejected = [
                "start", "stop", "--json stop", "--request-id agent task",
                "task --request-id agent", "list --request-id=agent",
                "transfer P1 --to B --mode direct", "transfer P1 --to B --transport-mode=direct",
                "transfer P1 --to B --to A", "--json transfer P1 --to --mode",
                "lab path --carrier P1 --to B.tray --transport-mode explicit",
                "call world transfer P1 --to B.tray", "call world move_carrier --carrier P1 --to B.tray",
                "call armB move_carrier --carrier P1 --to B.tray --transport_mode=direct",
            ]
            if mode == "explicit":
                rejected += ["transfer P1 --to B", "--json transfer P1 --to B.tray"]
            for index, cmd in enumerate(rejected):
                with self.subTest(mode=mode, cmd=cmd):
                    row = trial.command(cmd.split(), key=f"bad.{index}")
                    self.assertEqual(row["receipt"]["error"]["error_id"], "CommandNotAvailable")
            self.assertEqual(trial.session.remaining(), before)
            self.assertEqual(trial.world.time_us, 0)
            self.assertEqual(trial.budget()["remaining"]["requests"], 59 - len(rejected))
            trial.finish()


class HopTests(_Packages):
    def test_v3_bytes_and_explicit_reference(self):
        old = self.v3()
        # Pin the v3 instructions and the public starter scene independently.
        # The bead fixture replaces all example wells, preserving the published
        # plate's dye extinction table even though it contains no dye.
        self.assertEqual(old.scenario(11, "zh")["hidden"]["carriers"]["P1"]["extinction_per_mM_cm"]["450"], 20.0)
        self.assertEqual(digest(old.files), "eac5ed923defd3f80777e0b82d608361ad54617f1f9de5b35b59ec43a538b070")
        self.assertEqual(digest([harbor.instruction(old, lang) for lang in ("zh", "en")]),
                         "dde41891622a8edafe391a0c437fdfe6e777fc3e6a402b1a52967ed270824d41")
        self.assertEqual(digest(old.scenario(11, "zh")),
                         "148f0c4da89a6adb1d471518d142b01d02598105e061f1d48744c6de262bfe8f")
        self.assertIsNone(_route(["transfer", "P1", "--to", "B"], task=old))
        run = reference.play(Trial(old, mode="reference", seed=2))
        self.assertEqual(run.journal[6]["argv"][:3], ["call", "armB", "move_carrier"])
        self.assertEqual(run.world.time_us, 13_750_000)
        self.assertNotIn("transport_mode", run.grade())
        self.assertTrue(Trial.replay(run.record(), task=old).grade()["strict_pass"])

    def test_v4_preserves_transport_and_original_names(self):
        for mode in ("auto", "explicit", "direct"):
            with self.subTest(mode=mode):
                task = _edit(self.package(mode, transport_mode=mode), "10.0.0", "4.0.0")
                if mode == "auto":
                    # v4 的默认工单、双语终端说明和原生场景。
                    self.assertEqual(digest(task.files),
                                     "6202f58fcba6601bd766876a9b5fe7b82abf9fd355e1bc0a1d72efb2a3638222")
                    self.assertEqual(digest([harbor.instruction(task, lang) for lang in ("zh", "en")]),
                                     "3b13eef6c0f8df801eb2c5c7ddc294b54710e6f0baf23568978e7c91b403cd5b")
                    self.assertEqual(digest(task.scenario(11, "zh")),
                                     "c58cd7f2cbac8a8a4233512c9af0faf8a20167f0f2426b2a18c9daf7ebd91581")
                run = reference.play(Trial(task, mode="reference", seed=2))
                self.assertEqual(run.session.task_version, 4)
                self.assertEqual(run.grade()["transport_mode"], mode)
                self.assertEqual(set(run.journal[0]["receipt"]["result"]["devices"]), {"A", "B"})
                self.assertEqual(run.journal[2]["argv"][-1], "B.tray")
                if mode == "explicit":
                    self.assertEqual(run.journal[6]["argv"][:3], ["call", "armB", "move_carrier"])
                else:
                    self.assertEqual(run.journal[3]["argv"], ["transfer", "P1", "--to", "B.tray"])
                self.assertEqual(run.journal[-2]["argv"], ["result", "B/read-1"])
                self.assertEqual(run.world.time_us, 7_250_000 if mode == "direct" else 13_750_000)
                self.assertTrue(Trial.replay(run.record(), task=task).grade()["strict_pass"])


class TransferTests(_Packages):
    def test_device_id_alias_uses_the_native_destination(self):
        for mode in ("auto", "direct"):
            run = Trial(self.package(mode, transport_mode=mode), seed=2)
            self.addCleanup(run.finish)
            before = run.session.remaining()
            refused = run.command(["transfer", "P1", "--to", "clariostar"], key="ambiguous")
            self.assertFalse(refused["receipt"]["ok"])
            self.assertEqual(run.session.remaining(), before)
            self.assertEqual(run.world.time_us, 0)
            argv = ["transfer", "P1", "--to", "B"]
            row = run.command(argv, key="transfer")
            self.assertEqual(row["code"], 0)
            self.assertEqual(row["receipt"]["result"]["to"], "clariostar_2.tray")
            self.assertEqual(row, run.command(argv, key="transfer"))
            self.assertEqual(len(run.journal), 2)
            run.finish()

    def test_one_request_preserves_native_costs_and_train_policy(self):
        for mode, moves, travel in (("auto", 6, 10.25), ("direct", 1, 1.25)):
            with self.subTest(mode=mode):
                task = self.package(mode, transport_mode=mode,
                                    overrides=dict(moves=moves, actions=moves + 2, requests=9))
                run = reference.play(Trial(task, mode="reference", seed=2))
                policy = reference_policy(task)
                previous = None
                for row in run.journal:
                    self.assertEqual(policy(None, previous), {"argv": row["argv"]})
                    previous = row["receipt"]
                self.assertTrue(reference.matches_control(run))
                self.assertEqual([r["argv"][:2] for r in run.journal[1:3]], [["lab", "path"]] * 2)
                transfer = run.journal[3]
                self.assertEqual(transfer["argv"], ["transfer", "P1", "--to", "clariostar_2"])
                receipt = transfer["receipt"]["result"]
                self.assertEqual((receipt["transport_mode"], receipt["moves"], receipt["duration_s"]),
                                 (mode, moves, travel))
                self.assertEqual(run.world.time_us, int((travel + 6) * 1_000_000))
                for key in ("actions", "moves", "requests"):
                    self.assertEqual(run.budget()["remaining"][key], 0)
                self.assertTrue(Trial.replay(run.record(), task=task).grade()["strict_pass"])


if __name__ == "__main__":
    unittest.main()
