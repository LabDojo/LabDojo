"""LiCONiC StoreX 冷柜及其与时间模型 2 的内部接口。"""

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from statistics import fmean

from labdojo.simulator.dna_chain_devices import catalog_entry
from labdojo.simulator.device_commands import DefinedExecutionError, SilaError, ValidationError
from labdojo.simulator.plate_devices import PlateDevice
from labdojo.simulator.sample_clock import Conditions, air_temperature
from labdojo.tools.plate_hotel_spec import LEVELS, MANUAL_URL, STACKERS


DC2SA = "liconic_stx44_dc2sa"
DFSA = "liconic_stx44_dfsa"
_DESIGN = "docs/design/dna_chain_design.md"
_HANDLING = "LiCONiC STX44-SA, Handling Specifications, https://legacysite.liconic.com/page.php?id=160"
_CLIMATE = "LiCONiC STX44 Flyer 2024, Climate Options, https://www.liconic.com/files_flyer/STX44_Flyer_2024.pdf"


def _parameter(value, unit, evidence, source, affects):
    return dict(value=value, unit=unit, evidence=evidence, source=source, affects=affects)


PARAMETERS = {
    "storage.temperature_range_dc2sa_c": _parameter((4, 25), "°C", "spec", _CLIMATE, "冷藏柜设定范围"),
    "storage.temperature_range_dfsa_c": _parameter((-20, 0), "°C", "spec", _CLIMATE, "冷冻柜设定范围"),
    "storage.initial_setpoint_dc2sa_c": _parameter(4.0, "°C", "assumption", f"{_DESIGN} §2.7 及资产目录", "冷藏初始设定"),
    "storage.initial_setpoint_dfsa_c": _parameter(-20.0, "°C", "assumption", f"{_DESIGN} §2.7 及资产目录", "冷冻初始设定"),
    "storage.transfer_capacity": _parameter(1, "plate", "spec", f"{MANUAL_URL} 第 29 页 §4.2.1 标准传递站", "外部交接容量"),
    "storage.stackers": _parameter(STACKERS, "stacker", "spec", f"{MANUAL_URL} 第 28 页", "库内堆栈数"),
    "storage.levels_per_stacker": _parameter(LEVELS, "slot", "spec", f"{MANUAL_URL} 第 28 页", "库内每栈板位数"),
    "storage.load_s": _parameter(14.1, "s", "spec", _HANDLING, "存入作业时长"),
    "storage.unload_s": _parameter(16.4, "s", "spec", _HANDLING, "取出作业时长"),
    "storage.door_peak_offset_dc2sa_c": _parameter(6.0, "°C", "assumption", f"{_DESIGN} §3.4", "冷藏柜开门峰值高于设定点的幅度"),
    "storage.door_peak_offset_dfsa_c": _parameter(10.0, "°C", "assumption", f"{_DESIGN} §3.4", "冷冻柜开门峰值高于设定点的幅度"),
    "storage.ramp_c_s": _parameter(0.02, "°C/s", "assumption", f"{_DESIGN} §2.7 及 §3.4", "关门后恢复与重新设定的舱温变化速率"),
    "storage.door_open_window": _parameter("store or retrieve job window", "-", "assumption", f"{_DESIGN} §2.7、§2.8，门开持续时间待实测",
                                           "作业期间保持设定点加开门温升或开门前舱温中的较高值"),
    "storage.gate_ambient_c": _parameter(22.0, "°C", "assumption", f"{_DESIGN} §2.7（室温环境），门闸敞开期间的热交换目标上限",
                                         "显式开启转运门闸期间漏冷升温的环境温度上限"),
    "storage.gate_leak_rate_c_s": _parameter(0.05, "°C/s", "assumption", f"{_DESIGN} §2.7 及 §3.4（合成漏冷速率，待实测标定）",
                                             "显式开启转运门闸期间持续漏冷升温速率"),
    "storage.temperature_bias_c": _parameter(0.25, "°C", "assumption", f"{_DESIGN} §2.7、§5.1 B-14，传感器偏差待标定",
                                             "舱温读数的默认恒定偏置，可由场景配置覆盖"),
    "storage.max_hold_s": _parameter(259200.0, "s", "assumption", f"{_DESIGN} §2.7、§8 问题 8", "单次库内停留上限"),
    "storage.freeze_thaw_center_c": _parameter(0.0, "°C", "assumption", f"{_DESIGN} §2.7", "冻融滞后中心"),
    "storage.freeze_thaw_hysteresis_c": _parameter(0.5, "°C", "assumption", f"{_DESIGN} §2.7，滞后宽度待标定",
                                                   "入站按含端点的阈值初始化，网格观测越过冷侧后再越过暖侧才计一次"),
    "storage.plate_temperature_proxy": _parameter("mean of nonempty wells with a temperature", "-", "assumption", f"{_DESIGN} §2.7，多孔板以可用孔温均值近似",
                                                   "冻融判定使用入站时刻和此后样品时钟温度网格上的代表板温"),
}


