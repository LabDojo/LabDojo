"""Compound management device models. See compound_management_devices.py for the MIT license notice."""

from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from math import exp, isfinite, log
from random import Random
import sys

from labdojo.simulator import lineage, sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.compound_management.constants import COMPOUND, P, SOLVENT, SOLVENTS
from labdojo.simulator.compound_management.runtime import (
    PLATE_FORMATS, ROW_NAMES, Labware, StationDevice, StationError, _add, _expm1, _fill, _has_contents, _lineage_tag,
    _set_solvent, _take, _well_rc, powder_mass_mg,
)
from labdojo.simulator.device_commands import ValidationError
from labdojo.simulator.liquid_model import rng_for


def _resolve_fill():
    # 补丁由门面模块持有。门面已加载时，直接读取属性以保留删除后的行为。
    facade_name = "labdojo.simulator.compound_management_devices"
    if facade_name in sys.modules:
        return sys.modules[facade_name]._fill
    return _fill


# ---------------------------------------------------------------- Echo 650 series

class AcousticDispenser(StationDevice):
    key = "acoustic_dispenser"
    label = "Beckman Coulter Echo 650 series acoustic liquid handler"
    ports = ("source", "destination")
    accepts = {"source": ("echo_384pp", "echo_384ldv"), "destination": ("microplate_96", "microplate_384", "microplate_1536")}
    official_cancellable_commands = ("degas_coupling_fluid",)

    def __init__(self, cell, device_id, **kwargs):
        super().__init__(cell, device_id, **kwargs)
        self._transducer_homed = False
        self._coupling_degassed = False
        self._coupling_degas_s = 0.0
        self._survey_valid = False
        self._surveyed_source_id = None

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "transducer_homed": self._transducer_homed,
            "coupling_degassed": self._coupling_degassed,
            "coupling_degas_s": round(self._coupling_degas_s, 3),
            "survey_valid": self._survey_valid,
        }

    def on_labware_changed(self):
        if self.official_ops and self.held.get("source") != self._surveyed_source_id:
            self._survey_valid = False
            self._surveyed_source_id = None

    def _bubble_attenuation(self):
        if not self.official_ops or self._coupling_degassed:
            return 0.0
        req = P("echo.degas_duration_s")
        remaining = max(0.0, 1.0 - self._coupling_degas_s / req)
        return P("echo.undegassed_bubble_attenuation") * remaining

    def _cv_multiplier(self):
        if not self.official_ops or self._coupling_degassed:
            return 1.0
        req = P("echo.degas_duration_s")
        remaining = max(0.0, 1.0 - self._coupling_degas_s / req)
        return 1.0 + (P("echo.undegassed_cv_multiplier") - 1.0) * remaining

    def home_transducer(self):
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} home_transducer requires official_ops=True",
                               "construct AcousticDispenser with official_ops=True")
        self.require_ready()
        self._transducer_homed = True
        return {"transducer_homed": True}

    def degas_coupling_fluid(self, step=None):
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} degas_coupling_fluid requires official_ops=True",
                               "construct AcousticDispenser with official_ops=True")
        self.require_ready()
        step = {} if step is None else dict(step)
        dur = float(step.get("duration_s", P("echo.degas_duration_s")))
        if not isfinite(dur) or dur <= 0:
            raise ValidationError("duration_s", "duration_s must be positive", "give a positive duration_s")
        return self.start_job("degas_coupling_fluid", {"duration_s": dur}, dur)

    @staticmethod
    def draw_theta(seed):
        rng = rng_for(seed, ("acoustic_dispenser", "theta"), "calibration")
        low, high = P("echo.bias")
        cv_low, cv_high = P("echo.cv")
        return {name: {"bias": rng.uniform(low, high), "cv": rng.uniform(cv_low, cv_high)} for name in sorted(P("echo.calibrations"))}

    def _calibration(self, source_plate_type, source):
        calibration = P("echo.calibrations")[source_plate_type]
        if calibration["plate"] != source.format:
            raise ValidationError("source_plate_type", f"{source_plate_type} is a calibration for {calibration['plate']}, "
                                  f"the loaded source plate is {source.format}",
                                  f"use a calibration of {source.format}: " + ", ".join(
                                      name for name, c in sorted(P("echo.calibrations").items()) if c["plate"] == source.format))
        return calibration

    def _fluid(self, well, calibration, rng):
        """Dynamic fluid analysis of one source well: measured volume and, for DMSO calibrations, % DMSO."""
        volume = max(0.0, well.volume_ul * (1 + P("echo.survey_volume_cv") * rng.gauss(0, 1)))
        dmso = None
        if calibration["fluid"] == "dmso" and well.volume_ul > 0:
            fraction = sample_state.amount(well, SOLVENT["dmso"]) / well.volume_ul
            if fraction >= P("echo.dmso_min_fraction"):
                dmso = min(100.0, fraction * 100 + P("echo.survey_dmso_sd_percent") * rng.gauss(0, 1))
        return round(volume, 2), None if dmso is None else round(dmso, 1)

    def survey(self, step):
        self.require_ready()
        if self.official_ops and not self._transducer_homed:
            raise StationError("TransducerNotHomed", f"{self.id} acoustic transducer is not homed",
                               "run home_transducer before survey")
        source = self.labware("source", required="a source plate")
        self._calibration(step["source_plate_type"], source)
        return self.start_job("survey", step, len(source.positions) * P("echo.survey_s_per_well"))

    def transfer(self, step):
        self.require_ready()
        if self.official_ops and not self._transducer_homed:
            raise StationError("TransducerNotHomed", f"{self.id} acoustic transducer is not homed",
                               "run home_transducer before transfer")
        source = self.labware("source", required="a source plate")
        destination = self.labware("destination", required="a destination plate")
        self._calibration(step["source_plate_type"], source)
        if self.official_ops and not self._survey_valid:
            raise StationError("SurveyRequired", f"{self.id} source plate {source.id!r} has not been surveyed",
                               "run survey after loading the source plate")
        for index, row in enumerate(step["pick_list"]):
            if row["source_well"] not in source.positions:
                raise ValidationError(f"pick_list[{index}].source_well", f"{row['source_well']} is not a well of {source.format}",
                                      "name a well of the source plate")
            if row["destination_well"] not in destination.positions:
                raise ValidationError(f"pick_list[{index}].destination_well",
                                      f"{row['destination_well']} is not a well of {destination.format}", "name a well of the destination plate")
        drops = sum(round(row["transfer_volume_nl"] / P("echo.drop_nl")) for row in step["pick_list"])
        duration = len(step["pick_list"]) * P("echo.move_s") + drops / P("echo.drops_per_s")
        return self.start_job("transfer", step, duration)

    def effect(self, job, elapsed_s, status):
        if job["command"] == "degas_coupling_fluid":
            req = P("echo.degas_duration_s")
            self._coupling_degas_s = min(req, self._coupling_degas_s + max(0.0, elapsed_s))
            self._coupling_degassed = self._coupling_degas_s >= req - 1e-6
            att = self._bubble_attenuation()
            return ({"coupling_degassed": self._coupling_degassed,
                     "coupling_degas_s": round(self._coupling_degas_s, 3),
                     "elapsed_s": round(elapsed_s, 3)},
                    {"coupling_degassed": self._coupling_degassed,
                     "bubble_attenuation": round(att, 4)})
        step = job["parameters"]
        source = self.labware("source")
        calibration = P("echo.calibrations")[step["source_plate_type"]]
        rng = self._rng(job, "fluid")
        log = lineage.active(self.cell)
        if job["command"] == "survey":
            rows = []
            for name in source.positions:
                well = source.well(name)
                volume, dmso = self._fluid(well, calibration, rng)
                status_text = "empty" if well.volume_ul <= 0 else (
                    "out_of_range" if calibration["fluid"] == "dmso" and dmso is None else "ok")
                rows.append({"well": name, "volume_ul": volume, "dmso_percent": dmso, "status": status_text})
            if self.official_ops:
                self._survey_valid = True
                self._surveyed_source_id = source.id
            return ({"plate_id": source.id, "source_plate_type": step["source_plate_type"], "wells": rows},
                    {"true_volume_ul": {n: source.well(n).volume_ul for n in source.positions if n in source.wells}})
        destination = self.labware("destination")
        rows, hidden, overflow = [], [], {}
        theta = self.theta[step["source_plate_type"]]
        att = self._bubble_attenuation() if self.official_ops else 0.0
        cv_mult = self._cv_multiplier() if self.official_ops else 1.0
        for index, row in enumerate(step["pick_list"]):
            well = source.well(row["source_well"])
            volume, dmso = self._fluid(well, calibration, rng)
            out = {"source_well": row["source_well"], "destination_well": row["destination_well"],
                   "transfer_volume_nl": row["transfer_volume_nl"], "current_fluid_volume_ul": volume,
                   "fluid_composition_percent_dmso": dmso}
            requested_ul = row["transfer_volume_nl"] / 1000.0
            exception = None
            if well.volume_ul - requested_ul < calibration["min_ul"]:
                exception = "insufficient_volume"
            elif well.volume_ul > calibration["max_ul"]:
                exception = "volume_above_working_range"
            elif calibration["fluid"] == "dmso" and dmso is None:
                exception = "fluid_composition_out_of_range"
            if exception:
                out |= {"actual_volume_nl": 0.0, "status": "exception", "exception": exception}
                hidden.append({"delivered_ul": 0.0})
            else:
                noise = rng_for(self.seed, (self.key, job["job_id"], index), "volume").gauss(0, 1)
                if self.official_ops and (att > 0.0 or cv_mult != 1.0):
                    delivered = max(0.0, requested_ul * (1.0 - att) * (1 + theta["bias"]) * (1 + theta["cv"] * cv_mult * noise))
                else:
                    delivered = max(0.0, requested_ul * (1 + theta["bias"]) * (1 + theta["cv"] * noise))
                prior = destination.well(row["destination_well"]) if log is not None else None
                source.wells[row["source_well"]], portion = _take(well, delivered)
                spilled = _resolve_fill()(self.cell, destination, row["destination_well"], portion)
                if log is not None:
                    self.cell.lineage_transfer(log, self.id, job["started_s"], (source, row["source_well"], well),
                                               (destination, row["destination_well"], prior), portion.volume_ul, spilled,
                                               params={"command": job["command"],
                                                       "source_plate_type": step["source_plate_type"]},
                                               set_volume_ul=requested_ul)
                out |= {"actual_volume_nl": row["transfer_volume_nl"], "status": "transferred", "exception": None}
                hidden.append({"delivered_ul": portion.volume_ul,
                               "delivered_nmol": {key: item.amount for key, item in portion.components.items()
                                                  if not key.startswith("solvent_")}})
                if spilled:
                    hidden[-1]["overflow_ul"] = spilled
                    overflow[row["destination_well"]] = overflow.get(row["destination_well"], 0.0) + spilled
            rows.append(out)
        public = {"source_plate_id": source.id, "destination_plate_id": destination.id,
                  "source_plate_type": step["source_plate_type"], "rows": rows}
        truth_out = {"rows": hidden}
        if self.official_ops:
            truth_out["bubble_attenuation"] = round(att, 4)
            truth_out["cv_multiplier"] = round(cv_mult, 4)
        return public | _overflow_view(destination, overflow), truth_out


