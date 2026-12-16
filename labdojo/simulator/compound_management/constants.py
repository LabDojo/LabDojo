"""Catalog, parameter sources and compound management component registration."""

import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import sample_state


CATALOG_FILE = ROOT / "compound_management_assets.toml"
with CATALOG_FILE.open("rb") as _file:
    CATALOG = tomllib.load(_file)["instruments"]

# ---------------------------------------------------------------- sources

MIVAC_SETUP = "miVac manual 04-5057 section 5 and simulation settings"
IXS_SETUP = "IntelliXcap S1 user manual 393573 Rev. A and simulation settings"
NIST = ("NIST Chemistry WebBook Antoine parameters, copied from ChemLab-Assets dataset 3b67020dcccb22e60be3235f32b39d03da5959ab "
        "assets/reactions/genevac_mivac2_evaporation_library/templates.json")
MIVAC_BROCHURE = "SP Genevac miVac 2 brochure Rev 001 01/25, specification page"
SPEEDTRAP_MANUAL = "SP Genevac miVac SpeedTrap condenser brochure and miVac manual 04-5057 (continuous chilling to -50 °C, lid vacuum interlock)"
IXS_SPEC = "Azenta Life Sciences IntelliXcap 96-format technical manual (factory capping torque limit 5.5 N·cm, cap presence detection)"
ECHO_BROCHURE = "Beckman Coulter Echo Liquid Handler brochure AAG-7618SB08.20 (2020), model table and acoustic droplet ejection section"
ECHO_PAGE = "beckman.com/liquid-handlers/echo-acoustic, performance specification (<8% CV, <10% deviation from target, up to 700 drops/s)"
ECHO_SOP = ("HKU CPOS SOP_Beckman_Echo650 (2026-01), appendix table 1 of calibration working volumes; a university core "
            "SOP, not a Beckman document")
ECHO_RANGE = "Royce Institute Echo specification page: 2.5 nL to 5 µL per transfer, dependent on fluid type and source plate"
ELLSON = "Ellson et al., Comb Chem High Throughput Screen 8 (2005) 489-498, doi:10.2174/1386207054867382 (abstract)"
HUGHES = "Hughes et al., SLAS Technology 29 (2024) 100204, doi:10.1016/j.slast.2024.100204, section 2.2"
OLECHNO = "Olechno et al., Assay Drug Dev Technol 3 (2005) 425, doi:10.1089/adt.2005.3.425 (abstract)"
MD_SHEET = ("Thermo Scientific Multidrop Combi+ specification sheet COL26610 0822, and Combi SMART+ information sheet "
            "ISMDCombiSMART_07-15 for the 0.5 µL and 5 µL points")
MD_MANUAL = "Thermo Scientific Multidrop Combi+ and Combi SMART+ User Manual Rev. A, cat. no. 100110372"
ECHO_CHERRY = ("Labcyte Echo Cherry Pick User Manual, part 001-5723 Rev. 2 (2008), section 4.3 Labware Definitions: the Echo "
               "liquid handler does not use the Well Capacity of a plate definition")
QUANTOS_OI = "METTLER TOLEDO Quantos Operating Instructions 11781172K (May 2013, firmware V3.30)"
MT_GUIDE = "METTLER TOLEDO 'Weighing the Right Way', sections on drift from evaporation, moisture uptake and electrostatics"
CRC = "CRC Handbook of Chemistry and Physics, density of the liquid at 20 to 25 °C"
SLAS = "ANSI/SLAS 1-2004 to 4-2004 microplate footprint and well positions"


def _entry(value, unit, evidence, source, affects, kind="value"):
    return {kind: value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}


