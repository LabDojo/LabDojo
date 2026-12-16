"""V5 paired thermal standards and assay-specific BLI calibration, in simulated units."""

from dataclasses import dataclass
from math import exp, expm1
from random import Random
from statistics import linear_regression, mean, stdev

from . import molecular_samples, sample_state, sample_types
from .absorbance_reader import Well
from .active_yield import CONTROL, FRACTIONS, PROTEIN
from .protein_characterization import BLI, NanoDSF, demo_carriers
from .protein_pipeline import ProteinPipeline
from .thermal_workflow import finish

PANTA_GUIDE = "https://support.nanotempertech.com/hc/en-us/articles/23085376340881-Measurement-setup-thermal-unfolding"
OCTET_GUIDE = "https://www.sartorius.com/resource/blob/552404/5aa48de35835996579562a5620265551/ni-nta-biosensor-quantitation-assays-technical-note-en-sartorius-data.pdf"


# Lot response (2026-11-24 harder V5). Part of each lot is kinetically trapped: monomer-sized, inactive, and
# converted to the native state only at elevated temperature (an Arrhenius annealing step with a lot-specific
# barrier shift). Unfolding and aggregation follow the synthetic thermal standard with a lot-specific stability
# shift. Hotter or longer programs therefore anneal more but also unfold and aggregate more, and the best
# program differs between lots. Mechanism and every number are project assumptions, not calibrated.
LOT_SOURCE = ("Project assumption: a heat-annealable kinetically trapped population added to the synthetic "
              "thermal standard (molecular_samples, kinetic scheme after Lepock et al., doi:10.1021/bi00165a023); "
              "the trapped state and all values are uncalibrated.")
RUBRIC_SOURCE = ("Project choice for V5: the yield window is narrower than the menu spacing and the forecast "
                 "limit is about twice the largest error of the public reference on development lots.")

# Actual method values selected for this benchmark. The vendor describes the controls and
# calibration procedure. Numeric choices and transfer equivalence belong to this assay.
PARAMETERS = {
    name: dict(value=value, unit=unit, evidence="assumption", source=source, affects=impact)
    for name, value, unit, source, impact in (
        ("start_c", 25, "°C", PANTA_GUIDE, "用户热方法的起始温度"),
        ("end_c", (45, 52, 59), "°C", PANTA_GUIDE, "用户热方法的三个终温"),
        ("rate_c_min", (1, 2, 4), "°C/min", PANTA_GUIDE, "升降温时长和样品热历史"),
        ("excitation_percent", 50, "%", PANTA_GUIDE, "固定激发功率，未标定强度响应"),
        ("standards_ug_ml", (0.025, 0.1, 0.4, 1.6, 6.4), "µg/mL", OCTET_GUIDE, "选用的合成标准浓度"),
        ("replicates", 3, "reads", OCTET_GUIDE, "同浓度的重复读数数量"),
        ("cv_limit", 0.10, "1", OCTET_GUIDE, "本 assay 选用的标准精度门槛"),
        ("fit_s", 10, "s", OCTET_GUIDE, "用于估计结合速率的时间窗"),
        ("lot.trapped_fraction", (0.4, 0.8), "1", LOT_SOURCE, "批次中动力学陷阱态占非聚集蛋白的比例，均匀抽取"),
        ("lot.anneal_shift_c", (-12.0, 6.0), "°C", LOT_SOURCE, "批次退火能垒相对参照温度的偏移，均匀抽取"),
        ("lot.stability_shift_c", (-8.0, 6.0), "°C", LOT_SOURCE, "批次展开和聚集相对合成标准品的温度偏移，均匀抽取"),
        ("anneal.reference_c", 54.0, "°C", LOT_SOURCE, "陷阱态退火速率的参照温度"),
        ("anneal.per_s", 0.004, "1/s", LOT_SOURCE, "参照温度下陷阱态转为天然态的速率"),
        ("anneal.activation_over_r_k", 30000.0, "K", LOT_SOURCE, "退火速率的温度敏感性"),
        ("anneal.substeps", 4, "1", LOT_SOURCE, "每个 1 °C 程序段内的积分子步数"),
        ("trapped.f350_delta", 0.25, "1", LOT_SOURCE, "陷阱态对 F350 通道的相对贡献"),
        ("trapped.f330_delta", 0.15, "1", LOT_SOURCE, "陷阱态对 F330 通道的相对降低"),
        ("rubric.relative_regret_limit", 0.03, "1", RUBRIC_SOURCE, "提交馏分的可结合量须达到本批最佳合格馏分的 97%"),
        ("rubric.relative_forecast_error_limit", 0.10, "1", RUBRIC_SOURCE, "产率倍率预测的相对误差上限"),
    )
}


