"""Unified LabWorld adapters for Wave R1-Core SimReady SBS instruments (10 assets).

Provides ten ANSI/SLAS SBS-native instrument adapters sharing one ``LabWorld``,
one ``UnifiedLabClock``, and one ``LineageLog`` with zero parallel sample stores:

Liquid handling & dispensing (6 assets, reusing ``liquid_model.py`` + ``world_batch_transfer.py``):
1. ``WorldHamiltonMicrolabStarAdapter`` (``hamilton_microlab_star``):
   Air-displacement 8-channel + CO-RE 96 head (0.5 to 1000 uL), front shield interlock,
   CO-RE tip ledger, viscous air-cushion underdraw on high-viscosity liquids.
2. ``WorldBeckmanBiomekI5I7Adapter`` (``beckman_biomek_i5_i7``):
   Air-displacement Span-8 + 96/384 multichannel pod (0.5 to 1000 uL), front shield
   interlock, Biomek tip ledger, viscous air-cushion underdraw.
3. ``WorldTecanFluentEvoAdapter`` (``tecan_fluent_evo``):
   Air-displacement 8-channel FCA + 96/384 MCA (0.5 to 1000 uL), front shield interlock,
   DiTi tip ledger, viscous air-cushion underdraw.
4. ``WorldIntegraViaflo96Adapter`` (``integra_viaflo_96``):
   Air-displacement 96-channel handheld/benchtop pipetting head (0.5 to 1250 uL),
   front shield interlock, GripTip ledger, viscous air-cushion underdraw.
5. ``WorldSptDragonflyDiscoveryAdapter`` (``spt_dragonfly_discovery``):
   Positive-displacement 10-channel non-contact dispenser (0.2 to 4000 uL), front
   shield interlock, PD syringe ledger, zero air-cushion viscous lag.
6. ``WorldSptMosquitoHvAdapter`` (``spt_mosquito_hv``):
   Positive-displacement 16-channel continuous spool-tip microliter handler (0.5 to 5.0 uL),
   front shield interlock, spool-tip ledger, zero air-cushion viscous lag.

Centrifugation, incubation & thermal control (4 assets, reusing ``UnifiedLabClock``
sedimentation, ``CultureClockHook``, orbital resuspension, and thermal evaporation):
7. ``WorldAgilentVspinCentrifugeAdapter`` (``agilent_vspin_centrifuge``):
   2-bucket automated microplate centrifuge (up to 3120 g), door + dual-bucket balance
   interlock (public missing counterweight rejection + runtime accelerometer fault on
   hidden mass imbalance), centrifugal sedimentation via ``UnifiedLabClock``.
8. ``WorldBionexHigCentrifugeAdapter`` (``bionex_hig_centrifuge``):
   2-bucket high-speed automated microplate centrifuge (up to 5000 g), door + dual-bucket
   balance interlock, high-g centrifugal sedimentation via ``UnifiedLabClock``.
9. ``WorldThermoCytomatIncubatorAdapter`` (``thermo_cytomat_incubator``):
   Automated CO2 carousel incubator (4 to 50 C, 0 to 20% CO2, 40 to 95% RH) coupled to
   ``CultureClockHook``, with door-open thermal and humidity drift trap.
10. ``WorldInhecoScilaOdtcThermoshakeAdapter`` (``inheco_scila_odtc_thermoshake``):
    Integrated SBS module housing ODTC 96-well thermal cycler (4 to 99 C, motorized
    heated lid evaporation trap), ThermoShake orbital shaker/heater (4 to 70 C, up to
    2000 rpm, particulate resuspension), and SCILA silent incubator (20 to 50 C).

Security and conservation invariants:
- S1 single ownership: carriers and wells live solely in ``LabWorld`` and
  ``UnifiedLabClock``.
- S2 zero-leakage and zero 0-time truth oracles: public pre-checks never inspect
  hidden well liquid volumes, analytes, or hidden plate mass differences.
- 4D conservation: every liquid transfer, evaporation loss, and consumable draw
  closes ``LabWorld.conservation_report(tolerance=1e-9)``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
import json
from math import ceil, exp, isfinite, pi
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import cell_pelleting
from labdojo.simulator import liquid_model as lm
from labdojo.simulator import pellet_clock
from labdojo.simulator import sample_state as ss
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
    check_station_load_guard,
    check_station_unload_guard,
)
from labdojo.simulator.labware import Carrier, Well
from labdojo.simulator.pellet_conditions import SpinConditions
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_domain_clock_hooks import (
    PELLET_CLOCK_HOOK_ID,
    register_culture_clock_hook,
    register_pellet_clock_hook,
)
from labdojo.simulator.world_slots import SlotKey


# ---------------------------------------------------------------------------
# Asset Registry, Parameter Evidence Table (I3/I4), and Declared Errors
# ---------------------------------------------------------------------------

ASSETS: tuple[str, ...] = (
    "hamilton_microlab_star",
    "beckman_biomek_i5_i7",
    "tecan_fluent_evo",
    "integra_viaflo_96",
    "spt_dragonfly_discovery",
    "spt_mosquito_hv",
    "agilent_vspin_centrifuge",
    "bionex_hig_centrifuge",
    "thermo_cytomat_incubator",
    "inheco_scila_odtc_thermoshake",
)
SIMREADY_R1_ASSETS: tuple[str, ...] = ASSETS

LIQUID_HANDLER_ASSETS: tuple[str, ...] = (
    "hamilton_microlab_star",
    "beckman_biomek_i5_i7",
    "tecan_fluent_evo",
    "integra_viaflo_96",
    "spt_dragonfly_discovery",
    "spt_mosquito_hv",
)
ENVIRONMENTAL_SPIN_ASSETS: tuple[str, ...] = (
    "agilent_vspin_centrifuge",
    "bionex_hig_centrifuge",
    "thermo_cytomat_incubator",
    "inheco_scila_odtc_thermoshake",
)

_HAMILTON_SRC = "Hamilton Microlab STAR Line Technical Specifications (CO-RE 8-channel + MPH 96, 0.5 to 1000 uL)"
_BIOMEK_SRC = "Beckman Coulter Biomek i5/i7 Automated Workstation Specifications (Span-8 + 96/384 Multichannel, 0.5 to 1000 uL)"
_TECAN_SRC = "Tecan Fluent / Freedom EVO Automation Workstation Specifications (FCA 8-channel + MCA 96/384, 0.5 to 1000 uL)"
_INTEGRA_SRC = "INTEGRA Biosciences VIAFLO 96 Handheld Electronic 96-Channel Pipette Specifications (0.5 to 1250 uL)"
_DRAGONFLY_SRC = "SPT Labtech dragonfly discovery Positive-Displacement Dispenser Specifications (3 to 10 channels, 0.2 to 4000 uL)"
_MOSQUITO_SRC = "SPT Labtech mosquito HV Positive-Displacement Nanoliter/Microliter Handler Specifications (16-channel spool, 0.5 to 5.0 uL)"
_VSPIN_SRC = "Agilent Bravo / Microplate Centrifuge VSpin Specifications (2-bucket microplate rotor, max 3120 g)"
_HIG_SRC = "BioNex Solutions HiG 4 Automated Centrifuge Specifications (2-bucket microplate rotor, max 5000 g)"
_CYTOMAT_SRC = "Thermo Scientific Cytomat 2 C-LiN Automated CO2 Incubator Specifications (4 to 50 C, 0 to 20% CO2, up to 95% RH)"
_INHECO_SRC = "INHECO SCILA + ODTC 96 + ThermoShake Automated Integration Specifications (ODTC 4 to 99 C, ThermoShake 4 to 70 C / 2000 rpm)"

PARAMETERS: dict[str, dict[str, Any]] = {
    # --- 1. Hamilton Microlab STAR ---
    "hamilton_star.channels": {
        "value": 96,
        "unit": "channels",
        "evidence": "spec",
        "source": _HAMILTON_SRC,
        "affects": "Hamilton Microlab STAR CO-RE 96 多通道移液头最大并发通道数（另配 8 独立通道）",
    },
    "hamilton_star.volume_range_ul": {
        "range": [0.5, 1000.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _HAMILTON_SRC,
        "affects": "Hamilton Microlab STAR 单次合法移液体积区间",
    },
    "hamilton_star.air_rel_bias_max": {
        "value": 0.004,
        "unit": "1",
        "evidence": "spec",
        "source": _HAMILTON_SRC,
        "affects": "Hamilton Microlab STAR 气垫移液系统相对偏差标称包络",
    },
    # --- 2. Beckman Biomek i5/i7 ---
    "biomek_i5_i7.channels": {
        "value": 96,
        "unit": "channels",
        "evidence": "spec",
        "source": _BIOMEK_SRC,
        "affects": "Beckman Biomek i5/i7 多通道移液头并发通道数（另配 Span-8 独立通道）",
    },
    "biomek_i5_i7.volume_range_ul": {
        "range": [0.5, 1000.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _BIOMEK_SRC,
        "affects": "Beckman Biomek i5/i7 单次合法移液体积区间",
    },
    "biomek_i5_i7.air_rel_bias_max": {
        "value": 0.005,
        "unit": "1",
        "evidence": "spec",
        "source": _BIOMEK_SRC,
        "affects": "Beckman Biomek i5/i7 气垫移液系统相对偏差标称包络",
    },
    # --- 3. Tecan Fluent / EVO ---
    "tecan_fluent_evo.channels": {
        "value": 96,
        "unit": "channels",
        "evidence": "spec",
        "source": _TECAN_SRC,
        "affects": "Tecan Fluent/EVO MCA 96 多通道移液头并发通道数（另配 8 通道 FCA）",
    },
    "tecan_fluent_evo.volume_range_ul": {
        "range": [0.5, 1000.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _TECAN_SRC,
        "affects": "Tecan Fluent/EVO 单次合法移液体积区间",
    },
    "tecan_fluent_evo.air_rel_bias_max": {
        "value": 0.0045,
        "unit": "1",
        "evidence": "spec",
        "source": _TECAN_SRC,
        "affects": "Tecan Fluent/EVO 气垫移液系统相对偏差标称包络",
    },
    # --- 4. INTEGRA VIAFLO 96 ---
    "integra_viaflo_96.channels": {
        "value": 96,
        "unit": "channels",
        "evidence": "spec",
        "source": _INTEGRA_SRC,
        "affects": "INTEGRA VIAFLO 96 固定 96 通道同步移液头通道数",
    },
    "integra_viaflo_96.volume_range_ul": {
        "range": [0.5, 1250.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _INTEGRA_SRC,
        "affects": "INTEGRA VIAFLO 96 可换移液头覆盖的合法移液体积区间",
    },
    "integra_viaflo_96.air_rel_bias_max": {
        "value": 0.006,
        "unit": "1",
        "evidence": "spec",
        "source": _INTEGRA_SRC,
        "affects": "INTEGRA VIAFLO 96 气垫同步移液系统相对偏差标称包络",
    },
    # --- 5. SPT dragonfly discovery ---
    "spt_dragonfly.channels": {
        "value": 10,
        "unit": "channels",
        "evidence": "spec",
        "source": _DRAGONFLY_SRC,
        "affects": "SPT dragonfly discovery 正排量独立注射器分液通道数",
    },
    "spt_dragonfly.volume_range_ul": {
        "range": [0.2, 4000.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _DRAGONFLY_SRC,
        "affects": "SPT dragonfly discovery 正排量分液合法体积区间",
    },
    "spt_dragonfly.pd_film_glycerol_50": {
        "value": 0.002,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Positive-displacement piston wipe reduces viscous wall film vs air-displacement tips [uncalibrated_physics; ref {_DRAGONFLY_SRC}]",
        "affects": "SPT dragonfly discovery 正排量注射器在高黏度 50% 甘油下的极低残留膜比例",
    },
    # --- 6. SPT mosquito HV ---
    "spt_mosquito_hv.channels": {
        "value": 16,
        "unit": "channels",
        "evidence": "spec",
        "source": _MOSQUITO_SRC,
        "affects": "SPT mosquito HV 连续卷带微型正排量移液针并发通道数",
    },
    "spt_mosquito_hv.volume_range_ul": {
        "range": [0.5, 5.0],
        "unit": "uL",
        "evidence": "spec",
        "source": _MOSQUITO_SRC,
        "affects": "SPT mosquito HV 单次合法微升级正排量移液体积区间",
    },
    "spt_mosquito_hv.spool_capacity_tips": {
        "value": 36000,
        "unit": "tips",
        "evidence": "spec",
        "source": _MOSQUITO_SRC,
        "affects": "SPT mosquito HV 单卷连续移液针带标称容量",
    },
    "spt_mosquito_hv.pd_film_glycerol_50": {
        "value": 0.0015,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Micro-piston positive-displacement tip wipes viscous fluid with minimal wall retention [uncalibrated_physics; ref {_MOSQUITO_SRC}]",
        "affects": "SPT mosquito HV 正排量卷带针在高黏度 50% 甘油下的极低残留膜比例",
    },
    # --- Shared liquid handling timing & air-cushion physics ---
    "simready_lh.viscous_air_tau_w_s": {
        "value": 0.163,
        "unit": "s",
        "evidence": "assumption",
        "source": "Aligned with liquid_model.py tau_w_s for air-displacement viscous underdraw [uncalibrated_physics]",
        "affects": "气垫式移液器在高黏度液体快速吸液时产生气垫滞后欠吸的时间常数",
    },
    "simready_lh.cycle_overhead_s": {
        "value": 3.5,
        "unit": "s",
        "evidence": "assumption",
        "source": "Per-wave gantry approach, aspiration/dispense, and clearance timing overhead [uncalibrated_physics]",
        "affects": "每波多通道移液或分液循环的基础动作耗时",
    },
    # --- 7. Agilent VSpin Centrifuge ---
    "agilent_vspin.max_rcf_g": {
        "value": 3120.0,
        "unit": "g",
        "evidence": "spec",
        "source": _VSPIN_SRC,
        "affects": "Agilent VSpin 双篮微孔板离心机最大允许相对离心力",
    },
    "agilent_vspin.rcf_range_g": {
        "range": [100.0, 3120.0],
        "unit": "g",
        "evidence": "spec",
        "source": _VSPIN_SRC,
        "affects": "Agilent VSpin 合法离心力设定范围",
    },
    "agilent_vspin.max_imbalance_g": {
        "value": 1.5,
        "unit": "g",
        "evidence": "assumption",
        "source": f"Automated microplate rotor allowable bucket mass difference before accelerometer fault [uncalibrated_physics; ref {_VSPIN_SRC}]",
        "affects": "Agilent VSpin 双篮总质量失衡触发运行期故障的容差阈值",
    },
    # --- 8. BioNex HiG Centrifuge ---
    "bionex_hig.max_rcf_g": {
        "value": 5000.0,
        "unit": "g",
        "evidence": "spec",
        "source": _HIG_SRC,
        "affects": "BioNex HiG 双篮高速自动化微孔板离心机最大允许相对离心力",
    },
    "bionex_hig.rcf_range_g": {
        "range": [100.0, 5000.0],
        "unit": "g",
        "evidence": "spec",
        "source": _HIG_SRC,
        "affects": "BioNex HiG 合法离心力设定范围",
    },
    "bionex_hig.max_imbalance_g": {
        "value": 1.5,
        "unit": "g",
        "evidence": "assumption",
        "source": f"High-g automated microplate rotor allowable bucket mass difference before accelerometer fault [uncalibrated_physics; ref {_HIG_SRC}]",
        "affects": "BioNex HiG 双篮总质量失衡触发运行期故障的容差阈值",
    },
    "centrifuge.imbalance_detect_s": {
        "value": 6.0,
        "unit": "s",
        "evidence": "assumption",
        "source": "Rotor ramp-up accelerometer imbalance detection elapsed time [uncalibrated_physics]",
        "affects": "双篮隐藏质量差超限时转子加速阶段触发运行期故障的耗时（避免 0 耗时偷看真值）",
    },
    # --- 9. Thermo Cytomat Incubator ---
    "thermo_cytomat.temp_range_c": {
        "range": [4.0, 50.0],
        "unit": "C",
        "evidence": "spec",
        "source": _CYTOMAT_SRC,
        "affects": "Thermo Cytomat 自动化培养箱合法温度设定范围",
    },
    "thermo_cytomat.co2_range_pct": {
        "range": [0.0, 20.0],
        "unit": "%",
        "evidence": "spec",
        "source": _CYTOMAT_SRC,
        "affects": "Thermo Cytomat 腔体 CO2 体积分数合法设定范围",
    },
    "thermo_cytomat.rh_range": {
        "range": [0.40, 0.95],
        "unit": "1",
        "evidence": "spec",
        "source": _CYTOMAT_SRC,
        "affects": "Thermo Cytomat 腔体相对湿度合法设定范围",
    },
    "thermo_cytomat.door_open_temp_drop_c": {
        "value": 13.0,
        "unit": "C",
        "evidence": "assumption",
        "source": f"Chamber air temperature drift toward 22 C room ambient when automated transfer door remains open [uncalibrated_physics; ref {_CYTOMAT_SRC}]",
        "affects": "Cytomat 门开启未关时腔体温度相对设定值的有效漂移降幅",
    },
    "thermo_cytomat.door_open_rh": {
        "value": 0.45,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Chamber relative humidity collapse toward dry lab air when transfer door stays open [uncalibrated_physics; ref {_CYTOMAT_SRC}]",
        "affects": "Cytomat 门开启未关时腔体相对湿度跌落水平（引发显著孔内蒸发）",
    },
    # --- 10. INHECO SCILA + ODTC + ThermoShake ---
    "inheco_odtc.block_temp_range_c": {
        "range": [4.0, 99.0],
        "unit": "C",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO ODTC 96 孔热循环模块金属块合法温度范围",
    },
    "inheco_odtc.lid_temp_range_c": {
        "range": [30.0, 110.0],
        "unit": "C",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO ODTC 电动热盖合法温度范围",
    },
    "inheco_odtc.lid_closed_rh": {
        "value": 0.985,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Pressurized heated lid suppresses evaporation by sealing headspace vapor above 98% RH [uncalibrated_physics; ref {_INHECO_SRC}]",
        "affects": "ODTC 热盖闭合且加热时抑制孔内蒸发的有效微环境相对湿度",
    },
    "inheco_odtc.lid_open_rh": {
        "value": 0.15,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Unclosed thermal cycler lid exposes heated wells to dry convective air causing rapid evaporation [uncalibrated_physics; ref {_INHECO_SRC}]",
        "affects": "ODTC 热盖未合时高温热循环的干燥对流相对湿度（触发强烈蒸发陷阱）",
    },
    "inheco_thermoshake.temp_range_c": {
        "range": [4.0, 70.0],
        "unit": "C",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO ThermoShake 温控振荡模块合法温度范围",
    },
    "inheco_thermoshake.rpm_range": {
        "range": [0.0, 2000.0],
        "unit": "rpm",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO ThermoShake 轨道振荡转速合法范围",
    },
    "inheco_thermoshake.orbit_radius_mm": {
        "value": 1.0,
        "unit": "mm",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO ThermoShake 2 mm 轨道直径对应的 1 mm 偏心半径（用于计算轨道加速度）",
    },
    "inheco_scila.temp_range_c": {
        "range": [20.0, 50.0],
        "unit": "C",
        "evidence": "spec",
        "source": _INHECO_SRC,
        "affects": "INHECO SCILA 静音培养模块合法温度范围",
    },
}

SIMREADY_R1_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType(
    {
        "DeviceBusy": "Instrument already has an active job; wait for completion or cancel it first.",
        "DeviceFaulted": "Instrument is in faulted state; call recover() before starting a new job.",
        "DoorClosed": "Instrument safety shield, door, or lid must be open before loading or unloading carriers.",
        "DoorOpen": "Close instrument safety shield or door before starting an automated run.",
        "ImbalanceInterlock": "Both centrifuge buckets must carry balanced plates before spinning.",
        "ConsumableExhausted": "Declared tip, syringe, or spool consumable inventory is insufficient for this batch.",
        "SlotEmpty": "Required SBS slot has no seated carrier.",
        "WrongFormat": "Carrier format or footprint is not accepted by this SBS slot.",
        "InvalidParameter": "Command parameter is outside the declared physical specification.",
        "NoActiveJob": "No running job exists on this instrument.",
        "NotFaulted": "Instrument is not faulted.",
        "CommandRejected": "Command cannot be executed in the current attachment or lifecycle state.",
    }
)


class SimReadyR1AdapterError(DeviceFault):
    """Declared public execution error raised by Wave R1-Core SimReady SBS adapters."""

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in SIMREADY_R1_DECLARED_ERRORS:
            raise AssertionError(f"undeclared SimReady R1 error_id {error_id!r}")
        super().__init__(error_id, message, fix=fix or SIMREADY_R1_DECLARED_ERRORS[error_id])


def _param(name: str) -> Any:
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    if "range" in entry:
        return tuple(entry["range"])
    return tuple(entry["choices"])


def _require_finite_float(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SimReadyR1AdapterError("InvalidParameter", f"{name} must be a finite number, got {type(value).__name__}")
    val = float(value)
    if not isfinite(val):
        raise SimReadyR1AdapterError("InvalidParameter", f"{name} must be finite, got {value!r}")
    return val


def _require_in_range(value: Any, *, name: str, lo: float, hi: float) -> float:
    val = _require_finite_float(value, name=name)
    if val < lo or val > hi:
        raise SimReadyR1AdapterError("InvalidParameter", f"{name}={val} is outside valid range [{lo}, {hi}]")
    return val


def _require_positive_int(value: Any, *, name: str, lo: int = 1, hi: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SimReadyR1AdapterError("InvalidParameter", f"{name} must be an integer, got {type(value).__name__}")
    if value < lo or (hi is not None and value > hi):
        bound = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
        raise SimReadyR1AdapterError("InvalidParameter", f"{name}={value} is outside valid range {bound}")
    return int(value)


def _orbital_accel_m_s2(rpm: float, orbit_radius_mm: float = 1.0) -> float:
    if rpm <= 0.0:
        return 0.0
    omega = 2.0 * pi * (float(rpm) / 60.0)
    return float(orbit_radius_mm) * 1e-3 * omega * omega


def _resuspend_particulate_profiles(well: Well, efficiency: float) -> Well:
    """Homogenize vertical ``ComponentState.profile`` layers and resuspend loose pellets with exact mass conservation."""
    eff = max(0.0, min(1.0, float(efficiency)))
    if eff <= 0.0 or not well.components:
        return well
    updated: dict[str, ss.ComponentState] = dict(well.components)
    changed = False

    # 1. Resuspend loose pellet pool back into suspended cell pool (exact mass conservation).
    p_susp, p_loose, _p_compact = cell_pelleting.POOLS
    if p_loose in updated and updated[p_loose].amount > 0.0:
        loose_item = updated[p_loose]
        moved = float(loose_item.amount) * eff
        if moved > 0.0:
            rem_loose = max(0.0, float(loose_item.amount) - moved)
            updated[p_loose] = replace(loose_item, amount=rem_loose)
            if p_susp in updated:
                susp_item = updated[p_susp]
                updated[p_susp] = replace(susp_item, amount=float(susp_item.amount) + moved)
            else:
                updated[p_susp] = ss.state(p_susp, moved)
            changed = True

    # 2. Homogenize multi-layer vertical concentration profiles and recover suspended fraction.
    for cname, item in list(updated.items()):
        if item.profile is None or len(item.profile) <= 1 or item.amount <= 0.0:
            continue
        n = len(item.profile)
        old_susp = max(0.0, min(1.0, float(item.suspended)))
        new_susp = min(1.0, old_susp + (1.0 - old_susp) * eff)
        uniform_layer = new_susp / float(n)
        blended = tuple((1.0 - eff) * float(f) + eff * uniform_layer for f in item.profile)
        cur_sum = sum(blended)
        if cur_sum > 0.0 and new_susp > 0.0:
            scale = new_susp / cur_sum
            blended = tuple(f * scale for f in blended)
        else:
            blended = tuple(uniform_layer for _ in range(n))
        updated[cname] = replace(item, suspended=new_susp, profile=blended)
        changed = True
    if not changed:
        return well
    return replace(well, components=ss.components(updated))


def _settle_particulate_profiles(well: Well, *, rcf_g: float, duration_s: float) -> Well:
    """Shift particulate suspended fraction & ``ComponentState.profile`` downward under RCF with exact conservation."""
    if rcf_g <= 0.0 or duration_s <= 0.0 or not well.components:
        return well
    # Characteristic sedimentation progress under centrifugal acceleration (uncalibrated_physics).
    decay = exp(-max(0.0, float(rcf_g) * float(duration_s)) / 180000.0)
    updated: dict[str, ss.ComponentState] = {}
    changed = False
    for cname, item in well.components.items():
        if item.profile is None or len(item.profile) <= 1 or item.amount <= 0.0:
            updated[cname] = item
            continue
        old_susp = max(0.0, min(1.0, float(item.suspended)))
        new_susp = max(0.0, old_susp * decay)
        if old_susp > 0.0 and new_susp > 0.0:
            # Upper layers deplete faster than the lowest suspended layer while keeping sum(profile) == new_susp.
            weights = [float(f) * (decay if idx > 0 else 1.0) for idx, f in enumerate(item.profile)]
            w_sum = sum(weights)
            if w_sum > 0.0:
                new_prof = tuple(w * (new_susp / w_sum) for w in weights)
            else:
                new_prof = tuple(new_susp / float(len(item.profile)) for _ in item.profile)
        else:
            new_prof = tuple(0.0 for _ in item.profile)
        updated[cname] = replace(item, suspended=new_susp, profile=new_prof)
        changed = True
    if not changed:
        return well
    return replace(well, components=ss.components(updated))


@dataclass
class _ActiveR1Job:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]
    restore_slot_conditions: dict[str, Conditions]


# ---------------------------------------------------------------------------
# Shared Base Class for Wave R1-Core SimReady SBS Adapters
# ---------------------------------------------------------------------------


class _WorldSimReadyR1Base:
    """Common ``CarrierHost`` + ``CarrierSlotGuard`` + ``DualView`` + deadline base for Wave R1-Core."""

    ASSET_ID: str = ""
    DEFAULT_LABEL: str = ""
    SLOT_NAMES: tuple[str, ...] = ()
    ACCESS_FIELD: str = "door_open"
    ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96", "microplate_384", "deepwell_96", "pcr_plate_96")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        ambient_rh: float = 0.45,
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
        self._ambient_rh: float = _require_in_range(ambient_rh, name="ambient_rh", lo=0.0, hi=1.0)

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._last_step_s: float = 0.0
        self._job_counter: int = 0
        self._active_job: _ActiveR1Job | None = None
        self._access_open: bool = False
        self._armed_fault: str | None = None

        self._capabilities: dict[str, SlotCapability] = self._build_slot_capabilities()
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self.SLOT_NAMES}
        self._active_slot_conditions: dict[str, Conditions] = {}
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._truth_jobs: dict[str, dict[str, Any]] = {}
        self._consumable_ledger: dict[str, float] = {}
        self._waste_ledger: dict[str, float] = {}

        self._public_meta: dict[str, Any] = _copy_plain_public_value(
            dict(public_meta or {}),
            path=f"simready_r1.{self._device_id}.public_meta",
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            dict(hidden_meta or {}),
        )
        if world is not None:
            self.attach_to_world(world)

    def _build_slot_capabilities(self) -> dict[str, SlotCapability]:
        return {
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

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def access_open(self) -> bool:
        return self._access_open

    def position_names(self) -> tuple[str, ...]:
        return self.SLOT_NAMES

    def _require_world(self) -> LabWorld:
        if self._world is None:
            raise SimReadyR1AdapterError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld; call attach_to_world(world) first",
            )
        return self._world

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        if slot_id in self._active_slot_conditions:
            return self._active_slot_conditions[slot_id]
        return self._default_slot_conditions(slot_id)

    def _notify_slot_conditions(self, slots: Sequence[str] | None = None) -> None:
        if self._world is None:
            return
        targets = tuple(self.SLOT_NAMES) if slots is None else tuple(slots)
        for slot_id in targets:
            if self._world.occupant((self._device_id, slot_id)) is not None:
                self._world.notify_condition_change((self._device_id, slot_id))

    def _default_slot_conditions(self, slot_id: str) -> Conditions:
        return Conditions(temperature_c=self._ambient_c, relative_humidity=self._ambient_rh)

    def _on_world_attached(self, world: LabWorld) -> None:
        return

    def attach_to_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld, got {type(world).__name__}")
        if self._world is world:
            return self._slot_keys
        if self._world is not None:
            raise SimReadyR1AdapterError(
                "CommandRejected",
                f"{self._device_id} is already attached to LabWorld {self._world.world_id!r}",
            )
        slot_keys = world.register_device(
            self._device_id,
            self,
            conditions=lambda slot_id: self._slot_condition_provider(slot_id),
        )
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = float(world.time_s)
        self._on_world_attached(world)
        return self._slot_keys

    def arm_fault(self, error_code: str = "device_fault") -> None:
        """Evaluator hook: arm a runtime fault on the next job (never exposed in inspect())."""
        self._armed_fault = _check_nonempty_str(error_code, name="error_code")

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"Cannot open {self._device_id} while running")
        self._access_open = True
        self._on_access_changed(open_state=True)
        return self.inspect()

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"Cannot close {self._device_id} while running")
        self._access_open = False
        self._on_access_changed(open_state=False)
        return self.inspect()

    def _on_access_changed(self, *, open_state: bool) -> None:
        return

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._capabilities.get(slot_id)
        if cap is None:
            raise SimReadyR1AdapterError("InvalidParameter", f"{self._device_id} has no slot {slot_id!r}")
        try:
            check_station_load_guard(self._device_id, cap, self.inspect(), carrier)
        except DeviceFault as exc:
            err_id = exc.error_id if exc.error_id in SIMREADY_R1_DECLARED_ERRORS else "CommandRejected"
            raise SimReadyR1AdapterError(err_id, str(exc), fix=exc.fix) from exc

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._capabilities.get(slot_id)
        if cap is None:
            raise SimReadyR1AdapterError("InvalidParameter", f"{self._device_id} has no slot {slot_id!r}")
        try:
            check_station_unload_guard(self._device_id, cap, self.inspect(), carrier)
        except DeviceFault as exc:
            err_id = exc.error_id if exc.error_id in SIMREADY_R1_DECLARED_ERRORS else "CommandRejected"
            raise SimReadyR1AdapterError(err_id, str(exc), fix=exc.fix) from exc

    def on_carrier_loaded(self, slot_id: str, carrier_id: str) -> None:
        if slot_id not in self._positions:
            raise SimReadyR1AdapterError("InvalidParameter", f"{self._device_id} has no slot {slot_id!r}")
        self._positions[slot_id] = carrier_id

    def on_carrier_unloaded(self, slot_id: str, carrier_id: str) -> None:
        if slot_id not in self._positions:
            raise SimReadyR1AdapterError("InvalidParameter", f"{self._device_id} has no slot {slot_id!r}")
        if self._positions[slot_id] == carrier_id:
            self._positions[slot_id] = None

    def load_carrier(self, carrier_id: str, slot_id: str) -> dict[str, Any]:
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        sid = _check_nonempty_str(slot_id, name="slot_id")
        world.move_carrier(cid, (self._device_id, sid))
        return self.inspect()

    def unload_carrier(self, slot_id: str, target_slot: SlotKey) -> dict[str, Any]:
        world = self._require_world()
        sid = _check_nonempty_str(slot_id, name="slot_id")
        cid = self.carrier_at(sid)
        if cid is None:
            raise SimReadyR1AdapterError("SlotEmpty", f"{self._device_id}.{sid} has no seated carrier")
        world.move_carrier(cid, target_slot)
        return self.inspect()

    def carrier_at(self, slot_id: str) -> str | None:
        if self._world is not None:
            return self._world.occupant((self._device_id, slot_id))
        return self._positions.get(slot_id)

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        cid = world.occupant((self._device_id, slot_id))
        if cid is None:
            raise SimReadyR1AdapterError("SlotEmpty", f"{self._device_id}.{slot_id} has no seated carrier")
        return world.get_carrier(cid)

    def _require_ready_for_job(self, *, require_closed: bool = True) -> LabWorld:
        world = self._require_world()
        if self._state == "faulted":
            raise SimReadyR1AdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted ({self._fault_code}); call recover() first",
            )
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"{self._device_id} already has an active job")
        if require_closed and self._access_open:
            raise SimReadyR1AdapterError(
                "DoorOpen",
                f"{self._device_id} {self.ACCESS_FIELD} is open; call close_access() before starting a run",
            )
        return world

    def _next_job_id(self, op: str) -> str:
        self._job_counter += 1
        return f"{self._device_id}:{op}:{self._job_counter}"

    def _admit_timed_job(
        self,
        *,
        op: str,
        duration_s: float,
        plan: dict[str, Any],
        public_params: dict[str, Any],
        active_slot_conditions: Mapping[str, Conditions] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_world()
        dur_s = _require_finite_float(duration_s, name="duration_s")
        if dur_s <= 0.0:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur_s}")
        dur_us = seconds_to_us(dur_s, name="duration_s")
        now_us = int(world.time_us)
        now_s = us_to_seconds(now_us)
        deadline_us = now_us + dur_us
        if deadline_us > MAX_TIME_US:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s={dur_s} exceeds MAX_TIME_US")
        deadline_s = us_to_seconds(deadline_us)
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else self._next_job_id(op)

        restore_conds: dict[str, Conditions] = {}
        if active_slot_conditions:
            for sid, cond in active_slot_conditions.items():
                if sid in self._active_slot_conditions:
                    restore_conds[sid] = self._active_slot_conditions[sid]
                self._active_slot_conditions[sid] = cond
            self._notify_slot_conditions(tuple(active_slot_conditions.keys()))

        ctx = _ActiveR1Job(
            job_id=jid,
            op=op,
            started_s=now_s,
            deadline_s=deadline_s,
            deadline_us=deadline_us,
            plan=plan,
            public_params=dict(public_params),
            restore_slot_conditions=restore_conds,
        )
        self._active_job = ctx
        self._state = "running"

        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_job_settle,
            metadata={
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "op": op,
                "started_s": round(now_s, 6),
                "expected_finish_s": round(deadline_s, 6),
            },
        )

        pub_rec = {
            "ok": True,
            "job_id": jid,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "op": op,
            "status": "running",
            "started_s": round(now_s, 6),
            "expected_finish_s": round(deadline_s, 6),
            "finished_s": None,
            "elapsed_s": 0.0,
            "parameters": deepcopy(public_params),
            "result": None,
            "error": None,
        }
        self._public_jobs[jid] = pub_rec
        self._truth_jobs[jid] = {**deepcopy(pub_rec), "truth": {}}
        return deepcopy(pub_rec)

    def _restore_job_conditions(self, ctx: _ActiveR1Job) -> None:
        changed: list[str] = []
        for sid in list(self._active_slot_conditions):
            if sid in ctx.restore_slot_conditions:
                self._active_slot_conditions[sid] = ctx.restore_slot_conditions[sid]
                changed.append(sid)
            else:
                self._active_slot_conditions.pop(sid, None)
                changed.append(sid)
        if changed:
            self._notify_slot_conditions(changed)

    def _execute_settled_job(
        self,
        ctx: _ActiveR1Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        """Return ``(public_result, truth_payload, runtime_fault_code_or_None)``."""
        raise NotImplementedError

    def _on_job_settle(self, job: DeadlineJob, now_us: int) -> SettlementOutcome:
        if self._active_job is None or self._active_job.job_id != job.job_id:
            return SettlementOutcome(status="completed")
        ctx = self._active_job
        settled_s = us_to_seconds(now_us)
        elapsed_s = max(0.0, settled_s - ctx.started_s)

        armed_err = self._armed_fault
        if armed_err is not None:
            self._armed_fault = None
            self._restore_job_conditions(ctx)
            self._active_job = None
            self._state = "faulted"
            self._fault_code = armed_err
            self._last_step_s = settled_s
            pub_rec = self._public_jobs[ctx.job_id]
            pub_rec.update(
                ok=False,
                status="failed",
                finished_s=round(settled_s, 6),
                elapsed_s=round(elapsed_s, 6),
                result=None,
                error=armed_err,
            )
            self._truth_jobs[ctx.job_id] = {**deepcopy(pub_rec), "truth": {"fault_source": "armed_fault"}}
            return SettlementOutcome(status="failed", result=deepcopy(pub_rec))

        public_result, truth_payload, runtime_err = self._execute_settled_job(ctx, settled_s)
        self._restore_job_conditions(ctx)
        self._active_job = None
        self._last_step_s = settled_s

        pub_rec = self._public_jobs[ctx.job_id]
        if runtime_err is not None:
            self._state = "faulted"
            self._fault_code = runtime_err
            pub_rec.update(
                ok=False,
                status="failed",
                finished_s=round(settled_s, 6),
                elapsed_s=round(elapsed_s, 6),
                result=deepcopy(public_result) if public_result else None,
                error=runtime_err,
            )
            self._truth_jobs[ctx.job_id] = {**deepcopy(pub_rec), "truth": deepcopy(truth_payload)}
            return SettlementOutcome(status="failed", result=deepcopy(pub_rec))

        self._state = "idle"
        pub_rec.update(
            ok=True,
            status="completed",
            finished_s=round(settled_s, 6),
            elapsed_s=round(elapsed_s, 6),
            result=deepcopy(public_result),
            error=None,
        )
        self._truth_jobs[ctx.job_id] = {**deepcopy(pub_rec), "truth": deepcopy(truth_payload)}
        return SettlementOutcome(status="completed", result=deepcopy(pub_rec))

    on_deadline = _on_job_settle

    def cancel(self, job_id: str | None = None) -> dict[str, Any]:
        world = self._require_world()
        if self._active_job is None:
            raise SimReadyR1AdapterError("NoActiveJob", f"{self._device_id} has no active job to cancel")
        ctx = self._active_job
        if job_id is not None and job_id != ctx.job_id:
            raise SimReadyR1AdapterError("NoActiveJob", f"Job {job_id!r} is not active on {self._device_id}")
        world.cancel_job(ctx.job_id)
        now_s = float(world.time_s)
        self._restore_job_conditions(ctx)
        self._active_job = None
        self._state = "idle"
        pub_rec = self._public_jobs[ctx.job_id]
        pub_rec.update(
            ok=False,
            status="cancelled",
            finished_s=round(now_s, 6),
            elapsed_s=round(max(0.0, now_s - ctx.started_s), 6),
            result={"op": ctx.op, "cancelled": True},
            error="cancelled",
        )
        self._truth_jobs[ctx.job_id] = {**deepcopy(pub_rec), "truth": {"cancelled": True}}
        return deepcopy(pub_rec)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SimReadyR1AdapterError("NotFaulted", f"{self._device_id} is not in faulted state")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR1AdapterError("InvalidParameter", "params must be a mapping")
        if params:
            raise SimReadyR1AdapterError(
                "InvalidParameter",
                f"{self._device_id} does not support set_parameters keys {sorted(str(k) for k in params)}",
            )
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        raise SimReadyR1AdapterError(
            "InvalidParameter",
            f"{self._device_id} has no operation {operation!r}",
        )

    def job_result(self, job_id: str) -> dict[str, Any]:
        jid = _check_nonempty_str(job_id, name="job_id")
        if jid not in self._public_jobs:
            raise SimReadyR1AdapterError("NoActiveJob", f"Unknown job_id {jid!r} on {self._device_id}")
        return deepcopy(self._public_jobs[jid])

    def step_to(self, time_s: float) -> list[SettlementEvent]:
        check_monotonic_time(self._last_step_s, time_s)
        self._last_step_s = float(time_s)
        if self._world is not None and time_s > self._world.time_s:
            return list(self._world.advance_to(time_s).settled)
        return []

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def _extra_public_fields(self) -> dict[str, Any]:
        return {}

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {}

    def inspect(self) -> dict[str, Any]:
        confirmed = {
            sid: (self._world.occupant((self._device_id, sid)) if self._world is not None else self._positions[sid])
            for sid in self.SLOT_NAMES
        }
        occupied = {sid: cid for sid, cid in confirmed.items() if cid is not None}
        out: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self._label,
            "state": self._state,
            "attached": self._world is not None,
            "world_id": self._world.world_id if self._world is not None else None,
            "slot_count": len(self.SLOT_NAMES),
            "slot_names": list(self.SLOT_NAMES),
            "accepted_formats": list(self.ACCEPTED_FORMATS),
            self.ACCESS_FIELD: self._access_open,
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        out.update(self._extra_public_fields())
        return out

    def truth(self) -> dict[str, Any]:
        hidden = deepcopy(self._hidden_meta)
        hidden["physical_positions"] = dict(self._positions)
        hidden["consumable_ledger"] = dict(self._consumable_ledger)
        hidden["waste_ledger"] = dict(self._waste_ledger)
        hidden["job_ledger"] = deepcopy(self._truth_jobs)
        hidden.update(self._extra_hidden_fields())
        return {
            **self.inspect(),
            "hidden_meta": hidden,
        }


# ---------------------------------------------------------------------------
# Group A: 6 SBS Liquid Handling & Dispensing Adapters
# (reusing liquid_model.py + LabWorld.transfer_plate_batch)
# ---------------------------------------------------------------------------


class _WorldSimReadyLiquidBase(_WorldSimReadyR1Base):
    """Shared SBS liquid-handler base delegating all physics to ``LabWorld.transfer_plate_batch``."""

    ACCESS_FIELD: str = "shield_open"
    DISPENSE_MECHANISM: Literal["air_displacement", "positive_displacement"] = "air_displacement"
    CHANNELS: int = 8
    MIN_VOLUME_UL: float = 0.5
    MAX_VOLUME_UL: float = 1000.0
    CONSUMABLE_KIND: str = "pipette_tips"
    DEFAULT_CONSUMABLE_CAPACITY: int | None = None
    AIR_REL_BIAS_MAX: float = 0.004
    PD_FILM_GLYCEROL_50: float = 0.002

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        ambient_rh: float = 0.45,
        consumable_capacity: int | None = None,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._consumable_capacity: int | None = (
            _require_positive_int(consumable_capacity, name="consumable_capacity")
            if consumable_capacity is not None
            else self.DEFAULT_CONSUMABLE_CAPACITY
        )
        self._consumables_used: int = 0
        self._batches_completed: int = 0
        self._transfers_completed: int = 0
        self._machine_params: dict[str, Any] = self._build_machine_params(int(seed))
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            ambient_rh=ambient_rh,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _build_machine_params(self, seed: int) -> dict[str, Any]:
        machine = deepcopy(lm.sample_machine(seed, quirk="mild"))
        if self.DISPENSE_MECHANISM == "positive_displacement":
            # Positive-displacement piston contacts liquid directly: zero air-cushion lag,
            # minimal wall film even on viscous glycerol_50, tight micro-volume repeatability.
            machine["viscous_lag_liquids"] = ()
            f_film = dict(machine["f_film"])
            f_film["glycerol_50"] = float(self.PD_FILM_GLYCEROL_50)
            f_film["water"] = min(float(f_film["water"]), 0.001)
            machine["f_film"] = f_film
            machine["b_rel"] = max(-0.002, min(0.002, float(machine["b_rel"])))
            machine["b_abs_ul"] = max(-0.015, min(0.015, float(machine["b_abs_ul"]) * 0.15))
            machine["sigma0_ul"] = 0.012
            machine["c_rel"] = 0.004
        else:
            # Air-displacement handler exhibits full viscous air-cushion lag on glycerol_50
            # via liquid_model.py's canonical viscous_underdraw equations.
            machine["viscous_lag_liquids"] = ("glycerol_50",)
            machine["tau_w_s"] = float(_param("simready_lh.viscous_air_tau_w_s"))
            bias_cap = float(self.AIR_REL_BIAS_MAX)
            machine["b_rel"] = max(-bias_cap, min(bias_cap, float(machine["b_rel"])))
        return machine

    def _slot_of_carrier(self, carrier_id: str) -> str | None:
        world = self._require_world()
        for sid in self.SLOT_NAMES:
            if world.occupant((self._device_id, sid)) == carrier_id:
                return sid
        return None

    def reload_consumables(self, count: int | None = None) -> dict[str, Any]:
        """Replenish declared tip racks, positive-displacement syringes, or spool cartridge."""
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"Cannot reload consumables while {self._device_id} is running")
        if count is not None:
            self._consumable_capacity = _require_positive_int(count, name="count")
        self._consumables_used = 0
        return self.inspect()

    def transfer_batch(
        self,
        transfers: Sequence[Any],
        *,
        liquid_class: str = "water",
        liquid_preset: str | None = None,
        tip_policy: str = "new",
        aspirate_flow_ul_s: float | None = None,
        dispense_flow_ul_s: float | None = None,
        aspirate_height_mm: float = 1.0,
        dispense_height_mm: float = 1.0,
        require_on_deck: bool = True,
        label: str | None = None,
    ) -> dict[str, Any]:
        """Execute a multi-channel batch transfer via ``LabWorld.transfer_plate_batch``.

        Strictly enforces front safety shield closure, vendor volume range, channel-parallel
        timing, and declared consumable inventory without peeking at hidden well liquid volumes.
        """
        world = self._require_ready_for_job(require_closed=True)
        if not transfers or isinstance(transfers, (str, bytes)):
            raise SimReadyR1AdapterError("InvalidParameter", "transfers must be a non-empty sequence")
        if tip_policy not in ("new", "reuse"):
            raise SimReadyR1AdapterError("InvalidParameter", f"tip_policy must be 'new' or 'reuse', got {tip_policy!r}")
        if liquid_class not in lm.LIQUIDS:
            raise SimReadyR1AdapterError(
                "InvalidParameter",
                f"Unknown liquid_class {liquid_class!r}; expected one of {lm.LIQUIDS}",
            )

        # Public-only validation of transfer coordinates and vendor volume limits (zero peeking at hidden well volumes).
        normalized: list[dict[str, Any]] = []
        for idx, raw in enumerate(transfers):
            if isinstance(raw, Mapping):
                src_cid = _check_nonempty_str(raw.get("src_carrier_id", raw.get("source_carrier")), name=f"transfers[{idx}].src_carrier_id")
                src_w = _check_nonempty_str(raw.get("src_well", raw.get("source_well")), name=f"transfers[{idx}].src_well")
                dst_cid = _check_nonempty_str(raw.get("dst_carrier_id", raw.get("target_carrier")), name=f"transfers[{idx}].dst_carrier_id")
                dst_w = _check_nonempty_str(raw.get("dst_well", raw.get("target_well")), name=f"transfers[{idx}].dst_well")
                vol_ul = _require_in_range(
                    raw.get("volume_ul"),
                    name=f"transfers[{idx}].volume_ul",
                    lo=self.MIN_VOLUME_UL,
                    hi=self.MAX_VOLUME_UL,
                )
                step_liq = str(raw.get("liquid_class", liquid_class))
                if step_liq not in lm.LIQUIDS:
                    raise SimReadyR1AdapterError("InvalidParameter", f"transfers[{idx}] unknown liquid_class {step_liq!r}")
            elif isinstance(raw, (tuple, list)) and len(raw) == 5:
                src_cid = _check_nonempty_str(raw[0], name=f"transfers[{idx}][0]")
                src_w = _check_nonempty_str(raw[1], name=f"transfers[{idx}][1]")
                dst_cid = _check_nonempty_str(raw[2], name=f"transfers[{idx}][2]")
                dst_w = _check_nonempty_str(raw[3], name=f"transfers[{idx}][3]")
                vol_ul = _require_in_range(
                    raw[4],
                    name=f"transfers[{idx}][4]",
                    lo=self.MIN_VOLUME_UL,
                    hi=self.MAX_VOLUME_UL,
                )
                step_liq = liquid_class
            else:
                raise SimReadyR1AdapterError(
                    "InvalidParameter",
                    f"transfers[{idx}] must be a 5-tuple or mapping",
                )
            if require_on_deck:
                if self._slot_of_carrier(src_cid) is None:
                    raise SimReadyR1AdapterError(
                        "SlotEmpty",
                        f"Source carrier {src_cid!r} is not seated on {self._device_id} deck",
                    )
                if self._slot_of_carrier(dst_cid) is None:
                    raise SimReadyR1AdapterError(
                        "SlotEmpty",
                        f"Destination carrier {dst_cid!r} is not seated on {self._device_id} deck",
                    )
            normalized.append(
                {
                    "src_carrier_id": src_cid,
                    "src_well": src_w,
                    "dst_carrier_id": dst_cid,
                    "dst_well": dst_w,
                    "volume_ul": vol_ul,
                    "liquid_class": step_liq,
                }
            )

        n_transfers = len(normalized)
        consumables_needed = n_transfers if tip_policy == "new" else min(n_transfers, self.CHANNELS)
        if self._consumable_capacity is not None:
            remaining = self._consumable_capacity - self._consumables_used
            if consumables_needed > remaining:
                raise SimReadyR1AdapterError(
                    "ConsumableExhausted",
                    f"{self._device_id} needs {consumables_needed} {self.CONSUMABLE_KIND} but only {remaining} remain",
                )

        preset_name = liquid_class if liquid_preset is None else str(liquid_preset)
        if preset_name not in lm.LIQUIDS:
            raise SimReadyR1AdapterError(
                "InvalidParameter",
                f"Unknown liquid_preset {preset_name!r}; expected one of {lm.LIQUIDS}",
            )
        knobs: dict[str, Any] = {
            "liquid_class": preset_name,
            "tip": tip_policy,
            "aspirate_height_mm": _require_in_range(aspirate_height_mm, name="aspirate_height_mm", lo=0.0, hi=10.0),
            "dispense_height_mm": _require_in_range(dispense_height_mm, name="dispense_height_mm", lo=0.0, hi=10.0),
            "lld": False,
        }
        if aspirate_flow_ul_s is not None:
            knobs["aspirate_flow_ul_s"] = _require_in_range(aspirate_flow_ul_s, name="aspirate_flow_ul_s", lo=1.0, hi=300.0)
        if dispense_flow_ul_s is not None:
            knobs["dispense_flow_ul_s"] = _require_in_range(dispense_flow_ul_s, name="dispense_flow_ul_s", lo=1.0, hi=300.0)

        waves = ceil(n_transfers / float(self.CHANNELS))
        duration_s = round(waves * float(_param("simready_lh.cycle_overhead_s")), 4)

        started_s = float(world.time_s)
        jid = self._next_job_id("transfer_batch")

        if self._armed_fault is not None:
            err_code = self._armed_fault
            self._armed_fault = None
            world.advance_by(duration_s)
            finished_s = float(world.time_s)
            self._state = "faulted"
            self._fault_code = err_code
            self._last_step_s = finished_s
            pub_rec = {
                "ok": False,
                "job_id": jid,
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "op": "transfer_batch",
                "status": "failed",
                "started_s": round(started_s, 6),
                "expected_finish_s": round(finished_s, 6),
                "finished_s": round(finished_s, 6),
                "elapsed_s": round(finished_s - started_s, 6),
                "parameters": {
                    "transfer_count": n_transfers,
                    "liquid_class": liquid_class,
                    "tip_policy": tip_policy,
                },
                "result": None,
                "error": err_code,
            }
            self._public_jobs[jid] = pub_rec
            self._truth_jobs[jid] = {**deepcopy(pub_rec), "truth": {"fault_source": "armed_fault"}}
            return deepcopy(pub_rec)

        receipt = world.transfer_plate_batch(
            self._device_id,
            normalized,
            liquid_class=liquid_class,
            knobs=knobs,
            machine=self._machine_params,
            tip_policy=tip_policy,
            drop_final_tip=True,
            duration_s=duration_s,
            aspirate_column=False,
            label=label,
            params={
                "asset_id": self._asset_id,
                "mechanism": self.DISPENSE_MECHANISM,
                "channels": self.CHANNELS,
            },
        )
        finished_s = float(world.time_s)
        self._last_step_s = finished_s
        self._batches_completed += 1
        self._transfers_completed += n_transfers
        self._consumables_used += consumables_needed
        self._consumable_ledger[self.CONSUMABLE_KIND] = (
            self._consumable_ledger.get(self.CONSUMABLE_KIND, 0.0) + float(consumables_needed)
        )

        # Accumulate evaluator-only waste summary from BatchTransferReceipt truth.
        rec_truth = receipt.truth()
        self._waste_ledger["liquid_ul"] = self._waste_ledger.get("liquid_ul", 0.0) + float(rec_truth["total_waste_ul"])
        for cname, amt in rec_truth["waste_components"].items():
            self._waste_ledger[cname] = self._waste_ledger.get(cname, 0.0) + float(amt)

        public_result = {
            "op": "transfer_batch",
            "mechanism": self.DISPENSE_MECHANISM,
            "channels": self.CHANNELS,
            "waves": waves,
            "transfer_count": n_transfers,
            "total_commanded_ul": round(float(receipt.total_commanded_ul), 6),
            "liquid_class": liquid_class,
            "tip_policy": tip_policy,
            "consumable_kind": self.CONSUMABLE_KIND,
            "consumables_used": consumables_needed,
            "batch_receipt": receipt.inspect(),
        }
        pub_rec = {
            "ok": True,
            "job_id": jid,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "op": "transfer_batch",
            "status": "completed",
            "started_s": round(started_s, 6),
            "expected_finish_s": round(finished_s, 6),
            "finished_s": round(finished_s, 6),
            "elapsed_s": round(finished_s - started_s, 6),
            "parameters": {
                "transfer_count": n_transfers,
                "liquid_class": liquid_class,
                "liquid_preset": preset_name,
                "tip_policy": tip_policy,
                "aspirate_flow_ul_s": aspirate_flow_ul_s,
                "dispense_flow_ul_s": dispense_flow_ul_s,
            },
            "result": public_result,
            "error": None,
        }
        self._public_jobs[jid] = pub_rec
        self._truth_jobs[jid] = {
            **deepcopy(pub_rec),
            "truth": {
                "total_aspirated_ul": rec_truth["total_aspirated_ul"],
                "total_delivered_ul": rec_truth["total_delivered_ul"],
                "total_waste_ul": rec_truth["total_waste_ul"],
                "total_overflow_ul": rec_truth["total_overflow_ul"],
                "step_truths": rec_truth["step_truths"],
            },
        }
        return deepcopy(pub_rec)

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "transfer_batch" if operation is None else str(operation)
        if op == "transfer_batch":
            return self.transfer_batch(**kwargs)
        if op == "reload_consumables":
            return self.reload_consumables(**kwargs)
        raise SimReadyR1AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports transfer_batch or reload_consumables, got {op!r}",
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        remaining = (
            max(0, self._consumable_capacity - self._consumables_used)
            if self._consumable_capacity is not None
            else None
        )
        return {
            "dispense_mechanism": self.DISPENSE_MECHANISM,
            "channels": self.CHANNELS,
            "volume_range_ul": [self.MIN_VOLUME_UL, self.MAX_VOLUME_UL],
            "consumable_kind": self.CONSUMABLE_KIND,
            "consumables_used_total": self._consumables_used,
            "consumable_remaining": remaining,
            "batches_completed": self._batches_completed,
            "transfers_completed": self._transfers_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "machine_params": deepcopy(self._machine_params),
        }


class WorldHamiltonMicrolabStarAdapter(_WorldSimReadyLiquidBase):
    """Hamilton Microlab STAR air-displacement liquid handler (CO-RE 96 + 8-ch, 0.5 to 1000 uL)."""

    ASSET_ID = "hamilton_microlab_star"
    DEFAULT_LABEL = "Hamilton Microlab STAR"
    SLOT_NAMES = ("deck_1", "deck_2", "deck_3", "deck_4", "tip_rack", "reservoir")
    DISPENSE_MECHANISM = "air_displacement"
    CHANNELS = 96
    MIN_VOLUME_UL = 0.5
    MAX_VOLUME_UL = 1000.0
    CONSUMABLE_KIND = "hamilton_core_tips"
    AIR_REL_BIAS_MAX = 0.004


class WorldBeckmanBiomekI5I7Adapter(_WorldSimReadyLiquidBase):
    """Beckman Coulter Biomek i5/i7 air-displacement liquid handler (Span-8 + 96/384, 0.5 to 1000 uL)."""

    ASSET_ID = "beckman_biomek_i5_i7"
    DEFAULT_LABEL = "Beckman Coulter Biomek i5/i7"
    SLOT_NAMES = ("deck_1", "deck_2", "deck_3", "deck_4", "tip_rack", "reservoir")
    DISPENSE_MECHANISM = "air_displacement"
    CHANNELS = 96
    MIN_VOLUME_UL = 0.5
    MAX_VOLUME_UL = 1000.0
    CONSUMABLE_KIND = "biomek_pipette_tips"
    AIR_REL_BIAS_MAX = 0.005


class WorldTecanFluentEvoAdapter(_WorldSimReadyLiquidBase):
    """Tecan Fluent / EVO air-displacement workstation (8-ch FCA + 96 MCA, 0.5 to 1000 uL)."""

    ASSET_ID = "tecan_fluent_evo"
    DEFAULT_LABEL = "Tecan Fluent / Freedom EVO"
    SLOT_NAMES = ("deck_1", "deck_2", "deck_3", "deck_4", "tip_rack", "reservoir")
    DISPENSE_MECHANISM = "air_displacement"
    CHANNELS = 96
    MIN_VOLUME_UL = 0.5
    MAX_VOLUME_UL = 1000.0
    CONSUMABLE_KIND = "tecan_dti_tips"
    AIR_REL_BIAS_MAX = 0.0045


class WorldIntegraViaflo96Adapter(_WorldSimReadyLiquidBase):
    """INTEGRA VIAFLO 96 synchronous 96-channel air-displacement pipette (0.5 to 1250 uL)."""

    ASSET_ID = "integra_viaflo_96"
    DEFAULT_LABEL = "INTEGRA VIAFLO 96"
    SLOT_NAMES = ("stage_a", "stage_b", "tip_rack")
    DISPENSE_MECHANISM = "air_displacement"
    CHANNELS = 96
    MIN_VOLUME_UL = 0.5
    MAX_VOLUME_UL = 1250.0
    CONSUMABLE_KIND = "integra_griptips"
    AIR_REL_BIAS_MAX = 0.006


class WorldSptDragonflyDiscoveryAdapter(_WorldSimReadyLiquidBase):
    """SPT Labtech dragonfly discovery 10-channel positive-displacement dispenser (0.2 to 4000 uL)."""

    ASSET_ID = "spt_dragonfly_discovery"
    DEFAULT_LABEL = "SPT Labtech dragonfly discovery"
    SLOT_NAMES = ("source_deck", "target_deck_1", "target_deck_2", "syringe_rack")
    DISPENSE_MECHANISM = "positive_displacement"
    CHANNELS = 10
    MIN_VOLUME_UL = 0.2
    MAX_VOLUME_UL = 4000.0
    CONSUMABLE_KIND = "dragonfly_pd_syringes"
    PD_FILM_GLYCEROL_50 = 0.002


class WorldSptMosquitoHvAdapter(_WorldSimReadyLiquidBase):
    """SPT Labtech mosquito HV 16-channel spool-tip positive-displacement handler (0.5 to 5.0 uL)."""

    ASSET_ID = "spt_mosquito_hv"
    DEFAULT_LABEL = "SPT Labtech mosquito HV"
    SLOT_NAMES = ("deck_1", "deck_2", "deck_3", "deck_4", "spool_bay")
    DISPENSE_MECHANISM = "positive_displacement"
    CHANNELS = 16
    MIN_VOLUME_UL = 0.5
    MAX_VOLUME_UL = 5.0
    CONSUMABLE_KIND = "mosquito_hv_spool_tips"
    DEFAULT_CONSUMABLE_CAPACITY = 36000
    PD_FILM_GLYCEROL_50 = 0.0015


# ---------------------------------------------------------------------------
# Group B: 2 Automated Dual-Bucket SBS Microplate Centrifuges
# (reusing UnifiedLabClock + SpinConditions + PelletClockHook)
# ---------------------------------------------------------------------------


class _WorldSimReadyCentrifugeBase(_WorldSimReadyR1Base):
    """Dual-bucket automated SBS microplate centrifuge with balance interlock and sedimentation."""

    SLOT_NAMES = ("bucket_1", "bucket_2")
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "microplate_384", "deepwell_96", "pcr_plate_96")
    MIN_RCF_G: float = 100.0
    MAX_RCF_G: float = 3120.0
    MAX_IMBALANCE_G: float = 1.5

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        ambient_rh: float = 0.45,
        max_imbalance_g: float | None = None,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._max_imbalance_g: float = (
            _require_finite_float(max_imbalance_g, name="max_imbalance_g")
            if max_imbalance_g is not None
            else float(self.MAX_IMBALANCE_G)
        )
        self._runs_completed: int = 0
        self._imbalance_faults: int = 0
        self._last_imbalance_g: float = 0.0
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            ambient_rh=ambient_rh,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _on_world_attached(self, world: LabWorld) -> None:
        # Idempotently attach PelletClockHook onto UnifiedLabClock so three-pool cell/particle
        # wells undergo true centrifugal sedimentation under SpinConditions.
        existing_ids = {h.hook_id for h in world.process_hooks()}
        if PELLET_CLOCK_HOOK_ID not in existing_ids:
            default_kin = pellet_clock.PelletKinetics(
                speed_mm_s=4.0e-5,
                compaction=0.015,
                rcf_damage_per_s=0.0,
            )
            register_pellet_clock_hook(world, default_kinetics=default_kin, exist_ok=True)

    @staticmethod
    def _bucket_liquid_mass_g(world: LabWorld, carrier_id: str) -> float:
        carrier = world.get_carrier(carrier_id)
        wells = world.clock.view(carrier.plate) if carrier.plate.id in world.clock.tracked() else carrier.plate.wells
        total_ul = sum(max(0.0, float(w.volume_ul)) for w in wells.values())
        return total_ul * 1e-3  # ~1 mg/uL aqueous mass estimate

    def start_spin(
        self,
        *,
        rcf_g: float,
        duration_s: float,
        temperature_c: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a dual-bucket microplate spin.

        Public guard rejects empty or single-bucket unbalanced loads immediately using only
        public ``confirmed_positions``. Hidden liquid mass imbalance between two seated plates
        is NEVER checked at t=0 (zero 0-time truth oracle); instead, the rotor ramps up and
        the accelerometer trips a runtime ``rotor_imbalance`` fault at settlement.
        """
        world = self._require_ready_for_job(require_closed=True)
        rcf = _require_in_range(rcf_g, name="rcf_g", lo=self.MIN_RCF_G, hi=self.MAX_RCF_G)
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        temp_c = (
            _require_in_range(temperature_c, name="temperature_c", lo=4.0, hi=40.0)
            if temperature_c is not None
            else self._ambient_c
        )

        c1 = self.carrier_at("bucket_1")
        c2 = self.carrier_at("bucket_2")
        if c1 is None and c2 is None:
            raise SimReadyR1AdapterError("SlotEmpty", f"{self._device_id} buckets are empty; load balanced plates first")
        if (c1 is None) != (c2 is None):
            raise SimReadyR1AdapterError(
                "ImbalanceInterlock",
                f"{self._device_id} has only one occupied bucket ({c1 or c2}); load a counterweight plate in the opposite bucket",
            )

        assert c1 is not None and c2 is not None
        # Compute hidden mass imbalance ONLY to decide internal runtime trip time during ramp-up,
        # never rejecting at t=0 and never exposing the hidden trip time in public admission receipt.
        m1 = self._bucket_liquid_mass_g(world, c1)
        m2 = self._bucket_liquid_mass_g(world, c2)
        imbalance_g = abs(m1 - m2)
        will_trip = imbalance_g > self._max_imbalance_g

        # Public receipt always reports the requested expected_finish_s; if hidden imbalance triggers,
        # schedule the actual ramp-up fault detection deadline (or full run if balanced).
        detect_s = min(dur, float(_param("centrifuge.imbalance_detect_s")))
        if will_trip:
            # Schedule at detect_s while keeping public expected_finish_s strictly equal to requested dur (S2).
            actual_dur_s = detect_s
            spin_cond = SpinConditions(
                temperature_c=temp_c,
                relative_humidity=0.70,
                rcf_g=min(rcf, 300.0),
            )
        else:
            actual_dur_s = dur
            spin_cond = SpinConditions(
                temperature_c=temp_c,
                relative_humidity=0.70,
                rcf_g=rcf,
            )

        pub = self._admit_timed_job(
            op="spin",
            duration_s=actual_dur_s,
            plan={
                "bucket_1_carrier": c1,
                "bucket_2_carrier": c2,
                "rcf_g": rcf,
                "requested_duration_s": dur,
                "temperature_c": temp_c,
                "will_trip_imbalance": will_trip,
                "imbalance_g": imbalance_g,
            },
            public_params={
                "rcf_g": rcf,
                "duration_s": dur,
                "temperature_c": temp_c,
            },
            active_slot_conditions={"bucket_1": spin_cond, "bucket_2": spin_cond},
            job_id=job_id,
        )
        # Keep public expected_finish_s identical to started_s + requested dur so admission never leaks hidden imbalance.
        nominal_finish = round(float(pub["started_s"]) + dur, 6)
        pub["expected_finish_s"] = nominal_finish
        self._public_jobs[pub["job_id"]]["expected_finish_s"] = nominal_finish
        return pub

    def next_deadline_s(self) -> float | None:
        if self._active_job is None:
            return None
        # Public deadline reports the nominal requested finish time (never leaks hidden early trip).
        return round(self._active_job.started_s + float(self._active_job.plan["requested_duration_s"]), 6)

    def _execute_settled_job(
        self,
        ctx: _ActiveR1Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        world = self._require_world()
        plan = ctx.plan
        self._last_imbalance_g = float(plan["imbalance_g"])
        if plan["will_trip_imbalance"]:
            self._imbalance_faults += 1
            return (
                {
                    "op": "spin",
                    "rcf_g": float(plan["rcf_g"]),
                    "duration_s": round(max(0.0, settled_s - ctx.started_s), 4),
                    "aborted_on_imbalance": True,
                },
                {
                    "imbalance_mass_g": round(float(plan["imbalance_g"]), 6),
                    "max_imbalance_g": self._max_imbalance_g,
                },
                "rotor_imbalance",
            )

        rcf = float(plan["rcf_g"])
        dur = float(plan["requested_duration_s"])
        for cid in (plan["bucket_1_carrier"], plan["bucket_2_carrier"]):
            carrier = world.get_carrier(cid)
            w_names = tuple(carrier.plate.wells.keys())
            if not w_names:
                continue
            settled = world.clock.settle_wells(carrier.plate, w_names)
            for wn, w in settled.items():
                new_w = _settle_particulate_profiles(w, rcf_g=rcf, duration_s=dur)
                carrier.plate.wells[wn] = new_w
            world.clock.commit_settlements(carrier.plate)

        self._runs_completed += 1
        return (
            {
                "op": "spin",
                "rcf_g": rcf,
                "duration_s": round(dur, 4),
                "temperature_c": float(plan["temperature_c"]),
                "buckets_spun": ["bucket_1", "bucket_2"],
            },
            {
                "imbalance_mass_g": round(float(plan["imbalance_g"]), 6),
                "max_imbalance_g": self._max_imbalance_g,
            },
            None,
        )

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "start_spin" if operation is None else str(operation)
        if op in ("start_spin", "spin"):
            return self.start_spin(**kwargs)
        raise SimReadyR1AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports start_spin, got {op!r}",
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "max_rcf_g": self.MAX_RCF_G,
            "rcf_range_g": [self.MIN_RCF_G, self.MAX_RCF_G],
            "runs_completed": self._runs_completed,
            "imbalance_faults": self._imbalance_faults,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "max_imbalance_g": self._max_imbalance_g,
            "last_imbalance_mass_g": round(self._last_imbalance_g, 6),
        }


