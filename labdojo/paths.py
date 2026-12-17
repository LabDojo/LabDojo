"""File locations shared by the local simulator and packaged sidecar."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORKCELLS = ROOT / "panel" / "models" / "workcells"

# Optional development directories. The local simulator does not require them.
REPO = ROOT.parent
BENCHMARK_RESULTS = REPO / "benchmarks" / "results"
HARBOR_EXAMPLES = REPO / "benchmarks" / "harbor-examples"
