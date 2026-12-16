"""Standalone TMB development with a room temperature chemistry calibration.

Column events settle the old contents at the event time. The opt-in physical
profile keeps the calibrated reaction rate fixed while evolving the surroundings.
The public blank trajectory diagnoses elevated background. Masking blank OD has
no effect on pass rate in the balanced ablation, but delays and fails dev seed 559.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from math import expm1, isfinite, log1p, sqrt
from sys import float_info

from labdojo.simulator import liquid_model, multichannel, sample_state
from labdojo.simulator.absorbance_reader import WELL_ID, Well
from labdojo.simulator.sample_clock import Conditions, IntegratedClock
from labdojo.simulator.theta import SEED_SPLITS


TMB = "tmb_substrate_pool"
PEROXIDE = "tmb_peroxide_pool"
HRP = "tmb_hrp_conjugate"
ACID = "tmb_stop_acid"
ROWS = "ABCDEFGH"
WAVELENGTHS = (450, 600)
_SOURCES = "tmb_parameter_sources.md，出处"
_EXTINCTION_UNIT = "L/(mol cm)"
_DEVELOPMENT_MINUTES = (15, 30)
_BLUE_PEAK_650 = 4.0e4
_HALF_GAIN_NOTE = "模型为 2.543，图 2 约 3.2。结合常数和消光系数跨 pH 与缓冲条件沿用。"
_PH4_GAIN_NOTE = "模型按表 1 酸后 OD 推得 1.547、1.941，表 1 为 1.33、1.78。固定结合常数跨 pH 与缓冲条件沿用。"
_BLANK_CLUE_NOTE = "慢批的高本底范围较低。操作者可结合公开空白轨迹和抽样分布推断批次类别。"

TMB_PARAMETERS = {
    "tmb.development_time": {
        "range": _DEVELOPMENT_MINUTES, "unit": "min", "evidence": "spec",
        "source": f"{_SOURCES} 1，Stage 4 步骤 11，TMB 段与终点读数段",
        "affects": "固定时长策略及名义速率的时间尺度",
    },
    "tmb.substrate_volume": {
        "range": (50, 100), "unit": "uL/well", "evidence": "spec",
        "source": f"{_SOURCES} 1，Stage 4 步骤 11，通用加底物段",
        "affects": "每孔标称底物加液量",
    },
    "tmb.working_tmb_concentration": {
        "value": 0.8, "unit": "mmol/L", "evidence": "spec",
        "source": f"{_SOURCES} 4，Abstract 优化配方段",
        "affects": "工作液的 TMB 总池",
    },
    "tmb.working_h2o2_concentration": {
        "value": 1.3, "unit": "mmol/L", "evidence": "spec",
        "source": f"{_SOURCES} 4，Abstract 优化配方段",
        "affects": "工作液的过氧化氢总池",
    },
    "tmb.substrate_limited_plateau": {
        "value": 1.0, "unit": "mol H2O2/mol TMB", "evidence": "measured",
        "source": f"{_SOURCES} 2，页 3670 图 2 与 Results。出处 3，页 793 图 3 及 diimine 系数实验",
        "affects": "两个底物池共同限定 diimine 当量的平台",
    },
    "tmb.hrp_mass_normalized_development_rate": {
        "value": -log1p(-0.15) / (_DEVELOPMENT_MINUTES[0] * 60), "unit": "1/(ng s)", "evidence": "assumption",
        "source": (f"{_SOURCES} 1，Stage 4 步骤 11。出处 2，页 3672 图 8。出处 3，页 795 图 5。"
                   "六个出处未给出可移植速率，取 15 至 30 min 方案的下界作时间尺度，"
                   "用 1 ng 参考孔在 15 min 转化 15% 反解一阶系数，让名义终点处于读板量程内。"),
        "affects": "每 ng HRP 驱动的名义一阶显色速率",
    },
    "tmb.room_temperature": {
        "value": 22.0, "unit": "degC", "evidence": "assumption",
        "source": (f"{_SOURCES} 1，Stage 4 平衡及步骤 11。六个出处未给出可移植的温度依赖或方案室温数值，"
                   "取 22 °C 作为独立室温场景，反应系数固定。"),
        "affects": "独立场景的室温条件",
    },
    "tmb.charge_transfer_association": {
        "value": 2.8e5, "unit": "L/mol", "evidence": "measured",
        "source": f"{_SOURCES} 2，页 3673 图 9 与页 3674 Appendix 式 3，pH 5.0",
        "affects": "终止前游离 TMB 与 diimine 结合为蓝色复合物的平衡",
    },
    "tmb.blue_epsilon_peak": {
        "value": _BLUE_PEAK_650, "unit": _EXTINCTION_UNIT, "evidence": "measured",
        "source": f"{_SOURCES} 3，页 794 式 2 与页 795 图 5，650 nm",
        "affects": "600 nm 假设系数的峰值参照",
    },
    "tmb.blue_epsilon_450": {
        "value": 500.0, "unit": _EXTINCTION_UNIT, "evidence": "assumption",
        "source": (f"{_SOURCES} 2，页 3673 光谱定量。出处 3，页 794 式 2。六个出处未给出独立系数，"
                   "取峰值约 1% 的小尾部贡献，使游离 diimine 主导 450 nm。"),
        "affects": "终止前蓝色复合物在 450 nm 的贡献",
    },
    "tmb.blue_epsilon_600": {
        "value": 0.8 * _BLUE_PEAK_650, "unit": _EXTINCTION_UNIT, "evidence": "assumption",
        "source": (f"{_SOURCES} 3，页 793 图 2 与页 794 式 2。出处 6，运行过程排查的底物孵育过久条目。"
                   "六个出处未给出 600 nm 系数，取 650 nm 峰值的 80% 表示邻近波长仍有明显蓝色信号。"),
        "affects": "终止前蓝色复合物在 600 nm 的贡献",
    },
    "tmb.yellow_epsilon_450_pre_stop": {
        "value": 5.9e4, "unit": _EXTINCTION_UNIT, "evidence": "measured",
        "source": f"{_SOURCES} 2，页 3673 光谱定量与图 9，pH 5.0",
        "affects": "默认终止前游离 diimine 在 450 nm 的贡献",
    },
    "tmb.yellow_epsilon_450_pre_stop_ph4": {
        "value": 7.2e4, "unit": _EXTINCTION_UNIT, "evidence": "measured",
        "source": f"{_SOURCES} 3，页 794 式 2 与页 795 图 5，pH 4.0",
        "affects": "独立 pH 4.0 增益验证使用的终止前系数",
    },
    "tmb.yellow_epsilon_450_post_stop": {
        "value": 7.9e4, "unit": _EXTINCTION_UNIT, "evidence": "measured",
        "source": f"{_SOURCES} 3，页 795 表 1 和表 2 后的 diimine 系数段",
        "affects": "终止后解离所得全部 diimine 在 450 nm 的贡献",
    },
    "tmb.yellow_epsilon_600": {
        "value": 0.0, "unit": _EXTINCTION_UNIT, "evidence": "assumption",
        "source": (f"{_SOURCES} 3，页 793 图 3 与页 795 酸后系数段。出处 5，Data acquisition。"
                   "六个出处未给出 600 nm 系数，取零使该通道主要追踪蓝色复合物。"),
        "affects": "酸化前后 diimine 在 600 nm 的贡献",
    },
    "tmb.stop_acid_concentration": {
        "value": 2.0, "unit": "mol/L", "evidence": "spec",
        "source": f"{_SOURCES} 1，Stage 4 步骤 11，TMB 段",
        "affects": "终止液中的硫酸总量",
    },
    "tmb.stop_to_substrate_volume_ratio": {
        "value": 1.0, "unit": "v/v", "evidence": "spec",
        "source": f"{_SOURCES} 1，Stage 4 步骤 11，通用加底物段与 TMB 段",
        "affects": "终止液的标称加液量相对底物工作液的比例",
    },
    "tmb.effective_stop_dose_fraction": {
        "value": 0.80, "unit": "ratio", "evidence": "assumption",
        "source": (f"{_SOURCES} 1，Stage 4 步骤 11。出处 3，页 792 Methods、页 793 图 2 和图 3。"
                   "六个出处给出等体积 1 至 2 mol/L 硫酸的方案和约 pH 1 的终点，未给出部分剂量的终止程度。"
                   "用标称剂量的 80% 区分正常移液误差和实质欠量，暂用二态终止。"),
        "affects": "累计实际硫酸剂量足以终止的阈值",
    },
    "tmb.stop_diimine_epsilon_gain_450": {
        "value": 1.4, "unit": "ratio", "evidence": "measured",
        "source": f"{_SOURCES} 3，页 793 图 3 及正文，页 794 Reaction mechanism",
        "affects": "独立验证中完全转化后的稀释校正参照",
    },
    "tmb.stop_absorbance_gain_450": {
        "value": 3.2, "unit": "ratio", "evidence": "measured",
        "source": f"{_SOURCES} 3，页 793 图 2 及正文，页 794 Reaction mechanism。{_HALF_GAIN_NOTE}",
        "note": _HALF_GAIN_NOTE,
        "affects": "独立验证中约半转化时的稀释校正参照",
    },
    "tmb.stop_absorbance_gain_450_ph4": {
        "value": (1.33, 1.78), "unit": "ratio", "evidence": "measured",
        "source": f"{_SOURCES} 3，页 795 表 1 和表 2 及讨论。{_PH4_GAIN_NOTE}",
        "note": _PH4_GAIN_NOTE,
        "affects": "独立验证中 pH 4.0 两个样品的稀释校正参照",
    },
    "tmb.ph4_gain_reference_path": {
        "value": 1.0, "unit": "cm", "evidence": "spec",
        "source": f"{_SOURCES} 3，页 792 Materials and Methods 默认 0.01 m。页 795 表 1 沿用该光程。",
        "affects": "独立 pH 4.0 增益验证估算的转化程度",
    },
    "tmb.kinetic_stop_trigger": {
        "value": 1.0, "unit": "OD", "evidence": "spec",
        "source": f"{_SOURCES} 6，运行过程排查，底物孵育过久条目，监测波长 600 至 620 nm",
        "affects": "独立验证中高标准品触发终止的吸光度",
    },
    "tmb.post_stop_signal_drift_rate": {
        "value": 0.0, "unit": "OD/min", "evidence": "assumption",
        "source": (f"{_SOURCES} 5，Data acquisition。出处 6，终止后读板等待过久条目。"
                   "六个出处未给出终止后的可用分时数据，原型在标准加酸事件处立即冻结颜色。"),
        "affects": "终止后的颜色保持恒定",
    },
    "tmb.lot_development_factor": {
        "range": (0.40, 3.00), "unit": "ratio", "evidence": "assumption",
        "classes": {
            "nominal": {"p": 0.45, "value": 1.0},
            "near_nominal": {"p": 0.25, "range": (0.97, 1.03)},
            "slow": {"p": 0.15, "range": (0.40, 0.50)},
            "fast": {"p": 0.15, "range": (2.45, 3.00)},
        },
        "source": (f"{_SOURCES} 1，Stage 5 CV。出处 2，页 3672 图 8。出处 3，页 795 图 5。六个出处未给出批次分布。"
                   "选定名义 45%（1），近零效应 25%（0.97 至 1.03），慢 15%（0.40 至 0.50），"
                   "快 15%（2.45 至 3.00），用于区分名义、轻微偏差与跨越终点窗口的情形。"),
        "clue": "Timed 600 nm reads of standards show the rate of development.",
        "affects": "同批孔的 HRP 显色速率",
    },
    "tmb.lot_blank_rate": {
        "range": (0.0, 1.32e-5), "unit": "1/s", "evidence": "assumption",
        "classes": {
            "none": {"p": 0.40, "value": 0.0},
            "near_zero": {"p": 0.40, "range": (0.5e-7, 2.0e-7)},
            "high": {"p": 0.20, "range": (1.19e-5, 1.32e-5), "slow_range": (3.8e-6, 4.7e-6)},
        },
        "source": (f"{_SOURCES} 4，Abstract 与 Experimental design 预览。出处 6，底物孵育过久条目。"
                   "六个出处未给出无酶本底的分时或批间数据。选无增长 40%（0），近零 40%"
                   "（5e-8 至 2e-7），高本底 20%。高本底的普通范围为 1.19e-5 至 1.32e-5，"
                   "慢批次为 3.8e-6 至 4.7e-6。旧范围使慢批达到低标准分离前空白已经超限，"
                   f"按原型的可解窗口收窄范围，同时保留固定时长下的空白超限样例。{_BLANK_CLUE_NOTE}"),
        "note": _BLANK_CLUE_NOTE,
        "clue": "Track the absorbance of wells containing substrate and no HRP.",
        "affects": "独立于 HRP 的一阶本底累积",
    },
}


def parameter(name):
    return TMB_PARAMETERS[f"tmb.{name}"]["value"]


@dataclass(frozen=True, repr=False)
class Lot:
    """Evaluator only. Public receipts and read results never carry this record."""

    development_class: str
    development_factor: float
    blank_class: str
    blank_rate: float


def _draw(seed, name, *, slow_development=False):
    classes = TMB_PARAMETERS[f"tmb.{name}"]["classes"]
    rng = liquid_model.rng_for(seed, ("tmb", "lot", "class"), name)
    label = rng.choices(tuple(classes), weights=[entry["p"] for entry in classes.values()])[0]
    entry = classes[label]
    if "value" in entry:
        return label, entry["value"]
    bounds = entry.get("slow_range", entry["range"]) if slow_development else entry["range"]
    return label, liquid_model.rng_for(seed, ("tmb", "lot", "value"), name).uniform(*bounds)


def sample_lot(seed):
    """Use the caller's seed from the shared theta.SEED_SPLITS partition."""
    if type(seed) is not int:
        raise multichannel.ValidationError("seed", "TMB seed must be an integer", "use an integer from the intended seed split")
    label, factor = _draw(seed, "lot_development_factor")
    return Lot(label, factor, *_draw(seed, "lot_blank_rate", slow_development=(label == "slow")))


