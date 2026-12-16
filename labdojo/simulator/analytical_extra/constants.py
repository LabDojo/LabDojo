"""Batch 5a analytical instruments: metadata, parameter evidence table, and shared sample-state components."""

import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import physchem_devices as pc  # batch-4 solid components (CHNS samples)
from labdojo.simulator import sample_state


ASSETS = ("thermo_dionexintegrion", "agilent_1260sfc", "shimadzu_icpms2030", "elementar_varioel", "shimadzu_tocl",
          "biotage_extrahera")
CATALOG_FILE = ROOT / "analytical_extra_assets.toml"
with CATALOG_FILE.open("rb") as _source:
    CATALOG = tomllib.load(_source)["instruments"]

F_C_MOL = 96485.33212
R_GAS = 8.314462618

# ---------------------------------------------------------------- sources
_IC_SETUP = "Dionex Integrion simulation settings"
_ION_DATA = ("ChemLab-Assets assets/expansion_batch03/t3_analytical/thermo_dionexintegrion/ion_library.json (dataset 3b67020d): "
              "USGS PHREEQC phreeqc.dat -dw at 298.15 K, lambda = z^2 F^2 D / (R T)")
_SFC_SETUP = "Agilent SFC simulation settings"
_SFC_SPEC = "Agilent LC help, Specifications of the 1260 Infinity III SFC System (lc.help.agilent.com), as transcribed in " + _SFC_SETUP
_ICP_SETUP = "Shimadzu ICPMS-2030 simulation settings"
_ICP_SPEC = "Shimadzu ICPMS-2030 brochure C113-E018F and installation guide C10G-E089, as transcribed in " + _ICP_SETUP
_EA_SETUP = "Elementar vario EL cube simulation settings"
_EA_SPEC = "Elementar vario EL cube product page and flyer Art.-No. 19.00-5201 (11/2019), as transcribed in " + _EA_SETUP
_TOC_SETUP = "Shimadzu TOC-L simulation settings"
_TOC_SPEC = "Shimadzu TOC-L specifications page and brochure C391-E079H, as transcribed in " + _TOC_SETUP
_SPE_SETUP = "Biotage Extrahera simulation settings"
_SPE_MAN = "Biotage Extrahera user manual P/N 414158, as transcribed in " + _SPE_SETUP
_IUPAC = "IUPAC 2013 isotopic abundances and CIAAW standard atomic weights (measured)"
_NIST_IE = "NIST Atomic Spectra Database, first ionization energies (measured)"
_SYNTH = "synthetic neutral material of this project; a self-consistent assumption, no real compound"
_ASSUME = "project assumption; calibratable with reference standards on the real instrument"


def _e(value, unit, evidence, source, affects):
    kind = "range" if isinstance(value, tuple) and len(value) == 2 and all(type(v) in (int, float) for v in value) else "value"
    return {kind: value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}


