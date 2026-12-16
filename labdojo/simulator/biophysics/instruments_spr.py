"""Cytiva Biacore T200 surface plasmon resonance and kinetics analysis."""

from dataclasses import replace
from math import ceil, exp, expm1, log, log10, sqrt
from random import Random

from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.biophysics.constants import LIGAND, LIGAND_DEFAULTS, PROTEIN, ZERO_C, _p
from labdojo.simulator.biophysics.settings import BiophysicsError, ValidationError
from labdojo.simulator.biophysics.runtime import (
    Device, _covariance, _require_draw, _round, _series, add_to_ledger, draw, eta_water_mpa_s,
    levenberg_marquardt, ligand_constants,
)
from labdojo.simulator.biophysics.official_ops import OfficialOpsMixin, _range, _v, biacore_spec

def diffusion_estimate(mw_da, temperature_c=25.0, f=1.2):
    """Cytiva estimate D = 342.3e-11 / (M^(1/3) f eta_rel) at 25 °C, scaled by T / eta."""
    d25 = 342.3e-11 / (mw_da ** (1.0 / 3.0) * f * 0.89)
    return d25 * ((temperature_c + ZERO_C) / 298.15) * (eta_water_mpa_s(25.0) / eta_water_mpa_s(temperature_c))


def km_flow_cell(d_m2_s, flow_ul_min):
    """Mass transport coefficient (m/s): km = 0.98 (D^2 f / (0.3 h^2 w l))^(1/3) (Biacore T200 Software Handbook)."""
    flow = flow_ul_min * 1e-9 / 60.0
    h, w, l = _p("spr.flow_cell_height_m"), _p("spr.flow_cell_width_m"), _p("spr.flow_cell_length_m")
    return 0.98 * (d_m2_s * d_m2_s * flow / (0.3 * h * h * w * l)) ** (1.0 / 3.0)


def two_compartment(times, segments, ka, kd, rmax, kt, r0=0.0, step=0.25):
    """1:1 binding with mass transport on the given times.

    segments: [(t0, t1, C (M))]; kt in RU/(M s) (None: no transport limit). Returns the bound response per time."""
    out = []
    r, tp = r0, times[0]
    for ti in times:
        while tp < ti - 1e-12:
            h = min(step, ti - tp)
            tm = tp + 0.5 * h
            c = 0.0
            for s0, s1, conc in segments:
                if s0 <= tm < s1:
                    c = conc
            free = max(rmax - r, 0.0)
            cs = c if kt is None else (kt * c + kd * r) / (kt + ka * free)
            kobs = ka * cs + kd
            req = ka * cs * rmax / kobs if kobs > 0 else r
            r = req + (r - req) * exp(-kobs * h)
            tp += h
        out.append(r)
    return out


