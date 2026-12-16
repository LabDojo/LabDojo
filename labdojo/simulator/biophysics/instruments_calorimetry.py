"""TA Instruments DSC 2500 and MicroCal PEAQ-ITC Automated calorimetry."""

from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from math import exp, floor, log, pi, sin, sqrt
from random import Random

from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.biophysics.constants import CAL, LIGAND, PROTEIN, R_GAS, ZERO_C, _p
from labdojo.simulator.biophysics.settings import BiophysicsError, ValidationError
from labdojo.simulator.biophysics.runtime import (
    Carrier, Device, DeviceFault, _covariance, _moving_average, _round, _series, active_sites_molar, add_to_ledger,
    draw, levenberg_marquardt, ligand_constants, protein_fractions, unfolding_enthalpy_kj_mol,
)
from labdojo.simulator.biophysics.official_ops import OfficialOpsMixin, _v, itc_spec

# ================================================================ DSC 2500

COOLING_CAPACITY_RCS40 = ((50.0, 175.0), (20.0, 40.0), (10.0, 0.0), (5.0, -15.0), (1.0, -40.0))  # °C/min, lowest °C (brochure)


def cooling_capacity_c_min(temperature_c):
    """Largest controlled cooling rate of the RCS40 at a temperature (Discovery DSC brochure table)."""
    best = 0.0
    for rate, lowest in COOLING_CAPACITY_RCS40:
        if temperature_c >= lowest:
            best = max(best, rate)
    return best


def integrate_heatflow(times, flows, baseline):
    """Baseline-subtracted trapezoid integral (mJ for mW and s) and sampled peak."""
    corrected = [q - b for q, b in zip(flows, baseline)]
    area = sum((corrected[i] + corrected[i + 1]) / 2 * (times[i + 1] - times[i]) for i in range(len(times) - 1))
    peak = max(range(len(corrected)), key=lambda i: corrected[i]) if corrected else None
    return area, corrected, peak


