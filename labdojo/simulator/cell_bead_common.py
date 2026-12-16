"""细胞与磁珠设备共享的参数、样品操作和作业基类。


Tube, optics and sorter operate on the station’s shared sample state.

MIT License

Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang, Xiuying Chen

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

"""

from copy import deepcopy
from dataclasses import replace
from math import exp, expm1, floor, pi, sqrt
from random import Random
from sys import modules
from types import FunctionType

from labdojo.simulator import analytical_devices
from labdojo.simulator import cell_bead_official_ops as _official
from labdojo.simulator import device_commands as dc
from labdojo.simulator import labware as _labware
from labdojo.simulator import lineage
from labdojo.simulator import physchem_devices as shared
from labdojo.simulator import rna_workflow as rna
from labdojo.simulator import sample_state as state
from labdojo.simulator import sample_types
from labdojo.simulator.absorbance_reader import Well


_FACADE_MODULE = "labdojo.simulator.cell_bead_devices"


def _legacy_module(symbol):
    """保留迁出对象和类方法的 pickle 路径。"""
    defining_module = symbol.__module__
    symbol.__module__ = _FACADE_MODULE
    if isinstance(symbol, type):
        for member in vars(symbol).values():
            if isinstance(member, (classmethod, staticmethod)):
                member = member.__func__
            if isinstance(member, FunctionType) and member.__module__ == defining_module:
                member.__module__ = _FACADE_MODULE
    return symbol


def _bindings(fallback=__name__):
    """调用时读取旧入口绑定，让临时替换不改变子模块的全局变量。"""
    facade = modules.get(_FACADE_MODULE)
    return facade if facade is not None and "PARAMETERS" in vars(facade) else modules[fallback]


BD_GUIDE = "https://www.bdbiosciences.com/content/dam/bdb/marketing-documents/BD_FACSAria_III_User_Guide.pdf"
BD_SPEC = "https://www.bdbiosciences.com/content/dam/bdb/marketing-documents/BD_FACSAria_III_tech_specs.pdf"
BD_HTS = "https://www.bdbiosciences.com/content/dam/bdb/marketing-documents/facsdivav6_lsr_quickrefguide_hts.pdf"
BD_VOLTAGE_SETUP = "Simulation detector voltage, reference voltage and gain settings"
ROCHE_SPEC = "https://custombiotech.roche.com/global/en/products/instruments/cedex-hires-ins-2157.html"
ROCHE_GUIDE = "https://manuzoid.com/manuals/Nx1Xq-Roche%20Cedex%20HiRes%20Operators%20Manual"
KF_GUIDE = "https://tools.thermofisher.com/content/sfs/manuals/D01475~.pdf"
BINDIT = "https://documents.thermofisher.com/TFS-Assets/LSG/manuals/BindIt_4_KingFisherInstrumentsUserManual.pdf"
BMG_SPEC = "https://www.bmglabtech.com/en/nephelostar-plus/"
BMG_GAIN = ("https://www.bmglabtech.com/en/application-notes/"
            "measuring-of-rheumatoid-factors-by-the-nephelostar-plus-microplate-reader/")
SYNTHETIC = "Synthetic sample model for this workcell, coefficients are calibration assumptions."

COUNT_QUICK_GUIDE = "https://manuzoid.com/manuals/lLqny-Roche%20Cedex%20HiRes%20Reference%20guide"
BMG_SOLUBILITY = ("https://www.bmglabtech.com/en/application-notes/"
                  "a-fully-automated-kinetic-solubility-screen-in-384-well-plate-format-using-nephelometry/")


def _coefficient_spec(name, value, unit, affects, *, source=SYNTHETIC, evidence="assumption"):
    return name, dict(value=value, unit=unit, affects=affects, source=source, evidence=evidence)


@_legacy_module
def coefficient(name, value, unit, affects, *, source=SYNTHETIC, evidence="assumption"):
    key, spec = _coefficient_spec(name, value, unit, affects, source=source, evidence=evidence)
    _bindings().PARAMETERS[key] = spec
    return value