PARAMETERS = {
    # ------------------------------------------------ Dionex Integrion HPIC (RFIC)
    "ic.flow_ml_min": _e((0.001, 5.0), "mL/min", "spec", "Thermo Scientific Dionex Integrion HPIC specifications: pump flow 0.001 to 5.0 mL/min",
                         "泵流速可设范围"),
    "ic.rfic_flow_ml_min": _e((0.1, 3.0), "mL/min", "spec", f"{_IC_SETUP} _check_method RFIC_FLOW_RANGE", "淋洗液发生器工作时的流速范围"),
    "ic.eluent_mm": _e((0.1, 100.0), "mM", "spec", f"{_IC_SETUP} METHOD eluent_mol_m3 0.1 to 100", "KOH 淋洗液浓度范围"),
    "ic.egc_max_mm_ml_min": _e(100.0, "mM·mL/min", "assumption",
                               "EGC 500 KOH: highest concentration falls as 100 mM x 1 mL/min / flow above 1 mL/min (Thermo EGC operating "
                               "range; the product rule is not checked against the manual text)", "高流速下可产生的最高浓度"),
    "ic.pressure_limit_psi": _e(5000.0, "psi", "spec", f"{_IC_SETUP} _check_method: 5000 psi with RFIC (6000 psi pump)", "系统压力上限"),
    "ic.column_temperature_c": _e((30.0, 80.0), "°C", "spec", f"{_IC_SETUP} temperature.set: column 30 to 80 °C, not below ambient + 5 °C",
                                  "柱温范围"),
    "ic.column_above_ambient_c": _e(5.0, "°C", "spec", f"{_IC_SETUP} _check_method COLUMN_RANGE", "柱温下限高于室温的幅度"),
    "ic.cell_temperature_c": _e((7.0, 60.0), "°C above ambient, °C", "spec", f"{_IC_SETUP} temperature.set: CD cell ambient + 7 °C to 60 °C",
                                "电导池温度范围"),
    "ic.true_temperature_coefficient": _e(1.7, "%/°C", "assumption", f"{_IC_SETUP} ALPHA_TRUE_PCT = 1.7 (typical electrolyte coefficient)",
                                          "温度补偿系数与真实系数不符时读数偏差"),
    "ic.rise_times_s": _e((0.0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0), "s", "spec", f"{_IC_SETUP} RISE_TIMES (operator's manual)",
                          "检测器上升时间设置"),
    "ic.faraday_per_mm_ml_min_ma": _e(F_C_MOL * 1e-6 / 60 * 1000, "mA per (mM·mL/min)", "measured", "Faraday constant, CODATA 2018",
                                      "完全抑制所需的理论电流"),
    "ic.suppressor_current_factor": _e(2.47, "mA per (mM·mL/min)", "spec",
                                       "Thermo Scientific Dionex suppressor manuals: recommended current = 2.47 x eluent mM x flow mL/min",
                                       "推荐电流；本模型以 1.608/2.47 作为抑制器电流效率"),
    "ic.suppressor_current_ma": _e((0.0, 500.0), "mA", "assumption", "ADRS 600 (4 mm) current setting range assumed 0 to 500 mA",
                                   "抑制器电流可设范围"),
    "ic.excess_current_noise": _e(0.2, "1", "assumption", "relative noise increase per unit of current above the requirement", "电流过大噪声升高"),
    "ic.vial_positions": _e(120, "vials", "assumption", "autosampler with 1.5 mL vial trays; capacity not checked against the AS-AP manual",
                            "进样盘位数"),
    "ic.vial_capacity_ul": _e(1500.0, "µL", "assumption", "1.5 mL polypropylene vials", "进样瓶容量"),
    "ic.injection_cycle_s": _e(60.0, "s", "assumption", "autosampler loop fill and flush before each injection", "每针占用时间"),
    "ic.column_volume_ml": _e(3.14, "mL", "spec", "IonPac AS18 4 x 250 mm, from the column name", "柱体积"),
    "ic.column_porosity": _e(0.45, "1", "assumption", "total porosity of the latex-agglomerated anion exchanger", "死体积"),
    "ic.particle_um": _e(7.5, "µm", "spec", "IonPac AS18 (4 x 250 mm) particle diameter 7.5 µm (column data)", "柱效"),
    "ic.delay_volume_ul": _e(300.0, "µL", "assumption", "eluent generator to column head volume", "梯度延迟"),
    "ic.reference_eluent_mm": _e(23.0, "mM", "spec", "IonPac AS18 standard conditions 23 mM KOH, 1 mL/min, 30 °C (column data)",
                                 "保留常数的参考浓度"),
    "ic.pressure_psi_at_1ml": _e(2200.0, "psi", "assumption", "system pressure with the AS18 4 mm column at 1 mL/min, 30 °C", "柱压"),
    "ic.noise_us_cm": _e(5e-4, "µS/cm", "assumption", "suppressed conductivity noise (SD) at 0.5 s rise time", "基线噪声"),
    "ic.drift_us_cm_h": _e(0.01, "µS/cm/h", "assumption", "baseline drift bound (hidden draw)", "基线漂移"),
    "ic.water_background_us_cm": _e(0.6, "µS/cm", "assumption", "suppressed background of electrolytically generated KOH", "背景电导"),
    "ic.carbonate_dissociation": _e(0.05, "1", "assumption", "share of suppressed carbonate (carbonic acid) that conducts", "碳酸盐峰很小"),
    "ic.carryover_fraction": _e(1e-4, "1", "assumption", "autosampler carry-over to the next injection", "残留"),
    "ic.purge_min_volume_ml": _e(3.0, "mL", "assumption", "synthetic eluent purge volume required to clear entrained air from Integrion lines", "IC 排空灌注达标所需最小体积"),
    "ic.equilibration_min_cv": _e(5.0, "column volumes", "assumption", "synthetic AS18 baseline stabilization target in column volumes", "IC 柱平衡达标所需最小柱体积"),
    "ic.suppressor_actuation_s": _e(2.0, "s", "assumption", "synthetic electrolytic suppressor switching stabilization delay", "抑制器切换耗时"),
    "ic.unpurged_noise_multiplier": _e(20.0, "1", "assumption", "synthetic conductivity noise amplification when pump/eluent lines contain air bubbles", "未灌注时基线噪声放大倍数"),
    "ic.unpurged_spike_us_cm": _e(0.5, "µS/cm", "assumption", "synthetic conductivity bubble spike amplitude when unpurged", "未灌注时气泡尖峰幅度"),
    "ic.unequilibrated_drift_us_cm_min": _e(0.15, "µS/cm/min", "assumption", "synthetic conductivity baseline drift before column equilibration", "未平衡时基线漂移速率"),
    # ------------------------------------------------ 1260 Infinity III SFC
    "sfc.flow_ml_min": _e((0.001, 5.0), "mL/min", "spec", f"{_SFC_SPEC}: G4782A flow 0.001 to 5 mL/min", "流速范围"),
    "sfc.pressure_limit_bar": _e(600.0, "bar", "spec", f"{_SFC_SPEC}: pump 600 bar", "泵压上限"),
    "sfc.bpr_bar": _e((100.0, 400.0), "bar", "spec", f"{_SFC_SPEC}: BPR G4301A 100 to 400 bar", "背压范围"),
    "sfc.bpr_temperature_c": _e((40.0, 70.0), "°C", "spec", f"{_SFC_SPEC}: BPR heater 40 to 70 °C", "背压阀温度"),
    "sfc.injection_volume_ul": _e((0.1, 90.0), "µL", "spec", f"{_SFC_SPEC}: G4767A 0.1 to 90 µL in 0.1 µL steps", "进样体积"),
    "sfc.injection_cycle_s": _e(13.0, "s", "spec", f"{_SFC_SPEC}: injection cycle 13 s", "每针占用时间"),
    "sfc.column_temperature_max_c": _e(85.0, "°C", "spec", f"{_SFC_SPEC}: G7116A up to 85 °C, 10 °C below ambient (minimum 4 °C)", "柱温上限"),
    "sfc.vial_positions": _e(432, "vials", "spec", f"{_SFC_SPEC}: 4 drawers x 108 positions of 2 mL vials", "进样盘位数"),
    "sfc.wavelength_nm": _e((190, 950), "nm", "spec", f"{_SFC_SPEC}: DAD G7115A 190 to 950 nm", "检测波长"),
    "sfc.dad_noise_au": _e(0.7e-5, "AU", "spec", f"{_SFC_SPEC}: DAD noise 0.7e-5 AU", "基线噪声"),
    "sfc.dad_drift_au_h": _e(0.9e-3, "AU/h", "spec", f"{_SFC_SPEC}: DAD drift 0.9e-3 AU/h", "漂移上限（隐藏抽样）"),
    "sfc.flow_cell_path_cm": _e(1.0, "cm", "spec", f"{_SFC_SPEC}: high-pressure flow cell 10 mm, 13 µL, 400 bar", "光程"),
    "sfc.delay_volume_ul": _e((600.0, 900.0), "µL", "spec", f"{_SFC_SPEC}: delay volume 600 to 900 µL with back pressure (simulation assumes a linear mapping)",
                              "梯度延迟体积"),
    "sfc.co2_critical": _e((304.1282, 7.3773e6, 0.22394), "K, Pa, 1", "measured", f"{_SFC_SETUP} CO2_TC, CO2_PC, CO2_OMEGA (NIST WebBook, Span and Wagner 1996)",
                           "CO2 密度（Peng-Robinson）"),
    "sfc.reference_density_point": _e((313.15, 13e6), "K, Pa", "assumption", f"{_SFC_SETUP} REF_COLUMN_K, REF_BPR_PA", "密度项的参考点"),
    "sfc.density_coefficient": _e(2.0, "1", "assumption", f"{_SFC_SETUP} DENSITY_COEFF", "密度越高保留越弱"),
    "sfc.modifier_slope": _e(1.5, "1", "assumption", f"{_SFC_SETUP} LOGLOG_SLOPE_M", "改性剂比例的保留斜率"),
    "sfc.phi_min": _e(0.01, "1", "assumption", f"{_SFC_SETUP} PHI_MIN", "改性剂比例下限"),
    "sfc.total_porosity": _e(0.65, "1", "assumption", f"{_SFC_SETUP} TOTAL_POROSITY", "死体积"),
    "sfc.bed_porosity": _e(0.40, "1", "assumption", f"{_SFC_SETUP} BED_POROSITY", "Kozeny-Carman 柱压"),
    "sfc.viscosity_pas": _e((6.5e-5, 5.44e-4), "Pa·s", "assumption", f"{_SFC_SETUP} ETA_CO2, ETA_MeOH", "流动相粘度"),
    "sfc.extra_column_pa_per_m3_s": _e(4e13, "Pa·s/m³", "assumption", f"{_SFC_SETUP} EXTRA_COLUMN_R", "柱外压降"),
    "sfc.plate_height_dp": _e(3.0, "particle diameters", "assumption", f"{_SFC_SETUP} PLATE_HEIGHT_DP", "柱效"),
    "sfc.enantioselectivity_enthalpy_kj_mol": _e(-2.0, "kJ/mol", "assumption",
                                                 "difference of the adsorption enthalpies of the two enantiomers on the chiral phase "
                                                 "(enthalpy-driven chiral recognition: selectivity falls as the column warms)",
                                                 "柱温升高手性选择性下降"),
    "sfc.carryover_fraction": _e(4e-5, "1", "assumption", "multisampler carry-over, as the 1260 Vialsampler specification", "残留"),
    "sfc.vial_capacity_ul": _e(2000.0, "µL", "spec", f"{_SFC_SPEC}: 2 mL vials", "进样瓶容量"),
    "sfc.purge_min_volume_ml": _e(4.0, "mL", "assumption", "synthetic modifier/CO2 pump prime volume required before SFC run", "SFC 排空灌注达标所需最小体积"),
    "sfc.equilibration_min_cv": _e(5.0, "column volumes", "assumption", "synthetic CO2 density and modifier equilibration target in column volumes", "SFC 柱与背压平衡所需最小柱体积"),
    "sfc.unpurged_noise_multiplier": _e(20.0, "1", "assumption", "synthetic DAD noise amplification from unpurged modifier/CO2 compressibility pulses", "未灌注时基线噪声放大倍数"),
    "sfc.unpurged_bubble_spike_mau": _e(50.0, "mAU", "assumption", "synthetic flow-cell bubble transient amplitude when SFC lines are unpurged", "未灌注时气泡尖峰幅度"),
    "sfc.unequilibrated_bpr_deficit_bar": _e(35.0, "bar", "assumption", "synthetic transient back-pressure lag reducing CO2 density before SFC equilibration", "未平衡时背压密度不足导致的保留漂移"),
    "sfc.unequilibrated_drift_mau_min": _e(1.2, "mAU/min", "assumption", "synthetic DAD baseline drift before SFC thermal/pressure equilibration", "未平衡时基线漂移速率"),
    # ------------------------------------------------ ICPMS-2030
    "icp.rf_power_w": _e((500.0, 1400.0), "W", "spec", f"{_ICP_SPEC}: 27 MHz, maximum 1.4 kW; method value 1.2 kW", "射频功率范围"),
    "icp.helium_ml_min": _e((0.0, 10.0), "mL/min", "spec", f"{_ICP_SPEC}: cell gas He 0 to 10 mL/min", "碰撞池氦气流量"),
    "icp.argon_total_l_min": _e(11.0, "L/min", "spec", f"{_ICP_SPEC}: total argon about 11 L/min", "氩气消耗（记录）"),
    "icp.uptake_ml_min": _e(0.6, "mL/min", "assumption", f"{_ICP_SETUP} plant uptake 1e-8 m^3/s", "样品消耗"),
    "icp.helium_analyte_loss_per_ml_min": _e(2e6 * 1e-6 / 60, "1/(mL/min)", "assumption", f"{_ICP_SETUP} helium_analyte_loss_s_m3 = 2e6",
                                             "氦气使分析离子损失"),
    "icp.helium_interference_loss_per_ml_min": _e(2e7 * 1e-6 / 60, "1/(mL/min)", "assumption", f"{_ICP_SETUP} helium_interference_loss_s_m3 = 2e7",
                                                  "氦气 KED 抑制多原子离子"),
    "icp.background_cps": _e(10.0, "cps", "assumption", f"{_ICP_SETUP} background_count_rate_s_inv = 10", "背景计数"),
    "icp.dead_time_ns": _e((25.0, 35.0), "ns", "assumption", "pulse-counting detector dead time (hidden draw); correction uses the nominal 30 ns",
                           "高计数率下的非线性"),
    "icp.nominal_dead_time_ns": _e(30.0, "ns", "assumption", "dead time used by the dead-time correction", "死时间校正"),
    "icp.saturation_cps": _e(5e6, "cps", "assumption", "observed rate above which the pulse detector is flagged saturated", "饱和标记"),
    "icp.sensitivity_cps_per_ug_l": _e(1e5, "cps per µg/L", "assumption",
                                       "count rate of a fully ionized 100 % abundant isotope at m/z 115 at 1400 W without cell gas", "灵敏度"),
    "icp.mass_response_exponent": _e(0.3, "1", "assumption", "ion transmission rises as (m/115)^0.3", "质量响应"),
    "icp.ion_temperature_k": _e((7500.0, 1.5), "K at 1200 W, K/W", "assumption", "plasma ionization temperature and its slope with RF power",
                                "Saha 电离度"),
    "icp.electron_density_cm3": _e(1e15, "cm^-3", "assumption", "electron number density of an argon ICP (Houk 1986 order of magnitude)",
                                   "Saha 电离度"),
    "icp.carrier_gas_optimum_l_min": _e((0.7, 0.25), "L/min, L/min", "assumption", "nebulizer gas optimum and Gaussian width of the sensitivity",
                                        "载气流量偏离最佳值时灵敏度下降"),
    "icp.matrix_tds_mg_l": _e(2000.0, "mg/L", "assumption", "dissolved solids that halve the signal at m/z 115 (space charge)", "基体抑制"),
    "icp.matrix_mass_exponent": _e(0.5, "1", "assumption", "light ions are suppressed more: factor (115/m)^0.5", "基体抑制随质量"),
    "icp.washin_tau_s": _e(8.0, "s", "assumption", "signal rise time after the sample reaches the nebulizer", "进样稳定时间不足时信号偏低"),
    "icp.memory_fraction": _e(0.02, "1", "assumption", "share of a sample left in the introduction system at the end of the uptake", "记忆效应"),
    "icp.memory_tau_s": _e(8.0, "s", "assumption", "washout time constant of most elements", "冲洗时间与记忆效应"),
    "icp.mercury_memory_tau_s": _e(60.0, "s", "assumption", "slow washout of mercury (adsorption in the spray chamber)", "汞的记忆效应"),
    "icp.interference_cps_per_mg_l": _e({"ArCl75": 1000.0, "ArCl77": 330.0, "ClO51": 300.0, "ClO53": 100.0, "ArC52": 500.0}, "cps per mg/L",
                                        "assumption", "polyatomic ion rates per mg/L of chloride or of carbon at 1400 W without cell gas",
                                        "多原子离子干扰"),
    "icp.vial_positions": _e(240, "vials", "assumption", "autosampler racks; capacity not checked against the AS-10 manual", "进样盘位数"),
    "icp.vial_capacity_ul": _e(15000.0, "µL", "assumption", "15 mL autosampler tubes", "进样管容量"),
    "icp.ignite_duration_s": _e(45.0, "s", "assumption", "synthetic argon torch purge and RF ignition stabilization duration", "ICP 等离子体点火稳定耗时"),
    "icp.tune_min_s": _e(60.0, "s", "assumption", "synthetic auto_tune ion-lens/torch optimization target duration", "自动调谐达标所需时长"),
    "icp.untuned_sensitivity_loss": _e(0.45, "1", "assumption", "synthetic signal sensitivity loss fraction before auto_tune optimization", "未调谐时的分析物信号衰减比例"),
    "icp.untuned_interference_multiplier": _e(4.0, "1", "assumption", "synthetic polyatomic oxide/chloride interference enhancement before auto_tune", "未调谐时的多原子干扰放大系数"),
    # ------------------------------------------------ vario EL cube
    "ea.furnace_max_c": _e(1200.0, "°C", "spec", f"{_EA_SPEC}: combustion and reduction furnaces up to 1200 °C", "炉温上限"),
    "ea.carousel_positions": _e(80, "positions", "spec", f"{_EA_SPEC}: 80-position carousel (slot_index 0 to 79)", "进样盘位数"),
    "ea.organic_mass_max_mg": _e(20.0, "mg", "spec", f"{_EA_SETUP} organic sample mass at most 20 mg", "有机样品质量上限"),
    "ea.element_limits_mg": _e({"C": 40.0, "H": 3.0, "N": 15.0, "S": 6.0}, "mg", "spec", f"{_EA_SETUP} ELEMENT_LIMITS", "单次燃烧的元素量上限"),
    "ea.oxygen_flow_ml_min": _e(30.0, "mL/min", "assumption", "oxygen flow during dosing", "供氧量 = 流量 x 时间"),
    "ea.tin_capsule_mg": _e(25.0, "mg", "assumption", "mass of a tin capsule; tin burns to SnO2 and takes oxygen", "锡舟耗氧"),
    "ea.combustion_rate": _e((0.15, 1150.0, 150.0), "1/s, °C, kJ/mol", "assumption",
                             "first-order conversion of carbon and sulfur: rate at the reference temperature and activation energy",
                             "燃烧温度和供氧时间不足时 C、S 偏低"),
    "ea.reduction_rate": _e((0.5, 850.0, 80.0), "1/s, °C, kJ/mol", "assumption", "NOx reduction on copper over a 10 s residence", "还原温度低时 N 偏低"),
    "ea.tcd_gain_counts_per_mg": _e({"N": 1.2e5, "C": 1.0e5, "H": 8.0e5, "S": 2.0e5}, "counts/mg", "assumption",
                                    f"{_EA_SETUP} tcd_gain (s/kg) C 1e5, H 8e5, N 1.2e5, S 2e5, re-expressed as counts per mg", "TCD 响应"),
    "ea.tcd_curvature_per_mg": _e({"N": 0.004, "C": 0.003, "H": 0.02, "S": 0.01}, "1/mg", "assumption",
                                  "TCD response flattens as area = g m (1 - b m)", "大样量时响应偏低"),
    "ea.capsule_blank_mg": _e({"N": 0.0015, "C": 0.0008, "H": 0.0004, "S": 0.0}, "mg", "assumption",
                              "element content of an empty capsule including trapped air", "空白"),
    "ea.release_min": _e({"N": 1.2, "C": 3.0, "H": 5.0, "S": 7.0}, "min", "assumption", "peak times of the purge-and-trap release sequence",
                         "TCD 峰顺序 N2、CO2、H2O、SO2"),
    "ea.cycle_s": _e(720.0, "s", "assumption", "analysis time per sample in CHNS mode", "每样分析时间"),
    "ea.tcd_noise_counts": _e(2.0, "counts per point", "assumption", "TCD baseline noise", "检出限"),
    "ea.blank_conditioning_s": _e(240.0, "s", "assumption", "synthetic combustion-tube and catalyst conditioning blank cycle duration",
                                  "燃烧管与催化柱空烧预处理耗时"),
    "ea.unconditioned_blank_mg": _e({"N": 0.08, "C": 0.25, "H": 0.0, "S": 0.0}, "mg", "assumption",
                                    "synthetic residual C/N contamination background in an unconditioned combustion/reduction path before blank conditioning",
                                    "未空烧预处理时引入的 C/N 本底偏差"),
    # ------------------------------------------------ TOC-L CSH
    "toc.injection_volume_ul": _e((10.0, 2000.0), "µL", "spec", f"{_TOC_SPEC}: injection 10 to 2000 µL", "进样体积"),
    "toc.dilution_factor": _e((1, 50), "1", "spec", f"{_TOC_SETUP} METHOD dilution_factor 1 to 50", "自动稀释倍数"),
    "toc.tc_range_mg_l": _e(30000.0, "mg/L", "spec", f"{_TOC_SPEC}: TC 0 to 30000 mg/L", "TC 量程"),
    "toc.ic_range_mg_l": _e(35000.0, "mg/L", "spec", f"{_TOC_SPEC}: IC 0 to 35000 mg/L", "IC 量程"),
    "toc.lod_ug_l": _e(4.0, "µg/L", "spec", f"{_TOC_SPEC}: detection limit 4 µg/L", "检出限"),
    "toc.furnace_c": _e(680.0, "°C", "spec", f"{_TOC_SPEC}: 680 °C combustion catalytic oxidation", "燃烧温度（固定）"),
    "toc.carrier_ml_min": _e(150.0, "mL/min", "spec", f"{_TOC_SETUP} CARRIER_FLOW 150 mL/min", "载气流量"),
    "toc.sparge_gas_ml_min": _e(80.0, "mL/min", "assumption", "NPOC sparge gas flow", "吹扫去除 IC"),
    "toc.acid_mol_l": _e(2.9, "mol/L", "assumption", "25 % phosphoric acid, first proton", "加酸量是否足以转化 IC"),
    "toc.co2_partition": _e(0.83, "1", "measured", "dimensionless aqueous/gas concentration ratio of CO2 at 25 °C (Sander 2015 Henry constants)",
                            "吹扫去除 CO2 的速率"),
    "toc.ndir_counts_per_ug": _e(60.0, "area per µg C", "assumption", "NDIR peak area per µg carbon", "峰面积"),
    "toc.peak_sd_s": _e(12.0, "s", "assumption", "NDIR peak standard deviation", "峰形"),
    "toc.noise": _e(0.004, "signal", "assumption", "NDIR baseline noise (SD) per 0.5 s point", "检出限"),
    "toc.catalyst_blank_ug": _e({"regular": 0.02, "high_sensitivity": 0.004}, "µg C per injection", "assumption",
                                "carbon released by the catalyst and the system per injection", "系统空白"),
    "toc.tc_cycle_s": _e(180.0, "s", "assumption", "TC injection to injection time", "每针耗时"),
    "toc.ic_cycle_s": _e(150.0, "s", "assumption", "IC injection to injection time", "每针耗时"),
    "toc.syringe_ul": _e(2500.0, "µL", "assumption", "sample syringe (sparging happens in the syringe)", "吹扫体积上限"),
    "toc.rinse_ul": _e(500.0, "µL", "assumption", "sample used to rinse the syringe before a measurement", "样品消耗"),
    "toc.vial_positions": _e(68, "vials", "assumption", "autosampler turntable with 24 mL vials; capacity not checked", "进样盘位数"),
    "toc.vial_capacity_ul": _e(24000.0, "µL", "assumption", "24 mL autosampler vials", "进样瓶容量"),
    "toc.sparge_purge_s": _e(120.0, "s", "assumption", "synthetic pre-sequence sparge-gas line and acidification chamber purge duration",
                              "吹扫气路/酸化腔预吹扫净化耗时"),
    "toc.unpurged_ic_carryover_mg_l": _e(6.5, "mg/L", "assumption",
                                         "synthetic residual inorganic carbon / dissolved CO2 carryover entering NPOC/TOC before sparge_purge",
                                         "未预吹扫时带入 NPOC/TOC 的残留 IC 正偏差"),
    "toc.unpurged_sparge_efficiency": _e(0.35, "1", "assumption",
                                         "synthetic fraction of NPOC sparging gas efficiency before sparge_purge clears the sparge line",
                                         "未预吹扫时 NPOC 吹扫脱除效率衰减系数"),
    # ------------------------------------------------ Extrahera Classic
    "spe.pressure_bar": _e((0.0, 5.0), "bar", "spec", f"{_SPE_MAN}: positive pressure 0 to 5 bar in 0.1 bar steps", "每步正压"),
    "spe.pressure_time_s": _e((0.0, 3600.0), "s", "spec", f"{_SPE_MAN}: positive-pressure time 0 to 3600 s", "每步加压时间"),
    "spe.step_volume_ul": _e((1.0, 10000.0), "µL", "spec", f"{_SPE_MAN}: volume 1 to 10000 µL", "每步体积"),
    "spe.stroke_ul": _e(1000.0, "µL", "spec", f"{_SPE_MAN}: pipette stroke up to 1000 µL", "每次吸液上限"),
    "spe.channels": _e({"24 Positions, Column Rack": 4, "96 Positions, Plate/Columns": 8}, "channels", "spec",
                       f"{_SPE_MAN}: INSTRUMENT_TYPES (manual p.32, 46, 57)", "移液通道数"),
    "spe.plate_dry_s": _e(60.0, "s", "spec", f"{_SPE_MAN}: plate dry after the last wash, default 60 s", "干燥时间默认值"),
    "spe.reservoir_dead_ml": _e(4.0, "mL", "spec", f"{_SPE_MAN}: reservoir dead volume 4 mL (p.35-36)", "试剂瓶死体积"),
    "spe.reservoir_ml": _e(500.0, "mL", "assumption", "solvent bottle volume", "试剂瓶容量"),
    "spe.liquid_overhead_s": _e(10.0, "s", "assumption", f"{_SPE_SETUP}: cycle overhead 10 s per channel pass", "移液耗时"),
    "spe.dispense_ml_min": _e({"solvent": 5.0, "sample": 3.0}, "mL/min", "assumption", f"{_SPE_SETUP}: solvent library defaults", "移液耗时"),
    "spe.permeability_ul_min_bar": _e(1000.0, "µL/min per bar at 1 mPa·s", "assumption",
                                      "Darcy flow through one sorbent bed: Q = k p / viscosity", "压力和时间不足时液体留在柱上"),
    "spe.bed_plates": _e(20.0, "plates", "assumption", "plate number of an SPE bed", "穿透和洗脱曲线的宽度"),
    "spe.dry_rate_per_bar_s": _e(0.01, "1/(bar·s)", "assumption", "first-order removal of the bed liquid by the drying gas", "干燥不足时残留水稀释洗脱溶剂"),
    "spe.dry_rate_methanol_factor": _e(3.0, "1", "assumption", "organic solvents leave the bed faster than water", "干燥"),
    "spe.water_viscosity_mpas": _e((0.89, 0.54, 0.34, 1.6), "mPa·s", "measured",
                                   "water, methanol, acetonitrile at 25 °C (CRC Handbook) and the water/methanol excess factor (assumption)",
                                   "流速随溶剂粘度"),
    "spe.door_actuation_s": _e(2.0, "s", "assumption", "synthetic safety enclosure door open/close actuation time",
                               "安全门开合耗时"),
    "spe.prime_duration_s": _e(30.0, "s", "assumption", "synthetic liquid-handling head priming cycle duration",
                               "移液头灌注排空耗时"),
    "spe.cleaning_duration_s": _e(45.0, "s", "assumption", "synthetic nozzle/flow-path cleaning cycle duration between SPE batches",
                                  "批间流路清洗耗时"),
    "spe.unprimed_dead_ul": _e(50.0, "µL", "assumption", "synthetic unprimed transfer-line dead volume trapped on the first liquid step",
                               "未灌注时首步液体的死体积损失"),
    "spe.carryover_residue_fraction": _e(0.03, "1", "assumption", "synthetic fraction of sample analytes retained in an uncleaned head as cross-batch carryover",
                                         "未清洗时跨批残留污染比例"),
}


