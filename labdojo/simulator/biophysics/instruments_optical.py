"""DynaPro PR3 and Uncle light scattering, and Maurice electrophoresis."""

from math import exp, floor, log10, pi, sin, sqrt
from random import Random

from labdojo.simulator import sample_clock
from labdojo.simulator.biophysics.constants import DLS_MIN_VOLUME_UL, FORMATS, PROTEIN, ZERO_C, _p
from labdojo.simulator.biophysics.settings import BiophysicsError, ValidationError
from labdojo.simulator.biophysics.runtime import (
    Device, _moving_average, _onset, _round, _series, add_to_ledger, draw, eta_water_mpa_s,
    protein_fractions, species,
)
from labdojo.simulator.biophysics.official_ops import (
    OfficialOpsMixin, _v, dls_spec, maurice_spec, uncle_spec,
)
from labdojo.simulator.biophysics.runtime import DeviceFault, _hash_uniform

# ================================================================ light scattering (DynaPro and Uncle)

def scattering_vector_per_nm(wavelength_nm, angle_deg, n_medium=1.33):
    return 4.0 * pi * n_medium * sin(angle_deg * pi / 360.0) / wavelength_nm


def light_scattering(items, temperature_c, volume_ul, wavelength_nm, angle_deg, form_factor=True):
    """Intensity-weighted DLS moments and SLS intensity of protein A species (Rayleigh scattering, sphere form factor)."""
    rows = []
    q = scattering_vector_per_nm(wavelength_nm, angle_deg)
    for name, conc, mass, rh, width in species(items, temperature_c, volume_ul):
        factor = exp(-(q * 0.775 * rh) ** 2 / 3.0) if form_factor else 1.0
        rows.append((name, conc, mass, rh, width, conc * mass * factor))
    total = sum(row[5] for row in rows)
    if total <= 0:
        return {"signal": 0.0, "rh_z": None, "pdi": None, "rows": rows}
    gamma = sum(row[5] / row[3] for row in rows) / total  # intensity-weighted mean of 1/Rh
    second = sum(row[5] * ((1.0 / row[3]) ** 2 * (1.0 + row[4] ** 2)) for row in rows) / total
    pdi = max(0.0, second / gamma ** 2 - 1.0)
    return {"signal": total, "rh_z": 1.0 / gamma, "pdi": pdi, "rows": rows}


def regularization_peaks(scatter):
    """Peaks of the regularization histogram: species within a factor 3 in Rh merge; %Mass by the Rayleigh sphere model."""
    rows = sorted(scatter["rows"], key=lambda row: row[3])
    groups = []
    for row in rows:
        if groups and row[3] / groups[-1][0][3] < 3.0:
            groups[-1].append(row)
        else:
            groups.append([row])
    total = sum(row[5] for row in rows)
    peaks = []
    for group in groups:
        intensity = sum(row[5] for row in group)
        radius = intensity / sum(row[5] / row[3] for row in group)
        peaks.append({"radius": radius, "intensity": intensity / total, "mass_raw": intensity / radius ** 3,
                      "pd": sqrt(sum(row[5] * row[4] ** 2 for row in group) / intensity)})
    mass_total = sum(p["mass_raw"] for p in peaks)
    for p in peaks:
        p["mass"] = p.pop("mass_raw") / mass_total if mass_total else 0.0
    return peaks


