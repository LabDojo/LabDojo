"""Narrow physics & observability wiring for inert consumable wetting (``consumable.plate_meniscus_mm``).

Scope boundary (explicit):
- This module is a **physical and observability witness** for the ``consumable`` theta layer on
  pure water, synthetic ``inert_ps_calibration_beads``, and static empty ``microplate_96`` carriers
  using existing ``LabWorld``, ``UnifiedLabClock``, ``WorldAbsorbanceReaderAdapter``,
  ``register_consumable_lot``, ``carrier_theta_value``, pre-registered explicit empty wells
  ``Well(0.0, 0.0, meniscus_mm=h)``, ``transfer_liquid``, and native water-peak ``pathcheck``.
- New RL public action/diagnostic surfaces and the ``lab`` environmental layer remain out of scope
  here and are validated separately.
- Existing 16 uL v1/v2 tasks, shared transaction code (``world_transactions.py``), scoring,
  CLI/MCP, and shared fingerprint equivalence tables are NOT modified.

Transfer retention boundary (verified against untouched ``world_transactions.py``):
- Retained: pre-registering all 96 wells of a lot-bound ``microplate_96`` carrier as explicit
  ``Well(0.0, 0.0, meniscus_mm=lot_meniscus_mm)`` preserves the target lot's ``meniscus_mm`` across
  first real ``transfer_liquid`` (including depth-dependent ``aspirate_height_mm``), subsequent
  sub-transfers, full drain (``volume_ul == 0.0`` via ``sample_state.drained``), refill, same-well
  exchange, and aborted transaction rollback, while keeping S20 ``event_settled`` exposure timing
  identical to absent wells.
- Not retained without changing ``world_transactions.py`` (documented counterexample boundary):
  dynamic new-carrier creation via ``LabWorld.aliquot(..., lot_id=...)`` and transfers into
  un-pre-registered wells omitted from ``Carrier.wells`` instantiate fresh ``Well(0.0, 0.0)`` with
  ``meniscus_mm=None`` (resolving to ``0.0``) despite valid ``carrier_lot_id`` and
  ``carrier_theta_value``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite, pi, sqrt
from typing import Any

from labdojo.simulator import liquid_model as lm
from labdojo.simulator import sample_state as ss
from labdojo.simulator import theta
from labdojo.simulator.absorbance_reader import (
    FLASH_RANGE,
    MODEL_PARAMETERS as READER_MODEL_PARAMETERS,
    Well,
)
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.labware import Carrier, carrier_format
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.sample_state import CALIBRATION_BEADS
from labdojo.simulator.unified_lab_clock import UnifiedLabClock
from labdojo.simulator.world_reader_adapter import (
    READER_SLOT_ID,
    WorldAbsorbanceReaderAdapter,
)
from labdojo.simulator.world_slots import SlotKey


WETTING_FIXTURE_VERSION: str = "world-inert-consumable-wetting-1"
CONSUMABLE_MENISCUS_KEY: str = "consumable.plate_meniscus_mm"
DEFAULT_ASSAY_LOT_ID: str = "lot-inert-wetting-dev"
DEFAULT_SOURCE_LOT_ID: str = "lot-inert-source-hydrophobic"

# Unused contiguous dev seed block strictly disjoint from earlier dev cohorts:
# 100..147 (tristate), 148..195 (single-mix), 196..243 (two-mix), 244..291 (fault), 560..607 (mix-timing).
DEFAULT_WETTING_DEV_SEEDS: tuple[int, ...] = tuple(range(292, 340))

DEFAULT_WELL_AREA_MM2: float = 32.0
DEFAULT_WELL_CAPACITY_UL: float = 300.0
# Sufficient liquid depth (100 uL / 32 mm^2 = 3.125 mm = 0.3125 cm) so realistic hydrophilic TCPS
# concave menisci (0.40..1.20 mm) shorten centre optical path by 6.4%..19.2% without centre dewetting.
DEFAULT_REFERENCE_WATER_VOLUME_UL: float = 100.0
DEFAULT_SAMPLE_TRANSFER_VOLUME_UL: float = 100.0
DEFAULT_SOURCE_VOLUME_UL: float = 260.0
DEFAULT_TARGET_BEADS_PER_UL: float = 20.0
DEFAULT_READER_NOISE_SD_OD: float = 0.0025
DEFAULT_READER_BLANK_OFFSET_OD: float = 0.0050
DEFAULT_PATHCHECK_FLASHES: int = 200
DEFAULT_WAVELENGTH_NM: int = 450
DEFAULT_WATER_REF_WELL: str = "A3"
DEFAULT_SAMPLE_WELL: str = "A1"
DEFAULT_SOURCE_WELL: str = "A1"

# Pre-declared tri-state wetting specification validated by theta.check_specs().
# Evidence stays honestly "assumption" (no lot-by-lot CLARIOstar meniscus dataset exists).
THETA_SPECS: dict[str, dict[str, Any]] = {
    CONSUMABLE_MENISCUS_KEY: {
        "layer": "consumable",
        "unit": "mm",
        "evidence": "assumption",
        "classes": {
            # Untreated hydrophobic polystyrene: near-flat pure-water surface.
            "null": {"p": 0.30, "value": 0.0},
            # Weak wetting within <= 0.8% optical path change at 100 uL (3.125 mm depth),
            # well inside the 5% material / concentration tolerance.
            "near_zero": {"p": 0.20, "range": (0.005, 0.05)},
            # Hydrophilic TC-treated polystyrene concave meniscus: shortens centre optical path
            # of a 100 uL well by 6.4%..19.2%, aligning with Artel US 6,741,365 (up to ~20%)
            # and Young-Laplace 50..70 deg water-on-TCPS scale (0.56..1.16 mm) without dewetting.
            "active": {"p": 0.50, "range": (0.40, 1.20)},
        },
        "source": (
            "Synthetic consumable lot tri-state distribution anchored to qualitative surface chemistry "
            "and first-principles capillary scale (NOT a lot-by-lot measured CLARIOstar dataset): "
            "BMG LABTECH pathlength/meniscus guidance (untreated hydrophobic PS near-flat vs "
            "plasma/corona TC-treated hydrophilic PS concave meniscus in pure water); water contact "
            "angle literature (~85..98 deg untreated PS vs ~50..70 deg TCPS); 20 C water capillary "
            "length l_c=2.726 mm in 32 mm^2 96-well (R=3.192 mm, Bo=1.371) giving spherical-cap "
            "scale 0..0.14 mm (85..90 deg) vs 0.56..1.16 mm (50..70 deg); Artel US 6,741,365 up to "
            "~20% meniscus pathlength deviation. Mixture weights (0.30/0.20/0.50) and exact bounds "
            "are explicit development assumptions; centre_path_factor=0.5 and water_k_per_cm=0.18 "
            "remain simulator assumptions."
        ),
        "clue": (
            "Native water-peak pathcheck path_length_cm = (OD977 - OD900) / K on a pre-filled "
            "pure-water reference well sharing the same consumable plate lot (independent of bead "
            "concentration and sample pipetting error)"
        ),
        "affects": (
            "Centre optical path length of every liquid well on carriers bound to this plate lot "
            "via AbsorbanceReader._liquid_column and _path_check (depth_mm = V/A - 0.5 * meniscus_mm)"
        ),
    }
}

INERT_WETTING_THETA_SPECS = THETA_SPECS

_WETTING_SPEC_PROBLEMS = theta.check_specs(INERT_WETTING_THETA_SPECS)
if _WETTING_SPEC_PROBLEMS:
    raise AssertionError(f"Invalid INERT_WETTING_THETA_SPECS: {'; '.join(_WETTING_SPEC_PROBLEMS)}")


def _water_capillary_scale_mm() -> dict[str, float]:
    l_cap_mm = sqrt(0.07275 / (998.2 * 9.80665)) * 1000.0
    r_well_mm = sqrt(DEFAULT_WELL_AREA_MM2 / pi)
    return {
        "capillary_length_20c_mm": round(l_cap_mm, 3),
        "well_radius_at_32mm2_mm": round(r_well_mm, 3),
        "bond_number": round((r_well_mm / l_cap_mm) ** 2, 3),
    }


WETTING_EVIDENCE_AND_SCOPE_REGISTRY: dict[str, Any] = {
    "fixture_version": WETTING_FIXTURE_VERSION,
    "scope": {
        "kind": "physics_and_observability_witness_only",
        "materials": ("pure_water", CALIBRATION_BEADS),
        "carrier_format": "microplate_96",
        "seed_partition": "dev_only",
        "legacy_16ul_tasks_modified": False,
        "shared_transactions_modified": False,
        "rl_public_diagnostics_validated_here": False,
        "lab_layer_validated_here": False,
        "note": (
            "This slice validates consumable lot wetting physics, transfer retention via pre-registered "
            "empty Well.meniscus_mm, and native AbsorbanceReader pathcheck observability. New RL "
            "public diagnostics and the lab environmental layer are validated separately."
        ),
    },
    "physical_calibration_anchors": {
        "surface_wettability_direction": (
            "BMG LABTECH pathlength/meniscus guide: untreated polystyrene is hydrophobic (minimal "
            "meniscus with water); TC-treated polystyrene is hydrophilic (strong concave meniscus "
            "even with pure water)."
        ),
        "water_contact_angle_deg_literature": {
            "untreated_ps": [85.0, 98.0],
            "tc_treated_ps": [50.0, 70.0],
        },
        "capillary_geometry_20c": _water_capillary_scale_mm(),
        "corning_96well_flat_bottom_diameter_mm": {"bottom": 6.35, "top": 6.86},
        "artel_us_6741365_path_deviation_order": "up to ~20% centre path deviation from meniscus",
        "nir_water_peak_reference": "Thermo SkanIt 975/900 nm (K=0.173 OD/cm at 975 nm); Molecular Devices PathCheck",
    },
    "uncalibrated_assumptions_and_design": {
        CONSUMABLE_MENISCUS_KEY: {
            "evidence": "assumption",
            "empirical_lot_distribution_available": False,
            "null_mm": 0.0,
            "near_zero_range_mm": [0.005, 0.05],
            "active_range_mm": [0.40, 1.20],
            "class_mixture_weights": {"null": 0.30, "near_zero": 0.20, "active": 0.50},
        },
        "meniscus.centre_path_factor": {
            "value": float(READER_MODEL_PARAMETERS["meniscus.centre_path_factor"]["value"]),
            "evidence": str(READER_MODEL_PARAMETERS["meniscus.centre_path_factor"]["evidence"]),
        },
        "pathcheck.water_k_per_cm": {
            "value": float(READER_MODEL_PARAMETERS["pathcheck.water_k_per_cm"]["value"]),
            "evidence": str(READER_MODEL_PARAMETERS["pathcheck.water_k_per_cm"]["evidence"]),
        },
        "reference_water_volume_ul": {
            "value": DEFAULT_REFERENCE_WATER_VOLUME_UL,
            "nominal_depth_mm": round(DEFAULT_REFERENCE_WATER_VOLUME_UL / DEFAULT_WELL_AREA_MM2, 4),
            "evidence": "design",
        },
    },
    "transfer_retention_boundary": {
        "preserved_paths": (
            "pre-registered explicit empty Well(0.0, 0.0, meniscus_mm=h) + LabWorld.transfer_liquid "
            "(first real transfer, height-dependent transfer, subsequent sub-transfers, full drain "
            "to volume_ul=0.0, refill, same-well exchange, and aborted transaction rollback)"
        ),
        "unpreserved_counterexample_paths": (
            "LabWorld.aliquot(..., lot_id=...) creating a brand-new carrier without pre-registered "
            "wells, and transfer_liquid into wells omitted from Carrier.wells, produce Well.meniscus_mm=None "
            "(resolving to 0.0) without modifying world_transactions.py."
        ),
    },
}


def require_dev_seed(seed: object) -> int:
    """Validate that ``seed`` is a non-negative int strictly in the ``dev`` seed partition."""
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError(f"Inert wetting fixture requires a non-negative integer dev seed, got {seed!r}")
    split = str(theta.split_of(seed))
    if split != "dev":
        raise ValueError(
            f"Inert wetting fixture accepts ONLY seed_split='dev', got {split!r} for seed {seed}; "
            "holdout, eval, and public seeds are forbidden here"
        )
    return int(seed)


def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be a positive finite real number, got {value!r}")
    return float(value)


def _check_nonempty_str(value: object, *, name: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _validate_inert_well(well: Well, *, well_name: str) -> None:
    if not isinstance(well, Well):
        raise TypeError(f"Initial well {well_name!r} must be a Well instance")
    if well.dye_nmol != 0.0:
        raise ValueError(f"Inert wetting fixture forbids dye in well {well_name!r} (pure water + PS beads only)")
    bad_comps = sorted(set(well.components) - {CALIBRATION_BEADS})
    if bad_comps:
        raise ValueError(
            f"Inert wetting fixture forbids non-inert components {bad_comps} in well {well_name!r}"
        )


def register_wetting_lot(
    world: LabWorld,
    lot_id: str,
    *,
    overrides: Mapping[str, Any] | None = None,
    exist_ok: bool = False,
) -> theta.Theta:
    """Register a consumable wetting lot on ``world`` via ``LabWorld.register_consumable_lot``."""
    if not isinstance(world, LabWorld):
        raise TypeError("world must be a LabWorld instance")
    require_dev_seed(world.seed)
    clean_lot = _check_nonempty_str(lot_id, name="lot_id")
    return world.register_consumable_lot(
        clean_lot,
        INERT_WETTING_THETA_SPECS,
        overrides=overrides,
        exist_ok=exist_ok,
    )


def build_lot_bound_inert_plate(
    world: LabWorld,
    carrier_id: str,
    slot: SlotKey,
    *,
    lot_id: str,
    initial_wells: Mapping[str, Well] | None = None,
    well_area_mm2: float = DEFAULT_WELL_AREA_MM2,
    well_capacity_ul: float = DEFAULT_WELL_CAPACITY_UL,
    plate_type: str = "clear_ps",
    seal: str = "none",
    label: str = "",
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create and register a lot-bound ``microplate_96`` with all 96 wells pre-stamped to lot ``meniscus_mm``.

    Explicitly refuses unregistered lots or lots missing ``consumable.plate_meniscus_mm`` rather
    than inventing a fallback value. Pre-registering every empty well as
    ``Well(0.0, 0.0, meniscus_mm=lot_meniscus)`` lets untouched ``LabWorld.transfer_liquid`` retain
    target-lot wetting across first transfers, subsequent transfers, full drains, and rollbacks.
    """
    if not isinstance(world, LabWorld):
        raise TypeError("world must be a LabWorld instance")
    require_dev_seed(world.seed)
    clean_cid = _check_nonempty_str(carrier_id, name="carrier_id")
    clean_lot = _check_nonempty_str(lot_id, name="lot_id")
    area = _check_positive_finite(well_area_mm2, name="well_area_mm2")
    cap = _check_positive_finite(well_capacity_ul, name="well_capacity_ul")

    lot_theta = world.consumable_lot_theta(clean_lot)
    if lot_theta is None or CONSUMABLE_MENISCUS_KEY not in lot_theta.draws:
        raise ValueError(
            f"Consumable lot {clean_lot!r} is not registered with {CONSUMABLE_MENISCUS_KEY!r}; "
            "call register_wetting_lot first (never fabricate unmeasured lot wetting)"
        )
    meniscus_mm = float(lot_theta.value(CONSUMABLE_MENISCUS_KEY))
    if not isfinite(meniscus_mm) or meniscus_mm < 0.0:
        raise ValueError(f"Lot {clean_lot!r} has invalid meniscus_mm={meniscus_mm!r}")

    fmt = carrier_format("microplate_96")
    valid_wells = frozenset(fmt.well_names)
    supplied: dict[str, Well] = {}
    if initial_wells is not None:
        if not isinstance(initial_wells, Mapping):
            raise TypeError("initial_wells must be a mapping of well_name -> Well or None")
        for wname, well in initial_wells.items():
            if not isinstance(wname, str) or wname not in valid_wells:
                raise ValueError(f"Invalid microplate_96 well name {wname!r}")
            _validate_inert_well(well, well_name=wname)
            supplied[wname] = replace(well, meniscus_mm=meniscus_mm)

    all_wells: dict[str, Well] = {
        wname: supplied[wname] if wname in supplied else Well(0.0, 0.0, meniscus_mm=meniscus_mm)
        for wname in fmt.well_names
    }
    carrier = Carrier.from_format(
        clean_cid,
        "microplate_96",
        wells=all_wells,
        well_area_mm2=area,
        well_capacity_ul=cap,
        plate_type=plate_type,
        seal=seal,
        optical_components=(CALIBRATION_BEADS,),
        label=label,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )
    world.register_carrier(carrier, slot, lot_id=clean_lot)

    # Confirm exact binding through LabWorld.carrier_theta_value.
    bound_val = float(world.carrier_theta_value(clean_cid, CONSUMABLE_MENISCUS_KEY))
    if bound_val != meniscus_mm:
        raise AssertionError(
            f"Carrier {clean_cid!r} lot binding mismatch: expected {meniscus_mm}, got {bound_val}"
        )
    return carrier


