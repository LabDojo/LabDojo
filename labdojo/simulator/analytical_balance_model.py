"""独立分析天平的显示读数、载具质量账本与称样谱系。"""

from dataclasses import dataclass, replace
from math import exp, isfinite
from random import Random

from .device_commands import DefinedExecutionError, SilaError, ValidationError


_XPR = (
    "METTLER TOLEDO Excellence XPR Balances brochure, XPR226DR analytical balance table, "
    "https://www.mt.com/dam/P5/labtec/phased-out/1-documents/BR_XPR_Balances_EN.pdf#page=27"
)
_QUANTOS = "METTLER TOLEDO Quantos Operating Instructions 11781172K (May 2013), sections 8.3.3 and 9.3"
_GUIDE = "METTLER TOLEDO Weighing the Right Way, moisture uptake and electrostatic charge"


def _entry(value, unit, source, affects, evidence="assumption", *, kind="value"):
    return {kind: value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}


PARAMETERS = {
    "balance.capacity_mg": _entry(220000.0, "mg", _XPR, "称盘最大物理负载", "spec"),
    "balance.readability_mg": _entry(0.01, "mg", f"{_XPR} and {_QUANTOS}", "全量程显示分度值", "spec"),
    "balance.fine_capacity_mg": _entry(121000.0, "mg", _XPR, "XPR226DR 精细量程容量", "spec"),
    "balance.fine_readability_mg": _entry(0.005, "mg", _XPR, "XPR226DR 精细量程显示分度值", "spec"),
    "balance.fine_range_basis": _entry(
        "physical_gross_inclusive", "1",
        "Development approximation: XPR226DR specifications give fine capacity but do not define tare switching",
        "按测量时的实际毛载荷含容器选档，边界含等号。去皮不移动档位阈值",
    ),
    "balance.settling_s": _entry(2.0, "s", _XPR, "同步称量、去皮和交接的典型稳定时间", "spec"),
    "balance.repeatability_mg": _entry(0.005, "mg", f"{_XPR}, typical at 5% load",
                                        "典型重复性作为仿真读数噪声标准差", "spec"),
    "balance.glass_static_bias_mg": _entry(0.0, "mg", f"{_GUIDE}. Neutral reference chosen for this model",
                                           "玻璃瓶的静电对照偏置"),
    "balance.plastic_static_bias_mg": _entry((0.1, 1.0), "mg", f"{_QUANTOS}. Magnitude from the existing model",
                                             "塑料瓶初始静电偏置幅度", kind="range"),
    "balance.static_ionizer_factor": _entry(0.25, "1", f"{_QUANTOS} supports the direction only",
                                            "离子风开启时的残余静电比例"),
    "balance.static_tau_s": _entry(120.0, "s", f"{_GUIDE}. Time constant from the existing Quantos model",
                                    "静电力指数衰减时间常数"),
    "balance.moisture_rate_per_min": _entry(0.0001, "1/min", f"{_GUIDE}. Rate chosen for this model",
                                           "每单位干重每分钟的吸湿增量"),
    "balance.zero_drift_mg_per_min": _entry(0.003, "mg/min", f"{_GUIDE}. Rate chosen for this model",
                                           "每分钟的零点漂移"),
    "balance.spill_fraction": _entry(0.005, "1", "Simulated manual powder transfer requiring calibration",
                                     "源瓶扣减中进入洒漏账的干重比例"),
    "balance.stable_drift_mg_per_min": _entry(0.15, "mg/min", "Simulation stability criterion",
                                             "稳定标志允许的绝对漂移上限"),
    "balance.grid_s": _entry(1, "s", "Simulation time grid anchored at session start",
                             "吸湿、零点及静电力的结算间隔"),
}


def parameter(name):
    return PARAMETERS[f"balance.{name}"]["value"]


class BalanceError(DefinedExecutionError):
    """使用站点声明的执行错误 ID，保持通用 SiLA 回执结构。"""

    def __init__(self, error_id, message, fix):
        SilaError.__init__(self, message, error_id=error_id, fix=fix)


def _reject(error_id, message, fix):
    raise BalanceError(error_id, message, fix)