# 保留旧表的声明顺序。活动表的内层字典可能被临时替换或原位修改。
_COEFFICIENTS = {
    "PMT_REF_V": _coefficient_spec("flow.pmt_reference", 500.0, "V", "参考检测器电压", source=BD_VOLTAGE_SETUP),
    "PMT_EXP": _coefficient_spec("flow.pmt_exponent", 7.0, "1", "SSC 与荧光 PMT 的增益曲线", source=BD_VOLTAGE_SETUP),
    "FSC_EXP": _coefficient_spec("flow.fsc_exponent", 3.0, "1", "FSC 光电二极管放大器增益曲线", source=BD_VOLTAGE_SETUP),
    "EVENT_LIMIT": _coefficient_spec("flow.electronic_limit", 70000, "events/s", "超过仪器电子处理上限时丢弃事件",
                              source=f"{BD_SPEC} guidance ceiling for 8 parameters and 12 compensation pairs",
                              evidence="spec"),
    "FLOW_ENDPOINTS": _coefficient_spec("flow.approximate_flow_endpoints", (10.0, 80.0), "µL/min", "流量和事件率",
                                 source=f"{BD_GUIDE} p. 50, endpoint flow rates", evidence="spec"),
    "ADC_MAX": _coefficient_spec("flow.adc_max", 262143, "channel", "ADC 饱和", source=BD_SPEC, evidence="spec"),
    "SPILLOVER": _coefficient_spec("flow.synthetic_spillover", (0.18, 0.07), "1", "两种合成标记在荧光探测器间的串色"),
    "FLOW_SIGNAL": _coefficient_spec("flow.synthetic_channel_centers", (42000.0, 9000.0, 1200.0, 12000.0),
                              "channel", "健康颗粒散射响应和染色前后荧光中心"),
    "CUP_VOLUME": _coefficient_spec("counter.sample_volume", 300.0, "µL", "Cedex Sample Cup 的标称取样量",
                             source=ROCHE_SPEC, evidence="spec"),
    "COUNT_RANGE": _coefficient_spec("counter.density_range", (5e4, 1e7), "cells/mL", "可测密度范围标记",
                              source=ROCHE_SPEC, evidence="spec"),
    "DIAMETER_RANGE": _coefficient_spec("counter.diameter_range", (2.0, 40.0), "µm", "可检测直径",
                                 source=ROCHE_SPEC, evidence="spec"),
    "COUNT_TIME": _coefficient_spec("counter.sample_time", 180, "s", "自动进样与成像耗时",
                             source=f"{ROCHE_GUIDE} measurement duration approximately 3 minutes"),
    "CELL_DIAMETERS": _coefficient_spec("counter.synthetic_diameters", (16.0, 12.0), "µm", "合成活细胞与染色细胞的直径"),
    "IMAGE_VOLUME": _coefficient_spec("counter.imaged_volume", 1.0, "µL", "模拟图像视野中的对象计数"),
    "PIXEL_UM": _coefficient_spec("counter.pixel_scale", 0.5, "µm/px", "等效圆直径的图像像素标定"),
    "CEDEX_NOMINAL_PIXEL_UM": _coefficient_spec(
        "counter.roche_nominal_pixel_scale", 0.8, "µm/px",
        "显式光学配置的合成像素面积和等效圆直径换算",
        source="https://roche-custombiotech.co.kr/uploads/custombiotech/15_1.pdf#page=6", evidence="spec",
    ),
    "CED_EXCHANGE": _coefficient_spec("counter.carryover", 0.003, "1", "保留到下一杯的管路残液比例"),
    "KF_VOLUME": _coefficient_spec("beads.deep_well_volume", (50.0, 1000.0), "µL", "96 deep-well 工作体积",
                            source=KF_GUIDE, evidence="spec"),
    "BEAD_FILM": _coefficient_spec("beads.residual_film", 2.0, "µL", "磁棒转运附带的液膜体积"),
    "MIX_RELATIVE": _coefficient_spec("beads.mixing_relative", (0.0, 0.5, 1.0, 1.5, 0.8, 1.2), "1",
                               "Paused/Slow/Medium/Fast/Half mix/Bottom mix 的合成混匀系数"),
    "BEAD_RATES": _coefficient_spec("beads.synthetic_rates", (0.023, 0.045, 0.019), "1/s",
                             "合成示踪物的结合、洗涤液交换和洗脱速率"),
    "BEAD_Q10": _coefficient_spec("beads.synthetic_q10", 1.12, "1", "合成示踪物相对温度的速率变化"),
    "NEPH_GRID": _coefficient_spec("neph.precipitation_grid", 1.0, "s", "析出模型在全局时钟上的固定网格"),
    "SOLUBILITY": _coefficient_spec("neph.synthetic_solubility", 0.2, "nmol/µL", "合成 Compound A 的析出阈值"),
    "PRECIP_RATE": _coefficient_spec("neph.synthetic_precipitation_rate", 0.03, "1/s", "过饱和组分向固相的一级速率常数"),
    "NEPH_OPTICS": _coefficient_spec("neph.response", (2.0, 130.0, 65535.0), "RNU",
                              "激光散射背景、浓度响应系数及检测器上限"),
    "LASER_NM": _coefficient_spec("neph.laser_wavelength", 635, "nm", "固定激光波长", source=BMG_SPEC, evidence="spec"),
    "NEPH_NOISE_SD_REL": _coefficient_spec(
        "neph.noise_sd_rel", 0.002, "1", "逐孔逐周期散射读数的相对波动",
        source=BMG_SPEC + " (laser stability <0.2% deviation guides the scale; assumed log-intensity SD, not detector calibration)",
    ),
    "_BEAD_LC_CAPACITY": _coefficient_spec("beads.synthetic_capacity_lc", 40.0, "nmol/mg", "磁珠对合成色谱示踪物的容量"),
    "_BEAD_REPORTER_CAPACITY": _coefficient_spec("beads.synthetic_capacity_reporter", 80.0, "ng/mg",
                                       "磁珠对合成检测示踪物的容量"),
    "COUNT_FILL_RANGE": _coefficient_spec("counter.cup_fill_range", (270.0, 330.0), "µL", "标记超出标称进样公差的杯位",
                                   source="https://elabdoc-prod.roche.com/eLD/api/downloads/b3b9f7d3-8340-eb11-0291-005056a71a5d?countryIsoCode=DE",
                                   evidence="spec"),
    "STAIN_SIGNALS": _coefficient_spec("counter.stain_optical_density", (0.05, 0.80, 0.30), "OD",
                                "未染色、染色对象的光密度和分界阈值"),
    "PRECISION_FRAMES": _coefficient_spec(
        "counter.precision_frames", {"Minimum": 3, "Normal": 6, "Superior": 8, "Maximum": 11},
        "image", "Precision 各档拍摄的图像数", source=COUNT_QUICK_GUIDE, evidence="spec",
    ),
    "AMBIENT_C": _coefficient_spec("beads.ambient_temperature", 22.0, "°C", "不加热时的模拟运转温度"),
}


