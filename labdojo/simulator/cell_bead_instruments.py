"""细胞与磁珠作业的设备和仪器调用层。


Tube, optics and sorter operate on the station’s shared sample state.

MIT License

Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang, Xiuying Chen

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

"""

from copy import deepcopy
import json
from math import exp, floor, lgamma, log, sqrt

from labdojo.simulator import cell_bead_common as _common
from labdojo.simulator import cell_bead_official_ops as _official
from labdojo.simulator.liquid_model import rng_for
from labdojo.simulator.cell_bead_common import (
    CellBeadStation, PHASES, STATION_ERRORS, WELL_FIELDS, _bindings, _legacy_module, commands, dc, shared,
)


@_legacy_module
class FlowCytometer(CellBeadStation):
    KEY = "bd_facsariaiii"
    CHEM_ID = "CHEM-168"
    LABEL = "BD FACSAria III analysis with simulated plate loader"
    PORTS = {"plate": ("microplate_96",)}
    POSITIONS = tuple(PORTS)
    FORMATS = PORTS["plate"]
    COMMANDS = commands("record_data", "Record Data for the configured plate worklist.")
    OFFICIAL_OPS_COMMANDS = _official.FLOW_OFFICIAL_COMMANDS
    OFFICIAL_OPS_IMMEDIATE = _official.FLOW_OFFICIAL_IMMEDIATE
    SETTINGS = _common._flow_settings()
    RESULTS = WELL_FIELDS | {
        "rows[].acquired_ul": "liquid delivered during acquisition in µL",
        "rows[].acquisition_s": "duration of the sampled acquisition window in seconds",
        "rows[].threshold_events": "events exceeding FSC-A Threshold",
        "rows[].processed_events": "threshold events retained after electronic aborts",
        "rows[].electronic_abort_count": "threshold events rejected by the electronics capacity",
        "rows[].event_rate_eps": "threshold events per second",
        "rows[].abort_rate_eps": "electronic aborts per second",
        "rows[].abort_fraction": "aborts divided by threshold events, or null if no events",
        "rows[].viable_fraction": "viability-gated events divided by processed events, or null if no events",
        "rows[].marker_positive_fraction": "marker-positive events divided by viable events, or null if none qualify",
        "rows[].event_bins": "compressed acquired events grouped by observed channel values",
        "rows[].event_bins[].events": "number of processed events in this bin",
        "rows[].event_bins[].fsc_a": "raw forward scatter area in ADC channels",
        "rows[].event_bins[].ssc_a": "raw side scatter area in ADC channels",
        "rows[].event_bins[].b530_30_a": "raw B530/30 fluorescence area in ADC channels",
        "rows[].event_bins[].yg582_15_a": "raw YG582/15 fluorescence area in ADC channels",
        "rows[].event_bins[].b530_30_compensated_a": "compensated marker fluorescence area",
        "rows[].event_bins[].yg582_15_compensated_a": "compensated viability fluorescence area",
    }
    MANUAL = {
        "purpose": "Acquire scatter and fluorescence from a synthetic cell population in analysis mode.",
        "principle": "FSC uses a photodiode amplifier. SSC and both fluorescence bands use PMTs. "
                     "Compensation inverts the two-band spillover matrix before fluorescence gating.",
        "operation": "Load the plate, set Acquisition Dashboard and gate settings, call record_data, wait and get_results. "
                     "The protocol layer runs the same command as a blocking step.",
        "preconditions": ["Use the simulated 96-well loader. BD documents HTS for other BD platforms and tube input for "
                          "FACSAria III.", "Supply open wells containing the labelled or unlabelled synthetic cell suspension."],
    }

    def plan(self, verb, args, settings):
        if self.official_ops and verb in self.OFFICIAL_OPS_COMMANDS:
            return self._plan_official_prep(verb, args)
        self._check_official_run_interlocks(verb)
        d = _bindings()
        plates, wells = self.plates(args)
        low, high = d.FLOW_ENDPOINTS
        flow = (low + (high - low) * (settings["flow_rate"] - 1) / 10) / 60
        per_well = min(settings["sample_volume"] / flow, settings["stopping_time"] or float("inf"))
        for name in wells:
            source = d.populated(plates[0].wells.get(name))
            # Compare durations to avoid rounding at the exact fill boundary.
            d.require_liquid((source.volume_ul - source.droplet_ul) / flow, per_well, defer=self._defer_liquid_precheck())
        events = [(per_well * index, well) for index, well in enumerate(wells, 1)]
        return self.plan_events(plates, wells, events) | {"flow": flow, "per_well": per_well}

    def process(self, job, plan, well_id):
        d = _bindings()
        plate = self.container("plate").plate
        source = d.populated(plate.wells.get(well_id))
        remaining, aliquot = d.take(source, plan["per_well"] * plan["flow"])
        plate.wells[well_id] = remaining
        self._lineage_consume(job, plate, well_id, source, aliquot.volume_ul,
                              set_volume_ul=job["parameters"]["settings"]["sample_volume"])
        self.cell.to_waste(plate.id, aliquot)
        duration = aliquot.volume_ul / plan["flow"]
        settings = job["parameters"]["settings"]
        bins = d.flow_bins(aliquot, settings)
        if self.official_ops:
            threshold, processed, bins = _official.flow_apply_official_ops(self, d, aliquot, settings, duration, bins)
        else:
            threshold = sum(row["events"] for row in bins)
            processed = min(threshold, d.floor(d.EVENT_LIMIT * duration))
            cumulative = previous = 0
            for row in bins:
                cumulative += row["events"]
                retained = round(processed * cumulative / threshold)
                row["events"] = retained - previous
                previous = retained
            bins = [row for row in bins if row["events"]]
        viable = sum(row["events"] for row in bins if row["yg582_15_compensated_a"] <= settings["viability_gate"])
        positive = sum(row["events"] for row in bins if row["yg582_15_compensated_a"] <= settings["viability_gate"]
                       and row["b530_30_compensated_a"] >= settings["marker_gate"])
        aborted = threshold - processed
        plan["rows"].append({"well": well_id, "acquired_ul": aliquot.volume_ul, "acquisition_s": duration,
                             "threshold_events": threshold, "processed_events": processed, "electronic_abort_count": aborted,
                             "event_rate_eps": threshold / duration if duration else 0.0,
                             "abort_rate_eps": aborted / duration if duration else 0.0,
                             "abort_fraction": aborted / threshold if threshold else None,
                             "viable_fraction": viable / processed if processed else None,
                             "marker_positive_fraction": positive / viable if viable else None, "event_bins": bins})


