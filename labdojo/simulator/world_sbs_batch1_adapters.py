"""Unified LabWorld adapters for Wave S1 Batch 1 SBS-native Unchained Labs instruments.

Provides three ANSI/SLAS SBS 96-well native adapters sharing one ``LabWorld``,
one ``UnifiedLabClock``, and one ``LineageLog``:

1. ``WorldSunscreenAdapter`` (``unchained_sunscreen``):
   High-throughput 96-well microfluidic LNP formulation platform reusing the
   ``NanoAssemblr`` physics kernel (``IGNITE_SIZE``, ``IGNITE_PDI``,
   ``IGNITE_EE``), adding line priming and cross-formulation wash-circuit
   anti-contamination physics with zero 0-time pre-check truth oracles,
   <= 1e-9 four-dimensional conservation, and strict S2 DualView isolation.
2. ``WorldLunaticAdapter`` (``unchained_lunatic``):
   96-well 2 uL microvolume UV/Vis spectrophotometer supporting standard
   (0.5 mm) and high-concentration dual fixed pathlength (0.7 / 0.1 mm,
   0.03 to 275 OD) modes, reusing the ``MicrovolumeUV`` spectral and
   260/280, 260/230 kernel with exact 2 uL lineage/conservation accounting.
3. ``WorldStunnerAdapter`` (``unchained_stunner``):
   96-well 2 uL combined UV/Vis + DLS/SLS (RADLS 660 nm) platform reusing both
   the ``MicrovolumeUV`` UV kernel (with turbidity deconvolution) and the
   ``DynaPro`` LIPID/PROTEIN DLS/SLS kernel to quantify cargo, Z-average size,
   PDI, and aggregation signals that distinguish unwashed fouled LNP runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp, isfinite, log10
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import lineage as lin
from labdojo.simulator import nucleic_acid_devices as nad
from labdojo.simulator import rna_workflow
from labdojo.simulator import sample_state as ss
from labdojo.simulator import sample_types as st
from labdojo.simulator.biophysics.constants import PROTEIN
from labdojo.simulator.biophysics.instruments_optical import species as biophysics_species
from labdojo.simulator.biophysics.runtime import eta_water_mpa_s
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
from labdojo.simulator.physchem.constants import (
    CARGO,
    CARGO_IN,
    ETHANOL,
    LIPID,
)
from labdojo.simulator.physchem.instruments_process import (
    IGNITE_EE,
    IGNITE_PDI,
    IGNITE_SIZE,
)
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
# Constants, Parameter Registry Table, and Declared Errors
# ---------------------------------------------------------------------------

SBS_BATCH1_ASSETS: tuple[str, ...] = (
    "unchained_sunscreen",
    "unchained_lunatic",
    "unchained_stunner",
)

SUNSCREEN_SLOTS: tuple[str, ...] = (
    "aqueous_plate",
    "organic_plate",
    "collection_plate",
    "dilution_plate",
)
LUNATIC_SLOTS: tuple[str, ...] = ("tray",)
STUNNER_SLOTS: tuple[str, ...] = ("tray",)

_SPEC_DOC_REF = "docs/design/sbs_plate_assets_spec.md"
_SUNSCREEN_SPEC_SRC = f"Unchained Labs Sunscreen Official Brochure ({_SPEC_DOC_REF} sec 2.1)"
_LUNATIC_SPEC_SRC = f"Unchained Labs Lunatic Official Brochure ({_SPEC_DOC_REF} sec 2.2)"
_STUNNER_SPEC_SRC = f"Unchained Labs Stunner Official Brochure ({_SPEC_DOC_REF} sec 2.3)"

PARAMETERS: dict[str, dict[str, Any]] = {
    # --- Unchained Labs Sunscreen ---
    "sunscreen.tfr_range_ml_min": {
        "range": [0.1, 30.0],
        "unit": "mL/min",
        "evidence": "spec",
        "source": _SUNSCREEN_SPEC_SRC,
        "affects": "Sunscreen 总流速（TFR）合法运行区间",
    },
    "sunscreen.frr_range": {
        "range": [1.0, 5.0],
        "unit": "1",
        "evidence": "spec",
        "source": _SUNSCREEN_SPEC_SRC,
        "affects": "Sunscreen 水相/有机相流速比（FRR）合法运行区间",
    },
    "sunscreen.min_input_volume_ul": {
        "value": 105.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _SUNSCREEN_SPEC_SRC,
        "affects": "Sunscreen 单配方含死体积最小输入量",
    },
    "sunscreen.max_collection_volume_ul": {
        "value": 2000.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _SUNSCREEN_SPEC_SRC,
        "affects": "Sunscreen 单孔最大收集体积",
    },
    "sunscreen.seconds_per_formulation": {
        "value": 210.0,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_SUNSCREEN_SPEC_SRC}; 3 to 4 min/sample (< 6 h for 96 formulations)",
        "affects": "Sunscreen 单配方标称耗时",
    },
    "sunscreen.wash_cycle_duration_s": {
        "value": 25.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Microfluidic Sunny chip solvent flush timing [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Sunscreen 单次芯片洗路耗时",
    },
    "sunscreen.prime_duration_s": {
        "value": 30.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"Microfluidic line priming duration [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Sunscreen 管路预充耗时",
    },
    "sunscreen.unprimed_size_mult": {
        "value": 1.30,
        "unit": "1",
        "evidence": "assumption",
        "source": f"sunscreen.unprimed_bubble_pdi_penalty & size shift without priming [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未预充运行导致的 LNP 粒径放大倍数",
    },
    "sunscreen.unprimed_pdi_penalty": {
        "value": 0.14,
        "unit": "1",
        "evidence": "assumption",
        "source": f"sunscreen.unprimed_bubble_pdi_penalty [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未预充运行导致的气泡致 PDI 劣化增量",
    },
    "sunscreen.unprimed_ee_factor": {
        "value": 0.80,
        "unit": "1",
        "evidence": "assumption",
        "source": f"Unprimed microfluidic air-slug encapsulation drop [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "未预充运行导致的包封率衰减系数",
    },
    "sunscreen.carryover_size_penalty": {
        "value": 0.35,
        "unit": "1",
        "evidence": "assumption",
        "source": f"sunscreen.carryover_between_formulations size degradation per fouling unit [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "跨配方未洗路时每级残留污染导致的粒径增幅",
    },
    "sunscreen.carryover_pdi_penalty": {
        "value": 0.18,
        "unit": "1",
        "evidence": "assumption",
        "source": f"sunscreen.carryover_between_formulations PDI broadening per fouling unit [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "跨配方未洗路时每级残留污染导致的 PDI 增宽",
    },
    "sunscreen.carryover_ee_penalty": {
        "value": 0.22,
        "unit": "1",
        "evidence": "assumption",
        "source": f"sunscreen.carryover_between_formulations EE loss per fouling unit [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "跨配方未洗路时每级残留污染导致的包封率折损",
    },
    # --- Unchained Labs Lunatic ---
    "lunatic.sample_volume_ul": {
        "value": 2.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "Lunatic 96 孔微流控板单孔消耗样量",
    },
    "lunatic.standard_path_mm": {
        "value": 0.5,
        "unit": "mm",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "Lunatic 标准板固定光程",
    },
    "lunatic.high_long_path_mm": {
        "value": 0.7,
        "unit": "mm",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "High Lunatic 双光程板长光程",
    },
    "lunatic.high_short_path_mm": {
        "value": 0.1,
        "unit": "mm",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "High Lunatic 双光程板短光程",
    },
    "lunatic.min_equivalent_od": {
        "value": 0.03,
        "unit": "OD",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "Lunatic 等效 10 mm 吸光度检出下限",
    },
    "lunatic.standard_max_equivalent_od": {
        "value": 40.0,
        "unit": "OD",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "Lunatic 标准板（0.5 mm）等效 10 mm 吸光度上限",
    },
    "lunatic.high_max_equivalent_od": {
        "value": 275.0,
        "unit": "OD",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "High Lunatic 双光程板（0.1/0.7 mm）等效 10 mm 吸光度上限",
    },
    "lunatic.precision_cv": {
        "value": 0.01,
        "unit": "1",
        "evidence": "spec",
        "source": _LUNATIC_SPEC_SRC,
        "affects": "Lunatic 吸光度/浓度相对精密度",
    },
    "lunatic.noise_floor_od": {
        "value": 0.001,
        "unit": "OD",
        "evidence": "spec",
        "source": f"{_LUNATIC_SPEC_SRC}; consistent with 0.001 OD fixed-path precision",
        "affects": "Lunatic 固定微流控光程底噪",
    },
    "lunatic.seconds_per_well_standard": {
        "value": 3.125,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_LUNATIC_SPEC_SRC}; ~5 min per 96-well standard plate",
        "affects": "Lunatic 标准板单孔读取耗时",
    },
    "lunatic.seconds_per_well_high": {
        "value": 6.25,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_LUNATIC_SPEC_SRC}; ~10 min per 96-well high-concentration plate",
        "affects": "High Lunatic 双光程板单孔读取耗时",
    },
    "lunatic.turbidity_deconvolution_residual": {
        "value": 0.004,
        "unit": "OD",
        "evidence": "assumption",
        "source": f"lunatic.turbidity_deconvolution_residual [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "高浊度体系下 Lunatic 光谱解卷积残差标准差",
    },
    # --- Unchained Labs Stunner ---
    "stunner.sample_volume_ul": {
        "value": 2.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _STUNNER_SPEC_SRC,
        "affects": "Stunner 96 孔微流控板单孔消耗样量",
    },
    "stunner.long_path_mm": {
        "value": 0.7,
        "unit": "mm",
        "evidence": "spec",
        "source": _STUNNER_SPEC_SRC,
        "affects": "Stunner 微流控板长固定光程",
    },
    "stunner.short_path_mm": {
        "value": 0.1,
        "unit": "mm",
        "evidence": "spec",
        "source": _STUNNER_SPEC_SRC,
        "affects": "Stunner 微流控板短固定光程",
    },
    "stunner.max_equivalent_od": {
        "value": 275.0,
        "unit": "OD",
        "evidence": "spec",
        "source": _STUNNER_SPEC_SRC,
        "affects": "Stunner 等效 10 mm UV/Vis 吸光度上限",
    },
    "stunner.dls_diameter_range_nm": {
        "range": [0.3, 1000.0],
        "unit": "nm",
        "evidence": "spec",
        "source": _STUNNER_SPEC_SRC,
        "affects": "Stunner DLS 流体力学粒径量程",
    },
    "stunner.dls_size_cv": {
        "value": 0.015,
        "unit": "1",
        "evidence": "spec",
        "source": f"{_STUNNER_SPEC_SRC}; size accuracy +-2%",
        "affects": "Stunner DLS 流体力学粒径测量重复性",
    },
    "stunner.seconds_per_well_uv": {
        "value": 7.5,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_STUNNER_SPEC_SRC}; 10 to 12 min per 96-well UV/Vis plate",
        "affects": "Stunner 纯 UV/Vis 模式单孔耗时",
    },
    "stunner.seconds_per_well_uv_dls": {
        "value": 37.5,
        "unit": "s",
        "evidence": "spec",
        "source": f"{_STUNNER_SPEC_SRC}; ~60 min per 96-well UV/Vis + DLS plate",
        "affects": "Stunner UV/Vis + DLS 模式单孔耗时",
    },
    "stunner.dls_pdi_noise_sd": {
        "value": 0.008,
        "unit": "1",
        "evidence": "assumption",
        "source": f"stunner.dls_pdi_noise_sd [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Stunner DLS 多分散指数 PDI 重复测量标准差",
    },
    "stunner.lnp_turbidity_uv_correction_bias": {
        "value": 0.006,
        "unit": "OD",
        "evidence": "assumption",
        "source": f"stunner.lnp_turbidity_uv_correction_bias [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Stunner 散射扣减后对 LNP 内部核酸 UV 定量的残余偏置尺度",
    },
    "stunner.low_concentration_dls_floor_mg_ml": {
        "value": 0.02,
        "unit": "mg/mL",
        "evidence": "assumption",
        "source": f"stunner.low_concentration_dls_floor_mg_ml [uncalibrated_physics; ref {_SPEC_DOC_REF}]",
        "affects": "Stunner 低散射样品 DLS 信噪比失效临界浓度",
    },
}


def _pval(name: str) -> Any:
    entry = PARAMETERS[name]
    return entry["value"] if "value" in entry else entry["range"]


SBS_BATCH1_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType(
    {
        "PositionOccupied": "The instrument slot already holds a carrier.",
        "CarrierMissing": "The instrument slot is empty or does not hold the expected carrier.",
        "PositionUnknown": "The named slot does not belong to this instrument.",
        "WrongFormat": "The carrier format is not accepted by this instrument slot (requires ANSI/SLAS SBS 96-well plate).",
        "DoorClosed": "The instrument door or tray is closed; open access before moving plates.",
        "DoorOpen": "The instrument door or tray is open; close access before running.",
        "DeviceBusy": "The instrument is currently running an active job.",
        "DeviceFaulted": "The instrument is faulted; call recover first.",
        "NoActiveJob": "The instrument has no active job to cancel.",
        "InvalidParameter": "One or more method parameters or well selections are invalid.",
        "CapacityExceeded": "The commanded collection volume exceeds the declared carrier well capacity.",
        "CommandRejected": "The operation is not permitted in the current instrument state.",
    }
)


class SBSBatch1AdapterError(DeviceFault):
    """Declared refusal for Wave S1 Batch 1 SBS adapters."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        code = error_id if error_id in SBS_BATCH1_DECLARED_ERRORS else "CommandRejected"
        super().__init__(code, message, fix)
        self.fields = {"error_id": code, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


# ---------------------------------------------------------------------------
# Shared Helpers (Lineage, Conservation, Optical/DLS Reused Kernels)
# ---------------------------------------------------------------------------

def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0.0):
        raise SBSBatch1AdapterError(
            "InvalidParameter",
            f"{name} must be a positive finite number, got {value!r}",
            f"provide a positive finite value for {name}",
        )
    return float(value)


