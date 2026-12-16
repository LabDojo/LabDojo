"""CLARIOstar Plus 整板动力学读数，复用原有单次读数内核。

参数登记（I4）
- Number of cycles、Cycle time (s)：1 到 1000、1 到 10000。原厂 CLARIOstar
  控制软件画面见 HKU SOP 第 3 页 h（荧光，软件版本未标）。作为 Plus 单波长吸光度
  的界限属 assumption。Plus 原厂软件帮助由下载页 Software User Manuals 指向 F1。
  https://info.cpos.hku.hk/wp-content/uploads/2024/12/bs-ai-Plate-reader-SOP-20230602.pdf#page=3
  https://www.bmglabtech.com/en/downloads/#software-user-manuals
- 每轮读完所有选中孔再开始下一轮。原厂 Endpoint and kinetic modes 的 Plate mode。
  更短的周期无法容纳采集。BMG OPTIMA Control Software 0413F0011A 第 4.3.2 节
  的 Check timing 说明了由当前设置决定的下限。Plus 的精确 Check timing 算式未证实。
  模型最短周期取 max(1 s, 单轮读取时长)，以原有每孔和闪光次数折算实现。
  https://www.bmglabtech.com/en/blog/endpoint-and-kinetic-modes-on-a-microplate-reader/
  https://wahoo.cns.umass.edu/sites/default/files/0413f0011a_software_manual_optima_part_ii.pdf#page=41
  https://www.bmglabtech.com/en/clariostar-plus/#technical-specifications
- Settling time：BMG How to Note 02 第 1 页 Advanced 软件截图标出 0 到 1.0 s。
  本模型沿用飞读时长，加设的稳定等待固定为 0 s，不再另加一段。只支持单波长，
  Plus 型号页 UV/vis spectrometer 说明最多可同时取 8 个离散波长。多波长的实际
  Check timing 与稳定时间待核对。
  https://www.bmglabtech.com/hubfs/1_Webseite/5_Resources/Downloads/Howto%20Notes/HTN-2.pdf#page=1
- 原厂 Voyager 软件页 Never lose track 说明逐轮显示和运行中干预。停止后只保留
  完整轮次、末轮采集完成即结束均为仿真约定，前者按 P1b 要求。作为不同机型的
  对照，BMG OPTIMA Control Software 第 6.6.2 节说明了 Stop Now。
  https://wahoo.cns.umass.edu/sites/default/files/0413f0011a_software_manual_optima_part_ii.pdf#page=83
  https://www.bmglabtech.com/en/microplate-reader-software/
"""

from copy import deepcopy
from dataclasses import replace
from functools import cache
from math import ceil, isfinite
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import MODEL_PARAMETERS, READ_OPTIONS, WELL_ID, plate_read_seconds
from labdojo.simulator.device_commands import READER_OPTION_SETTINGS, ValidationError


KINETIC_READER_ASSET = "clariostar_kinetic"
with (ROOT / "simulator" / "time_window_assets.toml").open("rb") as file:
    _ASSET = tomllib.load(file)["instruments"][KINETIC_READER_ASSET]


@cache
def kinetic_reader_catalog():
    base_asset = _ASSET["base_asset"]
    with (ROOT / "instrument_assets.toml").open("rb") as file:
        entry = tomllib.load(file)["instruments"][base_asset]
    entry["label"] = _ASSET["label"]
    entry["parameters"].update({key: _ASSET[key] for key in
                                ("cycles_min", "cycles_max", "cycle_s_min", "cycle_s_max")})
    entry["capabilities"].append("start_kinetic")
    entry["commands"].update(
        start_kinetic={"states": ["idle"], "parameters": {
            "wavelength_nm": "integer", "wells": "array<well_id>", "cycles": "integer", "cycle_s": "number"},
            "returns": "job_id"},
        stop_kinetic={"states": ["running"], "parameters": {}, "returns": "job_record"},
    )
    entry["fidelity"]["note"] = (
        "450 and 600 nm task channels. Single wavelength plate kinetics uses the timed absorbance sweep. "
        "The cycle bounds are transferred from CLARIOstar Control Software."
    )
    return entry


def absorbance_options(settings):
    return {target: settings[name] for name, target in READER_OPTION_SETTINGS.items()
            if name in settings and target in READ_OPTIONS["read_absorbance"]}


def kinetic_sweep_seconds(wells, options):
    # 10 flashes is the existing timed reader baseline.
    return len(wells) / 96 * plate_read_seconds(options.get("flashes", MODEL_PARAMETERS["flashes.reference"]["value"]))


def validate_kinetic(parameters, wavelength_nm, wells, cycles, cycle_s, options):
    if type(wavelength_nm) is not int or wavelength_nm not in parameters["wavelengths_nm"]:
        raise ValidationError("wavelength", "The reader does not support this wavelength",
                              "use a wavelength supported by the reader")
    if not wells or any(not isinstance(well, str) or not WELL_ID.fullmatch(well) for well in wells):
        raise ValidationError("wells", "Select one or more valid 96-well positions", "use well IDs A1 through H12")
    if len(set(wells)) != len(wells):
        raise ValidationError("wells", "Well positions must be unique", "list each well once")
    lo, hi = parameters["cycles_min"], parameters["cycles_max"]
    if type(cycles) is not int or not lo <= cycles <= hi:
        raise ValidationError("cycles", f"Number of cycles must be from {lo} to {hi}",
                              f"give an integer from {lo} to {hi}")
    minimum = max(parameters["cycle_s_min"], ceil(kinetic_sweep_seconds(wells, options) * 1e6) / 1e6)
    maximum = parameters["cycle_s_max"]
    if type(cycle_s) not in (int, float) or not isfinite(cycle_s) or not minimum <= cycle_s <= maximum:
        raise ValidationError("cycle_s", f"Cycle time must be from {minimum:g} to {maximum:g} s for this selection",
                              f"use --cycle_s {minimum:.6f}s or a longer cycle within the range")


