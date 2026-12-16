"""Opt-in domain clock ProcessHooks for the single UnifiedLabClock (P0-2 & P0-5).

Wraps existing domain clocks and LNP transfection kinetics as declarative
``ProcessHook`` rules registered on the single ``UnifiedLabClock`` without
creating any parallel clock:
1. ``LnpTransfectionHook``: strictly triggers on wells holding BOTH cells
   (``ss.CELLS``) and encapsulated LNP cargo (``CARGO_IN``) during warm
   incubation; evolves lipid-quality-dependent target mRNA knockdown and
   lipid cytotoxicity viability analytically (exact semigroup invariance).
2. ``CultureClockHook``: wraps ``culture_time_window.CULTURE_STEP`` (growth +
   nutrient-depletion viability decay) without double-stepping built-in
   ``IntegratedClock._step_culture``.
3. ``PelletClockHook``: wraps ``pellet_clock._PELLET_STEP`` on three-pool
   pellet wells (``cell_pelleting.POOLS``).
4. ``TMBClockHook``: tracks ``TMBClock`` room-temperature excursions and
   evaporation exposure for ``TMB`` wells while relying on ``IntegratedClock``
   built-in ``exposure`` stepping so TMB development is never double-applied.
5. ``GridClockHook``: wraps ``compound_management.runtime.GridClock`` DMSO and
   hygroscopic compound hydration onto ``UnifiedLabClock``.
6. ``ArrheniusSolidDegradationHook``: wraps ``physchem.thermodynamics.climate_step``
   for dry solid active polymorphs (``FORMS`` -> ``DEGRADANT``), disjoint from
   ``world_physchem_climate.INERT_CLIMATE_HOOK_ID``.

All hooks enforce strict ``components`` + ``well_filter`` gates so pure water
and inert dye control plates receive zero hook invocations and zero mutations.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from math import exp, expm1, fsum, isfinite
from typing import Any

from labdojo.simulator import cell_pelleting
from labdojo.simulator import culture_time_window
from labdojo.simulator import pellet_clock
from labdojo.simulator import sample_state as ss
from labdojo.simulator import tmb_color_development as tmb
from labdojo.simulator.compound_management.constants import COMPOUND, P as COMPOUND_P, SOLVENT
from labdojo.simulator.compound_management.runtime import (
    _set_solvent,
    powder_mass_mg,
    solvent_volume,
)
from labdojo.simulator.labware import Well
from labdojo.simulator.pellet_conditions import SpinConditions
from labdojo.simulator.physchem.constants import CARGO_IN, DEGRADANT, FORMS, LIPID, WATER
from labdojo.simulator.physchem.runtime import CLOCK_STEP_S as PHYSCHEM_CLOCK_STEP_S, _climate_active
from labdojo.simulator.physchem.thermodynamics import climate_step
from labdojo.simulator.sample_clock import CLOCK_PARAMETERS, Conditions
from labdojo.simulator.unified_lab_clock import (
    HookContext,
    HookPiece,
    HookResult,
    ProcessHook,
    UnifiedLabClock,
)


TARGET_MRNA_COMPONENT: str = "target_mrna"


def ensure_campaign_b_components_registered() -> None:
    """Idempotently register Campaign B mRNA marker and pellet pool components."""
    if TARGET_MRNA_COMPONENT not in ss.REGISTRY.names():
        ss.register(
            ss.ComponentType(
                TARGET_MRNA_COMPONENT,
                "solute",
                "ng",
                properties={"knockdown_fraction": 0.0, "integrity": 1.0},
                property_bounds={"knockdown_fraction": (0.0, 1.0), "integrity": (0.0, 1.0)},
                description="Target cellular mRNA transcript measured via RT-qPCR knockdown assay.",
            )
        )
    pellet_clock.register_pools()


ensure_campaign_b_components_registered()


LNP_TRANSFECTION_HOOK_ID: str = "domain_lnp_transfection"
CULTURE_CLOCK_HOOK_ID: str = "domain_culture_clock"
PELLET_CLOCK_HOOK_ID: str = "domain_pellet_clock"
TMB_CLOCK_HOOK_ID: str = "domain_tmb_clock"
GRID_CLOCK_HOOK_ID: str = "domain_grid_clock"
ARRHENIUS_SOLID_HOOK_ID: str = "domain_arrhenius_solid_degradation"


def _resolve_clock(clock_or_world: UnifiedLabClock | Any) -> UnifiedLabClock:
    if isinstance(clock_or_world, UnifiedLabClock):
        return clock_or_world
    candidate = getattr(clock_or_world, "clock", None)
    if isinstance(candidate, UnifiedLabClock):
        return candidate
    raise TypeError(
        f"Expected UnifiedLabClock or LabWorld exposing .clock, got {type(clock_or_world).__name__}"
    )


# ---------------------------------------------------------------------------
# 1. LnpTransfectionHook (P0-2)
# ---------------------------------------------------------------------------


def _lnp_condition_active(conditions: Conditions) -> bool:
    return (
        conditions.temperature_c is not None
        and isfinite(conditions.temperature_c)
        and 15.0 <= float(conditions.temperature_c) <= 42.0
    )


def is_lnp_transfected_cell_well(well: Well, _plate: Any = None) -> bool:
    """Strict filter: True only when well contains liquid, cells, AND encapsulated LNP cargo."""
    if not isinstance(well, Well) or well.volume_ul <= 0.0:
        return False
    comps = getattr(well, "components", ss.EMPTY)
    if not comps:
        return False
    return well.amount(ss.CELLS) > 0.0 and well.amount(CARGO_IN) > 0.0


def _apply_lnp_transfection(
    well: Well,
    pieces: tuple[HookPiece, ...],
    _ctx: HookContext,
) -> HookResult | None:
    if not pieces or not is_lnp_transfected_cell_well(well):
        return None

    cells_item = well.components.get(ss.CELLS)
    cargo_item = well.components.get(CARGO_IN)
    if cells_item is None or cargo_item is None or cells_item.amount <= 0.0 or cargo_item.amount <= 0.0:
        return None

    vol_ml = well.volume_ul / 1000.0
    cargo_conc_mg_ml = float(cargo_item.amount) / max(vol_ml, 1e-12)
    lipid_item = well.components.get(LIPID)
    lipid_conc_mg_ml = (float(lipid_item.amount) / max(vol_ml, 1e-12)) if lipid_item is not None else 0.0

    # Read LNP physical quality from LIPID properties produced by NanoAssemblr.
    z_avg_nm = float(lipid_item.properties.get("z_average_nm", 80.0)) if lipid_item is not None else 80.0
    if z_avg_nm <= 0.0:
        z_avg_nm = 80.0
    pdi = float(lipid_item.properties.get("pdi", 0.12)) if lipid_item is not None else 0.12
    if pdi <= 0.0:
        pdi = 0.12

    # Optimal primed LNP (z_avg ~ 70-100 nm, pdi <= 0.18) achieves q_lnp ~ 1.0;
    # unprimed/air-slug degraded LNP (large size, high PDI) suffers severe uptake penalty.
    q_size = exp(-max(0.0, z_avg_nm - 100.0) / 55.0)
    q_pdi = exp(-max(0.0, pdi - 0.18) / 0.16)
    q_lnp = max(0.02, min(1.0, q_size * q_pdi))

    # Half-saturation dose around 0.001 mg/mL (1 ug/mL, ~75 nM) encapsulated siRNA cargo.
    f_dose = cargo_conc_mg_ml / (0.001 + cargo_conc_mg_ml)
    # Peak knockdown rate at 37 C for optimal LNP (~2.6e-5 / s => ~87% knockdown over 24 h).
    k_kd_base = 2.6e-5 * q_lnp * f_dose
    # Lipid cytotoxicity rate increases with concentration and poor PDI aggregation.
    k_tox_base = 1.6e-6 * (lipid_conc_mg_ml / (0.15 + lipid_conc_mg_ml)) * (1.0 + 3.5 * max(0.0, pdi - 0.16))

    # Exact piecewise analytical integral across active pieces (semigroup-invariant).
    kd_integral = 0.0
    tox_integral = 0.0
    exposure_mg_s = 0.0
    for piece in pieces:
        if piece.duration_s <= 0.0 or not _lnp_condition_active(piece.conditions):
            continue
        temp_c = float(piece.conditions.temperature_c)
        f_temp = exp(-((temp_c - 37.0) / 8.0) ** 2)
        kd_integral += k_kd_base * f_temp * piece.duration_s
        tox_integral += k_tox_base * f_temp * piece.duration_s
        exposure_mg_s += float(cargo_item.amount) * f_temp * q_lnp * piece.duration_s

    if kd_integral <= 0.0 and tox_integral <= 0.0:
        return None

    updated_comps = dict(well.components)
    ledger_deltas: dict[str, float] = {}
    if exposure_mg_s > 0.0:
        ledger_deltas["lnp_transfection_exposure_mg_s"] = exposure_mg_s

    # Update cell viability analytically.
    if tox_integral > 0.0:
        old_v = float(cells_item.properties.get("viability", 1.0))
        new_v = max(0.05, old_v * exp(-tox_integral))
        if new_v != old_v:
            new_props = ss.FrozenMap(dict(cells_item.properties) | {"viability": new_v})
            updated_comps[ss.CELLS] = replace(cells_item, properties=new_props)
            ledger_deltas["lnp_viability_loss"] = old_v - new_v

    # Update target mRNA knockdown analytically (strictly monotone, semigroup invariant).
    mrna_item = well.components.get(TARGET_MRNA_COMPONENT)
    if mrna_item is not None and mrna_item.amount > 0.0 and kd_integral > 0.0:
        decay = exp(-kd_integral)
        old_amt = float(mrna_item.amount)
        new_amt = old_amt * decay
        old_kf = float(mrna_item.properties.get("knockdown_fraction", 0.0))
        new_kf = min(1.0, max(0.0, 1.0 - (1.0 - old_kf) * decay))
        new_props = ss.FrozenMap(dict(mrna_item.properties) | {"knockdown_fraction": new_kf})
        updated_comps[TARGET_MRNA_COMPONENT] = replace(mrna_item, amount=new_amt, properties=new_props)
        ledger_deltas["target_mrna_degraded_ng"] = old_amt - new_amt

    new_well = replace(well, components=ss.components(updated_comps))
    if new_well == well and not ledger_deltas:
        return None
    return HookResult(well=new_well, ledger=ledger_deltas)


def build_lnp_transfection_hook(
    *,
    hook_id: str = LNP_TRANSFECTION_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.culture_s"]["value"]),
    priority: int = 10,
) -> ProcessHook:
    """Build opt-in LnpTransfectionHook for UnifiedLabClock (strict cells + CARGO_IN filter)."""
    ensure_campaign_b_components_registered()
    return ProcessHook(
        hook_id=hook_id,
        stage="culture",
        step_s=step_s,
        apply=_apply_lnp_transfection,
        priority=priority,
        reads=("volume_ul", "components", "conditions", "seal"),
        writes=("components", "ledger"),
        components=(CARGO_IN,),
        write_components=(ss.CELLS, TARGET_MRNA_COMPONENT),
        condition_filter=_lnp_condition_active,
        well_filter=is_lnp_transfected_cell_well,
        description=(
            "Opt-in LNP cellular transfection, cytotoxicity viability decay, and target mRNA "
            "knockdown hook (triggers strictly when both cells and cargo_P_encapsulated are present)"
        ),
    )


def register_lnp_transfection_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = LNP_TRANSFECTION_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.culture_s"]["value"]),
    priority: int = 10,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_lnp_transfection_hook(hook_id=hook_id, step_s=step_s, priority=priority),
        exist_ok=exist_ok,
    )


# ---------------------------------------------------------------------------
# 2. CultureClockHook (P0-5)
# ---------------------------------------------------------------------------


def _culture_hook_condition_active(conditions: Conditions) -> bool:
    return (
        conditions.temperature_c is not None
        and isfinite(conditions.temperature_c)
        and 25.0 <= float(conditions.temperature_c) <= 42.0
    )


def is_culture_cell_well(well: Well, _plate: Any = None) -> bool:
    if not isinstance(well, Well):
        return False
    comps = getattr(well, "components", ss.EMPTY)
    return ss.CELLS in comps and ss.MEDIUM in comps and well.amount(ss.CELLS) > 0.0


def _apply_culture_clock_step(
    well: Well,
    pieces: tuple[HookPiece, ...],
    _ctx: HookContext,
) -> HookResult | None:
    if not pieces or not is_culture_cell_well(well):
        return None
    # Split intervals: when conditions.culture is False, built-in _step_culture did not run,
    # so apply full culture_time_window.CULTURE_STEP; when conditions.culture is True,
    # built-in growth already ran so only apply nutrient-depletion inactivation damage if depleted.
    non_builtin_s = fsum(p.duration_s for p in pieces if p.duration_s > 0.0 and not p.conditions.culture)
    builtin_s = fsum(p.duration_s for p in pieces if p.duration_s > 0.0 and p.conditions.culture)
    current = well
    before_cells = float(well.amount(ss.CELLS))
    if non_builtin_s > 0.0:
        current = culture_time_window.CULTURE_STEP.apply(
            current, elapsed_s=non_builtin_s, damage_enabled=True
        )
    if builtin_s > 0.0:
        threshold = culture_time_window._value("damage_resource_threshold")
        resource = float(current.amount(ss.MEDIUM))
        if resource <= threshold + 1e-12:
            rate = culture_time_window._value("inactivation_rate_per_s")
            viab = float(ss.property_of(current, ss.CELLS, "viability")) * exp(-rate * builtin_s)
            current = ss.with_amount(current, ss.CELLS, current.amount(ss.CELLS), viability=viab)
    if current == well:
        return None
    births = max(0.0, float(current.amount(ss.CELLS)) - before_cells)
    ledger = {"culture_births": births} if births > 0.0 else {}
    return HookResult(well=current, ledger=ledger)


def build_culture_clock_hook(
    *,
    hook_id: str = CULTURE_CLOCK_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.culture_s"]["value"]),
    priority: int = 0,
) -> ProcessHook:
    return ProcessHook(
        hook_id=hook_id,
        stage="culture",
        step_s=step_s,
        apply=_apply_culture_clock_step,
        priority=priority,
        reads=("components", "conditions"),
        writes=("components", "ledger"),
        components=(ss.CELLS,),
        write_components=(ss.CELLS, ss.MEDIUM),
        condition_filter=_culture_hook_condition_active,
        well_filter=is_culture_cell_well,
        description="Opt-in CultureClock growth and nutrient-depletion viability ProcessHook",
    )


def register_culture_clock_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = CULTURE_CLOCK_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.culture_s"]["value"]),
    priority: int = 0,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_culture_clock_hook(hook_id=hook_id, step_s=step_s, priority=priority),
        exist_ok=exist_ok,
    )


# ---------------------------------------------------------------------------
# 3. PelletClockHook (P0-5)
# ---------------------------------------------------------------------------


def is_pellet_pool_well(well: Well, _plate: Any = None) -> bool:
    if not isinstance(well, Well) or well.volume_ul <= well.droplet_ul:
        return False
    comps = getattr(well, "components", ss.EMPTY)
    return any(pool in comps and well.amount(pool) > 0.0 for pool in cell_pelleting.POOLS)


def build_pellet_clock_hook(
    *,
    kinetics_by_batch: Mapping[str, pellet_clock.PelletKinetics] | None = None,
    batch_bindings: Mapping[tuple[str, str], str] | None = None,
    default_kinetics: pellet_clock.PelletKinetics | None = None,
    hook_id: str = PELLET_CLOCK_HOOK_ID,
    step_s: float | None = None,
    priority: int = 0,
) -> ProcessHook:
    pellet_clock.register_pools()
    grid_s = float(step_s if step_s is not None else cell_pelleting.parameter("settling_step_s"))
    kin_map = dict(kinetics_by_batch or {})
    bind_map = batch_bindings if batch_bindings is not None else {}

    def _apply_pellet(well: Well, pieces: tuple[HookPiece, ...], ctx: HookContext) -> HookResult | None:
        if not pieces or not is_pellet_pool_well(well):
            return None
        bid = bind_map.get((ctx.plate_id, ctx.well_name))
        kinetics = kin_map.get(bid) if bid is not None else default_kinetics
        if kinetics is None:
            return None
        if ctx.well_area_mm2 is None or not isfinite(ctx.well_area_mm2) or ctx.well_area_mm2 <= 0.0:
            raise ValueError(
                f"Plate {ctx.plate_id!r} requires positive finite well_area_mm2 for process hook {ctx.hook_id!r}"
            )
        current = well
        temp_c = well.temperature_c
        total_step_s = 0.0
        for piece in pieces:
            if piece.duration_s <= 0.0 or piece.conditions.shaking_accel_m_s2:
                continue
            rcf_g = piece.conditions.rcf_g if isinstance(piece.conditions, SpinConditions) else 1.0
            current = pellet_clock._PELLET_STEP.apply(
                current,
                kinetics=kinetics,
                rcf_g=rcf_g,
                elapsed_s=piece.duration_s,
                area_mm2=ctx.well_area_mm2,
                temperature_c=temp_c,
            )
            total_step_s += piece.duration_s
        if current == well:
            return None
        return HookResult(well=current, ledger={"pellet_step_s": total_step_s})

    return ProcessHook(
        hook_id=hook_id,
        stage="settling",
        step_s=grid_s,
        apply=_apply_pellet,
        priority=priority,
        reads=("volume_ul", "droplet_ul", "temperature_c", "components", "conditions"),
        writes=("components", "ledger"),
        components=cell_pelleting.POOLS,
        write_components=cell_pelleting.POOLS,
        condition_filter=lambda cond: cond.shaking_accel_m_s2 == 0,
        well_filter=is_pellet_pool_well,
        description="Opt-in PelletClock three-pool centrifugal/gravity sedimentation ProcessHook",
    )


def register_pellet_clock_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    kinetics_by_batch: Mapping[str, pellet_clock.PelletKinetics] | None = None,
    batch_bindings: Mapping[tuple[str, str], str] | None = None,
    default_kinetics: pellet_clock.PelletKinetics | None = None,
    hook_id: str = PELLET_CLOCK_HOOK_ID,
    step_s: float | None = None,
    priority: int = 0,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_pellet_clock_hook(
            kinetics_by_batch=kinetics_by_batch,
            batch_bindings=batch_bindings,
            default_kinetics=default_kinetics,
            hook_id=hook_id,
            step_s=step_s,
            priority=priority,
        ),
        exist_ok=exist_ok,
    )


# ---------------------------------------------------------------------------
# 4. TMBClockHook (P0-5)
# ---------------------------------------------------------------------------


def is_tmb_well(well: Well, _plate: Any = None) -> bool:
    if not isinstance(well, Well):
        return False
    return tmb.TMB in getattr(well, "components", ss.EMPTY) and well.amount(tmb.TMB) > 0.0


def build_tmb_clock_hook(
    *,
    hook_id: str = TMB_CLOCK_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.reaction_s"]["value"]),
    priority: int = 0,
) -> ProcessHook:
    """Wrap TMBClock excursion and evaporation tracking on UnifiedLabClock.

    IntegratedClock's built-in ``exposure`` stepping already runs ``tmb._develop``
    on the same ``reaction`` grid, so this hook records excursion/evaporation
    exposure strictly in the host ledger without double-stepping TMB oxidation.
    """
    room = Conditions(temperature_c=tmb.parameter("room_temperature"))

    def _apply_tmb(well: Well, pieces: tuple[HookPiece, ...], _ctx: HookContext) -> HookResult | None:
        if not pieces or not is_tmb_well(well):
            return None
        dev_s = 0.0
        excursion_s = 0.0
        evap_s = 0.0
        for piece in pieces:
            if piece.duration_s <= 0.0:
                continue
            dev_s += piece.duration_s
            if piece.conditions != room:
                excursion_s += piece.duration_s
            if piece.conditions.temperature_c is not None and piece.conditions.relative_humidity is not None:
                evap_s += piece.duration_s
        if dev_s <= 0.0:
            return None
        ledger = {"tmb_exposure_s": dev_s}
        if excursion_s > 0.0:
            ledger["tmb_excursion_s"] = excursion_s
        if evap_s > 0.0:
            ledger["tmb_evaporation_s"] = evap_s
        return HookResult(well=None, ledger=ledger)

    return ProcessHook(
        hook_id=hook_id,
        stage="reaction",
        step_s=step_s,
        apply=_apply_tmb,
        priority=priority,
        reads=("volume_ul", "components", "conditions"),
        writes=("ledger",),
        components=(tmb.TMB,),
        condition_filter=lambda _cond: True,
        well_filter=is_tmb_well,
        description="Opt-in TMBClock environmental excursion and exposure tracking ProcessHook",
    )


def register_tmb_clock_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = TMB_CLOCK_HOOK_ID,
    step_s: float = float(CLOCK_PARAMETERS["clock.step.reaction_s"]["value"]),
    priority: int = 0,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_tmb_clock_hook(hook_id=hook_id, step_s=step_s, priority=priority),
        exist_ok=exist_ok,
    )


# ---------------------------------------------------------------------------
# 5. GridClockHook (P0-5, DMSO & hygroscopic powder hydration)
# ---------------------------------------------------------------------------


def _grid_condition_active(conditions: Conditions) -> bool:
    return (
        conditions.temperature_c is not None
        and conditions.relative_humidity is not None
        and isfinite(conditions.temperature_c)
        and isfinite(conditions.relative_humidity)
    )


def is_grid_clock_well(well: Well, _plate: Any = None) -> bool:
    if not isinstance(well, Well):
        return False
    comps = getattr(well, "components", ss.EMPTY)
    if not comps:
        return False
    dmso = float(well.amount(SOLVENT["dmso"]))
    if dmso > 0.0:
        return True
    comp = float(well.amount(COMPOUND))
    water = float(well.amount(SOLVENT["water"]))
    other_solv = solvent_volume(well) - dmso - water
    return comp > 0.0 and other_solv <= 0.0


def build_grid_clock_hook(
    *,
    hygroscopicity: Mapping[str, float] | None = None,
    hook_id: str = GRID_CLOCK_HOOK_ID,
    step_s: float = float(COMPOUND_P("clock.step.hydration_s")),
    priority: int = 5,
) -> ProcessHook:
    hygro = dict(hygroscopicity or {})
    k_uptake = float(COMPOUND_P("hydration.uptake_ul_mm2_h"))
    slope = float(COMPOUND_P("hydration.equilibrium_water_per_rh"))
    tau = float(COMPOUND_P("hydration.powder_tau_s"))
    default_cap = float(COMPOUND_P("component.hygroscopic_capacity_default"))

    def _apply_grid_hydration(
        well: Well,
        pieces: tuple[HookPiece, ...],
        ctx: HookContext,
    ) -> HookResult | None:
        if not pieces or not is_grid_clock_well(well):
            return None
        dmso = float(ss.amount(well, SOLVENT["dmso"]))
        water = float(ss.amount(well, SOLVENT["water"]))
        other_solv = solvent_volume(well) - dmso - water
        start_water = water
        if dmso > 0.0:
            if ctx.well_area_mm2 is None or not isfinite(ctx.well_area_mm2) or ctx.well_area_mm2 <= 0.0:
                raise ValueError(
                    f"Plate {ctx.plate_id!r} requires positive finite well_area_mm2 for process hook {ctx.hook_id!r}"
                )
            area = float(ctx.well_area_mm2)
            for piece in pieces:
                if piece.duration_s <= 0.0 or not _grid_condition_active(piece.conditions):
                    continue
                open_factor = 1.0 if piece.seal == "none" else (0.1 if piece.seal == "leaky" else 0.0)
                if open_factor <= 0.0:
                    continue
                fraction = water / (water + dmso)
                water = max(
                    0.0,
                    water
                    + k_uptake
                    * area
                    * open_factor
                    * (slope * float(piece.conditions.relative_humidity) - fraction)
                    * piece.duration_s
                    / 3600.0,
                )
        elif other_solv <= 0.0 and ss.amount(well, COMPOUND) > 0.0:
            capacity = float(hygro.get(COMPOUND, default_cap))
            if capacity > 0.0:
                mass = float(powder_mass_mg(well, (COMPOUND,)))
                for piece in pieces:
                    if piece.duration_s <= 0.0 or not _grid_condition_active(piece.conditions):
                        continue
                    open_factor = 1.0 if piece.seal == "none" else (0.1 if piece.seal == "leaky" else 0.0)
                    if open_factor <= 0.0:
                        continue
                    water += (
                        capacity * float(piece.conditions.relative_humidity) * mass - water
                    ) * -expm1(-open_factor * piece.duration_s / tau)

        if water == start_water:
            return None
        updated = _set_solvent(well, "water", water)
        return HookResult(well=updated, ledger={"grid_absorbed_water_ul": water - start_water})

    return ProcessHook(
        hook_id=hook_id,
        stage="reaction",
        step_s=step_s,
        apply=_apply_grid_hydration,
        priority=priority,
        reads=("volume_ul", "droplet_ul", "temperature_c", "components", "conditions", "seal"),
        writes=("volume_ul", "droplet_ul", "components", "ledger"),
        components=(COMPOUND, SOLVENT["dmso"]),
        write_components=(SOLVENT["water"],),
        condition_filter=_grid_condition_active,
        well_filter=is_grid_clock_well,
        description="Opt-in GridClock DMSO and hygroscopic compound moisture hydration ProcessHook",
    )


def register_grid_clock_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hygroscopicity: Mapping[str, float] | None = None,
    hook_id: str = GRID_CLOCK_HOOK_ID,
    step_s: float = float(COMPOUND_P("clock.step.hydration_s")),
    priority: int = 5,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_grid_clock_hook(
            hygroscopicity=hygroscopicity,
            hook_id=hook_id,
            step_s=step_s,
            priority=priority,
        ),
        exist_ok=exist_ok,
    )


# ---------------------------------------------------------------------------
# 6. ArrheniusSolidDegradationHook (P0-5)
# ---------------------------------------------------------------------------


def is_arrhenius_solid_well(well: Well, _plate: Any = None) -> bool:
    """Strict filter: True only for dry solid wells carrying active physchem FORMS."""
    if not isinstance(well, Well):
        return False
    if well.volume_ul != 0.0 or well.dye_nmol != 0.0:
        return False
    comps = getattr(well, "components", ss.EMPTY)
    if not comps:
        return False
    return any(well.amount(form) > 0.0 for form in FORMS)


def _apply_arrhenius_solid_degradation(
    well: Well,
    pieces: tuple[HookPiece, ...],
    _ctx: HookContext,
) -> HookResult | None:
    if not pieces or not is_arrhenius_solid_well(well):
        return None
    before_deg = float(well.amount(DEGRADANT))
    before_wat = float(well.amount(WATER))
    current = well
    for piece in pieces:
        if piece.duration_s <= 0.0 or not _climate_active(piece.conditions):
            continue
        current = climate_step(
            current,
            piece.duration_s,
            float(piece.conditions.temperature_c),
            float(piece.conditions.relative_humidity),
            open_=(piece.seal == "none"),
        )
    if current == well:
        return None
    degraded_mg = float(current.amount(DEGRADANT)) - before_deg
    water_delta_mg = float(current.amount(WATER)) - before_wat
    ledger: dict[str, float] = {}
    if degraded_mg != 0.0:
        ledger["arrhenius_degraded_mg"] = degraded_mg
    if water_delta_mg != 0.0:
        ledger["arrhenius_water_exchange_mg"] = water_delta_mg
    return HookResult(well=current, ledger=ledger)


def build_arrhenius_solid_degradation_hook(
    *,
    hook_id: str = ARRHENIUS_SOLID_HOOK_ID,
    step_s: float = float(PHYSCHEM_CLOCK_STEP_S),
    priority: int = 2,
) -> ProcessHook:
    return ProcessHook(
        hook_id=hook_id,
        stage="reaction",
        step_s=step_s,
        apply=_apply_arrhenius_solid_degradation,
        priority=priority,
        reads=("volume_ul", "dye_nmol", "components", "conditions", "seal"),
        writes=("components", "ledger"),
        components=FORMS,
        write_components=(*FORMS, DEGRADANT, WATER),
        condition_filter=lambda cond: bool(_climate_active(cond)),
        well_filter=is_arrhenius_solid_well,
        description="Opt-in Arrhenius solid polymorph degradation and moisture sorption ProcessHook",
    )


def register_arrhenius_solid_degradation_hook(
    clock_or_world: UnifiedLabClock | Any,
    *,
    hook_id: str = ARRHENIUS_SOLID_HOOK_ID,
    step_s: float = float(PHYSCHEM_CLOCK_STEP_S),
    priority: int = 2,
    exist_ok: bool = False,
) -> ProcessHook:
    clock = _resolve_clock(clock_or_world)
    return clock.register_hook(
        build_arrhenius_solid_degradation_hook(hook_id=hook_id, step_s=step_s, priority=priority),
        exist_ok=exist_ok,
    )


def register_all_domain_clock_hooks(
    clock_or_world: UnifiedLabClock | Any,
    *,
    pellet_kinetics_by_batch: Mapping[str, pellet_clock.PelletKinetics] | None = None,
    pellet_batch_bindings: Mapping[tuple[str, str], str] | None = None,
    pellet_default_kinetics: pellet_clock.PelletKinetics | None = None,
    grid_hygroscopicity: Mapping[str, float] | None = None,
    exist_ok: bool = True,
) -> dict[str, ProcessHook]:
    """Register all 6 domain ProcessHooks onto a single UnifiedLabClock or LabWorld."""
    clock = _resolve_clock(clock_or_world)
    return {
        LNP_TRANSFECTION_HOOK_ID: register_lnp_transfection_hook(clock, exist_ok=exist_ok),
        CULTURE_CLOCK_HOOK_ID: register_culture_clock_hook(clock, exist_ok=exist_ok),
        PELLET_CLOCK_HOOK_ID: register_pellet_clock_hook(
            clock,
            kinetics_by_batch=pellet_kinetics_by_batch,
            batch_bindings=pellet_batch_bindings,
            default_kinetics=pellet_default_kinetics,
            exist_ok=exist_ok,
        ),
        TMB_CLOCK_HOOK_ID: register_tmb_clock_hook(clock, exist_ok=exist_ok),
        GRID_CLOCK_HOOK_ID: register_grid_clock_hook(
            clock,
            hygroscopicity=grid_hygroscopicity,
            exist_ok=exist_ok,
        ),
        ARRHENIUS_SOLID_HOOK_ID: register_arrhenius_solid_degradation_hook(clock, exist_ok=exist_ok),
    }


__all__ = [
    "ARRHENIUS_SOLID_HOOK_ID",
    "CULTURE_CLOCK_HOOK_ID",
    "GRID_CLOCK_HOOK_ID",
    "LNP_TRANSFECTION_HOOK_ID",
    "PELLET_CLOCK_HOOK_ID",
    "TARGET_MRNA_COMPONENT",
    "TMB_CLOCK_HOOK_ID",
    "build_arrhenius_solid_degradation_hook",
    "build_culture_clock_hook",
    "build_grid_clock_hook",
    "build_lnp_transfection_hook",
    "build_pellet_clock_hook",
    "build_tmb_clock_hook",
    "ensure_campaign_b_components_registered",
    "is_arrhenius_solid_well",
    "is_culture_cell_well",
    "is_grid_clock_well",
    "is_lnp_transfected_cell_well",
    "is_pellet_pool_well",
    "is_tmb_well",
    "register_all_domain_clock_hooks",
    "register_arrhenius_solid_degradation_hook",
    "register_culture_clock_hook",
    "register_grid_clock_hook",
    "register_lnp_transfection_hook",
    "register_pellet_clock_hook",
    "register_tmb_clock_hook",
]
