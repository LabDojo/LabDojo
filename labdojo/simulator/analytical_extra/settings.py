"""Batch 5a analytical instruments: error taxonomy, method settings, schemas, and SETTING_EVIDENCE."""

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import analytical_station as st
from labdojo.simulator import device_commands as dc
from labdojo.simulator.analytical_extra.constants import (
    INTERNAL_STANDARDS, ISOTOPES, PARAMETERS, _IUPAC, _EA_SETUP, _IC_SETUP, _ICP_SETUP, _SFC_SETUP, _TOC_SETUP, _p,
)
from labdojo.simulator.analytical_extra.instruments_chromatography import (
    IC_COLUMN, MODIFIERS, SFC_COLUMNS,
)
from labdojo.simulator.analytical_extra.instruments_elemental_spe import (
    CHNS_MODES, COLLECT_TARGETS, FORMATS, GASES, MEDIA, OPERATIONS, TOC_CHANNELS,
)


# ================================================================ station layer: settings, commands, manual

S = st.S
ValidationError, FrameworkError, UndefinedExecutionError = dc.ValidationError, dc.FrameworkError, dc.UndefinedExecutionError
mcp_error = dc.mcp_error

ERRORS = dict(st.ERRORS) | {
    "NotEnoughSolvent": "A solvent bottle holds less than the method needs plus its 4 mL dead volume.",
    "NotEnoughSample": "A sample well or vial holds less than the load or the sequence needs.",
    "SampleLimit": "A capsule exceeds the sample mass or element mass the combustion tube accepts.",
}
OFFICIAL_ERRORS = dict(ad.OFFICIAL_ERRORS) | {
    "DoorOpen": "The safety enclosure door is open; close it before running pressurized SPE steps.",
    "DoorClosed": "The safety enclosure door is closed; open it before placing or removing vials.",
    "PlasmaNotIgnited": "The argon ICP plasma is not ignited; call ignite_plasma before tuning or running a sequence.",
}


