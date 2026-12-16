"""File-path launcher for labdojo.simulator.absorbance_reader."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from labdojo.simulator.absorbance_reader import Plate, Well, main

if __name__ == "__main__":

    main()