def _poisson_count(rng, mean):
    """Sample a frame count by Knuth's product test or Hörmann's PTRS method.

    https://doi.org/10.1016/0167-7152(93)90097-4
    """
    if mean == 0:
        return 0
    if mean < 10:
        threshold = exp(-mean)
        product = rng.random()
        count = 0
        while product > threshold:
            product *= rng.random()
            count += 1
        return count

    # PTRS avoids iterating over the individual objects in a dense frame.
    b = 0.931 + 2.53 * sqrt(mean)
    a = -0.059 + 0.02483 * b
    inverse_alpha = 1.1239 + 1.1328 / (b - 3.4)
    squeeze = 0.9277 - 3.6224 / (b - 2)
    log_mean = log(mean)
    while True:
        u = rng.random() - 0.5
        v = rng.random()
        tail = 0.5 - abs(u)
        if tail == 0:
            continue
        count = floor((2 * a / tail + b) * u + mean + 0.43)
        if count < 0 or (tail < 0.013 and v > tail):
            continue
        if tail >= 0.07 and v <= squeeze:
            return count
        # Compare the rejection draw with the exact Poisson probability in log space.
        if v == 0:
            return count
        log_draw = log(v) + log(inverse_alpha / (a / tail**2 + b))
        log_probability = count * log_mean - mean - lgamma(count + 1)
        if log_draw <= log_probability:
            return count


