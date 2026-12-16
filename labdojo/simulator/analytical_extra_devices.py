"""Batch 5a analytical stations: six walk-away instruments with autosamplers (workstation expansion plan, batch 5).

    thermo_dionexintegrion  CHEM-098  Thermo Scientific Dionex Integrion HPIC (RFIC: EGC 500 KOH eluent generator,
                                      IonPac AS18 4 mm column, ADRS 600 suppressor, conductivity detector) with an
                                      autosampler: inorganic anions and counter-ions
    agilent_1260sfc         CHEM-094  Agilent 1260 Infinity III SFC (CO2 and modifier pump, back pressure regulator,
                                      column thermostat, diode array detector): achiral and enantiomer separation
    shimadzu_icpms2030      CHEM-083  Shimadzu ICPMS-2030 with autosampler: elemental impurities in the spirit of
                                      ICH Q3D (external calibration, internal standard, polyatomic interferences,
                                      helium collision cell with kinetic energy discrimination)
    elementar_varioel       CHEM-079  Elementar vario EL cube in CHNS mode with its 80-position carousel: combustion,
                                      reduction, purge-and-trap separation and TCD of N2, CO2, H2O and SO2
    shimadzu_tocl           CHEM-080  Shimadzu TOC-L CSH with an autosampler: TC, IC, TOC = TC - IC and NPOC by
                                      680 °C catalytic combustion and NDIR
    biotage_extrahera       CHEM-031  Biotage Extrahera Classic automated positive-pressure SPE, 96-well plate and
                                      24-column formats: condition, equilibrate, load, wash, plate dry and elute

Sample state. The station is a subclass of the batch-1 ``analytical_station.AnalyticalStation`` and can hold the
batch-1 instruments next to these six (``AnalyticalExtraStation(assets=ASSETS + ("agilent_hplc1260",))``): every
vial, capsule and collection well is an ``analytical_devices.Vial`` on the one bench or in one position, so the
eluate the Extrahera collects is read by the 1260 LC through the same sample state. Analytes are registered
sample_state components: the batch-1 small molecules (compound_A, impurity_B, degradant_C, in nmol) and volatiles,
the batch-2 solvents (solvent_water, solvent_methanol, solvent_acetonitrile, µL), the batch-4 solids (CHNS, mg) and
the components registered below (inorganic anions, inorganic carbon, trace elements and internal standards, the
enantiomers of the synthetic chiral compound G, a carbon standard and a CHNS standard). Every instrument changes
only what its declared operation names and books what leaves a vial in its device ledger; conservation holds per
component (tests/validate_analytical_extra_devices.py).

Time. A sequence or SPE method is one job planned at its start on the station clock; advance_to(t) applies every
planned event whose time has passed, in order, and each event's effect is a closed-form function of its programmed
duration, so splitting a wait never changes the result (no continuous process outlives an event).

Readouts. Raw traces (conductivity, UV, TCD, NDIR) and count rates are generated from the material that reached the
detector and the method parameters; peak tables come from the batch-1 data-system integrator, which sees only the
trace; concentrations come from calibration rows the agent ran (standard rows of the same or an earlier sequence).
Hidden draws (drift, detector dead time) and the ledgers are evaluator state (visibility_contract/ directory).

Simulation settings and methods
Dionex Integrion. eluent 0.1 to 100 mM, RFIC flow 0.1 to 3 mL/min, 5000 psi RFIC limit, column 30 to 80 °C, rise times, temperature compensation 1.7 %/°C, suppression condition I * efficiency >= F c Q, suppressed molar conductivity lambda_ion + |z| lambda_counterion, unsuppressed KOH background
assets/.../thermo_dionexintegrion/ion_library.json  limiting molar conductivities and diffusion coefficients (USGS PHREEQC data, public domain), copied as numbers
Agilent 1260 Infinity SFC. co2_density (Peng-Robinson, NIST critical constants), the retention law k = 10^(a - m log10 phi) exp(-2 (rho/rho_ref - 1)), Kozeny-Carman column pressure, log-mean CO2/methanol viscosity, delay volume 600 to 900 µL with back pressure, documented flow, BPR, injection and DAD limits
Shimadzu ICPMS-2030. counting model (ionization x transmission x RF/1400, helium losses exp(-k Q_He) with a ten times larger loss for polyatomic ions, non-paralyzable dead time lambda/(1 + lambda tau) and its correction), internal-standard ratio, RF 500 to 1400 W, He 0 to 10 mL/min
Elementar vario EL cube. modes CHNS/CHN/CNS/CN, release order N2, CO2, H2O, SO2, oxygen demand per element, oxygen-limited combustion, TCD gains, furnace limit 1200 °C, 80-position carousel, sample mass limits
Shimadzu TOC-L. 680 °C catalyst, injection 10 to 2000 µL, dilution 1 to 50, acidified IC conversion limited by acid (2 H+ per IC carbon), NPOC sparge, TOC = TC - IC, ranges TC 30000 and IC 35000 mg/L, LOD 4 µg/L
Biotage Extrahera. formats and pipette channels (manual P/N 414158 p.32/46/57), pressure 0 to 5 bar in 0.1 bar steps, positive-pressure time 0 to 3600 s, volume 1 to 10000 µL, 1000 µL stroke, plate dry default 60 s, reservoir dead volume 4 mL, liquid-handling time per channel pass

    MIT License

    Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang, Xiuying Chen

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
    documentation files (the "Software"), to deal in the Software without restriction, including without limitation
    the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
    to permit persons to whom the Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or substantial portions
    of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
    THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
    CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
    IN THE SOFTWARE.

    python3 -B -m labdojo.simulator.analytical_extra_devices          demo run on every instrument
    python3 -B -m labdojo.simulator.analytical_extra_devices --manual shimadzu_icpms2030
"""

