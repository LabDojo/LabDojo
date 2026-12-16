"""Batch 5b walk-away stations: automated synthesis and purification.

Six ChemLab-Assets instruments become runnable stations on one shared sample state:

    antonpaar_monowave400  CHEM-015  Anton Paar Monowave 400 with the MAS 24 autosampler: sealed-vial microwave heating
    syrris_asiadiscovery   CHEM-019  Syrris Asia Discovery (Regular, two channels): continuous-flow reaction in a chip
    radleys_mya4           CHEM-021  Radleys Mya 4: four independent heated and stirred reaction zones
    biotage_selekt         CHEM-034  Biotage Selekt: automated flash chromatography with UV-triggered fractionation
    cem_libertyblue        CHEM-022  CEM Liberty Blue 2.0: microwave solid-phase synthesis of a generic peptide
    cytiva_oligosynt       CHEM-023  Cytiva AKTA oligosynt: solid-phase synthesis of a generic oligomer, trityl monitor

Chemistry. Everything is generic and synthetic. The small-molecule stations run one reaction,
compound A + reagent R -> product AB (desired) and compound A + reagent R -> side product S (competing, higher
activation energy), plus the slow isomerisation AB -> S at high temperature. A, R, AB and S are the nmol small
molecules of analytical_devices.SMALL_MOLECULES, so a crude product or a flash fraction made here can be injected
on the batch 1 LC and LC-MS (SynthesisCell.to_analytical). The peptide is a homo-oligomer of one neutral residue
"X" named by its length; the oligomer is a chain of one neutral unit "N" named by its length. Every chain length is
its own component (peptide_X<k>, oligo_N<k>, capped truncations oligo_N<k>_capped), so a deletion of any residue
is the same species as the shorter chain. No real compound, reagent, route, sequence or biological target.

Sample state. Every sample lives in a container (a one-well ``absorbance_reader.Plate``) of a ``SynthesisCell``.
A liquid container carries its solvent as a public label (volume fractions of named solvents; the solvent is the
liquid volume, not a component) and its liquid temperature. Stations change only the components they declare
(sample_state.Operation) and conserve every component and the liquid volume against the cell ledger (waste,
system hold-up, cartridge, export to the analytical station).

Time. The cell owns a ``ReactionClock`` (sample_clock.IntegratedClock, fixed grid from t = 0): containers on the
bench, or idle in a station, relax to the ambient temperature and keep reacting at that temperature. An event that
touches a container commits the exposure up to that moment, so the same history gives byte-identical states
however a wait is split. A running job computes its process from the job start with fixed internal steps (a
deterministic function of the elapsed time, its noise drawn from a stream keyed by the job) and applies it when
the job ends, is cancelled or faults.

Commands. ``SynthesisCell.dispatch`` is the protocol layer; ``SynthesisLayer`` is the instrument layer
(set_parameters, get_status, get_results, wait, cancel, recover and the start commands). Both run the same
Station.start code (physchem_devices.Station, reused). Errors are SiLA 2 classes from device_commands.py; the
stations' defined error identifiers are in STATION_ERRORS. ``manual(asset)`` is the agent-visible manual,
generated from the same command, setting and result schemas.

Simulation settings and methods
Anton Paar Monowave 400. experiment limits (15 to 300 °C, 1 to 30 bar, 0 to 850 W, 0 to 1200 rpm, heat and hold time to 360000 s, cool-to 25 to 300 °C, defaults), the sealed-vial pressure law P = Psat(T) + Pnc T/T0, the power balance C dT/dt = eta P - UA (T - Ta) with compressed-air cooling, and the 50 °C / 1.2 bar unlock rule
assets/reactions/antonpaar_monowave400_thermophysical_library/templates.json (dataset, data) NIST Antoine fits, heat capacities, densities and dielectric loss at 2450 MHz of the solvents in SOLVENTS
Syrris Asia Discovery. syringe flow ranges, chip volumes, loop volumes, -15 to 150 °C, 1 to 20 bar back pressure, pump pressure P = BPR + R Q, the vapour risk test BPR + 1 atm <= Psat(T), and the CSTR-cell transport
Radleys Mya 4.  Mya 4 zone limits (-30 to 180 °C block, -25 to 175 °C reaction probe, 100 to 1000 rpm, steps of 1 to 960 min, at most 10 steps, max delta T 1 to 50 K, storage interval 2 to 360 s), block heat capacity, heater and cooler power, block-to-liquid conductance, the coolant rule for the lowest block temperature
Biotage Selekt. Sfar cartridge table (column volume, default flow, load capacity, 20 bar), rack table, silica solvent strengths eps0, run setup ranges (1 to 300 mL/min, 10 segments, UV 200 to 400 nm, threshold 1 to 6400 mAU), retention k = k0 exp(-S strength) and UV A = epsilon c l
CEM Liberty Blue. scale 0.005 to 5 mmol, the cycle order deprotect, wash, couple, wash, first-order Arrhenius deprotection and coupling with the deletion bookkeeping of unreacted chains
Cytiva ÄKTA oligosynt. scale 10 µmol to 12 mmol, the cycle order detritylate, couple, oxidise, cap, wash; DMT release read by the UV monitor; up to three wavelengths 190 to 700 nm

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

    python3 -B -m labdojo.simulator.synthesis_devices      one reaction through all six stations
"""