COMPOUND = "compound_A"
assert COMPOUND in analytical_devices.SMALL_MOLECULES
PRECIPITATE = shared.FORM_I
MW_MG_NMOL = shared.MATERIALS[PRECIPITATE]["mw"] * 1e-6
CELL_LABEL = "cell_bead_marker_label"
BEADS = "cell_bead_magnetic_particles"
PHASES = ("sample", "wash", "elution")


def _reset_parameters():
    global PARAMETERS
    parameters = deepcopy(dict(_COEFFICIENTS.values()))
    _refresh_parameter_exports(parameters)
    PARAMETERS = parameters | _station_evidence()


_CELL_BEAD_CARRIER_FORMATS = _labware.family_carrier_formats("cell_bead")
_LEGACY_FORMAT_DESCRIPTIONS = {
    "microplate_96": "96-well plate",
}


def _refresh_parameter_exports(parameters):
    global BEAD_CAPACITY, COUNT_PRECISION, FORMATS, MIX_SPEEDS
    exports = {symbol: parameters[name]["value"] for symbol, (name, _) in _COEFFICIENTS.items()}
    # Both capacities describe synthetic standards.
    BEAD_CAPACITY = {COMPOUND: exports.pop("_BEAD_LC_CAPACITY"),
                     sample_types.DNA: exports.pop("_BEAD_REPORTER_CAPACITY")}
    COUNT_PRECISION = exports["PRECISION_FRAMES"]
    MIX_SPEEDS = dict(zip(("Paused", "Slow", "Medium", "Fast", "Half mix", "Bottom mix"), exports["MIX_RELATIVE"]))
    FORMATS = {
        name: (
            _LEGACY_FORMAT_DESCRIPTIONS.get(name, spec.description),
            spec.rows,
            spec.columns,
            exports["KF_VOLUME"][1] if name == "kf_96_deep_well" else spec.well_capacity_ul,
            spec.well_area_mm2,
        )
        for name, spec in _CELL_BEAD_CARRIER_FORMATS.items()
    }
    globals().update(exports)