def _check_nonnegative_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value >= 0.0):
        raise SBSBatch1AdapterError(
            "InvalidParameter",
            f"{name} must be a nonnegative finite number, got {value!r}",
            f"provide a nonnegative finite value for {name}",
        )
    return float(value)


def _check_well_list(carrier: Carrier, wells: Sequence[str], *, allow_duplicates: bool = False) -> tuple[str, ...]:
    if isinstance(wells, (str, bytes)) or not isinstance(wells, Sequence) or not wells:
        raise SBSBatch1AdapterError(
            "InvalidParameter",
            "wells must be a non-empty sequence of well names",
            "pass one or more declared well names such as ['A1']",
        )
    result: list[str] = []
    seen: set[str] = set()
    for wn in wells:
        if not isinstance(wn, str) or not carrier.format_spec.has_well(wn):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"well {wn!r} is not valid for carrier {carrier.id!r} ({carrier.format})",
                "specify valid well coordinates declared by the loaded SBS plate",
            )
        if not allow_duplicates and wn in seen:
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"duplicate well {wn!r} in selection",
                "specify distinct well names",
            )
        seen.add(wn)
        result.append(wn)
    return tuple(result)


def _record_waste_receipts(
    log: lin.LineageLog,
    event_seq: int,
    node_id: str,
    *,
    waste_comps: Mapping[str, ss.ComponentState],
    waste_dye_nmol: float,
) -> None:
    if waste_comps:
        lin.record_component_mapping_receipts(log, event_seq, node_id, "waste", ss.components(waste_comps))
    if waste_dye_nmol > 0.0:
        log.record_component_receipt(event_seq, node_id, "waste", ss.DYE, "nmol", float(waste_dye_nmol))


def _extract_cargo_mg(components: Mapping[str, ss.ComponentState]) -> tuple[float, float]:
    """Return ``(cargo_mg, nucleic_ng_total)`` from physchem CARGO/CARGO_IN or nucleic acid components."""
    cargo_mg = 0.0
    for cname in (CARGO, CARGO_IN):
        item = components.get(cname)
        if item is not None:
            cargo_mg += float(item.amount)
    nucleic_ng = 0.0
    for cname in (nad.DNA, st.DNA, rna_workflow.TOTAL_RNA, rna_workflow.REPORTER_RNA, rna_workflow.SPIKE_RNA):
        item = components.get(cname)
        if item is not None:
            nucleic_ng += float(item.amount)
    total_mg = cargo_mg + nucleic_ng * 1e-6
    return total_mg, nucleic_ng


def _uv_signals_for_well(well: Well) -> dict[int, float]:
    """Reuse ``MicrovolumeUV`` spectral absorbance physics, extending cleanly to physchem CARGO/CARGO_IN."""
    wavelengths = tuple(dict.fromkeys((*(int(nm) for nm in nad.value("uv.spectral_wavelengths_nm")), 320)))
    dna_spectrum = ss.spectrum("uv_dsDNA")
    signals: dict[int, float] = {}
    dna_ng_ul = nad.concentration_ng_ul(well)
    for nm in wavelengths:
        terms = ss.absorbance_terms(well, nm)
        dna_term = dna_spectrum.at(nm) * dna_ng_ul if nm in (230, 260, 280) else 0.0
        sig = dna_term + sum(coeff * conc for _, coeff, conc in terms)
        signals[nm] = float(sig)

    # Polyanionic synthetic cargo (CARGO / CARGO_IN in mg) carries RNA-like 260 nm absorbance
    # (1 OD at 10 mm == 40 ng/uL == 0.04 mg/mL -> 25 OD per mg/mL at 260 nm, 260/280 ~= 2.0, 260/230 ~= 2.1).
    if well.volume_ul > 0.0:
        cargo_mg = float(well.amount(CARGO)) + float(well.amount(CARGO_IN))
        if cargo_mg > 0.0:
            cargo_ng_ul = (cargo_mg * 1e6) / float(well.volume_ul)
            a260_cargo = cargo_ng_ul / float(nad.value("uv.rna_factor"))
            rel_shape = {230: 1.0 / 2.1, 260: 1.0, 280: 1.0 / 2.0, 320: 0.0}
            for nm in wavelengths:
                signals[int(nm)] = signals.get(int(nm), 0.0) + a260_cargo * rel_shape.get(int(nm), 0.0)
    return signals


def _lnp_turbidity_signals(well: Well) -> dict[int, float]:
    """Rayleigh/Mie scattering background OD (10 mm equivalent) contributed by LNP lipid particles."""
    lipid = well.components.get(LIPID)
    if lipid is None or float(lipid.amount) <= 0.0 or well.volume_ul <= 0.0:
        return {230: 0.0, 260: 0.0, 280: 0.0, 320: 0.0}
    z_avg = float(lipid.properties.get("z_average_nm", 80.0)) or 80.0
    pdi = float(lipid.properties.get("pdi", 0.12)) or 0.12
    conc_mg_ml = float(lipid.amount) / max(float(well.volume_ul) / 1000.0, 1e-12)
    # 320 nm scattering baseline grows strongly with particle size and aggregation (PDI).
    od_320 = min(18.0, 0.015 * conc_mg_ml * ((z_avg / 80.0) ** 3) * (1.0 + 2.5 * max(0.0, pdi - 0.12)))
    return {
        nm: od_320 * ((320.0 / float(nm)) ** 3.2)
        for nm in (230, 260, 280, 320)
    }


def _select_and_measure_uv_path(
    rng: Random,
    signals_10mm: Mapping[int, float],
    *,
    long_path_mm: float,
    short_path_mm: float | None,
    max_equivalent_od: float,
    noise_floor_od: float,
    precision_cv: float,
) -> tuple[float, dict[int, float], bool]:
    """Measure fixed microfluidic path(s) in 10 mm equivalent OD without moving parts."""
    eff_short = short_path_mm if short_path_mm is not None else long_path_mm
    physical_ceiling = max_equivalent_od * (eff_short / 10.0)

    def _read_path(path_mm: float) -> tuple[dict[int, float], bool]:
        scale = path_mm / 10.0
        measured_phys: dict[int, float] = {}
        for nm, eq_sig in signals_10mm.items():
            phys = max(0.0, float(eq_sig) * scale)
            sd = max(noise_floor_od, min(phys, physical_ceiling) * precision_cv)
            measured_phys[int(nm)] = max(0.0, phys + rng.gauss(0.0, sd))
        sat = max(measured_phys.values(), default=0.0) > physical_ceiling + 1e-12
        eq_out = {nm: min(val, physical_ceiling) / scale for nm, val in measured_phys.items()}
        return eq_out, sat

    path_used = long_path_mm
    measured, saturated = _read_path(long_path_mm)
    if saturated and short_path_mm is not None and short_path_mm < long_path_mm:
        path_used = short_path_mm
        measured, saturated = _read_path(short_path_mm)
    return path_used, measured, saturated


# ---------------------------------------------------------------------------
# Shared Base Class for Wave S1 Batch 1 Adapters
# ---------------------------------------------------------------------------

@dataclass
class _ActiveBatch1Job:
    job_id: str
    op: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    plan: dict[str, Any]
    public_params: dict[str, Any]
    settled: bool = False


