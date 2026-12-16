"""Per-well clock for the synthetic culture time window."""

from dataclasses import dataclass
from functools import lru_cache
from math import fsum, isfinite

from labdojo.simulator import culture_time_window as culture, sample_state as ss
from labdojo.simulator.liquid_model import rng_for
from labdojo.simulator.sample_clock import Conditions, IntegratedClock


@dataclass(frozen=True)
class CultureConditions(Conditions):
    """Chamber conditions with CO2 percent recorded in the clock's condition history."""

    co2_percent: float | None = None

    def __post_init__(self):
        super().__post_init__()
        value = self.co2_percent
        if value is not None and (type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100):
            raise ValueError("co2_percent must be between 0 and 100")


@lru_cache(maxsize=128, typed=True)
def _plate_kinetics(seed):
    # The scenario seed identifies the suspension shared by the plate's seeded wells.
    return culture.draw_kinetics(seed)


def _seeded_count(seed, well):
    rng = rng_for(seed, ("culture_window", well), "seeded_count")
    # Count unit-rate Poisson arrivals over an interval equal to the nominal inoculum.
    mean = culture._value("seed_cells")
    arrivals = 0
    elapsed = rng.expovariate(1.0)
    while elapsed <= mean:
        arrivals += 1
        elapsed += rng.expovariate(1.0)
    return arrivals


def seeded_components(seed, well):
    """Return a well's sampled inoculum from the scenario's shared suspension."""
    kinetics = _plate_kinetics(seed)
    return {
        ss.CELLS: ss.state(ss.CELLS, _seeded_count(seed, well), suspended=0.0,
                           viability=culture._value("initial_viability"), lag_s=kinetics.lag_s,
                           growth_rate_per_s=kinetics.growth_rate_per_s),
        ss.MEDIUM: culture._value("initial_resource"),
    }


class CultureClock(IntegratedClock):
    """Apply the prototype's growth and inactivation rule on the shared culture grid."""

    def __init__(self, *, seed, model=1, seal_factors=None, temperature_tau_s=None, content_history="event_settled"):
        super().__init__(seed=seed, model=model, seal_factors=seal_factors, temperature_tau_s=temperature_tau_s,
                         content_history=content_history)

    def _step_culture(self, tracked, pieces):
        # The base clock supplies only active culture intervals and applies per-well entry cutoffs.
        elapsed_s = fsum(duration for duration, _, _ in pieces)
        if not elapsed_s:
            return
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            if ss.CELLS in well.components:
                wells[name] = culture.CULTURE_STEP.apply(well, elapsed_s=elapsed_s, damage_enabled=True)