@_legacy_module
def number(description, unit, low, high, default, source, affects, *, evidence="assumption", kind="number"):
    d = _bindings()
    return d.shared.spec(kind, description, unit=unit, minimum=low, maximum=high, default=default,
                       source=source, evidence=evidence, affects=affects)


def _flow_settings():
    adc_max = _COEFFICIENTS["ADC_MAX"][1]["value"]
    return {
        "flow_rate": number("Flow Rate on the Acquisition Dashboard", "setting", 1, 11, 1,
                            BD_GUIDE, "采集体积流率与事件率", evidence="spec"),
        "sample_volume": number("Sample Volume of the simulated HTS-style loader", "µL", 2, 200, 10,
                                BD_HTS, "单孔的采集量与耗时"),
        "stopping_time": number("Stopping Time per well, zero means use Sample Volume", "s", 0, 1200, 0,
                                 BD_GUIDE, "最长采集时间", kind="integer"),
        **{f"{name}_voltage": number(f"{label} Voltage", "V", 0, 1000, 500, BD_VOLTAGE_SETUP, "通道增益、饱和及设门")
           for name, label in (("fsc", "FSC amplifier"), ("ssc", "SSC PMT"),
                               ("marker", "B530/30 PMT"), ("viability", "YG582/15 PMT"))},
        "marker_to_viability": number("Compensation, B530/30 spillover into YG582/15", "%", 0, 95, 0,
                                     BD_GUIDE, "校正串色及活性门"),
        "viability_to_marker": number("Compensation, YG582/15 spillover into B530/30", "%", 0, 95, 0,
                                     BD_GUIDE, "校正串色及标记门"),
        "fsc_threshold": number("Threshold on FSC-A", "channel", 0, adc_max, 1000, BD_GUIDE, "触发事件的最低散射"),
        "viability_gate": number("Upper YG582/15-A gate for viable events", "channel", 0, adc_max, 6000, BD_GUIDE,
                                 "活细胞门阈值"),
        "marker_gate": number("Lower B530/30-A gate among viable events", "channel", 0, adc_max, 6000, BD_GUIDE,
                             "活细胞中的阳性门阈值"),
    }


def _counter_settings():
    # The live frame counts alias PARAMETERS and can be temporarily patched in place.
    precision_frames = _COEFFICIENTS["PRECISION_FRAMES"][1]["value"]
    return {
        "dilution": number("Dilution factor of the prepared cup, 1 means undiluted. "
                           "The number multiplies reported densities and does not dispense diluent.",
                           "1", 1, 20, 1, ROCHE_GUIDE, "按预稀释因子回算浓度"),
        "precision": shared.spec("string", "Precision, the number of images evaluated per cup",
                                 enum=list(precision_frames), default="Normal", source=COUNT_QUICK_GUIDE,
                                 evidence="spec", affects="成像数量及密度的计数量化"),
    }


def _nephelometer_settings():
    return {
        "gain": number("Gain of the light-scatter detector", "gain setting", 1, 200, 100, BMG_SOLUBILITY,
                       "缩放原始散射读数", kind="integer"),
        "laser_intensity": number("Laser Intensity", "%", 1, 100, 90, BMG_SPEC, "激光功率与散射读数", kind="integer"),
        "number_of_cycles": number("Number of Cycles", "cycles", 1, 240, 5, BMG_GAIN,
                                   "记录的动力学点数", kind="integer"),
        "cycle_time": number("Cycle Time", "s", 1, 3600, 10, BMG_GAIN, "每两个读数之间的间隔", kind="integer"),
        "onset_threshold": number("Onset analysis: signal above the optical blank required to report precipitation",
                                  "RNU", 0.1, 65535.0, 5.0, "Simulator post-processing rule", "首次检出析出的散射阈值"),
    }


@_legacy_module
def step_settings():
    return _step_settings(_bindings())


def _step_settings(d):
    settings = {}
    for step in ("bind", "wash", "elute"):
        prefix = step.title()
        settings[f"{step}_mix_time"] = d.number(f"{prefix}: Mix time", "s", 1, 3600, 30, d.BINDIT,
                                               "合成磁珠与液相接触时长", kind="integer")
        settings[f"{step}_speed"] = d.shared.spec("string", f"{prefix}: Speed", enum=list(d.MIX_SPEEDS), default="Medium",
                                                 source=d.BINDIT, evidence="spec", affects="混合传质速率")
        settings[f"{step}_heating_during_mixing"] = d.shared.spec(
            "boolean", f"{prefix}: Heating during mixing", enum=[False, True], default=False,
            source=d.BINDIT, evidence="spec", affects="启用当前工位加热")
        settings[f"{step}_temperature"] = d.number(
            f"{prefix}: Temperature setpoint, used only with Heating during mixing", "°C", d.AMBIENT_C + 5, 115, 30,
            d.KF_GUIDE, "加热时的合成传质速率")
    return settings


