"""合成工作站的小分子反应站。


MIT License. Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang,
Xiuying Chen.
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without
limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the
Software, and to permit persons to whom the Software is furnished to do so, subject to the following
conditions: The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED
TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
"""

from dataclasses import replace
from math import ceil, exp, floor, sqrt
from random import Random

from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator import device_commands as dc
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state
from labdojo.simulator.synthesis.constants import (
    _resolve_facade,
    ATM_BAR, CONTAINER_FORMATS, MW_EFFICIENCY_SCALE, MW_POWER_DENSITY, SMALL, SOLVENTS, SynthesisError,
    _register, dominant, kinetics, mix_solvents, react, solvent_range_c, spec, vapour_pressure_bar,
)
from labdojo.simulator.synthesis.runtime import (
    Station, _amounts, _asia_prep_plan, _asia_prep_simulate, _downsample, _mw_immediate, _mw_vent_simulate,
    _mw_vial_run, _mya4_prep_plan, _mya4_prep_simulate, _range_check, _s,
)


# ================================================================ CHEM-015 Anton Paar Monowave 400

MW_SOURCE = ("Anton Paar Monowave 400 product page and brochure XCAIP014EN-G; experiment limits as in the "
             "Simulation settings: 15 to 300 °C, heat and hold time to 360000 s, "
             "cool-to 25 to 300 °C, 0 to 1200 rpm, 0 to 850 W, 1 to 30 bar; defaults 120 °C, 60 s, 600 s, 55 °C, "
             "600 rpm, 850 W, 30 bar")
MW_SPEC = ("Anton Paar Monowave 400 specification annex pp. 11-13 (850 W, 300 °C, 30 bar; G30 vial 6 to 20 mL), as "
           "reference dimensions were not independently verified")
MW_VIALS = {"g10_vial": {"fill_ml": (2.0, 6.0), "vial_j_k": 12.0, "ua_w_k": 0.06, "cool_ua_w_k": 1.2},
            "g30_vial": {"fill_ml": (6.0, 20.0), "vial_j_k": 25.0, "ua_w_k": 0.1, "cool_ua_w_k": 2.0}}
_register("monowave.vials", value=MW_VIALS, unit="mL, J/K, W/K", evidence="assumption",
          source=MW_SPEC + "; G10 fill range from the Anton Paar vial listing (not checked against the manual); vial "
                 "heat capacity and loss and cooling conductances from the simulation example sample (20 J/K, 0.1 and "
                 "2.0 W/K for G30; glass heat capacities of this project)", affects="装液范围、升温与冷却速度")
MW_IR_DEVIATION = _register("monowave.ir_deviation", range=(0.04, 0.12), unit="1", evidence="assumption",
                            source="the IR sensor sees the outer vial wall, which stays cooler than the stirred "
                                   "contents; per-instrument draw of the fractional deviation (T_IR - Ta) = (1 - d) "
                                   "(T - Ta), doubled without stirring; no calibration",
                            affects="红外控温时内部温度高于显示值；红宝石温度计无此偏差")
MW_UNLOCK = _register("monowave.unlock", value={"temperature_c": 50.0, "pressure_bar": 1.2}, unit="°C, bar",
                      evidence="spec", source="Simulation settings: unlock safe at "
                                              "T <= 323.15 K and P <= 120 kPa", affects="冷却结束条件（开盖条件）")
MW_AUTOSAMPLER_S = _register("monowave.autosampler_cycle_s", value=60.0, unit="s", evidence="assumption",
                             source="MAS 24 autosampler: vial transfer into and out of the cavity per run; time not "
                                    "published", affects="每个样品瓶的额外耗时")
MW_NOISE = _register("monowave.noise", value={"temperature_k": 0.2, "pressure_bar": 0.02}, unit="K, bar",
                     evidence="assumption", source="sensor noise of this project", affects="记录曲线噪声")


class MonowaveTemperatureRangeError(dc.ValidationError):
    """Temperature rejection carrying the simulator's material diagnostics."""


