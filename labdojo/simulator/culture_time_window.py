# Seeding stays on the culture grid. Full medium changes settle the old contents at the event time.
# Phenotype context: Wang et al. observed late senescence in confluent retinal pigment
# epithelial cells with ectopic AP4 expression (https://pubmed.ncbi.nlm.nih.gov/26439195/).
"""Standalone time window for a synthetic, already adherent cell population.

The prototype supports full medium changes. The damage plateau near 0.95
confluence remains outside the 0.84 upper scoring edge.
"""

from dataclasses import dataclass
from math import exp, isfinite, log1p, sqrt
from sys import float_info

from labdojo.simulator import plate_devices, sample_clock, sample_state as ss, theta
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator.liquid_model import rng_for


_ATCC = "ATCC Animal Cell Culture Guide, https://www.atcc.org/resources/culture-guides/animal-cell-culture-guide"
_CELL = ss.CELLS
_MEDIUM = ss.MEDIUM
_WELL = "A1"
_GRID_S = sample_clock.STEPS["culture"]
_WELL_AREA_MM2 = 32.0


def _assumption(value, unit, source, affects):
    return {"value": value, "unit": unit, "source": source, "affects": affects, "evidence": "assumption"}


def _cell_default(name, key="value"):
    return ss._culture_parameter(name, key)


def _projected_area_per_cell():
    return _WELL_AREA_MM2 / ss._culture_parameter("capacity")


_DAMAGE_SCOPE = "Full medium change is available. The damage plateau remains outside scoring (0.95 > 0.84)."