def _station_evidence():
    # These stations declare evidence on settings. Their worklist arguments carry no evidence.
    settings_by_station = (
        ("bd_facsariaiii", _flow_settings()),
        ("cedex_hires", _counter_settings()),
        ("kingfisher_flex", _step_settings(modules[__name__])),
        ("nephelostar_plus", _nephelometer_settings()),
    )
    rows = {}
    for asset, settings in settings_by_station:
        for name, spec in settings.items():
            rows.update(shared._evidence_rows(asset, name, spec))
    return rows


def __dir__():
    """保留拆包首版的模块内省结果，新增规格 helper 供内部调用。"""
    return sorted(globals().keys() - {
        "__dir__", "_official", "_flow_settings", "_counter_settings", "_nephelometer_settings", "_station_evidence",
        "_labware", "_CELL_BEAD_CARRIER_FORMATS", "_LEGACY_FORMAT_DESCRIPTIONS",
    })


_reset_parameters()

BOUND = {analyte: f"cell_bead_bound_{index}" for index, analyte in enumerate(BEAD_CAPACITY, start=1)}
state.register(state.ComponentType(CELL_LABEL, "solute", "units", properties={"labelled_fraction": 0.0},
                                   property_bounds={"labelled_fraction": (0.0, 1.0)},
                                   description="Synthetic fluorescence label of the cell population."))
state.register(state.ComponentType(BEADS, "particulate", "mg", description="Synthetic magnetic beads."))
for analyte, bound in BOUND.items():
    free = state.component_type(analyte)
    state.register(state.ComponentType(bound, "particulate", free.unit, properties=free.properties,
                                       property_bounds=free.property_bounds,
                                       description="Synthetic bead-bound analyte."))

STATION_ERRORS = shared.STATION_ERRORS | {
    "IncompatibleLabware": "The plate format or closure does not fit the requested port.",
    "RunSetupIncomplete": "The required labware or starting liquid is missing for this run.",
}


@_legacy_module
class StationError(dc.DefinedExecutionError):
    def __init__(self, error_id, message, fix=None, job=None):
        d = _bindings()
        if error_id not in d.STATION_ERRORS:
            raise AssertionError(f"undeclared error id {error_id}")
        d.dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


@_legacy_module
def commands(verb, description):
    d = _bindings()
    return {verb: {"description": description,
                   "arguments": {"wells": d.shared.spec("records", "ordered wells to process",
                                                      min_items=1, max_items=384,
                                                      fields={"well": d.shared.spec("string", "well or cup ID")})}}}


@_legacy_module
def take(well, requested_ul):
    """Remove an aliquot from the liquid column. Attached/settled cells follow their shared draw rule."""
    d = _bindings()
    drawn_ul = min(requested_ul, well.volume_ul - well.droplet_ul)
    if drawn_ul <= 0:
        return well, d.Well(0.0, 0.0)
    fraction = drawn_ul / well.volume_ul
    keep, moved = d.state.split(well.components, fraction)
    dye = well.dye_nmol * fraction
    remaining = d.state.drained(well, volume_ul=max(well.droplet_ul, well.volume_ul - drawn_ul),
                              dye_nmol=well.dye_nmol - dye, components=keep)
    return remaining, d.Well(drawn_ul, dye, components=moved, temperature_c=well.temperature_c)


@_legacy_module
def combine(receiver, portion):
    """Merge a liquid or selectively moved particles with the contents of a receiving well."""
    d = _bindings()
    temperature = receiver.temperature_c
    if not receiver.volume_ul:
        temperature = portion.temperature_c
    elif temperature is not None and portion.temperature_c is not None:
        temperature = d.state.mix_temperature(receiver.volume_ul, temperature, portion.volume_ul, portion.temperature_c)
    return d.replace(receiver, volume_ul=receiver.volume_ul + portion.volume_ul,
                   dye_nmol=receiver.dye_nmol + portion.dye_nmol,
                   components=d.state.combine(receiver.components, portion.components), temperature_c=temperature)