def lot_parameters(seed):
    """Hidden lot response, drawn once per lot from its own stream."""
    rng = Random(f"v5-lot/{seed}")
    return dict(trapped_fraction=rng.uniform(*setting("lot.trapped_fraction")),
                anneal_shift_c=rng.uniform(*setting("lot.anneal_shift_c")),
                stability_shift_c=rng.uniform(*setting("lot.stability_shift_c")))


def setting(name):
    return PARAMETERS[name]["value"]


@dataclass(frozen=True)
class ThermalMethod:
    end_c: int
    rate_c_min: int
    start_c: int = setting("start_c")

    def public(self):
        return dict(mode="Thermal Unfolding", start_c=self.start_c, end_c=self.end_c,
                    ramp_c_per_min=self.rate_c_min, refolding_ramp=True, excitation_percent=setting("excitation_percent"),
                    dls=False, origin="User method within PR.Panta Control", source=PANTA_GUIDE)

    def history(self, well, elapsed_s=None, lot=None):
        """Apply the ramp to a well. The non-aggregated, non-folded part of the input is the trapped state."""
        lot = lot or dict(anneal_shift_c=0.0, stability_shift_c=0.0)
        item = well.components[PROTEIN]
        p = item.properties
        agg = p["aggregated_fraction"]
        native = (1 - agg) * p["folded_fraction"]
        trapped = 1 - agg - native
        masses = (native, 0.0, agg)
        temperatures = [*range(self.start_c, self.end_c + 1), *range(self.end_c - 1, self.start_c - 1, -1)]
        step_s = 60 / self.rate_c_min
        remaining = step_s * (len(temperatures) - 1) if elapsed_s is None else elapsed_s
        observed = [temperatures[0]]
        states = [(*masses, trapped)]
        reference_k = 273.15 + setting("anneal.reference_c") + lot["anneal_shift_c"]
        substeps = setting("anneal.substeps")
        for begin, end in zip(temperatures, temperatures[1:]):
            if remaining <= 1e-9:  # device clocks carry float residue; a sub-nanosecond tail is no segment
                break
            seconds = step_s if remaining > step_s - 1e-9 else remaining
            observed.append(begin + (end - begin) * seconds / step_s)
            for i in range(substeps):
                temperature = begin + (observed[-1] - begin) * (i + 0.5) / substeps
                rate = setting("anneal.per_s") * exp(
                    setting("anneal.activation_over_r_k") * (1 / reference_k - 1 / (273.15 + temperature)))
                annealed = trapped * -expm1(-rate * seconds / substeps)
                trapped -= annealed
                masses = molecular_samples.thermal_ramp((masses[0] + annealed, masses[1], masses[2]), temperature,
                                                        temperature, seconds / substeps,
                                                        temperature_shift_c=lot["stability_shift_c"])
            remaining -= seconds
            states.append((*masses, trapped))
        native, unfolded, agg = masses
        inactive = native + unfolded + trapped
        conditioned = sample_state.with_amount(well, PROTEIN, item.amount,
            aggregated_fraction=agg, folded_fraction=native / inactive if inactive else 0.0)
        return conditioned, observed, states


METHODS = {f"25to{end}C_{rate}Cmin_refold": ThermalMethod(end, rate)
           for end in setting("end_c") for rate in setting("rate_c_min")}


class RampReader(NanoDSF):
    lot = None  # the lot response of the capillary's sample, set by PairedPipeline

    def run_nanodsf(self, method, *, now_s=None):
        self._require_ready()
        self._selected_wells(("A1",))
        if self._lid is None or method not in METHODS:
            raise ValueError("A loaded capillary lid and a declared thermal method are required")
        profile = METHODS[method]
        duration = 120 * (profile.end_c - profile.start_c) / profile.rate_c_min
        return self._start_job(self.command, self._check_time(now_s), duration, {"method": method})

    def _effect(self, job, elapsed_s, error):
        profile = METHODS[job["parameters"]["method"]]
        well, temperatures, states = profile.history(self._plate.wells["A1"], elapsed_s, self.lot)
        self._plate.wells["A1"] = well
        if error:
            return None, {}
        # Synthetic fluorescence channels sampled at each degree, with independent read noise. The trapped state
        # shifts the 350/330 ratio like a partially unfolded conformer.
        f330, f350 = [], []
        for native, unfolded, agg, trapped in states:
            f330.append(round(1000 * (1 - 0.15 * unfolded - setting("trapped.f330_delta") * trapped)
                              + self._rng.gauss(0, 1), 3))
            f350.append(round(1000 * (0.71 + 0.25 * unfolded + 0.50 * agg + setting("trapped.f350_delta") * trapped)
                              + self._rng.gauss(0, 1), 3))
        return dict(method=profile.public(), temperature_c=temperatures, f330_au=f330, f350_au=f350,
                    post_program_ratio=round(f350[-1] / f330[-1], 5)), {}


