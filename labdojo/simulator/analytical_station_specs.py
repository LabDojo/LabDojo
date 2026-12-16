"""Static schemas, method settings, error tables, and manual text for analytical_station."""

from copy import deepcopy
import sys
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import device_commands as dc


_FACADE_MODULE = "labdojo.simulator.analytical_station"


def _resolve(name):
    """Read a symbol from analytical_station if monkeypatched there, else locally."""
    orig = _LOCAL_ORIGINALS[name]
    facade_value = getattr(sys.modules.get(_FACADE_MODULE), name, orig)
    return globals()[name] if facade_value is orig else facade_value


CATALOG_FILE = ROOT / "analytical_assets.toml"
with CATALOG_FILE.open("rb") as _source:
    CATALOG = tomllib.load(_source)["instruments"]  # catalogue entries in the instrument_assets.toml schema
ASSETS = ("agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity", "sciex_pa800", "agilent_gc8890b",
          "agilent_hs8697")

ERRORS = {
    "DeviceBusy": "The instrument is running a sequence. Wait for it to end or cancel it first.",
    "DeviceFaulted": "The instrument reports a fault and refuses sequences until recover is called.",
    "NoActiveJob": "The instrument has no running job.",
    "NotFaulted": "recover only clears a fault; the instrument is not faulted.",
    "VialMissing": "No vial at the named position (or the vial is not on the bench).",
    "PositionOccupied": "The tray position already holds a vial.",
    "PositionUnknown": "The instrument has no such tray position.",
    "VialOverfilled": "The vial holds more liquid than the tray's vial size allows.",
    "PressureLimit": "The method would exceed the pump, column or detector pressure limit.",
    "NotConnected": "The headspace sampler needs the GC on its transfer line.",
    "SettingRequired": "The command needs a method on a coupled instrument that has not been set.",
    "JobFailed": "The job ended with an instrument error; the job record is attached.",
    "CommandRejected": "The instrument refused the operation; the message gives the reason.",
}


class AnalyticalError(dc.DefinedExecutionError):
    """SiLA 2 DefinedExecutionError with an identifier of this station's ERRORS table."""

    __module__ = _FACADE_MODULE

    def __init__(self, error_id, message, fix=None, job=None):
        if error_id not in _resolve("ERRORS"):
            raise AssertionError(f"undeclared error id {error_id}")
        _resolve("dc").SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


# ---------------------------------------------------------------- settings (method parameters)

def S(kind, unit, description, *, default, effect="modelled", evidence, source, minimum=None, maximum=None, enum=None,
      step=None, affects="", **extra):
    spec = {"type": kind, "unit": unit, "description": description, "default": default, "effect": effect,
            "evidence": evidence, "source": source, "affects": affects or description}
    for key, value in (("minimum", minimum), ("maximum", maximum), ("enum", enum), ("step", step)):
        if value is not None:
            spec[key] = value
    return spec | extra


def _src(name):
    return _resolve("ad").PARAMETERS[name]["source"]


def _range(name):
    return _resolve("ad")._p(name)


def _p_value(name):
    return _resolve("ad")._p(name)


_CDS = "Agilent OpenLab CDS / ChemStation integration events Height Reject and Area Reject"
_RECORDED_MS = "recorded only: desolvation and source heating are not modelled (no reward check can see them yet)"
_LCHELP_STOP = "Agilent LC help: Stoptime 0.01 to 99999 min, Posttime 0.01 to 99999 min or Off"
_ORBI_INJECTION_SETUP = "Simulation maximum injection time 0.001 to 1 s; 1 ms lower bound chosen here"
_ORBI_SPRAY_SETUP = "Simulation source ranges (spray voltage -5500 to 6000 V, gases, temperatures)"
_HS_OP_SRC = "Agilent 8697 Operation manual G4511-90004, Table 11: pressure equilibration time, default 0.50 min"


def lc_settings(asset, ambient):
    """Method parameters of a gradient LC (1260 Infinity III or the Vanquish Horizon front end)."""
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    get_range = _resolve("_range")
    get_p = _resolve("_p_value")
    lchelp_stop = _resolve("_LCHELP_STOP")
    if asset == "agilent_hplc1260":
        flow, inj, pressure = get_range("hplc.flow_ml_min"), get_range("hplc.injection_volume_ul"), get_p("hplc.pressure_limit_bar")
        columns = [name for name in ad_mod.COLUMNS if name.startswith(("InfinityLab", "ZORBAX"))]
        col_lo = max(4.0, ambient - ad_mod._p("hplc.column_temperature_below_ambient_c"))
        col_hi = ad_mod._p("hplc.column_temperature_max_c")
        col_src, flow_src, inj_src, p_src = get_src("hplc.column_temperature_max_c"), get_src("hplc.flow_ml_min"), \
            get_src("hplc.injection_volume_ul"), get_src("hplc.pressure_limit_bar")
        defaults = dict(flow=1.0, injection=5.0, temperature=30.0, stoptime=10.0, pressure=600.0, inj_step=0.1)
    else:
        flow, inj, pressure = get_range("lcms.flow_ml_min"), get_range("lcms.injection_volume_ul"), get_p("lcms.pressure_limit_bar")
        columns = ["Hypersil GOLD C18, 2.1 x 100 mm, 1.9 µm"]
        col_lo, col_hi = get_range("lcms.column_temperature_c")
        col_src, flow_src, inj_src, p_src = get_src("lcms.column_temperature_c"), get_src("lcms.flow_ml_min"), \
            get_src("lcms.injection_volume_ul"), get_src("lcms.pressure_limit_bar")
        defaults = dict(flow=0.3, injection=2.0, temperature=40.0, stoptime=10.0, pressure=1000.0, inj_step=0.01)
    return {
        "column": make_s("string", "-", "installed column (catalogue name with length x inner diameter and particle size)",
                         default=columns[0], enum=columns, evidence="assumption",
                         source="column fitted on this station; dimensions from the column name", affects="死体积、柱效与柱压"),
        "flow": make_s("number", "mL/min", "pump flow", default=defaults["flow"], minimum=flow[0], maximum=flow[1], step=0.001,
                       evidence="spec", source=flow_src, affects="保留时间按 1/流速缩短，峰面积按 1/流速变小，柱压升高"),
        "solvent_b": make_s("number", "%", "initial composition: share of solvent B (acetonitrile) in solvent A (water, 0.1 % formic acid)",
                            default=5.0, minimum=0.0, maximum=100.0, step=0.1, evidence="spec", source=get_src("hplc.composition_step_percent"),
                            affects="初始强度，%B 越高保留越弱"),
        "timetable": make_s("timetable", "-", "pump timetable: rows {time (min), solvent_b (%)} with increasing times; the composition "
                            "changes linearly between rows and holds after the last row; empty means isocratic",
                            default=[], evidence="spec", source="Agilent pump timetable (time, composition); up to 50 rows here",
                            affects="梯度程序", max_rows=50, time_maximum=99999.0),
        "stoptime": make_s("number", "min", "run time of one injection (data acquisition window)", default=defaults["stoptime"],
                           minimum=0.01, maximum=99999.0, evidence="spec", source=lchelp_stop, affects="采集时长与序列总时长"),
        "posttime": make_s("number", "min", "re-equilibration time at the initial composition after each run (0 = off)",
                           default=0.0, minimum=0.0, maximum=99999.0, evidence="spec", source=lchelp_stop,
                           affects="后运行时间不足时，下一针开始时柱子仍带着上一针结束时的高 %B，早出峰的组分保留提前"),
        "max_pressure": make_s("number", "bar", "upper pressure limit; a method whose column pressure exceeds it is refused",
                               default=defaults["pressure"], minimum=0.0, maximum=pressure, evidence="spec", source=p_src,
                               affects="压力上限"),
        "injection_volume": make_s("number", "µL", "volume drawn from the vial and injected", default=defaults["injection"],
                                   minimum=inj[0], maximum=inj[1], step=defaults["inj_step"], evidence="spec", source=inj_src,
                                   affects="进样量与峰面积成正比；体积大时早出峰的峰变宽"),
        "needle_wash": make_s("boolean", "-", "wash the needle outside between injections (carry-over specification applies only with wash)",
                              default=True, enum=[False, True], evidence="spec",
                              source=get_src("hplc.carryover_fraction") if asset == "agilent_hplc1260" else get_src("lcms.carryover_fraction"),
                              affects="残留到下一针的比例"),
        "column_temperature": make_s("number", "°C", "column thermostat setpoint", default=defaults["temperature"],
                                     minimum=col_lo, maximum=col_hi, step=0.1, evidence="spec", source=col_src,
                                     affects="温度升高保留减弱（van't Hoff），粘度和柱压下降"),
    }