@_legacy_module
def inventory(well):
    d = _bindings()
    return {"volume_ul": well.volume_ul, "dye_nmol": well.dye_nmol,
            "components": {name: {"amount": item.amount, "suspended": item.suspended,
                                  "properties": dict(item.properties)} for name, item in well.components.items()}}


@_legacy_module
def plate_positions(fmt):
    d = _bindings()
    _, rows, columns, _, _ = d.FORMATS[fmt]
    return tuple(f"{chr(65 + r)}{c}" for r in range(rows) for c in range(1, columns + 1))


@_legacy_module
class CellBeadStation(_official.CellBeadOfficialOpsMixin, shared.Station):
    PORTS = {}

    def accept(self, position, container):
        d = _bindings()
        super().accept(position, container)
        if container.format not in self.PORTS[position] or container.plate.seal != "none":
            raise d.StationError("IncompatibleLabware", f"cannot load {container.format} at {position}",
                               "load an open carrier of the port's plate format")
        self._on_official_plate_change()

    def plates(self, args):
        d = _bindings()
        plates = [self.container(port).plate for port in self.PORTS]
        positions = d.plate_positions(plates[0].format)
        well_ids = [entry["well"] for entry in args["wells"]]
        if len(well_ids) != len(set(well_ids)) or any(well not in positions for well in well_ids):
            raise d.dc.ValidationError("wells", "the worklist must name distinct positions of the loaded carrier",
                                     f"use well IDs from {positions[0]} through {positions[-1]}")
        return plates, well_ids

    @staticmethod
    def plan_events(plates, wells, events):
        return {"containers": [plate.id for plate in plates], "wells": wells, "events": events,
                "duration_s": events[-1][0], "cursor": 0, "rows": []}

    def next_event(self, now, until):
        end = super().next_event(now, until)
        if self.active is None:
            return None
        plan = self._hidden[self.active]["plan"]
        offset, _ = plan["events"][plan["cursor"]]
        time = round(self.jobs[self.active]["started_s"] + offset, 6)
        return min(end, time)

    def on_event(self, time_s):
        job_id = self.active
        job, hidden = self.jobs[job_id], self._hidden[job_id]
        if hidden["fault_s"] is not None and time_s >= hidden["fault_s"]:
            self._end(job_id, "failed", self.FAULT)
            return
        plan = hidden["plan"]
        _, event = plan["events"][plan["cursor"]]
        if event != _official._OFFICIAL_PREP_EVENT:
            self.process(job, plan, event)
        plan["cursor"] += 1
        if plan["cursor"] == len(plan["events"]):
            self._end(job_id, "completed", None)

    def finish(self, job_id, elapsed_s, error):
        if self.official_ops and self._hidden[job_id]["plan"].get("official_prep"):
            return self._finish_official_prep(job_id, elapsed_s, error)
        return {"rows": self._hidden[job_id]["plan"]["rows"]} if not error else None

    def _lineage_consume(self, job, plate, well_id, before, drawn_ul, set_volume_ul=None):
        """Sample the instrument drew and read: consume (no new node); it ends in the instrument and its waste."""
        d = _bindings()
        log = d.lineage.active(self.cell)
        if log is None or drawn_ul <= 0:
            return
        sample = d.lineage.held(log, plate.id, well_id, before, time_s=job["started_s"])
        plate.wells[well_id] = d.lineage.tag(plate.wells[well_id], sample)
        log.record("consume", instrument=self.device_id, time_s=job["started_s"], inputs=[(sample, drawn_ul)],
                   loss_ul=drawn_ul, params=self._lineage_params(job, well=well_id, to="instrument"),
                   set_volume_ul=set_volume_ul)


WELL_FIELDS = {"rows": "one record per well, in worklist order", "rows[].well": "well or cup ID"}


@_legacy_module
def populated(well):
    d = _bindings()
    return well if well is not None else d.Well(0.0, 0.0)


@_legacy_module
def require_liquid(available, minimum, *, defer=False):
    if defer:
        return available > 0 and available >= minimum
    d = _bindings()
    if available <= 0 or available < minimum:
        raise d.StationError("InsufficientSample", "A selected well or cup does not have enough liquid.",
                           "load a prepared carrier with enough sample")
    return True