def blue_complex_molar(pool_molar, oxidized_fraction):
    """Solve c = K (unoxidized - c) (oxidized - c) without subtracting close roots."""
    oxidized = pool_molar * oxidized_fraction
    unoxidized = pool_molar - oxidized
    inverse_k = 1.0 / parameter("charge_transfer_association")
    discriminant = (unoxidized - oxidized) ** 2 + inverse_k * (2 * pool_molar + inverse_k)
    return 2 * unoxidized * oxidized / (pool_molar + inverse_k + sqrt(discriminant))


def molar_extinction(wavelength_nm, pool_molar, oxidized_fraction, *, stopped, pre_stop_450=None):
    """Return the absorbance coefficient per mole of the entire TMB pool."""
    if not oxidized_fraction or wavelength_nm not in WAVELENGTHS:
        return 0.0
    if stopped:
        yellow = parameter("yellow_epsilon_450_post_stop" if wavelength_nm == 450 else "yellow_epsilon_600")
        return oxidized_fraction * yellow
    if wavelength_nm == 450:
        yellow = parameter("yellow_epsilon_450_pre_stop") if pre_stop_450 is None else pre_stop_450
        blue = parameter("blue_epsilon_450")
    else:
        yellow = parameter("yellow_epsilon_600")
        blue = parameter("blue_epsilon_600")
    bound = blue_complex_molar(pool_molar, oxidized_fraction) / pool_molar if pool_molar else 0.0
    return yellow * (oxidized_fraction - bound) + blue * bound