class _WorldSBSBatch1Base:
    """Shared lifecycle, DualView, CarrierHost, and CarrierSlotGuard plumbing for Batch 1."""

    ASSET_ID: str = ""
    LABEL: str = ""
    SLOTS: tuple[str, ...] = ()
    ACCESS_FIELD: str = "tray_open"

    def __init__(
        self,
        device_id: str,
        *,
        world: LabWorld | None = None,
        seed: Any = None,
        temperature_c: float = 22.0,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = self.ASSET_ID
        self._explicit_seed = seed
        self._seed = seed if seed is not None else (world.seed if world is not None else 0)
        self._rng = Random(f"{self._seed}:{self._device_id}:{self._asset_id}")
        self._temperature_c = float(temperature_c)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._access_open: bool = False
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )
        self._capabilities: dict[str, SlotCapability] = {
            sid: SlotCapability(
                slot_id=sid,
                accepted_formats=("microplate_96",),
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=True,
                access_field=self.ACCESS_FIELD,
                description=f"{self.LABEL} ANSI/SLAS SBS 96-well {sid} slot",
            )
            for sid in self.SLOTS
        }
        self._positions: dict[str, str | None] = {sid: None for sid in self.SLOTS}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveBatch1Job | None = None
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._waste_volume_ul: float = 0.0
        self._waste_dye_nmol: float = 0.0
        self._waste_components: dict[str, float] = {}
        self._waste_events: list[dict[str, Any]] = []
        self._consumable_ledger: dict[str, float] = {}
        self._conditions = conditions if conditions is not None else self._current_conditions
        self._init_instrument_state()
        if world is not None:
            self.attach(world)

    def _init_instrument_state(self) -> None:
        pass

    def _current_conditions(self, *_args: Any) -> Conditions:
        return Conditions(temperature_c=self._temperature_c)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SBSBatch1AdapterError(
                "CommandRejected",
                f"{self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if self._explicit_seed is None and self._seed != world.seed and self._job_seq == 0:
            self._seed = world.seed
            self._rng = Random(f"{self._seed}:{self._device_id}:{self._asset_id}")
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SBSBatch1AdapterError(
                    "CommandRejected",
                    f"world already registered another device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, sid) for sid in self.SLOTS)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise SBSBatch1AdapterError(
                "CommandRejected",
                f"{self._device_id!r} is not attached to a LabWorld",
                "call attach(world) first",
            )
        return self._world

    def _require_idle(self) -> LabWorld:
        world = self._require_world()
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch1AdapterError("DeviceBusy", f"{self._device_id} is running an active job", "wait or cancel first")
        if self._state == "faulted":
            raise SBSBatch1AdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover() first")
        return world

    def _require_access_closed(self) -> None:
        if self._access_open:
            raise SBSBatch1AdapterError(
                "DoorOpen",
                f"{self._device_id} access ({self.ACCESS_FIELD}) is open",
                "close door or tray before running",
            )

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
    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_keys if self.attached else ()

    @property
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(dict(self._positions))

    def position_names(self) -> tuple[str, ...]:
        return self.SLOTS

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[sid] for sid in self.SLOTS)

    def _resolve_slot_id(self, slot_id: str) -> str:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise SBSBatch1AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.SLOTS)}",
            )
        return slot_id

    def carrier_at(self, slot_id: str) -> str | None:
        sid = self._resolve_slot_id(slot_id)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, sid))
        return self._positions[sid]

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise SBSBatch1AdapterError(
                "CarrierMissing",
                f"{self._device_id} slot {sid!r} is empty",
                f"load a compatible SBS microplate_96 into ({self._device_id!r}, {sid!r}) first",
            )
        return world.get_carrier(cid)

    # --- CarrierSlotGuard & CarrierHost ---

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.footprint != "sbs":
            raise SBSBatch1AdapterError(
                "WrongFormat",
                f"{self._device_id}:{sid} requires SBS footprint ('sbs'), got {carrier.footprint!r}",
                "load an ANSI/SLAS SBS 96-well microplate",
            )
        if self._positions[sid] is not None:
            raise SBSBatch1AdapterError(
                "PositionOccupied",
                f"{self._device_id}:{sid} already holds carrier {self._positions[sid]!r}",
                "unload the current carrier before loading another",
            )
        check_station_load_guard(self._device_id, cap, self.inspect(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        occupant = self._positions[sid]
        if occupant is None:
            raise SBSBatch1AdapterError(
                "CarrierMissing",
                f"{self._device_id}:{sid} is empty",
                "verify carrier slot before unloading",
            )
        if occupant != carrier.carrier_id:
            raise SBSBatch1AdapterError(
                "CarrierMissing",
                f"{self._device_id}:{sid} holds {occupant!r}, not {carrier.carrier_id!r}",
                "verify carrier slot before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self.inspect(), carrier)

    def place(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        self.check_load(slot_id, carrier)
        self._positions[slot_id] = carrier.carrier_id

    def remove(self, slot_id: str) -> CarrierDescriptor:
        sid = self._resolve_slot_id(slot_id)
        cid = self._positions[sid]
        if cid is None:
            raise SBSBatch1AdapterError(
                "CarrierMissing",
                f"{self._device_id} slot {sid!r} is empty",
                "cannot remove a carrier from an empty slot",
            )
        desc = (
            CarrierDescriptor.from_carrier(self._world.get_carrier(cid))
            if (self._world is not None and self._world.has_carrier(cid))
            else CarrierDescriptor(
                carrier_id=cid,
                format="microplate_96",
                category="plate",
                label="",
                sealed=False,
                well_count=96,
                well_capacity_ul=200.0,
                well_area_mm2=34.8,
                well_names=(),
                footprint="sbs",
            )
        )
        self.check_unload(sid, desc)
        self._positions[sid] = None
        return desc

    # --- Access & Lifecycle ---

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch1AdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = True
        return {self.ACCESS_FIELD: True, "device_id": self._device_id}

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SBSBatch1AdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = False
        return {self.ACCESS_FIELD: False, "device_id": self._device_id}

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SBSBatch1AdapterError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def _admit_job(
        self,
        *,
        op: str,
        duration_s: float,
        plan: dict[str, Any],
        public_params: dict[str, Any],
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_world()
        dur_s = _check_positive_finite(duration_s, name="duration_s")
        dur_us = seconds_to_us(dur_s, name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise SBSBatch1AdapterError("InvalidParameter", "job deadline exceeds MAX_TIME_US", "reduce workload")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        self._job_seq += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}/{op}-{self._job_seq}"
        ctx = _ActiveBatch1Job(
            job_id=jid,
            op=op,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            plan=deepcopy(plan),
            public_params=deepcopy(public_params),
        )
        self._active_job = ctx
        self._state = "running"
        self._last_step_s = max(self._last_step_s, started_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
        )
        rec = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(rec)
        self._job_ledger[jid] = {**deepcopy(rec), "truth": {}}
        return rec

    def _build_receipt(
        self,
        ctx: _ActiveBatch1Job,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        result: dict[str, Any] | None,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        fin_s = us_to_seconds(finished_us) if finished_us is not None else None
        el_us = (finished_us - ctx.started_us) if finished_us is not None else None
        return _copy_plain_public_value(
            {
                "ok": ok,
                "job_id": ctx.job_id,
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "op": ctx.op,
                "status": status,
                "started_s": ctx.started_s,
                "expected_finish_s": ctx.deadline_s,
                "finished_s": fin_s,
                "elapsed_s": us_to_seconds(el_us) if el_us is not None else None,
                "parameters": deepcopy(ctx.public_params),
                "result": deepcopy(result) if result is not None else None,
                "error": error,
            },
            path=f"{self._asset_id}.{self._device_id}.receipt",
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch1Job,
        *,
        finished_s: float,
        cancelled: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        raise NotImplementedError

    def _settle_ctx(
        self,
        ctx: _ActiveBatch1Job,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        finished_s = us_to_seconds(finished_us)
        pub_result: dict[str, Any] | None = None
        hid_truth: dict[str, Any] = {}
        if status != "failed":
            pub_result, hid_truth = self._execute_settled_job(
                ctx,
                finished_s=finished_s,
                cancelled=(status in ("cancelled", "stopped")),
            )
        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, finished_s)
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or f"{self._asset_id}_fault"
        else:
            self._state = "idle"
            self._fault_code = None
        rec = self._build_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=pub_result,
            finished_us=finished_us,
            error=error,
        )
        self._public_jobs[ctx.job_id] = deepcopy(rec)
        self._job_ledger[ctx.job_id] = {**deepcopy(rec), "truth": deepcopy(hid_truth)}
        return rec

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise SBSBatch1AdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise SBSBatch1AdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise SBSBatch1AdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise SBSBatch1AdapterError("CommandRejected", f"unknown job_id {job_id!r}", "pass a valid job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def _acc_waste(
        self,
        *,
        time_s: float,
        job_id: str,
        op: str,
        volume_ul: float,
        dye_nmol: float,
        components: Mapping[str, ss.ComponentState],
    ) -> None:
        self._waste_volume_ul += float(volume_ul)
        self._waste_dye_nmol += float(dye_nmol)
        comp_map: dict[str, float] = {}
        for cname, item in components.items():
            amt = float(item.amount)
            comp_map[cname] = comp_map.get(cname, 0.0) + amt
            self._waste_components[cname] = self._waste_components.get(cname, 0.0) + amt
        if volume_ul > 0.0 or dye_nmol > 0.0 or comp_map:
            self._waste_events.append(
                {
                    "time_s": round(float(time_s), 6),
                    "job_id": job_id,
                    "op": op,
                    "volume_ul": round(float(volume_ul), 9),
                    "dye_nmol": round(float(dye_nmol), 9),
                    "components": {k: round(v, 9) for k, v in sorted(comp_map.items())},
                }
            )

    def _add_consumable(self, key: str, amount: float) -> None:
        val = float(amount)
        if val < 0.0 or not isfinite(val):
            raise ValueError(f"consumable increment must be finite nonnegative, got {val!r}")
        self._consumable_ledger[key] = self._consumable_ledger.get(key, 0.0) + val

    def waste_ledger(self) -> dict[str, Any]:
        return {
            "volume_ul": self._waste_volume_ul,
            "dye_nmol": self._waste_dye_nmol,
            "components": dict(self._waste_components),
            "events": deepcopy(self._waste_events),
        }

    def _extra_public_state(self) -> dict[str, Any]:
        return {}

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {}

    def inspect(self) -> dict[str, Any]:
        confirmed = {sid: self.carrier_at(sid) for sid in self.SLOTS}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self.LABEL,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_count": len(self.SLOTS),
            "slot_names": list(self.SLOTS),
            "accepted_formats": ["microplate_96"],
            self.ACCESS_FIELD: self._access_open,
            "confirmed_positions": confirmed,
            "occupied_positions": {k: v for k, v in confirmed.items() if v is not None},
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
            **self._extra_public_state(),
        }
        return _copy_plain_public_value(view, path=f"{self._asset_id}.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "consumable_ledger": {k: round(v, 6) for k, v in sorted(self._consumable_ledger.items())},
                "waste_ledger": self.waste_ledger(),
                "job_ledger": deepcopy(self._job_ledger),
                **self._extra_hidden_state(),
            },
        }


# ---------------------------------------------------------------------------
# 1. WorldSunscreenAdapter (Unchained Labs Sunscreen)
# ---------------------------------------------------------------------------

class WorldSunscreenAdapter(_WorldSBSBatch1Base):
    """Unified LabWorld adapter for Unchained Labs Sunscreen 96-well LNP formulation."""

    ASSET_ID = "unchained_sunscreen"
    LABEL = "Unchained Labs Sunscreen"
    SLOTS = SUNSCREEN_SLOTS
    ACCESS_FIELD = "door_open"

    def _init_instrument_state(self) -> None:
        self._lines_primed: bool = False
        self._wash_cycles_completed: int = 0
        self._formulations_completed: int = 0
        self._runs_since_wash: int = 0
        self._chip_fouling_index: float = 0.0
        self._last_formulation_truth: dict[str, dict[str, Any]] = {}

    open_door = _WorldSBSBatch1Base.open_access
    close_door = _WorldSBSBatch1Base.close_access

    def _extra_public_state(self) -> dict[str, Any]:
        return {
            "lines_primed": self._lines_primed,
            "wash_cycles_completed": self._wash_cycles_completed,
            "formulations_completed": self._formulations_completed,
            "runs_since_wash": self._runs_since_wash,
        }

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {
            "chip_fouling_index": round(self._chip_fouling_index, 4),
            "carryover_size_penalty": float(_pval("sunscreen.carryover_size_penalty")),
            "carryover_pdi_penalty": float(_pval("sunscreen.carryover_pdi_penalty")),
            "carryover_ee_penalty": float(_pval("sunscreen.carryover_ee_penalty")),
            "unprimed_size_mult": float(_pval("sunscreen.unprimed_size_mult")),
            "unprimed_pdi_penalty": float(_pval("sunscreen.unprimed_pdi_penalty")),
            "unprimed_ee_factor": float(_pval("sunscreen.unprimed_ee_factor")),
            "well_formulation_truth": deepcopy(self._last_formulation_truth),
        }

    def prime_system(self, *, volume_ul: float = 300.0, job_id: str | None = None) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed()
        vol_ul = _check_positive_finite(volume_ul, name="volume_ul")
        if vol_ul < 100.0 or vol_ul > 2500.0:
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"prime volume_ul ({vol_ul}) must be in [100.0, 2500.0] uL",
                "pass a prime volume between 100 and 2500 uL",
            )
        dur_s = float(_pval("sunscreen.prime_duration_s")) * max(1.0, vol_ul / 300.0)
        return self._admit_job(
            op="prime_system",
            duration_s=dur_s,
            plan={"volume_ul": vol_ul},
            public_params={"volume_ul": vol_ul},
            job_id=job_id,
        )

    def wash_circuit(
        self,
        *,
        wash_cycles: int = 2,
        solvent_volume_ul: float = 500.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed()
        if isinstance(wash_cycles, bool) or not isinstance(wash_cycles, int) or not 1 <= wash_cycles <= 10:
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"wash_cycles must be an integer in [1, 10], got {wash_cycles!r}",
                "specify between 1 and 10 wash cycles",
            )
        vol_ul = _check_positive_finite(solvent_volume_ul, name="solvent_volume_ul")
        dur_s = float(_pval("sunscreen.wash_cycle_duration_s")) * wash_cycles
        return self._admit_job(
            op="wash_circuit",
            duration_s=dur_s,
            plan={"wash_cycles": wash_cycles, "solvent_volume_ul": vol_ul},
            public_params={"wash_cycles": wash_cycles, "solvent_volume_ul": vol_ul},
            job_id=job_id,
        )

    def formulate_wells(
        self,
        wells: Sequence[str | Mapping[str, Any]],
        *,
        total_volume_ul: float = 200.0,
        total_flow_rate: float = 12.0,
        flow_rate_ratio: float = 3.0,
        dead_volume_ul: float = 40.0,
        dilution_ratio: float = 0.0,
        wash_between_wells: bool = False,
        emit_cargo_in: bool = False,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a 96-well LNP formulation batch using ONLY public pre-checks (no 0-time truth oracle)."""
        self._require_idle()
        self._require_access_closed()
        if isinstance(wells, (str, bytes)) or not isinstance(wells, Sequence) or not wells:
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                "wells must be a non-empty sequence of well names or recipe dicts",
                "pass one or more target well names or recipe specifications",
            )
        aq_carrier = self._confirmed_carrier("aqueous_plate")
        org_carrier = self._confirmed_carrier("organic_plate")
        col_carrier = self._confirmed_carrier("collection_plate")

        tfr_lo, tfr_hi = _pval("sunscreen.tfr_range_ml_min")
        frr_lo, frr_hi = _pval("sunscreen.frr_range")
        min_in = float(_pval("sunscreen.min_input_volume_ul"))
        max_col = float(_pval("sunscreen.max_collection_volume_ul"))

        needs_dilution = False
        parsed_steps: list[dict[str, Any]] = []
        seen_col_wells: set[str] = set()
        for idx, item in enumerate(wells):
            if isinstance(item, str):
                spec = {
                    "aqueous_well": item,
                    "organic_well": item,
                    "collection_well": item,
                    "dilution_well": item,
                    "total_volume_ul": total_volume_ul,
                    "total_flow_rate": total_flow_rate,
                    "flow_rate_ratio": flow_rate_ratio,
                    "dead_volume_ul": dead_volume_ul,
                    "dilution_ratio": dilution_ratio,
                }
            elif isinstance(item, Mapping):
                base_w = item.get("well")
                spec = {
                    "aqueous_well": item.get("aqueous_well", base_w),
                    "organic_well": item.get("organic_well", base_w),
                    "collection_well": item.get("collection_well", base_w),
                    "dilution_well": item.get("dilution_well", base_w),
                    "total_volume_ul": item.get("total_volume_ul", total_volume_ul),
                    "total_flow_rate": item.get("total_flow_rate", total_flow_rate),
                    "flow_rate_ratio": item.get("flow_rate_ratio", flow_rate_ratio),
                    "dead_volume_ul": item.get("dead_volume_ul", dead_volume_ul),
                    "dilution_ratio": item.get("dilution_ratio", dilution_ratio),
                }
            else:
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"wells[{idx}] must be a well name or recipe mapping",
                    "pass strings or mappings with well coordinates and recipe settings",
                )

            aq_w = str(spec["aqueous_well"])
            org_w = str(spec["organic_well"])
            col_w = str(spec["collection_well"])
            dil_w = str(spec["dilution_well"])
            if not aq_carrier.format_spec.has_well(aq_w):
                raise SBSBatch1AdapterError("InvalidParameter", f"invalid aqueous well {aq_w!r}", "use valid 96-well id")
            if not org_carrier.format_spec.has_well(org_w):
                raise SBSBatch1AdapterError("InvalidParameter", f"invalid organic well {org_w!r}", "use valid 96-well id")
            if not col_carrier.format_spec.has_well(col_w):
                raise SBSBatch1AdapterError("InvalidParameter", f"invalid collection well {col_w!r}", "use valid 96-well id")
            if col_w in seen_col_wells:
                raise SBSBatch1AdapterError("InvalidParameter", f"duplicate collection well {col_w!r}", "use distinct wells")
            seen_col_wells.add(col_w)

            tvol = _check_positive_finite(spec["total_volume_ul"], name=f"wells[{idx}].total_volume_ul")
            tfr = _check_positive_finite(spec["total_flow_rate"], name=f"wells[{idx}].total_flow_rate")
            frr = _check_positive_finite(spec["flow_rate_ratio"], name=f"wells[{idx}].flow_rate_ratio")
            dead = _check_nonnegative_finite(spec["dead_volume_ul"], name=f"wells[{idx}].dead_volume_ul")
            dil = _check_nonnegative_finite(spec["dilution_ratio"], name=f"wells[{idx}].dilution_ratio")
            if tvol < min_in or tvol > max_col:
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"total_volume_ul ({tvol}) must be in [{min_in}, {max_col}] uL",
                    "adjust total_volume_ul to Sunscreen spec bounds",
                )
            if not (tfr_lo <= tfr <= tfr_hi):
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"total_flow_rate ({tfr}) must be in [{tfr_lo}, {tfr_hi}] mL/min",
                    "adjust total_flow_rate to Sunscreen spec bounds",
                )
            if not (frr_lo <= frr <= frr_hi):
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"flow_rate_ratio ({frr}) must be in [{frr_lo}, {frr_hi}]",
                    "adjust flow_rate_ratio to Sunscreen spec bounds",
                )
            if dead >= tvol:
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"dead_volume_ul ({dead}) must be smaller than total_volume_ul ({tvol})",
                    "lower dead_volume_ul or increase total_volume_ul",
                )
            if dil > 10.0:
                raise SBSBatch1AdapterError(
                    "InvalidParameter",
                    f"dilution_ratio ({dil}) exceeds 10.0",
                    "set dilution_ratio in [0.0, 10.0]",
                )
            collected_ul = tvol - dead
            dil_ul = collected_ul * dil
            if collected_ul + dil_ul > col_carrier.well_capacity_ul + 1e-9:
                raise SBSBatch1AdapterError(
                    "CapacityExceeded",
                    f"commanded product ({collected_ul + dil_ul:.2f} uL) exceeds declared well capacity "
                    f"({col_carrier.well_capacity_ul:.2f} uL) of {col_carrier.id}",
                    "lower total_volume_ul/dilution_ratio or use a higher-capacity deep-well plate",
                )
            if dil > 0.0:
                needs_dilution = True
            parsed_steps.append(
                {
                    "aqueous_well": aq_w,
                    "organic_well": org_w,
                    "collection_well": col_w,
                    "dilution_well": dil_w,
                    "total_volume_ul": tvol,
                    "total_flow_rate": tfr,
                    "flow_rate_ratio": frr,
                    "dead_volume_ul": dead,
                    "dilution_ratio": dil,
                }
            )

        dil_cid: str | None = None
        if needs_dilution:
            dil_carrier = self._confirmed_carrier("dilution_plate")
            for step in parsed_steps:
                if step["dilution_ratio"] > 0.0 and not dil_carrier.format_spec.has_well(step["dilution_well"]):
                    raise SBSBatch1AdapterError(
                        "InvalidParameter",
                        f"invalid dilution well {step['dilution_well']!r}",
                        "use valid 96-well id on dilution_plate",
                    )
            dil_cid = dil_carrier.id

        per_well_s = float(_pval("sunscreen.seconds_per_formulation"))
        wash_s = float(_pval("sunscreen.wash_cycle_duration_s"))
        n_steps = len(parsed_steps)
        extra_wash_s = (wash_s * max(0, n_steps - 1)) if wash_between_wells else 0.0
        duration_s = per_well_s * n_steps + extra_wash_s
        return self._admit_job(
            op="formulate_wells",
            duration_s=duration_s,
            plan={
                "steps": parsed_steps,
                "aqueous_plate_id": aq_carrier.id,
                "organic_plate_id": org_carrier.id,
                "collection_plate_id": col_carrier.id,
                "dilution_plate_id": dil_cid,
                "wash_between_wells": bool(wash_between_wells),
                "emit_cargo_in": bool(emit_cargo_in),
            },
            public_params={
                "wells": [s["collection_well"] for s in parsed_steps],
                "wash_between_wells": bool(wash_between_wells),
                "step_count": n_steps,
            },
            job_id=job_id,
        )

    start_run = formulate_wells

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch1Job,
        *,
        finished_s: float,
        cancelled: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._require_world()
        plan = ctx.plan
        if ctx.op == "prime_system":
            if cancelled:
                return {"op": "prime_system", "lines_primed": self._lines_primed, "cancelled": True}, {}
            vol_ul = float(plan["volume_ul"])
            self._lines_primed = True
            self._add_consumable("prime_cycles", 1.0)
            self._add_consumable("prime_buffer_ml", vol_ul / 1000.0)
            return (
                {"op": "prime_system", "lines_primed": True, "primed_volume_ul": round(vol_ul, 4)},
                {"lines_primed": True, "primed_volume_ul": round(vol_ul, 4)},
            )

        if ctx.op == "wash_circuit":
            if cancelled:
                return {"op": "wash_circuit", "wash_cycles_completed": self._wash_cycles_completed, "cancelled": True}, {}
            cycles = int(plan["wash_cycles"])
            vol_ul = float(plan["solvent_volume_ul"])
            before_fouling = self._chip_fouling_index
            self._wash_cycles_completed += cycles
            self._runs_since_wash = 0
            self._chip_fouling_index = 0.0
            self._add_consumable("wash_cycles", float(cycles))
            self._add_consumable("wash_solvent_ml", (vol_ul * cycles) / 1000.0)
            return (
                {
                    "op": "wash_circuit",
                    "wash_cycles": cycles,
                    "wash_cycles_completed": self._wash_cycles_completed,
                    "solvent_volume_ul": round(vol_ul * cycles, 4),
                },
                {
                    "fouling_before": round(before_fouling, 4),
                    "fouling_after": 0.0,
                },
            )

        # formulate_wells
        if cancelled:
            return {"op": "formulate_wells", "wells": [], "cancelled": True}, {"cancelled": True}

        aq_carrier = world.get_carrier(plan["aqueous_plate_id"])
        org_carrier = world.get_carrier(plan["organic_plate_id"])
        col_carrier = world.get_carrier(plan["collection_plate_id"])
        dil_carrier = world.get_carrier(plan["dilution_plate_id"]) if plan["dilution_plate_id"] is not None else None
        wash_between = bool(plan["wash_between_wells"])
        emit_cargo_in = bool(plan["emit_cargo_in"])
        log = world.lineage

        pub_wells: list[dict[str, Any]] = []
        truth_wells: list[dict[str, Any]] = []
        total_waste_ul = 0.0
        total_waste_comps: dict[str, float] = {}

        for step_idx, step in enumerate(plan["steps"]):
            if step_idx > 0 and wash_between:
                self._wash_cycles_completed += 1
                self._runs_since_wash = 0
                self._chip_fouling_index = 0.0
                self._add_consumable("wash_cycles", 1.0)
                self._add_consumable("wash_solvent_ml", 0.5)

            aq_w = step["aqueous_well"]
            org_w = step["organic_well"]
            col_w = step["collection_well"]
            dil_w = step["dilution_well"]
            tvol = float(step["total_volume_ul"])
            tfr = float(step["total_flow_rate"])
            frr = float(step["flow_rate_ratio"])
            dead_ul = float(step["dead_volume_ul"])
            dil_ratio = float(step["dilution_ratio"])

            need_aq = tvol * frr / (1.0 + frr)
            need_org = tvol / (1.0 + frr)
            collected_ul = tvol - dead_ul
            dil_ul = collected_ul * dil_ratio

            if aq_w not in aq_carrier.plate.wells:
                aq_carrier.plate.wells[aq_w] = Well(0.0, 0.0)
            if org_w not in org_carrier.plate.wells:
                org_carrier.plate.wells[org_w] = Well(0.0, 0.0)
            if col_w not in col_carrier.plate.wells:
                col_carrier.plate.wells[col_w] = Well(0.0, 0.0)

            settled_aq = world.clock.settle_wells(aq_carrier.plate, (aq_w,))[aq_w]
            settled_org = world.clock.settle_wells(org_carrier.plate, (org_w,))[org_w]
            settled_col = world.clock.settle_wells(col_carrier.plate, (col_w,))[col_w]
            settled_dil: Well | None = None
            if dil_ul > 0.0 and dil_carrier is not None:
                if dil_w not in dil_carrier.plate.wells:
                    dil_carrier.plate.wells[dil_w] = Well(0.0, 0.0)
                settled_dil = world.clock.settle_wells(dil_carrier.plate, (dil_w,))[dil_w]

            aq_avail = max(0.0, float(settled_aq.volume_ul) - float(settled_aq.droplet_ul))
            org_avail = max(0.0, float(settled_org.volume_ul) - float(settled_org.droplet_ul))
            dil_avail = (
                max(0.0, float(settled_dil.volume_ul) - float(settled_dil.droplet_ul))
                if settled_dil is not None
                else 0.0
            )

            insufficient = (
                aq_avail + 1e-9 < need_aq
                or org_avail + 1e-9 < need_org
                or (dil_ul > 0.0 and dil_avail + 1e-9 < dil_ul)
            )
            overflows = (float(settled_col.volume_ul) + collected_ul + dil_ul) > (col_carrier.well_capacity_ul + 1e-9)
            if insufficient or overflows:
                world.clock.commit_settlements(aq_carrier.plate)
                world.clock.commit_settlements(org_carrier.plate)
                world.clock.commit_settlements(col_carrier.plate)
                if dil_carrier is not None and settled_dil is not None:
                    world.clock.commit_settlements(dil_carrier.plate)
                status_str = "capacity_exceeded" if overflows else "insufficient_sample"
                pub_wells.append(
                    {
                        "well": col_w,
                        "status": status_str,
                        "aqueous_volume_ul": 0.0,
                        "organic_volume_ul": 0.0,
                        "dilution_volume_ul": 0.0,
                        "waste_volume_ul": 0.0,
                        "collected_volume_ul": 0.0,
                        "ethanol_percent": 0.0,
                    }
                )
                truth_wells.append({"well": col_w, "status": status_str})
                continue

            # Exact proportional draw from aqueous & organic plates.
            aq_frac = min(1.0, need_aq / float(settled_aq.volume_ul)) if settled_aq.volume_ul > 0.0 else 0.0
            org_frac = min(1.0, need_org / float(settled_org.volume_ul)) if settled_org.volume_ul > 0.0 else 0.0
            aq_kept_c, aq_taken_c = ss.split(settled_aq.components, aq_frac)
            org_kept_c, org_taken_c = ss.split(settled_org.components, org_frac)
            aq_taken_dye = float(settled_aq.dye_nmol) * aq_frac
            org_taken_dye = float(settled_org.dye_nmol) * org_frac

            new_aq = replace(
                settled_aq,
                volume_ul=max(0.0, float(settled_aq.volume_ul) - need_aq),
                dye_nmol=max(0.0, float(settled_aq.dye_nmol) - aq_taken_dye),
                components=aq_kept_c,
            )
            new_org = replace(
                settled_org,
                volume_ul=max(0.0, float(settled_org.volume_ul) - need_org),
                dye_nmol=max(0.0, float(settled_org.dye_nmol) - org_taken_dye),
                components=org_kept_c,
            )

            mixed_comps = ss.combine(aq_taken_c, org_taken_c)
            mixed_dye = aq_taken_dye + org_taken_dye
            total_ul = need_aq + need_org

            # Reuse NanoAssemblr LNP physics equations directly.
            lipid_mg = float(mixed_comps[LIPID].amount) if LIPID in mixed_comps else 0.0
            cargo_mg, _ = _extract_cargo_mg(mixed_comps)
            lipid_mg_ml = lipid_mg / (need_org / 1000.0) if need_org > 0.0 else 0.0
            size = (
                IGNITE_SIZE["d_ref_nm"]
                * ((tfr / 12.0) ** -IGNITE_SIZE["tfr_exponent"])
                * ((frr / 3.0) ** -IGNITE_SIZE["frr_exponent"])
                * (max(lipid_mg_ml / 10.0, 0.05) ** IGNITE_SIZE["lipid_exponent"])
            )
            size *= exp(self._rng.gauss(0.0, IGNITE_SIZE["batch_cv"]))
            pdi = (
                IGNITE_PDI["floor"]
                + IGNITE_PDI["slow_mixing"] * exp(-tfr / IGNITE_PDI["tfr_scale"])
                + IGNITE_PDI["frr_term"] * (3.0 / frr)
            )
            np_ratio = (
                lipid_mg * IGNITE_EE["amine_umol_mg"] / (cargo_mg * IGNITE_EE["phosphate_umol_mg"])
                if cargo_mg > 0.0
                else 0.0
            )
            efficiency = (
                IGNITE_EE["maximum"] * (1.0 - exp(-np_ratio / IGNITE_EE["np_scale"]))
                if cargo_mg > 0.0
                else 0.0
            )

            # Unprimed & cross-formulation unwashed fouling penalties (hidden physics traps).
            unprimed_applied = not self._lines_primed
            if unprimed_applied:
                size *= float(_pval("sunscreen.unprimed_size_mult"))
                pdi += float(_pval("sunscreen.unprimed_pdi_penalty"))
                efficiency *= float(_pval("sunscreen.unprimed_ee_factor"))

            fouling_level = float(self._chip_fouling_index)
            carryover_fouled = fouling_level > 0.0
            if carryover_fouled:
                size *= 1.0 + float(_pval("sunscreen.carryover_size_penalty")) * fouling_level
                pdi += float(_pval("sunscreen.carryover_pdi_penalty")) * fouling_level
                efficiency *= max(0.25, 1.0 - float(_pval("sunscreen.carryover_ee_penalty")) * fouling_level)
            pdi = min(1.0, max(0.01, pdi))
            efficiency = min(1.0, max(0.0, efficiency))

            parts = dict(mixed_comps)
            if LIPID in parts:
                parts[LIPID] = replace(
                    parts[LIPID],
                    properties=ss.FrozenMap(
                        dict(parts[LIPID].properties)
                        | {"z_average_nm": round(size, 3), "pdi": round(pdi, 4)}
                    ),
                )
            if emit_cargo_in and (CARGO in parts or CARGO_IN in parts):
                c_total = (
                    (float(parts[CARGO].amount) if CARGO in parts else 0.0)
                    + (float(parts[CARGO_IN].amount) if CARGO_IN in parts else 0.0)
                )
                parts.pop(CARGO, None)
                parts.pop(CARGO_IN, None)
                if c_total > 0.0:
                    parts[CARGO] = ss.state(CARGO, c_total * (1.0 - efficiency))
                    parts[CARGO_IN] = ss.state(CARGO_IN, c_total * efficiency)

            product_comps = ss.components(parts)
            keep_frac = collected_ul / total_ul
            waste_comps, kept_comps = ss.split(product_comps, keep_frac)
            waste_ul = total_ul - collected_ul
            kept_dye = mixed_dye * keep_frac
            waste_dye = mixed_dye - kept_dye

            out_comps: Mapping[str, ss.ComponentState] = kept_comps
            out_dye = kept_dye
            new_dil: Well | None = None
            if dil_ul > 0.0 and dil_carrier is not None and settled_dil is not None:
                dil_frac = min(1.0, dil_ul / float(settled_dil.volume_ul)) if settled_dil.volume_ul > 0.0 else 0.0
                dil_kept_c, dil_taken_c = ss.split(settled_dil.components, dil_frac)
                dil_taken_dye = float(settled_dil.dye_nmol) * dil_frac
                new_dil = replace(
                    settled_dil,
                    volume_ul=max(0.0, float(settled_dil.volume_ul) - dil_ul),
                    dye_nmol=max(0.0, float(settled_dil.dye_nmol) - dil_taken_dye),
                    components=dil_kept_c,
                )
                out_comps = ss.combine(out_comps, dil_taken_c)
                out_dye += dil_taken_dye

            merged_col_comps = ss.combine(settled_col.components, out_comps)
            new_col = replace(
                settled_col,
                volume_ul=float(settled_col.volume_ul) + collected_ul + dil_ul,
                dye_nmol=float(settled_col.dye_nmol) + out_dye,
                components=merged_col_comps,
            )

            # Write back wells and record single-world LineageLog transform + waste.
            aq_carrier.plate.wells[aq_w] = new_aq
            org_carrier.plate.wells[org_w] = new_org
            if dil_carrier is not None and new_dil is not None:
                dil_carrier.plate.wells[dil_w] = new_dil

            if log is not None:
                aq_sid = lin.held(log, aq_carrier.id, aq_w, settled_aq, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                org_sid = lin.held(log, org_carrier.id, org_w, settled_org, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                inputs_arg: list[tuple[str, float]] = [(aq_sid, need_aq), (org_sid, need_org)]
                parents: list[str] = [aq_sid, org_sid]
                if dil_ul > 0.0 and dil_carrier is not None and settled_dil is not None:
                    dil_sid = lin.held(log, dil_carrier.id, dil_w, settled_dil, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                    inputs_arg.append((dil_sid, dil_ul))
                    parents.append(dil_sid)
                if settled_col.volume_ul > 0.0 or settled_col.components or settled_col.dye_nmol > 0.0:
                    col_prev_sid = lin.held(log, col_carrier.id, col_w, settled_col, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                    inputs_arg.append((col_prev_sid, float(settled_col.volume_ul)))
                    parents.append(col_prev_sid)
                prod_sid = log.new_node(tuple(dict.fromkeys(parents)), label=None, visible=log.agent_view)
                ev = log.record(
                    "transform",
                    instrument=self._device_id,
                    time_s=finished_s,
                    inputs=tuple(inputs_arg),
                    outputs=((prod_sid, (col_carrier.id, col_w), float(new_col.volume_ul)),),
                    params={
                        "op": "formulate_wells",
                        "job_id": ctx.job_id,
                        "well": col_w,
                        "total_flow_rate": tfr,
                        "flow_rate_ratio": frr,
                    },
                    loss_ul=waste_ul,
                )
                new_col = lin.tag(new_col, prod_sid)
                if new_col.components:
                    lin.record_component_mapping_receipts(log, ev.seq, prod_sid, "product", new_col.components, reference_well=new_col)
                _record_waste_receipts(log, ev.seq, prod_sid, waste_comps=waste_comps, waste_dye_nmol=waste_dye)

            col_carrier.plate.wells[col_w] = new_col
            world.clock.commit_settlements(aq_carrier.plate)
            world.clock.commit_settlements(org_carrier.plate)
            world.clock.commit_settlements(col_carrier.plate)
            if dil_carrier is not None and new_dil is not None:
                world.clock.commit_settlements(dil_carrier.plate)

            self._acc_waste(
                time_s=finished_s,
                job_id=ctx.job_id,
                op="formulate_wells",
                volume_ul=waste_ul,
                dye_nmol=waste_dye,
                components=waste_comps,
            )
            self._add_consumable("sunny_chip_runs", 1.0)
            total_waste_ul += waste_ul
            for cname, item in waste_comps.items():
                total_waste_comps[cname] = total_waste_comps.get(cname, 0.0) + float(item.amount)

            # Update post-run chip fouling state for subsequent unwashed formulations.
            self._formulations_completed += 1
            self._runs_since_wash += 1
            self._chip_fouling_index = min(3.0, self._chip_fouling_index + 1.0)

            ethanol_ul = float(new_col.amount(ETHANOL))
            eth_pct = (ethanol_ul / float(new_col.volume_ul) * 100.0) if new_col.volume_ul > 0.0 else 0.0
            pub_wells.append(
                {
                    "well": col_w,
                    "status": "ok",
                    "aqueous_volume_ul": round(need_aq, 4),
                    "organic_volume_ul": round(need_org, 4),
                    "dilution_volume_ul": round(dil_ul, 4),
                    "waste_volume_ul": round(waste_ul, 4),
                    "collected_volume_ul": round(collected_ul + dil_ul, 4),
                    "ethanol_percent": round(eth_pct, 3),
                }
            )
            w_truth = {
                "well": col_w,
                "status": "ok",
                "true_z_average_nm": round(size, 3),
                "true_pdi": round(pdi, 4),
                "encapsulation_efficiency": round(efficiency, 4),
                "np_ratio": round(np_ratio, 4),
                "unprimed_applied": unprimed_applied,
                "carryover_fouled": carryover_fouled,
                "fouling_level": round(fouling_level, 4),
            }
            truth_wells.append(w_truth)
            self._last_formulation_truth[col_w] = dict(w_truth)

        pub_result = {
            "op": "formulate_wells",
            "wash_between_wells": wash_between,
            "wells": pub_wells,
            "duration_s": round(ctx.planned_duration_s, 3),
        }
        hid_truth = {
            "wells": truth_wells,
            "waste_volume_ul": round(total_waste_ul, 9),
            "waste_components": {k: round(v, 9) for k, v in sorted(total_waste_comps.items())},
            "chip_fouling_index": round(self._chip_fouling_index, 4),
        }
        return pub_result, hid_truth


# ---------------------------------------------------------------------------
# 2. WorldLunaticAdapter (Unchained Labs Lunatic)
# ---------------------------------------------------------------------------

class WorldLunaticAdapter(_WorldSBSBatch1Base):
    """Unified LabWorld adapter for Unchained Labs Lunatic 96-well 2 uL UV/Vis."""

    ASSET_ID = "unchained_lunatic"
    LABEL = "Unchained Labs Lunatic"
    SLOTS = LUNATIC_SLOTS
    ACCESS_FIELD = "tray_open"

    def _init_instrument_state(self) -> None:
        self._blanked: bool = False
        self._blank_absorbance: dict[int, float] = {}

    open_tray = _WorldSBSBatch1Base.open_access
    close_tray = _WorldSBSBatch1Base.close_access

    def _extra_public_state(self) -> dict[str, Any]:
        return {"blanked": self._blanked}

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {
            "blank_absorbance_od": {str(k): round(v, 6) for k, v in sorted(self._blank_absorbance.items())},
        }

    def _validate_mode_and_app(self, plate_mode: str, application: str, factor: float | None) -> tuple[str, str, float]:
        if plate_mode not in ("standard", "high"):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"plate_mode must be 'standard' or 'high', got {plate_mode!r}",
                "use 'standard' (0.5 mm) or 'high' (0.1/0.7 mm)",
            )
        if application not in ("dsDNA", "RNA", "protein"):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"application must be 'dsDNA', 'RNA', or 'protein', got {application!r}",
                "choose one of dsDNA, RNA, protein",
            )
        if factor is not None:
            conv = _check_positive_finite(factor, name="factor")
        elif application == "dsDNA":
            conv = float(nad.INSTRUMENT_PARAMETERS["uv.dsDNA_factor"]["value"])
        elif application == "RNA":
            conv = float(nad.value("uv.rna_factor"))
        else:
            conv = float(nad.value("uv.protein_a280_factor"))
        return plate_mode, application, conv

    def blank_uv(
        self,
        *,
        well: str = "A1",
        plate_mode: str = "high",
        application: str = "dsDNA",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed()
        carrier = self._confirmed_carrier("tray")
        well_list = _check_well_list(carrier, [well])
        pm, app, conv = self._validate_mode_and_app(plate_mode, application, None)
        per_w = float(_pval("lunatic.seconds_per_well_standard" if pm == "standard" else "lunatic.seconds_per_well_high"))
        return self._admit_job(
            op="blank_uv",
            duration_s=per_w,
            plan={"wells": well_list, "plate_id": carrier.id, "plate_mode": pm, "application": app, "factor": conv},
            public_params={"well": well_list[0], "plate_mode": pm, "application": app},
            job_id=job_id,
        )

    def measure_uv(
        self,
        wells: Sequence[str],
        *,
        plate_mode: str = "high",
        application: str = "dsDNA",
        factor: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed()
        carrier = self._confirmed_carrier("tray")
        well_list = _check_well_list(carrier, wells)
        pm, app, conv = self._validate_mode_and_app(plate_mode, application, factor)
        per_w = float(_pval("lunatic.seconds_per_well_standard" if pm == "standard" else "lunatic.seconds_per_well_high"))
        return self._admit_job(
            op="measure_uv",
            duration_s=max(per_w, per_w * len(well_list)),
            plan={"wells": well_list, "plate_id": carrier.id, "plate_mode": pm, "application": app, "factor": conv},
            public_params={"wells": list(well_list), "plate_mode": pm, "application": app, "factor": conv},
            job_id=job_id,
        )

    read_plate = measure_uv

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch1Job,
        *,
        finished_s: float,
        cancelled: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if cancelled:
            return {"op": ctx.op, "measurements": [], "cancelled": True}, {"cancelled": True}
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["plate_id"])
        pm: str = plan["plate_mode"]
        app: str = plan["application"]
        conv: float = float(plan["factor"])
        sample_ul = float(_pval("lunatic.sample_volume_ul"))
        long_mm = float(_pval("lunatic.standard_path_mm" if pm == "standard" else "lunatic.high_long_path_mm"))
        short_mm: float | None = None if pm == "standard" else float(_pval("lunatic.high_short_path_mm"))
        max_eq_od = float(_pval("lunatic.standard_max_equivalent_od" if pm == "standard" else "lunatic.high_max_equivalent_od"))
        min_eq_od = float(_pval("lunatic.min_equivalent_od"))
        noise_floor = float(_pval("lunatic.noise_floor_od"))
        prec_cv = float(_pval("lunatic.precision_cv"))
        turb_res_sd = float(_pval("lunatic.turbidity_deconvolution_residual"))
        log = world.lineage
        is_blank = ctx.op == "blank_uv"
        nucleic = app in ("dsDNA", "RNA")
        primary_nm = 260 if nucleic else 280

        rows: list[dict[str, Any]] = []
        hidden_rows: list[dict[str, Any]] = []
        for wn in plan["wells"]:
            if wn not in carrier.plate.wells:
                carrier.plate.wells[wn] = Well(0.0, 0.0)
            settled = world.clock.settle_wells(carrier.plate, (wn,))[wn]
            avail = max(0.0, float(settled.volume_ul) - float(settled.droplet_ul))
            if avail + 1e-9 < sample_ul:
                world.clock.commit_settlements(carrier.plate)
                rows.append({"well": wn, "status": "insufficient_sample"})
                hidden_rows.append({"well": wn, "status": "insufficient_sample"})
                continue

            # Exact 2 uL draw & conservation accounting.
            frac = min(1.0, sample_ul / float(settled.volume_ul))
            kept_c, taken_c = ss.split(settled.components, frac)
            taken_dye = float(settled.dye_nmol) * frac
            updated_w = replace(
                settled,
                volume_ul=max(0.0, float(settled.volume_ul) - sample_ul),
                dye_nmol=max(0.0, float(settled.dye_nmol) - taken_dye),
                components=kept_c,
            )
            carrier.plate.wells[wn] = updated_w
            if log is not None:
                sid = lin.held(log, carrier.id, wn, settled, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                ev = log.record(
                    "consume",
                    instrument=self._device_id,
                    time_s=finished_s,
                    inputs=((sid, sample_ul),),
                    outputs=(),
                    params={"op": ctx.op, "job_id": ctx.job_id, "well": wn},
                    loss_ul=sample_ul,
                )
                _record_waste_receipts(log, ev.seq, sid, waste_comps=taken_c, waste_dye_nmol=taken_dye)
            world.clock.commit_settlements(carrier.plate)
            self._acc_waste(
                time_s=finished_s,
                job_id=ctx.job_id,
                op=ctx.op,
                volume_ul=sample_ul,
                dye_nmol=taken_dye,
                components=taken_c,
            )
            self._add_consumable("lunatic_microfluidic_wells", 1.0)

            base_signals = _uv_signals_for_well(settled)
            turb = _lnp_turbidity_signals(settled)
            # Lunatic Unmix removes scattering up to an uncalibrated residual when turbidity is present.
            has_turb = turb[320] > 1e-6
            raw_signals = {nm: base_signals[nm] + turb[nm] for nm in base_signals}
            path_used, measured, saturated = _select_and_measure_uv_path(
                self._rng,
                raw_signals,
                long_path_mm=long_mm,
                short_path_mm=short_mm,
                max_equivalent_od=max_eq_od,
                noise_floor_od=noise_floor,
                precision_cv=prec_cv,
            )
            if has_turb and not is_blank:
                # Deconvolve turbidity with small uncalibrated residual.
                est_320 = measured[320]
                deconv = {}
                for nm in measured:
                    scatter_est = est_320 * ((320.0 / float(nm)) ** 3.2) if nm != 320 else 0.0
                    res = self._rng.gauss(0.0, turb_res_sd) if nm != 320 else 0.0
                    deconv[nm] = max(0.0, measured[nm] - scatter_est + res)
                measured = deconv

            if is_blank:
                if not saturated:
                    self._blank_absorbance = dict(measured)
                    self._blanked = True
                rows.append(
                    {
                        "well": wn,
                        "status": "above_detection" if saturated else "ok",
                        "path_length_mm": path_used,
                        **{f"a{nm}": round(val, 4) for nm, val in sorted(measured.items())},
                    }
                )
                hidden_rows.append({"well": wn, "blank_stored": not saturated})
                continue

            corrected = {nm: max(0.0, val - self._blank_absorbance.get(nm, 0.0)) for nm, val in measured.items()}
            primary_od = corrected[primary_nm]
            if saturated:
                status = "above_detection"
            elif primary_od < min_eq_od:
                status = "below_detection"
            else:
                status = "ok"
            conc = round(primary_od * conv, 3) if status == "ok" else None
            row: dict[str, Any] = {
                "well": wn,
                "status": status,
                "path_length_mm": path_used,
                **{f"a{nm}": round(min(val, max_eq_od), 4) for nm, val in sorted(corrected.items())},
                ("concentration_ng_ul" if nucleic else "concentration_mg_ml"): conc,
                "a260_a280": round(corrected[260] / corrected[280], 4) if status == "ok" and corrected[280] > 1e-6 else None,
                "a260_a230": round(corrected[260] / corrected[230], 4) if status == "ok" and corrected[230] > 1e-6 else None,
            }
            rows.append(row)
            hidden_rows.append(
                {
                    "well": wn,
                    "true_signal_260_od": round(base_signals[260], 6),
                    "true_turbidity_320_od": round(turb[320], 6),
                    "path_length_mm": path_used,
                }
            )

        pub_result = {
            "op": ctx.op,
            "plate_mode": pm,
            "application": app,
            "sample_ul": sample_ul,
            "blank_applied": self._blanked and not is_blank,
            "measurements": rows,
        }
        return pub_result, {"wells": hidden_rows}


# ---------------------------------------------------------------------------
# 3. WorldStunnerAdapter (Unchained Labs Stunner)
# ---------------------------------------------------------------------------

class WorldStunnerAdapter(_WorldSBSBatch1Base):
    """Unified LabWorld adapter for Unchained Labs Stunner 96-well 2 uL UV/Vis + DLS/SLS."""

    ASSET_ID = "unchained_stunner"
    LABEL = "Unchained Labs Stunner"
    SLOTS = STUNNER_SLOTS
    ACCESS_FIELD = "tray_open"

    def _init_instrument_state(self) -> None:
        self._blanked: bool = False
        self._blank_absorbance: dict[int, float] = {}

    open_tray = _WorldSBSBatch1Base.open_access
    close_tray = _WorldSBSBatch1Base.close_access

    def _extra_public_state(self) -> dict[str, Any]:
        return {"blanked": self._blanked}

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {
            "blank_absorbance_od": {str(k): round(v, 6) for k, v in sorted(self._blank_absorbance.items())},
            "turbidity_bias_od": float(_pval("stunner.lnp_turbidity_uv_correction_bias")),
        }

    def blank_uv(
        self,
        *,
        well: str = "A1",
        application: str = "RNA",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed()
        carrier = self._confirmed_carrier("tray")
        well_list = _check_well_list(carrier, [well])
        if application not in ("RNA", "dsDNA", "protein"):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"application must be 'RNA', 'dsDNA', or 'protein', got {application!r}",
                "use RNA, dsDNA, or protein",
            )
        return self._admit_job(
            op="blank_uv",
            duration_s=float(_pval("stunner.seconds_per_well_uv")),
            plan={"wells": well_list, "plate_id": carrier.id, "application": application},
            public_params={"well": well_list[0], "application": application},
            job_id=job_id,
        )

    def measure_lnp_qc(
        self,
        wells: Sequence[str],
        *,
        mode: str = "uv_dls",
        application: str = "RNA",
        temperature_c: float = 25.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a Stunner 96-well UV/Vis (+ DLS/SLS) measurement without 0-time well peeking."""
        self._require_idle()
        self._require_access_closed()
        carrier = self._confirmed_carrier("tray")
        well_list = _check_well_list(carrier, wells)
        if mode not in ("uv_only", "uv_dls"):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"mode must be 'uv_only' or 'uv_dls', got {mode!r}",
                "use 'uv_only' or 'uv_dls'",
            )
        if application not in ("RNA", "dsDNA", "protein"):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"application must be 'RNA', 'dsDNA', or 'protein', got {application!r}",
                "use RNA, dsDNA, or protein",
            )
        temp = _check_positive_finite(temperature_c, name="temperature_c")
        if not (10.0 <= temp <= 45.0):
            raise SBSBatch1AdapterError(
                "InvalidParameter",
                f"temperature_c ({temp}) must be in [10.0, 45.0] C",
                "set ambient Stunner temperature in [10, 45] C",
            )
        per_w = float(_pval("stunner.seconds_per_well_uv_dls" if mode == "uv_dls" else "stunner.seconds_per_well_uv"))
        return self._admit_job(
            op="measure_lnp_qc",
            duration_s=max(per_w, per_w * len(well_list)),
            plan={
                "wells": well_list,
                "plate_id": carrier.id,
                "mode": mode,
                "application": application,
                "temperature_c": temp,
            },
            public_params={
                "wells": list(well_list),
                "mode": mode,
                "application": application,
                "temperature_c": temp,
            },
            job_id=job_id,
        )

    measure = measure_lnp_qc
    read_plate = measure_lnp_qc

    def _measure_dls_sls(self, well: Well, temp_c: float) -> tuple[dict[str, Any], dict[str, Any]]:
        """Reuse ``WorldDynaProPR3Adapter`` LIPID & PROTEIN DLS/SLS scattering physics."""
        eta = eta_water_mpa_s(temp_c)
        size_cv = float(_pval("stunner.dls_size_cv"))
        pdi_sd = float(_pval("stunner.dls_pdi_noise_sd"))
        dls_floor = float(_pval("stunner.low_concentration_dls_floor_mg_ml"))
        d_lo, d_hi = _pval("stunner.dls_diameter_range_nm")

        protein_item = well.components.get(PROTEIN)
        sp = biophysics_species(protein_item, temp_c, well.volume_ul)
        if sp:
            weights = [c * m for _, c, m, _, _ in sp]
            w_sum = sum(weights)
            inv_rh = sum(w / rh for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
            z_rh = (1.0 / inv_rh) * (1.0 + self._rng.gauss(0.0, size_cv))
            z_avg = max(d_lo, min(d_hi, 2.0 * z_rh))
            mean_sq = sum(w * ((1.0 / rh) - inv_rh) ** 2 for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
            pdi_true = min(1.0, max(0.01, mean_sq / max(inv_rh * inv_rh, 1e-30) + 0.02))
            pdi_meas = min(1.0, max(0.01, pdi_true + self._rng.gauss(0.0, pdi_sd)))
            noisy_peaks: list[tuple[float, float]] = []
            for w, (_, _, _, rh, _) in zip(weights, sp):
                if w_sum > 0.0 and w / w_sum >= 0.01:
                    rh_meas = max(d_lo * 0.5, min(d_hi * 0.5, rh * (1.0 + self._rng.gauss(0.0, size_cv))))
                    w_meas = max(1e-6, w * max(0.5, 1.0 + self._rng.gauss(0.0, 0.03)))
                    noisy_peaks.append((rh_meas, w_meas))
            noisy_w_sum = sum(w_meas for _, w_meas in noisy_peaks) or 1.0
            peaks = [
                {
                    "diameter_nm": round(2.0 * rh_meas, 3),
                    "radius_nm": round(rh_meas, 4),
                    "percent_intensity": round(100.0 * w_meas / noisy_w_sum, 3),
                }
                for rh_meas, w_meas in noisy_peaks
            ]
            agg_pct = sum(p["percent_intensity"] for p in peaks[1:]) if len(peaks) > 1 else 0.0
            intensity_kcps = round(max(5.0, w_sum * 1e-2 + self._rng.gauss(0.0, 1.0)), 4)
            return (
                {
                    "dls_status": "ok",
                    "z_average_nm": round(z_avg, 3),
                    "radius_nm": round(z_avg / 2.0, 4),
                    "pdi": round(pdi_meas, 4),
                    "intensity_kcps": intensity_kcps,
                    "viscosity_mpa_s": round(eta, 4),
                    "peaks": peaks,
                    "sls_aggregate_percent": round(agg_pct, 3),
                    "aggregation_detected": bool(agg_pct >= 10.0 or pdi_meas > 0.22),
                },
                {"true_z_average_nm": round(2.0 / inv_rh, 4), "true_pdi": round(pdi_true, 4), "analyte_class": "protein"},
            )

        lipid = well.components.get(LIPID)
        if lipid is not None and float(lipid.amount) > 0.0 and well.volume_ul > 0.0:
            z_true = float(lipid.properties.get("z_average_nm", 0.0)) or 80.0
            pdi_true = float(lipid.properties.get("pdi", 0.0)) or 0.12
            cargo_mg, _ = _extract_cargo_mg(well.components)
            conc_mg_ml = (float(lipid.amount) + cargo_mg) / max(float(well.volume_ul) / 1000.0, 1e-12)
            if conc_mg_ml < dls_floor:
                return (
                    {
                        "dls_status": "low_signal",
                        "z_average_nm": None,
                        "radius_nm": None,
                        "pdi": None,
                        "intensity_kcps": round(max(1.0, 2.0 + self._rng.gauss(0.0, 0.3)), 4),
                        "viscosity_mpa_s": round(eta, 4),
                        "peaks": [],
                        "sls_aggregate_percent": 0.0,
                        "aggregation_detected": False,
                    },
                    {"true_z_average_nm": round(z_true, 4), "true_pdi": round(pdi_true, 4), "low_signal": True},
                )
            z_meas = max(d_lo, min(d_hi, z_true * (1.0 + self._rng.gauss(0.0, size_cv))))
            pdi_meas = min(1.0, max(0.01, pdi_true + self._rng.gauss(0.0, pdi_sd)))
            if pdi_meas <= 0.20:
                agg_pct = 0.0
                peak_diam = max(d_lo, min(d_hi, z_meas * (1.0 + self._rng.gauss(0.0, size_cv * 0.5))))
                peaks = [
                    {
                        "diameter_nm": round(peak_diam, 3),
                        "radius_nm": round(peak_diam / 2.0, 4),
                        "percent_intensity": 100.0,
                    }
                ]
            else:
                agg_pct = min(65.0, max(12.0, (pdi_meas - 0.15) * 160.0 + self._rng.gauss(0.0, 1.5)))
                main_pct = 100.0 - agg_pct
                main_diam = max(d_lo, min(d_hi, z_meas * (0.95 + self._rng.gauss(0.0, size_cv))))
                agg_diam = max(d_lo, min(d_hi, z_meas * (1.6 + pdi_meas) * (1.0 + self._rng.gauss(0.0, size_cv))))
                peaks = [
                    {"diameter_nm": round(main_diam, 3), "radius_nm": round(main_diam / 2.0, 4), "percent_intensity": round(main_pct, 3)},
                    {"diameter_nm": round(agg_diam, 3), "radius_nm": round(agg_diam / 2.0, 4), "percent_intensity": round(agg_pct, 3)},
                ]
            scatter = conc_mg_ml * ((z_meas / 80.0) ** 3) * 180.0 * (1.0 + agg_pct / 100.0)
            intensity_kcps = round(max(5.0, scatter + self._rng.gauss(0.0, 2.0)), 4)
            return (
                {
                    "dls_status": "ok",
                    "z_average_nm": round(z_meas, 3),
                    "radius_nm": round(z_meas / 2.0, 4),
                    "pdi": round(pdi_meas, 4),
                    "intensity_kcps": intensity_kcps,
                    "viscosity_mpa_s": round(eta, 4),
                    "peaks": peaks,
                    "sls_aggregate_percent": round(agg_pct, 3),
                    "aggregation_detected": bool(agg_pct >= 10.0 or pdi_meas > 0.22),
                },
                {"true_z_average_nm": round(z_true, 4), "true_pdi": round(pdi_true, 4), "analyte_class": "lnp"},
            )

        return (
            {
                "dls_status": "no_particles",
                "z_average_nm": None,
                "radius_nm": None,
                "pdi": None,
                "intensity_kcps": round(max(1.0, 2.0 + self._rng.gauss(0.0, 0.3)), 4),
                "viscosity_mpa_s": round(eta, 4),
                "peaks": [],
                "sls_aggregate_percent": 0.0,
                "aggregation_detected": False,
            },
            {"true_z_average_nm": None, "true_pdi": None, "analyte_class": "none"},
        )

    def _execute_settled_job(
        self,
        ctx: _ActiveBatch1Job,
        *,
        finished_s: float,
        cancelled: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if cancelled:
            return {"op": ctx.op, "measurements": [], "cancelled": True}, {"cancelled": True}
        world = self._require_world()
        plan = ctx.plan
        carrier = world.get_carrier(plan["plate_id"])
        app: str = plan["application"]
        is_blank = ctx.op == "blank_uv"
        mode: str = "uv_only" if is_blank else plan["mode"]
        temp_c: float = float(plan.get("temperature_c", 25.0))
        sample_ul = float(_pval("stunner.sample_volume_ul"))
        long_mm = float(_pval("stunner.long_path_mm"))
        short_mm = float(_pval("stunner.short_path_mm"))
        max_eq_od = float(_pval("stunner.max_equivalent_od"))
        min_eq_od = float(_pval("lunatic.min_equivalent_od"))
        noise_floor = float(_pval("lunatic.noise_floor_od"))
        prec_cv = float(_pval("lunatic.precision_cv"))
        turb_bias_sd = float(_pval("stunner.lnp_turbidity_uv_correction_bias"))
        nucleic = app in ("RNA", "dsDNA")
        primary_nm = 260 if nucleic else 280
        conv = (
            float(nad.value("uv.rna_factor"))
            if app == "RNA"
            else float(nad.INSTRUMENT_PARAMETERS["uv.dsDNA_factor"]["value"])
            if app == "dsDNA"
            else float(nad.value("uv.protein_a280_factor"))
        )
        log = world.lineage

        rows: list[dict[str, Any]] = []
        hidden_rows: list[dict[str, Any]] = []
        for wn in plan["wells"]:
            if wn not in carrier.plate.wells:
                carrier.plate.wells[wn] = Well(0.0, 0.0)
            settled = world.clock.settle_wells(carrier.plate, (wn,))[wn]
            avail = max(0.0, float(settled.volume_ul) - float(settled.droplet_ul))
            if avail + 1e-9 < sample_ul:
                world.clock.commit_settlements(carrier.plate)
                rows.append({"well": wn, "status": "insufficient_sample"})
                hidden_rows.append({"well": wn, "status": "insufficient_sample"})
                continue

            # Exact 2 uL draw & conservation accounting.
            frac = min(1.0, sample_ul / float(settled.volume_ul))
            kept_c, taken_c = ss.split(settled.components, frac)
            taken_dye = float(settled.dye_nmol) * frac
            updated_w = replace(
                settled,
                volume_ul=max(0.0, float(settled.volume_ul) - sample_ul),
                dye_nmol=max(0.0, float(settled.dye_nmol) - taken_dye),
                components=kept_c,
            )
            carrier.plate.wells[wn] = updated_w
            if log is not None:
                sid = lin.held(log, carrier.id, wn, settled, time_s=ctx.started_s, origin="plate", visible=log.agent_view)
                ev = log.record(
                    "consume",
                    instrument=self._device_id,
                    time_s=finished_s,
                    inputs=((sid, sample_ul),),
                    outputs=(),
                    params={"op": ctx.op, "job_id": ctx.job_id, "well": wn, "mode": mode},
                    loss_ul=sample_ul,
                )
                _record_waste_receipts(log, ev.seq, sid, waste_comps=taken_c, waste_dye_nmol=taken_dye)
            world.clock.commit_settlements(carrier.plate)
            self._acc_waste(
                time_s=finished_s,
                job_id=ctx.job_id,
                op=ctx.op,
                volume_ul=sample_ul,
                dye_nmol=taken_dye,
                components=taken_c,
            )
            self._add_consumable("stunner_microfluidic_wells", 1.0)

            base_signals = _uv_signals_for_well(settled)
            turb = _lnp_turbidity_signals(settled)
            raw_signals = {nm: base_signals[nm] + turb[nm] for nm in base_signals}
            path_used, measured, saturated = _select_and_measure_uv_path(
                self._rng,
                raw_signals,
                long_path_mm=long_mm,
                short_path_mm=short_mm,
                max_equivalent_od=max_eq_od,
                noise_floor_od=noise_floor,
                precision_cv=prec_cv,
            )
            if is_blank:
                if not saturated:
                    self._blank_absorbance = dict(measured)
                    self._blanked = True
                rows.append(
                    {
                        "well": wn,
                        "status": "above_detection" if saturated else "ok",
                        "path_length_mm": path_used,
                        **{f"a{nm}": round(val, 4) for nm, val in sorted(measured.items())},
                    }
                )
                hidden_rows.append({"well": wn, "blank_stored": not saturated})
                continue

            turb_320 = max(0.0, measured[320] - self._blank_absorbance.get(320, 0.0))
            deconv: dict[int, float] = {}
            for nm, val in measured.items():
                val_b = max(0.0, val - self._blank_absorbance.get(nm, 0.0))
                if nm == 320:
                    deconv[nm] = val_b
                else:
                    scatter_est = turb_320 * ((320.0 / float(nm)) ** 3.2)
                    bias = self._rng.gauss(0.0, turb_bias_sd) if turb_320 > 1e-4 else 0.0
                    deconv[nm] = max(0.0, val_b - scatter_est + bias)

            primary_od = deconv[primary_nm]
            if saturated:
                uv_status = "above_detection"
            elif primary_od < min_eq_od:
                uv_status = "below_detection"
            else:
                uv_status = "ok"
            conc = round(primary_od * conv, 3) if uv_status == "ok" else None
            row: dict[str, Any] = {
                "well": wn,
                "status": uv_status,
                "path_length_mm": path_used,
                **{f"a{nm}": round(min(val, max_eq_od), 4) for nm, val in sorted(deconv.items())},
                "turbidity_od_320": round(turb_320, 4),
                ("concentration_ng_ul" if nucleic else "concentration_mg_ml"): conc,
                "a260_a280": round(deconv[260] / deconv[280], 4) if uv_status == "ok" and deconv[280] > 1e-6 else None,
                "a260_a230": round(deconv[260] / deconv[230], 4) if uv_status == "ok" and deconv[230] > 1e-6 else None,
            }
            h_row: dict[str, Any] = {
                "well": wn,
                "true_signal_260_od": round(base_signals[260], 6),
                "true_turbidity_320_od": round(turb[320], 6),
                "path_length_mm": path_used,
            }
            if mode == "uv_dls":
                dls_pub, dls_hid = self._measure_dls_sls(settled, temp_c)
                row.update(dls_pub)
                h_row.update(dls_hid)
            rows.append(row)
            hidden_rows.append(h_row)

        pub_result = {
            "op": ctx.op,
            "mode": mode,
            "application": app,
            "sample_ul": sample_ul,
            "blank_applied": self._blanked and not is_blank,
            "measurements": rows,
        }
        return pub_result, {"wells": hidden_rows}


# ---------------------------------------------------------------------------
# Factory & Batch Attacher
# ---------------------------------------------------------------------------

SBS_BATCH1_ADAPTER_CLASSES: Mapping[str, type[_WorldSBSBatch1Base]] = MappingProxyType(
    {
        "unchained_sunscreen": WorldSunscreenAdapter,
        "unchained_lunatic": WorldLunaticAdapter,
        "unchained_stunner": WorldStunnerAdapter,
    }
)


def create_sbs_batch1_adapter(
    asset_id: str,
    *,
    world: LabWorld | None = None,
    device_id: str | None = None,
    seed: Any = None,
    temperature_c: float = 22.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> _WorldSBSBatch1Base:
    key = _check_nonempty_str(asset_id, name="asset_id")
    cls = SBS_BATCH1_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unknown SBS Batch 1 asset {key!r}; expected one of {SBS_BATCH1_ASSETS}")
    return cls(
        device_id=device_id or key,
        world=world,
        seed=seed,
        temperature_c=temperature_c,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_sbs_batch1_to_world(
    world: LabWorld,
    assets: Sequence[str] = SBS_BATCH1_ASSETS,
    *,
    seed: Any = None,
) -> dict[str, _WorldSBSBatch1Base]:
    attached: dict[str, _WorldSBSBatch1Base] = {}
    for asset_id in assets:
        adapter = create_sbs_batch1_adapter(asset_id, world=world, seed=seed)
        attached[adapter.device_id] = adapter
    return attached


__all__ = [
    "LUNATIC_SLOTS",
    "PARAMETERS",
    "SBS_BATCH1_ADAPTER_CLASSES",
    "SBS_BATCH1_ASSETS",
    "SBS_BATCH1_DECLARED_ERRORS",
    "SBSBatch1AdapterError",
    "STUNNER_SLOTS",
    "SUNSCREEN_SLOTS",
    "WorldLunaticAdapter",
    "WorldStunnerAdapter",
    "WorldSunscreenAdapter",
    "attach_sbs_batch1_to_world",
    "create_sbs_batch1_adapter",
]
