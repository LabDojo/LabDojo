"""Run the validation modules in independent processes."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re
import subprocess
import sys
import time

from labdojo.paths import ROOT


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checks", nargs="*", help="check names such as cli_guard or cli_fingerprint (default: all)")
    parser.add_argument("--jobs", type=int, default=1, help="maximum simultaneous checks")
    parser.add_argument("--verbose", action="store_true", help="show output from passing checks too")
    options = parser.parse_args()
    if options.jobs < 1:
        parser.error("--jobs must be positive")
    available = sorted(path.stem.removeprefix("validate_") for path in Path(__file__).parent.glob("validate_*.py"))
    names = list(dict.fromkeys(options.checks)) if options.checks else available
    missing = sorted(set(names).difference(available))
    if missing:
        parser.error(f"unknown checks: {', '.join(missing)}")

    failed = []
    skipped = []
    seconds = {}
    with ThreadPoolExecutor(max_workers=options.jobs) as workers:
        checks = {workers.submit(run, name): name for name in names}
        for future in as_completed(checks):
            name, (result, seconds[name]) = checks[future], future.result()
            if result.returncode:
                failed.append(name)
                status = "FAIL"
            elif re.search(r"(?m)^Ran 0 tests in [^\n]+\n\nOK \(skipped=[1-9][0-9]*\)$", result.stdout):
                # A unittest module skipped by setUpClass exits successfully without running any tests.
                skipped.append(name)
                status = "SKIP"
            else:
                status = "PASS"
            print(f"[{status}] {name}", flush=True)
            if status != "PASS" or options.verbose:
                print(result.stdout.rstrip(), flush=True)
    passed = len(names) - len(failed) - len(skipped)
    skip_summary = f", {len(skipped)} skipped" if skipped else ""
    print(f"{passed}/{len(names)} validation modules passed{skip_summary}", flush=True)
    report_timings(seconds)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
