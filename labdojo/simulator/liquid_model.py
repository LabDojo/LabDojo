"""Liquid-handling error model for the dilution task v2 (pure standard library).

Implements docs/evidence/liquid_error_model.md sections 3 to 7: per-transfer knobs, hidden
machine parameters sampled per instance, a single-channel transfer with systematic
and random volume error, plate-height offset and tip blocking, stratification and
mixing, tip film carryover, an (assumed) viscous lag, timing, and hash-derived noise.

The module never mutates its inputs. Wells are the caller's frozen dataclass
(``absorbance_reader.Well``: ``volume_ul``, ``dye_nmol``, ``inhomogeneity``,
``droplet_ul``, plus the sample_state ``components``) and are updated with
``dataclasses.replace``. Every component moves with the same arithmetic and noise as dye
(sample_state.py describes the solute and particulate rules). Reservoirs are
homogeneous, unlimited sources. The integration into ``Workcell.pipette`` is done
elsewhere; this module only computes one transfer at a time.

Evidence levels follow spec section 6:
    spec        vendor specification or standard
    measured    independent or vendor measurement
    fitted      derived by this project from a few published data points
    assumption  no literature value; chosen by this project
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
import hashlib
from math import exp, isfinite
import random
import sys

from labdojo.simulator import pipetting
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.sample_state import EMPTY, ComponentState


# ---------------------------------------------------------------------------
# Parameter table. Every number used by sample_machine and the fixed parameter
# sets lives here. "range" entries are sampled uniformly per instance; "value"
# entries are fixed. Sources refer to literature/survey/05_liquid_handling_error_models.md
# (survey) and docs/evidence/liquid_error_model.md (spec).
# ---------------------------------------------------------------------------

PARAMETERS = {
    # 5.2 volume error
    "b_rel": {
        "range": (-0.003, 0.003), "evidence": "fitted",
        "source": "survey 2.1 Flex single-channel 5-1000 uL spec (+-5%, +-0.5%, +-0.5% at 5, 50, 200 uL); spec 6",
        "note": "proportional systematic bias",
    },
    "b_abs_ul": {
        "range": (-0.1, 0.1), "evidence": "fitted",
        "source": "same fit as b_rel; spec 6",
        "note": "constant systematic bias, uL",
    },
    "sigma0_ul": {
        "value": 0.125, "evidence": "fitted",
        "source": "survey 2.1 Flex spec 2.5% CV at 5 uL and 0.15% CV at 200 uL; spec 6",
        "note": "constant random term, uL",
    },
    "c_rel": {
        "value": 0.00136, "evidence": "fitted",
        "source": "same fit as sigma0; predicts 0.28% CV at 50 uL against 0.3% spec",
        "note": "proportional random term",
    },
    "k_noise": {
        "range": (0.3, 1.0), "evidence": "measured",
        "source": "spec values are upper limits; Opentrons GEN2 white paper P20 measured 1.64% CV at 1 uL vs 5% spec (survey 2.1)",
        "note": "instance noise scale",
    },
    # 5.1 height and blocking
    "dz_mm": {
        "range": (-0.5, 0.5), "evidence": "assumption",
        "source": "OT-2 GEN2 white paper mentions +-1 mm for tip handling, text incomplete (survey 2.4, 5.3)",
        "note": "plate-position height calibration error",
    },
    "z_block_mm": {
        "range": (0.0, 0.3), "evidence": "assumption",
        "source": "no literature value (survey 5.3)",
        "note": "blocking when z_eff < z_block",
    },
    "block_factor": {
        "range": (0.3, 1.0), "evidence": "assumption",
        "source": "no literature value (survey 5.3)",
        "note": "volume multiplier while blocked",
    },
    "block_cv": {
        "range": (0.10, 0.20), "evidence": "assumption",
        "source": "CV scale taken from Agilent bottom-mix data, 15% CV at 0.1 mm (survey 2.3)",
        "note": "extra relative scatter while blocked",
    },
    # 5.3 and 5.5 stratification
    "carry_excess": {
        "range": (0.2, 0.4), "evidence": "measured",
        "source": "Agilent 5990-3647EN extrapolated carry 0.61 (lower end) and VERID 68-70% carry (upper end); survey 5.2, spec 6",
        "note": ("kappa*u0_bottom of spec 6, read as the relative excess of the next aspiration in a 1:1 "
                 "bottom dispense without mixing. With 5.5 the 1:1 dispense gives u = u0/2, so "
                 "u0_bottom = 2*carry_excess/kappa"),
    },
    "kappa": {
        "value": 1.0, "evidence": "assumption",
        "source": "normalisation; only kappa*u is identified by the data",
        "note": "aspirated concentration excess per unit inhomogeneity",
    },
    "u0_z_low_mm": {
        "value": 0.5, "evidence": "assumption",
        "source": "spec 5.5 function shape",
        "note": "u0(z) = u0_bottom for z_eff <= this height",
    },
    "u0_z_half_mm": {
        "value": 3.0, "evidence": "assumption",
        "source": "spec 5.5 function shape",
        "note": "u0(z) falls linearly to u0_bottom/2 at this height and stays there above it",
    },
    # 5.6 mixing
    "eta_max": {
        "range": (0.6, 0.7), "evidence": "fitted",
        "source": "Agilent 5990-3647EN table 3: 3 cycles at >= 300 uL/s reach 1:1.98; survey 5.2",
        "note": "per-cycle mixing efficiency under ideal height, flow and volume",
    },
    "eta_slow": {
        "range": (0.2, 0.3), "evidence": "fitted",
        "source": "Agilent 5990-3647EN table 1, 100 uL/s at 2 mm; survey 5.2",
        "note": "eta at 100 uL/s and 2 mm; sets q_sat = 100 * eta_max / eta_slow",
    },
    "eta_bottom": {
        "range": (0.12, 0.18), "evidence": "fitted",
        "source": "Agilent 5990-3647EN table 2; survey 5.2",
        "note": ("eta at z_eff <= 0.5 mm. Interpreted at the table 2 conditions (100 uL/s), so "
                 "g_z(bottom) = eta_bottom / eta_slow"),
    },
    "g_z_full_mm": {
        "value": 2.0, "evidence": "assumption",
        "source": "shape assumption; 2 mm is the Agilent reference height",
        "note": "g_z rises linearly from g_z(0.5 mm) to 1 at this height",
    },
    "g_v_saturation": {
        "value": 0.3, "evidence": "assumption",
        "source": "no data; Agilent used V_mix/V_well = 0.5",
        "note": "g_V = min(1, (V_mix/V_well) / this)",
    },
    # 5.4 tip film
    "f_film_water": {
        "range": (0.001, 0.005), "evidence": "measured",
        "source": "Opentrons viscous liquid app note, water loss (table units inconsistent); survey 2.2, 5.4",
        "note": "film fraction of the wetted volume for aqueous dye",
    },
    "f_film_glycerol_50": {
        "value": 0.027, "evidence": "measured",
        "source": "Rainin white paper, 50% glycerol 2.7% in standard 200 uL tips; survey 2.2",
        "note": "film fraction for 50% glycerol",
    },
    "f_film_ethanol_80": {
        "value": 0.01, "evidence": "assumption",
        "source": "not measured; Rainin reports 1% to 2.8% for 50% organic solvents (survey 2.2)",
        "note": "film fraction for 80% ethanol",
    },
    # 5.7 viscous lag (assumed form, survey 5.7)
    "mu_water_mpas": {
        "value": 1.0, "evidence": "assumption",
        "source": "approximate room-temperature value, not checked in the survey",
        "note": "viscosity, mPa s",
    },
    "mu_ethanol_80_mpas": {
        "value": 1.8, "evidence": "assumption",
        "source": "approximate value, not checked in the survey; lag disabled for this liquid by default",
        "note": "viscosity, mPa s",
    },
    "mu_glycerol_50_mpas": {
        "value": 6.0, "evidence": "assumption",
        "source": "approximate handbook value, not checked in the survey",
        "note": "viscosity, mPa s",
    },
    "tau_w_s": {
        "value": 0.163, "evidence": "assumption",
        "source": "chosen so that tau = 0.4 s for glycerol_50; needs gravimetric calibration (spec 5.7)",
        "note": "lag time constant for water",
    },
    "alpha": {
        "value": 0.5, "evidence": "assumption",
        "source": "survey 5.7: Opentrons delays grow much slower than viscosity, so alpha < 1",
        "note": "tau = tau_w * (mu / mu_w) ** alpha",
    },
    # 5.8 timing
    "tip_change_s": {
        "value": 6.0, "evidence": "assumption",
        "source": "no measurement; drop plus pick-up",
        "note": "added when tip == 'new'",
    },
}

# Spec 7: dominant problem per instance. Each entry overrides the listed parameters
# with a uniform range. The extra z_block range for low_deck and the eta_max range
# for stratification are this project's choices ("pushed to one end"), not data.
QUIRKS = ("stratification", "carryover", "small_volume_bias", "low_deck", "mild")
QUIRK_OVERRIDES = {
    "stratification": {"carry_excess": (0.35, 0.40), "eta_max": (0.30, 0.45)},
    "carryover": {"f_film_water": (0.01, 0.02)},
    "small_volume_bias": {"b_abs_ul": (-1.0, -0.5)},
    "low_deck": {"dz_mm": (-1.0, -0.8), "z_block_mm": (0.2, 0.3)},
    "mild": {},  # all sampled parameters at the centre of their ranges
}

# Spec 3: liquid-class presets. Numbers are defined by this project (not vendor values);
# names follow the three Opentrons Flex built-in classes.
LIQUID_CLASSES = {
    "water": {"aspirate_flow_ul_s": 150.0, "dispense_flow_ul_s": 150.0, "delay_s": 0.5},
    "ethanol_80": {"aspirate_flow_ul_s": 100.0, "dispense_flow_ul_s": 100.0, "delay_s": 0.5},
    "glycerol_50": {"aspirate_flow_ul_s": 50.0, "dispense_flow_ul_s": 50.0, "delay_s": 2.0},
}
LIQUIDS = tuple(LIQUID_CLASSES)

TRANSFER_FIELDS = ("stock", "source_well", "well", "volume_ul")
KNOB_DEFAULTS = {
    "liquid_class": "water",
    "aspirate_height_mm": 1.0,
    "dispense_height_mm": 1.0,
    "tip": "reuse",
    "lld": False,
}
HEIGHT_RANGE = (0.0, 10.0)
FLOW_RANGE = (1.0, 300.0)
MIX_REPETITIONS = (0, 20)

# Evidence for the numbers above (QUIRK_OVERRIDES, LIQUID_CLASSES, KNOB_DEFAULTS, the knob limits)
# and for a few constants written inline in the model functions below. Same convention as
# PARAMETERS plus a unit; documentation only (sample_machine iterates PARAMETERS, not this table).
# parameter_registry.py --check compares every entry with the live constant.
PRESET_PARAMETERS = {
    # Spec 7 quirk classes: ranges that replace the PARAMETERS ranges for one quirk.
    "quirk.draw": {
        "choices": QUIRKS, "unit": "-", "evidence": "assumption",
        "source": "spec 7: each dominant problem equally likely per instance",
    },
    "quirk.stratification.carry_excess": {
        "range": (0.35, 0.40), "unit": "1", "evidence": "measured",
        "source": "upper end of carry_excess, VERID 68-70% carry without mixing (survey 5.2); spec 7",
    },
    "quirk.stratification.eta_max": {
        "range": (0.30, 0.45), "unit": "1", "evidence": "assumption",
        "source": "project choice below the Agilent fit 0.6-0.7 (spec deviation 4)",
    },
    "quirk.carryover.f_film_water": {
        "range": (0.01, 0.02), "unit": "1", "evidence": "assumption",
        "source": "spec 7: a strongly adsorbing dye; 2 to 20 times the measured aqueous film, no data",
    },
    "quirk.small_volume_bias.b_abs_ul": {
        "range": (-1.0, -0.5), "unit": "uL", "evidence": "assumption",
        "source": "spec 7: a machine uncalibrated at low volume; outside the fitted +-0.1 uL",
    },
    "quirk.low_deck.dz_mm": {
        "range": (-1.0, -0.8), "unit": "mm", "evidence": "assumption",
        "source": "spec 7: deck plate position too low; outside the assumed +-0.5 mm",
    },
    "quirk.low_deck.z_block_mm": {
        "range": (0.2, 0.3), "unit": "mm", "evidence": "assumption",
        "source": "upper end of z_block_mm, project choice (spec deviation 4)",
    },
    # Spec 3 liquid-class presets.
    **{f"liquid_class.{liquid}.{key}": {
        "value": value, "unit": {"delay_s": "s"}.get(key, "uL/s"), "evidence": "assumption",
        "source": "spec 3: project-defined preset; names follow the Opentrons Flex built-in classes, values are not vendor values",
    } for liquid, preset in LIQUID_CLASSES.items() for key, value in preset.items()},
    # Spec 3 knob defaults and limits.
    "knob.default_height_mm": {
        "value": 1.0, "unit": "mm", "evidence": "spec",
        "source": "spec 3: Opentrons documentation default well-bottom clearance, aspirate and dispense",
    },
    "knob.height_range_mm": {
        "range": HEIGHT_RANGE, "unit": "mm", "evidence": "assumption",
        "source": "interface limit chosen by this project (spec 3)",
    },
    "knob.flow_range_ul_s": {
        "range": FLOW_RANGE, "unit": "uL/s", "evidence": "assumption",
        "source": "interface limit chosen by this project (spec 3)",
    },
    "knob.mix_repetitions": {
        "range": MIX_REPETITIONS, "unit": "cycles", "evidence": "assumption",
        "source": "interface limit chosen by this project (spec 3)",
    },
    # Constants written inline in the functions below.
    "inline.dead_volume_below_tip": {
        "value": True, "unit": "-", "evidence": "assumption",
        "source": "spec 5.2: liquid below the tip opening (well_area * z_eff) cannot be drawn; no measured dead volume",
    },
    "inline.viscous_lag_liquids": {
        "value": ("glycerol_50",), "unit": "-", "evidence": "assumption",
        "source": "spec 5.7: lag applied to glycerol_50 only; disabled for ethanol_80 by default",
    },
    "inline.eta_slow_reference_flow_ul_s": {
        "value": 100.0, "unit": "uL/s", "evidence": "measured",
        "source": "flow of the eta_slow condition, Agilent 5990-3647EN table 1 (survey 5.2); q_sat = 100 * eta_max / eta_slow",
    },
    "inline.u0_far_factor": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "spec 5.5 function shape: u0 far from the bottom is half of u0_bottom",
    },
    "inline.mix_cycle_strokes": {
        "value": 2.0, "unit": "strokes", "evidence": "assumption",
        "source": "spec 5.8: one mix cycle aspirates and dispenses mix_ul at the dispense flow",
    },
}


# Continuous vertical stratification (opt-in). A machine selects it with
# machine["stratification_profile"] = "continuous" (see continuous_profile); every sampled and named
# machine lacks the key and keeps the binary rule of spec 5.3 bit for bit. The profile is
#     c(z) = cbar * (1 + a * u * f_p(z / H)),   f_p(s) = ((p + 1) * (1 - s) ** p - 1) / p
# with u the well's inhomogeneity, a the amplitude and p the shape: f_p(0) = +1 at the bottom, its mean
# over the column is 0 (mass is conserved), p = 1 is linear (top -1) and larger p loads the excess into a
# thin bottom layer (top -1/p). A well stores the shape it actually has as ``strata`` (deviation per
# equal-volume layer, bottom first), so draws, dispenses and mixing keep the remaining profile consistent.
# Every number is an assumption (no measured vertical profiles of dye in a 96-well column).
PROFILE_LAYERS = 48
DRAW_ZONE_MM = 1.0
PROFILE_PARAMETERS = {
    "profile.mode_default": {
        "value": "binary", "unit": "-", "evidence": "assumption",
        "source": "selection rule of this project: machines without stratification_profile keep the binary rule of spec 5.3",
    },
    "profile.layers": {
        "value": PROFILE_LAYERS, "unit": "layers", "evidence": "assumption",
        "source": "numerical resolution of the stored profile (equal-volume layers); about 0.13 mm per layer in a 200 uL, 32 mm2 well",
    },
    "profile.amplitude": {
        "range": (0.0, 1.0), "unit": "1", "evidence": "assumption",
        "source": "continuous analogue of kappa (spec 5.3): local excess a * u * f at the bottom; tasks draw it per instance",
    },
    "profile.shape_p": {
        "range": (1.0, 6.0), "unit": "1", "evidence": "assumption",
        "source": "shape family chosen by this project: 1 linear, 6 strongly bottom-loaded; no measured dye profiles",
    },
    "profile.draw_zone_mm": {
        "value": DRAW_ZONE_MM, "unit": "mm", "evidence": "assumption",
        "source": "smallest liquid slab around the tip opening that one aspiration draws from (larger draws take their own height v / A); no measurement",
    },
}


def continuous_profile(machine, amplitude, shape, draw_zone_mm=DRAW_ZONE_MM):
    """Copy of a machine that uses the continuous vertical profile instead of the binary rule."""
    for value, name, low, high in ((amplitude, "amplitude", 0.0, 1.0), (shape, "shape", 1.0, 50.0),
                                   (draw_zone_mm, "draw_zone_mm", 0.0, 100.0)):
        _real(value, name, low, high)
    return dict(machine, stratification_profile="continuous", profile_amplitude=float(amplitude),
                profile_shape=float(shape), draw_zone_mm=float(draw_zone_mm))


def inert_bead_depth_profile(machine):
    """Copy of a machine that draws profiled inert calibration beads by liquid-layer volume from z_level.

    Opt-in Phase 2 depth-draw path restricted to pure water and ``sample_state.CALIBRATION_BEADS``
    carrying a non-empty ``ComponentState.profile``. Default and named machines omit
    ``particulate_profile_mode`` and keep the legacy proportional particulate draw bit for bit.
    """
    if not isinstance(machine, dict):
        raise TypeError("machine must be a parameter dict")
    return dict(machine, particulate_profile_mode="layered")


def _layer_boundaries_ul(column_ul, layers):
    """Cumulative bottom-to-surface equal-volume layer boundaries in float64 uL."""
    if layers < 1:
        raise ValueError("layers must be a positive integer")
    if column_ul <= 0.0:
        return (0.0,) * (layers + 1)
    return (0.0, *((index * column_ul) / layers for index in range(1, layers)), float(column_ul))


def _snap_inlet_ul(z_level, well_area_mm2, column_ul, boundaries):
    """Map fixed tip height z_level (mm) to uL, snapping exact reported layer or surface heights."""
    if z_level <= 0.0:
        return 0.0
    if column_ul > 0.0:
        for boundary_ul in boundaries[1:]:
            if z_level == boundary_ul / well_area_mm2:
                return boundary_ul
    return well_area_mm2 * z_level


def _canonical_profile_shares(shares):
    """Clamp tiny floating-point overshoot above 1.0 and return (suspended, profile_tuple)."""
    clamped = tuple(0.0 if value <= 0.0 else float(value) for value in shares)
    total = sum(clamped)
    if total > 1.0:
        if total > 1.0 + 1e-9:
            raise ValueError(f"profile layer shares sum to {total}, which exceeds 1.0")
        clamped = tuple(value / total for value in clamped)
        total = 1.0
    return min(1.0, max(0.0, total)), clamped


def _draw_inert_bead_profile(item, column_ul, inlet_ul, v_liq, boundaries):
    """(drawn, remaining state) for a fixed-height draw of v_liq from profiled CALIBRATION_BEADS.

    Draws from the contiguous slab ``[low_ul, high_ul]`` starting at the fixed tip coordinate
    ``inlet_ul`` (clamped inside ``[0, column_ul]`` when dead_volume is disabled), using unified
    double-precision uL boundaries and exact boundary snapping. Bottom sediment (``1 - suspended``)
    is never disturbed (``sediment_fraction=0.0``). Remaining layers collapse in order and regrid
    conservatively back onto equal-volume layers of the remaining column.
    """
    layers = len(item.profile)
    if column_ul <= 0.0 or v_liq <= 0.0 or item.amount == 0.0:
        return 0.0, item
    if item.suspended == 0.0:
        return 0.0, item
    if v_liq >= column_ul:
        kept, taken = sample_state.split_profile(item, (1.0,) * layers, sediment_fraction=0.0)
        return taken.amount, kept

    max_low = column_ul - v_liq
    low_ul = min(max(inlet_ul, 0.0), max_low) if max_low > 0.0 else 0.0
    high_ul = None
    for boundary_ul in boundaries[1:]:
        if boundary_ul > low_ul and v_liq == boundary_ul - low_ul:
            high_ul = boundary_ul
            break
    if high_ul is None:
        high_ul = min(column_ul, low_ul + v_liq)

    layer_fractions = []
    kept_ul = []
    if high_ul <= low_ul:
        # Sub-ULP positive draw: take proportionally from the single layer containing low_ul.
        target_idx = layers - 1
        for idx in range(layers):
            if boundaries[idx + 1] > low_ul:
                target_idx = idx
                break
        for idx in range(layers):
            vol_i = boundaries[idx + 1] - boundaries[idx]
            if idx == target_idx and vol_i > 0.0:
                layer_fractions.append(min(1.0, max(0.0, v_liq / vol_i)))
                kept_ul.append(max(0.0, vol_i - v_liq))
            else:
                layer_fractions.append(0.0)
                kept_ul.append(vol_i)
    else:
        for idx in range(layers):
            b_lo, b_hi = boundaries[idx], boundaries[idx + 1]
            vol_i = b_hi - b_lo
            if vol_i <= 0.0 or high_ul <= b_lo or low_ul >= b_hi:
                rem_i, keep_i = 0.0, vol_i
            elif low_ul <= b_lo and high_ul >= b_hi:
                rem_i, keep_i = vol_i, 0.0
            elif low_ul > b_lo and high_ul >= b_hi:
                keep_i = low_ul - b_lo
                rem_i = b_hi - low_ul
            elif low_ul <= b_lo and high_ul < b_hi:
                rem_i = high_ul - b_lo
                keep_i = b_hi - high_ul
            else:
                rem_i = high_ul - low_ul
                keep_i = (low_ul - b_lo) + (b_hi - high_ul)
            frac_i = min(1.0, max(0.0, rem_i / vol_i)) if vol_i > 0.0 else 0.0
            layer_fractions.append(frac_i)
            kept_ul.append(max(0.0, keep_i))

    kept_raw, taken = sample_state.split_profile(item, tuple(layer_fractions), sediment_fraction=0.0)
    left_ul = sum(kept_ul)
    if left_ul <= 0.0 or kept_raw.amount == 0.0 or kept_raw.suspended == 0.0:
        return taken.amount, kept_raw

    # Collapse remaining layers in order and regrid conservatively onto equal-volume layers.
    new_boundaries = _layer_boundaries_ul(left_ul, layers)
    new_shares = [0.0] * layers
    last_kept_idx = max(idx for idx, seg_vol in enumerate(kept_ul) if seg_vol > 0.0)
    cum_lo = 0.0
    for idx in range(layers):
        seg_vol = kept_ul[idx]
        if seg_vol <= 0.0:
            continue
        cum_hi = left_ul if idx == last_kept_idx else min(left_ul, cum_lo + seg_vol)
        seg_share = kept_raw.profile[idx]
        if seg_share > 0.0:
            overlaps = []
            for j in range(layers):
                ov = min(cum_hi, new_boundaries[j + 1]) - max(cum_lo, new_boundaries[j])
                if ov > 0.0:
                    overlaps.append((j, ov))
            if overlaps:
                total_ov = sum(ov for _, ov in overlaps)
                assigned = 0.0
                for pos, (j, ov) in enumerate(overlaps):
                    if pos == len(overlaps) - 1:
                        portion = max(0.0, seg_share - assigned)
                    else:
                        portion = seg_share * (ov / total_ov)
                        assigned += portion
                    new_shares[j] += portion
        cum_lo = cum_hi

    new_suspended, new_profile = _canonical_profile_shares(new_shares)
    kept = ComponentState(kept_raw.amount, kept_raw.properties, new_suspended, profile=new_profile)
    return taken.amount, kept


def draw_inert_depth(
    source,
    draw_ul,
    *,
    aspirate_height_mm,
    well_area_mm2,
    dead_volume=True,
):
    """Draw pure water, inert dye/solutes, and inert CALIBRATION_BEADS at fixed height ``aspirate_height_mm``.

    Minimal single-well depth-draw entry shared with LabWorld transactions, reusing
    ``_layer_boundaries_ul``, ``_snap_inlet_ul``, ``_draw_inert_bead_profile``, and
    ``_draw_particulate`` without modifying ``transfer()`` or legacy defaults.
    Depth-dependent layered aspiration is strictly scoped to pure water, inert solutes, and
    ``CALIBRATION_BEADS``; any residual components follow existing bulk ``sample_state.split``
    without extending depth-dependent sampling to other particulates or cells and without
    raising hidden-component S2 rejections.
    Wall droplets (``source.droplet_ul``) are always excluded from column height and aspiration,
    and bottom sediment (``1 - suspended``) is never disturbed.

    Returns ``(remaining_well, drawn_ul, taken_dye_nmol, taken_components, conditions)``.
    """
    if isinstance(draw_ul, bool) or not isinstance(draw_ul, (int, float)) or not isfinite(draw_ul) or draw_ul < 0:
        raise ValueError("draw_ul must be a finite nonnegative number")
    if (
        isinstance(aspirate_height_mm, bool)
        or not isinstance(aspirate_height_mm, (int, float))
        or not isfinite(aspirate_height_mm)
        or aspirate_height_mm < 0
    ):
        raise ValueError("aspirate_height_mm must be a finite nonnegative number")
    if (
        isinstance(well_area_mm2, bool)
        or not isinstance(well_area_mm2, (int, float))
        or not isfinite(well_area_mm2)
        or well_area_mm2 <= 0
    ):
        raise ValueError("well_area_mm2 must be a finite positive number")
    if not isinstance(dead_volume, bool):
        raise TypeError("dead_volume must be a bool")

    requested_ul = float(draw_ul)
    if requested_ul == 0.0:
        return source, 0.0, 0.0, EMPTY, ()

    total_ul = float(source.volume_ul)
    droplet_ul = float(getattr(source, "droplet_ul", 0.0))
    accessible_ul = max(0.0, total_ul - droplet_ul)
    if total_ul <= 0.0 or accessible_ul <= 0.0:
        return source, 0.0, 0.0, EMPTY, ("air_aspirated",)

    source_components = getattr(source, "components", EMPTY)
    z_level = float(aspirate_height_mm)
    area = float(well_area_mm2)
    bead_item = source_components.get(sample_state.CALIBRATION_BEADS)
    layered_bead_active = bead_item is not None and bool(bead_item.profile)
    boundaries = (
        _layer_boundaries_ul(accessible_ul, len(bead_item.profile))
        if layered_bead_active
        else (0.0, float(accessible_ul))
    )
    inlet_ul = _snap_inlet_ul(z_level, area, accessible_ul, boundaries)
    dead_ul = inlet_ul if dead_volume else 0.0
    available = max(0.0, accessible_ul - dead_ul)
    v_liq = min(requested_ul, available)
    conditions = ("air_aspirated",) if v_liq < requested_ul else ()
    if v_liq <= 0.0:
        return source, 0.0, 0.0, EMPTY, conditions

    full_drain = droplet_ul == 0.0 and v_liq >= total_ul
    if full_drain:
        new_source_ul = 0.0
    elif dead_volume and accessible_ul >= dead_ul and v_liq == available:
        new_source_ul = dead_ul + droplet_ul
    else:
        new_source_ul = max(droplet_ul, total_ul - v_liq)

    taken_dye = source.dye_nmol if full_drain else min(source.dye_nmol, max(0.0, source.dye_nmol * (v_liq / total_ul)))
    kept_dye = 0.0 if full_drain else max(0.0, source.dye_nmol - taken_dye)

    if not source_components:
        kept_comps = EMPTY
        taken_comps = EMPTY
    else:
        kept_map = {}
        taken_map = {}
        other_map = {}
        fraction = 1.0 if full_drain else min(1.0, v_liq / total_ul)
        for name, item in source_components.items():
            if name == sample_state.CALIBRATION_BEADS:
                if layered_bead_active:
                    drawn_amt, left_state = _draw_inert_bead_profile(
                        item, accessible_ul, inlet_ul, v_liq, boundaries
                    )
                else:
                    drawn_amt, left_state = _draw_particulate(item, total_ul, v_liq)
                kept_map[name] = left_state
                taken_map[name] = ComponentState(drawn_amt, item.properties)
            elif _is_solute(name):
                drawn_amt = item.amount if full_drain else min(item.amount, max(0.0, item.amount * fraction))
                kept_amt = 0.0 if full_drain else max(0.0, item.amount - drawn_amt)
                kept_map[name] = ComponentState(kept_amt, item.properties)
                taken_map[name] = ComponentState(drawn_amt, item.properties)
            else:
                other_map[name] = item
        if other_map:
            other_kept, other_taken = sample_state.split(sample_state.components(other_map), fraction)
            kept_map.update(other_kept)
            taken_map.update(other_taken)
        kept_comps = sample_state.components(kept_map)
        taken_comps = sample_state.components(taken_map)

    changes = {"components": kept_comps} if source_components else {}
    remaining = sample_state.drained(source, volume_ul=new_source_ul, dye_nmol=kept_dye, **changes)
    return remaining, v_liq, taken_dye, taken_comps, conditions


def profile_shape_mean(s_low, s_high, shape):
    """Mean of f_p over the relative heights [s_low, s_high] (0 bottom, 1 top)."""
    if s_high <= s_low:
        s = min(1.0, max(0.0, s_low))
        return ((shape + 1.0) * (1.0 - s) ** shape - 1.0) / shape
    upper = (1.0 - s_low) ** (shape + 1.0) - (1.0 - s_high) ** (shape + 1.0)
    return (upper / (s_high - s_low) - 1.0) / shape


def default_strata(machine, layers=PROFILE_LAYERS):
    """The layered shape a fresh dispense creates: a * (layer mean of f_p), bottom first."""
    amplitude, shape = machine["profile_amplitude"], machine["profile_shape"]
    return tuple(amplitude * profile_shape_mean(index / layers, (index + 1) / layers, shape)
                 for index in range(layers))


def _strata_of(well, machine):
    return tuple(getattr(well, "strata", ()) or ()) or default_strata(machine)


def _continuous_draw(source, z_level, v_liq, well_area_mm2, machine):
    """(drawn fraction of every solute, strata left) for a draw of v_liq around the tip at z_level.

    The draw zone is a slab of thickness max(v_liq / A, draw_zone_mm) centred on the tip opening and
    shifted inside the liquid column; it gives up the same fraction of every layer it covers. The
    remaining layers collapse in order and are regridded to equal volumes."""
    volume, u = source.volume_ul, source.inhomogeneity
    if volume <= 0 or v_liq <= 0:
        return 0.0, getattr(source, "strata", ())
    if v_liq >= volume:
        return 1.0, ()
    if u <= 0:
        return v_liq / volume, getattr(source, "strata", ())
    shape = _strata_of(source, machine)
    layers = len(shape)
    height = volume / well_area_mm2
    thickness = min(height, max(v_liq / well_area_mm2, machine["draw_zone_mm"]))
    low = min(max(z_level - thickness / 2.0, 0.0), height - thickness)
    high = low + thickness
    share = v_liq / (thickness * well_area_mm2)
    layer_ul, layer_mm = volume / layers, height / layers
    relative = [max(0.0, 1.0 + u * value) for value in shape]
    removed = []
    for index in range(layers):
        overlap = max(0.0, min(high, (index + 1) * layer_mm) - max(low, index * layer_mm))
        removed.append(min(layer_ul, share * overlap * well_area_mm2))
    total = sum(r * layer_ul for r in relative)
    drawn = sum(r * dv for r, dv in zip(relative, removed))
    fraction = min(1.0, max(0.0, drawn / total)) if total > 0 else v_liq / volume
    # Collapse the remaining layers and regrid them to equal volumes.
    kept = [layer_ul - dv for dv in removed]
    left_ul = sum(kept)
    if left_ul <= 0:
        return fraction, ()
    target = left_ul / layers
    amounts, index, used = [], 0, 0.0
    for _ in range(layers):
        need, amount = target, 0.0
        while need > 1e-15 and index < layers:
            take = min(need, kept[index] - used)
            amount += take * relative[index]
            need -= take
            used += take
            if kept[index] - used <= 1e-15:
                index, used = index + 1, 0.0
        amounts.append(amount)
    mean = sum(amounts) / left_ul
    if mean <= 0:
        return fraction, ()
    return fraction, tuple((amount / target / mean - 1.0) / u for amount in amounts)


def _continuous_dispense_strata(dest, created, kept, machine):
    """Shape after a dispense into a filled well: the mix of the new layering (default shape, weight
    ``created``) and the well's own shape (weight ``kept``), the same weights as the u update of spec 5.5.
    The old shape is kept on relative height while the column grows (an approximation)."""
    total = created + kept
    if total <= 0:
        return ()
    fresh = default_strata(machine)
    old = _strata_of(dest, machine)
    if len(old) != len(fresh):
        old = tuple(old[min(len(old) - 1, index * len(old) // len(fresh))] for index in range(len(fresh)))
    return tuple((created * a + kept * b) / total for a, b in zip(fresh, old))


# ---------------------------------------------------------------------------
# Knob validation (spec 3)
# ---------------------------------------------------------------------------

def _real(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return float(value)


def validate_knobs(transfer, *, min_transfer_ul=5.0, tip_capacity_ul=200.0, nominal_dest_ul=None, extended=False,
                   sensor=False):
    """Return the knobs of one transfer dict with preset defaults filled in.

    ``transfer`` may also carry the existing fields (stock, source_well, well, volume_ul);
    they are ignored here. Unknown keys and out-of-range values raise ValueError.
    ``nominal_dest_ul`` is the destination's nominal volume after the dispense, used for
    the mix-volume limit when the caller knows it. The input is not modified.
    ``extended`` (a machine with the pipetting mechanisms) also accepts pipetting.EXTENDED_KNOBS and SAMPLE_KNOBS and returns
    them under knobs["pipetting"]; ``sensor`` allows lld true there.
    """
    if not isinstance(transfer, dict):
        raise ValueError("A transfer must be a dict")
    allowed = set(TRANSFER_FIELDS) | set(KNOB_DEFAULTS) | {
        "aspirate_flow_ul_s", "dispense_flow_ul_s", "mix"} | (set(pipetting.EXTENDED_KNOBS + pipetting.SAMPLE_KNOBS) if extended else set())
    unknown = sorted(set(transfer) - allowed)
    if unknown:
        raise ValueError(f"Unknown transfer fields: {', '.join(unknown)}")
    liquid_class = transfer.get("liquid_class", KNOB_DEFAULTS["liquid_class"])
    if liquid_class not in LIQUID_CLASSES:
        raise ValueError(f"liquid_class must be one of {', '.join(LIQUIDS)}")
    preset = LIQUID_CLASSES[liquid_class]
    knobs = {"liquid_class": liquid_class}
    for name in ("aspirate_height_mm", "dispense_height_mm"):
        knobs[name] = _real(transfer.get(name, KNOB_DEFAULTS[name]), name, *HEIGHT_RANGE)
    for name in ("aspirate_flow_ul_s", "dispense_flow_ul_s"):
        knobs[name] = _real(transfer.get(name, preset[name]), name, *FLOW_RANGE)
    knobs["delay_s"] = preset["delay_s"]

    mix = transfer.get("mix")
    if mix is None:
        knobs["mix"] = {"repetitions": 0, "volume_ul": 0.0}
    else:
        if not isinstance(mix, dict) or set(mix) - {"repetitions", "volume_ul"}:
            raise ValueError("mix must be {repetitions, volume_ul}")
        reps = mix.get("repetitions", 0)
        if isinstance(reps, bool) or not isinstance(reps, int) or not MIX_REPETITIONS[0] <= reps <= MIX_REPETITIONS[1]:
            raise ValueError("mix.repetitions must be an integer from 0 to 20")
        if reps == 0 and "volume_ul" not in mix:
            knobs["mix"] = {"repetitions": 0, "volume_ul": 0.0}
        else:
            if "volume_ul" not in mix:
                raise ValueError("mix.volume_ul is required when repetitions > 0")
            upper = tip_capacity_ul if nominal_dest_ul is None else min(tip_capacity_ul, nominal_dest_ul)
            if upper < min_transfer_ul:
                raise ValueError("mix.volume_ul has no valid range for this destination")
            volume = _real(mix["volume_ul"], "mix.volume_ul", min_transfer_ul, upper)
            knobs["mix"] = {"repetitions": reps, "volume_ul": volume}

    tip = transfer.get("tip", KNOB_DEFAULTS["tip"])
    if tip not in ("new", "reuse"):
        raise ValueError("tip must be 'new' or 'reuse'")
    knobs["tip"] = tip
    lld = transfer.get("lld", KNOB_DEFAULTS["lld"])
    if not isinstance(lld, bool):
        raise ValueError("lld must be a boolean")
    if extended:
        knobs["pipetting"] = pipetting.validate(transfer, knobs, sensor=sensor, tip_capacity_ul=tip_capacity_ul)
        knobs["lld"] = knobs["pipetting"]["lld"]
        return knobs
    if lld:
        raise ValueError("Liquid-level detection is disabled in this simulation profile; lld must be false")
    knobs["lld"] = False
    return knobs


# ---------------------------------------------------------------------------
# Hash-derived randomness (spec 5.9)
# ---------------------------------------------------------------------------

def _check_key(key):
    if isinstance(key, (str, int)) and not isinstance(key, bool):
        return
    if isinstance(key, tuple) and key and all(isinstance(k, (str, int)) and not isinstance(k, bool) for k in key):
        return
    raise ValueError("event_key must be a str, an int or a non-empty tuple of them")


def rng_for(seed, event_key, purpose):
    """Return a random.Random that depends only on (seed, event_key, purpose)."""
    _check_key(event_key)
    digest = hashlib.sha256(repr((int(seed), event_key, str(purpose))).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


# ---------------------------------------------------------------------------
# Machine parameters (spec 6 and 7)
# ---------------------------------------------------------------------------

def _derive(machine):
    """Fill derived parameters (u0_bottom, q_sat, g_z_bottom, film table, viscosities)."""
    m = dict(machine)
    m["u0_bottom"] = min(1.0, 2.0 * m["carry_excess"] / m["kappa"]) if m["kappa"] else 0.0
    m["q_sat_ul_s"] = 100.0 * m["eta_max"] / m["eta_slow"] if m["eta_slow"] > 0 else 1.0
    m["g_z_bottom"] = min(1.0, m["eta_bottom"] / m["eta_slow"]) if m["eta_slow"] > 0 else 1.0
    m["f_film"] = {
        "water": m.pop("f_film_water"),
        "ethanol_80": m.pop("f_film_ethanol_80"),
        "glycerol_50": m.pop("f_film_glycerol_50"),
    }
    m["mu_mpas"] = {
        "water": m.pop("mu_water_mpas"),
        "ethanol_80": m.pop("mu_ethanol_80_mpas"),
        "glycerol_50": m.pop("mu_glycerol_50_mpas"),
    }
    return m


def _centre(name):
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    low, high = entry["range"]
    return (low + high) / 2


def sample_machine(seed, quirk=None):
    """Sample the hidden parameters of one instance.

    ``quirk`` is one of QUIRKS; None draws it from the seed with equal probability.
    Each parameter uses its own hash stream, so the draw of one parameter does not
    depend on which other parameters exist or on the order of sampling.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    if quirk is None:
        quirk = rng_for(seed, "machine", "quirk").choice(QUIRKS)
    if quirk not in QUIRKS:
        raise ValueError(f"quirk must be one of {', '.join(QUIRKS)}")
    overrides = QUIRK_OVERRIDES[quirk]
    raw = {}
    for name, entry in PARAMETERS.items():
        if name in overrides:
            low, high = overrides[name]
            raw[name] = rng_for(seed, "machine", name).uniform(low, high)
        elif "value" in entry:
            raw[name] = entry["value"]
        elif quirk == "mild":
            raw[name] = _centre(name)
        else:
            raw[name] = rng_for(seed, "machine", name).uniform(*entry["range"])
    raw.update(seed=seed, quirk=quirk, viscous_lag_liquids=("glycerol_50",), dead_volume=True)
    return _derive(raw)