def hplc_settings(ambient):
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    cds = _resolve("_CDS")
    rates = [entry[0] for entry in ad_mod._p("detector.peakwidth_ladder")]
    out = _resolve("lc_settings")("agilent_hplc1260", ambient)
    out |= {
        "wavelength": make_s("number", "nm", "VWD detection wavelength", default=254.0, minimum=190.0, maximum=600.0, step=1.0,
                             evidence="spec", source=get_src("hplc.wavelength_nm"), affects="按各组分在该波长的摩尔吸光系数改变峰面积"),
        "peakwidth": make_s("number", "min", "peak width setting (> value, min); sets the response time and the data rate: "
                            + ", ".join(f">{w:g} min = {r:g} s, {hz:g} Hz" for w, r, hz in ad_mod._p("detector.peakwidth_ladder")),
                            default=0.1, enum=rates, evidence="spec", source=get_src("detector.peakwidth_ladder"),
                            affects="响应时间越长噪声越低、窄峰被压低"),
        "height_reject": make_s("number", "mAU", "integration: peaks lower than this are not reported", default=0.0, minimum=0.0,
                                maximum=1e6, evidence="spec", source=cds, affects="积分阈值"),
        "area_reject": make_s("number", "mAU*s", "integration: peaks with a smaller area are not reported", default=0.0, minimum=0.0,
                              maximum=1e9, evidence="spec", source=cds, affects="积分阈值"),
    }
    return out


def lcms_settings(ambient):
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    cds = _resolve("_CDS")
    recorded_ms = _resolve("_RECORDED_MS")
    up_it = _resolve("_ORBI_INJECTION_SETUP")
    up_spray = _resolve("_ORBI_SPRAY_SETUP")
    first, last = ad_mod._p("ms.mass_range")
    out = _resolve("lc_settings")("thermo_orbitrapexploris", ambient)
    out |= {
        "polarity": make_s("string", "-", "ion polarity of the full scan", default="positive", enum=["positive", "negative"],
                           evidence="spec", source=get_src("ms.mass_range"), affects="[M+H]+ 或 [M-H]-，负模式下多数组分响应低"),
        "scan_range_first_mz": make_s("number", "m/z", "first mass of the full scan", default=100.0, minimum=first, maximum=last,
                                      evidence="spec", source=get_src("ms.mass_range"), affects="扫描范围"),
        "scan_range_last_mz": make_s("number", "m/z", "last mass of the full scan (at most 15 x the first mass)", default=1000.0,
                                     minimum=first, maximum=last, evidence="spec", source=get_src("ms.last_to_first_mass_ratio"),
                                     affects="扫描范围"),
        "orbitrap_resolution": make_s("integer", "FWHM at m/z 200", "Orbitrap resolution setting; higher resolution means fewer scans per second",
                                      default=60000, enum=list(ad_mod._p("ms.resolutions")), evidence="spec", source=get_src("ms.resolutions"),
                                      affects="分辨率越高相近质量越能分开，每秒扫描数越少"),
        "agc_target": make_s("number", "%", "normalized AGC target (100 % = Standard)", default=100.0, minimum=1.0, maximum=1000.0,
                             evidence="assumption", source=get_src("ms.agc_charges_at_100_percent"), affects="每张谱图的离子数与统计噪声"),
        "maximum_injection_time_mode": make_s("string", "-", "Auto fits the injection time to the scan rate; Custom uses the value below",
                                              default="auto", enum=["auto", "custom"], evidence="spec",
                                              source="Orbitrap Exploris method editor: Maximum Injection Time Mode Auto or Custom",
                                              affects="离子充填时间上限"),
        "maximum_injection_time": make_s("number", "ms", "maximum ion injection time (Custom mode)", default=100.0, minimum=1.0,
                                         maximum=1000.0, evidence="assumption", source=up_it, affects="弱信号的离子数"),
        "spray_voltage_positive": make_s("number", "V", "H-ESI spray voltage in positive mode", default=3500.0, minimum=0.0,
                                         maximum=6000.0, evidence="assumption", source=up_spray, affects="低于约 2 kV 喷雾不稳，信号下降"),
        "spray_voltage_negative": make_s("number", "V", "H-ESI spray voltage in negative mode (magnitude)", default=2500.0,
                                         minimum=0.0, maximum=5500.0, evidence="assumption", source=up_spray,
                                         affects="低于约 2 kV 喷雾不稳，信号下降"),
        "sheath_gas": make_s("number", "Arb", "sheath gas", default=35.0, minimum=0.0, maximum=80.0, effect="recorded",
                             evidence="assumption", source=up_spray, affects=recorded_ms),
        "aux_gas": make_s("number", "Arb", "auxiliary gas", default=7.0, minimum=0.0, maximum=25.0, effect="recorded",
                          evidence="assumption", source=up_spray, affects=recorded_ms),
        "sweep_gas": make_s("number", "Arb", "sweep gas", default=1.0, minimum=0.0, maximum=20.0, effect="recorded",
                            evidence="assumption", source=up_spray, affects=recorded_ms),
        "ion_transfer_tube_temperature": make_s("number", "°C", "ion transfer tube temperature", default=320.0, minimum=0.0,
                                                maximum=400.0, effect="recorded", evidence="assumption", source=up_spray,
                                                affects=recorded_ms),
        "vaporizer_temperature": make_s("number", "°C", "H-ESI vaporizer temperature", default=275.0, minimum=0.0, maximum=550.0,
                                        effect="recorded", evidence="assumption", source=up_spray, affects=recorded_ms),
        "internal_calibration": make_s("string", "-", "EASY-IC internal mass calibration during acquisition", default="off",
                                       enum=["off", "easy_ic"], evidence="spec", source=get_src("ms.internal_calibration_ppm"),
                                       affects="质量轴偏差：外标定 < 3 ppm，EASY-IC < 1 ppm"),
        "xic_targets": make_s("mz_list", "m/z", "processing: m/z values to extract ion chromatograms and peak tables for", default=[],
                              evidence="spec", source="Xcalibur / FreeStyle extracted ion chromatogram with a mass tolerance in ppm",
                              affects="提取离子色谱", max_items=20),
        "mass_tolerance_ppm": make_s("number", "ppm", "processing: extraction window around each target m/z", default=5.0,
                                     minimum=0.1, maximum=100.0, evidence="spec", source="Xcalibur / FreeStyle mass tolerance in ppm",
                                     affects="提取窗口过窄会漏掉偏离的质量"),
        "height_reject": make_s("number", "counts/s", "integration: peaks lower than this are not reported", default=0.0,
                                minimum=0.0, maximum=1e15, evidence="spec", source=cds, affects="积分阈值"),
        "area_reject": make_s("number", "counts", "integration: peaks with a smaller area are not reported", default=0.0,
                              minimum=0.0, maximum=1e18, evidence="spec", source=cds, affects="积分阈值"),
    }
    return out


