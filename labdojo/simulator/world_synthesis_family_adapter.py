"""Phase 3D unified ``LabWorld`` adapter family for all 6 Synthesis instruments and ``ReactionClock``.

Covers all 6 batch-5b synthesis instruments:
  - ``radleys_mya4`` (Radleys Mya 4 reaction station, 4 zones ``"1"``..``"4"``)
  - ``syrris_asiadiscovery`` (Syrris Asia Discovery flow chemistry, 12 positions)
  - ``antonpaar_monowave400`` (Anton Paar Monowave 400 microwave reactor, 24 positions)
  - ``biotage_selekt`` (Biotage Selekt flash chromatography, sample + 144 fraction slots)
  - ``cem_libertyblue`` (CEM Liberty Blue microwave peptide synthesizer, 6 positions)
  - ``cytiva_oligosynt`` (Cytiva AKTA oligosynt oligomer synthesizer, 8 positions)

Design guarantees:
1. ``ReactionClock`` integrated into ``UnifiedLabClock`` as a ``ProcessHook`` at stage
   ``"reaction"`` (grid ``synthesis.constants.CLOCK_STEP_S = 600.0 s``): applies first-order
   bench cooling (``BENCH_TAU_S = 900.0 s``, 60 s sub-steps when cooling) and
   ``synthesis.constants.react`` strictly to liquid wells holding ``compound_A`` or
   ``product_AB`` under active temperature conditions. Pure water, inert dye, excipient
   solids, proteins, DNA, and empty wells trigger zero hook invocations and zero writes.
2. Single ownership on ``LabWorld``: every synthesis vessel, reagent bottle, column,
   Samplet cartridge, collection tube, and fraction tube is a single-well ``Carrier`` owned
   by ``LabWorld``. Legacy station classes operate through live carrier-backed proxies
   reading and writing ``Carrier.plate.wells["A1"]`` directly inside ``world.clock.settled``
   and recording directly into the single global ``world.lineage`` (zero ``external`` edges).
3. Unified ``LabWorld.aliquot`` and ``LabWorld.transfer_liquid`` replace legacy
   ``SynthesisCell.to_analytical``: reaction mixtures and purified fractions transfer
   directly to Analytical vials, Workcell microplates, Biophysics plates, Physchem vessels,
   or other Synthesis vessels with full 4D conservation and S2 isolation.
4. Compatibility with ``world_mya4_adapter.py``: preserves 4-zone ``("1", "2", "3", "4")``
   custody, all 5 Mya 4 vessel formats, and clean coexistence on the same ``LabWorld``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import ceil, exp, isfinite
import tomllib
from types import MappingProxyType
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage as lin
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state as ss
from labdojo.simulator import synthesis_devices as sd
from labdojo.simulator.absorbance_reader import Plate, Well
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, CarrierFormat
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.synthesis.constants import (
    A as SYNTH_A,
    AB as SYNTH_AB,
    AMBIENT_C as SYNTH_AMBIENT_C,
    BENCH_TAU_S as SYNTH_BENCH_TAU_S,
    CLOCK_STEP_S as SYNTH_CLOCK_STEP_S,
    R as SYNTH_R,
    S as SYNTH_S,
    SOLVENTS as SYNTH_SOLVENTS,
    mix_solvents,
    react as synth_react,
)
from labdojo.simulator.synthesis.runtime import _has_contents, _lineage_label
from labdojo.simulator.unified_lab_clock import (
    HookContext,
    HookPiece,
    HookResult,
    ProcessHook,
    UnifiedLabClock,
)
from labdojo.simulator.world_analytical_family_adapter import (
    ANALYTICAL_CARRIER_FORMATS,
    analytical_carrier_format,
)
from labdojo.simulator.world_deadlines import (
    DeadlineJob,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_mya4_adapter import (
    MYA4_ASSET_ID,
    MYA4_SLOT_IDS,
    MYA4_SUPPORTED_FORMATS,
    WorldMya4Adapter,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt
from labdojo.simulator.world_transactions import TransactionReceipt


SYNTHESIS_FAMILY_ASSETS: tuple[str, ...] = (
    "radleys_mya4",
    "syrris_asiadiscovery",
    "antonpaar_monowave400",
    "biotage_selekt",
    "cem_libertyblue",
    "cytiva_oligosynt",
)

# ------------------------------------------------------------------ ReactionClock ProcessHook constants

SYNTHESIS_REACTION_HOOK_ID: str = "synthesis_reaction_clock"
SYNTHESIS_REACTION_STAGE: str = "reaction"
SYNTHESIS_REACTION_STEP_S: float = float(SYNTH_CLOCK_STEP_S)

SYNTHESIS_REACTION_READ_FIELDS: tuple[str, ...] = (
    "volume_ul",
    "temperature_c",
    "components",
    "conditions",
    "seal",
)
SYNTHESIS_REACTION_WRITE_FIELDS: tuple[str, ...] = (
    "temperature_c",
    "components",
    "ledger",
)
SYNTHESIS_REACTION_COMPONENTS: tuple[str, ...] = (SYNTH_A, SYNTH_R, SYNTH_AB, SYNTH_S)

LEDGER_A_DELTA_NMOL: str = "compound_A_delta_nmol"
LEDGER_AB_DELTA_NMOL: str = "product_AB_delta_nmol"
LEDGER_S_DELTA_NMOL: str = "side_product_S_delta_nmol"

# Module-local single-well CarrierFormats for synthesis vessels not in labware.CARRIER_FORMATS.
_EXTRA_SYNTHESIS_FORMATS: dict[str, CarrierFormat] = {
    "selekt_samplet": CarrierFormat(
        name="selekt_samplet",
        well_names=("A1",),
        well_capacity_ul=5000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="cartridge",
        description="Biotage Samplet dry-load cartridge (sample adsorbed on silica, single-well)",
    ),
    "fraction_tube": CarrierFormat(
        name="fraction_tube",
        well_names=("A1",),
        well_capacity_ul=480000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="tube",
        description="Biotage Selekt flash-chromatography fraction collection tube (single-well)",
    ),
    "lb_reaction_vessel": CarrierFormat(
        name="lb_reaction_vessel",
        well_names=("A1",),
        well_capacity_ul=30000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="vessel",
        description="CEM Liberty Blue microwave peptide reaction vessel with resin (30 mL, single-well)",
    ),
    "lb_reagent_bottle": CarrierFormat(
        name="lb_reagent_bottle",
        well_names=("A1",),
        well_capacity_ul=1000000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="bottle",
        description="CEM Liberty Blue amino acid or reagent bottle (1 L, single-well)",
    ),
    "oligo_column_1_2ml": CarrierFormat(
        name="oligo_column_1_2ml",
        well_names=("A1",),
        well_capacity_ul=1200.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="column",
        description="AKTA oligosynt synthesis column packed with solid support (1.2 mL bed, single-well)",
    ),
    "oligo_column_6_3ml": CarrierFormat(
        name="oligo_column_6_3ml",
        well_names=("A1",),
        well_capacity_ul=6300.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="column",
        description="AKTA oligosynt synthesis column packed with solid support (6.3 mL bed, single-well)",
    ),
    "oligo_column_24ml": CarrierFormat(
        name="oligo_column_24ml",
        well_names=("A1",),
        well_capacity_ul=24000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="column",
        description="AKTA oligosynt synthesis column packed with solid support (24 mL bed, single-well)",
    ),
    "oligo_reagent_bottle": CarrierFormat(
        name="oligo_reagent_bottle",
        well_names=("A1",),
        well_capacity_ul=10000000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="bottle",
        description="AKTA oligosynt monomer, reagent, or solvent bottle (up to 10 L, single-well)",
    ),
}

SYNTHESIS_CARRIER_FORMATS: Mapping[str, CarrierFormat] = MappingProxyType(
    {
        "stock_bottle": CARRIER_FORMATS["stock_bottle"],
        "g10_vial": CARRIER_FORMATS["g10_vial"],
        "g30_vial": CARRIER_FORMATS["g30_vial"],
        "asia_reservoir": CARRIER_FORMATS["asia_reservoir"],
        "asia_sample_vial": CARRIER_FORMATS["asia_sample_vial"],
        "asia_collection_tube": CARRIER_FORMATS["asia_collection_tube"],
        "mya_vessel_10ml": CARRIER_FORMATS["mya_vessel_10ml"],
        "mya_vessel_50ml": CARRIER_FORMATS["mya_vessel_50ml"],
        "mya_vessel_100ml": CARRIER_FORMATS["mya_vessel_100ml"],
        "mya_vessel_250ml": CARRIER_FORMATS["mya_vessel_250ml"],
        "mya_vessel_400ml": CARRIER_FORMATS["mya_vessel_400ml"],
        "selekt_load_vial": CARRIER_FORMATS["selekt_load_vial"],
        **_EXTRA_SYNTHESIS_FORMATS,
    }
)

SYNTHESIS_ASSET_FORMATS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "radleys_mya4": MYA4_SUPPORTED_FORMATS,
        "syrris_asiadiscovery": ("asia_reservoir", "asia_sample_vial", "asia_collection_tube"),
        "antonpaar_monowave400": ("g10_vial", "g30_vial"),
        "biotage_selekt": ("selekt_load_vial", "selekt_samplet", "fraction_tube"),
        "cem_libertyblue": ("lb_reaction_vessel", "lb_reagent_bottle"),
        "cytiva_oligosynt": (
            "oligo_column_1_2ml",
            "oligo_column_6_3ml",
            "oligo_column_24ml",
            "oligo_reagent_bottle",
        ),
    }
)

SYNTHESIS_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The synthesis instrument position already holds a carrier; unload it first.",
    "CarrierMissing": "The synthesis instrument position is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not a declared position on this synthesis instrument.",
    "WrongFormat": "The carrier format is not accepted by this synthesis instrument slot.",
    "DeviceBusy": "The synthesis instrument is running and locks vessel handling and job starts.",
    "DeviceFaulted": "The synthesis instrument is faulted and must be recovered before starting a new job.",
    "NoActiveJob": "The synthesis instrument has no active job to cancel.",
    "NotFaulted": "The synthesis instrument is not faulted.",
    "InvalidParameter": "An argument or setting is outside the synthesis instrument specification.",
    "CommandRejected": "The synthesis operation is not permitted in the current state.",
}


class SynthesisFamilyAdapterError(DeviceFault):
    """Declared Phase 3D synthesis adapter refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        resolved = error_id if error_id in SYNTHESIS_DECLARED_ERRORS else "CommandRejected"
        super().__init__(resolved, message, fix or SYNTHESIS_DECLARED_ERRORS[resolved])