def _extinction(item, ctype, *, wavelength_nm, coefficient):
    props = item.properties
    # The reader uses nmol per microliter (mM). The source coefficients use mol per liter.
    return molar_extinction(wavelength_nm, props["pool_molar"], props["oxidized_fraction"],
                            stopped=bool(props["stopped"])) / 1000.0


def _develop(item, ctype, *, elapsed_s, hrp_ng, peroxide_nmol, volume_ul, **conditions):
    props = item.properties
    if props["stopped"]:
        return item
    limit = min(1.0, peroxide_nmol / parameter("substrate_limited_plateau") / item.amount)
    fraction = props["oxidized_fraction"]
    rate = parameter("hrp_mass_normalized_development_rate") * hrp_ng * props["development_factor"] + props["blank_rate"]
    converted = fraction + max(0.0, limit - fraction) * -expm1(-rate * elapsed_s)
    return replace(item, properties=props | {"oxidized_fraction": converted,
                                              "pool_molar": item.amount / volume_ul / 1000.0})


def _development_context(well):
    return {"hrp_ng": well.amount(HRP), "peroxide_nmol": well.amount(PEROXIDE), "volume_ul": well.volume_ul}


_develop.context = _development_context
_develop.context_reads = (HRP, PEROXIDE, sample_state.LIQUID)