import argparse
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
from math import ceil, erf, exp, floor, isfinite, log, sqrt
from random import Random
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state

from labdojo.simulator.synthesis import (
    A, AB, AMBIENT_C, ASIA_CELLS, ASIA_DEAD_UL, ASIA_MARGIN, ASIA_NOISE_BAR, ASIA_PUMP_LIMIT_BAR, ASIA_REACTORS,
    ASIA_RESISTANCE, ASIA_SOURCE, ASSETS, ASSET_FILE, ATM_BAR, AsiaDiscovery, BENCH_TAU_S, CAPPED, CARTRIDGES,
    CLOCK_STEP_S, CONTAINER_FORMATS, Container, DATASET_REVISION, DMT_SPECTRUM, LB_AGGREGATION, LB_KINETICS,
    LB_METHOD, LB_OVERHEAD, LB_SOURCE, LB_VOLUMES, LIBRARY, LibertyBlue, MAX_LENGTH, MW_AUTOSAMPLER_S,
    MW_EFFICIENCY_SCALE, MW_IR_DEVIATION, MW_NOISE, MW_POWER_DENSITY, MW_SOURCE, MW_SPEC, MW_UNLOCK, MW_VIALS,
    MYA_COOLANT_C, MYA_SOURCE, MYA_STEP_S, MYA_STIR, MYA_THERMAL, Monowave, Mya4, OLIGOS, OLIGO_CE_MAX,
    OLIGO_CHEMISTRY, OLIGO_FLOW_PER_CV, OLIGO_METHOD, OLIGO_OVERHEAD_S, OLIGO_SOURCE, OLIGO_UV, Oligosynt,
    PARAMETERS, PEPTIDES, PEPTIDE_SIDE, R, RACKS, REACT, REACTION, RESIDUE_DA, RESIN, R_GAS, ReactionClock, S,
    SELEKT_DWELL_ML, SELEKT_MAX_BAR, SELEKT_PACKING, SELEKT_PATH_CM, SELEKT_PLATES, SELEKT_SATURATION_AU,
    SELEKT_SILICA, SELEKT_SOURCE, SMALL, SOLVENTS, SOLVENT_UV, STATIONS, STATION_ERRORS, SUPPORT, SYNTHETIC,
    SYRINGES, Selekt, Station, SynthesisCell, SynthesisError, SynthesisLayer, TRAY_FIELDS, UNIT_DA,
    WATER_DA, _amounts, _cls, _ctype, _downsample, _ensure, _expm1, _has_contents, _k, _key,
    _lineage_label, _name, _range_check, _react_effect, _register, _s, _set, _solvent, _value, bottle, catalogue,
    check, demo, dominant, gaussian_cdf, kinetics, manual, manual_text, mix_solvents, molar_mass, oligo, peptide,
    public_spec, rate_constants, react, reaction_mixture, resin, solvent_range_c, spec, support,
    vapour_pressure_bar,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--manual", choices=ASSETS)
    args = parser.parse_args(argv)
    if args.manual:
        print(manual_text(args.manual), end="")
        return
    print(json.dumps(demo(args.seed), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
