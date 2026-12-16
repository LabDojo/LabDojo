"""Batch 5a analytical instruments: Dionex Integrion HPIC, Agilent 1260 SFC, and Shimadzu ICPMS-2030."""

from math import acos, cos, exp, log, log10, pi, sqrt
from random import Random

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import sample_state
from labdojo.simulator.analytical_extra.constants import (
    ANIONS, CARBON_STANDARD, CHIRAL, ELEMENTS, INTERFERENCES, INTERNAL_STANDARDS,
    ISOTOPES, LAMBDA, PARAMETERS, R_GAS, SFC_ACHIRAL, _e, _p,
)
from labdojo.simulator.analytical_extra.runtime import (
    ExtraDevice, OfficialStartMixin, amounts, carbon_ug, migrate, poisson, program_value,
)


# ---------------------------------------------------------------- Dionex Integrion HPIC (RFIC, suppressed conductivity)

IC_COLUMN = "Dionex IonPac AS18 (4 x 250 mm) with AG18 guard"


class IntegrionIC(OfficialStartMixin, ExtraDevice):
    """Eluent generator (KOH), anion-exchange separation, electrolytic suppression and conductivity detection."""

    key = "thermo_dionexintegrion"
    vial_capacity_ul = _p("ic.vial_capacity_ul")
    step_s = 0.1
    OFFICIAL_IMMEDIATE = ("suppressor_on", "suppressor_off", "standby")
    OFFICIAL_START = ("purge", "equilibrate")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._lines_primed = False
        self._purged_volume_ml = 0.0
        self._equilibrated = False
        self._equilibrated_cv = 0.0
        self._equilibrated_signature = None
        self._suppressor_on = False
        self._standby = False
        self._active_method = None

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "purge": {
                "kind": "start", "uses_command": True,
                "description": "prime/purge pump and EGC lines to remove entrained air bubbles",
                "arguments": {
                    "flow": {"type": "number", "unit": "mL/min", "minimum": 0.1, "maximum": 5.0, "default": 2.0, "required": False,
                             "description": "purge flow rate (mL/min)"},
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 60.0, "default": 2.0, "required": False,
                                     "description": "purge duration (min)"},
                },
            },
            "equilibrate": {
                "kind": "start", "uses_command": True,
                "description": "equilibrate the IonPac AS18 column at current flow, KOH concentration and temperature",
                "arguments": {
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 120.0, "default": 10.0, "required": False,
                                     "description": "equilibration duration (min)"},
                },
            },
            "suppressor_on": {"kind": "official_op", "uses_command": False, "arguments": {},
                              "description": "turn on the ADRS 600 electrolytic suppressor to reduce eluent background"},
            "suppressor_off": {"kind": "official_op", "uses_command": False, "arguments": {},
                               "description": "turn off the electrolytic suppressor (elevates KOH conductivity background)"},
            "standby": {"kind": "official_op", "uses_command": False, "arguments": {},
                        "description": "put pump and suppressor into standby (re-equilibrate required before next run)"},
        }

    def _official_telemetry(self):
        """Noisy public pump pressure (psi), CD conductivity (uS/cm), and suppressor current (mA), independent of samples."""
        m = {
            "flow": 1.0,
            "eluent_concentration": 23.0,
            "column_temperature": 30.0,
            "cell_temperature": 35.0,
            "temperature_compensation": 1.7,
            "suppressor_current": 57.0,
        }
        if self._active_method is not None:
            m.update(self._active_method)
        elif self.method is not None:
            m.update(self.method)
        saved = self.method
        self.method = m
        try:
            base_psi = self.pressure_psi()
            bg_us_cm = self.background_us_cm(m["eluent_concentration"])
        finally:
            self.method = saved

        rng = Random(
            f"{self.id}:ic_telemetry:{round(self._time_s, 6)}:"
            f"{int(self._standby)}:{int(self._lines_primed)}:{int(self._equilibrated)}:"
            f"{round(self._equilibrated_cv, 3)}:{int(self._suppressor_on)}:"
            f"{m['flow']}:{m['eluent_concentration']}:{m['column_temperature']}:{m['suppressor_current']}"
        )
        if self._standby:
            pressure_psi = max(0.0, rng.gauss(0.0, 0.5))
            suppressor_ma = 0.0
            conductivity_us_cm = max(0.0, bg_us_cm + rng.gauss(0.0, 1.0))
        else:
            if self._lines_primed:
                pressure_psi = max(0.0, base_psi + rng.gauss(0.0, 3.0))
            else:
                pressure_psi = max(0.0, 0.85 * base_psi + rng.gauss(0.0, 15.0))
            if self._suppressor_on:
                suppressor_ma = max(0.0, float(m["suppressor_current"]) + rng.gauss(0.0, 0.05))
                if not self._equilibrated:
                    eq_deficit = max(0.0, 1.0 - self._equilibrated_cv / _p("ic.equilibration_min_cv"))
                    bg_us_cm += 3.0 * eq_deficit
                cond_sd = 0.02 if bg_us_cm < 20.0 else 0.5
            else:
                suppressor_ma = 0.0
                cond_sd = 2.0
            conductivity_us_cm = max(0.0, bg_us_cm + rng.gauss(0.0, cond_sd))
        return {
            "system_pressure_psi": round(pressure_psi, 1),
            "conductivity_us_cm": round(conductivity_us_cm, 2),
            "suppressor_current_ma": round(suppressor_ma, 2),
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "lines_primed": self._lines_primed,
                "equilibrated": self._equilibrated,
                "equilibrated_cv": round(self._equilibrated_cv, 3),
                "suppressor_on": self._suppressor_on,
                "standby": self._standby,
                **self._official_telemetry(),
            }
        return view

    def _ic_sig(self, method):
        return (method["flow"], method["eluent_concentration"], method["column_temperature"])

    def on_method_changed(self, method):
        self._active_method = dict(method)
        if self.official_ops and self._equilibrated_signature is not None and self._ic_sig(method) != self._equilibrated_signature:
            self._equilibrated = False
            self._equilibrated_cv = 0.0
            self._equilibrated_signature = None

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_ready(now_s)
        self._validate_official_args(arguments, {})
        if command == "suppressor_on":
            if self._standby:
                raise ad.DeviceFault("DeviceInStandby", f"{self.id} is in standby", "call equilibrate first")
            self._time_s = round(now_s + _p("ic.suppressor_actuation_s"), 6)
            self._suppressor_on = True
            return {"suppressor_on": True}
        if command == "suppressor_off":
            self._time_s = round(now_s + _p("ic.suppressor_actuation_s"), 6)
            self._suppressor_on = False
            return {"suppressor_on": False}
        if command == "standby":
            self._time_s = now_s
            self._standby = True
            self._suppressor_on = False
            self._equilibrated = False
            self._equilibrated_cv = 0.0
            self._equilibrated_signature = None
            return {"mode": "standby", "standby": True, "suppressor_on": False, "equilibrated": False}
        raise ad.DeviceFault("UnsupportedAction", f"{self.id} has no immediate command {command!r}",
                             f"use {', '.join(self.OFFICIAL_IMMEDIATE)}")

    def _plan_official(self, command, args, *, method=None):
        m = method or self.method or {"flow": 1.0, "eluent_concentration": 23.0, "column_temperature": 30.0, "max_pressure": 5000.0}
        if command == "purge":
            return args["duration_min"] * 60.0, {"flow": args["flow"]}
        saved = self.method
        self.method = m
        try:
            psi = self.pressure_psi()
            if psi > m["max_pressure"]:
                raise ad.DeviceFault("PressureLimit", f"equilibrate reaches {psi:.0f} psi, above {m['max_pressure']} psi", "lower flow")
            dead_ml = self.dead_volume_ml()
        finally:
            self.method = saved
        return args["duration_min"] * 60.0, {"flow": m["flow"], "dead_ml": dead_ml, "sig": self._ic_sig(m)}

    def _apply_official_job(self, command, state, elapsed_s, *, status):
        elapsed_min = elapsed_s / 60.0
        if command == "purge":
            vol = state["flow"] * elapsed_min
            if elapsed_s > 0:
                self._equilibrated = False
                self._equilibrated_cv = 0.0
                self._equilibrated_signature = None
                self._purged_volume_ml += vol
                if self._purged_volume_ml >= _p("ic.purge_min_volume_ml") - 1e-9:
                    self._lines_primed = True
            return {"purged_volume_ml": round(vol, 3), "lines_primed": self._lines_primed}
        if elapsed_s > 0:
            self._standby = False
            if self._equilibrated_signature != state["sig"]:
                self._equilibrated_cv = 0.0
                self._equilibrated_signature = state["sig"]
            self._equilibrated_cv += (state["flow"] * elapsed_min / state["dead_ml"]) if state["dead_ml"] > 0 else 0.0
            self._equilibrated = self._equilibrated_cv >= _p("ic.equilibration_min_cv") - 1e-9
        return {"column_volumes": round(self._equilibrated_cv, 3), "equilibrated": self._equilibrated, "standby": self._standby}

    def _validate_sequence(self, rows, method):
        if self.official_ops and self._standby:
            raise ad.DeviceFault("DeviceInStandby", f"{self.id} is in standby", "call equilibrate before running")

    def position_names(self):
        return tuple(str(i) for i in range(1, _p("ic.vial_positions") + 1))

    def _draw_theta(self, rng):
        return {"drift_us_cm_s": rng.uniform(-1, 1) * _p("ic.drift_us_cm_h") / 3600}

    def _carryover_fraction(self):
        return _p("ic.carryover_fraction")

    def concentration_mm(self, time_min):
        return program_value(self.method["eluent_concentration"], self.method.get("timetable", []), "concentration", time_min)

    def max_concentration(self):
        return max([self.method["eluent_concentration"]] + [row["concentration"] for row in self.method.get("timetable", [])])

    def dead_volume_ml(self):
        return _p("ic.column_volume_ml") * _p("ic.column_porosity")

    def pressure_psi(self):
        temperature = self.method["column_temperature"]
        return _p("ic.pressure_psi_at_1ml") * self.method["flow"] * ad.water_viscosity_pas(temperature) / ad.water_viscosity_pas(30.0)

    def required_current_ma(self, concentration_mm):
        return _p("ic.suppressor_current_factor") * concentration_mm * self.method["flow"]

    def suppression(self, concentration_mm):
        """Share of the eluent cations the suppressor exchanges: current x efficiency over F c Q."""
        if self.official_ops and not self._suppressor_on:
            return 0.0
        need = self.required_current_ma(concentration_mm)
        return 1.0 if need <= 0 else min(1.0, self.method["suppressor_current"] / need)

    def temperature_factor(self):
        d = self.method["cell_temperature"] - 25.0
        return (1 + _p("ic.true_temperature_coefficient") / 100 * d) / (1 + self.method["temperature_compensation"] / 100 * d)

    def background_us_cm(self, concentration_mm):
        s = self.suppression(concentration_mm)
        return (_p("ic.water_background_us_cm") * s + (1 - s) * concentration_mm * (LAMBDA["K"] + LAMBDA["OH"]) * 1e4) * self.temperature_factor()

    def retention(self, props, temperature_c):
        flow = self.method["flow"]
        t0 = self.dead_volume_ml() / flow * 60
        dwell = _p("ic.delay_volume_ul") / 1000 / flow * 60
        thermal = exp(-props["dh_kj_mol"] * 1000 / R_GAS * (1 / (temperature_c + 273.15) - 1 / 303.15))
        reference = _p("ic.reference_eluent_mm")
        z = abs(props["charge"])

        def k_at(program_s):
            return props["k_ref"] * (max(1e-3, self.concentration_mm(program_s / 60)) / reference) ** (-z) * thermal

        return migrate(k_at, t0, dwell, self.method["run_time"] * 60 * 1.5 + t0, self.step_s) + (t0,)

    def peak_sd_s(self, props, retention_s, k_elution, k_initial, t0):
        dp = _p("ic.particle_um") * 1e-4
        length = 25.0
        diffusion = props["diffusion_m2_s"] * 1e4 * (self.method["column_temperature"] + 273.15) / 298.15 \
            * ad.water_viscosity_pas(25.0) / ad.water_viscosity_pas(self.method["column_temperature"])
        reduced = length / t0 * dp / diffusion
        height = (ad._p("column.reduced_a") + ad._p("column.reduced_b") / reduced + ad._p("column.reduced_c") * reduced) * dp
        plates = length / height
        flow = self.method["flow"]
        injection = self.method["injection_volume"] / 1000 / flow * 60 / sqrt(12) / (1 + k_initial)
        extra = ad._p("column.extra_column_sd_ul") / 1000 / flow * 60
        return sqrt((t0 * (1 + k_elution) / sqrt(plates)) ** 2 + injection ** 2 + extra ** 2)

    def _plan_row(self, index, row, clock):
        inject = clock + _p("ic.injection_cycle_s")
        end = inject + self.method["run_time"] * 60
        entry = self._row_entry(index, row, inject, end, end, self.method["injection_volume"])
        entry["draw_ul"] = self.method["injection_volume"] + self.method["flush_volume"]
        return entry

    def _measure(self, entry, sample):
        flow_m3_s = self.method["flow"] * 1e-6 / 60
        rate = self.method["data_collection_rate"]
        times = ad._grid(self.method["run_time"], rate)
        temperature_factor = self.temperature_factor()
        bands = []
        for name, amount in sample.items():
            props = ANIONS.get(name)
            if props is None or amount <= 0:
                continue
            tr, k_e, k_i, t0 = self.retention(props, self.method["column_temperature"])
            if tr is None:
                continue
            sd = self.peak_sd_s(props, tr, k_e, k_i, t0)
            z = abs(props["charge"])
            s = self.suppression(self.concentration_mm(max(0.0, tr - t0) / 60))
            suppressed = props["lambda_s_m2_mol"] + z * LAMBDA["H"]
            if name == "inorganic_carbon":
                suppressed *= _p("ic.carbonate_dissociation")
            lam = s * suppressed + (1 - s) * (props["lambda_s_m2_mol"] - z * LAMBDA["OH"])
            area = lam * amount * 1e-9 / flow_m3_s * 1e4 * temperature_factor  # µS/cm s
            bands.append((tr, sd, area))
            self._truth[self._active]["injections"][-1].setdefault("retention_s", {})[name] = tr
        eq_deficit = 0.0 if (not self.official_ops or self._equilibrated) else max(0.0, 1.0 - self._equilibrated_cv / _p("ic.equilibration_min_cv"))
        unpurged = self.official_ops and not self._lines_primed
        ideal = []
        spike_rng = Random(f"{self.key}:spikes:{entry['row']}") if unpurged else None
        spike_ts = [self.method["run_time"] * 60 * f for f in (0.2, 0.55, 0.8)] if unpurged else ()
        spike_amp = _p("ic.unpurged_spike_us_cm")
        for t in times:
            background = self.background_us_cm(self.concentration_mm(t / 60))
            val = background + sum(a * exp(-0.5 * ((t - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, a in bands)
            if unpurged:
                val += sum(spike_amp * exp(-0.5 * ((t - c) / 1.2) ** 2) for c in spike_ts) * (0.8 + 0.4 * (spike_rng.random() > 0.5))
            ideal.append(val)
        rise = self.method["rise_time"]
        excess = max(0.0, self.method["suppressor_current"] / max(1e-9, self.required_current_ma(self.max_concentration())) - 1.0)
        noise = _p("ic.noise_us_cm") * sqrt(0.5 / max(rise, 0.05)) * (1 + _p("ic.excess_current_noise") * excess)
        drift = self._theta["drift_us_cm_s"]
        if self.official_ops:
            if unpurged:
                noise *= _p("ic.unpurged_noise_multiplier")
            elif eq_deficit > 0:
                noise *= 1.0 + 3.0 * eq_deficit
            if eq_deficit > 0:
                drift += (_p("ic.unequilibrated_drift_us_cm_min") / 60.0) * eq_deficit
        signal = ad.detector_trace(times, ideal, rise, noise, drift, self._rng)
        minutes = [t / 60 for t in times]
        table = ad.integrate(minutes, signal, noise_window=(0.0, min(0.5, self.method["run_time"] / 10)), baseline_window=2.0,
                             area_scale=1.0)
        peaks = ad.rounded_peaks(table, {"time": "retention_time_min", "area": "area_us_min", "height": "height_us_cm",
                                         "width_50": "width_50_min", "area_percent": "area_percent", "plates": "plates",
                                         "resolution": "resolution", "tailing_factor": "tailing_factor",
                                         "signal_to_noise": "signal_to_noise"})
        responses = {}
        for peak in peaks:
            peak["name"] = None
        for component in self.method.get("components", []):
            inside = [p for p in peaks if abs(p["retention_time_min"] - component["retention_time"]) <= component["window"] and p["name"] is None]
            if inside:
                best = max(inside, key=lambda p: p["area_us_min"])
                best["name"] = component["name"]
                responses[component["name"]] = best["area_us_min"]
        self._calibrate(entry, responses)
        for peak in peaks:
            value, flag = (self.calibration.quantify(peak["name"], peak["area_us_min"]) if peak["name"] else (None, "unnamed"))
            peak["amount_mg_l"] = ad._round(value * entry["dilution_factor"]) if value is not None else None
            peak["quantitation"] = flag
        record = self._head(entry) | {
            "injection_volume_ul": entry["volume_ul"], "dilution_factor": entry["dilution_factor"],
            "max_pressure_psi": round(self.pressure_psi(), 1),
            "background_conductivity_us_cm": ad._round(sum(signal[:5]) / min(5, len(signal))),
            "signal": {"label": "CD_1, conductivity", "x_unit": "min", "y_unit": "µS/cm", "data_rate_hz": rate,
                       "x": [round(m, 5) for m in minutes], "y": [ad._round(v, 7) for v in signal]},
            "noise_us_cm": ad._round(table["noise_sd"]), "peaks": peaks, "calibration": self.calibration.public()}
        return record


# ---------------------------------------------------------------- 1260 Infinity III SFC

SFC_COLUMNS = {
    "chiral amylose tris(3,5-dimethylphenylcarbamate), 4.6 x 150 mm, 3 µm": dict(length_mm=150.0, id_mm=4.6, dp_um=3.0, chiral=True, max_bar=400.0),
    "achiral 2-ethylpyridine, 3.0 x 100 mm, 1.8 µm": dict(length_mm=100.0, id_mm=3.0, dp_um=1.8, chiral=False, max_bar=600.0),
}
MODIFIERS = {"methanol": dict(strength=1.0, selectivity=1.0), "ethanol": dict(strength=0.8, selectivity=1.15),
             "isopropanol": dict(strength=0.6, selectivity=1.3)}
PARAMETERS["sfc.columns"] = _e(tuple(SFC_COLUMNS), "-", "assumption", "column dimensions from the names; pressure limits assumed",
                               "死体积、柱效、柱压与手性选择性")
PARAMETERS["sfc.modifiers"] = _e({k: dict(v) for k, v in MODIFIERS.items()}, "1", "assumption",
                                 "elution strength (k multiplier 1/strength) and enantioselectivity factor on ln alpha of the modifiers",
                                 "改性剂种类改变保留和选择性")


def _cubic_roots(a, b, c):
    """Real roots of z^3 + a z^2 + b z + c = 0."""
    q = (a * a - 3 * b) / 9
    r = (2 * a ** 3 - 9 * a * b + 27 * c) / 54
    if r * r < q ** 3:
        theta = acos(max(-1.0, min(1.0, r / sqrt(q ** 3))))
        return sorted(-2 * sqrt(q) * cos((theta + shift) / 3) - a / 3 for shift in (0.0, 2 * pi, -2 * pi))
    big = -(abs(r) + sqrt(r * r - q ** 3)) ** (1 / 3) * (1 if r >= 0 else -1)
    small = q / big if big != 0 else 0.0
    return [big + small - a / 3]


def co2_density(temperature_k, pressure_abs_pa):
    """Peng-Robinson density of pure CO2 (kg/m3), dense root of the closed-form cubic. About 5 to 10 % low in the dense region."""
    tc, pc_, omega = _p("sfc.co2_critical")
    a = 0.45724 * R_GAS ** 2 * tc ** 2 / pc_
    b = 0.07780 * R_GAS * tc / pc_
    kappa = 0.37464 + 1.54226 * omega - 0.26992 * omega ** 2
    alpha = (1 + kappa * (1 - sqrt(temperature_k / tc))) ** 2
    big_a = a * alpha * pressure_abs_pa / (R_GAS * temperature_k) ** 2
    big_b = b * pressure_abs_pa / (R_GAS * temperature_k)
    roots = _cubic_roots(-(1 - big_b), big_a - 3 * big_b ** 2 - 2 * big_b, -(big_a * big_b - big_b ** 2 - big_b ** 3))
    z = min(r for r in roots if r > big_b)
    return pressure_abs_pa * 0.0440095 / (z * R_GAS * temperature_k)



class SFC1260(OfficialStartMixin, ad.LiquidChromatograph):
    """CO2 with an alcohol modifier gradient; retention from modifier share and CO2 density at the column."""

    key = "agilent_1260sfc"
    prefix = "sfc"
    vial_capacity_ul = _p("sfc.vial_capacity_ul")
    step_s = 0.05
    OFFICIAL_IMMEDIATE = ("standby",)
    OFFICIAL_START = ("purge", "equilibrate")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._lines_primed = False
        self._purged_volume_ml = 0.0
        self._equilibrated = False
        self._equilibrated_cv = 0.0
        self._equilibrated_signature = None
        self._standby = False
        self._bpr_override = None

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "purge": {
                "kind": "start", "uses_command": True,
                "description": "prime/purge the SFC CO2 and modifier pumps",
                "arguments": {
                    "flow": {"type": "number", "unit": "mL/min", "minimum": 0.001, "maximum": 5.0, "default": 2.0, "required": False,
                             "description": "purge flow rate (mL/min)"},
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 60.0, "default": 2.0, "required": False,
                                     "description": "purge duration (min)"},
                    "purge_valve": {"type": "boolean", "enum": [False, True], "default": True, "required": False,
                                    "description": "True opens bypass purge valve; False routes through column"},
                },
            },
            "equilibrate": {
                "kind": "start", "uses_command": True,
                "description": "equilibrate CO2 density, back pressure regulator and modifier composition",
                "arguments": {
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 120.0, "default": 5.0, "required": False,
                                     "description": "equilibration duration (min)"},
                },
            },
            "standby": {"kind": "official_op", "uses_command": False, "arguments": {},
                        "description": "put SFC pumps, BPR heater and DAD into standby (re-equilibrate required)"},
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "lines_primed": self._lines_primed,
                "equilibrated": self._equilibrated,
                "equilibrated_cv": round(self._equilibrated_cv, 3),
                "standby": self._standby,
            }
        return view

    def _sfc_sig(self, method):
        return (method["column"], method["modifier"], method["column_temperature"], method["bpr_pressure"])

    def on_method_changed(self, method):
        if self.official_ops and self._equilibrated_signature is not None and self._sfc_sig(method) != self._equilibrated_signature:
            self._equilibrated = False
            self._equilibrated_cv = 0.0
            self._equilibrated_signature = None

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_ready(now_s)
        self._validate_official_args(arguments, {})
        if command == "standby":
            self._time_s = now_s
            self._standby = True
            self._equilibrated = False
            self._equilibrated_cv = 0.0
            self._equilibrated_signature = None
            return {"mode": "standby", "standby": True, "equilibrated": False}
        raise ad.DeviceFault("UnsupportedAction", f"{self.id} has no immediate command {command!r}", "use standby")

    def _plan_official(self, command, args, *, method=None):
        m = method or self.method or {
            "column": "chiral amylose tris(3,5-dimethylphenylcarbamate), 4.6 x 150 mm, 3 µm",
            "flow": 2.0, "modifier": "methanol", "solvent_b": 10.0, "timetable": [], "stoptime": 5.0,
            "posttime": 0.0, "column_temperature": 40.0, "bpr_pressure": 130.0, "max_pressure": 400.0,
        }
        saved = self.method
        self.method = m
        try:
            if command == "purge":
                if not args["purge_valve"]:
                    m_flow = m | {"flow": args["flow"]}
                    self.method = m_flow
                    p = self.pump_pressure_bar(0.2)
                    lim = min(m["max_pressure"], self._column()["max_bar"], self._pump_limit())
                    if p > lim:
                        raise ad.DeviceFault("PressureLimit", f"purge reaches {p:.1f} bar, above {lim:.1f} bar", "open purge_valve")
                return args["duration_min"] * 60.0, {"flow": args["flow"], "purge_valve": args["purge_valve"]}
            p, lim = self.run_pressure_profile(), self.pressure_limit_bar()
            if p > lim:
                raise ad.DeviceFault("PressureLimit", f"equilibrate reaches {p:.1f} bar, above {lim:.1f} bar", "lower flow or bpr")
            dead_ml = self.dead_volume_ml()
        finally:
            self.method = saved
        return args["duration_min"] * 60.0, {"flow": m["flow"], "dead_ml": dead_ml, "sig": self._sfc_sig(m)}

    def _apply_official_job(self, command, state, elapsed_s, *, status):
        elapsed_min = elapsed_s / 60.0
        if command == "purge":
            vol = state["flow"] * elapsed_min
            if elapsed_s > 0:
                self._equilibrated = False
                self._equilibrated_cv = 0.0
                self._equilibrated_signature = None
                if state["purge_valve"]:
                    self._purged_volume_ml += vol
                    if self._purged_volume_ml >= _p("sfc.purge_min_volume_ml") - 1e-9:
                        self._lines_primed = True
            return {"purged_volume_ml": round(vol, 3), "lines_primed": self._lines_primed}
        if elapsed_s > 0:
            self._standby = False
            if self._equilibrated_signature != state["sig"]:
                self._equilibrated_cv = 0.0
                self._equilibrated_signature = state["sig"]
            self._equilibrated_cv += (state["flow"] * elapsed_min / state["dead_ml"]) if state["dead_ml"] > 0 else 0.0
            self._equilibrated = self._equilibrated_cv >= _p("sfc.equilibration_min_cv") - 1e-9
        return {"column_volumes": round(self._equilibrated_cv, 3), "equilibrated": self._equilibrated, "standby": self._standby}

    def _validate_sequence(self, rows, method):
        if self.official_ops and self._standby:
            raise ad.DeviceFault("DeviceInStandby", f"{self.id} is in standby", "call equilibrate before running")

    def position_names(self):
        return tuple(f"D{drawer}{half}-{row}{column}" for drawer in range(1, 5) for half in "FB" for row in "ABCDEF"
                     for column in range(1, 10))

    def _column(self):
        return SFC_COLUMNS[self.method["column"]]

    def dead_volume_ml(self):
        c = self._column()
        return _p("sfc.total_porosity") * pi * (c["id_mm"] / 20) ** 2 * c["length_mm"] / 10

    def _dwell_ml(self):
        low, high = _p("sfc.delay_volume_ul")
        lo_bpr, hi_bpr = _p("sfc.bpr_bar")
        f = min(1.0, max(0.0, (self.method["bpr_pressure"] - lo_bpr) / (hi_bpr - lo_bpr)))
        return (low + f * (high - low)) / 1000

    def _cycle_s(self):
        return _p("sfc.injection_cycle_s")

    def _pump_limit(self):
        return _p("sfc.pressure_limit_bar")

    def _carryover_fraction(self):
        return _p("sfc.carryover_fraction") if self.method.get("needle_wash", True) else ad._p("hplc.carryover_no_wash_fraction")

    def _draw_theta(self, rng):
        return {"drift_au_s": rng.uniform(-1, 1) * _p("sfc.dad_drift_au_h") / 3600}

    @staticmethod
    def viscosity(phi):
        co2, modifier = _p("sfc.viscosity_pas")
        phi = min(1.0, max(0.0, phi))
        return exp(phi * log(modifier) + (1 - phi) * log(co2))

    def column_drop_bar(self, phi):
        """Kozeny-Carman pressure drop over the packed bed."""
        c = self._column()
        area = pi * (c["id_mm"] / 2000) ** 2
        u = self.method["flow"] * 1e-6 / 60 / area
        e = _p("sfc.bed_porosity")
        return 180.0 * self.viscosity(phi) * u * c["length_mm"] / 1000 * (1 - e) ** 2 / (e ** 3 * (c["dp_um"] * 1e-6) ** 2) / 1e5

    def pump_pressure_bar(self, phi):
        extra = _p("sfc.extra_column_pa_per_m3_s") * self.viscosity(phi) / 1e-4 * self.method["flow"] * 1e-6 / 60 / 1e5
        return self.method["bpr_pressure"] + self.column_drop_bar(phi) + extra

    def pressure_bar(self, phi, flow_ml_min, temperature_c):
        return self.pump_pressure_bar(phi)

    def run_pressure_profile(self):
        times = [0.0] + [row["time"] for row in self.method.get("timetable", [])] + [self.method["stoptime"]]
        return max(self.pump_pressure_bar(self.composition(t) / 100) for t in times)

    def density(self, phi):
        """CO2 density at the mean column pressure and the column temperature (kg/m3)."""
        bpr = self._bpr_override if self._bpr_override is not None else self.method["bpr_pressure"]
        pressure = (bpr + self.column_drop_bar(phi) / 2) * 1e5 + 101325.0
        return co2_density(self.method["column_temperature"] + 273.15, pressure)

    def k_factor(self, props, phi, temperature_c):
        reference_t, reference_p = _p("sfc.reference_density_point")
        rho_ref = co2_density(reference_t, reference_p + 101325.0)
        modifier = MODIFIERS[self.method["modifier"]]
        k = 10 ** (props["sfc_a"] - _p("sfc.modifier_slope") * log10(max(phi * modifier["strength"], _p("sfc.phi_min"))))
        k *= exp(-_p("sfc.density_coefficient") * (self.density(phi) / rho_ref - 1))
        if self._column()["chiral"] and props.get("alpha_ref", 1.0) != 1.0:
            t = temperature_c + 273.15
            ln_alpha = log(props["alpha_ref"]) - _p("sfc.enantioselectivity_enthalpy_kj_mol") * 1000 / R_GAS * (1 / t - 1 / 313.15)
            k *= exp(ln_alpha * modifier["selectivity"])
        return k

    def sfc_retention(self, props):
        flow = self.method["flow"]
        t0 = self.dead_volume_ml() / flow * 60
        dwell = self._dwell_ml() / flow * 60
        temperature = self.method["column_temperature"]
        cache = {}

        def k_at(program_s):
            phi = round(self.composition(program_s / 60) / 100, 6)
            if phi not in cache:
                cache[phi] = self.k_factor(props, phi, temperature)
            return cache[phi]

        return migrate(k_at, t0, dwell, self.method["stoptime"] * 60 * 1.5 + t0, self.step_s) + (t0,)

    def _measure(self, entry, sample):
        flow = self.method["flow"]
        pressure = self.run_pressure_profile()
        rate = ad.peakwidth_entry(self.method["peakwidth"])
        times = ad._grid(self.method["stoptime"], rate[2])
        wavelength = self.method["wavelength"]
        c = self._column()
        plates = c["length_mm"] / 1000 / (_p("sfc.plate_height_dp") * c["dp_um"] * 1e-6)
        eq_deficit = 0.0 if (not self.official_ops or self._equilibrated) else max(0.0, 1.0 - self._equilibrated_cv / _p("sfc.equilibration_min_cv"))
        unpurged = self.official_ops and not self._lines_primed
        self._bpr_override = max(80.0, self.method["bpr_pressure"] - _p("sfc.unequilibrated_bpr_deficit_bar") * eq_deficit) if eq_deficit > 0 else None
        try:
            bands = []
            for name, amount in sample.items():
                props = CHIRAL.get(name) or (SFC_ACHIRAL[name] | ad.SMALL_MOLECULES[name] if name in SFC_ACHIRAL else None)
                if props is None or amount <= 0:
                    continue
                tr, k_e, k_i, t0 = self.sfc_retention(props)
                if tr is None:
                    continue
                sd = sqrt((t0 * (1 + k_e)) ** 2 / plates + ((13e-3 / flow * 60) ** 2 + (entry["volume_ul"] / 1000 / flow * 60) ** 2) / 12)
                area_au_s = ad.uv_extinction(props, wavelength) * _p("sfc.flow_cell_path_cm") * amount * 1e-9 / (flow / 60 / 1000)
                bands.append((tr, sd, area_au_s))
                self._truth[self._active]["injections"][-1].setdefault("retention_s", {})[name] = tr
        finally:
            self._bpr_override = None
        stray = ad._p("hplc.stray_light_fraction")
        ideal = []
        spike_ts = [self.method["stoptime"] * 60 * f for f in (0.22, 0.58, 0.84)] if unpurged else ()
        spike_amp = _p("sfc.unpurged_bubble_spike_mau")
        for time_s in times:
            absorbance = sum(area * exp(-0.5 * ((time_s - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, area in bands)
            val = 1000 * -log10((10 ** -absorbance + stray) / (1 + stray))
            if unpurged:
                val += sum(spike_amp * exp(-0.5 * ((time_s - c) / 1.0) ** 2) for c in spike_ts)
            ideal.append(val)
        noise = 1000 * ad.response_noise_sd(_p("sfc.dad_noise_au"), rate[1])
        drift = 1000 * self._theta["drift_au_s"]
        if self.official_ops:
            if unpurged:
                noise *= _p("sfc.unpurged_noise_multiplier")
            if eq_deficit > 0:
                drift += (_p("sfc.unequilibrated_drift_mau_min") / 60.0) * eq_deficit
        signal = ad.detector_trace(times, ideal, rate[1], noise, drift, self._rng)
        minutes = [t / 60 for t in times]
        table = ad.integrate(minutes, signal, noise_window=(0.0, min(0.5, self.method["stoptime"] / 10)), baseline_window=2.0,
                             height_reject=self.method.get("height_reject", 0.0), area_reject=self.method.get("area_reject", 0.0))
        return {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"], "sample_name": entry["sample_name"],
                "status": "completed", "injection_volume_ul": entry["volume_ul"], "injected_s": entry["inject_s"],
                "max_pressure_bar": round(pressure, 2), "bpr_pressure_bar": self.method["bpr_pressure"],
                "signal": {"label": f"DAD1 A, Sig={wavelength:g} nm", "x_unit": "min", "y_unit": "mAU", "data_rate_hz": rate[2],
                           "x": [round(m, 5) for m in minutes], "y": [round(v, 5) for v in signal]},
                "noise_mau": ad._round(table["noise_sd"]),
                "peaks": ad.rounded_peaks(table, {"time": "retention_time_min", "area": "area_mau_s", "height": "height_mau",
                                                  "width_50": "width_50_min", "area_percent": "area_percent", "plates": "plates",
                                                  "resolution": "resolution", "tailing_factor": "tailing_factor",
                                                  "signal_to_noise": "signal_to_noise"})}


# ---------------------------------------------------------------- ICPMS-2030

def _component_mass_ng(name, amount):
    """Dissolved-solid mass (ng) of an amount, for the matrix load; solvents and the trace elements are not solids."""
    unit = sample_state.component_type(name).unit
    if name.startswith("solvent_") or name.startswith("element_") or unit == "µL":
        return 0.0
    if name in ANIONS:
        return amount * ANIONS[name]["molar_mass_g_mol"]
    if unit == "nmol":
        return amount * (12.011 if name == CARBON_STANDARD else 310.35)
    if unit == "mg":
        return amount * 1e6
    if unit == "µg":
        return amount * 1e3
    if unit == "ng":
        return amount
    return 0.0


class ICPMS2030(OfficialStartMixin, ExtraDevice):
    """Pneumatic nebulization into an argon plasma, quadrupole mass filter, helium collision cell with KED."""

    key = "shimadzu_icpms2030"
    vial_capacity_ul = _p("icp.vial_capacity_ul")
    settling_s = 0.002  # simulation settling time
    OFFICIAL_IMMEDIATE = ("extinguish_plasma", "standby")
    OFFICIAL_START = ("ignite_plasma", "auto_tune")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._plasma_ignited = False
        self._tuned = False
        self._tuned_s = 0.0
        self._tuned_signature = None
        self._standby = False

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "ignite_plasma": {"kind": "start", "uses_command": True, "arguments": {},
                              "description": "purge torch and ignite argon ICP plasma before tuning or running"},
            "extinguish_plasma": {"kind": "official_op", "uses_command": False, "arguments": {},
                                  "description": "extinguish the argon ICP plasma (clears tuning)"},
            "auto_tune": {
                "kind": "start", "uses_command": True,
                "description": "optimize torch alignment and ion lens voltages to restore sensitivity and suppress oxides",
                "arguments": {
                    "duration_s": {"type": "number", "unit": "s", "minimum": 10.0, "maximum": 300.0, "default": 60.0,
                                   "required": False, "description": "auto-tune duration (s)"},
                },
            },
            "standby": {"kind": "official_op", "uses_command": False, "arguments": {},
                        "description": "extinguish plasma and put ICP-MS into standby"},
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "plasma_ignited": self._plasma_ignited,
                "tuned": self._tuned,
                "tuned_s": round(self._tuned_s, 3),
                "standby": self._standby,
            }
        return view

    def _icp_sig(self, method):
        return (method["rf_power"], method["carrier_gas_flow"], method["cell_gas_flow"])

    def on_method_changed(self, method):
        if self.official_ops and self._tuned_signature is not None and self._icp_sig(method) != self._tuned_signature:
            self._tuned = False
            self._tuned_s = 0.0
            self._tuned_signature = None

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_ready(now_s)
        self._validate_official_args(arguments, {})
        self._time_s = now_s
        self._plasma_ignited = False
        self._tuned = False
        self._tuned_s = 0.0
        self._tuned_signature = None
        if command == "standby":
            self._standby = True
            return {"mode": "standby", "standby": True, "plasma_ignited": False, "tuned": False}
        if command == "extinguish_plasma":
            return {"plasma_ignited": False, "tuned": False}
        raise ad.DeviceFault("UnsupportedAction", f"{self.id} has no immediate command {command!r}",
                             f"use {', '.join(self.OFFICIAL_IMMEDIATE)}")

    def _plan_official(self, command, args, *, method=None):
        m = method or self.method or {"rf_power": 1200.0, "carrier_gas_flow": 0.7, "cell_gas_flow": 0.0}
        if command == "ignite_plasma":
            return _p("icp.ignite_duration_s"), {"target_s": _p("icp.ignite_duration_s")}
        if not self._plasma_ignited:
            raise ad.DeviceFault("PlasmaNotIgnited", f"{self.id} plasma is not ignited", "call ignite_plasma before auto_tune")
        return args["duration_s"], {"sig": self._icp_sig(m)}

    def _apply_official_job(self, command, state, elapsed_s, *, status):
        if command == "ignite_plasma":
            if status == "completed" and elapsed_s >= state["target_s"] - 1e-6:
                self._plasma_ignited = True
                self._standby = False
            return {"plasma_ignited": self._plasma_ignited, "standby": self._standby, "elapsed_s": round(elapsed_s, 3)}
        if elapsed_s > 0:
            if self._tuned_signature != state["sig"]:
                self._tuned_s = 0.0
                self._tuned_signature = state["sig"]
            self._tuned_s += elapsed_s
            self._tuned = self._tuned_s >= _p("icp.tune_min_s") - 1e-6
        return {"tuned": self._tuned, "tuned_s": round(self._tuned_s, 3), "elapsed_s": round(elapsed_s, 3)}

    def _validate_sequence(self, rows, method):
        if self.official_ops:
            if self._standby:
                raise ad.DeviceFault("DeviceInStandby", f"{self.id} is in standby", "call ignite_plasma before running")
            if not self._plasma_ignited:
                raise ad.DeviceFault("PlasmaNotIgnited", f"{self.id} plasma is not ignited", "call ignite_plasma before running")

    def position_names(self):
        return tuple(str(i) for i in range(1, _p("icp.vial_positions") + 1))

    def _draw_theta(self, rng):
        low, high = _p("icp.dead_time_ns")
        return {"dead_time_ns": rng.uniform(low, high)}

    def measured_isotopes(self):
        names = list(self.method["isotopes"])
        for assignment in self.method.get("internal_standard_assignment", []):
            if assignment["internal_standard"] not in names:
                names.append(assignment["internal_standard"])
        if self.method["internal_standard"] != "none" and self.method["internal_standard"] not in names:
            names.append(self.method["internal_standard"])
        return names

    def acquisition_s(self):
        m = self.method
        return m["replicates"] * m["sweeps"] * len(self.measured_isotopes()) * (m["dwell_time"] + self.settling_s)

    def _plan_row(self, index, row, clock):
        inject = clock + self.method["uptake_time"]
        end = inject + self.acquisition_s()
        volume = _p("icp.uptake_ml_min") * 1000 / 60 * (self.method["uptake_time"] + self.acquisition_s())
        return self._row_entry(index, row, inject, end, end + self.method["rinse_time"], volume)

    def _route(self, entry):
        """Trace elements leave a memory in the introduction system that washes out during rinse and uptake; the
        released share during the acquisition adds to this row's signal. Everything else goes to the drain."""
        taken = amounts(entry["taken"])
        gap = self.method["rinse_time"] + self.method["uptake_time"]
        acquisition = self.acquisition_s()
        during = {}
        for name, mass in list(self._ledger["carryover"].items()):
            tau = _p("icp.mercury_memory_tau_s") if name == "element_Hg" else _p("icp.memory_tau_s")
            remain = mass * exp(-gap / tau)
            during[name] = remain * (1 - exp(-acquisition / tau))
            self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + mass - remain + during[name]
            self._ledger["carryover"][name] = remain - during[name]
        for name, amount in taken.items():
            deposit = amount * _p("icp.memory_fraction") if name.startswith("element_") else 0.0
            self._ledger["carryover"][name] = self._ledger["carryover"].get(name, 0.0) + deposit
            self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + amount - deposit
        entry["memory_ng"] = during
        return taken

    def ionization(self, ie_ev):
        """Saha ionization fraction at the plasma ionization temperature (partition function ratio taken as 2)."""
        t0, slope = _p("icp.ion_temperature_k")
        t = t0 + slope * (self.method["rf_power"] - 1200.0)
        ratio = 2 * 2.4e15 * t ** 1.5 / _p("icp.electron_density_cm3") * exp(-ie_ev * 11604.518 / t)
        return ratio / (1 + ratio)

    def sensitivity(self, isotope, tds_mg_l):
        symbol, mass_number, abundance = ISOTOPES[isotope]
        element = ELEMENTS[symbol]
        optimum, width = _p("icp.carrier_gas_optimum_l_min")
        carrier = exp(-0.5 * ((self.method["carrier_gas_flow"] - optimum) / width) ** 2)
        matrix = 1 / (1 + tds_mg_l / _p("icp.matrix_tds_mg_l") * (115 / mass_number) ** _p("icp.matrix_mass_exponent"))
        washin = 1 - exp(-self.method["uptake_time"] / _p("icp.washin_tau_s"))
        return (_p("icp.sensitivity_cps_per_ug_l") * self.method["rf_power"] / 1400 * carrier * self.ionization(element["ie_ev"])
                * abundance * 115 / element["mass"] * (mass_number / 115) ** _p("icp.mass_response_exponent") * matrix * washin
                * exp(-_p("icp.helium_analyte_loss_per_ml_min") * self.method["cell_gas_flow"]))

    def _measure(self, entry, sample):
        m = self.method
        volume = entry["volume_ul"]
        acquisition_ul = _p("icp.uptake_ml_min") * 1000 / 60 * self.acquisition_s()
        tds = sum(_component_mass_ng(name, amount) for name, amount in sample.items()) / volume  # ng/µL = mg/L
        chloride = sample.get("ion_chloride", 0.0) * ANIONS["ion_chloride"]["molar_mass_g_mol"] / volume
        carbon = sum(carbon_ug(name, amount) for name, amount in sample.items()) * 1000 / volume
        sources = {"chloride": chloride, "carbon": carbon}
        coefficients = _p("icp.interference_cps_per_mg_l")
        tau_true = self._theta["dead_time_ns"] * 1e-9
        tau_nominal = _p("icp.nominal_dead_time_ns") * 1e-9
        dwell_total = m["dwell_time"] * m["sweeps"]
        rows = {}
        tune_deficit = 0.0 if (not self.official_ops or self._tuned) else max(0.0, 1.0 - self._tuned_s / _p("icp.tune_min_s"))
        sens_scale = 1.0 - _p("icp.untuned_sensitivity_loss") * tune_deficit
        interf_scale = 1.0 + _p("icp.untuned_interference_multiplier") * tune_deficit
        for isotope in self.measured_isotopes():
            symbol, mass_number, _ = ISOTOPES[isotope]
            name = f"element_{symbol}"
            concentration = (sample.get(name, 0.0) / volume + entry["memory_ng"].get(name, 0.0) / acquisition_ul) * 1000  # µg/L
            rate = self.sensitivity(isotope, tds) * concentration
            if sens_scale != 1.0:
                rate *= sens_scale
            interf = sum(coefficients[key] * sources[source] * m["rf_power"] / 1400 for source, mass, key in INTERFERENCES
                         if mass == mass_number) * exp(-_p("icp.helium_interference_loss_per_ml_min") * m["cell_gas_flow"])
            rate += interf * interf_scale if interf_scale != 1.0 else interf
            rate += _p("icp.background_cps")
            observed = rate / (1 + rate * tau_true)
            replicates = []
            saturated = observed > _p("icp.saturation_cps")
            for _ in range(m["replicates"]):
                cps = poisson(self._rng, observed * dwell_total) / dwell_total
                if m["deadtime_correction"]:
                    denominator = 1 - cps * tau_nominal
                    cps = cps / denominator if denominator > 0.05 else None
                replicates.append(cps)
            valid = [v for v in replicates if v is not None]
            mean = sum(valid) / len(valid) if len(valid) == len(replicates) else None
            sd = sqrt(sum((v - mean) ** 2 for v in valid) / (len(valid) - 1)) if mean is not None and len(valid) > 1 else None
            rows[isotope] = {"isotope": isotope, "element": symbol, "mass_number": mass_number,
                             "replicates_cps": [ad._round(v) for v in replicates], "mean_cps": ad._round(mean),
                             "rsd_percent": ad._round(100 * sd / mean) if sd is not None and mean else None,
                             "saturated": saturated or mean is None}
        if entry["sample_type"] == "blank":
            self._blank = {isotope: row["mean_cps"] or 0.0 for isotope, row in rows.items()}
        blank = getattr(self, "_blank", {})
        assignment = {a["isotope"]: a["internal_standard"] for a in m.get("internal_standard_assignment", [])}
        responses = {}
        out = []
        for isotope in self.measured_isotopes():
            row = rows[isotope]
            row["role"] = "internal_standard" if ISOTOPES[isotope][0] in INTERNAL_STANDARDS and isotope not in m["isotopes"] else "analyte"
            row["net_cps"] = ad._round(row["mean_cps"] - blank.get(isotope, 0.0)) if row["mean_cps"] is not None else None
            standard = assignment.get(isotope, m["internal_standard"])
            if row["role"] == "analyte" and standard != "none" and standard != isotope and rows[standard]["mean_cps"]:
                row["internal_standard"] = standard
                row["ratio"] = ad._round(row["net_cps"] / rows[standard]["mean_cps"]) if row["net_cps"] is not None else None
                reference = blank.get(standard)
                row["internal_standard_recovery_percent"] = (ad._round(100 * rows[standard]["mean_cps"] / reference)
                                                             if reference else None)
            else:
                row["internal_standard"] = None
                row["ratio"] = None
                row["internal_standard_recovery_percent"] = None
            if row["role"] == "analyte":
                responses[isotope] = row["ratio"] if row["internal_standard"] else row["net_cps"]
            out.append(row)
        if entry["sample_type"] == "standard":
            for isotope, response in responses.items():
                symbol = ISOTOPES[isotope][0]
                if symbol in entry["standard"] and response is not None:
                    self.calibration.add(self._active, isotope, entry["standard"][symbol], response)
        for row in out:
            if row["role"] != "analyte" or responses.get(row["isotope"]) is None:
                row["concentration_ug_l"], row["quantitation"] = None, "not_calibrated" if row["role"] == "analyte" else "internal_standard"
                continue
            value, flag = self.calibration.quantify(row["isotope"], responses[row["isotope"]])
            row["concentration_ug_l"] = ad._round(value * entry["dilution_factor"]) if value is not None else None
            row["quantitation"] = "saturated" if row["saturated"] else flag
        return self._head(entry) | {"uptake_ul": round(volume, 3), "dilution_factor": entry["dilution_factor"],
                                    "blank_subtracted": bool(blank), "isotopes": out, "calibration": self.calibration.public()}
