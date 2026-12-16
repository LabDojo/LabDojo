"""Unified LabWorld adapters for Track D Wave R2 SimReady-101 characterization instruments.

Provides three ANSI/SLAS SBS microplate high-throughput characterization adapters
sharing one ``LabWorld``, one ``UnifiedLabClock``, and one ``LineageLog``:

1. ``WorldCarterraLSAAdapter`` (``carterra_lsa_lsaxt``):
   384-array high-throughput surface plasmon resonance (HT-SPR) platform reusing
   the ``biophysics.instruments_spr`` mass-transport binding and global Levenberg-
   Marquardt kinetics kernel (``diffusion_estimate``, ``km_flow_cell``,
   ``two_compartment``, ``fit_kinetics``). Models 4x96-channel array printing,
   single-flow-cell multi-cycle analyte sweeps, and I3 non-blind regeneration
   decay and incomplete-stripping traps.
2. ``WorldLabChipGXIITouchAdapter`` (``revvity_labchip_gxii_touch``):
   High-throughput microfluidic capillary electrophoresis platform for DNA/RNA
   sizing and Protein Express CE-SDS purity reusing ``dna_qc_devices``
   (``_calibration``, ``_fragments``, ``_trace``, ``_smears``) and
   ``biophysics.instruments_optical.find_peaks``. Models I3 non-blind runtime
   anomalies for unprimed microfluidic chips and missing alignment markers.
3. ``WorldHaloAuraPlusAdapter`` (``waters_halo_aura_plus``):
   96-well filter membrane subvisible particle microscopy platform combining
   Backgrounded Membrane Imaging (BMI) and Fluorescence Membrane Microscopy
   (FMM: ThT and Nile Red) reusing ``cell_bead_instruments._poisson_count``.
   Models I3 non-blind high-concentration particle overlap saturation and
   uncalibrated blank filter membrane background traps.

All three adapters enforce zero 0-time pre-check truth oracles, exact <= 1e-9
four-dimensional conservation via ``LabWorld.conservation_report``, and strict
S2 DualView separation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import json
from math import ceil, exp, isfinite, log, log10, pi, sqrt
from random import Random
from types import MappingProxyType
from typing import Any

from labdojo.simulator import dna_qc_devices as dqc
from labdojo.simulator import dna_samples as dna
from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator import sample_types
from labdojo.simulator.biophysics.constants import (
    LIGAND,
    LIGAND_DEFAULTS,
    PROTEIN,
    REGENERATION,
    _p as biophysics_param,
)
from labdojo.simulator.biophysics.instruments_optical import find_peaks
from labdojo.simulator.biophysics.instruments_spr import (
    diffusion_estimate,
    fit_kinetics,
    km_flow_cell,
    two_compartment,
)
from labdojo.simulator.biophysics.runtime import ligand_constants
from labdojo.simulator.cell_bead_instruments import _poisson_count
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
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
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


# ---------------------------------------------------------------------------
# Constants, Asset List, Parameter Registry Table, and Declared Errors
# ---------------------------------------------------------------------------

SIMREADY_R2_ASSETS: tuple[str, ...] = (
    "carterra_lsa_lsaxt",
    "revvity_labchip_gxii_touch",
    "waters_halo_aura_plus",
)
ASSETS: tuple[str, ...] = SIMREADY_R2_ASSETS

CARTERRA_SLOTS: tuple[str, ...] = ("plate_nest",)
LABCHIP_SLOTS: tuple[str, ...] = ("plate_nest",)
AURA_SLOTS: tuple[str, ...] = ("plate_nest",)

CARTERRA_CHIP_TYPES: tuple[str, ...] = ("HC30M", "HC200M", "CMD200M", "LHC")
LABCHIP_CHIP_TYPES: tuple[str, ...] = ("DNA_5K", "DNA_1K", "RNA", "Protein_Express")
AURA_CHANNELS: tuple[str, ...] = ("BMI", "FMM_ThT", "FMM_NileRed")

_CARTERRA_SPEC_SRC = (
    "Carterra LSA / LSAXT System Specifications Brochure (384-ligand array, 96-channel printhead, "
    "single flow cell, 15 to 40 C deck); reusing Cytiva Biacore T200 1:1 mass-transport SPR kernel"
)
_LABCHIP_SPEC_SRC = (
    "Revvity (PerkinElmer) LabChip GXII Touch System Technical Specifications (96/384-well SBS "
    "microfluidic CE, DNA 1K/5K, RNA, Protein Express HT); reusing LabDojo dna_qc and Maurice CE kernels"
)
_AURA_SPEC_SRC = (
    "Waters Halo Labs Aura+ Subvisible Particle Analysis Specifications (96-well anodized aluminum "
    "oxide filter membrane, Backgrounded Membrane Imaging BMI + Fluorescence Membrane Microscopy FMM)"
)

PARAMETERS: dict[str, dict[str, Any]] = {
    # --- Carterra LSA / LSAXT (384-Array HT-SPR) ---
    "carterra.array_spot_capacity": {
        "value": 384,
        "unit": "spots",
        "evidence": "spec",
        "source": _CARTERRA_SPEC_SRC,
        "affects": "Carterra LSA 传感芯片最大固定化配体阵列点位数（4 x 96 通道打印）",
    },
    "carterra.printhead_channels": {
        "value": 96,
        "unit": "channels",
        "evidence": "spec",
        "source": _CARTERRA_SPEC_SRC,
        "affects": "Carterra LSA 96 通道并行微流控打印头单块打印通道数",
    },
    "carterra.deck_temp_range_c": {
        "range": [15.0, 40.0],
        "unit": "°C",
        "evidence": "spec",
        "source": _CARTERRA_SPEC_SRC,
        "affects": "Carterra LSA 样品板仓与流路合法温控区间",
    },
    "carterra.flow_rate_range_ul_min": {
        "range": [10.0, 100.0],
        "unit": "µL/min",
        "evidence": "spec",
        "source": _CARTERRA_SPEC_SRC,
        "affects": "Carterra LSA 单流道进样与阵列打印合法流速范围",
    },
    "carterra.print_sample_volume_ul": {
        "value": 50.0,
        "unit": "µL",
        "evidence": "spec",
        "source": f"{_CARTERRA_SPEC_SRC}; bidirectional 96-channel printhead recirculation draw",
        "affects": "Carterra LSA 阵列打印单孔吸样体积",
    },
    "carterra.analyte_extra_volume_ul": {
        "value": 25.0,
        "unit": "µL",
        "evidence": "assumption",
        "source": "Single flow-cell dead volume overhead per analyte cycle [uncalibrated_physics]",
        "affects": "Carterra LSA 动力学进样单周期流路死体积",
    },
    "carterra.coupling_ru_per_ng_ul_s": {
        "value": 0.45,
        "unit": "RU/(ng/µL·s)",
        "evidence": "assumption",
        "source": "Amine-coupling immobilization rate on HC30M hydrogel sensor chip [uncalibrated_physics]",
        "affects": "Carterra LSA 阵列打印配体固定化水平（RU）",
    },
    "carterra.sensorgram_noise_ru": {
        "value": 0.25,
        "unit": "RU",
        "evidence": "spec",
        "source": f"{_CARTERRA_SPEC_SRC}; baseline RMS noise on 384-spot imaging SPR array",
        "affects": "Carterra LSA 传感图单点读数高斯噪声水平",
    },
    "carterra.regen_decay_per_cycle": {
        "value": 0.035,
        "unit": "1/cycle",
        "evidence": "assumption",
        "source": "Exponential immobilized ligand activity decay per standard acid/base regeneration cycle [uncalibrated_physics]",
        "affects": "Carterra LSA 每次再生循环造成的传感面配体活性衰减率（I3 再生衰减陷阱）",
    },
    "carterra.regen_strip_efficiency": {
        "value": 0.985,
        "unit": "1",
        "evidence": "assumption",
        "source": "Fraction of bound analyte stripped by valid regeneration reagent pulse [uncalibrated_physics]",
        "affects": "有效再生液脉冲对上周期结合分析物的洗脱比例",
    },
    "carterra.buffer_only_strip_efficiency": {
        "value": 0.08,
        "unit": "1",
        "evidence": "assumption",
        "source": "Residual spontaneous wash-off without active regeneration reagent [uncalibrated_physics]",
        "affects": "未加再生液或纯缓冲液冲洗时的低洗脱比例（I3 残留基线抬升陷阱）",
    },
    # --- Revvity LabChip GXII Touch (Microfluidic CE) ---
    "labchip.sip_volume_ul": {
        "value": 2.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _LABCHIP_SPEC_SRC,
        "affects": "LabChip GXII Touch 微流控吸管单孔进样体积",
    },
    "labchip.min_well_volume_ul": {
        "value": 10.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _LABCHIP_SPEC_SRC,
        "affects": "LabChip GXII Touch 避免吸空的单孔最小工作液量",
    },
    "labchip.separation_voltage_range_v": {
        "range": [1200.0, 3200.0],
        "unit": "V",
        "evidence": "spec",
        "source": _LABCHIP_SPEC_SRC,
        "affects": "LabChip GXII Touch 微流控芯片电泳分离电压合法范围",
    },
    "labchip.sip_time_range_s": {
        "range": [0.1, 2.0],
        "unit": "s",
        "evidence": "spec",
        "source": _LABCHIP_SPEC_SRC,
        "affects": "LabChip GXII Touch 真空进样时长合法范围",
    },
    "labchip.per_well_run_s": {
        "value": 42.0,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_LABCHIP_SPEC_SRC}; ~42 s per sample for Protein Express and HT DNA assays",
        "affects": "LabChip GXII Touch 单孔微流控电泳分析耗时",
    },
    "labchip.prime_duration_s": {
        "value": 180.0,
        "unit": "s",
        "evidence": "assumption",
        "source": "Microfluidic gel-dye priming and marker channel conditioning duration [uncalibrated_physics]",
        "affects": "LabChip GXII Touch 芯片预灌注耗时",
    },
    "labchip.chip_max_runs": {
        "value": 400,
        "unit": "samples",
        "evidence": "spec",
        "source": _LABCHIP_SPEC_SRC,
        "affects": "单枚 LabChip 微流控芯片额定样本寿命上限",
    },
    "labchip.unprimed_signal_retention": {
        "value": 0.15,
        "unit": "1",
        "evidence": "assumption",
        "source": "Signal attenuation caused by dry unprimed microfluidic gel channel [uncalibrated_physics]",
        "affects": "芯片未预灌注时的荧光信号保留系数（I3 未预灌注异常陷阱）",
    },
    "labchip.unprimed_noise_multiplier": {
        "value": 12.0,
        "unit": "1",
        "evidence": "assumption",
        "source": "Baseline air-bubble impedance noise multiplier in unprimed microfluidic channels [uncalibrated_physics]",
        "affects": "芯片未预灌注时的基线噪声放大倍数（I3 未预灌注异常陷阱）",
    },
    "labchip.uncalibrated_size_bias_frac": {
        "value": 0.28,
        "unit": "1",
        "evidence": "assumption",
        "source": "Uncalibrated migration-to-size systematic drift when alignment markers are absent [uncalibrated_physics]",
        "affects": "Marker 缺失时的未校准迁移率偏差幅度（I3 Marker 缺失异常陷阱）",
    },
    # --- Waters Halo Labs Aura+ (96-Well Subvisible Particle BMI + FMM) ---
    "aura.filter_volume_range_ul": {
        "range": [10.0, 200.0],
        "unit": "µL",
        "evidence": "spec",
        "source": _AURA_SPEC_SRC,
        "affects": "Aura+ 96 孔滤膜板单孔合法抽滤体积范围",
    },
    "aura.min_size_um_range": {
        "range": [1.0, 25.0],
        "unit": "µm",
        "evidence": "spec",
        "source": _AURA_SPEC_SRC,
        "affects": "Aura+ 显微成像亚可见颗粒检测下限粒径范围",
    },
    "aura.membrane_area_mm2": {
        "value": 12.5,
        "unit": "mm^2",
        "evidence": "spec",
        "source": f"{_AURA_SPEC_SRC}; 4 mm diameter circular membrane imaging region per 96-well filter",
        "affects": "Aura+ 单孔滤膜有效成像面积（决定高浓度重叠饱和阈值）",
    },
    "aura.mean_particle_area_um2": {
        "value": 45.0,
        "unit": "µm^2",
        "evidence": "assumption",
        "source": "Representative mean projected area of 2 to 25 um subvisible protein aggregates [uncalibrated_physics]",
        "affects": "单颗亚可见颗粒平均投影面积（控制泊松重叠饱和曲线）",
    },
    "aura.overlap_alpha": {
        "value": 2.4,
        "unit": "1",
        "evidence": "assumption",
        "source": "2D Poisson coincidence and morphological merging overlap exponent on membrane [uncalibrated_physics]",
        "affects": "高浓度滤膜重叠导致的颗粒漏检衰减系数（I3 重叠饱和陷阱）",
    },
    "aura.saturation_coverage_threshold": {
        "value": 0.25,
        "unit": "1",
        "evidence": "assumption",
        "source": "Membrane fractional area coverage threshold above which coincidence saturation triggers [uncalibrated_physics]",
        "affects": "触发 saturated_overlap 状态告警的滤膜面积覆盖率阈值",
    },
    "aura.blank_artifact_mean_count": {
        "value": 260.0,
        "unit": "particles/well",
        "evidence": "assumption",
        "source": "Intrinsic unsubtracted membrane defect and dust counts per 96-well AAO membrane [uncalibrated_physics]",
        "affects": "未做空白滤膜背景成像校准时的单孔假阳性颗粒计数均值（I3 背景校准陷阱）",
    },
    "aura.blank_residual_mean_count": {
        "value": 3.0,
        "unit": "particles/well",
        "evidence": "assumption",
        "source": "Residual optical background noise after valid BMI blank-plate subtraction [uncalibrated_physics]",
        "affects": "完成空白滤膜背景校准后的单孔残余背景计数均值",
    },
    "aura.protein_agg_particles_per_ng": {
        "value": 12.0,
        "unit": "particles/ng",
        "evidence": "assumption",
        "source": "Conversion factor from subvisible protein aggregate mass (ng) to >=2 um particle count [uncalibrated_physics]",
        "affects": "蛋白聚集体质量折算为亚可见颗粒数目的物理换算系数",
    },
    "aura.solid_particles_per_ug": {
        "value": 800.0,
        "unit": "particles/µg",
        "evidence": "assumption",
        "source": "Conversion factor from non-protein solid or bead mass (ug) to >=2 um particle count [uncalibrated_physics]",
        "affects": "非蛋白固体/微球颗粒质量折算为亚可见颗粒数目的换算系数",
    },
    "aura.per_well_image_s": {
        "value": 1.2,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_AURA_SPEC_SRC}; 96-well full plate imaging in ~1 to 2 minutes",
        "affects": "Aura+ 单孔显微扫描成像耗时",
    },
    "aura.tht_rfu_per_particle": {
        "value": 18.5,
        "unit": "RFU/particle",
        "evidence": "assumption",
        "source": "Thioflavin T fluorescence response per proteinaceous subvisible particle [uncalibrated_physics]",
        "affects": "FMM ThT 通道蛋白聚集体荧光强度响应系数",
    },
    "aura.nilered_rfu_per_particle": {
        "value": 14.0,
        "unit": "RFU/particle",
        "evidence": "assumption",
        "source": "Nile Red fluorescence response per hydrophobic or organic non-protein particle [uncalibrated_physics]",
        "affects": "FMM Nile Red 通道疏水/非蛋白颗粒荧光响应系数",
    },
}


def _param(name: str) -> Any:
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    if "range" in entry:
        return entry["range"]
    return entry["choices"]


SIMREADY_R2_DECLARED_ERRORS: tuple[str, ...] = (
    "CommandRejected",
    "DeviceBusy",
    "DeviceFaulted",
    "DoorClosed",
    "DoorOpen",
    "InvalidParameter",
    "NoActiveJob",
    "NoChipLoaded",
    "NoSensorChip",
    "NotFaulted",
    "SlotEmpty",
    "SlotOccupied",
    "WrongFormat",
)

SIMREADY_R2_ERROR_DESCRIPTIONS: dict[str, str] = {
    "CommandRejected": "Command rejected by instrument preconditions or state machine.",
    "DeviceBusy": "Instrument already has an active running job.",
    "DeviceFaulted": "Instrument is in faulted state; call recover() before continuing.",
    "DoorClosed": "Front door must be open before loading or unloading a plate or chip.",
    "DoorOpen": "Front door must be closed before starting a timed characterization run.",
    "InvalidParameter": "Parameter type, range, channel, or well name is invalid.",
    "NoActiveJob": "No running job is active to cancel.",
    "NoChipLoaded": "No microfluidic chip is loaded in the LabChip optical bay.",
    "NoSensorChip": "No SPR sensor chip is latched in the Carterra optical bay.",
    "NotFaulted": "recover() is only valid when the instrument is faulted.",
    "SlotEmpty": "plate_nest has no seated SBS microplate.",
    "SlotOccupied": "Target plate_nest slot is already occupied.",
    "WrongFormat": "Carrier footprint or plate format is not accepted by this instrument.",
}


class SimReadyR2AdapterError(DeviceFault):
    """Structured error raised by Track D Wave R2 SimReady characterization adapters."""

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        super().__init__(error_id, message, fix)


# ---------------------------------------------------------------------------
# Numeric, Validation, and Exact 4D Conservation Helpers
# ---------------------------------------------------------------------------


def _round(value: float | None, digits: int = 5) -> float | None:
    if value is None:
        return None
    v = float(value)
    if not isfinite(v):
        return None
    return round(v, digits)


def _series(values: Sequence[float], digits: int = 5) -> list[float]:
    return [round(float(v), digits) for v in values]


def _require_finite_float(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SimReadyR2AdapterError("InvalidParameter", f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not isfinite(val):
        raise SimReadyR2AdapterError("InvalidParameter", f"{name} must be finite, got {value!r}")
    return val


def _require_in_range(value: Any, *, name: str, lo: float, hi: float) -> float:
    val = _require_finite_float(value, name=name)
    if val < lo or val > hi:
        raise SimReadyR2AdapterError(
            "InvalidParameter",
            f"{name}={val} is outside valid range [{lo}, {hi}]",
        )
    return val


def _require_int_in_range(value: Any, *, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SimReadyR2AdapterError("InvalidParameter", f"{name} must be an integer, got {type(value).__name__}")
    if value < lo or value > hi:
        raise SimReadyR2AdapterError("InvalidParameter", f"{name}={value} is outside valid range [{lo}, {hi}]")
    return int(value)


def _stable_rng(seed: int, *parts: Any) -> Random:
    key = "|".join([str(seed), *(str(p) for p in parts)])
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return Random(int(digest[:16], 16))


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
    if taken_ul <= 0.0:
        return
    waste_ledger["liquid_ul"] = waste_ledger.get("liquid_ul", 0.0) + float(taken_ul)
    if taken_dye > 0.0:
        waste_ledger[ss.DYE] = waste_ledger.get(ss.DYE, 0.0) + float(taken_dye)
    for comp_name, (_unit, amt) in taken_components.items():
        waste_ledger[comp_name] = waste_ledger.get(comp_name, 0.0) + float(amt)

    log = world.lineage
    if log is None:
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


def _well_is_nonempty(well: Well | None, min_ul: float) -> bool:
    if well is None:
        return False
    available = float(well.volume_ul) - float(getattr(well, "droplet_ul", 0.0))
    return available >= float(min_ul) - 1e-12


@dataclass
class _ActiveR2Job:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]
    slot_temps: dict[str, float | None]


# ---------------------------------------------------------------------------
# Shared Base Class for Track D Wave R2 SimReady-101 Adapters
# ---------------------------------------------------------------------------


class _WorldSimReadyR2Base:
    """Common ``CarrierHost`` + ``CarrierSlotGuard`` + ``DualView`` + deadline base for Wave R2."""

    ASSET_ID: str = ""
    DEFAULT_LABEL: str = ""
    SLOT_NAMES: tuple[str, ...] = ("plate_nest",)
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
        self._armed_fault: dict[str, Any] | None = None
        self._last_step_s: float = 0.0
        self._job_counter: int = 0
        self._active_job: _ActiveR2Job | None = None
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
            path=f"simready_r2.{self._device_id}.public_meta",
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(hidden_meta)

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ world lifecycle

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        if self._active_job is not None and slot_id in self._active_job.slot_temps:
            return Conditions(temperature_c=self._active_job.slot_temps[slot_id])
        return Conditions(temperature_c=self._ambient_c)

    def _on_attach_hooks(self, world: LabWorld) -> None:
        return

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SimReadyR2AdapterError(
                "CommandRejected",
                f"Adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SimReadyR2AdapterError(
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
            raise SimReadyR2AdapterError(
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
            raise SimReadyR2AdapterError("SlotEmpty", f"{self._device_id}.{slot_id} has no seated plate")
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
                "use an ANSI/SLAS SBS microplate",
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

    # ------------------------------------------------------------------ access & fault controls

    def _check_idle_for_access(self) -> None:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR2AdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and access interlock is locked",
            )
        if self._state == "faulted":
            raise SimReadyR2AdapterError(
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

    open_door = open_access
    close_door = close_access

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

    def arm_fault(self, error_code: str = "DeviceFault", *, hidden_note: str = "") -> None:
        """Evaluator-only runtime fault arming hook compatible with OverlayWorldFaultController."""
        self._armed_fault = {
            "error_code": _check_nonempty_str(error_code, name="error_code"),
            "hidden_note": str(hidden_note),
        }

    # ------------------------------------------------------------------ job admission & settlement

    def _require_ready_for_job(self) -> LabWorld:
        world = self._require_world()
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR2AdapterError("DeviceBusy", f"{self._device_id} already has an active job")
        if self._state == "faulted":
            raise SimReadyR2AdapterError("DeviceFaulted", f"{self._device_id} is faulted")
        if self._access_open:
            raise SimReadyR2AdapterError(
                "DoorOpen",
                f"{self._device_id} {self.ACCESS_FIELD} is open; close door before starting a run",
            )
        return world

    def _validate_wells(self, carrier: Carrier, wells: Sequence[str] | None) -> tuple[str, ...]:
        valid = set(carrier.format_spec.well_names)
        if wells is None:
            return tuple(carrier.format_spec.well_names)
        if isinstance(wells, (str, bytes)):
            raise SimReadyR2AdapterError("InvalidParameter", "wells must be a sequence of well names, not a string")
        parsed: list[str] = []
        seen: set[str] = set()
        for raw in wells:
            wn = _check_nonempty_str(str(raw), name="well")
            if wn not in valid:
                raise SimReadyR2AdapterError(
                    "InvalidParameter",
                    f"Well {wn!r} is not valid for carrier format {carrier.format!r}",
                )
            if wn not in seen:
                seen.add(wn)
                parsed.append(wn)
        if not parsed:
            raise SimReadyR2AdapterError("InvalidParameter", "wells sequence must not be empty")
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
            raise SimReadyR2AdapterError("InvalidParameter", f"duration_s must be > 0, got {dur}")
        started_s = float(world.time_s)
        expected_finish_s = started_s + dur
        deadline_us = max(world.time_us + 1, seconds_to_us(expected_finish_s))
        if deadline_us > MAX_TIME_US:
            raise SimReadyR2AdapterError("InvalidParameter", "job deadline exceeds simulator horizon")

        self._job_counter += 1
        jid = (
            _check_nonempty_str(job_id, name="job_id")
            if job_id is not None
            else f"{self._device_id}:job-{self._job_counter}"
        )
        ctx = _ActiveR2Job(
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
        return _copy_plain_public_value(receipt, path=f"simready_r2.{self._device_id}.admit.{jid}")

    def _execute_settled_job(
        self,
        ctx: _ActiveR2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        raise NotImplementedError

    def _on_job_settle(self, job: DeadlineJob, target_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id:
            return SettlementOutcome(status="completed")
        settled_s = us_to_seconds(target_us)
        if self._armed_fault is not None:
            armed = self._armed_fault
            self._armed_fault = None
            err_code = str(armed["error_code"])
            self._active_job = None
            self._state = "faulted"
            self._fault_code = err_code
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
                "error": f"Injected runtime fault: {err_code}",
                "result": None,
            }
            self._public_jobs[ctx.job_id] = _copy_plain_public_value(
                fail_rec, path=f"simready_r2.{self._device_id}.fail.{ctx.job_id}"
            )
            self._truth_jobs[ctx.job_id] = {"error": err_code, "op": ctx.op, "injected_fault": armed}
            return SettlementOutcome(status="failed", result=deepcopy(self._public_jobs[ctx.job_id]))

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
                fail_rec, path=f"simready_r2.{self._device_id}.fail.{ctx.job_id}"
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
            done_rec, path=f"simready_r2.{self._device_id}.done.{ctx.job_id}"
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
            raise SimReadyR2AdapterError("NoActiveJob", f"{self._device_id} has no running job")
        if job_id is not None and job_id != ctx.job_id:
            raise SimReadyR2AdapterError("InvalidParameter", f"Active job is {ctx.job_id!r}, not {job_id!r}")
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
            rec, path=f"simready_r2.{self._device_id}.cancel.{ctx.job_id}"
        )
        self._truth_jobs[ctx.job_id] = {"job_id": ctx.job_id, "op": ctx.op, "cancelled": True}
        return deepcopy(self._public_jobs[ctx.job_id])

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SimReadyR2AdapterError("NotFaulted", f"{self._device_id} is not faulted")
        self._state = "idle"
        self._fault_code = None
        self._notify_slot_conditions()
        return self.inspect()

    cancel = cancel_job

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR2AdapterError("InvalidParameter", "params must be a mapping")
        if params:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"{self._device_id} does not support set_parameters keys {sorted(str(k) for k in params)}",
            )
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        raise SimReadyR2AdapterError(
            "InvalidParameter",
            f"{self._device_id} has no operation {operation!r}",
        )

    def job_result(self, job_id: str) -> dict[str, Any]:
        jid = _check_nonempty_str(job_id, name="job_id")
        if jid not in self._public_jobs:
            raise SimReadyR2AdapterError("InvalidParameter", f"Unknown job_id {jid!r} on {self._device_id}")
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
        return _copy_plain_public_value(payload, path=f"simready_r2.{self._device_id}.inspect")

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
# 1. carterra_lsa_lsaxt (Carterra LSA / LSAXT 384-Array HT-SPR)
# ---------------------------------------------------------------------------


class WorldCarterraLSAAdapter(_WorldSimReadyR2Base):
    """Carterra LSA / LSAXT 384-array HT-SPR adapter reusing the Biacore kinetics kernel."""

    ASSET_ID = "carterra_lsa_lsaxt"
    DEFAULT_LABEL = "Carterra LSA / LSAXT 384-Array HT-SPR"
    SLOT_NAMES = CARTERRA_SLOTS
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "echo_384pp", "echo_384ldv")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 25.0,
        deck_temperature_c: float = 25.0,
        sensor_chip_type: str | None = "HC30M",
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        lo, hi = _param("carterra.deck_temp_range_c")
        self._deck_temperature_c: float = _require_in_range(
            deck_temperature_c, name="deck_temperature_c", lo=lo, hi=hi
        )
        if sensor_chip_type is not None and sensor_chip_type not in CARTERRA_CHIP_TYPES:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported sensor_chip_type {sensor_chip_type!r}; choose from {CARTERRA_CHIP_TYPES}",
            )
        self._sensor_chip_latched: bool = sensor_chip_type is not None
        self._sensor_chip_type: str | None = sensor_chip_type
        # Array spot states (spot_1..spot_384): evaluator-side true ligand_ru, activity,
        # surface_capacity_fraction (decays with regeneration), residual_bound_ru (grows without regen).
        self._array_spots: dict[str, dict[str, Any]] = {}
        self._printed_blocks: set[int] = set()
        self._regeneration_cycles_completed: int = 0
        self._kinetics_runs_completed: int = 0

        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        return Conditions(temperature_c=self._deck_temperature_c)

    def set_deck_temperature(self, temperature_c: float) -> dict[str, Any]:
        self._check_idle_for_access()
        lo, hi = _param("carterra.deck_temp_range_c")
        self._deck_temperature_c = _require_in_range(temperature_c, name="temperature_c", lo=lo, hi=hi)
        self._notify_slot_conditions()
        return self.inspect()

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR2AdapterError("InvalidParameter", "params must be a mapping")
        allowed = {"deck_temperature_c"}
        extra = sorted(set(params) - allowed)
        if extra:
            raise SimReadyR2AdapterError("InvalidParameter", f"Unknown Carterra parameters: {extra}")
        if "deck_temperature_c" in params:
            return self.set_deck_temperature(params["deck_temperature_c"])
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "run_kinetics" if operation is None else str(operation)
        if op == "print_array":
            return self.print_array(**kwargs)
        if op == "run_kinetics":
            return self.run_kinetics(**kwargs)
        if op == "load_sensor_chip":
            return self.load_sensor_chip(**kwargs)
        if op == "unload_sensor_chip":
            return self.unload_sensor_chip()
        if op == "set_deck_temperature":
            return self.set_deck_temperature(**kwargs)
        raise SimReadyR2AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports print_array, run_kinetics, load_sensor_chip, unload_sensor_chip, or set_deck_temperature, got {op!r}",
        )

    def load_sensor_chip(self, chip_type: str = "HC30M") -> dict[str, Any]:
        self._check_idle_for_access()
        if not self._access_open:
            raise SimReadyR2AdapterError("DoorClosed", f"{self._device_id} door must be open to latch sensor chip")
        if chip_type not in CARTERRA_CHIP_TYPES:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported sensor chip type {chip_type!r}; choose from {CARTERRA_CHIP_TYPES}",
            )
        self._sensor_chip_latched = True
        self._sensor_chip_type = chip_type
        self._array_spots.clear()
        self._printed_blocks.clear()
        self._regeneration_cycles_completed = 0
        self._consumable_ledger["carterra_sensor_chips"] = (
            self._consumable_ledger.get("carterra_sensor_chips", 0.0) + 1.0
        )
        return self.inspect()

    def unload_sensor_chip(self) -> dict[str, Any]:
        self._check_idle_for_access()
        if not self._access_open:
            raise SimReadyR2AdapterError("DoorClosed", f"{self._device_id} door must be open to unlatch sensor chip")
        self._sensor_chip_latched = False
        self._sensor_chip_type = None
        self._array_spots.clear()
        self._printed_blocks.clear()
        self._regeneration_cycles_completed = 0
        return self.inspect()

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "deck_temperature_c": round(self._deck_temperature_c, 3),
            "sensor_chip_latched": self._sensor_chip_latched,
            "sensor_chip_type": self._sensor_chip_type,
            "printed_spot_count": len(self._array_spots),
            "printed_blocks": sorted(self._printed_blocks),
            "regeneration_cycles_completed": self._regeneration_cycles_completed,
            "kinetics_runs_completed": self._kinetics_runs_completed,
        }

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "carterra_array_spots": deepcopy(self._array_spots),
            "carterra_regen_decay_per_cycle": float(_param("carterra.regen_decay_per_cycle")),
        }

    def print_array(
        self,
        wells: Sequence[str] | None = None,
        *,
        block_index: int = 0,
        contact_time_s: float = 300.0,
        flow_rate_ul_min: float = 30.0,
        target_ru: float = 400.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Immobilize ligands onto a 96-spot block (0..3) of the 384-spot SPR array.

        Zero 0-time pre-check truth oracle: validates only public state (door closed,
        sensor chip latched, seated SBS plate, parameter bounds, well names).
        """
        self._require_ready_for_job()
        if not self._sensor_chip_latched:
            raise SimReadyR2AdapterError("NoSensorChip", f"{self._device_id} has no latched sensor chip")
        carrier = self._confirmed_carrier("plate_nest")
        blk = _require_int_in_range(block_index, name="block_index", lo=0, hi=3)
        contact = _require_in_range(contact_time_s, name="contact_time_s", lo=10.0, hi=1800.0)
        flow_lo, flow_hi = _param("carterra.flow_rate_range_ul_min")
        flow = _require_in_range(flow_rate_ul_min, name="flow_rate_ul_min", lo=flow_lo, hi=flow_hi)
        aim_ru = _require_in_range(target_ru, name="target_ru", lo=20.0, hi=5000.0)
        target_wells = self._validate_wells(carrier, wells)
        max_channels = int(_param("carterra.printhead_channels"))
        if len(target_wells) > max_channels:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"print_array accepts at most {max_channels} wells per block, got {len(target_wells)}",
            )

        activation_s = 120.0
        duration_s = activation_s + contact + 60.0
        return self._admit_timed_job(
            op="print_array",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "block_index": blk,
                "contact_time_s": contact,
                "flow_rate_ul_min": flow,
                "target_ru": aim_ru,
            },
            public_params={
                "wells": list(target_wells),
                "block_index": blk,
                "contact_time_s": contact,
                "flow_rate_ul_min": flow,
                "target_ru": aim_ru,
            },
            slot_temps={"plate_nest": self._deck_temperature_c},
            job_id=job_id,
        )

    def run_kinetics(
        self,
        cycles: Sequence[Mapping[str, Any]],
        *,
        spot_ids: Sequence[str] | None = None,
        flow_rate_ul_min: float = 30.0,
        contact_time_s: float = 180.0,
        dissociation_time_s: float = 300.0,
        regeneration_well: str | None = None,
        regeneration_contact_s: float = 30.0,
        regeneration_harshness: float = 1.0,
        fit_global: bool = True,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run multi-cycle single-flow-cell analyte kinetics simultaneously across the 384 array.

        Zero 0-time pre-check truth oracle: validates only public state and cycle schema.
        """
        self._require_ready_for_job()
        if not self._sensor_chip_latched:
            raise SimReadyR2AdapterError("NoSensorChip", f"{self._device_id} has no latched sensor chip")
        carrier = self._confirmed_carrier("plate_nest")
        if isinstance(cycles, (str, bytes)) or not isinstance(cycles, Sequence) or len(cycles) == 0:
            raise SimReadyR2AdapterError("InvalidParameter", "cycles must be a non-empty sequence of cycle dicts")
        flow_lo, flow_hi = _param("carterra.flow_rate_range_ul_min")
        flow = _require_in_range(flow_rate_ul_min, name="flow_rate_ul_min", lo=flow_lo, hi=flow_hi)
        contact = _require_in_range(contact_time_s, name="contact_time_s", lo=10.0, hi=900.0)
        dissoc = _require_in_range(dissociation_time_s, name="dissociation_time_s", lo=30.0, hi=3600.0)
        regen_contact = _require_in_range(regeneration_contact_s, name="regeneration_contact_s", lo=5.0, hi=300.0)
        harshness = _require_in_range(regeneration_harshness, name="regeneration_harshness", lo=0.2, hi=5.0)
        if not isinstance(fit_global, bool):
            raise SimReadyR2AdapterError("InvalidParameter", "fit_global must be a bool")

        valid_wells = set(carrier.format_spec.well_names)
        parsed_cycles: list[dict[str, Any]] = []
        for idx, item in enumerate(cycles):
            if not isinstance(item, Mapping):
                raise SimReadyR2AdapterError("InvalidParameter", f"cycles[{idx}] must be a mapping")
            wn = _check_nonempty_str(str(item.get("well", "")), name=f"cycles[{idx}].well")
            if wn not in valid_wells:
                raise SimReadyR2AdapterError("InvalidParameter", f"cycles[{idx}].well={wn!r} is invalid for {carrier.format!r}")
            conc_m = _require_finite_float(item.get("concentration_M", 0.0), name=f"cycles[{idx}].concentration_M")
            if conc_m < 0.0:
                raise SimReadyR2AdapterError("InvalidParameter", f"cycles[{idx}].concentration_M must be >= 0")
            parsed_cycles.append(
                {
                    "cycle": idx + 1,
                    "well": wn,
                    "concentration_M": conc_m,
                    "sample_name": str(item.get("sample_name", "")),
                }
            )

        regen_wn: str | None = None
        if regeneration_well is not None:
            regen_wn = _check_nonempty_str(str(regeneration_well), name="regeneration_well")
            if regen_wn not in valid_wells:
                raise SimReadyR2AdapterError("InvalidParameter", f"regeneration_well={regen_wn!r} is invalid")

        parsed_spots: list[str] | None = None
        if spot_ids is not None:
            if isinstance(spot_ids, (str, bytes)) or not isinstance(spot_ids, Sequence) or len(spot_ids) == 0:
                raise SimReadyR2AdapterError("InvalidParameter", "spot_ids must be a non-empty sequence or None")
            parsed_spots = [_check_nonempty_str(str(s), name="spot_id") for s in spot_ids]

        baseline_s = 20.0
        regen_s = (regen_contact + 30.0) if regen_wn is not None else 0.0
        duration_s = (baseline_s + contact + dissoc + regen_s) * len(parsed_cycles)
        return self._admit_timed_job(
            op="run_kinetics",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "cycles": parsed_cycles,
                "spot_ids": parsed_spots,
                "flow_rate_ul_min": flow,
                "contact_time_s": contact,
                "dissociation_time_s": dissoc,
                "regeneration_well": regen_wn,
                "regeneration_contact_s": regen_contact,
                "regeneration_harshness": harshness,
                "fit_global": fit_global,
            },
            public_params={
                "cycle_count": len(parsed_cycles),
                "spot_ids": parsed_spots,
                "flow_rate_ul_min": flow,
                "contact_time_s": contact,
                "dissociation_time_s": dissoc,
                "regeneration_well": regen_wn,
                "regeneration_contact_s": regen_contact,
                "regeneration_harshness": harshness,
                "fit_global": fit_global,
            },
            slot_temps={"plate_nest": self._deck_temperature_c},
            job_id=job_id,
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveR2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["carrier_id"])

        if ctx.op == "print_array":
            return self._settle_print_array(world, carrier, ctx, plan)
        if ctx.op == "run_kinetics":
            return self._settle_run_kinetics(world, carrier, ctx, plan)
        raise SimReadyR2AdapterError("CommandRejected", f"Unsupported op {ctx.op!r}")

    def _settle_print_array(
        self,
        world: LabWorld,
        carrier: Carrier,
        ctx: _ActiveR2Job,
        plan: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        wells = tuple(plan["wells"])
        blk = int(plan["block_index"])
        contact = float(plan["contact_time_s"])
        aim_ru = float(plan["target_ru"])
        draw_ul = float(_param("carterra.print_sample_volume_ul"))
        coupling_rate = float(_param("carterra.coupling_ru_per_ng_ul_s"))
        coupling_act = float(biophysics_param("spr.coupling_activity"))
        noise_ru = float(_param("carterra.sensorgram_noise_ru"))

        present = tuple(wn for wn in wells if wn in carrier.plate.wells)
        settled_map = world.clock.settle_wells(carrier.plate, present) if present else {}

        pub_spots: list[dict[str, Any]] = []
        truth_spots: dict[str, dict[str, Any]] = {}
        rng = _stable_rng(self._seed, ctx.job_id, "print_array")
        printed_ok = 0

        for idx, wn in enumerate(wells):
            spot_id = f"spot_{blk * 96 + idx + 1}"
            well_now = settled_map.get(wn)
            if not _well_is_nonempty(well_now, draw_ul):
                pub_spots.append(
                    {
                        "spot_id": spot_id,
                        "well": wn,
                        "status": "insufficient_sample",
                        "immobilized_level_ru": 0.0,
                        "drawn_volume_ul": 0.0,
                    }
                )
                truth_spots[spot_id] = {"well": wn, "status": "insufficient_sample", "true_ligand_ru": 0.0}
                continue
            assert well_now is not None
            rem_well, taken_dye, taken_comps = _split_well_exact(well_now, draw_ul)
            carrier.plate.wells[wn] = rem_well
            _record_waste_draw(
                world,
                device_id=self._device_id,
                carrier_id=carrier.id,
                well_name=wn,
                settled_well=well_now,
                op="carterra_print_array",
                taken_ul=draw_ul,
                taken_dye=taken_dye,
                taken_components=taken_comps,
                waste_ledger=self._waste_ledger,
                extra_params={"spot_id": spot_id, "block_index": blk},
            )
            prot = well_now.components.get(PROTEIN)
            if prot is None or float(prot.amount) <= 0.0:
                pub_spots.append(
                    {
                        "spot_id": spot_id,
                        "well": wn,
                        "status": "no_ligand",
                        "immobilized_level_ru": _round(abs(rng.gauss(0.0, noise_ru)), 3),
                        "drawn_volume_ul": draw_ul,
                    }
                )
                truth_spots[spot_id] = {"well": wn, "status": "no_ligand", "true_ligand_ru": 0.0}
                continue

            conc_ng_ul = float(prot.amount) / max(float(well_now.volume_ul), 1e-12)
            true_ru = min(aim_ru, coupling_rate * conc_ng_ul * contact)
            act_frac = float(sample_types.active_protein(prot)) / max(float(prot.amount), 1e-12)
            eff_activity = max(0.0, min(1.0, act_frac * coupling_act))
            ligand_mw = float(biophysics_param("protein_a.molar_mass_g_mol"))

            self._array_spots[spot_id] = {
                "spot_id": spot_id,
                "source_well": wn,
                "block_index": blk,
                "ligand_ru": true_ru,
                "activity": eff_activity,
                "ligand_mw": ligand_mw,
                "surface_capacity_fraction": 1.0,
                "residual_bound_ru": 0.0,
                "regen_cycles": 0,
            }
            printed_ok += 1
            meas_ru = max(0.0, true_ru * (1.0 + rng.gauss(0.0, 0.004)) + rng.gauss(0.0, noise_ru))
            pub_spots.append(
                {
                    "spot_id": spot_id,
                    "well": wn,
                    "status": "ok",
                    "immobilized_level_ru": _round(meas_ru, 3),
                    "drawn_volume_ul": draw_ul,
                }
            )
            truth_spots[spot_id] = {
                "well": wn,
                "status": "ok",
                "true_ligand_ru": round(true_ru, 5),
                "true_activity": round(eff_activity, 5),
                "surface_capacity_fraction": 1.0,
            }

        if present:
            world.clock.commit_settlements(carrier.plate)
        if printed_ok > 0:
            self._printed_blocks.add(blk)
        self._consumable_ledger["carterra_print_blocks"] = (
            self._consumable_ledger.get("carterra_print_blocks", 0.0) + 1.0
        )

        return (
            {
                "op": "print_array",
                "block_index": blk,
                "chip_type": self._sensor_chip_type,
                "printed_ok_count": printed_ok,
                "total_printed_spots": len(self._array_spots),
                "spots": pub_spots,
            },
            {
                "block_index": blk,
                "printed_ok_count": printed_ok,
                "spots": truth_spots,
            },
        )

    def _settle_run_kinetics(
        self,
        world: LabWorld,
        carrier: Carrier,
        ctx: _ActiveR2Job,
        plan: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cycles = list(plan["cycles"])
        flow = float(plan["flow_rate_ul_min"])
        contact = float(plan["contact_time_s"])
        dissoc = float(plan["dissociation_time_s"])
        regen_wn = plan["regeneration_well"]
        regen_contact = float(plan["regeneration_contact_s"])
        harshness = float(plan["regeneration_harshness"])
        fit_global = bool(plan["fit_global"])

        baseline_s = 20.0
        sample_draw_ul = contact * flow / 60.0 + float(_param("carterra.analyte_extra_volume_ul"))
        regen_draw_ul = regen_contact * flow / 60.0 + 10.0

        all_wells = {c["well"] for c in cycles}
        if regen_wn is not None:
            all_wells.add(regen_wn)
        present = tuple(sorted(wn for wn in all_wells if wn in carrier.plate.wells))
        if present:
            world.clock.settle_wells(carrier.plate, present)

        # Consume analyte and regeneration solutions cycle-by-cycle from settled wells (exact 4D conservation).
        cycle_samples: list[dict[str, Any]] = []
        regen_effective_per_cycle: list[bool] = []
        for cyc in cycles:
            wn = cyc["well"]
            w_cur = carrier.plate.wells.get(wn)
            if w_cur is None or not _well_is_nonempty(w_cur, sample_draw_ul):
                cycle_samples.append(
                    {
                        **cyc,
                        "status": "insufficient_sample",
                        "true_m": 0.0,
                        "item": None,
                        "drawn_ul": 0.0,
                    }
                )
            else:
                item = w_cur.components.get(LIGAND)
                conc_m = float(item.amount) / max(float(w_cur.volume_ul), 1e-12) * 1e-3 if item is not None else 0.0
                rem_w, taken_dye, taken_comps = _split_well_exact(w_cur, sample_draw_ul)
                carrier.plate.wells[wn] = rem_w
                _record_waste_draw(
                    world,
                    device_id=self._device_id,
                    carrier_id=carrier.id,
                    well_name=wn,
                    settled_well=w_cur,
                    op="carterra_kinetics_inject",
                    taken_ul=sample_draw_ul,
                    taken_dye=taken_dye,
                    taken_components=taken_comps,
                    waste_ledger=self._waste_ledger,
                    extra_params={"cycle": cyc["cycle"], "well": wn},
                )
                cycle_samples.append(
                    {
                        **cyc,
                        "status": "ok",
                        "true_m": conc_m,
                        "item": item,
                        "drawn_ul": sample_draw_ul,
                    }
                )

            regen_ok = False
            if regen_wn is not None:
                rw_cur = carrier.plate.wells.get(regen_wn)
                if rw_cur is not None and _well_is_nonempty(rw_cur, regen_draw_ul):
                    has_regen_reagent = (
                        REGENERATION in rw_cur.components and float(rw_cur.components[REGENERATION].amount) > 0.0
                    )
                    rem_rw, r_dye, r_comps = _split_well_exact(rw_cur, regen_draw_ul)
                    carrier.plate.wells[regen_wn] = rem_rw
                    _record_waste_draw(
                        world,
                        device_id=self._device_id,
                        carrier_id=carrier.id,
                        well_name=regen_wn,
                        settled_well=rw_cur,
                        op="carterra_regenerate",
                        taken_ul=regen_draw_ul,
                        taken_dye=r_dye,
                        taken_components=r_comps,
                        waste_ledger=self._waste_ledger,
                        extra_params={"cycle": cyc["cycle"], "well": regen_wn},
                    )
                    regen_ok = has_regen_reagent
            regen_effective_per_cycle.append(regen_ok)

        if present:
            world.clock.commit_settlements(carrier.plate)

        requested_spots = list(plan["spot_ids"]) if plan["spot_ids"] is not None else sorted(self._array_spots.keys())
        if not requested_spots:
            requested_spots = ["spot_1"]

        noise_ru = float(_param("carterra.sensorgram_noise_ru"))
        decay_rate = float(_param("carterra.regen_decay_per_cycle"))
        strip_eff_valid = float(_param("carterra.regen_strip_efficiency"))
        strip_eff_buf = float(_param("carterra.buffer_only_strip_efficiency"))

        total_t = baseline_s + contact + dissoc
        dt = max(2.0, total_t / 60.0)
        n_pts = int(round(total_t / dt)) + 1
        times = [round(i * total_t / float(n_pts - 1), 4) for i in range(n_pts)]
        segments_base = [(baseline_s, baseline_s + contact)]

        rng = _stable_rng(self._seed, ctx.job_id, "run_kinetics")
        pub_spot_results: list[dict[str, Any]] = []
        truth_spot_results: dict[str, dict[str, Any]] = {}

        for spot_id in requested_spots:
            spot = self._array_spots.get(spot_id)
            if spot is None or float(spot.get("ligand_ru", 0.0)) <= 0.0:
                empty_cycles = []
                for cs in cycle_samples:
                    ys = [rng.gauss(0.0, noise_ru) for _ in times]
                    empty_cycles.append(
                        {
                            "cycle": cs["cycle"],
                            "well": cs["well"],
                            "concentration_M": cs["concentration_M"],
                            "status": "no_ligand",
                            "baseline_ru": _round(ys[0], 4),
                            "max_ru": _round(max(ys), 4),
                            "time_s": times,
                            "response_ru": _series(ys, 4),
                        }
                    )
                pub_spot_results.append(
                    {
                        "spot_id": spot_id,
                        "status": "no_ligand",
                        "cycles": empty_cycles,
                        "fit": None,
                    }
                )
                truth_spot_results[spot_id] = {"status": "no_ligand", "true_rmax_initial_ru": 0.0}
                continue

            cap_before = float(spot["surface_capacity_fraction"])
            r0 = float(spot["residual_bound_ru"])
            ligand_ru = float(spot["ligand_ru"])
            activity = float(spot["activity"])
            ligand_mw = float(spot["ligand_mw"])

            spot_cycles_pub: list[dict[str, Any]] = []
            fit_data: list[dict[str, Any]] = []
            true_ka_ref: float | None = None
            true_kd_ref: float | None = None
            mw_da_ref: float = float(LIGAND_DEFAULTS["molar_mass_g_mol"])
            rmax_per_cycle: list[float] = []
            carryover_r0_per_cycle: list[float] = []

            for cyc_idx, cs in enumerate(cycle_samples):
                item = cs["item"]
                true_m = float(cs["true_m"])
                if item is not None:
                    ka, kd, _kd_eq, _dh = ligand_constants(item, self._deck_temperature_c)
                    mw_da = float(item.properties["molar_mass_g_mol"])
                    true_ka_ref = ka
                    true_kd_ref = kd
                    mw_da_ref = mw_da
                else:
                    ka = float(LIGAND_DEFAULTS["ka_per_m_s"])
                    kd = float(LIGAND_DEFAULTS["kd_per_s"])
                    mw_da = float(LIGAND_DEFAULTS["molar_mass_g_mol"])

                cap_now = float(spot["surface_capacity_fraction"])
                rmax_eff = ligand_ru * activity * cap_now * (mw_da / max(ligand_mw, 1e-9))
                rmax_per_cycle.append(rmax_eff)
                carryover_r0_per_cycle.append(r0)

                d_m2_s = diffusion_estimate(mw_da, self._deck_temperature_c)
                km = km_flow_cell(d_m2_s, flow)
                kt = km * mw_da * 1e9
                segs_true = [(segments_base[0][0], segments_base[0][1], true_m)]
                # Reuses biophysics.instruments_spr.two_compartment directly.
                bound_curve = two_compartment(times, segs_true, ka, kd, rmax_eff, kt, r0=r0, step=0.5)
                measured_curve = [v + rng.gauss(0.0, noise_ru) for v in bound_curve]
                end_bound = float(bound_curve[-1])

                spot_cycles_pub.append(
                    {
                        "cycle": cs["cycle"],
                        "well": cs["well"],
                        "concentration_M": cs["concentration_M"],
                        "status": cs["status"],
                        "baseline_ru": _round(measured_curve[0], 4),
                        "max_ru": _round(max(measured_curve), 4),
                        "end_ru": _round(measured_curve[-1], 4),
                        "time_s": times,
                        "response_ru": _series(measured_curve, 4),
                    }
                )
                if cs["concentration_M"] > 0.0 and cs["status"] == "ok":
                    fit_data.append(
                        {
                            "t": times,
                            "y": measured_curve,
                            "segments": [(segments_base[0][0], segments_base[0][1], float(cs["concentration_M"]))],
                            "cycle": cs["cycle"],
                        }
                    )

                # Apply post-cycle regeneration decay and stripping (I3 non-blind trap).
                if regen_effective_per_cycle[cyc_idx]:
                    r0 = end_bound * (1.0 - strip_eff_valid)
                    decay_mult = exp(-decay_rate * harshness * (regen_contact / 30.0))
                    spot["surface_capacity_fraction"] = max(0.05, cap_now * decay_mult)
                    spot["regen_cycles"] = int(spot["regen_cycles"]) + 1
                else:
                    # Without active regeneration reagent, bound analyte stays stuck on surface.
                    r0 = end_bound * (1.0 - strip_eff_buf)
                spot["residual_bound_ru"] = r0

            fit_out: dict[str, Any] | None = None
            if fit_global and len(fit_data) >= 1 and any(max(d["y"]) > 3.0 * noise_ru for d in fit_data):
                fit_out = fit_kinetics(fit_data, mw_da_ref, flow)

            pub_spot_results.append(
                {
                    "spot_id": spot_id,
                    "status": "ok",
                    "cycles": spot_cycles_pub,
                    "fit": fit_out,
                }
            )
            truth_spot_results[spot_id] = {
                "status": "ok",
                "true_ka_per_m_s": _round(true_ka_ref, 5),
                "true_kd_per_s": _round(true_kd_ref, 8),
                "true_KD_M": _round(true_kd_ref / true_ka_ref, 12) if true_ka_ref and true_kd_ref else None,
                "surface_capacity_before": round(cap_before, 6),
                "surface_capacity_after": round(float(spot["surface_capacity_fraction"]), 6),
                "rmax_eff_per_cycle_ru": [round(v, 4) for v in rmax_per_cycle],
                "carryover_r0_per_cycle_ru": [round(v, 4) for v in carryover_r0_per_cycle],
                "regeneration_applied": any(regen_effective_per_cycle),
            }

        regen_count = sum(1 for ok in regen_effective_per_cycle if ok)
        self._regeneration_cycles_completed += regen_count
        self._kinetics_runs_completed += 1
        self._consumable_ledger["carterra_kinetics_cycles"] = (
            self._consumable_ledger.get("carterra_kinetics_cycles", 0.0) + float(len(cycles))
        )

        return (
            {
                "op": "run_kinetics",
                "chip_type": self._sensor_chip_type,
                "cycle_count": len(cycles),
                "regeneration_cycles_applied": regen_count,
                "spots": pub_spot_results,
            },
            {
                "cycle_count": len(cycles),
                "regeneration_effective_per_cycle": list(regen_effective_per_cycle),
                "spots": truth_spot_results,
            },
        )


# ---------------------------------------------------------------------------
# 2. revvity_labchip_gxii_touch (Microfluidic Capillary Electrophoresis)
# ---------------------------------------------------------------------------


class WorldLabChipGXIITouchAdapter(_WorldSimReadyR2Base):
    """Revvity LabChip GXII Touch microfluidic CE adapter reusing dna_qc and Maurice CE kernels."""

    ASSET_ID = "revvity_labchip_gxii_touch"
    DEFAULT_LABEL = "Revvity LabChip GXII Touch Microfluidic CE"
    SLOT_NAMES = LABCHIP_SLOTS
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96", "echo_384pp", "echo_384ldv")

    def __init__(
        self,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        chip_type: str | None = None,
        label: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        if chip_type is not None and chip_type not in LABCHIP_CHIP_TYPES:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported chip_type {chip_type!r}; choose from {LABCHIP_CHIP_TYPES}",
            )
        self._chip_loaded: bool = chip_type is not None
        self._chip_type: str | None = chip_type
        self._chip_primed: bool = False
        self._marker_loaded: bool = False
        self._chip_runs_completed: int = 0
        self._gel_dye_primed_ul: float = 0.0

        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def load_chip(self, chip_type: str = "DNA_5K") -> dict[str, Any]:
        self._check_idle_for_access()
        if not self._access_open:
            raise SimReadyR2AdapterError("DoorClosed", f"{self._device_id} door must be open to load a LabChip")
        if chip_type not in LABCHIP_CHIP_TYPES:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported chip_type {chip_type!r}; choose from {LABCHIP_CHIP_TYPES}",
            )
        self._chip_loaded = True
        self._chip_type = chip_type
        self._chip_primed = False
        self._marker_loaded = False
        self._chip_runs_completed = 0
        self._gel_dye_primed_ul = 0.0
        self._consumable_ledger["labchip_microfluidic_chips"] = (
            self._consumable_ledger.get("labchip_microfluidic_chips", 0.0) + 1.0
        )
        return self.inspect()

    def unload_chip(self) -> dict[str, Any]:
        self._check_idle_for_access()
        if not self._access_open:
            raise SimReadyR2AdapterError("DoorClosed", f"{self._device_id} door must be open to unload a LabChip")
        self._chip_loaded = False
        self._chip_type = None
        self._chip_primed = False
        self._marker_loaded = False
        self._chip_runs_completed = 0
        self._gel_dye_primed_ul = 0.0
        return self.inspect()

    def prime_chip(
        self,
        *,
        gel_dye_volume_ul: float = 65.0,
        marker_loaded: bool = True,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Prime the microfluidic chip gel-dye matrix and lower/upper alignment marker channel."""
        self._require_ready_for_job()
        if not self._chip_loaded:
            raise SimReadyR2AdapterError("NoChipLoaded", f"{self._device_id} has no loaded microfluidic chip")
        gel_ul = _require_in_range(gel_dye_volume_ul, name="gel_dye_volume_ul", lo=20.0, hi=200.0)
        if not isinstance(marker_loaded, bool):
            raise SimReadyR2AdapterError("InvalidParameter", "marker_loaded must be a bool")

        dur = float(_param("labchip.prime_duration_s"))
        return self._admit_timed_job(
            op="prime_chip",
            duration_s=dur,
            plan={
                "gel_dye_volume_ul": gel_ul,
                "marker_loaded": marker_loaded,
                "chip_type": self._chip_type,
            },
            public_params={
                "gel_dye_volume_ul": gel_ul,
                "marker_loaded": marker_loaded,
                "chip_type": self._chip_type,
            },
            slot_temps={"plate_nest": self._ambient_c},
            job_id=job_id,
        )

    def run_plate(
        self,
        wells: Sequence[str] | None = None,
        *,
        assay_mode: str | None = None,
        marker_well: str | None = None,
        separation_voltage_v: float = 2200.0,
        sip_time_s: float = 0.4,
        smear_regions: Sequence[Sequence[float]] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run microfluidic CE across target SBS plate wells.

        Zero 0-time pre-check truth oracle: validates only public state (door closed,
        chip loaded, seated SBS plate, voltage/sip parameter bounds, valid well names).
        Unprimed chip channels, missing alignment markers, and dry wells are discovered
        strictly at settlement time.
        """
        self._require_ready_for_job()
        if not self._chip_loaded:
            raise SimReadyR2AdapterError("NoChipLoaded", f"{self._device_id} has no loaded microfluidic chip")
        carrier = self._confirmed_carrier("plate_nest")
        mode = self._chip_type if assay_mode is None else str(assay_mode)
        if mode not in LABCHIP_CHIP_TYPES:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported assay_mode {mode!r}; choose from {LABCHIP_CHIP_TYPES}",
            )
        v_lo, v_hi = _param("labchip.separation_voltage_range_v")
        voltage = _require_in_range(separation_voltage_v, name="separation_voltage_v", lo=v_lo, hi=v_hi)
        s_lo, s_hi = _param("labchip.sip_time_range_s")
        sip_s = _require_in_range(sip_time_s, name="sip_time_s", lo=s_lo, hi=s_hi)
        target_wells = self._validate_wells(carrier, wells)

        m_well: str | None = None
        if marker_well is not None:
            m_well = _check_nonempty_str(str(marker_well), name="marker_well")
            if m_well not in set(carrier.format_spec.well_names):
                raise SimReadyR2AdapterError("InvalidParameter", f"marker_well={m_well!r} is invalid for {carrier.format!r}")

        parsed_regions: list[list[float]] = []
        if smear_regions is not None:
            for pair in smear_regions:
                if not isinstance(pair, Sequence) or len(pair) != 2:
                    raise SimReadyR2AdapterError("InvalidParameter", "each smear_region must be a [low, high] pair")
                lo_r = _require_finite_float(pair[0], name="smear_region.low")
                hi_r = _require_finite_float(pair[1], name="smear_region.high")
                if not (0.0 < lo_r < hi_r):
                    raise SimReadyR2AdapterError("InvalidParameter", "smear_region requires 0 < low < high")
                parsed_regions.append([lo_r, hi_r])

        per_well_s = float(_param("labchip.per_well_run_s"))
        duration_s = per_well_s * float(len(target_wells))
        return self._admit_timed_job(
            op="run_plate",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "assay_mode": mode,
                "marker_well": m_well,
                "separation_voltage_v": voltage,
                "sip_time_s": sip_s,
                "smear_regions": parsed_regions,
            },
            public_params={
                "wells": list(target_wells),
                "assay_mode": mode,
                "marker_well": m_well,
                "separation_voltage_v": voltage,
                "sip_time_s": sip_s,
                "smear_regions": parsed_regions,
            },
            slot_temps={"plate_nest": self._ambient_c},
            job_id=job_id,
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        return {
            "chip_loaded": self._chip_loaded,
            "chip_type": self._chip_type,
            "chip_primed": self._chip_primed,
            "chip_runs_completed": self._chip_runs_completed,
            "chip_max_runs": int(_param("labchip.chip_max_runs")),
        }

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "run_plate" if operation is None else str(operation)
        if op == "load_chip":
            return self.load_chip(**kwargs)
        if op == "unload_chip":
            return self.unload_chip()
        if op == "prime_chip":
            return self.prime_chip(**kwargs)
        if op == "run_plate":
            return self.run_plate(**kwargs)
        raise SimReadyR2AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports load_chip, unload_chip, prime_chip, or run_plate, got {op!r}",
        )

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "labchip_primed_state": self._chip_primed,
            "labchip_marker_loaded_state": self._marker_loaded,
            "labchip_gel_dye_primed_ul": round(self._gel_dye_primed_ul, 4),
        }

    def _execute_settled_job(
        self,
        ctx: _ActiveR2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan

        if ctx.op == "prime_chip":
            gel_ul = float(plan["gel_dye_volume_ul"])
            marker_loaded = bool(plan["marker_loaded"])
            self._chip_primed = True
            self._marker_loaded = marker_loaded
            self._gel_dye_primed_ul = gel_ul
            self._consumable_ledger["labchip_gel_dye_ul"] = (
                self._consumable_ledger.get("labchip_gel_dye_ul", 0.0) + gel_ul
            )
            return (
                {
                    "op": "prime_chip",
                    "chip_type": self._chip_type,
                    "chip_primed": True,
                    "gel_dye_volume_ul": gel_ul,
                    "marker_channel_ready": marker_loaded,
                },
                {
                    "chip_primed": True,
                    "marker_loaded": marker_loaded,
                    "gel_dye_volume_ul": gel_ul,
                },
            )

        if ctx.op != "run_plate":
            raise SimReadyR2AdapterError("CommandRejected", f"Unsupported op {ctx.op!r}")

        carrier = world.get_carrier(plan["carrier_id"])
        wells = tuple(plan["wells"])
        mode = str(plan["assay_mode"])
        marker_well = plan["marker_well"]
        voltage = float(plan["separation_voltage_v"])
        sip_s = float(plan["sip_time_s"])
        smear_regions = [tuple(r) for r in plan["smear_regions"]]

        sip_ul = float(_param("labchip.sip_volume_ul"))
        min_well_ul = float(_param("labchip.min_well_volume_ul"))
        unprimed_ret = float(_param("labchip.unprimed_signal_retention"))
        unprimed_noise_mult = float(_param("labchip.unprimed_noise_multiplier"))
        uncal_bias = float(_param("labchip.uncalibrated_size_bias_frac"))

        all_target_wells = set(wells)
        if marker_well is not None:
            all_target_wells.add(marker_well)
        present = tuple(sorted(wn for wn in all_target_wells if wn in carrier.plate.wells))
        settled_map = world.clock.settle_wells(carrier.plate, present) if present else {}

        # Resolve alignment marker availability strictly at settlement time (zero 0-time oracle).
        marker_present_in_well = True
        if marker_well is not None:
            mw_obj = settled_map.get(marker_well)
            if mw_obj is None or not _well_is_nonempty(mw_obj, sip_ul):
                marker_present_in_well = False
            else:
                has_marker_comp = any(
                    float(c.amount) > 0.0
                    for cname, c in mw_obj.components.items()
                    if cname in (dna.AMPLICON, dna.TEMPLATE, dna.FRAGMENTS, dna.RNA_FULL, PROTEIN, "dsDNA", "dsDNA_length_standard")
                    or cname.startswith("size_marker_")
                )
                marker_present_in_well = has_marker_comp
                rem_mw, m_dye, m_comps = _split_well_exact(mw_obj, sip_ul)
                carrier.plate.wells[marker_well] = rem_mw
                _record_waste_draw(
                    world,
                    device_id=self._device_id,
                    carrier_id=carrier.id,
                    well_name=marker_well,
                    settled_well=mw_obj,
                    op="labchip_marker_sip",
                    taken_ul=sip_ul,
                    taken_dye=m_dye,
                    taken_components=m_comps,
                    waste_ledger=self._waste_ledger,
                    extra_params={"assay_mode": mode},
                )

        is_primed = bool(self._chip_primed)
        marker_detected = bool(is_primed and self._marker_loaded and marker_present_in_well)
        rng = _stable_rng(self._seed, ctx.job_id, "labchip_run")

        pub_wells: list[dict[str, Any]] = []
        truth_wells: dict[str, dict[str, Any]] = {}

        for wn in wells:
            w_cur = carrier.plate.wells.get(wn)
            if w_cur is None or not _well_is_nonempty(w_cur, min_well_ul):
                pub_wells.append(
                    {
                        "well": wn,
                        "status": "insufficient_sample",
                        "assay_mode": mode,
                        "drawn_volume_ul": 0.0,
                        "marker_detected": marker_detected,
                        "sizing_calibrated": False,
                        "bubble_spike_count": 0,
                        "peaks": [],
                        "purity_pct": None,
                        "electropherogram": {"x": [], "rfu": []},
                    }
                )
                truth_wells[wn] = {"status": "insufficient_sample"}
                continue

            rem_w, taken_dye, taken_comps = _split_well_exact(w_cur, sip_ul)
            carrier.plate.wells[wn] = rem_w
            _record_waste_draw(
                world,
                device_id=self._device_id,
                carrier_id=carrier.id,
                well_name=wn,
                settled_well=w_cur,
                op="labchip_sip",
                taken_ul=sip_ul,
                taken_dye=taken_dye,
                taken_components=taken_comps,
                waste_ledger=self._waste_ledger,
                extra_params={"assay_mode": mode, "well": wn},
            )
            self._chip_runs_completed += 1

            if mode == "Protein_Express":
                w_pub, w_truth = self._analyze_protein_express_well(
                    wn=wn,
                    well=w_cur,
                    sip_ul=sip_ul,
                    voltage=voltage,
                    sip_s=sip_s,
                    is_primed=is_primed,
                    marker_detected=marker_detected,
                    unprimed_ret=unprimed_ret,
                    unprimed_noise_mult=unprimed_noise_mult,
                    uncal_bias=uncal_bias,
                    rng=rng,
                )
            else:
                w_pub, w_truth = self._analyze_nucleic_acid_well(
                    wn=wn,
                    well=w_cur,
                    mode=mode,
                    sip_ul=sip_ul,
                    voltage=voltage,
                    sip_s=sip_s,
                    smear_regions=smear_regions,
                    is_primed=is_primed,
                    marker_detected=marker_detected,
                    unprimed_ret=unprimed_ret,
                    unprimed_noise_mult=unprimed_noise_mult,
                    uncal_bias=uncal_bias,
                    rng=rng,
                )
            pub_wells.append(w_pub)
            truth_wells[wn] = w_truth

        if present:
            world.clock.commit_settlements(carrier.plate)
        self._consumable_ledger["labchip_samples_run"] = (
            self._consumable_ledger.get("labchip_samples_run", 0.0) + float(len(wells))
        )

        overall_status = "ok"
        if not is_primed:
            overall_status = "unprimed_chip_anomaly"
        elif not marker_detected:
            overall_status = "marker_missing_anomaly"

        return (
            {
                "op": "run_plate",
                "assay_mode": mode,
                "chip_type": self._chip_type,
                "status": overall_status,
                "chip_primed": is_primed,
                "marker_detected": marker_detected,
                "wells": pub_wells,
            },
            {
                "assay_mode": mode,
                "unprimed_anomaly_triggered": not is_primed,
                "marker_missing_anomaly_triggered": is_primed and (not marker_detected),
                "wells": truth_wells,
            },
        )

    def _analyze_nucleic_acid_well(
        self,
        *,
        wn: str,
        well: Well,
        mode: str,
        sip_ul: float,
        voltage: float,
        sip_s: float,
        smear_regions: list[tuple[float, float]],
        is_primed: bool,
        marker_detected: bool,
        unprimed_ret: float,
        unprimed_noise_mult: float,
        uncal_bias: float,
        rng: Random,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        method = dqc._METHODS[dqc.RNA_METHOD if mode == "RNA" else dqc.DNA_METHOD]
        # Reuse dna_qc_devices._calibration and dna_qc_devices._fragments directly.
        calibrated, cal_summary = dqc._calibration(method, 0.0, 1.0, 0.008, rng)
        load_scale = (sip_s / 0.4) * (voltage / 2200.0)
        vol_ul = max(float(well.volume_ul), 1e-12)

        raw_signals: list[tuple[float, float]] = []
        raw_peaks_truth: list[dict[str, float]] = []
        for size, mass_ng, _mpb, out_high in dqc._fragments(well.components, method):
            if out_high or mass_ng <= 0.0:
                continue
            conc_ng_ul = float(mass_ng) / vol_ul
            rfu_h = conc_ng_ul * method.response * load_scale
            raw_signals.append((float(size), float(rfu_h)))
            raw_peaks_truth.append({"true_size": float(size), "true_conc_ng_ul": float(conc_ng_ul)})

        # Also support generic dsDNA component if present.
        dsdna = well.components.get("dsDNA")
        if dsdna is not None and float(dsdna.amount) > 0.0 and not raw_signals:
            conc_ng_ul = float(dsdna.amount) / vol_ul
            default_size = 500.0 if mode == "DNA_1K" else 1500.0
            raw_signals.append((default_size, conc_ng_ul * method.response * load_scale))
            raw_peaks_truth.append({"true_size": default_size, "true_conc_ng_ul": conc_ng_ul})

        # Add lower & upper alignment markers when primed and marker loaded.
        trace_signals = list(raw_signals)
        if marker_detected:
            lo_m, hi_m = method.marker_sizes
            trace_signals.append((float(lo_m), 4500.0))
            trace_signals.append((float(hi_m), 4500.0))

        base_trace, _sat = dqc._trace(method, trace_signals, 65000.0)
        xs = list(base_trace["size"])
        ys = list(base_trace["rfu"])

        base_noise = 12.0
        bubble_spikes = 0
        if not is_primed:
            # I3 trap: unprimed dry microfluidic channel produces air-bubble impedance spikes + signal collapse.
            noise_sd = base_noise * unprimed_noise_mult
            bubble_spikes = 3 + rng.randint(0, 3)
            spike_indices = {rng.randint(2, max(2, len(ys) - 3)) for _ in range(bubble_spikes)}
            ys = [
                max(
                    0.0,
                    y * unprimed_ret
                    + rng.gauss(0.0, noise_sd)
                    + (rng.uniform(800.0, 2200.0) if idx in spike_indices else 0.0),
                )
                for idx, y in enumerate(ys)
            ]
        else:
            ys = [max(0.0, y + rng.gauss(0.0, base_noise)) for y in ys]

        pub_peaks: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_peaks_truth):
            true_sz = item["true_size"]
            true_conc = item["true_conc_ng_ul"]
            if not is_primed:
                meas_conc = max(0.0, true_conc * unprimed_ret * (1.0 + rng.gauss(0.0, 0.25)))
                pub_peaks.append(
                    {
                        "peak_index": idx + 1,
                        "size": None,
                        "uncalibrated_migration_s": _round(12.0 + 4.5 * log(max(true_sz, 10.0)) + rng.gauss(0.0, 2.5), 3),
                        "conc_ng_ul": _round(meas_conc, 4),
                        "percent_total": None,
                    }
                )
            elif not marker_detected:
                # I3 trap: marker missing -> raw migration peaks visible, calibrated size is None and uncalibrated drift occurs.
                drifted_sz = true_sz * (1.0 + uncal_bias)
                pub_peaks.append(
                    {
                        "peak_index": idx + 1,
                        "size": None,
                        "uncalibrated_estimate": _round(drifted_sz, 2),
                        "uncalibrated_migration_s": _round(12.0 + 4.5 * log(max(drifted_sz, 10.0)), 3),
                        "conc_ng_ul": _round(true_conc * (1.0 + rng.gauss(0.0, 0.04)), 4),
                        "percent_total": None,
                    }
                )
            else:
                cal_sz = float(calibrated(log(max(true_sz, 1.0))))
                meas_conc = max(0.0, true_conc * (1.0 + rng.gauss(0.0, 0.025)))
                pub_peaks.append(
                    {
                        "peak_index": idx + 1,
                        "size": _round(cal_sz, 2),
                        "uncalibrated_migration_s": _round(12.0 + 4.5 * log(max(true_sz, 10.0)), 3),
                        "conc_ng_ul": _round(meas_conc, 4),
                        "percent_total": 0.0,
                    }
                )

        total_conc = sum(float(p["conc_ng_ul"] or 0.0) for p in pub_peaks)
        if is_primed and marker_detected and total_conc > 0.0:
            for p in pub_peaks:
                p["percent_total"] = _round(100.0 * float(p["conc_ng_ul"]) / total_conc, 3)

        smears = []
        if is_primed and marker_detected and smear_regions:
            smear_in = [
                {"size": float(p["size"]), "conc_ng_ul": float(p["conc_ng_ul"])}
                for p in pub_peaks
                if p.get("size") is not None
            ]
            smears = dqc._smears(smear_in, smear_regions)

        if not is_primed:
            status = "unprimed_chip_anomaly"
        elif not marker_detected:
            status = "marker_missing_anomaly"
        elif not raw_peaks_truth:
            status = "no_analyte"
        else:
            status = "ok"

        purity_pct = (
            _round(max((float(p["percent_total"]) for p in pub_peaks if p["percent_total"] is not None), default=0.0), 3)
            if status == "ok"
            else None
        )

        return (
            {
                "well": wn,
                "status": status,
                "assay_mode": mode,
                "drawn_volume_ul": sip_ul,
                "marker_detected": marker_detected,
                "sizing_calibrated": bool(is_primed and marker_detected),
                "bubble_spike_count": bubble_spikes,
                "calibration_residual_rms": cal_summary["residual_rms"] if (is_primed and marker_detected) else None,
                "peaks": pub_peaks,
                "smears": smears,
                "purity_pct": purity_pct,
                "electropherogram": {"x": _series(xs, 3), "rfu": _series(ys, 3)},
            },
            {
                "status": status,
                "true_peaks": raw_peaks_truth,
                "is_primed": is_primed,
                "marker_detected": marker_detected,
                "bubble_spike_count": bubble_spikes,
            },
        )

    def _analyze_protein_express_well(
        self,
        *,
        wn: str,
        well: Well,
        sip_ul: float,
        voltage: float,
        sip_s: float,
        is_primed: bool,
        marker_detected: bool,
        unprimed_ret: float,
        unprimed_noise_mult: float,
        uncal_bias: float,
        rng: Random,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        item = well.components.get(PROTEIN)
        conc_ug_ml = float(item.amount) / max(float(well.volume_ul), 1e-12) if item is not None else 0.0
        intact = float(item.properties["intact_fraction"]) if item is not None else 0.0
        mw_main_kda = float(biophysics_param("protein_a.molar_mass_g_mol")) / 1000.0
        mw_frag_kda = mw_main_kda * float(biophysics_param("protein_a.fragment_mass_ratio"))

        # Maurice CE-SDS migration time axis (seconds) reusing biophysics.instruments_optical.find_peaks.
        t_main = 28.0 * (2200.0 / voltage)
        t_frag = t_main * (1.0 + 0.25 * log10(max(float(biophysics_param("protein_a.fragment_mass_ratio")), 1e-3)))
        t_marker_lo = 14.0 * (2200.0 / voltage)
        load_amp = conc_ug_ml * (sip_s / 0.4) * 0.45

        xs = [round(10.0 + 0.25 * k, 4) for k in range(121)]  # 10 to 40 s
        sigma = 0.45 * (2200.0 / voltage) * (1.0 if is_primed else 2.2)
        base_noise = 0.15
        detector_noise = base_noise * (1.0 if is_primed else unprimed_noise_mult)
        sig_scale = 1.0 if is_primed else unprimed_ret

        comps: list[tuple[float, float]] = []
        if item is not None and conc_ug_ml > 0.0:
            comps.append((t_main, intact * load_amp * sig_scale))
            if 1.0 - intact > 1e-4:
                comps.append((t_frag, (1.0 - intact) * load_amp * sig_scale))
        if marker_detected:
            comps.append((t_marker_lo, 40.0))

        bubble_spikes = 0
        spike_indices: set[int] = set()
        if not is_primed:
            bubble_spikes = 3 + rng.randint(0, 3)
            spike_indices = {rng.randint(4, len(xs) - 5) for _ in range(bubble_spikes)}

        ys = []
        for idx, x in enumerate(xs):
            val = sum(amp * exp(-0.5 * ((x - mu) / sigma) ** 2) for mu, amp in comps)
            if idx in spike_indices:
                val += rng.uniform(5.0, 14.0)
            ys.append(val + rng.gauss(0.0, detector_noise))

        # Reuse biophysics.instruments_optical.find_peaks directly.
        detected = find_peaks(xs, ys, base_noise, min_sigma=4.0)
        sample_peaks = [p for p in detected if not (marker_detected and abs(p["x"] - t_marker_lo) < 1.5)]
        total_area = sum(max(0.0, float(p["area"])) for p in sample_peaks)

        pub_peaks: list[dict[str, Any]] = []
        for idx, p in enumerate(sample_peaks):
            mig_s = float(p["x"])
            pct = (100.0 * float(p["area"]) / total_area) if total_area > 1e-9 else 0.0
            if is_primed and marker_detected:
                est_mw = mw_main_kda if abs(mig_s - t_main) <= abs(mig_s - t_frag) else mw_frag_kda
                pub_peaks.append(
                    {
                        "peak_index": idx + 1,
                        "mw_kda": _round(est_mw * (1.0 + rng.gauss(0.0, 0.01)), 2),
                        "migration_s": _round(mig_s, 3),
                        "area": _round(p["area"], 4),
                        "percent_area": _round(pct, 3),
                    }
                )
            else:
                pub_peaks.append(
                    {
                        "peak_index": idx + 1,
                        "mw_kda": None,
                        "uncalibrated_mw_kda": _round(mw_main_kda * (1.0 + uncal_bias), 2) if not marker_detected and is_primed else None,
                        "migration_s": _round(mig_s, 3),
                        "area": _round(p["area"], 4),
                        "percent_area": _round(pct, 3) if is_primed else None,
                    }
                )

        if not is_primed:
            status = "unprimed_chip_anomaly"
        elif not marker_detected:
            status = "marker_missing_anomaly"
        elif item is None or conc_ug_ml <= 0.0:
            status = "no_analyte"
        else:
            status = "ok"

        purity_pct = None
        if status == "ok" and pub_peaks:
            main_p = min(pub_peaks, key=lambda p: abs(float(p["migration_s"]) - t_main))
            purity_pct = main_p["percent_area"]

        return (
            {
                "well": wn,
                "status": status,
                "assay_mode": "Protein_Express",
                "drawn_volume_ul": sip_ul,
                "marker_detected": marker_detected,
                "sizing_calibrated": bool(is_primed and marker_detected),
                "bubble_spike_count": bubble_spikes,
                "peaks": pub_peaks,
                "purity_pct": purity_pct,
                "electropherogram": {"x": xs, "rfu": _series(ys, 4)},
            },
            {
                "status": status,
                "true_intact_fraction": round(intact, 6),
                "true_conc_ug_ml": round(conc_ug_ml, 4),
                "is_primed": is_primed,
                "marker_detected": marker_detected,
                "bubble_spike_count": bubble_spikes,
            },
        )


# ---------------------------------------------------------------------------
# 3. waters_halo_aura_plus (96-Well Filter Membrane Particle Microscopy + FMM)
# ---------------------------------------------------------------------------


class WorldHaloAuraPlusAdapter(_WorldSimReadyR2Base):
    """Waters Halo Labs Aura+ 96-well BMI + FMM subvisible particle microscopy adapter."""

    ASSET_ID = "waters_halo_aura_plus"
    DEFAULT_LABEL = "Waters Halo Labs Aura+ Subvisible Particle Microscopy"
    SLOT_NAMES = AURA_SLOTS
    ACCESS_FIELD = "door_open"
    ACCEPTED_FORMATS = ("microplate_96",)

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
        # Maps carrier_id -> set of calibrated well names (publicly known whether blank imaging ran).
        self._calibrated_wells_by_plate: dict[str, set[str]] = {}
        self._scans_completed: int = 0

        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    def _extra_public_fields(self) -> dict[str, Any]:
        cid = self.carrier_at("plate_nest")
        cal_wells = sorted(self._calibrated_wells_by_plate.get(cid, set())) if cid is not None else []
        return {
            "background_calibrated_well_count": len(cal_wells),
            "background_calibrated_wells": cal_wells,
            "scans_completed": self._scans_completed,
        }

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "filter_and_image" if operation is None else str(operation)
        if op == "acquire_blank_background":
            return self.acquire_blank_background(**kwargs)
        if op == "filter_and_image":
            return self.filter_and_image(**kwargs)
        raise SimReadyR2AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports acquire_blank_background or filter_and_image, got {op!r}",
        )

    def _extra_hidden_fields(self) -> dict[str, Any]:
        return {
            "aura_membrane_area_mm2": float(_param("aura.membrane_area_mm2")),
            "aura_overlap_alpha": float(_param("aura.overlap_alpha")),
            "aura_blank_artifact_mean_count": float(_param("aura.blank_artifact_mean_count")),
        }

    def acquire_blank_background(
        self,
        wells: Sequence[str] | None = None,
        *,
        illumination_mode: str = "BMI",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Image the empty 96-well AAO filter membrane before sample filtration for BMI subtraction."""
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("plate_nest")
        if illumination_mode not in AURA_CHANNELS:
            raise SimReadyR2AdapterError(
                "InvalidParameter",
                f"Unsupported illumination_mode {illumination_mode!r}; choose from {AURA_CHANNELS}",
            )
        target_wells = self._validate_wells(carrier, wells)
        dur = max(10.0, float(_param("aura.per_well_image_s")) * float(len(target_wells)))
        return self._admit_timed_job(
            op="acquire_blank_background",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "illumination_mode": illumination_mode,
            },
            public_params={
                "wells": list(target_wells),
                "illumination_mode": illumination_mode,
            },
            slot_temps={"plate_nest": self._ambient_c},
            job_id=job_id,
        )

    def filter_and_image(
        self,
        wells: Sequence[str] | None = None,
        *,
        filter_volume_ul: float = 50.0,
        channels: Sequence[str] = ("BMI", "FMM_ThT"),
        min_size_um: float = 2.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Vacuum-filter well liquid onto the 96-well membrane and acquire BMI + FMM particle counts.

        Zero 0-time pre-check truth oracle: validates only public state (door closed,
        seated 96-well plate, filter volume, channels, size cutoff, well names).
        """
        self._require_ready_for_job()
        carrier = self._confirmed_carrier("plate_nest")
        vol_lo, vol_hi = _param("aura.filter_volume_range_ul")
        f_vol = _require_in_range(filter_volume_ul, name="filter_volume_ul", lo=vol_lo, hi=vol_hi)
        sz_lo, sz_hi = _param("aura.min_size_um_range")
        min_sz = _require_in_range(min_size_um, name="min_size_um", lo=sz_lo, hi=sz_hi)
        if isinstance(channels, (str, bytes)) or not isinstance(channels, Sequence) or len(channels) == 0:
            raise SimReadyR2AdapterError("InvalidParameter", "channels must be a non-empty sequence of channel names")
        parsed_channels: list[str] = []
        for ch in channels:
            cname = str(ch)
            if cname not in AURA_CHANNELS:
                raise SimReadyR2AdapterError(
                    "InvalidParameter",
                    f"Unsupported channel {cname!r}; choose from {AURA_CHANNELS}",
                )
            if cname not in parsed_channels:
                parsed_channels.append(cname)
        target_wells = self._validate_wells(carrier, wells)

        dur = max(15.0, float(_param("aura.per_well_image_s")) * float(len(target_wells)) * (1.0 + 0.35 * len(parsed_channels)))
        return self._admit_timed_job(
            op="filter_and_image",
            duration_s=dur,
            plan={
                "carrier_id": carrier.id,
                "wells": list(target_wells),
                "filter_volume_ul": f_vol,
                "channels": parsed_channels,
                "min_size_um": min_sz,
            },
            public_params={
                "wells": list(target_wells),
                "filter_volume_ul": f_vol,
                "channels": parsed_channels,
                "min_size_um": min_sz,
            },
            slot_temps={"plate_nest": self._ambient_c},
            job_id=job_id,
        )

    def _well_particle_populations(
        self,
        well: Well,
        drawn_ul: float,
        min_size_um: float,
    ) -> tuple[float, float]:
        """Compute expected deposited (proteinaceous_particles, non_protein_particles) in ``drawn_ul``."""
        if well.volume_ul <= 0.0 or drawn_ul <= 0.0:
            return 0.0, 0.0
        frac = min(1.0, drawn_ul / max(float(well.volume_ul), 1e-12))
        prot_per_ng = float(_param("aura.protein_agg_particles_per_ng"))
        solid_per_ug = float(_param("aura.solid_particles_per_ug"))

        protein_particles = 0.0
        non_protein_particles = 0.0

        prot = well.components.get(PROTEIN)
        if prot is not None and float(prot.amount) > 0.0:
            agg_frac = float(prot.properties.get("aggregated_fraction", 0.0))
            protein_particles += float(prot.amount) * frac * max(0.0, agg_frac) * prot_per_ng

        therm_agg = well.components.get("thermal_protein_aggregate")
        if therm_agg is not None and float(therm_agg.amount) > 0.0:
            protein_particles += float(therm_agg.amount) * frac * prot_per_ng

        for cname in ("cell_bead_magnetic_particles", "compound_A_amorphous", "compound_A_form_I", "compound_A_form_II"):
            comp = well.components.get(cname)
            if comp is not None and float(comp.amount) > 0.0:
                # unit is mg -> 1000 ug per mg
                non_protein_particles += float(comp.amount) * frac * 1000.0 * solid_per_ug

        cells = well.components.get("cell_population")
        if cells is not None and float(cells.amount) > 0.0:
            non_protein_particles += float(cells.amount) * frac

        turb = well.components.get("synthetic_turbidity")
        if turb is not None and float(turb.amount) > 0.0:
            non_protein_particles += float(turb.amount) * frac * 500.0

        # Size cutoff attenuation (power-law subvisible particle tail >= 2 um).
        size_scale = (2.0 / max(min_size_um, 1.0)) ** 1.6 if min_size_um > 2.0 else 1.0
        return protein_particles * size_scale, non_protein_particles * size_scale

    def _execute_settled_job(
        self,
        ctx: _ActiveR2Job,
        settled_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["carrier_id"])
        wells = tuple(plan["wells"])

        if ctx.op == "acquire_blank_background":
            cal_set = self._calibrated_wells_by_plate.setdefault(carrier.id, set())
            cal_set.update(wells)
            rng = _stable_rng(self._seed, ctx.job_id, "blank_bg")
            mean_art = float(_param("aura.blank_artifact_mean_count"))
            pub_wells = []
            for wn in wells:
                raw_defects = _poisson_count(rng, mean_art)
                pub_wells.append(
                    {
                        "well": wn,
                        "status": "calibrated",
                        "membrane_background_objects_mapped": int(raw_defects),
                    }
                )
            return (
                {
                    "op": "acquire_blank_background",
                    "illumination_mode": plan["illumination_mode"],
                    "calibrated_well_count": len(wells),
                    "wells": pub_wells,
                },
                {
                    "calibrated_wells": list(wells),
                },
            )

        if ctx.op != "filter_and_image":
            raise SimReadyR2AdapterError("CommandRejected", f"Unsupported op {ctx.op!r}")

        f_vol = float(plan["filter_volume_ul"])
        channels = list(plan["channels"])
        min_sz = float(plan["min_size_um"])

        mem_area_um2 = float(_param("aura.membrane_area_mm2")) * 1e6
        part_area_um2 = float(_param("aura.mean_particle_area_um2"))
        alpha_ov = float(_param("aura.overlap_alpha"))
        sat_thresh = float(_param("aura.saturation_coverage_threshold"))
        blank_art_mean = float(_param("aura.blank_artifact_mean_count"))
        blank_res_mean = float(_param("aura.blank_residual_mean_count"))
        tht_rfu_per_p = float(_param("aura.tht_rfu_per_particle"))
        nilered_rfu_per_p = float(_param("aura.nilered_rfu_per_particle"))

        present = tuple(wn for wn in wells if wn in carrier.plate.wells)
        settled_map = world.clock.settle_wells(carrier.plate, present) if present else {}
        cal_set = self._calibrated_wells_by_plate.get(carrier.id, set())
        rng = _stable_rng(self._seed, ctx.job_id, "aura_image")

        pub_wells_out: list[dict[str, Any]] = []
        truth_wells_out: dict[str, dict[str, Any]] = {}

        for wn in wells:
            w_cur = settled_map.get(wn)
            if w_cur is None or not _well_is_nonempty(w_cur, f_vol):
                pub_wells_out.append(
                    {
                        "well": wn,
                        "status": "insufficient_sample",
                        "filtered_volume_ul": 0.0,
                        "background_subtracted": wn in cal_set,
                        "saturation_warning": False,
                        "membrane_coverage_fraction": 0.0,
                        "total_counts": 0,
                        "counts_per_ml": 0.0,
                        "size_bins": {"2_to_10_um": 0, "10_to_25_um": 0, "ge_25_um": 0},
                        "mean_ecd_um": None,
                        "fmm_tht_rfu": 0.0 if "FMM_ThT" in channels else None,
                        "fmm_nilered_rfu": 0.0 if "FMM_NileRed" in channels else None,
                    }
                )
                truth_wells_out[wn] = {"status": "insufficient_sample", "true_particle_count": 0.0}
                continue

            prot_n, non_prot_n = self._well_particle_populations(w_cur, f_vol, min_sz)
            rem_w, taken_dye, taken_comps = _split_well_exact(w_cur, f_vol)
            carrier.plate.wells[wn] = rem_w
            _record_waste_draw(
                world,
                device_id=self._device_id,
                carrier_id=carrier.id,
                well_name=wn,
                settled_well=w_cur,
                op="aura_filter_and_image",
                taken_ul=f_vol,
                taken_dye=taken_dye,
                taken_components=taken_comps,
                waste_ledger=self._waste_ledger,
                extra_params={"well": wn, "channels": channels},
            )

            true_total_n = prot_n + non_prot_n
            # I3 Trap 1: 2D Poisson overlap & coincidence saturation on fixed 12.5 mm^2 filter membrane.
            packing_eta = (true_total_n * part_area_um2) / max(mem_area_um2, 1.0)
            coverage_frac = 1.0 - exp(-packing_eta)
            overlap_retention = exp(-alpha_ov * packing_eta)
            expected_segmented = true_total_n * overlap_retention

            # Reuse cell_bead_instruments._poisson_count directly for discrete particle statistics.
            obs_sample_counts = int(_poisson_count(rng, max(0.0, expected_segmented)))

            # I3 Trap 2: Missing blank membrane background calibration injects unsubtracted membrane defects.
            bg_subtracted = wn in cal_set
            bg_rng = _stable_rng(self._seed, carrier.id, wn, "membrane_blank_defects")
            bg_false_positives = int(_poisson_count(bg_rng, blank_res_mean if bg_subtracted else blank_art_mean))

            total_obs = obs_sample_counts + bg_false_positives
            counts_per_ml = float(total_obs) / (f_vol * 1e-3)

            # Size distribution shifts toward larger apparent clusters under overlap saturation.
            frac_ge25 = min(0.65, 0.04 + 0.45 * coverage_frac)
            frac_10_25 = min(0.75 - frac_ge25, 0.21 + 0.20 * coverage_frac)
            frac_2_10 = max(0.0, 1.0 - frac_ge25 - frac_10_25)
            n_ge25 = int(round(total_obs * frac_ge25))
            n_10_25 = int(round(total_obs * frac_10_25))
            n_2_10 = max(0, total_obs - n_ge25 - n_10_25)
            mean_ecd = (
                2.0 * sqrt(part_area_um2 / pi) * (1.0 + 1.8 * coverage_frac) + rng.gauss(0.0, 0.15)
                if total_obs > 0
                else None
            )

            # Fluorescence Membrane Microscopy channels (ThT for protein aggregates, Nile Red for hydrophobic/non-protein).
            tht_rfu: float | None = None
            if "FMM_ThT" in channels:
                eff_prot = prot_n * (1.0 - exp(-max(packing_eta, 1e-9))) / max(packing_eta, 1e-9) if packing_eta > 1e-6 else prot_n
                tht_bg = 12.0 if bg_subtracted else 95.0
                tht_rfu = max(0.0, eff_prot * tht_rfu_per_p + tht_bg + rng.gauss(0.0, 4.0))

            nilered_rfu: float | None = None
            if "FMM_NileRed" in channels:
                eff_nonp = non_prot_n * (1.0 - exp(-max(packing_eta, 1e-9))) / max(packing_eta, 1e-9) if packing_eta > 1e-6 else non_prot_n
                nr_bg = 10.0 if bg_subtracted else 85.0
                nilered_rfu = max(0.0, eff_nonp * nilered_rfu_per_p + nr_bg + rng.gauss(0.0, 4.0))

            saturated = coverage_frac >= sat_thresh
            if saturated:
                status = "saturated_overlap"
            elif not bg_subtracted:
                status = "uncalibrated_background"
            else:
                status = "ok"

            pub_wells_out.append(
                {
                    "well": wn,
                    "status": status,
                    "filtered_volume_ul": f_vol,
                    "background_subtracted": bg_subtracted,
                    "saturation_warning": saturated,
                    "membrane_coverage_fraction": _round(coverage_frac, 5),
                    "total_counts": total_obs,
                    "counts_per_ml": _round(counts_per_ml, 2),
                    "size_bins": {
                        "2_to_10_um": n_2_10,
                        "10_to_25_um": n_10_25,
                        "ge_25_um": n_ge25,
                    },
                    "mean_ecd_um": _round(mean_ecd, 3),
                    "fmm_tht_rfu": _round(tht_rfu, 3),
                    "fmm_nilered_rfu": _round(nilered_rfu, 3),
                }
            )
            truth_wells_out[wn] = {
                "status": status,
                "true_particle_count": round(true_total_n, 4),
                "true_protein_particle_count": round(prot_n, 4),
                "true_non_protein_particle_count": round(non_prot_n, 4),
                "true_counts_per_ml": round(true_total_n / (f_vol * 1e-3), 3),
                "overlap_retention_fraction": round(overlap_retention, 6),
                "membrane_coverage_fraction": round(coverage_frac, 6),
                "background_false_positives_added": bg_false_positives,
                "saturation_triggered": saturated,
                "uncalibrated_background_triggered": not bg_subtracted,
            }

        if present:
            world.clock.commit_settlements(carrier.plate)
        self._scans_completed += 1
        self._consumable_ledger["aura_filter_wells_used"] = (
            self._consumable_ledger.get("aura_filter_wells_used", 0.0) + float(len(wells))
        )

        return (
            {
                "op": "filter_and_image",
                "channels": channels,
                "filter_volume_ul": f_vol,
                "min_size_um": min_sz,
                "wells": pub_wells_out,
            },
            {
                "channels": channels,
                "wells": truth_wells_out,
            },
        )


# ---------------------------------------------------------------------------
# Factory, Station Builder, and Agent-Facing Manuals (I6, I7)
# ---------------------------------------------------------------------------

SIMREADY_R2_ADAPTER_CLASSES: dict[str, type[_WorldSimReadyR2Base]] = {
    "carterra_lsa_lsaxt": WorldCarterraLSAAdapter,
    "revvity_labchip_gxii_touch": WorldLabChipGXIITouchAdapter,
    "waters_halo_aura_plus": WorldHaloAuraPlusAdapter,
}


def create_simready_r2_adapter(
    asset_id: str,
    *,
    device_id: str | None = None,
    world: LabWorld | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    **kwargs: Any,
) -> _WorldSimReadyR2Base:
    """Instantiate (and optionally attach) one of the 3 Wave R2 characterization adapters."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    cls = SIMREADY_R2_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unknown Wave R2 asset {key!r}; expected one of {SIMREADY_R2_ASSETS}")
    return cls(
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        **kwargs,
    )


def attach_simready_r2_to_world(
    world: LabWorld,
    assets: Sequence[str] = SIMREADY_R2_ASSETS,
    *,
    seed: int = 0,
    ambient_c: float = 22.0,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, _WorldSimReadyR2Base]:
    """Attach the requested Wave R2 SBS characterization adapters to ``world``."""
    id_map = dict(device_ids or {})
    attached: dict[str, _WorldSimReadyR2Base] = {}
    for asset_id in assets:
        attached[asset_id] = create_simready_r2_adapter(
            asset_id,
            device_id=id_map.get(asset_id),
            world=world,
            seed=seed,
            ambient_c=ambient_c,
        )
    return attached


def build_simready_r2_station(
    *,
    world_id: str = "simready-r2-characterization",
    seed: int = 0,
    ambient_c: float = 22.0,
    lineage: bool = True,
    extra_slots: Sequence[SlotKey] = (("bench", "staging_1"), ("bench", "staging_2")),
) -> tuple[LabWorld, dict[str, _WorldSimReadyR2Base]]:
    """Construct a ready-to-use LabWorld containing all 3 Wave R2 characterization instruments."""
    world = LabWorld(world_id=world_id, slots=list(extra_slots), seed=seed, lineage=lineage)
    devices = attach_simready_r2_to_world(world, seed=seed, ambient_c=ambient_c)
    return world, devices


_MANUAL_DATA: dict[str, dict[str, Any]] = {
    "carterra_lsa_lsaxt": {
        "asset": "carterra_lsa_lsaxt",
        "label": "Carterra LSA / LSAXT 384-Array HT-SPR",
        "purpose": (
            "Measure real-time 1:1 binding kinetics (ka, kd, KD, Rmax) across up to 384 "
            "immobilized ligand spots simultaneously using high-throughput surface plasmon resonance."
        ),
        "principle": (
            "A 96-channel microfluidic printhead immobilizes up to four 96-spot ligand blocks "
            "(384 total spots) onto a hydrogel sensor chip. A single flow cell then sweeps each "
            "analyte concentration across the entire 384-spot array in parallel. Between analyte "
            "cycles, a regeneration reagent strips bound analyte; skipping regeneration leaves "
            "residual complex on the surface, while overly harsh or repeated regeneration reduces "
            "immobilized surface capacity."
        ),
        "operation": [
            "Open the front door, latch a sensor chip (HC30M, HC200M, CMD200M, or LHC), load an SBS 96- or 384-well plate onto plate_nest, and close the door.",
            "Run print_array to immobilize ligands from plate wells onto a chip block (0 to 3).",
            "Run run_kinetics with ordered analyte cycles and an optional regeneration_well containing regeneration reagent.",
            "Advance the simulation clock to expected_finish_s and read job_result(job_id).",
        ],
        "preconditions": [
            "Front door must be open for load_plate, unload_plate, load_sensor_chip, and unload_sensor_chip.",
            "Front door must be closed and a sensor chip must be latched before print_array or run_kinetics.",
            "Include a well containing regeneration_solution for multi-cycle kinetics when regeneration is needed.",
        ],
        "positions": {"plate_nest": {"accepts": list(WorldCarterraLSAAdapter.ACCEPTED_FORMATS), "capacity": 1}},
        "settings": {
            "deck_temperature_c": {"unit": "C", "range": [15.0, 40.0], "default": 25.0},
            "sensor_chip_type": {"choices": list(CARTERRA_CHIP_TYPES), "default": "HC30M"},
        },
        "commands": {
            "open_door": {"description": "Open front acrylic enclosure door.", "arguments": {}, "returns": "inspect"},
            "close_door": {"description": "Close front acrylic enclosure door.", "arguments": {}, "returns": "inspect"},
            "load_sensor_chip": {
                "description": "Latch a fresh SPR sensor chip.",
                "arguments": {"chip_type": {"choices": list(CARTERRA_CHIP_TYPES), "default": "HC30M"}},
                "returns": "inspect",
            },
            "print_array": {
                "description": "Immobilize up to 96 ligand wells onto chip block 0..3.",
                "arguments": {
                    "wells": {"type": "list[str] | None"},
                    "block_index": {"range": [0, 3], "default": 0},
                    "contact_time_s": {"unit": "s", "range": [10.0, 1800.0], "default": 300.0},
                    "flow_rate_ul_min": {"unit": "uL/min", "range": [10.0, 100.0], "default": 30.0},
                    "target_ru": {"unit": "RU", "range": [20.0, 5000.0], "default": 400.0},
                },
                "returns": "job_receipt",
            },
            "run_kinetics": {
                "description": "Execute multi-cycle single-flow-cell analyte kinetics and global 1:1 fit.",
                "arguments": {
                    "cycles": {"type": "list[{well, concentration_M}]"},
                    "spot_ids": {"type": "list[str] | None"},
                    "flow_rate_ul_min": {"unit": "uL/min", "range": [10.0, 100.0], "default": 30.0},
                    "contact_time_s": {"unit": "s", "range": [10.0, 900.0], "default": 180.0},
                    "dissociation_time_s": {"unit": "s", "range": [30.0, 3600.0], "default": 300.0},
                    "regeneration_well": {"type": "str | None"},
                    "regeneration_contact_s": {"unit": "s", "range": [5.0, 300.0], "default": 30.0},
                    "regeneration_harshness": {"unit": "1", "range": [0.2, 5.0], "default": 1.0},
                    "fit_global": {"type": "bool", "default": True},
                },
                "returns": "job_receipt",
            },
        },
        "returns": {
            "print_array": "Per-spot status, drawn_volume_ul, and immobilized_level_ru.",
            "run_kinetics": "Per-spot cycle sensorgrams (time_s, response_ru, baseline_ru, max_ru) and global 1:1 fit (ka, kd, KD, Rmax, chi2, u_value).",
        },
        "errors": {
            "DoorOpen": "Front door is open while attempting to start a run.",
            "DoorClosed": "Front door is closed while loading or unloading a plate or sensor chip.",
            "NoSensorChip": "No sensor chip is latched in the optical unit.",
            "SlotEmpty": "plate_nest has no seated SBS plate.",
            "InvalidParameter": "Parameter type, range, or well name is invalid.",
        },
    },
    "revvity_labchip_gxii_touch": {
        "asset": "revvity_labchip_gxii_touch",
        "label": "Revvity LabChip GXII Touch Microfluidic CE",
        "purpose": (
            "Perform automated high-throughput microfluidic capillary electrophoresis for DNA/RNA "
            "fragment sizing, smear analysis, and Protein Express CE-SDS purity quantification."
        ),
        "principle": (
            "A vacuum sipper draws 2 uL from each SBS microplate well into a gel-dye filled "
            "microfluidic separation channel under 1200 to 3200 V electric field. Lower and upper "
            "alignment markers calibrate migration time into base pairs, nucleotides, or kDa. "
            "Running without priming the gel-dye channels causes severe air-bubble baseline noise "
            "and signal collapse; omitting alignment markers leaves peaks uncalibrated."
        ),
        "operation": [
            "Open the access door, load an assay chip (DNA_5K, DNA_1K, RNA, or Protein_Express) and an SBS plate on plate_nest, then close the door.",
            "Run prime_chip with gel-dye matrix and marker channel enabled, and advance clock until priming completes.",
            "Run run_plate over target wells, advance clock to expected_finish_s, and read job_result(job_id).",
        ],
        "preconditions": [
            "Access door must be open for load_chip, unload_chip, load_plate, and unload_plate.",
            "A microfluidic chip must be loaded and the door closed before prime_chip or run_plate.",
            "Keep at least 10 uL per well to avoid sipper dry-draw.",
        ],
        "positions": {"plate_nest": {"accepts": list(WorldLabChipGXIITouchAdapter.ACCEPTED_FORMATS), "capacity": 1}},
        "settings": {
            "chip_type": {"choices": list(LABCHIP_CHIP_TYPES), "default": "DNA_5K"},
            "separation_voltage_v": {"unit": "V", "range": [1200.0, 3200.0], "default": 2200.0},
            "sip_time_s": {"unit": "s", "range": [0.1, 2.0], "default": 0.4},
        },
        "commands": {
            "open_door": {"description": "Open instrument access door.", "arguments": {}, "returns": "inspect"},
            "close_door": {"description": "Close instrument access door.", "arguments": {}, "returns": "inspect"},
            "load_chip": {
                "description": "Install a microfluidic assay chip.",
                "arguments": {"chip_type": {"choices": list(LABCHIP_CHIP_TYPES), "default": "DNA_5K"}},
                "returns": "inspect",
            },
            "prime_chip": {
                "description": "Prime microfluidic channels with gel-dye matrix and alignment markers.",
                "arguments": {
                    "gel_dye_volume_ul": {"unit": "uL", "range": [20.0, 200.0], "default": 65.0},
                    "marker_loaded": {"type": "bool", "default": True},
                },
                "returns": "job_receipt",
            },
            "run_plate": {
                "description": "Execute microfluidic CE separation on selected plate wells.",
                "arguments": {
                    "wells": {"type": "list[str] | None"},
                    "assay_mode": {"choices": list(LABCHIP_CHIP_TYPES), "default": None},
                    "marker_well": {"type": "str | None"},
                    "separation_voltage_v": {"unit": "V", "range": [1200.0, 3200.0], "default": 2200.0},
                    "sip_time_s": {"unit": "s", "range": [0.1, 2.0], "default": 0.4},
                    "smear_regions": {"type": "list[[low, high]] | None"},
                },
                "returns": "job_receipt",
            },
        },
        "returns": {
            "prime_chip": "Priming confirmation, gel_dye_volume_ul, and marker_channel_ready flag.",
            "run_plate": "Per-well status, marker_detected, sizing_calibrated, peaks, purity_pct, smears, and electropherogram trace.",
        },
        "errors": {
            "DoorOpen": "Door is open while starting priming or plate separation.",
            "DoorClosed": "Door is closed while loading or unloading plate or chip.",
            "NoChipLoaded": "No microfluidic chip is installed.",
            "SlotEmpty": "plate_nest has no seated SBS plate.",
            "InvalidParameter": "Parameter type, range, or well name is invalid.",
        },
    },
    "waters_halo_aura_plus": {
        "asset": "waters_halo_aura_plus",
        "label": "Waters Halo Labs Aura+ Subvisible Particle Microscopy",
        "purpose": (
            "Quantify and classify subvisible particles (>= 2 um) across 96-well filter membrane "
            "plates using Backgrounded Membrane Imaging (BMI) and Fluorescence Membrane Microscopy (FMM)."
        ),
        "principle": (
            "Before filtering liquid samples, acquiring a blank membrane image maps intrinsic "
            "membrane pores and dust for per-well background subtraction. Liquid is then vacuum-filtered "
            "through the 96-well anodized aluminum oxide membrane, and particles are counted by BMI "
            "and classified by Thioflavin T (protein aggregates) and Nile Red (hydrophobic particles). "
            "Skipping blank calibration inflates particle counts with unsubtracted membrane artifacts, "
            "while overly concentrated samples cause 2D membrane overlap saturation and undercounting."
        ),
        "operation": [
            "Open the enclosure door, load a 96-well filter membrane plate onto plate_nest, and close the door.",
            "Run acquire_blank_background on target wells before filtration to capture per-well membrane background maps.",
            "Run filter_and_image with desired filter_volume_ul and optical channels (BMI, FMM_ThT, FMM_NileRed).",
            "Advance the simulation clock to expected_finish_s and read job_result(job_id).",
        ],
        "preconditions": [
            "Enclosure door must be open for load_plate and unload_plate, and closed before imaging.",
            "Only ANSI/SLAS SBS 96-well plates are accepted on plate_nest.",
            "Dilute high-particle formulations if membrane_coverage_fraction approaches 0.25.",
        ],
        "positions": {"plate_nest": {"accepts": list(WorldHaloAuraPlusAdapter.ACCEPTED_FORMATS), "capacity": 1}},
        "settings": {
            "filter_volume_ul": {"unit": "uL", "range": [10.0, 200.0], "default": 50.0},
            "min_size_um": {"unit": "um", "range": [1.0, 25.0], "default": 2.0},
            "channels": {"choices": list(AURA_CHANNELS), "default": ["BMI", "FMM_ThT"]},
        },
        "commands": {
            "open_door": {"description": "Open optical stage door.", "arguments": {}, "returns": "inspect"},
            "close_door": {"description": "Close optical stage door.", "arguments": {}, "returns": "inspect"},
            "acquire_blank_background": {
                "description": "Acquire dry blank membrane background maps for target wells.",
                "arguments": {
                    "wells": {"type": "list[str] | None"},
                    "illumination_mode": {"choices": list(AURA_CHANNELS), "default": "BMI"},
                },
                "returns": "job_receipt",
            },
            "filter_and_image": {
                "description": "Filter sample liquid onto membrane and image subvisible particles.",
                "arguments": {
                    "wells": {"type": "list[str] | None"},
                    "filter_volume_ul": {"unit": "uL", "range": [10.0, 200.0], "default": 50.0},
                    "channels": {"type": "list[str]", "default": ["BMI", "FMM_ThT"]},
                    "min_size_um": {"unit": "um", "range": [1.0, 25.0], "default": 2.0},
                },
                "returns": "job_receipt",
            },
        },
        "returns": {
            "acquire_blank_background": "Calibrated well count and mapped membrane background object counts.",
            "filter_and_image": (
                "Per-well status, background_subtracted, saturation_warning, membrane_coverage_fraction, "
                "total_counts, counts_per_ml, size_bins, mean_ecd_um, and FMM fluorescence intensities."
            ),
        },
        "errors": {
            "DoorOpen": "Door is open while starting blank imaging or filter_and_image.",
            "DoorClosed": "Door is closed while loading or unloading a plate.",
            "SlotEmpty": "plate_nest has no seated 96-well plate.",
            "WrongFormat": "Carrier is not an SBS 96-well microplate.",
            "InvalidParameter": "Parameter type, range, channel, or well name is invalid.",
        },
    },
}


def manual(asset: str) -> dict[str, Any]:
    """Return structured operator manual dictionary for a Wave R2 characterization asset."""
    key = _check_nonempty_str(asset, name="asset")
    if key not in _MANUAL_DATA:
        raise ValueError(f"Unknown Wave R2 asset {key!r}; expected one of {SIMREADY_R2_ASSETS}")
    return deepcopy(_MANUAL_DATA[key])


def manual_text(asset: str) -> str:
    """Return formatted JSON operator manual string for a Wave R2 characterization asset."""
    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


__all__ = [
    "ASSETS",
    "AURA_CHANNELS",
    "AURA_SLOTS",
    "CARTERRA_CHIP_TYPES",
    "CARTERRA_SLOTS",
    "LABCHIP_CHIP_TYPES",
    "LABCHIP_SLOTS",
    "PARAMETERS",
    "SIMREADY_R2_ADAPTER_CLASSES",
    "SIMREADY_R2_ASSETS",
    "SIMREADY_R2_DECLARED_ERRORS",
    "SIMREADY_R2_ERROR_DESCRIPTIONS",
    "SimReadyR2AdapterError",
    "WorldCarterraLSAAdapter",
    "WorldHaloAuraPlusAdapter",
    "WorldLabChipGXIITouchAdapter",
    "attach_simready_r2_to_world",
    "build_simready_r2_station",
    "create_simready_r2_adapter",
    "manual",
    "manual_text",
]
