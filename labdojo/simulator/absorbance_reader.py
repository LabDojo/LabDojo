"""Runnable example of the absorbance-reader asset using a simulated clock."""

import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
from math import exp, isfinite, log10, pi, sqrt
from pathlib import Path
from random import Random
import sys
import tomllib

from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.labware import (
    FLUORESCENCE_KEY,
    OPAQUE_PLATES,
    PLATE_TYPES,
    Plate,
    SEALS,
    WELL_ID,
    Well,
)


from labdojo.paths import ROOT

# Project assumptions (illustrative values, not instrument specifications).
# Instance or asset parameters with the same names take precedence.
ASSUMED_PARAMETERS = {
    "seal_background_od": 0.03,
    "max_rfu": 260000.0,
    "fluorescence_background_rfu": 50.0,
    "fluorescence_shot_noise_rfu": 1.0,
    "fluorescence_dark_noise_rfu": 20.0,
    "seal_background_rfu": 200.0,
}
FLUORESCENCE_GAIN_RANGE = (0.1, 10.0)

# Evidence for the constants above and for those written inline in _measure and
# _measure_fluorescence, in the convention of liquid_model.PARAMETERS (evidence: spec, measured,
# fitted, assumption). Documentation only; the reader uses ASSUMED_PARAMETERS and the asset
# catalog. parameter_registry.py --check compares each entry with the code.
READER_PARAMETERS = {
    "seal_background_od": {
        "value": 0.03, "unit": "OD", "evidence": "assumption",
        "source": "illustrative; survey 5.8 gives about 0.04 OD for a bare plate bottom (Molecular Devices example), seals not measured",
    },
    "max_rfu": {
        "value": 260000.0, "unit": "RFU", "evidence": "spec",
        "source": ("BMG LABTECH HowTo note on optimising the gain: an overflowing detector records the highest "
                   "possible value, 260,000; readings at or above it are clamped and flagged saturated (gain saturation)"),
    },
    "fluorescence_background_rfu": {
        "value": 50.0, "unit": "RFU", "evidence": "assumption",
        "source": "illustrative blank signal of a water well",
    },
    "fluorescence_shot_noise_rfu": {
        "value": 1.0, "unit": "RFU", "evidence": "assumption",
        "source": "illustrative; noise variance grows by this many RFU^2 per RFU of signal (sd = sqrt(k * S + dark^2))",
    },
    "fluorescence_dark_noise_rfu": {
        "value": 20.0, "unit": "RFU", "evidence": "assumption",
        "source": "illustrative detector dark noise (sd)",
    },
    "seal_background_rfu": {
        "value": 200.0, "unit": "RFU", "evidence": "assumption",
        "source": "illustrative film autofluorescence",
    },
    "fluorescence_gain_range": {
        "range": FLUORESCENCE_GAIN_RANGE, "unit": "1", "evidence": "assumption",
        "source": "interface limit chosen by this project; no CLARIOstar gain mapping",
    },
    "inline.emission_path_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": ("first-order inner-filter approximation: emission attenuated over half the path, 10 ** (-A_em / 2); the "
                   "correction F_corr = F_obs 10 ** ((A_ex + A_em) / 2) of Lakowicz, Principles of Fluorescence Spectroscopy, "
                   "as given in the HORIBA Duetta inner-filter technical note (cuvette-centre geometry)"),
    },
    "inline.absorbance_decimals": {
        "value": 4, "unit": "decimals", "evidence": "assumption",
        "source": "readings rounded to 0.0001 OD; the SpectraMax Plus384 reports 0.001 OD (survey 3.2)",
    },
    "cell_viability.rfu_per_viable_cell": {
        "value": 8.0, "unit": "RFU/cell", "evidence": "assumption",
        "source": "Synthetic endpoint response per viable cell at unit gain",
    },
}

# ---------------------------------------------------------------- read-out model (fidelity plan 3.3, stage M3)
# Every term below is off unless its input is present: a plate type, a hidden optics value (stray light,
# plate lot), a well's meniscus or trapped gas, or a read option (flashes, read order, path check, focal
# height). With all of them absent the reader runs the arithmetic above, bit for bit.
BROCHURE = ("BMG LABTECH CLARIOstar Plus brochure (2022), technical specifications: "
            "Read times, Flying mode (1 flash) 8 s (96) and 10 flashes 19 s (96)")
READ_ORDERS = ("as_listed", "row_major", "column_major")
FLASH_RANGE = (1, 200)
FOCAL_RANGE_MM = (0.0, 25.0)
# Step fields a read accepts on top of its base fields (run_workcell, dye_benchmark.prepare_step).
READ_OPTIONS = {"read_absorbance": ("flashes", "read_order", "pathcheck"),
                "read_fluorescence": ("flashes", "read_order", "focal_height_mm")}
_PS_OD = {"230": 3.0, "260": 2.5, "280": 1.6, "300": 0.4, "320": 0.3, "340": 0.12, "400": 0.05, "450": 0.045,
          "600": 0.04, "900": 0.04, "977": 0.04, "1000": 0.04}
_UV_OD = {"230": 0.15, "260": 0.08, "280": 0.07, "300": 0.06, "340": 0.05, "450": 0.045, "600": 0.04,
          "900": 0.04, "977": 0.04, "1000": 0.04}