def sec_settings(ambient):
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    get_range = _resolve("_range")
    cds = _resolve("_CDS")
    lchelp_stop = _resolve("_LCHELP_STOP")
    rates = [entry[0] for entry in ad_mod._p("detector.peakwidth_ladder")]
    flow = get_range("sec.flow_ml_min")
    inj = get_range("sec.injection_volume_ul")
    return {
        "column": make_s("string", "-", "installed SEC column", default="AdvanceBio SEC 300 Å, 7.8 x 300 mm, 2.7 µm",
                         enum=["AdvanceBio SEC 300 Å, 7.8 x 300 mm, 2.7 µm"], evidence="assumption",
                         source="column fitted on this station; dimensions from the column name; separation range assumed",
                         affects="排阻范围与柱体积"),
        "flow": make_s("number", "mL/min", "pump flow (isocratic); the RID cell allows at most 1 mL/min", default=0.5,
                       minimum=flow[0], maximum=flow[1], step=0.001, evidence="spec", source=get_src("sec.flow_ml_min"),
                       affects="洗脱体积不变，时间按 1/流速；流速越低峰越窄（蛋白扩散慢）"),
        "stoptime": make_s("number", "min", "run time of one injection", default=25.0, minimum=0.01, maximum=99999.0,
                           evidence="spec", source=lchelp_stop, affects="采集时长"),
        "posttime": make_s("number", "min", "wait after each run (0 = off)", default=0.0, minimum=0.0, maximum=99999.0,
                           evidence="spec", source=lchelp_stop, affects="序列总时长"),
        "max_pressure": make_s("number", "bar", "upper pressure limit (pump limit 1300 bar to 2 mL/min, 800 bar at 5 mL/min)",
                               default=400.0, minimum=0.0, maximum=ad_mod._p("sec.pressure_limit_bar"), evidence="spec",
                               source=get_src("sec.pressure_limit_bar"), affects="压力上限"),
        "injection_volume": make_s("number", "µL", "volume injected", default=10.0, minimum=inj[0], maximum=inj[1], step=0.1,
                                   evidence="spec", source=get_src("sec.injection_volume_ul"), affects="峰面积与峰宽"),
        "needle_wash": make_s("boolean", "-", "external needle wash between injections", default=True, enum=[False, True],
                              evidence="spec", source=get_src("hplc.carryover_fraction"), affects="残留比例"),
        "column_temperature": make_s("number", "°C", "column thermostat setpoint (G7116B)", default=25.0,
                                     minimum=max(4.0, ambient - ad_mod._p("sec.column_temperature_below_ambient_c")),
                                     maximum=ad_mod._p("sec.column_temperature_max_c"), step=0.1, evidence="spec",
                                     source=get_src("sec.column_temperature_max_c"), affects="粘度、扩散与柱压"),
        "dad_wavelength": make_s("number", "nm", "DAD signal wavelength", default=280.0, minimum=190.0, maximum=640.0, step=1.0,
                                 evidence="spec", source=get_src("sec.dad_wavelength_nm"), affects="蛋白 280 nm 芳香吸收或 214 nm 肽键吸收"),
        "peakwidth": make_s("number", "min", "peak width setting of both detectors (> value, min); response time and data rate as on the LC",
                            default=0.1, enum=rates, evidence="spec", source=get_src("detector.peakwidth_ladder"), affects="噪声与峰高"),
        "rid_optics_temperature": make_s("number", "°C", "RID optical unit temperature", default=35.0,
                                         minimum=ambient + ad_mod._p("sec.rid_optics_above_ambient_c"), maximum=ad_mod._p("sec.rid_optics_max_c"),
                                         effect="recorded", evidence="spec", source=get_src("sec.rid_optics_max_c"),
                                         affects="recorded only: RID thermal drift is not modelled beyond the drift specification"),
        "signal": make_s("string", "-", "processing: signal used for the peak table and molar mass averages", default="dad",
                         enum=["dad", "rid"], evidence="assumption", source="data-system choice of the integrated signal",
                         affects="积分信号"),
        "calibration": make_s("calibration", "-", "processing: calibration points {elution_volume (mL), molar_mass (kDa)} from a standards run; "
                              "three or more points give a log10 M versus elution volume line and molar masses",
                              default=[], evidence="spec", source="Agilent GPC/SEC software conventional calibration (log M versus volume)",
                              affects="分子量换算", x_key="elution_volume", x_unit="mL"),
        "height_reject": make_s("number", "signal", "integration: peaks lower than this are not reported", default=0.0, minimum=0.0,
                                maximum=1e9, evidence="spec", source=cds, affects="积分阈值"),
        "area_reject": make_s("number", "signal*s", "integration: peaks with a smaller area are not reported", default=0.0,
                              minimum=0.0, maximum=1e12, evidence="spec", source=cds, affects="积分阈值"),
    }