def _fixed(**changes):
    raw = {name: _centre(name) for name in PARAMETERS}
    raw.update(seed=0, viscous_lag_liquids=("glycerol_50",), dead_volume=True)
    raw.update(changes)
    return _derive(raw)


# All error terms zero: reproduces proportional ideal pipetting exactly.
IDEAL = _fixed(
    quirk="ideal", b_rel=0.0, b_abs_ul=0.0, k_noise=0.0, dz_mm=0.0, z_block_mm=0.0,
    block_factor=1.0, block_cv=0.0, carry_excess=0.0, f_film_water=0.0,
    f_film_ethanol_80=0.0, f_film_glycerol_50=0.0, viscous_lag_liquids=(), dead_volume=False,
)
# VERID-like: strong stratification (68-70% carry at z = 0, no mixing). No blocking
# at z = 0 and no height offset, so V1 isolates the stratification and mixing terms.
VERID_LIKE = _fixed(
    quirk="verid_like", b_rel=0.0, b_abs_ul=0.0, k_noise=0.5, dz_mm=0.0, z_block_mm=0.0,
    carry_excess=0.38, eta_max=0.65, eta_slow=0.2, eta_bottom=0.14, f_film_water=0.003,
)
# Agilent-like: weaker stratification (extrapolated carry 0.61) and the Bravo mixing fit.
AGILENT_LIKE = _fixed(
    quirk="agilent_like", b_rel=0.0, b_abs_ul=0.0, k_noise=0.5, dz_mm=0.0, z_block_mm=0.0,
    carry_excess=0.22, eta_max=0.6, eta_slow=0.2, eta_bottom=0.14, f_film_water=0.003,
)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def _quiet_components(cls, attribute, *optional):
    """Leave an empty component mapping, and optional fields at their defaults, out of repr and pickled
    state (dye-only objects stay as before). ``optional`` names (field, default) pairs."""
    quiet = {attribute, *(name for name, _ in optional)}
    names = [name for name in cls.__dataclass_fields__ if name not in quiet]

    def __repr__(self):
        text = ", ".join(f"{name}={getattr(self, name)!r}" for name in names)
        extra = getattr(self, attribute)
        text += f", {attribute}={dict(extra)!r}" if extra else ""
        for name, default in optional:
            if getattr(self, name) != default:
                text += f", {name}={getattr(self, name)!r}"
        return f"{type(self).__qualname__}({text})"

    def __getstate__(self):
        state = dict(self.__dict__)
        if not state.get(attribute):
            state.pop(attribute, None)
        for name, default in optional:
            if name in state and state[name] == default:
                state.pop(name)
        return state

    cls.__repr__, cls.__getstate__ = __repr__, __getstate__
    return cls