class DynaProPR3(OfficialOpsMixin, Device):
    asset = "wyatt_dynapro_pr3"
    positions_spec = {"plate": ("microplate_96", "halfarea_96", "microplate_384")}
    OFFICIAL = dls_spec()

    def _official_hidden(self):
        return {"convection_radius_bias": self._hidden_draw("convection_radius_bias", "dls.convection_radius_bias"),
                "convection_pdi_add": self._hidden_draw("convection_pdi_add", "dls.convection_pdi_add"),
                "laser_drift_fraction": self._hidden_draw("laser_drift_fraction", "dls.laser_drift_fraction")}

    def _official_run_context(self, ops, method):
        thermal_ok = (ops["flag"]["temperature_equilibrated"]
                      and abs(ops["temp"]["plate"] - method["set_temperature"]) <= _v("dls.temperature_tolerance_c"))
        return {"thermal_ok": thermal_ok}

    def conditions(self, position, carrier):
        return sample_clock.Conditions(temperature_c=self.station.method(self.id)["set_temperature"])

    def start_read(self, arguments, method):
        ops = self._official_gate(method, "read_plate") if self.official_ops else None
        carrier = self.carrier_at("plate")
        wells = arguments["wells"]
        for well in wells:
            if well not in FORMATS[carrier.format][0]:
                raise ValidationError("wells", f"{carrier.format} has no well {well!r}", "name wells of the loaded plate")
            if carrier.wells.get(well) is None or carrier.wells[well].volume_ul <= 0:
                raise BiophysicsError("SampleMissing", f"well {well} is empty", "read filled wells only")
        per_well = method["number_of_acquisitions"] * method["acquisition_time"] + _p("dls.read_overhead_s")
        job_id = self.begin("read_plate", arguments, method, per_well * len(wells))
        self._run = {"wells": [], "carrier": carrier}
        if ops is not None:
            self._run["ops"] = ops
        for index, well in enumerate(wells):
            self._schedule(self.station.time_s + (index + 1) * per_well, lambda w=well: self._read_well(w))
        self._schedule(self.station.time_s + per_well * len(wells), self._finish_read)
        return job_id

    def _read_well(self, well_name):
        method = self._jobs[self._active]["method"]
        carrier = self._run["carrier"]
        well = self.view(carrier)[well_name]
        item = well.components.get(PROTEIN)
        temp = well.temperature_c
        scatter = light_scattering(item, temp, well.volume_ul, _p("dls.laser_nm"), _p("dls.angle_deg"), form_factor=False)
        signal = scatter["signal"]
        floor_signal = _p("dls.min_signal_mg_ml_da")
        low_volume = well.volume_ul < DLS_MIN_VOLUME_UL.get(carrier.format, 0.0)
        hetero = _p("dls.heterodyne_fraction") if low_volume else 0.0
        amplitude = _p("dls.amplitude_max") * signal / (signal + floor_signal) * (1.0 - hetero) ** 2
        ops = self._run.get("ops")
        bias = pdi_add = 0.0
        sos_factor = 1.0
        if ops is not None:
            hidden = ops["hidden"]
            if not ops["thermal_ok"]:
                bias, pdi_add = hidden["convection_radius_bias"], hidden["convection_pdi_add"]
                sos_factor = _v("dls.convection_sos_factor")
            amplitude *= 1.0 - hidden["laser_drift_fraction"] * ops["res"]["laser"]
        radius_factor = (1.0 + hetero) * (1.0 + bias) if ops is not None else (1.0 + hetero)
        laser = method["laser_power"] / 100.0
        count_rate = _p("dls.counts_per_mg_ml_da") * (signal + floor_signal * (1.0 + 20.0 * hetero)) * laser
        attenuation = 1.0
        saturated = False
        if method["auto_attenuation"]:
            if count_rate > _p("dls.max_count_rate"):
                attenuation = _p("dls.max_count_rate") / count_rate
        elif count_rate > _p("dls.max_count_rate"):
            saturated = True
            amplitude *= 0.2
        acquisitions = []
        dust_p = _p("dls.dust_probability")
        for k in range(method["number_of_acquisitions"]):
            if scatter["rh_z"] is None:
                radius, pdi = None, None
            else:
                cv = _p("dls.radius_cv_ref") * sqrt(5.0 / method["acquisition_time"]) * sqrt((signal + floor_signal) / signal)
                radius = scatter["rh_z"] * radius_factor * (1.0 + self._rng.gauss(0.0, cv))
                pdi = max(0.0, scatter["pdi"] + self._rng.gauss(0.0, cv)) + pdi_add
            sos = 1.0 + abs(self._rng.gauss(0.0, 2.0))
            dust = self._rng.random() < dust_p
            if dust and radius is not None:
                sos = _p("dls.dust_sos") * (0.5 + self._rng.random())
                radius *= _p("dls.dust_radius_factor")
                pdi = pdi + 0.3
            sos *= sos_factor
            marked = saturated or sos > method["maximum_sos"] or amplitude < method["minimum_amplitude"] or radius is None
            acquisitions.append({"acquisition": k + 1, "radius_nm": _round(radius, 5), "pd_index": _round(pdi, 4),
                                 "amplitude": _round(amplitude * (1.0 + self._rng.gauss(0.0, 0.01)), 4),
                                 "baseline": _round(1.0 + abs(self._rng.gauss(0.0, 0.0005)) + (0.01 if dust else 0.0), 6),
                                 "sos": _round(sos, 4), "intensity_cnt_s": _round(count_rate * attenuation * (3.0 if dust else 1.0), 5),
                                 "marked": marked, "saturated": saturated, "_dust": dust})
        good = [a for a in acquisitions if not a["marked"]]
        # Analysis noise comes from its own stream so that the data filters never change later raw acquisitions.
        analysis = Random(f"{self._seed}:{self._active}:{well_name}:regularization")
        summary = {"well": well_name, "temperature_c": _round(temp, 5), "volume_ul": _round(well.volume_ul, 6),
                   "attenuation_percent": _round(100.0 * (1.0 - attenuation), 4),
                   "acquisitions": [{k: v for k, v in a.items() if k != "_dust"} for a in acquisitions],
                   "percent_acqs_unmarked": _round(100.0 * len(good) / len(acquisitions), 4)}
        if good:
            radius = sum(a["radius_nm"] for a in good) / len(good)
            pd_index = sum(a["pd_index"] for a in good) / len(good)
            eta = eta_water_mpa_s(temp) * 1e-3
            diffusion = 1.380649e-23 * (temp + ZERO_C) / (6 * pi * eta * radius * 1e-9)
            peaks = regularization_peaks(scatter)
            dusty = sum(1 for a in good if a["_dust"]) / len(good)
            out = []
            for p in peaks:
                share = p["intensity"] * (1.0 - 0.5 * dusty) * (1.0 + analysis.gauss(0.0, 0.01))
                out.append({"radius_nm": _round(p["radius"] * radius_factor * (1.0 + analysis.gauss(0.0, 0.02)), 5),
                            "percent_intensity": share, "percent_mass": p["mass"], "percent_pd": _round(100.0 * p["pd"], 4)})
            if dusty:
                out.append({"radius_nm": _round(500.0 * (1.0 + analysis.gauss(0.0, 0.1)), 5), "percent_intensity": 0.5 * dusty,
                            "percent_mass": 0.0, "percent_pd": 30.0})
            norm = sum(p["percent_intensity"] for p in out)
            mass_norm = sum(p["percent_mass"] for p in out)
            for p in out:
                p["percent_intensity"] = _round(100.0 * p["percent_intensity"] / norm, 5)
                p["percent_mass"] = _round(100.0 * p["percent_mass"] * (1.0 + analysis.gauss(0.0, 0.005)) / mass_norm, 5)
            summary.update({"radius_nm": _round(radius, 5), "pd_index": _round(pd_index, 4), "percent_pd": _round(100.0 * sqrt(pd_index), 4),
                            "diffusion_coefficient_cm2_s": _round(diffusion * 1e4, 5), "peaks": out})
        else:
            summary.update({"radius_nm": None, "pd_index": None, "percent_pd": None, "diffusion_coefficient_cm2_s": None, "peaks": []})
        flags = []
        if low_volume:
            flags.append("volume_below_plate_minimum")
        if saturated:
            flags.append("detector_saturated")
        if amplitude < 0.5 * _p("dls.amplitude_max") * 0.5:
            flags.append("low_amplitude")
        summary["flags"] = flags
        self._run["wells"].append(summary)
        self._truth[self._active].setdefault("dust", []).append(sum(1 for a in acquisitions if a["_dust"]))

    def _finish_read(self):
        wells = self._run["wells"]
        self._run = None
        self.finish({"wells": wells})