def _p(name):
    entry = PARAMETERS[name]
    return entry["value"] if "value" in entry else entry["range"]


# ---------------------------------------------------------------- components of the shared sample state

def _ensure(name, unit, description, properties=None):
    """Register a component, or reuse the one another batch registered under the same name (same unit)."""
    if name in sample_state.REGISTRY:
        existing = sample_state.component_type(name)
        if existing.unit != unit or set(properties or {}) - set(existing.properties):
            raise ValueError(f"component {name} is registered with another unit or properties")
        return existing
    return sample_state.register(sample_state.ComponentType(name, "solute", unit, properties=properties or {}, description=description))


WATER, METHANOL, ACETONITRILE = "solvent_water", "solvent_methanol", "solvent_acetonitrile"
for _name in (WATER, METHANOL, ACETONITRILE, "solvent_dmso"):
    _ensure(_name, "µL", f"Solvent {_name.removeprefix('solvent_')}, as liquid volume.")
# Inorganic anions (nmol). Charge, limiting molar conductivity and diffusion are from the ChemLab-Assets dataset ion library
# (PHREEQC data); retention on the AS18-like column is a synthetic assumption with the AS18 elution order.
ANIONS = {
    "ion_fluoride": dict(charge=-1, lambda_s_m2_mol=0.0054829, diffusion_m2_s=1.46e-9, molar_mass_g_mol=18.998, k_ref=1.0, dh_kj_mol=-6.0),
    "ion_chloride": dict(charge=-1, lambda_s_m2_mol=0.0076347, diffusion_m2_s=2.033e-9, molar_mass_g_mol=35.45, k_ref=1.9, dh_kj_mol=-6.0),
    "ion_nitrite": dict(charge=-1, lambda_s_m2_mol=0.0071728, diffusion_m2_s=1.91e-9, molar_mass_g_mol=46.005, k_ref=2.4, dh_kj_mol=-7.0),
    "inorganic_carbon": dict(charge=-2, lambda_s_m2_mol=0.014346, diffusion_m2_s=9.55e-10, molar_mass_g_mol=12.011, k_ref=2.9, dh_kj_mol=-4.0),
    "ion_sulfate": dict(charge=-2, lambda_s_m2_mol=0.016073, diffusion_m2_s=1.07e-9, molar_mass_g_mol=96.06, k_ref=3.6, dh_kj_mol=-4.0),
    "ion_bromide": dict(charge=-1, lambda_s_m2_mol=0.0078487, diffusion_m2_s=2.09e-9, molar_mass_g_mol=79.904, k_ref=4.0, dh_kj_mol=-12.0),
    "ion_nitrate": dict(charge=-1, lambda_s_m2_mol=0.0071352, diffusion_m2_s=1.9e-9, molar_mass_g_mol=62.004, k_ref=4.5, dh_kj_mol=-12.0),
    "ion_phosphate": dict(charge=-3, lambda_s_m2_mol=0.020685, diffusion_m2_s=6.12e-10, molar_mass_g_mol=94.971, k_ref=6.5, dh_kj_mol=-3.0),
}
LAMBDA = {"H": 0.034963, "K": 0.0073605, "OH": 0.019791}  # dataset ion library h_cation1, k_cation1, oh_anion1
for _name, _props in ANIONS.items():
    _ensure(_name, "nmol", "dissolved inorganic carbon (carbonate, bicarbonate, CO2), nmol of carbon" if _name == "inorganic_carbon"
            else f"inorganic anion {_name.removeprefix('ion_')}, nmol (generic counter-ion or salt impurity)")