@dataclass(frozen=True, repr=False)
class Tip:
    """Liquid held by a mounted tip between transfers (film plus any retained liquid)."""
    film_ul: float = 0.0
    film_dye_nmol: float = 0.0
    wet_max_ul: float = 0.0
    # Non-dye components in the film (sample_state), as totals.
    film_components: sample_state.FrozenMap = field(default=EMPTY, hash=False)
    # Air held in the tip below the liquid (fidelity plan 3.1). It stays with a reused tip and leaves with
    # a discarded one; 0 keeps the repr and the pickle as before.
    air_gap_ul: float = field(default=0.0, hash=False)
    # Air-cushion conditioning by the liquid last held (pipetting.py, stage M2): 0 for a fresh tip. Defaults keep
    # the repr and the pickle as before.
    conditioned: float = field(default=0.0, hash=False)
    conditioned_liquid: str = field(default="", hash=False)
    surface_components: sample_state.FrozenMap = field(default=EMPTY, hash=False)
    surface_material: str = field(default="standard", hash=False)

    def __post_init__(self):
        if self.surface_material not in sample_types.SURFACES:
            raise ValueError("Unknown tip surface material")
        object.__setattr__(self, "surface_components", sample_state.components(self.surface_components))
        object.__setattr__(self, "film_components", sample_state.components(self.film_components))
        _real(self.air_gap_ul, "air_gap_ul", 0.0, float("inf"))
        _real(self.conditioned, "conditioned", 0.0, 1.0)


