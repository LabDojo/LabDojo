"""Phase 3 cross-instrument general THETA_SPECS catalog for LabWorld.

Declares 18 reusable, cross-instrument theta specifications across five
functional families and all five LabWorld theta ownership layers:
1. pipetting (3 specs)
2. optics_plate_reader (4 specs)
3. chromatography_separation (4 specs)
4. thermal_humidity_dsc (4 specs)
5. balance_coulometer (3 specs)

Every entry conforms strictly to ``labdojo.simulator.theta.check_specs`` and
``labdojo.tools.theta_registry`` rules:
- Single unconditional top-level ``THETA_SPECS`` dict assignment (auto-discovered
  by ``theta_registry`` without runtime ``labdojo.tools`` imports).
- Zero key or flattened-key collisions with legacy frozen ``theta.py`` tables or
  existing adapter modules.
- Honest ``evidence`` and ``source`` provenance distinguishing vendor/standard
  anchor bounds from uncalibrated mixture assumptions.
- Non-blind I3 observable ``clue`` and clear ``affects`` on every parameter.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from types import MappingProxyType
from typing import Any

from labdojo.simulator import theta


# Single unconditional top-level THETA_SPECS dict for automatic discovery by
# labdojo.tools.theta_registry and labdojo.tools.parameter_registry.
THETA_SPECS: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------ 1. Pipetting (3)
    "instrument.pipette_volume_scale_error": {
        "layer": "instrument",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.015, 0.015)},
            "active": {"p": 0.40, "range": (0.04, 0.12), "signed": True},
        },
        "source": (
            "Cross-instrument systematic multiplicative pipetting delivery gain bias "
            "(effective_volume = nominal_volume * (1 + scale_error)). ISO 8655-2 and "
            "Opentrons Flex pipette specs place nominal systematic accuracy near 1% to 1.5% "
            "at mid-range volumes; near_zero (-0.015 to 0.015) anchors to that vendor tolerance "
            "while active (+-0.04 to +-0.12) and class weights are uncalibrated simulation assumptions."
        ),
        "clue": (
            "gravimetric check-weighing of pure water aliquots or Beer-Lambert absorbance of a "
            "known-concentration dye standard transferred against a matched water blank"
        ),
        "affects": "通用移液设备显式启用三态误差时的体积系统比例偏差，不影响未启用默认路径",
    },
    "consumable.tip_retention_film_ul": {
        "layer": "consumable",
        "unit": "uL",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (0.05, 0.30)},
            "active": {"p": 0.40, "range": (0.80, 2.50)},
        },
        "source": (
            "Lot-dependent excess inner-wall liquid retention film per pipette tip lot "
            "(low-retention versus poorly wetting polypropylene lots). No multi-lot gravimetric "
            "retention distribution is calibrated in-repo; tri-state bounds and class weights are "
            "simulation assumptions grounded in typical sub-microlitre to low-microlitre wall hold-up."
        ),
        "clue": (
            "gravimetric dispense shortfall and progressive concentration dilution across repeated "
            "dispense transfers using tips from the same consumable lot"
        ),
        "affects": "移液枪头耗材批次的额外内壁挂液残留量，仅在显式绑定耗材批次抽签时生效",
    },
    "fault.pipette_channel_clog_fraction": {
        "layer": "fault",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.40, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (0.02, 0.06)},
            "active": {"p": 0.35, "range": (0.20, 0.55)},
        },
        "source": (
            "Fractional volume delivery shortfall caused by partial aspiration/dispense obstruction "
            "in a single liquid-handling channel. Fault severity intervals and class weights are "
            "uncalibrated simulation assumptions for diagnostic recovery benchmarking."
        ),
        "clue": (
            "persistent low-volume wells confined to one channel or plate row observed via "
            "water-peak pathcheck or dye absorbance across replicate transfers"
        ),
        "affects": "单通道或排枪局部堵塞故障时的分液缺量比例，用于故障诊断与恢复任务",
    },
    # ------------------------------------------------------------------ 2. Optics & Plate Reader (4)
    "instrument.optical_baseline_offset_od": {
        "layer": "instrument",
        "unit": "OD",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.003, 0.003)},
            "active": {"p": 0.40, "range": (0.015, 0.060), "signed": True},
        },
        "source": (
            "Additive dark-current or zero-reference absorbance baseline bias across microplate and "
            "microvolume UV/Vis readers. SpectraMax Plus384 and BMG CLARIOstar Plus specify <= 0.003 OD "
            "photometric precision; near_zero (-0.003 to 0.003 OD) stays within vendor precision while "
            "active (+-0.015 to +-0.060 OD) is an uncalibrated simulation assumption."
        ),
        "clue": (
            "absorbance readings of matched air and pure-water blank wells measured alongside "
            "samples at the target wavelength"
        ),
        "affects": "光学与酶标读板仪器的吸光度加性基线零点偏置，需通过配对空白扣减识别",
    },
    "instrument.fluorescence_lamp_gain_drift_per_h": {
        "layer": "instrument",
        "unit": "1/h",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.005, 0.005)},
            "active": {"p": 0.40, "range": (0.025, 0.080), "signed": True},
        },
        "source": (
            "Hourly relative sensitivity drift of xenon flashlamp excitation or PMT fluorescence "
            "detection channels. Without multi-unit longitudinal stability datasets, the near_zero "
            "(+-0.5%/h) and active (+-2.5% to +-8.0%/h) drift rates remain simulation assumptions."
        ),
        "clue": (
            "repeated fluorescence readouts of a stable fluorophore or solid optical reference "
            "standard well tracked over elapsed wall-clock time"
        ),
        "affects": "荧光读板与光学仪器的每小时相对增益时间漂移，随运行时间线性累积",
    },
    "consumable.plate_autofluorescence_rfu": {
        "layer": "consumable",
        "unit": "RFU",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (1.0, 8.0)},
            "active": {"p": 0.40, "range": (30.0, 120.0)},
        },
        "source": (
            "Additive lot-specific background autofluorescence from microplate polymer resin or "
            "optical film bottoms. Relative fluorescence unit magnitudes depend on instrument gain "
            "scaling and are registered as uncalibrated simulation assumptions."
        ),
        "clue": (
            "empty-well and buffer-blank fluorescence readings collected on the same microplate lot "
            "at the assay excitation and emission wavelengths"
        ),
        "affects": "微孔板耗材批次的自发荧光本底偏置，影响低信噪比荧光测定与检出限",
    },
    "fault.optical_wavelength_shift_nm": {
        "layer": "fault",
        "unit": "nm",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.40, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (-0.5, 0.5)},
            "active": {"p": 0.35, "range": (2.5, 6.0), "signed": True},
        },
        "source": (
            "Monochromator or optical filter bandpass wavelength calibration offset. Commercial "
            "monochromator readers typically specify +-1 nm wavelength accuracy; near_zero (+-0.5 nm) "
            "lies within spec while active (+-2.5 to +-6.0 nm) represents an uncalibrated fault assumption."
        ),
        "clue": (
            "spectral scan peak position of a holmium-oxide or known dye wavelength reference and "
            "dual-wavelength absorbance ratio shifts on steep spectral shoulders"
        ),
        "affects": "光学单色器或滤光片波长漂移故障，引起陡峭吸收边带的表观吸光系数偏移",
    },
    # ------------------------------------------------------------------ 3. Chromatography & Separation (4)
    "instrument.chrom_flow_rate_bias_fraction": {
        "layer": "instrument",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.005, 0.005)},
            "active": {"p": 0.40, "range": (0.025, 0.080), "signed": True},
        },
        "source": (
            "Relative pump flow-rate accuracy bias across HPLC, UHPLC, IC, SFC, and AKTA SEC "
            "systems (actual_flow = nominal_flow * (1 + bias)). Commercial analytical pumps specify "
            "<= 0.5% to 1.0% flow accuracy; near_zero (+-0.5%) reflects normal tolerance while active "
            "(+-2.5% to +-8.0%) is an uncalibrated simulation assumption."
        ),
        "clue": (
            "retention-time or elution-volume shift of an unretained void marker or standard protein "
            "and small-molecule calibrant injected at fixed nominal flow rate"
        ),
        "affects": "色谱泵实际流速相对设定值的比例偏差，反向偏移保留时间与馏分收集窗口",
    },
    "instrument.chrom_uv_response_drift_per_h": {
        "layer": "instrument",
        "unit": "mAU/h",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.15, 0.15)},
            "active": {"p": 0.40, "range": (1.0, 4.0), "signed": True},
        },
        "source": (
            "Linear UV flow-cell detector baseline drift rate during chromatographic runs. Cytiva "
            "AKTA pure U9-L and Agilent 1260 DAD datasheets specify typical baseline drift near "
            "0.1 to 0.2 mAU/h; near_zero (+-0.15 mAU/h) anchors to spec while active (+-1.0 to +-4.0 mAU/h) "
            "is an uncalibrated simulation assumption."
        ),
        "clue": (
            "pre-injection and post-elution mobile-phase blank baseline slope recorded continuously "
            "on the UV 280 nm or assay detection channel"
        ),
        "affects": "色谱紫外检测器随运行时间累积的线性基线漂移，干扰自动积分与峰面积判定",
    },
    "consumable.column_efficiency_loss_fraction": {
        "layer": "consumable",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (0.01, 0.05)},
            "active": {"p": 0.40, "range": (0.15, 0.40)},
        },
        "source": (
            "Fractional theoretical-plate efficiency loss from column bed aging, channeling, or "
            "packing lot variability across SEC/HPLC/IC columns. Public standard runs (e.g. Dryad "
            "612jm64jt Superdex 200 IgG FWHM and Turner 2018 NISTmAb N) document baseline resolution "
            "without longitudinal aging curves; degradation bounds remain simulation assumptions."
        ),
        "clue": (
            "broadened FWHM, decreased theoretical plate count N, and elevated tailing asymmetry As10 "
            "of a standard reference injection on the same column lot"
        ),
        "affects": "色谱柱耗材批次或老化引起的柱效下降比例，展宽洗脱峰并降低相邻组分分离度",
    },
    "fault.chrom_carryover_fraction": {
        "layer": "fault",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.40, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (0.0005, 0.0020)},
            "active": {"p": 0.35, "range": (0.010, 0.050)},
        },
        "source": (
            "Residual sample fraction carried over from a preceding injection due to insufficient "
            "needle wash or valve rotor wear. Typical HPLC autosampler specs target < 0.01% to 0.1% "
            "carryover; fault amplitudes (1% to 5%) are uncalibrated simulation assumptions matching "
            "repository carryover diagnostic scenarios."
        ),
        "clue": (
            "ghost peak appearing at the preceding analyte retention time in a pure-solvent blank "
            "injection run immediately after a high-concentration standard"
        ),
        "affects": "色谱进样残留交叉污染故障比例，在后续空白或低浓度进样中产生假峰",
    },
    # ------------------------------------------------------------------ 4. Thermal, Humidity & DSC (4)
    "lab.ambient_barometric_pressure_kpa": {
        "layer": "lab",
        "range": (98.0, 104.0),
        "unit": "kPa",
        "evidence": "assumption",
        "source": (
            "Laboratory ambient barometric pressure range covering typical sea-level weather "
            "variation (98 to 104 kPa around standard 101.325 kPa), affecting air density for "
            "gravimetric buoyancy (METTLER TOLEDO 720906) and headspace/evaporation equilibria. "
            "Uniform sampling range is a simulation assumption."
        ),
        "clue": (
            "laboratory barometer or environmental station pressure readout co-logged with room "
            "temperature and relative humidity"
        ),
        "affects": "实验室环境大气压，用于浮力修正、顶空平衡与蒸发工况参考",
    },
    "instrument.thermal_setpoint_offset_c": {
        "layer": "instrument",
        "unit": "°C",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.2, 0.2)},
            "active": {"p": 0.40, "range": (0.8, 2.5), "signed": True},
        },
        "source": (
            "Cross-instrument steady-state temperature setpoint bias covering incubators, thermal "
            "blocks, climate chambers, and DSC cells. Anchored at near_zero (+-0.2 C) to typical "
            "DIN 12880 / vendor unloaded uniformity specs (e.g. BINDER KBF +-0.2 K); active "
            "(+-0.8 to +-2.5 C) and mixture weights remain uncalibrated simulation assumptions."
        ),
        "clue": (
            "independent calibrated reference thermometer reading or certified melting-point check "
            "(e.g. indium standard) recorded at steady thermal setpoint"
        ),
        "affects": "温控箱、热块与量热仪器的稳态温度控制偏差，系统偏移热反应速率与相变温度",
    },
    "instrument.humidity_sensor_offset_rh": {
        "layer": "instrument",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.015, 0.015)},
            "active": {"p": 0.40, "range": (0.05, 0.12), "signed": True},
        },
        "source": (
            "Additive relative-humidity sensor/control offset (dimensionless fraction 0 to 1, where "
            "0.015 equals 1.5 %RH) for stability chambers and DVS/climate stations. BINDER KBF 115 "
            "specifies +-1.5% to +-2% RH accuracy; near_zero (+-0.015) reflects vendor spec while "
            "active (+-0.05 to +-0.12) is an uncalibrated simulation assumption."
        ),
        "clue": (
            "calibrated reference hygrometer or saturated-salt humidity standard comparison, or "
            "gravimetric evaporation rate shift of an open pure-water control well"
        ),
        "affects": "恒温恒湿箱与吸湿仪器的相对湿度传感/控制偏置，影响蒸发速率与吸湿平衡",
    },
    "instrument.dsc_heatflow_baseline_offset_uw": {
        "layer": "instrument",
        "unit": "µW",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-2.0, 2.0)},
            "active": {"p": 0.40, "range": (12.0, 40.0), "signed": True},
        },
        "source": (
            "Additive differential heat-flow baseline offset in DSC measurements. TA Instruments "
            "Discovery DSC 2500 brochure specifies baseline flatness <= 5 uW (-50 to 300 C); "
            "near_zero (+-2.0 uW) sits within vendor flatness while active (+-12 to +-40 uW) is "
            "an uncalibrated simulation assumption for baseline-subtraction diagnostics."
        ),
        "clue": (
            "empty-pan or buffer-versus-buffer baseline scan heat-flow trace recorded under the "
            "same temperature ramp prior to sample runs"
        ),
        "affects": "差示扫描量热仪热流基线的加性偏置，需经空盘或缓冲液基线扫描扣减识别",
    },
    # ------------------------------------------------------------------ 5. Balance & Karl Fischer Coulometer (3)
    "instrument.balance_sensitivity_error_ppm": {
        "layer": "instrument",
        "unit": "ppm",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-5.0, 5.0)},
            "active": {"p": 0.40, "range": (30.0, 120.0), "signed": True},
        },
        "source": (
            "Multiplicative span/sensitivity calibration error on analytical balances (1 ppm = 1e-6). "
            "METTLER TOLEDO XPR226DR manual 30419844D en specifies 0.0001%/C (1 ppm/C) sensitivity "
            "temperature drift (L2 batch 1); near_zero (+-5 ppm) spans a <= 5 C lab shift while "
            "active (+-30 to +-120 ppm) is an uncalibrated calibration-drift assumption."
        ),
        "clue": (
            "check-weighing a certified OIML E2/F1 reference test weight near upper range and "
            "comparing indicated mass against certified mass"
        ),
        "affects": "分析天平量程灵敏度比例偏差，高载荷称量时按比例引入系统质量误差",
    },
    "instrument.kf_coulometer_background_drift_ug_min": {
        "layer": "instrument",
        "unit": "µg/min",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (0.5, 2.0)},
            "active": {"p": 0.40, "range": (6.0, 15.0)},
        },
        "source": (
            "Excess moisture ingress background drift rate in coulometric Karl Fischer titration. "
            "Metrohm 899 manual 8.899.8001EN (L2 batch 1 & 3) specifies <= 4 ug/min standby cell "
            "drift and <= 10 ug/min oven-coupled upper limit; near_zero (0.5 to 2.0 ug/min) lies "
            "inside tight conditioning while active (6.0 to 15.0 ug/min) spans elevated ingress "
            "and remains an uncalibrated simulation assumption."
        ),
        "clue": (
            "pre-titration conditioning standby drift readout (ug/min) and empty-vial oven blank "
            "titration performed before sample measurement"
        ),
        "affects": "库仑卡尔费休水分仪额外本底水汽漂移速率，抬高长时间萃取的表观水分读数",
    },
    "truth.reference_standard_purity_deviation": {
        "layer": "truth",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.30, "value": 0.0},
            "near_zero": {"p": 0.30, "range": (-0.003, 0.003)},
            "active": {"p": 0.40, "range": (0.015, 0.050), "signed": True},
        },
        "source": (
            "True purity or moisture-content fractional deviation of a gravimetric or coulometric "
            "reference check standard relative to its nominal label value (evaluator truth layer). "
            "Near_zero (+-0.3%) mirrors typical commercial standard tolerance while active "
            "(+-1.5% to +-5.0%) is an uncalibrated simulation assumption for cross-check diagnostics."
        ),
        "clue": (
            "cross-verification of the working reference standard against an independent lot or "
            "orthogonal calibration check (gravimetric balance versus coulometric titration)"
        ),
        "affects": "评估方真值层的参考标准品纯度/含水量相对标称偏离，用于跨仪器核验任务",
    },
}

CATALOG_CATEGORIES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "pipetting": (
        "instrument.pipette_volume_scale_error",
        "consumable.tip_retention_film_ul",
        "fault.pipette_channel_clog_fraction",
    ),
    "optics_plate_reader": (
        "instrument.optical_baseline_offset_od",
        "instrument.fluorescence_lamp_gain_drift_per_h",
        "consumable.plate_autofluorescence_rfu",
        "fault.optical_wavelength_shift_nm",
    ),
    "chromatography_separation": (
        "instrument.chrom_flow_rate_bias_fraction",
        "instrument.chrom_uv_response_drift_per_h",
        "consumable.column_efficiency_loss_fraction",
        "fault.chrom_carryover_fraction",
    ),
    "thermal_humidity_dsc": (
        "lab.ambient_barometric_pressure_kpa",
        "instrument.thermal_setpoint_offset_c",
        "instrument.humidity_sensor_offset_rh",
        "instrument.dsc_heatflow_baseline_offset_uw",
    ),
    "balance_coulometer": (
        "instrument.balance_sensitivity_error_ppm",
        "instrument.kf_coulometer_background_drift_ug_min",
        "truth.reference_standard_purity_deviation",
    ),
})


def select_catalog_specs(
    *,
    categories: Iterable[str] | None = None,
    layers: Iterable[str] | None = None,
    names: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return defensive deep copies of a validated subset of ``THETA_SPECS``."""
    selected: list[str]
    if categories is None:
        selected = list(THETA_SPECS)
    else:
        if isinstance(categories, (str, bytes)):
            raise TypeError("categories must be an iterable of category names, not a string")
        selected = []
        seen_cat: set[str] = set()
        for raw_cat in categories:
            if not isinstance(raw_cat, str) or raw_cat not in CATALOG_CATEGORIES:
                raise ValueError(
                    f"unknown catalog category {raw_cat!r}; expected one of {sorted(CATALOG_CATEGORIES)}"
                )
            if raw_cat in seen_cat:
                continue
            seen_cat.add(raw_cat)
            selected.extend(CATALOG_CATEGORIES[raw_cat])

    if layers is not None:
        if isinstance(layers, (str, bytes)):
            raise TypeError("layers must be an iterable of layer names, not a string")
        allowed_layers = set(layers)
        unknown_layers = allowed_layers - set(theta.LAYERS)
        if unknown_layers:
            raise ValueError(f"unknown theta layers: {sorted(unknown_layers)}")
        selected = [name for name in selected if THETA_SPECS[name]["layer"] in allowed_layers]

    if names is not None:
        if isinstance(names, (str, bytes)):
            raise TypeError("names must be an iterable of parameter names, not a string")
        wanted = []
        for raw_name in names:
            if not isinstance(raw_name, str) or raw_name not in THETA_SPECS:
                raise ValueError(f"unknown catalog parameter {raw_name!r}")
            wanted.append(raw_name)
        wanted_set = set(wanted)
        selected = [name for name in selected if name in wanted_set]

    return {name: deepcopy(THETA_SPECS[name]) for name in sorted(dict.fromkeys(selected))}


__all__ = [
    "CATALOG_CATEGORIES",
    "THETA_SPECS",
    "select_catalog_specs",
]
