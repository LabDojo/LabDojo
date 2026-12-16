"""Batch 5a analytical instruments: Elementar vario EL cube, Shimadzu TOC-L, and Biotage Extrahera."""

from copy import deepcopy
from dataclasses import replace
from math import ceil, exp, log, pi, sqrt
from random import Random

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.analytical_extra.constants import FORMULAS, PARAMETERS, R_GAS, _e, _p
from labdojo.simulator.analytical_extra.runtime import (
    ExtraDevice, OfficialStartMixin, _operation, book, carbon_ug, deliver, gaussian_cdf, mass_fraction, phi_organic, take,
)


# ---------------------------------------------------------------- vario EL cube (CHNS)

CHNS_MODES = {"CHNS": ("N", "C", "H", "S"), "CHN": ("N", "C", "H"), "CNS": ("N", "C", "S"), "CN": ("N", "C")}
GASES = {"N": "N2", "C": "CO2", "H": "H2O", "S": "SO2"}
PEAK_SD_S = {"N": 5.0, "C": 8.0, "H": 12.0, "S": 10.0}
PARAMETERS["ea.peak_sd_s"] = _e(dict(PEAK_SD_S), "s", "assumption", "TCD peak widths after the purge-and-trap desorption", "峰形")


class Capsule(ad.Vial):
    """A tin capsule with a weighed solid sample; the balance reading is public, the composition is not."""

    def __init__(self, vial_id, well, weighed_mg):
        super().__init__(vial_id, well, 0.0)
        self.weighed_mg = weighed_mg

    def view(self):
        return {"vial_id": self.id, "weighed_mg": self.weighed_mg}


def arrhenius(reference, temperature_c):
    rate, t_ref, ea = reference
    return rate * exp(-ea * 1000 / R_GAS * (1 / (temperature_c + 273.15) - 1 / (t_ref + 273.15)))


class VarioELCube(OfficialStartMixin, ExtraDevice):
    """Flash combustion in O2, reduction on copper, purge-and-trap release of N2, CO2, H2O and SO2, TCD."""

    key = "elementar_varioel"
    x_name = "mass_mg"
    OFFICIAL_IMMEDIATE = ()
    OFFICIAL_START = ("run_blank_conditioning",)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._blank_conditioned = False
        self._conditioned_s = 0.0
        self._unconditioned_blank = dict(_p("ea.unconditioned_blank_mg")) if self.official_ops else {}

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "run_blank_conditioning": {
                "kind": "start", "uses_command": True,
                "description": "run high-temperature blank conditioning cycles on the combustion and reduction tubes to remove C/N background",
                "arguments": {
                    "duration_s": {"type": "number", "unit": "s", "minimum": 30.0, "maximum": 1200.0,
                                   "default": _p("ea.blank_conditioning_s"), "required": False,
                                   "description": "blank conditioning duration (s)"},
                },
            },
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "blank_conditioned": self._blank_conditioned,
                "conditioned_s": round(self._conditioned_s, 3),
                "residual_blank_mg": {e: round(self._unconditioned_blank.get(e, 0.0), 5) for e in ("C", "N")},
            }
        return view

    def _plan_official(self, command, args, *, method=None):
        return args["duration_s"], {"target_s": _p("ea.blank_conditioning_s")}

    def _apply_official_job(self, command, state, elapsed_s, *, status):
        if elapsed_s > 0:
            self._conditioned_s = min(state["target_s"], self._conditioned_s + elapsed_s)
            frac = self._conditioned_s / state["target_s"]
            base = _p("ea.unconditioned_blank_mg")
            self._unconditioned_blank = {e: base[e] * max(0.0, 1.0 - frac) for e in base}
            self._blank_conditioned = self._conditioned_s >= state["target_s"] - 1e-6
        return {
            "blank_conditioned": self._blank_conditioned,
            "conditioned_s": round(self._conditioned_s, 3),
            "residual_blank_mg": {e: round(self._unconditioned_blank.get(e, 0.0), 5) for e in ("C", "N")},
            "elapsed_s": round(elapsed_s, 3),
        }

    def position_names(self):
        return tuple(str(i) for i in range(1, _p("ea.carousel_positions") + 1))

    def capacity_for(self, position):
        return 0.0

    def _plan_row(self, index, row, clock):
        inject = clock + 60.0
        end = inject + _p("ea.cycle_s")
        return self._row_entry(index, row, inject, end, end)

    def _draw(self, vial, entry):
        """The capsule drops into the combustion tube: all of it leaves the carousel."""
        taken = vial.well.components
        result = replace(vial.well, components=sample_state.EMPTY)
        vial.well = _operation("combustion_drop", vial.well).apply(vial.well, result=result)
        entry["weight_mg"] = entry.get("weight_mg", getattr(vial, "weighed_mg", 0.0))
        return taken

    def element_masses(self, sample):
        masses = {"C": 0.0, "H": 0.0, "N": 0.0, "S": 0.0, "O": 0.0}
        for name, amount in sample.items():
            if name in FORMULAS:
                for element in masses:
                    masses[element] += amount * mass_fraction(name, element)
        return masses

    def conversion(self, masses):
        """Fractions of each element that reach the TCD as N2, CO2, H2O and SO2."""
        m = self.method
        supply = _p("ea.oxygen_flow_ml_min") * m["oxygen_dosing_time"] / 60 / 22.414  # mmol O2
        demand = masses["C"] / 12.011 + masses["H"] / 1.008 / 4 + masses["S"] / 32.06 - masses["O"] / 15.999 / 2 + _p("ea.tin_capsule_mg") / 118.71
        oxygen = min(1.0, supply / demand) if demand > 0 else 1.0
        burn = 1 - exp(-arrhenius(_p("ea.combustion_rate"), m["combustion_temperature"]) * m["oxygen_dosing_time"])
        reduce = 1 - exp(-arrhenius(_p("ea.reduction_rate"), m["reduction_temperature"]) * 20.0)
        return {"N": oxygen * reduce, "C": oxygen * burn, "H": oxygen, "S": oxygen * burn}

    def _measure(self, entry, sample):
        elements = CHNS_MODES[self.method["mode"]]
        masses = self.element_masses(sample)
        conversion = self.conversion(masses)
        gain, curvature, blank_mg = _p("ea.tcd_gain_counts_per_mg"), _p("ea.tcd_curvature_per_mg"), _p("ea.capsule_blank_mg")
        release = _p("ea.release_min")
        bands = {}
        for element in elements:
            extra = self._unconditioned_blank.get(element, 0.0) if (self.official_ops and not self._blank_conditioned) else 0.0
            detected = masses[element] * conversion[element] + blank_mg[element] + extra
            bands[element] = gain[element] * detected * (1 - curvature[element] * detected)
        self._truth[self._active]["injections"][-1]["element_mg"] = {k: masses[k] for k in elements}
        step = 0.5
        times = [i * step for i in range(int(_p("ea.cycle_s") / step) + 1)]
        noise = _p("ea.tcd_noise_counts")
        signal = []
        for t in times:
            value = 100.0 + sum(area * exp(-0.5 * ((t - release[e] * 60) / PEAK_SD_S[e]) ** 2) / (sqrt(2 * pi) * PEAK_SD_S[e])
                                for e, area in bands.items())
            signal.append(value + self._rng.gauss(0.0, noise))
        baseline = sum(signal[:36]) / 36
        areas = {}
        for element in ("N", "C", "H", "S"):
            if element not in elements:
                areas[element] = None
                continue
            centre = release[element] * 60
            areas[element] = sum(v - baseline for t, v in zip(times, signal) if abs(t - centre) <= 60.0) * step
        if entry["sample_type"] == "blank":
            self._blank = {e: a for e, a in areas.items() if a is not None}
        blank = getattr(self, "_blank", {})
        weight = entry["weight_mg"]
        corrected = {e: (a - blank.get(e, 0.0) if a is not None else None) for e, a in areas.items()}
        if entry["sample_type"] == "standard" and weight:
            for element, percent in entry["standard"].items():
                if corrected.get(element) is not None:
                    self.calibration.add(self._active, element, percent / 100 * weight, corrected[element])
        record = self._head(entry) | {"weight_mg": weight, "mode": self.method["mode"], "blank_subtracted": bool(blank),
                                      "signal": {"label": "TCD", "x_unit": "min", "y_unit": "counts", "data_rate_hz": 1 / step,
                                                 "x": [round(t / 60, 5) for t in times], "y": [round(v, 3) for v in signal]}}
        flags = []
        for element in ("N", "C", "H", "S"):
            low = element.lower()
            record[f"{low}_area"] = round(areas[element], 2) if areas[element] is not None else None
            percent = None
            if corrected[element] is not None and weight and entry["sample_type"] != "blank":
                value, flag = self.calibration.quantify(element, corrected[element])
                percent = ad._round(100 * value / weight, 5) if value is not None else None
                if flag != "ok":
                    flags.append(f"{element}: {flag}")
            record[f"{low}_percent"] = percent
        record["quantitation"] = flags or ["ok"]
        record["calibration"] = self.calibration.public()
        return record