PARAMETERS = {
    # ----------------------------------------------------------- environment and grid
    "cell.relative_humidity": _entry(0.45, "1", "assumption", "room air of the cell, the plate_devices ambient value",
                                     "开放容器吸湿的环境湿度"),
    "cell.temperature_c": _entry(22.0, "°C", "assumption", "room temperature of the cell, the plate_devices ambient value",
                                 "未加热时样品的温度"),
    "clock.step.vacuum_evaporation_s": _entry(10.0, "s", "assumption",
                                              "numerical resolution chosen by this project, short against minutes of solvent removal",
                                              "真空蒸发过程在固定网格上的步长"),
    "clock.step.hydration_s": _entry(60.0, "s", "assumption",
                                     "numerical resolution chosen by this project, short against the hour scale of DMSO hydration",
                                     "开放容器吸湿过程在固定网格上的步长"),
    # ----------------------------------------------------------- solvents
    "solvent.density_g_ml": _entry({"water": 0.997, "dmso": 1.100, "methanol": 0.792, "acetonitrile": 0.786}, "g/mL", "spec",
                                   CRC, "溶剂体积与摩尔数的换算（真空蒸发）"),
    "solvent.molar_mass_g_mol": _entry({"water": 18.015, "dmso": 78.14, "methanol": 32.042, "acetonitrile": 41.05}, "g/mol",
                                       "spec", NIST, "溶剂体积与摩尔数的换算（真空蒸发）"),
    "solvent.antoine_bar_k": _entry({
        "water": ((6.20963, 2354.731, 7.559, 293.0, 343.0), (5.0768, 1659.793, -45.854, 334.0, 363.0)),
        "dmso": ((5.23039, 2239.161, -29.215, 293.0, 323.0), (4.49107, 1807.002, -60.995, 325.49, 442.09)),
        "methanol": ((5.20409, 1581.341, -33.5, 288.1, 356.83),),
        "acetonitrile": ((4.27873, 1355.374, -37.853, 288.3, 362.3),),
    }, "bar, K", "spec", f"{NIST}: log10(P/bar) = A - B/(T/K + C), fits water 3 and 1, dmso 1 and 0, methanol 0, "
       "acetonitrile 0; outside every fit range the nearest fit is used (dmso 323 to 325.5 K)",
        "溶剂饱和蒸气压随温度变化，决定真空下哪种溶剂能沸腾除去"),
    # ----------------------------------------------------------- DMSO hydration (fitted to two reports)
    "hydration.uptake_ul_mm2_h": _entry(0.20, "µL/(mm²·h)", "fitted",
                                        f"{ELLSON}: 2 µL DMSO in a 1536-well plate takes up over 6% water in 1 h at about 40% RH; "
                                        "with a 2.25 mm² well opening and the equilibrium below, k = 0.20 gives 6.1% after 1 h. "
                                        f"Cross-check with {HUGHES}: about 30% water after 24 h at 59% RH in 384-well plates",
                                        "开放的 DMSO 溶液吸水速度，决定有效化合物浓度随暴露时间下降多快"),
    "hydration.equilibrium_water_per_rh": _entry(0.75, "1", "assumption",
                                                 f"linear equilibrium water fraction 0.75 RH; consistent with {HUGHES} (70% DMSO after "
                                                 "24 h at 59% RH) but not measured as an isotherm",
                                                 "DMSO 溶液在给定湿度下最终的含水比例"),
    "hydration.powder_tau_s": _entry(1800.0, "s", "assumption",
                                     f"{QUANTOS_OI} section 8.3.1 (store heads to prevent powder absorbing humidity) and {MT_GUIDE} "
                                     "(moisture uptake shows as drift) give the direction only; time constant chosen by this project",
                                     "吸湿粉末在开口容器里吸水的速度，决定称量漂移和实际化合物质量"),
    "exposure.leaky_factor": _entry(0.28, "1", "assumption", "plate_devices evaporation.leaky_factor (lidded over open ratio, survey 05)",
                                    "松盖或漏封容器相对开口容器的气体交换比例"),
    "exposure.sealed_factor": _entry(0.002, "1", "assumption", "plate_devices evaporation.sealed_factor",
                                     "拧紧或封膜容器的残余气体交换比例"),
    "evaporation.ambient_mol_s_pa_mm2": _entry(6.0e-13, "mol/(s·Pa·mm²)", "assumption",
                                               "ambient volatile solvent evaporation transfer coefficient per mm² opening and Pa driving "
                                               "pressure for stationary storage leak checks in official_ops mode",
                                               "静止存储阶段因瓶盖密封不足引发的常温溶剂蒸发损失速率"),
    # ----------------------------------------------------------- labware
    "labware.echo_384pp": _entry({"rows": 16, "columns": 24, "well_area_mm2": 12.25, "well_capacity_ul": 80.0}, "-", "assumption",
                                 f"{SLAS} for the grid; Echo Qualified 384PP (001-14555) well opening and capacity not checked against a drawing",
                                 "声波源板孔的开口面积（吸湿）和容量"),
    "labware.echo_384ldv": _entry({"rows": 16, "columns": 24, "well_area_mm2": 6.0, "well_capacity_ul": 20.0}, "-", "assumption",
                                  f"{SLAS} for the grid; Echo Qualified 384LDV (001-12782) well opening and capacity not checked against a drawing",
                                  "低死体积源板孔的开口面积（吸湿）和容量"),
    "labware.microplate_96": _entry({"rows": 8, "columns": 12, "well_area_mm2": 32.0, "well_capacity_ul": 360.0}, "-", "assumption",
                                    f"{SLAS}; area and capacity of the project's 96-well plate (examples/*.toml, PLR cor_96_wellplate_360uL)",
                                    "96 孔板的开口面积和容量"),
    "labware.microplate_384": _entry({"rows": 16, "columns": 24, "well_area_mm2": 13.0, "well_capacity_ul": 130.0}, "-", "assumption",
                                     f"{SLAS}; capacity equal to the Multidrop maximum for a standard 384 plate ({MD_MANUAL} table 4-3)",
                                     "384 孔板的开口面积和容量"),
    "labware.microplate_1536": _entry({"rows": 32, "columns": 48, "well_area_mm2": 2.25, "well_capacity_ul": 13.0}, "-", "assumption",
                                      f"{SLAS}; capacity equal to the Multidrop maximum for a standard 1536 plate ({MD_MANUAL} table 4-3)",
                                      "1536 孔板的开口面积和容量"),
    "labware.dosing_vial_rack": _entry({"positions": 30, "well_area_mm2": 110.0, "well_capacity_ul": 4000.0}, "-", "spec",
                                       f"{QUANTOS_OI} sections 5.6.3 and 9.4: QS30 autosampler, 30 positions in 6 magazines; vial "
                                       "opening and capacity are a 4 mL vial chosen by this project",
                                       "称量进样盘位数和样品瓶尺寸"),
    "labware.screw_cap_tube": _entry({"well_area_mm2": 150.0, "well_capacity_ul": 15000.0, "cap_diameter_mm": 20.0}, "-", "assumption",
                                     "a 15 mL screw-cap tube, one of the compatible capacity classes of the IntelliXcap S1 "
                                     f"({IXS_SETUP}); dimensions not checked against a drawing",
                                     "开盖机管子的开口面积、容量和盖径"),
    "labware.overflow": _entry("liquid beyond well_capacity_ul runs over the rim at the mixed composition of the well into the cell waste",
                               "µL", "assumption",
                               f"{MD_MANUAL} pp.39-40 (table 4-3 note: the user makes sure the volume fits the well) and table 9-15 "
                               f"(no error for full wells); {ECHO_CHERRY}, and the Echo surveys source wells only. Neither instrument "
                               "knows what a destination well already holds, so a full well overflows. The spill is not redistributed "
                               "to neighbouring wells (this project's choice)",
                               "分液使孔内液体超过孔容量时，多出部分按孔内混合组成溢出到废液，孔体积不超过容量"),
    # ----------------------------------------------------------- Quantos
    "quantos.target_range_mg": _entry((0.1, 220000.0), "mg", "spec", f"{QUANTOS_OI} section 8.3.2: 0.1 mg (±40%) to 220 g (±0.1%)",
                                      "目标称量的可设范围", kind="range"),
    "quantos.tolerance_range_percent": _entry((0.1, 40.0), "%", "spec", f"{QUANTOS_OI} section 8.3.2: the tolerance pairs 0.1 mg ±40% "
                                              "and 220 g ±0.1% bound the setting", "容差的可设范围", kind="range"),
    "quantos.dose_sd_mg": _entry(0.15, "mg", "fitted",
                                 f"{QUANTOS_OI} section 8.3.2 recommended tolerances for CaCO3 (1 mg 40%, 2.5 mg 20%, 5 mg 10%, 10 mg 5%, "
                                 "25 mg 2%, 50 mg 1%): a nearly constant 0.4 to 0.5 mg window, taken as about 3 sd",
                                 "落粉停止时的称量散布，小剂量时相对误差更大"),
    "quantos.readability_mg": _entry(0.01, "mg", "spec", f"{QUANTOS_OI} section 9.3: QB5 weighing module (XPE206DR class), 220 g at 0.01 mg",
                                     "称量读数的分辨率"),
    "quantos.static_bias_mg": _entry((0.1, 1.0), "mg", "assumption",
                                     f"{QUANTOS_OI} section 8.3.3: electrostatic charge of plastic containers may adversely affect the result "
                                     "and may not be fully removed by the AntiStatic Kit; magnitude chosen by this project",
                                     "塑料样品瓶静电对读数的偏差幅度（每瓶符号随机）", kind="range"),
    "quantos.static_ionizer_factor": _entry(0.25, "1", "assumption", f"{QUANTOS_OI} section 8.3.3, direction only",
                                            "电离器开启时剩余的静电偏差比例"),
    "quantos.static_tau_s": _entry(120.0, "s", "assumption", f"{MT_GUIDE}: electrostatic forces show as a drifting reading; time constant "
                                   "chosen by this project", "静电衰减时间，决定称后读数漂移"),
    "quantos.dose_base_s": _entry(30.0, "s", "assumption", "per-dose overhead (tare, head lowering, settling); no vendor timing",
                                  "每次落粉的固定耗时"),
    "quantos.dose_rate_s_per_mg": _entry(0.2, "s/mg", "assumption", "dosing time per mg of powder; no vendor timing",
                                         "落粉时间随剂量增长"),
    "quantos.drift_window_s": _entry(10.0, "s", "assumption", "settling window over which the reported drift is measured",
                                     "称后漂移的测量窗口"),
    "quantos.drift_noise_mg_min": _entry(0.01, "mg/min", "assumption", "reading noise on the drift estimate",
                                         "漂移读数的噪声"),
    "quantos.unzeroed_offset_mg": _entry((0.8, 2.5), "mg", "assumption",
                                         f"{QUANTOS_OI} section 6.2 and {MT_GUIDE}: dosing without zeroing/taring after opening "
                                         "or loading introduces a residual pan offset (magnitude chosen by this project)",
                                         "未执行 zero_balance 直接称粉时的系统去皮零点偏置范围", kind="range"),
    "quantos.unzeroed_drift_mg_min": _entry(1.5, "mg/min", "assumption",
                                            f"{MT_GUIDE}: unzeroed balance pan stability drift during dosing without prior zeroing",
                                            "未执行 zero_balance 时称量读数的额外零点漂移速率"),
    # ----------------------------------------------------------- IntelliXcap S1
    "intellixcap.cycle_times_s": _entry({1: (1.1, 1.0), 2: (1.1, 0.7), 3: (1.9, 1.8)}, "s", "spec",
                                        f"{IXS_SETUP}: cycle-time settings 1 to 3 as (decap, recap) seconds, manual p.22",
                                        "开盖和拧盖周期耗时"),
    "intellixcap.release_delay_s": _entry(1.0, "s", "assumption", f"{IXS_SETUP}: delayed-release hold, not stated in the manual",
                                          "延迟释放模式松爪前的停留"),
    "intellixcap.cap_diameter_range_mm": _entry((11.0, 40.0), "mm", "spec", f"{IXS_SETUP}: compatible cap diameters 11 to 40 mm",
                                                "可处理的管盖直径", kind="range"),
    "intellixcap.factory_torque_ncm": _entry(5.5, "N·cm", "spec", f"{IXS_SPEC}: 96-format factory capping torque limit 5.5 N·cm",
                                             "开盖机出厂旋盖扭矩规格"),
    "intellixcap.torque_calibrate_s": _entry(12.0, "s", "assumption", f"{IXS_SPEC}: automated driver torque calibration cycle duration",
                                             "扭矩校准程序耗时"),
    "intellixcap.uncalibrated_torque_drift_ncm": _entry((0.8, 2.2), "N·cm", "assumption",
                                                        f"{IXS_SPEC}: hidden driver torque drift/wear before calibration causing "
                                                        "under-torqued leaky seals (never exposed publicly)",
                                                        "未做扭矩校准时的隐匿扭矩漂移幅度（仅用于内部密封退化）", kind="range"),
    # ----------------------------------------------------------- miVac 2 Duo
    "mivac.temperature_range_c": _entry((30.0, 80.0), "°C", "spec", f"{MIVAC_BROCHURE}; {MIVAC_SETUP}: 30 to 80 °C or off",
                                        "腔温设定范围", kind="range"),
    "mivac.time_range_s": _entry((60.0, 86400.0), "s", "spec", f"{MIVAC_SETUP}: run.configure duration_s 60 to 86400 s",
                                 "TOTAL 与 HEAT 时间的设定范围", kind="range"),
    "mivac.positions": _entry(6, "plate", "spec", f"{MIVAC_BROCHURE}: the Duo holds 6 shallow plates in two swing baskets",
                              "可装载的板位数"),
    "mivac.ultimate_pressure_pa": _entry(1000.0, "Pa", "spec", f"{MIVAC_BROCHURE}: Duo pump ultimate vacuum < 10 mbar, taken at the bound",
                                         "泵的极限压力，低于该压力仍不沸腾的溶剂（DMSO）几乎不被除去"),
    "mivac.atmospheric_pressure_pa": _entry(101325.0, "Pa", "spec", "standard atmosphere 101.325 kPa (vented chamber pressure unlocking lid)",
                                            "腔体泄压后的常压基准"),
    "mivac.cold_trap_target_range_c": _entry((-55.0, -30.0), "°C", "spec",
                                             f"{SPEEDTRAP_MANUAL}: continuous chilling operating band around -50 °C",
                                             "冷阱预冷目标温度范围", kind="range"),
    "mivac.cold_trap_default_c": _entry(-50.0, "°C", "spec", f"{SPEEDTRAP_MANUAL}: continuous chilling operating point -50 °C",
                                        "冷阱默认预冷目标温度"),
    "mivac.cold_trap_ready_c": _entry(-40.0, "°C", "assumption",
                                      f"{SPEEDTRAP_MANUAL}: condenser coil ceiling below which solvent vapors condense efficiently",
                                      "冷阱达到有效冷凝与防暴沸的温度阈值"),
    "mivac.cold_trap_cool_rate_c_s": _entry(0.24, "°C/s", "assumption",
                                            f"{SPEEDTRAP_MANUAL}: condenser pre-cool rate (22 °C to -50 °C in 300 s)",
                                            "冷阱预冷降温速率"),
    "mivac.vent_chamber_s": _entry(15.0, "s", "assumption",
                                   f"{SPEEDTRAP_MANUAL}: atmospheric vent cycle duration required to release vacuum lid interlock",
                                   "腔体泄压至常压耗时"),
    "mivac.warm_trap_pressure_penalty_pa": _entry(3500.0, "Pa", "assumption",
                                                  f"{SPEEDTRAP_MANUAL}: uncondensed vapor back-pressure raising effective chamber vacuum "
                                                  "floor when cold trap is not precooled",
                                                  "冷阱未预冷时未冷凝蒸汽导致的有效真空度劣化"),
    "mivac.warm_trap_exhaust_loss_fraction": _entry(0.65, "1", "assumption",
                                                    f"{SPEEDTRAP_MANUAL}: share of evaporated solvent bypassing a warm cold trap to pump "
                                                    "exhaust instead of condensing into the trap jar",
                                                    "冷阱未预冷时的溶剂冷凝回收率损失比例"),
    "mivac.uncooled_bumping_loss_fraction": _entry(0.18, "1", "assumption",
                                                   f"{SPEEDTRAP_MANUAL}: liquid and solute bumping loss fraction when concentrating under "
                                                   "vacuum without a precooled cold trap",
                                                   "冷阱未预冷直接真空浓缩时的暴沸液滴与溶质损失比例"),
    "mivac.pump_duty": _entry({"H2O": 0.8, "-OH": 0.9, "---": 1.0}, "1", "assumption",
                              f"{MIVAC_SETUP}: water_pump_duty 0.8 and alcohol_pump_duty 0.9 of the timed vent sequence (host assumptions); "
                              "--- runs without venting", "不同运行类型的抽气占空比"),
    "mivac.mass_transfer_mol_s_pa_mm2": _entry(6e-12, "mol/(s·Pa·mm²)", "assumption",
                                               f"boiling-only surrogate of {MIVAC_SETUP} scaled per well opening; chosen so 100 µL water in a "
                                               "96-well plate dries in about 1.5 h at 40 °C. Calibratable by weighing a water plate",
                                               "真空蒸发的传质系数，决定溶剂除去速度"),
    "mivac.sample_tau_s": _entry(300.0, "s", "assumption", "e-folding time of the sample temperature towards the chamber setpoint while "
                                 "heating; the simulation uses 20 s", "样品升温速度"),
    "mivac.imbalance_tolerance_g": _entry(5.0, "g", "assumption", f"{MIVAC_SETUP}: Er 07 follows a rotor imbalance; tolerance chosen "
                                          "by this project", "左右摆篮负载差超过此值时报转子失衡"),
    "mivac.plate_tare_g": _entry(25.0, "g", "assumption", "mass of an empty shallow plate for the balance check",
                                 "空板质量（配平检查）"),
    # ----------------------------------------------------------- Echo 650
    "echo.drop_nl": _entry(2.5, "nL", "spec", f"{ECHO_BROCHURE}: 2.5 nL droplets on every 650-series model", "转移体积的最小增量"),
    "echo.transfer_range_nl": _entry((2.5, 5000.0), "nL", "spec", ECHO_RANGE, "单次转移的可设体积", kind="range"),
    "echo.drops_per_s": _entry(700.0, "1/s", "spec", ECHO_PAGE, "转移耗时（喷滴速率上限）"),
    "echo.move_s": _entry(0.4, "s", "assumption", "transducer and plate move per pick-list row; no vendor timing", "每行转移的固定耗时"),
    "echo.survey_s_per_well": _entry(0.15, "s", "assumption", "survey time per well; no vendor timing", "测量源板耗时"),
    "echo.calibrations": _entry({
        "384PP_DMSO2": {"plate": "echo_384pp", "fluid": "dmso", "min_ul": 15.0, "max_ul": 65.0},
        "384PP_AQ_SP2": {"plate": "echo_384pp", "fluid": "aqueous", "min_ul": 15.0, "max_ul": 65.0},
        "384PP_AQ_GP3": {"plate": "echo_384pp", "fluid": "aqueous", "min_ul": 15.0, "max_ul": 65.0},
        "384PP_AQ_CP": {"plate": "echo_384pp", "fluid": "aqueous", "min_ul": 20.0, "max_ul": 50.0},
        "384LDV_DMSO": {"plate": "echo_384ldv", "fluid": "dmso", "min_ul": 2.5, "max_ul": 12.0},
        "384LDV_AQ_B2": {"plate": "echo_384ldv", "fluid": "aqueous", "min_ul": 3.0, "max_ul": 12.0},
        "384LDV_AQ_P2": {"plate": "echo_384ldv", "fluid": "aqueous", "min_ul": 6.0, "max_ul": 16.0},
    }, "µL", "spec", f"{ECHO_SOP}; calibration names are the Echo source plate types", "每种板型与液体类型的可用孔体积范围，超出时该行转移被跳过"),
    "echo.dmso_min_fraction": _entry(0.70, "1", "spec", f"{ECHO_SOP} table 1 (70 to 100% DMSO); {HUGHES}: the survey stops below 70% DMSO",
                                     "DMSO 校准可用的最低 DMSO 比例"),
    "echo.bias": _entry((-0.05, 0.05), "1", "assumption", f"per-calibration systematic volume error, inside the <10% accuracy of {ECHO_PAGE}",
                        "每种校准的系统体积偏差（隐藏，每个实例抽取）", kind="range"),
    "echo.cv": _entry((0.01, 0.06), "1", "assumption", f"per-calibration transfer CV, inside the <8% CV of {ECHO_PAGE}",
                      "每种校准的随机体积误差（隐藏，每个实例抽取）", kind="range"),
    "echo.survey_volume_cv": _entry(0.02, "1", "assumption", f"survey volume noise, below the <4% CV of {OLECHNO}",
                                    "测量源板体积读数的噪声"),
    "echo.survey_dmso_sd_percent": _entry(1.0, "%", "assumption", f"survey DMSO noise, below the <3% accuracy of {ELLSON}",
                                          "测量源板 DMSO 比例读数的噪声"),
    # ----------------------------------------------------------- Multidrop Combi
    "multidrop.cassettes": _entry({
        "small": {"range_ul": (0.5, 50.0), "increment_ul": 0.5, "dead_ul": 1000.0, "predispense_ul": (1.0, 10000.0, 2.0),
                  "cv": ((0.5, 0.10), (2.0, 0.05), (10.0, 0.03)), "accuracy": ((2.0, 0.10), (10.0, 0.05))},
        "standard": {"range_ul": (5.0, 2500.0), "increment_ul": 5.0, "dead_ul": 7000.0, "predispense_ul": (10.0, 10000.0, 20.0),
                     "cv": ((5.0, 0.10), (20.0, 0.015), (100.0, 0.01)), "accuracy": ((5.0, 0.03), (20.0, 0.02), (100.0, 0.01))},
    }, "µL", "spec", f"{MD_SHEET}: range, increment, dead volume (<1 mL, <7 mL), CV and accuracy points; {MD_MANUAL} pp.51-52 pre-dispense "
       "range and default", "两种分液管的可设体积、死体积、预分液和规格误差（按对数体积插值）"),
    "multidrop.official_prime_ul": _entry({
        "maximum": 10000.0, "standard": {"minimum": 10.0, "increment": 5.0},
        "small": {"minimum": 1.0, "increment": 0.5},
    }, "µL", "spec", "Thermo Scientific FILLit Software for Multidrop Combi User Manual N17561 Rev. 1.1, p.56, Prime",
        "官方模式每步 Prime 的允许体积和管盒步进"),
    "multidrop.plate_max_ul": _entry({"microplate_96": 500.0, "microplate_384": 130.0, "microplate_1536": 13.0,
                                      "echo_384pp": 65.0, "echo_384ldv": 12.0}, "µL", "spec",
                                     f"{MD_MANUAL} table 4-3 (96, 384 and 1536 standard plates); the Echo source plates use the Echo "
                                     "working maximum", "每种板型允许的最大分液体积"),
    "multidrop.bias_scale": _entry((-0.5, 0.5), "1", "assumption", "per-instance systematic error as a fraction of the accuracy specification",
                                   "分液系统偏差（隐藏，每个实例抽取）", kind="range"),
    "multidrop.cv_scale": _entry((0.3, 1.0), "1", "assumption", "per-instance CV as a fraction of the CV specification",
                                 "分液随机误差（隐藏，每个实例抽取）", kind="range"),
    "multidrop.clog_probability": _entry(0.5, "1", "assumption", "share of instances with one partly clogged tip; no field data",
                                         "实例中出现部分堵塞枪嘴的比例"),
    "multidrop.clog_fraction": _entry((0.0, 0.95), "1", "assumption",
                                      f"{MD_MANUAL} p.74 documents clogging and its cleaning only; the delivered fraction of a clogged tip "
                                      "is chosen by this project and includes near-zero effects", "堵塞枪嘴实际排出的体积比例", kind="range"),
    "multidrop.column_base_s": _entry(0.217, "s", "fitted", f"{MD_SHEET}: 384-well plate 1 µL in 6 s and 10 µL in 13 s, per column",
                                      "分液耗时（每列固定部分）"),
    "multidrop.column_s_per_ul": _entry(0.0324, "s/µL", "fitted", f"{MD_SHEET}: 384-well plate 1 µL in 6 s and 10 µL in 13 s, per column",
                                        "分液耗时随体积增长"),
    "multidrop.prime_s_per_ml": _entry(10.0, "s/mL", "assumption", "priming time per mL; no vendor timing", "灌注耗时"),
    "echo.degas_duration_s": _entry(
        90.0, "s", "assumption",
        f"{ECHO_BROCHURE} and Beckman Coulter Echo 650 User Guide (coupling fluid recirculation and degassing before acoustic ejection; duration chosen for official_ops)",
        "耦合液除气达到就绪状态所需的标准耗时与半程取消基准",
    ),
    "echo.undegassed_bubble_attenuation": _entry(
        0.30, "1", "assumption",
        f"{ECHO_BROCHURE}: microbubbles in un-degassed coupling fluid scatter focused ultrasound energy, causing systematic drop underdelivery until degassed in official_ops mode",
        "耦合液未除气时声波液滴排出的系统性欠排比例（隐藏）",
    ),
    "echo.undegassed_cv_multiplier": _entry(
        2.5, "1", "assumption",
        f"{ECHO_BROCHURE}: acoustic scattering by coupling-fluid microbubbles increases droplet volume scatter until degassed in official_ops mode",
        "耦合液未除气时声波转移随机误差 CV 的放大倍数（隐藏）",
    ),
    "multidrop.flush_min_volume_ul": _entry(
        5000.0, "µL", "spec",
        f"{MD_MANUAL} section 5.3 / chapter 6: flushing and cleaning the dispensing cassette tubing between reagents; minimum wash flush volume",
        "分液盒彻底冲洗所需的最小清洗体积（未冲满则存在残留交叉污染）",
    ),
    "multidrop.flush_s_per_ml": _entry(
        6.0, "s/mL", "assumption",
        f"{MD_MANUAL}: peristaltic cassette flush timing per mL in official_ops mode",
        "分液盒冲洗作业耗时与半程取消结算进度",
    ),
    "multidrop.unflushed_carryover_fraction": _entry(
        0.35, "1", "assumption",
        f"{MD_MANUAL} section 5.3: without flushing between reagents, residual liquid in cassette tubing dead volume and walls carries over into the next primed reagent in official_ops mode",
        "未冲洗直接换液时旧管路液体滞留并混入新管路的比例（隐藏，严格质量守恒）",
    ),
    "multidrop.empty_wall_film_fraction": _entry(
        0.06, "1", "assumption",
        f"{MD_MANUAL} section 5.3: emptying a cassette without a cleaning flush leaves a residual wall film inside the 8-tube manifold in official_ops mode",
        "仅排空未冲洗时管壁残留的旧试剂比例（隐藏，严格质量守恒）",
    ),
}