sample_state.register(sample_state.ComponentType(
    TMB, "solute", "nmol",
    properties={"oxidized_fraction": 0.0, "pool_molar": 0.0, "stopped": 0.0, "nominal_substrate_ul": 0.0,
                "development_factor": 1.0, "blank_rate": 0.0},
    property_bounds={"oxidized_fraction": (0.0, 1.0), "stopped": (0.0, 1.0)},
    # Nonzero entries advertise the bands to the reader. The hook returns the current coefficient.
    extinction_per_cm={"450": parameter("yellow_epsilon_450_post_stop") / 1000.0,
                       "600": parameter("blue_epsilon_600") / 1000.0},
    rules={"exposure": _develop, "extinction": _extinction},
    description="Total TMB and its diimine equivalent fraction. The peroxide pool is likewise a conserved total; "
                "one peroxide equivalent is spent per oxidized TMB."))
sample_state.register(sample_state.ComponentType(PEROXIDE, "solute", "nmol", description="Initial peroxide equivalents."))
sample_state.register(sample_state.ComponentType(HRP, "solute", "ng", description="HRP conjugate load."))
sample_state.register(sample_state.ComponentType(ACID, "solute", "nmol", description="Sulfuric acid added at stop."))


def _update_pool(well, *, nominal_substrate_ul=None):
    item = well.components.get(TMB)
    if item is None:
        return well
    if nominal_substrate_ul is None:
        nominal_substrate_ul = item.properties["nominal_substrate_ul"]
    nominal_acid_ul = nominal_substrate_ul * parameter("stop_to_substrate_volume_ratio")
    effective_nmol = nominal_acid_ul * 1000 * parameter("stop_acid_concentration") * parameter("effective_stop_dose_fraction")
    stopped = item.properties["stopped"] or (effective_nmol > 0 and well.amount(ACID) >= effective_nmol)
    props = item.properties | {"nominal_substrate_ul": nominal_substrate_ul,
                               "pool_molar": item.amount / well.volume_ul / 1000.0,
                               "stopped": float(stopped)}
    return replace(well, components=well.components | {TMB: replace(item, properties=props)})