MODEL_PARAMETERS = {
    "read_time.plate_96_1_flash_s": {
        "value": 8.0, "unit": "s", "evidence": "spec", "source": BROCHURE,
        "note": "time for a full 96-well plate at 1 flash; a timed read of n wells takes n / 96 of the plate time",
    },
    "read_time.plate_96_10_flash_s": {
        "value": 19.0, "unit": "s", "evidence": "spec", "source": BROCHURE,
        "note": "plate time at 10 flashes; between and beyond the two points the plate time is linear in flashes",
    },
    "flashes.reference": {
        "value": 10, "unit": "flash", "evidence": "assumption",
        "source": ("flash count the noise_sd_od and fluorescence noise values refer to; 10 is the second flash "
                   "count of the brochure's read-time table, not a documented default"),
    },
    "flashes.noise_exponent": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": ("averaging independent flashes: noise sd scales with (reference / flashes) ** 0.5, from shot-noise "
                   "SNR proportional to sqrt(I_k / B) (Hamamatsu, Photomultiplier Tubes handbook, 4th ed., eqs. 4-25 to 4-30); "
                   "to be calibrated on blank replicates of a real reader"),
    },
    "pathcheck.wavelengths_nm": {
        "value": (977, 900), "unit": "nm", "evidence": "assumption",
        "source": ("water-peak path length method, OD(977) minus OD(900) (Promega GloMax technical note: 980 minus "
                   "900 nm; Thermo SkanIt pathlength technical note; survey 05 section 3.1)"),
    },
    "pathcheck.water_k_per_cm": {
        "value": 0.18, "unit": "OD/cm", "evidence": "assumption",
        "source": ("Borrowed water reference for the simulated buffer, wavelengths and temperature; "
                   "Thermo gives K = 0.173 at 975 nm, without calibration of this CLARIOstar configuration (survey 05 section 3.1)"),
    },
    "meniscus.centre_path_factor": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": ("geometry of this project: a paraboloid surface of height h (centre to wall) sits h / 2 below "
                   "the mean liquid height at the well centre, where the beam passes; a concave meniscus "
                   "shortens the centre path (BMG how-to note on path length and meniscus, qualitative)"),
    },
    "plate_background_od.clear_ps": {
        "value": _PS_OD, "unit": "OD", "evidence": "assumption",
        "source": ("plate bottom of clear polystyrene by wavelength. 0.04 OD in the visible and NIR after "
                   "Molecular Devices' PathCheck note (0.039 OD for a plate with 150 uL water, survey 05 "
                   "section 3.1); polystyrene absorbs below about 320 nm (Greiner UV-Star flyer F073045). UV values after "
                   "Agilent/BioTek technical note 5594-3409EN: opaque from 200 to 275 nm, 0.400 at 300 nm, below 0.05 from "
                   "375 nm (320 nm lies on the line between them). Linear between tabulated wavelengths"),
    },
    "plate_background_od.clear_ps_tc": {
        "value": _PS_OD, "unit": "OD", "evidence": "assumption",
        "source": "tissue-culture treated clear polystyrene: the same resin as clear_ps; only the surface differs",
    },
    "plate_background_od.uv_transparent": {
        "value": _UV_OD, "unit": "OD", "evidence": "assumption",
        "source": ("UV-transparent (cyclo-olefin) bottom: transmission extended to 230 nm (Greiner UV-Star flyer "
                   "F073045); low UV values are a shape, not a measured curve"),
    },
    "plate_background_od.opaque": {
        "value": OPAQUE_PLATES, "unit": "-", "evidence": "spec",
        "source": "black and white plates are solid (opaque) and cannot be read in transmission; every well reads saturated",
    },
    "stray_light.model": {
        "value": "A_obs = -log10((10 ** -A + s) / (1 + s))", "unit": "-", "evidence": "assumption",
        "source": ("standard photometric stray-light model (survey 05 section 5.8); the fraction s is a hidden "
                   "instrument value. Spec bound: stray light below 0.05% at 230 nm (SpectraMax Plus384 data "
                   "sheet; Thermo Varioskan ALF); the CLARIOstar Plus brochure gives no number"),
    },
    "bubble.beam_diameter_mm": {
        "value": 2.0, "unit": "mm", "evidence": "assumption",
        "source": ("diameter of the measuring beam in the well; not documented for the CLARIOstar Plus or in the Bio-Rad 680 "
                   "and Mettler PlateDirect manuals checked, to be calibrated with a bubble of known volume"),
    },
    "bubble.scatter_loss": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": ("fraction of the light a bubble intercepts that is scattered out of the detector. Direction: objects "
                   "in the beam path scatter light away from the detector and raise the apparent absorbance (Berthold Technologies technical note Quantitative Absorbance Measurements in Microplates, section Scattering and reflection); "
                   "the share is not measured. The "
                   "intercepted share of the beam is (bubble diameter / beam diameter) ** 2, at most 1"),
    },
    "fluorescence.plate_signal_factor": {
        "value": {"black": 1.0, "clear_ps": 1.1, "clear_ps_tc": 1.1, "uv_transparent": 1.1, "white": 2.5},
        "unit": "1", "evidence": "assumption",
        "source": ("top-read signal relative to a black plate. Ordering after BMG's how-to note on microplate "
                   "colour (white highest, clear slightly above black) and Corning's note (white solid bottom "
                   "above black); the magnitudes are not given there"),
    },
    "fluorescence.plate_background_rfu": {
        "value": {"black": 30.0, "clear_ps": 150.0, "clear_ps_tc": 150.0, "uv_transparent": 120.0, "white": 600.0},
        "unit": "RFU", "evidence": "assumption",
        "source": ("plate autofluorescence and reflected stray excitation at gain 1, 485/520. Ordering after "
                   "Revvity and Promega notes (white plates raise background, black plates reduce it) and BMG "
                   "(black plates add only slightly); magnitudes are a project choice, read blank wells to calibrate"),
    },
    "fluorescence.shot_noise_gain_scaling": {
        "value": "var = k * gain * counts + dark ** 2", "unit": "-", "evidence": "assumption",
        "source": ("photomultiplier statistics: the gain multiplies each photoelectron's counts, so a higher gain "
                   "raises signal and shot noise together and only lifts the signal above the fixed dark noise. "
                   "Hamamatsu, Photomultiplier Tubes handbook, 4th ed., eqs. 4-25 to 4-30 (variance proportional to gain, mean output and "
                   "the excess noise factor). Applies with a plate type (plate model); without one the reader keeps var = k * counts + dark ** 2"),
    },
    "focus.default_mm": {
        "value": 13.0, "unit": "mm", "evidence": "assumption",
        "source": "PyLabRobot 0.2.2 CLARIOstar backend default focal height (luminescence); used when a reader without auto-focus gets no focal height",
    },
    "focus.well_bottom_mm": {
        "value": 3.5, "unit": "mm", "evidence": "assumption",
        "source": ("height of the well bottom above the plate carrier for a standard 96-well plate: ANSI/SLAS 2-2004 "
                   "plate height 14.35 +- 0.25 mm less a well depth of about 10.7 to 10.8 mm; varies by plate model"),
    },
    "focus.below_surface_mm": {
        "value": 0.5, "unit": "mm", "evidence": "assumption",
        "source": ("optimum focal plane below the liquid surface; BMG's focal height note: the signal is highest "
                   "slightly underneath the liquid surface. The depth is a project choice"),
    },
    "focus.sigma_mm": {
        "value": 1.5, "unit": "mm", "evidence": "assumption",
        "source": ("width of the Gaussian focal response; BMG: the intensity falls rapidly when the focal height "
                   "is off the optimum. To be calibrated with a focal scan"),
    },
    "focus.floor": {
        "value": 0.05, "unit": "1", "evidence": "assumption",
        "source": ("share of the in-focus signal still collected far out of focus. BMG Z-height focus note: up to 25 % "
                   "signal loss 0.2 mm from the optimum; the far-off floor itself is a project choice"),
    },
}
READER_PARAMETERS.update(MODEL_PARAMETERS)
# Hidden per-instance optics (AbsorbanceReader keyword arguments; evaluator only).
HIDDEN_OPTICS = ("stray_light", "plate_lot_od", "plate_lot_rfu")