def validate_mass(mass_mg):
    # 超大整数可直接和上界比较，避免先转换成 float。
    if (type(mass_mg) not in (int, float) or (type(mass_mg) is float and not isfinite(mass_mg))
            or mass_mg <= 0):
        raise ValidationError("mass_mg", "Transfer mass must be finite and positive", "provide a positive mass in mg")


def require_action(state, action, *, source_id=None):
    """真实执行和 dry-run 共用的公开互锁。"""
    if state["state"] == "running":
        _reject("DeviceBusy", "The balance is settling", "wait for the measurement to finish")
    if state["state"] == "faulted":
        _reject("DeviceFaulted", "The balance reports a fault", "recover the balance before retrying")
    shield_open = state["draft_shield_open"]
    if action in ("load_labware", "unload_labware") and not shield_open:
        _reject("AccessOpen", "The draft shield is closed", "open the draft shield before handling labware")
    if action in ("tare", "weigh", "weigh_transfer") and shield_open:
        _reject("AccessOpen", "The draft shield is open", "close the draft shield before weighing")
    if action == "load_labware" and state["labware_id"] is not None:
        _reject("CommandRejected", "The weighing pan is occupied", "unload the current labware first")
    if action in ("unload_labware", "weigh_transfer") and state["labware_id"] is None:
        _reject("CarrierMissing", "The weighing pan is empty", "load a vial before retrying")
    if action == "weigh_transfer" and source_id == state["labware_id"]:
        _reject("CommandRejected", "Source and receiver must differ", "use a separate receiver on the pan")


def _number(name, value, *, low=0.0, high=float("inf")):
    if type(value) not in (int, float) or not low <= value <= high or abs(value) == float("inf"):
        raise ValueError(f"Invalid balance configuration for {name}")
    return float(value)


@dataclass(frozen=True)
class _Vial:
    material: str
    tare_mass_mg: float
    compound: str
    dry_mass_mg: float
    water_uptake_mg: float
    static_bias_mg: float
    water_since_s: float = 0.0