# ---------------------------------------------------------------- TOC-L CSH

TOC_CHANNELS = {"TC": ("TC",), "IC": ("IC",), "TOC": ("TC", "IC"), "NPOC": ("NPOC",)}


class TOCL(OfficialStartMixin, ExtraDevice):
    """680 °C catalytic combustion and NDIR (TC), acidified IC reactor (IC), acidify-and-sparge NPOC."""

    key = "shimadzu_tocl"
    vial_capacity_ul = _p("toc.vial_capacity_ul")
    OFFICIAL_IMMEDIATE = ()
    OFFICIAL_START = ("sparge_purge",)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._sparge_purged = False
        self._sparge_purged_s = 0.0

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "sparge_purge": {
                "kind": "start", "uses_command": True,
                "description": "purge the sparge-gas line and acidification chamber before NPOC/TOC runs to remove residual IC carryover",
                "arguments": {
                    "duration_s": {"type": "number", "unit": "s", "minimum": 15.0, "maximum": 900.0,
                                   "default": _p("toc.sparge_purge_s"), "required": False,
                                   "description": "pre-sequence sparge purge duration (s)"},
                },
            },
        }

    def _unpurged_fraction(self):
        if not self.official_ops or self._sparge_purged:
            return 0.0
        target = _p("toc.sparge_purge_s")
        return max(0.0, 1.0 - self._sparge_purged_s / target)

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            frac = self._unpurged_fraction()
            view["official_ops"] = {
                "sparge_purged": self._sparge_purged,
                "sparge_purged_s": round(self._sparge_purged_s, 3),
                "ic_carryover_mg_l": round(_p("toc.unpurged_ic_carryover_mg_l") * frac, 3),
            }
        return view

    def _plan_official(self, command, args, *, method=None):
        return args["duration_s"], {"target_s": _p("toc.sparge_purge_s")}

    def _apply_official_job(self, command, state, elapsed_s, *, status):
        if elapsed_s > 0:
            self._sparge_purged_s = min(state["target_s"], self._sparge_purged_s + elapsed_s)
            self._sparge_purged = self._sparge_purged_s >= state["target_s"] - 1e-6
        frac = self._unpurged_fraction()
        return {
            "sparge_purged": self._sparge_purged,
            "sparge_purged_s": round(self._sparge_purged_s, 3),
            "ic_carryover_mg_l": round(_p("toc.unpurged_ic_carryover_mg_l") * frac, 3),
            "elapsed_s": round(elapsed_s, 3),
        }

    def position_names(self):
        return tuple(str(i) for i in range(1, _p("toc.vial_positions") + 1))

    def _row_method(self, entry):
        return entry.get("analysis", self.method["analysis"])

    def _noise_stream(self, key):
        return Random(f"{self.key}:{self._seed}:{key}")

    def sparged_ul(self):
        """Diluted syringe content that NPOC acidifies and sparges (room for every allowed injection)."""
        return min(_p("toc.syringe_ul"), self.method["max_injections"] * self.method["injection_volume"])

    def carbon_per_ul(self, values, volume_ul, channels):
        """(µg C per µL of original sample for TC, IC and NPOC; vented amounts) of a liquid with ``values``. NPOC
        acidifies and sparges the share of the liquid that fills the syringe; what leaves is vented."""
        if volume_ul <= 0:
            return {"TC": 0.0, "IC": 0.0, "NPOC": 0.0}, {}
        total = sum(carbon_ug(name, amount) for name, amount in values.items()) / volume_ul
        inorganic = carbon_ug("inorganic_carbon", values.get("inorganic_carbon", 0.0)) / volume_ul
        out, vented = {"TC": total, "IC": inorganic, "NPOC": total}, {}
        if "NPOC" in channels:
            sample_ul = self.sparged_ul() / self.method["dilution_factor"]
            share = min(1.0, sample_ul / volume_ul)
            fractions = self.sparge_fractions(self.sparged_ul(), {n: a * share for n, a in values.items()})
            vented = {name: values[name] * share * (1 - left) for name, left in fractions.items() if name in values}
            out["NPOC"] = total - sum(carbon_ug(n, a) for n, a in vented.items()) / (share * volume_ul)
        unpurged = self._unpurged_fraction()
        if unpurged > 0.0:
            carryover_ug_ul = (_p("toc.unpurged_ic_carryover_mg_l") / 1000.0) * unpurged
            if "NPOC" in channels:
                out["NPOC"] += carryover_ug_ul
            if "TC" in channels and "IC" in channels:
                out["TC"] += carryover_ug_ul
        return out, vented

    def sparge_fractions(self, sample_ul, components):
        """Fraction of each component left after acidification and sparging in the syringe (NPOC)."""
        m = self.method
        volume = min(_p("toc.syringe_ul"), sample_ul) / 1000  # mL
        unpurged = self._unpurged_fraction()
        sparge_efficiency = 1.0 - (1.0 - _p("toc.unpurged_sparge_efficiency")) * unpurged
        gas = _p("toc.sparge_gas_ml_min") * m["sparge_time"] * sparge_efficiency
        acid_mmol = m["acid_addition"] / 100 * volume * _p("toc.acid_mol_l")
        out = {}
        dic = components.get("inorganic_carbon", 0.0) * 1e-6  # mmol
        converted = min(1.0, acid_mmol / (2 * dic)) if dic > 0 else 1.0
        out["inorganic_carbon"] = (1 - converted) + converted * exp(-gas / (_p("toc.co2_partition") * volume))
        for name in components:
            if name in ad.VOLATILES:
                props = ad.VOLATILES[name]
                k = exp(props["partition_a"] + props["partition_b"] / 298.15)
                out[name] = exp(-gas / (k * volume))
        return out

    def _injections(self, channel, carbon_ug_per_injection, noise_rng):
        m = self.method
        blank = _p("toc.catalyst_blank_ug")[m["catalyst"]] if channel in ("TC", "NPOC") else 0.002
        area_sd = _p("toc.noise") * sqrt(120.0 / 0.5) * 0.5
        areas = []

        def one():
            areas.append(_p("toc.ndir_counts_per_ug") * (carbon_ug_per_injection + blank) + noise_rng.gauss(0.0, area_sd))

        for _ in range(m["number_of_injections"]):
            one()
        used = list(range(len(areas)))

        def cv(indices):
            values = [areas[i] for i in indices]
            mean = sum(values) / len(values)
            sd = sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1)) if len(values) > 1 else 0.0
            return 100 * sd / abs(mean) if mean else float("inf")

        while len(areas) < m["max_injections"] and len(used) > 1 and cv(used) > m["cv_limit"]:
            one()
            ordered = sorted(range(len(areas)), key=areas.__getitem__)
            n = m["number_of_injections"]
            used = min((ordered[i:i + n] for i in range(len(ordered) - n + 1)), key=lambda idx: areas[idx[-1]] - areas[idx[0]])
        return areas, sorted(used)

    def _plan_row(self, index, row, clock):
        """Injection counts follow the CV rule; the noise stream of each row is fixed, and the carbon per µL does not
        change when a vial is drawn, so the counts planned here are the counts measured at the injection time."""
        entry = self._row_entry(index, row, 0.0, 0.0, 0.0)
        channels = TOC_CHANNELS[self._row_method(entry)]
        vial = self.positions.get(row["position"])
        values = {n: i.amount for n, i in vial.well.components.items()} if vial is not None else {}
        per_ul, _ = self.carbon_per_ul(values, vial.well.volume_ul if vial is not None else 0.0, channels)
        entry["noise_key"] = f"{len(self._jobs) + 1}:{index + 1}"  # the job is registered after its rows are planned
        noise = self._noise_stream(entry["noise_key"])
        injection_ul = self.method["injection_volume"] / self.method["dilution_factor"]
        counts = {channel: len(self._injections(channel, per_ul[channel] * injection_ul, noise)[0]) for channel in channels}
        sparge = self.method["sparge_time"] * 60 if "NPOC" in channels else 0.0
        duration = sum(counts[c] * _p("toc.ic_cycle_s" if c == "IC" else "toc.tc_cycle_s") for c in channels)
        drawn = _p("toc.rinse_ul") + sum(counts[c] * injection_ul for c in channels if c != "NPOC")
        if "NPOC" in channels:
            drawn += self.sparged_ul() / self.method["dilution_factor"]
        start = clock + 30.0 + sparge
        entry.update(inject_s=start, end_s=start + duration, next_s=start + duration, counts=counts, volume_ul=drawn)
        return entry

    def _draw(self, vial, entry):
        """Draw the rinse and the sample; NPOC acidifies and sparges the syringe content (stripped carbon is vented);
        each injection's carbon is computed from what is left."""
        m = self.method
        volume = entry["volume_ul"]
        vial.well, taken = take(vial.well, volume)
        self._ledger["moved_ul"] += volume
        values = {name: item.amount for name, item in taken.items()}
        channels = TOC_CHANNELS[self._row_method(entry)]
        per_ul, vented = self.carbon_per_ul(values, volume, channels)
        book(self._ledger["vented"], vented)
        values = {name: amount - vented.get(name, 0.0) for name, amount in values.items()}
        injection_ul = m["injection_volume"] / m["dilution_factor"]
        noise = self._noise_stream(entry["noise_key"])
        entry["areas"] = {channel: self._injections(channel, per_ul[channel] * injection_ul, noise) for channel in channels}
        entry["vented"] = dict(vented)
        return sample_state.components(values)

    def _measure(self, entry, sample):
        m = self.method
        analysis = self._row_method(entry)
        if entry.get("vented"):
            self._truth[self._active]["injections"][-1]["vented"] = dict(entry["vented"])
        responses, channels = {}, []
        scale = m["dilution_factor"] / m["injection_volume"]
        for channel, (areas, used) in entry["areas"].items():
            values = [areas[i] for i in used]
            mean = sum(values) / len(values)
            sd = sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1)) if len(values) > 1 else None
            responses[channel] = mean * scale
            channels.append({"channel": channel, "areas": [round(a, 4) for a in areas], "used": [i + 1 for i in used],
                             "mean_area": ad._round(mean), "sd_area": ad._round(sd),
                             "cv_percent": ad._round(100 * sd / mean) if sd is not None and mean else None})
        if entry["sample_type"] == "standard":
            for key, value in entry["standard"].items():
                if key in responses:
                    self.calibration.add(self._active, key, value, responses[key])
        result = {"tc_mg_l": None, "ic_mg_l": None, "toc_mg_l": None, "npoc_mg_l": None}
        flags = []
        for item in channels:
            channel = item["channel"]
            key = channel if channel != "NPOC" or self.calibration.fit("NPOC") else "TC"
            value, flag = self.calibration.quantify(key, responses[channel])
            limit = _p("toc.ic_range_mg_l" if channel == "IC" else "toc.tc_range_mg_l")
            if value is not None and value * entry["dilution_factor"] > limit:
                flag = "above_range"
            item["concentration_mg_l"] = ad._round(value * entry["dilution_factor"], 5) if value is not None else None
            item["quantitation"] = flag
            if flag != "ok":
                flags.append(f"{channel}: {flag}")
            result[f"{channel.lower()}_mg_l"] = item["concentration_mg_l"]
        if analysis == "TOC" and result["tc_mg_l"] is not None and result["ic_mg_l"] is not None:
            result["toc_mg_l"] = ad._round(result["tc_mg_l"] - result["ic_mg_l"], 5)
        injection_ul = m["injection_volume"]
        return self._head(entry) | {"analysis": analysis, "injection_volume_ul": injection_ul, "auto_dilution": m["dilution_factor"],
                                    "dilution_factor": entry["dilution_factor"], "channels": channels, **result,
                                    "quantitation": flags or ["ok"], "calibration": self.calibration.public()}


