"""Biophysics and protein workstations (workstation expansion plan, batch 3): process models, readouts and the station.

Six walk-away instruments around one shared sample state and one integrated clock:

    cytiva_biacoret200         Cytiva Biacore T200 SPR: rack tray with one 96- or 384-well plate, Series S CM5 chip with
                               four flow cells (Fc1 reference), immobilization wizard, multi-cycle kinetics with
                               regeneration, 1:1 fit with mass transfer (ka, kd, KD, Rmax)
    ta_dsc2500                 TA Instruments Discovery DSC 2500 with the 54-position autosampler, Tzero hermetic pans and
                               the RCS40 cooler: TRIOS segments, heat flow, Tm, enthalpy and scan-rate dependence
    malvern_peaqitc_automated  Malvern Panalytical MicroCal PEAQ-ITC Automated: four 96-well plates, automated cell and
                               syringe loading and washing, One Set of Sites fit (N, KD, dH, -TdS, isotherm)
    wyatt_dynapro_pr3          Wyatt DynaPro Plate Reader III: plate DLS, cumulants and regularization (Rh, %Pd, %Mass),
                               SOS / amplitude data filters, dust and low-volume (well-bottom and meniscus) artefacts
    unchained_uncle            Unchained Labs Uncle: three Uni arrays of 16 x 9 uL cuvettes; intrinsic fluorescence BCM
                               (Tm, Tonset), SLS at 266 and 473 nm (Tagg) and DLS (Z-average, PDI) along a thermal ramp
    proteinsimple_maurice      Bio-Techne ProteinSimple Maurice: cartridge-based iCIEF (charge variants) and CE-SDS
                               (purity) from a 96-well plate

The model swap for ITC: the ChemLab-Assets entry CHEM-169 is the standard MicroCal PEAQ-ITC with the washing
module, which needs manual cell and syringe loading. The walk-away model is the PEAQ-ITC Automated (plate-based
loading and cleaning, 370 uL sample, up to 384 samples, brochure PN12309). This module uses the Automated model's
vendor specifications; the ChemLab GLB of the standard cell unit is only a preview of the measuring cell.

Sample state. Every sample container is a ``Carrier`` (plate, pan, Uni array, cell) whose wells are
``absorbance_reader.Well`` objects with sample_state components. The station owns the carriers; an instrument
holds a carrier only while it sits in one of its positions. Protein A is the existing M6 component
(sample_types.PROTEIN, properties folded_fraction, aggregated_fraction, intact_fraction, binding_activity, tm_c),
so every readout here reads the same properties as the existing SEC, BLI and nanoDSF. Two components are new and
carry only what the instruments need: ``ligand_X`` (a synthetic small-molecule ligand of protein A: molar mass,
kinetic constants, binding and dilution enthalpy) and ``regeneration_solution`` (generic 10 mM glycine-HCl pH 1.5).
Operations that move material (SPR injections and immobilization, ITC cell and syringe loading, Maurice injections)
are declared ``sample_state.Operation`` objects; the drawn amounts go to device ledgers, and the station checks
conservation per component (``BiophysicsStation.totals``).

Thermal process on the clock. Every carrier is tracked by one ``StationClock`` (sample_clock.IntegratedClock, time
model 2, fixed grids anchored at t = 0). A position reports its Conditions: room temperature on the bench, the
setpoint of a holding position, or a linear ramp (Conditions.ramp) while a DSC or Uncle program runs. The clock
relaxes each well's temperature against that forcing (time constant ``thermal.sample_tau_s``) and applies, on its
reaction grid, the M6 exposure rule of protein A (sample_types.protein_exposure: storage loss of intact protein,
irreversible loss of the folded fraction above tm_c, freeze-thaw) followed by the thermal aggregation rule of this
module (``THERMAL_AGGREGATION``: unfolded protein aggregates with an Arrhenius rate and in proportion to its
concentration, through the M6 helper sample_types.aggregate). Splitting a wait never changes the state (partition
invariance), and every readout reads the state at its own acquisition time through ``clock.view``.

Readouts. Raw traces (sensorgrams, heat flow, differential power, BCM and SLS curves, DLS acquisitions,
electropherograms) are generated from the sample state at acquisition time and the method parameters, with
seeded noise. Derived results (fits, peak tables, Tm, Tagg) are computed from the raw traces by the analysis
functions in this module, never from hidden properties. The reversible unfolding curve uses the transition width
of the existing nanoDSF readout, so the Uncle and DSC midpoints agree with the nanoDSF Tm of the same sample; the
DLS and SLS species fractions are the same aggregated and intact fractions that the existing SEC separates.

Simulation settings and methods
Cytiva Biacore T200. diffusion_estimate (Cytiva molecular-weight estimate of D), km_flow_cell (Software Handbook mass-transport coefficient), the two-compartment 1:1 integration step of _simulate and _binding, the Levenberg-Marquardt loop _lm and the global 1:1 fit fit_kinetics (start values, U-value check); flow-cell geometry and ranges
MicroCal PEAQ-ITC. _one_set_q (Wiseman closed form), _cum_conc (displaced-volume correction), _delta_q, _integrate (linear baseline between the 10 s means before each injection), response times by feedback mode, method ranges (duration, spacing, initial delay)
TA DSC 2500. integrate_heatflow (baseline-subtracted trapezoid integral, sampled peak), autosampler tray of 54 positions, sampling interval range 0.1 to 60 s/pt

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

Station layers (same pattern as analytical_station.py):
    protocol layer  dispatch({"action": ...}): place_carrier, remove_carrier, run_method (set the method, run the
                    start command to its end, return the job record) and wait
    instrument layer call(device, command, arguments): set_parameters, get_status, get_results, wait, cancel,
                    recover and the start commands of each instrument
Errors are SiLA 2 classes from device_commands.py. ``manual(asset)`` and ``manual_text(asset)`` are the
agent-visible manuals, generated from the same command, setting and result schemas.

No benchmark task uses this station yet: nothing here is part of an existing task's workcell, prompt or tool list.

    python3 -B -m labdojo.simulator.biophysics_devices                 demo run on every instrument
    python3 -B -m labdojo.simulator.biophysics_devices --manual ta_dsc2500
"""

