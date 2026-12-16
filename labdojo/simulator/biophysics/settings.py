"""Batch 3 biophysics method settings, validation, error types, and command schemas."""

from copy import deepcopy
import json
from math import isfinite

from labdojo.simulator import device_commands as dc
from labdojo.simulator.biophysics.constants import (
    _BIACORE_DS, _BIACORE_IH, _BIACORE_SH, _DLS_SS, _DLS_UG, _DSC_BR, _DSC_NW, _ITC_BR, _ITC_G, _ITC_T, _UNCLE_AN,
    _UNCLE_BR, _BIACORE_SETUP, _DSC_SETUP, _ITC_SETUP, _p,
)

ValidationError, FrameworkError, UndefinedExecutionError = dc.ValidationError, dc.FrameworkError, dc.UndefinedExecutionError
mcp_error = dc.mcp_error

# ---------------------------------------------------------------- settings (method parameters)

def S(kind, unit, description, *, default, evidence, source, minimum=None, maximum=None, enum=None, step=None, affects="",
      effect="modelled", **extra):
    spec = {"type": kind, "unit": unit, "description": description, "default": default, "effect": effect,
            "evidence": evidence, "source": source, "affects": affects or description}
    for key, value in (("minimum", minimum), ("maximum", maximum), ("enum", enum), ("step", step)):
        if value is not None:
            spec[key] = value
    return spec | extra


def _range_fix(spec):
    unit = "" if spec.get("unit") in ("-", "1", None) else f" {spec['unit']}"
    if "enum" in spec:
        return f"use one of {', '.join(json.dumps(c) for c in spec['enum'])}"
    return f"use a value from {spec.get('minimum')} to {spec.get('maximum')}{unit}"


def check_number(name, spec, value):
    kind = spec["type"]
    ok = (type(value) in (int, float) and isfinite(value)) if kind == "number" else type(value) is int
    if not ok:
        raise ValidationError(name, f"{name} must be a finite {kind}", _range_fix(spec))
    if "enum" in spec:
        if value not in spec["enum"]:
            raise ValidationError(name, f"{name}={value!r} is not a setting of this instrument", _range_fix(spec))
        return value
    low, high = spec.get("minimum"), spec.get("maximum")
    if (low is not None and value < low - 1e-12) or (high is not None and value > high + 1e-12):
        raise ValidationError(name, f"{name}={value!r} is outside the allowed range", _range_fix(spec))
    step = spec.get("step")
    if step and abs(round(value / step) * step - value) > 1e-9 * max(1.0, abs(value)):
        raise ValidationError(name, f"{name}={value!r} is not a multiple of {step}", f"round {name} to {step} {spec['unit']}")
    return value


SEGMENT_TYPES = ("Equilibrate", "Isothermal", "Ramp")


def check_setting(name, spec, value):
    kind = spec["type"]
    if kind in ("number", "integer"):
        return check_number(name, spec, value)
    if kind in ("string", "boolean"):
        if (kind == "string" and not isinstance(value, str)) or (kind == "boolean" and type(value) is not bool):
            raise ValidationError(name, f"{name} must be a {kind}", _range_fix(spec))
        if value not in spec["enum"]:
            raise ValidationError(name, f"{name}={value!r} is not available", _range_fix(spec))
        return value
    if kind == "segments":
        if not isinstance(value, list) or not 1 <= len(value) <= spec["max_segments"]:
            raise ValidationError(name, f"{name} must be a list of 1 to {spec['max_segments']} segments",
                                  'give [{"type": "Equilibrate", "temperature": 20}, {"type": "Ramp", "rate": 1.5, "temperature": 95}]')
        out = []
        for index, segment in enumerate(value):
            where = f"{name}[{index}]"
            if not isinstance(segment, dict) or segment.get("type") not in SEGMENT_TYPES:
                raise ValidationError(f"{where}.type", f"{where} needs a type of {', '.join(SEGMENT_TYPES)}", "see the manual")
            keys = {"Equilibrate": ("temperature",), "Isothermal": ("time",), "Ramp": ("rate", "temperature")}[segment["type"]]
            if set(segment) != {"type", *keys}:
                raise ValidationError(where, f"{where} ({segment['type']}) takes exactly {', '.join(keys)}", "see the manual")
            clean = {"type": segment["type"]}
            for key in keys:
                limits = spec[key]
                clean[key] = check_number(f"{where}.{key}", {"type": "number", "unit": limits[2], "minimum": limits[0],
                                                            "maximum": limits[1]}, segment[key])
            out.append(clean)
        return out
    raise AssertionError(kind)


def public_settings(specs):
    out = {}
    for name, spec in specs.items():
        view = {key: deepcopy(spec[key]) for key in ("type", "unit", "description", "default", "minimum", "maximum", "enum", "step")
                if key in spec}
        view["effect"] = spec["effect"] if spec["effect"] == "modelled" else f"recorded only ({spec['affects']})"
        for key in ("max_segments", "temperature", "time", "rate"):
            if key in spec:
                view[key] = deepcopy(spec[key])
        out[name] = view
    return out


# ---------------------------------------------------------------- errors

ERRORS = {
    "DeviceBusy": "The instrument is running a job. Wait for it to end or cancel it first.",
    "DeviceFaulted": "The instrument reports a fault and refuses jobs until recover is called.",
    "NoActiveJob": "The instrument has no running job.",
    "NotFaulted": "recover only clears a fault; the instrument is not faulted.",
    "CarrierMissing": "No carrier with that label on the bench, or no carrier at the named position.",
    "PositionOccupied": "The position already holds a carrier.",
    "PositionUnknown": "The instrument has no such position.",
    "WrongFormat": "The position does not accept this carrier format.",
    "SampleMissing": "The named well is empty or holds less liquid than the command draws.",
    "NoLigand": "The SPR flow cell has no immobilized ligand. Run immobilize first.",
    "CartridgeMissing": "Maurice needs a cIEF or CE-SDS cartridge in the cartridge position.",
    "CartridgeExhausted": "The cartridge would exceed its maximum number of injections.",
    "PanLimit": "A sealed aqueous pan cannot be heated above the hermetic pressure limit.",
    "JobFailed": "The job ended with an instrument error; the job record is attached.",
    "CommandRejected": "The instrument refused the operation; the message gives the reason.",
}