def _model(name):
    return MODEL_PARAMETERS[name]["value"]


def interpolate_table(table, wavelength_nm):
    """Linear interpolation of a {"nm": value} table; the end values hold outside it."""
    grid = sorted((int(key), value) for key, value in table.items())
    if wavelength_nm <= grid[0][0]:
        return grid[0][1]
    for (x0, y0), (x1, y1) in zip(grid, grid[1:]):
        if wavelength_nm <= x1:
            return y0 + (y1 - y0) * (wavelength_nm - x0) / (x1 - x0)
    return grid[-1][1]


def plate_background_od(plate_type, wavelength_nm):
    """Absorbance of an empty plate bottom of this type (None: opaque plate)."""
    if plate_type in OPAQUE_PLATES:
        return None
    return interpolate_table(_model(f"plate_background_od.{plate_type}"), wavelength_nm)


def stray_light_od(absorbance, fraction):
    """Observed absorbance with a stray-light fraction s of the reference intensity (s = 0: unchanged)."""
    if fraction == 0:
        return absorbance
    return -log10((10 ** -absorbance + fraction) / (1 + fraction))


def plate_read_seconds(flashes):
    """Full 96-well plate read time at a flash count (linear through the two brochure points)."""
    one, ten = _model("read_time.plate_96_1_flash_s"), _model("read_time.plate_96_10_flash_s")
    return one + (ten - one) * (flashes - 1) / 9


def flash_noise_factor(flashes):
    """Noise sd multiplier relative to the reference flash count (1.0 exactly at the reference)."""
    reference = _model("flashes.reference")
    return 1.0 if flashes == reference else (reference / flashes) ** _model("flashes.noise_exponent")


def bubble_fraction(bubble_ul):
    """Share of the beam a trapped bubble scatters away: scatter_loss * min(1, (d_bubble / d_beam) ** 2)."""
    if bubble_ul <= 0:
        return 0.0
    diameter = (6 * bubble_ul / pi) ** (1 / 3)  # 1 µL = 1 mm³
    return _model("bubble.scatter_loss") * min(1.0, (diameter / _model("bubble.beam_diameter_mm")) ** 2)


def focus_factor(focal_height_mm, surface_mm):
    """Fraction of the in-focus fluorescence collected at a focal height (mm above the plate carrier)."""
    optimum = surface_mm - _model("focus.below_surface_mm")
    floor = _model("focus.floor")
    return floor + (1 - floor) * exp(-((focal_height_mm - optimum) ** 2) / (2 * _model("focus.sigma_mm") ** 2))


def read_sequence(wells, order):
    """Wells in the order the reader visits them."""
    if order == "row_major":
        return sorted(wells, key=lambda well: (well[0], int(well[1:])))
    if order == "column_major":
        return sorted(wells, key=lambda well: (int(well[1:]), well[0]))
    return list(wells)


def _dye_extinction(plate, wavelength_nm):
    # Plate-like objects of other modules may lack the helper; they keep the table lookup.
    if getattr(plate, "dye_spectrum", ""):
        return plate.dye_extinction(wavelength_nm)
    return plate.extinction_per_mM_cm.get(str(wavelength_nm), 0.0)


def _has_dye_optics(plate, wavelength_nm):
    if getattr(plate, "dye_spectrum", ""):
        return plate.has_dye_optics(wavelength_nm)
    return str(wavelength_nm) in plate.extinction_per_mM_cm


def _has_component_optics(name, wavelength_nm):
    component = sample_state.component_type(name)
    if component.spectrum:
        return sample_state.spectrum(component.spectrum).covers(wavelength_nm)
    return str(wavelength_nm) in component.extinction_per_cm


def _viability_signal(view, *, gain):
    cells = sample_state.CELLS
    scale = READER_PARAMETERS["cell_viability.rfu_per_viable_cell"]["value"]
    enhanced = sample_types.CELLS
    if view.amount(enhanced):
        live = view.amount(cells) * view.property(cells, "viability")
        return gain * scale * (live + view.amount(enhanced) * view.property(enhanced, "viability"))
    return gain * scale * view.amount(cells) * view.property(cells, "viability")


CELL_VIABILITY = sample_state.Observation("cell_viability", _viability_signal, reads=sample_types.CELL_TYPES)


def _consume_viability_well(well):
    # The endpoint consumes the entire sample, including any co-components and droplets.
    material = (sample_state.LIQUID, sample_state.DYE, *well.components)
    return sample_state.Operation(
        "consume_viability_well",
        lambda well: Well(0.0, 0.0, surface_components=well.surface_components, surface_material=well.surface_material),
        reads=material, changes=material,
    ).apply(well)