def synthesis_carrier_format(format_name: str) -> CarrierFormat:
    """Resolve a synthesis single-well ``CarrierFormat`` by name."""
    name = _check_nonempty_str(format_name, name="format_name")
    if name in SYNTHESIS_CARRIER_FORMATS:
        return SYNTHESIS_CARRIER_FORMATS[name]
    if name in CARRIER_FORMATS:
        return CARRIER_FORMATS[name]
    raise ValueError(f"Unknown synthesis carrier format {name!r}")


def load_synthesis_asset_entry(asset_id: str) -> dict[str, Any]:
    """Load an immutable copy of a synthesis instrument entry from ``synthesis_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    if key not in SYNTHESIS_FAMILY_ASSETS:
        raise ValueError(
            f"Unknown Phase 3D synthesis asset {key!r}; expected one of {', '.join(SYNTHESIS_FAMILY_ASSETS)}"
        )
    with (ROOT / "synthesis_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Asset {key!r} missing from synthesis_assets.toml")
    return deepcopy(instruments[key])


def make_synthesis_carrier(
    carrier_id: str,
    format_name: str,
    *,
    volume_ul: float = 0.0,
    components: Mapping[str, Any] | None = None,
    solvent: Mapping[str, float] | None = None,
    temperature_c: float | None = None,
    label: str = "",
    seal: str | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Construct a single-well synthesis ``Carrier`` with optional reagents, solvent label, and temperature."""
    cid = _check_nonempty_str(carrier_id, name="carrier_id")
    fmt = synthesis_carrier_format(format_name)
    if not fmt.is_single_well:
        raise ValueError(f"Phase 3D synthesis carriers must be single-well, got {fmt.name!r}")
    if isinstance(volume_ul, bool) or not isinstance(volume_ul, (int, float)) or not isfinite(volume_ul) or volume_ul < 0.0:
        raise ValueError(f"volume_ul must be a finite nonnegative number, got {volume_ul!r}")
    if volume_ul > fmt.well_capacity_ul + 1e-9:
        raise ValueError(f"volume_ul={volume_ul} exceeds {fmt.name} capacity {fmt.well_capacity_ul} uL")
    for sname in solvent or {}:
        if sname not in SYNTH_SOLVENTS:
            raise ValueError(f"Unknown synthesis solvent {sname!r}; expected one of {', '.join(SYNTH_SOLVENTS)}")
    if temperature_c is not None and (
        isinstance(temperature_c, bool) or not isinstance(temperature_c, (int, float)) or not isfinite(temperature_c)
    ):
        raise ValueError(f"temperature_c must be a finite number or None, got {temperature_c!r}")

    meta_pub = dict(public_meta) if public_meta is not None else {}
    if solvent:
        meta_pub["solvent"] = {k: float(v) for k, v in solvent.items()}
    meta_hid = dict(hidden_meta) if hidden_meta is not None else {}
    if temperature_c is not None:
        meta_hid["reaction_temperature_c"] = float(temperature_c)
    carrier = Carrier.from_format(
        cid,
        fmt,
        seal=seal,
        label=label,
        public_meta=meta_pub or None,
        hidden_meta=meta_hid or None,
    )
    comp_map = ss.components(dict(components)) if components else ss.EMPTY
    if volume_ul > 0.0 or comp_map:
        carrier.plate.wells["A1"] = Well(float(volume_ul), 0.0, components=comp_map)
    return carrier


