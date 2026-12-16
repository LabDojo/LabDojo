"""Integrated sample clock: the inner layer of the two-layer time model (fidelity plan 3.5).

The outer layer stays discrete-event: the workcell schedules steps, devices hold plates and run jobs,
and every command happens at one time. Between events, time-dependent processes act on the sample
state. This module integrates them on fixed grids anchored at t = 0, one grid per process:

    process       grid step (CLOCK_PARAMETERS)   acts while                      changes
    mixing        clock.step.mixing_s            the plate is shaken             inhomogeneity
    temperature   clock.step.temperature_s       conditions give a temperature   temperature_c of tracked wells
    evaporation   clock.step.evaporation_s       temperature and humidity known  volume_ul (water only)
    settling      clock.step.settling_s          the plate rests (not shaken)    suspended fraction of particulates
    reaction      clock.step.reaction_s          a component has a "reaction" rule  that component
    culture       clock.step.culture_s           the plate is in culture         cell_population, culture_medium

Step k of a process covers [(k - 1) h, k h]. The clock records the conditions of each plate as a history
of constant pieces: every call ``advance_to(t)`` closes the piece since the previous call with the
conditions reported at that moment (conditions only change at events, and every event advances the clock
to its own time first), and equal neighbouring pieces merge. Step k is applied once the clock reaches
k h: each process integrates exactly over the pieces inside the step (time-weighted evaporation, exact
exponential mixing decay, settling and temperature relaxation, culture time), acting on the plate state
of that moment, so a discrete event inside a step (a dispense, a seal) acts before the rest of the step.
Boundaries of all processes are applied in time order (ties in the order of the table). The state at any
time is a function of that time and of the events before it only: advancing the same interval in one call
or in any number of pieces gives byte-identical states (partition invariance). Devices and readers advance
the clock through their ``clock`` hook before a job starts, finishes or measures.

The clock is global: it advances every tracked plate, whether it sits in a running device, an idle
device or on a buffer. Each plate reports its conditions through a callable given to ``track``.

Noise. Evaporation scatter is a per-well multiplier drawn once from a hash of the seed, the plate and the
well (the same coefficient of variation as plate_devices ``evaporation.noise_cv``), so no random stream
depends on how often the clock is advanced.

The default clock of every workcell and task stays the discrete one (``clock = "discrete"``); a workflow
selects this module with ``clock = "integrated"``.

The integrated clock defaults to legacy content history. With ``content_history = "event_settled"``,
settle a nonempty well before replacing its contents so only the remaining part of each step acts on
the new contents.

Time model 2 (stage M4, opt-in with ``time_model = 2``; time model 1 above stays bit for bit). The same grids
and the same partition invariance, with these changes (parameters in M4_PARAMETERS):

    temperature   the surroundings may ramp: Conditions.ramp = (t0_s, start_c, rate_c_s) moves the air or chamber
                  temperature linearly from start_c towards temperature_c from the absolute time t0_s, then holds
                  it (a device ramping to its setpoint, plate_devices); the well relaxes exactly against the
                  piecewise linear forcing. ``watch_temperature`` counts, per well, the active seconds of each
                  temperature step that ends inside a band (time at temperature).
    evaporation   driven by the vapour-pressure difference between the liquid surface at the well temperature and
                  the air, e_s(T_well) - e_a (Dalton form, Penman 1948), where e_a = Conditions.vapour_hpa or
                  RH e_s(T_air); a well without a temperature uses the air temperature, which gives time model 1's
                  e_s(T_air) (1 - RH). Seal factors may be set per clock (``seal_factors``: a film lot).
    mixing        while a sealed plate is shaken, droplets form under the film on this grid towards a saturation
                  level (plate_devices.shake_step), so a split sealed shake equals one shake. Open-plate splash
                  stays a job effect, as in time model 1 (left out: no task's reward depends on it).
    lag           the well's thermal time constant may be set per clock (``temperature_tau_s``: a plate lot).
"""

from collections.abc import MutableMapping
from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
import hashlib
from math import copysign, exp, expm1, floor, inf, isfinite, nextafter
from random import Random
import re
from types import MemberDescriptorType

from labdojo.simulator import labware
from labdojo.simulator import plate_devices
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types


MODES = ("discrete", "integrated")
MODELS = (1, 2)
CONTENT_HISTORIES = ("legacy", "event_settled")
PROCESS_ORDER = ("mixing", "temperature", "evaporation", "settling", "reaction", "culture")
_EXCHANGE_VOLUME_ABS_TOL_UL = 1e-9  # Allow rounding when recombining retained and added volumes.
_NO_CONDITIONS = object()
_STEP_SOURCE = ("numerical resolution chosen by this project, short against the time scale of the process ({}); "
                "conditions are integrated exactly inside a step, the step sets when the state catches up and "
                "how a discrete event inside a step is ordered against it")
CLOCK_PARAMETERS = {
    "clock.mode_default": {
        "value": "discrete", "unit": "-", "evidence": "assumption",
        "source": "selection rule of this project: workflows without clock = 'integrated' keep the discrete clock bit for bit",
    },
    "clock.content_history_default": {
        "value": "legacy", "unit": "-", "evidence": "assumption",
        "source": "project selection rule from the S20 design: existing integrated clocks keep legacy content history",
        "affects": "积分时钟默认沿用原有孔内容历史，显式选择 event_settled 才按孔结算",
    },
    "clock.process_order": {
        "value": PROCESS_ORDER, "unit": "-", "evidence": "assumption",
        "source": "order in which processes whose grid boundaries coincide are applied; fixed so results are deterministic",
    },
    "clock.step.mixing_s": {
        "value": 1.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("orbital mixing time constant mixing.tau_ref_s = 30 s at the reference acceleration"),
    },
    "clock.step.temperature_s": {
        "value": 10.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("clock.temperature_tau_s"),
    },
    "clock.step.evaporation_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("hours for a percent-level loss (evaporation.ref_duration_h)"),
    },
    "clock.step.settling_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("settling and adhesion e-folding times of hours (cell_population.adhesion_tau_s)"),
    },
    "clock.inert_beads.reference_accel_m_s2": {
        "value": 8.0, "unit": "m/s²", "evidence": "assumption",
        "source": "Acceleration normalization chosen for the synthetic BioShake development scenario; "
                  "not a measured bead release threshold",
        "affects": "将实际轨道加速度换算为惰性标珠的重悬剂量",
    },
    "clock.inert_beads.resuspension_tau_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption",
        "source": "Synthetic e-folding time of the settled fraction at the reference acceleration. "
                  "Myers et al. support the qualitative direction only (docs/evidence/inert_particle_readout_evidence.md).",
        "affects": "显式启用时，摇床作业实际时长与惰性标珠悬浮份额的关系",
    },
    "clock.inert_bead_rcf.diameter_um": {
        "value": 4.19, "unit": "µm", "evidence": "assumption",
        "source": "Synthetic input anchored to the mean polystyrene sphere diameter in Thomas Brian LeFevre, "
                  "Colloids, Diagnostics, and 3D-Printed Hydrogels, fig. 2.3, pp. 64-65; no matched plate or lot.",
        "affects": "显式启用的惰性微珠低雷诺数速度尺度，按直径平方变化",
    },
    "clock.inert_bead_rcf.bead_density_kg_m3": {
        "value": 1055.0, "unit": "kg/m³", "evidence": "assumption",
        "source": "Thermo Fisher F13082 lot 2161862 CoA gives 1.055 g/cm³ for undyed polystyrene; "
                  "the lot has a different diameter and medium.",
        "affects": "惰性微珠合成算例的浮力密度差",
    },
    "clock.inert_bead_rcf.water_density_kg_m3": {
        "value": 998.2, "unit": "kg/m³", "evidence": "assumption",
        "source": "Rounded reference for pure water at 20 °C and 0.1 MPa, IAPWS SR6-08. Held fixed in the fixture.",
        "affects": "惰性微珠合成算例的介质密度，不随设备温度动态校准",
    },
    "clock.inert_bead_rcf.water_viscosity_pa_s": {
        "value": 0.0010016, "unit": "Pa·s", "evidence": "assumption",
        "source": "Pure water reference at 293.15 K, IAPWS G5-01. Held fixed in this isothermal software fixture.",
        "affects": "惰性微珠合成算例的 Stokes 阻力",
    },
    "clock.inert_bead_rcf.removal_rule": {
        "value": "exp(-v_1g * integral(RCF * dt) / column_height)", "unit": "-", "evidence": "assumption",
        "source": "Stokes speed scale from doi:10.3390/nano11051114, section 2.1, eq. 2. "
                  "First-order capture is a synthetic closure, not a measured concentration curve.",
        "affects": "用实时转子 RCF 推进单一悬浮份额，粒数总量保留在原孔",
    },
    "clock.step.reaction_s": {
        "value": 10.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("no in-well reaction is registered yet; chosen for reactions of minutes"),
    },
    "clock.step.culture_s": {
        "value": 600.0, "unit": "s", "evidence": "assumption",
        "source": _STEP_SOURCE.format("growth lag of hours and doubling times near a day (cell_population.rate_per_s)"),
    },
    "clock.temperature_tau_s": {
        "value": 900.0, "unit": "s", "evidence": "assumption",
        "source": "e-folding time for a well to reach its surroundings. Molecular Devices SpectraMax temperature-control "
                  "kinetics note: a 96-well plate with 100 uL per well takes about 30 min from 21 to 37 C (86 % of a step at 900 s)",
    },
}
STEPS = {name: CLOCK_PARAMETERS[f"clock.step.{name}_s"]["value"] for name in PROCESS_ORDER}
TEMPERATURE_TAU_S = CLOCK_PARAMETERS["clock.temperature_tau_s"]["value"]
WELL_NAME = re.compile(r"([A-H])([1-9]|1[0-2])")