def fit_kinetics(data, mw_da, flow_ul_min):
    """Global 1:1 fit with mass transfer (Software Handbook 9.8.1): ka, kd, Rmax and tc global, RI fixed at 0.

    Input records: [{"t", "y", "segments", "cycle"}]."""
    y = [v for d in data for v in d["y"]]
    top = max(data, key=lambda d: max(s[2] for s in d["segments"]))
    ymax = max(top["y"]) if top["y"] else 1.0
    s0, s1 = top["segments"][0][0], top["segments"][0][1]
    xs = [(t, v) for t, v in zip(top["t"], top["y"]) if s1 + 2.0 < t < s1 + 120.0 and v > 0.05 * max(ymax, 1e-6)]
    kd0 = 1e-3
    if len(xs) > 5:
        n = len(xs)
        mt = sum(t for t, _ in xs) / n
        ml = sum(log(max(v, 1e-9)) for _, v in xs) / n
        slope = sum((t - mt) * (log(max(v, 1e-9)) - ml) for t, v in xs) / max(sum((t - mt) ** 2 for t, _ in xs), 1e-12)
        kd0 = min(1.0, max(1e-5, -slope))
    rmax0 = max(1.0, 1.15 * ymax)
    c_top = max(s[2] for s in top["segments"])
    early = [(t, v) for t, v in zip(top["t"], top["y"]) if s0 + 1.0 <= t <= s0 + 8.0]
    slope0 = 0.0
    if len(early) >= 3:
        n = len(early)
        mt, mv = sum(t for t, _ in early) / n, sum(v for _, v in early) / n
        slope0 = sum((t - mt) * (v - mv) for t, v in early) / max(sum((t - mt) ** 2 for t, _ in early), 1e-12)
    ka0 = min(1e8, max(1e3, slope0 / max(c_top * rmax0, 1e-30))) if slope0 > 0 else 1e5
    tc0 = km_flow_cell(diffusion_estimate(mw_da), flow_ul_min) * mw_da * 1e9 / flow_ul_min ** (1.0 / 3.0)

    def unpack(p):
        return 10 ** p[0], 10 ** p[1], p[2], 10 ** p[3]

    def fun(p):
        ka, kd, rmax, tc = unpack(p)
        kt = tc * flow_ul_min ** (1.0 / 3.0)
        return [v for d in data for v in two_compartment(d["t"], d["segments"], ka, kd, rmax, kt)]

    best = None
    for lka in (log10(ka0) + offset for offset in (-1.0, -0.5, 0.0, 0.5, 1.0)):
        for ltc in (log10(tc0), log10(tc0) + 1.0):
            p0 = [lka, log10(kd0), rmax0, ltc]
            s = sum((a - b) ** 2 for a, b in zip(fun(p0), y))
            if best is None or s < best[0]:
                best = (s, p0)
    lo, hi = [1.0, -7.0, 0.0, 4.0], [10.0, 1.0, 1e6, 10.5]
    p, ssr, cols = levenberg_marquardt(fun, best[1], y, lo, hi, max_iter=60, max_step=[0.5, 0.5, max(rmax0, 10.0), 0.5])
    chi2 = ssr / max(1, len(y) - 4)
    cov = _covariance(cols, ssr, len(y))
    ka, kd, rmax, tc = unpack(p)
    se = [sqrt(max(cov[i][i], 0.0)) for i in range(4)] if cov else [None] * 4
    # Uniqueness (U-value equivalent, Check Kinetic Data): scale ka and kd together by 2 and 1/2, refit Rmax.
    ratios = []
    for factor in (2.0, 0.5):
        def scaled(q, factor=factor):
            return fun([p[0] + log10(factor), p[1] + log10(factor), q[0], p[3]])
        _, s2, _ = levenberg_marquardt(scaled, [p[2]], y, [0.0], [1e6], max_iter=20)
        ratios.append(s2 / max(ssr, 1e-12))
    u_value = 100.0 / (1.0 + 10.0 * max(0.0, min(ratios) - 1.0))
    kt = tc * flow_ul_min ** (1.0 / 3.0)
    quality = [
        {"item": "kinetic_constants_range", "status": "pass" if 1e3 <= ka <= 3e9 and 1e-5 <= kd <= 1.0 else "fail"},
        {"item": "parameter_uniqueness", "status": "pass" if u_value < 15 else "warning" if u_value <= 25 else "fail"},
        {"item": "mass_transfer", "status": "pass" if ka * rmax / kt < 1.0 else "warning"},
    ]
    return {"model": "1:1 binding with mass transfer", "ka": _round(ka), "kd": _round(kd), "KD": _round(kd / ka),
            "Rmax": _round(rmax), "tc": _round(tc), "kt": _round(kt), "chi2": _round(chi2), "u_value": _round(u_value, 4),
            "ka_se": _round(se[0] * ka * log(10)) if se[0] is not None else None,
            "kd_se": _round(se[1] * kd * log(10)) if se[1] is not None else None,
            "Rmax_se": _round(se[2]) if se[2] is not None else None, "quality": quality, "cycles": len(data), "points": len(y)}


