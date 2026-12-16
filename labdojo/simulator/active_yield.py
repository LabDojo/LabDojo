"""Five-instrument workflow for an artificial, sequence-free optical standard."""

from dataclasses import dataclass
from random import Random
from statistics import mean

from labdojo.simulator import sample_state, sample_types
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.protein_characterization import BLI, NanoDSF
from labdojo.simulator.protein_pipeline import ProteinPipeline


CONTROL = "untreated"
PATTERNS = ("continuous", "split", "staged")
FRACTIONS = ("A6", "A7", "A8", "A9")
CONTROL_FRACTION = "A7"
PROTEIN = sample_types.PROTEIN


def menu(version):
    count = 2 if version == 1 else 3
    return {f"P{level}{index + 1}": (level, pattern)
            for level in range(1, count + 1) for index, pattern in enumerate(PATTERNS[:count])}


@dataclass(frozen=True)
class OpticalLot:
    """Assumed response of the benchmark fixture in dimensionless program coordinates."""

    concentration: float
    favored_level: int
    favored_pattern: int
    curve_shift: float
    signal_bias: float
    matrix_phase: int

    @classmethod
    def create(cls, seed, version, replicate=None):
        family = Random(f"yield-family:{version}:{seed}")
        count = 2 if version == 1 else 3
        fresh = Random(f"yield-aliquot:{version}:{seed}:{replicate}")
        return cls(family.uniform(69, 91) * fresh.uniform(0.95, 1.05),
                   family.randint(1, count), family.randrange(count), family.uniform(-0.016, 0.016),
                   fresh.uniform(-0.018, 0.018), family.randrange(5))

    def initial(self, volume):
        item = sample_state.state(PROTEIN, self.concentration * volume,
                                  aggregated_fraction=0.27 + self.curve_shift, folded_fraction=0.96,
                                  binding_activity=0.57 + self.signal_bias, adsorption_scale=0.0)
        return Well(volume, 0.0, components={PROTEIN: item})

    def effect(self, program, fraction_elapsed):
        level, pattern = program
        pattern_index = PATTERNS.index(pattern)
        distance_level = abs(level - self.favored_level)
        distance_pattern = abs(pattern_index - self.favored_pattern)
        # Two programs may produce the same SEC peak with different tag accessibility.
        aggregate = 0.31 + self.curve_shift - 0.062 * level + 0.009 * pattern_index
        activity = 0.91 + self.signal_bias - 0.22 * distance_level - 0.22 * distance_pattern
        return {
            "aggregated_fraction": (0.27 + self.curve_shift) * (1 - fraction_elapsed) + aggregate * fraction_elapsed,
            "folded_fraction": 0.96 - 0.023 * level * fraction_elapsed,
            "binding_activity": (0.57 + self.signal_bias) * (1 - fraction_elapsed) + activity * fraction_elapsed,
        }


class OpticalConditioner(NanoDSF):
    """Panta state machine with opaque, virtual-only conditioning presets."""

    def __init__(self, asset, lot, programs, seed):
        super().__init__(asset, {"id": "panta"}, seed=seed)
        self.lot, self.programs = lot, programs

    def run_nanodsf(self, program, *, now_s=None):
        self._require_ready()
        self._selected_wells(("A1",))
        if self._lid is None:
            raise ValueError("Load the capillary lid before conditioning")
        if program not in self.programs:
            raise ValueError("Unknown virtual program")
        return self._start_job(self.command, self._check_time(now_s), 16.0, {"program": program})

    def _effect(self, job, elapsed_s, error):
        program = self.programs[job["parameters"]["program"]]
        well = self._plate.wells["A1"]
        properties = self.lot.effect(program, min(1.0, elapsed_s / 16.0))
        self._plate.wells["A1"] = sample_state.with_amount(well, PROTEIN, well.amount(PROTEIN), **properties)
        end = 0.71 + 0.45 * properties["aggregated_fraction"] + self._rng.gauss(0.0, 0.004)
        return (None if error else {"post_program_ratio": round(end, 4)}, {})


class MatrixOctet(BLI):
    """Assumption-level optical matrix response for the harder virtual exercise."""

    def __init__(self, asset, coefficient, seed):
        super().__init__(asset, {"id": "bli"}, seed=seed)
        self.coefficient = coefficient

    def _measure(self, parameters):
        public, private = super()._measure(parameters)
        if self.coefficient == 0.0:
            return public, private
        signal, _, corrected = public["curves"]
        well = self._plate.wells[parameters["wells"][0]]
        amplitude = self.coefficient * (well.amount(PROTEIN) / well.volume_ul) ** 2
        start, end = (row["start_s"] for row in public["phases"][1:])
        for index, time in enumerate(signal["x"]):
            scale = max(0.0, min((time - start) / (end - start), 1.0))
            for curve in (signal, corrected):
                curve["y"][index] = round(curve["y"][index] + amplitude * scale, 5)
        public["summary"][0]["value"] = f"{corrected['y'][corrected['x'].index(end)]:.3f} nm"
        return public, private


class ActiveYieldPipeline(ProteinPipeline):
    """Use real simulation instrument calls and keep the same aliquot through all handoffs."""

    def __init__(self, lot, program, version, seed):
        super().__init__(seed=seed)
        self.assay_fractions = FRACTIONS
        self.program = program
        self.carriers["stock"].wells["A1"] = lot.initial(500.0)
        self.carriers["stock"].wells["A2"] = Well(1900.0, 0.0)
        self.devices["panta"] = OpticalConditioner(self.catalog[NanoDSF.key], lot, menu(version), seed)
        if version == 3 and program != CONTROL:
            level, pattern = menu(version)[program]
            bands = (-5.0, -2.5, 1.5, 4.0, 7.0)
            coefficient = bands[(lot.matrix_phase + 2 * level + PATTERNS.index(pattern)) % len(bands)]
            self.devices["bli"] = MatrixOctet(self.catalog[BLI.key], coefficient, f"{seed}:bli")
        # Virtual return cradle. The optical chip's contents are recovered ideally for this exercise.
        recovery = "flex.chip_recovery"
        self.ports[recovery] = {"device": "flex", "position_m": [-0.69, 0.17, 0.07],
                                "accepts": ["capillary_chip_24"]}
        turn = ("arm", self.layout["routing"]["arm_seconds"])
        self.routes[("panta.drawer", recovery)] = turn
        self.routes[("panta.lid", "rai.lid_storage")] = turn
        self.assays = 0

    def prepare(self):
        self._require_phase("setup")
        volume = self.demo["chip_aliquot_ul"]
        if self.program == CONTROL:
            yield from self._aliquot("stock", "A1", "vial", "A1", volume)
        else:
            yield from self._load_panta("stock")
            yield from self._measure("panta", self.program)
            if self.phase == "failed":
                return
            yield from self._access("panta", True)
            yield from self._move("lid", "rai.lid_storage")
            yield from self._move("chip", "flex.chip_recovery")
            yield from self._access("panta", False)
            yield from self._aliquot("chip", "A1", "vial", "A1", volume)
        yield from self._aliquot("stock", "A2", "vial", "A1", 100.0)
        self.phase = "prepared"

    def collect(self):
        self._require_phase("prepared")
        yield from self._run_sec_vial()



def binding_signal(job, window=4):
    result = job["result"]
    curve = result["curves"][-1]
    end = result["phases"][-1]["start_s"]
    return mean(value for time, value in zip(curve["x"], curve["y"], strict=True) if end - window <= time <= end)