_AFTER_ADDITION = sample_state.Operation("tmb.solution_change", _update_pool,
                                         reads=(TMB, ACID, sample_state.LIQUID), changes=(TMB,))


def update_pool_after_dispense(well, *, nominal_substrate_ul=None):
    """Refresh the TMB pool in a settled well after retaining a reagent dose."""
    return _AFTER_ADDITION.apply(well, nominal_substrate_ul=nominal_substrate_ul)


class TMBClock(IntegratedClock):
    """Track TMB contents and the environmental history relevant to read admission.

    The fixed_rate profile is for unscored physical scenarios. A wet endpoint
    requires a scenario-defined wet_endpoint_s by which the endpoint fixture
    guarantees quenching. Read admission uses the public schedule and nominal
    stop commands for the selected wells.
    """

    def __init__(self, *, profile="room", wet_endpoint_s=None, content_history="event_settled", **options):
        if content_history != "event_settled":
            raise ValueError("TMB requires event_settled content history")
        if profile not in ("room", "fixed_rate"):
            raise ValueError("TMB profile must be 'room' or 'fixed_rate'")
        if wet_endpoint_s is not None and (profile != "fixed_rate" or type(wet_endpoint_s) not in (int, float)
                                           or not isfinite(wet_endpoint_s) or wet_endpoint_s < 0):
            raise ValueError("wet_endpoint_s requires the fixed_rate profile and a finite nonnegative time")
        super().__init__(content_history=content_history, **options)
        self.profile = profile
        self.wet_endpoint_s = wet_endpoint_s
        self._room = Conditions(temperature_c=parameter("room_temperature"))
        self._excursions = set()
        self._evaporating_plates = set()
        self._endpoint_commands = {}

    def _record(self, tracked, time_s):
        super()._record(tracked, time_s)
        # Latch the exact conditions recorded by the clock for this time interval.
        _, _, conditions, _ = tracked.history[-1]
        if conditions != self._room:
            self._excursions.add(tracked.plate.id)
        if _has_evaporation(conditions):
            self._evaporating_plates.add(tracked.plate.id)


