"""Former module path for persisted liquid-state records."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from labdojo.simulator.liquid_model import Reservoir, Tip