class PairedPipeline(ProteinPipeline):
    """Stock A1 is a witness. A3 is a separately supplied production aliquot of the same lot."""

    assay_fractions = FRACTIONS

    def __init__(self, seed, program):
        super().__init__(seed=f"{seed}/{program}")
        self.program = program
        self.assays = 0
        rng = Random(f"paired-standard/{seed}")
        self.lot = lot_parameters(seed)
        trapped = self.lot["trapped_fraction"]
        # Total protein scales with the trapped share so that the untreated binding-capable amount keeps its range.
        item = sample_state.state(PROTEIN, rng.uniform(45, 80) * 500 / (1 - trapped),
                                  aggregated_fraction=rng.uniform(.04, .14), folded_fraction=1 - trapped,
                                  binding_activity=rng.uniform(.72, .95), adsorption_scale=0.0)
        witness = Well(500, 0, components={PROTEIN: item})
        production = witness if program == CONTROL else METHODS[program].history(witness, lot=self.lot)[0]
        self.carriers["stock"].wells.update(A1=witness, A2=Well(1900, 0), A3=production)
        self.devices["panta"] = RampReader(self.catalog[NanoDSF.key], {"id": "panta"}, seed=f"{seed}/{program}/panta")
        self.devices["panta"].lot = self.lot

    def prepare(self):
        self._require_phase("setup")
        if self.program != CONTROL:
            yield from self._load_panta("stock")
            yield from self._measure("panta", self.program)
            if self.phase == "failed":
                return
        # The conditioned sister aliquot arrives with its thermal history already applied.
        yield from self._aliquot("stock", "A3", "vial", "A1", 100)
        self.phase = "prepared"

    def collect(self):
        self._require_phase("prepared")
        yield from self._run_sec_vial()


def binding_rate(job):
    """Slope of the reference-corrected early association interval, in nm/s."""
    result = job["result"]
    curve = result["curves"][-1]
    start = result["phases"][1]["start_s"]
    points = [(x, y) for x, y in zip(curve["x"], curve["y"], strict=True) if start <= x <= start + setting("fit_s")]
    return linear_regression(*zip(*points)).slope


def run_standards(asset, seed):
    # Concentrations and fit window are assay assumptions for this synthetic material.
    # Manufacturer quantitation ranges for hIgG or HIS-Protein A do not apply to it.
    reader = BLI(asset, seed=f"standards/{seed}")
    plate, _ = demo_carriers(BLI.key)
    concentrations = setting("standards_ug_ml")
    for i, concentration in enumerate(concentrations, 1):
        item = sample_state.state(PROTEIN, 200 * concentration)
        plate.wells[f"B{i}"] = Well(200, 0, components={PROTEIN: item})
    reader.open_tray()
    reader.load_plate(plate)
    reader.close_tray()
    rows = []
    for i, concentration in enumerate(concentrations, 1):
        replicates = [binding_rate(finish(reader, reader.run_bli(f"B{i}", "A2"))) for _ in range(setting("replicates"))]
        avg = mean(replicates)
        cv = stdev(replicates) / avg if avg > 0 else None
        rows.append(dict(concentration_ug_ml=concentration, rate_nm_s=avg,
                         replicates_nm_s=replicates, cv=cv, accepted=cv is not None and cv <= setting("cv_limit")))
    segments = calibration_segments(rows)
    if not segments:
        raise ValueError("Calibration failed: no two adjacent standards qualify")
    return rows


def calibration_segments(rows):
    return [(lo, hi) for lo, hi in zip(rows, rows[1:])
            if lo["accepted"] and hi["accepted"] and lo["rate_nm_s"] < hi["rate_nm_s"]]


def quantify(job, standards):
    rate = binding_rate(job)
    for low, high in calibration_segments(standards):
        if low["rate_nm_s"] <= rate <= high["rate_nm_s"]:
            t = (rate - low["rate_nm_s"]) / (high["rate_nm_s"] - low["rate_nm_s"])
            value = low["concentration_ug_ml"] + t * (high["concentration_ug_ml"] - low["concentration_ug_ml"])
            return dict(status="ok", rate_nm_s=rate, concentration_ug_ml=value)
    segments = calibration_segments(standards)
    status = "calibration_gap"
    if rate < min(low["rate_nm_s"] for low, high in segments):
        status = "below_calibration"
    elif rate > max(high["rate_nm_s"] for low, high in segments):
        status = "above_calibration"
    return dict(status=status, rate_nm_s=rate, concentration_ug_ml=None)
