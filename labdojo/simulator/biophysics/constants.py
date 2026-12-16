"""Batch 3 biophysics catalog, parameter evidence, sample components, and carrier formats."""

import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import labware
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types

CATALOG_FILE = ROOT / "biophysics_assets.toml"
with CATALOG_FILE.open("rb") as _source:
    CATALOG = tomllib.load(_source)["instruments"]  # catalogue entries in the instrument_assets.toml schema
ASSETS = ("cytiva_biacoret200", "ta_dsc2500", "malvern_peaqitc_automated", "wyatt_dynapro_pr3", "unchained_uncle",
          "proteinsimple_maurice")
PROTEIN = sample_types.PROTEIN
LIGAND = "ligand_X"
REGENERATION = "regeneration_solution"
R_GAS = 8.314462618
CAL = 4.184
ZERO_C = 273.15

# ---------------------------------------------------------------- sources

_BIACORE_DS = "Cytiva Biacore T200 data file CY12747, https://cdn.cytivalifesciences.com/api/public/content/digi-23615-pdf"
_BIACORE_IH = "Biacore T200 Instrument Handbook 28-9768-63 AC"
_BIACORE_SH = "Biacore T200 Software Handbook 28-9768-78 AA"
_BIACORE_SETUP = "Biacore T200 simulation settings"
_DSC_BR = ("TA Instruments Discovery DSC brochure (2019), DSC 2500 column, "
           "https://www.tainstruments.com/pdf/brochure/Discovery-DSC-Brochure.pdf")
_DSC_NW = "Northwestern IMSERC DSC 2500 TRIOS user manual, https://imserc.northwestern.edu/downloads/pcm-instruments-dsc2500-user-manual.pdf"
_DSC_SETUP = "Discovery DSC 2500 simulation settings"
_ITC_BR = ("Malvern Panalytical MicroCal PEAQ-ITC brochure PN12309 (Automated and standard columns), "
           "https://www.malvernpanalytical.com/en/products/product-range/microcal-range/microcal-itc-range/microcal-peaq-itc-automated")
_ITC_T = "Malvern Panalytical TN240816, method development VP-ITC to PEAQ-ITC"
_ITC_G = "MicroCal PEAQ-ITC Getting Started MAN0578-01-EN-00, predefined method 19 Injections"
_ITC_SETUP = "MicroCal PEAQ-ITC simulation settings"
_DLS_SS = "Wyatt DynaPro Plate Reader III specification sheet W3400C"
_DLS_UG = "Wyatt DYNAMICS User's Guide M1400 Rev K (instrument parameters, data filters, datalog columns)"
_DLS_PL = "Wyatt microwell plate list M3102H (minimum volumes and temperature ranges)"
_UNCLE_BR = "Unchained Labs Uncle brochure Rev G, https://unchainedlabs.com/wp-content/uploads/2022/07/UNcle_brochure_RevG.pdf"
_UNCLE_AN = "Unchained Labs app note 'Uncle stays hot for proteins' and tech note 'Meet our Uncle' rev E"
_MAURICE = ("Bio-Techne ProteinSimple Maurice product pages and application notes (search snippets only; the vendor "
            "pages could not be read, so every Maurice value is unverified)")
_PROJECT = "choice of this project for the synthetic standard; no vendor value; can be calibrated with a reference run"


def _e(value, unit, evidence, source, affects):
    return {"value": value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}


