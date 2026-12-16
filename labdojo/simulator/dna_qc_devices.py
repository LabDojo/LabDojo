"""Agilent 5400 的内部设备模型，读数只使用已声明的长度与质量。"""

from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import dataclass, replace
from math import erfc, exp, fsum, isfinite, log, pi, sqrt
from random import Random
import re
from sys import float_info
from types import MappingProxyType

from labdojo.simulator import dna_qc_common as _common
from labdojo.simulator import dna_qc_qubit as _qubit
from labdojo.simulator import dna_samples as dna, sample_state
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError
from labdojo.simulator.dna_chain_devices import catalog_entry
from labdojo.simulator.dna_process import MASS_NG_PER_PMOL_BP
from labdojo.simulator.dna_qc_common import (
    CommandRejected, _ARRAY, _DESIGN, _DNA, _DNA_COMPONENTS, _MANUAL, _PROSIZE,
    _QUBIT_DNA_GUIDE, _QUBIT_GUIDE, _QUBIT_RNA_GUIDE, _RNA, _RNA_LADDER, _RNA_NEW, _ROWS,
    _number, _parameter,
)
from labdojo.simulator.dna_qc_qubit import (
    QUBIT_ASSAYS, QubitFlex, _QUBIT_ASSAYS, _QUBIT_DNA_HS, _QUBIT_FORMAT,
    _QUBIT_READS, _QUBIT_RESPONSE_GROUPS, _QUBIT_RNA_HS, _QUBIT_STATES,
    _QubitCalibration, _qubit_approach, _qubit_curve, _qubit_response, _qubit_tubes, _qubit_value,
    qubit_tubes,
)
from labdojo.simulator.plate_devices import PlateDevice
from labdojo.simulator.rna_workflow import NT_MASS


# reload 保留旧命名空间。首次导入则沿用共享模块已经生效的参数。
if "PARAMETERS" in globals():
    _common._reset_parameters()
_qubit._refresh_parameter_exports()
PARAMETERS = _common.PARAMETERS
_QUBIT_TUBES = _qubit._QUBIT_TUBES
QUBIT_SAMPLE_VOLUME_UL = _qubit.QUBIT_SAMPLE_VOLUME_UL
del _common, _qubit


ASSET = "agilent_5400"
DNA_METHOD = "DNF-477-33 HS Small Fragment"
RNA_METHOD = "DNF-471-33 RNA"


def _value(name):
    return PARAMETERS[f"fa.{name}"]["value"]


@dataclass(frozen=True, slots=True)
class FragmentMethodSpec:
    gel: str
    unit: str
    duration: int
    limits: tuple[int, int]


@dataclass(frozen=True)
class _Method:
    gel: str
    unit: str
    duration: int
    limits: tuple
    ladder_sizes: tuple
    marker_sizes: tuple
    lod: float
    response: float


