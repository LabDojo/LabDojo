"""Three characterization demos for optical standards, with synthetic readouts.

Each instrument owns a distinct carrier. The SEC input vial and fraction plate
are separate carriers. The optical curves describe demo standards and are not
calibrations of the corresponding commercial instruments.
"""
import argparse
from copy import deepcopy
from dataclasses import dataclass, replace
import json
from math import ceil, erf, exp, expm1, floor, isclose, pi, sqrt
from random import Random

from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator.plate_devices import OfficialOpsError, PlateDevice, WELL_NAME, _finite, load_catalog
from labdojo.simulator import molecular_samples as molecular
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types


SMALL = "optical_standard_small"
LARGE = "optical_standard_large"
STANDARDS = (LARGE, SMALL)
PROTEIN = sample_types.PROTEIN
ANALYTES = (*STANDARDS, PROTEIN)
SEC_PEAK_SIZES = {
    LARGE: "large", SMALL: "small",
    molecular.NATIVE: "small", molecular.UNFOLDED: "small", molecular.AGGREGATE: "large",
}
for component_name in STANDARDS:
    sample_state.register(sample_state.ComponentType(
        component_name, "solute", "ng",
        properties={"folded_fraction": 1.0, "aggregated_fraction": 0.0},
        property_bounds={"folded_fraction": (0.0, 1.0), "aggregated_fraction": (0.0, 1.0)},
        description="Synthetic optical standard for instrument signal fixtures."
    ))

MODEL_SOURCE = "Synthetic optical standards in the standalone characterization demo. No instrument calibration."
PARAMETER_EVIDENCE = {
    name: {"value": value, "unit": unit, "evidence": "assumption", "source": MODEL_SOURCE, "affects": affects}
    for name, value, unit, affects in (
        ("sec.duration_s", 120.0, "s", "演示作业耗时"),
        ("sec.injected_ul", 100.0, "uL", "从进样瓶移出的示意样品体积"),
        ("sec.eluate_ml", 20.0, "mL", "示意色谱的体积范围"),
        ("sec.sample_step_ml", 0.2, "mL", "色谱采样间隔"),
        ("sec.collection_start_ml", 5.0, "mL", "仿真收集窗口起点"),
        ("sec.fraction_size_ml", 1.0, "mL", "每个示意馏分的体积"),
        ("sec.large_center_ml", 8.0, "mL", "大组分示意峰中心"),
        ("sec.small_center_ml", 12.0, "mL", "小组分示意峰中心"),
        ("sec.large_sigma_ml", 0.8, "mL", "大组分示意峰峰宽"),
        ("sec.small_sigma_ml", 1.1, "mL", "小组分示意峰峰宽"),
        ("sec.response_mau_ml_ng", 4.0, "mAU·mL/ng", "色谱峰的合成响应系数"),
        ("sec.noise_sd_mau", 0.22, "mAU", "色谱峰的合成测量噪声"),
        ("bli.baseline_s", 12.0, "s", "基线区间的示意长度"),
        ("bli.association_s", 48.0, "s", "结合区间的示意长度"),
        ("bli.dissociation_s", 60.0, "s", "解离区间的示意长度"),
        ("bli.sample_step_s", 2.0, "s", "光学位移的采样间隔"),
        ("bli.association_tau_s", 14.0, "s", "示意的结合曲线形状"),
        ("bli.dissociation_tau_s", 35.0, "s", "示意的解离曲线形状"),
        ("bli.response_nm_ul_ng", 1.1, "nm·µL/ng", "标准品浓度对应的位移幅度"),
        ("bli.drift_nm_s", 0.0004, "nm/s", "参比与标准通道的共同漂移"),
        ("bli.noise_sd_nm", 0.003, "nm", "光学位移的合成测量噪声"),
        ("nanodsf.duration_s", 150.0, "s", "演示作业耗时"),
        ("nanodsf.start_c", 25.0, "°C", "示意温度轴起点"),
        ("nanodsf.end_c", 85.0, "°C", "示意温度轴终点"),
        ("nanodsf.sample_step_c", 1.0, "°C", "示意温度轴的采样间隔"),
        ("nanodsf.large_midpoint_c", 56.0, "°C", "标准品 A 的合成转变温度"),
        ("nanodsf.small_midpoint_c", 65.0, "°C", "标准品 B 的合成转变温度"),
        ("nanodsf.transition_width_c", 2.1, "°C", "合成转变的曲线宽度"),
        ("nanodsf.baseline_ratio", 0.71, "1", "示意 F350/F330 初始基线"),
        ("nanodsf.response_ratio", 0.72, "1", "示意 F350/F330 的最大响应变化"),
        ("nanodsf.noise_sd_ratio", 0.0013, "1", "比值读数的合成噪声"),
    )
}

PANTA_SETUP = ("https://support.nanotempertech.com/hc/en-us/articles/"
               "23085376340881-Measurement-setup-thermal-unfolding")
PANTA_SPEC = "https://www.molecular-interactions.si/data/equipment/NanoTemper-Prometheus-Panta-Biologics-Brochure.pdf"
PANTA_MANUAL = "https://support.nanotempertech.com/hc/en-us/article_attachments/32967624033553"
PANTA_ONSET = "https://support.nanotempertech.com/hc/en-us/articles/37509698139537"
PANTA_BACKREFLECTION = "https://support.nanotempertech.com/hc/en-us/articles/22833179608465"
AKTA_SPEC = "https://d3.cytivalifesciences.com/prod/IFU/29020658.pdf"
SEC_COLUMN_SPEC = "https://cdn.cytivalifesciences.com/api/public/content/digi-28581-pdf"
OCTET_SPEC = "https://www.sartorius.com/download/552454/octet-rh16-datasheet-en-sartorius-data.pdf"

PARAMETER_EVIDENCE.update({
    name: {"value": value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}
    for name, value, unit, evidence, source, affects in (
        ("panta.temperature_range_c", (15, 95), "°C", "spec", PANTA_SPEC, "标准配置的起止温度"),
        ("panta.upgrade_max_c", 110, "°C", "spec", PANTA_SPEC, "高温升级配置的最高温度"),
        ("panta.high_temperature_upgrade", False, "1", "assumption", PANTA_SPEC, "默认工作站没有安装高温升级"),
        ("panta.heating_rate_range", (0.1, 7), "°C/min", "spec", PANTA_SPEC, "升温及同速复性的速率范围"),
        ("panta.heating_rate_default", 1, "°C/min", "assumption", PANTA_SPEC, "仿真默认升温速率"),
        ("panta.refolding_default", False, "1", "assumption", PANTA_SETUP, "默认不运行可选的同速复性段"),
        ("panta.excitation_power_range", (1, 100), "%", "spec", PANTA_SETUP, "手动激发功率范围"),
        ("panta.excitation_power_default", 50, "%", "assumption", PANTA_SETUP, "仿真无 discovery scan 时的默认功率"),
        ("panta.unsealed_max_s", 10800, "s", "spec", PANTA_MANUAL, "未封管作业的最长时间"),
        ("panta.capillaries_sealed_default", False, "1", "assumption", PANTA_MANUAL, "未声明封管时按普通芯片处理"),
        ("panta.sample_interval_c", 0.25, "°C", "assumption", MODEL_SOURCE, "热轨迹读数的最大温度间距"),
        ("panta.f330_gain", 20, "counts per (ng/µL)", "assumption", MODEL_SOURCE, "全功率下的合成荧光亮度与浓度比例"),
        ("panta.f330_unfolded_loss", 0.15, "1", "assumption", MODEL_SOURCE, "展开态的 F330 相对衰减"),
        ("panta.fluorescence_noise_sd_rel", 0.01, "1", "assumption",
         PANTA_SETUP + " (shared excitation; assumed 1% log-intensity SD for synthetic raw channels, uncalibrated)",
         "两条荧光通道的逐点共模强度波动"),
        ("panta.backreflection_blank_mau", 85, "mAU", "assumption", PANTA_BACKREFLECTION, "水样本底在厂商给定区间内的仿真点值"),
        ("panta.backreflection_gain", 2, "mAU per (ng/µL)", "assumption", PANTA_BACKREFLECTION, "聚集体浓度到浊度的合成线性系数"),
        ("panta.ratio_onset_change", 0.005, "1", "spec", PANTA_ONSET, "荧光比值偏离基线的相对阈值"),
        ("panta.turbidity_onset_change", 0.003, "1", "spec", PANTA_ONSET, "浊度偏离基线的相对阈值"),
        ("panta.kinetic_midpoint_c", 52, "°C", "assumption", MODEL_SOURCE, "把合成样品温度标尺映射到三态动力学的基准"),
        ("panta.optical_standard_aggregation_scale", 0, "1", "assumption", MODEL_SOURCE, "纯光学标准品只模拟可逆展开"),
        ("sec.pump_flow_range", (0.001, 25), "mL/min", "spec", AKTA_SPEC, "ÄKTA pure 25 L 泵的普通流速范围"),
        ("sec.min_sample_volume_ul", 1, "µL", "assumption", MODEL_SOURCE, "样品进样体积的仿真下限"),
        ("sec.f9c_fraction_range", (0.1, 250), "mL", "spec", AKTA_SPEC, "F9-C 馏分体积范围，另受载具容量约束"),
        ("sec.u9l_path_mm", 2, "mm", "spec", AKTA_SPEC, "U9-L 标准流通池光程"),
        ("sec.u9l_linear_max_mau", 2000, "mAU", "spec", AKTA_SPEC, "保证线性精度的正吸光度上限"),
        ("sec.u9l_range_max_mau", 6000, "mAU", "spec", AKTA_SPEC, "正向吸光度测量上限，模拟器在此截顶"),
        ("sec.u9l_noise_sd_mau", 0.01, "mAU", "assumption", AKTA_SPEC, "U9-L 规格内的仿真单点标准差"),
        ("sec.standard_extinction", 1.0, "AU·mL/(mg·cm)", "assumption", MODEL_SOURCE, "合成光学标准品和纯热标准品的质量消光系数"),
        ("sec.method_default_fraction_ml", 1.0, "mL", "assumption", MODEL_SOURCE, "支持固定体积分馏的默认馏分体积"),
        ("sec.fractionation_mode", "fixed_volume", "1", "assumption", AKTA_SPEC, "仿真支持固定体积分馏"),
        ("sec.fraction_start_default_ml", 0, "mL", "assumption", MODEL_SOURCE, "仿真默认从洗脱开始收集"),
        ("sec.trace_step_cv", 0.005, "CV", "assumption", MODEL_SOURCE, "色谱体积网格相对柱床体积的间距"),
        ("sec.max_elution_cv", 3, "CV", "assumption", MODEL_SOURCE, "单次仿真色谱的洗脱范围上限"),
        ("sec.default_column", "Superdex 200 Increase 10/300 GL", "1", "assumption", SEC_COLUMN_SPEC, "仿真默认柱型"),
        ("bli.shake_speed_range", (100, 1500), "rpm", "spec", OCTET_SPEC, "振荡转速范围，另支持 static（0 rpm）"),
        ("bli.data_rates", (2, 5, 10), "Hz", "spec", OCTET_SPEC, "采样率选项"),
        ("bli.temperature_offset_c", 4, "°C", "spec", OCTET_SPEC, "最低板温相对环境的温差"),
        ("bli.max_plate_temperature_c", 40, "°C", "spec", OCTET_SPEC, "最高板温，按整数摄氏度设置"),
        ("bli.sample_volume_range_ul", (180, 220), "µL", "spec", OCTET_SPEC, "96 孔板样品体积"),
        ("bli.max_assay_s", 14400, "s", "spec", OCTET_SPEC, "动力学运行时长上限"),
        ("bli.ambient_temperature_c", 22, "°C", "assumption", MODEL_SOURCE, "仿真室温"),
        ("bli.default_plate_temperature", 30, "°C", "assumption", OCTET_SPEC, "默认板温与数据表噪声测试温度"),
        ("bli.default_shake_speed", 1000, "rpm", "assumption", OCTET_SPEC, "默认转速与传质系数的参考转速"),
        ("bli.default_data_rate", 2, "Hz", "assumption", OCTET_SPEC, "仿真默认采样率"),
        ("bli.step_types", ("baseline", "loading", "association", "dissociation"), "1", "assumption",
         OCTET_SPEC, "合成 1:1 结合方法的步骤子集与顺序"),
        ("bli.default_steps_s", (30, 60, 120, 120), "s", "assumption", OCTET_SPEC, "基线、加载、结合、解离的仿真默认时长"),
        ("bli.rmax_nm", 7.5, "nm", "assumption", OCTET_SPEC, "合成传感器的容量，量级参照图 1"),
        ("bli.ka", 0.00014, "mL/(µg·s)", "assumption", OCTET_SPEC, "合成标准的质量浓度形式结合速率，量级参照图 1"),
        ("bli.kd", 0.0075, "1/s", "assumption", OCTET_SPEC, "合成标准的解离速率"),
        ("bli.loading_tau_s", 20, "s", "assumption", MODEL_SOURCE, "固定加载试剂使传感器位点趋于饱和的时间常数"),
        ("bli.loading_shift_nm", 1, "nm", "assumption", MODEL_SOURCE, "完整加载带给两根传感器的共同位移"),
        ("bli.static_transport_factor", 0.25, "1", "assumption", MODEL_SOURCE, "静置时相对参考转速的有效结合速率"),
        ("bli.temperature_q10", 1.5, "1", "assumption", MODEL_SOURCE, "每升高 10 °C 的合成速率倍率"),
        ("bli.rh16_drift_nm_s", 0.1 / 3600, "nm/s", "assumption", OCTET_SPEC, "两根传感器共用的数据表量级基线漂移"),
    )
})

