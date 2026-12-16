"""Unified LabWorld adapters for Wave R3-Core SimReady bioprocess instruments.

Provides two ANSI/SLAS SBS 96-well native bioprocess adapters sharing one ``LabWorld``,
one ``UnifiedLabClock``, and one ``LineageLog``:

1. ``WorldBigTunaAdapter`` (``unchained_big_tuna``):
   Automated 96-well positive-pressure ultrafiltration buffer-exchange and concentration
   platform with a first-principles MWCO sieving + Darcy resistance-in-series flux/fouling
   kernel. Small solutes and buffer permeate cleanly into an explicit ``LabWorld`` waste
   vessel (or ``LineageLog`` waste receipts), while macromolecules (proteins, LNPs, nucleic
   acids) concentrate according to ``MW / MWCO`` steric retention under viscosity and
   membrane-fouling constraints with ``<= 1e-9`` four-dimensional conservation.
2. ``WorldBioXp9600Adapter`` (``telesis_bioxp_9600``):
   Automated benchtop DNA assembly and mRNA IVT synthesis workstation reusing the
   ``dna_ivt`` and ``dna_synthesis`` kinetic/yield kernels on ``UnifiedLabClock``, with
   reagent cartridge expiry/depletion and unlocked onboard thermal-cycler heated-lid
   evaporation/yield-collapse traps, zero 0-time truth oracles, strict S2 DualView
   isolation, and ``<= 1e-9`` four-dimensional conservation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp, isfinite, log
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import dna_ivt
from labdojo.simulator import dna_samples
from labdojo.simulator import dna_synthesis
from labdojo.simulator import lineage as lin
from labdojo.simulator import rna_workflow
from labdojo.simulator import sample_state as ss
from labdojo.simulator import sample_types as st
from labdojo.simulator.biophysics.constants import PROTEIN as BIOPHYSICS_PROTEIN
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
    ETHANOL as PHYSCHEM_ETHANOL,
    LIPID,
)
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import SlotKey


# ---------------------------------------------------------------------------
# Asset List, Slot Definitions, and Parameter Evidence Registry (I3 / I4)
# ---------------------------------------------------------------------------

SIMREADY_R3_ASSETS: tuple[str, ...] = (
    "unchained_big_tuna",
    "telesis_bioxp_9600",
)
ASSETS: tuple[str, ...] = SIMREADY_R3_ASSETS

BIG_TUNA_SLOTS: tuple[str, ...] = (
    "filter_plate",
    "buffer_plate",
    "waste_plate",
)
BIOXP_SLOTS: tuple[str, ...] = (
    "reagent_cartridge",
    "template_plate",
    "output_plate",
)

_BIG_TUNA_SPEC_SRC = "Unchained Labs Big Tuna User Guide & Unfilter 96 Datasheet (15 to 60 psi, 100 to 450 uL, 10/30/100 kDa)"
_BIOXP_SPEC_SRC = "Telesis Bio BioXp 9600 System Datasheet (96-well DNA assembly and mRNA synthesis workstation)"

PARAMETERS: dict[str, dict[str, Any]] = {
    # --- Unchained Labs Big Tuna (MWCO ultrafiltration) ---
    "big_tuna.pressure_range_psi": {
        "range": [15.0, 60.0],
        "unit": "psi",
        "evidence": "spec",
        "source": _BIG_TUNA_SPEC_SRC,
        "affects": "Big Tuna 正压超滤腔合法运行压力区间",
    },
    "big_tuna.well_working_volume_range_ul": {
        "range": [100.0, 450.0],
        "unit": "µL",
        "evidence": "spec",
        "source": _BIG_TUNA_SPEC_SRC,
        "affects": "Unfilter 96 滤板单孔标称装液区间",
    },
    "big_tuna.mwco_choices_kda": {
        "choices": [3.0, 10.0, 30.0, 50.0, 100.0, 300.0],
        "unit": "kDa",
        "evidence": "spec",
        "source": f"{_BIG_TUNA_SPEC_SRC}; standard Unfilter 96 membranes 10/30/100 kDa plus extended 3/50/300 kDa grades",
        "affects": "超滤膜截留分子量档位选择",
    },
    "big_tuna.min_retentate_volume_ul": {
        "value": 25.0,
        "unit": "µL",
        "evidence": "spec",
        "source": _BIG_TUNA_SPEC_SRC,
        "affects": "Unfilter 96 单孔滤膜最小死体积下限",
    },
    "big_tuna.orbital_rpm_range": {
        "range": [0.0, 300.0],
        "unit": "rpm",
        "evidence": "spec",
        "source": _BIG_TUNA_SPEC_SRC,
        "affects": "滤室温和轨道混匀转速范围（抑制浓差极化）",
    },
    "big_tuna.sieving_sharpness": {
        "value": 3.0,
        "unit": "1",
        "evidence": "assumption",
        "source": "Log-logistic steric ultrafiltration sieving exponent [uncalibrated_physics]",
        "affects": "大分子与小分子跨 MWCO 截留曲线陡度",
    },
    "big_tuna.clean_flux_ref_ul_min": {
        "value": 24.0,
        "unit": "µL/min",
        "evidence": "assumption",
        "source": "Reference water permeate flux per well at 30 psi, 30 kDa MWCO, 25 C [uncalibrated_physics]",
        "affects": "清洁膜在参考工况下的单孔跨膜通量基准",
    },
    "big_tuna.viscosity_exp_coeff_ml_mg": {
        "value": 0.022,
        "unit": "mL/mg",
        "evidence": "assumption",
        "source": "Exponential macromolecule concentration viscosity scaling [uncalibrated_physics]",
        "affects": "高浓度蛋白或 LNP 浓缩引起的溶液黏度指数增长",
    },
    "big_tuna.overpressure_threshold_psi": {
        "value": 45.0,
        "unit": "psi",
        "evidence": "assumption",
        "source": "Critical transmembrane pressure for gel/cake polarization on concentrated biologics [uncalibrated_physics]",
        "affects": "高黏度样品触发压密堵膜与通量衰减的压力阈值",
    },
    "big_tuna.unprewet_resistance_mult": {
        "value": 2.6,
        "unit": "1",
        "evidence": "assumption",
        "source": "Dry membrane air-lock resistance multiplier without pre-wetting [uncalibrated_physics]",
        "affects": "未预润湿滤膜导致的初始水力学阻力放大倍数",
    },
    "big_tuna.unprewet_binding_loss_frac": {
        "value": 0.24,
        "unit": "1",
        "evidence": "assumption",
        "source": "Irreversible hydrophobic macromolecule adsorption loss on dry membrane [uncalibrated_physics]",
        "affects": "未预润湿滤膜导致的大分子不可逆吸附损失比例",
    },
    "big_tuna.acoustic_volume_noise_ul": {
        "value": 1.2,
        "unit": "µL",
        "evidence": "spec",
        "source": f"{_BIG_TUNA_SPEC_SRC}; non-contact ultrasonic well volume measurement precision",
        "affects": "Big Tuna 超声波液面传感器公开读数噪声标准差",
    },
    # --- Telesis Bio BioXp 9600 (DNA assembly & mRNA IVT) ---
    "bioxp.reaction_volume_range_ul": {
        "range": [20.0, 100.0],
        "unit": "µL",
        "evidence": "spec",
        "source": _BIOXP_SPEC_SRC,
        "affects": "BioXp 9600 单孔反应体系合法体积区间",
    },
    "bioxp.dna_length_range_bp": {
        "range": [200, 7000],
        "unit": "bp",
        "evidence": "spec",
        "source": _BIOXP_SPEC_SRC,
        "affects": "BioXp 9600 基因组装长度合法范围",
    },
    "bioxp.mrna_length_range_nt": {
        "range": [200, 6000],
        "unit": "nt",
        "evidence": "spec",
        "source": _BIOXP_SPEC_SRC,
        "affects": "BioXp 9600 体外转录 mRNA 长度合法范围",
    },
    "bioxp.oligo_coupling_efficiency": {
        "value": 0.996,
        "unit": "1",
        "evidence": "assumption",
        "source": "Per-cycle enzymatic error-corrected assembly coupling factor [uncalibrated_physics; dna_synthesis kernel]",
        "affects": "DNA 组装全长产物比例随碱基长度的衰减速率",
    },
    "bioxp.unlocked_lid_evap_fraction": {
        "value": 0.58,
        "unit": "1",
        "evidence": "assumption",
        "source": "Unsealed high-temperature cycler evaporation fraction when heated lid is unlocked [uncalibrated_physics]",
        "affects": "内嵌热循环仪热盖未锁紧时高温蒸发液损比例",
    },
    "bioxp.unlocked_lid_yield_factor": {
        "value": 0.28,
        "unit": "1",
        "evidence": "assumption",
        "source": "Reaction efficiency collapse under unlocked heated lid condensation/evaporation [uncalibrated_physics]",
        "affects": "热盖未锁紧引发的温度梯度与浓缩失活产率折损系数",
    },
    "bioxp.expired_cartridge_activity_factor": {
        "value": 0.22,
        "unit": "1",
        "evidence": "assumption",
        "source": "Enzyme and nucleotide degradation factor for expired BioXp reagent cartridges [uncalibrated_physics]",
        "affects": "过期试剂卡匣导致的酶活与合成产率衰减系数",
    },
    "bioxp.uv_quant_noise_cv": {
        "value": 0.025,
        "unit": "1",
        "evidence": "assumption",
        "source": "Onboard synthesis yield readout relative noise CV [uncalibrated_physics]",
        "affects": "BioXp 公开合成定量读数的相对测量噪声",
    },
}


def _pval(name: str) -> Any:
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    if "range" in entry:
        return entry["range"]
    return entry["choices"]


# Canonical species effective molecular weights (kDa) for MWCO ultrafiltration sieving.
SPECIES_MW_KDA: Mapping[str, float] = MappingProxyType(
    {
        st.PROTEIN: 150.0,
        BIOPHYSICS_PROTEIN: 150.0,
        LIPID: 5000.0,
        CARGO: 300.0,
        CARGO_IN: 300.0,
        rna_workflow.TOTAL_RNA: 650.0,
        dna_samples.RNA_FULL: 650.0,
        dna_samples.RNA_SHORT: 45.0,
        dna_samples.RNA_ABORTIVE: 4.0,
        "dsDNA": 1200.0,
        st.DNA: 1200.0,
        dna_samples.TEMPLATE: 1200.0,
        dna_samples.FRAGMENTS: 180.0,
        dna_samples.T7_RNAP: 99.0,
        dna_samples.DNASE: 31.0,
        dna_samples.DNTP: 0.49,
        dna_samples.NTP: 0.51,
        st.INHIBITOR: 0.40,
        rna_workflow.CHAOTROPE: 0.12,
        rna_workflow.ETHANOL: 0.046,
        PHYSCHEM_ETHANOL: 0.046,
        ss.DYE: 0.55,
    }
)

# Macromolecules that contribute to concentration-dependent viscosity and membrane cake polarization.
MACROMOLECULE_SPECIES: frozenset[str] = frozenset(
    (
        st.PROTEIN,
        BIOPHYSICS_PROTEIN,
        LIPID,
        CARGO,
        CARGO_IN,
        rna_workflow.TOTAL_RNA,
        dna_samples.RNA_FULL,
        "dsDNA",
        st.DNA,
        dna_samples.TEMPLATE,
        dna_samples.T7_RNAP,
    )
)


# ---------------------------------------------------------------------------
# Error Type and Pure Physics Helpers
# ---------------------------------------------------------------------------


SIMREADY_R3_DECLARED_ERRORS: tuple[str, ...] = (
    "CommandRejected",
    "DeviceBusy",
    "DeviceFaulted",
    "IncompatibleCarrierFormat",
    "InterlockClosed",
    "InterlockOpen",
    "InvalidParameter",
    "JobMismatch",
    "NoActiveJob",
    "NoCarrierSeated",
    "NotFaulted",
    "SlotEmpty",
    "SlotOccupied",
    "UnknownJob",
    "UnknownSlot",
    "WrongFormat",
)

SIMREADY_R3_ERROR_DESCRIPTIONS: dict[str, str] = {
    "CommandRejected": "Command rejected by instrument preconditions or state machine.",
    "DeviceBusy": "Instrument already has an active running job.",
    "DeviceFaulted": "Instrument is in faulted state; call recover() before continuing.",
    "IncompatibleCarrierFormat": "Carrier format is not accepted by this SBS 96-well slot.",
    "InterlockClosed": "Access door or protective hood must be open before loading or unloading carriers.",
    "InterlockOpen": "Access door or protective hood must be closed before starting a timed run.",
    "InvalidParameter": "Parameter type, range, MWCO grade, temperature, or well name is invalid.",
    "JobMismatch": "Specified job_id does not match the active running job.",
    "NoActiveJob": "No running job is active to cancel.",
    "NoCarrierSeated": "Required SBS 96-well carrier is not seated in the target slot.",
    "NotFaulted": "recover() is only valid when the instrument is faulted.",
    "SlotEmpty": "Target instrument slot is empty.",
    "SlotOccupied": "Target instrument slot is already occupied by another carrier.",
    "UnknownJob": "No recorded job matches the supplied job_id.",
    "UnknownSlot": "Instrument has no slot with the requested name.",
    "WrongFormat": "Carrier footprint must be ANSI/SLAS SBS.",
}


class SimReadyR3AdapterError(DeviceFault):
    """Public validation or interlock error raised by Wave R3 bioprocess adapters."""

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        self.error_id = str(error_id)
        super().__init__(str(error_id), str(message), str(fix or "verify parameters and instrument interlocks"))

    def payload(self) -> dict[str, str]:
        out = {"error_id": self.error_id, "message": self.message}
        if self.fix:
            out["fix"] = self.fix
        return out


def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SimReadyR3AdapterError("InvalidParameter", f"{name} must be a finite positive number, got {value!r}")
    val = float(value)
    if not isfinite(val) or val <= 0.0:
        raise SimReadyR3AdapterError("InvalidParameter", f"{name} must be > 0, got {val!r}")
    return val


def _check_nonnegative_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SimReadyR3AdapterError("InvalidParameter", f"{name} must be a finite nonnegative number, got {value!r}")
    val = float(value)
    if not isfinite(val) or val < 0.0:
        raise SimReadyR3AdapterError("InvalidParameter", f"{name} must be >= 0, got {val!r}")
    return val


def _check_well_list(carrier: Carrier, wells: Sequence[str]) -> tuple[str, ...]:
    if isinstance(wells, (str, bytes)) or not isinstance(wells, Sequence) or not wells:
        raise SimReadyR3AdapterError(
            "InvalidParameter",
            "wells must be a non-empty sequence of well identifiers",
            "pass one or more valid 96-well coordinates such as ['A1', 'B1']",
        )
    out: list[str] = []
    seen: set[str] = set()
    for raw in wells:
        wn = _check_nonempty_str(raw, name="well")
        if not carrier.format_spec.has_well(wn):
            raise SimReadyR3AdapterError(
                "InvalidParameter",
                f"invalid well {wn!r} for carrier {carrier.id!r}",
                "use valid SBS 96-well coordinates A1..H12",
            )
        if wn in seen:
            raise SimReadyR3AdapterError("InvalidParameter", f"duplicate well {wn!r} in wells list")
        seen.add(wn)
        out.append(wn)
    return tuple(out)


def species_molecular_weight_kda(component_name: str, comp: ss.ComponentState | None = None) -> float:
    """Resolve effective molecular weight (kDa) for ultrafiltration MWCO sieving."""
    if comp is not None and isinstance(comp.properties, Mapping):
        raw_mw = comp.properties.get("mw_kda")
        if isinstance(raw_mw, (int, float)) and not isinstance(raw_mw, bool) and isfinite(raw_mw) and raw_mw > 0.0:
            return float(raw_mw)
    if component_name in SPECIES_MW_KDA:
        return float(SPECIES_MW_KDA[component_name])
    if component_name in ss.REGISTRY and ss.component_type(component_name).kind == "particulate":
        return 10_000.0
    return 1.0


def mwco_sieving_coefficient(mw_kda: float, mwco_kda: float, *, sharpness: float | None = None) -> float:
    """Log-logistic steric sieving coefficient S in (0, 1) for a species across an MWCO membrane.

    S -> 1.0 for small molecules (M << MWCO, freely passes into permeate/waste).
    S -> 0.0 for macromolecules (M >> MWCO, retained in retentate).
    """
    k = float(_pval("big_tuna.sieving_sharpness")) if sharpness is None else float(sharpness)
    mw = max(1e-6, float(mw_kda))
    cutoff = max(1e-6, float(mwco_kda))
    ratio = mw / cutoff
    if ratio > 1e6:
        return 0.0
    return 1.0 / (1.0 + (ratio ** k))


def _well_macromolecule_conc_mg_ml(well: Well) -> float:
    """Compute effective macromolecule concentration (mg/mL) for viscosity and fouling physics."""
    vol_ul = max(1e-6, float(well.volume_ul))
    total_mg = 0.0
    for cname, item in well.components.items():
        amt = float(item.amount)
        if amt <= 0.0:
            continue
        mw = species_molecular_weight_kda(cname, item)
        if cname not in MACROMOLECULE_SPECIES and mw < 15.0:
            continue
        unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "ng"
        if unit == "mg":
            total_mg += amt
        elif unit == "ug" or unit == "µg":
            total_mg += amt * 1e-3
        elif unit == "ng":
            total_mg += amt * 1e-6
        else:
            total_mg += amt * 1e-4
    # 1 mg / 1000 uL = 1 mg/mL -> total_mg / (vol_ul * 1e-3)
    return total_mg / (vol_ul * 1e-3)


def sample_viscosity_mpa_s(macro_conc_mg_ml: float, temperature_c: float = 25.0) -> float:
    """Effective solution dynamic viscosity (mPa*s) with macromolecule concentration scaling."""
    eta0 = float(eta_water_mpa_s(max(4.0, min(60.0, float(temperature_c)))))
    coeff = float(_pval("big_tuna.viscosity_exp_coeff_ml_mg"))
    conc = max(0.0, min(250.0, float(macro_conc_mg_ml)))
    return eta0 * exp(coeff * conc)


def uf_permeate_flux_ul_min(
    *,
    pressure_psi: float,
    mwco_kda: float,
    viscosity_mpa_s: float,
    prewet: bool,
    orbital_rpm: float,
    fouling_index: float,
) -> tuple[float, float]:
    """Compute Darcy resistance-in-series permeate flux (uL/min) and incremental fouling index.

    Returns ``(flux_ul_min, delta_fouling)``. High viscosity combined with excessive pressure
    (> 45 psi) or absent orbital mixing (0 rpm) builds a cake layer resistance that sharply
    reduces permeate flux.
    """
    ref_flux = float(_pval("big_tuna.clean_flux_ref_ul_min"))
    p_crit = float(_pval("big_tuna.overpressure_threshold_psi"))
    unprewet_mult = float(_pval("big_tuna.unprewet_resistance_mult"))

    eta_ref = float(eta_water_mpa_s(25.0))
    eta_ratio = max(0.5, float(viscosity_mpa_s) / max(1e-6, eta_ref))
    # Permeability scales with pore radius^2 ~ MWCO^1.2
    r_membrane = (30.0 / max(3.0, float(mwco_kda))) ** 1.2
    if not prewet:
        r_membrane *= unprewet_mult

    # Concentration polarization and cake layer buildup under high viscosity / overpressure
    mix_relief = 1.0 if orbital_rpm >= 80.0 else (1.55 if orbital_rpm > 0.0 else 2.65)
    over_p = max(0.0, (float(pressure_psi) - p_crit) / 15.0)
    visc_excess = max(0.0, eta_ratio - 1.25)
    r_cake = (0.35 * visc_excess * mix_relief) + (2.4 * (over_p ** 2) * max(0.2, visc_excess) * mix_relief)
    r_foul = max(0.0, float(fouling_index)) * 2.2
    total_resistance = r_membrane + r_cake + r_foul

    flux = ref_flux * (float(pressure_psi) / 30.0) / (eta_ratio * total_resistance)
    delta_foul = 0.02 * visc_excess + (0.45 * (over_p ** 2) * visc_excess * mix_relief) + (0.35 if not prewet else 0.0)
    return max(0.05, flux), max(0.0, delta_foul)


def _record_lineage_waste(
    log: lin.LineageLog | None,
    event_seq: int,
    node_id: str,
    *,
    waste_comps: Mapping[str, float],
    waste_dye_nmol: float,
    role: Literal["waste", "consumed"] = "waste",
) -> None:
    if log is None:
        return
    if waste_dye_nmol > 0.0:
        log.record_component_receipt(event_seq, node_id, role, ss.DYE, "nmol", float(waste_dye_nmol))
    for cname, amt in sorted(waste_comps.items()):
        if amt <= 0.0:
            continue
        unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "unit"
        log.record_component_receipt(event_seq, node_id, role, cname, unit, float(amt))


def _merge_component_dict(
    base: Mapping[str, ss.ComponentState],
    added: Mapping[str, ss.ComponentState],
) -> dict[str, ss.ComponentState]:
    merged: dict[str, ss.ComponentState] = dict(base)
    for cname, item in added.items():
        amt = float(item.amount)
        if amt <= 0.0:
            continue
        if cname in merged:
            prev = merged[cname]
            prev_amt = float(prev.amount)
            new_amt = prev_amt + amt
            # Weighted property blend for numeric properties
            props = dict(prev.properties)
            for pk, pv in item.properties.items():
                if isinstance(pv, (int, float)) and not isinstance(pv, bool) and isinstance(props.get(pk), (int, float)):
                    props[pk] = (float(props[pk]) * prev_amt + float(pv) * amt) / max(1e-18, new_amt)
                elif pk not in props:
                    props[pk] = pv
            merged[cname] = replace(prev, amount=new_amt, properties=props)
        else:
            merged[cname] = replace(item, amount=amt)
    return merged


# ---------------------------------------------------------------------------
# Shared Unified LabWorld Adapter Base
# ---------------------------------------------------------------------------


@dataclass
class _ActiveR3Job:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]


class _WorldSimReadyR3Base:
    """Shared LabWorld / UnifiedLabClock / DualView lifecycle base for Wave R3 adapters."""

    ASSET_ID: str = ""
    LABEL: str = ""
    SLOTS: tuple[str, ...] = ()
    ACCESS_FIELD: str = "door_open"

    def __init__(
        self,
        device_id: str,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = self.ASSET_ID
        self._seed = int(seed)
        self._rng = Random(self._seed)
        self._world: LabWorld | None = None
        self._last_step_s: float = 0.0
        self._state: DeviceState = "idle"
        self._access_open: bool = False
        self._fault_code: str | None = None
        self._positions: dict[str, str | None] = {sid: None for sid in self.SLOTS}
        self._active_job: _ActiveR3Job | None = None
        self._job_counter: int = 0
        self._job_receipts: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._consumable_ledger: dict[str, float] = {}
        self._waste_volume_ul: float = 0.0
        self._waste_dye_nmol: float = 0.0
        self._waste_components: dict[str, float] = {}
        self._waste_events: list[dict[str, Any]] = []
        self._public_meta = (
            _copy_plain_public_value(dict(public_meta), path=f"{self._asset_id}.public_meta")
            if public_meta
            else {}
        )
        self._hidden_meta = _copy_hidden_mapping(hidden_meta)
        self._slot_caps = tuple(
            SlotCapability(
                slot_id=sid,
                accepted_formats=("microplate_96",),
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=True,
                access_field=self.ACCESS_FIELD,
                description=f"{self.LABEL} ANSI/SLAS SBS 96-well {sid} slot",
            )
            for sid in self.SLOTS
        )
        self._init_instrument_state()
        if world is not None:
            self.attach(world)

    def _init_instrument_state(self) -> None:
        pass

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def attached(self) -> bool:
        return self._world is not None

    @property
    def access_open(self) -> bool:
        return self._access_open

    @property
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(self._positions)

    def position_names(self) -> tuple[str, ...]:
        return self.SLOTS

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return self._slot_caps

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if self._world is not None and self._world is not world:
            raise RuntimeError(f"{self._device_id} is already attached to world {self._world.world_id!r}")
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise RuntimeError(f"world already registered another device under {self._device_id!r}")
            slot_keys = tuple((self._device_id, sid) for sid in self.SLOTS)
        else:
            slot_keys = tuple(world.register_device(self._device_id, self))
        self._world = world
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return slot_keys

    attach_world = attach

    def detach_world(self) -> None:
        self._world = None

    def _require_world(self) -> LabWorld:
        if self._world is None:
            raise RuntimeError(f"{self._device_id} is not attached to a LabWorld")
        return self._world

    def _require_idle(self) -> None:
        if self._state == "running" or self._active_job is not None:
            raise SimReadyR3AdapterError(
                "DeviceBusy",
                f"{self._device_id} is busy running job {self._active_job.job_id if self._active_job else '?'}",
                "wait for the active job to settle or cancel it first",
            )
        if self._state == "faulted":
            raise SimReadyR3AdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted ({self._fault_code})",
                "call recover() before starting a new operation",
            )

    def _require_access_closed(self) -> None:
        if self._access_open:
            raise SimReadyR3AdapterError(
                "InterlockOpen",
                f"{self._device_id} {self.ACCESS_FIELD} must be closed before running",
                f"close {self.ACCESS_FIELD} before submitting the operation",
            )

    def carrier_at(self, slot_id: str) -> str | None:
        if slot_id not in self._positions:
            raise KeyError(f"{self._device_id} has no slot {slot_id!r}")
        if self._world is not None:
            return self._world.occupant((self._device_id, slot_id))
        return self._positions[slot_id]

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        cid = self.carrier_at(slot_id)
        if cid is None:
            raise SimReadyR3AdapterError(
                "NoCarrierSeated",
                f"{self._device_id}.{slot_id} has no confirmed SBS 96-well carrier",
                f"load a microplate_96 into {self._device_id}.{slot_id} first",
            )
        return world.get_carrier(cid)

    def _optional_carrier(self, slot_id: str) -> Carrier | None:
        world = self._require_world()
        cid = self.carrier_at(slot_id)
        if cid is None:
            return None
        return world.get_carrier(cid)

    def _check_slot_valid(self, slot_id: str) -> SlotCapability:
        for cap in self._slot_caps:
            if cap.slot_id == slot_id:
                return cap
        raise SimReadyR3AdapterError("UnknownSlot", f"{self._device_id} has no slot {slot_id!r}")

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._check_slot_valid(slot_id)
        if carrier.footprint != "sbs":
            raise SimReadyR3AdapterError(
                "WrongFormat",
                f"{self._device_id}.{slot_id} requires SBS footprint ('sbs'), got {carrier.footprint!r}",
                "use a standard ANSI/SLAS SBS microplate_96 carrier",
            )
        if not cap.accepts_format(carrier.format):
            raise SimReadyR3AdapterError(
                "IncompatibleCarrierFormat",
                f"{self._device_id}.{slot_id} only accepts {cap.accepted_formats}, got {carrier.format!r}",
                "use a standard SBS microplate_96 carrier",
            )
        if not self._access_open:
            raise SimReadyR3AdapterError(
                "InterlockClosed",
                f"cannot load {carrier.carrier_id!r} into {self._device_id}.{slot_id} while {self.ACCESS_FIELD} is closed",
                f"open {self.ACCESS_FIELD} before loading carriers",
            )
        if self._positions[slot_id] is not None:
            raise SimReadyR3AdapterError(
                "SlotOccupied",
                f"{self._device_id}.{slot_id} already holds {self._positions[slot_id]!r}",
                "unload the current carrier before loading another",
            )
        check_station_load_guard(self._device_id, cap, self.inspect(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._check_slot_valid(slot_id)
        if not self._access_open:
            raise SimReadyR3AdapterError(
                "InterlockClosed",
                f"cannot unload {carrier.carrier_id!r} from {self._device_id}.{slot_id} while {self.ACCESS_FIELD} is closed",
                f"open {self.ACCESS_FIELD} before unloading carriers",
            )
        check_station_unload_guard(self._device_id, cap, self.inspect(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> None:
        self._check_slot_valid(position)
        if isinstance(carrier, str):
            cid = carrier
        elif isinstance(carrier, CarrierDescriptor):
            self.check_load(position, carrier)
            cid = carrier.carrier_id
        else:
            cid = carrier.id
        if self._positions[position] is not None and self._positions[position] != cid:
            raise SimReadyR3AdapterError("SlotOccupied", f"{self._device_id}.{position} already holds {self._positions[position]!r}")
        self._positions[position] = cid

    def remove(self, position: str) -> CarrierDescriptor:
        self._check_slot_valid(position)
        cid = self._positions[position]
        if cid is None:
            raise SimReadyR3AdapterError("SlotEmpty", f"{self._device_id}.{position} is empty")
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
        self.check_unload(position, desc)
        self._positions[position] = None
        return desc

    def open_access(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return self.inspect()

    def close_access(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return self.inspect()

    def recover(self) -> dict[str, Any]:
        if self._state == "running":
            raise SimReadyR3AdapterError("DeviceBusy", "cannot recover while running; cancel first")
        if self._state != "faulted":
            raise SimReadyR3AdapterError("NotFaulted", f"{self._device_id} is not faulted", "recover only after a fault")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR3AdapterError("InvalidParameter", "params must be a mapping")
        if params:
            raise SimReadyR3AdapterError(
                "InvalidParameter",
                f"{self._device_id} does not support set_parameters keys {sorted(str(k) for k in params)}",
            )
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        raise SimReadyR3AdapterError("InvalidParameter", f"{self._device_id} has no operation {operation!r}")

    def _next_job_id(self, op: str) -> str:
        self._job_counter += 1
        return f"{self._device_id}-{op}-{self._job_counter:04d}"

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
        dur = _check_positive_finite(duration_s, name="duration_s")
        jid = self._next_job_id(op) if job_id is None else _check_nonempty_str(job_id, name="job_id")
        now_us = world.time_us
        now_s = us_to_seconds(now_us)
        dur_us = seconds_to_us(dur, name="duration_s")
        deadline_us = now_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        active = _ActiveR3Job(
            job_id=jid,
            op=op,
            started_s=now_s,
            deadline_s=deadline_s,
            deadline_us=deadline_us,
            plan=plan,
            public_params=public_params,
        )
        self._active_job = active
        self._state = "running"
        self._last_step_s = max(self._last_step_s, now_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
        )
        receipt = self._build_receipt(active=active, status="running", ok=True, finished_s=None, result=None, error=None)
        self._job_receipts[jid] = receipt
        return deepcopy(receipt)

    def _build_receipt(
        self,
        *,
        active: _ActiveR3Job,
        status: str,
        ok: bool,
        finished_s: float | None,
        result: dict[str, Any] | None,
        error: str | None,
    ) -> dict[str, Any]:
        elapsed = None if finished_s is None else round(max(0.0, finished_s - active.started_s), 6)
        payload = {
            "ok": bool(ok),
            "job_id": active.job_id,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "op": active.op,
            "status": status,
            "started_s": round(active.started_s, 6),
            "expected_finish_s": round(active.deadline_s, 6),
            "finished_s": None if finished_s is None else round(finished_s, 6),
            "elapsed_s": elapsed,
            "parameters": deepcopy(active.public_params),
            "error": error,
            "result": deepcopy(result),
        }
        return _copy_plain_public_value(payload, path=f"{self._asset_id}.{active.op}.receipt")

    def _execute_settled_job(
        self,
        world: LabWorld,
        active: _ActiveR3Job,
        *,
        cancelled: bool,
        elapsed_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        raise NotImplementedError

    def _settle_ctx(
        self,
        active: _ActiveR3Job,
        *,
        status: str,
        cancelled: bool,
    ) -> dict[str, Any]:
        world = self._require_world()
        finished_s = float(world.time_s)
        elapsed_s = max(0.0, finished_s - active.started_s)
        try:
            public_res, hidden_res = self._execute_settled_job(world, active, cancelled=cancelled, elapsed_s=elapsed_s)
            ok = status == "completed"
            self._state = "idle"
            self._active_job = None
            receipt = self._build_receipt(
                active=active,
                status=status,
                ok=ok,
                finished_s=finished_s,
                result=public_res,
                error=None,
            )
            self._job_receipts[active.job_id] = receipt
            self._job_ledger[active.job_id] = {
                **deepcopy(receipt),
                "truth": deepcopy(hidden_res),
            }
            return deepcopy(receipt)
        except Exception as exc:
            self._state = "faulted"
            self._fault_code = type(exc).__name__
            self._active_job = None
            receipt = self._build_receipt(
                active=active,
                status="failed",
                ok=False,
                finished_s=finished_s,
                result=None,
                error=str(exc),
            )
            self._job_receipts[active.job_id] = receipt
            self._job_ledger[active.job_id] = {
                **deepcopy(receipt),
                "truth": {"exception": repr(exc)},
            }
            return deepcopy(receipt)

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        if self._active_job is None or self._active_job.job_id != job.job_id:
            raise SimReadyR3AdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        receipt = self._settle_ctx(self._active_job, status="completed", cancelled=False)
        self._last_step_s = max(self._last_step_s, us_to_seconds(due_us))
        return SettlementOutcome(
            status="completed" if receipt["status"] == "completed" else "failed",
            result=receipt,
        )

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        active = self._active_job
        if active is None:
            raise SimReadyR3AdapterError("NoActiveJob", f"{self._device_id} has no running job to cancel")
        if job_id is not None and job_id != active.job_id:
            raise SimReadyR3AdapterError("JobMismatch", f"active job is {active.job_id!r}, got {job_id!r}")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(active, status=status, cancelled=True)
            self._last_step_s = max(self._last_step_s, us_to_seconds(cancel_us))
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(active.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise SimReadyR3AdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def job_result(self, job_id: str) -> dict[str, Any]:
        if job_id not in self._job_receipts:
            raise SimReadyR3AdapterError("UnknownJob", f"unknown job_id {job_id!r} on {self._device_id}")
        return deepcopy(self._job_receipts[job_id])

    def next_deadline_s(self) -> float | None:
        return None if self._active_job is None else self._active_job.deadline_s

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, float(time_s), name="time_s")

    def _acc_waste(
        self,
        *,
        time_s: float,
        job_id: str,
        op: str,
        volume_ul: float,
        dye_nmol: float,
        components: Mapping[str, float],
    ) -> None:
        self._waste_volume_ul += float(volume_ul)
        self._waste_dye_nmol += float(dye_nmol)
        comp_map: dict[str, float] = {}
        for cname, amt in components.items():
            val = float(amt)
            if val <= 0.0:
                continue
            comp_map[cname] = comp_map.get(cname, 0.0) + val
            self._waste_components[cname] = self._waste_components.get(cname, 0.0) + val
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
        val = _check_nonnegative_finite(amount, name=f"consumable.{key}")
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
# 1. WorldBigTunaAdapter (Unchained Labs Big Tuna MWCO Ultrafiltration Kernel)
# ---------------------------------------------------------------------------


class WorldBigTunaAdapter(_WorldSimReadyR3Base):
    """Unified LabWorld adapter for Unchained Labs Big Tuna 96-well MWCO ultrafiltration."""

    ASSET_ID = "unchained_big_tuna"
    LABEL = "Unchained Labs Big Tuna"
    SLOTS = BIG_TUNA_SLOTS
    ACCESS_FIELD = "door_open"

    def _init_instrument_state(self) -> None:
        self._mwco_kda: float = 30.0
        self._membrane_prewet: bool = False
        self._chamber_sealed: bool = False
        self._runs_completed: int = 0
        self._fouling_by_well: dict[str, float] = {}
        self._unprewet_binding_applied: set[str] = set()
        self._last_filter_carrier_id: str | None = None
        self._last_uf_truth: dict[str, dict[str, Any]] = {}

    open_door = _WorldSimReadyR3Base.open_access
    close_door = _WorldSimReadyR3Base.close_access

    def _extra_public_state(self) -> dict[str, Any]:
        return {
            "mwco_kda": self._mwco_kda,
            "membrane_prewet": self._membrane_prewet,
            "chamber_sealed": self._chamber_sealed,
            "runs_completed": self._runs_completed,
        }

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {
            "fouling_by_well": {k: round(v, 5) for k, v in sorted(self._fouling_by_well.items())},
            "last_uf_truth": deepcopy(self._last_uf_truth),
        }

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> None:
        super().place(position, carrier)
        if position == "filter_plate":
            new_cid = self._positions.get("filter_plate")
            if new_cid is not None and new_cid != self._last_filter_carrier_id:
                self._last_filter_carrier_id = new_cid
                self._membrane_prewet = False
                self._fouling_by_well.clear()
                self._unprewet_binding_applied.clear()

    def _validate_mwco_kda(self, mwco_kda: float) -> float:
        val = _check_positive_finite(mwco_kda, name="mwco_kda")
        valid_grades = [float(x) for x in _pval("big_tuna.mwco_choices_kda")]
        if val not in valid_grades:
            raise SimReadyR3AdapterError(
                "InvalidParameter",
                f"mwco_kda ({val}) must be one of {valid_grades}",
                f"select a valid Unfilter 96 MWCO grade in {valid_grades}",
            )
        return val

    def set_membrane_mwco(self, mwco_kda: float) -> dict[str, Any]:
        """Configure the mounted Unfilter 96 plate membrane MWCO grade (resets pre-wet state)."""
        self._require_idle()
        val = self._validate_mwco_kda(mwco_kda)
        if val != self._mwco_kda:
            self._mwco_kda = val
            self._membrane_prewet = False
            self._fouling_by_well.clear()
            self._unprewet_binding_applied.clear()
        return self.inspect()

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR3AdapterError("InvalidParameter", "params must be a mapping")
        allowed = {"mwco_kda"}
        extra = sorted(set(params) - allowed)
        if extra:
            raise SimReadyR3AdapterError("InvalidParameter", f"Unknown Big Tuna parameters: {extra}")
        if "mwco_kda" in params:
            return self.set_membrane_mwco(params["mwco_kda"])
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "run_buffer_exchange" if operation is None else str(operation)
        if op == "set_membrane_mwco":
            return self.set_membrane_mwco(**kwargs)
        if op == "prewet_membrane":
            return self.prewet_membrane(**kwargs)
        if op == "run_buffer_exchange":
            return self.run_buffer_exchange(**kwargs)
        if op == "concentrate_wells":
            return self.concentrate_wells(**kwargs)
        raise SimReadyR3AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports set_membrane_mwco, prewet_membrane, run_buffer_exchange, or concentrate_wells, got {op!r}",
        )

    def _validate_pressure_and_rpm(self, pressure_psi: float, orbital_rpm: float) -> tuple[float, float]:
        p_lo, p_hi = _pval("big_tuna.pressure_range_psi")
        r_lo, r_hi = _pval("big_tuna.orbital_rpm_range")
        p = _check_positive_finite(pressure_psi, name="pressure_psi")
        r = _check_nonnegative_finite(orbital_rpm, name="orbital_rpm")
        if p < p_lo or p > p_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"pressure_psi ({p}) must be in [{p_lo}, {p_hi}] psi")
        if r < r_lo or r > r_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"orbital_rpm ({r}) must be in [{r_lo}, {r_hi}] rpm")
        return p, r

    def prewet_membrane(
        self,
        wells: Sequence[str],
        *,
        buffer_volume_ul: float = 80.0,
        pressure_psi: float = 30.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Flush exchange buffer through the Unfilter 96 membrane to eliminate dry air-lock fouling."""
        self._require_idle()
        self._require_access_closed()
        filter_c = self._confirmed_carrier("filter_plate")
        buf_c = self._confirmed_carrier("buffer_plate")
        wlist = _check_well_list(filter_c, wells)
        _check_well_list(buf_c, wlist)
        vol = _check_positive_finite(buffer_volume_ul, name="buffer_volume_ul")
        if vol < 20.0 or vol > 200.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"buffer_volume_ul ({vol}) must be in [20.0, 200.0] uL")
        p_psi, _ = self._validate_pressure_and_rpm(pressure_psi, 100.0)
        if job_id is not None:
            _check_nonempty_str(job_id, name="job_id")
        self._chamber_sealed = True
        return self._admit_job(
            op="prewet_membrane",
            duration_s=90.0,
            plan={"wells": list(wlist), "buffer_volume_ul": vol, "pressure_psi": p_psi},
            public_params={"wells": list(wlist), "buffer_volume_ul": vol, "pressure_psi": p_psi},
            job_id=job_id,
        )

    def run_buffer_exchange(
        self,
        wells: Sequence[str],
        *,
        cycles: int = 5,
        percent_removal: float = 50.0,
        pressure_psi: float = 30.0,
        orbital_rpm: float = 100.0,
        target_concentration_factor: float = 1.0,
        max_cycle_duration_s: float = 600.0,
        mwco_kda: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a multi-cycle positive-pressure diafiltration (buffer exchange) run (no 0-time truth oracle)."""
        self._require_idle()
        self._require_access_closed()
        target_mwco = self._validate_mwco_kda(mwco_kda) if mwco_kda is not None else self._mwco_kda
        filter_c = self._confirmed_carrier("filter_plate")
        buf_c = self._confirmed_carrier("buffer_plate")
        wlist = _check_well_list(filter_c, wells)
        _check_well_list(buf_c, wlist)
        if isinstance(cycles, bool) or not isinstance(cycles, int) or not 1 <= cycles <= 12:
            raise SimReadyR3AdapterError("InvalidParameter", f"cycles must be an integer in [1, 12], got {cycles!r}")
        pct = _check_positive_finite(percent_removal, name="percent_removal")
        if pct > 80.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"percent_removal ({pct}) must be in (0, 80]%")
        p_psi, rpm = self._validate_pressure_and_rpm(pressure_psi, orbital_rpm)
        conc_f = _check_positive_finite(target_concentration_factor, name="target_concentration_factor")
        if conc_f < 1.0 or conc_f > 10.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"target_concentration_factor ({conc_f}) must be in [1.0, 10.0]")
        max_cyc_s = _check_positive_finite(max_cycle_duration_s, name="max_cycle_duration_s")
        if max_cyc_s < 30.0 or max_cyc_s > 3600.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"max_cycle_duration_s ({max_cyc_s}) must be in [30, 3600] s")
        if job_id is not None:
            _check_nonempty_str(job_id, name="job_id")

        # All validations passed: now commit MWCO state transition and seal chamber atomically
        if mwco_kda is not None:
            self.set_membrane_mwco(target_mwco)
        nominal_dur = float(cycles) * min(max_cyc_s, 180.0) + (120.0 if conc_f > 1.0 else 0.0)
        self._chamber_sealed = True
        plan = {
            "wells": list(wlist),
            "cycles": cycles,
            "percent_removal": pct,
            "pressure_psi": p_psi,
            "orbital_rpm": rpm,
            "target_concentration_factor": conc_f,
            "max_cycle_duration_s": max_cyc_s,
            "mwco_kda": self._mwco_kda,
        }
        return self._admit_job(
            op="run_buffer_exchange",
            duration_s=nominal_dur,
            plan=plan,
            public_params=dict(plan),
            job_id=job_id,
        )

    def concentrate_wells(
        self,
        wells: Sequence[str],
        *,
        target_factor: float = 2.0,
        pressure_psi: float = 30.0,
        orbital_rpm: float = 100.0,
        max_duration_s: float = 900.0,
        mwco_kda: float | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a pure ultrafiltration concentration run without buffer top-up (no 0-time truth oracle)."""
        self._require_idle()
        self._require_access_closed()
        target_mwco = self._validate_mwco_kda(mwco_kda) if mwco_kda is not None else self._mwco_kda
        filter_c = self._confirmed_carrier("filter_plate")
        wlist = _check_well_list(filter_c, wells)
        tf = _check_positive_finite(target_factor, name="target_factor")
        if tf <= 1.0 or tf > 12.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"target_factor ({tf}) must be in (1.0, 12.0]")
        p_psi, rpm = self._validate_pressure_and_rpm(pressure_psi, orbital_rpm)
        max_s = _check_positive_finite(max_duration_s, name="max_duration_s")
        if max_s < 30.0 or max_s > 3600.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"max_duration_s ({max_s}) must be in [30, 3600] s")
        if job_id is not None:
            _check_nonempty_str(job_id, name="job_id")

        # All validations passed: now commit MWCO state transition and seal chamber atomically
        if mwco_kda is not None:
            self.set_membrane_mwco(target_mwco)
        self._chamber_sealed = True
        plan = {
            "wells": list(wlist),
            "target_factor": tf,
            "pressure_psi": p_psi,
            "orbital_rpm": rpm,
            "max_duration_s": max_s,
            "mwco_kda": self._mwco_kda,
        }
        return self._admit_job(
            op="concentrate_wells",
            duration_s=min(max_s, 240.0),
            plan=plan,
            public_params=dict(plan),
            job_id=job_id,
        )

    def _route_permeate(
        self,
        world: LabWorld,
        *,
        filter_carrier: Carrier,
        waste_carrier: Carrier | None,
        well_name: str,
        permeate_ul: float,
        passed_dye: float,
        passed_comps: Mapping[str, ss.ComponentState],
        bound_waste_comps: Mapping[str, float],
        job_id: str,
        op: str,
    ) -> None:
        """Route permeate cleanly into explicit LabWorld waste_plate or LineageLog waste receipts."""
        log = world.lineage
        src_sid = (
            lin.held(log, filter_carrier.id, well_name, filter_carrier.plate.wells[well_name], time_s=float(world.time_s))
            if log is not None
            else None
        )
        passed_amounts = {k: float(v.amount) for k, v in passed_comps.items() if float(v.amount) > 0.0}

        if waste_carrier is not None:
            # Explicit LabWorld waste vessel: physically move permeate volume + permeated species into waste_plate.wells[well_name]
            dst_w = waste_carrier.plate.wells.get(well_name)
            if dst_w is None:
                dst_w = Well(volume_ul=0.0, dye_nmol=0.0, components={}, temperature_c=25.0)
            new_comps = _merge_component_dict(dst_w.components, passed_comps)
            waste_carrier.plate.wells[well_name] = replace(
                dst_w,
                volume_ul=float(dst_w.volume_ul) + float(permeate_ul),
                dye_nmol=float(dst_w.dye_nmol) + float(passed_dye),
                components=ss.components(new_comps),
            )
            if log is not None and src_sid is not None and permeate_ul > 0.0:
                dst_sid = lin.held(log, waste_carrier.id, well_name, waste_carrier.plate.wells[well_name], time_s=float(world.time_s))
                ev = log.record(
                    "transfer",
                    instrument=self._device_id,
                    time_s=float(world.time_s),
                    inputs=((src_sid, float(permeate_ul)),),
                    outputs=((dst_sid, (waste_carrier.id, well_name), float(permeate_ul)),),
                    params={"op": op, "stream": "ultrafiltration_permeate", "job_id": job_id},
                    loss_ul=0.0,
                )
                if passed_dye > 0.0:
                    log.record_component_receipt(ev.seq, dst_sid, "transferred", ss.DYE, "nmol", float(passed_dye))
                for cname, item in sorted(passed_comps.items()):
                    if float(item.amount) > 0.0:
                        unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "unit"
                        log.record_component_receipt(ev.seq, dst_sid, "transferred", cname, unit, float(item.amount))
            # Membrane-bound irreversible loss still logs as waste receipt so 4D conservation stays <= 1e-12
            if bound_waste_comps:
                if log is not None and src_sid is not None:
                    ev_b = log.record(
                        "consume",
                        instrument=self._device_id,
                        time_s=float(world.time_s),
                        inputs=((src_sid, 0.0),),
                        outputs=(),
                        params={"op": op, "stream": "membrane_adsorption_loss", "job_id": job_id},
                        loss_ul=0.0,
                    )
                    _record_lineage_waste(log, ev_b.seq, src_sid, waste_comps=bound_waste_comps, waste_dye_nmol=0.0, role="waste")
                self._acc_waste(
                    time_s=float(world.time_s),
                    job_id=job_id,
                    op=f"{op}.membrane_adsorption",
                    volume_ul=0.0,
                    dye_nmol=0.0,
                    components=bound_waste_comps,
                )
        else:
            # No external waste carrier mounted: route permeate + bound loss directly to internal waste ledger + LineageLog
            combined_waste = dict(passed_amounts)
            for cname, amt in bound_waste_comps.items():
                combined_waste[cname] = combined_waste.get(cname, 0.0) + float(amt)
            if log is not None and src_sid is not None and (permeate_ul > 0.0 or passed_dye > 0.0 or combined_waste):
                ev = log.record(
                    "consume",
                    instrument=self._device_id,
                    time_s=float(world.time_s),
                    inputs=((src_sid, float(permeate_ul)),),
                    outputs=(),
                    params={"op": op, "stream": "internal_waste_carboy", "job_id": job_id},
                    loss_ul=float(permeate_ul),
                )
                _record_lineage_waste(log, ev.seq, src_sid, waste_comps=combined_waste, waste_dye_nmol=passed_dye, role="waste")
            self._acc_waste(
                time_s=float(world.time_s),
                job_id=job_id,
                op=op,
                volume_ul=permeate_ul,
                dye_nmol=passed_dye,
                components=combined_waste,
            )

    def _press_well_step(
        self,
        well: Well,
        *,
        target_remove_ul: float,
        pressure_psi: float,
        orbital_rpm: float,
        mwco_kda: float,
        max_step_s: float,
        prewet: bool,
        fouling_index: float,
        apply_unprewet_adsorption: bool,
    ) -> tuple[Well, float, float, dict[str, ss.ComponentState], dict[str, float], float, float]:
        """Execute one exact analytical MWCO ultrafiltration step on a single well.

        Returns ``(new_well, actual_perm_ul, passed_dye, passed_comps, bound_waste_comps, flux_ul_min, new_fouling)``.
        Strictly satisfies: ``new_well + passed + bound_waste == well`` to machine precision.
        """
        min_ret = float(_pval("big_tuna.min_retentate_volume_ul"))
        v0 = float(well.volume_ul)
        max_removable = max(0.0, v0 - min_ret)
        if max_removable <= 1e-12 or target_remove_ul <= 1e-12:
            return well, 0.0, 0.0, {}, {}, 0.0, fouling_index

        macro_conc = _well_macromolecule_conc_mg_ml(well)
        visc = sample_viscosity_mpa_s(macro_conc, temperature_c=well.temperature_c)
        flux, delta_foul = uf_permeate_flux_ul_min(
            pressure_psi=pressure_psi,
            mwco_kda=mwco_kda,
            viscosity_mpa_s=visc,
            prewet=prewet,
            orbital_rpm=orbital_rpm,
            fouling_index=fouling_index,
        )
        max_by_time = flux * (float(max_step_s) / 60.0)
        actual_perm = min(float(target_remove_ul), max_removable, max_by_time)
        v1 = max(min_ret, v0 - actual_perm)
        actual_perm = v0 - v1
        vol_ratio = v1 / max(1e-12, v0)

        # Dye sieving (small molecule 0.55 kDa)
        s_dye = mwco_sieving_coefficient(SPECIES_MW_KDA[ss.DYE], mwco_kda)
        ret_dye = float(well.dye_nmol) * (vol_ratio ** s_dye)
        passed_dye = max(0.0, float(well.dye_nmol) - ret_dye)

        # Component-by-component exact analytical ODE sieving + optional un-prewet/severe-fouling binding loss
        new_comps: dict[str, ss.ComponentState] = {}
        passed_comps: dict[str, ss.ComponentState] = {}
        bound_waste_comps: dict[str, float] = {}
        bind_frac_base = float(_pval("big_tuna.unprewet_binding_loss_frac")) if apply_unprewet_adsorption else 0.0
        # Severe cake fouling (> 1.5) adds incremental cake-entrapment loss
        cake_bind = min(0.12, max(0.0, (fouling_index + delta_foul - 1.5) * 0.04))

        for cname, item in well.components.items():
            amt0 = float(item.amount)
            if amt0 <= 0.0:
                continue
            mw = species_molecular_weight_kda(cname, item)
            s_i = mwco_sieving_coefficient(mw, mwco_kda)
            ret_amt = amt0 * (vol_ratio ** s_i)
            pass_amt = amt0 - ret_amt
            bound_amt = 0.0
            if (cname in MACROMOLECULE_SPECIES or mw >= 15.0) and (bind_frac_base > 0.0 or cake_bind > 0.0):
                eff_bind = min(0.45, bind_frac_base + cake_bind)
                bound_amt = ret_amt * eff_bind
                ret_amt = ret_amt - bound_amt
            if ret_amt > 1e-18:
                new_comps[cname] = replace(item, amount=ret_amt)
            else:
                pass_amt += ret_amt
            if pass_amt > 1e-18:
                passed_comps[cname] = replace(item, amount=pass_amt)
            if bound_amt > 1e-18:
                bound_waste_comps[cname] = bound_amt

        new_well = replace(
            well,
            volume_ul=v1,
            droplet_ul=min(float(well.droplet_ul), v1),
            dye_nmol=ret_dye,
            components=ss.components(new_comps),
        )
        return new_well, actual_perm, passed_dye, passed_comps, bound_waste_comps, flux, fouling_index + delta_foul

    def _draw_buffer_into_well(
        self,
        world: LabWorld,
        *,
        buffer_carrier: Carrier,
        filter_carrier: Carrier,
        well_name: str,
        wanted_ul: float,
        job_id: str,
        op: str,
    ) -> float:
        """Draw fresh exchange buffer from buffer_plate into filter_plate with exact mass balance."""
        buf_w = buffer_carrier.plate.wells.get(well_name)
        if buf_w is None:
            return 0.0
        avail = max(0.0, float(buf_w.volume_ul) - float(buf_w.droplet_ul))
        drawn = min(float(wanted_ul), avail)
        if drawn <= 1e-12:
            return 0.0
        frac = drawn / max(1e-12, float(buf_w.volume_ul))
        taken_dye = float(buf_w.dye_nmol) * frac
        rem_dye = float(buf_w.dye_nmol) - taken_dye
        taken_comps: dict[str, ss.ComponentState] = {}
        rem_comps: dict[str, ss.ComponentState] = {}
        for cname, item in buf_w.components.items():
            amt0 = float(item.amount)
            t_amt = amt0 * frac
            r_amt = amt0 - t_amt
            if t_amt > 1e-18:
                taken_comps[cname] = replace(item, amount=t_amt)
            if r_amt > 1e-18:
                rem_comps[cname] = replace(item, amount=r_amt)

        rem_vol = max(0.0, float(buf_w.volume_ul) - drawn)
        buffer_carrier.plate.wells[well_name] = replace(
            buf_w,
            volume_ul=rem_vol,
            droplet_ul=min(float(buf_w.droplet_ul), rem_vol),
            dye_nmol=rem_dye,
            components=ss.components(rem_comps),
        )
        dst_w = filter_carrier.plate.wells[well_name]
        filter_carrier.plate.wells[well_name] = replace(
            dst_w,
            volume_ul=float(dst_w.volume_ul) + drawn,
            dye_nmol=float(dst_w.dye_nmol) + taken_dye,
            components=ss.components(_merge_component_dict(dst_w.components, taken_comps)),
        )
        log = world.lineage
        if log is not None:
            src_sid = lin.held(log, buffer_carrier.id, well_name, buffer_carrier.plate.wells[well_name], time_s=float(world.time_s))
            dst_sid = lin.held(log, filter_carrier.id, well_name, filter_carrier.plate.wells[well_name], time_s=float(world.time_s))
            ev = log.record(
                "transfer",
                instrument=self._device_id,
                time_s=float(world.time_s),
                inputs=((src_sid, float(drawn)),),
                outputs=((dst_sid, (filter_carrier.id, well_name), float(drawn)),),
                params={"op": op, "stream": "exchange_buffer_topup", "job_id": job_id},
                loss_ul=0.0,
            )
            if taken_dye > 0.0:
                log.record_component_receipt(ev.seq, dst_sid, "transferred", ss.DYE, "nmol", float(taken_dye))
            for cname, item in sorted(taken_comps.items()):
                unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "unit"
                log.record_component_receipt(ev.seq, dst_sid, "transferred", cname, unit, float(item.amount))
        return drawn

    def _execute_settled_job(
        self,
        world: LabWorld,
        active: _ActiveR3Job,
        *,
        cancelled: bool,
        elapsed_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        self._chamber_sealed = False
        op = active.op
        plan = active.plan
        filter_c = self._confirmed_carrier("filter_plate")
        waste_c = self._optional_carrier("waste_plate")
        wlist: list[str] = list(plan["wells"])
        world.clock.settle_wells(filter_c.plate, tuple(wlist))
        if waste_c is not None:
            world.clock.settle_wells(waste_c.plate, tuple(wlist))

        if op == "prewet_membrane":
            buf_c = self._confirmed_carrier("buffer_plate")
            world.clock.settle_wells(buf_c.plate, tuple(wlist))
            vol = float(plan["buffer_volume_ul"])
            p_psi = float(plan["pressure_psi"])
            wells_out = []
            flushed_total = 0.0
            for wn in wlist:
                if cancelled:
                    wells_out.append({"well": wn, "status": "cancelled", "flushed_ul": 0.0})
                    continue
                buf_w = buf_c.plate.wells.get(wn)
                avail_buf = 0.0 if buf_w is None else max(0.0, float(buf_w.volume_ul) - float(buf_w.droplet_ul))
                drawn = min(vol, avail_buf)
                if drawn <= 1e-9 or buf_w is None:
                    wells_out.append({"well": wn, "status": "buffer_depleted", "flushed_ul": 0.0})
                    continue
                # Flush pure conditioning buffer from buffer_plate through membrane directly into waste_plate / waste ledger
                frac = drawn / max(1e-12, float(buf_w.volume_ul))
                f_dye = float(buf_w.dye_nmol) * frac
                f_comps = {k: replace(v, amount=float(v.amount) * frac) for k, v in buf_w.components.items() if float(v.amount) > 0.0}
                r_comps = {k: replace(v, amount=float(v.amount) * (1.0 - frac)) for k, v in buf_w.components.items() if float(v.amount) * (1.0 - frac) > 1e-18}
                rem_v = max(0.0, float(buf_w.volume_ul) - drawn)
                buf_c.plate.wells[wn] = replace(
                    buf_w,
                    volume_ul=rem_v,
                    droplet_ul=min(float(buf_w.droplet_ul), rem_v),
                    dye_nmol=max(0.0, float(buf_w.dye_nmol) - f_dye),
                    components=ss.components(r_comps),
                )
                self._route_permeate(
                    world,
                    filter_carrier=buf_c,
                    waste_carrier=waste_c,
                    well_name=wn,
                    permeate_ul=drawn,
                    passed_dye=f_dye,
                    passed_comps=f_comps,
                    bound_waste_comps={},
                    job_id=active.job_id,
                    op=op,
                )
                flushed_total += drawn
                wells_out.append({"well": wn, "status": "ok", "flushed_ul": round(drawn, 3)})
            world.clock.commit_settlements(filter_c.plate)
            world.clock.commit_settlements(buf_c.plate)
            if waste_c is not None:
                world.clock.commit_settlements(waste_c.plate)
            if not cancelled and flushed_total > 0.0:
                self._membrane_prewet = True
                self._add_consumable("big_tuna_nitrogen_cycles", 1.0)
            return (
                {
                    "op": op,
                    "membrane_prewet": self._membrane_prewet,
                    "pressure_psi": p_psi,
                    "total_flushed_ul": round(flushed_total, 3),
                    "wells": wells_out,
                    "cancelled": cancelled,
                },
                {"prewet_completed": self._membrane_prewet, "flushed_total_ul": flushed_total},
            )

        noise_sd = float(_pval("big_tuna.acoustic_volume_noise_ul"))
        p_psi = float(plan["pressure_psi"])
        rpm = float(plan["orbital_rpm"])
        mwco = float(plan["mwco_kda"])
        min_ret = float(_pval("big_tuna.min_retentate_volume_ul"))
        was_prewet = self._membrane_prewet

        if op == "run_buffer_exchange":
            buf_c = self._confirmed_carrier("buffer_plate")
            world.clock.settle_wells(buf_c.plate, tuple(wlist))
            cycles = int(plan["cycles"])
            pct_rem = float(plan["percent_removal"]) / 100.0
            conc_f = float(plan["target_concentration_factor"])
            max_cyc_s = float(plan["max_cycle_duration_s"])
            wells_pub: list[dict[str, Any]] = []
            wells_truth: dict[str, dict[str, Any]] = {}

            for wn in wlist:
                cur_w = filter_c.plate.wells.get(wn)
                if cancelled:
                    v_cur = 0.0 if cur_w is None else float(cur_w.volume_ul)
                    wells_pub.append(
                        {
                            "well": wn,
                            "status": "cancelled",
                            "achieved_cycles": 0,
                            "measured_volume_ul": round(max(0.0, v_cur + self._rng.gauss(0.0, noise_sd)), 2),
                            "permeate_removed_ul": 0.0,
                            "buffer_added_ul": 0.0,
                            "estimated_exchange_fraction": 0.0,
                            "mean_flux_ul_min": 0.0,
                            "fouling_alarm": False,
                        }
                    )
                    wells_truth[wn] = {"status": "cancelled"}
                    continue
                if cur_w is None or float(cur_w.volume_ul) <= min_ret + 1e-6:
                    wells_pub.append({"well": wn, "status": "insufficient_sample", "measured_volume_ul": 0.0})
                    wells_truth[wn] = {"status": "insufficient_sample"}
                    continue
                v_init = float(cur_w.volume_ul)
                init_macro = {k: float(v.amount) for k, v in cur_w.components.items() if k in MACROMOLECULE_SPECIES}
                init_small = {k: float(v.amount) for k, v in cur_w.components.items() if k not in MACROMOLECULE_SPECIES}
                init_dye = float(cur_w.dye_nmol)
                foul = self._fouling_by_well.get(wn, 0.0)
                total_perm = 0.0
                total_buf = 0.0
                flux_samples: list[float] = []
                achieved_cycles = 0
                status = "ok"

                for _cyc in range(cycles):
                    if cancelled:
                        break
                    v_now = float(filter_c.plate.wells[wn].volume_ul)
                    target_rem = max(0.0, min(v_now * pct_rem, v_now - min_ret))
                    apply_bind = (not was_prewet) and (wn not in self._unprewet_binding_applied)
                    new_w, perm_ul, p_dye, p_comps, b_comps, flux, foul = self._press_well_step(
                        filter_c.plate.wells[wn],
                        target_remove_ul=target_rem,
                        pressure_psi=p_psi,
                        orbital_rpm=rpm,
                        mwco_kda=mwco,
                        max_step_s=max_cyc_s,
                        prewet=was_prewet,
                        fouling_index=foul,
                        apply_unprewet_adsorption=apply_bind,
                    )
                    if apply_bind:
                        self._unprewet_binding_applied.add(wn)
                    filter_c.plate.wells[wn] = new_w
                    self._route_permeate(
                        world,
                        filter_carrier=filter_c,
                        waste_carrier=waste_c,
                        well_name=wn,
                        permeate_ul=perm_ul,
                        passed_dye=p_dye,
                        passed_comps=p_comps,
                        bound_waste_comps=b_comps,
                        job_id=active.job_id,
                        op=op,
                    )
                    total_perm += perm_ul
                    flux_samples.append(flux)
                    if target_rem > 1e-6 and perm_ul < 0.45 * target_rem:
                        status = "fouling_stalled"
                    drawn = self._draw_buffer_into_well(
                        world,
                        buffer_carrier=buf_c,
                        filter_carrier=filter_c,
                        well_name=wn,
                        wanted_ul=perm_ul,
                        job_id=active.job_id,
                        op=op,
                    )
                    total_buf += drawn
                    if perm_ul > 1e-6 and drawn + 1e-6 < perm_ul:
                        status = "buffer_depleted"
                    achieved_cycles += 1

                # Optional final concentration step
                if not cancelled and conc_f > 1.0:
                    v_now = float(filter_c.plate.wells[wn].volume_ul)
                    target_v = max(min_ret, v_init / conc_f)
                    rem_target = max(0.0, v_now - target_v)
                    new_w, perm_ul, p_dye, p_comps, b_comps, flux, foul = self._press_well_step(
                        filter_c.plate.wells[wn],
                        target_remove_ul=rem_target,
                        pressure_psi=p_psi,
                        orbital_rpm=rpm,
                        mwco_kda=mwco,
                        max_step_s=max_cyc_s,
                        prewet=was_prewet,
                        fouling_index=foul,
                        apply_unprewet_adsorption=False,
                    )
                    filter_c.plate.wells[wn] = new_w
                    self._route_permeate(
                        world,
                        filter_carrier=filter_c,
                        waste_carrier=waste_c,
                        well_name=wn,
                        permeate_ul=perm_ul,
                        passed_dye=p_dye,
                        passed_comps=p_comps,
                        bound_waste_comps=b_comps,
                        job_id=active.job_id,
                        op=op,
                    )
                    total_perm += perm_ul
                    flux_samples.append(flux)
                    if rem_target > 1e-6 and perm_ul < 0.45 * rem_target:
                        status = "fouling_stalled"

                self._fouling_by_well[wn] = foul
                final_w = filter_c.plate.wells[wn]
                v_final = float(final_w.volume_ul)
                mean_flux = sum(flux_samples) / len(flux_samples) if flux_samples else 0.0
                # Nominal volume-based exchange estimate (publicly observable from acoustic volumes only!)
                dia_vols = total_perm / max(1e-6, v_init)
                est_exch = max(0.0, min(0.9999, 1.0 - exp(-dia_vols)))
                noisy_vol = max(0.0, v_final + self._rng.gauss(0.0, noise_sd))
                if cancelled:
                    status = "cancelled"
                    fouling_alarm = False
                else:
                    fouling_alarm = (status == "fouling_stalled") or (bool(flux_samples) and mean_flux < 4.0)
                wells_pub.append(
                    {
                        "well": wn,
                        "status": status,
                        "achieved_cycles": achieved_cycles,
                        "measured_volume_ul": round(noisy_vol, 2),
                        "permeate_removed_ul": round(total_perm, 2),
                        "buffer_added_ul": round(total_buf, 2),
                        "estimated_exchange_fraction": round(est_exch, 5),
                        "mean_flux_ul_min": round(mean_flux, 3),
                        "fouling_alarm": bool(fouling_alarm),
                    }
                )
                # Evaluator truth record
                macro_rec = {
                    k: (float(final_w.amount(k)) / amt0 if amt0 > 0.0 else 1.0)
                    for k, amt0 in init_macro.items()
                }
                small_res = {
                    k: (float(final_w.amount(k)) / amt0 if amt0 > 0.0 else 0.0)
                    for k, amt0 in init_small.items()
                }
                if init_dye > 0.0:
                    small_res[ss.DYE] = float(final_w.dye_nmol) / init_dye
                wells_truth[wn] = {
                    "status": status,
                    "true_final_volume_ul": v_final,
                    "true_concentration_factor": v_init / max(1e-6, v_final),
                    "true_macro_recovery": macro_rec,
                    "true_small_residual_fraction": small_res,
                    "true_fouling_index": foul,
                    "was_prewet": was_prewet,
                    "mwco_kda": mwco,
                }

            world.clock.commit_settlements(filter_c.plate)
            world.clock.commit_settlements(buf_c.plate)
            if waste_c is not None:
                world.clock.commit_settlements(waste_c.plate)
            executed_wells = sum(1 for row in wells_pub if int(row.get("achieved_cycles", 0)) > 0)
            executed_cycles = max((int(row.get("achieved_cycles", 0)) for row in wells_pub), default=0)
            if not cancelled:
                self._runs_completed += 1
            self._last_uf_truth = wells_truth
            if executed_wells > 0:
                self._add_consumable("big_tuna_unfilter_wells", float(executed_wells))
            if executed_cycles > 0:
                self._add_consumable("big_tuna_nitrogen_cycles", float(executed_cycles))
            return (
                {
                    "op": op,
                    "mwco_kda": mwco,
                    "pressure_psi": p_psi,
                    "orbital_rpm": rpm,
                    "cycles": cycles,
                    "wells": wells_pub,
                    "cancelled": cancelled,
                },
                {"wells_truth": wells_truth, "mwco_kda": mwco, "was_prewet": was_prewet},
            )

        # concentrate_wells
        tf = float(plan["target_factor"])
        max_s = float(plan["max_duration_s"])
        wells_pub = []
        wells_truth = {}
        for wn in wlist:
            cur_w = filter_c.plate.wells.get(wn)
            if cancelled:
                v_cur = 0.0 if cur_w is None else float(cur_w.volume_ul)
                wells_pub.append(
                    {
                        "well": wn,
                        "status": "cancelled",
                        "measured_volume_ul": round(max(0.0, v_cur + self._rng.gauss(0.0, noise_sd)), 2),
                        "permeate_removed_ul": 0.0,
                        "achieved_volume_factor": 1.0,
                        "mean_flux_ul_min": 0.0,
                        "fouling_alarm": False,
                    }
                )
                wells_truth[wn] = {"status": "cancelled"}
                continue
            if cur_w is None or float(cur_w.volume_ul) <= min_ret + 1e-6:
                wells_pub.append({"well": wn, "status": "insufficient_sample", "measured_volume_ul": 0.0})
                wells_truth[wn] = {"status": "insufficient_sample"}
                continue
            v_init = float(cur_w.volume_ul)
            init_macro = {k: float(v.amount) for k, v in cur_w.components.items() if k in MACROMOLECULE_SPECIES}
            foul = self._fouling_by_well.get(wn, 0.0)
            target_v = max(min_ret, v_init / tf)
            rem_target = max(0.0, v_init - target_v)
            # Sub-step into 4 increments to capture rising viscosity during concentration accurately
            total_perm = 0.0
            fluxes: list[float] = []
            for _sub in range(4):
                if cancelled:
                    break
                cur_v = float(filter_c.plate.wells[wn].volume_ul)
                sub_rem = max(0.0, min(rem_target / 4.0, cur_v - target_v))
                if sub_rem <= 1e-9:
                    break
                apply_bind = (not was_prewet) and (wn not in self._unprewet_binding_applied)
                new_w, perm_ul, p_dye, p_comps, b_comps, flux, foul = self._press_well_step(
                    filter_c.plate.wells[wn],
                    target_remove_ul=sub_rem,
                    pressure_psi=p_psi,
                    orbital_rpm=rpm,
                    mwco_kda=mwco,
                    max_step_s=max_s / 4.0,
                    prewet=was_prewet,
                    fouling_index=foul,
                    apply_unprewet_adsorption=apply_bind,
                )
                if apply_bind:
                    self._unprewet_binding_applied.add(wn)
                filter_c.plate.wells[wn] = new_w
                self._route_permeate(
                    world,
                    filter_carrier=filter_c,
                    waste_carrier=waste_c,
                    well_name=wn,
                    permeate_ul=perm_ul,
                    passed_dye=p_dye,
                    passed_comps=p_comps,
                    bound_waste_comps=b_comps,
                    job_id=active.job_id,
                    op=op,
                )
                total_perm += perm_ul
                fluxes.append(flux)
            self._fouling_by_well[wn] = foul
            final_w = filter_c.plate.wells[wn]
            v_final = float(final_w.volume_ul)
            mean_flux = sum(fluxes) / len(fluxes) if fluxes else 0.0
            if cancelled:
                status = "cancelled"
                fouling_alarm = False
            else:
                status = "fouling_stalled" if (rem_target > 1e-6 and total_perm < 0.50 * rem_target) else "ok"
                fouling_alarm = bool(status == "fouling_stalled" or (bool(fluxes) and mean_flux < 4.0))
            noisy_vol = max(0.0, v_final + self._rng.gauss(0.0, noise_sd))
            wells_pub.append(
                {
                    "well": wn,
                    "status": status,
                    "measured_volume_ul": round(noisy_vol, 2),
                    "permeate_removed_ul": round(total_perm, 2),
                    "achieved_volume_factor": round(v_init / max(1e-6, v_final), 3),
                    "mean_flux_ul_min": round(mean_flux, 3),
                    "fouling_alarm": fouling_alarm,
                }
            )
            wells_truth[wn] = {
                "status": status,
                "true_final_volume_ul": v_final,
                "true_concentration_factor": v_init / max(1e-6, v_final),
                "true_macro_recovery": {
                    k: (float(final_w.amount(k)) / amt0 if amt0 > 0.0 else 1.0)
                    for k, amt0 in init_macro.items()
                },
                "true_fouling_index": foul,
                "was_prewet": was_prewet,
                "mwco_kda": mwco,
            }

        world.clock.commit_settlements(filter_c.plate)
        if waste_c is not None:
            world.clock.commit_settlements(waste_c.plate)
        executed_wells = sum(1 for row in wells_pub if float(row.get("permeate_removed_ul", 0.0)) > 0.0)
        if not cancelled:
            self._runs_completed += 1
        self._last_uf_truth = wells_truth
        if executed_wells > 0:
            self._add_consumable("big_tuna_unfilter_wells", float(executed_wells))
            self._add_consumable("big_tuna_nitrogen_cycles", 1.0)
        return (
            {
                "op": op,
                "mwco_kda": mwco,
                "pressure_psi": p_psi,
                "orbital_rpm": rpm,
                "target_factor": tf,
                "wells": wells_pub,
                "cancelled": cancelled,
            },
            {"wells_truth": wells_truth, "mwco_kda": mwco, "was_prewet": was_prewet},
        )


# ---------------------------------------------------------------------------
# 2. WorldBioXp9600Adapter (Telesis Bio BioXp 9600 DNA / mRNA Synthesis)
# ---------------------------------------------------------------------------


class WorldBioXp9600Adapter(_WorldSimReadyR3Base):
    """Unified LabWorld adapter for Telesis Bio BioXp 9600 DNA assembly and mRNA synthesis."""

    ASSET_ID = "telesis_bioxp_9600"
    LABEL = "Telesis Bio BioXp 9600"
    SLOTS = BIOXP_SLOTS
    ACCESS_FIELD = "hood_open"

    def _init_instrument_state(self) -> None:
        self._cycler_lid_locked: bool = False
        self._cartridge_lot_id: str = "BIOXP-LOT-STD-01"
        self._cartridge_expiry_s: float = 86_400.0 * 30.0
        self._cartridge_reactions_remaining: int = 96
        self._runs_completed: int = 0
        self._last_synthesis_truth: dict[str, dict[str, Any]] = {}

    open_hood = _WorldSimReadyR3Base.open_access
    close_hood = _WorldSimReadyR3Base.close_access

    def _extra_public_state(self) -> dict[str, Any]:
        return {
            "cycler_lid_locked": self._cycler_lid_locked,
            "cartridge_lot_id": self._cartridge_lot_id,
            "cartridge_expiry_s": self._cartridge_expiry_s,
            "cartridge_reactions_remaining": self._cartridge_reactions_remaining,
            "runs_completed": self._runs_completed,
        }

    def _extra_hidden_state(self) -> dict[str, Any]:
        return {
            "last_synthesis_truth": deepcopy(self._last_synthesis_truth),
        }

    def lock_cycler_lid(self) -> dict[str, Any]:
        """Engage and lock the onboard thermal cycler heated lid before high-temperature runs."""
        self._require_idle()
        self._cycler_lid_locked = True
        return self.inspect()

    def unlock_cycler_lid(self) -> dict[str, Any]:
        """Release the onboard thermal cycler heated lid."""
        self._require_idle()
        self._cycler_lid_locked = False
        return self.inspect()

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise SimReadyR3AdapterError("InvalidParameter", "params must be a mapping")
        allowed = {"cycler_lid_locked", "cartridge_lot_id", "cartridge_expiry_s", "cartridge_reactions_remaining"}
        extra = sorted(set(params) - allowed)
        if extra:
            raise SimReadyR3AdapterError("InvalidParameter", f"Unknown BioXp 9600 parameters: {extra}")
        self._require_idle()
        if "cycler_lid_locked" in params:
            raw_lid = params["cycler_lid_locked"]
            if not isinstance(raw_lid, bool):
                raise SimReadyR3AdapterError("InvalidParameter", "cycler_lid_locked must be a boolean")
            if raw_lid:
                self.lock_cycler_lid()
            else:
                self.unlock_cycler_lid()
        if any(k in params for k in ("cartridge_lot_id", "cartridge_expiry_s", "cartridge_reactions_remaining")):
            self.configure_cartridge_lot(
                lot_id=params.get("cartridge_lot_id", self._cartridge_lot_id),
                expiry_s=params.get("cartridge_expiry_s", self._cartridge_expiry_s),
                remaining_reactions=params.get("cartridge_reactions_remaining", self._cartridge_reactions_remaining),
            )
        return self.inspect()

    def start_operation(self, operation: str | None = None, **kwargs: Any) -> dict[str, Any]:
        op = "synthesize_dna" if operation is None else str(operation)
        if op == "lock_cycler_lid":
            return self.lock_cycler_lid()
        if op == "unlock_cycler_lid":
            return self.unlock_cycler_lid()
        if op == "configure_cartridge_lot":
            return self.configure_cartridge_lot(**kwargs)
        if op == "synthesize_dna":
            return self.synthesize_dna(**kwargs)
        if op == "synthesize_mrna":
            return self.synthesize_mrna(**kwargs)
        raise SimReadyR3AdapterError(
            "InvalidParameter",
            f"{self._device_id} supports lock_cycler_lid, unlock_cycler_lid, configure_cartridge_lot, synthesize_dna, or synthesize_mrna, got {op!r}",
        )

    def configure_cartridge_lot(
        self,
        *,
        lot_id: str,
        expiry_s: float,
        remaining_reactions: int = 96,
    ) -> dict[str, Any]:
        """Register the mounted reagent cartridge barcode lot metadata (expiry timestamp & quota)."""
        self._require_idle()
        lid = _check_nonempty_str(lot_id, name="lot_id")
        exp_s = _check_nonnegative_finite(expiry_s, name="expiry_s")
        if isinstance(remaining_reactions, bool) or not isinstance(remaining_reactions, int) or remaining_reactions < 0 or remaining_reactions > 384:
            raise SimReadyR3AdapterError("InvalidParameter", f"remaining_reactions must be int in [0, 384], got {remaining_reactions!r}")
        self._cartridge_lot_id = lid
        self._cartridge_expiry_s = exp_s
        self._cartridge_reactions_remaining = remaining_reactions
        return self.inspect()

    def synthesize_dna(
        self,
        wells: Sequence[str],
        *,
        target_length_bp: int = 1200,
        reaction_volume_ul: float = 50.0,
        anneal_temp_c: float = 62.0,
        cycles: int = 25,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a BioXp 9600 automated DNA synthesis / cloning assembly run (no 0-time truth oracle)."""
        self._require_idle()
        self._require_access_closed()
        reag_c = self._confirmed_carrier("reagent_cartridge")
        out_c = self._confirmed_carrier("output_plate")
        wlist = _check_well_list(out_c, wells)
        _check_well_list(reag_c, wlist)
        len_lo, len_hi = _pval("bioxp.dna_length_range_bp")
        vol_lo, vol_hi = _pval("bioxp.reaction_volume_range_ul")
        if isinstance(target_length_bp, bool) or not isinstance(target_length_bp, int) or not len_lo <= target_length_bp <= len_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"target_length_bp must be int in [{len_lo}, {len_hi}]")
        rvol = _check_positive_finite(reaction_volume_ul, name="reaction_volume_ul")
        if rvol < vol_lo or rvol > vol_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"reaction_volume_ul ({rvol}) must be in [{vol_lo}, {vol_hi}] uL")
        atemp = _check_positive_finite(anneal_temp_c, name="anneal_temp_c")
        if atemp < 45.0 or atemp > 75.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"anneal_temp_c ({atemp}) must be in [45, 75] C")
        if isinstance(cycles, bool) or not isinstance(cycles, int) or not 5 <= cycles <= 45:
            raise SimReadyR3AdapterError("InvalidParameter", f"cycles must be int in [5, 45]")

        dur_s = 1800.0 + 45.0 * float(cycles) + 0.15 * float(target_length_bp)
        plan = {
            "mode": "dna_assembly",
            "wells": list(wlist),
            "target_length_bp": target_length_bp,
            "reaction_volume_ul": rvol,
            "anneal_temp_c": atemp,
            "cycles": cycles,
        }
        return self._admit_job(
            op="synthesize_dna",
            duration_s=dur_s,
            plan=plan,
            public_params=dict(plan),
            job_id=job_id,
        )

    def synthesize_mrna(
        self,
        wells: Sequence[str],
        *,
        transcript_length_nt: int = 1800,
        reaction_volume_ul: float = 50.0,
        ivt_temp_c: float = 37.0,
        incubation_minutes: float = 120.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Admit a BioXp 9600 automated mRNA IVT synthesis run reusing the dna_ivt kernel."""
        self._require_idle()
        self._require_access_closed()
        reag_c = self._confirmed_carrier("reagent_cartridge")
        out_c = self._confirmed_carrier("output_plate")
        wlist = _check_well_list(out_c, wells)
        _check_well_list(reag_c, wlist)
        len_lo, len_hi = _pval("bioxp.mrna_length_range_nt")
        vol_lo, vol_hi = _pval("bioxp.reaction_volume_range_ul")
        if isinstance(transcript_length_nt, bool) or not isinstance(transcript_length_nt, int) or not len_lo <= transcript_length_nt <= len_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"transcript_length_nt must be int in [{len_lo}, {len_hi}]")
        rvol = _check_positive_finite(reaction_volume_ul, name="reaction_volume_ul")
        if rvol < vol_lo or rvol > vol_hi:
            raise SimReadyR3AdapterError("InvalidParameter", f"reaction_volume_ul ({rvol}) must be in [{vol_lo}, {vol_hi}] uL")
        temp = _check_positive_finite(ivt_temp_c, name="ivt_temp_c")
        if temp < 25.0 or temp > 55.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"ivt_temp_c ({temp}) must be in [25, 55] C")
        mins = _check_positive_finite(incubation_minutes, name="incubation_minutes")
        if mins < 15.0 or mins > 360.0:
            raise SimReadyR3AdapterError("InvalidParameter", f"incubation_minutes ({mins}) must be in [15, 360] min")

        dur_s = mins * 60.0
        plan = {
            "mode": "mrna_ivt",
            "wells": list(wlist),
            "transcript_length_nt": transcript_length_nt,
            "reaction_volume_ul": rvol,
            "ivt_temp_c": temp,
            "incubation_minutes": mins,
        }
        return self._admit_job(
            op="synthesize_mrna",
            duration_s=dur_s,
            plan=plan,
            public_params=dict(plan),
            job_id=job_id,
        )

    def _transfer_aliquot_exact(
        self,
        world: LabWorld,
        *,
        src_carrier: Carrier,
        dst_carrier: Carrier,
        well_name: str,
        wanted_ul: float,
        job_id: str,
        op: str,
        stream: str,
    ) -> float:
        src_w = src_carrier.plate.wells.get(well_name)
        if src_w is None:
            return 0.0
        avail = max(0.0, float(src_w.volume_ul) - float(src_w.droplet_ul))
        drawn = min(float(wanted_ul), avail)
        if drawn <= 1e-12:
            return 0.0
        frac = drawn / max(1e-12, float(src_w.volume_ul))
        t_dye = float(src_w.dye_nmol) * frac
        r_dye = float(src_w.dye_nmol) - t_dye
        t_comps: dict[str, ss.ComponentState] = {}
        r_comps: dict[str, ss.ComponentState] = {}
        for cname, item in src_w.components.items():
            amt0 = float(item.amount)
            t_amt = amt0 * frac
            r_amt = amt0 - t_amt
            if t_amt > 1e-18:
                t_comps[cname] = replace(item, amount=t_amt)
            if r_amt > 1e-18:
                r_comps[cname] = replace(item, amount=r_amt)
        rem_v = max(0.0, float(src_w.volume_ul) - drawn)
        src_carrier.plate.wells[well_name] = replace(
            src_w,
            volume_ul=rem_v,
            droplet_ul=min(float(src_w.droplet_ul), rem_v),
            dye_nmol=r_dye,
            components=ss.components(r_comps),
        )
        dst_w = dst_carrier.plate.wells.get(well_name)
        if dst_w is None:
            dst_w = Well(volume_ul=0.0, dye_nmol=0.0, components=ss.components({}), temperature_c=25.0)
        dst_carrier.plate.wells[well_name] = replace(
            dst_w,
            volume_ul=float(dst_w.volume_ul) + drawn,
            dye_nmol=float(dst_w.dye_nmol) + t_dye,
            components=ss.components(_merge_component_dict(dst_w.components, t_comps)),
        )
        log = world.lineage
        if log is not None:
            src_sid = lin.held(log, src_carrier.id, well_name, src_carrier.plate.wells[well_name], time_s=float(world.time_s))
            dst_sid = lin.held(log, dst_carrier.id, well_name, dst_carrier.plate.wells[well_name], time_s=float(world.time_s))
            ev = log.record(
                "transfer",
                instrument=self._device_id,
                time_s=float(world.time_s),
                inputs=((src_sid, float(drawn)),),
                outputs=((dst_sid, (dst_carrier.id, well_name), float(drawn)),),
                params={"op": op, "stream": stream, "job_id": job_id},
                loss_ul=0.0,
            )
            if t_dye > 0.0:
                log.record_component_receipt(ev.seq, dst_sid, "transferred", ss.DYE, "nmol", float(t_dye))
            for cname, item in sorted(t_comps.items()):
                unit = ss.component_type(cname).unit if cname in ss.REGISTRY else "unit"
                log.record_component_receipt(ev.seq, dst_sid, "transferred", cname, unit, float(item.amount))
        return drawn

    def _consume_well_species(
        self,
        world: LabWorld,
        *,
        carrier: Carrier,
        well_name: str,
        consumed_map: Mapping[str, float],
        job_id: str,
        op: str,
    ) -> None:
        w = carrier.plate.wells[well_name]
        new_comps = dict(w.components)
        actual_consumed: dict[str, float] = {}
        for cname, want in consumed_map.items():
            if want <= 0.0 or cname not in new_comps:
                continue
            item = new_comps[cname]
            amt0 = float(item.amount)
            take = min(amt0, float(want))
            if take <= 1e-18:
                continue
            actual_consumed[cname] = take
            rem = amt0 - take
            if rem > 1e-18:
                new_comps[cname] = replace(item, amount=rem)
            else:
                del new_comps[cname]
        if not actual_consumed:
            return
        carrier.plate.wells[well_name] = replace(w, components=ss.components(new_comps))
        log = world.lineage
        if log is not None:
            sid = lin.held(log, carrier.id, well_name, carrier.plate.wells[well_name], time_s=float(world.time_s))
            ev = log.record(
                "consume",
                instrument=self._device_id,
                time_s=float(world.time_s),
                inputs=((sid, 0.0),),
                outputs=(),
                params={"op": op, "stream": "stoichiometric_reaction_consumption", "job_id": job_id},
                loss_ul=0.0,
            )
            _record_lineage_waste(log, ev.seq, sid, waste_comps=actual_consumed, waste_dye_nmol=0.0, role="consumed")

    def _execute_settled_job(
        self,
        world: LabWorld,
        active: _ActiveR3Job,
        *,
        cancelled: bool,
        elapsed_s: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        op = active.op
        plan = active.plan
        reag_c = self._confirmed_carrier("reagent_cartridge")
        out_c = self._confirmed_carrier("output_plate")
        tmpl_c = self._optional_carrier("template_plate")
        wlist: list[str] = list(plan["wells"])

        world.clock.settle_wells(reag_c.plate, tuple(wlist))
        world.clock.settle_wells(out_c.plate, tuple(wlist))
        if tmpl_c is not None:
            world.clock.settle_wells(tmpl_c.plate, tuple(wlist))

        lid_locked = bool(self._cycler_lid_locked)
        expired = float(world.time_s) > float(self._cartridge_expiry_s)
        lid_evap_frac = 0.012 if lid_locked else float(_pval("bioxp.unlocked_lid_evap_fraction"))
        lid_yield_mult = 1.0 if lid_locked else float(_pval("bioxp.unlocked_lid_yield_factor"))
        exp_mult = float(_pval("bioxp.expired_cartridge_activity_factor")) if expired else 1.0
        noise_cv = float(_pval("bioxp.uv_quant_noise_cv"))
        rvol = float(plan["reaction_volume_ul"])

        wells_pub: list[dict[str, Any]] = []
        wells_truth: dict[str, dict[str, Any]] = {}
        products_meta = out_c._hidden_meta.setdefault("bioxp_products", {})

        for wn in wlist:
            if cancelled:
                wells_pub.append({"well": wn, "status": "cancelled", "estimated_yield_ng": 0.0})
                wells_truth[wn] = {"status": "cancelled"}
                continue
            if self._cartridge_reactions_remaining <= 0:
                wells_pub.append(
                    {
                        "well": wn,
                        "status": "cartridge_depleted",
                        "estimated_yield_ng": 0.0,
                        "estimated_conc_ng_ul": 0.0,
                        "full_length_ratio": 0.0,
                        "measured_volume_ul": round(float(out_c.plate.wells[wn].volume_ul), 2),
                        "thermal_lid_warning": not lid_locked,
                        "cartridge_warning": True,
                    }
                )
                wells_truth[wn] = {
                    "status": "cartridge_depleted",
                    "true_yield_ng": 0.0,
                    "expired_cartridge": expired,
                    "lid_locked": lid_locked,
                }
                continue

            # Draw template (20% of reaction volume if template_plate mounted) and reagent master mix (80% or 100%)
            tmpl_want = rvol * 0.20 if tmpl_c is not None else 0.0
            reag_want = rvol - tmpl_want
            drawn_reag = self._transfer_aliquot_exact(
                world,
                src_carrier=reag_c,
                dst_carrier=out_c,
                well_name=wn,
                wanted_ul=reag_want,
                job_id=active.job_id,
                op=op,
                stream="reagent_cartridge_dispense",
            )
            drawn_tmpl = (
                self._transfer_aliquot_exact(
                    world,
                    src_carrier=tmpl_c,
                    dst_carrier=out_c,
                    well_name=wn,
                    wanted_ul=tmpl_want,
                    job_id=active.job_id,
                    op=op,
                    stream="template_dispense",
                )
                if tmpl_c is not None
                else 0.0
            )
            if drawn_reag + 1e-6 < reag_want * 0.50:
                wells_pub.append(
                    {
                        "well": wn,
                        "status": "cartridge_depleted",
                        "estimated_yield_ng": 0.0,
                        "estimated_conc_ng_ul": 0.0,
                        "full_length_ratio": 0.0,
                        "measured_volume_ul": round(float(out_c.plate.wells[wn].volume_ul), 2),
                        "thermal_lid_warning": not lid_locked,
                        "cartridge_warning": True,
                    }
                )
                wells_truth[wn] = {
                    "status": "cartridge_depleted",
                    "true_yield_ng": 0.0,
                    "drawn_reag_ul": drawn_reag,
                    "expired_cartridge": expired,
                    "lid_locked": lid_locked,
                }
                continue

            self._cartridge_reactions_remaining -= 1
            self._add_consumable("bioxp_cartridge_reactions", 1.0)
            self._add_consumable("bioxp_tip_uses", 2.0)

            cur_w = out_c.plate.wells[wn]
            v_pre_evap = float(cur_w.volume_ul)
            evap_ul = v_pre_evap * lid_evap_frac
            v_post = max(1.0, v_pre_evap - evap_ul)
            actual_evap = max(0.0, v_pre_evap - v_post)
            if actual_evap > 0.0:
                out_c.plate.wells[wn] = replace(
                    cur_w,
                    volume_ul=v_post,
                    droplet_ul=min(float(cur_w.droplet_ul), v_post),
                )
                # Record device-driven cycler evaporation on UnifiedLabClock so LabWorld.conservation_report is exact!
                world.clock.record_evaporation(out_c.plate, wn, actual_evap)
                cur_w = out_c.plate.wells[wn]

            if plan["mode"] == "dna_assembly":
                length_bp = int(plan["target_length_bp"])
                cycles = int(plan["cycles"])
                dntp_have = float(cur_w.amount(dna_samples.DNTP))
                # Reuse dna_synthesis coupling length math (error-corrected 50 bp tile blocks)
                coupling = float(_pval("bioxp.oligo_coupling_efficiency"))
                tile_steps = max(1, length_bp // 25)
                base_full_len = max(0.25, min(0.99, coupling ** tile_steps))
                # Stoichiometric dNTP need (~1.85 nmol per ug dsDNA = 0.00185 nmol/ng; target ~2500 ng nominal)
                nominal_yield_ng = 2600.0 * min(1.0, cycles / 25.0) * (0.85 + 0.15 * min(1.0, drawn_tmpl / max(1e-6, tmpl_want) if tmpl_want > 0 else 1.0))
                need_dntp_nmol = nominal_yield_ng * 0.00308
                ration = float(dna_ivt.ntp_ration(dntp_have, max(1e-6, need_dntp_nmol)))
                eff_mult = lid_yield_mult * exp_mult * ration
                true_yield_ng = nominal_yield_ng * eff_mult
                full_len_ratio = max(0.08, min(0.99, base_full_len * (0.98 if lid_locked else 0.52) * (1.0 if not expired else 0.65)))
                consumed_dntp = min(dntp_have, need_dntp_nmol * eff_mult)
                self._consume_well_species(
                    world,
                    carrier=out_c,
                    well_name=wn,
                    consumed_map={dna_samples.DNTP: consumed_dntp},
                    job_id=active.job_id,
                    op=op,
                )
                status = "ok"
                if expired:
                    status = "cartridge_expired"
                elif not lid_locked:
                    status = "evaporation_degraded"
                elif dntp_have <= 1e-6:
                    status = "reagent_missing"
                true_conc = true_yield_ng / max(1.0, v_post)
                est_yield = max(0.0, true_yield_ng * (1.0 + self._rng.gauss(0.0, noise_cv)))
                est_conc = est_yield / max(1.0, v_post)
                products_meta[wn] = {
                    "mode": "dna_assembly",
                    "length_bp": length_bp,
                    "true_yield_ng": true_yield_ng,
                    "full_length_ratio": full_len_ratio,
                }
                wells_pub.append(
                    {
                        "well": wn,
                        "status": status,
                        "target_length_bp": length_bp,
                        "estimated_yield_ng": round(est_yield, 2),
                        "estimated_conc_ng_ul": round(est_conc, 3),
                        "full_length_ratio": round(full_len_ratio, 4),
                        "measured_volume_ul": round(v_post, 2),
                        "thermal_lid_warning": not lid_locked,
                        "cartridge_warning": expired,
                    }
                )
                wells_truth[wn] = {
                    "status": status,
                    "true_yield_ng": true_yield_ng,
                    "true_conc_ng_ul": true_conc,
                    "true_full_length_ratio": full_len_ratio,
                    "evaporated_ul": actual_evap,
                    "consumed_dntp_nmol": consumed_dntp,
                    "expired_cartridge": expired,
                    "lid_locked": lid_locked,
                }
            else:
                # mRNA IVT mode reusing dna_ivt kinetics (q_factor, inactivation_rate, ntp_ration, degradation_per_nt_s)
                length_nt = int(plan["transcript_length_nt"])
                ivt_temp = float(plan["ivt_temp_c"])
                inc_s = float(plan["incubation_minutes"]) * 60.0
                # Unlocked heated lid creates condensation reflux / hotspot overheating (+14 C effective stress)
                eff_temp = ivt_temp if lid_locked else (ivt_temp + 14.0)
                q_t = float(dna_ivt.q_factor(eff_temp))
                k_inact = float(dna_ivt.inactivation_rate(eff_temp))
                # Integrate active enzyme fraction over incubation duration
                active_int = (1.0 - exp(-k_inact * inc_s)) / max(1e-12, k_inact * inc_s) if k_inact > 1e-12 else 1.0
                ntp_have = float(cur_w.amount(dna_samples.NTP))
                t7_have = float(cur_w.amount(dna_samples.T7_RNAP))
                tmpl_ng = float(cur_w.amount(dna_samples.TEMPLATE)) + float(cur_w.amount("dsDNA"))
                # Nominal IVT synthesis rate driven by template, T7 polymerase, Q10, and enzyme persistence
                tmpl_factor = min(1.0, tmpl_ng / 250.0) if tmpl_ng > 0.0 else 0.0
                enz_factor = min(1.0, t7_have / 50.0) if t7_have > 0.0 else 0.15
                nominal_mrna_ng = 18_000.0 * q_t * active_int * tmpl_factor * enz_factor * min(1.2, inc_s / 7200.0)
                need_ntp_nmol = nominal_mrna_ng * 0.00312
                ration = float(dna_ivt.ntp_ration(ntp_have, max(1e-6, need_ntp_nmol)))
                # Thermal hydrolysis integrity via dna_ivt.degradation_per_nt_s
                deg_rate = float(dna_ivt.degradation_per_nt_s(cur_w, eff_temp))
                integrity = max(0.05, min(0.99, exp(-deg_rate * float(length_nt) * inc_s * (1.0 if lid_locked else 6.0))))
                eff_mult = lid_yield_mult * exp_mult * ration
                true_yield_ng = nominal_mrna_ng * eff_mult
                consumed_ntp = min(ntp_have, need_ntp_nmol * eff_mult)
                inactivated_t7 = t7_have * (1.0 - exp(-k_inact * inc_s)) * (1.0 if not expired else 0.85)
                self._consume_well_species(
                    world,
                    carrier=out_c,
                    well_name=wn,
                    consumed_map={
                        dna_samples.NTP: consumed_ntp,
                        dna_samples.T7_RNAP: inactivated_t7,
                    },
                    job_id=active.job_id,
                    op=op,
                )
                status = "ok"
                if expired:
                    status = "cartridge_expired"
                elif not lid_locked:
                    status = "evaporation_degraded"
                elif tmpl_ng <= 1e-6 or ntp_have <= 1e-6:
                    status = "reagent_missing"
                true_conc = true_yield_ng / max(1.0, v_post)
                est_yield = max(0.0, true_yield_ng * (1.0 + self._rng.gauss(0.0, noise_cv)))
                est_conc = est_yield / max(1.0, v_post)
                products_meta[wn] = {
                    "mode": "mrna_ivt",
                    "length_nt": length_nt,
                    "true_yield_ng": true_yield_ng,
                    "transcript_integrity": integrity,
                }
                wells_pub.append(
                    {
                        "well": wn,
                        "status": status,
                        "transcript_length_nt": length_nt,
                        "estimated_yield_ng": round(est_yield, 2),
                        "estimated_conc_ng_ul": round(est_conc, 3),
                        "full_length_ratio": round(integrity, 4),
                        "measured_volume_ul": round(v_post, 2),
                        "thermal_lid_warning": not lid_locked,
                        "cartridge_warning": expired,
                    }
                )
                wells_truth[wn] = {
                    "status": status,
                    "true_yield_ng": true_yield_ng,
                    "true_conc_ng_ul": true_conc,
                    "true_transcript_integrity": integrity,
                    "q_factor": q_t,
                    "inactivation_rate_s": k_inact,
                    "evaporated_ul": actual_evap,
                    "consumed_ntp_nmol": consumed_ntp,
                    "inactivated_t7_u": inactivated_t7,
                    "expired_cartridge": expired,
                    "lid_locked": lid_locked,
                }

        world.clock.commit_settlements(reag_c.plate)
        world.clock.commit_settlements(out_c.plate)
        if tmpl_c is not None:
            world.clock.commit_settlements(tmpl_c.plate)
        if not cancelled:
            self._runs_completed += 1
        self._last_synthesis_truth = wells_truth
        return (
            {
                "op": op,
                "mode": plan["mode"],
                "cartridge_lot_id": self._cartridge_lot_id,
                "cycler_lid_locked": lid_locked,
                "cartridge_reactions_remaining": self._cartridge_reactions_remaining,
                "wells": wells_pub,
                "cancelled": cancelled,
            },
            {
                "wells_truth": wells_truth,
                "expired_cartridge": expired,
                "lid_locked": lid_locked,
            },
        )


# ---------------------------------------------------------------------------
# Operator Manuals (I7: Clean Agent-Facing Documentation) and Builders
# ---------------------------------------------------------------------------


_MANUALS: dict[str, dict[str, Any]] = {
    "unchained_big_tuna": {
        "asset": "unchained_big_tuna",
        "label": "Unchained Labs Big Tuna",
        "purpose": "Automated 96-well positive-pressure ultrafiltration buffer exchange and concentration for proteins, LNPs, and nucleic acids.",
        "principle": (
            "Applies regulated nitrogen pressure (15 to 60 psi) with gentle orbital mixing across an Unfilter 96 SBS "
            "membrane plate (10, 30, or 100 kDa nominal MWCO) while monitoring well volumes ultrasonically. Small-molecule "
            "solutes pass into the filtrate/waste vessel while macromolecules above the MWCO cutoff concentrate in the retentate."
        ),
        "preconditions": [
            "Open the front sash door to load filter_plate (Unfilter 96), buffer_plate, and optional waste_plate.",
            "Close the front sash door before running prewet_membrane, run_buffer_exchange, or concentrate_wells.",
            "Match membrane MWCO to the target macromolecule and run prewet_membrane before pressurizing concentrated biologics.",
        ],
        "positions": {
            "filter_plate": "SBS 96-well Unfilter ultrafiltration plate (working range 100 to 450 uL, 25 uL minimum retentate).",
            "buffer_plate": "SBS 96-well fresh exchange buffer source plate.",
            "waste_plate": "Optional SBS 96-well filtrate collection plate (otherwise permeate routes to internal waste).",
        },
        "settings": {
            "mwco_kda": {"unit": "kDa", "choices": [3.0, 10.0, 30.0, 50.0, 100.0, 300.0], "default": 30.0},
            "pressure_psi": {"unit": "psi", "range": [15.0, 60.0], "default": 30.0},
            "orbital_rpm": {"unit": "rpm", "range": [0.0, 300.0], "default": 100.0},
            "percent_removal": {"unit": "%", "range": [1.0, 80.0], "default": 50.0},
            "cycles": {"unit": "cycles", "range": [1, 12], "default": 5},
        },
        "commands": {
            "open_door": {"kind": "generic", "description": "Open the front sash door for plate loading/unloading.", "arguments": {}, "returns": {"door_open": "bool"}},
            "close_door": {"kind": "generic", "description": "Close the front sash door prior to pressurization.", "arguments": {}, "returns": {"door_open": "bool"}},
            "set_membrane_mwco": {"kind": "generic", "description": "Set the mounted Unfilter 96 membrane MWCO grade in kDa.", "arguments": {"mwco_kda": "float (kDa)"}, "returns": {"mwco_kda": "float"}},
            "prewet_membrane": {"kind": "operation", "description": "Flush buffer across the dry filter membrane to prevent air-lock fouling.", "arguments": {"wells": "list[str]", "buffer_volume_ul": "float (20..200)", "pressure_psi": "float (15..60)"}, "returns": {"membrane_prewet": "bool", "total_flushed_ul": "float"}},
            "run_buffer_exchange": {"kind": "operation", "description": "Execute multi-cycle positive-pressure diafiltration with optional final concentration.", "arguments": {"wells": "list[str]", "cycles": "int (1..12)", "percent_removal": "float (1..80)", "pressure_psi": "float (15..60)", "orbital_rpm": "float (0..300)", "target_concentration_factor": "float (1..10)"}, "returns": {"wells": "list[dict]"}},
            "concentrate_wells": {"kind": "operation", "description": "Concentrate macromolecule wells without buffer top-up.", "arguments": {"wells": "list[str]", "target_factor": "float (1..12)", "pressure_psi": "float (15..60)", "orbital_rpm": "float (0..300)"}, "returns": {"wells": "list[dict]"}},
        },
        "returns": {
            "wells": "Per-well ultrasonic volume reading, permeate removed, buffer added, estimated exchange fraction, mean flux, and fouling_alarm.",
        },
        "errors": {
            "DeviceBusy": "An ultrafiltration job is already active.",
            "InterlockOpen": "Close the front sash door before pressurizing the chamber.",
            "NoCarrierSeated": "Required filter_plate or buffer_plate is missing.",
            "InvalidParameter": "Pressure, MWCO, cycle count, removal percentage, or well coordinate is out of range.",
        },
    },
    "telesis_bioxp_9600": {
        "asset": "telesis_bioxp_9600",
        "label": "Telesis Bio BioXp 9600",
        "purpose": "Automated benchtop 96-well DNA fragment assembly, cloning, and mRNA in vitro transcription workstation.",
        "principle": (
            "Dispenses master mix and nucleotide reagents from a tracked reagent cartridge with optional template DNA "
            "into an SBS 96-well output plate and executes automated thermal assembly or T7 RNA polymerase IVT inside "
            "an onboard heated-lid thermal cycler."
        ),
        "preconditions": [
            "Open the front hood to load reagent_cartridge, output_plate, and optional template_plate.",
            "Verify reagent cartridge expiry and remaining reactions via configure_cartridge_lot.",
            "Engage lock_cycler_lid() and close_hood() before launching synthesize_dna or synthesize_mrna.",
        ],
        "positions": {
            "reagent_cartridge": "SBS-footprint reagent cartridge plate containing master mix, dNTP/NTP, and enzymes.",
            "template_plate": "Optional SBS 96-well template DNA or oligo pool plate.",
            "output_plate": "SBS 96-well DNA or mRNA product collection plate.",
        },
        "settings": {
            "reaction_volume_ul": {"unit": "uL", "range": [20.0, 100.0], "default": 50.0},
            "target_length_bp": {"unit": "bp", "range": [200, 7000], "default": 1200},
            "transcript_length_nt": {"unit": "nt", "range": [200, 6000], "default": 1800},
            "anneal_temp_c": {"unit": "C", "range": [45.0, 75.0], "default": 62.0},
            "ivt_temp_c": {"unit": "C", "range": [25.0, 55.0], "default": 37.0},
        },
        "commands": {
            "open_hood": {"kind": "generic", "description": "Raise the front protective hood for deck access.", "arguments": {}, "returns": {"hood_open": "bool"}},
            "close_hood": {"kind": "generic", "description": "Close the front protective hood before synthesis.", "arguments": {}, "returns": {"hood_open": "bool"}},
            "lock_cycler_lid": {"kind": "generic", "description": "Lock the onboard thermal cycler heated lid to prevent evaporation.", "arguments": {}, "returns": {"cycler_lid_locked": "bool"}},
            "unlock_cycler_lid": {"kind": "generic", "description": "Unlock the onboard thermal cycler heated lid.", "arguments": {}, "returns": {"cycler_lid_locked": "bool"}},
            "configure_cartridge_lot": {"kind": "generic", "description": "Register reagent cartridge lot identifier, expiry timestamp, and reaction quota.", "arguments": {"lot_id": "str", "expiry_s": "float", "remaining_reactions": "int"}, "returns": {"cartridge_lot_id": "str"}},
            "synthesize_dna": {"kind": "operation", "description": "Run automated 96-well DNA fragment assembly.", "arguments": {"wells": "list[str]", "target_length_bp": "int (200..7000)", "reaction_volume_ul": "float (20..100)", "anneal_temp_c": "float (45..75)", "cycles": "int (5..45)"}, "returns": {"wells": "list[dict]"}},
            "synthesize_mrna": {"kind": "operation", "description": "Run automated 96-well mRNA in vitro transcription.", "arguments": {"wells": "list[str]", "transcript_length_nt": "int (200..6000)", "reaction_volume_ul": "float (20..100)", "ivt_temp_c": "float (25..55)", "incubation_minutes": "float (15..360)"}, "returns": {"wells": "list[dict]"}},
        },
        "returns": {
            "wells": "Per-well synthesis status, estimated yield (ng), estimated concentration (ng/uL), full-length ratio, measured volume, and thermal/cartridge warnings.",
        },
        "errors": {
            "DeviceBusy": "A synthesis job is already active.",
            "InterlockOpen": "Close the front hood before starting synthesis.",
            "NoCarrierSeated": "Required reagent_cartridge or output_plate is missing.",
            "InvalidParameter": "Length, volume, temperature, cycle count, or well coordinate is out of range.",
        },
    },
}


def manual(asset: str) -> dict[str, Any]:
    if asset not in _MANUALS:
        raise KeyError(f"Unknown Wave R3 asset: {asset!r}")
    return deepcopy(_MANUALS[asset])


def manual_text(asset: str) -> str:
    import json

    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


def create_simready_r3_adapter(
    asset_id: str,
    device_id: str | None = None,
    *,
    world: LabWorld | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> _WorldSimReadyR3Base:
    """Instantiate one Wave R3 bioprocess adapter (optionally attached to ``world``)."""
    _ = ambient_c
    if asset_id == "unchained_big_tuna":
        return WorldBigTunaAdapter(
            device_id or "big_tuna",
            world=world,
            seed=seed,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    if asset_id == "telesis_bioxp_9600":
        return WorldBioXp9600Adapter(
            device_id or "bioxp_9600",
            world=world,
            seed=seed,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    raise KeyError(f"Unknown Wave R3 asset_id: {asset_id!r}")


def attach_simready_r3_to_world(
    world: LabWorld,
    *,
    big_tuna_id: str = "big_tuna",
    bioxp_id: str = "bioxp_9600",
    seed: int = 0,
) -> tuple[WorldBigTunaAdapter, WorldBioXp9600Adapter]:
    """Create and register both Wave R3 bioprocess adapters on ``world``."""
    big_tuna = WorldBigTunaAdapter(big_tuna_id, world=world, seed=seed)
    bioxp = WorldBioXp9600Adapter(bioxp_id, world=world, seed=seed + 17)
    return big_tuna, bioxp