def _value(name):
    return PARAMETERS[f"storage.{name}"]["value"]


def _mean_temperature(wells):
    temperatures = [well.temperature_c for well in wells.values()
                    if well.volume_ul > 0 and getattr(well, "temperature_c", None) is not None]
    return fmean(temperatures) if temperatures else None


def _freeze_thaw_limits():
    center = _value("freeze_thaw_center_c")
    hysteresis = _value("freeze_thaw_hysteresis_c")
    return center - hysteresis, center + hysteresis


_MODELS = {DC2SA: "dc2sa", DFSA: "dfsa"}
SLOTS = tuple(f"{rack}{level:02d}" for rack in ("L", "R")[:_value("stackers")]
              for level in range(1, _value("levels_per_stacker") + 1))
_COMMAND_STATES = {
    "load_plate": ("idle",), "unload_plate": ("idle",), "store": ("idle",), "retrieve": ("idle",),
    "set_temperature": ("idle",), "recover": ("faulted",), "job_result": ("idle", "running", "faulted"),
}


@dataclass(frozen=True)
class _StoredPlate:
    plate: object
    stored_s: float


class StorageError(DefinedExecutionError):
    """StoreX official_ops DefinedExecutionError (keeps device_commands.DEFINED_ERRORS unchanged)."""

    def __init__(self, error_id, message, fix=None):
        SilaError.__init__(self, message, error_id=error_id, fix=fix)