def _has_evaporation(conditions):
    return conditions.temperature_c is not None and conditions.relative_humidity is not None


def _require_isolation(clock, plate, *, operation="setup"):
    """Check the scenario and return whether this read needs the wet endpoint schedule."""
    if not isinstance(clock, TMBClock):
        raise multichannel.ValidationError("clock", "TMB needs a clock that records environmental excursions",
                                           "track the original plate with a fresh TMBClock")
    # The clock only provides a public list of IDs. Inspect its tracked entry to verify identity.
    tracked = clock._plates.get(plate.id)
    if tracked is None or tracked.plate is not plate:
        raise multichannel.ValidationError("plate", "TMB plate must be the tracked object",
                                           "pass the original Plate tracked by the integrated clock")
    conditions = tracked.conditions()
    if clock.profile == "room":
        if plate.id in clock._excursions:
            raise multichannel.ValidationError("conditions", "TMB plate was exposed to nonisolated conditions",
                                               f"start a fresh scene at {clock._room.temperature_c:g} °C with humidity and agitation unset")
        if conditions != clock._room:
            raise multichannel.ValidationError("conditions", "TMB plate is outside isolated conditions",
                                               f"restore {clock._room.temperature_c:g} °C with humidity and agitation unset")
    if operation in ("transfer", "read") and conditions.shaking_accel_m_s2 > 0:
        raise multichannel.ValidationError("conditions", "TMB plate is shaking",
                                           "stop shaking before transferring or reading the plate")
    if operation == "read" and (plate.id in clock._evaporating_plates or _has_evaporation(conditions)):
        if clock.wet_endpoint_s is None or clock.time_s < clock.wet_endpoint_s:
            raise multichannel.ValidationError("conditions", "TMB kinetic readings require a non-evaporating scene",
                                               "use a dry scene or a configured stopped endpoint")
        return True
    return False


def _retain_reagent(before, after, stock, capacity_ul):
    """Limit incoming reagent to the remaining space before it mixes with the sample."""
    if after.volume_ul <= capacity_ul:
        return after
    before = before if before is not None else Well(0.0, 0.0)
    retained_ul = capacity_ul - before.volume_ul
    if retained_ul <= 0:
        return before
    retained = retained_ul / (after.volume_ul - before.volume_ul)
    reagent = {name: replace(item, amount=(after.amount(name) - before.amount(name)) * retained)
               for name, item in stock.components.items() if after.amount(name) > before.amount(name)}
    temperature = sample_state.mix_temperature(before.volume_ul, before.temperature_c, retained_ul, stock.temperature_c)
    return replace(after, volume_ul=capacity_ul, temperature_c=temperature,
                   components=sample_state.combine(before.components, reagent))


