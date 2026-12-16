"""Runtime data is resolved relative to the installed package."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORKCELLS = ROOT / "panel" / "models" / "workcells"
