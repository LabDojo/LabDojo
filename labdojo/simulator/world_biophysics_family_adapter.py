"""Phase 3E unified ``LabWorld`` adapter family for all 8 biophysics instruments.

Covers the full biophysics instrument family on one shared ``LabWorld``,
``UnifiedLabClock``, and single ``LineageLog``:

1. Protein characterization sub-family (3 instruments):
   - ``protein_nanodsf`` (Prometheus Panta nanoDSF / DLS)
   - ``protein_bli`` (Octet RH16 BLI)
   - ``protein_sec`` (AKTA pure SEC with optional fraction collection)
2. Batch-3 biophysics sub-family (5 instruments):
   - ``cytiva_biacoret200`` (Biacore T200 SPR with 4 managed internal flow-cell
     consumable slots ``flow_cell_1``..``flow_cell_4`` registered in ``LabWorld``)
   - ``malvern_peaqitc_automated`` (PEAQ-ITC Automated with 2 managed internal
     consumable slots ``internal_cell`` and ``internal_syringe`` registered in
     ``LabWorld``)
   - ``proteinsimple_maurice`` (Maurice cIEF / CE-SDS keeping ``injections``
     strictly inside ``public_meta``, never inside ``state``)
   - ``unchained_uncle`` (Unchained Labs Uncle Tm/Tagg/DLS across ``uni1``..``uni3``)
   - ``wyatt_dynapro_pr3`` (Wyatt DynaPro Plate Reader III DLS)

Also provides the opt-in / auto-registered ``THERMAL_AGGREGATION``
``ProcessHook`` bridging ``biophysics.runtime.StationClock`` thermal protein
aggregation into ``UnifiedLabClock`` at the ``reaction`` stage with strict
protein-well component isolation and host-only ledger accounting.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import cache
from math import exp, isfinite, log, log10, pi, sin, sqrt
from random import Random
import tomllib
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import protein_characterization as pc
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.biophysics.constants import (
    FORMATS as BIOPHYSICS_RAW_FORMATS,
    LIGAND,
    LIGAND_DEFAULTS,
    PROTEIN,
    REGENERATION,
    ZERO_C,
    _p,
)
from labdojo.simulator.biophysics.instruments_calorimetry import (
    CAL,
    PeaqITCAutomated,
    bound_complex,
    fit_one_set,
)
from labdojo.simulator.biophysics.instruments_optical import find_peaks
from labdojo.simulator.biophysics.instruments_spr import (
    diffusion_estimate,
    fit_kinetics,
    km_flow_cell,
    two_compartment,
)
from labdojo.simulator.biophysics.runtime import (
    THERMAL_AGGREGATION,
    _hash_uniform,
    _moving_average,
    _onset,
    _round,
    _series,
    active_sites_molar,
    eta_water_mpa_s,
    ligand_constants,
    protein_fractions,
    species,
    theta_unfolded,
)
from labdojo.simulator.physchem.constants import CARGO_IN, LIPID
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
from labdojo.simulator.labware import (
    CARRIER_FORMATS,
    Carrier,
    CarrierFormat,
    Plate,
    Well,
)
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
    is_valid_device_state,
)
from labdojo.simulator.unified_lab_clock import (
    HookContext,
    HookPiece,
    HookResult,
    HookScopeViolation,
    ProcessHook,
    UnifiedLabClock,
)
from labdojo.simulator.world_deadlines import DeadlineJob, seconds_to_us, us_to_seconds
from labdojo.simulator.world_slots import SlotKey


# ---------------------------------------------------------------------------
# Family constants and custom CarrierFormats (without modifying labware.py)
# ---------------------------------------------------------------------------

BIOPHYSICS_FAMILY_NAME: str = "biophysics"

BIOPHYSICS_FAMILY_ASSETS: tuple[str, ...] = (
    "protein_nanodsf",
    "protein_bli",
    "protein_sec",
    "cytiva_biacoret200",
    "malvern_peaqitc_automated",
    "proteinsimple_maurice",
    "unchained_uncle",
    "wyatt_dynapro_pr3",
)

BIOPHYSICS_AMBIENT_TEMP_C: float = float(_p("lab.ambient_temperature_c"))
BIOPHYSICS_THERMAL_AGGREGATION_HOOK_ID: str = "biophysics_thermal_aggregation"
BIOPHYSICS_THERMAL_AGGREGATION_STAGE: str = "reaction"
BIOPHYSICS_THERMAL_AGGREGATION_STEP_S: float = float(_p("thermal.grid_step_s"))

BIOPHYSICS_THERMAL_READ_FIELDS: tuple[str, ...] = (
    "volume_ul",
    "components",
    "temperature_c",
    "conditions",
    "seal",
)
BIOPHYSICS_THERMAL_WRITE_FIELDS: tuple[str, ...] = ("components", "ledger")
BIOPHYSICS_THERMAL_LEDGER_AGG_FRACTION_DELTA: str = "aggregated_fraction_delta"
BIOPHYSICS_THERMAL_LEDGER_AGG_PROTEIN_NG: str = "protein_aggregated_ng"

MAURICE_GUARANTEED_INJECTIONS: int = 100
MAURICE_MAX_INJECTIONS: int = 200

BIACORE_FLOW_CELL_SLOTS: tuple[str, ...] = (
    "flow_cell_1",
    "flow_cell_2",
    "flow_cell_3",
    "flow_cell_4",
)
ITC_INTERNAL_CONSUMABLE_SLOTS: tuple[str, ...] = (
    "internal_cell",
    "internal_syringe",
)

BIOPHYSICS_MICROPLATE_384_FORMAT: CarrierFormat = CarrierFormat(
    name="microplate_384",
    well_names=tuple(BIOPHYSICS_RAW_FORMATS["microplate_384"][0]),
    well_capacity_ul=float(BIOPHYSICS_RAW_FORMATS["microplate_384"][1]),
    well_area_mm2=float(BIOPHYSICS_RAW_FORMATS["microplate_384"][2]),
    default_seal="none",
    category="microplate",
    description="384-well SBS microplate for biophysics SPR and DLS assays",
    rows=16,
    columns=24,
)

BIOPHYSICS_DEEPWELL_96_FORMAT: CarrierFormat = CarrierFormat(
    name="deepwell_96",
    well_names=tuple(BIOPHYSICS_RAW_FORMATS["deepwell_96"][0]),
    well_capacity_ul=float(BIOPHYSICS_RAW_FORMATS["deepwell_96"][1]),
    well_area_mm2=float(BIOPHYSICS_RAW_FORMATS["deepwell_96"][2]),
    default_seal="none",
    category="microplate",
    description="96-well deep-well plate for PEAQ-ITC Automated and SEC assays",
    rows=8,
    columns=12,
)

BIOPHYSICS_INSTRUMENT_CELL_FORMAT: CarrierFormat = CarrierFormat(
    name="instrument_cell",
    well_names=("A1",),
    well_capacity_ul=float(BIOPHYSICS_RAW_FORMATS["instrument_cell"][1]),
    well_area_mm2=float(BIOPHYSICS_RAW_FORMATS["instrument_cell"][2]),
    default_seal="sealed",
    category="internal_consumable",
    description="Managed internal biophysics fluidic cell, syringe, or SPR flow cell",
    rows=1,
    columns=1,
)

BIOPHYSICS_EXTRA_FORMATS: dict[str, CarrierFormat] = {
    "microplate_384": BIOPHYSICS_MICROPLATE_384_FORMAT,
    "deepwell_96": BIOPHYSICS_DEEPWELL_96_FORMAT,
    "instrument_cell": BIOPHYSICS_INSTRUMENT_CELL_FORMAT,
}

BIOPHYSICS_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The biophysics device slot already holds a carrier; unload it first.",
    "CarrierMissing": "The named slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not a valid slot on this biophysics device.",
    "WrongFormat": "The carrier format is not accepted by this biophysics device slot.",
    "DeviceBusy": "The biophysics device is currently running an active job.",
    "DeviceFaulted": "The biophysics device is faulted and must be recovered before running.",
    "NotFaulted": "The biophysics device is not faulted; recover is only valid when faulted.",
    "NoActiveJob": "The biophysics device has no active job to cancel.",
    "SampleMissing": "A selected well does not have sufficient sample liquid or required analyte.",
    "CartridgeMissing": "No Maurice cartridge is installed in the cartridge slot.",
    "CartridgeExhausted": "The Maurice cartridge would exceed its 200-injection physical limit.",
    "NoLigand": "The selected Biacore flow cell has no immobilized ligand.",
    "ValidationError": "Invalid biophysics method or job argument.",
    "CommandRejected": "The biophysics operation is not permitted in the current state.",
}


class BiophysicsWorldAdapterError(DeviceFault):
    """Declared Phase 3E biophysics adapter refusal."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in BIOPHYSICS_DECLARED_ERRORS:
            raise AssertionError(f"undeclared biophysics world adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


# ---------------------------------------------------------------------------
# Helpers: format resolution, carrier construction, StationClock hook
# ---------------------------------------------------------------------------

@cache
def _load_instrument_asset(asset_id: str) -> dict[str, Any]:
    with (ROOT / "instrument_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    return catalog["instruments"][asset_id]


def resolve_biophysics_format(format_name: str | CarrierFormat) -> CarrierFormat:
    """Resolve a biophysics format name from labware.CARRIER_FORMATS or extra formats."""
    if isinstance(format_name, CarrierFormat):
        return format_name
    key = _check_nonempty_str(format_name, name="format_name")
    if key in BIOPHYSICS_EXTRA_FORMATS:
        return BIOPHYSICS_EXTRA_FORMATS[key]
    if key in CARRIER_FORMATS:
        return CARRIER_FORMATS[key]
    raise ValueError(f"Unknown biophysics carrier format {key!r}")


def make_biophysics_carrier(
    carrier_id: str,
    format_name: str | CarrierFormat,
    *,
    wells: Mapping[str, Well] | None = None,
    seal: str | None = None,
    label: str = "",
    location: tuple[str, str | None] = ("bench", None),
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Construct a unified ``Carrier`` for Phase 3E biophysics instruments.

    For ``maurice_cief_cartridge`` and ``maurice_cesds_cartridge``, initializes
    ``public_meta["injections"]`` as a public list alongside ``injections_used``
    so injection history travels with the carrier without touching device state.
    """
    fmt = resolve_biophysics_format(format_name)
    meta = dict(public_meta or {})
    if fmt.name in ("maurice_cief_cartridge", "maurice_cesds_cartridge"):
        existing_injections = meta.get("injections")
        if existing_injections is None:
            meta["injections"] = []
        elif isinstance(existing_injections, int) and not isinstance(existing_injections, bool):
            meta["injections"] = [
                {"injection": idx + 1, "recorded": "prior"}
                for idx in range(existing_injections)
            ]
        elif isinstance(existing_injections, list):
            meta["injections"] = deepcopy(existing_injections)
        else:
            raise ValueError("maurice cartridge public_meta['injections'] must be a list")
        meta["injections_used"] = len(meta["injections"])
        meta.setdefault("guaranteed_injections", MAURICE_GUARANTEED_INJECTIONS)
        meta.setdefault("max_injections", MAURICE_MAX_INJECTIONS)
    return Carrier.from_format(
        carrier_id,
        fmt,
        wells=dict(wells) if wells is not None else None,
        seal=seal,
        label=label,
        location=location,
        public_meta=meta,
        hidden_meta=hidden_meta,
    )


def _resolve_clock(clock_or_world: UnifiedLabClock | Any) -> UnifiedLabClock:
    if isinstance(clock_or_world, UnifiedLabClock):
        return clock_or_world
    candidate = getattr(clock_or_world, "clock", None)
    if isinstance(candidate, UnifiedLabClock):
        return candidate
    raise TypeError(
        f"Expected UnifiedLabClock or LabWorld with .clock, got {type(clock_or_world).__name__}"
    )


def _resolve_plate(plate_or_carrier: Plate | Carrier | Any) -> Plate:
    if isinstance(plate_or_carrier, Plate):
        return plate_or_carrier
    if isinstance(plate_or_carrier, Carrier):
        return plate_or_carrier.plate
    candidate = getattr(plate_or_carrier, "plate", None)
    if isinstance(candidate, Plate):
        return candidate
    raise TypeError(f"Expected Plate or Carrier, got {type(plate_or_carrier).__name__}")


def thermal_aggregation_condition_active(conditions: Conditions) -> bool:
    """Active whenever ambient or slot temperature is specified."""
    return conditions.temperature_c is not None


def is_protein_liquid_well(well: Well, _plate: Any = None) -> bool:
    """Strictly match liquid wells carrying positive ``protein_A``."""
    if not isinstance(well, Well) or well.volume_ul <= 0.0:
        return False
    item = well.components.get(PROTEIN)
    return item is not None and item.amount > 0.0


def _apply_thermal_aggregation(
    well: Well,
    pieces: tuple[HookPiece, ...],
    ctx: HookContext,
) -> HookResult | None:
    """Bridge ``biophysics.runtime.THERMAL_AGGREGATION`` onto ``UnifiedLabClock``."""
    if not pieces or not is_protein_liquid_well(well):
        return None

    before_item = well.components[PROTEIN]
    before_agg = float(before_item.properties.get("aggregated_fraction", 0.0))
    other_components = {k: v for k, v in well.components.items() if k != PROTEIN}
    current = well

    for piece in pieces:
        if piece.duration_s <= 0.0 or not thermal_aggregation_condition_active(piece.conditions):
            continue
        temp_c = current.temperature_c if current.temperature_c is not None else piece.conditions.temperature_c
        if temp_c is None:
            continue
        updated = THERMAL_AGGREGATION.apply(current, elapsed_s=piece.duration_s, temperature_c=temp_c)
        # Strict component write-scope check: only PROTEIN may change.
        if set(updated.components.keys()) != set(current.components.keys()):
            raise HookScopeViolation(
                f"Hook {ctx.hook_id!r} altered component keys on {ctx.plate_id}:{ctx.well_name}"
            )
        for comp_name, prev_state in other_components.items():
            if updated.components.get(comp_name) != prev_state:
                raise HookScopeViolation(
                    f"Hook {ctx.hook_id!r} modified read-only component {comp_name!r}"
                )
        current = updated

    after_item = current.components[PROTEIN]
    after_agg = float(after_item.properties.get("aggregated_fraction", 0.0))
    agg_delta = max(0.0, after_agg - before_agg)
    if current == well and agg_delta == 0.0:
        return None
    agg_ng = agg_delta * float(before_item.amount)
    ledger = {}
    if agg_delta > 0.0:
        ledger[BIOPHYSICS_THERMAL_LEDGER_AGG_FRACTION_DELTA] = agg_delta
        ledger[BIOPHYSICS_THERMAL_LEDGER_AGG_PROTEIN_NG] = agg_ng
    return HookResult(well=current, ledger=ledger)


def build_thermal_aggregation_hook(
    *,
    hook_id: str = BIOPHYSICS_THERMAL_AGGREGATION_HOOK_ID,
    priority: int = 10,
) -> ProcessHook:
    """Build the ``StationClock`` ``THERMAL_AGGREGATION`` ``ProcessHook``."""
    return ProcessHook(
        hook_id=hook_id,
        stage=BIOPHYSICS_THERMAL_AGGREGATION_STAGE,
        step_s=BIOPHYSICS_THERMAL_AGGREGATION_STEP_S,
        apply=_apply_thermal_aggregation,
        priority=priority,
        reads=BIOPHYSICS_THERMAL_READ_FIELDS,
        writes=BIOPHYSICS_THERMAL_WRITE_FIELDS,
        components=(PROTEIN,),
        condition_filter=thermal_aggregation_condition_active,
        well_filter=is_protein_liquid_well,
        description=(
            "StationClock THERMAL_AGGREGATION reaction-grid hook for protein_A liquid wells "
            "(read: protein_A, liquid, temperature_c; write: protein_A, host ledger)"
        ),
    )


def register_thermal_aggregation_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = BIOPHYSICS_THERMAL_AGGREGATION_HOOK_ID,
    priority: int = 10,
    exist_ok: bool = True,
) -> ProcessHook:
    """Register the ``THERMAL_AGGREGATION`` hook on a ``UnifiedLabClock`` or ``LabWorld``."""
    clock = _resolve_clock(clock_or_world)
    hook = build_thermal_aggregation_hook(hook_id=hook_id, priority=priority)
    return clock.register_hook(hook, exist_ok=exist_ok)


def host_thermal_aggregation_ledger(
    clock_or_world: UnifiedLabClock | Any,
    plate_or_carrier: Plate | Carrier | Any,
    *,
    well_name: str | None = None,
    hook_id: str = BIOPHYSICS_THERMAL_AGGREGATION_HOOK_ID,
) -> dict[str, dict[str, float]]:
    """Return evaluator-only thermal aggregation ledger totals per well."""
    clock = _resolve_clock(clock_or_world)
    plate = _resolve_plate(plate_or_carrier)
    raw = clock.hook_ledger(plate).get(hook_id, {})
    selected = (well_name,) if well_name is not None else tuple(sorted(raw))
    out: dict[str, dict[str, float]] = {}
    for name in selected:
        metrics = raw.get(name)
        if not metrics:
            continue
        out[name] = {
            BIOPHYSICS_THERMAL_LEDGER_AGG_FRACTION_DELTA: float(
                metrics.get(BIOPHYSICS_THERMAL_LEDGER_AGG_FRACTION_DELTA, 0.0)
            ),
            BIOPHYSICS_THERMAL_LEDGER_AGG_PROTEIN_NG: float(
                metrics.get(BIOPHYSICS_THERMAL_LEDGER_AGG_PROTEIN_NG, 0.0)
            ),
        }
    return out


# ---------------------------------------------------------------------------
# Internal accounting helpers (conserving components cleanly)
# ---------------------------------------------------------------------------

def _add_components_to_ledger(ledger: dict[str, Any], taken: Mapping[str, Any]) -> None:
    for name, item in taken.items():
        ledger[name] = sample_state.merge(ledger.get(name), item)


def _settle_engine_job(engine: Any, job_id: str, base_s: float) -> dict[str, Any]:
    res = engine.job_result(job_id)
    target = float(res.get("expected_finish_s", base_s + 1.0)) + 1.0
    engine.advance_to(max(base_s + 1.0, target))
    return engine.job_result(job_id)


def _update_carrier_public_meta(carrier: Carrier, updates: Mapping[str, Any]) -> None:
    """Update a LabWorld Carrier's plain public metadata in place."""
    clean = _copy_plain_public_value(dict(updates), path=f"{carrier.id}.public_meta")
    carrier._public_meta.update(clean)


def _draw_from_world_carrier(
    world: LabWorld,
    carrier: Carrier,
    well_name: str,
    volume_ul: float,
    waste_ledger: dict[str, Any],
) -> dict[str, Any]:
    """Settle carrier on ``world.clock`` and draw ``volume_ul`` into waste/consumed accounting."""
    settled = world.clock.settle_wells(carrier.plate, (well_name,))
    well = settled.get(well_name)
    available = 0.0 if well is None else float(well.volume_ul) - float(well.droplet_ul)
    if well is None or available <= 0.0 or volume_ul > available + 1e-9:
        raise BiophysicsWorldAdapterError(
            "SampleMissing",
            f"{carrier.id}:{well_name} lacks {volume_ul:.2f} uL (available {max(0.0, available):.2f} uL)",
            "load sufficient sample volume before starting the method",
        )
    actual_draw = min(float(volume_ul), available)
    frac = actual_draw / float(well.volume_ul) if well.volume_ul > 0.0 else 0.0
    kept, taken = sample_state.split(well.components, frac)
    new_vol = max(float(well.droplet_ul), float(well.volume_ul) - actual_draw)
    new_dye = max(0.0, float(well.dye_nmol) * (1.0 - frac))
    updated_well = replace(well, volume_ul=new_vol, dye_nmol=new_dye, components=kept)
    carrier.plate.wells[well_name] = updated_well
    world.clock.commit_settlements(carrier.plate, {well_name: (new_vol, 0.0)})
    _add_components_to_ledger(waste_ledger, taken)
    return dict(taken)


def _require_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0.0):
        raise BiophysicsWorldAdapterError(
            "ValidationError",
            f"{name} must be a positive finite number, got {value!r}",
            f"provide a positive finite value for {name}",
        )
    return float(value)


def _require_well_has_liquid(world: LabWorld, carrier: Carrier, well_name: str, min_ul: float) -> Well:
    if not carrier.format_spec.has_well(well_name):
        raise BiophysicsWorldAdapterError(
            "ValidationError",
            f"Carrier {carrier.id!r} ({carrier.format}) has no well {well_name!r}",
            "specify a valid well on the loaded carrier",
        )
    view = world.clock.view(carrier.plate)
    well = view.get(well_name)
    available = 0.0 if well is None else float(well.volume_ul) - float(well.droplet_ul)
    if well is None or available + 1e-9 < min_ul:
        raise BiophysicsWorldAdapterError(
            "SampleMissing",
            f"{carrier.id}:{well_name} needs at least {min_ul:.2f} uL (has {max(0.0, available):.2f} uL)",
            "fill the selected well before running",
        )
    return well


@dataclass
class _ActiveBiophysicsJob:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]


# ---------------------------------------------------------------------------
# Base adapter class shared by all 8 biophysics instruments
# ---------------------------------------------------------------------------

class WorldBiophysicsDeviceBase:
    """Common ``WorldDevice`` + ``EventDrivenDevice`` + ``LifecycleControl`` base."""

    ASSET_ID: str = ""
    DEFAULT_DEVICE_ID: str = ""
    SAMPLE_SLOTS: dict[str, tuple[str, ...]] = {}
    INTERNAL_CONSUMABLE_SLOTS: tuple[str, ...] = ()
    DEFAULT_HOLDING_TEMP_C: float = BIOPHYSICS_AMBIENT_TEMP_C

    def __init__(
        self,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = BIOPHYSICS_AMBIENT_TEMP_C,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id or self.DEFAULT_DEVICE_ID, name="device_id")
        self._asset_id = _check_nonempty_str(self.ASSET_ID, name="asset_id")
        self._seed = int(seed)
        self._ambient_c = float(ambient_c)
        self._state: DeviceState = "idle"
        self._world: LabWorld | None = None
        self._last_step_s: float = 0.0
        self._rng = Random(f"{self._seed}:{self._asset_id}:{self._device_id}")
        self._job_counter: int = 0
        self._active_job: _ActiveBiophysicsJob | None = None
        self._completed_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: list[dict[str, Any]] = []
        self._waste_ledger: dict[str, Any] = {}
        self._theta: dict[str, float] = {}
        self._armed_fault: str | None = None
        self._slot_temp_override_c: dict[str, float] = {}
        self._internal_carrier_ids: dict[str, str] = {}
        self._public_meta: dict[str, Any] = _copy_plain_public_value(
            dict(public_meta or {}),
            path=f"{self._device_id}.public_meta",
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(hidden_meta)
        all_slots = tuple(self.SAMPLE_SLOTS.keys()) + tuple(self.INTERNAL_CONSUMABLE_SLOTS)
        self._host_occupants: dict[str, str | None] = {slot: None for slot in all_slots}
        self._init_device_state()
        if world is not None:
            self.attach_to_world(world)

    def _init_device_state(self) -> None:
        """Subclass hook to initialize instrument-specific public/hidden fields."""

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
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def internal_carrier_ids(self) -> dict[str, str]:
        return dict(self._internal_carrier_ids)

    def position_names(self) -> tuple[str, ...]:
        return tuple(self.SAMPLE_SLOTS.keys()) + tuple(self.INTERNAL_CONSUMABLE_SLOTS)

    def _build_slot_capabilities(self) -> tuple[SlotCapability, ...]:
        caps: list[SlotCapability] = []
        for slot_name, fmts in self.SAMPLE_SLOTS.items():
            caps.append(
                SlotCapability(
                    slot_id=slot_name,
                    accepted_formats=tuple(fmts),
                    allow_while_running=False,
                    allow_unload_while_faulted=True,
                    description=f"{self._asset_id} sample slot {slot_name}",
                )
            )
        for slot_name in self.INTERNAL_CONSUMABLE_SLOTS:
            caps.append(
                SlotCapability(
                    slot_id=slot_name,
                    accepted_formats=("instrument_cell",),
                    allow_while_running=False,
                    allow_unload_while_faulted=False,
                    description=f"{self._asset_id} managed internal consumable slot {slot_name}",
                )
            )
        return tuple(caps)

    def _slot_conditions(self, slot_id: str | None = None, _carrier: Any = None) -> Conditions:
        if slot_id is not None and slot_id in self._slot_temp_override_c:
            return Conditions(temperature_c=self._slot_temp_override_c[slot_id])
        return Conditions(temperature_c=self.DEFAULT_HOLDING_TEMP_C)

    def attach_to_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"Expected LabWorld, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise BiophysicsWorldAdapterError(
                "CommandRejected",
                f"{self._device_id} is already attached to another LabWorld",
                "create a dedicated adapter per LabWorld",
            )
        register_thermal_aggregation_hook(world, exist_ok=True)
        slot_keys = world.register_device(
            self._device_id,
            self,
            slots=self._build_slot_capabilities(),
            guard=self,
            conditions=self._slot_conditions,
        )
        self._world = world
        self._last_step_s = float(world.time_s)
        self._provision_internal_consumables(world)
        return slot_keys

    def _provision_internal_consumables(self, world: LabWorld) -> None:
        """Subclass hook to register managed internal consumable carriers on ``world``."""

    def _require_world(self) -> LabWorld:
        if self._world is None:
            raise BiophysicsWorldAdapterError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "call attach_to_world(world) first",
            )
        return self._world

    def _require_idle(self) -> LabWorld:
        world = self._require_world()
        if self._state == "running":
            raise BiophysicsWorldAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running {self._active_job.job_id if self._active_job else 'a job'}",
                "wait for completion or cancel the active job",
            )
        if self._state == "faulted":
            raise BiophysicsWorldAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted",
                "call recover() before starting a new job",
            )
        return world

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        if slot_id not in self._host_occupants:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        carrier = world.carrier_at((self._device_id, slot_id))
        if carrier is None:
            raise BiophysicsWorldAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                f"load a carrier into {self._device_id}.{slot_id} first",
            )
        return carrier

    def arm_fault(self, error_code: str = "readout_failed") -> None:
        """Evaluator/test hook: arm a hidden fault on the next job (never exposed in inspect())."""
        self._armed_fault = _check_nonempty_str(error_code, name="error_code")

    # -------------------------------------------------------- CarrierHost & Guard

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._host_occupants:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        cap_map = {cap.slot_id: cap for cap in self._build_slot_capabilities()}
        check_station_load_guard(
            self._device_id,
            cap_map[slot_id],
            self.inspect(),
            carrier,
        )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._host_occupants:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        cap_map = {cap.slot_id: cap for cap in self._build_slot_capabilities()}
        check_station_unload_guard(
            self._device_id,
            cap_map[slot_id],
            self.inspect(),
            carrier,
        )

    def place(self, position: str, carrier: Carrier) -> None:
        if position not in self._host_occupants:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {position!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        if self._host_occupants[position] is not None and self._host_occupants[position] != carrier.id:
            raise BiophysicsWorldAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{position} already holds {self._host_occupants[position]}",
                "unload the existing carrier first",
            )
        self._host_occupants[position] = carrier.id

    def remove(self, position: str) -> str | None:
        if position not in self._host_occupants:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {position!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        prev = self._host_occupants[position]
        self._host_occupants[position] = None
        return prev

    # -------------------------------------------------------- EventDriven & Lifecycle

    def next_deadline_s(self) -> float | None:
        return None if self._active_job is None else self._active_job.deadline_s

    def step_to(self, time_s: float) -> None:
        target = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target

    def _admit_timed_job(
        self,
        *,
        op: str,
        duration_s: float,
        plan: dict[str, Any],
        public_params: dict[str, Any],
        job_id: str | None = None,
        slot_temps: Mapping[str, float] | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        dur = _require_positive_finite(duration_s, name="duration_s")
        self._job_counter += 1
        jid = job_id or f"{self._device_id}-{op}-{self._job_counter}"
        started_s = float(world.time_s)
        deadline_us = int(world.time_us) + seconds_to_us(dur)
        deadline_s = us_to_seconds(deadline_us)
        ctx = _ActiveBiophysicsJob(
            job_id=jid,
            op=op,
            started_s=started_s,
            deadline_s=deadline_s,
            deadline_us=deadline_us,
            plan=plan,
            public_params=_copy_plain_public_value(public_params, path=f"{jid}.params"),
        )
        prev_temps = dict(self._slot_temp_override_c)
        if slot_temps:
            for slot_name, temp_c in slot_temps.items():
                self._slot_temp_override_c[slot_name] = float(temp_c)
                world.set_slot_conditions(
                    (self._device_id, slot_name),
                    Conditions(temperature_c=float(temp_c)),
                    settle=True,
                )
        try:
            self._active_job = ctx
            self._state = "running"
            self._last_step_s = max(self._last_step_s, started_s)
            world.admit_job(
                jid,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
            )
        except BaseException:
            self._active_job = None
            self._state = "idle"
            self._slot_temp_override_c = prev_temps
            raise
        return {
            "job_id": jid,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "op": op,
            "status": "running",
            "started_s": started_s,
            "expected_finish_s": deadline_s,
        }

    def _reset_slot_temperatures(self) -> None:
        if not self._slot_temp_override_c or self._world is None:
            self._slot_temp_override_c.clear()
            return
        slots = list(self._slot_temp_override_c.keys())
        self._slot_temp_override_c.clear()
        for slot_name in slots:
            self._world.set_slot_conditions(
                (self._device_id, slot_name),
                Conditions(temperature_c=self.DEFAULT_HOLDING_TEMP_C),
                settle=True,
            )

    def _on_job_settle(self, job: DeadlineJob, settled_us: int) -> dict[str, Any]:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id:
            return {"job_id": job.job_id, "status": "completed"}
        settled_s = us_to_seconds(settled_us)
        self._last_step_s = max(self._last_step_s, settled_s)
        fault = self._armed_fault
        self._armed_fault = None
        if fault is not None:
            self._on_job_cleanup(ctx, cancelled=False)
            self._active_job = None
            self._state = "faulted"
            self._reset_slot_temperatures()
            record = {
                "job_id": ctx.job_id,
                "op": ctx.op,
                "status": "failed",
                "error": fault,
                "started_s": ctx.started_s,
                "finished_s": settled_s,
            }
            self._completed_jobs[ctx.job_id] = record
            self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "failed", "fault": fault})
            return record
        # Transition state to idle for internal settlement transfers (external calls during
        # running were already blocked), then execute settlement cleanly.
        self._state = "idle"
        try:
            result = self._execute_settled_job(ctx, settled_s)
        except BaseException:
            self._active_job = None
            self._state = "faulted"
            self._reset_slot_temperatures()
            raise
        self._active_job = None
        self._state = "idle"
        self._reset_slot_temperatures()
        record = {
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "completed",
            "started_s": ctx.started_s,
            "finished_s": settled_s,
            **result,
        }
        self._completed_jobs[ctx.job_id] = record
        self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "completed", "fault": None})
        return record

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        raise NotImplementedError

    def _on_job_cleanup(self, ctx: _ActiveBiophysicsJob, *, cancelled: bool) -> None:
        """Subclass hook to clean internal consumables on cancel or fault."""

    def cancel(self) -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None:
            raise BiophysicsWorldAdapterError(
                "NoActiveJob",
                f"{self._device_id} has no active job to cancel",
                "start a job before calling cancel()",
            )
        self._on_job_cleanup(ctx, cancelled=True)
        self._active_job = None
        self._state = "idle"
        self._reset_slot_temperatures()
        world.cancel_job(ctx.job_id, status="cancelled")
        record = {
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "cancelled",
            "started_s": ctx.started_s,
            "finished_s": float(world.time_s),
        }
        self._completed_jobs[ctx.job_id] = record
        self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "cancelled", "fault": None})
        return record

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise BiophysicsWorldAdapterError(
                "NotFaulted",
                f"{self._device_id} is {self._state}, not faulted",
                "call recover() only after a job fails",
            )
        self._state = "idle"
        return {"device_id": self._device_id, "state": self._state}

    def job_result(self, job_id: str) -> dict[str, Any]:
        if job_id not in self._completed_jobs:
            raise BiophysicsWorldAdapterError(
                "CommandRejected",
                f"No completed job {job_id!r} on {self._device_id}",
                "advance the world until the job settles first",
            )
        return deepcopy(self._completed_jobs[job_id])

    # -------------------------------------------------------- DualView (S2)

    def _extra_public_meta(self) -> dict[str, Any]:
        return {}

    def _extra_truth_state(self) -> dict[str, Any]:
        return {}

    def inspect(self) -> dict[str, Any]:
        positions: dict[str, str | None] = {}
        internal_consumables: dict[str, dict[str, Any]] = {}
        for slot_name in self.SAMPLE_SLOTS:
            occ = self._world.occupant((self._device_id, slot_name)) if self._world is not None else None
            positions[slot_name] = occ
        for slot_name in self.INTERNAL_CONSUMABLE_SLOTS:
            occ = self._world.occupant((self._device_id, slot_name)) if self._world is not None else None
            carrier = self._world.carrier_at((self._device_id, slot_name)) if self._world is not None else None
            internal_consumables[slot_name] = {
                "carrier_id": occ,
                "format": carrier.format if carrier is not None else None,
                "public_meta": deepcopy(carrier.public_meta) if carrier is not None else {},
            }
        merged_meta = deepcopy(self._public_meta)
        merged_meta.update(self._extra_public_meta())
        active_view = None
        if self._active_job is not None:
            active_view = {
                "job_id": self._active_job.job_id,
                "op": self._active_job.op,
                "started_s": self._active_job.started_s,
                "expected_finish_s": self._active_job.deadline_s,
            }
        return {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "family": BIOPHYSICS_FAMILY_NAME,
            "state": self._state,
            "active_job": active_view,
            "slots": list(self.position_names()),
            "positions": positions,
            "internal_consumables": internal_consumables,
            "public_meta": _copy_plain_public_value(merged_meta, path=f"{self._device_id}.public_meta"),
            "time_s": float(self._world.time_s) if self._world is not None else self._last_step_s,
            "next_deadline_s": self.next_deadline_s(),
        }

    def truth(self) -> dict[str, Any]:
        waste = {k: float(v.amount) for k, v in self._waste_ledger.items()}
        return {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "family": BIOPHYSICS_FAMILY_NAME,
            "state": self._state,
            "seed": self._seed,
            "theta": deepcopy(self._theta),
            "hidden_meta": deepcopy(self._hidden_meta),
            "armed_fault": self._armed_fault,
            "waste_ledger": waste,
            "job_ledger": deepcopy(self._job_ledger),
            "internal_state": self._extra_truth_state(),
        }


