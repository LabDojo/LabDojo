"""Physical coexistence witness for inert ``lab`` humidity and ``consumable`` wetting in one ``LabWorld``.

Scope boundary (explicit):
- Pre-diagnostic physical & observability witness running BOTH ``lab.room_relative_humidity``
  (via ``LabWorld.configure_lab_theta``) and ``consumable.plate_meniscus_mm`` (via
  ``world_inert_wetting.register_wetting_lot`` + ``build_lot_bound_inert_plate``) simultaneously
  inside ONE real ``LabWorld`` per arm across a paired 2x2 factorial design on frozen ``dev``
  seeds ``484..531``.
- Depends ONLY on published ``world_inert_wetting``, ``world_inert_lab_humidity``, ``LabWorld``,
  ``UnifiedLabClock``, ``WorldAbsorbanceReaderAdapter``, ``plate_devices``, ``sample_state``,
  ``world_deadlines``, and ``theta``. Does NOT import or depend on any public RL diagnostic
  interface candidate.
- Uses ONLY fixed ``22.0 C``, pure water, synthetic ``inert_ps_calibration_beads``, and
  pre-registered empty ``microplate_96`` carriers. Shared physics, parameter registries, legacy
  tasks, formal CLI/MCP, scoring, and historical replay are strictly untouched.

Public-frame provenance boundary (explicit):
- Public ``WorldAbsorbanceReaderAdapter.read_result()`` frames do NOT carry a globally unique
  run UUID or cryptographic signature. Dual-frame checks in ``decompose_coexistence_from_public_reads``
  (same ``plate_id`` / ``device_id`` / ``slot``, distinct completed ``job_id``, matching mode /
  wavelength / requested wells, no duplicate rows, strictly ordered non-overlapping acquisition
  windows, and per-well ``read_time_s`` inside each frame's window) are necessary structural
  consistency gates, NOT authenticity proofs against recomputed/spliced frames.
- Same-carrier-lot and same-session authenticity MUST be supplied by the trusted host harness
  (here ``run_coexistence_arm``, which retains direct single-``LabWorld`` object custody of
  ``plate-assay``, ``reader``, and private ``world.carrier_lot_id("plate-assay")`` binding).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite, sqrt
from typing import Any

from labdojo.simulator import plate_devices as pd
from labdojo.simulator import sample_state as ss
from labdojo.simulator import theta
from labdojo.simulator import world_inert_lab_humidity as wilh
from labdojo.simulator import world_inert_wetting as wiw
from labdojo.simulator.absorbance_reader import (
    FLASH_RANGE,
    MODEL_PARAMETERS as READER_MODEL_PARAMETERS,
    Well,
    flash_noise_factor,
)
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.sample_state import CALIBRATION_BEADS
from labdojo.simulator.unified_lab_clock import UnifiedLabClock
from labdojo.simulator.world_deadlines import seconds_to_us
from labdojo.simulator.world_reader_adapter import (
    READER_SLOT_ID,
    WorldAbsorbanceReaderAdapter,
)


COEXISTENCE_FIXTURE_VERSION: str = "world-inert-reference-coexistence-1"

# Pre-frozen unused dev seed block strictly disjoint from earlier cohorts:
# 100..291 (tristate/mix/fault), 292..339 (wetting), 340..387 (lab humidity),
# 388..435 (wetting diagnostic), 436..483 (humidity diagnostic), 560..607 (mix-timing).
DEFAULT_COEXISTENCE_DEV_SEEDS: tuple[int, ...] = tuple(range(484, 532))

# Reuse existing observation windows from world_inert_lab_humidity: 600 s and 4 h (14400 s).
DEFAULT_COEXISTENCE_WINDOWS_S: tuple[float, ...] = (
    wilh.SHORT_WINDOW_S,
    wilh.FOUR_HOUR_WINDOW_S,
)

# Existing fixed constants and previously frozen explicit representative values ONLY.
FIXED_REFERENCE_TEMPERATURE_C: float = wilh.FIXED_REFERENCE_TEMPERATURE_C
NOMINAL_RH: float = wilh.REFERENCE_RELATIVE_HUMIDITY  # 0.45 (existing reference baseline)
ACTIVE_RH: float = 0.14  # frozen active_dry in world_inert_lab_humidity.FROZEN_HUMIDITY_CONTROL_ROUNDS
ZERO_MENISCUS_MM: float = 0.0  # null in world_inert_wetting.INERT_WETTING_THETA_SPECS
ACTIVE_MENISCUS_MM: float = 0.80  # frozen TCPS representative inside active [0.40, 1.20]

DEFAULT_WELL_AREA_MM2: float = wiw.DEFAULT_WELL_AREA_MM2  # 32.0 mm^2
DEFAULT_WELL_CAPACITY_UL: float = wiw.DEFAULT_WELL_CAPACITY_UL  # 300.0 uL
DEFAULT_SOURCE_VOLUME_UL: float = wiw.DEFAULT_SOURCE_VOLUME_UL  # 260.0 uL
DEFAULT_SAMPLE_TRANSFER_VOLUME_UL: float = wiw.DEFAULT_SAMPLE_TRANSFER_VOLUME_UL  # 100.0 uL
DEFAULT_REF_WATER_VOLUME_UL: float = wilh.DEFAULT_REF_WATER_VOLUME_UL  # 100.0 uL
DEFAULT_SHALLOW_WATER_VOLUME_UL: float = wilh.DEFAULT_SHALLOW_WATER_VOLUME_UL  # 16.0 uL
DEFAULT_TARGET_BEADS_PER_UL: float = wiw.DEFAULT_TARGET_BEADS_PER_UL  # 20.0 beads/uL
DEFAULT_ASPIRATE_HEIGHT_MM: float = 1.5
DEFAULT_READER_NOISE_SD_OD: float = wiw.DEFAULT_READER_NOISE_SD_OD  # 0.0025
DEFAULT_PATHCHECK_FLASHES: int = wiw.DEFAULT_PATHCHECK_FLASHES  # 200
DEFAULT_WAVELENGTH_NM: int = wiw.DEFAULT_WAVELENGTH_NM  # 450

EDGE_WATER_REF_WELL: str = wilh.DEFAULT_EDGE_WATER_REF_WELL  # H12 (100 uL edge)
CENTRE_WATER_REF_WELL: str = wilh.DEFAULT_CENTRE_WATER_REF_WELL  # D6 (100 uL centre)
SHALLOW_WATER_WELL: str = wilh.DEFAULT_SHALLOW_WATER_WELL  # A3 (16 uL shallow qualitative control)
SAMPLE_BEAD_WELL: str = wiw.DEFAULT_SAMPLE_WELL  # A1 (100 uL transferred PS beads)
SOURCE_BEAD_WELL: str = wiw.DEFAULT_SOURCE_WELL  # A1 on plate-src
READ_WELL_SEQUENCE: tuple[str, ...] = (
    EDGE_WATER_REF_WELL,
    CENTRE_WATER_REF_WELL,
    SHALLOW_WATER_WELL,
    SAMPLE_BEAD_WELL,
)
PRIMARY_WATER_REF_WELLS: tuple[str, ...] = (EDGE_WATER_REF_WELL, CENTRE_WATER_REF_WELL)
QUALITATIVE_SHALLOW_WELLS: frozenset[str] = frozenset((SHALLOW_WATER_WELL,))
POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS: tuple[str, ...] = (
    "inferred_meniscus_mm",
    "inferred_sample_path_cm",
    "pathcheck_corrected_beads_per_ul",
    "uncorrected_beads_per_ul",
    "water_ref_path_length_cm",
    "nominal_path_cm",
    "reference_nominal_path_cm",
)

COEXISTENCE_ARMS: tuple[dict[str, Any], ...] = (
    {
        "arm_id": "nominal_rh__zero_meniscus",
        "rh_level": "nominal",
        "meniscus_level": "zero",
        "rh_value": NOMINAL_RH,
        "meniscus_mm": ZERO_MENISCUS_MM,
    },
    {
        "arm_id": "nominal_rh__active_meniscus",
        "rh_level": "nominal",
        "meniscus_level": "active",
        "rh_value": NOMINAL_RH,
        "meniscus_mm": ACTIVE_MENISCUS_MM,
    },
    {
        "arm_id": "active_rh__zero_meniscus",
        "rh_level": "active",
        "meniscus_level": "zero",
        "rh_value": ACTIVE_RH,
        "meniscus_mm": ZERO_MENISCUS_MM,
    },
    {
        "arm_id": "active_rh__active_meniscus",
        "rh_level": "active",
        "meniscus_level": "active",
        "rh_value": ACTIVE_RH,
        "meniscus_mm": ACTIVE_MENISCUS_MM,
    },
)
ARM_BY_ID: dict[str, dict[str, Any]] = {str(a["arm_id"]): a for a in COEXISTENCE_ARMS}

PROVENANCE_BOUNDARY_NOTE: str = (
    "Public WorldAbsorbanceReaderAdapter receipts lack a globally unique cryptographic run or "
    "carrier-lot identity; dual-frame checks (same plate_id/device_id/slot, distinct completed "
    "job_id, matching mode/wavelength/wells, unique rows, non-overlapping ordered windows and "
    "in-window per-well read_time_s) are structural consistency gates, not authenticity proofs. "
    "Same-carrier-lot and same-acquisition binding MUST be guaranteed by the trusted host harness "
    "(single LabWorld session custody and private world.carrier_lot_id binding, or an opaque "
    "host-minted custody token when serializing frames)."
)

COEXISTENCE_EVIDENCE_AND_SCOPE_REGISTRY: dict[str, Any] = {
    "fixture_version": COEXISTENCE_FIXTURE_VERSION,
    "scope": {
        "kind": "pre_diagnostic_coexistence_physics_witness_only",
        "materials": ("pure_water", CALIBRATION_BEADS),
        "carrier_format": "microplate_96",
        "seed_partition": "dev_only",
        "frozen_dev_seeds": [DEFAULT_COEXISTENCE_DEV_SEEDS[0], DEFAULT_COEXISTENCE_DEV_SEEDS[-1]],
        "frozen_windows_s": list(DEFAULT_COEXISTENCE_WINDOWS_S),
        "temperature_fixed_c": FIXED_REFERENCE_TEMPERATURE_C,
        "depends_on_in_review_rl_diagnostics": False,
        "shared_physics_or_registry_modified": False,
        "formal_tasks_cli_scoring_replay_modified": False,
        "holdout_real_samples_real_hardware_forbidden": True,
    },
    "inherited_evidence_grades": {
        "lab_humidity_measured_range": deepcopy(wilh.LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY["measured_humidity_range"]),
        "lab_logger_noise_spec": deepcopy(wilh.LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY["logger_noise_spec"]),
        "lab_tristate_assumptions": deepcopy(
            wilh.LAB_HUMIDITY_EVIDENCE_AND_SCOPE_REGISTRY["tristate_split_and_distribution_assumptions"]
        ),
        "consumable_wetting_assumptions": deepcopy(
            wiw.WETTING_EVIDENCE_AND_SCOPE_REGISTRY["uncalibrated_assumptions_and_design"]
        ),
        "four_arm_factorial_design": {
            "evidence": "design",
            "nominal_rh": NOMINAL_RH,
            "active_rh": ACTIVE_RH,
            "zero_meniscus_mm": ZERO_MENISCUS_MM,
            "active_meniscus_mm": ACTIVE_MENISCUS_MM,
            "note": (
                "Representative factorial levels reuse previously frozen values without upgrading "
                "assumption/design grades to measured."
            ),
        },
    },
    "provenance_and_authenticity_boundary": {
        "public_frames_have_globally_unique_identity": False,
        "trusted_host_binding_required": True,
        "note": PROVENANCE_BOUNDARY_NOTE,
    },
    "identifiability_and_attribution_limits": {
        "identifiable_components": (
            "1) Initial concave meniscus h_meniscus from t0 read_before pathcheck on deep 100 uL "
            "pure-water wells (H12, D6), invariant to room RH up to post-start micro-evaporation; "
            "2) Subsequent net evaporation delta_V from two-timepoint pathcheck difference L(t0) - L(t1) "
            "on non-dewetted deep 100 uL wells (static meniscus cancels identically) over 4 h windows; "
            "3) Room RH at t=0 via opt-in noisy public_rh_logger (lab.logger_sd_rh=0.02), independent of meniscus; "
            "4) Post-exposure A1 concentration via A1's own direct sample_path_length_cm and H12 450 nm blank OD."
        ),
        "coupled_and_unidentifiable_limits": (
            "1) Single-timepoint pathcheck L(t1) is algebraically confounded (1 equation in 2 unknowns: "
            "V_evap(t1; RH) + 0.5*A*h = const); simultaneous inversion from read_after alone is refused, "
            "and post-exposure A1 omits single-frame meniscus and post-evaporation H12 path estimates; "
            "2) Short-window (600 s) optical pathcheck difference is buried in ~1.99 uL pair noise; "
            "3) On A1 (100 uL PS bead well), concave meniscus + evaporation create a nonlinear OD cross-term "
            "A_450(t) = (eps*N / 10A) * (1 - 0.5*A*h / V(t)); "
            "4) Shallow 16 uL A3 is strictly a qualitative dewetting/dry-out negative control: quantitative "
            "evaporation is refused even if a positive noise tail exceeds 2*sigma (never consulting host truth), "
            "and any well hitting the post-exposure public noise floor, zero depth, dewetting, or dry-out "
            "refuses quantitative evaporation with delta_path_cm, estimated_evap_ul, SNR, and weak flag cleared."
        ),
    },
}


def require_dev_seed(seed: object) -> int:
    """Reject non-dev partitions strictly BEFORE constructing ``LabWorld`` or ``UnifiedLabClock``."""
    return wilh.require_dev_seed(seed)


def _is_real_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _check_positive_finite(value: object, *, name: str) -> float:
    if not _is_real_number(value) or float(value) <= 0.0:
        raise ValueError(f"{name} must be a positive finite real number, got {value!r}")
    return float(value)


def _is_nonempty_str(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def _single_pathcheck_sigma_cm(*, noise_sd_od: float, flashes: int) -> float:
    k_water = float(READER_MODEL_PARAMETERS["pathcheck.water_k_per_cm"]["value"])
    od_sd = float(noise_sd_od) * flash_noise_factor(flashes)
    return sqrt(2.0) * od_sd / k_water


def _pair_pathcheck_sigma_cm(*, noise_sd_od: float, flashes: int) -> float:
    return sqrt(2.0) * _single_pathcheck_sigma_cm(noise_sd_od=noise_sd_od, flashes=flashes)


def _default_bead_extinction_450() -> float:
    return float(ss.component_type(CALIBRATION_BEADS).extinction_per_cm[str(DEFAULT_WAVELENGTH_NM)])


def _index_completed_measurements(receipt: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]] | None:
    if not isinstance(receipt, Mapping) or receipt.get("status") != "completed" or receipt.get("ok") is not True:
        return None
    rows = receipt.get("measurements")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        return None
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or not _is_nonempty_str(row.get("well")):
            return None
        wname = str(row["well"])
        if wname in indexed:
            return None
        indexed[wname] = row
    return indexed


def _validate_single_frame_timing_and_rows(
    receipt: Mapping[str, Any],
    *,
    label: str,
) -> tuple[bool, str | None, str | None, dict[str, Any] | None]:
    """Validate one completed read receipt's attribution, unique rows, timestamps, and per-well times."""
    if not isinstance(receipt, Mapping) or receipt.get("status") != "completed" or receipt.get("ok") is not True:
        return False, "unmeasurable_incomplete_reads", f"{label} is not a completed ok read", None

    for req_str in ("device_id", "plate_id", "slot", "job_id", "mode"):
        if not _is_nonempty_str(receipt.get(req_str)):
            return False, "rejected_missing_frame_identity", f"{label}.{req_str} missing or invalid", None

    if receipt["mode"] != "absorbance":
        return False, "rejected_acquisition_mode_mismatch", f"{label}.mode={receipt['mode']!r} != 'absorbance'", None

    wl = receipt.get("wavelength_nm")
    if type(wl) is not int or wl != DEFAULT_WAVELENGTH_NM:
        return False, "rejected_wavelength_mismatch", f"{label} requires {DEFAULT_WAVELENGTH_NM} nm", None

    raw_wells = receipt.get("wells")
    if isinstance(raw_wells, (str, bytes)) or not isinstance(raw_wells, Sequence) or not raw_wells:
        return False, "rejected_requested_wells_mismatch", f"{label}.wells missing or empty", None
    req_wells: list[str] = []
    seen_req: set[str] = set()
    for w in raw_wells:
        if not _is_nonempty_str(w):
            return False, "rejected_requested_wells_mismatch", f"{label}.wells contains invalid well {w!r}", None
        if w in seen_req:
            return False, "rejected_requested_wells_mismatch", f"{label}.wells contains duplicate well {w!r}", None
        seen_req.add(w)
        req_wells.append(w)

    raw_opts = receipt.get("options")
    if not isinstance(raw_opts, Mapping) or raw_opts.keys() != {"flashes", "pathcheck"}:
        return False, "rejected_acquisition_options_mismatch", f"{label}.options requires flashes and pathcheck", None
    fl = raw_opts["flashes"]
    pc = raw_opts["pathcheck"]
    if type(fl) is not int or not (FLASH_RANGE[0] <= fl <= FLASH_RANGE[1]) or type(pc) is not bool:
        return False, "rejected_acquisition_options_mismatch", f"{label}.options contains invalid settings", None

    started_s = receipt.get("started_s")
    finished_s = receipt.get("finished_s")
    if not _is_real_number(started_s) or not _is_real_number(finished_s):
        return False, "rejected_invalid_frame_timestamps", f"{label} missing finite started_s/finished_s", None
    s_f = float(started_s)
    e_f = float(finished_s)
    if s_f < 0.0 or e_f <= s_f:
        return False, "rejected_invalid_frame_timestamps", f"{label} requires 0 <= started_s < finished_s", None

    started_us = receipt.get("started_us")
    finished_us = receipt.get("finished_us")
    s_us: int | None = None
    e_us: int | None = None
    if started_us is not None or finished_us is not None:
        if type(started_us) is not int or type(finished_us) is not int:
            return False, "rejected_timestamp_microsecond_mismatch", f"{label}.started_us/finished_us must be int", None
        if seconds_to_us(s_f) != started_us or seconds_to_us(e_f) != finished_us or started_us >= finished_us:
            return False, "rejected_timestamp_microsecond_mismatch", f"{label} s/us mismatch or non-increasing", None
        s_us, e_us = started_us, finished_us

    exp_s = receipt.get("expected_finish_s")
    exp_us = receipt.get("expected_finish_us")
    if exp_s is not None:
        if not _is_real_number(exp_s) or abs(float(exp_s) - e_f) > 1e-6:
            return False, "rejected_invalid_frame_timestamps", f"{label}.expected_finish_s contradicts finished_s", None
    if exp_us is not None:
        if type(exp_us) is not int or (e_us is not None and exp_us != e_us) or seconds_to_us(e_f) != exp_us:
            return False, "rejected_timestamp_microsecond_mismatch", f"{label}.expected_finish_us contradicts finished_us", None

    raw_rows = receipt.get("measurements")
    if isinstance(raw_rows, (str, bytes)) or not isinstance(raw_rows, Sequence) or not raw_rows:
        return False, "rejected_well_attribution_mismatch", f"{label}.measurements missing or empty", None

    by_well: dict[str, Mapping[str, Any]] = {}
    row_order: list[str] = []
    prev_rt = s_f
    for idx, row in enumerate(raw_rows):
        if not isinstance(row, Mapping) or not _is_nonempty_str(row.get("well")):
            return False, "rejected_well_attribution_mismatch", f"{label}.measurements[{idx}] invalid row", None
        wname = str(row["well"])
        if wname in by_well:
            return False, "rejected_duplicate_well_rows", f"{label}.measurements contains duplicate well {wname!r}", None
        path = row.get("path_length_cm")
        if path is not None and (not pc or not _is_real_number(path)):
            return False, "rejected_invalid_path_length", f"{label}.measurements[{idx}] has an invalid path length", None
        raw_rt = row.get("read_time_s")
        if not _is_real_number(raw_rt):
            return False, "rejected_missing_well_read_time", f"{label}.measurements[{idx}] ({wname}) missing read_time_s", None
        rt = float(raw_rt)
        if not (s_f < rt < e_f):
            return (
                False,
                "rejected_well_time_out_of_window",
                f"{label} well {wname} read_time_s={rt} outside ({s_f}, {e_f})",
                None,
            )
        if rt <= prev_rt:
            return (
                False,
                "rejected_well_time_order",
                f"{label} well {wname} read_time_s={rt} not strictly after previous {prev_rt}",
                None,
            )
        prev_rt = rt
        by_well[wname] = row
        row_order.append(wname)

    if row_order != req_wells:
        return (
            False,
            "rejected_well_attribution_mismatch",
            f"{label} measured wells {row_order!r} do not match requested wells {req_wells!r}",
            None,
        )

    return (
        True,
        None,
        None,
        {
            "device_id": str(receipt["device_id"]),
            "plate_id": str(receipt["plate_id"]),
            "slot": str(receipt["slot"]),
            "job_id": str(receipt["job_id"]),
            "wells": tuple(req_wells),
            "options": (fl, pc),
            "started_s": s_f,
            "finished_s": e_f,
            "started_us": s_us,
            "finished_us": e_us,
            "by_well": by_well,
        },
    )