@_legacy_module
class CellCounter(CellBeadStation):
    KEY = "cedex_hires"
    CHEM_ID = ""
    LABEL = "Roche Cedex HiRes Analyzer with Multi Sampler"
    PORTS = {"multi_sample_tray": ("cedex_multi_sample_tray",)}
    POSITIONS = tuple(PORTS)
    FORMATS = PORTS["multi_sample_tray"]
    COMMANDS = commands("start_multi_run", "Start the Multi Run sequence.")
    OFFICIAL_OPS_COMMANDS = _official.CEDEX_OFFICIAL_COMMANDS
    OFFICIAL_OPS_IMMEDIATE = _official.CEDEX_OFFICIAL_IMMEDIATE
    SETTINGS = _common._counter_settings()
    RESULTS = WELL_FIELDS | {
        "rows[].sampled_ul": "liquid withdrawn from the cup in µL",
        "rows[].status": "ok, fill warning, or density outside the detection range",
        "rows[].imaged_ul": "calibrated volume represented by the images, on the cup sample basis",
        "rows[].images": "segmented image summaries, one record per frame",
        "rows[].images[].objects": "groups of objects of equal area and optical density in the image",
        "rows[].images[].objects[].count": "segmented objects in the group",
        "rows[].images[].objects[].area_px2": "projected area of each object in square pixels",
        "rows[].images[].objects[].stain_od": "optical density of the trypan-blue readout",
        "rows[].total_cells_ml": "post-dilution-corrected total density, or null for an empty cup",
        "rows[].viable_cells_ml": "post-dilution-corrected unstained cell density, or null for an empty cup",
        "rows[].viable_fraction": "unstained objects divided by total objects, or null if no objects",
        "rows[].mean_diameter_um": "mean equivalent circular diameter in µm, or null if no objects",
    }
    MANUAL = {
        "purpose": "Count a synthetic cell population, estimate viability, and measure cell size under the Multi Sampler.",
        "principle": "Trypan blue exclusion classifies cells from optical density. Cell diameter comes from the "
                     "segmented projected area. Fluid remaining in the detector path can appear in the next cup result.",
        "operation": "Load the Multi Sample Tray, set Dilution and Precision, then start_multi_run. "
                     "Wait and get_results, or run the same command through the blocking protocol layer.",
        "preconditions": ["Use up to 20 open filled sample cups. The simulated reagent path is primed.",
                          "Enter the factor of any dilution made before loading. Labels and gates are fixed for this "
                          "synthetic population."],
    }

    def __init__(self, cell, device_id, *, faults=None, optics_profile="legacy", counting_profile="legacy",
                 official_ops=False):
        super().__init__(cell, device_id, faults=faults, official_ops=official_ops)
        if counting_profile not in ("legacy", "poisson_v1"):
            raise ValueError(f"{device_id}: unknown Cedex counting_profile {counting_profile!r}; use legacy or poisson_v1")
        if counting_profile != "legacy":
            self._counting_profile = counting_profile
        if optics_profile == "roche_nominal":
            self._pixel_um = _common.CEDEX_NOMINAL_PIXEL_UM
        elif optics_profile != "legacy":
            raise ValueError(f"{device_id}: unknown Cedex optics_profile {optics_profile!r}; use legacy or roche_nominal")

    def plan(self, verb, args, settings):
        if self.official_ops and verb in self.OFFICIAL_OPS_COMMANDS:
            return self._plan_official_prep(verb, args)
        self._check_official_run_interlocks(verb)
        d = _bindings()
        plates, wells = self.plates(args)
        for name in wells:
            source = d.populated(plates[0].wells.get(name))
            d.require_liquid(source.volume_ul - source.droplet_ul, d.COUNT_FILL_RANGE[0], defer=self._defer_liquid_precheck())
        return self.plan_events(plates, wells, [(index * d.COUNT_TIME, well) for index, well in enumerate(wells, 1)])

    def process(self, job, plan, well_id):
        d = _bindings()
        plate = self.container("multi_sample_tray").plate
        source = d.populated(plate.wells.get(well_id))
        # Cups within the accepted fill tolerance can supply slightly less than nominal.
        sample_ul = min(d.CUP_VOLUME, max(0.0, source.volume_ul - source.droplet_ul))
        remaining, aliquot = d.take(source, sample_ul)
        plate.wells[well_id] = remaining
        self._lineage_consume(job, plate, well_id, source, aliquot.volume_ul)
        line = self.cell.ledger["counter_residual"]
        old = line.get(self.device_id, d.Well(0.0, 0.0))
        measurement = d.combine(aliquot, old) if aliquot.volume_ul else aliquot
        if aliquot.volume_ul:
            waste, line[self.device_id] = d.take(measurement, aliquot.volume_ul * d.CED_EXCHANGE)
            self.cell.to_waste(plate.id, waste)
        settings = job["parameters"]["settings"]
        options = {"pixel_um": getattr(self, "_pixel_um", None)}
        if getattr(self, "_counting_profile", "legacy") == "poisson_v1":
            rng = rng_for(self.cell.seed, (job["job_id"], plate.id, well_id), "cedex_count_poisson_v1")
            options["draw_count"] = lambda mean: _poisson_count(rng, mean)
        row = d.counter_images(well_id, source, aliquot, measurement, settings, **options)
        if self.official_ops:
            row = _official.cedex_apply_official_ops(self, d, row, settings)
        plan["rows"].append(row)