class AnalyticalExtraError(dc.DefinedExecutionError):
    """SiLA 2 DefinedExecutionError with an identifier of this station's ERRORS table."""

    def __init__(self, error_id, message, fix=None, job=None, *, official=False):
        if error_id not in ERRORS and not (official and error_id in OFFICIAL_ERRORS):
            raise AssertionError(f"undeclared error id {error_id}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


def _src(name):
    return PARAMETERS[name]["source"]


_CHROMELEON = "Thermo Scientific Chromeleon CDS instrument method (pump, eluent generator, suppressor, CD detector)"
_RECORDED = "recorded only: "


def ic_settings(ambient):
    flow = _p("ic.flow_ml_min")
    col_lo, col_hi = _p("ic.column_temperature_c")
    cell_above, cell_hi = _p("ic.cell_temperature_c")
    return {
        "column": S("string", "-", "installed separator and guard column", default=IC_COLUMN, enum=[IC_COLUMN], evidence="spec",
                    source="simulation consumables (IonPac AS18 and AG18, 4 mm)", affects="死体积与柱效"),
        "flow": S("number", "mL/min", "pump flow; with the eluent generator 0.1 to 3 mL/min", default=1.0, minimum=flow[0], maximum=flow[1],
                  step=0.001, evidence="spec", source=_src("ic.flow_ml_min"), affects="保留时间按 1/流速缩短，峰面积按 1/流速变小，柱压升高"),
        "eluent_concentration": S("number", "mM", "KOH concentration the eluent generator produces at the start (isocratic if no timetable)",
                                  default=23.0, minimum=_p("ic.eluent_mm")[0], maximum=_p("ic.eluent_mm")[1], step=0.01, evidence="spec",
                                  source=_src("ic.eluent_mm"), affects="浓度越高保留越短，多价离子变化更大（斜率等于电荷数）"),
        "timetable": S("ic_timetable", "-", "eluent generator gradient: rows {time (min), concentration (mM)} with increasing times; linear "
                       "between rows, holds after the last row", default=[], evidence="spec", source=_CHROMELEON, affects="梯度程序",
                       max_rows=50, fields={"time": "min", "concentration": "mM"}),
        "run_time": S("number", "min", "data acquisition time of one injection", default=15.0, minimum=0.1, maximum=120.0, evidence="spec",
                      source=f"{_IC_SETUP} METHOD run_s 0.1 to 7200 s", affects="采集时长"),
        "injection_volume": S("number", "µL", "sample volume injected onto the column", default=25.0, minimum=0.1, maximum=1000.0, step=0.1,
                              evidence="spec", source=f"{_IC_SETUP} METHOD injection_m3 1e-10 to 1e-6", affects="峰面积与进样量成正比"),
        "flush_volume": S("number", "µL", "sample drawn through the loop before the injection (goes to waste)", default=100.0, minimum=0.0,
                          maximum=1000.0, evidence="assumption", source="autosampler flush volume; range assumed", affects="样品消耗"),
        "column_temperature": S("number", "°C", "column compartment setpoint", default=30.0, minimum=max(col_lo, ambient + _p("ic.column_above_ambient_c")),
                                maximum=col_hi, step=0.1, evidence="spec", source=_src("ic.column_temperature_c"),
                                affects="温度升高保留略降，易极化离子（溴、硝酸根）降得更多"),
        "cell_temperature": S("number", "°C", "conductivity cell temperature", default=35.0, minimum=ambient + cell_above, maximum=cell_hi, step=0.1,
                              evidence="spec", source=_src("ic.cell_temperature_c"), affects="与温度补偿系数一起决定读数"),
        "temperature_compensation": S("number", "%/°C", "temperature compensation factor of the conductivity reading (reference 25 °C)",
                                      default=1.7, minimum=0.0, maximum=3.0, step=0.1, evidence="spec",
                                      source=f"{_IC_SETUP} detector.configure temp_comp_pct_per_k 0 to 3", affects="补偿系数与溶液真实系数不符时读数偏离"),
        "suppressor_current": S("number", "mA", "suppressor current; full suppression needs about 2.47 x mM x mL/min", default=57.0,
                                minimum=_p("ic.suppressor_current_ma")[0], maximum=_p("ic.suppressor_current_ma")[1], step=1.0,
                                evidence="spec", source=_src("ic.suppressor_current_factor"),
                                affects="电流不足时背景电导升高、峰变小甚至为负；过大时噪声升高"),
        "rise_time": S("number", "s", "detector rise time (data filter)", default=2.0, enum=list(_p("ic.rise_times_s")), evidence="spec",
                       source=_src("ic.rise_times_s"), affects="上升时间越长噪声越低、窄峰被压低"),
        "data_collection_rate": S("number", "Hz", "conductivity data rate", default=5.0, enum=[1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0],
                                  evidence="assumption", source="Chromeleon CD data collection rates; list assumed", affects="采样点数"),
        "max_pressure": S("number", "psi", "upper pressure limit; a method above it is refused", default=4500.0, minimum=0.0,
                          maximum=_p("ic.pressure_limit_psi"), evidence="spec", source=_src("ic.pressure_limit_psi"), affects="压力上限"),
        "components": S("component_table", "-", "processing: component table rows {name, retention_time (min), window (min)}; the largest peak "
                        "inside each window gets the name; standard rows calibrate named components", default=[], evidence="spec",
                        source="Chromeleon processing method component table", affects="峰命名与定量", max_rows=30,
                        fields={"name": "-", "retention_time": "min", "window": "min"}),
    }


def sfc_settings(ambient):
    rates = [entry[0] for entry in ad._p("detector.peakwidth_ladder")]
    flow, inj = _p("sfc.flow_ml_min"), _p("sfc.injection_volume_ul")
    bpr, bpr_t = _p("sfc.bpr_bar"), _p("sfc.bpr_temperature_c")
    return {
        "column": S("string", "-", "installed column (selector or phase, dimensions, particle size)", default=next(iter(SFC_COLUMNS)),
                    enum=list(SFC_COLUMNS), evidence="assumption", source=_src("sfc.columns"), affects="死体积、柱效、柱压，手性柱可拆分对映体"),
        "modifier": S("string", "-", "modifier solvent on channel B", default="methanol", enum=list(MODIFIERS), evidence="assumption",
                      source=_src("sfc.modifiers"), affects="改性剂越弱保留越强，手性选择性也随之改变"),
        "flow": S("number", "mL/min", "total flow of CO2 and modifier", default=3.0, minimum=flow[0], maximum=flow[1], step=0.001,
                  evidence="spec", source=_src("sfc.flow_ml_min"), affects="保留时间按 1/流速，柱压随流速升高"),
        "solvent_b": S("number", "%", "initial modifier share in CO2", default=20.0, minimum=0.0, maximum=100.0, step=0.1, evidence="spec",
                       source=_src("sfc.flow_ml_min"), affects="改性剂比例越高保留越弱（log k 对 log 比例斜率 1.5）"),
        "timetable": S("timetable", "-", "pump timetable: rows {time (min), solvent_b (%)} with increasing times; linear between rows",
                       default=[], evidence="spec", source="Agilent pump timetable (time, composition)", affects="改性剂梯度", max_rows=20,
                       time_maximum=99999.0),
        "stoptime": S("number", "min", "run time of one injection", default=15.0, minimum=0.01, maximum=60.0, evidence="spec",
                      source=f"{_SFC_SETUP} METHOD run_time_s 10 to 3600 s", affects="采集时长"),
        "posttime": S("number", "min", "re-equilibration time after each run", default=0.0, minimum=0.0, maximum=60.0, evidence="spec",
                      source=st._LCHELP_STOP, affects="后运行时间不足时下一针仍带上一针结束时的改性剂比例"),
        "max_pressure": S("number", "bar", "upper pump pressure limit", default=400.0, minimum=0.0, maximum=_p("sfc.pressure_limit_bar"),
                          evidence="spec", source=_src("sfc.pressure_limit_bar"), affects="压力上限"),
        "injection_volume": S("number", "µL", "volume injected", default=5.0, minimum=inj[0], maximum=inj[1], step=0.1, evidence="spec",
                              source=_src("sfc.injection_volume_ul"), affects="峰面积与进样量成正比"),
        "needle_wash": S("boolean", "-", "needle wash between injections", default=True, enum=[False, True], evidence="assumption",
                         source=_src("sfc.carryover_fraction"), affects="残留比例"),
        "column_temperature": S("number", "°C", "column thermostat setpoint", default=40.0, minimum=max(4.0, ambient - 10.0),
                                maximum=_p("sfc.column_temperature_max_c"), step=0.1, evidence="spec", source=_src("sfc.column_temperature_max_c"),
                                affects="升温使 CO2 密度下降、保留增强，手性选择性下降"),
        "bpr_pressure": S("number", "bar", "back pressure regulator setpoint", default=150.0, minimum=bpr[0], maximum=bpr[1], step=0.1,
                          evidence="spec", source=_src("sfc.bpr_bar"), affects="背压越高 CO2 密度越大、保留越弱"),
        "bpr_temperature": S("number", "°C", "back pressure regulator heater", default=60.0, minimum=bpr_t[0], maximum=bpr_t[1], step=0.1,
                             effect="recorded", evidence="spec", source=_src("sfc.bpr_temperature_c"),
                             affects=_RECORDED + "the BPR heater prevents icing; its effect on the detector baseline is not modelled"),
        "wavelength": S("number", "nm", "DAD signal wavelength", default=230.0, minimum=190.0, maximum=950.0, step=1.0, evidence="spec",
                        source=_src("sfc.wavelength_nm"), affects="按各组分在该波长的吸光系数改变峰面积"),
        "peakwidth": S("number", "min", "peak width setting (> value, min); sets the response time and the data rate as on the LC",
                       default=0.025, enum=rates, evidence="spec", source=ad.PARAMETERS["detector.peakwidth_ladder"]["source"],
                       affects="响应时间越长噪声越低、窄峰被压低"),
        "height_reject": S("number", "mAU", "integration: peaks lower than this are not reported", default=0.0, minimum=0.0, maximum=1e6,
                           evidence="spec", source=st._CDS, affects="积分阈值"),
        "area_reject": S("number", "mAU*s", "integration: peaks with a smaller area are not reported", default=0.0, minimum=0.0, maximum=1e9,
                         evidence="spec", source=st._CDS, affects="积分阈值"),
    }


_LABSOL = "Shimadzu LabSolutions ICPMS method (plasma, cell gas, isotopes, internal standard, acquisition)"


def icp_settings(ambient):
    rf = _p("icp.rf_power_w")
    he = _p("icp.helium_ml_min")
    analytes = [iso for iso, (symbol, _, _) in ISOTOPES.items() if symbol not in INTERNAL_STANDARDS]
    standards = [iso for iso, (symbol, _, _) in ISOTOPES.items() if symbol in INTERNAL_STANDARDS]
    return {
        "rf_power": S("number", "W", "RF generator power", default=1200.0, minimum=rf[0], maximum=rf[1], step=10.0, evidence="spec",
                      source=_src("icp.rf_power_w"), affects="功率越高等离子体越热，高电离能元素（As、Hg）的灵敏度升高最多"),
        "plasma_gas_flow": S("number", "L/min", "plasma (outer) argon flow", default=8.0, minimum=5.0, maximum=10.0, step=0.1, effect="recorded",
                             evidence="assumption", source=_src("icp.argon_total_l_min"), affects=_RECORDED + "torch cooling only"),
        "auxiliary_gas_flow": S("number", "L/min", "auxiliary argon flow", default=1.1, minimum=0.0, maximum=2.0, step=0.1, effect="recorded",
                                evidence="assumption", source=_src("icp.argon_total_l_min"), affects=_RECORDED + "plasma position not modelled"),
        "carrier_gas_flow": S("number", "L/min", "nebulizer (carrier) argon flow", default=0.7, minimum=0.3, maximum=1.5, step=0.01,
                              evidence="assumption", source=_src("icp.carrier_gas_optimum_l_min"), affects="偏离最佳值时所有元素灵敏度下降"),
        "cell_gas_flow": S("number", "mL/min", "helium flow into the collision cell (kinetic energy discrimination)", default=6.0,
                           minimum=he[0], maximum=he[1], step=0.1, evidence="spec", source=_src("icp.helium_ml_min"),
                           affects="多原子离子（ArCl、ClO、ArC）降低约十倍于分析离子的损失"),
        "isotopes": S("isotope_list", "-", "analyte isotopes to acquire (mass number and element)", default=["51V", "59Co", "60Ni", "75As", "111Cd",
                      "202Hg", "208Pb"], enum=analytes + standards, evidence="measured", source=_IUPAC, affects="采集的质量数", max_items=32),
        "internal_standard": S("string", "-", "internal standard isotope for every analyte (added to all solutions by the analyst), or none",
                               default="115In", enum=["none"] + standards, evidence="spec", source=f"{_ICP_SETUP} internal_standard_isotope_id",
                               affects="分析物与内标计数之比校正基体抑制和进样波动；质量相近的内标校正得更好"),
        "internal_standard_assignment": S("is_assignment", "-", "per-analyte internal standard rows {isotope, internal_standard} that override "
                                          "the default", default=[], evidence="spec", source=_LABSOL, affects="逐元素内标", max_rows=32,
                                          fields={"isotope": "-", "internal_standard": "-"}),
        "dwell_time": S("number", "s", "integration time per mass per sweep", default=0.05, minimum=0.001, maximum=10.0, step=0.001,
                        evidence="spec", source=f"{_ICP_SETUP} METHOD dwell_s 0.001 to 10", affects="计数越多统计噪声越小"),
        "sweeps": S("integer", "1", "sweeps over the mass list per replicate", default=20, minimum=1, maximum=1000, evidence="spec",
                    source=f"{_ICP_SETUP} METHOD sweeps 1 to 1000", affects="计数时间"),
        "replicates": S("integer", "1", "replicate readings per sample", default=3, minimum=1, maximum=20, evidence="spec",
                        source=f"{_ICP_SETUP} METHOD repeats 1 to 20", affects="RSD 与样品消耗"),
        "uptake_time": S("number", "s", "sample uptake and stabilization before the readings", default=40.0, minimum=0.02, maximum=600.0,
                         evidence="spec", source=f"{_ICP_SETUP} METHOD stabilization_s 0.02 to 600", affects="不足时信号尚未稳定而偏低"),
        "rinse_time": S("number", "s", "rinse after each sample", default=30.0, minimum=0.02, maximum=600.0, evidence="spec",
                        source=f"{_ICP_SETUP} METHOD flush_s 0.02 to 600", affects="冲洗不足时上一样品的记忆效应（汞最慢）带入下一样品"),
        "deadtime_correction": S("boolean", "-", "correct pulse counts for the detector dead time", default=True, enum=[False, True],
                                 evidence="spec", source=f"{_ICP_SETUP} METHOD deadtime_correction", affects="高计数率下的线性"),
    }


def chns_settings(ambient):
    furnace = _p("ea.furnace_max_c")
    return {
        "mode": S("string", "-", "operating mode (elements determined)", default="CHNS", enum=list(CHNS_MODES), evidence="spec",
                  source=f"{_EA_SETUP} modes", affects="报告哪些元素"),
        "combustion_temperature": S("number", "°C", "combustion tube temperature", default=1150.0, minimum=600.0, maximum=furnace, step=1.0,
                                    evidence="spec", source=f"{_src('ea.furnace_max_c')}; lower bound from the simulation reaction cutoff 873 K",
                                    affects="温度低时碳和硫燃烧不完全，C、S 偏低"),
        "reduction_temperature": S("number", "°C", "reduction tube temperature", default=850.0, minimum=400.0, maximum=furnace, step=1.0,
                                   evidence="spec", source=f"{_src('ea.furnace_max_c')}; lower bound from the simulation reaction cutoff 673 K",
                                   affects="温度低时氮氧化物还原不完全，N 偏低"),
        "oxygen_dosing_time": S("number", "s", "oxygen dosing time at the combustion", default=90.0, minimum=0.0, maximum=300.0, step=1.0,
                                evidence="assumption", source=_src("ea.oxygen_flow_ml_min"), affects="供氧不足时燃烧不完全，各元素偏低"),
    }


def toc_settings(ambient):
    inj = _p("toc.injection_volume_ul")
    return {
        "analysis": S("string", "-", "default analysis of a row: TC, IC, TOC (TC - IC) or NPOC (acidify, sparge, TC)", default="NPOC",
                      enum=list(TOC_CHANNELS), evidence="spec", source=f"{_TOC_SETUP} METHOD mode", affects="测定通道"),
        "injection_volume": S("number", "µL", "injection volume", default=50.0, minimum=inj[0], maximum=inj[1], step=1.0, evidence="spec",
                              source=_src("toc.injection_volume_ul"), affects="峰面积与进样碳量成正比"),
        "number_of_injections": S("integer", "1", "injections averaged per channel", default=2, minimum=1, maximum=10, evidence="spec",
                                  source=f"{_TOC_SETUP} METHOD repeats 1 to 10", affects="平均次数"),
        "max_injections": S("integer", "1", "injections allowed when the CV of the averaged injections exceeds cv_limit", default=3, minimum=1,
                            maximum=10, evidence="assumption", source="TOC-L repeat-until-CV function; limits assumed", affects="重复进样"),
        "cv_limit": S("number", "%", "CV limit of the averaged injections", default=2.0, minimum=0.1, maximum=100.0, evidence="assumption",
                      source="TOC-L repeat-until-CV function; limits assumed", affects="判断是否追加进样"),
        "dilution_factor": S("integer", "1", "automatic dilution in the syringe", default=1, minimum=_p("toc.dilution_factor")[0],
                             maximum=_p("toc.dilution_factor")[1], evidence="spec", source=_src("toc.dilution_factor"), affects="进样中样品份额"),
        "acid_addition": S("number", "%", "NPOC: acid added to the syringe content (25 % phosphoric acid)", default=1.5, minimum=0.0,
                           maximum=20.0, step=0.1, evidence="assumption", source=f"{_TOC_SETUP} METHOD acid_volume_m3; percentage form assumed",
                           affects="加酸不足时无机碳未全部转为 CO2，NPOC 偏高"),
        "sparge_time": S("number", "min", "NPOC: sparge time of the acidified sample", default=1.5, minimum=0.0, maximum=20.0, step=0.1,
                         evidence="assumption", source=f"{_TOC_SETUP} METHOD sparging_s", affects="吹扫不足 NPOC 偏高；挥发性有机物被吹走 NPOC 偏低"),
        "catalyst": S("string", "-", "installed catalyst", default="regular", enum=["regular", "high_sensitivity"], evidence="spec",
                      source=f"{_TOC_SETUP} catalysts regular or high", affects="系统空白"),
    }


def spe_settings(ambient):
    out = _spe_settings()
    out["steps"]["default"] = _check_steps("steps", out["steps"], out["steps"]["default"])
    return out


def _spe_settings():
    return {
        "format": S("string", "-", "instrument format (deck, pipette channels)", default="96 Positions, Plate/Columns", enum=list(FORMATS),
                    evidence="spec", source=_src("spe.channels"), affects="孔位网格与通道数"),
        "extraction_media": S("string", "-", "extraction plate or column rack on the media position", default=next(iter(MEDIA)), enum=list(MEDIA),
                              evidence="assumption", source=_src("spe.media"), affects="吸附剂保留、容量、柱床体积和流速"),
        "steps": S("spe_steps", "-", "method steps in order: {operation condition|equilibrate|load|wash|dry|elute, solvent S1 to S5 (not for "
                   "load and dry), volume (µL; load: sample volume), pressure (bar), time (s), collect waste|A|B|C, repeat 1 to 10}",
                   default=[{"operation": "condition", "solvent": "S1", "volume": 500.0, "pressure": 1.0, "time": 60.0},
                            {"operation": "equilibrate", "solvent": "S2", "volume": 500.0, "pressure": 1.0, "time": 60.0},
                            {"operation": "load", "volume": 500.0, "pressure": 0.5, "time": 120.0},
                            {"operation": "wash", "solvent": "S3", "volume": 500.0, "pressure": 1.0, "time": 60.0},
                            {"operation": "dry", "pressure": 5.0, "time": 60.0},
                            {"operation": "elute", "solvent": "S1", "volume": 250.0, "pressure": 0.5, "time": 60.0, "collect": "A", "repeat": 2}],
                   evidence="spec", source=_src("spe.pressure_bar"), affects="每步体积、压力和时间决定穿透、残留与回收", max_rows=20,
                   fields={"operation": "-", "solvent": "-", "volume": "µL", "pressure": "bar", "time": "s", "collect": "-", "repeat": "1"}),
    }


SETTINGS = {"thermo_dionexintegrion": ic_settings, "agilent_1260sfc": sfc_settings, "shimadzu_icpms2030": icp_settings,
            "elementar_varioel": chns_settings, "shimadzu_tocl": toc_settings, "biotage_extrahera": spe_settings}
ALL_SETTINGS = dict(st.SETTINGS) | SETTINGS


def _object(where, value, keys, required):
    return st._object(where, value, keys, required)


def check_setting(name, spec, value, positions=()):
    kind = spec["type"]
    if kind == "ic_timetable":
        if not isinstance(value, list) or len(value) > spec["max_rows"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_rows']} rows", 'give [{"time": 10, "concentration": 40}]')
        out, last = [], 0.0
        for index, row in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, row, ("time", "concentration"), ("time", "concentration"))
            time = st._number(f"{where}.time", row["time"], 0.0, 120.0, "min")
            if index and time <= last:
                raise ValidationError(f"{where}.time", f"{where}.time must be later than the previous row", "list rows by increasing time")
            last = time
            low, high = _p("ic.eluent_mm")
            out.append({"time": time, "concentration": st._number(f"{where}.concentration", row["concentration"], low, high, "mM")})
        return out
    if kind == "component_table":
        if not isinstance(value, list) or len(value) > spec["max_rows"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_rows']} rows",
                                  'give [{"name": "chloride", "retention_time": 4.3, "window": 0.3}]')
        out = []
        for index, row in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, row, ("name", "retention_time", "window"), ("name", "retention_time", "window"))
            if not isinstance(row["name"], str) or not 1 <= len(row["name"]) <= 32 or row["name"] in [r["name"] for r in out]:
                raise ValidationError(f"{where}.name", f"{where}.name must be a new label of 1 to 32 characters", "use distinct names")
            out.append({"name": row["name"], "retention_time": st._number(f"{where}.retention_time", row["retention_time"], 0.0, 120.0, "min"),
                        "window": st._number(f"{where}.window", row["window"], 0.01, 10.0, "min")})
        return out
    if kind == "isotope_list":
        if not isinstance(value, list) or not 1 <= len(value) <= spec["max_items"] or len(set(map(str, value))) != len(value):
            raise ValidationError(name, f"{name} must list 1 to {spec['max_items']} distinct isotopes", 'give ["75As", "111Cd"]')
        for index, item in enumerate(value):
            if item not in spec["enum"]:
                raise ValidationError(f"{name}[{index}]", f"{item!r} is not an isotope of this method", st._range_fix(spec))
        return list(value)
    if kind == "is_assignment":
        if not isinstance(value, list) or len(value) > spec["max_rows"]:
            raise ValidationError(name, f"{name} must be a list of at most {spec['max_rows']} rows",
                                  'give [{"isotope": "202Hg", "internal_standard": "209Bi"}]')
        out = []
        standards = [iso for iso, (symbol, _, _) in ISOTOPES.items() if symbol in INTERNAL_STANDARDS]
        for index, row in enumerate(value):
            where = f"{name}[{index}]"
            _object(where, row, ("isotope", "internal_standard"), ("isotope", "internal_standard"))
            if row["isotope"] not in ISOTOPES or ISOTOPES[row["isotope"]][0] in INTERNAL_STANDARDS:
                raise ValidationError(f"{where}.isotope", f"{row['isotope']!r} is not an analyte isotope", "name an isotope such as 75As")
            if row["internal_standard"] not in standards:
                raise ValidationError(f"{where}.internal_standard", f"{row['internal_standard']!r} is not an internal standard isotope",
                                      f"use one of {', '.join(standards)}")
            out.append({"isotope": row["isotope"], "internal_standard": row["internal_standard"]})
        return out
    if kind == "spe_steps":
        return _check_steps(name, spec, value)
    return st.check_setting(name, spec, value, positions)