class TMBDevelopment:
    """Apply explicitly timed column transfers funded by declared nominal volumes.

    Set nominal_volumes_ul from the scenario's initial nominal fill volumes.
    Omitting it starts the nominal ledger empty. Pass the reader when this
    plate is shared with one, so an active read blocks column transfers.
    """

    def __init__(self, clock, plate, head, *, seed, nominal_volumes_ul=None, acid_temperature_c=None, reader=None):
        _require_isolation(clock, plate)
        if reader is not None and (reader.clock is not clock or reader._plate is not plate):
            raise multichannel.ValidationError("reader", "TMB reader must share the tracked plate and clock",
                                               "bind the reader to this plate and clock before setup")
        room = clock._room.temperature_c
        if clock.profile == "room":
            if any(well.temperature_c is not None and abs(well.temperature_c - room) > 1e-9
                   for well in plate.wells.values()):
                raise multichannel.ValidationError("conditions", "initial wells must be equilibrated",
                                                   f"start with samples at {room:g} °C")
            if acid_temperature_c is not None and acid_temperature_c != room:
                raise multichannel.ValidationError("conditions", "stop solution must be equilibrated",
                                                   f"start with stop solution at {room:g} °C")
        self._clock, self._plate, self._head = clock, plate, head
        self._reader = reader
        volumes = {} if nominal_volumes_ul is None else nominal_volumes_ul
        if (not isinstance(volumes, Mapping) or any(not isinstance(name, str) or not WELL_ID.fullmatch(name)
                or type(volume) not in (int, float) or not 0 <= volume <= plate.well_capacity_ul
                for name, volume in volumes.items())):
            raise multichannel.ValidationError("nominal_volumes_ul", "invalid initial nominal volumes",
                                               "supply a well to volume mapping within the plate capacity")
        self._nominal_volumes = dict(volumes)
        self._substrate_doses = {}
        self._attempts = {}
        lot = sample_lot(seed)
        tmb_mM = parameter("working_tmb_concentration")
        tmb = sample_state.state(TMB, tmb_mM, pool_molar=tmb_mM / 1000.0,
                                 development_factor=lot.development_factor, blank_rate=lot.blank_rate)
        temperature = parameter("room_temperature")
        self._substrate = liquid_model.Reservoir(
            0.0, components={TMB: tmb, PEROXIDE: parameter("working_h2o2_concentration")}, temperature_c=temperature)
        self._acid = liquid_model.Reservoir(0.0, components={ACID: 1000.0 * parameter("stop_acid_concentration")},
                                           temperature_c=temperature if acid_temperature_c is None else acid_temperature_c)
        if clock.wet_endpoint_s is not None:
            clock._endpoint_commands[plate.id] = plate, {}

    def add_substrate(self, column, *, at_s, channels=None, volume_ul=None):
        """Dispense the requested dose. The default is 100 uL on all eight channels."""
        selected, names = self._column_wells(column, channels)
        default = TMB_PARAMETERS["tmb.substrate_volume"]["range"][1]
        volume = default if volume_ul is None else volume_ul
        return self._add(self._substrate, "tmb_substrate", column, selected, names, at_s, volume)

    def stop(self, column, *, at_s, channels=None, volume_ul=None):
        """Add acid to the requested channels, using the first nominal substrate dose by default."""
        selected, names = self._column_wells(column, channels)
        if any(name not in self._substrate_doses for name in names):
            raise multichannel.ValidationError("column", "selected wells have no nominal substrate addition",
                                               "select channels that were commanded to receive substrate")
        if volume_ul is None:
            doses = {self._substrate_doses[name] for name in names}
            if len(doses) != 1:
                raise multichannel.ValidationError("volume_ul", "selected wells have different nominal substrate doses",
                                                   "specify a common acid volume or address those wells separately")
            volume_ul = doses.pop() * parameter("stop_to_substrate_volume_ratio")
        return self._add(self._acid, "tmb_stop", column, selected, names, at_s, volume_ul)

    def _column_wells(self, column, channels):
        if type(column) is not int or not 1 <= column <= 12:
            raise multichannel.ValidationError("column", "invalid plate column", "use an integer from 1 to 12")
        selected = multichannel._select_channels(channels, len(ROWS))
        _require_isolation(self._clock, self._plate, operation="transfer")
        return selected, [f"{ROWS[index - 1]}{column}" for index in selected]

    def _require_idle_reader(self):
        if self._reader is not None and self._reader.inspect()["state"] == "running":
            raise multichannel.ValidationError("reader", f"column transfer blocked by in-flight reader job {self._reader._active_job}",
                                               "finish the reader job before requesting a column transfer")

    def _add(self, stock, reagent, column, channels, names, at_s, volume_ul):
        self._require_idle_reader()
        if type(at_s) not in (int, float) or not isfinite(at_s) or at_s < self._clock.time_s:
            raise multichannel.ValidationError("at_s", "invalid column event time", "use the current clock time or a later time")
        key = (reagent, column)
        attempt = self._attempts.get(key, 0)
        event_key = ("tmb", *key, "retry", attempt) if attempt else ("tmb", *key)
        options = dict(volume_ul=volume_ul, targets=f"A{column}:H{column}", channels=channels,
                       reservoir_id=reagent, event_key=event_key)
        self._head.transfer(stock, self._plate, **options, dry_run=True)
        nominal_after = {name: self._nominal_volumes.get(name, 0.0) + volume_ul for name in names}
        capacity = self._plate.well_capacity_ul
        if any(volume > capacity for volume in nominal_after.values()):
            raise multichannel.ValidationError("capacity", "nominal dose would exceed well capacity",
                                               "use a smaller specified dose or a plate with more nominal headspace")
        substrate_doses = {name: self._substrate_doses.get(name, volume_ul) for name in names}
        self._clock.advance_to(at_s)
        try:
            settled = self._clock.settle_wells(self._plate, names)
            # Use an oversized scratch plate so the head reports delivery before any spill.
            target_snapshot = multichannel._plate_snapshot(
                replace(self._plate, wells={}, well_capacity_ul=float_info.max), settled)
            result = self._head.transfer(stock, target_snapshot, **options)
            candidates = {}
            for channel in result.evaluator_receipt["channels"]:
                if channel["dispensed_ul"] <= 0:
                    continue  # This well retains its settled identity and is rolled back.
                name = channel["target_well"]
                before = settled.get(name)
                retained = _retain_reagent(before, result.target.wells[name], stock, capacity)
                if retained is not before:
                    candidates[name] = update_pool_after_dispense(retained, nominal_substrate_ul=substrate_doses[name])
            self._plate.wells.update(candidates)
        finally:
            self._clock.commit_settlements(self._plate)
        self._nominal_volumes.update(nominal_after)
        self._substrate_doses.update(substrate_doses)
        self._attempts[key] = attempt + 1
        if reagent == "tmb_stop" and self._clock.wet_endpoint_s is not None:
            _, commands = self._clock._endpoint_commands[self._plate.id]
            threshold_ratio = parameter("stop_to_substrate_volume_ratio") * parameter("effective_stop_dose_fraction")
            for name, dose in substrate_doses.items():
                total = commands.get(name, (0.0, 0.0))[0] + volume_ul
                commands[name] = total, dose * threshold_ratio
        return result.agent_receipt | {"applied_s": self._clock.time_s}


