"""UV and real-time PCR readout models for purified, generic dsDNA.

Both the default ``dsDNA`` solute and the synthetic DNA length standard move through
liquid_model.transfer. The UV device reports their combined concentration and consumes aliquots.
"""
from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp, expm1, isfinite, log, log10, log1p
from statistics import mean, pstdev
from sys import float_info

from labdojo.simulator.plate_devices import OfficialOpsError, PlateDevice, WELL_NAME, public_seal
from labdojo.simulator import molecular_samples as molecular
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types


DNA = "dsDNA"


NANODROP_SPEC = ("Thermo Scientific NanoDrop One/OneC Microvolume UV-Vis Spectrophotometers "
                 "User Guide, 269-309102 REV A, dsDNA and Protein A280 applications")
NANODROP_SHEET = "Thermo Scientific NanoDrop One Product Specifications, 2020, pedestal optical specifications"
MIQE = "Bustin et al., Clinical Chemistry 55 (2009) 611-622, doi:10.1373/clinchem.2008.112797"
QPCR_TRACE_SOURCE = (
    "Ruijter et al., Nucleic Acids Research 37 (2009) e45, doi:10.1093/nar/gkp045. "
    "Baseline drift and saturation shape are synthetic and can be fitted to reference fluorescence traces."
)
CFX_SPEC = "Bio-Rad CFX Opus Real-Time PCR Systems Instrument Guide, 10000119983, Table 3 and Protocol Editor"
ANNEALING_SOURCE = "Rychlik, Spencer and Rhoads (1990), doi:10.1093/nar/18.21.6409"
THERMAL_KINETICS = "Millington et al. (2019), doi:10.1016/j.bdq.2019.100081"
RAMP_SOURCE = "Wittwer and Garling (1991), PMID 2003928, denaturation-to-annealing transition"
INITIAL_SOURCE = "Chou et al. (1992), doi:10.1093/nar/20.7.1717, hot-start behavior"
INSTRUMENT_PARAMETERS = {
    "uv.sample_ul": {"value": 1.0, "unit": "uL", "evidence": "spec", "source": NANODROP_SPEC},
    "uv.dsDNA_factor": {"value": 50.0, "unit": "ng/uL per OD", "evidence": "spec", "source": NANODROP_SPEC},
    "uv.detection_limit": {"value": 2.0, "unit": "ng/uL", "evidence": "spec", "source": NANODROP_SPEC},
    "uv.wavelengths_nm": {"value": (260, 280), "unit": "nm", "evidence": "spec", "source": NANODROP_SPEC},
    "uv.seconds_per_sample": {"value": 8.0, "unit": "s", "evidence": "spec",
                             "source": "Thermo Scientific NanoDrop One product page: measurement time 8 s"},
    "uv.noise_floor_od": {"value": 0.008, "unit": "OD", "source": (
        "legacy (non-spectral) read-out noise on the 10 mm equivalent; below the NanoDrop One repeatability "
        "0.002 A at 1 mm (0.02 A at 10 mm equivalent), " + NANODROP_SHEET)},
    "uv.noise_cv": {"value": 0.012, "unit": "1", "source": (
        "legacy (non-spectral) read-out noise; near the NanoDrop One repeatability of 1 % CV, " + NANODROP_SHEET)},
    "uv.default_purity": {"value": 1.8, "unit": "1"},
    "uv.decimals": {"value": 4, "unit": "decimals"},
    "uv.spectral_readout": {"value": False, "unit": "1", "source": "Opt-in to spectral pedestal readout."},
    "uv.spectral_wavelengths_nm": {"value": (230, 260, 280), "unit": "nm",
                                   "evidence": "spec", "source": NANODROP_SHEET},
    "uv.long_path_mm": {"value": 1.0, "unit": "mm", "evidence": "spec", "source": NANODROP_SHEET},
    "uv.short_path_mm": {"value": 0.03, "unit": "mm", "evidence": "spec", "source": NANODROP_SHEET},
    "uv.max_equivalent_od": {"value": 550.0, "unit": "OD at 10 mm", "evidence": "spec", "source": NANODROP_SHEET},
    "uv.pedestal_repeatability_od": {"value": 0.002, "unit": "OD", "evidence": "spec", "source": NANODROP_SHEET},
    "uv.pedestal_repeatability_cv": {"value": 0.01, "unit": "1", "evidence": "spec", "source": NANODROP_SHEET},
    "qpcr.ct_at_reference": {"value": 25.0, "unit": "cycles"},
    "qpcr.reference_amount_ng": {"value": 40.0, "unit": "ng"},
    "qpcr.ct_noise_sd": {"value": 0.11, "unit": "cycles", "source": (
        "within the technical-replicate Cq SD of at most 0.2 in Bio-Rad's Ultimate qPCR Assay Design Guide (2019)")},
    "qpcr.cycle_limit": {"value": 40, "unit": "cycles"},
    "qpcr.seconds_per_run": {"value": 720.0, "unit": "s", "source": (
        "fixed run time of the legacy read-out only (qpcr_quantification and nucleic_readout_qc version 1), kept so "
        "those records replay exactly; later versions time a run from its thermal program and the CFX ramp rates "
        "(CFX_SPEC). 720 s is shorter than vendor 40-cycle runs: Applied Biosystems 7500 Fast data sheet (2005), "
        "37 min fast mode and 1 h 40 min standard mode; QIAGEN FAQ-2566, about 60 min")},
    "qpcr.min_curve_points": {"value": 3, "unit": "points"},
    "qpcr.decimals": {"value": 5, "unit": "decimals"},
    "qpcr.auto_threshold_floor_rfu": {"value": 0.1, "unit": "RFU", "source": QPCR_TRACE_SOURCE},
    "qpcr.auto_threshold_sd": {"value": 10.0, "unit": "1", "source": (
        "Untergasser et al., BMC Bioinformatics 22 (2021) 398, doi:10.1186/s12859-021-04306-1, "
        "describes the threshold multiplier used by some systems. The simulator uses one shared threshold.")},
    "qpcr.melt_min_c": {"value": 60, "unit": "°C", "source": f"{MIQE}, synthetic melt acquisition grid"},
    "qpcr.melt_max_c": {"value": 96, "unit": "°C", "source": f"{MIQE}, synthetic melt acquisition grid"},
    "qpcr.melt_step_c": {"value": 0.5, "unit": "°C", "source": f"{MIQE}, synthetic melt acquisition grid"},
    "qpcr.melt_width_c": {"value": 0.5, "unit": "°C", "source": (
        f"{MIQE}, synthetic derivative peak width that can be fitted to reference melt traces")},
    "qpcr.min_curve_efficiency": {"value": 0.9, "unit": "1", "evidence": "spec", "source": (
        f"{MIQE} for efficiency reporting and formula. Bio-Rad Bulletin 6894 for the recommended interval.")},
    "qpcr.max_curve_efficiency": {"value": 1.1, "unit": "1", "evidence": "spec", "source": (
        f"{MIQE} for efficiency reporting and formula. Bio-Rad Bulletin 6894 for the recommended interval.")},
}
READOUT_COEFFICIENTS = {
    "uv.rna_factor": {"value": 40.0, "unit": "ng/uL per OD at 10 mm", "evidence": "spec",
                      "source": "NanoDrop One User Guide 269-309102 REV A, RNA mode, pp. 32 to 33"},
    "uv.rna_detection_limit": {"value": 1.6, "unit": "ng/uL", "evidence": "spec",
                                "source": "NanoDrop One User Guide 269-309102 REV A, RNA pedestal range"},
    "uv.protein_a280_factor": {"value": 1.0, "unit": "mg/mL per OD at 10 mm",
                              "evidence": "spec", "source": NANODROP_SPEC},
    "uv.protein_detection_limit": {"value": 0.06, "unit": "mg/mL",
                                   "evidence": "spec", "source": NANODROP_SHEET},
    "qpcr.reference_efficiency": {"value": 0.95, "unit": "1", "source": QPCR_TRACE_SOURCE},
    "qpcr.template_threshold_rfu": {"value": 0.1, "unit": "RFU", "source": QPCR_TRACE_SOURCE},
    "qpcr.template_plateau_rfu": {"value": 2.0, "unit": "RFU", "source": QPCR_TRACE_SOURCE},
    "qpcr.primer_optimum_c": {"value": 60.0, "unit": "°C", "source": ANNEALING_SOURCE},
    "qpcr.hot_anneal_width_c": {"value": 5.0, "unit": "°C", "source": ANNEALING_SOURCE},
    "qpcr.low_anneal_margin_c": {"value": 3.0, "unit": "°C", "source": ANNEALING_SOURCE},
    "qpcr.low_anneal_scale_c": {"value": 7.0, "unit": "°C", "source": ANNEALING_SOURCE},
    "qpcr.anneal_hold_s": {"value": 5.0, "unit": "s", "source": THERMAL_KINETICS},
    "qpcr.denature_min_c": {"value": 90.0, "unit": "°C", "source": THERMAL_KINETICS},
    "qpcr.denature_hold_s": {"value": 2.0, "unit": "s", "source": THERMAL_KINETICS},
    "qpcr.extension_rate_bp_s": {"value": 25.0, "unit": "bp/s", "source": THERMAL_KINETICS},
    "qpcr.extension_reference_c": {"value": 72.0, "unit": "°C", "source": THERMAL_KINETICS},
    "qpcr.extension_width_c": {"value": 16.0, "unit": "°C", "source": THERMAL_KINETICS},
    "qpcr.amplicon_bp": {"value": 120.0, "unit": "bp", "source": "Generic synthetic size for a short qPCR product."},
    "qpcr.activation_s": {"value": 60.0, "unit": "s", "source": INITIAL_SOURCE},
    "qpcr.activation_cycles": {"value": 4.0, "unit": "cycles", "source": INITIAL_SOURCE},
    "qpcr.ramp_dimer_time_s": {"value": 20.0, "unit": "s", "source": RAMP_SOURCE},
    "qpcr.dimer_initial_rfu": {"value": 0.000001, "unit": "RFU", "source": MIQE},
    "qpcr.dimer_gain": {"value": 0.78, "unit": "1", "source": MIQE},
    "qpcr.dimer_bp": {"value": 40.0, "unit": "bp", "source": "Synthetic primer-dimer product length, calibratable from melt and size data."},
    "qpcr.dimer_plateau_rfu": {"value": 0.6, "unit": "RFU", "source": MIQE},
    "qpcr.dimer_melt_c": {"value": 71.0, "unit": "°C", "source": MIQE},
    "qpcr.off_target_fraction": {"value": 0.12, "unit": "1", "source": ANNEALING_SOURCE},
    "qpcr.off_target_melt_c": {"value": 77.0, "unit": "°C", "source": ANNEALING_SOURCE},
    "qpcr.target_melt_c": {"value": 84.0, "unit": "°C", "source": MIQE},
    "qpcr.start_temperature_c": {"value": 25.0, "unit": "°C", "source": "Nominal initial block temperature."},
    "qpcr.min_ramp_rate_c_s": {"value": 0.1, "unit": "°C/s", "evidence": "spec", "source": CFX_SPEC},
    "qpcr.melt_min_increment_c": {"value": 0.1, "unit": "°C", "source": "Simulator grid resolution for melt acquisition."},
}
INSTRUMENT_PARAMETERS.update(READOUT_COEFFICIENTS)
for entry in INSTRUMENT_PARAMETERS.values():
    entry.setdefault("evidence", "assumption")
    entry.setdefault("source", "Readout-level simulation parameter without experimental calibration.")