CE_DEFAULT_PROGRAM = [
    {"type": "rinse", "pressure": 70.0, "duration": 3.0, "inlet": "BI:A1", "outlet": "BO:A1"},
    {"type": "rinse", "pressure": 70.0, "duration": 10.0, "inlet": "BI:B1", "outlet": "BO:B1"},
    {"type": "inject", "mode": "voltage", "voltage": 5.0, "duration": 20.0, "polarity": "reverse", "outlet": "BO:C1"},
    {"type": "separate", "voltage": 15.0, "duration": 30.0, "ramp": 0.17, "polarity": "reverse", "inlet": "BI:C1", "outlet": "BO:C1"},
]


def ce_settings(ambient):
    make_s = _resolve("S")
    get_src = _resolve("_src")
    get_range = _resolve("_range")
    voltage, current, pressure = get_range("ce.voltage_kv"), get_range("ce.current_ua"), get_range("ce.pressure_psi")
    return {
        "capillary_id": make_s("number", "µm", "inner diameter of the installed bare fused-silica capillary", default=50.0,
                               enum=[20.0, 50.0, 75.0, 100.0], evidence="spec", source=get_src("ce.length_offset_cm"),
                               affects="光程、进样量、电流和冲洗流量"),
        "capillary_length_to_detector": make_s("number", "cm", "effective length (inlet to detection window); total length is 10.2 cm longer",
                                               default=20.0, minimum=20.0, maximum=100.0, evidence="spec",
                                               source=get_src("ce.length_offset_cm"), affects="迁移时间与分辨率"),
        "capillary_temperature": make_s("number", "°C", "capillary coolant temperature", default=25.0, minimum=15.0, maximum=60.0,
                                        step=0.1, evidence="spec", source=get_src("ce.capillary_temperature_c"),
                                        affects="温度升高粘度下降，迁移更快，电流升高"),
        "sample_storage_temperature": make_s("number", "°C", "sample tray temperature", default=25.0, minimum=4.0, maximum=60.0,
                                             effect="recorded", evidence="spec", source=get_src("ce.sample_storage_c"),
                                             affects="recorded only: sample stability in the tray is not modelled"),
        "detector_wavelength": make_s("number", "nm", "PDA detection wavelength", default=220.0, minimum=190.0, maximum=600.0,
                                      evidence="spec", source=get_src("ce.pda_wavelength_nm"), affects="蛋白在 220 nm 附近肽键吸收强"),
        "data_rate": make_s("number", "Hz", "PDA data rate", default=4.0, minimum=0.5, maximum=32.0, evidence="spec",
                            source=get_src("ce.data_rate_hz"), affects="采样点数"),
        "current_limit": make_s("number", "µA", "separation current limit; a step that would exceed it is aborted", default=300.0,
                                minimum=current[0], maximum=current[1], evidence="spec", source=get_src("ce.current_ua"),
                                affects="电流超限时该针中止"),
        "time_program": make_s("time_program", "-", "32 Karat time program: up to 20 steps of rinse {pressure psi, duration min, inlet, outlet}, "
                               "inject {mode voltage|pressure, voltage kV or pressure psi, duration s, polarity, outlet; the inlet is the "
                               "sequence row's sample position}, separate {voltage kV, duration min, ramp min, polarity normal|reverse, "
                               "inlet, outlet} and wait {duration min, inlet, outlet}",
                               default=_resolve("deepcopy")(_resolve("CE_DEFAULT_PROGRAM")),
                               evidence="spec", source=get_src("ce.voltage_kv"),
                               affects="冲洗决定毛细管内填充物；反向极性下 SDS 蛋白向检测器迁移", voltage=voltage, pressure=pressure,
                               max_rows=20),
        "calibration": make_s("calibration", "-", "processing: size ladder points {migration_time (min), molar_mass (kDa)}; three or more "
                              "points give log10 M versus 1/migration time and apparent molar masses", default=[], evidence="spec",
                              source="32 Karat CE-SDS molecular weight calibration (log MW versus 1/migration time)",
                              affects="表观分子量", x_key="migration_time", x_unit="min"),
        "height_reject": make_s("number", "AU", "integration: peaks lower than this are not reported", default=0.0, minimum=0.0,
                                maximum=10.0, evidence="spec", source="32 Karat integration events", affects="积分阈值"),
        "area_reject": make_s("number", "AU*s", "integration: peaks with a smaller area are not reported", default=0.0, minimum=0.0,
                              maximum=1e6, evidence="spec", source="32 Karat integration events", affects="积分阈值"),
    }


def gc_settings(ambient):
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    get_range = _resolve("_range")
    cds = _resolve("_CDS")
    oven_lo = ambient + ad_mod._p("gc.oven_above_ambient_c")
    rates = [rate for rate, _ in ad_mod._p("gc.data_rates")]
    ramp_lo, ramp_hi = get_range("gc.ramp_rate_setpoint_c_min")
    return {
        "column": make_s("string", "-", "installed column", default="DB-624, 30 m x 0.32 mm, 1.8 µm", enum=["DB-624, 30 m x 0.32 mm, 1.8 µm"],
                         evidence="spec", source=get_src("gc.column"), affects="相比和柱长"),
        "oven_initial_temperature": make_s("number", "°C", "oven initial temperature", default=40.0, minimum=oven_lo,
                                           maximum=ad_mod._p("gc.oven_max_c"), step=0.1, evidence="spec", source=get_src("gc.oven_max_c"),
                                           affects="初温越低保留越强、谱带越集中"),
        "oven_initial_hold": make_s("number", "min", "hold at the initial temperature", default=5.0, minimum=0.0, maximum=999.99,
                                    evidence="spec", source=get_src("gc.max_run_time_min"), affects="初温保持"),
        "oven_ramps": make_s("oven_ramps", "-", "oven ramps: rows {rate (°C/min), value (°C), hold (min)}; up to 32 ramps; rates above "
                             "what the oven can heat at that temperature are followed at the achievable rate",
                             default=[{"rate": 10.0, "value": 240.0, "hold": 5.0}], evidence="spec", source=get_src("gc.oven_ramps"),
                             affects="升温越快出峰越早、峰越窄", rate=[ramp_lo, ramp_hi], value=[oven_lo, ad_mod._p("gc.oven_max_c")],
                             hold=[0.0, 999.99], max_rows=int(ad_mod._p("gc.oven_ramps"))),
        "inlet_temperature": make_s("number", "°C", "split/splitless inlet temperature", default=200.0, minimum=ambient,
                                    maximum=ad_mod._p("gc.inlet_max_c"), effect="recorded", evidence="spec", source=get_src("gc.inlet_max_c"),
                                    affects="recorded only: headspace samples arrive as gas, vaporization is not modelled"),
        "inlet_mode": make_s("string", "-", "inlet mode", default="split", enum=["split", "splitless"], evidence="spec",
                             source=get_src("gc.split_ratio_max"), affects="进入色谱柱的份额"),
        "split_ratio": make_s("number", "1", "split ratio (split vent flow : column flow) in split mode", default=10.0,
                              minimum=ad_mod._p("gc.split_ratio_min"), maximum=ad_mod._p("gc.split_ratio_max"), evidence="spec",
                              source=get_src("gc.split_ratio_max"), affects="进柱份额 1/(1+分流比)，峰面积随之下降"),
        "purge_time": make_s("number", "min", "splitless mode: purge flow to split vent at this time", default=0.75, minimum=0.0,
                             maximum=999.99, evidence="assumption", source="Agilent splitless purge time (0.75 min is the usual default)",
                             affects="不分流时的转移比例"),
        "column_flow": make_s("number", "mL/min", "helium column flow, constant flow mode; the head pressure must stay within 100 psig",
                              default=1.5, minimum=0.1, maximum=20.0, evidence="assumption",
                              source=f"{get_src('gc.inlet_pressure_max_psi')}; flow range chosen here and bounded by the pressure check",
                              affects="死时间与柱效"),
        "fid_temperature": make_s("number", "°C", "FID temperature", default=250.0, minimum=ambient, maximum=ad_mod._p("gc.fid_max_c"),
                                  effect="recorded", evidence="spec", source=get_src("gc.fid_max_c"),
                                  affects="recorded only: condensation in a cold detector is not modelled"),
        "data_rate": make_s("number", "Hz", "FID data rate; faster rates allow narrower peaks with more relative noise",
                            default=20, enum=rates, evidence="spec", source=get_src("gc.data_rates"), affects="噪声与采样点"),
        "height_reject": make_s("number", "pA", "integration: peaks lower than this are not reported", default=0.0, minimum=0.0,
                                maximum=1e6, evidence="spec", source=cds, affects="积分阈值"),
        "area_reject": make_s("number", "pA*s", "integration: peaks with a smaller area are not reported", default=0.0, minimum=0.0,
                              maximum=1e9, evidence="spec", source=cds, affects="积分阈值"),
    }