def _overflow_view(plate, overflow):
    """Public trace of a spill: the wells that ran over, in plate order (absent when none did, so results of jobs that
    stay within the well capacity are unchanged)."""
    return {"overflow_wells": sorted(overflow, key=plate.positions.index)} if overflow else {}


# ---------------------------------------------------------------- Multidrop Combi

def _log_interpolate(points, volume):
    points = sorted(points)
    if volume <= points[0][0]:
        return points[0][1]
    if volume >= points[-1][0]:
        return points[-1][1]
    for (v0, y0), (v1, y1) in zip(points, points[1:]):
        if v0 <= volume <= v1:
            t = (log(volume) - log(v0)) / (log(v1) - log(v0))
            return y0 + t * (y1 - y0)
    raise AssertionError("unreachable")


class ReagentDispenser(StationDevice):
    key = "reagent_dispenser"
    label = "Thermo Scientific Multidrop Combi reagent dispenser"
    ports = ("plate", "bottle")
    accepts = {"plate": PLATE_FORMATS, "bottle": ("reagent_bottle",)}
    faults = ()
    TIPS = 8
    official_cancellable_commands = ("flush_cassette",)

    def __init__(self, cell, device_id, **kwargs):
        super().__init__(cell, device_id, **kwargs)
        self.primed = None  # (bottle id, cassette) of the filled tubing
        self.line_ul = 0.0
        self.line = Well(0.0, 0.0)  # reagent held in the tubing (part of the sample state)
        self._cassette_clean = True
        self._flush_volume_ul = 0.0

    @staticmethod
    def draw_theta(seed):
        rng = rng_for(seed, ("reagent_dispenser", "theta"), "cassette")
        clog = None
        if rng.random() < P("multidrop.clog_probability"):
            low, high = P("multidrop.clog_fraction")
            clog = {"tip": rng.randrange(1, 9), "fraction": rng.uniform(low, high)}
        b_low, b_high = P("multidrop.bias_scale")
        c_low, c_high = P("multidrop.cv_scale")
        return {"bias_scale": rng.uniform(b_low, b_high), "cv_scale": rng.uniform(c_low, c_high), "clog": clog}

    def _extra_view(self):
        if not self.official_ops:
            return {"primed": self.primed is not None}
        return {
            "primed": self.primed is not None,
            "cassette_primed": self.primed is not None,
            "cassette_clean": self._cassette_clean,
        }

    def empty_cassette(self):
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} empty_cassette requires official_ops=True",
                               "construct ReagentDispenser with official_ops=True")
        self.require_ready()
        if self.line.volume_ul > 0.0:
            film_frac = P("multidrop.empty_wall_film_fraction")
            kept, drained = _take(self.line, self.line.volume_ul * (1.0 - film_frac))
            self.cell.to_waste(drained)
            self.line = kept
            self._cassette_clean = False
        self.primed = None
        return {"cassette_primed": False, "cassette_clean": self._cassette_clean}

    def flush_cassette(self, step=None):
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} flush_cassette requires official_ops=True",
                               "construct ReagentDispenser with official_ops=True")
        self.require_ready()
        step = {} if step is None else dict(step)
        vol = float(step.get("volume_ul", P("multidrop.flush_min_volume_ul")))
        if not isfinite(vol) or vol <= 0:
            raise ValidationError("volume_ul", "volume_ul must be positive", "give a positive flush volume_ul")
        duration = vol / 1000.0 * P("multidrop.flush_s_per_ml")
        return self.start_job("flush_cassette", {"volume_ul": vol}, duration)

    def tip_of(self, plate, well_name):
        row, _ = _well_rc(well_name)
        return row // (plate.rows // self.TIPS) + 1

    def _draw(self, volume_ul):
        """Remove reagent from the bottle into the tubing, at the bottle's mean composition."""
        bottle = self.labware("bottle")
        well = bottle.well("bottle")
        bottle.wells["bottle"], portion = _take(well, volume_ul)
        return portion

    def prime(self, step):
        self.require_ready()
        bottle = self.labware("bottle", required="a reagent bottle")
        cassette = P("multidrop.cassettes")[step["cassette"]]
        need = step["volume_ul"]
        if need < cassette["dead_ul"] and (self.primed != (bottle.id, step["cassette"])):
            raise ValidationError("volume_ul", f"priming an empty {step['cassette']} cassette needs at least its dead volume "
                                  f"{cassette['dead_ul']} µL", f"prime with {cassette['dead_ul']} µL or more")
        return self.start_job("prime", step, need / 1000.0 * P("multidrop.prime_s_per_ml"))

    def dispense(self, step):
        self.require_ready()
        plate = self.labware("plate", required="a plate")
        bottle = self.labware("bottle", required="a reagent bottle")
        if step["plate_type"] != plate.format:
            raise ValidationError("plate_type", f"plate_type {step['plate_type']} does not match the loaded {plate.format}",
                                  f"set plate_type {plate.format}")
        cassette = P("multidrop.cassettes")[step["cassette"]]
        if self.primed != (bottle.id, step["cassette"]):
            raise StationError("CassetteNotPrimed", f"the {step['cassette']} cassette is not primed with {bottle.id}",
                               "run prime first")
        low, high = cassette["range_ul"]
        increment = cassette["increment_ul"]
        if not low <= step["volume_ul"] <= high or abs(step["volume_ul"] / increment - round(step["volume_ul"] / increment)) > 1e-9:
            raise ValidationError("volume_ul", f"volume_ul={step['volume_ul']} is not available on the {step['cassette']} cassette",
                                  f"use {low} to {high} µL in steps of {increment} µL")
        maximum = P("multidrop.plate_max_ul")[plate.format]
        if step["volume_ul"] > maximum:
            raise ValidationError("volume_ul", f"{step['volume_ul']} µL exceeds the {plate.format} maximum of {maximum} µL",
                                  f"use at most {maximum} µL")
        columns = step.get("columns") or list(range(1, plate.columns + 1))
        if any(type(c) is not int or not 1 <= c <= plate.columns for c in columns) or len(set(columns)) != len(columns):
            raise ValidationError("columns", f"columns must be distinct integers from 1 to {plate.columns}",
                                  f"give columns such as [1, 2] or leave columns out for the whole plate")
        step = step | {"columns": sorted(columns)}
        duration = len(columns) * (P("multidrop.column_base_s") + P("multidrop.column_s_per_ul") * step["volume_ul"]) * plate.rows / 16
        return self.start_job("dispense", step, duration)

    def effect(self, job, elapsed_s, status):
        step = job["parameters"]
        if job["command"] == "flush_cassette":
            planned_s = max(1e-9, job["expected_finish_s"] - job["started_s"])
            frac = min(1.0, max(0.0, elapsed_s / planned_s))
            flushed_ul = step["volume_ul"] * frac
            self._flush_volume_ul += flushed_ul
            min_flush = P("multidrop.flush_min_volume_ul")
            self.primed = None
            if self._flush_volume_ul >= min_flush - 1e-6:
                if self.line.volume_ul > 0.0:
                    self.cell.to_waste(self.line)
                    self.line = Well(0.0, 0.0)
                self._cassette_clean = True
            elif self.line.volume_ul > 0.0:
                keep_frac = exp(-3.0 * flushed_ul / min_flush)
                kept, purged = _take(self.line, self.line.volume_ul * (1.0 - keep_frac))
                self.cell.to_waste(purged)
                self.line = kept
                self._cassette_clean = False
            return ({"cassette_primed": False, "cassette_clean": self._cassette_clean,
                     "flushed_volume_ul": round(flushed_ul, 3), "elapsed_s": round(elapsed_s, 3)},
                    {"cassette_clean": self._cassette_clean, "line_ul": self.line.volume_ul,
                     "line_components": sample_state.amounts(self.line)})
        bottle = self.labware("bottle")
        log = lineage.active(self.cell)
        before = (bottle.well("bottle"), self.line) if log is not None else None
        if job["command"] == "prime":
            portion = self._draw(step["volume_ul"])
            prior_primed = self.primed
            flushed = prior_primed != (bottle.id, step["cassette"]) and self.line.volume_ul > 0
            if flushed:
                if self.official_ops and not self._cassette_clean:
                    if prior_primed is not None:
                        carry_frac = P("multidrop.unflushed_carryover_fraction")
                        kept, discarded = _take(self.line, self.line.volume_ul * (1.0 - carry_frac))
                        self.cell.to_waste(discarded)
                        self.line = kept
                else:
                    self.cell.to_waste(self.line)  # a different reagent or cassette: the old line content is flushed
                    self.line = Well(0.0, 0.0)
            dead = P("multidrop.cassettes")[step["cassette"]]["dead_ul"]
            line = _add(self.line, portion)
            line, overflow = _take(line, max(0.0, line.volume_ul - dead))
            self.cell.to_waste(overflow)
            self.line = line
            self.primed = (bottle.id, step["cassette"])
            if self.official_ops:
                self._cassette_clean = False
                self._flush_volume_ul = 0.0
            if log is not None:
                self._lineage_prime(log, job, before, portion.volume_ul, flushed, overflow.volume_ul)
            shortfall_ul = round(max(0.0, step["volume_ul"] - portion.volume_ul), 6)
            return ({"bottle_id": bottle.id, "cassette": step["cassette"], "volume_ul": step["volume_ul"]},
                    {"line_ul": self.line.volume_ul, "drawn_ul": round(portion.volume_ul, 6),
                     "shortfall_ul": shortfall_ul})
        plate = self.labware("plate")
        cassette = P("multidrop.cassettes")[step["cassette"]]
        volume = step["volume_ul"]
        cv = _log_interpolate(cassette["cv"], volume) * self.theta["cv_scale"]
        bias = _log_interpolate(cassette["accuracy"], volume) * self.theta["bias_scale"]
        clog = self.theta.get("clog")
        predispensed = self._push(step["predispense_volume_ul"])
        self.cell.to_waste(predispensed)
        delivered, overflow, fills, short_wells = {}, {}, [], {}
        for column in step["columns"]:
            for r in range(plate.rows):
                name = f"{ROW_NAMES[r]}{column}"
                noise = rng_for(self.seed, (self.key, job["job_id"], name), "volume").gauss(0, 1)
                amount = max(0.0, volume * (1 + bias) * (1 + cv * noise))
                if clog and self.tip_of(plate, name) == clog["tip"]:
                    amount *= clog["fraction"]
                portion = self._push(amount)
                prior = plate.well(name) if log is not None else None
                spilled = _resolve_fill()(self.cell, plate, name, portion)
                delivered[name] = portion.volume_ul
                if amount - portion.volume_ul > 1e-6:
                    short_wells[name] = round(amount - portion.volume_ul, 6)
                if spilled:
                    overflow[name] = spilled
                if log is not None and portion.volume_ul > 0.0:
                    fills.append((name, prior, portion.volume_ul, spilled))
        if log is not None:
            self._lineage_dispense(log, job, before, fills, predispensed.volume_ul)
        public = {"plate_id": plate.id, "plate_type": plate.format, "cassette": step["cassette"], "volume_ul": volume,
                  "columns": step["columns"], "predispense_ul": step["predispense_volume_ul"],
                  "reagent_used_ul": round(sum(delivered.values()) + predispensed.volume_ul, 3)}
        hidden = {"delivered_ul": delivered, "bias": bias, "cv": cv, "clog": deepcopy(clog),
                  "predispensed_ul": round(predispensed.volume_ul, 6)}
        if short_wells or step["predispense_volume_ul"] - predispensed.volume_ul > 1e-6:
            hidden["short_dispense_wells"] = short_wells
            hidden["shortfall_ul"] = round(
                max(0.0, step["predispense_volume_ul"] - predispensed.volume_ul) + sum(short_wells.values()), 6
            )
        if overflow:
            hidden["overflow_ul"] = overflow
        return public | _overflow_view(plate, overflow), hidden

    # -- lineage (simulator/lineage.py). The tubing is the instrument's own hold-up: an evaluator-only station
    # node at (device id, "line"), rewritten by each prime. A dispense pushes as much out of the line as the bottle
    # refills it, so the line volume stays and every well is a child of the bottle.
    def _lineage_line(self, log, well, time_s):
        """The node held in the line; contents from before the log become an evaluator-only station origin."""
        if log.owns(well.sample_id):
            return well.sample_id
        sample_id = log.new_node(origin="station", visible=False)
        log.record("origin", instrument=self.id, time_s=time_s, outputs=[(sample_id, (self.id, "line"), well.volume_ul)])
        return sample_id

    def _lineage_prime(self, log, job, before, drawn_ul, flushed, overflow_ul):
        """Prime: a flushed line content goes to waste (consume); the bottle draw, with the reagent the line already
        held, becomes the new line content (its actual volume after the prime); what the dead volume cannot hold
        runs to waste (the loss)."""
        before_bottle, before_line = before
        time_s, cell = job["started_s"], self.cell
        bottle = self.labware("bottle")
        if flushed:
            cell.lineage_waste(log, self.id, time_s, self._lineage_line(log, before_line, time_s), before_line.volume_ul)
        inputs = []
        source = None
        if drawn_ul > 0.0:
            source = cell.lineage_sample(log, bottle, "bottle", before_bottle, time_s)
            inputs.append((source, drawn_ul))
        if not flushed and before_line.volume_ul > 0:
            inputs.insert(0, (self._lineage_line(log, before_line, time_s), before_line.volume_ul))
        if inputs:
            made = log.new_node(origin="station", visible=False)
            log.record("transfer", instrument=self.id, time_s=time_s, inputs=inputs,
                       outputs=[(made, (self.id, "line"), self.line.volume_ul)],
                       params={"command": job["command"], **{key: value for key, value in job["parameters"].items()
                                                             if key != "volume_ul"}},
                       set_volume_ul=job["parameters"]["volume_ul"], loss_ul=overflow_ul)
            if source is not None:
                _lineage_tag(bottle, "bottle", source)
            self.line = lineage.tag(self.line, made)

    def _lineage_dispense(self, log, job, before, fills, predispensed_ul=None):
        """Dispense: the pre-dispense goes to waste (consume of the bottle), then each well receives its portion (a
        child of the bottle, or a merge with what the well held); an overflow of the well is the loss."""
        before_bottle, _ = before
        time_s, cell, step = job["started_s"], self.cell, job["parameters"]
        bottle = self.labware("bottle")
        params = {"command": job["command"], **{key: value for key, value in step.items() if key != "volume_ul"}}
        waste_ul = step["predispense_volume_ul"] if predispensed_ul is None else predispensed_ul
        if waste_ul > 0 or fills:
            reagent = cell.lineage_sample(log, bottle, "bottle", before_bottle, time_s)
            _lineage_tag(bottle, "bottle", reagent)
            if waste_ul > 0:
                cell.lineage_waste(log, self.id, time_s, reagent, waste_ul)
        plate = self.labware("plate")
        for name, prior, volume_ul, spilled in fills:
            cell.lineage_transfer(log, self.id, time_s, (bottle, "bottle", before_bottle), (plate, name, prior),
                                  volume_ul, spilled, params=params, set_volume_ul=step["volume_ul"])

    def _push(self, volume_ul):
        """Liquid leaves the tip while the same volume enters the tubing from the bottle (the line stays full)."""
        self.line = _add(self.line, self._draw(volume_ul))
        self.line, out = _take(self.line, volume_ul)
        return out


