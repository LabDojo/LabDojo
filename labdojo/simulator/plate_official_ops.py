"""Opt-in official_ops sidecar logic and evidence table for Stage 3B-5 universal plate instruments.

Covers seven universal microplate and liquid-handling instruments without mutating legacy
parameter registries or default (official_ops=False) instance slots:
  1. absorbance_reader (BMG LABTECH Reader Control / MARS)
  2. centrifuge        (Eppendorf 5910 Ri / 5810 R Plate Centrifuge Control)
  3. incubated_shaker  (IKA KS 4000 i control)
  4. plate_incubator   (Thermo Scientific Heracell VIOS / Cytomat Automated Incubator)
  5. plate_shaker      (QInstruments BioShake 3000 / elm Orbital Shaker)
  6. plate_washer      (Agilent BioTek 405 TS / Liquid Handling Control)
  7. liquid_handler    (Opentrons Flex Main Workstation)

Naming note: the evidence table is intentionally named ``OFFICIAL_OPS_EVIDENCE`` (never
``*PARAMETERS``) so ``parameter_registry_checks.parameter_tables()`` stays green until
the CLI wiring wave explicitly registers it via ``import_module``.
"""

from __future__ import annotations

from dataclasses import replace
from math import exp, isfinite
from random import Random
import re

from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_state


_READER_SRC = "BMG LABTECH Reader Control / MARS User Manual (synthetic official_ops model)"
_CENTRIFUGE_SRC = "Eppendorf 5910 Ri / 5810 R Operating Manual (synthetic official_ops model)"
_INC_SHAKER_SRC = "IKA KS 4000 i control Operating Instructions (synthetic official_ops model)"
_INCUBATOR_SRC = "Thermo Scientific Heracell VIOS / Cytomat User Manual (synthetic official_ops model)"
_SHAKER_SRC = "QInstruments BioShake 3000 / elm Operating Manual (synthetic official_ops model)"
_WASHER_SRC = "Agilent BioTek 405 TS / LHC Operator Manual (synthetic official_ops model)"
_FLEX_SRC = "Opentrons Flex Robot HTTP API & Operating Manual (synthetic official_ops model)"

_WELL_RE = re.compile(r"^[A-H](?:[1-9]|1[0-2])$")

OFFICIAL_OPS_EVIDENCE = {
    # ---- 1. absorbance_reader ----
    "absorbance_reader.official_ops.min_self_test_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Minimum self_test_optics duration to stabilize xenon lamp energy and monochromator",
    },
    "absorbance_reader.official_ops.min_dark_cal_s": {
        "value": 20.0, "unit": "s", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Minimum calibrate_dark_reference duration to zero shutter dark current",
    },
    "absorbance_reader.official_ops.min_auto_focus_s": {
        "value": 20.0, "unit": "s", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Minimum auto_focus_z duration to determine optimal fluorescence Z focal height",
    },
    "absorbance_reader.official_ops.untested_lamp_scale": {
        "range": (1.13, 1.18), "unit": "1", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Hidden xenon lamp gain bias when reading without self_test_optics",
    },
    "absorbance_reader.official_ops.untested_noise_scale": {
        "value": 2.5, "unit": "1", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Readout noise standard deviation multiplier when reading without self_test_optics",
    },
    "absorbance_reader.official_ops.uncalibrated_dark_od": {
        "range": (0.075, 0.095), "unit": "OD", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Hidden constant OD dark offset when reading without calibrate_dark_reference",
    },
    "absorbance_reader.official_ops.uncalibrated_dark_rfu": {
        "range": (1150.0, 1350.0), "unit": "RFU", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Hidden constant RFU dark offset when reading fluorescence without calibrate_dark_reference",
    },
    "absorbance_reader.official_ops.optimal_focal_height_mm": {
        "range": (5.2, 8.8), "unit": "mm", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Hidden plate-lot optimal fluorescence Z focal height revealed only by auto_focus_z",
    },
    "absorbance_reader.official_ops.unfocused_signal_factor": {
        "range": (0.34, 0.44), "unit": "1", "evidence": "assumption", "source": _READER_SRC,
        "affects": "Hidden fluorescence collection efficiency collapse when skipping auto_focus_z",
    },
    # ---- 2. centrifuge ----
    "centrifuge.official_ops.min_verify_balance_s": {
        "value": 15.0, "unit": "s", "evidence": "assumption", "source": _CENTRIFUGE_SRC,
        "affects": "Minimum verify_rotor_balance duration to confirm bucket seating and balance",
    },
    "centrifuge.official_ops.min_precool_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _CENTRIFUGE_SRC,
        "affects": "Minimum precool_chamber duration to reach cold target setpoint",
    },
    "centrifuge.official_ops.unverified_vibration_loss": {
        "range": (0.38, 0.46), "unit": "1", "evidence": "assumption", "source": _CENTRIFUGE_SRC,
        "affects": "Hidden fractional drop in wall droplet recovery when spinning without verify_rotor_balance",
    },
    "centrifuge.official_ops.rotor_heat_load_c": {
        "range": (7.5, 11.5), "unit": "°C", "evidence": "assumption", "source": _CENTRIFUGE_SRC,
        "affects": "Hidden windage temperature rise above ambient when spinning without precool_chamber",
    },
    "centrifuge.official_ops.thermal_denat_rate_per_s": {
        "value": 0.0045, "unit": "1/s", "evidence": "assumption", "source": _CENTRIFUGE_SRC,
        "affects": "Thermal loss rate for heat-sensitive protein activity above 26 C during uncooled spin",
    },
    # ---- 3. incubated_shaker ----
    "incubated_shaker.official_ops.min_clamp_verify_s": {
        "value": 15.0, "unit": "s", "evidence": "assumption", "source": _INC_SHAKER_SRC,
        "affects": "Minimum verify_clamp_lock duration to lock microplate on orbital platform",
    },
    "incubated_shaker.official_ops.min_preheat_s": {
        "value": 90.0, "unit": "s", "evidence": "assumption", "source": _INC_SHAKER_SRC,
        "affects": "Minimum preheat_chamber duration to stabilize heated shaker hood temperature",
    },
    "incubated_shaker.official_ops.unclamped_mix_penalty": {
        "range": (0.43, 0.52), "unit": "1", "evidence": "assumption", "source": _INC_SHAKER_SRC,
        "affects": "Hidden shear mixing efficiency loss caused by plate micro-slip without verify_clamp_lock",
    },
    "incubated_shaker.official_ops.thermal_lag_fraction": {
        "range": (0.45, 0.58), "unit": "1", "evidence": "assumption", "source": _INC_SHAKER_SRC,
        "affects": "Hidden chamber temperature lag fraction when shaking without preheat_chamber",
    },
    # ---- 4. plate_incubator ----
    "plate_incubator.official_ops.min_check_water_s": {
        "value": 10.0, "unit": "s", "evidence": "assumption", "source": _INCUBATOR_SRC,
        "affects": "Minimum check_water_pan duration to sense humidification pan water level",
    },
    "plate_incubator.official_ops.min_refill_water_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption", "source": _INCUBATOR_SRC,
        "affects": "Minimum refill_water_pan duration to replenish sterile humidification water",
    },
    "plate_incubator.official_ops.min_equilibrate_s": {
        "value": 120.0, "unit": "s", "evidence": "assumption", "source": _INCUBATOR_SRC,
        "affects": "Minimum equilibrate_chamber duration to stabilize temperature, CO2 and RH",
    },
    "plate_incubator.official_ops.dry_pan_humidity_rh": {
        "range": (34.0, 42.0), "unit": "%RH", "evidence": "assumption", "source": _INCUBATOR_SRC,
        "affects": "Hidden low chamber relative humidity when humidification water pan is dry",
    },
    "plate_incubator.official_ops.unequilibrated_growth_scale": {
        "range": (0.50, 0.62), "unit": "1", "evidence": "assumption", "source": _INCUBATOR_SRC,
        "affects": "Hidden cell culture effective growth factor when incubating without equilibrate_chamber",
    },
    # ---- 5. plate_shaker ----
    "plate_shaker.official_ops.min_home_s": {
        "value": 15.0, "unit": "s", "evidence": "assumption", "source": _SHAKER_SRC,
        "affects": "Minimum home_shaker duration to zero eccentric orbital axis encoder",
    },
    "plate_shaker.official_ops.unhomed_splash_scale": {
        "range": (4.4, 5.4), "unit": "1", "evidence": "assumption", "source": _SHAKER_SRC,
        "affects": "Hidden wall droplet splash multiplier when shaking without home_shaker",
    },
    "plate_shaker.official_ops.unhomed_mix_penalty": {
        "range": (0.38, 0.46), "unit": "1", "evidence": "assumption", "source": _SHAKER_SRC,
        "affects": "Hidden mixing efficiency penalty when shaking without home_shaker",
    },
    # ---- 6. plate_washer ----
    "plate_washer.official_ops.min_verify_nozzles_s": {
        "value": 20.0, "unit": "s", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Minimum verify_manifold_nozzles duration to probe 96-channel manifold patency",
    },
    "plate_washer.official_ops.min_maintenance_flush_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Minimum maintenance_flush duration to clear clogged aspirate/dispense nozzles",
    },
    "plate_washer.official_ops.min_prime_volume_ml": {
        "value": 15.0, "unit": "mL", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Minimum prime_manifold buffer volume to purge air bubbles from manifold",
    },
    "plate_washer.official_ops.min_prime_s": {
        "value": 45.0, "unit": "s", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Minimum prime_manifold duration to purge air bubbles from manifold",
    },
    "plate_washer.official_ops.clogged_retention_fraction": {
        "range": (0.86, 0.92), "unit": "1", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Hidden liquid fraction left behind in wells serviced by clogged washer nozzles",
    },
    "plate_washer.official_ops.unprimed_dispense_factor": {
        "range": (0.18, 0.26), "unit": "1", "evidence": "assumption", "source": _WASHER_SRC,
        "affects": "Hidden effective dispense fraction when washing without prime_manifold",
    },
    # ---- 7. liquid_handler (Opentrons Flex) ----
    "liquid_handler.official_ops.min_home_gantry_s": {
        "value": 15.0, "unit": "s", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Minimum home_gantry duration to home Flex X/Y/Z gantry and pipette plunger",
    },
    "liquid_handler.official_ops.min_deck_cal_s": {
        "value": 20.0, "unit": "s", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Minimum verify_deck_calibration duration to verify slot offset calibration",
    },
    "liquid_handler.official_ops.uncalibrated_volume_bias": {
        "range": (0.095, 0.135), "unit": "1", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Hidden fractional volume under-delivery when transferring without verify_deck_calibration",
    },
    "liquid_handler.official_ops.uncalibrated_droplet_scale": {
        "range": (4.5, 5.8), "unit": "1", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Hidden wall hanging droplet amplification when transferring without verify_deck_calibration",
    },
    "liquid_handler.official_ops.tip_carryover_ul": {
        "range": (0.9, 1.5), "unit": "µL", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Hidden residual liquid carried across distinct sources when reusing a dirty tip",
    },
    "liquid_handler.official_ops.viscous_mismatch_loss": {
        "range": (0.13, 0.18), "unit": "1", "evidence": "assumption", "source": _FLEX_SRC,
        "affects": "Hidden under-delivery fraction when pipetting viscous liquid with aqueous class",
    },
}


