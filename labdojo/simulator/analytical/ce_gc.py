"""Batch 1 analytical devices: SCIEX PA 800 Plus CE-SDS, Agilent 8890B GC, and Agilent 8697 headspace."""

from dataclasses import replace
from math import exp, isfinite, log, log10, pi, sqrt

from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator.analytical.constants import INJECT, PROTEINS, REAGENTS, VOLATILES, _p
from labdojo.simulator.analytical.runtime import (
    AnalyticalDevice, DeviceFault, _round, integrate, lineage_label, linear_fit,
    protein_absorptivity, rounded_peaks, take_aliquot, water_viscosity_pas,
)


# ---------------------------------------------------------------- capillary electrophoresis (CE-SDS)

class PA800(AnalyticalDevice):
    """SCIEX PA 800 Plus: time program of rinse, inject, separate and wait steps on one capillary."""

    key = "sciex_pa800"
    vial_capacity_ul = _p("ce.vial_max_ul")
    PSI_PA = 6894.757293168
    OFFICIAL_COMMANDS = ("rinse_capillary", "standby")

    def __init__(self, **kwargs):
        self.capillary_fill = {"reagent": None, "volume_ul": 0.0}
        self._public_capillary_fill = "empty"
        super().__init__(**kwargs)
        self._rinsed = False
        self._rinsed_volumes = 0.0
        self._standby = False
        self._carryover_sample = {}

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "rinse_capillary": {
                "kind": "official_op",
                "description": "pressure-rinse the capillary to remove previous carryover and condition the inner wall (wakes from standby)",
                "uses_command": False,
                "arguments": {
                    "capillary_volumes": {"type": "number", "unit": "CV", "minimum": 0.5, "maximum": 20.0,
                                          "default": _p("ce.rinse_min_capillary_volumes"), "required": False,
                                          "description": "rinse volume in capillary volumes"},
                    "pressure_psi": {"type": "number", "unit": "psi", "minimum": 1.0, "maximum": 100.0,
                                     "default": 20.0, "required": False, "description": "rinse drive pressure (psi)"},
                },
            },
            "standby": {
                "kind": "official_op",
                "description": "put PA 800 Plus high-voltage and optical modules into standby (call rinse_capillary before next run)",
                "uses_command": False,
                "arguments": {},
            },
        }

    def position_names(self):
        names = [f"{tray}:{row}{column}" for tray in ("SI", "SO") for row in "ABCDEF" for column in range(1, 9)]
        names += [f"{tray}:{row}{column}" for tray in ("BI", "BO") for row in "ABCDEF" for column in range(1, 7)]
        return tuple(names)

    def inspect(self):
        view = super().inspect() | {"capillary_filled_with": self._public_fill()}
        if self.official_ops:
            view["official_ops"] = {
                "rinsed": self._rinsed,
                "rinsed_volumes": round(self._rinsed_volumes, 3),
                "standby": self._standby,
            }
        return view

    def _require_pa_ready(self, now_s=None):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled",
                              "construct AnalyticalStation or PA800 with official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        return now_s

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        state = self._official_job
        if state["op"] == "rinse_capillary":
            if elapsed_s > 0:
                self._standby = False
                added = state["capillary_volumes"] * min(1.0, elapsed_s / state["target_s"])
                self._rinsed_volumes += added
                if self._rinsed_volumes >= _p("ce.rinse_min_capillary_volumes") - 1e-9:
                    self._rinsed = True
                    self._carryover_sample = {}
                else:
                    decay = exp(-added)
                    self._carryover_sample = {k: v * decay for k, v in self._carryover_sample.items() if v * decay > 1e-9}
            return {"rinsed": self._rinsed, "rinsed_volumes": round(self._rinsed_volumes, 3),
                    "standby": self._standby, "elapsed_s": round(elapsed_s, 3)}
        raise AssertionError(f"unexpected PA800 official op {state['op']}")

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_pa_ready(now_s)
        if command == "rinse_capillary":
            unknown = sorted(set(arguments) - {"capillary_volumes", "pressure_psi"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}",
                                         "use only capillary_volumes, pressure_psi")
            cv = arguments.get("capillary_volumes", _p("ce.rinse_min_capillary_volumes"))
            if type(cv) not in (int, float) or not isfinite(cv) or not 0.5 <= cv <= 20.0:
                raise dc.ValidationError("capillary_volumes", f"capillary_volumes={cv!r} is outside 0.5 to 20.0",
                                         "use 0.5 to 20.0 capillary volumes")
            pressure = arguments.get("pressure_psi", 20.0)
            if type(pressure) not in (int, float) or not isfinite(pressure) or not 1.0 <= pressure <= 100.0:
                raise dc.ValidationError("pressure_psi", f"pressure_psi={pressure!r} is outside 1.0 to 100.0 psi",
                                         "use 1.0 to 100.0 psi")
            target_s = round(float(cv) * _p("ce.rinse_volume_s") * (20.0 / float(pressure)), 6)
            return self._start_official_job(
                "rinse_capillary", {"capillary_volumes": float(cv), "pressure_psi": float(pressure)}, target_s,
                {"op": "rinse_capillary", "capillary_volumes": float(cv), "target_s": target_s}, now_s=now_s,
            )
        if command == "standby":
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "standby takes no arguments", "pass {}")
            self._time_s = now_s
            self._standby = True
            self._rinsed = False
            self._rinsed_volumes = 0.0
            return {"mode": "standby", "standby": True, "rinsed": False}
        raise dc.ValidationError("command", f"unknown official command {command!r}",
                                 f"use one of {', '.join(self.OFFICIAL_COMMANDS)}")

    @staticmethod
    def _nominal_fill_label(vial_id, position):
        tag = (vial_id or "").lower()
        if "gel" in tag:
            return "SDS gel buffer"
        if "rinse" in tag:
            return "rinse solution"
        return f"rinsed from {position}"

    def _public_fill(self):
        return self._public_capillary_fill

    # geometry
    def total_length_m(self):
        return (self.method["capillary_length_to_detector"] + _p("ce.length_offset_cm")) / 100

    def radius_m(self):
        return self.method["capillary_id"] * 1e-6 / 2

    def capillary_volume_ul(self):
        return pi * self.radius_m() ** 2 * self.total_length_m() * 1e9

    def _viscosity_factor(self):
        temperature = self.method["capillary_temperature"]
        return water_viscosity_pas(25.0) / water_viscosity_pas(temperature)

    def mobility(self, props):
        if self.capillary_fill["reagent"] != "sds_gel_buffer":
            return _p("ce.free_solution_mobility_m2_v_s") * self._viscosity_factor()
        return (_p("ce.sieving_mobility_m2_v_s") * (props["sds_mass_kda"] / 150.0) ** -_p("ce.sieving_exponent")
                * self._viscosity_factor())

    def current_ua(self, voltage_kv):
        temperature = self.method["capillary_temperature"]
        reagent = self.capillary_fill["reagent"]
        if reagent is None:
            return 0.0
        conductivity = _p("ce.gel_conductivity_s_m") * (1 + _p("ce.conductivity_temperature_coefficient") * (temperature - 25.0))
        if reagent != "sds_gel_buffer":
            conductivity *= 3.0
        return conductivity * voltage_kv * 1000 / self.total_length_m() * pi * self.radius_m() ** 2 * 1e6

    def _rinse_ul(self, step):
        reagent = self.capillary_fill["reagent"]
        viscosity = _p("ce.gel_viscosity_mpas" if reagent == "sds_gel_buffer" else "ce.rinse_viscosity_mpas") * 1e-3
        pressure = step["pressure"] * self.PSI_PA
        flow_m3_s = pi * self.radius_m() ** 4 * pressure / (8 * viscosity * self.total_length_m())
        return max(0.0, flow_m3_s * step["duration"] * 60 * 1e9)

    @staticmethod
    def step_seconds(step):
        return step["duration"] * (1 if step["type"] == "inject" else 60)

    def _validate_sequence(self, rows, method):
        if self.official_ops and self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby",
                              "call rinse_capillary before running a sequence")
        required = {row["position"] for row in rows}
        required.update(step[end] for step in method["time_program"] for end in ("inlet", "outlet") if end in step)
        missing = sorted(position for position in required if self.positions.get(position) is None)
        if missing:
            raise DeviceFault("VialMissing", "The required vial is missing.",
                              f"load the required vials at {', '.join(missing)} on {self.id}")

    def _plan_row(self, index, row, clock):
        program = self.method["time_program"]
        duration = sum(self.step_seconds(step) for step in program)
        before = 0.0
        for step in program:
            if step["type"] == "inject":
                break
            before += self.step_seconds(step)
        return {"row": index + 1, "position": row["position"], "sample_name": row.get("sample_name", ""), "volume_ul": 0.0,
                "inject_s": clock + before, "end_s": clock + duration, "next_s": clock + duration, "status": "planned"}

    def _draw(self, vial, entry):
        """Run the time program up to the injection; return the injected sample (and book rinse liquid)."""
        taken = sample_state.EMPTY
        entry["steps"] = []
        injected = False
        for step in self.method["time_program"]:
            if step["type"] == "rinse":
                self._rinse(step, entry)
            elif step["type"] == "inject":  # the inlet is the sequence row's sample vial
                taken = self._inject(vial, step, entry)
                injected = True
            elif step["type"] == "separate":
                if not injected:
                    entry["steps"].append({"type": "separate", "note": "no sample injected before this step"})
                break
        return taken

    def _rinse(self, step, entry):
        inlet, outlet = self.positions[step["inlet"]], self.positions[step["outlet"]]
        volume = min(self._rinse_ul(step), inlet.well.volume_ul)
        before_inlet, before_outlet = inlet.well, outlet.well
        inlet.well, moved = take_aliquot(inlet.well, volume)
        # the capillary is pushed out into the outlet vial; its new fill is the rinse reagent
        reagent = next((name for name in REAGENTS if name in moved), None)
        pushed = min(volume, self.capillary_volume_ul())
        outlet.well = replace(outlet.well, volume_ul=outlet.well.volume_ul + volume,
                              components=sample_state.combine(outlet.well.components, moved))
        self._lineage_rinse(inlet, outlet, before_inlet, before_outlet, step, entry)
        if volume >= self.capillary_volume_ul():
            self.capillary_fill = {"reagent": reagent, "volume_ul": self.capillary_volume_ul()}
        # Update public capillary label solely from nominal rinse parameters and inlet label.
        nom_visc = _p("ce.gel_viscosity_mpas" if self._public_capillary_fill == "SDS gel buffer"
                      else "ce.rinse_viscosity_mpas") * 1e-3
        nom_flow = pi * self.radius_m() ** 4 * (step["pressure"] * self.PSI_PA) / (8 * nom_visc * self.total_length_m())
        if max(0.0, nom_flow * step["duration"] * 60 * 1e9) >= self.capillary_volume_ul():
            self._public_capillary_fill = self._nominal_fill_label(inlet.id, step["inlet"])
        entry.setdefault("_truth_rinse_steps", []).append({
            "inlet": step["inlet"],
            "outlet": step["outlet"],
            "volume_ul": round(volume, 4),
            "capillary_volumes": round(volume / self.capillary_volume_ul(), 3),
            "pushed_ul": round(pushed, 4),
        })
        entry["steps"].append({"type": "rinse", "status": "completed"})

    def _lineage_rinse(self, inlet, outlet, before_inlet, before_outlet, step, entry):
        """A rinse pushes inlet liquid through the capillary into the outlet vial: a transfer into an empty outlet,
        a merge with what the outlet already holds."""
        log = lineage.active(self)
        if log is None:
            return
        time_s = self._lineage_job()["started_s"]
        source = self._lineage_vial(log, inlet, before_inlet, time_s)
        inlet.well = lineage.tag(inlet.well, source)
        inputs = [(source, before_inlet.volume_ul - inlet.well.volume_ul)]
        if before_outlet.volume_ul > 0:
            prior = self._lineage_vial(log, outlet, before_outlet, time_s)
            inputs.insert(0, (prior, before_outlet.volume_ul))
            op = "merge"
        else:
            op = "transfer"
        made = log.new_node([node for node, _ in inputs], label=lineage_label(outlet.id))
        log.record(op, instrument=self.id, time_s=time_s, inputs=inputs,
                   outputs=[(made, (outlet.id, "A1"), outlet.well.volume_ul)], params=self._lineage_params(entry, step=step),
                   loss_ul=sum(volume for _, volume in inputs) - outlet.well.volume_ul)
        outlet.well = lineage.tag(outlet.well, made)

    def _inject(self, vial, step, entry):
        if step["mode"] == "pressure":
            reagent = self.capillary_fill["reagent"]
            viscosity = _p("ce.gel_viscosity_mpas" if reagent == "sds_gel_buffer" else "ce.rinse_viscosity_mpas") * 1e-3
            volume = (pi * self.radius_m() ** 4 * step["pressure"] * self.PSI_PA / (8 * viscosity * self.total_length_m())
                      * step["duration"] * 1e9)
            vial.well, taken = take_aliquot(vial.well, volume)
            entry["plug_m"] = volume * 1e-9 / (pi * self.radius_m() ** 2)
            entry["steps"].append({"type": "inject", "mode": "pressure", "volume_nl": round(volume * 1000, 4)})
            return taken
        # electrokinetic: each analyte enters at its own velocity (sample bias)
        sign_ok = step["polarity"] == "reverse"
        field = step["voltage"] * 1000 / self.total_length_m()
        taken, plug = {}, 0.0
        well = vial.well
        for name, item in well.components.items():
            props = PROTEINS.get(name)
            if props is None or not sign_ok:
                continue
            distance = self.mobility(props) * field * step["duration"]
            volume = distance * pi * self.radius_m() ** 2 * 1e9
            fraction = min(1.0, volume / well.volume_ul)
            taken[name] = replace(item, amount=item.amount * fraction)
            plug = max(plug, distance)
        remaining = sample_state.subtract(well.components, sample_state.components(taken))
        vial.well = INJECT.apply(well, result=replace(well, components=remaining))
        entry["plug_m"] = plug
        entry["steps"].append({"type": "inject", "mode": "voltage", "polarity": step["polarity"]})
        return sample_state.components(taken)

    def _measure(self, entry, sample):
        program = self.method["time_program"]
        separate = next((s for s in program if s["type"] == "separate"), None)
        rate = self.method["data_rate"]
        duration_s = sum(s["duration"] * 60 for s in program if s["type"] == "separate")
        times = [i / rate for i in range(int(duration_s * rate) + 1)]
        wavelength = self.method["detector_wavelength"]
        length_d = self.method["capillary_length_to_detector"] / 100
        bands, current = [], 0.0
        if separate is not None:
            current = self.current_ua(separate["voltage"])
            if current > self.method["current_limit"]:
                entry["steps"].append({"type": "separate", "status": "current_limit_exceeded", "current_ua": round(current, 2)})
                separate = None
        if separate is not None and separate["polarity"] == "reverse":
            field = separate["voltage"] * 1000 / self.total_length_m()
            ramp = separate.get("ramp", 0.0) * 60
            diffusion = _p("ce.protein_diffusion_m2_s")
            unrinsed = self.official_ops and not self._rinsed
            tm_scale = 1.0 + (_p("ce.unrinsed_migration_shift_frac") if unrinsed else 0.0)
            for name, amount in sample.items():
                props = PROTEINS.get(name)
                if props is None or amount <= 0:
                    continue
                velocity = self.mobility(props) * field
                ramp_distance = velocity * ramp / 2
                tm = (length_d / velocity + ramp / 2) if ramp_distance < length_d else sqrt(2 * length_d * ramp / velocity)
                tm *= tm_scale
                if tm > duration_s:
                    continue
                variance = 2 * diffusion * tm + entry.get("plug_m", 0.0) ** 2 / 12 + (_p("ce.detector_window_um") * 1e-6) ** 2 / 12
                sd = sqrt(variance) / velocity
                concentration_area = amount * 1e-3 / (pi * self.radius_m() ** 2 * 1e6 * velocity)  # (mg/mL) s
                area = protein_absorptivity(props, wavelength) * (self.method["capillary_id"] * 1e-4) * concentration_area
                bands.append((tm, sd, area))
                self._truth[self._active]["injections"][-1].setdefault("migration_s", {})[name] = tm
            if self.official_ops:
                for name, carry_amt in self._carryover_sample.items():
                    props = PROTEINS.get(name)
                    if props is None or carry_amt <= 0:
                        continue
                    velocity = self.mobility(props) * field
                    ramp_distance = velocity * ramp / 2
                    tm = (length_d / velocity + ramp / 2) if ramp_distance < length_d else sqrt(2 * length_d * ramp / velocity)
                    tm *= tm_scale
                    if tm > duration_s:
                        continue
                    variance = 2 * diffusion * tm + entry.get("plug_m", 0.0) ** 2 / 12 + (_p("ce.detector_window_um") * 1e-6) ** 2 / 12
                    sd = sqrt(variance) / velocity * _p("ce.carryover_tailing_sigma_factor")
                    concentration_area = carry_amt * 1e-3 / (pi * self.radius_m() ** 2 * 1e6 * velocity)
                    area = protein_absorptivity(props, wavelength) * (self.method["capillary_id"] * 1e-4) * concentration_area
                    bands.append((tm, sd, area))
        if self.official_ops:
            self._carryover_sample = {name: amt * _p("ce.carryover_fraction")
                                      for name, amt in sample.items() if name in PROTEINS and amt > 0}
            self._rinsed = False
            self._rinsed_volumes = 0.0
        ideal = [sum(a * exp(-0.5 * ((t - tm) / sd) ** 2) / (sqrt(2 * pi) * sd) for tm, sd, a in bands) for t in times]
        signal = [v + self._rng.gauss(0.0, _p("ce.baseline_noise_au")) for v in ideal]
        minutes = [t / 60 for t in times]
        table = integrate(minutes, signal, noise_window=(0.0, min(1.0, minutes[-1] / 10)), baseline_window=2.0,
                          height_reject=self.method.get("height_reject", 0.0), area_reject=self.method.get("area_reject", 0.0))
        rows = rounded_peaks(table, {"time": "migration_time_min", "area": "area_au_s", "height": "height_au",
                                     "width_50": "width_50_min", "plates": "plates", "resolution": "resolution",
                                     "signal_to_noise": "signal_to_noise"})
        total = sum(row["area_au_s"] / row["migration_time_min"] for row in rows) or 1.0
        for row in rows:
            row["corrected_area"] = _round(row["area_au_s"] / row["migration_time_min"])
            row["corrected_area_percent"] = _round(100 * row["corrected_area"] / total)
        calibration = self.method.get("calibration") or []
        fit = None
        if len(calibration) >= 3:
            xs = [1 / p["migration_time"] for p in calibration]
            ys = [log10(p["molar_mass"]) for p in calibration]
            fit = linear_fit(xs, ys)
            for row in rows:
                row["molar_mass_kda"] = _round(10 ** (fit[0] + fit[1] / row["migration_time_min"]))
        if entry.get("_truth_rinse_steps"):
            self._truth[self._active]["injections"][-1]["rinse_steps"] = list(entry["_truth_rinse_steps"])
        record = {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                  "sample_name": entry["sample_name"], "status": "completed", "injected_s": entry["inject_s"],
                  "steps": entry["steps"], "separation_current_ua": round(current, 3),
                  "capillary_filled_with": self._public_fill(),
                  "signal": {"label": f"PDA {wavelength:g} nm", "x_unit": "min", "y_unit": "AU", "data_rate_hz": rate,
                             "x": [round(m, 5) for m in minutes], "y": [_round(v, 6) for v in signal]},
                  "noise_au": _round(table["noise_sd"]), "peaks": rows}
        if fit:
            record["calibration_fit"] = {"intercept_log10_kda": _round(fit[0]), "slope_min": _round(fit[1]), "r_squared": _round(fit[2])}
        return record