def verify_carrier_lot_wetting_alignment(
    world: LabWorld,
    carrier_id: str,
    *,
    wells: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Host-only audit checking that checked wells on ``carrier_id`` match its lot ``meniscus_mm``.

    Read-only; never mutates ``world`` or fabricates values for unbound lots.
    """
    if not isinstance(world, LabWorld):
        raise TypeError("world must be a LabWorld instance")
    clean_cid = _check_nonempty_str(carrier_id, name="carrier_id")
    lot_id = world.carrier_lot_id(clean_cid)
    if lot_id is None:
        return {
            "carrier_id": clean_cid,
            "lot_bound": False,
            "lot_id": None,
            "aligned": False,
            "reason": "carrier has no registered consumable lot_id",
        }
    lot_theta = world.consumable_lot_theta(lot_id)
    if lot_theta is None or CONSUMABLE_MENISCUS_KEY not in lot_theta.draws:
        return {
            "carrier_id": clean_cid,
            "lot_bound": False,
            "lot_id": lot_id,
            "aligned": False,
            "reason": f"lot {lot_id!r} lacks {CONSUMABLE_MENISCUS_KEY!r}",
        }
    expected_mm = float(world.carrier_theta_value(clean_cid, CONSUMABLE_MENISCUS_KEY))
    carrier = world.get_carrier(clean_cid)
    target_wells = tuple(carrier.well_names) if wells is None else tuple(wells)
    missing_wells: list[str] = []
    mismatched_wells: dict[str, float | None] = {}
    for wname in target_wells:
        w = carrier.plate.wells.get(wname)
        if w is None:
            missing_wells.append(wname)
        elif w.meniscus_mm != expected_mm:
            mismatched_wells[wname] = w.meniscus_mm
    return {
        "carrier_id": clean_cid,
        "lot_bound": True,
        "lot_id": lot_id,
        "expected_meniscus_mm": expected_mm,
        "checked_well_count": len(target_wells),
        "missing_wells": missing_wells,
        "mismatched_wells": mismatched_wells,
        "aligned": (not missing_wells and not mismatched_wells),
    }


def _default_bead_extinction_450() -> float:
    return float(ss.component_type(CALIBRATION_BEADS).extinction_per_cm[str(DEFAULT_WAVELENGTH_NM)])


def estimate_concentration_from_public_read(
    read_receipt: Mapping[str, Any],
    *,
    sample_well: str,
    water_ref_well: str,
    nominal_volume_ul: float,
    reference_nominal_volume_ul: float | None = None,
    well_area_mm2: float = DEFAULT_WELL_AREA_MM2,
    extinction_per_cm: float | None = None,
) -> dict[str, Any]:
    """Compute uncorrected and native ``pathcheck``-corrected bead concentration from public reads ONLY.

    Never reads host truth, lot theta, or internal reader state. Strictly refuses to fabricate
    estimates for empty wells, saturated/failed reads, missing ``path_length_cm``, or zero/negative
    measured/inferred path length (e.g., centre-dewetted wells).
    """
    nom_vol = _check_positive_finite(nominal_volume_ul, name="nominal_volume_ul")
    ref_nom_vol = nom_vol if reference_nominal_volume_ul is None else _check_positive_finite(
        reference_nominal_volume_ul, name="reference_nominal_volume_ul"
    )
    area = _check_positive_finite(well_area_mm2, name="well_area_mm2")
    ext = _default_bead_extinction_450() if extinction_per_cm is None else _check_positive_finite(
        extinction_per_cm, name="extinction_per_cm"
    )
    nom_path_cm = nom_vol / area / 10.0
    ref_nom_path_cm = ref_nom_vol / area / 10.0

    if not isinstance(read_receipt, Mapping) or read_receipt.get("status") != "completed":
        return {
            "status": "unmeasurable_read_not_completed",
            "measurable": False,
            "pathcheck_available": False,
            "nominal_path_cm": nom_path_cm,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
        }

    measurements = read_receipt.get("measurements")
    if not isinstance(measurements, Sequence):
        return {
            "status": "unmeasurable_missing_measurements",
            "measurable": False,
            "pathcheck_available": False,
            "nominal_path_cm": nom_path_cm,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
        }
    by_well = {str(row["well"]): row for row in measurements if isinstance(row, Mapping) and "well" in row}
    s_row = by_well.get(sample_well)
    r_row = by_well.get(water_ref_well)
    if s_row is None or r_row is None:
        return {
            "status": "unmeasurable_missing_well",
            "measurable": False,
            "pathcheck_available": False,
            "nominal_path_cm": nom_path_cm,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
        }

    if s_row.get("status") != "ok" or r_row.get("status") != "ok":
        return {
            "status": f"unmeasurable_well_status(sample={s_row.get('status')},ref={r_row.get('status')})",
            "measurable": False,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_ref_well": water_ref_well,
            "sample_status": s_row.get("status"),
            "water_ref_status": r_row.get("status"),
            "nominal_path_cm": nom_path_cm,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
        }

    s_od = s_row.get("absorbance_od")
    r_od = r_row.get("absorbance_od")
    if s_od is None or r_od is None:
        return {
            "status": "unmeasurable_missing_od",
            "measurable": False,
            "pathcheck_available": False,
            "nominal_path_cm": nom_path_cm,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
        }

    net_od = round(float(s_od) - float(r_od), 6)
    uncorrected = net_od / (ext * nom_path_cm)

    ref_path = r_row.get("path_length_cm")
    sample_path = s_row.get("path_length_cm")
    if ref_path is None:
        return {
            "status": "ok_without_pathcheck",
            "measurable": True,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_ref_well": water_ref_well,
            "sample_absorbance_od": float(s_od),
            "water_ref_absorbance_od": float(r_od),
            "net_absorbance_od": net_od,
            "nominal_path_cm": nom_path_cm,
            "water_ref_path_length_cm": None,
            "sample_path_length_cm": float(sample_path) if sample_path is not None else None,
            "inferred_meniscus_mm": None,
            "uncorrected_beads_per_ul": uncorrected,
            "pathcheck_corrected_beads_per_ul": None,
        }

    ref_path_f = float(ref_path)
    sample_path_f = float(sample_path) if sample_path is not None else None
    path_shortening_cm = ref_nom_path_cm - ref_path_f
    inferred_sample_path_cm = nom_path_cm - path_shortening_cm
    if (
        not isfinite(ref_path_f)
        or ref_path_f <= 0.0
        or not isfinite(inferred_sample_path_cm)
        or inferred_sample_path_cm <= 0.0
        or (sample_path_f is not None and (not isfinite(sample_path_f) or sample_path_f <= 0.0))
    ):
        # Refuse to fabricate a concentration for zero-depth / dewetted wells.
        return {
            "status": "unmeasurable_zero_depth",
            "measurable": False,
            "pathcheck_available": True,
            "sample_well": sample_well,
            "water_ref_well": water_ref_well,
            "sample_absorbance_od": float(s_od),
            "water_ref_absorbance_od": float(r_od),
            "net_absorbance_od": net_od,
            "nominal_path_cm": nom_path_cm,
            "reference_nominal_path_cm": ref_nom_path_cm,
            "water_ref_path_length_cm": ref_path_f,
            "sample_path_length_cm": sample_path_f,
            "inferred_sample_path_cm": None,
            "inferred_meniscus_mm": None,
            "uncorrected_beads_per_ul": None,
            "pathcheck_corrected_beads_per_ul": None,
            "sample_pathcheck_corrected_beads_per_ul": None,
        }

    corrected_ref = net_od / (ext * inferred_sample_path_cm)
    inferred_meniscus_mm = 2.0 * path_shortening_cm * 10.0
    corrected_sample = (
        net_od / (ext * sample_path_f)
        if (sample_path_f is not None and isfinite(sample_path_f) and sample_path_f > 0.0)
        else None
    )
    return {
        "status": "ok",
        "measurable": True,
        "pathcheck_available": True,
        "sample_well": sample_well,
        "water_ref_well": water_ref_well,
        "sample_absorbance_od": float(s_od),
        "water_ref_absorbance_od": float(r_od),
        "net_absorbance_od": net_od,
        "nominal_path_cm": nom_path_cm,
        "reference_nominal_path_cm": ref_nom_path_cm,
        "water_ref_path_length_cm": ref_path_f,
        "sample_path_length_cm": sample_path_f,
        "inferred_sample_path_cm": round(inferred_sample_path_cm, 6),
        "inferred_meniscus_mm": round(inferred_meniscus_mm, 4),
        "uncorrected_beads_per_ul": uncorrected,
        "pathcheck_corrected_beads_per_ul": corrected_ref,
        "sample_pathcheck_corrected_beads_per_ul": corrected_sample,
    }


@dataclass(frozen=True)
class InertWettingWitnessResult:
    """Strictly split public observations vs host-only truth for one wetting dev witness run."""

    seed: int
    seed_split: str
    public: dict[str, Any]
    host_truth: dict[str, Any]


def run_inert_wetting_witness(
    seed: int,
    *,
    assay_lot_id: str = DEFAULT_ASSAY_LOT_ID,
    source_lot_id: str = DEFAULT_SOURCE_LOT_ID,
    wetting_override: str | float | None = None,
    reference_water_volume_ul: float = DEFAULT_REFERENCE_WATER_VOLUME_UL,
    sample_transfer_volume_ul: float = DEFAULT_SAMPLE_TRANSFER_VOLUME_UL,
    source_volume_ul: float = DEFAULT_SOURCE_VOLUME_UL,
    source_beads_per_ul: float = DEFAULT_TARGET_BEADS_PER_UL,
    source_upper_deficit: float = 0.0,
    aspirate_height_mm: float = 1.5,
    enable_pipette_error: bool = True,
    pipette_params: Mapping[str, float] | None = None,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    blank_offset_od: float = DEFAULT_READER_BLANK_OFFSET_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    pathcheck: bool = True,
    water_ref_well: str = DEFAULT_WATER_REF_WELL,
    sample_well: str = DEFAULT_SAMPLE_WELL,
    source_well: str = DEFAULT_SOURCE_WELL,
    ambient_conditions: Conditions | None = None,
) -> InertWettingWitnessResult:
    """Execute one end-to-end inert consumable wetting physics & observability witness on a ``dev`` seed.

    - Pure water reference well (``water_ref_well``) and transferred PS bead well (``sample_well``)
      share the same traceable consumable lot (``assay_lot_id``).
    - ``water_ref_well`` is pre-filled with pure water (zero beads, never pipetted), making its
      water-peak ``pathcheck`` measurement strictly independent of bead concentration and pipette bias.
    - ``sample_well`` starts as a pre-registered explicit empty well ``Well(0.0, 0.0, meniscus_mm=h)``
      and receives real transferred suspension from a separate hydrophobic source carrier via
      ``LabWorld.transfer_liquid(..., aspirate_height_mm=...)`` with optional spec 5.2 pipette error.
    """
    dev_seed = require_dev_seed(seed)
    ref_vol = _check_positive_finite(reference_water_volume_ul, name="reference_water_volume_ul")
    tx_vol = _check_positive_finite(sample_transfer_volume_ul, name="sample_transfer_volume_ul")
    src_vol = _check_positive_finite(source_volume_ul, name="source_volume_ul")
    if isinstance(source_beads_per_ul, bool) or not isinstance(source_beads_per_ul, (int, float)):
        raise ValueError("source_beads_per_ul must be a finite nonnegative number")
    beads_per_ul = float(source_beads_per_ul)
    if not isfinite(beads_per_ul) or beads_per_ul < 0.0:
        raise ValueError("source_beads_per_ul must be a finite nonnegative number")
    if isinstance(source_upper_deficit, bool) or not isinstance(source_upper_deficit, (int, float)):
        raise ValueError("source_upper_deficit must be a finite number in [0, 1)")
    deficit = float(source_upper_deficit)
    if not isfinite(deficit) or not (0.0 <= deficit < 1.0):
        raise ValueError("source_upper_deficit must be in [0.0, 1.0)")
    if type(flashes) is not int or not (FLASH_RANGE[0] <= flashes <= FLASH_RANGE[1]):
        raise ValueError(f"flashes must be an integer in {FLASH_RANGE}")
    if type(pathcheck) is not bool:
        raise ValueError("pathcheck must be a bool")
    if sample_well == water_ref_well:
        raise ValueError("sample_well and water_ref_well must be distinct wells on the assay plate")
    clean_assay_lot = _check_nonempty_str(assay_lot_id, name="assay_lot_id")
    clean_source_lot = _check_nonempty_str(source_lot_id, name="source_lot_id")
    if clean_assay_lot == clean_source_lot:
        raise ValueError("assay_lot_id and source_lot_id must be distinct for cross-lot isolation")

    clock = UnifiedLabClock(seed=dev_seed, content_history="event_settled", inert_bead_resuspension=True)
    world = LabWorld(
        world_id=f"inert_wetting_dev_{dev_seed}",
        slots=(("bench", "source"), ("bench", "assay")),
        seed=dev_seed,
        clock=clock,
        ambient_conditions=Conditions() if ambient_conditions is None else ambient_conditions,
        lineage="internal",
    )

    register_wetting_lot(world, clean_source_lot, overrides={CONSUMABLE_MENISCUS_KEY: "null"})
    lot_overrides = None if wetting_override is None else {CONSUMABLE_MENISCUS_KEY: wetting_override}
    assay_lot_theta = register_wetting_lot(world, clean_assay_lot, overrides=lot_overrides)
    true_meniscus_mm = float(assay_lot_theta.value(CONSUMABLE_MENISCUS_KEY))
    true_wetting_cls = str(assay_lot_theta.cls(CONSUMABLE_MENISCUS_KEY))

    all_well_names = carrier_format("microplate_96").well_names
    reader = WorldAbsorbanceReaderAdapter.register_in(
        world,
        "reader",
        seed=f"{dev_seed}:reader",
        timed=True,
        parameters={"noise_sd_od": float(noise_sd_od)},
        well_offsets_od={w: float(blank_offset_od) for w in all_well_names},
    )

    total_beads = src_vol * beads_per_ul
    if total_beads > 0.0:
        prof = (0.5 * (1.0 + deficit), 0.5 * (1.0 - deficit))
        src_well_obj = Well(
            src_vol,
            0.0,
            components=ss.components({CALIBRATION_BEADS: ss.state(CALIBRATION_BEADS, total_beads, suspended=1.0, profile=prof)}),
        )
    else:
        src_well_obj = Well(src_vol, 0.0)

    c_src = build_lot_bound_inert_plate(
        world,
        "plate-src",
        ("bench", "source"),
        lot_id=clean_source_lot,
        initial_wells={source_well: src_well_obj},
        label="inert-wetting-source",
        public_meta={"role": "source"},
    )
    c_assay = build_lot_bound_inert_plate(
        world,
        "plate-assay",
        ("bench", "assay"),
        lot_id=clean_assay_lot,
        initial_wells={water_ref_well: Well(ref_vol, 0.0)},
        label="inert-wetting-assay",
        public_meta={"role": "assay", "water_ref_well": water_ref_well},
    )

    world_inspect_before = world.inspect()
    init_total_vol = src_vol + ref_vol
    init_total_beads = total_beads

    aspiration_truth: dict[str, Any] | None = None
    actual_tx_vol: float | None = None
    if enable_pipette_error:
        p_params: dict[str, Any] = (
            dict(pipette_params)
            if pipette_params is not None
            else {
                "b_rel": 0.0025,
                "b_abs_ul": 0.08,
                "sigma0_ul": float(lm.PARAMETERS["sigma0_ul"]["value"]),
                "c_rel": float(lm.PARAMETERS["c_rel"]["value"]),
                "k_noise": 0.65,
            }
        )
        p_params["seed"] = dev_seed
        asp = lm.aspirate_volume(
            tx_vol,
            p_params,
            event_key=("inert_wetting_dev", "transfer", 0, "plate-src", source_well, "plate-assay", sample_well),
        )
        actual_tx_vol = float(asp.actual_volume_ul)
        aspiration_truth = {
            "commanded_ul": float(asp.commanded_ul),
            "actual_volume_ul": float(asp.actual_volume_ul),
            "systematic_bias_ul": float(asp.systematic_bias_ul),
            "noise_ul": float(asp.noise_ul),
            "sd_ul": float(asp.sd_ul),
        }

    tx_receipt = world.transfer_liquid(
        "plate-src",
        source_well,
        "plate-assay",
        sample_well,
        tx_vol,
        actual_volume_ul=actual_tx_vol,
        aspirate_height_mm=float(aspirate_height_mm),
        duration_s=1.0,
    )

    reader.open_tray()
    world.move_carrier("plate-assay", ("reader", READER_SLOT_ID))
    reader.close_tray()
    read_acc = reader.start_read(
        DEFAULT_WAVELENGTH_NM,
        [water_ref_well, sample_well],
        flashes=flashes,
        pathcheck=pathcheck,
    )
    world.step_to_next_deadline()
    read_rec = reader.read_result(read_acc["job_id"])
    reader.open_tray()
    world.move_carrier("plate-assay", ("bench", "assay"))
    reader.close_tray()

    world.check_invariants()
    world_inspect_after = world.inspect()

    public_est = estimate_concentration_from_public_read(
        read_rec,
        sample_well=sample_well,
        water_ref_well=water_ref_well,
        nominal_volume_ul=tx_vol,
        reference_nominal_volume_ul=ref_vol,
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
    )

    # Host-only conservation & alignment audit.
    alignment_assay = verify_carrier_lot_wetting_alignment(world, "plate-assay")
    alignment_src = verify_carrier_lot_wetting_alignment(world, "plate-src")
    final_vol = sum(w.volume_ul for c in (c_src, c_assay) for w in c.plate.wells.values())
    final_beads = sum(w.amount(CALIBRATION_BEADS) for c in (c_src, c_assay) for w in c.plate.wells.values())
    clock_ledger = world.clock.ledger()
    evap_total = sum(
        float(v)
        for pdata in clock_ledger.get("plates", {}).values()
        for v in pdata.get("evaporated_ul", {}).values()
    )
    tx_loss = float(tx_receipt.truth()["loss_ul"])
    vol_residual = abs((final_vol + evap_total + tx_loss) - init_total_vol)
    beads_residual = abs(final_beads - init_total_beads)

    sample_well_final = c_assay.plate.wells[sample_well]
    true_sample_conc = (
        sample_well_final.amount(CALIBRATION_BEADS) / sample_well_final.volume_ul
        if sample_well_final.volume_ul > 0.0
        else 0.0
    )
    true_ref_centre_path_cm = max(0.0, ref_vol / DEFAULT_WELL_AREA_MM2 - 0.5 * true_meniscus_mm) / 10.0

    public_view = {
        "fixture_version": WETTING_FIXTURE_VERSION,
        "seed_split": "dev",
        "world_inspect_before": world_inspect_before,
        "transfer_receipt": tx_receipt.inspect(),
        "read_receipt": read_rec,
        "public_estimate": public_est,
        "world_inspect_after": world_inspect_after,
    }
    host_view = {
        "fixture_version": WETTING_FIXTURE_VERSION,
        "seed": dev_seed,
        "seed_split": "dev",
        "assay_lot_id": clean_assay_lot,
        "source_lot_id": clean_source_lot,
        "wetting_class": true_wetting_cls,
        "true_meniscus_mm": true_meniscus_mm,
        "true_ref_centre_path_cm": true_ref_centre_path_cm,
        "true_sample_well_volume_ul": float(sample_well_final.volume_ul),
        "true_sample_well_beads_per_ul": float(true_sample_conc),
        "pipette_aspiration": aspiration_truth,
        "alignment_assay": alignment_assay,
        "alignment_source": alignment_src,
        "conservation": {
            "initial_volume_ul": init_total_vol,
            "final_volume_ul": final_vol,
            "evaporated_ul": evap_total,
            "transfer_loss_ul": tx_loss,
            "volume_residual_ul": vol_residual,
            "volume_conserved": vol_residual <= 1e-9,
            "initial_beads": init_total_beads,
            "final_beads": final_beads,
            "beads_residual": beads_residual,
            "beads_conserved": beads_residual <= 1e-6,
        },
        "world_truth": world.truth(),
        "evidence_and_scope": deepcopy(WETTING_EVIDENCE_AND_SCOPE_REGISTRY),
    }
    return InertWettingWitnessResult(
        seed=dev_seed,
        seed_split="dev",
        public=public_view,
        host_truth=host_view,
    )


def summarize_wetting_dev_cohort(
    seeds: Sequence[int] = DEFAULT_WETTING_DEV_SEEDS,
    *,
    lot_id: str = DEFAULT_ASSAY_LOT_ID,
) -> dict[str, Any]:
    """Summarize tri-state wetting coverage across an unused ``dev`` seed block."""
    clean_lot = _check_nonempty_str(lot_id, name="lot_id")
    owner_id = f"consumable:{clean_lot}"
    counts: dict[str, int] = {cls: 0 for cls in theta.CLASSES}
    seeds_by_cls: dict[str, list[int]] = {cls: [] for cls in theta.CLASSES}
    vals_by_cls: dict[str, list[float]] = {cls: [] for cls in theta.CLASSES}
    for raw_s in seeds:
        s = require_dev_seed(raw_s)
        drawn = theta.sample_for(s, owner_id, INERT_WETTING_THETA_SPECS)
        cls = str(drawn.cls(CONSUMABLE_MENISCUS_KEY))
        val = float(drawn.value(CONSUMABLE_MENISCUS_KEY))
        counts[cls] += 1
        seeds_by_cls[cls].append(s)
        vals_by_cls[cls].append(val)
    return {
        "fixture_version": WETTING_FIXTURE_VERSION,
        "lot_id": clean_lot,
        "owner_id": owner_id,
        "total_seeds": sum(counts.values()),
        "class_counts": counts,
        "class_seeds": seeds_by_cls,
        "observed_bounds_mm": {
            cls: ([round(min(vs), 6), round(max(vs), 6)] if vs else None)
            for cls, vs in vals_by_cls.items()
        },
        "evidence_and_scope": deepcopy(WETTING_EVIDENCE_AND_SCOPE_REGISTRY),
    }


__all__ = [
    "CONSUMABLE_MENISCUS_KEY",
    "DEFAULT_ASSAY_LOT_ID",
    "DEFAULT_PATHCHECK_FLASHES",
    "DEFAULT_READER_BLANK_OFFSET_OD",
    "DEFAULT_READER_NOISE_SD_OD",
    "DEFAULT_REFERENCE_WATER_VOLUME_UL",
    "DEFAULT_SAMPLE_TRANSFER_VOLUME_UL",
    "DEFAULT_SAMPLE_WELL",
    "DEFAULT_SOURCE_LOT_ID",
    "DEFAULT_SOURCE_VOLUME_UL",
    "DEFAULT_SOURCE_WELL",
    "DEFAULT_TARGET_BEADS_PER_UL",
    "DEFAULT_WATER_REF_WELL",
    "DEFAULT_WAVELENGTH_NM",
    "DEFAULT_WELL_AREA_MM2",
    "DEFAULT_WELL_CAPACITY_UL",
    "DEFAULT_WETTING_DEV_SEEDS",
    "INERT_WETTING_THETA_SPECS",
    "InertWettingWitnessResult",
    "WETTING_EVIDENCE_AND_SCOPE_REGISTRY",
    "WETTING_FIXTURE_VERSION",
    "build_lot_bound_inert_plate",
    "estimate_concentration_from_public_read",
    "register_wetting_lot",
    "require_dev_seed",
    "run_inert_wetting_witness",
    "summarize_wetting_dev_cohort",
    "verify_carrier_lot_wetting_alignment",
]