# ---------------------------------------------------------------------------
# 1. protein_nanodsf (Prometheus Panta nanoDSF)
# ---------------------------------------------------------------------------

class WorldNanoDSFAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``protein_nanodsf`` (Prometheus Panta)."""

    ASSET_ID = "protein_nanodsf"
    DEFAULT_DEVICE_ID = "protein_nanodsf"
    SAMPLE_SLOTS = {"sample_tray": ("microplate_96", "halfarea_96")}

    def _init_device_state(self) -> None:
        self._engine = pc.NanoDSF(deepcopy(_load_instrument_asset("protein_nanodsf")), seed=self._seed)

    def run_nanodsf(
        self,
        wells: Sequence[str] = ("A1",),
        *,
        start_temperature: float = 25.0,
        end_temperature: float = 95.0,
        heating_rate: float = 1.0,
        capillaries_sealed: bool = True,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        carrier = self._confirmed_carrier("sample_tray")
        well_list = tuple(wells)
        if not well_list:
            raise BiophysicsWorldAdapterError("ValidationError", "wells must be non-empty", "pass at least one well")
        if end_temperature <= start_temperature:
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                "end_temperature must exceed start_temperature",
                "specify an increasing thermal ramp",
            )
        rate = _require_positive_finite(heating_rate, name="heating_rate")
        for wn in well_list:
            _require_well_has_liquid(world, carrier, wn, 10.0)
        duration_s = max(60.0, (float(end_temperature) - float(start_temperature)) / rate * 60.0)
        mid_temp_c = 0.5 * (float(start_temperature) + float(end_temperature))
        return self._admit_timed_job(
            op="run_nanodsf",
            duration_s=duration_s,
            plan={
                "carrier_id": carrier.id,
                "wells": well_list,
                "start_temperature": float(start_temperature),
                "end_temperature": float(end_temperature),
                "heating_rate": rate,
                "capillaries_sealed": bool(capillaries_sealed),
            },
            public_params={
                "wells": list(well_list),
                "start_temperature": float(start_temperature),
                "end_temperature": float(end_temperature),
                "heating_rate": rate,
            },
            job_id=job_id,
            slot_temps={"sample_tray": mid_temp_c},
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        carrier = self._confirmed_carrier("sample_tray")
        plan = ctx.plan
        settled_wells = world.clock.view(carrier.plate)
        temp_plate = Plate(
            id=f"{carrier.id}:nanodsf_eval",
            format="capillary_chip_24",
            wells={wn: settled_wells[wn] for wn in plan["wells"] if wn in settled_wells},
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            extinction_per_mM_cm={},
            seal=carrier.seal,
        )
        self._engine.open_tray()
        self._engine.load_plate(temp_plate)
        self._engine.load_lid(pc.CapillaryLid(id=f"{carrier.id}:lid"))
        self._engine.close_tray()
        eng_jid = self._engine.run_nanodsf(
            wells=plan["wells"],
            start_temperature=plan["start_temperature"],
            end_temperature=plan["end_temperature"],
            heating_rate=plan["heating_rate"],
            capillaries_sealed=plan["capillaries_sealed"],
            now_s=settled_s,
        )
        readout = _settle_engine_job(self._engine, eng_jid, settled_s)
        self._engine.open_tray()
        self._engine.unload_lid()
        self._engine.unload_plate()
        self._engine.close_tray()
        # Consume capillary load (10 uL per well) cleanly into waste accounting.
        for wn in plan["wells"]:
            _draw_from_world_carrier(world, carrier, wn, 10.0, self._waste_ledger)
        public_readout = _copy_plain_public_value(readout, path=f"{ctx.job_id}.readout")
        self._public_meta["last_run"] = {
            "job_id": ctx.job_id,
            "wells": list(plan["wells"]),
            "finished_s": settled_s,
        }
        return {"readout": public_readout}


# ---------------------------------------------------------------------------
# 2. protein_bli (Octet RH16 BLI)
# ---------------------------------------------------------------------------

class WorldBLIAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``protein_bli`` (Octet RH16)."""

    ASSET_ID = "protein_bli"
    DEFAULT_DEVICE_ID = "protein_bli"
    SAMPLE_SLOTS = {"sample_tray": ("microplate_96", "halfarea_96")}

    def _init_device_state(self) -> None:
        self._engine = pc.BLI(deepcopy(_load_instrument_asset("protein_bli")), seed=self._seed, official_ops=True)
        self._public_meta.setdefault("biosensors_hydrated", False)

    def hydrate_biosensors(self, *, duration_s: float = 600.0, job_id: str | None = None) -> dict[str, Any]:
        dur = _require_positive_finite(duration_s, name="duration_s")
        return self._admit_timed_job(
            op="hydrate_biosensors",
            duration_s=dur,
            plan={"duration_s": dur},
            public_params={"duration_s": dur},
            job_id=job_id,
        )

    def run_bli(
        self,
        well: str = "A1",
        reference: str = "A2",
        *,
        plate_temperature: float = 30.0,
        shake_speed: float = 1000.0,
        duration_s: float = 360.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        carrier = self._confirmed_carrier("sample_tray")
        _require_well_has_liquid(world, carrier, well, 40.0)
        _require_well_has_liquid(world, carrier, reference, 40.0)
        dur = _require_positive_finite(duration_s, name="duration_s")
        return self._admit_timed_job(
            op="run_bli",
            duration_s=dur,
            plan={
                "well": well,
                "reference": reference,
                "plate_temperature": float(plate_temperature),
                "shake_speed": float(shake_speed),
            },
            public_params={
                "well": well,
                "reference": reference,
                "plate_temperature": float(plate_temperature),
                "shake_speed": float(shake_speed),
            },
            job_id=job_id,
            slot_temps={"sample_tray": float(plate_temperature)},
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        if ctx.op == "hydrate_biosensors":
            eng_jid = self._engine.hydrate_biosensors(duration_s=ctx.plan["duration_s"], now_s=settled_s)
            _settle_engine_job(self._engine, eng_jid, settled_s)
            self._public_meta["biosensors_hydrated"] = True
            return {"biosensors_hydrated": True}
        carrier = self._confirmed_carrier("sample_tray")
        plan = ctx.plan
        settled = world.clock.view(carrier.plate)
        temp_plate = Plate(
            id=f"{carrier.id}:bli_eval",
            format="microplate_96",
            wells={wn: settled[wn] for wn in (plan["well"], plan["reference"]) if wn in settled},
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            extinction_per_mM_cm={},
            seal=carrier.seal,
        )
        self._engine.open_tray()
        self._engine.load_plate(temp_plate)
        self._engine.close_tray()
        eng_jid = self._engine.run_bli(
            well=plan["well"],
            reference=plan["reference"],
            plate_temperature=plan["plate_temperature"],
            shake_speed=plan["shake_speed"],
            now_s=settled_s,
        )
        readout = _settle_engine_job(self._engine, eng_jid, settled_s)
        self._engine.open_tray()
        self._engine.unload_plate()
        self._engine.close_tray()
        public_readout = _copy_plain_public_value(readout, path=f"{ctx.job_id}.readout")
        self._public_meta["last_run"] = {
            "job_id": ctx.job_id,
            "well": plan["well"],
            "reference": plan["reference"],
            "finished_s": settled_s,
        }
        return {"readout": public_readout}


# ---------------------------------------------------------------------------
# 3. protein_sec (AKTA pure SEC)
# ---------------------------------------------------------------------------

class WorldSECAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``protein_sec`` (AKTA pure SEC)."""

    ASSET_ID = "protein_sec"
    DEFAULT_DEVICE_ID = "protein_sec"
    SAMPLE_SLOTS = {
        "sample_tray": ("microplate_96", "deepwell_96", "kf_96_deep_well", "vial_2ml"),
        "fraction_tray": ("microplate_96", "deepwell_96", "kf_96_deep_well"),
    }

    def _init_device_state(self) -> None:
        self._engine = pc.SEC(deepcopy(_load_instrument_asset("protein_sec")), seed=self._seed)

    def run_sec(
        self,
        *,
        source_well: str = "A1",
        sample_volume_ul: float = 50.0,
        flow_rate_ml_min: float = 0.5,
        elution_volume_ml: float = 24.0,
        collect_fraction_well: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        src = self._confirmed_carrier("sample_tray")
        vol = _require_positive_finite(sample_volume_ul, name="sample_volume_ul")
        flow = _require_positive_finite(flow_rate_ml_min, name="flow_rate_ml_min")
        elut = _require_positive_finite(elution_volume_ml, name="elution_volume_ml")
        _require_well_has_liquid(world, src, source_well, vol)
        frac_carrier_id = None
        if collect_fraction_well is not None:
            frac_carrier = self._confirmed_carrier("fraction_tray")
            if not frac_carrier.format_spec.has_well(collect_fraction_well):
                raise BiophysicsWorldAdapterError(
                    "ValidationError",
                    f"fraction_tray carrier {frac_carrier.id!r} has no well {collect_fraction_well!r}",
                    "choose a valid well on fraction_tray",
                )
            frac_carrier_id = frac_carrier.id
        duration_s = max(60.0, (elut / flow) * 60.0)
        return self._admit_timed_job(
            op="run_sec",
            duration_s=duration_s,
            plan={
                "source_carrier_id": src.id,
                "source_well": source_well,
                "sample_volume_ul": vol,
                "flow_rate_ml_min": flow,
                "elution_volume_ml": elut,
                "fraction_carrier_id": frac_carrier_id,
                "collect_fraction_well": collect_fraction_well,
            },
            public_params={
                "source_well": source_well,
                "sample_volume_ul": vol,
                "flow_rate_ml_min": flow,
                "elution_volume_ml": elut,
                "collect_fraction_well": collect_fraction_well,
            },
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plan = ctx.plan
        src = self._confirmed_carrier("sample_tray")
        settled = world.clock.view(src.plate)
        src_well = settled[plan["source_well"]]
        temp_plate = Plate(
            id=f"{src.id}:sec_eval",
            format="sample_vial",
            wells={"A1": src_well},
            well_capacity_ul=src.well_capacity_ul,
            well_area_mm2=src.well_area_mm2,
            extinction_per_mM_cm={},
            seal=src.seal,
        )
        frac_eval_plate = Plate(
            id=f"{src.id}:sec_frac_eval",
            format="deepwell_96",
            wells={},
            well_capacity_ul=1000.0,
            well_area_mm2=50.0,
            extinction_per_mM_cm={},
            seal="none",
        )
        self._engine.open_tray()
        self._engine.load_plate(temp_plate)
        self._engine.extend_cassette()
        self._engine.load_fractions(frac_eval_plate)
        self._engine.retract_cassette()
        self._engine.close_tray()
        eng_jid = self._engine.run_sec(
            sample_volume=plan["sample_volume_ul"],
            flow_rate=plan["flow_rate_ml_min"],
            elution_volume=plan["elution_volume_ml"],
            now_s=settled_s,
        )
        readout = _settle_engine_job(self._engine, eng_jid, settled_s)
        self._engine.open_tray()
        self._engine.extend_cassette()
        self._engine.unload_fractions()
        self._engine.retract_cassette()
        self._engine.unload_plate()
        self._engine.close_tray()
        if plan["collect_fraction_well"] is not None and plan["fraction_carrier_id"] is not None:
            # Transfer sample cleanly across LabWorld single LineageLog (zero external edges).
            world.transfer_liquid(
                src.id,
                plan["source_well"],
                plan["fraction_carrier_id"],
                plan["collect_fraction_well"],
                plan["sample_volume_ul"],
                instrument=self._device_id,
            )
        else:
            _draw_from_world_carrier(
                world,
                src,
                plan["source_well"],
                plan["sample_volume_ul"],
                self._waste_ledger,
            )
        public_readout = _copy_plain_public_value(readout, path=f"{ctx.job_id}.readout")
        self._public_meta["last_run"] = {
            "job_id": ctx.job_id,
            "source_well": plan["source_well"],
            "collect_fraction_well": plan["collect_fraction_well"],
            "finished_s": settled_s,
        }
        return {"readout": public_readout}


# ---------------------------------------------------------------------------
# 4. cytiva_biacoret200 (Biacore T200 SPR with 4 internal flow-cell slots)
# ---------------------------------------------------------------------------

class WorldBiacoreT200Adapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``cytiva_biacoret200`` with managed flow-cell slots."""

    ASSET_ID = "cytiva_biacoret200"
    DEFAULT_DEVICE_ID = "cytiva_biacoret200"
    SAMPLE_SLOTS = {"rack": ("microplate_96", "microplate_384")}
    INTERNAL_CONSUMABLE_SLOTS = BIACORE_FLOW_CELL_SLOTS

    def _init_device_state(self) -> None:
        self._chip_name = "Series S Sensor Chip CM5"
        self._chip: dict[int, dict[str, Any]] = {
            fc: {"ligand_ru": 0.0, "activity": 0.0, "ligand_mw": None, "bound_ru": 0.0}
            for fc in (1, 2, 3, 4)
        }
        self._chip_ledger: dict[str, Any] = {}

    def _provision_internal_consumables(self, world: LabWorld) -> None:
        for fc in (1, 2, 3, 4):
            slot_name = f"flow_cell_{fc}"
            cid = f"{self._device_id}__{slot_name}"
            carrier = make_biophysics_carrier(
                cid,
                BIOPHYSICS_INSTRUMENT_CELL_FORMAT,
                label=f"{self._device_id} CM5 flow cell {fc}",
                public_meta={
                    "role": "spr_flow_cell",
                    "flow_cell": fc,
                    "chip": self._chip_name,
                    "immobilized_level_ru": 0.0,
                },
            )
            world.register_carrier(carrier, (self._device_id, slot_name))
            self._internal_carrier_ids[slot_name] = cid

    def _extra_public_meta(self) -> dict[str, Any]:
        return {
            "chip": self._chip_name,
            "flow_cells": {
                str(fc): {"immobilized_level_ru": round(float(cell["ligand_ru"]), 3)}
                for fc, cell in self._chip.items()
            },
        }

    def _extra_truth_state(self) -> dict[str, Any]:
        return {
            "chip_cells": deepcopy(self._chip),
            "chip_ledger": {k: float(v.amount) for k, v in self._chip_ledger.items()},
        }

    def immobilize(
        self,
        *,
        well: str = "A1",
        flow_cell: int = 2,
        aim_for_immobilized_level: float = 2000.0,
        flow_rate: float = 10.0,
        contact_time: float = 420.0,
        sample_compartment_temperature: float = 25.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        if flow_cell not in (1, 2, 3, 4):
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                f"flow_cell must be 1..4, got {flow_cell!r}",
                "select flow_cell 1, 2, 3, or 4",
            )
        if self._chip[flow_cell]["ligand_ru"] > 0.0:
            raise BiophysicsWorldAdapterError(
                "CommandRejected",
                f"flow cell {flow_cell} already carries an immobilized ligand",
                "choose an unused flow cell",
            )
        rack = self._confirmed_carrier("rack")
        aim = _require_positive_finite(aim_for_immobilized_level, name="aim_for_immobilized_level")
        flow = _require_positive_finite(flow_rate, name="flow_rate")
        contact = _require_positive_finite(contact_time, name="contact_time")
        volume = contact * flow / 60.0 + float(_p("spr.extra_sample_ul"))
        state = _require_well_has_liquid(world, rack, well, volume)
        if PROTEIN not in state.components or state.components[PROTEIN].amount <= 0.0:
            raise BiophysicsWorldAdapterError(
                "SampleMissing",
                f"rack:{well} needs protein_A ligand solution",
                "load protein_A into the selected rack well",
            )
        duration_s = 2.0 * 420.0 + contact + 60.0
        return self._admit_timed_job(
            op="immobilize",
            duration_s=duration_s,
            plan={
                "rack_id": rack.id,
                "well": well,
                "flow_cell": flow_cell,
                "aim": aim,
                "flow_rate": flow,
                "contact_time": contact,
                "volume": volume,
            },
            public_params={
                "well": well,
                "flow_cell": flow_cell,
                "aim_for_immobilized_level": aim,
                "flow_rate": flow,
                "contact_time": contact,
            },
            job_id=job_id,
            slot_temps={"rack": float(sample_compartment_temperature)},
        )

    def run_kinetics(
        self,
        *,
        cycles: Sequence[Mapping[str, Any]],
        flow_cell: int = 2,
        reference_flow_cell: int = 1,
        flow_rate: float = 30.0,
        contact_time: float = 120.0,
        dissociation_time: float = 300.0,
        analysis_temperature: float = 25.0,
        sample_compartment_temperature: float = 25.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        if flow_cell not in (1, 2, 3, 4) or reference_flow_cell not in (1, 2, 3, 4) or flow_cell == reference_flow_cell:
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                f"invalid flow_cell={flow_cell!r} / reference_flow_cell={reference_flow_cell!r}",
                "choose two distinct flow cells in 1..4",
            )
        if self._chip[flow_cell]["ligand_ru"] <= 0.0:
            raise BiophysicsWorldAdapterError(
                "NoLigand",
                f"flow cell {flow_cell} has no immobilized ligand",
                "call immobilize() on this flow cell first",
            )
        if not cycles:
            raise BiophysicsWorldAdapterError("ValidationError", "cycles must be non-empty", "pass at least one analyte cycle")
        rack = self._confirmed_carrier("rack")
        flow = _require_positive_finite(flow_rate, name="flow_rate")
        contact = _require_positive_finite(contact_time, name="contact_time")
        dissoc = _require_positive_finite(dissociation_time, name="dissociation_time")
        injected = contact * flow / 60.0
        if not (2.0 <= injected <= 350.0):
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                f"injection volume {injected:.1f} uL outside [2, 350] uL",
                "adjust contact_time or flow_rate",
            )
        volume = injected + float(_p("spr.extra_sample_ul"))
        planned_cycles: list[dict[str, Any]] = []
        planned_vol: dict[str, float] = {}
        for row in cycles:
            wn = _check_nonempty_str(row["well"], name="cycle.well")
            conc_m = float(row.get("concentration_m", 0.0))
            if conc_m < 0.0 or not isfinite(conc_m):
                raise BiophysicsWorldAdapterError("ValidationError", f"invalid concentration_m={conc_m!r}", "use >= 0")
            planned_vol[wn] = planned_vol.get(wn, 0.0) + volume
            _require_well_has_liquid(world, rack, wn, planned_vol[wn])
            planned_cycles.append({"well": wn, "concentration_m": conc_m, "sample_name": str(row.get("sample_name", ""))})
        per_cycle_s = 30.0 + contact + dissoc + 60.0
        duration_s = per_cycle_s * len(planned_cycles)
        return self._admit_timed_job(
            op="run_kinetics",
            duration_s=duration_s,
            plan={
                "rack_id": rack.id,
                "flow_cell": flow_cell,
                "reference_flow_cell": reference_flow_cell,
                "flow_rate": flow,
                "contact_time": contact,
                "dissociation_time": dissoc,
                "analysis_temperature": float(analysis_temperature),
                "volume": volume,
                "cycles": planned_cycles,
            },
            public_params={
                "flow_cell": flow_cell,
                "reference_flow_cell": reference_flow_cell,
                "flow_rate": flow,
                "contact_time": contact,
                "dissociation_time": dissoc,
                "cycle_count": len(planned_cycles),
            },
            job_id=job_id,
            slot_temps={
                "rack": float(sample_compartment_temperature),
                f"flow_cell_{flow_cell}": float(analysis_temperature),
                f"flow_cell_{reference_flow_cell}": float(analysis_temperature),
            },
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        rack = self._confirmed_carrier("rack")
        plan = ctx.plan
        if ctx.op == "immobilize":
            fc = plan["flow_cell"]
            fc_slot = f"flow_cell_{fc}"
            fc_carrier_id = self._internal_carrier_ids[fc_slot]
            fc_carrier = world.carrier_at((self._device_id, fc_slot))
            settled = world.clock.view(rack.plate)
            well_state = settled[plan["well"]]
            protein = well_state.components.get(PROTEIN)
            if protein is None or protein.amount <= 0.0:
                raise BiophysicsWorldAdapterError("SampleMissing", "Ligand solution missing at settlement", "load protein_A")
            conc = protein.amount / well_state.volume_ul
            need = plan["aim"] / max(float(_p("spr.coupling_ru_per_ng_ul_s")) * conc, 1e-12)
            used = min(plan["contact_time"], need)
            gained = float(_p("spr.coupling_ru_per_ng_ul_s")) * conc * used
            # Route ligand aliquot into the managed LabWorld internal flow-cell carrier (single LineageLog).
            transfer_vol = min(plan["volume"], max(1.0, float(fc_carrier.well_capacity_ul) - 10.0))
            world.transfer_liquid(
                rack.id,
                plan["well"],
                fc_carrier_id,
                "A1",
                transfer_vol,
                instrument=self._device_id,
            )
            # Drain excess flow-through leaving only surface-bound fraction accounted in chip ledger.
            fc_well = world.clock.settle_wells(fc_carrier.plate, ("A1",))["A1"]
            ng_bound = gained * float(_p("spr.flow_cell_area_mm2")) * 1e-3 / float(_p("spr.ru_per_pg_mm2"))
            fc_prot = fc_well.components.get(PROTEIN)
            if fc_prot is not None:
                bound_amt = min(ng_bound, float(fc_prot.amount))
                _add_components_to_ledger(self._chip_ledger, {PROTEIN: replace(fc_prot, amount=bound_amt)})
                rem_amt = max(0.0, float(fc_prot.amount) - bound_amt)
                if rem_amt > 0.0:
                    _add_components_to_ledger(self._waste_ledger, {PROTEIN: replace(fc_prot, amount=rem_amt)})
            # Drain internal flow cell liquid after coupling pulse.
            fc_carrier.plate.wells["A1"] = replace(fc_well, volume_ul=0.0, dye_nmol=0.0, components=sample_state.EMPTY)
            world.clock.commit_settlements(fc_carrier.plate, {"A1": (0.0, 0.0)})
            activity = sample_types.active_protein(protein) / protein.amount * float(_p("spr.coupling_activity"))
            cell = self._chip[fc]
            total = cell["ligand_ru"] + gained
            cell["activity"] = (cell["activity"] * cell["ligand_ru"] + activity * gained) / total if total > 0 else 0.0
            cell["ligand_ru"] = total
            cell["ligand_mw"] = float(_p("protein_a.molar_mass_g_mol"))
            _update_carrier_public_meta(fc_carrier, {"immobilized_level_ru": round(total, 3)})
            measured = round(total * (1.0 + self._rng.gauss(0.0, 0.002)), 2)
            return {
                "flow_cell": fc,
                "flow_cell_carrier_id": fc_carrier_id,
                "aim_for_immobilized_level_ru": plan["aim"],
                "immobilized_level_ru": measured,
                "aim_reached": total >= 0.98 * plan["aim"],
            }

        # run_kinetics
        fc = plan["flow_cell"]
        ref_fc = plan["reference_flow_cell"]
        cell = self._chip[fc]
        baseline = 30.0
        contact = plan["contact_time"]
        dissoc = plan["dissociation_time"]
        flow = plan["flow_rate"]
        temp_c = plan["analysis_temperature"]
        mw_a = float(LIGAND_DEFAULTS["molar_mass_g_mol"])
        mw_l = float(cell["ligand_mw"] or _p("protein_a.molar_mass_g_mol"))
        rmax = cell["ligand_ru"] * cell["activity"] * (mw_a / mw_l) * float(_p("protein_a.sites"))
        kt = km_flow_cell(diffusion_estimate(mw_a, temp_c), flow) * mw_a * 1e9
        dt = 1.0
        total_t = baseline + contact + dissoc
        times = [round(k * dt, 4) for k in range(int(total_t / dt) + 1)]
        cycle_results: list[dict[str, Any]] = []
        fit_data: list[dict[str, Any]] = []
        for idx, crow in enumerate(plan["cycles"], 1):
            wn = crow["well"]
            well_state = world.clock.view(rack.plate)[wn]
            lig = well_state.components.get(LIGAND)
            conc_actual = (lig.amount / well_state.volume_ul * 1e-3) if (lig is not None and well_state.volume_ul > 0) else 0.0
            ka, kd, _, _ = ligand_constants(lig, temp_c)
            segs = [(baseline, baseline + contact, conc_actual)]
            signal = two_compartment(times, segs, ka, kd, rmax, kt)
            noisy = [v + self._rng.gauss(0.0, float(_p("spr.noise_ru"))) for v in signal]
            _draw_from_world_carrier(world, rack, wn, plan["volume"], self._waste_ledger)
            cycle_results.append(
                {
                    "cycle": idx,
                    "well": wn,
                    "sample_name": crow["sample_name"],
                    "concentration_m": crow["concentration_m"],
                    "time_s": _series(times),
                    "response_ru": _series(noisy),
                    "max_response_ru": _round(max(noisy) if noisy else 0.0, 4),
                }
            )
            if crow["concentration_m"] > 0.0:
                fit_data.append(
                    {
                        "t": times,
                        "y": noisy,
                        "segments": [(baseline, baseline + contact, crow["concentration_m"])],
                        "cycle": idx,
                    }
                )
        kinetics_fit = fit_kinetics(fit_data, mw_a, flow) if len(fit_data) >= 2 else None
        return {
            "flow_cell": fc,
            "reference_flow_cell": ref_fc,
            "cycles": cycle_results,
            "kinetics": kinetics_fit,
        }


# ---------------------------------------------------------------------------
# 5. malvern_peaqitc_automated (PEAQ-ITC with internal_cell & internal_syringe)
# ---------------------------------------------------------------------------

class WorldPeaqITCAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``malvern_peaqitc_automated`` with internal cell & syringe."""

    ASSET_ID = "malvern_peaqitc_automated"
    DEFAULT_DEVICE_ID = "malvern_peaqitc_automated"
    SAMPLE_SLOTS = {
        "plate1": ("deepwell_96", "kf_96_deep_well", "microplate_96"),
        "plate2": ("deepwell_96", "kf_96_deep_well", "microplate_96"),
        "plate3": ("deepwell_96", "kf_96_deep_well", "microplate_96"),
        "plate4": ("deepwell_96", "kf_96_deep_well", "microplate_96"),
    }
    INTERNAL_CONSUMABLE_SLOTS = ITC_INTERNAL_CONSUMABLE_SLOTS
    DEFAULT_HOLDING_TEMP_C = float(_p("itc.tray_temperature_c"))

    def _provision_internal_consumables(self, world: LabWorld) -> None:
        cell_id = f"{self._device_id}__internal_cell"
        syr_id = f"{self._device_id}__internal_syringe"
        cell_carrier = make_biophysics_carrier(
            cell_id,
            BIOPHYSICS_INSTRUMENT_CELL_FORMAT,
            label=f"{self._device_id} calorimeter sample cell",
            public_meta={"role": "itc_sample_cell", "nominal_volume_ul": float(_p("itc.cell_volume_ul"))},
        )
        syr_carrier = make_biophysics_carrier(
            syr_id,
            BIOPHYSICS_INSTRUMENT_CELL_FORMAT,
            label=f"{self._device_id} titration syringe",
            public_meta={"role": "itc_syringe", "nominal_volume_ul": float(_p("itc.syringe_volume_ul"))},
        )
        world.register_carrier(cell_carrier, (self._device_id, "internal_cell"))
        world.register_carrier(syr_carrier, (self._device_id, "internal_syringe"))
        self._internal_carrier_ids["internal_cell"] = cell_id
        self._internal_carrier_ids["internal_syringe"] = syr_id

    def _parse_well_ref(self, ref: str) -> tuple[str, str]:
        if not isinstance(ref, str) or ":" not in ref:
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                f"Expected 'plateN:well' reference, got {ref!r}",
                "pass e.g. 'plate1:A1'",
            )
        slot_name, _, wn = ref.partition(":")
        if slot_name not in self.SAMPLE_SLOTS:
            raise BiophysicsWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no sample plate slot {slot_name!r}",
                f"use one of {', '.join(self.SAMPLE_SLOTS)}",
            )
        return slot_name, wn

    def _drain_internal_consumables(self) -> None:
        if self._world is None:
            return
        for slot_name in self.INTERNAL_CONSUMABLE_SLOTS:
            carrier = self._world.carrier_at((self._device_id, slot_name))
            if carrier is None:
                continue
            well = self._world.clock.settle_wells(carrier.plate, ("A1",)).get("A1")
            if well is not None and (well.volume_ul > 0.0 or well.components):
                _add_components_to_ledger(self._waste_ledger, well.components)
                carrier.plate.wells["A1"] = replace(well, volume_ul=0.0, dye_nmol=0.0, components=sample_state.EMPTY)
                self._world.clock.commit_settlements(carrier.plate, {"A1": (0.0, 0.0)})

    def _on_job_cleanup(self, ctx: _ActiveBiophysicsJob, *, cancelled: bool) -> None:
        self._drain_internal_consumables()

    def run_experiments(
        self,
        *,
        rows: Sequence[Mapping[str, Any]],
        temperature: float = 25.0,
        number_of_injections: int = 19,
        injection_volume: float = 2.0,
        first_injection_volume: float = 0.4,
        injection_spacing: float = 150.0,
        initial_delay: float = 60.0,
        injection_duration: float = 4.0,
        reference_power: float = 10.0,
        stir_speed: float = 750.0,
        feedback: str = "High",
        control_subtraction: str = "Fitted offset",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        if not rows:
            raise BiophysicsWorldAdapterError("ValidationError", "rows must be non-empty", "pass at least one titration row")
        if number_of_injections < 1:
            raise BiophysicsWorldAdapterError("ValidationError", "number_of_injections must be >= 1", "set >= 1")
        volumes = [float(first_injection_volume)] + [float(injection_volume)] * (int(number_of_injections) - 1)
        if sum(volumes) > float(_p("itc.syringe_volume_ul")) + 1e-9:
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                f"total injection volume {sum(volumes):.2f} uL exceeds syringe limit",
                "lower injection_volume or number_of_injections",
            )
        cell_load = float(_p("itc.cell_load_ul"))
        syr_load = float(_p("itc.syringe_load_ul"))
        v0 = float(_p("itc.cell_volume_ul"))
        vs = float(_p("itc.syringe_volume_ul"))
        planned_rows: list[dict[str, Any]] = []
        planned_vol: dict[tuple[str, str], float] = {}
        for row in rows:
            c_slot, c_well = self._parse_well_ref(row["cell_position"])
            s_slot, s_well = self._parse_well_ref(row["syringe_position"])
            c_carrier = self._confirmed_carrier(c_slot)
            s_carrier = self._confirmed_carrier(s_slot)
            planned_vol[(c_carrier.id, c_well)] = planned_vol.get((c_carrier.id, c_well), 0.0) + cell_load
            planned_vol[(s_carrier.id, s_well)] = planned_vol.get((s_carrier.id, s_well), 0.0) + syr_load
            _require_well_has_liquid(world, c_carrier, c_well, planned_vol[(c_carrier.id, c_well)])
            _require_well_has_liquid(world, s_carrier, s_well, planned_vol[(s_carrier.id, s_well)])
            planned_rows.append(
                {
                    "cell_slot": c_slot,
                    "cell_carrier_id": c_carrier.id,
                    "cell_well": c_well,
                    "cell_position": row["cell_position"],
                    "syringe_slot": s_slot,
                    "syringe_carrier_id": s_carrier.id,
                    "syringe_well": s_well,
                    "syringe_position": row["syringe_position"],
                    "cell_concentration": float(row["cell_concentration"]),
                    "syringe_concentration": float(row["syringe_concentration"]),
                    "sample_name": str(row.get("sample_name", "")),
                }
            )

        # Load the first experiment immediately into the LabWorld internal cell & syringe carriers
        # via world.transfer_liquid so single LineageLog and UnifiedLabClock thermal exposure track them!
        first = planned_rows[0]
        cell_cid = self._internal_carrier_ids["internal_cell"]
        syr_cid = self._internal_carrier_ids["internal_syringe"]
        self._drain_internal_consumables()
        world.transfer_liquid(
            first["cell_carrier_id"],
            first["cell_well"],
            cell_cid,
            "A1",
            v0,
            instrument=self._device_id,
        )
        if cell_load > v0:
            _draw_from_world_carrier(
                world,
                self._confirmed_carrier(first["cell_slot"]),
                first["cell_well"],
                cell_load - v0,
                self._waste_ledger,
            )
        world.transfer_liquid(
            first["syringe_carrier_id"],
            first["syringe_well"],
            syr_cid,
            "A1",
            vs,
            instrument=self._device_id,
        )
        if syr_load > vs:
            _draw_from_world_carrier(
                world,
                self._confirmed_carrier(first["syringe_slot"]),
                first["syringe_well"],
                syr_load - vs,
                self._waste_ledger,
            )

        auto = float(_p("itc.automation_s"))
        per_exp = auto + float(initial_delay) + int(number_of_injections) * float(injection_spacing)
        duration_s = per_exp * len(planned_rows)
        method = {
            "temperature": float(temperature),
            "number_of_injections": int(number_of_injections),
            "injection_volume": float(injection_volume),
            "first_injection_volume": float(first_injection_volume),
            "injection_spacing": float(injection_spacing),
            "initial_delay": float(initial_delay),
            "injection_duration": float(injection_duration),
            "reference_power": float(reference_power),
            "stir_speed": float(stir_speed),
            "feedback": str(feedback),
            "control_subtraction": str(control_subtraction),
        }
        return self._admit_timed_job(
            op="run_experiments",
            duration_s=duration_s,
            plan={"rows": planned_rows, "volumes": volumes, "method": method},
            public_params={"row_count": len(planned_rows), "temperature": float(temperature)},
            job_id=job_id,
            slot_temps={
                "internal_cell": float(temperature),
                "internal_syringe": float(temperature),
            },
        )

    def _simulate_single_itc_experiment(
        self,
        exp_idx: int,
        row: dict[str, Any],
        volumes: list[float],
        method: dict[str, Any],
        cell_carrier: Carrier,
        syr_carrier: Carrier,
    ) -> dict[str, Any]:
        world = self._require_world()
        temp_c = method["temperature"]
        heats_j: list[float] = []
        inj_times: list[float] = []
        for i, vol in enumerate(volumes):
            cell_well = world.clock.view(cell_carrier.plate)["A1"]
            syr_well = world.clock.view(syr_carrier.plate)["A1"]
            v0 = float(cell_well.volume_ul)
            protein = cell_well.components.get(PROTEIN)
            lig_cell = cell_well.components.get(LIGAND)
            lig_syr = syr_well.components.get(LIGAND)
            _, _, kd, dh = ligand_constants(lig_syr or lig_cell, temp_c)
            mt0 = active_sites_molar(protein, v0)
            xt0 = (lig_cell.amount / v0 * 1e-3) if (lig_cell is not None and v0 > 0) else 0.0
            b0 = bound_complex(mt0, xt0, kd)
            # Transfer injection aliquot from internal_syringe -> internal_cell via single LineageLog.
            syr_frac = min(vol, syr_well.volume_ul) / syr_well.volume_ul if syr_well.volume_ul > 0 else 0.0
            _, taken_syr = sample_state.split(syr_well.components, syr_frac)
            world.transfer_liquid(
                syr_carrier.id,
                "A1",
                cell_carrier.id,
                "A1",
                vol,
                instrument=self._device_id,
            )
            mixed = world.clock.view(cell_carrier.plate)["A1"]
            mt1 = active_sites_molar(mixed.components.get(PROTEIN), mixed.volume_ul)
            x_item = mixed.components.get(LIGAND)
            xt1 = (x_item.amount / mixed.volume_ul * 1e-3) if (x_item is not None and mixed.volume_ul > 0) else 0.0
            b1 = bound_complex(mt1, xt1, kd)
            formed_mol = b1 * mixed.volume_ul * 1e-6 - b0 * v0 * 1e-6
            injected_nmol = taken_syr[LIGAND].amount if LIGAND in taken_syr else 0.0
            dilution = (
                lig_syr.properties["dilution_dh_kj_mol"] * 1000.0 if lig_syr is not None else 0.0
            ) * injected_nmol * 1e-9
            heats_j.append(dh * formed_mol + dilution)
            inj_times.append(method["initial_delay"] + i * method["injection_spacing"])
            # Overflow equal volume out of calorimeter cell to waste ledger.
            _draw_from_world_carrier(world, cell_carrier, "A1", vol, self._waste_ledger)

        heats_ucal = [h / (CAL * 1e-6) + self._rng.gauss(0.0, 0.02) for h in heats_j]
        fit = None
        if len(heats_ucal) >= 4:
            fit = fit_one_set(
                heats_ucal,
                volumes,
                row["cell_concentration"],
                row["syringe_concentration"],
                temp_c,
                fit_offset=method["control_subtraction"] == "Fitted offset",
            )
        fit_summary = None
        if fit is not None:
            fit_summary = {
                k: fit[k]
                for k in ("model", "N", "KD_m", "dH_kcal_mol", "dG_kcal_mol", "minus_TdS_kcal_mol", "chi2")
            }
        return {
            "experiment": exp_idx,
            "cell_position": row["cell_position"],
            "syringe_position": row["syringe_position"],
            "sample_name": row["sample_name"],
            "injection_times_s": _series(inj_times),
            "heats_ucal": _series(heats_ucal),
            "fit": fit_summary,
        }

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plan = ctx.plan
        volumes = plan["volumes"]
        method = plan["method"]
        cell_carrier = world.carrier_at((self._device_id, "internal_cell"))
        syr_carrier = world.carrier_at((self._device_id, "internal_syringe"))
        assert cell_carrier is not None and syr_carrier is not None
        v0 = float(_p("itc.cell_volume_ul"))
        vs = float(_p("itc.syringe_volume_ul"))
        cell_load = float(_p("itc.cell_load_ul"))
        syr_load = float(_p("itc.syringe_load_ul"))
        experiments: list[dict[str, Any]] = []
        for idx, row in enumerate(plan["rows"], 1):
            if idx > 1:
                self._drain_internal_consumables()
                world.transfer_liquid(row["cell_carrier_id"], row["cell_well"], cell_carrier.id, "A1", v0, instrument=self._device_id)
                if cell_load > v0:
                    _draw_from_world_carrier(world, self._confirmed_carrier(row["cell_slot"]), row["cell_well"], cell_load - v0, self._waste_ledger)
                world.transfer_liquid(row["syringe_carrier_id"], row["syringe_well"], syr_carrier.id, "A1", vs, instrument=self._device_id)
                if syr_load > vs:
                    _draw_from_world_carrier(world, self._confirmed_carrier(row["syringe_slot"]), row["syringe_well"], syr_load - vs, self._waste_ledger)
            experiments.append(self._simulate_single_itc_experiment(idx, row, volumes, method, cell_carrier, syr_carrier))
        self._drain_internal_consumables()
        return {"experiments": experiments}


# ---------------------------------------------------------------------------
# 6. proteinsimple_maurice (injections STRICTLY in public_meta, NEVER in state)
# ---------------------------------------------------------------------------

class WorldMauriceAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``proteinsimple_maurice``.

    Strict contract: ``injections`` list is kept exclusively inside ``public_meta``
    (both device ``inspect()["public_meta"]["injections"]`` and the installed
    cartridge carrier's ``public_meta["injections"]``), and NEVER placed in ``state``.
    """

    ASSET_ID = "proteinsimple_maurice"
    DEFAULT_DEVICE_ID = "proteinsimple_maurice"
    SAMPLE_SLOTS = {
        "plate": ("microplate_96",),
        "cartridge": ("maurice_cief_cartridge", "maurice_cesds_cartridge"),
    }

    def _init_device_state(self) -> None:
        existing = self._public_meta.get("injections")
        if not isinstance(existing, list):
            self._public_meta["injections"] = []
        self._public_meta["cartridge_injections"] = len(self._public_meta["injections"])

    def _cartridge_injections_list(self, cartridge: Carrier) -> list[dict[str, Any]]:
        raw = cartridge.public_meta.get("injections")
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                "cartridge public_meta['injections'] must be a list",
                "create cartridges with make_biophysics_carrier()",
            )
        return list(raw)

    def _extra_public_meta(self) -> dict[str, Any]:
        if self._world is not None:
            cart = self._world.carrier_at((self._device_id, "cartridge"))
            if cart is not None:
                injs = self._cartridge_injections_list(cart)
                return {
                    "injections": deepcopy(injs),
                    "cartridge_injections": len(injs),
                }
        return {
            "injections": deepcopy(self._public_meta.get("injections", [])),
            "cartridge_injections": len(self._public_meta.get("injections", [])),
        }

    def run_batch(
        self,
        *,
        rows: Sequence[Mapping[str, Any]],
        focus_voltage: float = 3000.0,
        focus_time: float = 6.0,
        prefocus_voltage: float = 1500.0,
        prefocus_time: float = 1.0,
        detection: str = "Absorbance and Native Fluorescence",
        native_fluorescence_exposure: float = 10.0,
        separation_voltage: float = 5750.0,
        separation_time: float = 25.0,
        sample_injection_voltage: float = 4600.0,
        sample_injection_time: float = 20.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        cartridge = world.carrier_at((self._device_id, "cartridge"))
        if cartridge is None:
            raise BiophysicsWorldAdapterError(
                "CartridgeMissing",
                f"{self._device_id} has no installed cartridge",
                "load a maurice_cief_cartridge or maurice_cesds_cartridge into 'cartridge'",
            )
        plate = self._confirmed_carrier("plate")
        if not rows:
            raise BiophysicsWorldAdapterError("ValidationError", "rows must be non-empty", "pass at least one batch row")
        mode = "cIEF" if cartridge.format == "maurice_cief_cartridge" else "CE-SDS"
        expanded: list[dict[str, Any]] = []
        planned_vol: dict[str, float] = {}
        load_ul = float(_p("maurice.load_ul"))
        min_well_ul = float(_p("maurice.min_well_ul"))
        for row in rows:
            wn = _check_nonempty_str(row["well"], name="row.well")
            count = int(row.get("injections", 1))
            if count < 1:
                raise BiophysicsWorldAdapterError("ValidationError", "row injections must be >= 1", "set injections >= 1")
            need = max(count * load_ul, min_well_ul)
            planned_vol[wn] = planned_vol.get(wn, 0.0) + count * load_ul
            _require_well_has_liquid(world, plate, wn, max(planned_vol[wn], need))
            for _ in range(count):
                expanded.append({"well": wn, "sample_name": str(row.get("sample_name", ""))})
        prior_injs = self._cartridge_injections_list(cartridge)
        if len(prior_injs) + len(expanded) > MAURICE_MAX_INJECTIONS:
            raise BiophysicsWorldAdapterError(
                "CartridgeExhausted",
                f"{len(expanded)} injections would exceed the {MAURICE_MAX_INJECTIONS}-injection cartridge limit",
                "replace the cartridge or shorten the batch",
            )
        if mode == "cIEF":
            per_s = float(_p("maurice.cief_overhead_s")) + 60.0 * (float(prefocus_time) + float(focus_time))
        else:
            per_s = float(_p("maurice.cesds_overhead_s")) + float(sample_injection_time) + 60.0 * float(separation_time)
        duration_s = per_s * len(expanded)
        method = {
            "focus_voltage": float(focus_voltage),
            "focus_time": float(focus_time),
            "prefocus_voltage": float(prefocus_voltage),
            "prefocus_time": float(prefocus_time),
            "detection": str(detection),
            "native_fluorescence_exposure": float(native_fluorescence_exposure),
            "separation_voltage": float(separation_voltage),
            "separation_time": float(separation_time),
            "sample_injection_voltage": float(sample_injection_voltage),
            "sample_injection_time": float(sample_injection_time),
        }
        return self._admit_timed_job(
            op="run_batch",
            duration_s=duration_s,
            plan={"mode": mode, "rows": expanded, "method": method},
            public_params={"mode": mode, "injection_count": len(expanded)},
            job_id=job_id,
        )

    def _run_icief_injection(self, item: Any, conc_ug_ml: float, method: dict[str, Any]) -> dict[str, Any]:
        exposure = (
            (method["focus_voltage"] / 3000.0) * method["focus_time"] * 60.0
            + 0.25 * (method["prefocus_voltage"] / 1500.0) * method["prefocus_time"] * 60.0
        )
        sigma = float(_p("maurice.pi_sigma_focused")) + (
            float(_p("maurice.pi_sigma_unfocused")) - float(_p("maurice.pi_sigma_focused"))
        ) * exp(-exposure / float(_p("maurice.focus_tau_s")))
        pi0 = float(_p("protein_a.pi_main"))
        components = []
        if item is not None:
            intact = float(item.properties["intact_fraction"])
            acidic, basic = float(_p("protein_a.acidic_share")), float(_p("protein_a.basic_share"))
            components = [
                (pi0, intact * (1.0 - acidic - basic)),
                (pi0 - float(_p("protein_a.acidic_shift")), intact * acidic),
                (pi0 + float(_p("protein_a.basic_shift")), intact * basic),
                (pi0 - float(_p("protein_a.fragment_pi_shift")), 1.0 - intact),
            ]
        xs = [round(3.0 + 0.02 * k, 4) for k in range(351)]
        noise = 1.0
        scale = 3.0 * noise / float(_p("maurice.lod_abs_ug_ml"))
        ys = [
            sum(
                share * conc_ug_ml * scale * float(_p("maurice.pi_sigma_focused")) / sigma * exp(-0.5 * ((x - c) / sigma) ** 2)
                for c, share in components
            )
            + self._rng.gauss(0.0, noise)
            for x in xs
        ]
        peaks = find_peaks(xs, ys, noise)
        total = sum(p["area"] for p in peaks)
        table = []
        if peaks and total > 0:
            main = max(peaks, key=lambda p: p["area"])
            for p in peaks:
                kind = "main" if p is main else ("acidic" if p["x"] < main["x"] else "basic")
                table.append(
                    {
                        "pi": round(p["x"], 3),
                        "area": _round(p["area"], 5),
                        "percent_area": _round(100.0 * p["area"] / total, 5),
                        "peak_type": kind,
                    }
                )
        summary = (
            {
                f"percent_{kind}": _round(sum(r["percent_area"] for r in table if r["peak_type"] == kind), 5)
                for kind in ("acidic", "main", "basic")
            }
            if table
            else {"percent_acidic": None, "percent_main": None, "percent_basic": None}
        )
        return {"absorbance_280": {"peaks": table, "summary": summary}}

    def _run_cesds_injection(self, item: Any, conc_ug_ml: float, method: dict[str, Any]) -> dict[str, Any]:
        voltage = method["separation_voltage"]
        t_main = float(_p("maurice.cesds_main_fraction")) * float(_p("maurice.cesds_reference_min")) * 5750.0 / voltage
        t_frag = t_main * (1.0 + 0.25 * log10(float(_p("protein_a.fragment_mass_ratio"))))
        load = conc_ug_ml * (method["sample_injection_voltage"] / 4600.0) * (method["sample_injection_time"] / 20.0)
        components = []
        if item is not None:
            intact = float(item.properties["intact_fraction"])
            components = [(t_main, intact), (t_frag, 1.0 - intact)]
        noise = 0.05
        dt = 0.05
        xs = [round(k * dt, 4) for k in range(int(method["separation_time"] / dt) + 1)]
        sigma = float(_p("maurice.cesds_sigma_min")) * 5750.0 / voltage
        ys = [
            sum(share * load * 0.02 * exp(-0.5 * ((x - c) / sigma) ** 2) for c, share in components)
            + self._rng.gauss(0.0, noise)
            for x in xs
        ]
        peaks = find_peaks(xs, ys, noise)
        for p in peaks:
            p["corrected"] = p["area"] / max(p["x"], 1e-9)
        total = sum(p["corrected"] for p in peaks)
        table = []
        if peaks and total > 0:
            main = max(peaks, key=lambda p: p["corrected"])
            for p in peaks:
                kind = "main" if p is main else ("LMW" if p["x"] < main["x"] else "HMW")
                table.append(
                    {
                        "migration_time_min": round(p["x"], 4),
                        "area": _round(p["area"], 5),
                        "corrected_area": _round(p["corrected"], 5),
                        "percent_corrected_area": _round(100.0 * p["corrected"] / total, 5),
                        "peak_type": kind,
                    }
                )
        purity = next((r["percent_corrected_area"] for r in table if r["peak_type"] == "main"), None)
        return {"uv_220": {"peaks": table, "percent_purity": purity}}

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plate = self._confirmed_carrier("plate")
        cartridge = self._confirmed_carrier("cartridge")
        cart_injections = self._cartridge_injections_list(cartridge)
        plan = ctx.plan
        mode = plan["mode"]
        method = plan["method"]
        load_ul = float(_p("maurice.load_ul"))
        batch_results: list[dict[str, Any]] = []
        for idx, row in enumerate(plan["rows"], 1):
            wn = row["well"]
            well = world.clock.view(plate.plate)[wn]
            item = well.components.get(PROTEIN)
            conc_ug_ml = item.amount / well.volume_ul if (item is not None and well.volume_ul > 0) else 0.0
            _draw_from_world_carrier(world, plate, wn, load_ul, self._waste_ledger)
            cart_inj_num = len(cart_injections) + 1
            rec: dict[str, Any] = {
                "injection": idx,
                "well": wn,
                "sample_name": row["sample_name"],
                "assay": mode,
                "cartridge_injection": cart_inj_num,
                "finished_s": settled_s,
            }
            if cart_inj_num > MAURICE_GUARANTEED_INJECTIONS:
                rec["warning"] = "cartridge beyond its 100 guaranteed injections"
            if mode == "cIEF":
                rec.update(self._run_icief_injection(item, conc_ug_ml, method))
            else:
                rec.update(self._run_cesds_injection(item, conc_ug_ml, method))
            batch_results.append(rec)
            # Store compact public injection log entry strictly in public_meta (never in state).
            log_entry = {
                "job_id": ctx.job_id,
                "cartridge_injection": cart_inj_num,
                "well": wn,
                "assay": mode,
                "finished_s": settled_s,
            }
            cart_injections.append(log_entry)
        _update_carrier_public_meta(
            cartridge,
            {"injections": cart_injections, "injections_used": len(cart_injections)},
        )
        self._public_meta["injections"] = deepcopy(cart_injections)
        self._public_meta["cartridge_injections"] = len(cart_injections)
        return {"assay": mode, "injections": batch_results}


# ---------------------------------------------------------------------------
# 7. unchained_uncle (Unchained Labs Uncle Tm/Tagg/DLS across uni1..uni3)
# ---------------------------------------------------------------------------

class WorldUncleAdapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``unchained_uncle``."""

    ASSET_ID = "unchained_uncle"
    DEFAULT_DEVICE_ID = "unchained_uncle"
    SAMPLE_SLOTS = {
        "uni1": ("uncle_uni",),
        "uni2": ("uncle_uni",),
        "uni3": ("uncle_uni",),
    }

    def run_experiment(
        self,
        *,
        samples: Sequence[Mapping[str, Any]],
        application: str = "Tm & Tagg with optional DLS",
        start_temperature: float = 25.0,
        end_temperature: float = 95.0,
        ramp_rate: float = 1.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        if not samples:
            raise BiophysicsWorldAdapterError("ValidationError", "samples must be non-empty", "pass at least one uni well")
        if end_temperature <= start_temperature:
            raise BiophysicsWorldAdapterError(
                "ValidationError",
                "end_temperature must exceed start_temperature",
                "set an increasing thermal ramp",
            )
        rate = _require_positive_finite(ramp_rate, name="ramp_rate")
        parsed: list[dict[str, Any]] = []
        used_slots: set[str] = set()
        for entry in samples:
            pos = _check_nonempty_str(entry["position"], name="sample.position")
            slot_name, _, wn = pos.partition(":")
            if slot_name not in self.SAMPLE_SLOTS:
                raise BiophysicsWorldAdapterError("PositionUnknown", f"unknown Uncle slot {slot_name!r}", "use uni1..uni3")
            carrier = self._confirmed_carrier(slot_name)
            _require_well_has_liquid(world, carrier, wn, 5.0)
            used_slots.add(slot_name)
            parsed.append({"slot": slot_name, "well": wn, "position": pos, "sample_name": str(entry.get("sample_name", ""))})
        duration_s = max(60.0, (float(end_temperature) - float(start_temperature)) / rate * 60.0)
        mid_temp_c = 0.5 * (float(start_temperature) + float(end_temperature))
        return self._admit_timed_job(
            op="run_experiment",
            duration_s=duration_s,
            plan={
                "samples": parsed,
                "application": str(application),
                "start_temperature": float(start_temperature),
                "end_temperature": float(end_temperature),
                "ramp_rate": rate,
            },
            public_params={
                "application": str(application),
                "sample_count": len(parsed),
                "start_temperature": float(start_temperature),
                "end_temperature": float(end_temperature),
            },
            job_id=job_id,
            slot_temps={slot: mid_temp_c for slot in used_slots},
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plan = ctx.plan
        t0, t1 = plan["start_temperature"], plan["end_temperature"]
        steps = max(8, min(70, int(round(t1 - t0)) + 1))
        temps = [t0 + (t1 - t0) * k / max(1, steps - 1) for k in range(steps)]
        out_samples: list[dict[str, Any]] = []
        for entry in plan["samples"]:
            carrier = self._confirmed_carrier(entry["slot"])
            well = world.clock.view(carrier.plate)[entry["well"]]
            item = well.components.get(PROTEIN)
            bcms: list[float] = []
            s266: list[float] = []
            for temp_c in temps:
                if item is not None:
                    tm_true = float(item.properties["tm_c"])
                    unf = theta_unfolded(tm_true, temp_c)
                    bcm = 330.0 + 18.0 * unf + self._rng.gauss(0.0, 0.15)
                    sp = species(item, temp_c, well.volume_ul)
                    sls = sum(c * (m / 1e5) for _, c, m, _, _ in sp) * 800.0 + 50.0 + self._rng.gauss(0.0, 2.0)
                else:
                    bcm = 330.0 + self._rng.gauss(0.0, 0.5)
                    sls = 40.0 + self._rng.gauss(0.0, 2.0)
                bcms.append(bcm)
                s266.append(max(0.0, sls))
            smooth = _moving_average(bcms, 1)
            diffs = [smooth[i + 1] - smooth[i] for i in range(len(smooth) - 1)]
            peak_idx = max(range(len(diffs)), key=lambda i: diffs[i]) if diffs else 0
            tm_est = 0.5 * (temps[peak_idx] + temps[peak_idx + 1]) if (item is not None and max(diffs, default=0.0) > 0.1) else None
            tonset = _onset(temps, smooth, float(_p("uncle.onset_fraction"))) if tm_est is not None else None
            tagg = _onset(temps, _moving_average(s266, 1), float(_p("uncle.onset_fraction"))) if item is not None else None
            out_samples.append(
                {
                    "position": entry["position"],
                    "sample_name": entry["sample_name"],
                    "temperature_c": _series(temps, 4),
                    "bcm_nm": _series(bcms, 5),
                    "sls_266": _series(s266, 5),
                    "tm_c": _round(tm_est, 4),
                    "tonset_c": _round(tonset, 4),
                    "tagg_266_c": _round(tagg, 4),
                }
            )
        return {"application": plan["application"], "samples": out_samples}


# ---------------------------------------------------------------------------
# 8. wyatt_dynapro_pr3 (Wyatt DynaPro Plate Reader III DLS)
# ---------------------------------------------------------------------------

class WorldDynaProPR3Adapter(WorldBiophysicsDeviceBase):
    """Unified ``LabWorld`` adapter for ``wyatt_dynapro_pr3``."""

    ASSET_ID = "wyatt_dynapro_pr3"
    DEFAULT_DEVICE_ID = "wyatt_dynapro_pr3"
    SAMPLE_SLOTS = {"plate": ("microplate_96", "halfarea_96", "microplate_384")}

    def read_plate(
        self,
        *,
        wells: Sequence[str],
        temperature: float = 25.0,
        acquisitions: int = 10,
        acquisition_time: float = 5.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        if not wells:
            raise BiophysicsWorldAdapterError("ValidationError", "wells must be non-empty", "pass at least one well")
        carrier = self._confirmed_carrier("plate")
        well_list = tuple(wells)
        for wn in well_list:
            _require_well_has_liquid(world, carrier, wn, 10.0)
        acq_n = max(1, int(acquisitions))
        acq_s = _require_positive_finite(acquisition_time, name="acquisition_time")
        duration_s = max(10.0, len(well_list) * acq_n * acq_s)
        return self._admit_timed_job(
            op="read_plate",
            duration_s=duration_s,
            plan={"wells": well_list, "temperature": float(temperature), "acquisitions": acq_n, "acquisition_time": acq_s},
            public_params={"wells": list(well_list), "temperature": float(temperature), "acquisitions": acq_n},
            job_id=job_id,
            slot_temps={"plate": float(temperature)},
        )

    def _execute_settled_job(self, ctx: _ActiveBiophysicsJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        carrier = self._confirmed_carrier("plate")
        plan = ctx.plan
        temp_c = plan["temperature"]
        eta = eta_water_mpa_s(temp_c)
        out_wells: list[dict[str, Any]] = []
        for wn in plan["wells"]:
            well = world.clock.view(carrier.plate)[wn]
            item = well.components.get(PROTEIN)
            sp = species(item, temp_c, well.volume_ul)
            lnp_z_avg_nm: float | None = None
            if sp:
                weights = [c * m for _, c, m, _, _ in sp]
                w_sum = sum(weights)
                inv_rh = sum(w / rh for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
                z_rh = (1.0 / inv_rh) * (1.0 + self._rng.gauss(0.0, 0.015))
                mean_sq = sum(w * ((1.0 / rh) - inv_rh) ** 2 for w, (_, _, _, rh, _) in zip(weights, sp)) / max(w_sum, 1e-30)
                pdi = min(1.0, max(0.01, mean_sq / max(inv_rh * inv_rh, 1e-30) + 0.02))
                peaks = [
                    {"radius_nm": _round(rh, 4), "percent_intensity": _round(100.0 * w / w_sum, 3)}
                    for w, (_, _, _, rh, _) in zip(weights, sp)
                    if w_sum > 0 and w / w_sum >= 0.01
                ]
                intensity_kcps = _round(max(5.0, w_sum * 1e-2 + self._rng.gauss(0.0, 1.0)), 4)
            else:
                lipid = well.components.get(LIPID)
                if lipid is not None and float(lipid.amount) > 0.0 and well.volume_ul > 0.0:
                    z_avg = float(lipid.properties.get("z_average_nm", 0.0))
                    if z_avg <= 0.0:
                        z_avg = 80.0
                    pdi_true = float(lipid.properties.get("pdi", 0.0))
                    if pdi_true <= 0.0:
                        pdi_true = 0.12
                    cargo_in_mg = float(well.amount(CARGO_IN))
                    conc_mg_ml = (float(lipid.amount) + cargo_in_mg) / max(well.volume_ul / 1000.0, 1e-12)
                    z_rh = (z_avg / 2.0) * (1.0 + self._rng.gauss(0.0, 0.015))
                    lnp_z_avg_nm = 2.0 * z_rh
                    pdi = min(1.0, max(0.01, pdi_true + self._rng.gauss(0.0, 0.008)))
                    if pdi_true <= 0.20:
                        peaks = [{"radius_nm": _round(z_avg / 2.0, 4), "percent_intensity": 100.0}]
                    else:
                        agg_pct = min(65.0, max(12.0, (pdi_true - 0.15) * 160.0))
                        main_pct = 100.0 - agg_pct
                        peaks = [
                            {"radius_nm": _round(z_avg / 2.0, 4), "percent_intensity": _round(main_pct, 3)},
                            {"radius_nm": _round((z_avg / 2.0) * (1.6 + pdi_true), 4), "percent_intensity": _round(agg_pct, 3)},
                        ]
                    scatter = conc_mg_ml * ((z_avg / 80.0) ** 3) * 180.0
                    intensity_kcps = _round(max(5.0, scatter + self._rng.gauss(0.0, 2.0)), 4)
                else:
                    z_rh = None
                    pdi = None
                    peaks = []
                    intensity_kcps = _round(max(1.0, 2.0 + self._rng.gauss(0.0, 0.3)), 4)
            # Public DLS readout strictly omits internal volume/temperature/mass-percentage fields.
            entry: dict[str, Any] = {
                "well": wn,
                "radius_nm": _round(z_rh, 4),
                "pdi": _round(pdi, 4),
                "intensity_kcps": intensity_kcps,
                "viscosity_mpa_s": _round(eta, 4),
                "peaks": peaks,
            }
            if lnp_z_avg_nm is not None:
                entry["z_average_nm"] = _round(lnp_z_avg_nm, 4)
            out_wells.append(entry)
        return {"wells": out_wells}


# ---------------------------------------------------------------------------
# Family registry and convenience attachers
# ---------------------------------------------------------------------------

BIOPHYSICS_ADAPTER_CLASSES: dict[str, type[WorldBiophysicsDeviceBase]] = {
    "protein_nanodsf": WorldNanoDSFAdapter,
    "protein_bli": WorldBLIAdapter,
    "protein_sec": WorldSECAdapter,
    "cytiva_biacoret200": WorldBiacoreT200Adapter,
    "malvern_peaqitc_automated": WorldPeaqITCAdapter,
    "proteinsimple_maurice": WorldMauriceAdapter,
    "unchained_uncle": WorldUncleAdapter,
    "wyatt_dynapro_pr3": WorldDynaProPR3Adapter,
}


def create_biophysics_adapter(
    asset_id: str,
    *,
    world: LabWorld | None = None,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float = BIOPHYSICS_AMBIENT_TEMP_C,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldBiophysicsDeviceBase:
    """Instantiate (and optionally attach) one of the 8 Phase 3E biophysics adapters."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    cls = BIOPHYSICS_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unknown biophysics family asset {key!r}; expected one of {BIOPHYSICS_FAMILY_ASSETS}")
    return cls(
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_biophysics_family_to_world(
    world: LabWorld,
    assets: Sequence[str] = BIOPHYSICS_FAMILY_ASSETS,
    *,
    seed: int = 0,
    ambient_c: float = BIOPHYSICS_AMBIENT_TEMP_C,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, WorldBiophysicsDeviceBase]:
    """Attach the Phase 3E biophysics family and ``THERMAL_AGGREGATION`` hook to ``world``."""
    register_thermal_aggregation_hook(world, exist_ok=True)
    attached: dict[str, WorldBiophysicsDeviceBase] = {}
    id_map = dict(device_ids or {})
    for asset_id in assets:
        attached[asset_id] = create_biophysics_adapter(
            asset_id,
            world=world,
            device_id=id_map.get(asset_id),
            seed=seed,
            ambient_c=ambient_c,
        )
    return attached


__all__ = [
    "BIACORE_FLOW_CELL_SLOTS",
    "BIOPHYSICS_ADAPTER_CLASSES",
    "BIOPHYSICS_AMBIENT_TEMP_C",
    "BIOPHYSICS_DECLARED_ERRORS",
    "BIOPHYSICS_DEEPWELL_96_FORMAT",
    "BIOPHYSICS_EXTRA_FORMATS",
    "BIOPHYSICS_FAMILY_ASSETS",
    "BIOPHYSICS_FAMILY_NAME",
    "BIOPHYSICS_INSTRUMENT_CELL_FORMAT",
    "BIOPHYSICS_MICROPLATE_384_FORMAT",
    "BIOPHYSICS_THERMAL_AGGREGATION_HOOK_ID",
    "BIOPHYSICS_THERMAL_AGGREGATION_STAGE",
    "BIOPHYSICS_THERMAL_AGGREGATION_STEP_S",
    "BIOPHYSICS_THERMAL_LEDGER_AGG_FRACTION_DELTA",
    "BIOPHYSICS_THERMAL_LEDGER_AGG_PROTEIN_NG",
    "BiophysicsWorldAdapterError",
    "ITC_INTERNAL_CONSUMABLE_SLOTS",
    "MAURICE_GUARANTEED_INJECTIONS",
    "MAURICE_MAX_INJECTIONS",
    "WorldBLIAdapter",
    "WorldBiacoreT200Adapter",
    "WorldBiophysicsDeviceBase",
    "WorldDynaProPR3Adapter",
    "WorldMauriceAdapter",
    "WorldNanoDSFAdapter",
    "WorldPeaqITCAdapter",
    "WorldSECAdapter",
    "WorldUncleAdapter",
    "attach_biophysics_family_to_world",
    "build_thermal_aggregation_hook",
    "create_biophysics_adapter",
    "host_thermal_aggregation_ledger",
    "is_protein_liquid_well",
    "make_biophysics_carrier",
    "register_thermal_aggregation_hook",
    "resolve_biophysics_format",
    "thermal_aggregation_condition_active",
]
