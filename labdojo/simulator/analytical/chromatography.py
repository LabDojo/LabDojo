"""Batch 1 analytical devices: Agilent 1260 HPLC, Thermo Orbitrap Exploris LC-MS, and Agilent 1290 GPC/SEC."""

from math import exp, isfinite, log10, pi, sqrt
from random import Random

from labdojo.simulator import device_commands as dc
from labdojo.simulator.analytical.constants import PARAMETERS, PROTEINS, SMALL_MOLECULES, _e, _p
from labdojo.simulator.analytical.runtime import (
    AnalyticalDevice, DeviceFault, _grid, _round, detector_trace, eluent_viscosity_pas, integrate,
    linear_fit, peakwidth_entry, protein_absorptivity, response_noise_sd, rounded_peaks,
    uv_extinction, water_viscosity_pas,
)


# ---------------------------------------------------------------- liquid chromatography (1260, Vanquish front end, GPC/SEC)

COLUMNS = {
    # name: length mm, inner diameter mm, particle µm, superficially porous, max pressure bar (assumption)
    "InfinityLab Poroshell 120 EC-C18, 4.6 x 100 mm, 2.7 µm": dict(length_mm=100.0, id_mm=4.6, dp_um=2.7, sp=True, max_bar=600.0),
    "ZORBAX Eclipse Plus C18, 4.6 x 150 mm, 5 µm": dict(length_mm=150.0, id_mm=4.6, dp_um=5.0, sp=False, max_bar=400.0),
    "Hypersil GOLD C18, 2.1 x 100 mm, 1.9 µm": dict(length_mm=100.0, id_mm=2.1, dp_um=1.9, sp=False, max_bar=1000.0),
    "AdvanceBio SEC 300 Å, 7.8 x 300 mm, 2.7 µm": dict(length_mm=300.0, id_mm=7.8, dp_um=2.7, sp=False, max_bar=200.0,
                                                    void_fraction=0.36, pore_fraction=0.42, log_m_exclusion=3.2,
                                                    log_m_permeation=0.7),
}
PARAMETERS["column.table"] = _e(tuple(COLUMNS), "-", "assumption",
                                "column dimensions from the column names; pressure limits and SEC fractions are assumptions",
                                "色谱柱死体积、柱压与 SEC 分离范围")


