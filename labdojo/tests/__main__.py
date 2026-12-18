"""Run the validation modules in independent processes."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re
import subprocess
import sys
import time

from labdojo import REQUIRED_CHECKS
from labdojo.paths import ROOT

UNITTEST_SUMMARY = re.compile(
    r"(?m)^Ran (?P<ran>\d+) tests? in [^\n]+\n\n(?P<outcome>OK|NO TESTS RAN)(?: \((?P<details>[^)\n]+)\))?$"
)
SKIPPED_COUNT = re.compile(r"\bskipped=(\d+)\b")


def discover_checks(tests_dir=None):
    """Return sorted validation check names discovered from validate_*.py files."""
    directory = Path(__file__).parent if tests_dir is None else Path(tests_dir)
    return sorted(path.stem.removeprefix("validate_") for path in directory.glob("validate_*.py"))


def classify_result(returncode, stdout):
    """Classify one check process output as PASS, FAIL, or SKIP.

    Zero tests executed or every test skipped is classified as SKIP so an
    unexecuted unittest module never passes validation.
    """
    if returncode:
        return "FAIL"
    normalized = (stdout or "").replace("\r\n", "\n")
    matches = list(UNITTEST_SUMMARY.finditer(normalized))
    if matches:
        summary = matches[-1]
        ran = int(summary.group("ran"))
        outcome = summary.group("outcome")
        details = summary.group("details") or ""
        skipped_match = SKIPPED_COUNT.search(details)
        skipped_tests = int(skipped_match.group(1)) if skipped_match else 0
        if outcome == "NO TESTS RAN" or ran == 0 or skipped_tests >= ran:
            return "SKIP"
    return "PASS"


def run(name):
    """The check's process result and its wall time in seconds."""
    start = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-B", "-m", f"{__package__}.validate_{name}"],
        cwd=ROOT.parent, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    return result, time.perf_counter() - start


def report_timings(seconds):
    """Appended after the summary line: every check's wall time by name, then the ten slowest."""
    print("timings (wall seconds per module):", flush=True)
    for name in sorted(seconds):
        print(f"  {name:<40} {seconds[name]:8.1f}", flush=True)
    print("slowest 10:", flush=True)
    for name, value in sorted(seconds.items(), key=lambda item: (-item[1], item[0]))[:10]:
        print(f"  {name:<40} {value:8.1f}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checks", nargs="*", help="check names such as cli_guard or cli_fingerprint (default: all)")
    parser.add_argument("--jobs", type=int, default=1, help="maximum simultaneous checks")
    parser.add_argument("--verbose", action="store_true", help="show output from passing checks too")
    options = parser.parse_args(argv)
    if options.jobs < 1:
        parser.error("--jobs must be positive")
    available = discover_checks()
    if options.checks:
        names = list(dict.fromkeys(options.checks))
        missing = sorted(set(names).difference(available))
        if missing:
            parser.error(f"unknown checks: {', '.join(missing)}")
    else:
        missing_required = sorted(set(REQUIRED_CHECKS).difference(available))
        if missing_required:
            print(f"missing required validation modules: {', '.join(missing_required)}", file=sys.stderr, flush=True)
            return 1
        names = list(available)
    if not names:
        print("no validation modules discovered", file=sys.stderr, flush=True)
        return 1

    failed = []
    skipped = []
    seconds = {}
    with ThreadPoolExecutor(max_workers=options.jobs) as workers:
        checks = {workers.submit(run, name): name for name in names}
        for future in as_completed(checks):
            name, (result, seconds[name]) = checks[future], future.result()
            status = classify_result(result.returncode, result.stdout)
            if status == "PASS" and name in REQUIRED_CHECKS and not result.stdout.strip():
                status = "FAIL"
                print(f"No validation output from {name}", file=sys.stderr)
            if status == "FAIL":
                failed.append(name)
            elif status == "SKIP":
                skipped.append(name)
            print(f"[{status}] {name}", flush=True)
            if status != "PASS" or options.verbose:
                print(result.stdout.rstrip(), flush=True)
    passed = len(names) - len(failed) - len(skipped)
    skip_summary = f", {len(skipped)} skipped" if skipped else ""
    print(f"{passed}/{len(names)} validation modules passed{skip_summary}", flush=True)
    report_timings(seconds)
    # Optional development checks can require platform-specific tools.
    return int(bool(failed or set(skipped).intersection(REQUIRED_CHECKS)))


if __name__ == "__main__":
    sys.exit(main())