@_legacy_module
def concentrations(aliquot):
    d = _bindings()
    counts = [aliquot.amount(name) for name in d.sample_types.CELL_TYPES]
    live = sum(count * aliquot.property(name, "viability")
               for name, count in zip(d.sample_types.CELL_TYPES, counts) if count)
    return sum(counts), live


@_legacy_module
def flow_bins(aliquot, settings):
    d = _bindings()
    count, live = d.concentrations(aliquot)
    if not count:
        return []
    label = aliquot.property(d.CELL_LABEL, "labelled_fraction") if aliquot.amount(d.CELL_LABEL) else 0.0
    fsc, ssc, dark, bright = d.FLOW_SIGNAL
    gains = {name: (settings[f"{name}_voltage"] / d.PMT_REF_V) ** exponent
             for name, exponent in (("fsc", d.FSC_EXP), ("ssc", d.PMT_EXP), ("marker", d.PMT_EXP), ("viability", d.PMT_EXP))}
    xy, yx = d.SPILLOVER
    subtract_xy, subtract_yx = (settings["marker_to_viability"] / 100, settings["viability_to_marker"] / 100)
    denominator = 1 - subtract_xy * subtract_yx
    bins = []
    # Cumulative rounding keeps the integer events conserved across the four populations.
    cumulative = previous = 0
    for viable, population in ((True, live), (False, count - live)):
        forward = d.adc(fsc * gains["fsc"] * (1.0 if viable else 0.72))
        side = d.adc(ssc * gains["ssc"] * (1.0 if viable else 1.35))
        for positive, n in ((False, population * (1 - label)), (True, population * label)):
            cumulative += n
            rounded = d.floor(cumulative + 1e-9)
            events, previous = rounded - previous, rounded
            if events == 0 or forward < settings["fsc_threshold"]:
                continue
            marker = bright if positive else dark
            viability = dark if viable else bright
            raw_x = d.adc((marker + yx * viability) * gains["marker"])
            raw_y = d.adc((viability + xy * marker) * gains["viability"])
            bins.append({"events": events, "fsc_a": forward, "ssc_a": side,
                         "b530_30_a": raw_x, "yg582_15_a": raw_y,
                         "b530_30_compensated_a": (raw_x - subtract_yx * raw_y) / denominator,
                         "yg582_15_compensated_a": (raw_y - subtract_xy * raw_x) / denominator})
    return bins


@_legacy_module
def adc(signal):
    d = _bindings()
    return min(d.ADC_MAX, round(signal))


@_legacy_module
def counter_images(well_id, source, aliquot, measurement, settings, *, pixel_um=None, draw_count=None):
    d = _bindings()
    if pixel_um is None:
        pixel_um = d.PIXEL_UM
    imaged = min(measurement.volume_ul, d.IMAGE_VOLUME * d.PRECISION_FRAMES[settings["precision"]])
    cells, viable = d.concentrations(measurement)
    dark, stained, threshold = d.STAIN_SIGNALS
    images = []
    n_frames = d.PRECISION_FRAMES[settings["precision"]]
    for frame in range(1, n_frames + 1):
        objects = []
        for n, diameter, od in zip((viable, cells - viable), d.CELL_DIAMETERS, (dark, stained)):
            if not measurement.volume_ul:
                continue
            expected = (n * imaged / measurement.volume_ul) / n_frames
            if draw_count is None:
                count = round(expected * frame) - round(expected * (frame - 1))
            else:
                count = draw_count(expected)
            if count and d.DIAMETER_RANGE[0] <= diameter <= d.DIAMETER_RANGE[1]:
                objects.append({"count": count, "area_px2": d.pi * (diameter / (2 * pixel_um)) ** 2, "stain_od": od})
        images.append({"objects": objects})
    groups = [group for image in images for group in image["objects"]]
    total = sum(group["count"] for group in groups)
    unstained = sum(group["count"] for group in groups if group["stain_od"] < threshold)
    raw_density = total * 1000 / imaged if imaged else None
    dilution = settings["dilution"]
    status = "ok"
    if not d.COUNT_FILL_RANGE[0] <= source.volume_ul - source.droplet_ul <= d.COUNT_FILL_RANGE[1]:
        status = "fill_warning"
    elif raw_density is not None and not d.COUNT_RANGE[0] <= raw_density <= d.COUNT_RANGE[1]:
        status = "density_out_of_range"
    quantifiable = raw_density is not None and (draw_count is None or raw_density >= d.COUNT_RANGE[0])
    return {"well": well_id, "sampled_ul": aliquot.volume_ul, "status": status, "imaged_ul": imaged, "images": images,
            "total_cells_ml": raw_density * dilution if quantifiable else None,
            "viable_cells_ml": unstained * 1000 * dilution / imaged if quantifiable else None,
            "viable_fraction": unstained / total if total else None,
            "mean_diameter_um": (sum(group["count"] * 2 * pixel_um * d.sqrt(group["area_px2"] / d.pi)
                                     for group in groups) / total if total else None)}