_METHODS = {
    DNA_METHOD: _Method("DNF-477", "bp", _value("run_s")[0], _value("range_dna"),
                        _value("ladder_dna_bp"), _value("marker_dna_bp"), _value("dna_lod_ng_ul"),
                        _value("response_rfu_per_ng_ul")[0]),
    RNA_METHOD: _Method("DNF-471", "nt", _value("run_s")[1], _value("range_rna"),
                        _value("ladder_rna_nt"), _value("marker_rna_nt"), _value("rna_lod_ng_ul"),
                        _value("response_rfu_per_ng_ul")[1]),
}
_GELS = frozenset(method.gel for method in _METHODS.values())
METHOD_SPECS = MappingProxyType({
    name: FragmentMethodSpec(method.gel, method.unit, method.duration, method.limits)
    for name, method in _METHODS.items()
})
GELS = _GELS
_CHANNELS = tuple(f"{row}{col}" for row in _ROWS for col in range(1, _value("capacity") // len(_ROWS) + 1))
_READY = ("idle",)
_STATES = dict.fromkeys(("open_drawer", "close_drawer", "load_plate", "unload_plate",
                        "install_gel", "condition", "run"), _READY) | {
    "recover": ("faulted",), "job_result": ("idle", "running", "faulted"),
}


def _well(name, parameter):
    if not isinstance(name, str) or name not in _CHANNELS:
        raise ValidationError(parameter, "Invalid plate well", "Use a well from A1 through H12")
    return name


def _regions(smear):
    if smear is None:
        return None
    if isinstance(smear, str):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", smear)
        smear = tuple(map(float, match.groups())) if match else ()
    if isinstance(smear, (tuple, list)) and len(smear) == 2 and all(_number(value) for value in smear):
        smear = (smear,)
    if not isinstance(smear, (tuple, list)) or not smear:
        raise ValidationError("smear", "Invalid smear regions", "Supply one or more increasing positive size pairs")
    regions = []
    for pair in smear:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(_number(value) for value in pair) or not 0 < pair[0] < pair[1]):
            raise ValidationError("smear", "Invalid smear interval", "Use finite bounds with 0 < lower < upper")
        regions.append(tuple(pair))
    if len(set(regions)) != len(regions):
        raise ValidationError("smear", "Duplicate smear interval", "Use each interval once")
    return tuple(regions)


regions = _regions


def _rounded(value):
    return round(value, _value("digits"))


def _calibration(method, offset, stretch, noise_sd, rng):
    """拟合梯标的模拟迁移坐标，返回校正函数和可观测残差。"""
    expected = [log(size) for size in method.ladder_sizes]
    observed = [offset + stretch * size + rng.gauss(0, noise_sd) for size in expected]
    xmean, ymean = fsum(expected) / len(expected), fsum(observed) / len(observed)
    slope = fsum((x - xmean) * (y - ymean) for x, y in zip(expected, observed, strict=True)) / fsum(
        (x - xmean) ** 2 for x in expected)
    intercept = ymean - slope * xmean

    def calibrated(migration):
        return _rounded(exp((migration - intercept) / slope))

    residuals = [_rounded(calibrated(y) - size) for y, size in zip(observed, method.ladder_sizes, strict=True)]
    return calibrated, {
        "reference_sizes": list(method.ladder_sizes), "residuals": residuals,
        "residual_rms": _rounded(sqrt(fsum(r * r for r in residuals) / len(residuals))),
    }


def _fragments(aliquot, method):
    rna = method.unit == "nt"
    for name in _DNA_COMPONENTS + (dna.PRIMER_F, dna.PRIMER_R, dna.FRAGMENTS):
        item = aliquot.get(name)
        if item is None or item.amount <= 0:
            continue
        primer = name in (dna.PRIMER_F, dna.PRIMER_R)
        mass_per_base = dna.SSDNA_NT_G_MOL if primer else MASS_NG_PER_PMOL_BP * 1000
        response = _value("dna_in_rna_method_factor") if rna else 1.0
        if name == dna.FRAGMENTS:
            yield from _bins(item, mass_per_base, response)
        else:
            size = item.properties["length_nt" if primer else "length_bp"]
            mass = item.amount * size * mass_per_base / 1000 if primer else item.amount
            # 设计 §3.5 将 RNA 方法中的质粒归为高端越界。
            yield size, mass * response, mass_per_base, rna and name == dna.TEMPLATE
    if rna:
        for name in (dna.RNA_FULL, dna.RNA_ABORTIVE, dna.RNA_SHORT):
            item = aliquot.get(name)
            if item is None or item.amount <= 0:
                continue
            if name == dna.RNA_SHORT:
                yield from _bins(item, NT_MASS, 1.0)
            else:
                yield item.properties["length_nt"], item.amount, NT_MASS, False


def _bins(item, mass_per_base, response):
    for name in dna.BINS:
        share = item.properties[name]
        if share > 0:
            low, high = dna.bin_edges(name)
            yield sqrt(low * high), item.amount * share * response, mass_per_base, False


def _trace_width(method, size):
    if method.unit == "nt":
        return _value("rna_trace_width")
    narrow, wide = _value("dna_trace_width")
    return narrow if size <= _value("dna_width_boundary_bp") else wide


def _marker_area(height, width, limit):
    area = width * sqrt(2 * pi) * height
    if height > limit:
        shoulder = sqrt(2 * (log(height) - log(limit)))
        area = 2 * width * shoulder * limit + area * erfc(shoulder / sqrt(2))
    return _rounded(area)


def _trace(method, signals, limit):
    lo, hi = map(log, method.marker_sizes)
    count = _value("trace_points")
    kernels = [(log(size), height, _trace_width(method, size)) for size, height in signals]
    grid = {lo + (hi - lo) * i / (count - 1) for i in range(count)}
    grid.update(x for x, _, _ in kernels)

    combined = {}
    saturated = False
    for x in sorted(grid):
        signal = fsum(height * exp(-0.5 * ((x - center) / width) ** 2) for center, height, width in kernels)
        saturated |= signal >= limit
        size = _rounded(exp(x))
        combined[size] = max(combined.get(size, 0), _rounded(min(limit, signal)))
    return {"size": list(combined), "rfu": list(combined.values())}, saturated


def _smears(peaks, regions):
    total = fsum(peak["conc_ng_ul"] for peak in peaks)
    results = []
    for low, high in regions:
        concentration = fsum(peak["conc_ng_ul"] for peak in peaks if low <= peak["size"] <= high)
        results.append({"region": [low, high], "percent": _rounded(100 * concentration / total) if total else 0.0,
                        "conc_ng_ul": _rounded(concentration)})
    return results


class FragmentAnalyzer(PlateDevice):
    """单样品抽屉与并行阵列，运行时目录由本类补齐。"""

    key = ASSET
    port = "sample_drawer"
    access = "tray"
    faults = ("capillary_clog", "injection_failed")

    def __init__(self, asset=ASSET, instance=None, *, seed=0, faults=None, clock=None,
                 capillary_efficiency=None, size_offset=None, size_stretch=None, detector_gain=None,
                 calibration_noise_log_sd=None, signal_noise_cv=None, official_ops=False,
                 defer_sample_prechecks=None):
        if isinstance(asset, Mapping):
            entry = dict(asset)
        elif asset == ASSET:
            entry = catalog_entry(ASSET)
        else:
            raise ValidationError("asset", "Unknown fragment analyzer asset", "Use agilent_5400")
        runtime = entry | {
            "initial_state": "idle",
            "commands": {name: {"states": states} for name, states in _STATES.items()},
            "ports": {self.port: {"accepts": ["microplate_96"], "capacity": 1}},
        }
        super().__init__(runtime, instance, seed=seed, official_ops=official_ops)
        self.clock = clock
        self._time_s = clock.time_s if clock is not None else self._time_s
        self._gel = None
        self._gel_installed_s = None
        self._gel_remaining = 0
        self._conditioned = False
        self._run_count = 0
        self._run_faults = {}
        self._aliquots = {}
        self._seed = seed
        self._array_injections = self.parameters.get("array_injections", 0)
        self._array_max = self.parameters.get("array_injections_max", _value("array_injections_max"))
        self._buffer_remaining = self.parameters.get("buffer_runs", _value("buffer_runs"))
        self._marker_remaining = self.parameters.get("marker_plate_runs", _value("marker_plate_runs"))
        self._gel_capacity = self.parameters.get("gel_runs", _value("gel_runs"))
        counts = (self._array_injections, self._array_max, self._buffer_remaining, self._marker_remaining,
                  self._gel_capacity)
        if any(type(value) is not int or value < 0 for value in counts) or self._array_injections > self._array_max:
            raise ValidationError("parameters", "Invalid consumable counts", "Use nonnegative integer counts")
        self._size_offset = self._configured("size_offset", size_offset)
        self._size_stretch = self._configured("size_stretch", size_stretch, positive=True)
        self._detector_gain = self._configured("detector_gain", detector_gain, positive=True)
        self._calibration_noise = self._configured("calibration_noise_log_sd", calibration_noise_log_sd, nonnegative=True)
        self._signal_noise = self._configured("signal_noise_cv", signal_noise_cv, nonnegative=True)
        if capillary_efficiency is not None and not isinstance(capillary_efficiency, Mapping):
            raise ValidationError("configuration", "Invalid analyzer configuration", "Use a well-to-factor mapping")
        efficiencies = {} if capillary_efficiency is None else capillary_efficiency
        for well in efficiencies:
            _well(well, "configuration")
        self._efficiency = {well: self._configured("capillary_efficiency", efficiencies.get(well), positive=True)
                            for well in _CHANNELS}
        for number, fault in (faults or {}).items():
            if isinstance(fault, Mapping):
                self.inject_fault(fault.get("name"), job_number=number, channel=fault.get("channel"))
            else:
                self.inject_fault(fault, job_number=number)
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            self._ops = _ops.fa_init_state(seed, self.id)
        if self.official_ops or defer_sample_prechecks is not None:
            self._defer_sample_prechecks = (
                bool(self.official_ops) if defer_sample_prechecks is None else bool(defer_sample_prechecks)
            )

    def _check_parameters(self):
        # 计数参数由本类按整数规则校验。其余设置无运行意义。
        keys = {"array_injections", "array_injections_max", "buffer_runs", "marker_plate_runs", "gel_runs"}
        if self.parameters.keys() - keys:
            raise ValidationError("parameters", "Unknown analyzer parameter", "Use supported consumable counts")

    def _configured(self, name, value, *, positive=False, nonnegative=False):
        if value is None:
            nominal = _value(name)
            return self._rng.choice(nominal) if isinstance(nominal, tuple) else nominal
        if not _number(value) or (positive and value <= 0) or (nonnegative and value < 0):
            raise ValidationError("configuration", "Invalid analyzer configuration", "Use supported finite values")
        return value

    def _extra_view(self):
        view = {
            "gel": self._gel, "gel_installed_s": self._gel_installed_s, "gel_remaining": self._gel_remaining,
            "conditioned": self._conditioned, "array_injections": self._array_injections,
            "array_injections_max": self._array_max, "buffer_remaining": self._buffer_remaining,
            "marker_plate_remaining": self._marker_remaining,
        }
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            active = self._jobs.get(self._active) if self._state == "running" and self._active is not None else None
            view["official_ops"] = _ops.fa_public_state(self._ops, active_job=active, now_s=self._time_s)
        return view

    def truth(self):
        out = super().truth() | {
            "capillary_efficiency": dict(self._efficiency), "size_offset": self._size_offset,
            "size_stretch": self._size_stretch, "detector_gain": self._detector_gain,
            "pending_faults": dict(self._run_faults),
        }
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.fa_hidden_state(self._ops)
        return out

    def _require_state(self, command):
        if self._state not in self._commands[command]["states"]:
            raise CommandRejected(f"{command} is unavailable while the analyzer is {self._state}",
                                  "Wait for the active job or recover the analyzer")

    def _require_access(self, is_open):
        if self._access_open != is_open:
            status = "open" if is_open else "closed"
            raise CommandRejected(f"The sample drawer must be {status}", f"Leave the sample drawer {status}")

    def _check_time(self, now_s):
        current = max(self._time_s, self.clock.time_s) if self.clock is not None else self._time_s
        if now_s is None:
            return current
        if not _number(now_s) or now_s < current:
            raise ValidationError("now_s", "Invalid simulation time", "Use a finite time at or after the current clock")
        return float(now_s)

    def _start_time(self, now_s, duration):
        now_s = self._check_time(now_s)
        if not isfinite(now_s + duration) or now_s + duration <= now_s:
            raise ValidationError("now_s", "Invalid job finish time", "Use a time at which the job duration is representable")
        return now_s

    def open_drawer(self):
        return self._set_access("open_drawer", True)

    def close_drawer(self):
        return self._set_access("close_drawer", False)

    def load_plate(self, plate):
        if self._plate is not None:
            raise CommandRejected("The sample drawer already holds a plate", "Unload the seated plate first")
        try:
            return super().load_plate(plate)
        except (AttributeError, TypeError, ValueError, OverflowError):
            raise ValidationError("plate", "Invalid sample plate", "Load a compatible microplate_96") from None

    def unload_plate(self):
        if self._plate is None:
            raise CommandRejected("No sample plate is seated", "Load a sample plate first")
        return super().unload_plate()

    def install_gel(self, gel, *, now_s=None):
        if not isinstance(gel, str) or gel not in _GELS:
            raise ValidationError("gel", "Unknown gel", "Use DNF-477 or DNF-471")
        now_s = self._check_time(now_s)
        self._require_state("install_gel")
        self.advance_to(now_s)
        self._gel, self._gel_installed_s = gel, now_s
        self._gel_remaining = self._gel_capacity
        self._conditioned = False
        if self.official_ops:
            self._ops["capillaries_flushed"] = False
        return self.inspect()

    def condition(self, *, now_s=None):
        duration = _value("condition_s")
        now_s = self._start_time(now_s, duration)
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.fa_require_ready(self, allow_standby=False)
        self._require_state("condition")
        self._require_access(False)
        if self._gel is None or self._gel_remaining <= 0:
            raise CommandRejected("The conditioning gel is unavailable", "Install a gel with remaining uses")
        job_id = self._start_job("condition", now_s, duration, {"gel": self._gel})
        self._gel_remaining -= 1
        self._conditioned = False
        return job_id

    def flush_capillaries(self, *, duration_s=90.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.fa_start_flush(self, duration_s=duration_s, now_s=now_s)

    def check_optics(self, *, duration_s=45.0, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.fa_start_check_optics(self, duration_s=duration_s, now_s=now_s)

    def park_capillaries(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.fa_park_standby(self, now_s=now_s)

    standby = park_capillaries

    def cancel(self, *, now_s=None):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.fa_cancel(self, now_s=now_s)

    def inject_fault(self, name, *, job_number=None, channel=None):
        """为未来的第 N 次 run 排故障。调理作业独立编号。"""
        if not isinstance(name, str) or name not in self.faults:
            raise ValidationError("fault", "Unknown analyzer fault", "Use capillary_clog or injection_failed")
        number = self._run_count + 1 if job_number is None else job_number
        if type(number) is not int or number <= self._run_count:
            raise ValidationError("job_number", "Invalid fault run number", "Use a future run number")
        if channel is not None:
            if name != "capillary_clog":
                raise ValidationError("channel", "This fault does not accept a channel", "Omit the channel")
            if type(channel) is int and 1 <= channel <= len(_CHANNELS):
                channel = _CHANNELS[channel - 1]
            channel = _well(channel, "channel")
        self._run_faults[number] = (name, channel)

    def run(self, method, wells, ladder, *, now_s=None):
        if not isinstance(method, str) or method not in _METHODS:
            raise ValidationError("method", "Unknown analyzer method", "Select a supported 33 cm method")
        if not isinstance(wells, (tuple, list)) or not wells:
            raise ValidationError("wells", "Invalid well selection", "Supply a nonempty list of sample wells")
        wells = tuple(_well(name, "wells") for name in wells)
        ladder = _well(ladder, "ladder")
        if len(set(wells)) != len(wells) or ladder in wells:
            raise ValidationError("wells", "Repeated sample or ladder well", "Use distinct sample and ladder wells")
        assay = _METHODS[method]
        now_s = self._start_time(now_s, assay.duration)
        self._check_run(assay)
        names = (*wells, ladder)
        if not getattr(self, "_defer_sample_prechecks", False):
            self._check_injection_wells(names, ladder, now_s)

        job_id = self._start_job("run", now_s, assay.duration, {"method": method, "wells": list(wells), "ladder": ladder})
        self._run_count += 1
        self._array_injections += 1
        self._gel_remaining -= 1
        self._buffer_remaining -= 1
        self._marker_remaining -= 1
        self._inject(job_id, names, now_s)
        return job_id

    def _check_run(self, assay):
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.fa_require_ready(self, allow_standby=False)
        self._require_state("run")
        self._require_access(False)
        if self._plate is None:
            raise CommandRejected("No sample plate is seated", "Load a sample plate")
        if self._gel != assay.gel:
            raise CommandRejected("The installed gel does not match the method", "Install the matching gel")
        if not self._conditioned:
            raise CommandRejected("The array has not been conditioned", "Complete conditioning after changing gel")
        if self._array_injections >= self._array_max:
            raise CommandRejected("The array injection limit is reached", "Replace the capillary array")
        if min(self._gel_remaining, self._buffer_remaining, self._marker_remaining) <= 0:
            raise CommandRejected("A required consumable is exhausted", "Check gel, buffer and marker plate supplies")

    def _check_injection_wells(self, names, ladder, now_s):
        plate, clock = self._plate, self.clock
        wells = plate.wells
        if clock is not None and plate.id in clock.tracked():
            # 用同一套网格规则预演选中板的进样时刻，不提交正式时钟、孔或散布缓存。
            tracked = clock._plates[plate.id]
            preview = copy(clock)
            preview._plates = {plate.id: deepcopy(tracked, {id(tracked.conditions): tracked.conditions})}
            preview._scatter = dict(clock._scatter)
            preview.advance_to(now_s)
            wells = preview.settle_wells(preview._plates[plate.id].plate)
        ladder_well = wells.get(ladder)
        if ladder_well is None or sample_state.amount(ladder_well, dna.FA_LADDER) <= 0:
            raise CommandRejected("The selected ladder well has no ladder", "Select a well containing the method ladder")
        volume = _value("injection_ul")
        for name in names:
            well = wells.get(name)
            if well is None or well.volume_ul - well.droplet_ul + 1e-12 < volume:
                role = "Ladder" if name == ladder else "Sample"
                raise CommandRejected(f"{role} well {name} has insufficient liquid for injection",
                                      "Select a prepared well with enough liquid for injection")

    def _inject(self, job_id, names, now_s):
        requested_ul = _value("injection_ul")
        with self._sync_clock(now_s):
            aliquots = {}
            for name in names:
                source = self._plate.wells.get(name)
                avail = max(0.0, source.volume_ul - source.droplet_ul) if source is not None else 0.0
                volume = min(requested_ul, avail)
                if source is None or volume <= 0.0 or source.volume_ul <= 0.0:
                    aliquots[name] = (0.0, {})
                    continue
                fraction = volume / source.volume_ul
                remainder, contents = sample_state.remove_fraction(source, fraction)
                self._plate.wells[name] = replace(remainder, volume_ul=max(source.droplet_ul, source.volume_ul - volume),
                                                  dye_nmol=source.dye_nmol * (1 - fraction))
                aliquots[name] = (volume, contents)
            self._aliquots[job_id] = aliquots
        self._truth[job_id]["injected_ul"] = {name: volume for name, (volume, _) in aliquots.items()}

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        self._time_s = now_s
        job = self._jobs.get(self._active)
        if job is not None and now_s >= job["expected_finish_s"]:
            self._finish(job, job["expected_finish_s"])
        if self.clock is not None and self.clock.time_s < now_s:
            self.clock.advance_to(now_s)
        return self.inspect()

    def _finish(self, job, end_s, *, error=None, status=None):
        # 两种注入故障都在公开截止时刻结算。
        if job["command"] == "run" and end_s == job["expected_finish_s"]:
            fault, channel = self._run_faults.pop(self._run_count, (None, None))
            if fault is not None:
                truth = self._truth[job["job_id"]]
                truth.update(fault=fault, fault_s=end_s)
                if fault == "capillary_clog":
                    truth["clogged_well"] = channel or job["parameters"]["wells"][0]
                else:
                    error = fault
        super()._finish(job, end_s, error=error, status=status)
        getattr(self, "_clock_marks", {}).pop(job["job_id"], None)

    def _effect(self, job, elapsed_s, error):
        if self.official_ops and job["command"] in ("flush_capillaries", "check_optics"):
            from labdojo.simulator import dna_qc_official_ops as _ops
            return _ops.fa_effect_official(self, job, elapsed_s, error)
        if job["command"] == "condition":
            self._conditioned = True
            return {"conditioned": True}, {}
        job_id = job["job_id"]
        aliquots = self._aliquots.pop(job_id)
        if error:
            return None, {}
        settings = job["parameters"]
        assay = _METHODS[settings["method"]]
        clogged = self._truth[job_id].get("clogged_well")
        return self._measure(job_id, assay, settings["wells"], settings["ladder"], aliquots, clogged), {}

    def _measure(self, job_id, method, names, ladder, aliquots, clogged):
        rng = Random(f"{self._seed}:{job_id}:{ladder}:calibration")
        ladder_vol, ladder_sample = aliquots[ladder]
        ladder_present = (ladder_vol + 1e-12 >= _value("injection_ul")) and (dna.FA_LADDER in ladder_sample)
        calibration, correct = None, None
        if ladder_present and ladder != clogged:
            correct, calibration = _calibration(method, self._size_offset, self._size_stretch,
                                                self._calibration_noise, rng)
            calibration["well"] = ladder
        data = {}
        for well in names:
            volume, sample = aliquots[well]
            signal = self._efficiency[well] * self._detector_gain
            rng = Random(f"{self._seed}:{job_id}:{well}:signal")
            data[well] = self._measure_well(method, volume, sample, well == clogged, signal, correct, rng)
        return {"size_unit": method.unit if calibration is not None else None,
                "ladder_calibration": calibration, "wells": data}

    def _measure_well(self, method, volume, sample, clogged, signal, correct, rng):
        if getattr(self, "_defer_sample_prechecks", False) and volume + 1e-12 < _value("injection_ul"):
            volume = 0.0
        flags = set()
        amounts = {}
        signals = []
        marker = [0.0, 0.0]
        low, high = method.limits
        limit = _value("detector_limit_rfu")
        if clogged:
            flags.add("capillary_clog")
        marker_signal = 0.0
        if not clogged and volume > 0 and dna.FA_MARKER in sample:
            marker_signal = sample[dna.FA_MARKER].amount / volume * _value("marker_response_rfu") * signal
        for i, size in enumerate(method.marker_sizes):
            height = marker_signal * max(0, 1 + rng.gauss(0, self._signal_noise))
            if height > 0:
                signals.append((size, height))
                marker[i] = _marker_area(height, _trace_width(method, size), limit)
        if not all(marker):
            flags.add("no_marker")
        if correct is None:
            flags.add("no_calibration")
            return {"peaks": [], "smear": [], "flags": sorted(flags),
                    "electropherogram": None, "marker_peak_areas": {"lower": marker[0], "upper": marker[1]}}
        if not clogged and volume > 0:
            for size, mass, mass_per_base, above in _fragments(sample, method):
                if above or size > high:
                    flags.add("above_range")
                elif size < low:
                    flags.add("below_range")
                else:
                    migration = self._size_offset + self._size_stretch * log(size)
                    eff_signal = signal
                    sized = correct(migration)
                    if self.official_ops:
                        from labdojo.simulator import dna_qc_official_ops as _ops
                        eff_signal, sized = _ops.fa_signal_and_size_adjust(self, eff_signal, sized)
                    conc = mass / volume * eff_signal * max(0, 1 + rng.gauss(0, self._signal_noise))
                    if conc < method.lod:
                        continue
                    old_mass, old_moles = amounts.get(sized, (0.0, 0.0))
                    amounts[sized] = old_mass + conc, old_moles + 1e6 * conc / (sized * mass_per_base)

        peaks = []
        for size, (conc, molarity) in sorted(amounts.items()):
            height = conc * method.response
            signals.append((size, height))
            scale = min(1.0, limit / height)
            peaks.append({"size": size, "conc_ng_ul": _rounded(conc * scale),
                          "molarity_nmol_l": _rounded(molarity * scale)})
        trace, saturated = _trace(method, signals, limit)
        if saturated:
            flags.add("saturated")
        total = fsum(peak["conc_ng_ul"] for peak in peaks)
        for peak in peaks:
            peak["percent_total"] = _rounded(100 * peak["conc_ng_ul"] / total) if total else 0.0
        return {"peaks": peaks, "smear": _smears(peaks, (method.limits,)), "flags": sorted(flags),
                "electropherogram": trace, "marker_peak_areas": {"lower": marker[0], "upper": marker[1]}}

    def job_result(self, job_id):
        if not isinstance(job_id, str) or job_id not in self._jobs:
            raise ValidationError("job", "Unknown analyzer job", "Use an existing job ID")
        return super().job_result(job_id)

    def analyze(self, job, *, smear=None):
        regions = _regions(smear)
        record = self.job_result(job)
        if record["command"] != "run" or record["status"] != "completed":
            raise CommandRejected("This job has no completed electropherogram", "Use a completed run")
        data = record["result"]
        if data["ladder_calibration"] is None:
            raise CommandRejected("Analysis requires ladder calibration", "Use a run with valid ladder calibration")
        if regions is not None:
            for well in data["wells"].values():
                well["smear"] = _smears(well["peaks"], regions)
        return data
