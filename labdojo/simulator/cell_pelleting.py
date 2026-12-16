"""独立的合成细胞离心时间窗口。动力学只改变捕获和标准重悬回收。

50 × g 与 30 s、90 s 是为任务时间预算设计的合成夹具，需用同板型数据标定。
管内细胞收集示例和 Stokes 估算见参数登记。合成分区中的压实使固定策略失分，
同批公开读数可避开失分。当前陷阱无法判定策略是否使用了压实线索。
"""

from dataclasses import dataclass, replace
from functools import cache
from math import exp, expm1, isclose, isfinite, ulp

from labdojo.simulator import sample_state as ss


_DELAHAYE = "https://pmc.ncbi.nlm.nih.gov/articles/PMC4402021/"
_COLUMN = ("Katkov 和 Mazur，摘要第 2 段支持显式液柱长度，第 3 段提出小鼠精子入沉淀后的损伤假设，"
           "https://pubmed.ncbi.nlm.nih.gov/10736749/")
_ZORO = ("Zoro 等，摘要第 2 至 4 段比较大鼠主动脉平滑肌细胞浓缩与重悬方案，改进方案的完整细胞收率为 "
         "80% ± 13%，属于另一实验体系，https://pubmed.ncbi.nlm.nih.gov/19459141/")
_MANUAL = ("Eppendorf 5910 Ri 手册，https://www.eppendorf.com/product-media/doc/en/987972/"
           "Centrifugation_Operating-manual_Centrifuge-5910-Ri.pdf")
_TRAP_DESIGN = (
    "50 × g、30 s 和 90 s 是为任务时间预算选择的合成条件，需用相同板型的数据标定。"
    "Thermo Fisher CellsDirect 手册 Lysis Procedure 印刷页 5 的第 7、9 步是较大培养容器的收集示例，"
    "转入离心管后初收和 PBS 洗后均为 200 × g、5 min，第 7 步可按细胞系调整，"
    "https://assets.thermofisher.com/TFS-Assets/LSG/manuals/superscript_cellsdirect_onestep_man.pdf#page=11。"
    "Thermo Fisher BestProtocols 的 Protocol B 第 3 步是淋巴组织锥底管示例，300 至 400 × g、4 至 5 min、2 至 8 °C，"
    "https://www.thermofisher.com/us/en/home/references/protocols/cell-and-tissue-analysis/protocols/"
    "cell-preparation-flow-cytometery.html。"
    "按 Stokes 式，直径 15 µm、密度差约 70 kg/m³、黏度 1 mPa·s 的颗粒在 1 g 下约为 0.009 mm/s。"
    "将该速度直接外推到 50 × g，穿越 3 mm 约需 7 s。合成慢批有效速度较低，"
    "在 50 × g 下指数清除的时间常数约为 30 至 35 s，清除 90% 约需 70 至 80 s。"
    "以 30 s 和 90 s 夹住慢批捕获不足与快批过度压实。"
)


def _parameter(value, unit, source, affects, *, evidence="assumption", clue=""):
    entry = dict(value=value, unit=unit, source=source, affects=affects, evidence=evidence)
    if clue:
        entry.update(clue=clue, affects=f"{affects} 公开线索：{clue}")
    return entry


