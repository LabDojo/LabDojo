"""Batch 1 analytical devices: parameter evidence table, and sample-state components."""

from labdojo.simulator import sample_state


# ---------------------------------------------------------------- sources
_G7111 = ("Agilent InfinityLab Isocratic and Quaternary Pumps User Manual SD-29000225, Table 6, 1260 Infinity III "
          "Quaternary Pump G7111B performance specifications")
_G7129 = ("Agilent InfinityLab Vialsamplers User Manual SD-29000242, Table 6, 1260 Infinity III Vialsampler G7129C "
          "performance specifications")
_G7116 = "Agilent InfinityLab Multicolumn Thermostat User Manual SD-29000232, G7116A and G7116B specifications"
_G7114 = ("Agilent InfinityLab Variable Wavelength Detectors User Manual SD-29000240, Table 3, 1260 Infinity III VWD "
          "G7114A performance specifications")
_G7117 = "Agilent InfinityLab Diode Array Detectors User Manual SD-29000132, G7117B specifications and Table 16"
_G7162 = "Agilent InfinityLab Refractive Index Detectors User Manual (G7162AUser), Table 4, 1290 Infinity III RID G7162B"
_LCHELP = "Agilent LC help, Quaternary Pump method setup parameters (1290 Infinity III version), lc.help.agilent.com"
_VQ_PUMP = "Thermo Scientific Vanquish pumps specification sheet PS73056, Binary Pump H"
_VQ_AS = "Thermo Scientific Vanquish autosampler specification sheet PS73319, Split Sampler HT"
_VQ_SYS = "Thermo Scientific Vanquish Horizon UHPLC system product page, column compartment 5 to 120 degC"
_EXPLORIS = "Thermo Scientific Orbitrap Exploris 120 product specifications PS65655"
_ORBI_SETUP = "Orbitrap Exploris simulation resolution, scan rate and acquisition settings"
_SEC_SETUP = "Agilent 1290 Infinity II SEC simulation method and refractive-index detector settings"
_PA800_MANUAL = "SCIEX PA 800 Plus brochure p.11 and Maintenance Guide RUO-IDV-05-5519-D"
_GC_DS = "Agilent 8890B GC data sheet 5994-9064EN (oven, S/SL inlet and FID tables)"
_GC_OP = "Agilent 8890B GC Operation Manual G3540-90022, Table 4 oven ramp rates and Table 13 data rates"
_HS_DS = "Agilent 8697 Headspace Sampler data sheet 5994-2961EN (thermal, pneumatic and timing control)"
_HS_OP = "Agilent 8697 Headspace Sampler Operation manual G4511-90004, Tables 6, 8 to 11"
_USP467 = "Agilent application brief 5994-3125EN, USP <467> method on the 8697 (example setpoints)"
_SYNTH = "synthetic neutral analyte of this project; no real compound"
_ASSUME = "project assumption; calibratable with a reference standard on the real instrument"


def _e(value, unit, evidence, source, affects):
    kind = "range" if isinstance(value, tuple) and len(value) == 2 and all(type(v) in (int, float) for v in value) else "value"
    return {kind: value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}


OFFICIAL_ERRORS = {
    "DeviceInStandby": "The instrument is in standby; wake and equilibrate or condition it before running a sequence.",
    "AccessOpen": "The oven hood or cover is open; close it before running or leak checking.",
}


