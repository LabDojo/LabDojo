"""Unified LabWorld adapters for Wave S2 Batch 2 SBS-native instruments.

Provides three ANSI/SLAS SBS 96-well native adapters sharing one ``LabWorld``,
one ``UnifiedLabClock``, and one ``LineageLog``:

1. ``WorldAuntyAdapter`` (``unchained_aunty``):
   High-throughput 96-well quartz SBS plate (8 uL/well) protein stability
   platform (15 to 95 C thermal ramp, 0.1 to 10 C/min) reusing the
   ``biophysics`` Uncle DSF + DLS/SLS kernel to quantify Tm, Tonset, Tagg,
   Tsize, and colloidal interaction parameter kD (mL/g), with zero 0-time
   pre-check truth oracles, <= 1e-9 four-dimensional conservation, and strict
   S2 DualView isolation.
2. ``WorldPeaqDscAutomatedAdapter`` (``malvern_peaqdsc_automated``):
   6-plate thermostated (4 to 40 C) SBS automated differential scanning
   calorimeter drawing 325 uL per scan into a 130 uL tantalum capillary cell
   (2 to 130 C, up to 240 C/h), reusing the ``biophysics`` two-state
   calorimetry kernel (Tm, dH, dCp, Tonset) plus an unwashed capillary cell
   carryover contamination trap, exact 325 uL waste lineage/conservation
   accounting, zero 0-time pre-check truth oracles, and strict S2 isolation.
3. ``WorldHte96ReactorAdapter`` (``hte_96well_reactor``):
   SBS 96-well Para-dox compression-sealed aluminum block reactor (1000 uL
   glass tubes, -78 to 150 C standard or 180 C high-pressure), reusing the
   ``synthesis`` kinetics kernel (``synthesis.constants.react``) and
   ``ReactionClock`` ProcessHook (``register_synthesis_reaction_hook``) with
   piecewise clock equivalence, safe cool-down, sampling into opt-in
   ``agilent_hplc1260`` (``allow_sbs_plates=True``), <= 1e-9 conservation,
   and strict S2 isolation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import ceil, exp, isfinite, sqrt
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator.biophysics.constants import PROTEIN, _p as biophysics_param
from labdojo.simulator.biophysics.instruments_calorimetry import integrate_heatflow
from labdojo.simulator.biophysics.instruments_optical import species as biophysics_species
from labdojo.simulator.biophysics.runtime import (
    eta_water_mpa_s,
    protein_fractions,
    theta_unfolded,
    unfolding_enthalpy_kj_mol,
)
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    TransactionReceipt,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
    check_station_load_guard,
    check_station_unload_guard,
)
from labdojo.simulator.labware import Carrier, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.synthesis.constants import (
    A as SYNTH_A,
    AB as SYNTH_AB,
    R as SYNTH_R,
    S as SYNTH_S,
    react as synth_react,
)
from labdojo.simulator.world_biophysics_family_adapter import (
    register_thermal_aggregation_hook,
)
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import SlotKey
from labdojo.simulator.world_synthesis_family_adapter import (
    register_synthesis_reaction_hook,
)


# ---------------------------------------------------------------------------
# Constants, Parameter Registry Table, and Declared Errors
# ---------------------------------------------------------------------------

SBS_BATCH2_ASSETS: tuple[str, ...] = (
    "unchained_aunty",
    "malvern_peaqdsc_automated",
    "hte_96well_reactor",
)

AUNTY_SLOTS: tuple[str, ...] = ("tray",)
PEAQDSC_SLOTS: tuple[str, ...] = (
    "plate_1",
    "plate_2",
    "plate_3",
    "plate_4",
    "plate_5",
    "plate_6",
)
HTE96_SLOTS: tuple[str, ...] = ("block",)

_SPEC_DOC_REF = "docs/design/sbs_plate_assets_spec.md"
_AUNTY_SPEC_SRC = f"Unchained Labs Aunty Official Brochure ({_SPEC_DOC_REF} sec 2.4)"
_PEAQDSC_SPEC_SRC = f"Malvern Panalytical MicroCal PEAQ-DSC Automated Spec Sheet ({_SPEC_DOC_REF} sec 2.5)"
_HTE96_SPEC_SRC = f"Analytical Sales Para-dox 96-Well Reactor Spec ({_SPEC_DOC_REF} sec 2.6)"

_K_BOLTZMANN_J_K = 1.380649e-23
_JOULES_PER_CAL = 4.184

PARAMETERS: dict[str, dict[str, Any]] = {
    # --- Unchained Labs Aunty ---
    "aunty.sample_volume_ul": {
        "value": 8.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty 96 孔石英 SBS 板单孔最小进样体积",
    },
    "aunty.temperature_range_c": {
        "range": [15.0, 95.0],
        "unit": "°C",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty 热扫描合法温度区间",
    },
    "aunty.ramp_rate_range_c_min": {
        "range": [0.1, 10.0],
        "unit": "°C/min",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty 升温速率合法区间",
    },
    "aunty.dls_sls_wavelength_nm": {
        "value": 660.0,
        "unit": "nm",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty DLS 与 SLS 散射激光波长",
    },
    "aunty.excitation_uv_nm": {
        "value": 280.0,
        "unit": "nm",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty 内源蛋白荧光激发波长",
    },
    "aunty.excitation_blue_nm": {
        "value": 470.0,
        "unit": "nm",
        "evidence": "spec",
        "source": _AUNTY_SPEC_SRC,
        "affects": "Aunty 外源染料荧光激发波长",
    },
    "aunty.scan_cadence_s": {
        "value": 60.0,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_AUNTY_SPEC_SRC}; full 96-well fluorescence + DLS + SLS readout every minute",
        "affects": "Aunty 整板单轮最小扫描周期",
    },
    "aunty.kd_scan_duration_s": {
        "value": 180.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Isothermal 96-well DLS concentration-series kD acquisition duration [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Aunty 恒温 kD 扩散相互作用参数测试耗时",
    },
    "aunty.default_kd_ml_g": {
        "value": 12.0,
        "unit": "mL/g",
        "evidence": "assumption",
        "source": f"Default colloidal diffusion interaction parameter kD for monomeric mAb formulation [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未显式指定 kd_ml_g 时蛋白扩散系数浓度斜率基准",
    },
    "aunty.dls_rh_rel_noise": {
        "value": 0.015,
        "unit": "1",
        "evidence": "assumption",
        "source": f"DLS hydrodynamic radius relative readout noise matching biophysics DLS kernel [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Aunty DLS 流体力学半径读数相对噪声",
    },
    "aunty.bcm_noise_nm": {
        "value": 0.15,
        "unit": "nm",
        "evidence": "assumption",
        "source": f"Fluorescence BCM readout noise matching biophysics Uncle DSF kernel [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Aunty 荧光重心波长（BCM）单点读数噪声",
    },
    # --- Malvern Panalytical MicroCal PEAQ-DSC Automated ---
    "peaqdsc.plate_capacity": {
        "value": 6,
        "unit": "plates",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 温控自动进样仓 96 孔板位总数",
    },
    "peaqdsc.autosampler_temp_range_c": {
        "range": [4.0, 40.0],
        "unit": "°C",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 自动进样仓温控合法范围",
    },
    "peaqdsc.sample_draw_volume_ul": {
        "value": 325.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 单次扫描自动吸样量（含流路死体积）",
    },
    "peaqdsc.active_cell_volume_ul": {
        "value": 130.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 钽合金毛细管有效量热池容积",
    },
    "peaqdsc.temperature_range_c": {
        "range": [2.0, 130.0],
        "unit": "°C",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 扫描量热合法温度区间",
    },
    "peaqdsc.scan_rate_range_c_h": {
        "range": [10.0, 240.0],
        "unit": "°C/h",
        "evidence": "spec",
        "source": f"{_PEAQDSC_SPEC_SRC}; up to 240 C/h (4.0 C/min)",
        "affects": "PEAQ-DSC Automated 升温扫描速率合法区间",
    },
    "peaqdsc.noise_ucal_c": {
        "value": 0.05,
        "unit": "µCal/°C",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 热容基线噪声水平",
    },
    "peaqdsc.tm_repeatability_sd_c": {
        "value": 0.08,
        "unit": "°C",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated Tm 重复性标准差上限",
    },
    "peaqdsc.enthalpy_rsd_max": {
        "value": 0.02,
        "unit": "1",
        "evidence": "spec",
        "source": _PEAQDSC_SPEC_SRC,
        "affects": "PEAQ-DSC Automated 解折叠焓 dH 相对标准差上限",
    },
    "peaqdsc.scan_overhead_s": {
        "value": 120.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Autosampler draw, capillary fill, and pre-scan thermal equilibration overhead [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "PEAQ-DSC Automated 单次扫描吸样与预平衡固定耗时",
    },
    "peaqdsc.wash_cycle_duration_s": {
        "value": 180.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Tantalum capillary cell detergent and buffer rinse cycle duration [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "PEAQ-DSC Automated 单次洗池周期耗时",
    },
    "peaqdsc.wash_buffer_per_cycle_ml": {
        "value": 2.0,
        "unit": "mL",
        "evidence": "assumption",
        "source": f"Capillary wash fluid volume consumed per wash_cell cycle [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "PEAQ-DSC Automated 单次洗池缓冲液/清洗液耗材计量",
    },
    "peaqdsc.default_delta_cp_kj_mol_k": {
        "value": 4.2,
        "unit": "kJ/(mol·K)",
        "evidence": "assumption",
        "source": f"Default globular protein unfolding heat capacity change dCp [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未显式指定 delta_cp_kj_mol_k 时蛋白解折叠热容差基准",
    },
    "peaqdsc.carryover_baseline_drift_ucal_c": {
        "value": 0.85,
        "unit": "µCal/°C",
        "evidence": "assumption",
        "source": f"Unwashed capillary cell fouling baseline drift per fouling index [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未洗池残留导致的热容基线漂移增量",
    },
    "peaqdsc.carryover_enthalpy_bias_frac": {
        "value": 0.18,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Unwashed capillary cell fouling relative apparent dH suppression per fouling index [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未洗池残留导致的表观解折叠焓 dH 畸变比例",
    },
    "peaqdsc.carryover_tm_shift_c": {
        "value": -0.65,
        "unit": "°C",
        "evidence": "assumption",
        "source": f"Unwashed capillary wall aggregate-nucleated apparent Tm shift per fouling index [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未洗池残留导致的表观 Tm 偏移量",
    },
    # --- Analytical Sales Para-dox 96-Well HTE Reactor ---
    "hte96.well_count": {
        "value": 96,
        "unit": "wells",
        "evidence": "spec",
        "source": _HTE96_SPEC_SRC,
        "affects": "HTE 96 孔平行反应器反应管位数量",
    },
    "hte96.max_well_volume_ul": {
        "value": 1000.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _HTE96_SPEC_SRC,
        "affects": "HTE 96 孔平行反应器单孔玻璃管最大标称容积（1 mL）",
    },
    "hte96.standard_temp_range_c": {
        "range": [-78.0, 150.0],
        "unit": "°C",
        "evidence": "spec",
        "source": _HTE96_SPEC_SRC,
        "affects": "HTE 96 孔铝块标准工作温度区间",
    },
    "hte96.high_pressure_max_temp_c": {
        "value": 180.0,
        "unit": "°C",
        "evidence": "spec",
        "source": _HTE96_SPEC_SRC,
        "affects": "HTE 96 孔高压版本最高额定工作温度",
    },
    "hte96.stir_rpm_range": {
        "range": [0.0, 1500.0],
        "unit": "rpm",
        "evidence": "assumption",
        "source": f"Tumble-stirrer magnetic stir-bar speed range for 96-well aluminum block [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "HTE 96 孔滚筒磁力搅拌转速合法范围",
    },
    "hte96.low_stir_mixing_threshold_rpm": {
        "value": 150.0,
        "unit": "rpm",
        "evidence": "assumption",
        "source": f"Minimum tumble-stirrer speed for full homogeneous mass transfer in 1 mL HTE tubes [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "低于此转速时触发传质受限衰减的搅拌阈值",
    },
    "hte96.low_stir_rate_factor": {
        "value": 0.72,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Effective kinetic rate multiplier when HTE reaction runs below mixing threshold [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未充分搅拌时表观反应动力学速率折减因子",
    },
    "hte96.unsealed_evap_temp_limit_c": {
        "value": 60.0,
        "unit": "°C",
        "evidence": "assumption",
        "source": f"Safe temperature ceiling without compression-torqued 4-bolt seal lid [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未锁紧压盖时允许运行的最高安全温度阈值",
    },
    "hte96.block_cooling_tau_s": {
        "value": 240.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Aluminum 96-well reactor block thermal relaxation time constant during active cool-down [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "HTE 96 孔铝块主动降温阶段热弛豫时间常数",
    },
    "hte96.unload_safe_temp_c": {
        "value": 50.0,
        "unit": "°C",
        "evidence": "assumption",
        "source": f"Safe block surface temperature ceiling for carrier unloading (aligned with synthesis TemperatureUnsafe 50 C) [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "HTE 96 孔铝块允许安全卸板的最高温度阈值",
    },
}

SBS_BATCH2_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType(
    {
        "DeviceBusy": "Instrument already has an active job; wait for completion or cancel it first.",
        "DeviceFaulted": "Instrument is in faulted state; call recover() before starting a new job.",
        "DoorClosed": "Instrument access door, tray, or compression lid must be open before loading or unloading.",
        "DoorOpen": "Close instrument access door, tray, or compression lid before starting a run.",
        "LidNotTorqued": "Compression lid must be torqued closed before heating above 60 C.",
        "TemperatureUnsafe": "Reactor block exceeds 50 C safe handling limit; run cool_down() before unloading.",
        "SlotEmpty": "Required SBS plate slot has no seated carrier.",
        "WrongFormat": "Carrier format or footprint is not accepted by this SBS-native slot.",
        "InvalidParameter": "Command parameter is outside the declared physical specification.",
        "NoActiveJob": "No running job exists on this instrument.",
        "NotFaulted": "Instrument is not faulted.",
        "CommandRejected": "Command cannot be executed in the current attachment or lifecycle state.",
    }
)


class SBSBatch2AdapterError(DeviceFault):
    """Declared public execution error raised by Wave S2 Batch 2 SBS adapters."""

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in SBS_BATCH2_DECLARED_ERRORS:
            raise AssertionError(f"undeclared Batch 2 adapter error_id {error_id!r}")
        super().__init__(error_id, message, fix=fix or SBS_BATCH2_DECLARED_ERRORS[error_id])


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _param(name: str) -> Any:
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    if "range" in entry:
        return tuple(entry["range"])
    return tuple(entry["choices"])


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _series(values: Sequence[float], digits: int = 5) -> list[float]:
    return [round(float(v), digits) for v in values]


def _moving_average(values: Sequence[float], half_window: int = 1) -> list[float]:
    n = len(values)
    out: list[float] = []
    for i in range(n):
        lo = max(0, i - half_window)
        hi = min(n, i + half_window + 1)
        out.append(sum(values[lo:hi]) / float(hi - lo))
    return out


def _onset_temp(temps: Sequence[float], values: Sequence[float], fraction: float) -> float | None:
    if len(temps) < 2 or len(temps) != len(values):
        return None
    lo, hi = min(values), max(values)
    span = hi - lo
    if span <= 1e-9:
        return None
    threshold = lo + fraction * span
    for i in range(1, len(values)):
        if values[i] >= threshold:
            v0, v1 = values[i - 1], values[i]
            if abs(v1 - v0) <= 1e-12:
                return float(temps[i])
            alpha = max(0.0, min(1.0, (threshold - v0) / (v1 - v0)))
            return float(temps[i - 1]) + alpha * (float(temps[i]) - float(temps[i - 1]))
    return None


def _require_finite_float(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SBSBatch2AdapterError("InvalidParameter", f"{name} must be a finite number, got {type(value).__name__}")
    val = float(value)
    if not isfinite(val):
        raise SBSBatch2AdapterError("InvalidParameter", f"{name} must be finite, got {value!r}")
    return val


def _require_in_range(value: Any, *, name: str, lo: float, hi: float) -> float:
    val = _require_finite_float(value, name=name)
    if val < lo or val > hi:
        raise SBSBatch2AdapterError(
            "InvalidParameter",
            f"{name}={val} is outside valid range [{lo}, {hi}]",
        )
    return val


def _require_positive_int(value: Any, *, name: str, lo: int = 1, hi: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SBSBatch2AdapterError("InvalidParameter", f"{name} must be an integer, got {type(value).__name__}")
    if value < lo or (hi is not None and value > hi):
        bound = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
        raise SBSBatch2AdapterError("InvalidParameter", f"{name}={value} is outside valid range {bound}")
    return int(value)


def _split_well_exact(well: Well, take_ul: float) -> tuple[Well, float, dict[str, tuple[str, float]]]:
    """Proportionally split ``take_ul`` from ``well`` with exact conservation of dye and all components."""
    if take_ul <= 0.0 or well.volume_ul <= 0.0:
        return well, 0.0, {}
    actual_ul = min(float(take_ul), float(well.volume_ul))
    frac = actual_ul / float(well.volume_ul)
    rem_vol = max(0.0, float(well.volume_ul) - actual_ul)
    taken_dye = float(well.dye_nmol) * frac
    rem_dye = max(0.0, float(well.dye_nmol) - taken_dye)

    rem_components: dict[str, ss.ComponentState] = {}
    taken_components: dict[str, tuple[str, float]] = {}
    for comp_name, comp in well.components.items():
        amt = float(comp.amount)
        taken_amt = amt * frac
        rem_amt = max(0.0, amt - taken_amt)
        unit = ss.component_type(comp_name).unit if comp_name in ss.REGISTRY else "unit"
        if taken_amt > 0.0:
            taken_components[comp_name] = (unit, taken_amt)
        if rem_amt > 0.0:
            rem_components[comp_name] = replace(comp, amount=rem_amt)

    rem_well = replace(
        well,
        volume_ul=rem_vol,
        dye_nmol=rem_dye,
        components=rem_components,
    )
    return rem_well, taken_dye, taken_components


def _record_waste_draw(
    world: LabWorld,
    *,
    device_id: str,
    carrier_id: str,
    well_name: str,
    settled_well: Well,
    op: str,
    taken_ul: float,
    taken_dye: float,
    taken_components: Mapping[str, tuple[str, float]],
    waste_ledger: dict[str, float],
    extra_params: Mapping[str, Any] | None = None,
) -> None:
    """Record destructive liquid draw into ``world.lineage`` and device ``waste_ledger``."""
    waste_ledger["liquid_ul"] = waste_ledger.get("liquid_ul", 0.0) + float(taken_ul)
    if taken_dye > 0.0:
        waste_ledger[ss.DYE] = waste_ledger.get(ss.DYE, 0.0) + float(taken_dye)
    for comp_name, (_unit, amt) in taken_components.items():
        waste_ledger[comp_name] = waste_ledger.get(comp_name, 0.0) + float(amt)

    log = world.lineage
    if log is None or taken_ul <= 0.0:
        return
    src_sid = lin.held(
        log,
        carrier_id,
        well_name,
        settled_well,
        time_s=float(world.time_s),
        origin="plate",
        visible=log.agent_view,
    )
    params = {"op": op, "well": well_name, "drawn_ul": float(taken_ul)}
    if extra_params:
        params.update(extra_params)
    ev = log.record(
        "consume",
        instrument=device_id,
        time_s=float(world.time_s),
        inputs=((src_sid, float(taken_ul)),),
        outputs=(),
        params=params,
        loss_ul=float(taken_ul),
    )
    if taken_dye > 0.0:
        log.record_component_receipt(ev.seq, src_sid, "waste", ss.DYE, "nmol", float(taken_dye))
    for comp_name, (unit, amt) in taken_components.items():
        if amt > 0.0:
            log.record_component_receipt(ev.seq, src_sid, "waste", comp_name, unit, float(amt))


@dataclass
class _ActiveBatch2Job:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]
    slot_temps: dict[str, float | None]


# ---------------------------------------------------------------------------
# Shared Base Class for Wave S2 Batch 2 SBS-Native Adapters
# ---------------------------------------------------------------------------


class _WorldSBSBatch2Base:
    """Common ``CarrierHost`` + ``CarrierSlotGuard`` + ``DualView`` + deadline base for Batch 2 adapters."""

    ASSET_ID: str = ""
    DEFAULT_LABEL: str = ""
    SLOT_NAMES: tuple[str, ...] = ()
    ACCESS_FIELD: str = "door_open"
    ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96",)

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._asset_id: str = self.ASSET_ID
        self._device_id: str = _check_nonempty_str(device_id or self.ASSET_ID, name="device_id")
        self._label: str = _check_nonempty_str(label or self.DEFAULT_LABEL, name="label")
        self._seed: int = int(seed)
        self._rng: Random = Random(self._seed)
        self._ambient_c: float = _require_finite_float(ambient_c, name="ambient_c")

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._last_step_s: float = 0.0
        self._job_counter: int = 0
        self._active_job: _ActiveBatch2Job | None = None
        self._access_open: bool = False

        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self.ACCEPTED_FORMATS,
                allow_while_running=False,
                require_access_open=True,
                access_field=self.ACCESS_FIELD,
                allow_unload_while_faulted=False,
            )
            for slot_id in self.SLOT_NAMES
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self.SLOT_NAMES}
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._truth_jobs: dict[str, dict[str, Any]] = {}
        self._consumable_ledger: dict[str, float] = {}
        self._waste_ledger: dict[str, float] = {}

        self._public_meta: dict[str, Any] = _copy_plain_public_value(
            dict(public_meta or {}),
            path=f"sbs_batch2.{self._device_id}.public_meta",
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(hidden_meta)

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ world lifecycle

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        if self._active_job is not None and slot_id in self._active_job.slot_temps:
            temp = self._active_job.slot_temps[slot_id]
            return Conditions(temperature_c=temp)
        return Conditions(temperature_c=self._ambient_c)

    def _on_attach_hooks(self, world: LabWorld) -> None:
        """Subclass hook called right after registering on ``world``."""
        return

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SBSBatch2AdapterError(
                "CommandRejected",
                f"Adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SBSBatch2AdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered another device under {self._device_id!r}",
                )
            slot_keys = tuple((self._device_id, s) for s in self.SLOT_NAMES)
        else:
            slot_keys = world.register_device(
                self._device_id,
                self,
                conditions=lambda slot_id: self._slot_condition_provider(slot_id),
            )
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = float(world.time_s)
        self._on_attach_hooks(world)
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise SBSBatch2AdapterError(
                "CommandRejected",
                f"Adapter {self._device_id!r} is not attached to a LabWorld",
            )
        return self._world

    def _notify_slot_conditions(self, slots: Sequence[str] | None = None) -> None:
        if not self.attached or self._world is None:
            return
        targets = tuple(self.SLOT_NAMES) if slots is None else tuple(slots)
        for slot_id in targets:
            if self._world.occupant((self._device_id, slot_id)) is not None:
                self._world.notify_condition_change((self._device_id, slot_id))

    # ------------------------------------------------------------------ properties

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def label(self) -> str:
        return self._label

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def attached(self) -> bool:
        return (
            self._world is not None
            and self._world.has_device(self._device_id)
            and self._world.get_device(self._device_id) is self
        )

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_keys if self.attached else ()

    @property
    def accepted_formats(self) -> tuple[str, ...]:
        return self.ACCEPTED_FORMATS

    @property
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType({s: self.carrier_at(s) for s in self.SLOT_NAMES})

    def position_names(self) -> tuple[str, ...]:
        return self.SLOT_NAMES

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[s] for s in self.SLOT_NAMES)

    def carrier_at(self, slot_id: str) -> str | None:
        if slot_id not in self._capabilities:
            raise KeyError(f"Unknown slot {slot_id!r} on {self._device_id}")
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, slot_id))
        return self._positions[slot_id]

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        cid = self.carrier_at(slot_id)
        if cid is None:
            raise SBSBatch2AdapterError("SlotEmpty", f"{self._device_id}.{slot_id} has no seated plate")
        return world.get_carrier(cid)

    # ------------------------------------------------------------------ CarrierSlotGuard

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._capabilities:
            raise DeviceFault(
                "InvalidParameter",
                f"Unknown slot {slot_id!r} on {self._device_id}",
                f"use one of {', '.join(self.SLOT_NAMES)}",
            )
        if carrier.footprint != "sbs":
            raise DeviceFault(
                "WrongFormat",
                f"{self._device_id}.{slot_id} accepts SBS-footprint carriers only, not {carrier.footprint!r}",
                "use an ANSI/SLAS SBS 96-well microplate",
            )
        check_station_load_guard(self._device_id, self._capabilities[slot_id], self.inspect(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._capabilities:
            raise DeviceFault(
                "InvalidParameter",
                f"Unknown slot {slot_id!r} on {self._device_id}",
                f"use one of {', '.join(self.SLOT_NAMES)}",
            )
        check_station_unload_guard(self._device_id, self._capabilities[slot_id], self.inspect(), carrier)

    accept_load = check_load
    accept_unload = check_unload

    def on_carrier_loaded(self, slot_id: str, carrier_id: str) -> None:
        self._positions[slot_id] = carrier_id

    def on_carrier_unloaded(self, slot_id: str, carrier_id: str) -> None:
        if self._positions.get(slot_id) == carrier_id:
            self._positions[slot_id] = None

    # ------------------------------------------------------------------ access controls

    def _check_idle_for_access(self) -> None:
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch2AdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and access interlock is locked",
            )
        if self._state == "faulted":
            raise SBSBatch2AdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted; call recover() first",
            )

    def open_access(self) -> dict[str, Any]:
        self._check_idle_for_access()
        self._access_open = True
        return self.inspect()

    def close_access(self) -> dict[str, Any]:
        self._check_idle_for_access()
        self._access_open = False
        return self.inspect()

    def load_plate(
        self,
        carrier_id: str,
        slot_id: str | None = None,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ):
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_slot = slot_id or self.SLOT_NAMES[0]
        return world.move_carrier(
            cid,
            (self._device_id, target_slot),
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_plate(
        self,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        slot_id: str | None = None,
        transfer_id: str | None = None,
    ):
        world = self._require_world()
        src_slot = slot_id or self.SLOT_NAMES[0]
        carrier = self._confirmed_carrier(src_slot)
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=(self._device_id, src_slot),
        )

    # ------------------------------------------------------------------ job admission & settlement

    def _require_ready_for_job(self) -> LabWorld:
        world = self._require_world()
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch2AdapterError("DeviceBusy", f"{self._device_id} already has an active job")
        if self._state == "faulted":
            raise SBSBatch2AdapterError("DeviceFaulted", f"{self._device_id} is faulted")
        if self._access_open:
            raise SBSBatch2AdapterError(
                "DoorOpen",
                f"{self._device_id} {self.ACCESS_FIELD} is open; close access before starting a run",
            )
        return world

    def _validate_wells(self, carrier: Carrier, wells: Sequence[str] | None) -> tuple[str, ...]:
        valid = set(carrier.format_spec.well_names)
        if wells is None:
            return tuple(carrier.format_spec.well_names)
        if isinstance(wells, (str, bytes)):
            raise SBSBatch2AdapterError("InvalidParameter", "wells must be a sequence of well names, not a string")
        parsed: list[str] = []
        seen: set[str] = set()
        for raw in wells:
            wn = _check_nonempty_str(str(raw), name="well")
            if wn not in valid:
                raise SBSBatch2AdapterError(
                    "InvalidParameter",
                    f"Well {wn!r} is not valid for carrier format {carrier.format!r}",
                )
            if wn not in seen:
                seen.add(wn)
                parsed.append(wn)
        if not parsed:
            raise SBSBatch2AdapterError("InvalidParameter", "wells sequence must not be empty")
        return tuple(parsed)

    def _admit_timed_job(
        self,
        *,
        op: str,
        duration_s: float,
        plan: dict[str, Any],
        public_params: dict[str, Any],
        slot_temps: Mapping[str, float | None] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_world()
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SBSBatch2AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        started_s = float(world.time_s)
        expected_finish_s = started_s + dur
        deadline_us = max(world.time_us + 1, seconds_to_us(expected_finish_s))
        if deadline_us > MAX_TIME_US:
            raise SBSBatch2AdapterError("InvalidParameter", "job deadline exceeds simulator horizon")

        self._job_counter += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}:job-{self._job_counter}"
        ctx = _ActiveBatch2Job(
            job_id=jid,
            op=op,
            started_s=started_s,
            deadline_s=us_to_seconds(deadline_us),
            deadline_us=deadline_us,
            plan=plan,
            public_params=deepcopy(public_params),
            slot_temps=dict(slot_temps or {}),
        )
        self._active_job = ctx
        self._state = "running"
        self._last_step_s = max(self._last_step_s, started_s)
        self._notify_slot_conditions(list(ctx.slot_temps.keys()) or None)

        receipt = {
            "ok": True,
            "job_id": jid,
            "op": op,
            "status": "running",
            "started_s": started_s,
            "expected_finish_s": ctx.deadline_s,
            "finished_s": None,
            "elapsed_s": 0.0,
            "parameters": deepcopy(public_params),
            "error": None,
            "result": None,
        }
        self._public_jobs[jid] = deepcopy(receipt)
        try:
            world.admit_job(
                jid,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata={
                    "device_id": self._device_id,
                    "asset_id": self._asset_id,
                    "op": op,
                    "started_s": started_s,
                    "expected_finish_s": ctx.deadline_s,
                },
            )
        except BaseException:
            self._active_job = None
            self._state = "idle"
            self._public_jobs.pop(jid, None)
            self._notify_slot_conditions()
            raise
        return _copy_plain_public_value(receipt, path=f"sbs_batch2.{self._device_id}.admit.{jid}")

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        raise NotImplementedError

    def _on_job_settle(self, job: DeadlineJob, target_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id:
            return SettlementOutcome(status="completed")
        settled_s = us_to_seconds(target_us)
        try:
            pub_result, truth_extra = self._execute_settled_job(ctx, settled_s)
        except Exception as exc:
            self._active_job = None
            self._state = "faulted"
            self._fault_code = getattr(exc, "error_id", "SettlementError")
            self._last_step_s = max(self._last_step_s, settled_s)
            self._notify_slot_conditions()
            fail_rec = {
                "ok": False,
                "job_id": ctx.job_id,
                "op": ctx.op,
                "status": "failed",
                "started_s": ctx.started_s,
                "expected_finish_s": ctx.deadline_s,
                "finished_s": settled_s,
                "elapsed_s": max(0.0, settled_s - ctx.started_s),
                "parameters": deepcopy(ctx.public_params),
                "error": str(exc),
                "result": None,
            }
            self._public_jobs[ctx.job_id] = _copy_plain_public_value(
                fail_rec, path=f"sbs_batch2.{self._device_id}.fail.{ctx.job_id}"
            )
            self._truth_jobs[ctx.job_id] = {"error": str(exc), "op": ctx.op}
            return SettlementOutcome(status="failed", result=deepcopy(self._public_jobs[ctx.job_id]))

        self._active_job = None
        self._state = "idle"
        self._last_step_s = max(self._last_step_s, settled_s)
        self._notify_slot_conditions()

        done_rec = {
            "ok": True,
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "completed",
            "started_s": ctx.started_s,
            "expected_finish_s": ctx.deadline_s,
            "finished_s": settled_s,
            "elapsed_s": max(0.0, settled_s - ctx.started_s),
            "parameters": deepcopy(ctx.public_params),
            "error": None,
            "result": pub_result,
        }
        self._public_jobs[ctx.job_id] = _copy_plain_public_value(
            done_rec, path=f"sbs_batch2.{self._device_id}.done.{ctx.job_id}"
        )
        self._truth_jobs[ctx.job_id] = {
            "job_id": ctx.job_id,
            "op": ctx.op,
            "started_s": ctx.started_s,
            "finished_s": settled_s,
            "truth": deepcopy(truth_extra),
        }
        return SettlementOutcome(status="completed", result=deepcopy(self._public_jobs[ctx.job_id]))

    def cancel_job(self, job_id: str | None = None) -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None:
            raise SBSBatch2AdapterError("NoActiveJob", f"{self._device_id} has no running job")
        if job_id is not None and job_id != ctx.job_id:
            raise SBSBatch2AdapterError("InvalidParameter", f"Active job is {ctx.job_id!r}, not {job_id!r}")
        now_s = float(world.time_s)
        self._active_job = None
        self._state = "idle"
        self._last_step_s = max(self._last_step_s, now_s)
        self._notify_slot_conditions()
        try:
            world.cancel_job(ctx.job_id)
        except DeadlineError:
            pass
        rec = {
            "ok": False,
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "cancelled",
            "started_s": ctx.started_s,
            "expected_finish_s": ctx.deadline_s,
            "finished_s": now_s,
            "elapsed_s": max(0.0, now_s - ctx.started_s),
            "parameters": deepcopy(ctx.public_params),
            "error": "Job cancelled before settlement",
            "result": {"op": ctx.op, "cancelled": True, "duration_s": max(0.0, now_s - ctx.started_s)},
        }
        self._public_jobs[ctx.job_id] = _copy_plain_public_value(
            rec, path=f"sbs_batch2.{self._device_id}.cancel.{ctx.job_id}"
        )
        self._truth_jobs[ctx.job_id] = {"job_id": ctx.job_id, "op": ctx.op, "cancelled": True}
        return deepcopy(self._public_jobs[ctx.job_id])

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SBSBatch2AdapterError("NotFaulted", f"{self._device_id} is not faulted")
        self._state = "idle"
        self._fault_code = None
        self._notify_slot_conditions()
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        jid = _check_nonempty_str(job_id, name="job_id")
        if jid not in self._public_jobs:
            raise SBSBatch2AdapterError("InvalidParameter", f"Unknown job_id {jid!r} on {self._device_id}")
        return deepcopy(self._public_jobs[jid])

    def next_deadline_s(self) -> float | None:
        return None if self._active_job is None else self._active_job.deadline_s

    def step_to(self, target_time_s: float) -> list[SettlementEvent]:
        t = check_monotonic_time(self._last_step_s, target_time_s, device_id=self._device_id)
        self._last_step_s = t
        if self.attached and self._world is not None:
            return list(self._world.advance_to(t))
        return []

    # ------------------------------------------------------------------ DualView

    def _extra_public_fields(self) -> dict[str, Any]:
        return {}

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {}

    def inspect(self) -> dict[str, Any]:
        confirmed = {s: self.carrier_at(s) for s in self.SLOT_NAMES}
        occupied = {s: cid for s, cid in confirmed.items() if cid is not None}
        payload: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self._label,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_count": len(self.SLOT_NAMES),
            "slot_names": list(self.SLOT_NAMES),
            "accepted_formats": list(self.accepted_formats),
            self.ACCESS_FIELD: self._access_open,
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        payload.update(self._extra_public_fields())
        return _copy_plain_public_value(payload, path=f"sbs_batch2.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        pub = self.inspect()
        physical = {s: self.carrier_at(s) for s in self.SLOT_NAMES}
        hidden: dict[str, Any] = deepcopy(self._hidden_meta)
        hidden["physical_positions"] = physical
        hidden["consumable_ledger"] = dict(sorted(self._consumable_ledger.items()))
        hidden["waste_ledger"] = dict(sorted(self._waste_ledger.items()))
        hidden["job_ledger"] = deepcopy(self._truth_jobs)
        hidden.update(self._extra_hidden_fields())
        pub["hidden_meta"] = hidden
        return pub


# ---------------------------------------------------------------------------
# 1. unchained_aunty (Unchained Labs Aunty 96-Well DSF + DLS/SLS Platform)
# ---------------------------------------------------------------------------


class WorldAuntyAdapter(_WorldSBSBatch2Base):
    """Unchained Labs Aunty 96-well quartz SBS plate DSF + DLS/SLS adapter."""

    ASSET_ID = "unchained_aunty"
    DEFAULT_LABEL = "Unchained Labs Aunty"
    SLOT_NAMES = AUNTY_SLOTS
    ACCESS_FIELD = "tray_open"

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._scans_completed: int = 0
        self._scanned_plate_ids: set[str] = set()
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _on_attach_hooks(self, world: LabWorld) -> None:
        register_thermal_aggregation_hook(world, exist_ok=True)

    # Door/tray access aliases (supports door_node bindings and ergonomic calls).
    def open_tray(self) -> dict[str, Any]:
        return self.open_access()

    def close_tray(self) -> dict[str, Any]:
        return self.close_access()

    open_door = open_tray
    close_door = close_tray

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "scans_completed": self._scans_completed,
        }

    def run_tm_tagg(
        self,
        *,
        start_c: float = 25.0,
        end_c: float = 95.0,
        ramp_c_min: float = 1.0,
        wells: Sequence[str] | None = None,
        excitation_nm: float = 280.0,
        measure_dls: bool = True,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a 96-well DSF + SLS 660 nm (+ optional DLS 660 nm) thermal ramp.

        Zero 0-time pre-check truth oracle: validates only public state, tray
        interlock, seated SBS plate, temperature/ramp bounds, and well names.
        Well volume (< 8 uL) and protein content are evaluated only at settlement.
        """
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("tray")
        t_lo, t_hi = _param("aunty.temperature_range_c")
        r_lo, r_hi = _param("aunty.ramp_rate_range_c_min")
        t0 = _require_in_range(start_c, name="start_c", lo=t_lo, hi=t_hi)
        t1 = _require_in_range(end_c, name="end_c", lo=t_lo, hi=t_hi)
        if t1 <= t0:
            raise SBSBatch2AdapterError("InvalidParameter", f"end_c ({t1}) must exceed start_c ({t0})")
        rate = _require_in_range(ramp_c_min, name="ramp_c_min", lo=r_lo, hi=r_hi)
        ex_nm = _require_finite_float(excitation_nm, name="excitation_nm")
        valid_ex = (_param("aunty.excitation_uv_nm"), _param("aunty.excitation_blue_nm"))
        if ex_nm not in valid_ex:
            raise SBSBatch2AdapterError("InvalidParameter", f"excitation_nm must be one of {valid_ex}, got {ex_nm}")
        if not isinstance(measure_dls, bool):
            raise SBSBatch2AdapterError("InvalidParameter", "measure_dls must be a bool")

        target_wells = self._validate_wells(carrier, wells)
        duration_s = max(float(_param("aunty.scan_cadence_s")), ((t1 - t0) / rate) * 60.0)
        mid_temp_c = 0.5 * (t0 + t1)

        return self._admit_timed_job(
            op="run_tm_tagg",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "start_c": t0,
                "end_c": t1,
                "ramp_c_min": rate,
                "excitation_nm": ex_nm,
                "measure_dls": measure_dls,
            },
            public_params={
                "wells": list(target_wells),
                "start_c": t0,
                "end_c": t1,
                "ramp_c_min": rate,
                "excitation_nm": ex_nm,
                "measure_dls": measure_dls,
            },
            slot_temps={"tray": mid_temp_c},
            job_id=job_id,
        )

    def run_kd(
        self,
        wells: Sequence[str],
        *,
        temperature_c: float = 25.0,
        concentrations_mg_ml: Sequence[float] | Mapping[str, float] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start an isothermal DLS 660 nm diffusion interaction parameter (kD) assay.

        Accepts ``concentrations_mg_ml`` as caller-declared nominal concentrations
        (never reads true well concentrations to avoid S2/truth leakage).
        """
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("tray")
        t_lo, t_hi = _param("aunty.temperature_range_c")
        temp_c = _require_in_range(temperature_c, name="temperature_c", lo=t_lo, hi=t_hi)
        target_wells = self._validate_wells(carrier, wells)
        if len(target_wells) < 2:
            raise SBSBatch2AdapterError("InvalidParameter", "run_kd requires at least 2 wells for concentration series")

        nominal_concs: dict[str, float] | None = None
        if concentrations_mg_ml is not None:
            nominal_concs = {}
            if isinstance(concentrations_mg_ml, Mapping):
                for wn in target_wells:
                    if wn not in concentrations_mg_ml:
                        raise SBSBatch2AdapterError(
                            "InvalidParameter",
                            f"concentrations_mg_ml mapping is missing well {wn!r}",
                        )
                    c_val = _require_finite_float(concentrations_mg_ml[wn], name=f"concentrations_mg_ml[{wn}]")
                    if c_val <= 0.0:
                        raise SBSBatch2AdapterError("InvalidParameter", f"concentration for {wn!r} must be > 0")
                    nominal_concs[wn] = c_val
            else:
                seq = list(concentrations_mg_ml)
                if len(seq) != len(target_wells):
                    raise SBSBatch2AdapterError(
                        "InvalidParameter",
                        f"concentrations_mg_ml length ({len(seq)}) must match wells length ({len(target_wells)})",
                    )
                for wn, raw_c in zip(target_wells, seq):
                    c_val = _require_finite_float(raw_c, name=f"concentrations_mg_ml[{wn}]")
                    if c_val <= 0.0:
                        raise SBSBatch2AdapterError("InvalidParameter", f"concentration for {wn!r} must be > 0")
                    nominal_concs[wn] = c_val

        duration_s = float(_param("aunty.kd_scan_duration_s"))
        return self._admit_timed_job(
            op="run_kd",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "temperature_c": temp_c,
                "nominal_concs": nominal_concs,
            },
            public_params={
                "wells": list(target_wells),
                "temperature_c": temp_c,
                "has_nominal_concentrations": nominal_concs is not None,
            },
            slot_temps={"tray": temp_c},
            job_id=job_id,
        )

    def _compute_dls_at_temp(
        self,
        item: ss.ComponentState | None,
        volume_ul: float,
        temp_c: float,
        *,
        kd_override_ml_g: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Compute DLS 660 nm metrics reusing biophysics ``species`` and Stokes-Einstein diffusion."""
        eta_mpa_s = float(eta_water_mpa_s(temp_c))
        eta_pa_s = eta_mpa_s * 1e-3
        temp_k = temp_c + 273.15
        rh_rel_noise = float(_param("aunty.dls_rh_rel_noise"))

        if item is None or float(item.amount) <= 0.0 or volume_ul <= 0.0:
            return (
                {
                    "dls_status": "no_particles",
                    "z_average_nm": None,
                    "radius_nm": None,
                    "pdi": None,
                    "intensity_kcps": _round(max(1.0, 2.0 + self._rng.gauss(0.0, 0.3)), 4),
                    "viscosity_mpa_s": _round(eta_mpa_s, 4),
                    "diffusion_coeff_e7_cm2_s": None,
                },
                {
                    "true_z_average_nm": None,
                    "true_kd_ml_g": None,
                },
            )

        sp = biophysics_species(item, temp_c, volume_ul)
        if not sp:
            return (
                {
                    "dls_status": "no_particles",
                    "z_average_nm": None,
                    "radius_nm": None,
                    "pdi": None,
                    "intensity_kcps": _round(max(1.0, 2.0 + self._rng.gauss(0.0, 0.3)), 4),
                    "viscosity_mpa_s": _round(eta_mpa_s, 4),
                    "diffusion_coeff_e7_cm2_s": None,
                },
                {"true_z_average_nm": None, "true_kd_ml_g": None},
            )

        weights = [c * m for _, c, m, _, _ in sp]
        w_sum = sum(weights)
        inv_rh = sum(w / rh for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
        true_rh_nm = 1.0 / max(inv_rh, 1e-30)
        mean_sq = sum(w * ((1.0 / rh) - inv_rh) ** 2 for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
        pdi = min(1.0, max(0.005, mean_sq / max(inv_rh * inv_rh, 1e-30) + 0.02 + self._rng.gauss(0.0, 0.004)))

        conc_mg_ml = float(item.amount) / max(volume_ul * 1000.0, 1e-12)
        conc_g_ml = conc_mg_ml * 1e-3
        agg_frac = float(protein_fractions(item, temp_c)["aggregate"])
        stress_scale = float(item.properties.get("stress_scale", 1.0))
        if kd_override_ml_g is not None:
            base_kd = float(kd_override_ml_g)
        else:
            base_kd = float(_param("aunty.default_kd_ml_g")) - 15.0 * max(0.0, stress_scale - 1.0)
        effective_kd = base_kd - 40.0 * agg_frac

        # Stokes-Einstein D0 = kB * T / (6 * pi * eta * Rh), converted to 1e-7 cm^2/s (= 1e-11 m^2/s).
        rh_m = true_rh_nm * 1e-9
        d0_m2_s = _K_BOLTZMANN_J_K * temp_k / (6.0 * 3.141592653589793 * eta_pa_s * rh_m)
        d0_e7_cm2_s = d0_m2_s * 1e11
        kd_factor = max(0.15, 1.0 + effective_kd * conc_g_ml)
        noise = 1.0 + self._rng.gauss(0.0, rh_rel_noise)
        d_app_e7 = max(1e-4, d0_e7_cm2_s * kd_factor * noise)

        # Apparent hydrodynamic radius inferred from D_app (inverse of D_app).
        app_rh_nm = (_K_BOLTZMANN_J_K * temp_k / (6.0 * 3.141592653589793 * eta_pa_s * (d_app_e7 * 1e-11))) * 1e9
        intensity_kcps = max(5.0, w_sum * 1e-2 + self._rng.gauss(0.0, 1.0))

        return (
            {
                "dls_status": "ok",
                "z_average_nm": _round(2.0 * app_rh_nm, 4),
                "radius_nm": _round(app_rh_nm, 4),
                "pdi": _round(pdi, 4),
                "intensity_kcps": _round(intensity_kcps, 4),
                "viscosity_mpa_s": _round(eta_mpa_s, 4),
                "diffusion_coeff_e7_cm2_s": _round(d_app_e7, 5),
            },
            {
                "true_z_average_nm": round(2.0 * true_rh_nm, 4),
                "true_kd_ml_g": round(effective_kd, 4),
            },
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["carrier_id"])
        wells_view = world.clock.view(carrier.plate)
        min_vol_ul = float(_param("aunty.sample_volume_ul"))

        self._scans_completed += 1
        if carrier.id not in self._scanned_plate_ids:
            self._scanned_plate_ids.add(carrier.id)
            self._consumable_ledger["aunty_quartz_plates"] = (
                self._consumable_ledger.get("aunty_quartz_plates", 0.0) + 1.0
            )
        self._consumable_ledger["aunty_scans"] = self._consumable_ledger.get("aunty_scans", 0.0) + 1.0
        self._consumable_ledger["aunty_wells_scanned"] = (
            self._consumable_ledger.get("aunty_wells_scanned", 0.0) + float(len(plan["wells"]))
        )

        if ctx.op == "run_tm_tagg":
            t0, t1 = float(plan["start_c"]), float(plan["end_c"])
            steps = max(8, min(70, int(round(t1 - t0)) + 1))
            temps = [t0 + (t1 - t0) * k / max(1, steps - 1) for k in range(steps)]
            onset_frac = float(biophysics_param("uncle.onset_fraction"))
            bcm_noise = float(_param("aunty.bcm_noise_nm"))
            ex_shift = 0.0 if float(plan["excitation_nm"]) == 280.0 else 195.0

            pub_wells: list[dict[str, Any]] = []
            truth_wells: dict[str, dict[str, Any]] = {}

            for wn in plan["wells"]:
                well = wells_view.get(wn, Well(0.0, 0.0))
                if well.volume_ul < min_vol_ul:
                    pub_wells.append(
                        {
                            "well": wn,
                            "status": "insufficient_sample",
                            "tm_c": None,
                            "tonset_c": None,
                            "tagg_660_c": None,
                            "tsize_c": None,
                            "initial_z_average_nm": None,
                            "initial_radius_nm": None,
                            "initial_pdi": None,
                            "final_z_average_nm": None,
                            "temperature_c": [],
                            "bcm_nm": [],
                            "sls_660_kcps": [],
                        }
                    )
                    truth_wells[wn] = {
                        "status": "insufficient_sample",
                        "source_volume_ul": round(float(well.volume_ul), 4),
                        "true_tm_c": None,
                        "true_tonset_c": None,
                        "true_tagg_c": None,
                        "true_kd_ml_g": None,
                    }
                    continue

                item = well.components.get(PROTEIN)
                bcms: list[float] = []
                sls660: list[float] = []
                rh_profile: list[float] = []
                true_tm_c: float | None = float(item.properties["tm_c"]) if item is not None else None

                for temp_c in temps:
                    if item is not None and true_tm_c is not None:
                        unf = theta_unfolded(true_tm_c, temp_c)
                        bcm = (330.0 + ex_shift) + 18.0 * unf + self._rng.gauss(0.0, bcm_noise)
                        sp = biophysics_species(item, temp_c, well.volume_ul)
                        sls = sum(c * (m / 1e5) for _, c, m, _, _ in sp) * 800.0 + 50.0 + self._rng.gauss(0.0, 2.0)
                        if sp:
                            w_vals = [c * m for _, c, m, _, _ in sp]
                            w_sum = sum(w_vals)
                            inv_rh = sum(w / rh for w, (_, _, _, rh, _) in zip(w_vals, sp)) / max(w_sum, 1e-30)
                            rh_base = 1.0 / max(inv_rh, 1e-30)
                            rh_noise = 1.0 + self._rng.gauss(0.0, float(_param("aunty.dls_rh_rel_noise")))
                            rh_profile.append(max(0.1, rh_base * (1.0 + 3.2 * (unf ** 1.5)) * rh_noise))
                        else:
                            rh_profile.append(0.0)
                    else:
                        bcm = (330.0 + ex_shift) + self._rng.gauss(0.0, 0.5)
                        sls = 40.0 + self._rng.gauss(0.0, 2.0)
                        rh_profile.append(0.0)
                    bcms.append(bcm)
                    sls660.append(max(0.0, sls))

                smooth_bcm = _moving_average(bcms, 1)
                diffs = [smooth_bcm[i + 1] - smooth_bcm[i] for i in range(len(smooth_bcm) - 1)]
                peak_idx = max(range(len(diffs)), key=lambda i: diffs[i]) if diffs else 0
                tm_est = (
                    0.5 * (temps[peak_idx] + temps[peak_idx + 1])
                    if (item is not None and max(diffs, default=0.0) > 0.1)
                    else None
                )
                tonset_est = _onset_temp(temps, smooth_bcm, onset_frac) if tm_est is not None else None
                tagg_est = (
                    _onset_temp(temps, _moving_average(sls660, 1), onset_frac)
                    if item is not None
                    else None
                )

                tsize_est: float | None = None
                init_dls: dict[str, Any] = {
                    "z_average_nm": None,
                    "radius_nm": None,
                    "pdi": None,
                }
                final_z_avg: float | None = None
                dls_truth: dict[str, Any] = {"true_z_average_nm": None, "true_kd_ml_g": None}
                if plan["measure_dls"]:
                    well_kd_map = carrier.hidden_meta.get("well_kd_ml_g", {})
                    kd_ov = well_kd_map.get(wn) if isinstance(well_kd_map, Mapping) else None
                    init_dls, dls_truth = self._compute_dls_at_temp(item, well.volume_ul, t0, kd_override_ml_g=kd_ov)
                    final_dls, _ = self._compute_dls_at_temp(item, well.volume_ul, t1, kd_override_ml_g=kd_ov)
                    final_z_avg = final_dls["z_average_nm"]
                    if final_z_avg is not None and true_tm_c is not None:
                        final_unf = theta_unfolded(true_tm_c, t1)
                        final_z_avg = _round(float(final_z_avg) * (1.0 + 3.2 * (final_unf ** 1.5)), 4)
                    if item is not None and rh_profile and rh_profile[0] > 0.0:
                        thresh_rh = rh_profile[0] * 1.5
                        for tc, rh_val in zip(temps, rh_profile):
                            if rh_val >= thresh_rh:
                                tsize_est = tc
                                break

                pub_wells.append(
                    {
                        "well": wn,
                        "status": "ok" if item is not None else "no_protein",
                        "tm_c": _round(tm_est, 4),
                        "tonset_c": _round(tonset_est, 4),
                        "tagg_660_c": _round(tagg_est, 4),
                        "tsize_c": _round(tsize_est, 4),
                        "initial_z_average_nm": init_dls["z_average_nm"],
                        "initial_radius_nm": init_dls["radius_nm"],
                        "initial_pdi": init_dls["pdi"],
                        "final_z_average_nm": final_z_avg,
                        "temperature_c": _series(temps, 4),
                        "bcm_nm": _series(bcms, 5),
                        "sls_660_kcps": _series(sls660, 5),
                    }
                )
                truth_wells[wn] = {
                    "status": "ok" if item is not None else "no_protein",
                    "source_volume_ul": round(float(well.volume_ul), 4),
                    "true_tm_c": true_tm_c,
                    "true_tonset_c": _round(tonset_est, 4),
                    "true_tagg_c": _round(tagg_est, 4),
                    "true_z_average_nm": dls_truth["true_z_average_nm"],
                    "true_kd_ml_g": dls_truth["true_kd_ml_g"],
                }

            return (
                {
                    "op": "run_tm_tagg",
                    "start_c": t0,
                    "end_c": t1,
                    "ramp_c_min": float(plan["ramp_c_min"]),
                    "excitation_nm": float(plan["excitation_nm"]),
                    "duration_s": round(settled_s - ctx.started_s, 4),
                    "wells": pub_wells,
                },
                {"wells": truth_wells},
            )

        # run_kd isothermal DLS concentration series
        temp_c = float(plan["temperature_c"])
        nominal_concs: dict[str, float] | None = plan["nominal_concs"]
        pub_points: list[dict[str, Any]] = []
        truth_points: dict[str, dict[str, Any]] = {}
        reg_x: list[float] = []
        reg_y: list[float] = []

        for wn in plan["wells"]:
            well = wells_view.get(wn, Well(0.0, 0.0))
            if well.volume_ul < min_vol_ul:
                pub_points.append(
                    {
                        "well": wn,
                        "status": "insufficient_sample",
                        "nominal_concentration_mg_ml": nominal_concs[wn] if nominal_concs else None,
                        "dls_status": "insufficient_sample",
                        "z_average_nm": None,
                        "radius_nm": None,
                        "pdi": None,
                        "intensity_kcps": None,
                        "viscosity_mpa_s": _round(float(eta_water_mpa_s(temp_c)), 4),
                        "diffusion_coeff_e7_cm2_s": None,
                    }
                )
                truth_points[wn] = {
                    "status": "insufficient_sample",
                    "source_volume_ul": round(float(well.volume_ul), 4),
                    "true_kd_ml_g": None,
                }
                continue

            item = well.components.get(PROTEIN)
            well_kd_map = carrier.hidden_meta.get("well_kd_ml_g", {})
            kd_ov = well_kd_map.get(wn) if isinstance(well_kd_map, Mapping) else None
            dls_pub, dls_truth = self._compute_dls_at_temp(item, well.volume_ul, temp_c, kd_override_ml_g=kd_ov)
            nom_c = nominal_concs[wn] if nominal_concs is not None else None
            point = {
                "well": wn,
                "status": "ok" if dls_pub["dls_status"] == "ok" else "no_protein",
                "nominal_concentration_mg_ml": nom_c,
                **dls_pub,
            }
            pub_points.append(point)
            truth_points[wn] = {
                "status": point["status"],
                "source_volume_ul": round(float(well.volume_ul), 4),
                "true_z_average_nm": dls_truth["true_z_average_nm"],
                "true_kd_ml_g": dls_truth["true_kd_ml_g"],
            }
            if nom_c is not None and dls_pub["diffusion_coeff_e7_cm2_s"] is not None:
                reg_x.append(nom_c * 1e-3)  # g/mL
                reg_y.append(float(dls_pub["diffusion_coeff_e7_cm2_s"]))

        kd_est: float | None = None
        d0_est: float | None = None
        r_squared: float | None = None
        if len(reg_x) >= 2:
            mx = sum(reg_x) / len(reg_x)
            my = sum(reg_y) / len(reg_y)
            sxx = sum((x - mx) ** 2 for x in reg_x)
            if sxx > 1e-18:
                slope = sum((x - mx) * (y - my) for x, y in zip(reg_x, reg_y)) / sxx
                intercept = my - slope * mx
                if intercept > 1e-9:
                    d0_est = intercept
                    kd_est = slope / intercept
                    ss_tot = sum((y - my) ** 2 for y in reg_y)
                    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(reg_x, reg_y))
                    r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-18 else 1.0

        return (
            {
                "op": "run_kd",
                "temperature_c": temp_c,
                "duration_s": round(settled_s - ctx.started_s, 4),
                "kd_ml_g": _round(kd_est, 4),
                "d0_e7_cm2_s": _round(d0_est, 5),
                "fit_r_squared": _round(r_squared, 5),
                "wells": pub_points,
            },
            {
                "wells": truth_points,
                "true_kd_ml_g": next(
                    (pt["true_kd_ml_g"] for pt in truth_points.values() if pt.get("true_kd_ml_g") is not None),
                    None,
                ),
            },
        )


# ---------------------------------------------------------------------------
# 2. malvern_peaqdsc_automated (Malvern Panalytical MicroCal PEAQ-DSC Automated)
# ---------------------------------------------------------------------------


class WorldPeaqDscAutomatedAdapter(_WorldSBSBatch2Base):
    """6-plate thermostated SBS MicroCal PEAQ-DSC Automated adapter with wash-cell carryover physics."""

    ASSET_ID = "malvern_peaqdsc_automated"
    DEFAULT_LABEL = "Malvern MicroCal PEAQ-DSC Automated"
    SLOT_NAMES = PEAQDSC_SLOTS
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "kf_96_deep_well")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        autosampler_temp_c: float = 10.0,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        t_lo, t_hi = _param("peaqdsc.autosampler_temp_range_c")
        self._autosampler_temp_c: float = _require_in_range(
            autosampler_temp_c, name="autosampler_temp_c", lo=t_lo, hi=t_hi
        )
        self._scans_since_wash: int = 0
        self._wash_cycles_completed: int = 0
        self._total_scans_completed: int = 0
        # Hidden physical state (never exposed in inspect() or job_result()).
        self._cell_fouling_index: float = 0.0
        self._residual_protein_ug: float = 0.0
        self._last_wash_s: float = 0.0
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _on_attach_hooks(self, world: LabWorld) -> None:
        register_thermal_aggregation_hook(world, exist_ok=True)

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        return Conditions(temperature_c=self._autosampler_temp_c)

    def open_door(self) -> dict[str, Any]:
        return self.open_access()

    def close_door(self) -> dict[str, Any]:
        return self.close_access()

    def set_autosampler_temperature(self, temperature_c: float) -> dict[str, Any]:
        """Set the 6-plate thermostated autosampler compartment temperature (4 to 40 C)."""
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch2AdapterError("DeviceBusy", f"{self._device_id} is running")
        t_lo, t_hi = _param("peaqdsc.autosampler_temp_range_c")
        self._autosampler_temp_c = _require_in_range(temperature_c, name="temperature_c", lo=t_lo, hi=t_hi)
        self._notify_slot_conditions()
        return self.inspect()

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "autosampler_temp_c": self._autosampler_temp_c,
            "scans_since_wash": self._scans_since_wash,
            "wash_cycles_completed": self._wash_cycles_completed,
            "total_scans_completed": self._total_scans_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "dsc_cell_fouling_index": round(self._cell_fouling_index, 6),
            "dsc_residual_protein_ug": round(self._residual_protein_ug, 6),
            "dsc_last_wash_s": round(self._last_wash_s, 4),
            "dsc_carryover_baseline_drift_ucal_c": float(_param("peaqdsc.carryover_baseline_drift_ucal_c")),
            "dsc_carryover_enthalpy_bias_frac": float(_param("peaqdsc.carryover_enthalpy_bias_frac")),
            "dsc_carryover_tm_shift_c": float(_param("peaqdsc.carryover_tm_shift_c")),
        }

    def wash_cell(self, wash_cycles: int = 1, *, job_id: str | None = None) -> dict[str, Any]:
        """Run detergent/buffer rinse cycles on the 130 uL tantalum capillary cell."""
        self._require_ready_for_job()
        cycles = _require_positive_int(wash_cycles, name="wash_cycles", lo=1, hi=10)
        duration_s = float(cycles) * float(_param("peaqdsc.wash_cycle_duration_s"))
        return self._admit_timed_job(
            op="wash_cell",
            duration_s=duration_s,
            plan={"wash_cycles": cycles},
            public_params={"wash_cycles": cycles},
            job_id=job_id,
        )

    def run_scan(
        self,
        slot_id: str,
        well: str,
        *,
        start_c: float = 20.0,
        end_c: float = 110.0,
        scan_rate_c_h: float = 60.0,
        wash_after_scan: bool = False,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Draw 325 uL from ``slot_id``/``well`` into the 130 uL capillary cell and scan.

        Zero 0-time pre-check truth oracle: validates only public state, door
        interlock, seated SBS plate, well name, and temperature/rate bounds.
        Well volume (< 325 uL), protein content, and capillary fouling are
        resolved strictly at settlement.
        """
        self._require_ready_for_job()
        if slot_id not in self._capabilities:
            raise SBSBatch2AdapterError(
                "InvalidParameter",
                f"Unknown PEAQ-DSC plate slot {slot_id!r}; expected one of {', '.join(self.SLOT_NAMES)}",
            )
        carrier = self._confirmed_carrier(slot_id)
        wn = self._validate_wells(carrier, (well,))[0]

        t_lo, t_hi = _param("peaqdsc.temperature_range_c")
        r_lo, r_hi = _param("peaqdsc.scan_rate_range_c_h")
        t0 = _require_in_range(start_c, name="start_c", lo=t_lo, hi=t_hi)
        t1 = _require_in_range(end_c, name="end_c", lo=t_lo, hi=t_hi)
        if t1 <= t0:
            raise SBSBatch2AdapterError("InvalidParameter", f"end_c ({t1}) must exceed start_c ({t0})")
        rate = _require_in_range(scan_rate_c_h, name="scan_rate_c_h", lo=r_lo, hi=r_hi)
        if not isinstance(wash_after_scan, bool):
            raise SBSBatch2AdapterError("InvalidParameter", "wash_after_scan must be a bool")

        scan_s = ((t1 - t0) / rate) * 3600.0
        wash_s = float(_param("peaqdsc.wash_cycle_duration_s")) if wash_after_scan else 0.0
        duration_s = float(_param("peaqdsc.scan_overhead_s")) + scan_s + wash_s

        return self._admit_timed_job(
            op="run_scan",
            duration_s=duration_s,
            plan={
                "slot_id": slot_id,
                "carrier_id": carrier.id,
                "well": wn,
                "start_c": t0,
                "end_c": t1,
                "scan_rate_c_h": rate,
                "wash_after_scan": wash_after_scan,
            },
            public_params={
                "slot_id": slot_id,
                "well": wn,
                "start_c": t0,
                "end_c": t1,
                "scan_rate_c_h": rate,
                "wash_after_scan": wash_after_scan,
            },
            job_id=job_id,
        )

    def _apply_wash_reset(self, cycles: int, settled_s: float) -> float:
        buf_ml = float(cycles) * float(_param("peaqdsc.wash_buffer_per_cycle_ml"))
        self._cell_fouling_index = 0.0
        self._residual_protein_ug = 0.0
        self._scans_since_wash = 0
        self._wash_cycles_completed += cycles
        self._last_wash_s = settled_s
        self._consumable_ledger["peaqdsc_wash_cycles"] = (
            self._consumable_ledger.get("peaqdsc_wash_cycles", 0.0) + float(cycles)
        )
        self._consumable_ledger["peaqdsc_wash_buffer_ml"] = (
            self._consumable_ledger.get("peaqdsc_wash_buffer_ml", 0.0) + buf_ml
        )
        return buf_ml

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan

        if ctx.op == "wash_cell":
            cycles = int(plan["wash_cycles"])
            prev_fouling = float(self._cell_fouling_index)
            buf_ml = self._apply_wash_reset(cycles, settled_s)
            return (
                {
                    "op": "wash_cell",
                    "wash_cycles": cycles,
                    "wash_cycles_completed": self._wash_cycles_completed,
                    "buffer_volume_ml": round(buf_ml, 4),
                    "duration_s": round(settled_s - ctx.started_s, 4),
                },
                {
                    "cleared_fouling_index": round(prev_fouling, 6),
                    "dsc_wash_carryover_applied": False,
                },
            )

        # run_scan
        carrier = world.get_carrier(plan["carrier_id"])
        wn = str(plan["well"])
        t0, t1 = float(plan["start_c"]), float(plan["end_c"])
        rate_c_h = float(plan["scan_rate_c_h"])
        wash_after = bool(plan["wash_after_scan"])
        draw_ul = float(_param("peaqdsc.sample_draw_volume_ul"))
        active_cell_ul = float(_param("peaqdsc.active_cell_volume_ul"))

        has_well = wn in carrier.plate.wells
        well_now = world.clock.settle_wells(carrier.plate, (wn,))[wn] if has_well else Well(0.0, 0.0)
        if well_now.volume_ul < draw_ul:
            if has_well:
                world.clock.commit_settlements(carrier.plate)
            return (
                {
                    "op": "run_scan",
                    "slot_id": plan["slot_id"],
                    "well": wn,
                    "status": "insufficient_sample",
                    "drawn_volume_ul": 0.0,
                    "active_cell_volume_ul": active_cell_ul,
                    "tm_c": None,
                    "tonset_c": None,
                    "enthalpy_kj_mol": None,
                    "delta_cp_kj_mol_k": None,
                    "peak_cp_ucal_c": None,
                    "baseline_drift_ucal_c": None,
                    "wash_after_scan": wash_after,
                    "temperature_c": [],
                    "cp_profile_ucal_c": [],
                },
                {
                    "status": "insufficient_sample",
                    "source_volume_ul": round(float(well_now.volume_ul), 4),
                    "dsc_wash_carryover_applied": False,
                    "true_tm_c": None,
                    "true_enthalpy_kj_mol": None,
                    "true_delta_cp_kj_mol_k": None,
                },
            )

        # Exact proportional 325 uL withdrawal + waste lineage receipt.
        rem_well, taken_dye, taken_components = _split_well_exact(well_now, draw_ul)
        carrier.plate.wells[wn] = rem_well
        world.clock.commit_settlements(carrier.plate)
        _record_waste_draw(
            world,
            device_id=self._device_id,
            carrier_id=carrier.id,
            well_name=wn,
            settled_well=well_now,
            op="peaqdsc_scan",
            taken_ul=draw_ul,
            taken_dye=taken_dye,
            taken_components=taken_components,
            waste_ledger=self._waste_ledger,
            extra_params={"slot_id": plan["slot_id"], "start_c": t0, "end_c": t1, "scan_rate_c_h": rate_c_h},
        )
        self._total_scans_completed += 1
        self._consumable_ledger["peaqdsc_scans"] = self._consumable_ledger.get("peaqdsc_scans", 0.0) + 1.0

        item = well_now.components.get(PROTEIN)
        fouling_before = float(self._cell_fouling_index)
        carryover_applied = fouling_before > 1e-9
        noise_ucal = float(_param("peaqdsc.noise_ucal_c"))
        drift_per_foul = float(_param("peaqdsc.carryover_baseline_drift_ucal_c"))
        dh_bias_per_foul = float(_param("peaqdsc.carryover_enthalpy_bias_frac"))
        tm_shift_per_foul = float(_param("peaqdsc.carryover_tm_shift_c"))

        n_pts = max(41, min(221, int(round((t1 - t0) * 2.0)) + 1))
        temps = [t0 + (t1 - t0) * i / float(n_pts - 1) for i in range(n_pts)]
        dt_step = (t1 - t0) / float(n_pts - 1)
        baseline_drift = fouling_before * drift_per_foul + self._rng.gauss(0.0, noise_ucal * 0.4)

        if item is None or float(item.amount) <= 0.0:
            # Buffer/blank scan: flat baseline degraded by unwashed capillary carryover drift.
            cp_curve = [
                baseline_drift * ((tc - t0) / max(t1 - t0, 1.0)) + self._rng.gauss(0.0, noise_ucal)
                for tc in temps
            ]
            if wash_after:
                self._apply_wash_reset(1, settled_s)
            return (
                {
                    "op": "run_scan",
                    "slot_id": plan["slot_id"],
                    "well": wn,
                    "status": "buffer_only",
                    "drawn_volume_ul": draw_ul,
                    "active_cell_volume_ul": active_cell_ul,
                    "tm_c": None,
                    "tonset_c": None,
                    "enthalpy_kj_mol": 0.0,
                    "delta_cp_kj_mol_k": 0.0,
                    "peak_cp_ucal_c": _round(max(cp_curve), 4),
                    "baseline_drift_ucal_c": _round(baseline_drift, 4),
                    "wash_after_scan": wash_after,
                    "temperature_c": _series(temps, 3),
                    "cp_profile_ucal_c": _series(cp_curve, 5),
                },
                {
                    "status": "buffer_only",
                    "source_volume_ul": round(float(well_now.volume_ul), 4),
                    "dsc_wash_carryover_applied": carryover_applied,
                    "fouling_index_before_scan": round(fouling_before, 6),
                    "true_tm_c": None,
                    "true_enthalpy_kj_mol": 0.0,
                    "true_delta_cp_kj_mol_k": 0.0,
                },
            )

        # Protein two-state calorimetry reusing biophysics.runtime (theta_unfolded, unfolding_enthalpy_kj_mol).
        true_tm_c = float(item.properties["tm_c"])
        folded_frac = float(protein_fractions(item, t0)["native"])
        true_dh_kj_mol = float(unfolding_enthalpy_kj_mol(true_tm_c)) * folded_frac
        well_dcp_map = carrier.hidden_meta.get("well_delta_cp_kj_mol_k", {})
        base_dcp = (
            float(well_dcp_map[wn])
            if isinstance(well_dcp_map, Mapping) and wn in well_dcp_map
            else float(_param("peaqdsc.default_delta_cp_kj_mol_k"))
        )
        true_dcp_kj_mol_k = base_dcp * folded_frac
        mw_g_mol = float(biophysics_param("protein_a.molar_mass_g_mol"))

        conc_mg_ml = float(item.amount) / max(float(well_now.volume_ul) * 1000.0, 1e-12)
        # Moles of protein inside the 130 uL active tantalum capillary cell:
        # mass_g = conc_mg_ml * (active_cell_ul * 1e-6)
        moles_in_cell = (conc_mg_ml * (active_cell_ul * 1e-6)) / max(mw_g_mol, 1e-9)

        # Effective thermodynamic parameters under capillary fouling carryover.
        tm_eff = true_tm_c + fouling_before * tm_shift_per_foul + self._rng.gauss(0.0, 0.03)
        dh_mult = max(0.35, 1.0 - min(0.55, fouling_before * dh_bias_per_foul))
        dh_eff_kj_mol = true_dh_kj_mol * dh_mult * (1.0 + self._rng.gauss(0.0, 0.006))
        dcp_eff_kj_mol_k = true_dcp_kj_mol_k * (1.0 + 0.15 * fouling_before) * (1.0 + self._rng.gauss(0.0, 0.015))

        # Construct excess Cp thermogram in uCal/C (1 kJ = 1e9 / 4.184 uCal).
        kj_to_ucal = 1e9 / _JOULES_PER_CAL
        eps = 0.05
        excess_cp_ucal: list[float] = []
        raw_cp_ucal: list[float] = []
        for tc in temps:
            theta = theta_unfolded(tm_eff, tc)
            dtheta_dt = (theta_unfolded(tm_eff, tc + eps) - theta_unfolded(tm_eff, tc - eps)) / (2.0 * eps)
            unfolding_peak_ucal = moles_in_cell * dh_eff_kj_mol * dtheta_dt * kj_to_ucal
            step_dcp_ucal = moles_in_cell * dcp_eff_kj_mol_k * theta * kj_to_ucal
            drift_term = baseline_drift * ((tc - t0) / max(t1 - t0, 1.0))
            ex_val = unfolding_peak_ucal + self._rng.gauss(0.0, noise_ucal)
            excess_cp_ucal.append(ex_val)
            raw_cp_ucal.append(unfolding_peak_ucal + step_dcp_ucal + drift_term + self._rng.gauss(0.0, noise_ucal))

        # Integrate excess unfolding peak via biophysics.instruments_calorimetry.integrate_heatflow.
        zero_baseline = [0.0] * len(temps)
        peak_area_ucal, _corrected_cp, peak_idx_raw = integrate_heatflow(temps, excess_cp_ucal, zero_baseline)
        if moles_in_cell > 1e-18:
            dh_measured_kj_mol = (float(peak_area_ucal) / kj_to_ucal) / moles_in_cell
        else:
            dh_measured_kj_mol = 0.0

        peak_idx = int(peak_idx_raw) if peak_idx_raw is not None else 0
        tm_measured_c = float(temps[peak_idx])
        peak_cp = float(excess_cp_ucal[peak_idx])

        # Tonset: first temperature before peak reaching 5% of peak excess Cp.
        tonset_measured_c: float | None = None
        if peak_cp > 5.0 * noise_ucal:
            thresh = 0.05 * peak_cp
            for i in range(1, peak_idx + 1):
                if excess_cp_ucal[i] >= thresh:
                    v0, v1 = excess_cp_ucal[i - 1], excess_cp_ucal[i]
                    alpha = 0.0 if abs(v1 - v0) <= 1e-12 else max(0.0, min(1.0, (thresh - v0) / (v1 - v0)))
                    tonset_measured_c = float(temps[i - 1]) + alpha * dt_step
                    break

        # Measured dCp from post-transition minus pre-transition baseline step (subtracting drift bias).
        pre_slice = raw_cp_ucal[: max(3, n_pts // 10)]
        post_slice = raw_cp_ucal[-max(3, n_pts // 10) :]
        if moles_in_cell > 1e-18:
            step_ucal = (sum(post_slice) / len(post_slice)) - (sum(pre_slice) / len(pre_slice))
            dcp_measured_kj_mol_k = (step_ucal / kj_to_ucal) / moles_in_cell
        else:
            dcp_measured_kj_mol_k = 0.0

        # Update cell fouling state or run integrated post-scan wash.
        drawn_protein_ng = float(taken_components.get(PROTEIN, ("ng", 0.0))[1])
        drawn_protein_ug = drawn_protein_ng * 1e-3
        if wash_after:
            self._apply_wash_reset(1, settled_s)
        else:
            self._scans_since_wash += 1
            foul_increment = min(2.0, 0.5 + 0.5 * conc_mg_ml)
            self._cell_fouling_index = min(3.0, self._cell_fouling_index + foul_increment)
            self._residual_protein_ug += drawn_protein_ug * 0.02

        return (
            {
                "op": "run_scan",
                "slot_id": plan["slot_id"],
                "well": wn,
                "status": "ok",
                "drawn_volume_ul": draw_ul,
                "active_cell_volume_ul": active_cell_ul,
                "tm_c": _round(tm_measured_c, 4),
                "tonset_c": _round(tonset_measured_c, 4),
                "enthalpy_kj_mol": _round(dh_measured_kj_mol, 4),
                "delta_cp_kj_mol_k": _round(dcp_measured_kj_mol_k, 4),
                "peak_cp_ucal_c": _round(peak_cp, 4),
                "baseline_drift_ucal_c": _round(baseline_drift, 4),
                "wash_after_scan": wash_after,
                "temperature_c": _series(temps, 3),
                "cp_profile_ucal_c": _series(raw_cp_ucal, 5),
            },
            {
                "status": "ok",
                "source_volume_ul": round(float(well_now.volume_ul), 4),
                "dsc_wash_carryover_applied": carryover_applied,
                "fouling_index_before_scan": round(fouling_before, 6),
                "fouling_index_after_scan": round(self._cell_fouling_index, 6),
                "true_tm_c": round(true_tm_c, 4),
                "true_enthalpy_kj_mol": round(true_dh_kj_mol, 4),
                "true_delta_cp_kj_mol_k": round(true_dcp_kj_mol_k, 4),
            },
        )


# ---------------------------------------------------------------------------
# 3. hte_96well_reactor (Analytical Sales Para-dox 96-Well SBS Reactor)
# ---------------------------------------------------------------------------


class WorldHte96ReactorAdapter(_WorldSBSBatch2Base):
    """SBS 96-well Para-dox compression-sealed reactor reusing synthesis kinetics & ReactionClock."""

    ASSET_ID = "hte_96well_reactor"
    DEFAULT_LABEL = "Para-dox 96-Well HTE Reactor"
    SLOT_NAMES = HTE96_SLOTS
    ACCESS_FIELD = "lid_open"
    ACCEPTED_FORMATS = ("microplate_96", "kf_96_deep_well")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        high_pressure: bool = False,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(high_pressure, bool):
            raise TypeError("high_pressure must be a bool")
        self._high_pressure: bool = high_pressure
        self._lid_torqued: bool = True
        self._block_temperature_c: float = _require_finite_float(ambient_c, name="ambient_c")
        self._stir_rpm: float = 0.0
        self._runs_completed: int = 0
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _on_attach_hooks(self, world: LabWorld) -> None:
        register_synthesis_reaction_hook(world, exist_ok=True)

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        """Report ``Conditions()`` while a reactor job owns kinetics (no double-reaction), else block temp."""
        if self._active_job is not None and slot_id in self._active_job.slot_temps:
            return Conditions(temperature_c=self._active_job.slot_temps[slot_id])
        cond_t = max(-40.0, min(150.0, self._block_temperature_c))
        return Conditions(temperature_c=cond_t)

    @property
    def max_temperature_c(self) -> float:
        if self._high_pressure:
            return float(_param("hte96.high_pressure_max_temp_c"))
        return float(_param("hte96.standard_temp_range_c")[1])

    @property
    def min_temperature_c(self) -> float:
        return float(_param("hte96.standard_temp_range_c")[0])

    # Lid / compression seal interlocks & door aliases.
    def open_lid(self) -> dict[str, Any]:
        self._check_idle_for_access()
        self._lid_torqued = False
        self._access_open = True
        return self.inspect()

    def close_lid(self, *, torque: bool = True) -> dict[str, Any]:
        self._check_idle_for_access()
        if not isinstance(torque, bool):
            raise SBSBatch2AdapterError("InvalidParameter", "torque must be a bool")
        self._access_open = False
        self._lid_torqued = torque
        return self.inspect()

    def torque_lid(self) -> dict[str, Any]:
        self._check_idle_for_access()
        if self._access_open:
            raise SBSBatch2AdapterError("DoorOpen", f"{self._device_id} lid is open; close_lid() before torquing")
        self._lid_torqued = True
        return self.inspect()

    def untorque_lid(self) -> dict[str, Any]:
        self._check_idle_for_access()
        self._lid_torqued = False
        return self.inspect()

    open_door = open_lid
    close_door = close_lid

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        super().check_unload(slot_id, carrier)
        safe_c = float(_param("hte96.unload_safe_temp_c"))
        if self._block_temperature_c > safe_c:
            raise DeviceFault(
                "TemperatureUnsafe",
                f"{self._device_id} block is at {self._block_temperature_c:.1f} C (> {safe_c:.1f} C); run cool_down() first",
                "run cool_down() before unloading the hot HTE plate",
            )

    accept_unload = check_unload

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "lid_torqued": self._lid_torqued,
            "high_pressure": self._high_pressure,
            "block_temperature_c": round(self._block_temperature_c, 4),
            "stir_rpm": round(self._stir_rpm, 2),
            "runs_completed": self._runs_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "hte_block_temperature_c": round(self._block_temperature_c, 4),
            "hte_low_stir_rate_factor": float(_param("hte96.low_stir_rate_factor")),
        }

    def run_reaction(
        self,
        temperature_c: float,
        duration_s: float,
        *,
        stir_rpm: float = 500.0,
        wells: Sequence[str] | None = None,
        side_multiplier: float = 1.0,
        pressure_bar: float = 1.0,
        cool_to_ambient: bool = False,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a parallel 96-well synthesis reaction on the aluminum block.

        Zero 0-time pre-check truth oracle: validates only public interlocks
        (lid closed, lid torqued above 60 C), seated SBS plate, temperature,
        duration, stir RPM, and well names. Never inspects reactant presence
        or volumes at t=0.
        """
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("block")
        temp_c = _require_in_range(
            temperature_c,
            name="temperature_c",
            lo=self.min_temperature_c,
            hi=self.max_temperature_c,
        )
        unsealed_lim = float(_param("hte96.unsealed_evap_temp_limit_c"))
        if temp_c > unsealed_lim and not self._lid_torqued:
            raise SBSBatch2AdapterError(
                "LidNotTorqued",
                f"temperature_c={temp_c} exceeds {unsealed_lim} C while compression lid is untorqued",
            )
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SBSBatch2AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        rpm_lo, rpm_hi = _param("hte96.stir_rpm_range")
        rpm = _require_in_range(stir_rpm, name="stir_rpm", lo=rpm_lo, hi=rpm_hi)
        side_mult = _require_finite_float(side_multiplier, name="side_multiplier")
        if side_mult <= 0.0:
            raise SBSBatch2AdapterError("InvalidParameter", f"side_multiplier must be > 0, got {side_mult}")
        p_bar = _require_finite_float(pressure_bar, name="pressure_bar")
        if p_bar <= 0.0 or (not self._high_pressure and p_bar > 5.0) or p_bar > 25.0:
            raise SBSBatch2AdapterError(
                "InvalidParameter",
                f"pressure_bar={p_bar} is outside valid range for high_pressure={self._high_pressure}",
            )
        if not isinstance(cool_to_ambient, bool):
            raise SBSBatch2AdapterError("InvalidParameter", "cool_to_ambient must be a bool")

        target_wells = self._validate_wells(carrier, wells)
        self._stir_rpm = rpm
        # Report Conditions(temperature_c=None) during the active job so ReactionClock
        # ProcessHook does not double-integrate reaction kinetics.
        return self._admit_timed_job(
            op="run_reaction",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "temperature_c": temp_c,
                "duration_s": dur,
                "stir_rpm": rpm,
                "side_multiplier": side_mult,
                "pressure_bar": p_bar,
                "cool_to_ambient": cool_to_ambient,
            },
            public_params={
                "wells": list(target_wells),
                "temperature_c": temp_c,
                "duration_s": dur,
                "stir_rpm": rpm,
                "pressure_bar": p_bar,
                "cool_to_ambient": cool_to_ambient,
            },
            slot_temps={"block": None},
            job_id=job_id,
        )

    def cool_down(
        self,
        *,
        target_c: float | None = None,
        duration_s: float = 300.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Actively cool the aluminum block and seated 96-well plate to ``target_c`` (default ambient)."""
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("block")
        goal_c = self._ambient_c if target_c is None else _require_in_range(
            target_c, name="target_c", lo=self.min_temperature_c, hi=self.max_temperature_c
        )
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SBSBatch2AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")

        return self._admit_timed_job(
            op="cool_down",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "start_temp_c": float(self._block_temperature_c),
                "target_c": float(goal_c),
                "duration_s": dur,
            },
            public_params={
                "target_c": float(goal_c),
                "duration_s": dur,
            },
            slot_temps={"block": None},
            job_id=job_id,
        )

    def sample_well_to_plate(
        self,
        source_well: str,
        dst_carrier_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        source_carrier_id: str | None = None,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Sample a reaction well into a destination SBS plate or vial via ``LabWorld.transfer_liquid``."""
        world = self._require_world()
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch2AdapterError("DeviceBusy", f"{self._device_id} is running and cannot be sampled")
        src_id = source_carrier_id or self.carrier_at("block")
        if src_id is None:
            raise SBSBatch2AdapterError("SlotEmpty", f"{self._device_id}.block has no seated plate")
        if src_id == self.carrier_at("block") and not self._access_open:
            raise SBSBatch2AdapterError("DoorClosed", f"{self._device_id} lid must be open before sampling on block")
        safe_c = float(_param("hte96.unload_safe_temp_c"))
        if src_id == self.carrier_at("block") and self._block_temperature_c > safe_c:
            raise SBSBatch2AdapterError(
                "TemperatureUnsafe",
                f"{self._device_id} block is at {self._block_temperature_c:.1f} C; run cool_down() before sampling",
            )
        tx_params = dict(params or {})
        tx_params.setdefault("origin_role", "hte96_reaction_sample")
        return world.transfer_liquid(
            src_id,
            _check_nonempty_str(source_well, name="source_well"),
            _check_nonempty_str(dst_carrier_id, name="dst_carrier_id"),
            _check_nonempty_str(dst_well, name="dst_well"),
            _require_finite_float(volume_ul, name="volume_ul"),
            instrument=instrument,
            duration_s=duration_s,
            label=label,
            params=tx_params,
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["carrier_id"])
        if ctx.op == "cool_down":
            present_all = tuple(carrier.plate.wells.keys())
            wells_view = world.clock.settle_wells(carrier.plate, present_all) if present_all else {}
            start_t = float(plan["start_temp_c"])
            goal_t = float(plan["target_c"])
            dur = float(plan["duration_s"])
            tau = float(_param("hte96.block_cooling_tau_s"))
            n_steps = 1 if abs(start_t - goal_t) < 1e-9 else max(1, ceil(dur / 30.0))
            h = dur / float(n_steps)
            updated: dict[str, Well] = {}
            well_goal_t = max(-40.0, min(150.0, goal_t))
            for wn, w in wells_view.items():
                cur = w
                if cur.volume_ul > 0.0 and (cur.amount(SYNTH_A) > 0.0 or cur.amount(SYNTH_AB) > 0.0):
                    t_cur = start_t
                    for _ in range(n_steps):
                        t_next = goal_t + (t_cur - goal_t) * exp(-h / tau)
                        cur = synth_react(cur, h, 0.5 * (t_cur + t_next))
                        t_cur = t_next
                if cur.temperature_c != well_goal_t:
                    cur = replace(cur, temperature_c=well_goal_t)
                if cur != w:
                    updated[wn] = cur
            for wn, cur in updated.items():
                carrier.plate.wells[wn] = cur
            if present_all:
                world.clock.commit_settlements(carrier.plate)
            self._block_temperature_c = goal_t
            self._stir_rpm = 0.0
            carrier._hidden_meta["reaction_temperature_c"] = goal_t
            return (
                {
                    "op": "cool_down",
                    "target_c": goal_t,
                    "final_block_temperature_c": round(self._block_temperature_c, 4),
                    "duration_s": round(dur, 4),
                },
                {
                    "start_temp_c": round(start_t, 4),
                    "final_temp_c": round(goal_t, 4),
                },
            )

        # run_reaction
        present_target = tuple(wn for wn in plan["wells"] if wn in carrier.plate.wells)
        wells_view = world.clock.settle_wells(carrier.plate, present_target) if present_target else {}
        temp_c = float(plan["temperature_c"])
        dur = float(plan["duration_s"])
        rpm = float(plan["stir_rpm"])
        side_mult = float(plan["side_multiplier"])
        cool_to_ambient = bool(plan["cool_to_ambient"])
        mix_thresh = float(_param("hte96.low_stir_mixing_threshold_rpm"))
        low_stir_factor = float(_param("hte96.low_stir_rate_factor"))
        eff_dt = dur if rpm >= mix_thresh else dur * low_stir_factor

        updated_wells: dict[str, Well] = {}
        truth_wells: dict[str, dict[str, Any]] = {}
        active_count = 0
        final_block_t = self._ambient_c if cool_to_ambient else temp_c

        well_final_t = max(-40.0, min(150.0, final_block_t))
        for wn in present_target:
            w = wells_view[wn]
            a0 = float(w.amount(SYNTH_A))
            r0 = float(w.amount(SYNTH_R))
            ab0 = float(w.amount(SYNTH_AB))
            s0 = float(w.amount(SYNTH_S))

            cur = w
            if cur.volume_ul > 0.0 and (a0 > 0.0 or ab0 > 0.0):
                active_count += 1
                cur = synth_react(cur, eff_dt, temp_c, side_multiplier=side_mult)
            if cur.temperature_c != well_final_t:
                cur = replace(cur, temperature_c=well_final_t)
            if cur != w:
                updated_wells[wn] = cur

            if a0 > 0.0 or ab0 > 0.0 or r0 > 0.0:
                a1 = float(cur.amount(SYNTH_A))
                ab1 = float(cur.amount(SYNTH_AB))
                s1 = float(cur.amount(SYNTH_S))
                total_a_pool = a0 + ab0 + s0
                conv = (ab1 + s1) / total_a_pool if total_a_pool > 1e-12 else 0.0
                sel = ab1 / (ab1 + s1) if (ab1 + s1) > 1e-12 else 1.0
                truth_wells[wn] = {
                    "true_conversion_fraction": round(conv, 6),
                    "true_selectivity": round(sel, 6),
                    "compound_A_nmol": round(a1, 6),
                    "product_AB_nmol": round(ab1, 6),
                    "side_product_S_nmol": round(s1, 6),
                }

        for wn, cur in updated_wells.items():
            carrier.plate.wells[wn] = cur
        if present_target:
            world.clock.commit_settlements(carrier.plate)

        self._runs_completed += 1
        self._block_temperature_c = final_block_t
        self._stir_rpm = 0.0
        # Keep carrier reaction_temperature_c equal to block setpoint so subsequent
        # ReactionClock ProcessHook steps integrate every well at identical block temp.
        carrier._hidden_meta["reaction_temperature_c"] = final_block_t

        self._consumable_ledger["hte96_reaction_runs"] = (
            self._consumable_ledger.get("hte96_reaction_runs", 0.0) + 1.0
        )
        self._consumable_ledger["hte96_sealing_mats"] = (
            self._consumable_ledger.get("hte96_sealing_mats", 0.0) + (1.0 if self._runs_completed == 1 else 0.0)
        )

        # Public receipt strictly omits conversion/selectivity/species truth (measured via HPLC/LC-MS).
        return (
            {
                "op": "run_reaction",
                "temperature_c": temp_c,
                "duration_s": round(dur, 4),
                "stir_rpm": rpm,
                "pressure_bar": float(plan["pressure_bar"]),
                "well_count": len(plan["wells"]),
                "final_block_temperature_c": round(self._block_temperature_c, 4),
                "lid_torqued": self._lid_torqued,
            },
            {
                "active_synthesis_wells": active_count,
                "mixing_factor": round(eff_dt / dur, 4),
                "wells": truth_wells,
            },
        )


# ---------------------------------------------------------------------------
# Factory & Registry Helpers
# ---------------------------------------------------------------------------

SBS_BATCH2_ADAPTER_CLASSES: dict[str, type[_WorldSBSBatch2Base]] = {
    "unchained_aunty": WorldAuntyAdapter,
    "malvern_peaqdsc_automated": WorldPeaqDscAutomatedAdapter,
    "hte_96well_reactor": WorldHte96ReactorAdapter,
}


def create_sbs_batch2_adapter(
    asset_id: str,
    *,
    device_id: str | None = None,
    world: LabWorld | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    **kwargs: Any,
) -> _WorldSBSBatch2Base:
    """Instantiate (and optionally attach) one of the 3 Wave S2 Batch 2 SBS adapters."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    cls = SBS_BATCH2_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(
            f"Unknown Wave S2 Batch 2 asset {key!r}; expected one of {SBS_BATCH2_ASSETS}"
        )
    return cls(
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        **kwargs,
    )


def attach_sbs_batch2_to_world(
    world: LabWorld,
    assets: Sequence[str] = SBS_BATCH2_ASSETS,
    *,
    seed: int = 0,
    ambient_c: float = 22.0,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, _WorldSBSBatch2Base]:
    """Attach the requested Wave S2 Batch 2 SBS-native adapters to ``world``."""
    id_map = dict(device_ids or {})
    attached: dict[str, _WorldSBSBatch2Base] = {}
    for asset_id in assets:
        attached[asset_id] = create_sbs_batch2_adapter(
            asset_id,
            device_id=id_map.get(asset_id),
            world=world,
            seed=seed,
            ambient_c=ambient_c,
        )
    return attached


__all__ = [
    "AUNTY_SLOTS",
    "HTE96_SLOTS",
    "PARAMETERS",
    "PEAQDSC_SLOTS",
    "SBS_BATCH2_ADAPTER_CLASSES",
    "SBS_BATCH2_ASSETS",
    "SBS_BATCH2_DECLARED_ERRORS",
    "SBSBatch2AdapterError",
    "WorldAuntyAdapter",
    "WorldHte96ReactorAdapter",
    "WorldPeaqDscAutomatedAdapter",
    "attach_sbs_batch2_to_world",
    "create_sbs_batch2_adapter",
]