class WorldAgilentVspinCentrifugeAdapter(_WorldSimReadyCentrifugeBase):
    """Agilent VSpin dual-bucket automated microplate centrifuge (up to 3120 g)."""

    ASSET_ID = "agilent_vspin_centrifuge"
    DEFAULT_LABEL = "Agilent VSpin Microplate Centrifuge"
    MIN_RCF_G = 100.0
    MAX_RCF_G = 3120.0
    MAX_IMBALANCE_G = 1.5


class WorldBionexHigCentrifugeAdapter(_WorldSimReadyCentrifugeBase):
    """BioNex HiG dual-bucket high-speed automated microplate centrifuge (up to 5000 g)."""

    ASSET_ID = "bionex_hig_centrifuge"
    DEFAULT_LABEL = "BioNex HiG Automated Centrifuge"
    MIN_RCF_G = 100.0
    MAX_RCF_G = 5000.0
    MAX_IMBALANCE_G = 1.5


# ---------------------------------------------------------------------------
# Group C: Thermo Cytomat Automated CO2 Incubator (door-open drift trap)
# ---------------------------------------------------------------------------


class WorldThermoCytomatIncubatorAdapter(_WorldSimReadyR1Base):
    """Thermo Scientific Cytomat automated CO2 incubator coupled to ``CultureClockHook``."""

    ASSET_ID = "thermo_cytomat_incubator"
    DEFAULT_LABEL = "Thermo Scientific Cytomat Incubator"
    SLOT_NAMES = ("slot_1", "slot_2", "slot_3", "slot_4", "slot_5", "slot_6")
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "microplate_384", "deepwell_96")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        ambient_rh: float = 0.45,
        temperature_c: float = 37.0,
        co2_pct: float = 5.0,
        relative_humidity: float = 0.95,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        t_lo, t_hi = _param("thermo_cytomat.temp_range_c")
        c_lo, c_hi = _param("thermo_cytomat.co2_range_pct")
        rh_lo, rh_hi = _param("thermo_cytomat.rh_range")
        self._setpoint_temp_c: float = _require_in_range(temperature_c, name="temperature_c", lo=t_lo, hi=t_hi)
        self._setpoint_co2_pct: float = _require_in_range(co2_pct, name="co2_pct", lo=c_lo, hi=c_hi)
        self._setpoint_rh: float = _require_in_range(relative_humidity, name="relative_humidity", lo=rh_lo, hi=rh_hi)
        self._door_open_since_s: float | None = None
        self._door_open_total_s: float = 0.0
        self._incubations_completed: int = 0
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            ambient_rh=ambient_rh,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _effective_chamber_conditions(self) -> Conditions:
        if self._access_open:
            # Door left open: chamber temperature drifts down toward ambient and humidity collapses,
            # pausing optimal culture growth and causing strong well evaporation via UnifiedLabClock.
            drop_c = float(_param("thermo_cytomat.door_open_temp_drop_c"))
            open_temp = max(self._ambient_c, self._setpoint_temp_c - drop_c)
            open_rh = min(self._setpoint_rh, float(_param("thermo_cytomat.door_open_rh")))
            return Conditions(temperature_c=open_temp, relative_humidity=open_rh, culture=False)
        return Conditions(
            temperature_c=self._setpoint_temp_c,
            relative_humidity=self._setpoint_rh,
            culture=True,
        )

    def _default_slot_conditions(self, slot_id: str) -> Conditions:
        return self._effective_chamber_conditions()

    def _apply_chamber_conditions(self, *, settle: bool = True) -> None:
        if self._world is None:
            return
        if settle:
            self._notify_slot_conditions(self.SLOT_NAMES)

    def _on_world_attached(self, world: LabWorld) -> None:
        register_culture_clock_hook(world, exist_ok=True)
        self._apply_chamber_conditions(settle=False)

    def _on_access_changed(self, *, open_state: bool) -> None:
        now_s = float(self._world.time_s) if self._world is not None else 0.0
        if open_state:
            self._door_open_since_s = now_s
        else:
            if self._door_open_since_s is not None:
                self._door_open_total_s += max(0.0, now_s - self._door_open_since_s)
                self._door_open_since_s = None
        self._apply_chamber_conditions(settle=True)

    def set_environment(
        self,
        *,
        temperature_c: float | None = None,
        co2_pct: float | None = None,
        relative_humidity: float | None = None,
    ) -> dict[str, Any]:
        """Update chamber temperature, CO2 %, and relative humidity setpoints."""
        t_lo, t_hi = _param("thermo_cytomat.temp_range_c")
        c_lo, c_hi = _param("thermo_cytomat.co2_range_pct")
        rh_lo, rh_hi = _param("thermo_cytomat.rh_range")
        if temperature_c is not None:
            self._setpoint_temp_c = _require_in_range(temperature_c, name="temperature_c", lo=t_lo, hi=t_hi)
        if co2_pct is not None:
            self._setpoint_co2_pct = _require_in_range(co2_pct, name="co2_pct", lo=c_lo, hi=c_hi)
        if relative_humidity is not None:
            self._setpoint_rh = _require_in_range(relative_humidity, name="relative_humidity", lo=rh_lo, hi=rh_hi)
        self._apply_chamber_conditions(settle=True)
        return self.inspect()

    def start_incubation(
        self,
        *,
        duration_s: float,
        temperature_c: float | None = None,
        co2_pct: float | None = None,
        relative_humidity: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a timed incubation interval; leaving the door open causes thermal/humidity drift."""
        self._require_ready_for_job(require_closed=False)
        if temperature_c is not None or co2_pct is not None or relative_humidity is not None:
            self.set_environment(
                temperature_c=temperature_c,
                co2_pct=co2_pct,
                relative_humidity=relative_humidity,
            )
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        cond = self._effective_chamber_conditions()
        return self._admit_timed_job(
            op="incubate",
            duration_s=dur,
            plan={
                "duration_s": dur,
                "door_open_during_run": self._access_open,
                "effective_temp_c": cond.temperature_c,
                "effective_rh": cond.relative_humidity,
            },
            public_params={
                "duration_s": dur,
                "temperature_c": self._setpoint_temp_c,
                "co2_pct": self._setpoint_co2_pct,
                "relative_humidity": self._setpoint_rh,
                "door_open": self._access_open,
            },
            active_slot_conditions=None,
            job_id=job_id,
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveR1Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        world = self._require_world()
        for sid in self.SLOT_NAMES:
            cid = self.carrier_at(sid)
            if cid is None:
                continue
            carrier = world.get_carrier(cid)
            w_names = tuple(carrier.plate.wells.keys())
            if w_names:
                settled = world.clock.settle_wells(carrier.plate, w_names)
                for wn, w in settled.items():
                    carrier.plate.wells[wn] = w
                world.clock.commit_settlements(carrier.plate)
        self._incubations_completed += 1
        eff = self._effective_chamber_conditions()
        return (
            {
                "op": "incubate",
                "duration_s": round(float(ctx.plan["duration_s"]), 4),
                "chamber_temperature_c": round(float(eff.temperature_c or self._ambient_c), 3),
                "chamber_relative_humidity": round(float(eff.relative_humidity or self._ambient_rh), 4),
                "door_open_warning": bool(ctx.plan["door_open_during_run"]),
            },
            {
                "door_open_during_run": bool(ctx.plan["door_open_during_run"]),
                "effective_temp_c": ctx.plan["effective_temp_c"],
                "effective_rh": ctx.plan["effective_rh"],
            },
            None,
        )

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR1AdapterError("InvalidParameter", "params must be a mapping")
        allowed = {"temperature_c", "co2_pct", "relative_humidity"}
        extra = sorted(set(params) - allowed)
        if extra:
            raise SimReadyR1AdapterError("InvalidParameter", f"Unknown Cytomat parameters: {extra}")
        return self.set_environment(
            temperature_c=params.get("temperature_c"),
            co2_pct=params.get("co2_pct"),
            relative_humidity=params.get("relative_humidity"),
        )

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "start_incubation" if operation is None else str(operation)
        if op in ("start_incubation", "incubate"):
            return self.start_incubation(**kwargs)
        if op == "set_environment":
            return self.set_environment(**kwargs)
        raise SimReadyR1AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports start_incubation or set_environment, got {op!r}",
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        eff = self._effective_chamber_conditions()
        return {
            "setpoint_temperature_c": self._setpoint_temp_c,
            "setpoint_co2_pct": self._setpoint_co2_pct,
            "setpoint_relative_humidity": self._setpoint_rh,
            "chamber_temperature_c": round(float(eff.temperature_c or self._ambient_c), 3),
            "chamber_relative_humidity": round(float(eff.relative_humidity or self._ambient_rh), 4),
            "incubations_completed": self._incubations_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        open_extra = 0.0
        if self._door_open_since_s is not None and self._world is not None:
            open_extra = max(0.0, float(self._world.time_s) - self._door_open_since_s)
        return {
            "door_open_total_s": round(self._door_open_total_s + open_extra, 4),
        }


# ---------------------------------------------------------------------------
# Group D: INHECO SCILA + ODTC 96 + ThermoShake Integrated Thermal/Shake Module
# ---------------------------------------------------------------------------


class WorldInhecoScilaOdtcThermoshakeAdapter(_WorldSimReadyR1Base):
    """INHECO integrated SBS platform: ODTC 96 thermal cycler, ThermoShake, and SCILA incubator."""

    ASSET_ID = "inheco_scila_odtc_thermoshake"
    DEFAULT_LABEL = "INHECO SCILA + ODTC + ThermoShake"
    SLOT_NAMES = ("odtc_block", "thermoshake", "scila_chamber")
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "microplate_384", "pcr_plate_96", "deepwell_96")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        ambient_rh: float = 0.45,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._odtc_lid_closed: bool = False
        self._odtc_lid_temp_c: float = 105.0
        self._odtc_block_temp_c: float = float(ambient_c)
        self._thermoshake_temp_c: float = float(ambient_c)
        self._thermoshake_rpm: float = 0.0
        self._scila_temp_c: float = 37.0
        self._scila_rh: float = 0.92
        self._cycles_completed: int = 0
        self._shakes_completed: int = 0
        self._unsealed_odtc_runs: int = 0
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            ambient_rh=ambient_rh,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _default_slot_conditions(self, slot_id: str) -> Conditions:
        if slot_id == "scila_chamber":
            return Conditions(temperature_c=self._scila_temp_c, relative_humidity=self._scila_rh, culture=True)
        return Conditions(temperature_c=self._ambient_c, relative_humidity=self._ambient_rh)

    def _on_world_attached(self, world: LabWorld) -> None:
        register_culture_clock_hook(world, exist_ok=True)

    def open_odtc_lid(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"Cannot move ODTC lid while {self._device_id} is running")
        self._odtc_lid_closed = False
        return self.inspect()

    def close_odtc_lid(self, *, lid_temperature_c: float = 105.0) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR1AdapterError("DeviceBusy", f"Cannot move ODTC lid while {self._device_id} is running")
        lo, hi = _param("inheco_odtc.lid_temp_range_c")
        self._odtc_lid_temp_c = _require_in_range(lid_temperature_c, name="lid_temperature_c", lo=lo, hi=hi)
        self._odtc_lid_closed = True
        return self.inspect()

    def start_thermal_cycle(
        self,
        *,
        block_temperature_c: float = 95.0,
        duration_s: float = 600.0,
        cycles: int = 1,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run an ODTC 96 thermal cycle on ``odtc_block``.

        I3 non-blind trap: running at elevated temperature with ``odtc_lid_closed=False`` is
        permitted without a 0-time truth oracle, but exposes the plate to dry convective air
        (``lid_open_rh``) so ``UnifiedLabClock`` produces severe evaporation loss compared to
        running with the motorized heated lid closed (``lid_closed_rh``).
        """
        self._require_ready_for_job(require_closed=False)
        carrier = self._confirmed_carrier("odtc_block")
        t_lo, t_hi = _param("inheco_odtc.block_temp_range_c")
        block_t = _require_in_range(block_temperature_c, name="block_temperature_c", lo=t_lo, hi=t_hi)
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        n_cycles = _require_positive_int(cycles, name="cycles", lo=1, hi=100)

        lid_closed = bool(self._odtc_lid_closed)
        heated_lid_ok = lid_closed and self._odtc_lid_temp_c >= block_t
        eff_rh = float(_param("inheco_odtc.lid_closed_rh")) if heated_lid_ok else float(_param("inheco_odtc.lid_open_rh"))
        self._odtc_block_temp_c = block_t
        if not heated_lid_ok:
            self._unsealed_odtc_runs += 1

        return self._admit_timed_job(
            op="thermal_cycle",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "slot_id": "odtc_block",
                "block_temperature_c": block_t,
                "duration_s": dur,
                "cycles": n_cycles,
                "odtc_lid_closed": lid_closed,
                "heated_lid_engaged": heated_lid_ok,
                "effective_rh": eff_rh,
            },
            public_params={
                "block_temperature_c": block_t,
                "duration_s": dur,
                "cycles": n_cycles,
                "odtc_lid_closed": lid_closed,
                "odtc_lid_temperature_c": self._odtc_lid_temp_c,
            },
            active_slot_conditions={
                "odtc_block": Conditions(temperature_c=block_t, relative_humidity=eff_rh),
            },
            job_id=job_id,
        )

    def start_shake(
        self,
        *,
        rpm: float = 1200.0,
        duration_s: float = 120.0,
        temperature_c: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run orbital shaking and temperature control on ``thermoshake`` with particulate resuspension."""
        self._require_ready_for_job(require_closed=False)
        carrier = self._confirmed_carrier("thermoshake")
        r_lo, r_hi = _param("inheco_thermoshake.rpm_range")
        t_lo, t_hi = _param("inheco_thermoshake.temp_range_c")
        speed_rpm = _require_in_range(rpm, name="rpm", lo=r_lo, hi=r_hi)
        dur = _require_finite_float(duration_s, name="duration_s")
        if dur <= 0.0:
            raise SimReadyR1AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        temp_c = (
            _require_in_range(temperature_c, name="temperature_c", lo=t_lo, hi=t_hi)
            if temperature_c is not None
            else self._ambient_c
        )
        accel = _orbital_accel_m_s2(speed_rpm, float(_param("inheco_thermoshake.orbit_radius_mm")))
        self._thermoshake_temp_c = temp_c
        self._thermoshake_rpm = speed_rpm

        return self._admit_timed_job(
            op="shake",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "slot_id": "thermoshake",
                "rpm": speed_rpm,
                "duration_s": dur,
                "temperature_c": temp_c,
                "shaking_accel_m_s2": accel,
            },
            public_params={
                "rpm": speed_rpm,
                "duration_s": dur,
                "temperature_c": temp_c,
            },
            active_slot_conditions={
                "thermoshake": Conditions(
                    temperature_c=temp_c,
                    relative_humidity=self._ambient_rh,
                    shaking_accel_m_s2=accel,
                ),
            },
            job_id=job_id,
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveR1Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["carrier_id"])
        w_names = tuple(carrier.plate.wells.keys())

        if ctx.op == "thermal_cycle":
            if w_names:
                settled = world.clock.settle_wells(carrier.plate, w_names)
                for wn, w in settled.items():
                    carrier.plate.wells[wn] = w
                world.clock.commit_settlements(carrier.plate)
            self._cycles_completed += int(plan["cycles"])
            self._odtc_block_temp_c = self._ambient_c
            return (
                {
                    "op": "thermal_cycle",
                    "block_temperature_c": float(plan["block_temperature_c"]),
                    "duration_s": round(float(plan["duration_s"]), 4),
                    "cycles": int(plan["cycles"]),
                    "odtc_lid_closed": bool(plan["odtc_lid_closed"]),
                    "heated_lid_engaged": bool(plan["heated_lid_engaged"]),
                },
                {
                    "effective_rh": float(plan["effective_rh"]),
                    "heated_lid_engaged": bool(plan["heated_lid_engaged"]),
                },
                None,
            )

        # ThermoShake orbital resuspension
        rpm = float(plan["rpm"])
        dur = float(plan["duration_s"])
        resuspend_eff = 1.0 - exp(-(rpm / 800.0) * (dur / 60.0)) if rpm > 0.0 else 0.0
        if w_names:
            settled = world.clock.settle_wells(carrier.plate, w_names)
            for wn, w in settled.items():
                carrier.plate.wells[wn] = _resuspend_particulate_profiles(w, resuspend_eff)
            world.clock.commit_settlements(carrier.plate)
        self._shakes_completed += 1
        self._thermoshake_rpm = 0.0
        return (
            {
                "op": "shake",
                "rpm": rpm,
                "duration_s": round(dur, 4),
                "temperature_c": float(plan["temperature_c"]),
                "shaking_accel_m_s2": round(float(plan["shaking_accel_m_s2"]), 4),
            },
            {
                "resuspension_efficiency": round(resuspend_eff, 6),
            },
            None,
        )

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR1AdapterError("InvalidParameter", "params must be a mapping")
        allowed = {"odtc_lid_temperature_c", "scila_temperature_c", "scila_relative_humidity"}
        extra = sorted(set(params) - allowed)
        if extra:
            raise SimReadyR1AdapterError("InvalidParameter", f"Unknown INHECO parameters: {extra}")
        if "odtc_lid_temperature_c" in params:
            lo, hi = _param("inheco_odtc.lid_temp_range_c")
            self._odtc_lid_temp_c = _require_in_range(params["odtc_lid_temperature_c"], name="odtc_lid_temperature_c", lo=lo, hi=hi)
        if "scila_temperature_c" in params:
            lo, hi = _param("inheco_scila.temp_range_c")
            self._scila_temp_c = _require_in_range(params["scila_temperature_c"], name="scila_temperature_c", lo=lo, hi=hi)
            self._notify_slot_conditions(("scila_chamber",))
        if "scila_relative_humidity" in params:
            self._scila_rh = _require_in_range(params["scila_relative_humidity"], name="scila_relative_humidity", lo=0.20, hi=0.98)
            self._notify_slot_conditions(("scila_chamber",))
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "start_thermal_cycle" if operation is None else str(operation)
        if op in ("start_thermal_cycle", "thermal_cycle"):
            return self.start_thermal_cycle(**kwargs)
        if op in ("start_shake", "shake"):
            return self.start_shake(**kwargs)
        if op == "open_odtc_lid":
            return self.open_odtc_lid()
        if op == "close_odtc_lid":
            return self.close_odtc_lid(**kwargs)
        raise SimReadyR1AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports start_thermal_cycle, start_shake, open_odtc_lid, or close_odtc_lid, got {op!r}",
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "odtc_lid_closed": self._odtc_lid_closed,
            "odtc_lid_temperature_c": self._odtc_lid_temp_c,
            "odtc_block_temperature_c": self._odtc_block_temp_c,
            "thermoshake_temperature_c": self._thermoshake_temp_c,
            "thermoshake_rpm": self._thermoshake_rpm,
            "scila_temperature_c": self._scila_temp_c,
            "scila_relative_humidity": self._scila_rh,
            "cycles_completed": self._cycles_completed,
            "shakes_completed": self._shakes_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "unsealed_odtc_runs": self._unsealed_odtc_runs,
        }


# ---------------------------------------------------------------------------
# Agent-Facing Operator Manuals (I7: clean vendor-equivalent documentation)
# ---------------------------------------------------------------------------

_MANUAL_SPECS: Mapping[str, dict[str, Any]] = MappingProxyType(
    {
        "hamilton_microlab_star": {
            "label": "Hamilton Microlab STAR",
            "purpose": "在 ANSI/SLAS SBS 载台执行 8 独立通道与 96 通道空气置换式高通量自动移液。",
            "principle": "采用 CO-RE 气垫移液吸头与独立压力控制完成 0.5 至 1000 uL 移液；高黏度液体在过快吸液速率或不足驻留延时下会出现气垫滞后欠吸。",
            "positions": {
                "deck_1": "SBS 微孔板位 1",
                "deck_2": "SBS 微孔板位 2",
                "deck_3": "SBS 微孔板位 3",
                "deck_4": "SBS 微孔板位 4",
                "tip_rack": "CO-RE 吸头盒载位",
                "reservoir": "SBS 试剂槽载位",
            },
            "settings": {
                "volume_ul": "0.5 至 1000.0 uL",
                "channels": "96 通道 CO-RE 移液头（配 8 独立通道）",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "装卸板位载具前调用 open_access() 打开前安全护罩。",
                "执行 transfer_batch() 前须调用 close_access() 关闭前安全护罩并确保源板与目标板均位于载台。",
            ],
            "commands": {
                "open_access": "打开前安全护罩以装卸载具。",
                "close_access": "关闭前安全护罩以锁定运行互锁。",
                "transfer_batch": "按通道并发执行一批移液转移并计量 CO-RE 吸头消耗。",
                "reload_consumables": "补充 CO-RE 吸头库存计数。",
            },
        },
        "beckman_biomek_i5_i7": {
            "label": "Beckman Coulter Biomek i5/i7",
            "purpose": "在多板位 SBS 载台执行 Span-8 与 96/384 多通道气垫式自动移液。",
            "principle": "通过可换多通道移液头与 Span-8 独立通道执行 0.5 至 1000 uL 液体转移，高黏度液体需匹配较慢吸液流速与驻留延时以降低气垫滞后误差。",
            "positions": {
                "deck_1": "SBS 微孔板位 1",
                "deck_2": "SBS 微孔板位 2",
                "deck_3": "SBS 微孔板位 3",
                "deck_4": "SBS 微孔板位 4",
                "tip_rack": "Biomek 吸头盒载位",
                "reservoir": "SBS 试剂槽载位",
            },
            "settings": {
                "volume_ul": "0.5 至 1000.0 uL",
                "channels": "96 通道多头移液臂（配 Span-8）",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "装卸板位前调用 open_access() 打开安全护罩。",
                "执行 transfer_batch() 前调用 close_access() 关闭安全护罩。",
            ],
            "commands": {
                "open_access": "打开安全护罩。",
                "close_access": "关闭安全护罩。",
                "transfer_batch": "执行批量移液转移并计量 Biomek 吸头消耗。",
                "reload_consumables": "补充吸头库存计数。",
            },
        },
        "tecan_fluent_evo": {
            "label": "Tecan Fluent / Freedom EVO",
            "purpose": "在自动化 SBS 载台执行 8 通道柔性臂（FCA）与 96 通道多头臂（MCA）气垫移液。",
            "principle": "使用一次性 DiTi 吸头与气垫压力位移执行 0.5 至 1000 uL 移液，支持流速、液面高度与吸液延时控制。",
            "positions": {
                "deck_1": "SBS 微孔板位 1",
                "deck_2": "SBS 微孔板位 2",
                "deck_3": "SBS 微孔板位 3",
                "deck_4": "SBS 微孔板位 4",
                "tip_rack": "DiTi 吸头盒载位",
                "reservoir": "SBS 试剂槽载位",
            },
            "settings": {
                "volume_ul": "0.5 至 1000.0 uL",
                "channels": "96 通道 MCA（配 8 通道 FCA）",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "装卸载具前打开安全护罩 open_access()。",
                "运行移液前关闭安全护罩 close_access()。",
            ],
            "commands": {
                "open_access": "打开安全护罩。",
                "close_access": "关闭安全护罩。",
                "transfer_batch": "执行批量移液转移并计量 DiTi 吸头消耗。",
                "reload_consumables": "补充 DiTi 吸头库存计数。",
            },
        },
        "integra_viaflo_96": {
            "label": "INTEGRA VIAFLO 96",
            "purpose": "以 96 通道电动移液头执行整板同步复制、稀释与试剂分装。",
            "principle": "96 通道 GripTip 气垫移液头覆盖 0.5 至 1250 uL 量程，单波完成整块 96 孔板同步吸吐。",
            "positions": {
                "stage_a": "左侧 SBS 弹簧定位板台 A",
                "stage_b": "右侧 SBS 弹簧定位板台 B",
                "tip_rack": "GripTip 96 吸头盒载位",
            },
            "settings": {
                "volume_ul": "0.5 至 1250.0 uL",
                "channels": "96 通道同步头",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "装卸板台载具前调用 open_access()。",
                "启动整板同步移液前调用 close_access() 闭合防溅护罩。",
            ],
            "commands": {
                "open_access": "打开防溅护罩。",
                "close_access": "闭合防溅护罩。",
                "transfer_batch": "执行 96 通道同步移液并计量 GripTip 消耗。",
                "reload_consumables": "补充 GripTip 吸头库存。",
            },
        },
        "spt_dragonfly_discovery": {
            "label": "SPT Labtech dragonfly discovery",
            "purpose": "使用多通道正排量注射器对 96/384 孔 SBS 微孔板执行 0.2 至 4000 uL 非接触快速分液。",
            "principle": "正排量活塞直接推动液体射流分液，消除气垫压缩与高黏度吸液滞后，适用于甘油、DMSO 与黏稠缓冲液的精确梯度配制。",
            "positions": {
                "source_deck": "试剂源板位",
                "target_deck_1": "目标微孔板位 1",
                "target_deck_2": "目标微孔板位 2",
                "syringe_rack": "正排量注射器耗材位",
            },
            "settings": {
                "volume_ul": "0.2 至 4000.0 uL",
                "channels": "10 独立正排量通道",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "更换载具前调用 open_access() 打开前防护罩。",
                "分液前调用 close_access() 关闭防护罩。",
            ],
            "commands": {
                "open_access": "打开前防护罩。",
                "close_access": "关闭前防护罩。",
                "transfer_batch": "执行正排量多通道分液并计量注射器耗材。",
                "reload_consumables": "补充正排量注射器库存。",
            },
        },
        "spt_mosquito_hv": {
            "label": "SPT Labtech mosquito HV",
            "purpose": "使用 16 通道连续卷带式微型正排量移液针在 SBS 微孔板间执行 0.5 至 5.0 uL 低体积精准移液。",
            "principle": "一次性微型活塞直接与液体接触，在高黏度体系中无气垫滞后且挂壁残留极低，单卷针带标称提供 36000 支移液针。",
            "positions": {
                "deck_1": "SBS 微孔板位 1",
                "deck_2": "SBS 微孔板位 2",
                "deck_3": "SBS 微孔板位 3",
                "deck_4": "SBS 微孔板位 4",
                "spool_bay": "卷带针仓位",
            },
            "settings": {
                "volume_ul": "0.5 至 5.0 uL",
                "channels": "16 通道连续卷带正排量针",
                "liquid_class": "water / ethanol_80 / glycerol_50",
                "tip_policy": "new / reuse",
            },
            "preconditions": [
                "装卸微孔板前打开前防护罩 open_access()。",
                "移液前关闭前防护罩 close_access()，并确认卷带针余量充足。",
            ],
            "commands": {
                "open_access": "打开前防护罩。",
                "close_access": "关闭前防护罩。",
                "transfer_batch": "执行 0.5 至 5.0 uL 微量正排量移液并扣减卷带针计数。",
                "reload_consumables": "更换新移液针卷带（默认 36000 支）。",
            },
        },
        "agilent_vspin_centrifuge": {
            "label": "Agilent VSpin Microplate Centrifuge",
            "purpose": "在双篮微孔板转子中对配平的 SBS 微孔板执行最高 3120 g 的自动化离心沉淀与去气泡。",
            "principle": "双篮水平转子在 100 至 3120 g 区间提供离心加速度驱动细胞和颗粒沉降；运行前双篮须同时装载且质量配平，否则触发失衡保护。",
            "positions": {
                "bucket_1": "1 号离心吊篮（SBS 板位）",
                "bucket_2": "2 号离心吊篮（对称配平 SBS 板位）",
            },
            "settings": {
                "rcf_g": "100.0 至 3120.0 g",
                "duration_s": "> 0 s",
                "temperature_c": "4.0 至 40.0 C",
            },
            "preconditions": [
                "通过 open_access() 开门并在 bucket_1 与 bucket_2 同时装入配平微孔板，再调用 close_access() 关门。",
                "发生转子失衡故障后须先调用 recover() 清除故障并调整配平。",
            ],
            "commands": {
                "open_access": "打开自动化进出板门。",
                "close_access": "关闭进出板门并锁定转子门控。",
                "start_spin": "启动设定离心力与时长的离心作业。",
                "recover": "复位失衡或运行期故障状态。",
            },
        },
        "bionex_hig_centrifuge": {
            "label": "BioNex HiG Automated Centrifuge",
            "purpose": "在高速双篮转子中对配平的 SBS 微孔板执行最高 5000 g 的快速离心沉降。",
            "principle": "100 至 5000 g 高离心力大幅缩短颗粒与细胞沉淀时间，配双篮失衡检测保护，门未关闭或双篮未配平时禁止高速运转。",
            "positions": {
                "bucket_1": "1 号高速离心吊篮（SBS 板位）",
                "bucket_2": "2 号高速离心吊篮（对称配平 SBS 板位）",
            },
            "settings": {
                "rcf_g": "100.0 至 5000.0 g",
                "duration_s": "> 0 s",
                "temperature_c": "4.0 至 40.0 C",
            },
            "preconditions": [
                "开门装入两块质量配平的 SBS 微孔板后关闭仓门再调用 start_spin()。",
                "若因失衡触发故障，须调用 recover() 后重新配平。",
            ],
            "commands": {
                "open_access": "打开高速离心机仓门。",
                "close_access": "关闭仓门。",
                "start_spin": "启动最高 5000 g 的双篮离心作业。",
                "recover": "复位运行期故障状态。",
            },
        },
        "thermo_cytomat_incubator": {
            "label": "Thermo Scientific Cytomat Incubator",
            "purpose": "在自动旋转塔式 CO2 培养箱内为多块 SBS 微孔板提供恒温、恒湿与 CO2 细胞培养环境。",
            "principle": "维持 4 至 50 C 温度、0 至 20% CO2 与高达 95% 相对湿度以促进细胞增殖并抑制蒸发；转运门若长时间保持开启将导致腔内降温与湿度跌落。",
            "positions": {
                "slot_1": "旋转塔板位 1",
                "slot_2": "旋转塔板位 2",
                "slot_3": "旋转塔板位 3",
                "slot_4": "旋转塔板位 4",
                "slot_5": "旋转塔板位 5",
                "slot_6": "旋转塔板位 6",
            },
            "settings": {
                "temperature_c": "4.0 至 50.0 C（默认 37.0 C）",
                "co2_pct": "0.0 至 20.0 %（默认 5.0 %）",
                "relative_humidity": "0.40 至 0.95（默认 0.95）",
            },
            "preconditions": [
                "通过 open_access() 打开转运门装板后及时调用 close_access() 关闭仓门，避免温湿漂移与蒸发失水。",
            ],
            "commands": {
                "open_access": "打开自动化转运门。",
                "close_access": "关闭自动化转运门以恢复恒温高湿腔体环境。",
                "set_environment": "设定温度、CO2 与相对湿度目标值。",
                "start_incubation": "执行定时培养并记录腔体实际温湿读数。",
            },
        },
        "inheco_scila_odtc_thermoshake": {
            "label": "INHECO SCILA + ODTC + ThermoShake",
            "purpose": "集成 ODTC 96 孔自动化热循环、ThermoShake 温控轨道振荡与 SCILA 静音培养三合一 SBS 模块。",
            "principle": "ODTC 提供 4 至 99 C 金属块控温与 30 至 110 C 电动热盖（运行高温循环前须闭合热盖防止剧烈蒸发），ThermoShake 提供 4 至 70 C 及最高 2000 rpm 重悬振荡，SCILA 提供 20 至 50 C 静音培养。",
            "positions": {
                "odtc_block": "ODTC 96 孔热循环金属块板位",
                "thermoshake": "ThermoShake 温控轨道振荡板位",
                "scila_chamber": "SCILA 静音培养箱板位",
            },
            "settings": {
                "block_temperature_c": "4.0 至 99.0 C",
                "lid_temperature_c": "30.0 至 110.0 C",
                "rpm": "0.0 至 2000.0 rpm",
                "thermoshake_temperature_c": "4.0 至 70.0 C",
            },
            "preconditions": [
                "装卸板位载具前调用 open_access()；启动高温热循环前调用 close_odtc_lid() 闭合电动热盖以抑制蒸发。",
            ],
            "commands": {
                "open_access": "打开载具访问通道。",
                "close_access": "关闭载具访问通道。",
                "open_odtc_lid": "打开 ODTC 电动热盖。",
                "close_odtc_lid": "闭合 ODTC 电动热盖并设定热盖温度。",
                "start_thermal_cycle": "在 odtc_block 启动设定温度与循环数的热循环作业。",
                "start_shake": "在 thermoshake 启动设定转速与温度的振荡重悬作业。",
            },
        },
    }
)


def manual(asset: str) -> dict[str, Any]:
    """Return clean operator-equivalent manual dict for one of the 10 Wave R1-Core assets."""
    if asset not in _MANUAL_SPECS:
        raise KeyError(f"Unknown Wave R1-Core asset {asset!r}; expected one of {ASSETS}")
    spec = _MANUAL_SPECS[asset]
    return {
        "asset": asset,
        "label": spec["label"],
        "purpose": spec["purpose"],
        "principle": spec["principle"],
        "preconditions": list(spec["preconditions"]),
        "positions": dict(spec["positions"]),
        "settings": dict(spec["settings"]),
        "commands": dict(spec["commands"]),
        "errors": dict(SIMREADY_R1_DECLARED_ERRORS),
    }


def manual_text(asset: str) -> str:
    """Return formatted JSON manual text for one of the 10 Wave R1-Core assets."""
    return json.dumps(manual(asset), ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Factory & Workstation Unit Builders
# ---------------------------------------------------------------------------

SIMREADY_R1_ADAPTER_CLASSES: Mapping[str, type[_WorldSimReadyR1Base]] = MappingProxyType(
    {
        "hamilton_microlab_star": WorldHamiltonMicrolabStarAdapter,
        "beckman_biomek_i5_i7": WorldBeckmanBiomekI5I7Adapter,
        "tecan_fluent_evo": WorldTecanFluentEvoAdapter,
        "integra_viaflo_96": WorldIntegraViaflo96Adapter,
        "spt_dragonfly_discovery": WorldSptDragonflyDiscoveryAdapter,
        "spt_mosquito_hv": WorldSptMosquitoHvAdapter,
        "agilent_vspin_centrifuge": WorldAgilentVspinCentrifugeAdapter,
        "bionex_hig_centrifuge": WorldBionexHigCentrifugeAdapter,
        "thermo_cytomat_incubator": WorldThermoCytomatIncubatorAdapter,
        "inheco_scila_odtc_thermoshake": WorldInhecoScilaOdtcThermoshakeAdapter,
    }
)


def create_simready_r1_adapter(
    asset_id: str,
    *,
    device_id: str | None = None,
    world: LabWorld | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    ambient_rh: float = 0.45,
    **kwargs: Any,
) -> _WorldSimReadyR1Base:
    """Instantiate (and optionally attach) one of the 10 Wave R1-Core SimReady SBS adapters."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    cls = SIMREADY_R1_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unknown Wave R1-Core asset {key!r}; expected one of {ASSETS}")
    return cls(
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        ambient_rh=ambient_rh,
        **kwargs,
    )