def hs_settings(ambient):
    ad_mod = _resolve("ad")
    make_s = _resolve("S")
    get_src = _resolve("_src")
    get_range = _resolve("_range")
    hs_op_src = _resolve("_HS_OP_SRC")
    low = ambient + ad_mod._p("hs.temperature_c")[0]
    high = ad_mod._p("hs.temperature_c")[1]
    t_lo, t_hi = get_range("hs.time_min")
    p_lo, p_hi = get_range("hs.pressure_psi")
    temp_src, time_src, p_src = get_src("hs.temperature_c"), get_src("hs.time_min"), get_src("hs.pressure_psi")
    return {
        "oven_temperature": make_s("number", "°C", "headspace oven temperature for vial equilibration", default=80.0, minimum=low,
                                   maximum=high, step=1.0, evidence="spec", source=temp_src,
                                   affects="温度升高分配系数 K 下降，顶空浓度和峰面积上升"),
        "loop_temperature": make_s("number", "°C", "sample loop and valve temperature (keep it at or above the oven)", default=85.0,
                                   minimum=low, maximum=high, step=1.0, evidence="spec", source=temp_src,
                                   affects="低于炉温时部分组分冷凝：信号下降并残留到下一针"),
        "transfer_line_temperature": make_s("number", "°C", "transfer line temperature (keep it at or above the loop)", default=100.0,
                                            minimum=low, maximum=high, step=1.0, evidence="spec", source=temp_src,
                                            affects="低于定量环温度时冷凝"),
        "vial_equilibration_time": make_s("number", "min", "time each vial equilibrates in the oven before sampling", default=20.0,
                                          minimum=t_lo, maximum=t_hi, step=0.01, evidence="spec", source=time_src,
                                          affects="平衡时间不足时顶空浓度未达平衡，峰面积偏低"),
        "injection_duration": make_s("number", "min", "time to sweep the loop into the GC inlet", default=0.5, minimum=t_lo,
                                     maximum=t_hi, step=0.01, evidence="spec", source=time_src, affects="进样窗口"),
        "gc_cycle_time": make_s("number", "min", "time the GC needs per run including cool-down; sets the injection spacing",
                                default=30.0, minimum=t_lo, maximum=t_hi, step=0.01, evidence="spec", source=time_src,
                                affects="过短时样品在炉内等待 GC 就绪（实际平衡时间变长）"),
        "vial_size": make_s("number", "mL", "headspace vial size", default=20.0, enum=[float(v) for v in ad_mod._p("hs.vial_sizes_ml")],
                            evidence="spec", source=get_src("hs.vial_sizes_ml"), affects="相比 β = 气相体积/液相体积"),
        "shake_value": make_s("integer", "level", "vial shaking during equilibration (0 off, 1 to 9)", default=2, minimum=0, maximum=9,
                              evidence="spec", source=get_src("hs.shake_levels"), affects="振荡越强越快达到平衡"),
        "vial_fill_mode": make_s("string", "-", "vial pressurization mode", default="flow_to_pressure",
                                 enum=["flow_to_pressure", "pressure"], effect="recorded", evidence="spec", source=get_src("hs.flow_ml_min"),
                                 affects="recorded only: both modes end at the fill pressure and the fill path is not modelled "
                                         "(Constant Volume mode is not offered)"),
        "vial_fill_pressure": make_s("number", "psi", "target vial pressure before sampling", default=15.0, minimum=p_lo,
                                     maximum=p_hi, evidence="spec", source=p_src, affects="加压越高定量环里的样品越稀"),
        "vial_fill_flow": make_s("number", "mL/min", "pressurization flow (Flow to Pressure mode)", default=50.0, minimum=0.0,
                                 maximum=200.0, effect="recorded", evidence="spec", source=get_src("hs.flow_ml_min"),
                                 affects="recorded only: pressurization time is folded into the pressure equilibration time"),
        "pressure_equilibration_time": make_s("number", "min", "time for the vial pressure to settle after pressurization",
                                              default=0.5, minimum=t_lo, maximum=t_hi, step=0.01, evidence="spec", source=hs_op_src,
                                              affects="每针占用时间"),
        "loop_fill_mode": make_s("string", "-", "loop fill: Default lets the sampler choose; Custom uses the three values below",
                                 default="default", enum=["default", "custom"], evidence="spec", source=get_src("hs.loop_ramp_psi_min"),
                                 affects="定量环充填"),
        "loop_ramp_rate": make_s("number", "psi/min", "Custom loop fill rate", default=20.0, minimum=get_range("hs.loop_ramp_psi_min")[0],
                                 maximum=get_range("hs.loop_ramp_psi_min")[1], effect="recorded", evidence="spec",
                                 source=get_src("hs.loop_ramp_psi_min"), affects="recorded only: the loop fill time is not modelled"),
        "final_loop_pressure": make_s("number", "psi", "Custom final loop pressure (Default mode samples to 0 psi)", default=0.0,
                                      minimum=p_lo, maximum=p_hi, evidence="spec", source=p_src,
                                      affects="终压越高定量环内样品越多、瓶内剩余越多"),
        "loop_equilibration_time": make_s("number", "min", "time for the loop to settle after filling", default=0.05, minimum=t_lo,
                                          maximum=t_hi, step=0.01, evidence="spec", source=get_src("hs.loop_ramp_psi_min"),
                                          affects="每针占用时间"),
        "loop_volume": make_s("number", "mL", "installed sample loop volume", default=1.0, enum=list(ad_mod._p("hs.loop_volumes_ml")),
                              evidence="spec", source=get_src("hs.loop_volumes_ml"), affects="进入 GC 的样品量与之成正比"),
    }