# ---------------------------------------------------------------- 8890B GC and 8697 headspace

class GC8890(AnalyticalDevice):
    """Temperature-programmed capillary GC with constant column flow, split/splitless inlet and FID."""

    key = "agilent_gc8890b"
    step_s = 0.05
    _held_by = None  # job ID of a headspace sequence that is using the GC
    OFFICIAL_COMMANDS = ("condition_column", "leak_check", "standby")

    def __init__(self, *, faults=None, **kwargs):
        clean_faults = dict(faults or {})
        self._has_inlet_leak = bool(clean_faults.pop("inlet_leak", False))
        super().__init__(faults=clean_faults, **kwargs)
        self._conditioned = False
        self._conditioned_s = 0.0
        self._leak_checked = False
        self._leak_passed = False
        self._standby = False

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        lo_t = round(self.ambient_c + _p("gc.oven_above_ambient_c"), 1)
        return {
            "condition_column": {
                "kind": "official_op",
                "description": "bake out and condition the capillary column to reduce stationary-phase bleed (wakes from standby)",
                "uses_command": False,
                "arguments": {
                    "duration_min": {"type": "number", "unit": "min", "minimum": 0.5, "maximum": 120.0, "default": 10.0,
                                     "required": False, "description": "column conditioning duration (min)"},
                    "temperature_c": {"type": "number", "unit": "°C", "minimum": lo_t, "maximum": _p("gc.oven_max_c"),
                                      "default": _p("gc.condition_default_temp_c"), "required": False,
                                      "description": "conditioning oven temperature (°C)"},
                },
            },
            "leak_check": {
                "kind": "official_op",
                "description": "pressurize inlet and measure pressure decay to verify carrier gas seal integrity",
                "uses_command": False,
                "arguments": {
                    "pressure_psi": {"type": "number", "unit": "psi", "minimum": 5.0, "maximum": _p("gc.inlet_pressure_max_psi"),
                                     "default": 25.0, "required": False, "description": "test hold pressure (psig)"},
                },
            },
            "standby": {
                "kind": "official_op",
                "description": "put GC oven, inlet and FID into standby (call condition_column before next run)",
                "uses_command": False,
                "arguments": {},
            },
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "conditioned": self._conditioned,
                "conditioned_s": round(self._conditioned_s, 3),
                "leak_checked": self._leak_checked,
                "leak_passed": self._leak_passed,
                "standby": self._standby,
            }
        return view

    def _require_gc_ready(self, now_s=None):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled",
                              "construct AnalyticalStation or GC8890 with official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        return now_s

    def _leak_fraction(self):
        if not self.official_ops:
            return 0.0
        if self._has_inlet_leak or not self._leak_passed:
            return _p("gc.unverified_leak_fraction")
        return 0.0

    def _effective_column_flow(self):
        return self.method["column_flow"] * (1.0 - self._leak_fraction())

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        state = self._official_job
        if state["op"] == "condition_column":
            if elapsed_s > 0:
                self._standby = False
                self._conditioned_s += elapsed_s * state["temp_scale"]
                self._conditioned = self._conditioned_s >= _p("gc.condition_min_s") - 1e-6
            return {
                "conditioned": self._conditioned, "conditioned_s": round(self._conditioned_s, 3),
                "standby": self._standby, "elapsed_s": round(elapsed_s, 3),
            }
        if state["op"] == "leak_check":
            completed = (not cancelled) and elapsed_s >= state["target_s"] - 1e-6
            decay = None
            limit = _p("gc.leak_threshold_psi_min")
            if completed:
                self._leak_checked = True
                decay = round(0.01 if not self._has_inlet_leak else 1.85, 4)
                self._leak_passed = decay <= limit + 1e-12
            return {
                "completed": completed, "leak_checked": self._leak_checked, "leak_passed": self._leak_passed,
                "pressure_decay_psi_min": decay, "limit_psi_min": limit, "elapsed_s": round(elapsed_s, 3),
            }
        raise AssertionError(f"unexpected GC official op {state['op']}")

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_gc_ready(now_s)
        if command == "condition_column":
            unknown = sorted(set(arguments) - {"duration_min", "temperature_c"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only duration_min, temperature_c")
            duration_min = arguments.get("duration_min", 10.0)
            if type(duration_min) not in (int, float) or not isfinite(duration_min) or not 0.5 <= duration_min <= 120.0:
                raise dc.ValidationError("duration_min", f"duration_min={duration_min!r} is outside 0.5 to 120.0 min", "use 0.5 to 120.0 min")
            lo_t = self.ambient_c + _p("gc.oven_above_ambient_c")
            hi_t = _p("gc.oven_max_c")
            temp_c = arguments.get("temperature_c", _p("gc.condition_default_temp_c"))
            if type(temp_c) not in (int, float) or not isfinite(temp_c) or not lo_t <= temp_c <= hi_t:
                raise dc.ValidationError("temperature_c", f"temperature_c={temp_c!r} is outside {lo_t} to {hi_t} °C",
                                         f"use {lo_t} to {hi_t} °C")
            temp_scale = max(0.25, min(1.5, (temp_c - self.ambient_c) / (_p("gc.condition_default_temp_c") - self.ambient_c)))
            args = {"duration_min": float(duration_min), "temperature_c": float(temp_c)}
            return self._start_official_job("condition_column", args, duration_min * 60.0,
                                            {"op": "condition_column", "temp_scale": temp_scale}, now_s=now_s)
        if command == "leak_check":
            unknown = sorted(set(arguments) - {"pressure_psi"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only pressure_psi")
            pressure = arguments.get("pressure_psi", 25.0)
            hi_p = _p("gc.inlet_pressure_max_psi")
            if type(pressure) not in (int, float) or not isfinite(pressure) or not 5.0 <= pressure <= hi_p:
                raise dc.ValidationError("pressure_psi", f"pressure_psi={pressure!r} is outside 5.0 to {hi_p} psi",
                                         f"use 5.0 to {hi_p} psi")
            target_s = _p("gc.leak_check_s")
            return self._start_official_job("leak_check", {"pressure_psi": float(pressure)}, target_s,
                                            {"op": "leak_check", "target_s": target_s}, now_s=now_s)
        if command == "standby":
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "standby takes no arguments", "pass {}")
            self._time_s = now_s
            self._standby = True
            self._conditioned = False
            self._conditioned_s = 0.0
            return {"mode": "standby", "standby": True, "conditioned": False}
        raise dc.ValidationError("command", f"unknown official command {command!r}",
                                 f"use one of {', '.join(self.OFFICIAL_COMMANDS)}")

    def _validate_sequence(self, rows, method):
        if self.official_ops and self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby",
                              "call condition_column on the GC before running")

    def position_names(self):
        return ()

    def oven_temperature(self, time_min):
        """Oven temperature (°C) following the program, limited by the achievable heating rate (Table 4)."""
        return self._oven_profile(time_min)

    def _oven_segments(self):
        segments = [(self.method["oven_initial_temperature"], self.method["oven_initial_hold"])]
        for ramp in self.method["oven_ramps"]:
            segments.append((ramp["rate"], ramp["value"], ramp["hold"]))
        return segments

    def _oven_profile(self, time_min, *, step_min=0.01):
        cache = getattr(self, "_oven_cache", None)
        key = repr(self.method["oven_initial_temperature"]) + repr(self.method["oven_initial_hold"]) + repr(self.method["oven_ramps"])
        if cache is None or cache[0] != key:
            temperatures = [self.method["oven_initial_temperature"]]
            t, temperature = 0.0, temperatures[0]
            hold_until = self.method["oven_initial_hold"]
            ramps = list(self.method["oven_ramps"])
            target, rate = None, 0.0
            while len(temperatures) < 200000:
                t += step_min
                if t <= hold_until + 1e-12 or (target is None and not ramps):
                    temperatures.append(temperature)
                    if target is None and not ramps and t > hold_until:
                        break
                    continue
                if target is None:
                    ramp = ramps.pop(0)
                    target, rate = ramp["value"], ramp["rate"]
                    pending_hold = ramp["hold"]
                heating = target > temperature
                limit = next(r for upper, r in _p("gc.achievable_ramp_c_min") if temperature <= upper) if heating else rate
                step = min(rate, limit) * step_min
                if abs(target - temperature) <= step:
                    temperature = target
                    hold_until = t + pending_hold
                    target = None
                else:
                    temperature += step if target > temperature else -step
                temperatures.append(temperature)
            self._oven_cache = (key, temperatures, step_min)
            cache = self._oven_cache
        _, temperatures, step = cache
        index = min(len(temperatures) - 1, int(time_min / step))
        return temperatures[index]

    def program_length_min(self):
        self._oven_profile(0.0)
        return (len(self._oven_cache[1]) - 1) * self._oven_cache[2]

    def _helium_viscosity(self, temperature_c):
        eta0, exponent = _p("gc.helium_viscosity")
        return eta0 * ((temperature_c + 273.15) / 273.15) ** exponent

    def column_dims(self):
        length, diameter, film = _p("gc.column")
        return length, diameter / 2000, film * 1e-6

    def inlet_pressure_psi(self, temperature_c):
        """Head pressure (psig) for the constant column flow at an oven temperature (Poiseuille, compressible)."""
        length, radius, _ = self.column_dims()
        outlet = _p("lab.atmospheric_pressure_psi") * 6894.757
        flow = self._effective_column_flow() * 1e-6 / 60 * (temperature_c + 273.15) / 298.15
        eta = self._helium_viscosity(temperature_c)
        inlet = sqrt(outlet ** 2 + 16 * eta * length * outlet * flow / (pi * radius ** 4))
        return (inlet - outlet) / 6894.757

    def hold_up_s(self, temperature_c):
        length, radius, _ = self.column_dims()
        outlet = _p("lab.atmospheric_pressure_psi") * 6894.757
        inlet = outlet + self.inlet_pressure_psi(temperature_c) * 6894.757
        eta = self._helium_viscosity(temperature_c)
        return 32 * eta * length ** 2 / (3 * radius ** 2) * (inlet ** 3 - outlet ** 3) / (inlet ** 2 - outlet ** 2) ** 2

    def k_at(self, props, temperature_c):
        length, radius, film = self.column_dims()
        beta = radius / (2 * film)
        temperature = temperature_c + 273.15
        return exp(-(props["gc_enthalpy_kj_mol"] * 1000 - temperature * props["gc_entropy_j_mol_k"]) / (8.314462618 * temperature)) / beta

    def retention(self, props):
        x, t = 0.0, 0.0
        stop = self.run_time_min() * 60
        while t < stop:
            temperature = self._oven_profile(t / 60)
            k = self.k_at(props, temperature)
            rate = 1 / (self.hold_up_s(temperature) * (1 + k))
            if x + rate * self.step_s >= 1:
                return t + (1 - x) / rate, temperature, k
            x += rate * self.step_s
            t += self.step_s
        return None, None, None

    def peak_sd_s(self, tr, temperature_c, k, injection_s, k_initial):
        length, radius, film = self.column_dims()
        tm = self.hold_up_s(temperature_c)
        velocity = length / tm * 100  # cm/s
        dm = _p("gc.solute_gas_diffusion_cm2_s") * ((temperature_c + 273.15) / 373.15) ** 1.75
        r_cm, df_cm = radius * 100, film * 100
        h = (2 * dm / velocity + (1 + 6 * k + 11 * k ** 2) / (96 * (1 + k) ** 2) * r_cm ** 2 * velocity / dm
             + 2 * k / (3 * (1 + k) ** 2) * df_cm ** 2 * velocity / _p("gc.stationary_diffusion_cm2_s"))
        plates = length * 100 / h
        column_sd = tm * (1 + k) / sqrt(plates)
        injection_sd = injection_s / sqrt(12) / (1 + k_initial)
        return sqrt(column_sd ** 2 + injection_sd ** 2)

    def run_time_min(self):
        return self.program_length_min()

    def _measure_injection(self, sample_ug, injection_s, record):
        """FID trace and peak table of one run; sample_ug is the material that reached the inlet (µg)."""
        leak_frac = self._leak_fraction()
        eff_flow = self._effective_column_flow()
        on_column = (1 / (1 + self.method["split_ratio"]) if self.method["inlet_mode"] == "split"
                     else 1 - exp(-self.method["purge_time"] * eff_flow / (_p("gc.splitless_liner_ul") / 1000)))
        transfer_eff = 1.0 - leak_frac
        rate = self.method["data_rate"]
        relative = dict(_p("gc.data_rates"))[rate]
        run_min = self.run_time_min()
        times = [i / rate for i in range(int(run_min * 60 * rate) + 1)]
        bands = []
        truth = {}
        initial = self.method["oven_initial_temperature"]
        for name, amount in sample_ug.items():
            props = VOLATILES.get(name)
            if props is None or amount <= 0:
                continue
            tr, temperature, k = self.retention(props)
            if tr is None:
                continue
            sd = self.peak_sd_s(tr, temperature, k, injection_s, self.k_at(props, initial))
            carbon_g = amount * on_column * transfer_eff * 1e-6 * props["carbon_mass_fraction"] * props["fid_response_factor"]
            bands.append((tr, sd, carbon_g * _p("gc.fid_sensitivity_c_g") * 1e12))  # pA s
            truth[name] = tr
        bleed_deficit = (0.0 if (not self.official_ops or self._conditioned)
                         else max(0.0, 1.0 - self._conditioned_s / _p("gc.condition_min_s")))
        bleed_mult = 1.0 + _p("gc.unconditioned_bleed_multiplier") * bleed_deficit
        extra_noise = _p("gc.unconditioned_bleed_noise_pa") * bleed_deficit * relative
        noise = _p("gc.fid_mdl_g_c_s") * _p("gc.fid_sensitivity_c_g") * 1e12 / 2 * relative + extra_noise
        b0, t0, width = _p("gc.bleed_pa")
        signal = []
        for t in times:
            value = sum(a * exp(-0.5 * ((t - tr) / sd) ** 2) / (sqrt(2 * pi) * sd) for tr, sd, a in bands)
            bleed = b0 * exp((self._oven_profile(t / 60) - t0) / width)
            if bleed_mult != 1.0:
                bleed *= bleed_mult
            signal.append(3.0 + bleed + value + self._rng.gauss(0.0, noise))
        minutes = [t / 60 for t in times]
        table = integrate(minutes, signal, noise_window=(0.0, min(0.5, run_min / 10)), baseline_window=1.0,
                          height_reject=self.method.get("height_reject", 0.0), area_reject=self.method.get("area_reject", 0.0))
        record.update({"signal": {"label": "FID1 A", "x_unit": "min", "y_unit": "pA", "data_rate_hz": rate,
                                  "x": [round(m, 5) for m in minutes], "y": [round(v, 5) for v in signal]},
                       "inlet_pressure_psi": round(self.inlet_pressure_psi(initial), 3),
                       "noise_pa": _round(table["noise_sd"]),
                       "peaks": rounded_peaks(table, {"time": "retention_time_min", "area": "area_pa_s", "height": "height_pa",
                                                      "width_50": "width_50_min", "area_percent": "area_percent",
                                                      "plates": "plates", "resolution": "resolution",
                                                      "tailing_factor": "tailing_factor", "signal_to_noise": "signal_to_noise"})})
        return truth, on_column

    # A blank run (no injection) is the GC's own start command; headspace runs come through HS8697.
    def _plan_row(self, index, row, clock):
        end = clock + self.run_time_min() * 60
        return {"row": index + 1, "position": None, "sample_name": "blank", "volume_ul": 0.0, "inject_s": clock,
                "end_s": end, "next_s": end, "status": "planned"}

    def _inject_entry(self, entry):
        entry["status"] = "injected"
        entry["taken"] = sample_state.EMPTY
        entry["vial_id"] = None
        self._truth[self._active]["injections"].append({"row": entry["row"], "position": None, "vial_id": None, "injected": {}})

    def _measure(self, entry, sample):
        record = {"row": entry["row"], "position": None, "vial_id": None, "sample_name": "blank", "status": "completed",
                  "injected_s": entry["inject_s"]}
        self._measure_injection({}, 0.0, record)
        return record


class HS8697(AnalyticalDevice):
    """Static valve-and-loop headspace: equilibrate, pressurize, fill the loop, inject into the GC inlet."""

    key = "agilent_hs8697"
    OFFICIAL_COMMANDS = ("open_hood", "close_hood", "leak_check", "vent_loop")

    def __init__(self, *, gc=None, faults=None, **kwargs):
        clean_faults = dict(faults or {})
        self._has_pneumatic_leak = bool(clean_faults.pop("pneumatic_leak", False))
        self.gc = gc
        super().__init__(faults=clean_faults, **kwargs)
        self._oven_hood_open = False
        self._leak_checked = False
        self._leak_passed = False
        self._loop_vented = False
        self._loop_vented_s = 0.0

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "open_hood": {
                "kind": "official_op",
                "description": "open the 8697 oven hood for inspection or maintenance (blocks sequences until closed)",
                "uses_command": False,
                "arguments": {},
            },
            "close_hood": {
                "kind": "official_op",
                "description": "close the 8697 oven hood before leak checks, venting or running a sequence",
                "uses_command": False,
                "arguments": {},
            },
            "leak_check": {
                "kind": "official_op",
                "description": "pressurize the headspace flow path and measure pressure decay to verify pneumatic seal integrity",
                "uses_command": False,
                "arguments": {
                    "pressure_psi": {"type": "number", "unit": "psi", "minimum": 5.0,
                                     "maximum": _p("hs.pressure_psi")[1],
                                     "default": _p("hs.leak_check_default_pressure_psi"), "required": False,
                                     "description": "test hold pressure (psig)"},
                },
            },
            "vent_loop": {
                "kind": "official_op",
                "description": "depressurize and purge the sample loop and vent line to clear residual volatile carryover",
                "uses_command": False,
                "arguments": {
                    "duration_s": {"type": "number", "unit": "s", "minimum": 1.0, "maximum": 600.0,
                                   "default": _p("hs.vent_loop_min_s"), "required": False,
                                   "description": "sample loop vent purge duration (s)"},
                },
            },
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["oven_hood_open"] = self._oven_hood_open
            view["official_ops"] = {
                "oven_hood_open": self._oven_hood_open,
                "leak_checked": self._leak_checked,
                "leak_passed": self._leak_passed,
                "loop_vented": self._loop_vented,
                "loop_vented_s": round(self._loop_vented_s, 3),
            }
        return view

    def _require_hs_ready(self, now_s=None, *, require_hood_closed=False):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled",
                              "construct AnalyticalStation or HS8697 with official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        if require_hood_closed and self._oven_hood_open:
            raise DeviceFault("AccessOpen", f"{self.id} oven hood is open",
                              "call close_hood before leak checking, venting or running headspace")
        return now_s

    def open_hood(self, *, now_s=None):
        return self.execute_official("open_hood", {}, now_s=now_s)

    def close_hood(self, *, now_s=None):
        return self.execute_official("close_hood", {}, now_s=now_s)

    def leak_check(self, *, pressure_psi=None, now_s=None):
        args = {} if pressure_psi is None else {"pressure_psi": pressure_psi}
        return self.execute_official("leak_check", args, now_s=now_s)

    def vent_loop(self, *, duration_s=None, now_s=None):
        args = {} if duration_s is None else {"duration_s": duration_s}
        return self.execute_official("vent_loop", args, now_s=now_s)

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        state = self._official_job
        if state["op"] == "leak_check":
            completed = (not cancelled) and elapsed_s >= state["target_s"] - 1e-6
            decay = None
            limit = _p("hs.leak_threshold_psi_min")
            if completed:
                self._leak_checked = True
                decay = round(0.01 if not self._has_pneumatic_leak else 1.65, 4)
                self._leak_passed = decay <= limit + 1e-12
            return {
                "completed": completed, "leak_checked": self._leak_checked, "leak_passed": self._leak_passed,
                "pressure_decay_psi_min": decay, "limit_psi_min": limit, "elapsed_s": round(elapsed_s, 3),
            }
        if state["op"] == "vent_loop":
            if elapsed_s > 0:
                self._loop_vented_s += elapsed_s
                self._loop_vented = self._loop_vented_s >= _p("hs.vent_loop_min_s") - 1e-6
                keep = 0.0 if self._loop_vented else exp(-elapsed_s / _p("hs.vent_loop_tau_s"))
                remaining = {}
                for name, amount in self._ledger["carryover"].items():
                    kept = amount * keep
                    purged = amount - kept
                    if purged > 0:
                        self._ledger["vented"][name] = self._ledger["vented"].get(name, 0.0) + purged
                    if kept > 0:
                        remaining[name] = kept
                self._ledger["carryover"] = remaining
            return {
                "completed": (not cancelled) and elapsed_s >= state["target_s"] - 1e-6,
                "loop_vented": self._loop_vented,
                "loop_vented_s": round(self._loop_vented_s, 3),
                "elapsed_s": round(elapsed_s, 3),
            }
        raise AssertionError(f"unexpected HS8697 official op {state['op']}")

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        if command == "open_hood":
            now_s = self._require_hs_ready(now_s)
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "open_hood takes no arguments", "pass {}")
            self._time_s = now_s
            self._oven_hood_open = True
            return {"oven_hood_open": True}
        if command == "close_hood":
            now_s = self._require_hs_ready(now_s)
            if arguments:
                raise dc.ValidationError(sorted(arguments)[0], "close_hood takes no arguments", "pass {}")
            self._time_s = now_s
            self._oven_hood_open = False
            return {"oven_hood_open": False}
        if command == "leak_check":
            now_s = self._require_hs_ready(now_s, require_hood_closed=True)
            unknown = sorted(set(arguments) - {"pressure_psi"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only pressure_psi")
            pressure = arguments.get("pressure_psi", _p("hs.leak_check_default_pressure_psi"))
            hi_p = _p("hs.pressure_psi")[1]
            if type(pressure) not in (int, float) or not isfinite(pressure) or not 5.0 <= pressure <= hi_p:
                raise dc.ValidationError("pressure_psi", f"pressure_psi={pressure!r} is outside 5.0 to {hi_p} psi",
                                         f"use 5.0 to {hi_p} psi")
            target_s = _p("hs.leak_check_s")
            return self._start_official_job("leak_check", {"pressure_psi": float(pressure)}, target_s,
                                            {"op": "leak_check", "target_s": target_s}, now_s=now_s)
        if command == "vent_loop":
            now_s = self._require_hs_ready(now_s, require_hood_closed=True)
            unknown = sorted(set(arguments) - {"duration_s"})
            if unknown:
                raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}", "use only duration_s")
            duration_s = arguments.get("duration_s", _p("hs.vent_loop_min_s"))
            if type(duration_s) not in (int, float) or not isfinite(duration_s) or not 1.0 <= duration_s <= 600.0:
                raise dc.ValidationError("duration_s", f"duration_s={duration_s!r} is outside 1.0 to 600.0 s",
                                         "use 1.0 to 600.0 s")
            return self._start_official_job("vent_loop", {"duration_s": float(duration_s)}, float(duration_s),
                                            {"op": "vent_loop", "target_s": float(duration_s)}, now_s=now_s)
        raise dc.ValidationError("command", f"unknown official command {command!r}",
                                 f"use one of {', '.join(self.OFFICIAL_COMMANDS)}")

    def position_names(self):
        return tuple(str(i) for i in range(1, _p("hs.tray_positions") + 1))

    def capacity_for(self, position):
        return 1000.0 * max(_p("hs.vial_sizes_ml"))

    def _effective_carryover_fraction(self):
        base = _p("hs.carryover_fraction")
        if not self.official_ops or self._loop_vented:
            return base
        unvented = _p("hs.unvented_carryover_fraction")
        return base + (unvented - base) * exp(-self._loop_vented_s / _p("hs.vent_loop_tau_s"))

    def _carryover_fraction(self):
        loop, oven, line = (self.method["loop_temperature"], self.method["oven_temperature"],
                            self.method["transfer_line_temperature"])
        cold = max(0.0, oven - loop) + max(0.0, loop - line)
        return self._effective_carryover_fraction() + min(0.5, _p("hs.loop_condensation_per_c") * cold) * 0.5

    def _plan_row(self, index, row, clock):
        """Row 0 equilibrates from the sequence start. Later vials overlap in the 12-vial oven so each is ready one GC
        cycle after the previous injection; if the GC needs longer than the GC cycle time, the vial waits (and
        equilibrates longer) until the GC is ready."""
        equilibration = self.method["vial_equilibration_time"] * 60
        overhead = (self.method["pressure_equilibration_time"] + self.method["loop_equilibration_time"]) * 60
        gc_needed = self.method["injection_duration"] * 60 + self.gc_method_run_s()
        cycle = self.method["gc_cycle_time"] * 60
        if index == 0:
            inject, waited = clock + equilibration + overhead, 0.0
        else:
            inject, waited = clock + max(cycle, gc_needed), max(0.0, gc_needed - cycle)
        end = inject + gc_needed
        return {"row": index + 1, "position": row["position"], "sample_name": row.get("sample_name", ""), "volume_ul": 0.0,
                "inject_s": inject, "equilibration_min": (equilibration + waited) / 60, "gc_waited_s": waited,
                "end_s": end, "next_s": inject, "status": "planned"}

    def gc_method_run_s(self):
        return self.gc.run_time_min() * 60

    def start_sequence(self, rows, method, *, now_s=None, command="run_sequence"):
        if self.official_ops and self._oven_hood_open:
            raise DeviceFault("AccessOpen", f"{self.id} oven hood is open",
                              "call close_hood before running headspace")
        if self.gc is None:
            raise DeviceFault("NotConnected", "the headspace sampler has no GC on its transfer line", "connect the 8890B GC")
        if self.gc._state != "idle":
            raise DeviceFault("DeviceBusy", f"{self.gc.id} is not ready", "wait for the GC or recover it")
        if self.gc.official_ops and self.gc._standby:
            raise DeviceFault("DeviceInStandby", f"{self.gc.id} is in standby",
                              "call condition_column on the GC before running headspace")
        if self.gc.method is None:
            raise DeviceFault("SettingRequired", f"{self.gc.id} has no method", "set the GC method first")
        job_id = super().start_sequence(rows, method, now_s=now_s, command=command)
        if self._active == job_id:  # the GC runs the headspace injections until the sequence ends
            self.gc._state = "running"
            self.gc._held_by = job_id
        return job_id

    def _finish(self, job, end_s, status, error=None):
        super()._finish(job, end_s, status, error)
        if self.official_ops and job.get("command") == "run_sequence":
            self._loop_vented = False
            self._loop_vented_s = 0.0
        if self.gc is not None and getattr(self.gc, "_held_by", None) == job["job_id"]:
            self.gc._held_by = None
            self.gc._state = "idle"
            self.gc._time_s = max(self.gc._time_s, end_s)

    def partition(self, props, temperature_c):
        return exp(props["partition_a"] + props["partition_b"] / (temperature_c + 273.15))

    def _draw(self, vial, entry):
        """Equilibrate the vial, pressurize, vent through the loop. The loop content goes to the GC inlet; the rest of
        the gas that left the vial is vented. Condensation in a loop or line colder than the oven keeps a share back."""
        oven = self.method["oven_temperature"]
        liquid_ml = vial.well.volume_ul / 1000
        overfilled = liquid_ml >= self.method["vial_size"]
        gas_ml = max(1e-6, self.method["vial_size"] - liquid_ml)
        beta = gas_ml / liquid_ml if liquid_ml > 0 else float("inf")
        tau = _p("hs.equilibration_tau_min") / (1 + _p("hs.shake_speedup") * self.method["shake_value"])
        approach = 1 - exp(-entry["equilibration_min"] / tau)
        atmosphere = _p("lab.atmospheric_pressure_psi")
        vial_abs = self.method["vial_fill_pressure"] + atmosphere
        final = self.method["final_loop_pressure"] if self.method["loop_fill_mode"] == "custom" else 0.0  # Default mode: 0 psi
        loop_abs = final + atmosphere
        loop_ml = self.method["loop_volume"]
        cold = max(0.0, oven - self.method["loop_temperature"]) + max(0.0, self.method["loop_temperature"]
                                                                         - self.method["transfer_line_temperature"])
        condensed_share = min(0.5, _p("hs.loop_condensation_per_c") * cold)
        leak_transfer_factor = 1.0
        if self.official_ops and (self._has_pneumatic_leak or not self._leak_passed):
            jitter = self._rng.gauss(0.0, _p("hs.unverified_leak_rsd"))
            leak_transfer_factor = max(0.1, min(1.0, 1.0 - _p("hs.unverified_leak_loss_fraction") + jitter))
        removed, to_gc, condensed = {}, {}, {}
        for name, item in vial.well.components.items():
            props = VOLATILES.get(name)
            if props is None or liquid_ml <= 0:
                continue
            k = self.partition(props, oven)
            gas = item.amount * beta / (k + beta) * approach
            leaving = gas * (1 - loop_abs / vial_abs) if vial_abs > loop_abs else 0.0
            in_loop = min(leaving, gas / gas_ml * loop_ml * (loop_abs / vial_abs)
                          * (oven + 273.15) / (self.method["loop_temperature"] + 273.15)) * leak_transfer_factor
            removed[name] = leaving
            condensed[name] = in_loop * condensed_share
            to_gc[name] = in_loop - condensed[name]
            self._ledger["vented"][name] = self._ledger["vented"].get(name, 0.0) + leaving - in_loop
        taken = sample_state.components({name: replace(vial.well.components[name], amount=amount)
                                         for name, amount in removed.items() if amount > 0})
        remaining = sample_state.subtract(vial.well.components, taken)
        vial.well = INJECT.apply(vial.well, result=replace(vial.well, components=remaining))
        entry["to_gc"], entry["condensed"], entry["equilibrium_fraction"] = to_gc, condensed, approach
        entry["overfilled"] = overfilled
        return taken

    def _route(self, entry):
        """The previous rows' loop residue joins this injection; this row's condensate and the specified carry-over
        share stay in the loop for the next one."""
        carry_frac = self._effective_carryover_fraction()
        released = self._ledger["carryover"]
        sample = dict(entry["to_gc"])
        for name, amount in released.items():
            sample[name] = sample.get(name, 0.0) + amount
        carry = {name: entry["condensed"].get(name, 0.0) + amount * carry_frac for name, amount in sample.items()}
        sample = {name: amount - amount * carry_frac for name, amount in sample.items()}
        self._ledger["carryover"] = {name: amount for name, amount in carry.items() if amount > 0}
        for name, amount in sample.items():
            self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + amount
        entry["eluted"] = sample
        return sample

    def _measure(self, entry, sample):
        injection_s = self.method["loop_volume"] / _p("hs.transfer_flow_ml_min") * 60
        record = {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                  "sample_name": entry["sample_name"], "status": "completed", "injected_s": entry["inject_s"],
                  "gc_device": self.gc.id, "vial_equilibration_min": round(entry["equilibration_min"], 4)}
        truth, on_column = self.gc._measure_injection(sample, injection_s, record)
        if entry.get("overfilled") and "signal" in record and "y" in record["signal"]:
            y = record["signal"]["y"]
            distorted = [round(v + self._rng.gauss(0.0, 25.0), 5) for v in y]
            record["signal"]["y"] = distorted
            record["noise_pa"] = _round(max(float(record.get("noise_pa", 0.0)), 25.0))
        self._truth[self._active]["injections"][-1]["retention_s"] = truth
        self._truth[self._active]["injections"][-1]["to_gc"] = dict(entry["to_gc"])
        self._truth[self._active]["injections"][-1]["equilibrium_fraction"] = entry["equilibrium_fraction"]
        self._truth[self._active]["injections"][-1]["on_column_fraction"] = on_column
        self._truth[self._active]["injections"][-1]["overfilled"] = bool(entry.get("overfilled", False))
        return record