def P(name):
    return PARAMETERS[name].get("value", PARAMETERS[name].get("range"))


# ---------------------------------------------------------------- components

SOLVENTS = ("water", "dmso", "methanol", "acetonitrile")
SOLVENT = {name: f"solvent_{name}" for name in SOLVENTS}
COMPOUND, IMPURITY = "compound_A", "impurity_B"
CHANGES = {
    "acoustic_transfer": ("liquid", COMPOUND, IMPURITY, *SOLVENT.values()),
    "reagent_dispense": ("liquid", COMPOUND, IMPURITY, *SOLVENT.values()),
    "powder_dose": (COMPOUND, IMPURITY, SOLVENT["water"]),
    "vacuum_evaporation": ("liquid", *SOLVENT.values()),
    "hydration": ("liquid", SOLVENT["water"]),
    "decap_cycle": (),
}


def _ensure(ctype, needed=()):
    """Register a component, or reuse one another module registered under the same name (same kind and unit)."""
    if ctype.name in sample_state.REGISTRY:
        existing = sample_state.component_type(ctype.name)
        if existing.kind != ctype.kind or existing.unit != ctype.unit or set(needed) - set(existing.properties):
            raise ValueError(f"component {ctype.name} is registered with another kind, unit or properties")
        return existing
    return sample_state.register(ctype)