# ---------------------------------------------------------------- Quantos Q2 + XPE206DR

QUANTOS_HEAD_INFO_FIELDS = frozenset(("head_id", "head_type", "substance", "lot_id", "dose_limit", "remaining_doses"))


class QuantosDosingHead(Labware):
    """A simulated dosing head with an explicit chip record independent of its contents."""

    def __init__(self, labware_id, wells, *, head_info, **kwargs):
        super().__init__(labware_id, "dosing_head", wells, **kwargs)
        if not isinstance(head_info, dict) or set(head_info) - QUANTOS_HEAD_INFO_FIELDS:
            raise ValueError(f"{labware_id}: invalid Quantos head_info fields")
        for field, value in head_info.items():
            if field in ("dose_limit", "remaining_doses"):
                if type(value) is not int or not 0 <= value <= 999:
                    raise ValueError(f"{labware_id}: {field} must be an integer from 0 to 999")
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f"{labware_id}: {field} must be a non-empty string")
        if head_info.get("remaining_doses", 0) > head_info.get("dose_limit", 999):
            raise ValueError(f"{labware_id}: remaining_doses cannot exceed dose_limit")
        self.head_info = dict(head_info)


class PowderDosingStation(StationDevice):
    key = "powder_dosing_station"
    label = "METTLER TOLEDO Quantos Q2 + XPE206DR automated powder dosing"
    ports = ("autosampler", "dosing_head")
    accepts = {"autosampler": ("dosing_vial_rack",), "dosing_head": ("dosing_head",)}
    access = "draft_shield"

    def __init__(self, cell, device_id, *, head_info_fields=(), **kwargs):
        super().__init__(cell, device_id, **kwargs)
        if (not isinstance(head_info_fields, (list, tuple))
                or any(not isinstance(field, str) or field not in QUANTOS_HEAD_INFO_FIELDS for field in head_info_fields)
                or len(set(head_info_fields)) != len(head_info_fields)):
            raise ValueError(f"{device_id}: head_info_fields must contain distinct supported Quantos fields")
        self._head_info_fields = tuple(head_info_fields)
        self._next_dose_cycle = 0
        self.head_record = {}  # dosing head id -> nominal remaining mg on its chip
        self._balance_zeroed = False
        self._zero_generation = 0
        self._zero_offset_mg = self._draw_zero_offset() if self.official_ops else 0.0

    def _draw_zero_offset(self):
        low, high = P("quantos.unzeroed_offset_mg")
        return rng_for(self.seed, ("powder_dosing_station", "official_ops", self._zero_generation),
                       "zero_offset").uniform(low, high)

    def on_labware_changed(self):
        if self.official_ops:
            self._balance_zeroed = False
            self._zero_generation += 1
            self._zero_offset_mg = self._draw_zero_offset()

    @staticmethod
    def draw_theta(seed):
        low, high = P("quantos.static_bias_mg")
        return {"static_bias_mg": rng_for(seed, ("powder_dosing_station", "theta"), "static").uniform(low, high)}

    def _balance_display(self):
        """Apparent Quantos/XPE balance readout derived strictly from public state."""
        if self.state in ("running", "faulted"):
            return {"display_weight_mg": None, "stable": False}
        digest = sha256(
            f"{self.id}:quantos_balance_display:{self._zero_generation}:{round(self.cell.time_s, 6)}:"
            f"{int(self.access_open)}:{int(self._balance_zeroed)}".encode()
        ).digest()
        rng = Random(int.from_bytes(digest[:8], "big"))
        step = P("quantos.readability_mg")
        low, high = P("quantos.unzeroed_offset_mg")
        nominal_unzeroed = 0.5 * (low + high)
        base = 0.0 if self._balance_zeroed else nominal_unzeroed + 0.003 * (self.cell.time_s / 60.0)
        if self.access_open:
            raw = base + rng.gauss(0.0, 0.05)
            stable = False
        else:
            raw = base + rng.gauss(0.0, 0.005)
            stable = True
        display = round(round(raw / step) * step, 8) + 0.0
        return {"display_weight_mg": display, "stable": stable}

    def _extra_view(self):
        head = self.held["dosing_head"]
        view = {"head_remaining_mg": None if head is None else round(self.head_record.get(head, 0.0), 2)}
        if self._head_info_fields:
            chip = getattr(self.labware("dosing_head"), "head_info", {})
            view["dosing_head_info"] = {field: chip[field] for field in self._head_info_fields if field in chip} or None
        if self.official_ops:
            view["balance_zeroed"] = self._balance_zeroed
            view.update(self._balance_display())
        return view

    def set_access(self, is_open):
        """Open or close the draft shield while no dose is running."""
        if self.state == "running":
            raise StationError("AccessLocked", f"the draft shield of {self.id} is locked during dosing",
                               "wait for the dose to end")
        self.access_open = is_open
        if is_open:
            self.on_labware_changed()

    def zero_balance(self):
        """Zero and tare the analytical balance while idle with the draft shield closed."""
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} zero_balance requires official_ops=True",
                               "construct PowderDosingStation with official_ops=True")
        self.require_ready()
        self._balance_zeroed = True
        self._zero_offset_mg = 0.0
        return {"state": self.state, "draft_shield_open": self.access_open, "balance_zeroed": True}

    def load_head(self, head):
        if head.id not in self.head_record:
            self.head_record[head.id] = powder_mass_mg(head.well("head"))

    def dose(self, step):
        self.require_ready()
        rack = self.labware("autosampler", required="a vial rack")
        head = self.labware("dosing_head", required="a dosing head")
        for index, position in enumerate(step["positions"]):
            if position not in rack.positions:
                raise ValidationError(f"positions[{index}]", f"{position} is not an autosampler position", "use positions 1 to 30")
        cycles = len(step["positions"])
        remaining = getattr(head, "head_info", {}).get("remaining_doses")
        if remaining is not None and cycles > remaining:
            raise StationError("CommandRejected", "Not enough dosing cycles remain on the mounted head.",
                               "request fewer positions or replace the head")
        job_id = self.start_job("dose", step, cycles * self._dose_cycle_s(step))
        self._next_dose_cycle = 0
        if remaining is not None:
            self.start_dose_cycle()
        return job_id

    @staticmethod
    def _dose_cycle_s(step):
        return P("quantos.dose_base_s") + P("quantos.dose_rate_s_per_mg") * step["target_quantity"]

    def event_times(self):
        if self._active is None:
            return ()
        step = self._jobs[self._active]["parameters"]
        if not 0 < self._next_dose_cycle < len(step["positions"]):
            return ()
        return (self._jobs[self._active]["started_s"] + self._next_dose_cycle * self._dose_cycle_s(step),)

    def start_dose_cycle(self):
        # The cell dispatches each in-job boundary once. The first cycle starts with the job.
        self.labware("dosing_head").head_info["remaining_doses"] -= 1
        self._next_dose_cycle += 1

    def effect(self, job, elapsed_s, status):
        step = job["parameters"]
        rack, head = self.labware("autosampler"), self.labware("dosing_head")
        target, tolerance = step["target_quantity"], step["tolerance"] / 100.0
        low, high = (target * (1 - tolerance), target * (1 + tolerance)) if step["tolerance_mode"] == "+/-" else (target, target * (1 + tolerance))
        rh = self.cell.relative_humidity
        log = lineage.active(self.cell)
        zero_offset = self._zero_offset_mg if (self.official_ops and not self._balance_zeroed) else 0.0
        extra_drift = P("quantos.unzeroed_drift_mg_min") if zero_offset > 0.0 else 0.0
        rows, hidden = [], []
        for position in step["positions"]:
            rng = rng_for(self.seed, (self.key, job["job_id"], position), "dose")
            source = head.well("head")
            available = powder_mass_mg(source)
            z = rng.gauss(0, 1)
            error = P("quantos.dose_sd_mg") * (abs(z) if step["tolerance_mode"] == "0/+" else z)
            # Electrostatics: a plastic container adds a force read as mass (sign per vial); the ionizer reduces it.
            charge = 0.0
            if rack.material == "plastic":
                charge = self.theta["static_bias_mg"] * (1 if rng.random() < 0.5 else -1)
                charge *= P("quantos.static_ionizer_factor") if step["antistatic"] else 1.0
            duration = self._dose_cycle_s(step)
            capacity = self.cell.clock.hygroscopicity.get(COMPOUND, P("component.hygroscopic_capacity_default")) if available else 0.0
            # The reading at stop is target + error; it holds powder, water taken up while dosing, charge, and any unzeroed tare offset.
            reading = target + error
            uptake_fraction = capacity * rh * -_expm1(-duration / P("hydration.powder_tau_s"))
            dry = max(0.0, (reading - charge - zero_offset) / (1 + uptake_fraction))
            status_text = "within_tolerance"
            if dry > available:
                dry, status_text = available, "head_empty"
            water = dry * uptake_fraction
            reading = dry + water + charge + zero_offset + extra_drift * (duration / 60.0)
            if status_text != "head_empty" and not low - 1e-12 <= reading <= high + 1e-12:
                status_text = "out_of_tolerance"
            fraction = dry / available if available else 0.0
            kept, taken = sample_state.split(source.components, min(1.0, fraction))
            head.wells["head"] = replace(source, components=kept)
            vial = rack.well(position)
            prior = vial if log is not None else None
            vial = replace(vial, components=sample_state.combine(vial.components, taken))
            if water > 0:
                vial = _set_solvent(vial, "water", sample_state.amount(vial, SOLVENT["water"]) + water)
                self.cell.clock.ledger["absorbed_water_ul"] += water
            rack.wells[position] = vial
            if log is not None:
                self._lineage_dose(log, job, head, source, rack, position, prior)
            window = P("quantos.drift_window_s")
            drift = (dry * capacity * rh * exp(-duration / P("hydration.powder_tau_s")) / P("hydration.powder_tau_s")
                     - charge * exp(-window / P("quantos.static_tau_s")) / P("quantos.static_tau_s")) * 60.0
            drift += extra_drift + P("quantos.drift_noise_mg_min") * rng.gauss(0, 1)
            readability = P("quantos.readability_mg")
            shown = round(round(reading / readability) * readability, 2)
            self.head_record[head.id] = self.head_record.get(head.id, available) - shown
            rows.append({"position": position, "target_quantity_mg": target, "dosed_quantity_mg": shown,
                         "tolerance_mg": [round(low, 4), round(high, 4)], "within_tolerance": status_text == "within_tolerance",
                         "status": status_text, "drift_mg_per_min": round(drift, 3), "dosing_time_s": duration})
            hidden_row = {"position": position, "powder_mg": dry, "water_mg": water, "static_mg": charge}
            if self.official_ops:
                hidden_row["zero_offset_mg"] = round(zero_offset, 4)
            hidden.append(hidden_row)
        out = {"dosing_head_id": head.id, "positions": rows,
               "head_remaining_mg": round(self.head_record[head.id], 2)}
        if self.official_ops:
            out["balance_zeroed"] = self._balance_zeroed
        return (out, {"positions": hidden})

    def _lineage_dose(self, log, job, head, before_head, rack, position, prior):
        """One vial dosed: a child of the dosing head (a merge with what the vial held). Water the powder takes up
        while dosing comes from the air, an input from a station node the agent does not see."""
        after = rack.well(position)
        if after == prior:
            return
        time_s, cell = job["started_s"], self.cell
        head_sample = cell.lineage_sample(log, head, "head", before_head, time_s)
        inputs, parents = [(head_sample, before_head.volume_ul - head.well("head").volume_ul)], [head_sample]
        op = "transfer"
        if _has_contents(prior):
            sample = cell.lineage_sample(log, rack, position, prior, time_s)
            inputs.insert(0, (sample, prior.volume_ul))
            parents.insert(0, sample)
            op = "merge"
        gained = after.volume_ul - sum(volume for _, volume in inputs)
        if gained > 0:
            air = log.new_node(origin="station", visible=False)
            log.record("origin", instrument=self.id, time_s=time_s, outputs=[(air, (self.id, "humidity"), gained)])
            inputs.append((air, gained))
        made = log.new_node(parents)
        log.record(op, instrument=self.id, time_s=time_s, inputs=inputs,
                   outputs=[(made, (rack.id, position), after.volume_ul)],
                   params={"command": job["command"], **job["parameters"]},
                   loss_ul=sum(volume for _, volume in inputs) - after.volume_ul)
        _lineage_tag(head, "head", head_sample)
        _lineage_tag(rack, position, made)