PARAMETERS = {
    "culture_window.lag_s": _assumption(
        {"null": 0.0, "near_zero": (0.0, _GRID_S), "active": _cell_default("lag_s", "range")}, "s",
        "Active range inherits sample_state.COMPONENT_PARAMETERS cell_population.lag_s, the uniform hidden "
        "lag draw for synthetic batches. The null and near-zero controls use zero and up to one project "
        "clock.step.culture_s integration step. "
        f"{_ATCC}, Getting started with an ATCC cell line, describes lag qualitatively. "
        "There is no matched time series for the fixture range.",
        "Batch growth onset. Early confluence that stays flat longer indicates longer lag."),
    "culture_window.medium_change_lag_rule": _assumption(
        "preserve_remaining", "rule",
        "Jaccard et al. (2014), Fig. 4A, https://doi.org/10.1002/bit.25115, measures net growth after feeding. "
        "García-Montero et al. (2001), Abstract, https://doi.org/10.1078/0171-9335-00209, measures transient "
        "stress signaling. Yeh and Fisher (1969), Effect of Medium Change on CI Cultures, "
        "https://doi.org/10.1083/jcb.40.2.382, measures cell cycle reentry after contact inhibition. "
        "The remaining seeding lag after exchange has no matched measurement in this fixture.",
        "A full exchange using the same medium leaves remaining lag unchanged, with no detachment or new cells."),
    "culture_window.growth_rate_per_s": _assumption(
        {"null": 1e-5, "near_zero": (9.95e-6, 1.005e-5), "active": _cell_default("rate_per_s", "range")}, "1/s",
        "Active range inherits sample_state.COMPONENT_PARAMETERS cell_population.rate_per_s, the uniform hidden "
        "growth-rate draw for synthetic batches. The midpoint and its narrow band are fixture controls. "
        f"{_ATCC}, Getting started with an ATCC cell line and Cell growth and propagation, describes exponential "
        "growth and cell counting. There are no matched data for this rate distribution.",
        "Batch growth pace. Steeper early confluence after both lags have elapsed indicates a higher rate."),
    "culture_window.kinetic_class_weights": _assumption(
        {"null": 0.1, "near_zero": 0.1, "active": 0.8}, "probability",
        "Synthetic mixture weights allocate batches to null, near-zero and active classes. There are no "
        "empirical class frequencies for this fixture.",
        "How frequently each kinetic control occurs."),
    "culture_window.initial_viability": _assumption(
        _cell_default("initial_viability"), "fraction",
        "Inherits sample_state.COMPONENT_PARAMETERS cell_population.initial_viability, the default viable fraction "
        "of a newly seeded synthetic population. "
        f"{_ATCC}, Cell growth and propagation, Cell viability, describes measurement. "
        "There is no seeding measurement supporting the fully viable fixture state.",
        "Initial live fraction and zero initial deaths."),
    "culture_window.seed_cells": _assumption(
        20_000.0, "cells/well",
        "Uses the upper bound of sample_handling.TASK_PARAMETERS lot.cell_count, a synthetic comparison fixture. "
        f"{_ATCC}, Cell growth and propagation, Cell counting, discusses cell-line-dependent inocula. "
        "There is no matched attached count for the fixture's initial state.",
        "Initial population and imaged coverage."),
    "culture_window.well_area_mm2": _assumption(
        _WELL_AREA_MM2, "mm^2",
        "Inherits CONFIG_PARAMETERS plate.well_area_mm2 from examples/minimal_workflow.toml, an approximately "
        "6.4 mm cylindrical well model that ignores the meniscus. "
        f"{_ATCC}, Culture vessels and surfaces, Multiwell plates, gives the same nominal 96-well growth area. "
        "The fixture has no specified plate product.",
        "Denominator for projected cell coverage."),
    "culture_window.fill_ul": _assumption(
        200.0, "uL/well",
        "Inherits sample_handling.TASK_PARAMETERS lot.volume_ul, a synthetic comparison fixture, and holds it "
        f"constant. {_ATCC}, Culture vessels and surfaces, Multiwell plates, gives a working-volume range "
        "that includes the chosen fill. There is no measured volume for the fixture.",
        "Liquid bookkeeping. Medium resource is tracked separately from liquid volume."),
    "culture_window.projected_area_per_cell": _assumption(
        _projected_area_per_cell(), "mm^2/cell",
        "Divides the registered well area by the shared sample_state cell_population.capacity to assign full "
        "coverage at capacity, per the mapping discussed in time_window_survey.md section 3.2. "
        "There are no matched area and count data for attached live and retained dead cells.",
        "Confluence from the area of attached live and dead cells."),
    "culture_window.initial_resource": _assumption(
        56_000.0, "cell equivalents/well",
        "Synthetic starting budget places the resource plateau below carrying capacity while leaving target "
        "coverage reachable, as motivated by time_window_survey.md sections 3.2 and 4.1. "
        "There is no matched growth curve in the fixture's cell-equivalent units.",
        "Number of possible births before resource exhaustion in the seeded well or after a full medium change."),
    "culture_window.resource_per_birth": _assumption(
        1.0, "cell equivalents/cell",
        "Inherits the unit debit in sample_state.CULTURE_STEP, also used by sample_types.grow_cells. "
        "One cell equivalent per birth defines the synthetic resource scale. "
        "There is no matched conversion to a measured medium constituent.",
        "Conversion from births to the resource debit."),
    "culture_window.damage_resource_threshold": _assumption(
        0.0, "cell equivalents/well",
        "The fixture starts damage at its defined resource exhaustion point to isolate the plateau. "
        f"{_ATCC}, Getting started with an ATCC cell line, describes decline without replenishment qualitatively. "
        "Wang et al. (https://pubmed.ncbi.nlm.nih.gov/26439195/), Abstract, reports an AP4 senescence endpoint "
        "in a different cell system. There is no matched threshold in cell equivalents.",
        f"At resource exhaustion, proliferation stops and post-plateau inactivation begins. {_DAMAGE_SCOPE}"),
    "culture_window.inactivation_rate_per_s": _assumption(
        _cell_default("depletion_loss_per_s"), "1/s",
        "Inherits sample_state.COMPONENT_PARAMETERS cell_population.depletion_loss_per_s, the assumed maximum "
        "depletion-driven loss rate. Wang et al. (https://pubmed.ncbi.nlm.nih.gov/26439195/), Abstract, measures "
        "AP4-associated senescence in confluent retinal pigment epithelial cells. "
        "There is no matched post-exhaustion live-to-dead time series for this rate.",
        f"Exponential live-to-dead conversion after the resource-limited plateau. {_DAMAGE_SCOPE}"),
    "culture_window.image_field_fraction": _assumption(
        plate_devices.PARAMETERS["cell_imager.field_fraction"].value, "fraction of well",
        "Inherits plate_devices.PARAMETERS cell_imager.field_fraction, the fraction of the well covered by one "
        "synthetic field. Agilent Lionheart FX data sheet 5994-3591EN, page 1, specifies a field for a particular "
        "optical setup. The fixture has no selected objective or matched field geometry.",
        "Finite-field noise in imager confluence and independent total count."),
    "culture_window.viability_noise_sd": _assumption(
        0.01, "fraction",
        "Synthetic observation noise for the in-place viability read. "
        f"{_ATCC}, Cell growth and propagation, Cell viability, describes dye exclusion with a cell count. "
        "There are no repeated measurements for the fixture's viability error distribution.",
        "Gaussian measurement error in viable fraction."),
    "culture_window.coverage_decimals": _assumption(
        plate_devices.PARAMETERS["cell_imager.coverage_decimals"].value, "decimal places",
        "Inherits plate_devices.PARAMETERS cell_imager.coverage_decimals, the displayed confluence precision, "
        "and applies it to both fractions. There is no matched imaging or viability output specification.",
        "Rounding of confluence and viable-fraction measurements."),
    "culture_window.observation_cost": _assumption(
        1, "observation credit/read",
        "Synthetic budget rule assigns the same arbitrary credit cost to each in-place read. "
        "Credits have no measured time or sample-use conversion.",
        "Budget debit for each confluence, count or viability read."),
    "culture_window.observation_budget": _assumption(
        24, "observation credits/batch",
        "Synthetic allowance for serial observations. There is no external standard for the fixture's credit cap.",
        "Maximum number of observations in the prototype."),
}


