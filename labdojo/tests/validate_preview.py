"""Offline smoke tests for the public Python, CLI, and 3D entry points."""

import json
import re
import struct
import unittest

from labdojo.interfaces.serve_panel import (
    DEFAULT_LAYOUT, DEFAULT_WORKFLOW, FLEX_DEMOS, FlexDemo, WorkcellDemo, assembly_response, catalogue,
    instrument_manual, preview_trace,
)
from labdojo.paths import ROOT, WORKCELLS
from labdojo.sdk import LocalLab, run_workflow
from labdojo.simulator.station_catalog import all_instruments


class PreviewTests(unittest.TestCase):
    def test_workflow(self):
        run = run_workflow()
        self.assertEqual(run["timeline"][-1]["event"], "workflow_completed")
        self.assertEqual([(r["well"], r["absorbance_od"]) for r in run["reads"][0]["measurements"]],
                         [("A1", 0.0), ("A2", 0.2), ("A3", 0.4)])
        self.assertEqual(run, run_workflow())

    def test_public_command_loop(self):
        with LocalLab() as lab, LocalLab() as other:
            task = lab.command("task")
            self.assertTrue(task["ok"])
            self.assertEqual(task["result"]["id"], "preview")
            self.assertTrue(lab.command("describe", "reader", "--available")["ok"])
            self.assertFalse(lab.command("missing-command")["ok"])
            self.assertEqual(other.command("task"), task)
        lab.close()
        with self.assertRaises(RuntimeError):
            lab.command("status")

    def test_runtime_files(self):
        from labdojo.cli.stations.official_ops import MODE

        self.assertEqual(MODE, "official_ops")
        for filename in ("cli/lab", "panel/index.html", "panel/labdojo-lockup.png",
                         "panel/vendor/three/LICENSE",
                         "panel/vendor/three/build/three.module.min.js",
                         "panel/vendor/three/build/three.core.min.js",
                         "panel/vendor/meshoptimizer/meshopt_decoder.module.js"):
            self.assertGreater((ROOT / filename).stat().st_size, 0, filename)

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


if __name__ == "__main__":
    unittest.main()