# ---------------------------------------------------------------- time model 2 (stage M4)
# Separate block in the liquid_model.PARAMETERS convention; parameter_registry.py reads it.
M4_PARAMETERS = {
    "clock.time_model_default": {
        "value": 1, "unit": "-", "evidence": "assumption",
        "source": "selection rule of this project: workflows without time_model = 2 keep time model 1 (stage M1) bit for bit",
        "affects": "哪些积分时钟工作流使用 M4 的时间过程；不设置时 M1 的结果逐位不变",
    },
    "clock.m4.evaporation_driving_force": {
        "value": "e_s(T_well) - e_a", "unit": "-", "evidence": "measured",
        "source": ("Dalton-type evaporation, rate proportional to the vapour-pressure difference between the water "
                   "surface and the air (Penman 1948, Proc. R. Soc. A 193:120); e_s from the Magnus fit already "
                   "registered (evaporation.magnus_*); the rate constant stays plate_devices' Artel-based reference "
                   "flux. Condensation (negative difference) is not modelled: the flux stops at zero"),
        "affects": "时间模型 2 中蒸发按孔温而不是气温计算；冷孔在暖湿空气中不蒸发",
    },
    "clock.m4.inhomogeneity_floor": {
        "value": 1e-12, "unit": "1", "evidence": "assumption",
        "source": "numerical floor of this project: an inhomogeneity decayed below it is set to 0 (time model 2 only)",
        "affects": "数值下限：衰减到很小的不均匀度直接归零，减少无效计算",
    },
    "clock.m4.droplet_floor_ul": {
        "value": 1e-9, "unit": "µL", "evidence": "assumption",
        "source": "numerical floor of this project: droplet growth smaller than this per step is skipped (time model 2 only)",
        "affects": "数值下限：膜下液滴接近饱和后不再逐步更新",
    },
    "clock.m4.ramp_shape": {
        "value": "linear at the device ramp rate, then hold", "unit": "-", "evidence": "assumption",
        "source": ("a controller ramping at a set rate (the ramp_rate setting of the incubated shaker, instrument "
                   "layer); the well follows with the first-order lag clock.temperature_tau_s, solved exactly for "
                   "linear forcing: T = E(t) - r tau + (T0 - E0 + r tau) exp(-t / tau)"),
        "affects": "板从台面进入加热设备后孔温上升的时间进程",
    },
}


@dataclass(frozen=True)
class Conditions:
    """Surroundings of a plate between events.

    temperature_c, relative_humidity  air or chamber; None switches evaporation (and, for temperature,
                                      equilibration) off, like a workcell without an environment
    shaking_accel_m_s2                orbital acceleration of a running shaker; 0 when resting
    culture                           True inside a running incubation (cell growth acts)
    ramp                              time model 2: (t0_s, start_c, rate_c_s), the air temperature moves linearly
                                      from start_c at absolute time t0_s towards temperature_c, then holds it
    vapour_hpa                        time model 2: water vapour pressure of the air (None: RH e_s(T_air))
    drift                             time model 2: (onset_s, rate_c_s), a drift rate * max(0, t - onset_s) added
                                      to the air temperature (a drifting controller sensor)
    floor_c                           time model 2: lowest air temperature of the ramp and drift (a heater-only
                                      chamber cannot go below room temperature); None: no floor
    """

    temperature_c: float | None = None
    relative_humidity: float | None = None
    shaking_accel_m_s2: float = 0.0
    culture: bool = False
    ramp: tuple | None = None
    vapour_hpa: float | None = None
    drift: tuple | None = None
    floor_c: float | None = None

    def __post_init__(self):
        sample_state.check_temperature(self.temperature_c)
        if self.relative_humidity is not None and not (isfinite(self.relative_humidity) and 0 <= self.relative_humidity <= 1):
            raise ValueError("relative_humidity must be between 0 and 1")
        if not (isfinite(self.shaking_accel_m_s2) and self.shaking_accel_m_s2 >= 0):
            raise ValueError("shaking_accel_m_s2 must be finite and nonnegative")
        if self.ramp is not None:
            if (self.temperature_c is None or len(self.ramp) != 3
                    or not all(type(v) in (int, float) and isfinite(v) for v in self.ramp) or self.ramp[2] <= 0):
                raise ValueError("ramp must be (t0_s, start_c, rate_c_s > 0) with a target temperature_c")
        if self.vapour_hpa is not None and not (isfinite(self.vapour_hpa) and self.vapour_hpa >= 0):
            raise ValueError("vapour_hpa must be finite and nonnegative")
        if self.drift is not None and (self.temperature_c is None or len(self.drift) != 2
                                       or not all(type(v) in (int, float) and isfinite(v) for v in self.drift)):
            raise ValueError("drift must be (onset_s, rate_c_s) with a target temperature_c")
        if self.floor_c is not None and (type(self.floor_c) not in (int, float) or not isfinite(self.floor_c)):
            raise ValueError("floor_c must be a finite temperature")


def _drift_term(conditions, time_s):
    if conditions.drift is None:
        return 0.0
    onset, rate = conditions.drift
    return rate * max(0.0, time_s - onset)


def air_temperature(conditions, time_s):
    """Air or chamber temperature of ``conditions`` at absolute time ``time_s`` (time model 2 ramps and drift)."""
    target = conditions.temperature_c
    if target is None or (conditions.ramp is None and conditions.drift is None):
        return target
    base = target
    if conditions.ramp is not None:
        t0, start, rate = conditions.ramp
        span = target - start
        moved = rate * max(0.0, time_s - t0)
        base = target if moved >= abs(span) else start + copysign(moved, span)
    air = base + _drift_term(conditions, time_s)
    return air if conditions.floor_c is None else max(air, conditions.floor_c)


def _breakpoints(conditions):
    points = []
    if conditions.ramp is not None:
        t0, start, rate = conditions.ramp
        points += [t0, t0 + abs(conditions.temperature_c - start) / rate]
    if conditions.drift is not None:
        points.append(conditions.drift[0])
    return points


