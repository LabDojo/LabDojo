"""PyLabRobot 0.2.2 simulation adapter, single-channel liquid handler and OD reader."""
import asyncio
from contextlib import contextmanager, redirect_stdout
from importlib.metadata import version
from io import StringIO

if version("pylabrobot") != "0.2.2":
    raise ValueError("This simulation adapter requires pylabrobot==0.2.2")

from pylabrobot.liquid_handling import LiquidHandler, LiquidHandlerChatterboxBackend
from pylabrobot.liquid_handling.standard import Mix
from pylabrobot.plate_reading import PlateReader, PlateReaderChatterboxBackend
from pylabrobot.resources import (
    Container, Coordinate, Resource, cor_96_wellplate_360uL_Fb, hamilton_96_tiprack_300uL,
    does_tip_tracking, does_volume_tracking, set_tip_tracking, set_volume_tracking,
)
from pylabrobot.resources.hamilton import STARLetDeck
from labdojo.simulator.transfer_execution import DispenseInterrupted


@contextmanager
def tracking():
    # PLR 0.2.2 tracking switches are process-wide. The stdio server is sequential.
    tips, volumes = does_tip_tracking(), does_volume_tracking()
    set_tip_tracking(True)
    set_volume_tracking(True)
    try:
        with redirect_stdout(StringIO()):
            yield
    finally:
        set_tip_tracking(tips)
        set_volume_tracking(volumes)


class DyeLiquidHandler(LiquidHandlerChatterboxBackend):
    async def dispense(self, ops, use_channels, interrupt=False):
        if interrupt:
            # PLR rolls back its pending dispense while retaining the committed aspiration.
            raise DispenseInterrupted("Dispense interrupted after aspiration; inspect the loaded tip")
        await super().dispense(ops, use_channels)


class DyeReader(PlateReaderChatterboxBackend):
    async def read_absorbance(self, plate, wells, wavelength, measure, clock):
        rows = [measure(well.get_identifier(), wavelength) for well in wells]
        data = [[None] * plate.num_items_x for _ in range(plate.num_items_y)]
        for well, row in zip(wells, rows, strict=True):
            data[well.get_row()][well.get_column()] = row["absorbance_od"]
        return [{"wavelength": wavelength, "data": data, "time": clock, "rows": rows}]


class PLRDevices:
    def __init__(self, cell):
        self.deck = STARLetDeck()
        self.handler = LiquidHandler(DyeLiquidHandler(num_channels=1), self.deck)
        self.plate = cor_96_wellplate_360uL_Fb(name=cell.plate.id)
        self.rack = hamilton_96_tiprack_300uL(name="tips")
        self.deck.assign_child_resource(self.rack, location=Coordinate(100, 100, 100))
        self.reader = PlateReader("reader", 160, 160, 80, DyeReader())
        self.deck.assign_child_resource(self.reader, location=Coordinate(550, 100, 100))
        self.ports = {}
        self.pipette_ports = set()
        for index, (name, port) in enumerate(cell.ports.items()):
            if port.get("device") in cell.readers:
                holder = self.reader
            else:
                holder = Resource(name=name, size_x=140, size_y=95, size_z=10)
                # Logical slots on the virtual PLR deck. World-space routes belong to the workcell.
                self.deck.assign_child_resource(holder, location=Coordinate(120 + 145 * index, 350, 0))
                if port.get("asset_port") == "destination":
                    self.pipette_ports.add(holder.name)
            self.ports[name] = holder
        self.arrive(cell.location)
        self.stocks = {}
        self.tips_used = 0
        with tracking():
            for i, (name, volume) in enumerate(cell.stock_volumes.items()):
                stock = Container(f"stock_{name}", 20, 20, 50, max_volume=max(1, volume),
                                  material_z_thickness=1)
                self.deck.assign_child_resource(stock, location=Coordinate(60 + i * 30, 280, 100))
                stock.tracker.set_volume(volume)
                self.stocks[name] = stock
            for name, volume in cell.public_well_volumes().items():
                self.plate.get_well(name).set_volume(volume)
            asyncio.run(self.handler.setup())
            asyncio.run(self.reader.setup())

    def check_tips(self, count):
        if self.tips_used + count > self.rack.num_items:
            raise ValueError("PLR tip rack exhausted")

    def arrive(self, port):
        self.ports[port].assign_child_resource(self.plate, location=Coordinate.zero())

    def aspirate(self, transfer):
        command, knobs = transfer.command, transfer.knobs
        if self.plate.parent is None or self.plate.parent.name not in self.pipette_ports:
            raise ValueError("PLR plate is not on the liquid handler")
        source = (self.stocks[command["stock"]] if "stock" in command
                  else self.plate.get_well(command["source_well"]))
        with tracking():
            if knobs["tip"] == "new":
                if self.handler.head[0].has_tip:
                    asyncio.run(self.handler.discard_tips())
                asyncio.run(self.handler.pick_up_tips([self.rack.get_item(self.tips_used)]))
                self.tips_used += 1
            asyncio.run(self.handler.aspirate([source], vols=[command["volume_ul"]],
                        offsets=[Coordinate(0, 0, knobs["aspirate_height_mm"])],
                        flow_rates=[knobs["aspirate_flow_ul_s"]]))

    def discard(self):
        with tracking():
            asyncio.run(self.handler.discard_tips())

    def dispense(self, transfer, interrupt=False):
        command, knobs = transfer.command, transfer.knobs
        mix = knobs["mix"]
        mixing = ([Mix(volume=mix["volume_ul"], repetitions=mix["repetitions"],
                       flow_rate=knobs["dispense_flow_ul_s"])] if mix["repetitions"] else None)
        with tracking():
            asyncio.run(self.handler.dispense(self.plate[command["well"]], vols=[command["volume_ul"]],
                        offsets=[Coordinate(0, 0, knobs["dispense_height_mm"])],
                        flow_rates=[knobs["dispense_flow_ul_s"]], mix=mixing, interrupt=interrupt))

    def measure(self, reader, wells, wavelength):
        if self.plate.parent is not self.reader:
            raise ValueError("PLR reader has not received the sample plate")
        with tracking():
            result = asyncio.run(self.reader.read_absorbance(wavelength,
                wells=[self.plate.get_well(name) for name in wells], use_new_return_type=True,
                measure=reader._measure, clock=reader._time_s))
        return result[0]["rows"]


