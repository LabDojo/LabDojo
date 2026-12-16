"""Batch 4 physchem stations: Metrohm OMNIS, Karl Fischer Oven, METTLER TOLEDO MP70, and TA TGA 5500."""

from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from math import exp, isfinite, log
from random import Random

from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator import device_commands as dc, sample_state
from labdojo.simulator.physchem.constants import (
    AMORPHOUS, BUFFER_ACID, BUFFER_BASE, CHAR, CRYSTALLINE, DECOMPOSING, DEGRADANT,
    EXCIPIENT, FORMS, IMPURITY, MATERIALS, NERNST_MV, PKA_A, PKA_BUFFER,
    R_GAS, StationError, WATER_MG_PER_COULOMB, _register,
)
from labdojo.simulator.physchem.thermodynamics import (
    compound_moles_mmol, heat, heat_step, particle_size_um, solid_mass_mg,
)
from labdojo.simulator.physchem.runtime import CONTAINER_FORMATS, SEALING_AIR, Station, _s, spec


# ================================================================ CHEM-101 Metrohm OMNIS titrator

OMNIS_SOURCE = ("Metrohm Eco Titrator manual 8.1008.8001EN, 6.12.1 DET parameters (Metrohm dynamic equivalence point "
                "titration; OMNIS uses the same DET command family, not checked against the OMNIS software help)")
OMNIS_HW = ("Metrohm OMNIS Titrator product manual 8.1001.8002EN v12 (cylinder units 2 to 50 mL); simulation cylinder volumes 5, 10, 20, 50 mL")
CYLINDER_MAX_RATE = {5: 15.0, 10: 30.0, 20: 60.0, 50: 150.0}
_register("metrohm_omnis.max_dosing_rate", value=CYLINDER_MAX_RATE, unit="mL/min", evidence="spec",
          source=OMNIS_SOURCE + ", Table 9 maximum dosing rate per cylinder volume",
          affects="每次加液的耗时（最大加液速率）")
OMNIS_ELECTRODE_TAU_S = _register("metrohm_omnis.electrode_tau_s", value=4.0, unit="s", evidence="assumption",
                                  source="synthetic response time of a combined pH glass electrode with mixing",
                                  affects="漂移判据下的等待时间，以及读数滞后造成的终点偏移")
OMNIS_ERC_SCALE = _register("metrohm_omnis.erc_scale", value=0.001, unit="1/(mV/mL·mL)", evidence="assumption",
                            source="project definition of the equivalence point recognition criterion: peak |dE/dV| "
                                   "(mV/mL) times the cylinder volume (mL) times this scale; Metrohm's ERC formula is "
                                   "not published", affects="EP 识别判据（ERC 与 EP criterion 比较）")
OMNIS_NOISE_MV = _register("metrohm_omnis.noise_mv", value=0.1, unit="mV", evidence="assumption",
                           source="synthetic potential noise", affects="滴定曲线噪声与伪终点")
OMNIS_PRIME_DURATION_S = _register("metrohm_omnis.prime_duration_s", value=30.0, unit="s", evidence="assumption",
                                   source="synthetic burette purge cycle time for OMNIS dosing cylinder",
                                   affects="滴定管排气泡准备耗时")
OMNIS_CONDITION_DURATION_S = _register("metrohm_omnis.condition_duration_s", value=60.0, unit="s", evidence="assumption",
                                       source="synthetic glass pH electrode hydration/conditioning soak time",
                                       affects="电极活化准备耗时")
OMNIS_CALIBRATE_DURATION_S = _register("metrohm_omnis.calibrate_duration_s", value=90.0, unit="s", evidence="assumption",
                                       source="synthetic 3-point pH buffer calibration duration",
                                       affects="pH 校准耗时")
OMNIS_TITER_DURATION_S = _register("metrohm_omnis.titer_duration_s", value=120.0, unit="s", evidence="assumption",
                                   source="synthetic primary-standard KHP titration duration for titer standardization",
                                   affects="滴定度标定耗时")
OMNIS_UNPRIMED_BUBBLE_ML = _register("metrohm_omnis.unprimed_bubble_ml", value=0.15, unit="mL", evidence="assumption",
                                     source="synthetic trapped air compressibility/dead space in an unprimed cylinder",
                                     affects="未排气泡时的滴定体积正向系统偏差")
OMNIS_UNCALIBRATED_E0_OFFSET_MV = _register("metrohm_omnis.uncalibrated_e0_offset_mv", value=18.0, unit="mV",
                                            evidence="assumption",
                                            source="synthetic zero-point asymmetry potential of an uncalibrated pH electrode",
                                            affects="未校准时的 pH 零点偏移")
OMNIS_UNCALIBRATED_SLOPE_FACTOR = _register("metrohm_omnis.uncalibrated_slope_factor", value=0.94, unit="1",
                                            evidence="assumption",
                                            source="synthetic sub-Nernstian slope before pH buffer calibration",
                                            affects="未校准时的电位斜率偏差")
OMNIS_UNTITERED_FACTOR = _register("metrohm_omnis.untitered_factor", value=0.92, unit="1", evidence="assumption",
                                   source="synthetic true-to-nominal titrant titer ratio before standardization",
                                   affects="未标定滴定度时的浓度及毫摩尔数系统误差")
OMNIS_UNCONDITIONED_TAU_MULT = _register("metrohm_omnis.unconditioned_tau_multiplier", value=3.0, unit="1",
                                         evidence="assumption",
                                         source="sluggish response factor of an unconditioned pH glass bulb",
                                         affects="未活化电极的响应滞后")
OMNIS_STIRRER_REF = _register("metrohm_omnis.stirrer_reference_speed", value=8, unit="1", evidence="spec",
                              source=OMNIS_SOURCE + ", Stirrer rate setting midpoint (1 to 15)",
                              affects="搅拌速率对电极响应时间的基准值")