class AnalyticalBalance:
    """称盘只引用当前载具。去皮偏移独立于装卸，默认按全量程分度值显示。"""

    def __init__(self, *, containers, seed=0, zero_drift_mg_per_min=None, repeatability_mg=None, fault=None,
                 dual_range=False):
        if type(dual_range) is not bool:
            raise ValueError("Balance dual_range must be boolean")
        self._dual_range = dual_range
        self._seed = seed
        self._repeatability = _number("repeatability_mg", parameter("repeatability_mg")
                                      if repeatability_mg is None else repeatability_mg)
        self._zero_rate = _number("zero_drift_mg_per_min", parameter("zero_drift_mg_per_min")
                                  if zero_drift_mg_per_min is None else zero_drift_mg_per_min,
                                  low=-float("inf"))
        rng = Random(seed)
        bounds = PARAMETERS["balance.plastic_static_bias_mg"]["range"]
        self._containers = {}
        for labware_id, spec in sorted(containers.items()):
            material = spec["material"]
            compound = spec.get("compound", "")
            dry = _number("dry_mass_mg", spec.get("dry_mass_mg", 0.0))
            if material not in ("glass", "plastic") or not isinstance(compound, str) or (dry and not compound):
                raise ValueError("Invalid vial material or sample identity")
            bias = (parameter("glass_static_bias_mg") if material == "glass"
                    else rng.choice((-1, 1)) * rng.uniform(*bounds))
            self._containers[labware_id] = _Vial(
                material, _number("tare_mass_mg", spec["tare_mass_mg"]), compound, dry,
                _number("water_uptake_mg", spec.get("water_uptake_mg", 0.0)),
                _number("static_bias_mg", spec.get("static_bias_mg", bias), low=-float("inf")),
            )
        self._time_us = 0
        self._running = False
        self._fault = None
        self._labware_id = None
        self._draft_shield_open = False
        self._antistatic = False
        self._tare_offset = 0.0
        self._noise = 0.0
        self._readings = 0
        self._spill = 0.0
        self._lineage = []
        if fault is not None:
            self.inject_fault(fault)

    def inspect(self):
        state = "running" if self._running else "faulted" if self._fault else "idle"
        return {"state": state, "draft_shield_open": self._draft_shield_open, "labware_id": self._labware_id}

    def advance_to(self, time_s):
        now_us = round(time_s * 1_000_000)
        if now_us < self._time_us:
            raise ValueError("Balance time cannot move backwards")
        self._time_us = now_us

    def _grid_time(self, time_us):
        step = parameter("grid_s")
        return (time_us // (step * 1_000_000)) * step

    def _water_at(self, vial, time_s):
        exposure_s = max(0.0, time_s - vial.water_since_s)
        return vial.water_uptake_mg + vial.dry_mass_mg * parameter("moisture_rate_per_min") * (exposure_s / 60.0)

    def _water(self, vial, time_us):
        return self._water_at(vial, self._grid_time(time_us))

    def _physical_mass(self, vial, time_us):
        return vial.tare_mass_mg + vial.dry_mass_mg + self._water(vial, time_us)

    def _check_capacity(self, mass_mg):
        if mass_mg > parameter("capacity_mg"):
            _reject("Overload", "The load exceeds balance capacity", "use a lighter vial or a smaller load")

    def _pan(self):
        return self._containers.get(self._labware_id)

    def _indication(self, vial):
        time_s = self._grid_time(self._time_us)
        physical = self._physical_mass(vial, self._time_us) if vial else 0.0
        bias = vial.static_bias_mg if vial else 0.0
        static = bias * exp(-time_s / parameter("static_tau_s"))
        if self._antistatic:
            static *= parameter("static_ionizer_factor")
        zero = self._zero_rate * (time_s / 60.0)
        drift = self._zero_rate - static * 60.0 / parameter("static_tau_s")
        if vial:
            drift += vial.dry_mass_mg * parameter("moisture_rate_per_min")
        return physical + static + zero + self._noise, static, zero, drift

    def _display_step(self, vial):
        if self._dual_range:
            load = self._physical_mass(vial, self._time_us) if vial else 0.0
            if load <= parameter("fine_capacity_mg"):
                return parameter("fine_readability_mg")
        return parameter("readability_mg")

    def _display(self, vial):
        gross, _, _, drift = self._indication(vial)
        step = self._display_step(vial)

        def quantize(mass):
            return round(round(mass / step) * step, 8) + 0.0

        return {"gross_mg": quantize(gross), "tare_mg": quantize(self._tare_offset),
                "net_mg": quantize(gross - self._tare_offset),
                "stable": abs(drift) <= parameter("stable_drift_mg_per_min"),
                "drift_mg_per_min": round(drift, 4) + 0.0, "labware_id": self._labware_id}

    def _settle(self, elapse):
        duration = parameter("settling_s")
        self._running = True
        try:
            if elapse is None:
                self._time_us = self._measurement_end()
            else:
                elapse(duration)
        finally:
            self._running = False
        self._noise = Random(f"{self._seed}:{self._readings}").gauss(0.0, self._repeatability)
        self._readings += 1

    def _measurement_end(self):
        return self._time_us + round(parameter("settling_s") * 1_000_000)

    def open_draft_shield(self):
        require_action(self.inspect(), "open_draft_shield")
        self._draft_shield_open = True

    def close_draft_shield(self):
        require_action(self.inspect(), "close_draft_shield")
        self._draft_shield_open = False

    def load_labware(self, labware_id):
        require_action(self.inspect(), "load_labware")
        vial = self._containers.get(labware_id)
        if vial is None:
            _reject("CarrierMissing", "The requested vial is unavailable", "provide a vial ID from the scenario")
        self._check_capacity(self._physical_mass(vial, self._time_us))
        self._labware_id = labware_id

    def unload_labware(self):
        require_action(self.inspect(), "unload_labware")
        self._labware_id = None

    def set_antistatic(self, enabled):
        if type(enabled) is not bool:
            raise ValidationError("antistatic", "Antistatic must be boolean", "use true or false")
        require_action(self.inspect(), "set")
        self._antistatic = enabled

    def _weigh(self, action, elapse):
        require_action(self.inspect(), action)
        vial = self._pan()
        if vial is not None:
            self._check_capacity(self._physical_mass(vial, self._measurement_end()))
        self._settle(elapse)
        return vial

    def weigh(self, *, elapse=None):
        return self._display(self._weigh("weigh", elapse))

    def tare(self, *, elapse=None):
        vial = self._weigh("tare", elapse)
        self._tare_offset = self._indication(vial)[0]
        return self._display(vial)

    def weigh_transfer(self, source_id, mass_mg, *, elapse=None):
        validate_mass(mass_mg)
        require_action(self.inspect(), "weigh_transfer", source_id=source_id)
        source, target = self._containers.get(source_id), self._pan()
        if source is None:
            _reject("CarrierMissing", "The source vial is unavailable", "provide a vial ID from the scenario")
        if mass_mg > source.dry_mass_mg:
            _reject("CommandRejected", "The source cannot supply the requested mass", "request a smaller transfer")
        if target.dry_mass_mg and source.compound != target.compound:
            _reject("CommandRejected", "The receiver contains a different compound", "use an empty receiver")

        # 先构造完整候选状态。余量或超载拒单发生在任何耗时、噪声采样和记账之前。
        finish_us = self._measurement_end()
        finish_s = finish_us / 1_000_000
        spill = mass_mg * parameter("spill_fraction")
        gained = mass_mg - spill
        # 在交接时点先结清旧样品暴露，再从该时点开始累计接收样品的吸湿量。
        source_water = self._water_at(source, finish_s)
        collected_water = source_water * (gained / source.dry_mass_mg)
        remaining = replace(source, dry_mass_mg=source.dry_mass_mg - mass_mg, water_since_s=finish_s,
                            water_uptake_mg=source_water * ((source.dry_mass_mg - mass_mg) / source.dry_mass_mg))
        received = replace(target, dry_mass_mg=target.dry_mass_mg + gained, compound=source.compound,
                           water_uptake_mg=self._water_at(target, finish_s) + collected_water, water_since_s=finish_s)
        self._check_capacity(self._physical_mass(received, finish_us))
        self._settle(elapse)
        self._containers.update({source_id: remaining, self._labware_id: received})
        self._spill += spill
        reading = self._display(received)
        self._lineage.append({
            "op": "transfer", "time_s": finish_s, "source_id": source_id, "target_id": self._labware_id,
            "mass_mg": mass_mg, "received_dry_mass_mg": gained, "spill_waste_mg": spill, "reading": reading.copy(),
        })
        return reading

    def inject_fault(self, error_id):
        if error_id not in ("Overload", "CalibrationFailed", "WeighingFailed"):
            raise ValueError("Unknown balance fault")
        require_action(self.inspect(), "inject_fault")
        self._fault = error_id

    def recover(self):
        if self.inspect()["state"] != "faulted":
            _reject("CommandRejected", "The balance has no fault to clear", "recover only a faulted balance")
        self._fault = None

    def truth(self):
        vial = self._pan()
        gross, static, zero, _ = self._indication(vial)
        return {
            "time_s": self._time_us / 1_000_000, "fault": self._fault,
            "labware_id": self._labware_id, "draft_shield_open": self._draft_shield_open,
            "antistatic": self._antistatic, "state": self.inspect()["state"], "reading_count": self._readings,
            "gross_true_mg": gross, "tare_offset_true_mg": self._tare_offset,
            "net_true_mg": gross - self._tare_offset, "reading_noise_mg": self._noise,
            "true_dry_mass_mg": vial.dry_mass_mg if vial else 0.0,
            "tare_mass_mg": vial.tare_mass_mg if vial else 0.0,
            "water_uptake_mg": self._water(vial, self._time_us) if vial else 0.0,
            "static_bias_mg": vial.static_bias_mg if vial else 0.0, "static_force_mg": static,
            "zero_drift_mg": zero, "zero_drift_mg_per_min": self._zero_rate,
            "spill_waste_mg": self._spill,
            "containers": {
                key: {"material": item.material, "compound": item.compound, "tare_mass_mg": item.tare_mass_mg,
                      "true_dry_mass_mg": item.dry_mass_mg, "water_uptake_mg": self._water(item, self._time_us),
                      "static_bias_mg": item.static_bias_mg}
                for key, item in self._containers.items()
            },
            "lineage": [event | {"reading": event["reading"].copy()} for event in self._lineage],
        }