def value(name):
    return INSTRUMENT_PARAMETERS[name]["value"]


# Opt-in official_ops parameters for Stage 3B-1a nucleic acid devices.
# Kept separate from INSTRUMENT_PARAMETERS so default parameter_evidence.md and replay snapshots stay unchanged.
OFFICIAL_OPS_DEFAULTS = {
    "uv.pedestal_carryover_fraction": {
        "value": 0.025,
        "unit": "1",
        "evidence": "assumption",
        "source": f"{NANODROP_SPEC}: uncleaned pedestal sample residue carryover fraction into the next droplet in official_ops mode",
    },
    "uv.pedestal_carryover_decay": {
        "value": 0.55,
        "unit": "1",
        "evidence": "assumption",
        "source": f"{NANODROP_SPEC}: residual carryover retention fraction per subsequent uncleaned measurement in official_ops mode",
    },
    "uv.pedestal_clean_duration_s": {
        "value": 4.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"{NANODROP_SPEC}: pedestal wipe cycle duration with a lint-free laboratory wipe in official_ops mode",
    },
    "uv.pedestal_max_wipe_cycles": {
        "value": 10,
        "unit": "cycles",
        "evidence": "assumption",
        "source": f"{NANODROP_SPEC}: maximum wipe cycles accepted per clean_pedestal call in official_ops mode",
    },
    "uv.pedestal_clean_threshold_od": {
        "value": 0.04,
        "unit": "OD",
        "evidence": "spec",
        "source": f"{NANODROP_SHEET}: pedestal 10 mm equivalent cleanliness check threshold (2x repeatability) in official_ops mode",
    },
    "qpcr.lid_ambient_c": {
        "value": 25.0,
        "unit": "°C",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: initial ambient heated-lid temperature before preheat_lid in official_ops mode",
    },
    "qpcr.lid_default_target_c": {
        "value": 105.0,
        "unit": "°C",
        "evidence": "spec",
        "source": f"{CFX_SPEC}: standard heated-lid operating setpoint (105 C) to prevent condensation in official_ops mode",
    },
    "qpcr.lid_min_preheated_c": {
        "value": 95.0,
        "unit": "°C",
        "evidence": "spec",
        "source": f"{CFX_SPEC}: minimum heated-lid temperature required to prevent reaction condensation during thermal cycling in official_ops mode",
    },
    "qpcr.lid_ramp_rate_c_s": {
        "value": 1.0,
        "unit": "°C/s",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: heated-lid warmup ramp rate from ambient to 105 C setpoint in official_ops mode",
    },
    "qpcr.unheated_lid_evap_fraction": {
        "value": 0.35,
        "unit": "1",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: full-run well evaporation fraction when thermal cycling runs with an unheated lid (25 C) in official_ops mode",
    },
    "qpcr.unsealed_evap_multiplier": {
        "value": 1.4,
        "unit": "1",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: evaporation multiplier when thermal cycling runs with an unheated lid on an unsealed or leaky plate in official_ops mode",
    },
    "qpcr.unheated_lid_efficiency_penalty": {
        "value": 0.14,
        "unit": "1",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: per-cycle amplification efficiency reduction from unheated-lid condensation and concentration drift in official_ops mode",
    },
    "qpcr.unheated_lid_ct_shift_cycles": {
        "value": 2.4,
        "unit": "cycles",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: legacy-readout Ct delay caused by unheated-lid evaporation and condensation drift in official_ops mode",
    },
    "qpcr.unverified_optics_duration_s": {
        "value": 6.0,
        "unit": "s",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: LED and photodiode optical shuttle verification cycle duration in official_ops mode",
    },
    "qpcr.unverified_optics_drift_rfu": {
        "value": 0.0002,
        "unit": "RFU/cycle",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: hidden optical baseline drift per cycle until verify_optics completes in official_ops mode",
    },
    "qpcr.unverified_optics_ct_bias": {
        "value": 0.45,
        "unit": "cycles",
        "evidence": "assumption",
        "source": f"{CFX_SPEC}: hidden optical Ct offset until verify_optics completes in official_ops mode",
    },
}


def _op(name):
    return OFFICIAL_OPS_DEFAULTS[name]["value"]


def _finite_bound(number, name, *, minimum=None, maximum=None):
    if isinstance(number, bool) or not isinstance(number, (int, float)) or not isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    val = float(number)
    if minimum is not None and val < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and val > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return val


class _OfficialOnlyMethod:
    """Descriptor exposing a method on instances only when official_ops is True.

    Keeps default (official_ops=False) instances free of lid/door access hooks so
    Workcell.set_access does not auto-toggle them or emit extra replay events.
    """

    def __init__(self, func):
        self._func = func

    def __get__(self, instance, owner=None):
        if instance is None:
            return self._func
        if not getattr(instance, "official_ops", False):
            raise AttributeError(
                f"{type(instance).__name__} has no attribute {self._func.__name__!r} when official_ops=False"
            )
        return self._func.__get__(instance, owner)


def archived_nucleic_catalog(catalog):
    """Restore the original public device notes and capabilities for version 1 workcells."""
    archived = catalog.copy()
    for name in ("microvolume_uv", "qpcr_cycler"):
        asset = catalog[name]
        archived[name] = asset | {"fidelity": asset["fidelity"] | {"note": asset["legacy_fidelity_note"]}}
    archived["microvolume_uv"]["capabilities"] = ["measure_uv"]
    return archived


QPCR_DEFAULTS = {name.removeprefix("qpcr."): entry["value"]
                 for name, entry in INSTRUMENT_PARAMETERS.items() if name.startswith("qpcr.")}


def concentration_ng_ul(well):
    """Mean dsDNA concentration of a well (ng/uL); 0 for a missing or empty well."""
    if well is None or well.volume_ul <= 0:
        return 0.0
    return (sample_state.amount(well, DNA) + sample_state.amount(well, molecular.FRAGMENTED_DNA)) / well.volume_ul


def integrity(well):
    """Intact, amplifiable fraction of the well's dsDNA (the component default when it holds none)."""
    return sample_state.property_of(well, DNA, "integrity") if well else sample_state.component_type(DNA).properties["integrity"]