def _validate_dual_frame_public_reads(
    read_before: Mapping[str, Any],
    read_after: Mapping[str, Any],
    *,
    flashes: int,
) -> tuple[bool, str | None, str | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Enforce dual-frame structural consistency: same plate/device/slot/acquisition, distinct jobs, ordered windows."""
    ok_b, st_b, msg_b, info_b = _validate_single_frame_timing_and_rows(read_before, label="read_before")
    if not ok_b or info_b is None:
        return False, st_b, msg_b, None, None
    ok_a, st_a, msg_a, info_a = _validate_single_frame_timing_and_rows(read_after, label="read_after")
    if not ok_a or info_a is None:
        return False, st_a, msg_a, None, None

    if info_b["plate_id"] != info_a["plate_id"]:
        return (
            False,
            "rejected_cross_plate_mismatch",
            f"plate_id mismatch: read_before={info_b['plate_id']!r} vs read_after={info_a['plate_id']!r}",
            None,
            None,
        )
    if info_b["device_id"] != info_a["device_id"]:
        return (
            False,
            "rejected_cross_device_mismatch",
            f"device_id mismatch: read_before={info_b['device_id']!r} vs read_after={info_a['device_id']!r}",
            None,
            None,
        )
    if info_b["slot"] != info_a["slot"]:
        return (
            False,
            "rejected_cross_slot_mismatch",
            f"slot mismatch: read_before={info_b['slot']!r} vs read_after={info_a['slot']!r}",
            None,
            None,
        )
    if info_b["job_id"] == info_a["job_id"]:
        return (
            False,
            "rejected_same_job_id",
            f"read_before and read_after share identical job_id={info_b['job_id']!r}",
            None,
            None,
        )
    if info_b["wells"] != info_a["wells"]:
        return (
            False,
            "rejected_requested_wells_mismatch",
            f"requested wells mismatch: {info_b['wells']!r} vs {info_a['wells']!r}",
            None,
            None,
        )
    if info_b["options"] != info_a["options"]:
        return (
            False,
            "rejected_acquisition_options_mismatch",
            f"acquisition options mismatch: {info_b['options']!r} vs {info_a['options']!r}",
            None,
            None,
        )
    if info_b["options"][0] != flashes:
        return (
            False,
            "rejected_acquisition_options_mismatch",
            "recorded flashes must match the flashes used to estimate measurement noise",
            None,
            None,
        )

    # Strict temporal ordering and non-overlap between read_before and read_after.
    if info_a["started_s"] < info_b["started_s"] or info_a["finished_s"] <= info_b["finished_s"]:
        return (
            False,
            "rejected_reverse_frame_order",
            f"reverse or non-advancing order: before=({info_b['started_s']}, {info_b['finished_s']}), "
            f"after=({info_a['started_s']}, {info_a['finished_s']})",
            None,
            None,
        )
    if info_a["started_s"] <= info_b["finished_s"]:
        return (
            False,
            "rejected_overlapping_frame_windows",
            f"overlapping windows: read_before.finished_s={info_b['finished_s']} >= read_after.started_s={info_a['started_s']}",
            None,
            None,
        )
    if info_b["finished_us"] is not None and info_a["started_us"] is not None and info_a["started_us"] <= info_b["finished_us"]:
        return (
            False,
            "rejected_overlapping_frame_windows",
            f"overlapping microsecond windows: before_us={info_b['finished_us']} >= after_us={info_a['started_us']}",
            None,
            None,
        )

    return True, None, None, info_b, info_a


def refuse_single_timepoint_inversion(
    read_after: Mapping[str, Any],
    *,
    well: str = EDGE_WATER_REF_WELL,
) -> dict[str, Any]:
    """Explicit refusal proving two hidden factors (meniscus + evaporation) CANNOT be inverted from one pathcheck."""
    after_map = _index_completed_measurements(read_after)
    if after_map is None:
        return {
            "status": "unmeasurable_incomplete_read",
            "identifiable": False,
            "well": well,
            "observed_path_cm": None,
            "inferred_meniscus_mm": None,
            "estimated_evaporated_ul": None,
            "reason": "read_after is not completed or contains malformed/duplicate rows",
        }
    row = after_map.get(well)
    if row is None:
        return {
            "status": "unmeasurable_missing_well",
            "identifiable": False,
            "well": well,
            "observed_path_cm": None,
            "inferred_meniscus_mm": None,
            "estimated_evaporated_ul": None,
            "reason": f"well {well!r} absent from read_after",
        }
    if row.get("status") != "ok":
        return {
            "status": f"unmeasurable_well_status({row.get('status')})",
            "identifiable": False,
            "well": well,
            "observed_path_cm": None,
            "inferred_meniscus_mm": None,
            "estimated_evaporated_ul": None,
            "reason": "well not ok/wet at single timepoint",
        }
    p = row.get("path_length_cm")
    if p is None:
        return {
            "status": "unmeasurable_no_pathcheck",
            "identifiable": False,
            "well": well,
            "observed_path_cm": None,
            "inferred_meniscus_mm": None,
            "estimated_evaporated_ul": None,
            "reason": "pathcheck disabled or missing",
        }
    if not _is_real_number(p):
        return {
            "status": "rejected_invalid_path_length",
            "identifiable": False,
            "well": well,
            "observed_path_cm": None,
            "inferred_meniscus_mm": None,
            "estimated_evaporated_ul": None,
            "reason": "path length must be a finite number",
        }
    return {
        "status": "unidentifiable_single_timepoint_confounded",
        "identifiable": False,
        "well": well,
        "observed_path_cm": float(p),
        "inferred_meniscus_mm": None,
        "estimated_evaporated_ul": None,
        "reason": (
            "Single-timepoint path_length_cm = (V0 - V_evap(t1; RH))/(10*A) - 0.5*h/10 has "
            "2 unknowns (h_meniscus, V_evap) and 1 scalar observation; simultaneous inversion is forbidden."
        ),
    }


def _estimate_post_exposure_sample_a1(
    after_map: Mapping[str, Mapping[str, Any]],
    *,
    sample_well: str,
    water_blank_well: str,
    single_sigma_cm: float,
) -> dict[str, Any]:
    """Grounded post-exposure A1 observation ONLY: 450 nm absorbance + A1's own direct pathcheck correction.

    Explicitly omits single-frame phantom meniscus and post-evaporation H12 path back-calculations.
    """
    ext = _default_bead_extinction_450()
    s_row = after_map.get(sample_well)
    b_row = after_map.get(water_blank_well)
    if s_row is None or b_row is None:
        return {
            "status": "unmeasurable_missing_well",
            "measurable": False,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": None,
            "water_blank_absorbance_od": None,
            "net_absorbance_od": None,
            "sample_path_length_cm": None,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": None,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    t_after = float(s_row["read_time_s"]) if _is_real_number(s_row.get("read_time_s")) else None
    if s_row.get("status") != "ok" or b_row.get("status") != "ok":
        return {
            "status": f"unmeasurable_well_status(sample={s_row.get('status')},blank={b_row.get('status')})",
            "measurable": False,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": None,
            "water_blank_absorbance_od": None,
            "net_absorbance_od": None,
            "sample_path_length_cm": None,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": t_after,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    s_od = s_row.get("absorbance_od")
    b_od = b_row.get("absorbance_od")
    if not _is_real_number(s_od) or not _is_real_number(b_od):
        return {
            "status": "unmeasurable_missing_od",
            "measurable": False,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": None,
            "water_blank_absorbance_od": None,
            "net_absorbance_od": None,
            "sample_path_length_cm": None,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": t_after,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    s_od_f = float(s_od)
    b_od_f = float(b_od)
    net_od = round(s_od_f - b_od_f, 6)
    raw_sp = s_row.get("path_length_cm")
    if raw_sp is None:
        return {
            "status": "ok_without_pathcheck",
            "measurable": False,
            "pathcheck_available": False,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": s_od_f,
            "water_blank_absorbance_od": b_od_f,
            "net_absorbance_od": net_od,
            "sample_path_length_cm": None,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": t_after,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    if not _is_real_number(raw_sp) or float(raw_sp) <= 0.0:
        return {
            "status": "unmeasurable_zero_depth",
            "measurable": False,
            "pathcheck_available": True,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": s_od_f,
            "water_blank_absorbance_od": b_od_f,
            "net_absorbance_od": net_od,
            "sample_path_length_cm": float(raw_sp) if _is_real_number(raw_sp) else None,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": t_after,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    sp_f = float(raw_sp)
    if single_sigma_cm > 0.0 and sp_f <= 2.0 * single_sigma_cm:
        return {
            "status": "unmeasurable_after_noise_floor",
            "measurable": False,
            "pathcheck_available": True,
            "sample_well": sample_well,
            "water_blank_well": water_blank_well,
            "sample_absorbance_od": s_od_f,
            "water_blank_absorbance_od": b_od_f,
            "net_absorbance_od": net_od,
            "sample_path_length_cm": sp_f,
            "sample_pathcheck_corrected_beads_per_ul": None,
            "read_after_time_s": t_after,
            "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
        }

    return {
        "status": "ok",
        "measurable": True,
        "pathcheck_available": True,
        "sample_well": sample_well,
        "water_blank_well": water_blank_well,
        "sample_absorbance_od": s_od_f,
        "water_blank_absorbance_od": b_od_f,
        "net_absorbance_od": net_od,
        "sample_path_length_cm": sp_f,
        "sample_pathcheck_corrected_beads_per_ul": net_od / (ext * sp_f),
        "read_after_time_s": t_after,
        "omitted_confounded_fields": list(POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS),
    }


def decompose_coexistence_from_public_reads(
    read_before: Mapping[str, Any],
    read_after: Mapping[str, Any],
    *,
    nominal_volumes_ul: Mapping[str, float] | None = None,
    well_area_mm2: float = DEFAULT_WELL_AREA_MM2,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    detectability_snr_threshold: float = 2.0,
) -> dict[str, Any]:
    """Decompose initial wetting (``read_before``) vs subsequent evaporation (``read_before - read_after``) from public reads ONLY.

    Enforces dual-frame structural consistency (same plate/device/slot, 450 nm, matching options and
    measured well order, distinct completed jobs, strictly ordered non-overlapping acquisition
    windows, and per-well ``read_time_s`` inside each frame's window). Never reads host truth, arm labels,
    lot IDs, or water ledgers.

    Quantitative evaporation rules:
    - Any well hitting post-exposure public noise floor (``<= 2*single_sigma_cm``), zero depth,
      dewetting, dry-out (``empty``), non-``ok`` status, or missing ``pathcheck`` refuses quantitative
      evaporation with ``delta_path_cm``, ``estimated_evap_ul``, ``estimated_evap_snr``, and
      ``evap_weak_below_noise`` ALL cleared to ``None``.
    - Shallow 16 uL ``A3`` is strictly a qualitative negative control: quantitative evaporation is
      ALWAYS refused even when a positive noise tail exceeds ``2*single_sigma_cm`` (never consulting
      host truth).
    - Deep 100 uL reference wells (``H12``, ``D6``) legally retain ``t0`` wetting (when ``read_before``
      is above the noise floor) and two-timepoint quantitative evaporation + weak-signal markers.
    - Post-exposure ``sample_a1_after`` publishes ONLY grounded absorbance and A1's own direct
      ``sample_pathcheck_corrected_beads_per_ul``, omitting single-frame phantom meniscus and
      post-evaporation ``H12`` path back-calculations.
    """
    area = _check_positive_finite(well_area_mm2, name="well_area_mm2")
    if not _is_real_number(noise_sd_od) or float(noise_sd_od) < 0.0:
        raise ValueError("noise_sd_od must be finite nonnegative")
    if type(flashes) is not int or not (FLASH_RANGE[0] <= flashes <= FLASH_RANGE[1]):
        raise ValueError(f"flashes must be an integer in {FLASH_RANGE}")
    snr_thresh = _check_positive_finite(detectability_snr_threshold, name="detectability_snr_threshold")

    nom_vols: dict[str, float] = (
        dict(nominal_volumes_ul)
        if nominal_volumes_ul is not None
        else {
            EDGE_WATER_REF_WELL: DEFAULT_REF_WATER_VOLUME_UL,
            CENTRE_WATER_REF_WELL: DEFAULT_REF_WATER_VOLUME_UL,
            SHALLOW_WATER_WELL: DEFAULT_SHALLOW_WATER_VOLUME_UL,
            SAMPLE_BEAD_WELL: DEFAULT_SAMPLE_TRANSFER_VOLUME_UL,
        }
    )

    single_sigma_cm = _single_pathcheck_sigma_cm(noise_sd_od=float(noise_sd_od), flashes=flashes)
    pair_sigma_cm = _pair_pathcheck_sigma_cm(noise_sd_od=float(noise_sd_od), flashes=flashes)

    valid_dual, reject_status, reject_reason, info_b, info_a = _validate_dual_frame_public_reads(
        read_before,
        read_after,
        flashes=flashes,
    )
    if not valid_dual or info_b is None or info_a is None:
        return {
            "status": str(reject_status or "rejected_invalid_dual_frame"),
            "valid_dual_frame": False,
            "rejection_reason": str(reject_reason or "invalid dual-frame public reads"),
            "provenance_note": PROVENANCE_BOUNDARY_NOTE,
            "single_pathcheck_sigma_cm": round(single_sigma_cm, 6),
            "pair_pathcheck_sigma_cm": round(pair_sigma_cm, 6),
            "single_timepoint_refusal": refuse_single_timepoint_inversion(read_after),
            "water_wells": {},
            "sample_a1_before": None,
            "sample_a1_after": None,
            "wrong_attribution_probes": None,
        }

    before_map = info_b["by_well"]
    after_map = info_a["by_well"]
    water_wells_out: dict[str, dict[str, Any]] = {}
    any_refused_or_dewet = False

    def _refused_well_row(
        *,
        status: str,
        well_role: str,
        nom_path_cm: float,
        t0_ok: bool,
        t0_meniscus: float | None,
        dried_out_empty: bool,
        after_at_or_below_noise_floor: bool,
        b_path: Any,
        a_path: Any,
        t_b: float | None,
        t_a: float | None,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "well_role": well_role,
            "t0_wetting_measurable": t0_ok,
            "evap_measurable": False,
            "full_window_wetness_certified": False,
            "dried_out_empty": dried_out_empty,
            "after_at_or_below_noise_floor": after_at_or_below_noise_floor,
            "nominal_path_cm": round(nom_path_cm, 6),
            "before_path_cm": float(b_path) if _is_real_number(b_path) else None,
            "after_path_cm": float(a_path) if _is_real_number(a_path) else None,
            "t0_inferred_meniscus_mm": t0_meniscus,
            "delta_path_cm": None,
            "estimated_evap_ul": None,
            "estimated_evap_snr": None,
            "evap_weak_below_noise": None,
            "read_before_time_s": t_b,
            "read_after_time_s": t_a,
        }

    for wname in (EDGE_WATER_REF_WELL, CENTRE_WATER_REF_WELL, SHALLOW_WATER_WELL):
        is_shallow_control = wname in QUALITATIVE_SHALLOW_WELLS
        well_role = "qualitative_shallow_control" if is_shallow_control else "quantitative_deep_reference"
        nom_path_cm = float(nom_vols[wname]) / area / 10.0
        b_row = before_map.get(wname)
        a_row = after_map.get(wname)
        if b_row is None or a_row is None:
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status="unmeasurable_missing_well",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=False,
                t0_meniscus=None,
                dried_out_empty=False,
                after_at_or_below_noise_floor=False,
                b_path=None,
                a_path=None,
                t_b=None,
                t_a=None,
            )
            continue

        b_status = str(b_row.get("status"))
        a_status = str(a_row.get("status"))
        b_path = b_row.get("path_length_cm")
        a_path = a_row.get("path_length_cm")
        t_b = float(b_row["read_time_s"])
        t_a = float(a_row["read_time_s"])

        # Legal t0 wetting estimation on deep quantitative reference wells ONLY (when above noise floor).
        t0_meniscus: float | None = None
        t0_ok = False
        if (
            not is_shallow_control
            and b_status == "ok"
            and _is_real_number(b_path)
            and float(b_path) > 0.0
            and (single_sigma_cm == 0.0 or float(b_path) > 2.0 * single_sigma_cm)
        ):
            t0_meniscus = round(20.0 * (nom_path_cm - float(b_path)), 4)
            t0_ok = True

        # Empty / dried-out post-exposure well -> refuse quantitative evaporation.
        if a_status == "empty":
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status="dried_out_empty_after",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=t0_ok,
                t0_meniscus=t0_meniscus,
                dried_out_empty=True,
                after_at_or_below_noise_floor=True,
                b_path=b_path,
                a_path=None,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        if b_status != "ok" or a_status != "ok":
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status=f"unmeasurable_well_status(before={b_status},after={a_status})",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=t0_ok,
                t0_meniscus=t0_meniscus,
                dried_out_empty=False,
                after_at_or_below_noise_floor=False,
                b_path=b_path,
                a_path=a_path,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        if b_path is None or a_path is None:
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status="unmeasurable_no_pathcheck",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=t0_ok,
                t0_meniscus=t0_meniscus,
                dried_out_empty=False,
                after_at_or_below_noise_floor=False,
                b_path=b_path,
                a_path=a_path,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        b_f = float(b_path)
        a_f = float(a_path)
        if not isfinite(b_f) or not isfinite(a_f) or b_f <= 0.0 or a_f <= 0.0:
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status="unmeasurable_zero_depth",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=t0_ok,
                t0_meniscus=t0_meniscus,
                dried_out_empty=False,
                after_at_or_below_noise_floor=a_f <= 0.0,
                b_path=b_f,
                a_path=a_f,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        hits_noise_floor = bool(single_sigma_cm > 0.0 and a_f <= 2.0 * single_sigma_cm)

        # Shallow 16 uL A3 is ALWAYS a qualitative negative control (never certifies full-window wetness
        # or emits quantitative evaporation, even if a positive Gaussian noise tail exceeds 2*sigma).
        if is_shallow_control:
            if hits_noise_floor:
                any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status=(
                    "qualitative_shallow_noise_floor_after"
                    if hits_noise_floor
                    else "qualitative_shallow_control_no_quantitative_evap"
                ),
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=False,
                t0_meniscus=None,
                dried_out_empty=False,
                after_at_or_below_noise_floor=hits_noise_floor,
                b_path=b_f,
                a_path=a_f,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        # Deep quantitative well hitting post-exposure public noise floor -> refuse quantitative evap,
        # clearing delta_path_cm, estimated_evap_ul, estimated_evap_snr, and evap_weak_below_noise,
        # while legally preserving t0 wetting from read_before!
        if hits_noise_floor or (single_sigma_cm > 0.0 and b_f <= 2.0 * single_sigma_cm):
            any_refused_or_dewet = True
            water_wells_out[wname] = _refused_well_row(
                status="unmeasurable_after_noise_floor",
                well_role=well_role,
                nom_path_cm=nom_path_cm,
                t0_ok=t0_ok,
                t0_meniscus=t0_meniscus,
                dried_out_empty=False,
                after_at_or_below_noise_floor=hits_noise_floor,
                b_path=b_f,
                a_path=a_f,
                t_b=t_b,
                t_a=t_a,
            )
            continue

        delta_cm = b_f - a_f
        est_evap_ul = delta_cm * 10.0 * area
        snr = (delta_cm / pair_sigma_cm) if pair_sigma_cm > 0.0 else (float("inf") if delta_cm > 0.0 else 0.0)
        weak = bool(pair_sigma_cm > 0.0 and abs(snr) < snr_thresh)
        water_wells_out[wname] = {
            "status": "weak_below_noise" if weak else "ok",
            "well_role": well_role,
            "t0_wetting_measurable": t0_ok,
            "evap_measurable": True,
            "full_window_wetness_certified": True,
            "dried_out_empty": False,
            "after_at_or_below_noise_floor": False,
            "nominal_path_cm": round(nom_path_cm, 6),
            "before_path_cm": b_f,
            "after_path_cm": a_f,
            "t0_inferred_meniscus_mm": t0_meniscus,
            "delta_path_cm": round(delta_cm, 6),
            "estimated_evap_ul": round(est_evap_ul, 4),
            "estimated_evap_snr": round(snr, 4) if isfinite(snr) else None,
            "evap_weak_below_noise": weak,
            "read_before_time_s": t_b,
            "read_after_time_s": t_a,
        }

    # Pre-exposure A1 (at t0, before evaporation) uses world_inert_wetting public estimator.
    a1_before = wiw.estimate_concentration_from_public_read(
        read_before,
        sample_well=SAMPLE_BEAD_WELL,
        water_ref_well=EDGE_WATER_REF_WELL,
        nominal_volume_ul=float(nom_vols[SAMPLE_BEAD_WELL]),
        reference_nominal_volume_ul=float(nom_vols[EDGE_WATER_REF_WELL]),
        well_area_mm2=area,
    )
    # Post-exposure A1 publishes ONLY grounded absorbance + A1's own direct pathcheck correction.
    a1_after = _estimate_post_exposure_sample_a1(
        after_map,
        sample_well=SAMPLE_BEAD_WELL,
        water_blank_well=EDGE_WATER_REF_WELL,
        single_sigma_cm=single_sigma_cm,
    )

    # Wrong-attribution quantitative probes on deep H12 ONLY when H12 after_path_cm is measurable above noise floor.
    h12_w = water_wells_out.get(EDGE_WATER_REF_WELL, {})
    wrong_attr: dict[str, Any] | None = None
    if h12_w.get("evap_measurable") and h12_w.get("after_path_cm") is not None and h12_w.get("nominal_path_cm") is not None:
        total_short_cm = float(h12_w["nominal_path_cm"]) - float(h12_w["after_path_cm"])
        wrong_attr = {
            "well": EDGE_WATER_REF_WELL,
            "total_t1_shortening_cm": round(total_short_cm, 6),
            "naive_all_evap_ul": round(total_short_cm * 10.0 * area, 4),
            "naive_all_meniscus_mm": round(20.0 * total_short_cm, 4),
        }

    return {
        "status": "ok_with_refused_or_dewet_wells" if any_refused_or_dewet else "ok",
        "valid_dual_frame": True,
        "rejection_reason": None,
        "provenance_note": PROVENANCE_BOUNDARY_NOTE,
        "single_pathcheck_sigma_cm": round(single_sigma_cm, 6),
        "pair_pathcheck_sigma_cm": round(pair_sigma_cm, 6),
        "single_timepoint_refusal": refuse_single_timepoint_inversion(read_after, well=EDGE_WATER_REF_WELL),
        "water_wells": water_wells_out,
        "sample_a1_before": a1_before,
        "sample_a1_after": a1_after,
        "wrong_attribution_probes": wrong_attr,
    }


@dataclass(frozen=True)
class CoexistenceArmResult:
    """Strictly split per-arm public view vs host-only truth for one 2x2 coexistence run."""

    seed: int
    seed_split: str
    arm_id: str
    exposure_s: float
    public: dict[str, Any]
    host_truth: dict[str, Any]


def run_coexistence_arm(
    seed: int,
    *,
    arm_id: str,
    exposure_s: float = wilh.FOUR_HOUR_WINDOW_S,
    enable_public_rh_logger: bool = True,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    pathcheck: bool = True,
    rh_override_value: float | None = None,
    meniscus_override_mm: float | None = None,
) -> CoexistenceArmResult:
    """Execute ONE arm of the 2x2 humidity x wetting coexistence fixture inside ONE real ``LabWorld``.

    Non-dev partitions are rejected strictly BEFORE constructing ``UnifiedLabClock`` or ``LabWorld``.
    Per-arm ``public`` output contains ONLY authorized public observations for this arm (zero hidden
    arm label, lot_id, true RH, true meniscus, or cross-arm leakage).
    """
    dev_seed = require_dev_seed(seed)
    exp_s = _check_positive_finite(exposure_s, name="exposure_s")
    if arm_id not in ARM_BY_ID:
        raise ValueError(f"Unknown coexistence arm_id {arm_id!r}; expected one of {sorted(ARM_BY_ID)}")
    if type(enable_public_rh_logger) is not bool:
        raise ValueError("enable_public_rh_logger must be a bool")
    if not _is_real_number(noise_sd_od) or float(noise_sd_od) < 0.0:
        raise ValueError("noise_sd_od must be finite nonnegative")
    if type(flashes) is not int or not (FLASH_RANGE[0] <= flashes <= FLASH_RANGE[1]):
        raise ValueError(f"flashes must be an integer in {FLASH_RANGE}")
    if type(pathcheck) is not bool:
        raise ValueError("pathcheck must be a bool")

    arm_spec = ARM_BY_ID[arm_id]
    target_rh = float(arm_spec["rh_value"]) if rh_override_value is None else float(rh_override_value)
    target_meniscus = float(arm_spec["meniscus_mm"]) if meniscus_override_mm is None else float(meniscus_override_mm)

    clock = UnifiedLabClock(seed=dev_seed, content_history="event_settled", inert_bead_resuspension=True)
    world = LabWorld(
        world_id=f"inert_coexistence_dev_{dev_seed}",
        slots=(("bench", "source"), ("bench", "assay")),
        seed=dev_seed,
        clock=clock,
        lineage="internal",
    )

    lab_th = world.configure_lab_theta(
        wilh.INERT_LAB_HUMIDITY_THETA_SPECS,
        overrides={
            wilh.LAB_TEMPERATURE_KEY: FIXED_REFERENCE_TEMPERATURE_C,
            wilh.LAB_HUMIDITY_KEY: target_rh,
        },
        broadcast_ambient=True,
    )

    wiw.register_wetting_lot(
        world,
        wiw.DEFAULT_SOURCE_LOT_ID,
        overrides={wiw.CONSUMABLE_MENISCUS_KEY: "null"},
    )
    assay_lot_th = wiw.register_wetting_lot(
        world,
        wiw.DEFAULT_ASSAY_LOT_ID,
        overrides={wiw.CONSUMABLE_MENISCUS_KEY: "null" if target_meniscus == 0.0 else target_meniscus},
    )

    total_beads = DEFAULT_SOURCE_VOLUME_UL * DEFAULT_TARGET_BEADS_PER_UL
    src_well = Well(
        DEFAULT_SOURCE_VOLUME_UL,
        0.0,
        components=ss.components(
            {CALIBRATION_BEADS: ss.state(CALIBRATION_BEADS, total_beads, suspended=1.0, profile=(0.5, 0.5))}
        ),
    )
    c_src = wiw.build_lot_bound_inert_plate(
        world,
        "plate-src",
        ("bench", "source"),
        lot_id=wiw.DEFAULT_SOURCE_LOT_ID,
        initial_wells={SOURCE_BEAD_WELL: src_well},
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
        well_capacity_ul=DEFAULT_WELL_CAPACITY_UL,
        plate_type="clear_ps",
        seal="none",
        label="inert-coexistence-source",
        public_meta={"role": "source"},
    )
    c_assay = wiw.build_lot_bound_inert_plate(
        world,
        "plate-assay",
        ("bench", "assay"),
        lot_id=wiw.DEFAULT_ASSAY_LOT_ID,
        initial_wells={
            EDGE_WATER_REF_WELL: Well(DEFAULT_REF_WATER_VOLUME_UL, 0.0),
            CENTRE_WATER_REF_WELL: Well(DEFAULT_REF_WATER_VOLUME_UL, 0.0),
            SHALLOW_WATER_WELL: Well(DEFAULT_SHALLOW_WATER_VOLUME_UL, 0.0),
        },
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
        well_capacity_ul=DEFAULT_WELL_CAPACITY_UL,
        plate_type="clear_ps",
        seal="none",
        label="inert-coexistence-assay",
        public_meta={
            "role": "assay_coexistence",
            "reference_wells": [EDGE_WATER_REF_WELL, CENTRE_WATER_REF_WELL, SHALLOW_WATER_WELL],
            "sample_well": SAMPLE_BEAD_WELL,
        },
    )

    reader = WorldAbsorbanceReaderAdapter.register_in(
        world,
        "reader",
        seed=f"{dev_seed}:reader",
        timed=True,
        parameters={"noise_sd_od": float(noise_sd_od)},
    )

    world_inspect_before = world.inspect()
    init_total_vol = (
        DEFAULT_SOURCE_VOLUME_UL
        + DEFAULT_REF_WATER_VOLUME_UL
        + DEFAULT_REF_WATER_VOLUME_UL
        + DEFAULT_SHALLOW_WATER_VOLUME_UL
    )
    init_total_beads = total_beads

    true_temp_c = float(world.lab_theta_value(wilh.LAB_TEMPERATURE_KEY))
    true_rh = float(world.lab_theta_value(wilh.LAB_HUMIDITY_KEY))
    true_meniscus = float(world.carrier_theta_value("plate-assay", wiw.CONSUMABLE_MENISCUS_KEY))
    slot_cond_assay = world.slot_conditions(("bench", "assay"))
    if true_temp_c != FIXED_REFERENCE_TEMPERATURE_C or slot_cond_assay.temperature_c != FIXED_REFERENCE_TEMPERATURE_C:
        raise AssertionError("Fixed 22.0 C reference temperature violated")
    if slot_cond_assay.relative_humidity != true_rh:
        raise AssertionError("Assay slot RH does not match lab theta RH")

    rh_logger = wilh.sample_public_rh_logger_summary(
        true_rh,
        seed=dev_seed,
        enabled=enable_public_rh_logger,
        sampling_time_s=0.0,
    )

    tx_receipt = world.transfer_liquid(
        "plate-src",
        SOURCE_BEAD_WELL,
        "plate-assay",
        SAMPLE_BEAD_WELL,
        DEFAULT_SAMPLE_TRANSFER_VOLUME_UL,
        aspirate_height_mm=DEFAULT_ASPIRATE_HEIGHT_MM,
        duration_s=1.0,
    )

    def _perform_read() -> dict[str, Any]:
        reader.open_tray()
        world.move_carrier("plate-assay", ("reader", READER_SLOT_ID))
        reader.close_tray()
        acc = reader.start_read(
            DEFAULT_WAVELENGTH_NM,
            list(READ_WELL_SEQUENCE),
            flashes=flashes,
            pathcheck=pathcheck,
        )
        world.step_to_next_deadline()
        rec = reader.read_result(acc["job_id"])
        reader.open_tray()
        world.move_carrier("plate-assay", ("bench", "assay"))
        reader.close_tray()
        return rec

    read_before = _perform_read()
    a1_vol_after_tx = float(c_assay.plate.wells[SAMPLE_BEAD_WELL].volume_ul)
    a1_beads_after_tx = float(c_assay.plate.wells[SAMPLE_BEAD_WELL].amount(CALIBRATION_BEADS))
    a1_conc_before = a1_beads_after_tx / a1_vol_after_tx if a1_vol_after_tx > 0.0 else 0.0

    world.advance_by(exp_s)
    read_after = _perform_read()
    world.check_invariants()
    world_inspect_after = world.inspect()

    decomp = decompose_coexistence_from_public_reads(
        read_before,
        read_after,
        well_area_mm2=DEFAULT_WELL_AREA_MM2,
        noise_sd_od=float(noise_sd_od),
        flashes=flashes,
    )

    align_src = wiw.verify_carrier_lot_wetting_alignment(world, "plate-src")
    align_assay = wiw.verify_carrier_lot_wetting_alignment(world, "plate-assay")
    clock_ledger = world.clock.ledger()
    assay_ledger = clock_ledger["plates"]["plate-assay"]
    src_ledger = clock_ledger["plates"]["plate-src"]

    final_vol_total = sum(w.volume_ul for c in (c_src, c_assay) for w in c.plate.wells.values())
    final_beads_total = sum(w.amount(CALIBRATION_BEADS) for c in (c_src, c_assay) for w in c.plate.wells.values())
    evap_total = sum(
        float(v)
        for pdata in clock_ledger.get("plates", {}).values()
        for v in pdata.get("evaporated_ul", {}).values()
    )
    tx_loss = float(tx_receipt.truth()["loss_ul"])
    vol_residual = abs((final_vol_total + evap_total + tx_loss) - init_total_vol)
    beads_residual = abs(final_beads_total - init_total_beads)

    assay_final_vols = {w: float(c_assay.plate.wells[w].volume_ul) for w in READ_WELL_SEQUENCE}
    assay_evap = {w: float(assay_ledger["evaporated_ul"].get(w, 0.0)) for w in READ_WELL_SEQUENCE}
    a1_final_vol = assay_final_vols[SAMPLE_BEAD_WELL]
    a1_final_beads = float(c_assay.plate.wells[SAMPLE_BEAD_WELL].amount(CALIBRATION_BEADS))
    a1_conc_after = a1_final_beads / a1_final_vol if a1_final_vol > 0.0 else None

    a3_final_vol = assay_final_vols[SHALLOW_WATER_WELL]
    a3_true_depth_after_mm = max(0.0, a3_final_vol / DEFAULT_WELL_AREA_MM2 - 0.5 * true_meniscus)
    a3_dried_empty = a3_final_vol == 0.0
    a3_centre_dewetted_while_wet = (a3_final_vol > 0.0) and (a3_true_depth_after_mm == 0.0)

    public_view = {
        "fixture_version": COEXISTENCE_FIXTURE_VERSION,
        "seed_split": "dev",
        "exposure_s": exp_s,
        "reference_temperature_c": FIXED_REFERENCE_TEMPERATURE_C,
        "budget": {
            "transfer_count": 1,
            "read_count": 2,
            "flashes_per_read": flashes,
            "wells_per_read": len(READ_WELL_SEQUENCE),
        },
        "world_inspect_before": world_inspect_before,
        "transfer_receipt": tx_receipt.inspect(),
        "public_rh_logger": rh_logger,
        "read_before": read_before,
        "read_after": read_after,
        "public_decomposition": decomp,
        "world_inspect_after": world_inspect_after,
    }
    host_view = {
        "fixture_version": COEXISTENCE_FIXTURE_VERSION,
        "seed": dev_seed,
        "seed_split": "dev",
        "arm_id": arm_id,
        "rh_level": arm_spec["rh_level"],
        "meniscus_level": arm_spec["meniscus_level"],
        "exposure_s": exp_s,
        "true_temperature_c": true_temp_c,
        "true_relative_humidity": true_rh,
        "humidity_class": str(lab_th.cls(wilh.LAB_HUMIDITY_KEY)),
        "true_meniscus_mm": true_meniscus,
        "wetting_class": str(assay_lot_th.cls(wiw.CONSUMABLE_MENISCUS_KEY)),
        "source_lot_id": wiw.DEFAULT_SOURCE_LOT_ID,
        "assay_lot_id": wiw.DEFAULT_ASSAY_LOT_ID,
        "trusted_host_custody": {
            "world_id": world.world_id,
            "carrier_id": "plate-assay",
            "carrier_lot_id": world.carrier_lot_id("plate-assay"),
            "device_id": "reader",
            "read_before_job_id": read_before["job_id"],
            "read_after_job_id": read_after["job_id"],
        },
        "alignment_source": align_src,
        "alignment_assay": align_assay,
        "slot_conditions_assay": {
            "temperature_c": slot_cond_assay.temperature_c,
            "relative_humidity": slot_cond_assay.relative_humidity,
        },
        "clock_attribution": {
            "final_time_s": float(world.time_s),
            "final_time_us": int(world.time_us),
            "assay_entry_s": dict(assay_ledger.get("entry_s", {})),
            "assay_evaporated_ul": assay_evap,
            "source_evaporated_ul": dict(src_ledger.get("evaporated_ul", {})),
        },
        "assay_final_volumes_ul": assay_final_vols,
        "sample_a1_true_conc_before": a1_conc_before,
        "sample_a1_true_conc_after": a1_conc_after,
        "shallow_a3_regime": {
            "final_volume_ul": a3_final_vol,
            "true_centre_depth_after_mm": round(a3_true_depth_after_mm, 6),
            "dried_out_empty": a3_dried_empty,
            "centre_dewetted_while_wet": a3_centre_dewetted_while_wet,
            "wet_and_centred": (not a3_dried_empty and not a3_centre_dewetted_while_wet),
        },
        "conservation": {
            "initial_total_volume_ul": init_total_vol,
            "final_total_volume_ul": final_vol_total,
            "total_evaporated_ul": evap_total,
            "transfer_loss_ul": tx_loss,
            "volume_residual_ul": vol_residual,
            "volume_conserved": vol_residual <= 1e-9,
            "initial_total_beads": init_total_beads,
            "final_total_beads": final_beads_total,
            "beads_residual": beads_residual,
            "beads_conserved": beads_residual <= 1e-6,
        },
        "world_truth": world.truth(),
        "evidence_and_scope": deepcopy(COEXISTENCE_EVIDENCE_AND_SCOPE_REGISTRY),
    }
    return CoexistenceArmResult(
        seed=dev_seed,
        seed_split="dev",
        arm_id=arm_id,
        exposure_s=exp_s,
        public=public_view,
        host_truth=host_view,
    )


def run_paired_coexistence_four_arms(
    seed: int,
    *,
    exposure_s: float = wilh.FOUR_HOUR_WINDOW_S,
    enable_public_rh_logger: bool = True,
    noise_sd_od: float = DEFAULT_READER_NOISE_SD_OD,
    flashes: int = DEFAULT_PATHCHECK_FLASHES,
    pathcheck: bool = True,
) -> dict[str, CoexistenceArmResult]:
    """Run all 4 paired 2x2 factorial arms on the same ``dev`` seed with identical budget & clock timeline."""
    dev_seed = require_dev_seed(seed)
    exp_s = _check_positive_finite(exposure_s, name="exposure_s")
    return {
        str(arm["arm_id"]): run_coexistence_arm(
            dev_seed,
            arm_id=str(arm["arm_id"]),
            exposure_s=exp_s,
            enable_public_rh_logger=enable_public_rh_logger,
            noise_sd_od=noise_sd_od,
            flashes=flashes,
            pathcheck=pathcheck,
        )
        for arm in COEXISTENCE_ARMS
    }


def build_single_timepoint_confounding_witness(
    seed: int,
    *,
    exposure_s: float = wilh.FOUR_HOUR_WINDOW_S,
) -> dict[str, Any]:
    """Construct an exact noiseless algebraic degeneracy witness where two distinct (RH, meniscus) states match at t1."""
    dev_seed = require_dev_seed(seed)
    exp_s = _check_positive_finite(exposure_s, name="exposure_s")

    arm_dry = run_coexistence_arm(
        dev_seed,
        arm_id="active_rh__zero_meniscus",
        exposure_s=exp_s,
        noise_sd_od=0.0,
    )
    arm_nom = run_coexistence_arm(
        dev_seed,
        arm_id="nominal_rh__zero_meniscus",
        exposure_s=exp_s,
        noise_sd_od=0.0,
    )
    p_after_dry_0 = arm_dry.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["after_path_cm"]
    p_after_nom_0 = arm_nom.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["after_path_cm"]
    delta_h_mm = 20.0 * (float(p_after_nom_0) - float(p_after_dry_0))
    h_base_mm = 0.40
    h_equiv_mm = round(h_base_mm + delta_h_mm, 6)

    state_dry_low_m = run_coexistence_arm(
        dev_seed,
        arm_id="active_rh__active_meniscus",
        exposure_s=exp_s,
        noise_sd_od=0.0,
        rh_override_value=ACTIVE_RH,
        meniscus_override_mm=h_base_mm,
    )
    state_nom_high_m = run_coexistence_arm(
        dev_seed,
        arm_id="nominal_rh__active_meniscus",
        exposure_s=exp_s,
        noise_sd_od=0.0,
        rh_override_value=NOMINAL_RH,
        meniscus_override_mm=h_equiv_mm,
    )

    p_after_dry = state_dry_low_m.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["after_path_cm"]
    p_after_men = state_nom_high_m.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["after_path_cm"]
    p_before_dry = state_dry_low_m.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["before_path_cm"]
    p_before_men = state_nom_high_m.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["before_path_cm"]

    return {
        "seed": dev_seed,
        "exposure_s": exp_s,
        "state_dry_low_meniscus": {"rh": ACTIVE_RH, "meniscus_mm": h_base_mm, "h12_before_cm": p_before_dry, "h12_after_cm": p_after_dry},
        "state_nom_high_meniscus": {"rh": NOMINAL_RH, "meniscus_mm": h_equiv_mm, "h12_before_cm": p_before_men, "h12_after_cm": p_after_men},
        "single_timepoint_after_diff_cm": round(abs(p_after_dry - p_after_men), 6),
        "t0_before_separation_cm": round(abs(p_before_dry - p_before_men), 6),
        "single_timepoint_refusal_status": state_dry_low_m.public["public_decomposition"]["single_timepoint_refusal"]["status"],
    }


def _mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 5) if values else None


def _mae(preds: Sequence[float], trues: Sequence[float]) -> float | None:
    return round(sum(abs(p - t) for p, t in zip(preds, trues)) / len(preds), 5) if preds else None


def evaluate_coexistence_cohort(
    seeds: Sequence[int] = DEFAULT_COEXISTENCE_DEV_SEEDS,
    *,
    windows_s: Sequence[float] = DEFAULT_COEXISTENCE_WINDOWS_S,
) -> dict[str, Any]:
    """Evaluate the paired 4-arm 2x2 factorial coexistence witness across frozen dev seeds ``484..531``."""
    checked_seeds = tuple(require_dev_seed(s) for s in seeds)
    checked_windows = tuple(_check_positive_finite(w, name="window_s") for w in windows_s)

    window_reports: dict[str, Any] = {}
    for win_s in checked_windows:
        arms_data: dict[str, list[CoexistenceArmResult]] = {str(a["arm_id"]): [] for a in COEXISTENCE_ARMS}
        max_meniscus_evap_cancellation_diff_ul = {w: 0.0 for w in PRIMARY_WATER_REF_WELLS}

        for s in checked_seeds:
            four = run_paired_coexistence_four_arms(s, exposure_s=win_s, enable_public_rh_logger=True)
            for aid, res in four.items():
                arms_data[aid].append(res)
            for rh_prefix in ("nominal_rh", "active_rh"):
                z_dec = four[f"{rh_prefix}__zero_meniscus"].public["public_decomposition"]["water_wells"]
                a_dec = four[f"{rh_prefix}__active_meniscus"].public["public_decomposition"]["water_wells"]
                for wname in PRIMARY_WATER_REF_WELLS:
                    diff = abs(float(z_dec[wname]["estimated_evap_ul"]) - float(a_dec[wname]["estimated_evap_ul"]))
                    if diff > max_meniscus_evap_cancellation_diff_ul[wname]:
                        max_meniscus_evap_cancellation_diff_ul[wname] = diff

        cells_summary: dict[str, Any] = {}
        for arm in COEXISTENCE_ARMS:
            aid = str(arm["arm_id"])
            runs = arms_data[aid]
            n = len(runs)
            h12_men_est = [float(r.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["t0_inferred_meniscus_mm"]) for r in runs]
            h12_men_true = [float(r.host_truth["true_meniscus_mm"]) for r in runs]
            d6_men_est = [float(r.public["public_decomposition"]["water_wells"][CENTRE_WATER_REF_WELL]["t0_inferred_meniscus_mm"]) for r in runs]
            h12_evap_est = [float(r.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["estimated_evap_ul"]) for r in runs]
            h12_evap_true = [float(r.host_truth["clock_attribution"]["assay_evaporated_ul"][EDGE_WATER_REF_WELL]) for r in runs]
            d6_evap_est = [float(r.public["public_decomposition"]["water_wells"][CENTRE_WATER_REF_WELL]["estimated_evap_ul"]) for r in runs]
            d6_evap_true = [float(r.host_truth["clock_attribution"]["assay_evaporated_ul"][CENTRE_WATER_REF_WELL]) for r in runs]
            h12_weak = sum(1 for r in runs if r.public["public_decomposition"]["water_wells"][EDGE_WATER_REF_WELL]["evap_weak_below_noise"] is True)
            d6_weak = sum(1 for r in runs if r.public["public_decomposition"]["water_wells"][CENTRE_WATER_REF_WELL]["evap_weak_below_noise"] is True)
            logger_vals = [float(r.public["public_rh_logger"]["measured_relative_humidity"]) for r in runs]

            a1_od_before = [float(r.public["public_decomposition"]["sample_a1_before"]["sample_absorbance_od"]) for r in runs]
            a1_od_after = [float(r.public["public_decomposition"]["sample_a1_after"]["sample_absorbance_od"]) for r in runs]
            a1_uncorr_before = [float(r.public["public_decomposition"]["sample_a1_before"]["uncorrected_beads_per_ul"]) for r in runs]
            a1_corr_before = [float(r.public["public_decomposition"]["sample_a1_before"]["pathcheck_corrected_beads_per_ul"]) for r in runs]
            a1_corr_after = [float(r.public["public_decomposition"]["sample_a1_after"]["sample_pathcheck_corrected_beads_per_ul"]) for r in runs]
            a1_true_after = [float(r.host_truth["sample_a1_true_conc_after"]) for r in runs]

            a3_wet_centred = sum(1 for r in runs if r.host_truth["shallow_a3_regime"]["wet_and_centred"])
            a3_dewetted_wet = sum(1 for r in runs if r.host_truth["shallow_a3_regime"]["centre_dewetted_while_wet"])
            a3_dried_empty = sum(1 for r in runs if r.host_truth["shallow_a3_regime"]["dried_out_empty"])
            a3_pub_evap_refused = sum(
                1 for r in runs if r.public["public_decomposition"]["water_wells"][SHALLOW_WATER_WELL]["evap_measurable"] is False
            )
            a3_pub_noise_or_empty = sum(
                1
                for r in runs
                if r.public["public_decomposition"]["water_wells"][SHALLOW_WATER_WELL]["after_at_or_below_noise_floor"] is True
            )

            naive_evap_bias = [
                float(r.public["public_decomposition"]["wrong_attribution_probes"]["naive_all_evap_ul"]) - t
                for r, t in zip(runs, h12_evap_true)
            ]
            naive_men_bias = [
                float(r.public["public_decomposition"]["wrong_attribution_probes"]["naive_all_meniscus_mm"]) - t
                for r, t in zip(runs, h12_men_true)
            ]

            cells_summary[aid] = {
                "n": n,
                "true_rh": arm["rh_value"],
                "true_meniscus_mm": arm["meniscus_mm"],
                "mean_logger_rh": _mean(logger_vals),
                "h12_t0_meniscus_mm": {"mean": _mean(h12_men_est), "mae": _mae(h12_men_est, h12_men_true)},
                "d6_t0_meniscus_mm": {"mean": _mean(d6_men_est), "mae": _mae(d6_men_est, h12_men_true)},
                "h12_evap_ul": {
                    "true_mean": _mean(h12_evap_true),
                    "opt_mean": _mean(h12_evap_est),
                    "opt_mae": _mae(h12_evap_est, h12_evap_true),
                    "weak_below_noise_count": h12_weak,
                },
                "d6_evap_ul": {
                    "true_mean": _mean(d6_evap_true),
                    "opt_mean": _mean(d6_evap_est),
                    "opt_mae": _mae(d6_evap_est, d6_evap_true),
                    "weak_below_noise_count": d6_weak,
                },
                "sample_a1": {
                    "mean_od_before": _mean(a1_od_before),
                    "mean_od_after": _mean(a1_od_after),
                    "mean_od_delta": round((_mean(a1_od_after) or 0.0) - (_mean(a1_od_before) or 0.0), 5),
                    "mean_uncorrected_before": _mean(a1_uncorr_before),
                    "mean_pathcheck_corrected_before": _mean(a1_corr_before),
                    "mean_true_conc_after": _mean(a1_true_after),
                    "mean_sample_pathcheck_corrected_after": _mean(a1_corr_after),
                },
                "shallow_a3_regimes": {
                    "wet_and_centred": a3_wet_centred,
                    "centre_dewetted_while_wet": a3_dewetted_wet,
                    "dried_out_empty": a3_dried_empty,
                    "public_quantitative_evap_refused": a3_pub_evap_refused,
                    "public_at_or_below_noise_floor_or_empty": a3_pub_noise_or_empty,
                },
                "wrong_attribution_h12_mean_bias": {
                    "naive_all_evap_bias_ul": _mean(naive_evap_bias),
                    "naive_all_meniscus_bias_mm": _mean(naive_men_bias),
                },
            }

        sample_run = arms_data[COEXISTENCE_ARMS[0]["arm_id"]][0]
        window_reports[f"{int(win_s)}s"] = {
            "exposure_s": win_s,
            "read_before_finished_s": sample_run.public["read_before"]["finished_s"],
            "read_after_finished_s": sample_run.public["read_after"]["finished_s"],
            "max_meniscus_evap_cancellation_diff_ul": {
                k: round(v, 6) for k, v in max_meniscus_evap_cancellation_diff_ul.items()
            },
            "cells": cells_summary,
        }

    return {
        "fixture_version": COEXISTENCE_FIXTURE_VERSION,
        "seed_range": [checked_seeds[0], checked_seeds[-1]] if checked_seeds else [],
        "n_seeds": len(checked_seeds),
        "windows": window_reports,
        "single_timepoint_confounding_witness": build_single_timepoint_confounding_witness(
            checked_seeds[0],
            exposure_s=wilh.FOUR_HOUR_WINDOW_S,
        ),
        "evidence_and_scope": deepcopy(COEXISTENCE_EVIDENCE_AND_SCOPE_REGISTRY),
    }


__all__ = [
    "ACTIVE_MENISCUS_MM",
    "ACTIVE_RH",
    "ARM_BY_ID",
    "CENTRE_WATER_REF_WELL",
    "COEXISTENCE_ARMS",
    "COEXISTENCE_EVIDENCE_AND_SCOPE_REGISTRY",
    "COEXISTENCE_FIXTURE_VERSION",
    "CoexistenceArmResult",
    "DEFAULT_ASPIRATE_HEIGHT_MM",
    "DEFAULT_COEXISTENCE_DEV_SEEDS",
    "DEFAULT_COEXISTENCE_WINDOWS_S",
    "DEFAULT_PATHCHECK_FLASHES",
    "DEFAULT_READER_NOISE_SD_OD",
    "DEFAULT_REF_WATER_VOLUME_UL",
    "DEFAULT_SAMPLE_TRANSFER_VOLUME_UL",
    "DEFAULT_SHALLOW_WATER_VOLUME_UL",
    "DEFAULT_SOURCE_VOLUME_UL",
    "DEFAULT_TARGET_BEADS_PER_UL",
    "DEFAULT_WAVELENGTH_NM",
    "DEFAULT_WELL_AREA_MM2",
    "DEFAULT_WELL_CAPACITY_UL",
    "EDGE_WATER_REF_WELL",
    "FIXED_REFERENCE_TEMPERATURE_C",
    "NOMINAL_RH",
    "POST_EXPOSURE_A1_OMITTED_CONFOUNDED_FIELDS",
    "PRIMARY_WATER_REF_WELLS",
    "PROVENANCE_BOUNDARY_NOTE",
    "QUALITATIVE_SHALLOW_WELLS",
    "READ_WELL_SEQUENCE",
    "SAMPLE_BEAD_WELL",
    "SHALLOW_WATER_WELL",
    "SOURCE_BEAD_WELL",
    "ZERO_MENISCUS_MM",
    "build_single_timepoint_confounding_witness",
    "decompose_coexistence_from_public_reads",
    "evaluate_coexistence_cohort",
    "refuse_single_timepoint_inversion",
    "require_dev_seed",
    "run_coexistence_arm",
    "run_paired_coexistence_four_arms",
]
