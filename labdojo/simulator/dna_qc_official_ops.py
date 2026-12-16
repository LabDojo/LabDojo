"""Opt-in official_ops sidecar logic and evidence table for Stage 3B-3 DNA instruments.

Covers four DNA synthesis and QC/sequencing instruments without mutating legacy
module exports, parameter tables, or default (official_ops=False) instance slots:
  1. mermade_192e (LGC Biosearch MerMade 192E Control Software)
  2. agilent_5400 (Agilent ProSize / Fragment Analyzer 5400 Control Software)
  3. qubit_flex (Thermo Scientific Qubit Flex Fluorometer OS)
  4. seqstudio (Applied Biosystems SeqStudio Instrument Software)

Cold-import safety: this module MUST NOT import ``dna_qc_devices`` or ``dna_qc_qubit``
at module top level so ``validate_dna_qc_devices_split`` cold-import checks pass.
"""

from __future__ import annotations

from dataclasses import replace
from math import isfinite
from random import Random

from labdojo.simulator import device_commands as dc
from labdojo.simulator.plate_devices import OfficialOpsError


_MERMADE_SRC = "LGC Biosearch Technologies MerMade 192E User Manual & Brochure (synthetic official_ops model)"
_FA_SRC = "Agilent 5400 Fragment Analyzer System Manual & ProSize Data Analysis (synthetic official_ops model)"
_QUBIT_SRC = "Thermo Scientific Qubit Flex Fluorometer User Guide MAN0017865 (synthetic official_ops model)"
_SEQ_SRC = "Applied Biosystems SeqStudio Genetic Analyzer User Guide MAN0018646 (synthetic official_ops model)"

OFFICIAL_OPS_EVIDENCE = {
    # ---- mermade_192e ----
    "mermade.official_ops.min_prime_s": {
        "value": 90.0, "unit": "s", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Minimum prime_reagent_lines duration to clear air from 7 reagent lines",
    },
    "mermade.official_ops.prime_ml_per_bottle": {
        "value": 1.2, "unit": "mL", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Reagent volume consumed per bottle during full prime_reagent_lines (booked to waste)",
    },
    "mermade.official_ops.min_flush_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Minimum flush_manifolds duration to dry manifold and vacuum chamber with anhydrous wash",
    },
    "mermade.official_ops.flush_wash_ml": {
        "value": 3.0, "unit": "mL", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Wash solvent consumed during full flush_manifolds (booked to waste)",
    },
    "mermade.official_ops.min_vacuum_check_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Minimum vacuum_check duration to reveal plate vacuum seal integrity",
    },
    "mermade.official_ops.unprimed_delivery_factor": {
        "range": (0.30, 0.42), "unit": "1", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Hidden effective monomer delivery multiplier when synthesizing without prime_reagent_lines",
    },
    "mermade.official_ops.moisture_coupling_penalty": {
        "range": (0.04, 0.06), "unit": "1", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Hidden per-cycle coupling efficiency loss when manifolds were not flushed dry",
    },
    "mermade.official_ops.leaky_plate_coupling_penalty": {
        "range": (0.07, 0.10), "unit": "1", "evidence": "assumption", "source": _MERMADE_SRC,
        "affects": "Hidden coupling efficiency drop when synthesizing blindly on a vacuum-leaky column plate",
    },
    # ---- agilent_5400 ----
    "fa.official_ops.min_flush_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _FA_SRC,
        "affects": "Minimum flush_capillaries duration to clear residual gel and dye from capillary array",
    },
    "fa.official_ops.min_optics_check_s": {
        "value": 30.0, "unit": "s", "evidence": "assumption", "source": _FA_SRC,
        "affects": "Minimum check_optics duration to calibrate LED intensity and CCD dark/gain baseline",
    },
    "fa.official_ops.unflushed_efficiency_penalty": {
        "range": (0.32, 0.42), "unit": "1", "evidence": "assumption", "source": _FA_SRC,
        "affects": "Hidden fractional drop in capillary signal efficiency without flush_capillaries",
    },
    "fa.official_ops.unflushed_size_shift_bp": {
        "range": (18.0, 26.0), "unit": "bp", "evidence": "assumption", "source": _FA_SRC,
        "affects": "Hidden systematic fragment size shift caused by residual polymer without flush_capillaries",
    },
    "fa.official_ops.unchecked_optics_gain_bias": {
        "range": (0.24, 0.34), "unit": "1", "evidence": "assumption", "source": _FA_SRC,
        "affects": "Hidden CCD detector gain bias on conc_ng_ul when running without check_optics",
    },
    # ---- qubit_flex ----
    "qubit.official_ops.min_verify_optics_s": {
        "value": 20.0, "unit": "s", "evidence": "assumption", "source": _QUBIT_SRC,
        "affects": "Minimum verify_optics duration to validate LED excitation and photodiode reference",
    },
    "qubit.official_ops.min_incubate_s": {
        "value": 120.0, "unit": "s", "evidence": "spec", "source": _QUBIT_SRC,
        "affects": "Required 2-minute dark room-temperature dye incubation duration before Qubit reading",
    },
    "qubit.official_ops.unverified_led_bias": {
        "range": (0.76, 0.84), "unit": "1", "evidence": "assumption", "source": _QUBIT_SRC,
        "affects": "Hidden LED excitation drift factor applied to sample readings without verify_optics",
    },
    "qubit.official_ops.unincubated_binding_cap": {
        "range": (0.56, 0.66), "unit": "1", "evidence": "assumption", "source": _QUBIT_SRC,
        "affects": "Hidden incomplete dye equilibration multiplier when reading without 120 s incubate_strip",
    },
    # ---- seqstudio ----
    "seqstudio.official_ops.min_prime_polymer_s": {
        "value": 90.0, "unit": "s", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Minimum prime_polymer duration to fill 4-capillary array with bubble-free POP-1 polymer",
    },
    "seqstudio.official_ops.min_spatial_cal_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Minimum spatial_calibration duration for 4-capillary optical alignment and dye matrix",
    },
    "seqstudio.official_ops.min_preheat_oven_s": {
        "value": 60.0, "unit": "s", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Minimum preheat_oven duration to stabilize capillary oven at 60 C",
    },
    "seqstudio.official_ops.nominal_oven_c": {
        "value": 60.0, "unit": "°C", "evidence": "spec", "source": _SEQ_SRC,
        "affects": "Nominal capillary electrophoresis oven operating temperature",
    },
    "seqstudio.official_ops.ambient_oven_c": {
        "value": 22.0, "unit": "°C", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Ambient starting and standby oven temperature",
    },
    "seqstudio.official_ops.unprimed_crl_scale": {
        "range": (0.50, 0.60), "unit": "1", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Hidden read-length degradation factor when sequencing without prime_polymer",
    },
    "seqstudio.official_ops.uncalibrated_qv_penalty": {
        "range": (13.0, 17.0), "unit": "QV", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Hidden dye pull-up crosstalk QV penalty when sequencing without spatial_calibration",
    },
    "seqstudio.official_ops.cold_oven_bp_scale": {
        "range": (0.65, 0.75), "unit": "1", "evidence": "assumption", "source": _SEQ_SRC,
        "affects": "Hidden long-fragment migration truncation factor when oven is not preheated to 60 C",
    },
}


