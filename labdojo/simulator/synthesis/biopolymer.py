"""合成工作站的通用聚合物站。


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
from math import exp, log
from random import Random

from labdojo.simulator import device_commands as dc
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state
from labdojo.simulator.synthesis.constants import (
    _resolve_facade,
    MAX_LENGTH, PEPTIDE_SIDE, RESIN, R_GAS, SUPPORT, SYNTHETIC, SynthesisError, _register, _set, oligo,
    peptide, spec,
)
from labdojo.simulator.synthesis.runtime import (
    Station, _s,
)

# Standalone official_ops parameter evidence table (excluded from synthesis_devices.PARAMETERS).
OFFICIAL_OPS_EVIDENCE = {
    "libertyblue.official_ops.min_prime_ml": {"value": 4.0, "unit": "mL", "evidence": "assumption", "source": "CEM Liberty Blue 2.0 manifold prime threshold of this project", "affects": "试剂管路排气达标阈值"},
    "libertyblue.official_ops.min_purge_s": {"value": 45.0, "unit": "s", "evidence": "assumption", "source": "CEM Liberty Blue 2.0 inert nitrogen purge threshold of this project", "affects": "氮气吹扫达标阈值"},
    "libertyblue.official_ops.min_calibrate_s": {"value": 30.0, "unit": "s", "evidence": "assumption", "source": "CEM Liberty Blue 2.0 microwave calibration threshold of this project", "affects": "微波校准达标阈值"},
    "libertyblue.official_ops.min_clean_ml": {"value": 20.0, "unit": "mL", "evidence": "assumption", "source": "CEM Liberty Blue 2.0 vessel DMF wash threshold of this project", "affects": "反应管清洗彻底阈值"},
    "libertyblue.official_ops.mw_temp_offset_c": {"range": (8.0, 15.0), "unit": "°C", "evidence": "assumption", "source": "hidden uncalibrated microwave temperature deficit (S2 evaluator only)", "affects": "未校准微波时有效温控偏低与热点副反应"},
    "libertyblue.official_ops.unprimed_delivery_factor": {"range": (0.50, 0.68), "unit": "1", "evidence": "assumption", "source": "hidden unprimed reagent line air-slug delivery deficit (S2 evaluator only)", "affects": "未预充时真实氨基酸送液过量折扣"},
    "libertyblue.official_ops.oxygen_side_multiplier": {"range": (3.5, 6.0), "unit": "1", "evidence": "assumption", "source": "hidden unpurged oxygen/moisture side-reaction multiplier (S2 evaluator only)", "affects": "未氮气吹扫时高温副反应倍增与脱保护折扣"},
    "libertyblue.official_ops.residue_fraction": {"value": 0.015, "unit": "1", "evidence": "assumption", "source": "fractional peptide product retained on uncleaned vessel wall", "affects": "未清管连续合成时的序列残留交叉污染"},
    "oligosynt.official_ops.min_prime_ml": {"value": 4.0, "unit": "mL", "evidence": "assumption", "source": "Cytiva AKTA oligosynt phosphoramidite line prime threshold of this project", "affects": "亚磷酰胺管路预充达标阈值"},
    "oligosynt.official_ops.min_flush_cv": {"value": 5.0, "unit": "CV", "evidence": "assumption", "source": "Cytiva AKTA oligosynt anhydrous acetonitrile flush threshold of this project", "affects": "无水乙腈除水冲洗达标阈值"},
    "oligosynt.official_ops.min_pressure_test_s": {"value": 20.0, "unit": "s", "evidence": "assumption", "source": "Cytiva AKTA oligosynt column pressure verification threshold of this project", "affects": "柱压测试通过时长阈值"},
    "oligosynt.official_ops.moisture_ppm": {"range": (120.0, 260.0), "unit": "ppm", "evidence": "assumption", "source": "hidden initial fluidic moisture drift before anhydrous flush (S2 evaluator only)", "affects": "未除水冲洗时偶联下跌与 n-1 缺失升高"},
    "oligosynt.official_ops.unprimed_eq_factor": {"range": (0.35, 0.52), "unit": "1", "evidence": "assumption", "source": "hidden unprimed amidite line dead-volume delivery factor (S2 evaluator only)", "affects": "未预充时单体有效过量折扣与偶联率下跌"},
    "oligosynt.official_ops.untested_pressure_offset_bar": {"value": 1.8, "unit": "bar", "evidence": "assumption", "source": "additional column resistance bias prior to pressure verification", "affects": "未做柱压测试时的附加系统压降"},
}


# ================================================================ CHEM-022 CEM Liberty Blue 2.0

LB_SOURCE = ("CEM Liberty 2.0 series brochure B177v2 (27 amino acid positions, 4 external reagents, 0.005 to 5 mmol, "
             "cycles under 4 min)")
LB_METHOD = ("standard CEM microwave method: deprotection 1 min at 90 °C, coupling 2 min at 90 °C (Collins et al., "
             "Org. Lett. 16 (2014) 940-943); ranges chosen by this project, not checked against the Liberty Blue software")
LB_KINETICS = _register("libertyblue.kinetics", value={"kd_90c_per_s": 0.167, "ea_d_kj": 50.0, "kc_90c_per_s": 0.052,
                                                       "ea_c_kj": 60.0, "eq_ref": 5.0, "k_side_90c_per_s": 1.0e-5,
                                                       "ea_side_kj": 120.0},
                        unit="1/s, kJ/mol", evidence="assumption",
                        source=SYNTHETIC + "; first-order Arrhenius deprotection and pseudo-first-order coupling in "
                                           "amino acid excess in the simulation",
                        affects="每循环脱保护与偶联完成度、高温副反应")
LB_AGGREGATION = _register("libertyblue.aggregation", value={"onset_residues": (8, 14), "factor": (0.10, 0.30),
                                                             "position_sd": 0.3},
                           unit="residues, 1, ln", evidence="assumption",
                           source="on-resin aggregation slows couplings beyond a chain length (difficult sequences); "
                                  "heating relieves it; per-cell hidden draws of the onset, the factor and a log-normal "
                                  "per-length difficulty", affects="逐残基偶联效率与缺失序列分布")
LB_OVERHEAD = _register("libertyblue.step_overhead_s", value={"deliver": 20.0, "drain": 10.0, "wash": 20.0}, unit="s",
                        evidence="assumption", source="fluidics times per step (cycle about 4 min at 0.1 mmol, B177v2)",
                        affects="循环时长")
LB_VOLUMES = _register("libertyblue.volumes_ml_per_mmol", value={"amino_acid_m": 0.2, "activator": 4.0,
                                                                 "activator_base": 2.0, "deprotection": 40.0,
                                                                 "wash": 30.0},
                       unit="mol/L, mL/mmol", evidence="assumption",
                       source="amino acid 0.2 M at the set excess; other reagent and wash volumes proportional to the "
                              "scale (about 4 mL deprotection and 3 mL per wash at 0.1 mmol)", affects="试剂消耗")

class LibertyBlue(Station):
    LINEAGE_VESSELS = ("reaction_vessel",)
    KEY = "cem_libertyblue"
    DEFAULT_ID = "liberty"
    CHEM_ID = "CHEM-022"
    LABEL = "CEM Liberty Blue 2.0 automated microwave peptide synthesizer"
    POSITIONS = ("reaction_vessel", "amino_acid_X", "activator", "activator_base", "deprotection", "main_wash")
    FORMATS = ("lb_reaction_vessel", "lb_reagent_bottle")
    CANCEL = True
    FIDELITY = {"note": "每循环脱保护、洗涤、偶联、洗涤；脱保护和偶联的完成度按 Arrhenius 速率随微波温度和时间变化，未偶联或未脱保护的链成为缺失序列。通用多肽由中性残基 X 组成，只以长度命名；动力学、聚集与逐残基难度为仿真假设。",
                "source": "https://cem.com/liberty-blue-2"}
    SETTINGS = {
        "deprotection_temperature": _s("number", "microwave temperature of the deprotection step", unit="°C",
                                       minimum=25.0, maximum=90.0, default=90.0, evidence="assumption",
                                       source=LB_METHOD, affects="脱保护完成度"),
        "deprotection_time": _s("number", "deprotection time", unit="s", minimum=10.0, maximum=1800.0, default=60.0,
                                evidence="assumption", source=LB_METHOD, affects="脱保护完成度与循环时长"),
        "coupling_temperature": _s("number", "microwave temperature of the coupling step", unit="°C", minimum=25.0,
                                   maximum=90.0, default=90.0, evidence="assumption", source=LB_METHOD,
                                   affects="偶联完成度、聚集缓解"),
        "coupling_time": _s("number", "coupling time", unit="s", minimum=30.0, maximum=3600.0, default=120.0,
                            evidence="assumption", source=LB_METHOD, affects="偶联完成度与循环时长"),
        "amino_acid_excess": _s("number", "amino acid equivalents per coupling relative to the scale", unit="eq",
                                minimum=2.0, maximum=10.0, default=5.0, evidence="assumption",
                                source=LB_METHOD + "; 5 equivalents at 0.2 M", affects="偶联速率与试剂消耗"),
        "washes": _s("integer", "washes after each deprotection and coupling", minimum=1, maximum=10, default=4,
                     evidence="assumption", source="CEM standard methods; range chosen by this project",
                     affects="洗涤溶剂消耗与时长"),
        "final_deprotection": _s("boolean", "remove the last protecting group at the end", enum=[True, False],
                                 default=True, evidence="assumption", source=LB_METHOD, affects="末次脱保护"),
    }
    COMMANDS = {"start_synthesis": {
        "arguments": {"sequence": spec("string", "the peptide as a string of the neutral residue letter X, 2 to 60 "
                                                 "residues (all residues are alike, so the order does not matter)"),
                      "scale": _s("number", "synthesis scale", unit="mmol", minimum=0.005, maximum=5.0, default=0.1,
                                  evidence="spec", source=LB_SOURCE, affects="试剂体积与真实过量"),
                      "double_couple": spec("number_list", "chain lengths (1 = first residue) coupled twice",
                                            minimum=1, maximum=60, min_items=0, max_items=60, default=[])},
        "description": "for each residue: deprotect, wash, deliver amino acid, activator and base, couple under "
                       "microwave heating, wash; the peptide stays on the resin in the reaction vessel"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_hood": {"arguments": {}, "allow_faulted": True,
                      "description": "open the microwave cavity protective hood for vessel access"},
        "close_hood": {"arguments": {}, "allow_faulted": True,
                       "description": "close and interlock the protective hood before fluidics or microwave steps"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "prime_reagents": {
            "arguments": {"volume_ml": _s("number", "total reagent line priming volume", unit="mL", minimum=0.5,
                                          maximum=30.0, default=5.0, required=False, evidence="assumption",
                                          source=LB_SOURCE, affects="管路排气与真实氨基酸送液量")},
            "description": "prime amino acid and activator reagent lines to displace air bubbles before synthesis",
        },
        "purge_nitrogen": {
            "arguments": {"duration_s": _s("number", "inert nitrogen manifold purge duration", unit="s", minimum=10.0,
                                           maximum=600.0, default=60.0, required=False, evidence="assumption",
                                           source=LB_SOURCE, affects="惰性气氛置换与副反应抑制")},
            "description": "purge the manifold and reaction vessel with dry nitrogen to remove moisture and oxygen",
        },
        "calibrate_microwave": {
            "arguments": {"duration_s": _s("number", "fiber-optic temperature and microwave calibration duration",
                                           unit="s", minimum=10.0, maximum=300.0, default=45.0, required=False,
                                           evidence="assumption", source=LB_METHOD, affects="微波温控准确度")},
            "description": "calibrate the microwave power and fiber-optic temperature probe before synthesis",
        },
        "clean_vessel": {
            "arguments": {"cycles": _s("integer", "number of DMF vessel wash cycles", minimum=1, maximum=10,
                                       default=3, required=False, evidence="assumption", source=LB_METHOD,
                                       affects="反应管残留多肽清除"),
                          "wash_ml": _s("number", "wash solvent volume per cycle", unit="mL", minimum=2.0,
                                        maximum=50.0, default=10.0, required=False, evidence="assumption",
                                        source=LB_METHOD, affects="洗管溶剂消耗与残留清除")},
            "description": "wash the reaction vessel to clear residual peptide carryover between runs",
        },
    }
    RESULTS = {
        "cycles": "one entry per residue coupling",
        "cycles[].cycle": "cycle number",
        "cycles[].residue": "position of the residue added (1 = first on the resin)",
        "cycles[].couplings": "1 or 2 (double coupling)",
        "cycles[].deprotection_temperature_c": "highest temperature of the deprotection step (°C)",
        "cycles[].coupling_temperature_c": "highest temperature of the coupling step (°C)",
        "cycles[].duration_s": "cycle time (s)",
        "reagents_used_ml": "volume drawn per position",
        "reagents_used_ml.amino_acid_X": "amino acid solution (mL)",
        "reagents_used_ml.activator": "activator solution (mL)",
        "reagents_used_ml.activator_base": "activator base (mL)",
        "reagents_used_ml.deprotection": "deprotection solution (mL)",
        "reagents_used_ml.main_wash": "wash solvent (mL)",
        "sequence_length": "residues of the method",
        "scale_mmol": "scale of the method",
        "completed_residues": "residues coupled before the run ended",
        "duration_s": "run time (s)",
    }
    MANUAL = {
        "purpose": "Automated solid-phase synthesis of a peptide on resin with microwave-heated deprotection and "
                   "coupling.",
        "principle": "Each cycle removes the N-terminal protecting group, washes, couples the next residue with an "
                     "activated amino acid in excess, and washes again. Heating speeds both steps and relieves "
                     "on-resin aggregation of growing chains. A chain that is not deprotected or not coupled in a "
                     "cycle misses that residue and becomes a deletion sequence; the product is the distribution of "
                     "chain lengths. The excess counts against the method scale: a resin loading above the scale lowers "
                     "the true excess. Synthesis reports give the cycle conditions only; the product composition needs "
                     "cleavage and analysis.",
        "operation": "Load the reaction vessel with resin and the bottles for amino acid X, activator, activator base, "
                     "deprotection solution and wash solvent; set the method; start_synthesis with the sequence and "
                     "scale.",
        "preconditions": ["sequence of the letter X only, 2 to 60 residues", "bottles holding the reagent volumes of the "
                          "run", "resin in the reaction vessel"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        material = _resolve_facade("Random", Random)(f"{cell.seed}:peptide_X")
        self._onset = material.randint(*LB_AGGREGATION["onset_residues"])
        self._agg = material.uniform(*LB_AGGREGATION["factor"])
        self._difficulty = [_resolve_facade("exp", exp)(material.gauss(0, LB_AGGREGATION["position_sd"])) for _ in range(MAX_LENGTH + 1)]
        ops_rng = _resolve_facade("Random", Random)(f"{cell.seed}:{device_id}:official_ops")
        self._hood_open = False
        self._reagents_primed = False
        self._primed_ml = 0.0
        self._nitrogen_purged = False
        self._purged_s = 0.0
        self._microwave_calibrated = False
        self._vessel_clean = True
        self._clean_wash_ml = 0.0
        self._vessel_residue = {}
        self._mw_temp_offset_c = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.mw_temp_offset_c"]["range"])
        self._unprimed_delivery_factor = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.unprimed_delivery_factor"]["range"])
        self._oxygen_side_multiplier = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.oxygen_side_multiplier"]["range"])

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "hood_open": self._hood_open,
            "reagents_primed": self._reagents_primed,
            "primed_ml": round(self._primed_ml, 3),
            "nitrogen_purged": self._nitrogen_purged,
            "purged_s": round(self._purged_s, 2),
            "microwave_calibrated": self._microwave_calibrated,
            "vessel_clean": self._vessel_clean,
            "clean_wash_ml": round(self._clean_wash_ml, 3),
        }

    def hidden(self):
        out = super().hidden()
        if self.official_ops:
            out["official_ops"] = {
                "mw_temp_offset_c": round(self._mw_temp_offset_c, 3),
                "unprimed_delivery_factor": round(self._unprimed_delivery_factor, 4),
                "oxygen_side_multiplier": round(self._oxygen_side_multiplier, 3),
                "vessel_residue": {k: round(v, 4) for k, v in self._vessel_residue.items()},
            }
        return out

    def run_immediate(self, verb, args):
        if verb == "open_hood":
            self._hood_open = True
            return {"hood_open": True}
        if verb == "close_hood":
            self._hood_open = False
            return {"hood_open": False}
        raise NotImplementedError(verb)

    def draws(self):
        return {"aggregation_onset": self._onset, "aggregation_factor": self._agg}

    @staticmethod
    def _arrhenius(k90, ea, temperature):
        return k90 * _resolve_facade("exp", exp)(-ea * 1e3 / R_GAS * (1 / (temperature + 273.15) - 1 / 363.15))

    def coupling_efficiency(self, length, temperature, time_s, excess):
        """Fraction of chains of `length` residues that take the next residue in one coupling."""
        kin = LB_KINETICS
        k = self._arrhenius(kin["kc_90c_per_s"], kin["ea_c_kj"], temperature) * excess / kin["eq_ref"]
        k *= self._difficulty[length]
        if length >= self._onset:
            relief = 0.8 * min(1.0, max(0.0, (temperature - 25.0) / 65.0))
            k *= self._agg + (1 - self._agg) * relief
        return 1 - _resolve_facade("exp", exp)(-k * time_s)

    def plan(self, verb, args, settings):
        if self.official_ops and self._hood_open:
            raise _resolve_facade("SynthesisError", SynthesisError)(
                "CoverOpen", "protective hood is open", "call close_hood before running this operation", official=True)
        if verb == "prime_reagents":
            dur = round(float(args["volume_ml"]) * 4.0, 6)
            return {"kind": verb, "args": args, "duration_s": dur, "containers": []}
        if verb == "purge_nitrogen":
            return {"kind": verb, "args": args, "duration_s": round(float(args["duration_s"]), 6), "containers": []}
        if verb == "calibrate_microwave":
            return {"kind": verb, "args": args, "duration_s": round(float(args["duration_s"]), 6), "containers": []}
        if verb == "clean_vessel":
            dur = round(int(args["cycles"]) * 20.0, 6)
            return {"kind": verb, "args": args, "duration_s": dur, "containers": []}
        sequence = args["sequence"]
        if not isinstance(sequence, str) or set(sequence) - {"X"} or not 2 <= len(sequence) <= MAX_LENGTH:
            raise dc.ValidationError("sequence", "the sequence must be 2 to 60 letters X", 'give e.g. "XXXXXXXXXX"')
        if any(int(p) != p or p > len(sequence) for p in args["double_couple"]):
            raise dc.ValidationError("double_couple", "positions must be whole residues of the sequence",
                                     f"use 1 to {len(sequence)}")
        rv = self.container("reaction_vessel")
        if rv.well.amount(RESIN) <= 0:
            raise pc.StationError("InsufficientSample", "the reaction vessel holds no resin", "load resin")
        need = self._volumes(len(sequence), args, settings, settings["final_deprotection"])
        containers = [rv.id]
        for position, volume in need.items():
            bottle = self.container(position)
            if bottle.well.volume_ul < volume * 1000.0 - 1e-6:
                raise pc.StationError("InsufficientSample", f"{position} holds less than {volume:.2f} mL",
                                      "refill the bottle")
            containers.append(bottle.id)
        plan = {"containers": containers, "settings": settings, "args": args, "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        return plan

    def _per_coupling(self, args, settings):
        scale, vol = args["scale"], LB_VOLUMES
        aa = settings["amino_acid_excess"] * scale / vol["amino_acid_m"]
        return {"amino_acid_X": aa, "activator": vol["activator"] * scale, "activator_base": vol["activator_base"] * scale}

    def _per_cycle(self, args, settings):
        scale = args["scale"]
        return {"deprotection": LB_VOLUMES["deprotection"] * scale, "main_wash": 2 * settings["washes"] * LB_VOLUMES["wash"] * scale}

    def _volumes(self, cycles, args, settings, final):
        couplings = sum(2 if (i + 1) in args["double_couple"] else 1 for i in range(cycles))
        per_c, per_y = self._per_coupling(args, settings), self._per_cycle(args, settings)
        out = {key: value * couplings for key, value in per_c.items()}
        out.update({key: value * cycles for key, value in per_y.items()})
        if final:
            out["deprotection"] += LB_VOLUMES["deprotection"] * args["scale"]
            out["main_wash"] += settings["washes"] * LB_VOLUMES["wash"] * args["scale"]
        return out

    def _simulate_official_prep(self, plan, stop_s):
        kind, args, dur = plan["kind"], plan["args"], plan["duration_s"]
        used = dur if stop_s is None else max(0.0, min(dur, stop_s))
        frac = (used / dur) if dur > 0 else 0.0
        if kind == "prime_reagents":
            ml = float(args["volume_ml"]) * frac
            primed_ml = self._primed_ml + ml
            ready = primed_ml >= OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.min_prime_ml"]["value"] - 1e-9
            ul = ml * 1000.0
            ledger = {"supplied": ({}, ul), "waste": ({}, ul)} if ul > 0 else {}
            return {"duration_s": round(used, 6), "ledger": ledger, "_lb_prime": (primed_ml, ready),
                    "result": {"reagents_primed": ready, "primed_ml": round(primed_ml, 3), "elapsed_s": round(used, 3)}}
        if kind == "purge_nitrogen":
            purged_s = self._purged_s + used
            ready = purged_s >= OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.min_purge_s"]["value"] - 1e-9
            return {"duration_s": round(used, 6), "_lb_purge": (purged_s, ready),
                    "result": {"nitrogen_purged": ready, "purged_s": round(purged_s, 2), "elapsed_s": round(used, 3)}}
        if kind == "calibrate_microwave":
            ok = self._microwave_calibrated or (used >= OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.min_calibrate_s"]["value"] - 1e-9)
            return {"duration_s": round(used, 6), "_lb_cal": ok,
                    "result": {"microwave_calibrated": ok, "elapsed_s": round(used, 3)}}
        ml_used = int(args["cycles"]) * float(args["wash_ml"]) * frac
        clean_ml = self._clean_wash_ml + ml_used
        fully_clean = clean_ml >= OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.min_clean_ml"]["value"] - 1e-9
        wash_frac = 0.0 if ml_used <= 0 else (1.0 if fully_clean else 1.0 - _resolve_facade("exp", exp)(-ml_used / 8.0))
        washed = {k: v * wash_frac for k, v in self._vessel_residue.items() if v > 0}
        rem = {k: v - washed.get(k, 0.0) for k, v in self._vessel_residue.items() if v - washed.get(k, 0.0) > 1e-12}
        clean = fully_clean or not rem
        ul = ml_used * 1000.0
        ledger = {"supplied": ({}, ul), "waste": (washed, ul),
                  "system": ({k: -v for k, v in washed.items()}, 0.0)} if (ul > 0 or washed) else {}
        return {"duration_s": round(used, 6), "ledger": ledger, "_lb_clean": (rem, clean, clean_ml),
                "result": {"vessel_clean": clean, "clean_wash_ml": round(clean_ml, 3), "elapsed_s": round(used, 3)}}

    def simulate(self, plan, stop_s=None):
        if "kind" in plan:
            return self._simulate_official_prep(plan, stop_s)
        cell, settings, args = self.cell, plan["settings"], plan["args"]
        rng = _resolve_facade("Random", Random)(plan["job_rng"])
        rv = cell.containers[self.tray["reaction_vessel"]]
        n = len(args["sequence"])
        pools = {k: rv.well.amount(_resolve_facade("peptide", peptide)(k)) for k in range(MAX_LENGTH + 1) if rv.well.amount(_resolve_facade("peptide", peptide)(k)) > 0}
        sites = sum(pools.values())
        side = rv.well.amount(PEPTIDE_SIDE)
        excess = settings["amino_acid_excess"] * args["scale"] * 1e6 / sites if sites > 0 else 0.0
        eff_excess = excess
        deprot_t = settings["deprotection_temperature"]
        couple_t = settings["coupling_temperature"]
        deprot_scale = 1.0
        side_mult = 1.0
        if self.official_ops:
            if not self._reagents_primed:
                eff_excess *= self._unprimed_delivery_factor
            if not self._microwave_calibrated:
                deprot_t = max(25.0, deprot_t - self._mw_temp_offset_c)
                couple_t = max(25.0, couple_t - self._mw_temp_offset_c)
                side_mult *= 1.8
            if not self._nitrogen_purged:
                deprot_scale = 0.88
                side_mult *= self._oxygen_side_multiplier
        kin, over = LB_KINETICS, LB_OVERHEAD
        kd = self._arrhenius(kin["kd_90c_per_s"], kin["ea_d_kj"], deprot_t)
        k_side = self._arrhenius(kin["k_side_90c_per_s"], kin["ea_side_kj"], max(settings["deprotection_temperature"],
                                                                                  settings["coupling_temperature"])) * side_mult
        deprotected = (1 - _resolve_facade("exp", exp)(-kd * settings["deprotection_time"])) * deprot_scale
        wash_s = settings["washes"] * over["wash"]
        t, cycles, done = 0.0, [], 0
        stop = float("inf") if stop_s is None else stop_s
        for cycle in range(1, n + 1):
            double = cycle in args["double_couple"]
            couplings = 2 if double else 1
            duration = (over["deliver"] + settings["deprotection_time"] + over["drain"] + wash_s
                        + couplings * (over["deliver"] + settings["coupling_time"] + over["drain"]) + wash_s)
            if t + duration > stop + 1e-9:
                break
            new = {}
            for k, amount in pools.items():
                if k >= MAX_LENGTH:
                    new[k] = new.get(k, 0.0) + amount
                    continue
                miss = 1.0
                for _ in range(couplings):
                    miss *= 1 - self.coupling_efficiency(k, couple_t, settings["coupling_time"], eff_excess)
                grown = amount * deprotected * (1 - miss)
                new[k + 1] = new.get(k + 1, 0.0) + grown
                new[k] = new.get(k, 0.0) + amount - grown
            lost_fraction = 1 - _resolve_facade("exp", exp)(-k_side * (settings["coupling_time"] * couplings + settings["deprotection_time"]))
            pools = {}
            for k, amount in new.items():
                pools[k] = amount * (1 - lost_fraction)
                side += amount * lost_fraction
            t += duration
            done = cycle
            cycles.append({"cycle": cycle, "residue": cycle, "couplings": couplings,
                           "deprotection_temperature_c": round(settings["deprotection_temperature"] + abs(rng.gauss(0, 0.5)), 1),
                           "coupling_temperature_c": round(settings["coupling_temperature"] + abs(rng.gauss(0, 0.5)), 1),
                           "duration_s": round(duration, 2)})
        final_s = over["deliver"] + settings["deprotection_time"] + over["drain"] + wash_s
        final = done == n and settings["final_deprotection"] and t + final_s <= stop + 1e-9
        if final:
            t += final_s
        used = self._volumes(done, args, settings, final)
        wells = {}
        amounts = {_resolve_facade("peptide", peptide)(k): pools.get(k, 0.0) for k in range(MAX_LENGTH + 1)}
        amounts[PEPTIDE_SIDE] = side
        extra_outcome = {}
        system_delta = {}
        truth = {"true_excess": excess, "deprotection_completeness": deprotected}
        if self.official_ops:
            carryover_nmol = 0.0
            if done > 0 and self._vessel_residue:
                for comp_name, res_amt in self._vessel_residue.items():
                    if res_amt > 0:
                        amounts[comp_name] = amounts.get(comp_name, 0.0) + res_amt
                        system_delta[comp_name] = system_delta.get(comp_name, 0.0) - res_amt
                        carryover_nmol += res_amt
            if done > 0:
                res_frac = OFFICIAL_OPS_EVIDENCE["libertyblue.official_ops.residue_fraction"]["value"]
                next_residue = {}
                for comp_name in list(amounts):
                    if amounts[comp_name] > 0:
                        retained = amounts[comp_name] * res_frac
                        amounts[comp_name] -= retained
                        next_residue[comp_name] = retained
                        system_delta[comp_name] = system_delta.get(comp_name, 0.0) + retained
                extra_outcome["_lb_residue"] = (next_residue, False, 0.0)
            truth.update({"effective_excess": eff_excess, "effective_coupling_temp_c": couple_t,
                          "side_multiplier": side_mult, "carryover_nmol": round(carryover_nmol, 4)})
        wells[rv.id] = (_resolve_facade("_set", _set)(rv.well, amounts), cell.ambient_c, None)
        reagent_waste = 0.0
        for position, volume in used.items():
            bottle = cell.containers[self.tray[position]]
            take = volume * 1000.0
            kept, taken = sample_state.split(bottle.well.components, take / bottle.well.volume_ul) \
                if bottle.well.volume_ul > 0 else (bottle.well.components, sample_state.EMPTY)
            wells[bottle.id] = (_resolve_facade("replace", replace)(bottle.well, volume_ul=bottle.well.volume_ul - take, components=kept), None, None)
            reagent_waste += take
        result = {"cycles": cycles, "reagents_used_ml": {key: round(value, 4) for key, value in used.items()},
                  "sequence_length": n, "scale_mmol": args["scale"], "completed_residues": done,
                  "duration_s": round(t, 3)}
        ledger = {"waste": ({}, reagent_waste)}
        if system_delta:
            ledger["system"] = (system_delta, 0.0)
        return {"wells": wells, "ledger": ledger, "duration_s": round(t, 6), "result": result,
                "truth": truth, **extra_outcome}

    def apply(self, outcome):
        super().apply(outcome)
        if not self.official_ops:
            return
        if "_lb_prime" in outcome:
            self._primed_ml, self._reagents_primed = outcome["_lb_prime"]
        if "_lb_purge" in outcome:
            self._purged_s, self._nitrogen_purged = outcome["_lb_purge"]
        if "_lb_cal" in outcome:
            self._microwave_calibrated = outcome["_lb_cal"]
        if "_lb_clean" in outcome:
            self._vessel_residue, self._vessel_clean, self._clean_wash_ml = outcome["_lb_clean"]
        if "_lb_residue" in outcome:
            self._vessel_residue, self._vessel_clean, self._clean_wash_ml = outcome["_lb_residue"]


# ================================================================ CHEM-023 Cytiva AKTA oligosynt

OLIGO_SOURCE = ("Cytiva AKTA oligosynt data file CY26389 (0.01 to 12 mmol, 25 bar, 16 + 14 inlets, UV 190 to 700 nm "
                "with up to three wavelengths, 2 mm cell)")
OLIGO_METHOD = "method parameters of this project in column volumes (CV) and equivalents; not checked against UNICORN"
OLIGO_CHEMISTRY = _register("oligosynt.chemistry", value={"detritylation_cv": 0.6, "capping_cv": 0.4, "coupling_min": 0.8,
                                                          "eq_ref": 2.0},
                            unit="CV, min, eq", evidence="assumption",
                            source=SYNTHETIC + "; first-order completion of detritylation and capping in volume and of "
                                               "coupling in contact time and excess", affects="每循环的脱三苯甲基、偶联和封端完成度")
OLIGO_CE_MAX = _register("oligosynt.coupling_ceiling", range=(0.990, 0.997), unit="1", evidence="assumption",
                         source="highest coupling efficiency with dry reagents (typical 98.5 to 99.5 %); per-instrument "
                                "draw", affects="全长产率 CE^(n-1)")
DMT_SPECTRUM = _register("oligosynt.dmt_band", value={"lambda_nm": 498.0, "epsilon_l_mol_cm": 70000.0, "sigma_nm": 45.0},
                         unit="nm, L/(mol cm)", evidence="assumption",
                         source="DMT cation absorption maximum near 498 nm, molar absorptivity about 7e4; Gaussian band "
                                "width of this project", affects="三苯甲基监测读数（498 nm 时大规模易饱和）")
OLIGO_UV = _register("oligosynt.uv", value={"path_cm": 0.2, "saturation_au": 6.0, "noise_mau": 0.5}, unit="cm, AU, mAU",
                     evidence="assumption", source=OLIGO_SOURCE + "; simulation signal clip +-6 AU", affects="紫外饱和与噪声")
OLIGO_FLOW_PER_CV = _register("oligosynt.max_flow_per_cv", value=15.0, unit="(mL/min)/mL", evidence="assumption",
                              source="column pressure reaches 25 bar at 15 mL/min per mL of bed (Ergun-type scaling)",
                              affects="超压拒绝运行")
OLIGO_OVERHEAD_S = _register("oligosynt.step_overhead_s", value=60.0, unit="s", evidence="assumption",
                             source="valve switching and line filling per cycle", affects="循环时长")


class Oligosynt(Station):
    LINEAGE_VESSELS = ("column",)
    KEY = "cytiva_oligosynt"
    DEFAULT_ID = "oligosynt"
    CHEM_ID = "CHEM-023"
    LABEL = "Cytiva ÄKTA oligosynt oligonucleotide synthesizer"
    POSITIONS = ("column", "monomer_N", "activator", "oxidation", "cap_a", "cap_b", "detritylation", "wash")
    FORMATS = ("oligo_column_1_2ml", "oligo_column_6_3ml", "oligo_column_24ml", "oligo_reagent_bottle")
    CANCEL = True
    FIDELITY = {"note": "固相循环：脱三苯甲基、偶联（循环流动接触）、氧化、封端、洗涤。三苯甲基阳离子由紫外监测读出，相邻循环峰面积之比给逐步产率；未封端的失败链成为 n-1 缺失。通用寡聚物只以长度描述；动力学、偶联上限与 DMT 谱带为仿真假设。",
                "source": "https://www.cytivalifesciences.com/en/us/shop/chromatography/chromatography-systems/akta-oligosynt-p-23434"}
    SETTINGS = {
        "flow_rate": _s("number", "flow rate through the column", unit="mL/min", minimum=0.1, maximum=150.0,
                        default=10.0, evidence="spec", source=OLIGO_SOURCE + "; 0.1 to 150 mL/min per pump (simulation range)",
                        affects="循环时长与柱压"),
        "detritylation_volume": _s("number", "detritylation solution per cycle", unit="CV", minimum=0.5, maximum=30.0,
                                   default=6.0, evidence="assumption", source=OLIGO_METHOD, affects="脱三苯甲基完成度"),
        "monomer_equivalents": _s("number", "monomer equivalents per coupling relative to the scale", unit="eq",
                                  minimum=1.0, maximum=5.0, default=2.0, evidence="assumption", source=OLIGO_METHOD,
                                  affects="偶联效率与单体消耗"),
        "recirculation_time": _s("number", "contact time of the coupling mixture (recirculation)", unit="min",
                                 minimum=0.0, maximum=30.0, default=5.0, evidence="assumption", source=OLIGO_METHOD,
                                 affects="偶联效率与循环时长"),
        "oxidation_volume": _s("number", "oxidation solution per cycle", unit="CV", minimum=0.5, maximum=10.0,
                               default=2.0, evidence="assumption", source=OLIGO_METHOD, affects="试剂消耗"),
        "capping_volume": _s("number", "capping solutions A plus B per cycle", unit="CV", minimum=0.0, maximum=10.0,
                             default=2.0, evidence="assumption", source=OLIGO_METHOD, affects="封端效率：未封端失败链成为缺失序列"),
        "wash_volume": _s("number", "wash solvent after each step", unit="CV", minimum=1.0, maximum=30.0, default=5.0,
                          evidence="assumption", source=OLIGO_METHOD, affects="洗涤溶剂消耗与时长"),
        "uv_wavelengths": _s("number_list", "UV monitor wavelengths (up to three)", unit="nm", minimum=190.0,
                             maximum=700.0, min_items=1, max_items=3, default=[498.0], evidence="spec",
                             source=OLIGO_SOURCE, affects="三苯甲基读数与饱和"),
        "final_detritylation": _s("boolean", "remove the last DMT group (DMT-off product)", enum=[True, False],
                                  default=True, evidence="assumption", source=OLIGO_METHOD, affects="末次脱三苯甲基与读数"),
    }
    COMMANDS = {"start_synthesis": {
        "arguments": {"length": _s("integer", "length of the generic oligomer (units, the first on the support)",
                                   minimum=2, maximum=60, evidence="assumption",
                                   source="model limit of this project (60 units)", affects="循环数"),
                      "scale": _s("number", "synthesis scale", unit="µmol", minimum=10.0, maximum=12000.0,
                                  evidence="spec", source=OLIGO_SOURCE, affects="单体体积与真实过量")},
        "description": "for each added unit: detritylate (trityl monitor), wash, couple with monomer and activator "
                       "under recirculation, oxidise, cap, wash; the oligomer stays on the support in the column"}}
    OFFICIAL_OPS_IMMEDIATE = {
        "open_enclosure": {"arguments": {}, "allow_faulted": True,
                           "description": "open the column enclosure door for packed-column installation or inspection"},
        "close_enclosure": {"arguments": {}, "allow_faulted": True,
                            "description": "close and interlock the column enclosure before pressurized fluidics"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "prime_amidites": {
            "arguments": {"volume_ml": _s("number", "phosphoramidite inlet priming volume", unit="mL", minimum=0.5,
                                          maximum=30.0, default=5.0, required=False, evidence="assumption",
                                          source=OLIGO_SOURCE, affects="亚磷酰胺管路排气与单体送液当量")},
            "description": "prime phosphoramidite and activator inlet lines to clear dead-volume air before coupling",
        },
        "flush_acetonitrile": {
            "arguments": {"column_volumes": _s("number", "anhydrous acetonitrile flush volume", unit="CV", minimum=0.5,
                                               maximum=30.0, default=6.0, required=False, evidence="assumption",
                                               source=OLIGO_METHOD, affects="系统除水与偶联封端效率"),
                          "flow_rate": _s("number", "flush flow rate", unit="mL/min", minimum=0.1, maximum=150.0,
                                          default=10.0, required=False, evidence="spec", source=OLIGO_SOURCE,
                                          affects="冲洗耗时与柱压")},
            "description": "flush manifold and column lines with anhydrous acetonitrile to remove residual moisture",
        },
        "pressure_test_column": {
            "arguments": {"flow_rate": _s("number", "verification flow rate", unit="mL/min", minimum=0.1,
                                          maximum=150.0, default=10.0, required=False, evidence="spec",
                                          source=OLIGO_SOURCE, affects="测试柱压与超压校验"),
                          "duration_s": _s("number", "pressure stabilization hold duration", unit="s", minimum=5.0,
                                           maximum=180.0, default=30.0, required=False, evidence="assumption",
                                           source=OLIGO_METHOD, affects="柱压验证耗时")},
            "description": "run a constant-flow column pressure check against the 25 bar system limit",
        },
    }
    RESULTS = {
        "cycles": "one entry per detritylation",
        "cycles[].cycle": "cycle number",
        "cycles[].chain_length": "units on the support before the coupling of this cycle",
        "cycles[].trityl": "trityl peak per wavelength",
        "cycles[].trityl[].wavelength_nm": "wavelength (nm)",
        "cycles[].trityl[].area_mau_ml": "peak area (mAU mL)",
        "cycles[].trityl[].height_mau": "peak height (mAU)",
        "cycles[].trityl[].saturated": "the signal reached the detector limit",
        "cycles[].stepwise_yield_percent": "trityl area over the previous cycle's (first wavelength; null for cycle 1)",
        "cycles[].trace": "detritylation signal of the first wavelength",
        "cycles[].trace[].volume_ml": "volume since the step start (mL)",
        "cycles[].trace[].absorbance_mau": "absorbance (mAU)",
        "cycles[].duration_s": "cycle time (s)",
        "average_stepwise_yield_percent": "geometric mean of the stepwise yields",
        "reagents_used_ml": "volume drawn per inlet",
        "reagents_used_ml.monomer_N": "monomer solution (mL)",
        "reagents_used_ml.activator": "activator (mL)",
        "reagents_used_ml.oxidation": "oxidation solution (mL)",
        "reagents_used_ml.cap_a": "capping A (mL)",
        "reagents_used_ml.cap_b": "capping B (mL)",
        "reagents_used_ml.detritylation": "detritylation solution (mL)",
        "reagents_used_ml.wash": "wash solvent (mL)",
        "max_pressure_bar": "highest system pressure (bar)",
        "duration_s": "run time (s)",
    }
    MANUAL = {
        "purpose": "Solid-phase synthesis of a generic oligomer on a packed column, from 10 µmol to 12 mmol.",
        "principle": "Each cycle removes the acid-labile DMT group from the chain ends, couples the next activated "
                     "monomer, oxidises the new linkage and caps chains that failed to couple. The released DMT cation "
                     "is coloured, so the UV monitor reads every cycle's trityl peak; the ratio of successive peak areas "
                     "estimates the stepwise coupling efficiency, and the full-length fraction is about CE^(n-1). "
                     "Uncapped failures couple later and become n-1 deletions. At large scale the trityl signal "
                     "saturates at its absorption maximum; a weaker wavelength keeps it in range.",
        "operation": "Load the packed column (support with the first unit) and the reagent bottles at their inlets, "
                     "set the method, and start_synthesis with the length and scale.",
        "preconditions": ["bottles holding the reagent volumes of the run", "flow below the column pressure limit "
                          "(25 bar)", "a column with support"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        self._ce_max = self._draw.uniform(*OLIGO_CE_MAX)
        ops_rng = _resolve_facade("Random", Random)(f"{cell.seed}:{device_id}:official_ops")
        self._enclosure_open = False
        self._amidites_primed = False
        self._primed_ml = 0.0
        self._lines_flushed = False
        self._flushed_cv = 0.0
        self._pressure_tested = False
        self._last_test_pressure_bar = None
        self._moisture_ppm_init = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.moisture_ppm"]["range"])
        self._moisture_ppm = self._moisture_ppm_init
        self._unprimed_eq_factor = ops_rng.uniform(*OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.unprimed_eq_factor"]["range"])

    def extra_state(self):
        if not self.official_ops:
            return {}
        return {
            "enclosure_open": self._enclosure_open,
            "amidites_primed": self._amidites_primed,
            "primed_ml": round(self._primed_ml, 3),
            "lines_flushed": self._lines_flushed,
            "flushed_cv": round(self._flushed_cv, 3),
            "pressure_tested": self._pressure_tested,
            "last_test_pressure_bar": None if self._last_test_pressure_bar is None else round(self._last_test_pressure_bar, 2),
        }

    def hidden(self):
        out = super().hidden()
        if self.official_ops:
            out["official_ops"] = {
                "moisture_ppm": round(self._moisture_ppm, 3),
                "moisture_ppm_init": round(self._moisture_ppm_init, 3),
                "unprimed_eq_factor": round(self._unprimed_eq_factor, 4),
            }
        return out

    def run_immediate(self, verb, args):
        if verb == "open_enclosure":
            self._enclosure_open = True
            return {"enclosure_open": True}
        if verb == "close_enclosure":
            self._enclosure_open = False
            return {"enclosure_open": False}
        raise NotImplementedError(verb)

    def release(self, position):
        cid = super().release(position)
        if self.official_ops and position == "column":
            self._pressure_tested = False
            self._last_test_pressure_bar = None
        return cid

    def recover(self):
        super().recover()
        if self.official_ops:
            self._pressure_tested = False

    def _end(self, job_id, status, error):
        super()._end(job_id, status, error)
        if self.official_ops and status == "failed":
            self._pressure_tested = False

    def draws(self):
        return {"coupling_ceiling": self._ce_max}

    def efficiencies(self, settings, true_eq):
        chem = OLIGO_CHEMISTRY
        detrit = 1 - _resolve_facade("exp", exp)(-settings["detritylation_volume"] / chem["detritylation_cv"])
        contact = (settings["recirculation_time"] + 0.5) * true_eq / chem["eq_ref"]
        coupling = self._ce_max * (1 - _resolve_facade("exp", exp)(-contact / chem["coupling_min"]))
        capping = 1 - _resolve_facade("exp", exp)(-settings["capping_volume"] / chem["capping_cv"])
        return detrit, coupling, capping

    def _volumes(self, cycles, args, settings, cv_ml, final):
        vol = settings
        monomer = vol["monomer_equivalents"] * args["scale"] / 100.0            # 0.1 M monomer: 100 µmol/mL
        out = {"monomer_N": monomer * cycles, "activator": 1.5 * monomer * cycles,
               "oxidation": vol["oxidation_volume"] * cv_ml * cycles, "cap_a": vol["capping_volume"] * cv_ml / 2 * cycles,
               "cap_b": vol["capping_volume"] * cv_ml / 2 * cycles,
               "detritylation": vol["detritylation_volume"] * cv_ml * (cycles + (1 if final else 0)),
               "wash": vol["wash_volume"] * cv_ml * (4 * cycles + (1 if final else 0))}
        return out

    def plan(self, verb, args, settings):
        if self.official_ops and self._enclosure_open:
            raise _resolve_facade("SynthesisError", SynthesisError)(
                "CoverOpen", "column enclosure is open", "call close_enclosure before running this operation", official=True)
        if verb == "prime_amidites":
            dur = round(float(args["volume_ml"]) * 4.0, 6)
            return {"kind": verb, "args": args, "duration_s": dur, "containers": []}
        if verb == "flush_acetonitrile":
            cv_ml = self.container("column").plate.well_capacity_ul / 1000.0 if "column" in self.tray else 6.3
            flow = float(args["flow_rate"])
            pressure = 25.0 * flow / (OLIGO_FLOW_PER_CV * cv_ml)
            if pressure > 25.0:
                raise _resolve_facade("SynthesisError", SynthesisError)(
                    "PressureLimitExceeded", f"flush flow would reach {pressure:.1f} bar",
                    f"use at most {OLIGO_FLOW_PER_CV * cv_ml:g} mL/min on this column")
            dur = round(float(args["column_volumes"]) * cv_ml / flow * 60.0, 6)
            return {"kind": verb, "args": args, "cv_ml": cv_ml, "pressure_bar": pressure, "duration_s": dur, "containers": []}
        if verb == "pressure_test_column":
            column = self.container("column")
            if column.well.amount(SUPPORT) <= 0:
                raise pc.StationError("InsufficientSample", "the column holds no support", "load a packed column")
            cv_ml = column.plate.well_capacity_ul / 1000.0
            flow = float(args["flow_rate"])
            pressure = 25.0 * flow / (OLIGO_FLOW_PER_CV * cv_ml)
            if pressure > 25.0:
                raise _resolve_facade("SynthesisError", SynthesisError)(
                    "PressureLimitExceeded", f"column pressure test would reach {pressure:.1f} bar",
                    f"use at most {OLIGO_FLOW_PER_CV * cv_ml:g} mL/min on this column")
            return {"kind": verb, "args": args, "cv_ml": cv_ml, "pressure_bar": pressure,
                    "duration_s": round(float(args["duration_s"]), 6), "containers": []}
        column = self.container("column")
        if column.well.amount(SUPPORT) <= 0:
            raise pc.StationError("InsufficientSample", "the column holds no support", "load a packed column")
        cv_ml = column.plate.well_capacity_ul / 1000.0
        pressure = 25.0 * settings["flow_rate"] / (OLIGO_FLOW_PER_CV * cv_ml)
        if self.official_ops and not self._pressure_tested:
            pressure += OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.untested_pressure_offset_bar"]["value"]
        if pressure > 25.0:
            raise _resolve_facade("SynthesisError", SynthesisError)("PressureLimitExceeded", f"the column would reach {pressure:.1f} bar",
                                 f"use at most {OLIGO_FLOW_PER_CV * cv_ml:g} mL/min on this column")
        need = self._volumes(args["length"] - 1, args, settings, cv_ml, settings["final_detritylation"])
        containers = [column.id]
        for position, volume in need.items():
            bottle = self.container(position)
            if bottle.well.volume_ul < volume * 1000.0 - 1e-6:
                raise pc.StationError("InsufficientSample", f"{position} holds less than {volume:.2f} mL",
                                      "refill the bottle")
            containers.append(bottle.id)
        plan = {"containers": containers, "settings": settings, "args": args, "cv_ml": cv_ml, "pressure_bar": pressure,
                "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        return plan

    def _simulate_official_prep(self, plan, stop_s):
        kind, args, dur = plan["kind"], plan["args"], plan["duration_s"]
        used = dur if stop_s is None else max(0.0, min(dur, stop_s))
        frac = (used / dur) if dur > 0 else 0.0
        if kind == "prime_amidites":
            ml = float(args["volume_ml"]) * frac
            primed_ml = self._primed_ml + ml
            ready = primed_ml >= OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.min_prime_ml"]["value"] - 1e-9
            ul = ml * 1000.0
            ledger = {"supplied": ({}, ul), "waste": ({}, ul)} if ul > 0 else {}
            return {"duration_s": round(used, 6), "ledger": ledger, "_oligo_prime": (primed_ml, ready),
                    "result": {"amidites_primed": ready, "primed_ml": round(primed_ml, 3), "elapsed_s": round(used, 3)}}
        if kind == "flush_acetonitrile":
            cv_done = float(args["column_volumes"]) * frac
            flushed_cv = self._flushed_cv + cv_done
            ready = flushed_cv >= OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.min_flush_cv"]["value"] - 1e-9
            moisture = 0.0 if ready else self._moisture_ppm_init * _resolve_facade("exp", exp)(-flushed_cv / 1.5)
            ul = cv_done * plan["cv_ml"] * 1000.0
            ledger = {"supplied": ({}, ul), "waste": ({}, ul)} if ul > 0 else {}
            return {"duration_s": round(used, 6), "ledger": ledger, "_oligo_flush": (flushed_cv, ready, moisture),
                    "result": {"lines_flushed": ready, "flushed_cv": round(flushed_cv, 3), "elapsed_s": round(used, 3)}}
        ok = used >= OFFICIAL_OPS_EVIDENCE["oligosynt.official_ops.min_pressure_test_s"]["value"] - 1e-9
        measured = round(plan["pressure_bar"] + 0.5, 2)
        next_tested = self._pressure_tested or ok
        next_bar = measured if ok else self._last_test_pressure_bar
        return {"duration_s": round(used, 6), "_oligo_ptest": (next_tested, next_bar),
                "result": {"pressure_tested": next_tested, "measured_pressure_bar": measured, "elapsed_s": round(used, 3)}}

    def _trityl(self, released_nmol, cv_ml, settings, rng):
        uv = OLIGO_UV
        tau = 0.5 * cv_ml
        volume = settings["detritylation_volume"] * cv_ml + settings["wash_volume"] * cv_ml
        steps = 40
        dv = volume / steps
        peaks, trace = [], []
        for index, wavelength in enumerate(settings["uv_wavelengths"]):
            epsilon = DMT_SPECTRUM["epsilon_l_mol_cm"] * _resolve_facade("exp", exp)(-0.5 * ((wavelength - DMT_SPECTRUM["lambda_nm"]) /
                                                                     DMT_SPECTRUM["sigma_nm"]) ** 2)
            area, height, saturated = 0.0, 0.0, False
            for i in range(steps + 1):
                v = i * dv
                conc = released_nmol * 1e-9 * (v / tau ** 2) * _resolve_facade("exp", exp)(-v / tau) * 1000.0      # mol/L
                absorbance = epsilon * uv["path_cm"] * conc
                if absorbance >= uv["saturation_au"]:
                    absorbance, saturated = uv["saturation_au"], True
                reading = 1000.0 * absorbance + rng.gauss(0, uv["noise_mau"])
                area += reading * dv
                height = max(height, reading)
                if index == 0:
                    trace.append({"volume_ml": round(v, 4), "absorbance_mau": round(reading, 2)})
            peaks.append({"wavelength_nm": wavelength, "area_mau_ml": round(area, 3), "height_mau": round(height, 2),
                          "saturated": saturated})
        return peaks, trace

    def simulate(self, plan, stop_s=None):
        if "kind" in plan:
            return self._simulate_official_prep(plan, stop_s)
        cell, settings, args = self.cell, plan["settings"], plan["args"]
        rng = _resolve_facade("Random", Random)(plan["job_rng"])
        column = cell.containers[self.tray["column"]]
        cv_ml = plan["cv_ml"]
        n = args["length"]
        # DMT-on chains by length, free 5'-OH (uncapped failures) and capped truncations
        dmt = {k: column.well.amount(_resolve_facade("oligo", oligo)(k)) for k in range(1, MAX_LENGTH + 1) if column.well.amount(_resolve_facade("oligo", oligo)(k)) > 0}
        free, capped = {}, {k: column.well.amount(_resolve_facade("oligo", oligo)(k, True)) for k in range(1, MAX_LENGTH)
                            if column.well.amount(_resolve_facade("oligo", oligo)(k, True)) > 0}
        sites = sum(dmt.values())
        true_eq = settings["monomer_equivalents"] * args["scale"] * 1000.0 / sites if sites > 0 else 0.0
        eff_eq = true_eq * (1.0 if (not self.official_ops or self._amidites_primed) else self._unprimed_eq_factor)
        detrit, coupling, capping = self.efficiencies(settings, eff_eq)
        if self.official_ops:
            if not self._amidites_primed:
                coupling = max(0.05, coupling - 0.06)
            if self._moisture_ppm > 0.0:
                coupling *= _resolve_facade("exp", exp)(-self._moisture_ppm / 650.0)
                capping *= _resolve_facade("exp", exp)(-self._moisture_ppm / 300.0)
        flow = settings["flow_rate"]
        step_ml = (settings["detritylation_volume"] + settings["oxidation_volume"] + settings["capping_volume"]
                   + 4 * settings["wash_volume"]) * cv_ml
        monomer_ml = settings["monomer_equivalents"] * args["scale"] / 100.0 * 2.5
        cycle_s = step_ml / flow * 60.0 + monomer_ml / flow * 60.0 + settings["recirculation_time"] * 60.0 + OLIGO_OVERHEAD_S
        final_s = (settings["detritylation_volume"] + settings["wash_volume"]) * cv_ml / flow * 60.0
        stop = float("inf") if stop_s is None else stop_s
        t, cycles, done, previous = 0.0, [], 0, None
        yields = []
        for cycle in range(1, n):
            if t + cycle_s > stop + 1e-9:
                break
            released = sum(dmt.values()) * detrit
            peaks, trace = self._trityl(released, cv_ml, settings, rng)
            for k in list(dmt):
                moved = dmt[k] * detrit
                dmt[k] -= moved
                free[k] = free.get(k, 0.0) + moved
            grown = {}
            for k in list(free):
                if k >= MAX_LENGTH:
                    continue
                add = free[k] * coupling
                free[k] -= add
                grown[k + 1] = grown.get(k + 1, 0.0) + add
            for k, amount in grown.items():
                dmt[k] = dmt.get(k, 0.0) + amount
            for k in list(free):
                if k < MAX_LENGTH:
                    moved = free[k] * capping
                    free[k] -= moved
                    capped[k] = capped.get(k, 0.0) + moved
            area = peaks[0]["area_mau_ml"]
            step_yield = None if previous in (None, 0) else round(100.0 * area / previous, 3)
            if step_yield is not None:
                yields.append(step_yield)
            previous = area
            t += cycle_s
            done = cycle
            cycles.append({"cycle": cycle, "chain_length": cycle, "trityl": peaks, "stepwise_yield_percent": step_yield,
                           "trace": trace, "duration_s": round(cycle_s, 2)})
        final = done == n - 1 and settings["final_detritylation"] and t + final_s <= stop + 1e-9
        if final:
            released = sum(dmt.values()) * detrit
            peaks, trace = self._trityl(released, cv_ml, settings, rng)
            area = peaks[0]["area_mau_ml"]
            step_yield = None if not previous else round(100.0 * area / previous, 3)
            if step_yield is not None:
                yields.append(step_yield)
            for k in list(dmt):
                moved = dmt[k] * detrit
                dmt[k] -= moved
                free[k] = free.get(k, 0.0) + moved
            t += final_s
            cycles.append({"cycle": done + 1, "chain_length": n, "trityl": peaks, "stepwise_yield_percent": step_yield,
                           "trace": trace, "duration_s": round(final_s, 2)})
        amounts = {_resolve_facade("oligo", oligo)(k): dmt.get(k, 0.0) + free.get(k, 0.0) for k in range(1, MAX_LENGTH + 1)}
        amounts.update({_resolve_facade("oligo", oligo)(k, True): capped.get(k, 0.0) for k in range(1, MAX_LENGTH)})
        wells = {column.id: (_resolve_facade("_set", _set)(column.well, amounts), cell.ambient_c, None)}
        used = self._volumes(done, args, settings, cv_ml, final)
        waste_ul = 0.0
        for position, volume in used.items():
            bottle = cell.containers[self.tray[position]]
            take = volume * 1000.0
            kept, taken = sample_state.split(bottle.well.components, take / bottle.well.volume_ul) \
                if bottle.well.volume_ul > 0 else (bottle.well.components, sample_state.EMPTY)
            wells[bottle.id] = (_resolve_facade("replace", replace)(bottle.well, volume_ul=bottle.well.volume_ul - take, components=kept), None, None)
            waste_ul += take
        mean = None
        if yields:
            mean = round(100.0 * _resolve_facade("exp", exp)(sum(log(max(y, 1e-6) / 100.0) for y in yields) / len(yields)), 3)
        result = {"cycles": cycles, "average_stepwise_yield_percent": mean,
                  "reagents_used_ml": {key: round(value, 4) for key, value in used.items()},
                  "max_pressure_bar": round(plan["pressure_bar"] + 1.0 + abs(rng.gauss(0, 0.05)), 2),
                  "duration_s": round(t, 3)}
        truth = {"detritylation": detrit, "coupling": coupling, "capping": capping, "true_equivalents": true_eq}
        if self.official_ops:
            truth.update({"moisture_ppm": round(self._moisture_ppm, 3), "amidites_primed": self._amidites_primed,
                          "lines_flushed": self._lines_flushed, "pressure_tested": self._pressure_tested})
        return {"wells": wells, "ledger": {"waste": ({}, waste_ul)}, "duration_s": round(t, 6), "result": result,
                "truth": truth}

    def apply(self, outcome):
        super().apply(outcome)
        if not self.official_ops:
            return
        if "_oligo_prime" in outcome:
            self._primed_ml, self._amidites_primed = outcome["_oligo_prime"]
        if "_oligo_flush" in outcome:
            self._flushed_cv, self._lines_flushed, self._moisture_ppm = outcome["_oligo_flush"]
        if "_oligo_ptest" in outcome:
            self._pressure_tested, self._last_test_pressure_bar = outcome["_oligo_ptest"]