class Monowave(Station):
    KEY = "antonpaar_monowave400"
    DEFAULT_ID = "monowave"
    CHEM_ID = "CHEM-015"
    LABEL = "Anton Paar Monowave 400 with MAS 24 autosampler"
    POSITIONS = tuple(range(1, 25))
    FORMATS = ("g10_vial", "g30_vial")
    CANCEL = True
    FIDELITY = {"note": "密封瓶微波加热：功率平衡 C dT/dt = ηP - UA(T - Ta)，压力为溶剂蒸气压加顶空空气；红外或红宝石测温控温，压力上限时降功率。限值和默认值按上游运行时与厂商资料；吸收效率、红外偏差和 MAS 24 节拍为仿真假设。",
                "source": "https://www.anton-paar.com/corp-en/products/details/microwave-synthesis-monowave-400200/"}
    SETTINGS = {
        "temperature": _s("number", "target temperature of the heating step", unit="°C", minimum=15.0, maximum=300.0,
                          default=120.0, evidence="spec", source=MW_SOURCE, affects="反应温度：转化率与选择性"),
        "heating_mode": _s("string", "heat as fast as possible, or ramp to the target in heat_time", unit=None,
                           enum=["as_fast_as_possible", "heat_in_time"], default="as_fast_as_possible", evidence="spec",
                           source=MW_SOURCE + "; modes 'As fast as possible' and 'In time'", affects="升温曲线"),
        "heat_time": _s("number", "ramp time of heat_in_time", unit="s", minimum=1.0, maximum=360000.0, default=60.0,
                        evidence="spec", source=MW_SOURCE, affects="升温时间"),
        "hold_time": _s("number", "hold time at the target temperature", unit="s", minimum=0.0, maximum=360000.0,
                        default=600.0, evidence="spec", source=MW_SOURCE, affects="反应时间"),
        "cool_to": _s("number", "compressed-air cooling ends at this temperature", unit="°C", minimum=25.0,
                      maximum=300.0, default=55.0, evidence="spec", source=MW_SOURCE, affects="冷却时长与冷却中反应"),
        "stirring": _s("number", "magnetic stirrer speed", unit="rpm", minimum=0.0, maximum=1200.0, default=600.0,
                       evidence="spec", source=MW_SOURCE, affects="温度均匀性：不搅拌时红外读数偏差加倍"),
        "max_power": _s("number", "microwave power limit", unit="W", minimum=0.0, maximum=850.0, default=850.0,
                        evidence="spec", source=MW_SOURCE, affects="升温速度"),
        "pressure_limit": _s("number", "the power is reduced to keep the pressure below this value", unit="bar",
                             minimum=1.0, maximum=30.0, default=30.0, evidence="spec", source=MW_SOURCE,
                             affects="压力限制时温度达不到设定值"),
        "temperature_sensor": _s("string", "sensor that controls the temperature (Ruby: fibre-optic ruby thermometer "
                                           "immersed in the vial)", enum=["IR", "Ruby"], default="IR",
                                 evidence="assumption", source="Anton Paar Monowave 400 product page: IR sensor and "
                                                               "optional ruby thermometer; ranges not checked",
                                 affects="控温传感器：红外控温时内部温度偏高"),
    }
    COMMANDS = {"run_experiment": {"arguments": {"positions": spec("positions", "autosampler positions to run in this order")},
                                   "description": "for each vial: move it into the cavity, heat to temperature, hold for "
                                                  "hold_time, cool with compressed air to cool_to (and until the lid "
                                                  "unlocks below 50 °C and 1.2 bar), return it to its rack position"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_cover": {"arguments": {}, "allow_faulted": True,
                       "description": "open the microwave cavity cover once temperature <= 50 C and pressure <= 1.2 bar"},
        "close_cover": {"arguments": {}, "allow_faulted": True,
                        "description": "close the microwave cavity cover before heating"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "vent_cavity": {
            "allow_faulted": True,
            "arguments": {"duration_s": _s("number", "active compressed-air cooling and vent duration", unit="s",
                                           minimum=5.0, maximum=600.0, default=120.0, required=False,
                                           evidence="assumption", source=MW_SPEC, affects="开盖互锁冷却与泄压")},
            "description": "cool and depressurize the microwave cavity below the unlock thresholds (50 C, 1.2 bar)",
        },
    }
    RESULTS = {
        "vials": "one entry per position, in run order",
        "vials[].position": "autosampler position",
        "vials[].container_id": "vial",
        "vials[].status": "completed, pressure_limited (the power was reduced at the pressure limit) or "
                          "setpoint_not_reached (the target was not reached within 1800 s of heating)",
        "vials[].max_temperature_c": "highest reading of the control sensor (°C)",
        "vials[].max_pressure_bar": "highest vial pressure (bar)",
        "vials[].heating_time_s": "time from the start to the hold step (s)",
        "vials[].hold_time_s": "time held at the target (s)",
        "vials[].cooling_time_s": "compressed-air cooling time (s)",
        "vials[].energy_kj": "microwave energy delivered (kJ)",
        "vials[].history": "process values, at most 600 points",
        "vials[].history[].time_s": "time since the vial run started (s)",
        "vials[].history[].temperature_ir_c": "IR sensor reading (°C)",
        "vials[].history[].temperature_ruby_c": "ruby thermometer reading (°C; null when the IR sensor controls)",
        "vials[].history[].pressure_bar": "vial pressure (bar)",
        "vials[].history[].power_w": "microwave power (W)",
        "duration_s": "time of the whole run (s)",
    }
    MANUAL = {
        "purpose": "Sealed-vessel microwave heating of reaction mixtures above their boiling point, one vial after "
                   "another from a 24-position autosampler.",
        "principle": "The solvent absorbs microwave power in proportion to its dielectric loss, so polar solvents heat "
                     "fast and non-polar solvents slowly. The closed vial builds up the vapour pressure of the solvent "
                     "plus the heated headspace air; the instrument reduces the power to stay below pressure_limit. "
                     "The IR sensor reads the outer vial wall, which can read lower than the contents (more so without "
                     "stirring); the ruby thermometer measures inside the liquid. Reaction rates rise steeply with "
                     "temperature, and so do side reactions.",
        "operation": "Fill G10 or G30 vials with the reaction mixture, cap them, load them at autosampler positions, "
                     "set the experiment (set_parameters) and run_experiment for the positions.",
        "preconditions": ["the fill volume within the vial range (G10 2 to 6 mL, G30 6 to 20 mL)",
                          "a solvent with microwave absorption data whose vapour pressure table covers the target "
                          "temperature", "cool_to not above temperature"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._ir_deviation = self._draw.uniform(*MW_IR_DEVIATION)
        self._cover_open = False
        self._cavity_temperature_c = float(cell.ambient_c)
        self._cavity_pressure_bar = float(ATM_BAR)
        self._cavity_container_id = None

    def _safe_to_unlock(self):
        return (self._cavity_temperature_c <= MW_UNLOCK["temperature_c"] + 1e-6
                and self._cavity_pressure_bar <= MW_UNLOCK["pressure_bar"] + 1e-6)

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"cover_open": self._cover_open, "cavity_temperature_c": round(self._cavity_temperature_c, 2),
                "cavity_pressure_bar": round(self._cavity_pressure_bar, 3), "unlock_safe": self._safe_to_unlock()}

    def run_immediate(self, verb, args):
        return _mw_immediate(self, verb)

    def release(self, position):
        if self.official_ops and position in self.tray and self.tray[position] == self._cavity_container_id and not self._safe_to_unlock():
            raise _resolve_facade("SynthesisError", SynthesisError)(
                "CoverLocked", f"vial at {position} is interlocked at {self._cavity_temperature_c:.1f} °C / "
                f"{self._cavity_pressure_bar:.2f} bar", "run vent_cavity and open_cover first", official=True)
        cid = super().release(position)
        if self.official_ops and cid == self._cavity_container_id:
            self._cavity_container_id = None
        return cid

    def draws(self):
        return {"ir_deviation": self._ir_deviation}

    def check_settings(self, settings):
        if settings["cool_to"] > settings["temperature"]:
            raise dc.ValidationError("cool_to", "cool_to must not exceed the target temperature",
                                     "lower cool_to or raise temperature")
        ramp = settings["heat_time"] if settings["heating_mode"] == "heat_in_time" else 0.0
        if ramp + settings["hold_time"] > 360000.0:
            raise dc.ValidationError("hold_time", "heat time plus hold time exceed 360000 s", "shorten the program")

    def plan(self, verb, args, settings):
        if verb == "vent_cavity":
            in_cavity = self._cavity_container_id is not None and self._cavity_container_id in self.tray.values()
            cids = [self._cavity_container_id] if in_cavity and self._cavity_container_id in self.cell.containers else []
            return {"kind": "vent_cavity", "duration_s": float(args["duration_s"]), "containers": cids}
        if self.official_ops and self._cover_open:
            raise _resolve_facade("SynthesisError", SynthesisError)(
                "CoverOpen", "microwave cavity cover is open", "call close_cover before run_experiment", official=True)
        runs, containers = [], []
        for position in args["positions"]:
            container = self.container(position)
            solvent = _resolve_facade("dominant", dominant)(container.solvent)
            fill_ml = container.well.volume_ul / 1000.0
            low, high = MW_VIALS[container.format]["fill_ml"]
            if fill_ml < low:
                raise pc.StationError("InsufficientSample", f"vial at {position} holds {fill_ml:g} mL",
                                      f"fill at least {low} mL")
            if fill_ml > high:
                raise pc.StationError("CapacityExceeded", f"vial at {position} holds {fill_ml:g} mL",
                                      f"fill at most {high} mL")
            containers.append(container.id)
            runs.append({"position": position, "container_id": container.id})
        plan = {"containers": containers, "runs": runs, "settings": settings, "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        return plan

    def _vial_run(self, container, settings, rng, stop_s):
        return _mw_vial_run(self, container, settings, rng, stop_s,
                            vials=MW_VIALS, noise=MW_NOISE, unlock=MW_UNLOCK)

    def simulate(self, plan, stop_s=None):
        if plan.get("kind") == "vent_cavity":
            return _mw_vent_simulate(self, plan, stop_s, ATM_BAR, MW_UNLOCK)
        settings = plan["settings"]
        elapsed, vials, wells, truth = 0.0, [], {}, {}
        cavity = (self._cavity_temperature_c, self._cavity_pressure_bar, self._cavity_container_id)
        for run in plan["runs"]:
            if stop_s is not None and elapsed >= stop_s:
                break
            container = self.cell.containers[run["container_id"]]
            rng = _resolve_facade("Random", Random)(f"{plan['job_rng']}:{run['position']}")
            budget = None if stop_s is None else max(0.0, stop_s - elapsed - MW_AUTOSAMPLER_S / 2)
            if budget is not None and budget <= 0:
                break
            well, temperature, used, end_p, result, hidden = self._vial_run(container, settings, rng, budget)
            elapsed += used + MW_AUTOSAMPLER_S
            wells[container.id] = (well, temperature, None)
            truth[container.id] = hidden
            cavity = (temperature, end_p, container.id)
            vials.append({"position": run["position"], "container_id": container.id, **result})
        return {"wells": wells, "duration_s": round(elapsed, 6), "truth": truth, "_cavity": cavity,
                "result": {"vials": vials, "duration_s": round(elapsed, 3)}}

    def apply(self, outcome):
        super().apply(outcome)
        if self.official_ops and "_cavity" in outcome:
            self._cavity_temperature_c, self._cavity_pressure_bar, self._cavity_container_id = outcome["_cavity"]


# ================================================================ CHEM-019 Syrris Asia Discovery

ASIA_SOURCE = ("Syrris Asia flow chemistry brochure (November 2017) and module pages; simulation ranges")
SYRINGES = {"yellow": (1.0, 250.0), "green": (5.0, 1250.0), "blue": (10.0, 2500.0), "red": (50.0, 10000.0)}
_register("asia.syringe_flow_ul_min", value=SYRINGES, unit="µL/min", evidence="spec",
          source=ASIA_SOURCE + ": syringe colour codes and flow ranges", affects="每个泵的可设流速")
ASIA_REACTORS = {"chip_250ul": 250.0, "chip_1000ul": 1000.0}
ASIA_DEAD_UL = _register("asia.dead_volumes_ul", value={"inlet": 10.0, "outlet": 10.0}, unit="µL", evidence="assumption",
                         source="simulation settings: 1e-8 m3 dead volumes", affects="到达时间与扩散")
ASIA_RESISTANCE = _register("asia.resistance_bar_per_ml_min", value={"branch": 0.0167, "common": 0.0167},
                            unit="bar/(mL/min)", evidence="assumption",
                            source="simulation settings: 1e11 Pa s/m3 branch and common resistances",
                            affects="泵压 = 背压 + 管路压降")
ASIA_PUMP_LIMIT_BAR = _register("asia.pump_limit_bar", value=20.0, unit="bar", evidence="spec",
                                source=ASIA_SOURCE + ": pump pressure limit 2e6 Pa gauge", affects="超压拒绝运行")
ASIA_CELLS = _register("asia.reactor_cells", range=(4, 10), unit="1", evidence="assumption",
                       source="axial dispersion of the chip expressed as a tanks-in-series number; per-instrument draw "
                              "no residence-time measurement",
                       affects="前后扩散区宽度、转化率低于平推流")
ASIA_MARGIN = _register("asia.steady_state_margin_reactor_volumes", value=0.5, unit="reactor volumes",
                        evidence="assumption", source="dispersion allowance of the collection software at each end of "
                                                      "the slug overlap (plug-flow prediction)",
                        affects="稳态收集窗口的估计；真实扩散大时收集到扩散区")
ASIA_NOISE_BAR = _register("asia.pressure_noise_bar", value={"stable": 0.02, "outgassing": 0.8}, unit="bar",
                           evidence="assumption", source="pressure sensor noise; outgassing slugs make the pressure "
                                                         "fluctuate", affects="压力曲线")


class AsiaDiscovery(Station):
    LINEAGE_VESSELS = ()
    KEY = "syrris_asiadiscovery"
    DEFAULT_ID = "asia"
    CHEM_ID = "CHEM-019"
    LABEL = "Syrris Asia Discovery flow chemistry system (two channels)"
    POSITIONS = ("reservoir_a", "reservoir_b", "loop_a", "loop_b") + tuple(range(1, 9))
    FORMATS = ("asia_reservoir", "asia_sample_vial", "asia_collection_tube")
    CANCEL = True
    FIDELITY = {"note": "两路注射泵经进样环或储液瓶进料，T 型混合后进入玻璃芯片反应器，背压阀维持压力，自动收集器按窗口收集。输运为串联 CSTR 单元（上游做法），反应在芯片内按反应器温度进行；轴向扩散单元数、死体积与管路阻力为仿真假设。",
                "source": "https://www.syrris.com/product/asia-discovery-flow-chemistry-system/"}
    SETTINGS = {
        "reactor": _s("string", "installed glass microreactor chip", enum=list(ASIA_REACTORS), default="chip_1000ul",
                      evidence="spec", source=ASIA_SOURCE + ": chip volumes 250 µL and 1 mL", affects="停留时间"),
        "syringe_a": _s("string", "syringe of pump A (colour code)", enum=list(SYRINGES), default="blue",
                        evidence="spec", source=ASIA_SOURCE, affects="泵 A 流速范围"),
        "syringe_b": _s("string", "syringe of pump B (colour code)", enum=list(SYRINGES), default="blue",
                        evidence="spec", source=ASIA_SOURCE, affects="泵 B 流速范围"),
        "flow_a": _s("number", "flow rate of pump A", unit="µL/min", minimum=1.0, maximum=10000.0, default=250.0,
                     evidence="spec", source=ASIA_SOURCE, affects="停留时间与混合比"),
        "flow_b": _s("number", "flow rate of pump B", unit="µL/min", minimum=1.0, maximum=10000.0, default=250.0,
                     evidence="spec", source=ASIA_SOURCE, affects="停留时间与混合比"),
        "source_a": _s("string", "channel A feed: the reagent loop (carrier from reservoir_a) or reservoir_a itself",
                       enum=["loop", "reservoir"], default="loop", evidence="spec",
                       source=ASIA_SOURCE + ": reagent injector fill/inject", affects="进料方式"),
        "source_b": _s("string", "channel B feed: the reagent loop (carrier from reservoir_b) or reservoir_b itself",
                       enum=["loop", "reservoir"], default="loop", evidence="spec", source=ASIA_SOURCE, affects="进料方式"),
        "loop_volume_a": _s("number", "sample loop of channel A", unit="mL", enum=[0.1, 1.0, 5.0, 10.0], default=1.0,
                            evidence="spec", source=ASIA_SOURCE + ": loop volumes 0.1, 1, 5, 10 mL",
                            affects="试剂段长度"),
        "loop_volume_b": _s("number", "sample loop of channel B", unit="mL", enum=[0.1, 1.0, 5.0, 10.0], default=1.0,
                            evidence="spec", source=ASIA_SOURCE, affects="试剂段长度"),
        "reactor_temperature": _s("number", "chip climate controller setpoint", unit="°C", minimum=-15.0, maximum=150.0,
                                  default=25.0, evidence="spec", source=ASIA_SOURCE + ": -15 to 150 °C (Regular)",
                                  affects="反应速率"),
        "back_pressure": _s("number", "back pressure regulator setpoint (gauge)", unit="bar", minimum=1.0, maximum=20.0,
                            default=5.0, evidence="spec", source=ASIA_SOURCE + ": 1 to 20 bar; default of this project",
                            affects="溶剂沸点：低于蒸气压时出气泡、停留时间缩短"),
        "run_time": _s("number", "pumping time when a channel feeds from its reservoir", unit="s", minimum=0.01,
                       maximum=86400.0, default=600.0, evidence="spec", source=ASIA_SOURCE + ": duration 0.01 to 86400 s",
                       affects="连续进料时长"),
    }
    WINDOW = {"position": spec("integer", "collector position", minimum=1, maximum=8),
              "start_s": spec("number", "window start after the run start", unit="s", minimum=0.0),
              "end_s": spec("number", "window end after the run start", unit="s", minimum=0.0)}
    COMMANDS = {"start_run": {
        "arguments": {
            "collect": spec("string", "steady_state: the predicted plateau of the reacted slug; all: the whole slug "
                                      "with its dispersion zones; windows: the given windows",
                            enum=["steady_state", "all", "windows"], default="steady_state"),
            "position": spec("integer", "collector position for steady_state or all", minimum=1, maximum=8, default=1),
            "windows": spec("records", "collection windows (collect = windows)", fields=WINDOW, min_items=1,
                            max_items=8, required=False)},
        "description": "fill the loops from loop_a and loop_b, inject both at t = 0 (or pump the reservoirs for "
                       "run_time), pass the merged stream through the heated chip and the back pressure regulator, "
                       "collect the outlet by window and send the rest to waste"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "set_back_pressure": {
            "arguments": {"pressure_bar": _s("number", "back pressure regulator setpoint", unit="bar",
                                             minimum=1.0, maximum=20.0, evidence="spec",
                                             source=ASIA_SOURCE + ": 1 to 20 bar", affects="控制溶剂沸点与气泡压制")},
            "description": "actuate the back pressure regulator valve setpoint (1 to 20 bar)",
        },
    }
    OFFICIAL_OPS_COMMANDS = {
        "prime_pumps": {
            "arguments": {
                "channels": spec("string", "pump channels to prime", enum=["both", "a", "b"], default="both", required=False),
                "volume_ml": _s("number", "priming volume per channel", unit="mL", minimum=0.1, maximum=20.0,
                                default=1.0, required=False, evidence="assumption", source=ASIA_SOURCE, affects="泵排气达标"),
                "flow_ul_min": _s("number", "priming flow rate", unit="µL/min", minimum=50.0, maximum=10000.0,
                                  default=2000.0, required=False, evidence="spec", source=ASIA_SOURCE, affects="排气耗时"),
            },
            "description": "purge air from the Asia syringe pumps to prevent gas-slug residence-time loss",
        },
        "flush_reactor": {
            "arguments": {
                "volume_ml": _s("number", "clean solvent flush volume", unit="mL", minimum=0.1, maximum=50.0,
                                default=3.0, required=False, evidence="assumption", source=ASIA_SOURCE, affects="清除跨批残留"),
                "flow_ul_min": _s("number", "flush flow rate", unit="µL/min", minimum=50.0, maximum=10000.0,
                                  default=1000.0, required=False, evidence="spec", source=ASIA_SOURCE, affects="冲洗耗时"),
            },
            "description": "flush the glass microreactor chip and flow path to waste to remove carryover residue",
        },
    }
    RESULTS = {
        "residence_time_s": "reactor volume over the total flow (s)",
        "total_flow_ul_min": "flow_a plus flow_b (µL/min)",
        "steady_state_window": "plug-flow prediction of the reacted plateau at the outlet (null without loops)",
        "steady_state_window.start_s": "start (s)",
        "steady_state_window.end_s": "end (s)",
        "collections": "collected outlet portions",
        "collections[].position": "collector position",
        "collections[].container_id": "collection tube",
        "collections[].start_s": "window start (s)",
        "collections[].end_s": "window end (s)",
        "collections[].volume_ml": "volume collected (mL)",
        "pressure_stable": "false when the solvent boils in the chip (back pressure below its vapour pressure)",
        "log": "process values every second, at most 600 points",
        "log[].time_s": "time since the run start (s)",
        "log[].pressure_a_bar": "pump A pressure (bar)",
        "log[].pressure_b_bar": "pump B pressure (bar)",
        "log[].reactor_temperature_c": "chip temperature (°C)",
        "carrier_volumes_ml": "volume drawn from each reservoir (mL)",
        "carrier_volumes_ml.a": "reservoir_a (mL)",
        "carrier_volumes_ml.b": "reservoir_b (mL)",
        "duration_s": "run time (s)",
    }
    MANUAL = {
        "purpose": "Continuous-flow reactions: two reagent streams meet, react for a defined residence time in a "
                   "temperature-controlled glass chip under back pressure, and the product is collected.",
        "principle": "The residence time is the reactor volume over the total flow; the mixing ratio is the flow ratio. "
                     "A reagent slug injected from a loop spreads by axial dispersion, so its front and tail are diluted "
                     "and, where the two slugs do not overlap, out of stoichiometry; the central plateau reaches the "
                     "steady-state conversion. The back pressure keeps the solvent liquid above its boiling point; "
                     "below its vapour pressure the solvent outgasses, the residence time shortens and the pressure "
                     "fluctuates.",
        "operation": "Load the carrier solvents (or reagent solutions) at reservoir_a and reservoir_b, the reagent "
                     "solutions at loop_a and loop_b, and empty collection tubes or none at positions 1 to 8; set the "
                     "flows, loops, chip temperature and back pressure, then start_run with a collection mode.",
        "preconditions": ["flow within the range of the fitted syringe", "loop vials holding at least the loop volume",
                          "reservoirs holding the pumped volume", "pump pressure (back pressure plus line drop) at "
                          "most 20 bar", "collected volume within 20 mL per vial"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._cells = self._draw.randint(*ASIA_CELLS)
        self._primed_ml = {"a": 0.0, "b": 0.0}
        self._pumps_primed = False
        self._bpr_pressure_bar = 1.0
        self._reactor_clean = True
        self._reactor_residue = {}
        self._flushed_ml = 0.0

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"pumps_primed": self._pumps_primed, "primed_ml": {k: round(v, 3) for k, v in self._primed_ml.items()},
                "back_pressure_bar": round(self._bpr_pressure_bar, 3), "reactor_clean": self._reactor_clean}

    def run_immediate(self, verb, args):
        if verb == "set_back_pressure":
            self._bpr_pressure_bar = float(args["pressure_bar"])
            self.settings["back_pressure"] = self._bpr_pressure_bar
            return {"back_pressure_bar": self._bpr_pressure_bar}
        raise AssertionError(verb)

    def draws(self):
        return {"reactor_cells": self._cells}

    def check_settings(self, settings):
        for channel in ("a", "b"):
            low, high = SYRINGES[settings[f"syringe_{channel}"]]
            _resolve_facade("_range_check", _range_check)(f"flow_{channel}", settings[f"flow_{channel}"], low, high, "µL/min for this syringe")

    def plan(self, verb, args, settings):
        active_bpr = self._bpr_pressure_bar if self.official_ops else settings["back_pressure"]
        if verb in ("prime_pumps", "flush_reactor"):
            return _asia_prep_plan(verb, args, active_bpr, ASIA_RESISTANCE, ASIA_PUMP_LIMIT_BAR)
        if args["collect"] == "windows" and not args.get("windows"):
            raise dc.ValidationError("windows", "collect = windows needs windows", "give at least one window")
        sources = {}
        containers = []
        for channel in ("a", "b"):
            reservoir = self.container(f"reservoir_{channel}")
            containers.append(reservoir.id)
            if settings[f"source_{channel}"] == "loop":
                vial = self.container(f"loop_{channel}")
                need = settings[f"loop_volume_{channel}"] * 1000.0
                if vial.well.volume_ul < need:
                    raise pc.StationError("InsufficientSample", f"loop_{channel} holds less than the loop volume",
                                          "refill the vial or use a smaller loop")
                containers.append(vial.id)
                sources[channel] = ("loop", vial.id, reservoir.id)
            else:
                sources[channel] = ("reservoir", reservoir.id, reservoir.id)
        q = settings["flow_a"] + settings["flow_b"]
        drop = q / 1000.0 * ASIA_RESISTANCE["common"]
        for channel in ("a", "b"):
            pump = active_bpr + drop + settings[f"flow_{channel}"] / 1000.0 * ASIA_RESISTANCE["branch"]
            if pump > ASIA_PUMP_LIMIT_BAR:
                raise _resolve_facade("SynthesisError", SynthesisError)("PressureLimitExceeded", f"pump {channel.upper()} would reach {pump:.2f} bar",
                                     "lower the back pressure or the flow")
        plan = {"containers": containers, "settings": settings, "args": args, "sources": sources,
                "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        if any(c["volume_ml"] * 1000.0 > CONTAINER_FORMATS["asia_collection_tube"][1] + 1e-6
               for c in plan["outcome"]["result"]["collections"]):
            raise pc.StationError("CapacityExceeded", "a collection window holds more than 20 mL",
                                  "split the window over several positions")
        for channel in ("a", "b"):
            carrier = self.container(f"reservoir_{channel}")
            used = plan["outcome"]["result"]["carrier_volumes_ml"][channel] * 1000.0
            if carrier.well.volume_ul < used - 1e-6:
                raise pc.StationError("InsufficientSample", f"reservoir_{channel} holds too little liquid",
                                      "refill the reservoir or shorten the run")
        return plan

    def _windows(self, settings, args, timing):
        """Collection windows [(start, end, position)] in outlet time."""
        if args["collect"] == "windows":
            return [(w["start_s"], w["end_s"], w["position"]) for w in args["windows"]], None
        start, end, reactor_s = timing
        margin = ASIA_MARGIN * reactor_s
        if args["collect"] == "steady_state":
            window = (start + margin, end - margin)
            if window[1] <= window[0]:
                raise pc.StationError("CommandRejected", "the slug overlap is shorter than the dispersion allowance",
                                      "use larger loops, collect = all, or windows")
        else:
            window = (max(0.0, start - 4 * margin), end + 4 * margin)
        return [(window[0], window[1], args["position"])], {"start_s": round(start + margin, 3),
                                                             "end_s": round(end - margin, 3)}

    def simulate(self, plan, stop_s=None):
        if plan.get("kind") in ("prime_pumps", "flush_reactor"):
            return _asia_prep_simulate(self, plan, stop_s)
        cell, settings, args = self.cell, plan["settings"], plan["args"]
        rng = _resolve_facade("Random", Random)(plan["job_rng"])
        qa, qb = settings["flow_a"] / 60.0, settings["flow_b"] / 60.0       # µL/s
        q = qa + qb
        v_reactor = ASIA_REACTORS[settings["reactor"]]
        v_in, v_out = ASIA_DEAD_UL["inlet"], ASIA_DEAD_UL["outlet"]
        feeds, carriers, carrier_conc = {}, {}, {}
        for channel, (kind, source_id, reservoir_id) in plan["sources"].items():
            source = cell.containers[source_id]
            conc = {name: amount / source.well.volume_ul for name, amount in _resolve_facade("_amounts", _amounts)(source.well).items()} \
                if source.well.volume_ul > 0 else {}
            feeds[channel] = (kind, conc, settings[f"loop_volume_{channel}"] * 1000.0 if kind == "loop" else None)
            carriers[channel] = cell.containers[reservoir_id]
            res = carriers[channel].well
            carrier_conc[channel] = {name: amount / res.volume_ul for name, amount in _resolve_facade("_amounts", _amounts)(res).items()} \
                if res.volume_ul > 0 else {}
        prior_residue = dict(self._reactor_residue) if (self.official_ops and self._reactor_residue) else {}
        names = sorted({name for _, conc, _ in feeds.values() for name in conc}
                       | {name for conc in carrier_conc.values() for name in conc}
                       | set(prior_residue) | set(SMALL))
        index = {name: i for i, name in enumerate(names)}
        mixed_solvent = _resolve_facade("mix_solvents", mix_solvents)([(qa, carriers["a"].solvent), (qb, carriers["b"].solvent)])
        solvent = _resolve_facade("dominant", dominant)(mixed_solvent) or "water"
        temperature = settings["reactor_temperature"]
        active_bpr = self._bpr_pressure_bar if self.official_ops else settings["back_pressure"]
        boiling = _resolve_facade("vapour_pressure_bar", vapour_pressure_bar)(solvent, temperature) >= active_bpr + ATM_BAR
        gas_fraction = 0.5 if boiling else 0.0
        if self.official_ops and not self._pumps_primed:
            gas_fraction = max(gas_fraction, 0.45 * max(1.0 - min(self._primed_ml.values()) / 0.5, 0.0))
        liquid_fraction = 1.0 - gas_fraction
        n = self._cells
        volumes = [v_in, v_in] + [v_reactor * liquid_fraction / n] * n + [v_out]
        flows = [qa, qb] + [q] * (n + 1)
        reactor_s = v_reactor * liquid_fraction / q
        inj = {ch: (v_in / (qa if ch == "a" else qb), feeds[ch][2] / (qa if ch == "a" else qb) if feeds[ch][0] == "loop" else None)
               for ch in ("a", "b")}
        loops = [ch for ch in ("a", "b") if feeds[ch][0] == "loop"]
        reservoir_mode = len(loops) < 2
        feed_end = {}
        for ch in ("a", "b"):
            feed_end[ch] = inj[ch][1] if feeds[ch][0] == "loop" else settings["run_time"]
        if len(loops) == 2:
            overlap = (max(inj["a"][0], inj["b"][0]), min(inj["a"][0] + inj["a"][1], inj["b"][0] + inj["b"][1]))
            timing = (overlap[0] + (v_reactor + v_out) / q, overlap[1] + (v_reactor + v_out) / q, v_reactor / q)
        else:
            timing = ((v_in + v_reactor + v_out) / q, settings["run_time"] + (v_reactor + v_out) / q, v_reactor / q)
        windows, steady = self._windows(settings, args, timing)
        if reservoir_mode:
            total = settings["run_time"]
        else:
            total = max(feed_end.values()) + 6 * (v_in + v_reactor + v_out) / q
        stop = total if stop_s is None else min(total, stop_s)
        dt = min(0.2 * min(v / f for v, f in zip(volumes, flows)), 1.0)
        steps = max(1, _resolve_facade("ceil", ceil)(stop / dt))
        dt = stop / steps if steps else dt
        cells = [[0.0] * len(names) for _ in volumes]
        for name, amt in prior_residue.items():
            conc_res = amt / (v_reactor * liquid_fraction)
            for i in range(2, 2 + n):
                cells[i][index[name]] = conc_res
        collected = [[0.0] * len(names) for _ in windows]
        collected_ul = [0.0] * len(windows)
        waste = [0.0] * len(names)
        waste_ul = 0.0
        drawn = {"a": 0.0, "b": 0.0}
        parked = {"a": {}, "b": {}}
        outgassing = gas_fraction > 0.0
        log, noise = [], ASIA_NOISE_BAR["outgassing" if outgassing else "stable"]
        drop = q * 60.0 / 1000.0 * ASIA_RESISTANCE["common"]
        r_idx = [index[name] for name in SMALL]
        t = 0.0
        next_log = 0.0
        for step in range(steps):
            mid = t + dt / 2
            inflow = []
            for ch, flow in (("a", qa), ("b", qb)):
                kind, conc, _ = feeds[ch]
                if kind == "loop":
                    source = conc if mid < feed_end[ch] else carrier_conc[ch]
                    if mid < feed_end[ch]:
                        for name, value in carrier_conc[ch].items():   # carrier pushed into the loop stays there
                            parked[ch][name] = parked[ch].get(name, 0.0) + value * flow * dt
                else:
                    source = conc
                inflow.append([source.get(name, 0.0) for name in names])
                drawn[ch] += flow * dt
            new = [row[:] for row in cells]
            for i, row in enumerate(cells):
                f, v = flows[i], volumes[i]
                if i < 2:
                    upstream = inflow[i]
                elif i == 2:
                    upstream = [(qa * cells[0][j] + qb * cells[1][j]) / q for j in range(len(names))]
                else:
                    upstream = cells[i - 1]
                new[i] = [c + f * dt / v * (u - c) for c, u in zip(row, upstream)]
            for i in range(2, 2 + n):
                a, r, ab, s = (new[i][j] * volumes[i] for j in r_idx)
                a, r, ab, s = _resolve_facade("kinetics", kinetics)(a, r, ab, s, volumes[i], dt, temperature)
                for j, value in zip(r_idx, (a, r, ab, s)):
                    new[i][j] = value / volumes[i]
            out = [c * q * dt for c in cells[-1]]
            cells = new
            target = next((k for k, (start, end, _) in enumerate(windows) if start <= mid < end), None)
            if target is None:
                waste = [w + o for w, o in zip(waste, out)]
                waste_ul += q * dt
            else:
                collected[target] = [w + o for w, o in zip(collected[target], out)]
                collected_ul[target] += q * dt
            t += dt
            if t >= next_log - 1e-9:
                pa = active_bpr + drop + settings["flow_a"] / 1000.0 * ASIA_RESISTANCE["branch"]
                pb = active_bpr + drop + settings["flow_b"] / 1000.0 * ASIA_RESISTANCE["branch"]
                log.append({"time_s": round(t, 3), "pressure_a_bar": round(pa + rng.gauss(0, noise), 3),
                            "pressure_b_bar": round(pb + rng.gauss(0, noise), 3),
                            "reactor_temperature_c": round(temperature + rng.gauss(0, 0.1), 2)})
                next_log += 1.0
        # material balance. Each pump draws flow x time from its reservoir; that volume leaves the outlet (collections
        # or waste). A loop vial gives up the loop volume (it displaces the priming solvent of the loop to waste); the
        # loop content not yet pushed out, and the carrier pushed into the loop, stay in the system.
        wells, ledger = {}, {}
        holdup = {name: sum(cells[i][index[name]] * volumes[i] for i in range(len(volumes))) for name in names}
        loop_waste_ul = 0.0
        for ch, flow in (("a", qa), ("b", qb)):
            kind, source_id, reservoir_id = plan["sources"][ch]
            reservoir = cell.containers[reservoir_id]
            pumped = drawn[ch]
            kept_r, _ = sample_state.split(reservoir.well.components, pumped / reservoir.well.volume_ul) \
                if reservoir.well.volume_ul > 0 else (reservoir.well.components, sample_state.EMPTY)
            wells[reservoir.id] = (_resolve_facade("replace", replace)(reservoir.well, volume_ul=max(0.0, reservoir.well.volume_ul - pumped),
                                           components=kept_r), None, None)
            if kind == "loop":
                vial = cell.containers[source_id]
                loop_ul = feeds[ch][2]
                kept, taken = sample_state.split(vial.well.components, loop_ul / vial.well.volume_ul)
                wells[vial.id] = (_resolve_facade("replace", replace)(vial.well, volume_ul=vial.well.volume_ul - loop_ul, components=kept), None, None)
                injected = min(1.0, flow * stop / loop_ul) if loop_ul > 0 else 1.0
                for name, item in taken.items():
                    holdup[name] = holdup.get(name, 0.0) + item.amount * (1 - injected)
                for name, value in parked[ch].items():
                    holdup[name] = holdup.get(name, 0.0) + value
                loop_waste_ul += loop_ul
        # the loops that were never injected keep no carrier; pumped liquid ends in collections, waste or hold-up
        new = {}
        collections = []
        for k, (start, end, position) in enumerate(windows):
            if collected_ul[k] <= 0:
                continue
            components = {name: collected[k][index[name]] for name in names if collected[k][index[name]] > 0}
            well = _resolve_facade("Well", Well)(collected_ul[k], 0.0, components=sample_state.components(components))
            new[position] = ("asia_collection_tube", well, cell.ambient_c, mixed_solvent, "flow product")
            collections.append({"position": position, "start_s": round(start, 3), "end_s": round(end, 3),
                                "volume_ml": round(collected_ul[k] / 1000.0, 4)})
        waste_map = {name: waste[index[name]] for name in names}
        if self.official_ops:
            for name, prev_w in waste_map.items():
                dead = prev_w * 0.10
                waste_map[name], holdup[name] = prev_w - dead, holdup.get(name, 0.0) + dead
            sys_delta = {name: holdup.get(name, 0.0) - prior_residue.get(name, 0.0) for name in names}
        else:
            sys_delta = holdup
        ledger["waste"], ledger["system"] = (waste_map, waste_ul + loop_waste_ul), (sys_delta, 0.0)
        res_t = round(v_reactor / q, 3)
        result = {"residence_time_s": res_t, "total_flow_ul_min": round(q * 60.0, 3), "steady_state_window": steady,
                  "collections": collections, "pressure_stable": (not outgassing) if self.official_ops else (not boiling),
                  "log": _resolve_facade("_downsample", _downsample)(log),
                  "carrier_volumes_ml": {ch: round(drawn[ch] / 1000.0, 6) for ch in ("a", "b")}, "duration_s": round(stop, 3)}
        out = {"wells": wells, "new": new, "ledger": ledger, "duration_s": round(stop, 6), "result": result,
               "truth": {"boiling": boiling, "reactor_cells": n,
                         "effective_residence_time_s": round(v_reactor * liquid_fraction / q, 3)}}
        if self.official_ops:
            out["_residue"] = {k: v for k, v in holdup.items() if v > 1e-12}
        return out

    def apply(self, outcome):
        super().apply(outcome)
        if self.official_ops:
            if "_primed" in outcome:
                self._primed_ml, self._pumps_primed = outcome["_primed"]
            if "_flush" in outcome:
                self._reactor_residue, self._reactor_clean, self._flushed_ml = outcome["_flush"]
            if "_residue" in outcome:
                self._reactor_residue = outcome["_residue"]
                self._reactor_clean = not any(v > 1e-12 for v in self._reactor_residue.values())
                self._flushed_ml = 0.0
        for item in outcome.get("result", {}).get("collections", []):
            item["container_id"] = self.tray[item["position"]]


# ================================================================ CHEM-021 Radleys Mya 4

MYA_SOURCE = ("Radleys Mya 4 instructions issue 16 (Control Pad, limits, specification pp. 81-164) and technical "
              "specification October 2023; simulation ranges")
MYA_THERMAL = _register("mya4.thermal", value={"block_j_k": 650.0, "heater_w": 300.0, "cooler_w": 140.0,
                                               "liquid_ua_w_k": 6.0, "ambient_ua_w_k": 0.8},
                        unit="J/K, W, W/K", evidence="assumption",
                        source="Simulation assumptions; factory values not "
                               "published", affects="最大升降温速率、液体滞后")
MYA_STIR = _register("mya4.stirring_heat_transfer", value={"off": 0.4, "at_1000_rpm": 1.0}, unit="1",
                     evidence="assumption", source="block-to-liquid conductance factor 0.4 + 0.6 sqrt(rpm/1000); "
                                                   "stirring improves heat transfer (no calibration)",
                     affects="不搅拌或低速时液体升温慢")
MYA_COOLANT_C = _register("mya4.coolant_c", value=10.0, unit="°C", evidence="assumption",
                          source=f"cooling water of this workcell; the lowest block temperature is -30 + 0.5 (Tc - 5) °C "
                                 "(simulation settings)", affects="最低可设温度")
MYA_STEP_S = 5.0
MYA_INERT_PURGE_S = _register("mya4.inert_purge_s", value=30.0, unit="s", evidence="assumption",
                              source=MYA_SOURCE + "; synthetic inert-gas purge duration per zone before heating",
                              affects="惰性气体置换达标时长")
MYA_UNPURGED_SIDE_MULT = _register("mya4.unpurged_side_multiplier", value=6.0, unit="1", evidence="assumption",
                                   source="synthetic water/oxygen-sensitive side-reaction multiplier when zone is unpurged",
                                   affects="未惰性气置换时的副产物生成与主产物收率下降")
MYA_SAFE_UNLOAD_C = _register("mya4.safe_unload_temp_c", value=50.0, unit="°C", evidence="assumption",
                              source=MYA_SOURCE + "; safe manual flask handling temperature limit matching synthesis safety threshold",
                              affects="高温卸样安全互锁阈值")
MYA_COOLDOWN_RATE_C_S = _register("mya4.cooldown_rate_c_s", value=1.5, unit="°C/s", evidence="assumption",
                                  source="synthetic active jacket cooling rate during cool_down command on Mya 4",
                                  affects="主动降温命令冷却速率")


class Mya4(Station):
    KEY = "radleys_mya4"
    DEFAULT_ID = "mya4"
    CHEM_ID = "CHEM-021"
    LABEL = "Radleys Mya 4 reaction station"
    POSITIONS = (1, 2, 3, 4)
    FORMATS = ("mya_vessel_10ml", "mya_vessel_50ml", "mya_vessel_100ml", "mya_vessel_250ml", "mya_vessel_400ml")
    CANCEL = True
    FIDELITY = {"note": "四个独立温区，各自按步骤（起止温度、时长、搅拌）运行，块温或反应温度探头控温；块的热容、加热与制冷功率、块到液体的传热为上游假设，搅拌对传热的影响为仿真假设。",
                "source": "https://www.radleys.com/range/mya-4-reaction-station/"}
    STEP = {"duration": _s("number", "step duration", unit="min", minimum=1.0, maximum=960.0, evidence="spec",
                           source=MYA_SOURCE, affects="步骤时长"),
            "temperature_from": _s("number", "setpoint at the step start", unit="°C", minimum=-30.0, maximum=180.0,
                                   evidence="spec", source=MYA_SOURCE, affects="反应温度"),
            "temperature_to": _s("number", "setpoint at the step end (linear ramp)", unit="°C", minimum=-30.0,
                                 maximum=180.0, evidence="spec", source=MYA_SOURCE, affects="反应温度与升降温速率"),
            "stirring": _s("number", "stirrer speed (0: off, else 100 to 1000)", unit="rpm", minimum=0.0,
                           maximum=1000.0, default=500.0, evidence="spec",
                           source=MYA_SOURCE + "; default of this project", affects="块到液体的传热")}
    ZONE = {"zone": _s("integer", "zone number", minimum=1, maximum=4, evidence="spec", source=MYA_SOURCE,
                       affects="温区"),
            "control": _s("string", "temperature control on the block (Tb) or on the reaction probe (Tr)",
                          enum=["block", "reaction"], default="block", evidence="spec", source=MYA_SOURCE,
                          affects="液体达到设定温度的快慢"),
            "steps": _s("records", "program steps of the zone", fields=STEP, min_items=1, max_items=10, evidence="spec",
                        source=MYA_SOURCE + ": at most 10 steps", affects="温度程序")}
    SETTINGS = {
        "max_delta_t": _s("number", "largest block minus reaction temperature in reaction control", unit="K",
                          minimum=1.0, maximum=50.0, default=50.0, evidence="spec", source=MYA_SOURCE,
                          affects="反应探头控温的响应速度"),
        "storage_interval": _s("number", "data storage interval", unit="s", minimum=2.0, maximum=360.0, default=60.0,
                               evidence="spec", source=MYA_SOURCE, affects="记录点数"),
    }
    COMMANDS = {"start_experiment": {
        "arguments": {"zones": _s("records", "zone programs", fields=ZONE, min_items=1, max_items=4, evidence="spec",
                                  source=MYA_SOURCE, affects="各温区程序")},
        "description": "run the step programs of the listed zones together; each zone heats or cools its vessel and "
                       "stirs it; a zone switches off after its last step until the experiment ends"}}
    OFFICIAL_OPS_COMMANDS = {
        "purge_inert_gas": {
            "arguments": {
                "zones": spec("positions", "zone numbers (1 to 4) to inert-purge", required=False),
                "duration_s": _s("number", "inert gas purge duration", unit="s", minimum=5.0, maximum=600.0,
                                 default=30.0, required=False, evidence="assumption", source=MYA_SOURCE,
                                 affects="惰性置换耗时"),
            },
            "description": "flush selected Mya 4 zone headspaces with dry nitrogen before sensitive reactions",
        },
        "cool_down": {
            "arguments": {
                "zones": spec("positions", "zone numbers (1 to 4) to cool", required=False),
                "target_temperature_c": _s("number", "target safe handling temperature", unit="°C",
                                           minimum=0.0, maximum=50.0, default=35.0, required=False,
                                           evidence="assumption", source=MYA_SOURCE, affects="冷却目标温度"),
            },
            "description": "actively cool hot Mya 4 zones below 50 °C so reaction vessels can be safely unloaded",
        },
    }
    RESULTS = {
        "zones": "one entry per programmed zone",
        "zones[].zone": "zone number",
        "zones[].container_id": "vessel",
        "zones[].control": "block or reaction",
        "zones[].log": "stored values every storage_interval",
        "zones[].log[].time_s": "time since the experiment start (s)",
        "zones[].log[].block_c": "block temperature Tb (°C)",
        "zones[].log[].reaction_c": "reaction probe temperature Tr (°C)",
        "zones[].log[].setpoint_c": "current setpoint (°C)",
        "zones[].log[].stirring_rpm": "stirrer speed (rpm)",
        "zones[].final_reaction_c": "reaction temperature at the end (°C)",
        "duration_s": "experiment time (s)",
    }
    MANUAL = {
        "purpose": "Parallel reactions in four independently heated, cooled and stirred zones.",
        "principle": "Each zone block follows its setpoint program, limited by the heater (faster for small volumes) "
                     "and the cooler; the liquid follows the block with a lag that shrinks with stirring. In reaction "
                     "control the block is driven up to max_delta_t beyond the setpoint so the liquid reaches it "
                     "sooner. Reaction rates follow the liquid temperature.",
        "operation": "Load one vessel per zone, then start_experiment with a program for each zone: up to 10 steps of "
                     "duration, start and end setpoint and stirring.",
        "preconditions": ["a vessel at every programmed zone", "block setpoints -30 to 180 °C (reaction probe -25 to "
                          "175 °C), not below the coolant limit", "setpoints of different zones at most 200 K apart",
                          "stirring off (0) or 100 to 1000 rpm"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._purged_zones = set()
        self._zone_temps = {z: float(cell.ambient_c) for z in self.POSITIONS}

    def _effective_zone_temp(self, position):
        temp_c = self._zone_temps.get(position, self.cell.ambient_c)
        if position in self.tray:
            container = self.cell.containers[self.tray[position]]
            if container.temperature_c is not None:
                temp_c = max(temp_c, container.temperature_c)
        return temp_c

    def idle_block_readback(self):
        """Return current ordinary-mode block values where the model still tracks them."""
        if self.state != "idle":
            return None
        # The ordinary model initializes each block at ambient and does not carry
        # its final temperature forward after a thermal program.
        untracked_zones = {
            zone["zone"]
            for job in self.jobs.values()
            if job["command"] == "start_experiment"
            and job["finished_s"] is not None
            and job["finished_s"] > job["started_s"]
            for zone in job["parameters"]["arguments"]["zones"]
        }
        return {
            str(zone): None if zone in untracked_zones else round(self._zone_temps[zone], 2)
            for zone in self.POSITIONS
        }

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "purged_zones": sorted(self._purged_zones),
            "zone_temperatures_c": {str(z): round(self._zone_temps[z], 2) for z in self.POSITIONS},
            "safe_to_unload": {str(z): self._effective_zone_temp(z) <= MYA_SAFE_UNLOAD_C + 1e-6 for z in self.POSITIONS},
        }

    def accept(self, position, container):
        super().accept(position, container)
        if self.official_ops:
            self._purged_zones.discard(position)

    def release(self, position):
        if self.official_ops and position in self.tray:
            temp_c = self._effective_zone_temp(position)
            if temp_c > MYA_SAFE_UNLOAD_C + 1e-6:
                raise _resolve_facade("SynthesisError", SynthesisError)(
                    "TemperatureUnsafe",
                    f"zone {position} is at {temp_c:.1f} °C (above {MYA_SAFE_UNLOAD_C:.0f} °C safe limit)",
                    "run cool_down before unloading",
                    official=True,
                )
        cid = super().release(position)
        if self.official_ops:
            self._purged_zones.discard(position)
            self._zone_temps[position] = float(self.cell.ambient_c)
        return cid

    def check_zones(self, zones):
        lowest = -30.0 + 0.5 * (MYA_COOLANT_C - 5.0)
        seen, setpoints = set(), []
        for z, zone in enumerate(zones):
            if zone["zone"] in seen:
                raise dc.ValidationError(f"zones[{z}].zone", "each zone may appear once", "merge the programs")
            seen.add(zone["zone"])
            low, high = (-25.0, 175.0) if zone["control"] == "reaction" else (-30.0, 180.0)
            for i, step in enumerate(zone["steps"]):
                for key in ("temperature_from", "temperature_to"):
                    _resolve_facade("_range_check", _range_check)(f"zones[{z}].steps[{i}].{key}", step[key], max(low, lowest), high, "°C")
                    setpoints.append(step[key])
                if 0 < step["stirring"] < 100:
                    raise dc.ValidationError(f"zones[{z}].steps[{i}].stirring", "stirring must be 0 or 100 to 1000 rpm",
                                             "use 0 (off) or at least 100 rpm")
        if max(setpoints) - min(setpoints) > 200.0:
            raise dc.ValidationError("zones", "zone setpoints more than 200 K apart", "narrow the temperature spread")

    def plan(self, verb, args, settings):
        if verb in ("purge_inert_gas", "cool_down"):
            return _mya4_prep_plan(self, verb, args, MYA_INERT_PURGE_S, MYA_COOLDOWN_RATE_C_S)
        self.check_zones(args["zones"])
        containers = []
        for zone in args["zones"]:
            container = self.container(zone["zone"])
            if container.well.volume_ul <= 0:
                raise pc.StationError("InsufficientSample", f"vessel in zone {zone['zone']} is empty", "fill it")
            containers.append(container.id)
        duration = max(sum(step["duration"] for step in zone["steps"]) * 60.0 for zone in args["zones"])
        plan = {"containers": containers, "settings": settings, "args": args, "duration_s": duration,
                "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        return plan

    def _zone(self, zone, container, settings, total, stop, rng):
        thermal = MYA_THERMAL
        well = container.well
        props = SOLVENTS.get(_resolve_facade("dominant", dominant)(container.solvent) or "water")
        c_liquid = well.volume_ul * 1e-9 * props["density_kg_m3"] * props["cp_j_kg_k"]
        ambient = self.cell.ambient_c
        block = ambient
        liquid = container.temperature_c if container.temperature_c is not None else ambient
        rows, t = [], 0.0
        next_log = 0.0
        schedule, clock = [], 0.0
        for step in zone["steps"]:
            schedule.append((clock, clock + step["duration"] * 60.0, step))
            clock += step["duration"] * 60.0
        heat_rate = thermal["heater_w"] / (thermal["block_j_k"] + c_liquid)
        cool_rate = thermal["cooler_w"] / (thermal["block_j_k"] + c_liquid)
        while t < stop - 1e-9:
            h = min(MYA_STEP_S, stop - t)
            current = next((item for item in schedule if item[0] <= t < item[1]), None)
            if current is not None:
                begin, end, step = current
                frac = min(1.0, (t + h - begin) / (end - begin))
                setpoint = step["temperature_from"] + (step["temperature_to"] - step["temperature_from"]) * frac
                rpm = step["stirring"]
                ua = thermal["liquid_ua_w_k"] * (MYA_STIR["off"] + (1 - MYA_STIR["off"]) * _resolve_facade("sqrt", sqrt)(rpm / 1000.0))
                if zone["control"] == "reaction":
                    goal = setpoint + max(-settings["max_delta_t"], min(settings["max_delta_t"],
                                                                         (setpoint - liquid) * 4.0))
                else:
                    goal = setpoint
                move = goal - block
                block += max(-cool_rate * h, min(heat_rate * h, move))
            else:
                setpoint, rpm = None, 0.0
                ua = thermal["liquid_ua_w_k"] * MYA_STIR["off"]
                block = ambient + (block - ambient) * _resolve_facade("exp", exp)(-thermal["ambient_ua_w_k"] * h / thermal["block_j_k"])
            tau = c_liquid / ua
            after = block + (liquid - block) * _resolve_facade("exp", exp)(-h / tau)
            side_mult = MYA_UNPURGED_SIDE_MULT if (self.official_ops and zone["zone"] not in self._purged_zones) else 1.0
            if side_mult != 1.0:
                well = _resolve_facade("react", react)(well, h, (liquid + after) / 2, side_multiplier=side_mult)
            else:
                well = _resolve_facade("react", react)(well, h, (liquid + after) / 2)
            liquid, t = after, t + h
            if t >= next_log - 1e-9:
                rows.append({"time_s": round(t, 2), "block_c": round(block + rng.gauss(0, 0.05), 2),
                             "reaction_c": round(liquid + rng.gauss(0, 0.05), 2),
                             "setpoint_c": None if setpoint is None else round(setpoint, 2), "stirring_rpm": rpm})
                next_log += settings["storage_interval"]
        return well, liquid, rows

    def simulate(self, plan, stop_s=None):
        if plan.get("kind") in ("purge_inert_gas", "cool_down"):
            return _mya4_prep_simulate(self, plan, stop_s)
        settings, args = plan["settings"], plan["args"]
        stop = plan["duration_s"] if stop_s is None else min(stop_s, plan["duration_s"])
        wells, zones, zone_temps = {}, [], {}
        for zone in args["zones"]:
            container = self.cell.containers[self.tray[zone["zone"]]]
            rng = _resolve_facade("Random", Random)(f"{plan['job_rng']}:{zone['zone']}")
            well, liquid, rows = self._zone(zone, container, settings, plan["duration_s"], stop, rng)
            wells[container.id] = (well, liquid, None)
            zone_temps[zone["zone"]] = liquid
            zones.append({"zone": zone["zone"], "container_id": container.id, "control": zone["control"],
                          "log": _resolve_facade("_downsample", _downsample)(rows, 2000), "final_reaction_c": round(liquid, 2)})
        return {"wells": wells, "duration_s": stop, "_mya_temps": zone_temps,
                "result": {"zones": zones, "duration_s": round(stop, 3)}}

    def apply(self, outcome):
        super().apply(outcome)
        if self.official_ops:
            if "_mya_purged" in outcome:
                self._purged_zones = set(outcome["_mya_purged"])
            if "_mya_temps" in outcome:
                self._zone_temps.update(outcome["_mya_temps"])
