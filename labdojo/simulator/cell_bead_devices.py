"""Walk-away stations for synthetic cell and bead samples (batch 5c).


Tube, optics and sorter operate on the station’s shared sample state.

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

"""

from copy import deepcopy
from dataclasses import replace
import json
from math import exp, expm1, floor, pi, sqrt
from random import Random

from labdojo.simulator import analytical_devices
from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import liquid_model
from labdojo.simulator import physchem_devices as shared
from labdojo.simulator import rna_workflow as rna
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state as state
from labdojo.simulator import sample_types
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import cell_bead_instruments as _instruments


# 首次导入沿用共享绑定。reload 重新发布一份完整的基线，供补丁作用域退出后继续使用。
if "PARAMETERS" in globals():
    _instruments._refresh_parameter_exports(reset=True)
del _instruments

from labdojo.simulator.cell_bead_common import (
    ADC_MAX, AMBIENT_C, ANALYTE_COMPONENTS, BD_GUIDE, BD_HTS, BD_SPEC, BD_VOLTAGE_SETUP, BEADS, BEAD_BINDING,
    BEAD_CAPACITY, BEAD_FILM, BEAD_Q10, BEAD_RATES, BEAD_RELEASE, BINDIT, BMG_GAIN, BMG_SOLUBILITY, BMG_SPEC, BOUND,
    CED_EXCHANGE, CELL_DIAMETERS, CELL_LABEL, COMPOUND, COUNT_FILL_RANGE, COUNT_PRECISION,
    COUNT_QUICK_GUIDE, COUNT_RANGE, COUNT_TIME, CUP_VOLUME, CellBeadStation, DIAMETER_RANGE, EVENT_LIMIT,
    FLOW_ENDPOINTS, FLOW_SIGNAL, FORMATS, FSC_EXP, IMAGE_VOLUME, KF_GUIDE, KF_VOLUME, LASER_NM,
    MIX_RELATIVE, MIX_SPEEDS, MW_MG_NMOL, NEPH_GRID, NEPH_NOISE_SD_REL, NEPH_OPTICS, PARAMETERS, PARTICLES,
    PHASES, PIXEL_UM, PMT_EXP, PMT_REF_V, PRECIPITATE, PRECIPITATION, PRECIP_RATE, PRECISION_FRAMES,
    ROCHE_GUIDE, ROCHE_SPEC, SOLUBILITY, SPILLOVER, STAIN_SIGNALS, STATION_ERRORS, SYNTHETIC, StationError,
    WELL_FIELDS, adc, analyte, bind, bound, coefficient, combine, commands, concentrations, convert,
    counter_images, detach_particles, flow_bins, free, inventory, number, plate_positions, populated,
    precipitate, release, require_liquid, rna_silica, step_settings, take, transport,
)
from labdojo.simulator.cell_bead_instruments import (
    ASSETS, CALL_RESULTS, CellCounter, FlowCytometer, GENERIC_RETURNS, MagneticBeadProcessor, Nephelometer,
    PUBLIC_STATE, STATIONS, StationLayer, cls, manual, manual_text,
)