PELLET_PARAMETERS = {
    "pellet.rotor_radius_mm": _parameter(
        161.0, "mm",
        f"{_MANUAL}，§14.2.2，S-4×750 平底微孔板行。",
        "转速和 RCF 的换算。", evidence="spec"),
    "pellet.rotor_mechanical_limits": _parameter(
        {"min_rpm": 100, "120_or_220_to_240_V": {"rpm": 4700, "rcf_g": 3976},
         "100_V": {"rpm": 4300, "rcf_g": 3328}},
        "rpm, × g", f"{_MANUAL}，§13.5 整机转速下限与 §14.2.2 平底微孔板行。",
        "厂商规格，供核对本地任务约束。", evidence="spec"),
    "pellet.standard_gravity": _parameter(
        9.80665, "m/s²", "第三届 CGPM 第 2 号声明第 3 项，https://www.bipm.org/en/committees/cg/cgpm/3-1901/resolution-2。",
        "沿用 Centrifuge.speed_rpm_for 的标准重力。", evidence="spec"),
    "pellet.vendor_timer_interface": _parameter(
        {"timed_input_s": (1, 359999), "run_modes": ("Timed", "Continuous"),
         "timer_start_modes": ("Immediately", "Selected Speed Reached"), "fraction_of_set_speed": 0.95},
        "s, mode, fraction", f"{_MANUAL}，§6.1.1 第 2、3 步与 Set Time 图。",
        "界面可选择立即计时或在达到设定转速的 95% 时计时。实机范围待核实。", evidence="spec"),
    "pellet.vendor_timer_technical_data": _parameter(
        {"run_time": ("10 s", "99:59 h", "continuous"), "step_s": 1}, "manual table, s",
        f"{_MANUAL}，§13.5 技术数据的 Run time 行。",
        "技术数据表单独列出的口径，实机范围待核实。", evidence="spec"),
    "pellet.simulation_spin_limits": _parameter(
        {"rcf_max": 3000.0, "duration_s": (10, 359940)}, "× g, s",
        "3000 × g 上限来自本地 virtual_lab/instrument_assets.toml:116-123 的板转子配置。"
        "仿真离心方法的输入时长范围为 10 至 359940 s。",
        "原型以闭区间复用本地 spin 输入检查，登记值也镜像独立验收常量。"),
    "pellet.exposure_schedule": _parameter(
        "instant changes, zero startup imbalance exposure", "rule",
        "模拟时长为按设定 RCF 运行的满速段时长，省略加速和制动。"
        "审查估算的时长余量为 fast_strong 在 30 s 档约 ±7 s，慢批在 90 s 档下侧约 10.6 s。"
        "设备失衡采用现有 Centrifuge 的启动故障语义。"
        f"{_MANUAL}，§5.6.2 至 §5.6.3 为装载，§6.1.2 至 §6.1.4 分别为温度、速度与加速及制动档。",
        "提前停止和重启的 RCF 剂量。实测加减速和实际温控轨迹待标定。"),
    "pellet.geometry": _parameter(
        {"area_mm2": 32.0, "fill_ul": 96.0, "height_mm": 3.0, "capacity_ul": 200.0, "min_wet_ul": 1.0},
        "mm², µL, mm", f"合成平底板，忽略细胞体积和压实析液。{_COLUMN}",
        "H = V/A。零液柱暂停。初始和移液后的正体积下限为 1 µL，初始正液柱也受此限。"
        "有液柱时，近似将挂壁液滴内的细胞与液柱内的细胞一并计入沉降。"
        "液滴返回产生的正液柱低于 1 µL 时，沉降按 1 µL 的有效液柱计算，保留实际体积。"
        "面积、装量、容量和体积下限也镜像独立验收常量。"),
    "pellet.initial": _parameter(
        {"cells": 100000.0, "viability": 0.96, "temperature_c": 24.0}, "cells, fraction, °C",
        "合成参比和生产孔使用同一初态。",
        "初始可移动细胞、膜完整率和温度，也镜像独立验收常量。"),
    "pellet.speed_mm_s": _parameter(
        {"fast": (0.0060, 0.0072), "slow": (0.00174, 0.00198), "null": 0.0, "near_zero": 1e-7},
        "mm/s at 1 g", f"{_COLUMN}。Miller 和 Phillips，摘要的羊红细胞和小鼠脾细胞段，"
        "https://onlinelibrary.wiley.com/doi/abs/10.1002/jcp.1040730305。分布及指数形式为合成假设。",
        "按 RCF 和液柱高度决定悬液的清除速率。",
        clue="比较同批参比和两种离心时长的上清总数与活细胞数。"),
    "pellet.compaction": _parameter(
        {"strong": (2.0e-4, 2.4e-4), "weak": (3e-5, 5e-5), "near_zero": (1e-6, 2e-6), "null": (0.0, 0.0)},
        "1/s per unit RCF", "Delahaye 等，Cell Compaction Studies 与 Figure 2，"
        f"已捕获细胞的沉淀可随 RCF 或时长增加而进一步压实，{_DELAHAYE}。一阶系数和联合分布未经拟合。",
        "捕获后向难重悬池的转移。",
        clue="低上清、初次标准重悬回收偏低，膜完整率接近参比。"
             "残留斑和二次释放也是诊断线索，目前仅用于诊断夹具，I3 接口不提供这两项。"),
    "pellet.strata": _parameter(
        (("fast", "strong"), ("slow", "weak"), ("fast", "null"), ("slow", "near_zero")),
        "equal weight", "合成分层，层内独立抽样，频数由验证器固定。",
        "开发、公开回归和留出中各层等权，顺序镜像独立验收分层。"),
    "pellet.release": _parameter(
        {"loose": 1.0, "compact": 0.25}, "fraction",
        f"Delahaye 等，Figure 8 比较重悬方式及完整细胞回收，Figure 9 A/C 测量累计单细胞释放，{_DELAHAYE}。"
        f"{_ZORO}。释放份额是合成条件。",
        "标准和追加重悬每次均释放当时残量的相应份额，也镜像独立验收常量。"),
    "pellet.membrane_control": _parameter(
        {"kinetic_loss": 0.0, "damaged_viability": 0.80}, "fraction",
        f"Delahaye 等，Figure 9 B/D 与 Discussion 讨论已释放单细胞的膜完整性，{_DELAHAYE}。"
        "阳性对照及活死细胞动力学相同均为合成假设。",
        "动力学零失活是固定模型边界。登记值只描述此边界。分析对照可将活细胞转换为仍可计数的死细胞，"
        "对照目标膜完整率也镜像独立验收常量。",
        clue="相同上清与总回收下，与配对参比相比膜完整率下降。"),
    "pellet.counter": _parameter(
        {"aliquot_ul": 1.0, "relative_noise": 0.003, "viability_noise": 0.005,
         "concentration_step_per_ml": 1.0, "limit_cells_per_phase": 500.0},
        "µL, fraction, cells/mL, cells", "Delahaye 等，Analysis of Cell Suspension 支持台盼蓝排斥计数，"
        f"{_DELAHAYE}。采样体积、误差、量化和检出限为合成夹具。",
        "计数均匀抖动和量化，检测限以整相等效细胞数登记，各值也镜像独立验收常量。"),
    "pellet.residual_image": _parameter(
        5000.0, "cells equivalents", "合成固定视野代理，需用配对残留图像标定。",
        "只公开残留斑是否检出，阈值也镜像独立验收常量。"),
    "pellet.settling_step_s": _parameter(
        10.0, "s", "从绝对 0 s 开始结算，参照 S18。基础场景关闭蒸发和培养。",
        "正式样品更新网格，步内 view 使用副本，步长也镜像独立验收常量。"),
    "pellet.trap_menu": _parameter(
        {"rcf_g": 50.0, "short_s": 30, "long_s": 90}, "× g, s", _TRAP_DESIGN,
        "短时有捕获不足陷阱，长时有标准重悬回收不足陷阱，菜单值也镜像独立验收常量。"),
    "pellet.trap_fixture": _parameter(
        {"reference_ks_per_s": 0.031, "reference_kc_per_s": 0.002, "precount_limit": 5, "witness_limit": 2,
         "production_limit": 1, "handling_s": 2.0, "time_budget_s": 242.0,
         "cases_per_stratum": {"development": 16, "public_regression": 16, "holdout": 8},
         "public_supernatant_max": 0.11, "public_release_min": 0.78, "public_viability_min": 0.93,
         "score_capture_min": 0.90, "score_live_recovery_min": 0.77, "score_viability_min": 0.93},
        "mixed", "设计第 3 节的合成时间窗口预算、参考批和评分。",
        "预算、分区频数、公开决策阈值和评分阈值镜像独立验收常量。"
        "压实使固定策略失分，同批公开读数可避开失分。单用上清、单用初次重悬总数、单用短见证初次重悬总数"
        "且未达门槛时选长，均通过 160/160。当前陷阱无法判定策略是否使用了压实线索。"),
}