# Keep the imports exposed by the original module for existing callers.
import argparse
from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
import json
from math import ceil, exp, expm1, floor, isfinite, log, log10, pi, sin, sqrt
from random import Random
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator import protein_characterization as pc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.absorbance_reader import Well

from labdojo.simulator.biophysics import (
    ASSETS, BiacoreT200, BiophysicsError, BiophysicsStation, CAL, CATALOG, CATALOG_FILE,
    COOLING_CAPACITY_RCS40, Carrier, DEMO_RUNS, DEVICES, DLS_MIN_VOLUME_UL, DSC2500, Device, DeviceFault,
    DynaProPR3, ERRORS, FORMATS, FrameworkError, GENERIC, HANDLERS, JOB_FIELDS, Job, LIGAND,
    LIGAND_DEFAULTS, Maurice, OPERATION, PARAMETERS, PROTEIN, PROTOCOL_ACTIONS, PROTOCOL_RESULT_FIELDS,
    PURPOSE, PeaqITCAutomated, REGENERATION, RESULT_FIELDS, R_GAS, S, SEGMENT_TYPES, SETTINGS,
    SETTING_EVIDENCE, START, STATUS_FIELDS, StationClock, THERMAL_AGGREGATION, Uncle,
    UndefinedExecutionError, ValidationError, ZERO_C, _BIACORE_DS, _BIACORE_IH, _BIACORE_SH, _DLS_PL,
    _DLS_SS, _DLS_UG, _DSC_BR, _DSC_NW, _ITC_BR, _ITC_G, _ITC_T, _MAURICE, _PROJECT, _UNCLE_AN,
    _UNCLE_BR, _BIACORE_SETUP, _DSC_SETUP, _ITC_SETUP, _arg, _check_argument, _check_object, _covariance,
    _describe_arg, _draw, _e, _hash_uniform, _inverse, _key, _moving_average, _onset, _p, _range_fix,
    _require_draw, _round, _series, _setting_evidence, _solve, _source, _thermal_aggregation,
    active_sites_molar, add_to_ledger, analyze_dsc, biacore_settings, bound_complex, check_number,
    check_setting, command_specs, cooling_capacity_c_min, cumulative_concentrations, delta_q,
    demo_station, diffusion_estimate, dls_settings, draw, draw_operation, dsc_settings, eta_water_mpa_s,
    find_peaks, fit_kinetics, fit_one_set, integrate_heatflow, itc_settings, kissinger, km_flow_cell,
    levenberg_marquardt, ligand_constants, ligand_x, light_scattering, manual, manual_text,
    maurice_settings, mcp_error, one_set_q, protein_a, protein_fractions, public_settings,
    regularization_peaks, scattering_vector_per_nm, species, theta_unfolded, two_compartment,
    uncle_settings, unfolding_enthalpy_kj_mol,
)
from labdojo.simulator.biophysics.station import main as _station_main


def main(argv=None):
    return _station_main(argv, description=__doc__)


if __name__ == "__main__":
    raise SystemExit(main())
