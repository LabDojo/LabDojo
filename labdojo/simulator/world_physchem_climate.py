"""Phase 3B opt-in inert solid climate sorption hook for UnifiedLabClock and LabWorld.

Scope of this slice:
1. Registers an explicitly opt-in ``ProcessHook`` on ``UnifiedLabClock`` at the ``reaction``
   stage on ``physchem.runtime.CLOCK_STEP_S`` (3600.0 s), reusing
   ``physchem.thermodynamics.climate_step`` and ``ClimateClock``'s existing active-condition
   predicate without introducing new kinetic constants or touching existing clocks, equations,
   adapters, catalogs, routes, or fingerprints.
2. Strictly limited to the project's inert synthetic excipient ``excipient_M`` and its
   ``sorbed_water`` in dry solid wells (``volume_ul == 0.0``, ``dye_nmol == 0.0``, no other
   solid/ice/solvent/biological components). Pure water wells, empty carriers, and wells
   containing any non-inert component trigger zero hook invocations and zero writes.
3. Records actual per-piece adsorption (``water_adsorbed_mg``), desorption/release
   (``water_released_mg``), and signed net exchange (``vapour_exchange_mg``) strictly in
   the host-only ``UnifiedLabClock`` hook ledger, never in public views.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any

from labdojo.simulator import sample_state
from labdojo.simulator.labware import Carrier, Plate, Well
from labdojo.simulator.physchem.constants import EXCIPIENT, WATER
from labdojo.simulator.physchem.runtime import CLOCK_STEP_S, _climate_active
from labdojo.simulator.physchem.thermodynamics import climate_step
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.unified_lab_clock import (
    HookContext,
    HookPiece,
    HookResult,
    HookScopeViolation,
    ProcessHook,
    UnifiedLabClock,
)


INERT_CLIMATE_HOOK_ID: str = "physchem_inert_excipient_sorption"
INERT_CLIMATE_STAGE: str = "reaction"
INERT_CLIMATE_STEP_S: float = float(CLOCK_STEP_S)

INERT_CLIMATE_EXCIPIENT: str = EXCIPIENT
INERT_CLIMATE_SORBED_WATER: str = WATER

INERT_CLIMATE_READ_FIELDS: tuple[str, ...] = (
    "volume_ul",
    "dye_nmol",
    "components",
    "conditions",
    "seal",
)
INERT_CLIMATE_WRITE_FIELDS: tuple[str, ...] = ("components", "ledger")
INERT_CLIMATE_READ_COMPONENTS: tuple[str, ...] = (EXCIPIENT, WATER)
INERT_CLIMATE_WRITE_COMPONENTS: tuple[str, ...] = (WATER,)

LEDGER_WATER_ADSORBED_MG: str = "water_adsorbed_mg"
LEDGER_WATER_RELEASED_MG: str = "water_released_mg"
LEDGER_VAPOUR_EXCHANGE_MG: str = "vapour_exchange_mg"

_ALLOWED_COMPONENTS: frozenset[str] = frozenset(INERT_CLIMATE_READ_COMPONENTS)
_WRITE_COMPONENTS: frozenset[str] = frozenset(INERT_CLIMATE_WRITE_COMPONENTS)


def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0.0):
        raise ValueError(f"{name} must be a finite positive real number, got {value!r}")
    return float(value)


def _check_nonnegative_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value >= 0.0):
        raise ValueError(f"{name} must be a finite nonnegative real number, got {value!r}")
    return float(value)


def _resolve_clock(clock_or_world: UnifiedLabClock | Any) -> UnifiedLabClock:
    if isinstance(clock_or_world, UnifiedLabClock):
        return clock_or_world
    candidate = getattr(clock_or_world, "clock", None)
    if isinstance(candidate, UnifiedLabClock):
        return candidate
    raise TypeError(
        f"Expected UnifiedLabClock or LabWorld exposing a UnifiedLabClock .clock, got {type(clock_or_world).__name__}"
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


def inert_climate_condition_active(conditions: Conditions) -> bool:
    """Reuse ClimateClock's active condition predicate (both temperature_c and relative_humidity set)."""
    return bool(_climate_active(conditions))


def is_inert_excipient_solid_well(well: Well, _plate: Any = None) -> bool:
    """Return True only for dry solid wells carrying positive excipient_M and optional sorbed_water."""
    if not isinstance(well, Well):
        return False
    if well.volume_ul != 0.0 or well.dye_nmol != 0.0:
        return False
    comps = getattr(well, "components", sample_state.EMPTY)
    if not comps:
        return False
    if not set(comps.keys()).issubset(_ALLOWED_COMPONENTS):
        return False
    return well.amount(EXCIPIENT) > 0.0


