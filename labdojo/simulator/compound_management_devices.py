"""Compound management workstations (workstation_expansion_plan.md section 4, batch 2).

Five walk-away instruments that share one compound-management cell:

    asset                        instrument                                              behaviour source
    powder_dosing_station        METTLER TOLEDO Quantos Q2 + XPE206DR (ChemLab CHEM-174)  Quantos Operating Instructions
    tube_decapper                Azenta IntelliXcap S1 46-0001 (CHEM-177)                 simulation settings
    vacuum_concentrator          Genevac / SP Industries miVac 2 Duo (CHEM-036)           simulation settings
    acoustic_dispenser           Beckman Coulter Echo 650 series (self-built)             Beckman documents, literature
    reagent_dispenser            Thermo Scientific Multidrop Combi (self-built)           Thermo specification and manual

Sample state. Every container is a ``Labware`` whose positions hold ``absorbance_reader.Well`` objects: the same
immutable wells, components and helpers (``sample_state.split``, ``combine``, ``drained``) that the liquid model
uses, so a volume or component change here is the same arithmetic as a pipetted one. Solvents are registered
solute components measured in µL (``solvent_water``, ``solvent_dmso``, ``solvent_methanol``,
``solvent_acetonitrile``); ``Well.volume_ul`` always equals the sum of the solvent components of a well. A dry
powder is a well with no liquid and a compound amount. Each operation declares the components it changes
(``CHANGES``); ``CompoundManagementCell.totals`` sums every component over the labware, the waste and the cold
trap, so conservation is checked by comparing totals before and after. A dispense that brings a well above its
capacity overflows (``_fill``, shared by the Echo and the Multidrop, neither of which knows what a destination well
holds): the excess leaves at the mixed composition into the waste and the job result lists the well in
``overflow_wells``. Noise is hash-derived
(``liquid_model.rng_for``), so no random stream depends on how often the clock is advanced.

Time. ``GridClock`` integrates the two time-dependent processes of this cell on fixed grids anchored at t = 0,
in the convention of ``sample_clock.IntegratedClock``: the conditions of every container are recorded as constant
pieces between events (equal neighbours merge), step k of a process covers [(k - 1) h, k h] and is applied once
the clock reaches k h, and ties are broken by process order. Advancing the same interval in one call or in any
number of pieces gives byte-identical states (partition invariance).

    vacuum_evaporation  step 10 s   solvent removal under vacuum (Raoult partial pressures, Antoine vapour
                                    pressures), in a running concentrator
    hydration           step 60 s   water uptake of DMSO solutions and hygroscopic powders in open containers

Two command layers. The protocol layer runs steps (``CompoundManagementCell.run_protocol``); the instrument layer
(``StationLayer``) offers set_parameters, get_status, get_results, wait, cancel and the start commands of each
device. A start command is translated into the protocol step that means the same operation and runs through
the same ``CompoundManagementCell.start``, so both layers give byte-identical sample state and records. Errors
are the SiLA 2 classes of ``device_commands``; the defined-error identifiers of this cell are in STATION_ERRORS.
``manual(asset)`` is the agent-visible manual, generated from the same command, setting and result schemas the
layers validate against.

Simulation settings and methods
Genevac miVac 2 Duo. ideal-Raoult boiling-only mass transfer, pump duty of the H2O and -OH run types, SELECT settings (temperature 30 to 80 °C or off, run type, TOTAL and HEAT time, AUTO or MANUAL), Er 07 rotor imbalance
Azenta IntelliXcap S1. the five operation modes, _ixs_direction and the three cycle-time settings of the IntelliXcap S1
assets/reactions/genevac_mivac2_evaporation_library/templates.json   NIST Antoine fits (data, not code)

    Copyright (c) 2026 Zirui Song, Jiadong Zhang, Jiahao Zhang, Xiaosong Ma, Xiaojun Chang, Xiuying Chen

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
    documentation files (the "Software"), to deal in the Software without restriction, including without
    limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the
    Software, and to permit persons to whom the Software is furnished to do so, subject to the following
    conditions: The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
    OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE
    AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR
    OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
    WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

The concentrator removes solvent on the fixed grid using each well’s area. The model omits the trap capacity,
rotor ramp, lid angle and front panel. A timed decapper job changes the tube closure in the shared sample state.
The Quantos, Echo and Multidrop use the vendor documents named in PARAMETERS. No scored task uses these devices; none appears in an existing task's workcell.
"""

# 保留原有导入和模块属性，供既有调用方使用。
from copy import deepcopy
from dataclasses import dataclass, replace
import json
from math import exp, isfinite, log
import re
import tomllib

from labdojo.paths import ROOT

from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.device_commands import (
    DEFINED_ERRORS, FRAMEWORK_ERRORS, UNDEFINED_ERROR, DefinedExecutionError, FrameworkError, SilaError,
    UndefinedExecutionError, ValidationError, arg, check_value)
from labdojo.simulator.liquid_model import rng_for
from labdojo.simulator.sample_clock import _completed_steps

from labdojo.simulator.compound_management.constants import (
    CATALOG, CATALOG_FILE, CHANGES, COMPOUND, CRC, ECHO_BROCHURE, ECHO_CHERRY, ECHO_PAGE, ECHO_RANGE, ECHO_SOP,
    ELLSON, HUGHES, IMPURITY, IXS_SETUP, MD_MANUAL, MD_SHEET, MIVAC_BROCHURE, MIVAC_SETUP, MT_GUIDE,
    NIST, OLECHNO, P, PARAMETERS, QUANTOS_OI, SLAS, SOLVENT, SOLVENTS,
    _analytical, _ensure, _entry, _file, _name,
)
from labdojo.simulator.compound_management.runtime import (
    CLOSURES, FORMATS, PLATE_FORMATS, PROCESS_ORDER, ROW_NAMES, STATION_ERRORS,
    Exposure, GridClock, Labware, StationDevice, StationError,
    _Tracked, _add, _expm1, _fill, _has_contents, _lineage_tag, _set_solvent, _take, _well_rc,
    molar_mass, plate_positions, powder, powder_mass_mg, saturation_pa, solution, solvent_volume,
)
from labdojo.simulator.compound_management.instruments import (
    ASSETS, DEVICE_TYPES, MODES, AcousticDispenser, PowderDosingStation, ReagentDispenser, TubeDecapper,
    VacuumConcentrator, _log_interpolate, _overflow_view, cycle_direction,
)
from labdojo.simulator.compound_management.settings import (
    CALIBRATIONS, COMMANDS, GENERIC, INFO, JOB_FIELDS, REGISTRY, SETTINGS, SETTING_EVIDENCE, Command,
    _ECHO_PICK, _LABWARE, _LOAD_RESULTS, _asset, _check, _r, _setting_evidence, step_fields, validate_step,
)
from labdojo.simulator.compound_management.cell import CompoundManagementCell, StationLayer, _public_spec, main, manual, manual_text


if __name__ == "__main__":
    main()