class CellBeadCell(shared.PhyschemCell):
    """One inventory of plates, on-bench and instrument positions, and one integrated clock."""

    def __init__(self, *, seed=0, faults=None, official_ops=False):
        super().__init__(seed=seed, faults=faults, official_ops=official_ops)
        self.ledger = {"waste": {}, "counter_residual": {}}

    def add_station(self, key, device_id=None, *, optics_profile=None, counting_profile=None, official_ops=None):
        cls = STATIONS[key]
        device_id = device_id or key
        if not isinstance(device_id, str) or not device_id or device_id in self.stations:
            raise ValueError(f"invalid or duplicate device ID {device_id!r}")
        options = {}
        if optics_profile is not None:
            if key != CellCounter.KEY:
                raise ValueError(f"{device_id}: optics_profile is only supported for Cedex")
            options["optics_profile"] = optics_profile
        if counting_profile is not None:
            if key != CellCounter.KEY:
                raise ValueError(f"{device_id}: counting_profile is only supported for Cedex")
            options["counting_profile"] = counting_profile
        enabled = self._official_ops_enabled(key, device_id) if official_ops is None else bool(official_ops)
        self.stations[device_id] = cls(self, device_id, faults=self._faults.get(device_id),
                                       official_ops=enabled, **options)
        return self.stations[device_id]

    def add_plate(self, plate_id, fmt, wells, *, label=""):
        """Register a human-loaded synthetic plate or Cedex cup tray."""
        if fmt not in FORMATS or not isinstance(plate_id, str) or not plate_id or plate_id in self.containers:
            raise ValueError(f"invalid format {fmt!r} or duplicate plate ID {plate_id!r}")
        _, _, _, capacity, area = FORMATS[fmt]
        positions = plate_positions(fmt)
        for name, well in wells.items():
            if name not in positions or not isinstance(well, Well) or not 0 <= well.volume_ul <= capacity:
                raise ValueError(f"invalid well {name!r} or fill volume for {fmt}")
        # The base Plate constructor currently accepts only 96-well addresses.
        # Validate the full format above, then populate the shared Well dictionary.
        plate = Plate(plate_id, fmt, area, capacity, {}, {})
        plate.wells.update(wells)
        self.containers[plate_id] = shared.Container(plate_id, fmt, plate, label=label)
        self.clock.track(plate, lambda: self._conditions(plate_id))
        return plate

    def _conditions(self, container_id):
        return sample_clock.Conditions()

    def _station(self, device_id):
        if not isinstance(device_id, str):
            raise dc.ValidationError("device", "station ID must be text", "use an ID from describe_instruments")
        return super()._station(device_id)

    def load(self, device_id, position, container_id):
        if not isinstance(container_id, str) or container_id not in self.containers:
            raise dc.ValidationError("container_id", "unknown labware ID", "register labware on the bench first")
        super().load(device_id, position, container_id)

    @shared.lineage_guard()
    def take_aliquot(self, plate_id, well_id, volume_ul):
        """Remove a bench aliquot as a shared Well for an existing downstream instrument."""
        carrier = self.containers[plate_id]
        if carrier.location[0] != "bench":
            raise StationError("CommandRejected", "labware is loaded", "unload the plate before taking an aliquot")
        volume_ul = dc.check_value("volume_ul", {"type": "number", "minimum": 0.0}, volume_ul, None)
        self.sync()
        self._touch(plate_id)
        original = carrier.plate.wells[well_id]
        if not 0 < volume_ul <= original.volume_ul - original.droplet_ul:
            raise dc.ValidationError("volume_ul", "invalid aliquot volume", "use an available positive volume")
        transfer = liquid_model.transfer(
            original, Well(0.0, 0.0), None, volume_ul, liquid_model.validate_knobs({"tip": "new"}),
            liquid_model.IDEAL, well_area_mm2=carrier.plate.well_area_mm2,
            event_key=(plate_id, well_id, "bench_aliquot"), aspirate_column=True)
        carrier.plate.wells[well_id] = transfer.source
        return self._lineage_aliquot_well(plate_id, well_id, original, transfer.dest, volume_ul)

    def _lineage_aliquot_well(self, plate_id, well_id, before, aliquot, set_volume_ul):
        """The bench aliquot is a child node of the well's contents; it leaves in the agent's hand (container
        "bench") and carries its node to wherever it is put. Without a log the aliquot is returned as it is."""
        log = lineage.active(self)
        if log is None:
            return aliquot
        wells = self.containers[plate_id].plate.wells
        parent = lineage.held(log, plate_id, well_id, before, time_s=self.time_s)
        wells[well_id] = lineage.tag(wells[well_id], parent)
        child = log.new_node([parent])
        taken = before.volume_ul - wells[well_id].volume_ul
        log.record("aliquot", instrument="bench", time_s=self.time_s, inputs=[(parent, taken)],
                   outputs=[(child, "bench", aliquot.volume_ul)], set_volume_ul=set_volume_ul,
                   loss_ul=taken - aliquot.volume_ul)
        return lineage.tag(aliquot, child)

    def truth(self):
        """Evaluator-only inventory including every well and the detector line and waste."""
        self.sync()
        return {"time_s": self.time_s, "plates": {
            name: {"location": list(carrier.location), "wells": {
                well_id: inventory(well) for well_id, well in carrier.plate.wells.items()}}
            for name, carrier in self.containers.items()},
            "waste": dict(self.ledger["waste"]),
            "counter_residual": {name: inventory(well) for name, well in self.ledger["counter_residual"].items()},
            "stations": {name: station.hidden() for name, station in self.stations.items()}}