def _apply_inert_excipient_sorption(
    well: Well,
    pieces: tuple[HookPiece, ...],
    ctx: HookContext,
) -> HookResult | None:
    """Step sorbed_water on a dry excipient_M solid across active pieces via physchem.thermodynamics.climate_step."""
    if not pieces or not is_inert_excipient_solid_well(well):
        return None

    before_excipient = well.components.get(EXCIPIENT)
    before_water = float(well.amount(WATER))
    current = well
    adsorbed_mg = 0.0
    released_mg = 0.0

    for piece in pieces:
        if piece.duration_s <= 0.0 or not inert_climate_condition_active(piece.conditions):
            continue
        prev_water = float(current.amount(WATER))
        updated = climate_step(
            current,
            piece.duration_s,
            piece.conditions.temperature_c,
            piece.conditions.relative_humidity,
            open_=piece.seal == "none",
        )
        # Enforce strict component write scope: only sorbed_water may change.
        if not set(updated.components.keys()).issubset(_ALLOWED_COMPONENTS):
            extra = sorted(set(updated.components.keys()) - _ALLOWED_COMPONENTS)
            raise HookScopeViolation(
                f"Hook {ctx.hook_id!r} created undeclared components {extra}; "
                f"allowed write components={INERT_CLIMATE_WRITE_COMPONENTS}"
            )
        for comp_name in _ALLOWED_COMPONENTS - _WRITE_COMPONENTS:
            if updated.components.get(comp_name) != current.components.get(comp_name):
                raise HookScopeViolation(
                    f"Hook {ctx.hook_id!r} modified read-only component {comp_name!r}; "
                    f"allowed write components={INERT_CLIMATE_WRITE_COMPONENTS}"
                )
        if updated.components.get(EXCIPIENT) != before_excipient:
            raise HookScopeViolation(
                f"Hook {ctx.hook_id!r} modified read-only component {EXCIPIENT!r}"
            )
        next_water = float(updated.amount(WATER))
        delta = next_water - prev_water
        if delta > 0.0:
            adsorbed_mg += delta
        elif delta < 0.0:
            released_mg += -delta
        current = updated

    net_water_mg = float(current.amount(WATER)) - before_water
    if current == well and adsorbed_mg == 0.0 and released_mg == 0.0 and net_water_mg == 0.0:
        return None

    ledger_deltas: dict[str, float] = {}
    if adsorbed_mg > 0.0:
        ledger_deltas[LEDGER_WATER_ADSORBED_MG] = adsorbed_mg
    if released_mg > 0.0:
        ledger_deltas[LEDGER_WATER_RELEASED_MG] = released_mg
    if net_water_mg != 0.0:
        ledger_deltas[LEDGER_VAPOUR_EXCHANGE_MG] = net_water_mg
    return HookResult(well=current, ledger=ledger_deltas)


def build_inert_excipient_climate_hook(
    *,
    hook_id: str = INERT_CLIMATE_HOOK_ID,
    priority: int = 0,
) -> ProcessHook:
    """Build the opt-in UnifiedLabClock ProcessHook for inert excipient_M moisture sorption."""
    return ProcessHook(
        hook_id=hook_id,
        stage=INERT_CLIMATE_STAGE,
        step_s=INERT_CLIMATE_STEP_S,
        apply=_apply_inert_excipient_sorption,
        priority=priority,
        reads=INERT_CLIMATE_READ_FIELDS,
        writes=INERT_CLIMATE_WRITE_FIELDS,
        components=(EXCIPIENT,),
        condition_filter=inert_climate_condition_active,
        well_filter=is_inert_excipient_solid_well,
        description=(
            "Opt-in inert excipient_M moisture sorption via physchem.thermodynamics.climate_step "
            "(read components: excipient_M, sorbed_water; write component: sorbed_water; host ledger only)"
        ),
    )


def register_inert_excipient_climate_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = INERT_CLIMATE_HOOK_ID,
    priority: int = 0,
    exist_ok: bool = False,
) -> ProcessHook:
    """Explicitly register the inert excipient_M sorption hook on a UnifiedLabClock or LabWorld."""
    clock = _resolve_clock(clock_or_world)
    hook = build_inert_excipient_climate_hook(hook_id=hook_id, priority=priority)
    return clock.register_hook(hook, exist_ok=exist_ok)


