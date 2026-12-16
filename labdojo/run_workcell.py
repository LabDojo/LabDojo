"""File-path launcher for labdojo.simulator.run_workcell."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from labdojo.simulator.run_workcell import main

    main()
