"""Narrow host physics & observability witness for the ``lab`` humidity layer (``lab.room_relative_humidity``).

Scope boundary (explicit):
- Reuses verified evidence from the ULW-P4 lab/consumable audit: synthetic pure water, static empty
  ``microplate_96`` carriers, and inert ``inert_ps_calibration_beads`` ONLY.
- Reuses ``LabWorld.configure_lab_theta(..., broadcast_ambient=True)``, ``UnifiedLabClock`` current
  evaporation and water ledger, and ``WorldAbsorbanceReaderAdapter`` native ``pathcheck``.
- Compares ONLY room relative humidity (``lab.room_relative_humidity``) with room temperature fixed
  at the single reference point ``22.0 C`` (``plate_devices.PARAMETERS['evaporation.ref_temperature_c']``).
- Shared clock, evaporation equations, visibility and scoring contracts, CLI/MCP, formal inert v2
  tasks, budgets, and historical fingerprints are strictly untouched.

Public-interface gap (documented, not silently bypassed):
- Existing ``LabWorld`` has no public room-logger entrypoint that emits a noisy room humidity reading
  without reading private host accessors (``lab_theta_value`` / ``slot_conditions``); ``world.inspect()``
  exposes zero ``lab`` theta or room-logger fields (preserving S2).
- Accordingly, this host fixture keeps ``world.inspect()`` unmodified and provides an explicitly
  opt-in, independently reproducible noisy summary (``sample_public_rh_logger_summary``) built from
  ``theta.CLUE_PARAMETERS['lab.logger_sd_rh']`` (``0.02``) on an isolated hash-derived stream, with
  zero hidden class, parameter name, seed, or ledger fields.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite, sqrt
from typing import Any

from labdojo.simulator import liquid_model as lm
from labdojo.simulator import plate_devices as pd
from labdojo.simulator import sample_state as ss
from labdojo.simulator import theta
from labdojo.simulator.absorbance_reader import (
    FLASH_RANGE,
    MODEL_PARAMETERS as READER_MODEL_PARAMETERS,
    Well,
    flash_noise_factor,
)
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.labware import Carrier
from labdojo.simulator.sample_state import CALIBRATION_BEADS
from labdojo.simulator.unified_lab_clock import UnifiedLabClock
from labdojo.simulator.world_reader_adapter import (
    READER_SLOT_ID,
    WorldAbsorbanceReaderAdapter,
)


HUMIDITY_FIXTURE_VERSION: str = "world-inert-lab-humidity-1"
LAB_TEMPERATURE_KEY: str = "lab.room_temperature_c"
LAB_HUMIDITY_KEY: str = "lab.room_relative_humidity"
LOGGER_SD_RH_KEY: str = "lab.logger_sd_rh"

FIXED_REFERENCE_TEMPERATURE_C: float = float(pd.PARAMETERS["evaporation.ref_temperature_c"].value)
REFERENCE_RELATIVE_HUMIDITY: float = float(pd.PARAMETERS["evaporation.ref_relative_humidity"].value)
LOGGER_SD_RH: float = float(theta.CLUE_PARAMETERS[LOGGER_SD_RH_KEY]["value"])

# Pre-frozen unused dev seed block strictly disjoint from prior cohorts:
# 100..291 (tristate/mix/fault), 292..339 (consumable wetting), 560..607 (mix-timing).
DEFAULT_HUMIDITY_DEV_SEEDS: tuple[int, ...] = tuple(range(340, 388))

# Pre-frozen exposure windows: 600 s (short weak-effect witness), 1 h, 4 h (long & dry-out boundary).
SHORT_WINDOW_S: float = 600.0
ONE_HOUR_WINDOW_S: float = 3600.0
FOUR_HOUR_WINDOW_S: float = 14400.0
DEFAULT_EXPOSURE_WINDOWS_S: tuple[float, ...] = (SHORT_WINDOW_S, ONE_HOUR_WINDOW_S, FOUR_HOUR_WINDOW_S)

DEFAULT_WELL_AREA_MM2: float = 32.0
DEFAULT_WELL_CAPACITY_UL: float = 300.0
DEFAULT_BEAD_SOURCE_WELL: str = "A1"
DEFAULT_BEAD_SOURCE_VOLUME_UL: float = 160.0
DEFAULT_TARGET_BEADS_PER_UL: float = 20.0
DEFAULT_SHALLOW_WATER_WELL: str = "A3"
DEFAULT_SHALLOW_WATER_VOLUME_UL: float = 16.0
DEFAULT_CENTRE_WATER_REF_WELL: str = "D6"
DEFAULT_EDGE_WATER_REF_WELL: str = "H12"
DEFAULT_REF_WATER_VOLUME_UL: float = 100.0
DEFAULT_READER_NOISE_SD_OD: float = 0.0025
DEFAULT_PATHCHECK_FLASHES: int = 200
DEFAULT_WAVELENGTH_NM: int = 450

# Pre-frozen control rounds across (null, near_zero, active) and (600 s, 1 h, 4 h) at fixed 22.0 C.
FROZEN_HUMIDITY_CONTROL_ROUNDS: tuple[dict[str, Any], ...] = (
    {"round_id": "ctrl_null_600s", "seed": 342, "rh_override": 0.45, "exposure_s": SHORT_WINDOW_S, "expected_class": "null"},
    {"round_id": "ctrl_near_zero_low_600s", "seed": 342, "rh_override": 0.42, "exposure_s": SHORT_WINDOW_S, "expected_class": "near_zero"},
    {"round_id": "ctrl_active_dry_600s", "seed": 342, "rh_override": 0.14, "exposure_s": SHORT_WINDOW_S, "expected_class": "active"},
    {"round_id": "ctrl_null_3600s", "seed": 342, "rh_override": 0.45, "exposure_s": ONE_HOUR_WINDOW_S, "expected_class": "null"},
    {"round_id": "ctrl_near_zero_low_3600s", "seed": 342, "rh_override": 0.42, "exposure_s": ONE_HOUR_WINDOW_S, "expected_class": "near_zero"},
    {"round_id": "ctrl_active_mid_3600s", "seed": 342, "rh_override": 0.22, "exposure_s": ONE_HOUR_WINDOW_S, "expected_class": "active"},
    {"round_id": "ctrl_active_dry_3600s", "seed": 342, "rh_override": 0.14, "exposure_s": ONE_HOUR_WINDOW_S, "expected_class": "active"},
    {"round_id": "ctrl_null_14400s", "seed": 342, "rh_override": 0.45, "exposure_s": FOUR_HOUR_WINDOW_S, "expected_class": "null"},
    {"round_id": "ctrl_near_zero_low_14400s", "seed": 342, "rh_override": 0.42, "exposure_s": FOUR_HOUR_WINDOW_S, "expected_class": "near_zero"},
    {"round_id": "ctrl_near_zero_high_14400s", "seed": 342, "rh_override": 0.48, "exposure_s": FOUR_HOUR_WINDOW_S, "expected_class": "near_zero"},
    {"round_id": "ctrl_active_mid_14400s", "seed": 342, "rh_override": 0.22, "exposure_s": FOUR_HOUR_WINDOW_S, "expected_class": "active"},
    {"round_id": "ctrl_active_dry_14400s", "seed": 342, "rh_override": 0.14, "exposure_s": FOUR_HOUR_WINDOW_S, "expected_class": "active"},
)

FROZEN_NATURAL_REPRESENTATIVE_SEEDS: tuple[tuple[str, int], ...] = (
    ("null", 342),
    ("near_zero", 340),
    ("active", 341),
)

# Pre-declared lab-layer theta spec validated by theta.check_specs().
# Temperature stays fixed at 22.0 C via override in this humidity-only witness.
# Tri-state split weights and exact cutoffs stay honestly graded "assumption" (NOT "measured").
INERT_LAB_HUMIDITY_THETA_SPECS: dict[str, dict[str, Any]] = {
    LAB_TEMPERATURE_KEY: deepcopy(dict(theta.THETA_PARAMETERS[LAB_TEMPERATURE_KEY])),
    LAB_HUMIDITY_KEY: {
        "layer": "lab",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            # Reference baseline matching plate_devices evaporation.ref_relative_humidity (0.45).
            "null": {"p": 0.30, "value": REFERENCE_RELATIVE_HUMIDITY},
            # Weak perturbation inside +/-1.5 sigma of logger_sd_rh (0.02) and +/-5.5% flux shift.
            "near_zero": {"p": 0.20, "range": (0.42, 0.48)},
            # Dry indoor band strictly within Jones et al. (2022) measured 14%..40% RH low-humidity zone.
            "active": {"p": 0.50, "range": (0.14, 0.30)},
        },
        "source": (
            "Measured indoor RH anchor: Jones et al., Indoor Air 32 (2022) e12961 "
            "(doi:10.1111/ina.12961, 14%..70% RH across 43 buildings, 42% working hours < 40% RH) "
            "and ASHRAE Laboratory Design Guide (40%+-10% winter, 50%+-5% summer). "
            "Tri-state split bounds (0.45 / [0.42,0.48] / [0.14,0.30]) and mixture weights "
            "(0.30/0.20/0.50) are explicit synthetic development assumptions, not site frequencies."
        ),
        "clue": (
            "Explicit opt-in host noisy room RH logger summary using lab.logger_sd_rh=0.02 "
            "plus time-resolved pure-water reference well pathcheck on 1 h..4 h bench windows"
        ),
        "affects": (
            "Bench open-well evaporation rate via UnifiedLabClock._step_evaporation at fixed 22.0 C "
            "(flux scales linearly with 1 - RH; edge wells evaporate ~1.15x faster than centre wells)"
        ),
    },
}

_HUMIDITY_SPEC_PROBLEMS = theta.check_specs(INERT_LAB_HUMIDITY_THETA_SPECS)
if _HUMIDITY_SPEC_PROBLEMS:
    raise AssertionError(f"Invalid INERT_LAB_HUMIDITY_THETA_SPECS: {'; '.join(_HUMIDITY_SPEC_PROBLEMS)}")


# Separate registration of measured humidity range, logger noise spec, and tri-state/design assumptions.
LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY: dict[str, Any] = {
    "fixture_version": HUMIDITY_FIXTURE_VERSION,
    "scope": {
        "kind": "host_lab_humidity_physics_and_observability_witness",
        "materials": ("pure_water", CALIBRATION_BEADS),
        "carrier_format": "microplate_96",
        "seed_partition": "dev_only",
        "temperature_fixed_c": FIXED_REFERENCE_TEMPERATURE_C,
        "shared_clock_or_evaporation_modified": False,
        "formal_inert_v2_or_budgets_modified": False,
        "visibility_or_scoring_contracts_modified": False,
        "rl_public_diagnostics_validated_here": False,
        "holdout_eval_bio_real_hardware_forbidden": True,
    },
    "measured_humidity_range": {
        "evidence": "measured",
        "indoor_rh_measured_range": [0.14, 0.70],
        "working_hours_below_40pct_rh": 0.42,
        "ashrae_design_rh": {"winter": "0.40 +- 0.10", "summer": "0.50 +- 0.05"},
        "source": str(theta.THETA_PARAMETERS[LAB_HUMIDITY_KEY]["source"]),
        "evaporation_reference_anchors": {
            "ref_loss_fraction_8h": {
                "value": float(pd.PARAMETERS["evaporation.ref_loss_fraction"].value),
                "evidence": str(pd.PARAMETERS["evaporation.ref_loss_fraction"].grade),
            },
            "magnus_saturation_vapour_pressure": {
                "evidence": str(pd.PARAMETERS["evaporation.magnus_a_hpa"].grade),
            },
            "edge_factor": {
                "value": float(pd.PARAMETERS["evaporation.edge_factor"].value),
                "evidence": str(pd.PARAMETERS["evaporation.edge_factor"].grade),
            },
            "ref_temperature_c": {
                "value": FIXED_REFERENCE_TEMPERATURE_C,
                "evidence": str(pd.PARAMETERS["evaporation.ref_temperature_c"].grade),
            },
            "ref_relative_humidity": {
                "value": REFERENCE_RELATIVE_HUMIDITY,
                "evidence": str(pd.PARAMETERS["evaporation.ref_relative_humidity"].grade),
            },
        },
    },
    "logger_noise_spec": {
        "parameter": LOGGER_SD_RH_KEY,
        "value": LOGGER_SD_RH,
        "unit": str(theta.CLUE_PARAMETERS[LOGGER_SD_RH_KEY]["unit"]),
        "evidence": str(theta.CLUE_PARAMETERS[LOGGER_SD_RH_KEY]["evidence"]),
        "source": str(theta.CLUE_PARAMETERS[LOGGER_SD_RH_KEY]["source"]),
    },
    "tristate_split_and_distribution_assumptions": {
        "parameter": LAB_HUMIDITY_KEY,
        "evidence": "assumption",
        "empirical_site_tristate_frequencies_available": False,
        "null_rh": {"value": REFERENCE_RELATIVE_HUMIDITY, "p": 0.30, "grade": "design"},
        "near_zero_rh": {"range": [0.42, 0.48], "p": 0.20, "grade": "assumption"},
        "active_rh": {"range": [0.14, 0.30], "p": 0.50, "grade": "assumption"},
        "frozen_dev_seeds": {"start": DEFAULT_HUMIDITY_DEV_SEEDS[0], "end_inclusive": DEFAULT_HUMIDITY_DEV_SEEDS[-1], "count": len(DEFAULT_HUMIDITY_DEV_SEEDS), "grade": "design"},
        "frozen_exposure_windows_s": {"values": list(DEFAULT_EXPOSURE_WINDOWS_S), "grade": "design"},
    },
    "public_interface_gap": {
        "lab_world_has_public_room_logger_entrypoint": False,
        "minimal_gap": (
            "Existing LabWorld.inspect() and public LabWorld entrypoints do not expose a noisy room "
            "humidity logger summary without reading private host accessors (lab_theta_value / "
            "slot_conditions). Without editing lab_world.py or visibility contracts, this witness "
            "retains an explicitly opt-in host-generated noisy summary using lab.logger_sd_rh=0.02 "
            "on a dedicated hash-derived stream and reports this minimal gap."
        ),
    },
}


def require_dev_seed(seed: object) -> int:
    """Validate that ``seed`` is strictly a non-negative integer in the ``dev`` seed partition.

    Intended to be invoked BEFORE constructing ``LabWorld``, ``UnifiedLabClock``, or any carriers.
    """
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError(f"Inert lab humidity witness requires a non-negative integer dev seed, got {seed!r}")
    split = str(theta.split_of(seed))
    if split != "dev":
        raise ValueError(
            f"Inert lab humidity witness accepts ONLY seed_split='dev', got {split!r} for seed {seed}; "
            "holdout, eval, and public partitions are rejected before construction"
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


def _check_exposure_segments(exposure_s: float, exposure_segments_s: Sequence[float] | None) -> tuple[float, ...]:
    total = _check_positive_finite(exposure_s, name="exposure_s")
    if exposure_segments_s is None:
        return (total,)
    if isinstance(exposure_segments_s, (str, bytes)) or not isinstance(exposure_segments_s, Sequence):
        raise TypeError("exposure_segments_s must be a non-empty sequence of positive durations or None")
    if not exposure_segments_s:
        raise ValueError("exposure_segments_s must not be empty")
    segs = tuple(_check_positive_finite(dt, name="exposure_segment_s") for dt in exposure_segments_s)
    if abs(sum(segs) - total) > 1e-9:
        raise ValueError(f"sum(exposure_segments_s)={sum(segs)} must equal exposure_s={total}")
    return segs


def sample_public_rh_logger_summary(
    true_relative_humidity: float,
    *,
    seed: int,
    enabled: bool = True,
    sampling_time_s: float = 0.0,
    channel_id: str = "bench_room_rh_logger",
) -> dict[str, Any]:
    """Generate an independently reproducible, noisy public room RH logger summary using ``lab.logger_sd_rh``.

    Contains ZERO hidden class, true parameter name/value, seed, owner_id, or ledger fields.
    When ``enabled=False``, returns an explicitly disabled public summary with ``None`` measurement
    without consuming or leaking any humidity information.
    """
    dev_seed = require_dev_seed(seed)
    if type(enabled) is not bool:
        raise ValueError("enabled must be a bool")
    clean_channel = _check_nonempty_str(channel_id, name="channel_id")
    if isinstance(sampling_time_s, bool) or not isinstance(sampling_time_s, (int, float)) or not isfinite(sampling_time_s) or sampling_time_s < 0.0:
        raise ValueError("sampling_time_s must be a finite nonnegative number")
    if not enabled:
        return {
            "enabled": False,
            "channel": clean_channel,
            "measured_relative_humidity": None,
            "logger_sd_rh": LOGGER_SD_RH,
            "reference_temperature_c": FIXED_REFERENCE_TEMPERATURE_C,
            "sampling_time_s": None,
            "unit": "1",
        }
    if isinstance(true_relative_humidity, bool) or not isinstance(true_relative_humidity, (int, float)) or not isfinite(true_relative_humidity):
        raise ValueError("true_relative_humidity must be a finite number in [0.0, 1.0]")
    rh_val = float(true_relative_humidity)
    if not (0.0 <= rh_val <= 1.0):
        raise ValueError(f"true_relative_humidity must lie in [0.0, 1.0], got {rh_val}")

    rng = lm.rng_for(dev_seed, ("inert_lab_humidity_dev", "room_rh_logger", clean_channel), LOGGER_SD_RH_KEY)
    noisy = rh_val + rng.gauss(0.0, LOGGER_SD_RH)
    clamped = min(1.0, max(0.0, noisy))
    return {
        "enabled": True,
        "channel": clean_channel,
        "measured_relative_humidity": round(clamped, 4),
        "logger_sd_rh": LOGGER_SD_RH,
        "reference_temperature_c": FIXED_REFERENCE_TEMPERATURE_C,
        "sampling_time_s": float(sampling_time_s),
        "unit": "1",
    }


def _pair_pathcheck_sigma_cm(*, noise_sd_od: float, flashes: int) -> float:
    """Theoretical 1-sigma noise of (path_before - path_after) from two native water-peak pathchecks."""
    k_water = float(READER_MODEL_PARAMETERS["pathcheck.water_k_per_cm"]["value"])
    od_sd = float(noise_sd_od) * flash_noise_factor(flashes)
    single_path_sd_cm = sqrt(2.0) * od_sd / k_water
    return sqrt(2.0) * single_path_sd_cm


def estimate_evaporation_from_public_reads(
    read_before: Mapping[str, Any],
    read_after: Mapping[str, Any],
    *,
    wells: Sequence[str] = (DEFAULT_EDGE_WATER_REF_WELL, DEFAULT_CENTRE_WATER_REF_WELL, DEFAULT_SHALLOW_WATER_WELL),
    well_area_mm2: float = DEFAULT_WELL_AREA_MM2,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    detectability_snr_threshold: float = 2.0,
) -> dict[str, Any]:
    """Infer pure-water reference-well net path/volume loss from public ``read_before`` and ``read_after`` ONLY.

    Never reads host truth, ``lab_theta``, or clock water ledgers. Strictly refuses to fabricate
    evaporation estimates for dried-out (``empty``), saturated, missing-``pathcheck``, or zero-depth wells,
    and explicitly flags weak signals whose SNR falls below ``detectability_snr_threshold``.
    """
    area = _check_positive_finite(well_area_mm2, name="well_area_mm2")
    if isinstance(noise_sd_od, bool) or not isinstance(noise_sd_od, (int, float)) or not isfinite(noise_sd_od) or noise_sd_od < 0.0:
        raise ValueError("noise_sd_od must be finite and nonnegative")
    if type(flashes) is not int or not (FLASH_RANGE[0] <= flashes <= FLASH_RANGE[1]):
        raise ValueError(f"flashes must be an integer in {FLASH_RANGE}")
    snr_thresh = _check_positive_finite(detectability_snr_threshold, name="detectability_snr_threshold")

    pair_sigma_cm = _pair_pathcheck_sigma_cm(noise_sd_od=float(noise_sd_od), flashes=flashes)

    def _index(receipt: Mapping[str, Any]) -> dict[str, Mapping[str, Any]] | None:
        if not isinstance(receipt, Mapping) or receipt.get("status") != "completed":
            return None
        rows = receipt.get("measurements")
        if not isinstance(rows, Sequence):
            return None
        return {str(r["well"]): r for r in rows if isinstance(r, Mapping) and "well" in r}

    before_map = _index(read_before)
    after_map = _index(read_after)
    if before_map is None or after_map is None:
        return {
            "status": "unmeasurable_incomplete_reads",
            "pair_pathcheck_sigma_cm": round(pair_sigma_cm, 6),
            "wells": {},
        }

    per_well: dict[str, dict[str, Any]] = {}
    any_dried = False
    for wname in wells:
        b_row = before_map.get(wname)
        a_row = after_map.get(wname)
        if b_row is None or a_row is None:
            per_well[wname] = {
                "status": "unmeasurable_missing_well",
                "measurable": False,
                "dried_out": False,
                "before_path_cm": None,
                "after_path_cm": None,
                "delta_path_cm": None,
                "estimated_evaporated_ul": None,
                "estimated_snr": None,
                "weak_signal_below_noise": None,
            }
            continue

        b_status = str(b_row.get("status"))
        a_status = str(a_row.get("status"))
        if a_status == "empty":
            any_dried = True
            per_well[wname] = {
                "status": "dried_out_empty",
                "measurable": False,
                "dried_out": True,
                "before_status": b_status,
                "after_status": a_status,
                "before_path_cm": b_row.get("path_length_cm"),
                "after_path_cm": None,
                "delta_path_cm": None,
                "estimated_evaporated_ul": None,
                "estimated_snr": None,
                "weak_signal_below_noise": None,
            }
            continue
        if b_status != "ok" or a_status != "ok":
            per_well[wname] = {
                "status": f"unmeasurable_well_status(before={b_status},after={a_status})",
                "measurable": False,
                "dried_out": False,
                "before_status": b_status,
                "after_status": a_status,
                "before_path_cm": b_row.get("path_length_cm"),
                "after_path_cm": a_row.get("path_length_cm"),
                "delta_path_cm": None,
                "estimated_evaporated_ul": None,
                "estimated_snr": None,
                "weak_signal_below_noise": None,
            }
            continue

        b_path = b_row.get("path_length_cm")
        a_path = a_row.get("path_length_cm")
        if b_path is None or a_path is None:
            per_well[wname] = {
                "status": "unmeasurable_no_pathcheck",
                "measurable": False,
                "dried_out": False,
                "before_path_cm": float(b_path) if b_path is not None else None,
                "after_path_cm": float(a_path) if a_path is not None else None,
                "delta_path_cm": None,
                "estimated_evaporated_ul": None,
                "estimated_snr": None,
                "weak_signal_below_noise": None,
            }
            continue

        b_f = float(b_path)
        a_f = float(a_path)
        if not isfinite(b_f) or not isfinite(a_f) or b_f <= 0.0 or a_f <= 0.0:
            per_well[wname] = {
                "status": "unmeasurable_zero_depth",
                "measurable": False,
                "dried_out": a_f <= 0.0,
                "before_path_cm": b_f,
                "after_path_cm": a_f,
                "delta_path_cm": None,
                "estimated_evaporated_ul": None,
                "estimated_snr": None,
                "weak_signal_below_noise": None,
            }
            if a_f <= 0.0:
                any_dried = True
            continue

        delta_cm = b_f - a_f
        est_evap_ul = delta_cm * 10.0 * area
        snr = (delta_cm / pair_sigma_cm) if pair_sigma_cm > 0.0 else (float("inf") if delta_cm > 0.0 else 0.0)
        weak = bool(pair_sigma_cm > 0.0 and abs(snr) < snr_thresh)
        per_well[wname] = {
            "status": "weak_below_noise" if weak else "ok",
            "measurable": True,
            "dried_out": False,
            "before_path_cm": b_f,
            "after_path_cm": a_f,
            "delta_path_cm": round(delta_cm, 6),
            "estimated_evaporated_ul": round(est_evap_ul, 4),
            "estimated_snr": round(snr, 4) if isfinite(snr) else None,
            "weak_signal_below_noise": weak,
        }

    return {
        "status": "ok_with_dried_wells" if any_dried else "ok",
        "any_well_dried_out": any_dried,
        "pair_pathcheck_sigma_cm": round(pair_sigma_cm, 6),
        "detectability_snr_threshold": snr_thresh,
        "wells": per_well,
    }


@dataclass(frozen=True)
class InertLabHumidityWitnessResult:
    """Strictly split public observations vs host-only truth for one lab humidity witness run."""

    seed: int
    seed_split: str
    exposure_s: float
    public: dict[str, Any]
    host_truth: dict[str, Any]


def build_lab_humidity_world(
    seed: int,
    *,
    rh_override: str | float | None = None,
    bead_source_volume_ul: float = DEFAULT_BEAD_SOURCE_VOLUME_UL,
    target_beads_per_ul: float = DEFAULT_TARGET_BEADS_PER_UL,
    shallow_water_volume_ul: float = DEFAULT_SHALLOW_WATER_VOLUME_UL,
    ref_water_volume_ul: float = DEFAULT_REF_WATER_VOLUME_UL,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
) -> tuple[LabWorld, Carrier, WorldAbsorbanceReaderAdapter, theta.Theta]:
    """Construct the dev-only lab humidity ``LabWorld`` with temperature fixed at ``22.0 C``.

    Rejects non-dev partitions BEFORE constructing ``UnifiedLabClock``, ``LabWorld``, or carriers.
    """
    dev_seed = require_dev_seed(seed)
    src_vol = _check_positive_finite(bead_source_volume_ul, name="bead_source_volume_ul")
    shallow_vol = _check_positive_finite(shallow_water_volume_ul, name="shallow_water_volume_ul")
    ref_vol = _check_positive_finite(ref_water_volume_ul, name="ref_water_volume_ul")
    if isinstance(target_beads_per_ul, bool) or not isinstance(target_beads_per_ul, (int, float)) or not isfinite(target_beads_per_ul) or target_beads_per_ul < 0.0:
        raise ValueError("target_beads_per_ul must be a finite nonnegative number")
    beads_per_ul = float(target_beads_per_ul)
    if isinstance(noise_sd_od, bool) or not isinstance(noise_sd_od, (int, float)) or not isfinite(noise_sd_od) or noise_sd_od < 0.0:
        raise ValueError("noise_sd_od must be a finite nonnegative number")

    clock = UnifiedLabClock(seed=dev_seed, content_history="event_settled", inert_bead_resuspension=True)
    world = LabWorld(
        world_id=f"inert_lab_humidity_dev_{dev_seed}",
        slots=(("bench", "assay"),),
        seed=dev_seed,
        clock=clock,
        lineage="internal",
    )

    # Lock room temperature strictly at 22.0 C; only room relative humidity varies.
    overrides: dict[str, Any] = {LAB_TEMPERATURE_KEY: FIXED_REFERENCE_TEMPERATURE_C}
    if rh_override is not None:
        overrides[LAB_HUMIDITY_KEY] = rh_override
    lab_th = world.configure_lab_theta(
        INERT_LAB_HUMIDITY_THETA_SPECS,
        overrides=overrides,
        broadcast_ambient=True,
    )

    total_beads = src_vol * beads_per_ul
    if total_beads > 0.0:
        a1_well = Well(
            src_vol,
            0.0,
            components=ss.components({CALIBRATION_BEADS: ss.state(CALIBRATION_BEADS, total_beads, suspended=1.0, profile=(0.5, 0.5))}),
        )
    else:
        a1_well = Well(src_vol, 0.0)

    plate = Carrier.from_format(
        "plate-bench",
        "microplate_96",
        wells={
            DEFAULT_BEAD_SOURCE_WELL: a1_well,
            DEFAULT_SHALLOW_WATER_WELL: Well(shallow_vol, 0.0),
            DEFAULT_CENTRE_WATER_REF_WELL: Well(ref_vol, 0.0),
            DEFAULT_EDGE_WATER_REF_WELL: Well(ref_vol, 0.0),
        },
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
        well_capacity_ul=DEFAULT_WELL_CAPACITY_UL,
        plate_type="clear_ps",
        seal="none",
        optical_components=(CALIBRATION_BEADS,),
        label="inert-lab-humidity-bench-plate",
        public_meta={
            "role": "bench_evaporation_witness",
            "reference_wells": [DEFAULT_EDGE_WATER_REF_WELL, DEFAULT_CENTRE_WATER_REF_WELL, DEFAULT_SHALLOW_WATER_WELL],
        },
    )
    world.register_carrier(plate, ("bench", "assay"))
    reader = WorldAbsorbanceReaderAdapter.register_in(
        world,
        "reader",
        seed=f"{dev_seed}:reader",
        timed=True,
        parameters={"noise_sd_od": float(noise_sd_od)},
    )
    return world, plate, reader, lab_th


def run_inert_lab_humidity_witness(
    seed: int,
    *,
    exposure_s: float = FOUR_HOUR_WINDOW_S,
    exposure_segments_s: Sequence[float] | None = None,
    rh_override: str | float | None = None,
    enable_public_rh_logger: bool = True,
    bead_source_volume_ul: float = DEFAULT_BEAD_SOURCE_VOLUME_UL,
    target_beads_per_ul: float = DEFAULT_TARGET_BEADS_PER_UL,
    shallow_water_volume_ul: float = DEFAULT_SHALLOW_WATER_VOLUME_UL,
    ref_water_volume_ul: float = DEFAULT_REF_WATER_VOLUME_UL,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    pathcheck: bool = True,
) -> InertLabHumidityWitnessResult:
    """Run one end-to-end inert ``lab.room_relative_humidity`` host witness on a ``dev`` seed.

    Rejects non-dev partitions BEFORE constructing ``LabWorld`` or ``UnifiedLabClock``.
    """
    dev_seed = require_dev_seed(seed)
    segments = _check_exposure_segments(exposure_s, exposure_segments_s)
    total_exposure_s = float(exposure_s)
    if type(enable_public_rh_logger) is not bool:
        raise ValueError("enable_public_rh_logger must be a bool")
    if type(flashes) is not int or not (FLASH_RANGE[0] <= flashes <= FLASH_RANGE[1]):
        raise ValueError(f"flashes must be an integer in {FLASH_RANGE}")
    if type(pathcheck) is not bool:
        raise ValueError("pathcheck must be a bool")

    world, plate, reader, lab_th = build_lab_humidity_world(
        dev_seed,
        rh_override=rh_override,
        bead_source_volume_ul=bead_source_volume_ul,
        target_beads_per_ul=target_beads_per_ul,
        shallow_water_volume_ul=shallow_water_volume_ul,
        ref_water_volume_ul=ref_water_volume_ul,
        noise_sd_od=noise_sd_od,
    )

    true_temp_c = float(world.lab_theta_value(LAB_TEMPERATURE_KEY))
    true_rh = float(world.lab_theta_value(LAB_HUMIDITY_KEY))
    true_rh_cls = str(lab_th.cls(LAB_HUMIDITY_KEY))
    slot_cond = world.slot_conditions(("bench", "assay"))
    if true_temp_c != FIXED_REFERENCE_TEMPERATURE_C or slot_cond.temperature_c != FIXED_REFERENCE_TEMPERATURE_C:
        raise AssertionError(
            f"Temperature must stay fixed at {FIXED_REFERENCE_TEMPERATURE_C} C, got {true_temp_c} / {slot_cond.temperature_c}"
        )
    if slot_cond.relative_humidity != true_rh:
        raise AssertionError(f"Slot RH {slot_cond.relative_humidity} != lab theta RH {true_rh}")

    # Initial public snapshot and optional opt-in noisy room logger summary (zero hidden fields).
    world_inspect_before = world.inspect()
    rh_logger_summary = sample_public_rh_logger_summary(
        true_rh,
        seed=dev_seed,
        enabled=enable_public_rh_logger,
        sampling_time_s=0.0,
    )

    ref_wells = [DEFAULT_EDGE_WATER_REF_WELL, DEFAULT_CENTRE_WATER_REF_WELL, DEFAULT_SHALLOW_WATER_WELL]
    all_wells = [DEFAULT_BEAD_SOURCE_WELL, *ref_wells]
    init_vols = {w: float(plate.plate.wells[w].volume_ul) for w in all_wells}
    init_total_vol = sum(init_vols.values())
    init_total_beads = float(plate.plate.wells[DEFAULT_BEAD_SOURCE_WELL].amount(CALIBRATION_BEADS))

    def _perform_read() -> dict[str, Any]:
        reader.open_tray()
        world.move_carrier("plate-bench", ("reader", READER_SLOT_ID))
        reader.close_tray()
        acc = reader.start_read(DEFAULT_WAVELENGTH_NM, ref_wells, flashes=flashes, pathcheck=pathcheck)
        world.step_to_next_deadline()
        rec = reader.read_result(acc["job_id"])
        reader.open_tray()
        world.move_carrier("plate-bench", ("bench", "assay"))
        reader.close_tray()
        return rec

    read_before = _perform_read()

    # Bench exposure (single step or explicit segments for clock segmentation equivalence).
    for dt in segments:
        world.advance_by(dt)

    read_after = _perform_read()
    world.check_invariants()
    world_inspect_after = world.inspect()

    public_evap_est = estimate_evaporation_from_public_reads(
        read_before,
        read_after,
        wells=ref_wells,
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
        noise_sd_od=float(noise_sd_od),
        flashes=flashes,
    )

    # Host-only committed grid state, water ledger & conservation audit (paired at identical committed tick).
    final_vols = {w: float(plate.plate.wells[w].volume_ul) for w in all_wells}
    final_beads = float(plate.plate.wells[DEFAULT_BEAD_SOURCE_WELL].amount(CALIBRATION_BEADS))
    with world.clock.settled(plate.plate, all_wells) as settled_wells:
        settled_preview_vols = {w: float(settled_wells[w].volume_ul) for w in all_wells}

    plate_ledger = world.clock.ledger()["plates"]["plate-bench"]
    evap_by_well = {w: float(plate_ledger["evaporated_ul"].get(w, 0.0)) for w in all_wells}
    total_evap = sum(evap_by_well.values())
    final_total_vol = sum(final_vols.values())
    vol_residual = abs((final_total_vol + total_evap) - init_total_vol)
    beads_residual = abs(final_beads - init_total_beads)

    a1_final_vol = final_vols[DEFAULT_BEAD_SOURCE_WELL]
    a1_final_conc = (final_beads / a1_final_vol) if a1_final_vol > 0.0 else None
    a1_conc_drift_frac = (
        ((a1_final_conc / float(target_beads_per_ul)) - 1.0)
        if (a1_final_conc is not None and float(target_beads_per_ul) > 0.0)
        else None
    )
    edge_centre_ratio = (
        evap_by_well[DEFAULT_EDGE_WATER_REF_WELL] / evap_by_well[DEFAULT_CENTRE_WATER_REF_WELL]
        if evap_by_well[DEFAULT_CENTRE_WATER_REF_WELL] > 0.0
        else None
    )

    public_view = {
        "fixture_version": HUMIDITY_FIXTURE_VERSION,
        "seed_split": "dev",
        "exposure_s": total_exposure_s,
        "reference_temperature_c": FIXED_REFERENCE_TEMPERATURE_C,
        "world_inspect_before": world_inspect_before,
        "public_rh_logger": rh_logger_summary,
        "read_before": read_before,
        "read_after": read_after,
        "public_evaporation_estimate": public_evap_est,
        "world_inspect_after": world_inspect_after,
    }
    host_view = {
        "fixture_version": HUMIDITY_FIXTURE_VERSION,
        "seed": dev_seed,
        "seed_split": "dev",
        "exposure_s": total_exposure_s,
        "exposure_segments_s": list(segments),
        "true_temperature_c": true_temp_c,
        "true_relative_humidity": true_rh,
        "humidity_class": true_rh_cls,
        "flux_ratio_vs_reference_rh": (1.0 - true_rh) / (1.0 - REFERENCE_RELATIVE_HUMIDITY),
        "initial_volumes_ul": init_vols,
        "final_volumes_ul": final_vols,
        "settled_preview_volumes_ul": settled_preview_vols,
        "evaporated_ul": evap_by_well,
        "total_evaporated_ul": total_evap,
        "edge_to_centre_evap_ratio": edge_centre_ratio,
        "bead_source_final_beads_per_ul": a1_final_conc,
        "bead_source_conc_drift_frac": a1_conc_drift_frac,
        "shallow_well_dried_out": final_vols[DEFAULT_SHALLOW_WATER_WELL] == 0.0,
        "conservation": {
            "initial_total_volume_ul": init_total_vol,
            "final_total_volume_ul": final_total_vol,
            "total_evaporated_ul": total_evap,
            "volume_residual_ul": vol_residual,
            "volume_conserved": vol_residual <= 1e-9,
            "initial_beads": init_total_beads,
            "final_beads": final_beads,
            "beads_residual": beads_residual,
            "beads_conserved": beads_residual <= 1e-6,
        },
        "world_truth": world.truth(),
        "evidence_and_scope": deepcopy(LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY),
    }
    return InertLabHumidityWitnessResult(
        seed=dev_seed,
        seed_split="dev",
        exposure_s=total_exposure_s,
        public=public_view,
        host_truth=host_view,
    )


def summarize_humidity_dev_cohort(
    seeds: Sequence[int] = DEFAULT_HUMIDITY_DEV_SEEDS,
) -> dict[str, Any]:
    """Summarize tri-state ``lab.room_relative_humidity`` coverage across the frozen dev seed block ``340..387``."""
    counts: dict[str, int] = {cls: 0 for cls in theta.CLASSES}
    seeds_by_cls: dict[str, list[int]] = {cls: [] for cls in theta.CLASSES}
    vals_by_cls: dict[str, list[float]] = {cls: [] for cls in theta.CLASSES}
    logger_errors: list[float] = []
    for raw_s in seeds:
        s = require_dev_seed(raw_s)
        drawn = theta.sample_for(s, "lab:world", INERT_LAB_HUMIDITY_THETA_SPECS)
        cls = str(drawn.cls(LAB_HUMIDITY_KEY))
        val = float(drawn.value(LAB_HUMIDITY_KEY))
        counts[cls] += 1
        seeds_by_cls[cls].append(s)
        vals_by_cls[cls].append(val)
        summary = sample_public_rh_logger_summary(val, seed=s, enabled=True)
        logger_errors.append(float(summary["measured_relative_humidity"]) - val)
    n = len(logger_errors)
    mean_err = sum(logger_errors) / n if n else 0.0
    sd_err = sqrt(sum((e - mean_err) ** 2 for e in logger_errors) / (n - 1)) if n > 1 else 0.0
    return {
        "fixture_version": HUMIDITY_FIXTURE_VERSION,
        "owner_id": "lab:world",
        "total_seeds": n,
        "class_counts": counts,
        "class_seeds": seeds_by_cls,
        "observed_bounds_rh": {
            cls: ([round(min(vs), 6), round(max(vs), 6)] if vs else None)
            for cls, vs in vals_by_cls.items()
        },
        "logger_empirical_error": {
            "mean": round(mean_err, 5),
            "sample_sd": round(sd_err, 5),
            "configured_sd": LOGGER_SD_RH,
        },
        "evidence_and_scope": deepcopy(LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY),
    }


__all__ = [
    "DEFAULT_BEAD_SOURCE_VOLUME_UL",
    "DEFAULT_BEAD_SOURCE_WELL",
    "DEFAULT_CENTRE_WATER_REF_WELL",
    "DEFAULT_EDGE_WATER_REF_WELL",
    "DEFAULT_EXPOSURE_WINDOWS_S",
    "DEFAULT_HUMIDITY_DEV_SEEDS",
    "DEFAULT_PATHCHECK_FLASHES",
    "DEFAULT_READER_NOISE_SD_OD",
    "DEFAULT_REF_WATER_VOLUME_UL",
    "DEFAULT_SHALLOW_WATER_VOLUME_UL",
    "DEFAULT_SHALLOW_WATER_WELL",
    "DEFAULT_TARGET_BEADS_PER_UL",
    "DEFAULT_WAVELENGTH_NM",
    "DEFAULT_WELL_AREA_MM2",
    "DEFAULT_WELL_CAPACITY_UL",
    "FIXED_REFERENCE_TEMPERATURE_C",
    "FOUR_HOUR_WINDOW_S",
    "FROZEN_HUMIDITY_CONTROL_ROUNDS",
    "FROZEN_NATURAL_REPRESENTATIVE_SEEDS",
    "HUMIDITY_FIXTURE_VERSION",
    "INERT_LAB_HUMIDITY_THETA_SPECS",
    "InertLabHumidityWitnessResult",
    "LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY",
    "LAB_HUMIDITY_KEY",
    "LAB_TEMPERATURE_KEY",
    "LOGGER_SD_RH",
    "LOGGER_SD_RH_KEY",
    "ONE_HOUR_WINDOW_S",
    "REFERENCE_RELATIVE_HUMIDITY",
    "SHORT_WINDOW_S",
    "build_lab_humidity_world",
    "estimate_evaporation_from_public_reads",
    "require_dev_seed",
    "run_inert_lab_humidity_witness",
    "sample_public_rh_logger_summary",
    "summarize_humidity_dev_cohort",
]