# ---------------------------------------------------------------- Extrahera Classic (positive-pressure SPE)

FORMATS = {"24 Positions, Column Rack": ("ABCD", 6), "96 Positions, Plate/Columns": ("ABCDEFGH", 12)}
MEDIA = {
    # name: format, sorbent mass mg, bed liquid hold-up µL, reservoir µL above the bed, retention factor of the sorbent,
    # capacity (mg analyte per mg sorbent) and bed permeability relative to spe.permeability_ul_min_bar
    "96-well plate, polymeric reversed phase 30 mg/well (2 mL wells)": dict(format="96 Positions, Plate/Columns", mg=30.0, holdup_ul=45.0,
                                                                          reservoir_ul=2000.0, factor=3.0, capacity=0.05, permeability=1.0),
    "96-well plate, polymeric reversed phase 10 mg/well (1 mL wells)": dict(format="96 Positions, Plate/Columns", mg=10.0, holdup_ul=15.0,
                                                                          reservoir_ul=1000.0, factor=3.0, capacity=0.05, permeability=1.5),
    "1 mL column, polymeric reversed phase 30 mg": dict(format="24 Positions, Column Rack", mg=30.0, holdup_ul=45.0, reservoir_ul=1000.0,
                                                        factor=3.0, capacity=0.05, permeability=1.0),
    "3 mL column, C18 silica 100 mg": dict(format="24 Positions, Column Rack", mg=100.0, holdup_ul=120.0, reservoir_ul=3000.0, factor=1.0,
                                           capacity=0.02, permeability=0.6),
}
PARAMETERS["spe.media"] = _e({k: dict(v) for k, v in MEDIA.items()}, "mg, µL, 1", "assumption",
                             "sorbent mass and well volume from the media names; hold-up, retention factor, capacity and permeability are "
                             "assumptions", "保留、穿透、容量和流速")