# ---------------------------------------------------------------- IntelliXcap S1

MODES = ("hold_cap", "release_cap", "decap_only", "cap_only", "delayed_release")


def cycle_direction(mode, holding, last):
    """Direction of the next cycle in an operation mode (IntelliXcap S1 user manual p. 18)."""
    if mode in ("decap_only", "delayed_release"):
        return "decap"
    if mode == "cap_only":
        return "recap"
    if mode == "hold_cap":
        return "recap" if holding else "decap"
    return "recap" if last == "decap" else "decap"


class TubeDecapper(StationDevice):
    key = "tube_decapper"
    label = "Azenta IntelliXcap S1 46-0001 tube decapper and recapper"
    ports = ("tube",)
    accepts = {"tube": ("screw_cap_tube",)}
    faults = ("cross_thread",)

    def __init__(self, cell, device_id, **kwargs):
        super().__init__(cell, device_id, **kwargs)
        self.holding_cap = None  # tube id whose cap the gripper holds
        self.last = None
        self._torque_calibrated = False
        self._caps_checked = False
        self._torque_drift_ncm = self._draw_torque_drift() if self.official_ops else 0.0
        self._uncalibrated_decapped = set()

    def _draw_torque_drift(self):
        low, high = P("intellixcap.uncalibrated_torque_drift_ncm")
        return rng_for(self.seed, ("tube_decapper", "official_ops"), "torque_drift").uniform(low, high)

    def on_labware_changed(self):
        if self.official_ops:
            self._caps_checked = False

    def _extra_view(self):
        view = {"holding_cap": self.holding_cap is not None}
        if self.official_ops:
            view["torque_calibrated"] = self._torque_calibrated
            view["caps_checked"] = self._caps_checked
        return view

    def check_load(self, port, labware):
        super().check_load(port, labware)
        low, high = P("intellixcap.cap_diameter_range_mm")
        if not low <= labware.cap_diameter_mm <= high:
            raise ValidationError("labware_id", f"cap diameter {labware.cap_diameter_mm} mm of {labware.id} is outside {low} to {high} mm",
                                  "use a tube with a compatible cap")

    def calibrate_torque(self, step=None):
        """Calibrate the cap driver torque to factory specification before decapping or recapping."""
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} calibrate_torque requires official_ops=True",
                               "construct TubeDecapper with official_ops=True")
        self.require_ready()
        if self.holding_cap is not None:
            raise StationError("CommandRejected", "cannot calibrate torque while the gripper holds a cap", "recap first")
        duration = P("intellixcap.torque_calibrate_s")
        return self.start_job("calibrate_torque", dict(step or {}), duration,
                              truth={"programmed_cycle_s": duration,
                                     "prior_torque_drift_ncm": round(self._torque_drift_ncm, 4)})

    def verify_cap_presence(self):
        """Inspect the loaded screw-cap tube to verify cap presence and closure state."""
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} verify_cap_presence requires official_ops=True",
                               "construct TubeDecapper with official_ops=True")
        self.require_ready()
        tube = self.labware("tube", required="a screw-cap tube")
        self._caps_checked = True
        return {"tube_id": tube.id, "cap_present": tube.closure in ("capped", "loose"),
                "closure": tube.closure, "holding_cap": self.holding_cap is not None, "caps_checked": True}

    def cycle(self, step):
        self.require_ready()
        tube = self.labware("tube", required="a screw-cap tube")
        direction = cycle_direction(step["operation_mode"], self.holding_cap is not None, self.last)
        if direction == "decap" and tube.closure == "open":
            raise StationError("CarrierMissing", f"{tube.id} has no cap to remove", "load a capped tube or choose a recap mode")
        if direction == "recap" and tube.closure == "open" and self.holding_cap != tube.id:
            raise StationError("CarrierMissing", f"no cap for {tube.id}: the gripper holds none and none rests on the tube",
                               "place the cap loosely on the tube (Cap Only) or use Hold Cap")
        if direction == "decap" and self.holding_cap is not None:
            raise StationError("CommandRejected", "the gripper still holds a cap", "recap first")
        decap_s, recap_s = P("intellixcap.cycle_times_s")[step["cycle_time_setting"]]
        duration = decap_s if direction == "decap" else recap_s
        if direction == "decap" and step["operation_mode"] == "delayed_release":
            duration += P("intellixcap.release_delay_s")
        return self.start_job("cycle", step | {"direction": direction}, duration, truth={"programmed_cycle_s": duration})

    def effect(self, job, elapsed_s, status):
        if job["command"] == "calibrate_torque":
            self._torque_calibrated = True
            self._torque_drift_ncm = 0.0
            return ({"torque_calibrated": True, "cycle_s": round(elapsed_s, 3)},
                    {"factory_torque_ncm": P("intellixcap.factory_torque_ncm"), "torque_drift_ncm": 0.0})
        step = job["parameters"]
        tube = self.labware("tube")
        hidden = {}
        if step["direction"] == "decap":
            tube.closure = "loose" if step["operation_mode"] == "release_cap" else "open"
            tube.seal = "none"
            if step["operation_mode"] == "hold_cap":
                self.holding_cap = tube.id
            if self.official_ops:
                if not self._torque_calibrated:
                    self._uncalibrated_decapped.add(tube.id)
                hidden["torque_calibrated"] = self._torque_calibrated
                hidden["torque_drift_ncm"] = round(self._torque_drift_ncm, 4)
                hidden["thread_stressed"] = tube.id in self._uncalibrated_decapped
        else:
            tube.closure = "capped"
            fault_leaky = self._truth[job["job_id"]]["fault"] == "cross_thread"
            uncal_leaky = self.official_ops and ((not self._torque_calibrated) or (tube.id in self._uncalibrated_decapped))
            tube.seal = "leaky" if (fault_leaky or uncal_leaky) else "none"
            hidden["seal"] = tube.seal
            if self.official_ops:
                factory = P("intellixcap.factory_torque_ncm")
                hidden["torque_calibrated"] = self._torque_calibrated
                hidden["torque_drift_ncm"] = round(self._torque_drift_ncm, 4)
                hidden["applied_torque_ncm"] = round(max(0.5, factory - self._torque_drift_ncm), 4)
            self.holding_cap = None
        if self.official_ops:
            self._caps_checked = False
        self.last = step["direction"]
        out = {"tube_id": tube.id, "direction": step["direction"], "operation_mode": step["operation_mode"],
               "cycle_time_setting": step["cycle_time_setting"], "cycle_s": self._truth[job["job_id"]]["programmed_cycle_s"],
               "holding_cap": self.holding_cap is not None, "closure": tube.closure}
        if self.official_ops:
            out["torque_calibrated"] = self._torque_calibrated
            out["caps_checked"] = self._caps_checked
        return (out, hidden)