PARAMETERS = {
    # lab and clock
    "lab.ambient_temperature_c": _e(22.0, "°C", "assumption", "room temperature of the virtual lab, as plate_devices and analytical_devices",
                                    "台面样品的温度"),
    "thermal.sample_tau_s": _e(5.0, "s", "assumption",
                               "first-order lag of a few-microlitre sample (pan, cuvette, cell) behind its controlled holder; "
                               "order of magnitude of the pan capacity over the sensor conductance in the DSC simulation "
                               "(0.1 J/K over 0.04 W/K); one value for every station position",
                               "样品温度滞后于程序温度：扫描越快表观转变温度越高"),
    "thermal.grid_step_s": _e(2.0, "s", "assumption",
                              "temperature and reaction grid of the station clock (numerical resolution chosen by this project, "
                              "short against the 0.1 to 10 °C/min ramps: at most 0.33 °C per step)",
                              "热过程积分网格"),
    # protein A as a synthetic standard (properties the existing M6 component does not carry)
    "protein_a.molar_mass_g_mol": _e(50000.0, "g/mol", "assumption", _PROJECT + "; a monomeric globular protein",
                                     "质量浓度换算为摩尔浓度（ITC、SPR、DSC 焓）"),
    "protein_a.sites": _e(1.0, "1", "assumption", _PROJECT, "每个有活性的蛋白 A 结合配体 L 的位点数"),
    "protein_a.rh_native_nm": _e(3.2, "nm", "assumption", "globular proteins of 50 to 70 kDa have Rh near 3 to 3.5 nm (Wilkins et al. "
                                 "1999, doi:10.1021/bi991765q, Rh = 4.75 N^0.29 Å)", "天然单体的流体力学半径"),
    "protein_a.rh_unfolded_nm": _e(6.5, "nm", "assumption", "denatured chains, Rh = 2.21 N^0.57 Å (Wilkins et al. 1999)",
                                   "展开单体的流体力学半径"),
    "protein_a.rh_fragment_nm": _e(2.4, "nm", "assumption", _PROJECT + "; a half-size fragment", "片段的流体力学半径"),
    "protein_a.rh_aggregate_nm": _e(60.0, "nm", "assumption", _PROJECT + "; thermally induced aggregates of tens of nanometres",
                                    "聚集体的流体力学半径（DLS 和 SLS）"),
    "protein_a.fragment_mass_ratio": _e(0.5, "1", "assumption", _PROJECT, "片段与单体的分子量比（CE-SDS 迁移和 DLS）"),
    "protein_a.bcm_native_nm": _e(345.0, "nm", "assumption", "tryptophan emission of a buried site near 330 nm gives a barycentric mean "
                                  "near 345 nm over 300 to 430 nm; " + _UNCLE_AN, "天然态荧光重心"),
    "protein_a.bcm_unfolded_nm": _e(357.0, "nm", "assumption", "solvent-exposed tryptophan near 350 nm; " + _UNCLE_AN,
                                    "展开态和聚集态的荧光重心"),
    "protein_a.pi_main": _e(7.20, "pH", "assumption", _PROJECT, "iCIEF 主峰等电点"),
    "protein_a.acidic_share": _e(0.18, "1", "assumption", _PROJECT + "; typical of a recombinant protein lot", "完整蛋白中的酸性变体比例"),
    "protein_a.basic_share": _e(0.07, "1", "assumption", _PROJECT, "完整蛋白中的碱性变体比例"),
    "protein_a.acidic_shift": _e(0.15, "pH", "assumption", _PROJECT, "酸性变体与主峰的 pI 差"),
    "protein_a.basic_shift": _e(0.18, "pH", "assumption", _PROJECT, "碱性变体与主峰的 pI 差"),
    "protein_a.fragment_pi_shift": _e(0.30, "pH", "assumption", _PROJECT + "; degradation products assumed to focus on the acidic side",
                                      "片段的 pI 偏移（并入酸性区）"),
    # thermal aggregation (new rule of this module, on the clock grid)
    "aggregation.rate_at_tm_per_s": _e(5e-4, "1/s", "assumption", "Lumry-Eyring scheme N <-> U -> A (Sanchez-Ruiz 1992, "
                                       "doi:10.1016/S0006-3495(92)81911-8); rate at tm_c and the reference concentration chosen so "
                                       "that the SLS onset lies about 2 °C above Tm at 1 °C/min and 1 mg/mL",
                                       "展开蛋白的热聚集速率"),
    "aggregation.activation_kj_mol": _e(300.0, "kJ/mol", "assumption", "apparent activation energies of thermal protein aggregation of "
                                        "a few hundred kJ/mol (Roberts 2007, doi:10.1002/bit.21627)", "聚集速率的温度敏感性"),
    "aggregation.reference_ng_ul": _e(1000.0, "ng/µL", "assumption", "pseudo-first order in protein concentration around 1 mg/mL "
                                      "(Roberts 2007)", "浓度越高聚集越快"),
    # SPR (Biacore T200)
    "spr.flow_cell_height_m": _e(40e-6, "m", "spec", _BIACORE_DS + "; flow cells about 0.06 µL, height about 40 µm", "传质系数"),
    "spr.flow_cell_width_m": _e(0.5e-3, "m", "assumption", _BIACORE_SETUP + " ENG flow_cell_width_m (area from the documented volume and height)",
                                "传质系数"),
    "spr.flow_cell_length_m": _e(3.0e-3, "m", "assumption", _BIACORE_SETUP + " ENG flow_cell_length_m", "传质系数"),
    "spr.ru_per_pg_mm2": _e(1.0, "RU/(pg/mm²)", "spec", _BIACORE_IH + ": 1 RU corresponds to about 1 pg/mm² of protein on CM5",
                            "固定化质量与响应单位换算"),
    "spr.flow_cell_area_mm2": _e(1.5, "mm²", "assumption", "0.06 µL over 40 µm height (" + _BIACORE_DS + ")", "固定化质量与响应单位换算"),
    "spr.coupling_activity": _e(0.7, "1", "assumption", "random orientation of amine-coupled ligands leaves part of the sites accessible; "
                                "Sensor Surface Handbook BR-1005-71 (not read); " + _PROJECT, "固定化后保留活性的比例（Rmax）"),
    "spr.coupling_ru_per_ng_ul_s": _e(0.3, "RU/((ng/µL) s)", "assumption", _BIACORE_SETUP + " electrostatic pre-concentration and coupling, "
                                      "lumped into one rate; " + _PROJECT, "固定化向导达到目标水平所需的接触时间"),
    "spr.bulk_ru_per_g_l": _e(150.0, "RU/(g/L)", "assumption", "1 RU = 1e-6 RIU and dn/dc of about 0.15 to 0.19 mL/g for solutes "
                              "(Biacore Sensor Surface Handbook; " + _BIACORE_SETUP + " solution_optics)", "进样期的体折射率阶跃"),
    "spr.excluded_volume_per_ru": _e(2e-6, "1/RU", "assumption", _BIACORE_SETUP + " excluded-volume effect of the immobilized ligand",
                                     "参比扣除后残留的体折射率差"),
    "spr.noise_ru": _e(0.03, "RU", "spec", _BIACORE_DS + ": baseline noise typically < 0.03 RU RMS", "传感图噪声"),
    "spr.drift_ru_min": _e(0.3, "RU/min", "spec", _BIACORE_DS + ": drift typically < 0.3 RU/min; each run draws a drift up to this value",
                           "传感图漂移（两通道共有）"),
    "spr.regeneration_tau_s": _e(4.0, "s", "assumption", _BIACORE_SETUP + " regeneration strength; " + _PROJECT,
                                 "再生接触时间越长，残留结合越少"),
    "spr.regeneration_damage": _e(0.003, "1", "assumption", _BIACORE_SETUP + " ligand damage per regeneration; " + _PROJECT,
                                  "每次再生损失的配体活性"),
    "spr.extra_sample_ul": _e(25.0, "µL", "spec", _BIACORE_SH + ": High performance injections consume 25 µL more than the injected volume",
                              "每次进样从孔中多取的体积"),
    "spr.integration_step_s": _e(0.1, "s", "assumption", _BIACORE_SETUP + " fixed 0.1 s grid", "传感图积分步长"),
    # DSC 2500
    "dsc.noise_uw": _e(0.1, "µW", "assumption", "DSC 2500 sensitivity < 0.2 µW (facility page, unverified); noise SD taken as half",
                       "热流噪声"),
    "dsc.baseline_flatness_uw": _e(5.0, "µW", "spec", _DSC_BR + ": baseline flatness <= 5 µW from -50 to 300 °C; each run draws a "
                                   "linear baseline bow up to this value over the scan", "基线弯曲"),
    "dsc.equilibrate_rate_c_min": _e(20.0, "°C/min", "assumption", "Equilibrate moves the cell at a fast controlled rate; " + _PROJECT,
                                     "Equilibrate 段的升降温速率"),
    "dsc.equilibrate_hold_s": _e(60.0, "s", "assumption", _PROJECT + "; the cell is held until the sample settles", "Equilibrate 段的稳定时间"),
    "dsc.load_s": _e(60.0, "s", "assumption", "autosampler LOAD and UNLOAD of a pan (simulated DSC 2500 sampler speed 0.05 m/s); "
                     + _PROJECT, "自动进样器装卸样品盘的时间"),
    "dsc.hermetic_max_c": _e(133.0, "°C", "spec", _DSC_BR + ": Tzero hermetic aluminium pans for pressures up to 300 kPa; water "
                             "reaches 300 kPa vapour pressure at 133.5 °C (steam tables)", "含水样品盘的最高温度"),
    "dsc.detection_sigma": _e(5.0, "1", "assumption", _PROJECT + "; a transition is reported when the peak exceeds 5 noise SD",
                              "报告转变的阈值"),
    "dsc.baseline_window_c": _e(12.0, "°C", "assumption", "automatic analysis of this project: linear baseline through the means of 2 °C "
                                "windows at peak temperature -12 and +12 °C (clipped to the segment); TRIOS lets the user pick limits",
                                "积分基线的位置"),
    "dsc.lid_actuation_s": _e(2.0, "s", "assumption", "synthetic autosampler cell-lid open/close actuation time",
                              "DSC 炉盖开合耗时"),
    "dsc.min_purge_flow_ml_min": _e(20.0, "mL/min", "assumption", _DSC_NW + ": recommended purge is 50 mL/min N2; below 20 mL/min assumed "
                                    "insufficient to sweep ambient oxygen", "抑制氧化所需的最低吹扫流量"),
    "dsc.unpurged_baseline_offset_mw": _e(0.6, "mW", "assumption", "synthetic heat-flow baseline offset when cell lid is open or unpurged",
                                          "未关盖或未吹扫时的基线偏移"),
    "dsc.unpurged_noise_multiplier": _e(5.0, "1", "assumption", "synthetic noise multiplier when cell lid is open or unpurged",
                                        "未关盖或未吹扫时的基线噪声放大倍数"),
    "dsc.oxidation_onset_c": _e(60.0, "°C", "assumption", "synthetic oxidative onset above 60 °C under air/unpurged cell",
                                "未吹扫氧化放热起始温度"),
    "dsc.oxidation_peak_c": _e(78.0, "°C", "assumption", "synthetic oxidative exotherm peak center inside standard protein scan",
                               "氧化放热峰中心温度"),
    "dsc.oxidation_sigma_c": _e(4.5, "°C", "assumption", "synthetic Gaussian width of the oxidative exotherm",
                                "氧化放热峰宽度"),
    "dsc.oxidation_peak_mw": _e(2.4, "mW", "assumption", "synthetic exothermic oxidative peak amplitude (negative in endothermic-up DSC)",
                                "氧化放热峰幅度"),
    "dsc.nonhermetic_evap_onset_c": _e(95.0, "°C", "assumption", "aqueous evaporation onset when using non-hermetic pans near 100 °C",
                                       "非气密盘溶剂挥发起始温度"),
    "dsc.nonhermetic_evap_mw": _e(2.2, "mW", "assumption", "synthetic endothermic solvent-loss peak amplitude for non-hermetic pans",
                                  "非气密盘溶剂挥发吸热峰幅度"),
    "dsc.purge_gas_choices": {"choices": ("nitrogen", "helium", "argon", "air"), "unit": "-", "evidence": "spec",
                              "source": _DSC_NW + ": standard N2 purge gas; He, Ar and air options",
                              "affects": "可选吹扫气体种类"},
    "dsc.purge_flow_ml_min": {"range": (0.0, 200.0), "unit": "mL/min", "evidence": "spec",
                              "source": _DSC_NW + ": cell purge gas flow rate range (recommended 50 mL/min N2)",
                              "affects": "吹扫气体流量可设范围"},
    "dsc.pan_type_choices": {"choices": ("tzero_hermetic", "tzero_standard", "tzero_pinhole"), "unit": "-", "evidence": "spec",
                             "source": _DSC_BR + ": TA Tzero Hermetic, Standard and Pinhole pans",
                             "affects": "可选 DSC 样品盘类型"},
    # ITC (PEAQ-ITC Automated)
    "itc.cell_volume_ul": _e(200.0, "µL", "spec", _ITC_BR + ": cell volume 200 µL", "滴定池活性体积"),
    "itc.syringe_volume_ul": _e(40.0, "µL", "spec", _ITC_BR + ": injection syringe 40 µL", "注射器容量（总注射体积上限）"),
    "itc.cell_load_ul": _e(370.0, "µL", "spec", _ITC_BR + ": sample volume 370 µL (Automated)", "每个实验从样品孔吸取的体积"),
    "itc.syringe_load_ul": _e(75.0, "µL", "spec", _ITC_T + ": 75 µL needed to fill the 40 µL syringe", "每个实验从滴定剂孔吸取的体积"),
    "itc.tray_temperature_c": _e(4.0, "°C", "spec", _ITC_BR + ": sample tray 4 °C ± 2 °C", "样品盘温度"),
    "itc.noise_ucal_s": _e(0.00015, "µcal/s", "spec", _ITC_BR + ": noise 0.15 ncal/s", "差示功率噪声"),
    "itc.response_high_s": _e(8.0, "s", "spec", _ITC_BR + ": response time 8 s, time to 63 % of the peak height (High feedback)",
                              "高反馈的响应时间"),
    "itc.response_low_s": _e(20.0, "s", "assumption", _ITC_SETUP + " response time of Low feedback", "低反馈的响应时间"),
    "itc.response_none_s": _e(60.0, "s", "assumption", _ITC_SETUP + " response time without feedback (passive)", "无反馈的响应时间"),
    "itc.baseline_window_s": _e(10.0, "s", "assumption", _ITC_SETUP + " BASE_WIN: means of the 10 s before each injection", "积分基线窗口"),
    "itc.record_dt_s": _e(1.0, "s", "assumption", _ITC_SETUP + " REC_DT recorded data period", "差示功率采样间隔"),
    "itc.automation_s": _e(600.0, "s", "assumption", "loading and washing between experiments; the brochure gives up to 42 "
                           "experiments in 24 h for short methods (" + _ITC_BR + ")", "每个实验的装样和清洗时间"),
    "itc.drift_ucal_s_h": _e(0.02, "µcal/s per h", "assumption", _ITC_SETUP + " baseline drift; each experiment draws a drift up to this value",
                             "差示功率基线漂移"),
    "itc.second_injection_min_ucal": _e(1.5, "µcal", "spec", _ITC_G + ": the second injection's heat should exceed 1.5 µcal",
                                        "数据质量分箱"),
    # DLS (DynaPro Plate Reader III)
    "dls.laser_nm": _e(830.0, "nm", "spec", _DLS_SS + ": laser 830 nm", "散射矢量"),
    "dls.angle_deg": _e(158.0, "°", "assumption", "back-scatter detection; 158 degrees is given for the Plate Reader II (Cardiff "
                        "facility page, unverified for the III)", "散射矢量"),
    "dls.viscosity_mpa_s_25c": _e(0.890, "mPa s", "measured", "viscosity of water at 25 °C (IAPWS)", "Stokes-Einstein 换算"),
    "dls.min_signal_mg_ml_da": _e(1750.0, "mg/mL·Da", "spec", _DLS_SS + ": DLS minimum 0.125 mg/mL lysozyme (14 kDa); the product "
                                  "concentration x molar mass at which the correlation amplitude halves", "低浓度时相关函数振幅降低"),
    "dls.amplitude_max": _e(1.6, "1", "assumption", _DLS_UG + ": a good monomodal ACF has amplitude about 1.1 to 2.0", "相关函数振幅"),
    "dls.radius_cv_ref": _e(0.03, "1", "assumption", _PROJECT + "; cumulant radius scatter for a 5 s acquisition at full signal",
                            "单次采集半径的随机误差"),
    "dls.dust_probability": _e(0.08, "1", "assumption", _DLS_UG + ": bad ACFs may be due to dust; probability per acquisition for an "
                               "unfiltered aqueous sample; " + _PROJECT, "灰尘事件的发生概率"),
    "dls.dust_sos": _e(800.0, "1", "assumption", _PROJECT + "; sum of squares of a dust-hit acquisition, above the example "
                       "Maximum SOS of 100 in the user's guide", "灰尘采集的拟合残差"),
    "dls.dust_radius_factor": _e(3.0, "1", "assumption", _PROJECT, "灰尘采集的表观半径放大倍数"),
    "dls.heterodyne_fraction": _e(0.4, "1", "assumption", "stray light from the meniscus and the well bottom of an underfilled well mixes "
                                  "with the scattered light (Wyatt patent US9347869); " + _PROJECT, "低体积孔的外差比例：半径偏大、振幅偏低"),
    "dls.read_overhead_s": _e(2.0, "s", "assumption", _PROJECT + "; stage move and auto-attenuation per well", "每孔额外时间"),
    "dls.max_count_rate": _e(2e6, "cnt/s", "assumption", _PROJECT + "; detector linear range", "未开自动衰减时的计数饱和"),
    "dls.counts_per_mg_ml_da": _e(1.2, "cnt/s per (mg/mL·Da)", "assumption", _PROJECT + "; at 100 % laser power and no attenuation",
                                  "散射计数率"),
    # Uncle
    "uncle.measurement_interval_c": _e(0.5, "°C", "assumption", _PROJECT + "; Uncle records every sample repeatedly during the ramp",
                                       "热扫描中的采样间隔"),
    "uncle.bcm_noise_nm": _e(0.03, "nm", "assumption", _PROJECT, "荧光重心噪声"),
    "uncle.sls_noise_rel": _e(0.01, "1", "assumption", _PROJECT, "SLS 相对噪声"),
    "uncle.sls_angle_deg": _e(90.0, "°", "assumption", _PROJECT + "; detection angle of the SLS channels not published", "SLS 形状因子"),
    "uncle.dls_laser_nm": _e(660.0, "nm", "spec", _UNCLE_BR + ": DLS laser diode 660 nm", "DLS 散射矢量"),
    "uncle.dls_angle_deg": _e(90.0, "°", "assumption", _PROJECT + "; detection angle not published", "DLS 散射矢量"),
    "uncle.onset_fraction": _e(0.1, "1", "assumption", "analysis rule of this project: onset where the signal has risen by 10 % of the "
                               "total rise (Uncle Analysis algorithm not published)", "Tonset 和 Tagg 的定义"),
    # Maurice
    "maurice.load_ul": _e(10.0, "µL", "assumption", _MAURICE + "; sample drawn per injection", "每次进样消耗的样品体积"),
    "maurice.min_well_ul": _e(50.0, "µL", "assumption", _MAURICE + "; minimum volume per plate well", "孔中最低体积"),
    "maurice.cief_overhead_s": _e(90.0, "s", "assumption", _MAURICE + "; load and image per sample", "每个 iCIEF 样品的额外时间"),
    "maurice.cesds_overhead_s": _e(180.0, "s", "assumption", _MAURICE + "; capillary conditioning per sample", "每个 CE-SDS 样品的额外时间"),
    "maurice.focus_tau_s": _e(120.0, "s", "assumption", _PROJECT + "; focusing completes within minutes at 3000 V", "聚焦时间不足时峰变宽"),
    "maurice.pi_sigma_focused": _e(0.025, "pH", "assumption", _PROJECT, "完全聚焦时的峰宽"),
    "maurice.pi_sigma_unfocused": _e(0.40, "pH", "assumption", _PROJECT, "未聚焦时的峰宽"),
    "maurice.lod_abs_ug_ml": _e(3.0, "µg/mL", "assumption", _MAURICE + "; LOD 3.0 µg/mL by absorbance for a mAb", "吸光度检出限"),
    "maurice.lod_nf_ug_ml": _e(0.7, "µg/mL", "assumption", _MAURICE + "; LOD 0.7 µg/mL by native fluorescence", "天然荧光检出限"),
    "maurice.cesds_reference_min": _e(25.0, "min", "assumption", _MAURICE + "; separation time of 25 min for reduced IgG",
                                      "迁移时间换算的参考分离时间"),
    "maurice.cesds_main_fraction": _e(0.55, "1", "assumption", _PROJECT + "; migration of the 50 kDa main peak as a fraction of the "
                                      "separation time at 5750 V", "主峰迁移时间"),
    "maurice.cesds_sigma_min": _e(0.08, "min", "assumption", _PROJECT, "CE-SDS 峰宽"),
}