def _segments(conditions, start_s, end_s):
    cuts = sorted({start_s, end_s, *(point for point in _breakpoints(conditions) if start_s < point < end_s)})
    if conditions.floor_c is not None and (conditions.ramp is not None or conditions.drift is not None):
        # The floor makes a kink where the unfloored air temperature crosses it: cut there, so every segment
        # stays linear (relax_temperature and mean_air_temperature integrate segments exactly).
        free = replace(conditions, floor_c=None)
        crossings = []
        for a, b in zip(cuts, cuts[1:]):
            low, high = air_temperature(free, a) - conditions.floor_c, air_temperature(free, b) - conditions.floor_c
            if low * high < 0:
                crossings.append(a + (b - a) * low / (low - high))
        cuts = sorted({*cuts, *(point for point in crossings if start_s < point < end_s)})
    return list(zip(cuts, cuts[1:]))


def relax_temperature(current, conditions, start_s, duration_s, tau_s):
    """Exact first-order relaxation of a well over [start_s, start_s + duration_s] against the air temperature,
    which is piecewise linear in time (constant, ramp, drift): on each linear segment with slope s,
    T(b) = E(b) - s tau + (T(a) - E(a) + s tau) exp(-(b - a) / tau)."""
    if conditions.ramp is None and conditions.drift is None:
        if current != conditions.temperature_c:
            current += (conditions.temperature_c - current) * -expm1(-duration_s / tau_s)
        return current
    for a, b in _segments(conditions, start_s, start_s + duration_s):
        begin, finish = air_temperature(conditions, a), air_temperature(conditions, b)
        if begin == finish:
            if current != begin:
                current += (begin - current) * -expm1(-(b - a) / tau_s)
            continue
        slope = (finish - begin) / (b - a)
        current = finish - slope * tau_s + (current - begin + slope * tau_s) * exp(-(b - a) / tau_s)
    return current


def mean_air_temperature(conditions, start_s, end_s):
    """Time mean of the (piecewise linear) air temperature over [start_s, end_s]."""
    if end_s <= start_s:
        return air_temperature(conditions, start_s)
    total = sum((air_temperature(conditions, a) + air_temperature(conditions, b)) / 2 * (b - a)
                for a, b in _segments(conditions, start_s, end_s))
    return total / (end_s - start_s)


def _is_edge(name):
    match = WELL_NAME.fullmatch(name)
    return bool(match) and (match[1] in "AH" or match[2] in ("1", "12"))


def _completed_steps(time_s, step_s):
    """Largest k with k * step_s <= time_s (the boundaries already reached at time_s)."""
    k = floor(time_s / step_s)
    while (k + 1) * step_s <= time_s:
        k += 1
    while k > 0 and k * step_s > time_s:
        k -= 1
    return max(0, k)


class UnsettledContentChange(RuntimeError):
    """A nonempty well was changed without first settling its old contents."""


@dataclass(frozen=True)
class _SettlementIncrements:
    previous_entered: float | None
    evaporated: float
    band: float
    splash: dict


class _Tracked:
    __slots__ = ("plate", "conditions", "done", "evaporated", "history", "since", "band", "band_limits", "splash",
                 "exposure", "entered", "seen", "pending", "entry_s", "band_merge")

    def __init__(self, plate, conditions, time_s, steps, content_history="legacy"):
        self.plate, self.conditions = plate, conditions
        self.band, self.band_limits = {}, None  # time model 2: seconds at temperature per well
        self.splash = {"droplets_formed_ul": {}}  # time model 2
        # A plate tracked mid-run joins the global grid; its history (and so every step) starts at time_s.
        self.done = {name: _completed_steps(time_s, steps[name]) for name in PROCESS_ORDER}
        self.evaporated = {}
        self.history = []  # [start_s, end_s, Conditions, seal], contiguous, equal neighbours merged
        self.since = float(time_s)
        self.exposure = {}
        self.record_exposure()
        if content_history == "event_settled":
            self.entered = {}
            self.seen = dict(plate.wells)
            self.pending = {}
            self.entry_s = {name: self.since for name, well in plate.wells.items() if well.volume_ul > 0}
            self.band_merge = "keep"

    def record_exposure(self):
        """Record ages of externally changed opt-in components at the current event time."""
        self.exposure = self.exposure_at_event()

    def exposure_at_event(self):
        exposure = {}
        for well, sample in self.plate.wells.items():
            for name, item in sample_types.exposure_components(sample).items():
                key = (well, name)
                old, started = self.exposure.get(key, (None, self.since))
                exposure[key] = (item, started if item == old else self.since)
        return exposure

    def accept_exposure(self):
        """Keep the exposure start when grid evolution updates the component."""
        self.exposure = {
            key: (item, started)
            for key, (_, started) in self.exposure.items()
            if (item := self.plate.wells[key[0]].components.get(key[1])) is not None
        }


def _copy_tracked_state(tracked):
    out = {
        "wells": dict(tracked.plate.wells),
        "conditions": tracked.conditions,
        "done": dict(tracked.done),
        "evaporated": dict(tracked.evaporated),
        "history": [list(piece) for piece in tracked.history],
        "since": tracked.since,
        "band": dict(tracked.band),
        "band_limits": tracked.band_limits,
        "splash": deepcopy(tracked.splash),
        "exposure": dict(tracked.exposure),
    }
    for attr in ("entered", "seen", "pending", "entry_s", "band_merge"):
        if hasattr(tracked, attr):
            val = getattr(tracked, attr)
            out[attr] = dict(val) if isinstance(val, dict) else val
    return out


def _isolate_attr_value(value, memo):
    try:
        return deepcopy(value, memo)
    except Exception:
        try:
            return copy(value)
        except Exception:
            return value


class _Plate:
    __slots__ = ("id", "wells", "well_area_mm2", "seal", "well_capacity_ul")

    def __init__(self, plate, wells):
        self.id, self.wells = plate.id, wells
        self.well_area_mm2, self.seal = plate.well_area_mm2, getattr(plate, "seal", "none")
        self.well_capacity_ul = getattr(plate, "well_capacity_ul", None)


class _WellSubset(MutableMapping):
    """A subset of well names whose assignments update the original wells mapping."""

    def __init__(self, wells, names):
        self._wells = wells
        self._names = dict.fromkeys(names)

    def __getitem__(self, name):
        if name not in self._names:
            raise KeyError(name)
        return self._wells[name]

    def __setitem__(self, name, well):
        if name not in self._names:
            raise KeyError(name)
        self._wells[name] = well

    def __delitem__(self, name):
        if name not in self._names:
            raise KeyError(name)
        del self._wells[name]
        del self._names[name]

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)


class _Scratch:
    """A copy of a tracked plate for read-only views (its wells dict is new; wells are immutable)."""

    def __init__(self, plate, names=None):
        wells = dict(plate.wells) if names is None else {name: plate.wells[name] for name in names if name in plate.wells}
        self.plate = _Plate(plate, wells)
        self.evaporated = {}
        self.band, self.band_limits = {}, None
        self.splash = {"droplets_formed_ul": {}}


def _active(name, conditions):
    if name == "mixing":
        return conditions.shaking_accel_m_s2 > 0
    if name == "temperature":
        return conditions.temperature_c is not None
    if name == "evaporation":
        return conditions.temperature_c is not None and conditions.relative_humidity is not None
    if name == "settling":
        return conditions.shaking_accel_m_s2 == 0
    if name == "reaction":
        return any("reaction" in sample_state.component_type(key).rules for key in sample_state.REGISTRY.names())
    if name == "culture":
        return conditions.culture
    raise KeyError(name)


@dataclass
class InertBeadLoading:
    """Public liquid inputs that can contribute to the fill of any single well."""

    initial_ul: float
    stock_limits_ul: dict[str, float]
    used_stocks: set[str] = field(default_factory=set)

    @property
    def upper_ul(self):
        # Counting the full declared stock once bounds all draws, including prewetting and reused tips.
        used_limits = (self.stock_limits_ul[name] for name in sorted(self.used_stocks))
        return nextafter(sum(used_limits, self.initial_ul), inf)