SETTINGS = {"agilent_hplc1260": hplc_settings, "thermo_orbitrapexploris": lcms_settings, "agilent_1290infinity": sec_settings,
            "sciex_pa800": ce_settings, "agilent_gc8890b": gc_settings, "agilent_hs8697": hs_settings}


# ---------------------------------------------------------------- commands

GENERIC = {
    "set_parameters": "change method parameters of this instrument (see settings); applies to the next sequence",
    "get_status": "instrument state, current method, tray contents (labels and liquid levels) and the running job",
    "get_results": "record of a finished job (argument job_id), with one record per sequence row",
    "wait": "let simulated time pass: until this instrument's job ends, or for duration_s",
    "cancel": "abort the running sequence; acquired rows are kept, the row being separated is lost, later rows do not run",
    "recover": "clear a fault after a failed job so the instrument accepts sequences again",
}
ROW = {"position": {"type": "string", "required": True, "description": "tray position of the sample vial"},
       "sample_name": {"type": "string", "required": False, "description": "label copied into the record"},
       "injections": {"type": "integer", "required": False, "minimum": 1, "maximum": 99,
                      "description": "injections from this vial (Inj/Vial), default 1"}}
LC_ROW = ROW | {"injection_volume": {"type": "number", "unit": "µL", "required": False,
                                     "description": "row override of the method injection volume"}}
START = {
    "agilent_hplc1260": ("run_sequence", "inject each sequence row and acquire its chromatogram (OpenLab/ChemStation sequence run)", LC_ROW),
    "thermo_orbitrapexploris": ("run_sequence", "inject each row and acquire LC-MS full scans (Xcalibur sequence)", LC_ROW),
    "agilent_1290infinity": ("run_sequence", "inject each row and acquire DAD and RID signals (OpenLab sequence)", LC_ROW),
    "sciex_pa800": ("run_sequence", "run the time program for each row with the row's sample vial (32 Karat sequence)", ROW),
    "agilent_hs8697": ("run_sequence", "equilibrate, sample and inject each vial into the GC, which runs its method", ROW),
    "agilent_gc8890b": ("run_blank", "one GC run without injection (baseline and bleed check)", None),
}
MAX_ROWS = 96

PROTOCOL_ACTIONS = {
    "place_vial": {"description": "move a vial from the bench into a tray position of an instrument",
                   "arguments": {"vial_id": {"type": "string", "required": True, "description": "bench vial label"},
                                 "device": {"type": "string", "required": True, "description": "instrument"},
                                 "position": {"type": "string", "required": True, "description": "tray position"}}},
    "remove_vial": {"description": "move a vial from a tray position back to the bench",
                    "arguments": {"device": {"type": "string", "required": True, "description": "instrument"},
                                  "position": {"type": "string", "required": True, "description": "tray position"}}},
    "run_sequence": {"description": "set the method (optional settings), run the sequence to its end and return the job record",
                     "arguments": {"device": {"type": "string", "required": True, "description": "instrument"},
                                   "settings": {"type": "object", "required": False, "description": "set_parameters arguments"},
                                   "rows": {"type": "array", "required": False, "description": "sequence rows (not for the GC blank run)"}}},
    "wait": {"description": "let simulated time pass", "arguments": {"duration_s": {"type": "number", "required": True,
                                                                                   "description": "seconds"}}},
}
PROTOCOL_RESULT_FIELDS = {"action": "protocol action", "time_s": "station clock", "vial_id": "vial label", "device": "instrument",
                          "position": "tray position", "job_id": "job ID", "status": "job status", "job": "job record (as get_results)"}


# ---------------------------------------------------------------- returned fields (manual and visibility)

COMMON_RECORD = {
    "row": "sequence row number (1-based, after expanding injections)",
    "position": "tray position of the vial",
    "vial_id": "label of the vial",
    "sample_name": "label from the sequence row",
    "status": "completed, failed, aborted, not_run or vial_not_found",
    "injected_s": "station time of the injection",
    "error": "fault name of a failed row",
    "message": "why a row was skipped",
}
PEAK_FIELDS = {
    "area_percent": "area as a share of all reported peaks (%)",
    "plates": "plate number N = 5.54 (t / w50)^2",
    "resolution": "resolution to the previous peak, 1.18 (t2 - t1) / (w50,1 + w50,2)",
    "tailing_factor": "USP tailing at 5 % height (W0.05 / 2f)",
    "signal_to_noise": "2H / h with h the peak-to-peak noise in the noise window (peaks below 3 are not reported)",
}
SIGNAL = {"label": "signal name", "x_unit": "axis unit", "y_unit": "signal unit", "data_rate_hz": "data rate",
          "x": "axis values", "y": "signal values (raw, with baseline, drift and noise)"}