def attach_simready_r1_to_world(
    world: LabWorld,
    assets: Sequence[str] = ASSETS,
    *,
    seed: int = 0,
    ambient_c: float = 22.0,
    ambient_rh: float = 0.45,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, _WorldSimReadyR1Base]:
    """Attach the requested Wave R1-Core SimReady SBS adapters onto one ``LabWorld``."""
    id_map = dict(device_ids or {})
    attached: dict[str, _WorldSimReadyR1Base] = {}
    for idx, asset_id in enumerate(assets):
        attached[asset_id] = create_simready_r1_adapter(
            asset_id,
            device_id=id_map.get(asset_id),
            world=world,
            seed=int(seed) + idx,
            ambient_c=ambient_c,
            ambient_rh=ambient_rh,
        )
    return attached


def build_simready_r1_station(
    seed: int = 0,
    *,
    world: LabWorld | None = None,
    assets: Sequence[str] = ASSETS,
    ambient_c: float = 22.0,
    ambient_rh: float = 0.45,
    world_id: str = "simready-r1-station",
) -> dict[str, Any]:
    """Construct a complete Wave R1-Core workstation unit on a shared ``LabWorld``."""
    target_world = (
        world
        if world is not None
        else LabWorld(
            world_id=world_id,
            seed=int(seed),
            lineage=True,
            ambient_conditions=Conditions(temperature_c=ambient_c, relative_humidity=ambient_rh),
        )
    )
    adapters = attach_simready_r1_to_world(
        target_world,
        assets=assets,
        seed=seed,
        ambient_c=ambient_c,
        ambient_rh=ambient_rh,
    )
    return {
        "world": target_world,
        "adapters": adapters,
        "assets": tuple(assets),
    }


__all__ = [
    "ASSETS",
    "ENVIRONMENTAL_SPIN_ASSETS",
    "LIQUID_HANDLER_ASSETS",
    "PARAMETERS",
    "SIMREADY_R1_ADAPTER_CLASSES",
    "SIMREADY_R1_ASSETS",
    "SIMREADY_R1_DECLARED_ERRORS",
    "SimReadyR1AdapterError",
    "WorldAgilentVspinCentrifugeAdapter",
    "WorldBeckmanBiomekI5I7Adapter",
    "WorldBionexHigCentrifugeAdapter",
    "WorldHamiltonMicrolabStarAdapter",
    "WorldInhecoScilaOdtcThermoshakeAdapter",
    "WorldIntegraViaflo96Adapter",
    "WorldSptDragonflyDiscoveryAdapter",
    "WorldSptMosquitoHvAdapter",
    "WorldTecanFluentEvoAdapter",
    "WorldThermoCytomatIncubatorAdapter",
    "attach_simready_r1_to_world",
    "build_simready_r1_station",
    "create_simready_r1_adapter",
    "manual",
    "manual_text",
]