def _check_steps(name, spec, value):
    if not isinstance(value, list) or not 1 <= len(value) <= spec["max_rows"]:
        raise ValidationError(name, f"{name} must be a list of 1 to {spec['max_rows']} steps", "see the manual for the step format")
    out = []
    pressure, time, volume = _p("spe.pressure_bar"), _p("spe.pressure_time_s"), _p("spe.step_volume_ul")
    for index, step in enumerate(value):
        where = f"{name}[{index}]"
        if not isinstance(step, dict) or step.get("operation") not in OPERATIONS:
            raise ValidationError(f"{where}.operation", f"{where}.operation must be one of {', '.join(OPERATIONS)}", 'give {"operation": "load", ...}')
        operation = step["operation"]
        keys = {"operation", "pressure", "time", "collect", "repeat"} | ({"volume"} if operation != "dry" else set()) \
            | ({"solvent"} if operation not in ("load", "dry") else set())
        required = {"operation", "pressure", "time"} | ({"volume"} if operation != "dry" else set()) \
            | ({"solvent"} if operation not in ("load", "dry") else set())
        _object(where, step, tuple(sorted(keys)), tuple(sorted(required)))
        entry = {"operation": operation}
        if "solvent" in keys:
            if step["solvent"] not in [f"S{i}" for i in range(1, 6)]:
                raise ValidationError(f"{where}.solvent", f"{where}.solvent must be a bottle position S1 to S5", "use S1 to S5")
            entry["solvent"] = step["solvent"]
        if "volume" in keys:
            entry["volume"] = st._number(f"{where}.volume", step["volume"], volume[0], volume[1], "µL")
        entry["pressure"] = st._check_number(f"{where}.pressure", {"type": "number", "unit": "bar", "minimum": pressure[0],
                                                                  "maximum": pressure[1], "step": 0.1}, step["pressure"])
        entry["time"] = st._number(f"{where}.time", step["time"], time[0], time[1], "s")
        collect = step.get("collect", "waste")
        if collect not in COLLECT_TARGETS:
            raise ValidationError(f"{where}.collect", f"{where}.collect must be waste, A, B or C", "use waste or a collection position")
        entry["collect"] = collect
        repeat = step.get("repeat", 1)
        if type(repeat) is not int or not 1 <= repeat <= 10:
            raise ValidationError(f"{where}.repeat", f"{where}.repeat must be an integer from 1 to 10", "give 1")
        entry["repeat"] = repeat
        out.append(entry)
    if not any(s["operation"] == "load" for s in out):
        raise ValidationError(name, f"{name} needs a load step", "add a load step")
    return out


