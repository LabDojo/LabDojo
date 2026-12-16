"""Behavior models for plate-handling devices driven by a caller-supplied simulation clock.

Wells and plates are duck-typed. A well is an immutable dataclass with ``volume_ul`` (all
liquid in the well), ``dye_nmol`` (all dye in the well), ``inhomogeneity`` (0 to 1) and
``droplet_ul`` (the part of ``volume_ul`` on the walls or under the film, outside the column).
Droplets hold dye at the well's mean concentration ``dye_nmol / volume_ul``, so moving liquid
between column and droplets leaves ``volume_ul`` and ``dye_nmol`` unchanged. This matches the
reader in ``absorbance_reader.py``, which measures only the column. Other components of a well
(``components``, see sample_state.py) stay with evaporation and leave or arrive at the mean
composition when liquid splashes, crosses to a neighbour or leaves with droplets. A plate has ``wells`` (name to well),
``well_area_mm2``, ``well_capacity_ul`` and ``seal`` ("none", "sealed" or "leaky"). "leaky" is
simulation truth; public views report it as "sealed".

Devices never advance a global clock. Commands take the caller's time ``now_s``; a job records
its start and expected finish, and ``advance_to(now_s)`` completes it once due. Devices that
hold the plate in a controlled chamber (incubated_shaker, plate_incubator) apply evaporation
for the job. Otherwise the caller applies bench evaporation with ``evaporate()``.

Integrated clock (opt-in, sample_clock.py). A workcell in that mode sets ``device.clock``. The device
then reports the conditions of its seated plate (``plate_conditions``: chamber temperature and humidity,
shaking acceleration, culture) and leaves the time-dependent processes (evaporation, mixing decay while
shaking, culture) to the clock, which integrates them on its fixed grid. Before a job starts or finishes
the device advances the clock to that time, so job effects (splash, droplets, seal, spin) act on the
integrated state. Without a clock every device behaves exactly as before.

Time model 2 (stage M4, ``clock.model == 2``). Droplets thrown under a film while shaking form on the clock's
mixing grid (shake_step), so a split sealed shake equals one shake; splash and cross-talk of an open plate stay a
job effect, as in time model 1. The incubated shaker keeps a chamber state: a job sets the chamber target and the
chamber ramps towards it at the fixed default rate (M4_PARAMETERS); jobs that follow without a pause continue from
the chamber's temperature, an idle chamber is at room temperature as in time model 1. Parameters in M4_PARAMETERS.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace, FrozenInstanceError
from math import ceil, exp, expm1, isfinite, pi, sqrt
from pathlib import Path
from random import Random
import re
import tomllib

from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.absorbance_reader import Well


from labdojo.paths import ROOT
SEALS = ("none", "sealed", "leaky")
WELL_NAME = re.compile(r"([A-H])([1-9]|1[0-2])")
WELL_FIELDS = ("volume_ul", "dye_nmol", "inhomogeneity", "droplet_ul")

# Evidence grades and their project labels.
GRADES = {"spec": "规格", "measured": "测量", "fitted": "拟合", "assumed": "假设"}


@dataclass(frozen=True)
class Param:
    value: float
    unit: str
    grade: str
    source: str


_EVAP_REF = "Survey 05 §2.7 and §5.7: Gigante, Knaide, Bradshaw (GEN), Artel VMS, open 384-well Greiner 781201, ~50 µL water"
_MAGNUS = "Magnus fit to measured saturation vapour pressure (Alduchov and Eskridge 1996); not in the project survey"
_IKA = "IKA KS 4000 i control simulation settings"
_C170I = "Eppendorf CellXpert C170i simulation settings"
_C5910 = "Eppendorf 5910 Ri simulation settings"
_A4S = "Azenta automated roll heat sealer (formerly a4S) simulation settings"
_IKA_MANUAL = ("IKA KS 4000 i control / KS 4000 ic control operating instructions 37 296 00a (2008), Technical data, "
               "p. 30")
_C5910_MANUAL = ("Eppendorf Centrifuge 5910 Ri operating manual, §14.2.2 Swing-bucket rotor S-4×750 with 4 plate "
                 "buckets, pp. 108 to 109")

PARAMETERS = {
    "plate_washer.buffer_temperature_c": Param(22.0, "°C", "assumed",
        "Synthetic wash buffer equilibrated at room temperature, configurable per washer instance"),
    "rgb_imager.seconds_per_capture": Param(3.0, "s", "assumed", "Synthetic single-well exposure time"),
    "rgb_imager.white_level": Param(240, "DN", "assumed", "Synthetic background brightness in 8-bit RGB"),
    "rgb_imager.noise_dn": Param(2, "DN", "assumed", "Uniform integer noise amplitude per RGB channel"),
    "rgb_imager.red_sensitivity": Param(0.08, "1", "assumed", "Synthetic red sensitivity relative to 450 nm OD"),
    "rgb_imager.green_sensitivity": Param(0.35, "1", "assumed", "Synthetic green sensitivity relative to 450 nm OD"),
    "cell_imager.seconds_per_capture": Param(4.0, "s/well", "assumed", "Synthetic field acquisition time per well"),
    "cell_imager.field_fraction": Param(0.08, "1", "assumed", "Fraction of the well covered by one field"),
    "cell_imager.background_count": Param(30.0, "cells/well", "assumed", "Well-equivalent false detections in a blank"),
    "cell_imager.background_coverage": Param(0.015, "1", "assumed", "Coverage assigned to a blank image"),
    "cell_imager.coverage_scale_cells": Param(18_000.0, "cells/well", "assumed", "E-folding count of uncovered area"),
    "cell_imager.count_limit": Param(48_000, "cells/well", "assumed", "Apparent count ceiling due to overlapping objects"),
    "cell_imager.coverage_decimals": Param(3, "decimals", "assumed", "Displayed confluence precision"),
    # Evaporation, shared by evaporate() and the chamber devices.
    "evaporation.ref_loss_fraction": Param(0.148, "1", "measured", f"{_EVAP_REF}: mean loss over 8 h, open"),
    "evaporation.ref_duration_h": Param(8.0, "h", "measured", _EVAP_REF),
    "evaporation.ref_volume_ul": Param(50.0, "µL", "measured", _EVAP_REF),
    "evaporation.ref_well_area_mm2": Param(12.8, "mm²", "fitted", "Survey 05 §3.1: 384-well plate, 50 µL gives 0.39 cm path (BD Falcon geometry), so 50 / 3.9 mm; not the Greiner plate"),
    "evaporation.ref_temperature_c": Param(22.0, "°C", "assumed", "Room conditions of the reference data were not reported"),
    "evaporation.ref_relative_humidity": Param(0.45, "1", "assumed", "Room conditions of the reference data were not reported"),
    "evaporation.edge_factor": Param(1.15, "1", "fitted", "Survey 05 §5.7: edge wells lose at least 2 percentage points more than centre wells"),
    "evaporation.leaky_factor": Param(0.28, "1", "assumed", "No data for a defective seal; borrows the lidded/open ratio 4.2% / 14.8% (Survey 05 §2.7)"),
    "evaporation.lidded_factor": Param(0.2838, "1", "fitted", f"{_EVAP_REF}: lidded/open evaporation ratio 4.2% / 14.8% = 0.2838 (Survey 05 §2.7); active when plate.lidded is True and seal == 'none'"),
    "evaporation.sealed_factor": Param(0.002, "1", "assumed", "Intact heat seal treated as nearly vapour tight"),
    "evaporation.noise_cv": Param(0.05, "1", "assumed", "Well-to-well scatter of evaporation"),
    "evaporation.magnus_a_hpa": Param(6.1094, "hPa", "measured", _MAGNUS),
    "evaporation.magnus_b": Param(17.625, "1", "measured", _MAGNUS),
    "evaporation.magnus_c_c": Param(243.04, "°C", "measured", _MAGNUS),
    # Orbital liquid motion, shared by both shakers.
    "mixing.tau_ref_s": Param(30.0, "s", "assumed", "Mixing time constant at the reference orbital acceleration"),
    "mixing.accel_ref_m_s2": Param(10.0, "m/s²", "assumed", "Reference orbital acceleration for mixing"),
    "mixing.tau_exponent": Param(1.0, "1", "assumed", "tau = tau_ref * (a_ref / a) ** n"),
    "splash.accel_ref_m_s2": Param(20.0, "m/s²", "assumed", "Splash onset acceleration at the reference fill fraction"),
    "splash.fill_ref": Param(0.5, "1", "assumed", "Reference fill fraction; onset scales with the free height (1 - fill)"),
    "splash.loss_fraction_max": Param(0.03, "1", "assumed", "Largest fraction of a well lost per shake once splashing"),
    "splash.crosstalk_fraction": Param(0.004, "1", "assumed", "Fraction of a splashing well moved into each orthogonal neighbour"),
    "splash.onset_tau_s": Param(30.0, "s", "assumed", "Time scale over which splash losses accumulate"),
    "film.droplet_fraction_max": Param(0.02, "1", "assumed", "Largest fraction thrown onto the underside of a seal"),
    "film.droplet_tau_s": Param(120.0, "s", "assumed", "Time scale for droplets to collect under a seal"),
    "film.droplet_accel_ref_m_s2": Param(10.0, "m/s²", "assumed", "Acceleration at which droplet formation saturates"),
    "fault.fraction_of_duration": Param(0.5, "1", "assumed", "Injected mid-run faults stop the job at this fraction of its duration"),
    # plate_shaker (generic model).
    "plate_shaker.min_speed_rpm": Param(200, "rpm", "assumed", "Synthetic default of the original catalog entry"),
    "plate_shaker.max_speed_rpm": Param(1200, "rpm", "assumed", "Synthetic default of the original catalog entry"),
    "plate_shaker.orbit_diameter_mm": Param(2.0, "mm", "assumed", "Generic microplate shaker orbit"),
    # incubated_shaker (IKA KS 4000 i control).
    "incubated_shaker.min_speed_rpm": Param(10, "rpm", "spec", f"{_IKA}: shaking.set_speed 10 to 500 rpm"),
    "incubated_shaker.max_speed_rpm": Param(500, "rpm", "spec", f"{_IKA}: shaking.set_speed 10 to 500 rpm"),
    "incubated_shaker.min_temperature_c": Param(20.0, "°C", "spec", f"{_IKA}: thermal.set_temperature 293.15 to 353.15 K"),
    "incubated_shaker.max_temperature_c": Param(80.0, "°C", "spec", f"{_IKA}: thermal.set_temperature 293.15 to 353.15 K"),
    "incubated_shaker.min_duration_s": Param(60, "s", "spec", f"{_IKA}: timer.configure 60 to 3596400 s"),
    "incubated_shaker.max_duration_s": Param(3596400, "s", "spec", f"{_IKA}: timer.configure 60 to 3596400 s"),
    "incubated_shaker.orbit_diameter_mm": Param(20.0, "mm", "spec", f"{_IKA}: 20 mm orbit"),
    "incubated_shaker.min_above_ambient_c": Param(5.0, "°C", "spec", f"{_IKA_MANUAL}: heating temperature range RT +5 to 80 °C; the i control has no cooler (only the ic variant has one)"),
    "incubated_shaker.ambient_temperature_c": Param(22.0, "°C", "assumed", "Room air entering the chamber; heater only, no cooling coil in the contract"),
    "incubated_shaker.ambient_relative_humidity": Param(0.45, "1", "assumed", "Room air entering the chamber"),
    # plate_incubator (Eppendorf CellXpert C170i).
    "plate_incubator.min_temperature_c": Param(22.0, "°C", "spec", f"{_C170I}: temperature.set 295.15 to 323.15 K"),
    "plate_incubator.max_temperature_c": Param(50.0, "°C", "spec", f"{_C170I}: temperature.set 295.15 to 323.15 K"),
    "plate_incubator.min_above_ambient_c": Param(4.0, "°C", "spec", f"{_C170I}: control needs at least ambient + 4 °C (manual §5.2.1)"),
    "plate_incubator.relative_humidity": Param(0.925, "1", "assumed", f"{_C170I}: 92.5 ± 2.5% RH at 37 °C (manual §13.4.4); used at every setpoint"),
    "plate_incubator.ambient_temperature_c": Param(22.0, "°C", "assumed", "Room temperature"),
    # centrifuge (Eppendorf 5910 Ri).
    "centrifuge.min_speed_rpm": Param(100, "rpm", "spec", f"{_C5910}: set_method 10.47 to 1466 rad/s"),
    "centrifuge.max_speed_rpm": Param(14000, "rpm", "spec", f"{_C5910}: set_method 10.47 to 1466 rad/s"),
    "centrifuge.min_duration_s": Param(10, "s", "spec", f"{_C5910}: set_method 10 to 359940 s"),
    "centrifuge.max_duration_s": Param(359940, "s", "spec", f"{_C5910}: set_method 10 to 359940 s"),
    "centrifuge.max_rcf_g": Param(22132, "g", "spec", f"{_C5910}: 22132 × g with a fixed-angle rotor, not a plate rotor"),
    "centrifuge.plate_rotor_radius_mm": Param(161.0, "mm", "spec", f"{_C5910_MANUAL}: microplate 96/384 wells, flat bottom, radius 16.1 cm (3976 × g at 4700 rpm, 120 V and 220 to 240 V)"),
    "centrifuge.plate_rotor_max_rcf_g": Param(3000.0, "g", "assumed", f"Task cap below the 3976 × g of the S-4×750 plate bucket ({_C5910_MANUAL})"),
    "centrifuge.droplet_recovery_g_s": Param(1000.0, "g·s", "assumed", "RCF times run time that returns every droplet to the column"),
    # plate_sealer (Azenta a4S).
    "plate_sealer.min_temperature_c": Param(100.0, "°C", "spec", f"{_A4S}: 100 to 195 °C"),
    "plate_sealer.max_temperature_c": Param(195.0, "°C", "spec", f"{_A4S}: 100 to 195 °C"),
    "plate_sealer.min_time_s": Param(0.1, "s", "spec", f"{_A4S}: press time 0.1 to 10 s"),
    "plate_sealer.max_time_s": Param(10.0, "s", "spec", f"{_A4S}: press time 0.1 to 10 s"),
    "plate_sealer.recommended_min_temperature_c": Param(160.0, "°C", "assumed", "No seal-quality data; the contract does not predict leaks"),
    "plate_sealer.recommended_min_time_s": Param(1.5, "s", "assumed", "No seal-quality data; the contract does not predict leaks"),
    "plate_sealer.handling_time_s": Param(8.0, "s", "assumed", "Carrier travel and film cut per cycle"),
    # plate_peeler (generic model).
    "plate_peeler.peel_time_s": Param(6.0, "s", "assumed", "Generic peeler cycle. Fixed in the task versions with vendor_plate_devices: the Azenta XPeel parameter set (begin peel position, speed) and adhere time are not settings there, since the manual (440140 Rev. AJ §5) gives only qualitative tuning advice and no data on their effect on the peel"),
}

# Constants written inline in the functions below, in the convention of liquid_model.PARAMETERS
# (evidence: spec, measured, fitted, assumption). Documentation only; device_defaults() and the
# validators read PARAMETERS above. parameter_registry.py --check compares each entry with the code.
INLINE_PARAMETERS = {
    "evaporation.edge_fraction_384": {
        "value": 76 / 384, "unit": "1", "evidence": "spec",
        "source": "ANSI/SLAS 384-well format, 16 x 24 wells, 76 on the edge; converts the Artel plate mean to a centre-well flux",
    },
    "splash.min_free_fraction": {
        "value": 0.02, "unit": "1", "evidence": "assumption",
        "source": "floor on the free height (1 - fill) so a full well keeps a finite splash threshold",
    },
    "splash.scatter": {
        "range": (0.5, 1.5), "unit": "1", "evidence": "assumption",
        "source": "uniform per-well multiplier on splash loss and on each cross-talk transfer; no data",
    },
    "film.droplet_scatter": {
        "range": (0.8, 1.2), "unit": "1", "evidence": "assumption",
        "source": "uniform per-well multiplier on droplets thrown under a seal; no data",
    },
    "centrifuge.standard_gravity_m_s2": {
        "value": 9.80665, "unit": "m/s^2", "evidence": "spec",
        "source": "standard gravity (3rd CGPM, 1901), RCF = r * omega^2 / g",
    },
    "centrifuge.earlier_plate_rotor_radius_mm": {
        "value": 180.0, "unit": "mm", "evidence": "assumption",
        "source": ("plate-rotor radius assumed before the vendor check (the contract gave none); only the task "
                   "versions recorded with it use it (use_earlier_device_rules), so their runs replay exactly"),
    },
}

# Task versions recorded before the vendor check of the plate devices (task_versions.VERSION_FIELDS, spec field
# vendor_plate_devices) keep the rules they ran with: the assumed 180 mm plate rotor, and heated-shaker setpoints
# from min_temperature_c with the chamber held at room temperature below it.
EARLIER_PLATE_ROTOR_RADIUS_MM = INLINE_PARAMETERS["centrifuge.earlier_plate_rotor_radius_mm"]["value"]

# Opt-in official_ops parameters for Stage 3A-4b plate devices (separate table keeps default device_defaults unchanged).
OFFICIAL_OPS_PARAMETERS = {
    "plate_sealer.ambient_temperature_c": {
        "value": 22.0, "unit": "°C", "evidence": "assumption",
        "source": f"{_A4S}: starting room-temperature platen state before preheat_platen in official_ops mode",
        "affects": "热封仪未预热时的初始压板温度",
    },
    "plate_sealer.platen_ramp_rate_c_s": {
        "value": 1.5, "unit": "°C/s", "evidence": "assumption",
        "source": f"{_A4S}: heated platen warmup ramp rate from ambient to 160-195 °C setpoint in official_ops mode",
        "affects": "热封仪压板预热升温速率与半程取消结算温度",
    },
    "plate_sealer.default_foil_seals": {
        "value": 50, "unit": "seal", "evidence": "assumption",
        "source": f"{_A4S}: default foil roll seal budget per official_ops session for roll exhaustion tracking",
        "affects": "热封卷膜初始可用封膜次数",
    },
    "plate_peeler.default_tape_peels": {
        "value": 50, "unit": "peel", "evidence": "assumption",
        "source": "Azenta XPeel manual 440140 Rev. AJ: default adhesive peel tape roll count per official_ops session",
        "affects": "撕膜机胶带卷初始可用撕膜次数",
    },
    "rgb_imager.white_balance_duration_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption",
        "source": "Synthetic brightfield 8x8 RGB optical dye imager: full white-balance calibration duration in official_ops mode",
        "affects": "RGB 光学成像仪白平衡校准的完整耗时与半程取消结算阈值",
    },
    "rgb_imager.default_white_level_offset_dn": {
        "value": -28.0, "unit": "DN", "evidence": "assumption",
        "source": "Synthetic brightfield 8x8 RGB optical dye imager: uncalibrated channel white-level shift applied until white balance completes in official_ops mode",
        "affects": "未做白平衡校准时 RGB 像素亮度的系统偏置（隐藏）",
    },
    "rgb_imager.defocus_blend": {
        "value": 0.78, "unit": "1", "evidence": "assumption",
        "source": "Synthetic brightfield 8x8 RGB optical dye imager: spatial low-pass averaging fraction applied when imaging without autofocus_plate in official_ops mode",
        "affects": "未自动对焦时 8x8 图像的空间模糊权重，压低未混匀孔的左右对比度",
    },
}


def _op(name):
    return OFFICIAL_OPS_PARAMETERS[name]["value"]


class OfficialOpsError(ValueError):
    """Opt-in official_ops refusal carrying a SiLA-style error_id while remaining a ValueError subclass."""

    def __init__(self, error_id, message, fix=None):
        super().__init__(message)
        self.error_id = error_id
        self.fix = fix
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}


# Time model 2 (stage M4). Separate block in the liquid_model.PARAMETERS convention; parameter_registry.py reads it.
_GBO = ("Greiner Bio-One Forum No. 6 (2007), Sealers: water in 96-well PP plates at 60 C for 20 h lost under 2% with "
        "AMPLIseal and VIEWseal, about 5.5% and 7.5% with EASYseal and SILVERseal")
M4_PARAMETERS = {
    "incubated_shaker.ramp_rate_c_min": {
        "value": 1.0, "unit": "°C/min", "evidence": "assumption",
        "source": ("fixed chamber ramp under time model 2, equal to the default of the ramp_rate setting "
                   "(instrument_assets.toml), which stays recorded only; the CHEM-009 contract (IKA KS 4000 i control) "
                   "gives no heating rate. Calibratable: log a probe after a setpoint step"),
        "affects": "时间模型 2 中加热摇床箱体向设定值升降温的速率；板孔随后按一阶滞后跟随",
    },
    "incubated_shaker.idle_chamber": {
        "value": "room temperature once idle time passes", "unit": "-", "evidence": "assumption",
        "source": ("as time model 1: an idle chamber is at room temperature; a job that starts when the previous one "
                   "ends continues from the chamber temperature (no pause, no cooling). Idle hold of the setpoint is "
                   "left out: no task has a pause the reward could see"),
        "affects": "时间模型 2 中前后紧接的振荡作业延续腔室温度；有空闲时腔室回到室温",
    },
    "seal.sealed_factor_bound": {
        "value": 0.01, "unit": "1", "evidence": "measured",
        "source": (f"{_GBO}. An open well at 60 C loses its whole content in 20 h at the reference flux, so a good "
                   "film keeps the evaporation factor at or below about 0.01; bounds the film-lot draws of theta.py"),
        "affects": "完好封膜的蒸发因子上限（theta 耗材层封膜批次的分布依据）",
    },
}


def _p(name):
    return PARAMETERS[name].value


def _m4(name):
    return M4_PARAMETERS[name]["value"]


def device_defaults(key):
    prefix = f"{key}."
    return {name[len(prefix):]: param.value for name, param in PARAMETERS.items() if name.startswith(prefix)}


def public_seal(seal):
    """Map simulation truth to what an operator can see."""
    return "none" if seal == "none" else "sealed"


def _finite(value, name, *, minimum=None, maximum=None):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        raise ValueError(f"{name}={value} is outside [{minimum}, {maximum}]")
    return float(value)


def _set_seal(plate, seal):
    try:
        plate.seal = seal
    except FrozenInstanceError:
        # Frozen plate classes still carry the seal as mutable workcell state.
        object.__setattr__(plate, "seal", seal)


def set_plate_lidded(plate, lidded: bool) -> None:
    """Update mutable lid state on a Plate (including frozen Plate instances)."""
    if type(lidded) is not bool:
        raise ValueError("lidded must be a bool")
    if lidded:
        try:
            plate.lidded = True
        except FrozenInstanceError:
            object.__setattr__(plate, "lidded", True)
    else:
        if "lidded" in getattr(plate, "__dict__", {}):
            try:
                delattr(plate, "lidded")
            except FrozenInstanceError:
                object.__delattr__(plate, "lidded")
        elif getattr(plate, "lidded", False):
            try:
                plate.lidded = False
            except FrozenInstanceError:
                object.__setattr__(plate, "lidded", False)


def _total_liquid(well):
    return well.volume_ul


def _column(well):
    return well.volume_ul - getattr(well, "droplet_ul", 0.0)


def _mean_concentration(well):
    total = _total_liquid(well)
    return well.dye_nmol / total if total > 0 else 0.0


def is_edge_well(name):
    match = WELL_NAME.fullmatch(name)
    if not match:
        raise ValueError(f"Not a 96-well position: {name}")
    return match[1] in "AH" or match[2] in ("1", "12")


def _neighbours(name):
    match = WELL_NAME.fullmatch(name)
    row, column = ord(match[1]), int(match[2])
    for r, c in ((row - 1, column), (row + 1, column), (row, column - 1), (row, column + 1)):
        if ord("A") <= r <= ord("H") and 1 <= c <= 12:
            yield f"{chr(r)}{c}"


# Evaporation

def saturation_vapor_pressure_hpa(temperature_c):
    a, b, c = _p("evaporation.magnus_a_hpa"), _p("evaporation.magnus_b"), _p("evaporation.magnus_c_c")
    return a * exp(b * temperature_c / (temperature_c + c))


def _reference_flux_mm_s():
    """Open centre-well flux (µL per mm² per s) at the reference conditions."""
    edge_fraction_384 = (2 * 24 + 2 * 16 - 4) / 384
    loss_ul = _p("evaporation.ref_loss_fraction") * _p("evaporation.ref_volume_ul")
    plate_mean_factor = 1 + edge_fraction_384 * (_p("evaporation.edge_factor") - 1)
    return loss_ul / (_p("evaporation.ref_duration_h") * 3600) / _p("evaporation.ref_well_area_mm2") / plate_mean_factor


def evaporation_flux_mm_s(temperature_c, relative_humidity):
    """Open centre-well flux scaled by the vapour-pressure deficit e_s(T) (1 - RH)."""
    deficit = saturation_vapor_pressure_hpa(temperature_c) * (1 - relative_humidity)
    reference = saturation_vapor_pressure_hpa(_p("evaporation.ref_temperature_c")) * (1 - _p("evaporation.ref_relative_humidity"))
    return _reference_flux_mm_s() * deficit / reference


def evaporation_flux_from_deficit_mm_s(deficit_hpa):
    """Time model 2: open centre-well flux for a vapour-pressure difference surface - air (zero below 0)."""
    if deficit_hpa <= 0:
        return 0.0
    reference = saturation_vapor_pressure_hpa(_p("evaporation.ref_temperature_c")) * (1 - _p("evaporation.ref_relative_humidity"))
    return _reference_flux_mm_s() * deficit_hpa / reference


def evaporate(plate, seconds, *, temperature_c, relative_humidity, rng=None):
    """Remove water from each liquid column; dye stays. Returns the volume lost per well.

    Droplets are not evaporated. With ``rng`` each well gets seeded multiplicative scatter.
    """
    seconds = _finite(seconds, "seconds", minimum=0)
    temperature_c = _finite(temperature_c, "temperature_c", minimum=-20, maximum=100)
    relative_humidity = _finite(relative_humidity, "relative_humidity", minimum=0, maximum=1)
    seal = getattr(plate, "seal", "none")
    if seal not in SEALS:
        raise ValueError(f"Unknown seal state: {seal}")
    if seal == "none":
        seal_factor = _p("evaporation.lidded_factor") if getattr(plate, "lidded", False) else 1.0
    else:
        seal_factor = {"leaky": _p("evaporation.leaky_factor"), "sealed": _p("evaporation.sealed_factor")}[seal]
    depth_mm = evaporation_flux_mm_s(temperature_c, relative_humidity) * seconds * seal_factor
    for name in plate.wells:
        is_edge_well(name)
    lost = {}
    for name in sorted(plate.wells):
        well = plate.wells[name]
        if _column(well) <= 0:
            continue
        loss = depth_mm * plate.well_area_mm2 * (_p("evaporation.edge_factor") if is_edge_well(name) else 1.0)
        if rng is not None:
            loss *= max(0.0, rng.gauss(1.0, _p("evaporation.noise_cv")))
        loss = min(loss, _column(well))
        if loss > 0:
            plate.wells[name] = replace(well, volume_ul=well.volume_ul - loss)
            lost[name] = loss
    return lost


# Shaking

def orbital_acceleration_m_s2(speed_rpm, orbit_diameter_mm):
    omega = 2 * pi * speed_rpm / 60
    return orbit_diameter_mm / 2000 * omega ** 2


def mixing_time_constant_s(acceleration_m_s2):
    ratio = _p("mixing.accel_ref_m_s2") / acceleration_m_s2
    return _p("mixing.tau_ref_s") * ratio ** _p("mixing.tau_exponent")


def mix_spatial_contrasts(well, decay, floor=0.0):
    """Relax axial and lateral concentration differences independently while shaking."""
    changes = {}
    for name in ("inhomogeneity", "lateral_contrast"):
        contrast = getattr(well, name, 0.0)
        if contrast:
            value = contrast * decay
            changes[name] = value if abs(value) >= floor else 0.0
    return replace(well, **changes) if changes else well


def splash_threshold_m_s2(fill_fraction):
    free = max(1.0 - fill_fraction, 0.02)
    return _p("splash.accel_ref_m_s2") * free / (1 - _p("splash.fill_ref"))


def splash_threshold_rpm(fill_fraction, orbit_diameter_mm):
    return sqrt(splash_threshold_m_s2(fill_fraction) / (orbit_diameter_mm / 2000)) * 60 / (2 * pi)


def _shake_plate(plate, *, speed_rpm, orbit_diameter_mm, elapsed_s, rng, mixing=True, track_spilled_components=False):
    """Apply mixing, splashing or under-film droplets. Returns a truth ledger.

    ``mixing=False`` (integrated clock) leaves the mixing decay to the clock, which integrates it while the
    shake job runs; splash and droplet formation stay job effects. When ``track_spilled_components=True``,
    records per-well component outflow leaving the plate at the exact direct-splash and post-crosstalk
    overflow split points without altering physics, RNG calls, or default-mode ledger keys."""
    accel = orbital_acceleration_m_s2(speed_rpm, orbit_diameter_mm)
    names = sorted(plate.wells)
    ledger = {"acceleration_m_s2": accel, "spilled_ul": {}, "spilled_dye_nmol": {}, "crosstalk": [], "droplets_formed_ul": {}}
    if track_spilled_components:
        ledger["spilled_components"] = {}
    if elapsed_s <= 0:
        return ledger
    if plate.seal == "none":
        severity = {}
        for name in names:
            well = plate.wells[name]
            fill = _total_liquid(well) / plate.well_capacity_ul
            threshold = splash_threshold_m_s2(fill)
            if well.volume_ul > 0 and accel > threshold:
                severity[name] = min(1.0, accel / threshold - 1)
        if severity:
            ramp = 1 - exp(-elapsed_s / _p("splash.onset_tau_s"))
            volume = {n: plate.wells[n].volume_ul for n in names}
            dye = {n: plate.wells[n].dye_nmol for n in names}
            conc = {n: _mean_concentration(plate.wells[n]) for n in names}
            # Other components (sample_state) leave and arrive with the same liquid at the mean composition.
            start = {n: getattr(plate.wells[n], "components", sample_state.EMPTY) for n in names}
            outgoing = dict.fromkeys(names, 0.0)
            incoming = dict.fromkeys(names, sample_state.EMPTY)
            # Temperature (sample_state 3.1): liquid moved into a neighbour brings its heat along.
            heat_in = {}

            def split(name, moved_ul):
                share = min(1.0, moved_ul / volume_start[name]) if volume_start[name] > 0 else 0.0
                return sample_state.split(start[name], share)

            volume_start = dict(volume)
            spilled_v, spilled_d = {}, {}
            spilled_c = {} if track_spilled_components else None
            for name in names:
                if name not in severity:
                    continue
                source_volume = _column(plate.wells[name])
                loss = _p("splash.loss_fraction_max") * severity[name] * ramp * rng.uniform(0.5, 1.5) * source_volume
                volume[name] -= loss
                dye[name] -= loss * conc[name]
                spilled_v[name], spilled_d[name] = loss, loss * conc[name]
                outgoing[name] = loss
                if spilled_c is not None and start[name] and loss > 0:
                    _, direct_lost = split(name, loss)
                    if direct_lost:
                        well_spilled = spilled_c.setdefault(name, {})
                        for comp_name, item in direct_lost.items():
                            well_spilled[comp_name] = well_spilled.get(comp_name, 0.0) + item.amount
                for neighbour in _neighbours(name):
                    if neighbour not in plate.wells:
                        continue
                    moved = _p("splash.crosstalk_fraction") * severity[name] * ramp * rng.uniform(0.5, 1.5) * source_volume
                    volume[name] -= moved
                    dye[name] -= moved * conc[name]
                    volume[neighbour] += moved
                    dye[neighbour] += moved * conc[name]
                    outgoing[name] += moved
                    if start[name]:
                        _, carried = split(name, moved)
                        incoming[neighbour] = sample_state.combine(incoming[neighbour], carried)
                    source_temperature = getattr(plate.wells[name], "temperature_c", None)
                    if source_temperature is not None:
                        heat_in.setdefault(neighbour, []).append((moved, source_temperature))
                    ledger["crosstalk"].append({"from": name, "to": neighbour, "volume_ul": moved, "dye_nmol": moved * conc[name]})
            for name in names:
                well = plate.wells[name]
                v, d = max(volume[name], 0.0), max(dye[name], 0.0)
                kept, _ = split(name, outgoing[name])
                parts = sample_state.combine(kept, incoming[name])
                overflow = v - plate.well_capacity_ul
                if overflow > 0:
                    lost_dye = d * overflow / v
                    v, d = v - overflow, d - lost_dye
                    spilled_v[name] = spilled_v.get(name, 0.0) + overflow
                    spilled_d[name] = spilled_d.get(name, 0.0) + lost_dye
                    parts, overflow_lost = sample_state.split(parts, overflow / (v + overflow))
                    if spilled_c is not None and overflow_lost:
                        well_spilled = spilled_c.setdefault(name, {})
                        for comp_name, item in overflow_lost.items():
                            well_spilled[comp_name] = well_spilled.get(comp_name, 0.0) + item.amount
                changes = {"components": parts if v > 0 else sample_state.EMPTY} if parts or start[name] else {}
                if name in heat_in:
                    # Liquid kept in the well, then each incoming portion, mix by heat capacity.
                    kept_ul = volume_start[name] - outgoing[name]
                    temperature = getattr(well, "temperature_c", None)
                    for moved_ul, moved_c in heat_in[name]:
                        temperature = sample_state.mix_temperature(kept_ul, temperature, moved_ul, moved_c)
                        kept_ul += moved_ul
                    changes["temperature_c"] = temperature
                plate.wells[name] = sample_state.drained(well, volume_ul=v, dye_nmol=d, **changes)
            ledger["spilled_ul"], ledger["spilled_dye_nmol"] = spilled_v, spilled_d
            if spilled_c is not None:
                ledger["spilled_components"] = spilled_c
    else:
        drive = min(1.0, accel / _p("film.droplet_accel_ref_m_s2"))
        growth = 1 - exp(-elapsed_s / _p("film.droplet_tau_s"))
        for name in names:
            well = plate.wells[name]
            if _column(well) <= 0:
                continue
            moved = _column(well) * _p("film.droplet_fraction_max") * drive * growth * rng.uniform(0.8, 1.2)
            plate.wells[name] = replace(well, droplet_ul=well.droplet_ul + moved)
            ledger["droplets_formed_ul"][name] = moved
    if not mixing:
        ledger["mixing_decay"] = None
        return ledger
    decay = exp(-elapsed_s / mixing_time_constant_s(accel))
    for name in names:
        well = sample_types.shaking(plate.wells[name], elapsed_s=elapsed_s, acceleration=accel)
        plate.wells[name] = mix_spatial_contrasts(well, decay)
    ledger["mixing_decay"] = decay
    return ledger


def shake_step(plate, pieces, *, scatter, ledger):
    """One mixing-grid step of shaking under time model 2 (sample_clock): droplets under a film.

    pieces: [(duration_s, orbital acceleration, seal)] of the step. On a sealed plate the droplets of each well
    approach film.droplet_fraction_max * min(1, a / a_ref) * volume with time constant film.droplet_tau_s and never
    shrink. Open-plate splash stays a job effect (_shake_plate at the end of the job), as in time model 1.
    ``scatter(kind, key, low, high)`` gives a fixed per-well multiplier; ledger collects the droplets formed."""
    shaking = [(d, a, seal) for d, a, seal in pieces if a > 0 and d > 0]
    if not shaking:
        return
    names = sorted(plate.wells)
    sealed_pieces = [(d, a) for d, a, seal in shaking if seal != "none"]
    if sealed_pieces:
        for name in names:
            well = plate.wells[name]
            if _column(well) <= 0:
                continue
            droplet, factor = well.droplet_ul, scatter("droplet", name, 0.8, 1.2)
            for d, a in sealed_pieces:
                target = (well.volume_ul * _p("film.droplet_fraction_max")
                          * min(1.0, a / _p("film.droplet_accel_ref_m_s2")) * factor)
                if target > droplet:
                    droplet += (target - droplet) * -expm1(-d / _p("film.droplet_tau_s"))
            if droplet - well.droplet_ul > 1e-9:  # sample_clock M4_PARAMETERS clock.m4.droplet_floor_ul
                formed = ledger["droplets_formed_ul"]
                formed[name] = formed.get(name, 0.0) + droplet - well.droplet_ul
                plate.wells[name] = replace(well, droplet_ul=droplet)


# Devices

class PlateDevice:
    """Shared state machine: plate seat, access door, jobs, injected faults and truth ledger."""

    key = ""
    job_id_prefix = None  # Override when a renamed asset must preserve IDs in recorded runs.
    port = "nest"
    access = None  # Name of the lid, door or hood flag, if any.
    faults = ()
    midrun_faults = ()
    start_faults = ()
    extra_defaults = {}
    clock = None  # sample_clock.IntegratedClock, set by a workcell in integrated mode

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None):
        instance = instance or {}
        self.id = instance.get("id", self.key)
        self.official_ops = bool(getattr(self, "official_ops", False)) if official_ops is None else bool(official_ops)
        self.parameters = device_defaults(self.key) | self.extra_defaults | asset.get("parameters", {}) | instance.get("parameters", {})
        self._commands = asset["commands"]
        self._accepts = asset["ports"][self.port]["accepts"]
        self._state = asset["initial_state"]
        self._access_open = False
        self._plate = None
        self._time_s = 0.0
        self._jobs = {}
        self._truth = {}
        self._active = None
        self._rng = Random(seed)
        self._faults = {}
        self._fault_fractions = {}
        self._ledger = {"spilled_ul": 0.0, "spilled_dye_nmol": 0.0, "evaporated_ul": 0.0,
                        "film_removed_ul": 0.0, "film_removed_dye_nmol": 0.0}
        self._check_parameters()
        for job_number, name in (faults or {}).items():
            self.inject_fault(name, job_number=job_number)

    def _check_parameters(self):
        for name, value in self.parameters.items():
            if type(value) is bool:
                continue
            _finite(value, name)
            if name.startswith("min_") and f"max_{name[4:]}" in self.parameters and value > self.parameters[f"max_{name[4:]}"]:
                raise ValueError(f"{name} exceeds max_{name[4:]}")

    # Public state

    def inspect(self):
        view = {
            "device_id": self.id,
            "asset": self.key,
            "state": self._state,
            "time_s": self._time_s,
            "plate_id": getattr(self._plate, "id", None) if self._plate is not None else None,
            "plate_seal": public_seal(self._plate.seal) if self._plate is not None else None,
            "active_job": self._active,
        }
        if self.access:
            view[f"{self.access}_open"] = self._access_open
        return view | self._extra_view()

    def _extra_view(self):
        return {}

    def job_result(self, job_id):
        self._require_state("job_result")
        if job_id not in self._jobs:
            raise ValueError(f"Unknown job: {job_id}")
        return deepcopy(self._jobs[job_id])

    def truth(self):
        """Evaluator-only ledger with hidden effects; never part of public observations."""
        return {"jobs": deepcopy(self._truth), "totals": dict(self._ledger)}

    # Checks

    def _require_state(self, command):
        if self._state not in self._commands[command]["states"]:
            raise ValueError(f"{command} is unavailable while {self.id} is {self._state}")

    def _check_time(self, now_s):
        if now_s is None:
            return self._time_s
        now_s = _finite(now_s, "now_s")
        if now_s < self._time_s:
            raise ValueError("The simulation clock must advance monotonically")
        return now_s

    def _require_plate(self):
        if self._plate is None:
            raise ValueError(f"{self.id} has no plate loaded")
        if self._plate.seal not in SEALS:
            raise ValueError(f"Unknown seal state: {self._plate.seal}")

    def _require_access(self, is_open):
        if self.access and self._access_open != is_open:
            raise ValueError(f"The {self.access} must be {'open' if is_open else 'closed'}")

    @staticmethod
    def _check_plate(plate):
        for attribute in ("wells", "well_area_mm2", "well_capacity_ul", "seal"):
            if not hasattr(plate, attribute):
                raise ValueError(f"Plate lacks {attribute}")
        _finite(plate.well_area_mm2, "well_area_mm2", minimum=1e-9)
        _finite(plate.well_capacity_ul, "well_capacity_ul", minimum=1e-9)
        if plate.seal not in SEALS:
            raise ValueError(f"Unknown seal state: {plate.seal}")
        for name, well in plate.wells.items():
            is_edge_well(name)
            if not is_dataclass(well) or not set(WELL_FIELDS) <= {f.name for f in fields(well)}:
                raise ValueError(f"Well {name} must be a dataclass with {', '.join(WELL_FIELDS)}")
            for attribute in WELL_FIELDS:
                _finite(getattr(well, attribute), f"{name}.{attribute}", minimum=0)
            if well.inhomogeneity > 1:
                raise ValueError(f"{name}.inhomogeneity must be at most 1")

    # Commands shared by all devices

    def inject_fault(self, name, *, job_number=None, stop_fraction=None):
        if name not in self.faults:
            raise ValueError(f"{self.key} has no fault {name!r}")
        job_number = len(self._jobs) + 1 if job_number is None else job_number
        if type(job_number) is not int or job_number <= len(self._jobs):
            raise ValueError("Faults can only be armed for future jobs")
        resolved_fraction = None
        if stop_fraction is not None:
            if name not in self.midrun_faults:
                raise ValueError(f"stop_fraction is only valid for mid-run faults, not {name!r}")
            if isinstance(stop_fraction, bool) or not isinstance(stop_fraction, (int, float)):
                raise ValueError("stop_fraction must be a finite number strictly between 0 and 1")
            resolved_fraction = float(stop_fraction)
            if not isfinite(resolved_fraction) or not (0.0 < resolved_fraction < 1.0):
                raise ValueError("stop_fraction must be a finite number strictly between 0 and 1")
        self._faults[job_number] = name
        if resolved_fraction is not None:
            self._fault_fractions[job_number] = resolved_fraction
        else:
            self._fault_fractions.pop(job_number, None)

    def load_plate(self, plate):
        self._require_state("load_plate")
        self._require_access(True)
        if self._plate is not None:
            raise ValueError(f"{self.id} already holds a plate")
        self._check_plate(plate)
        if getattr(plate, "format", "microplate_96") not in self._accepts:
            raise ValueError("Incompatible plate format")
        self._plate = plate
        return self.inspect()

    def unload_plate(self):
        self._require_state("unload_plate")
        self._require_access(True)
        if self._plate is None:
            raise ValueError(f"{self.id} has no plate loaded")
        plate, self._plate = self._plate, None
        return plate

    def _set_access(self, command, is_open):
        self._require_state(command)
        self._access_open = is_open
        return self.inspect()

    def recover(self):
        self._require_state("recover")
        self._state = "idle"
        return self.inspect()

    def advance_to(self, now_s):
        """Move this device to the caller's time and finish a job that has become due."""
        now_s = self._check_time(now_s)
        self._time_s = now_s
        if self._active is not None:
            job, truth = self._jobs[self._active], self._truth[self._active]
            end_s = truth["fault_s"] if truth["fault_s"] is not None else job["expected_finish_s"]
            if now_s >= end_s:
                self._finish(job, end_s, error=truth["fault"])
        return self.inspect()

    # Jobs

    # Integrated clock

    def _model2(self):
        return self.clock is not None and getattr(self.clock, "model", 1) == 2

    def plate_conditions(self, ambient):
        """Conditions of the seated plate now (sample_clock.Conditions): the running job's, else ambient."""
        if self._active is None:
            return ambient
        return self._job_conditions(self._jobs[self._active], ambient)

    def _job_conditions(self, job, ambient):
        return ambient

    @contextmanager
    def _sync_clock(self, time_s):
        """Advance the clock and settle the tracked plate for an operation at this time."""
        clock = self.clock
        # A clock already past this time (a job finished late by its caller) keeps its own order.
        if clock is not None and time_s >= clock.time_s:
            clock.advance_to(time_s)
        plate = self._plate
        if (clock is None or clock.content_history != "event_settled" or plate is None
                or plate.id not in clock.tracked()):
            yield
            return
        with clock.settled(plate):
            yield

    def _start_job(self, command, now_s, duration_s, parameters):
        """Commit a validated command. Every precondition must be checked before this call."""
        with self._sync_clock(now_s):
            number = len(self._jobs) + 1
        job_id = f"{self.job_id_prefix or self.key}-{number}"
        fault = self._faults.pop(number, None)
        stop_fraction = self._fault_fractions.pop(number, None)
        job = {"job_id": job_id, "command": command, "status": "running", "plate_id": getattr(self._plate, "id", None),
               "parameters": dict(parameters), "started_s": now_s, "expected_finish_s": now_s + duration_s}
        fault_s = None
        if fault in self.midrun_faults:
            frac = _p("fault.fraction_of_duration") if stop_fraction is None else stop_fraction
            fault_s = now_s + frac * duration_s
        elif fault is not None and fault not in self.start_faults:
            fault_s = job["expected_finish_s"]
        self._time_s = now_s
        self._jobs[job_id] = job
        truth_entry = {"fault": fault, "fault_s": fault_s}
        if stop_fraction is not None:
            truth_entry["stop_fraction"] = stop_fraction
        self._truth[job_id] = truth_entry
        if self.clock is not None and self._plate is not None:
            self._clock_marks = getattr(self, "_clock_marks", {})
            self._clock_marks[job_id] = self.clock.evaporation_mark(self._plate)
        self._active = job_id
        self._state = "running"
        if fault in self.start_faults:
            self._finish(job, now_s, error=fault)
        return job_id

    def _finish(self, job, end_s, *, error=None, status=None):
        with self._sync_clock(end_s):
            elapsed_s = end_s - job["started_s"]
            public, hidden = self._effect(job, elapsed_s, error)
        job.update(status=status or ("failed" if error else "completed"), finished_s=end_s, elapsed_s=elapsed_s, result=public)
        if error:
            job["error"] = error
        self._truth[job["job_id"]].update(hidden)
        self._state = "faulted" if error else "idle"
        self._active = None

    def _stop(self, command, now_s):
        self._require_state(command)
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="stopped")
        return deepcopy(self._jobs[job_id])

    def _effect(self, job, elapsed_s, error):
        raise NotImplementedError

    def _evaporate(self, seconds, temperature_c, relative_humidity):
        if self.clock is not None:
            # The clock already integrated evaporation over the job; report what it removed meanwhile.
            mark = getattr(self, "_clock_marks", {}).pop(self._active, {})
            lost = self.clock.evaporated_since(self._plate, mark)
        else:
            lost = evaporate(self._plate, seconds, temperature_c=temperature_c, relative_humidity=relative_humidity, rng=self._rng)
        self._ledger["evaporated_ul"] += sum(lost.values())
        return lost