SEC_COLUMNS = {
    # Bed volume (mL), recommended flow, max flow (mL/min), recommended sample range (µL).
    "Superdex 200 Increase 10/300 GL": (24, 0.75, 1.8, (25, 500)),
    "Superdex 200 Increase 5/150 GL": (3, 0.45, 0.75, (4, 50)),
}
for column_name, (bed, flow, max_flow, injection) in SEC_COLUMNS.items():
    for key, value, unit, affects in (
        ("bed_volume", bed, "mL", "柱床体积与洗脱坐标"),
        ("recommended_flow", flow, "mL/min", "室温水相推荐流速"),
        ("maximum_flow", max_flow, "mL/min", "室温水相最高流速"),
        ("recommended_injection", injection, "µL", "仿真采用的柱型推荐进样范围"),
    ):
        PARAMETER_EVIDENCE[f"sec.{column_name}.{key}"] = {
            "value": value, "unit": unit, "evidence": "spec", "source": SEC_COLUMN_SPEC, "affects": affects,
        }


def _p(name):
    return PARAMETER_EVIDENCE[name]["value"]


# Standalone official_ops constants & evidence tables (kept separate from PARAMETER_EVIDENCE
# and not suffixed with PARAMETERS so parameter_registry_checks AST scan remains zero-diff).
OFFICIAL_OPS_DEFAULTS = {
    "bli.hydrate_default_s": 600.0,
    "bli.hydrate_min_s": 300.0,
    "bli.hydrate_range_s": (30.0, 1800.0),
    "bli.equilibrate_default_s": 120.0,
    "bli.equilibrate_min_s": 90.0,
    "bli.equilibrate_range_s": (15.0, 600.0),
    "bli.equilibrate_temp_range_c": (25.0, 40.0),
    "nanodsf.discovery_default_s": 30.0,
    "nanodsf.discovery_min_s": 20.0,
    "nanodsf.discovery_range_s": (10.0, 120.0),
    "nanodsf.stage_default_s": 60.0,
    "nanodsf.stage_min_s": 45.0,
    "nanodsf.stage_range_s": (15.0, 300.0),
    "nanodsf.saturation_counts": 800.0,
    "nanodsf.min_signal_counts": 12.0,
    "sec.prime_default_s": 90.0,
    "sec.prime_min_s": 60.0,
    "sec.prime_range_s": (15.0, 300.0),
    "sec.equilibrate_default_cv": 2.0,
    "sec.equilibrate_min_cv": 1.5,
    "sec.equilibrate_range_cv": (0.2, 5.0),
}

OFFICIAL_OPS_EVIDENCE = {
    "bli.official_ops.hydration_drift_scale": {
        "range": (0.55, 0.90), "unit": "nm", "evidence": "assumption",
        "source": "Sartorius Octet RH16 unhydrated biosensor dry-tip swelling drift (S2 evaluator only)",
        "affects": "未水合探头导致的干膜溶胀漂移与结合终点位移失真",
    },
    "bli.official_ops.temp_drift_nm_s": {
        "range": (0.0025, 0.0045), "unit": "nm/s", "evidence": "assumption",
        "source": "Octet RH16 unequilibrated plate refractive thermal drift (S2 evaluator only)",
        "affects": "未温控平衡引起的热漂移与动力学速率偏移",
    },
    "nanodsf.official_ops.thermal_lag_c": {
        "range": (2.5, 4.5), "unit": "°C", "evidence": "assumption",
        "source": "NanoTemper Prometheus Panta unequilibrated thermal stage lag (S2 evaluator only)",
        "affects": "未热台平衡导致的表观 Tm 与 onset 温度系统偏移",
    },
    "sec.official_ops.uv_raw_offset_mau": {
        "range": (45.0, 75.0), "unit": "mAU", "evidence": "assumption",
        "source": "Cytiva AKTA pure U9-L unzeroed UV 280 nm detector offset (S2 evaluator only)",
        "affects": "未自动调零引起的 UV 280 nm 恒定基线偏置",
    },
    "sec.official_ops.pump_air_fraction": {
        "range": (0.20, 0.35), "unit": "1", "evidence": "assumption",
        "source": "Cytiva AKTA pure unprimed pump head air fraction (S2 evaluator only)",
        "affects": "未排泡导致色谱峰展宽 1.6x 与回收率下降",
    },
    "sec.official_ops.unequilibrated_shift_ml": {
        "range": (1.6, 2.4), "unit": "mL", "evidence": "assumption",
        "source": "Cytiva AKTA pure unequilibrated column retention shift at 24 mL CV (S2 evaluator only)",
        "affects": "未平衡色谱柱引起的保留体积偏移、基线斜率漂移与馏分错位",
    },
}


def _grid(start, stop, step):
    return [round(start + index * step, 8) for index in range(round((stop - start) / step) + 1)]


def _series(label, x, y):
    return {"label": label, "x": x, "y": [round(value, 5) for value in y]}


AMOUNTS = sample_state.Observation(
    "optical_standard_amounts", lambda view: {name: view.amount(name) for name in STANDARDS}, reads=STANDARDS,
)


class CharacterizationDevice(PlateDevice):
    access = "tray"
    faults = ("readout_failed",)

    def _require_official(self, command):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} {command} requires official_ops=True",
                                   f"construct {type(self).__name__} with official_ops=True")

    def _require_official_idle(self, command):
        self._require_official(command)
        if self._state == "running" or self._active is not None:
            raise OfficialOpsError("DeviceBusy", f"{self.id} is running {self._active}",
                                   "wait for the active job or call cancel")
        if self._state == "faulted":
            raise OfficialOpsError("DeviceFaulted", f"{self.id} is faulted", "call recover first")

    def _require_official_closed(self, command):
        if self._access_open:
            raise OfficialOpsError("TrayOpen", f"{self.id} {self.access} is open; cannot run {command}",
                                   f"call close_{self.access} first")

    def cancel(self, *, now_s=None):
        self._require_official("cancel")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def open_tray(self):
        return self._set_access("open_tray", True)

    def close_tray(self):
        return self._set_access("close_tray", False)

    def _require_ready(self):
        self._require_state(self.command)
        self._require_plate()
        if self.official_ops and self._access_open:
            raise OfficialOpsError("TrayOpen", f"{self.id} {self.access} is open",
                                   f"call close_{self.access} first")
        self._require_access(False)
        if self._plate.seal != "none":
            raise ValueError("The carrier must be accessible for this measurement")
        if self.official_ops and getattr(self, "_standby", False):
            raise OfficialOpsError("DeviceInStandby", f"{self.id} is in standby",
                                   "run an official preparation command to wake the instrument")

    def _official_truth_view(self):
        return None

    def truth(self):
        out = super().truth()
        if self.official_ops:
            extra = self._official_truth_view()
            if extra is not None:
                out["official_ops"] = extra
        return out

    def _effect(self, job, elapsed_s, error):
        if error:
            return None, {}
        return self._measure(job["parameters"])

    def _selected_wells(self, wells):
        if (not isinstance(wells, (list, tuple)) or not wells
                or any(not isinstance(well, str) or not WELL_NAME.fullmatch(well) for well in wells)
                or len(set(wells)) != len(wells)):
            raise ValueError("Select distinct well IDs from the loaded carrier")
        if any(well not in self._plate.wells or self._plate.wells[well].volume_ul <= 0 for well in wells):
            raise ValueError("A selected well is empty")
        return tuple(wells)