@_legacy_module
class MagneticBeadProcessor(CellBeadStation):
    KEY = "kingfisher_flex"
    CHEM_ID = ""
    LABEL = "Thermo Scientific KingFisher Flex, 96 deep-well head"
    PORTS = {name: ("kf_96_deep_well",) for name in PHASES}
    POSITIONS = PHASES
    FORMATS = PORTS["sample"]
    COMMANDS = commands("start_run", "Start the loaded bind, wash and elute sequence.")
    OFFICIAL_OPS_COMMANDS = _official.KF_OFFICIAL_COMMANDS
    OFFICIAL_OPS_IMMEDIATE = _official.KF_OFFICIAL_IMMEDIATE
    SETTINGS = _common._step_settings(_common)
    RESULTS = WELL_FIELDS | {
        "rows[].eluate_plate": "public labware ID containing the eluate at the named well",
        "rows[].status": "completed well status",
        "rows[].steps_completed": "ordered method steps completed",
    }
    MANUAL = {
        "purpose": "Produce an eluate from a synthetic bead-bound analyte for a downstream detector.",
        "principle": "The magnet head collects bead-associated material and a residual liquid film. Mixing and optional "
                     "heating change synthetic transfer kinetics. Remaining bead-associated material goes to the tip comb.",
        "operation": "Load the sample, wash and elution plates. Set the BindIt mixing and heating fields, call start_run, "
                     "then wait and get_results. The protocol layer accepts the same settings inline. Unload the eluate "
                     "for downstream measurement.",
        "preconditions": ["Use open 96 deep-well plates and the simulated fitted 96 deep-well head and tip comb.",
                          "Load 50 to 1000 µL in every selected sample, wash and elution well. "
                          "Leave headroom in the wash and elution wells for the transferred liquid film.",
                          "Start with fresh wash and elution plates. A bead-free sample can be used as a blank. "
                          "After a failed run, check its stage and replace partially processed plates before a fresh run."],
    }

    def extra_state(self):
        last = None
        current = None
        for job_id in reversed(self.jobs):
            plan = self._hidden[job_id]["plan"]
            if not plan.get("official_prep"):
                cursor = plan["cursor"]
                last = plan["events"][cursor - 1][1] if cursor else None
                if self.active == job_id and cursor < len(plan["events"]):
                    current = plan["events"][cursor][1]
                break
        extra = {"last_completed_step": last}
        if self.official_ops:
            extra["current_step"] = current
        return extra | super().extra_state()

    def plan(self, verb, args, settings):
        if self.official_ops and verb in self.OFFICIAL_OPS_COMMANDS:
            return self._plan_official_prep(verb, args)
        self._check_official_run_interlocks(verb)
        d = _bindings()
        plates, wells = self.plates(args)
        for port, plate in zip(self.PORTS, plates):
            for name in wells:
                well = d.populated(plate.wells.get(name))
                if not d.KF_VOLUME[0] <= well.volume_ul - well.droplet_ul <= d.KF_VOLUME[1]:
                    raise d.StationError("RunSetupIncomplete", f"{port} well {name} is outside the working fill range",
                                       "check the loaded plate and working volume")
                if port != "sample" and (well.amount(d.BEADS) or any(well.amount(bound) for bound in d.PARTICLES[1:])):
                    raise d.StationError("RunSetupIncomplete", f"{port} well {name} needs a fresh plate",
                                       "replace labware from the previous run")
        elapsed = 0
        events = []
        for step in ("bind", "wash", "elute"):
            elapsed += settings[f"{step}_mix_time"]
            events.append((elapsed, step))
        return self.plan_events(plates, wells, events)

    def process(self, job, plan, step):
        d = _bindings()
        plates = {port: self.container(port).plate for port in d.PHASES}
        settings = job["parameters"]["settings"]
        duration = settings[f"{step}_mix_time"]
        speed = d.MIX_SPEEDS[settings[f"{step}_speed"]]
        temperature = _official.kf_official_elute_temperature(self, d, step, settings)
        intrinsic_rate = dict(zip(("bind", "wash", "elute"), d.BEAD_RATES))[step]
        exchange = -d.expm1(-duration * speed * intrinsic_rate * d.BEAD_Q10 ** ((temperature - d.AMBIENT_C) / 10))
        for name in plan["wells"]:
            if step == "bind":
                source, wash = plates["sample"], plates["wash"]
                bound = d.rna_silica(d.BEAD_BINDING.apply(source.wells[name], efficiency=exchange), exchange)
                source.wells[name], wash.wells[name] = _official.kf_official_transport(self, d, bound, wash.wells[name], d.BEAD_FILM)
            elif step == "wash":
                wash, elution = plates["wash"], plates["elution"]
                # The elution buffer as loaded, before the bead film brings wash residue into it, sets release.
                if d.rna.on_silica(wash.wells[name]):
                    plan.setdefault("elute_hold", {})[name] = d.rna.hold_strength(elution.wells[name])
                wash.wells[name], elution.wells[name] = _official.kf_official_transport(
                    self, d, d.rna_silica(wash.wells[name], exchange), elution.wells[name], d.BEAD_FILM * (1 - exchange))
            else:
                elution = plates["elution"]
                released = d.rna_silica(d.BEAD_RELEASE.apply(elution.wells[name], efficiency=exchange), exchange,
                                      buffer_hold=plan.get("elute_hold", {}).get(name))
                elution.wells[name], pellet = d.detach_particles(released)
                self.cell.to_waste(elution.id, pellet)
                plan["rows"].append({"well": name, "eluate_plate": elution.id, "status": "completed",
                                     "steps_completed": ["bind", "wash", "elute"]})

    def on_start(self, job_id, plan):
        """Lineage: the nodes and volumes of the sample, wash and elution wells as loaded (nothing without a log)."""
        super().on_start(job_id, plan)
        if plan.get("official_prep"):
            return
        d = _bindings()
        log = d.lineage.active(self.cell)
        if log is None:
            return
        started = self.jobs[job_id]["started_s"]
        loaded = {}
        for port in d.PHASES:
            plate = self.container(port).plate
            for name in plan["wells"]:
                well = plate.wells[name]
                node = d.lineage.held(log, plate.id, name, well, time_s=started)
                plate.wells[name] = d.lineage.tag(well, node)
                loaded[(port, name)] = (node, well.volume_ul)
        self.__dict__.setdefault("_lineage_loaded", {})[job_id] = loaded

    def finish(self, job_id, elapsed_s, error):
        result = super().finish(job_id, elapsed_s, error)
        if not self._hidden[job_id]["plan"].get("official_prep"):
            self._lineage_purify(job_id)
        return result

    def _lineage_purify(self, job_id):
        """One purify event per well over the steps the run completed. Bind moves the beads and a film of sample
        into the wash well, wash moves them on into the elution well, elute releases the eluate and sends the bead
        pellet to the tip comb. The eluate is the one agent-visible output; the depleted sample (flow-through), the
        wash well, a partly processed elution well and the pellet are evaluator-only nodes. Each output's parents
        are the inputs whose liquid or beads reached it."""
        d = _bindings()
        log = d.lineage.active(self.cell)
        loaded = self.__dict__.get("_lineage_loaded", {}).pop(job_id, None)
        if log is None or loaded is None:
            return
        job, plan = self.jobs[job_id], self._hidden[job_id]["plan"]
        done = plan["cursor"]
        if not done:
            return
        ports = d.PHASES if done > 1 else d.PHASES[:2]
        params = self._lineage_params(job)
        for name in plan["wells"]:
            nodes = [loaded[(port, name)][0] for port in d.PHASES]
            inputs = [loaded[(port, name)] for port in ports]
            outputs = []
            for index, port in enumerate(ports):
                plate = self.container(port).plate
                made = log.new_node(nodes[:index + 1], visible=port == "elution" and done == len(d.PHASES))
                outputs.append((made, (plate.id, name), plate.wells[name].volume_ul))
                plate.wells[name] = d.lineage.tag(plate.wells[name], made)
            if done == len(d.PHASES):
                outputs.append((log.new_node(nodes, visible=False), "waste", 0.0))  # bead pellet, no liquid
            log.record("purify", instrument=self.device_id, time_s=job["started_s"], inputs=inputs, outputs=outputs,
                       params=params, loss_ul=sum(volume for _, volume in inputs) - sum(row[2] for row in outputs))