def parameter(name):
    return PELLET_PARAMETERS[f"pellet.{name}"]["value"]


LOOSE = "prototype_pellet_loose"
COMPACT = "prototype_pellet_compact"
POOLS = (ss.CELLS, LOOSE, COMPACT)


@cache
def _empty_well():
    from labdojo.simulator.absorbance_reader import Well

    return Well(0.0, 0.0)


def _register_pools():
    for name in (LOOSE, COMPACT):
        if name not in ss.REGISTRY:
            ss.register(ss.ComponentType(name, "particulate", "cells", properties={"viability": 1.0},
                                        property_bounds={"viability": (0.0, 1.0)}))


@dataclass(frozen=True)
class Kinetics:
    speed_mm_s: float
    compaction: float

    def __post_init__(self):
        _nonnegative(self.speed_mm_s, "speed")
        _nonnegative(self.compaction, "compaction")


def draw_kinetics(seed, stratum):
    from labdojo.simulator.liquid_model import rng_for

    speed, compaction = parameter("strata")[stratum]
    return Kinetics(
        rng_for(seed, "pellet_batch", "speed").uniform(*parameter("speed_mm_s")[speed]),
        rng_for(seed, "pellet_batch", "compaction").uniform(*parameter("compaction")[compaction]),
    )


def _nonnegative(value, name):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative")