for _name in SOLVENTS:
    _ensure(sample_state.ComponentType(SOLVENT[_name], "solute", "µL", description=f"Solvent {_name}, as liquid volume."))
# Compound A and impurity B are the synthetic small molecules of the analytical QC station (batch 1), so material
# prepared here can be analysed there; importing analytical_devices registers them (solute, nmol). Their
# monoisotopic mass converts powder mass to amount. Hygroscopicity is a property of the powder lot held by the cell
# (CompoundManagementCell(hygroscopicity=...)), not of the component type.
from labdojo.simulator import analytical_devices as _analytical  # noqa: E402,F401

for _name in (COMPOUND, IMPURITY):
    if sample_state.component_type(_name).unit != "nmol" or "monoisotopic_mass_da" not in sample_state.component_type(_name).properties:
        raise ValueError(f"{_name} must be the nmol small molecule of analytical_devices")
PARAMETERS["component.molar_mass"] = _entry("monoisotopic_mass_da of analytical_devices.SMALL_MOLECULES", "g/mol", "assumption",
                                            "the monoisotopic mass of the synthetic molecule stands in for its average molar mass "
                                            "(difference below 0.5% for a molecule near 310 Da)", "粉末质量与摩尔量的换算")
PARAMETERS["component.hygroscopic_capacity_default"] = _entry(0.0, "g/g", "assumption",
                                                              "powder lots are not hygroscopic unless the cell sets a capacity (g water per g powder at RH 1)",
                                                              "粉末在开口容器中的吸水量上限")