def synthesis_carrier_temperature_c(carrier: Carrier, *, default: float | None = None) -> float | None:
    """Read evaluator-side synthesis liquid temperature stored on ``carrier.hidden_meta``."""
    raw = carrier.hidden_meta.get("reaction_temperature_c")
    if raw is not None:
        return float(raw)
    w = carrier.plate.wells.get("A1")
    if w is not None and w.temperature_c is not None:
        return float(w.temperature_c)
    return default


# ------------------------------------------------------------------ ReactionClock ProcessHook


def _resolve_clock(clock_or_world: UnifiedLabClock | Any) -> UnifiedLabClock:
    if isinstance(clock_or_world, UnifiedLabClock):
        return clock_or_world
    candidate = getattr(clock_or_world, "clock", None)
    if isinstance(candidate, UnifiedLabClock):
        return candidate
    raise TypeError(
        f"Expected UnifiedLabClock or LabWorld exposing .clock, got {type(clock_or_world).__name__}"
    )


def synthesis_reaction_condition_active(conditions: Conditions) -> bool:
    """Match legacy ``ReactionClock`` active predicate: only pieces with temperature_c set act."""
    return conditions.temperature_c is not None


def is_synthesis_reaction_well(well: Well, _plate: Any = None) -> bool:
    """Strict component isolation predicate: active only for liquid wells holding ``compound_A`` or ``product_AB``."""
    if not isinstance(well, Well):
        return False
    if well.volume_ul <= 0.0:
        return False
    return well.amount(SYNTH_A) > 0.0 or well.amount(SYNTH_AB) > 0.0


def _make_synthesis_reaction_apply(world: LabWorld | None = None):
    def _apply_synthesis_bench_reaction(
        well: Well,
        pieces: tuple[HookPiece, ...],
        ctx: HookContext,
    ) -> HookResult | None:
        """Apply ``SynthesisCell.expose`` cooling and homogeneous reaction kinetics across active pieces."""
        if not pieces or not is_synthesis_reaction_well(well):
            return None

        before_a = float(well.amount(SYNTH_A))
        before_ab = float(well.amount(SYNTH_AB))
        before_s = float(well.amount(SYNTH_S))
        current = well

        carrier: Carrier | None = None
        if world is not None and world.has_carrier(ctx.plate_id):
            carrier = world.get_carrier(ctx.plate_id)
            temperature = carrier.hidden_meta.get("reaction_temperature_c")
            if temperature is not None:
                temperature = float(temperature)
        else:
            temperature = well.temperature_c

        for piece in pieces:
            if piece.duration_s <= 0.0 or piece.conditions.temperature_c is None:
                continue
            surroundings_c = float(piece.conditions.temperature_c)
            start = surroundings_c if temperature is None else float(temperature)
            n_steps = 1 if start == surroundings_c else max(1, ceil(piece.duration_s / 60.0))
            h = piece.duration_s / n_steps
            temp = start
            for _ in range(n_steps):
                after = surroundings_c + (temp - surroundings_c) * exp(-h / SYNTH_BENCH_TAU_S)
                current = synth_react(current, h, (temp + after) / 2.0)
                temp = after
            if abs(temp - surroundings_c) < 1e-6:
                temp = surroundings_c
            temperature = temp

        if carrier is not None and temperature is not None:
            carrier._hidden_meta["reaction_temperature_c"] = float(temperature)
        elif temperature is not None and current.temperature_c != temperature:
            current = replace(current, temperature_c=temperature)

        da = float(current.amount(SYNTH_A)) - before_a
        dab = float(current.amount(SYNTH_AB)) - before_ab
        ds = float(current.amount(SYNTH_S)) - before_s
        if current == well and da == 0.0 and dab == 0.0 and ds == 0.0:
            return None

        ledger_deltas: dict[str, float] = {}
        if da != 0.0:
            ledger_deltas[LEDGER_A_DELTA_NMOL] = da
        if dab != 0.0:
            ledger_deltas[LEDGER_AB_DELTA_NMOL] = dab
        if ds != 0.0:
            ledger_deltas[LEDGER_S_DELTA_NMOL] = ds
        return HookResult(well=current, ledger=ledger_deltas)

    return _apply_synthesis_bench_reaction


def build_synthesis_reaction_hook(
    *,
    world: LabWorld | None = None,
    hook_id: str = SYNTHESIS_REACTION_HOOK_ID,
    priority: int = 0,
) -> ProcessHook:
    """Build the ``UnifiedLabClock`` ``ProcessHook`` implementing ``ReactionClock`` bench cooling and reaction."""
    return ProcessHook(
        hook_id=hook_id,
        stage=SYNTHESIS_REACTION_STAGE,
        step_s=SYNTHESIS_REACTION_STEP_S,
        apply=_make_synthesis_reaction_apply(world=world),
        priority=priority,
        reads=SYNTHESIS_REACTION_READ_FIELDS,
        writes=SYNTHESIS_REACTION_WRITE_FIELDS,
        components=SYNTHESIS_REACTION_COMPONENTS,
        condition_filter=synthesis_reaction_condition_active,
        well_filter=is_synthesis_reaction_well,
        description=(
            "Phase 3D ReactionClock ProcessHook: first-order bench cooling (BENCH_TAU_S=900 s) "
            "and homogeneous kinetics via synthesis.constants.react on liquid compound_A/product_AB wells"
        ),
    )


def register_synthesis_reaction_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = SYNTHESIS_REACTION_HOOK_ID,
    priority: int = 0,
    exist_ok: bool = True,
) -> ProcessHook:
    """Register the ``ReactionClock`` ``ProcessHook`` on a ``UnifiedLabClock`` or ``LabWorld``."""
    clock = _resolve_clock(clock_or_world)
    if exist_ok:
        for existing in clock.hooks():
            if existing.hook_id == hook_id:
                return existing
    world_ref = clock_or_world if isinstance(clock_or_world, LabWorld) else None
    hook = build_synthesis_reaction_hook(world=world_ref, hook_id=hook_id, priority=priority)
    return clock.register_hook(hook, exist_ok=exist_ok)


# ------------------------------------------------------------------ unified product transfer helpers


def _assert_synthesis_carrier_unlocked(world: LabWorld, carrier_id: str) -> None:
    loc = world.carrier_location(carrier_id)
    host_id = loc[0]
    if world.has_device(host_id):
        dev = world.get_device(host_id)
        if getattr(dev, "state", "idle") == "running":
            raise SynthesisFamilyAdapterError(
                "DeviceBusy",
                f"Synthesis carrier {carrier_id!r} is seated on running device {host_id!r}",
                "wait for or cancel the active synthesis job before transferring",
            )