class InertBeadSplashRisk(ValueError):
    """The opt-in inert bead model excludes open-plate splash and crosstalk."""


class PlateShaker(PlateDevice):
    """Open-deck orbital shaker. Bench evaporation is left to the caller."""

    LINEAGE_ROLE = "tracked"  # lineage: open-plate splash guarded by Workcell._lineage_shake_guard

    key = "plate_shaker"
    faults = ("motion_stopped",)
    midrun_faults = ("motion_stopped",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None, track_spilled_components=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if type(track_spilled_components) is not bool:
            raise TypeError("track_spilled_components must be a bool")
        self._track_spilled_components = track_spilled_components
        if self._track_spilled_components:
            self._ledger["spilled_components"] = {}
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            self._ops = _ops.shaker_init_state(seed, self.id)

    def _extra_view(self):
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            return {"official_ops": _ops.shaker_public_state(self._ops)}
        return {}

    def truth(self):
        out = super().truth()
        if self._track_spilled_components:
            out["totals"] = deepcopy(self._ledger)
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.shaker_hidden_state(self._ops)
        return out

    def unload_plate(self):
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            _ops.shaker_check_unload(self)
        return super().unload_plate()

    def lock_plate_clamp(self):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.shaker_lock_clamp(self)

    def unlock_plate_clamp(self):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.shaker_unlock_clamp(self)

    def home_shaker(self, *, duration_s=20.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.shaker_start_home(self, duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.shaker_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.plate_device_cancel(self, _ops.SHAKER_OFFICIAL_JOBS, _ops.shaker_effect_official,
                                        now_s=now_s, fallback_stop=self.stop_shake)

    def _check_speed(self, speed_rpm):
        return _finite(speed_rpm, "speed_rpm", minimum=self.parameters["min_speed_rpm"], maximum=self.parameters["max_speed_rpm"])

    def _check_duration(self, duration_s):
        duration_s = _finite(duration_s, "duration_s", minimum=self.parameters.get("min_duration_s", 0),
                             maximum=self.parameters.get("max_duration_s"))
        if duration_s <= 0:
            raise ValueError("duration_s must be positive")
        return duration_s

    def shake(self, speed_rpm, duration_s, *, now_s=None):
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            _ops.shaker_check_shake(self)
        self._require_state("shake")
        now_s = self._check_time(now_s)
        self._require_access(False)
        self._require_plate()
        parameters = {"speed_rpm": self._check_speed(speed_rpm), "duration_s": self._check_duration(duration_s)}
        if (loading := getattr(self.clock, "inert_bead_loading", None)) is not None:
            fill_upper = loading.upper_ul / self._plate.well_capacity_ul
            onset_rpm = splash_threshold_rpm(fill_upper, self.parameters["orbit_diameter_mm"])
            safe_rpm = ceil(onset_rpm) - 1
            if parameters["speed_rpm"] > safe_rpm:
                raise InertBeadSplashRisk(
                    f"Modeled splash onset: use at most {safe_rpm} rpm based on the initial plate liquid "
                    "and the declared volumes of used stocks"
                )
        return self._start_job("shake", now_s, parameters["duration_s"], parameters)

    def stop_shake(self, *, now_s=None):
        return self._stop("stop_shake", now_s)

    def _job_conditions(self, job, ambient):
        if self.official_ops and self.key == "plate_shaker" and job["command"] == "home_shaker":
            return ambient
        accel = orbital_acceleration_m_s2(job["parameters"]["speed_rpm"], self.parameters["orbit_diameter_mm"])
        return replace(ambient, shaking_accel_m_s2=accel)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and self.key == "plate_shaker" and job["command"] == "home_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            return _ops.shaker_effect_official(self, job, elapsed_s, error)
        if self._model2() and self._plate.seal != "none":
            # Droplets under the film formed on the clock's mixing grid while the job ran.
            accel = orbital_acceleration_m_s2(job["parameters"]["speed_rpm"], self.parameters["orbit_diameter_mm"])
            extra = {}
            if self.official_ops and self.key == "plate_shaker":
                from labdojo.simulator import plate_official_ops as _ops
                extra = _ops.shaker_apply_unhomed_splash(self, elapsed_s)
            return {"shaken_s": elapsed_s}, {"shake": {"acceleration_m_s2": accel, "on_clock_grid": True,
                                                       **({"unhomed_droplets_ul": extra} if extra else {})}}
        mix_s = elapsed_s
        if self.official_ops and self.key == "plate_shaker" and not self._ops["shaker_homed"]:
            mix_s = elapsed_s * (1.0 - self._ops["unhomed_mix_penalty"])
        ledger = _shake_plate(self._plate, speed_rpm=job["parameters"]["speed_rpm"],
                              orbit_diameter_mm=self.parameters["orbit_diameter_mm"], elapsed_s=mix_s, rng=self._rng,
                              mixing=self.clock is None,
                              track_spilled_components=self._track_spilled_components)
        if self.official_ops and self.key == "plate_shaker":
            from labdojo.simulator import plate_official_ops as _ops
            extra = _ops.shaker_apply_unhomed_splash(self, elapsed_s)
            if extra:
                ledger["unhomed_droplets_ul"] = extra
        self._ledger["spilled_ul"] += sum(ledger["spilled_ul"].values())
        self._ledger["spilled_dye_nmol"] += sum(ledger["spilled_dye_nmol"].values())
        if self._track_spilled_components:
            spilled_totals = self._ledger["spilled_components"]
            for well_comps in ledger["spilled_components"].values():
                for comp_name, amount in well_comps.items():
                    spilled_totals[comp_name] = spilled_totals.get(comp_name, 0.0) + amount
        return {"shaken_s": elapsed_s}, {"shake": ledger}


class IncubatedShaker(PlateShaker):
    """Heated orbital shaker with a hood. Evaporation runs at chamber conditions for each job."""

    LINEAGE_ROLE = "tracked"  # lineage (Workcell.lineage_gaps): as PlateShaker

    key = "incubated_shaker"
    port = "platform"
    access = "hood"

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            self._ops = _ops.inc_shaker_init_state(seed, self.id, ambient_c=self.parameters["ambient_temperature_c"])

    def _extra_view(self):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            return {"official_ops": _ops.inc_shaker_public_state(self._ops)}
        return {}

    def truth(self):
        out = super().truth()
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.inc_shaker_hidden_state(self._ops)
        return out

    # IKA KS 4000 i control: the heater controls from room temperature + min_above_ambient_c, and the chamber never
    # falls below room temperature (no cooler). False: the rules of the earlier task versions
    # (use_earlier_device_rules): setpoints from min_temperature_c, a ramp and drift without the room floor.
    vendor_heater = True
    # The room floor of the chamber air (a ramp and drift never below room temperature) came with the versioned
    # vendor rules (vendor_plate_devices). False: the vendor heater as the task versions without that field ran it
    # between 376e3bd and 01da5f2 (use_unversioned_vendor_rules), setpoints from room temperature + 5 C, no floor.
    room_floor = True

    @property
    def minimum_heated_setpoint(self):
        if not self.vendor_heater:
            return self.parameters["min_temperature_c"]
        return max(self.parameters["min_temperature_c"],
                   self.parameters["ambient_temperature_c"] + self.parameters["min_above_ambient_c"])

    def open_hood(self):
        res = self._set_access("open_hood", True)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.inc_shaker_on_open_hood(self._ops)
            return self.inspect()
        return res

    def close_hood(self):
        return self._set_access("close_hood", False)

    def verify_clamp_lock(self, *, duration_s=20.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.inc_shaker_start_verify_clamp(self, duration_s=duration_s, now_s=now_s)

    def preheat_chamber(self, *, target_temperature_c=37.0, duration_s=120.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.inc_shaker_start_preheat(self, target_temperature_c=target_temperature_c,
                                             duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.inc_shaker_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.plate_device_cancel(self, _ops.INC_SHAKER_OFFICIAL_JOBS, _ops.inc_shaker_effect_official,
                                        now_s=now_s, fallback_stop=self.stop_shake)

    def shake(self, speed_rpm, duration_s, temperature_c, *, now_s=None):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.inc_shaker_require_ready(self, allow_standby=False, need_plate=True)
            if (not isinstance(temperature_c, bool) and isinstance(temperature_c, (int, float))
                    and isfinite(temperature_c)):
                if not self.minimum_heated_setpoint <= float(temperature_c) <= self.parameters["max_temperature_c"]:
                    raise OfficialOpsError("TemperatureOutOfRange",
                                           f"temperature_c={temperature_c} outside heater range",
                                           f"use {self.minimum_heated_setpoint} to {self.parameters['max_temperature_c']} °C")
        self._require_state("shake")
        now_s = self._check_time(now_s)
        self._require_access(False)
        self._require_plate()
        parameters = {
            "speed_rpm": self._check_speed(speed_rpm),
            "duration_s": self._check_duration(duration_s),
            "temperature_c": _finite(temperature_c, "temperature_c", minimum=self.minimum_heated_setpoint,
                                     maximum=self.parameters["max_temperature_c"]),
        }
        job_id = self._start_job("shake", now_s, parameters["duration_s"], parameters)
        if self._model2():
            self._set_chamber(now_s, self._chamber(self._jobs[job_id])[0])
        return job_id

    # Time model 2: chamber state (target_c, ramp, drift) that ramps to each job's target; a job that follows the
    # previous one without a pause continues from the chamber temperature, an idle chamber is at room temperature.
    _chamber_state = None

    def _room_vapour_hpa(self):
        return self.parameters["ambient_relative_humidity"] * saturation_vapor_pressure_hpa(self.parameters["ambient_temperature_c"])

    def _drift(self):
        """(onset_s, rate_c_s) of a drifting controller sensor, or None (a task-local subclass may drift)."""
        return None

    def _chamber_air(self):
        from labdojo.simulator.sample_clock import Conditions
        target, ramp, drift = self._chamber_state
        if not (self.vendor_heater and self.room_floor):
            return Conditions(temperature_c=target, ramp=ramp, drift=drift)
        # Heater only: a drifting controller sensor cannot take the chamber below room temperature.
        return Conditions(temperature_c=target, ramp=ramp, drift=drift, floor_c=self.parameters["ambient_temperature_c"])

    def _idle_at(self, time_s):
        """True when no job runs at ``time_s`` and idle time has passed since the last job ended."""
        active = self._jobs.get(self._active) if self._active is not None else None
        if active is not None and time_s > active["started_s"]:
            return False
        finished = [job["finished_s"] for job in self._jobs.values() if job.get("finished_s") is not None]
        return not finished or time_s > finished[-1]

    def chamber_temperature_c(self, time_s):
        """Time model 2: true chamber temperature at ``time_s`` (room temperature before the first job and
        whenever idle time has passed)."""
        if self._chamber_state is None or self._idle_at(time_s):
            return self.parameters["ambient_temperature_c"]
        from labdojo.simulator.sample_clock import air_temperature
        return air_temperature(self._chamber_air(), time_s)

    def _set_chamber(self, now_s, target_c):
        from labdojo.simulator.sample_clock import Conditions, air_temperature
        current = self.chamber_temperature_c(now_s)
        drift = self._drift()
        offset = 0.0 if drift is None else air_temperature(Conditions(temperature_c=0.0, drift=drift), now_s)
        start = current - offset
        rate = _m4("incubated_shaker.ramp_rate_c_min") / 60.0
        self._chamber_state = (target_c, None if start == target_c else (now_s, start, rate), drift)

    def plate_conditions(self, ambient):
        if not self._model2() or self._chamber_state is None or self._active is None:
            return super().plate_conditions(ambient)
        target, ramp, drift = self._chamber_state
        vapour = self._room_vapour_hpa()
        accel = 0.0
        if self._active is not None:
            job = self._jobs[self._active]
            if not (self.official_ops and job["command"] in ("verify_clamp_lock", "preheat_chamber")):
                accel = orbital_acceleration_m_s2(job["parameters"]["speed_rpm"],
                                                  self.parameters["orbit_diameter_mm"])
        return replace(self._chamber_air(), relative_humidity=min(1.0, vapour / saturation_vapor_pressure_hpa(target)),
                       shaking_accel_m_s2=accel, vapour_hpa=vapour)

    def _chamber(self, job):
        ambient_c = self.parameters["ambient_temperature_c"]
        # Heater only: the chamber cannot fall below room temperature. With the vendor heater setpoints start at
        # ambient + min_above_ambient_c, so the clamp binds only in the earlier task versions.
        chamber_c = max(job["parameters"]["temperature_c"], ambient_c)
        # Room air heated without added water keeps its vapour pressure.
        humidity = min(1.0, self.parameters["ambient_relative_humidity"] * saturation_vapor_pressure_hpa(ambient_c)
                       / saturation_vapor_pressure_hpa(chamber_c))
        return chamber_c, humidity

    def _job_conditions(self, job, ambient):
        if self.official_ops and job["command"] in ("verify_clamp_lock", "preheat_chamber"):
            return ambient
        chamber_c, humidity = self._chamber(job)
        return replace(super()._job_conditions(job, ambient), temperature_c=chamber_c, relative_humidity=humidity)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("verify_clamp_lock", "preheat_chamber"):
            from labdojo.simulator import plate_official_ops as _ops
            return _ops.inc_shaker_effect_official(self, job, elapsed_s, error)
        mix_elapsed = elapsed_s
        chamber_c, humidity = self._chamber(job)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            mix_elapsed, chamber_c = _ops.inc_shaker_effective_params(self, chamber_c, elapsed_s)
            ambient_c = self.parameters["ambient_temperature_c"]
            humidity = min(1.0, self.parameters["ambient_relative_humidity"] * saturation_vapor_pressure_hpa(ambient_c)
                           / saturation_vapor_pressure_hpa(chamber_c))
            for name, well in list(self._plate.wells.items()):
                self._plate.wells[name] = replace(well, temperature_c=chamber_c)
        public, hidden = super()._effect(job, mix_elapsed, error)
        public["shaken_s"] = elapsed_s
        hidden["evaporated_ul"] = self._evaporate(elapsed_s, chamber_c, humidity)
        hidden["chamber"] = {"temperature_c": chamber_c, "relative_humidity": humidity}
        if chamber_c > job["parameters"]["temperature_c"]:
            public["warning"] = "setpoint_below_ambient"
        return public, hidden


class PlateIncubator(PlateDevice):
    """Humidified incubator shelf with one plate position and a door."""

    # lineage: inert means the sample identity does not change; volume and composition may (evaporation, growth)
    LINEAGE_ROLE = "inert"

    key = "plate_incubator"
    port = "shelf"
    access = "door"
    faults = ("power_failure",)
    midrun_faults = ("power_failure",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None, water_pan_empty=None):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            empty_flag = bool((instance or {}).get("water_pan_empty", True)) if water_pan_empty is None else bool(water_pan_empty)
            self._ops = _ops.incubator_init_state(seed, self.id, ambient_c=self.parameters["ambient_temperature_c"],
                                                  water_pan_empty=empty_flag)

    def _extra_view(self):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            return {"official_ops": _ops.incubator_public_state(self._ops)}
        return {}

    def truth(self):
        out = super().truth()
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.incubator_hidden_state(self._ops)
        return out

    def open_door(self):
        res = self._set_access("open_door", True)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.incubator_on_open_door(self._ops)
            return self.inspect()
        return res

    def close_door(self):
        return self._set_access("close_door", False)

    def check_water_pan(self, *, duration_s=15.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.incubator_start_check_water(self, duration_s=duration_s, now_s=now_s)

    def refill_water_pan(self, *, duration_s=45.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.incubator_start_refill_water(self, duration_s=duration_s, now_s=now_s)

    def equilibrate_chamber(self, *, target_temperature_c=37.0, target_co2_pct=5.0, duration_s=150.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.incubator_start_equilibrate(self, target_temperature_c=target_temperature_c,
                                                target_co2_pct=target_co2_pct, duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.incubator_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.plate_device_cancel(self, _ops.INCUBATOR_OFFICIAL_JOBS, _ops.incubator_effect_official,
                                        now_s=now_s, fallback_stop=self.stop_incubation)

    def incubate(self, temperature_c, duration_s, *, now_s=None):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.incubator_require_ready(self, allow_standby=False)
        self._require_state("incubate")
        now_s = self._check_time(now_s)
        self._require_access(False)
        self._require_plate()
        parameters = {
            "temperature_c": _finite(temperature_c, "temperature_c", minimum=self.parameters["min_temperature_c"],
                                     maximum=self.parameters["max_temperature_c"]),
            "duration_s": _finite(duration_s, "duration_s", minimum=0),
        }
        if parameters["duration_s"] <= 0:
            raise ValueError("duration_s must be positive")
        return self._start_job("incubate", now_s, parameters["duration_s"], parameters)

    def stop_incubation(self, *, now_s=None):
        return self._stop("stop_incubation", now_s)

    def _chamber(self, job):
        setpoint = job["parameters"]["temperature_c"]
        floor = self.parameters["ambient_temperature_c"] + self.parameters["min_above_ambient_c"]
        return max(setpoint, floor), self.parameters["relative_humidity"]

    def _job_conditions(self, job, ambient):
        if self.official_ops and job["command"] in ("check_water_pan", "refill_water_pan", "equilibrate_chamber"):
            return ambient
        chamber_c, humidity = self._chamber(job)
        return replace(ambient, temperature_c=chamber_c, relative_humidity=humidity, culture=True)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("check_water_pan", "refill_water_pan", "equilibrate_chamber"):
            from labdojo.simulator import plate_official_ops as _ops
            return _ops.incubator_effect_official(self, job, elapsed_s, error)
        setpoint = job["parameters"]["temperature_c"]
        chamber_c, humidity = self._chamber(job)
        growth_s = elapsed_s
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            chamber_c, humidity, growth_s = _ops.incubator_effective_chamber(self, chamber_c, humidity, elapsed_s)
        public = {"incubated_s": elapsed_s}
        if chamber_c > setpoint:
            public["warning"] = "setpoint_not_held"
        lost = self._evaporate(elapsed_s, chamber_c, humidity)
        # Fixed permissive CO2 is implicit for the synthetic model. Use elapsed job time, including partial runs.
        # Under the integrated clock the culture was already integrated on its grid while the job ran.
        for name, well in self._plate.wells.items() if self.clock is None else ():
            if sample_state.CELLS in getattr(well, "components", sample_state.EMPTY):
                self._plate.wells[name] = sample_state.CULTURE_INCUBATION.apply(well, elapsed_s=growth_s)
            if sample_types.CELLS in getattr(well, "components", sample_state.EMPTY):
                self._plate.wells[name] = sample_types.CULTURE.apply(self._plate.wells[name], elapsed_s=growth_s)
        return public, {"evaporated_ul": lost, "chamber": {"temperature_c": chamber_c, "relative_humidity": humidity}}


def _format_out_of_range_rpm(speed, min_rpm, max_rpm):
    if not min_rpm <= int(round(speed)) <= max_rpm and not min_rpm <= float(f"{speed:.0f}") <= max_rpm:
        return f"{speed:.0f}"
    for digits in range(1, 13):
        text = f"{speed:.{digits}f}".rstrip("0").rstrip(".")
        if not min_rpm <= float(text) <= max_rpm:
            return text
    fallback = f"{speed:.12g}"
    return fallback if not min_rpm <= float(fallback) <= max_rpm else repr(speed)


class Centrifuge(PlateDevice):
    """Plate centrifuge: spinning returns droplets to the liquid column."""

    LINEAGE_ROLE = "inert"  # lineage (Workcell.lineage_gaps): droplet recovery stays within each well

    key = "centrifuge"
    port = "rotor"
    access = "lid"
    faults = ("imbalance",)
    start_faults = ("imbalance",)
    extra_defaults = {"counterbalance_loaded": True}

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if type(self.parameters["counterbalance_loaded"]) is not bool:
            raise ValueError("counterbalance_loaded must be a boolean")
        self._counterbalance = self.parameters["counterbalance_loaded"]
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            self._ops = _ops.centrifuge_init_state(seed, self.id,
                                                   ambient_c=self.parameters.get("ambient_temperature_c", 22.0))

    def _extra_view(self):
        view = {"counterbalance_loaded": self._counterbalance}
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            view["official_ops"] = _ops.centrifuge_public_state(self._ops)
        return view

    def truth(self):
        out = super().truth()
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.centrifuge_hidden_state(self._ops)
        return out

    def open_lid(self):
        res = self._set_access("open_lid", True)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.centrifuge_on_open_lid(self._ops)
            return self.inspect()
        return res

    def close_lid(self):
        return self._set_access("close_lid", False)

    def verify_rotor_balance(self, *, duration_s=20.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.centrifuge_start_verify_balance(self, duration_s=duration_s, now_s=now_s)

    def precool_chamber(self, *, target_temperature_c=4.0, duration_s=90.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.centrifuge_start_precool(self, target_temperature_c=target_temperature_c,
                                             duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.centrifuge_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.plate_device_cancel(self, _ops.CENTRIFUGE_OFFICIAL_JOBS, _ops.centrifuge_effect_official,
                                        now_s=now_s)

    def load_counterbalance(self):
        self._require_state("load_counterbalance")
        self._require_access(True)
        self._counterbalance = True
        return self.inspect()

    def remove_counterbalance(self):
        self._require_state("remove_counterbalance")
        self._require_access(True)
        self._counterbalance = False
        return self.inspect()

    def speed_rpm_for(self, rcf_g):
        # RCF = r * omega^2 / g.
        radius_m = self.parameters["plate_rotor_radius_mm"] / 1000
        return sqrt(rcf_g * 9.80665 / radius_m) * 60 / (2 * pi)

    def spin(self, rcf_g, duration_s, *, now_s=None):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.centrifuge_require_ready(self, allow_standby=False, need_plate=True)
        self._require_state("spin")
        now_s = self._check_time(now_s)
        self._require_access(False)
        self._require_plate()
        limit = min(self.parameters["plate_rotor_max_rcf_g"], self.parameters["max_rcf_g"])
        rcf_g = _finite(rcf_g, "rcf_g", minimum=0, maximum=limit)
        speed = self.speed_rpm_for(rcf_g)
        min_rpm = self.parameters["min_speed_rpm"]
        max_rpm = self.parameters["max_speed_rpm"]
        if not min_rpm <= speed <= max_rpm:
            shown_rpm = _format_out_of_range_rpm(speed, min_rpm, max_rpm)
            raise ValueError(f"rcf_g={rcf_g} needs {shown_rpm} rpm, outside the rotor speed range")
        duration_s = _finite(duration_s, "duration_s", minimum=self.parameters["min_duration_s"],
                             maximum=self.parameters["max_duration_s"])
        if not self._counterbalance:
            self._faults.setdefault(len(self._jobs) + 1, "imbalance")
        parameters = {"rcf_g": rcf_g, "duration_s": duration_s, "speed_rpm": round(speed, 1)}
        return self._start_job("spin", now_s, duration_s, parameters)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("verify_rotor_balance", "precool_chamber"):
            from labdojo.simulator import plate_official_ops as _ops
            return _ops.centrifuge_effect_official(self, job, elapsed_s, error)
        if error == "imbalance":
            return {"spun_s": 0.0}, {"droplets_recovered_ul": {}}
        fraction = min(1.0, job["parameters"]["rcf_g"] * elapsed_s / self.parameters["droplet_recovery_g_s"])
        thermal_hidden = {}
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            fraction, thermal_hidden = _ops.centrifuge_spin_adjust(self, fraction, elapsed_s)
        recovered = {}
        for name in sorted(self._plate.wells):
            well = self._plate.wells[name]
            if well.droplet_ul > 0:
                back = well.droplet_ul if fraction >= 1 else well.droplet_ul * fraction
                self._plate.wells[name] = replace(well, droplet_ul=well.droplet_ul - back)
                recovered[name] = back
        hidden = {"droplets_recovered_ul": recovered, **thermal_hidden}
        # A spin-column plate (rna_workflow.SpinColumnPlate, RNA plan R2) passes its loaded liquid through the
        # membranes; ordinary plates have no such hook and keep their result unchanged.
        spin_through = getattr(self._plate, "spin_through", None)
        if spin_through is not None:
            hidden["spin_columns"] = spin_through(job["parameters"]["rcf_g"], elapsed_s)
        return {"spun_s": elapsed_s}, hidden


class PlateSealer(PlateDevice):
    """Heat sealer. Settings below the recommended window give a hidden leaky seal."""

    LINEAGE_ROLE = "inert"  # lineage (Workcell.lineage_gaps): seal only

    key = "plate_sealer"
    port = "carrier"
    faults = ("film_jam",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        inst = instance or {}
        self._platen_temp_c = float(_op("plate_sealer.ambient_temperature_c"))
        self._platen_ready = False
        self._foil_remaining = int(inst.get("foil_seals", _op("plate_sealer.default_foil_seals")))
        self._foil_needs_advance = False

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "platen_temperature_c": round(self._platen_temp_c, 2),
            "platen_ready": self._platen_ready,
            "foil_remaining_seals": self._foil_remaining,
            "foil_needs_advance": self._foil_needs_advance,
        }

    def preheat_platen(self, target_temperature_c, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} preheat_platen requires official_ops=True",
                                   "construct PlateSealer with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"preheat_platen is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        target = _finite(target_temperature_c, "target_temperature_c",
                         minimum=self.parameters["min_temperature_c"], maximum=self.parameters["max_temperature_c"])
        rate = _op("plate_sealer.platen_ramp_rate_c_s")
        delta = abs(target - self._platen_temp_c)
        duration_s = delta / rate if delta > 0 else 1.0
        return self._start_job("preheat_platen", now_s, duration_s,
                               {"target_temperature_c": target, "start_temperature_c": round(self._platen_temp_c, 3)})

    def advance_foil(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} advance_foil requires official_ops=True",
                                   "construct PlateSealer with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"advance_foil is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        if self._foil_remaining <= 0:
            raise OfficialOpsError("FoilExhausted", f"{self.id} foil roll is exhausted", "replace the foil roll")
        self._time_s = now_s
        self._foil_remaining -= 1
        self._foil_needs_advance = False
        return {"foil_remaining_seals": self._foil_remaining, "foil_needs_advance": False}

    def cancel(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} cancel requires official_ops=True",
                                   "construct PlateSealer with official_ops=True")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def seal(self, temperature_c, time_s, *, now_s=None):
        self._require_state("seal")
        now_s = self._check_time(now_s)
        self._require_plate()
        if self._plate.seal != "none":
            raise ValueError("The plate is already sealed")
        if self.official_ops:
            if self._foil_needs_advance:
                raise OfficialOpsError("FoilNotAdvanced",
                                       f"{self.id} requires advance_foil after a jam or cancelled seal",
                                       "call advance_foil before sealing")
            if self._foil_remaining <= 0:
                raise OfficialOpsError("FoilExhausted", f"{self.id} foil roll is exhausted", "replace the foil roll")
        parameters = {
            "temperature_c": _finite(temperature_c, "temperature_c", minimum=self.parameters["min_temperature_c"],
                                     maximum=self.parameters["max_temperature_c"]),
            "time_s": _finite(time_s, "time_s", minimum=self.parameters["min_time_s"], maximum=self.parameters["max_time_s"]),
        }
        duration_s = parameters["time_s"] + self.parameters["handling_time_s"]
        return self._start_job("seal", now_s, duration_s, parameters)

    def _effect(self, job, elapsed_s, error):
        if job["command"] == "preheat_platen":
            target = job["parameters"]["target_temperature_c"]
            rate = _op("plate_sealer.platen_ramp_rate_c_s")
            step = min(abs(target - self._platen_temp_c), max(0.0, elapsed_s) * rate)
            direction = 1.0 if target >= self._platen_temp_c else -1.0
            self._platen_temp_c = round(self._platen_temp_c + direction * step, 3)
            self._platen_ready = self._platen_temp_c >= self.parameters["recommended_min_temperature_c"] - 1e-6
            return (
                {"platen_temperature_c": round(self._platen_temp_c, 2), "platen_ready": self._platen_ready,
                 "target_temperature_c": target, "elapsed_s": round(elapsed_s, 3)},
                {"platen_temperature_c": self._platen_temp_c, "platen_ready": self._platen_ready},
            )
        if error:
            if self.official_ops:
                self._foil_remaining = max(0, self._foil_remaining - 1)
                self._foil_needs_advance = True
            return {"seal": public_seal(self._plate.seal)}, {"seal_quality": None}
        if self.official_ops:
            self._foil_remaining = max(0, self._foil_remaining - 1)
            if elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
                self._foil_needs_advance = True
                return {"seal": public_seal(self._plate.seal)}, {"seal_quality": None, "cancelled_mid_seal": True}
            effective_temp = min(job["parameters"]["temperature_c"], self._platen_temp_c)
            good = (effective_temp >= self.parameters["recommended_min_temperature_c"]
                    and job["parameters"]["time_s"] >= self.parameters["recommended_min_time_s"])
            quality = "sealed" if good else "leaky"
            _set_seal(self._plate, quality)
            return {"seal": public_seal(quality)}, {"seal_quality": quality, "effective_platen_c": round(effective_temp, 2)}
        good = (job["parameters"]["temperature_c"] >= self.parameters["recommended_min_temperature_c"]
                and job["parameters"]["time_s"] >= self.parameters["recommended_min_time_s"])
        quality = "sealed" if good else "leaky"
        _set_seal(self._plate, quality)
        return {"seal": public_seal(quality)}, {"seal_quality": quality}


class PlatePeeler(PlateDevice):
    """Seal remover. Droplets under the film leave with it."""

    # lineage: inert means the sample identity does not change; volume and composition may (droplets leave with the
    # film; they could later be recorded as a consume)
    LINEAGE_ROLE = "inert"

    key = "plate_peeler"
    faults = ("peel_incomplete",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        inst = instance or {}
        self._tape_remaining = int(inst.get("tape_peels", _op("plate_peeler.default_tape_peels")))
        self._tape_checked = False
        self._tape_fresh = False

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "tape_remaining_peels": self._tape_remaining,
            "tape_ready": self._tape_remaining > 0,
            "tape_checked": self._tape_checked,
            "tape_fresh": self._tape_fresh,
        }

    def check_tape_supply(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} check_tape_supply requires official_ops=True",
                                   "construct PlatePeeler with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"check_tape_supply is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        self._time_s = now_s
        self._tape_checked = True
        return {"tape_remaining_peels": self._tape_remaining, "tape_ready": self._tape_remaining > 0, "tape_checked": True}

    def advance_tape(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} advance_tape requires official_ops=True",
                                   "construct PlatePeeler with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"advance_tape is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        if self._tape_remaining <= 0:
            raise OfficialOpsError("TapeExhausted", f"{self.id} adhesive peel tape roll is exhausted", "replace the peel tape roll")
        self._time_s = now_s
        self._tape_remaining -= 1
        self._tape_fresh = True
        return {"tape_remaining_peels": self._tape_remaining, "tape_ready": self._tape_remaining > 0, "tape_fresh": True}

    def cancel(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} cancel requires official_ops=True",
                                   "construct PlatePeeler with official_ops=True")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def peel(self, *, now_s=None):
        self._require_state("peel")
        now_s = self._check_time(now_s)
        self._require_plate()
        if self._plate.seal == "none":
            raise ValueError("The plate has no seal to remove")
        if self.official_ops:
            if not self._tape_fresh and self._tape_remaining <= 0:
                raise OfficialOpsError("TapeExhausted", f"{self.id} adhesive peel tape roll is exhausted", "replace the peel tape roll")
            if not self._tape_fresh:
                raise OfficialOpsError("TapeNotFresh", f"{self.id} peel tape segment is not fresh",
                                       "call advance_tape before peeling")
        settings = {}
        duration = self.parameters["peel_time_s"]
        # The XPeel settings exist only in the task versions before vendor_plate_devices (device_commands sets them
        # as parameters there); later versions have one fixed generic cycle (vendor_catalog).
        if "peel_set" in self.parameters:
            preset = self.parameters["peel_set"]
            settings.update(peel_set=preset, begin_offset_mm=(-2, 0, 2, 4)[(preset - 1) // 2],
                            speed="fast" if preset % 2 else "slow")
        if "adhere_code" in self.parameters:
            settings["adhere_time_s"] = self.parameters["adhere_code"] * 2.5
            duration += settings["adhere_time_s"] - 2.5
        return self._start_job("peel", now_s, duration, settings)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops:
            self._tape_fresh = False
            self._tape_checked = False
        if error:
            return {"seal": public_seal(self._plate.seal)}, {"film_removed": {}}
        if self.official_ops and elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
            _set_seal(self._plate, "leaky")
            return {"seal": public_seal(self._plate.seal)}, {"film_removed": {}, "cancelled_mid_peel": True}
        removed = {}
        for name in sorted(self._plate.wells):
            well = self._plate.wells[name]
            if well.droplet_ul > 0:
                dye = well.dye_nmol * well.droplet_ul / _total_liquid(well)
                removed[name] = {"volume_ul": well.droplet_ul, "dye_nmol": dye}
                # Droplets hold the other components (sample_state) at the mean composition too.
                well, parts = sample_state.remove_fraction(well, well.droplet_ul / _total_liquid(well))
                if parts:
                    removed[name]["components"] = {key: item.amount for key, item in parts.items()}
                self._plate.wells[name] = replace(well, volume_ul=well.volume_ul - well.droplet_ul, droplet_ul=0.0,
                                                  dye_nmol=well.dye_nmol - dye)
        self._ledger["film_removed_ul"] += sum(item["volume_ul"] for item in removed.values())
        self._ledger["film_removed_dye_nmol"] += sum(item["dye_nmol"] for item in removed.values())
        _set_seal(self._plate, "none")
        return {"seal": "none"}, {"film_removed": removed}


class PlateWasher(PlateDevice):
    """Full 96-well manifold with an initial drain and a dispense/aspirate pair per cycle."""

    key = "plate_washer"
    faults = start_faults = ("manifold_blocked",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=None, clogged_nozzles=None):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            clogs = clogged_nozzles if clogged_nozzles is not None else (instance or {}).get("clogged_nozzles")
            self._ops = _ops.washer_init_state(seed, self.id, clogged_nozzles=clogs)

    def _extra_view(self):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            return {"official_ops": _ops.washer_public_state(self._ops)}
        return {}

    def truth(self):
        out = super().truth()
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.washer_hidden_state(self._ops)
        return out

    def verify_manifold_nozzles(self, *, duration_s=30.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.washer_start_verify_nozzles(self, duration_s=duration_s, now_s=now_s)

    def maintenance_flush(self, *, duration_s=90.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.washer_start_maintenance_flush(self, duration_s=duration_s, now_s=now_s)

    def prime_manifold(self, *, volume_ml=25.0, duration_s=60.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.washer_start_prime_manifold(self, volume_ml=volume_ml, duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.washer_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.plate_device_cancel(self, _ops.WASHER_OFFICIAL_JOBS, _ops.washer_effect_official, now_s=now_s)

    def _check_parameters(self):
        super()._check_parameters()
        sample_state.check_temperature(self.parameters["buffer_temperature_c"], "buffer_temperature_c")
        _finite(self.parameters["max_residual_ul"], "max_residual_ul", minimum=0)
        _finite(self.parameters["wash_time_3x300_ul_s"], "wash_time_3x300_ul_s", minimum=1e-9)
        _finite(self.parameters["dispense_increment_ul"], "dispense_increment_ul", minimum=1e-9)
        if self.parameters["manifold_tubes"] != 96:
            raise ValueError("The simulated washer requires a 96-tube manifold")

    def wash(self, cycles, volume_ul, *, now_s=None):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.washer_require_ready(self, allow_standby=False)
        self._require_state("wash")
        now_s = self._check_time(now_s)
        self._require_plate()
        if self._plate.seal != "none":
            raise ValueError("Washing requires an unsealed plate")
        if type(cycles) is not int or not self.parameters["min_cycles"] <= cycles <= self.parameters["max_cycles"]:
            raise ValueError("cycles is outside the washer range")
        limit = self._plate.well_capacity_ul - self.parameters["max_residual_ul"]
        if (type(volume_ul) is not int
                or not self.parameters["min_dispense_ul"] <= volume_ul <= min(limit, self.parameters["max_dispense_ul"])
                or volume_ul % self.parameters["dispense_increment_ul"]):
            raise ValueError("volume_ul must use a washer volume increment and fit the plate with its residual")
        # Approximate a cycle by one third of the published 3-cycle, 300 uL timing bound.
        seconds = cycles * (self.parameters["wash_time_3x300_ul_s"] / 3)
        return self._start_job("wash", now_s, seconds, {"cycles": cycles, "volume_ul": volume_ul})

    @staticmethod
    def _drain(well, residual):
        retained = min(well.volume_ul, residual)
        fraction = retained / well.volume_ul if well.volume_ul else 0.0
        kept, _ = sample_state.split(well.components, 1.0 - fraction)
        return sample_state.drained(well, volume_ul=retained, dye_nmol=well.dye_nmol * fraction,
                                    components=kept, droplet_ul=0.0, inhomogeneity=0.0, strata=(),
                                    bubble_ul=0.0, bubble_position="", lateral_contrast=0.0)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("verify_manifold_nozzles", "maintenance_flush", "prime_manifold"):
            from labdojo.simulator import plate_official_ops as _ops
            return _ops.washer_effect_official(self, job, elapsed_s, error)
        if error:
            return {}, {}
        cycles, volume = (job["parameters"][name] for name in ("cycles", "volume_ul"))
        residual = self.parameters["max_residual_ul"]
        removed = {}
        for row in "ABCDEFGH":
            for column in range(1, 13):
                name = f"{row}{column}"
                before = self._plate.wells.get(name, Well(0, 0))
                if self.official_ops:
                    from labdojo.simulator import plate_official_ops as _ops
                    eff_res, eff_vol = _ops.washer_well_params(self, name, residual, volume, before.volume_ul)
                else:
                    eff_res, eff_vol = residual, volume
                well = self._drain(before, eff_res)
                for _ in range(cycles):
                    # Only explicitly registered wash-release rules detach surface-bound material. A rule
                    # named wash_release_in_well also sees the well's components at the start of the cycle
                    # (a layer that shields another, wash_controls version 2).
                    parts = {}
                    for key, item in well.components.items():
                        rules = sample_state.component_type(key).rules
                        if "wash_release_in_well" in rules:
                            parts[key] = rules["wash_release_in_well"](item, well.components)
                            continue
                        release = rules.get("wash_release")
                        parts[key] = release(item) if release else item
                    temperature = sample_state.mix_temperature(
                        well.volume_ul, well.temperature_c, eff_vol, self.parameters["buffer_temperature_c"])
                    filled = replace(well, volume_ul=well.volume_ul + eff_vol, components=parts,
                                     temperature_c=temperature)
                    well = self._drain(filled, eff_res)
                self._plate.wells[name] = well
                if before.volume_ul or before.components:
                    removed[name] = {"volume_ul": before.volume_ul + eff_vol * cycles - well.volume_ul,
                                     "dye_nmol": before.dye_nmol - well.dye_nmol,
                                     "components": {key: item.amount - well.amount(key)
                                                    for key, item in before.components.items()}}
        count = len(self._plate.wells)
        return {"cycles_completed": cycles, "wells_washed": count, "buffer_used_ul": volume * cycles * count}, {
            "removed_by_well": removed,
            "waste_ul": sum(entry["volume_ul"] for entry in removed.values())
            + (count - len(removed)) * (volume * cycles - residual),
        }


class RGBImager(PlateDevice):
    """One 8 by 8 RGB field per exposure. Optical and noise parameters are illustrative."""

    LINEAGE_ROLE = "inert"  # lineage (Workcell.lineage_gaps): reads only

    key = "rgb_imager"
    faults = ("capture_failed",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        inst = instance or {}
        self._white_balance_calibrated = False
        self._focus_locked = False
        self._white_balance_elapsed_s = 0.0
        self._white_level_offset_dn = float(
            inst.get("white_level_offset_dn", _op("rgb_imager.default_white_level_offset_dn"))
        )

    def _effective_white_offset_dn(self):
        if not self.official_ops or self._white_balance_calibrated:
            return 0.0
        required_s = _op("rgb_imager.white_balance_duration_s")
        remaining = max(0.0, 1.0 - self._white_balance_elapsed_s / required_s)
        return self._white_level_offset_dn * remaining

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "white_balance_calibrated": self._white_balance_calibrated,
            "focus_locked": self._focus_locked,
        }

    def load_plate(self, plate):
        out = super().load_plate(plate)
        if self.official_ops:
            self._focus_locked = False
            return self.inspect()
        return out

    def unload_plate(self):
        plate = super().unload_plate()
        if self.official_ops:
            self._focus_locked = False
        return plate

    def calibrate_white_balance(self, duration_s=None, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} calibrate_white_balance requires official_ops=True",
                                   "construct RGBImager with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"calibrate_white_balance is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        dur = (_op("rgb_imager.white_balance_duration_s") if duration_s is None
               else _finite(duration_s, "duration_s", minimum=1e-9))
        return self._start_job("calibrate_white_balance", now_s, dur, {"duration_s": dur})

    def autofocus_plate(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} autofocus_plate requires official_ops=True",
                                   "construct RGBImager with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"autofocus_plate is unavailable while {self.id} is {self._state}")
        now_s = self._check_time(now_s)
        if self._plate is None:
            raise OfficialOpsError("CarrierMissing", f"{self.id} has no plate loaded",
                                   "load a plate before autofocus_plate")
        self._require_plate()
        self._time_s = now_s
        self._focus_locked = True
        return {"plate_id": getattr(self._plate, "id", None), "focus_locked": True}

    def cancel(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} cancel requires official_ops=True",
                                   "construct RGBImager with official_ops=True")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def _check_parameters(self):
        super()._check_parameters()
        params = self.parameters
        if type(params["noise_dn"]) is not int or not 0 <= params["noise_dn"] <= 255:
            raise ValueError("noise_dn must be an integer between 0 and 255")
        _finite(params["white_level"], "white_level", minimum=0, maximum=255)
        for name in ("red_sensitivity", "green_sensitivity"):
            _finite(params[name], name, minimum=0)

    def start_capture(self, well, *, now_s=None):
        self._require_state("start_capture")
        self._require_plate()
        if self.official_ops and self._plate.seal != "none":
            raise OfficialOpsError(
                "PlateSealed",
                f"{self.id} cannot image sealed plate {getattr(self._plate, 'id', None)!r}",
                "peel the plate seal before capturing",
            )
        if not isinstance(well, str) or not WELL_NAME.fullmatch(well):
            raise ValueError("Capture requires one valid 96-well position")
        if "450" not in self._plate.extinction_per_mM_cm:
            raise ValueError("The dye needs a 450 nm extinction coefficient for RGB capture")
        seconds = _finite(self.parameters["seconds_per_capture"], "seconds_per_capture", minimum=1e-9)
        return self._start_job("start_capture", self._check_time(now_s), seconds, {"well": well})

    def capture_result(self, job_id):
        return self.job_result(job_id).get("result")

    def _effect(self, job, elapsed_s, error):
        if job["command"] == "calibrate_white_balance":
            required_s = _op("rgb_imager.white_balance_duration_s")
            if not error:
                self._white_balance_elapsed_s = min(required_s, self._white_balance_elapsed_s + max(0.0, elapsed_s))
                self._white_balance_calibrated = self._white_balance_elapsed_s >= required_s - 1e-6
            offset = self._effective_white_offset_dn()
            return (
                {"white_balance_calibrated": self._white_balance_calibrated, "elapsed_s": round(elapsed_s, 3)},
                {"white_balance_calibrated": self._white_balance_calibrated,
                 "effective_white_level_offset_dn": round(offset, 3)},
            )
        if error:
            return {}, {}
        if self.official_ops and elapsed_s < (job["expected_finish_s"] - job["started_s"]) - 1e-6:
            return {"well": job["parameters"]["well"], "cancelled": True}, {"cancelled_mid_capture": True}
        name = job["parameters"]["well"]
        well = self._plate.wells.get(name)
        # The two halves have equal area. Their mean optical density equals the bulk OD.
        depth_cm = _column(well) / self._plate.well_area_mm2 / 10 if well else 0.0
        od = (self._plate.extinction_per_mM_cm["450"] * _mean_concentration(well) * depth_cm
              if well else 0.0)
        # Each column integrates through the full depth. Redistributing dye vertically
        # leaves its column integral unchanged at fixed mass and cross-section.
        contrast = well.lateral_contrast if well else 0.0
        params = self.parameters
        sensitivity_rgb = (params["red_sensitivity"], params["green_sensitivity"], 1.0)
        noise = params["noise_dn"]
        offset = self._effective_white_offset_dn() if self.official_ops else 0.0
        blur = 0.0 if (not self.official_ops or self._focus_locked) else _op("rgb_imager.defocus_blend")
        rows = []
        if not self.official_ops or (offset == 0.0 and blur == 0.0):
            for _ in range(8):
                row = bytearray()
                for x in range(8):
                    local_od = od * (1 + (contrast if x < 4 else -contrast))
                    for sensitivity in sensitivity_rgb:
                        signal = params["white_level"] * 10 ** (-sensitivity * local_od) + self._rng.randint(-noise, noise)
                        row.append(max(0, min(255, round(signal))))
                rows.append(row.hex())
        else:
            left_ch, right_ch = [], []
            for sensitivity in sensitivity_rgb:
                sig_l = params["white_level"] * 10 ** (-sensitivity * (od * (1 + contrast)))
                sig_r = params["white_level"] * 10 ** (-sensitivity * (od * (1 - contrast)))
                sig_mean = 0.5 * (sig_l + sig_r)
                left_ch.append((1.0 - blur) * sig_l + blur * sig_mean + offset)
                right_ch.append((1.0 - blur) * sig_r + blur * sig_mean + offset)
            for _ in range(8):
                row = bytearray()
                for x in range(8):
                    base_rgb = left_ch if x < 4 else right_ch
                    for base in base_rgb:
                        signal = base + self._rng.randint(-noise, noise)
                        row.append(max(0, min(255, round(signal))))
                rows.append(row.hex())
        hidden = (
            {"white_balance_calibrated": self._white_balance_calibrated, "focus_locked": self._focus_locked,
             "effective_white_level_offset_dn": round(offset, 3), "defocus_blend": round(blur, 3)}
            if self.official_ops else {}
        )
        return {"well": name, "width": 8, "height": 8, "encoding": "rgb8-hex-rows", "rows": rows}, hidden


def _observe_cell_field(view, *, params, rng):
    cells = sample_state.CELLS
    adherent = view.amount(cells) * view.property(cells, "adherent_fraction")
    enhanced = sample_types.CELLS
    if view.amount(enhanced):
        adherent += view.amount(enhanced) * view.property(enhanced, "adherent_fraction")
    field = params["field_fraction"]
    mean = field * (adherent + params["background_count"])
    sampled = max(0.0, rng.gauss(mean, sqrt(mean * (1.0 - field)))) / field
    background = params["background_coverage"]
    coverage = background + (1.0 - background) * -expm1(-sampled / params["coverage_scale_cells"])
    limit = params["count_limit"]
    return {"confluence": round(coverage, params["coverage_decimals"]),
            "apparent_count": round(min(sampled, limit)), "count_saturated": sampled >= limit}


CELL_IMAGE = sample_state.Observation("cell_image", _observe_cell_field, reads=sample_types.CELL_TYPES)


class CellImager(PlateDevice):
    """One synthetic field per selected well, with the established plate-device job lifecycle."""

    LINEAGE_ROLE = "inert"  # lineage (Workcell.lineage_gaps): reads only

    key = "cell_imager"
    faults = ("capture_failed",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        if self.official_ops:
            from labdojo.simulator import cell_bead_official_ops as _cbo
            self._ops = _cbo.init_cell_imager_ops(instance, seed=seed)

    def _extra_view(self):
        if not self.official_ops:
            return {}
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_extra_view(self)

    def truth(self):
        base = super().truth()
        if not self.official_ops:
            return base
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return base | {"official_ops": _cbo.cell_imager_hidden(self)}

    def load_plate(self, plate):
        out = super().load_plate(plate)
        if self.official_ops:
            self._ops.update(autofocused=False, focal_offset_um=None)
            return self.inspect()
        return out

    def unload_plate(self):
        plate = super().unload_plate()
        if self.official_ops:
            self._ops.update(autofocused=False, focal_offset_um=None)
        return plate

    def open_tray(self, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_open_tray(self, OfficialOpsError, now_s=now_s)

    def close_tray(self, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_close_tray(self, OfficialOpsError, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_standby(self, OfficialOpsError, now_s=now_s)

    def autofocus_plate(self, wells=None, duration_s=30.0, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_autofocus(self, OfficialOpsError, wells=wells, duration_s=duration_s, now_s=now_s)

    def calibrate_illumination(self, duration_s=45.0, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_calibrate_illumination(self, OfficialOpsError, duration_s=duration_s, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import cell_bead_official_ops as _cbo
        return _cbo.cell_imager_cancel(self, OfficialOpsError, now_s=now_s)

    def _check_parameters(self):
        super()._check_parameters()
        for name in ("seconds_per_capture", "coverage_scale_cells", "field_fraction"):
            if _finite(self.parameters[name], name) <= 0:
                raise ValueError(f"{name} must be positive")
        _finite(self.parameters["field_fraction"], "field_fraction", maximum=1)
        _finite(self.parameters["background_count"], "background_count", minimum=0)
        _finite(self.parameters["background_coverage"], "background_coverage", minimum=0, maximum=1)
        limit = self.parameters["count_limit"]
        if type(limit) is not int or limit <= 0:
            raise ValueError("count_limit must be a positive integer")
        digits = self.parameters["coverage_decimals"]
        if type(digits) is not int or digits < 0:
            raise ValueError("coverage_decimals must be a nonnegative integer")

    def start_capture(self, wells, *, now_s=None):
        self._require_state("start_capture")
        if self.official_ops:
            from labdojo.simulator import cell_bead_official_ops as _cbo
            _cbo.cell_imager_check_capture(self, OfficialOpsError)
        self._require_plate()
        wells = tuple(wells)
        if (not wells or any(not isinstance(name, str) or not WELL_NAME.fullmatch(name) for name in wells)
                or len(set(wells)) != len(wells)):
            raise ValueError("Cell imaging requires distinct 96-well positions")
        return self._start_job("start_capture", self._check_time(now_s), self.parameters["seconds_per_capture"] * len(wells),
                               {"wells": wells})

    def _effect(self, job, elapsed_s, error):
        if self.official_ops:
            from labdojo.simulator import cell_bead_official_ops as _cbo
            return _cbo.cell_imager_effect(self, job, elapsed_s, error, CELL_IMAGE)
        if error:
            return {}, {}
        rows = [{"well": name, **CELL_IMAGE.observe(self._plate.wells.get(name), params=self.parameters, rng=self._rng)}
                for name in job["parameters"]["wells"]]
        return {"measurements": rows}, {}


DEVICE_TYPES = {cls.key: cls for cls in (PlateShaker, IncubatedShaker, PlateIncubator, Centrifuge, PlateSealer,
                                        PlatePeeler, PlateWasher, RGBImager, CellImager)}


def use_earlier_device_rules(workcell):
    """Give a workcell the plate-device rules of the task versions recorded before the vendor check (a spec without
    vendor_plate_devices): the assumed 180 mm plate rotor, also in the workcell's device record, and the earlier
    heated-shaker rules (IncubatedShaker.vendor_heater, without min_above_ambient_c in the device record). Call it
    once the plugin has installed its device classes."""
    for device_id, device in workcell.plate_devices.items():
        if isinstance(device, Centrifuge):
            device.parameters["plate_rotor_radius_mm"] = EARLIER_PLATE_ROTOR_RADIUS_MM
            workcell.devices[device_id]["parameters"]["plate_rotor_radius_mm"] = EARLIER_PLATE_ROTOR_RADIUS_MM
        elif isinstance(device, IncubatedShaker):
            device.vendor_heater = False
            # The earlier catalogue had no heater floor above room temperature: keep the recorded device view.
            workcell.devices[device_id]["parameters"].pop("min_above_ambient_c", None)


_XPEEL_MANUAL = "https://web.azenta.com/hubfs/azenta-files/resources/manuals-guides/440140-Xpeel-Manual.pdf"


def vendor_catalog(catalog):
    """The catalogue of the task versions with vendor_plate_devices (device_commands.InstrumentLayer): the XPeel
    without its parameter set and adhere time (no data on their effect, one fixed generic cycle), the centrifuge
    principle with the rotor radius and the rcf to rpm conversion, and the heated-shaker setpoint range. The
    earlier task versions keep instrument_assets.toml as it was, so their tools and manual stay unchanged."""
    p = {name: param.value for name, param in PARAMETERS.items()}
    radius_m = p["centrifuge.plate_rotor_radius_mm"] / 1000
    gravity = INLINE_PARAMETERS["centrifuge.standard_gravity_m_s2"]["value"]
    low_g = ceil(radius_m * (2 * pi * p["centrifuge.min_speed_rpm"] / 60) ** 2 / gravity * 1000) / 1000
    rpm_1000 = sqrt(1000 * gravity / radius_m) * 60 / (2 * pi)
    out = dict(catalog)

    def overlay(asset, **sections):
        entry = deepcopy(out[asset])
        for key, value in sections.items():
            entry[key] = (entry.get(key, {}) | value) if key == "manual" else value
        out[asset] = entry

    peeler = catalog["plate_peeler"]
    overlay("plate_peeler", settings={}, fidelity={
        "note": ("原厂参数集 1 至 8 对应起剥位置和速度，9 为用户配置，另有四档黏附时间。厂商只给定性的调试建议，没有这些参数"
                 "影响撕膜结果的数据，本工作站固定为一个通用循环（6 s），不开放参数集和黏附时间。故障恢复未经实测。"),
        "source": peeler.get("fidelity", {}).get("source", _XPEEL_MANUAL)}, manual={
        "principle": ("A heated roller bonds to the film at one edge during the adhere time and peels it off; liquid "
                      "that splashed onto the film leaves with it. The XPeel parameter sets (start position and speed) "
                      "and adhere times are tuned on the real instrument by trial for each plate and film; this "
                      "workcell runs one fixed generic cycle and offers no peel settings."),
        "limitations": ["The peel set, speed and adhere time are fixed: the vendor gives no data on how they change "
                        "the peel.", "The 6 s peel time is not measured."],
        "returns": {"peel": {"result.seal": peeler["manual"]["returns"]["peel"]["result.seal"]}}})
    centrifuge = catalog["centrifuge"]["manual"]
    overlay("centrifuge", manual={"principle": (
        f"The relative centrifugal force is RCF = r·ω²/g with the plate-rotor radius r = "
        f"{p['centrifuge.plate_rotor_radius_mm']:g} mm (Eppendorf S-4×750 plate bucket, flat-bottom microplate): "
        f"1000 ×g needs {rpm_1000:.0f} rpm, and the {p['centrifuge.min_speed_rpm']:g} rpm minimum speed gives "
        f"{low_g:g} ×g. The force and the time at speed decide how much of the droplets return. The rotor must be "
        "balanced: a run without a counterbalance trips the imbalance sensor at start."),
        "limitations": list(centrifuge.get("limitations", []))})
    shaker = catalog["incubated_shaker"]
    floor = f"room temperature + {p['incubated_shaker.min_above_ambient_c']:g} °C"
    overlay("incubated_shaker", settings=shaker["settings"] | {"temperature": shaker["settings"]["temperature"] | {
        "agent_description": (f"chamber setpoint of the next shake; the heater holds setpoints from {floor} to "
                              f"{p['incubated_shaker.max_temperature_c']:g} °C and rejects a lower one (the minimum "
                              "shown by describe_instruments is this workcell's; the manual shows the catalogue limits)")}},
        manual={"limitations": [
            "ramp_rate is recorded only; the chamber heats at a fixed default rate.", "Humidity is not controlled.",
            (f"The heater holds setpoints from {floor} to {p['incubated_shaker.max_temperature_c']:g} °C (IKA KS 4000 i "
             "control heating range RT +5 to 80 °C) and has no cooler: a lower setpoint is rejected, and the chamber "
             "never falls below room temperature. describe_instruments gives this workcell's minimum.")]})
    return out


def use_vendor_fidelity(workcell):
    """The fidelity resource of a workcell in a task version with vendor_plate_devices (vendor_catalog)."""
    note = vendor_catalog(load_catalog())["plate_peeler"]["fidelity"]
    for device_id, info in workcell.devices.items():
        if info["asset"] == "plate_peeler" and device_id in workcell.instrument_fidelity:
            workcell.instrument_fidelity[device_id] = dict(note)


def _ruled_devices(workcell):
    """The plate devices the plate-device rules govern: heated shakers, centrifuges and peelers."""
    return [device for device in workcell.plate_devices.values()
            if isinstance(device, (IncubatedShaker, Centrifuge, PlatePeeler))]


def vendor_rules(workcell):
    """Whether a workcell runs the versioned vendor-checked plate devices (vendor_plate_devices; the instrument
    layer then shows vendor_catalog): it holds a heated shaker, centrifuge or peeler, and neither
    use_earlier_device_rules nor use_unversioned_vendor_rules has marked its heated shaker (every task layout with
    these devices has one)."""
    devices = _ruled_devices(workcell)
    return bool(devices) and all(device.vendor_heater and device.room_floor for device in devices
                                 if isinstance(device, IncubatedShaker))


def use_unversioned_vendor_rules(workcell):
    """Give a workcell of a task version without vendor_plate_devices the vendor plate-device rules it ran with
    between 376e3bd and 01da5f2, before the vendor check was versioned: the 161 mm plate rotor and heated-shaker
    setpoints from room temperature + 5 C, but no room floor in the chamber air (IncubatedShaker.room_floor) and
    the earlier device record (instrument_assets.toml had no min_above_ambient_c then). The version keeps its own
    catalogue, prompt and XPeel settings. Only a replay selects these rules (record field plate_device_rules)."""
    for device_id, device in workcell.plate_devices.items():
        if isinstance(device, IncubatedShaker):
            device.room_floor = False
            workcell.devices[device_id]["parameters"].pop("min_above_ambient_c", None)


# Plate-device rules a run used (record field plate_device_rules, dye_benchmark.record_provenance): "earlier" is the
# 180 mm plate rotor and the 20 C setpoint floor (use_earlier_device_rules), "vendor" the 161 mm rotor and the
# heater from room temperature + 5 C. A task version with vendor_plate_devices runs only "vendor"; a version
# without it runs "earlier" by default, and "vendor" there means the rules it ran with between 376e3bd and
# 01da5f2 (use_unversioned_vendor_rules).
PLATE_DEVICE_RULES = ("earlier", "vendor")


def plate_device_rules(workcell):
    """The plate-device rules a built workcell runs ("earlier" or "vendor"), None without a heated shaker,
    centrifuge or peeler (the devices the rules govern)."""
    devices = _ruled_devices(workcell)
    if not devices:
        return None
    earlier = any(isinstance(device, IncubatedShaker) and not device.vendor_heater for device in devices) or any(
        isinstance(device, Centrifuge) and device.parameters["plate_rotor_radius_mm"] == EARLIER_PLATE_ROTOR_RADIUS_MM
        for device in devices)
    return "earlier" if earlier else "vendor"


def apply_plate_device_rules(workcell, spec):
    """The plate-device rules of a task version: vendor_plate_devices, else the earlier ones. A replay may name the
    rules its record ran with in the spec field plate_device_rules (PLATE_DEVICE_RULES); a version with
    vendor_plate_devices accepts only "vendor"."""
    rules = spec.get("plate_device_rules")
    if rules is not None and rules not in PLATE_DEVICE_RULES:
        raise ValueError(f"plate_device_rules must be one of {', '.join(PLATE_DEVICE_RULES)}, not {rules!r}")
    if spec.get("vendor_plate_devices"):
        if rules not in (None, "vendor"):
            raise ValueError("a task version with vendor_plate_devices has run only the vendor plate-device rules")
        use_vendor_fidelity(workcell)
    elif rules == "vendor":
        use_unversioned_vendor_rules(workcell)
    else:
        use_earlier_device_rules(workcell)


def vendor_limits_note(room):
    """Task-note line on the vendor limits of the incubated shaker and the plate centrifuge, for the task versions
    with vendor_plate_devices. `room` says what room temperature the heater starts from."""
    p = {name: param.value for name, param in PARAMETERS.items()}
    floor = f"room temperature + {p['incubated_shaker.min_above_ambient_c']:g} C"
    radius_m = p["centrifuge.plate_rotor_radius_mm"] / 1000
    low_g = radius_m * (2 * pi * p["centrifuge.min_speed_rpm"] / 60) ** 2 / INLINE_PARAMETERS["centrifuge.standard_gravity_m_s2"]["value"]
    return (f"Instrument limits (vendor manuals): the incubated shaker (IKA KS 4000 i control) only heats, from {floor} "
            f"to {p['incubated_shaker.max_temperature_c']:g} C ({room}); heated_shake rejects a lower temperature_c. "
            f"centrifuge_plate takes rcf_g from {ceil(low_g * 1000) / 1000:g} to {p['centrifuge.plate_rotor_max_rcf_g']:g} (Eppendorf "
            f"S-4x750 plate bucket, {p['centrifuge.plate_rotor_radius_mm']:g} mm radius).")


def device_types():
    # The nucleic acid and protein characterization instruments inherit PlateDevice (imported here, late, because
    # their modules import this one). With the protein classes a Workcell layout can place SEC, BLI and nanoDSF,
    # and the instrument layer reaches them like any other plate device.
    from labdojo.simulator.nucleic_acid_devices import MicrovolumeUV, RealTimePCR
    from labdojo.simulator.protein_characterization import DEVICES as PROTEIN_DEVICES

    return DEVICE_TYPES | {MicrovolumeUV.key: MicrovolumeUV, RealTimePCR.key: RealTimePCR} | PROTEIN_DEVICES


def load_catalog(path=ROOT / "instrument_assets.toml"):
    with Path(path).open("rb") as file:
        return tomllib.load(file)["instruments"]


def create_device(key, instance=None, *, seed=0, faults=None, catalog=None, official_ops=False):
    catalog = catalog if catalog is not None else load_catalog()
    cls = device_types()[key]
    if official_ops:
        return cls(catalog[key], instance, seed=seed, faults=faults, official_ops=True)
    return cls(catalog[key], instance, seed=seed, faults=faults)