OFFICIAL_ERRORS = {
    "DeviceInStandby": "The instrument is in standby; wake it with the required preparation command before running.",
    "CellLidOpen": "The DSC cell lid is open; close the cell lid before equilibrating.",
    "CompartmentOpen": "The Biacore compartment door is open; close_compartment before fluidics or runs.",
    "DeckCoverOpen": "The PEAQ-ITC deck cover is open; close_deck_cover before washing, equilibrating, or running.",
    "PlateDoorOpen": "The DynaPro PR3 plate door is open; close_plate_door before equilibrating, checking optics, or reading.",
    "TrayOpen": "The Uncle tray is open; close_tray before laser initialization, seal verification, or experiments.",
    "UniSealFault": "A Uni silicone frame seal failed optical verification.",
    "DoorOpen": "The Maurice instrument door is open; close_door before priming, checking, or running a batch.",
}


class BiophysicsError(dc.DefinedExecutionError):
    """SiLA 2 DefinedExecutionError with an identifier of this station's ERRORS table."""

    def __init__(self, error_id, message, fix=None, job=None, *, official=False):
        if error_id not in ERRORS and not (official and error_id in OFFICIAL_ERRORS):
            raise AssertionError(f"undeclared error id {error_id}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job

# ================================================================ method parameters per instrument

def biacore_settings(ambient):
    return {
        "flow_rate": S("number", "µL/min", "flow rate of the sample and regeneration injections", default=30.0, minimum=1.0,
                       maximum=100.0, step=1.0, evidence="spec", source=_BIACORE_SH + ": 1 to 100 µL/min in increments of 1; default "
                       "30 µL/min chosen by this project", affects="传质：流速越高 kt 越大"),
        "contact_time": S("number", "s", "association (contact) time of each sample injection", default=120.0, minimum=1.0,
                          maximum=21000.0, evidence="assumption", source=_BIACORE_SETUP + " CYCLE_CMD contact_s 1 to 21000 s; the "
                          "injected volume contact_time x flow_rate must stay within 2 to 350 µL (" + _BIACORE_DS + ")",
                          affects="结合期时长和每次进样的样品消耗"),
        "dissociation_time": S("number", "s", "dissociation time after each sample injection", default=600.0, minimum=0.0,
                               maximum=21600.0, evidence="assumption", source=_BIACORE_SETUP + " CYCLE_CMD dissociation_s 0 to 21600 s",
                               affects="解离期时长：太短时 kd 定不准"),
        "analysis_temperature": S("number", "°C", "flow-cell (analysis) temperature", default=25.0,
                                  minimum=max(4.0, ambient - 20.0), maximum=45.0, evidence="spec",
                                  source=_BIACORE_IH + ": 4 to 45 °C, at most 20 °C below ambient", affects="KD 按 van 't Hoff 随温度变化"),
        "sample_compartment_temperature": S("number", "°C", "temperature of the plate in the sample compartment", default=25.0,
                                            minimum=max(4.0, ambient - 15.0), maximum=45.0, evidence="spec",
                                            source=_BIACORE_IH + ": 4 to 45 °C, at most 15 °C below ambient",
                                            affects="样品板所处温度（蛋白样品的储存损失）"),
        "data_collection_rate": S("number", "Hz", "sensorgram data rate", default=1.0, enum=[1.0, 10.0], evidence="spec",
                                  source=_BIACORE_SH + ": choose 1 or 10 Hz; default 1 Hz chosen by this project",
                                  affects="传感图采样间隔"),
        "regeneration_contact_time": S("number", "s", "contact time of the regeneration injection after each cycle", default=30.0,
                                       minimum=1.0, maximum=3600.0, evidence="assumption", source=_BIACORE_SETUP + " regeneration "
                                       "commands; range chosen by this project", affects="再生越长残留结合越少，但每次再生都损失少量配体活性"),
        "flow_cell": S("integer", "-", "active flow cell; Fc1 is the in-line reference (detection Fc n-1)", default=2, enum=[2, 3, 4],
                       evidence="spec", source=_BIACORE_IH + ": Fc1 references Fc2, Fc3 and Fc4", affects="固定化和检测用的流通池"),
        "immobilization_contact_time": S("number", "s", "contact time of each ligand injection of the immobilization wizard",
                                         default=420.0, minimum=10.0, maximum=3600.0, evidence="assumption",
                                         source=_BIACORE_SETUP + " immobilization wizard contact_s 1 to 3600 s; default 7 min chosen by "
                                         "this project", affects="每次配体注射的接触时间"),
        "immobilization_flow_rate": S("number", "µL/min", "flow rate of the immobilization wizard", default=10.0, minimum=1.0,
                                      maximum=100.0, step=1.0, evidence="spec", source=_BIACORE_SH + ": 1 to 100 µL/min; default "
                                      "10 µL/min chosen by this project", affects="固定化的样品消耗"),
    }


def dsc_settings(ambient):
    return {
        "segments": S("segments", "-", "TRIOS procedure: Equilibrate {temperature}, Isothermal {time} and Ramp {rate, temperature}; "
                      "Ramp and Isothermal record data", default=[{"type": "Equilibrate", "temperature": 20.0},
                                                                  {"type": "Ramp", "rate": 1.5, "temperature": 95.0}],
                      max_segments=50, temperature=[-40.0, 400.0, "°C"], time=[0.0, 1440.0, "min"], rate=[0.1, 100.0, "°C/min"],
                      evidence="spec", source=_DSC_BR + ": RCS40 range -40 to 400 °C; rate 0.1 to 100 °C/min from a facility page "
                      "(unverified); segment names from the TA method editor; the default procedure is a choice of this project",
                      affects="温度程序：升温速率决定热流信号大小和表观转变温度"),
        "sampling_interval": S("number", "s/pt", "data sampling interval of Ramp and Isothermal segments", default=1.0, minimum=0.1,
                               maximum=60.0, evidence="assumption", source=_DSC_SETUP + " METHOD sample_interval_s 0.1 to 60 s; "
                               "default chosen by this project", affects="热流数据点间隔"),
    }


def itc_settings(ambient):
    return {
        "temperature": S("number", "°C", "cell temperature of the experiment", default=25.0, minimum=2.0, maximum=80.0, evidence="spec",
                         source=_ITC_BR + ": 2 to 80 °C; default from " + _ITC_G, affects="结合常数和焓随温度变化"),
        "reference_power": S("number", "µcal/s", "constant power on the reference cell heater; the DP baseline sits here",
                             default=5.0, minimum=0.0, maximum=20.0, evidence="spec", source=_ITC_T + ": 3 to 10 µcal/s "
                             "recommended; range 0 to 20 µcal/s from " + _ITC_SETUP + "; default from " + _ITC_G,
                             affects="放热峰超过参比功率时 DP 削顶，积分热量偏小"),
        "feedback": S("string", "-", "power-compensation feedback mode", default="High", enum=["High", "Low", "None"], evidence="spec",
                      source=_ITC_BR + ": feedback modes passive, high and low gain; response 8 s with High", affects="峰的响应时间"),
        "stir_speed": S("number", "rpm", "paddle stirring speed of the syringe", default=750.0, minimum=0.0, maximum=1200.0,
                        evidence="spec", source=_ITC_T + ": 750 rpm recommended; range 0 to 20 1/s from " + _ITC_SETUP,
                        affects="注入液混匀时间：转速低时峰变宽"),
        "initial_delay": S("number", "s", "baseline time before the first injection", default=60.0, minimum=0.0, maximum=3600.0,
                           evidence="spec", source=_ITC_G + ": default 60 s; range from " + _ITC_SETUP, affects="首针前基线"),
        "number_of_injections": S("integer", "1", "number of injections", default=19, minimum=1, maximum=99, evidence="spec",
                                  source=_ITC_G + ": default 19; maximum from " + _ITC_SETUP, affects="滴定点数"),
        "first_injection_volume": S("number", "µL", "volume of the first injection (discarded in the analysis)", default=0.4,
                                    minimum=0.1, maximum=40.0, evidence="spec", source=_ITC_G + ": first injection 0.4 µL",
                                    affects="首针体积"),
        "injection_volume": S("number", "µL", "volume of every later injection", default=2.0, minimum=0.1, maximum=40.0, evidence="spec",
                              source=_ITC_G + ": 2 µL; " + _ITC_T + ": 1 to 3 µL recommended; the sum stays within the 40 µL syringe",
                              affects="每针热量和摩尔比步长"),
        "injection_duration": S("number", "s", "time over which one injection is delivered", default=4.0, minimum=0.2, maximum=120.0,
                                evidence="spec", source=_ITC_G + ": default 4 s; range from " + _ITC_SETUP, affects="峰形"),
        "injection_spacing": S("number", "s", "time between injections", default=150.0, minimum=1.0, maximum=7200.0, evidence="spec",
                               source=_ITC_G + ": default 150 s; range from " + _ITC_SETUP, affects="间隔太短时峰未回到基线，积分偏差"),
        "control_subtraction": S("string", "-", "analysis: fit a constant heat per µL injected (Fitted offset) or none",
                                 default="Fitted offset", enum=["Fitted offset", "None"], evidence="spec",
                                 source=_ITC_G + ": control types None and Fitted offset (default)", affects="稀释热的处理"),
    }


def dls_settings(ambient):
    return {
        "acquisition_time": S("number", "s", "Acq Time: duration of one acquisition", default=5.0, minimum=1.0, maximum=3600.0,
                              evidence="assumption", source=_DLS_UG + " parameter Acq Time; range from the product page "
                              "(1 to 3600 s per well per read); default from the " + _DLS_SS + " example method",
                              affects="单次采集越长半径越准"),
        "number_of_acquisitions": S("integer", "1", "Num Acq: acquisitions per well", default=5, minimum=1, maximum=1000,
                                    evidence="assumption", source=_DLS_UG + " parameter Num Acq; default from the " + _DLS_SS +
                                    " example; maximum chosen by this project", affects="采集次数和每孔时间"),
        "laser_power": S("number", "%", "Laser Power", default=20.0, minimum=10.0, maximum=100.0, evidence="spec",
                         source=_DLS_SS + ": laser power programmable 10 % to 100 %; default from its example method",
                         affects="计数率：未开自动衰减时可能饱和"),
        "auto_attenuation": S("boolean", "-", "Auto-attenuation: attenuate the laser so the count rate stays in range", default=True,
                              enum=[False, True], evidence="spec", source=_DLS_UG + " parameter Auto-attenuation (True/False); "
                              "default chosen by this project", affects="防止检测器饱和"),
        "set_temperature": S("number", "°C", "Set Temp: plate temperature while the plate is in the reader", default=25.0,
                             minimum=4.0, maximum=85.0, evidence="spec", source=_DLS_SS + ": 4 to 85 °C",
                             affects="板温：高于 Tm 时蛋白展开和聚集"),
        "maximum_sos": S("number", "1", "data filter Maximum SOS: acquisitions with a larger sum of squares are marked", default=100.0,
                         minimum=1.0, maximum=100000.0, evidence="assumption", source=_DLS_UG + " data filter Maximum SOS, example "
                         "value 100; range chosen by this project", affects="过滤灰尘采集"),
        "minimum_amplitude": S("number", "1", "data filter Minimum Amplitude: acquisitions with a lower correlation amplitude are marked",
                               default=0.1, minimum=0.0, maximum=2.0, evidence="assumption", source=_DLS_UG + " data filter Minimum "
                               "Amplitude; a good ACF has amplitude 1.1 to 2.0; default chosen by this project",
                               affects="过滤低振幅采集（低浓度、低体积孔）"),
    }


def uncle_settings(ambient):
    return {
        "application": S("string", "-", "Uncle application", default="Tm & Tagg",
                         enum=["Tm & Tagg", "Sizing & polydispersity", "Sizing with thermal ramp"], evidence="spec",
                         source=_UNCLE_BR + ": application names", affects="测量内容：热扫描荧光和 SLS，或等温和升温 DLS"),
        "start_temperature": S("number", "°C", "temperature of the start hold (and the isothermal sizing temperature)", default=25.0,
                               minimum=15.0, maximum=95.0, evidence="spec", source=_UNCLE_BR + ": sample temperature 15 to 95 °C; "
                               "default chosen by this project", affects="热扫描起点"),
        "end_temperature": S("number", "°C", "end of the thermal ramp", default=95.0, minimum=15.0, maximum=95.0, evidence="spec",
                             source=_UNCLE_BR + ": 15 to 95 °C", affects="热扫描终点：越高样品改变越多"),
        "ramp_rate": S("number", "°C/min", "heating rate of the thermal ramp", default=1.0, minimum=0.1, maximum=10.0, evidence="spec",
                       source=_UNCLE_BR + ": heating rate 0.1 to 10 °C/min; " + _UNCLE_AN + ": 0.3 to 1 °C/min in examples",
                       affects="升温越快表观转变越高、聚集越少"),
        "dls_acquisitions": S("integer", "1", "DLS acquisitions per measurement", default=4, minimum=1, maximum=20, evidence="assumption",
                              source=_UNCLE_AN + ": 4 acquisitions of 5 s in an example; range chosen by this project",
                              affects="DLS 噪声"),
        "dls_acquisition_time": S("number", "s", "duration of one DLS acquisition", default=5.0, minimum=1.0, maximum=60.0,
                                  evidence="assumption", source=_UNCLE_AN + ": 5 s in an example; range chosen by this project",
                                  affects="DLS 噪声和等温测量时间"),
    }


def maurice_settings(ambient):
    unverified = "; Maurice values come from search snippets of vendor notes and are unverified"
    return {
        "prefocus_voltage": S("number", "V", "cIEF pre-focus voltage", default=1500.0, minimum=500.0, maximum=3000.0, evidence="assumption",
                              source="typical 1500 V for 1 min" + unverified, affects="预聚焦"),
        "prefocus_time": S("number", "min", "cIEF pre-focus time", default=1.0, minimum=0.5, maximum=10.0, evidence="assumption",
                           source="typical 1 min" + unverified, affects="预聚焦"),
        "focus_voltage": S("number", "V", "cIEF focus voltage", default=3000.0, minimum=1000.0, maximum=3000.0, evidence="assumption",
                           source="typical 3000 V" + unverified, affects="聚焦越充分峰越窄"),
        "focus_time": S("number", "min", "cIEF focus time", default=8.0, minimum=1.0, maximum=20.0, evidence="assumption",
                        source="6 to 12 min in vendor notes" + unverified, affects="聚焦时间不足时电荷变体分不开"),
        "detection": S("string", "-", "cIEF detection", default="Absorbance and Native Fluorescence",
                       enum=["Absorbance", "Absorbance and Native Fluorescence"], evidence="assumption",
                       source="280 nm absorbance and native fluorescence" + unverified, affects="天然荧光检出限更低"),
        "native_fluorescence_exposure": S("number", "s", "native fluorescence exposure", default=10.0, minimum=1.0, maximum=60.0,
                                          evidence="assumption", source="10 s standard, 60 s for low concentration" + unverified,
                                          affects="曝光越长天然荧光噪声越低"),
        "sample_injection_voltage": S("number", "V", "CE-SDS electrokinetic sample injection voltage", default=4600.0, minimum=1000.0,
                                      maximum=6000.0, evidence="assumption", source="4600 V for 20 s" + unverified,
                                      affects="进样量与电压成正比"),
        "sample_injection_time": S("number", "s", "CE-SDS sample injection time", default=20.0, minimum=1.0, maximum=60.0,
                                   evidence="assumption", source="20 s" + unverified, affects="进样量与时间成正比"),
        "separation_voltage": S("number", "V", "CE-SDS separation voltage", default=5750.0, minimum=1000.0, maximum=6000.0,
                                evidence="assumption", source="5750 V" + unverified, affects="电压越高迁移越快"),
        "separation_time": S("number", "min", "CE-SDS separation time", default=35.0, minimum=5.0, maximum=60.0, evidence="assumption",
                             source="25 min reduced, 35 min non-reduced" + unverified, affects="分离时间短于迁移时间时峰缺失"),
    }


def dsc_official_settings(ambient):
    return {
        "purge_gas": S("string", "-", "cell purge gas (nitrogen standard for inert thermal scans)", default="nitrogen",
                       enum=["nitrogen", "helium", "argon", "air"], evidence="spec",
                       source=_DSC_NW + ": standard N2 purge gas; He, Ar and air options",
                       affects="气氛保护：空气或不吹扫在高温段引入氧化放热峰与基线偏移"),
        "purge_flow_ml_min": S("number", "mL/min", "cell purge gas flow rate", default=50.0, minimum=0.0, maximum=200.0,
                               evidence="spec", source=_DSC_NW + ": recommended 50 mL/min N2 cell purge flow",
                               affects="吹扫气流量：低于阈值无法排尽残余氧气"),
        "pan_type": S("string", "-", "DSC pan type (tzero_hermetic keeps aqueous solutions up to 133 C)",
                      default="tzero_hermetic", enum=["tzero_hermetic", "tzero_standard", "tzero_pinhole"],
                      evidence="spec", source=_DSC_BR + ": Tzero Hermetic, Standard and Pinhole pans",
                      affects="非气密盘在高温段发生溶剂挥发吸热峰"),
    }


SETTINGS = {"cytiva_biacoret200": biacore_settings, "ta_dsc2500": dsc_settings, "malvern_peaqitc_automated": itc_settings,
            "wyatt_dynapro_pr3": dls_settings, "unchained_uncle": uncle_settings, "proteinsimple_maurice": maurice_settings}
OFFICIAL_SETTINGS = {"ta_dsc2500": dsc_official_settings}


# ================================================================ commands

GENERIC = {
    "set_parameters": "change method parameters of this instrument (see settings); applies to the next job",
    "get_status": "instrument state, current method, positions and their carriers, and the running job",
    "get_results": "record of a finished job (argument job_id)",
    "wait": "let simulated time pass: until this instrument's job ends, or for duration_s",
    "cancel": "abort the running job; data acquired so far are discarded, sample changes that happened are kept",
    "recover": "clear a fault after a failed job so the instrument accepts jobs again",
}


def _arg(kind, description, required=True, **extra):
    return {"type": kind, "required": required, "description": description} | extra


START = {
    "cytiva_biacoret200": {
        "immobilize": ("Immobilization wizard: amine coupling of the ligand from one well onto the active flow cell, aiming for a level",
                       {"position": _arg("string", "rack well with the ligand solution (protein A), e.g. 'A1'"),
                        "aim_for_immobilized_level": _arg("number", "target immobilized level", unit="RU", minimum=10.0, maximum=40000.0)}),
        "run_kinetics": ("multi-cycle kinetics: per cycle baseline, sample injection, dissociation and optional regeneration; then the 1:1 fit",
                         {"cycles": _arg("array", "1 to 48 cycles", items={
                             "position": _arg("string", "rack well of the analyte solution"),
                             "concentration": _arg("number", "analyte concentration entered for the evaluation (0 marks a blank cycle)",
                                                   unit="M", minimum=0.0, maximum=1.0),
                             "sample_name": _arg("string", "label", required=False)}, min_items=1, max_items=48),
                          "regeneration_position": _arg("string", "rack well with regeneration solution, injected after each cycle",
                                                        required=False)}),
    },
    "ta_dsc2500": {
        "run_sequence": ("autosampler sequence: load each sample pan and its reference pan, run the procedure, unload",
                         {"rows": _arg("array", "1 to 54 runs", items={
                             "position": _arg("string", "tray position of the sample pan ('1' to '54')"),
                             "reference_position": _arg("string", "tray position of the reference pan"),
                             "sample_mass": _arg("number", "sample mass entered for normalization", unit="mg", minimum=0.01, maximum=100.0),
                             "sample_name": _arg("string", "label", required=False)}, min_items=1, max_items=54)}),
    },
    "malvern_peaqitc_automated": {
        "run_experiments": ("for each row: load the cell and the syringe from the plates, titrate, wash; then integrate and fit",
                            {"rows": _arg("array", "1 to 96 experiments", items={
                                "cell_position": _arg("string", "plate well of the cell sample, e.g. 'plate1:A1'"),
                                "syringe_position": _arg("string", "plate well of the titrant"),
                                "cell_concentration": _arg("number", "cell concentration entered for the analysis", unit="µM",
                                                           minimum=0.001, maximum=10000.0),
                                "syringe_concentration": _arg("number", "syringe concentration entered for the analysis", unit="µM",
                                                              minimum=0.001, maximum=100000.0),
                                "sample_name": _arg("string", "label", required=False)}, min_items=1, max_items=96)}),
    },
    "wyatt_dynapro_pr3": {
        "read_plate": ("read the listed wells in order: Num Acq acquisitions of Acq Time each, cumulants and regularization",
                       {"wells": _arg("array", "wells of the loaded plate, read in this order", items="string", min_items=1, max_items=384)}),
    },
    "unchained_uncle": {
        "run_experiment": ("run the selected application on the listed cuvettes",
                           {"samples": _arg("array", "cuvettes as 'uniN:well' (wells A1 to H2 of each Uni)", items="string",
                                            min_items=1, max_items=48)}),
    },
    "proteinsimple_maurice": {
        "run_batch": ("run the batch with the installed cartridge: iCIEF with a cIEF cartridge, CE-SDS with a CE-SDS cartridge",
                      {"rows": _arg("array", "1 to 96 rows", items={
                          "well": _arg("string", "plate well, e.g. 'A1'"),
                          "sample_name": _arg("string", "label", required=False),
                          "injections": _arg("integer", "injections from this well, default 1", required=False, minimum=1, maximum=10)},
                          min_items=1, max_items=96)}),
    },
}
HANDLERS = {("cytiva_biacoret200", "immobilize"): "start_immobilize", ("cytiva_biacoret200", "run_kinetics"): "start_kinetics",
            ("ta_dsc2500", "run_sequence"): "start_sequence", ("malvern_peaqitc_automated", "run_experiments"): "start_experiments",
            ("wyatt_dynapro_pr3", "read_plate"): "start_read", ("unchained_uncle", "run_experiment"): "start_experiment",
            ("proteinsimple_maurice", "run_batch"): "start_batch"}


def _check_argument(name, spec, value):
    kind = spec["type"]
    if kind == "string":
        if not isinstance(value, str) or not value or len(value) > 64:
            raise ValidationError(name, f"{name} must be a non-empty string", "give a short text")
        return value
    if kind in ("number", "integer"):
        return check_number(name, {"type": kind, "unit": spec.get("unit", "1"), "minimum": spec.get("minimum"),
                                   "maximum": spec.get("maximum")}, value)
    if kind == "array":
        if not isinstance(value, list) or not spec["min_items"] <= len(value) <= spec["max_items"]:
            raise ValidationError(name, f"{name} must be a list of {spec['min_items']} to {spec['max_items']} items", "see the manual")
        items = spec["items"]
        if items == "string":
            out = [_check_argument(f"{name}[{i}]", {"type": "string"}, v) for i, v in enumerate(value)]
            if len(set(out)) != len(out):
                raise ValidationError(name, f"{name} lists an entry twice", "list each entry once")
            return out
        return [_check_object(f"{name}[{i}]", items, v) for i, v in enumerate(value)]
    raise AssertionError(kind)


def _check_object(name, specs, value):
    if not isinstance(value, dict):
        raise ValidationError(name, f"{name} must be an object", f"give {{{', '.join(repr(k) for k in specs)}}}")
    unknown = sorted(set(value) - set(specs))
    if unknown:
        raise ValidationError(f"{name}.{unknown[0]}", f"unknown field {unknown[0]!r}", f"use only {', '.join(specs)}")
    out = {}
    for key, spec in specs.items():
        if key not in value:
            if spec["required"]:
                raise ValidationError(f"{name}.{key}" if name else key, f"missing field {key!r}", f"add {key}")
            continue
        out[key] = _check_argument(f"{name}.{key}" if name else key, spec, value[key])
    return out


# ================================================================ returned fields (manual and visibility)

JOB_FIELDS = {"job_id": "job ID", "command": "start command", "status": "running, completed, failed or cancelled",
              "parameters": "start-command arguments as given", "method": "method parameters the job ran with (every setting)",
              "started_s": "start time", "expected_finish_s": "planned end", "finished_s": "end time",
              "error": "fault of a failed job (no results are kept)"}
RESULT_FIELDS = {
    "cytiva_biacoret200": {
        "flow_cell": "active flow cell of the job", "aim_for_immobilized_level_ru": "immobilize: target level (RU)",
        "immobilized_level_ru": "immobilize: level reached (RU)", "aim_reached": "immobilize: level within 2 % of the aim",
        "pulses": "immobilize: ligand injections of the wizard", "pulses[].pulse": "injection number",
        "pulses[].contact_time_s": "contact time used", "pulses[].level_ru": "immobilized level after the injection",
        "reference_flow_cell": "run_kinetics: reference flow cell (1)", "cycles": "run_kinetics: one record per cycle",
        "cycles[].cycle": "cycle number", "cycles[].position": "rack well", "cycles[].sample_name": "label",
        "cycles[].concentration": "concentration entered (M)", "cycles[].injection_start_s": "injection start (cycle time, s)",
        "cycles[].injection_end_s": "injection end (cycle time, s)", "cycles[].time_s": "cycle time of each data point (s)",
        "cycles[].reference_ru": "Fc1 response (RU)", "cycles[].active_ru": "active flow-cell response (RU)",
        "cycles[].subtracted_ru": "active minus reference (RU)", "cycles[].binding_late_ru": "report point: subtracted response "
        "averaged over the last 5 s of the injection", "kinetics": "1:1 binding with mass transfer, global fit of the subtracted "
        "(and blank-subtracted when blank cycles exist) curves; null without sample cycles",
        "kinetics.model": "fit model", "kinetics.ka": "association rate constant (1/(M s))", "kinetics.kd": "dissociation rate constant (1/s)",
        "kinetics.KD": "equilibrium dissociation constant kd / ka (M)", "kinetics.Rmax": "maximum response (RU)",
        "kinetics.tc": "flow-rate independent mass transfer term", "kinetics.kt": "mass transfer constant tc f^(1/3) (RU/(M s))",
        "kinetics.chi2": "mean squared residual (RU²)", "kinetics.u_value": "uniqueness: below 15 unique, above 25 correlated",
        "kinetics.ka_se": "standard error of ka", "kinetics.kd_se": "standard error of kd", "kinetics.Rmax_se": "standard error of Rmax",
        "kinetics.quality": "quality control items", "kinetics.quality[].item": "kinetic_constants_range, parameter_uniqueness or mass_transfer",
        "kinetics.quality[].status": "pass, warning or fail", "kinetics.cycles": "cycles in the fit", "kinetics.points": "data points in the fit",
        "kinetics.double_referenced": "true if blank cycles were subtracted"},
    "ta_dsc2500": {
        "runs": "one record per sequence row", "runs[].row": "row number", "runs[].position": "sample pan position",
        "runs[].reference_position": "reference pan position", "runs[].sample_name": "label", "runs[].sample_mass_mg": "mass entered",
        "runs[].segments": "recorded Ramp and Isothermal segments", "runs[].segments[].segment": "segment number of the procedure",
        "runs[].segments[].type": "Ramp or Isothermal", "runs[].segments[].rate_c_min": "ramp rate (0 for Isothermal)",
        "runs[].segments[].time_s": "time from the segment start", "runs[].segments[].temperature_c": "sample temperature (sensor)",
        "runs[].segments[].heat_flow_mw": "heat flow, endothermic positive (mW)",
        "runs[].transitions": "automatic analysis of each heating ramp", "runs[].transitions[].segment": "segment number",
        "runs[].transitions[].rate_c_min": "heating rate", "runs[].transitions[].transition_detected": "a peak above 5 noise SD",
        "runs[].transitions[].onset_temperature_c": "extrapolated onset (tangent at the steepest leading-edge point)",
        "runs[].transitions[].peak_temperature_c": "temperature of the peak maximum (Tm)",
        "runs[].transitions[].peak_height_mw": "peak height above the baseline", "runs[].transitions[].area_mj": "peak area (mJ)",
        "runs[].transitions[].enthalpy_j_g": "area divided by the sample mass entered (J/g)", "runs[].warnings": "instrument messages",
        "scan_rate_analysis": "peak temperature against heating rate when the job has detected peaks at two or more rates (else null)",
        "scan_rate_analysis.points": "rate and peak temperature pairs", "scan_rate_analysis.points[].rate_c_min": "heating rate",
        "scan_rate_analysis.points[].peak_temperature_c": "peak temperature",
        "scan_rate_analysis.kissinger_activation_kj_mol": "apparent activation energy from the slope of ln(rate / Tp²) against 1 / Tp"},
    "malvern_peaqitc_automated": {
        "experiments": "one record per experiment", "experiments[].experiment": "experiment number",
        "experiments[].cell_position": "cell sample well", "experiments[].syringe_position": "titrant well",
        "experiments[].sample_name": "label", "experiments[].cell_concentration_um": "cell concentration entered",
        "experiments[].syringe_concentration_um": "syringe concentration entered", "experiments[].time_s": "time from the cell loading",
        "experiments[].dp_ucal_s": "differential power (µcal/s); exothermic heats lower it", "experiments[].injection_times_s": "injection starts",
        "experiments[].isotherm": "integrated injections", "experiments[].isotherm[].injection": "injection number",
        "experiments[].isotherm[].volume_ul": "volume", "experiments[].isotherm[].heat_ucal": "integrated heat (µcal)",
        "experiments[].isotherm[].dh_kcal_mol_injectant": "heat per mole injected (kcal/mol)",
        "experiments[].isotherm[].molar_ratio": "syringe to cell molar ratio from the entered concentrations",
        "experiments[].isotherm[].fit_kcal_mol_injectant": "fitted value", "experiments[].isotherm[].excluded": "excluded from the fit",
        "experiments[].fit": "One Set of Sites fit (null with fewer than 4 injections)", "experiments[].fit.model": "model",
        "experiments[].fit.N": "stoichiometry (sites per cell molecule at the entered concentration)", "experiments[].fit.KD_m": "KD (M)",
        "experiments[].fit.dH_kcal_mol": "binding enthalpy", "experiments[].fit.dG_kcal_mol": "RT ln KD",
        "experiments[].fit.minus_TdS_kcal_mol": "dG - dH", "experiments[].fit.offset_ucal_per_ul": "fitted offset (heat per µL injected)",
        "experiments[].fit.c_value": "N x cell concentration / KD", "experiments[].fit.N_se": "standard error of N",
        "experiments[].fit.KD_se_m": "standard error of KD", "experiments[].fit.chi2": "reduced chi-squared (µcal²)",
        "experiments[].fit.control_subtraction": "control subtraction of the analysis",
        "experiments[].bin": "automatic quality bin", "experiments[].dp_clipped": "true if the DP reached 0 (reference power too low)"},
    "wyatt_dynapro_pr3": {
        "wells": "one record per well", "wells[].well": "well", "wells[].temperature_c": "sample temperature",
        "wells[].volume_ul": "liquid volume in the well", "wells[].attenuation_percent": "attenuation applied (%)",
        "wells[].acquisitions": "datalog of the acquisitions", "wells[].acquisitions[].acquisition": "number",
        "wells[].acquisitions[].radius_nm": "cumulants radius", "wells[].acquisitions[].pd_index": "polydispersity index",
        "wells[].acquisitions[].amplitude": "correlation amplitude", "wells[].acquisitions[].baseline": "correlation baseline",
        "wells[].acquisitions[].sos": "sum of squares of the fit", "wells[].acquisitions[].intensity_cnt_s": "count rate",
        "wells[].acquisitions[].marked": "excluded from well-level cumulants and regularization results",
        "wells[].acquisitions[].saturated": "detector saturated, so the acquisition is marked",
        "wells[].percent_acqs_unmarked": "% of acquisitions kept",
        "wells[].radius_nm": "mean cumulants radius of kept acquisitions (null if all are marked)",
        "wells[].pd_index": "mean Pd Index", "wells[].percent_pd": "%Pd = 100 sqrt(Pd Index)",
        "wells[].diffusion_coefficient_cm2_s": "Stokes-Einstein diffusion coefficient",
        "wells[].peaks": "regularization peaks (empty if all acquisitions are marked)",
        "wells[].peaks[].radius_nm": "peak radius", "wells[].peaks[].percent_intensity": "%Intensity",
        "wells[].peaks[].percent_mass": "%Mass (Rayleigh sphere model)", "wells[].peaks[].percent_pd": "%Pd of the peak",
        "wells[].flags": "volume_below_plate_minimum, detector_saturated (saturated acquisitions are marked) or low_amplitude"},
    "unchained_uncle": {
        "application": "application run", "samples": "one record per cuvette", "samples[].sample": "cuvette",
        "samples[].temperature_c": "block temperature of each point", "samples[].bcm_nm": "barycentric mean of the fluorescence 300 to 430 nm",
        "samples[].sls_266_au": "static light scattering at 266 nm", "samples[].sls_473_au": "static light scattering at 473 nm",
        "samples[].tm_c": "maximum of dBCM/dT", "samples[].tonset_c": "BCM rise of 10 % of the transition",
        "samples[].tagg_266_c": "SLS 266 rise of 10 % (null without aggregation)", "samples[].tagg_473_c": "SLS 473 rise of 10 %",
        "samples[].sizing": "DLS measurements", "samples[].sizing[].temperature_c": "temperature",
        "samples[].sizing[].z_average_diameter_nm": "Z-average diameter", "samples[].sizing[].pdi": "polydispersity",
        "samples[].z_average_diameter_nm": "first Z-average diameter", "samples[].pdi": "first polydispersity",
        "samples[].tsize_c": "Sizing with thermal ramp: Z-average rise of 10 %"},
    "proteinsimple_maurice": {
        "assay": "cIEF or CE-SDS", "injections": "one record per injection", "injections[].injection": "number",
        "injections[].well": "plate well", "injections[].sample_name": "label", "injections[].cartridge_injection": "cartridge injection count",
        "injections[].warning": "cartridge beyond its guaranteed injections",
        "injections[].absorbance_280": "cIEF absorbance electropherogram", "injections[].native_fluorescence": "cIEF native fluorescence",
        "injections[].absorbance_280.pi": "pI axis (marker calibrated)", "injections[].absorbance_280.signal": "signal",
        "injections[].absorbance_280.peaks": "peak table", "injections[].absorbance_280.peaks[].pi": "peak pI",
        "injections[].absorbance_280.peaks[].area": "area", "injections[].absorbance_280.peaks[].percent_area": "% area",
        "injections[].absorbance_280.peaks[].peak_type": "main (largest), acidic or basic",
        "injections[].absorbance_280.summary": "% acidic, % main, % basic",
        "injections[].absorbance_280.summary.percent_acidic": "% acidic", "injections[].absorbance_280.summary.percent_main": "% main",
        "injections[].absorbance_280.summary.percent_basic": "% basic",
        "injections[].uv_220": "CE-SDS electropherogram at 220 nm", "injections[].uv_220.time_min": "migration time axis",
        "injections[].uv_220.signal": "signal", "injections[].uv_220.peaks": "peak table",
        "injections[].uv_220.peaks[].migration_time_min": "migration time", "injections[].uv_220.peaks[].area": "area",
        "injections[].uv_220.peaks[].corrected_area": "area / migration time",
        "injections[].uv_220.peaks[].percent_corrected_area": "% corrected area",
        "injections[].uv_220.peaks[].peak_type": "main (largest), LMW or HMW", "injections[].uv_220.percent_purity": "% corrected area of the main peak"},
}
for _key in list(RESULT_FIELDS["proteinsimple_maurice"]):
    if _key.startswith("injections[].absorbance_280."):
        RESULT_FIELDS["proteinsimple_maurice"][_key.replace("absorbance_280", "native_fluorescence")] = RESULT_FIELDS["proteinsimple_maurice"][_key]
STATUS_FIELDS = {"device": "device ID", "command": "command name", "asset": "asset type", "time_s": "station clock",
                 "state": "idle, running or faulted", "settings": "settings set on this instrument",
                 "method": "current method (defaults plus settings)", "positions": "occupied positions: carrier label and format",
                 "positions.{position}": "one occupied position",
                 "positions.{position}.carrier_id": "carrier label", "positions.{position}.format": "carrier format",
                 "active_job": "running job or null", "active_job.job_id": "job ID", "active_job.started_s": "start",
                 "active_job.expected_finish_s": "planned end", "jobs": "job IDs started",
                 "flow_cells": "Biacore: immobilized level per flow cell", "flow_cells.{fc}": "one flow cell", "flow_cells.{fc}.immobilized_level_ru": "level (RU)",
                 "chip": "Biacore: docked sensor chip", "cartridge_injections": "Maurice: injections used on the installed cartridge"}
PROTOCOL_RESULT_FIELDS = {"action": "protocol action", "time_s": "station clock", "carrier_id": "carrier label", "device": "instrument",
                          "position": "position", "job_id": "job ID", "status": "job status", "job": "job record (as get_results)"}
PROTOCOL_ACTIONS = {
    "place_carrier": {"description": "move a carrier from the bench into an instrument position",
                      "arguments": {"carrier_id": _arg("string", "bench carrier label"), "device": _arg("string", "instrument"),
                                    "position": _arg("string", "position")}},
    "remove_carrier": {"description": "move a carrier from an instrument position back to the bench",
                       "arguments": {"device": _arg("string", "instrument"), "position": _arg("string", "position")}},
    "run_method": {"description": "set the method (optional settings), run one start command to its end and return the job record",
                   "arguments": {"device": _arg("string", "instrument"), "command": _arg("string", "start command"),
                                 "settings": _arg("object", "set_parameters arguments", required=False),
                                 "arguments": _arg("object", "start-command arguments", required=False)}},
    "wait": {"description": "let simulated time pass", "arguments": {"duration_s": _arg("number", "seconds", unit="s")}},
}

PURPOSE = {
    "cytiva_biacoret200": (
        "Cytiva Biacore T200 surface plasmon resonance system. Label-free binding kinetics (ka, kd), affinity (KD) and binding "
        "capacity (Rmax) of an analyte against a ligand immobilized on a Series S CM5 sensor chip.",
        "The response (RU) follows the refractive index at the sensor surface, about 1 RU per pg/mm² of bound mass. Fc1 is the in-line "
        "reference: subtracting it removes the bulk refractive index step of each injection and common drift. Binding follows the 1:1 "
        "model dR/dt = ka C (Rmax - R) - kd R; the analyte reaches the surface through a diffusion layer, so at low flow or high "
        "surface capacity the observed association is limited by mass transport (kt grows with flow^(1/3)). Rmax equals the "
        "immobilized level times the active fraction of the ligand times the analyte to ligand mass ratio. Regeneration removes "
        "residual bound analyte between cycles and slowly damages the ligand."),
    "ta_dsc2500": (
        "TA Instruments Discovery DSC 2500 heat-flux DSC with the 54-position autosampler, Tzero hermetic pans and the RCS40 cooler. "
        "Thermal transitions (Tm, enthalpy) of formulated protein solutions and their dependence on the scan rate.",
        "The cell heats the sample and reference pans by the same program; the heat flow is the difference of the heat they take up. "
        "A liquid mismatch between the pans gives a baseline offset proportional to the heating rate; protein unfolding adds an "
        "endothermic peak whose area is the unfolding enthalpy of the native protein in the pan. The signal grows with the heating "
        "rate, and the sample lags the program, so faster scans give larger peaks at slightly higher apparent temperatures. Protein "
        "that unfolds irreversibly or aggregates does not refold on cooling, so a second heating shows a smaller peak."),
    "malvern_peaqitc_automated": (
        "Malvern Panalytical MicroCal PEAQ-ITC Automated isothermal titration calorimeter: plates of samples and titrants are loaded "
        "into the cell and the syringe automatically, and the cell is washed between experiments. Binding stoichiometry N, affinity "
        "KD, enthalpy dH and entropy of a ligand binding to a macromolecule.",
        "Each injection of titrant releases or absorbs heat in proportion to the complex formed; the power compensation shows it as a "
        "peak in the differential power (DP). Integrated heats against the molar ratio form the isotherm; the One Set of Sites model "
        "fits N, KD and dH. N uses the cell concentration you enter, so an inactive or overestimated macromolecule lowers N. Heat of "
        "dilution of the titrant adds a constant heat per injection (fitted offset)."),
    "wyatt_dynapro_pr3": (
        "Wyatt DynaPro Plate Reader III dynamic light scattering in 96- and 384-well plates. Hydrodynamic radius, polydispersity and "
        "the mass share of aggregates of protein samples.",
        "Intensity fluctuations of the scattered light give the correlation function, whose decay rate is set by the diffusion "
        "coefficient; Stokes-Einstein converts it to the hydrodynamic radius. Scattered intensity scales with mass concentration times "
        "molar mass, so a small mass of large aggregates dominates the intensity and the cumulants radius. Regularization separates "
        "populations that differ by more than a factor of about 3 in radius; the Rayleigh sphere model converts %Intensity to %Mass. "
        "Dust gives acquisitions with a high sum of squares; an underfilled well adds stray light from the meniscus and the bottom, "
        "which lowers the correlation amplitude and inflates the radius."),
    "unchained_uncle": (
        "Unchained Labs Uncle multi-mode stability platform: up to 48 samples in three Uni arrays of 16 sealed 9 µL quartz cuvettes. "
        "Melting temperature (Tm), aggregation onset (Tagg) and size during a thermal ramp.",
        "Intrinsic tryptophan fluorescence shifts to longer wavelengths when a protein unfolds; the barycentric mean (BCM) of the "
        "spectrum rises through the transition and its steepest point gives Tm. Static light scattering at 266 nm (more sensitive to "
        "small aggregates) and 473 nm (larger aggregates) rises when aggregates form, giving Tagg. DLS gives the Z-average diameter "
        "and polydispersity. The ramp heats the samples, so the cuvettes end the run denatured and aggregated."),
    "proteinsimple_maurice": (
        "Bio-Techne ProteinSimple Maurice automated capillary electrophoresis with exchangeable cartridges: imaged capillary "
        "isoelectric focusing (iCIEF) for charge variants and CE-SDS for size purity, from a 96-well plate.",
        "iCIEF focuses each protein species at its isoelectric point in a pH gradient; the whole capillary is imaged at 280 nm "
        "absorbance (and native fluorescence), and pI markers calibrate the axis. Longer or stronger focusing gives narrower peaks. "
        "CE-SDS separates SDS-coated species by size in a sieving matrix: smaller fragments migrate faster; electrokinetic injection "
        "loads in proportion to voltage and time, and the corrected area (area / migration time) gives % purity. SDS dissociates "
        "non-covalent aggregates, so CE-SDS reports fragments but not those aggregates."),
}
OPERATION = {
    "cytiva_biacoret200": ["place_carrier puts a 96- or 384-well plate into the rack position.",
                           "set_parameters flow_cell, then immobilize with the ligand well and the aim; the active flow cell must be free.",
                           "set_parameters flow_rate, contact_time, dissociation_time and the temperatures; contact_time x flow_rate must "
                           "be 2 to 350 µL. Each injection draws that volume plus 25 µL.",
                           "run_kinetics with cycles (position, concentration; concentration 0 marks a blank cycle) and an optional "
                           "regeneration_position, then wait and get_results."],
    "ta_dsc2500": ["place_carrier puts separate filled Tzero hermetic pans into tray positions 1 to 54; use buffer in the reference pan.",
                   "set_parameters segments and sampling_interval. Sealed aqueous pans must stay at or below 133 °C.",
                   "run_sequence with rows (position, reference_position, sample_mass); the pans stay at room temperature in the tray "
                   "until loaded.", "Heating ramps are analysed automatically; two or more heating rates in one job give the scan-rate analysis."],
    "malvern_peaqitc_automated": ["place_carrier puts 96-well deep-well plates into plate1 to plate4 (tray at 4 °C).",
                                  "Each experiment draws 370 µL for the cell and 75 µL for the syringe; the injections must fit in 40 µL.",
                                  "set_parameters for the method, run_experiments with the wells and the concentrations to use in the "
                                  "analysis, wait, get_results."],
    "wyatt_dynapro_pr3": ["place_carrier puts a plate (96, 96 half-area or 384 wells) into the plate position; the plate equilibrates "
                          "to set_temperature.", "Fill wells at least to the plate minimum (100 µL in 96-well plates, 20 µL in 384-well plates).",
                          "set_parameters for acquisition and the data filters, read_plate with the wells, wait, get_results.",
                          "Auto-attenuation limits the detector count rate. Saturated acquisitions stay in the datalog and are "
                          "marked for exclusion from the well's cumulants and regularization results."],
    "unchained_uncle": ["place_carrier puts loaded Uni arrays into uni1 to uni3.", "set_parameters application, temperatures, "
                        "ramp_rate and DLS settings.", "run_experiment with the cuvettes ('uni1:A1' and so on), wait, get_results. "
                        "The ramp changes the samples. Buffer blanks return scatter readings without a fluorescence transition."],
    "proteinsimple_maurice": ["place_carrier puts the sample plate into plate and a cIEF or CE-SDS cartridge into cartridge.",
                              "Wells need at least 50 µL; each injection draws 10 µL. A cartridge takes at most 200 injections.",
                              "set_parameters for the assay of the installed cartridge, run_batch with rows, wait, get_results."],
}

# ================================================================ evidence of the literal setting values

def _setting_evidence():
    table = {}
    ambient = _p("lab.ambient_temperature_c")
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