def aliquot_synthesis_product(
    world: LabWorld,
    source_carrier_id: str,
    volume_ul: float,
    target_format: str | CarrierFormat,
    target_slot: SlotKey | str,
    target_slot_id: str | None = None,
    *,
    target_id: str | None = None,
    target_well: str | None = None,
    label: str = "",
    seal: str | None = None,
    instrument: str = "pipette",
    duration_s: float = 0.0,
    params: Mapping[str, Any] | None = None,
) -> TransactionReceipt:
    """Aliquot from a synthesis carrier into a new destination carrier via ``LabWorld.aliquot``."""
    if not isinstance(world, LabWorld):
        raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
    src_id = _check_nonempty_str(source_carrier_id, name="source_carrier_id")
    if not world.has_carrier(src_id):
        raise SynthesisFamilyAdapterError(
            "CarrierMissing",
            f"Synthesis carrier {src_id!r} is not registered in world {world.world_id!r}",
            "register or produce the synthesis carrier first",
        )
    src_carrier = world.get_carrier(src_id)
    if not src_carrier.format_spec.is_single_well or src_carrier.format_spec.single_well_name is None:
        raise SynthesisFamilyAdapterError(
            "WrongFormat",
            f"Source carrier {src_id!r} ({src_carrier.format}) is not a single-well synthesis carrier",
            "pass a single-well synthesis carrier ID",
        )
    _assert_synthesis_carrier_unlocked(world, src_id)

    resolved_fmt: str | CarrierFormat = target_format
    if isinstance(target_format, str):
        if target_format in SYNTHESIS_CARRIER_FORMATS:
            resolved_fmt = synthesis_carrier_format(target_format)
        elif target_format in ANALYTICAL_CARRIER_FORMATS:
            resolved_fmt = analytical_carrier_format(target_format)

    tx_params = dict(params) if params is not None else {}
    tx_params.setdefault("origin_role", "synthesis_product")
    src_solvent = src_carrier.public_meta.get("solvent")
    pub_meta = {"solvent": deepcopy(src_solvent)} if isinstance(src_solvent, Mapping) and src_solvent else None

    return world.aliquot(
        src_id,
        src_carrier.format_spec.single_well_name,
        volume_ul,
        resolved_fmt,
        target_slot,
        target_slot_id,
        target_id=target_id,
        target_well=target_well,
        label=label,
        seal=seal,
        public_meta=pub_meta,
        instrument=instrument,
        duration_s=duration_s,
        params=tx_params,
    )