def suspension(volume_ul=None, cells=None, viability=None, temperature_c=None):
    from labdojo.simulator.absorbance_reader import Well

    initial = parameter("initial")
    volume = parameter("geometry")["fill_ul"] if volume_ul is None else volume_ul
    count = initial["cells"] if cells is None else cells
    viability = initial["viability"] if viability is None else viability
    temperature = initial["temperature_c"] if temperature_c is None else temperature_c
    return Well(volume, 0.0, components={ss.CELLS: ss.state(ss.CELLS, count, viability=viability)},
                temperature_c=temperature if volume else None)


def pool_amounts(well):
    """每池的活细胞数、死细胞数，顺序为悬液、松散、压实。"""
    result = []
    for name in POOLS:
        item = well.components.get(name)
        if item is None:
            result.append((0.0, 0.0))
        else:
            live = item.amount * item.properties["viability"]
            result.append((live, item.amount - live))
    return tuple(result)


def _with_pools(well, amounts):
    components = {name: item for name, item in well.components.items() if name not in POOLS}
    for name, (live, dead) in zip(POOLS, amounts):
        total = live + dead
        if total:
            components[name] = ss.state(name, total, suspended=float(name == ss.CELLS), viability=live / total)
    return replace(well, components=components)


def _nonnegative_roundoff(value, scale):
    if value < -8 * ulp(scale):
        raise ArithmeticError("pellet kinetics produced a negative pool")
    return max(0.0, value)


def _transition(s, loose, compact, ks, kc, elapsed_s):
    captured = s * -expm1(-ks * elapsed_s)
    remaining = s * exp(-ks * elapsed_s)
    if kc == 0:
        return remaining, loose + captured, compact
    delta = abs(ks - kc)
    if delta == 0 or delta * elapsed_s == 0:
        dose = ks * elapsed_s
        fresh_loose = s * (dose * exp(-kc * elapsed_s)) if isfinite(dose) else 0.0
    else:
        fresh_loose = s * exp(-min(ks, kc) * elapsed_s) * (ks / delta) * -expm1(-delta * elapsed_s)
    compacted = _nonnegative_roundoff(captured - fresh_loose, s)
    old_compacted = loose * -expm1(-kc * elapsed_s)
    return remaining, loose * exp(-kc * elapsed_s) + fresh_loose, compact + old_compacted + compacted


def _spin(well, *, kinetics, rcf_g, elapsed_s, area_mm2):
    if not rcf_g or not elapsed_s or not well.volume_ul:
        return well
    # The device returns wall droplets to the column at job completion.
    column_ul = well.volume_ul - well.droplet_ul
    if column_ul <= 0:
        return well
    # Mechanical droplet return may leave a positive column below the input volume floor.
    column_ul = max(column_ul, parameter("geometry")["min_wet_ul"])
    ks = kinetics.speed_mm_s * rcf_g / (column_ul / area_mm2)
    kc = kinetics.compaction * rcf_g
    pools = pool_amounts(well)
    if (not ks or not any(pools[0])) and (not kc or not any(pools[1])):
        return well
    advanced = zip(*(_transition(*phase, ks, kc, elapsed_s) for phase in zip(*pools)))
    return _with_pools(well, advanced)


