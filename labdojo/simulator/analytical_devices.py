"""Analytical QC workstations (workstation expansion plan, batch 1): process models and readouts.

Six walk-away instruments with an autosampler or vial tray as the loading interface:

    agilent_hplc1260         Agilent 1260 Infinity III LC: G7111B quaternary pump, G7129C Vialsampler,
                             G7116A Multicolumn Thermostat, G7114A variable wavelength detector
    thermo_orbitrapexploris  Thermo Scientific Orbitrap Exploris 120 with a Vanquish Horizon UHPLC front end
                             (Binary Pump H, Split Sampler HT), full-scan MS1
    agilent_1290infinity     Agilent 1290 Infinity II GPC/SEC: high-speed pump, multisampler, G7116B thermostat,
                             G7117B DAD and G7162B refractive index detector
    sciex_pa800              SCIEX PA 800 Plus capillary electrophoresis (CE-SDS with a sieving gel)
    agilent_gc8890b          Agilent 8890B GC with one split/splitless inlet and an FID
    agilent_hs8697           Agilent 8697 headspace sampler (48-vial tray, 12-vial oven) feeding the GC

Sample state. Every vial is an ``absorbance_reader.Well`` whose ``components`` hold registered synthetic analytes
(sample_state.py). The station (analytical_station.py) owns the vials; a device holds a vial only while it sits in
one of the device's tray positions. A run moves material through the declared operation ``INJECT`` (the vial
gives up the injected aliquot) and books every amount in the device ledger: in the flow path, in the carry-over
reservoir of the needle or loop, vented or sent to waste. Conservation holds per component (validated by
tests/validate_analytical_devices.py).

Time. A sequence is one job. Its injections are planned at start on the station clock; advance_to(t) injects
each row whose injection time has passed and acquires each row whose data window has ended, in row order, so the
noise stream and the carry-over are the same however the caller splits the waiting.

Readouts. Raw traces (chromatogram, electropherogram, ion chromatograms, spectra) are generated from the
analytes in the injected aliquot and the method parameters; derived peak tables come from integrating the raw
trace with ``integrate`` (the data-system step), never from the hidden amounts. Hidden draws (detector drift,
mass-axis calibration offset) and the ledgers are evaluator state (visibility_contract/ directory).

Simulation settings and methods
Agilent 1290 Infinity II. logM calibration fit (calibration.fit) and the Mn/Mw slice analysis (_analyze); pressure derating 1300 bar to 2 mL/min, 800 bar at 5 mL/min; RID range of +-600e-6 RIU
Orbitrap Exploris. resolution settings, scan-rate ceilings, R(m)=R200*sqrt(200/m), Gaussian FWHM=m/R, AGC 100 % = 1e6 charges, last mass <= 15 x first
SCIEX PA 800 Plus. documented PA 800 Plus ranges (voltage, current, pressure, temperatures, trays, total length = length to detector + 10.2 cm)
Headspace sampler and gas chromatography. 8697 tray and oven slot counts and vial volumes; 8890B zone limits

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
"""

from copy import deepcopy
from dataclasses import replace
from math import ceil, erf, exp, isfinite, log, log10, pi, sqrt
from random import Random

from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well


from labdojo.simulator.analytical import (
    ANALYTES, AnalyticalDevice, COLUMNS, COMPONENTS, CONTENTS, DEVICES, DeviceFault,
    GC8890, GPCSEC, HPLC1260, HS8697, INJECT, LiquidChromatograph, OFFICIAL_ERRORS, OrbitrapLCMS,
    PA800, PARAMETERS, PROTEINS, REAGENTS, SMALL_MOLECULES, VOLATILES, Vial,
    _ASSUME, _EXPLORIS, _G7111, _G7114, _G7116, _G7117, _G7129, _G7162,
    _GC_DS, _GC_OP, _HS_DS, _HS_OP, _LCHELP, _SYNTH, _ORBI_SETUP, _PA800_MANUAL,
    _SEC_SETUP, _USP467, _VQ_AS, _VQ_PUMP, _VQ_SYS, _e, _grid, _key, _name, _p,
    _props, _round, _text, _value,
    add_components, aliquot_operation, amounts_of, detector_trace, eluent_viscosity_pas,
    enable_lineage, gaussian_cdf, hand_over, hand_over_aliquot, integrate, lineage_label,
    linear_fit, peakwidth_entry, protein_absorptivity, response_noise_sd, rounded_peaks,
    take_aliquot, uv_extinction, water_viscosity_pas,
)