OPERATIONS = ("condition", "equilibrate", "load", "wash", "dry", "elute")
COLLECT_TARGETS = ("waste", "A", "B", "C")


def _well(volume_ul=0.0, mapping=None):
    return Well(max(0.0, volume_ul), 0.0, components=sample_state.components(mapping or {}))


def cut(well, volume_ul):
    """(remaining well, removed well) when ``volume_ul`` of a liquid leaves at its mean composition."""
    if volume_ul <= 0 or well.volume_ul <= 0:
        return well, _well()
    volume_ul = min(volume_ul, well.volume_ul)
    kept, taken = sample_state.split(well.components, volume_ul / well.volume_ul)
    return replace(well, volume_ul=well.volume_ul - volume_ul, components=kept), Well(volume_ul, 0.0, components=taken)


def blend(*wells):
    return Well(sum(w.volume_ul for w in wells), 0.0, components=sample_state.combine(*(w.components for w in wells)))


def solvent_viscosity_mpas(phi):
    water, methanol, _, excess = _p("spe.water_viscosity_mpas")
    return exp((1 - phi) * log(water) + phi * log(methanol)) * (1 + excess * phi * (1 - phi))


class Bed:
    """One sorbent bed: liquid above it (pool), liquid in it (hold-up) and the retained analyte bands."""

    def __init__(self):
        self.pool, self.holdup = _well(), _well()
        self.bands = []  # {"name", "amount" (left in the bed), "x" (bed lengths), "var", "eluted" (cumulative fraction)}

    def contents(self):
        out = {}
        for well in (self.pool, self.holdup):
            for name, item in well.components.items():
                out[name] = out.get(name, 0.0) + item.amount
        for band in self.bands:
            out[band["name"]] = out.get(band["name"], 0.0) + band["amount"]
        return out