class OmnisTitrator(Station):
    KEY = "metrohm_omnis"
    DEFAULT_ID = "omnis"
    CHEM_ID = "CHEM-101"
    LABEL = "Metrohm OMNIS Professional Titrator with Sample Robot"
    POSITIONS = tuple(range(1, 17))
    FORMATS = ("titration_beaker",)
    FIDELITY = {"note": "DET 动态等当点 pH 滴定与 MEAS pH，参数名称、范围与默认值按 Metrohm DET 文档；弱酸电荷平衡、电极响应时间与 ERC 换算为仿真假设。",
                "source": "https://www.metrohm.com/en_gb/product/210010320.html"}
    SETTINGS = {
        "titrant_concentration": _s("number", "concentration of the NaOH titrant in the cylinder", unit="mol/L",
                                    minimum=0.001, maximum=1.0, default=0.1, evidence="assumption",
                                    source="titrant of this workcell (0.1 mol/L NaOH); range chosen by this project",
                                    affects="等当点体积与含量计算"),
        "cylinder_volume": _s("integer", "cylinder unit volume", unit="mL", enum=[5, 10, 20, 50], default=10,
                              evidence="spec", source=OMNIS_HW, affects="最大加液速率、ERC 换算"),
        "auxiliary_volume": _s("number", "water the sample robot doses into the beaker before the titration starts",
                               unit="mL", minimum=0.0, maximum=60.0, default=50.0, evidence="assumption",
                               source="liquid handling of the OMNIS Sample Robot; volume range chosen by this project",
                               affects="滴定体积、溶解，pH 测定前的稀释"),
        "pause": _s("number", "waiting time after the start, for dissolving solid samples", unit="s", minimum=0,
                    maximum=999999, default=0, evidence="spec", source=OMNIS_SOURCE + ", Pause", affects="作业耗时"),
        "measuring_point_density": _s("integer", "measuring point density (0: densest)", minimum=0, maximum=9,
                                      default=4, evidence="spec", source=OMNIS_SOURCE, affects="每次加液目标电位变化、曲线点数"),
        "min_increment": _s("number", "smallest volume increment", unit="µL", minimum=0.05, maximum=999.9,
                            default=10.0, evidence="spec", source=OMNIS_SOURCE, affects="等当点附近的加液步长"),
        "signal_drift": _s("number", "maximum drift for measured value acceptance", unit="mV/min", minimum=0.1,
                           maximum=999.0, default=50.0, evidence="spec", source=OMNIS_SOURCE,
                           affects="每点等待时间；越大越快但读数滞后、终点偏后"),
        "min_waiting_time": _s("number", "minimum waiting time per measuring point", unit="s", minimum=0,
                               maximum=999999, default=0, evidence="spec", source=OMNIS_SOURCE, affects="每点等待时间"),
        "max_waiting_time": _s("number", "maximum waiting time per measuring point", unit="s", minimum=0,
                               maximum=999999, default=26, evidence="spec", source=OMNIS_SOURCE, affects="每点等待时间上限"),
        "stop_volume": _s("number", "stop after this titrant volume", unit="mL", minimum=0.0, maximum=9999.99,
                          default=100.0, evidence="spec", source=OMNIS_SOURCE + ", Stop volume", affects="滴定终止"),
        "stop_ep": _s("integer", "stop after this number of recognised equivalence points", minimum=1, maximum=9,
                      default=9, evidence="spec", source=OMNIS_SOURCE + ", Stop EP", affects="滴定终止"),
        "ep_criterion": _s("number", "equivalence points with a smaller ERC are ignored", minimum=0, maximum=200,
                           default=5, evidence="spec", source=OMNIS_SOURCE + ", EP criterion", affects="识别哪些终点"),
        "ep_recognition": _s("string", "filter of the recognised equivalence points", enum=["all", "greatest", "last", "off"],
                             default="all", evidence="spec", source=OMNIS_SOURCE + ", EP recognition (Window = OFF)",
                             affects="报告哪些终点"),
    }
    OFFICIAL_OPS_SETTINGS = {
        "stirrer_speed": _s("integer", "magnetic stirrer speed step (1 slow to 15 fast)", unit="1",
                            minimum=1, maximum=15, default=8, evidence="spec",
                            source=OMNIS_SOURCE + ", Stirrer rate 1 to 15",
                            affects="混匀与电极响应时间 tau：转速越低平衡越慢"),
        "electrode_id": _s("string", "active pH glass electrode identifier",
                           enum=["ll_unitrode_ph", "ecotrode_plus", "solvotrode"], default="ll_unitrode_ph",
                           evidence="assumption", source=OMNIS_HW + ": compatible Metrohm pH electrodes",
                           affects="更换电极需重新活化并校准 pH"),
    }
    OFFICIAL_OPS_CANCEL = True
    OFFICIAL_OPS_COMMANDS = {
        "prime_burette": {"arguments": {}, "description": "purge trapped air bubbles from the cylinder unit and tubing"},
        "condition_electrode": {"arguments": {}, "description": "condition the pH glass electrode before calibration or titration"},
        "calibrate_ph": {"arguments": {
            "buffers": spec("number_list", "pH calibration buffer values", unit="pH", minimum=1.0, maximum=13.0,
                            default=[4.01, 7.0, 9.21], min_items=2, max_items=5, required=False,
                            evidence="spec", source=OMNIS_SOURCE + ", standard 3-point pH buffer calibration",
                            affects="消除电极零点与斜率偏差"),
        }, "description": "calibrate pH electrode zero point (E0) and slope against reference buffers"},
        "determine_titer": {"arguments": {}, "description": "standardize the titrant concentration against a primary standard"},
    }
    COMMANDS = {
        "titrate": {"arguments": {"positions": spec("positions", "rack positions to titrate in this order")},
                    "description": "DET pH: dose the sample robot's auxiliary volume, then titrate each beaker with "
                                   "NaOH; dynamic increments, drift-controlled acceptance; the beaker goes to waste"},
        "measure": {"arguments": {"positions": spec("positions", "rack positions to measure")},
                    "description": "MEAS pH: dose the auxiliary volume, stir and accept the pH once the drift "
                                   "falls below signal_drift; the sample stays in the beaker"},
    }
    RESULTS = {
        "samples": "one entry per position, in run order",
        "samples[].position": "rack position",
        "samples[].container_id": "beaker",
        "samples[].sample_mass_mg": "weighed sample mass (null for liquid samples)",
        "samples[].status": "ok, stop_volume (stopped before finding stop_ep EPs) or overflow (beaker full)",
        "samples[].curve": "titrate: measuring points in order",
        "samples[].curve[].volume_ml": "titrant volume dosed (mL)",
        "samples[].curve[].ph": "accepted pH reading",
        "samples[].curve[].potential_mv": "accepted electrode potential (mV)",
        "samples[].curve[].time_s": "time since the titration start (s)",
        "samples[].endpoints": "titrate: recognised equivalence points",
        "samples[].endpoints[].ep": "EP number",
        "samples[].endpoints[].volume_ml": "EP volume, curve inflection by parabolic interpolation (mL)",
        "samples[].endpoints[].ph": "pH at the EP",
        "samples[].endpoints[].erc": "equivalence point recognition criterion of the EP",
        "samples[].endpoints[].titrant_mmol": "titrant consumed to the EP: volume times concentration (mmol)",
        "samples[].ph": "measure: accepted pH",
        "samples[].potential_mv": "measure: accepted potential (mV)",
        "samples[].duration_s": "time of this sample (s)",
        "titrant_concentration_mol_l": "titrant concentration used",
    }
    MANUAL = {
        "purpose": "Potentiometric acid-base titration and pH measurement of samples in a rack of 75 mL beakers.",
        "principle": "A glass electrode follows E = E0 - 59.16 mV x pH (25 °C). In DET the increment size follows the "
                     "slope of the curve; each point is accepted when the potential drift falls below signal_drift "
                     "(bounded by the waiting times). Equivalence points are the inflections of the curve (Tubbs-like "
                     "evaluation); the ERC grades each one and EPs below ep_criterion are ignored.",
        "operation": "Load weighed solids or liquid samples in titration beakers at rack positions, set the method "
                     "with set_parameters, then titrate or measure the positions; the sample robot doses the auxiliary "
                     "water, stirs, waits for pause and runs the method on each beaker in turn.",
        "preconditions": ["beakers loaded at every requested position", "the beaker volume plus titrant must stay "
                          "below 75 mL (titration stops with status overflow otherwise)"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._burette_primed = False
        self._bubble_ml = OMNIS_UNPRIMED_BUBBLE_ML if self.official_ops else 0.0
        self._electrode_conditioned = False
        self._calibrated_ph = False
        self._titer_determined = False
        self._determined_titer_factor = None
        self._active_electrode_id = "ll_unitrode_ph"
        self._active_titrant_conc = 0.1
        self._active_cylinder_vol = 10

    def can_cancel(self):
        return bool(self.CANCEL or self.official_ops)

    def set_parameters(self, given):
        out = super().set_parameters(given)
        if self.official_ops:
            merged = self.resolve_settings({})
            if merged["electrode_id"] != self._active_electrode_id:
                self._active_electrode_id = merged["electrode_id"]
                self._electrode_conditioned = False
                self._calibrated_ph = False
            if abs(merged["titrant_concentration"] - self._active_titrant_conc) > 1e-12:
                self._active_titrant_conc = merged["titrant_concentration"]
                self._titer_determined = False
                self._determined_titer_factor = None
            if merged["cylinder_volume"] != self._active_cylinder_vol:
                self._active_cylinder_vol = merged["cylinder_volume"]
                self._burette_primed = False
                self._bubble_ml = OMNIS_UNPRIMED_BUBBLE_ML
        return out

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "burette_primed": self._burette_primed,
            "residual_bubble_ml": round(self._bubble_ml, 4),
            "electrode_conditioned": self._electrode_conditioned,
            "calibrated_ph": self._calibrated_ph,
            "titer_determined": self._titer_determined,
            "titer_factor": self._determined_titer_factor,
            "electrode_id": self._active_electrode_id,
        }

    def plan(self, verb, args, settings):
        if verb == "prime_burette":
            return {"containers": [], "duration_s": OMNIS_PRIME_DURATION_S, "verb": verb}
        if verb == "condition_electrode":
            return {"containers": [], "duration_s": OMNIS_CONDITION_DURATION_S, "verb": verb}
        if verb == "calibrate_ph":
            return {"containers": [], "duration_s": OMNIS_CALIBRATE_DURATION_S, "verb": verb, "buffers": list(args["buffers"])}
        if verb == "determine_titer":
            return {"containers": [], "duration_s": OMNIS_TITER_DURATION_S, "verb": verb}
        containers = []
        for position in args["positions"]:
            container = self.container(position)
            if container.well.volume_ul <= 0 and solid_mass_mg(container.well) <= 0:
                raise StationError("InsufficientSample", f"beaker at {position} is empty", "load a sample")
            containers.append(container.id)
        runs, total = [], 0.0
        for position, container_id in zip(args["positions"], containers, strict=True):
            run = self._simulate(verb, self.cell.containers[container_id], settings)
            run.update(position=position, container_id=container_id)
            runs.append(run)
            total += run["duration_s"]
        return {"containers": containers, "duration_s": total, "runs": runs, "verb": verb}

    @staticmethod
    def sample_ph(well, aux_ml, titrant_mmol, titrant_ml):
        volume_l = (well.volume_ul / 1000.0 + aux_ml + titrant_ml) / 1000.0
        acid = compound_moles_mmol(well) / 1000.0 / volume_l
        buffer_total = (well.amount(BUFFER_ACID) + well.amount(BUFFER_BASE)) / 1e6 / volume_l
        sodium = (well.amount(BUFFER_BASE) / 1e6 + titrant_mmol / 1000.0) / volume_l
        ka, kb, kw = 10 ** -PKA_A, 10 ** -PKA_BUFFER, 1e-14

        def balance(ph):
            h = 10 ** -ph
            return h + sodium - kw / h - acid * ka / (ka + h) - buffer_total * kb / (kb + h)

        low, high = -1.0, 15.0
        for _ in range(70):
            middle = (low + high) / 2
            if balance(middle) > 0:
                low = middle
            else:
                high = middle
        return (low + high) / 2

    def _potential(self, ph):
        if self.official_ops and not self._calibrated_ph:
            return (400.0 + OMNIS_UNCALIBRATED_E0_OFFSET_MV) - (NERNST_MV * OMNIS_UNCALIBRATED_SLOPE_FACTOR) * ph
        return 400.0 - NERNST_MV * ph

    def _simulate(self, verb, container, settings):
        well, aux = container.well, settings["auxiliary_volume"]
        nominal_c = settings["titrant_concentration"]
        actual_c = nominal_c * OMNIS_UNTITERED_FACTOR if self.official_ops else nominal_c
        bubble_ml = self._bubble_ml if self.official_ops and not self._burette_primed else 0.0
        tau = OMNIS_ELECTRODE_TAU_S
        if self.official_ops:
            tau *= (OMNIS_STIRRER_REF / settings["stirrer_speed"]) ** 0.7
            if not self._electrode_conditioned:
                tau *= OMNIS_UNCONDITIONED_TAU_MULT
        drift = settings["signal_drift"]

        def wait_for(delta_mv):
            if delta_mv == 0:
                return settings["min_waiting_time"]
            needed = tau * log(max(1.0, abs(delta_mv) * 60.0 / (tau * drift)))
            return min(settings["max_waiting_time"], max(settings["min_waiting_time"], needed))

        base = {"sample_mass_mg": container.weighed_mg}
        if verb == "measure":
            ph = self.sample_ph(well, aux, 0.0, 0.0)
            equilibrium = self._potential(ph)
            start = self._potential(7.0)
            t = wait_for(equilibrium - start)
            measured = equilibrium + (start - equilibrium) * exp(-t / tau) + self.noise(OMNIS_NOISE_MV)
            return base | {"status": "ok", "ph": round((400.0 - measured) / NERNST_MV, 3),
                           "potential_mv": round(measured, 1), "duration_s": round(settings["pause"] + t, 3)}
        capacity_ml = CONTAINER_FORMATS["titration_beaker"][1] / 1000.0
        room = capacity_ml - well.volume_ul / 1000.0 - aux
        stop_volume = min(settings["stop_volume"], max(0.0, room))
        max_rate = CYLINDER_MAX_RATE[settings["cylinder_volume"]] / 60.0
        target_mv = 2.5 * (settings["measuring_point_density"] + 1)
        min_inc = settings["min_increment"] / 1000.0
        max_inc = settings["cylinder_volume"] / 20.0
        volume, time_s = 0.0, settings["pause"]
        reading = self._potential(self.sample_ph(well, aux, 0.0, 0.0))
        curve = [{"volume_ml": 0.0, "ph": None, "potential_mv": reading, "time_s": time_s}]
        slope, status = None, "stop_volume"
        while volume < stop_volume - 1e-12:
            step = min_inc if slope is None else min(max_inc, max(min_inc, target_mv / max(abs(slope), 1e-9)))
            step = min(step, stop_volume - volume)
            volume += step
            effective_vol = max(0.0, volume - bubble_ml)
            equilibrium = self._potential(self.sample_ph(well, aux, actual_c * effective_vol, effective_vol))
            wait = max(step / max_rate, wait_for(equilibrium - reading))
            new = equilibrium + (reading - equilibrium) * exp(-wait / tau) + self.noise(OMNIS_NOISE_MV)
            time_s += wait
            slope = (new - reading) / step
            reading = new
            curve.append({"volume_ml": volume, "ph": None, "potential_mv": reading, "time_s": time_s})
            if len(self._endpoints(curve, settings, final=False)) >= settings["stop_ep"]:
                status = "ok"
                break
            if len(curve) > 5000:
                break
        if status != "ok" and volume >= room - 1e-9 and room < settings["stop_volume"]:
            status = "overflow"
        for point in curve:
            point["ph"] = round((400.0 - point["potential_mv"]) / NERNST_MV, 3)
            point["potential_mv"] = round(point["potential_mv"], 2)
            point["volume_ml"] = round(point["volume_ml"], 5)
            point["time_s"] = round(point["time_s"], 2)
        used_c = actual_c if (self.official_ops and self._titer_determined) else nominal_c
        endpoints = self._endpoints(curve, settings, final=True)
        for index, ep in enumerate(endpoints, 1):
            ep["ep"] = index
            ep["titrant_mmol"] = round(ep["volume_ml"] * used_c, 6)
        return base | {"status": status, "curve": curve, "endpoints": endpoints, "duration_s": round(time_s, 3)}

    def _endpoints(self, curve, settings, final):
        if len(curve) < 5:
            return []
        volumes = [p["volume_ml"] for p in curve]
        potentials = [p["potential_mv"] for p in curve]
        mids = [(volumes[i] + volumes[i + 1]) / 2 for i in range(len(curve) - 1)]
        slopes = [abs(potentials[i + 1] - potentials[i]) / max(volumes[i + 1] - volumes[i], 1e-12)
                  for i in range(len(curve) - 1)]
        found = []
        for i in range(1, len(slopes) - 1):
            if slopes[i] > slopes[i - 1] and slopes[i] >= slopes[i + 1] and i + 2 < len(slopes):
                x0, x1, x2 = mids[i - 1], mids[i], mids[i + 1]
                y0, y1, y2 = slopes[i - 1], slopes[i], slopes[i + 1]
                denominator = (x0 - x1) * (x0 - x2) * (x1 - x2)
                a = (x2 * (y1 - y0) + x1 * (y0 - y2) + x0 * (y2 - y1)) / denominator if denominator else 0.0
                b = (x2 ** 2 * (y0 - y1) + x1 ** 2 * (y2 - y0) + x0 ** 2 * (y1 - y2)) / denominator if denominator else 0.0
                vertex = -b / (2 * a) if a < 0 else x1
                vertex = min(max(vertex, x0), x2)
                erc = slopes[i] * settings["cylinder_volume"] * OMNIS_ERC_SCALE
                if erc < settings["ep_criterion"]:
                    continue
                k = max(j for j in range(len(volumes)) if volumes[j] <= vertex) if vertex >= volumes[0] else 0
                k = min(k, len(volumes) - 2)
                frac = (vertex - volumes[k]) / max(volumes[k + 1] - volumes[k], 1e-12)
                potential = potentials[k] + frac * (potentials[k + 1] - potentials[k])
                found.append({"volume_ml": round(vertex, 5), "ph": round((400.0 - potential) / NERNST_MV, 3),
                              "erc": round(erc, 3)})
        if not final:
            return found
        mode = settings["ep_recognition"]
        if mode == "off":
            return []
        if mode == "greatest" and found:
            return [max(found, key=lambda ep: ep["erc"])]
        if mode == "last" and found:
            return [found[-1]]
        return found[:settings["stop_ep"]]

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        settings = self.jobs[job_id]["parameters"]["settings"]
        verb = plan["verb"]
        if verb == "prime_burette":
            frac = min(1.0, max(0.0, elapsed_s / max(plan["duration_s"], 1e-9)))
            if elapsed_s > 1e-9:
                self._bubble_ml = max(0.0, self._bubble_ml * (1.0 - frac))
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._bubble_ml = 0.0
                self._burette_primed = True
            if error:
                return None
            return {"burette_primed": self._burette_primed, "residual_bubble_ml": round(self._bubble_ml, 4)}
        if verb == "condition_electrode":
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._electrode_conditioned = True
            if error:
                return None
            return {"electrode_id": self._active_electrode_id, "electrode_conditioned": self._electrode_conditioned}
        if verb == "calibrate_ph":
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._calibrated_ph = True
            if error:
                return None
            return {"electrode_id": self._active_electrode_id, "buffers": list(plan["buffers"]),
                    "calibrated_ph": self._calibrated_ph,
                    "slope_percent": 100.0 if self._calibrated_ph else round(100.0 * OMNIS_UNCALIBRATED_SLOPE_FACTOR, 1)}
        if verb == "determine_titer":
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._titer_determined = True
                self._determined_titer_factor = OMNIS_UNTITERED_FACTOR
            if error:
                return None
            actual_c = (settings["titrant_concentration"] * self._determined_titer_factor
                        if self._determined_titer_factor is not None else None)
            return {"titer_determined": self._titer_determined, "titer_factor": self._determined_titer_factor,
                    "actual_concentration_mol_l": None if actual_c is None else round(actual_c, 6)}
        samples, used = [], 0.0
        for run in plan["runs"]:
            used += run["duration_s"]
            if used > elapsed_s + 1e-9:
                break
            container = self.cell.containers[run["container_id"]]
            if plan["verb"] == "titrate":
                self.cell.to_waste(container.id, instrument=self.device_id, time_s=self.jobs[job_id]["started_s"])
                titrant = run["curve"][-1]["volume_ml"]
                self.cell.ledger["waste"]["liquid_ul"] = self.cell.ledger["waste"].get("liquid_ul", 0.0) + (
                    settings["auxiliary_volume"] + titrant) * 1000.0
                container.well = Well(0.0, 0.0)
            elif settings["auxiliary_volume"]:
                container.well = replace(container.well, volume_ul=container.well.volume_ul + settings["auxiliary_volume"] * 1000.0)
            samples.append({key: deepcopy(value) for key, value in run.items()})
        if error:
            return None
        if not self.official_ops:
            return {"samples": samples, "titrant_concentration_mol_l": settings["titrant_concentration"]}
        reported_c = settings["titrant_concentration"] * OMNIS_UNTITERED_FACTOR if self._titer_determined else settings["titrant_concentration"]
        return {"samples": samples, "titrant_concentration_mol_l": round(reported_c, 6)}


# ================================================================ CHEM-102 Metrohm 899 Coulometer with 885 Compact Oven SC

KF_SOURCE = "Metrohm 899 Coulometer manual 8.899.8001EN (2020-02-25), 7.1 KFC parameters and 9.5 oven method examples"
OVEN_SOURCE = "Metrohm 885 Compact Oven SC manual 8.885.8002EN: 17 sample positions plus a conditioning position, " \
              "oven temperature 50 to 250 °C (default 110 °C), gas flow 10 to 150 mL/min (default 50 mL/min)"
KF_RATES = {"slow": (1000.0, 0.3), "optimal": (2241.0, 15.0), "fast": (2241.0, 30.0)}  # max rate, min rate µg/min
_register("metrohm_899.titration_rate_sets", value=KF_RATES, unit="µg/min", evidence="spec",
          source=KF_SOURCE + ", Table 3 (max. rate 2241 µg/min is the 'max.' selection)",
          affects="碘生成速率上下限：大量水分时的滴定耗时")
KF_DRIFT = _register("metrohm_899.background_drift_ug_min", range=(2.0, 8.0), unit="µg/min", evidence="assumption",
                     source=KF_SOURCE + " (a constant drift of up to 4 µg/min is normal, up to 10 µg/min with an oven); "
                            "per-instrument draw of this project", affects="调节漂移、漂移校正、终止判据")
KF_GAS_LAG_S = _register("metrohm_899.gas_lag_s_at_50ml_min", value=20.0, unit="s", evidence="assumption",
                         source="transfer of released water by the carrier gas to the cell; synthetic first-order lag, "
                                "inversely proportional to the gas flow", affects="水到达滴定池的延迟，气流越小越慢")
KF_GAS_MOISTURE = _register("metrohm_899.gas_drift_ug_min_at_50ml_min", value=1.0, unit="µg/min", evidence="assumption",
                            source="residual moisture of the dried carrier gas, proportional to the flow",
                            affects="背景漂移随气流增加")
KF_CONDITION_DURATION_S = _register("metrohm_899.condition_duration_s", value=180.0, unit="s", evidence="assumption",
                                    source="synthetic coulometric cell pre-titration drying and drift stabilization time",
                                    affects="库仑池预调节耗时")
KF_UNCONDITIONED_DRIFT_UG_MIN = _register("metrohm_899.unconditioned_drift_ug_min", value=22.0, unit="µg/min",
                                          evidence="assumption",
                                          source="synthetic excess background drift from residual moisture in an unconditioned coulometric cell",
                                          affects="未调节库仑池时的高背景漂移：默认 start_drift 下触发拒绝，强制测定时测水结果偏高")


class KarlFischerOven(Station):
    KEY = "metrohm_899"
    DEFAULT_ID = "kf"
    CHEM_ID = "CHEM-102"
    LABEL = "Metrohm 899 Coulometer with 885 Compact Oven SC"
    POSITIONS = tuple(range(1, 18))
    FORMATS = ("kf_oven_vial",)
    FIDELITY = {"note": "无人值守配置：899 库仑仪加 885 Compact Oven SC 炉式进样器（17 个样品位）。KFC 参数按 899 手册，炉温与载气按 885 手册；样品释水、分解产水、载气滞后与背景漂移为仿真假设。",
                "source": "https://www.metrohm.com/content/dam/metrohm/shared/documents/manuals/88/88998001EN.pdf"}
    SETTINGS = {
        "oven_temperature": _s("number", "oven temperature of the sample changer", unit="°C", minimum=50, maximum=250,
                               default=110, evidence="spec", source=OVEN_SOURCE,
                               affects="释水速度；过低释放不完全，过高样品分解产水"),
        "gas_flow": _s("number", "carrier gas flow through the vial", unit="mL/min", minimum=10, maximum=150,
                       default=50, evidence="spec", source=OVEN_SOURCE, affects="水到达滴定池的速度与背景漂移"),
        "start_drift": _s("number", "drift below which conditioning is OK", unit="µg/min", minimum=1, maximum=999,
                          default=20, evidence="spec", source=KF_SOURCE, affects="调节是否通过"),
        "stabilizing_time": _s("number", "time the drift must stay below start_drift", unit="s", minimum=0,
                               maximum=999999, default=0, evidence="spec", source=KF_SOURCE, affects="作业耗时"),
        "drift_correction": _s("string", "drift correction of the result", enum=["auto", "manual", "off"],
                               default="auto", evidence="spec", source=KF_SOURCE, affects="结果是否扣除背景漂移"),
        "drift_value": _s("number", "drift for manual drift correction", unit="µg/min", minimum=0.0, maximum=99.9,
                          default=0.0, evidence="spec", source=KF_SOURCE, affects="手动漂移校正量"),
        "titration_rate": _s("string", "predefined control parameter set", enum=["slow", "optimal", "fast"],
                             default="optimal", evidence="spec", source=KF_SOURCE + ", Table 3", affects="碘生成速率上下限"),
        "stop_criterion": _s("string", "stop criterion of the titration", enum=["drift", "time", "rel_drift"],
                             default="rel_drift", evidence="spec", source=KF_SOURCE + " (selection off not modelled)",
                             affects="何时结束滴定；过早结束则释水不完全"),
        "stop_drift": _s("number", "stop drift (stop_criterion drift)", unit="µg/min", minimum=1, maximum=999,
                         default=5, evidence="spec", source=KF_SOURCE, affects="终止判据"),
        "relative_stop_drift": _s("number", "drift above the start drift at which the titration stops (rel_drift)",
                                  unit="µg/min", minimum=1, maximum=999, default=5, evidence="spec", source=KF_SOURCE,
                                  affects="终止判据"),
        "delay_time": _s("number", "time the endpoint must hold (stop_criterion time)", unit="s", minimum=0,
                         maximum=999, default=10, evidence="spec", source=KF_SOURCE, affects="终止判据"),
        "extraction_time": _s("number", "minimum titration time", unit="s", minimum=0, maximum=999999, default=180,
                              evidence="spec", source=KF_SOURCE + " (default 0 s; 180 s in the oven method example 9.5)",
                              affects="最短滴定时间"),
    }
    COMMANDS = {"determine": {"arguments": {"positions": spec("positions", "oven sample positions in run order")},
                              "description": "condition the cell, then for each vial: lower the needle, move the vial "
                                             "into the oven, transfer the released water with the carrier gas and "
                                             "titrate it coulometrically until the stop criterion"}}
    OFFICIAL_OPS_COMMANDS = {
        "condition_cell": {
            "arguments": {
                "duration_s": _s("number", "coulometric cell conditioning duration", unit="s", minimum=10.0,
                                 maximum=1800.0, default=KF_CONDITION_DURATION_S, required=False,
                                 evidence="assumption", source=KF_SOURCE + "; synthetic conditioning duration",
                                 affects="预调节时长与残留漂移下降程度"),
            },
            "description": "condition the coulometric KF cell and dry carrier-gas path until background drift reaches baseline",
        },
    }
    RESULTS = {
        "conditioning": "conditioning before the first sample",
        "conditioning.drift_ug_min": "drift when conditioning was OK (µg/min)",
        "conditioning.ok": "whether the drift fell below start_drift",
        "samples": "one entry per vial",
        "samples[].position": "rack position",
        "samples[].container_id": "vial",
        "samples[].sample_mass_mg": "weighed sample mass (null for a blank vial)",
        "samples[].water_ug": "water found after drift correction (µg)",
        "samples[].water_percent": "water content, water_ug over the sample mass (null for blanks)",
        "samples[].charge_c": "generator charge for the water titrated, 10.712 C per mg (C)",
        "samples[].drift_start_ug_min": "drift at the start of the determination (µg/min)",
        "samples[].duration_s": "titration time (s)",
        "samples[].curve": "water titrated against time",
        "samples[].curve[].time_s": "time since the vial entered the oven (s)",
        "samples[].curve[].water_ug": "cumulative water titrated (µg, without drift correction)",
        "samples[].curve[].drift_ug_min": "measured drift (µg/min)",
    }
    MANUAL = {
        "purpose": "Water content of solids by the Karl Fischer oven method, unattended over 17 vials.",
        "principle": "The oven heats the sealed vial; dry carrier gas carries the released water into the coulometric "
                     "cell, where iodine is generated (2 electrons per water molecule, 10.712 C per mg). The titration "
                     "stops when the drift meets the stop criterion after the extraction time; the drift times the "
                     "titration time is subtracted (drift correction). Water from the air sealed in the vial is part of "
                     "every result, so run blank vials. Too low an oven temperature releases water incompletely; too "
                     "high a temperature can decompose the sample and form water.",
        "operation": "Weigh samples into vials and crimp them, load the vials, set the oven and KFC parameters and "
                     "run determine on the positions. Vials stay in the rack with their dried sample.",
        "preconditions": ["vials at every requested position", "conditioning OK (drift below start_drift)"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        low, high = KF_DRIFT
        self.background_drift = Random(f"{cell.seed}:{device_id}:drift").uniform(low, high)
        self._unconditioned_drift = KF_UNCONDITIONED_DRIFT_UG_MIN if self.official_ops else 0.0
        self._cell_conditioned = False

    def can_cancel(self):
        return bool(self.CANCEL or self.official_ops)

    def hidden(self):
        return super().hidden() | {"background_drift_ug_min": self.background_drift}

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"cell_conditioned": self._cell_conditioned,
                "excess_drift_ug_min": round(self._unconditioned_drift, 2)}

    def plan(self, verb, args, settings):
        steady_drift = self.background_drift + KF_GAS_MOISTURE * settings["gas_flow"] / 50.0
        if verb == "condition_cell":
            return {"verb": "condition_cell", "containers": [], "duration_s": float(args["duration_s"]),
                    "steady_drift": steady_drift, "initial_excess": self._unconditioned_drift}
        containers = [self.container(position).id for position in args["positions"]]
        drift = steady_drift + (self._unconditioned_drift if self.official_ops else 0.0)
        if drift >= settings["start_drift"]:
            fix = ("run condition_cell first, raise start_drift, or lower the gas flow"
                   if self.official_ops and self._unconditioned_drift > 0
                   else "raise start_drift or lower the gas flow")
            raise StationError("CommandRejected", f"conditioning not OK: drift {drift:.1f} µg/min is not below "
                               f"start_drift {settings['start_drift']} µg/min", fix)
        runs, total = [], 60.0 + settings["stabilizing_time"]
        for position, container_id in zip(args["positions"], containers, strict=True):
            run = self._simulate(self.cell.containers[container_id], settings, drift, steady_drift=steady_drift)
            run.update(position=position, container_id=container_id)
            runs.append(run)
            total += run["duration_s"] + 30.0
        return {"containers": containers, "duration_s": total, "runs": runs, "drift": drift}

    def _simulate(self, container, settings, drift, *, steady_drift=None):
        well = container.well
        temperature = settings["oven_temperature"]
        lag = KF_GAS_LAG_S * 50.0 / settings["gas_flow"]
        max_rate, min_rate = KF_RATES[settings["titration_rate"]]
        dt = 1.0
        arrived_total, titrated, sample = 0.0, 0.0, well
        pipe = 0.0
        released_log = []
        t, curve = 0.0, []
        evolved_sum = {}
        end = None
        hold = 0.0
        while t < 7200.0:
            sample, evolved = heat_step(sample, dt, temperature)
            for key, value in evolved.items():
                evolved_sum[key] = evolved_sum.get(key, 0.0) + value
            pipe += (evolved.get("water", 0.0) + evolved.get("decomposition_water", 0.0)) * 1000.0
            arriving = pipe * (1 - exp(-dt / lag))
            pipe -= arriving
            arrived_total += arriving
            backlog = arrived_total - titrated
            rate_cap = max_rate * dt / 60.0
            step = min(backlog, rate_cap)
            titrated += step
            t += dt
            measured_drift = (step / dt) * 60.0 + drift
            if int(t) % 10 == 0:
                curve.append({"time_s": t, "water_ug": round(titrated + drift * t / 60.0, 2),
                              "drift_ug_min": round(measured_drift + self.noise(0.2), 2)})
            if t < settings["extraction_time"]:
                continue
            criterion = settings["stop_criterion"]
            if criterion == "drift" and measured_drift <= settings["stop_drift"]:
                end = t
            elif criterion == "rel_drift" and measured_drift <= drift + settings["relative_stop_drift"]:
                end = t
            elif criterion == "time":
                hold = hold + dt if measured_drift - drift < min_rate else 0.0
                if hold >= settings["delay_time"]:
                    end = t
            if end is not None:
                break
        end = t if end is None else end
        raw = titrated + drift * end / 60.0
        auto_drift = drift if not self.official_ops or steady_drift is None else steady_drift
        correction = {"auto": auto_drift, "manual": settings["drift_value"], "off": 0.0}[settings["drift_correction"]]
        water = raw - correction * end / 60.0 + self.noise(0.5)
        mass = container.weighed_mg
        return {"sample_mass_mg": mass, "water_ug": round(water, 2),
                "water_percent": round(water / (mass * 1000.0) * 100.0, 4) if mass else None,
                "charge_c": round(raw / 1000.0 / WATER_MG_PER_COULOMB, 4),
                "drift_start_ug_min": round(drift, 2), "duration_s": end, "curve": curve,
                "_final": sample, "_evolved": evolved_sum}

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        if plan.get("verb") == "condition_cell":
            if elapsed_s > 1e-9:
                drop = KF_UNCONDITIONED_DRIFT_UG_MIN * (elapsed_s / KF_CONDITION_DURATION_S)
                self._unconditioned_drift = max(0.0, plan["initial_excess"] - drop)
            self._cell_conditioned = self._unconditioned_drift <= 1e-6
            if error:
                return None
            return {"cell_conditioned": self._cell_conditioned,
                    "excess_drift_ug_min": round(self._unconditioned_drift, 2),
                    "drift_ug_min": round(plan["steady_drift"] + self._unconditioned_drift, 2)}
        used, samples = 60.0, []
        for run in plan["runs"]:
            used += run["duration_s"] + 30.0
            if used > elapsed_s + 1e-9:
                break
            container = self.cell.containers[run["container_id"]]
            container.well = run["_final"]
            self.cell.add_evolved(run["_evolved"])
            samples.append({key: deepcopy(value) for key, value in run.items() if not key.startswith("_")})
        if error:
            return None
        return {"conditioning": {"drift_ug_min": round(plan["drift"], 2), "ok": True}, "samples": samples}


# ================================================================ CHEM-006 METTLER TOLEDO MP70

MP70_SOURCE = ("METTLER TOLEDO MP70/MP80/MP90 User Manual (Start analysis window: T(start), waiting time, heating "
               "rate, T(end)); simulation ranges")
MP70_LAG = _register("mt_mp70.sample_tau_s", value=(8.0, 4.0), unit="s, s per 50 µm", evidence="assumption",
                     source="capillary thermal time constant tau = 8 s + 4 s x d/50 µm; selected so that the lag at 1 °C/min is "
                            "about 0.2 K", affects="升温越快报告熔点越高（药典模式不做热力学校正）")
MP70_WIDTH = _register("mt_mp70.transition_width_k", value=(0.25, 0.001), unit="K, K per µm", evidence="assumption",
                       source="instrumental broadening 0.25 K plus particle size / 1 mm in the simulation", affects="熔程宽度的仪器项")
MP70_VERIFY_DURATION_S = _register("mt_mp70.verify_duration_s", value=120.0, unit="s", evidence="assumption",
                                   source="synthetic certified reference material melting-point verification cycle duration",
                                   affects="标准物质温度核查耗时")
MP70_UNCALIBRATED_OFFSET_C = _register("mt_mp70.uncalibrated_offset_c", value=-2.4, unit="°C", evidence="assumption",
                                      source="synthetic pre-verification furnace sensor offset relative to indicated temperature",
                                      affects="未执行标准物质温度核查时的熔点读数系统偏移")


class MeltingPoint(Station):
    KEY = "mt_mp70"
    DEFAULT_ID = "mp70"
    CHEM_ID = "CHEM-006"
    LABEL = "METTLER TOLEDO MP70 automatic melting point system"
    POSITIONS = (1, 2, 3, 4)
    FORMATS = ("mp_capillary",)
    FIDELITY = {"note": "四根毛细管同炉升温，透光法判定起始点（10 %）和清亮点（90 %）。熔化分数按 van 't Hoff 杂质降低，热滞后和展宽系数为仿真假设。",
                "source": "https://www.mt.com/sg/en/home/products/Laboratory_Analytics_Browse/melting-point-apparatus/instruments/mp70-melting-point-system.html"}
    SETTINGS = {
        "start_temperature": _s("number", "T(start): the furnace is held here while capillaries are inserted",
                                unit="°C", minimum=20, maximum=350, default=50, evidence="spec", source=MP70_SOURCE,
                                affects="扫描起点"),
        "end_temperature": _s("number", "T(end) of the heating ramp", unit="°C", minimum=20, maximum=350, default=100,
                              evidence="spec", source=MP70_SOURCE, affects="扫描终点"),
        "heating_rate": _s("number", "heating rate of the ramp", unit="°C/min", minimum=0.1, maximum=20.0, default=1.0,
                           evidence="spec", source=MP70_SOURCE, affects="热滞后：越快报告熔点越高"),
        "waiting_time": _s("integer", "waiting time at T(start) before the ramp", unit="s", minimum=0, maximum=3600,
                           default=30, evidence="assumption", source=MP70_SOURCE + " (range not in the User Manual)",
                           affects="作业耗时"),
    }
    COMMANDS = {"start_analysis": {"arguments": {}, "description": "heat to T(start), insert the loaded capillaries, "
                                                 "wait, ramp to T(end) and evaluate each capillary by transmitted light"}}
    OFFICIAL_OPS_COMMANDS = {
        "verify_temperature_standard": {
            "arguments": {
                "standard": _s("string", "certified melting-point reference standard",
                               enum=["vanillin", "phenacetin", "caffeine"], default="phenacetin",
                               required=False, evidence="spec",
                               source=MP70_SOURCE + "; Pharmacopoeia melting-point reference substances",
                               affects="温度校准确认所用标准物质"),
            },
            "description": "verify and adjust the furnace temperature scale against a certified melting-point standard",
        },
    }
    RESULTS = {
        "capillaries": "one entry per loaded capillary",
        "capillaries[].position": "capillary position 1 to 4",
        "capillaries[].container_id": "capillary",
        "capillaries[].onset_c": "furnace temperature at 10 % transmission rise (°C; null if not reached)",
        "capillaries[].melting_point_c": "clear point: furnace temperature at 90 % (°C; null if not reached)",
        "capillaries[].melting_range_c": "clear point minus onset (K; null if either is missing)",
        "capillaries[].curve": "transmission against furnace temperature, every 0.1 °C",
        "capillaries[].curve[].temperature_c": "furnace temperature (°C)",
        "capillaries[].curve[].transmission": "transmitted light, 0 (opaque) to 1",
        "heating_rate_c_min": "heating rate of the run (°C/min)",
    }
    MANUAL = {
        "purpose": "Melting point and melting range of up to four capillaries in one run.",
        "principle": "A crystalline powder scatters light; melting makes the capillary transparent. The onset is taken "
                     "at 10 % and the clear point (reported melting point) at 90 % of the transmission rise. Values "
                     "are furnace temperatures (pharmacopeia mode), so a faster heating rate gives higher values. "
                     "Impurities lower and broaden the melting range; an amorphous sample softens above its glass "
                     "transition; decomposition darkens the sample.",
        "operation": "Fill capillaries about 3 mm high, load them at positions 1 to 4, set T(start) about 5 to 10 °C "
                     "below the expected melting point, T(end) and the heating rate, then start_analysis. Capillaries "
                     "are discarded after the run.",
        "preconditions": ["at least one capillary loaded", "end_temperature above start_temperature"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._temp_verified = False

    def can_cancel(self):
        return bool(self.CANCEL or self.official_ops)

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"temp_verified": self._temp_verified,
                "temperature_offset_c": 0.0 if self._temp_verified else round(-MP70_UNCALIBRATED_OFFSET_C, 2),
                "furnace_temperature_c": self._indicated_furnace_temperature_c()}

    # Nominal Pharmacopoeia reference-standard verification ramps (start_c, end_c) over MP70_VERIFY_DURATION_S.
    _VERIFY_STANDARD_RAMPS = {
        "vanillin": (80.0, 84.0),
        "phenacetin": (133.0, 137.0),
        "caffeine": (234.0, 238.0),
    }

    @classmethod
    def _furnace_program_for_job(cls, job):
        command = job["command"]
        if command == "start_analysis":
            settings = job["parameters"]["settings"]
            return (
                float(settings["start_temperature"]),
                float(settings["end_temperature"]),
                float(settings["heating_rate"]),
                float(settings["waiting_time"]),
            )
        if command == "verify_temperature_standard":
            standard = job["parameters"]["arguments"].get("standard", "phenacetin")
            start_c, end_c = cls._VERIFY_STANDARD_RAMPS[standard]
            rate_c_min = (end_c - start_c) / (MP70_VERIFY_DURATION_S / 60.0)
            return start_c, end_c, rate_c_min, 0.0
        return None

    def _indicated_furnace_temperature_c(self):
        """Evaluate the public furnace program at the current instrument time."""
        if self.state == "faulted":
            return None
        latest = next(
            (job for job in reversed(self.jobs.values())
             if job["command"] in ("start_analysis", "verify_temperature_standard")),
            None,
        )
        if latest is None:
            # Initialize the indication at the nominal room temperature, independent of hidden sample conditions.
            return SEALING_AIR["temperature_c"]

        start_c, end_c, rate_c_min, wait_s = self._furnace_program_for_job(latest)
        status = latest["status"]
        if status == "completed":
            # MP70 End behavior = End temperature. This mode holds the latched endpoint until another program.
            return float(end_c)
        if status == "failed":
            return None
        now = self.cell.time_s
        if status == "cancelled":
            # The abort leaves no modeled temperature trajectory beyond the instant at which it occurred.
            if round(now, 6) != latest["finished_s"]:
                return None
            now = latest["finished_s"]
        elapsed_ramp_s = max(0.0, now - latest["started_s"] - wait_s)
        indicated_c = start_c + elapsed_ramp_s * rate_c_min / 60.0
        return round(min(indicated_c, end_c), 2)

    def check_settings(self, settings):
        if settings["end_temperature"] <= settings["start_temperature"]:
            raise dc.ValidationError("end_temperature", "end_temperature must be above start_temperature",
                                     "raise end_temperature or lower start_temperature")

    def plan(self, verb, args, settings):
        if verb == "verify_temperature_standard":
            return {"verb": "verify_temperature_standard", "containers": [], "positions": [],
                    "duration_s": MP70_VERIFY_DURATION_S, "standard": args["standard"]}
        if not self.tray:
            raise StationError("CarrierMissing", "no capillary is loaded", "load capillaries at positions 1 to 4")
        duration = settings["waiting_time"] + (settings["end_temperature"] - settings["start_temperature"]) / \
            settings["heating_rate"] * 60.0
        positions = sorted(self.tray)
        return {"containers": [self.tray[p] for p in positions], "positions": positions, "duration_s": duration}

    @staticmethod
    def melt_fraction(well, sample_c, width_k):
        solids = {name: well.amount(name) for name in FORMS + (IMPURITY, DEGRADANT, EXCIPIENT)}
        total = sum(solids.values())
        if total <= 0:
            return 0.0
        moles = compound_moles_mmol(well)
        impurity = sum(solids[name] / MATERIALS[name]["mw"] for name in (IMPURITY, DEGRADANT))
        x = impurity / (moles + impurity) if moles + impurity else 0.0
        nodes = ((-1.3556, 0.2221), (0.0, 0.5558), (1.3556, 0.2221))

        def crystalline(name, t):
            tm = MATERIALS[name]["tm_c"] + 273.15
            span = x * R_GAS * tm ** 2 / (MATERIALS[name]["dh_kj"] * 1e3)
            tk = t + 273.15
            if tk >= tm:
                return 1.0
            return min(1.0, span / (tm - tk)) if span > 0 else 0.0

        fraction = 0.0
        for name in CRYSTALLINE:
            if solids[name]:
                fraction += solids[name] / total * sum(w * crystalline(name, sample_c + z * width_k) for z, w in nodes)
        soft = solids[AMORPHOUS] + solids[EXCIPIENT]
        if soft:
            tg = MATERIALS[AMORPHOUS]["tg_c"] + 15.0
            fraction += soft / total / (1 + exp(-(sample_c - tg) / 2.0))
        return fraction

    def finish(self, job_id, elapsed_s, error):
        settings = self.jobs[job_id]["parameters"]["settings"]
        plan = self._hidden[job_id]["plan"]
        if plan.get("verb") == "verify_temperature_standard":
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._temp_verified = True
            if error:
                return None
            return {"standard": plan["standard"], "temp_verified": self._temp_verified,
                    "temperature_offset_c": 0.0 if self._temp_verified else round(-MP70_UNCALIBRATED_OFFSET_C, 2)}
        temp_offset = MP70_UNCALIBRATED_OFFSET_C if (self.official_ops and not self._temp_verified) else 0.0
        start, end, rate = settings["start_temperature"], settings["end_temperature"], settings["heating_rate"] / 60.0
        ramp_s = max(0.0, min(elapsed_s - settings["waiting_time"], (end - start) / rate))
        dt = min(5.0, 0.02 / rate)
        out = []
        for position, container_id in zip(plan["positions"], plan["containers"], strict=True):
            container = self.cell.containers[container_id]
            well = container.well
            d = particle_size_um(well)
            tau = MP70_LAG[0] + MP70_LAG[1] * d / 50.0
            width = MP70_WIDTH[0] + MP70_WIDTH[1] * d
            sample = well
            sample, evolved = heat(sample, settings["waiting_time"], start + temp_offset)
            melted, degraded, onset, clear = 0.0, 0.0, None, None
            curve, next_point = [], start
            t = 0.0
            initial_solids = sum(sample.amount(name) for name in DECOMPOSING) or 1.0
            while t < ramp_s - 1e-9:
                h = min(dt, ramp_s - t)
                t += h
                furnace = start + rate * t
                sample_c = furnace + temp_offset - rate * tau * (1 - exp(-t / tau))
                sample, more = heat_step(sample, h, sample_c)
                for key, value in more.items():
                    evolved[key] = evolved.get(key, 0.0) + value
                degraded = 1 - sum(sample.amount(name) for name in DECOMPOSING) / initial_solids
                melted = max(melted, self.melt_fraction(well, sample_c, width))
                transmission = max(0.0, min(1.0, (0.05 + 0.9 * melted) * (1 - 0.85 * degraded)))
                criterion = (transmission - 0.05) / 0.9
                if criterion >= 0.1 and onset is None:
                    onset = round(furnace, 1)
                if criterion >= 0.9 and clear is None:
                    clear = round(furnace, 1)
                if furnace >= next_point - 1e-9:
                    curve.append({"temperature_c": round(furnace, 2),
                                  "transmission": round(min(1.0, max(0.0, transmission + self.noise(0.002))), 4)})
                    next_point += 0.1
            self.cell.add_evolved(evolved)
            self.cell.to_waste(container_id, sample, contents=True, instrument=self.device_id,
                               time_s=self.jobs[job_id]["started_s"])
            container.well = Well(0.0, 0.0)
            out.append({"position": position, "container_id": container_id, "onset_c": onset, "melting_point_c": clear,
                        "melting_range_c": round(clear - onset, 1) if onset is not None and clear is not None else None,
                        "curve": curve})
        if error:
            return None
        return {"capillaries": out, "heating_rate_c_min": settings["heating_rate"]}


# ================================================================ CHEM-132 TA Instruments TGA 5500

TGA_SOURCE = ("TA Instruments Discovery TGA 5500 specifications (25-position autosampler, ambient + 5 to 1200 °C, "
              "controlled heating 0.1 to 500 °C/min); segment names after TRIOS (Equilibrate, Ramp, Isothermal)")
TGA_BUOYANCY = _register("ta_tga5500.buoyancy_ug_per_100c", value=2.0, unit="µg/100 °C", evidence="assumption",
                         source="synthetic apparent mass gain from purge-gas buoyancy without a blank-curve subtraction",
                         affects="基线漂移（诊断线索）")
TGA_NOISE = _register("ta_tga5500.balance_noise_ug", value=0.1, unit="µg", evidence="spec",
                      source="TGA 5500 weighing sensitivity < 0.1 µg (TA Instruments brochure)",
                      affects="质量读数噪声")
TGA_OVERHEAD = _register("ta_tga5500.per_sample_overhead_s", value=300.0, unit="s", evidence="assumption",
                         source="autosampler pick-up, tare and furnace closing per sample; furnace cooling adds "
                                "6 s per °C above 50 °C", affects="序列耗时")
TGA_STEP_THRESHOLD = _register("ta_tga5500.step_threshold_percent_c", value=0.0015, unit="%/°C", evidence="assumption",
                               source="derivative level that separates mass loss steps in the automatic analysis of this "
                                      "project (TRIOS step analysis needs user limits)", affects="自动台阶分析")
TGA_FLOW_LAG = _register("ta_tga5500.purge_lag_s_at_25ml_min", value=5.0, unit="s", evidence="assumption",
                         source="synthetic removal lag of evolved gas, inversely proportional to the sample purge flow",
                         affects="低吹扫流量下失重台阶略向高温移动")
TGA_LID_ACTUATION_S = _register("ta_tga5500.lid_actuation_s", value=2.0, unit="s", evidence="assumption",
                                source="synthetic TGA furnace seal lid open/close actuation time", affects="炉盖开关耗时")
TGA_MIN_PURGE_FLOW_ML_MIN = _register("ta_tga5500.min_purge_flow_ml_min", value=10.0, unit="mL/min", evidence="assumption",
                                      source="synthetic minimum N2 purge flow required to clear furnace oxygen",
                                      affects="低于阈值吹扫不净引发氧化失重与漂移")
TGA_UNPURGED_DRIFT_UG_PER_100C = _register("ta_tga5500.unpurged_drift_ug_per_100c", value=25.0, unit="µg/100 °C",
                                           evidence="assumption",
                                           source="synthetic apparent mass drift when TGA furnace lid is open or unpurged",
                                           affects="未关炉或未吹扫时的浮力漂移")
TGA_UNPURGED_NOISE_UG = _register("ta_tga5500.unpurged_noise_ug", value=1.5, unit="µg", evidence="assumption",
                                  source="synthetic balance convection noise when TGA furnace is open or unpurged",
                                  affects="未关炉或未吹扫时的天平噪声")


@dataclass(frozen=True)
class _TgaHookLoad:
    pan_id: str
    tray_position: int


@dataclass(frozen=True)
class _TgaPanTare:
    pan_id: str
    recorded_s: float
    empty_pan_mg: float


@dataclass
class _TgaInertBalance:
    # Fixture masses are properties of individual pans. Container.weighed_mg
    # belongs to the prior bench operation and is never a balance input.
    pan_masses_mg: dict[str, float]
    hook: _TgaHookLoad | None = None
    tare: _TgaPanTare | None = None


class ThermoGravimetric(Station):
    KEY = "ta_tga5500"
    DEFAULT_ID = "tga"
    CHEM_ID = "CHEM-132"
    LABEL = "TA Instruments TGA 5500 with autosampler"
    POSITIONS = tuple(range(1, 26))
    FORMATS = ("tga_pan",)
    CANCEL = True
    FIDELITY = {"note": "自动进样器 25 位，程序按 Equilibrate、Ramp、Isothermal 分段。失水、脱溶剂、分解与空气中残炭燃烧为一级 Arrhenius 合成动力学，浮力漂移为诊断用假设。",
                "source": "https://www.tainstruments.com/tga-5500/"}
    SEGMENT = {
        "type": _s("string", "segment type", enum=["ramp", "isothermal"], evidence="spec", source=TGA_SOURCE,
                   affects="程序段类型"),
        "rate": _s("number", "ramp heating rate", unit="°C/min", minimum=0.1, maximum=500.0, required=False,
                   default=10.0, evidence="spec", source=TGA_SOURCE, affects="升温越快台阶出现在越高温度"),
        "target": _s("number", "ramp target temperature", unit="°C", minimum=25.0, maximum=1200.0, required=False,
                     default=300.0, evidence="spec", source=TGA_SOURCE, affects="程序终温"),
        "duration": _s("number", "isothermal time", unit="min", minimum=0.0, maximum=1000.0, required=False,
                       default=0.0, evidence="assumption", source="interface range of this project",
                       affects="恒温失重"),
    }
    SETTINGS = {
        "equilibrate_temperature": _s("number", "Equilibrate at this temperature before the first segment", unit="°C",
                                      minimum=25.0, maximum=1200.0, default=30.0, evidence="spec", source=TGA_SOURCE,
                                      affects="起始温度"),
        "segments": _s("records", "method segments after equilibration", fields=SEGMENT, min_items=1, max_items=20,
                       default=[{"type": "ramp", "rate": 10.0, "target": 300.0, "duration": 0.0}], evidence="assumption",
                       source=TGA_SOURCE, affects="温度程序"),
        "pan_type": _s("string", "pan material", enum=["platinum", "ceramic", "aluminum"], default="platinum",
                       evidence="spec", source=TGA_SOURCE + " (aluminium pans limited to 600 °C)", affects="最高温度"),
        "purge_gas": _s("string", "sample purge gas", enum=["nitrogen", "air"], default="nitrogen", evidence="spec",
                        source=TGA_SOURCE + " (two purge gases with switching)", affects="空气中残炭燃烧"),
        "sample_purge_flow": _s("number", "sample purge flow", unit="mL/min", minimum=1.0, maximum=500.0, default=25.0,
                                evidence="assumption", source="Simulation gas-flow range (0 to 500 mL/min); "
                                "25 mL/min default of this project", affects="逸出气移除"),
        "sampling_interval": _s("number", "data sampling interval", unit="s", minimum=0.1, maximum=60.0, default=6.0,
                                evidence="spec", source="Simulation sampling interval",
                                affects="曲线点数"),
    }
    COMMANDS = {"run_sequence": {"arguments": {"positions": spec("positions", "autosampler positions in run order")},
                                 "description": "for each pan: load, tare, equilibrate, run the segments, record "
                                                "weight and temperature, unload the pan with its residue"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_cell_lid": {"arguments": {}, "allow_faulted": True,
                          "description": "open the TGA furnace lid (allowed when idle or faulted)"},
        "close_cell_lid": {"arguments": {}, "allow_faulted": True,
                           "description": "close the TGA furnace lid before purging/equilibrating (allowed when idle or faulted)"},
        "standby": {"arguments": {},
                    "description": "put TGA furnace into standby (re-equilibrate before next run)"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "equilibrate": {
            "arguments": {
                "temperature": _s("number", "target equilibration temperature", unit="°C", minimum=25.0, maximum=1200.0,
                                  default=30.0, required=False, evidence="spec", source=TGA_SOURCE, affects="炉膛平衡温度"),
                "duration_s": _s("number", "equilibration and purge duration", unit="s", minimum=10.0, maximum=3600.0,
                                 default=120.0, required=False, evidence="assumption", source=TGA_SOURCE, affects="排气平衡耗时"),
            },
            "description": "equilibrate the TGA furnace at temperature while purging with the configured purge_gas",
        },
    }
    RESULTS = {
        "samples": "one entry per pan",
        "samples[].position": "autosampler position",
        "samples[].container_id": "pan",
        "samples[].initial_mass_mg": "mass after taring and loading (mg)",
        "samples[].residue_percent": "weight % at the end of the method",
        "samples[].curve": "weight and temperature against time",
        "samples[].curve[].time_s": "time since the method start (s)",
        "samples[].curve[].temperature_c": "sample temperature (°C)",
        "samples[].curve[].weight_mg": "weight (mg), without buoyancy correction",
        "samples[].curve[].weight_percent": "weight relative to the initial mass (%)",
        "samples[].curve[].derivative_percent_c": "derivative weight, -d(weight %)/dT (%/°C; 0 while isothermal)",
        "samples[].steps": "automatic step analysis on the derivative weight",
        "samples[].steps[].onset_c": "temperature where the step's derivative first exceeds 10 % of its peak (°C)",
        "samples[].steps[].peak_c": "temperature of the derivative maximum (°C)",
        "samples[].steps[].end_c": "temperature where the step ends (°C)",
        "samples[].steps[].mass_loss_percent": "weight % lost in the step",
        "samples[].steps[].mass_loss_mg": "mass lost in the step (mg)",
        "purge_gas": "purge gas of the run",
    }
    MANUAL = {
        "purpose": "Mass loss on heating: free and sorbed water, solvent, decomposition and residue of solids.",
        "principle": "The balance weighs the pan while the furnace follows the temperature program. Each volatile "
                     "fraction leaves as a step; faster heating moves the steps to higher temperatures. Weights are "
                     "not buoyancy corrected, so an empty-pan blank shows a small apparent gain. In air, the char of "
                     "decomposition burns at high temperature; in nitrogen it remains as residue.",
        "operation": "Weigh 2 to 20 mg into pans, load them on the autosampler, set the method and run_sequence on "
                     "the positions. Pans return to the tray with the residue.",
        "preconditions": ["pans at every requested position", "aluminium pans only up to 600 °C",
                          "ramp targets increase (the furnace does not cool under control)"],
    }

    def _ambient_c(self):
        return float((self.cell.environment or {}).get("temperature_c", 22.0))

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._cell_lid_open = bool(self.official_ops)
        self._purged = False
        self._equilibrated = False
        self._standby = False
        self._furnace_temp_c = self._ambient_c()
        self._eq_sig = None

    def configure_inert_balance(self, pan_masses_mg):
        """Enable ambient fixture weighing with individually identified synthetic pans.

        TA's Discovery TGA Getting Started Guide, printed pages 13 and 59 to 60,
        distinguishes the sample hook, empty-pan tare, and return to the tray.
        This fixture gives an ideal mass difference at a simulated time. It
        establishes neither TRIOS access semantics nor metrological performance.
        """
        if not self.official_ops or self._balance() is not None:
            raise ValueError("TGA inert balance needs an unconfigured official_ops station")
        if not isinstance(pan_masses_mg, dict):
            raise ValueError("TGA inert balance pan_masses_mg must be a table")
        masses = {}
        for pan_id, mass in pan_masses_mg.items():
            pan = self.cell.containers.get(pan_id)
            if pan is None or pan.format != "tga_pan":
                raise ValueError(f"TGA inert balance fixture {pan_id!r} must be an existing tga_pan")
            if type(mass) not in (int, float) or not isfinite(mass) or mass <= 0:
                raise ValueError(f"TGA inert balance fixture {pan_id!r} needs a finite positive mass in mg")
            masses[pan_id] = float(mass)
        self._inert_balance = _TgaInertBalance(masses)

    def _balance(self):
        # Historical serialized stations lack the optional balance slot.
        return getattr(self, "_inert_balance", None)

    def _require_balance(self, *, can_unload=False):
        self.cell.sync()
        balance = self._balance()
        if balance is None:
            raise StationError("CommandRejected", "inert balance is disabled", "enable an inert fixture")
        if self.active is not None:
            raise StationError("DeviceBusy", "TGA has an active job", "wait for the job to end")
        if not can_unload and (self.state != "idle" or self._standby):
            raise StationError("CommandRejected", "TGA is unavailable for fixture weighing", "return to idle")
        return balance

    def accept(self, position, container):
        balance = self._balance()
        if balance is not None and balance.hook is not None and position == balance.hook.tray_position:
            raise StationError("PositionOccupied", f"TGA tray position {position} is reserved for the mounted pan",
                               "return the mounted pan first")
        super().accept(position, container)

    def mount_on_balance(self, position):
        balance = self._require_balance()
        if balance.hook is not None:
            raise StationError("PositionOccupied", "TGA sample hook holds a pan", "return the mounted pan first")
        pan = self.container(position)
        self.cell._touch(pan.id)
        del self.tray[position]
        pan.location = (self.device_id, "balance_hook")
        balance.hook = _TgaHookLoad(pan.id, position)
        if balance.tare is not None and balance.tare.pan_id != pan.id:
            balance.tare = None
        return pan.id

    def return_from_balance(self):
        balance = self._require_balance(can_unload=True)
        hook = balance.hook
        if hook is None:
            raise StationError("CarrierMissing", "TGA sample hook is empty", "mount a pan first")
        pan = self.cell.containers[hook.pan_id]
        self.cell._touch(pan.id)
        self.tray[hook.tray_position] = pan.id
        pan.location = (self.device_id, hook.tray_position)
        balance.hook = None
        return pan.id

    def _balance_load(self, balance):
        if balance.hook is None:
            return None
        pan = self.cell.containers[balance.hook.pan_id]
        if pan.id not in balance.pan_masses_mg or pan.location != (self.device_id, "balance_hook"):
            return None
        well = pan.well
        # Only the dry, nonreacting-at-ambient fixture residue is certified here.
        amounts = sample_state.amounts(well)
        if well.volume_ul or amounts.keys() - {CHAR}:
            return None
        mass = amounts.get(CHAR, 0.0)
        return mass if isfinite(mass) and mass >= 0 else None

    def tare_balance(self):
        balance = self._require_balance()
        if self._balance_load(balance) != 0.0:
            raise StationError("CommandRejected", "TGA tare needs the certified empty pan on the sample hook",
                               "mount the empty fixture pan")
        pan_id = balance.hook.pan_id
        balance.tare = _TgaPanTare(pan_id, self.cell.time_s, balance.pan_masses_mg[pan_id])

    def balance_observation(self):
        """Return a simulator-side observation. An invalid or absent weight is unknown."""
        balance = self._balance()
        if balance is None:
            return None
        hook, tare = balance.hook, balance.tare
        state, weight = "unavailable", None
        if self.state == "idle" and self.active is None and not self._standby:
            if hook is None:
                state = "empty_hook"
            elif tare is None or tare.pan_id != hook.pan_id:
                state = "untared"
            else:
                load = self._balance_load(balance)
                if load is not None:
                    state = "valid"
                    # Group the fixture offset separately to preserve the standard mass.
                    weight = load + (balance.pan_masses_mg[hook.pan_id] - tare.empty_pan_mg)
        return {"status": state, "pan_id": None if hook is None else hook.pan_id,
                "weight_mg": weight, "observed_s": self.cell.time_s,
                "tare": None if tare is None else asdict(tare)}

    def hidden(self):
        state = super().hidden()
        balance = self._balance()
        if balance is not None:
            state["inert_balance"] = self.balance_observation()
        return state

    def on_start(self, job_id, plan):
        balance = self._balance()
        if balance is not None and plan.get("verb") != "equilibrate":
            # This scan model has no manual-hook observations at any phase.
            balance.tare = None

    def _end(self, job_id, status, error):
        super()._end(job_id, status, error)
        balance = self._balance()
        if balance is not None and status in ("cancelled", "failed"):
            balance.tare = None

    def _idle_telemetry(self):
        """Return apparent tared balance and dual purge-gas readbacks independent of hidden pan mass."""
        if self.state == "faulted":
            return {"weight_mg": None, "sample_purge_flow_ml_min": None, "balance_purge_flow_ml_min": None}
        if self._standby:
            return {"weight_mg": None, "sample_purge_flow_ml_min": 0.0, "balance_purge_flow_ml_min": 0.0}
        now_s = round(self.cell.time_s, 6)
        sample_setpoint = max(0.0, float(self.resolve_settings({})["sample_purge_flow"]))
        key = (
            f"{self.device_id}|tga_idle|{now_s}|{int(self._cell_lid_open)}|{int(self._purged)}|"
            f"{int(self._equilibrated)}|{round(self._furnace_temp_c, 2)}|{round(sample_setpoint, 3)}"
        )
        rng = Random(int.from_bytes(sha256(key.encode("utf-8")).digest()[:8], "big"))
        balance_flow = round(max(0.0, 10.0 + rng.gauss(0.0, 0.05)), 2)
        if self._cell_lid_open:
            weight_mg = round(rng.gauss(0.0, TGA_UNPURGED_NOISE_UG / 1000.0), 4)
            return {
                "weight_mg": weight_mg,
                "sample_purge_flow_ml_min": 0.0,
                "balance_purge_flow_ml_min": balance_flow,
            }
        sample_flow = 0.0 if sample_setpoint <= 0.0 else round(max(0.0, sample_setpoint + rng.gauss(0.0, 0.1)), 2)
        drift_ug = TGA_BUOYANCY if self._purged else TGA_UNPURGED_DRIFT_UG_PER_100C
        buoyancy_mg = ((self._furnace_temp_c - self._ambient_c()) / 100.0) * (drift_ug / 1000.0)
        noise_mg = (TGA_NOISE if (self._purged and self._equilibrated) else TGA_UNPURGED_NOISE_UG) / 1000.0
        weight_mg = round(buoyancy_mg + rng.gauss(0.0, noise_mg), 4)
        return {
            "weight_mg": weight_mg,
            "sample_purge_flow_ml_min": sample_flow,
            "balance_purge_flow_ml_min": balance_flow,
        }

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"cell_lid_open": self._cell_lid_open, "purged": self._purged, "equilibrated": self._equilibrated,
                "standby": self._standby, "furnace_temperature_c": round(self._furnace_temp_c, 2),
                **self._idle_telemetry()}

    def set_parameters(self, given):
        out = super().set_parameters(given)
        if self.official_ops and self._eq_sig is not None:
            cur = self.resolve_settings({})
            if (cur["purge_gas"], cur["sample_purge_flow"]) != self._eq_sig:
                self._purged = False
                self._equilibrated = False
                self._eq_sig = None
        return out

    def run_immediate(self, verb, args):
        if verb == "open_cell_lid":
            self.cell.advance_to(self.cell.time_s + TGA_LID_ACTUATION_S)
            self._cell_lid_open = True
            self._purged = False
            self._equilibrated = False
            self._eq_sig = None
            return {"cell_lid_open": True, **self.extra_state()}
        if verb == "close_cell_lid":
            self.cell.advance_to(self.cell.time_s + TGA_LID_ACTUATION_S)
            self._cell_lid_open = False
            return {"cell_lid_open": False, **self.extra_state()}
        if verb == "standby":
            self._standby = True
            self._purged = False
            self._equilibrated = False
            self._eq_sig = None
            self._furnace_temp_c = self._ambient_c()
            balance = self._balance()
            if balance is not None:
                balance.tare = None
            return {"standby": True, "equilibrated": False}
        raise AssertionError(verb)

    def check_settings(self, settings):
        current = settings["equilibrate_temperature"]
        for index, segment in enumerate(settings["segments"]):
            if segment["type"] == "ramp":
                if segment["target"] <= current:
                    raise dc.ValidationError(f"segments[{index}].target", "ramp targets must increase",
                                             f"use a target above {current} °C")
                current = segment["target"]
        if settings["pan_type"] == "aluminum" and current > 600:
            raise dc.ValidationError("segments", "aluminium pans are limited to 600 °C",
                                     "lower the final target or use a platinum or ceramic pan")
        if self._program_s(settings) / settings["sampling_interval"] > 20000:
            raise dc.ValidationError("sampling_interval", "the method would record more than 20000 points",
                                     "use a longer sampling_interval")

    @staticmethod
    def _program_s(settings):
        current, total = settings["equilibrate_temperature"], 0.0
        for segment in settings["segments"]:
            if segment["type"] == "ramp":
                total += (segment["target"] - current) / segment["rate"] * 60.0
                current = segment["target"]
            else:
                total += segment["duration"] * 60.0
        return total

    def plan(self, verb, args, settings):
        if verb == "equilibrate":
            if self._cell_lid_open:
                raise StationError("CellLidOpen", f"{self.device_id} furnace lid is open; close before equilibrating",
                                   "call close_cell_lid first", official=True)
            return {"verb": "equilibrate", "containers": [], "duration_s": float(args["duration_s"]),
                    "start_c": self._furnace_temp_c, "target_c": float(args["temperature"]),
                    "purge_gas": settings["purge_gas"], "purge_flow": settings["sample_purge_flow"]}
        if self.official_ops and self._standby:
            raise StationError("DeviceInStandby", f"{self.device_id} is in standby", "call equilibrate before running",
                               official=True)
        balance = self._balance()
        if balance is not None and balance.hook is not None:
            raise StationError("PositionOccupied", "TGA sample hook holds a fixture pan",
                               "return the mounted pan before the autosampler runs")
        containers = [self.container(position).id for position in args["positions"]]
        for position, container_id in zip(args["positions"], containers, strict=True):
            if solid_mass_mg(self.cell.containers[container_id].well) <= 0:
                raise StationError("InsufficientSample", f"pan at {position} is empty", "load a sample or remove the pan")
        program = self._program_s(settings)
        peak = max([settings["equilibrate_temperature"]] + [s["target"] for s in settings["segments"] if s["type"] == "ramp"])
        per_sample = program + TGA_OVERHEAD + 6.0 * max(0.0, peak - 50.0)
        return {"containers": containers, "positions": list(args["positions"]), "duration_s": per_sample * len(containers),
                "per_sample_s": per_sample, "program_s": program}

    def _profile(self, settings):
        """[(start_s, end_s, start_c, rate_c_s)] pieces of the program."""
        pieces, t, current = [], 0.0, settings["equilibrate_temperature"]
        for segment in settings["segments"]:
            if segment["type"] == "ramp":
                duration = (segment["target"] - current) / segment["rate"] * 60.0
                pieces.append((t, t + duration, current, segment["rate"] / 60.0))
                current = segment["target"]
            else:
                duration = segment["duration"] * 60.0
                pieces.append((t, t + duration, current, 0.0))
            t += duration
        return pieces

    def _run(self, container, settings, run_s):
        well = container.well
        initial = solid_mass_mg(well)
        lag = TGA_FLOW_LAG * 25.0 / settings["sample_purge_flow"]
        trap = self.official_ops and (self._cell_lid_open or not self._equilibrated
                                      or (settings["purge_gas"] == "nitrogen" and not self._purged))
        oxidising = settings["purge_gas"] == "air" or trap
        buoyancy_ug = TGA_BUOYANCY + (TGA_UNPURGED_DRIFT_UG_PER_100C if trap else 0.0)
        noise_ug = TGA_UNPURGED_NOISE_UG if trap else TGA_NOISE
        sample, evolved = well, {}
        points, next_sample = [], 0.0
        t0 = settings["equilibrate_temperature"]
        for start, end, start_c, rate in self._profile(settings):
            t = start
            while t < min(end, run_s) - 1e-9:
                h = min(end, run_s) - t
                h = min(h, 5.0 if rate == 0 else min(5.0, 0.1 / rate))
                mid_c = start_c + rate * (t + h / 2 - start)
                sample, more = heat_step(sample, h, mid_c, oxidising=oxidising, flow_lag_s=lag)
                for key, value in more.items():
                    evolved[key] = evolved.get(key, 0.0) + value
                t += h
                if t >= next_sample - 1e-9:
                    temperature = start_c + rate * (t - start)
                    weight = solid_mass_mg(sample) + buoyancy_ug * (temperature - t0) / 100.0 / 1000.0
                    points.append([t, temperature, weight + self.noise(noise_ug / 1000.0), rate])
                    next_sample += settings["sampling_interval"]
        curve = []
        for index, (t, temperature, weight, rate) in enumerate(points):
            derivative = 0.0
            if rate > 0 and 0 < index < len(points) - 1:
                dw = (points[index + 1][2] - points[index - 1][2]) / initial * 100.0
                dtemp = points[index + 1][1] - points[index - 1][1]
                derivative = -dw / dtemp if dtemp > 0 else 0.0
            curve.append({"time_s": round(t, 2), "temperature_c": round(temperature, 2), "weight_mg": round(weight, 5),
                          "weight_percent": round(weight / initial * 100.0, 4),
                          "derivative_percent_c": round(derivative, 5)})
        return sample, evolved, curve, initial

    @staticmethod
    def steps(curve, initial):
        """Steps between the minima of the smoothed derivative; peaks below the threshold are no steps."""
        if len(curve) < 5:
            return []
        smooth = []
        for index in range(len(curve)):
            window = curve[max(0, index - 2): index + 3]
            smooth.append(sum(point["derivative_percent_c"] for point in window) / len(window))
        peaks = [i for i in range(1, len(smooth) - 1)
                 if smooth[i] > TGA_STEP_THRESHOLD and smooth[i] >= smooth[i - 1] and smooth[i] > smooth[i + 1]]
        merged = []
        for peak in peaks:
            if merged:
                low = min(smooth[merged[-1]: peak + 1])
                if low > 0.5 * min(smooth[merged[-1]], smooth[peak]):
                    merged[-1] = max(merged[-1], peak, key=lambda i: smooth[i])
                    continue
            merged.append(peak)
        bounds = [0]
        for left, right in zip(merged, merged[1:]):
            bounds.append(min(range(left, right + 1), key=lambda i: smooth[i]))
        bounds.append(len(curve) - 1)
        out = []
        for peak, start_i, end_i in zip(merged, bounds, bounds[1:]):
            onset = next(i for i in range(start_i, peak + 1) if smooth[i] >= 0.1 * smooth[peak])
            loss = curve[start_i]["weight_percent"] - curve[end_i]["weight_percent"]
            if start_i == 0:
                loss = 100.0 - curve[end_i]["weight_percent"]
            if loss >= 0.05:
                out.append({"onset_c": curve[onset]["temperature_c"], "peak_c": curve[peak]["temperature_c"],
                            "end_c": curve[end_i]["temperature_c"], "mass_loss_percent": round(loss, 3),
                            "mass_loss_mg": round(loss / 100.0 * initial, 4)})
        return out

    def finish(self, job_id, elapsed_s, error):
        settings = self.jobs[job_id]["parameters"]["settings"]
        plan = self._hidden[job_id]["plan"]
        if plan.get("verb") == "equilibrate":
            duration = max(plan["duration_s"], 1e-9)
            frac = min(1.0, max(0.0, elapsed_s / duration))
            if elapsed_s > 1e-9:
                self._standby = False
                self._furnace_temp_c = plan["start_c"] + (plan["target_c"] - plan["start_c"]) * frac
            completed = not error and elapsed_s >= duration - 1e-9 and not self._cell_lid_open
            if completed:
                self._purged = plan["purge_gas"] != "air" and plan["purge_flow"] >= TGA_MIN_PURGE_FLOW_ML_MIN
                self._equilibrated = True
                self._eq_sig = (plan["purge_gas"], plan["purge_flow"])
            if error:
                return None
            return {"furnace_temperature_c": round(self._furnace_temp_c, 2), "purged": self._purged,
                    "equilibrated": self._equilibrated, "standby": self._standby}
        samples = []
        for index, (position, container_id) in enumerate(zip(plan["positions"], plan["containers"], strict=True)):
            run_s = min(plan["program_s"], elapsed_s - index * plan["per_sample_s"])
            if run_s <= 0:
                break
            container = self.cell.containers[container_id]
            sample, evolved, curve, initial = self._run(container, settings, run_s)
            container.well = sample
            self.cell.add_evolved(evolved)
            samples.append({"position": position, "container_id": container_id, "initial_mass_mg": round(initial, 4),
                            "residue_percent": curve[-1]["weight_percent"] if curve else 100.0,
                            "curve": curve, "steps": self.steps(curve, initial)})
        if error:
            return None
        return {"samples": samples, "purge_gas": settings["purge_gas"]}