class IntegratedClock:
    """Global clock of a workcell: advances every tracked plate on the fixed process grids."""

    inert_bead_resuspension = False
    inert_bead_rcf = False
    inert_bead_loading = None
    _AREA_CHECK_MANAGED_ATTRS = frozenset({
        "_plates",
        "_scatter",
        "seal_factors",
        "steps",
        "temperature_tau_s",
        "seed",
        "model",
        "content_history",
        "time_s",
        "inert_bead_resuspension",
        "inert_bead_rcf",
        "inert_bead_loading",
    })

    def __init__(self, *, seed, steps=None, model=1, seal_factors=None, temperature_tau_s=None,
                 content_history=CLOCK_PARAMETERS["clock.content_history_default"]["value"],
                 inert_bead_resuspension=False, inert_bead_rcf=False):
        if model not in MODELS:
            raise ValueError(f"time_model must be one of {', '.join(map(str, MODELS))}")
        if content_history not in CONTENT_HISTORIES:
            raise ValueError("content_history must be 'legacy' or 'event_settled'")
        if type(inert_bead_resuspension) is not bool:
            raise ValueError("inert_bead_resuspension must be a boolean")
        if inert_bead_resuspension:
            if model != 1 or content_history != "event_settled":
                raise ValueError("inert_bead_resuspension requires event_settled time model 1")
            self.inert_bead_resuspension = True
        if type(inert_bead_rcf) is not bool:
            raise ValueError("inert_bead_rcf must be a boolean")
        if inert_bead_rcf:
            if model != 1 or content_history != "event_settled" or inert_bead_resuspension:
                raise ValueError("inert_bead_rcf requires event_settled time model 1 without BioShake resuspension")
            self.inert_bead_rcf = True
        if temperature_tau_s is not None and (model != 2 or type(temperature_tau_s) not in (int, float)
                                              or not (isfinite(temperature_tau_s) and temperature_tau_s > 0)):
            raise ValueError("temperature_tau_s needs time model 2 and a positive number of seconds")
        # Time model 2: thermal time constant of the wells (a plate lot may differ from clock.temperature_tau_s).
        self.temperature_tau_s = TEMPERATURE_TAU_S if temperature_tau_s is None else float(temperature_tau_s)
        self.seed = seed
        self.model = model
        self.content_history = content_history
        self.time_s = 0.0
        self._plates = {}
        self._scatter = {}
        # Time model 2: evaporation factor of each seal state (a task may set its film lot here).
        self.seal_factors = None if model == 1 else dict(
            {"none": 1.0, "leaky": plate_devices._p("evaporation.leaky_factor"),
             "sealed": plate_devices._p("evaporation.sealed_factor")}, **(seal_factors or {}))
        self.steps = dict(STEPS) if steps is None else dict(STEPS, **steps)
        for name, value in self.steps.items():
            if name not in STEPS or type(value) not in (int, float) or not (isfinite(value) and value > 0):
                raise ValueError(f"Invalid clock step {name}: {value!r}")

    # ------------------------------------------------------------------ registration

    def track(self, plate, conditions):
        """Advance ``plate`` from now on; ``conditions()`` returns its Conditions at the moment of each call."""
        if plate.id in self._plates and self._plates[plate.id].plate is not plate:
            raise ValueError(f"Another plate with ID {plate.id} is already tracked")
        self._plates[plate.id] = _Tracked(plate, conditions, self.time_s, self.steps, self.content_history)
        return plate

    def untrack(self, plate):
        self._plates.pop(plate.id, None)

    def tracked(self):
        return tuple(self._plates)

    def settle_wells(self, plate, names=None):
        """Settle first, then read the returned dict of well names to settled wells before editing.

        Finish the operation with ``commit_settlements`` to confirm edits and roll back untouched wells.
        Legacy mode returns the selected wells as they are.
        """
        tracked = self._plates.get(plate.id)
        if tracked is None or tracked.plate is not plate:
            raise ValueError(f"Plate {plate.id} is not tracked")
        if names is None:
            names = (tracked.seen.keys() | plate.wells.keys()
                     if self.content_history == "event_settled" else plate.wells)
        elif isinstance(names, str):
            names = (names,)
        if self.content_history == "legacy":
            return {name: plate.wells[name] for name in names if name in plate.wells}
        # Repeated settlement at this time keeps the original base and increments.
        names = sorted(set(names))
        unsettled = [name for name in names if name not in tracked.pending]
        if unsettled:
            self._check_content_changes(tracked, unsettled)
            self._check_plate_area_requirements(tracked, names=unsettled, settle=True)
            self._confirm_content_changes(tracked, unsettled)
            scratch = _Scratch(plate, unsettled)
            scratch.band_limits = tracked.band_limits
            self._apply_partial_steps(scratch, tracked)
            for name, settled in scratch.plate.wells.items():
                increments = _SettlementIncrements(
                    tracked.entered.get(name), scratch.evaporated.get(name, 0.0), scratch.band.get(name, 0.0),
                    {kind: amounts[name] for kind, amounts in scratch.splash.items() if name in amounts})
                tracked.pending[name] = (plate.wells[name], settled, increments)
                plate.wells[name] = tracked.seen[name] = settled
                tracked.entered[name] = self.time_s
        return {name: plate.wells[name] for name in names if name in plate.wells}

    @contextmanager
    def settled(self, plate, names=None):
        """Yield the wells at this event and commit edits or restore untouched wells on exit."""
        if self.content_history == "legacy":
            selected = plate.wells if names is None else (names,) if isinstance(names, str) else names
            yield {name: plate.wells[name] for name in selected if name in plate.wells}
            return
        wells = self.settle_wells(plate, names)
        try:
            yield wells
        finally:
            self.commit_settlements(plate)

    def commit_settlements(self, plate, exchanges=None):
        """Confirm edits and restore untouched wells to their pre-settlement state.

        ``exchanges`` maps edited, settled wells to (retained_ul, added_ul) for the entry time ledger.
        The caller publishes the edited wells before committing. Invalid declarations roll back pending
        wells to their pre-settlement state, clear pending entries, and raise ValueError.
        """
        if self.content_history == "legacy":
            if exchanges:
                raise ValueError("Exchange declarations require event_settled content history")
            return
        tracked = self._plates.get(plate.id)
        if tracked is None or tracked.plate is not plate:
            raise ValueError(f"Plate {plate.id} is not tracked")
        self._check_content_changes(tracked, sorted(tracked.seen.keys() | plate.wells.keys()))

        # Prepare updates for the entire declaration before committing any pending well.
        entry_times = {}
        if exchanges:
            try:
                for name, volumes in exchanges.items():
                    retained_ul, added_ul = self._validate_exchange(tracked, name, volumes)
                    entry_times[name] = self._exchange_entry_time(tracked, name, retained_ul, added_ul)
            except ValueError:
                self._rollback_pending(tracked)
                raise
        self._confirm_content_changes(tracked, sorted(tracked.pending))
        for name, entry_s in entry_times.items():
            if entry_s is None:
                tracked.entry_s.pop(name, None)
            else:
                tracked.entry_s[name] = entry_s

    @staticmethod
    def _restore_pending_well(tracked, name, base, increments):
        tracked.plate.wells[name] = tracked.seen[name] = base
        if increments.previous_entered is None:
            tracked.entered.pop(name, None)
        else:
            tracked.entered[name] = increments.previous_entered

    def _rollback_pending(self, tracked):
        for name in sorted(tracked.pending):
            base, _, increments = tracked.pending.pop(name)
            self._restore_pending_well(tracked, name, base, increments)

    @staticmethod
    def _validate_exchange(tracked, name, volumes):
        label = f"Plate {tracked.plate.id}, well {name}"
        pending = tracked.pending.get(name)
        current = tracked.plate.wells.get(name)
        if pending is None or current is pending[1]:
            raise ValueError(f"{label}: exchange requires a settled and edited well")

        try:
            retained_ul, added_ul = volumes
            valid = (isfinite(retained_ul) and isfinite(added_ul)
                     and 0 <= retained_ul <= pending[1].volume_ul and added_ul >= 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{label}: invalid retained or added exchange volume") from exc
        if not valid:
            raise ValueError(f"{label}: invalid retained or added exchange volume")

        retained_ul, added_ul = float(retained_ul), float(added_ul)
        published_ul = current.volume_ul if current is not None else 0.0
        if not abs(retained_ul + added_ul - published_ul) <= _EXCHANGE_VOLUME_ABS_TOL_UL:
            raise ValueError(f"{label}: exchange volumes do not match published volume")
        return retained_ul, added_ul

    @staticmethod
    def _exchange_entry_time(tracked, name, retained_ul, added_ul):
        old_entry_s = tracked.entry_s.get(name, tracked.since)
        if added_ul == 0:
            return old_entry_s if retained_ul else None
        if retained_ul == 0:
            return tracked.since
        total_ul = retained_ul + added_ul
        return (retained_ul / total_ul) * old_entry_s + (added_ul / total_ul) * tracked.since

    @staticmethod
    def _empty_well(well):
        return well is None or (well.volume_ul == 0 and getattr(well, "dye_nmol", 0.0) == 0
                                and not getattr(well, "components", ())
                                and not getattr(well, "surface_components", ()))

    def _check_content_changes(self, tracked, names):
        for name in names:
            old = tracked.seen.get(name)
            if (name not in tracked.pending and tracked.plate.wells.get(name) is not old
                    and not self._empty_well(old)):
                # Recover the last observed contents so the caller can settle and retry.
                tracked.plate.wells[name] = old
                raise UnsettledContentChange(
                    f"Plate {tracked.plate.id}, well {name} changed without settlement at {tracked.since:g} s")

    def _confirm_content_changes(self, tracked, names):
        self._check_content_changes(tracked, names)
        wells = tracked.plate.wells
        for name in names:
            current = wells.get(name)
            if name in tracked.pending:
                base, settled, increments = tracked.pending.pop(name)
                if current is settled:
                    self._restore_pending_well(tracked, name, base, increments)
                    continue
                self._merge_settlement(tracked, name, increments)
                old_volume = settled.volume_ul
            elif current is tracked.seen.get(name):
                continue
            else:
                tracked.entered[name] = tracked.since
                old_volume = 0.0
            self._merge_entry_time(tracked, name, old_volume, current.volume_ul if current is not None else 0.0)
            if current is None:
                tracked.seen.pop(name, None)
            else:
                tracked.seen[name] = current

    @staticmethod
    def _merge_settlement(tracked, name, increments):
        if increments.evaporated:
            tracked.evaporated[name] = tracked.evaporated.get(name, 0.0) + increments.evaporated
        if increments.band:
            tracked.band[name] = tracked.band.get(name, 0.0) + increments.band
        for kind, amount in increments.splash.items():
            amounts = tracked.splash[kind]
            amounts[name] = amounts.get(name, 0.0) + amount

    @staticmethod
    def _merge_entry_time(tracked, name, old_volume, new_volume):
        if new_volume <= 0:
            tracked.entry_s.pop(name, None)
        elif old_volume == 0:
            tracked.entry_s[name] = tracked.since
        elif new_volume > old_volume:
            added = new_volume - old_volume
            old_entry = tracked.entry_s.get(name, tracked.since)
            tracked.entry_s[name] = (old_volume * old_entry + added * tracked.since) / new_volume
        if new_volume > old_volume and tracked.band_merge == "volume_weighted" and name in tracked.band:
            tracked.band[name] *= old_volume / new_volume

    # ------------------------------------------------------------------ area guards

    def _copy_for_area_check(self, checked):
        clock = copy(self)
        clock._plates = {checked.plate.id: checked}
        clock._scatter = dict(self._scatter)
        if self.seal_factors is not None:
            clock.seal_factors = dict(self.seal_factors)
        clock.steps = dict(self.steps)
        managed = self._AREA_CHECK_MANAGED_ATTRS
        memo = {id(self): clock}
        for key, value in self.__dict__.items():
            if key in managed:
                continue
            clock.__dict__[key] = _isolate_attr_value(value, memo)
        for cls in type(self).__mro__:
            for name, slot in cls.__dict__.items():
                if name in managed or not isinstance(slot, MemberDescriptorType):
                    continue
                # The descriptor resolves private names and slots shadowed by subclasses.
                try:
                    value = slot.__get__(self, cls)
                except AttributeError:
                    continue
                slot.__set__(clock, _isolate_attr_value(value, memo))
        return clock

    def _check_plate_area_requirements(
        self, tracked, *, incoming=_NO_CONDITIONS, target_s=None, names=None, settle=False
    ):
        """Run pending built-in work on a private copy before committing any tracked plate."""
        # Explicit None denotes an unknown area on a geometry-aware carrier.
        if getattr(tracked.plate, "well_area_mm2", ...) is not None:
            return
        state = _copy_tracked_state(tracked)
        plate = copy(tracked.plate)
        object.__setattr__(plate, "wells", state.pop("wells"))
        checked = copy(tracked)
        checked.plate = plate
        for attr, value in state.items():
            setattr(checked, attr, value)

        clock = self._copy_for_area_check(checked)
        clock._run_area_check(checked, incoming=incoming, target_s=target_s, names=names, settle=settle)

    def _run_area_check(self, tracked, *, incoming, target_s, names, settle, **step_options):
        if target_s is not None:
            self._record_with_conditions(tracked, target_s, incoming)
            self._advance_plate(tracked, target_s, **step_options)
            tracked.accept_exposure()
            if self.content_history == "event_settled":
                tracked.seen = dict(tracked.plate.wells)
            self.time_s = target_s

        if settle:
            self._confirm_content_changes(tracked, names)
        else:
            tracked = self._view_tracked(tracked, tracked.plate)
        scratch = _Scratch(tracked.plate, names)
        if settle:
            scratch.band_limits = tracked.band_limits
        self._apply_partial_steps(scratch, tracked, **step_options)

    def _preflight_unknown_areas(self, time_s):
        """Evaluate conditions and check area requirements for all unknown-area plates before any mutation."""
        prechecked = {}
        for plate_id in sorted(self._plates):
            tracked = self._plates[plate_id]
            if getattr(tracked.plate, "well_area_mm2", ...) is None:
                conditions = tracked.conditions()
                self._check_plate_area_requirements(tracked, incoming=conditions, target_s=time_s)
                prechecked[plate_id] = conditions
        return prechecked

    def _record_with_conditions(self, tracked, time_s, conditions=_NO_CONDITIONS):
        """Dispatch ``self._record(tracked, time_s)`` while supplying pre-evaluated conditions if present."""
        if conditions is _NO_CONDITIONS:
            return self._record(tracked, time_s)
        source = tracked.conditions
        override = lambda _cond=conditions: _cond
        tracked.conditions = override
        try:
            return self._record(tracked, time_s)
        finally:
            if tracked.conditions is override:
                tracked.conditions = source

    # ------------------------------------------------------------------ time

    def advance_to(self, time_s):
        """Close the conditions piece up to time_s and apply every grid step that ends in (now, time_s]."""
        if type(time_s) not in (int, float) or not isfinite(time_s) or time_s < self.time_s:
            raise ValueError("The integrated clock must advance monotonically")
        if time_s == self.time_s:
            return
        time_s = float(time_s)
        if self.content_history == "event_settled":
            # Detect missed settlements before advancing any plate in this call.
            for plate_id in sorted(self._plates):
                tracked = self._plates[plate_id]
                self._check_content_changes(tracked, sorted(tracked.seen.keys() | tracked.plate.wells.keys()))
        prechecked_conditions = self._preflight_unknown_areas(time_s)
        for plate_id in sorted(self._plates):
            tracked = self._plates[plate_id]
            self._record_with_conditions(tracked, time_s, prechecked_conditions.get(plate_id, _NO_CONDITIONS))
            self._advance_plate(tracked, time_s)
            tracked.accept_exposure()
            if self.content_history == "event_settled":
                tracked.seen = dict(tracked.plate.wells)
                reached = min(tracked.done[name] * self.steps[name] for name in PROCESS_ORDER)
                tracked.entered = {name: start for name, start in tracked.entered.items() if start > reached}
                tracked.entry_s = {name: start for name, start in tracked.entry_s.items()
                                   if name in tracked.seen and tracked.seen[name].volume_ul > 0}
        self.time_s = time_s

    def _record(self, tracked, time_s, *, conditions=None):
        if conditions is None:
            conditions = tracked.conditions()
        if not isinstance(conditions, Conditions):
            raise TypeError("A tracked plate's conditions() must return sample_clock.Conditions")
        if self.content_history == "event_settled":
            self._confirm_content_changes(tracked, sorted(tracked.seen.keys() | tracked.plate.wells.keys()))
            self._prepare_scatter(tracked.plate, conditions)
        tracked.record_exposure()
        key = (conditions, getattr(tracked.plate, "seal", "none"))
        history = tracked.history
        if history and history[-1][1] == tracked.since and (history[-1][2], history[-1][3]) == key:
            history[-1][1] = time_s
        else:
            history.append([tracked.since, time_s, *key])
        tracked.since = time_s

    def _prepare_scatter(self, plate, conditions):
        """Cache the fixed per-well scatter when recording history so settlement draws nothing."""
        evaporation = _active("evaporation", conditions)
        droplets = self.model == 2 and getattr(plate, "seal", "none") != "none" and _active("mixing", conditions)
        if evaporation or droplets:
            for name, well in sorted(plate.wells.items()):
                if well.volume_ul <= getattr(well, "droplet_ul", 0.0):
                    continue
                if evaporation:
                    self._evaporation_scatter(plate.id, name)
                if droplets:
                    self._hash_scatter("droplet", plate.id, name, 0.8, 1.2)

    def _pieces(self, tracked, low, high):
        """[(duration, Conditions, seal)] of the recorded history inside [low, high]."""
        out = []
        for start, end, conditions, seal in tracked.history:
            if end <= low:
                continue
            if start >= high:
                break
            duration = min(end, high) - max(start, low)
            if duration > 0:
                out.append((duration, conditions, seal))
        return out

    def _timed_pieces(self, tracked, low, high):
        """[(start_s, duration, Conditions, seal)] of the recorded history inside [low, high] (time model 2)."""
        out = []
        for start, end, conditions, seal in tracked.history:
            if end <= low:
                continue
            if start >= high:
                break
            begin = max(start, low)
            duration = min(end, high) - begin
            if duration > 0:
                out.append((begin, duration, conditions, seal))
        return out

    def _apply(self, name, target, tracked, low, high):
        """Run one step of process ``name`` on ``target`` over [low, high] of ``tracked``'s history."""
        if self.content_history == "event_settled" and tracked.entered:
            wells = target.plate.wells
            cutoffs = {well: start for well, start in tracked.entered.items() if low < start and well in wells}
            if cutoffs:
                groups = {low: [well for well in wells if well not in cutoffs]}
                for well, start in cutoffs.items():
                    if start < high:
                        groups.setdefault(start, []).append(well)
                subset_target = copy(target)
                for start, names in sorted(groups.items()):
                    if names:
                        subset_target.plate = _Plate(target.plate, _WellSubset(wells, names))
                        self._apply_step(name, subset_target, tracked, start, high, skip_empty=True)
                return
        return self._apply_step(name, target, tracked, low, high)

    def _apply_step(self, name, target, tracked, low, high, *, skip_empty=False):
        if self.model == 2:
            pieces = [piece for piece in self._timed_pieces(tracked, low, high) if _active(name, piece[2])]
            if skip_empty and not pieces:
                return
            step2 = getattr(self, f"_step2_{name}", None)
            if step2 is not None:
                return step2(target, pieces)
            return getattr(self, f"_step_{name}")(target, [piece[1:] for piece in pieces])
        pieces = [piece for piece in self._pieces(tracked, low, high) if self._process_active(name, piece[1])]
        if skip_empty and not pieces:
            return
        return getattr(self, f"_step_{name}")(target, pieces)

    def _process_active(self, name, conditions):
        return (self.inert_bead_resuspension and name == "settling") or _active(name, conditions)

    def _next_active(self, tracked, name, k, time_s):
        """First step index >= k with active time for process ``name`` in the history, else None.

        Steps without active time are no-ops, so skipping them never changes the result."""
        step = self.steps[name]
        low = (k - 1) * step
        for start, end, conditions, _ in tracked.history:
            exposure = name == "reaction" and tracked.exposure
            if end <= low or not (exposure or self._process_active(name, conditions)):
                continue
            first = max(start, low)
            return max(k, floor(first / step) + 1 if first > 0 else 1)
        return None

    def _advance_plate(self, tracked, time_s):
        order = {name: index for index, name in enumerate(PROCESS_ORDER)}
        pending = {}
        for name in PROCESS_ORDER:
            k = self._next_active(tracked, name, tracked.done[name] + 1, time_s)
            if k is None:
                tracked.done[name] = max(tracked.done[name], _completed_steps(time_s, self.steps[name]))
            else:
                pending[name] = k
        while pending:
            name = min(pending, key=lambda key: (pending[key] * self.steps[key], order[key]))
            k, step = pending[name], self.steps[name]
            if k * step > time_s:
                tracked.done[name] = max(tracked.done[name], k - 1)
                del pending[name]
                continue
            self._apply(name, tracked, tracked, (k - 1) * step, k * step)
            if tracked.exposure and name in ("reaction", "culture"):
                self._step_sample_types(name, tracked, tracked.plate.wells, tracked.exposure,
                                        (k - 1) * step, k * step)
            tracked.done[name] = k
            following = self._next_active(tracked, name, k + 1, time_s)
            if following is None:
                tracked.done[name] = max(k, _completed_steps(time_s, step))
                del pending[name]
            else:
                pending[name] = following
        # Forget history that no pending step can reach.
        keep_from = min((tracked.done[name]) * self.steps[name] for name in PROCESS_ORDER)
        while tracked.history and tracked.history[0][1] <= keep_from:
            tracked.history.pop(0)

    # ------------------------------------------------------------------ processes (one grid step each)
    # Each receives the active pieces [(duration, Conditions, seal)] of one step, in time order.

    @staticmethod
    def _wells(tracked):
        return tracked.plate.wells

    def _step_mixing(self, tracked, pieces):
        exponent = sum(duration / plate_devices.mixing_time_constant_s(conditions.shaking_accel_m_s2)
                       for duration, conditions, _ in pieces)
        decay = exp(-exponent)
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            wells[name] = plate_devices.mix_spatial_contrasts(well, decay)

    def _step_temperature(self, tracked, pieces):
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            current = getattr(well, "temperature_c", None)
            if current is None or well.volume_ul <= 0:
                continue
            for duration, conditions, _ in pieces:
                if current != conditions.temperature_c:
                    current += (conditions.temperature_c - current) * -expm1(-duration / TEMPERATURE_TAU_S)
            if current != well.temperature_c:
                wells[name] = replace(well, temperature_c=current)

    def _evaporation_scatter(self, plate_id, well):
        key = (plate_id, well)
        if key not in self._scatter:
            text = f"{self.seed}:clock:evaporation:{plate_id}:{well}"
            rng = Random(int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big"))
            self._scatter[key] = max(0.0, rng.gauss(1.0, plate_devices._p("evaporation.noise_cv")))
        return self._scatter[key]

    @staticmethod
    def _evaporation_depth_mm(pieces, *, lidded=False):
        none_factor = plate_devices._p("evaporation.lidded_factor") if lidded else 1.0
        seal_factor = {"none": none_factor, "leaky": plate_devices._p("evaporation.leaky_factor"),
                       "sealed": plate_devices._p("evaporation.sealed_factor")}
        return sum(plate_devices.evaporation_flux_mm_s(conditions.temperature_c, conditions.relative_humidity)
                   * duration * seal_factor[seal] for duration, conditions, seal in pieces)

    def _step_evaporation(self, tracked, pieces):
        plate = tracked.plate
        depth_mm = self._evaporation_depth_mm(pieces, lidded=bool(getattr(plate, "lidded", False)))
        if depth_mm <= 0:
            return
        wells = plate.wells
        edge = plate_devices._p("evaporation.edge_factor")
        for name in sorted(wells):
            well = wells[name]
            column = well.volume_ul - getattr(well, "droplet_ul", 0.0)
            if column <= 0:
                continue
            area = labware.require_well_area_mm2(plate, operation="evaporation")
            loss = depth_mm * area * (edge if _is_edge(name) else 1.0) * self._evaporation_scatter(plate.id, name)
            loss = min(loss, column)
            if loss > 0:
                wells[name] = replace(well, volume_ul=well.volume_ul - loss)
                tracked.evaporated[name] = tracked.evaporated.get(name, 0.0) + loss

    def _step_settling(self, tracked, pieces):
        if self.inert_bead_rcf:
            self._step_inert_bead_rcf(tracked, pieces)
            return
        if self.inert_bead_resuspension:
            self._step_inert_bead_suspension(tracked, pieces)
            return
        resting_s = sum(duration for duration, _, _ in pieces)
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            if getattr(well, "components", sample_state.EMPTY):
                settled = sample_state.settle(well, resting_s)
                if settled is not well:
                    wells[name] = settled

    @staticmethod
    def _rcf_dose(pieces):
        return sum(duration * getattr(conditions, "rcf_g", 1.0) for duration, conditions, _ in pieces)

    def _step_inert_bead_rcf(self, tracked, pieces):
        """Use rotor conditions only for the elapsed segments where the rotor is active."""
        dose = self._rcf_dose(pieces)
        if not dose:
            return
        bead = sample_state.CALIBRATION_BEADS
        diameter_m = CLOCK_PARAMETERS["clock.inert_bead_rcf.diameter_um"]["value"] * 1e-6
        bead_density = CLOCK_PARAMETERS["clock.inert_bead_rcf.bead_density_kg_m3"]["value"]
        water_density = CLOCK_PARAMETERS["clock.inert_bead_rcf.water_density_kg_m3"]["value"]
        viscosity = CLOCK_PARAMETERS["clock.inert_bead_rcf.water_viscosity_pa_s"]["value"]
        gravity = plate_devices.INLINE_PARAMETERS["centrifuge.standard_gravity_m_s2"]["value"]
        travel_mm = (bead_density - water_density) * diameter_m**2 * gravity * dose * 1000 / (18 * viscosity)
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            particles = well.components.get(bead)
            column_ul = well.volume_ul - well.droplet_ul
            if particles is None or not particles.suspended or column_ul <= 0:
                continue
            area = labware.require_well_area_mm2(tracked.plate, operation="RCF settling liquid height")
            height_mm = column_ul / area
            if particles.profile:
                remaining = sample_state.settle_profile(particles, travel_mm, height_mm)
            else:
                remaining = replace(particles, suspended=particles.suspended * exp(-travel_mm / height_mm))
            wells[name] = replace(well, components=sample_state.components(dict(well.components) | {bead: remaining}))

    def _step_inert_bead_suspension(self, tracked, pieces):
        """Compose settling and resuspension in chronological order on the settling grid."""
        bead = sample_state.CALIBRATION_BEADS
        dose_scale = (CLOCK_PARAMETERS["clock.inert_beads.reference_accel_m_s2"]["value"]
                      * CLOCK_PARAMETERS["clock.inert_beads.resuspension_tau_s"]["value"])
        resting_s = sum(duration for duration, conditions, _ in pieces if _active("settling", conditions))
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            other_components = well.components.keys() - {bead}
            if other_components:
                well = sample_state.settle(well, resting_s, other_components)
            if bead in well.components and well.volume_ul > well.droplet_ul:
                for duration, conditions, _ in pieces:
                    acceleration = conditions.shaking_accel_m_s2
                    if acceleration > 0:
                        efficiency = -expm1(-duration * (acceleration / dose_scale))
                        well = sample_state.resuspend(well, efficiency, (bead,))
                    else:
                        well = sample_state.settle(well, duration, (bead,))
            wells[name] = well

    def _step_reaction(self, tracked, pieces):
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            for component in sorted(getattr(well, "components", sample_state.EMPTY)):
                if "reaction" not in sample_state.component_type(component).rules:
                    continue
                rule = sample_state.time_rule(component, "reaction")
                for duration, conditions, _ in pieces:
                    temperature = getattr(well, "temperature_c", None)
                    well = rule.apply(well, elapsed_s=duration,
                                      temperature_c=conditions.temperature_c if temperature is None else temperature)
            wells[name] = well

    def _step_sample_types(self, process, tracked, wells, exposure, low, high):
        for (well_name, component), (_, started) in sorted(exposure.items()):
            well = wells[well_name]
            if component not in well.components or well.volume_ul <= 0:
                continue
            if self.content_history == "event_settled":
                started = tracked.entered.get(well_name, low)
            pieces = self._pieces(tracked, max(low, started), high)
            if process == "culture":
                if component == sample_types.CELLS:
                    culture_s = sum(duration for duration, conditions, _ in pieces if conditions.culture)
                    if culture_s:
                        wells[well_name] = sample_types.CULTURE.apply(well, elapsed_s=culture_s)
                continue
            rule = sample_state.time_rule(component, "exposure")
            for duration, conditions, _ in pieces:
                temperature = well.temperature_c if well.temperature_c is not None else conditions.temperature_c
                well = rule.apply(well, elapsed_s=duration, temperature_c=temperature,
                                  culture=conditions.culture, shaking_accel_m_s2=conditions.shaking_accel_m_s2,
                                  foam_fraction=sample_types.foam_fraction(well))
            wells[well_name] = well

    def _step_culture(self, tracked, pieces):
        culture_s = sum(duration for duration, _, _ in pieces)
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            if sample_state.CELLS in getattr(well, "components", sample_state.EMPTY):
                wells[name] = sample_state.CULTURE_STEP.apply(well, elapsed_s=culture_s)

    # ------------------------------------------------------------------ time model 2 processes
    # Each receives the active pieces [(start_s, duration, Conditions, seal)] of one step, in time order.

    def _step2_temperature(self, tracked, pieces):
        wells = self._wells(tracked)
        limits = tracked.band_limits
        active_s = 0.0 if limits is None else sum(duration for _, duration, conditions, _ in pieces
                                                    if conditions.shaking_accel_m_s2 >= limits[2])
        for name in sorted(wells):
            well = wells[name]
            current = getattr(well, "temperature_c", None)
            if current is None or well.volume_ul <= 0:
                continue
            for start, duration, conditions, _ in pieces:
                current = relax_temperature(current, conditions, start, duration, self.temperature_tau_s)
            if current != well.temperature_c:
                wells[name] = replace(well, temperature_c=current)
            if limits is not None and active_s > 0 and limits[0] <= current <= limits[1]:
                tracked.band[name] = tracked.band.get(name, 0.0) + active_s

    def _evaporation_surface_depth_mm(self, pieces, surface_c, *, lidded=False):
        depth_mm = 0.0
        lidded_none_factor = plate_devices._p("evaporation.lidded_factor") if lidded else None
        for start, duration, conditions, seal in pieces:
            air_c = air_temperature(conditions, start + duration / 2)
            vapour = (conditions.vapour_hpa if conditions.vapour_hpa is not None
                      else conditions.relative_humidity * plate_devices.saturation_vapor_pressure_hpa(air_c))
            factor = lidded_none_factor if (lidded_none_factor is not None and seal == "none") else self.seal_factors[seal]
            depth_mm += (plate_devices.evaporation_flux_from_deficit_mm_s(
                plate_devices.saturation_vapor_pressure_hpa(air_c if surface_c is None else surface_c) - vapour)
                * duration * factor)
        return depth_mm

    def _step2_evaporation(self, tracked, pieces):
        plate = tracked.plate
        lidded = bool(getattr(plate, "lidded", False))
        wells = plate.wells
        edge = plate_devices._p("evaporation.edge_factor")
        for name in sorted(wells):
            well = wells[name]
            column = well.volume_ul - getattr(well, "droplet_ul", 0.0)
            if column <= 0:
                continue
            depth_mm = self._evaporation_surface_depth_mm(pieces, getattr(well, "temperature_c", None), lidded=lidded)
            if depth_mm <= 0:
                continue
            area = labware.require_well_area_mm2(plate, operation="evaporation")
            loss = depth_mm * area * (edge if _is_edge(name) else 1.0) * self._evaporation_scatter(plate.id, name)
            loss = min(loss, column)
            if loss > 0:
                wells[name] = replace(well, volume_ul=well.volume_ul - loss)
                tracked.evaporated[name] = tracked.evaporated.get(name, 0.0) + loss

    def _hash_scatter(self, kind, plate_id, key, low, high):
        cache = (kind, plate_id, key)
        if cache not in self._scatter:
            text = f"{self.seed}:clock:{kind}:{plate_id}:{key}"
            rng = Random(int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big"))
            self._scatter[cache] = rng.uniform(low, high)
        return self._scatter[cache]

    def _step2_mixing(self, tracked, pieces):
        exponent = sum(duration / plate_devices.mixing_time_constant_s(conditions.shaking_accel_m_s2)
                       for _, duration, conditions, _ in pieces)
        decay = exp(-exponent)
        floor_value = M4_PARAMETERS["clock.m4.inhomogeneity_floor"]["value"]
        wells = self._wells(tracked)
        for name in sorted(wells):
            well = wells[name]
            wells[name] = plate_devices.mix_spatial_contrasts(well, decay, floor_value)
        plate = tracked.plate
        plate_devices.shake_step(
            plate, [(duration, conditions.shaking_accel_m_s2, seal) for _, duration, conditions, seal in pieces],
            scatter=lambda kind, key, low, high: self._hash_scatter(kind, plate.id, key, low, high),
            ledger=tracked.splash)

    def watch_temperature(self, plate, low_c, high_c, min_accel_m_s2=0.0, merge="keep"):
        """Time model 2: count, per well of ``plate``, the seconds of each temperature step that ends with the well
        inside [low_c, high_c], counting only pieces shaken at min_accel_m_s2 or more (time at temperature while
        shaken; resolution clock.step.temperature_s). In event-settled mode, ``volume_weighted`` weights
        the previous time by the fraction of old liquid after a top-up. ``keep`` retains it in full."""
        if self.model != 2:
            raise ValueError("watch_temperature needs time model 2")
        if merge not in ("keep", "volume_weighted"):
            raise ValueError("merge must be 'keep' or 'volume_weighted'")
        tracked = self._plates[plate.id]
        tracked.band_limits = (float(low_c), float(high_c), float(min_accel_m_s2))
        if self.content_history == "event_settled":
            tracked.band_merge = merge

    def band_seconds(self, plate):
        """well -> seconds at temperature so far (watch_temperature; committed steps only)."""
        tracked = self._plates.get(plate.id)
        return dict(sorted(tracked.band.items())) if tracked else {}

    def splash_ledger(self, plate):
        tracked = self._plates.get(plate.id)
        return deepcopy(tracked.splash) if tracked else {}

    # ------------------------------------------------------------------ queries

    def view(self, plate):
        """Wells of ``plate`` as they are at the clock time, including the steps still in progress.

        The committed state (``plate.wells``) holds every completed step; this read-only view also integrates
        the pieces of the current, unfinished step of each process (in the table order) on a copy, so the
        state can be read at any time without changing what later steps compute. Unsettled edits in
        event_settled mode are rejected and the affected well is restored."""
        tracked = self._plates[plate.id]
        if self.content_history == "event_settled":
            self._check_content_changes(tracked, sorted(tracked.seen.keys() | plate.wells.keys()))
        self._check_plate_area_requirements(tracked)
        scratch = _Scratch(plate)
        self._apply_partial_steps(scratch, self._view_tracked(tracked, plate))
        return dict(scratch.plate.wells)

    def _view_tracked(self, tracked, plate):
        if self.content_history == "event_settled":
            # An immediate read after filling an empty well precedes confirmation in _record.
            filled = {name: tracked.since for name, well in plate.wells.items()
                      if name not in tracked.pending and well is not tracked.seen.get(name)
                      and self._empty_well(tracked.seen.get(name))}
            if filled:
                tracked = copy(tracked)
                tracked.entered = tracked.entered | filled
        return tracked

    def _apply_partial_steps(self, scratch, tracked):
        exposure = tracked.exposure_at_event()
        if self.content_history == "event_settled":
            exposure = {key: value for key, value in exposure.items() if key[0] in scratch.plate.wells}
        for name in PROCESS_ORDER:
            low = tracked.done[name] * self.steps[name]
            if any(self._process_active(name, piece[1]) for piece in self._pieces(tracked, low, self.time_s)):
                self._apply(name, scratch, tracked, low, self.time_s)
            if exposure and name in ("reaction", "culture"):
                self._step_sample_types(name, tracked, scratch.plate.wells, exposure, low, self.time_s)

    # ------------------------------------------------------------------ ledgers

    def evaporation_mark(self, plate):
        tracked = self._plates.get(plate.id)
        return dict(tracked.evaporated) if tracked else {}

    def evaporated_since(self, plate, mark):
        """well -> volume the clock evaporated from ``plate`` since ``mark`` (evaporation_mark)."""
        tracked = self._plates.get(plate.id)
        if tracked is None:
            return {}
        out = {}
        for name in sorted(tracked.evaporated):
            delta = tracked.evaporated[name] - mark.get(name, 0.0)
            if delta > 0:
                out[name] = delta
        return out

    def ledger(self):
        """Evaluator view: time, completed steps and evaporated volume per tracked plate."""
        if self.model == 1:
            result = {"time_s": self.time_s, "plates": {
                plate_id: {"steps": dict(tracked.done), "evaporated_ul": dict(sorted(tracked.evaporated.items()))}
                for plate_id, tracked in sorted(self._plates.items())}}
        else:
            result = {"time_s": self.time_s, "model": 2, "plates": {
                plate_id: {"steps": dict(tracked.done), "evaporated_ul": dict(sorted(tracked.evaporated.items())),
                           "at_temperature_s": dict(sorted(tracked.band.items())),
                           "splash": {key: dict(sorted(value.items())) for key, value in tracked.splash.items()}}
                for plate_id, tracked in sorted(self._plates.items())}}
        if self.content_history == "event_settled":
            for plate_id, ledger in result["plates"].items():
                ledger["entry_s"] = dict(sorted(self._plates[plate_id].entry_s.items()))
        return result


def ambient_conditions(environment):
    """Conditions of a workflow ``[environment]`` table (None: no bench evaporation or equilibration)."""
    if not environment:
        return Conditions()
    return Conditions(temperature_c=environment["temperature_c"], relative_humidity=environment["relative_humidity"])


__all__ = ["CLOCK_PARAMETERS", "CONTENT_HISTORIES", "Conditions", "IntegratedClock", "M4_PARAMETERS", "MODELS", "MODES", "PROCESS_ORDER",
           "STEPS", "TEMPERATURE_TAU_S", "UnsettledContentChange", "air_temperature", "ambient_conditions",
           "mean_air_temperature", "relax_temperature"]