RESULT_FIELDS = {
    "agilent_hplc1260": COMMON_RECORD | {
        "injection_volume_ul": "injected volume", "max_pressure_bar": "highest column pressure of the run",
        "signal": "VWD chromatogram", **{f"signal.{k}": v for k, v in SIGNAL.items()},
        "noise_mau": "baseline noise (SD) in the noise window, first 0.5 min or first tenth of the run",
        "peaks": "peak table", "peaks[].retention_time_min": "apex time", "peaks[].area_mau_s": "peak area",
        "peaks[].height_mau": "peak height", "peaks[].width_50_min": "width at half height",
        **{f"peaks[].{k}": v for k, v in PEAK_FIELDS.items()}},
    "thermo_orbitrapexploris": COMMON_RECORD | {
        "injection_volume_ul": "injected volume", "max_pressure_bar": "highest column pressure of the run",
        "scan_rate_hz": "full scans per second at the resolution setting", "polarity": "ion polarity",
        "tic": "total ion chromatogram", "tic.x_unit": "axis unit", "tic.y_unit": "signal unit", "tic.x": "scan times",
        "tic.y": "summed ion intensity per scan",
        "xic": "extracted ion chromatograms, one per target", "xic[].target_mz": "target m/z",
        "xic[].tolerance_ppm": "extraction window", "xic[].y": "intensity within the window per scan (same times as tic.x)",
        "peaks": "XIC peak table", "peaks[].target_mz": "target of the XIC", "peaks[].retention_time_min": "apex time",
        "peaks[].area_counts_s": "XIC peak area", "peaks[].height_counts": "XIC peak height",
        "peaks[].width_50_min": "width at half height", "peaks[].measured_mz": "centroid m/z at the apex scan",
        "peaks[].mass_error_ppm": "(measured - target) / target x 1e6",
        "peaks[].neutral_mass_da": "measured m/z minus (positive) or plus (negative) one proton",
        **{f"peaks[].{k}": v for k, v in PEAK_FIELDS.items() if k not in ("area_percent", "tailing_factor")},
        "spectra": "centroided full-scan spectra at the TIC peak apexes", "spectra[].retention_time_min": "scan time",
        "spectra[].centroids": "centroid list", "spectra[].centroids[].mz": "centroid m/z",
        "spectra[].centroids[].intensity": "intensity (counts/s)", "spectra[].centroids[].resolution": "m / FWHM of the profile peak"},
    "agilent_1290infinity": COMMON_RECORD | {
        "injection_volume_ul": "injected volume", "max_pressure_bar": "column pressure",
        "signals": "DAD and RID traces against elution volume", **{f"signals[].{k}": v for k, v in SIGNAL.items()},
        "integrated_signal": "signal used for the peak table", "noise": "baseline noise (SD) of that signal",
        "rid_saturated": "true if the RID left its +-600 µRIU measurement range",
        "peaks": "peak table", "peaks[].elution_volume_ml": "apex elution volume", "peaks[].retention_time_min": "apex time",
        "peaks[].area": "area (mAU*s or nRIU*s)", "peaks[].height": "height", "peaks[].width_50_ml": "width at half height (mL)",
        **{f"peaks[].{k}": v for k, v in PEAK_FIELDS.items()},
        "peaks[].size_class": "HMW (before the main peak), monomer (largest peak) or LMW (after it)",
        "peaks[].molar_mass_kda": "molar mass from the calibration line (null outside its range)",
        "summary": "size-class shares", "summary.hmw_percent": "HMW area %", "summary.monomer_percent": "monomer area %",
        "summary.lmw_percent": "LMW area %",
        "calibration_fit": "calibration line", "calibration_fit.intercept_log10_kda": "intercept of log10 M",
        "calibration_fit.slope_per_ml": "slope of log10 M per mL", "calibration_fit.r_squared": "coefficient of determination",
        "calibration_fit.valid_range_ml": "elution volumes covered by the standards",
        "molar_mass_averages": "slice-method averages over the integrated region", "molar_mass_averages.mn_kda": "number average",
        "molar_mass_averages.mw_kda": "weight average", "molar_mass_averages.dispersity": "Mw / Mn",
        "molar_mass_averages.quality": "estimated_relative, outside_calibration or no_signal"},
    "sciex_pa800": COMMON_RECORD | {
        "steps": "time-program steps as executed", "steps[].type": "rinse, inject or separate",
        "steps[].status": "completed, vial_missing or current_limit_exceeded", "steps[].volume_ul": "rinse volume pushed",
        "steps[].capillary_volumes": "rinse volume in capillary volumes", "steps[].pushed_ul": "capillary content pushed out",
        "steps[].inlet": "inlet position", "steps[].outlet": "outlet position", "steps[].mode": "injection mode",
        "steps[].polarity": "polarity", "steps[].volume_nl": "pressure-injected volume", "steps[].current_ua": "separation current",
        "steps[].note": "remark on the step",
        "separation_current_ua": "separation current", "capillary_filled_with": "what the capillary holds after the rinses",
        "signal": "electropherogram", **{f"signal.{k}": v for k, v in SIGNAL.items()},
        "noise_au": "baseline noise (SD)", "peaks": "peak table", "peaks[].migration_time_min": "apex migration time",
        "peaks[].area_au_s": "peak area", "peaks[].height_au": "peak height", "peaks[].width_50_min": "width at half height",
        "peaks[].corrected_area": "time-corrected area = area / migration time",
        "peaks[].corrected_area_percent": "corrected area as a share of all peaks (%)",
        "peaks[].molar_mass_kda": "apparent molar mass from the ladder calibration",
        **{f"peaks[].{k}": v for k, v in PEAK_FIELDS.items() if k not in ("area_percent", "tailing_factor")},
        "calibration_fit": "ladder fit", "calibration_fit.intercept_log10_kda": "intercept",
        "calibration_fit.slope_min": "slope of log10 M per 1/min", "calibration_fit.r_squared": "coefficient of determination"},
}
GC_RECORD = COMMON_RECORD | {
    "signal": "FID chromatogram", **{f"signal.{k}": v for k, v in SIGNAL.items()},
    "inlet_pressure_psi": "head pressure at the initial oven temperature", "noise_pa": "baseline noise (SD)",
    "peaks": "peak table", "peaks[].retention_time_min": "apex time", "peaks[].area_pa_s": "peak area",
    "peaks[].height_pa": "peak height", "peaks[].width_50_min": "width at half height",
    **{f"peaks[].{k}": v for k, v in PEAK_FIELDS.items()}}
RESULT_FIELDS["agilent_gc8890b"] = GC_RECORD
RESULT_FIELDS["agilent_hs8697"] = GC_RECORD | {"gc_device": "GC that ran the injection",
                                               "vial_equilibration_min": "time the vial spent equilibrating"}
JOB_FIELDS = {"job_id": "job ID", "command": "start command", "status": "running, completed, failed or cancelled",
              "parameters": "start-command arguments", "parameters.rows": "sequence rows as given",
              "method": "method parameters the job ran with (every setting)", "started_s": "start time",
              "expected_finish_s": "planned end", "finished_s": "end time", "error": "fault of a failed job",
              "injections": "one record per expanded sequence row"}
STATUS_FIELDS = {"device": "device ID", "command": "command name", "asset": "asset type", "time_s": "station clock",
                 "state": "idle, running or faulted", "settings": "settings set on this instrument",
                 "method": "current method (defaults plus settings)",
                 "positions": "occupied tray positions: vial label and liquid volume (µL)",
                 "positions.{position}.vial_id": "vial label", "positions.{position}.volume_ul": "liquid volume",
                 "capillary_filled_with": "PA 800 Plus: capillary content (empty, rinse solution, SDS gel buffer)",
                 "active_job": "running job or null", "active_job.job_id": "job ID",
                 "active_job.started_s": "start", "active_job.expected_finish_s": "planned end", "jobs": "job IDs started"}