class LiquidChromatograph(AnalyticalDevice):
    """Reversed-phase gradient LC with an autosampler: the sample band migrates on a fixed time grid."""

    prefix = "hplc"
    step_s = 0.1

    def _column(self):
        return COLUMNS[self.method["column"]]

    def dead_volume_ml(self):
        c = self._column()
        porosity = _p("column.total_porosity_superficially_porous" if c["sp"] else "column.total_porosity_fully_porous")
        return porosity * pi * (c["id_mm"] / 20) ** 2 * c["length_mm"] / 10

    def _carryover_fraction(self):
        if self.method.get("needle_wash", True):
            return _p(f"{self.prefix}.carryover_fraction")
        return _p("hplc.carryover_no_wash_fraction")

    def _dwell_ml(self):
        return _p("hplc.delay_volume_ul") / 1000

    def composition(self, time_min):
        """Programmed %B at the pump at ``time_min`` (pump timetable, linear between rows)."""
        points = [(0.0, self.method["solvent_b"])] + [(row["time"], row["solvent_b"]) for row in self.method.get("timetable", [])]
        if time_min <= points[0][0]:
            return points[0][1]
        for (t0, b0), (t1, b1) in zip(points, points[1:]):
            if time_min <= t1:
                return b0 if t1 == t0 else b0 + (b1 - b0) * (time_min - t0) / (t1 - t0)
        return points[-1][1]

    def max_composition(self):
        return max([self.method["solvent_b"]] + [row["solvent_b"] for row in self.method.get("timetable", [])])

    def pressure_bar(self, phi, flow_ml_min, temperature_c):
        c = self._column()
        velocity = flow_ml_min * 1e-6 / 60 / (pi * (c["id_mm"] / 2000) ** 2)
        dp = _p("column.flow_resistance") * eluent_viscosity_pas(phi, temperature_c) * c["length_mm"] / 1000 * velocity / (c["dp_um"] * 1e-6) ** 2
        return dp / 1e5 + _p("column.system_backpressure_bar")

    def run_pressure_profile(self):
        """Highest pressure over the gradient (bar)."""
        flow, temperature = self.method["flow"], self.method["column_temperature"]
        times = [0.0] + [row["time"] for row in self.method.get("timetable", [])] + [self.method["stoptime"]]
        phis = [self.composition(t) / 100 for t in times]
        return max(self.pressure_bar(phi, flow, temperature) for phi in phis + [0.2])

    def pressure_limit_bar(self):
        return min(self.method["max_pressure"], self._column()["max_bar"], self._pump_limit())

    def _pump_limit(self):
        return _p("hplc.pressure_limit_bar") if self.method["flow"] <= 5.0 else _p("hplc.pressure_limit_high_flow_bar")

    def retention(self, props, phi_offset=0.0):
        """(retention time s, k at elution, k at injection) of one analyte under the current method."""
        flow = self.method["flow"]
        t0 = self.dead_volume_ml() / flow * 60
        dwell = self._dwell_ml() / flow * 60
        temperature = self.method["column_temperature"] + 273.15
        reference = _p("column.reference_temperature_c") + 273.15
        thermal = exp(-props["retention_enthalpy_kj_mol"] * 1000 / 8.314462618 * (1 / temperature - 1 / reference))

        def k_at(phi):
            return 10 ** (props["log_kw"] - props["solvent_strength_s"] * phi) * thermal

        x, t, stop = 0.0, 0.0, self.method["stoptime"] * 60 * 1.5 + t0
        k_initial = k_at(min(1.0, self.method["solvent_b"] / 100 + phi_offset))
        while t < stop:
            program_t = t - dwell - x * t0
            phi = self.composition(max(0.0, program_t) / 60) / 100
            if program_t < 0:
                phi = min(1.0, phi + phi_offset)
            k = k_at(phi)
            rate = 1 / (t0 * (1 + k))
            if x + rate * self.step_s >= 1.0:
                return t + (1.0 - x) / rate, k, k_initial
            x += rate * self.step_s
            t += self.step_s
        return None, None, k_initial

    def peak_sd_s(self, retention_s, k_elution, k_initial, volume_ul, diffusion_cm2_s):
        c = self._column()
        flow = self.method["flow"]
        t0 = self.dead_volume_ml() / flow * 60
        velocity = c["length_mm"] / 10 / t0  # cm/s
        reduced = velocity * c["dp_um"] * 1e-4 / diffusion_cm2_s
        plate_height = (_p("column.reduced_a") + _p("column.reduced_b") / reduced + _p("column.reduced_c") * reduced) * c["dp_um"] * 1e-4
        plates = c["length_mm"] / 10 / plate_height
        column_sd = t0 * (1 + k_elution) / sqrt(plates)
        injection_sd = volume_ul / 1000 / flow * 60 / sqrt(12) / (1 + k_initial)
        extra_sd = _p("column.extra_column_sd_ul") / 1000 / flow * 60
        return sqrt(column_sd ** 2 + injection_sd ** 2 + extra_sd ** 2)

    def diffusion(self):
        temperature = self.method["column_temperature"]
        ratio = (temperature + 273.15) / 298.15 * water_viscosity_pas(25.0) / water_viscosity_pas(temperature)
        return _p("liquid.small_molecule_diffusion_cm2_s") * ratio

    # ---------------------------------------------------------- sequence
    def position_names(self):
        return tuple(str(i) for i in range(1, _p("hplc.vial_positions") + 1))

    def _cycle_s(self):
        return _p("hplc.injection_cycle_s")

    def _plan_row(self, index, row, clock):
        volume = row.get("injection_volume", self.method["injection_volume"])
        inject = clock + self._cycle_s()
        end = inject + self.method["stoptime"] * 60
        return {"row": index + 1, "position": row["position"], "sample_name": row.get("sample_name", ""),
                "volume_ul": volume, "inject_s": inject, "end_s": end,
                "next_s": end + self.method.get("posttime", 0.0) * 60, "status": "planned"}

    def _equilibration_offset(self):
        """Fraction B the column still carries from the previous run's end (posttime too short)."""
        state = getattr(self, "_column_state", None)
        if state is None:
            return 0.0
        end_phi, posttime_min, flow = state
        volumes = flow * posttime_min / self.dead_volume_ml() if self.dead_volume_ml() > 0 else 0.0
        offset = (end_phi - self.method["solvent_b"] / 100) * exp(-volumes / _p("column.equilibration_column_volumes"))
        return max(0.0, offset)

    def _measure_modifiers(self, entry):
        return 0.0, 1.0, 0.0, ()

    def _measure(self, entry, sample):
        flow = self.method["flow"]
        pressure = self.run_pressure_profile()
        extra_offset, noise_scale, extra_drift_mau_s, bubbles = self._measure_modifiers(entry)
        offset = self._equilibration_offset() + extra_offset
        self._column_state = (self.composition(self.method["stoptime"]) / 100, self.method.get("posttime", 0.0), flow)
        rate = peakwidth_entry(self.method["peakwidth"])
        times = _grid(self.method["stoptime"], rate[2])
        wavelength = self.method["wavelength"]
        bands = []
        for name, amount in sample.items():
            props = SMALL_MOLECULES.get(name)
            if props is None or amount <= 0:
                continue
            tr, k_e, k_i = self.retention(props, offset)
            if tr is None:
                continue
            sd = self.peak_sd_s(tr, k_e, k_i, entry["volume_ul"], self.diffusion())
            # integrated absorbance: epsilon * l * n / F (AU s), n in mol, F in L/s
            area_au_s = uv_extinction(props, wavelength) * _p("hplc.flow_cell_path_cm") * amount * 1e-9 / (flow / 60 / 1000)
            bands.append((tr, sd, area_au_s))
            self._truth[self._active]["injections"][-1].setdefault("retention_s", {})[name] = tr
        ideal = []
        stray = _p("hplc.stray_light_fraction")
        for time_s in times:
            absorbance = sum(area * exp(-0.5 * ((time_s - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, area in bands)
            observed = -log10((10 ** -absorbance + stray) / (1 + stray))
            value = 1000 * observed
            if bubbles:
                value += sum(amp * exp(-0.5 * ((time_s - c) / w) ** 2) for c, w, amp in bubbles)
            ideal.append(value)
        noise = 1000 * response_noise_sd(_p("hplc.noise_astm_au"), rate[1]) * noise_scale
        signal = detector_trace(times, ideal, rate[1], noise, 1000 * self._theta["drift_au_s"] + extra_drift_mau_s, self._rng)
        minutes = [t / 60 for t in times]
        table = integrate(minutes, signal, noise_window=(0.0, min(0.5, self.method["stoptime"] / 10)), baseline_window=2.0,
                          height_reject=self.method.get("height_reject", 0.0), area_reject=self.method.get("area_reject", 0.0))
        return {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                "sample_name": entry["sample_name"], "status": "completed", "injection_volume_ul": entry["volume_ul"],
                "injected_s": entry["inject_s"],
                "max_pressure_bar": round(pressure, 2),
                "signal": {"label": f"VWD1 A, Wavelength={wavelength:g} nm", "x_unit": "min", "y_unit": "mAU",
                           "data_rate_hz": rate[2], "x": [round(m, 5) for m in minutes], "y": [round(v, 5) for v in signal]},
                "noise_mau": _round(table["noise_sd"]),
                "peaks": rounded_peaks(table, {"time": "retention_time_min", "area": "area_mau_s", "height": "height_mau",
                                               "width_50": "width_50_min", "area_percent": "area_percent",
                                               "plates": "plates", "resolution": "resolution", "tailing_factor": "tailing_factor",
                                               "signal_to_noise": "signal_to_noise"})}

    def _draw_theta(self, rng):
        return {"drift_au_s": rng.uniform(-1, 1) * _p("hplc.drift_au_h") / 3600}


class _LCOfficialMixin:
    """Shared official_ops prep state machine for liquid chromatographs (HPLC1260 and 1290 GPC/SEC)."""

    _cancellable_official = False

    def _init_lc_official(self):
        self._lines_primed = False
        self._purged_channels = set()
        self._purged_volume_ml = 0.0
        self._purge_valve_open = False
        self._equilibrated = False
        self._equilibrated_cv = 0.0
        self._equilibrated_signature = None
        self._lamp_on = True
        self._standby = False
        self._column_valve_position = 1

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def _official_valve_specs(self):
        return {
            "purge": {
                "kind": "official_op",
                "description": "prime/purge one pump channel (open purge_valve for high-flow priming)",
                "uses_command": False,
                "arguments": {
                    "channel": {"type": "string", "enum": ["A", "B", "C", "D"], "default": "A", "required": False,
                                "description": "solvent channel to purge (A, B, C or D)"},
                    "flow": {"type": "number", "unit": "mL/min", "minimum": 0.001, "maximum": 10.0 if self.prefix == "hplc" else 5.0,
                             "default": 5.0, "required": False, "description": "purge flow rate (mL/min)"},
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 60.0, "default": 5.0,
                                     "required": False, "description": "purge duration (min)"},
                    "purge_valve": {"type": "boolean", "enum": [False, True], "default": True, "required": False,
                                    "description": "True opens the purge valve to waste; False routes through the column"},
                },
            },
            "equilibrate": {
                "kind": "official_op",
                "description": "equilibrate the active column at the current method flow and temperature",
                "uses_command": False,
                "arguments": {
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.1, "maximum": 120.0, "default": 10.0,
                                     "required": False, "description": "equilibration duration (min)"},
                },
            },
            "standby": {
                "kind": "official_op",
                "description": "put pump and detector into standby (re-equilibration required before next sequence)",
                "uses_command": False,
                "arguments": {},
            },
            "switch_column_valve": {
                "kind": "official_op",
                "description": "switch the multicolumn thermostat column selection valve (positions 1 to 4)",
                "uses_command": False,
                "arguments": {
                    "position": {"type": "integer", "enum": list(_p("hplc.column_valve_positions")), "required": True,
                                 "description": "target column valve position (1 to 4)"},
                },
            },
        }

    def official_command_specs(self):
        return self._official_valve_specs() if self.official_ops else {}

    def _lc_official_view(self):
        return {
            "purge_valve_open": self._purge_valve_open,
            "lines_primed": self._lines_primed,
            "purged_channels": sorted(self._purged_channels),
            "equilibrated": self._equilibrated,
            "equilibrated_cv": round(self._equilibrated_cv, 3),
            "lamp_on": self._lamp_on,
            "standby": self._standby,
            "column_valve_position": self._column_valve_position,
        }

    def _invalidate_equilibration(self):
        self._equilibrated = False
        self._equilibrated_cv = 0.0
        self._equilibrated_signature = None

    def on_method_changed(self, method):
        if self.official_ops and self._equilibrated_signature is not None:
            if self._method_signature(method) != self._equilibrated_signature:
                self._invalidate_equilibration()

    def _require_official_ready(self, now_s=None):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled",
                              f"construct AnalyticalStation or {type(self).__name__} with official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        return now_s

    def _effective_method(self, method):
        if method is not None:
            return method
        if self.method is not None:
            return self.method
        return self._default_official_method()

    def _run_or_start_official(self, command, arguments, duration_s, state, *, now_s):
        if not self._cancellable_official:
            self._time_s = round(now_s + duration_s, 6)
            return self._apply_official_state(state, elapsed_s=duration_s, cancelled=False)
        return self._start_official_job(command, arguments, duration_s, state, now_s=now_s)

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        return self._apply_official_state(self._official_job, elapsed_s=elapsed_s, cancelled=cancelled)

    def _apply_official_state(self, state, *, elapsed_s, cancelled):
        op = state["op"]
        if op == "purge":
            elapsed_min = elapsed_s / 60.0
            volume_ml = state["flow"] * elapsed_min
            self._purge_valve_open = False
            if elapsed_s > 0:
                self._invalidate_equilibration()
            if state["purge_valve"] and elapsed_s > 0:
                self._purged_channels.add(state["channel"])
                self._purged_volume_ml += volume_ml
                if self._purged_volume_ml >= _p(f"{self.prefix}.purge_min_volume_ml") - 1e-9:
                    self._lines_primed = True
            return {
                "channel": state["channel"], "flow_ml_min": float(state["flow"]),
                "duration_min": round(elapsed_min, 6), "purge_valve": state["purge_valve"],
                "purged_volume_ml": round(volume_ml, 3), "pressure_bar": round(state["pressure"], 2),
                "lines_primed": self._lines_primed,
            }
        if op == "equilibrate":
            elapsed_min = elapsed_s / 60.0
            if elapsed_s > 0:
                self._standby = False
                self._lamp_on = True
                if self._equilibrated_signature != state["signature"]:
                    self._equilibrated_cv = 0.0
                    self._equilibrated_signature = state["signature"]
                cv = state["flow"] * elapsed_min / state["dead_ml"] if state["dead_ml"] > 0 else 0.0
                self._equilibrated_cv += cv
                self._equilibrated = self._equilibrated_cv >= _p(f"{self.prefix}.equilibration_min_column_volumes") - 1e-9
                if getattr(self, "_column_state", None) is not None:
                    end_phi, prev_post, _ = self._column_state
                    self._column_state = (end_phi, prev_post + elapsed_min, state["flow"])
            return {
                "duration_min": round(elapsed_min, 6), "column_volumes": round(self._equilibrated_cv, 3),
                "equilibrated": self._equilibrated, "pressure_bar": round(state["pressure"], 2),
            }
        raise AssertionError(f"unexpected official op {op}")

    def purge(self, channel="A", flow=5.0, duration_min=5.0, purge_valve=True, *, method=None, now_s=None):
        now_s = self._require_official_ready(now_s)
        if not isinstance(channel, str) or channel not in ("A", "B", "C", "D"):
            raise dc.ValidationError("channel", f"channel={channel!r} is not valid", "use one of A, B, C, D")
        max_flow = 10.0 if self.prefix == "hplc" else 5.0
        if type(flow) not in (int, float) or not isfinite(flow) or not 0.001 <= flow <= max_flow:
            raise dc.ValidationError("flow", f"flow={flow!r} is outside 0.001 to {max_flow:g} mL/min",
                                     f"use 0.001 to {max_flow:g} mL/min")
        if type(duration_min) not in (int, float) or not isfinite(duration_min) or not 0.1 <= duration_min <= 60.0:
            raise dc.ValidationError("duration_min", f"duration_min={duration_min!r} is outside 0.1 to 60.0 min",
                                     "use 0.1 to 60.0 min")
        if type(purge_valve) is not bool:
            raise dc.ValidationError("purge_valve", "purge_valve must be a boolean", "pass True or False")
        active_method = self._effective_method(method)
        if purge_valve:
            pressure = flow * _p("hplc.purge_frit_drop_bar_per_ml_min")
        else:
            saved = self.method
            self.method = active_method
            try:
                phi_map = {"A": 0.0, "B": 1.0, "C": 0.2, "D": 0.2} if self.prefix == "hplc" else {"A": 0.0, "B": 0.0, "C": 0.0, "D": 0.0}
                temp = self.ambient_c if not self._equilibrated else active_method["column_temperature"]
                pressure = max(self.pressure_bar(phi_map[channel], flow, temp), self.pressure_bar(0.2 if self.prefix == "hplc" else 0.0, flow, self.ambient_c))
                limit = min(active_method["max_pressure"], self._column()["max_bar"], self._pump_limit_for(flow))
            finally:
                self.method = saved
            if pressure > limit:
                raise DeviceFault("PressureLimit",
                                  f"purge with purge_valve=False at {flow:g} mL/min reaches {pressure:.1f} bar, above {limit:.1f} bar",
                                  "open the purge valve (purge_valve=True) before high-flow purging")
        args = {"channel": channel, "flow": float(flow), "duration_min": float(duration_min), "purge_valve": purge_valve}
        state = {"op": "purge", "pressure": pressure, **args}
        return self._run_or_start_official("purge", args, duration_min * 60.0, state, now_s=now_s)

    def equilibrate(self, duration_min=10.0, *, method=None, now_s=None):
        now_s = self._require_official_ready(now_s)
        if type(duration_min) not in (int, float) or not isfinite(duration_min) or not 0.1 <= duration_min <= 120.0:
            raise dc.ValidationError("duration_min", f"duration_min={duration_min!r} is outside 0.1 to 120.0 min",
                                     "use 0.1 to 120.0 min")
        active_method = self._effective_method(method)
        saved = self.method
        self.method = active_method
        try:
            flow = active_method["flow"]
            phi = active_method.get("solvent_b", 0.0) / 100.0
            pressure = self.pressure_bar(phi, flow, active_method["column_temperature"])
            limit = self.pressure_limit_bar()
            if pressure > limit:
                raise DeviceFault("PressureLimit", f"equilibrate needs {pressure:.1f} bar, above the limit of {limit:.1f} bar",
                                  "lower the flow, raise column_temperature or adjust max_pressure")
            dead_ml = self.dead_volume_ml()
        finally:
            self.method = saved
        signature = self._method_signature(active_method)
        args = {"duration_min": float(duration_min)}
        state = {"op": "equilibrate", "flow": flow, "dead_ml": dead_ml, "pressure": pressure, "signature": signature}
        return self._run_or_start_official("equilibrate", args, duration_min * 60.0, state, now_s=now_s)

    def standby(self, *, now_s=None):
        now_s = self._require_official_ready(now_s)
        self._time_s = now_s
        self._standby = True
        self._lamp_on = False
        self._invalidate_equilibration()
        self._on_standby()
        return {"mode": "standby", "flow_ml_min": 0.0, "lamp_on": False, "equilibrated": False}

    def _on_standby(self):
        pass

    def switch_column_valve(self, position, *, now_s=None):
        now_s = self._require_official_ready(now_s)
        allowed = _p("hplc.column_valve_positions")
        if type(position) is not int or position not in allowed:
            raise dc.ValidationError("position", f"position={position!r} is not a valid column valve position",
                                     f"use one of {', '.join(map(str, allowed))}")
        self._time_s = round(now_s + _p("hplc.valve_switch_time_s"), 6)
        if position != self._column_valve_position:
            self._column_valve_position = position
            self._invalidate_equilibration()
            self._on_column_valve_changed()
        return {"position": self._column_valve_position, "equilibrated": self._equilibrated}

    def _on_column_valve_changed(self):
        pass

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        if command == "purge":
            unknown = sorted(set(arguments) - {"channel", "flow", "duration_min", "purge_valve"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}",
                                         "use only channel, flow, duration_min, purge_valve")
            return self.purge(channel=arguments.get("channel", "A"), flow=arguments.get("flow", 5.0),
                              duration_min=arguments.get("duration_min", 5.0),
                              purge_valve=arguments.get("purge_valve", True), method=method, now_s=now_s)
        if command == "equilibrate":
            unknown = sorted(set(arguments) - {"duration_min"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only duration_min")
            return self.equilibrate(duration_min=arguments.get("duration_min", 10.0), method=method, now_s=now_s)
        if command == "standby":
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "standby takes no arguments", "pass {}")
            return self.standby(now_s=now_s)
        if command == "switch_column_valve":
            unknown = sorted(set(arguments) - {"position"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only position")
            if "position" not in arguments:
                raise dc.ValidationError("position", "missing argument 'position'", "pass position 1 to 4")
            return self.switch_column_valve(arguments["position"], now_s=now_s)
        raise dc.ValidationError("command", f"unknown official command {command!r}",
                                 f"use one of {', '.join(self.OFFICIAL_COMMANDS)}")

    def _validate_sequence(self, rows, method):
        if self.official_ops and self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby (lamp off)",
                              "call equilibrate before running a sequence")

    def _unpurged_bubbles(self, entry):
        bubble_rng = Random(f"{self.key}:bubbles:{entry['row']}")
        stop_s = self.method["stoptime"] * 60.0
        spike_amp = _p("hplc.unpurged_bubble_spike_mau")
        bubbles = []
        for frac in (0.18, 0.42, 0.67, 0.85):
            center = stop_s * frac + bubble_rng.uniform(-4.0, 4.0)
            sign = 1.0 if bubble_rng.random() >= 0.3 else -0.7
            bubbles.append((center, 1.5, sign * spike_amp * bubble_rng.uniform(0.8, 1.2)))
        return tuple(bubbles)


class HPLC1260(_LCOfficialMixin, LiquidChromatograph):
    key = "agilent_hplc1260"
    vial_capacity_ul = _p("hplc.vial_capacity_ul")
    OFFICIAL_COMMANDS = ("purge", "equilibrate", "standby", "switch_column_valve")
    _cancellable_official = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_lc_official()

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = self._lc_official_view()
        return view

    def _method_signature(self, method):
        return (method["column"], method["solvent_b"], method["column_temperature"], self._column_valve_position)

    def _default_official_method(self):
        return {"column": "InfinityLab Poroshell 120 EC-C18, 4.6 x 100 mm, 2.7 µm", "flow": 1.0, "solvent_b": 5.0,
                "timetable": [], "stoptime": 10.0, "posttime": 0.0, "max_pressure": 600.0, "column_temperature": 30.0}

    def _pump_limit_for(self, flow):
        return _p("hplc.pressure_limit_bar") if flow <= 5.0 else _p("hplc.pressure_limit_high_flow_bar")

    def _measure_modifiers(self, entry):
        if not self.official_ops:
            return 0.0, 1.0, 0.0, ()
        min_cv = _p("hplc.equilibration_min_column_volumes")
        eq_deficit = 0.0 if self._equilibrated else max(0.0, 1.0 - self._equilibrated_cv / min_cv)
        extra_offset = _p("hplc.unequilibrated_phi_offset") * eq_deficit
        extra_drift_mau_s = (_p("hplc.unequilibrated_drift_mau_min") / 60.0) * eq_deficit
        noise_scale = _p("hplc.unpurged_noise_multiplier") if not self._lines_primed else 1.0
        bubbles = () if self._lines_primed else self._unpurged_bubbles(entry)
        return extra_offset, noise_scale, extra_drift_mau_s, bubbles


class OrbitrapLCMS(LiquidChromatograph):
    """Vanquish Horizon gradient front end with full-scan Orbitrap detection (positive or negative ESI)."""

    key = "thermo_orbitrapexploris"
    prefix = "lcms"
    vial_capacity_ul = _p("lcms.vial_capacity_ul")
    racks = ("R", "G", "B", "Y")
    OFFICIAL_COMMANDS = ("check_mass_calibration", "standby_source")

    def __init__(self, *, tune_v2=False, **kwargs):
        super().__init__(**kwargs)
        self._tune_v2 = tune_v2
        self._mass_calibrated = False
        self._standby = False

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "check_mass_calibration": {
                "kind": "official_op",
                "description": (
                    "run a Mass Calibration Check without changing calibration parameters"
                    if getattr(self, "_tune_v2", False)
                    else "run FlexMix/lock-mass calibration verification to remove mass-axis drift (wakes from standby)"
                ),
                "uses_command": False,
                "arguments": {},
            },
            "standby_source": {
                "kind": "official_op",
                "description": "put ESI source and Orbitrap detector into standby (call check_mass_calibration before acquiring)",
                "uses_command": False,
                "arguments": {},
            },
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "mass_calibrated": self._mass_calibrated,
                "standby": self._standby,
            }
            if getattr(self, "_tune_v2", False):
                view["official_ops"].update({
                    f"{gauge}_pressure_mbar": _p(f"ms.standby_{gauge}_pressure_mbar") if self._standby else None
                    for gauge in ("irm", "forevacuum", "uhv")
                })
        return view

    def _require_official_ready(self, now_s=None):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled",
                              "construct AnalyticalStation or OrbitrapLCMS with official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        return now_s

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        state = self._official_job
        if state["op"] == "check_mass_calibration":
            completed = (not cancelled) and elapsed_s >= state["target_s"] - 1e-6
            tune_v2 = getattr(self, "_tune_v2", False)
            if completed:
                if not tune_v2:
                    self._mass_calibrated = True
                self._standby = False
            record = {"completed": completed, "mass_calibrated": self._mass_calibrated,
                      "standby": self._standby, "elapsed_s": round(elapsed_s, 3)}
            if completed and tune_v2:
                # The existing clock models a completed procedure but no reference scan.
                # An acquisition XIC or the hidden mass-axis bias cannot supply these columns.
                record["mass_check_rows"] = [{
                    "name": "Mass",
                    "polarity": state["polarity"],
                    "outcome": None,
                    "value": None,
                    "minimum": None,
                    "maximum": None,
                    "comment": "Reference scan is unavailable in this simulation.",
                }]
            return record
        raise AssertionError(f"unexpected Orbitrap official op {state['op']}")

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_official_ready(now_s)
        if arguments:
            raise dc.ValidationError(sorted(arguments)[0], f"{command} takes no arguments", "pass {}")
        if command == "check_mass_calibration":
            target_s = _p("ms.mass_calibration_s")
            state = {"op": "check_mass_calibration", "target_s": target_s}
            if getattr(self, "_tune_v2", False):
                state["polarity"] = (method or self.method or {}).get("polarity", "positive")
            return self._start_official_job("check_mass_calibration", {}, target_s, state, now_s=now_s)
        if command == "standby_source":
            self._time_s = now_s
            self._standby = True
            if not getattr(self, "_tune_v2", False):
                self._mass_calibrated = False
            return {"mode": "standby", "standby": True, "mass_calibrated": self._mass_calibrated}
        raise dc.ValidationError("command", f"unknown official command {command!r}",
                                 f"use one of {', '.join(self.OFFICIAL_COMMANDS)}")

    def _validate_sequence(self, rows, method):
        super()._validate_sequence(rows, method)
        if self.official_ops and self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} source is in standby",
                              "call check_mass_calibration before acquiring")

    def position_names(self):
        return tuple(f"{rack}:{row}{column}" for rack in self.racks for row in "ABCDEF" for column in range(1, 10))

    def _dwell_ml(self):
        return _p("lcms.dwell_volume_ul") / 1000

    def _cycle_s(self):
        return _p("lcms.injection_cycle_s")

    def _pump_limit(self):
        return _p("lcms.pressure_limit_bar")

    def _draw_theta(self, rng):
        return {"calibration_ppm_external": rng.uniform(-1, 1) * _p("ms.external_calibration_ppm"),
                "calibration_ppm_internal": rng.uniform(-1, 1) * _p("ms.internal_calibration_ppm")}

    def scan_rate_hz(self):
        resolution = self.method["orbitrap_resolution"]
        table = dict(_p("ms.scan_rate_hz"))
        if resolution in table:
            return table[resolution]
        # mid settings: transient length scales with resolution
        return table[15000] * 15000 / resolution

    def ions(self, name, props):
        """(m/z, relative abundance) of the monoisotopic ion and its 13C isotopes for the selected polarity."""
        proton = 1.007276467
        mass = props["monoisotopic_mass_da"] + (proton if self.method["polarity"] == "positive" else -proton)
        carbons = props["carbon_atoms"]
        p13 = 0.0107
        m1 = carbons * p13 / (1 - p13)
        return [(mass, 1.0), (mass + 1.003355, m1), (mass + 2 * 1.003355, m1 ** 2 / 2)]

    def _measure(self, entry, sample):
        flow = self.method["flow"]
        pressure = self.run_pressure_profile()
        offset = self._equilibration_offset()
        self._column_state = (self.composition(self.method["stoptime"]) / 100, self.method.get("posttime", 0.0), flow)
        rate = self.scan_rate_hz()
        scans = _grid(self.method["stoptime"], rate)
        first, last = self.method["scan_range_first_mz"], self.method["scan_range_last_mz"]
        resolution = self.method["orbitrap_resolution"]
        calibration = self._theta["calibration_ppm_internal" if self.method["internal_calibration"] == "easy_ic"
                                  else "calibration_ppm_external"]
        if self.official_ops and not self._mass_calibrated:
            calibration += _p("ms.uncalibrated_offset_ppm")
        voltage = self.method["spray_voltage_positive" if self.method["polarity"] == "positive" else "spray_voltage_negative"]
        spray = 1 / (1 + exp(-(voltage - _p("ms.spray_onset_v")) / 150.0))
        agc = self.method["agc_target"] / 100 * _p("ms.agc_charges_at_100_percent")
        max_it = (self.method["maximum_injection_time"] / 1000 if self.method["maximum_injection_time_mode"] == "custom"
                  else 0.8 / rate)
        species = []
        for name, amount in sample.items():
            props = SMALL_MOLECULES.get(name)
            if props is None or amount <= 0:
                continue
            tr, k_e, k_i = self.retention(props, offset)
            if tr is None:
                continue
            sd = self.peak_sd_s(tr, k_e, k_i, entry["volume_ul"], self.diffusion())
            efficiency = props["esi_efficiency"] if self.method["polarity"] == "positive" else props["negative_efficiency"]
            for mz, abundance in self.ions(name, props):
                if first <= mz <= last:
                    species.append((tr, sd, amount, efficiency * abundance, mz))
            self._truth[self._active]["injections"][-1].setdefault("retention_s", {})[name] = tr
        saturation = _p("ms.response_saturation_um")
        flow_l_s = flow / 60 / 1000
        tic, xics = [], {mz: [] for mz in self.method["xic_targets"]}
        spectra = {}
        tolerance = self.method["mass_tolerance_ppm"] * 1e-6
        for scan_s in scans:
            # concentration (µM) of each species at the source
            fluxes = []
            for tr, sd, amount, factor, mz in species:
                concentration_um = amount * 1e-9 * exp(-0.5 * ((scan_s - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) / flow_l_s * 1e6
                if concentration_um <= 1e-12:
                    continue
                total_um = concentration_um
                response = _p("ms.response_counts_per_um") * factor * spray * total_um / (1 + total_um / saturation)
                fluxes.append((mz, response))
            background = _p("ms.background_counts_s") * spray
            total_flux = background + sum(f for _, f in fluxes)
            fill_s = min(max_it, agc / total_flux) if total_flux > 0 else max_it
            centroids = []
            for mz, response in fluxes:
                charges = response * fill_s
                if charges <= 0:
                    continue
                counts = max(0.0, self._rng.gauss(charges, sqrt(charges)))
                fwhm = mz / (resolution * sqrt(200 / mz))
                error = self._rng.gauss(0.0, _p("ms.centroid_precision") * fwhm / sqrt(max(counts, 1.0)))
                centroids.append([mz * (1 + calibration * 1e-6) + error, counts / fill_s, fwhm])
            centroids = self._merge_unresolved(centroids)
            base = max([c[1] for c in centroids], default=0.0)
            threshold = max(base / _p("ms.dynamic_range"), _p("ms.noise_floor_counts") / fill_s)
            centroids = [c for c in centroids if c[1] >= threshold]
            tic.append(background * (1 + self._rng.gauss(0.0, 0.02)) + sum(c[1] for c in centroids))
            for target in xics:
                xics[target].append(sum(c[1] for c in centroids if abs(c[0] - target) <= target * tolerance))
            spectra[scan_s] = centroids
        minutes = [t / 60 for t in scans]
        peaks = []
        xic_out = []
        for target, trace in xics.items():
            table = integrate(minutes, trace, noise_window=(0.0, min(0.5, self.method["stoptime"] / 10)), baseline_window=2.0,
                              height_reject=self.method.get("height_reject", 0.0), area_reject=self.method.get("area_reject", 0.0))
            rows = rounded_peaks(table, {"time": "retention_time_min", "area": "area_counts_s", "height": "height_counts",
                                         "width_50": "width_50_min", "plates": "plates", "resolution": "resolution",
                                         "signal_to_noise": "signal_to_noise"})
            for peak, row in zip(table["peaks"], rows):
                apex = min(scans, key=lambda s: abs(s / 60 - peak["time"]))
                inside = [c for c in spectra[apex] if abs(c[0] - target) <= target * tolerance]
                if inside:
                    best = max(inside, key=lambda c: c[1])
                    row["measured_mz"] = round(best[0], 5)
                    row["mass_error_ppm"] = round((best[0] - target) / target * 1e6, 3)
                    proton = 1.007276467
                    row["neutral_mass_da"] = round(best[0] - proton if self.method["polarity"] == "positive" else best[0] + proton, 5)
                else:
                    row["measured_mz"] = row["mass_error_ppm"] = row["neutral_mass_da"] = None
                row["target_mz"] = target
                peaks.append(row)
            xic_out.append({"target_mz": target, "tolerance_ppm": self.method["mass_tolerance_ppm"],
                            "y": [_round(v, 6) for v in trace]})
        tic_table = integrate(minutes, tic, noise_window=(0.0, min(0.5, self.method["stoptime"] / 10)), baseline_window=2.0)
        apex_spectra = []
        for peak in tic_table["peaks"]:
            apex = min(scans, key=lambda s: abs(s / 60 - peak["time"]))
            apex_spectra.append({"retention_time_min": round(apex / 60, 4),
                                 "centroids": [{"mz": round(c[0], 5), "intensity": _round(c[1], 6),
                                                "resolution": round(c[0] / c[2])} for c in sorted(spectra[apex])]})
        return {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                "sample_name": entry["sample_name"], "status": "completed", "injection_volume_ul": entry["volume_ul"],
                "injected_s": entry["inject_s"], "max_pressure_bar": round(pressure, 2),
                "scan_rate_hz": round(rate, 4), "polarity": self.method["polarity"],
                "tic": {"x_unit": "min", "y_unit": "counts/s", "x": [round(m, 5) for m in minutes], "y": [_round(v, 6) for v in tic]},
                "xic": xic_out, "peaks": peaks, "spectra": apex_spectra}

    def _merge_unresolved(self, centroids):
        """Profile peaks closer than about one FWHM merge into one centroid at the intensity-weighted mean."""
        centroids = sorted(c for c in centroids if c[1] > 0)
        merged = []
        for mz, intensity, fwhm in centroids:
            if merged and mz - merged[-1][0] < 0.85 * max(fwhm, merged[-1][2]):
                m0, i0, f0 = merged[-1]
                total = i0 + intensity
                merged[-1] = [(m0 * i0 + mz * intensity) / total, total, max(f0, fwhm)]
            else:
                merged.append([mz, intensity, fwhm])
        return merged


class GPCSEC(_LCOfficialMixin, LiquidChromatograph):
    """Isocratic size-exclusion separation of protein standards with DAD and RID detection."""

    key = "agilent_1290infinity"
    prefix = "sec"
    step_s = 0.5
    OFFICIAL_COMMANDS = ("purge", "equilibrate", "standby", "switch_column_valve", "zero_rid")
    _cancellable_official = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_lc_official()
        self._rid_zeroed = False
        self._rid_baseline_offset_riu = _p("sec.rid_unzeroed_offset_riu")

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return self._official_valve_specs() | {
            "zero_rid": {
                "kind": "official_op",
                "description": "autozero the G7162B refractive index detector optical balance before sequence runs",
                "uses_command": False,
                "arguments": {},
            },
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = self._lc_official_view() | {"rid_zeroed": self._rid_zeroed}
        return view

    def _method_signature(self, method):
        return (method["column"], method["flow"], method["column_temperature"], self._column_valve_position)

    def _default_official_method(self):
        return {"column": "AdvanceBio SEC 300 Å, 7.8 x 300 mm, 2.7 µm", "flow": 0.5, "stoptime": 25.0,
                "posttime": 0.0, "max_pressure": 400.0, "column_temperature": 25.0}

    def _pump_limit_for(self, flow):
        high, low = _p("sec.pressure_limit_bar"), _p("sec.pressure_limit_5ml_bar")
        return high if flow <= 2.0 else high - (flow - 2.0) * (high - low) / 3.0

    def _on_standby(self):
        self._rid_zeroed = False
        self._rid_baseline_offset_riu = _p("sec.rid_unzeroed_offset_riu")

    def _on_column_valve_changed(self):
        self._rid_zeroed = False
        self._rid_baseline_offset_riu = _p("sec.rid_unzeroed_offset_riu")

    def zero_rid(self, *, now_s=None):
        now_s = self._require_official_ready(now_s)
        if self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} RID optics are in standby",
                              "call equilibrate before zero_rid")
        duration_s = _p("sec.rid_zero_time_s")
        return self._start_official_job("zero_rid", {}, duration_s, {"op": "zero_rid", "target_s": duration_s}, now_s=now_s)

    def _apply_official_state(self, state, *, elapsed_s, cancelled):
        if state["op"] == "zero_rid":
            completed = (not cancelled) and elapsed_s >= state["target_s"] - 1e-6
            if completed:
                self._rid_zeroed = True
                self._rid_baseline_offset_riu = 0.0
            return {
                "rid_zeroed": self._rid_zeroed,
                "elapsed_s": round(elapsed_s, 3),
                "baseline_offset_nriu": 0.0 if self._rid_zeroed else round(self._rid_baseline_offset_riu * 1e9, 2),
            }
        return super()._apply_official_state(state, elapsed_s=elapsed_s, cancelled=cancelled)

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        if command == "zero_rid":
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "zero_rid takes no arguments", "pass {}")
            return self.zero_rid(now_s=now_s)
        return super().execute_official(command, arguments, method=method, now_s=now_s)

    def position_names(self):
        return tuple(f"D1{half}-{row}{column}" for half in "FB" for row in "ABCDEF" for column in range(1, 10))

    def _carryover_fraction(self):
        return _p("hplc.carryover_fraction") if self.method.get("needle_wash", True) else _p("hplc.carryover_no_wash_fraction")

    def _pump_limit(self):
        return self._pump_limit_for(self.method["flow"])

    def run_pressure_profile(self):
        return self.pressure_bar(0.0, self.method["flow"], self.method["column_temperature"])

    def elution_volume_ml(self, props):
        c = self._column()
        column_ml = pi * (c["id_mm"] / 20) ** 2 * c["length_mm"] / 10
        log_m = log10(props["molar_mass_kda"] * props["sec_shape_factor"])
        kd = (c["log_m_exclusion"] - log_m) / (c["log_m_exclusion"] - c["log_m_permeation"])
        kd = min(1.0, max(0.0, kd))
        return column_ml * (c["void_fraction"] + kd * c["pore_fraction"]), kd

    def _band(self, props, volume_ul):
        c = self._column()
        flow = self.method["flow"]
        ve, kd = self.elution_volume_ml(props)
        tr = ve / flow * 60
        temperature = self.method["column_temperature"]
        diffusion = (_p("sec.protein_diffusion_ref_cm2_s") * (148.0 / props["molar_mass_kda"]) ** (1 / 3)
                     * (temperature + 273.15) / 298.15 * water_viscosity_pas(25.0) / water_viscosity_pas(temperature))
        velocity = c["length_mm"] / 10 / (ve / flow * 60)
        reduced = velocity * c["dp_um"] * 1e-4 / diffusion
        plate_height = (_p("column.reduced_a") + _p("column.reduced_b") / reduced + _p("column.reduced_c") * kd * reduced) * c["dp_um"] * 1e-4
        plates = c["length_mm"] / 10 / plate_height
        column_sd = tr / sqrt(plates)
        injection_sd = volume_ul / 1000 / flow * 60 / sqrt(12)
        extra_sd = _p("column.extra_column_sd_ul") / 1000 / flow * 60
        return tr, sqrt(column_sd ** 2 + injection_sd ** 2 + extra_sd ** 2)

    def _sec_modifiers(self, entry):
        if not self.official_ops:
            return 1.0, 1.0, 0.0, 0.0, 0.0, ()
        min_cv = _p("sec.equilibration_min_column_volumes")
        eq_deficit = 0.0 if self._equilibrated else max(0.0, 1.0 - self._equilibrated_cv / min_cv)
        elution_scale = 1.0 - _p("sec.unequilibrated_elution_shift_frac") * eq_deficit
        noise_scale = _p("hplc.unpurged_noise_multiplier") if not self._lines_primed else (1.0 + 2.0 * eq_deficit)
        extra_drift_mau_s = (_p("hplc.unequilibrated_drift_mau_min") / 60.0) * eq_deficit
        extra_drift_nriu_s = (_p("sec.unequilibrated_rid_drift_nriu_min") / 60.0) * eq_deficit
        rid_offset_nriu = 0.0 if self._rid_zeroed else self._rid_baseline_offset_riu * 1e9
        bubbles = () if self._lines_primed else self._unpurged_bubbles(entry)
        return elution_scale, noise_scale, extra_drift_mau_s, extra_drift_nriu_s, rid_offset_nriu, bubbles

    def _measure(self, entry, sample):
        flow = self.method["flow"]
        pressure = self.run_pressure_profile()
        elution_scale, noise_scale, extra_drift_mau_s, extra_drift_nriu_s, rid_offset_nriu, bubbles = self._sec_modifiers(entry)
        rate = peakwidth_entry(self.method["peakwidth"])
        times = _grid(self.method["stoptime"], rate[2])
        wavelength = self.method["dad_wavelength"]
        lag_s = _p("sec.interdetector_volume_ul") / 1000 / flow * 60
        bands = []
        for name, amount in sample.items():
            props = PROTEINS.get(name)
            if props is None or amount <= 0:
                continue
            tr, sd = self._band(props, entry["volume_ul"])
            if elution_scale != 1.0:
                tr *= elution_scale
            uv_area = protein_absorptivity(props, wavelength) * 1.0 * amount * 1e-3 / (flow / 60)  # AU s (mg/mL * cm)
            ri_area = _p("sec.protein_dn_dc_ml_g") * amount * 1e-6 / (flow / 60)  # RIU s (g/mL)
            bands.append((tr, sd, uv_area, ri_area))
            self._truth[self._active]["injections"][-1].setdefault("retention_s", {})[name] = tr
        uv_ideal, ri_ideal = [], []
        stray = _p("hplc.stray_light_fraction")
        limit = _p("sec.rid_range_riu")
        ri_bubble_scale = _p("sec.unpurged_rid_spike_nriu") / _p("hplc.unpurged_bubble_spike_mau")
        for time_s in times:
            absorbance = sum(a * exp(-0.5 * ((time_s - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, a, _ in bands)
            uv_val = -1000 * log10((10 ** -absorbance + stray) / (1 + stray))
            delta = sum(r * exp(-0.5 * ((time_s - lag_s - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, _, r in bands)
            ri_val = max(-limit, min(limit, delta)) * 1e9
            if bubbles:
                spike = sum(amp * exp(-0.5 * ((time_s - center) / width) ** 2) for center, width, amp in bubbles)
                uv_val += spike
                ri_val += spike * ri_bubble_scale
            uv_ideal.append(uv_val)
            ri_ideal.append(ri_val)
        uv_noise = 1000 * response_noise_sd(_p("sec.dad_noise_au"), rate[1]) * noise_scale
        ri_noise = 1e9 * response_noise_sd(_p("sec.rid_noise_riu"), rate[1]) * noise_scale
        uv = detector_trace(times, uv_ideal, rate[1], uv_noise,
                            1000 * self._theta["dad_drift_au_s"] + extra_drift_mau_s, self._rng)
        ri = detector_trace(times, ri_ideal, rate[1], ri_noise,
                            1e9 * self._theta["rid_drift_riu_s"] + extra_drift_nriu_s, self._rng, offset=rid_offset_nriu)
        ri = [max(-limit * 1e9, min(limit * 1e9, value)) for value in ri]
        volumes = [t / 60 * flow for t in times]
        chosen = uv if self.method["signal"] == "dad" else ri
        table = integrate(volumes, chosen, noise_window=(0.0, min(3.0, volumes[-1] / 5)), baseline_window=2.0,
                          area_scale=60.0 / flow, height_reject=self.method.get("height_reject", 0.0),
                          area_reject=self.method.get("area_reject", 0.0))
        rows = rounded_peaks(table, {"time": "elution_volume_ml", "area": "area", "height": "height",
                                     "width_50": "width_50_ml", "area_percent": "area_percent", "plates": "plates",
                                     "resolution": "resolution", "tailing_factor": "tailing_factor",
                                     "signal_to_noise": "signal_to_noise"})
        for row in rows:
            row["retention_time_min"] = round(row["elution_volume_ml"] / flow, 4)
        main = max(range(len(rows)), key=lambda i: rows[i]["area"]) if rows else None
        for index, row in enumerate(rows):
            row["size_class"] = "monomer" if index == main else "HMW" if main is not None and index < main else "LMW"
        calibration = self._calibration()
        if calibration:
            intercept, slope, r2, lo, hi = calibration
            for row in rows:
                ve = row["elution_volume_ml"]
                row["molar_mass_kda"] = _round(10 ** (intercept + slope * ve)) if lo <= ve <= hi else None
        summary = {"hmw_percent": _round(sum(r["area_percent"] for r in rows if r["size_class"] == "HMW")),
                   "monomer_percent": _round(sum(r["area_percent"] for r in rows if r["size_class"] == "monomer")),
                   "lmw_percent": _round(sum(r["area_percent"] for r in rows if r["size_class"] == "LMW"))}
        result = {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                  "sample_name": entry["sample_name"], "status": "completed", "injection_volume_ul": entry["volume_ul"],
                  "injected_s": entry["inject_s"], "max_pressure_bar": round(pressure, 2),
                  "signals": [
                      {"label": f"DAD1 A, Sig={wavelength:g} nm", "x_unit": "mL", "y_unit": "mAU", "data_rate_hz": rate[2],
                       "x": [round(v, 5) for v in volumes], "y": [round(v, 5) for v in uv]},
                      {"label": "RID1 A, Refractive Index Signal", "x_unit": "mL", "y_unit": "nRIU", "data_rate_hz": rate[2],
                       "x": [round(v, 5) for v in volumes], "y": [round(v, 4) for v in ri]}],
                  "integrated_signal": self.method["signal"], "noise": _round(table["noise_sd"]),
                  "rid_saturated": any(abs(v) >= limit * 1e9 * 0.999 for v in ri),
                  "peaks": rows, "summary": summary}
        if calibration:
            result["calibration_fit"] = {"intercept_log10_kda": _round(calibration[0]), "slope_per_ml": _round(calibration[1]),
                                         "r_squared": _round(calibration[2]), "valid_range_ml": [calibration[3], calibration[4]]}
            result["molar_mass_averages"] = self._averages(volumes, chosen, table, calibration)
        return result

    def _calibration(self):
        points = self.method.get("calibration") or []
        if len(points) < 3:
            return None
        xs = [p["elution_volume"] for p in points]
        ys = [log10(p["molar_mass"]) for p in points]
        intercept, slope, r2 = linear_fit(xs, ys)
        return intercept, slope, r2, min(xs), max(xs)

    def _averages(self, volumes, signal, table, calibration):
        """Mn, Mw and dispersity over the integrated peaks (slice method). Mass weight per slice is the baseline-corrected signal; slices outside the calibration are excluded."""
        intercept, slope, _, lo, hi = calibration
        if not table["peaks"]:
            return {"mn_kda": None, "mw_kda": None, "dispersity": None, "quality": "no_signal"}
        start, end = table["peaks"][0]["start"], table["peaks"][-1]["end"]
        items, outside = [], 0.0
        for volume, value in zip(volumes, signal):
            if not start <= volume <= end or value <= 0:
                continue
            if not lo <= volume <= hi:
                outside += value
                continue
            items.append((value, 10 ** (intercept + slope * volume)))
        mass = sum(m for m, _ in items)
        if mass <= 0:
            return {"mn_kda": None, "mw_kda": None, "dispersity": None, "quality": "outside_calibration"}
        mn = mass / sum(m / molar for m, molar in items)
        mw = sum(m * molar for m, molar in items) / mass
        quality = "outside_calibration" if outside / (mass + outside) > 0.001 else "estimated_relative"
        return {"mn_kda": _round(mn), "mw_kda": _round(mw), "dispersity": _round(max(1.0, mw / mn)), "quality": quality}

    def _draw_theta(self, rng):
        return {"dad_drift_au_s": rng.uniform(-1, 1) * _p("hplc.drift_au_h") / 3600,
                "rid_drift_riu_s": rng.uniform(-1, 1) * _p("sec.rid_drift_riu_h") / 3600}