# ================================================================ Uncle

class Uncle(OfficialOpsMixin, Device):
    asset = "unchained_uncle"
    positions_spec = {f"uni{n}": ("uncle_uni",) for n in (1, 2, 3)}
    THERMAL = ("Tm & Tagg", "Sizing with thermal ramp")
    OFFICIAL = uncle_spec()

    def _official_hidden(self):
        slots = tuple(self.positions_spec)
        pick = min(len(slots) - 1, int(_hash_uniform(self._seed, self.asset, "official_ops", "leaky_uni") * len(slots)))
        return {"leaky_uni": slots[pick]}

    def _official_reveal(self, flag):
        leaky = self._ops["hidden"]["leaky_uni"]
        return {"uni_status": {name: ("leaking" if name == leaky else "sealed")
                               for name, carrier in self.positions.items() if carrier is not None}}

    def _official_position_changed(self, position):
        self._official_reset("uni_seal_verified")

    def __init__(self, station, **options):
        super().__init__(station, **options)
        self._program = None
        self._run = None

    def conditions(self, position, carrier):
        if self._program is not None:
            return self._program
        return sample_clock.Conditions(temperature_c=self.station.ambient_c)

    def start_experiment(self, arguments, method):
        ops = self._official_gate(method, "run_experiment") if self.official_ops else None
        samples = []
        for ref in arguments["samples"]:
            carrier, well = self.well_ref(ref)
            if carrier.wells.get(well) is None or carrier.wells[well].volume_ul <= 0:
                raise BiophysicsError("SampleMissing", f"cuvette {ref} is empty", "load the Uni first")
            samples.append((ref, carrier, well))
        if ops is not None and ops["flag"]["uni_seal_verified"]:
            leaky = ops["hidden"]["leaky_uni"]
            if any(ref.rpartition(":")[0] == leaky for ref, _, _ in samples):
                raise DeviceFault("UniSealFault", f"{leaky} failed the seal inspection", "run samples on a sealed Uni")
        application = method["application"]
        start, end, rate = method["start_temperature"], method["end_temperature"], method["ramp_rate"]
        hold = 120.0
        if application in self.THERMAL:
            if end <= start:
                raise ValidationError("end_temperature", "end_temperature must be above start_temperature", "raise end_temperature")
            ramp_s = (end - start) / rate * 60.0
            duration = hold + ramp_s
        else:
            duration = hold + len(samples) * method["dls_acquisitions"] * method["dls_acquisition_time"]
        job_id = self.begin("run_experiment", arguments, method, duration)
        t0 = self.station.time_s
        self._program = sample_clock.Conditions(temperature_c=start)
        self._run = {"samples": samples, "points": {ref: [] for ref, _, _ in samples}, "sizing": {ref: [] for ref, _, _ in samples}}
        if ops is not None:
            self._run["ops"] = ops
        if application in self.THERMAL:
            self._schedule(t0 + hold, lambda: self._begin_ramp(t0 + hold, start, end, rate))
            interval = _p("uncle.measurement_interval_c")
            count = int(floor((end - start) / interval + 1e-9))
            for k in range(count + 1):
                self._schedule(t0 + hold + k * interval / rate * 60.0, lambda k=k: self._measure(k))
        else:
            per = method["dls_acquisitions"] * method["dls_acquisition_time"]
            for index, sample in enumerate(samples):
                self._schedule(t0 + hold + (index + 1) * per, lambda s=sample: self._size(s))
        self._schedule(t0 + duration, self._finish_experiment)
        return job_id

    def _begin_ramp(self, t0, start, end, rate):
        self._program = sample_clock.Conditions(temperature_c=end, ramp=(t0, start, rate / 60.0))

    def _dls(self, well):
        item = well.components.get(PROTEIN)
        scatter = light_scattering(item, well.temperature_c, well.volume_ul, _p("uncle.dls_laser_nm"), _p("uncle.dls_angle_deg"))
        if scatter["rh_z"] is None:
            return None, None
        method = self._jobs[self._active]["method"]
        cv = _p("dls.radius_cv_ref") * sqrt(20.0 / (method["dls_acquisitions"] * method["dls_acquisition_time"]))
        return 2.0 * scatter["rh_z"] * (1.0 + self._rng.gauss(0.0, cv)), max(0.0, scatter["pdi"] + self._rng.gauss(0.0, cv))

    def _measure(self, k):
        method = self._jobs[self._active]["method"]
        program = sample_clock.air_temperature(self._program, self.station.time_s)
        sizing = method["application"] == "Sizing with thermal ramp"
        every = max(1, int(round(2.0 / _p("uncle.measurement_interval_c"))))
        ops = self._run.get("ops")
        noise_factor = 1.0 + (_v("uncle.unready_noise_factor") - 1.0) * ops["res"]["laser"] if ops is not None else 1.0
        for ref, carrier, well_name in self._run["samples"]:
            well = self.view(carrier)[well_name]
            item = well.components.get(PROTEIN)
            conc = item.amount / well.volume_ul / 1000.0 if item is not None else 0.0  # mg/mL
            shares = protein_fractions(item, well.temperature_c) if item is not None else {"native": 0.0}
            noise = _p("uncle.bcm_noise_nm") * max(1.0, 0.05 / max(conc, 1e-9))
            if ops is not None:
                noise *= noise_factor
            bcm = (_p("protein_a.bcm_native_nm") + (_p("protein_a.bcm_unfolded_nm") - _p("protein_a.bcm_native_nm"))
                   * (1.0 - shares["native"]) + self._rng.gauss(0.0, noise)) if item is not None else None
            sls_rel = _p("uncle.sls_noise_rel")
            if ops is not None:
                sls_rel *= noise_factor
            sls = {}
            for wavelength in (266, 473):
                scatter = light_scattering(item, well.temperature_c, well.volume_ul, wavelength, _p("uncle.sls_angle_deg"))
                value = scatter["signal"] * 0.01 * (473.0 / wavelength) ** 4
                sls[wavelength] = value * (1.0 + self._rng.gauss(0.0, sls_rel)) + self._rng.gauss(0.0, 5.0)
            if ops is not None and ref.rpartition(":")[0] == ops["hidden"]["leaky_uni"] and program > _v("uncle.leak_onset_c"):
                excess = program - _v("uncle.leak_onset_c")
                sls[266] *= 1.0 + _v("uncle.leak_sls_gain_per_c") * excess
                sls[473] *= 1.0 + 0.5 * _v("uncle.leak_sls_gain_per_c") * excess
                if bcm is not None:
                    bcm -= _v("uncle.leak_bcm_drop_nm_per_c") * excess
            self._run["points"][ref].append((program, bcm, sls[266], sls[473]))
            if sizing and k % every == 0:
                diameter, pdi = self._dls(well)
                self._run["sizing"][ref].append((program, diameter, pdi))

    def _size(self, sample):
        ref, carrier, well_name = sample
        well = self.view(carrier)[well_name]
        diameter, pdi = self._dls(well)
        self._run["sizing"][ref].append((well.temperature_c, diameter, pdi))

    def _finish_experiment(self):
        method = self._jobs[self._active]["method"]
        results = []
        for ref, _, _ in self._run["samples"]:
            points, sizing = self._run["points"][ref], self._run["sizing"][ref]
            entry = {"sample": ref}
            if points:
                temps = [p[0] for p in points]
                bcm = [p[1] for p in points]
                s266, s473 = [p[2] for p in points], [p[3] for p in points]
                entry.update({"temperature_c": _series(temps), "bcm_nm": [_round(value) for value in bcm], "sls_266_au": _series(s266),
                              "sls_473_au": _series(s473)})
                smooth = _moving_average(bcm, 2) if all(value is not None for value in bcm) else []
                deriv = [(smooth[i + 1] - smooth[i - 1]) / (temps[i + 1] - temps[i - 1]) for i in range(1, len(smooth) - 1)]
                tm = None
                if deriv and max(deriv) > 10 * _p("uncle.bcm_noise_nm") / max(temps[2] - temps[0], 1e-9):
                    i = max(range(len(deriv)), key=deriv.__getitem__)
                    if 0 < i < len(deriv) - 1:
                        a, b, c = deriv[i - 1], deriv[i], deriv[i + 1]
                        shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
                        tm = temps[i + 1] + shift * (temps[i + 2] - temps[i + 1])
                    else:
                        tm = temps[i + 1]
                entry["tm_c"] = _round(tm, 5)
                entry["tonset_c"] = _round(_onset(temps, smooth, _p("uncle.onset_fraction")) if tm is not None else None, 5)
                for wavelength, values in ((266, s266), (473, s473)):
                    rise = max(values) - sum(values[:3]) / 3
                    entry[f"tagg_{wavelength}_c"] = _round(_onset(temps, _moving_average(values, 1), _p("uncle.onset_fraction"))
                                                           if smooth and rise > 20 * _p("uncle.sls_noise_rel") * abs(values[0]) + 50.0 else None, 5)
            if sizing:
                entry["sizing"] = [{"temperature_c": _round(t, 5), "z_average_diameter_nm": _round(d, 5), "pdi": _round(p, 4)}
                                   for t, d, p in sizing]
                entry["z_average_diameter_nm"] = _round(sizing[0][1], 5)
                entry["pdi"] = _round(sizing[0][2], 4)
                if method["application"] == "Sizing with thermal ramp" and len(sizing) > 5 and sizing[0][1] is not None:
                    entry["tsize_c"] = _round(_onset([s[0] for s in sizing], [s[1] for s in sizing], _p("uncle.onset_fraction")), 5)
            results.append(entry)
        self._program = None
        self._run = None
        self.finish({"application": method["application"], "samples": results})

    def on_cancel(self):
        self._program = None
        self._run = None