# Trace elements and internal standards (ng). Isotope tables are IUPAC data; first ionization energies are NIST data.
ELEMENTS = {
    "V": dict(mass=50.9415, ie_ev=6.746, isotopes={51: 0.9975}),
    "Cr": dict(mass=51.9961, ie_ev=6.767, isotopes={52: 0.83789}),
    "Co": dict(mass=58.933, ie_ev=7.881, isotopes={59: 1.0}),
    "Ni": dict(mass=58.6934, ie_ev=7.640, isotopes={60: 0.26223}),
    "As": dict(mass=74.9216, ie_ev=9.789, isotopes={75: 1.0}),
    "Rh": dict(mass=102.9055, ie_ev=7.459, isotopes={103: 1.0}),
    "Cd": dict(mass=112.414, ie_ev=8.994, isotopes={111: 0.1280, 114: 0.2873}),
    "In": dict(mass=114.818, ie_ev=5.786, isotopes={115: 0.9571}),
    "Hg": dict(mass=200.592, ie_ev=10.438, isotopes={202: 0.2974}),
    "Pb": dict(mass=207.2, ie_ev=7.417, isotopes={208: 0.524}),
    "Bi": dict(mass=208.9804, ie_ev=7.286, isotopes={209: 1.0}),
}
INTERNAL_STANDARDS = ("Rh", "In", "Bi")
for _symbol in ELEMENTS:
    _ensure(f"element_{_symbol}", "ng", f"trace element {_symbol} in solution, ng" + (" (internal standard)" if _symbol in INTERNAL_STANDARDS else ""))