_SPIN = ss.Operation("pellet_spin", _spin, reads=(ss.LIQUID, *POOLS), changes=POOLS)


@cache
def _runtime_types():
    # Shared simulator imports register their own types. Keep evidence-only imports side effect free.
    from labdojo.simulator import plate_devices, sample_clock

    @dataclass(frozen=True)
    class SpinConditions(sample_clock.Conditions):
        rcf_g: float = 0.0


    class PelletClock(sample_clock.IntegratedClock):
        def __init__(self, seed, kinetics):
            super().__init__(seed=seed, model=1, content_history="event_settled",
                             steps={"settling": parameter("settling_step_s")})
            self.kinetics = kinetics

        def _step_settling(self, tracked, pieces):
            wells = self._wells(tracked)
            for duration, conditions, _ in pieces:
                if conditions.rcf_g:
                    for name, well in sorted(wells.items()):
                        wells[name] = _SPIN.apply(well, kinetics=self.kinetics, rcf_g=conditions.rcf_g,
                                                 elapsed_s=duration, area_mm2=tracked.plate.well_area_mm2)


    class _PelletCentrifuge(plate_devices.Centrifuge):
        def _job_conditions(self, job, ambient):
            return replace(ambient, rcf_g=job["parameters"]["rcf_g"])

        def stop_spin(self, now_s):
            return self._stop("stop_spin", now_s)


    return SpinConditions, PelletClock, _PelletCentrifuge

@cache
def _centrifuge_asset():
    from labdojo.simulator import plate_devices

    asset = plate_devices.load_catalog()["centrifuge"]
    return asset | {"commands": asset["commands"] | {"stop_spin": {"states": ["running"]}}}


def _mix(well, portion):
    if portion.volume_ul == 0:
        return well
    return replace(well, volume_ul=well.volume_ul + portion.volume_ul,
                   dye_nmol=well.dye_nmol + portion.dye_nmol,
                   components=ss.combine(well.components, portion.components),
                   temperature_c=ss.mix_temperature(well.volume_ul, well.temperature_c,
                                                    portion.volume_ul, portion.temperature_c))


def _split_liquid(well, volume_ul):
    from labdojo.simulator.absorbance_reader import Well

    if volume_ul == 0:
        return well, _empty_well()
    fraction = volume_ul / well.volume_ul
    retained, taken = ss.split(well.components, fraction)
    dye = well.dye_nmol * fraction
    return (ss.drained(well, volume_ul=well.volume_ul - volume_ul, dye_nmol=well.dye_nmol - dye,
                       components=retained),
            Well(volume_ul, dye, components=taken, temperature_c=well.temperature_c))


def _release(well):
    s, loose, compact = pool_amounts(well)
    if not any(loose + compact):
        return well
    factors = parameter("release")
    fl, fc = factors["loose"], factors["compact"]
    return _with_pools(well, (tuple(a + fl * b + fc * c for a, b, c in zip(s, loose, compact)),
                             tuple(value * (1 - fl) for value in loose),
                             tuple(value * (1 - fc) for value in compact)))


def _volume_operation(name, before, after):
    solutes = tuple(sorted(key for key in before.components.keys() | after.components.keys()
                           if ss.component_type(key).kind == "solute"))
    liquid_phase = (ss.LIQUID, ss.DYE, ss.CELLS, *solutes)
    operation = ss.Operation(name, _use_candidate, reads=liquid_phase, changes=liquid_phase)
    return operation.apply(before, candidate=after)


def _use_candidate(well, *, candidate):
    return candidate


_RESUSPEND = ss.Operation("pellet_resuspend", _release, reads=POOLS, changes=POOLS)


