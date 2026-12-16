"""合成工作站的纯化站。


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
from math import erf, exp, sqrt
from random import Random

from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import device_commands as dc
from labdojo.simulator import labware as _labware
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state
from labdojo.simulator.synthesis.constants import (
    _resolve_facade,
    A, AB, R, S, SOLVENTS, SYNTHETIC, SynthesisError, _register, mix_solvents, molar_mass,
)
from labdojo.simulator.synthesis.runtime import (
    Station, _amounts, _downsample, _s, _selekt_prep_plan, _selekt_prep_simulate,
)


# ================================================================ CHEM-034 Biotage Selekt

SELEKT_SOURCE = ("Biotage Selekt user manual 416183-G (fractionation pp. 11-18) and technical specification PPS494; "
                 "tables in the simulation")
CARTRIDGES = {  # name: (column volume mL, default flow mL/min, load capacity g, chemistry)
    "Sfar Silica D 5g": (7.0, 12.0, 0.25, "normal"), "Sfar Silica D 10g": (15.0, 12.0, 0.5, "normal"),
    "Sfar Silica D 25g": (33.0, 25.0, 1.25, "normal"), "Sfar Silica D 50g": (66.0, 50.0, 2.5, "normal"),
    "Sfar Silica D 100g": (132.0, 100.0, 5.0, "normal"), "Sfar C18 D 12g": (17.0, 12.0, 0.12, "reversed")}
_register("selekt.cartridges", value=CARTRIDGES, unit="mL, mL/min, g", evidence="assumption",
          source=SELEKT_SOURCE + ": column volumes and capacities are simulation assumptions",
          affects="柱体积、默认流速、上样量")
_SYNTHESIS_CARRIER_FORMATS = _labware.family_carrier_formats("synthesis")
_SELEKT_RACK_FORMATS = (
    ("48x13x100 mm (9 mL)", "selekt_fraction_rack_9ml"),
    ("35x16x100 mm (14 mL)", "selekt_fraction_rack_14ml"),
    ("35x16x150 mm (22 mL)", "selekt_fraction_rack_22ml"),
    ("28x18x150 mm (27 mL)", "selekt_fraction_rack_27ml"),
    ("15x25x150 mm (45 mL)", "selekt_fraction_rack_45ml"),
    ("6x120 mL", "selekt_fraction_rack_120ml"),
    ("10x240 mL", "selekt_fraction_rack_240ml"),
    ("8x480 mL", "selekt_fraction_rack_480ml"),
)
RACKS = {
    rack_name: (
        _SYNTHESIS_CARRIER_FORMATS[fmt_name].well_count,
        _SYNTHESIS_CARRIER_FORMATS[fmt_name].well_capacity_ul / 1000.0,
    )
    for rack_name, fmt_name in _SELEKT_RACK_FORMATS
}
_register("selekt.racks", value=RACKS, unit="positions, mL", evidence="spec", source=SELEKT_SOURCE + ", manual p. 1",
          affects="馏分管数量与体积")
SELEKT_PLATES = _register("selekt.plate_number", value=300.0, unit="1", evidence="assumption",
                          source="plate number of a 20 µm Sfar cartridge (order of magnitude); per-instrument draw of "
                                 "a packing factor", affects="峰宽与分离度")
SELEKT_PACKING = _register("selekt.packing_factor", range=(0.8, 1.2), unit="1", evidence="assumption",
                           source="cartridge-to-cartridge packing quality, hidden draw", affects="峰宽")
SELEKT_PATH_CM = _register("selekt.uv_path_cm", value=0.1, unit="cm", evidence="assumption",
                           source="simulation settings: optical path 0.001 m", affects="紫外吸光度与饱和")
SELEKT_DWELL_ML = _register("selekt.dwell_volume_ml", value=3.0, unit="mL", evidence="assumption",
                            source="mixer and line volume between the pumps and the cartridge", affects="梯度延迟")
SELEKT_MAX_BAR = _register("selekt.cartridge_max_bar", value=20.0, unit="bar", evidence="assumption",
                           source=SELEKT_SOURCE + ": simulation pressure limit of 20 bar for every Sfar type", affects="超压拒绝运行")
SELEKT_SATURATION_AU = _register("selekt.uv_saturation_au", value=6.4, unit="AU", evidence="assumption",
                                 source="simulation settings: detector clip 0 to 6.4 AU", affects="强峰平顶")
SELEKT_SILICA = {A: (9.0, 12.0), R: (90.0, 12.0), AB: (22.0, 12.0), S: (27.0, 12.0),
                 "impurity_B": (10.0, 12.0), "degradant_C": (30.0, 12.0)}
_register("selekt.silica_retention", value=SELEKT_SILICA, unit="k0, S", evidence="assumption",
          source=SYNTHETIC + "; k = k0 exp(-S eps), eps the volume-weighted silica strength of the eluent (simulation biotage_selekt retention law)", affects="正相保留与洗脱顺序")
SOLVENT_UV = _register("selekt.solvent_uv", value={"au_at_cutoff": 1.0, "decay_nm": 8.0}, unit="AU, nm",
                       evidence="assumption", source="UV cutoff of a solvent: absorbance 1 AU (1 cm) at the cutoff, "
                                                     "exponential decay above it", affects="梯度基线漂移（如乙酸乙酯在 254 nm）")
SELEKT_PRIME_MIN_ML = _register("selekt.prime_min_volume_ml", value=10.0, unit="mL", evidence="assumption",
                                source=SELEKT_SOURCE + "; synthetic pump/mixer priming volume to clear gas before gradient",
                                affects="管路排气灌注达标阈值")
SELEKT_FLUSH_MIN_CV = _register("selekt.flush_min_cv", value=3.0, unit="CV", evidence="assumption",
                                source=SELEKT_SOURCE + "; synthetic column wash column volumes to clear retained residue",
                                affects="洗柱清除上轮残留达标阈值")
SELEKT_UNPRIMED_LAG_ML = _register("selekt.unprimed_lag_ml", value=4.0, unit="mL", evidence="assumption",
                                   source="synthetic extra fluidic dwell/lag volume from unprimed lines on Biotage Selekt",
                                   affects="未排气灌注时的初期梯度滞后与峰延后")
SELEKT_UNPRIMED_SIGMA = _register("selekt.unprimed_sigma_factor", value=1.45, unit="1", evidence="assumption",
                                  source="synthetic bubble-induced chromatographic band broadening multiplier when unprimed",
                                  affects="未排气灌注时的气泡展宽")


def gaussian_cdf(x):
    return 0.5 * (1 + _resolve_facade("erf", erf)(x / _resolve_facade("sqrt", sqrt)(2)))


class Selekt(Station):
    LINEAGE_OP = "fractionate"
    LINEAGE_VESSELS = ()
    KEY = "biotage_selekt"
    DEFAULT_ID = "selekt"
    CHEM_ID = "CHEM-034"
    LABEL = "Biotage Selekt flash chromatography system"
    POSITIONS = ("sample",) + tuple(range(1, 145))
    FORMATS = ("selekt_samplet", "selekt_load_vial")
    CANCEL = True
    FIDELITY = {"note": "Sfar 柱上的梯度洗脱：正相按溶剂强度 eps 的指数保留，C18 按分析模块的线性溶剂强度保留；双波长紫外检测与阈值触发收集，馏分进入全局样品状态。柱表、架表和设置范围按上游与厂商资料；塔板数、光程、溶剂紫外背景为仿真假设。",
                "source": "https://www.biotage.com/products/selekt-flash-chromatography-system"}
    SEGMENT = {"length_cv": _s("number", "segment length", unit="CV", minimum=0.1, maximum=100.0, evidence="assumption",
                               source=SELEKT_SOURCE + "; segment length range chosen by this project", affects="梯度长度"),
               "start_b": _s("number", "%B at the segment start", unit="%", minimum=0.0, maximum=100.0, evidence="spec",
                             source=SELEKT_SOURCE, affects="洗脱强度"),
               "end_b": _s("number", "%B at the segment end", unit="%", minimum=0.0, maximum=100.0, evidence="spec",
                           source=SELEKT_SOURCE, affects="洗脱强度")}
    SETTINGS = {
        "cartridge": _s("string", "installed cartridge", enum=list(CARTRIDGES), default="Sfar Silica D 10g",
                        evidence="spec", source=SELEKT_SOURCE, affects="柱体积、容量、正相或反相"),
        "flow_rate": _s("integer", "flow rate", unit="mL/min", minimum=1, maximum=300, default=12, evidence="spec",
                        source=SELEKT_SOURCE + ": 1 to 300 mL/min in 1 mL/min steps", affects="运行时间与压力"),
        "solvent_a": _s("string", "weak solvent A", enum=sorted(n for n, p in SOLVENTS.items() if p["eps0_silica"] is not None),
                        default="heptane", evidence="spec", source=SELEKT_SOURCE + ": Solvent Administration",
                        affects="洗脱强度"),
        "solvent_b": _s("string", "strong solvent B", enum=sorted(n for n, p in SOLVENTS.items() if p["eps0_silica"] is not None),
                        default="ethyl_acetate", evidence="spec", source=SELEKT_SOURCE, affects="洗脱强度与紫外背景"),
        "gradient": _s("records", "gradient segments in column volumes", fields=SEGMENT, min_items=1, max_items=10,
                       default=[{"length_cv": 1.0, "start_b": 5.0, "end_b": 5.0},
                                {"length_cv": 10.0, "start_b": 5.0, "end_b": 50.0},
                                {"length_cv": 2.0, "start_b": 50.0, "end_b": 50.0}],
                       evidence="spec", source=SELEKT_SOURCE + ": up to 10 segments; default 5 % for 1 CV, 5 to 50 % "
                                                               "over 10 CV, 50 % for 2 CV", affects="保留与分离"),
        "equilibration": _s("number", "equilibration before the load", unit="CV", minimum=0.0, maximum=10.0,
                            default=3.0, evidence="spec", source=SELEKT_SOURCE + ": 3 CV equilibration",
                            affects="运行时间与溶剂用量"),
        "uv1_wavelength": _s("number", "UV channel 1", unit="nm", minimum=200.0, maximum=400.0, default=254.0,
                             evidence="spec", source=SELEKT_SOURCE, affects="检测与触发"),
        "uv2_wavelength": _s("number", "UV channel 2", unit="nm", minimum=200.0, maximum=400.0, default=280.0,
                             evidence="spec", source=SELEKT_SOURCE, affects="检测与触发"),
        "collection": _s("string", "fractionation: threshold (UV-triggered), all, or none", enum=["threshold", "all", "none"],
                         default="threshold", evidence="spec", source=SELEKT_SOURCE + ", collection modes",
                         affects="哪些洗脱液进入馏分管"),
        "threshold": _s("number", "UV threshold for collection (either channel)", unit="mAU", minimum=1.0,
                        maximum=6400.0, default=20.0, evidence="spec", source=SELEKT_SOURCE, affects="触发收集"),
        "max_fraction_volume": _s("number", "largest volume per tube", unit="mL", minimum=0.1, maximum=480.0,
                                  default=9.0, evidence="spec", source=SELEKT_SOURCE, affects="馏分切分"),
        "rack": _s("string", "rack type (all three racks)", enum=list(RACKS), default="48x13x100 mm (9 mL)",
                   evidence="spec", source=SELEKT_SOURCE, affects="馏分管数量与体积"),
    }
    COMMANDS = {"start_run": {"arguments": {}, "description": "equilibrate the cartridge, load the sample at position "
                                                             "'sample', run the gradient, monitor both UV channels and "
                                                             "collect fractions into the next free rack positions"}}
    OFFICIAL_OPS_COMMANDS = {
        "prime_lines": {
            "arguments": {
                "volume_ml": _s("number", "pump/mixer priming volume", unit="mL", minimum=1.0, maximum=100.0,
                                default=15.0, required=False, evidence="assumption", source=SELEKT_SOURCE,
                                affects="排气灌注体积"),
                "flow_rate": _s("integer", "priming flow rate", unit="mL/min", minimum=1, maximum=300,
                                default=30, required=False, evidence="spec", source=SELEKT_SOURCE,
                                affects="排气灌注耗时"),
            },
            "description": "prime solvent lines to waste to clear air before running a gradient",
        },
        "flush_column": {
            "arguments": {
                "column_volumes": _s("number", "column flush volume in CVs", unit="CV", minimum=0.5, maximum=20.0,
                                     default=5.0, required=False, evidence="assumption", source=SELEKT_SOURCE,
                                     affects="洗柱清除残余量"),
                "flow_rate": _s("integer", "flush flow rate", unit="mL/min", minimum=1, maximum=300,
                                default=25, required=False, evidence="spec", source=SELEKT_SOURCE,
                                affects="洗柱耗时"),
            },
            "description": "flush the cartridge with clean solvent to remove retained carryover before reuse",
        },
    }
    RESULTS = {
        "chromatogram": "detector trace, at most 1500 points",
        "chromatogram[].time_min": "time since the load (min)",
        "chromatogram[].volume_ml": "eluted volume since the load (mL)",
        "chromatogram[].percent_b": "solvent B at the detector (%)",
        "chromatogram[].uv1_mau": "UV channel 1 after the auto-zero (mAU)",
        "chromatogram[].uv2_mau": "UV channel 2 after the auto-zero (mAU)",
        "fractions": "collected tubes",
        "fractions[].fraction": "fraction number",
        "fractions[].position": "rack position",
        "fractions[].container_id": "fraction tube",
        "fractions[].start_ml": "start of the fraction (eluted mL since the load)",
        "fractions[].end_ml": "end of the fraction (mL)",
        "fractions[].volume_ml": "volume (mL)",
        "fractions[].max_uv_mau": "largest reading of either channel in the fraction (mAU)",
        "max_pressure_bar": "highest system pressure (bar)",
        "column_volume_ml": "column volume of the cartridge (mL)",
        "solvent_used_ml": "solvent consumed",
        "solvent_used_ml.a": "solvent A (mL)",
        "solvent_used_ml.b": "solvent B (mL)",
        "duration_s": "run time (s)",
    }
    MANUAL = {
        "purpose": "Preparative purification of reaction mixtures by gradient flash chromatography with UV-triggered "
                   "fraction collection.",
        "principle": "On silica, retention falls as the strong solvent B raises the eluent strength (eps); on C18, as "
                     "the organic fraction rises. A compound elutes when the gradient has weakened its retention; "
                     "band width grows with retention and with overloading beyond the cartridge capacity. The UV "
                     "channels are zeroed at the start; a solvent absorbing near its UV cutoff (ethyl acetate below "
                     "about 256 nm) raises the baseline as %B rises. In threshold mode a tube collects while either "
                     "channel exceeds the threshold; a new tube starts at max_fraction_volume or when the signal "
                     "falls below it.",
        "operation": "Load a Samplet (dry load) or a liquid sample at position 'sample', choose cartridge, solvents, "
                     "gradient, wavelengths and fractionation, then start_run. Fractions fill the next free rack "
                     "positions; unload them for analysis.",
        "preconditions": ["a sample at position 'sample'", "C18 cartridges need water as A and acetonitrile or "
                          "methanol as B; silica cartridges need non-aqueous solvents", "pressure at most 20 bar",
                          "max_fraction_volume within the tube volume of the rack", "enough free rack positions"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._packing = self._draw.uniform(*SELEKT_PACKING)
        self._lines_primed = False
        self._primed_ml = 0.0
        self._column_residue = {}
        self._column_clean = True
        self._flushed_cv = 0.0

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {"lines_primed": self._lines_primed, "primed_ml": round(self._primed_ml, 3),
                "column_clean": self._column_clean, "flushed_cv": round(self._flushed_cv, 3)}

    def draws(self):
        return {"packing_factor": self._packing}

    def check_settings(self, settings):
        reversed_phase = CARTRIDGES[settings["cartridge"]][3] == "reversed"
        if reversed_phase and (settings["solvent_a"] != "water" or settings["solvent_b"] not in ("acetonitrile", "methanol")):
            raise dc.ValidationError("solvent_a", "a C18 cartridge needs water as A and acetonitrile or methanol as B",
                                     "set solvent_a water and solvent_b acetonitrile")
        if not reversed_phase and "water" in (settings["solvent_a"], settings["solvent_b"]):
            raise dc.ValidationError("solvent_a", "silica cartridges do not take water", "choose non-aqueous solvents")
        if settings["max_fraction_volume"] > RACKS[settings["rack"]][1]:
            raise dc.ValidationError("max_fraction_volume", "larger than the tubes of the rack",
                                     f"use at most {RACKS[settings['rack']][1]} mL")

    def _strength(self, settings, phi):
        a, b = SOLVENTS[settings["solvent_a"]], SOLVENTS[settings["solvent_b"]]
        return a["eps0_silica"] * (1 - phi) + b["eps0_silica"] * phi

    def _k(self, name, settings, phi):
        if CARTRIDGES[settings["cartridge"]][3] == "reversed":
            props = ad.SMALL_MOLECULES.get(name)
            if props is None:
                return None
            scale = 1.0 if settings["solvent_b"] == "acetonitrile" else 0.8
            return 10 ** (props["log_kw"] - props["solvent_strength_s"] * phi * scale)
        if name not in SELEKT_SILICA:
            return None
        k0, s = SELEKT_SILICA[name]
        return k0 * _resolve_facade("exp", exp)(-s * self._strength(settings, phi))

    @staticmethod
    def _phi(segments, cv, volume):
        """%B / 100 delivered at gradient volume (mL since the load)."""
        if volume <= 0:
            return segments[0]["start_b"] / 100.0
        used = 0.0
        for seg in segments:
            length = seg["length_cv"] * cv
            if volume <= used + length:
                return (seg["start_b"] + (seg["end_b"] - seg["start_b"]) * (volume - used) / length) / 100.0
            used += length
        return segments[-1]["end_b"] / 100.0

    def plan(self, verb, args, settings):
        if verb in ("prime_lines", "flush_column"):
            return _selekt_prep_plan(verb, args, settings, CARTRIDGES)
        sample = self.container("sample")
        if not sample.well.components:
            raise pc.StationError("InsufficientSample", "the sample holds nothing to purify", "load a sample")
        cv, default_flow, capacity_g, chemistry = CARTRIDGES[settings["cartridge"]]
        viscosity = max(SOLVENTS[settings["solvent_a"]]["viscosity_mpa_s"], SOLVENTS[settings["solvent_b"]]["viscosity_mpa_s"])
        resistance = SELEKT_MAX_BAR / (3.5 * default_flow * 0.43)
        pressure = settings["flow_rate"] * resistance * viscosity
        if pressure > SELEKT_MAX_BAR:
            raise _resolve_facade("SynthesisError", SynthesisError)("PressureLimitExceeded", f"the cartridge would reach {pressure:.1f} bar",
                                 f"lower the flow (default {default_flow:g} mL/min)")
        free = [p for p in self.POSITIONS[1:3 * RACKS[settings["rack"]][0] + 1] if p not in self.tray]
        plan = {"containers": [sample.id], "settings": settings, "pressure_bar": pressure, "free": free,
                "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        if plan["outcome"].get("overflow"):
            raise pc.StationError("CapacityExceeded", "not enough free rack positions for the fractions",
                                  "unload fractions or raise max_fraction_volume")
        return plan

    def simulate(self, plan, stop_s=None):
        if plan.get("kind") in ("prime_lines", "flush_column"):
            return _selekt_prep_simulate(self, plan, stop_s, SELEKT_PRIME_MIN_ML, SELEKT_FLUSH_MIN_CV)
        cell, settings = self.cell, plan["settings"]
        rng = _resolve_facade("Random", Random)(plan["job_rng"])
        sample = cell.containers[self.tray["sample"]]
        cv, _, capacity_g, chemistry = CARTRIDGES[settings["cartridge"]]
        flow = float(settings["flow_rate"])
        segments = settings["gradient"]
        gradient_ml = sum(seg["length_cv"] for seg in segments) * cv
        equil_s = settings["equilibration"] * cv / flow * 60.0
        run_ml = gradient_ml
        total_s = equil_s + run_ml / flow * 60.0
        stop = total_s if stop_s is None else min(stop_s, total_s)
        eluted_ml = max(0.0, (stop - equil_s) / 60.0 * flow)
        amounts = _resolve_facade("_amounts", _amounts)(sample.well)
        carryover = dict(self._column_residue) if self.official_ops else {}
        unprimed = self.official_ops and not self._lines_primed
        dwell_ml = SELEKT_DWELL_ML + (SELEKT_UNPRIMED_LAG_ML if unprimed else 0.0)
        sigma_mult = SELEKT_UNPRIMED_SIGMA if unprimed else 1.0
        load_mg = sum(amount * molar_mass(name) * 1e-6 for name, amount in amounts.items())
        overload = max(1.0, load_mg / (capacity_g * 1000.0))
        load_ml = sample.well.volume_ul / 1000.0 if sample.format == "selekt_load_vial" else 0.05 * cv
        plates = SELEKT_PLATES * self._packing
        combined = {name: amounts.get(name, 0.0) + carryover.get(name, 0.0)
                    for name in sorted(set(amounts) | set(carryover))}
        bands = []
        for name, amount in sorted(combined.items()):
            if amount <= 0:
                continue
            k_init = self._k(name, settings, self._phi(segments, cv, 0.0))
            if k_init is None:
                bands.append((name, amount, None, None))
                continue
            x, volume, dv = 0.0, 0.0, cv / 400.0
            k = k_init
            while volume < run_ml + 50 * cv:
                phi = self._phi(segments, cv, volume - dwell_ml - x * cv)
                k = self._k(name, settings, phi)
                x += dv / (cv * (1 + k))
                volume += dv
                if x >= 1.0:
                    break
                if volume > run_ml and k > 1e3:
                    volume = float("inf")
                    break
            sigma = _resolve_facade("sqrt", sqrt)((cv * (1 + k) / _resolve_facade("sqrt", sqrt)(plates) * overload) ** 2 + (load_ml / (1 + k_init)) ** 2 / 12.0) * sigma_mult
            bands.append((name, amount, volume, sigma))
        dt_ml = max(flow / 60.0 * 0.5, run_ml / 1500.0)
        points, volume = [], 0.0
        wavelengths = (settings["uv1_wavelength"], settings["uv2_wavelength"])
        base_phi = self._phi(segments, cv, -dwell_ml - cv)

        def solvent_au(wavelength, phi):
            out = 0.0
            for share, solvent in ((1 - phi, settings["solvent_a"]), (phi, settings["solvent_b"])):
                cutoff = SOLVENTS[solvent]["uv_cutoff_nm"]
                out += share * SOLVENT_UV["au_at_cutoff"] * _resolve_facade("exp", exp)(-(wavelength - cutoff) / SOLVENT_UV["decay_nm"]) \
                    * SELEKT_PATH_CM
            return min(out, SELEKT_SATURATION_AU)

        zero = [solvent_au(w, base_phi) for w in wavelengths]
        while volume <= eluted_ml + 1e-9:
            phi = self._phi(segments, cv, volume - dwell_ml - cv)
            signal = []
            for w, z in zip(wavelengths, zero):
                total = solvent_au(w, phi)
                for name, amount, vr, sigma in bands:
                    if vr is None or vr == float("inf"):
                        continue
                    density = _resolve_facade("exp", exp)(-0.5 * ((volume - vr) / sigma) ** 2) / (_resolve_facade("sqrt", sqrt)(2 * 3.141592653589793) * sigma)
                    total += ad.uv_extinction(ad.SMALL_MOLECULES[name], w) * SELEKT_PATH_CM * amount * 1e-9 * density * 1000.0
                reading = min(total, SELEKT_SATURATION_AU) - z
                signal.append(round(1000.0 * reading + rng.gauss(0, 0.3), 2))
            points.append({"time_min": round(volume / flow, 4), "volume_ml": round(volume, 3),
                           "percent_b": round(100 * phi, 2), "uv1_mau": signal[0], "uv2_mau": signal[1]})
            volume += dt_ml
        # fractionation on the trace: a tube collects while the trigger holds and is changed at max_fraction_volume
        fractions, current = [], None
        limit = settings["max_fraction_volume"]
        for point in points:
            v_lo, v_hi = point["volume_ml"], min(eluted_ml, point["volume_ml"] + dt_ml)
            if v_hi <= v_lo:
                continue
            high = max(point["uv1_mau"], point["uv2_mau"])
            collect = settings["collection"] == "all" or (settings["collection"] == "threshold"
                                                          and high >= settings["threshold"])
            if not collect:
                if current is not None:
                    fractions.append(current)
                    current = None
                continue
            v = v_lo
            while v < v_hi - 1e-12:
                if current is None:
                    current = {"start": v, "end": v, "max": high}
                room = limit - (current["end"] - current["start"])
                take = min(room, v_hi - v)
                current["end"] = v + take
                current["max"] = max(current["max"], high)
                v += take
                if current["end"] - current["start"] >= limit - 1e-9:
                    fractions.append(current)
                    current = None
        if current is not None:
            fractions.append(current)
        overflow = len(fractions) > len(plan["free"])
        new, records = {}, []
        collected = {name: 0.0 for name, *_ in bands}
        collected_ml = 0.0
        for number, (frac, position) in enumerate(zip(fractions, plan["free"]), 1):
            comps = {}
            for name, amount, vr, sigma in bands:
                if vr is None or vr == float("inf"):
                    continue
                part = amount * (_resolve_facade("gaussian_cdf", gaussian_cdf)((frac["end"] - vr) / sigma) - _resolve_facade("gaussian_cdf", gaussian_cdf)((frac["start"] - vr) / sigma))
                if part > 0:
                    comps[name] = part
                    collected[name] += part
            vol_ml = frac["end"] - frac["start"]
            collected_ml += vol_ml
            mid_phi = self._phi(segments, cv, (frac["start"] + frac["end"]) / 2 - dwell_ml - cv)
            solvent = _resolve_facade("mix_solvents", mix_solvents)([(1 - mid_phi, {settings["solvent_a"]: 1.0}), (mid_phi, {settings["solvent_b"]: 1.0})])
            well = _resolve_facade("Well", Well)(vol_ml * 1000.0, 0.0, components=sample_state.components(comps))
            new[position] = ("fraction_tube", well, cell.ambient_c, solvent, f"fraction {number}")
            records.append({"fraction": number, "position": position, "start_ml": round(frac["start"], 3),
                            "end_ml": round(frac["end"], 3), "volume_ml": round(vol_ml, 3),
                            "max_uv_mau": round(frac["max"], 2)})
        waste, cartridge, next_residue = {}, {}, {}
        for name, amount, vr, sigma in bands:
            carry_amt = carryover.get(name, 0.0)
            if vr is None or vr == float("inf"):
                rem = amount
            else:
                eluted = amount * _resolve_facade("gaussian_cdf", gaussian_cdf)((eluted_ml - vr) / sigma)
                waste[name] = max(0.0, eluted - collected[name])
                rem = max(0.0, amount - eluted)
            if rem > 1e-12:
                next_residue[name] = rem
            cartridge[name] = rem - carry_amt
        equil_ml = settings["equilibration"] * cv * min(1.0, stop / equil_s) if equil_s > 0 else 0.0
        solvent_ml = equil_ml + eluted_ml
        used_b = base_phi * equil_ml + sum(self._phi(segments, cv, (i + 0.5) * eluted_ml / 400.0) for i in range(400)) \
            * eluted_ml / 400.0
        load_ul = sample.well.volume_ul if sample.format == "selekt_load_vial" else 0.0
        liquid_waste = (solvent_ml - collected_ml) * 1000.0 + load_ul
        empty = _resolve_facade("replace", replace)(sample.well, volume_ul=0.0, components=sample_state.EMPTY)
        result = {"chromatogram": _resolve_facade("_downsample", _downsample)(points, 1500), "fractions": records,
                  "max_pressure_bar": round(plan["pressure_bar"] + rng.gauss(0, 0.05), 2), "column_volume_ml": cv,
                  "solvent_used_ml": {"a": round(solvent_ml - used_b, 2), "b": round(used_b, 2)},
                  "duration_s": round(stop, 3)}
        return {"wells": {sample.id: (empty, None, None)}, "new": new, "overflow": overflow,
                "ledger": {"waste": (waste, liquid_waste), "cartridge": (cartridge, 0.0),
                           "supplied": ({}, solvent_ml * 1000.0)},
                "duration_s": round(stop, 6), "result": result, "_next_residue": next_residue,
                "truth": {"bands": {name: {"retention_ml": vr, "sigma_ml": sigma} for name, _, vr, sigma in bands},
                          "overload": overload}}

    def apply(self, outcome):
        super().apply(outcome)
        if self.official_ops:
            if "_selekt_prime" in outcome:
                self._primed_ml, self._lines_primed = outcome["_selekt_prime"]
            elif "_selekt_flush" in outcome:
                self._column_residue, self._column_clean, self._flushed_cv = outcome["_selekt_flush"]
            elif "_next_residue" in outcome:
                self._column_residue = dict(outcome["_next_residue"])
                self._column_clean = not self._column_residue
                self._flushed_cv = 0.0
        for item in outcome["result"].get("fractions", ()):
            item["container_id"] = self.tray[item["position"]]
