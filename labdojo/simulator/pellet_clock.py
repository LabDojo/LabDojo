"""Opt-in pellet clock for the time-window workcell."""

from dataclasses import dataclass, replace
from math import exp, expm1, fsum

from labdojo.simulator import cell_pelleting as prototype, sample_state as ss
from labdojo.simulator.pellet_conditions import SpinConditions
from labdojo.simulator.sample_clock import IntegratedClock, relax_temperature


_CHO_SOURCE = "Wahrheit 和 Heinzle，P42，Results 第 4 段，https://doi.org/10.1186/1753-6561-7-S6-P42。"
_WATER_SOURCE = "IAPWS SR6-08(2011)，https://iapws.org/public/documents/fKF3T/LiquidWater.pdf#page=8。"

PELLET_CLOCK_PARAMETERS = {
    "pellet.rcf_damage_onset": prototype._parameter(
        2000.0, "× g", _CHO_SOURCE + "方向有一手出处，数值未标定。仅用于开发场景。",
        "超过此力才产生 RCF 膜损伤。", clue="对比同批、同温度、同满速剂量的两档膜完整率。"),
    "pellet.rcf_damage_span": prototype._parameter(
        1000.0, "× g", _CHO_SOURCE + "三期 d3 用相邻试验点的间隔归一化。方向有一手出处，数值未标定。",
        "超阈 RCF 的归一化尺度，仅用于开发场景。"),
    "pellet.rcf_damage_slope": prototype._parameter(
        {"default": 0.0, "near_zero": (0.0, 5e-5), "active": (0.006, 0.009)}, "1/s",
        _CHO_SOURCE + "三期 d3 的合成开发区间，近零范围下端为开区间。方向有一手出处，数值未标定。",
        "每批显式选用开发斜率，常规默认为零。三池同权，活细胞转为完整死细胞。",
        clue="总细胞回收相近时，比较配对参比与标准重悬的膜完整率。"),
    "pellet.water_viscosity": prototype._parameter(
        {"t_star_k": 300.0, "terms": ({"a": 280.68, "b": -1.9}, {"a": 511.45, "b": -7.7},
                                    {"a": 61.131, "b": -19.6}, {"a": 0.45903, "b": -40.0}),
         "range_k": (253.15, 383.15), "celsius_offset_k": 273.15}, "K, µPa·s, dimensionless",
        _WATER_SOURCE + "§3.2 式 7、表 5 及 §3.3 适用范围。摄氏到开尔文按单位定义换算。",
        "0.1 MPa 纯水动力黏度。超出相关式范围时以最近端点计算。", evidence="spec"),
    "pellet.viscosity_reference": prototype._parameter(
        24.0, "°C", _WATER_SOURCE + "三期 d2 以原型液温作为速度参照。"
        "实测方向见 Šints 等，Results 与图 1，https://doi.org/10.1371/journal.pone.0322069。",
        "以纯水相对黏度代理培养液，只修正捕获速率。缺失液温时沿用参照速率。",
        clue="比较相同体积和 RCF 下，预平衡同批样品的上清比例。"),
}

_DAMAGE_ONSET_G = PELLET_CLOCK_PARAMETERS["pellet.rcf_damage_onset"]["value"]
_DAMAGE_SPAN_G = PELLET_CLOCK_PARAMETERS["pellet.rcf_damage_span"]["value"]
_DEFAULT_DAMAGE = PELLET_CLOCK_PARAMETERS["pellet.rcf_damage_slope"]["value"]["default"]
_WATER_VISCOSITY = PELLET_CLOCK_PARAMETERS["pellet.water_viscosity"]["value"]
_REFERENCE_C = PELLET_CLOCK_PARAMETERS["pellet.viscosity_reference"]["value"]


@dataclass(frozen=True)
class PelletKinetics(prototype.Kinetics):
    """Evaluator-only rates for one batch. Positive damage is for development fixtures."""

    rcf_damage_per_s: float = _DEFAULT_DAMAGE

    def __post_init__(self):
        super().__post_init__()
        prototype._nonnegative(self.rcf_damage_per_s, "rcf_damage_per_s")


def draw_kinetics(seed, stratum, *, rcf_damage_per_s=_DEFAULT_DAMAGE):
    """Draw the prototype's batch rates with an explicit development damage coefficient."""
    kinetics = prototype.draw_kinetics(seed, stratum)
    return PelletKinetics(kinetics.speed_mm_s, kinetics.compaction, rcf_damage_per_s)


def register_pools():
    """Register the two pellet components before a factory decodes initial wells."""
    prototype._register_pools()


def seeded_components(*, cells=None, viability=None):
    """Return initial suspension components for a factory that also calls bind_batch."""
    return dict(prototype.suspension(cells=cells, viability=viability).components)


def resuspend(well):
    """Apply the prototype release rule to a settled well for a later resuspension action."""
    released = prototype._RESUSPEND.apply(well)
    prototype._check_balance((well,), (released,))
    return released


def _water_viscosity(temperature_c):
    low, high = _WATER_VISCOSITY["range_k"]
    kelvin = min(high, max(low, temperature_c + _WATER_VISCOSITY["celsius_offset_k"]))
    reduced = kelvin / _WATER_VISCOSITY["t_star_k"]
    return fsum(term["a"] * reduced ** term["b"] for term in _WATER_VISCOSITY["terms"])