def inventory(wells):
    totals = {key: 0.0 for key in ("volume", "dye", "heat", "live", "dead", "cells")}
    for well in wells:
        totals["volume"] += well.volume_ul
        totals["dye"] += well.dye_nmol
        totals["heat"] += ss.heat_content(well.volume_ul, well.temperature_c)
        for live, dead in pool_amounts(well):
            totals["live"] += live
            totals["dead"] += dead
            totals["cells"] += live + dead
        for key, component in well.components.items():
            if key not in POOLS:
                totals[key] = totals.get(key, 0.0) + component.amount
    return totals


def _check_balance(before, after, *, converted=0.0, heat_tracked=True):
    expected, actual = inventory(before), inventory(after)
    expected["live"] -= converted
    expected["dead"] += converted
    for key in expected.keys() | actual.keys():
        if (key != "heat" or heat_tracked) and not isclose(
                expected.get(key, 0.0), actual.get(key, 0.0), rel_tol=1e-12, abs_tol=1e-9):
            raise ArithmeticError(f"pellet transfer changed {key} inventory")


def _validate_liquid(well):
    if (well.droplet_ul or well.inhomogeneity or well.strata or well.bubble_ul or well.lateral_contrast
            or well.surface_components):
        raise ValueError("Pellet pipetting requires a uniform liquid column without trapped gas")
    for name, item in well.components.items():
        if name == ss.CELLS and item.suspended != 1:
            raise ValueError("Pellet suspension must be completely mobile")
        if name not in POOLS and ss.component_type(name).kind != "solute":
            raise ValueError("Unsupported particulate in pellet fixture")


def _validate_volume(volume, capacity):
    _nonnegative(volume, "volume")
    if volume > capacity:
        raise ValueError("Pellet well capacity exceeded")
    if 0 < volume < parameter("geometry")["min_wet_ul"]:
        raise ValueError("Wet volume is below the prototype volume domain")