def analyze_dsc(times, temps, flows, sample_mass_mg):
    """Automatic analysis of one heating ramp: linear baseline, peak temperature, extrapolated onset and enthalpy."""
    n = len(temps)
    empty = {"transition_detected": False, "onset_temperature_c": None, "peak_temperature_c": None, "peak_height_mw": None,
             "area_mj": None, "enthalpy_j_g": None}
    if n < 30:
        return empty
    edge = max(3, n // 20)
    a0, a1 = sum(flows[:edge]) / edge, sum(flows[-edge:]) / edge
    t0, t1 = sum(temps[:edge]) / edge, sum(temps[-edge:]) / edge
    guess = [a0 + (a1 - a0) * (t - t0) / (t1 - t0) for t in temps]
    peak = max(range(n), key=lambda i: flows[i] - guess[i])
    tp = temps[peak]
    width = _p("dsc.baseline_window_c")

    def window(center):
        center = min(max(center, temps[0] + 1.0), temps[-1] - 1.0)
        idx = [i for i, t in enumerate(temps) if abs(t - center) <= 1.0]
        return idx, center

    low_idx, low_c = window(tp - width)
    high_idx, high_c = window(tp + width)
    if not low_idx or not high_idx or high_c <= low_c:
        return empty
    ql = sum(flows[i] for i in low_idx) / len(low_idx)
    qh = sum(flows[i] for i in high_idx) / len(high_idx)
    baseline = [ql + (qh - ql) * (t - low_c) / (high_c - low_c) for t in temps]
    diffs = [flows[i + 1] - flows[i] for i in low_idx[:-1] + high_idx[:-1]]
    noise = sqrt(sum(d * d for d in diffs) / max(1, len(diffs)) / 2.0) if diffs else 0.0
    span = [i for i, t in enumerate(temps) if low_c <= t <= high_c]
    area, corrected, _ = integrate_heatflow([times[i] for i in span], [flows[i] for i in span], [baseline[i] for i in span])
    smooth = _moving_average(corrected, 3)
    top = max(range(len(span)), key=lambda i: smooth[i])
    height = smooth[top]
    floor_mw = max(noise, _p("dsc.noise_uw") * 1e-3)
    if height < _p("dsc.detection_sigma") * floor_mw:
        return empty
    # Extrapolated onset: tangent at the steepest point of the leading edge meets the baseline.
    ts = [temps[i] for i in span]
    steepest, slope = None, 0.0
    for i in range(1, top + 1):
        s = (smooth[i] - smooth[i - 1]) / max(ts[i] - ts[i - 1], 1e-9)
        if s > slope:
            steepest, slope = i, s
    onset = ts[steepest] - smooth[steepest] / slope if steepest is not None and slope > 0 else None
    return {"transition_detected": True, "onset_temperature_c": _round(onset, 5), "peak_temperature_c": _round(ts[top], 5),
            "peak_height_mw": _round(height, 5), "area_mj": _round(area, 5),
            "enthalpy_j_g": _round(area / sample_mass_mg, 5) if sample_mass_mg else None}


def kissinger(points):
    """ln(beta / Tp^2) against 1 / Tp: apparent activation energy (kJ/mol) of a scan-rate series."""
    if len({rate for rate, _ in points}) < 2:
        return None
    xs = [1.0 / (tp + ZERO_C) for _, tp in points]
    ys = [log(rate / (tp + ZERO_C) ** 2) for rate, tp in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return -slope * R_GAS / 1000.0


DSC_TRAY_POSITIONS = tuple(str(n) for n in range(1, 55))
DSC_CELL_POSITIONS = dict.fromkeys(("sample_cell", "reference_cell"), ("tzero_hermetic_pan",))


def dsc_cell_view(sample_id, reference_id, declarations):
    sample = declarations.get(sample_id, "unknown") if sample_id is not None else None
    reference = declarations.get(reference_id, "unknown") if reference_id is not None else None
    return {
        "sample_pan_id": sample_id,
        "reference_pan_id": reference_id,
        "sample_contents": sample,
        "reference_contents": reference,
        "pair_valid": sample in ("empty", "loaded") and reference == "empty" and sample_id != reference_id,
        "heat_flow_uw": None,
    }


def dsc_autosampler_route(state, formats, declarations, *, cell_position, tray_position=None):
    """Validate an explicitly declared empty pan move against live or projected state."""
    origins = state.get("autosampler_origins")
    if origins is None:
        raise DeviceFault("CommandRejected", "DSC autosampler seating is disabled.", "enable official_ops_autosampler in the layout")
    if state["state"] == "running":
        raise DeviceFault("DeviceBusy", "The DSC cell is in use.", "wait for the job to end or cancel it")
    if state["state"] == "faulted":
        raise DeviceFault("DeviceFaulted", "The DSC needs recovery.", "recover the DSC first")
    if not state["cell_lid_open"]:
        raise DeviceFault("CommandRejected", "The DSC cell lid is closed.", "call open_cell_lid first")
    if cell_position not in DSC_CELL_POSITIONS:
        raise DeviceFault("PositionUnknown", "The requested DSC cell seat does not exist.", "use sample_cell or reference_cell")

    tray = state["positions"]
    cell = state["cell"]
    seats = {"sample_cell": cell["sample_pan_id"], "reference_cell": cell["reference_pan_id"]}
    if tray_position is not None:
        source, target = tray_position, cell_position
        if source not in DSC_TRAY_POSITIONS:
            raise DeviceFault("PositionUnknown", "The requested DSC tray slot does not exist.", "use a numbered tray slot from 1 to 54")
    else:
        source, target = cell_position, origins[cell_position]
        if seats[source] is not None and target is None:
            raise DeviceFault("CommandRejected", "This seated pan has no autosampler source slot.",
                              "use manual unload_labware for a manually seated pan")

    occupied = tray | seats
    pan = occupied.get(source)
    if pan is None or sum(carrier == pan for carrier in occupied.values()) != 1:
        raise DeviceFault("CarrierMissing", "The DSC source must hold exactly one uniquely seated carrier.",
                          "check the occupied positions and labware list")
    if occupied.get(target) is not None:
        raise DeviceFault("PositionOccupied", "The DSC destination already holds a carrier.", "unload that position first")
    if formats.get(pan) not in DSC_CELL_POSITIONS[cell_position]:
        raise DeviceFault("WrongFormat", "The DSC position requires a compatible pan.", "use a pan of an accepted format")
    if declarations.get(pan) != "empty":
        raise DeviceFault("CommandRejected", "Autosampler seating only accepts pans declared empty in the layout.",
                          "select an explicitly declared empty pan")
    return source, target, pan


class DSC2500(Device):
    asset = "ta_dsc2500"
    positions_spec = dict.fromkeys(DSC_TRAY_POSITIONS, ("tzero_hermetic_pan",))
    OFFICIAL_IMMEDIATE = ("open_cell_lid", "close_cell_lid", "standby")
    OFFICIAL_START = ("equilibrate",)

    def __init__(self, station, **options):
        super().__init__(station, **options)
        self._cell = None
        self._run = None
        self._eq = None
        self._cell_lid_open = bool(self.official_ops)
        self._purged = False
        self._equilibrated = False
        self._standby = False
        self._cell_temp_c = station.ambient_c if station is not None else _p("lab.ambient_temperature_c")
        self._equilibrated_signature = None
        self._purge_flow_ml_min = 50.0

    def configure_cell_pans(self, declarations, *, autosampler=False):
        """Enable furnace seating for a layout with declared pan contents."""
        if not self.official_ops:
            raise ValueError("DSC dsc_cell_pans requires official_ops mode")
        if not isinstance(declarations, dict) or any(
            not isinstance(pan, str) or not pan or contents not in ("empty", "loaded", "unknown")
            for pan, contents in declarations.items()
        ):
            raise ValueError("DSC dsc_cell_pans must map pan IDs to empty, loaded or unknown")
        self._cell_pan_declarations = dict(declarations)
        self.positions_spec = self.positions_spec | DSC_CELL_POSITIONS
        self.positions.update(dict.fromkeys(DSC_CELL_POSITIONS))
        if autosampler:
            self._autosampler_origins = dict.fromkeys(DSC_CELL_POSITIONS)

    def _check_cell_access(self, position):
        if position not in DSC_CELL_POSITIONS or position not in self.positions:
            return
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")
        if not self._cell_lid_open:
            raise DeviceFault("CommandRejected", "The DSC cell lid is closed.", "call open_cell_lid first")

    def place(self, position, carrier):
        self._check_cell_access(position)
        super().place(position, carrier)

    def remove(self, position):
        self._check_cell_access(position)
        carrier = super().remove(position)
        if hasattr(self, "_autosampler_origins") and position in DSC_CELL_POSITIONS:
            self._autosampler_origins[position] = None
        return carrier

    def autosampler_transfer(self, *, cell_position, tray_position=None):
        """Commit a tray/cell transfer to the two seats and the station location ledger."""
        view = self.inspect()
        state = view.get("official_ops", {}) | {"positions": view["positions"], "state": view["state"]}
        formats = {carrier.id: carrier.format for carrier in self.positions.values() if carrier is not None}
        source, target, pan = dsc_autosampler_route(
            state, formats, getattr(self, "_cell_pan_declarations", {}),
            cell_position=cell_position, tray_position=tray_position,
        )
        if self.station.location.get(pan) != (self.id, source):
            raise DeviceFault("CarrierMissing", "The DSC source disagrees with the station location.",
                              "check the occupied positions and labware list")
        carrier = self.positions[source]
        if carrier.format not in self.positions_spec[target]:
            raise DeviceFault("WrongFormat", "The DSC destination requires a compatible pan.", "use a pan of an accepted format")
        self.positions[source] = None
        self.positions[target] = carrier
        self.station.location[pan] = (self.id, target)
        self._autosampler_origins[cell_position] = tray_position
        return {"labware": pan, "dsc_source_position": source, "dsc_target_position": target}

    def official_commands(self):
        return (*self.OFFICIAL_IMMEDIATE, *self.OFFICIAL_START) if self.official_ops else ()

    def official_immediate_commands(self):
        return self.OFFICIAL_IMMEDIATE if self.official_ops else ()

    def official_start_commands(self):
        if not self.official_ops:
            return {}
        return {
            "equilibrate": (
                "equilibrate the DSC cell at the target temperature while purging with the configured purge gas",
                {
                    "temperature": {"type": "number", "unit": "°C", "minimum": -40.0, "maximum": 400.0, "required": False,
                                    "description": "target equilibration temperature (default 25 °C)"},
                    "duration_s": {"type": "number", "unit": "s", "minimum": 10.0, "maximum": 3600.0, "required": False,
                                   "description": "equilibration duration (default 120 s)"},
                },
                "start_equilibrate",
            ),
        }

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        specs = {
            "open_cell_lid": {"kind": "official_op", "description": "open the DSC cell lid (allowed when idle or faulted)",
                              "uses_command": False, "arguments": {}},
            "close_cell_lid": {"kind": "official_op", "description": "close the DSC cell lid before purging/equilibrating (allowed when idle or faulted)",
                               "uses_command": False, "arguments": {}},
            "standby": {"kind": "official_op", "description": "put the DSC cell and cooler into standby (re-equilibrate required)",
                        "uses_command": False, "arguments": {}},
        }
        for verb, (desc, args, _) in self.official_start_commands().items():
            specs[verb] = {"kind": "start", "description": desc, "uses_command": True, "arguments": args}
        return specs

    def _idle_telemetry(self):
        """Return TRIOS-style idle heat flow and dual purge flow signals independent of hidden pan contents."""
        if self._state == "faulted":
            return {"heat_flow_uw": None, "cell_purge_ml_min": None, "base_purge_ml_min": None}
        if self._standby or self._cell_lid_open:
            return {"heat_flow_uw": None, "cell_purge_ml_min": 0.0, "base_purge_ml_min": 0.0}
        now_s = round(self.station.time_s, 6) if self.station is not None else 0.0
        purge_setpoint = max(0.0, float(getattr(self, "_purge_flow_ml_min", 50.0)))
        key = (
            f"{self.id}|dsc_idle|{now_s}|{int(self._purged)}|{int(self._equilibrated)}|"
            f"{round(self._cell_temp_c, 3)}|{round(purge_setpoint, 3)}"
        )
        rng = Random(int.from_bytes(sha256(key.encode("utf-8")).digest()[:8], "big"))
        cell_purge = 0.0 if purge_setpoint <= 0.0 else round(max(0.0, purge_setpoint + rng.gauss(0.0, 0.15)), 2)
        base_purge = round(max(0.0, 300.0 + rng.gauss(0.0, 0.5)), 2)
        noise_sd = _p("dsc.noise_uw")
        if self._purged and self._equilibrated:
            heat_flow = round(rng.gauss(0.0, noise_sd), 2)
        else:
            offset_uw = _p("dsc.unpurged_baseline_offset_mw") * 1000.0
            heat_flow = round(offset_uw + rng.gauss(0.0, noise_sd * _p("dsc.unpurged_noise_multiplier")), 2)
        return {
            "heat_flow_uw": heat_flow,
            "cell_purge_ml_min": cell_purge,
            "base_purge_ml_min": base_purge,
        }

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = {
                "cell_lid_open": self._cell_lid_open,
                "purged": self._purged,
                "equilibrated": self._equilibrated,
                "standby": self._standby,
                "cell_temperature_c": round(self._cell_temp_c, 3),
                **self._idle_telemetry(),
            }
        if hasattr(self, "_cell_pan_declarations"):
            positions = view["positions"]
            view["official_ops"]["cell"] = dsc_cell_view(
                positions.pop("sample_cell", None), positions.pop("reference_cell", None),
                self._cell_pan_declarations,
            )
        if hasattr(self, "_autosampler_origins"):
            view["official_ops"]["autosampler_origins"] = dict(self._autosampler_origins)
        return view

    def on_method_changed(self, method):
        if self.official_ops:
            self._purge_flow_ml_min = float(method.get("purge_flow_ml_min", 50.0))
        if self.official_ops and self._equilibrated_signature is not None:
            sig = (method.get("purge_gas", "nitrogen"), method.get("purge_flow_ml_min", 50.0))
            if sig != self._equilibrated_signature:
                self._purged = False
                self._equilibrated = False
                self._equilibrated_signature = None

    def execute_official_immediate(self, verb, arguments):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        self.station._no_arguments(arguments)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")
        if verb == "open_cell_lid":
            self.station.advance(self.station.time_s + _p("dsc.lid_actuation_s"))
            self._cell_lid_open = True
            self._purged = False
            self._equilibrated = False
            self._equilibrated_signature = None
            return {"cell_lid_open": True}
        if verb == "close_cell_lid":
            self.station.advance(self.station.time_s + _p("dsc.lid_actuation_s"))
            self._cell_lid_open = False
            return {"cell_lid_open": False}
        if verb == "standby":
            if self._state == "faulted":
                raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
            self._standby = True
            self._purged = False
            self._equilibrated = False
            self._equilibrated_signature = None
            self._cell_temp_c = self.station.ambient_c
            return {"standby": True, "equilibrated": False}
        raise AssertionError(verb)

    def start_equilibrate(self, arguments, method):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        if self._cell_lid_open:
            raise DeviceFault("CellLidOpen", f"{self.id} cell lid is open; close it before equilibrating",
                              "call close_cell_lid first")
        target_c = float(arguments.get("temperature", 25.0))
        duration_s = float(arguments.get("duration_s", 120.0))
        self._purge_flow_ml_min = float(method.get("purge_flow_ml_min", 50.0))
        job_id = self.begin("equilibrate", arguments, method, duration_s)
        t0 = self.station.time_s
        self._eq = {"t0": t0, "start_c": self._cell_temp_c, "target_c": target_c,
                    "duration_s": duration_s, "method": deepcopy(method)}
        self._schedule(t0 + duration_s, self._finish_equilibrate)
        return job_id

    def _finish_equilibrate(self):
        eq = self._eq
        self._eq = None
        if eq is None:
            return
        method = eq["method"]
        self._cell_temp_c = eq["target_c"]
        self._standby = False
        self._purged = (method.get("purge_gas", "nitrogen") != "air"
                        and method.get("purge_flow_ml_min", 50.0) >= _p("dsc.min_purge_flow_ml_min"))
        self._equilibrated = self._purged
        self._equilibrated_signature = ((method.get("purge_gas", "nitrogen"), method.get("purge_flow_ml_min", 50.0))
                                        if self._equilibrated else None)
        self.finish({"cell_temperature_c": round(self._cell_temp_c, 3), "purged": self._purged,
                     "equilibrated": self._equilibrated, "standby": False})

    def conditions(self, position, carrier):
        if self._cell is not None and position in self._cell["positions"]:
            return self._cell["conditions"]
        return sample_clock.Conditions(temperature_c=self.station.ambient_c)

    def _uses_position(self, position):
        return self._run is not None and position in self._run["positions"]

    def _program(self, segments, start_c, t0):
        """Pieces (t_start, t_end, T_start, T_end, segment index, recorded) of one row's segments."""
        pieces, t, temp = [], t0, start_c
        for index, segment in enumerate(segments):
            if segment["type"] == "Equilibrate":
                target = segment["temperature"]
                ramp = abs(target - temp) / _p("dsc.equilibrate_rate_c_min") * 60.0
                if ramp > 0:
                    pieces.append((t, t + ramp, temp, target, index, False))
                    t += ramp
                pieces.append((t, t + _p("dsc.equilibrate_hold_s"), target, target, index, False))
                t += _p("dsc.equilibrate_hold_s")
                temp = target
            elif segment["type"] == "Isothermal":
                duration = segment["time"] * 60.0
                if duration > 0:
                    pieces.append((t, t + duration, temp, temp, index, True))
                    t += duration
            else:
                target = segment["temperature"]
                duration = abs(target - temp) / segment["rate"] * 60.0
                if duration > 0:
                    pieces.append((t, t + duration, temp, target, index, True))
                    t += duration
                temp = target
        return pieces, t

    def start_sequence(self, arguments, method):
        if self.official_ops and self._standby:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby", "call equilibrate before running a sequence")
        if any(self.positions.get(position) is not None for position in DSC_CELL_POSITIONS):
            raise DeviceFault("PositionOccupied", "A manually loaded pan occupies the DSC cell.",
                              "unload the cell positions before running a tray sequence")
        rows = arguments["rows"]
        segments = method["segments"]
        peak_c = max([self.station.ambient_c] + [s.get("temperature", -1e9) for s in segments])
        pan_type = method.get("pan_type", "tzero_hermetic") if self.official_ops else "tzero_hermetic"
        prepared = []
        for row in rows:
            sample = self.carrier_at(row["position"])
            reference = self.carrier_at(row["reference_position"])
            if sample.id == reference.id:
                raise ValidationError("rows", "Sample and reference positions must be different.", "use two separate pans")
            for pan in (sample, reference):
                well = pan.wells.get("A1")
                if well is None or well.volume_ul <= 0:
                    raise BiophysicsError("SampleMissing", f"pan {pan.id} is empty", "load separate filled sample and reference pans")
                if pan_type == "tzero_hermetic" and peak_c > _p("dsc.hermetic_max_c"):
                    raise BiophysicsError("PanLimit", f"pan {pan.id} holds liquid and the method reaches {peak_c} °C",
                                          f"keep sealed aqueous pans at or below {_p('dsc.hermetic_max_c')} °C")
            prepared.append((row, sample, reference))
        t = self.station.time_s
        timeline = []
        for row, sample, reference in prepared:
            pieces, end = self._program(segments, self.station.ambient_c, t + _p("dsc.load_s"))
            timeline.append((row, sample, reference, t, pieces, end))
            t = end + _p("dsc.load_s")
        job_id = self.begin("run_sequence", arguments, method, t - self.station.time_s)
        lid_open = self._cell_lid_open if self.official_ops else False
        unpurged = ((not self._purged) or method.get("purge_gas", "nitrogen") == "air"
                    or method.get("purge_flow_ml_min", 50.0) < _p("dsc.min_purge_flow_ml_min")) if self.official_ops else False
        self._run = {"positions": {p for row, *_ in prepared for p in (row["position"], row["reference_position"])},
                     "rows": [], "interval": method["sampling_interval"],
                     "lid_open": lid_open, "unpurged": unpurged, "pan_type": pan_type}
        for number, (row, sample, reference, t_row, pieces, end) in enumerate(timeline, 1):
            self._schedule(t_row, lambda n=number, r=row, s=sample, ref=reference: self._row_start(n, r, s, ref, segments))
            for piece in pieces:
                self._schedule(piece[0], lambda pc=piece: self._piece_start(pc))
                if piece[5]:
                    steps = int(floor((piece[1] - piece[0]) / method["sampling_interval"] + 1e-9))
                    for k in range(steps + 1):
                        self._schedule(piece[0] + k * method["sampling_interval"], lambda pc=piece, k=k: self._data_point(pc, k))
            self._schedule(end, self._row_end)
        self._schedule(t, self._finish_sequence)
        return job_id

    def _row_start(self, number, row, sample, reference, segments):
        bow = self.draw_theta(f"{self._active}:row{number}:baseline_bow_uw", -_p("dsc.baseline_flatness_uw"), _p("dsc.baseline_flatness_uw"))
        self._cell = {"positions": (row["position"], row["reference_position"]),
                      "conditions": sample_clock.Conditions(temperature_c=self.station.ambient_c)}
        warnings = []
        temp = self.station.ambient_c
        for segment in segments:
            if segment["type"] == "Ramp" and segment["temperature"] < temp and segment["rate"] > cooling_capacity_c_min(segment["temperature"]):
                warnings.append("A cooling ramp specified may exceed cooling capacity. Run continuing. (724)")
            temp = segment.get("temperature", temp)
        if self._run.get("lid_open"):
            warnings.append("DSC cell lid is open during sequence; ambient air ingress shifts baseline and causes oxidation.")
        if self._run.get("unpurged"):
            warnings.append("DSC cell is unpurged or purge flow/gas is insufficient; oxidative artifact expected.")
        self._run["rows"].append({"row": number, "position": row["position"], "reference_position": row["reference_position"],
                                  "sample_name": row.get("sample_name", ""), "sample_mass_mg": row["sample_mass"],
                                  "segments": {}, "warnings": warnings, "bow": bow, "sample": sample, "reference": reference,
                                  "oxidative": bool(self._run.get("lid_open") or self._run.get("unpurged")),
                                  "non_hermetic": self._run.get("pan_type", "tzero_hermetic") != "tzero_hermetic",
                                  "previous": None})

    def _piece_start(self, piece):
        t0, t1, start, end, _, _ = piece
        if start == end:
            conditions = sample_clock.Conditions(temperature_c=end)
        else:
            conditions = sample_clock.Conditions(temperature_c=end, ramp=(t0, start, abs(end - start) / (t1 - t0)))
        self._cell["conditions"] = conditions

    @staticmethod
    def _pan_state(well):
        if well is None or well.volume_ul <= 0:
            return 0.0, None, 0.0, 0.0
        item = well.components.get(PROTEIN)
        if item is None:
            return well.volume_ul, well.temperature_c, 0.0, 0.0
        shares = protein_fractions(item, well.temperature_c)
        moles = item.amount * 1e-9 / _p("protein_a.molar_mass_g_mol")
        return well.volume_ul, well.temperature_c, 1.0 - shares["native"], moles * unfolding_enthalpy_kj_mol(item.properties["tm_c"]) * 1000.0

    def _data_point(self, piece, k):
        row = self._run["rows"][-1]
        t = self.station.time_s
        sample = self.view(row["sample"]).get("A1")
        reference = self.view(row["reference"]).get("A1")
        state = (t, self._pan_state(sample), self._pan_state(reference))
        previous, row["previous"] = row["previous"], state
        if previous is None or k == 0:
            return
        dt = t - previous[0]
        cv = sample_state.VOLUMETRIC_HEAT_CAPACITY_J_ML_K * 1e-3  # J/(µL K)
        flow = 0.0
        for sign, now, before in ((1.0, state[1], previous[1]), (-1.0, state[2], previous[2])):
            volume, temp, unfolded, enthalpy = now
            if volume and temp is not None and before[1] is not None:
                flow += sign * cv * volume * (temp - before[1]) / dt
                flow += sign * enthalpy * (unfolded - before[2]) / dt
        program = sample_clock.air_temperature(self._cell["conditions"], t)
        noise_sd = _p("dsc.noise_uw") * 1e-3 * (_p("dsc.unpurged_noise_multiplier") if row.get("oxidative") else 1.0)
        extra_mw = 0.0
        if row.get("oxidative"):
            extra_mw += _p("dsc.unpurged_baseline_offset_mw") * (1.0 + max(0.0, program - 25.0) / 100.0)
            if program >= _p("dsc.oxidation_onset_c"):
                extra_mw -= _p("dsc.oxidation_peak_mw") * exp(
                    -0.5 * ((program - _p("dsc.oxidation_peak_c")) / _p("dsc.oxidation_sigma_c")) ** 2)
        if row.get("non_hermetic") and program >= _p("dsc.nonhermetic_evap_onset_c") and state[1][0] > 0:
            extra_mw += _p("dsc.nonhermetic_evap_mw") * exp(-0.5 * ((program - 102.0) / 4.0) ** 2)
        flow_mw = flow * 1e3 + extra_mw + row["bow"] * 1e-3 * (program - 25.0) / 275.0 + self._rng.gauss(0.0, noise_sd)
        index = piece[4]
        segment = row["segments"].setdefault(index, {"segment": index + 1, "time_s": [], "temperature_c": [], "heat_flow_mw": []})
        segment["time_s"].append(t)
        segment["temperature_c"].append(program)
        segment["heat_flow_mw"].append(flow_mw)

    def _row_end(self):
        self._cell = None

    def _finish_sequence(self):
        method = self._jobs[self._active]["method"]
        runs, series = [], []
        for row in self._run["rows"]:
            segments, transitions = [], []
            for index in sorted(row["segments"]):
                data = row["segments"][index]
                spec = method["segments"][index]
                rate = spec.get("rate", 0.0) if spec["type"] == "Ramp" else 0.0
                start = data["time_s"][0] if data["time_s"] else 0.0
                segments.append({"segment": data["segment"], "type": spec["type"], "rate_c_min": rate,
                                 "time_s": _series([t - start for t in data["time_s"]]),
                                 "temperature_c": _series(data["temperature_c"]), "heat_flow_mw": _series(data["heat_flow_mw"])})
                if spec["type"] == "Ramp" and data["temperature_c"] and data["temperature_c"][-1] > data["temperature_c"][0]:
                    result = analyze_dsc(data["time_s"], data["temperature_c"], data["heat_flow_mw"], row["sample_mass_mg"])
                    transitions.append({"segment": data["segment"], "rate_c_min": rate} | result)
                    if result["transition_detected"]:
                        series.append((rate, result["peak_temperature_c"]))
            runs.append({"row": row["row"], "position": row["position"], "reference_position": row["reference_position"],
                         "sample_name": row["sample_name"], "sample_mass_mg": row["sample_mass_mg"], "segments": segments,
                         "transitions": transitions, "warnings": row["warnings"]})
        energy = kissinger(series)
        analysis = None
        if energy is not None:
            analysis = {"points": [{"rate_c_min": r, "peak_temperature_c": tp} for r, tp in sorted(series)],
                        "kissinger_activation_kj_mol": _round(energy, 5)}
        self._run = None
        self.finish({"runs": runs, "scan_rate_analysis": analysis})

    def on_cancel(self):
        if self._eq is not None:
            elapsed = max(0.0, self.station.time_s - self._eq["t0"])
            if elapsed > 1e-9:
                frac = min(1.0, elapsed / max(self._eq["duration_s"], 1e-9))
                self._cell_temp_c = self._eq["start_c"] + (self._eq["target_c"] - self._eq["start_c"]) * frac
            self._eq = None
        self._cell = None
        self._run = None


# ================================================================ PEAQ-ITC Automated

def bound_complex(mt, xt, kd):
    """Equilibrium complex concentration (M) of a 1:1 site: the quadratic root."""
    if mt <= 0 or xt <= 0:
        return 0.0
    b = mt + xt + kd
    return (b - sqrt(max(b * b - 4.0 * mt * xt, 0.0))) / 2.0


def one_set_q(mt, xt, n, ka, dh, v0_l):
    """Heat content Q (J) of the active volume for one set of sites (Wiseman closed form)."""
    if mt <= 0 or n <= 0:
        return 0.0
    ka = min(max(ka, 1e-6), 1e16)
    a = 1 + xt / (n * mt) + 1 / (n * ka * mt)
    return n * mt * dh * v0_l / 2 * (a - sqrt(max(a * a - 4 * xt / (n * mt), 0.0)))


def cumulative_concentrations(m0, x0, volumes, v0):
    """Total concentrations after each injection with the MicroCal displaced-volume correction."""
    out, dv = [], 0.0
    for v in volumes:
        dv += v
        r = dv / v0
        out.append((m0 * (1 - r / 2) / (1 + r / 2), x0 * r * (1 - r / 2)))
    return out


def delta_q(q, volumes, v0):
    """Heat per injection from the heat contents."""
    out, previous = [], 0.0
    for i, value in enumerate(q):
        out.append(value + volumes[i] / v0 * (value + previous) / 2 - previous)
        previous = value
    return out


def fit_one_set(heats_ucal, volumes_ul, cell_um, syringe_um, temperature_c, exclude=(0,), fit_offset=True):
    """One Set of Sites fit (N, KD, dH and, with Fitted offset, a heat per µL injected); MicroCal model, user concentrations."""
    v0 = _p("itc.cell_volume_ul")
    conc = cumulative_concentrations(cell_um * 1e-6, syringe_um * 1e-6, volumes_ul, v0)
    keep = [i for i in range(len(heats_ucal)) if i not in exclude]
    y = [heats_ucal[i] for i in keep]

    def model(p):
        n, lk, dh, offset = p if fit_offset else (*p, 0.0)
        q = [one_set_q(m, x, n, 10 ** lk, dh, v0 * 1e-6) / (CAL * 1e-6) for m, x in conc]
        dq = delta_q(q, volumes_ul, v0)
        return [dq[i] + offset * volumes_ul[i] for i in keep]

    total = sum(y)
    dh0 = total / max(sum(volumes_ul[i] for i in keep) * syringe_um * 1e-6 * 1e-6 / CAL * 1e6, 1e-30) if total else -1.0
    best = None
    for lk in (4.0, 5.0, 6.0, 7.0, 8.0):
        for n in (0.5, 1.0):
            p0 = [n, lk, (heats_ucal[1] if len(heats_ucal) > 1 else total) / max(volumes_ul[1] * syringe_um * 1e-12 / (CAL * 1e-6), 1e-30)
                  if len(heats_ucal) > 1 else dh0] + ([0.0] if fit_offset else [])
            s = sum((a - b) ** 2 for a, b in zip(model(p0), y))
            if best is None or s < best[0]:
                best = (s, p0)
    k = 4 if fit_offset else 3
    p, ssr, cols = levenberg_marquardt(model, best[1], y, [0.01, 2.0, -1e7, -1e3][:k], [10.0, 12.0, 1e7, 1e3][:k], max_iter=120,
                                       max_step=[0.5, 0.5, max(abs(best[1][2]), 1e3), 0.1][:k], rel_step=1e-6)
    n, lk, dh, offset = p if fit_offset else (*p, 0.0)
    fit = model(p)
    kd = 10 ** -lk
    t_k = temperature_c + ZERO_C
    dg = R_GAS * t_k * log(kd)
    cov = _covariance(cols, ssr, len(y))
    se = [sqrt(max(cov[i][i], 0.0)) for i in range(k)] if cov else [None] * k
    return {"model": "One Set of Sites", "N": _round(n, 5), "KD_m": _round(kd, 5), "dH_kcal_mol": _round(dh / CAL / 1000, 5),
            "dG_kcal_mol": _round(dg / CAL / 1000, 5), "minus_TdS_kcal_mol": _round((dg - dh) / CAL / 1000, 5),
            "offset_ucal_per_ul": _round(offset, 5), "c_value": _round(n * cell_um * 1e-6 / kd, 5),
            "N_se": _round(se[0], 4) if se[0] is not None else None,
            "KD_se_m": _round(kd * log(10) * se[1], 4) if se[1] is not None else None,
            "chi2": _round(ssr / max(1, len(y) - k), 5), "fit_ucal": fit, "molar_ratio": [x / m for m, x in conc]}


class PeaqITCAutomated(OfficialOpsMixin, Device):
    asset = "malvern_peaqitc_automated"
    positions_spec = {f"plate{n}": ("deepwell_96",) for n in range(1, 5)}
    holding_c = None
    OFFICIAL = itc_spec()

    def _official_hidden(self):
        return {"residue_site_fraction": self._hidden_draw("residue_site_fraction", "itc.residue_site_fraction"),
                "equilibration_drift_ucal_s_h": self._hidden_draw("equilibration_drift", "itc.equilibration_drift_ucal_s_h"),
                "thermal_ripple_ucal_s": self._hidden_draw("thermal_ripple", "itc.thermal_ripple_ucal_s")}

    def _official_effectiveness(self, prep_state):
        return _v("itc.rinse_effectiveness") if prep_state["mode"] == "rinse" else 1.0

    def _official_run_context(self, ops, method):
        thermal_ok = (ops["flag"]["cell_equilibrated"]
                      and abs(ops["temp"]["cell"] - method["temperature"]) <= _v("itc.temperature_tolerance_c"))
        return {"thermal_ok": thermal_ok}

    def __init__(self, station, **options):
        super().__init__(station, **options)
        self._cell = None
        self._syringe = None
        self._run = None

    def conditions(self, position, carrier):
        if carrier is not None and self._run is not None and carrier.id in (self._run.get("cell_id"), self._run.get("syringe_id")):
            return sample_clock.Conditions(temperature_c=self._jobs[self._active]["method"]["temperature"])
        return sample_clock.Conditions(temperature_c=_p("itc.tray_temperature_c"))

    def _volumes(self, method):
        return [method["first_injection_volume"]] + [method["injection_volume"]] * (method["number_of_injections"] - 1)

    def start_experiments(self, arguments, method):
        ops = self._official_gate(method, "run_experiments") if self.official_ops else None
        volumes = self._volumes(method)
        if sum(volumes) > _p("itc.syringe_volume_ul") + 1e-9:
            raise ValidationError("number_of_injections", f"the injections add up to {sum(volumes):.2f} µL, above the 40 µL syringe",
                                  "lower the injection volume or the number of injections")
        rows = []
        planned = {}
        for row in arguments["rows"]:
            cell, cell_well = self.well_ref(row["cell_position"])
            syringe, syringe_well = self.well_ref(row["syringe_position"])
            self.reserve_draw(planned, cell, cell_well, _p("itc.cell_load_ul"))
            self.reserve_draw(planned, syringe, syringe_well, _p("itc.syringe_load_ul"))
            rows.append((row, cell, cell_well, syringe, syringe_well))
        auto = _p("itc.automation_s")
        experiment_s = auto + method["initial_delay"] + method["number_of_injections"] * method["injection_spacing"]
        job_id = self.begin("run_experiments", arguments, method, experiment_s * len(rows))
        self._run = {"experiments": []}
        if ops is not None:
            self._run["ops"] = ops
            self._ops["res"]["residue"] = 1.0  # the titration soils the cell for the next run
        t = self.station.time_s
        for number, entry in enumerate(rows, 1):
            load = t + auto / 2
            self._schedule(load, lambda n=number, e=entry: self._load(n, e))
            for i, volume in enumerate(volumes):
                self._schedule(load + method["initial_delay"] + i * method["injection_spacing"],
                               lambda i=i, v=volume: self._inject(i, v))
            end = load + method["initial_delay"] + method["number_of_injections"] * method["injection_spacing"]
            self._schedule(end, self._experiment_end)
            t = end + auto / 2
        self._schedule(t, self._finish_experiments)
        return job_id

    def _load(self, number, entry):
        row, cell, cell_well, syringe, syringe_well = entry
        cell_load, syringe_load = _p("itc.cell_load_ul"), _p("itc.syringe_load_ul")
        planned = {}
        self.reserve_draw(planned, cell, cell_well, cell_load)
        self.reserve_draw(planned, syringe, syringe_well, syringe_load)
        taken_cell = draw(cell, cell_well, cell_load)
        taken_syringe = draw(syringe, syringe_well, syringe_load)
        v0, vs = _p("itc.cell_volume_ul"), _p("itc.syringe_volume_ul")
        kept_cell, overflow = sample_state.split(taken_cell, 1.0 - v0 / cell_load)
        kept_syringe, spare = sample_state.split(taken_syringe, 1.0 - vs / syringe_load)
        add_to_ledger(self._ledger["waste"], overflow)
        add_to_ledger(self._ledger["waste"], spare)
        cell_carrier = Carrier(f"{self.asset}-cell-{self._active}-{number}", "instrument_cell",
                               {"A1": Well(v0, 0.0, components=kept_cell, temperature_c=_p("itc.tray_temperature_c"))})
        syringe_carrier = Carrier(f"{self.asset}-syringe-{self._active}-{number}", "instrument_cell",
                                  {"A1": Well(vs, 0.0, components=kept_syringe, temperature_c=_p("itc.tray_temperature_c"))})
        self._run.update(cell_id=cell_carrier.id, syringe_id=syringe_carrier.id)
        self.station.track_internal(cell_carrier, self)
        self.station.track_internal(syringe_carrier, self)
        self._cell, self._syringe = cell_carrier, syringe_carrier
        drift = self.draw_theta(f"{self._active}:exp{number}:drift_ucal_s_h", -_p("itc.drift_ucal_s_h"), _p("itc.drift_ucal_s_h"))
        self._run["experiments"].append({"experiment": number, "row": row, "start_s": self.station.time_s, "heats_j": [],
                                         "times": [], "drift": drift})

    def _inject(self, index, volume):
        experiment = self._run["experiments"][-1]
        method = self._jobs[self._active]["method"]
        temp = method["temperature"]
        cell = self.view(self._cell)["A1"]
        syringe = self.view(self._syringe)["A1"]
        v0 = cell.volume_ul
        protein = cell.components.get(PROTEIN)
        ligand_cell = cell.components.get(LIGAND)
        ligand_syr = syringe.components.get(LIGAND)
        constants = ligand_constants(ligand_syr or ligand_cell, temp)
        kd, dh = constants[2], constants[3]
        mt0 = active_sites_molar(protein, v0)
        xt0 = (ligand_cell.amount / v0 * 1e-3) if ligand_cell is not None else 0.0
        b0 = bound_complex(mt0, xt0, kd)
        # Inject: the syringe aliquot joins the cell, then the same volume overflows at the mixed composition.
        aliquot = draw(self._syringe, "A1", volume)
        mixed = self._cell.wells["A1"]
        mixed = replace(mixed, volume_ul=mixed.volume_ul + volume, components=sample_state.combine(mixed.components, aliquot))
        mt1 = active_sites_molar(mixed.components.get(PROTEIN), mixed.volume_ul)
        ops = self._run.get("ops")
        if ops is not None:
            free = 1.0 - ops["hidden"]["residue_site_fraction"] * ops["res"]["residue"]
            mt0, mt1 = mt0 * free, mt1 * free
            b0 = bound_complex(mt0, xt0, kd)
        x_item = mixed.components.get(LIGAND)
        xt1 = (x_item.amount / mixed.volume_ul * 1e-3) if x_item is not None else 0.0
        b1 = bound_complex(mt1, xt1, kd)
        formed_mol = b1 * mixed.volume_ul * 1e-6 - b0 * v0 * 1e-6
        injected_nmol = aliquot[LIGAND].amount if LIGAND in aliquot else 0.0
        dilution = (ligand_syr.properties["dilution_dh_kj_mol"] * 1000.0 if ligand_syr is not None else 0.0) * injected_nmol * 1e-9
        heat = dh * formed_mol + dilution
        self._cell.wells["A1"] = mixed
        add_to_ledger(self._ledger["waste"], draw(self._cell, "A1", volume))
        experiment["heats_j"].append(heat)
        experiment["times"].append(self.station.time_s - experiment["start_s"])

    def _experiment_end(self):
        experiment = self._run["experiments"][-1]
        for carrier in (self._cell, self._syringe):
            well = carrier.wells["A1"]
            add_to_ledger(self._ledger["waste"], well.components)
            carrier.wells["A1"] = replace(well, volume_ul=0.0, components=sample_state.EMPTY)
            self.station.untrack_internal(carrier)
        self._cell = self._syringe = None
        experiment["end_s"] = self.station.time_s - experiment["start_s"]

    def _trace(self, experiment, method):
        tau = {"High": _p("itc.response_high_s"), "Low": _p("itc.response_low_s"), "None": _p("itc.response_none_s")}[method["feedback"]]
        if method["stir_speed"] > 0:
            tau += 2.5 * 750.0 / method["stir_speed"]
        else:
            tau += 120.0
        duration = method["injection_duration"]
        dt = _p("itc.record_dt_s")
        times = [k * dt for k in range(int(experiment["end_s"] / dt) + 1)]
        dp = []
        clipped = False
        ops = self._run.get("ops")
        thermal = ops is not None and not ops["thermal_ok"]
        for t in times:
            value = method["reference_power"] + experiment["drift"] * t / 3600.0
            if thermal:
                hidden = ops["hidden"]
                value += (hidden["equilibration_drift_ucal_s_h"] * t / 3600.0
                          + hidden["thermal_ripple_ucal_s"] * sin(2.0 * pi * t / 240.0) - 2.0 * exp(-t / 600.0))
            for t_inj, heat in zip(experiment["times"], experiment["heats_j"]):
                s = t - t_inj
                if s <= 0:
                    continue
                if s <= duration:
                    shape = (1.0 - exp(-s / tau)) / duration
                else:
                    shape = (exp(-(s - duration) / tau) - exp(-s / tau)) / duration
                value += heat / (CAL * 1e-6) * shape
            value += self._rng.gauss(0.0, _p("itc.noise_ucal_s"))
            if value < 0.0:
                value, clipped = 0.0, True
            dp.append(value)
        return times, dp, clipped

    @staticmethod
    def integrate(times, dp, injection_times):
        """Linear baseline between the 10 s means before each injection and before the next."""
        window = _p("itc.baseline_window_s")
        dt = times[1] - times[0] if len(times) > 1 else 1.0
        heats = []
        ends = injection_times[1:] + [times[-1] + dt]
        for start, end in zip(injection_times, ends):
            pre = [v for t, v in zip(times, dp) if start - window <= t < start]
            post = [v for t, v in zip(times, dp) if end - window <= t < end]
            span = [(t, v) for t, v in zip(times, dp) if start <= t < end]
            if not pre or not post or not span:
                heats.append(0.0)
                continue
            b0, b1 = sum(pre) / len(pre), sum(post) / len(post)
            heats.append(sum(v - (b0 + (b1 - b0) * (t - start) / max(end - start, 1e-9)) for t, v in span) * dt)
        return heats

    def _finish_experiments(self):
        method = self._jobs[self._active]["method"]
        volumes = self._volumes(method)
        experiments = []
        for experiment in self._run["experiments"]:
            row = experiment["row"]
            times, dp, clipped = self._trace(experiment, method)
            heats = self.integrate(times, dp, experiment["times"])
            fit = None
            if len(heats) >= 4:
                fit = fit_one_set(heats, volumes, row["cell_concentration"], row["syringe_concentration"], method["temperature"],
                                  fit_offset=method["control_subtraction"] == "Fitted offset")
            isotherm = []
            for i, (volume, heat) in enumerate(zip(volumes, heats)):
                injected_mol = volume * 1e-6 * row["syringe_concentration"] * 1e-6
                isotherm.append({"injection": i + 1, "volume_ul": volume, "heat_ucal": _round(heat, 6),
                                 "dh_kcal_mol_injectant": _round(heat * CAL * 1e-6 / injected_mol / CAL / 1000, 6) if injected_mol else None,
                                 "molar_ratio": _round(fit["molar_ratio"][i], 6) if fit else None,
                                 "fit_kcal_mol_injectant": _round(fit["fit_ucal"][i - 1] * CAL * 1e-6 / injected_mol / CAL / 1000, 6)
                                 if fit and i >= 1 and injected_mol else None, "excluded": i == 0})
            second = abs(heats[1]) if len(heats) > 1 else 0.0
            if clipped:
                bin_name = "Poor quality data - Check data"
            elif max((abs(h) for h in heats[1:]), default=0.0) < _p("itc.second_injection_min_ucal"):
                bin_name = "Good quality data - No binding"
            elif second < _p("itc.second_injection_min_ucal"):
                bin_name = "Poor quality data - Check data"
            else:
                bin_name = "Good quality data - Binding"
            result = None
            if fit:
                result = {key: fit[key] for key in ("model", "N", "KD_m", "dH_kcal_mol", "dG_kcal_mol", "minus_TdS_kcal_mol",
                                                    "offset_ucal_per_ul", "c_value", "N_se", "KD_se_m", "chi2")}
                result["control_subtraction"] = method["control_subtraction"]
            experiments.append({"experiment": experiment["experiment"], "cell_position": row["cell_position"],
                                "syringe_position": row["syringe_position"], "sample_name": row.get("sample_name", ""),
                                "cell_concentration_um": row["cell_concentration"], "syringe_concentration_um": row["syringe_concentration"],
                                "time_s": _series(times), "dp_ucal_s": _series(dp), "injection_times_s": _series(experiment["times"]),
                                "isotherm": isotherm, "fit": result, "bin": bin_name, "dp_clipped": clipped})
            self._truth[self._active].setdefault("experiments", []).append({"heats_j": experiment["heats_j"]})
        self._run = None
        self.finish({"experiments": experiments})

    def on_cancel(self):
        for carrier in (self._cell, self._syringe):
            if carrier is not None:
                well = carrier.wells["A1"]
                add_to_ledger(self._ledger["waste"], well.components)
                carrier.wells["A1"] = replace(well, volume_ul=0.0, components=sample_state.EMPTY)
                self.station.untrack_internal(carrier)
        self._cell = self._syringe = None
        self._run = None