def public_settings(specs):
    out = st.public_settings(specs)
    for name, spec in specs.items():
        if "fields" in spec:
            out[name]["fields"] = dict(spec["fields"])
    return out


# ---------------------------------------------------------------- commands and returned fields

ROW = {"position": {"type": "string", "required": True, "description": "tray position of the sample vial"},
       "sample_name": {"type": "string", "required": False, "description": "label copied into the record"},
       "sample_type": {"type": "string", "required": False, "description": "sample (default), blank or standard"},
       "standard": {"type": "object", "required": False, "description": "standard rows: declared concentrations of the standard (see the "
                    "instrument's operation notes for the keys and units)"},
       "dilution_factor": {"type": "number", "required": False, "description": "factor applied to reported concentrations (1 to 1e6, default 1)"},
       "injections": {"type": "integer", "required": False, "minimum": 1, "maximum": 99, "description": "injections from this vial, default 1"}}
START = {
    "thermo_dionexintegrion": ("run_sequence", "inject each sequence row and record its conductivity chromatogram (Chromeleon sequence)", ROW),
    "agilent_1260sfc": ("run_sequence", "inject each sequence row and record its DAD chromatogram (OpenLab sequence)", st.LC_ROW),
    "shimadzu_icpms2030": ("run_sequence", "aspirate each sequence row and acquire replicate readings of every isotope (LabSolutions batch)", ROW),
    "elementar_varioel": ("run_sequence", "drop each capsule into the combustion tube and record the TCD signal (vario sample list)",
                          ROW | {"weight_mg": {"type": "number", "required": False, "description": "weight to use instead of the capsule's balance reading (mg)"}}),
    "shimadzu_tocl": ("run_sequence", "measure each sequence row by its analysis (TOC-L sample table)",
                      ROW | {"analysis": {"type": "string", "required": False, "description": "TC, IC, TOC or NPOC for this row (default: the method)"}}),
    "biotage_extrahera": ("run_method", "run the SPE method on the listed sample wells; each well uses the extraction well and collection "
                          "wells of the same name", {"position": {"type": "string", "required": True, "description": "sample position sample:A1 to sample:H12"},
                                                     "sample_name": {"type": "string", "required": False, "description": "label"}}),
}
ALL_START = dict(st.START) | START
STANDARD_KEYS = {"thermo_dionexintegrion": "component names of the component table, concentration in mg/L",
                 "shimadzu_icpms2030": "element symbols, concentration in µg/L", "elementar_varioel": "N, C, H and S content in % (w/w)",
                 "shimadzu_tocl": "TC, IC or NPOC, concentration in mg/L of carbon"}