PURPOSE = {
    "agilent_hplc1260": (
        "Agilent 1260 Infinity III LC with quaternary pump, Vialsampler (132 x 2 mL vials), Multicolumn Thermostat and "
        "variable wavelength detector. Purity and assay of small-molecule samples by reversed-phase separation.",
        "The pump delivers solvent A and B at the set flow and composition; the timetable forms a gradient that reaches the "
        "column after the system delay volume. Each analyte partitions between the eluent and the C18 phase: its retention "
        "factor falls as %B rises and as the column gets warmer, so it elutes at a time set by the flow, the gradient and the "
        "temperature. The detector measures absorbance (Beer-Lambert) in a 10 mm flow cell at one wavelength; the peak area "
        "is proportional to the injected amount and to its absorptivity at that wavelength and inversely proportional to the flow."),
    "thermo_orbitrapexploris": (
        "Thermo Scientific Orbitrap Exploris 120 high-resolution mass spectrometer with a Vanquish Horizon UHPLC front end "
        "(binary pump, split sampler with four 54-vial racks). Identity and accurate mass of small molecules and their impurities.",
        "The LC separates the sample as on any gradient system. Heated electrospray ionizes the eluting analytes as [M+H]+ or "
        "[M-H]-; the ion signal follows the analyte concentration and flattens at high concentration. The Orbitrap measures m/z "
        "with a resolving power that falls with m/z (R = R200 sqrt(200/m)); two ions closer than about one peak width merge "
        "into one centroid. Automatic gain control fills a fixed number of charges per scan, so weak ions are counted with more "
        "relative noise. Mass accuracy is within a few ppm with external calibration and within 1 ppm with EASY-IC."),
    "agilent_1290infinity": (
        "Agilent 1290 Infinity II GPC/SEC system with diode array and refractive index detection. Size variants (HMW, "
        "monomer, LMW) and molar mass of protein standards.",
        "Size-exclusion separates by hydrodynamic size: large species are excluded from the pores and elute first, small ones "
        "permeate and elute later, so the elution volume depends on molar mass and not on the flow. A calibration with standards "
        "of known molar mass (log M against elution volume) converts elution volumes into molar masses. The DAD measures UV "
        "absorbance, the RID the refractive index difference (proportional to mass concentration, +-600 µRIU range)."),
    "sciex_pa800": (
        "SCIEX PA 800 Plus capillary electrophoresis system, sample trays 2 x 48 and buffer trays 2 x 36 vials. CE-SDS purity "
        "and apparent molar mass of protein samples.",
        "The capillary is rinsed and filled with an SDS sieving gel by pressure. SDS-coated proteins carry a uniform negative "
        "charge, so with reverse polarity they migrate towards the detector and the gel sorts them by size: larger proteins "
        "migrate more slowly. Electrokinetic injection loads each species in proportion to its mobility. Migration time follows "
        "effective length / (mobility x field); warmer capillaries give faster migration and more current. The corrected area "
        "(area / migration time) compensates for slower zones passing the detector longer."),
    "agilent_gc8890b": (
        "Agilent 8890B GC with one split/splitless inlet, a DB-624 capillary column and a flame ionization detector. Volatile "
        "impurities and residual-solvent style analyses, fed by the 8697 headspace sampler.",
        "Carrier gas at constant flow sweeps the injected vapour through the column; each analyte's retention factor falls "
        "exponentially as the oven heats, so the temperature program sets the retention times. The split ratio sends only "
        "1 / (1 + split ratio) of the sample onto the column. The FID response is proportional to the carbon mass reaching the "
        "flame; column bleed raises the baseline at high oven temperature."),
    "agilent_hs8697": (
        "Agilent 8697 headspace sampler with a 48-vial tray and a 12-vial oven, connected to the 8890B GC through a heated "
        "transfer line. Volatile analytes in liquid samples.",
        "A sealed vial is heated and shaken until the analyte distributes between liquid and gas: the gas concentration is "
        "C0 / (K + beta), with K the partition coefficient (lower at higher temperature) and beta the gas-to-liquid volume "
        "ratio. The vial is pressurized, vented through the sample loop, and the loop content is swept into the GC inlet. Short "
        "equilibration leaves the headspace below equilibrium; a loop or line colder than the oven condenses part of the sample "
        "and releases it into the next injection."),
}
OPERATION = {
    "agilent_hplc1260": ["place_vial puts sample vials into positions 1 to 132.", "set_parameters sets the method (column, "
                         "flow, gradient, temperature, injection volume, wavelength, peak width).", "run_sequence with rows "
                         "{position, sample_name, injections, injection_volume}; the method must keep the column pressure under "
                         "max_pressure, the pump limit and the column limit, otherwise PressureLimit.", "wait, then get_results."],
    "thermo_orbitrapexploris": ["place_vial into rack positions R:A1 to Y:F9 (racks R, G, B, Y; rows A to F; columns 1 to 9).",
                                "set_parameters for the LC method and the MS method (polarity, scan range with last mass at "
                                "most 15 x first mass, resolution, AGC target, injection time, spray voltage) and the XIC targets.",
                                "run_sequence, wait, get_results."],
    "agilent_1290infinity": ["place_vial into multisampler positions D1F-A1 to D1B-F9.", "set_parameters (flow at most 1 mL/min "
                             "with the RID in the flow path, temperature, wavelength, calibration points).", "run a standards "
                             "sequence first to read elution volumes for the calibration, then the samples."],
    "sciex_pa800": ["place_vial: reagents (rinse solution, SDS gel buffer) in buffer inlet positions BI:A1 to BI:F6 with empty or "
                    "waste vials in BO; samples in SI:A1 to SI:F8.", "set_parameters: capillary, temperature, wavelength, current "
                    "limit and the time program. The inject step uses the sequence row's sample position as its inlet.",
                    "run_sequence; each row runs the whole time program. A capillary not rinsed with at least one capillary "
                    "volume of gel buffer separates nothing by size."],
    "agilent_gc8890b": ["set_parameters for the oven program, inlet mode and split ratio, column flow (head pressure at most 100 "
                        "psig) and data rate.", "Sample runs start from the headspace sampler; run_blank runs the method without "
                        "injection."],
    "agilent_hs8697": ["place_vial into tray positions 1 to 48 (sealed vials of the selected vial size).", "The GC method must "
                       "be set first; the GC is busy while the headspace sequence runs.", "set_parameters (temperatures, "
                       "equilibration time, shaking, pressures, loop, GC cycle time), run_sequence, wait, get_results."],
}

_LOCAL_ORIGINALS = {
    "ad": ad,
    "dc": dc,
    "deepcopy": deepcopy,
    "ERRORS": ERRORS,
    "S": S,
    "_src": _src,
    "_range": _range,
    "_p_value": _p_value,
    "_CDS": _CDS,
    "_RECORDED_MS": _RECORDED_MS,
    "_LCHELP_STOP": _LCHELP_STOP,
    "_ORBI_INJECTION_SETUP": _ORBI_INJECTION_SETUP,
    "_ORBI_SPRAY_SETUP": _ORBI_SPRAY_SETUP,
    "_HS_OP_SRC": _HS_OP_SRC,
    "CE_DEFAULT_PROGRAM": CE_DEFAULT_PROGRAM,
    "lc_settings": lc_settings,
}