class Extrahera(ad.AnalyticalDevice):
    """Pipette solvents and samples onto SPE beds and push them through with positive gas pressure, step by step."""

    key = "biotage_extrahera"
    faults = ("gas_supply_failed",)
    OFFICIAL_IMMEDIATE = ("open_door", "close_door")
    OFFICIAL_START = ("prime_head", "run_cleaning")
    OFFICIAL_COMMANDS = (*OFFICIAL_IMMEDIATE, *OFFICIAL_START)

    def __init__(self, **kwargs):
        self.beds = {}
        super().__init__(**kwargs)
        self._door_open = False
        self._head_primed = False
        self._unprimed_dead_ul = _p("spe.unprimed_dead_ul") if self.official_ops else 0.0
        self._dirty = False

    def official_commands(self):
        return self.OFFICIAL_COMMANDS if self.official_ops else ()

    def official_start_commands(self):
        return self.OFFICIAL_START if self.official_ops else ()

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        return {
            "open_door": {"kind": "official_op", "description": "open the safety enclosure door (allowed when idle or faulted)",
                          "uses_command": False, "arguments": {}},
            "close_door": {"kind": "official_op", "description": "close the safety enclosure door before pressurized SPE operations (allowed when idle or faulted)",
                           "uses_command": False, "arguments": {}},
            "prime_head": {"kind": "start", "description": "prime pipette head liquid lines to eliminate first-step dead-volume loss",
                           "uses_command": True, "arguments": {}},
            "run_cleaning": {"kind": "start", "description": "clean nozzles and fluidic paths to prevent cross-batch carryover contamination",
                             "uses_command": True, "arguments": {}},
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "door_open": self._door_open,
                "head_primed": self._head_primed,
                "unprimed_dead_ul": round(self._unprimed_dead_ul, 3),
                "dirty": self._dirty,
            }
        return view

    def place(self, position, vial):
        if self.official_ops and not self._door_open:
            raise ad.DeviceFault("DoorClosed", f"{self.id} safety enclosure door is closed; open before placing vials",
                                 "call open_door first")
        super().place(position, vial)

    def remove(self, position):
        if self.official_ops and not self._door_open:
            raise ad.DeviceFault("DoorClosed", f"{self.id} safety enclosure door is closed; open before removing vials",
                                 "call open_door first")
        return super().remove(position)

    def execute_official(self, command, arguments, *, method=None, now_s=None):
        if not self.official_ops:
            raise ad.DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        now_s = self._check_time(now_s)
        if arguments:
            unknown = sorted(arguments)[0]
            raise dc.ValidationError(unknown, f"unknown argument {unknown!r}", "use no arguments")
        if self._state == "running":
            raise ad.DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if command == "open_door":
            self._time_s = now_s + _p("spe.door_actuation_s")
            self._door_open = True
            return {"door_open": True}
        if command == "close_door":
            self._time_s = now_s + _p("spe.door_actuation_s")
            self._door_open = False
            return {"door_open": False}
        raise ad.DeviceFault("UnsupportedAction", f"{self.id} has no immediate command {command!r}",
                             f"use one of {', '.join(self.OFFICIAL_IMMEDIATE)}")

    def start_official(self, command, arguments, *, method=None, now_s=None):
        if not self.official_ops:
            raise ad.DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        now_s = self._check_time(now_s)
        if arguments:
            unknown = sorted(arguments)[0]
            raise dc.ValidationError(unknown, f"unknown argument {unknown!r}", "use no arguments")
        if self._state == "running":
            raise ad.DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise ad.DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        if self._door_open:
            raise ad.DeviceFault("DoorOpen", f"{self.id} safety enclosure door is open; close before running {command}",
                                 "call close_door first")
        duration_s = _p("spe.prime_duration_s") if command == "prime_head" else _p("spe.cleaning_duration_s")
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        fault = self._faults.pop(number, None)
        job = {"job_id": job_id, "command": command, "status": "running", "parameters": {},
               "method": deepcopy(method or {}), "started_s": now_s, "expected_finish_s": now_s + duration_s}
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": fault, "kind": command, "duration_s": duration_s, "settled_frac": 0.0,
                               "initial_dead_ul": self._unprimed_dead_ul}
        self._plan = []
        self._active, self._state, self._time_s = job_id, "running", now_s
        return job_id

    def _settle_official_job(self, job, now_s, status, error=None):
        truth = self._truth[job["job_id"]]
        duration = max(truth["duration_s"], 1e-9)
        frac = min(1.0, max(0.0, (now_s - job["started_s"]) / duration))
        delta = max(0.0, frac - truth["settled_frac"])
        if truth["kind"] == "prime_head":
            if frac > 1e-9:
                self._unprimed_dead_ul = max(0.0, truth["initial_dead_ul"] * (1.0 - frac))
            if status == "completed" and frac >= 1.0 - 1e-9:
                self._unprimed_dead_ul = 0.0
                self._head_primed = True
            job["head_primed"] = self._head_primed
            job["unprimed_dead_ul"] = round(self._unprimed_dead_ul, 3)
        elif truth["kind"] == "run_cleaning":
            if delta > 0.0 and self._ledger["carryover"]:
                remaining_frac = max(1e-12, 1.0 - truth["settled_frac"])
                step_share = min(1.0, delta / remaining_frac)
                for name, amt in list(self._ledger["carryover"].items()):
                    moved = amt if frac >= 1.0 - 1e-9 else amt * step_share
                    self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + moved
                    left = amt - moved
                    if left <= 1e-15 or frac >= 1.0 - 1e-9:
                        self._ledger["carryover"].pop(name, None)
                    else:
                        self._ledger["carryover"][name] = left
            if status == "completed" and frac >= 1.0 - 1e-9:
                self._ledger["carryover"] = {}
                self._dirty = False
            job["cleaned"] = not self._dirty
            job["dirty"] = self._dirty
        truth["settled_frac"] = frac
        job.update(status=status, finished_s=now_s)
        if error:
            job["error"] = error
        self._state = "faulted" if status == "failed" else "idle"
        self._active = None
        self._time_s = max(self._time_s, now_s)

    def position_names(self):
        wells = [f"{r}{c}" for r in "ABCDEFGH" for c in range(1, 13)]
        return tuple([f"sample:{w}" for w in wells] + [f"{p}:{w}" for p in "ABC" for w in wells] + [f"S{i}" for i in range(1, 6)])

    def capacity_for(self, position):
        return _p("spe.reservoir_ml") * 1000 if position.startswith("S") and ":" not in position else 5000.0

    def ledger_amounts(self):
        out = super().ledger_amounts()
        for bed in self.beds.values():
            for name, value in bed.contents().items():
                out[name] = out.get(name, 0.0) + value
        return out

    def truth(self):
        out = super().truth()
        out["beds"] = {well: {"contents": bed.contents(), "bands": deepcopy(bed.bands), "holdup_ul": bed.holdup.volume_ul,
                              "pool_ul": bed.pool.volume_ul} for well, bed in self.beds.items()}
        return out

    def media(self):
        return MEDIA[self.method["extraction_media"]]

    def wells(self, rows):
        return [row["position"].split(":")[1] for row in rows]

    # ---------------------------------------------------------- liquid handling time
    def liquid_s(self, volume_ul, count, source="solvent"):
        channels = _p("spe.channels")[self.method["format"]]
        rate = _p("spe.dispense_ml_min")[source] * 1000 / 60  # µL/s
        strokes = max(1, ceil(volume_ul / _p("spe.stroke_ul")))
        return ceil(count / channels) * strokes * (_p("spe.liquid_overhead_s") + 2 * volume_ul / strokes / rate)

    # ---------------------------------------------------------- job
    def start_sequence(self, rows, method, *, now_s=None, command="run_method"):
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise ad.DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise ad.DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        if self.official_ops and self._door_open:
            raise ad.DeviceFault("DoorOpen", f"{self.id} safety enclosure door is open; close before running SPE",
                                 "call close_door first")
        self.method = deepcopy(method)
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        wells = self.wells(rows)
        events, clock, records = [], now_s, []
        for index, step in enumerate(method["steps"]):
            record = {"step": index + 1, "operation": step["operation"], "solvent": step.get("solvent"), "volume_ul": step.get("volume", 0.0),
                      "pressure_bar": step["pressure"], "time_s": step["time"], "repeat": step.get("repeat", 1),
                      "collect": step.get("collect", "waste"), "started_s": clock, "status": "planned",
                      "dispensed_ul": 0.0, "passed_ul": 0.0, "residual_ul": 0.0, "wells_with_residual": [], "overflow_wells": []}
            records.append(record)
            for repeat in range(step.get("repeat", 1)):
                if step["operation"] != "dry":
                    source = "sample" if step["operation"] == "load" else "solvent"
                    clock += self.liquid_s(step["volume"], len(wells), source)
                    events.append({"time_s": clock, "kind": "dispense", "step": index, "repeat": repeat})
                clock += step["time"]
                events.append({"time_s": clock, "kind": "push", "step": index, "repeat": repeat})
            record["expected_finish_s"] = clock
        fault = self._faults.pop(number, None)
        job = {"job_id": job_id, "command": command, "status": "running", "parameters": {"rows": deepcopy(rows)},
               "method": deepcopy(method), "started_s": now_s, "expected_finish_s": clock, "steps": records, "collection": []}
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": fault, "eluted": {}}
        self._plan = events
        self._rows = rows
        if self.official_ops and self.beds:
            for prev_bed in self.beds.values():
                for name, amt in prev_bed.contents().items():
                    self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + amt
        self.beds = {well: Bed() for well in wells}
        self._active, self._state, self._time_s = job_id, "running", now_s
        self.advance_to(now_s)
        return job_id

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        if self._active is not None:
            job = self._jobs[self._active]
            if job["command"] in self.OFFICIAL_START:
                truth = self._truth[job["job_id"]]
                if truth.get("fault") and now_s >= job["started_s"] + truth["duration_s"] * 0.5 - 1e-9:
                    fault_s = job["started_s"] + truth["duration_s"] * 0.5
                    self._settle_official_job(job, fault_s, "failed", error=truth["fault"])
                elif now_s >= job["expected_finish_s"] - 1e-9:
                    self._settle_official_job(job, job["expected_finish_s"], "completed")
                else:
                    self._time_s = max(self._time_s, now_s)
                self._time_s = max(self._time_s, now_s)
                return self.inspect()
            for event in self._plan:
                if event.get("done") or event["time_s"] > now_s + 1e-9:
                    continue
                event["done"] = True
                record = job["steps"][event["step"]]
                record["status"] = "running"
                if event["kind"] == "dispense":
                    self._dispense(job, event, record)
                else:
                    if self._truth[job["job_id"]]["fault"] == "gas_supply_failed":
                        record["status"] = "failed"
                        self._end(job, event["time_s"], "failed", error="gas_supply_failed")
                        break
                    self._push(job, event, record)
                    if event["repeat"] == record["repeat"] - 1:
                        record["status"] = "completed"
                        record["finished_s"] = event["time_s"]
            if self._active is not None and all(e.get("done") for e in self._plan):
                self._end(job, job["expected_finish_s"], "completed")
        self._time_s = max(self._time_s, now_s)
        return self.inspect()

    def _end(self, job, end_s, status, error=None):
        self._lineage_purify(job)
        job.update(status=status, finished_s=end_s)
        if error:
            job["error"] = error
        for record in job["steps"]:
            if record["status"] == "planned":
                record["status"] = "not_run"
            elif record["status"] == "running" and status != "failed":
                record["status"] = "aborted"
        job["collection"] = [{"position": f"{target}:{well}", "vial_id": vial.id, "volume_ul": round(vial.well.volume_ul, 3)}
                             for target in "ABC" for well in self.beds
                             if (vial := self.positions.get(f"{target}:{well}")) is not None]
        self._ledger["flow_path"] = {}
        self._state = "faulted" if status == "failed" else "idle"
        self._active = None
        self._time_s = max(self._time_s, end_s)

    def cancel(self, *, now_s=None):
        """Stop now: dispensed liquid stays on the beds, steps not reached do not run."""
        now_s = self._check_time(now_s)
        if self._active is None:
            raise ad.DeviceFault("NoActiveJob", f"{self.id} has no running job", "nothing to cancel")
        job = self._jobs[self._active]
        self.advance_to(now_s)
        if self._active is not None:
            if job["command"] in self.OFFICIAL_START:
                self._settle_official_job(job, now_s, "cancelled")
            else:
                self._end(job, now_s, "cancelled")
                self._state = "idle"
        return deepcopy(job)

    # ---------------------------------------------------------- liquid handling
    def _dispense(self, job, event, record):
        step = self.method["steps"][event["step"]]
        volume = step["volume"]
        media = self.media()
        dead_ul = 0.0
        if self.official_ops and self._unprimed_dead_ul > 0.0:
            dead_ul = min(volume, self._unprimed_dead_ul)
        carry_in = {}
        if self.official_ops and step["operation"] == "load" and self._ledger["carryover"] and event["repeat"] == 0:
            n_wells = max(1, len(self._rows))
            for name, amt in self._ledger["carryover"].items():
                carry_in[name] = amt / n_wells
            self._ledger["carryover"] = {}
        for row in self._rows:
            well = row["position"].split(":")[1]
            bed = self.beds[well]
            if step["operation"] == "load":
                vial = self.positions[row["position"]]
                before = vial.well
                vial.well, taken = take(vial.well, volume)
                portion = Well(volume, 0.0, components=taken)
                self._lineage_draw(well, vial, before)
            else:
                bottle = self.positions[step["solvent"]]
                before = bottle.well
                bottle.well, taken = take(bottle.well, volume)
                portion = Well(volume, 0.0, components=taken)
                self._lineage_draw(well, bottle, before)
            if dead_ul > 0.0:
                portion, dead_portion = cut(portion, dead_ul)
                book(self._ledger["waste"], dead_portion.components)
                self._lineage_effluent(well, "waste", dead_portion.volume_ul)
            if self.official_ops and step["operation"] == "load":
                carry_frac = _p("spe.carryover_residue_fraction")
                kept_comp = {}
                for name, item in portion.components.items():
                    c_amt = item.amount * carry_frac
                    if c_amt > 0:
                        self._ledger["carryover"][name] = self._ledger["carryover"].get(name, 0.0) + c_amt
                        self._dirty = True
                    kept_comp[name] = replace(item, amount=item.amount - c_amt)
                portion = replace(portion, components=sample_state.components(kept_comp))
            if carry_in:
                portion = blend(portion, Well(0.0, 0.0, components=sample_state.components(carry_in)))
            bed.pool = blend(bed.pool, portion)
            if bed.pool.volume_ul > media["reservoir_ul"] + 1e-9:
                bed.pool, spilled = cut(bed.pool, bed.pool.volume_ul - media["reservoir_ul"])
                book(self._ledger["waste"], spilled.components)
                self._lineage_effluent(well, "waste", spilled.volume_ul)
                record["overflow_wells"] = sorted(set(record["overflow_wells"]) | {well})
            self._ledger["moved_ul"] += volume
        if dead_ul > 0.0:
            self._unprimed_dead_ul = 0.0
            self._head_primed = True
        record["dispensed_ul"] = round(record["dispensed_ul"] + volume - dead_ul, 3)

    def k_spe(self, name, phi, loaded_mg):
        """Retention factor on the sorbent: batch-1 linear solvent strength constants times the sorbent factor, reduced
        when the bed approaches its capacity (Langmuir)."""
        props = ad.SMALL_MOLECULES[name]
        media = self.media()
        k = media["factor"] * 10 ** (props["log_kw"] - props["solvent_strength_s"] * phi)
        return k / (1 + loaded_mg / (media["capacity"] * media["mg"]))

    def _push(self, job, event, record):
        step = self.method["steps"][event["step"]]
        media = self.media()
        pressure, duration = step["pressure"], step["time"]
        target = step.get("collect", "waste")
        passed, residual = [], []
        for row in self._rows:
            well = row["position"].split(":")[1]
            bed = self.beds[well]
            phi_pool = phi_organic(bed.pool.components, bed.pool.volume_ul)
            q = _p("spe.permeability_ul_min_bar") * media["permeability"] * pressure / solvent_viscosity_mpas(phi_pool)
            pushed_ul = min(bed.pool.volume_ul, q * duration / 60)
            bed.pool, pushed = cut(bed.pool, pushed_ul)
            # analytes of the pushed liquid join the bands at the bed inlet
            phi = phi_organic(blend(bed.holdup, pushed).components, bed.holdup.volume_ul + pushed.volume_ul)
            loaded = sum(b["amount"] for b in bed.bands) * 310.35e-6
            for name in list(pushed.components):
                if name in ad.SMALL_MOLECULES:
                    amount = pushed.components[name].amount
                    k = self.k_spe(name, phi, loaded)
                    width = pushed.volume_ul / (media["holdup_ul"] * (1 + k))
                    # the load volume itself carries the band centre to half its width
                    bed.bands.append({"name": name, "amount": amount, "loaded": amount, "x": width / 2, "eluted": 0.0, "new": True,
                                      "var": width ** 2 / 12 + width / 2 / _p("spe.bed_plates")})
                    pushed = replace(pushed, components=sample_state.subtract(pushed.components, sample_state.components({name: amount})))
            # plug flow: the hold-up leaves first, the last hold-up volume of liquid stays in the bed
            queue = blend(bed.holdup, pushed)
            out_ul = max(0.0, queue.volume_ul - media["holdup_ul"])
            first, effluent = _well(), _well()
            if out_ul > 0:
                old = min(out_ul, bed.holdup.volume_ul)
                holdup_left, from_holdup = cut(bed.holdup, old)
                pushed_left, from_pushed = cut(pushed, out_ul - old)
                effluent = blend(from_holdup, from_pushed)
                bed.holdup = blend(holdup_left, pushed_left)
            else:
                bed.holdup = queue
            # bands move with the liquid volume that passed, at the strength of the mixed liquid
            moved = pushed_ul
            eluted = {}
            for band in bed.bands:
                if band["amount"] <= 0:
                    continue
                if band.pop("new", False):
                    dx = 0.0
                else:
                    dx = moved / (media["holdup_ul"] * (1 + self.k_spe(band["name"], phi, loaded)))
                band["x"] += dx
                band["var"] += dx / _p("spe.bed_plates")
                fraction = gaussian_cdf((band["x"] - 1.0) / sqrt(band["var"]))
                share = max(0.0, fraction - band["eluted"])
                leaving = min(band["amount"], band["loaded"] * share)
                band["eluted"] = max(band["eluted"], fraction)
                band["amount"] -= leaving
                eluted[band["name"]] = eluted.get(band["name"], 0.0) + leaving
            if eluted:
                effluent = blend(effluent, Well(0.0, 0.0, components=sample_state.components(eluted)))
                truth = self._truth[job["job_id"]]["eluted"].setdefault(f"step {event['step'] + 1}", {})
                for name, value in eluted.items():
                    truth[name] = truth.get(name, 0.0) + value
            # gas after the liquid has passed dries the bed
            gas_s = duration - (pushed_ul / q * 60 if q > 0 else duration)
            if bed.pool.volume_ul <= 1e-9 and gas_s > 0 and pressure > 0 and bed.holdup.volume_ul > 0:
                phi_bed = phi_organic(bed.holdup.components, bed.holdup.volume_ul)
                rate = _p("spe.dry_rate_per_bar_s") * pressure * (1 + (_p("spe.dry_rate_methanol_factor") - 1) * phi_bed)
                bed.holdup, blown = cut(bed.holdup, bed.holdup.volume_ul * (1 - exp(-rate * gas_s)))
                effluent = blend(effluent, blown)
            self._deliver(target, well, effluent, record)
            passed.append(pushed_ul)
            if bed.pool.volume_ul > 1e-6:
                residual.append((well, bed.pool.volume_ul))
        record["passed_ul"] = round(record["passed_ul"] + sum(passed) / max(1, len(passed)), 3)
        record["residual_ul"] = round(max([v for _, v in residual], default=0.0), 3)
        record["wells_with_residual"] = sorted({w for w, _ in residual})
        self._ledger["flow_path"] = {}

    def _deliver(self, target, well, effluent, record):
        if effluent.volume_ul <= 0 and not effluent.components:
            return
        if target == "waste":
            book(self._ledger["waste"], effluent.components)
            self._lineage_effluent(well, "waste", effluent.volume_ul)
            return
        vial = self.positions[f"{target}:{well}"]
        room = max(0.0, vial.capacity_ul - vial.well.volume_ul)
        if effluent.volume_ul > room + 1e-9:
            effluent, spilled = cut(effluent, room)
            book(self._ledger["waste"], spilled.components)
            self._lineage_effluent(well, "waste", spilled.volume_ul)
            record["overflow_wells"] = sorted(set(record["overflow_wells"]) | {well})
        self._lineage_effluent(well, target, effluent.volume_ul, vial)
        vial.well = deliver(vial.well, effluent.volume_ul, effluent.components)

    # ---------------------------------------------------------- lineage hooks (simulator/lineage.py)
    def _lineage_trace(self, log, well):
        """What reached and left the bed of ``well`` in the running job (kept only while a log is on)."""
        runs = self.__dict__.setdefault("_lineage_runs", {})
        job = runs.setdefault(self._active, {})
        return job.setdefault(well, {"inputs": {}, "waste_ul": 0.0, "collected": {}})

    def _lineage_draw(self, well, vessel, before):
        """A sample vial or solvent bottle gives liquid to the bed of ``well``."""
        log = lineage.active(self)
        if log is None:
            return
        node = self._lineage_vial(log, vessel, before, self._lineage_job()["started_s"])
        vessel.well = lineage.tag(vessel.well, node)
        inputs = self._lineage_trace(log, well)["inputs"]
        inputs[node] = inputs.get(node, 0.0) + before.volume_ul - vessel.well.volume_ul

    def _lineage_effluent(self, well, target, volume_ul, vial=None):
        """Effluent of the bed of ``well`` to waste or into the collection vial (before it arrives there)."""
        log = lineage.active(self)
        if log is None:
            return
        trace = self._lineage_trace(log, well)
        if vial is None:
            trace["waste_ul"] += volume_ul
            return
        if target not in trace["collected"]:
            prior = None
            if vial.well.volume_ul > 0:
                prior = (self._lineage_vial(log, vial, vial.well, self._lineage_job()["started_s"]), vial.well.volume_ul)
            trace["collected"][target] = {"vial": vial, "prior": prior}

    def _lineage_purify(self, job):
        """One purify event per bed when the method ends (completed, failed or cancelled): inputs are the sample and
        solvent volumes the bed received; each collection vial that received effluent is an agent-visible node (with
        what it held before as a further parent and input); effluent and overflow to waste is an evaluator-only
        node; liquid left on the bed (pool and hold-up) is the loss."""
        log = lineage.active(self)
        runs = self.__dict__.get("_lineage_runs", {})
        trace = runs.pop(job["job_id"], None)
        if log is None or not trace:
            return
        params = {"command": job["command"], **job["method"]}
        for well, info in trace.items():
            if not info["inputs"]:
                continue
            drawn = list(info["inputs"].items())
            parents = [node for node, _ in drawn]
            inputs, outputs = list(drawn), []
            for target in sorted(info["collected"]):
                vial, prior = info["collected"][target]["vial"], info["collected"][target]["prior"]
                if prior:
                    inputs.append(prior)
                made = log.new_node(parents + ([prior[0]] if prior else []), label=ad.lineage_label(vial.id))
                outputs.append((made, (vial.id, "A1"), vial.well.volume_ul))
                vial.well = lineage.tag(vial.well, made)
            if info["waste_ul"] > 0:
                outputs.append((log.new_node(parents, visible=False), "waste", info["waste_ul"]))
            log.record("purify", instrument=self.id, time_s=job["started_s"], inputs=inputs, outputs=outputs,
                       params=params | {"position": f"sample:{well}"},
                       loss_ul=sum(volume for _, volume in inputs) - sum(row[2] for row in outputs))