@_legacy_module
class Nephelometer(CellBeadStation):
    KEY = "nephelostar_plus"
    CHEM_ID = ""
    LABEL = "BMG LABTECH NEPHELOstar Plus"
    PORTS = {"plate": ("microplate_96", "microplate_384")}
    POSITIONS = tuple(PORTS)
    FORMATS = PORTS["plate"]
    COMMANDS = commands("start_measurement", "Run the Plate Mode Kinetic measurement.")
    OFFICIAL_OPS_COMMANDS = _official.NEPH_OFFICIAL_COMMANDS
    OFFICIAL_OPS_IMMEDIATE = _official.NEPH_OFFICIAL_IMMEDIATE
    SETTINGS = _common._nephelometer_settings()
    RESULTS = WELL_FIELDS | {
        "rows[].trace": "forward scatter measurements from all cycles",
        "rows[].trace[].elapsed_s": "seconds since the measurement started",
        "rows[].trace[].scatter_rnu": "raw relative nephelometry units at the selected gain and laser intensity",
        "rows[].trace[].saturated": "the detector clipped on this cycle",
        "rows[].precipitation_onset_s": "first unsaturated cycle above the blank threshold, or null",
    }
    MANUAL = {
        "purpose": "Screen kinetic solubility of a synthetic compound by forward laser scatter in microplates.",
        "principle": "Suspended precipitate raises the forward scatter from the fixed red laser. Gain and intensity scale "
                     "the optical signal. Onset is the first usable acquisition above the set threshold against the blank.",
        "operation": "Load a 96- or 384-well plate, set Gain, Laser Intensity and cycle fields, start_measurement, wait "
                     "and get_results. Use the same command as a blocking protocol step.",
        "preconditions": ["Load an open plate with prepared wells at the concentrations to screen.",
                          "Choose a gain and intensity that avoid detector clipping."],
    }

    def plan(self, verb, args, settings):
        if self.official_ops and verb in self.OFFICIAL_OPS_COMMANDS:
            return self._plan_official_prep(verb, args)
        self._check_official_run_interlocks(verb)
        d = _bindings()
        plates, wells = self.plates(args)
        for name in wells:
            source = d.populated(plates[0].wells.get(name))
            d.require_liquid(source.volume_ul - source.droplet_ul, 0.0, defer=self._defer_liquid_precheck())
        events = [(index * settings["cycle_time"], index) for index in range(1, settings["number_of_cycles"] + 1)]
        return self.plan_events(plates, wells, events)

    def on_start(self, job_id, plan):
        super().on_start(job_id, plan)
        if plan.get("official_prep"):
            return
        d = _bindings()
        plate = self.container("plate").plate
        plan["initial_wells"] = {name: d.populated(plate.wells.get(name)) for name in plan["wells"]}
        plan["kinetics_started_s"] = self.cell.time_s
        plan["rows"] = [{"well": name, "trace": [], "precipitation_onset_s": None} for name in plan["wells"]]

    def update_precipitation(self, plan):
        d = _bindings()
        plate = self.container("plate").plate
        now = d.floor(self.cell.clock.time_s / d.NEPH_GRID) * d.NEPH_GRID
        dt = max(0.0, now - plan["kinetics_started_s"])
        if dt:
            fraction = -d.expm1(-d.PRECIP_RATE * dt)
            for well_id, well in plan["initial_wells"].items():
                updated = d.PRECIPITATION.apply(well, fraction=fraction)
                if updated is not well:
                    plate.wells[well_id] = updated
        return plate

    def process(self, job, plan, cycle):
        d = _bindings()
        plate = self.update_precipitation(plan)
        settings = job["parameters"]["settings"]
        scale = settings["gain"] / 100 * settings["laser_intensity"] / 100
        blank, slope, ceiling = d.NEPH_OPTICS
        elapsed = cycle * settings["cycle_time"]
        for row in plan["rows"]:
            well = d.populated(plate.wells.get(row["well"]))
            precipitate = well.amount(d.PRECIPITATE) / d.MW_MG_NMOL / well.volume_ul if well.volume_ul else 0.0
            noise = d.Random(f"neph-readout:{self.cell.seed}:{job['job_id']}:{row['well']}:{cycle}")
            if self.official_ops:
                scale, blank, ceiling, signal = _official.neph_official_signal(self, d, settings, precipitate, cycle, noise)
            else:
                signal = scale * (blank + slope * precipitate) * d.exp(noise.gauss(0.0, d.NEPH_NOISE_SD_REL))
            saturated = signal >= ceiling
            row["trace"].append({"elapsed_s": elapsed, "scatter_rnu": min(signal, ceiling), "saturated": saturated})
            if row["precipitation_onset_s"] is None and not saturated and signal - blank * scale >= settings["onset_threshold"]:
                row["precipitation_onset_s"] = elapsed

    def finish(self, job_id, elapsed_s, error):
        plan = self._hidden[job_id]["plan"]
        if (error or (self.official_ops and elapsed_s < plan["duration_s"] - 1e-6)) and not plan.get("official_prep"):
            self.update_precipitation(plan)
        return super().finish(job_id, elapsed_s, error)