@dataclass(frozen=True, repr=False)
class Reservoir:
    """Homogeneous, unlimited source."""
    dye_mM: float
    liquid: str = "water"
    # Non-dye components (sample_state) as concentrations: amount per uL.
    components: sample_state.FrozenMap = field(default=EMPTY, hash=False)
    # Liquid temperature (sample_state.mix_temperature); None = not tracked, as before.
    temperature_c: float | None = field(default=None, hash=False)

    def __post_init__(self):
        if isinstance(self.dye_mM, bool) or not isinstance(self.dye_mM, (int, float)) or not isfinite(self.dye_mM) or self.dye_mM < 0:
            raise ValueError("dye_mM must be finite and nonnegative")
        if self.liquid not in LIQUIDS and self.liquid not in pipetting.LIQUID_TYPES:
            raise ValueError(f"liquid must be one of {', '.join(pipetting.LIQUID_TYPES)}")
        object.__setattr__(self, "components", sample_state.components(self.components))
        sample_state.check_temperature(self.temperature_c)


_quiet_components(Tip, "film_components", ("air_gap_ul", 0.0), ("conditioned", 0.0), ("conditioned_liquid", ""),
                  ("surface_components", EMPTY), ("surface_material", "standard"))
_quiet_components(Reservoir, "components", ("temperature_c", None))