def make_inert_excipient_well(
    excipient_mg: float,
    *,
    sorbed_water_mg: float = 0.0,
) -> Well:
    """Construct a dry solid Well holding only inert excipient_M and optional sorbed_water."""
    mass_mg = _check_positive_finite(excipient_mg, name="excipient_mg")
    water_mg = _check_nonnegative_finite(sorbed_water_mg, name="sorbed_water_mg")
    raw_components: dict[str, Any] = {EXCIPIENT: sample_state.state(EXCIPIENT, mass_mg)}
    if water_mg > 0.0:
        raw_components[WATER] = sample_state.state(WATER, water_mg)
    return Well(0.0, 0.0, components=sample_state.components(raw_components))


def make_inert_excipient_carrier(
    carrier_id: str,
    format_name: str,
    excipient_mg: float,
    *,
    well_name: str | None = None,
    sorbed_water_mg: float = 0.0,
    family: str | None = "physchem",
    seal: str | None = None,
    label: str = "",
    location: tuple[str, str | None] = ("bench", None),
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create a static empty Carrier and seat a dry excipient_M solid well on it (matching physchem runtime)."""
    carrier = Carrier.from_format(
        carrier_id,
        format_name,
        family=family,
        seal=seal,
        label=label,
        location=location,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )
    if well_name is None:
        if not carrier.format_spec.is_single_well or carrier.format_spec.single_well_name is None:
            raise ValueError(
                f"Multi-well format {format_name!r} requires an explicit well_name"
            )
        target_well = carrier.format_spec.single_well_name
    else:
        if not carrier.format_spec.has_well(well_name):
            raise ValueError(f"Well {well_name!r} is not valid for carrier format {format_name!r}")
        target_well = well_name
    # Solids have volume_ul=0.0; follow physchem.runtime's convention by assigning on plate.wells after empty build.
    carrier.plate.wells[target_well] = make_inert_excipient_well(
        excipient_mg,
        sorbed_water_mg=sorbed_water_mg,
    )
    return carrier


def host_moisture_ledger(
    clock_or_world: UnifiedLabClock | Any,
    plate_or_carrier: Plate | Carrier | Any,
    *,
    well_name: str | None = None,
    hook_id: str = INERT_CLIMATE_HOOK_ID,
) -> dict[str, dict[str, float]]:
    """Return host-only moisture sorption ledger totals per well (adsorbed, released, net exchange)."""
    clock = _resolve_clock(clock_or_world)
    plate = _resolve_plate(plate_or_carrier)
    raw = clock.hook_ledger(plate).get(hook_id, {})
    selected_wells = (well_name,) if well_name is not None else tuple(sorted(raw))
    out: dict[str, dict[str, float]] = {}
    for name in selected_wells:
        metrics = raw.get(name)
        if not metrics:
            continue
        adsorbed = float(metrics.get(LEDGER_WATER_ADSORBED_MG, 0.0))
        released = float(metrics.get(LEDGER_WATER_RELEASED_MG, 0.0))
        vapour_exchange = float(metrics.get(LEDGER_VAPOUR_EXCHANGE_MG, adsorbed - released))
        out[name] = {
            LEDGER_WATER_ADSORBED_MG: adsorbed,
            LEDGER_WATER_RELEASED_MG: released,
            LEDGER_VAPOUR_EXCHANGE_MG: vapour_exchange,
        }
    return out


__all__ = [
    "INERT_CLIMATE_EXCIPIENT",
    "INERT_CLIMATE_HOOK_ID",
    "INERT_CLIMATE_READ_COMPONENTS",
    "INERT_CLIMATE_READ_FIELDS",
    "INERT_CLIMATE_SORBED_WATER",
    "INERT_CLIMATE_STAGE",
    "INERT_CLIMATE_STEP_S",
    "INERT_CLIMATE_WRITE_COMPONENTS",
    "INERT_CLIMATE_WRITE_FIELDS",
    "LEDGER_VAPOUR_EXCHANGE_MG",
    "LEDGER_WATER_ADSORBED_MG",
    "LEDGER_WATER_RELEASED_MG",
    "build_inert_excipient_climate_hook",
    "host_moisture_ledger",
    "inert_climate_condition_active",
    "is_inert_excipient_solid_well",
    "make_inert_excipient_carrier",
    "make_inert_excipient_well",
    "register_inert_excipient_climate_hook",
]