def transfer_synthesis_product(
    world: LabWorld,
    source_carrier_id: str,
    dst_carrier_id: str,
    dst_well: str,
    volume_ul: float,
    *,
    instrument: str = "pipette",
    duration_s: float = 0.0,
    label: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> TransactionReceipt:
    """Transfer liquid from a synthesis carrier into any existing ``LabWorld`` carrier via ``LabWorld.transfer_liquid``."""
    if not isinstance(world, LabWorld):
        raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
    src_id = _check_nonempty_str(source_carrier_id, name="source_carrier_id")
    dst_id = _check_nonempty_str(dst_carrier_id, name="dst_carrier_id")
    well_id = _check_nonempty_str(dst_well, name="dst_well")
    if not world.has_carrier(src_id):
        raise SynthesisFamilyAdapterError(
            "CarrierMissing",
            f"Synthesis carrier {src_id!r} is not registered in world {world.world_id!r}",
            "register or produce the synthesis carrier first",
        )
    src_carrier = world.get_carrier(src_id)
    if not src_carrier.format_spec.is_single_well or src_carrier.format_spec.single_well_name is None:
        raise SynthesisFamilyAdapterError(
            "WrongFormat",
            f"Source carrier {src_id!r} ({src_carrier.format}) is not a single-well synthesis carrier",
            "pass a single-well synthesis carrier ID",
        )
    _assert_synthesis_carrier_unlocked(world, src_id)
    if world.has_carrier(dst_id):
        _assert_synthesis_carrier_unlocked(world, dst_id)

    tx_params = dict(params) if params is not None else {}
    tx_params.setdefault("origin_role", "synthesis_product")
    return world.transfer_liquid(
        src_id,
        src_carrier.format_spec.single_well_name,
        dst_id,
        well_id,
        volume_ul,
        instrument=instrument,
        duration_s=duration_s,
        label=label,
        params=tx_params,
    )


# ------------------------------------------------------------------ live carrier-backed SynthesisCell bridge


class _CarrierBackedContainer:
    """Live proxy presenting a ``LabWorld`` single-well ``Carrier`` as a ``synthesis.runtime.Container``."""

    def __init__(self, world: LabWorld, carrier_id: str, ambient_c: float) -> None:
        self._world = world
        self._carrier_id = carrier_id
        self._ambient_c = float(ambient_c)

    @property
    def id(self) -> str:
        return self._carrier_id

    @property
    def format(self) -> str:
        return self._world.get_carrier(self._carrier_id).format

    @property
    def plate(self) -> Plate:
        return self._world.get_carrier(self._carrier_id).plate

    @property
    def label(self) -> str:
        return self._world.get_carrier(self._carrier_id).label

    @property
    def location(self) -> tuple[str, str | None]:
        return self._world.carrier_location(self._carrier_id)

    @location.setter
    def location(self, _value: tuple[str, str | None]) -> None:
        # Location is owned solely by LabWorld / WorldSlotIndex.
        return

    @property
    def well(self) -> Well:
        plate = self.plate
        return plate.wells.get("A1", Well(0.0, 0.0))

    @well.setter
    def well(self, value: Well) -> None:
        plate = self.plate
        if plate.id in self._world.clock.tracked():
            with self._world.clock.settled(plate, ("A1",)):
                plate.wells["A1"] = value
        else:
            plate.wells["A1"] = value

    @property
    def temperature_c(self) -> float | None:
        carrier = self._world.get_carrier(self._carrier_id)
        t = carrier._hidden_meta.get("reaction_temperature_c")
        return self._ambient_c if t is None else float(t)

    @temperature_c.setter
    def temperature_c(self, value: float | None) -> None:
        carrier = self._world.get_carrier(self._carrier_id)
        if value is None:
            carrier._hidden_meta.pop("reaction_temperature_c", None)
        else:
            carrier._hidden_meta["reaction_temperature_c"] = float(value)

    @property
    def solvent(self) -> dict[str, float]:
        carrier = self._world.get_carrier(self._carrier_id)
        raw = carrier._public_meta.get("solvent")
        if isinstance(raw, Mapping):
            return {str(k): float(v) for k, v in raw.items()}
        return {}

    @solvent.setter
    def solvent(self, value: Mapping[str, float]) -> None:
        carrier = self._world.get_carrier(self._carrier_id)
        carrier._public_meta["solvent"] = {str(k): float(v) for k, v in dict(value or {}).items()}

    def public(self) -> dict[str, Any]:
        return {
            "container_id": self.id,
            "format": self.format,
            "label": self.label,
            "volume_ml": round(self.well.volume_ul / 1000.0, 4),
            "solvent": dict(self.solvent),
            "sealed": self.plate.seal != "none",
        }


class _ContainerProxyMap(Mapping[str, _CarrierBackedContainer]):
    """Read-through mapping exposing every registered ``LabWorld`` single-well carrier to legacy synthesis stations."""

    def __init__(self, world: LabWorld, ambient_c: float) -> None:
        self._world = world
        self._ambient_c = float(ambient_c)

    def __getitem__(self, key: str) -> _CarrierBackedContainer:
        if not self._world.has_carrier(key):
            raise KeyError(key)
        return _CarrierBackedContainer(self._world, key, self._ambient_c)

    def __iter__(self):
        return iter(self._world.carrier_ids())

    def __len__(self) -> int:
        return len(self._world.carrier_ids())

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and self._world.has_carrier(key)


class _WorldSynthesisCellBridge:
    """Minimal ``SynthesisCell`` facade delegating all carriers, clock, and lineage directly to ``LabWorld``."""

    def __init__(
        self,
        adapter: "WorldSynthesisDeviceAdapter",
        *,
        seed: int = 0,
        ambient_c: float = SYNTH_AMBIENT_C,
        official_ops: bool = False,
    ) -> None:
        self._adapter = adapter
        self.seed = int(seed)
        self.ambient_c = float(ambient_c)
        self.official_ops = bool(official_ops)
        self.ledger: dict[str, Any] = {
            "waste": {},
            "system": {},
            "cartridge": {},
            "exported": {},
            "supplied": {},
            "diluent_ul": 0.0,
        }
        self._counter = 0
        self.stations: dict[str, Any] = {}

    @property
    def world(self) -> LabWorld:
        return self._adapter._require_world()

    @property
    def time_s(self) -> float:
        return float(self.world.time_s) if self._adapter.attached else 0.0

    @property
    def lineage(self) -> Any:
        return self.world.lineage if self._adapter.attached else None

    @property
    def containers(self) -> Mapping[str, _CarrierBackedContainer]:
        return _ContainerProxyMap(self.world, self.ambient_c)

    def sync(self) -> None:
        if self._adapter.attached:
            self.world.clock.advance_to(self.world.time_s)

    def _touch(self, *container_ids: str) -> None:
        if not self._adapter.attached:
            return
        w = self.world
        for cid in container_ids:
            if w.has_carrier(cid):
                plate = w.get_carrier(cid).plate
                if plate.id in w.clock.tracked():
                    with w.clock.settled(plate, ("A1",)):
                        pass

    def book(self, account: str, components: Mapping[str, Any], liquid_ul: float = 0.0) -> None:
        bucket = self.ledger[account]
        for name, item in components.items():
            amount = item.amount if hasattr(item, "amount") else item
            if amount:
                bucket[name] = bucket.get(name, 0.0) + float(amount)
        if liquid_ul:
            bucket["liquid_ul"] = bucket.get("liquid_ul", 0.0) + float(liquid_ul)

    def lineage_sample(self, log: Any, container_id: str, well: Well, time_s: float) -> str:
        label = _lineage_label(self.world.get_carrier(container_id).label)
        return lin.held(
            log,
            container_id,
            "A1",
            well,
            time_s=time_s,
            origin="stock",
            label=label,
            instrument="bench",
        )

    def new_container(
        self,
        fmt: str,
        components: Mapping[str, Any] | None = None,
        *,
        volume_ul: float = 0.0,
        label: str = "",
        solvent: Mapping[str, float] | None = None,
        seal: str | None = None,
        temperature_c: float | None = None,
        container_id: str | None = None,
    ) -> str:
        """Create a new synthesis carrier ID (registered into ``LabWorld`` when seated via ``place_new``)."""
        self._counter += 1
        cid = container_id or f"{self._adapter.device_id}:{fmt}-{self._counter}"
        while self.world.has_carrier(cid):
            self._counter += 1
            cid = f"{self._adapter.device_id}:{fmt}-{self._counter}"
        carrier = make_synthesis_carrier(
            cid,
            fmt,
            volume_ul=volume_ul,
            components=components,
            solvent=solvent,
            temperature_c=self.ambient_c if temperature_c is None else temperature_c,
            label=label,
            seal=seal,
        )
        self._adapter._staged_new_carriers[cid] = carrier
        return cid

    def place_new(self, device_id: str, position: Any, container_id: str) -> None:
        """Register a station-created output carrier directly onto ``LabWorld`` at ``(device_id, str(position))``."""
        slot_id = str(position)
        carrier = self._adapter._staged_new_carriers.pop(container_id)
        # Allow seating station-produced outputs (collection tubes / fraction tubes) during settlement.
        self._adapter._allow_internal_place = True
        try:
            self.world.register_carrier(carrier, (self._adapter.device_id, slot_id))
        finally:
            self._adapter._allow_internal_place = False
        self._adapter._station.tray[position] = container_id


# ------------------------------------------------------------------ slot & capability mapping


def _slot_key_maps(station_cls: type) -> tuple[tuple[str, ...], dict[str, Any], dict[Any, str]]:
    slot_ids: list[str] = []
    to_legacy: dict[str, Any] = {}
    from_legacy: dict[Any, str] = {}
    for pos in station_cls.POSITIONS:
        sid = str(pos)
        slot_ids.append(sid)
        to_legacy[sid] = pos
        from_legacy[pos] = sid
    return tuple(slot_ids), to_legacy, from_legacy


def _slot_accepted_formats(asset_id: str, slot_id: str) -> tuple[str, ...]:
    if asset_id == "radleys_mya4":
        return MYA4_SUPPORTED_FORMATS
    if asset_id == "antonpaar_monowave400":
        return ("g10_vial", "g30_vial")
    if asset_id == "syrris_asiadiscovery":
        if slot_id in ("reservoir_a", "reservoir_b"):
            return ("asia_reservoir",)
        if slot_id in ("loop_a", "loop_b"):
            return ("asia_sample_vial",)
        return ("asia_collection_tube",)
    if asset_id == "biotage_selekt":
        if slot_id == "sample":
            return ("selekt_load_vial", "selekt_samplet")
        return ("fraction_tube",)
    if asset_id == "cem_libertyblue":
        if slot_id == "reaction_vessel":
            return ("lb_reaction_vessel",)
        return ("lb_reagent_bottle",)
    if asset_id == "cytiva_oligosynt":
        if slot_id == "column":
            return ("oligo_column_1_2ml", "oligo_column_6_3ml", "oligo_column_24ml")
        return ("oligo_reagent_bottle",)
    return SYNTHESIS_ASSET_FORMATS[asset_id]


# ------------------------------------------------------------------ main Phase 3D adapter


@dataclass
class _ActiveSynthesisJob:
    world_job_id: str
    inner_job_id: str
    command: str
    started_s: float
    deadline_s: float
    deadline_us: int


class WorldSynthesisDeviceAdapter:
    """Unified ``LabWorld`` full-behavior adapter for any of the 6 Phase 3D synthesis instruments.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, and ``EventDrivenDevice``.
    Connects ``ReactionClock`` into ``UnifiedLabClock`` via ``ProcessHook``, delegates job
    physics to the legacy synthesis station classes over live ``LabWorld`` carriers, and
    replaces ``to_analytical`` with unified ``LabWorld.aliquot`` / ``LabWorld.transfer_liquid``.
    """

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = SYNTH_AMBIENT_C,
        faults: Mapping[int, str] | None = None,
        official_ops: bool = False,
        register_reaction_hook: bool = True,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if self._asset_id not in SYNTHESIS_FAMILY_ASSETS:
            raise ValueError(
                f"Unknown Phase 3D synthesis asset {self._asset_id!r}; expected one of {', '.join(SYNTHESIS_FAMILY_ASSETS)}"
            )
        self._device_id = _check_nonempty_str(device_id or self._asset_id, name="device_id")
        self._asset_meta = load_synthesis_asset_entry(self._asset_id)
        view_meta = self._asset_meta.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", ""))
        self._label: str = str(self._asset_meta.get("label", self._asset_id))
        self._ambient_c = float(ambient_c)
        self._official_ops = bool(official_ops)
        self._register_reaction_hook = bool(register_reaction_hook)

        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        self._bridge = _WorldSynthesisCellBridge(
            self,
            seed=seed,
            ambient_c=self._ambient_c,
            official_ops=self._official_ops,
        )
        station_cls = sd.STATIONS[self._asset_id]
        kw = (
            {"official_ops": self._official_ops}
            if (station_cls.OFFICIAL_OPS_COMMANDS or station_cls.OFFICIAL_OPS_IMMEDIATE or station_cls.OFFICIAL_OPS_SETTINGS)
            else {}
        )
        self._station = station_cls(self._bridge, self._device_id, faults=dict(faults) if faults else None, **kw)
        self._bridge.stations[self._device_id] = self._station

        self._slot_ids, self._to_legacy_pos, self._from_legacy_pos = _slot_key_maps(station_cls)
        self._accepted_formats: tuple[str, ...] = SYNTHESIS_ASSET_FORMATS[self._asset_id]
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=_slot_accepted_formats(self._asset_id, slot_id),
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"{self._label} position {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._positions_view: Mapping[str, str | None] = MappingProxyType(self._positions)
        self._staged_new_carriers: dict[str, Carrier] = {}
        self._allow_internal_place: bool = False

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._active_job: _ActiveSynthesisJob | None = None
        self._job_counter: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._truth_jobs: dict[str, dict[str, Any]] = {}

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        asset_id: str,
        device_id: str | None = None,
        **kwargs: Any,
    ) -> "WorldSynthesisDeviceAdapter":
        return cls(asset_id, device_id=device_id, world=world, **kwargs)

    @classmethod
    def from_empty_mya4(
        cls,
        empty_adapter: WorldMya4Adapter,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = SYNTH_AMBIENT_C,
        faults: Mapping[int, str] | None = None,
        official_ops: bool = False,
    ) -> "WorldSynthesisDeviceAdapter":
        """Create a full-behavior ``radleys_mya4`` adapter aligned with an empty-custody ``WorldMya4Adapter``."""
        if not isinstance(empty_adapter, WorldMya4Adapter):
            raise TypeError(f"Expected WorldMya4Adapter, got {type(empty_adapter).__name__}")
        return cls(
            MYA4_ASSET_ID,
            device_id=device_id or f"{empty_adapter.device_id}_synthesis",
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            faults=faults,
            official_ops=official_ops,
        )

    def _slot_condition_provider(self, slot_id: str) -> Conditions:
        """Report ``Conditions()`` while a job controls this vessel (no bench double-reaction), else ambient."""
        legacy_pos = self._to_legacy_pos[slot_id]
        cond = self._station.container_conditions(legacy_pos)
        if cond is not None:
            return cond
        return Conditions(temperature_c=self._ambient_c)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this synthesis adapter on ``world`` and register the ``ReactionClock`` ``ProcessHook``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SynthesisFamilyAdapterError(
                "CommandRejected",
                f"Synthesis adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldSynthesisDeviceAdapter per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SynthesisFamilyAdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, slot_id) for slot_id in self._slot_ids)
        else:
            slot_keys = world.register_device(
                self._device_id,
                self,
                conditions=lambda slot_id: self._slot_condition_provider(slot_id),
            )
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = float(world.time_s)
        if self._register_reaction_hook:
            register_synthesis_reaction_hook(world, exist_ok=True)
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise SynthesisFamilyAdapterError(
                "CommandRejected",
                f"Synthesis adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) first",
            )
        return self._world

    def _sync_tray_from_world(self) -> None:
        world = self._require_world()
        self._station.tray.clear()
        for slot_id in self._slot_ids:
            cid = world.occupant((self._device_id, slot_id))
            self._positions[slot_id] = cid
            if cid is not None:
                self._station.tray[self._to_legacy_pos[slot_id]] = cid

    def _notify_all_slot_conditions(self) -> None:
        if not self.attached or self._world is None:
            return
        for slot_id in self._slot_ids:
            if self._world.occupant((self._device_id, slot_id)) is not None:
                self._world.notify_condition_change((self._device_id, slot_id))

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
    def catalog_id(self) -> str:
        return self._catalog_id

    @property
    def label(self) -> str:
        return self._label

    @property
    def state(self) -> DeviceState:
        if self._allow_internal_place:
            return "idle"
        return self._station.state

    @property
    def world(self) -> LabWorld | None:
        return self._world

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
        return self._positions_view

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def carrier_at(self, position: str) -> str | None:
        self._require_slot_capability(position)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, position))
        return self._positions[position]

    def occupied_positions(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def start_command_name(self) -> str:
        return next(iter(self._station.COMMANDS))

    # ------------------------------------------------------------------ carrier custody & product transfers

    def register_vessel(
        self,
        vessel_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        format_name: str | None = None,
        volume_ul: float = 0.0,
        components: Mapping[str, Any] | None = None,
        solvent: Mapping[str, float] | None = None,
        temperature_c: float | None = None,
        label: str = "",
        seal: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register a single-well synthesis ``Carrier`` in the attached ``LabWorld``."""
        world = self._require_world()
        resolved_fmt = format_name or self._accepted_formats[0]
        carrier = make_synthesis_carrier(
            vessel_id,
            resolved_fmt,
            volume_ul=volume_ul,
            components=components,
            solvent=solvent,
            temperature_c=self._ambient_c if temperature_c is None else temperature_c,
            label=label,
            seal=seal,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_vessel(
        self,
        carrier_id: str,
        position: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        return world.move_carrier(
            cid,
            (self._device_id, str(position)),
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_vessel(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        world = self._require_world()
        pos = str(position)
        source_key: SlotKey = (self._device_id, pos)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            raise SynthesisFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{pos} is empty",
                "specify an occupied synthesis position",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    def _resolve_source_carrier_id(self, source_carrier_or_slot: str) -> str:
        world = self._require_world()
        token = _check_nonempty_str(str(source_carrier_or_slot), name="source_carrier_or_slot")
        if token in self._capabilities:
            seated = self.carrier_at(token)
            if seated is not None:
                return seated
        if world.has_carrier(token):
            return token
        raise SynthesisFamilyAdapterError(
            "CarrierMissing",
            f"No synthesis carrier found for slot or ID {token!r} on {self._device_id}",
            "pass an occupied slot ID or registered synthesis carrier ID",
        )

    def aliquot_product(
        self,
        source_carrier_or_slot: str,
        volume_ul: float,
        target_format: str | CarrierFormat,
        target_slot: SlotKey | str,
        target_slot_id: str | None = None,
        *,
        target_id: str | None = None,
        target_well: str | None = None,
        label: str = "",
        seal: str | None = None,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Aliquot reaction product via ``LabWorld.aliquot`` (replaces legacy ``to_analytical``)."""
        world = self._require_world()
        src_id = self._resolve_source_carrier_id(source_carrier_or_slot)
        return aliquot_synthesis_product(
            world,
            src_id,
            volume_ul,
            target_format,
            target_slot,
            target_slot_id,
            target_id=target_id,
            target_well=target_well,
            label=label,
            seal=seal,
            instrument=instrument,
            duration_s=duration_s,
            params=params,
        )

    def transfer_product(
        self,
        source_carrier_or_slot: str,
        dst_carrier_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Transfer reaction product via ``LabWorld.transfer_liquid`` to any ``LabWorld`` carrier."""
        world = self._require_world()
        src_id = self._resolve_source_carrier_id(source_carrier_or_slot)
        return transfer_synthesis_product(
            world,
            src_id,
            dst_carrier_id,
            dst_well,
            volume_ul,
            instrument=instrument,
            duration_s=duration_s,
            label=label,
            params=params,
        )

    # ------------------------------------------------------------------ job execution & EventDrivenDevice

    def set_parameters(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and store synthesis method settings."""
        if self._active_job is not None or self.state == "running":
            raise SynthesisFamilyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot change settings",
                "wait for or cancel the active job first",
            )
        try:
            resolved = self._station.resolve_settings(dict(settings))
        except dc.ValidationError as exc:
            raise SynthesisFamilyAdapterError("InvalidParameter", str(exc)) from None
        self._station.settings = resolved
        return _copy_plain_public_value(
            {"device_id": self._device_id, "settings": deepcopy(resolved)},
            path=f"synthesis.{self._device_id}.set_parameters",
        )

    def start_job(
        self,
        command: str | None = None,
        arguments: Mapping[str, Any] | None = None,
        *,
        settings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a synthesis station job and schedule completion on ``LabWorld``'s deadline scheduler."""
        world = self._require_world()
        if self._active_job is not None or self.state == "running":
            raise SynthesisFamilyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is already running a job",
                "wait for or cancel the active job first",
            )
        if self.state == "faulted":
            raise SynthesisFamilyAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted",
                "call recover() before starting another job",
            )

        cmd = command or self.start_command_name()
        args = deepcopy(dict(arguments or {}))
        self._sync_tray_from_world()

        try:
            merged_settings = dict(self._station.settings)
            if settings:
                merged_settings.update(dict(settings))
            resolved_settings = self._station.resolve_settings(merged_settings)
            inner_job_id = self._station.start(cmd, args, resolved_settings)
        except dc.ValidationError as exc:
            raise SynthesisFamilyAdapterError("InvalidParameter", str(exc)) from None
        except (pc.StationError, dc.DefinedExecutionError, DeviceFault) as exc:
            err_id = getattr(exc, "error_id", None) or (exc.payload().get("error_id") if hasattr(exc, "payload") else "CommandRejected")
            raise SynthesisFamilyAdapterError(str(err_id), str(exc)) from None

        raw = self._station.jobs[inner_job_id]
        started_s = float(raw["started_s"])
        expected_finish_s = float(raw["expected_finish_s"])
        deadline_us = max(world.time_us, seconds_to_us(expected_finish_s))

        self._job_counter += 1
        world_job_id = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}:job-{self._job_counter}"
        ctx = _ActiveSynthesisJob(
            world_job_id=world_job_id,
            inner_job_id=inner_job_id,
            command=cmd,
            started_s=started_s,
            deadline_s=expected_finish_s,
            deadline_us=deadline_us,
        )
        public_meta = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "command": cmd,
            "started_s": started_s,
            "expected_finish_s": expected_finish_s,
        }
        self._active_job = ctx
        self._last_step_s = max(self._last_step_s, started_s)
        self._notify_all_slot_conditions()
        try:
            world.admit_job(
                world_job_id,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata=public_meta,
            )
        except BaseException:
            self._active_job = None
            self._notify_all_slot_conditions()
            raise

        receipt = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "command": cmd,
            "job_id": world_job_id,
            "status": "running",
            "started_s": started_s,
            "expected_finish_s": expected_finish_s,
        }
        self._public_jobs[world_job_id] = deepcopy(receipt)
        return _copy_plain_public_value(receipt, path=f"synthesis.{self._device_id}.start_job")

    def _on_job_settle(self, job: DeadlineJob, target_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.world_job_id != job.job_id:
            return SettlementOutcome(status="completed")
        target_s = us_to_seconds(target_us)
        self._sync_tray_from_world()
        while True:
            ev = self._station.next_event(0.0, target_s)
            if ev is None or ev > target_s + 1e-9:
                break
            self._station.on_event(ev)

        raw_job = deepcopy(self._station.jobs[ctx.inner_job_id])
        raw_job["job_id"] = ctx.world_job_id
        raw_job["device_id"] = self._device_id
        raw_job["asset_id"] = self._asset_id
        truth_rec = deepcopy(self._station.hidden())

        self._public_jobs[ctx.world_job_id] = _copy_plain_public_value(
            raw_job, path=f"synthesis.{self._device_id}.job.{ctx.world_job_id}"
        )
        self._truth_jobs[ctx.world_job_id] = truth_rec
        self._active_job = None
        self._last_step_s = max(self._last_step_s, target_s)
        self._notify_all_slot_conditions()

        status = str(raw_job.get("status", "completed"))
        if status == "failed":
            return SettlementOutcome(
                status="failed",
                result=deepcopy(self._public_jobs[ctx.world_job_id]),
            )
        return SettlementOutcome(
            status="completed",
            result=deepcopy(self._public_jobs[ctx.world_job_id]),
        )

    def cancel_job(self, job_id: str | None = None) -> dict[str, Any]:
        """Cancel the active synthesis job cleanly via ``LabWorld.cancel_job``."""
        world = self._require_world()
        ctx = self._active_job
        if ctx is None:
            raise SynthesisFamilyAdapterError("NoActiveJob", f"{self._device_id} has no running job")
        if job_id is not None and job_id != ctx.world_job_id:
            raise SynthesisFamilyAdapterError(
                "InvalidParameter",
                f"Active job is {ctx.world_job_id!r}, not {job_id!r}",
                "pass the active job_id or omit it",
            )
        self._sync_tray_from_world()
        self._station.cancel()
        raw_job = deepcopy(self._station.jobs[ctx.inner_job_id])
        raw_job["job_id"] = ctx.world_job_id
        raw_job["device_id"] = self._device_id
        raw_job["asset_id"] = self._asset_id
        self._public_jobs[ctx.world_job_id] = _copy_plain_public_value(
            raw_job, path=f"synthesis.{self._device_id}.cancel.{ctx.world_job_id}"
        )
        self._truth_jobs[ctx.world_job_id] = deepcopy(self._station.hidden())
        self._active_job = None
        self._notify_all_slot_conditions()
        world.cancel_job(ctx.world_job_id)
        return deepcopy(self._public_jobs[ctx.world_job_id])

    def recover(self) -> dict[str, Any]:
        """Clear a faulted synthesis device back to ``idle``."""
        if self.state != "faulted":
            raise SynthesisFamilyAdapterError("NotFaulted", f"{self._device_id} is not faulted")
        self._station.recover()
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        jid = _check_nonempty_str(job_id, name="job_id")
        if jid not in self._public_jobs:
            raise SynthesisFamilyAdapterError(
                "InvalidParameter",
                f"Unknown synthesis job {jid!r} on {self._device_id}",
                "pass a job_id returned by start_job",
            )
        return deepcopy(self._public_jobs[jid])

    def next_deadline_s(self) -> float | None:
        if self._active_job is None:
            return None
        return self._active_job.deadline_s

    def step_to(self, time_s: float) -> None:
        target_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target_s

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise SynthesisFamilyAdapterError(
                "PositionUnknown",
                f"{self._device_id} ({self._asset_id}) has no position {slot_id!r}",
                "use a declared slot ID from adapter.position_names()",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": "idle" if self._allow_internal_place else self.state}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if self._positions[slot_id] is not None:
            raise SynthesisFamilyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds carrier {self._positions[slot_id]}",
                "unload the current carrier first",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        occupant = self._positions[slot_id]
        if occupant is None:
            raise SynthesisFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied slot",
            )
        if occupant != carrier.carrier_id:
            raise SynthesisFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        else:
            raise SynthesisFamilyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed Carrier or CarrierDescriptor",
                "pass a Carrier or CarrierDescriptor with an accepted synthesis format",
            )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        self._station.tray[self._to_legacy_pos[position]] = descriptor.carrier_id
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        self._require_slot_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise SynthesisFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied slot",
            )
        if self.attached and self._world is not None and self._world.has_carrier(occupant):
            descriptor = CarrierDescriptor.from_carrier(self._world.get_carrier(occupant))
        else:
            fmt = synthesis_carrier_format(_slot_accepted_formats(self._asset_id, position)[0])
            descriptor = CarrierDescriptor(
                carrier_id=occupant,
                format=fmt.name,
                category=fmt.category,
                label="",
                sealed=(fmt.default_seal == "sealed"),
                well_count=fmt.well_count,
                well_capacity_ul=fmt.well_capacity_ul,
                well_area_mm2=fmt.well_area_mm2,  # type: ignore[arg-type]
                well_names=fmt.well_names,
            )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        self._station.tray.pop(self._to_legacy_pos[position], None)
        return occupant

    # ------------------------------------------------------------------ DualView (S2)

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection (never leaks hidden well contents, draws, ledgers, or faults)."""
        is_attached = self.attached
        occupied = self.occupied_positions()
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "catalog_id": self._catalog_id,
            "label": self._label,
            "state": self.state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "occupied_positions": occupied,
            "positions": dict(self._positions),
            "active_job": self._active_job.world_job_id if self._active_job is not None else None,
            "settings": deepcopy(self._station.settings),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"synthesis.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including cell ledger and hidden station draws."""
        return {
            **self.inspect(),
            "hidden_meta": deepcopy(self._hidden_meta),
            "ledger": deepcopy(self._bridge.ledger),
            "job_truths": deepcopy(self._truth_jobs),
            "station_hidden": deepcopy(self._station.hidden()),
        }