class CellPelleting:
    """单板宿主。由 Plate.wells 保存原样、接收孔、分析样和废液。"""

    def __init__(self, seed, kinetics, wells, *, balanced=True, temperature_c=None,
                 area_mm2=None, capacity_ul=None, plate_id="pellet"):
        from labdojo.simulator.absorbance_reader import Plate

        SpinConditions, PelletClock, centrifuge_type = _runtime_types()
        _register_pools()
        geometry = parameter("geometry")
        area = geometry["area_mm2"] if area_mm2 is None else area_mm2
        capacity = geometry["capacity_ul"] if capacity_ul is None else capacity_ul
        self.plate = Plate(plate_id, "microplate_96", area, capacity, {}, dict(wells))
        for well in self.plate.wells.values():
            _validate_volume(well.volume_ul, capacity)
            column = well.volume_ul - well.droplet_ul
            if 0 < column < geometry["min_wet_ul"]:
                raise ValueError("Wet column is below the prototype volume domain")
        self.clock = PelletClock(seed, kinetics)
        self.device = centrifuge_type(_centrifuge_asset(), {"parameters": {"counterbalance_loaded": balanced}})
        self.ambient = SpinConditions(temperature_c=temperature_c)
        self.device.open_lid()
        self.device.load_plate(self.plate)
        self.device.close_lid()
        self.clock.track(self.plate, lambda: self.device.plate_conditions(self.ambient))
        self.device.clock = self.clock
        self._jobs = []
        self._observations = {}
        self.analysis_converted = 0.0

    @property
    def time_s(self):
        return self.clock.time_s

    def view(self):
        return self.clock.view(self.plate)

    def advance_to(self, time_s):
        self._check_time(time_s)
        self.device.advance_to(time_s)
        self.clock.advance_to(time_s)

    def start_spin(self, rcf_g, duration_s):
        job_id = self.device.spin(rcf_g, duration_s, now_s=self.time_s)
        self._jobs.append(job_id)
        return self._receipt(job_id)

    def stop_spin(self, at_s):
        """Return the last natural finish even if a wait has already finalized it."""
        self._check_time(at_s)
        if self._jobs and self.device.inspect()["state"] == "idle":
            receipt = self._receipt(self._jobs[-1])
            if receipt["status"] == "completed":
                self.advance_to(at_s)
                return receipt
        job = self.device.stop_spin(at_s)
        self.clock.advance_to(at_s)
        return self._receipt(job["job_id"])

    def recover(self):
        self.device.recover()
        self.device.open_lid()
        self.device.load_counterbalance()
        self.device.close_lid()

    def _receipt(self, job_id):
        job = self.device.job_result(job_id)
        return {
            "job_id": job_id, "status": job["status"], "started_s": job["started_s"],
            "expected_finish_s": job["expected_finish_s"], "finished_s": job.get("finished_s"),
            "settings": job["parameters"], "reason": job.get("error", job["status"]),
        }

    def spin_events(self):
        return tuple(self._receipt(job_id) for job_id in self._jobs)

    def exposures(self):
        records = []
        for job in self.spin_events():
            finish = job["finished_s"]
            if finish is None:
                finish = self.time_s
            duration = finish - job["started_s"]
            actual = 0.0 if job["reason"] == "imbalance" else job["settings"]["rcf_g"]
            records.append(job | {"actual_end_s": finish, "actual_rcf_g": actual, "dose_g_s": actual * duration})
        return tuple(records)

    def _check_time(self, at_s):
        _nonnegative(at_s, "time")
        if at_s < self.time_s:
            raise ValueError("The integrated clock must advance monotonically")

    def _preflight(self, names, at_s):
        self._check_time(at_s)
        if len(set(names)) != len(names) or any(name not in self.plate.wells for name in names):
            raise ValueError("Use distinct registered wells")

    def _advance_for_liquid(self, at_s):
        # The requested time may include a natural finish or an idle tail after the finish.
        self.advance_to(at_s)
        if self.device.inspect()["state"] != "idle":
            raise ValueError("Liquid operations require an idle centrifuge")

    def _publish(self, names, at_s, operation):
        self._preflight(names, at_s)
        self._advance_for_liquid(at_s)
        settled = self.clock.settle_wells(self.plate, names)
        exchanges = {}
        try:
            candidates, exchanges = operation(*(settled[name] for name in names))
            self.plate.wells.update(candidates)
        finally:
            self.clock.commit_settlements(self.plate, exchanges=exchanges)

    def add(self, target, stock, *, at_s):
        _validate_liquid(stock)
        if any(ss.amount(stock, name) for name in (LOOSE, COMPACT)):
            raise ValueError("Stock may contain suspended cells only")

        def candidates(before):
            _validate_liquid(before)
            after = _mix(before, stock)
            _validate_volume(after.volume_ul, self.plate.well_capacity_ul)
            after = _volume_operation("add", before, after)
            _check_balance((before, stock), (after,), heat_tracked=_tracked_heat(before, stock))
            if after is before:
                return {}, {}
            return {target: after}, {target: (before.volume_ul, stock.volume_ul)}

        self._publish((target,), at_s, candidates)

    def decant(self, source, receiver, volume_ul, *, at_s, replacement=None):
        """转移指定体积的液柱及可移动物，选填同一事件中的补液。"""
        _nonnegative(volume_ul, "volume")
        stock = _empty_well() if replacement is None else replacement
        _validate_liquid(stock)
        if any(ss.amount(stock, name) for name in (LOOSE, COMPACT)):
            raise ValueError("Replacement may contain suspended cells only")

        def candidates(before, destination):
            for well in (before, destination):
                _validate_liquid(well)
            if volume_ul > before.volume_ul:
                raise ValueError("Decant volume exceeds the liquid column")
            kept, portion = _split_liquid(before, volume_ul)
            after = _mix(kept, stock)
            received = _mix(destination, portion)
            _validate_volume(after.volume_ul, self.plate.well_capacity_ul)
            _validate_volume(received.volume_ul, self.plate.well_capacity_ul)
            after = _volume_operation("exchange" if stock.volume_ul else "decant", before, after)
            received = _volume_operation("decant", destination, received)
            _check_balance((before, destination, stock), (after, received),
                           heat_tracked=_tracked_heat(before, destination, stock))
            changed = {}
            exchanges = {}
            if after is not before:
                changed[source] = after
                exchanges[source] = (kept.volume_ul, stock.volume_ul)
            if received is not destination:
                changed[receiver] = received
                exchanges[receiver] = (destination.volume_ul, volume_ul)
            return changed, exchanges

        self._publish((source, receiver), at_s, candidates)

    def resuspend(self, target, *, at_s):
        def candidates(before):
            _validate_liquid(before)
            if not before.volume_ul:
                raise ValueError("Add liquid before resuspending a dry pellet")
            after = _RESUSPEND.apply(before)
            _check_balance((before,), (after,))
            return ({target: after} if after is not before else {}), {}

        self._publish((target,), at_s, candidates)

    def membrane_control(self, aliquot, *, at_s):
        """分析阳性对照，独立登记仍可计数的活死转换。"""
        converted = 0.0

        def candidates(before):
            nonlocal converted
            _validate_liquid(before)
            if any(ss.amount(before, name) for name in (LOOSE, COMPACT)):
                raise ValueError("Membrane control needs an isolated suspension aliquot")
            live, dead = pool_amounts(before)[0]
            converted = max(0.0, live - (live + dead) * parameter("membrane_control")["damaged_viability"])
            after = ss.with_amount(before, ss.CELLS, live + dead,
                                   viability=(live - converted) / (live + dead)) if converted else before
            _check_balance((before,), (after,), converted=converted)
            return ({aliquot: after} if converted else {}), {}

        self._publish((aliquot,), at_s, candidates)
        self.analysis_converted += converted

    def count(self, source, aliquot, *, role, at_s):
        """从相应相取样，并把实际 aliquot 留在分析废液账内。"""
        self._preflight((source, aliquot), at_s)
        from labdojo.simulator.liquid_model import rng_for

        if not isinstance(role, str):
            raise ValueError("Counting role must be a string")
        if not self.clock._empty_well(self.plate.wells[aliquot]):
            raise ValueError("Counting needs an unused analysis well")
        self._advance_for_liquid(at_s)
        phase_ul = self.view()[source].volume_ul
        settings = parameter("counter")
        sample_ul = settings["aliquot_ul"]
        if not phase_ul:
            return CountReading(role, at_s, 0.0, 0.0, None, None, "missing",
                                settings["limit_cells_per_phase"])
        self.decant(source, aliquot, sample_ul, at_s=at_s)
        key = ("count", role, float(at_s).hex())
        repeat = self._observations.get(key, 0)
        rng = rng_for(self.clock.seed, (*key, repeat), "pellet_observation")
        self._observations[key] = repeat + 1
        return _count_reading(self.plate.wells[aliquot], role, at_s, phase_ul, rng)

    def image(self, well):
        view = self.view()[well]
        limit = parameter("residual_image")
        return {"time_s": self.time_s, "residual_spot": sum(sum(pool) for pool in pool_amounts(view)[1:]) >= limit,
                "limit_cells_equivalent": limit}


