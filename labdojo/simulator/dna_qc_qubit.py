"""Qubit Flex 设备模型。"""

from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import dataclass
from math import exp, fsum, isfinite
from sys import modules

from labdojo.simulator import dna_qc_common
from labdojo.simulator import dna_samples as dna, sample_state
from labdojo.simulator.device_commands import ValidationError
from labdojo.simulator.dna_chain_devices import catalog_entry
from labdojo.simulator.dna_qc_common import (
    CommandRejected, _DNA_COMPONENTS, _FACADE_MODULE, _ROWS, _legacy_module, _number,
)
from labdojo.simulator.plate_devices import PlateDevice


def _bindings():
    """在调用时读取旧入口的绑定，支持门面上的临时替换。"""
    return modules.get(_FACADE_MODULE) or modules[__name__]


_QUBIT_DNA_HS = "1X dsDNA HS"
_QUBIT_RNA_HS = "RNA HS"
_QUBIT_FORMAT = "qubit_flex_strip_8"
_QUBIT_ASSAYS = {_QUBIT_DNA_HS: dna.QUBIT_DSDNA_DYE, _QUBIT_RNA_HS: dna.QUBIT_RNA_DYE}
QUBIT_ASSAYS = tuple(_QUBIT_ASSAYS)
_QUBIT_RESPONSE_GROUPS = (
    _DNA_COMPONENTS, (dna.FRAGMENTS,), dna.RNAS, dna.PRIMERS, (dna.DNTP, dna.NTP),
)

_QUBIT_READS = (sample_state.LIQUID, dna.BUFFER_SALT, *tuple(_QUBIT_ASSAYS.values()),
                *(name for group in _QUBIT_RESPONSE_GROUPS for name in group))
_QUBIT_STATES = dict.fromkeys(("open_lid", "close_lid", "load_plate", "unload_plate", "set",
                              "read_standards", "read_samples", "mark_mixed"), ("idle",)) | {
    "job_result": ("idle", "reading"),
}


def _refresh_parameter_exports():
    global PARAMETERS, _QUBIT_TUBES, QUBIT_SAMPLE_VOLUME_UL
    PARAMETERS = dna_qc_common.PARAMETERS
    _QUBIT_TUBES = tuple(f"{row}1" for row in _ROWS[:PARAMETERS["qubit.capacity"]["value"]])
    QUBIT_SAMPLE_VOLUME_UL = tuple(PARAMETERS["qubit.sample_ul"]["value"])


_refresh_parameter_exports()


@_legacy_module
def _qubit_value(name):
    parameters = getattr(modules.get(_FACADE_MODULE), "PARAMETERS", PARAMETERS)
    return parameters[f"qubit.{name}"]["value"]


@_legacy_module
def _qubit_tubes(tubes):
    qc = _bindings()
    if (not isinstance(tubes, (tuple, list)) or not tubes
            or any(not isinstance(name, str) or name not in qc._QUBIT_TUBES for name in tubes)):
        raise qc.ValidationError("tubes", "Invalid tube selection", "Supply a nonempty list of tube names A1 through H1")
    if len(set(tubes)) != len(tubes):
        raise qc.ValidationError("tubes", "Repeated tube", "Use each tube position once")
    return tuple(tubes)


qubit_tubes = _qubit_tubes


@_legacy_module
def _qubit_response(view, weights):
    qc = _bindings()
    masses = []
    for group, coefficient in zip(qc._QUBIT_RESPONSE_GROUPS, weights, strict=True):
        for name in group:
            mass = view.amount(name)
            if name in qc.dna.PRIMERS:
                mass *= view.property(name, "length_nt") * qc.dna.SSDNA_NT_G_MOL / 1000
            masses.append(coefficient * mass)
    return qc.fsum(masses)


@_legacy_module
def _qubit_curve(concentration):
    qc = _bindings()
    return concentration / (1 + concentration / qc._qubit_value("curvature_ng_ml"))