@dataclass(frozen=True)
class TransferResult:
    source: object
    dest: object
    tip: Tip
    record: dict
    elapsed_s: float
    aspirated_components: object = EMPTY  # non-dye components drawn into the tip (sample_state)
    loaded_tip: Tip | None = None
    stock_drawn_ul: float = 0.0
    aspirate_s: float = 0.0


# Preserve the module name embedded in persisted liquid-state pickles.
sys.modules.setdefault("liquid_model", sys.modules[__name__])
Tip.__module__ = Reservoir.__module__ = TransferResult.__module__ = "liquid_model"


# ---------------------------------------------------------------------------
# Model pieces
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AspirationVolumeResult:
    """Host-only spec 5.2 aspirated volume calculation (never projected to public surfaces)."""

    commanded_ul: float
    actual_volume_ul: float
    raw_volume_ul: float
    systematic_volume_ul: float
    systematic_bias_ul: float
    sd_ul: float
    noise_ul: float
    clamped_to_zero: bool
    seed: int
    event_key: object


def _finite_aspiration_input(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _finite_machine_param(machine, key, *, allow_negative=True):
    value = _finite_aspiration_input(machine[key], f"machine[{key!r}]")
    if not allow_negative and value < 0:
        raise ValueError(f"machine[{key!r}] must be nonnegative")
    return value


def _aspirated_volume_terms(v_set, machine, seed, event_key):
    sd_ul = machine["k_noise"] * (machine["sigma0_ul"] ** 2 + (machine["c_rel"] * v_set) ** 2) ** 0.5
    noise_ul = sd_ul * rng_for(seed, event_key, "aspirate_noise").gauss(0.0, 1.0)
    systematic_ul = v_set * (1.0 + machine["b_rel"]) + machine["b_abs_ul"]
    return sd_ul, noise_ul, systematic_ul, systematic_ul + noise_ul


def aspirate_volume(volume_ul, machine, *, event_key):
    """Compute spec 5.2 systematic and random aspirated volume for one transfer event.

    Preserves the exact arithmetic order and ``aspirate_noise`` hash-derived stream of
    ``transfer()`` without adding physical parameters or mutating inputs or global RNG state:

        sd = k_noise * (sigma0_ul ** 2 + (c_rel * v_set) ** 2) ** 0.5
        eps = sd * rng_for(seed, event_key, "aspirate_noise").gauss(0.0, 1.0)
        raw = v_set * (1.0 + b_rel) + b_abs_ul + eps
        actual = max(0.0, raw)

    Intended for host-side execution (for example, passing ``result.actual_volume_ul`` into
    ``LabWorld.transfer_liquid`` while keeping ``result`` strictly in host ledgers).
    """
    v_set = _finite_aspiration_input(volume_ul, "volume_ul")
    if v_set <= 0:
        raise ValueError("volume_ul must be positive and finite")
    if not isinstance(machine, Mapping):
        raise TypeError("machine must be a parameter mapping")
    _check_key(event_key)
    raw_seed = machine["seed"]
    if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
        raise ValueError("machine['seed'] must be an integer")
    seed = int(raw_seed)
    parameters = {
        "b_rel": _finite_machine_param(machine, "b_rel"),
        "b_abs_ul": _finite_machine_param(machine, "b_abs_ul"),
        "sigma0_ul": _finite_machine_param(machine, "sigma0_ul", allow_negative=False),
        "c_rel": _finite_machine_param(machine, "c_rel", allow_negative=False),
        "k_noise": _finite_machine_param(machine, "k_noise", allow_negative=False),
    }
    try:
        sd_ul, noise_ul, systematic_volume_ul, raw_volume_ul = _aspirated_volume_terms(
            v_set, parameters, seed, event_key,
        )
        systematic_bias_ul = systematic_volume_ul - v_set
    except OverflowError as exc:
        raise ValueError("aspiration volume calculation overflowed") from exc
    if not all(map(isfinite, (sd_ul, noise_ul, systematic_volume_ul, systematic_bias_ul, raw_volume_ul))):
        raise ValueError("aspiration volume calculation must produce finite results")
    actual_volume_ul = max(0.0, raw_volume_ul)
    return AspirationVolumeResult(
        commanded_ul=v_set,
        actual_volume_ul=actual_volume_ul,
        raw_volume_ul=raw_volume_ul,
        systematic_volume_ul=systematic_volume_ul,
        systematic_bias_ul=systematic_bias_ul,
        sd_ul=sd_ul,
        noise_ul=noise_ul,
        clamped_to_zero=raw_volume_ul < 0.0,
        seed=seed,
        event_key=event_key,
    )


def u0_of_z(z_mm, machine):
    """Inhomogeneity created by a dispense at z (spec 5.5, assumed linear shape)."""
    low, half = machine["u0_z_low_mm"], machine["u0_z_half_mm"]
    z = max(0.0, z_mm)
    if z <= low:
        factor = 1.0
    elif z >= half:
        factor = 0.5
    else:
        factor = 1.0 - 0.5 * (z - low) / (half - low)
    return machine["u0_bottom"] * factor


def mix_efficiency(z_mm, flow_ul_s, mix_ul, well_ul, machine):
    """Per-cycle efficiency eta = eta_max * g_z * g_Q * g_V (spec 5.6)."""
    z = max(0.0, z_mm)
    low, full, gb = machine["u0_z_low_mm"], machine["g_z_full_mm"], machine["g_z_bottom"]
    if z <= low:
        g_z = gb
    elif z >= full:
        g_z = 1.0
    else:
        g_z = gb + (1.0 - gb) * (z - low) / (full - low)
    g_q = min(1.0, flow_ul_s / machine["q_sat_ul_s"])
    ratio = mix_ul / well_ul if well_ul > 0 else 0.0
    g_v = min(1.0, ratio / machine["g_v_saturation"])
    return machine["eta_max"] * g_z * g_q * g_v


def _blocked_factor(machine, event_key, purpose):
    gauss = rng_for(machine["seed"], event_key, purpose).gauss(0.0, 1.0)
    return min(1.0, max(0.0, machine["block_factor"] * (1.0 + machine["block_cv"] * gauss)))


def _concentration(volume, dye):
    return dye / volume if volume > 0 else 0.0


# ---------------------------------------------------------------------------
# Components (sample_state). Each step repeats the dye arithmetic per component, so a solute that
# happens to carry the dye amounts follows them exactly and dye-only transfers are unchanged.
# ---------------------------------------------------------------------------

def _is_solute(name):
    return sample_state.component_type(name).kind == "solute"


def _draw_solute(total, volume, v_liq, excess):
    """Amount of a solute drawn from a stratified well (the dye rule of spec 5.3)."""
    if volume <= 0:
        drawn = 0.0
    elif not excess or v_liq <= volume / 2.0:
        drawn = total * (v_liq / volume) * (1.0 + excess)
    else:
        c_mean = total / volume
        half = volume / 2.0
        drawn = c_mean * ((1.0 + excess) * half + (1.0 - excess) * (v_liq - half))
    return min(total, max(0.0, drawn))


def _draw_particulate(item, volume, v_liq):
    """(drawn, remaining state): volume fraction times the suspended fraction."""
    fraction = v_liq / volume if volume > 0 else 0.0
    if item.profile:
        clamped = min(1.0, max(0.0, fraction))
        if clamped == 0.0:
            return 0.0, item
        kept, taken = sample_state.split_profile(
            item, (clamped,) * len(item.profile), sediment_fraction=0.0
        )
        return taken.amount, kept
    drawn = min(item.amount, max(0.0, item.amount * item.suspended * fraction))
    remaining = item.amount - drawn
    suspended = min(1.0, max(0.0, (item.amount * item.suspended - drawn) / remaining)) if remaining > 0 else 1.0
    return drawn, ComponentState(remaining, item.properties, suspended)


def _draw_cells(name, item, volume, v_liq):
    ctype = sample_state.component_type(name)
    hook = ctype.rules.get("draw")
    if hook:
        fraction = v_liq / volume if volume > 0 else 0.0
        return hook(item, ctype, fraction=fraction)
    drawn, remaining = _draw_particulate(item, volume, v_liq)
    return drawn, remaining, item


def _split_held(held, held_ul, film_ul):
    """(film, out) of the tip contents, at the held concentration like dye (5.4)."""
    film, out = {}, {}
    for name, item in held.items():
        if film_ul > 0:
            amount = min(item.amount, _concentration(held_ul, item.amount) * film_ul)
        else:
            amount = 0.0
        film[name] = ComponentState(amount, item.properties)
        out[name] = ComponentState(item.amount - amount, item.properties)
    return sample_state.components(film), sample_state.components(out)


def _solute_contrast(contrast, out, v_out, dest):
    """Largest relative concentration contrast over dye and all solutes (5.5)."""
    dest_components = dest.components
    for name in sorted(set(out) | set(dest_components)):
        if not _is_solute(name):
            continue
        c_out = _concentration(v_out, out[name].amount if name in out else 0.0)
        c_dest = _concentration(dest.volume_ul, dest_components[name].amount if name in dest_components else 0.0)
        top = max(c_out, c_dest)
        contrast = max(contrast, abs(c_out - c_dest) / top if top > 0 else 0.0)
    return contrast


def _resuspend_components(dest, reps, eta):
    """Mixing (5.6) returns settled particulates to suspension with the per-cycle efficiency eta."""
    resuspended = {}
    for name, item in dest.items():
        ctype = sample_state.component_type(name)
        hook = ctype.rules.get("resuspend")
        if hook:
            item = hook(item, ctype, efficiency=1.0 - (1.0 - eta) ** reps)
        elif not _is_solute(name):
            if item.profile:
                efficiency = min(1.0, max(0.0, 1.0 - (1.0 - eta) ** reps))
                if efficiency > 0.0:
                    item = sample_state.resuspend_profile(item, efficiency)
            elif item.suspended < 1.0:
                item = replace(item, suspended=1.0 - (1.0 - item.suspended) * (1.0 - eta) ** reps)
        resuspended[name] = item
    return sample_state.components(resuspended)


def _mix_components(dest, film, pool_ul, new_film):
    """Mixing (5.6): the film is redrawn from the pooled well and tip film."""
    pool = sample_state.combine(dest, film)
    new_dest, new_film_components = {}, {}
    for name, item in pool.items():
        c_pool = _concentration(pool_ul, item.amount)
        if _is_solute(name):
            amount = min(item.amount, c_pool * new_film)
            new_dest[name] = ComponentState(item.amount - amount, item.properties)
        elif "draw" in sample_state.component_type(name).rules:
            amount, new_dest[name], item = _draw_cells(name, item, pool_ul, new_film)
        elif item.profile:
            fraction = min(1.0, max(0.0, new_film / pool_ul)) if pool_ul > 0 else 0.0
            if fraction == 0.0:
                amount, new_dest[name] = 0.0, item
            else:
                kept, taken = sample_state.split_profile(
                    item, (fraction,) * len(item.profile), sediment_fraction=0.0
                )
                amount, new_dest[name] = taken.amount, kept
        else:
            amount = min(item.amount * item.suspended, c_pool * new_film * item.suspended)
            remaining = item.amount - amount
            suspended = (min(1.0, max(0.0, (item.amount * item.suspended - amount) / remaining))
                         if remaining > 0 else 1.0)
            new_dest[name] = ComponentState(remaining, item.properties, suspended)
        new_film_components[name] = ComponentState(amount, item.properties)
    return sample_state.components(new_dest), sample_state.components(new_film_components)


def transfer(source, dest, tip, volume_ul, knobs, machine, *, well_area_mm2, event_key, liquid=None,
             reservoir_available_ul=None, aspirate_column=False):
    """Execute one aspirate-dispense(-mix) transfer and return a TransferResult.

    source       a Reservoir or a well object (volume_ul, dye_nmol, inhomogeneity)
    dest         a well object; updated with dataclasses.replace
    tip          the mounted Tip, or None when no tip is mounted
    volume_ul    set volume
    knobs        output of validate_knobs
    machine      a parameter dict (sample_machine, IDEAL, VERID_LIKE, AGILENT_LIKE)
    well_area_mm2  well bottom area (1 mm of height = area uL)
    event_key    deterministic key of this transfer (str, int or tuple); noise depends
                 only on (machine seed, event_key, purpose)
    liquid       physical liquid of the source; defaults to the reservoir's liquid,
                 or water for a well source
    reservoir_available_ul  physical inventory when the reservoir belongs to a finite workcell stock
    aspirate_column  exclude droplets on the wall or underneath the seal from available liquid

    Order follows spec 5.1 to 5.6; time follows 5.8. Dye is conserved exactly:
    source + dest + tip + discarded tip before equals the same sum after. A machine made with
    continuous_profile replaces the binary draw of 5.3 by the layered profile (well.strata).
    """
    if isinstance(volume_ul, bool) or not isinstance(volume_ul, (int, float)) or not isfinite(volume_ul) or volume_ul <= 0:
        raise ValueError("volume_ul must be positive and finite")
    if not (isfinite(well_area_mm2) and well_area_mm2 > 0):
        raise ValueError("well_area_mm2 must be positive")
    _check_key(event_key)
    if liquid is None:
        liquid = source.liquid if isinstance(source, Reservoir) else "water"
    if liquid not in LIQUIDS and liquid not in pipetting.LIQUID_TYPES:
        raise ValueError(f"liquid must be one of {', '.join(pipetting.LIQUID_TYPES)}")
    conditions = []
    seed = machine["seed"]
    v_set = float(volume_ul)

    # Tip handling. Discarded tip contents go to waste and are reported.
    discarded_ul = discarded_dye = 0.0
    discarded_components = EMPTY
    if knobs["tip"] == "new":
        if tip is not None:
            discarded_ul, discarded_dye = tip.film_ul, tip.film_dye_nmol
            discarded_components = sample_state.combine(tip.film_components, tip.surface_components)
        tip = Tip(surface_material=knobs.get("pipetting", {}).get("tip_material", "standard"))
        conditions.append("tip_new")
    elif tip is None:
        raise ValueError("No tip is mounted; the first transfer must use tip = 'new'")
    if tip.film_ul > 0:
        conditions.append("tip_reused_with_film")

    # Stage M2 pipetting mechanisms (pipetting.py), only for a machine that carries the pipetting table.
    m2 = pipetting.active(machine)
    prewet_ul = 0.0
    if m2:
        pk = knobs.get("pipetting") or pipetting.validate({}, knobs, sensor=False, tip_capacity_ul=float("inf"))
        source_temperature_c = getattr(source, "temperature_c", None)
        props = pipetting.properties(liquid, source_temperature_c, machine)
        condition = tip.conditioned if tip.conditioned_liquid == liquid else 0.0
        m2_record = {"conditioned_before": condition}
        prewet_dye = 0.0
        prewet_components = EMPTY
        if pk["pre_wetting_cycles"]:
            # Pre-wetting: the wall film of the largest pre-wet volume forms from the source; the rest returns.
            target = props["f_film"] * max(tip.wet_max_ul, pk["pre_wetting_volume"])
            prewet_ul = max(0.0, target - tip.film_ul)
            if isinstance(source, Reservoir):
                if reservoir_available_ul is not None:
                    prewet_ul = min(prewet_ul, reservoir_available_ul)
                    reservoir_available_ul -= prewet_ul
                prewet_dye = prewet_ul * source.dye_mM
                prewet_components = sample_state.components(
                    {name: ComponentState(prewet_ul * item.amount, item.properties)
                     for name, item in getattr(source, "components", EMPTY).items()})
            elif prewet_ul > 0:
                accessible = source.volume_ul - (source.droplet_ul if aspirate_column else 0.0)
                prewet_ul = min(prewet_ul, max(0.0, accessible))
                fraction = prewet_ul / source.volume_ul if source.volume_ul > 0 else 0.0
                prewet_dye = source.dye_nmol * fraction
                kept, prewet_components = sample_state.split(getattr(source, "components", EMPTY), min(1.0, fraction))
                changes = {"components": kept} if getattr(source, "components", EMPTY) else {}
                source = sample_state.drained(source, volume_ul=source.volume_ul - prewet_ul,
                                              dye_nmol=source.dye_nmol - prewet_dye, **changes)
            tip = Tip(film_ul=tip.film_ul + prewet_ul, film_dye_nmol=tip.film_dye_nmol + prewet_dye,
                      wet_max_ul=max(tip.wet_max_ul, pk["pre_wetting_volume"]),
                      film_components=sample_state.combine(tip.film_components, prewet_components),
                      air_gap_ul=tip.air_gap_ul, conditioned=condition, conditioned_liquid=tip.conditioned_liquid,
                      surface_components=tip.surface_components, surface_material=tip.surface_material)
            condition = pipetting.conditioned(condition, pk["pre_wetting_cycles"], machine)
            conditions.append("pre_wetted")
        m2_record.update(prewet_film_ul=prewet_ul, conditioned_at_draw=condition)

    # 5.1 effective heights and blocking.
    z_asp = knobs["aspirate_height_mm"] + machine["dz_mm"]
    z_disp = knobs["dispense_height_mm"] + machine["dz_mm"]
    if m2 and pk["lld"] and not isinstance(source, Reservoir):
        # Liquid-level detection finds the real surface and follows it down: the opening ends immersion_depth
        # below the final surface (deck offset irrelevant), never below the minimum clearance.
        column = source.volume_ul - (source.droplet_ul if aspirate_column else 0.0)
        z_asp = max(pipetting.PIPETTING_PARAMETERS["lld.min_clearance_mm"]["value"],
                    (column - v_set) / well_area_mm2 - pk["immersion_depth"])
        m2_record["lld_detected_height_mm"] = column / well_area_mm2
        conditions.append("lld_followed")

    # 5.2 aspirated volume.
    _, _, _, v_asp = _aspirated_volume_terms(v_set, machine, seed, event_key)
    if z_asp < machine["z_block_mm"]:
        v_asp *= _blocked_factor(machine, event_key, "aspirate_block")
        conditions.append("aspirate_blocked")
    # 5.7 viscous lag (assumed form), only for the listed liquids.
    if liquid in machine["viscous_lag_liquids"]:
        tau = machine["tau_w_s"] * (machine["mu_mpas"][liquid] / machine["mu_mpas"]["water"]) ** machine["alpha"]
        t_fill = v_set / knobs["aspirate_flow_ul_s"] + knobs["delay_s"]
        lag = 1.0 - exp(-t_fill / tau)
        v_asp *= lag
        if lag < 0.995:
            conditions.append("viscous_underdraw")
    air_fraction = 0.0
    if m2:
        flow = knobs["aspirate_flow_ul_s"]
        thermal = pipetting.thermal_bias_ul(source_temperature_c, condition, machine, event_key)
        deficit = pipetting.lag_deficit(v_set, flow, pk["settling_time"], props, machine, event_key)
        v_asp = (v_asp + thermal) * (1.0 - deficit)
        air_fraction = pipetting.foam_air_fraction(flow, props, machine, event_key)
        m2_record.update(thermal_ul=thermal, lag_deficit=deficit, foam_air_fraction=air_fraction)
        if deficit > 0.005:
            conditions.append("viscous_underdraw")
        if air_fraction:
            conditions.append("foam_aspirated")
    v_asp = max(0.0, v_asp)
    plunger_ul = v_asp
    if air_fraction:
        v_asp *= 1.0 - air_fraction

    source_components = getattr(source, "components", EMPTY)
    if isinstance(source, Reservoir):
        v_liq = v_asp if reservoir_available_ul is None else min(v_asp, reservoir_available_ul)
        if v_liq < v_asp:
            conditions.append("air_aspirated")
        dye_asp = v_liq * source.dye_mM
        new_source = source
        source_dye_drawn = dye_asp
        aspirated_components = sample_state.components(
            {name: ComponentState(v_liq * item.amount, item.properties) for name, item in source_components.items()})
        reservoir_drawn = {name: item.amount for name, item in aspirated_components.items()}
    else:
        z_level = max(0.0, z_asp)
        particulate_mode = machine.get("particulate_profile_mode", "proportional")
        if particulate_mode not in ("proportional", "layered"):
            raise ValueError("particulate_profile_mode must be 'proportional' or 'layered'")
        bead_item = source_components.get(sample_state.CALIBRATION_BEADS)
        layered_bead_active = (
            particulate_mode == "layered"
            and liquid == "water"
            and bead_item is not None
            and bool(bead_item.profile)
        )
        # Liquid below the tip opening cannot be drawn (spec 5.2). IDEAL disables this so
        # that it matches the proportional ideal pipette, which only checks the volume.
        if layered_bead_active:
            accessible_ul = max(0.0, source.volume_ul - source.droplet_ul) if aspirate_column else source.volume_ul
            bead_boundaries = _layer_boundaries_ul(accessible_ul, len(bead_item.profile))
            inlet_ul = _snap_inlet_ul(z_level, well_area_mm2, accessible_ul, bead_boundaries)
            dead_ul = inlet_ul if machine["dead_volume"] else 0.0
        else:
            bead_boundaries = ()
            inlet_ul = 0.0
            dead_ul = well_area_mm2 * z_level if machine["dead_volume"] else 0.0
            accessible_ul = source.volume_ul - source.droplet_ul if aspirate_column else source.volume_ul
        available = max(0.0, accessible_ul - dead_ul)
        v_liq = min(v_asp, available)
        if v_liq < v_asp:
            conditions.append("air_aspirated")
        if m2 and v_liq > 0:
            # A tip opening that ends close below the falling surface entrains air (vortex at the surface).
            depth_end = (accessible_ul - v_liq) / well_area_mm2 - z_level
            surface_air = pipetting.surface_air_fraction(depth_end, knobs["aspirate_flow_ul_s"], machine)
            m2_record.update(submersion_end_mm=depth_end, surface_air_fraction=surface_air)
            if surface_air:
                v_liq *= 1.0 - surface_air
                conditions.append("surface_air_aspirated")
        if layered_bead_active:
            if v_liq > 0.0 and machine["dead_volume"] and accessible_ul >= dead_ul and v_liq == available:
                new_source_ul = dead_ul + (source.droplet_ul if aspirate_column else 0.0)
            else:
                new_source_ul = max(0.0, source.volume_ul - v_liq)
        else:
            new_source_ul = source.volume_ul - v_liq
        continuous = machine.get("stratification_profile", "binary") == "continuous"
        if continuous:
            # Opt-in continuous profile: every solute is drawn from the layered profile around the tip.
            fraction, left_strata = _continuous_draw(source, z_level, v_liq, well_area_mm2, machine)
            if source.inhomogeneity > 0 and v_liq > 0:
                conditions.append("stratified_draw")
            dye_asp = min(source.dye_nmol, max(0.0, source.dye_nmol * fraction))
            aspirated, left = {}, {}
            for name, item in source_components.items():
                if _is_solute(name):
                    drawn = min(item.amount, max(0.0, item.amount * fraction))
                    left[name] = ComponentState(item.amount - drawn, item.properties)
                elif layered_bead_active and name == sample_state.CALIBRATION_BEADS:
                    drawn, left[name] = _draw_inert_bead_profile(
                        item, accessible_ul, inlet_ul, v_liq, bead_boundaries
                    )
                else:
                    drawn, left[name], item = _draw_cells(name, item, source.volume_ul, v_liq)
                aspirated[name] = ComponentState(drawn, item.properties)
            aspirated_components = sample_state.components(aspirated)
            reservoir_drawn = {}
            changes = {"components": sample_state.components(left)} if source_components else {}
            new_source = sample_state.drained(source, volume_ul=new_source_ul, dye_nmol=source.dye_nmol - dye_asp,
                                              strata=left_strata if new_source_ul > 0 else (), **changes)
            source_dye_drawn = 0.0
        else:
            # 5.3 concentration drawn from a stratified source.
            excess = 0.0
            if source.inhomogeneity > 0 and source.volume_ul > 0:
                h_half = source.volume_ul / well_area_mm2 / 2.0
                sign = (z_level < h_half) - (z_level > h_half)
                excess = machine["kappa"] * source.inhomogeneity * sign
                if excess:
                    conditions.append("stratified_draw")
            if source.volume_ul <= 0:
                dye_asp = 0.0
            elif not excess or v_liq <= source.volume_ul / 2.0:
                dye_asp = source.dye_nmol * (v_liq / source.volume_ul) * (1.0 + excess)
            else:
                # Drawing more than half the well: the first half comes from the near layer
                # at (1 + excess) and the rest from the far layer at (1 - excess). This
                # extends 5.3 so that the drawn dye never exceeds the dye in the well.
                c_mean = source.dye_nmol / source.volume_ul
                half = source.volume_ul / 2.0
                dye_asp = c_mean * ((1.0 + excess) * half + (1.0 - excess) * (v_liq - half))
            dye_asp = min(source.dye_nmol, max(0.0, dye_asp))
            aspirated, left = {}, {}
            for name, item in source_components.items():
                if _is_solute(name):
                    drawn = _draw_solute(item.amount, source.volume_ul, v_liq, excess)
                    left[name] = ComponentState(item.amount - drawn, item.properties)
                elif layered_bead_active and name == sample_state.CALIBRATION_BEADS:
                    drawn, left[name] = _draw_inert_bead_profile(
                        item, accessible_ul, inlet_ul, v_liq, bead_boundaries
                    )
                else:
                    drawn, left[name], item = _draw_cells(name, item, source.volume_ul, v_liq)
                aspirated[name] = ComponentState(drawn, item.properties)
            aspirated_components = sample_state.components(aspirated)
            reservoir_drawn = {}
            changes = {"components": sample_state.components(left)} if source_components else {}
            new_source = sample_state.drained(source, volume_ul=new_source_ul, dye_nmol=source.dye_nmol - dye_asp,
                                              **changes)
            source_dye_drawn = 0.0

    dripped_ul = dripped_dye = 0.0
    dripped_components = EMPTY
    if m2:
        # Air drawn with the liquid (foam, near-surface vortex): the plunger stroke minus the liquid.
        m2_record["air_drawn_ul"] = air_drawn_ul = max(0.0, plunger_ul - v_liq) if (
            air_fraction or "surface_air_aspirated" in conditions) else 0.0
        # Volatile liquid pushed out of the tip before the dispense; a transport air gap holds it back.
        transit = Tip(film_ul=tip.film_ul, film_dye_nmol=tip.film_dye_nmol, wet_max_ul=tip.wet_max_ul,
                      film_components=tip.film_components, air_gap_ul=pk["transport_air_volume"])
        dripped_ul = pipetting.drip_ul(v_liq, props, condition, transit.air_gap_ul,
                                       v_set / knobs["aspirate_flow_ul_s"] + pk["settling_time"], machine, event_key)
        m2_record.update(transport_air_ul=transit.air_gap_ul, dripped_ul=dripped_ul)
        if dripped_ul > 0:
            share = dripped_ul / v_liq
            dripped_dye = dye_asp * share
            aspirated_components, dripped_components = sample_state.split(aspirated_components, min(1.0, share))
            v_liq, dye_asp = v_liq - dripped_ul, dye_asp - dripped_dye
            conditions.append("volatile_drip")

    # Component handling is independent of the M2 volume errors. Standard surfaces also bind.
    tip_bound = tip.surface_components
    if aspirated_components and v_liq > 0:
        aspirated_components = sample_types.stress(
            aspirated_components, cycles=1, flow_ul_s=knobs["aspirate_flow_ul_s"],
            foam_fraction=min(1.0, getattr(source, "bubble_ul", 0.0) / max(
                v_liq, getattr(source, "volume_ul", v_liq))),
            share=1.0)
        aspirated_components, tip_bound = sample_types.adsorb(
            aspirated_components, tip_bound, volume_ul=v_liq, area_mm2=sample_types.tip_area_mm2(v_liq),
            surface=tip.surface_material)

    # 5.4 tip contents and film after dispensing.
    held_ul = v_liq + tip.film_ul
    held_dye = dye_asp + tip.film_dye_nmol
    wet_max = max(tip.wet_max_ul, held_ul)
    held_components = sample_state.combine(aspirated_components, tip.film_components)
    loaded_tip = replace(tip, film_ul=held_ul, film_dye_nmol=held_dye, wet_max_ul=wet_max,
                         film_components=held_components, surface_components=tip_bound)
    if m2:
        loaded_tip = replace(loaded_tip, air_gap_ul=pk["transport_air_volume"],
                             conditioned=condition, conditioned_liquid=liquid)
    f_film = machine["f_film"][liquid]
    film_ul = min(held_ul, f_film * wet_max)
    v_out = held_ul - film_ul
    if z_disp < machine["z_block_mm"]:
        v_out *= _blocked_factor(machine, event_key, "dispense_block")
        conditions.append("dispense_blocked")
    gas_in_ul = 0.0
    if m2:
        # Viscous residual (blowout expels up to its own volume), then the hanging drop of a free dispense.
        residual = pipetting.residual_ul(v_out, knobs["dispense_flow_ul_s"], props, machine, event_key)
        expelled = min(residual, pk["blow_out_air_volume"])
        v_out -= residual - expelled
        level_after = (dest.volume_ul + v_out) / well_area_mm2
        drop, mode = pipetting.hanging_drop_ul(v_out, max(0.0, z_disp), level_after, knobs["dispense_flow_ul_s"],
                                               pk["jet"], props, machine, event_key)
        v_out -= drop
        # Air leaving the tip below the final surface stays in the well; the rest vents.
        air_out = air_drawn_ul + pk["transport_air_volume"] + pk["blow_out_air_volume"]
        gas_in_ul = (pipetting.retained_gas_ul(air_out, props)
                     if mode == "contact" and max(0.0, z_disp) < level_after else 0.0)
        m2_record.update(residual_ul=residual, blowout_expelled_ul=expelled, dispense_mode=mode,
                         hanging_drop_ul=drop, gas_into_well_ul=gas_in_ul)
        if residual - expelled > 0.005:
            conditions.append("incomplete_blowout" if pk["blow_out_air_volume"] else "dispense_residual")
        if drop > 0:
            conditions.append("hanging_drop")
    film_ul = held_ul - v_out
    c_held = _concentration(held_ul, held_dye)
    if film_ul > 0:
        film_dye = min(held_dye, c_held * film_ul)
        dye_out = held_dye - film_dye
    else:
        film_dye = 0.0
        dye_out = held_dye
    film_components, out_components = _split_held(held_components, held_ul, film_ul)
    if out_components:
        out_components = sample_types.stress(
            out_components, cycles=1, flow_ul_s=knobs["dispense_flow_ul_s"],
            foam_fraction=min(1.0, gas_in_ul / v_out) if v_out else 0.0, share=1.0)
    dest_components = getattr(dest, "components", EMPTY)

    # 5.5 inhomogeneity after the dispense. A contrast factor (0 when the incoming
    # liquid matches the well or the well is empty) keeps same-liquid dispenses uniform.
    c_out = _concentration(v_out, dye_out)
    c_dest = _concentration(dest.volume_ul, dest.dye_nmol)
    total_ul = dest.volume_ul + v_out
    new_strata = getattr(dest, "strata", ())
    if dest.volume_ul > 0 and total_ul > 0:
        top = max(c_out, c_dest)
        contrast = abs(c_out - c_dest) / top if top > 0 else 0.0
        if out_components or dest_components:
            contrast = _solute_contrast(contrast, out_components, v_out, dest)
        u_new = (u0_of_z(z_disp, machine) * contrast * (v_out / total_ul)
                 + dest.inhomogeneity * (dest.volume_ul / total_ul))
        if machine.get("stratification_profile", "binary") == "continuous":
            new_strata = _continuous_dispense_strata(
                dest, u0_of_z(z_disp, machine) * contrast * (v_out / total_ul),
                dest.inhomogeneity * (dest.volume_ul / total_ul), machine)
    else:
        u_new = dest.inhomogeneity if dest.volume_ul > 0 else 0.0
    u_new = min(1.0, max(0.0, u_new))
    dest_ul = dest.volume_ul + v_out
    dest_dye = dest.dye_nmol + dye_out
    new_dest_components = sample_state.combine(dest_components, out_components)
    # The pipette deposits an aliquot with a single composition across the two
    # projected halves. Only dye already in the receiving well carries its band.
    lateral = getattr(dest, "lateral_contrast", 0.0)
    if lateral:
        lateral *= dest.dye_nmol / dest_dye if dest_dye else 0.0
    u_after_dispense = u_new
    # Temperature (3.1): the dispensed liquid, and the tip film, are at the source temperature; they mix with
    # the well by heat capacity. Untracked on both sides stays untracked (no arithmetic, as before).
    source_temperature = getattr(source, "temperature_c", None)
    dest_temperature = getattr(dest, "temperature_c", None)
    tracked = source_temperature is not None or dest_temperature is not None
    if tracked:
        dest_temperature = sample_state.mix_temperature(dest.volume_ul, dest_temperature, v_out, source_temperature)

    # 5.6 mixing at the dispense height and flow, with the current tip.
    reps, mix_ul = knobs["mix"]["repetitions"], knobs["mix"]["volume_ul"]
    if reps > 0:
        eta = mix_efficiency(z_disp, knobs["dispense_flow_ul_s"], mix_ul, dest_ul, machine)
        if lateral:
            lateral *= (1.0 - eta) ** reps
        if m2 and machine.get("stratification_profile", "binary") == "continuous" and u_new > 0:
            # Profile mixing (pipetting.profile_mix): layers out of the tip's reach mix less.
            new_strata, u_new = pipetting.profile_mix(
                tuple(new_strata) or default_strata(machine), u_new, max(0.0, z_disp), mix_ul, eta, reps, dest_ul,
                well_area_mm2, machine["draw_zone_mm"])
            m2_record["mix_eta"] = eta
        else:
            u_new = u_new * (1.0 - eta) ** reps
        if new_dest_components:
            new_dest_components = _resuspend_components(new_dest_components, reps, eta)
        wet_max = max(wet_max, mix_ul)
        new_film = f_film * wet_max
        if new_film > 0 or film_ul > 0:
            pool_ul = dest_ul + film_ul
            pool_dye = dest_dye + film_dye
            new_film = min(new_film, pool_ul)
            c_pool = _concentration(pool_ul, pool_dye)
            film_dye = min(pool_dye, c_pool * new_film)
            if new_dest_components or film_components:
                new_dest_components, film_components = _mix_components(
                    new_dest_components, film_components, pool_ul, new_film)
            if tracked:
                dest_temperature = sample_state.mix_temperature(dest_ul, dest_temperature, film_ul, source_temperature)
            film_ul = new_film
            dest_ul = pool_ul - film_ul
            dest_dye = pool_dye - film_dye
    wall = getattr(dest, "surface_components", EMPTY)
    if v_out > 0 and new_dest_components:
        new_dest_components, updated_wall = sample_types.adsorb(
            new_dest_components, wall, volume_ul=dest_ul,
            area_mm2=sample_types.well_area_mm2(well_area_mm2, dest_ul),
            surface=getattr(dest, "surface_material", "standard"))
    else:
        updated_wall = wall
    if reps and dest_ul > 0 and new_dest_components:
        new_dest_components = sample_types.stress(
            new_dest_components, cycles=reps, flow_ul_s=knobs["dispense_flow_ul_s"],
            foam_fraction=min(1.0, (getattr(dest, "bubble_ul", 0.0) + gas_in_ul) / dest_ul),
            share=min(1.0, mix_ul / dest_ul))
    changes = {"components": new_dest_components} if new_dest_components or dest_components else {}
    if getattr(dest, "lateral_contrast", 0.0):
        changes["lateral_contrast"] = lateral
    if updated_wall is not wall:
        changes["surface_components"] = updated_wall
    if machine.get("stratification_profile", "binary") == "continuous":
        changes["strata"] = new_strata if u_new > 0 else ()
    if tracked and dest_temperature != getattr(dest, "temperature_c", None):
        changes["temperature_c"] = dest_temperature
    if m2 and gas_in_ul > 0:
        changes["bubble_ul"] = getattr(dest, "bubble_ul", 0.0) + gas_in_ul
        changes["bubble_position"] = getattr(dest, "bubble_position", "") or "surface"
    new_dest = replace(dest, volume_ul=dest_ul, dye_nmol=dest_dye, inhomogeneity=u_new, **changes)
    # The air gap stays with the tip (a new tip starts without one); gas in the wells stays where it is.
    if m2:
        # The transport air gap and the blowout air leave with the dispense; the cushion conditions once more.
        new_tip = Tip(film_ul=film_ul, film_dye_nmol=film_dye, wet_max_ul=wet_max, film_components=film_components,
                      conditioned=pipetting.conditioned(condition, 1, machine), conditioned_liquid=liquid,
                      surface_components=tip_bound, surface_material=tip.surface_material)
    else:
        new_tip = Tip(film_ul=film_ul, film_dye_nmol=film_dye, wet_max_ul=wet_max, film_components=film_components,
                      air_gap_ul=getattr(tip, "air_gap_ul", 0.0),
                      surface_components=tip_bound, surface_material=tip.surface_material)

    # 5.8 timing.
    tip_change_s = machine["tip_change_s"] if knobs["tip"] == "new" else 0.0
    aspirate_s = v_set / knobs["aspirate_flow_ul_s"] + knobs["delay_s"] + tip_change_s
    elapsed = (v_set / knobs["aspirate_flow_ul_s"] + v_set / knobs["dispense_flow_ul_s"]
               + knobs["delay_s"] + reps * 2.0 * mix_ul / knobs["dispense_flow_ul_s"] + tip_change_s)
    if m2:
        # The settling time replaces the preset delay; pre-wet cycles and the blowout take their own time.
        prewet_s = pk["pre_wetting_cycles"] * pk["pre_wetting_volume"] * (
            1.0 / knobs["aspirate_flow_ul_s"] + 1.0 / knobs["dispense_flow_ul_s"])
        aspirate_s = v_set / knobs["aspirate_flow_ul_s"] + pk["settling_time"] + tip_change_s + prewet_s
        elapsed += (pk["settling_time"] - knobs["delay_s"] + prewet_s
                    + pk["blow_out_air_volume"] / pipetting.PIPETTING_PARAMETERS["time.blowout_flow_ul_s"]["value"])

    record = {
        "event_key": event_key,
        "liquid": liquid,
        "volume_set_ul": v_set,
        "aspirate_target_ul": v_asp,
        "aspirated_ul": v_liq,
        "dispensed_ul": v_out,
        "dye_aspirated_nmol": dye_asp,
        "dye_dispensed_nmol": dye_out,
        "source_dye_drawn_nmol": source_dye_drawn,
        "z_eff_aspirate_mm": z_asp,
        "z_eff_dispense_mm": z_disp,
        "u_after_dispense": u_after_dispense,
        "u_after_mix": u_new,
        "tip_film_ul": film_ul,
        "discarded_tip_ul": discarded_ul,
        "discarded_tip_dye_nmol": discarded_dye,
        "conditions": conditions,
    }
    if m2:
        # Present only on pipetting machines, so the records of every other machine keep their keys.
        record["source_dye_drawn_nmol"] += prewet_dye if isinstance(source, Reservoir) else 0.0
        record["pipetting"] = m2_record | {"prewet_dye_nmol": prewet_dye, "dripped_dye_nmol": dripped_dye}
    names = (set(source_components) | set(dest_components) | set(discarded_components)
             | set(getattr(tip, "film_components", EMPTY)))
    if tip_bound or updated_wall is not wall:
        record["surface_components"] = {
            "tip": {name: item.amount for name, item in tip_bound.items()},
            "well": {name: item.amount for name, item in updated_wall.items()},
        }
    if names:
        # Present only when a non-dye component took part, so dye-only records keep their keys.
        record["components"] = {name: {
            "aspirated": aspirated_components[name].amount if name in aspirated_components else 0.0,
            "dispensed": out_components[name].amount if name in out_components else 0.0,
            "source_drawn": reservoir_drawn.get(name, 0.0),
            "discarded_tip": discarded_components[name].amount if name in discarded_components else 0.0,
            **({"prewet": prewet_components[name].amount if name in prewet_components else 0.0,
                "dripped": dripped_components[name].amount if name in dripped_components else 0.0} if m2 else {}),
        } for name in sorted(names)}
    return TransferResult(new_source, new_dest, new_tip, record, elapsed, aspirated_components,
                          loaded_tip=loaded_tip, stock_drawn_ul=v_liq + prewet_ul + dripped_ul,
                          aspirate_s=aspirate_s)


def exchange_medium(plate, well_name, waste, fresh, *, remove_ul, add_ul, machine, event_key, transfer_options=None):
    """Exchange supernatant on the same plate using two fresh tips and two native transfers.

    Returns the removal and refill TransferResults. The removal destination is the updated
    waste well and both resulting tip films go to waste. Keep the results for evaluator accounting.
    """
    if plate.seal != "none":
        raise ValueError("Medium exchange requires an unsealed plate")
    well = plate.wells.get(well_name)
    if well is None or well.volume_ul <= well.droplet_ul:
        raise ValueError("Medium exchange requires liquid in the selected well")
    if not isinstance(fresh, Reservoir) or set(fresh.components) != {sample_state.MEDIUM} or fresh.dye_mM:
        raise ValueError("Fresh medium must be a cell-free culture medium reservoir")
    _check_key(event_key)
    key = event_key if isinstance(event_key, tuple) else (event_key,)
    knobs = validate_knobs((transfer_options or {}) | {"tip": "new"})
    if knobs["mix"]["repetitions"]:
        raise ValueError("Medium exchange does not mix the well")

    results = []

    def effect(well):
        removed = transfer(well, waste, None, remove_ul, knobs, machine, well_area_mm2=plate.well_area_mm2,
                           event_key=(*key, "remove"), aspirate_column=True)
        added = transfer(fresh, removed.source, None, add_ul, knobs, machine, well_area_mm2=plate.well_area_mm2,
                         event_key=(*key, "refill"))
        if added.dest.volume_ul > plate.well_capacity_ul:
            raise ValueError("Medium exchange would exceed well capacity")
        results.extend((removed, added))
        return added.dest

    # Supernatant takes every suspended or soluble component along. Refill can add medium to a depleted well.
    names = (sample_state.LIQUID, sample_state.DYE, *sorted(well.components.keys() | fresh.components.keys()))
    operation = sample_state.Operation("exchange_medium", effect, reads=names, changes=names)
    plate.wells[well_name] = operation.apply(well)
    return tuple(results)


def discard_tip(tip):
    """Return (volume_ul, dye_nmol) sent to waste when a tip is dropped."""
    if tip is None:
        return 0.0, 0.0
    return tip.film_ul, tip.film_dye_nmol


def discard_tip_components(tip):
    """Non-dye component amounts sent to waste when a tip is dropped."""
    if tip is None:
        return {}
    return {name: item.amount for name, item in sample_state.combine(tip.film_components, tip.surface_components).items()}