ISOTOPES = {f"{mass}{symbol}": (symbol, mass, abundance) for symbol, data in ELEMENTS.items() for mass, abundance in data["isotopes"].items()}
# Polyatomic ions on the offered masses: (source, mass number, parameter key). Chloride and carbon of the matrix.
INTERFERENCES = (("chloride", 75, "ArCl75"), ("chloride", 77, "ArCl77"), ("chloride", 51, "ClO51"), ("chloride", 53, "ClO53"),
                 ("carbon", 52, "ArC52"))
# Enantiomers of the synthetic chiral compound G (nmol) and the standards.
CHIRAL = {
    "compound_G_enantiomer_1": dict(sfc_a=0.30, alpha_ref=1.0, lambda_max_nm=230.0, epsilon_max_l_mol_cm=15000.0, band_sigma_nm=16.0,
                                    epsilon_end_l_mol_cm=18000.0, carbon_atoms=16.0),
    "compound_G_enantiomer_2": dict(sfc_a=0.30, alpha_ref=1.25, lambda_max_nm=230.0, epsilon_max_l_mol_cm=15000.0, band_sigma_nm=16.0,
                                    epsilon_end_l_mol_cm=18000.0, carbon_atoms=16.0),
}
for _name in CHIRAL:
    _ensure(_name, "nmol", f"{_SYNTH}: one enantiomer of the chiral compound G (racemate = equal amounts of both)")
