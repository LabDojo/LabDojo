"""Batch 4 physchem stations: SMS DVS Resolution and Rigaku MiniFlex600 powder XRD."""

from math import exp, isfinite, radians, sin, sqrt, tan
from random import Random

from labdojo.simulator import device_commands as dc
from labdojo.simulator.physchem.constants import (
    AMORPHOUS, CHAR, DEGRADANT, EXCIPIENT, FORM_I, FORM_II, IMPURITY,
    SOLIDS, StationError, WATER, _material, _register,
)
from labdojo.simulator.physchem.thermodynamics import (
    climate_step, equilibrium_water, solid_mass_mg, sorption_tau_s,
)
from labdojo.simulator.physchem.runtime import Station, _s, spec


# ================================================================ CHEM-123 Surface Measurement Systems DVS Resolution

DVS_SOURCE = ("Surface Measurement Systems DVS Resolution e-brochure, technical specifications (RH 0 to 98 %); "
              "simulation method ranges: "
              "temperature 5 to 60 °C, 1 to 100 steps, 1 to 100 cycles, dwell 0.1 s to 24 h, dm/dt window, "
              "sample interval 0.1 to 60 s")
DVS_CLASSES = ((0.2, "non-hygroscopic"), (2.0, "slightly hygroscopic"), (15.0, "hygroscopic"), (float("inf"), "very hygroscopic"))
_register("sms_dvs.hygroscopicity_classes", value=tuple((limit if isfinite(limit) else "inf", name)
                                                       for limit, name in DVS_CLASSES), unit="% mass gain",
          evidence="spec", source="European Pharmacopoeia 5.11 hygroscopicity classes (mass gain at 25 °C and 80 %RH); "
                                  "the DVS reading uses the gain over the dry mass (Murikipudi et al., AAPS "
                                  "PharmSciTech 14 (2013) 62-70)", affects="吸湿性分级")
DVS_NOISE = _register("sms_dvs.balance_noise_ug", value=0.1, unit="µg", evidence="assumption",
                      source="synthetic balance noise of the low-mass configuration", affects="质量读数噪声")
DVS_RH_OFFSET = _register("sms_dvs.rh_offset", range=(-0.5, 0.5), unit="%RH", evidence="assumption",
                          source="per-instrument humidity offset within the brochure accuracy, drawn per device",
                          affects="实际湿度与目标的偏差")
DVS_TARE_DURATION_S = _register("sms_dvs.tare_duration_s", value=15.0, unit="s", evidence="assumption",
                                source="synthetic microbalance empty/sample pan tare stabilization time",
                                affects="天平去皮归零耗时")
DVS_DRY_PURGE_DURATION_S = _register("sms_dvs.dry_purge_duration_s", value=600.0, unit="s", evidence="assumption",
                                     source="synthetic pre-run dry nitrogen purge duration to clear chamber and surface moisture",
                                     affects="腔体与样品预干燥吹扫耗时")
DVS_UNTARED_OFFSET_MG = _register("sms_dvs.untared_offset_mg", value=1.25, unit="mg", evidence="assumption",
                                  source="synthetic microbalance zero offset present before tare_pan",
                                  affects="未去皮时的天平质量正向偏置及吸收率稀释误差")
DVS_UNPURGED_CHAMBER_WATER_MG = _register("sms_dvs.unpurged_chamber_water_mg", value=0.45, unit="mg", evidence="assumption",
                                          source="synthetic initial pre-adsorbed chamber/pan moisture baseline when dry_purge is omitted",
                                          affects="未预吹扫时的初始残余水分正偏差与吸湿率失真")
DVS_RESIDUAL_DECAY_TAU_S = _register("sms_dvs.residual_decay_tau_s", value=1800.0, unit="s", evidence="assumption",
                                     source="synthetic desorption time constant of unpurged residual moisture during dry carrier flow",
                                     affects="未预吹扫残余水分在运行阶段的衰减速度")