# ---------------------------------------------------------------- miVac 2 Duo

class VacuumConcentrator(StationDevice):
    key = "vacuum_concentrator"
    label = "Genevac miVac 2 Duo centrifugal vacuum concentrator"
    ports = tuple(str(i) for i in range(1, 7))
    accepts = {"*": ("microplate_96", "microplate_384", "echo_384pp", "echo_384ldv")}
    access = "lid"
    cancellable = True

    def __init__(self, cell, device_id, **kwargs):
        super().__init__(cell, device_id, **kwargs)
        self.access_open = True
        self._cold_trap_temp_c = float(self.cell.temperature_c)
        self._cold_trap_ready = False
        self._chamber_pressure_pa = P("mivac.atmospheric_pressure_pa")
        self._chamber_vented = True

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "cold_trap_temp_c": round(self._cold_trap_temp_c, 2),
            "cold_trap_ready": self._cold_trap_ready,
            "chamber_vented": self._chamber_vented,
            "chamber_pressure_kpa": round(self._chamber_pressure_pa / 1000.0, 3),
        }

    def check_load(self, port, labware):
        super().check_load(port, labware)
        if labware.seal != "none":
            raise ValidationError("labware_id", f"{labware.id} is sealed", "remove the seal before concentrating")

    def open_lid(self):
        self.set_access(True)
        return {"lid_open": self.access_open}

    def close_lid(self):
        self.set_access(False)
        return {"lid_open": self.access_open}

    def set_access(self, is_open):
        if self.state == "running":
            raise StationError("AccessLocked", f"the lid of {self.id} is locked during a run", "wait for the run to end or cancel it")
        if is_open and self.official_ops and not self._chamber_vented:
            raise StationError("AccessLocked",
                               f"the chamber of {self.id} is under vacuum ({self._chamber_pressure_pa / 1000.0:.2f} kPa); vent before opening",
                               "call vent_chamber first")
        self.access_open = is_open

    def _cold_trap_deficit(self):
        if not self.official_ops:
            return 0.0
        ready_c = P("mivac.cold_trap_ready_c")
        if self._cold_trap_temp_c <= ready_c + 1e-6:
            return 0.0
        span = max(1.0, float(self.cell.temperature_c) - ready_c)
        return min(1.0, (self._cold_trap_temp_c - ready_c) / span)

    def _require_idle_for_official(self, command):
        if not self.official_ops:
            raise StationError("CommandRejected", f"{self.id} {command} requires official_ops=True",
                               "construct VacuumConcentrator with official_ops=True")
        if self.state == "faulted":
            raise StationError("DeviceFaulted", f"{self.id} is faulted", "reset the device with recover")
        if self.state == "running":
            raise StationError("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")

    def precool_cold_trap(self, step=None):
        """Precool the SpeedTrap cold trap condenser coils before vacuum concentration."""
        self._require_idle_for_official("precool_cold_trap")
        lo, hi = P("mivac.cold_trap_target_range_c")
        target = (step or {}).get("target_temperature_c", P("mivac.cold_trap_default_c"))
        if type(target) not in (int, float) or not lo <= float(target) <= hi:
            raise ValidationError("target_temperature_c", f"target_temperature_c={target!r} is outside {lo} to {hi} °C",
                                  f"use {lo} to {hi} °C")
        target = float(target)
        delta = max(0.0, self._cold_trap_temp_c - target)
        rate = P("mivac.cold_trap_cool_rate_c_s")
        duration = delta / rate if delta > 0 else 1.0
        return self.start_job("precool_cold_trap", {"target_temperature_c": target}, duration,
                              truth={"start_temp_c": self._cold_trap_temp_c, "target_temp_c": target})

    def vent_chamber(self, step=None):
        """Vent the vacuum chamber to atmospheric pressure to release the lid vacuum interlock."""
        self._require_idle_for_official("vent_chamber")
        atm = P("mivac.atmospheric_pressure_pa")
        span = max(1.0, atm - P("mivac.ultimate_pressure_pa"))
        frac = max(0.0, min(1.0, (atm - self._chamber_pressure_pa) / span))
        duration = max(1.0, P("mivac.vent_chamber_s") * frac) if not self._chamber_vented else 1.0
        return self.start_job("vent_chamber", dict(step or {}), duration,
                              truth={"start_pressure_pa": self._chamber_pressure_pa, "target_duration_s": duration})

    def _mass_g(self, port):
        labware = self.labware(port)
        if labware is None:
            return 0.0
        density = P("solvent.density_g_ml")
        liquid = sum(sample_state.amount(w, SOLVENT[s]) * density[s] / 1000.0 for w in labware.wells.values() for s in SOLVENTS)
        return P("mivac.plate_tare_g") + liquid

    def _loaded_material(self):
        material = {}
        for labware_id in self.held.values():
            if labware_id is None:
                continue
            wells = self.cell.labware[labware_id].wells.values()
            components = {}
            for well in wells:
                for name, amount in well.amounts().items():
                    components[name] = components.get(name, 0.0) + amount
            material[labware_id] = {
                "volume_ul": sum(well.volume_ul for well in wells),
                "components": components,
            }
        return material

    def run(self, step):
        self.require_ready()
        if not any(self.held.values()):
            raise StationError("CarrierMissing", f"{self.id} holds no plate", "load at least one plate")
        if step["heat_time"] > step["total_time"]:
            raise ValidationError("heat_time", "heat_time exceeds total_time", "use a heat_time up to total_time")
        duration = step["total_time"] if step["run_mode"] == "auto" else P("mivac.time_range_s")[1]
        left = sum(self._mass_g(p) for p in ("1", "2", "3"))
        right = sum(self._mass_g(p) for p in ("4", "5", "6"))
        truth = {"imbalance_g": abs(left - right)}
        deficit = self._cold_trap_deficit()
        eff_p_ult = P("mivac.ultimate_pressure_pa") + deficit * P("mivac.warm_trap_pressure_penalty_pa")
        if self.official_ops:
            truth.update(cold_trap_deficit=round(deficit, 4), effective_pressure_pa=round(eff_p_ult, 2),
                         cold_trap_temp_c_at_start=round(self._cold_trap_temp_c, 2),
                         cold_trap_ready_at_start=self._cold_trap_ready,
                         lid_open_at_start=self.access_open,
                         run_input_material=self._loaded_material())
        job_id = self.start_job("start_run", step, duration, truth=truth)
        if abs(left - right) > P("mivac.imbalance_tolerance_g"):
            # Er 07: the rotor stops at once; nothing is concentrated.
            self.finish(self.cell.time_s, status="failed")
            self._jobs[job_id]["error"] = "Er07_rotor_imbalance"
            self.state = "faulted"
        elif self.official_ops:
            self._chamber_pressure_pa = eff_p_ult
            self._chamber_vented = False
        return job_id

    def heating(self, now_s):
        job = self._jobs[self._active]
        step = job["parameters"]
        return step["chamber_temperature"] != "off" and now_s < job["started_s"] + step["heat_time"]

    def event_times(self):
        if self._active is None:
            return ()
        job = self._jobs[self._active]
        if job["command"] != "start_run":
            return ()
        return (job["started_s"] + job["parameters"]["heat_time"],)

    def exposure(self, labware, base):
        if self._active is None or self._jobs[self._active]["command"] != "start_run":
            return super().exposure(labware, base)
        step = self._jobs[self._active]["parameters"]
        chamber = step["chamber_temperature"] if self.heating(self.cell.time_s) else None
        p_override = self._truth[self._active].get("effective_pressure_pa") if self.official_ops else None
        return replace(base, open_factor=0.0, vacuum_duty=P("mivac.pump_duty")[step["run_type"]],
                       chamber_c=chamber, vacuum_pressure_pa=p_override)

    def effect(self, job, elapsed_s, status):
        if job["command"] == "precool_cold_trap":
            target = job["parameters"]["target_temperature_c"]
            cooled = min(max(0.0, self._cold_trap_temp_c - target), elapsed_s * P("mivac.cold_trap_cool_rate_c_s"))
            self._cold_trap_temp_c = round(self._cold_trap_temp_c - cooled, 3)
            self._cold_trap_ready = self._cold_trap_temp_c <= P("mivac.cold_trap_ready_c") + 1e-6
            return ({"cold_trap_temp_c": round(self._cold_trap_temp_c, 2), "cold_trap_ready": self._cold_trap_ready,
                     "target_temperature_c": target, "elapsed_s": round(elapsed_s, 3)},
                    {"cold_trap_temp_c": self._cold_trap_temp_c, "cold_trap_ready": self._cold_trap_ready})
        if job["command"] == "vent_chamber":
            atm = P("mivac.atmospheric_pressure_pa")
            tr = self._truth[job["job_id"]]
            start_p = tr["start_pressure_pa"]
            dur = tr["target_duration_s"]
            frac = min(1.0, elapsed_s / dur) if dur > 0 else 1.0
            self._chamber_pressure_pa = start_p + (atm - start_p) * frac
            self._chamber_vented = (status == "completed" or self._chamber_pressure_pa >= atm - 100.0)
            if self._chamber_vented:
                self._chamber_pressure_pa = atm
            return ({"chamber_vented": self._chamber_vented,
                     "chamber_pressure_kpa": round(self._chamber_pressure_pa / 1000.0, 3),
                     "elapsed_s": round(elapsed_s, 3)},
                    {"chamber_pressure_pa": round(self._chamber_pressure_pa, 2), "chamber_vented": self._chamber_vented})
        step = job["parameters"]
        display = step["chamber_temperature"] if step["chamber_temperature"] != "off" else None
        out = {"positions": {port: lw for port, lw in self.held.items() if lw is not None}, "run_type": step["run_type"],
               "run_mode": step["run_mode"], "chamber_temperature_c": display, "total_time_s": step["total_time"],
               "heat_time_s": step["heat_time"], "elapsed_s": elapsed_s}
        hidden = {"removed_ul": deepcopy(self.cell.clock.ledger["removed"])}
        if self.official_ops:
            run_truth = self._truth[job["job_id"]]
            deficit = float(run_truth["cold_trap_deficit"])
            after_evaporation = self._loaded_material()
            hidden["run_evaporated_ul"] = {
                labware: before["volume_ul"] - after_evaporation[labware]["volume_ul"]
                for labware, before in run_truth["run_input_material"].items()
            }
            bumped_ul = 0.0
            bump_frac = 0.0
            if status != "failed" and deficit > 0.0 and elapsed_s > 0.0:
                ramp = min(1.0, elapsed_s / max(1.0, min(600.0, float(step["total_time"]))))
                bump_frac = deficit * P("mivac.uncooled_bumping_loss_fraction") * ramp
                for port in sorted(self.held):
                    lw = self.labware(port)
                    if lw is None:
                        continue
                    for well_name in sorted(lw.wells):
                        well = lw.wells[well_name]
                        if well.volume_ul <= 0:
                            continue
                        kept, bumped = _take(well, well.volume_ul * bump_frac)
                        lw.wells[well_name] = kept
                        self.cell.to_waste(bumped)
                        bumped_ul += bumped.volume_ul
            trap_recovery = round(1.0 - deficit * P("mivac.warm_trap_exhaust_loss_fraction"), 4)
            out["cold_trap_ready"] = self._cold_trap_ready
            out["chamber_vented"] = self._chamber_vented
            hidden["run_output_material"] = self._loaded_material() if bumped_ul else after_evaporation
            hidden["bumping_loss_fraction"] = round(bump_frac, 4)
            hidden["bumped_ul"] = round(bumped_ul, 4)
            hidden["solvent_recovery_fraction"] = trap_recovery
            hidden["cold_trap_ready"] = self._cold_trap_ready
        return (out, hidden)


DEVICE_TYPES = {cls.key: cls for cls in (PowderDosingStation, TubeDecapper, VacuumConcentrator, AcousticDispenser, ReagentDispenser)}
ASSETS = tuple(DEVICE_TYPES)
