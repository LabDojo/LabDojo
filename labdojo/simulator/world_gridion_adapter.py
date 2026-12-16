"""Track D2 full sample-bearing sequencing adapter for ``gridion_mk1`` on ``LabWorld``.

Connects the five catalog flow-cell slots of the Oxford Nanopore GridION Mk1
(``X1`` to ``X5``) into ``LabWorld`` with calibrated nanopore physics aligned
with ``labdojo.simulator.nanopore_devices``, real ``Carrier`` custody, single
global ``LineageLog`` accounting, per-slot ``theta.sample_for`` tri-state error
sampling, live running telemetry, and strict S2/S18 isolation:

1. Single carrier ownership: ``LabWorld`` and ``WorldSlotIndex`` own every
   ``Carrier``, ``Plate``, and slot confirmation state. Flow cells use the
   explicit module-local ``CarrierFormat`` ``GRIDION_FLOW_CELL_FORMAT``
   (1 SpotON well ``"spoton"``, capacity 100.0 uL) without mutating
   ``labware.py`` or ``world_gridion_empty_adapter.py``.
2. Five independent slots (``X1`` to ``X5``): per-slot lids, flow-cell
   seating, priming, QC, library loading, sequencing, washing, cancellation,
   fault isolation, and recovery operate independently on ``LabWorld``'s
   shared integer-microsecond ``WorldDeadlineScheduler``.
3. Single global ``LineageLog`` and material conservation: ``load_library``
   transfers library liquid and ``dsDNA`` into the seated flow cell's
   ``"spoton"`` well through ``LabWorld.transfer_liquid`` (zero pre-check
   oracle on hidden well volume); sequencing settlement and washing record
   ``"consume"`` events and ``ComponentReceipt`` entries on ``world.lineage``
   with zero ``external`` cross-log edges.
4. S2/S18 isolation and live telemetry: ``inspect()`` exposes only public slot
   state and live running telemetry (``slot_temperature_c``, ``reads_passed``,
   ``pass_bases_mb``, ``pore_occupancy_pct``). Before start and at ``dt == 0.0``
   telemetry is strictly zero/ambient and byte-identical across hidden pore
   counts, hidden library DNA concentrations/integrity, hidden theta draws, and
   hidden armed faults. ``next_deadline_s()`` exposes only public planned finish
   times.
5. Per-slot ``theta.sample_for`` tri-state error engine: module-level
   ``THETA_SPECS`` declares five tri-state parameters for automatic discovery
   by ``theta_registry`` and ``parameter_registry``. Each slot samples an
   independent RNG stream keyed by ``instrument:<device_id>:<slot_id>`` (and
   consumable stream keyed by ``consumable:<lot_id>`` or
   ``consumable:<device_id>:<slot_id>``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp, isfinite
from random import Random
import tomllib
from types import MappingProxyType
from typing import Any, Literal

from labdojo.paths import ROOT
from labdojo.simulator import labware as lw
from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator import theta
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import Carrier, CarrierFormat
from labdojo.simulator.nanopore_devices import (
    FLOW_CELL_TYPES,
    OFFICIAL_OPS_EVIDENCE,
    SEQUENCING_KITS,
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
from labdojo.simulator.world_slots import OCCUPIED, SlotKey, TransferReceipt
from labdojo.simulator.world_theta import (
    _draw_forced_class_via_sample_for,
    _normalize_override_inputs,
)


GRIDION_ASSET_ID: str = "gridion_mk1"
GRIDION_DEFAULT_DEVICE_ID: str = "gridion"
GRIDION_LABEL: str = "Oxford Nanopore GridION Mk1"
GRIDION_SLOT_COUNT: int = 5
GRIDION_SLOT_IDS: tuple[str, ...] = ("X1", "X2", "X3", "X4", "X5")
GRIDION_SIMULATION_MODE: str = "world_behavior_simulation"

GRIDION_FLOW_CELL_FORMAT_NAME: str = "gridion_flow_cell"
GRIDION_SPOTON_WELL: str = "spoton"
GRIDION_FLOW_CELL_CAPACITY_UL: float = 100.0
GRIDION_FLOW_CELL_FORMAT: CarrierFormat = CarrierFormat(
    name=GRIDION_FLOW_CELL_FORMAT_NAME,
    well_names=(GRIDION_SPOTON_WELL,),
    well_capacity_ul=GRIDION_FLOW_CELL_CAPACITY_UL,
    well_area_mm2=None,
    default_seal="none",
    headspace_ml=0.0,
    category="flow_cell",
    description="Oxford Nanopore GridION Mk1 flow cell carrier with single SpotON sample port",
)

GRIDION_DEFAULT_LIBRARY_FORMAT: str = "vial_2ml"
GRIDION_DEFAULT_FAULT_CODE: str = "thermal_fault"
GRIDION_AMBIENT_TEMP_C: float = 22.0
GRIDION_OPERATING_TEMP_C: float = 34.0
GRIDION_HEATER_RAMP_S: float = 120.0
GRIDION_NOMINAL_DNA_NG: float = 100.0

GRIDION_WARRANTY_MIN_PORES: int = int(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.warranty_min_pores"]["value"])
GRIDION_MIN_PRIME_UL: float = float(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_prime_ul"]["value"])
GRIDION_MIN_QC_DURATION_S: float = float(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_qc_duration_s"]["value"])
GRIDION_MIN_WASH_DURATION_S: float = float(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.min_wash_duration_s"]["value"])
GRIDION_MB_PER_PORE_HOUR_R10: float = float(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.mb_per_pore_hour_r10"]["value"])
GRIDION_UNPRIMED_QSCORE_DROP: float = float(OFFICIAL_OPS_EVIDENCE["gridion.official_ops.unprimed_qscore_drop"]["value"])

# Single unconditional top-level THETA_SPECS dict for automatic discovery by
# labdojo.tools.theta_registry and labdojo.tools.parameter_registry.
THETA_SPECS: dict[str, dict[str, Any]] = {
    "instrument.gridion_pore_decay_rate_per_h": {
        "layer": "instrument",
        "unit": "1/h",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.06},
            "near_zero": {"p": 0.25, "range": (0.06, 0.075)},
            "active": {"p": 0.50, "range": (0.08, 0.14)},
        },
        "source": (
            "Per-slot exponential active pore decay rate during GridION Mk1 R10.4.1 sequencing, "
            "aligned with nanopore_devices.OFFICIAL_OPS_EVIDENCE gridion.official_ops.pore_decay_rate_per_h "
            "(0.06 to 0.10 1/h baseline) extended with a tri-state active decay tail (0.08 to 0.14 1/h) "
            "for uncalibrated multi-slot longevity variance."
        ),
        "clue": (
            "rate of decline in pass_bases_mb increment per hour across successive live telemetry polls "
            "and post-run active_pores in check_flow_cell"
        ),
        "affects": "GridION Mk1 单个测序槽位测序过程中的活孔指数衰减速率与剩余活孔寿命扣减",
    },
    "instrument.gridion_qscore_bias": {
        "layer": "instrument",
        "unit": "Q",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (-0.10, 0.10)},
            "active": {"p": 0.50, "range": (0.20, 0.45), "signed": True},
        },
        "source": (
            "Per-slot basecalling mean Q-score offset on GridION Mk1, aligned with "
            "nanopore_devices.OFFICIAL_OPS_EVIDENCE gridion.official_ops.qscore_bias (-0.35 to +0.35 Q) "
            "in a tri-state mixture (null 0.0 Q, near_zero +-0.10 Q, active +-0.20 to +-0.45 Q); "
            "uncalibrated simulation assumption."
        ),
        "clue": (
            "mean_qscore and pass/total read ratio on a primed control library run at nominal -180 mV "
            "compared across slots"
        ),
        "affects": "GridION Mk1 单个槽位测序结果的平均碱基质量得分 mean_qscore 与通过率 pass_prob",
    },
    "instrument.gridion_pore_count_offset": {
        "layer": "instrument",
        "unit": "pores",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (-5.0, 5.0)},
            "active": {"p": 0.50, "range": (8.0, 22.0), "signed": True},
        },
        "source": (
            "Per-slot MinKNOW platform QC active pore readout offset, aligned with "
            "nanopore_devices.GridIONMk1 _pore_count_offset (+-18 pores) in a tri-state mixture "
            "(null 0 pores, near_zero +-5 pores, active +-8 to +-22 pores); uncalibrated simulation assumption."
        ),
        "clue": (
            "reported active_pores from check_flow_cell compared against observed sequencing throughput "
            "per active pore"
        ),
        "affects": "GridION Mk1 单个槽位平台质检 check_flow_cell 报告的活孔数读数偏置",
    },
    "instrument.gridion_bubble_damage_fraction": {
        "layer": "instrument",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.58},
            "near_zero": {"p": 0.25, "range": (0.58, 0.64)},
            "active": {"p": 0.50, "range": (0.65, 0.75)},
        },
        "source": (
            "Per-slot membrane pore loss fraction when sequencing an unprimed flow cell, aligned with "
            "nanopore_devices.OFFICIAL_OPS_EVIDENCE gridion.official_ops.bubble_damage_fraction "
            "(0.58 to 0.72) extended into a tri-state mixture; uncalibrated simulation assumption."
        ),
        "clue": (
            "sharp drop in pass_bases_mb and mean_qscore during an unprimed run and post-run "
            "check_flow_cell active_pores loss"
        ),
        "affects": "GridION Mk1 芯片未充分灌注即启动测序时的气泡杀孔比例",
    },
    "consumable.gridion_adapter_ligation_efficiency": {
        "layer": "consumable",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.96},
            "near_zero": {"p": 0.25, "range": (0.91, 0.96)},
            "active": {"p": 0.50, "range": (0.72, 0.88)},
        },
        "source": (
            "Library preparation adapter ligation efficiency governing nanopore occupancy, aligned with "
            "nanopore_devices.OFFICIAL_OPS_EVIDENCE gridion.official_ops.adapter_ligation_efficiency "
            "(0.86 to 0.96 baseline) with an active degraded-lot class (0.72 to 0.88); "
            "uncalibrated simulation assumption."
        ),
        "clue": (
            "pore_occupancy_pct and pass_bases_mb during sequencing of a primed, QC-passed flow cell "
            "relative to nominal occupancy"
        ),
        "affects": "GridION Mk1 文库接头连接效率，决定测序孔道占用率 pore_occupancy_pct 与有效通量",
    },
}

_INSTRUMENT_THETA_SPECS: dict[str, dict[str, Any]] = {
    name: spec for name, spec in THETA_SPECS.items() if spec["layer"] == "instrument"
}
_CONSUMABLE_THETA_SPECS: dict[str, dict[str, Any]] = {
    name: spec for name, spec in THETA_SPECS.items() if spec["layer"] == "consumable"
}

GRIDION_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The GridION slot already holds a flow cell; unload it first.",
    "CarrierMissing": "The GridION slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not one of the five GridION positions ('X1' to 'X5').",
    "WrongFormat": "The carrier is not a valid gridion_flow_cell carrier.",
    "SlotLidOpen": "The target slot lid is open; close it before QC or sequencing.",
    "SlotLidClosed": "The target slot lid is closed; open it before loading or unloading a flow cell.",
    "FlowCellMissing": "No flow cell carrier is installed in the target slot.",
    "LibraryNotLoaded": "No sequencing library has been loaded onto the target slot flow cell.",
    "DeviceBusy": "The targeted GridION slot is currently running a job.",
    "DeviceFaulted": "The targeted GridION slot is faulted; call recover before loading or starting a job.",
    "NoActiveJob": "The targeted GridION slot or job_id has no active running job.",
    "InvalidParameter": "One or more GridION command arguments are invalid.",
    "CommandRejected": "The GridION operation is not permitted in the current world or slot state.",
}


class GridIONAdapterError(DeviceFault):
    """Declared GridION world refusal preserving ``station_protocol.DeviceFault`` semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in GRIDION_DECLARED_ERRORS:
            raise AssertionError(f"undeclared GridION adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def load_gridion_catalog_entry(asset_id: str = GRIDION_ASSET_ID) -> dict[str, Any]:
    """Read an immutable copy of the ``gridion_mk1`` catalog entry from ``dna_chain_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "dna_chain_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown DNA-chain catalog asset {key!r}")
    entry = deepcopy(instruments[key])
    specs = entry.get("specifications")
    if not isinstance(specs, Mapping):
        raise ValueError(f"Catalog asset {key!r} must declare specifications")
    positions = specs.get("flow_cell_positions")
    if isinstance(positions, bool) or not isinstance(positions, int) or positions != GRIDION_SLOT_COUNT:
        raise ValueError(
            f"Catalog asset {key!r} must declare flow_cell_positions={GRIDION_SLOT_COUNT}, got {positions!r}"
        )
    return entry


def make_flow_cell_carrier(
    flow_cell_id: str,
    *,
    flow_cell_type: str = "FLO-MIN114",
    active_pores: float | None = None,
    label: str = "",
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create a real ``Carrier`` for a GridION flow cell without mutating ``labware.py``."""
    cid = _check_nonempty_str(flow_cell_id, name="flow_cell_id")
    if flow_cell_type not in FLOW_CELL_TYPES:
        raise ValueError(f"unknown flow_cell_type {flow_cell_type!r}; expected one of {FLOW_CELL_TYPES}")
    if active_pores is not None:
        if isinstance(active_pores, bool) or not isinstance(active_pores, (int, float)) or not isfinite(float(active_pores)) or float(active_pores) < 0.0:
            raise ValueError(f"active_pores must be a non-negative finite number, got {active_pores!r}")
    pub = dict(public_meta or {})
    pub.setdefault("flow_cell_type", flow_cell_type)
    pub.setdefault("carrier_role", "flow_cell")
    hid = dict(hidden_meta or {})
    if active_pores is not None:
        hid["active_pores"] = float(active_pores)
    return Carrier.from_format(
        cid,
        GRIDION_FLOW_CELL_FORMAT,
        wells={GRIDION_SPOTON_WELL: Well(volume_ul=0.0, dye_nmol=0.0)},
        well_area_mm2=None,
        seal="none",
        label=label,
        public_meta=pub,
        hidden_meta=hid,
    )


def make_library_carrier(
    library_id: str,
    *,
    volume_ul: float = 100.0,
    dna_ng: float = 500.0,
    integrity: float = 0.95,
    read_length_bp: int | None = None,
    adapter_efficiency: float | None = None,
    quality_offset: float = 0.0,
    lot_id: str | None = None,
    format_name: str = GRIDION_DEFAULT_LIBRARY_FORMAT,
    well_name: str = "A1",
    label: str = "",
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create a real sample-bearing sequencing library ``Carrier`` holding ``dsDNA``."""
    cid = _check_nonempty_str(library_id, name="library_id")
    if format_name not in lw.CARRIER_FORMATS:
        raise ValueError(f"unknown carrier format {format_name!r}")
    fmt = lw.CARRIER_FORMATS[format_name]
    if well_name not in fmt.well_names:
        raise ValueError(f"format {format_name!r} has no well {well_name!r}")
    for nm, val, allow_zero in (("volume_ul", volume_ul, True), ("dna_ng", dna_ng, True)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not isfinite(float(val)):
            raise ValueError(f"{nm} must be finite, got {val!r}")
        if float(val) < 0.0 or (not allow_zero and float(val) <= 0.0):
            raise ValueError(f"{nm} must be non-negative, got {val!r}")
    if isinstance(integrity, bool) or not isinstance(integrity, (int, float)) or not (0.0 <= float(integrity) <= 1.0):
        raise ValueError(f"integrity must be in [0.0, 1.0], got {integrity!r}")
    if read_length_bp is not None and (isinstance(read_length_bp, bool) or not isinstance(read_length_bp, int) or read_length_bp <= 0):
        raise ValueError(f"read_length_bp must be a positive int, got {read_length_bp!r}")
    if adapter_efficiency is not None and (
        isinstance(adapter_efficiency, bool)
        or not isinstance(adapter_efficiency, (int, float))
        or not (0.0 <= float(adapter_efficiency) <= 1.0)
    ):
        raise ValueError(f"adapter_efficiency must be in [0.0, 1.0], got {adapter_efficiency!r}")
    if isinstance(quality_offset, bool) or not isinstance(quality_offset, (int, float)) or not isfinite(float(quality_offset)):
        raise ValueError(f"quality_offset must be finite, got {quality_offset!r}")

    well = Well(volume_ul=float(volume_ul), dye_nmol=0.0)
    if float(dna_ng) > 0.0:
        well = ss.with_amount(well, "dsDNA", float(dna_ng), integrity=float(integrity))

    pub = dict(public_meta or {})
    pub.setdefault("carrier_role", "sequencing_library")
    if lot_id is not None:
        pub["lot_id"] = _check_nonempty_str(lot_id, name="lot_id")
    hid = dict(hidden_meta or {})
    if read_length_bp is not None:
        hid["read_length_bp"] = int(read_length_bp)
    if adapter_efficiency is not None:
        hid["adapter_efficiency"] = float(adapter_efficiency)
    if float(quality_offset) != 0.0:
        hid["quality_offset"] = float(quality_offset)
    return Carrier.from_format(
        cid,
        fmt,
        wells={well_name: well},
        label=label,
        public_meta=pub,
        hidden_meta=hid,
    )


def _is_valid_flow_cell_descriptor(carrier: CarrierDescriptor) -> bool:
    return (
        carrier.format == GRIDION_FLOW_CELL_FORMAT_NAME
        and carrier.well_names == (GRIDION_SPOTON_WELL,)
        and carrier.well_capacity_ul == GRIDION_FLOW_CELL_CAPACITY_UL
    )


def _validate_range(name: str, value: Any, *, minimum: float, maximum: float, unit: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise GridIONAdapterError(
            "InvalidParameter",
            f"{name} must be a finite number, got {value!r}",
            f"pass a value between {minimum} and {maximum} {unit}".strip(),
        )
    num = float(value)
    if not (minimum <= num <= maximum):
        raise GridIONAdapterError(
            "InvalidParameter",
            f"{name}={num:g} is outside [{minimum}, {maximum}] {unit}".strip(),
            f"use a value between {minimum} and {maximum} {unit}".strip(),
        )
    return num


def _sample_theta_with_overrides(
    seed: int,
    owner_id: str,
    specs: Mapping[str, Mapping[str, Any]],
    overrides: Mapping[str, Any] | None = None,
) -> theta.Theta:
    """Sample via ``theta.sample_for`` and apply validated class/numeric overrides cleanly."""
    base = theta.sample_for(seed, owner_id, specs)
    if not overrides:
        return base
    canonical = _normalize_override_inputs(specs, overrides=overrides, faults=None)
    draws = dict(base.draws)
    for name, spec_ov in canonical.items():
        spec = specs[name]
        if spec_ov["mode"] == "class":
            draws[name] = _draw_forced_class_via_sample_for(seed, owner_id, name, spec, spec_ov["class"])
        else:
            draws[name] = theta.Draw(str(spec["layer"]), name, float(spec_ov["value"]), spec_ov["class"])
    return theta.Theta(seed=base.seed, draws=draws, drifts=dict(base.drifts), owner_id=base.owner_id)


@dataclass(frozen=True)
class _ArmedFault:
    error_code: str
    at_elapsed_us: int | None
    run_number: int | None
    hidden_note: str | None = None


@dataclass
class _SlotHardware:
    lid_open: bool = False
    flow_cell_type: str | None = None
    pores_checked: bool = False
    active_pores_reported: int | None = None
    warranty_passed: bool | None = None
    primed: bool = False
    primed_volume_ul: float = 0.0
    library_loaded: bool = False
    library_id: str | None = None
    library_source_carrier_id: str | None = None
    library_source_well: str | None = None
    library_lot_id: str | None = None
    library_read_length_bp: int | None = None
    library_adapter_efficiency_override: float | None = None
    library_quality_offset: float = 0.0
    washed: bool = False
    temperature_c: float = GRIDION_AMBIENT_TEMP_C

    def reset_for_empty(self) -> None:
        self.flow_cell_type = None
        self.pores_checked = False
        self.active_pores_reported = None
        self.warranty_passed = None
        self.primed = False
        self.primed_volume_ul = 0.0
        self.library_loaded = False
        self.library_id = None
        self.library_source_carrier_id = None
        self.library_source_well = None
        self.library_lot_id = None
        self.library_read_length_bp = None
        self.library_adapter_efficiency_override = None
        self.library_quality_offset = 0.0
        self.washed = False
        self.temperature_c = GRIDION_AMBIENT_TEMP_C


@dataclass
class _ActiveSlotJob:
    job_id: str
    op: str
    slot_id: str
    carrier_id: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    run_number: int
    params: dict[str, Any]
    plan: dict[str, Any]
    fault_us: int | None = None
    fault_code: str | None = None
    fault_hidden_note: str | None = None
    settled: bool = False


class WorldGridIONAdapter:
    """Unified ``LabWorld`` five-slot sample-bearing sequencing adapter for ``gridion_mk1``.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
    and ``LifecycleControl`` across the five catalog positions ``("X1", "X2", "X3", "X4", "X5")``.
    """

    KEY = GRIDION_ASSET_ID
    SLOT_IDS = GRIDION_SLOT_IDS
    # LabWorld.register_device validates class-level THETA_SPECS against instrument/fault layers;
    # module-level THETA_SPECS holds all five instrument + consumable specs for theta_registry.
    THETA_SPECS = _INSTRUMENT_THETA_SPECS

    def __init__(
        self,
        device_id: str = GRIDION_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        seed: int | None = None,
        catalog_entry: Mapping[str, Any] | None = None,
        asset_id: str = GRIDION_ASSET_ID,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        slot_theta_overrides: Mapping[str, Mapping[str, Any]] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or seed < 0):
            raise ValueError(f"seed must be a non-negative int or None, got {seed!r}")
        resolved_entry = (
            deepcopy(dict(catalog_entry))
            if catalog_entry is not None
            else load_gridion_catalog_entry(self._asset_id)
        )
        specs = resolved_entry.get("specifications")
        if not isinstance(specs, Mapping):
            raise ValueError(f"Catalog entry for {self._asset_id!r} must declare specifications")
        positions = specs.get("flow_cell_positions")
        if isinstance(positions, bool) or not isinstance(positions, int) or positions != GRIDION_SLOT_COUNT:
            raise ValueError(
                f"Catalog entry for {self._asset_id!r} must declare flow_cell_positions={GRIDION_SLOT_COUNT}, "
                f"got {positions!r}"
            )
        view_meta = resolved_entry.get("view", {})
        self._label: str = str(resolved_entry.get("label", GRIDION_LABEL))
        self._display_name: str = str(view_meta.get("display_name", self._label))
        self._slot_ids: tuple[str, ...] = GRIDION_SLOT_IDS
        self._accepted_formats: tuple[str, ...] = (GRIDION_FLOW_CELL_FORMAT_NAME,)
        self._conditions = conditions
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # Validate per-slot theta overrides upfront before any sampling.
        self._slot_theta_overrides: dict[str, dict[str, Any]] = {}
        if slot_theta_overrides is not None:
            if not isinstance(slot_theta_overrides, Mapping):
                raise ValueError("slot_theta_overrides must be a mapping or None")
            for raw_slot, raw_ov in slot_theta_overrides.items():
                if raw_slot not in self._slot_ids:
                    raise ValueError(f"slot_theta_overrides references unknown slot {raw_slot!r}")
                if not isinstance(raw_ov, Mapping):
                    raise ValueError(f"slot_theta_overrides[{raw_slot!r}] must be a mapping")
                _normalize_override_inputs(THETA_SPECS, overrides=raw_ov, faults=None)
                self._slot_theta_overrides[raw_slot] = deepcopy(dict(raw_ov))

        # Delegate per-slot running/faulted/lid interlocks to check_load/check_unload so an active
        # or faulted slot locks only itself without blocking the other four independent slots.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=True,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"GridION Mk1 flow-cell sequencing slot {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._slot_hw: dict[str, _SlotHardware] = {slot_id: _SlotHardware() for slot_id in self._slot_ids}
        self._slot_states: dict[str, DeviceState] = {slot_id: "idle" for slot_id in self._slot_ids}
        self._slot_faults: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._active_jobs: dict[str, _ActiveSlotJob | None] = {slot_id: None for slot_id in self._slot_ids}
        self._slot_run_counts: dict[str, int] = {slot_id: 0 for slot_id in self._slot_ids}
        self._armed_faults: dict[str, list[_ArmedFault]] = {slot_id: [] for slot_id in self._slot_ids}
        self._armed_unconfirmed_slots: set[str] = set()
        self._unconfirmed_slots: set[str] = set()

        self._true_active_pores_by_fc: dict[str, float] = {}
        self._remaining_pores_by_fc: dict[str, float] = {}
        self._consumed_dna_ng_by_fc: dict[str, float] = {}
        self._consumed_ul_by_fc: dict[str, float] = {}

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}

        self._explicit_seed: int | None = seed
        self._seed: int = int(seed if seed is not None else (world.seed if world is not None else 0))
        self._slot_theta: dict[str, theta.Theta] = {}
        self._slot_consumable_theta: dict[str, theta.Theta] = {}
        self._lot_consumable_theta: dict[str, theta.Theta] = {}
        self._resample_slot_thetas()

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ theta sampling (per-slot independent)

    def _slot_instrument_owner_id(self, slot_id: str) -> str:
        return f"instrument:{self._device_id}:{slot_id}"

    def _slot_consumable_owner_id(self, slot_id: str, lot_id: str | None = None) -> str:
        if lot_id is not None:
            return f"consumable:{lot_id}"
        return f"consumable:{self._device_id}:{slot_id}"

    def _resample_slot_thetas(self) -> None:
        self._slot_theta = {}
        self._slot_consumable_theta = {}
        self._lot_consumable_theta = {}
        for slot_id in self._slot_ids:
            slot_ov = self._slot_theta_overrides.get(slot_id, {})
            inst_ov = {k: v for k, v in slot_ov.items() if k in _INSTRUMENT_THETA_SPECS}
            cons_ov = {k: v for k, v in slot_ov.items() if k in _CONSUMABLE_THETA_SPECS}
            self._slot_theta[slot_id] = _sample_theta_with_overrides(
                self._seed,
                self._slot_instrument_owner_id(slot_id),
                _INSTRUMENT_THETA_SPECS,
                inst_ov or None,
            )
            self._slot_consumable_theta[slot_id] = _sample_theta_with_overrides(
                self._seed,
                self._slot_consumable_owner_id(slot_id),
                _CONSUMABLE_THETA_SPECS,
                cons_ov or None,
            )

    def _consumable_theta_for_slot(self, slot_id: str) -> theta.Theta:
        hw = self._slot_hw[slot_id]
        lot_id = hw.library_lot_id
        if lot_id is None:
            return self._slot_consumable_theta[slot_id]
        if lot_id not in self._lot_consumable_theta:
            slot_ov = self._slot_theta_overrides.get(slot_id, {})
            cons_ov = {k: v for k, v in slot_ov.items() if k in _CONSUMABLE_THETA_SPECS}
            self._lot_consumable_theta[lot_id] = _sample_theta_with_overrides(
                self._seed,
                self._slot_consumable_owner_id(slot_id, lot_id=lot_id),
                _CONSUMABLE_THETA_SPECS,
                cons_ov or None,
            )
        return self._lot_consumable_theta[lot_id]

    def slot_theta_truth(self, slot_id: str) -> dict[str, Any]:
        """Evaluator-only theta truth view for one slot (never projected into ``inspect()``)."""
        self._require_slot_capability(slot_id)
        return {
            "instrument": self._slot_theta[slot_id].as_truth(),
            "consumable": self._consumable_theta_for_slot(slot_id).as_truth(),
        }

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = GRIDION_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldGridIONAdapter":
        """Create a ``WorldGridIONAdapter``, register and attach it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise GridIONAdapterError(
                "CommandRejected",
                f"GridION adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldGridIONAdapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id or use the registered device instance",
                )
            slot_keys = tuple((self._device_id, slot_id) for slot_id in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        if self._explicit_seed is None and self._seed != int(world.seed):
            self._seed = int(world.seed)
            self._resample_slot_thetas()
        return self._slot_keys

    attach_world = attach

    def bind_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Bind an adapter already registered on ``world`` via ``world.register_device``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if not world.has_device(self._device_id) or world.get_device(self._device_id) is not self:
            raise GridIONAdapterError(
                "CommandRejected",
                f"GridION adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise GridIONAdapterError(
                "CommandRejected",
                f"GridION adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed GridION operations",
            )
        return self._world

    # ------------------------------------------------------------------ public properties & queries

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
    def seed(self) -> int:
        return self._seed

    @property
    def state(self) -> DeviceState:
        """Aggregate device state preserving independent per-slot operation."""
        if any(st == "running" for st in self._slot_states.values()):
            return "running"
        if all(st == "faulted" for st in self._slot_states.values()):
            return "faulted"
        return "idle"

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def attached_world(self) -> LabWorld | None:
        return self._world if self.attached else None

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
    def accepted_formats(self) -> tuple[str, ...]:
        return self._accepted_formats

    @property
    def positions(self) -> Mapping[str, str | None]:
        """Observable host slot occupancies for ``LabWorld`` confirmation reconciliation."""
        return MappingProxyType(
            {
                slot_id: self._positions[slot_id]
                for slot_id in self._slot_ids
                if slot_id not in self._unconfirmed_slots
            }
        )

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def slot_state(self, slot_id: str) -> DeviceState:
        self._require_slot_capability(slot_id)
        return self._slot_states[slot_id]

    def active_job_for_slot(self, slot_id: str) -> str | None:
        self._require_slot_capability(slot_id)
        ctx = self._active_jobs[slot_id]
        return ctx.job_id if ctx is not None else None

    def carrier_at(self, position: str) -> str | None:
        """Return world-confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def pending_confirmation_slots(self) -> list[str]:
        world = self.attached_world
        pending: list[str] = []
        for slot_id in self._slot_ids:
            is_world_uncertain = (
                world is not None
                and world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
            )
            if is_world_uncertain or slot_id in self._unconfirmed_slots:
                pending.append(slot_id)
        return pending

    # ------------------------------------------------------------------ hidden flow-cell pore truth

    def _ensure_fc_truth(self, fc_id: str, carrier: Carrier | None = None) -> float:
        if fc_id not in self._true_active_pores_by_fc:
            configured = None
            if carrier is not None:
                raw = carrier.hidden_meta.get("active_pores")
                if raw is not None and not isinstance(raw, bool) and isinstance(raw, (int, float)):
                    configured = float(raw)
            if configured is not None:
                pores = configured
            else:
                fc_rng = Random(f"{self._seed}:{self._device_id}:fc:{fc_id}")
                pores = float(fc_rng.randint(1250, 1650))
            self._true_active_pores_by_fc[fc_id] = pores
            self._remaining_pores_by_fc[fc_id] = pores
        return self._remaining_pores_by_fc[fc_id]

    # ------------------------------------------------------------------ evaluator-only fault injection

    def arm_fault(
        self,
        slot_id: str,
        *,
        at_elapsed_s: float | int | None = None,
        error_code: str = GRIDION_DEFAULT_FAULT_CODE,
        run_number: int | None = None,
        hidden_note: str | None = None,
    ) -> None:
        """Arm a hidden mid-run fault for ``slot_id`` (evaluator-only; invisible to ``inspect()``)."""
        self._require_slot_capability(slot_id)
        code = _check_nonempty_str(error_code, name="error_code")
        at_elapsed_us: int | None = None
        if at_elapsed_s is not None:
            if isinstance(at_elapsed_s, bool) or not isinstance(at_elapsed_s, (int, float)) or not isfinite(at_elapsed_s):
                raise ValueError(f"at_elapsed_s must be a positive finite real number, got {at_elapsed_s!r}")
            if at_elapsed_s <= 0:
                raise ValueError(f"at_elapsed_s must be strictly positive, got {at_elapsed_s!r}")
            at_elapsed_us = seconds_to_us(at_elapsed_s, name="at_elapsed_s")
            if at_elapsed_us <= 0:
                raise ValueError(f"at_elapsed_s ({at_elapsed_s!r}) must round to at least 1 microsecond")
        if run_number is not None:
            if isinstance(run_number, bool) or not isinstance(run_number, int) or run_number <= 0:
                raise ValueError(f"run_number must be a positive int or None, got {run_number!r}")
        if hidden_note is not None and not isinstance(hidden_note, str):
            raise TypeError("hidden_note must be a str or None")
        self._armed_faults[slot_id].append(
            _ArmedFault(
                error_code=code,
                at_elapsed_us=at_elapsed_us,
                run_number=run_number,
                hidden_note=hidden_note,
            )
        )

    def _consume_armed_fault(self, slot_id: str, run_number: int) -> _ArmedFault | None:
        queue = self._armed_faults[slot_id]
        for idx, item in enumerate(queue):
            if item.run_number is None or item.run_number == run_number:
                return queue.pop(idx)
        return None

    # ------------------------------------------------------------------ slot lid & carrier custody

    def open_slot_lid(self, slot_id: str) -> dict[str, Any]:
        """Open the lid of ``slot_id`` (allowed when idle or faulted; blocked while running)."""
        self._require_slot_capability(slot_id)
        if self._slot_states[slot_id] == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} is running and locks its slot lid",
                f"wait for {self._device_id}.{slot_id} to settle or cancel its job first",
            )
        self._slot_hw[slot_id].lid_open = True
        return {"device_id": self._device_id, "slot_id": slot_id, "lid_open": True}

    def close_slot_lid(self, slot_id: str) -> dict[str, Any]:
        """Close the lid of ``slot_id`` (allowed when idle or faulted)."""
        self._require_slot_capability(slot_id)
        self._slot_hw[slot_id].lid_open = False
        return {"device_id": self._device_id, "slot_id": slot_id, "lid_open": False}

    def register_flow_cell(
        self,
        flow_cell_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        flow_cell_type: str = "FLO-MIN114",
        active_pores: float | None = None,
        label: str = "",
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register a flow-cell ``Carrier`` in the attached ``LabWorld``."""
        world = self._require_world()
        carrier = make_flow_cell_carrier(
            flow_cell_id,
            flow_cell_type=flow_cell_type,
            active_pores=active_pores,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def register_library(
        self,
        library_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        **kwargs: Any,
    ) -> Carrier:
        """Create and register a sample-bearing library ``Carrier`` in the attached ``LabWorld``."""
        world = self._require_world()
        carrier = make_library_carrier(library_id, **kwargs)
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_flow_cell(
        self,
        carrier_id: str,
        slot_id: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered flow-cell carrier into ``(device_id, slot_id)`` via ``LabWorld``."""
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        self._require_slot_capability(slot_id)
        if self._slot_states[slot_id] == "faulted":
            raise GridIONAdapterError(
                "DeviceFaulted",
                f"{self._device_id}.{slot_id} is faulted and cannot accept flow cell {cid}",
                f"call recover({slot_id!r}) before loading {self._device_id}.{slot_id}",
            )
        if not self._slot_hw[slot_id].lid_open:
            raise GridIONAdapterError(
                "SlotLidClosed",
                f"{self._device_id}.{slot_id} lid is closed",
                f"call open_slot_lid({slot_id!r}) before loading a flow cell",
            )
        target_key: SlotKey = (self._device_id, slot_id)
        if world.has_carrier(cid):
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != slot_id:
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"Flow cell {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{slot_id}",
                    f"unload {self._device_id}.{cur_loc[1]} to a free slot before loading {self._device_id}.{slot_id}",
                )
        receipt = world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )
        # Initialize hardware slot view from strictly public carrier metadata.
        carrier = world.get_carrier(cid)
        fc_type = carrier.public_meta.get("flow_cell_type", "FLO-MIN114")
        if fc_type not in FLOW_CELL_TYPES:
            fc_type = "FLO-MIN114"
        self._ensure_fc_truth(cid, carrier)
        hw = self._slot_hw[slot_id]
        lid_open = hw.lid_open
        hw.reset_for_empty()
        hw.lid_open = lid_open
        hw.flow_cell_type = str(fc_type)
        return receipt

    def unload_flow_cell(
        self,
        slot_id: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed flow-cell carrier seated at ``(device_id, slot_id)`` to ``target`` via ``LabWorld``."""
        world = self._require_world()
        self._require_slot_capability(slot_id)
        if not self._slot_hw[slot_id].lid_open:
            raise GridIONAdapterError(
                "SlotLidClosed",
                f"{self._device_id}.{slot_id} lid is closed",
                f"call open_slot_lid({slot_id!r}) before unloading a flow cell",
            )
        source_key: SlotKey = (self._device_id, slot_id)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"Flow cell at {self._device_id}.{slot_id} is pending confirmation",
                    "confirm the slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise GridIONAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds no flow cell",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise GridIONAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot position {slot_id!r}",
                "use one of the five GridION positions ('X1' to 'X5')",
            )
        return self._capabilities[slot_id]

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free per-slot load guard using strictly public carrier metadata."""
        self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if not _is_valid_flow_cell_descriptor(carrier):
            raise GridIONAdapterError(
                "WrongFormat",
                f"{self._device_id}.{slot_id} accepts only {GRIDION_FLOW_CELL_FORMAT_NAME}, "
                f"not {carrier.format!r}",
                f"use make_flow_cell_carrier to create a {GRIDION_FLOW_CELL_FORMAT_NAME} carrier",
            )
        if slot_id in self._unconfirmed_slots:
            raise GridIONAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before loading another flow cell",
            )
        slot_st = self._slot_states[slot_id]
        if slot_st == "faulted":
            raise GridIONAdapterError(
                "DeviceFaulted",
                f"{self._device_id}.{slot_id} is faulted and cannot accept flow cell {carrier.carrier_id}",
                f"call recover({slot_id!r}) before loading {self._device_id}.{slot_id}",
            )
        if slot_st == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} is running a job and locks loading",
                f"wait for {self._device_id}.{slot_id} to settle or cancel its job first",
            )
        if not self._slot_hw[slot_id].lid_open:
            raise GridIONAdapterError(
                "SlotLidClosed",
                f"{self._device_id}.{slot_id} lid is closed",
                f"call open_slot_lid({slot_id!r}) before loading a flow cell",
            )
        if self._positions[slot_id] is not None:
            raise GridIONAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds flow cell {self._positions[slot_id]}",
                f"unload {self._device_id}.{slot_id} before loading another flow cell",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free per-slot unload guard allowing unload on idle/faulted slots with open lid."""
        self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise GridIONAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise GridIONAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        if occupant != carrier.carrier_id:
            raise GridIONAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        if self._slot_states[slot_id] == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} is running a job and locks unloading of {carrier.carrier_id}",
                f"wait for {self._device_id}.{slot_id} to finish or cancel its job before unloading",
            )
        if not self._slot_hw[slot_id].lid_open:
            raise GridIONAdapterError(
                "SlotLidClosed",
                f"{self._device_id}.{slot_id} lid is closed",
                f"call open_slot_lid({slot_id!r}) before unloading a flow cell",
            )

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a flow-cell carrier ID into ``position``, refusing duplicate occupancy across slots."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"Flow cell {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        hw = self._slot_hw[position]
        if hw.flow_cell_type is None:
            hw.flow_cell_type = "FLO-MIN114"
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed flow-cell carrier ID seated at ``position``."""
        self._require_slot_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise GridIONAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied GridION slot ('X1' to 'X5')",
            )
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format=GRIDION_FLOW_CELL_FORMAT_NAME,
            category=GRIDION_FLOW_CELL_FORMAT.category,
            label="",
            sealed=False,
            well_count=1,
            well_capacity_ul=GRIDION_FLOW_CELL_CAPACITY_UL,
            well_area_mm2=None,
            well_names=(GRIDION_SPOTON_WELL,),
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        lid_open = self._slot_hw[position].lid_open
        self._slot_hw[position].reset_for_empty()
        self._slot_hw[position].lid_open = lid_open
        return occupant

    # ------------------------------------------------------------------ library loading (LineageLog-integrated)

    def _require_ready_slot_with_flow_cell(self, slot_id: str, *, require_lid_closed: bool = False) -> tuple[LabWorld, str]:
        world = self._require_world()
        self._require_slot_capability(slot_id)
        slot_key: SlotKey = (self._device_id, slot_id)
        if slot_id in self._unconfirmed_slots or world.slot_status(slot_key).uncertain_carrier is not None:
            raise GridIONAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is pending confirmation",
                "confirm the slot with LabWorld.confirm_carrier_slot first",
            )
        if self._slot_states[slot_id] == "faulted":
            raise GridIONAdapterError(
                "DeviceFaulted",
                f"{self._device_id}.{slot_id} is faulted",
                f"call recover({slot_id!r}) before running operations on {self._device_id}.{slot_id}",
            )
        if self._slot_states[slot_id] == "running" or self._active_jobs[slot_id] is not None:
            raise GridIONAdapterError(
                "DeviceBusy",
                f"{self._device_id}.{slot_id} already has an active job",
                f"wait for {self._device_id}.{slot_id} to settle or cancel its job first",
            )
        if require_lid_closed and self._slot_hw[slot_id].lid_open:
            raise GridIONAdapterError(
                "SlotLidOpen",
                f"{self._device_id}.{slot_id} lid is open",
                f"call close_slot_lid({slot_id!r}) first",
            )
        world_occ = world.occupant(slot_key)
        host_occ = self._positions[slot_id]
        if world_occ is None or host_occ is None or world_occ != host_occ:
            raise GridIONAdapterError(
                "FlowCellMissing",
                f"{self._device_id}.{slot_id} has no seated flow cell",
                f"call open_slot_lid({slot_id!r}) and load_flow_cell(..., {slot_id!r}) first",
            )
        rec = world.carrier_record(world_occ)
        if rec.state != OCCUPIED or rec.slot != slot_key:
            raise GridIONAdapterError(
                "CommandRejected",
                f"Flow cell {world_occ!r} is not confirmed seated at {self._device_id}.{slot_id}",
                "confirm carrier placement first",
            )
        return world, world_occ

    def load_library(
        self,
        slot_id: str,
        source_carrier_id: str,
        *,
        source_well: str = "A1",
        volume_ul: float = 75.0,
        library_id: str | None = None,
    ) -> dict[str, Any]:
        """Load library liquid from a world-owned carrier onto the SpotON port via ``LabWorld.transfer_liquid``.

        Public pre-checks inspect only slot state, carrier identity, declared well name,
        and commanded volume range (35.0 to 100.0 uL), never peeking hidden well volumes
        or hidden DNA concentration/integrity (S2 zero pre-check oracle).
        """
        world, fc_id = self._require_ready_slot_with_flow_cell(slot_id, require_lid_closed=False)
        src_cid = _check_nonempty_str(source_carrier_id, name="source_carrier_id")
        src_w = _check_nonempty_str(source_well, name="source_well")
        vol = _validate_range("volume_ul", volume_ul, minimum=35.0, maximum=100.0, unit="uL")
        lib_label = (
            _check_nonempty_str(library_id, name="library_id")
            if library_id is not None
            else src_cid
        )
        if src_cid == fc_id:
            raise GridIONAdapterError(
                "InvalidParameter",
                f"source_carrier_id {src_cid!r} cannot be the target flow cell itself",
                "pass a separate library carrier registered in LabWorld",
            )
        if not world.has_carrier(src_cid):
            raise GridIONAdapterError(
                "CarrierMissing",
                f"Library carrier {src_cid!r} is not registered in world {world.world_id!r}",
                "register the library carrier in LabWorld before calling load_library",
            )
        src_carrier = world.get_carrier(src_cid)
        if src_w not in src_carrier.well_names:
            raise GridIONAdapterError(
                "InvalidParameter",
                f"Library carrier {src_cid!r} has no declared well {src_w!r}",
                f"choose one of {', '.join(src_carrier.well_names)}",
            )

        tx = world.transfer_liquid(
            src_cid,
            src_w,
            fc_id,
            GRIDION_SPOTON_WELL,
            vol,
            instrument=self._device_id,
            params={"op": "load_library", "slot_id": slot_id, "library_id": lib_label},
        )
        hw = self._slot_hw[slot_id]
        hw.library_loaded = True
        hw.library_id = lib_label
        hw.library_source_carrier_id = src_cid
        hw.library_source_well = src_w
        lot_raw = src_carrier.public_meta.get("lot_id")
        hw.library_lot_id = str(lot_raw) if isinstance(lot_raw, str) and lot_raw.strip() else None
        raw_rl = src_carrier.hidden_meta.get("read_length_bp")
        hw.library_read_length_bp = int(raw_rl) if isinstance(raw_rl, int) and not isinstance(raw_rl, bool) and raw_rl > 0 else None
        raw_eff = src_carrier.hidden_meta.get("adapter_efficiency")
        hw.library_adapter_efficiency_override = (
            float(raw_eff)
            if isinstance(raw_eff, (int, float)) and not isinstance(raw_eff, bool) and isfinite(float(raw_eff))
            else None
        )
        raw_qoff = src_carrier.hidden_meta.get("quality_offset", 0.0)
        hw.library_quality_offset = (
            float(raw_qoff)
            if isinstance(raw_qoff, (int, float)) and not isinstance(raw_qoff, bool) and isfinite(float(raw_qoff))
            else 0.0
        )
        hw.washed = False
        return _copy_plain_public_value(
            {
                "device_id": self._device_id,
                "slot_id": slot_id,
                "flow_cell_id": fc_id,
                "library_id": lib_label,
                "source_carrier_id": src_cid,
                "source_well": src_w,
                "library_loaded": True,
                "set_volume_ul": round(vol, 2),
                "transaction": tx.inspect(),
            },
            path=f"gridion.{self._device_id}.load_library",
        )

    # ------------------------------------------------------------------ sequencing physics & SpotON consumption

    def _sequencing_metrics(self, plan: Mapping[str, Any], elapsed_s: float) -> dict[str, Any]:
        used = max(0.0, min(float(plan["duration_s"]), float(elapsed_s)))
        dt_h = used / 3600.0
        slot_id = str(plan["slot_id"])
        fc_id = str(plan["flow_cell_id"])
        p0 = float(plan["p0_at_start"])
        primed = bool(plan["primed_at_start"])
        checked = bool(plan["pores_checked_at_start"])

        inst_theta = self._slot_theta[slot_id]
        decay_base = float(inst_theta.value("instrument.gridion_pore_decay_rate_per_h", float(plan["started_s"])))
        bubble_dmg = float(inst_theta.value("instrument.gridion_bubble_damage_fraction", float(plan["started_s"])))
        qscore_bias = float(inst_theta.value("instrument.gridion_qscore_bias", float(plan["started_s"])))
        adapter_eff = float(plan["adapter_ligation_efficiency"])

        loaded_dna_ng = float(plan["loaded_dna_ng"])
        loaded_integrity = float(plan["loaded_integrity"])
        dna_scale = min(1.0, loaded_dna_ng / GRIDION_NOMINAL_DNA_NG) * max(0.0, min(1.0, loaded_integrity))

        if dt_h <= 0.0:
            pore_h = 0.0
            p_after = p0
        else:
            p0_eff = p0 if primed else p0 * (1.0 - bubble_dmg)
            decay = decay_base * (1.0 if primed else 5.0)
            pore_h = p0_eff * (1.0 - exp(-decay * dt_h)) / decay
            p_after = p0_eff * exp(-decay * dt_h)

        type_scale = 1.0 if plan["flow_cell_type"] == "FLO-MIN114" else 0.78
        mux_scale = 1.0 if checked else 0.80
        occ_frac = ((0.74 * adapter_eff) if primed else (0.24 * adapter_eff)) * dna_scale
        mb_rate = GRIDION_MB_PER_PORE_HOUR_R10 * type_scale * mux_scale
        total_bases_mb = pore_h * mb_rate * (occ_frac / 0.68)

        base_q = (14.2 if plan["flow_cell_type"] == "FLO-MIN114" else 11.8) + qscore_bias + float(plan["quality_offset"])
        volt_pen = abs(float(plan["bias_voltage_mv"]) - (-180.0)) * 0.015
        bubble_q_pen = 0.0 if primed else GRIDION_UNPRIMED_QSCORE_DROP
        integrity_q_pen = (1.0 - max(0.0, min(1.0, loaded_integrity))) * 2.5
        mean_q = max(5.0, base_q - volt_pen - bubble_q_pen - integrity_q_pen)
        pass_prob = 1.0 / (1.0 + exp(-(mean_q - float(plan["min_qscore"])) * 0.85))
        pass_bases_mb = total_bases_mb * pass_prob

        n50_bp = int(plan["n50_bp"])
        reads_total = int(round((total_bases_mb * 1e6) / max(n50_bp * 0.75, 1.0))) if (dt_h > 0.0 and total_bases_mb > 0.0) else 0
        reads_passed = int(round(reads_total * pass_prob)) if reads_total > 0 else 0
        return {
            "used": used,
            "dt_h": dt_h,
            "p0": p0,
            "p_after": p_after,
            "primed": primed,
            "checked": checked,
            "dna_scale": dna_scale,
            "total_bases_mb": total_bases_mb,
            "pass_prob": pass_prob,
            "pass_bases_mb": round(pass_bases_mb, 3),
            "mean_q": round(mean_q, 2),
            "n50_bp": n50_bp,
            "reads_total": reads_total,
            "reads_passed": reads_passed,
            "pore_occupancy_pct": round(occ_frac * 100.0, 2) if dt_h > 0.0 else 0.0,
        }

    def _consume_spoton_contents(
        self,
        world: LabWorld,
        fc_id: str,
        slot_id: str,
        *,
        fraction: float,
        time_s: float,
        reason: str,
        job_id: str,
    ) -> tuple[float, float]:
        """Consume ``fraction`` of the flow cell's SpotON well and log it on ``world.lineage``."""
        frac = max(0.0, min(1.0, float(fraction)))
        if frac <= 0.0 or not world.has_carrier(fc_id):
            return 0.0, 0.0
        fc_carrier = world.get_carrier(fc_id)
        with world.clock.settled(fc_carrier.plate, GRIDION_SPOTON_WELL) as settled_wells:
            well = settled_wells.get(GRIDION_SPOTON_WELL)
            if well is None or (well.volume_ul <= 0.0 and not well.components):
                return 0.0, 0.0

            taken_ul = well.volume_ul if frac >= 1.0 - 1e-12 else (well.volume_ul * frac)
            rem_ul = 0.0 if frac >= 1.0 - 1e-12 else max(0.0, well.volume_ul - taken_ul)
            kept_comps, taken_comps = ss.split(well.components, 1.0 if frac >= 1.0 - 1e-12 else frac)
            taken_dna_ng = float(taken_comps["dsDNA"].amount) if "dsDNA" in taken_comps else 0.0
            taken_dye = well.dye_nmol if frac >= 1.0 - 1e-12 else (well.dye_nmol * frac)
            rem_dye = 0.0 if frac >= 1.0 - 1e-12 else max(0.0, well.dye_nmol - taken_dye)

            log = world.lineage
            new_sid = ""
            if log is not None:
                sid = getattr(well, "sample_id", "") or log.at(fc_id, GRIDION_SPOTON_WELL)
                if not sid or not log.owns(sid):
                    sid = log.new_node(origin="plate", label=None, visible=log.agent_view)
                outputs: tuple[Any, ...] = ()
                if rem_ul > 0.0 or kept_comps:
                    new_sid = log.new_node((sid,), label=None, visible=log.agent_view)
                    outputs = ((new_sid, (fc_id, GRIDION_SPOTON_WELL), rem_ul),)
                ev = log.record(
                    "consume",
                    instrument=self._device_id,
                    time_s=time_s,
                    inputs=((sid, taken_ul),),
                    outputs=outputs,
                    params={"slot_id": slot_id, "reason": reason, "job_id": job_id},
                    loss_ul=taken_ul,
                )
                if taken_comps:
                    lin.record_component_mapping_receipts(
                        log,
                        ev.seq,
                        sid,
                        "consumed",
                        taken_comps,
                        reference_well=well,
                    )
                if not outputs:
                    log.clear(fc_id, GRIDION_SPOTON_WELL)

            fc_carrier.plate.wells[GRIDION_SPOTON_WELL] = replace(
                well,
                volume_ul=rem_ul,
                dye_nmol=rem_dye,
                components=kept_comps,
                sample_id=new_sid,
            )
        self._consumed_ul_by_fc[fc_id] = self._consumed_ul_by_fc.get(fc_id, 0.0) + taken_ul
        self._consumed_dna_ng_by_fc[fc_id] = self._consumed_dna_ng_by_fc.get(fc_id, 0.0) + taken_dna_ng
        return taken_ul, taken_dna_ng

    # ------------------------------------------------------------------ job admission & lifecycle

    def _resolve_new_job_id(self, world: LabWorld, slot_id: str, op: str, explicit_job_id: str | None) -> tuple[str, int | None]:
        if explicit_job_id is not None:
            try:
                jid = _check_nonempty_str(explicit_job_id, name="job_id")
            except ValueError as exc:
                raise GridIONAdapterError(
                    "InvalidParameter",
                    str(exc),
                    "provide a non-empty job_id string without surrounding whitespace",
                ) from None
            if world.has_job(jid) or jid in self._public_jobs:
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"Job {jid!r} is already registered",
                    "use a unique job_id",
                )
            return jid, None
        seq = self._job_seq + 1
        while True:
            candidate = f"{self._device_id}/{slot_id}/{op}-{seq}"
            if not world.has_job(candidate) and candidate not in self._public_jobs:
                return candidate, seq
            seq += 1

    def _admit_slot_job(
        self,
        world: LabWorld,
        *,
        op: str,
        slot_id: str,
        fc_id: str,
        duration_s: float,
        params: dict[str, Any],
        plan: dict[str, Any],
        job_id: str | None,
    ) -> dict[str, Any]:
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        dur_us = seconds_to_us(duration_s, name="duration_s")
        if dur_us <= 0:
            raise GridIONAdapterError(
                "InvalidParameter",
                f"duration_s ({duration_s!r}) must round to at least 1 microsecond",
                "provide a positive duration",
            )
        if started_us + dur_us > MAX_TIME_US:
            raise GridIONAdapterError(
                "InvalidParameter",
                f"Planned deadline exceeds world clock maximum ({MAX_TIME_US} us)",
                "choose a shorter duration",
            )
        planned_s = us_to_seconds(dur_us)
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        world_job_id, next_seq = self._resolve_new_job_id(world, slot_id, op, job_id)
        next_run_number = self._slot_run_counts[slot_id] + 1

        prev_fault_queue = list(self._armed_faults[slot_id])
        prev_last_step_s = self._last_step_s
        prev_temp = self._slot_hw[slot_id].temperature_c
        armed_fault = self._consume_armed_fault(slot_id, next_run_number)

        fault_us: int | None = None
        fault_code: str | None = None
        fault_note: str | None = None
        phase_specs: tuple[tuple[int, Callable[[DeadlineJob, int], object]], ...] | None = None
        if armed_fault is not None:
            offset_us = armed_fault.at_elapsed_us if armed_fault.at_elapsed_us is not None else max(1, dur_us // 2)
            fault_us = min(deadline_us, started_us + offset_us)
            fault_code = armed_fault.error_code
            fault_note = armed_fault.hidden_note

        plan = dict(plan)
        plan["started_s"] = started_s
        plan["duration_s"] = planned_s
        ctx = _ActiveSlotJob(
            job_id=world_job_id,
            op=op,
            slot_id=slot_id,
            carrier_id=fc_id,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=planned_s,
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            run_number=next_run_number,
            params=deepcopy(params),
            plan=plan,
            fault_us=fault_us,
            fault_code=fault_code,
            fault_hidden_note=fault_note,
        )
        if fault_us is not None:
            phase_specs = ((fault_us, self._make_fault_phase_callback(ctx)),)

        public_metadata = {
            "op": op,
            "mode": GRIDION_SIMULATION_MODE,
            "device_id": self._device_id,
            "slot_id": slot_id,
            "carrier_id": fc_id,
            "planned_duration_s": planned_s,
        }
        try:
            self._active_jobs[slot_id] = ctx
            self._slot_states[slot_id] = "running"
            self._slot_run_counts[slot_id] = next_run_number
            self._last_step_s = max(self._last_step_s, started_s)
            if op == "start_sequencing":
                self._slot_hw[slot_id].temperature_c = GRIDION_OPERATING_TEMP_C
            world.admit_job(
                world_job_id,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata=public_metadata,
                phases=phase_specs,
            )
        except BaseException:
            self._active_jobs[slot_id] = None
            self._slot_states[slot_id] = "idle"
            self._slot_run_counts[slot_id] = next_run_number - 1
            self._armed_faults[slot_id] = prev_fault_queue
            self._last_step_s = prev_last_step_s
            self._slot_hw[slot_id].temperature_c = prev_temp
            raise

        if next_seq is not None:
            self._job_seq = next_seq

        receipt = self._build_public_job_receipt(ctx, status="running", ok=True, result=None)
        self._record_job_views(ctx, receipt, hidden_truth={})
        return receipt

    def check_flow_cell(
        self,
        slot_id: str,
        *,
        duration_s: float = 60.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start MinKNOW platform QC (active pore scan) on ``slot_id``."""
        world, fc_id = self._require_ready_slot_with_flow_cell(slot_id, require_lid_closed=True)
        dur = _validate_range("duration_s", duration_s, minimum=10.0, maximum=300.0, unit="s")
        params = {"slot_id": slot_id, "duration_s": dur}
        plan = {"kind": "check_flow_cell", "slot_id": slot_id, "flow_cell_id": fc_id}
        return self._admit_slot_job(
            world, op="check_flow_cell", slot_id=slot_id, fc_id=fc_id,
            duration_s=dur, params=params, plan=plan, job_id=job_id,
        )

    def prime_flow_cell(
        self,
        slot_id: str,
        *,
        volume_ul: float = 800.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start flow-cell priming flush on ``slot_id``."""
        world, fc_id = self._require_ready_slot_with_flow_cell(slot_id, require_lid_closed=False)
        vol = _validate_range("volume_ul", volume_ul, minimum=200.0, maximum=1000.0, unit="uL")
        dur = round(vol / 10.0, 6)
        params = {"slot_id": slot_id, "volume_ul": vol}
        plan = {"kind": "prime_flow_cell", "slot_id": slot_id, "flow_cell_id": fc_id, "volume_ul": vol}
        return self._admit_slot_job(
            world, op="prime_flow_cell", slot_id=slot_id, fc_id=fc_id,
            duration_s=dur, params=params, plan=plan, job_id=job_id,
        )

    def start_sequencing(
        self,
        slot_id: str,
        *,
        kit: str = "SQK-LSK114",
        run_duration_h: float = 4.0,
        min_qscore: float = 9.0,
        bias_voltage_mv: float = -180.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start real-time nanopore sequencing on ``slot_id`` via ``LabWorld.admit_job``."""
        world, fc_id = self._require_ready_slot_with_flow_cell(slot_id, require_lid_closed=True)
        hw = self._slot_hw[slot_id]
        if not hw.library_loaded:
            raise GridIONAdapterError(
                "LibraryNotLoaded",
                f"{self._device_id}.{slot_id} has no loaded sequencing library",
                f"call load_library({slot_id!r}, ...) first",
            )
        if kit not in SEQUENCING_KITS:
            raise GridIONAdapterError(
                "InvalidParameter",
                f"unknown sequencing kit {kit!r}",
                f"use one of {', '.join(SEQUENCING_KITS)}",
            )
        dur_h = _validate_range("run_duration_h", run_duration_h, minimum=0.5, maximum=72.0, unit="h")
        min_q = _validate_range("min_qscore", min_qscore, minimum=7.0, maximum=15.0, unit="Q")
        volt = _validate_range("bias_voltage_mv", bias_voltage_mv, minimum=-250.0, maximum=-160.0, unit="mV")
        dur_s = round(dur_h * 3600.0, 6)

        fc_carrier = world.get_carrier(fc_id)
        p0 = self._ensure_fc_truth(fc_id, fc_carrier)
        spoton = fc_carrier.plate.wells.get(GRIDION_SPOTON_WELL)
        loaded_dna_ng = 0.0
        loaded_integrity = 1.0
        if spoton is not None and "dsDNA" in spoton.components:
            comp = spoton.components["dsDNA"]
            loaded_dna_ng = float(comp.amount)
            loaded_integrity = float(comp.properties.get("integrity", 1.0))

        cons_theta = self._consumable_theta_for_slot(slot_id)
        adapter_eff = (
            hw.library_adapter_efficiency_override
            if hw.library_adapter_efficiency_override is not None
            else float(cons_theta.value("consumable.gridion_adapter_ligation_efficiency", world.time_s))
        )
        default_n50 = 8500 if kit == "SQK-LSK114" else 6200
        n50_bp = hw.library_read_length_bp if hw.library_read_length_bp is not None else default_n50

        params = {
            "slot_id": slot_id,
            "kit": kit,
            "run_duration_h": dur_h,
            "min_qscore": min_q,
            "bias_voltage_mv": volt,
        }
        plan = {
            "kind": "start_sequencing",
            "slot_id": slot_id,
            "flow_cell_id": fc_id,
            "flow_cell_type": hw.flow_cell_type or "FLO-MIN114",
            "kit": kit,
            "run_duration_h": dur_h,
            "min_qscore": min_q,
            "bias_voltage_mv": volt,
            "primed_at_start": hw.primed,
            "pores_checked_at_start": hw.pores_checked,
            "p0_at_start": p0,
            "loaded_dna_ng": loaded_dna_ng,
            "loaded_integrity": loaded_integrity,
            "adapter_ligation_efficiency": adapter_eff,
            "n50_bp": n50_bp,
            "quality_offset": hw.library_quality_offset,
        }
        return self._admit_slot_job(
            world, op="start_sequencing", slot_id=slot_id, fc_id=fc_id,
            duration_s=dur_s, params=params, plan=plan, job_id=job_id,
        )

    def wash_flow_cell(
        self,
        slot_id: str,
        *,
        duration_s: float = 600.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start DNase wash of the seated flow cell on ``slot_id``."""
        world, fc_id = self._require_ready_slot_with_flow_cell(slot_id, require_lid_closed=False)
        dur = _validate_range("duration_s", duration_s, minimum=60.0, maximum=1800.0, unit="s")
        params = {"slot_id": slot_id, "duration_s": dur}
        plan = {"kind": "wash_flow_cell", "slot_id": slot_id, "flow_cell_id": fc_id}
        return self._admit_slot_job(
            world, op="wash_flow_cell", slot_id=slot_id, fc_id=fc_id,
            duration_s=dur, params=params, plan=plan, job_id=job_id,
        )

    # ------------------------------------------------------------------ settlement, cancellation & recovery

    def _build_public_job_receipt(
        self,
        ctx: _ActiveSlotJob,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        result: dict[str, Any] | None,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        finished_s = us_to_seconds(finished_us) if finished_us is not None else None
        elapsed_us = (finished_us - ctx.started_us) if finished_us is not None else None
        elapsed_s = us_to_seconds(elapsed_us) if elapsed_us is not None else None
        receipt = {
            "ok": ok,
            "job_id": ctx.job_id,
            "device_id": self._device_id,
            "slot_id": ctx.slot_id,
            "carrier_id": ctx.carrier_id,
            "op": ctx.op,
            "mode": GRIDION_SIMULATION_MODE,
            "status": status,
            "parameters": deepcopy(ctx.params),
            "started_s": ctx.started_s,
            "started_us": ctx.started_us,
            "planned_duration_s": ctx.planned_duration_s,
            "planned_duration_us": ctx.planned_duration_us,
            "expected_finish_s": ctx.deadline_s,
            "expected_finish_us": ctx.deadline_us,
            "finished_s": finished_s,
            "finished_us": finished_us,
            "elapsed_s": elapsed_s,
            "elapsed_us": elapsed_us,
            "result": deepcopy(result) if result is not None else None,
            "error": error,
        }
        return _copy_plain_public_value(receipt, path=f"gridion.{self._device_id}.job_receipt")

    def _record_job_views(
        self,
        ctx: _ActiveSlotJob,
        receipt: Mapping[str, Any],
        *,
        hidden_truth: Mapping[str, Any],
    ) -> None:
        self._public_jobs[ctx.job_id] = deepcopy(dict(receipt))
        self._job_ledger[ctx.job_id] = {
            **deepcopy(dict(receipt)),
            "run_number": ctx.run_number,
            "armed_fault_us": ctx.fault_us,
            "armed_fault_code": ctx.fault_code,
            "armed_fault_hidden_note": ctx.fault_hidden_note,
            "truth": deepcopy(dict(hidden_truth)),
        }

    def _settle_ctx(
        self,
        ctx: _ActiveSlotJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        world = self._world
        finished_s = us_to_seconds(finished_us)
        used = max(0.0, min(ctx.planned_duration_s, us_to_seconds(finished_us - ctx.started_us)))
        frac = (used / ctx.planned_duration_s) if ctx.planned_duration_s > 0.0 else 0.0
        slot_id = ctx.slot_id
        hw = self._slot_hw[slot_id]
        plan = ctx.plan
        kind = plan["kind"]

        result: dict[str, Any] | None = None
        hidden_truth: dict[str, Any] = {}

        if kind == "check_flow_cell":
            fc_id = plan["flow_cell_id"]
            completed_ok = (status == "completed") and (error is None) and (used >= GRIDION_MIN_QC_DURATION_S - 1e-9)
            if completed_ok:
                fc_carrier = world.get_carrier(fc_id) if (world is not None and world.has_carrier(fc_id)) else None
                true_pores = self._ensure_fc_truth(fc_id, fc_carrier)
                offset = float(self._slot_theta[slot_id].value("instrument.gridion_pore_count_offset", finished_s))
                reported = max(0, int(round(true_pores + offset)))
                warranty = reported >= GRIDION_WARRANTY_MIN_PORES
                hw.pores_checked = True
                hw.active_pores_reported = reported
                hw.warranty_passed = warranty
                hidden_truth = {"true_pores": round(true_pores, 2), "pore_count_offset": round(offset, 3)}
                result = {
                    "slot_id": slot_id,
                    "flow_cell_id": fc_id,
                    "pores_checked": True,
                    "active_pores": reported,
                    "warranty_passed": warranty,
                    "elapsed_s": round(used, 3),
                }
            elif error is None:
                result = {
                    "slot_id": slot_id,
                    "flow_cell_id": fc_id,
                    "pores_checked": False,
                    "active_pores": None,
                    "warranty_passed": None,
                    "elapsed_s": round(used, 3),
                }
        elif kind == "prime_flow_cell":
            done_ul = float(plan["volume_ul"]) * frac
            hw.primed_volume_ul += done_ul
            if error is None and hw.primed_volume_ul >= GRIDION_MIN_PRIME_UL - 1e-9:
                hw.primed = True
            if error is None:
                result = {
                    "slot_id": slot_id,
                    "flow_cell_id": plan["flow_cell_id"],
                    "primed": hw.primed,
                    "primed_volume_ul": round(hw.primed_volume_ul, 2),
                    "elapsed_s": round(used, 3),
                }
        elif kind == "wash_flow_cell":
            fc_id = plan["flow_cell_id"]
            if status == "completed" and error is None and used >= GRIDION_MIN_WASH_DURATION_S - 1e-9:
                consumed_ul = 0.0
                consumed_ng = 0.0
                if world is not None:
                    consumed_ul, consumed_ng = self._consume_spoton_contents(
                        world, fc_id, slot_id, fraction=1.0, time_s=finished_s,
                        reason="wash_flow_cell", job_id=ctx.job_id,
                    )
                hw.library_loaded = False
                hw.library_id = None
                hw.library_source_carrier_id = None
                hw.library_source_well = None
                hw.library_lot_id = None
                hw.library_read_length_bp = None
                hw.library_adapter_efficiency_override = None
                hw.library_quality_offset = 0.0
                hw.washed = True
                hidden_truth = {"flushed_ul": round(consumed_ul, 4), "flushed_dna_ng": round(consumed_ng, 4)}
            if error is None:
                result = {
                    "slot_id": slot_id,
                    "flow_cell_id": fc_id,
                    "washed": hw.washed,
                    "elapsed_s": round(used, 3),
                }
        elif kind == "start_sequencing":
            fc_id = plan["flow_cell_id"]
            metrics = self._sequencing_metrics(plan, used)
            if metrics["dt_h"] > 0.0:
                self._remaining_pores_by_fc[fc_id] = metrics["p_after"]
            consumed_ul = 0.0
            consumed_ng = 0.0
            if world is not None and frac > 0.0:
                consumed_ul, consumed_ng = self._consume_spoton_contents(
                    world, fc_id, slot_id, fraction=frac, time_s=finished_s,
                    reason=f"sequencing_{status}", job_id=ctx.job_id,
                )
            hw.temperature_c = GRIDION_AMBIENT_TEMP_C
            hidden_truth = {
                "p0_true": round(metrics["p0"], 2),
                "p_after_true": round(metrics["p_after"], 2),
                "primed_at_start": metrics["primed"],
                "pores_checked_at_start": metrics["checked"],
                "loaded_dna_ng": round(float(plan["loaded_dna_ng"]), 4),
                "loaded_integrity": round(float(plan["loaded_integrity"]), 4),
                "dna_scale": round(metrics["dna_scale"], 4),
                "consumed_ul": round(consumed_ul, 4),
                "consumed_dna_ng": round(consumed_ng, 4),
                "total_bases_mb": round(metrics["total_bases_mb"], 3),
                "pass_prob": round(metrics["pass_prob"], 4),
                "adapter_ligation_efficiency": round(float(plan["adapter_ligation_efficiency"]), 4),
            }
            if error is None:
                result = {
                    "slot_id": slot_id,
                    "flow_cell_id": fc_id,
                    "kit": plan["kit"],
                    "reads_total": metrics["reads_total"],
                    "reads_passed": metrics["reads_passed"],
                    "pass_bases_mb": metrics["pass_bases_mb"],
                    "mean_qscore": metrics["mean_q"],
                    "n50_bp": metrics["n50_bp"],
                    "pore_occupancy_pct": metrics["pore_occupancy_pct"],
                    "elapsed_h": round(metrics["dt_h"], 4),
                    "duration_s": round(used, 3),
                }

        ctx.settled = True
        self._active_jobs[slot_id] = None
        self._last_step_s = max(self._last_step_s, finished_s)
        if status == "failed":
            self._slot_states[slot_id] = "faulted"
            self._slot_faults[slot_id] = error or GRIDION_DEFAULT_FAULT_CODE
            hw.temperature_c = GRIDION_AMBIENT_TEMP_C
        else:
            self._slot_states[slot_id] = "idle"
            self._slot_faults[slot_id] = None

        receipt = self._build_public_job_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=None if status == "failed" else result,
            finished_us=finished_us,
            error=error,
        )
        self._record_job_views(ctx, receipt, hidden_truth=hidden_truth)
        return receipt

    def _make_fault_phase_callback(
        self,
        ctx: _ActiveSlotJob,
    ) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _on_fault_phase(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_jobs.get(ctx.slot_id) is not ctx:
                return None
            err_code = ctx.fault_code or GRIDION_DEFAULT_FAULT_CODE
            receipt = self._settle_ctx(ctx, status="failed", finished_us=phase_us, error=err_code)
            return SettlementOutcome(status="failed", result=receipt)

        return _on_fault_phase

    def _on_job_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx: _ActiveSlotJob | None = None
        for active in self._active_jobs.values():
            if active is not None and active.job_id == job.job_id:
                ctx = active
                break
        if ctx is None or ctx.settled:
            raise GridIONAdapterError(
                "CommandRejected",
                f"{self._device_id} has no matching active job {job.job_id!r} to settle",
                "verify scheduler and slot state",
            )
        receipt = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=receipt)

    def cancel(
        self,
        slot_or_job_id: str,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
    ) -> dict[str, Any]:
        """Cancel the active job identified by ``slot_id`` or ``job_id`` at current world time."""
        world = self._require_world()
        if status not in ("cancelled", "stopped"):
            raise GridIONAdapterError(
                "InvalidParameter",
                f"cancel status must be 'cancelled' or 'stopped', got {status!r}",
                "pass status='cancelled' or status='stopped'",
            )
        try:
            target = _check_nonempty_str(slot_or_job_id, name="slot_or_job_id")
        except ValueError as exc:
            raise GridIONAdapterError(
                "InvalidParameter",
                str(exc),
                "pass a valid slot_id ('X1' to 'X5') or active job_id",
            ) from None

        ctx: _ActiveSlotJob | None = None
        if target in self._capabilities:
            ctx = self._active_jobs[target]
            if ctx is None:
                raise GridIONAdapterError(
                    "NoActiveJob",
                    f"{self._device_id}.{target} has no active job to cancel",
                    f"start a job on {self._device_id}.{target} before cancelling",
                )
        else:
            for active in self._active_jobs.values():
                if active is not None and active.job_id == target:
                    ctx = active
                    break
            if ctx is None:
                raise GridIONAdapterError(
                    "NoActiveJob",
                    f"{self._device_id} has no active job matching {target!r}",
                    "pass an active slot_id ('X1' to 'X5') or running job_id",
                )

        settled_receipt: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            assert ctx is not None
            receipt = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled_receipt.update(receipt)
            return receipt

        try:
            event: SettlementEvent = world.cancel_job(
                ctx.job_id,
                status=status,
                on_cancel=_on_cancel,
                allow_terminal=False,
            )
        except DeadlineError as exc:
            raise GridIONAdapterError(
                exc.error_id if exc.error_id in GRIDION_DECLARED_ERRORS else "CommandRejected",
                exc.message,
                exc.fix,
            ) from None

        return deepcopy(settled_receipt) if settled_receipt else deepcopy(event.result)

    def stop_sequencing(self, slot_id: str) -> dict[str, Any]:
        """Stop an active sequencing run on ``slot_id`` early with partial yield settlement."""
        self._require_slot_capability(slot_id)
        ctx = self._active_jobs[slot_id]
        if ctx is None or ctx.op != "start_sequencing":
            raise GridIONAdapterError(
                "NoActiveJob",
                f"{self._device_id}.{slot_id} has no active sequencing run",
                "start sequencing before calling stop_sequencing",
            )
        return self.cancel(slot_id, status="stopped")

    def recover(self, slot_id: str | None = None) -> dict[str, Any]:
        """Recover a faulted slot (or all faulted slots when ``slot_id=None``) back to ``"idle"``."""
        if slot_id is not None:
            self._require_slot_capability(slot_id)
            if self._slot_states[slot_id] != "faulted":
                raise GridIONAdapterError(
                    "CommandRejected",
                    f"{self._device_id}.{slot_id} is {self._slot_states[slot_id]!r} and does not require recovery",
                    f"only call recover({slot_id!r}) when {self._device_id}.{slot_id} is faulted",
                )
            self._slot_states[slot_id] = "idle"
            self._slot_faults[slot_id] = None
            self._slot_hw[slot_id].temperature_c = GRIDION_AMBIENT_TEMP_C
            return self.inspect()

        faulted = [sid for sid in self._slot_ids if self._slot_states[sid] == "faulted"]
        if not faulted:
            raise GridIONAdapterError(
                "CommandRejected",
                f"{self._device_id} has no faulted slots requiring recovery",
                "only call recover when at least one GridION slot is faulted",
            )
        for sid in faulted:
            self._slot_states[sid] = "idle"
            self._slot_faults[sid] = None
            self._slot_hw[sid].temperature_c = GRIDION_AMBIENT_TEMP_C
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        """Return a defensive S2-safe copy of the public job receipt."""
        try:
            jid = _check_nonempty_str(job_id, name="job_id")
        except ValueError as exc:
            raise GridIONAdapterError("InvalidParameter", str(exc), "pass a valid job_id string") from None
        record = self._public_jobs.get(jid)
        if record is None:
            raise GridIONAdapterError(
                "CommandRejected",
                f"Unknown GridION job {jid!r} on {self._device_id}",
                "pass a job_id returned by a GridION job command",
            )
        return deepcopy(record)

    # ------------------------------------------------------------------ EventDrivenDevice (S18)

    def next_deadline_s(self) -> float | None:
        """Earliest public planned completion time across active slots (never peeks hidden faults)."""
        deadlines = [ctx.deadline_s for ctx in self._active_jobs.values() if ctx is not None]
        return min(deadlines) if deadlines else None

    def step_to(self, time_s: float) -> None:
        """Validate monotonic time progression for ``EventDrivenDevice`` compliance."""
        target_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target_s

    # ------------------------------------------------------------------ DualView (S2)

    def _live_slot_telemetry(self, slot_id: str) -> dict[str, Any]:
        hw = self._slot_hw[slot_id]
        slot_temp = round(hw.temperature_c, 2)
        reads_passed = 0
        pass_bases_mb = 0.0
        pore_occ_pct = 0.0
        ctx = self._active_jobs[slot_id]
        if ctx is not None and ctx.op == "start_sequencing":
            now_s = float(self._world.time_s) if self._world is not None else self._last_step_s
            elapsed = max(0.0, now_s - ctx.started_s)
            ramp_frac = min(1.0, elapsed / GRIDION_HEATER_RAMP_S)
            slot_temp = round(GRIDION_AMBIENT_TEMP_C + (hw.temperature_c - GRIDION_AMBIENT_TEMP_C) * ramp_frac, 2)
            # Strict S2 boundary: at dt == 0.0 s, zero hidden yield/occupancy is evaluated or revealed.
            if elapsed > 0.0:
                metrics = self._sequencing_metrics(ctx.plan, elapsed)
                reads_passed = metrics["reads_passed"]
                pass_bases_mb = metrics["pass_bases_mb"]
                pore_occ_pct = metrics["pore_occupancy_pct"]
        return {
            "slot_temperature_c": slot_temp,
            "reads_passed": reads_passed,
            "pass_bases_mb": pass_bases_mb,
            "pore_occupancy_pct": pore_occ_pct,
        }

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection omitting hidden pores, hidden DNA, theta, and armed faults."""
        is_attached = self.attached
        confirmed = self.confirmed_positions()
        occupied = {slot_id: cid for slot_id, cid in confirmed.items() if cid is not None}
        active_jobs = {
            slot_id: ctx.job_id
            for slot_id in self._slot_ids
            if (ctx := self._active_jobs[slot_id]) is not None
        }
        faulted_slots = [slot_id for slot_id in self._slot_ids if self._slot_states[slot_id] == "faulted"]
        slot_faults = {
            slot_id: self._slot_faults[slot_id]
            for slot_id in self._slot_ids
            if self._slot_states[slot_id] == "faulted" and self._slot_faults[slot_id] is not None
        }
        slots_view: dict[str, dict[str, Any]] = {}
        for slot_id in self._slot_ids:
            hw = self._slot_hw[slot_id]
            cid = confirmed[slot_id]
            telemetry = self._live_slot_telemetry(slot_id)
            slots_view[slot_id] = {
                "lid_open": hw.lid_open,
                "flow_cell_id": cid,
                "flow_cell_type": hw.flow_cell_type if cid is not None else None,
                "pores_checked": hw.pores_checked,
                "active_pores_reported": hw.active_pores_reported,
                "warranty_passed": hw.warranty_passed,
                "primed": hw.primed,
                "primed_volume_ul": round(hw.primed_volume_ul, 2),
                "library_loaded": hw.library_loaded,
                "library_id": hw.library_id,
                "washed": hw.washed,
                "temperature_c": round(hw.temperature_c, 2),
                "slot_state": self._slot_states[slot_id],
                "active_job_id": active_jobs.get(slot_id),
                **telemetry,
            }
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self._label,
            "display_name": self._display_name,
            "mode": GRIDION_SIMULATION_MODE,
            "state": self.state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "lid_open": any(self._slot_hw[sid].lid_open for sid in self._slot_ids),
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "slot_states": dict(self._slot_states),
            "active_slots": sorted(active_jobs.keys()),
            "active_jobs": active_jobs,
            "faulted_slots": faulted_slots,
            "slot_faults": slot_faults,
            "slots": slots_view,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"gridion.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding hidden pores, theta draws, armed faults, and job ledger."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "seed": self._seed,
                "physical_positions": dict(self._positions),
                "slot_run_counts": dict(self._slot_run_counts),
                "true_active_pores_by_fc": {
                    k: round(v, 2) for k, v in sorted(self._true_active_pores_by_fc.items())
                },
                "remaining_pores_by_fc": {
                    k: round(v, 2) for k, v in sorted(self._remaining_pores_by_fc.items())
                },
                "consumed_ul_by_fc": {
                    k: round(v, 4) for k, v in sorted(self._consumed_ul_by_fc.items())
                },
                "consumed_dna_ng_by_fc": {
                    k: round(v, 4) for k, v in sorted(self._consumed_dna_ng_by_fc.items())
                },
                "slot_theta": {
                    slot_id: self.slot_theta_truth(slot_id) for slot_id in self._slot_ids
                },
                "armed_faults": {
                    slot_id: [
                        {
                            "error_code": item.error_code,
                            "at_elapsed_us": item.at_elapsed_us,
                            "run_number": item.run_number,
                            "hidden_note": item.hidden_note,
                        }
                        for item in items
                    ]
                    for slot_id, items in self._armed_faults.items()
                    if items
                },
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


def attach_gridion_to_world(
    world: LabWorld,
    *,
    device_id: str = GRIDION_DEFAULT_DEVICE_ID,
    seed: int | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    slot_theta_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldGridIONAdapter:
    """Create and attach a ``WorldGridIONAdapter`` to ``world`` in one step."""
    return WorldGridIONAdapter(
        device_id=device_id,
        world=world,
        seed=seed,
        conditions=conditions,
        slot_theta_overrides=slot_theta_overrides,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "GRIDION_AMBIENT_TEMP_C",
    "GRIDION_ASSET_ID",
    "GRIDION_DECLARED_ERRORS",
    "GRIDION_DEFAULT_DEVICE_ID",
    "GRIDION_DEFAULT_FAULT_CODE",
    "GRIDION_DEFAULT_LIBRARY_FORMAT",
    "GRIDION_FLOW_CELL_CAPACITY_UL",
    "GRIDION_FLOW_CELL_FORMAT",
    "GRIDION_FLOW_CELL_FORMAT_NAME",
    "GRIDION_HEATER_RAMP_S",
    "GRIDION_LABEL",
    "GRIDION_MB_PER_PORE_HOUR_R10",
    "GRIDION_MIN_PRIME_UL",
    "GRIDION_MIN_QC_DURATION_S",
    "GRIDION_MIN_WASH_DURATION_S",
    "GRIDION_NOMINAL_DNA_NG",
    "GRIDION_OPERATING_TEMP_C",
    "GRIDION_SIMULATION_MODE",
    "GRIDION_SLOT_COUNT",
    "GRIDION_SLOT_IDS",
    "GRIDION_SPOTON_WELL",
    "GRIDION_UNPRIMED_QSCORE_DROP",
    "GRIDION_WARRANTY_MIN_PORES",
    "GridIONAdapterError",
    "THETA_SPECS",
    "WorldGridIONAdapter",
    "attach_gridion_to_world",
    "load_gridion_catalog_entry",
    "make_flow_cell_carrier",
    "make_library_carrier",
]