STATIONS = {cls.KEY: cls for cls in (FlowCytometer, CellCounter, MagneticBeadProcessor, Nephelometer)}
ASSETS = tuple(STATIONS)

# Keep the original loop binding for callers of the old facade.
cls = Nephelometer


def _refresh_parameter_exports(*, reset):
    if reset:
        _common._reset_parameters()

    FlowCytometer.SETTINGS = _common._flow_settings()
    CellCounter.SETTINGS = _common._counter_settings()
    MagneticBeadProcessor.SETTINGS = _common._step_settings(_common)
    Nephelometer.SETTINGS = _common._nephelometer_settings()


PUBLIC_STATE = {
    "state": "idle, running or faulted",
    "tray": "labware information by loaded port",
    "tray.{port}.container_id": "loaded labware ID",
    "tray.{port}.format": "loaded labware format",
    "tray.{port}.label": "label from loading",
    "tray.{port}.sample_mass_mg": "balance mass for weighed carriers, null for these plates",
    "tray.{port}.sealed": "whether the carrier is sealed",
    "last_completed_step": "KingFisher only, last completed step of the latest job, or null",
}

CALL_RESULTS = {
    "device": "station ID",
    "command": "instrument-layer command",
    "time_s": "cell clock in seconds",
    "asset": "instrument catalogue ID",
    "settings": "explicit settings saved by set_parameters",
    "public_state": "state and loaded carriers",
    "active_job": "running job progress, or null",
    "active_job.job_id": "running job ID",
    "active_job.command": "command that started the job",
    "active_job.started_s": "start time in seconds",
    "active_job.expected_finish_s": "planned end in seconds",
    "active_job.elapsed_s": "elapsed time in seconds",
    "jobs": "all job IDs for the station",
    "job_id": "ID of the returned or started job",
    "job": "job record",
    "status": "job status",
    "started_s": "start time in seconds",
    "expected_finish_s": "planned finish in seconds",
    "waited_s": "time advanced by wait in seconds",
    "state": "instrument state after recovery",
}