PARAMETERS = {
    # laboratory
    "lab.ambient_temperature_c": _e(22.0, "°C", "assumption", "room temperature of the virtual lab, shared with plate_devices",
                                    "下限随室温变化的温度设定（柱温箱、顶空、柱温箱）"),
    "lab.atmospheric_pressure_psi": _e(14.696, "psi", "spec", "standard atmosphere 101.325 kPa",
                                       "顶空瓶和定量环的绝对压力"),
    # 1260 Infinity III LC
    "hplc.flow_ml_min": _e((0.001, 10.0), "mL/min", "spec", f"{_G7111}: settable 0.001 to 10 mL/min", "泵流速可设范围"),
    "hplc.pressure_limit_bar": _e(600.0, "bar", "spec", f"{_G7111}: up to 60 MPa up to 5 mL/min", "泵的最高工作压力"),
    "hplc.pressure_limit_high_flow_bar": _e(200.0, "bar", "spec", f"{_G7111}: up to 20 MPa up to 10 mL/min",
                                            "流速 5 至 10 mL/min 时的最高压力"),
    "hplc.composition_step_percent": _e(0.1, "%", "spec", f"{_G7111}: composition settable 0 to 100 % in 0.1 % increments",
                                        "流动相比例的设定步长"),
    "hplc.delay_volume_ul": _e(750.0, "µL", "spec", f"{_G7111}: delay volume 600 to 900 µL dependent on back pressure; midpoint",
                               "梯度从泵到柱头的延迟体积"),
    "hplc.injection_volume_ul": _e((0.1, 100.0), "µL", "spec", f"{_G7129}: 0.1 to 100 µL in 0.1 µL increments", "进样体积"),
    "hplc.injection_cycle_s": _e(18.0, "s", "spec", f"{_G7129}: injection cycle time 18 s at 200 µL/min draw speed",
                                 "每针进样占用的时间"),
    "hplc.carryover_fraction": _e(4e-5, "1", "spec", f"{_G7129}: carryover < 0.004 % (40 ppm) with needle wash",
                                  "开启洗针时残留到下一针的比例（规格上限）"),
    "hplc.carryover_no_wash_fraction": _e(5e-4, "1", "assumption", f"{_ASSUME}; the data sheet states carryover only with needle wash",
                                          "关闭洗针时的残留比例"),
    "hplc.vial_positions": _e(132, "vials", "spec", f"{_G7129}: sample capacity 132 x 2 mL vials (two trays default)", "进样盘位数"),
    "hplc.vial_capacity_ul": _e(2000.0, "µL", "spec", f"{_G7129}: 2 mL vials", "进样瓶容量"),
    "hplc.column_temperature_below_ambient_c": _e(10.0, "°C", "spec", f"{_G7116}: G7116A 10 °C below ambient (minimum 4 °C) to 85 °C",
                                                  "柱温下限低于室温的幅度"),
    "hplc.column_temperature_max_c": _e(85.0, "°C", "spec", f"{_G7116}: G7116A up to 85 °C", "柱温上限"),
    "hplc.wavelength_nm": _e((190, 600), "nm", "spec", f"{_G7114}: wavelength range 190 to 600 nm", "检测波长范围"),
    "hplc.flow_cell_path_cm": _e(1.0, "cm", "spec", f"{_G7114}: standard flow cell 14 µL, 10 mm path", "检测池光程"),
    "hplc.noise_astm_au": _e(0.25e-5, "AU", "spec", f"{_G7114}: short term noise < +-0.25e-5 AU at 230 nm", "基线噪声"),
    "hplc.drift_au_h": _e(1e-4, "AU/h", "spec", f"{_G7114}: drift < 1e-4 AU/h at 230 nm", "基线漂移的上限（隐藏抽样的范围）"),
    "hplc.linear_limit_au": _e(2.5, "AU", "spec", f"{_G7114}: linear absorbance range > 2.5 AU upper limit",
                               "线性上限；杂散光项按它取值"),
    "hplc.stray_light_fraction": _e(1e-4, "1", "assumption",
                                    "stray light that keeps 2.5 AU within 0.5 % of linear; Beer-Lambert with a stray-light term",
                                    "高吸光度处的饱和弯曲"),
    "hplc.purge_recommended_flow_ml_min": _e(5.0, "mL/min", "spec",
                                             f"{_G7111}: purge valve open flow check and line priming at 5 mL/min",
                                             "排空阀开启时的推荐灌注流速"),
    "hplc.purge_min_volume_ml": _e(5.0, "mL", "assumption",
                                   f"{_G7111}: delay volume 600 to 900 µL; 5 mL purge volume assumed to clear entrained air",
                                   "排空达到灌注就绪所需的最小排空体积"),
    "hplc.purge_frit_drop_bar_per_ml_min": _e(1.5, "bar/(mL/min)", "spec",
                                              f"{_G7111}: open purge valve frit pressure drop below 10 bar at 5 mL/min",
                                              "排空阀开启时的回压系数"),
    "hplc.equilibration_min_column_volumes": _e(10.0, "column volumes", "assumption",
                                                "standard reversed-phase HPLC conditioning target of 10 column volumes before injection",
                                                "柱平衡达标所需的最小柱体积数"),
    "hplc.unpurged_noise_multiplier": _e(30.0, "1", "assumption",
                                         "synthetic UV baseline noise elevation from entrained air bubbles when pump lines are unpurged",
                                         "未灌注直接进样时的基线噪声放大倍数"),
    "hplc.unpurged_bubble_spike_mau": _e(80.0, "mAU", "assumption",
                                         "synthetic refractive-index bubble transient amplitude in the VWD flow cell when unpurged",
                                         "未灌注直接进样时的气泡尖峰幅度"),
    "hplc.unequilibrated_phi_offset": _e(0.08, "1", "assumption",
                                         "synthetic initial %B mobile-phase mismatch on an unequilibrated C18 column",
                                         "未平衡直接进样时的保留时间漂移"),
    "hplc.unequilibrated_drift_mau_min": _e(1.5, "mAU/min", "assumption",
                                            "synthetic UV baseline drift rate when column and lamp have not been equilibrated",
                                            "未平衡直接进样时的基线漂移速率"),
    "hplc.column_valve_positions": _e((1, 2, 3, 4), "-", "spec",
                                      f"{_G7116}: G7116A optional 4-column selection valve drive (positions 1 to 4)",
                                      "多柱温箱切换阀可选柱位"),
    "hplc.valve_switch_time_s": _e(2.0, "s", "assumption",
                                   "synthetic actuation time for switching the G7116A column selection valve",
                                   "柱位切换耗时"),
    # detector filters and data rates (Agilent peak width ladder)
    "detector.peakwidth_ladder": _e(((0.003125, 0.0625, 80.0), (0.00625, 0.125, 40.0), (0.0125, 0.25, 20.0),
                                     (0.025, 0.5, 10.0), (0.05, 1.0, 5.0), (0.1, 2.0, 2.5), (0.2, 4.0, 1.25),
                                     (0.4, 8.0, 0.625), (0.85, 16.0, 0.3125)),
                                    "min, s, Hz", "spec", f"{_G7117}: peak width, response time and signal data rate",
                                    "峰宽设置对应的响应时间与采样频率"),
    "detector.response_noise_exponent": _e(0.5, "1", "spec",
                                           f"{_G7117}: halving the response time raises baseline noise by a factor of 1.4",
                                           "响应时间改变时噪声的缩放"),
    "detector.astm_time_constant_factor": _e(2.2, "1", "spec", f"{_G7117}: ASTM E1657 response time = 2.2 x time constant",
                                             "检测器一阶滤波的时间常数"),
    "detector.astm_noise_to_sd": _e(1 / 3, "1", "assumption",
                                    "ASTM noise is read as half the peak-to-peak band; white noise has about 6 SD peak to peak",
                                    "规格噪声换算成标准差"),
    "detector.reference_response_s": _e(2.0, "s", "assumption", "response time at which the ASTM noise specifications are read",
                                        "噪声规格对应的响应时间"),
    # columns (dimensions from the column names; porosity and flow resistance are assumptions)
    "column.total_porosity_fully_porous": _e(0.65, "1", "assumption", "typical total porosity of fully porous silica packings",
                                             "死体积 V0"),
    "column.total_porosity_superficially_porous": _e(0.55, "1", "assumption", "typical total porosity of superficially porous particles",
                                                     "死体积 V0"),
    "column.flow_resistance": _e(1000.0, "1", "assumption", "dimensionless flow resistance of packed beds (500 to 1000)",
                                 "柱压"),
    "column.reduced_a": _e(1.0, "1", "assumption", "Knox reduced plate height A term of a well packed column", "柱效"),
    "column.reduced_b": _e(2.0, "1", "assumption", "Knox reduced plate height B term", "柱效（低流速）"),
    "column.reduced_c": _e(0.1, "1", "assumption", "Knox reduced plate height C term", "柱效（高流速）"),
    "column.extra_column_sd_ul": _e(5.0, "µL", "assumption", "extra-column band spread of an optimised analytical system", "峰宽"),
    "column.equilibration_column_volumes": _e(3.0, "column volumes", "assumption",
                                              "e-folding re-equilibration volume after a gradient (posttime)",
                                              "后运行时间不足时下一针的初始组成偏高"),
    "column.reference_temperature_c": _e(30.0, "°C", "assumption", "reference temperature of the analyte retention constants",
                                         "保留常数的参比温度"),
    "column.system_backpressure_bar": _e(8.0, "bar", "assumption", "pressure drop of capillaries and detector cell", "柱压"),
    "liquid.small_molecule_diffusion_cm2_s": _e(1e-5, "cm²/s", "assumption", "diffusion coefficient of a 300 Da analyte in water/acetonitrile at 25 °C",
                                                "柱效"),
    "liquid.acetonitrile_viscosity_mpas": _e(0.341, "mPa·s", "measured", "acetonitrile at 25 °C, CRC Handbook of Chemistry and Physics",
                                             "流动相粘度与柱压"),
    "liquid.mixture_excess_viscosity": _e(1.6, "1", "assumption", "excess viscosity factor of water/acetonitrile (maximum near 20 % B)",
                                          "流动相粘度与柱压"),
    "liquid.water_vogel": _e((2.414e-5, 247.8, 140.0), "Pa·s, K, K", "fitted", "Vogel equation for liquid water viscosity (Al-Shemmeri)",
                             "粘度随温度变化"),
    # Vanquish Horizon front end and Orbitrap Exploris 120
    "lcms.flow_ml_min": _e((0.001, 5.0), "mL/min", "spec", f"{_VQ_PUMP}: settable 0.001 to 5 mL/min", "泵流速可设范围"),
    "lcms.pressure_limit_bar": _e(1517.0, "bar", "spec", f"{_VQ_PUMP}: pressure range 5 to 151 MPa (50 to 1517 bar)", "最高压力"),
    "lcms.dwell_volume_ul": _e(145.0, "µL", "spec", f"{_VQ_PUMP}: pump dwell 35 µL; {_VQ_AS}: sampler 110 µL with 25 µL loop",
                               "梯度延迟体积"),
    "lcms.injection_volume_ul": _e((0.01, 25.0), "µL", "spec", f"{_VQ_AS}: default 0.01 to 25 µL, step 0.01 µL", "进样体积"),
    "lcms.carryover_fraction": _e(2e-5, "1", "spec", f"{_VQ_AS}: carry over < 0.002 % with caffeine", "残留比例（规格上限）"),
    "lcms.vial_positions": _e(216, "vials", "spec", f"{_VQ_AS}: any four racks, 54 x 12 mm OD vials each", "进样盘位数"),
    "lcms.vial_capacity_ul": _e(1500.0, "µL", "spec", f"{_VQ_AS}: 12 mm OD vials <= 1.5 mL", "进样瓶容量"),
    "lcms.injection_cycle_s": _e(8.0, "s", "spec", f"{_VQ_AS}: injection cycle time down to 8 s", "每针进样占用的时间"),
    "lcms.column_temperature_c": _e((5.0, 120.0), "°C", "spec", _VQ_SYS, "柱温范围"),
    "ms.mass_range": _e((40.0, 3000.0), "m/z", "spec", f"{_EXPLORIS}: standard mass range m/z 40 to 3000", "扫描范围"),
    "ms.last_to_first_mass_ratio": _e(15.0, "1", "spec", f"{_ORBI_SETUP}: full MS range obeys last mass <= 15 x first mass",
                                      "扫描范围的宽度限制"),
    "ms.resolutions": _e((15000, 22500, 30000, 45000, 60000, 90000, 120000), "FWHM at m/z 200", "spec",
                         f"{_EXPLORIS}: 15,000 to 120,000 at m/z 200; settings list from {_ORBI_SETUP}", "分辨率设置"),
    "ms.scan_rate_hz": _e(((15000, 22.0), (30000, 12.0), (60000, 7.0), (120000, 3.0)), "Hz", "spec",
                          f"{_EXPLORIS}: up to 22 Hz at 15,000; 12, 7 and 3 Hz from {_ORBI_SETUP}", "每秒扫描数"),
    "ms.external_calibration_ppm": _e(3.0, "ppm RMS", "spec", f"{_EXPLORIS}: external calibration < 3 ppm RMS drift over 24 h",
                                      "外标定时质量轴偏差的范围（隐藏抽样）"),
    "ms.internal_calibration_ppm": _e(1.0, "ppm RMS", "spec", f"{_EXPLORIS}: EASY-IC < 1 ppm RMS drift", "内标定时质量轴偏差的范围"),
    "ms.dynamic_range": _e(5000.0, "1", "spec", f"{_EXPLORIS}: dynamic range > 5,000 within a single spectrum",
                           "单张谱图内可检出的最弱峰"),
    "ms.agc_charges_at_100_percent": _e(1e6, "charges", "assumption", f"{_ORBI_SETUP}: AGC 100 percent means nominal 1e6 charges full MS",
                                        "离子充填量与谱图统计噪声"),
    "ms.response_counts_per_um": _e(4e8, "counts/s per µM", "assumption", f"{_ASSUME}; ESI response of an analyte with efficiency 1",
                                    "离子流强度"),
    "ms.response_saturation_um": _e(20.0, "µM", "assumption", "ESI response flattens above about 1e-5 M (charge competition)", "高浓度时响应饱和"),
    "ms.spray_onset_v": _e(2000.0, "V", "assumption", "electrospray onset voltage; below it the spray is unstable", "喷雾电压过低时信号下降"),
    "ms.background_counts_s": _e(2e6, "counts/s", "assumption", "chemical background ions per second over the scan range", "TIC 基线"),
    "ms.noise_floor_counts": _e(500.0, "counts", "assumption", "electronic noise floor of a centroided spectrum", "检出限"),
    "ms.centroid_precision": _e(0.3, "1", "assumption", "centroid SD = factor x FWHM / sqrt(ion count)", "质量精度的随机部分"),
    "ms.standby_irm_pressure_mbar": _e(
        1.1e-2, "mbar", "spec", "Thermo BRE0014471 Rev. I Table 30: typical IRM reading in on/standby mode",
        "待机 IRM 压力标称读数"),
    "ms.standby_forevacuum_pressure_mbar": _e(
        3.5, "mbar", "assumption", "Thermo BRE0014471 Rev. I Table 30: typical forevacuum about 2 or 3.5 mbar; model uses the nominal heated configuration",
        "模拟加热配置的待机前级真空读数"),
    "ms.standby_uhv_pressure_mbar": _e(
        5e-10, "mbar", "assumption", "Thermo BRE0014471 Rev. I Table 30: typical UHV below 8e-10 mbar; model uses a representative nominal reading",
        "模拟待机超高真空读数"),
    "ms.mass_calibration_s": _e(45.0, "s", "assumption",
                                f"{_EXPLORIS}: synthetic FlexMix mass-axis calibration check duration",
                                "质量轴校准所需时长"),
    "ms.uncalibrated_offset_ppm": _e(12.0, "ppm", "assumption",
                                     f"{_EXPLORIS}: synthetic uncalibrated mass-axis drift outside 5 ppm window before check_mass_calibration",
                                     "未执行质量轴校准时的系统 ppm 质量偏差"),
    # 1290 Infinity II GPC/SEC
    "sec.flow_ml_min": _e((0.001, 5.0), "mL/min", "spec", f"{_LCHELP}: flow 0.00 to 5.00 mL/min in 0.001 steps", "流速范围"),
    "sec.pressure_limit_bar": _e(1300.0, "bar", "spec", f"{_LCHELP}: 1300 bar up to 2 mL/min ramping to 800 bar at 5 mL/min; {_SEC_SETUP}",
                                 "最高压力（2 mL/min 以下）"),
    "sec.pressure_limit_5ml_bar": _e(800.0, "bar", "spec", _LCHELP, "5 mL/min 时的最高压力"),
    "sec.injection_volume_ul": _e((0.1, 100.0), "µL", "spec", f"{_SEC_SETUP}: multisampler with the 100 µL option", "进样体积"),
    "sec.vial_positions": _e(108, "vials", "assumption", "two 54-vial trays in one multisampler drawer; tray naming D1F/D1B not checked",
                             "进样盘位数"),
    "sec.column_temperature_below_ambient_c": _e(20.0, "°C", "spec", f"{_G7116}: G7116B 20 °C below ambient (minimum 4 °C) to 110 °C",
                                                 "柱温下限"),
    "sec.column_temperature_max_c": _e(110.0, "°C", "spec", f"{_G7116}: G7116B up to 110 °C", "柱温上限"),
    "sec.dad_wavelength_nm": _e((190, 640), "nm", "spec", f"{_G7117}: wavelength range 190 to 640 nm", "DAD 波长范围"),
    "sec.dad_noise_au": _e(3e-6, "AU", "spec", f"{_G7117}: short term noise < +-3e-6 AU/cm at 230 nm, 10 mm Max-Light cell", "DAD 噪声"),
    "sec.rid_range_riu": _e(600e-6, "RIU", "spec", f"{_G7162}: measurement range +-600e-6 RIU", "示差折光量程（饱和）"),
    "sec.rid_noise_riu": _e(1.75e-9, "RIU", "spec", f"{_G7162}: short term noise < +-1.75e-9 RIU", "示差折光噪声"),
    "sec.rid_drift_riu_h": _e(200e-9, "RIU/h", "spec", f"{_G7162}: drift < 200e-9 RIU/h", "示差折光漂移"),
    "sec.rid_max_flow_ml_min": _e(1.0, "mL/min", "spec", f"{_G7162}: sample cell maximum flow rate 1 mL/min (100 % water)",
                                  "示差检测器在流路中时的流速上限"),
    "sec.rid_optics_above_ambient_c": _e(5.0, "°C", "spec", f"{_G7162}: optics temperature control 5 °C above ambient to 55 °C",
                                         "示差检测器光学单元温度下限"),
    "sec.rid_optics_max_c": _e(55.0, "°C", "spec", _G7162, "光学单元温度上限"),
    "sec.interdetector_volume_ul": _e(50.0, "µL", "assumption", "connection volume between the DAD and the RID cell", "示差信号相对紫外信号的滞后"),
    "sec.protein_dn_dc_ml_g": _e(0.185, "mL/g", "measured", "refractive index increment of proteins in aqueous buffer (literature consensus)",
                                 "示差响应"),
    "sec.protein_diffusion_ref_cm2_s": _e(4e-7, "cm²/s", "assumption", "diffusion coefficient of a 150 kDa protein at 25 °C; scales as M^-1/3",
                                          "SEC 峰宽"),
    "sec.purge_min_volume_ml": _e(5.0, "mL", "assumption",
                                  "1290 Infinity II multisampler and pump prime volume assumed to clear entrained gas before SEC",
                                  "SEC 排空灌注达标所需的最小体积"),
    "sec.equilibration_min_column_volumes": _e(2.0, "column volumes", "assumption",
                                               "isocratic aqueous SEC baseline stabilization target of 2 column volumes (about 37 min at 0.5 mL/min)",
                                               "SEC 柱平衡达标所需的最小柱体积数"),
    "sec.unpurged_rid_spike_nriu": _e(800.0, "nRIU", "assumption",
                                      "synthetic refractive-index micro-bubble spike amplitude in the G7162B flow cell when unpurged",
                                      "未灌注直接进样时 RID 气泡尖峰幅度"),
    "sec.unequilibrated_rid_drift_nriu_min": _e(60.0, "nRIU/min", "assumption",
                                                "synthetic RID baseline drift rate when flow and column temperature have not been equilibrated",
                                                "未平衡直接进样时 RID 基线漂移速率"),
    "sec.unequilibrated_elution_shift_frac": _e(0.05, "1", "assumption",
                                                "synthetic fractional elution volume shift before SEC mobile phase equilibrates",
                                                "未平衡直接进样时的洗脱体积漂移"),
    "sec.rid_unzeroed_offset_riu": _e(150e-6, "RIU", "assumption",
                                      f"{_G7162}: within +-600e-6 RIU range; synthetic static optical imbalance before zero_rid autozero",
                                      "RID 未调零时的常数基线偏移"),
    "sec.rid_zero_time_s": _e(30.0, "s", "assumption",
                              f"{_G7162}: synthetic optical autozero stabilization duration for the G7162B RID",
                              "RID 自动调零所需时间"),
    # PA 800 Plus
    "ce.voltage_kv": _e((1.0, 30.0), "kV", "spec", f"{_PA800_MANUAL}: 1 to 30 kV in 0.1 kV increments, normal or reverse polarity",
                        "分离和电动进样电压"),
    "ce.current_ua": _e((3.0, 300.0), "µA", "spec", f"{_PA800_MANUAL}: 3 to 300 µA", "电流上限设置"),
    "ce.pressure_psi": _e((-5.0, 100.0), "psi", "spec", f"{_PA800_MANUAL}: -5 to +100 psi", "冲洗和压力进样"),
    "ce.capillary_temperature_c": _e((15.0, 60.0), "°C", "spec", f"{_PA800_MANUAL}: capillary (coolant) 15 to 60 °C", "毛细管温度"),
    "ce.sample_storage_c": _e((4.0, 60.0), "°C", "spec", f"{_PA800_MANUAL}: sample storage 4 to 60 °C", "样品盘温度"),
    "ce.pda_wavelength_nm": _e((190, 600), "nm", "spec", f"{_PA800_MANUAL}: PDA 190 to 600 nm", "检测波长"),
    "ce.data_rate_hz": _e((0.5, 32.0), "Hz", "spec", f"{_PA800_MANUAL}: PDA collection 0.5 to 32 Hz", "采样频率"),
    "ce.length_offset_cm": _e(10.2, "cm", "spec", f"{_PA800_MANUAL}: total length = length to detector + 10.2 cm", "毛细管总长"),
    "ce.vial_max_ul": _e(1500.0, "µL", "spec", f"{_PA800_MANUAL}: universal vials, never more than 1.5 mL", "瓶内最大体积"),
    "ce.sieving_mobility_m2_v_s": _e(3.0e-9, "m²/(V·s)", "assumption", "apparent mobility of a 150 kDa SDS-protein in a dextran sieving gel at 25 °C",
                                    "CE-SDS 迁移时间"),
    "ce.sieving_exponent": _e(0.30, "1", "assumption", "mobility falls as (M/150 kDa)^-0.30 in the sieving range", "分子量与迁移时间"),
    "ce.free_solution_mobility_m2_v_s": _e(3.0e-8, "m²/(V·s)", "assumption", "SDS-protein mobility without a sieving matrix (size independent)",
                                           "毛细管未充胶时所有组分同时迁移"),
    "ce.gel_conductivity_s_m": _e(0.30, "S/m", "assumption", "conductivity of the SDS gel buffer at 25 °C", "分离电流"),
    "ce.conductivity_temperature_coefficient": _e(0.02, "1/°C", "assumption", "conductivity rises about 2 % per °C", "电流随温度"),
    "ce.gel_viscosity_mpas": _e(40.0, "mPa·s", "assumption", "viscosity of the SDS sieving gel at 25 °C", "冲洗流量"),
    "ce.rinse_viscosity_mpas": _e(0.89, "mPa·s", "measured", "water at 25 °C", "冲洗流量"),
    "ce.protein_diffusion_m2_s": _e(1e-11, "m²/s", "assumption", "diffusion of an SDS-protein complex in the gel", "迁移峰宽"),
    "ce.detector_window_um": _e(200.0, "µm", "assumption", "Simulation detector window of 0.0002 m", "峰宽"),
    "ce.baseline_noise_au": _e(2e-5, "AU", "assumption", "Simulation baseline noise of 2e-5 AU", "电泳图噪声"),
    "ce.sample_positions": _e(48, "vials", "spec", f"{_PA800_MANUAL}: sample trays 2 x 48 (6 x 8)", "样品盘位数"),
    "ce.buffer_positions": _e(36, "vials", "spec", f"{_PA800_MANUAL}: buffer trays 2 x 36 (6 x 6)", "缓冲液盘位数"),
    "ce.rinse_min_capillary_volumes": _e(3.0, "column volumes", "assumption",
                                         f"{_PA800_MANUAL}: synthetic pre-run capillary rinse volumes to condition wall and clear carryover",
                                         "毛细管冲洗达标所需柱体积数"),
    "ce.rinse_volume_s": _e(20.0, "s", "assumption",
                            f"{_PA800_MANUAL}: synthetic rinse time per capillary volume during rinse_capillary",
                            "每倍毛细管体积冲洗耗时"),
    "ce.unrinsed_migration_shift_frac": _e(0.12, "1", "assumption",
                                           "synthetic migration-time slow-down fraction when PA 800 Plus capillary has not been rinsed",
                                           "未冲洗毛细管时的迁移时间漂移比例"),
    "ce.carryover_fraction": _e(0.08, "1", "assumption",
                                "synthetic previous-injection protein carryover fraction retained on unrinsed capillary wall",
                                "未冲洗毛细管导致的前针蛋白残留比例"),
    "ce.carryover_tailing_sigma_factor": _e(2.5, "1", "assumption",
                                            "synthetic peak-width tailing multiplier for capillary carryover residue",
                                            "前针残留拖尾展宽倍数"),
    # 8890B GC
    "gc.oven_max_c": _e(450.0, "°C", "spec", f"{_GC_DS}: ambient +4 to 450 °C", "柱温箱上限"),
    "gc.oven_above_ambient_c": _e(4.0, "°C", "spec", f"{_GC_DS}: ambient +4 to 450 °C", "柱温箱下限"),
    "gc.oven_ramps": _e(32, "ramps", "spec", f"{_GC_DS}: 32 oven ramps with 33 plateaus", "程序升温段数"),
    "gc.ramp_rate_setpoint_c_min": _e((0.1, 120.0), "°C/min", "spec", f"{_GC_OP}: Table 4, the highest tabulated rate is 120 °C/min",
                                      "升温速率设定范围"),
    "gc.achievable_ramp_c_min": _e(((70.0, 120.0), (115.0, 95.0), (175.0, 65.0), (300.0, 45.0), (450.0, 35.0)), "°C, °C/min", "spec",
                                   f"{_GC_OP}: Table 4, 200/220/230/240 V oven without insert", "实际可达的升温速率（随温度降低）"),
    "gc.max_run_time_min": _e(999.99, "min", "spec", f"{_GC_DS}: maximum run time 999.99 min", "最长运行时间"),
    "gc.inlet_max_c": _e(400.0, "°C", "spec", f"{_GC_DS}: split/splitless inlet maximum 400 °C", "进样口温度上限"),
    "gc.split_ratio_max": _e(13500.0, "1", "spec", f"{_GC_DS}: split ratio 13,500:1", "分流比上限"),
    "gc.split_ratio_min": _e(1.0, "1", "assumption", "lowest split ratio offered here; the data sheet limits low ratios by column and system flows",
                             "分流比下限"),
    "gc.inlet_pressure_max_psi": _e(100.0, "psi", "spec", f"{_GC_DS}: 0 to 100 psig for columns >= 0.200 mm", "柱前压上限"),
    "gc.fid_max_c": _e(450.0, "°C", "spec", f"{_GC_DS}: FID maximum operating temperature 450 °C", "FID 温度上限"),
    "gc.fid_mdl_g_c_s": _e(1.0e-12, "g C/s", "spec", f"{_GC_DS}: FID minimum detectable level < 1.0 pg C/s", "FID 检出限与噪声"),
    "gc.fid_sensitivity_c_g": _e(0.015, "C/g C", "assumption", "typical FID response per gram of carbon", "峰面积"),
    "gc.data_rates": _e(((5, 0.5), (10, 0.7), (20, 1.0), (50, 1.6), (100, 2.2), (200, 3.1), (500, 5.0)), "Hz, relative noise", "spec",
                        f"{_GC_OP}: Table 13, data rate and relative noise for FID", "采样频率与相对噪声"),
    "gc.column": _e((30.0, 0.32, 1.8), "m, mm, µm", "spec", "Agilent DB-624 30 m x 0.32 mm x 1.8 µm (USP G43), from the column name",
                    "色谱柱尺寸"),
    "gc.helium_viscosity": _e((18.6e-6, 0.69), "Pa·s at 0 °C, exponent", "fitted", "helium viscosity power law in temperature", "柱前压与死时间"),
    "gc.solute_gas_diffusion_cm2_s": _e(0.30, "cm²/s", "assumption", "solute diffusion in helium at 100 °C; scales as T^1.75", "柱效"),
    "gc.stationary_diffusion_cm2_s": _e(3e-6, "cm²/s", "assumption", "solute diffusion in a 1.8 µm cyanopropylphenyl film", "柱效"),
    "gc.bleed_pa": _e((0.5, 180.0, 35.0), "pA, °C, °C", "assumption", "column bleed b0*exp((T-T0)/w); rises at high oven temperature",
                      "高温下基线抬升"),
    "gc.splitless_liner_ul": _e(900.0, "µL", "assumption", "swept volume of a 4 mm splitless liner", "不分流进样的转移比例"),
    "gc.condition_min_s": _e(600.0, "s", "assumption",
                             f"{_GC_OP}: synthetic capillary conditioning duration required to stabilize stationary-phase bleed",
                             "毛细管柱老化达标所需时长"),
    "gc.condition_default_temp_c": _e(250.0, "°C", "assumption",
                                      f"{_GC_DS}: default capillary conditioning bakeout temperature below DB-624 phase ceiling",
                                      "默认毛细管柱老化温度"),
    "gc.unconditioned_bleed_multiplier": _e(20.0, "1", "assumption",
                                            "synthetic high-bleed elevation factor on an unconditioned GC capillary column",
                                            "未老化直接进样时的柱流失放大系数"),
    "gc.unconditioned_bleed_noise_pa": _e(1.5, "pA", "assumption",
                                          "synthetic FID baseline noise contribution from unconditioned stationary-phase bleed",
                                          "未老化直接进样时的基线噪声增量"),
    "gc.leak_check_s": _e(120.0, "s", "assumption",
                          f"{_GC_OP}: synthetic pneumatic pressure-decay inlet leak check duration",
                          "进样口检漏耗时"),
    "gc.unverified_leak_fraction": _e(0.20, "1", "assumption",
                                      "synthetic carrier-gas flow loss fraction when GC inlet seal has not passed leak_check",
                                      "未检漏或存在漏气时的载气漏损比例"),
    "gc.leak_threshold_psi_min": _e(0.05, "psi/min", "assumption",
                                    "synthetic inlet pressure-decay pass threshold during GC leak_check",
                                    "检漏压降判定阈值"),
    # 8697 headspace
    "hs.temperature_c": _e((5.0, 300.0), "°C above ambient, °C", "spec", f"{_HS_DS}: oven, valve and loop, transfer line: ambient +5 °C to 300 °C",
                           "温区设定范围"),
    "hs.time_min": _e((0.0, 999.99), "min", "spec", f"{_HS_DS}: vial equilibration, injection duration and GC cycle 0 to 999.99 min", "时间设定范围"),
    "hs.pressure_psi": _e((0.0, 75.0), "psi", "spec", f"{_HS_DS}: pressure setpoints 0.000 to 75.000 psi", "瓶内加压与定量环压力"),
    "hs.flow_ml_min": _e((0.0, 200.0), "mL/min", "spec", f"{_HS_DS}: flow setpoints 0.0 to 200 mL/min", "加压流量"),
    "hs.loop_ramp_psi_min": _e((0.1, 200.0), "psi/min", "spec", f"{_HS_DS}: custom loop fill rate 0.1 to 200.00 psi/min", "定量环充填速率"),
    "hs.loop_volumes_ml": _e((0.025, 0.05, 1.0), "mL", "spec", f"{_HS_DS}: standard 1 mL loop; optional 0.025 and 0.050 mL (further sizes not checked)",
                             "定量环体积"),
    "hs.vial_sizes_ml": _e((10, 20, 22), "mL", "spec", f"{_HS_OP}: Table 10, vial size 10, 20 or 22 mL", "顶空瓶规格"),
    "hs.shake_levels": _e((0, 9), "level", "spec", f"{_HS_OP}: shaking in 9 levels, 0 disables", "振荡强度"),
    "hs.tray_positions": _e(48, "vials", "spec", f"{_HS_DS}: 8697 48-vial capacity", "进样盘位数"),
    "hs.oven_positions": _e(12, "vials", "spec", f"{_HS_DS}: overlapping of up to 12 vials", "顶空炉位数"),
    "hs.equilibration_tau_min": _e(8.0, "min", "assumption", "time constant of the liquid-gas equilibrium without shaking", "平衡时间不足时峰面积偏低"),
    "hs.shake_speedup": _e(0.25, "1/level", "assumption", "each shake level shortens the equilibration time constant by this share", "振荡加快平衡"),
    "hs.loop_condensation_per_c": _e(0.02, "1/°C", "assumption", "share of the loop gas that condenses per °C the loop is below the oven",
                                     "定量环或传输线低于炉温时信号下降并残留"),
    "hs.carryover_fraction": _e(1e-6, "1", "spec", f"{_HS_DS}: typical carryover < 0.0001 %", "顶空残留比例"),
    "hs.transfer_flow_ml_min": _e(20.0, "mL/min", "assumption", "flow through the loop and transfer line during injection", "进样谱带宽度"),
    "hs.leak_check_s": _e(120.0, "s", "assumption",
                          f"{_HS_OP}: automated leak and restriction test routine duration (external drop test uses 5 min)",
                          "顶空自动检漏耗时"),
    "hs.leak_check_default_pressure_psi": _e(60.0, "psi", "spec",
                                             f"{_HS_OP}: external leak check pressure-drop test supply pressure 415 kPa (60 psi)",
                                             "顶空检漏默认测试压力"),
    "hs.leak_threshold_psi_min": _e(0.05, "psi/min", "assumption",
                                    f"{_HS_OP}: pneumatic pressure-decay pass threshold during headspace leak_check",
                                    "顶空检漏压降判定阈值"),
    "hs.unverified_leak_loss_fraction": _e(0.22, "1", "assumption",
                                           f"{_HS_OP}: mean pneumatic transfer loss when headspace flow path has not passed leak_check",
                                           "未检漏或存在气路泄漏时的峰面积漂移损失"),
    "hs.unverified_leak_rsd": _e(0.08, "1", "assumption",
                                 f"{_HS_OP}: injection-to-injection pneumatic transfer RSD when headspace seal is unverified",
                                 "未检漏或存在气路泄漏时的峰面积 RSD 恶化"),
    "hs.vent_loop_min_s": _e(60.0, "s", "assumption",
                             f"{_HS_OP}: sample loop and vent-line depressurization purge duration to clear residual vapor",
                             "定量环泄压吹扫达标所需时长"),
    "hs.vent_loop_tau_s": _e(20.0, "s", "assumption",
                             f"{_HS_OP}: exponential purge time constant of residual analyte in the sample loop during vent_loop",
                             "定量环泄压吹扫半程清除时间常数"),
    "hs.unvented_carryover_fraction": _e(0.035, "1", "assumption",
                                         f"{_HS_OP}: elevated loop carryover fraction when residual gas is not vented before sequence",
                                         "未泄压定量环直接运行时的进样环串染比例"),
}