SIGNAL = dict(st.SIGNAL)
CALIBRATION = {"calibration": "calibration curves after this row", "calibration[].analyte": "component, isotope, element or channel",
               "calibration[].points": "standard points", "calibration[].points[].response": "measured response",
               "calibration[].slope": "slope of response against concentration", "calibration[].intercept": "intercept (0 for fewer than three levels)",
               "calibration[].r_squared": "coefficient of determination (null for fewer than three levels)"}
COMMON = dict(st.COMMON_RECORD) | {"sample_type": "sample, blank or standard"}
PEAKS = {f"peaks[].{k}": v for k, v in st.PEAK_FIELDS.items()}
RESULT_FIELDS = {
    "thermo_dionexintegrion": COMMON | {
        "injection_volume_ul": "injected volume", "dilution_factor": "factor applied to amounts", "max_pressure_psi": "system pressure",
        "background_conductivity_us_cm": "conductivity at the run start", "signal": "conductivity chromatogram",
        **{f"signal.{k}": v for k, v in SIGNAL.items()}, "noise_us_cm": "baseline noise (SD)", "peaks": "peak table",
        "peaks[].retention_time_min": "apex time", "peaks[].area_us_min": "peak area", "peaks[].height_us_cm": "peak height",
        "peaks[].width_50_min": "width at half height", **PEAKS, "peaks[].name": "component table name or null",
        "peaks[].amount_mg_l": "amount from the calibration times the dilution factor (null if not calibrated)",
        "peaks[].quantitation": "ok, not_calibrated, above_calibration or unnamed",
        **CALIBRATION, "calibration[].points[].concentration": "declared concentration (mg/L)"},
    "agilent_1260sfc": dict(st.COMMON_RECORD) | {
        "injection_volume_ul": "injected volume", "max_pressure_bar": "highest pump pressure of the run", "bpr_pressure_bar": "back pressure setpoint",
        "signal": "DAD chromatogram", **{f"signal.{k}": v for k, v in SIGNAL.items()}, "noise_mau": "baseline noise (SD)",
        "peaks": "peak table", "peaks[].retention_time_min": "apex time", "peaks[].area_mau_s": "peak area", "peaks[].height_mau": "peak height",
        "peaks[].width_50_min": "width at half height", **PEAKS},
    "shimadzu_icpms2030": COMMON | {
        "uptake_ul": "sample volume aspirated", "dilution_factor": "factor applied to concentrations",
        "blank_subtracted": "true when a blank row of this or an earlier sequence was subtracted",
        "isotopes": "one entry per acquired isotope", "isotopes[].isotope": "mass number and element", "isotopes[].element": "element",
        "isotopes[].mass_number": "mass number", "isotopes[].role": "analyte or internal_standard",
        "isotopes[].replicates_cps": "count rate of each replicate (null where the dead-time correction fails)",
        "isotopes[].mean_cps": "mean count rate", "isotopes[].rsd_percent": "relative standard deviation of the replicates",
        "isotopes[].saturated": "true if the detector count rate was beyond its range", "isotopes[].net_cps": "mean minus the blank",
        "isotopes[].internal_standard": "internal standard isotope used", "isotopes[].ratio": "net analyte rate / internal standard rate",
        "isotopes[].internal_standard_recovery_percent": "internal standard rate relative to the last blank",
        "isotopes[].concentration_ug_l": "concentration from the calibration times the dilution factor",
        "isotopes[].quantitation": "ok, not_calibrated, above_calibration, saturated or internal_standard",
        **CALIBRATION, "calibration[].points[].concentration": "declared concentration (µg/L)"},
    "elementar_varioel": COMMON | {
        "weight_mg": "sample weight used", "mode": "operating mode", "blank_subtracted": "true when blank areas were subtracted",
        "signal": "TCD signal", **{f"signal.{k}": v for k, v in SIGNAL.items()},
        **{f"{e}_area": f"{GASES[e.upper()]} peak area (null if not determined)" for e in "nchs"},
        **{f"{e}_percent": f"{e.upper()} content (% w/w) from the calibration" for e in "nchs"},
        "quantitation": "ok, or the elements outside the calibration", **CALIBRATION, "calibration[].points[].mass_mg": "element mass of the standard (mg)"},
    "shimadzu_tocl": COMMON | {
        "analysis": "TC, IC, TOC or NPOC", "injection_volume_ul": "injection volume", "auto_dilution": "dilution in the syringe",
        "dilution_factor": "factor applied to concentrations", "channels": "one entry per measured channel",
        "channels[].channel": "TC, IC or NPOC", "channels[].areas": "NDIR peak area of every injection",
        "channels[].used": "injections averaged (1-based)", "channels[].mean_area": "mean area", "channels[].sd_area": "standard deviation",
        "channels[].cv_percent": "CV of the averaged injections", "channels[].concentration_mg_l": "carbon concentration from the calibration",
        "channels[].quantitation": "ok, not_calibrated, above_calibration or above_range",
        "tc_mg_l": "total carbon", "ic_mg_l": "inorganic carbon", "toc_mg_l": "TC minus IC", "npoc_mg_l": "non-purgeable organic carbon",
        "quantitation": "ok, or the channels with a flag", **CALIBRATION, "calibration[].points[].concentration": "declared concentration (mg/L)"},
}
SPE_JOB_FIELDS = {"job_id": "job ID", "command": "run_method", "status": "running, completed, failed or cancelled",
                  "parameters": "start-command arguments", "parameters.rows": "sample wells as given", "method": "method the job ran with",
                  "started_s": "start time", "expected_finish_s": "planned end", "finished_s": "end time", "error": "fault of a failed job",
                  "steps": "one record per method step", "steps[].step": "step number", "steps[].operation": "operation",
                  "steps[].solvent": "bottle position", "steps[].volume_ul": "volume per well and repeat", "steps[].pressure_bar": "pressure",
                  "steps[].time_s": "pressure time", "steps[].repeat": "repeats", "steps[].collect": "waste or collection position",
                  "steps[].started_s": "planned start", "steps[].expected_finish_s": "planned end", "steps[].finished_s": "end time",
                  "steps[].status": "planned, running, completed, failed, aborted or not_run",
                  "steps[].dispensed_ul": "liquid dispensed per well", "steps[].passed_ul": "mean liquid pushed through each bed",
                  "steps[].residual_ul": "largest volume left standing above a bed after the step",
                  "steps[].wells_with_residual": "wells with liquid left above the bed", "steps[].overflow_wells": "wells where liquid overflowed",
                  "collection": "collection wells after the job", "collection[].position": "collection position",
                  "collection[].vial_id": "label", "collection[].volume_ul": "liquid volume"}