import argparse
from copy import deepcopy
from dataclasses import replace
import json
from math import acos, ceil, cos, erf, exp, isfinite, log, log10, pi, sqrt
from random import Random
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import analytical_station as st
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.analytical_extra import (
    ACETONITRILE, ALL_SETTINGS, ALL_START, ANIONS, ANION_DEMO, ASSETS, ATOMIC,
    AnalyticalExtraError, AnalyticalExtraStation, Bed, CALIBRATION, CARBON_STANDARD,
    CATALOG, CATALOG_FILE, CHIRAL, CHNS_MODES, CHNS_STANDARD, COLLECT_TARGETS, COMMON,
    Calibration, Capsule, DEMO_ROWS, DEVICES, ELEMENTS, ERRORS, ExtraDevice, Extrahera,
    FORMATS, FORMULAS, F_C_MOL, FrameworkError, GASES, ICPMS2030, IC_COLUMN,
    INTERFERENCES, INTERNAL_STANDARDS, ISOTOPES, IntegrionIC, LAMBDA, MEDIA, METHANOL,
    MODIFIERS, OPERATION, OPERATIONS, PARAMETERS, PEAKS, PEAK_SD_S, PURPOSE,
    RESULT_FIELDS, ROW, R_GAS, S, SETTINGS, SETTING_EVIDENCE, SFC1260, SFC_ACHIRAL,
    SFC_COLUMNS, SIGNAL, SOLVENT_CARBON_UG_PER_UL, SPE_JOB_FIELDS, STANDARD_KEYS,
    START, STATUS_FIELDS, TOCL, TOC_CHANNELS, UndefinedExecutionError,
    ValidationError, VarioELCube, WATER, _check_steps, _component_mass_ng, _cubic_roots,
    _e, _ensure, _object, _operation, _p, _setting_evidence, _spe_settings, _src, _well,
    amounts, arrhenius, blend, book, carbon_ug, check_setting, chns_settings,
    co2_density, command_specs, cut, deliver, demo_station, gaussian_cdf, ic_settings,
    icp_settings, linear_calibration, manual, manual_text, mass_fraction, mcp_error,
    migrate, phi_organic, poisson, program_value, public_settings, sfc_settings,
    solvent_viscosity_mpas, spe_settings, take, toc_settings,
)
from labdojo.simulator.analytical_extra.station import main as _station_main


def main(argv=None):
    return _station_main(argv, description=__doc__)


if __name__ == "__main__":
    raise SystemExit(main())
