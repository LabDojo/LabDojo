"""Reference timing profiles must work offline and affect only the selected reader."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from labdojo.calibration.reader import fit, verify
from labdojo.calibration.reader_profile import ReaderProfile, read_json
from labdojo.paths import ROOT
from labdojo.simulator.run_workcell import (
    DEFAULT_LAYOUT, DEFAULT_WORKFLOW, Workcell, load_toml, load_workcell,
)


def batch(split):
    train = split == "train"
    return {
        "schema": "labdojo.reader-times.v1", "source": "local", "split": split,
        "scope": {"layout_id": "dye-workcell", "device_id": "reader", "unit": "s",
                  "asset": "absorbance_reader", "mode": "fixed", "baseline_seconds_per_read": 5},
        "records": [
            {"group_id": f"{split}.1", "date": "2000-01-01" if train else "2000-02-01",
             "count": 1, "elapsed_s": 6 if train else 5.9},
            {"group_id": f"{split}.2", "date": "2000-01-02" if train else "2000-02-02",
             "count": 2, "elapsed_s": 12 if train else 12.2},
        ],
    }


class ProfileChecks(unittest.TestCase):
    def test_independent_local_measurements(self):
        train, later = batch("train"), batch("holdout")
        profile = fit(train)
        self.assertEqual(profile.seconds_per_read, 6)
        result = verify(profile, train, later)
        self.assertAlmostEqual(result["fitted"]["mae_s"], 0.15)
        self.assertAlmostEqual(result["baseline"]["mae_s"], 1.55)
        self.assertEqual(result["holdout_groups"], 2)
        later["records"][0]["elapsed_s"] = 3
        self.assertGreater(verify(profile, train, later)["fitted"]["rmse_s"], 2)
        self.assertEqual(fit(train), profile)
        train["records"][0]["elapsed_s"] = 7.0
        with self.assertRaisesRegex(ValueError, "reproduce"):
            verify(profile, train, later)

    def test_overlap_or_scope_change_rejected(self):
        train = batch("train")
        profile = fit(train)
        repeated = batch("train")
        repeated["records"][1].update(count=1, elapsed_s=6.0)
        with self.assertRaisesRegex(ValueError, "duplicate observation"):
            fit(repeated)
        for update, message in [
            ({"group_id": "train.1"}, "new groups"), ({"date": "2000-01-02"}, "later dates"),
            ({"elapsed_s": 6.0, "group_id": "renamed"}, "duplicates"),
            ({"group_id": "holdout.2"}, "one aggregate"),
            ({"date": "20000201"}, "calendar date"), ({"notes": {"other": 1}}, "fields"),
        ]:
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, message):
                later = batch("holdout")
                later["records"][0].update(update)
                verify(profile, train, later)
        for change in ({"source": "synthetic"}, {"split": "train"},
                       {"scope": {**train["scope"], "device_id": "other"}}):
            with self.assertRaisesRegex(ValueError, "source|split|scope"):
                verify(profile, train, {**batch("holdout"), **change})

    def test_profile_is_strict_at_every_level(self):
        obj = fit(batch("train")).as_dict()
        for change in ({"schema": "v2"}, {"source": "unknown"}, {"extra": {}},
                       {"seconds_per_read": False}, {"seconds_per_read": float("nan")},
                       {"seconds_per_read": 0}, {"seconds_per_read": 86401}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ReaderProfile.parse({**obj, **change})
        for change in ({"asset": "bogus"}, {"mode": "timed"}, {"unit": "ms"},
                       {"trace": {"not_for_export": "sample"}}, {"device_id": "../a"},
                       {"baseline_seconds_per_read": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ReaderProfile.parse({**obj, "scope": {**obj["scope"], **change}})
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            for payload in ('{"a":{"b":1,"b":2}}', '{"value":NaN}', '{"value":Infinity}'):
                path.write_text(payload, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "duplicate|non-finite"):
                    read_json(path)

    def test_two_readers_sharing_a_dictionary(self):
        catalog = load_toml(ROOT / "instrument_assets.toml")["instruments"]
        workflow = load_toml(DEFAULT_WORKFLOW)
        layout = load_toml(DEFAULT_LAYOUT)
        # Use the same inputs for both readers and for a second workcell.
        layout["devices"]["other"] = layout["devices"]["reader"]
        original = deepcopy(layout)
        old = Workcell(catalog, layout, workflow)
        new = fit(batch("train")).build(catalog, layout, workflow)
        again = Workcell(catalog, layout, workflow)
        for cell, times in ((old, [5, 5]), (new, [6, 5]), (again, [5, 5])):
            self.assertEqual([cell.readers[k].read_seconds(["A1"]) for k in ("reader", "other")], times)
        self.assertEqual(layout, original)

    def test_wrong_reader_layout_baseline_or_timing_model(self):
        profile = fit(batch("train"))
        catalog = load_toml(ROOT / "instrument_assets.toml")["instruments"]
        layout = load_toml(DEFAULT_LAYOUT)
        workflow = load_toml(DEFAULT_WORKFLOW)
        for name, value in (("layout_id", "elsewhere"), ("device_id", "flex"),
                            ("device_id", "none"), ("baseline_seconds_per_read", 8)):
            obj = profile.as_dict()
            obj["scope"][name] = value
            with self.assertRaisesRegex(ValueError, "match|baseline"):
                load_workcell(workcell_factory=ReaderProfile.parse(obj).build)
        with self.assertRaisesRegex(ValueError, "timed"):
            profile.build(catalog, layout, {**workflow, "reader_optics": {"reader": {"timed": True}}})
        with self.assertRaisesRegex(ValueError, "no read"):
            profile.build(catalog, layout, {**workflow, "steps": []})
        with self.assertRaisesRegex(ValueError, "optics"):
            profile.build(catalog, layout, {**workflow, "reader_optics": []})
        step = next(s for s in workflow["steps"] if s["action"] == "read_absorbance")
        step["flashes"] = 10
        with self.assertRaisesRegex(ValueError, "without options"):
            profile.build(catalog, layout, workflow)


class CommandChecks(unittest.TestCase):
    def invoke(self, *args, exit_code=0):
        call = subprocess.run([sys.executable, "-B", "-m", "labdojo", "calibrate", *args],
                              cwd=ROOT.parent, text=True, capture_output=True)
        self.assertEqual(call.returncode, exit_code, call.stderr)
        if exit_code:
            self.assertNotIn("Traceback", call.stderr)
            self.assertEqual(call.stdout, "")
            return call.stderr
        return json.loads(call.stdout)

    def test_reference_commands_and_retained_baseline(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "timing"
            summary = self.invoke("demo", "--out", folder)
            self.assertEqual(summary["simulated_read_s"], {"baseline": 5.0, "fitted": 5.5})
            self.assertEqual((summary["train_groups"], summary["holdout_groups"]), (3, 3))
            self.assertAlmostEqual(summary["baseline"]["mae_s"], 1.01)
            self.assertAlmostEqual(summary["fitted"]["mae_s"], 0.07 / 3)
            self.assertEqual(summary["profile"]["source"], "synthetic")
            train, later = folder / "train.json", folder / "holdout.json"
            profile = folder / "retry.json"
            data = self.invoke("fit", train, "--out", profile)
            self.assertEqual(data, read_json(folder / "profile.json"))
            self.assertEqual(self.invoke("verify", profile, train, later), read_json(folder / "report.json"))
            result = self.invoke("run", profile)
            self.assertEqual(result["reader_profile"], data)
            job, = result["reads"]
            self.assertAlmostEqual(job["finished_s"] - job["started_s"], 5.5)
            self.assertEqual(result["timeline"][-1]["event"], "workflow_completed")
            self.invoke("fit", train, "--out", profile, exit_code=2)
            self.assertEqual(read_json(profile), data)
            self.invoke("demo", "--out", folder, exit_code=2)
            self.invoke("verify", profile, train, train, exit_code=2)
            profile.write_text('{"schema":"unknown"}', encoding="utf-8")
            self.invoke("run", profile, exit_code=2)
            self.assertEqual(load_workcell().readers["reader"].read_seconds(["A1"]), 5)


if __name__ == "__main__":
    unittest.main()