# ================================================================ Maurice

def find_peaks(xs, ys, noise, min_sigma=3.0):
    """Local maxima above min_sigma x noise, each integrated between the neighbouring minima (above the zero baseline)."""
    smooth = _moving_average(ys, 2)
    peaks = []
    i = 1
    n = len(xs)
    while i < n - 1:
        if smooth[i] > smooth[i - 1] and smooth[i] >= smooth[i + 1] and smooth[i] > min_sigma * noise:
            left = i
            while left > 0 and smooth[left - 1] < smooth[left] and smooth[left - 1] > 0.5 * noise:
                left -= 1
            right = i
            while right < n - 1 and smooth[right + 1] < smooth[right] and smooth[right + 1] > 0.5 * noise:
                right += 1
            area = sum((ys[j] + ys[j + 1]) / 2 * (xs[j + 1] - xs[j]) for j in range(left, right))
            peaks.append({"index": i, "x": xs[i], "height": smooth[i], "area": area})
            i = right + 1
        else:
            i += 1
    return peaks


class Maurice(OfficialOpsMixin, Device):
    asset = "proteinsimple_maurice"
    positions_spec = {"plate": ("microplate_96",), "cartridge": ("maurice_cief_cartridge", "maurice_cesds_cartridge")}
    OFFICIAL = maurice_spec()

    def _official_cartridge_faulty(self, cartridge):
        return (cartridge.injections > _v("maurice.guaranteed_injections")
                or _hash_uniform(self._seed, self.asset, "official_ops", "cartridge_fault", cartridge.id)
                < _v("maurice.hidden_fault_probability"))

    def _official_reveal(self, flag):
        cartridge = self.positions["cartridge"]
        return {"cartridge_ok": not self._official_cartridge_faulty(cartridge),
                "remaining_guaranteed_injections": max(0, int(_v("maurice.guaranteed_injections")) - cartridge.injections)}

    def _official_run_context(self, ops, method):
        cartridge = self.positions["cartridge"]
        return {"cartridge_faulty": cartridge is not None and self._official_cartridge_faulty(cartridge)}

    def _official_position_changed(self, position):
        if position == "cartridge":
            self._official_reset("prime")
            self._official_reset("cartridge_checked")

    def _official_factors(self):
        """(focus sigma factor, detector noise factor) of the running batch."""
        ops = self._run.get("ops")
        sigma = 1.0 + (_v("maurice.unprimed_sigma_factor") - 1.0) * ops["res"]["prime"]
        noise = 1.0
        if ops["cartridge_faulty"]:
            sigma *= _v("maurice.faulty_sigma_factor")
            noise = _v("maurice.faulty_noise_factor")
        return sigma, noise

    def _uses_position(self, position):
        return True

    def start_batch(self, arguments, method):
        ops = self._official_gate(method, "run_batch") if self.official_ops else None
        cartridge = self.positions["cartridge"]
        if cartridge is None:
            raise BiophysicsError("CartridgeMissing", "no cartridge installed", "place a cIEF or CE-SDS cartridge")
        mode = "cIEF" if cartridge.format == "maurice_cief_cartridge" else "CE-SDS"
        plate = self.carrier_at("plate")
        rows = []
        planned = {}
        for row in arguments["rows"]:
            well = row["well"]
            if well not in FORMATS[plate.format][0]:
                raise ValidationError("rows", f"no well {well!r} on the plate", "name a plate well")
            injections = row.get("injections", 1)
            need = injections * _p("maurice.load_ul")
            self.reserve_draw(planned, plate, well, need, minimum=_p("maurice.min_well_ul"))
            rows += [row] * injections
        if cartridge.injections + len(rows) > 200:
            raise BiophysicsError("CartridgeExhausted", f"{len(rows)} injections would take the cartridge past 200",
                                  "replace the cartridge or shorten the batch")
        if mode == "cIEF":
            per = _p("maurice.cief_overhead_s") + 60.0 * (method["prefocus_time"] + method["focus_time"])
        else:
            per = _p("maurice.cesds_overhead_s") + method["sample_injection_time"] + 60.0 * method["separation_time"]
        job_id = self.begin("run_batch", arguments, method, per * len(rows))
        self._run = {"mode": mode, "results": [], "plate": plate, "cartridge": cartridge}
        if ops is not None:
            self._run["ops"] = ops
        for index, row in enumerate(rows):
            self._schedule(self.station.time_s + (index + 1) * per, lambda i=index, r=row: self._inject(i, r))
        self._schedule(self.station.time_s + per * len(rows), self._finish_batch)
        return job_id

    def _inject(self, index, row):
        method = self._jobs[self._active]["method"]
        plate, cartridge = self._run["plate"], self._run["cartridge"]
        well = self.view(plate)[row["well"]]
        item = well.components.get(PROTEIN)
        conc_ug_ml = item.amount / well.volume_ul if item is not None and well.volume_ul > 0 else 0.0  # ng/µL = µg/mL
        add_to_ledger(self._ledger["waste"], draw(plate, row["well"], _p("maurice.load_ul")))
        cartridge.injections += 1
        record = {"injection": index + 1, "well": row["well"], "sample_name": row.get("sample_name", ""),
                  "cartridge_injection": cartridge.injections}
        if cartridge.injections > 100:
            record["warning"] = "cartridge beyond its 100 guaranteed injections"
        if self._run["mode"] == "cIEF":
            record.update(self._icief(item, conc_ug_ml, method))
        else:
            record.update(self._cesds(item, conc_ug_ml, method))
        self._run["results"].append(record)

    def _icief(self, item, conc, method):
        exposure = (method["focus_voltage"] / 3000.0) * method["focus_time"] * 60.0 + 0.25 * (method["prefocus_voltage"] / 1500.0) * method["prefocus_time"] * 60.0
        sigma = _p("maurice.pi_sigma_focused") + (_p("maurice.pi_sigma_unfocused") - _p("maurice.pi_sigma_focused")) * exp(-exposure / _p("maurice.focus_tau_s"))
        noise_factor = 1.0
        if self._run.get("ops") is not None:
            sigma_factor, noise_factor = self._official_factors()
            sigma *= sigma_factor
        pi0 = _p("protein_a.pi_main")
        components = []
        if item is not None:
            intact = item.properties["intact_fraction"]
            acidic, basic = _p("protein_a.acidic_share"), _p("protein_a.basic_share")
            components = [(pi0, intact * (1 - acidic - basic)), (pi0 - _p("protein_a.acidic_shift"), intact * acidic),
                          (pi0 + _p("protein_a.basic_shift"), intact * basic), (pi0 - _p("protein_a.fragment_pi_shift"), 1 - intact)]
        out = {}
        detectors = [("absorbance_280", _p("maurice.lod_abs_ug_ml"))]
        if method["detection"] == "Absorbance and Native Fluorescence":
            detectors.append(("native_fluorescence", _p("maurice.lod_nf_ug_ml") * sqrt(10.0 / method["native_fluorescence_exposure"])))
        xs = [round(3.0 + 0.005 * k, 6) for k in range(1401)]
        for label, lod in detectors:
            noise = 1.0
            scale = 3.0 * noise / lod  # signal height per µg/mL at full focus
            detector_noise = noise * noise_factor if self._run.get("ops") is not None else noise
            ys = []
            for x in xs:
                value = sum(share * conc * scale * _p("maurice.pi_sigma_focused") / sigma * exp(-0.5 * ((x - c) / sigma) ** 2)
                            for c, share in components)
                ys.append(value + self._rng.gauss(0.0, detector_noise))
            peaks = find_peaks(xs, ys, noise)
            total = sum(p["area"] for p in peaks)
            table = []
            if peaks:
                main = max(peaks, key=lambda p: p["area"])
                for p in peaks:
                    kind = "main" if p is main else ("acidic" if p["x"] < main["x"] else "basic")
                    table.append({"pi": round(p["x"], 3), "area": _round(p["area"], 5), "percent_area": _round(100 * p["area"] / total, 5),
                                  "peak_type": kind})
            summary = {f"percent_{kind}": _round(sum(r["percent_area"] for r in table if r["peak_type"] == kind), 5)
                       for kind in ("acidic", "main", "basic")} if table else {"percent_acidic": None, "percent_main": None, "percent_basic": None}
            out[label] = {"pi": _series(xs, 5), "signal": _series(ys, 5), "peaks": table, "summary": summary}
        return out

    def _cesds(self, item, conc, method):
        voltage = method["separation_voltage"]
        t_main = _p("maurice.cesds_main_fraction") * _p("maurice.cesds_reference_min") * 5750.0 / voltage
        t_frag = t_main * (1.0 + 0.25 * log10(_p("protein_a.fragment_mass_ratio")))
        load = conc * (method["sample_injection_voltage"] / 4600.0) * (method["sample_injection_time"] / 20.0)
        components = []
        if item is not None:
            intact = item.properties["intact_fraction"]
            components = [(t_main, intact), (t_frag, 1 - intact)]
        noise = 0.05
        dt = 0.005
        xs = [round(k * dt, 6) for k in range(int(method["separation_time"] / dt) + 1)]
        sigma = _p("maurice.cesds_sigma_min") * 5750.0 / voltage
        detector_noise = noise
        if self._run.get("ops") is not None:
            sigma_factor, noise_factor = self._official_factors()
            sigma *= sigma_factor
            detector_noise = noise * noise_factor
        ys = [sum(share * load * 0.02 * exp(-0.5 * ((x - c) / sigma) ** 2) for c, share in components) + self._rng.gauss(0.0, detector_noise)
              for x in xs]
        peaks = find_peaks(xs, ys, noise)
        for p in peaks:
            p["corrected"] = p["area"] / max(p["x"], 1e-9)
        total = sum(p["corrected"] for p in peaks)
        table = []
        if peaks:
            main = max(peaks, key=lambda p: p["corrected"])
            for p in peaks:
                kind = "main" if p is main else ("LMW" if p["x"] < main["x"] else "HMW")
                table.append({"migration_time_min": round(p["x"], 4), "area": _round(p["area"], 5),
                              "corrected_area": _round(p["corrected"], 5), "percent_corrected_area": _round(100 * p["corrected"] / total, 5),
                              "peak_type": kind})
        purity = next((r["percent_corrected_area"] for r in table if r["peak_type"] == "main"), None)
        return {"uv_220": {"time_min": _series(xs, 5), "signal": _series(ys, 5), "peaks": table, "percent_purity": purity}}

    def _finish_batch(self):
        mode, results = self._run["mode"], self._run["results"]
        self._run = None
        self.finish({"assay": mode, "injections": results})