def attach_synthesis_device(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float = SYNTH_AMBIENT_C,
    faults: Mapping[int, str] | None = None,
    official_ops: bool = False,
    register_reaction_hook: bool = True,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldSynthesisDeviceAdapter:
    """Create and attach one Phase 3D synthesis adapter to ``world``."""
    return WorldSynthesisDeviceAdapter(
        asset_id,
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        faults=faults,
        official_ops=official_ops,
        register_reaction_hook=register_reaction_hook,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_synthesis_family(
    world: LabWorld,
    *,
    assets: Sequence[str] = SYNTHESIS_FAMILY_ASSETS,
    seed: int = 0,
    ambient_c: float = SYNTH_AMBIENT_C,
    official_ops: bool = False,
    register_reaction_hook: bool = True,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, WorldSynthesisDeviceAdapter]:
    """Attach a group (default: all 6) of Phase 3D synthesis adapters to ``world``."""
    ids = dict(device_ids or {})
    created: dict[str, WorldSynthesisDeviceAdapter] = {}
    for asset_id in assets:
        created[asset_id] = attach_synthesis_device(
            world,
            asset_id,
            device_id=ids.get(asset_id, asset_id),
            seed=seed,
            ambient_c=ambient_c,
            official_ops=official_ops,
            register_reaction_hook=register_reaction_hook,
        )
    return created


__all__ = [
    "LEDGER_AB_DELTA_NMOL",
    "LEDGER_A_DELTA_NMOL",
    "LEDGER_S_DELTA_NMOL",
    "SYNTHESIS_ASSET_FORMATS",
    "SYNTHESIS_CARRIER_FORMATS",
    "SYNTHESIS_DECLARED_ERRORS",
    "SYNTHESIS_FAMILY_ASSETS",
    "SYNTHESIS_REACTION_COMPONENTS",
    "SYNTHESIS_REACTION_HOOK_ID",
    "SYNTHESIS_REACTION_READ_FIELDS",
    "SYNTHESIS_REACTION_STAGE",
    "SYNTHESIS_REACTION_STEP_S",
    "SYNTHESIS_REACTION_WRITE_FIELDS",
    "SynthesisFamilyAdapterError",
    "WorldSynthesisDeviceAdapter",
    "aliquot_synthesis_product",
    "attach_synthesis_device",
    "attach_synthesis_family",
    "build_synthesis_reaction_hook",
    "is_synthesis_reaction_well",
    "load_synthesis_asset_entry",
    "make_synthesis_carrier",
    "register_synthesis_reaction_hook",
    "synthesis_carrier_format",
    "synthesis_carrier_temperature_c",
    "synthesis_reaction_condition_active",
    "transfer_synthesis_product",
]