def fork_read_sample(cell, wavelength_nm):
    """Fork the timed sample view at job start, including the blank-channel fallback."""
    memo = {id(cell): cell}
    if wavelength_nm is not None and not cell.plate.has_dye_optics(wavelength_nm):
        plate = replace(cell.plate, wells={}, dye_spectrum="",
                        extinction_per_mM_cm=cell.plate.extinction_per_mM_cm | {str(wavelength_nm): 0.0})
        plate.wells.update(deepcopy(cell.plate.wells, memo))
        memo[id(cell.plate)] = plate
        memo[id(cell.plate.wells)] = plate.wells
    return deepcopy((cell.clock, cell.plate), memo)


class KineticAbsorbanceReader:
    """Schedule complete single sweeps on the same reader and its absorbance RNG."""

    def __init__(self, cell, device):
        self._cell = cell
        self._reader = cell.readers[device]
        self._jobs = {}
        self._active = None
        self._sample = None

    def inspect(self):
        return {"state": "running"} if self._active is not None else {}

    def start(self, now_s, wavelength_nm, wells, cycles, cycle_s, options):
        reader = self._reader
        validate_kinetic(reader.parameters, wavelength_nm, wells, cycles, cycle_s, options)
        reader.validate_read_options(options, "read_absorbance")
        state = reader.inspect()
        if self._active is not None or state["state"] != "idle":
            raise ValueError("The reader must be idle")
        if state["tray_open"] or state["plate_id"] is None:
            raise ValueError("Reading requires a closed tray with a loaded plate")
        self._sample = fork_read_sample(self._cell, wavelength_nm)
        job_id = f"kinetic-{len(self._jobs) + 1}"
        self._active = self._jobs[job_id] = {
            "job_id": job_id, "status": "running", "plate_id": state["plate_id"],
            "wavelength_nm": wavelength_nm, "wells": list(wells), "started_s": now_s,
            "native_start_s": self._cell.time_s,
            "expected_finish_s": None, "finished_s": None, "error": None, "options": dict(options),
            "cycle_s": cycle_s, "cycle_count": cycles, "cycles": [],
        }
        self._active["expected_finish_s"] = self._cycle_finish(self._active, cycles - 1)
        return job_id

    @staticmethod
    def _cycle_start(job, index):
        ledger_start = round(job["started_s"] + index * job["cycle_s"], 6)
        offset = job["native_start_s"] - job["started_s"]
        return ledger_start + offset

    def _cycle_finish(self, job, index):
        return self._cycle_start(job, index) + self._reader.read_seconds(job["wells"], job["options"])

    def job_end(self, job_id):
        job = self._jobs[job_id]
        if self._reader._fault_on_read is not None:
            # The inner reader uses the same indexed fault for single and kinetic sweeps.
            fault_index = self._reader._fault_on_read - len(self._reader._jobs) - 1
            remaining = job["cycle_count"] - len(job["cycles"])
            if 0 <= fault_index < remaining:
                return round(self._cycle_finish(job, len(job["cycles"]) + fault_index), 6)
        return round(job["expected_finish_s"], 6)

    def record(self, job_id):
        return deepcopy(self._jobs[job_id])

    def _read_cycle(self, job, index, finish_s):
        reader = self._reader
        reader.replace_plate(self._sample[1])
        reader.clock = self._sample[0]
        try:
            # At back-to-back sweeps, float addition can put the previous finish
            # one representable value past the scheduled start.
            reader.advance_to(max(self._cycle_start(job, index), reader.inspect()["time_s"]))
            handle = reader.start_read(job["wavelength_nm"], job["wells"], **job["options"])
            reader.advance_to(max(finish_s, reader.read_result(handle)["expected_finish_s"]))
            return reader.read_result(handle)
        finally:
            reader.replace_plate(self._cell.plate)
            reader.clock = self._cell.clock

    def advance_to(self, time_s):
        job = self._active
        while job is not None:
            index = len(job["cycles"])
            finish_s = self._cycle_finish(job, index)
            if time_s < round(finish_s, 6):
                break
            read = self._read_cycle(job, index, finish_s)
            self._cell.time_s = max(self._cell.time_s, self._reader.inspect()["time_s"])
            if read["status"] != "completed":
                return self._finish(job, "failed", round(finish_s, 6), read["error"])
            job["cycles"].append({"cycle": index + 1, "started_s": round(read["started_s"], 6),
                                  "finished_s": round(finish_s, 6), "measurements": read["measurements"]})
            if len(job["cycles"]) == job["cycle_count"]:
                return self._finish(job, "completed", round(finish_s, 6))

    def stop(self, job_id, now_s):
        job = self._jobs[job_id]
        if job is not self._active:
            raise ValueError("The kinetic job is already terminal")
        self.advance_to(now_s)
        if job is self._active:
            self._finish(job, "stopped", now_s)
        return self.record(job_id)

    def _finish(self, job, status, time_s, error=None):
        job.update(status=status, finished_s=time_s, error=error)
        self._active = None
        self._sample = None
