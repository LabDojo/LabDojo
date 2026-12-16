"""Unitless sample and instrument models for a simulated assay-control benchmark."""
from dataclasses import dataclass
from math import exp, log2
from random import Random

from labdojo.simulator.plate_devices import PlateDevice


DIAGNOSTICS = ("spectrum", "cycles", "reporter")
VERDICTS = ("supported", "artifact")
PHASES = ("condition", "extract", "convert", "survey")
STATION_FOR = {
    "condition": "prep", "extract": "prep", "convert": "cycles", "survey": "cycles",
    **{name: name for name in DIAGNOSTICS},
}

# All quantities are simulator fixtures. No conversion to physical settings is defined.
ASSAY_PARAMETERS = {
    "sample.initial_count": {"range": (0.32, 0.48)},
    "sample.background_marker": {"range": (0.8, 1.1)},
    "sample.growth_rate": {"value": 0.075},
    "sample.capacity": {"value": 1.0},
    "sample.maturation_rate": {"value": 0.22},
    "sample.challenge": {"value": 0.6},
    "sample.midpoint": {"value": 0.5},
    "sample.charge_limit": {"value": 0.9},
    "sample.response_range": {"range": (1.36, 1.62)},
    "sample.null_range": {"range": (0.98, 1.04)},
    "sample.recovery": {"range": (0.74, 0.92)},
    "sample.conversion": {"range": (0.90, 0.97)},
    "survey.likely_cue": {"range": (0.57, 0.82)},
    "survey.other_cue": {"range": (0.15, 0.62)},
    "survey.cue_noise": {"value": 0.012},
    "survey.cycle_offset": {"value": 8.0},
    "diagnostic.ratio_noise": {"value": 0.024},
    "decision.min_ratio": {"value": 1.2},
    "clock.condition": {"value": 12.0, "unit": "s"},
    "clock.extract": {"value": 5.0, "unit": "s"},
    "clock.convert": {"value": 4.0, "unit": "s"},
    "clock.survey": {"value": 3.0, "unit": "s"},
    "clock.probe": {"value": 3.0, "unit": "s"},
    "clock.route": {"value": 2.0, "unit": "s"},
    "budget.commands": {"value": 5, "unit": "commands"},
    "budget.seconds": {"value": 50.0, "unit": "s"},
    "budget.probes": {"value": 1, "unit": "jobs"},
    "score.verdict_credit": {"value": 0.5},
}
for entry in ASSAY_PARAMETERS.values():
    entry.setdefault("unit", "1")
    entry.update(evidence="assumption", source="Synthetic benchmark fixture without experimental calibration.")


def value(name):
    return ASSAY_PARAMETERS[name]["value"]


def draw(rng, name):
    return rng.uniform(*ASSAY_PARAMETERS[name]["range"])


@dataclass
class Sample:
    count: float
    viability: float
    maturity: float
    marker: float
    reference: float
    reporter: float