@dataclass
class ReadBudget:
    """A count of accepted read jobs, including the endpoint read."""

    limit: int
    used: int = field(default=0, init=False)

    def __post_init__(self):
        if type(self.limit) is not int or self.limit < 0:
            raise ValueError("Read budget must be a nonnegative integer")

    @property
    def remaining(self):
        return self.limit - self.used

    def read(self, reader, wavelength_nm, wells, **options):
        if self.remaining <= 0:
            raise multichannel.ValidationError("read_budget", "no reads remaining",
                                               "reserve one read for the endpoint and use fewer interim reads")
        if wavelength_nm not in WAVELENGTHS:
            raise multichannel.ValidationError("wavelength_nm", "unsupported TMB wavelength", "use 450 or 600 nm")
        wet = _require_isolation(reader.clock, reader._plate, operation="read")
        reader.validate_read_selection(wavelength_nm, wells)
        if wet:
            plate, commands = reader.clock._endpoint_commands.get(reader._plate.id, (None, {}))
            if plate is not reader._plate or any(
                    name not in commands or commands[name][0] < commands[name][1] for name in wells):
                raise multichannel.ValidationError("conditions", "TMB wet endpoint needs nominal stop commands",
                                                   "complete the configured stop schedule before reading")
        reader.validate_read_options(options, "read_absorbance")
        duration = reader.read_seconds(wells, options)
        now = reader.clock.time_s
        state = reader.inspect()
        if now < state["time_s"]:
            raise ValueError("The simulation clock must advance monotonically")
        if state["tray_open"] or state["plate_id"] is None:
            raise ValueError("Reading requires a closed tray with a loaded plate")
        next_state = state["state"]
        if next_state == "running":
            pending = reader.read_result(reader._active_job)
            if pending["expected_finish_s"] <= now:
                # Match the reader's configured fault. Finish consuming reads explicitly because
                # they can remove the optical model after the selection has passed preflight.
                if pending["job_id"] == f"read-{reader._fault_on_read}":
                    next_state = "faulted"
                elif pending.get("mode") != "cell_viability":
                    next_state = "idle"
        if next_state not in reader._commands.get("start_read", {"states": ["idle"]})["states"]:
            raise ValueError(f"start_read is unavailable while the reader is {next_state}")

        # Dispatch can now settle a due raw read. A fault in the new job still counts as an accepted read.
        reader.advance_to(now)
        job_id = reader.start_read(wavelength_nm, wells, **options)
        self.used += 1
        reader.advance_to(now + duration)
        return reader.read_result(job_id)
