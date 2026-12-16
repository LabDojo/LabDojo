"""Batch 4 walk-away stations: physicochemical, solid-state and formulation work.

Nine ChemLab-Assets instruments become runnable stations on one shared sample state:

    metrohm_omnis   CHEM-101  Metrohm OMNIS Professional Titrator with sample robot: DET pH titration, MEAS pH
    metrohm_899     CHEM-102  Metrohm 899 Coulometer with 885 Compact Oven SC: oven Karl Fischer water content
    mt_mp70         CHEM-006  METTLER TOLEDO MP70: four-capillary melting point and melting range
    ta_tga5500      CHEM-132  TA Instruments TGA 5500 with its 25-position autosampler: mass loss steps
    sms_dvs         CHEM-123  Surface Measurement Systems DVS Resolution: sorption and desorption isotherms
    rigaku_xrd      CHEM-160  Rigaku MiniFlex600 with an 8-position sample changer: powder diffraction
    buchi_lyo       CHEM-025  BUCHI Lyovapor L-250 Pro with heatable shelves: primary and secondary drying
    binder_kbf      CHEM-198  BINDER KBF 115 constant climate chamber: ICH storage through the integrated clock
    ignite          CHEM-060  Cytiva NanoAssemblr Ignite: microfluidic mixing of lipid and aqueous phases

Sample state. Every sample lives in a container (a one-well ``absorbance_reader.Plate``) of a ``PhyschemCell``.
Solids carry the components registered below in mg: three forms of the synthetic "compound A", the process
impurity B, the storage degradant C, sorbed water, the lattice solvent S, the amorphous bulking agent M, frozen
water (ice) and a thermal decomposition residue. Every station reads and changes the same components, so the
water that Karl Fischer titrates is the water that the TGA loses below 150 °C and that sets the DVS start mass.
The material properties (melting points, isotherms, kinetics, peaks, pKa) are hidden truth in MATERIALS.

Time. The cell owns one ``ClimateClock`` (an ``sample_clock.IntegratedClock`` on a fixed one-hour grid from
t = 0). Solid containers that sit in the climate chamber or on the bench are exposed through the clock:
water sorption towards the GAB equilibrium and humidity-corrected Arrhenius degradation (climate_step). The
clock applies every grid step once; an event that touches a container (loading, weighing, a job) first commits
the exposure up to that moment, so the same history gives byte-identical states however a wait is split.
A running instrument job computes its own process from the job start (a deterministic function of the elapsed
time) and applies it when the job ends, is cancelled or faults.

Commands. ``PhyschemCell.dispatch`` is the protocol layer (one self-contained step per job, it waits until the
job ends). ``StationLayer`` is the instrument layer: set_parameters, get_status, get_results, wait, cancel,
recover and the start commands. Both run the same Station.start code, so the same parameters give
byte-identical records. Errors are SiLA 2 classes from device_commands.py; defined error identifiers of the
stations are in STATION_ERRORS. ``StationLayer.manual(device)`` is the agent-visible manual, generated from
the same command, setting and result schemas.

Simulation settings and methods
Karl Fischer and OMNIS titration. Faraday constant, water molar mass and the two-electron coulomb to water conversion; the OMNIS Nernst response
Mettler Toledo MP70. capillary thermal lag, transmission proxy, 10 % / 90 % onset and clear point, decomposition darkening
Binder KBF 115. Enthalpy and mean kinetic temperature; the Arrhenius degradation law referenced to 25 °C / 60 %RH
Surface Measurement Systems DVS Resolution.  saturation_pressure (IAPWS SR1-86); first-order approach to the equilibrium uptake; dm/dt window termination with minimum and maximum dwell
Buchi Lyovapor. Lyovapor limits (condenser 5 kg, phases, condenser -85 °C)

    MIT License. Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang,
    Xiuying Chen.
    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
    documentation files (the "Software"), to deal in the Software without restriction, including without
    limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the
    Software, and to permit persons to whom the Software is furnished to do so, subject to the following
    conditions: The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.
    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED
    TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
    THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
    CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
    DEALINGS IN THE SOFTWARE.

    python3 -B -m labdojo.simulator.physchem_devices      runs one sample lot through all nine stations
"""

