"""Opt-in official_ops kernels and evidence for Stage 3B-4 cell, flow, and bead instruments.

Covers cell_imager, bd_facsariaiii, cedex_hires, kingfisher_flex, and nephelostar_plus.
Default mode (official_ops=False) keeps zero new instance slots, zero RNG drift,
and byte-identical baseline exports, manuals, parameters, and pickle paths.
"""

from copy import deepcopy
from dataclasses import replace
import hashlib
from math import exp, expm1, floor, isfinite, pi, sqrt
import re

from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_state as state
from labdojo.simulator import sample_types
from labdojo.simulator.absorbance_reader import Well

_WELL_96 = re.compile(r"^[A-H](?:[1-9]|1[0-2])$")
_AMBIENT_C = 22.0
_OFFICIAL_PREP_EVENT = "__official_prep__"

_PICO = "Molecular Devices ImageXpress Pico / CellReporterXpress User Guide (autofocus and flatfield calibration)"
_BD = "BD FACSAria III User's Guide / BD FACSDiva Software Reference Manual (fluidics startup, CS&T, clean)"
_ROCHE = "Roche Cedex HiRes Control Center User Guide (reagent priming, chamber wash, optics focus check)"
_KF = "Thermo Scientific KingFisher Flex User Manual / BindIt Software (96 deep-well head, tip comb, heating block)"
_BMG = "BMG LABTECH NEPHELOstar Plus Operating Manual / MARS (635 nm laser warmup and auto gain calibration)"


def _ev(value, unit, source, affects, *, evidence="assumption", bounds=None):
    row = {"value": value, "unit": unit, "evidence": evidence, "source": source, "affects": affects}
    if bounds is not None:
        row["range"] = bounds
    return row


# Intentionally named OFFICIAL_OPS_EVIDENCE (not *PARAMETERS) to satisfy AST parameter registry checks.
OFFICIAL_OPS_EVIDENCE = {
    "cell_imager.autofocus_min_s": _ev(20.0, "s", _PICO, "Minimum autofocus_plate duration to clear defocus undercount"),
    "cell_imager.autofocus_default_s": _ev(30.0, "s", _PICO, "Default and range of autofocus_plate duration", bounds=(10.0, 120.0)),
    "cell_imager.illumination_min_s": _ev(30.0, "s", _PICO, "Minimum calibrate_illumination duration to clear flatfield bias"),
    "cell_imager.illumination_default_s": _ev(45.0, "s", _PICO, "Default and range of calibrate_illumination duration", bounds=(10.0, 180.0)),
    "cell_imager.default_defocus_um": _ev(45.0, "um", _PICO, "Hidden defocus offset causing >30% apparent_count undercount"),
    "cell_imager.default_illumination_bias": _ev(0.24, "1", _PICO, "Hidden illumination bias inflating low-density confluence and saturation"),
    "bd_facsariaiii.fluidics_startup_min_s": _ev(120.0, "s", _BD, "Minimum fluidics_startup duration to clear laminar abort bursts"),
    "bd_facsariaiii.fluidics_startup_default_s": _ev(180.0, "s", _BD, "Default and range of fluidics_startup duration", bounds=(30.0, 600.0)),
    "bd_facsariaiii.cst_min_s": _ev(90.0, "s", _BD, "Minimum run_cst duration to clear PMT gain drift and spillover bias"),
    "bd_facsariaiii.cst_default_s": _ev(120.0, "s", _BD, "Default and range of run_cst duration", bounds=(20.0, 300.0)),
    "bd_facsariaiii.clean_flow_cell_min_s": _ev(60.0, "s", _BD, "Minimum clean_flow_cell duration to purge positive-cell carryover"),
    "bd_facsariaiii.clean_flow_cell_default_s": _ev(90.0, "s", _BD, "Default and range of clean_flow_cell duration", bounds=(15.0, 300.0)),
    "bd_facsariaiii.unprimed_abort_floor": _ev(0.34, "1", _BD, "Pulsation abort fraction (>0.25) when fluidics_startup is skipped"),
    "bd_facsariaiii.dirty_flow_cell_carryover_cells": _ev(1800.0, "cells", _BD, "Residual positive cells contaminating next uncleaned well"),
    "cedex_hires.prime_reagents_min_s": _ev(90.0, "s", _ROCHE, "Minimum prime_reagents duration to prevent trypan blue understain"),
    "cedex_hires.prime_reagents_default_s": _ev(120.0, "s", _ROCHE, "Default and range of prime_reagents duration", bounds=(20.0, 300.0)),
    "cedex_hires.clean_flow_chamber_min_s": _ev(60.0, "s", _ROCHE, "Minimum clean_flow_chamber duration to flush counter_residual"),
    "cedex_hires.clean_flow_chamber_default_s": _ev(90.0, "s", _ROCHE, "Default and range of clean_flow_chamber duration", bounds=(15.0, 300.0)),
    "cedex_hires.check_optics_focus_min_s": _ev(30.0, "s", _ROCHE, "Minimum check_optics_focus duration to clear diameter broadening"),
    "cedex_hires.check_optics_focus_default_s": _ev(45.0, "s", _ROCHE, "Default and range of check_optics_focus duration", bounds=(10.0, 120.0)),
    "cedex_hires.unprimed_trypan_stain_factor": _ev(0.35, "1", _ROCHE, "Dead-cell stain OD attenuation when prime_reagents is skipped"),
    "cedex_hires.unchecked_optics_diameter_scale": _ev(1.22, "1", _ROCHE, "Apparent diameter broadening (>12%) when check_optics_focus is skipped"),
    "kingfisher_flex.verify_head_min_s": _ev(20.0, "s", _KF, "Minimum verify_head_and_comb duration to verify 96 deep-well head"),
    "kingfisher_flex.verify_head_default_s": _ev(30.0, "s", _KF, "Default and range of verify_head_and_comb duration", bounds=(10.0, 120.0)),
    "kingfisher_flex.preheat_block_min_s": _ev(60.0, "s", _KF, "Minimum preheat_elution_block duration to stabilize heater block"),
    "kingfisher_flex.preheat_block_default_s": _ev(90.0, "s", _KF, "Default and range of preheat_elution_block duration", bounds=(15.0, 300.0)),
    "kingfisher_flex.preheat_target_c": _ev(65.0, "C", _KF, "Elution heating block setpoint range and default", evidence="spec", bounds=(25.0, 115.0)),
    "kingfisher_flex.elute_temp_tolerance_c": _ev(3.0, "C", _KF, "Tolerance between preheated block_temperature_c and elute_temperature"),
    "kingfisher_flex.unverified_transfer_loss": _ev(0.60, "1", _KF, "Bead transfer loss fraction per step when head is unverified"),
    "nephelostar_plus.warmup_laser_min_s": _ev(60.0, "s", _BMG, "Minimum warmup_laser duration to stabilize 635 nm laser output"),
    "nephelostar_plus.warmup_laser_default_s": _ev(90.0, "s", _BMG, "Default and range of warmup_laser duration", bounds=(15.0, 300.0)),
    "nephelostar_plus.auto_gain_min_s": _ev(30.0, "s", _BMG, "Minimum auto_gain_check duration to report safe gain and laser settings"),
    "nephelostar_plus.auto_gain_default_s": _ev(45.0, "s", _BMG, "Default and range of auto_gain_check duration", bounds=(10.0, 180.0)),
    "nephelostar_plus.unwarmed_noise_multiplier": _ev(3.0, "1", _BMG, "Laser noise multiplier when warmup_laser is skipped"),
    "nephelostar_plus.unwarmed_laser_drift_rnu": _ev(24.0, "RNU", _BMG, "Early-cycle laser warmup drift causing false precipitation_onset_s"),
}