CARBON_STANDARD, CHNS_STANDARD = "organic_carbon_standard", "chns_standard_sulfanilic_acid"
_ensure(CARBON_STANDARD, "nmol", "non-volatile, fully oxidizable organic carbon standard, nmol of carbon")
_ensure(CHNS_STANDARD, "mg", "sulfanilic acid C6H7NO3S, CHNS calibration standard (reference material), mg")
# SFC retention (log10 k at phi = 1, the simulation retention convention) of the batch-1 small molecules.
SFC_ACHIRAL = {"compound_A": dict(sfc_a=0.10), "impurity_B": dict(sfc_a=0.16), "degradant_C": dict(sfc_a=0.45)}

for _name, _props in ANIONS.items():
    for _key, _value in _props.items():
        PARAMETERS[f"analyte.{_name}.{_key}"] = _e(_value, "-", "measured" if _key in ("charge", "lambda_s_m2_mol", "diffusion_m2_s", "molar_mass_g_mol")
                                                    else "assumption",
                                                    _ION_DATA if _key in ("lambda_s_m2_mol", "diffusion_m2_s") else
                                                    "IUPAC atomic weights" if _key == "molar_mass_g_mol" else
                                                    "ion charge" if _key == "charge" else
                                                    "synthetic AS18-like retention at 23 mM KOH and 30 °C (elution order from the AS18 data sheet)",
                                                    "离子色谱保留与电导响应")