@_legacy_module
def _qubit_approach(age_s, rate_per_s):
    qc = _bindings()
    return 1 - qc.exp(-rate_per_s * age_s)


@_legacy_module
@dataclass(frozen=True)
class _QubitCalibration:
    time_s: float
    blank_rfu: float
    gain: float

    def concentration(self, rfu, limits):
        qc = _bindings()
        response = (rfu - self.blank_rfu) / self.gain
        low, high = map(qc._qubit_curve, limits)
        tolerance = qc._qubit_value("range_relative_tol")
        if response < low * (1 - tolerance):
            return None, "too_low"
        if response > high * (1 + tolerance):
            return None, "too_high"
        response = min(high, max(low, response))
        return response / (1 - response / qc._qubit_value("curvature_ng_ml")), "ok"


@_legacy_module
class QubitFlex(PlateDevice):
    """单管条荧光读数。取作业开始时的样品快照，在截止时发布结果。"""

    key = "qubit_flex"
    port = "strip_seat"
    access = "lid"

    def __init__(self, asset=key, instance=None, *, seed=0, clock=None, binding_k_per_s=None,
                 standard_factor=None, working_solution_factor=None, salt_quench_per_m=None,
                 warm_drift_fraction=None, noise_cv=None, official_ops=False,
                 defer_sample_prechecks=None):
        qc = _bindings()
        if isinstance(asset, qc.Mapping):
            entry = dict(asset)
        elif asset == self.key:
            entry = qc.catalog_entry(self.key)
        else:
            raise qc.ValidationError("asset", "Unknown fluorometer asset", "Use qubit_flex")
        runtime = entry | {
            "initial_state": "idle",
            "commands": {name: {"states": states} for name, states in qc._QUBIT_STATES.items()},
            "ports": {self.port: {"accepts": [qc._QUBIT_FORMAT], "capacity": 1}},
        }
        super().__init__(runtime, instance, seed=seed, official_ops=official_ops)
        self.clock = clock
        self._time_s = clock.time_s if clock is not None else self._time_s
        overrides = {
            "binding_k_per_s": binding_k_per_s, "standard_factor": standard_factor,
            "working_solution_factor": working_solution_factor, "salt_quench_per_m": salt_quench_per_m,
            "warm_drift_fraction": warm_drift_fraction, "noise_cv": noise_cv,
        }
        self._optics = {assay: {name: self._configured(name, value) for name, value in overrides.items()}
                        for assay in qc._QUBIT_ASSAYS}
        self._assay = None
        self._calibrations = {}
        self._mixed_at = {}
        self._seated_s = None
        self._acquisition = None
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            self._ops = _ops.qubit_init_state(seed, self.id)
        if self.official_ops or defer_sample_prechecks is not None:
            self._defer_sample_prechecks = (
                bool(self.official_ops) if defer_sample_prechecks is None else bool(defer_sample_prechecks)
            )

    def _check_parameters(self):
        qc = _bindings()
        if self.parameters:
            raise qc.ValidationError("parameters", "Unknown fluorometer parameter", "Set the assay with the set command")

    def _configured(self, name, value):
        qc = _bindings()
        if value is None:
            nominal = qc._qubit_value(name)
            return self._rng.choice(nominal) if isinstance(nominal, tuple) else nominal
        if (not qc._number(value) or value < 0
                or (name in ("binding_k_per_s", "standard_factor", "working_solution_factor") and value == 0)
                or (name == "warm_drift_fraction" and value >= 1)):
            raise qc.ValidationError("configuration", "Invalid fluorometer configuration", "Use supported finite values")
        return value

    def _extra_view(self):
        qc = _bindings()
        view = {"assay": self._assay, "calibrations": {
            assay: {"calibrated": assay in self._calibrations,
                    "calibrated_s": self._calibrations[assay].time_s if assay in self._calibrations else None}
            for assay in qc._QUBIT_ASSAYS
        }}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            view["official_ops"] = _ops.qubit_public_state(self._ops)
        return view

    def truth(self):
        qc = _bindings()
        out = super().truth() | {"optics": qc.deepcopy(self._optics)}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.qubit_hidden_state(self._ops)
        return out

    def _require_state(self, command):
        qc = _bindings()
        if self._state not in self._commands[command]["states"]:
            raise qc.CommandRejected(f"{command} is unavailable while the fluorometer is reading",
                                     "Wait for the active acquisition")

    def _require_access(self, is_open):
        qc = _bindings()
        if self._access_open != is_open:
            state = "open" if is_open else "closed"
            raise qc.CommandRejected(f"The sample lid must be {state}", f"Leave the sample lid {state}")

    def _check_time(self, now_s):
        qc = _bindings()
        current = max(self._time_s, self.clock.time_s) if self.clock is not None else self._time_s
        if now_s is None:
            return current
        if not qc._number(now_s) or now_s < current:
            raise qc.ValidationError("now_s", "Invalid simulation time", "Use a finite time at or after the current clock")
        return float(now_s)

    @classmethod
    def _check_plate(cls, plate):
        qc = _bindings()
        try:
            if (plate.format != qc._QUBIT_FORMAT or set(plate.wells) != set(qc._QUBIT_TUBES)
                    or not isinstance(plate.id, str) or not plate.id):
                raise ValueError
            super()._check_plate(plate)
        except (AttributeError, TypeError, ValueError, OverflowError):
            raise qc.ValidationError("plate", "Invalid Qubit tube strip",
                                     "Use qubit_flex_strip_8 with exactly tube positions A1 through H1") from None

    def load_plate(self, plate):
        qc = _bindings()
        if self._plate is not None:
            raise qc.CommandRejected("The strip seat is occupied", "Unload the seated strip first")
        super().load_plate(plate)
        self._seated_s = self._time_s = self._check_time(None)
        for tube in qc._QUBIT_TUBES:
            self._mixed_at.setdefault((plate.id, tube), self._seated_s)
        if self.official_ops:
            self._ops["strip_incubated"] = False
            self._ops["incubated_s"] = 0.0
        return self.inspect()

    def unload_plate(self):
        qc = _bindings()
        self._require_state("unload_plate")
        self._require_access(True)
        if self._plate is None:
            raise qc.CommandRejected("No tube strip is seated", "Load a tube strip")
        plate = super().unload_plate()
        self._seated_s = None
        if self.official_ops:
            self._ops["strip_incubated"] = False
            self._ops["incubated_s"] = 0.0
        return plate

    def open_lid(self):
        return self._set_access("open_lid", True)

    def close_lid(self):
        return self._set_access("close_lid", False)

    def set(self, *, assay):
        qc = _bindings()
        if not isinstance(assay, str) or assay not in qc._QUBIT_ASSAYS:
            raise qc.ValidationError("assay", "Unknown Qubit assay", "Use 1X dsDNA HS or RNA HS")
        self._require_state("set")
        self._assay = assay
        return self.inspect()

    def mark_mixed(self, plate, tubes, *, now_s=None):
        """宿主记录已发生的混匀。可在台面登记，首次落位为未登记管位的默认起点。"""
        qc = _bindings()
        names = qc._qubit_tubes(tubes)
        self._check_plate(plate)
        self._require_state("mark_mixed")
        now_s = self._check_time(now_s)
        self.advance_to(now_s)
        self._mixed_at.update({(plate.id, tube): now_s for tube in names})

    def read_standards(self, *, now_s=None):
        qc = _bindings()
        return self._start_read("read_standards", qc._QUBIT_TUBES[:2], now_s, {})

    def read_samples(self, *, tubes, sample_volume_ul, now_s=None):
        qc = _bindings()
        names = qc._qubit_tubes(tubes)
        low, high = qc._qubit_value("sample_ul")
        if not qc._number(sample_volume_ul) or not low <= sample_volume_ul <= high:
            raise qc.ValidationError("sample_volume_ul", "Invalid sample volume", "Use 1 to 20 µL")
        return self._start_read("read_samples", names, now_s, {"sample_volume_ul": float(sample_volume_ul)})

    def verify_optics(self, *, duration_s=30.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.qubit_start_verify_optics(self, duration_s=duration_s, now_s=now_s)

    def incubate_strip(self, *, duration_s=120.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.qubit_start_incubate_strip(self, duration_s=duration_s, now_s=now_s)

    def standby(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.qubit_standby(self, now_s=now_s)

    def cancel(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.qubit_cancel(self, now_s=now_s)

    def _start_read(self, command, tubes, now_s, parameters):
        qc = _bindings()
        duration = qc._qubit_value("acquisition_s")
        now_s = self._check_time(now_s)
        if not qc.isfinite(now_s + duration) or now_s + duration <= now_s:
            raise qc.ValidationError("now_s", "Invalid acquisition finish time", "Use a time with a representable duration")
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.qubit_require_ready(self, allow_standby=False, need_strip=True)
        self._require_state(command)
        self._require_access(False)
        if self._plate is None:
            raise qc.CommandRejected("No tube strip is seated", "Load a tube strip")
        if self._assay is None:
            raise qc.CommandRejected("No assay is selected", "Select an assay")
        if command == "read_samples" and self._assay not in self._calibrations:
            raise qc.CommandRejected("The selected assay is not calibrated", "Read its standards first")

        wells = self._read_wells(tubes, now_s)
        defer = getattr(self, "_defer_sample_prechecks", False)
        acquisition = {}
        for tube in tubes:
            well = wells.get(tube)
            if not defer and (well is None or well.volume_ul - well.droplet_ul <= qc._qubit_value("liquid_floor_ul")):
                raise qc.CommandRejected(f"Tube {tube} has insufficient liquid", "Select a prepared tube")
            acquisition[tube] = well

        job_id = self._start_job(command, now_s, duration, parameters | {"assay": self._assay, "tubes": list(tubes)})
        self._acquisition = acquisition
        self._state = "reading"
        return job_id

    def _read_wells(self, tubes, now_s):
        qc = _bindings()
        clock, plate = self.clock, self._plate
        if clock is None or plate.id not in clock.tracked():
            return plate.wells
        # 在只读副本上沿同一固定网格结算，以免干管拒单推进正式时钟。
        tracked = clock._plates[plate.id]
        preview = qc.copy(clock)
        preview._plates = {plate.id: qc.deepcopy(tracked, {id(tracked.conditions): tracked.conditions})}
        preview._scatter = dict(clock._scatter)
        preview.advance_to(now_s)
        return preview.settle_wells(preview._plates[plate.id].plate, tubes)

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        super().advance_to(now_s)
        if self.clock is not None and self.clock.time_s < now_s:
            self.clock.advance_to(now_s)
        return self.inspect()

    def _finish(self, job, end_s, *, error=None, status=None):
        super()._finish(job, end_s, error=error, status=status)
        if job["command"] == "read_standards" and not job["result"]["calibrated"]:
            job.update(status="failed", error="calibration_failed")
        getattr(self, "_clock_marks", {}).pop(job["job_id"], None)
        self._acquisition = None

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("verify_optics", "incubate_strip"):
            from labdojo.simulator import dna_qc_official_ops as _ops
            return _ops.qubit_effect_official(self, job, elapsed_s, error)
        qc = _bindings()
        assay = job["parameters"]["assay"]
        optics = self._optics[assay]
        step = qc._qubit_value("grid_s")
        grid_s = (job["started_s"] // step) * step
        warm_age_s = max(0.0, grid_s - self._seated_s)
        warm_gain = 1 - optics["warm_drift_fraction"] * qc._qubit_approach(warm_age_s, 1 / qc._qubit_value("warm_tau_s"))
        standard = job["command"] == "read_standards"
        observation = qc.sample_state.Observation("qubit_fluorescence", self._observe, qc._QUBIT_READS)
        rows, diagnostics = {}, {}
        rfu_scale = 1.0
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            rfu_scale = _ops.qubit_sample_rfu_scale(self, is_standard=standard)
        for tube, well in self._acquisition.items():
            mixed_s = self._mixed_at.get((self._plate.id, tube), self._seated_s)
            if well is None or well.volume_ul - well.droplet_ul <= qc._qubit_value("liquid_floor_ul"):
                noise = self._rng.gauss(0, optics["noise_cv"])
                rfu = max(0.0, qc._qubit_value("dark_rfu") * (1 + noise))
                hidden = {"binding": 0.0, "warm_gain": warm_gain * rfu_scale, "salt_quench": 1.0,
                          "equivalent_ng": 0.0, "noise": noise, "dry_tube": True}
            else:
                binding = qc._qubit_approach(max(0.0, grid_s - mixed_s), optics["binding_k_per_s"])
                bias = optics["standard_factor"] if standard and tube == qc._QUBIT_TUBES[1] else 1.0
                rfu, hidden = observation.observe(well, assay=assay, optics=optics, binding=binding,
                                                  warm_gain=warm_gain * rfu_scale, standard_factor=bias)
            rows[tube] = {"rfu": rfu}
            diagnostics[tube] = hidden
            if not standard:
                rows[tube].update(self._concentrations(assay, rfu, job["parameters"]["sample_volume_ul"]))
        result = {"assay": assay, "tubes": rows}
        if standard:
            result["calibrated"] = self._calibrate(assay, rows, job["expected_finish_s"])
        return result, {"optical_inputs": diagnostics}

    def _observe(self, view, *, assay, optics, binding, warm_gain, standard_factor):
        qc = _bindings()
        index = 0 if assay == qc._QUBIT_DNA_HS else 1
        equivalent_ng = qc._qubit_response(view, qc._qubit_value("response")[index])
        concentration = 1000 * (equivalent_ng / view.volume_ul) * standard_factor
        salt_m = view.amount(qc.dna.BUFFER_SALT) / view.volume_ul  # µmol/µL = mol/L
        quench = 1 / (1 + optics["salt_quench_per_m"] * salt_m)
        dye = view.amount(qc._QUBIT_ASSAYS[assay]) > 0
        signal = (qc._qubit_value("gain") * qc._qubit_curve(concentration) * optics["working_solution_factor"]
                  * binding * warm_gain * quench) if dye else 0.0
        noise = self._rng.gauss(0, optics["noise_cv"])
        rfu = max(0.0, (qc._qubit_value("dark_rfu") + signal) * (1 + noise))
        return rfu, {"binding": binding, "warm_gain": warm_gain, "salt_quench": quench,
                     "equivalent_ng": equivalent_ng, "noise": noise}

    def _calibrate(self, assay, rows, time_s):
        qc = _bindings()
        low, high = (1000 * value * qc._qubit_value("std_ul") / qc._qubit_value("ws_total_ul")
                     for value in qc._qubit_value("standard_ng_ul"))
        blank, upper = (rows[tube]["rfu"] for tube in qc._QUBIT_TUBES[:2])
        gain = (upper - blank) / (qc._qubit_curve(high) - qc._qubit_curve(low))
        if gain < qc._qubit_value("gain") * qc._qubit_value("calibration_min_span"):
            return False
        self._calibrations[assay] = qc._QubitCalibration(time_s, blank - gain * qc._qubit_curve(low), gain)
        return True

    def _concentrations(self, assay, rfu, sample_ul):
        # 光学采集使用实际液量，公开量程和原样浓度只使用标称体系体积。
        qc = _bindings()
        nominal_ul = qc._qubit_value("ws_total_ul")
        mass_range = qc._qubit_value("range_dna" if assay == qc._QUBIT_DNA_HS else "range_rna")
        limits = tuple(1000 * mass / nominal_ul for mass in mass_range)
        concentration, flag = self._calibrations[assay].concentration(rfu, limits)
        return {"tube_conc_ng_ml": concentration,
                "sample_conc_ng_ul": None if concentration is None else concentration * nominal_ul / (1000 * sample_ul),
                "range_flag": flag}
