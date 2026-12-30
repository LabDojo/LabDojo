"""Offline smoke tests for the public Python, CLI, and 3D entry points."""

import contextlib
import io
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from labdojo.interfaces.serve_panel import (
    ASSET_URL, DEFAULT_LAYOUT, DEFAULT_WORKFLOW, FLEX_DEMOS, FlexDemo, StaticFiles, WorkcellDemo,
    assembly_response, catalogue, instrument_manual, preview_trace,
)
from labdojo.paths import ROOT, WORKCELLS
from labdojo.sdk import LocalLab, run_workflow
from labdojo.simulator.station_catalog import all_instruments
from labdojo.tests import __main__ as check_runner

MODULE_SPEC_RE = re.compile(
    r"""(?:(?:^|[;\n}])\s*(?:import|export)\s*(?:[\w*$]+(?:\s*,\s*(?:\{[^;{}]*\}|\*\s+as\s+[\w$]+))?|\{[^;{}]*\}|\*(?:\s+as\s+[\w$]+)?)\s*from\s*["']([^"']+)["'])"""
    r"""|(?:(?:^|[;\n}])\s*import\s*["']([^"']+)["'])"""
    r"""|(?:\bimport\s*\(\s*["']([^"']+)["']\s*\))"""
)
SCRIPT_TAG_RE = re.compile(r"<script\b([^>]*)>([\s\S]*?)</script>", re.IGNORECASE)
LOCAL_HTML_ATTR_RE = re.compile(r"""\b(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
JS_COMMENT_OR_STRING_RE = re.compile(
    r'"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r"|`(?:\\.|[^`\\])*`"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?\*/"
)

# Each shipped page has its own module graph. Only local files should be needed.
PAGES = {
    "index.html": ("panel.js", "scene.js", "instrument_overview.js", "world_stage.js"),
    "archive.html": ("archive.js", "replay-stage.js", "l5_hall_replay.js"),
    "l5_preview.html": ("l5_hall_scene.js", "l5_modular_rail.js", "l5_maglev.js"),
}


def _strip_js_comments(source):
    """Strip // and /* */ comments while preserving string literals."""
    return JS_COMMENT_OR_STRING_RE.sub(
        lambda match: match.group(0) if match.group(0)[0] in ('"', "'", "`") else " ",
        source,
    )


def extract_module_specifiers(source):
    """Extract unique ES module static, re-export, side-effect, and dynamic import specifiers."""
    cleaned = _strip_js_comments(source)
    specifiers = []
    for match in MODULE_SPEC_RE.finditer(cleaned):
        spec = match.group(1) or match.group(2) or match.group(3)
        if spec not in specifiers:
            specifiers.append(spec)
    return specifiers


def validate_panel_frontend(panel_dir):
    """Follow the local import maps and module roots served by the panel."""
    root = panel_dir.resolve()
    static = StaticFiles(root)
    dependencies = {}

    def asset(path):
        absolute = path.resolve()
        if not absolute.is_relative_to(root) or not absolute.is_file() or not absolute.stat().st_size:
            raise ValueError(f"Missing or empty panel asset: {path}")
        return absolute

    for page, expected in PAGES.items():
        source = asset(root / page).read_text(encoding="utf-8")
        for ref in LOCAL_HTML_ATTR_RE.findall(source):
            if not ref.startswith(("http://", "https://", "/", "#", "data:")):
                asset(root / ref.split("?")[0])
        html = static.html(root / page).decode("utf-8")
        if missing := ASSET_URL.search(html):
            raise ValueError(f"{page}: asset was not versioned: {missing[3]}")
        modules = []
        imports = {}
        for attrs, body in SCRIPT_TAG_RE.findall(html):
            if 'type="importmap"' in attrs:
                imports = json.loads(body)["imports"]
            elif 'type="module"' in attrs:
                if src := LOCAL_HTML_ATTR_RE.search(attrs):
                    modules.append(src[1].split("?")[0])
                else:
                    modules.extend(extract_module_specifiers(body))
        if "three" not in imports:
            raise ValueError(f"{page}: missing import map entry 'three'")
        targets = {key: asset(root / value.split("?")[0]) for key, value in imports.items()}
        queue = [asset(root / name) for name in modules]
        if root / expected[0] not in queue:
            raise ValueError(f"{page}: missing module entry point {expected[0]}")
        visited = set()
        while queue:
            current = queue.pop()
            if current in visited:
                continue
            visited.add(current)
            if current not in dependencies:
                dependencies[current] = extract_module_specifiers(current.read_text(encoding="utf-8"))
            for name in dependencies[current]:
                if name.startswith(("./", "../")):
                    target = (current.parent / name.split("?")[0]).resolve()
                    key = "./" + target.relative_to(root).as_posix()
                    queue.append(targets[key] if key in targets else asset(target))
                elif name in targets:
                    queue.append(targets[name])
                else:
                    raise ValueError(f"{current.name}: unresolved module {name}")
        for name in expected:
            if root / name not in visited:
                raise ValueError(f"{page}: expected dependency {name} is unreachable")


class PreviewTests(unittest.TestCase):
    def test_workflow(self):
        run = run_workflow()
        self.assertEqual(run["timeline"][-1]["event"], "workflow_completed")
        self.assertEqual([(r["well"], r["absorbance_od"]) for r in run["reads"][0]["measurements"]],
                         [("A1", 0.0), ("A2", 0.2), ("A3", 0.4)])
        self.assertEqual(run, run_workflow())

    def test_public_command_loop(self):
        with LocalLab() as current:
            task = current.command("task")["result"]
            self.assertEqual(task["id"], "labworld-full")
            self.assertEqual(task["transport_mode"], "auto")
            self.assertTrue(current.command("describe", "clariostar_2", "--available")["ok"])
        preview = ROOT / "examples" / "preview.toml"
        with LocalLab(preview) as lab, LocalLab(preview) as other:
            task = lab.command("task")
            self.assertTrue(task["ok"])
            self.assertEqual(task["result"]["id"], "preview")
            self.assertTrue(lab.command("describe", "reader", "--available")["ok"])
            self.assertFalse(lab.command("missing-command")["ok"])
            self.assertEqual(other.command("task"), task)
        lab.close()
        with self.assertRaises(RuntimeError):
            lab.command("status")

    def test_trajectory_entry(self):
        page = ROOT / "panel" / "trajectory.html"
        self.assertIn("trajectory.html", (page.parent / "panel.js").read_text(encoding="utf-8"))
        self.assertIn('data-replay="trajectory"', (page.parent / "index.html").read_text(encoding="utf-8"))
        self.assertIn("File", page.read_text(encoding="utf-8"))

    def test_runtime_files(self):
        from labdojo.cli.stations.official_ops import MODE

        self.assertEqual(MODE, "official_ops")
        for filename in ("cli/lab", "panel/index.html", "panel/panel.js", "panel/shell.css",
                         "panel/panel.css", "panel/favicon.png", "panel/labdojo-lockup.png",
                         "panel/l5_preview.html", "panel/vendor/three/LICENSE",
                         "panel/vendor/three/build/three.module.min.js",
                         "panel/vendor/three/build/three.core.min.js",
                         "panel/vendor/three/examples/jsm/loaders/GLTFLoader.js",
                         "panel/vendor/three/examples/jsm/controls/OrbitControls.js",
                         "panel/vendor/three/examples/jsm/utils/BufferGeometryUtils.js",
                         "panel/vendor/meshoptimizer/meshopt_decoder.module.js"):
            self.assertGreater((ROOT / filename).stat().st_size, 0, filename)

    def test_panel_entrypoints_and_dependencies(self):
        panel = ROOT / "panel"
        validate_panel_frontend(panel)
        self.assertTrue(json.loads((panel / "overview_layout.json").read_text(encoding="utf-8")))
        self.assertIn("./archive.html", (panel / "panel.js").read_text(encoding="utf-8"))

    def test_missing_panel_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            panel = Path(temp) / "panel"
            shutil.copytree(ROOT / "panel", panel, ignore=shutil.ignore_patterns("data", "models"))
            for name in ("panel.js", "world_stage.js", "archive.js", "l5_hall_scene.js",
                         "vendor/three/build/three.core.min.js",
                         "vendor/three/examples/jsm/utils/BufferGeometryUtils.js"):
                file = panel / name
                held = file.rename(file.with_suffix(".missing"))
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, re.escape(file.name)):
                    validate_panel_frontend(panel)
                held.rename(file)
            page = panel / "index.html"
            source = page.read_text(encoding="utf-8")
            for old, new, expected in (('type="module"', 'type="other"', "panel.js"),
                                       ('"three":', '"noThree":', "three")):
                page.write_text(source.replace(old, new), encoding="utf-8")
                with self.subTest(key=old), self.assertRaisesRegex(ValueError, expected):
                    validate_panel_frontend(panel)

    def test_catalogue(self):
        entries = catalogue(all_instruments())
        self.assertGreaterEqual(len({item["id"] for item in entries}), 98)
        for item in entries:
            view = item["view"]
            model = view.get("model") or view.get("assembly")
            self.assertIsNotNone(model, item["id"])
            self.assertTrue((ROOT / "panel" / model).is_file(), model)
            if item["manual"]:
                self.assertEqual(instrument_manual(item["id"])["asset"], item["id"])

    def test_assemblies_and_models(self):
        assemblies = [p for p in WORKCELLS.glob("*/*.toml") if p.name != "layout.toml"]
        self.assertEqual({path.stem for path in assemblies}, {
            "chromatography_cell", "dispensing_cell", "dna_rail_automation", "maglev_line",
            "materials_cell", "optics_cell", "planar_motor_platform", "plate_analysis_cell",
            "plate_cell", "rail_arm", "screening_cell", "water_cell",
        })
        for path in assemblies:
            self.assertEqual(path.stem, path.parent.name)
            status, body = assembly_response(path.stem)
            self.assertEqual(status, 200, path.name)
            self.assertTrue(json.loads(body))
        folder = ROOT / "panel/models"
        owners = {p.stem for p in assemblies} | {"l5_biofoundry_hall", "pipeline", "protein-pipeline", "shared"}
        self.assertEqual({p.name for p in WORKCELLS.iterdir() if p.is_dir()}, owners)
        self.assertFalse([p for p in WORKCELLS.iterdir() if p.is_file()])
        shared = list(folder.glob("*.glb"))
        workcells = list(WORKCELLS.glob("*/*.glb"))
        self.assertEqual((len(shared), len(workcells)), (153, 83))
        models = shared + workcells
        self.assertEqual(set(models), set(folder.rglob("*.glb")))
        for spec in [*assemblies, *WORKCELLS.glob("*/*.json")]:
            for ref in re.findall(r'"models/workcells/([^/]+)/', spec.read_text(encoding="utf-8")):
                self.assertIn(ref, {spec.parent.name, "shared"}, spec.name)
        self.assertEqual(len({p.name.casefold() for p in models}), len(models))
        for path in models:
            with path.open("rb") as stream:
                header = struct.unpack("<4sII", stream.read(12))
            self.assertEqual(header, (b"glTF", 2, path.stat().st_size), path.name)

    def test_static_hall_layout(self):
        # Both entry points must work without the panel server's legacy URL aliases.
        panel = ROOT / "panel"
        layout = "./models/workcells/l5_biofoundry_hall/l5_hall_mother_layout.json"
        self.assertTrue((panel / layout).is_file())
        for name in ("l5_hall_scene.js", "l5_hall_replay.js"):
            source = (panel / name).read_text(encoding="utf-8")
            self.assertIn(layout, source, name)
            self.assertNotIn("/labdojo/examples/l5_hall_mother_layout.json", source, name)
            self.assertNotIn("/l5-mother-layout.json", source, name)

    def test_model_references(self):
        panel = ROOT / "panel"
        models = panel / "models"
        from labdojo.tools.assembly import CHEMLAB_MODELS, _validate_parts
        self.assertFalse(list(models.glob("ATTRIBUTION*.md")))
        self.assertTrue(all((models / name).is_file() for name in CHEMLAB_MODELS))
        problems = []
        _validate_parts({"arm": {"model": "models/xarm6.glb", "license": "chemlab"}}, problems)
        self.assertTrue(any("未登记的 ChemLab 模型" in p for p in problems), problems)
        for source in ("pylabrobot-pf400", "ufactory-xarm6", "robodojo"):
            self.assertGreater((models / f"LICENSE-{source}").stat().st_size, 0)
        for config in [*panel.rglob("*.json"), *ROOT.glob("*.toml"), *panel.glob("*.js")]:
            for ref in set(re.findall(r"models/[\w./-]+\.(?:glb|json|md)", config.read_text(encoding="utf-8"))):
                self.assertTrue((panel / ref).is_file(), (config.name, ref))
        lods = json.loads((models / "workcells/l5_biofoundry_hall/l5_lods.json").read_text(encoding="utf-8"))
        for entry in lods["mid_campaign_b"].values():
            self.assertNotEqual(entry["mid"], entry["source"])
        for entry in lods["transport"].values():
            self.assertNotEqual(entry["file"], entry["source"])
        from labdojo.simulator.simready_sbs_stations import _catalogue, _kinematics_summary
        for asset in _catalogue().values():
            slug = asset["specifications"]["upstream_slug"]
            self.assertGreater(_kinematics_summary(slug)["joint_count"], 0, slug)

    def test_demo_inputs(self):
        for asset in FLEX_DEMOS:
            demo = FlexDemo(asset)
            for _ in range(32):
                if demo.done:
                    break
                demo.step()
            self.assertTrue(demo.done)
            self.assertEqual(demo.events[-1]["event"], "workflow_completed")

    def test_public_replay_files(self):
        panel = ROOT / "panel"
        expected = {
            "serial_dilution_adaptive": (5, "matched"),
            "serial_dilution_blind": (3, "matched"),
            "schedule_two_plates": (33, "mismatch"),
            "device_fault_recovery": (14, "matched"),
            "unknown_wide_range": (9, "missing_estimate"),
            "l5_sirna_lnp_recorded": (42, None),
            "foundry_optics": (179, None),
        }
        folder = panel / "data/public-replays"
        runs = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["runs"]
        self.assertEqual(set(runs), set(expected))
        self.assertEqual({p.stem for p in folder.glob("*.json")}, set(expected) | {"manifest"})
        index = (panel / "index.html").read_text(encoding="utf-8")
        for key, (count, verification) in expected.items():
            with self.subTest(run=key):
                self.assertEqual(index.count(f'data-replay="{key}"'), 1)
                entry = runs[key]
                self.assertEqual(entry["file"], f"data/public-replays/{key}.json")
                self.assertEqual(entry["steps"], count)
                self.assertEqual(entry.get("verification"), verification)
                data = json.loads((panel / entry["file"]).read_text(encoding="utf-8"))
                if key == "l5_sirna_lnp_recorded":
                    data = data["variants"]["adaptive"]
                self.assertEqual(len(data["steps"]), count)
        for filename in ("archive.html", "archive.js", "archive.css", "replay-stage.js"):
            self.assertGreater((panel / filename).stat().st_size, 0)

    def test_example_recordings(self):
        live = WorkcellDemo(DEFAULT_LAYOUT, DEFAULT_WORKFLOW)
        before = live.response()
        for name, count in (("pipeline", 16), ("reader", 13)):
            preview_trace.cache_clear()
            recording = preview_trace(name)
            frames = json.loads(recording)["frames"]
            self.assertEqual(len(frames), count)
            self.assertFalse(any(row["done"] for row in frames[:-1]))
            self.assertTrue(frames[-1]["done"])
            self.assertEqual(frames[0]["jobs"], [])
            for row in frames:
                for job in row["jobs"]:
                    if job.get("measurements"):
                        self.assertLessEqual(job["finished_s"], row["state"]["time_s"])
            if name == "reader":
                self.assertEqual([j["status"] for j in frames[-1]["jobs"]], ["completed", "failed", "completed"])
            else:
                self.assertEqual(frames[-1]["jobs"], run_workflow()["reads"])
            preview_trace.cache_clear()
            self.assertEqual(recording, preview_trace(name))
        self.assertEqual(live.response(), before)
        with self.assertRaises(KeyError):
            preview_trace("unknown")


