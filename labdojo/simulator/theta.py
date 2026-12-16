"""Layered hidden parameters (theta) of one task instance (simulator_fidelity_plan.md section 3.6, stage M4).

Every hidden draw of an instance belongs to one layer:

    lab          room conditions the whole workcell shares (temperature, humidity)
    instrument   properties of one instrument: plate position offsets, liquid-handling system bias, lamp or
                 sensor calibration; an instrument parameter may drift over simulated time
    consumable   properties of a consumable lot: tip film, plate background, seal film
    fault        whether and when something goes wrong (a probability, an onset time)
    truth        the sample and task truth the agent has to find (unknown concentrations, verdicts)

Sampling. ``sample(seed, names)`` draws each parameter from its own hash stream,
liquid_model.rng_for(seed, ("theta", layer), name) for the value and ("theta", layer, "class") for its
class, so changing the distribution of one parameter or layer never reshuffles another, and adding a parameter
leaves the draws of the others unchanged. A parameter's distribution is a mixture of classes from
THETA_PARAMETERS: "null" (no problem, a fixed value), "near_zero" (an effect below what the task tolerates) and
"active" (an effect the task must detect), each with a probability, so every task with that parameter has null
and near-zero instances. A drifting instrument parameter has a rate (another theta parameter) and an onset
(a fault parameter): value(t) = value + rate * max(0, t - onset).

Existing tasks keep their own samplers (liquid_model.sample_machine, dye_benchmark.sample_task_machine, the
plugins' configure) and draw exactly what they drew before; TRUTH_LAYERS assigns each of their truth keys to a
layer, so the layer structure covers every task without changing any draw. A task opts into this module by
naming its parameters (task_plugins.holding is the first); its truth then carries ``theta`` = Theta.as_truth().

Every parameter in THETA_PARAMETERS names a public diagnostic clue (field ``clue``); the visibility contract
keeps the draws evaluator-only (truth.theta). Seeds: SEED_SPLITS separates development, held-out, public
regression/fixture, and official evaluation seeds; ``split_of`` says where a seed belongs.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from math import ceil, fsum, isfinite

from labdojo.simulator import liquid_model

_ACTIVE_OVERLAY: ContextVar[object] = ContextVar("labdojo_theta_active_overlay", default=None)


@contextmanager
def overlay_context(overlay):
    """Thread-safe and async-safe context activating a declarative situation overlay for theta sampling."""
    token = _ACTIVE_OVERLAY.set(overlay)
    try:
        yield overlay
    finally:
        _ACTIVE_OVERLAY.reset(token)


def _resolve_overlay(overlay):
    active = overlay if overlay is not None else _ACTIVE_OVERLAY.get()
    if active is None:
        return None
    if hasattr(active, "resolve_theta_override") and hasattr(active, "validate_theta_targets"):
        return active
    raise TypeError("The preview expects an overlay object with resolve_theta_override and validate_theta_targets.")


def _select_class_from_probs(u, probs):
    total, chosen = 0.0, None
    for cls in CLASSES:
        p = float(probs[cls])
        if p <= 0.0:
            continue
        total += p
        if u < total:
            chosen = cls
            break
    if chosen is None:
        chosen = next(cls for cls in reversed(CLASSES) if float(probs[cls]) > 0.0)
    return chosen


def _draw_with_override(seed, name, entry, override):
    layer = entry["layer"]
    if "value" in override:
        locked_cls = override.get("class") if "classes" in entry else None
        val = float(override["value"])
        if "scale" in override:
            val *= float(override["scale"])
        return Draw(layer, name, val, locked_cls)

    if "range" in entry:
        if override.get("class") == "null" and "range" not in override:
            lo, hi = float(entry["range"][0]), float(entry["range"][1])
            val = float(override["null_value"]) if "null_value" in override else 0.5 * (lo + hi)
        else:
            bounds = override.get("range", entry["range"])
            val = float(liquid_model.rng_for(seed, ("theta", layer), name).uniform(float(bounds[0]), float(bounds[1])))
            if override.get("signed"):
                val *= liquid_model.rng_for(seed, ("theta", layer, "sign"), name).choice((-1.0, 1.0))
        if "scale" in override:
            val *= float(override["scale"])
        return Draw(layer, name, val, None)

    if "class" in override:
        chosen = override["class"]
    elif "class_probs" in override:
        u = liquid_model.rng_for(seed, ("theta", layer, "class"), name).random()
        chosen = _select_class_from_probs(u, override["class_probs"])
    else:
        u = liquid_model.rng_for(seed, ("theta", layer, "class"), name).random()
        probs = {cls: entry["classes"][cls]["p"] for cls in CLASSES}
        chosen = _select_class_from_probs(u, probs)

    spec = entry["classes"][chosen]
    if "range" in override:
        lo, hi = float(override["range"][0]), float(override["range"][1])
        val = float(liquid_model.rng_for(seed, ("theta", layer), name).uniform(lo, hi))
        if override.get("signed", spec.get("signed")):
            val *= liquid_model.rng_for(seed, ("theta", layer, "sign"), name).choice((-1.0, 1.0))
    elif "value" in spec:
        val = float(spec["value"])
    else:
        val = float(liquid_model.rng_for(seed, ("theta", layer), name).uniform(*spec["range"]))
        if spec.get("signed"):
            val *= liquid_model.rng_for(seed, ("theta", layer, "sign"), name).choice((-1.0, 1.0))
    if "scale" in override:
        val *= float(override["scale"])
    return Draw(layer, name, val, chosen)


def _draw_for_with_override(seed, owner_id, name, entry, override):
    layer = _exact_str(entry["layer"])
    r_val = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "value"), name)
    if "value" in override:
        locked_cls = override.get("class") if "classes" in entry else None
        val = float(override["value"])
        if "scale" in override:
            val *= float(override["scale"])
        return Draw(layer, name, val, locked_cls)

    if "range" in entry:
        if override.get("class") == "null" and "range" not in override:
            lo, hi = float(entry["range"][0]), float(entry["range"][1])
            val = float(override["null_value"]) if "null_value" in override else 0.5 * (lo + hi)
        else:
            bounds = override.get("range", entry["range"])
            val = float(r_val.uniform(float(bounds[0]), float(bounds[1])))
            if override.get("signed"):
                r_sign = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "sign"), name)
                val *= r_sign.choice((-1.0, 1.0))
        if "scale" in override:
            val *= float(override["scale"])
        return Draw(layer, name, val, None)

    if "class" in override:
        chosen = override["class"]
    elif "class_probs" in override:
        r_cls = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "class"), name)
        chosen = _select_class_from_probs(r_cls.random(), override["class_probs"])
    else:
        r_cls = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "class"), name)
        probs = {cls: entry["classes"][cls]["p"] for cls in CLASSES}
        chosen = _select_class_from_probs(r_cls.random(), probs)

    spec = entry["classes"][chosen]
    if "range" in override:
        lo, hi = float(override["range"][0]), float(override["range"][1])
        val = float(r_val.uniform(lo, hi))
        if override.get("signed", spec.get("signed")):
            r_sign = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "sign"), name)
            val *= r_sign.choice((-1.0, 1.0))
    elif "value" in spec:
        val = float(spec["value"])
    else:
        lo, hi = float(spec["range"][0]), float(spec["range"][1])
        val = float(r_val.uniform(lo, hi))
        if spec.get("signed"):
            r_sign = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "sign"), name)
            val *= r_sign.choice((-1.0, 1.0))
    if "scale" in override:
        val *= float(override["scale"])
    return Draw(layer, name, val, chosen)


LAYERS = ("lab", "instrument", "consumable", "fault", "truth")
CLASSES = ("null", "near_zero", "active")

EVAL_SEED_MIN = 2**31
EVAL_SEED_MAX = 2**53

# Seed partitions. dev: public seeds of eval_protocol.PUBLIC_SEEDS plus the reward-QC and shortcut training
# seeds; holdout: shortcut_check held-out seeds; eval: eval_protocol.private_seeds (HMAC-SHA256 of
# the evaluator secret, scheme 2) mapped into [2**31, 2**53); public: any other non-negative integer seed
# (fixed regression, pilot, and test fixtures outside dev, holdout, and eval).
SEED_SPLITS = {
    "dev": (range(0, 1000), range(5000, 5100)),
    "holdout": (range(10000, 10200),),
    "public": "non-negative integer seeds outside dev, holdout, and [2**31, 2**53) (see docs/design/seed_partition.md)",
    "eval": "reserved seed range [2**31, 2**53)",
}


def split_of(seed):
    """'dev', 'holdout', 'eval', or 'public'."""
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError(f"seed must be a non-negative integer, got {seed!r}")
    for name in ("dev", "holdout"):
        if any(seed in block for block in SEED_SPLITS[name]):
            return name
    if EVAL_SEED_MIN <= seed < EVAL_SEED_MAX:
        return "eval"
    return "public"


_LID = "Survey 05 §2.7: lidded (not sealed) plate lost 4.2% against 14.8% open in 8 h (Artel VMS), ratio 0.28"
_GBO = ("Greiner Bio-One Forum No. 6 (2007): adhesive seals on water at 60 C for 20 h lost under 2% (best films) "
        "to 7.5%; plate_devices M4_PARAMETERS seal.sealed_factor_bound = 0.01 for a good film")

# Distributions. Each entry: layer, unit, evidence, source, clue (public diagnostic), affects, and either
# "range" (uniform), "classes" ({class: {"p": probability, "value" | "range", optional "signed": True}}).
THETA_PARAMETERS = {
    "lab.room_temperature_c": {
        "layer": "lab", "range": (20.0, 25.0), "unit": "°C", "evidence": "assumption",
        "source": ("air-conditioned laboratory range around the 22 C reference of plate_devices; the 22 C "
                   "reference itself is inside, so near-reference instances occur. ASHRAE Laboratory Design Guide room data "
                   "sheets: 23 C design temperature. No site data"),
        "clue": "task field lab_log: the room logger's temperature (logger noise lab.logger_sd_c)",
        "affects": "台面蒸发、加热摇床进风的水汽压和孔的初始温度",
    },
    "lab.room_relative_humidity": {
        "layer": "lab", "range": (0.25, 0.60), "unit": "1", "evidence": "measured",
        "source": ("indoor relative humidity: Jones et al., Indoor Air 32 (2022) e12961, doi:10.1111/ina.12961, measured "
                   "14 to 70 % RH in 43 office buildings, 42 % of working-hour readings below 40 %; ASHRAE Laboratory "
                   "Design Guide design values 40 % (+10) winter, 50 % (+5) summer. Includes the 0.45 reference of plate_devices"),
        "clue": "task field lab_log: the room logger's relative humidity (logger noise lab.logger_sd_rh)",
        "affects": "台面和加热摇床箱体内的水汽压，决定漏气封膜的失水速度",
    },
    "instrument.shaker_offset_c": {
        "layer": "instrument", "unit": "°C", "evidence": "assumption",
        "classes": {"null": {"p": 0.25, "value": 0.0},
                    "near_zero": {"p": 0.25, "range": (-0.2, 0.2)},
                    "active": {"p": 0.5, "range": (1.0, 2.5), "signed": True}},
        "source": ("as warm_incubation shaker.offset_c and shaker.calibrated_offset_c (controller sensor offset, "
                   "no data); a null class added for a sensor in calibration; class probabilities are a task "
                   "design choice (half the instances need a correction)"),
        "clue": "reference_probe_c of every heated_shake result (independent calibrated chamber probe)",
        "affects": "加热摇床箱体真实温度 = 设定 + 偏差 + 漂移",
    },
    "instrument.shaker_drift_c_per_h": {
        "layer": "instrument", "unit": "°C/h", "evidence": "assumption",
        "classes": {"null": {"p": 0.35, "value": 0.0},
                    "near_zero": {"p": 0.25, "range": (-0.05, 0.05)},
                    "active": {"p": 0.4, "range": (0.4, 0.9), "signed": True}},
        "source": ("drift of a controller temperature sensor over hours, after the fault onset. Direction: sensors drift "
                   "and are recalibrated yearly (ELPRO sensor calibration note; Vaisala HMP110 datasheet B210852EN); "
                   "no published drift magnitude for incubators. Active "
                   "drift moves the chamber out of a 0.5 C band within one to two hours. Calibratable by logging "
                   "an independent probe over a long run"),
        "clue": "successive reference_probe_c values at a fixed setpoint (a periodic probe check)",
        "affects": "加热摇床偏差随模拟时间变化，长时间孵育中途偏出温度带",
    },
    "consumable.film_leak_factor": {
        "layer": "consumable", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.25, "value": 0.002},
                    "near_zero": {"p": 0.20, "range": (0.003, 0.01)},
                    "active": {"p": 0.55, "range": (0.12, 0.28)}},
        "source": (f"evaporation factor of a properly heat-sealed film lot relative to an open well. null: "
                   f"plate_devices evaporation.sealed_factor; near_zero: up to the bound of a good film ({_GBO}); "
                   f"active: a defective lot (poor adhesion), up to a loose lid ({_LID}). The film is sealed "
                   f"normally; the defect is in the lot, not in the sealer settings"),
        "clue": ("aliquots of witness wells (stock dye held under the same film) read against a fresh stock "
                 "aliquot after the hold: their concentration rose by the water lost"),
        "affects": "封膜后孵育期间的失水量；边缘孔多失 evaporation.edge_factor 倍",
    },
    "consumable.plate_thermal_tau_s": {
        "layer": "consumable", "unit": "s", "evidence": "assumption",
        "classes": {"null": {"p": 0.30, "value": 900.0},
                    "near_zero": {"p": 0.20, "range": (860.0, 940.0)},
                    "active": {"p": 0.50, "range": (1300.0, 2400.0)}},
        "source": ("e-folding time for a well of the plate lot to follow its surroundings. null: sample_clock "
                   "clock.temperature_tau_s (900 s, order of magnitude of a 96-well plate warming in air); "
                   "near_zero: within 5% of it; active: a lot that couples poorly to the shaker platform (thicker "
                   "bottom, raised skirt), up to about 2.7 times slower. No measurement; calibratable with a "
                   "thermocouple in a filled well after a setpoint step"),
        "clue": ("plate_probe_c and plate_probe_at_temperature_s of every heated_shake result (a thermocouple in "
                 "a well of the same plate)"),
        "affects": "孔温跟随腔室的快慢，决定升温要多久、固定加时能否落进保温窗口",
    },
    "fault.shaker_drift_onset_s": {
        "layer": "fault", "range": (0.0, 7200.0), "unit": "s", "evidence": "assumption",
        "source": "task design: the drift starts at a uniformly drawn simulated time in the first two hours",
        "clue": "reference_probe_c stays constant before the onset and changes after it",
        "affects": "漂移开始的模拟时刻（漂移为 null 时无影响）",
    },
    # protocol_repair version 2 (task_plugins/inference.py): the dye bottle against its label.
    "consumable.dye_label_deviation": {
        "layer": "consumable", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.10, "value": 0.0},
                    "near_zero": {"p": 0.10, "range": (0.005, 0.02), "signed": True},
                    "active": {"p": 0.80, "range": (0.08, 0.40), "signed": True}},
        "source": ("actual / labelled dye stock concentration minus 1. protocol_repair version 1 drew 1 (p = 0.5) "
                   "or 0.75 to 0.88 or 1.12 to 1.30 (inference.ASSUMPTIONS stock_label_factor); version 2 adds a "
                   "near-zero class within the 5% tolerance, lowers the exact-label share and spreads the active "
                   "class over 0.60 to 0.92 and 1.08 to 1.40, so no fixed top-standard volume fits more instances "
                   "than the labelled one (measured on seeds 200 to 999). No lot data"),
        "clue": "neat dye stock read against the certified 'reference' stock at equal volume (absorbance ratio)",
        "affects": "protocol_repair 第 2 版的染料瓶实际浓度：标签准确、偏差在容差内或偏 8% 到 40%（任一方向），A1 的染料体积要按参比读数改",
    },
    # device_fault_recovery version 2 (task_plugins/recovery.py): magnitudes of its fault-layer draws.
    "fault.tip_leak_ul": {
        "layer": "fault", "unit": "uL", "evidence": "assumption",
        "classes": {"null": {"p": 0.15, "value": 0.0},
                    "near_zero": {"p": 0.20, "range": (0.05, 0.3)},
                    "active": {"p": 0.65, "range": (5.5, 9.0)}},
        "source": ("no data; a tip that is not fully seated on the channel admits a fixed volume of air through the "
                   "seal during the stroke, so the dye transfer into one of the two largest standards (A1, A2) "
                   "delivers this much less liquid. null: a seated tip; near_zero: under 0.8% of a 40 uL transfer; "
                   "active: 14 to 23% of a 40 uL transfer and 7 to 11% of an 80 uL one. The range is a task "
                   "design choice that keeps every top-up at or above the 5 uL transfer minimum"),
        "clue": ("a read of the standards before sealing: the leaking well reads below the line the other wells "
                 "give for their commanded dye"),
        "affects": "device_fault_recovery 第 2 版：漏液那一孔少收的液量，决定封膜前要不要补料、补多少",
    },
    "fault.shaker_shortfall_fraction": {
        "layer": "fault", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.15, "value": 0.0},
                    "near_zero": {"p": 0.10, "range": (0.003, 0.015)},
                    "active": {"p": 0.75, "range": (0.05, 0.95)}},
        "source": ("no data; share of the commanded incubation the heated shaker had not run when it reported "
                   "motion_stopped. null: the stop is reported in the ramp-down after the full time; near_zero: "
                   "under 27 s of a 30 min run, inside the task's incubation_tolerance_s; active: anywhere in the "
                   "run (replaces shaker.stop_fraction 0.2 to 0.8 of version 1)"),
        "clue": "shaken_s and elapsed_s of the failed heated_shake job",
        "affects": "device_fault_recovery 第 2 版：振荡中途停止时还差多少孵育时间，决定恢复后要补摇多久",
    },
    # Stock lot of tenfold_dilution and budget_reagent version 2 (dye_benchmark.apply_stock_lot).
    "consumable.dye_stock_factor": {
        "layer": "consumable", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.20, "value": 1.0},
                    "near_zero": {"p": 0.15, "range": (0.99, 1.02)},
                    "active": {"p": 0.65, "range": (1.08, 1.45)}},
        "source": ("true over labelled concentration of the aqueous dye stock. null: the label; near_zero: within "
                   "the weighing and volumetric tolerance of making the stock; active: a stock that lost 7 to 31% of "
                   f"its water while stored or left open, so it is richer than labelled, never leaner ({_LID}: an "
                   "open small volume loses this order within a working day). One-sided so that the dye on the deck "
                   "always suffices. No measurement of a stock bottle"),
        "clue": ("absorbance of a well that holds the stock, read with the published extinction coefficient "
                 "(dye_extinction_450_per_mM_cm) over the path length (pathcheck, or volume over well area)"),
        "affects": "染料储液真实浓度与标签之比；偏浓时按标签配的每个孔都偏浓同一比例，只能先测储液再按测得浓度配",
    },
    # wash_controls version 2 (task_plugins/wash_controls.py): the plate's background load, the washer's shear
    # and the stability of the target coat. Together they set how many cycles clear the blank and whether one
    # more cycle strips the signal; no single cycle count passes more than about a fifth of the instances.
    "consumable.wash_background_od": {
        "layer": "consumable", "unit": "OD", "evidence": "assumption",
        "classes": {"null": {"p": 0.04, "value": 0.0},
                    "near_zero": {"p": 0.04, "range": (0.005, 0.04)},
                    "active": {"p": 0.92, "range": (0.1, 2.0)}},
        "source": ("synthetic fixture: absorbance at 450 nm of the loosely bound tracer layer the incoming plate lot "
                   "carries in both A1 and the matched blank B1, before washing. null: a clean lot; near_zero: under "
                   "the 0.065 OD blank limit, so no wash is needed; active: 1.5 to 31 times the limit, inside the "
                   "reader's range with the 0.5 OD signal on top. No lot data; calibrate with a pre-wash read of "
                   "blank wells of real plates"),
        "clue": "the blank B1 read before washing (absorbance of the background layer alone)",
        "affects": "wash_controls 第 2 版：洗前空白背景，决定要洗几轮空白才达标（近零和无背景时不必洗）",
    },
    "instrument.washer_shear_factor": {
        "layer": "instrument", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.05, "value": 1.0},
                    "near_zero": {"p": 0.05, "range": (0.97, 1.03)},
                    "active": {"p": 0.90, "range": (0.2, 0.7)}},
        "source": ("synthetic: dispense shear of this washer relative to a nominal 405 TS program, as a multiplier of "
                   "the first-order detachment per cycle (removed share 1 - (1 - nominal share) ** factor, for the "
                   "background layer and the exposed coat alike). null: nominal; near_zero: within 3%; active: a "
                   "washer with partly blocked manifold tubes or a low dispense rate that removes 0.2 to 0.7 times "
                   "the nominal detachment. No washer data; the 405 TS data sheet gives precision, not shear. "
                   "Calibratable by reading a blank before and after one cycle"),
        "clue": "the blank's per-cycle decay: B1 read before and after a wash (the ratio over the cycles between)",
        "affects": "wash_controls 第 2 版：每轮去除背景的比例（及暴露涂层的剥离速度），决定清空空白所需轮数",
    },
    "truth.wash_coat_release": {
        "layer": "truth", "unit": "1", "evidence": "assumption",
        "classes": {"null": {"p": 0.03, "value": 0.0},
                    "near_zero": {"p": 0.03, "range": (0.002, 0.01)},
                    "active": {"p": 0.94, "range": (0.4, 0.6)}},
        "source": ("synthetic fixture: share of the exposed target tracer coat in A1 one nominal cycle detaches. The "
                   "background layer shields the coat; the exposed share is 1 - background / overcoat.cover_od. "
                   "null: a coat that does not wash off; near_zero: at most 1% of the exposed coat per cycle, under "
                   "10% over ten exposed cycles, inside the 20% the task tolerates; active: a coat that loses 40 to "
                   "60% of its exposed part per cycle, so a cycle after the blank clears usually strips the signal "
                   "below 0.4 OD. No coating data; "
                   "calibrate with sample and blank reads over a wash series"),
        "clue": "the blank-corrected signal (A1 minus B1) after each wash, once the blank nears its limit",
        "affects": "wash_controls 第 2 版：背景洗薄后目标涂层每轮被剥离的比例，决定空白达标后再洗一轮是否把信号洗到限值以下",
    },
}
# Fixed public noise of the clues above (not hidden draws; registered with the theta table).
CLUE_PARAMETERS = {
    "lab.logger_sd_c": {"value": 0.2, "unit": "°C", "evidence": "spec",
                        "source": "between testo 174H (+-0.5 C) and Vaisala HMP110 datasheet B210852EN (+-0.2 C) logger accuracy",
                        "affects": "公开室温记录的读数噪声"},
    "lab.logger_sd_rh": {"value": 0.02, "unit": "1", "evidence": "spec",
                         "source": "between testo 174H (+-3 % RH) and Vaisala HMP110 datasheet B210852EN (+-1.5 % RH) logger accuracy",
                         "affects": "公开湿度记录的读数噪声"},
}

# Truth keys of the existing tasks and their layer (draws unchanged; see module docstring).
TRUTH_LAYERS = {
    "quirk": "instrument", "machine": "instrument", "machine_classes": "instrument",
    "device_state": "instrument", "fault": "fault", "concentration_mM": "truth",
    "primary_standard_anomaly": "fault", "assay_mode": "truth", "assay_verdict": "truth", "sample": "truth",
    "sample_banded": "truth", "brightness_rfu": "instrument", "condition": "fault", "matrix": "consumable",
    "deck_issues": "consumable", "schedule": "fault", "instance_class": "truth", "theta": "theta",
    "amplitude": "truth", "shape_p": "truth", "carry_excess": "instrument", "eta_max": "instrument",
    "expected": "truth", "expected_answer": "truth", "clean_efficiency": "consumable", "samples": "truth",
    "standard_transfer_gain": "fault", "qpcr_case": "fault", "clean_handoff": "truth",
    "handoff_analysis_passes": "truth", "plate_within_tolerance": "truth", "true_relative_error": "truth",
    "planted_cause": "fault", "planted_errors": "fault", "reader_fault": "fault", "reader_gain": "instrument",
    "suspect_well": "fault", "dye_actual_mM": "consumable",
    # stage M3 read-out tasks
    "stray_light": "instrument", "meniscus_mm": "consumable", "plate_lot_od": "consumable",
    "plate_lot_rfu": "consumable", "bubble_probability": "fault", "readout_classes": "truth",
    "readout_fixture": "truth",
    # stage M2 (reagent_dosing) and M6 (sample_handling)
    "reagent_class": "consumable", "reagent_liquid": "consumable", "reagent_lot_factor": "consumable",
    "reagent_properties": "consumable", "reagent_temperature_c": "lab", "temperature_class": "lab",
    "cushion": "truth", "profile_amplitude": "truth", "profile_shape_p": "truth",
    "sample_handling_lots": "consumable",
    # dilution_review version 2: the planted condition's severity
    "severity": "fault",
    # rna_relative_expression (task_plugins/rna_expression.py; its cause is instance_class)
    "rna_biology": "truth", "rna_columns": "consumable", "rna_reagents": "consumable",
}


@dataclass(frozen=True)
class Draw:
    layer: str
    name: str
    value: float
    cls: str | None  # mixture class, None for a plain range


def _draw(seed, name, entry):
    layer = entry["layer"]
    if "range" in entry:
        return Draw(layer, name, liquid_model.rng_for(seed, ("theta", layer), name).uniform(*entry["range"]), None)
    u = liquid_model.rng_for(seed, ("theta", layer, "class"), name).random()
    total, chosen = 0.0, None
    for cls in CLASSES:
        total += entry["classes"][cls]["p"]
        if u < total:
            chosen = cls
            break
    chosen = chosen or CLASSES[-1]
    spec = entry["classes"][chosen]
    value = spec["value"] if "value" in spec else liquid_model.rng_for(seed, ("theta", layer), name).uniform(*spec["range"])
    if spec.get("signed"):
        value *= liquid_model.rng_for(seed, ("theta", layer, "sign"), name).choice((-1.0, 1.0))
    return Draw(layer, name, value, chosen)


class Theta:
    """The theta draws of one instance, by layer, with drift over simulated time."""

    owner_id = None

    def __init__(self, seed, draws, drifts=None, *, owner_id=None):
        self.seed = seed
        self.draws = dict(draws)
        self.drifts = dict(drifts or {})  # name -> (rate name per hour, onset name)
        if owner_id is not None:
            self.owner_id = owner_id

    def value(self, name, time_s=0.0):
        if self.owner_id is not None and _to_finite_float(time_s) is None:
            raise ValueError(f"time_s must be a finite real number, got {time_s!r}")
        value = self.draws[name].value
        if name in self.drifts:
            rate, onset = self.drifts[name]
            value += self.draws[rate].value / 3600.0 * max(0.0, time_s - self.draws[onset].value)
        return value

    def cls(self, name):
        return self.draws[name].cls

    def layer(self, layer):
        return {name: draw.value for name, draw in sorted(self.draws.items()) if draw.layer == layer}

    def as_truth(self):
        """Evaluator view: {layer: {name: value}}, {name: class} and the drift links."""
        return {"layers": {layer: self.layer(layer) for layer in LAYERS},
                "classes": {name: draw.cls for name, draw in sorted(self.draws.items()) if draw.cls is not None},
                "drifts": {name: list(link) for name, link in sorted(self.drifts.items())}}


def _to_finite_float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if isfinite(out) else None


def _exact_str(value):
    return str.__str__(value)


def _check_range(label, bounds, *, signed=False):
    problems = []
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        return [f"{label}: range must be a 2-tuple of finite numbers"]
    lo = _to_finite_float(bounds[0])
    hi = _to_finite_float(bounds[1])
    if lo is None or hi is None:
        return [f"{label}: non-finite value"]
    if lo > hi:
        problems.append(f"{label}: range lower bound {lo} exceeds upper bound {hi}")
    elif not isfinite(hi - lo):
        problems.append(f"{label}: range span exceeds finite float precision")
    if signed and lo < 0.0:
        problems.append(f"{label}: signed range lower bound {lo} must be non-negative")
    return problems


def check_specs(specs):
    """Validate a THETA_SPECS mapping and return a list of schema problems (empty when valid)."""
    if not isinstance(specs, Mapping):
        return ["specs must be a mapping"]
    problems = []
    for raw_name, entry in specs.items():
        if not isinstance(raw_name, str):
            problems.append(f"{raw_name!r}: parameter name must be a non-empty string without surrounding whitespace")
            continue
        name = _exact_str(raw_name)
        if not name or name != name.strip():
            problems.append(f"{name!r}: parameter name must be a non-empty string without surrounding whitespace")
            continue
        if not isinstance(entry, Mapping):
            problems.append(f"{name}: spec entry must be a mapping")
            continue
        raw_layer = entry.get("layer")
        layer = _exact_str(raw_layer) if isinstance(raw_layer, str) else None
        if layer not in LAYERS:
            problems.append(f"{name}: unknown layer {raw_layer}")
        elif not name.startswith(layer + ".") or len(name) == len(layer) + 1:
            problems.append(f"{name}: name must start with its layer")
        for key in ("unit", "evidence", "source", "clue", "affects"):
            val = entry.get(key)
            if not isinstance(val, str) or not _exact_str(val).strip():
                problems.append(f"{name}: missing {key}")
        if ("range" in entry) == ("classes" in entry):
            problems.append(f"{name}: needs exactly one of range or classes")
            continue
        if "range" in entry:
            if "signed" in entry:
                problems.append(f"{name}: signed is only valid on class range specs")
            problems.extend(_check_range(name, entry["range"]))
            continue
        classes = entry["classes"]
        if not isinstance(classes, Mapping) or set(classes) != set(CLASSES):
            problems.append(f"{name}: classes must be {CLASSES}")
            continue
        probs = []
        valid_probs = True
        for cls in CLASSES:
            spec = classes[cls]
            if not isinstance(spec, Mapping):
                problems.append(f"{name}.{cls}: class spec must be a mapping")
                valid_probs = False
                continue
            p = _to_finite_float(spec.get("p"))
            if p is None or not (0.0 < p < 1.0):
                problems.append(f"{name}: every class needs a positive probability (null and near-zero instances)")
                valid_probs = False
            else:
                probs.append(p)
            if "signed" in spec and not isinstance(spec["signed"], bool):
                problems.append(f"{name}.{cls}: signed must be a bool")
            if ("value" in spec) == ("range" in spec):
                problems.append(f"{name}.{cls}: needs exactly one of value or range")
            elif "value" in spec:
                if spec.get("signed") is True:
                    problems.append(f"{name}.{cls}: signed is only valid with range, not fixed value")
                if _to_finite_float(spec["value"]) is None:
                    problems.append(f"{name}.{cls}: non-finite value")
            else:
                signed = bool(spec.get("signed")) if isinstance(spec.get("signed", False), bool) else False
                problems.extend(_check_range(f"{name}.{cls}", spec["range"], signed=signed))
        if valid_probs:
            near_zero_lower = probs[0]
            near_zero_upper = near_zero_lower + probs[1]
            if abs(fsum(probs) - 1.0) > 1e-12:
                problems.append(f"{name}: class probabilities must sum to 1")
            elif not (0.0 < near_zero_lower < near_zero_upper < 1.0):
                problems.append(f"{name}: class probabilities collapse under float precision")
            elif ceil(near_zero_lower * 2**53) == ceil(near_zero_upper * 2**53):
                # Random.random() uses multiples of 2**-53, and the upper bound is exclusive.
                problems.append(f"{name}.near_zero: class probability has no reachable random draw")
    return problems


def _draw_for(seed, owner_id, name, entry):
    layer = _exact_str(entry["layer"])
    r_val = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "value"), name)
    if "range" in entry:
        lo, hi = float(entry["range"][0]), float(entry["range"][1])
        return Draw(layer, name, float(r_val.uniform(lo, hi)), None)
    r_cls = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "class"), name)
    u = r_cls.random()
    total, chosen = 0.0, None
    for cls in CLASSES:
        total += float(entry["classes"][cls]["p"])
        if u < total:
            chosen = cls
            break
    chosen = chosen or CLASSES[-1]
    spec = entry["classes"][chosen]
    if "value" in spec:
        value = float(spec["value"])
    else:
        lo, hi = float(spec["range"][0]), float(spec["range"][1])
        value = float(r_val.uniform(lo, hi))
        if spec.get("signed"):
            r_sign = liquid_model.rng_for(seed, ("theta", "owner", owner_id, layer, "sign"), name)
            value *= r_sign.choice((-1.0, 1.0))
    return Draw(layer, name, value, chosen)


def sample(seed, names, *, drifts=None, overlay=None):
    """Theta of one instance with the parameters ``names`` (keys of THETA_PARAMETERS)."""
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    active_overlay = _resolve_overlay(overlay)
    if active_overlay is None:
        draws = {name: _draw(seed, name, THETA_PARAMETERS[name]) for name in names}
    else:
        name_list = tuple(names)
        active_overlay.validate_theta_targets(
            set(name_list),
            {THETA_PARAMETERS[n]["layer"] for n in name_list},
        )
        draws = {}
        for name in name_list:
            entry = THETA_PARAMETERS[name]
            ov_rule = active_overlay.resolve_theta_override(name, entry["layer"])
            draws[name] = (
                _draw_with_override(seed, name, entry, ov_rule)
                if ov_rule is not None
                else _draw(seed, name, entry)
            )
    for name, (rate, onset) in (drifts or {}).items():
        if not {name, rate, onset} <= set(draws):
            raise ValueError(f"drift of {name} needs {rate} and {onset} in the same theta")
    return Theta(seed, draws, drifts)


def sample_for(seed, owner_id, specs, drifts=None, *, overlay=None):
    """Draw owner-scoped tri-state theta parameters from independent hash streams.

    Each parameter in ``specs`` is drawn from an independent stream keyed by
    ``(seed, "theta", "owner", owner_id, layer, stream_kind, name)``, so
    repeated calls are deterministic, multiple instances of the same device
    model do not share streams, and spec key ordering or unrelated spec
    additions never perturb existing draws.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be a non-negative integer")
    canon_seed = int.__int__(seed)
    if canon_seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if not isinstance(owner_id, str):
        raise ValueError(f"owner_id must be a non-empty string without surrounding whitespace, got {owner_id!r}")
    canon_owner = _exact_str(owner_id)
    if not canon_owner or canon_owner != canon_owner.strip():
        raise ValueError(f"owner_id must be a non-empty string without surrounding whitespace, got {owner_id!r}")
    problems = check_specs(specs)
    if problems:
        raise ValueError(f"invalid theta specs: {'; '.join(problems)}")
    if drifts is not None and not isinstance(drifts, Mapping):
        raise ValueError("drifts must be a mapping or None")

    canon_specs = {_exact_str(k): v for k, v in specs.items()}
    active_overlay = _resolve_overlay(overlay)
    if active_overlay is None:
        draws = {name: _draw_for(canon_seed, canon_owner, name, canon_specs[name]) for name in sorted(canon_specs)}
    else:
        active_overlay.validate_theta_targets(
            set(canon_specs),
            {_exact_str(canon_specs[n]["layer"]) for n in canon_specs},
            owner_id=canon_owner,
        )
        draws = {}
        for name in sorted(canon_specs):
            entry = canon_specs[name]
            ov_rule = active_overlay.resolve_theta_override(name, _exact_str(entry["layer"]), owner_id=canon_owner)
            draws[name] = (
                _draw_for_with_override(canon_seed, canon_owner, name, entry, ov_rule)
                if ov_rule is not None
                else _draw_for(canon_seed, canon_owner, name, entry)
            )
    validated_drifts = {}
    for raw_name, link in (drifts or {}).items():
        if not isinstance(raw_name, str) or not isinstance(link, (tuple, list)) or len(link) != 2:
            raise ValueError(f"drift entry for {raw_name!r} must map to a (rate_name, onset_name) pair")
        raw_rate, raw_onset = link
        if not (isinstance(raw_rate, str) and isinstance(raw_onset, str)):
            raise ValueError(f"drift entry for {raw_name!r} must use string parameter names")
        name, rate, onset = _exact_str(raw_name), _exact_str(raw_rate), _exact_str(raw_onset)
        if len({name, rate, onset}) != 3:
            raise ValueError(f"drift of {name} must reference three distinct parameters")
        if not {name, rate, onset} <= set(draws):
            raise ValueError(f"drift of {name} needs {rate} and {onset} in the same theta")
        if draws[onset].value < 0.0:
            raise ValueError(f"drift onset {onset} must be non-negative, got {draws[onset].value!r}")
        validated_drifts[name] = (rate, onset)
    return Theta(canon_seed, draws, validated_drifts, owner_id=canon_owner)