def _value(name):
    return PARAMETERS[f"culture_window.{name}"]["value"]


@dataclass(frozen=True)
class BatchKinetics:
    lag_s: float
    growth_rate_per_s: float


# validate_culture_time_window exercises both private contracts: theta._draw's class
# schema and IntegratedClock._step_culture's (duration, Conditions, seal) pieces and _wells accessor.
def _kinetic_draw(seed, name):
    classes = {}
    for label, weight in _value("kinetic_class_weights").items():
        spec = _value(name)[label]
        classes[label] = {"p": weight, "range" if isinstance(spec, tuple) else "value": spec}
    return theta._draw(seed, f"truth.culture_window.{name}", {"layer": "truth", "classes": classes}).value


def draw_kinetics(seed):
    """Draw independent batch kinetics in the existing theta seed partitions."""
    if type(seed) is not int or seed < 0:
        raise ValueError("batch seed must be a nonnegative integer")
    return BatchKinetics(_kinetic_draw(seed, "lag_s"), _kinetic_draw(seed, "growth_rate_per_s"))


_GROWTH = ss.time_rule(_CELL, "growth")


def _advance_culture(well, *, elapsed_s, damage_enabled):
    """Book births and inactivation against the same population and medium."""
    if not elapsed_s:
        return well
    cells = well.components[_CELL]
    resource = ss.amount(well, _MEDIUM)
    threshold = _value("damage_resource_threshold")
    resource_per_birth = _value("resource_per_birth")
    budget = max(0.0, resource - threshold) / resource_per_birth
    grown = _GROWTH.apply(well, elapsed_s=elapsed_s, medium=budget)
    total = ss.amount(grown, _CELL)
    plateau_s = elapsed_s
    if budget:
        births = total - cells.amount
        space = ss._culture_parameter("capacity") - cells.amount
        if not births:
            return grown
        if total < cells.amount + budget or budget >= space:
            return ss.with_amount(grown, _MEDIUM, max(threshold, resource - resource_per_birth * births))

        # Invert the shared logistic step with the entering live count and unoccupied space.
        live = cells.amount * cells.properties["viability"]
        rate = cells.properties["growth_rate_per_s"]
        growth_s = (log1p(budget / live) - log1p(-budget / space)) / rate
        plateau_s = max(0.0, elapsed_s - cells.properties["lag_s"] - growth_s)
        grown = ss.with_amount(grown, _MEDIUM, threshold)
    if damage_enabled and plateau_s:
        viability = ss.property_of(grown, _CELL, "viability") * exp(-_value("inactivation_rate_per_s") * plateau_s)
        grown = ss.with_amount(grown, _CELL, total, viability=viability)
    return grown


CULTURE_STEP = ss.Operation("culture_time_window", _advance_culture, reads=(_CELL, _MEDIUM),
                            changes=(_CELL, _MEDIUM))


class _CultureClock(sample_clock.IntegratedClock):
    def __init__(self, seed, damage_enabled, *, content_history):
        # The seed is fully attached, so settling has no effect at any resolution.
        super().__init__(seed=seed, steps={"settling": _GRID_S}, content_history=content_history)
        self._damage_enabled = damage_enabled

    def _step_culture(self, tracked, pieces):
        elapsed_s = sum(duration for duration, _, _ in pieces)
        wells = self._wells(tracked)
        wells[_WELL] = CULTURE_STEP.apply(wells[_WELL], elapsed_s=elapsed_s, damage_enabled=self._damage_enabled)


def _unit_interval(value):
    return min(1.0, max(0.0, value))


def _coverage(count, area_mm2):
    return _unit_interval(count * _projected_area_per_cell() / area_mm2)


def _field_count(count, rng):
    if rng is None:
        return count
    field = _value("image_field_fraction")
    mean = count * field
    return max(0.0, rng.gauss(mean, sqrt(mean * (1.0 - field)))) / field


def _image(view, *, rng, area_mm2):
    return round(_coverage(_field_count(view.amount(_CELL), rng), area_mm2), _value("coverage_decimals"))


def _count(view, *, rng, area_mm2):
    return round(_field_count(view.amount(_CELL), rng))