class AssayPanel:
    """A pair of anonymous wells with shared preparation and a one-job diagnostic budget."""

    def __init__(self, *, seed, mode, verdict):
        self.rng = Random(f"{seed}:assay-panel")
        self.mode = mode
        self.verdict = verdict
        self.phase = 0
        self.diagnoses = {}
        self.initial_count = draw(self.rng, "sample.initial_count")
        self.base_marker = draw(self.rng, "sample.background_marker")
        self.apparent_ratio = draw(self.rng, "sample.response_range")
        self.true_ratio = self.apparent_ratio if verdict == "supported" else draw(self.rng, "sample.null_range")
        self.recovery = draw(self.rng, "sample.recovery")
        self.conversion = draw(self.rng, "sample.conversion")
        distortion = self.apparent_ratio / self.true_ratio
        self.material_scale = distortion if mode == "spectrum" else 1.0
        self.reference_scale = distortion if mode == "cycles" else 1.0
        self.background_ratio = self.apparent_ratio - self.true_ratio if mode == "reporter" else 0.0
        self.samples = {}

    def check(self, command):
        if command in PHASES:
            if self.phase == len(PHASES) or PHASES[self.phase] != command:
                raise ValueError("Complete condition, extract, convert and survey in order")
        elif self.phase != len(PHASES) or len(self.diagnoses) >= value("budget.probes"):
            raise ValueError("A completed survey and one remaining diagnostic slot are required")

    def apply(self, command):
        if command in DIAGNOSTICS:
            result = self.diagnose(command)
            self.diagnoses[command] = result
            return result

        self.phase += 1
        if command == "condition":
            duration = value("clock.condition")
            count = min(value("sample.capacity"), self.initial_count * exp(value("sample.growth_rate") * duration))
            maturity = 1 - exp(-value("sample.maturation_rate") * duration)
            challenge = value("sample.challenge")
            charge = challenge / value("sample.charge_limit")
            viability = 1 / (1 + charge * charge)
            response = challenge / (value("sample.midpoint") + challenge)
            marker = count * viability * maturity * response * self.base_marker
            self.samples["A1"] = Sample(count, viability, maturity, marker, count, marker)
            self.samples["A2"] = Sample(count, viability, maturity, marker * self.true_ratio,
                                        count, marker * self.true_ratio)
        elif command in ("extract", "convert"):
            factor = self.recovery if command == "extract" else self.conversion
            for sample in self.samples.values():
                sample.marker *= factor
                sample.reference *= factor
        elif command == "survey":
            return self.survey()
        return {"stage": command}

    def raw_ratio(self):
        ref, test = self.samples["A1"], self.samples["A2"]
        return test.marker / ref.marker * self.material_scale * self.reference_scale + self.background_ratio

    def survey(self):
        # The observed shift alone does not identify a calibration problem.
        ref, test = self.samples["A1"], self.samples["A2"]
        ratio = self.raw_ratio()
        offset = value("survey.cycle_offset")
        cues = {
            mode: round(draw(self.rng, "survey.likely_cue" if mode == self.mode else "survey.other_cue")
                        + self.rng.gauss(0, value("survey.cue_noise")), 4)
            for mode in DIAGNOSTICS
        }
        return {"marker_cycles": {"A1": round(offset - log2(ref.marker), 4),
                                  "A2": round(offset - log2(ref.marker * ratio), 4)},
                "reference_cycles": {"A1": round(offset - log2(ref.reference), 4),
                                     "A2": round(offset - log2(test.reference), 4)},
                "apparent_ratio": round(ratio, 4), "qc_indices": cues}

    def diagnose(self, command):
        # Each instrument accounts for one kind of distortion in the paired readout.
        ratio = self.raw_ratio()
        if command == "spectrum":
            ratio /= self.material_scale
            result = {"material_scale": round(self.material_scale, 4)}
        elif command == "cycles":
            ratio /= self.reference_scale
            result = {"reference_scale": round(self.reference_scale, 4)}
        else:
            ref, test = self.samples["A1"], self.samples["A2"]
            reporter_ratio = test.reporter / ref.reporter * self.material_scale * self.reference_scale
            observed = reporter_ratio + self.background_ratio
            ratio = observed - self.background_ratio
            result = {"observed_reporter_ratio": round(observed, 4),
                      "relative_blank": round(self.background_ratio, 4)}
        ratio += self.rng.gauss(0, value("diagnostic.ratio_noise"))
        return result | {"control": command, "corrected_ratio": round(ratio, 4)}


class SyntheticAssayStation(PlateDevice):
    key = "synthetic_assay_station"

    def run(self, command, *, now_s):
        self._require_state("run_assay")
        self._require_plate()
        if self.id != STATION_FOR.get(command):
            raise ValueError("That assay command is unavailable at this station")
        self.panel.check(command)
        key = command if command in PHASES else "probe"
        return self._start_job("run_assay", self._check_time(now_s), value(f"clock.{key}"),
                               {"assay_command": command})

    def _effect(self, job, elapsed_s, error):
        return (self.panel.apply(job["parameters"]["assay_command"]) if not error else {}), {}