def _p(name):
    entry = PARAMETERS[name]
    return entry["value"] if "value" in entry else entry["range"]


# ---------------------------------------------------------------- synthetic analytes (sample_state components)
# Small molecules (nmol): reversed-phase retention by the linear solvent strength model log k = log_kw - S*phi with a
# van't Hoff temperature term, a Gaussian UV band plus far-UV end absorption, ESI efficiency and monoisotopic mass.
SMALL_MOLECULES = {
    "compound_A": dict(monoisotopic_mass_da=310.1416, log_kw=3.20, solvent_strength_s=4.00, retention_enthalpy_kj_mol=-12.0,
                       lambda_max_nm=254.0, epsilon_max_l_mol_cm=12000.0, band_sigma_nm=18.0, epsilon_end_l_mol_cm=20000.0,
                       esi_efficiency=1.0, negative_efficiency=0.05, carbon_atoms=18.0),
    "impurity_B": dict(monoisotopic_mass_da=310.1528, log_kw=3.205, solvent_strength_s=4.005, retention_enthalpy_kj_mol=-12.0,
                       lambda_max_nm=250.0, epsilon_max_l_mol_cm=10000.0, band_sigma_nm=20.0, epsilon_end_l_mol_cm=18000.0,
                       esi_efficiency=0.8, negative_efficiency=0.05, carbon_atoms=19.0),
    "degradant_C": dict(monoisotopic_mass_da=326.1365, log_kw=2.60, solvent_strength_s=3.80, retention_enthalpy_kj_mol=-10.0,
                        lambda_max_nm=262.0, epsilon_max_l_mol_cm=9000.0, band_sigma_nm=20.0, epsilon_end_l_mol_cm=22000.0,
                        esi_efficiency=0.6, negative_efficiency=0.4, carbon_atoms=18.0),
}
# Batch 5b synthesis stations (synthesis_devices.py): the generic reaction compound A + reagent R -> product AB with the
# isomeric side product S. Listed here so that crude products and flash fractions made there can be injected on the LC
# and LC-MS above (the inject operation declares every analyte of this table).
SMALL_MOLECULES |= {
    "reagent_R": dict(monoisotopic_mass_da=157.0739, log_kw=1.50, solvent_strength_s=3.00, retention_enthalpy_kj_mol=-8.0,
                      lambda_max_nm=220.0, epsilon_max_l_mol_cm=3000.0, band_sigma_nm=15.0, epsilon_end_l_mol_cm=9000.0,
                      esi_efficiency=0.7, negative_efficiency=0.1, carbon_atoms=8.0),
    "product_AB": dict(monoisotopic_mass_da=467.2155, log_kw=3.90, solvent_strength_s=4.60, retention_enthalpy_kj_mol=-14.0,
                       lambda_max_nm=258.0, epsilon_max_l_mol_cm=15000.0, band_sigma_nm=20.0, epsilon_end_l_mol_cm=26000.0,
                       esi_efficiency=0.9, negative_efficiency=0.05, carbon_atoms=26.0),
    "side_product_S": dict(monoisotopic_mass_da=467.2155, log_kw=3.75, solvent_strength_s=4.50, retention_enthalpy_kj_mol=-14.0,
                           lambda_max_nm=266.0, epsilon_max_l_mol_cm=11000.0, band_sigma_nm=22.0, epsilon_end_l_mol_cm=24000.0,
                           esi_efficiency=0.9, negative_efficiency=0.05, carbon_atoms=26.0),
}
# Volatiles (µg) for headspace GC: water/gas partition ln K = a + b/T, GC retention from dH and dS on the column phase,
# carbon content for the FID.
VOLATILES = {
    "volatile_E": dict(molar_mass_g_mol=72.1, partition_a=-9.5, partition_b=4800.0, gc_enthalpy_kj_mol=-32.0,
                       gc_entropy_j_mol_k=-60.0, carbon_mass_fraction=0.666, fid_response_factor=0.85),
    "volatile_F": dict(molar_mass_g_mol=92.1, partition_a=-10.5, partition_b=4200.0, gc_enthalpy_kj_mol=-38.0,
                       gc_entropy_j_mol_k=-68.0, carbon_mass_fraction=0.912, fid_response_factor=1.0),
}
# Proteins and size markers (µg): molar mass, mass absorptivities, refractive increment, SEC shape factor.
PROTEINS = {
    "protein_P1": dict(molar_mass_kda=148.0, a280_ml_mg_cm=1.40, a214_ml_mg_cm=14.0, sec_shape_factor=1.0, sds_mass_kda=148.0),
    "protein_P1_HMW": dict(molar_mass_kda=296.0, a280_ml_mg_cm=1.40, a214_ml_mg_cm=14.0, sec_shape_factor=1.0, sds_mass_kda=296.0),
    "protein_P1_LMW": dict(molar_mass_kda=98.0, a280_ml_mg_cm=1.40, a214_ml_mg_cm=14.0, sec_shape_factor=1.0, sds_mass_kda=98.0),
    "size_marker_670k": dict(molar_mass_kda=670.0, a280_ml_mg_cm=1.0, a214_ml_mg_cm=13.0, sec_shape_factor=1.0, sds_mass_kda=670.0),
    "size_marker_158k": dict(molar_mass_kda=158.0, a280_ml_mg_cm=1.0, a214_ml_mg_cm=13.0, sec_shape_factor=1.0, sds_mass_kda=158.0),
    "size_marker_44k": dict(molar_mass_kda=44.0, a280_ml_mg_cm=1.0, a214_ml_mg_cm=13.0, sec_shape_factor=1.0, sds_mass_kda=44.0),
    "size_marker_17k": dict(molar_mass_kda=17.0, a280_ml_mg_cm=1.0, a214_ml_mg_cm=13.0, sec_shape_factor=1.0, sds_mass_kda=17.0),
}
# CE reagents (µL of reagent): the sieving gel and the capillary rinse solution.
REAGENTS = {"sds_gel_buffer": "SDS sieving gel buffer (synthetic reagent)", "ce_rinse_solution": "capillary rinse solution (synthetic reagent)"}