def registry_entries():
    """THETA_PARAMETERS flattened to the liquid_model.PARAMETERS convention (for parameter_registry.py)."""
    out = {}
    for name, entry in THETA_PARAMETERS.items():
        base = {"unit": entry["unit"], "evidence": entry["evidence"], "source": entry["source"],
                "affects": f"{entry['affects']}（{entry['layer']} 层；公开线索：{entry['clue']}）"}
        if "range" in entry:
            out[name] = base | {"range": entry["range"]}
            continue
        out[f"{name}.class"] = base | {"choices": CLASSES, "unit": "-",
                                       "note": ", ".join(f"{cls} p={entry['classes'][cls]['p']:.3g}" for cls in CLASSES)}
        for cls in CLASSES:
            spec = entry["classes"][cls]
            key = f"{name}.{cls}"
            out[key] = base | ({"value": spec["value"]} if "value" in spec else {"range": spec["range"]})
            if spec.get("signed"):
                out[key]["note"] = "either sign, equally likely"
    for name, entry in CLUE_PARAMETERS.items():
        out[name] = dict(entry)
    return out


def check_tables():
    """Problems of THETA_PARAMETERS (validate_time_processes.py requires none)."""
    return check_specs(THETA_PARAMETERS)


__all__ = ["CLASSES", "CLUE_PARAMETERS", "Draw", "EVAL_SEED_MAX", "EVAL_SEED_MIN", "LAYERS", "SEED_SPLITS",
           "THETA_PARAMETERS", "TRUTH_LAYERS", "Theta", "check_specs", "check_tables", "overlay_context",
           "registry_entries", "sample", "sample_for", "split_of"]