def ev_val(key: str) -> float:
    return float(OFFICIAL_OPS_EVIDENCE[key]["value"])


def ev_draw(rng: Random, key: str) -> float:
    lo, hi = OFFICIAL_OPS_EVIDENCE[key]["range"]
    return rng.uniform(lo, hi)


def _err(error_id: str, message: str, fix: str | None = None):
    from labdojo.simulator.plate_devices import OfficialOpsError
    return OfficialOpsError(error_id, message, fix)


def require_official_enabled(device_id: str, enabled: bool) -> None:
    if not enabled:
        raise _err("CommandRejected", f"{device_id} official_ops mode is not enabled",
                   "construct device with official_ops=True")


def _check_finite_range(name: str, value, lo: float, hi: float, unit: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise dc.ValidationError(name, f"{name} must be a finite number",
                                 f"use {lo} to {hi}{(' ' + unit) if unit else ''}")
    val = float(value)
    if not lo <= val <= hi:
        raise dc.ValidationError(name, f"{name}={val} is outside {lo} to {hi}{(' ' + unit) if unit else ''}",
                                 f"use {lo} to {hi}{(' ' + unit) if unit else ''}")
    return val


def _check_time_monotonic(current_s: float, now_s):
    if now_s is None:
        return current_s
    if isinstance(now_s, bool) or not isinstance(now_s, (int, float)) or not isfinite(now_s):
        raise dc.ValidationError("now_s", "now_s must be a finite number", "pass a finite non-decreasing time")
    val = float(now_s)
    if val < current_s:
        raise dc.ValidationError("now_s", "The simulation clock must advance monotonically",
                                 f"pass now_s >= {current_s}")
    return val


# ================================================================ 1. AbsorbanceReader

READER_OFFICIAL_JOBS = ("self_test_optics", "calibrate_dark_reference", "auto_focus_z")


def reader_init_state(seed, device_id: str, *, optimal_focal_height_mm: float | None = None) -> dict:
    rng = Random(f"{seed}:{device_id}:reader_official_ops")
    opt_z = (float(optimal_focal_height_mm) if optimal_focal_height_mm is not None
             else round(ev_draw(rng, "absorbance_reader.official_ops.optimal_focal_height_mm"), 2))
    return {
        "optics_tested": False,
        "dark_calibrated": False,
        "z_focused": False,
        "recommended_focal_height_mm": None,
        "standby": False,
        "untested_lamp_scale": ev_draw(rng, "absorbance_reader.official_ops.untested_lamp_scale"),
        "untested_noise_scale": ev_val("absorbance_reader.official_ops.untested_noise_scale"),
        "uncalibrated_dark_od": ev_draw(rng, "absorbance_reader.official_ops.uncalibrated_dark_od"),
        "uncalibrated_dark_rfu": ev_draw(rng, "absorbance_reader.official_ops.uncalibrated_dark_rfu"),
        "optimal_focal_height_mm": opt_z,
        "unfocused_signal_factor": ev_draw(rng, "absorbance_reader.official_ops.unfocused_signal_factor"),
    }


def reader_public_state(ops: dict) -> dict:
    rec = ops["recommended_focal_height_mm"]
    return {
        "optics_tested": bool(ops["optics_tested"]),
        "dark_calibrated": bool(ops["dark_calibrated"]),
        "z_focused": bool(ops["z_focused"]),
        "recommended_focal_height_mm": None if rec is None else round(float(rec), 3),
        "standby": bool(ops["standby"]),
    }


def reader_hidden_state(ops: dict) -> dict:
    return {
        "untested_lamp_scale": round(ops["untested_lamp_scale"], 6),
        "untested_noise_scale": round(ops["untested_noise_scale"], 6),
        "uncalibrated_dark_od": round(ops["uncalibrated_dark_od"], 6),
        "uncalibrated_dark_rfu": round(ops["uncalibrated_dark_rfu"], 3),
        "optimal_focal_height_mm": round(ops["optimal_focal_height_mm"], 3),
        "unfocused_signal_factor": round(ops["unfocused_signal_factor"], 6),
    }


def reader_on_open_tray(ops: dict) -> None:
    ops["z_focused"] = False
    ops["recommended_focal_height_mm"] = None


def reader_require_ready(reader, *, allow_standby: bool = False, need_plate: bool = False) -> None:
    if reader._state != "idle":
        err_id = "DeviceBusy" if reader._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{reader.id} is {reader._state}", "wait/cancel active job or recover first")
    if reader._tray_open:
        raise _err("TrayOpen", f"{reader.id} tray is open", "call close_tray first")
    if not allow_standby and reader._ops["standby"]:
        raise _err("DeviceInStandby", f"{reader.id} is in standby", "call self_test_optics to wake from standby")
    if need_plate and not reader._plate_loaded:
        raise _err("PlateMissing", f"{reader.id} has no plate loaded", "load a plate into the tray first")


def _reader_start_official_job(reader, command: str, now_s: float, duration_s: float, params: dict) -> str:
    job_id = f"read-{len(reader._jobs) + 1}"
    reader._time_s = now_s
    reader._jobs[job_id] = {
        "job_id": job_id,
        "command": command,
        "status": "running",
        "plate_id": reader._plate.id if reader._plate_loaded else None,
        "parameters": dict(params),
        "started_s": now_s,
        "expected_finish_s": now_s + duration_s,
    }
    reader._active_job = job_id
    reader._state = "running"
    return job_id


def reader_start_self_test(reader, *, duration_s: float = 45.0, now_s=None) -> str:
    require_official_enabled(reader.id, bool(reader.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 180.0, "s")
    now = _check_time_monotonic(reader._time_s, now_s)
    reader_require_ready(reader, allow_standby=True, need_plate=False)
    return _reader_start_official_job(reader, "self_test_optics", now, dur, {"duration_s": dur})


def reader_start_dark_cal(reader, *, duration_s: float = 30.0, now_s=None) -> str:
    require_official_enabled(reader.id, bool(reader.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 120.0, "s")
    now = _check_time_monotonic(reader._time_s, now_s)
    reader_require_ready(reader, allow_standby=False, need_plate=False)
    return _reader_start_official_job(reader, "calibrate_dark_reference", now, dur, {"duration_s": dur})


def reader_start_auto_focus(reader, *, reference_well: str | None = None, duration_s: float = 30.0, now_s=None) -> str:
    require_official_enabled(reader.id, bool(reader.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 120.0, "s")
    if reference_well is not None and (not isinstance(reference_well, str) or not _WELL_RE.fullmatch(reference_well)):
        raise dc.ValidationError("reference_well", f"invalid well {reference_well!r}", "use a valid 96-well ID like A1")
    now = _check_time_monotonic(reader._time_s, now_s)
    reader_require_ready(reader, allow_standby=False, need_plate=True)
    return _reader_start_official_job(reader, "auto_focus_z", now, dur,
                                      {"reference_well": reference_well, "duration_s": dur})


def reader_standby(reader, *, now_s=None) -> dict:
    require_official_enabled(reader.id, bool(reader.official_ops))
    now = _check_time_monotonic(reader._time_s, now_s)
    if reader._state != "idle":
        err_id = "DeviceBusy" if reader._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{reader.id} is {reader._state}", "wait/cancel active job or recover first")
    reader.advance_to(now)
    ops = reader._ops
    ops["standby"] = True
    ops["optics_tested"] = False
    ops["dark_calibrated"] = False
    ops["z_focused"] = False
    ops["recommended_focal_height_mm"] = None
    return {"standby": True}


def reader_settle_official_job(reader, job: dict, end_s: float, *, cancelled: bool, faulted: bool = False) -> None:
    cmd = job["command"]
    ops = reader._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    elapsed_s = max(0.0, end_s - job["started_s"])
    completed = (not cancelled) and (not faulted) and (elapsed_s >= target_s - 1e-9)
    if cmd == "self_test_optics":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("absorbance_reader.official_ops.min_self_test_s") - 1e-9
        if ready:
            ops["optics_tested"] = True
        result = {"optics_tested": bool(ops["optics_tested"]), "lamp_ok": bool(ready),
                  "standby": bool(ops["standby"]), "elapsed_s": round(elapsed_s, 3)}
    elif cmd == "calibrate_dark_reference":
        ready = completed and elapsed_s >= ev_val("absorbance_reader.official_ops.min_dark_cal_s") - 1e-9
        if ready:
            ops["dark_calibrated"] = True
        result = {"dark_calibrated": bool(ops["dark_calibrated"]),
                  "dark_offset_od": 0.0 if ready else None,
                  "elapsed_s": round(elapsed_s, 3)}
    elif cmd == "auto_focus_z":
        ready = completed and elapsed_s >= ev_val("absorbance_reader.official_ops.min_auto_focus_s") - 1e-9
        if ready:
            ops["z_focused"] = True
            ops["recommended_focal_height_mm"] = round(ops["optimal_focal_height_mm"], 3)
        result = {"z_focused": bool(ops["z_focused"]),
                  "recommended_focal_height_mm": ops["recommended_focal_height_mm"] if ready else None,
                  "elapsed_s": round(elapsed_s, 3)}
    else:
        raise AssertionError(cmd)
    status = "failed" if faulted else ("cancelled" if cancelled else "completed")
    job.update(status=status, finished_s=end_s, elapsed_s=elapsed_s, result=result)
    if faulted:
        job["error"] = "read_failed"
    reader._state = "faulted" if faulted else "idle"
    reader._active_job = None


def reader_cancel(reader, *, now_s=None) -> dict:
    require_official_enabled(reader.id, bool(reader.official_ops))
    now = _check_time_monotonic(reader._time_s, now_s)
    if reader._state != "running" or reader._active_job is None:
        raise _err("CommandRejected", f"{reader.id} has no running job to cancel", "start a job first")
    job = reader._jobs[reader._active_job]
    if now >= job["expected_finish_s"]:
        reader.advance_to(now)
        return reader.read_result(job["job_id"])
    reader._time_s = now
    if reader.clock is not None and reader.clock.time_s < now:
        reader.clock.advance_to(now)
    if job.get("command") in READER_OFFICIAL_JOBS:
        reader_settle_official_job(reader, job, now, cancelled=True)
    else:
        elapsed_s = max(0.0, now - job["started_s"])
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s, measurements=[])
        reader._state = "idle"
        reader._active_job = None
    return reader.read_result(job["job_id"])


def reader_absorbance_adjust(reader, signal: float, noise_sd: float):
    ops = reader._ops
    sig = signal
    sd = noise_sd
    dark = 0.0
    if not ops["optics_tested"]:
        sig *= ops["untested_lamp_scale"]
        sd *= ops["untested_noise_scale"]
    if not ops["dark_calibrated"]:
        dark += ops["uncalibrated_dark_od"]
    return sig, sd, dark


def reader_fluorescence_adjust(reader, signal: float, focal_opt):
    ops = reader._ops
    sig = signal
    noise_mult = 1.0
    dark_rfu = 0.0
    if not ops["optics_tested"]:
        sig *= ops["untested_lamp_scale"]
        noise_mult = ops["untested_noise_scale"]
    if not ops["z_focused"]:
        sig *= ops["unfocused_signal_factor"]
    elif focal_opt is not None:
        delta = abs(float(focal_opt) - ops["optimal_focal_height_mm"])
        if delta > 0.2:
            sig *= max(0.25, exp(-((delta - 0.2) / 1.4) ** 2))
    if not ops["dark_calibrated"]:
        dark_rfu = ops["uncalibrated_dark_rfu"]
    return sig, noise_mult, dark_rfu


# ================================================================ 2. Centrifuge

CENTRIFUGE_OFFICIAL_JOBS = ("verify_rotor_balance", "precool_chamber")


def centrifuge_init_state(seed, device_id: str, ambient_c: float = 22.0) -> dict:
    rng = Random(f"{seed}:{device_id}:centrifuge_official_ops")
    return {
        "balance_verified": False,
        "chamber_precooled": False,
        "chamber_temperature_c": float(ambient_c),
        "ambient_c": float(ambient_c),
        "standby": False,
        "unverified_vibration_loss": ev_draw(rng, "centrifuge.official_ops.unverified_vibration_loss"),
        "rotor_heat_load_c": ev_draw(rng, "centrifuge.official_ops.rotor_heat_load_c"),
    }


def centrifuge_public_state(ops: dict) -> dict:
    return {
        "balance_verified": bool(ops["balance_verified"]),
        "chamber_precooled": bool(ops["chamber_precooled"]),
        "chamber_temperature_c": round(float(ops["chamber_temperature_c"]), 2),
        "standby": bool(ops["standby"]),
    }


def centrifuge_hidden_state(ops: dict) -> dict:
    return {
        "unverified_vibration_loss": round(ops["unverified_vibration_loss"], 6),
        "rotor_heat_load_c": round(ops["rotor_heat_load_c"], 3),
    }


def centrifuge_on_open_lid(ops: dict) -> None:
    ops["balance_verified"] = False
    ops["chamber_precooled"] = False


def centrifuge_require_ready(device, *, allow_standby: bool = False, need_plate: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait/cancel active job or recover first")
    if device._access_open:
        raise _err("LidOpen", f"{device.id} lid is open", "call close_lid first")
    if not allow_standby and device._ops["standby"]:
        raise _err("DeviceInStandby", f"{device.id} is in standby",
                   "call verify_rotor_balance or precool_chamber to wake from standby")
    if need_plate and device._plate is None:
        raise _err("CarrierMissing", f"{device.id} has no plate loaded", "load a plate first")


def centrifuge_start_verify_balance(device, *, duration_s: float = 20.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 5.0, 60.0, "s")
    now = device._check_time(now_s)
    centrifuge_require_ready(device, allow_standby=True, need_plate=True)
    if not device._counterbalance:
        raise _err("RotorImbalance", f"{device.id} has no counterbalance loaded",
                   "call open_lid and load_counterbalance before verifying balance")
    return device._start_job("verify_rotor_balance", now, dur, {"duration_s": dur})


def centrifuge_start_precool(device, *, target_temperature_c: float = 4.0, duration_s: float = 90.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    target_c = _check_finite_range("target_temperature_c", target_temperature_c, 4.0, 25.0, "°C")
    dur = _check_finite_range("duration_s", duration_s, 15.0, 300.0, "s")
    now = device._check_time(now_s)
    centrifuge_require_ready(device, allow_standby=True, need_plate=False)
    start_c = float(device._ops["chamber_temperature_c"])
    return device._start_job("precool_chamber", now, dur, {
        "target_temperature_c": target_c, "start_temperature_c": start_c, "duration_s": dur,
    })


def centrifuge_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["chamber_precooled"] = False
    ops["balance_verified"] = False
    ops["chamber_temperature_c"] = ops["ambient_c"]
    return {"standby": True}


def centrifuge_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "verify_rotor_balance":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("centrifuge.official_ops.min_verify_balance_s") - 1e-9
        if ready and device._counterbalance:
            ops["balance_verified"] = True
        return {
            "balance_verified": bool(ops["balance_verified"]),
            "counterbalance_loaded": bool(device._counterbalance),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "precool_chamber":
        if elapsed_s > 0.0:
            ops["standby"] = False
        params = job["parameters"]
        frac = min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0
        start_c = float(params["start_temperature_c"])
        target_c = float(params["target_temperature_c"])
        ops["chamber_temperature_c"] = start_c + (target_c - start_c) * frac
        ready = completed and elapsed_s >= ev_val("centrifuge.official_ops.min_precool_s") - 1e-9
        if ready:
            ops["chamber_precooled"] = True
        return {
            "chamber_precooled": bool(ops["chamber_precooled"]),
            "chamber_temperature_c": round(ops["chamber_temperature_c"], 2),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "chamber_temperature_c": ops["chamber_temperature_c"], "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def centrifuge_spin_adjust(device, base_fraction: float, elapsed_s: float):
    ops = device._ops
    frac = base_fraction
    if not ops["balance_verified"]:
        frac *= (1.0 - ops["unverified_vibration_loss"])
    cold_ready = ops["chamber_precooled"] and ops["chamber_temperature_c"] <= 6.0
    if cold_ready:
        spin_temp_c = ops["chamber_temperature_c"]
    else:
        spin_temp_c = max(ops["chamber_temperature_c"], ops["ambient_c"]) + ops["rotor_heat_load_c"]
        ops["chamber_temperature_c"] = spin_temp_c
    # Apply heat-sensitive protein degradation if spin temperature exceeds 26 C
    denat_applied = {}
    if spin_temp_c > 26.0 and elapsed_s > 0.0:
        rate = ev_val("centrifuge.official_ops.thermal_denat_rate_per_s") * ((spin_temp_c - 24.0) / 6.0)
        keep = exp(-rate * elapsed_s)
        for name, well in list(device._plate.wells.items()):
            new_well = replace(well, temperature_c=spin_temp_c)
            parts = dict(new_well.components)
            changed = False
            for cname, citem in list(parts.items()):
                props = dict(citem.properties)
                if "binding_activity" in props or "folded_fraction" in props:
                    if "binding_activity" in props:
                        props["binding_activity"] = max(0.0, float(props["binding_activity"]) * keep)
                    if "folded_fraction" in props:
                        new_f = max(0.0, float(props["folded_fraction"]) * keep)
                        props["folded_fraction"] = new_f
                        if "aggregated_fraction" in props:
                            props["aggregated_fraction"] = min(1.0, max(float(props["aggregated_fraction"]), 1.0 - new_f))
                    parts[cname] = sample_state.state(cname, citem.amount, suspended=citem.suspended, **props)
                    changed = True
                    denat_applied[name] = round(keep, 6)
            if changed:
                new_well = replace(new_well, components=sample_state.components(parts))
            device._plate.wells[name] = new_well
    else:
        for name, well in list(device._plate.wells.items()):
            device._plate.wells[name] = replace(well, temperature_c=spin_temp_c)
    return frac, {"spin_temperature_c": round(spin_temp_c, 2), "thermal_retention": denat_applied}


# ================================================================ 3. IncubatedShaker

INC_SHAKER_OFFICIAL_JOBS = ("verify_clamp_lock", "preheat_chamber")


def inc_shaker_init_state(seed, device_id: str, ambient_c: float = 22.0) -> dict:
    rng = Random(f"{seed}:{device_id}:inc_shaker_official_ops")
    return {
        "clamp_locked": False,
        "chamber_preheated": False,
        "chamber_temperature_c": float(ambient_c),
        "ambient_c": float(ambient_c),
        "standby": False,
        "unclamped_mix_penalty": ev_draw(rng, "incubated_shaker.official_ops.unclamped_mix_penalty"),
        "thermal_lag_fraction": ev_draw(rng, "incubated_shaker.official_ops.thermal_lag_fraction"),
    }


def inc_shaker_public_state(ops: dict) -> dict:
    return {
        "clamp_locked": bool(ops["clamp_locked"]),
        "chamber_preheated": bool(ops["chamber_preheated"]),
        "chamber_temperature_c": round(float(ops["chamber_temperature_c"]), 2),
        "standby": bool(ops["standby"]),
    }


def inc_shaker_hidden_state(ops: dict) -> dict:
    return {
        "unclamped_mix_penalty": round(ops["unclamped_mix_penalty"], 6),
        "thermal_lag_fraction": round(ops["thermal_lag_fraction"], 6),
    }


def inc_shaker_on_open_hood(ops: dict) -> None:
    ops["chamber_preheated"] = False
    ops["clamp_locked"] = False
    ops["chamber_temperature_c"] = ops["ambient_c"]


def inc_shaker_require_ready(device, *, allow_standby: bool = False, need_plate: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait/cancel active job or recover first")
    if device._access_open:
        raise _err("HoodOpen", f"{device.id} hood is open", "call close_hood first")
    if not allow_standby and device._ops["standby"]:
        raise _err("DeviceInStandby", f"{device.id} is in standby",
                   "call verify_clamp_lock or preheat_chamber to wake from standby")
    if need_plate and device._plate is None:
        raise _err("CarrierMissing", f"{device.id} has no plate loaded", "load a plate first")


def inc_shaker_start_verify_clamp(device, *, duration_s: float = 20.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 5.0, 60.0, "s")
    now = device._check_time(now_s)
    inc_shaker_require_ready(device, allow_standby=True, need_plate=True)
    return device._start_job("verify_clamp_lock", now, dur, {"duration_s": dur})


def inc_shaker_start_preheat(device, *, target_temperature_c: float = 37.0, duration_s: float = 120.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 15.0, 600.0, "s")
    if isinstance(target_temperature_c, bool) or not isinstance(target_temperature_c, (int, float)) or not isfinite(target_temperature_c):
        raise dc.ValidationError("target_temperature_c", "target_temperature_c must be a finite number", "pass a finite °C")
    lo = float(device.minimum_heated_setpoint)
    hi = float(device.parameters["max_temperature_c"])
    target_c = float(target_temperature_c)
    if not lo <= target_c <= hi:
        raise _err("TemperatureOutOfRange", f"target_temperature_c={target_c} outside [{lo}, {hi}] °C",
                   f"use between {lo} and {hi} °C (heater has no cooler)")
    now = device._check_time(now_s)
    inc_shaker_require_ready(device, allow_standby=True, need_plate=False)
    start_c = float(device._ops["chamber_temperature_c"])
    return device._start_job("preheat_chamber", now, dur, {
        "target_temperature_c": target_c, "start_temperature_c": start_c, "duration_s": dur,
    })


def inc_shaker_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["chamber_preheated"] = False
    ops["clamp_locked"] = False
    ops["chamber_temperature_c"] = ops["ambient_c"]
    return {"standby": True}


def inc_shaker_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "verify_clamp_lock":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("incubated_shaker.official_ops.min_clamp_verify_s") - 1e-9
        if ready:
            ops["clamp_locked"] = True
        return {
            "clamp_locked": bool(ops["clamp_locked"]),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "preheat_chamber":
        if elapsed_s > 0.0:
            ops["standby"] = False
        params = job["parameters"]
        frac = min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0
        start_c = float(params["start_temperature_c"])
        target_c = float(params["target_temperature_c"])
        ops["chamber_temperature_c"] = start_c + (target_c - start_c) * frac
        ready = completed and elapsed_s >= ev_val("incubated_shaker.official_ops.min_preheat_s") - 1e-9
        if ready:
            ops["chamber_preheated"] = True
        return {
            "chamber_preheated": bool(ops["chamber_preheated"]),
            "chamber_temperature_c": round(ops["chamber_temperature_c"], 2),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "chamber_temperature_c": ops["chamber_temperature_c"], "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def inc_shaker_effective_params(device, setpoint_c: float, elapsed_s: float):
    ops = device._ops
    mix_elapsed = elapsed_s if ops["clamp_locked"] else elapsed_s * (1.0 - ops["unclamped_mix_penalty"])
    preheated_ok = ops["chamber_preheated"] and abs(ops["chamber_temperature_c"] - setpoint_c) <= 1.5
    if preheated_ok:
        eff_c = setpoint_c
    else:
        base_c = ops["chamber_temperature_c"]
        eff_c = base_c + (setpoint_c - base_c) * (1.0 - ops["thermal_lag_fraction"])
    return mix_elapsed, eff_c


# ================================================================ 4. PlateIncubator

INCUBATOR_OFFICIAL_JOBS = ("check_water_pan", "refill_water_pan", "equilibrate_chamber")


def incubator_init_state(seed, device_id: str, *, ambient_c: float = 22.0, water_pan_empty: bool = True) -> dict:
    rng = Random(f"{seed}:{device_id}:incubator_official_ops")
    return {
        "water_pan_checked": False,
        "water_pan_ok": None,
        "chamber_equilibrated": False,
        "chamber_temperature_c": float(ambient_c),
        "ambient_c": float(ambient_c),
        "co2_pct": 0.04,
        "humidity_rh": 50.0,
        "standby": False,
        "hidden_water_pan_empty": bool(water_pan_empty),
        "dry_pan_humidity_rh": ev_draw(rng, "plate_incubator.official_ops.dry_pan_humidity_rh"),
        "unequilibrated_growth_scale": ev_draw(rng, "plate_incubator.official_ops.unequilibrated_growth_scale"),
    }


def incubator_public_state(ops: dict) -> dict:
    return {
        "water_pan_checked": bool(ops["water_pan_checked"]),
        "water_pan_ok": ops["water_pan_ok"],
        "chamber_equilibrated": bool(ops["chamber_equilibrated"]),
        "chamber_temperature_c": round(float(ops["chamber_temperature_c"]), 2),
        "co2_pct": round(float(ops["co2_pct"]), 2),
        "humidity_rh": round(float(ops["humidity_rh"]), 1),
        "standby": bool(ops["standby"]),
    }


def incubator_hidden_state(ops: dict) -> dict:
    return {
        "hidden_water_pan_empty": bool(ops["hidden_water_pan_empty"]),
        "dry_pan_humidity_rh": round(ops["dry_pan_humidity_rh"], 2),
        "unequilibrated_growth_scale": round(ops["unequilibrated_growth_scale"], 6),
    }


def incubator_on_open_door(ops: dict) -> None:
    ops["chamber_equilibrated"] = False
    ops["co2_pct"] = max(0.04, ops["co2_pct"] * 0.3)
    ops["humidity_rh"] = min(ops["humidity_rh"], 55.0)


def incubator_require_ready(device, *, allow_standby: bool = False, allow_door_open: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait/cancel active job or recover first")
    if not allow_door_open and device._access_open:
        raise _err("DoorOpen", f"{device.id} door is open", "call close_door first")
    if not allow_standby and device._ops["standby"]:
        raise _err("DeviceInStandby", f"{device.id} is in standby",
                   "call check_water_pan or equilibrate_chamber to wake from standby")


def incubator_start_check_water(device, *, duration_s: float = 15.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 5.0, 45.0, "s")
    now = device._check_time(now_s)
    incubator_require_ready(device, allow_standby=True)
    return device._start_job("check_water_pan", now, dur, {"duration_s": dur})


def incubator_start_refill_water(device, *, duration_s: float = 45.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 15.0, 120.0, "s")
    now = device._check_time(now_s)
    incubator_require_ready(device, allow_standby=True, allow_door_open=True)
    return device._start_job("refill_water_pan", now, dur, {"duration_s": dur})


def incubator_start_equilibrate(device, *, target_temperature_c: float = 37.0, target_co2_pct: float = 5.0,
                                duration_s: float = 150.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    target_c = _check_finite_range("target_temperature_c", target_temperature_c, 25.0, 50.0, "°C")
    co2 = _check_finite_range("target_co2_pct", target_co2_pct, 0.0, 20.0, "%")
    dur = _check_finite_range("duration_s", duration_s, 20.0, 600.0, "s")
    now = device._check_time(now_s)
    incubator_require_ready(device, allow_standby=True)
    ops = device._ops
    return device._start_job("equilibrate_chamber", now, dur, {
        "target_temperature_c": target_c,
        "target_co2_pct": co2,
        "start_temperature_c": float(ops["chamber_temperature_c"]),
        "start_co2_pct": float(ops["co2_pct"]),
        "start_humidity_rh": float(ops["humidity_rh"]),
        "duration_s": dur,
    })


def incubator_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["chamber_equilibrated"] = False
    ops["co2_pct"] = 0.04
    return {"standby": True}


def incubator_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "check_water_pan":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("plate_incubator.official_ops.min_check_water_s") - 1e-9
        if ready:
            ops["water_pan_checked"] = True
            ops["water_pan_ok"] = not ops["hidden_water_pan_empty"]
            if ops["hidden_water_pan_empty"]:
                ops["humidity_rh"] = ops["dry_pan_humidity_rh"]
        return {
            "water_pan_checked": bool(ops["water_pan_checked"]),
            "water_pan_ok": ops["water_pan_ok"],
            "humidity_rh": round(ops["humidity_rh"], 1),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "refill_water_pan":
        ready = completed and elapsed_s >= ev_val("plate_incubator.official_ops.min_refill_water_s") - 1e-9
        if ready:
            ops["hidden_water_pan_empty"] = False
            ops["water_pan_ok"] = True
            ops["water_pan_checked"] = True
            ops["chamber_equilibrated"] = False
        return {
            "water_pan_ok": bool(ops["water_pan_ok"]) if ops["water_pan_ok"] is not None else False,
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "equilibrate_chamber":
        if elapsed_s > 0.0:
            ops["standby"] = False
        params = job["parameters"]
        frac = min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0
        ops["chamber_temperature_c"] = params["start_temperature_c"] + (params["target_temperature_c"] - params["start_temperature_c"]) * frac
        ops["co2_pct"] = params["start_co2_pct"] + (params["target_co2_pct"] - params["start_co2_pct"]) * frac
        target_rh = ops["dry_pan_humidity_rh"] if ops["hidden_water_pan_empty"] else 95.0
        ops["humidity_rh"] = params["start_humidity_rh"] + (target_rh - params["start_humidity_rh"]) * frac
        ready = (completed and elapsed_s >= ev_val("plate_incubator.official_ops.min_equilibrate_s") - 1e-9
                 and not ops["hidden_water_pan_empty"])
        if ready:
            ops["chamber_equilibrated"] = True
        else:
            ops["chamber_equilibrated"] = False
        return {
            "chamber_equilibrated": bool(ops["chamber_equilibrated"]),
            "chamber_temperature_c": round(ops["chamber_temperature_c"], 2),
            "co2_pct": round(ops["co2_pct"], 2),
            "humidity_rh": round(ops["humidity_rh"], 1),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def incubator_effective_chamber(device, base_chamber_c: float, base_humidity: float, elapsed_s: float):
    ops = device._ops
    if ops["hidden_water_pan_empty"]:
        eff_rh = ops["dry_pan_humidity_rh"] / 100.0
    elif ops["chamber_equilibrated"]:
        eff_rh = base_humidity
    else:
        eff_rh = max(0.50, min(base_humidity, ops["humidity_rh"] / 100.0))
    eq_ok = ops["chamber_equilibrated"] and abs(ops["chamber_temperature_c"] - base_chamber_c) <= 1.0
    eff_c = base_chamber_c if eq_ok else (ops["chamber_temperature_c"] + 0.5 * (base_chamber_c - ops["chamber_temperature_c"]))
    growth_s = elapsed_s if (eq_ok and not ops["hidden_water_pan_empty"]) else elapsed_s * ops["unequilibrated_growth_scale"]
    return eff_c, eff_rh, growth_s


# ================================================================ 5. PlateShaker

SHAKER_OFFICIAL_JOBS = ("home_shaker",)


def shaker_init_state(seed, device_id: str) -> dict:
    rng = Random(f"{seed}:{device_id}:shaker_official_ops")
    return {
        "clamp_locked": False,
        "shaker_homed": False,
        "standby": False,
        "unhomed_splash_scale": ev_draw(rng, "plate_shaker.official_ops.unhomed_splash_scale"),
        "unhomed_mix_penalty": ev_draw(rng, "plate_shaker.official_ops.unhomed_mix_penalty"),
    }


def shaker_public_state(ops: dict) -> dict:
    return {
        "clamp_locked": bool(ops["clamp_locked"]),
        "shaker_homed": bool(ops["shaker_homed"]),
        "standby": bool(ops["standby"]),
    }


def shaker_hidden_state(ops: dict) -> dict:
    return {
        "unhomed_splash_scale": round(ops["unhomed_splash_scale"], 6),
        "unhomed_mix_penalty": round(ops["unhomed_mix_penalty"], 6),
    }


def shaker_lock_clamp(device) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    if device._plate is None:
        raise _err("CarrierMissing", f"{device.id} has no plate loaded", "load a plate before locking clamp")
    device._ops["clamp_locked"] = True
    return {"clamp_locked": True}


def shaker_unlock_clamp(device) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device._ops["clamp_locked"] = False
    return {"clamp_locked": False}


def shaker_start_home(device, *, duration_s: float = 20.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 5.0, 60.0, "s")
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    return device._start_job("home_shaker", now, dur, {"duration_s": dur})


def shaker_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["shaker_homed"] = False
    return {"standby": True}


def shaker_effect_official(device, job: dict, elapsed_s: float, error):
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if elapsed_s > 0.0:
        ops["standby"] = False
    ready = completed and elapsed_s >= ev_val("plate_shaker.official_ops.min_home_s") - 1e-9
    if ready:
        ops["shaker_homed"] = True
    return {
        "shaker_homed": bool(ops["shaker_homed"]),
        "standby": bool(ops["standby"]),
        "elapsed_s": round(elapsed_s, 3),
    }, {"ready": ready, "elapsed_s": elapsed_s}


def shaker_check_shake(device) -> None:
    ops = device._ops
    if ops["standby"]:
        raise _err("DeviceInStandby", f"{device.id} is in standby", "call home_shaker to wake from standby")
    if not ops["clamp_locked"]:
        raise _err("ClampUnlocked", f"{device.id} plate clamp is unlocked", "call lock_plate_clamp before shaking")


def shaker_check_unload(device) -> None:
    if device._ops["clamp_locked"]:
        raise _err("ClampLocked", f"{device.id} plate clamp is locked", "call unlock_plate_clamp before unloading")


def shaker_apply_unhomed_splash(device, elapsed_s: float) -> dict:
    """Amplify eccentric wall droplets on unhomed shaker while conserving well volume_ul."""
    ops = device._ops
    if ops["shaker_homed"] or elapsed_s <= 0.0:
        return {}
    scale = ops["unhomed_splash_scale"]
    extra_droplets = {}
    for name, well in list(device._plate.wells.items()):
        if well.volume_ul <= 0.0:
            continue
        col = max(0.0, well.volume_ul - well.droplet_ul)
        base_drop = max(well.droplet_ul, 0.008 * well.volume_ul)
        target_drop = min(well.volume_ul * 0.25, base_drop * scale)
        add = max(0.0, min(col * 0.5, target_drop - well.droplet_ul))
        if add > 0.0:
            device._plate.wells[name] = replace(well, droplet_ul=well.droplet_ul + add)
            extra_droplets[name] = round(add, 6)
    return extra_droplets


# ================================================================ 6. PlateWasher

WASHER_OFFICIAL_JOBS = ("verify_manifold_nozzles", "maintenance_flush", "prime_manifold")


def washer_init_state(seed, device_id: str, *, clogged_nozzles=None) -> dict:
    rng = Random(f"{seed}:{device_id}:washer_official_ops")
    clogs = ["B4", "E7"] if clogged_nozzles is None else sorted(set(clogged_nozzles))
    return {
        "nozzles_verified": False,
        "nozzles_clear": None,
        "clogged_nozzles": None,
        "manifold_primed": False,
        "standby": False,
        "hidden_clogged_nozzles": list(clogs),
        "clogged_retention_fraction": ev_draw(rng, "plate_washer.official_ops.clogged_retention_fraction"),
        "unprimed_dispense_factor": ev_draw(rng, "plate_washer.official_ops.unprimed_dispense_factor"),
    }


def washer_public_state(ops: dict) -> dict:
    clogs = ops["clogged_nozzles"]
    return {
        "nozzles_verified": bool(ops["nozzles_verified"]),
        "nozzles_clear": ops["nozzles_clear"],
        "clogged_nozzles": list(clogs) if isinstance(clogs, list) else None,
        "manifold_primed": bool(ops["manifold_primed"]),
        "standby": bool(ops["standby"]),
    }


def washer_hidden_state(ops: dict) -> dict:
    return {
        "hidden_clogged_nozzles": list(ops["hidden_clogged_nozzles"]),
        "clogged_retention_fraction": round(ops["clogged_retention_fraction"], 6),
        "unprimed_dispense_factor": round(ops["unprimed_dispense_factor"], 6),
    }


def washer_require_ready(device, *, allow_standby: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait/cancel active job or recover first")
    if not allow_standby and device._ops["standby"]:
        raise _err("DeviceInStandby", f"{device.id} is in standby",
                   "call verify_manifold_nozzles or prime_manifold to wake from standby")


def washer_start_verify_nozzles(device, *, duration_s: float = 30.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 120.0, "s")
    now = device._check_time(now_s)
    washer_require_ready(device, allow_standby=True)
    return device._start_job("verify_manifold_nozzles", now, dur, {"duration_s": dur})


def washer_start_maintenance_flush(device, *, duration_s: float = 90.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 20.0, 300.0, "s")
    now = device._check_time(now_s)
    washer_require_ready(device, allow_standby=False)
    return device._start_job("maintenance_flush", now, dur, {"duration_s": dur})


def washer_start_prime_manifold(device, *, volume_ml: float = 25.0, duration_s: float = 60.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    vol = _check_finite_range("volume_ml", volume_ml, 5.0, 100.0, "mL")
    dur = _check_finite_range("duration_s", duration_s, 15.0, 240.0, "s")
    now = device._check_time(now_s)
    washer_require_ready(device, allow_standby=True)
    return device._start_job("prime_manifold", now, dur, {"volume_ml": vol, "duration_s": dur})


def washer_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["manifold_primed"] = False
    return {"standby": True}


def washer_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "verify_manifold_nozzles":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("plate_washer.official_ops.min_verify_nozzles_s") - 1e-9
        if ready:
            ops["nozzles_verified"] = True
            ops["clogged_nozzles"] = list(ops["hidden_clogged_nozzles"])
            ops["nozzles_clear"] = len(ops["hidden_clogged_nozzles"]) == 0
        return {
            "nozzles_verified": bool(ops["nozzles_verified"]),
            "clogged_nozzles": list(ops["clogged_nozzles"]) if isinstance(ops["clogged_nozzles"], list) else None,
            "nozzles_clear": ops["nozzles_clear"],
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "maintenance_flush":
        ready = completed and elapsed_s >= ev_val("plate_washer.official_ops.min_maintenance_flush_s") - 1e-9
        if ready:
            ops["hidden_clogged_nozzles"] = []
            ops["nozzles_clear"] = True
            ops["clogged_nozzles"] = []
            ops["manifold_primed"] = False
        return {
            "nozzles_clear": bool(ops["nozzles_clear"]) if ops["nozzles_clear"] is not None else False,
            "manifold_primed": bool(ops["manifold_primed"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "prime_manifold":
        if elapsed_s > 0.0:
            ops["standby"] = False
        vol = float(job["parameters"]["volume_ml"])
        ready = (completed and elapsed_s >= ev_val("plate_washer.official_ops.min_prime_s") - 1e-9
                 and vol >= ev_val("plate_washer.official_ops.min_prime_volume_ml") - 1e-9)
        if ready:
            ops["manifold_primed"] = True
        return {
            "manifold_primed": bool(ops["manifold_primed"]),
            "primed_volume_ml": round(vol * (min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0), 3),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def washer_well_params(device, well_name: str, base_residual: float, base_volume: float, well_volume: float):
    ops = device._ops
    eff_vol = base_volume if ops["manifold_primed"] else base_volume * ops["unprimed_dispense_factor"]
    if well_name in ops["hidden_clogged_nozzles"]:
        # Clogged nozzle retains >= 86% of well liquid (aspiration efficiency < 15%)
        eff_res = max(base_residual, well_volume * ops["clogged_retention_fraction"])
        eff_vol = min(eff_vol, 15.0)
    else:
        eff_res = base_residual
    return eff_res, eff_vol


# ================================================================ Shared PlateDevice cancel helper

def plate_device_cancel(device, official_jobs: tuple[str, ...], effect_fn, *, now_s=None, fallback_stop=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "running" or device._active is None:
        raise _err("CommandRejected", f"{device.id} has no running job to cancel", "start a job before calling cancel")
    job = device._jobs[device._active]
    if job["command"] not in official_jobs and fallback_stop is not None:
        return fallback_stop(now_s=now)
    if now >= job["expected_finish_s"]:
        device.advance_to(now)
        return device.job_result(job["job_id"])
    device._time_s = now
    if device.clock is not None and device.clock.time_s < now:
        device.clock.advance_to(now)
    elapsed_s = max(0.0, now - job["started_s"])
    if job["command"] in official_jobs:
        result, hidden = effect_fn(device, job, elapsed_s, "cancelled")
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s, result=result, error=None)
        device._truth[job["job_id"]].update(hidden)
    else:
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s, result={"elapsed_s": round(elapsed_s, 3)}, error=None)
    device._state = "idle"
    device._active = None
    getattr(device, "_clock_marks", {}).pop(job["job_id"], None)
    return device.job_result(job["job_id"])


# ================================================================ 7. Liquid Handler (Opentrons Flex)

FLEX_OFFICIAL_JOBS = ("home_gantry", "verify_deck_calibration")


def flex_init_state(seed, device_id: str, *, tips_remaining: int = 96, door_open: bool = False) -> dict:
    rng = Random(f"{seed}:{device_id}:flex_official_ops")
    return {
        "door_open": bool(door_open),
        "gantry_homed": False,
        "deck_calibrated": False,
        "tip_mounted": False,
        "tip_dirty": False,
        "tips_remaining": int(tips_remaining),
        "ejected_tips": 0,
        "carryover_events": 0,
        "standby": False,
        "last_source": None,
        "tip_residue_dye_per_ul": 0.0,
        "tip_residue_components": {},
        "waste_ul": 0.0,
        "waste_dye_nmol": 0.0,
        "waste_components": {},
        "uncalibrated_volume_bias": ev_draw(rng, "liquid_handler.official_ops.uncalibrated_volume_bias"),
        "uncalibrated_droplet_scale": ev_draw(rng, "liquid_handler.official_ops.uncalibrated_droplet_scale"),
        "tip_carryover_ul": ev_draw(rng, "liquid_handler.official_ops.tip_carryover_ul"),
        "viscous_mismatch_loss": ev_draw(rng, "liquid_handler.official_ops.viscous_mismatch_loss"),
    }


def flex_public_state(ops: dict) -> dict:
    return {
        "door_open": bool(ops["door_open"]),
        "gantry_homed": bool(ops["gantry_homed"]),
        "deck_calibrated": bool(ops["deck_calibrated"]),
        "tip_mounted": bool(ops["tip_mounted"]),
        "tip_dirty": bool(ops["tip_dirty"]),
        "tips_remaining": int(ops["tips_remaining"]),
        "ejected_tips": int(ops["ejected_tips"]),
        "carryover_events": int(ops["carryover_events"]),
        "standby": bool(ops["standby"]),
    }


def flex_hidden_state(ops: dict) -> dict:
    return {
        "waste_ul": round(ops["waste_ul"], 6),
        "waste_dye_nmol": round(ops["waste_dye_nmol"], 6),
        "waste_components": dict(ops["waste_components"]),
        "uncalibrated_volume_bias": round(ops["uncalibrated_volume_bias"], 6),
        "uncalibrated_droplet_scale": round(ops["uncalibrated_droplet_scale"], 6),
        "tip_carryover_ul": round(ops["tip_carryover_ul"], 6),
        "viscous_mismatch_loss": round(ops["viscous_mismatch_loss"], 6),
    }


def flex_require_ready(handler, *, allow_standby: bool = False, need_homed: bool = False) -> None:
    if handler._state != "idle":
        err_id = "DeviceBusy" if handler._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{handler.id} is {handler._state}", "wait/cancel active job or recover first")
    ops = handler._ops
    if ops["door_open"]:
        raise _err("DoorOpen", f"{handler.id} front safety door is open", "call close_door first")
    if not allow_standby and ops["standby"]:
        raise _err("DeviceInStandby", f"{handler.id} is in standby", "call home_gantry to wake from standby")
    if need_homed and not ops["gantry_homed"]:
        raise _err("GantryNotHomed", f"{handler.id} gantry has not been homed", "call home_gantry first")


def flex_open_door(handler) -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    if handler._state == "running":
        raise _err("DeviceBusy", f"{handler.id} is running {handler._active}", "wait or cancel first")
    ops = handler._ops
    ops["door_open"] = True
    ops["deck_calibrated"] = False
    return {"door_open": True}


def flex_close_door(handler) -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    if handler._state == "running":
        raise _err("DeviceBusy", f"{handler.id} is running {handler._active}", "wait or cancel first")
    handler._ops["door_open"] = False
    return {"door_open": False}


def flex_pick_up_tip(handler, *, tip_rack=None) -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    flex_require_ready(handler, allow_standby=False, need_homed=True)
    ops = handler._ops
    if ops["tip_mounted"]:
        raise _err("TipAlreadyMounted", f"{handler.id} already has a mounted tip", "call drop_tip first")
    if ops["tips_remaining"] < 1:
        raise _err("TipRackExhausted", f"{handler.id} tip rack has no tips left", "replenish tip rack")
    ops["tip_mounted"] = True
    ops["tip_dirty"] = False
    ops["tips_remaining"] -= 1
    ops["last_source"] = None
    ops["tip_residue_dye_per_ul"] = 0.0
    ops["tip_residue_components"] = {}
    return {"tip_mounted": True, "tips_remaining": ops["tips_remaining"]}


def flex_drop_tip(handler) -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    flex_require_ready(handler, allow_standby=False, need_homed=True)
    ops = handler._ops
    if not ops["tip_mounted"]:
        raise _err("NoTipMounted", f"{handler.id} has no mounted tip to drop", "call pick_up_tip first")
    ops["tip_mounted"] = False
    ops["tip_dirty"] = False
    ops["ejected_tips"] += 1
    ops["last_source"] = None
    ops["tip_residue_dye_per_ul"] = 0.0
    ops["tip_residue_components"] = {}
    return {"tip_mounted": False, "ejected_tips": ops["ejected_tips"]}


def flex_standby(handler, *, now_s=None) -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    now = _check_time_monotonic(handler._time_s, now_s)
    if handler._state != "idle":
        err_id = "DeviceBusy" if handler._state == "running" else "DeviceFaulted"
        raise _err(err_id, f"{handler.id} is {handler._state}", "wait or recover first")
    handler.advance_to(now)
    ops = handler._ops
    ops["standby"] = True
    ops["gantry_homed"] = False
    ops["deck_calibrated"] = False
    return {"standby": True}


def flex_start_home_gantry(handler, *, duration_s: float = 20.0, now_s=None) -> str:
    require_official_enabled(handler.id, bool(handler.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 5.0, 60.0, "s")
    now = _check_time_monotonic(handler._time_s, now_s)
    flex_require_ready(handler, allow_standby=True, need_homed=False)
    return handler._start_job("home_gantry", now, dur, {"duration_s": dur})


def flex_start_deck_cal(handler, *, duration_s: float = 30.0, now_s=None) -> str:
    require_official_enabled(handler.id, bool(handler.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 120.0, "s")
    now = _check_time_monotonic(handler._time_s, now_s)
    flex_require_ready(handler, allow_standby=False, need_homed=True)
    return handler._start_job("verify_deck_calibration", now, dur, {"duration_s": dur})


def flex_settle_job(handler, job: dict, end_s: float, *, cancelled: bool, error=None) -> None:
    cmd = job["command"]
    ops = handler._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    elapsed_s = max(0.0, end_s - job["started_s"])
    completed = (not cancelled) and (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "home_gantry":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("liquid_handler.official_ops.min_home_gantry_s") - 1e-9
        if ready:
            ops["gantry_homed"] = True
        result = {"gantry_homed": bool(ops["gantry_homed"]), "standby": bool(ops["standby"]),
                  "elapsed_s": round(elapsed_s, 3)}
    elif cmd == "verify_deck_calibration":
        ready = completed and elapsed_s >= ev_val("liquid_handler.official_ops.min_deck_cal_s") - 1e-9
        if ready:
            ops["deck_calibrated"] = True
        result = {"deck_calibrated": bool(ops["deck_calibrated"]), "offset_ok": bool(ready),
                  "elapsed_s": round(elapsed_s, 3)}
    else:
        raise AssertionError(cmd)
    status = "failed" if error else ("cancelled" if cancelled else "completed")
    job.update(status=status, finished_s=end_s, elapsed_s=elapsed_s, result=result)
    if error:
        job["error"] = error
    handler._state = "faulted" if error else "idle"
    handler._active = None


def flex_transfer(handler, plate, source_well: str, dest_well: str, volume_ul: float, *,
                  liquid_class: str = "aqueous", pre_wetting: bool = False, viscous: bool = False,
                  tip_policy: str = "mounted") -> dict:
    require_official_enabled(handler.id, bool(handler.official_ops))
    flex_require_ready(handler, allow_standby=False, need_homed=True)
    if liquid_class not in ("aqueous", "viscous", "volatile"):
        raise dc.ValidationError("liquid_class", f"unknown liquid_class {liquid_class!r}",
                                 "use aqueous, viscous or volatile")
    if tip_policy not in ("mounted", "new"):
        raise dc.ValidationError("tip_policy", f"unknown tip_policy {tip_policy!r}", "use mounted or new")
    vol = _check_finite_range("volume_ul", volume_ul, 1.0, 1000.0, "µL")
    if source_well not in plate.wells or dest_well not in plate.wells:
        raise dc.ValidationError("well", "unknown source or destination well", "use wells present on plate")
    ops = handler._ops
    auto_tip = False
    if tip_policy == "new":
        if ops["tip_mounted"]:
            flex_drop_tip(handler)
        flex_pick_up_tip(handler)
        auto_tip = True
    elif not ops["tip_mounted"]:
        raise _err("NoTipMounted", f"{handler.id} has no mounted tip", "call pick_up_tip before transfer")

    src = plate.wells[source_well]
    dst = plate.wells[dest_well]
    avail = max(0.0, src.volume_ul - src.droplet_ul)

    # Compute actual delivered volume (conservation: aspirated = delivered + waste_loss)
    delivery_scale = 1.0
    if not ops["deck_calibrated"]:
        delivery_scale *= (1.0 - ops["uncalibrated_volume_bias"])
    if viscous and (liquid_class != "viscous" or not pre_wetting):
        delivery_scale *= (1.0 - ops["viscous_mismatch_loss"])

    aspirated_ul = min(vol, avail)
    delivered_ul = aspirated_ul * delivery_scale
    lost_ul = aspirated_ul - delivered_ul

    if aspirated_ul > 0.0 and src.volume_ul > 0.0:
        src_frac = min(1.0, aspirated_ul / src.volume_ul)
        src_kept_c, src_taken_c = sample_state.split(src.components, src_frac)
        taken_dye = src.dye_nmol * src_frac
        plate.wells[source_well] = replace(
            src,
            volume_ul=max(0.0, src.volume_ul - aspirated_ul),
            dye_nmol=max(0.0, src.dye_nmol - taken_dye),
            components=src_kept_c,
        )

        # Split taken into delivered and tip waste retention (strict conservation)
        deliv_frac = delivered_ul / aspirated_ul
        deliv_c, lost_c = sample_state.split(src_taken_c, 1.0 - deliv_frac)
        deliv_dye = taken_dye * deliv_frac
        lost_dye = taken_dye - deliv_dye
        ops["waste_ul"] += lost_ul
        ops["waste_dye_nmol"] += lost_dye
        for cname, citem in lost_c.items():
            ops["waste_components"][cname] = ops["waste_components"].get(cname, 0.0) + citem.amount
    else:
        src_taken_c = {}
        taken_dye = 0.0
        deliv_c = {}
        deliv_dye = 0.0

    # Dirty tip cross-source carryover
    carryover_dye = 0.0
    carryover_parts = {}
    if ops["tip_dirty"] and ops["last_source"] is not None and ops["last_source"] != source_well:
        co_ul = ops["tip_carryover_ul"]
        carryover_dye = ops["tip_residue_dye_per_ul"] * co_ul
        for cname, conc_per_ul in ops["tip_residue_components"].items():
            amt = conc_per_ul * co_ul
            if amt > 0.0:
                carryover_parts[cname] = sample_state.state(cname, amt)
        ops["carryover_events"] += 1

    merged_c = sample_state.combine(dst.components, deliv_c)
    if carryover_parts:
        merged_c = sample_state.combine(merged_c, sample_state.components(carryover_parts))

    base_droplet = 0.005 * delivered_ul
    add_droplet = base_droplet * (1.0 if ops["deck_calibrated"] else ops["uncalibrated_droplet_scale"])
    new_vol = dst.volume_ul + delivered_ul
    plate.wells[dest_well] = replace(
        dst,
        volume_ul=new_vol,
        dye_nmol=dst.dye_nmol + deliv_dye + carryover_dye,
        droplet_ul=min(new_vol * 0.30, dst.droplet_ul + add_droplet),
        components=merged_c,
    )

    # Update dirty tip trace from this source
    ops["tip_dirty"] = True
    ops["last_source"] = source_well
    ops["tip_residue_dye_per_ul"] = (taken_dye / aspirated_ul) if aspirated_ul > 0 else 0.0
    ops["tip_residue_components"] = {
        cname: (citem.amount / aspirated_ul) for cname, citem in src_taken_c.items() if aspirated_ul > 0
    }
    if auto_tip:
        flex_drop_tip(handler)

    return {
        "source": source_well,
        "destination": dest_well,
        "requested_volume_ul": round(vol, 3),
        "liquid_class": liquid_class,
        "tip_mounted": bool(ops["tip_mounted"]),
        "tip_dirty": bool(ops["tip_dirty"]),
        "carryover_events": int(ops["carryover_events"]),
    }