STATUS_FIELDS = dict(st.STATUS_FIELDS) | {"positions.{position}": "one occupied position",
                                          "positions.{position}.weighed_mg": "capsule balance reading (mg)",
                                          "calibration": "calibration curves held by the instrument (same fields as in the records)"}
STATUS_FIELDS |= {k: v for k, v in CALIBRATION.items() if k != "calibration"}
STATUS_FIELDS |= {"calibration[].points[].concentration": "declared concentration", "calibration[].points[].mass_mg": "element mass"}

PURPOSE = {
    "thermo_dionexintegrion": (
        "Thermo Scientific Dionex Integrion HPIC in RFIC configuration: KOH eluent generator, IonPac AS18 anion-exchange column, "
        "electrolytic suppressor and conductivity detector, with an autosampler. Inorganic anions and counter-ions in aqueous samples.",
        "The eluent generator produces KOH electrolytically at the set concentration. Anions exchange with hydroxide on the column; "
        "their retention factor falls as the KOH concentration rises, steeply for multiply charged ions (log k falls with slope equal to "
        "the charge). The suppressor exchanges the eluent's potassium for hydronium so the eluent becomes water and each analyte reaches "
        "the cell as its acid; the current must supply at least the eluent's charge flow (about 2.47 mA per mM per mL/min), otherwise the "
        "background rises and the peaks shrink or turn negative. Peak area is proportional to the injected amount and the ions' molar "
        "conductivity and inversely to the flow; carbonate becomes weakly dissociated carbonic acid and gives a small peak."),
    "agilent_1260sfc": (
        "Agilent 1260 Infinity III SFC: CO2 pump with modifier channel, multisampler with four drawers, column thermostat, back pressure "
        "regulator and diode array detector. Purity and enantiomer ratio of small molecules.",
        "Supercritical or subcritical CO2 mixed with an alcohol modifier carries the sample; the back pressure regulator keeps the system "
        "pressure and so the CO2 density. Retention falls as the modifier share rises (log k against log share) and as the density rises "
        "(higher back pressure, lower temperature). On a chiral stationary phase the two enantiomers of a compound are retained differently; "
        "the selectivity grows at lower column temperature and depends on the modifier. The DAD measures UV absorbance in a 10 mm cell."),
    "shimadzu_icpms2030": (
        "Shimadzu ICPMS-2030 inductively coupled plasma mass spectrometer with a helium collision cell and an autosampler. Trace elemental "
        "impurities (for example the ICH Q3D classes) in dissolved samples.",
        "The sample is nebulized into an argon plasma that atomizes and ionizes it; the ionized share of an element falls with its "
        "ionization energy and rises with RF power. A quadrupole counts ions per mass number. Polyatomic ions from the matrix (ArCl+ at 75 "
        "and 77, ClO+ at 51 and 53, ArC+ at 52) overlap analyte masses; helium in the collision cell with kinetic energy discrimination "
        "removes them much more strongly than the analyte ions. Dissolved solids suppress the signal, light masses more; an internal "
        "standard added to every solution corrects drift and suppression best when its mass is close to the analyte. External calibration "
        "with standards and a blank converts count rates to concentrations."),
    "elementar_varioel": (
        "Elementar vario EL cube CHNS analyzer with an 80-position carousel. Carbon, hydrogen, nitrogen and sulfur content of solid "
        "samples weighed into tin capsules.",
        "A capsule drops into the combustion tube with dosed oxygen; tin flashes and the sample burns to CO2, H2O, NOx and SO2. Copper in "
        "the reduction tube converts NOx to N2. A purge-and-trap system releases N2, CO2, H2O and SO2 one after another to a thermal "
        "conductivity detector. Each peak area follows the element mass; a calibration with a standard of known composition gives the "
        "element masses and, divided by the weight, the percentages. Water and solvent in the sample count in the weight and add their "
        "own hydrogen, carbon or sulfur."),
    "shimadzu_tocl": (
        "Shimadzu TOC-L CSH total organic carbon analyzer with an autosampler. TC, IC, TOC and NPOC of water and cleaning-rinse samples.",
        "TC: the sample is injected onto a platinum catalyst at 680 °C; all carbon becomes CO2, measured by NDIR as a peak whose area "
        "follows the carbon mass. IC: the sample is injected into acid; only carbonate and CO2 are released. TOC = TC - IC. NPOC: the "
        "sample is acidified in the syringe and sparged so dissolved CO2 leaves; the rest is measured as TC. Too little acid or sparging "
        "leaves inorganic carbon (NPOC too high); purgeable organics leave with the gas (NPOC below TOC)."),
    "biotage_extrahera": (
        "Biotage Extrahera Classic automated sample preparation workstation for positive-pressure solid-phase extraction in 96-well plates "
        "or 24-column racks. Clean-up and concentration of analytes before LC.",
        "The pipette adds solvents and samples onto each sorbent bed; gas pressure pushes the liquid through, flow following pressure over "
        "viscosity. A reversed-phase sorbent retains an analyte strongly from water and weakly from organic solvent: during load and wash "
        "an analyte moves slowly and breaks through only when the volume passed exceeds its retention volume (weak retention, high organic "
        "share in the sample or wash, overloaded bed); during elution it leaves with the strong solvent. Liquid left in the bed after the "
        "wash mixes with the elution solvent unless the bed is dried with gas. Too little pressure or time leaves liquid standing on the bed. "
        "The collection wells are ordinary vials of the station and can be placed on an LC autosampler."),
}
OPERATION = {
    "thermo_dionexintegrion": ["place_vial into positions 1 to 120.", "set_parameters: flow, eluent concentration and gradient, column and "
                               "cell temperature, suppressor current, rise time, injection volume, component table.",
                               "run_sequence rows {position, sample_name, sample_type, standard, dilution_factor}; standard rows name "
                               + STANDARD_KEYS["thermo_dionexintegrion"] + " and must come before the samples they quantify.",
                               "The method must keep the pressure under max_pressure; with the eluent generator the flow is 0.1 to 3 mL/min and "
                               "the concentration at most 100 mM x 1 mL/min / flow above 1 mL/min.", "wait, then get_results."],
    "agilent_1260sfc": ["place_vial into multisampler positions D1F-A1 to D4B-F9.", "set_parameters: column, modifier, flow, modifier share and "
                        "timetable, column temperature, back pressure, wavelength.", "run_sequence; the pump pressure must stay under "
                        "max_pressure, the pump and the column limits, otherwise PressureLimit.", "wait, then get_results."],
    "shimadzu_icpms2030": ["place_vial into positions 1 to 240.", "set_parameters: plasma (RF power, carrier gas), helium cell gas, isotopes, "
                           "internal standard, dwell time, sweeps, replicates, uptake and rinse times.", "run_sequence rows with a blank row "
                           "first, then standard rows (" + STANDARD_KEYS["shimadzu_icpms2030"] + "), then samples; add the internal standard "
                           "element to every solution yourself.", "wait, then get_results."],
    "elementar_varioel": ["Weigh the sample into a tin capsule (the balance reading travels with the capsule) and place_vial the capsule into "
                          "positions 1 to 80.", "set_parameters: mode, furnace temperatures, oxygen dosing time.", "run_sequence with blank "
                          "rows (empty capsules) first, then standard rows (" + STANDARD_KEYS["elementar_varioel"] + "), then samples. "
                          "Organic samples at most 20 mg.", "wait, then get_results."],
    "shimadzu_tocl": ["place_vial into positions 1 to 68 (24 mL vials).", "set_parameters: analysis, injection volume, injections and CV rule, "
                      "dilution, acid addition and sparge time for NPOC, catalyst.", "run_sequence with standard rows ("
                      + STANDARD_KEYS["shimadzu_tocl"] + ") before the samples.", "wait, then get_results."],
    "biotage_extrahera": ["place_vial: samples into sample:A1 to sample:H12 (24-column format: A1 to D6), empty collection vials into "
                          "A:, B: or C: positions of the same well names, solvent bottles into S1 to S5.", "set_parameters: format, extraction "
                          "media and the step list.", "run_method rows {position} for the sample wells to process; each bottle needs the "
                          "method's volume plus its 4 mL dead volume.", "wait, get_results, then remove_vial the collection vials and "
                          "place them on an LC autosampler."],
}


def _setting_evidence():
    table = {}
    ambient = ad._p("lab.ambient_temperature_c")
    for device, factory in SETTINGS.items():
        for name, spec in factory(ambient).items():
            base = {"unit": spec["unit"], "evidence": spec["evidence"], "source": spec["source"], "affects": spec["affects"]}
            key = f"{device}.{name}"
            if "enum" in spec:
                table[key] = base | {"choices": tuple(spec["enum"])}
            elif "minimum" in spec:
                table[key] = base | {"range": (spec["minimum"], spec["maximum"])}
            if not isinstance(spec["default"], (list, dict)):
                table[f"{key}.default"] = base | {"value": spec["default"]}
    return table


SETTING_EVIDENCE = _setting_evidence()