class StoreX(PlateDevice):
    """传递站复用 PlateDevice 单座，库内槽位仅保存载具引用和入库时刻。

    宿主为每块板登记 `lambda: storex.plate_conditions(ambient, plate=plate)`，并用
    `advance_to` 推进设备及已绑定的时钟。载具进出、温度切换和门事件都在实际时刻
    关闭上一段条件历史。板温来自时钟，传递站使用宿主环境。无时钟时只模拟设备。
    """

    port = "transfer_station"
    faults = ("climate_alarm",)

    def __init__(self, asset, instance=None, *, seed=0, faults=None, clock=None, lineage=None,
                 temperature_bias_c=None, ramp_c_s=None, official_ops=False):
        if type(asset) is not str or asset not in _MODELS:
            raise ValueError("Unknown StoreX asset")
        self.key = asset
        self.official_ops = bool(official_ops)
        model = _MODELS[asset]
        commands = {name: {"states": states} for name, states in _COMMAND_STATES.items()}
        if self.official_ops:
            commands["open_transfer_gate"] = {"states": ("idle",)}
            commands["close_transfer_gate"] = {"states": ("idle", "faulted")}
        runtime = catalog_entry(asset) | {
            "initial_state": "idle",
            "commands": commands,
            "ports": {self.port: {"accepts": ["microplate_96"], "capacity": _value("transfer_capacity")}},
        }
        super().__init__(runtime, instance, seed=seed, faults=faults)
        if clock is not None and clock.model != 2:
            raise ValueError("StoreX needs sample clock time model 2")
        self.clock = clock
        self._time_s = clock.time_s if clock is not None else self._time_s
        self._lineage = lineage
        self._slots = dict.fromkeys(SLOTS)
        self._temperature_range = _value(f"temperature_range_{model}_c")
        self._setpoint_c = _value(f"initial_setpoint_{model}_c")
        self._door_peak_offset_c = _value(f"door_peak_offset_{model}_c")
        self._temperature_bias_c = _value("temperature_bias_c") if temperature_bias_c is None else temperature_bias_c
        self._ramp_c_s = _value("ramp_c_s") if ramp_c_s is None else ramp_c_s
        if (type(self._temperature_bias_c) not in (int, float) or not isfinite(self._temperature_bias_c)
                or type(self._ramp_c_s) not in (int, float) or not isfinite(self._ramp_c_s) or self._ramp_c_s <= 0):
            raise ValueError("Invalid StoreX climate configuration")
        self._chamber = Conditions(temperature_c=self._setpoint_c)
        self._door_events = []
        self._frozen = set()
        self._freeze_thaw_counts = {}
        self._thermal_lineage = []

    def status(self):
        return self.inspect()

    def _extra_view(self):
        view = {
            "temperature_c": air_temperature(self._chamber, self._time_s) + self._temperature_bias_c,
            "setpoint_c": self._setpoint_c,
            "auto_gate_open": self._access_open,
            "door_open_count": len(self._door_events),
            "door_open_s": sum((event.get("closed_s", self._time_s) - event["opened_s"]
                                for event in self._door_events), 0.0),
            "door_events": deepcopy(self._door_events),
            "slots": {slot: None if stored is None else stored.plate.id for slot, stored in self._slots.items()},
            "alarm": "climate_alarm" if self._state == "faulted" else None,
        }
        if self.official_ops:
            view["transfer_gate_open"] = self._access_open
        return view

    def truth(self):
        return super().truth() | {
            "temperature_bias_c": self._temperature_bias_c,
            "ramp_c_s": self._ramp_c_s,
            "freeze_thaw_count": dict(self._freeze_thaw_counts),
            "lineage": deepcopy(self._thermal_lineage),
        }

    def plate_conditions(self, ambient, *, plate=None):
        """按实际载具取条件。只有已入库的板使用舱温，传递站仍属外部环境。"""
        if plate is not None and any(stored is not None and stored.plate is plate for stored in self._slots.values()):
            return self._chamber
        return ambient

    def load_plate(self, plate):
        if any(stored is not None and stored.plate.id == getattr(plate, "id", None) for stored in self._slots.values()):
            raise ValueError("Plate is already in StoreX storage")
        status = super().load_plate(plate)
        try:
            clock = self.clock
            wells = clock.view(plate) if clock is not None and plate.id in clock.tracked() else plate.wells
            temperature_c = _mean_temperature(wells)
        except Exception:
            self._plate = None
            raise
        if temperature_c is not None:
            freeze_c, thaw_c = _freeze_thaw_limits()
            if temperature_c <= freeze_c:
                self._frozen.add(plate.id)
            elif temperature_c >= thaw_c:
                self._frozen.discard(plate.id)
        elif not any(well.volume_ul > 0 for well in wells.values()):
            self._frozen.discard(plate.id)
        return status

    def set_temperature(self, c, *, now_s=None):
        self._require_state("set_temperature")
        low, high = self._temperature_range
        if type(c) not in (int, float) or not low <= c <= high:
            raise ValidationError("temperature_c", "StoreX setpoint is outside its supported range",
                                  f"Use a finite number from {low} to {high} °C")
        self.advance_to(self._check_time(now_s))
        current_c = air_temperature(self._chamber, self._time_s)
        self._setpoint_c = float(c)
        if self.official_ops and self._access_open:
            self._warm_chamber(current_c)
        else:
            self._recover_temperature(current_c)
        return self.inspect()

    def open_transfer_gate(self, now_s=None):
        if not self.official_ops:
            raise ValidationError("command", f"{self.id} official_ops mode is not enabled",
                                  "construct StoreX with official_ops=True")
        self._require_state("open_transfer_gate")
        now_s = self._check_time(now_s)
        self.advance_to(now_s)
        if self._access_open:
            return self.inspect()
        current_c = air_temperature(self._chamber, self._time_s)
        self._access_open = True
        self._door_events.append({"job_id": f"{self.id}/open_transfer_gate-{len(self._door_events) + 1}",
                                  "opened_s": self._time_s})
        self._warm_chamber(current_c)
        return self.inspect()

    def close_transfer_gate(self, now_s=None):
        if not self.official_ops:
            raise ValidationError("command", f"{self.id} official_ops mode is not enabled",
                                  "construct StoreX with official_ops=True")
        self._require_state("close_transfer_gate")
        now_s = self._check_time(now_s)
        self.advance_to(now_s)
        if not self._access_open:
            return self.inspect()
        current_c = air_temperature(self._chamber, self._time_s)
        self._access_open = False
        if self._door_events and "closed_s" not in self._door_events[-1]:
            self._door_events[-1]["closed_s"] = self._time_s
        self._recover_temperature(current_c)
        return self.inspect()

    def _slot(self, slot):
        if type(slot) is not str or slot not in self._slots:
            raise ValidationError("slot", "Unknown StoreX slot", "Use L01 to L22 or R01 to R22")
        return self._slots[slot]

    def store(self, slot, *, now_s=None):
        self._require_state("store")
        if self.official_ops and not self._access_open:
            raise StorageError("GateClosed", f"{self.id} transfer gate is closed",
                               "call open_transfer_gate before store")
        if self._slot(slot) is not None:
            raise ValueError("Storage slot is occupied")
        self._require_plate()
        return self._start_transfer("store", slot, self._plate.id, now_s, _value("load_s"))

    def retrieve(self, slot, *, now_s=None):
        self._require_state("retrieve")
        if self.official_ops and not self._access_open:
            raise StorageError("GateClosed", f"{self.id} transfer gate is closed",
                               "call open_transfer_gate before retrieve")
        stored = self._slot(slot)
        if stored is None:
            raise ValueError("Storage slot is empty")
        if self._plate is not None:
            raise ValueError("Transfer station is occupied")
        return self._start_transfer("retrieve", slot, stored.plate.id, now_s, _value("unload_s"))

    def _start_transfer(self, command, slot, plate_id, now_s, duration_s):
        now_s = self._check_time(now_s)
        self._check_hold(now_s + duration_s)
        self.advance_to(now_s)
        job_id = self._start_job(command, now_s, duration_s, {"slot": slot})
        self._jobs[job_id]["plate_id"] = plate_id
        if self.official_ops:
            return job_id
        peak_c = max(air_temperature(self._chamber, now_s), self._setpoint_c + self._door_peak_offset_c)
        self._chamber = Conditions(temperature_c=peak_c)
        self._access_open = True
        self._door_events.append({"job_id": job_id, "opened_s": now_s})
        return job_id

    def _check_hold(self, time_s):
        if not isfinite(time_s):
            raise ValidationError("now_s", "StoreX job time must be finite", "Use a finite simulation time")
        for stored in self._slots.values():
            if stored is not None and time_s > stored.stored_s + _value("max_hold_s"):
                raise ValidationError("hold_s", "StoreX storage would exceed the 72 h hold limit",
                                      "Complete retrieval within the hold limit")

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        if self.clock is not None and self.clock.time_s > self._time_s:
            raise ValueError("Advance the attached clock through StoreX")
        job = self._jobs.get(self._active)
        end_s = job["expected_finish_s"] if job is not None else None
        if end_s is not None and end_s < now_s:
            self._check_hold(end_s)
            self._advance_clock(end_s)
            super().advance_to(end_s)
        # 截止点先提交实际结果，尾段只检查结算之后仍在库内的板。
        self._check_hold(now_s)
        self._advance_clock(now_s)
        return super().advance_to(now_s)

    def _advance_clock(self, time_s):
        clock = self.clock
        if clock is None or time_s == clock.time_s:
            return
        tracked = set(clock.tracked())
        plates = [stored.plate for stored in self._slots.values() if stored is not None]
        if self._plate is not None:
            plates.append(self._plate)
        plates = [plate for plate in plates if plate.wells and plate.id in tracked]
        if plates:
            step = clock.steps["temperature"]
            tick = int(clock.time_s // step) + 1
            while tick * step <= time_s:
                boundary = tick * step
                if boundary > clock.time_s:
                    clock.advance_to(boundary)
                    for plate in plates:
                        self._observe_plate(plate, boundary)
                tick += 1
        clock.advance_to(time_s)

    def _observe_plate(self, plate, time_s):
        temperature_c = _mean_temperature(plate.wells)
        if temperature_c is None:
            return
        plate_id = plate.id
        freeze_c, thaw_c = _freeze_thaw_limits()
        if temperature_c < freeze_c:
            self._frozen.add(plate_id)
        elif temperature_c > thaw_c and plate_id in self._frozen:
            self._frozen.remove(plate_id)
            count = self._freeze_thaw_counts.get(plate_id, 0) + 1
            self._freeze_thaw_counts[plate_id] = count
            params = {"plate_id": plate_id, "freeze_thaw_count": count}
            self._thermal_lineage.append({"time_s": time_s, **params})
            if self._lineage is not None:
                # 空载具行只进入评估方谱系，公开笔记不会展开该事件。
                self._lineage.record("hold", instrument=self.id, time_s=time_s, params=params)

    def _warm_chamber(self, current_c):
        ambient_c = max(current_c, _value("gate_ambient_c"))
        rate = _value("gate_leak_rate_c_s")
        ramp = None if current_c >= ambient_c else (self._time_s, current_c, rate)
        self._chamber = Conditions(temperature_c=ambient_c, ramp=ramp)

    def _recover_temperature(self, current_c):
        ramp = None if current_c == self._setpoint_c else (self._time_s, current_c, self._ramp_c_s)
        self._chamber = Conditions(temperature_c=self._setpoint_c, ramp=ramp)

    def _effect(self, job, elapsed_s, error):
        if not self.official_ops:
            self._access_open = False
            self._door_events[-1]["closed_s"] = self._time_s
            self._recover_temperature(air_temperature(self._chamber, self._time_s))
        if error:
            return None, {}
        slot = job["parameters"]["slot"]
        if job["command"] == "store":
            self._slots[slot] = _StoredPlate(self._plate, self._time_s)
            self._plate = None
        else:
            self._plate = self._slots[slot].plate
            self._slots[slot] = None
        return {"slot": slot, "plate_id": job["plate_id"]}, {}