class FlexLiquidHandler:
    """Opt-in official_ops simulator kernel for the Opentrons Flex main liquid handler."""

    key = "liquid_handler"
    faults = ("gantry_fault",)
    official_ops = False

    def __init__(self, device_id="liquid_handler", *, seed=0, tips_remaining=96, door_open=False,
                 official_ops=False, faults=None):
        self.id = device_id
        self._state = "idle"
        self._time_s = 0.0
        self._jobs = {}
        self._truth = {}
        self._active = None
        self._faults = dict(faults or {})
        if official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            self.official_ops = True
            self._ops = _ops.flex_init_state(seed, device_id, tips_remaining=tips_remaining, door_open=door_open)

    def inspect(self):
        view = {"device_id": self.id, "asset": self.key, "state": self._state,
                "time_s": self._time_s, "active_job": self._active}
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            view["official_ops"] = _ops.flex_public_state(self._ops)
        return view

    def truth(self):
        out = {"jobs": {k: dict(v) for k, v in self._truth.items()}}
        if self.official_ops:
            from labdojo.simulator import plate_official_ops as _ops
            out["official_ops"] = _ops.flex_hidden_state(self._ops)
        return out

    def job_result(self, job_id):
        if job_id not in self._jobs:
            raise ValueError(f"Unknown job: {job_id}")
        from copy import deepcopy
        return deepcopy(self._jobs[job_id])

    def inject_fault(self, name, *, job_number=None):
        if name not in self.faults:
            raise ValueError(f"liquid_handler has no fault {name!r}")
        number = len(self._jobs) + 1 if job_number is None else job_number
        if type(number) is not int or number <= len(self._jobs):
            raise ValueError("Faults can only be armed for future jobs")
        self._faults[number] = name

    def recover(self):
        if self._state != "faulted":
            raise ValueError(f"recover is unavailable while {self.id} is {self._state}")
        self._state = "idle"
        return self.inspect()

    def _start_job(self, command, now_s, duration_s, parameters):
        number = len(self._jobs) + 1
        job_id = f"liquid_handler-{number}"
        fault = self._faults.pop(number, None)
        fault_s = (now_s + 0.5 * duration_s) if fault is not None else None
        self._time_s = now_s
        self._jobs[job_id] = {"job_id": job_id, "command": command, "status": "running",
                              "parameters": dict(parameters), "started_s": now_s,
                              "expected_finish_s": now_s + duration_s}
        self._truth[job_id] = {"fault": fault, "fault_s": fault_s}
        self._active = job_id
        self._state = "running"
        return job_id

    def advance_to(self, now_s):
        from labdojo.simulator import plate_official_ops as _ops
        now = _ops._check_time_monotonic(self._time_s, now_s)
        self._time_s = now
        if self._active is not None:
            job = self._jobs[self._active]
            truth = self._truth[self._active]
            end_s = truth["fault_s"] if truth["fault_s"] is not None else job["expected_finish_s"]
            if now >= end_s:
                _ops.flex_settle_job(self, job, end_s, cancelled=False, error=truth["fault"])
        return self.inspect()

    def cancel(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        _ops.require_official_enabled(self.id, bool(self.official_ops))
        now = _ops._check_time_monotonic(self._time_s, now_s)
        if self._state != "running" or self._active is None:
            raise _ops._err("CommandRejected", f"{self.id} has no running job to cancel", "start a job first")
        job = self._jobs[self._active]
        if now >= job["expected_finish_s"]:
            self.advance_to(now)
            return self.job_result(job["job_id"])
        self._time_s = now
        _ops.flex_settle_job(self, job, now, cancelled=True)
        return self.job_result(job["job_id"])

    def open_door(self):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_open_door(self)

    def close_door(self):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_close_door(self)

    def home_gantry(self, *, duration_s=20.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_start_home_gantry(self, duration_s=duration_s, now_s=now_s)

    def verify_deck_calibration(self, *, duration_s=30.0, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_start_deck_cal(self, duration_s=duration_s, now_s=now_s)

    def pick_up_tip(self, *, tip_rack=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_pick_up_tip(self, tip_rack=tip_rack)

    def drop_tip(self):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_drop_tip(self)

    def standby(self, *, now_s=None):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_standby(self, now_s=now_s)

    def transfer(self, plate, source_well, dest_well, volume_ul, *, liquid_class="aqueous",
                 pre_wetting=False, viscous=False, tip_policy="mounted"):
        from labdojo.simulator import plate_official_ops as _ops
        return _ops.flex_transfer(self, plate, source_well, dest_well, volume_ul,
                                  liquid_class=liquid_class, pre_wetting=pre_wetting,
                                  viscous=viscous, tip_policy=tip_policy)