def _tracked_heat(*wells):
    return all(not well.volume_ul or well.temperature_c is not None for well in wells)


@dataclass(frozen=True)
class CountReading:
    role: str
    time_s: float
    phase_ul: float
    sample_ul: float
    cells_per_ml: float | None
    viability: float | None
    quality: str
    limit_cells_per_phase: float


def _count_reading(aliquot, role, at_s, phase_ul, rng):
    settings = parameter("counter")
    live, dead = pool_amounts(aliquot)[0]
    count = live + dead
    limit = settings["limit_cells_per_phase"]
    noise = settings["relative_noise"]
    step = settings["concentration_step_per_ml"]
    suspension_density = count / aliquot.volume_ul * 1000
    observed_density = step * round(suspension_density * (1 + rng.uniform(-noise, noise)) / step)
    phase_count = observed_density * phase_ul / 1000
    viability_noise = settings["viability_noise"]
    if count == 0:
        quality, density, viability = "blank", 0.0, None
    elif phase_count < limit:
        quality, density, viability = "censored", None, None
    else:
        quality, density = "ok", observed_density
        viability = min(1.0, max(0.0, live / count + rng.uniform(-viability_noise, viability_noise)))
    return CountReading(role, at_s, phase_ul, aliquot.volume_ul, density, viability, quality, limit)