def ev_val(key: str) -> float:
    return float(OFFICIAL_OPS_EVIDENCE[key]["value"])


def ev_draw(rng: Random, key: str) -> float:
    lo, hi = OFFICIAL_OPS_EVIDENCE[key]["range"]
    return rng.uniform(lo, hi)


def _check_finite_range(name: str, value, lo: float, hi: float, unit: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise dc.ValidationError(name, f"{name} must be a finite number", f"use {lo} to {hi}{(' ' + unit) if unit else ''}")
    val = float(value)
    if not lo <= val <= hi:
        raise dc.ValidationError(name, f"{name}={val} is outside {lo} to {hi}{(' ' + unit) if unit else ''}",
                                 f"use {lo} to {hi}{(' ' + unit) if unit else ''}")
    return val


def require_official_enabled(device_id: str, enabled: bool) -> None:
    if not enabled:
        raise OfficialOpsError(
            "CommandRejected",
            f"{device_id} official_ops mode is not enabled",
            "construct device with official_ops=True",
        )


# ================================================================ 1. MerMade 192E

MERMADE_OFFICIAL_VERBS = ("prime_reagent_lines", "flush_manifolds", "vacuum_check")


def mermade_init_state(seed, device_id: str, *, leaky_plate: str | None = None) -> dict:
    rng = Random(f"{seed}:{device_id}:mermade_official_ops")
    return {
        "lines_primed": False,
        "manifolds_flushed": False,
        "vacuum_checked": False,
        "plate_vacuum_ok": None,
        "standby": False,
        "hidden_leaky_plate": leaky_plate,
        "unprimed_delivery_factor": ev_draw(rng, "mermade.official_ops.unprimed_delivery_factor"),
        "moisture_coupling_penalty": ev_draw(rng, "mermade.official_ops.moisture_coupling_penalty"),
        "leaky_plate_coupling_penalty": ev_draw(rng, "mermade.official_ops.leaky_plate_coupling_penalty"),
    }


def mermade_public_state(ops: dict) -> dict:
    pvo = ops["plate_vacuum_ok"]
    return {
        "lines_primed": bool(ops["lines_primed"]),
        "manifolds_flushed": bool(ops["manifolds_flushed"]),
        "vacuum_checked": bool(ops["vacuum_checked"]),
        "plate_vacuum_ok": dict(pvo) if isinstance(pvo, dict) else None,
        "standby": bool(ops["standby"]),
    }


def mermade_hidden_state(ops: dict) -> dict:
    return {
        "hidden_leaky_plate": ops["hidden_leaky_plate"],
        "unprimed_delivery_factor": round(ops["unprimed_delivery_factor"], 6),
        "moisture_coupling_penalty": round(ops["moisture_coupling_penalty"], 6),
        "leaky_plate_coupling_penalty": round(ops["leaky_plate_coupling_penalty"], 6),
    }


def mermade_on_open_door(ops: dict) -> None:
    ops["vacuum_checked"] = False
    ops["plate_vacuum_ok"] = None


def mermade_standby(station) -> dict:
    require_official_enabled(station.device_id, bool(getattr(station, "official_ops", False)))
    if station.active is not None:
        raise OfficialOpsError("DeviceBusy", f"{station.device_id} is running {station.active}",
                               "wait for the active job or cancel it")
    if station.state == "faulted":
        raise OfficialOpsError("DeviceFaulted", f"{station.device_id} is faulted", "call recover first")
    ops = station._ops
    ops["standby"] = True
    ops["lines_primed"] = False
    ops["manifolds_flushed"] = False
    return {"standby": True, "lines_primed": False, "manifolds_flushed": False}


def mermade_check_interlocks(station, verb: str) -> None:
    ops = station._ops
    if station.head_door_open:
        raise OfficialOpsError("HeadDoorOpen", f"{station.device_id} head door is open",
                               "call close_head_door before running")
    if ops["standby"] and verb not in ("prime_reagent_lines", "flush_manifolds"):
        raise OfficialOpsError("DeviceInStandby", f"{station.device_id} is in standby",
                               "call prime_reagent_lines or flush_manifolds to wake from standby")


def mermade_plan_official(station, verb: str, args: dict, reagents: tuple[str, ...], plate_positions: tuple[str, ...]) -> dict:
    mermade_check_interlocks(station, verb)
    if verb == "prime_reagent_lines":
        duration_s = _check_finite_range("duration_s", args.get("duration_s", 120.0), 20.0, 300.0, "s")
        per_bottle = ev_val("mermade.official_ops.prime_ml_per_bottle")
        containers = []
        bottles = {}
        for pos in reagents:
            bottle = station.container(pos)
            if bottle.well.volume_ul < per_bottle * 1000.0 - 1e-6:
                raise OfficialOpsError("InsufficientReagent", f"{pos} holds less than {per_bottle:.2f} mL",
                                       "refill reagent bottle before priming")
            containers.append(bottle.id)
            bottles[pos] = per_bottle
        return {"verb": verb, "duration_s": duration_s, "containers": containers, "bottles": bottles}

    if verb == "flush_manifolds":
        duration_s = _check_finite_range("duration_s", args.get("duration_s", 90.0), 15.0, 300.0, "s")
        wash_ml = ev_val("mermade.official_ops.flush_wash_ml")
        bottle = station.container("wash")
        if bottle.well.volume_ul < wash_ml * 1000.0 - 1e-6:
            raise OfficialOpsError("InsufficientReagent", f"wash holds less than {wash_ml:.2f} mL",
                                   "refill wash bottle before flushing manifolds")
        return {"verb": verb, "duration_s": duration_s, "containers": [bottle.id], "bottles": {"wash": wash_ml}}

    if verb == "vacuum_check":
        duration_s = _check_finite_range("duration_s", args.get("duration_s", 45.0), 10.0, 120.0, "s")
        req_plate = args.get("plate")
        if req_plate is not None:
            if req_plate not in plate_positions:
                raise dc.ValidationError("plate", f"{req_plate!r} is not a plate position",
                                         f"use one of {', '.join(plate_positions)}")
            targets = [req_plate]
            containers = [station.container(req_plate).id]
        else:
            targets = [pos for pos in plate_positions if pos in station.tray]
            if not targets:
                raise OfficialOpsError("CarrierMissing", "no column plate is loaded",
                                       "load a column plate at left or right")
            containers = [station.tray[pos] for pos in targets]
        return {"verb": verb, "duration_s": duration_s, "targets": targets, "containers": containers}

    raise dc.ValidationError("action", f"unknown MerMade official action {verb!r}",
                             f"use one of {', '.join(MERMADE_OFFICIAL_VERBS)}")


def mermade_simulate_official(station, plan: dict, stop_s: float | None, state_mod) -> dict:
    verb = plan["verb"]
    target_s = float(plan["duration_s"])
    completed = stop_s is None or stop_s >= target_s - 1e-9
    elapsed_s = target_s if completed else max(0.0, float(stop_s))
    frac = min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0

    if verb in ("prime_reagent_lines", "flush_manifolds"):
        wells = {}
        waste_ul = 0.0
        for pos, vol_ml in sorted(plan["bottles"].items()):
            bottle = station.cell.containers[station.tray[pos]]
            take_ul = min(bottle.well.volume_ul, vol_ml * 1000.0 * frac)
            kept = (state_mod.split(bottle.well.components, take_ul / bottle.well.volume_ul)[0]
                    if bottle.well.volume_ul > 0 and take_ul > 0 else bottle.well.components)
            wells[bottle.id] = (replace(bottle.well, volume_ul=bottle.well.volume_ul - take_ul, components=kept), None, None)
            waste_ul += take_ul
        min_s = ev_val("mermade.official_ops.min_prime_s" if verb == "prime_reagent_lines" else "mermade.official_ops.min_flush_s")
        ready = completed and elapsed_s >= min_s - 1e-9
        woke = elapsed_s > 0.0
        flag_key = "lines_primed" if verb == "prime_reagent_lines" else "manifolds_flushed"
        res = {
            flag_key: ready,
            "standby": False if woke else bool(station._ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }
        return {
            "wells": wells,
            "ledger": {"waste": ({}, waste_ul)},
            "duration_s": round(elapsed_s, 6),
            "result": res,
            "truth": {"verb": verb, "ready": ready, "woke": woke, "elapsed_s": elapsed_s, "waste_ul": waste_ul},
        }

    # vacuum_check
    min_s = ev_val("mermade.official_ops.min_vacuum_check_s")
    ready = completed and elapsed_s >= min_s - 1e-9
    leaky = station._ops["hidden_leaky_plate"]
    plate_ok = {pos: (pos != leaky) for pos in plan["targets"]} if ready else None
    res = {
        "vacuum_checked": ready,
        "plate_vacuum_ok": plate_ok,
        "elapsed_s": round(elapsed_s, 3),
    }
    return {
        "duration_s": round(elapsed_s, 6),
        "result": res,
        "truth": {"verb": verb, "ready": ready, "plate_vacuum_ok": plate_ok, "elapsed_s": elapsed_s},
    }


def mermade_finish_official(station, job_id: str, elapsed_s: float, error) -> None:
    truth = station._hidden[job_id]["truth"]
    verb = truth["verb"]
    ops = station._ops
    if verb == "prime_reagent_lines":
        if truth.get("woke"):
            ops["standby"] = False
        if not error and truth.get("ready"):
            ops["lines_primed"] = True
    elif verb == "flush_manifolds":
        if truth.get("woke"):
            ops["standby"] = False
        if not error and truth.get("ready"):
            ops["manifolds_flushed"] = True
    elif verb == "vacuum_check":
        if not error and truth.get("ready"):
            ops["vacuum_checked"] = True
            prev = dict(ops["plate_vacuum_ok"]) if isinstance(ops["plate_vacuum_ok"], dict) else {}
            prev.update(truth["plate_vacuum_ok"] or {})
            ops["plate_vacuum_ok"] = prev


def mermade_effective_efficiencies(station, settings: dict, plate_pos: str, base_detrit: float, base_coupling: float, base_capping: float, chemistry: dict):
    ops = station._ops
    if not ops["lines_primed"]:
        eff_eq = settings["monomer_equivalents"] * ops["unprimed_delivery_factor"]
        contact = (settings["coupling_time"] + 0.5) * eff_eq / chemistry["eq_ref"]
        coupling = station._ce_max * (1.0 - _exp(-contact / chemistry["coupling_min"]))
    else:
        coupling = base_coupling
    if not ops["manifolds_flushed"]:
        coupling = max(0.05, coupling - ops["moisture_coupling_penalty"])
    if ops["hidden_leaky_plate"] is not None and plate_pos == ops["hidden_leaky_plate"]:
        coupling = max(0.05, coupling - ops["leaky_plate_coupling_penalty"])
    return base_detrit, coupling, base_capping


def _exp(x: float) -> float:
    from math import exp
    return exp(x)


# ================================================================ 2. Agilent 5400 Fragment Analyzer

FA_OFFICIAL_JOBS = ("flush_capillaries", "check_optics")


def fa_init_state(seed, device_id: str) -> dict:
    rng = Random(f"{seed}:{device_id}:fa_official_ops")
    return {
        "capillaries_flushed": False,
        "optics_checked": False,
        "standby": False,
        "unflushed_efficiency_penalty": ev_draw(rng, "fa.official_ops.unflushed_efficiency_penalty"),
        "unflushed_size_shift_bp": ev_draw(rng, "fa.official_ops.unflushed_size_shift_bp"),
        "unchecked_optics_gain_bias": ev_draw(rng, "fa.official_ops.unchecked_optics_gain_bias"),
    }


def fa_run_progress(started_s: float, expected_finish_s: float, now_s: float) -> dict:
    """Nominal Agilent 5400 CE separation stage and progress percentage from elapsed time only."""
    duration_s = float(expected_finish_s) - float(started_s)
    frac = 1.0 if duration_s <= 0.0 else max(0.0, min(1.0, (float(now_s) - float(started_s)) / duration_s))
    if frac < 0.10:
        stage = "pre_run_rinse"
    elif frac < 0.25:
        stage = "marker_injection"
    elif frac < 0.40:
        stage = "sample_injection"
    elif frac < 0.92:
        stage = "separation"
    else:
        stage = "post_run_wash"
    return {"run_stage": stage, "progress_pct": round(100.0 * frac, 1)}


def fa_public_state(ops: dict, *, active_job: dict | None = None, now_s: float | None = None) -> dict:
    state = {
        "capillaries_flushed": bool(ops["capillaries_flushed"]),
        "optics_checked": bool(ops["optics_checked"]),
        "standby": bool(ops["standby"]),
        "run_stage": None,
        "progress_pct": None,
    }
    if active_job is not None and active_job.get("command") == "run" and now_s is not None:
        state.update(fa_run_progress(active_job["started_s"], active_job["expected_finish_s"], now_s))
    return state


def fa_hidden_state(ops: dict) -> dict:
    return {
        "unflushed_efficiency_penalty": round(ops["unflushed_efficiency_penalty"], 6),
        "unflushed_size_shift_bp": round(ops["unflushed_size_shift_bp"], 6),
        "unchecked_optics_gain_bias": round(ops["unchecked_optics_gain_bias"], 6),
    }


def fa_require_ready(device, *, allow_standby: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise OfficialOpsError(err_id, f"{device.id} is {device._state}",
                               "wait/cancel active job or recover first")
    if device._access_open:
        raise OfficialOpsError("DrawerOpen", f"{device.id} sample drawer is open",
                               "call close_drawer first")
    if not allow_standby and device._ops["standby"]:
        raise OfficialOpsError("DeviceInStandby", f"{device.id} capillaries are parked in standby",
                               "call flush_capillaries first")


def fa_start_flush(device, *, duration_s: float = 90.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 15.0, 300.0, "s")
    now = device._start_time(now_s, dur)
    fa_require_ready(device, allow_standby=True)
    return device._start_job("flush_capillaries", now, dur, {"duration_s": dur})


def fa_start_check_optics(device, *, duration_s: float = 45.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 180.0, "s")
    now = device._start_time(now_s, dur)
    fa_require_ready(device, allow_standby=False)
    return device._start_job("check_optics", now, dur, {"duration_s": dur})


def fa_park_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise OfficialOpsError(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["capillaries_flushed"] = False
    ops["optics_checked"] = False
    device._conditioned = False
    return {"standby": True, "parked": True, "capillaries_flushed": False, "optics_checked": False, "conditioned": False}


def fa_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "flush_capillaries":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("fa.official_ops.min_flush_s") - 1e-9
        if ready:
            ops["capillaries_flushed"] = True
        return {
            "capillaries_flushed": bool(ops["capillaries_flushed"]),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "check_optics":
        ready = completed and elapsed_s >= ev_val("fa.official_ops.min_optics_check_s") - 1e-9
        if ready:
            ops["optics_checked"] = True
        return {
            "optics_checked": bool(ops["optics_checked"]),
            "ccd_ready": bool(ready),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def fa_cancel(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "running" or device._active is None:
        raise OfficialOpsError("CommandRejected", f"{device.id} has no running job to cancel",
                               "start a job before calling cancel")
    job = device._jobs[device._active]
    if now >= job["expected_finish_s"]:
        device.advance_to(now)
        return device.job_result(job["job_id"])
    device._time_s = now
    if device.clock is not None and device.clock.time_s < now:
        device.clock.advance_to(now)
    elapsed_s = max(0.0, now - job["started_s"])
    if job["command"] in FA_OFFICIAL_JOBS:
        result, hidden = fa_effect_official(device, job, elapsed_s, "cancelled")
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s, result=result, error=None)
        device._truth[job["job_id"]].update(hidden)
    elif job["command"] == "condition":
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s,
                   result={"conditioned": False, "elapsed_s": round(elapsed_s, 3)}, error=None)
    else:
        device._aliquots.pop(job["job_id"], None)
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s,
                   result={"size_unit": None, "ladder_calibration": None, "wells": {}, "elapsed_s": round(elapsed_s, 3)},
                   error=None)
    device._state = "idle"
    device._active = None
    getattr(device, "_clock_marks", {}).pop(job["job_id"], None)
    return device.job_result(job["job_id"])


def fa_signal_and_size_adjust(device, base_signal: float, sized_bp: float):
    ops = device._ops
    sig = base_signal
    size = sized_bp
    if not ops["capillaries_flushed"]:
        sig *= (1.0 - ops["unflushed_efficiency_penalty"])
        size = size + ops["unflushed_size_shift_bp"]
    if not ops["optics_checked"]:
        sig *= (1.0 + ops["unchecked_optics_gain_bias"])
    return sig, size


# ================================================================ 3. Thermo Qubit Flex

QUBIT_OFFICIAL_JOBS = ("verify_optics", "incubate_strip")


def qubit_init_state(seed, device_id: str) -> dict:
    rng = Random(f"{seed}:{device_id}:qubit_official_ops")
    return {
        "optics_verified": False,
        "strip_incubated": False,
        "incubated_s": 0.0,
        "standby": False,
        "unverified_led_bias": ev_draw(rng, "qubit.official_ops.unverified_led_bias"),
        "unincubated_binding_cap": ev_draw(rng, "qubit.official_ops.unincubated_binding_cap"),
    }


def qubit_public_state(ops: dict) -> dict:
    return {
        "optics_verified": bool(ops["optics_verified"]),
        "strip_incubated": bool(ops["strip_incubated"]),
        "incubated_s": round(float(ops["incubated_s"]), 3),
        "standby": bool(ops["standby"]),
    }


def qubit_hidden_state(ops: dict) -> dict:
    return {
        "unverified_led_bias": round(ops["unverified_led_bias"], 6),
        "unincubated_binding_cap": round(ops["unincubated_binding_cap"], 6),
    }


def qubit_require_ready(device, *, allow_standby: bool = False, need_strip: bool = False) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "reading" or device._state == "running" else "DeviceFaulted"
        raise OfficialOpsError(err_id, f"{device.id} is {device._state}", "wait or cancel active job first")
    if device._access_open:
        raise OfficialOpsError("LidOpen", f"{device.id} sample lid is open", "call close_lid first")
    if not allow_standby and device._ops["standby"]:
        raise OfficialOpsError("DeviceInStandby", f"{device.id} is in standby",
                               "call verify_optics to wake from standby")
    if need_strip and device._plate is None:
        raise OfficialOpsError("CarrierMissing", "No tube strip is seated", "load a tube strip first")


def qubit_start_verify_optics(device, *, duration_s: float = 30.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 10.0, 120.0, "s")
    now = device._check_time(now_s)
    qubit_require_ready(device, allow_standby=True, need_strip=False)
    job_id = device._start_job("verify_optics", now, dur, {"duration_s": dur})
    device._state = "reading"
    return job_id


def qubit_start_incubate_strip(device, *, duration_s: float = 120.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 15.0, 300.0, "s")
    now = device._check_time(now_s)
    qubit_require_ready(device, allow_standby=False, need_strip=True)
    job_id = device._start_job("incubate_strip", now, dur, {"duration_s": dur})
    device._state = "reading"
    return job_id


def qubit_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        raise OfficialOpsError("DeviceBusy", f"{device.id} is {device._state}", "wait or cancel active job first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["optics_verified"] = False
    return {"standby": True, "optics_verified": False}


def qubit_effect_official(device, job: dict, elapsed_s: float, error):
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    completed = (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "verify_optics":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("qubit.official_ops.min_verify_optics_s") - 1e-9
        if ready:
            ops["optics_verified"] = True
        return {
            "optics_verified": bool(ops["optics_verified"]),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "elapsed_s": elapsed_s}
    if cmd == "incubate_strip":
        if elapsed_s > 0.0:
            ops["incubated_s"] = float(ops["incubated_s"]) + float(elapsed_s)
        ready = ops["incubated_s"] >= ev_val("qubit.official_ops.min_incubate_s") - 1e-9
        if ready:
            ops["strip_incubated"] = True
        return {
            "strip_incubated": bool(ops["strip_incubated"]),
            "incubated_s": round(ops["incubated_s"], 3),
            "elapsed_s": round(elapsed_s, 3),
        }, {"ready": ready, "incubated_s": ops["incubated_s"], "elapsed_s": elapsed_s}
    raise AssertionError(cmd)


def qubit_cancel(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state not in ("running", "reading") or device._active is None:
        raise OfficialOpsError("CommandRejected", f"{device.id} has no running job to cancel",
                               "start a job before calling cancel")
    job = device._jobs[device._active]
    if now >= job["expected_finish_s"]:
        device.advance_to(now)
        return device.job_result(job["job_id"])
    device._time_s = now
    if device.clock is not None and device.clock.time_s < now:
        device.clock.advance_to(now)
    elapsed_s = max(0.0, now - job["started_s"])
    if job["command"] in QUBIT_OFFICIAL_JOBS:
        result, hidden = qubit_effect_official(device, job, elapsed_s, "cancelled")
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s, result=result, error=None)
        device._truth[job["job_id"]].update(hidden)
    else:
        device._acquisition = None
        job.update(status="cancelled", finished_s=now, elapsed_s=elapsed_s,
                   result={"assay": job["parameters"].get("assay"), "tubes": {}, "elapsed_s": round(elapsed_s, 3)},
                   error=None)
    device._state = "idle"
    device._active = None
    getattr(device, "_clock_marks", {}).pop(job["job_id"], None)
    return device.job_result(job["job_id"])


def qubit_sample_rfu_scale(device, is_standard: bool) -> float:
    ops = device._ops
    scale = 1.0
    if not is_standard and not ops["optics_verified"]:
        scale *= ops["unverified_led_bias"]
    if not is_standard and not ops["strip_incubated"]:
        scale *= ops["unincubated_binding_cap"]
    return scale


# ================================================================ 4. Applied Biosystems SeqStudio

SEQ_OFFICIAL_JOBS = ("prime_polymer", "spatial_calibration", "preheat_oven")


def seq_init_state(seed, device_id: str) -> dict:
    rng = Random(f"{seed}:{device_id}:seqstudio_official_ops")
    return {
        "polymer_primed": False,
        "spatially_calibrated": False,
        "oven_ready": False,
        "oven_temperature_c": ev_val("seqstudio.official_ops.ambient_oven_c"),
        "standby": False,
        "unprimed_crl_scale": ev_draw(rng, "seqstudio.official_ops.unprimed_crl_scale"),
        "uncalibrated_qv_penalty": ev_draw(rng, "seqstudio.official_ops.uncalibrated_qv_penalty"),
        "cold_oven_bp_scale": ev_draw(rng, "seqstudio.official_ops.cold_oven_bp_scale"),
    }


def seq_public_state(ops: dict) -> dict:
    return {
        "polymer_primed": bool(ops["polymer_primed"]),
        "spatially_calibrated": bool(ops["spatially_calibrated"]),
        "oven_ready": bool(ops["oven_ready"]),
        "oven_temperature_c": round(float(ops["oven_temperature_c"]), 3),
        "standby": bool(ops["standby"]),
    }


def seq_hidden_state(ops: dict) -> dict:
    return {
        "unprimed_crl_scale": round(ops["unprimed_crl_scale"], 6),
        "uncalibrated_qv_penalty": round(ops["uncalibrated_qv_penalty"], 6),
        "cold_oven_bp_scale": round(ops["cold_oven_bp_scale"], 6),
    }


def seq_require_ready(device, *, allow_standby: bool = False, need_cartridge: bool = False, now_s: float = 0.0) -> None:
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise OfficialOpsError(err_id, f"{device.id} is {device._state}", "wait/stop active job or recover first")
    if device._access_open:
        raise OfficialOpsError("DoorOpen", f"{device.id} door is open", "call close_door first")
    if not allow_standby and device._ops["standby"]:
        raise OfficialOpsError("DeviceInStandby", f"{device.id} is in standby",
                               "call prime_polymer or preheat_oven to wake from standby")
    if need_cartridge:
        cart = device._cartridge
        if cart is None or cart.expires_s <= now_s or cart.remaining <= 0:
            raise OfficialOpsError("CartridgeMissing", "A valid unexpired cartridge v2 is required",
                                   "call install_cartridge first")


def seq_start_prime_polymer(device, *, duration_s: float = 120.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 20.0, 300.0, "s")
    now = device._check_time(now_s)
    seq_require_ready(device, allow_standby=True, need_cartridge=True, now_s=now)
    job_id = device._start_job("prime_polymer", now, dur, {"duration_s": dur})
    device._completion_for_stop = None
    return job_id


def seq_start_spatial_calibration(device, *, duration_s: float = 90.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    dur = _check_finite_range("duration_s", duration_s, 15.0, 240.0, "s")
    now = device._check_time(now_s)
    seq_require_ready(device, allow_standby=False, need_cartridge=True, now_s=now)
    job_id = device._start_job("spatial_calibration", now, dur, {"duration_s": dur})
    device._completion_for_stop = None
    return job_id


def seq_start_preheat_oven(device, *, target_temperature_c: float = 60.0, duration_s: float = 90.0, now_s=None) -> str:
    require_official_enabled(device.id, bool(device.official_ops))
    target_c = _check_finite_range("target_temperature_c", target_temperature_c, 35.0, 65.0, "C")
    dur = _check_finite_range("duration_s", duration_s, 15.0, 300.0, "s")
    now = device._check_time(now_s)
    seq_require_ready(device, allow_standby=True, need_cartridge=False, now_s=now)
    start_c = float(device._ops["oven_temperature_c"])
    job_id = device._start_job("preheat_oven", now, dur, {
        "target_temperature_c": target_c, "start_temperature_c": start_c, "duration_s": dur,
    })
    device._completion_for_stop = None
    return job_id


def seq_standby(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "idle":
        err_id = "DeviceBusy" if device._state == "running" else "DeviceFaulted"
        raise OfficialOpsError(err_id, f"{device.id} is {device._state}", "wait or recover first")
    device.advance_to(now)
    ops = device._ops
    ops["standby"] = True
    ops["oven_ready"] = False
    ops["polymer_primed"] = False
    ops["oven_temperature_c"] = ev_val("seqstudio.official_ops.ambient_oven_c")
    return {"standby": True, "oven_ready": False, "polymer_primed": False,
            "oven_temperature_c": round(ops["oven_temperature_c"], 3)}


def seq_settle_official_job(device, job: dict, end_s: float, *, cancelled: bool, error=None) -> None:
    cmd = job["command"]
    ops = device._ops
    target_s = job["expected_finish_s"] - job["started_s"]
    elapsed_s = max(0.0, end_s - job["started_s"])
    completed = (not cancelled) and (error is None) and (elapsed_s >= target_s - 1e-9)
    if cmd == "prime_polymer":
        if elapsed_s > 0.0:
            ops["standby"] = False
        ready = completed and elapsed_s >= ev_val("seqstudio.official_ops.min_prime_polymer_s") - 1e-9
        if ready:
            ops["polymer_primed"] = True
        result = {"polymer_primed": bool(ops["polymer_primed"]), "standby": bool(ops["standby"]), "elapsed_s": round(elapsed_s, 3)}
    elif cmd == "spatial_calibration":
        ready = completed and elapsed_s >= ev_val("seqstudio.official_ops.min_spatial_cal_s") - 1e-9
        if ready:
            ops["spatially_calibrated"] = True
        result = {"spatially_calibrated": bool(ops["spatially_calibrated"]), "capillaries_aligned": bool(ready),
                  "elapsed_s": round(elapsed_s, 3)}
    elif cmd == "preheat_oven":
        if elapsed_s > 0.0:
            ops["standby"] = False
        params = job["parameters"]
        frac = min(1.0, elapsed_s / target_s) if target_s > 0 else 0.0
        start_c = float(params["start_temperature_c"])
        target_c = float(params["target_temperature_c"])
        ops["oven_temperature_c"] = start_c + (target_c - start_c) * frac
        nominal_c = ev_val("seqstudio.official_ops.nominal_oven_c")
        ready = (completed and elapsed_s >= ev_val("seqstudio.official_ops.min_preheat_oven_s") - 1e-9
                 and abs(ops["oven_temperature_c"] - nominal_c) <= 2.0)
        if ready:
            ops["oven_ready"] = True
        result = {
            "oven_ready": bool(ops["oven_ready"]),
            "oven_temperature_c": round(ops["oven_temperature_c"], 3),
            "standby": bool(ops["standby"]),
            "elapsed_s": round(elapsed_s, 3),
        }
    else:
        raise AssertionError(cmd)
    status = "failed" if error else ("cancelled" if cancelled else "completed")
    job.update(status=status, finished_s=end_s, elapsed_s=elapsed_s, result=result)
    if error:
        job["error"] = error
    device._state = "faulted" if error else "idle"
    device._active = None
    getattr(device, "_clock_marks", {}).pop(job["job_id"], None)


def seq_cancel(device, *, now_s=None) -> dict:
    require_official_enabled(device.id, bool(device.official_ops))
    now = device._check_time(now_s)
    if device._state != "running" or device._active is None:
        raise OfficialOpsError("CommandRejected", f"{device.id} has no running job to cancel",
                               "start a job before calling cancel")
    job = device._jobs[device._active]
    if job["command"] not in SEQ_OFFICIAL_JOBS:
        return device.stop(now_s=now)
    if now >= job["expected_finish_s"]:
        device.advance_to(now)
        return device.job_result(job["job_id"])
    device._time_s = now
    if device.clock is not None and device.clock.time_s < now:
        device.clock.advance_to(now)
    seq_settle_official_job(device, job, now, cancelled=True)
    return device.job_result(job["job_id"])


def seq_degrade_read(device, obs: dict) -> dict:
    ops = device._ops
    if obs.get("status") != "ok":
        return obs
    out = dict(obs)
    bp_scale = 1.0
    if not ops["polymer_primed"]:
        bp_scale *= ops["unprimed_crl_scale"]
    nominal_c = ev_val("seqstudio.official_ops.nominal_oven_c")
    if (not ops["oven_ready"]) or abs(float(ops["oven_temperature_c"]) - nominal_c) > 2.0:
        bp_scale *= ops["cold_oven_bp_scale"]
    if bp_scale < 1.0:
        if isinstance(out.get("coverage_bp"), int):
            out["coverage_bp"] = max(1, int(round(out["coverage_bp"] * bp_scale)))
        if isinstance(out.get("crl_qv20_bp"), int):
            out["crl_qv20_bp"] = max(0, int(round(out["crl_qv20_bp"] * bp_scale)))
        if isinstance(out.get("basecalls"), str) and out["basecalls"]:
            keep = max(1, int(round(len(out["basecalls"]) * bp_scale)))
            out["basecalls"] = out["basecalls"][:keep]
    if not ops["spatially_calibrated"]:
        pen = ops["uncalibrated_qv_penalty"]
        if isinstance(out.get("mean_qv"), (int, float)):
            new_qv = max(5.0, float(out["mean_qv"]) - pen)
            out["mean_qv"] = round(new_qv, 1)
            out["trace_score"] = round(min(1.0, max(0.0, new_qv / 40.0)), 2)
        if isinstance(out.get("early_mean_qv"), (int, float)):
            out["early_mean_qv"] = round(max(5.0, float(out["early_mean_qv"]) - pen), 1)
        if isinstance(out.get("crl_qv20_bp"), int):
            out["crl_qv20_bp"] = max(0, int(round(out["crl_qv20_bp"] * 0.45)))
        if isinstance(out.get("mixed_base_fraction"), (int, float)):
            out["mixed_base_fraction"] = round(min(1.0, float(out["mixed_base_fraction"]) + 0.25), 2)
        if isinstance(out.get("identity_to_reference"), (int, float)):
            out["identity_to_reference"] = round(max(0.25, float(out["identity_to_reference"]) - 0.18), 3)
    return out