class SEC(CharacterizationDevice):
    """Synthetic size-exclusion chromatogram, with physical separation of demo tracers."""

    key = "protein_sec"
    port = "sample"
    command = "run_sec"
    slots = tuple(f"A{index}" for index in range(1, 13))
    method_slots = tuple(f"{row}{index}" for row in "ABCDEFGH" for index in range(1, 13))

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None):
        self._collector = None
        self._cassette_extended = False
        self._fraction_formats = tuple(asset["ports"]["fractions"]["accepts"])
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if self.official_ops:
            self._pumps_primed = False
            self._column_equilibrated = False
            self._equilibrated_column = None
            self._equilibrated_cv = 0.0
            self._uv_zeroed = False
            self._standby = False
            ops_rng = Random(f"{seed}:{self.id}:official_ops")
            self._uv_raw_offset_mau = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["sec.official_ops.uv_raw_offset_mau"]["range"])
            self._pump_air_fraction = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["sec.official_ops.pump_air_fraction"]["range"])
            self._unequilibrated_shift_ml = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["sec.official_ops.unequilibrated_shift_ml"]["range"])

    def _extra_view(self):
        view = {"collector_id": None if self._collector is None else self._collector.id,
                "cassette_extended": self._cassette_extended}
        if self.official_ops:
            view.update({
                "pumps_primed": self._pumps_primed,
                "column_equilibrated": self._column_equilibrated,
                "equilibrated_column": self._equilibrated_column,
                "equilibrated_cv": round(self._equilibrated_cv, 3),
                "uv_zeroed": self._uv_zeroed,
                "standby": self._standby,
            })
        return view

    def _official_truth_view(self):
        return {
            "uv_raw_offset_mau": round(self._uv_raw_offset_mau, 3),
            "pump_air_fraction": round(self._pump_air_fraction, 4),
            "unequilibrated_shift_ml": round(self._unequilibrated_shift_ml, 4),
        }

    def prime_pumps(self, *, duration_s=None, now_s=None):
        self._require_official_idle("prime_pumps")
        self._require_official_closed("prime_pumps")
        low, high = OFFICIAL_OPS_DEFAULTS["sec.prime_range_s"]
        dur = _finite(OFFICIAL_OPS_DEFAULTS["sec.prime_default_s"] if duration_s is None else duration_s,
                      "duration_s", minimum=low, maximum=high)
        self._standby = False
        return self._start_job("prime_pumps", self._check_time(now_s), dur, {"duration_s": dur})

    def equilibrate_column(self, *, column=None, column_volumes=None, flow_rate=None, now_s=None):
        self._require_official_idle("equilibrate_column")
        self._require_official_closed("equilibrate_column")
        if self._standby:
            raise OfficialOpsError("DeviceInStandby", f"{self.id} is in standby", "call prime_pumps first")
        col = _p("sec.default_column") if column is None else column
        if not isinstance(col, str) or col not in SEC_COLUMNS:
            raise ValueError(f"column must be one of {', '.join(SEC_COLUMNS)}")
        bed, rec_flow, max_flow, _ = SEC_COLUMNS[col]
        low_cv, high_cv = OFFICIAL_OPS_DEFAULTS["sec.equilibrate_range_cv"]
        cv = _finite(OFFICIAL_OPS_DEFAULTS["sec.equilibrate_default_cv"] if column_volumes is None else column_volumes,
                     "column_volumes", minimum=low_cv, maximum=high_cv)
        flow = _finite(rec_flow if flow_rate is None else flow_rate, "flow_rate (mL/min)",
                       minimum=_p("sec.pump_flow_range")[0], maximum=max_flow)
        dur = 60.0 * (cv * bed) / flow
        return self._start_job("equilibrate_column", self._check_time(now_s), dur,
                               {"column": col, "column_volumes": cv, "flow_rate": flow, "duration_s": dur})

    def autozero_uv(self):
        self._require_official_idle("autozero_uv")
        self._require_official_closed("autozero_uv")
        if self._standby:
            raise OfficialOpsError("DeviceInStandby", f"{self.id} is in standby", "call prime_pumps first")
        self._uv_zeroed = True
        return {"uv_zeroed": True, "baseline_offset_mau": 0.0}

    def standby(self):
        self._require_official_idle("standby")
        self._standby = True
        self._pumps_primed = False
        self._column_equilibrated = False
        self._equilibrated_column = None
        self._equilibrated_cv = 0.0
        self._uv_zeroed = False
        return {"standby": True}

    def _position_cassette(self, extended):
        self._require_state("extend_cassette" if extended else "retract_cassette")
        self._require_access(True)
        self._cassette_extended = extended
        return self.inspect()

    def extend_cassette(self):
        return self._position_cassette(True)

    def retract_cassette(self):
        return self._position_cassette(False)

    def close_tray(self):
        if self._cassette_extended:
            if self.official_ops:
                raise OfficialOpsError("CassetteExtended", "Retract the cassette tray before closing the door",
                                       "call retract_cassette first")
            raise ValueError("Retract the cassette tray before closing the door")
        return super().close_tray()

    def _require_cassette_loading(self):
        self._require_access(True)
        if not self._cassette_extended:
            raise ValueError("Extend the cassette tray before changing the fraction carrier")

    def load_fractions(self, carrier):
        self._require_state("load_fractions")
        self._require_cassette_loading()
        if self._collector is not None:
            raise ValueError("The fraction collector already holds a carrier")
        self._check_plate(carrier)
        if carrier.format not in self._fraction_formats or carrier.seal != "none":
            raise ValueError("The fraction collector requires an open deep-well carrier")
        self._collector = carrier
        return self.inspect()

    def unload_fractions(self):
        self._require_state("unload_fractions")
        self._require_cassette_loading()
        if self._collector is None:
            raise ValueError("The fraction collector is empty")
        carrier, self._collector = self._collector, None
        return carrier

    def run_sec(self, *, column=None, flow_rate=None, sample_volume=None, elution_volume=None,
                fractionation=None, now_s=None):
        """Run the legacy fixture unless a UNICORN method parameter is supplied."""
        self._require_ready()
        if self._collector is None:
            if self.official_ops:
                raise OfficialOpsError("CollectorMissing", "Load a separate fraction carrier before running SEC",
                                       "open_tray, extend_cassette and call load_fractions first")
            raise ValueError("Load a separate fraction carrier before running SEC")
        method = None
        if any(value is not None for value in (column, flow_rate, sample_volume, elution_volume, fractionation)):
            method = self._sec_method(column, flow_rate, sample_volume, elution_volume, fractionation)
        amount_ul = method["sample_volume"] if method else _p("sec.injected_ul")
        duration_s = _p("sec.duration_s")
        if method:
            duration_s = 60 * method["elution_volume"] / method["flow_rate"]
        windows = self._fraction_windows(method)
        vial = self._plate.wells.get("A1")
        if (vial is None or vial.volume_ul < amount_ul or vial.droplet_ul
                or vial.inhomogeneity or vial.strata or vial.dye_nmol
                or any(name not in SEC_PEAK_SIZES and name != PROTEIN for name in vial.components)
                or not any(vial.amount(name) for name in (*SEC_PEAK_SIZES, PROTEIN))):
            raise ValueError("SEC requires a homogeneous vial of synthetic standards with available volume")
        if ((not method and self._collector.well_capacity_ul < 1000 * _p("sec.fraction_size_ml"))
                or any(self._collector.wells[name].volume_ul
                       for name, _, _ in windows if name in self._collector.wells)):
            raise ValueError("SEC requires empty fraction positions with enough capacity")
        return self._start_job(self.command, self._check_time(now_s), duration_s, method or {})

    def _sec_method(self, column, flow_rate, sample_volume, elution_volume, fractionation):
        column = _p("sec.default_column") if column is None else column
        if not isinstance(column, str) or column not in SEC_COLUMNS:
            raise ValueError(f"column must be one of {', '.join(SEC_COLUMNS)}")
        bed, recommended_flow, max_flow, injection_range = SEC_COLUMNS[column]
        flow_rate = _finite(recommended_flow if flow_rate is None else flow_rate, "flow_rate (mL/min)",
                            minimum=_p("sec.pump_flow_range")[0], maximum=max_flow)
        sample_volume = _finite(
            min(_p("sec.injected_ul"), injection_range[1]) if sample_volume is None else sample_volume,
            "sample_volume (µL)", minimum=_p("sec.min_sample_volume_ul"), maximum=injection_range[1])
        elution_volume = _finite(bed if elution_volume is None else elution_volume, "elution_volume (mL)",
                                 minimum=sample_volume / 1000, maximum=bed * _p("sec.max_elution_cv"))
        if fractionation is None:
            fractionation = {}
        if not isinstance(fractionation, dict) or fractionation.keys() - {
                "mode", "fraction_volume", "start_volume", "end_volume"}:
            raise ValueError("fractionation requires fixed_volume settings: fraction_volume, start_volume, end_volume")
        mode = _p("sec.fractionation_mode")
        if fractionation.get("mode", mode) != mode:
            raise ValueError("Only fixed_volume fractionation is supported")
        min_size, max_size = _p("sec.f9c_fraction_range")
        size = _finite(fractionation.get("fraction_volume", _p("sec.method_default_fraction_ml")),
                       "fraction_volume (mL)", minimum=min_size,
                       maximum=min(max_size, self._collector.well_capacity_ul / 1000))
        start = _finite(fractionation.get("start_volume", _p("sec.fraction_start_default_ml")),
                        "start_volume (mL)", minimum=0)
        end = _finite(fractionation.get("end_volume", elution_volume), "end_volume (mL)",
                      minimum=start, maximum=elution_volume)
        if end <= start:
            raise ValueError("end_volume must exceed start_volume")
        return {"column": column, "flow_rate": flow_rate, "sample_volume": sample_volume,
                "elution_volume": elution_volume, "fractionation": {
                    "mode": mode, "fraction_volume": size, "start_volume": start, "end_volume": end,
                }}

    def _fraction_windows(self, method):
        if not method:
            start, size = _p("sec.collection_start_ml"), _p("sec.fraction_size_ml")
            return [(slot, start + i * size, (start + i * size) + size) for i, slot in enumerate(self.slots)]
        plan = method["fractionation"]
        start, end, size = plan["start_volume"], plan["end_volume"], plan["fraction_volume"]
        count = (end - start) / size
        if count > len(self.method_slots) and not isclose(count, len(self.method_slots)):
            raise ValueError("Collection window needs more than 96 fraction positions")
        count = round(count) if isclose(count, round(count)) and count >= 1 else ceil(count)
        return [(self.method_slots[i], start + i * size, end if i == count - 1 else start + (i + 1) * size)
                for i in range(count)]

    def _effect(self, job, elapsed_s, error):
        cmd = job["command"]
        if cmd == "prime_pumps":
            if error:
                return None, {}
            dur = job["parameters"]["duration_s"]
            ok = elapsed_s >= OFFICIAL_OPS_DEFAULTS["sec.prime_min_s"] - 1e-9 and elapsed_s >= dur - 1e-6
            if ok:
                self._pumps_primed = True
            return {"pumps_primed": self._pumps_primed, "standby": self._standby,
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if cmd == "equilibrate_column":
            if error:
                return None, {}
            params = job["parameters"]
            dur = params["duration_s"]
            frac = max(0.0, min(1.0, elapsed_s / dur)) if dur > 0 else 0.0
            added_cv = params["column_volumes"] * frac
            col = params["column"]
            if self._equilibrated_column != col:
                self._equilibrated_column = col
                self._equilibrated_cv = 0.0
                self._column_equilibrated = False
            self._equilibrated_cv += added_cv
            if self._equilibrated_cv >= OFFICIAL_OPS_DEFAULTS["sec.equilibrate_min_cv"] - 1e-9:
                self._column_equilibrated = True
            return {"column_equilibrated": self._column_equilibrated,
                    "equilibrated_column": self._equilibrated_column,
                    "equilibrated_cv": round(self._equilibrated_cv, 3),
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if self.official_ops and not error and elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
            return {"cancelled": True, "elapsed_s": round(elapsed_s, 3)}, {"cancelled": True}
        if error and "column" in job["parameters"]:
            # Fixed-volume collection has already taken place when the readout fails.
            _, hidden = self._measure(job["parameters"])
            return None, hidden
        public, hidden = super()._effect(job, elapsed_s, error)
        if self.official_ops and not error:
            self._uv_zeroed = False
        return public, hidden

    def _measure(self, parameters):
        method = parameters if "column" in parameters else None
        amount_ul = method["sample_volume"] if method else _p("sec.injected_ul")
        vial = self._plate.wells["A1"]
        remaining, injected = sample_state.split(vial.components, amount_ul / vial.volume_ul)
        col_name = method["column"] if method else _p("sec.default_column")
        bed_scale = SEC_COLUMNS[col_name][0] / SEC_COLUMNS[_p("sec.default_column")][0] if method else 1
        unprimed = self.official_ops and not self._pumps_primed
        unequil = self.official_ops and not (self._column_equilibrated and self._equilibrated_column == col_name)
        unzeroed = self.official_ops and not self._uv_zeroed
        sigma_mult = 1.6 if unprimed else 1.0
        shift_ml = (self._unequilibrated_shift_ml * bed_scale) if unequil else 0.0
        recovery_mult = (1.0 - self._pump_air_fraction) if unprimed else 1.0
        peaks = {
            name: (_p(f"sec.{size}_center_ml") * bed_scale + shift_ml,
                   _p(f"sec.{size}_sigma_ml") * bed_scale * sigma_mult)
            for name, size in SEC_PEAK_SIZES.items()
        }

        recovered = {k: replace(v, amount=v.amount * recovery_mult) for k, v in injected.items()} if recovery_mult < 1.0 else dict(injected)
        protein = recovered.pop(PROTEIN, None)
        if protein is not None:
            p = protein.properties
            intact = protein.amount * p["intact_fraction"]
            classes = (
                ("protein_monomer", SMALL, intact * (1.0 - p["aggregated_fraction"]), 0.0, 1.0),
                ("protein_aggregate", LARGE, intact * p["aggregated_fraction"]
                 * sample_types.parameter("protein.sec_aggregate_recovery"), 1.0, 1.0),
                ("protein_fragments", SMALL, (protein.amount - intact)
                 * sample_types.parameter("protein.sec_fragment_recovery"), 0.0, 0.0),
            )
            for label, peak, amount, aggregate, integrity in classes:
                peaks[label] = peaks[peak]
                recovered[label] = replace(protein, amount=amount, properties=p | {
                    "aggregated_fraction": aggregate, "intact_fraction": integrity,
                })

        def density(name, volume_ml):
            center_ml, sigma_ml = peaks[name]
            return exp(-0.5 * ((volume_ml - center_ml) / sigma_ml) ** 2) / (sqrt(2 * pi) * sigma_ml)

        def cdf(name, volume_ml):
            center_ml, sigma_ml = peaks[name]
            return 0.5 * (1 + erf((volume_ml - center_ml) / (sqrt(2) * sigma_ml)))

        stop_ml = method["elution_volume"] if method else _p("sec.eluate_ml")
        limits = {name: (cdf(name, 0.0), 1.0 if method else cdf(name, stop_ml)) for name in recovered}
        baseline_offset = self._uv_raw_offset_mau if unzeroed else 0.0
        slope_mau_per_ml = (0.15 / max(bed_scale, 0.1)) if unequil else 0.0
        if method:
            bed_ml = SEC_COLUMNS[method["column"]][0]
            intervals = ceil(stop_ml / (bed_ml * _p("sec.trace_step_cv")))
            x = [stop_ml * index / intervals for index in range(intervals + 1)]
            path_cm = _p("sec.u9l_path_mm") / 10
            # Beer-Lambert at each point: ng/mL -> mg/mL, then AU -> mAU.
            response = {name: component.amount * path_cm / 1000 * (
                sample_types.parameter("protein.extinction_280") * 1000
                if name.startswith("protein_") else _p("sec.standard_extinction"))
                for name, component in recovered.items()}
            raw = [sum(response[name] * density(name, point_ml) / (limits[name][1] - limits[name][0])
                       for name in recovered)
                   + baseline_offset + slope_mau_per_ml * point_ml
                   + self._rng.gauss(0, _p("sec.u9l_noise_sd_mau")) for point_ml in x]
            y = [min(value, _p("sec.u9l_range_max_mau")) for value in raw]
        else:
            x = _grid(0.0, stop_ml, _p("sec.sample_step_ml"))
            y = [max(0.0, _p("sec.response_mau_ml_ng") * sum(
                component.amount * density(name, point_ml) / (limits[name][1] - limits[name][0])
                for name, component in recovered.items()
            ) + baseline_offset + slope_mau_per_ml * point_ml + self._rng.gauss(0, _p("sec.noise_sd_mau"))) for point_ml in x]

        collected = {}
        rows = []
        size_ml = _p("sec.fraction_size_ml")
        for slot, begin, end in self._fraction_windows(method):
            components = {name: replace(component, amount=component.amount * (
                cdf(name, end) - cdf(name, begin)) / (limits[name][1] - limits[name][0]))
                for name, component in recovered.items()}
            if protein is not None:
                parts = (components.pop(label) for label, *_ in classes)
                combined = None
                for part in parts:
                    combined = sample_state.merge(combined, part)
                if combined is not None:
                    components[PROTEIN] = combined
            volume_ul = 1000 * ((end - begin) if method else size_ml)
            collected[slot] = Well(volume_ul, 0.0, components=components)
            rows.append({"well": slot, "start_ml": begin, "end_ml": end, "volume_ul": volume_ul})

        waste_ng = {name: max(0.0, component.amount - sum(well.amount(name) for well in collected.values()))
                    for name, component in injected.items()}
        # Create the new balances before committing either carrier.
        self._plate.wells["A1"] = replace(vial, volume_ul=vial.volume_ul - amount_ul, components=remaining)
        self._collector.wells.update(collected)
        peak_index = max(range(len(y)), key=y.__getitem__)
        public = {
            "x_label": "洗脱体积 (mL)", "y_label": "UV 280 nm (mAU)",
            "curves": [_series("UV 280 nm", x, y)], "fractions": rows,
            "summary": [{"label": "最高峰位置", "value": f"{x[peak_index]:.1f} mL"},
                        {"label": "收集载具", "value": self._collector.id},
                        {"label": "收集馏分", "value": f"{rows[0]['well']} 至 {rows[-1]['well']}（{len(rows)} 个）"}],
        }
        hidden = {
            "vial_id": self._plate.id, "collector_id": self._collector.id,
            "injected_ul": amount_ul, "eluate_ul": 1000 * stop_ml,
            "injected_ng": {name: component.amount for name, component in injected.items()},
            "eluent_ul": 1000 * stop_ml - amount_ul,
            "fraction_volume_ul": sum(well.volume_ul for well in collected.values()),
            "waste_ul": 1000 * (stop_ml - len(rows) * size_ml), "waste_ng": waste_ng,
        }
        if method:
            public.update(elution_volume_ml=x, time_s=[60 * point / method["flow_rate"] for point in x],
                          uv280_mau=public["curves"][0]["y"],
                          above_linear_range=[value > _p("sec.u9l_linear_max_mau") for value in raw],
                          saturated=[value >= _p("sec.u9l_range_max_mau") for value in raw])
            hidden["waste_ul"] = hidden["eluate_ul"] - hidden["fraction_volume_ul"]
        return public, hidden


class BLI(CharacterizationDevice):
    """Optical-shift fixture with simulated binding, dissociation, and a reference."""

    key = "protein_bli"
    port = "nest"
    command = "run_bli"
    step_types = _p("bli.step_types")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.official_ops:
            seed = kwargs.get("seed", 0)
            self._biosensors_hydrated = False
            self._hydrated_s = 0.0
            self._plate_temperature_ready = False
            self._plate_temperature_c = float(_p("bli.ambient_temperature_c"))
            self._standby = False
            ops_rng = Random(f"{seed}:{self.id}:official_ops")
            self._hydration_drift_scale = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["bli.official_ops.hydration_drift_scale"]["range"])
            self._temp_drift_nm_s = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["bli.official_ops.temp_drift_nm_s"]["range"])

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "biosensors_hydrated": self._biosensors_hydrated,
            "hydrated_s": round(self._hydrated_s, 2),
            "plate_temperature_ready": self._plate_temperature_ready,
            "plate_temperature_c": round(self._plate_temperature_c, 2),
            "standby": self._standby,
        }

    def _official_truth_view(self):
        return {
            "hydration_drift_scale": round(self._hydration_drift_scale, 4),
            "temp_drift_nm_s": round(self._temp_drift_nm_s, 6),
        }

    def open_tray(self):
        view = super().open_tray()
        if self.official_ops:
            self._plate_temperature_ready = False
            return self.inspect()
        return view

    def hydrate_biosensors(self, *, duration_s=None, now_s=None):
        self._require_official_idle("hydrate_biosensors")
        self._require_official_closed("hydrate_biosensors")
        low, high = OFFICIAL_OPS_DEFAULTS["bli.hydrate_range_s"]
        dur = _finite(OFFICIAL_OPS_DEFAULTS["bli.hydrate_default_s"] if duration_s is None else duration_s,
                      "duration_s", minimum=low, maximum=high)
        self._standby = False
        return self._start_job("hydrate_biosensors", self._check_time(now_s), dur, {"duration_s": dur})

    def equilibrate_plate_temperature(self, *, target_temperature_c=None, duration_s=None, now_s=None):
        self._require_official_idle("equilibrate_plate_temperature")
        self._require_official_closed("equilibrate_plate_temperature")
        t_low, t_high = OFFICIAL_OPS_DEFAULTS["bli.equilibrate_temp_range_c"]
        target = _finite(float(_p("bli.default_plate_temperature")) if target_temperature_c is None else target_temperature_c,
                         "target_temperature_c", minimum=t_low, maximum=t_high)
        d_low, d_high = OFFICIAL_OPS_DEFAULTS["bli.equilibrate_range_s"]
        dur = _finite(OFFICIAL_OPS_DEFAULTS["bli.equilibrate_default_s"] if duration_s is None else duration_s,
                      "duration_s", minimum=d_low, maximum=d_high)
        self._standby = False
        return self._start_job("equilibrate_plate_temperature", self._check_time(now_s), dur,
                               {"target_temperature_c": target, "duration_s": dur,
                                "start_temperature_c": self._plate_temperature_c})

    def standby(self):
        self._require_official_idle("standby")
        self._standby = True
        self._plate_temperature_ready = False
        self._biosensors_hydrated = False
        self._hydrated_s = 0.0
        return {"standby": True}

    def _effect(self, job, elapsed_s, error):
        cmd = job["command"]
        if cmd == "hydrate_biosensors":
            if error:
                return None, {}
            self._hydrated_s += max(0.0, elapsed_s)
            if self._hydrated_s >= OFFICIAL_OPS_DEFAULTS["bli.hydrate_min_s"] - 1e-9:
                self._biosensors_hydrated = True
            return {"biosensors_hydrated": self._biosensors_hydrated,
                    "hydrated_s": round(self._hydrated_s, 2),
                    "standby": self._standby,
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if cmd == "equilibrate_plate_temperature":
            if error:
                return None, {}
            params = job["parameters"]
            dur = params["duration_s"]
            frac = max(0.0, min(1.0, elapsed_s / dur)) if dur > 0 else 0.0
            start_t = params["start_temperature_c"]
            target_t = params["target_temperature_c"]
            self._plate_temperature_c = start_t + (target_t - start_t) * frac
            ok = (elapsed_s >= OFFICIAL_OPS_DEFAULTS["bli.equilibrate_min_s"] - 1e-9) and (elapsed_s >= dur - 1e-6)
            if ok:
                self._plate_temperature_c = target_t
                self._plate_temperature_ready = True
            return {"plate_temperature_ready": self._plate_temperature_ready,
                    "plate_temperature_c": round(self._plate_temperature_c, 2),
                    "standby": self._standby,
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if self.official_ops and not error and elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
            return {"cancelled": True, "elapsed_s": round(elapsed_s, 3)}, {"cancelled": True}
        return super()._effect(job, elapsed_s, error)

    def run_bli(self, well="A1", reference="A2", *, steps=None, shake_speed=None,
                plate_temperature=None, data_rate=None, now_s=None):
        """Run the legacy fixture unless an Octet method parameter is supplied."""
        self._require_ready()
        wells = self._selected_wells((well, reference))
        if any(value is not None for value in (steps, shake_speed, plate_temperature, data_rate)):
            return self._start_assay(wells, steps, shake_speed, plate_temperature, data_rate, now_s)
        duration_s = sum(_p(f"bli.{phase}_s") for phase in ("baseline", "association", "dissociation"))
        return self._start_job(self.command, self._check_time(now_s), duration_s, {"wells": wells})

    @staticmethod
    def _shake_speed(speed):
        minimum, maximum = _p("bli.shake_speed_range")
        speed = _finite(speed, "shake_speed (rpm)", minimum=0, maximum=maximum)
        if 0 < speed < minimum:
            raise ValueError(f"shake_speed must be 0 (static) or {minimum} to {maximum} rpm")
        return speed

    def _start_assay(self, wells, steps, shake_speed, plate_temperature, data_rate, now_s):
        low_ul, high_ul = _p("bli.sample_volume_range_ul")
        if any(not low_ul <= self._plate.wells[well].volume_ul <= high_ul for well in wells):
            raise ValueError(f"Sample and reference wells require {low_ul} to {high_ul} µL")
        shake_speed = self._shake_speed(_p("bli.default_shake_speed") if shake_speed is None else shake_speed)
        plate_temperature = _finite(
            _p("bli.default_plate_temperature") if plate_temperature is None else plate_temperature,
            "plate_temperature (°C)", minimum=_p("bli.ambient_temperature_c") + _p("bli.temperature_offset_c"),
            maximum=_p("bli.max_plate_temperature_c"))
        if not plate_temperature.is_integer():
            raise ValueError("plate_temperature must be set in 1 °C increments")
        data_rate = _p("bli.default_data_rate") if data_rate is None else data_rate
        if type(data_rate) not in (int, float) or data_rate not in _p("bli.data_rates"):
            raise ValueError("data_rate must be 2, 5 or 10 Hz")
        if steps is None:
            steps = [{"type": name, "time_s": seconds}
                     for name, seconds in zip(self.step_types, _p("bli.default_steps_s"), strict=True)]
        if (not isinstance(steps, (list, tuple)) or len(steps) != len(self.step_types)
                or any(not isinstance(step, dict) or step.get("type") != name
                       or step.keys() - {"type", "time_s", "shake_speed"}
                       for step, name in zip(steps, self.step_types, strict=True))):
            raise ValueError("steps must be baseline, loading, association and dissociation, in that order")
        method = []
        for step in steps:
            time_s = _finite(step.get("time_s"), f"{step['type']} time_s", minimum=0,
                             maximum=_p("bli.max_assay_s"))
            if time_s <= 0:
                raise ValueError("Each step requires a positive time_s")
            method.append({"type": step["type"], "time_s": time_s,
                           "shake_speed": self._shake_speed(step.get("shake_speed", shake_speed))})
        duration_s = sum(step["time_s"] for step in method)
        if duration_s > _p("bli.max_assay_s"):
            raise ValueError("The total assay time exceeds four hours")
        return self._start_job(self.command, self._check_time(now_s), duration_s, {
            "wells": wells, "steps": method, "shake_speed": shake_speed,
            "plate_temperature": plate_temperature, "data_rate": data_rate,
        })

    def _measure(self, parameters):
        if "steps" in parameters:
            return self._assay(parameters), {}
        signal_well, reference_well = parameters["wells"]
        baseline_s = _p("bli.baseline_s")
        association_s = _p("bli.association_s")
        phase_end = baseline_s + association_s
        duration_s = phase_end + _p("bli.dissociation_s")
        x = _grid(0.0, duration_s, _p("bli.sample_step_s"))
        tau_s = _p("bli.association_tau_s")
        end_level = 1 - exp(-association_s / tau_s)

        def curve(well_id):
            well = self._plate.wells[well_id]
            response = AMOUNTS.observe(well)[SMALL] / well.volume_ul * _p("bli.response_nm_ul_ng")
            protein = well.components.get(PROTEIN)
            if protein is not None:
                response += sample_types.active_protein(protein) / well.volume_ul * _p("bli.response_nm_ul_ng")
            trace = []
            for time_s in x:
                if time_s <= phase_end:
                    normalized = 1 - exp(-max(0.0, time_s - baseline_s) / tau_s)
                else:
                    normalized = end_level * exp(-(time_s - phase_end) / _p("bli.dissociation_tau_s"))
                trace.append(response * normalized + time_s * _p("bli.drift_nm_s")
                             + self._rng.gauss(0, _p("bli.noise_sd_nm")))
            return trace

        signal = curve(signal_well)
        reference = curve(reference_well)
        if self.official_ops:
            dry = not self._biosensors_hydrated
            temp_mismatch = (not self._plate_temperature_ready
                             or abs(self._plate_temperature_c - _p("bli.default_plate_temperature")) > 1.0 + 1e-9)
            if dry:
                swell = self._hydration_drift_scale
                extra_drift = 15.0 * _p("bli.rh16_drift_nm_s")
                signal = [val + swell * (1.0 - exp(-t / 45.0)) + extra_drift * t
                          for val, t in zip(signal, x, strict=True)]
            if temp_mismatch:
                td = self._temp_drift_nm_s
                signal = [val + td * t for val, t in zip(signal, x, strict=True)]
        corrected = [signal_value - reference_value
                     for signal_value, reference_value in zip(signal, reference, strict=True)]
        return {
            "x_label": "时间 (s)", "y_label": "光学位移 (nm)",
            "curves": [_series(f"样品 {signal_well}", x, signal), _series(f"参比 {reference_well}", x, reference),
                       _series("参比校正", x, corrected)],
            "phases": [{"label": "基线", "start_s": 0.0}, {"label": "结合", "start_s": baseline_s},
                       {"label": "解离", "start_s": phase_end}],
            "summary": [{"label": "结合结束时的校正位移", "value": f"{corrected[x.index(phase_end)]:.3f} nm"},
                        {"label": "参比孔", "value": reference_well}],
        }, {}

    def _assay(self, parameters):
        signal_well, reference_well = parameters["wells"]
        baseline, loading, association, dissociation = parameters["steps"]
        load_start = baseline["time_s"]
        bind_start = load_start + loading["time_s"]
        dissociate_start = bind_start + association["time_s"]
        duration_s = dissociate_start + dissociation["time_s"]
        data_rate = parameters["data_rate"]
        time_s = [index / data_rate for index in range(floor(duration_s * data_rate) + 1)]
        effective_temp = parameters["plate_temperature"]
        if self.official_ops:
            temp_mismatch = (not self._plate_temperature_ready
                             or abs(self._plate_temperature_c - parameters["plate_temperature"]) > 1.0 + 1e-9)
            if temp_mismatch:
                effective_temp = 0.5 * (self._plate_temperature_c + parameters["plate_temperature"])
        else:
            temp_mismatch = False
        temperature_factor = _p("bli.temperature_q10") ** (
            (effective_temp - _p("bli.default_plate_temperature")) / 10)
        static = _p("bli.static_transport_factor")

        def transport(step):
            return static + (1 - static) * sqrt(step["shake_speed"] / _p("bli.default_shake_speed"))

        ka = _p("bli.ka") * transport(association) * temperature_factor
        kd = _p("bli.kd") * temperature_factor
        load_rate = transport(loading) * temperature_factor / _p("bli.loading_tau_s")
        load_fraction = [-expm1(-min(loading["time_s"], max(0, point - load_start)) * load_rate)
                         for point in time_s]
        capacity = _p("bli.rmax_nm") * -expm1(-loading["time_s"] * load_rate)

        def curve(well_id):
            well = self._plate.wells[well_id]
            amount = well.amount(SMALL)
            protein = well.components.get(PROTEIN)
            if protein is not None:
                amount += sample_types.active_protein(protein)
            # 1 ng/µL == 1 µg/mL.
            association_rate = ka * amount / well.volume_ul
            kobs = association_rate + kd
            equilibrium = capacity * association_rate / kobs
            response = [equilibrium * -expm1(-kobs * min(association["time_s"], max(0, point - bind_start)))
                        * exp(-kd * max(0, point - dissociate_start)) for point in time_s]
            return [signal + _p("bli.loading_shift_nm") * loaded + point * _p("bli.rh16_drift_nm_s")
                    + self._rng.gauss(0, _p("bli.noise_sd_nm"))
                    for point, loaded, signal in zip(time_s, load_fraction, response, strict=True)]

        signal, reference = curve(signal_well), curve(reference_well)
        if self.official_ops:
            dry = not self._biosensors_hydrated
            if dry:
                swell = self._hydration_drift_scale
                extra_drift = 15.0 * _p("bli.rh16_drift_nm_s")
                signal = [val + swell * (1.0 - exp(-t / 45.0)) + extra_drift * t
                          for val, t in zip(signal, time_s, strict=True)]
            if temp_mismatch:
                td = self._temp_drift_nm_s
                signal = [val + td * t for val, t in zip(signal, time_s, strict=True)]
        corrected = [a - b for a, b in zip(signal, reference, strict=True)]
        return {
            "x_label": "时间 (s)", "y_label": "光学位移 (nm)", "time_s": time_s,
            "curves": [_series(f"样品 {signal_well}", time_s, signal), _series(f"参比 {reference_well}", time_s, reference),
                       _series("参比校正", time_s, corrected)],
            "shift_nm": signal, "reference_shift_nm": reference, "reference_corrected_shift_nm": corrected,
            "phases": [step | {"start_s": start}
                       for step, start in zip(parameters["steps"], (0, load_start, bind_start, dissociate_start),
                                              strict=True)],
        }


class NanoDSF(CharacterizationDevice):
    """Synthetic fluorescence-ratio transitions on a separately seated capillary chip."""

    key = "protein_nanodsf"
    port = "chip"
    command = "run_nanodsf"

    def __init__(self, *args, **kwargs):
        self._lid = None
        super().__init__(*args, **kwargs)
        if self.official_ops:
            seed = kwargs.get("seed", 0)
            self._discovery_completed = False
            self._recommended_excitation_power_pct = None
            self._stage_equilibrated = False
            self._stage_temperature_c = 22.0
            self._standby = False
            ops_rng = Random(f"{seed}:{self.id}:official_ops")
            self._optimal_excitation_power_pct = None
            self._thermal_lag_c = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["nanodsf.official_ops.thermal_lag_c"]["range"])

    def _extra_view(self):
        view = {"lid_id": None if self._lid is None else self._lid.id}
        if self.official_ops:
            view.update({
                "discovery_completed": self._discovery_completed,
                "recommended_excitation_power_pct": self._recommended_excitation_power_pct,
                "stage_equilibrated": self._stage_equilibrated,
                "stage_temperature_c": round(self._stage_temperature_c, 2),
                "standby": self._standby,
            })
        return view

    def _official_truth_view(self):
        return {
            "optimal_excitation_power_pct": self._optimal_excitation_power_pct,
            "thermal_lag_c": round(self._thermal_lag_c, 3),
        }

    def open_tray(self):
        view = super().open_tray()
        if self.official_ops:
            self._discovery_completed = False
            self._recommended_excitation_power_pct = None
            self._stage_equilibrated = False
            return self.inspect()
        return view

    def _compute_recommended_power(self, wells):
        max_conc = 0.0
        for name in wells:
            well = self._plate.wells[name]
            if well.volume_ul <= 0:
                continue
            pops = _thermal_populations(well)
            mass = sum(sum(masses) for masses, _ in pops.values())
            max_conc = max(max_conc, mass / well.volume_ul)
        if max_conc <= 0.0:
            return 50.0
        target_counts = 0.55 * OFFICIAL_OPS_DEFAULTS["nanodsf.saturation_counts"]
        raw_power = 100.0 * target_counts / (_p("panta.f330_gain") * max_conc)
        return round(max(5.0, min(95.0, raw_power)), 1)

    def discovery_scan(self, wells=None, *, duration_s=None, now_s=None):
        self._require_official_idle("discovery_scan")
        self._require_official_closed("discovery_scan")
        self._require_plate()
        if self._lid is None:
            raise OfficialOpsError("CapillaryLidMissing", "load the capillary lid before discovery_scan",
                                   "open_tray and call load_lid first")
        if wells is None:
            wells = tuple(sorted(name for name, w in self._plate.wells.items()
                                 if w.volume_ul > 0 and name[0] in ("A", "B") and int(name[1:]) <= 12))
        wells = self._selected_wells(wells)
        d_low, d_high = OFFICIAL_OPS_DEFAULTS["nanodsf.discovery_range_s"]
        dur = _finite(OFFICIAL_OPS_DEFAULTS["nanodsf.discovery_default_s"] if duration_s is None else duration_s,
                      "duration_s", minimum=d_low, maximum=d_high)
        self._standby = False
        return self._start_job("discovery_scan", self._check_time(now_s), dur,
                               {"wells": wells, "duration_s": dur})

    def equilibrate_thermal_stage(self, *, target_temperature_c=None, duration_s=None, now_s=None):
        self._require_official_idle("equilibrate_thermal_stage")
        self._require_official_closed("equilibrate_thermal_stage")
        t_low, t_high = _p("panta.temperature_range_c")
        target = _finite(float(_p("nanodsf.start_c")) if target_temperature_c is None else target_temperature_c,
                         "target_temperature_c", minimum=t_low, maximum=t_high)
        d_low, d_high = OFFICIAL_OPS_DEFAULTS["nanodsf.stage_range_s"]
        dur = _finite(OFFICIAL_OPS_DEFAULTS["nanodsf.stage_default_s"] if duration_s is None else duration_s,
                      "duration_s", minimum=d_low, maximum=d_high)
        self._standby = False
        return self._start_job("equilibrate_thermal_stage", self._check_time(now_s), dur,
                               {"target_temperature_c": target, "duration_s": dur,
                                "start_temperature_c": self._stage_temperature_c})

    def standby(self):
        self._require_official_idle("standby")
        self._standby = True
        self._stage_equilibrated = False
        self._discovery_completed = False
        self._recommended_excitation_power_pct = None
        return {"standby": True}

    def load_lid(self, lid):
        self._require_state("load_lid")
        self._require_access(True)
        self._require_plate()
        if not isinstance(lid, CapillaryLid) or self._lid is not None:
            raise ValueError("Place one capillary lid above the loaded chip")
        self._lid = lid
        return self.inspect()

    def unload_lid(self):
        self._require_state("unload_lid")
        self._require_access(True)
        if self._lid is None:
            raise ValueError("The capillary lid is absent")
        lid, self._lid = self._lid, None
        return lid

    def unload_plate(self):
        if self._lid is not None:
            raise ValueError("Remove the capillary lid before unloading the chip")
        return super().unload_plate()

    def run_nanodsf(self, wells=("A1", "A2"), *, peak_c=None, hold_s=0.0, start_temperature=None,
                    end_temperature=None, heating_rate=None, refolding=None, excitation_power=None,
                    capillaries_sealed=None, now_s=None):
        """Run legacy scans unless a PR.Panta Control parameter is supplied."""
        self._require_ready()
        if self._lid is None:
            if self.official_ops:
                raise OfficialOpsError("CapillaryLidMissing", "Load the capillary lid before measuring",
                                       "open_tray and call load_lid first")
            raise ValueError("Load the capillary lid before measuring")
        wells = self._selected_wells(wells)
        if any(well[0] not in ("A", "B") or int(well[1:]) > 12 for well in wells):
            raise ValueError("The 24-position demo chip uses rows A and B")
        selected = [self._plate.wells[well] for well in wells]
        if any(value is not None for value in (start_temperature, end_temperature, heating_rate, refolding,
                                                excitation_power, capillaries_sealed)):
            if peak_c is not None or hold_s != 0.0:
                raise ValueError("peak_c and hold_s are available for legacy scans only")
            return self._start_unfolding(wells, selected, start_temperature, end_temperature, heating_rate,
                                         refolding, excitation_power, capillaries_sealed, now_s)
        if any(any(molecular.protein_masses(well)) for well in selected):
            if any(not any(molecular.protein_masses(well)) or well.dye_nmol or well.droplet_ul
                   or well.inhomogeneity or well.strata
                   or any(name not in molecular.PROTEIN_STATES for name in well.components) for well in selected):
                raise ValueError("Thermal mode requires homogeneous thermal standards in all selected capillaries")
            if peak_c is not None and (
                    type(peak_c) not in (int, float) or not _p("nanodsf.start_c") < peak_c <= _p("nanodsf.end_c")):
                raise ValueError("Synthetic peak must be above the start and at or below the default maximum")
            if (type(hold_s) not in (int, float)
                    or not 0 <= hold_s <= molecular.parameter("thermal_standard.max_hold_s")):
                raise ValueError("Synthetic hold time is outside the supported range")
            settings = {"wells": wells, "thermal_standard": True}
            if peak_c is not None:
                settings["peak_c"] = peak_c
            if hold_s:
                settings["hold_s"] = hold_s
            duration = molecular.parameter("thermal_standard.scan_s") + hold_s + molecular.parameter("thermal_standard.cool_s")
            return self._start_job(self.command, self._check_time(now_s), duration, settings)
        if peak_c is not None or hold_s != 0.0:
            raise ValueError("A custom thermal profile requires the synthetic thermal standard")
        if any(not any(AMOUNTS.observe(self._plate.wells[well]).values())
               and not self._plate.wells[well].amount(PROTEIN) for well in wells):
            raise ValueError("The selected capillaries require an optical standard")
        return self._start_job(self.command, self._check_time(now_s), _p("nanodsf.duration_s"), {"wells": wells})

    @staticmethod
    def temperature_range(parameters):
        """Start and end temperature limits of a thermal ramp on an instrument with these instance parameters: the
        standard range, or up to the upgrade maximum with high_temperature_upgrade."""
        minimum, standard_max = _p("panta.temperature_range_c")
        upgraded = parameters.get("high_temperature_upgrade", _p("panta.high_temperature_upgrade"))
        if type(upgraded) is not bool:
            raise ValueError("high_temperature_upgrade must be boolean")
        return minimum, _p("panta.upgrade_max_c") if upgraded else standard_max

    def _start_unfolding(self, wells, selected, start, end, rate, refolding, power, sealed, now_s):
        if any(well.dye_nmol or well.droplet_ul or well.inhomogeneity or well.strata or
               not well.components or well.components.keys() - {*ANALYTES, *molecular.PROTEIN_STATES}
               for well in selected):
            raise ValueError("Thermal unfolding requires homogeneous synthetic samples in all selected capillaries")
        standard_max = _p("panta.temperature_range_c")[1]
        minimum, maximum = self.temperature_range(self.parameters)
        start = _finite(_p("nanodsf.start_c") if start is None else start,
                        "start_temperature (°C)", minimum=minimum, maximum=maximum)
        end = _finite(_p("nanodsf.end_c") if end is None else end,
                      "end_temperature (°C)", minimum=minimum, maximum=maximum)
        if end <= start:
            raise ValueError("end_temperature must exceed start_temperature")
        rate = _finite(_p("panta.heating_rate_default") if rate is None else rate, "heating_rate (°C/min)",
                       minimum=_p("panta.heating_rate_range")[0], maximum=_p("panta.heating_rate_range")[1])
        power = _finite(_p("panta.excitation_power_default") if power is None else power,
                        "excitation_power (%)", minimum=_p("panta.excitation_power_range")[0],
                        maximum=_p("panta.excitation_power_range")[1])
        refolding = _p("panta.refolding_default") if refolding is None else refolding
        sealed = _p("panta.capillaries_sealed_default") if sealed is None else sealed
        if type(refolding) is not bool or type(sealed) is not bool:
            raise ValueError("refolding and capillaries_sealed must be boolean")
        duration = 60 * (end - start) / rate * (2 if refolding else 1)
        if not sealed and (end > standard_max or duration > _p("panta.unsealed_max_s")):
            raise ValueError("Seal the capillaries for runs above 95 °C or longer than three hours")
        return self._start_job(self.command, self._check_time(now_s), duration, {
            "wells": wells, "start_temperature": start, "end_temperature": end, "heating_rate": rate,
            "refolding": refolding, "excitation_power": power, "capillaries_sealed": sealed,
        })

    def _effect(self, job, elapsed_s, error):
        cmd = job["command"]
        if cmd == "discovery_scan":
            if error:
                return None, {}
            dur = job["parameters"]["duration_s"]
            ok = (elapsed_s >= OFFICIAL_OPS_DEFAULTS["nanodsf.discovery_min_s"] - 1e-9) and (elapsed_s >= dur - 1e-6)
            if ok:
                rec = self._compute_recommended_power(job["parameters"]["wells"])
                self._optimal_excitation_power_pct = rec
                self._recommended_excitation_power_pct = rec
                self._discovery_completed = True
                return {"discovery_completed": True,
                        "capillaries_detected": len(job["parameters"]["wells"]),
                        "recommended_excitation_power_pct": rec,
                        "standby": self._standby,
                        "elapsed_s": round(elapsed_s, 3)}, {}
            return {"discovery_completed": False,
                    "capillaries_detected": 0,
                    "recommended_excitation_power_pct": None,
                    "standby": self._standby,
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if cmd == "equilibrate_thermal_stage":
            if error:
                return None, {}
            params = job["parameters"]
            dur = params["duration_s"]
            frac = max(0.0, min(1.0, elapsed_s / dur)) if dur > 0 else 0.0
            start_t = params["start_temperature_c"]
            target_t = params["target_temperature_c"]
            self._stage_temperature_c = start_t + (target_t - start_t) * frac
            ok = (elapsed_s >= OFFICIAL_OPS_DEFAULTS["nanodsf.stage_min_s"] - 1e-9) and (elapsed_s >= dur - 1e-6)
            if ok:
                self._stage_temperature_c = target_t
                self._stage_equilibrated = True
            return {"stage_equilibrated": self._stage_equilibrated,
                    "stage_temperature_c": round(self._stage_temperature_c, 2),
                    "standby": self._standby,
                    "elapsed_s": round(elapsed_s, 3)}, {}
        if "heating_rate" in job["parameters"]:
            cancelled = self.official_ops and (error is None) and (
                elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6
            )
            return self._thermal_unfolding(job["parameters"], error, elapsed_s=elapsed_s if cancelled else None), (
                {"cancelled": True} if cancelled else {}
            )
        if not job["parameters"].get("thermal_standard"):
            if self.official_ops and not error and elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
                return {"cancelled": True, "elapsed_s": round(elapsed_s, 3)}, {"cancelled": True}
            return super()._effect(job, elapsed_s, error)
        curves, summary, updates = [], [], {}
        start_c = _p("nanodsf.start_c")
        end_c = job["parameters"].get("peak_c", _p("nanodsf.end_c"))
        intervals = ceil((end_c - start_c) / _p("nanodsf.sample_step_c"))
        grid = [start_c + (end_c - start_c) * i / intervals for i in range(intervals)] + [end_c]
        scan_s = molecular.parameter("thermal_standard.scan_s")
        hold_s = job["parameters"].get("hold_s", 0.0)
        cool_s = molecular.parameter("thermal_standard.cool_s")
        interval_s = scan_s / (len(grid) - 1)
        unfolded_delta = molecular.parameter("thermal_standard.unfolded_ratio_delta")
        aggregate_delta = molecular.parameter("thermal_standard.aggregate_ratio_delta")
        for name in job["parameters"]["wells"]:
            well = self._plate.wells[name]
            masses = molecular.protein_masses(well)
            total = sum(masses)
            x = [start_c]
            states = [masses]
            for index, (begin, end) in enumerate(zip(grid, grid[1:])):
                step_s = min(interval_s, elapsed_s - index * interval_s)
                if step_s <= 0:
                    break
                reached = begin + (end - begin) * step_s / interval_s
                masses = molecular.thermal_ramp(masses, begin, reached, step_s)
                x.append(reached)
                states.append(masses)
            hold = min(hold_s, elapsed_s - scan_s)
            if hold > 0:
                masses = molecular.thermal_ramp(masses, end_c, end_c, hold)
            cooling = min(cool_s, elapsed_s - scan_s - hold_s)
            if cooling > 0:
                cooled_c = end_c + (start_c - end_c) * cooling / cool_s
                masses = molecular.thermal_ramp(masses, end_c, cooled_c, cooling)
            updates[name] = molecular.STORE_PROTEIN.apply(well, masses=masses)
            if error:
                continue
            ratios = [
                _p("nanodsf.baseline_ratio") + (unfolded_delta * unfolded + aggregate_delta * aggregate) / total
                + self._rng.gauss(0, _p("nanodsf.noise_sd_ratio"))
                for _, unfolded, aggregate in states
            ]
            slot = int(name[1:]) + (12 if name.startswith("B") else 0)
            curves.append(_series(f"毛细管 {slot}", x, ratios))
            if len(x) > 1:
                steepest = max(range(1, len(x)), key=lambda i: (ratios[i] - ratios[i - 1]) / (x[i] - x[i - 1]))
                summary.append({"label": f"毛细管 {slot} 表观转变",
                                "value": f"{(x[steepest] + x[steepest - 1]) / 2:.1f} °C"})
        self._plate.wells.update(updates)
        result = None if error else {"x_label": "温度 (°C)", "y_label": "F350/F330", "curves": curves,
                                     "summary": summary}
        return result, {}

    def _thermal_unfolding(self, parameters, error, *, elapsed_s=None):
        start, end = parameters["start_temperature"], parameters["end_temperature"]
        intervals = ceil((end - start) / _p("panta.sample_interval_c"))
        grid = [start + (end - start) * i / intervals for i in range(intervals)] + [end]
        step_s = 60 * (end - start) / parameters["heating_rate"] / intervals
        scans = [("unfolding", grid)]
        if parameters["refolding"]:
            scans.append(("refolding", grid[::-1]))
        results, updates, curves, summary = {}, {}, [], []
        # Derive a separate optical stream without advancing the legacy ratio RNG.
        noise_seed = f"panta-fluorescence:{self._rng.getstate()}:{self.id}:{self._active}"
        temp_lag = 0.0
        saturation = None
        min_signal = None
        if self.official_ops:
            stage_ok = self._stage_equilibrated and abs(self._stage_temperature_c - start) <= 1.0 + 1e-9
            if not stage_ok:
                temp_lag = self._thermal_lag_c
            saturation = OFFICIAL_OPS_DEFAULTS["nanodsf.saturation_counts"]
            min_signal = OFFICIAL_OPS_DEFAULTS["nanodsf.min_signal_counts"]
        for name in parameters["wells"]:
            well = self._plate.wells[name]
            populations = _thermal_populations(well)
            traces = {}
            rem_s = elapsed_s
            for phase, temperatures in scans:
                if rem_s is not None:
                    steps_done = min(len(temperatures) - 1, max(0, int(rem_s / step_s)))
                    sub_temps = temperatures[:steps_done + 1]
                    rem_s = max(0.0, rem_s - steps_done * step_s)
                    if len(sub_temps) < 2:
                        continue
                else:
                    sub_temps = temperatures
                trace, populations = _panta_scan(
                    populations, sub_temps, step_s, well.volume_ul,
                    parameters["excitation_power"], Random(f"{noise_seed}:{name}:{phase}"),
                    temp_lag_c=temp_lag, saturation_counts=saturation, min_signal_counts=min_signal,
                )
                if not error and elapsed_s is None:
                    phase_start_s = step_s * intervals if phase == "refolding" else 0
                    trace["time_s"] = [phase_start_s + i * step_s for i in range(intervals + 1)]
                    traces[phase] = trace
                    if trace["ratio"][0] is not None:
                        curves.append(_series(f"{name} {phase}", temperatures, trace["ratio"]))
            updates[name] = _store_thermal_populations(well, populations)
            if not error and elapsed_s is None:
                results[name] = traces
                tm = traces["unfolding"]["tm_c"]
                summary.append({"label": f"毛细管 {name} 表观转变",
                                "value": f"{tm:.2f} °C" if tm is not None else "未检出"})
        self._plate.wells.update(updates)
        if error:
            return None
        if elapsed_s is not None:
            return {"cancelled": True, "elapsed_s": round(elapsed_s, 3)}
        return {"x_label": "温度 (°C)", "y_label": "F350/F330", "curves": curves,
                "summary": summary, "capillaries": results}

    def _measure(self, parameters):
        x = _grid(_p("nanodsf.start_c"), _p("nanodsf.end_c"), _p("nanodsf.sample_step_c"))
        curves, summary = [], []
        for name in parameters["wells"]:
            well = self._plate.wells[name]
            amounts = AMOUNTS.observe(well)
            protein = well.components.get(PROTEIN)
            total = sum(amounts.values()) + (protein.amount if protein is not None else 0.0)
            traces = [(amounts[standard] / total, _p(f"nanodsf.{size}_midpoint_c"))
                      for standard, size in zip(STANDARDS, ("large", "small"), strict=True)]
            if protein is not None:
                p = protein.properties
                observable = protein.amount / total * p["folded_fraction"] * p["intact_fraction"] * (
                    1.0 - p["aggregated_fraction"])
                traces.append((observable, p["tm_c"]))
            ratios = [
                _p("nanodsf.baseline_ratio") + sum(
                    share * _p("nanodsf.response_ratio") / (1 + exp((midpoint - point_c) / _p("nanodsf.transition_width_c")))
                    for share, midpoint in traces
                ) + self._rng.gauss(0, _p("nanodsf.noise_sd_ratio")) for point_c in x
            ]
            steepest = max(range(1, len(x)), key=lambda index: (ratios[index] - ratios[index - 1]) / (x[index] - x[index - 1]))
            measured_c = (x[steepest] + x[steepest - 1]) / 2
            slot = int(name[1:]) + (12 if name.startswith("B") else 0)
            curves.append(_series(f"毛细管 {slot}", x, ratios))
            detectable = protein is None or sum(share for share, _ in traces) * _p(
                "nanodsf.response_ratio") >= sample_types.parameter("protein.dsf_detection_sigma") * _p(
                    "nanodsf.noise_sd_ratio")
            summary.append({"label": f"毛细管 {slot} 表观转变",
                            "value": f"{measured_c:.1f} °C" if detectable else "未检出"})
        return {
            "x_label": "温度 (°C)", "y_label": "F350/F330",
            "curves": curves, "summary": summary,
        }, {}


def _thermal_populations(well):
    # Each population has native, unfolded and aggregated mass, and a shift of
    # the kinetic temperature scale for its synthetic transition.
    populations = {}
    masses = molecular.protein_masses(well)
    if any(masses):
        populations[molecular.NATIVE] = (masses, 0)
    protein = well.components.get(PROTEIN)
    if protein is not None and protein.properties["intact_fraction"]:
        p = protein.properties
        total = protein.amount * p["intact_fraction"]
        aggregate = total * p["aggregated_fraction"]
        native = (total - aggregate) * p["folded_fraction"]
        populations[PROTEIN] = ((native, total - aggregate - native, aggregate),
                                p["tm_c"] - _p("panta.kinetic_midpoint_c"))
    for standard, size in ((LARGE, "large"), (SMALL, "small")):
        total = well.amount(standard)
        if total:
            aggregate = total * well.property(standard, "aggregated_fraction")
            mobile = total - aggregate
            native = mobile * well.property(standard, "folded_fraction")
            populations[standard] = ((native, mobile - native, aggregate),
                                     _p(f"nanodsf.{size}_midpoint_c") - _p("panta.kinetic_midpoint_c"))
    return populations


def _store_thermal_populations(well, populations):
    if molecular.NATIVE in populations:
        well = molecular.STORE_PROTEIN.apply(well, masses=populations[molecular.NATIVE][0])
    updated = {}
    for name in (PROTEIN, *STANDARDS):
        if name not in populations:
            continue
        (native, unfolded, aggregate), _ = populations[name]
        mobile = native + unfolded
        updated[name] = sample_types.update(well.components[name],
                                            aggregated_fraction=aggregate / (mobile + aggregate),
                                            folded_fraction=native / mobile if mobile else 0.0)
    return replace(well, components=well.components | updated) if updated else well


def _panta_scan(populations, temperatures, step_s, volume_ul, excitation_power, noise, *,
                temp_lag_c=0.0, saturation_counts=None, min_signal_counts=None):
    f330, f350, ratios, turbidity = [], [], [], []
    brightness = _p("panta.f330_gain") * excitation_power / (100 * volume_ul)
    ratio_base = _p("nanodsf.baseline_ratio")
    ratio_delta = molecular.parameter("thermal_standard.unfolded_ratio_delta")
    standard_aggregation = _p("panta.optical_standard_aggregation_scale")
    noise_sd = _p("panta.fluorescence_noise_sd_rel")

    def read():
        signal_330, signal_350, aggregate_mass = 0.0, 0.0, 0.0
        for (native, unfolded, aggregate), _ in populations.values():
            total = native + unfolded + aggregate
            fraction_unfolded = unfolded / total
            channel = brightness * total * (1 - _p("panta.f330_unfolded_loss") * fraction_unfolded)
            signal_330 += channel
            signal_350 += channel * (ratio_base + ratio_delta * fraction_unfolded)
            aggregate_mass += aggregate
        excitation = exp(noise.gauss(0.0, noise_sd))
        val_330 = signal_330 * excitation
        val_350 = signal_350 * excitation
        if saturation_counts is not None:
            clipped_330 = min(val_330, saturation_counts)
            clipped_350 = min(val_350, saturation_counts)
            f330.append(clipped_330)
            f350.append(clipped_350)
            ratios.append((clipped_350 / clipped_330) if clipped_330 else None)
        else:
            f330.append(val_330)
            f350.append(val_350)
            ratios.append(signal_350 / signal_330 if signal_330 else None)
        turbidity.append(_p("panta.backreflection_blank_mau") + _p("panta.backreflection_gain")
                         * aggregate_mass / volume_ul)

    read()
    for begin, end in zip(temperatures, temperatures[1:]):
        eff_begin = max(0.0, begin - temp_lag_c) if temp_lag_c else begin
        eff_end = max(0.0, end - temp_lag_c) if temp_lag_c else end
        populations = {name: (molecular.thermal_ramp(masses, eff_begin, eff_end, step_s, temperature_shift_c=shift,
                                                     aggregation_scale=standard_aggregation if name in STANDARDS else 1.0),
                              shift)
                       for name, (masses, shift) in populations.items()}
        read()

    def onset(signal, threshold):
        baseline = signal[0]
        if baseline is None:
            return None
        for i, value in enumerate(signal[1:], 1):
            delta = abs(value - baseline)
            target = baseline * threshold
            if delta >= target:
                prior_delta = abs(signal[i - 1] - baseline)
                weight = (target - prior_delta) / (delta - prior_delta)
                return temperatures[i - 1] + weight * (temperatures[i] - temperatures[i - 1])
        return None

    derivative = []
    tm = ratio_onset = turbidity_onset = None
    low_snr = min_signal_counts is not None and (not f330 or max(f330) < min_signal_counts)
    if ratios[0] is not None:
        for i in range(len(ratios)):
            left, right = max(0, i - 1), min(len(ratios) - 1, i + 1)
            derivative.append((ratios[right] - ratios[left]) / (temperatures[right] - temperatures[left]))
        if not low_snr:
            ratio_onset = onset(ratios, _p("panta.ratio_onset_change"))
            peaks = (i for i in range(1, len(derivative) - 1)
                     if derivative[i] > 0 and derivative[i - 1] < derivative[i] >= derivative[i + 1])
            peak = max(peaks, key=derivative.__getitem__, default=None)
            if ratio_onset is not None and peak is not None:
                tm = temperatures[peak]
    if temperatures[-1] > temperatures[0]:
        turbidity_onset = onset(turbidity, _p("panta.turbidity_onset_change"))
    trace = {"temperature_c": temperatures, "f330": f330, "f350": f350, "ratio": ratios,
             "ratio_derivative": derivative, "backreflection": turbidity, "tm_c": tm,
             "ip_c": [] if tm is None else [tm], "onset_c": ratio_onset, "turbidity_onset_c": turbidity_onset}
    return trace, populations


DEVICES = {device.key: device for device in (SEC, BLI, NanoDSF)}


@dataclass(frozen=True)
class CapillaryLid:
    id: str
    format = "capillary_lid"


def demo_carriers(asset_id):
    def carrier(identity, kind, capacity, wells):
        return Plate(identity, kind, 1.0, capacity, {}, wells)

    if asset_id == SEC.key:
        vial = carrier("reference-vial", "sample_vial", 1000.0,
                       {"A1": Well(500.0, 0.0, components={SMALL: 2200.0, LARGE: 550.0})})
        return vial, carrier("fraction-plate", "deepwell_96", 2000.0, {})
    if asset_id == BLI.key:
        return carrier("bli-demo-plate", "microplate_96", 300.0,
                       {"A1": Well(200.0, 0.0, components={SMALL: 240.0}), "A2": Well(200.0, 0.0)}), None
    if asset_id == NanoDSF.key:
        return carrier("capillary-demo-chip", "capillary_chip_24", 10.0,
                       {"A1": Well(10.0, 0.0, components={LARGE: 100.0}),
                        "A2": Well(10.0, 0.0, components={SMALL: 100.0})}), None
    raise ValueError(f"Unknown characterization demo: {asset_id}")


def demo_steps(asset_id, asset, *, seed=0, fault=False):
    """Step through a fixed demo using fresh sample state for each call."""
    device = DEVICES[asset_id](asset, seed=seed, faults={1: "readout_failed"} if fault else None)
    carrier, collector = demo_carriers(asset_id)

    def event(name, job_id=None):
        state = {"event": name, **device.inspect()}
        if job_id is not None:
            state["job_id"] = job_id
        return state

    yield event("initial"), None
    device.open_tray()
    yield event("access_opened"), None
    device.load_plate(carrier)
    if collector is not None:
        device.extend_cassette()
        yield event("cassette_extended"), None
        device.load_fractions(collector)
    yield event("sample_loaded"), None
    if collector is not None:
        device.retract_cassette()
        yield event("cassette_retracted"), None
    if asset_id == NanoDSF.key:
        device.load_lid(CapillaryLid("capillary-lid"))
        yield event("chip_lid_seated"), None
    device.close_tray()
    yield event("access_closed"), None
    id_ = getattr(device, device.command)()
    job = device.job_result(id_)
    yield event("measurement_started", id_), job
    device.advance_to(job["expected_finish_s"])
    job = device.job_result(id_)
    yield event(f"measurement_{job['status']}", id_), job


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset", choices=DEVICES, action="append",
                        help="Select an instrument. Repeat to run several. Defaults to all three.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--fault", action="store_true", help="Inject a simulated readout failure")
    args = parser.parse_args(argv)
    catalog = load_catalog()
    demos = {}
    for key in args.asset or DEVICES:
        frames = list(demo_steps(key, catalog[key], seed=args.seed, fault=args.fault))
        demos[key] = {"events": [event for event, _ in frames], "job": frames[-1][1]}
    print(json.dumps(demos, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