for _name, _props in SMALL_MOLECULES.items():
    sample_state.register(sample_state.ComponentType(_name, "solute", "nmol", properties=_props,
                                                     description=f"{_SYNTH}: small molecule for LC and LC-MS"))
for _name, _props in VOLATILES.items():
    sample_state.register(sample_state.ComponentType(_name, "solute", "µg", properties=_props,
                                                     description=f"{_SYNTH}: volatile for headspace GC"))
for _name, _props in PROTEINS.items():
    sample_state.register(sample_state.ComponentType(_name, "solute", "µg", properties=_props,
                                                     description=f"{_SYNTH}: protein standard for SEC and CE-SDS"))
for _name, _text in REAGENTS.items():
    sample_state.register(sample_state.ComponentType(_name, "solute", "µL", description=_text))
ANALYTES = (*SMALL_MOLECULES, *VOLATILES, *PROTEINS)
COMPONENTS = (*ANALYTES, *REAGENTS)

for _name, _props in {**SMALL_MOLECULES, **VOLATILES, **PROTEINS}.items():
    for _key, _value in _props.items():
        PARAMETERS[f"analyte.{_name}.{_key}"] = _e(_value, "-", "assumption", _SYNTH, "合成分析物的物性（隐藏，仅模型使用）")

# The one sample-state change of every instrument: an aliquot leaves a vial (declared on liquid and every analyte).
INJECT = sample_state.Operation("analytical_inject", lambda well, **conditions: conditions["result"],
                                reads=(sample_state.LIQUID, *COMPONENTS), changes=(sample_state.LIQUID, *COMPONENTS))
CONTENTS = sample_state.Observation("analytical_contents", lambda view: {name: view.amount(name) for name in COMPONENTS},
                                    reads=(sample_state.LIQUID, *COMPONENTS))