def _viability(view, *, rng, area_mm2):
    fraction = view.property(_CELL, "viability")
    if rng is not None:
        fraction = rng.gauss(fraction, _value("viability_noise_sd"))
    return round(_unit_interval(fraction), _value("coverage_decimals"))


_OBSERVATIONS = {
    name: ss.Observation(name, measure, reads=(_CELL,))
    for name, measure in (("confluence", _image), ("cell_count", _count), ("viability", _viability))
}


@dataclass(frozen=True)
class CultureState:
    """Evaluator snapshot. The retained dead pool also records every inactivated cell."""

    age_s: float
    viable_cells: float
    dead_cells: float
    medium_resource: float
    confluence: float
    viability: float

    @property
    def damage_fraction(self):
        return 1.0 - self.viability


@dataclass(frozen=True)
class Reading:
    time_s: float
    value: float | int
    cost: int


class CultureTimeWindow:
    """One standalone well, seeded and continuously cultured from an absolute grid boundary."""

    def __init__(self, seed, *, start_s=0, kinetics=None, damage_enabled=True, noise_enabled=True):
        if type(start_s) not in (int, float) or not isfinite(start_s) or start_s < 0 or start_s % _GRID_S:
            raise ValueError("culture must start on an absolute culture grid boundary")
        if type(seed) is not int or seed < 0:
            raise ValueError("batch seed must be a nonnegative integer")
        kinetics = draw_kinetics(seed) if kinetics is None else kinetics
        cell = ss.state(_CELL, _value("seed_cells"), suspended=0.0, viability=_value("initial_viability"),
                        lag_s=kinetics.lag_s, growth_rate_per_s=kinetics.growth_rate_per_s)
        fill_ul = _value("fill_ul")
        well = Well(fill_ul, 0.0, components=ss.components({_CELL: cell, _MEDIUM: _value("initial_resource")}))
        self._plate = Plate("culture-time-window", "96-well", _value("well_area_mm2"), fill_ul, {}, {_WELL: well})
        self._clock = _CultureClock(seed, damage_enabled, content_history="event_settled")
        self._clock.advance_to(start_s)
        self._clock.track(self._plate, lambda: sample_clock.Conditions(culture=True))
        self._start_s = float(start_s)
        self._seed = seed
        self._noise_enabled = noise_enabled
        self._observation_counts = {}

    @property
    def observations_remaining(self):
        return _value("observation_budget") - _value("observation_cost") * sum(self._observation_counts.values())

    def advance_to(self, time_s):
        """Advance to an absolute time in seconds."""
        self._clock.advance_to(time_s)

    def change_medium(self, *, at_s):
        """Replace all medium with an equal volume of the same fresh medium at an absolute time."""
        if type(at_s) not in (int, float) or not self._clock.time_s <= at_s <= float_info.max:
            raise ValueError("Medium change needs a finite, nondecreasing absolute time")
        self.advance_to(at_s)
        settled = self._clock.settle_wells(self._plate, [_WELL])
        exchanges = None
        try:
            old = settled[_WELL]
            # The attached population retains its viability and remaining lag.
            self._plate.wells[_WELL] = ss.with_amount(old, _MEDIUM, _value("initial_resource"))
            exchanges = {_WELL: (0.0, old.volume_ul)}
        finally:
            self._clock.commit_settlements(self._plate, exchanges=exchanges)
        return {"applied_s": self._clock.time_s}

    def _well_at_time(self):
        return self._clock.view(self._plate)[_WELL]

    def snapshot(self):
        """Read evaluator state including the unfinished grid interval, without committing it."""
        well = self._well_at_time()
        total = ss.amount(well, _CELL)
        viability = ss.property_of(well, _CELL, "viability")
        dead = ss.property_of(well, _CELL, "nonviable_count")
        return CultureState(self._clock.time_s - self._start_s, total - dead, dead, ss.amount(well, _MEDIUM),
                            _coverage(total, self._plate.well_area_mm2), viability)

    def observe(self, kind):
        """Buy one in-place measurement. A reading consumes no cells or culture time."""
        if kind not in _OBSERVATIONS:
            raise ValueError(f"unknown culture observation: {kind}")
        cost = _value("observation_cost")
        if self.observations_remaining < cost:
            raise ValueError("culture observation budget exhausted")
        time_s = self._clock.time_s
        acquisition = (time_s, kind)
        repeat = self._observation_counts.get(acquisition, 0)
        rng = rng_for(self._seed, ("culture-time-window", time_s.hex(), repeat), kind) if self._noise_enabled else None
        value = _OBSERVATIONS[kind].observe(self._well_at_time(), rng=rng, area_mm2=self._plate.well_area_mm2)
        self._observation_counts[acquisition] = repeat + 1
        return Reading(time_s, value, cost)