class InstalledCommands(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", "-m", "labdojo", *args],
                              cwd=ROOT.parent, capture_output=True, text=True, timeout=30)

    def test_training_resources_and_data_cli(self):
        for name in (
            "trl/grpo.py", "trl/sft.py", "trl/tiny_model.py",
            "verl/grpo.sh", "verl/sft.sh", "verl/config/labdojo_grpo.yaml", "verl/config/labdojo_sft.yaml",
        ):
            path = ROOT.parent / "examples" / name
            self.assertTrue(path.is_file() and path.stat().st_size > 0, name)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "demos"
            result = self.cli("data", "generate", "--train-size", "2", "--validation-size", "1",
                              "--out", archive)
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = json.loads(result.stdout)
            self.assertEqual(summary["selected"], 2)
            verify = self.cli("data", "verify", archive, "--expected", summary["manifest_sha256"])
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assertEqual(json.loads(verify.stdout), summary)
            mismatch = self.cli("data", "verify", archive, "--expected", "0" * 64)
            self.assertEqual(mismatch.returncode, 2)
            self.assertIn("manifest", mismatch.stderr)

    def test_workflow_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.toml"
            text = DEFAULT_WORKFLOW.read_text(encoding="utf-8")
            for bad in ("steps = {}\n" + text.split("[[steps]]")[0],
                        text.replace("schema_version = 1", "schema_version = true")):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    run_workflow(path)
            path.write_text(text + "\n[reader_optics.reader]\nfault_on_read = 1\n", encoding="utf-8")
            ordinary = self.cli("workcell", "--workflow", path)
            strict = self.cli("workcell", "--workflow", path, "--fail-on-halt")
            self.assertEqual((ordinary.returncode, strict.returncode), (0, 1))
            self.assertEqual(strict.stdout, ordinary.stdout)
            self.assertEqual(json.loads(strict.stdout)["timeline"][-1]["event"], "workflow_halted")

    def test_session_file_is_not_a_reader_demo(self):
        result = self.cli("panel", "--scenario", ROOT / "examples" / "preview.toml", "--port", "0")
        self.assertEqual(result.returncode, 2)
        self.assertIn("labdojo serve --scenario", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_session_config(self):
        template = (ROOT / "examples" / "preview.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path, sock, token = folder / "invalid.toml", folder / "sock", folder / "token"
            for field in ("time_model = 3", "time_model = true", 'content_history = "BAD_PRIVATE_VALUE"',
                          "handling = false", "max_batches = -1"):
                with self.subTest(field=field):
                    path.write_text(template.replace("[public]", "[public]\n" + field), encoding="utf-8")
                    result = self.cli("serve", "--socket", sock, "--token-file", token, "--scenario", path)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("[InvalidConfig]", result.stderr)
                    for private in ("Traceback", "BAD_PRIVATE_VALUE", tmp):
                        self.assertNotIn(private, result.stderr)
                    self.assertFalse(sock.exists() or token.exists())

    def test_relative_layout_and_local_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "scenario.toml"
            text = (ROOT / "examples" / "preview.toml").read_text(encoding="utf-8")
            path.write_text(text.replace("examples/imaging_workcell.toml", "./local-layout.toml"), encoding="utf-8")
            layout = (ROOT / "examples" / "imaging_workcell.toml").read_text(encoding="utf-8")
            (folder / "local-layout.toml").write_text(
                layout.replace('id = "dye-imaging-qc"', 'id = "local-check"'), encoding="utf-8"
            )
            batch = folder / "local.txt"
            with LocalLab(scenario=path) as lab:
                self.assertEqual(lab._session.workcell.layout_id, "local-check")
                self.assertEqual(lab.command("batch", str(batch))["error"]["error_id"], "BatchFileUnreadable")
                batch.write_text("task\ntime\n", encoding="utf-8")
                result = lab.command("batch", str(batch), "--dry-run")
                self.assertTrue(result["ok"])
                self.assertEqual(result, lab.command("batch", "--text", "task\ntime\n", "--dry-run"))


class LineageMetadataTests(unittest.TestCase):
    def test_public_lineage_metadata_preserves_json_shapes(self):
        from labdojo.simulator.lineage import LineageLog

        cases = (
            ("empty containers", {"object": {}, "array": []}),
            ("repeated keys as data", {"pairs": [["x", 1], ["x", 2]]}),
            ("nested shapes", {"items": [{}, [], {"tag": "x"}, [["tag", "y"]]]}),
            ("nested mappings", {"settings": {"b": None, "a": [True, False, 0, ""]}}),
            ("tuple inputs", {"pair": (("x", 1), ("x", 2))}),
        )
        for name, params in cases:
            with self.subTest(name=name):
                log = LineageLog("demo.0.v1.owner")
                sample_id = log.new_node(origin="plate", label="demo")
                log.record("origin", instrument="virtual", time_s=0,
                           outputs=[(sample_id, "box:a", 0)], params=params)
                expected = json.loads(json.dumps(params))
                for view, actual in (("truth", log.truth()["events"][0]["params"]),
                                     ("notebook", log.notebook()[0]["params"])):
                    with self.subTest(view=view):
                        self.assertEqual(actual, expected)

    def test_lineage_metadata_views_are_independent_snapshots(self):
        from labdojo.simulator.lineage import LineageLog

        log = LineageLog("demo.0.v1.owner")
        sample_id = log.new_node(origin="plate", label="demo")
        params = {"settings": {"pairs": [["x", 1], ["x", 2]], "extra": {}}}
        expected = json.loads(json.dumps(params))
        log.record("origin", instrument="virtual", time_s=0,
                   outputs=[(sample_id, "box:a", 0)], params=params)
        params["settings"]["pairs"][0][1] = 9
        params["settings"]["extra"]["changed"] = True
        agent = log.notebook()[0]["params"]
        self.assertEqual(agent, expected)
        agent["settings"]["pairs"][0][1] = 8
        self.assertEqual(log.truth()["events"][0]["params"], expected)
        self.assertEqual(log.notebook()[0]["params"], expected)

    def test_lineage_metadata_survives_copy_and_pickle(self):
        import copy
        import pickle
        from labdojo.simulator.lineage import LineageLog

        log = LineageLog("demo.0.v1.owner")
        sample_id = log.new_node(origin="plate", label="demo")
        params = {"settings": {"pairs": [["x", 1], ["x", 2]], "extra": {}}}
        event = log.record("origin", instrument="virtual", time_s=0,
                           outputs=[(sample_id, "box:a", 0)], params=params)
        # Keep the frozen tuple interface used by LineageEvent.param().
        self.assertIsInstance(event.param("settings"), tuple)
        self.assertEqual(dict(event.param("settings"))["pairs"], (("x", 1), ("x", 2)))
        for restored in (copy.deepcopy(log), pickle.loads(pickle.dumps(log))):
            self.assertEqual(restored.truth()["events"][0]["params"], params)
            self.assertEqual(restored.notebook()[0]["params"], params)

    def test_lineage_legacy_plain_tuples_keep_their_prior_interpretation(self):
        from dataclasses import replace
        from labdojo.simulator.lineage import LineageLog

        log = LineageLog("demo.0.v1.owner")
        sample_id = log.new_node(origin="plate", label="demo")
        event = log.record("origin", instrument="virtual", time_s=0,
                           outputs=[(sample_id, "box:a", 0)])
        legacy = replace(event, params=(("object", (("x", 1),)), ("array", (1, 2)), ("empty", ())))
        expected = {"object": {"x": 1}, "array": [1, 2], "empty": []}
        self.assertEqual(log.redact(legacy, "evaluator")["params"], expected)
        self.assertEqual(log.redact(legacy, "agent")[0]["params"], expected)


class CheckRunnerTests(unittest.TestCase):
    def test_required_modules(self):
        expected = {
            "cli_core_split", "cli_fingerprint", "cli_guard", "preview", "calibrate", "reader_timing", "evalkit",
            "evalkit_world", "evalkit_client", "evalkit_transport_modes", "handoff_faults", "train_world_task",
            "deck_layout", "pipetting_panel",
            "labworld_docking", "named_commands", "insert_plan", "rack_host", "labworld_route_plan", "local_session", "transport_entry",
            "validate_adapter", "validate_archive", "validate_async_recovery", "validate_compare_cli",
            "validate_e2e", "validate_faults", "validate_pairing", "validate_report",
            "validate_rules", "validate_transport", "validate_visibility",
            "train_dispatch", "train_env", "train_pipeline", "train_pool", "train_sampler",
            "train_batch_data", "train_data", "train_scenarios", "train_selection", "train_teacher",
        }
        self.assertEqual(set(check_runner.REQUIRED_CHECKS), expected)
        with patch.object(check_runner, "run") as run, contextlib.redirect_stderr(io.StringIO()):
            for names in [[], *(sorted(expected - {name}) for name in expected)]:
                with self.subTest(found=names), patch.object(check_runner, "discover_checks", return_value=names):
                    self.assertNotEqual(check_runner.main([]), 0)
            run.assert_not_called()

    def test_selected_check_must_run(self):
        for output, accepted in (("Ran 1 test in 0.1s\n\nOK\n", True),
                                 ("Ran 2 tests in 0.1s\n\nOK (skipped=1)\n", True),
                                 ("Ran 1 test in 0.1s\n\nOK (skipped=1)\n", False),
                                 ("Ran 0 tests in 0.1s\n\nOK (skipped=1)\n", False),
                                 ("Ran 0 tests in 0.1s\n\nNO TESTS RAN\n", False),
                                 ("starting preview checks\n", False), ("", False)):
            result = subprocess.CompletedProcess([], 0, output)
            with (self.subTest(output=output), contextlib.redirect_stdout(io.StringIO()),
                  contextlib.redirect_stderr(io.StringIO()),
                  patch.object(check_runner, "discover_checks", return_value=["preview"]),
                  patch.object(check_runner, "run", return_value=(result, 0))):
                self.assertEqual(check_runner.main(["preview"]) == 0, accepted)

    def test_custom_checks_require_completion_marker(self):
        cases = (
            ("cli_guard", "ok   real CLI scan: no violations\ncli guard checks passed\n", 0, True),
            ("cli_guard", "cli guard checks passed\r\n", 0, True),
            ("cli_guard", "ok   real CLI scan: no violations\n", 0, False),
            ("cli_core_split", "PASS cold_imports\nOK: 6/6 cli core split checks passed\n", 0, True),
            ("cli_core_split", "PASS cold_imports\n", 0, False),
            ("cli_core_split", "OK: 0/0 cli core split checks passed\n", 0, False),
            ("cli_core_split", "OK: 1/2 cli core split checks passed\n", 0, False),
            ("cli_guard", "cli guard checks passed\n", 1, False),
            ("validate_faults", "ALL PASS validate_validate_faults\r\n", 0, True),
            ("validate_faults", "OK test_one_check\n", 0, False),
            ("validate_faults", "ALL PASS validate_validate_faults\n", 1, False),
            ("local_custom", "custom check passed\n", 0, True),
        )
        for name, output, status, accepted in cases:
            result = subprocess.CompletedProcess([], status, output)
            with (self.subTest(name=name, output=output), contextlib.redirect_stdout(io.StringIO()),
                  contextlib.redirect_stderr(io.StringIO()),
                  patch.object(check_runner, "discover_checks", return_value=[name]),
                  patch.object(check_runner, "run", return_value=(result, 0))):
                self.assertEqual(check_runner.main([name]) == 0, accepted)


if __name__ == "__main__":
    unittest.main()