for _symbol, _data in ELEMENTS.items():
    PARAMETERS[f"element.{_symbol}"] = _e({"mass": _data["mass"], "ie_ev": _data["ie_ev"], "isotopes": dict(_data["isotopes"])}, "u, eV, 1",
                                          "measured", f"{_IUPAC}; {_NIST_IE}", "ICP-MS 灵敏度（电离度、同位素丰度）")
for _name, _props in {**CHIRAL, **SFC_ACHIRAL}.items():
    for _key, _value in _props.items():
        PARAMETERS[f"analyte.{_name}.{_key}"] = _e(_value, "-", "assumption", _SYNTH, "合成分析物物性（隐藏，仅模型使用）")
# Elemental composition (atoms per formula unit, molar mass g/mol) for CHNS and TOC. Compound A and its isomeric
# impurity and degradant of batch 4 are C18H18N2O3 (310.35 g/mol, the 310.4 g/mol of physchem MATERIALS); the
# lattice solvent S is assigned a DMSO-like C2H6OS and the bulking agent M a sucrose-like C12H22O11.
FORMULAS = {
    pc.FORM_I: ({"C": 18, "H": 18, "N": 2, "O": 3}, 310.35), pc.FORM_II: ({"C": 18, "H": 18, "N": 2, "O": 3}, 310.35),
    pc.AMORPHOUS: ({"C": 18, "H": 18, "N": 2, "O": 3}, 310.35), pc.IMPURITY: ({"C": 18, "H": 18, "N": 2, "O": 3}, 310.35),
    pc.DEGRADANT: ({"C": 18, "H": 18, "N": 2, "O": 3}, 310.35), pc.WATER: ({"H": 2, "O": 1}, 18.015),
    pc.SOLVENT: ({"C": 2, "H": 6, "O": 1, "S": 1}, 78.13), pc.EXCIPIENT: ({"C": 12, "H": 22, "O": 11}, 342.30), pc.CHAR: ({"C": 1}, 12.011),
    CHNS_STANDARD: ({"C": 6, "H": 7, "N": 1, "O": 3, "S": 1}, 173.19),
}
ATOMIC = {"C": 12.011, "H": 1.008, "N": 14.007, "O": 15.999, "S": 32.06}
PARAMETERS["chns.formulas"] = _e({name: dict(f) for name, (f, _) in FORMULAS.items()}, "atoms", "assumption",
                                 f"{_SYNTH}; sulfanilic acid C6H7NO3S is the simulation reference", "CHNS 元素含量（隐藏）")
SOLVENT_CARBON_UG_PER_UL = {METHANOL: 0.7914e3 * 12.011 / 32.042, ACETONITRILE: 0.786e3 * 2 * 12.011 / 41.053, "solvent_dmso": 1.100e3 * 2 * 12.011 / 78.13}
PARAMETERS["toc.solvent_carbon_ug_per_ul"] = _e(dict(SOLVENT_CARBON_UG_PER_UL), "µg C/µL", "measured",
                                                "density at 25 °C (CRC Handbook) times the carbon mass fraction", "溶剂对 TOC 的贡献")