@_legacy_module
def convert(well, source_name, target_name, amount):
    d = _bindings()
    if amount <= 0:
        return well
    item = d.replace(well.components[source_name], amount=amount)
    remaining = d.state.subtract(well.components, {source_name: item})
    return d.replace(well, components=d.state.combine(remaining, {target_name: item}))


@_legacy_module
def bind(well, efficiency):
    d = _bindings()
    demand = sum(well.amount(name) / capacity for name, capacity in d.BEAD_CAPACITY.items())
    if not demand:
        return well
    occupied = sum(well.amount(d.BOUND[name]) / capacity for name, capacity in d.BEAD_CAPACITY.items())
    free_capacity = max(0.0, well.amount(d.BEADS) - occupied)
    uptake = efficiency * min(1.0, free_capacity / demand)
    for name, bound in d.BOUND.items():
        well = d.convert(well, name, bound, well.amount(name) * uptake)
    return well


@_legacy_module
def rna_silica(well, exchange, buffer_hold=None):
    """RNA plan R2 (opt-in): nucleic acids of the RNA chain bind the beads in chaotrope or ethanol, a small
    share desorbs in each wash and most is released in a low-salt elution buffer (rna_workflow.silica_step).
    Wells without those components are returned unchanged. The single wash plate and the absence of a dry
    step are the layout of this station; wash ethanol in the bead film is carried into the eluate."""
    d = _bindings()
    if not d.rna.on_silica(well):
        return well
    return d.rna.SILICA_STEP.apply(well, exchange=exchange, capacity_ng=d.rna.bead_capacity_ng(well.amount(d.BEADS)),
                                 buffer_hold=buffer_hold)


@_legacy_module
def detach_particles(well):
    d = _bindings()
    particles = {name: well.components[name] for name in d.PARTICLES if name in well.components}
    return d.replace(well, components=d.state.subtract(well.components, particles)), d.Well(0.0, 0.0, components=particles)


@_legacy_module
def transport(well, receiver, film_ul):
    d = _bindings()
    matrix, particles = d.detach_particles(well)
    if not particles.components:
        return well, receiver
    headroom = d.KF_VOLUME[1] - receiver.volume_ul
    remaining, film = d.take(matrix, min(film_ul, headroom))
    return remaining, d.combine(d.combine(receiver, particles), film)


@_legacy_module
def release(well, efficiency):
    d = _bindings()
    for name, bound in d.BOUND.items():
        well = d.convert(well, bound, name, well.amount(bound) * efficiency)
    return well


ANALYTE_COMPONENTS = (*BOUND, *BOUND.values())
# Everything the magnet head collects: the beads, the synthetic bound analytes and (RNA plan R2) nucleic acids
# of the RNA chain bound to the beads.
PARTICLES = (BEADS, *BOUND.values(), *rna.ON_SILICA.values())
BEAD_BINDING = state.Operation("synthetic_bead_binding", bind, reads=(BEADS, *ANALYTE_COMPONENTS),
                               changes=ANALYTE_COMPONENTS)
BEAD_RELEASE = state.Operation("synthetic_bead_release", release, reads=ANALYTE_COMPONENTS,
                               changes=ANALYTE_COMPONENTS)


@_legacy_module
def precipitate(well, fraction):
    d = _bindings()
    excess = max(0.0, well.amount(d.COMPOUND) - d.SOLUBILITY * well.volume_ul)
    amount = excess * fraction
    if not amount:
        return well
    well = d.state.with_amount(well, d.COMPOUND, well.amount(d.COMPOUND) - amount)
    return d.state.with_amount(well, d.PRECIPITATE, well.amount(d.PRECIPITATE) + amount * d.MW_MG_NMOL)


PRECIPITATION = state.Operation("synthetic_precipitation", precipitate, reads=(state.LIQUID, COMPOUND, PRECIPITATE),
                                changes=(COMPOUND, PRECIPITATE))