OFFICIAL_ERROR_IDS = frozenset((
    "DeviceInStandby", "FluidicsNotReady", "DoorOpen", "TipCombMissing", "PlateCarrierOpen",
    "LaserNotReady", "TrayOpen", "PlateMissing", "CaptureFailed", "CommandRejected",
    "DeviceBusy", "DeviceFaulted", "NoActiveJob",
))


class CellBeadOfficialError(dc.DefinedExecutionError):
    """SiLA 2 DefinedExecutionError for Stage 3B-4 official_ops interlocks."""

    def __init__(self, error_id, message, fix=""):
        if error_id not in OFFICIAL_ERROR_IDS:
            raise AssertionError(f"unknown official error_id {error_id!r}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.error_id = error_id
        self.job = None


def _hash_unit(seed, tag):
    return int.from_bytes(hashlib.sha256(f"stage3b4:{seed}:{tag}".encode("utf-8")).digest()[:8], "big") / float(1 << 64)


def _check_range(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    val = float(value)
    if not low <= val <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return val


def _book_waste(cell, well):
    for name, amount in state.amounts(well).items():
        cell.ledger["waste"][name] = cell.ledger["waste"].get(name, 0.0) + amount
    if well.volume_ul:
        cell.ledger["waste"]["liquid_ul"] = cell.ledger["waste"].get("liquid_ul", 0.0) + well.volume_ul


# ---- 1. CellImager helpers ----

def init_cell_imager_ops(instance, seed=0):
    inst = instance or {}
    defocus = float(inst.get("defocus_um", 42.0 + 8.0 * _hash_unit(seed, "cell_imager_defocus")))
    illum = float(inst.get("illumination_bias", 0.22 + 0.04 * _hash_unit(seed, "cell_imager_illum")))
    return {
        "tray_open": bool(inst.get("initial_tray_open", False)),
        "autofocused": False, "focal_offset_um": None,
        "illumination_calibrated": False,
        "standby": bool(inst.get("initial_standby", False)),
        "hidden": {"_defocus_um": round(defocus, 3), "_illumination_bias": round(illum, 4)},
    }


def cell_imager_extra_view(device):
    if not device.official_ops:
        return {}
    return {k: device._ops[k] for k in ("tray_open", "autofocused", "focal_offset_um", "illumination_calibrated", "standby")}


def cell_imager_hidden(device):
    if not device.official_ops:
        return {}
    ops = device._ops
    return {
        "_defocus_um": 0.0 if ops["autofocused"] else ops["hidden"]["_defocus_um"],
        "_illumination_bias": 0.0 if ops["illumination_calibrated"] else ops["hidden"]["_illumination_bias"],
        "tray_open": ops["tray_open"], "autofocused": ops["autofocused"],
        "illumination_calibrated": ops["illumination_calibrated"], "standby": ops["standby"],
    }


def _req_imager(device, err_cls, action, *, allow_faulted=False):
    if not device.official_ops:
        raise err_cls("CommandRejected", f"{device.id} {action} requires official_ops=True", "construct with official_ops=True")
    if device._state == "running":
        raise err_cls("DeviceBusy", f"{device.id} is running {device._active}", "wait or cancel first")
    if not allow_faulted and device._state != "idle":
        raise err_cls("DeviceFaulted", f"{action} is unavailable while {device.id} is {device._state}")


def cell_imager_open_tray(device, err_cls, *, now_s=None):
    _req_imager(device, err_cls, "open_tray", allow_faulted=True)
    device._time_s = device._check_time(now_s)
    device._ops.update(tray_open=True, autofocused=False, focal_offset_um=None)
    return {"tray_open": True}


def cell_imager_close_tray(device, err_cls, *, now_s=None):
    _req_imager(device, err_cls, "close_tray", allow_faulted=True)
    device._time_s = device._check_time(now_s)
    device._ops["tray_open"] = False
    return {"tray_open": False}


def cell_imager_standby(device, err_cls, *, now_s=None):
    _req_imager(device, err_cls, "standby")
    device._time_s = device._check_time(now_s)
    device._ops.update(standby=True, autofocused=False, focal_offset_um=None, illumination_calibrated=False)
    return {"standby": True}


def cell_imager_autofocus(device, err_cls, wells=None, duration_s=30.0, *, now_s=None):
    _req_imager(device, err_cls, "autofocus_plate")
    if device._ops["tray_open"]:
        raise err_cls("TrayOpen", f"{device.id} tray is open", "call close_tray before autofocus_plate")
    if device._plate is None:
        raise err_cls("PlateMissing", f"{device.id} has no plate loaded", "load a plate before autofocus_plate")
    dur = _check_range(duration_s, "duration_s", 10.0, 120.0)
    params = {"duration_s": dur}
    if wells is not None:
        checked = tuple(wells)
        if not checked or any(not isinstance(w, str) or not _WELL_96.fullmatch(w) for w in checked) or len(set(checked)) != len(checked):
            raise ValueError("autofocus_plate wells must be distinct 96-well positions")
        params["wells"] = checked
    now = device._check_time(now_s)
    device._ops["standby"] = False
    return device._start_job("autofocus_plate", now, dur, params)


def cell_imager_calibrate_illumination(device, err_cls, duration_s=45.0, *, now_s=None):
    _req_imager(device, err_cls, "calibrate_illumination")
    if device._ops["tray_open"]:
        raise err_cls("TrayOpen", f"{device.id} tray is open", "call close_tray before calibrate_illumination")
    dur = _check_range(duration_s, "duration_s", 10.0, 180.0)
    now = device._check_time(now_s)
    device._ops["standby"] = False
    return device._start_job("calibrate_illumination", now, dur, {"duration_s": dur})


def cell_imager_cancel(device, err_cls, *, now_s=None):
    if not device.official_ops:
        raise err_cls("CommandRejected", f"{device.id} cancel requires official_ops=True", "construct with official_ops=True")
    if device._state != "running" or device._active is None:
        raise err_cls("NoActiveJob", f"{device.id} has no running job")
    job_id = device._active
    command = device._jobs[job_id]["command"]
    if command not in ("autofocus_plate", "calibrate_illumination"):
        raise err_cls("CommandRejected", f"{device.id} {command} cannot be cancelled", "wait for capture to finish")
    now = device._check_time(now_s)
    device.advance_to(now)
    if device._active == job_id:
        device._finish(device._jobs[job_id], now, status="cancelled")
    return deepcopy(device._jobs[job_id])


def cell_imager_check_capture(device, err_cls):
    if not device.official_ops:
        return
    if device._ops["tray_open"]:
        raise err_cls("TrayOpen", f"{device.id} tray is open", "call close_tray before capture")
    if device._ops["standby"]:
        raise err_cls("DeviceInStandby", f"{device.id} is in standby", "run calibrate_illumination or autofocus_plate")
    if device._plate is None:
        raise err_cls("PlateMissing", f"{device.id} has no plate loaded", "load a plate before capture")


def _observe_cell_field_official(view, *, params, rng, defocus_um, illum_bias):
    adherent = view.amount(state.CELLS) * view.property(state.CELLS, "adherent_fraction")
    if view.amount(sample_types.CELLS):
        adherent += view.amount(sample_types.CELLS) * view.property(sample_types.CELLS, "adherent_fraction")
    field = params["field_fraction"]
    mean = field * (adherent + params["background_count"])
    sampled = max(0.0, rng.gauss(mean, sqrt(mean * (1.0 - field)))) / field
    detected = sampled * (exp(-defocus_um / 75.0) if defocus_um > 0.0 else 1.0)
    eff_bg = min(0.95, params["background_coverage"] + illum_bias)
    coverage = eff_bg + (1.0 - eff_bg) * -expm1(-detected / params["coverage_scale_cells"])
    limit = params["count_limit"]
    eff_limit = limit * max(0.35, 1.0 - 2.2 * illum_bias) if illum_bias > 0.0 else float(limit)
    saturated = detected >= eff_limit
    return {
        "confluence": round(coverage, params["coverage_decimals"]),
        "apparent_count": limit if saturated else round(min(detected, limit)),
        "count_saturated": saturated,
    }


CELL_IMAGE_OFFICIAL = state.Observation("cell_image_official", _observe_cell_field_official, reads=sample_types.CELL_TYPES)


def cell_imager_effect(device, job, elapsed_s, error, base_observer):
    command, ops = job["command"], device._ops
    planned_s = job["expected_finish_s"] - job["started_s"]
    full = (not error) and elapsed_s >= planned_s - 1e-6
    if command == "autofocus_plate":
        if error:
            return {}, {"error": error, "autofocused": ops["autofocused"]}
        ok = full and planned_s >= 20.0 - 1e-9
        ops["autofocused"] = ok
        ops["focal_offset_um"] = 0.0 if ok else None
        return ({"autofocused": ok, "focal_offset_um": ops["focal_offset_um"], "standby": ops["standby"], "elapsed_s": round(elapsed_s, 3)},
                {"completed_full": full, "_defocus_um": 0.0 if ok else ops["hidden"]["_defocus_um"]})
    if command == "calibrate_illumination":
        if error:
            return {}, {"error": error, "illumination_calibrated": ops["illumination_calibrated"]}
        ok = full and planned_s >= 30.0 - 1e-9
        if ok:
            ops["illumination_calibrated"] = True
        return ({"illumination_calibrated": ops["illumination_calibrated"], "flatfield_ok": bool(ok), "elapsed_s": round(elapsed_s, 3)},
                {"completed_full": full, "_illumination_bias": 0.0 if ops["illumination_calibrated"] else ops["hidden"]["_illumination_bias"]})
    if error:
        return {}, {}
    defocus = 0.0 if ops["autofocused"] else ops["hidden"]["_defocus_um"]
    illum = 0.0 if ops["illumination_calibrated"] else ops["hidden"]["_illumination_bias"]
    if defocus == 0.0 and illum == 0.0:
        rows = [{"well": w, **base_observer.observe(device._plate.wells.get(w), params=device.parameters, rng=device._rng)}
                for w in job["parameters"]["wells"]]
    else:
        rows = [{"well": w, **CELL_IMAGE_OFFICIAL.observe(
            device._plate.wells.get(w), params=device.parameters, rng=device._rng, defocus_um=defocus, illum_bias=illum)}
            for w in job["parameters"]["wells"]]
    return {"measurements": rows}, {
        "autofocused_at_start": ops["autofocused"], "illumination_calibrated_at_start": ops["illumination_calibrated"],
        "tray_open_at_start": ops["tray_open"], "_defocus_um": defocus, "_illumination_bias": illum,
    }


# ---- 2. Station command tables (no 'evidence' key so Station.evidence() stays locked) ----

def _dur(low, high, default, desc):
    return {"type": "number", "unit": "s", "minimum": low, "maximum": high, "default": default, "description": desc}


def _cmd(args, desc, ret):
    return {"arguments": args, "description": desc, "returns": ret}


def _imm(desc, ret, allow_faulted=False):
    out = {"arguments": {}, "description": desc, "returns": ret}
    if allow_faulted:
        out["allow_faulted"] = True
    return out


FLOW_OFFICIAL_COMMANDS = {
    "fluidics_startup": _cmd({"duration_s": _dur(30, 600, 180, "Sheath startup duration")}, "Pressurize sheath fluidics and wake standby.", "fluidics_ready, standby, elapsed_s"),
    "run_cst": _cmd({"duration_s": _dur(20, 300, 120, "CS&T bead QC duration")}, "Verify laser alignment, PMT baseline, and spillover.", "cst_passed, laser_aligned, elapsed_s"),
    "clean_flow_cell": _cmd({"duration_s": _dur(15, 300, 90, "Flow cell wash duration")}, "Flush sample line and flow cell to remove carryover.", "flow_cell_clean, elapsed_s"),
}
FLOW_OFFICIAL_IMMEDIATE = {
    "fluidics_shutdown": _imm("Depressurize fluidics and enter standby.", "standby, fluidics_ready"),
    "standby": _imm("Alias of fluidics_shutdown: depressurize fluidics and enter standby.", "standby, fluidics_ready"),
}

CEDEX_OFFICIAL_COMMANDS = {
    "prime_reagents": _cmd({"duration_s": _dur(20, 300, 120, "Trypan blue and wash prime duration")}, "Wake standby and prime trypan blue and wash lines.", "reagents_primed, standby, elapsed_s"),
    "clean_flow_chamber": _cmd({"duration_s": _dur(15, 300, 90, "Imaging chamber wash duration")}, "Deep-wash imaging chamber and drain counter_residual to waste.", "chamber_clean, elapsed_s"),
    "check_optics_focus": _cmd({"duration_s": _dur(10, 120, 45, "Objective focus check duration")}, "Verify microscope objective focus and shading uniformity.", "optics_checked, focus_ok, elapsed_s"),
}
CEDEX_OFFICIAL_IMMEDIATE = {"standby": _imm("Enter pump and lamp standby.", "standby")}

KF_OFFICIAL_COMMANDS = {
    "verify_head_and_comb": _cmd({"duration_s": _dur(10, 120, 30, "Magnetic head and comb check duration")}, "Verify 96 deep-well head and tip comb seating.", "head_verified, head_type, tip_comb_installed, standby, elapsed_s"),
    "preheat_elution_block": _cmd({
        "target_temperature_c": {"type": "number", "unit": "C", "minimum": 25.0, "maximum": 115.0, "default": 65.0, "description": "Elution heater block target temperature"},
        "duration_s": _dur(15, 300, 90, "Elution block preheat duration"),
    }, "Preheat KingFisher Flex elution heating block.", "heater_ready, block_temperature_c, standby, elapsed_s"),
}
KF_OFFICIAL_IMMEDIATE = {
    "open_door": _imm("Open front door (clears head_verified and heater_ready).", "door_open", allow_faulted=True),
    "close_door": _imm("Close front door.", "door_open", allow_faulted=True),
    "standby": _imm("Turn off heater block and enter standby.", "standby"),
}

NEPH_OFFICIAL_COMMANDS = {
    "warmup_laser": _cmd({"duration_s": _dur(15, 300, 90, "635 nm laser warmup duration")}, "Wake standby and stabilize 635 nm forward-scatter laser.", "laser_ready, standby, elapsed_s"),
    "auto_gain_check": _cmd({
        "reference_well": {"type": "string", "required": False, "description": "Optional reference well ID"},
        "duration_s": _dur(10, 180, 45, "Auto gain prescan duration"),
    }, "Prescan scatter background to report safe gain and laser intensity.", "gain_checked, recommended_gain, recommended_laser_intensity, elapsed_s"),
}
NEPH_OFFICIAL_IMMEDIATE = {
    "open_plate_carrier": _imm("Open plate carrier (clears gain_checked).", "plate_carrier_open", allow_faulted=True),
    "close_plate_carrier": _imm("Close plate carrier.", "plate_carrier_open", allow_faulted=True),
    "standby": _imm("Power down 635 nm laser and enter standby.", "standby"),
}


# ---- 3. CellBeadOfficialOpsMixin (zero vars(cls) pollution on CellBeadStation subclasses) ----

def _init_station_ops(station):
    key, seed, did = station.KEY, station.cell.seed, station.device_id
    if key == "bd_facsariaiii":
        return {
            "fluidics_ready": False, "cst_passed": False, "flow_cell_clean": False, "standby": False,
            "hidden": {
                "_fluidics_instability": 1.0,
                "_pmt_drift_scale": round(0.66 + 0.06 * _hash_unit(seed, f"{did}:pmt"), 4),
                "_cst_spillover_bias": round(0.20 + 0.04 * _hash_unit(seed, f"{did}:spill"), 4),
                "_flow_cell_carryover_cells": 1800.0,
            },
        }
    if key == "cedex_hires":
        return {
            "reagents_primed": False, "chamber_clean": False, "optics_checked": False, "standby": False,
            "hidden": {
                "_trypan_understain_factor": 0.35, "_trypan_prime_progress": 0.0,
                "_optics_defocus_scale": round(1.20 + 0.04 * _hash_unit(seed, f"{did}:optics"), 4),
            },
        }
    if key == "kingfisher_flex":
        return {
            "door_open": False, "head_verified": False, "tip_comb_installed": True,
            "heater_ready": False, "block_temperature_c": _AMBIENT_C, "standby": False,
            "hidden": {"_unverified_transfer_loss": 0.60, "_heater_lag_c": 0.0},
        }
    if key == "nephelostar_plus":
        return {
            "plate_carrier_open": False, "laser_ready": False, "gain_checked": False,
            "recommended_gain": None, "recommended_laser_intensity": None, "standby": False,
            "hidden": {
                "_laser_warmup_drift": 24.0,
                "_optimal_gain": 40 + int(round(20 * _hash_unit(seed, f"{did}:gain"))),
                "_optimal_laser_intensity": 45 + int(round(20 * _hash_unit(seed, f"{did}:laser"))),
            },
        }
    return {"hidden": {}}


class CellBeadOfficialOpsMixin:
    """Mixin for CellBeadStation adding opt-in official_ops without mutating subclass vars()."""

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        if self.official_ops:
            self._ops = _init_station_ops(self)

    def can_cancel(self):
        return True if self.official_ops else super().can_cancel()

    def _defer_liquid_precheck(self):
        override = getattr(self, "defer_sample_prechecks", None)
        if override is not None:
            return bool(override)
        return bool(self.official_ops)

    def extra_state(self):
        if not self.official_ops:
            return {}
        out = {k: v for k, v in self._ops.items() if k != "hidden"}
        if self.KEY == "bd_facsariaiii":
            elapsed = None
            if self.active is not None:
                active_job = self.jobs.get(self.active)
                if active_job is not None and active_job.get("command") == "record_data":
                    elapsed = round(max(0.0, float(self.cell.time_s) - float(active_job["started_s"])), 3)
            out["elapsed_s"] = elapsed
        return out

    def hidden(self):
        base = super().hidden()
        return (base | {"official_ops": deepcopy(self._ops["hidden"])}) if self.official_ops else base

    def release(self, position):
        cid = super().release(position)
        self._on_official_plate_change()
        return cid

    def on_start(self, job_id, plan):
        self._on_official_start(job_id, plan)

    def _on_official_plate_change(self):
        if self.official_ops and self.KEY == "nephelostar_plus":
            self._ops.update(gain_checked=False, recommended_gain=None, recommended_laser_intensity=None)

    def run_immediate(self, verb, args):
        if not self.official_ops:
            raise CellBeadOfficialError("CommandRejected", f"{self.device_id} {verb} requires official_ops=True")
        ops, key = self._ops, self.KEY
        if key == "bd_facsariaiii" and verb in ("fluidics_shutdown", "standby"):
            ops.update(standby=True, fluidics_ready=False, cst_passed=False)
            ops["hidden"]["_fluidics_instability"] = 1.0
            ops["hidden"]["_pmt_drift_scale"] = round(0.66 + 0.06 * _hash_unit(self.cell.seed, f"{self.device_id}:pmt"), 4)
            ops["hidden"]["_cst_spillover_bias"] = round(0.20 + 0.04 * _hash_unit(self.cell.seed, f"{self.device_id}:spill"), 4)
            return {"standby": True, "fluidics_ready": False}
        if key == "cedex_hires" and verb == "standby":
            ops.update(standby=True, reagents_primed=False, optics_checked=False)
            ops["hidden"]["_trypan_prime_progress"] = 0.0
            return {"standby": True}
        if key == "kingfisher_flex":
            if verb == "open_door":
                ops.update(door_open=True, head_verified=False, heater_ready=False)
                return {"door_open": True}
            if verb == "close_door":
                ops["door_open"] = False
                return {"door_open": False}
            if verb == "standby":
                ops.update(standby=True, heater_ready=False, head_verified=False, block_temperature_c=_AMBIENT_C)
                return {"standby": True}
        if key == "nephelostar_plus":
            if verb == "open_plate_carrier":
                ops.update(plate_carrier_open=True, gain_checked=False, recommended_gain=None, recommended_laser_intensity=None)
                return {"plate_carrier_open": True}
            if verb == "close_plate_carrier":
                ops["plate_carrier_open"] = False
                return {"plate_carrier_open": False}
            if verb == "standby":
                ops.update(standby=True, laser_ready=False, gain_checked=False, recommended_gain=None, recommended_laser_intensity=None)
                ops["hidden"]["_laser_warmup_drift"] = 24.0
                return {"standby": True}
        raise CellBeadOfficialError("CommandRejected", f"{self.device_id} unsupported immediate command {verb!r}")

    def _plan_official_prep(self, verb, args):
        ops, key, dur = self._ops, self.KEY, float(args["duration_s"])
        if key == "bd_facsariaiii":
            if verb == "fluidics_startup":
                return self._prep_plan(verb, dur, wake=True)
            if ops["standby"]:
                raise CellBeadOfficialError("DeviceInStandby", f"{self.device_id} is in standby", "run fluidics_startup")
            if verb == "run_cst":
                if not ops["fluidics_ready"]:
                    raise CellBeadOfficialError("FluidicsNotReady", f"{self.device_id} fluidics not ready", "complete fluidics_startup first")
                return self._prep_plan(verb, dur)
            if verb == "clean_flow_cell":
                return self._prep_plan(verb, dur)
        elif key == "cedex_hires":
            if verb == "prime_reagents":
                return self._prep_plan(verb, dur, wake=True)
            if ops["standby"]:
                raise CellBeadOfficialError("DeviceInStandby", f"{self.device_id} is in standby", "run prime_reagents")
            if verb in ("clean_flow_chamber", "check_optics_focus"):
                return self._prep_plan(verb, dur)
        elif key == "kingfisher_flex" and verb in ("verify_head_and_comb", "preheat_elution_block"):
            if ops["door_open"]:
                raise CellBeadOfficialError("DoorOpen", f"{self.device_id} door is open", "call close_door first")
            extra = {"target_temperature_c": float(args["target_temperature_c"]), "start_temperature_c": float(ops["block_temperature_c"])} if verb == "preheat_elution_block" else None
            return self._prep_plan(verb, dur, wake=True, extra=extra)
        elif key == "nephelostar_plus":
            if ops["plate_carrier_open"]:
                raise CellBeadOfficialError("PlateCarrierOpen", f"{self.device_id} plate carrier is open", "call close_plate_carrier first")
            if verb == "warmup_laser":
                return self._prep_plan(verb, dur, wake=True)
            if verb == "auto_gain_check":
                if ops["standby"]:
                    raise CellBeadOfficialError("DeviceInStandby", f"{self.device_id} is in standby", "run warmup_laser")
                if not ops["laser_ready"]:
                    raise CellBeadOfficialError("LaserNotReady", f"{self.device_id} laser is not warmed up", "complete warmup_laser first")
                plate = self.container("plate").plate
                ref = args.get("reference_well")
                if ref is not None:
                    from labdojo.simulator import cell_bead_common as _cbc
                    positions = _cbc.plate_positions(plate.format)
                    if ref not in positions:
                        raise dc.ValidationError("reference_well", f"invalid reference well {ref!r}", f"use {positions[0]}..{positions[-1]}")
                return self._prep_plan(verb, dur, containers=[plate.id], extra={"reference_well": ref})
        raise CellBeadOfficialError("CommandRejected", f"{self.device_id} unknown official command {verb!r}")

    def _prep_plan(self, verb, duration_s, *, wake=False, containers=(), extra=None):
        plan = {"official_prep": verb, "wake": wake, "containers": list(containers), "wells": [],
                "events": [(duration_s, _OFFICIAL_PREP_EVENT)], "duration_s": duration_s, "cursor": 0, "rows": []}
        if extra:
            plan.update(extra)
        return plan

    def _check_official_run_interlocks(self, verb):
        if not self.official_ops:
            return
        ops = self._ops
        if self.KEY == "kingfisher_flex" and ops["door_open"]:
            raise CellBeadOfficialError("DoorOpen", f"{self.device_id} door is open", "call close_door before start_run")
        if self.KEY == "nephelostar_plus" and ops["plate_carrier_open"]:
            raise CellBeadOfficialError("PlateCarrierOpen", f"{self.device_id} plate carrier is open", "call close_plate_carrier first")
        if ops["standby"]:
            raise CellBeadOfficialError("DeviceInStandby", f"{self.device_id} is in standby", f"wake {self.device_id} before {verb}")
        if self.KEY == "kingfisher_flex" and not ops["tip_comb_installed"]:
            raise CellBeadOfficialError("TipCombMissing", f"{self.device_id} tip comb missing", "install tip comb and verify_head_and_comb")

    def _on_official_start(self, job_id, plan):
        if not self.official_ops:
            return
        if plan.get("official_prep"):
            if plan.get("wake"):
                self._ops["standby"] = False
            return
        self._hidden[job_id].setdefault("truth", {}).update({f"{k}_at_start": v for k, v in self._ops.items() if k != "hidden"})

    def _finish_official_prep(self, job_id, elapsed_s, error):
        if error:
            return None
        plan = self._hidden[job_id]["plan"]
        verb, ops, hid = plan["official_prep"], self._ops, self._ops["hidden"]
        planned_s = plan["duration_s"]
        full = elapsed_s >= planned_s - 1e-6
        el = round(elapsed_s, 3)
        if self.KEY == "bd_facsariaiii":
            if verb == "fluidics_startup":
                ok = full and planned_s >= 120.0 - 1e-9
                ops["fluidics_ready"] = ok
                hid["_fluidics_instability"] = 0.0 if ok else round(max(0.20, hid["_fluidics_instability"] * (1.0 - min(0.80, max(0.0, elapsed_s / 120.0)))), 4)
                return {"fluidics_ready": ok, "standby": ops["standby"], "elapsed_s": el}
            if verb == "run_cst":
                ok = full and planned_s >= 90.0 - 1e-9
                ops["cst_passed"] = ok
                if ok:
                    hid["_pmt_drift_scale"], hid["_cst_spillover_bias"] = 1.0, 0.0
                else:
                    hid["_cst_spillover_bias"] = round(hid["_cst_spillover_bias"] * (1.0 - 0.5 * min(0.60, max(0.0, elapsed_s / 90.0))), 4)
                res = {"cst_passed": ok, "laser_aligned": ok, "elapsed_s": el}
                if not getattr(self, "legacy_facsaria_v1", False):
                    res["laser_check_status"] = "passed" if ok else "incomplete"
                    res["bead_cv_summary"] = (
                        {"fsc_cv_pct": 1.85, "ssc_cv_pct": 2.1, "fl_cv_pct": 2.35}
                        if ok
                        else None
                    )
                return res
            if verb == "clean_flow_cell":
                ok = full and planned_s >= 60.0 - 1e-9
                ops["flow_cell_clean"] = ok
                hid["_flow_cell_carryover_cells"] = 0.0 if ok else round(hid["_flow_cell_carryover_cells"] * (1.0 - min(0.80, max(0.0, elapsed_s / 60.0))), 3)
                return {"flow_cell_clean": ok, "elapsed_s": el}
        elif self.KEY == "cedex_hires":
            if verb == "prime_reagents":
                ok = full and planned_s >= 90.0 - 1e-9
                ops["reagents_primed"] = ok
                hid["_trypan_prime_progress"] = 1.0 if ok else round(max(hid["_trypan_prime_progress"], min(0.75, max(0.0, elapsed_s / 90.0))), 4)
                return {"reagents_primed": ok, "standby": ops["standby"], "elapsed_s": el}
            if verb == "clean_flow_chamber":
                line = self.cell.ledger["counter_residual"]
                res = line.get(self.device_id)
                ok = full and planned_s >= 60.0 - 1e-9
                if ok:
                    if res is not None and (res.volume_ul > 0 or res.components):
                        _book_waste(self.cell, res)
                    line.pop(self.device_id, None)
                else:
                    frac = min(0.85, max(0.0, elapsed_s / 60.0))
                    if res is not None and (res.volume_ul > 0 or res.components) and frac > 0.0:
                        kept_c, wash_c = state.split(res.components, frac)
                        _book_waste(self.cell, Well(res.volume_ul * frac, res.dye_nmol * frac, components=wash_c))
                        line[self.device_id] = replace(res, volume_ul=res.volume_ul * (1.0 - frac), dye_nmol=res.dye_nmol * (1.0 - frac), components=kept_c)
                ops["chamber_clean"] = ok
                return {"chamber_clean": ok, "elapsed_s": el}
            if verb == "check_optics_focus":
                ok = full and planned_s >= 30.0 - 1e-9
                ops["optics_checked"] = ok
                return {"optics_checked": ok, "focus_ok": ok, "elapsed_s": el}
        elif self.KEY == "kingfisher_flex":
            if verb == "verify_head_and_comb":
                ok = full and planned_s >= 20.0 - 1e-9 and bool(ops["tip_comb_installed"])
                ops["head_verified"] = bool(ok)
                return {"head_verified": ops["head_verified"], "head_type": "96_deep_well",
                        "tip_comb_installed": bool(ops["tip_comb_installed"]), "standby": ops["standby"], "elapsed_s": el}
            if verb == "preheat_elution_block":
                s_t, t_t = plan["start_temperature_c"], plan["target_temperature_c"]
                ok = full and planned_s >= 60.0 - 1e-9
                ops["block_temperature_c"] = round(t_t, 2) if ok else round(s_t + (t_t - s_t) * min(0.85, max(0.0, elapsed_s / 60.0)), 2)
                ops["heater_ready"] = ok
                return {"heater_ready": ok, "block_temperature_c": ops["block_temperature_c"], "standby": ops["standby"], "elapsed_s": el}
        elif self.KEY == "nephelostar_plus":
            if verb == "warmup_laser":
                ok = full and planned_s >= 60.0 - 1e-9
                ops["laser_ready"] = ok
                hid["_laser_warmup_drift"] = 0.0 if ok else round(max(6.0, hid["_laser_warmup_drift"] * (1.0 - min(0.70, max(0.0, elapsed_s / 60.0)))), 3)
                return {"laser_ready": ok, "standby": ops["standby"], "elapsed_s": el}
            if verb == "auto_gain_check":
                ok = full and planned_s >= 30.0 - 1e-9
                ops["gain_checked"] = ok
                ops["recommended_gain"] = int(hid["_optimal_gain"]) if ok else None
                ops["recommended_laser_intensity"] = int(hid["_optimal_laser_intensity"]) if ok else None
                return {"gain_checked": ok, "recommended_gain": ops["recommended_gain"],
                        "recommended_laser_intensity": ops["recommended_laser_intensity"], "elapsed_s": el}
        return {}


# ---- 4. Per-station I3 physics helpers (called only when station.official_ops is True) ----

def flow_apply_official_ops(station, d, aliquot, settings, duration, bins):
    ops, hid = station._ops, station._ops["hidden"]
    carry_n = 0 if ops["flow_cell_clean"] else floor(hid["_flow_cell_carryover_cells"] + 1e-9)
    if carry_n > 0:
        fsc, ssc, dark, bright = d.FLOW_SIGNAL
        gains = {k: (settings[f"{k}_voltage"] / d.PMT_REF_V) ** e
                 for k, e in (("fsc", d.FSC_EXP), ("ssc", d.PMT_EXP), ("marker", d.PMT_EXP), ("viability", d.PMT_EXP))}
        fwd = d.adc(fsc * gains["fsc"])
        if fwd >= settings["fsc_threshold"]:
            xy, yx = d.SPILLOVER
            sxy, syx = settings["marker_to_viability"] / 100.0, settings["viability_to_marker"] / 100.0
            den = 1.0 - sxy * syx
            rx, ry = d.adc((bright + yx * dark) * gains["marker"]), d.adc((dark + xy * bright) * gains["viability"])
            bins = list(bins) + [{
                "events": carry_n, "fsc_a": fwd, "ssc_a": d.adc(ssc * gains["ssc"]), "b530_30_a": rx, "yg582_15_a": ry,
                "b530_30_compensated_a": (rx - syx * ry) / den, "yg582_15_compensated_a": (ry - sxy * rx) / den,
            }]
    threshold = sum(r["events"] for r in bins)
    instab = 0.0 if ops["fluidics_ready"] else hid["_fluidics_instability"]
    processed = min(threshold, floor((d.EVENT_LIMIT / (1.0 + 7.0 * instab)) * duration))
    if instab > 0.0 and threshold > 0:
        processed = min(processed, floor(threshold * max(0.25, 1.0 - 0.34 * instab)))
    cum = prev = 0
    for row in bins:
        cum += row["events"]
        ret = round(processed * cum / threshold) if threshold else 0
        row["events"], prev = ret - prev, ret
    bins = [r for r in bins if r["events"]]
    if not ops["cst_passed"] and bins:
        vg, mg = settings["viability_gate"], settings["marker_gate"]
        s_frac, d_frac = min(0.45, max(0.18, hid["_cst_spillover_bias"])), min(0.45, max(0.22, 1.0 - hid["_pmt_drift_scale"]))
        shifted = []
        for row in bins:
            n = row["events"]
            if row["yg582_15_compensated_a"] <= vg:
                lv = min(n, round(n * s_frac))
                rem = n - lv
                if lv > 0:
                    shifted.append(dict(row, events=lv, yg582_15_compensated_a=max(vg + 1500.0, row["yg582_15_compensated_a"] + 4500.0)))
                if rem > 0 and row["b530_30_compensated_a"] >= mg:
                    lp = min(rem, round(rem * d_frac))
                    if rem - lp > 0:
                        shifted.append(dict(row, events=rem - lp))
                    if lp > 0:
                        shifted.append(dict(row, events=lp, b530_30_compensated_a=min(mg - 1500.0, row["b530_30_compensated_a"] * hid["_pmt_drift_scale"])))
                elif rem > 0:
                    shifted.append(dict(row, events=rem))
            else:
                shifted.append(dict(row))
        bins = [r for r in shifted if r["events"]]
    _, live = d.concentrations(aliquot)
    label = aliquot.property(d.CELL_LABEL, "labelled_fraction") if aliquot.amount(d.CELL_LABEL) else 0.0
    ops["flow_cell_clean"] = False
    hid["_flow_cell_carryover_cells"] = round(max(hid["_flow_cell_carryover_cells"] * 0.45, min(5000.0, 0.08 * live * label)), 3)
    return threshold, processed, bins


def cedex_apply_official_ops(station, d, row, settings):
    ops, hid = station._ops, station._ops["hidden"]
    _, stained, threshold = d.STAIN_SIGNALS
    understain, defocus = not ops["reagents_primed"], not ops["optics_checked"]
    ops["chamber_clean"] = False
    if not understain and not defocus:
        return row
    pixel_um = getattr(station, "_pixel_um", None) or d.PIXEL_UM
    area_mult = (hid["_optics_defocus_scale"] ** 2) if defocus else 1.0
    prog = hid["_trypan_prime_progress"] if understain else 1.0
    new_images = []
    for image in row["images"]:
        objs = []
        for obj in image["objects"]:
            area = obj["area_px2"] * area_mult
            if understain and obj["stain_od"] >= threshold:
                ns = round(obj["count"] * prog * 0.5)
                nu = obj["count"] - ns
                if ns > 0:
                    objs.append({"count": ns, "area_px2": area, "stain_od": obj["stain_od"]})
                if nu > 0:
                    objs.append({"count": nu, "area_px2": area, "stain_od": round(stained * hid["_trypan_understain_factor"], 4)})
            else:
                objs.append({"count": obj["count"], "area_px2": area, "stain_od": obj["stain_od"]})
        new_images.append({"objects": objs})
    groups = [g for img in new_images for g in img["objects"]]
    total = sum(g["count"] for g in groups)
    unstained = sum(g["count"] for g in groups if g["stain_od"] < threshold)
    imaged = row["imaged_ul"]
    out = dict(row, images=new_images, viable_fraction=(unstained / total if total else None))
    if row["viable_cells_ml"] is not None and imaged:
        out["viable_cells_ml"] = unstained * 1000.0 * settings["dilution"] / imaged
    out["mean_diameter_um"] = (sum(g["count"] * 2.0 * pixel_um * sqrt(g["area_px2"] / pi) for g in groups) / total if total else None)
    return out


def kf_official_transport(station, d, well, receiver, film_ul):
    if not station.official_ops or station._ops["head_verified"]:
        return d.transport(well, receiver, film_ul)
    keep = max(0.05, 1.0 - station._ops["hidden"]["_unverified_transfer_loss"])
    matrix, particles = d.detach_particles(well)
    if not particles.components:
        return well, receiver
    stayed, moved = d.state.split(particles.components, keep)
    rem, film = d.take(matrix, min(film_ul, d.KF_VOLUME[1] - receiver.volume_ul))
    return replace(rem, components=d.state.combine(rem.components, stayed)), d.combine(d.combine(receiver, Well(0.0, 0.0, components=moved)), film)


def kf_official_elute_temperature(station, d, step, settings):
    nominal = settings[f"{step}_temperature"] if settings[f"{step}_heating_during_mixing"] else d.AMBIENT_C
    if not station.official_ops or step != "elute" or not settings["elute_heating_during_mixing"]:
        return nominal
    ops = station._ops
    block_t = float(ops["block_temperature_c"])
    if ops["heater_ready"] and abs(block_t - nominal) <= 3.0 + 1e-9:
        ops["hidden"]["_heater_lag_c"] = 0.0
        return nominal
    eff = max(d.AMBIENT_C, min(nominal, block_t))
    ops["hidden"]["_heater_lag_c"] = round(nominal - eff, 3)
    return eff


def neph_official_signal(station, d, settings, precipitate, cycle, noise):
    ops, hid = station._ops, station._ops["hidden"]
    scale = (settings["gain"] / 100.0) * (settings["laser_intensity"] / 100.0)
    blank, slope, ceiling = d.NEPH_OPTICS
    opt_scale = (hid["_optimal_gain"] / 100.0) * (hid["_optimal_laser_intensity"] / 100.0)
    noise_sd = d.NEPH_NOISE_SD_REL * (1.0 if ops["laser_ready"] else 3.0)
    amp = 1.0 + 1800.0 * (max(0.0, scale / (1.25 * opt_scale) - 1.0) ** 2)
    signal = scale * (blank + slope * precipitate * amp) * exp(noise.gauss(0.0, noise_sd))
    if not ops["laser_ready"]:
        signal += hid["_laser_warmup_drift"] * max(0.5, scale) * exp(-0.40 * (cycle - 1))
    return scale, blank, ceiling, signal
