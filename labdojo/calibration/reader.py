"""Fit and check one fixed reader timer from independent batches of elapsed times."""

import argparse
from dataclasses import asdict, dataclass
from datetime import date
import json
from pathlib import Path

from .reader_profile import ReaderProfile, Scope, fields, identifier, read_json
from .reader_timing import fit_seconds, metrics


RECORDS = "labdojo.reader-times.v1"


@dataclass(frozen=True)
class Batch:
    scope: Scope
    source: str
    rows: list
    groups: set
    dates: list

    @classmethod
    def parse(cls, data, split):
        fields(data, ("schema", "scope", "source", "split", "records"), "timing log")
        if data["schema"] != RECORDS or data["split"] != split:
            raise ValueError(f"expected {RECORDS} with split={split}")
        scope = Scope.parse(data["scope"])
        if data["source"] not in ("synthetic", "local"):
            raise ValueError("invalid timing source")
        records = data["records"]
        if type(records) is not list or not records:
            raise ValueError("expected at least one independent timing batch")
        groups, dates, rows = set(), [], []
        for row in records:
            fields(row, ("group_id", "date", "count", "elapsed_s"), "timing record")
            group = identifier(row["group_id"])
            if group in groups:
                raise ValueError("expected one aggregate record per group")
            groups.add(group)
            day = row["date"]
            if type(day) is not str or date.fromisoformat(day).isoformat() != day:
                raise ValueError("expected a calendar date in YYYY-MM-DD format")
            dates.append(day)
            rows.append({"count": row["count"], "elapsed_s": row["elapsed_s"]})
        return cls(scope, data["source"], rows, groups, dates)

    def observations(self):
        # Called after numeric validation. Normalize integer/float representations.
        values = {(r["count"], float(r["elapsed_s"])) for r in self.rows}
        if len(values) != len(self.rows):
            raise ValueError("duplicate observation within a split")
        return values

    def profile(self):
        seconds = fit_seconds(self.rows)
        self.observations()
        return ReaderProfile(self.scope, self.source, seconds)


def fit(train):
    """Fit without access to holdout records. The result is a portable local setting."""
    return Batch.parse(train, "train").profile()


def verify(profile, train, holdout):
    """Reproduce the reference fit and compare both rates on the later batch only."""
    first = Batch.parse(train, "train")
    if profile != first.profile():
        raise ValueError("profile does not reproduce the training fit")
    last = Batch.parse(holdout, "holdout")
    if (first.scope, first.source) != (last.scope, last.source):
        raise ValueError("different timing scope or source")
    if first.groups & last.groups or max(first.dates) >= min(last.dates):
        raise ValueError("holdout requires new groups on later dates")
    baseline = metrics(last.rows, first.scope.baseline_seconds_per_read)
    if not first.observations().isdisjoint(last.observations()):
        raise ValueError("a holdout observation duplicates a training observation")
    return {
        "schema": "labdojo.reader-comparison.v1",
        "profile": profile.as_dict(),
        "train_groups": len(first.rows),
        "holdout_groups": len(last.rows),
        "baseline": baseline,
        "fitted": metrics(last.rows, profile.seconds_per_read),
    }


def run(profile, *, layout=None, workflow=None):
    """Apply the profile once and keep a copy with the local simulation output."""
    from labdojo.simulator.run_workcell import DEFAULT_LAYOUT, DEFAULT_WORKFLOW, collect_run, load_workcell

    cell = load_workcell(layout or DEFAULT_LAYOUT, workflow or DEFAULT_WORKFLOW,
                         workcell_factory=profile.build)
    result = collect_run(cell)
    result["reader_profile"] = profile.as_dict()
    return result


def _save(path, value):
    text = json.dumps(value, indent=2, allow_nan=False) + "\n"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def _example(split, days, times):
    scope = Scope("dye-workcell", "reader", "absorbance_reader", "fixed", "s", 5.0)
    return {"schema": RECORDS, "scope": asdict(scope), "source": "synthetic", "split": split,
            "records": [{"group_id": f"batch-{day}", "date": f"2000-01-{day:02}",
                         "count": n, "elapsed_s": elapsed}
                        for n, (day, elapsed) in enumerate(zip(days, times, strict=True), 1)]}


def demo(out):
    """Create a reproducible synthetic case and run the bundled workcell twice."""
    from labdojo.simulator.run_workcell import collect_run, load_workcell

    train = _example("train", (1, 2, 3), (5.52, 10.99, 16.50))
    profile = fit(train)
    holdout = _example("holdout", (4, 5, 6), (5.48, 11.02, 16.53))
    report = verify(profile, train, holdout)
    out.mkdir(parents=True, exist_ok=False)
    _save(out / "train.json", train)
    _save(out / "holdout.json", holdout)
    _save(out / "profile.json", profile.as_dict())
    _save(out / "report.json", report)
    before = collect_run(load_workcell())
    after = run(ReaderProfile.parse(read_json(out / "profile.json")))

    def duration(result):
        job, = result["reads"]
        return job["finished_s"] - job["started_s"]

    return {**report, "simulated_read_s": {"baseline": duration(before), "fitted": duration(after)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    sample = commands.add_parser("demo", help="write a synthetic example and run the bundled workcell")
    sample.add_argument("--out", type=Path, required=True, help="new directory for logs, profile and report")
    train = commands.add_parser("fit", help="fit fixed seconds per read from a training log")
    train.add_argument("train", type=Path)
    train.add_argument("--out", type=Path, required=True, help="new profile JSON file")
    test = commands.add_parser("verify", help="recompute the fit and compare errors on later observations")
    test.add_argument("profile", type=Path)
    test.add_argument("train", type=Path)
    test.add_argument("holdout", type=Path)
    simulate = commands.add_parser("run", help="run a local workcell with one reader profile")
    simulate.add_argument("profile", type=Path)
    simulate.add_argument("--layout", type=Path)
    simulate.add_argument("--workflow", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "demo":
            result = demo(args.out)
        elif args.action == "fit":
            result = fit(read_json(args.train)).as_dict()
            _save(args.out, result)
        else:
            profile = ReaderProfile.parse(read_json(args.profile))
            if args.action == "verify":
                result = verify(profile, read_json(args.train), read_json(args.holdout))
            else:
                result = run(profile, layout=args.layout, workflow=args.workflow)
        print(json.dumps(result, indent=2, allow_nan=False))
        if args.action == "run" and result["timeline"][-1]["event"] == "workflow_halted":
            return 1
        return 0
    except (ValueError, OSError, KeyError, TypeError, OverflowError) as error:
        parser.exit(2, f"Calibration error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