GENERIC_RETURNS = {
    "set_parameters": ("time_s", "settings"),
    "get_status": ("time_s", "asset", "public_state", "settings", "active_job", "jobs"),
    "get_results": ("job_id", "status", "job"),
    "wait": ("time_s", "waited_s"),
    "cancel": ("time_s", "job_id", "status"),
    "recover": ("time_s", "state"),
}


@_legacy_module
class StationLayer(shared.StationLayer):
    """Instrument-layer access to the same jobs as CellBeadCell.dispatch."""

    def describe(self):
        d = _bindings(__name__)
        errors = {"ValidationError": "invalid argument with a parameter and fix",
                  "DefinedExecutionError": dict(d.STATION_ERRORS), "UndefinedExecutionError": d.dc.UNDEFINED_ERROR,
                  "FrameworkError": dict(d.dc.FRAMEWORK_ERRORS)}
        return {"time_s": self.cell.time_s, "devices": {name: d.manual(station.KEY)
                                                        for name, station in self.cell.stations.items()},
                "errors": errors}

    def manual(self, device):
        d = _bindings(__name__)
        return d.manual(self.cell._station(device).KEY)


@_legacy_module
def manual(asset):
    d = _bindings(__name__)
    cls = d.STATIONS[asset]
    info = d.shared.describe_station(cls)
    commands_ = info["commands"]
    for verb, command in commands_.items():
        command.setdefault("arguments", {})
        if verb in cls.COMMANDS:
            command["uses_settings"] = list(cls.SETTINGS)
        if verb == "set_parameters":
            command["arguments"] = d.deepcopy(info["settings"])
        if verb == "get_results":
            command["arguments"]["job_id"]["required"] = True
        command["returns"] = list(d.GENERIC_RETURNS.get(verb, ("time_s", "job_id", "status",
                                                            "started_s", "expected_finish_s")))
    return info | cls.MANUAL | {
        "ports": {port: list(formats) for port, formats in cls.PORTS.items()},
        "returns": {"instrument": dict(d.CALL_RESULTS),
                    "public_state": {name: text for name, text in d.PUBLIC_STATE.items()
                                     if name != "last_completed_step" or cls is d.MagneticBeadProcessor},
                    "job": dict(d.shared.COMMON_RESULTS), "result": dict(cls.RESULTS)},
        "errors": dict(d.STATION_ERRORS),
    }


@_legacy_module
def manual_text(asset):
    d = _bindings(__name__)
    return d.json.dumps(d.manual(asset), ensure_ascii=False, indent=2)
