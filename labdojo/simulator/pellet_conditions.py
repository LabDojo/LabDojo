"""Public sample conditions for the centrifuge pelleting time window.

The pellet clock reads ``rcf_g`` from the conditions history; the refrigerated centrifuge supplies them.
Both sides import this module so they share one interface. The prototype keeps its private copy in
``cell_pelleting._runtime_types`` unchanged.
"""

from dataclasses import dataclass
from math import isfinite

from labdojo.simulator.sample_clock import Conditions


@dataclass(frozen=True)
class SpinConditions(Conditions):
    """Conditions with the relative centrifugal force acting on the sample, in multiples of g.

    ``rcf_g`` is 1.0 on the bench (gravity only) and the spin RCF inside a running centrifuge.
    """

    rcf_g: float = 1.0

    def __post_init__(self):
        super().__post_init__()
        value = self.rcf_g
        if type(value) not in (int, float) or not isfinite(value) or value < 0:
            raise ValueError("rcf_g must be a finite nonnegative number")