class AbsorbanceReader:
    # Integrated clock (sample_clock.py) set by a workcell in that mode: a read measures the plate at its finish.
    clock = None
    official_ops = False

    def __init__(self, asset, instance, plate, *, seed, fault_on_read=None, gain=1.0, well_offsets_od=None,
                 stray_light=0.0, plate_lot_od=0.0, plate_lot_rfu=0.0, timed=False, fixed_focus=False,
                 official_ops=False, optimal_focal_height_mm=None):
        # Read-out model (MODEL_PARAMETERS). Hidden optics: stray_light (fraction s of the reference beam),
        # plate_lot_od and plate_lot_rfu (extra background of this plate lot, added to the plate-type table
        # when the plate has a type). timed: every read takes the vendor read time of its wells and flashes
        # and reports when each well was read (otherwise only reads that set a read option do).
        # fixed_focus: the reader has no auto-focus, so a fluorescence read without a focal height uses
        # focus.default_mm.
        for name, value in (("stray_light", stray_light), ("plate_lot_od", plate_lot_od), ("plate_lot_rfu", plate_lot_rfu)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        if stray_light >= 0.1:
            raise ValueError("stray_light must be below 0.1")
        self._stray_light, self._plate_lot_od, self._plate_lot_rfu = stray_light, plate_lot_od, plate_lot_rfu
        self._timed, self._fixed_focus = bool(timed), bool(fixed_focus)
        self._options = {}  # read options of the job being measured
        self._view = None  # wells at a well's read time (integrated clock), else the plate's wells
        self._path_rng = Random(None if seed is None else f"{seed}:pathcheck")
        self.id = instance["id"]
        self.parameters = ASSUMED_PARAMETERS | asset["parameters"] | instance.get("parameters", {})
        self._commands = asset["commands"]
        self._tray_definition = asset["ports"]["tray"]
        self._state = asset["initial_state"]
        self._tray_open = False
        self._plate = plate
        self.od_devices = None
        self._plate_loaded = False
        self._time_s = 0.0
        self._active_job = None
        self._jobs = {}
        self._rng = Random(seed)
        # Separate stream so fluorescence reads never shift absorbance noise.
        self._fluorescence_rng = Random(None if seed is None else f"{seed}:fluorescence")
        self._fault_on_read = fault_on_read
        self._gain = gain
        self._well_offsets_od = dict(well_offsets_od or {})
        if not isfinite(gain) or gain <= 0 or any(not isfinite(n) for n in self._well_offsets_od.values()):
            raise ValueError("Invalid optical gain or well offset")
        for key in ("seconds_per_read", "max_absorbance_od"):
            if not isfinite(self.parameters[key]) or self.parameters[key] <= 0:
                raise ValueError(f"{key} must be positive and finite")
        noise = self.parameters["noise_sd_od"]
        if not isfinite(noise) or noise < 0:
            raise ValueError("noise_sd_od must be finite and nonnegative")
        if not isfinite(self.parameters["max_rfu"]) or self.parameters["max_rfu"] <= 0:
            raise ValueError("max_rfu must be positive and finite")
        for key in [name for name in ASSUMED_PARAMETERS if name != "max_rfu"]:
            if not isfinite(self.parameters[key]) or self.parameters[key] < 0:
                raise ValueError(f"{key} must be finite and nonnegative")
        if self._tray_definition["capacity"] != 1:
            raise ValueError("This reader has exactly one tray position")
        if official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            self.official_ops = True
            self._ops = _ops.reader_init_state(seed, self.id, optimal_focal_height_mm=optimal_focal_height_mm)

    def inspect(self):
        view = {
            "device_id": self.id,
            "state": self._state,
            "tray_open": self._tray_open,
            "plate_id": self._plate.id if self._plate_loaded else None,
            "time_s": self._time_s,
        }
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            view["official_ops"] = _ops.reader_public_state(self._ops)
        return view

    def truth(self):
        if not self.official_ops:
            return {}
        from labdojo.simulator import plate_official_ops as _ops
        return {"official_ops": _ops.reader_hidden_state(self._ops)}

    def replace_plate(self, plate):
        """Swap in an updated copy of the same plate (e.g. from dataclasses.replace)."""
        if self._state == "running":
            raise ValueError("Cannot update the plate during a read")
        if plate.id != self._plate.id or plate.format != self._plate.format:
            raise ValueError("Replacement must keep the plate ID and format")
        self._plate = plate
        return self.inspect()

    def _require_state(self, command):
        # Commands missing from the asset catalog fall back to idle-only.
        states = self._commands[command]["states"] if command in self._commands else ["idle"]
        if self._state not in states:
            raise ValueError(f"{command} is unavailable while the reader is {self._state}")

    def open_tray(self):
        self._require_state("open_tray")
        self._tray_open = True
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.reader_on_open_tray(self._ops)
        return self.inspect()

    def self_test_optics(self, *, duration_s=45.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.reader_start_self_test(self, duration_s=duration_s, now_s=now_s)

    def calibrate_dark_reference(self, *, duration_s=30.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.reader_start_dark_cal(self, duration_s=duration_s, now_s=now_s)

    def auto_focus_z(self, *, reference_well=None, duration_s=30.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.reader_start_auto_focus(self, reference_well=reference_well, duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.reader_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.reader_cancel(self, now_s=now_s)

    def load_plate(self, plate_id):
        self._require_state("load_plate")
        if not self._tray_open or self._plate_loaded:
            raise ValueError("Loading requires an open, empty tray")
        if plate_id != self._plate.id or self._plate.format not in self._tray_definition["accepts"]:
            raise ValueError("Unknown or incompatible plate")
        self._plate_loaded = True
        return self.inspect()

    def bind_plate(self, plate):
        """Select the plate to load into the open, empty tray."""
        if self._state == "running":
            raise ValueError("Cannot bind a plate during a read")
        if not self._tray_open or self._plate_loaded:
            raise ValueError("Binding requires an open, empty tray")
        if plate.format not in self._tray_definition["accepts"]:
            raise ValueError("Incompatible plate format")
        self._plate = plate
        self._view = None

    def close_tray(self):
        self._require_state("close_tray")
        self._tray_open = False
        return self.inspect()

    def validate_read_selection(self, wavelength_nm, wells):
        if type(wavelength_nm) is not int or wavelength_nm not in self.parameters["wavelengths_nm"]:
            raise ValueError(f"Unsupported wavelength: {wavelength_nm}")
        if not _has_dye_optics(self._plate, wavelength_nm) and not any(
                _has_component_optics(name, wavelength_nm)
                for name in getattr(self._plate, "optical_components", ())):
            raise ValueError(f"No optical model for wavelength: {wavelength_nm}")
        if not wells or any(not isinstance(well, str) or not WELL_ID.fullmatch(well) for well in wells):
            raise ValueError("Select one or more valid 96-well positions")
        if len(set(wells)) != len(wells):
            raise ValueError("Well positions must be unique")

    def validate_read_options(self, options, mode):
        """Check the read options of a read_absorbance or read_fluorescence job (READ_OPTIONS)."""
        unknown = set(options) - set(READ_OPTIONS[mode])
        if unknown:
            raise ValueError(f"Unknown read option(s): {', '.join(sorted(unknown))}")
        if "flashes" in options:
            low, high = FLASH_RANGE
            if type(options["flashes"]) is not int or not low <= options["flashes"] <= high:
                raise ValueError(f"flashes must be an integer from {low} to {high}")
        if "read_order" in options and options["read_order"] not in READ_ORDERS:
            raise ValueError(f"read_order must be one of {', '.join(READ_ORDERS)}")
        if "pathcheck" in options and type(options["pathcheck"]) is not bool:
            raise ValueError("pathcheck must be true or false")
        if "focal_height_mm" in options:
            low, high = FOCAL_RANGE_MM
            value = options["focal_height_mm"]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not low <= value <= high:
                raise ValueError(f"focal_height_mm must be between {low} and {high}")

    def read_seconds(self, wells, options=None):
        """Duration of a read job: seconds_per_read, or for a timed read n / 96 of the plate time at its flashes."""
        if not (self._timed or options):
            return self.parameters["seconds_per_read"]
        flashes = (options or {}).get("flashes", _model("flashes.reference"))
        return len(wells) / 96 * plate_read_seconds(flashes)

    def start_read(self, wavelength_nm, wells, **options):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.reader_require_ready(self, allow_standby=False, need_plate=True)
        self._require_state("start_read")
        if self._tray_open or not self._plate_loaded:
            raise ValueError("Reading requires a closed tray with a loaded plate")
        self.validate_read_selection(wavelength_nm, wells)
        self.validate_read_options(options, "read_absorbance")

        job_id = f"read-{len(self._jobs) + 1}"
        self._jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "plate_id": self._plate.id,
            "wavelength_nm": wavelength_nm,
            "wells": list(wells),
            **({"options": dict(options)} if options else {}),
            "started_s": self._time_s,
            "expected_finish_s": self._time_s + self.read_seconds(wells, options),
        }
        self._active_job = job_id
        self._state = "running"
        return job_id

    def validate_fluorescence_selection(self, excitation_nm, emission_nm, gain, wells):
        for name, value in (("excitation_nm", excitation_nm), ("emission_nm", emission_nm)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if emission_nm <= excitation_nm:
            raise ValueError("Emission must be longer than excitation")
        key = f"{excitation_nm}/{emission_nm}"
        if key not in self._plate.fluorescence:
            raise ValueError(f"No fluorescence model for {key} in the plate definition")
        for wavelength in (excitation_nm, emission_nm):
            if not _has_dye_optics(self._plate, wavelength):
                raise ValueError(f"No extinction coefficient for wavelength: {wavelength}")
        self._validate_fluorescence_gain_wells(gain, wells)

    @staticmethod
    def _validate_fluorescence_gain_wells(gain, wells):
        low, high = FLUORESCENCE_GAIN_RANGE
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not isfinite(gain) or not low <= gain <= high:
            raise ValueError(f"gain must be between {low} and {high}")
        if not wells or any(not isinstance(well, str) or not WELL_ID.fullmatch(well) for well in wells):
            raise ValueError("Select one or more valid 96-well positions")
        if len(set(wells)) != len(wells):
            raise ValueError("Well positions must be unique")

    def start_fluorescence_read(self, excitation_nm, emission_nm, gain, wells, **options):
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.reader_require_ready(self, allow_standby=False, need_plate=True)
        self._require_state("start_fluorescence_read")
        if self._tray_open or not self._plate_loaded:
            raise ValueError("Reading requires a closed tray with a loaded plate")
        self.validate_fluorescence_selection(excitation_nm, emission_nm, gain, wells)
        self.validate_read_options(options, "read_fluorescence")
        return self._start_fluorescence_job("fluorescence", gain, wells, options,
                                            excitation_nm=excitation_nm, emission_nm=emission_nm)

    def start_viability_read(self, gain, wells):
        """Read the synthetic endpoint on the fluorescence detector, consuming each measured well."""
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            _ops.reader_require_ready(self, allow_standby=False, need_plate=True)
        self._require_state("start_fluorescence_read")
        if self._tray_open or not self._plate_loaded:
            raise ValueError("Reading requires a closed tray with a loaded plate")
        self._validate_fluorescence_gain_wells(gain, wells)
        return self._start_fluorescence_job("cell_viability", gain, wells, {})

    def _start_fluorescence_job(self, mode, gain, wells, options, **channel):
        # Shares the job sequence (and fault_on_read numbering) with absorbance reads.
        job_id = f"read-{len(self._jobs) + 1}"
        timed = mode == "fluorescence" and (self._timed or options)
        self._jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "mode": mode,
            "plate_id": self._plate.id,
            **channel,
            "gain": gain,
            "wells": list(wells),
            **({"options": dict(options)} if options else {}),
            "started_s": self._time_s,
            "expected_finish_s": self._time_s + (self.read_seconds(wells, options) if timed
                                                 else self.parameters["seconds_per_read"]),
        }
        self._active_job = job_id
        self._state = "running"
        return job_id

    def _is_timed(self, job):
        return job.get("mode") != "cell_viability" and (self._timed or bool(job.get("options")))

    def _read_is_overdue(self, job, timed):
        if self.clock is None or self._plate.id not in self.clock.tracked():
            return False
        first_measurement_s = job["expected_finish_s"]
        if timed:
            slot = (job["expected_finish_s"] - job["started_s"]) / len(job["wells"])
            first_measurement_s = job["started_s"] + 0.5 * slot
        return self.clock.time_s > first_measurement_s

    def advance_to(self, time_s):
        """Advance the workcell clock and complete any read that has become due."""
        if not isfinite(time_s) or time_s < self._time_s:
            raise ValueError("The simulation clock must advance monotonically")
        self._time_s = time_s
        if self._active_job is None:
            return
        job = self._jobs[self._active_job]
        if time_s < job["expected_finish_s"]:
            return
        faulted = job["job_id"] == f"read-{self._fault_on_read}"
        if self.official_ops and job.get("command") in ("self_test_optics", "calibrate_dark_reference", "auto_focus_z"):
            if self.clock is not None and job["expected_finish_s"] >= self.clock.time_s:
                self.clock.advance_to(job["expected_finish_s"])
            from labdojo.simulator import plate_official_ops as _ops
            _ops.reader_settle_official_job(self, job, job["expected_finish_s"], cancelled=False, faulted=faulted)
            return
        timed = self._is_timed(job)
        # Agent paths finish reads before advancing the tracked clock past a measurement, or use an isolated
        # clock. If an agent can trigger this through a future asynchronous interface, register the error in
        # DEVICE_ERRORS, document it in the instrument manual, and add a visibility test together.
        if not faulted and self._read_is_overdue(job, timed):
            job.update(status="failed", error="read_overdue", finished_s=job["expected_finish_s"])
            self._state = "idle"
            self._active_job = None
            return
        # A timed read measures each well at its own read time first (_read_wells), then the clock reaches
        # the job's finish; an untimed read measures the plate at its finish.
        if self.clock is not None and not timed and job["expected_finish_s"] >= self.clock.time_s:
            self.clock.advance_to(job["expected_finish_s"])

        job["finished_s"] = job["expected_finish_s"]
        self._options = job.get("options", {})
        if faulted:
            job.update(status="failed", error="read_failed")
            self._state = "faulted"
        elif job.get("mode") == "fluorescence":
            job["measurements"] = self._read_wells(job, lambda well: self._measure_fluorescence(
                well, job["excitation_nm"], job["emission_nm"], job["gain"]))
            job["status"] = "completed"
            self._state = "idle"
        elif job.get("mode") == "cell_viability":
            job["measurements"] = self._measure_viability(job["wells"], job["gain"])
            job["status"] = "completed"
            self._state = "idle"
        else:
            job["measurements"] = (self.od_devices.measure(self, job["wells"], job["wavelength_nm"])
                                   if self.od_devices else
                                   self._read_wells(job, lambda well: self._measure(well, job["wavelength_nm"])))
            job["status"] = "completed"
            self._state = "idle"
        self._options = {}
        if self.clock is not None and timed and job["expected_finish_s"] >= self.clock.time_s:
            self.clock.advance_to(job["expected_finish_s"])
        self._active_job = None

    def _read_wells(self, job, measure):
        """Measurements in the listed order. A timed read visits the wells in its read order, one well per
        n-th of the job time, and stamps read_time_s (the middle of that well's slot); with an integrated
        clock each well is measured on the clock's view of the plate at that time (sample_clock.view)."""
        if not self._is_timed(job):
            return [measure(well) for well in job["wells"]]
        order = read_sequence(job["wells"], job.get("options", {}).get("read_order", "as_listed"))
        slot = (job["expected_finish_s"] - job["started_s"]) / len(order)
        tracked = self.clock is not None and self._plate.id in self.clock.tracked()
        rows = {}
        try:
            for index, well in enumerate(order):
                moment = job["started_s"] + (index + 0.5) * slot
                if tracked:
                    if moment > self.clock.time_s:
                        self.clock.advance_to(moment)
                    self._view = self.clock.view(self._plate)
                row = measure(well)
                row["read_time_s"] = round(moment, 3)
                rows[well] = row
        finally:
            self._view = None
        return [rows[well] for well in job["wells"]]

    def _wells(self):
        return self._plate.wells if self._view is None else self._view

    def _od_noise_sd(self):
        sd = self.parameters["noise_sd_od"]
        return sd * flash_noise_factor(self._options["flashes"]) if "flashes" in self._options else sd

    def _optics_terms(self, well, wavelength_nm):
        """(attenuation added to the sample's own absorbance, or None for an opaque plate) of the plate
        type and lot, the seal and a trapped bubble; None when no term applies (the arithmetic of old)."""
        plate_type = getattr(self._plate, "plate_type", "")
        bubble = getattr(well, "bubble_ul", 0.0)
        if not (plate_type or self._stray_light or self._plate_lot_od or bubble):
            return None
        extra = 0.0
        if plate_type:
            base = plate_background_od(plate_type, wavelength_nm)
            if base is None:
                return "opaque"
            extra += base + self._plate_lot_od
        elif self._plate_lot_od:
            extra += self._plate_lot_od
        if self._plate.seal != "none":
            extra += self.parameters["seal_background_od"]
        if bubble:
            extra += -log10(1 - bubble_fraction(bubble))
        return extra

    def _measure(self, well_id, wavelength_nm):
        column = self._liquid_column(well_id)
        if column is None:
            return {"well": well_id, "absorbance_od": None, "status": "empty"}
        path_cm, concentration_mM = column
        coefficient = _dye_extinction(self._plate, wavelength_nm)
        well = self._wells()[well_id]
        # Dye uses the plate's table; other components add their own Beer-Lambert terms (sample_state).
        signal = self._gain * coefficient * concentration_mM * path_cm
        for _, extinction, concentration in sample_state.absorbance_terms(well, wavelength_nm):
            signal += self._gain * extinction * concentration * path_cm
        dark_od = 0.0
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            signal, od_sd, dark_od = _ops.reader_absorbance_adjust(self, signal, self._od_noise_sd())
            noise = self._rng.gauss(0, od_sd)
        else:
            noise = self._rng.gauss(0, self._od_noise_sd())
        maximum = self.parameters["max_absorbance_od"]
        extra = self._optics_terms(well, wavelength_nm)
        if extra == "opaque":
            measured = maximum
        elif extra is not None:
            # Plate, seal and bubble attenuate the same beam; stray light then bends the total
            # (stray_light_od), and the instrument offset and noise add to the observed value.
            measured = stray_light_od(signal + extra, self._stray_light) + self._well_offsets_od.get(well_id, 0) + noise
        else:
            measured = signal + self._well_offsets_od.get(well_id, 0) + noise
            if self._plate.seal != "none":
                measured += self.parameters["seal_background_od"]
        if dark_od:
            measured += dark_od
        row = {
            "well": well_id,
            "absorbance_od": round(max(0.0, min(measured, maximum)), 4),
            "status": "saturated" if measured >= maximum else "ok",
        }
        if self._options.get("pathcheck"):
            row["path_length_cm"] = None if extra == "opaque" else self._path_check(well, path_cm)
        return row

    def _path_check(self, well, path_cm):
        """Water-peak path length: (OD(977) - OD(900)) / K, each OD with the plate, seal, bubble, stray
        light and noise of the beam (own random stream, so absorbance noise is the same with or without it)."""
        high, low = _model("pathcheck.wavelengths_nm")
        k = _model("pathcheck.water_k_per_cm")
        sd = self._od_noise_sd()
        reads = []
        for wavelength, water in ((high, k * path_cm), (low, 0.0)):
            extra = self._optics_terms(well, wavelength) or 0.0
            reads.append(stray_light_od(water + extra, self._stray_light) + self._path_rng.gauss(0, sd))
        return round((reads[0] - reads[1]) / k, 4)

    def _liquid_column(self, well_id):
        """Return (path_cm, concentration_mM) of the liquid column, or None if it is empty."""
        well = self._wells().get(well_id)
        if well is None or well.volume_ul == 0:
            return None
        # Droplets hold dye at the mean concentration, so the column concentration
        # equals dye_nmol / volume_ul; only the path shrinks. droplet_ul == 0 keeps
        # the original arithmetic exactly (x - 0.0 == x).
        column_ul = well.volume_ul - well.droplet_ul
        if column_ul <= 0:
            return None
        # 1 µL = 1 mm³, and 1 nmol/µL = 1 mM.
        meniscus = sample_state.meniscus_mm(well, self._plate.format)
        if meniscus:
            # A concave meniscus leaves the well centre, where the beam passes, below the mean height.
            depth_mm = column_ul / self._plate.well_area_mm2 - _model("meniscus.centre_path_factor") * meniscus
            path_cm = max(depth_mm, 0.0) / 10
        else:
            path_cm = column_ul / self._plate.well_area_mm2 / 10
        concentration_mM = well.dye_nmol / well.volume_ul
        return path_cm, concentration_mM

    def _measure_fluorescence(self, well_id, excitation_nm, emission_nm, gain):
        column = self._liquid_column(well_id)
        if column is None:
            return {"well": well_id, "fluorescence_rfu": None, "status": "empty"}
        path_cm, concentration_mM = column
        absorbance_ex = _dye_extinction(self._plate, excitation_nm) * concentration_mM * path_cm
        absorbance_em = _dye_extinction(self._plate, emission_nm) * concentration_mM * path_cm
        brightness = self._plate.fluorescence[f"{excitation_nm}/{emission_nm}"]["brightness_rfu"]
        well = self._wells()[well_id]
        terms = sample_state.fluorescence_terms(well, excitation_nm, emission_nm)
        if not terms:
            # Inner-filter approximation: absorbed excitation, half-path emission attenuation.
            signal = brightness * gain * (1 - 10 ** -absorbance_ex) * 10 ** (-absorbance_em / 2)
        else:
            # Several absorbers share the excitation by their absorbance; each emits with its own
            # brightness, and all of them attenuate the emission. One dye term reduces to the line above.
            total_ex = absorbance_ex + sum(ex * c * path_cm for _, _, ex, _, c in terms)
            total_em = absorbance_em + sum(em * c * path_cm for _, _, _, em, c in terms)
            emitted = brightness * absorbance_ex + sum(k * ex * c * path_cm for _, k, ex, _, c in terms)
            signal = (gain * emitted / total_ex * (1 - 10 ** -total_ex) * 10 ** (-total_em / 2)
                      if total_ex > 0 else 0.0)
        focal = self._options.get("focal_height_mm", _model("focus.default_mm") if self._fixed_focus else None)
        if focal is not None and not self.official_ops:
            # The optics collect most light from a plane just under the liquid surface (focus_factor).
            surface_mm = _model("focus.well_bottom_mm") + path_cm * 10
            signal *= focus_factor(focal, surface_mm)
        if getattr(well, "bubble_ul", 0.0):
            signal *= 1 - bubble_fraction(well.bubble_ul)
        noise_mult, dark_rfu = 1.0, 0.0
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            signal, noise_mult, dark_rfu = _ops.reader_fluorescence_adjust(
                self, signal, self._options.get("focal_height_mm"))
        plate_type = getattr(self._plate, "plate_type", "")
        if plate_type:
            signal *= _model("fluorescence.plate_signal_factor")[plate_type]
            return self._fluorescence_measurement(well_id, signal, gain=gain, noise_mult=noise_mult, dark_rfu=dark_rfu)
        return self._fluorescence_measurement(well_id, signal, noise_mult=noise_mult, dark_rfu=dark_rfu)

    def _measure_viability(self, wells, gain):
        clock, plate = self.clock, self._plate
        settlement = nullcontext(plate.wells)
        if clock is not None and clock.content_history == "event_settled" and plate.id in clock.tracked():
            settlement = clock.settled(plate, wells)
        measurements, consumed = [], {}
        with settlement as current_wells:
            for name in wells:
                well = current_wells.get(name)
                if not well or well.volume_ul <= well.droplet_ul:
                    measurements.append({"well": name, "fluorescence_rfu": None, "status": "empty"})
                    continue
                measurements.append(self._fluorescence_measurement(name, CELL_VIABILITY.observe(well, gain=gain)))
                consumed[name] = _consume_viability_well(well)
            plate.wells.update(consumed)
        return measurements

    def _fluorescence_measurement(self, well_id, signal, gain=None, *, noise_mult=1.0, dark_rfu=0.0):
        if gain is None:
            signal += self.parameters["fluorescence_background_rfu"]
            if self._plate.seal != "none":
                signal += self.parameters["seal_background_rfu"]
        else:
            # Plate model: the water blank, the plate type and lot and the seal are optical backgrounds
            # read through the same detector, so they scale with the gain like the sample's own light.
            background = (self.parameters["fluorescence_background_rfu"] + self._plate_lot_rfu
                          + _model("fluorescence.plate_background_rfu")[self._plate.plate_type])
            if self._plate.seal != "none":
                background += self.parameters["seal_background_rfu"]
            signal += gain * background
        # Plate model: the gain multiplies photoelectron counts, so the shot-noise variance in counts grows
        # with gain times counts (fluorescence.shot_noise_gain_scaling); the dark noise stays fixed.
        shot = self.parameters["fluorescence_shot_noise_rfu"] * (1.0 if gain is None else gain)
        sd = sqrt(shot * signal + self.parameters["fluorescence_dark_noise_rfu"] ** 2) * noise_mult
        if "flashes" in self._options:
            sd *= flash_noise_factor(self._options["flashes"])
        measured = signal + dark_rfu + self._fluorescence_rng.gauss(0, sd)
        maximum = self.parameters["max_rfu"]
        return {
            "well": well_id,
            "fluorescence_rfu": round(max(0.0, min(measured, maximum)), 1),
            "status": "saturated" if measured >= maximum else "ok",
        }

    def read_result(self, job_id):
        self._require_state("read_result")
        if job_id not in self._jobs:
            raise ValueError(f"Unknown read job: {job_id}")
        return deepcopy(self._jobs[job_id])

    def recover(self):
        self._require_state("recover")
        self._state = "idle"
        return self.inspect()

    def unload_plate(self):
        self._require_state("unload_plate")
        if not self._tray_open or not self._plate_loaded:
            raise ValueError("Unloading requires an open tray with a loaded plate")
        self._plate_loaded = False
        return self._plate.id


def load_example(path):
    with (ROOT / "instrument_assets.toml").open("rb") as file:
        catalog = tomllib.load(file)
    with path.open("rb") as file:
        scenario = tomllib.load(file)
    device = scenario["device"]
    asset = catalog["instruments"][device["asset"]]
    if "read_absorbance" not in asset["capabilities"]:
        raise ValueError("This example requires an absorbance reader asset")
    plate_data = dict(scenario["plate"])
    wells = {name: Well(**values) for name, values in plate_data.pop("wells").items()}
    plate = Plate(wells=wells, **plate_data)
    reader = AbsorbanceReader(
        asset, device, plate, seed=scenario["seed"], fault_on_read=scenario.get("fault_on_read")
    )
    return catalog, scenario, reader


def _job_steps(reader, job_id, prefix):
    pending = reader.read_result(job_id)
    yield {"event": f"{prefix}_started", "job_id": job_id, **reader.inspect()}, pending
    reader.advance_to(pending["expected_finish_s"])
    result = reader.read_result(job_id)
    yield {"event": f"{prefix}_{result['status']}", "job_id": job_id, **reader.inspect()}, result
    return result["status"]


def read_steps(reader, wavelength, wells, **options):
    job_id = reader.start_read(wavelength, wells, **options)
    return (yield from _job_steps(reader, job_id, "read"))


def fluorescence_steps(reader, excitation_nm, emission_nm, gain, wells, **options):
    """Fluorescence counterpart of read_steps; events are fluorescence_read_*."""
    job_id = reader.start_fluorescence_read(excitation_nm, emission_nm, gain, wells, **options)
    return (yield from _job_steps(reader, job_id, "fluorescence_read"))


def example_steps(reader, scenario):
    """Yield public device state after each command, advancing only on iteration."""
    yield {"event": "initial", **reader.inspect()}, None
    yield {"event": "tray_opened", **reader.open_tray()}, None
    yield {"event": "plate_loaded", **reader.load_plate(scenario["plate"]["id"])}, None
    yield {"event": "tray_closed", **reader.close_tray()}, None
    read_plan = scenario["read_plan"]
    for wavelength in read_plan["wavelengths_nm"]:
        status = yield from read_steps(reader, wavelength, read_plan["wells"])
        if status == "failed":
            yield {"event": "recovered", **reader.recover()}, None
            yield from read_steps(reader, wavelength, read_plan["wells"])

    yield {"event": "tray_opened", **reader.open_tray()}, None
    unloaded = reader.unload_plate()
    yield {"event": "plate_unloaded", "unloaded_plate_id": unloaded, **reader.close_tray()}, None


def run_example(path):
    catalog, scenario, reader = load_example(path)
    timeline, results = [], []
    for event, job in example_steps(reader, scenario):
        if event["event"] not in {"tray_opened", "tray_closed", "read_completed"}:
            timeline.append(event)
        if job and job["status"] != "running":
            results.append(job)
    return {"asset_types": list(catalog["instruments"]), "timeline": timeline, "reads": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", type=Path, default=ROOT / "examples" / "absorbance_reader.toml")
    args = parser.parse_args()
    print(json.dumps(run_example(args.scenario), indent=2, allow_nan=False))


# These names are embedded in stored pickles. Keep those records readable and
# retain their byte representation even though the module has moved.
if __name__ != "__main__":
    existing = sys.modules.get("absorbance_reader")
    if existing is None or getattr(existing, "_labdojo_labware_alias", False):
        sys.modules["absorbance_reader"] = sys.modules[__name__]
    Well.__module__ = Plate.__module__ = "absorbance_reader"


if __name__ == "__main__":
    main()