import argparse
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import wraps
import json
from math import ceil, exp, floor, isfinite, log, log10, sqrt, tan, pi, radians, sin
from random import Random
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state

from labdojo.simulator.physchem import (
    AMORPHOUS, ASSETS, ASSET_FILE, BUFFER_ACID, BUFFER_BASE, CARGO, CARGO_IN, CATALOG, CHAR, CLIMATE,
    CLOCK_STEP_S, COMMON_RESULTS, CONTAINER_FORMATS, CRYSTALLINE, CYLINDER_MAX_RATE, ClimateChamber,
    ClimateClock, Container, DATASET_REVISION, DECOMP, DECOMPOSING, DEGRADANT, DEGRADATION_SOURCE,
    DH_SUBLIMATION, DVS_CLASSES, DVS_NOISE, DVS_RH_OFFSET, DVS_SOURCE, ETHANOL, EXCIPIENT, EXCIPIENT_DECOMP_SHIFT_C,
    FARADAY_C_MOL, FORMS, FORM_I, FORM_II, FreezeDryer, GENERIC, HEADSPACE, HEATING, ICE, IGNITE_EE,
    IGNITE_PDI, IGNITE_SIZE, IGNITE_SOURCE, IMPURITY, KBF_NOISE, KBF_SOURCE, KF_DRIFT, KF_GAS_LAG_S,
    KF_GAS_MOISTURE, KF_RATES, KF_SOURCE, KarlFischerOven, LIPID, LYO_DESORPTION, LYO_HEAT, LYO_PIRANI,
    LYO_RESISTANCE, LYO_SOURCE, LYO_TDS, MASS_COMPONENTS, MATERIALS, MKT_DH_J_MOL, MP70_LAG, MP70_SOURCE,
    MP70_WIDTH, MeltingPoint, NERNST_MV, NanoAssemblr, OFFICIAL_STATION_ERRORS, OMNIS_ELECTRODE_TAU_S,
    OMNIS_ERC_SCALE,
    OMNIS_HW, OMNIS_NOISE_MV, OMNIS_SOURCE, OVEN_SOURCE, OmnisTitrator, PARAMETERS, PKA_A, PKA_BUFFER,
    PRIVATE_SPEC_KEYS, PhyschemCell, PowderDiffraction, R_GAS, SEALING_AIR, SOLIDS, SOLVENT, STATIONS,
    STATION_ERRORS, SYNTHETIC, Station, StationError, StationLayer, TGA_BUOYANCY, TGA_FLOW_LAG,
    TGA_NOISE, TGA_OVERHEAD, TGA_SOURCE, TGA_STEP_THRESHOLD, ThermoGravimetric,
    VANT_HOFF_SOURCE, VIAL_AREAS_M2, VOLATILE_FRACTION, VapourSorption, WATER, WATER_IN_VOLATILES,
    WATER_MG_PER_COULOMB, WATER_MOLAR_MASS_KG_MOL, WAVELENGTH_A, XRD_ORIENTATION, XRD_PEAKS, XRD_SCALE,
    XRD_SOURCE, _BOUNDS, _DESCRIPTIONS, _PROPERTIES, _UNITS, _climate, _climate_active, _cls, _evidence_rows,
    _file, _gab, _gk, _gv, _key, _material, _name, _peaks, _process, _props, _register, _s, _solid_masses,
    _text, _value, _with, arrhenius_rate, catalogue, check, climate_step, compound_moles_mmol,
    degradation_rate_per_s, demo, demo_lot, describe_station, equilibrium_water, gab_uptake, heat,
    heat_step, ice_vapour_pressure_pa, lineage_guard, lineage_label, manual, manual_text, particle_size_um,
    public_spec, saturation_pressure_pa, solid_mass_mg, sorption_tau_s, spec, unit, vapour_density_mg_ml,
    water_activity,
)
from labdojo.simulator.physchem.layer import main as _layer_main


def main(argv=None):
    return _layer_main(argv, description=__doc__.split("\n")[0])


if __name__ == "__main__":
    main()