class BiacoreT200(OfficialOpsMixin, Device):
    asset = "cytiva_biacoret200"
    positions_spec = {"rack": ("microplate_96", "microplate_384")}
    OFFICIAL = biacore_spec()

    def _official_hidden(self):
        return {"detector_mismatch": self._hidden_draw("detector_mismatch", "spr.detector_mismatch"),
                "ifc_carryover_ru": self._hidden_draw("ifc_carryover_ru", "spr.ifc_carryover_ru")}

    def _official_spr_terms(self, ops, index, times, baseline, contact):
        """Active flow-cell artefacts of skipped preparations: air spikes and drift, carryover; plus the bulk mismatch."""
        rng = Random(f"{self._seed}:{self.asset}:{self._active}:official_bubbles:{index}")
        bubble = ops["res"]["bubble"]
        spikes = []
        if bubble > 0:
            for _ in range(int(_v("spr.bubble_spikes_per_cycle"))):
                spikes.append((baseline + rng.uniform(0.1, 0.9) * contact, rng.uniform(*_range("spr.bubble_spike_ru")) * bubble))
        carry = ops["hidden"]["ifc_carryover_ru"] * ops["res"]["carryover"] * _v("spr.carryover_decay_per_cycle") ** index
        extra = []
        for t in times:
            value = bubble * _v("spr.bubble_drift_ru_min") / 60.0 * t
            for center, amplitude in spikes:
                value += amplitude * exp(-0.5 * ((t - center) / 1.5) ** 2)
            if carry and t >= baseline:
                if t < baseline + contact:
                    value += carry * (1.0 - exp(-(t - baseline) / 20.0))
                else:
                    value += carry * (1.0 - exp(-contact / 20.0)) * exp(-(t - baseline - contact) / 60.0)
            extra.append(value)
        mismatch = ops["hidden"]["detector_mismatch"] * ops["res"]["mismatch"]
        self._truth[self._active].setdefault("official_ops", []).append(
            {"cycle": index + 1, "bubble_residual": bubble, "bubble_spikes": len(spikes), "detector_mismatch": mismatch,
             "carryover_ru": carry})
        return extra, mismatch

    def __init__(self, station, **options):
        super().__init__(station, **options)
        self._chip = {fc: {"ligand_ru": 0.0, "activity": 0.0, "ligand_mw": None, "bound_ru": 0.0} for fc in (1, 2, 3, 4)}
        self._ledger["chip"] = {}
        self._plan = []

    def conditions(self, position, carrier):
        method = self.station.method(self.id)
        return sample_clock.Conditions(temperature_c=method["sample_compartment_temperature"])

    def _extra_view(self):
        return {"chip": "Series S Sensor Chip CM5",
                "flow_cells": {str(fc): {"immobilized_level_ru": round(cell["ligand_ru"], 3)} for fc, cell in self._chip.items()}}

    def inspect(self):
        return super().inspect() | self._extra_view()

    # ---------------------------------------------------- immobilization wizard
    def start_immobilize(self, arguments, method):
        if self.official_ops:
            self._official_gate(method, "immobilize")
        carrier, well = self.well_ref(arguments["position"], "rack")
        aim = arguments["aim_for_immobilized_level"]
        fc = method["flow_cell"]
        if self._chip[fc]["ligand_ru"] > 0:
            raise BiophysicsError("CommandRejected", f"flow cell {fc} already carries a ligand", "use another flow_cell")
        flow, contact = method["immobilization_flow_rate"], method["immobilization_contact_time"]
        volume = contact * flow / 60.0 + _p("spr.extra_sample_ul")
        state = self.view(carrier).get(well)
        _require_draw(state, volume)
        item = state.components.get(PROTEIN)
        if item is None:
            raise BiophysicsError("SampleMissing", f"{arguments['position']} needs protein A and at least {volume:.0f} µL",
                                  "load the ligand solution")
        conc = item.amount / state.volume_ul
        rate = _p("spr.coupling_ru_per_ng_ul_s") * conc
        pulses = max(1, min(4, ceil(aim / max(rate * contact, 1e-9))))
        available = state.volume_ul - state.droplet_ul
        if available < pulses * volume:
            pulses = max(1, int(available // volume))
        activation = 420.0
        duration = 2 * activation + pulses * (contact + 60.0)
        job_id = self.begin("immobilize", arguments, method, duration)
        t0 = self.station.time_s + activation
        self._run = {"fc": fc, "aim": aim, "level": 0.0, "pulses": [], "carrier": carrier, "well": well}
        for k in range(pulses):
            self._schedule(t0 + k * (contact + 60.0), lambda k=k: self._pulse(k, flow, contact, volume))
        self._schedule(self.station.time_s + duration, self._finish_immobilize)
        return job_id

    def _pulse(self, index, flow, contact, volume):
        run = self._run
        if run["level"] >= run["aim"]:
            return
        carrier, well = run["carrier"], run["well"]
        state = self.view(carrier).get(well)
        _require_draw(state, volume)
        item = state.components.get(PROTEIN)
        if item is None:
            raise BiophysicsError("SampleMissing", "The ligand solution is missing.", "load the ligand solution")
        conc = item.amount / state.volume_ul
        need = (run["aim"] - run["level"]) / max(_p("spr.coupling_ru_per_ng_ul_s") * conc, 1e-12)
        used = min(contact, need)
        gained = _p("spr.coupling_ru_per_ng_ul_s") * conc * used
        taken = draw(carrier, well, volume)
        ng = gained * _p("spr.flow_cell_area_mm2") * 1e-3 / _p("spr.ru_per_pg_mm2")
        protein = taken[PROTEIN]
        bound = replace(protein, amount=min(ng, protein.amount))
        add_to_ledger(self._ledger["chip"], {PROTEIN: bound})
        rest = dict(taken)
        rest[PROTEIN] = replace(protein, amount=protein.amount - bound.amount)
        add_to_ledger(self._ledger["waste"], sample_state.components(rest))
        # Activity of the immobilized ligand: the active fraction of the protein at coupling time.
        cell = self._chip[run["fc"]]
        activity = sample_types.active_protein(protein) / protein.amount * _p("spr.coupling_activity")
        total = cell["ligand_ru"] + gained
        cell["activity"] = (cell["activity"] * cell["ligand_ru"] + activity * gained) / total if total > 0 else 0.0
        cell["ligand_ru"] = total
        cell["ligand_mw"] = _p("protein_a.molar_mass_g_mol")
        run["level"] = total
        run["pulses"].append({"pulse": index + 1, "contact_time_s": round(used, 3), "level_ru": round(total, 3)})

    def _finish_immobilize(self):
        run = self._run
        level = run["level"] * (1.0 + self._rng.gauss(0.0, 0.002))
        self._truth[self._active]["immobilized_ru"] = run["level"]
        self.finish({"flow_cell": run["fc"], "aim_for_immobilized_level_ru": run["aim"], "immobilized_level_ru": round(level, 2),
                     "aim_reached": run["level"] >= 0.98 * run["aim"], "pulses": run["pulses"]})

    # ---------------------------------------------------- kinetics (multi-cycle)
    def start_kinetics(self, arguments, method):
        ops = self._official_gate(method, "run_kinetics") if self.official_ops else None
        fc = method["flow_cell"]
        if self._chip[fc]["ligand_ru"] <= 0:
            raise BiophysicsError("NoLigand", f"flow cell {fc} has no immobilized ligand", "run immobilize on this flow_cell first")
        flow, contact, dissociation = method["flow_rate"], method["contact_time"], method["dissociation_time"]
        injected = contact * flow / 60.0
        if not 2.0 <= injected <= 350.0:
            raise ValidationError("contact_time", f"contact_time x flow_rate gives {injected:.1f} µL, outside the 2 to 350 µL "
                                  "injection volume", "shorten the contact time or lower the flow rate")
        volume = injected + _p("spr.extra_sample_ul")
        cycles = []
        planned = {}
        for cycle in arguments["cycles"]:
            carrier, well = self.well_ref(cycle["position"], "rack")
            self.reserve_draw(planned, carrier, well, volume)
            cycles.append((carrier, well, cycle))
        regeneration = None
        if arguments.get("regeneration_position"):
            regeneration = self.well_ref(arguments["regeneration_position"], "rack")
            regen_volume = method["regeneration_contact_time"] * flow / 60.0 + _p("spr.extra_sample_ul")
            self.reserve_draw(planned, *regeneration, regen_volume * len(cycles))
        baseline = 30.0
        regen_s = method["regeneration_contact_time"] + 60.0 if regeneration else 0.0
        cycle_s = baseline + contact + dissociation + regen_s
        job_id = self.begin("run_kinetics", arguments, method, cycle_s * len(cycles))
        drift = self.draw_theta(f"{job_id}:drift_ru_min", -_p("spr.drift_ru_min"), _p("spr.drift_ru_min"))
        self._run = {"fc": fc, "cycles": [], "drift": drift, "regeneration": regeneration}
        if ops is not None:
            self._run["ops"] = ops
        t = self.station.time_s
        for index, (carrier, well, cycle) in enumerate(cycles):
            self._schedule(t, lambda i=index, c=carrier, w=well, cy=cycle: self._cycle_start(i, c, w, cy, volume))
            self._schedule(t + baseline + contact + dissociation, lambda i=index: self._cycle_end(i, baseline, contact, dissociation))
            if regeneration:
                self._schedule(t + baseline + contact + dissociation, lambda: self._regenerate(method, regen_volume))
            t += cycle_s
        self._schedule(t, self._finish_kinetics)
        return job_id

    def _cycle_start(self, index, carrier, well, cycle, volume):
        state = self.view(carrier).get(well)
        _require_draw(state, volume)
        item = state.components.get(LIGAND)
        conc = item.amount / state.volume_ul * 1e-3 if item is not None and state.volume_ul > 0 else 0.0
        mw = item.properties["molar_mass_g_mol"] if item is not None else LIGAND_DEFAULTS["molar_mass_g_mol"]
        grams_l = conc * mw
        taken = draw(carrier, well, volume)
        add_to_ledger(self._ledger["waste"], taken)
        self._run["cycles"].append({"cycle": index + 1, "position": cycle["position"], "concentration": cycle["concentration"],
                                    "sample_name": cycle.get("sample_name", ""), "true_m": conc, "grams_l": grams_l, "item": item,
                                    "start_s": self.station.time_s})

    def _cycle_end(self, index, baseline, contact, dissociation):
        run, method = self._run, self.station.method(self.id)
        entry = run["cycles"][index]
        cell, ref = self._chip[run["fc"]], self._chip[1]
        temp = method["analysis_temperature"]
        ka, kd, _, _ = ligand_constants(entry["item"], temp)
        mw = entry["item"].properties["molar_mass_g_mol"] if entry["item"] is not None else LIGAND_DEFAULTS["molar_mass_g_mol"]
        rmax = cell["ligand_ru"] * cell["activity"] * mw / cell["ligand_mw"] * _p("protein_a.sites")
        kt = km_flow_cell(diffusion_estimate(mw, temp), method["flow_rate"]) * mw * 1e9
        dt = 1.0 / method["data_collection_rate"]
        total = baseline + contact + dissociation
        times = [round(k * dt, 9) for k in range(int(round(total / dt)) + 1)]
        segments = [(baseline, baseline + contact, entry["true_m"])]
        bound = two_compartment(times, segments, ka, kd, rmax, kt, r0=cell["bound_ru"], step=_p("spr.integration_step_s"))
        bulk = _p("spr.bulk_ru_per_g_l") * entry["grams_l"]
        excluded = 1.0 - _p("spr.excluded_volume_per_ru") * cell["ligand_ru"]
        drift = run["drift"] / 60.0
        extra = None
        if run.get("ops") is not None:
            extra, mismatch = self._official_spr_terms(run["ops"], index, times, baseline, contact)
        fc_ref, fc_act, diff = [], [], []
        for k, (t, r) in enumerate(zip(times, bound)):
            inj = baseline <= t < baseline + contact
            common = drift * t
            a = r + (bulk * excluded if inj else 0.0) + common + self._rng.gauss(0.0, _p("spr.noise_ru"))
            b = (bulk if inj else 0.0) + common + self._rng.gauss(0.0, _p("spr.noise_ru"))
            if extra is not None:
                a += extra[k] + (bulk * excluded * mismatch if inj else 0.0)
            fc_act.append(a)
            fc_ref.append(b)
            diff.append(a - b)
        cell["bound_ru"] = bound[-1]
        ref["bound_ru"] = 0.0
        end = baseline + contact
        late = [v for t, v in zip(times, diff) if end - 5.0 <= t < end]
        entry.update({"times": times, "fc_ref": fc_ref, "fc_act": fc_act, "diff": diff,
                      "binding_late_ru": sum(late) / len(late) if late else None,
                      "injection_start_s": baseline, "injection_end_s": end})
        self._truth[self._active].setdefault("cycles", []).append({"true_concentration_m": entry["true_m"], "rmax_true_ru": rmax,
                                                                   "kt_true": kt, "ka_true": ka, "kd_true": kd})

    def _regenerate(self, method, volume):
        carrier, well = self._run["regeneration"]
        add_to_ledger(self._ledger["waste"], draw(carrier, well, volume))
        removal = -expm1(-method["regeneration_contact_time"] / _p("spr.regeneration_tau_s"))
        cell = self._chip[self._run["fc"]]
        cell["bound_ru"] *= 1.0 - removal
        cell["activity"] *= 1.0 - _p("spr.regeneration_damage")

    def _finish_kinetics(self):
        run, method = self._run, self.station.method(self.id)
        cycles = []
        for entry in run["cycles"]:
            cycles.append({"cycle": entry["cycle"], "position": entry["position"], "sample_name": entry["sample_name"],
                           "concentration": entry["concentration"], "injection_start_s": entry["injection_start_s"],
                           "injection_end_s": entry["injection_end_s"], "time_s": _series(entry["times"]),
                           "reference_ru": _series(entry["fc_ref"]), "active_ru": _series(entry["fc_act"]),
                           "subtracted_ru": _series(entry["diff"]), "binding_late_ru": _round(entry["binding_late_ru"])})
        blanks = [e for e in run["cycles"] if e["concentration"] == 0]
        samples = [e for e in run["cycles"] if e["concentration"] > 0]
        kinetics = None
        if samples:
            blank = None
            if blanks:
                blank = [sum(values) / len(blanks) for values in zip(*(e["diff"] for e in blanks))]
            data = []
            mw = samples[0]["item"].properties["molar_mass_g_mol"] if samples[0]["item"] is not None else LIGAND_DEFAULTS["molar_mass_g_mol"]
            for e in samples:
                stride = max(1, len(e["times"]) // 300)
                ts = e["times"][::stride]
                ys = [v - (blank[i] if blank else 0.0) for i, v in enumerate(e["diff"])][::stride]
                base = sum(ys[:5]) / 5
                data.append({"t": ts, "y": [v - base for v in ys], "cycle": e["cycle"],
                             "segments": [(e["injection_start_s"], e["injection_end_s"], e["concentration"])]})
            kinetics = fit_kinetics(data, mw, method["flow_rate"])
            kinetics["double_referenced"] = bool(blanks)
        self.finish({"flow_cell": run["fc"], "reference_flow_cell": 1, "cycles": cycles, "kinetics": kinetics})