class VapourSorption(Station):
    KEY = "sms_dvs"
    DEFAULT_ID = "dvs"
    CHEM_ID = "CHEM-123"
    LABEL = "Surface Measurement Systems DVS Resolution"
    POSITIONS = (1,)
    FORMATS = ("dvs_pan",)
    CANCEL = True
    FIDELITY = {"note": "单样品盘按湿度台阶运行，dm/dt 判据结束每步。平衡量来自合成 GAB 等温线，吸附和解吸同一条线（未建模滞后），动力学为一级。",
                "source": "https://surfacemeasurementsystems.com/wp-content/uploads/2022/10/DVS-Resolution-ebrochure.pdf"}
    SETTINGS = {
        "temperature": _s("number", "sample chamber temperature", unit="°C", minimum=5.0, maximum=60.0, default=25.0,
                          evidence="spec", source=DVS_SOURCE, affects="测量温度（等温线按 25 °C 近似）"),
        "rh_steps": _s("number_list", "target relative humidity of each stage, in order", unit="%RH", minimum=0.0,
                       maximum=98.0, min_items=1, max_items=100,
                       default=[0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 80.0, 70.0, 60.0, 50.0, 40.0,
                                30.0, 20.0, 10.0, 0.0], evidence="spec", source=DVS_SOURCE, affects="等温线湿度点"),
        "cycles": _s("integer", "repeats of the stage sequence", minimum=1, maximum=100, default=1, evidence="spec",
                     source=DVS_SOURCE, affects="循环次数"),
        "dm_dt": _s("number", "equilibrium criterion: stage ends when |dm/dt| stays below this", unit="%/min",
                    minimum=0.0001, maximum=1.0, default=0.002, evidence="assumption",
                    source="dm/dt criterion of DVS methods; 0.002 %/min is a common choice; range of this project",
                    affects="判据越松越早结束，未平衡导致等温线偏低"),
        "dm_dt_window": _s("number", "window over which dm/dt is calculated", unit="min", minimum=0.1, maximum=60.0,
                           default=5.0, evidence="spec", source=DVS_SOURCE, affects="判据计算"),
        "min_stage_time": _s("number", "minimum time per stage", unit="min", minimum=0.0, maximum=1440.0, default=10.0,
                             evidence="spec", source=DVS_SOURCE, affects="每步最短时间"),
        "max_stage_time": _s("number", "maximum time per stage", unit="min", minimum=1.0, maximum=1440.0,
                             default=360.0, evidence="spec", source=DVS_SOURCE, affects="每步最长时间"),
        "data_interval": _s("number", "data saving interval", unit="s", minimum=1.0, maximum=60.0, default=60.0,
                            evidence="spec", source=DVS_SOURCE, affects="记录点数"),
    }
    COMMANDS = {"start_method": {"arguments": {}, "description": "run the humidity stages on the loaded sample pan, "
                                               "ending each stage on the dm/dt criterion or the maximum stage time"}}
    OFFICIAL_OPS_COMMANDS = {
        "tare_pan": {
            "arguments": {},
            "description": "zero/tare the DVS microbalance pan offset before sorption measurement",
        },
        "dry_purge": {
            "arguments": {
                "duration_s": _s("number", "pre-run dry gas purge duration", unit="s", minimum=30.0,
                                 maximum=7200.0, default=DVS_DRY_PURGE_DURATION_S, required=False,
                                 evidence="assumption", source=DVS_SOURCE + "; synthetic dry nitrogen pre-purge",
                                 affects="腔体及表面残余吸附水清除程度"),
            },
            "description": "purge the DVS chamber and pan with dry nitrogen (0 %RH) to remove residual moisture",
        },
    }
    RESULTS = {
        "reference_mass_mg": "mass at the method start (mg), the dm/dt reference",
        "dry_mass_mg": "mass at the end of the first 0 %RH stage (mg; null without one)",
        "stages": "one entry per stage",
        "stages[].cycle": "cycle number",
        "stages[].stage": "stage number within the cycle",
        "stages[].target_rh": "target humidity (%RH)",
        "stages[].measured_rh": "measured humidity (%RH)",
        "stages[].duration_min": "stage time (min)",
        "stages[].mass_mg": "mass at the end of the stage (mg)",
        "stages[].change_dry_percent": "mass change over the dry mass (%; null without a dry stage)",
        "stages[].change_reference_percent": "mass change over the reference mass (%)",
        "stages[].dm_dt_percent_min": "dm/dt over the last window (%/min)",
        "stages[].equilibrated": "true if the dm/dt criterion ended the stage, false at the maximum stage time",
        "isotherm": "end-of-stage points by branch",
        "isotherm[].branch": "sorption (humidity rising) or desorption (falling)",
        "isotherm[].target_rh": "target humidity (%RH)",
        "isotherm[].change_percent": "change over the dry mass, else over the reference mass (%)",
        "kinetics": "mass against time",
        "kinetics[].time_min": "time since the method start (min)",
        "kinetics[].target_rh": "target humidity (%RH)",
        "kinetics[].mass_mg": "mass (mg)",
        "hygroscopicity": "classification from the 80 %RH sorption point at 25 °C (null without one)",
        "hygroscopicity.class": "non-hygroscopic, slightly hygroscopic, hygroscopic or very hygroscopic",
        "hygroscopicity.uptake_percent": "mass gain at 80 %RH over the dry (else reference) mass (%)",
    }
    MANUAL = {
        "purpose": "Water sorption and desorption isotherms and hygroscopicity of a solid sample.",
        "principle": "A microbalance weighs the sample while dry gas and saturated vapour are mixed to the target "
                     "humidity. Each stage lasts until the mass change rate over the window falls below dm/dt "
                     "(after the minimum stage time) or until the maximum stage time. A loose criterion ends stages "
                     "before equilibrium. A first 0 %RH stage gives the dry mass. The 80 %RH sorption point at 25 °C "
                     "gives the Ph. Eur. hygroscopicity class.",
        "operation": "Load 5 to 50 mg on the sample pan, set the stages and criteria and start_method. The sample "
                     "stays on the pan at the humidity of the last stage.",
        "preconditions": ["a sample on the pan", "max_stage_time at least min_stage_time"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self.rh_offset = Random(f"{cell.seed}:{device_id}:rh").uniform(*DVS_RH_OFFSET)
        self._pan_tared = False
        self._chamber_purged = False
        self._balance_offset_mg = DVS_UNTARED_OFFSET_MG if self.official_ops else 0.0
        self._chamber_residual_water_mg = DVS_UNPURGED_CHAMBER_WATER_MG if self.official_ops else 0.0

    def can_cancel(self):
        return bool(self.CANCEL or self.official_ops)

    def hidden(self):
        return super().hidden() | {"rh_offset": self.rh_offset}

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "pan_tared": self._pan_tared,
            "balance_offset_mg": round(self._balance_offset_mg, 4),
            "chamber_purged": self._chamber_purged,
            "residual_moisture_mg": round(self._chamber_residual_water_mg, 4),
        }

    def accept(self, position, container):
        super().accept(position, container)
        if self.official_ops:
            self._chamber_purged = False
            self._chamber_residual_water_mg = DVS_UNPURGED_CHAMBER_WATER_MG

    def release(self, position):
        out = super().release(position)
        if self.official_ops:
            self._pan_tared = False
            self._balance_offset_mg = DVS_UNTARED_OFFSET_MG
            self._chamber_purged = False
            self._chamber_residual_water_mg = DVS_UNPURGED_CHAMBER_WATER_MG
        return out

    def check_settings(self, settings):
        if settings["max_stage_time"] < settings["min_stage_time"]:
            raise dc.ValidationError("max_stage_time", "max_stage_time is below min_stage_time",
                                     "raise max_stage_time")

    def plan(self, verb, args, settings):
        if verb == "tare_pan":
            return {"verb": "tare_pan", "containers": [], "duration_s": DVS_TARE_DURATION_S}
        if verb == "dry_purge":
            return {"verb": "dry_purge", "containers": [], "duration_s": float(args["duration_s"]),
                    "initial_residual": self._chamber_residual_water_mg}
        container = self.container(1)
        if solid_mass_mg(container.well) <= 0:
            raise StationError("InsufficientSample", "the sample pan is empty", "load a sample")
        stages = self._simulate(container.well, settings)
        return {"containers": [container.id], "duration_s": sum(stage["duration_s"] for stage in stages),
                "stages": stages}

    def _simulate(self, well, settings):
        stages, sample = [], well
        reference = solid_mass_mg(well)
        interval = settings["data_interval"]
        window = settings["dm_dt_window"] * 60.0
        criterion = settings["dm_dt"]
        temperature = settings["temperature"]
        previous = None
        for cycle in range(1, settings["cycles"] + 1):
            for index, target in enumerate(settings["rh_steps"], 1):
                rh = max(0.0, min(98.0, target + self.rh_offset)) / 100.0
                target_water = equilibrium_water(sample, rh)
                tau = sorption_tau_s(sample)
                start_water = sample.amount(WATER)
                dry = solid_mass_mg(sample) - start_water

                def mass(t):
                    return dry + target_water + (start_water - target_water) * exp(-t / tau)

                t, equilibrated, slope = 0.0, False, None
                points = []
                while True:
                    t += interval
                    points.append(t)
                    if t >= window:
                        slope = (mass(t) - mass(t - window)) / (window / 60.0) / reference * 100.0
                        if t >= settings["min_stage_time"] * 60.0 and abs(slope) < criterion:
                            equilibrated = True
                            break
                    if t >= settings["max_stage_time"] * 60.0:
                        break
                branch = "desorption" if previous is not None and target < previous else "sorption"
                previous = target
                stages.append({"cycle": cycle, "stage": index, "target_rh": target, "rh": rh * 100.0,
                               "duration_s": t, "equilibrated": equilibrated, "slope": slope, "branch": branch,
                               "points": points, "mass": mass, "temperature": temperature})
                sample = climate_step(sample, t, temperature, rh, True)
        return stages

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        if plan.get("verb") == "tare_pan":
            completed = not error and elapsed_s >= plan["duration_s"] - 1e-9
            if completed:
                self._pan_tared = True
                self._balance_offset_mg = 0.0
            if error:
                return None
            return {"pan_tared": self._pan_tared, "balance_offset_mg": round(self._balance_offset_mg, 4)}
        if plan.get("verb") == "dry_purge":
            if elapsed_s > 1e-9:
                drop = DVS_UNPURGED_CHAMBER_WATER_MG * (elapsed_s / DVS_DRY_PURGE_DURATION_S)
                self._chamber_residual_water_mg = max(0.0, plan["initial_residual"] - drop)
            self._chamber_purged = self._chamber_residual_water_mg <= 1e-6
            if error:
                return None
            return {"chamber_purged": self._chamber_purged,
                    "residual_moisture_mg": round(self._chamber_residual_water_mg, 4)}
        offset_mg = self._balance_offset_mg if (self.official_ops and not self._pan_tared) else 0.0
        residual0_mg = self._chamber_residual_water_mg if (self.official_ops and not self._chamber_purged) else 0.0

        def _baseline(total_s):
            return offset_mg + (residual0_mg * exp(-total_s / DVS_RESIDUAL_DECAY_TAU_S) if residual0_mg else 0.0)

        container = self.cell.containers[plan["containers"][0]]
        sample = container.well
        reference = solid_mass_mg(sample) + _baseline(0.0)
        before = sample.amount(WATER)
        used, stages, kinetics, dry_mass = 0.0, [], [], None
        for stage in plan["stages"]:
            run = min(stage["duration_s"], elapsed_s - used)
            if run <= 0:
                break
            for t in stage["points"]:
                if t <= run + 1e-9:
                    kinetics.append({"time_min": round((used + t) / 60.0, 3), "target_rh": stage["target_rh"],
                                     "mass_mg": round(stage["mass"](t) + _baseline(used + t) + self.noise(DVS_NOISE / 1000.0), 6)})
            sample = climate_step(sample, run, stage["temperature"], stage["rh"] / 100.0, True)
            used += run
            mass = solid_mass_mg(sample) + _baseline(used)
            if dry_mass is None and stage["target_rh"] == 0.0 and stage["cycle"] == 1:
                dry_mass = mass
            stages.append({"cycle": stage["cycle"], "stage": stage["stage"], "target_rh": stage["target_rh"],
                           "measured_rh": round(stage["rh"] + self.noise(0.05), 2), "duration_min": round(run / 60.0, 3),
                           "mass_mg": round(mass + self.noise(DVS_NOISE / 1000.0), 6),
                           "dm_dt_percent_min": None if stage["slope"] is None else round(stage["slope"], 6),
                           "equilibrated": stage["equilibrated"] and run >= stage["duration_s"] - 1e-9,
                           "branch": stage["branch"]})
        self.cell.ledger["vapour_exchange_mg"] += sample.amount(WATER) - before
        container.well = sample
        if error:
            return None
        base = dry_mass if dry_mass is not None else reference
        isotherm, hygroscopicity = [], None
        for stage in stages:
            stage["change_reference_percent"] = round((stage["mass_mg"] - reference) / reference * 100.0, 4)
            stage["change_dry_percent"] = (round((stage["mass_mg"] - dry_mass) / dry_mass * 100.0, 4)
                                           if dry_mass is not None else None)
            change = (stage["mass_mg"] - base) / base * 100.0
            isotherm.append({"branch": stage.pop("branch"), "target_rh": stage["target_rh"], "change_percent": round(change, 4)})
        temperature = self.jobs[job_id]["parameters"]["settings"]["temperature"]
        eighty = [point for point in isotherm if point["branch"] == "sorption" and abs(point["target_rh"] - 80.0) <= 1.0]
        if eighty and abs(temperature - 25.0) <= 1.0:
            uptake = eighty[0]["change_percent"]
            hygroscopicity = {"class": next(name for limit, name in DVS_CLASSES if uptake < limit),
                              "uptake_percent": uptake}
        return {"reference_mass_mg": round(reference, 6), "dry_mass_mg": None if dry_mass is None else round(dry_mass, 6),
                "stages": stages, "isotherm": isotherm, "kinetics": kinetics, "hygroscopicity": hygroscopicity}


# ================================================================ CHEM-160 Rigaku MiniFlex600 with sample changer

XRD_SOURCE = ("Rigaku MiniFlex600 specifications (600 W Cu tube, 40 kV / 15 mA, 2θ -3 to 145°, scan speed 0.01 to "
              "100 °/min); 8-position sample changer ASC-8")
XRD_PEAKS = {
    FORM_I: ((7.8, 35), (12.4, 20), (15.6, 100), (17.9, 45), (20.3, 60), (22.6, 30), (25.1, 80), (27.4, 25), (31.2, 15)),
    FORM_II: ((6.5, 60), (10.9, 100), (13.2, 40), (18.7, 70), (21.5, 55), (24.0, 35), (26.8, 45), (29.9, 20)),
    IMPURITY: ((9.3, 100), (19.8, 60)),
}
for _name, _peaks in XRD_PEAKS.items():
    _material(f"{_name}.xrd_peaks", tuple(_peaks), "°2θ, relative %", "粉末衍射峰位与相对强度（Cu Kα）")
XRD_SCALE = _register("rigaku_xrd.intensity_scale", value={"peak_cps": 2000.0, "halo_cps": 300.0, "background_cps": 30.0},
                      unit="counts/s at 600 W", evidence="assumption",
                      source="synthetic count rates at 40 kV / 15 mA for a full holder", affects="衍射强度与计数统计")
XRD_ORIENTATION = _register("rigaku_xrd.orientation_sd", value={"spin": 0.08, "static": 0.35}, unit="ln intensity",
                            evidence="assumption", source="synthetic preferred orientation and particle statistics "
                                                          "scatter of relative intensities, smaller with spinning",
                            affects="峰强随机偏差（不旋转时大）")
WAVELENGTH_A = _register("rigaku_xrd.wavelength_a", value=1.5406, unit="Å", evidence="spec",
                         source="Cu Kα1 wavelength (International Tables for Crystallography, Vol. C)",
                         affects="布拉格方程换算 d 值")
XRD_STANDBY_POWER = _register("rigaku_xrd.standby_tube_power", value={"voltage_kv": 20.0, "current_ma": 2.0},
                              unit="kV, mA", evidence="spec",
                              source="Rigaku MiniFlex600 / SmartLab Studio II standard operating procedure: safe standby "
                                     "and initial cold tube power 20 kV / 2 mA",
                              affects="冷机初始状态与待机功率")
XRD_WARMUP_DURATION_S = _register("rigaku_xrd.warmup_duration_s", value=450.0, unit="s", evidence="assumption",
                                  source="Rigaku MiniFlex600 X-ray tube conditioning routine: synthetic 450 s (7.5 min) fixed warmup duration assumed in simulator (manufacturer routines vary by idle history)",
                                  affects="光管老练预热耗时")
XRD_STEP_OVERHEAD_S = _register("rigaku_xrd.step_mode_overhead_s", value=0.05, unit="s/step", evidence="assumption",
                                source="synthetic goniometer stop-and-settle overhead per angle step in step scan mode",
                                affects="步进扫描模式额外耗时")
XRD_SLIT_RESOLUTION = _register("rigaku_xrd.slit_resolution_factor",
                                value={"ds_ref_deg": 1.25, "soller_ref_deg": 5.0, "ds_fwhm_slope": 0.04,
                                       "soller_fwhm_slope": 0.015, "step_fwhm_factor": 0.92},
                                unit="°, °, °2θ/°, °2θ/°, 1", evidence="assumption",
                                source="synthetic instrumental broadening contribution of divergence slit, Soller slit "
                                       "and step scan mode (wider slits raise intensity and broaden FWHM)",
                                affects="狭缝与扫描模式对峰强和半高宽（分辨率）的影响")
XRD_DOOR_ACTUATION_S = _register("rigaku_xrd.door_actuation_s", value=3.0, unit="s", evidence="assumption",
                                 source="synthetic radiation enclosure door open/close/lock actuation time",
                                 affects="安全门开关与锁门耗时")


class PowderDiffraction(Station):
    KEY = "rigaku_xrd"
    DEFAULT_ID = "xrd"
    CHEM_ID = "CHEM-160"
    LABEL = "Rigaku MiniFlex600 with 8-position sample changer"
    POSITIONS = tuple(range(1, 9))
    FORMATS = ("xrd_holder",)
    FIDELITY = {"note": "θ/2θ 连续扫描，带 8 位换样器。晶型峰表、无定形晕和背景为合成；计数统计、旋转对择优取向的影响为仿真假设。",
                "source": "https://www.rigaku.com/products/xrd/miniflex"}
    SETTINGS = {
        "tube_voltage": _s("number", "X-ray tube voltage", unit="kV", minimum=20.0, maximum=40.0, default=40.0,
                           evidence="spec", source=XRD_SOURCE, affects="强度"),
        "tube_current": _s("number", "X-ray tube current", unit="mA", minimum=2.0, maximum=15.0, default=15.0,
                           evidence="spec", source=XRD_SOURCE, affects="强度"),
        "start_angle": _s("number", "scan start", unit="°2θ", minimum=-3.0, maximum=145.0, default=3.0,
                          evidence="spec", source=XRD_SOURCE, affects="扫描范围"),
        "stop_angle": _s("number", "scan stop", unit="°2θ", minimum=-3.0, maximum=145.0, default=40.0,
                         evidence="spec", source=XRD_SOURCE, affects="扫描范围"),
        "step_width": _s("number", "step width", unit="°", minimum=0.001, maximum=1.0, default=0.02,
                         evidence="assumption", source=XRD_SOURCE + " (step range of this project)", affects="点数与分辨率"),
        "scan_speed": _s("number", "scan speed", unit="°/min", minimum=0.01, maximum=100.0, default=10.0,
                         evidence="spec", source=XRD_SOURCE, affects="每步计数时间：越慢噪声越低"),
        "sample_spin": _s("boolean", "spin the sample during the scan", enum=[True, False], default=True,
                          evidence="assumption", source="sample rotation of the sample changer; not checked against "
                          "the ASC-8 manual", affects="择优取向导致的相对强度偏差"),
    }
    COMMANDS = {"measure": {"arguments": {"positions": spec("positions", "sample changer positions in run order")},
                            "description": "move each holder into the goniometer and run the 2θ scan"}}
    OFFICIAL_OPS_SETTINGS = {
        "scan_mode": _s("string", "goniometer scan mode (continuous or step)",
                        enum=["continuous", "step"], default="continuous", evidence="spec",
                        source="Rigaku SmartLab Studio II / MiniFlex600 operation manual: continuous scan vs step scan mode",
                        affects="扫描模式：step 步进模式增加单步定位耗时并微幅提高角分辨率"),
        "divergence_slit": _s("number", "incident beam divergence slit", unit="°",
                              enum=[0.125, 0.25, 0.625, 1.25], default=1.25, evidence="spec",
                              source="Rigaku MiniFlex600 optics specifications: fixed divergence slits (1.25°, 0.625°, "
                                     "0.25°, 0.125°)",
                              affects="发散狭缝角度：越宽通量/峰强越高，越窄分辨率越高（半高宽更窄）"),
        "soller_slit": _s("number", "incident and receiving Soller slit axial divergence", unit="°",
                          enum=[2.5, 5.0], default=5.0, evidence="spec",
                          source="Rigaku MiniFlex600 optics specifications: Soller slits 5.0° (standard intensity) "
                                 "or 2.5° (high resolution)",
                          affects="索拉狭缝角度：5.0° 通量更高，2.5° 轴向发散更小、峰更窄"),
    }
    OFFICIAL_OPS_IMMEDIATE = {
        "open_door": {"arguments": {}, "allow_faulted": True,
                      "description": "open the radiation enclosure door (requires unlocked door)"},
        "close_door": {"arguments": {}, "allow_faulted": True,
                       "description": "close the radiation enclosure door"},
        "lock_door": {"arguments": {}, "allow_faulted": True,
                      "description": "engage the radiation safety door interlock (requires closed door)"},
        "unlock_door": {"arguments": {}, "allow_faulted": True,
                        "description": "release the radiation safety door interlock"},
        "standby": {"arguments": {}, "description": "return the X-ray tube to safe standby (20 kV / 2 mA)"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "warmup": {
            "arguments": {
                "target_kv": _s("number", "target X-ray tube voltage for aging / warmup", unit="kV",
                                minimum=20.0, maximum=40.0, default=40.0, required=False,
                                evidence="spec", source=XRD_SOURCE, affects="光管老练目标管压"),
                "target_ma": _s("number", "target X-ray tube current for aging / warmup", unit="mA",
                                minimum=2.0, maximum=15.0, default=15.0, required=False,
                                evidence="spec", source=XRD_SOURCE, affects="光管老练目标管流"),
            },
            "description": "condition / warm up the X-ray tube from standby (20 kV / 2 mA) to target power",
        },
    }
    RESULTS = {
        "samples": "one entry per holder",
        "samples[].position": "sample changer position",
        "samples[].container_id": "holder",
        "samples[].two_theta_deg": "2θ of every step (°)",
        "samples[].intensity_counts": "counts of every step",
        "samples[].counting_time_s": "counting time per step: step_width / scan_speed (s)",
        "samples[].peaks": "automatic peak search",
        "samples[].peaks[].two_theta_deg": "peak position (°2θ)",
        "samples[].peaks[].d_spacing_a": "d = λ / (2 sin θ) with Cu Kα1 1.5406 Å (Å)",
        "samples[].peaks[].intensity_counts": "peak counts above the local background",
        "samples[].peaks[].relative_intensity_percent": "intensity relative to the strongest peak (%)",
        "wavelength_a": "X-ray wavelength (Å)",
    }
    MANUAL = {
        "purpose": "Powder diffraction patterns to identify crystalline forms and detect amorphous content.",
        "principle": "Crystalline forms diffract at Bragg angles (2d sin θ = λ) into sharp peaks; amorphous solids "
                     "give a broad halo near 20° 2θ. Counts follow Poisson statistics, so a slower scan lowers the "
                     "relative noise. Without spinning, preferred orientation changes relative intensities.",
        "operation": "Pack about 20 mg flat into holders, load them on the changer, set tube power and the scan and "
                     "measure the positions. The measurement does not change the sample.",
        "preconditions": ["holders at every requested position", "stop_angle above start_angle"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._door_open = False
        self._door_locked = True
        self._tube_voltage_kv = XRD_STANDBY_POWER["voltage_kv"]
        self._tube_current_ma = XRD_STANDBY_POWER["current_ma"]
        self._warmed_up_kv = XRD_STANDBY_POWER["voltage_kv"]
        self._warmed_up_ma = XRD_STANDBY_POWER["current_ma"]
        self._standby = True

    def open_door(self):
        return self.execute_immediate("open_door", {})

    def close_door(self):
        return self.execute_immediate("close_door", {})

    def lock_door(self):
        return self.execute_immediate("lock_door", {})

    def unlock_door(self):
        return self.execute_immediate("unlock_door", {})

    def standby(self):
        return self.execute_immediate("standby", {})

    def extra_state(self):
        if not self.official_ops:
            return {}
        standby_kv, standby_ma = XRD_STANDBY_POWER["voltage_kv"], XRD_STANDBY_POWER["current_ma"]
        return {
            "door_open": self._door_open,
            "door_locked": self._door_locked,
            "tube_voltage_kv": self._tube_voltage_kv,
            "tube_current_ma": self._tube_current_ma,
            "warmed_up_kv": self._warmed_up_kv,
            "warmed_up_ma": self._warmed_up_ma,
            "tube_warmed_up": (self._warmed_up_kv > standby_kv + 1e-9 or self._warmed_up_ma > standby_ma + 1e-9),
            "standby": self._standby,
        }

    def accept(self, position, container):
        if self.official_ops:
            if self._door_locked:
                raise StationError("DoorLocked",
                                   f"{self.device_id} radiation safety door is locked; unlock before loading",
                                   "call unlock_door and open_door first", official=True)
            if not self._door_open:
                raise StationError("DoorClosed",
                                   f"{self.device_id} enclosure door is closed; open before loading",
                                   "call open_door first", official=True)
        super().accept(position, container)

    def release(self, position):
        if self.official_ops:
            if self._door_locked:
                raise StationError("DoorLocked",
                                   f"{self.device_id} radiation safety door is locked; unlock before unloading",
                                   "call unlock_door and open_door first", official=True)
            if not self._door_open:
                raise StationError("DoorClosed",
                                   f"{self.device_id} enclosure door is closed; open before unloading",
                                   "call open_door first", official=True)
        return super().release(position)

    def run_immediate(self, verb, args):
        if verb == "unlock_door":
            self.cell.advance_to(self.cell.time_s + XRD_DOOR_ACTUATION_S)
            self._door_locked = False
            return {"door_open": self._door_open, "door_locked": False}
        if verb == "open_door":
            if self._door_locked:
                raise StationError("DoorLocked",
                                   f"{self.device_id} safety door is locked; cannot open door",
                                   "call unlock_door first", official=True)
            self.cell.advance_to(self.cell.time_s + XRD_DOOR_ACTUATION_S)
            self._door_open = True
            return {"door_open": True, "door_locked": False}
        if verb == "close_door":
            self.cell.advance_to(self.cell.time_s + XRD_DOOR_ACTUATION_S)
            self._door_open = False
            return {"door_open": False, "door_locked": self._door_locked}
        if verb == "lock_door":
            if self._door_open:
                raise StationError("DoorOpen",
                                   f"{self.device_id} safety door is open; cannot engage lock",
                                   "call close_door first", official=True)
            self.cell.advance_to(self.cell.time_s + XRD_DOOR_ACTUATION_S)
            self._door_locked = True
            return {"door_open": False, "door_locked": True}
        if verb == "standby":
            self._tube_voltage_kv = XRD_STANDBY_POWER["voltage_kv"]
            self._tube_current_ma = XRD_STANDBY_POWER["current_ma"]
            self._warmed_up_kv = XRD_STANDBY_POWER["voltage_kv"]
            self._warmed_up_ma = XRD_STANDBY_POWER["current_ma"]
            self._standby = True
            return {"tube_voltage_kv": self._tube_voltage_kv, "tube_current_ma": self._tube_current_ma, "standby": True}
        raise AssertionError(verb)

    def check_settings(self, settings):
        if settings["stop_angle"] <= settings["start_angle"]:
            raise dc.ValidationError("stop_angle", "stop_angle must be above start_angle", "raise stop_angle")
        if (settings["stop_angle"] - settings["start_angle"]) / settings["step_width"] > 100000:
            raise dc.ValidationError("step_width", "the scan would have more than 100000 steps", "use a larger step_width")

    def plan(self, verb, args, settings):
        if verb == "warmup":
            if self._door_open or not self._door_locked:
                raise StationError("DoorNotLocked",
                                   f"{self.device_id} safety door interlock: close and lock door before warmup",
                                   "call close_door and lock_door first", official=True)
            target_kv, target_ma = args["target_kv"], args["target_ma"]
            standby_kv, standby_ma = XRD_STANDBY_POWER["voltage_kv"], XRD_STANDBY_POWER["current_ma"]
            frac = max((target_kv - standby_kv) / 20.0, (target_ma - standby_ma) / 13.0, 0.0)
            duration_s = max(60.0, XRD_WARMUP_DURATION_S * frac)
            return {"containers": [], "positions": [], "duration_s": round(duration_s, 6),
                    "target_kv": target_kv, "target_ma": target_ma}
        if self.official_ops:
            if self._door_open or not self._door_locked:
                raise StationError("DoorNotLocked",
                                   f"{self.device_id} safety door interlock: close and lock door before measure",
                                   "call close_door and lock_door first", official=True)
            standby_kv, standby_ma = XRD_STANDBY_POWER["voltage_kv"], XRD_STANDBY_POWER["current_ma"]
            req_kv, req_ma = settings["tube_voltage"], settings["tube_current"]
            if ((req_kv > standby_kv + 1e-9 or req_ma > standby_ma + 1e-9)
                    and (req_kv > self._warmed_up_kv + 1e-9 or req_ma > self._warmed_up_ma + 1e-9)):
                raise StationError("WarmupRequired",
                                   f"{self.device_id} tube not warmed up for {req_kv:g} kV / {req_ma:g} mA "
                                   f"(warmed up to {self._warmed_up_kv:g} kV / {self._warmed_up_ma:g} mA)",
                                   "call warmup with target_kv and target_ma first", official=True)
        containers = [self.container(position).id for position in args["positions"]]
        scan = (settings["stop_angle"] - settings["start_angle"]) / settings["scan_speed"] * 60.0
        if self.official_ops and settings.get("scan_mode") == "step":
            n_steps = int(round((settings["stop_angle"] - settings["start_angle"]) / settings["step_width"])) + 1
            scan += n_steps * XRD_STEP_OVERHEAD_S
        return {"containers": containers, "positions": list(args["positions"]), "duration_s": (scan + 60.0) * len(containers),
                "per_sample_s": scan + 60.0}

    def _pattern(self, container, settings):
        well = container.well
        power = settings["tube_voltage"] * settings["tube_current"] / 600.0
        slit_flux = 1.0
        ds_term = 0.0
        soller_term = 0.0
        mode_factor = 1.0
        if self.official_ops:
            ds = settings.get("divergence_slit", XRD_SLIT_RESOLUTION["ds_ref_deg"])
            soller = settings.get("soller_slit", XRD_SLIT_RESOLUTION["soller_ref_deg"])
            slit_flux = (ds / XRD_SLIT_RESOLUTION["ds_ref_deg"]) * sqrt(soller / XRD_SLIT_RESOLUTION["soller_ref_deg"])
            ds_term = XRD_SLIT_RESOLUTION["ds_fwhm_slope"] * (ds - XRD_SLIT_RESOLUTION["ds_ref_deg"])
            soller_term = XRD_SLIT_RESOLUTION["soller_fwhm_slope"] * (soller - XRD_SLIT_RESOLUTION["soller_ref_deg"])
            if settings.get("scan_mode") == "step":
                mode_factor = XRD_SLIT_RESOLUTION["step_fwhm_factor"]
        solids = {name: well.amount(name) for name in SOLIDS}
        total = sum(solids.values())
        fill = min(1.0, total / 10.0)
        step = settings["step_width"]
        count_s = step / settings["scan_speed"] * 60.0
        n = int(round((settings["stop_angle"] - settings["start_angle"]) / step)) + 1
        angles = [settings["start_angle"] + i * step for i in range(n)]
        sd = XRD_ORIENTATION["spin" if settings["sample_spin"] else "static"]
        orient = Random(f"{self.cell.seed}:{container.id}:orientation")
        lines = []
        for name, peaks in XRD_PEAKS.items():
            share = solids.get(name, 0.0) / total if total else 0.0
            for position, relative in peaks:
                factor = exp(orient.gauss(0.0, sd))
                if share:
                    lines.append((position, XRD_SCALE["peak_cps"] * relative / 100.0 * share * factor))
        halo = sum(solids[name] for name in (AMORPHOUS, DEGRADANT, EXCIPIENT, CHAR)) / total if total else 0.0
        counts = []
        for angle in angles:
            rate = XRD_SCALE["background_cps"] * (1 + 20.0 / (abs(angle) + 2.0))
            rate += XRD_SCALE["halo_cps"] * halo * fill * exp(-0.5 * ((angle - 20.0) / 3.8) ** 2)
            for position, height in lines:
                fwhm = max(0.03, (0.08 + 0.02 * tan(radians(max(position, 1.0) / 2)) + ds_term + soller_term) * mode_factor)
                x = (angle - position) / (fwhm / 2)
                rate += height * fill * (0.5 / (1 + x * x) + 0.5 * exp(-0.6931 * x * x))
            expected = rate * power * slit_flux * count_s
            counts.append(max(0, int(round(expected + self._rng.gauss(0.0, sqrt(max(expected, 1e-9)))))))
        return angles, counts, count_s

    @staticmethod
    def find_peaks(angles, counts):
        n = len(counts)
        if n < 7:
            return []
        smooth = [sum(counts[max(0, i - 2): i + 3]) / len(counts[max(0, i - 2): i + 3]) for i in range(n)]
        half = max(3, int(round(1.0 / max(angles[1] - angles[0], 1e-9))))
        found = []
        for i in range(2, n - 2):
            if smooth[i] < smooth[i - 1] or smooth[i] < smooth[i + 1]:
                continue
            background = min(smooth[max(0, i - half): i + half + 1])
            height = smooth[i] - background
            if height > 5 * sqrt(max(background, 1.0)) and height > 0.02 * max(smooth):
                if found and angles[i] - found[-1][0] < 0.15:
                    if height > found[-1][1]:
                        found[-1] = (angles[i], height)
                    continue
                found.append((angles[i], height))
        strongest = max((height for _, height in found), default=1.0)
        return [{"two_theta_deg": round(angle, 3),
                 "d_spacing_a": round(WAVELENGTH_A / (2 * sin(radians(angle / 2))), 4) if angle > 0 else None,
                 "intensity_counts": round(height, 1), "relative_intensity_percent": round(height / strongest * 100.0, 1)}
                for angle, height in found]

    def finish(self, job_id, elapsed_s, error):
        verb = self.jobs[job_id]["command"]
        plan = self._hidden[job_id]["plan"]
        if verb == "warmup":
            if error:
                return None
            target_kv, target_ma = plan["target_kv"], plan["target_ma"]
            self._tube_voltage_kv = target_kv
            self._tube_current_ma = target_ma
            self._warmed_up_kv = max(self._warmed_up_kv, target_kv)
            self._warmed_up_ma = max(self._warmed_up_ma, target_ma)
            standby_kv, standby_ma = XRD_STANDBY_POWER["voltage_kv"], XRD_STANDBY_POWER["current_ma"]
            self._standby = (target_kv <= standby_kv + 1e-9 and target_ma <= standby_ma + 1e-9)
            return {"tube_voltage_kv": self._tube_voltage_kv, "tube_current_ma": self._tube_current_ma,
                    "warmed_up_kv": self._warmed_up_kv, "warmed_up_ma": self._warmed_up_ma,
                    "standby": self._standby}
        settings = self.jobs[job_id]["parameters"]["settings"]
        samples = []
        for index, (position, container_id) in enumerate(zip(plan["positions"], plan["containers"], strict=True)):
            if (index + 1) * plan["per_sample_s"] > elapsed_s + 1e-9:
                break
            angles, counts, count_s = self._pattern(self.cell.containers[container_id], settings)
            samples.append({"position": position, "container_id": container_id,
                            "two_theta_deg": [round(a, 4) for a in angles], "intensity_counts": counts,
                            "counting_time_s": round(count_s, 6), "peaks": self.find_peaks(angles, counts)})
        if self.official_ops and not error:
            self._tube_voltage_kv = settings["tube_voltage"]
            self._tube_current_ma = settings["tube_current"]
            standby_kv, standby_ma = XRD_STANDBY_POWER["voltage_kv"], XRD_STANDBY_POWER["current_ma"]
            self._standby = (self._tube_voltage_kv <= standby_kv + 1e-9 and self._tube_current_ma <= standby_ma + 1e-9)
        if error:
            return None
        return {"samples": samples, "wavelength_a": WAVELENGTH_A}