_REFERENCE_VISCOSITY = _water_viscosity(_REFERENCE_C)


def _step_pools(well, *, kinetics, rcf_g, elapsed_s, area_mm2, temperature_c):
    if not rcf_g or not elapsed_s or well.volume_ul <= well.droplet_ul:
        return well
    viscosity_factor = 1.0 if temperature_c is None else _REFERENCE_VISCOSITY / _water_viscosity(temperature_c)
    moved = prototype._spin(well, kinetics=replace(kinetics, speed_mm_s=kinetics.speed_mm_s * viscosity_factor),
                            rcf_g=rcf_g, elapsed_s=elapsed_s, area_mm2=area_mm2)
    dose = kinetics.rcf_damage_per_s * (max(0.0, rcf_g - _DAMAGE_ONSET_G) / _DAMAGE_SPAN_G) * elapsed_s
    converted = 0.0
    if dose:
        # Applying a common survival factor commutes with the three-pool transition.
        survival, loss = exp(-dose), -expm1(-dose)
        pools = prototype.pool_amounts(moved)
        converted = fsum(live * loss for live, _ in pools)
        if converted:
            moved = prototype._with_pools(moved, ((live * survival, dead + live * loss) for live, dead in pools))
    if moved is not well:
        prototype._check_balance((well,), (moved,), converted=converted)
    return moved


_PELLET_STEP = ss.Operation("pellet_clock_step", _step_pools, reads=(ss.LIQUID, *prototype.POOLS),
                            changes=prototype.POOLS)


class PelletClock(IntegratedClock):
    """Advance batch-bound wells on the shared temperature and settling grid."""

    def __init__(self, *, seed, kinetics_by_batch, model=1, seal_factors=None, temperature_tau_s=None,
                 content_history="event_settled"):
        step_s = prototype.parameter("settling_step_s")
        super().__init__(seed=seed, steps={"temperature": step_s, "settling": step_s}, model=model,
                         seal_factors=seal_factors, temperature_tau_s=temperature_tau_s, content_history=content_history)
        register_pools()
        self._kinetics_by_batch = dict(kinetics_by_batch)
        self._batch_ids = {}
        self._temperature_step = None

    def bind_batch(self, plate, well, batch_id):
        """Bind a well to an evaluator batch.

        An empty or untracked well may be bound before seeding. Passing None clears the binding.
        For a replacement, settle the old contents and commit the exchange before rebinding at the same time.
        """
        key = plate.id, well
        if batch_id is None:
            self._batch_ids.pop(key, None)
        else:
            if batch_id not in self._kinetics_by_batch:
                raise ValueError("Unknown pellet batch")
            self._batch_ids[key] = batch_id

    def _advance_plate(self, tracked, time_s):
        try:
            return super()._advance_plate(tracked, time_s)
        finally:
            self._temperature_step = None

    def _apply_partial_steps(self, scratch, tracked):
        try:
            return super()._apply_partial_steps(scratch, tracked)
        finally:
            self._temperature_step = None

    def _apply_step(self, name, target, tracked, low, high, *, skip_empty=False):
        plate = target.plate
        if name == "temperature":
            # The base clock updates temperature before settling at the same boundary. Capture the
            # state before that update, including each entry-time group of an event-settled well.
            if self._temperature_step is None or self._temperature_step[0] != high:
                self._temperature_step = high, {}
            self._temperature_step[1].update((well, sample.temperature_c) for well, sample in plate.wells.items())
        if name != "settling":
            return super()._apply_step(name, target, tracked, low, high, skip_empty=skip_empty)

        start_temperatures = (self._temperature_step[1] if self._temperature_step is not None
                              and self._temperature_step[0] == high else {})
        pieces = self._timed_pieces(tracked, low, high)
        for well_name, well in sorted(plate.wells.items()):
            batch_id = self._batch_ids.get((plate.id, well_name))
            if batch_id is None or not any(pool in well.components for pool in prototype.POOLS):
                continue
            kinetics = self._kinetics_by_batch[batch_id]
            temperature_c = start_temperatures.get(well_name, well.temperature_c)
            for start, duration, conditions, _ in pieces:
                # The plate can also be in an ordinary ambient condition during transit.
                if not conditions.shaking_accel_m_s2:
                    rcf_g = conditions.rcf_g if isinstance(conditions, SpinConditions) else 1.0
                    well = _PELLET_STEP.apply(well, kinetics=kinetics, rcf_g=rcf_g,
                                              elapsed_s=duration, area_mm2=plate.well_area_mm2,
                                              temperature_c=temperature_c)
                if temperature_c is not None and conditions.temperature_c is not None:
                    # Replay even non-settling pieces to get the start temperature of the next piece.
                    if self.model == 2:
                        temperature_c = relax_temperature(temperature_c, conditions, start, duration,
                                                          self.temperature_tau_s)
                    else:
                        temperature_c += (conditions.temperature_c - temperature_c) * -expm1(
                            -duration / self.temperature_tau_s)
            plate.wells[well_name] = well