def _p(name):
    return PARAMETERS[name]["value"]


# ---------------------------------------------------------------- new components

sample_state.register(sample_state.ComponentType(
    LIGAND, "solute", "nmol",
    properties={"molar_mass_g_mol": 350.0, "ka_per_m_s": 1.0e5, "kd_per_s": 1.0e-2, "binding_dh_kj_mol": -40.0,
                "dilution_dh_kj_mol": -0.3},
    property_bounds={"molar_mass_g_mol": (50.0, 5000.0), "ka_per_m_s": (1.0, 1e10), "kd_per_s": (1e-7, 10.0),
                     "binding_dh_kj_mol": (-500.0, 500.0), "dilution_dh_kj_mol": (-50.0, 50.0)},
    description=("Synthetic small-molecule ligand X of protein A: molar mass, association and dissociation rate constants "
                 "at 25 °C, binding enthalpy per mole of complex and heat of dilution per mole injected.")))
sample_state.register(sample_state.ComponentType(
    REGENERATION, "solute", "µL", description="Generic SPR regeneration solution (10 mM glycine-HCl pH 1.5), as a volume."))
LIGAND_DEFAULTS = dict(sample_state.component_type(LIGAND).properties)

# ---------------------------------------------------------------- carriers

_BIOPHYSICS_CARRIER_FORMATS = labware.family_carrier_formats("biophysics")
_LEGACY_FORMAT_DESCRIPTIONS = {
    "microplate_96": "96-well microplate",
}
FORMATS = {
    # format: (wells, capacity µL, well bottom area mm², description)
    name: (
        spec.well_names,
        spec.well_capacity_ul,
        spec.well_area_mm2,
        _LEGACY_FORMAT_DESCRIPTIONS.get(name, spec.description),
    )
    for name, spec in _BIOPHYSICS_CARRIER_FORMATS.items()
}
DLS_MIN_VOLUME_UL = {"halfarea_96": 100.0, "microplate_384": 20.0, "microplate_96": 100.0}  # Wyatt plate list M3102H