class MicrovolumeUV(PlateDevice):
    """Measure independent noisy absorbances, consuming one aliquot per well."""

    key = "microvolume_uv"
    job_id_prefix = "sim_microvolume_uv"
    command = "measure_uv"
    blank_command = "blank_uv"

    def __init__(self, asset, instance=None, *, seed=0, faults=None, purity=None, legacy_readout=False,
                 official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        self._purity = dict(purity or {})
        self.legacy_readout = legacy_readout
        self.application = "dsDNA"
        self.factor = None
        self._blank_absorbance = {}
        if self.official_ops:
            self._arm_open = False
            self._pedestal_clean = True
            self._blank_measured = False
            self._pedestal_checked = False
            self._pedestal_carryover = {}
            self._pedestal_residue_ng = 0.0

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "arm_open": self._arm_open,
            "pedestal_clean": self._pedestal_clean,
            "blank_measured": self._blank_measured,
            "pedestal_checked": self._pedestal_checked,
        }

    def truth(self):
        out = super().truth()
        if self.official_ops:
            out["official_ops"] = {
                "pedestal_carryover_od": {nm: round(v, 6) for nm, v in self._pedestal_carryover.items()},
                "pedestal_residue_ng": round(self._pedestal_residue_ng, 6),
                "pedestal_clean": self._pedestal_clean,
            }
        return out

    def truth(self):
        data = super().truth()
        if self.official_ops:
            data["official_ops"] = {
                "pedestal_carryover_od": {nm: round(v, 6) for nm, v in self._pedestal_carryover.items()},
                "pedestal_residue_ng": round(self._pedestal_residue_ng, 6),
            }
        return data

    def _require_official_idle(self, command):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} {command} requires official_ops=True",
                                   "construct MicrovolumeUV with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"{command} is unavailable while {self.id} is {self._state}")

    def open_arm(self, *, now_s=None):
        self._require_official_idle("open_arm")
        self._time_s = self._check_time(now_s)
        self._arm_open = True
        return self.inspect()

    def close_arm(self, *, now_s=None):
        self._require_official_idle("close_arm")
        self._time_s = self._check_time(now_s)
        self._arm_open = False
        return self.inspect()

    def clean_pedestal(self, wipe_cycles=1, *, now_s=None):
        self._require_official_idle("clean_pedestal")
        now_s = self._check_time(now_s)
        max_cycles = _op("uv.pedestal_max_wipe_cycles")
        if type(wipe_cycles) is not int or not 1 <= wipe_cycles <= max_cycles:
            raise ValueError(f"wipe_cycles must be an integer between 1 and {max_cycles}")
        duration_s = wipe_cycles * _op("uv.pedestal_clean_duration_s")
        return self._start_job("clean_pedestal", now_s, duration_s, {"wipe_cycles": wipe_cycles})

    def check_pedestal(self, *, now_s=None):
        self._require_official_idle("check_pedestal")
        now_s = self._check_time(now_s)
        if self._arm_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} sampling arm is open",
                                   "call close_arm before check_pedestal")
        self._time_s = now_s
        self._pedestal_checked = True
        is_clean = max(self._pedestal_carryover.values(), default=0.0) <= _op("uv.pedestal_clean_threshold_od")
        return {"pedestal_clean": is_clean, "pedestal_checked": True,
                "status": "clean" if is_clean else "contaminated"}

    def cancel(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} cancel requires official_ops=True",
                                   "construct MicrovolumeUV with official_ops=True")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def measure_uv(self, wells, *, now_s=None):
        self._require_state(self.command)
        self._require_plate()
        if self.official_ops and self._arm_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} sampling arm is open",
                                   "call close_arm before measure_uv")
        if (not isinstance(wells, (list, tuple)) or not wells
                or any(not isinstance(name, str) or not WELL_NAME.fullmatch(name) for name in wells)
                or len(wells) != len(set(wells))):
            raise ValueError("UV measurement requires distinct plate wells")
        return self._start_job(self.command, self._check_time(now_s),
                               self.parameters["seconds_per_sample"] * len(wells), {"wells": tuple(wells)})

    start = measure_uv

    def blank_uv(self, well, *, now_s=None):
        self._require_state(self.blank_command)
        self._require_plate()
        if self.official_ops and self._arm_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} sampling arm is open",
                                   "call close_arm before blank_uv")
        if self.legacy_readout or not isinstance(well, str) or not WELL_NAME.fullmatch(well):
            raise ValueError("UV blank requires one buffer well")
        return self._start_job(self.blank_command, self._check_time(now_s),
                               self.parameters["seconds_per_sample"], {"wells": (well,)})

    def _deposit_pedestal_carryover(self, well, sample_ul):
        sample_signals = self._signals(well)
        sample_ng = concentration_ng_ul(well) * sample_ul
        decay = _op("uv.pedestal_carryover_decay")
        carry_frac = _op("uv.pedestal_carryover_fraction")
        updated = {}
        for nm in value("uv.spectral_wavelengths_nm"):
            val = self._pedestal_carryover.get(nm, 0.0) * decay + sample_signals.get(nm, 0.0) * carry_frac
            if val > 1e-9:
                updated[nm] = val
        self._pedestal_carryover = updated
        residue = self._pedestal_residue_ng * decay + sample_ng * carry_frac
        self._pedestal_residue_ng = residue if residue > 1e-9 else 0.0
        if max(updated.values(), default=0.0) > 1e-6 or self._pedestal_residue_ng > 1e-6:
            self._pedestal_clean = False
            self._pedestal_checked = False

    def _effect(self, job, elapsed_s, error):
        if job["command"] == "clean_pedestal":
            planned_s = max(1e-9, job["expected_finish_s"] - job["started_s"])
            frac = 0.0 if error else max(0.0, min(1.0, elapsed_s / planned_s))
            before_od = {nm: round(val, 6) for nm, val in self._pedestal_carryover.items()}
            before_ng = round(self._pedestal_residue_ng, 6)
            if frac >= 1.0 - 1e-6:
                self._pedestal_carryover = {}
                self._pedestal_residue_ng = 0.0
                self._pedestal_clean = True
            else:
                remain = max(0.0, 1.0 - frac)
                self._pedestal_carryover = {
                    nm: val * remain for nm, val in self._pedestal_carryover.items() if val * remain > 1e-9
                }
                residue = self._pedestal_residue_ng * remain
                self._pedestal_residue_ng = residue if residue > 1e-9 else 0.0
                self._pedestal_clean = not self._pedestal_carryover and self._pedestal_residue_ng <= 1e-9
            return (
                {"wipe_cycles": job["parameters"]["wipe_cycles"], "pedestal_clean": self._pedestal_clean,
                 "elapsed_s": round(elapsed_s, 3)},
                {"carryover_before_od": before_od,
                 "carryover_after_od": {nm: round(val, 6) for nm, val in self._pedestal_carryover.items()},
                 "residue_before_ng": before_ng, "residue_after_ng": round(self._pedestal_residue_ng, 6),
                 "clean_fraction": round(frac, 4)},
            )
        rows = []
        params = self.parameters
        sample_ul = params["sample_ul"]
        wells = job["parameters"]["wells"]
        planned_s = max(1e-9, job["expected_finish_s"] - job["started_s"])
        cancelled_early = self.official_ops and elapsed_s < planned_s - 1e-6
        if cancelled_early:
            per_sample_s = max(1e-9, params["seconds_per_sample"])
            wells_to_run = wells[:min(len(wells), int((elapsed_s + 1e-9) // per_sample_s))]
        else:
            wells_to_run = wells
        carryover_events = []
        for name in wells_to_run:
            well = self._plate.wells.get(name)
            if well is None or well.volume_ul - well.droplet_ul < sample_ul:
                rows.append({"well": name, "status": "insufficient_sample"})
                continue
            # The aliquot leaves at the mean composition: every component, dsDNA with its pre-migration arithmetic.
            fraction = sample_ul / well.volume_ul
            parts = dict(sample_state.split(well.components, fraction)[0])
            if DNA in well.components:
                legacy_concentration = well.amount(DNA) / well.volume_ul
                parts[DNA] = replace(well.components[DNA],
                                     amount=max(0.0, well.amount(DNA) - sample_ul * legacy_concentration))
            self._plate.wells[name] = replace(well, volume_ul=well.volume_ul - sample_ul,
                                              dye_nmol=well.dye_nmol * (1.0 - fraction),
                                              components=sample_state.components(parts))
            carryover = dict(self._pedestal_carryover) if self.official_ops else None
            if not self.legacy_readout:
                row = self._measure_current(well, blank=job["command"] == self.blank_command, carryover=carryover)
                rows.append({"well": name, **row})
                if self.official_ops:
                    if job["command"] == self.blank_command and row.get("status") == "ok":
                        self._blank_measured = True
                    carryover_events.append({"well": name,
                                             "applied_od": {nm: round(v, 6) for nm, v in carryover.items()}})
                    self._deposit_pedestal_carryover(well, sample_ul)
                continue
            if params.get("spectral_readout", False) or (
                    sample_types.DNA in well.components or sample_types.INHIBITOR in well.components):
                rows.append({"well": name, **self._spectral_measurement(well, carryover=carryover)})
                if self.official_ops:
                    carryover_events.append({"well": name,
                                             "applied_od": {nm: round(v, 6) for nm, v in carryover.items()}})
                    self._deposit_pedestal_carryover(well, sample_ul)
                continue
            peak = concentration_ng_ul(well) / params["dsDNA_factor"]
            carry_260 = carryover.get(260, 0.0) if carryover else 0.0
            carry_280 = carryover.get(280, 0.0) if carryover else 0.0
            a260 = self._absorbance(peak + carry_260)
            a280 = self._absorbance(peak / self._purity.get(name, params["default_purity"]) + carry_280)
            estimate = a260 * params["dsDNA_factor"]
            detected = estimate >= params["detection_limit"]
            digits = params["decimals"]
            rows.append({
                "well": name, "status": "ok" if detected else "below_detection",
                "a260": round(a260, digits), "a280": round(a280, digits),
                "concentration_ng_ul": round(estimate, digits) if detected else None,
                "a260_a280": round(a260 / a280, digits) if detected and a280 > 0 else None,
            })
            if self.official_ops:
                carryover_events.append({"well": name,
                                         "applied_od": {nm: round(v, 6) for nm, v in carryover.items()}})
                self._deposit_pedestal_carryover(well, sample_ul)
        result = {"sample_ul": sample_ul, "measurements": rows}
        if not self.legacy_readout:
            result.update(application=self.application, factor=self.conversion_factor(),
                          blank_applied=bool(self._blank_absorbance) and job["command"] != self.blank_command)
        hidden = (
            {"carryover_events": carryover_events,
             "pedestal_carryover_after_od": {nm: round(v, 6) for nm, v in self._pedestal_carryover.items()},
             "pedestal_residue_after_ng": round(self._pedestal_residue_ng, 6),
             "pedestal_clean": self._pedestal_clean,
             "wells_completed": len(wells_to_run),
             "cancelled_mid_measure": cancelled_early}
            if self.official_ops else {}
        )
        return result, hidden

    def conversion_factor(self):
        if self.factor is not None:
            return self.factor
        if self.application == "RNA":
            return value("uv.rna_factor")
        return self.parameters["dsDNA_factor"] if self.application == "dsDNA" else value("uv.protein_a280_factor")

    def _signals(self, well, *, legacy=False):
        wavelengths = value("uv.spectral_wavelengths_nm")
        dna_spectrum = sample_state.spectrum("uv_dsDNA")
        signals = {}
        for nm in wavelengths:
            terms = sample_state.absorbance_terms(well, nm)
            signals[nm] = dna_spectrum.at(nm) * concentration_ng_ul(well) + sum(
                (sample_state.LEGACY_UV_PROTEIN_SPECTRUM[nm] if legacy and name == "uv_protein_like" else coefficient)
                * concentration for name, coefficient, concentration in terms)
        return signals

    def _measure_current(self, well, *, blank, carryover=None):
        params = self.parameters
        signals = self._signals(well)
        if carryover:
            signals = {nm: sig + carryover.get(nm, 0.0) for nm, sig in signals.items()}
        limit = params["max_equivalent_od"]
        longest, shortest = params["long_path_mm"], params["short_path_mm"]
        # Wells holding a spectral component keep the pedestal noise model they had before this version.
        spectral = self.application == "RNA" or params.get("spectral_readout", False) or (
            sample_types.DNA in well.components or sample_types.INHIBITOR in well.components)
        # Select path from the pedestal detector response, then classify the final measurement.
        path = longest
        measured, saturated = self._measure_path(signals, path, spectral)
        if saturated:
            path = shortest
            measured, saturated = self._measure_path(signals, path, spectral)
        digits = params["decimals"]
        if blank:
            if not saturated:
                self._blank_absorbance = measured
            return {"status": "above_detection" if saturated else "ok", "path_length_mm": path,
                    **{f"a{nm}": round(signal, digits) for nm, signal in measured.items()}}
        corrected = {nm: max(0.0, signal - self._blank_absorbance.get(nm, 0.0))
                     for nm, signal in measured.items()}
        nucleic = self.application in ("dsDNA", "RNA")
        wavelength = 260 if nucleic else 280
        if self.application == "RNA":
            nominal_factor, minimum = value("uv.rna_factor"), value("uv.rna_detection_limit")
        elif nucleic:
            nominal_factor, minimum = params["dsDNA_factor"], params["detection_limit"]
        else:
            nominal_factor, minimum = value("uv.protein_a280_factor"), value("uv.protein_detection_limit")
        reported = corrected[wavelength] * self.conversion_factor()
        measured_amount = corrected[wavelength] * nominal_factor
        status = "above_detection" if saturated else "below_detection" if measured_amount < minimum else "ok"
        return {
            "status": status, "path_length_mm": path,
            **{f"a{nm}": round(min(signal, limit), digits) for nm, signal in corrected.items()},
            "concentration_ng_ul" if nucleic else "concentration_mg_ml": round(reported, digits) if status == "ok" else None,
            **{f"a260_a{nm}": round(corrected[260] / corrected[nm], digits)
               if status == "ok" and corrected[nm] > 0 else None for nm in (230, 280)},
        }

    def _measure_path(self, signals, path, spectral):
        params = self.parameters
        scale = path / 10.0
        ceiling = params["max_equivalent_od"] * params["short_path_mm"] / 10.0
        if spectral:
            measured = {nm: max(0.0, signal * scale + self._rng.gauss(
                0, max(params["pedestal_repeatability_od"], min(signal * scale, ceiling) * params["pedestal_repeatability_cv"])))
                        for nm, signal in signals.items()}
        else:
            measured = {nm: self._absorbance(signal) * scale for nm, signal in signals.items()}
        return {nm: min(signal, ceiling) / scale for nm, signal in measured.items()}, max(measured.values()) > ceiling + 1e-12

    def _spectral_measurement(self, well, *, carryover=None):
        params = self.parameters
        wavelengths = value("uv.spectral_wavelengths_nm")
        signals = self._signals(well, legacy=True)
        if carryover:
            signals = {nm: sig + carryover.get(nm, 0.0) for nm, sig in signals.items()}
        limit = params["max_equivalent_od"]
        longest, shortest = params["long_path_mm"], params["short_path_mm"]
        peak = max(signals.values())
        path = longest if peak <= limit * shortest / longest else shortest
        scale = path / 10.0  # normalized results refer to the 10 mm path
        physical_limit = limit * shortest / 10.0
        measured = {}
        for nm, signal in signals.items():
            physical = min(signal * scale, physical_limit)
            sd = max(params["pedestal_repeatability_od"], physical * params["pedestal_repeatability_cv"])
            measured[nm] = max(0.0, physical + self._rng.gauss(0, sd)) / scale
        status = "ok"
        if peak > limit:
            status = "above_detection"
        elif signals[260] * params["dsDNA_factor"] < params["detection_limit"]:
            status = "below_detection"
        digits = params["decimals"]
        detected = status == "ok"
        return {
            "status": status, "path_length_mm": path,
            **{f"a{nm}": round(measured[nm], digits) for nm in wavelengths},
            "concentration_ng_ul": round(measured[260] * params["dsDNA_factor"], digits) if detected else None,
            **{f"a260_a{nm}": round(measured[260] / measured[nm], digits) if detected and measured[nm] > 0 else None
               for nm in (230, 280)},
        }

    def _absorbance(self, signal):
        sd = (self.parameters["noise_floor_od"] ** 2 + (signal * self.parameters["noise_cv"]) ** 2) ** 0.5
        return max(0.0, signal + self._rng.gauss(0, sd))


def threshold_cycle(amount_ng, efficiency, noise=0.0, *, parameters=QPCR_DEFAULTS):
    """E is the fractional gain per cycle. None represents undetermined."""
    if not (isfinite(amount_ng) and amount_ng > 0 and isfinite(efficiency) and efficiency > 0):
        return None
    gap = log_threshold_amount(parameters) - log(amount_ng)
    if gap <= 0:
        return 0.0
    ct = gap / log1p(efficiency) + noise
    return max(0.0, ct) if ct <= parameters["cycle_limit"] else None


def log_threshold_amount(parameters):
    return (log(parameters["reference_amount_ng"])
            + parameters["ct_at_reference"] * log1p(value("qpcr.reference_efficiency")))


def _legacy_threshold_cycle(amount_ng, efficiency, noise, parameters):
    if not (isfinite(amount_ng) and amount_ng > 0 and isfinite(efficiency) and efficiency > 0):
        return None
    ct = (parameters["ct_at_reference"]
          - (log(amount_ng) - log(parameters["reference_amount_ng"])) / log1p(efficiency) + noise)
    return max(0.0, ct) if ct <= parameters["cycle_limit"] else None


def standard_curve(points, *, parameters=QPCR_DEFAULTS):
    """Fit Ct against log10 of the nominal starting amount."""
    undetermined = {"status": "undetermined", "slope": None, "intercept": None,
                    "efficiency": None, "r2": None, "points": len(points)}
    if (len(points) < parameters["min_curve_points"]
            or any(not isfinite(amount) or amount <= 0 or ct is None or not isfinite(ct) for amount, ct in points)
            or len({amount for amount, _ in points}) != len(points)):
        return undetermined
    x = [log10(amount) for amount, _ in points]
    y = [ct for _, ct in points]
    x_center, y_center = mean(x), mean(y)
    ss_x = sum((xi - x_center) ** 2 for xi in x)
    ss_y = sum((yi - y_center) ** 2 for yi in y)
    cross = sum((xi - x_center) * (yi - y_center) for xi, yi in zip(x, y, strict=True))
    if cross >= 0:
        return undetermined
    slope = cross / ss_x
    exponent = -1 / slope
    # A flat curve cannot yield a finite efficiency.
    if exponent >= log10(float_info.max):
        return undetermined
    digits = parameters["decimals"]
    return {"status": "ok", "slope": round(slope, digits), "intercept": round(y_center - slope * x_center, digits),
            "efficiency": round(10 ** exponent - 1, digits), "r2": round(cross ** 2 / (ss_x * ss_y), digits),
            "points": len(points)}


@dataclass(frozen=True)
class FluorescenceReaction:
    """Evaluator-side inputs for a synthetic optical trace, in RFU and fractional gain."""

    starting_rfu: float
    efficiency: float
    plateau_rfu: float | None = None
    melt_peaks: tuple = ()  # (center in °C, fluorescence lost in RFU)

    def __post_init__(self):
        if not isfinite(self.starting_rfu) or self.starting_rfu < 0:
            raise ValueError("Starting synthetic fluorescence must be finite and nonnegative")
        if not isfinite(self.efficiency) or self.efficiency < 0:
            raise ValueError("Synthetic fluorescence gain must be finite and nonnegative")
        if self.plateau_rfu is not None and (not isfinite(self.plateau_rfu) or self.plateau_rfu <= 0):
            raise ValueError("Synthetic fluorescence plateau must be finite and positive")
        if any(not isfinite(center) or not isfinite(amplitude) or amplitude < 0 for center, amplitude in self.melt_peaks):
            raise ValueError("Synthetic melt peaks require finite centers and nonnegative amplitudes")

    def trace(self, cycles, drift_rfu_per_cycle=0.0):
        signal = self.starting_rfu
        trace = []
        for cycle in range(cycles + 1):
            if self.plateau_rfu is not None:
                signal = min(signal, self.plateau_rfu)
            trace.append(signal + drift_rfu_per_cycle * cycle)
            signal *= 1 + self.efficiency
        return trace



def sample_reaction(well, base_efficiency, susceptibility, cycles):
    """Optical trace inputs for generic dsDNA template and its co-transferred inhibitor."""
    template = well.amount(sample_types.DNA) * well.property(sample_types.DNA, "integrity")
    initial = template * sample_types.parameter("dna.qpcr_rfu_per_ng")
    efficiency = sample_types.pcr_efficiency(well, base_efficiency, susceptibility)
    plateau = sample_types.parameter("dna.qpcr_plateau_rfu")
    endpoint = min(plateau, initial * (1.0 + efficiency) ** cycles)
    return FluorescenceReaction(initial, efficiency, plateau,
                                ((sample_types.parameter("dna.qpcr_melt_c"), endpoint),))


def trace_crossing(signal, threshold):
    """First upward threshold crossing, with log interpolation for positive adjacent samples."""
    if signal[0] >= threshold:
        return 0.0
    for cycle, (before, after) in enumerate(zip(signal, signal[1:])):
        if after >= threshold:
            if before <= 0:
                return cycle + (threshold - before) / (after - before)
            return cycle + log(threshold / before) / log(after / before)
    return None


def trace_baseline(control, window):
    """Fit an affine baseline to the no-template control over an inclusive cycle window."""
    if window is None:
        return [0.0] * len(control)
    start, stop = window
    x_center, y_center = (start + stop) / 2, mean(control[start:stop + 1])
    ss_x = sum((cycle - x_center) ** 2 for cycle in range(start, stop + 1))
    slope = sum((cycle - x_center) * (control[cycle] - y_center)
                for cycle in range(start, stop + 1)) / ss_x
    return [y_center + slope * (cycle - x_center) for cycle in range(len(control))]


def melt_curve(peaks, *, parameters=QPCR_DEFAULTS):
    """Sample the analytic negative derivative of a sum of decreasing logistic curves."""
    low, high, step = (parameters[key] for key in ("melt_min_c", "melt_max_c", "melt_step_c"))
    width = parameters["melt_width_c"]
    temperatures = [low + index * step for index in range(round((high - low) / step) + 1)]
    return temperatures, melt_derivative(peaks, temperatures, width)


def melt_derivative(peaks, temperatures, width):
    derivative = []
    for temperature in temperatures:
        z = [(exp(-abs(temperature - center) / width), amplitude) for center, amplitude in peaks]
        derivative.append(sum(amplitude * term / (width * (1 + term) ** 2) for term, amplitude in z))
    return derivative


@dataclass(frozen=True)
class ThermalCycle:
    cycling_hot_s: float
    anneal_c: float
    anneal_s: float
    extension_bp: float
    cool_s: float

    def can_amplify(self):
        return self.cycling_hot_s > 0 and self.anneal_s > 0 and self.extension_bp > 0

    def gain(self, efficiency, length_bp):
        excess = max(0.0, self.anneal_c - value("qpcr.primer_optimum_c"))
        binding = exp(-(excess / value("qpcr.hot_anneal_width_c")) ** 2)
        anneal = min(1.0, self.anneal_s / value("qpcr.anneal_hold_s"))
        denature = min(1.0, self.cycling_hot_s / value("qpcr.denature_hold_s"))
        extension = min(1.0, self.extension_bp / length_bp)
        return efficiency * binding * anneal * denature * extension

    def nonspecific_fraction(self):
        below = max(0.0, value("qpcr.primer_optimum_c") - self.anneal_c - value("qpcr.low_anneal_margin_c"))
        cool_excess = max(0.0, self.cool_s / value("qpcr.ramp_dimer_time_s") - 1.0)
        opportunity = (below / value("qpcr.low_anneal_scale_c")) ** 2 + cool_excess
        return -expm1(-opportunity)


@dataclass(frozen=True)
class ThermalCycleEvent:
    time_s: float
    profile: ThermalCycle | None
    plate_read: bool


@dataclass(frozen=True)
class ThermalRun:
    read_times_s: tuple
    melt_times_s: tuple
    melt_temperatures_c: tuple
    duration_s: float
    initial_hot_s: float
    read_cycle: ThermalCycle
    cycle_events: tuple

    def activation(self, cycle):
        initial = min(1.0, self.initial_hot_s / value("qpcr.activation_s"))
        return 1.0 - (1.0 - initial) * exp(-(cycle - 1) / value("qpcr.activation_cycles"))


def cycle_profile(steps, hot_c, average_rate):
    """Use the coolest post-denaturation hold and the extension holds that follow."""
    last_hot = max((index for index, step in enumerate(steps) if step["temperature"] >= hot_c), default=-1)
    post_hot = steps[last_hot + 1:] or steps[-1:]
    anneal_index = min(range(len(post_hot)), key=lambda index: post_hot[index]["temperature"])
    anneal = post_hot[anneal_index]
    cycling_hot = sum(step["hold_seconds"] for step in steps if step["temperature"] >= hot_c)
    extension = value("qpcr.extension_rate_bp_s") * sum(
        step["hold_seconds"] * exp(-((step["temperature"] - value("qpcr.extension_reference_c"))
                                    / value("qpcr.extension_width_c")) ** 2)
        for step in post_hot[anneal_index:] if step["temperature"] < hot_c
    )
    previous = steps[(len(steps) - len(post_hot) + anneal_index - 1) % len(steps)]
    cool_s = max(0.0, previous["temperature"] - anneal["temperature"]) / anneal.get("rate", average_rate)
    return ThermalCycle(cycling_hot, anneal["temperature"], anneal["hold_seconds"], extension, cool_s)


def thermal_run(protocol, specifications, *, amplify_non_read_cycles=False):
    """Compile the normalized program into optical acquisition times and block exposures."""
    block_c = value("qpcr.start_temperature_c")
    now_s = 0.0
    average_rate = specifications["average_ramp_rate_c_s"]
    scan_s = specifications["scan_single_channel_s"]
    hot_c = value("qpcr.denature_min_c")
    initial_hot_s = 0.0
    read_times, melt_times, melt_temperatures, cycle_events = [], [], [], []

    def move(target_c, hold_s, rate):
        nonlocal block_c, now_s
        ramp_s = abs(target_c - block_c) / rate
        now_s += ramp_s + hold_s
        block_c = target_c
        return ramp_s

    for stage in protocol["stages"]:
        steps = stage["steps"]
        read_index = next((index for index, step in enumerate(steps) if step.get("plate_read")), None)
        if read_index is not None:
            # Each interval between reads includes the tail of the previous repeat.
            ordered = steps[read_index + 1:] + steps[:read_index + 1]
            read_cycle = cycle_profile(ordered, hot_c, average_rate)
            first_cycle = (cycle_profile(steps[:read_index + 1], hot_c, average_rate)
                           if amplify_non_read_cycles and read_index < len(steps) - 1 else read_cycle)
            non_read_cycle = None
        else:
            profile = cycle_profile(steps, hot_c, average_rate) if amplify_non_read_cycles else None
            non_read_cycle = profile if profile is not None and profile.can_amplify() else None
        for repeat in range(stage["repeats"]):
            for step in steps:
                temperature, hold = step["temperature"], step["hold_seconds"]
                move(temperature, hold, step.get("rate", average_rate))
                if (not read_times and not cycle_events and read_index is None
                        and non_read_cycle is None and temperature >= hot_c):
                    initial_hot_s += hold
                if step.get("plate_read"):
                    now_s += scan_s
                    read_times.append(now_s)
                    if amplify_non_read_cycles:
                        profile = read_cycle if repeat else first_cycle
                        cycle_events.append(ThermalCycleEvent(now_s, profile if profile.can_amplify() else None, True))
            if non_read_cycle is not None:
                cycle_events.append(ThermalCycleEvent(now_s, non_read_cycle, False))
    if melt := protocol.get("melt"):
        low, high, increment = (melt[name] for name in ("start_temperature", "end_temperature", "increment"))
        count = int((high - low) / increment + 1e-9)
        melt_temperatures = [round(low + index * increment, 9) for index in range(count + 1)]
        for temperature in melt_temperatures:
            move(temperature, melt["hold_seconds"], melt.get("rate", average_rate))
            now_s += scan_s
            melt_times.append(now_s)
    return ThermalRun(tuple(read_times), tuple(melt_times), tuple(melt_temperatures), now_s,
                      initial_hot_s, read_cycle, tuple(cycle_events))


class RealTimePCR(PlateDevice):
    """Read Ct from abstract reaction aliquots. Job views expose Ct and the nominal curve."""

    key = "qpcr_cycler"
    job_id_prefix = "sim_realtime_pcr"
    command = "run_qpcr"

    def __init__(self, asset, instance=None, *, seed=0, faults=None, legacy_readout=False, melt=None,
                 amplify_non_read_cycles=False, official_ops=False):
        super().__init__(asset, instance, seed=seed, faults=faults, official_ops=official_ops)
        self.legacy_readout = legacy_readout
        self.amplify_non_read_cycles = amplify_non_read_cycles
        self.default_protocol = deepcopy(asset["settings"]["protocol"]["default"])
        if melt is not None:
            self.default_protocol["melt"] = deepcopy(melt)
        self.protocol = deepcopy(self.default_protocol)
        self._specifications = asset["specifications"]
        self._acquisitions = {}
        self._thermal_runs = {}
        if self.official_ops:
            self._lid_open = False
            self._lid_temperature_c = float(_op("qpcr.lid_ambient_c"))
            self._lid_preheated = False
            self._optics_verified = False
            self._lid_seal_checked = False
            self._optics_drift_rfu = float(_op("qpcr.unverified_optics_drift_rfu"))
            self._optics_ct_bias = float(_op("qpcr.unverified_optics_ct_bias"))

    def _extra_view(self):
        if not self.official_ops:
            return {}
        return {
            "lid_open": self._lid_open,
            "lid_preheated": self._lid_preheated,
            "lid_temperature_c": round(self._lid_temperature_c, 2),
            "optics_verified": self._optics_verified,
            "lid_seal_checked": self._lid_seal_checked,
        }

    def truth(self):
        out = super().truth()
        if self.official_ops:
            out["official_ops"] = {
                "lid_temperature_c": round(self._lid_temperature_c, 3),
                "lid_preheated": self._lid_preheated,
                "lid_deficit": round(self._lid_deficit(), 4),
                "optics_verified": self._optics_verified,
                "optics_drift_rfu": round(self._optics_drift_rfu, 6),
                "optics_ct_bias": round(self._optics_ct_bias, 6),
                "lid_seal_checked": self._lid_seal_checked,
            }
        return out

    def truth(self):
        data = super().truth()
        if self.official_ops:
            data["official_ops"] = {
                "lid_deficit": round(self._lid_deficit(), 4),
                "optics_drift_rfu": round(0.0 if self._optics_verified else self._optics_drift_rfu, 6),
                "optics_ct_bias": round(0.0 if self._optics_verified else self._optics_ct_bias, 6),
            }
        return data

    def load_plate(self, plate):
        out = super().load_plate(plate)
        if self.official_ops:
            self._lid_seal_checked = False
            return self.inspect()
        return out

    def unload_plate(self):
        plate = super().unload_plate()
        if self.official_ops:
            self._lid_seal_checked = False
        return plate

    def _require_official_idle(self, command):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} {command} requires official_ops=True",
                                   "construct RealTimePCR with official_ops=True")
        if self._state != "idle":
            raise OfficialOpsError("DeviceBusy" if self._state == "running" else "DeviceFaulted",
                                   f"{command} is unavailable while {self.id} is {self._state}")

    @_OfficialOnlyMethod
    def open_lid(self, *, now_s=None):
        self._require_official_idle("open_lid")
        self._time_s = self._check_time(now_s)
        self._lid_open = True
        self._lid_seal_checked = False
        return self.inspect()

    @_OfficialOnlyMethod
    def close_lid(self, *, now_s=None):
        self._require_official_idle("close_lid")
        self._time_s = self._check_time(now_s)
        self._lid_open = False
        return self.inspect()

    def preheat_lid(self, target_temperature_c=None, *, now_s=None):
        self._require_official_idle("preheat_lid")
        now_s = self._check_time(now_s)
        if self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before preheat_lid")
        raw_target = _op("qpcr.lid_default_target_c") if target_temperature_c is None else target_temperature_c
        min_lid = float(self._specifications.get("min_lid_temperature_c", 30.0))
        max_lid = float(self._specifications.get("max_lid_temperature_c", 110.0))
        target = _finite_bound(raw_target, "target_temperature_c", minimum=min_lid, maximum=max_lid)
        rate = _op("qpcr.lid_ramp_rate_c_s")
        delta = abs(target - self._lid_temperature_c)
        duration_s = delta / rate if delta > 0 else 1.0
        return self._start_job("preheat_lid", now_s, duration_s,
                               {"target_temperature_c": target,
                                "start_temperature_c": round(self._lid_temperature_c, 3)})

    def verify_optics(self, *, now_s=None):
        self._require_official_idle("verify_optics")
        now_s = self._check_time(now_s)
        if self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before verify_optics")
        duration_s = _op("qpcr.unverified_optics_duration_s")
        return self._start_job("verify_optics", now_s, duration_s, {"duration_s": duration_s})

    def check_lid_seal(self, *, now_s=None):
        self._require_official_idle("check_lid_seal")
        now_s = self._check_time(now_s)
        if self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before check_lid_seal")
        if self._plate is None:
            raise OfficialOpsError("CarrierMissing", f"{self.id} has no plate loaded",
                                   "load a plate before check_lid_seal")
        self._require_plate()
        self._time_s = now_s
        sealed = public_seal(self._plate.seal) == "sealed"
        self._lid_seal_checked = sealed
        return {"plate_id": getattr(self._plate, "id", None), "plate_seal": public_seal(self._plate.seal),
                "lid_seal_checked": sealed}

    def cancel(self, *, now_s=None):
        if not self.official_ops:
            raise OfficialOpsError("CommandRejected", f"{self.id} cancel requires official_ops=True",
                                   "construct RealTimePCR with official_ops=True")
        if self._state != "running" or self._active is None:
            raise OfficialOpsError("NoActiveJob", f"{self.id} has no running job")
        now_s = self._check_time(now_s)
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._finish(self._jobs[job_id], now_s, status="cancelled")
        return deepcopy(self._jobs[job_id])

    def _lid_deficit(self):
        min_preheated = _op("qpcr.lid_min_preheated_c")
        if self._lid_preheated or self._lid_temperature_c >= min_preheated - 1e-6:
            return 0.0
        ambient = _op("qpcr.lid_ambient_c")
        return max(0.0, min(1.0, (min_preheated - self._lid_temperature_c) / max(1e-9, min_preheated - ambient)))

    def _apply_lid_evaporation(self, lid_deficit, run_fraction):
        if self._plate is None or lid_deficit <= 0.0 or run_fraction <= 0.0:
            return {}, 0.0
        multiplier = 1.0 if self._plate.seal == "sealed" else _op("qpcr.unsealed_evap_multiplier")
        evap_frac = min(0.85, _op("qpcr.unheated_lid_evap_fraction") * lid_deficit * run_fraction * multiplier)
        if evap_frac <= 0.0:
            return {}, 0.0
        by_well = {}
        total = 0.0
        for name in sorted(self._plate.wells):
            well = self._plate.wells[name]
            available = max(0.0, well.volume_ul - well.droplet_ul)
            if available <= 0.0:
                continue
            lost = available * evap_frac
            if lost <= 0.0:
                continue
            self._plate.wells[name] = replace(well, volume_ul=well.volume_ul - lost)
            by_well[name] = round(lost, 6)
            total += lost
        self._ledger["evaporated_ul"] += total
        return by_well, total

    def check_reaction_fill(self, nominal_volume_ul, block_max_volume=None):
        limit = block_max_volume if block_max_volume is not None else self.parameters.get("block_max_volume")
        if limit is not None and (not isfinite(limit) or limit <= 0):
            raise ValueError("qPCR block_max_volume must be positive and finite")
        if limit is not None and nominal_volume_ul is None:
            raise ValueError("Provide nominal qPCR reaction volume for the block fill check")
        if nominal_volume_ul is not None and (not isfinite(nominal_volume_ul) or nominal_volume_ul <= 0):
            raise ValueError("Nominal qPCR reaction volume must be positive and finite")
        if limit is not None and nominal_volume_ul > limit:
            raise ValueError("Nominal qPCR reaction volume exceeds block_max_volume")

    def run_qpcr(self, reactions, *, panel, standards=None, replicates=1, now_s=None,
                 nominal_volume_ul=None, block_max_volume=None, trace_control=None,
                 baseline_window=None, threshold_rfu=None, drift_rfu_per_cycle=0.0,
                 amplicon_lengths=None):
        self._require_state(self.command)
        self._require_plate()
        if self.official_ops and self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before run_qpcr")
        if type(replicates) is not int or replicates < 1:
            raise ValueError("qPCR requires a positive replicate count")
        self.check_reaction_fill(nominal_volume_ul, block_max_volume)
        trace_mode = trace_control is not None
        public_parameters = {"panel": panel, "replicates": replicates}
        if trace_mode:
            if (replicates != 1 or not all(isinstance(reaction, FluorescenceReaction) for reaction in reactions.values())
                    or trace_control not in reactions or reactions[trace_control].starting_rfu != 0):
                raise ValueError("Synthetic qPCR traces require one acquisition and a no-template control")
            if not isfinite(drift_rfu_per_cycle):
                raise ValueError("Synthetic baseline drift must be finite")
            if self.legacy_readout and "threshold_rfu" in self.parameters:
                threshold_rfu = self.parameters["threshold_rfu"] or None
        duration_s = self.parameters["seconds_per_run"]
        compiled = None
        if not self.legacy_readout:
            compiled = thermal_run(self.protocol, self._specifications,
                                   amplify_non_read_cycles=self.amplify_non_read_cycles)
            duration_s = compiled.duration_s
            lengths = dict(amplicon_lengths or {})
            if any(key not in reactions or not isfinite(length) or length <= 0 for key, length in lengths.items()):
                raise ValueError("qPCR amplicon lengths must be positive and name prepared reactions")
            if not trace_mode and threshold_rfu is None:
                threshold_rfu = value("qpcr.template_threshold_rfu")
        cycles = len(compiled.read_times_s) if compiled else self.parameters["cycle_limit"]
        self._check_analysis(baseline_window, threshold_rfu, cycles)
        if trace_mode or compiled:
            public_parameters.update(baseline_window=list(baseline_window) if baseline_window else None,
                                     threshold_rfu=threshold_rfu)
        job_id = self._start_job(self.command, self._check_time(now_s), duration_s, public_parameters)
        self._truth[job_id].update(reactions=dict(reactions), standards=dict(standards or {}))
        if trace_mode:
            self._truth[job_id].update(trace_control=trace_control, drift_rfu_per_cycle=drift_rfu_per_cycle)
        if compiled:
            self._thermal_runs[job_id] = compiled
            self._truth[job_id]["amplicon_lengths"] = lengths
        return job_id

    start = run_qpcr

    @staticmethod
    def _check_analysis(window, threshold, cycles):
        if window is not None and (not isinstance(window, (tuple, list)) or len(window) != 2
                                   or any(type(cycle) is not int for cycle in window)
                                   or not 0 <= window[0] < window[1] <= cycles):
            raise ValueError("qPCR baseline window needs two increasing cycles within the acquired data")
        if threshold is not None and (not isfinite(threshold) or threshold <= 0):
            raise ValueError("qPCR threshold must be positive and finite")

    def stop_run(self, *, now_s=None):
        return self._stop("stop_run", now_s)

    def analyze(self, job_id, *, baseline_window=None, threshold_rfu=None):
        """Calculate a new crossing and standard curve from an already acquired job."""
        job = self.job_result(job_id)
        ledger = self._truth[job_id]
        acquisition = self._acquisitions.get(job_id)
        allowed = ("completed", "stopped", "cancelled") if self.official_ops else ("completed", "stopped")
        if job["status"] not in allowed or not acquisition:
            raise ValueError("qPCR analysis requires a finished job with fluorescence data")
        cycles = acquisition["cycles"]
        self._check_analysis(baseline_window, threshold_rfu, cycles)
        return self._analyze(job, ledger, acquisition, baseline_window, threshold_rfu)

    def run_sample_qpcr(self, wells, *, control_well, base_efficiency, susceptibility=1.0,
                        now_s=None, nominal_volume_ul=None):
        """Read a block of synthetic templates directly from the loaded workcell plate."""
        self._require_plate()
        if self.official_ops and self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before run_sample_qpcr")
        if (not wells or len(set(wells)) != len(wells) or control_well in wells
                or any(not WELL_NAME.fullmatch(name) for name in (*wells, control_well))):
            raise ValueError("Sample qPCR requires distinct sample and control wells")
        if not isfinite(base_efficiency) or not 0 < base_efficiency <= 1:
            raise ValueError("Sample qPCR efficiency must be in (0, 1]")
        if not isfinite(susceptibility) or susceptibility < 0:
            raise ValueError("Reagent susceptibility must be nonnegative")
        control = (control_well, "template")
        if any(name not in self._plate.wells for name in wells):
            raise ValueError("Sample qPCR requires loaded sample wells")
        if control_well not in self._plate.wells or any(
                self._plate.wells[control_well].amount(name) for name in (DNA, sample_types.DNA)):
            raise ValueError("Sample qPCR requires a loaded no-template control")
        self.check_reaction_fill(nominal_volume_ul)
        now_s = self._check_time(now_s)
        with self._sync_clock(now_s):
            reactions = {(name, "template"): sample_reaction(self._plate.wells[name], base_efficiency, susceptibility,
                                                           self.parameters["cycle_limit"]) for name in wells}
        reactions[control] = FluorescenceReaction(0.0, 0.0)
        return self.run_qpcr(reactions, panel="sample", now_s=now_s, nominal_volume_ul=nominal_volume_ul,
                             trace_control=control)

    def run_template_qpcr(self, targets, *, template, panel, standards=None, replicates=1, now_s=None,
                          nominal_volume_ul=None, baseline_window=None, threshold_rfu=None):
        """Read each (well, assay) template and its efficiency from the loaded plate's sample state.

        ``template(well, assay)`` returns (template amount, per-cycle efficiency), for example
        rna_workflow.qpcr_reaction (RNA plan R5: reporter cDNA plus genomic-DNA locus copies, residue
        inhibition). ``standards`` maps (well, assay) to nominal amounts in the same units. The run itself is
        ``run_qpcr``: the clock is synchronised first so the template is the state at the start of the run."""
        self._require_state(self.command)
        self._require_plate()
        if self.official_ops and self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before run_template_qpcr")
        if not targets or len(set(targets)) != len(targets) or any(
                not isinstance(key, tuple) or len(key) != 2 or key[0] not in self._plate.wells for key in targets):
            raise ValueError("Template qPCR needs distinct (well, assay) pairs of loaded wells")
        now_s = self._check_time(now_s)
        with self._sync_clock(now_s):
            reactions = {key: template(self._plate.wells[key[0]], key[1]) for key in targets}
        return self.run_qpcr(reactions, panel=panel, standards=standards, replicates=replicates, now_s=now_s,
                             nominal_volume_ul=nominal_volume_ul, baseline_window=baseline_window,
                             threshold_rfu=threshold_rfu)

    def run_fragment_qc(self, targets_by_well, *, now_s=None):
        """Run one synthetic length-sensitive reaction per prepared well."""
        self._require_state(self.command)
        self._require_plate()
        if self.official_ops and self._lid_open:
            raise OfficialOpsError("AccessOpen", f"{self.id} heated lid is open",
                                   "call close_lid before run_fragment_qc")
        if not targets_by_well:
            raise ValueError("Fragment QC requires at least one prepared reaction")
        reactions = {}
        largest_volume_ul = 0.0
        for name, length_bp in targets_by_well.items():
            well = self._plate.wells.get(name)
            if (not isinstance(name, str) or not WELL_NAME.fullmatch(name)
                    or well is None or well.volume_ul <= 0 or well.droplet_ul or well.inhomogeneity or well.strata
                    or not well.amount(molecular.FRAGMENTED_DNA) or well.amount(DNA)):
                raise ValueError("Fragment QC requires homogeneous wells with the synthetic length standard")
            reactions[(name, f"{length_bp} bp")] = (molecular.intact_dna_ng(well, length_bp), 1.0)
            largest_volume_ul = max(largest_volume_ul, well.volume_ul)
        return self.run_qpcr(reactions, panel="fragment_length_qc", nominal_volume_ul=largest_volume_ul, now_s=now_s,
                             amplicon_lengths={(name, f"{length} bp"): length for name, length in targets_by_well.items()})

    def _effect(self, job, elapsed_s, error):
        if job["command"] == "preheat_lid":
            target = job["parameters"]["target_temperature_c"]
            rate = _op("qpcr.lid_ramp_rate_c_s")
            step = min(abs(target - self._lid_temperature_c), max(0.0, elapsed_s) * rate)
            direction = 1.0 if target >= self._lid_temperature_c else -1.0
            self._lid_temperature_c = round(self._lid_temperature_c + direction * step, 3)
            self._lid_preheated = self._lid_temperature_c >= _op("qpcr.lid_min_preheated_c") - 1e-6
            return (
                {"lid_temperature_c": round(self._lid_temperature_c, 2), "lid_preheated": self._lid_preheated,
                 "target_temperature_c": target, "elapsed_s": round(elapsed_s, 3)},
                {"lid_temperature_c": self._lid_temperature_c, "lid_preheated": self._lid_preheated},
            )
        if job["command"] == "verify_optics":
            planned_s = max(1e-9, job["expected_finish_s"] - job["started_s"])
            frac = 0.0 if error else max(0.0, min(1.0, elapsed_s / planned_s))
            if frac >= 1.0 - 1e-6:
                self._optics_verified = True
                self._optics_drift_rfu = 0.0
                self._optics_ct_bias = 0.0
            else:
                remain = max(0.0, 1.0 - frac)
                self._optics_drift_rfu *= remain
                self._optics_ct_bias *= remain
                self._optics_verified = False
            return (
                {"optics_verified": self._optics_verified, "elapsed_s": round(elapsed_s, 3)},
                {"optics_verified": self._optics_verified,
                 "optics_drift_rfu": round(self._optics_drift_rfu, 6),
                 "optics_ct_bias": round(self._optics_ct_bias, 6)},
            )
        ledger = self._truth[job["job_id"]]
        eff_penalty = 0.0
        optics_drift = 0.0
        optics_ct_bias = 0.0
        lid_deficit = 0.0
        hidden = {}
        if self.official_ops:
            lid_deficit = self._lid_deficit()
            planned_s = max(1e-9, job["expected_finish_s"] - job["started_s"])
            run_fraction = max(0.0, min(1.0, elapsed_s / planned_s))
            evap_by_well, total_evap_ul = self._apply_lid_evaporation(lid_deficit, run_fraction)
            eff_penalty = _op("qpcr.unheated_lid_efficiency_penalty") * lid_deficit
            optics_drift = 0.0 if self._optics_verified else self._optics_drift_rfu
            optics_ct_bias = 0.0 if self._optics_verified else self._optics_ct_bias
            hidden = {
                "lid_preheated": self._lid_preheated,
                "lid_temperature_c": round(self._lid_temperature_c, 2),
                "lid_deficit": round(lid_deficit, 4),
                "efficiency_penalty": round(eff_penalty, 4),
                "evaporated_by_well_ul": evap_by_well,
                "total_evaporated_ul": round(total_evap_ul, 6),
                "optics_verified": self._optics_verified,
                "optics_drift_rfu": round(optics_drift, 6),
                "optics_ct_bias": round(optics_ct_bias, 6),
                "lid_seal_checked": self._lid_seal_checked,
                "run_fraction": round(run_fraction, 4),
            }
        if compiled := self._thermal_runs.pop(job["job_id"], None):
            cycles = bisect_right(compiled.read_times_s, elapsed_s + 1e-9)
            melt_steps = bisect_right(compiled.melt_times_s, elapsed_s + 1e-9)
            settings = job["parameters"]
            if cycles == 0:
                return {"panel": settings["panel"], "measurements": [], "cycles_completed": 0}, hidden
            acquisition = self._acquire(compiled, ledger, cycles, melt_steps, settings["replicates"], elapsed_s,
                                        eff_penalty=eff_penalty, optics_drift=optics_drift,
                                        optics_ct_bias=optics_ct_bias)
            self._acquisitions[job["job_id"]] = acquisition
            window = settings["baseline_window"]
            if window is not None and window[1] > cycles:
                window = None
            return self._analyze(job, ledger, acquisition, window, settings["threshold_rfu"]), hidden
        if "trace_control" in ledger:
            return self._trace_result(job, ledger, eff_penalty=eff_penalty, optics_drift=optics_drift), hidden
        replicates = job["parameters"]["replicates"]
        cycles, rows = {}, []
        params = self.parameters
        digits = params["decimals"]
        ct_shift = (_op("qpcr.unheated_lid_ct_shift_cycles") * lid_deficit + optics_ct_bias) if self.official_ops else 0.0
        for key, (amount, efficiency) in ledger["reactions"].items():
            eff_used = max(0.05, efficiency - eff_penalty) if eff_penalty > 0 else efficiency
            readings = []
            for _ in range(replicates):
                est = _legacy_threshold_cycle(amount, eff_used, self._rng.gauss(0, params["ct_noise_sd"]), params)
                if est is not None and ct_shift > 0:
                    est = est + ct_shift if est + ct_shift <= params["cycle_limit"] else None
                readings.append(est)
            ct = None if None in readings else mean(readings)
            cycles[key] = ct
            well, target = key
            row = {"well": well, "target": target, "status": "ok" if ct is not None else "undetermined",
                   "ct": round(ct, digits) if ct is not None else None}
            if replicates > 1:
                row["replicate_ct"] = [round(estimate, digits) if estimate is not None else None
                                       for estimate in readings]
            rows.append(row)
        result = {"panel": job["parameters"]["panel"], "measurements": rows}
        if ledger["standards"]:
            result["standard_curve"] = standard_curve(
                [(amount, cycles[key]) for key, amount in ledger["standards"].items()], parameters=params)
        return result, hidden

    def _acquire(self, run, ledger, cycles, melt_steps, replicates, elapsed_s, *,
                 eff_penalty=0.0, optics_drift=0.0, optics_ct_bias=0.0):
        params = self.parameters
        temperatures = run.melt_temperatures_c[:melt_steps]
        raw, melts = {}, {}
        events = ([(event.profile, event.plate_read) for event in run.cycle_events if event.time_s <= elapsed_s + 1e-9]
                  if run.cycle_events else [(run.read_cycle, True)] * cycles)
        profiles = dict.fromkeys(profile for profile, _ in events if profile is not None)
        specificity = {profile: profile.nonspecific_fraction() for profile in profiles}
        # The existing model seeds nonspecific product once. In a mixed program the first
        # completed cycle with a nonspecific opportunity supplies that seed.
        seed_at = next((i for i, (profile, _) in enumerate(events) if specificity.get(profile, 0.0)), 0)
        nonspecific = specificity.get(events[seed_at][0], 0.0)
        dimer_seed = value("qpcr.dimer_initial_rfu") * nonspecific
        dimer_gain = {profile: profile.gain(value("qpcr.dimer_gain"), value("qpcr.dimer_bp")) for profile in profiles}
        dimer = [0.0 if seed_at else dimer_seed]
        dimer_plateau = value("qpcr.dimer_plateau_rfu")
        amplifying = 0
        activations = []
        for index, (profile, _) in enumerate(events):
            product = dimer_seed if index == seed_at else dimer[-1]
            activation = 0.0
            if profile is not None:
                amplifying += 1
                activation = run.activation(amplifying)
                product = min(dimer_plateau, product * (1 + dimer_gain[profile] * activation))
            dimer.append(product)
            activations.append(activation)
        noise = params["ct_noise_sd"]
        rfu_per_ng = value("qpcr.template_threshold_rfu") * exp(-log_threshold_amount(params))
        drift = ledger.get("drift_rfu_per_cycle", 0.0) + optics_drift
        for key, reaction in ledger["reactions"].items():
            readings, derivatives = [], []
            length = ledger["amplicon_lengths"].get(key, value("qpcr.amplicon_bp"))
            for _ in range(replicates):
                if isinstance(reaction, FluorescenceReaction):
                    starting, efficiency, plateau = reaction.starting_rfu, reaction.efficiency, reaction.plateau_rfu
                else:
                    amount, efficiency = reaction
                    starting = max(0.0, amount) * rfu_per_ng
                    plateau = value("qpcr.template_plateau_rfu")
                effective_eff = max(0.0, efficiency - eff_penalty) if eff_penalty > 0 else efficiency
                gains = {profile: profile.gain(effective_eff, length) for profile in profiles}
                if not isinstance(reaction, FluorescenceReaction):
                    jitter = self._rng.gauss(0, noise)
                    if starting < value("qpcr.template_threshold_rfu"):
                        gain = run.read_cycle.gain(effective_eff, length)
                        starting *= exp(-log1p(gain) * jitter)
                if optics_ct_bias > 0 and starting > 0:
                    gain_bias = run.read_cycle.gain(effective_eff, length) if not isinstance(reaction, FluorescenceReaction) else effective_eff
                    if gain_bias > 0:
                        starting *= exp(-log1p(gain_bias) * optics_ct_bias)
                template = starting
                off_target_seed = starting * nonspecific * value("qpcr.off_target_fraction")
                off_target = 0.0 if seed_at else off_target_seed
                trace = []
                for index, ((profile, plate_read), activation) in enumerate(zip(events, activations, strict=True)):
                    if plate_read and not trace:
                        # Cycle zero is a synthetic baseline before the first read cycle's gain.
                        signal = min(template, plateau) if plateau is not None else template
                        trace.append(signal + dimer[index] + off_target)
                    if index == seed_at:
                        off_target = off_target_seed
                    if profile is not None:
                        factor = 1.0 + gains[profile] * activation
                        template *= factor
                        off_target = min(dimer_plateau, off_target * factor)
                    if plate_read:
                        signal = min(template, plateau) if plateau is not None else template
                        trace.append(signal + dimer[index + 1] + off_target + drift * len(trace))
                readings.append(trace)
                if temperatures:
                    if isinstance(reaction, FluorescenceReaction):
                        # The optical fixture has explicit reference bands; short cycles reduce acquired product.
                        endpoint = min(1.0, template / max(starting * (1 + effective_eff) ** cycles, float_info.min))
                        peaks = tuple((center, amplitude * endpoint) for center, amplitude in reaction.melt_peaks)
                    else:
                        peaks = ((value("qpcr.target_melt_c"), min(template, plateau)),)
                    peaks += ((value("qpcr.dimer_melt_c"), dimer[-1]), (value("qpcr.off_target_melt_c"), off_target))
                    derivatives.append(melt_derivative(peaks, temperatures, params["melt_width_c"]))
            raw[key] = readings
            if temperatures:
                melts[key] = [mean(column) for column in zip(*derivatives, strict=True)]
        return {"cycles": cycles, "raw_traces": raw, "melt_temperatures": temperatures, "melt_derivatives": melts}

    def _analyze(self, job, ledger, acquisition, window, threshold):
        params = self.parameters
        digits = params["decimals"]
        traces = acquisition["raw_traces"]
        control_key = ledger.get("trace_control")
        # On synthetic optical plates a shared control estimates detector drift. Other plates
        # can fit a separate baseline to each reaction's early cycles.
        control = traces[control_key][0] if control_key is not None else None
        background = trace_baseline(control, window) if control is not None else None
        if threshold is None:
            threshold = params["auto_threshold_floor_rfu"]
            if control is not None:
                start, stop = window or (0, len(control) - 1)
                residuals = [control[cycle] - background[cycle] for cycle in range(start, stop + 1)]
                threshold = max(threshold, params["auto_threshold_sd"] * pstdev(residuals))
        cycles, rows = {}, []
        for (well, target), replicates in traces.items():
            corrected = []
            for raw in replicates:
                baseline = background if background is not None else trace_baseline(raw, window)
                corrected.append([reading - offset for reading, offset in zip(raw, baseline, strict=True)])
            estimates = [trace_crossing(trace, threshold) for trace in corrected]
            ct = None if None in estimates else mean(estimates)
            cycles[well, target] = ct
            row = {"well": well, "target": target, "status": "ok" if ct is not None else "undetermined",
                   "ct": round(ct, digits) if ct is not None else None,
                   "raw_rfu": [round(mean(column), digits) for column in zip(*replicates, strict=True)],
                   "corrected_rfu": [round(mean(column), digits) for column in zip(*corrected, strict=True)]}
            if len(estimates) > 1:
                row["replicate_ct"] = [round(ct, digits) if ct is not None else None for ct in estimates]
            if (well, target) in acquisition["melt_derivatives"]:
                row["melt_curve"] = {
                    "temperature_c": list(acquisition["melt_temperatures"]),
                    "negative_derivative": [round(y, digits) for y in acquisition["melt_derivatives"][well, target]],
                }
            rows.append(row)
        result = {"panel": job["parameters"]["panel"], "threshold_rfu": round(threshold, digits),
                  "baseline_window": list(window) if window is not None else None,
                  "cycles_completed": acquisition["cycles"], "measurements": rows}
        if ledger["standards"]:
            curve = standard_curve([(amount, cycles[key]) for key, amount in ledger["standards"].items()],
                                   parameters=params)
            efficiency = curve["efficiency"]
            curve["efficiency_in_range"] = (
                efficiency is not None and params["min_curve_efficiency"] <= efficiency <= params["max_curve_efficiency"]
            )
            result["standard_curve"] = curve
        return result

    def _trace_result(self, job, ledger, *, eff_penalty=0.0, optics_drift=0.0):
        params, settings = self.parameters, job["parameters"]
        digits = params["decimals"]
        total_drift = ledger["drift_rfu_per_cycle"] + optics_drift
        traces = {}
        for key, reaction in ledger["reactions"].items():
            if eff_penalty > 0 and reaction.efficiency > 0:
                degraded = replace(reaction, efficiency=max(0.0, reaction.efficiency - eff_penalty))
                traces[key] = degraded.trace(params["cycle_limit"], total_drift)
            else:
                traces[key] = reaction.trace(params["cycle_limit"], total_drift)
        baseline = trace_baseline(traces[ledger["trace_control"]], settings["baseline_window"])
        corrected = {key: [raw - background for raw, background in zip(trace, baseline, strict=True)]
                     for key, trace in traces.items()}
        threshold = settings["threshold_rfu"]
        if threshold is None:
            control = corrected[ledger["trace_control"]]
            start, stop = settings["baseline_window"] or (0, len(control) - 1)
            threshold = max(params["auto_threshold_floor_rfu"],
                            params["auto_threshold_sd"] * pstdev(control[start:stop + 1]))
        cycles = {key: trace_crossing(trace, threshold) for key, trace in corrected.items()}
        rows = []
        for (well, target), reaction in ledger["reactions"].items():
            key = (well, target)
            ct = cycles[key]
            temperature, derivative = melt_curve(reaction.melt_peaks, parameters=params)
            rows.append({"well": well, "target": target, "status": "ok" if ct is not None else "undetermined",
                         "ct": round(ct, digits) if ct is not None else None,
                         "raw_rfu": [round(value, digits) for value in traces[key]],
                         "corrected_rfu": [round(value, digits) for value in corrected[key]],
                         "melt_curve": {"temperature_c": temperature,
                                        "negative_derivative": [round(value, digits) for value in derivative]}})
        result = {"panel": settings["panel"], "threshold_rfu": round(threshold, digits), "measurements": rows}
        if ledger["standards"]:
            curve = standard_curve([(amount, cycles[key]) for key, amount in ledger["standards"].items()],
                                   parameters=params)
            efficiency = curve["efficiency"]
            curve["efficiency_in_range"] = (
                efficiency is not None and params["min_curve_efficiency"] <= efficiency <= params["max_curve_efficiency"]
            )
            result["standard_curve"] = curve
        return result
