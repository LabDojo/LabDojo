"""Typed carrier handoffs for a simulated SEC, BLI and nanoDSF standard-sample run."""

import argparse
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from labdojo.paths import WORKCELLS
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator import liquid_model
from labdojo.simulator.plate_devices import load_catalog
from labdojo.simulator.protein_characterization import BLI, CapillaryLid, LARGE, SMALL, STANDARDS, SEC, NanoDSF
from labdojo.simulator.run_workcell import load_toml
from labdojo.simulator import sample_state


LAYOUT = WORKCELLS / "protein-pipeline" / "layout.toml"
MODELS = {"sec": SEC, "bli": BLI, "panta": NanoDSF}
SEATS = {
    "sec.inlet": ("sec", "load_plate", "unload_plate"),
    "sec.cassette": ("sec", "load_fractions", "unload_fractions"),
    "bli.nest": ("bli", "load_plate", "unload_plate"),
    "panta.drawer": ("panta", "load_plate", "unload_plate"),
    "panta.lid": ("panta", "load_lid", "unload_lid"),
}
FORMATS = {
    "stock": ("microplate_96", 2000), "vial": ("sample_vial", 1000),
    "fractions": ("deepwell_96", 2000), "assay": ("microplate_96", 300),
    "rai_plate": ("microplate_384", 150), "chip": ("capillary_chip_24", 10),
}


class ProteinPipeline:
    """One bench, with typed labware and the same executor for fixed and agent-led runs."""

    assay_fractions = tuple(f"A{i}" for i in range(1, 13))

    def __init__(self, *, seed=0, layout=LAYOUT, early_peak=False, fault=None):
        self.layout = load_toml(Path(layout))
        if self.layout["schema_version"] != 1:
            raise ValueError("Unsupported protein pipeline layout version")
        self.ports = self.layout["ports"]
        self.catalog = load_catalog()
        self.demo = self.layout["demo"]
        routing = self.layout["routing"]
        self.routes = {(source, target): (mover, routing[f"{mover}_seconds"])
                       for mover in ("arm", "operator") for source, target in routing[f"{mover}_links"]}
        self.devices = {}
        for key, model in MODELS.items():
            asset = self.catalog[self.layout["devices"][key]["asset"]]
            self.devices[key] = model(asset, {"id": key}, seed=f"{seed}:{key}",
                                      faults={1: "readout_failed"} if key == fault else None)

        known = self.demo["standard_ng"]
        small, large = known["small"], known["large"]
        if early_peak:
            small, large = 10.0, small + large - 10.0
        stock = {"A1": Well(500.0, 0.0, components={SMALL: small, LARGE: large}),
                 "A2": Well(500.0, 0.0)}
        self.carriers = {name: Plate(name, kind, 32.0, capacity, {}, stock if name == "stock" else {})
                         for name, (kind, capacity) in FORMATS.items()}
        self.carriers["lid"] = CapillaryLid("lid")
        self.locations = dict(self.demo["initial"])
        self.rai_tilted = False
        if (set(self.locations) != self.carriers.keys() or len(set(self.locations.values())) != len(self.locations)
                or any(self.carriers[name].format not in self.ports[port]["accepts"]
                       or port in SEATS for name, port in self.locations.items())):
            raise ValueError("Incompatible or occupied starting labware positions")

        self.time_s = 0.0
        self.phase = "setup"
        self.events = []
        self.jobs = {}
        self.decisions = []
        self.transfers = []
        self.assays = 0
        self.fraction = None
        # The unified instrument layer (device_commands.CarrierLayer): measurements run through it, and the MCP
        # entry point offers it to agents (describe_instruments, instrument_command, instrument_manual).
        from labdojo.simulator.device_commands import CarrierLayer

        self.layer = CarrierLayer(self)

    def describe(self):
        devices = {
            key: spec | {"view": self.catalog[spec["asset"]]["view"]}
            for key, spec in self.layout["devices"].items()
        }
        return {"id": self.layout["id"], "devices": devices, "ports": self.ports,
                "carrier_formats": {key: carrier.format for key, carrier in self.carriers.items()},
                "carrier_models": self.layout["carrier_models"]}

    def inspect(self):
        return {"phase": self.phase, "time_s": self.time_s, "locations": dict(self.locations),
                "rai_tilted": self.rai_tilted,
                "devices": {name: device.inspect() for name, device in self.devices.items()},
                "jobs": {name: job["status"] for name, job in self.jobs.items()},
                "fraction": self.fraction}

    def frame(self, event, device=None, *, job=None, transfer=None, **detail):
        snapshot = {"event": event, "time_s": self.time_s, "active_device": device,
                    "rai_tilted": self.rai_tilted,
                    "plate_id": transfer["carrier"] if transfer is not None else None,
                    "plate_location": None, "transfer": transfer,
                    "carrier_locations": dict(self.locations), "readers": {
                        key: item.inspect() for key, item in self.devices.items()}, **detail}
        if job is not None:
            snapshot["job_id"] = job["job_id"]
        self.events.append(snapshot)
        return snapshot, job

    def _access(self, name, opened):
        device = self.devices[name]
        device.advance_to(self.time_s)
        command, event = ("open_tray", "access_opened") if opened else ("close_tray", "access_closed")
        getattr(device, command)()
        yield self.frame(event, name)

    def _cassette(self, extended):
        device = self.devices["sec"]
        if extended:
            device.extend_cassette()
        else:
            device.retract_cassette()
        yield self.frame("cassette_extended" if extended else "cassette_retracted", "sec")

    def _tilt(self, raised):
        if self.locations["rai_plate"] != "rai.tilt":
            raise ValueError("Seat the 384-well plate before rotating the cradle")
        self.rai_tilted = raised
        yield self.frame("cradle_raised" if raised else "cradle_lowered", "rai")

    def _move(self, name, target):
        carrier = self.carriers[name]
        source = self.locations[name]
        if ((source, target) not in self.routes or target in self.locations.values()
                or carrier.format not in self.ports[target]["accepts"]):
            raise ValueError(f"Illegal transfer for {name}: {source} -> {target}")
        for port in (source, target):
            if port in SEATS:
                instrument = self.devices[SEATS[port][0]]
                view = instrument.inspect()
                if view["state"] != "idle" or not view["tray_open"]:
                    raise ValueError(f"Open the idle station before moving {name} at {port}")
                if port == "sec.cassette" and not view["cassette_extended"]:
                    raise ValueError("Extend the cassette tray before accessing its seat")
                if port == "panta.lid" and not view["plate_id"]:
                    raise ValueError("Load the capillary chip before carrying its lid")
        if "rai.tilt" in (source, target) and self.rai_tilted:
            raise ValueError("Lower the cradle before moving the plate")
        mover, duration = self.routes[source, target]
        source_port, target_port = self.ports[source], self.ports[target]
        start = source_port.get("entry_m", source_port["position_m"])
        end = target_port.get("entry_m", target_port["position_m"])
        waypoints = []
        if mover == "arm" or "sec.cassette" in (source, target):
            clearance = max(start[1], end[1]) + self.layout["routing"]["arm_clearance_m"]
            if "entry_m" in source_port:
                waypoints.append(start)
            waypoints.extend([[start[0], clearance, start[2]], [end[0], clearance, end[2]]])
            if "entry_m" in target_port:
                waypoints.append(end)
        if source in SEATS:
            machine, _, unload = SEATS[source]
            if getattr(self.devices[machine], unload)() is not carrier:
                raise RuntimeError("Instrument and carrier ledger disagree")
        del self.locations[name]
        route = {"source": source, "target": target, "carrier": name, "mover": mover,
                 "waypoints_m": waypoints, "duration_s": duration}
        yield self.frame("transfer_started", mover, transfer=route)
        self.time_s += duration
        if target in SEATS:
            machine, load, _ = SEATS[target]
            getattr(self.devices[machine], load)(carrier)
        self.locations[name] = target
        yield self.frame("transfer_completed", mover, carrier=name, source=source, target=target)

    def _aliquot(self, source, source_well, target, dest_well, volume, *, actor="flex"):
        giver, receiver = self.carriers[source], self.carriers[target]
        src, dst = giver.wells[source_well], receiver.wells.get(dest_well, Well(0.0, 0.0))
        if volume <= 0 or volume > src.volume_ul or dst.volume_ul + volume > receiver.well_capacity_ul:
            raise ValueError("Aliquot exceeds available liquid or destination capacity")
        if actor == "flex":
            if any(self.ports[self.locations[name]].get("device") != "flex" for name in (source, target)):
                raise ValueError("Flex aliquots require both carriers on its deck")
            limits = self.catalog["liquid_handler"]["parameters"]
            knobs = liquid_model.validate_knobs({"tip": "new"}, min_transfer_ul=limits["min_transfer_ul"],
                                                tip_capacity_ul=limits["tip_capacity_ul"])
            if not limits["min_transfer_ul"] <= volume <= min(limits["tip_capacity_ul"], limits["max_transfer_ul"]):
                raise ValueError("Aliquot exceeds the simulated Flex channel limits")
            move = liquid_model.transfer(src, dst, None, volume, knobs, liquid_model.IDEAL,
                                          well_area_mm2=giver.well_area_mm2, event_key=len(self.transfers))
            new_src, new_dst, duration = move.source, move.dest, move.elapsed_s
        else:
            if (self.locations[source] != "rai.tilt" or self.locations[target] != "rai.chip_load"
                    or not self.rai_tilted or dst.volume_ul):
                raise ValueError("RA-I loading requires the plate at the tilting unit and an empty chip slot")
            kept, moved = sample_state.split(src.components, volume / src.volume_ul)
            new_src = replace(src, volume_ul=src.volume_ul - volume, components=kept)
            new_dst = Well(volume, 0.0, components=moved)
            duration = self.demo["chip_loading_seconds"]
        giver.wells[source_well], receiver.wells[dest_well] = new_src, new_dst
        self.time_s += duration
        record = {"source_carrier": source, "source_well": source_well, "target_carrier": target,
                  "target_well": dest_well, "volume_ul": volume}
        self.transfers.append(record)
        event = "pipette_completed" if actor == "flex" else "chip_filled"
        yield self.frame(event, actor, aliquot=record)

    # Arguments of each instrument's start command on the instrument layer, in the order _measure receives them.
    MEASURE_ARGUMENTS = {"sec": (), "bli": ("well", "reference"), "panta": ("wells",)}

    def _measure(self, key, *arguments, method=None):
        """One measurement through the instrument layer: the start command, then wait until the job ends.

        method: the instrument's method arguments (device_commands.METHOD_ARGUMENTS of its start command), passed
        to the start command with the positions the stage chose; without them the start command is as before."""
        instrument = self.devices[key]
        if method and key not in self.layer.devices:
            raise ValueError(f"The {key} instrument of this pipeline takes no method arguments")
        if key in self.layer.devices:
            values = {name: list(value) if isinstance(value, tuple) else value
                      for name, value in zip(self.MEASURE_ARGUMENTS[key], arguments, strict=True)}
            if method:
                values |= self._method_arguments(key, method)
            job_id = self.layer.call(key, instrument.command, values)["job_id"]
        else:
            # A subclass instrument with its own method (active_yield, qualified_yield): called directly, as before.
            job_id = getattr(instrument, instrument.command)(*arguments, now_s=self.time_s)
        job = instrument.job_result(job_id) | {"station": key}
        yield self.frame("measurement_started", key, job=job)
        if key in self.layer.devices:
            self.layer.call(key, "wait")
        else:
            instrument.advance_to(job["expected_finish_s"])
        job = instrument.job_result(job_id) | {"station": key}
        self.time_s = job["finished_s"]
        self.jobs[key] = job
        if job["status"] == "completed":
            yield self.frame("measurement_completed", key, job=job)
        else:
            self.phase = "failed"
            yield self.frame("measurement_failed", key, job=job)
            yield self.frame("workflow_halted", key, reason=job["error"])

    def _method_arguments(self, key, method):
        """The method arguments of a stage: only names of the instrument's METHOD_ARGUMENTS (the stage places the
        carriers and chooses the wells itself); the instrument layer checks their values."""
        from labdojo.simulator.device_commands import METHOD_ARGUMENTS, ValidationError

        allowed = METHOD_ARGUMENTS[self.devices[key].command]
        if not isinstance(method, dict):
            raise ValidationError("method", "method arguments must be an object", f"give some of {', '.join(allowed)}")
        for name in method:
            if name not in allowed:
                raise ValidationError(name, f"unknown method argument {name!r}", f"use only {', '.join(allowed)}")
        return deepcopy(method)

    def _rehearse(self, stage, method):
        """With method arguments, run the stage once on a copy of the workcell, so that an argument the instrument
        refuses (a SiLA 2 ValidationError) is reported before any liquid or carrier moves. Without them, nothing."""
        if method:
            for _ in stage(deepcopy(self)):
                pass

    def run_sec(self, method=None):
        """Stage: prepare the SEC vial, run SEC (method: run_sec method arguments) and return the fractions."""
        self._require_phase("setup")
        self._rehearse(lambda cell: cell._run_sec_stage(method), method)
        yield from self._run_sec_stage(method)

    def _run_sec_stage(self, method):
        yield from self._aliquot("stock", "A1", "vial", "A1", self.demo["sec_prep_ul"])
        yield from self._run_sec_vial(method)

    def _run_sec_vial(self, method=None):
        yield from self._access("sec", True)
        yield from self._move("vial", "sec.inlet")
        yield from self._cassette(True)
        yield from self._move("fractions", "sec.cassette")
        yield from self._cassette(False)
        yield from self._access("sec", False)
        yield from self._measure("sec", method=method)
        if self.phase == "failed":
            return
        yield from self._access("sec", True)
        yield from self._cassette(True)
        yield from self._move("fractions", "f9.dock")
        yield from self._cassette(False)
        yield from self._access("sec", False)
        yield from self._move("fractions", "flex.d3")
        self.phase = "sec_ready"

    def assay(self, fraction, share):
        self._require_phase("sec_ready")
        if share not in (0.25, 0.5, 1.0) or isinstance(share, bool):
            raise ValueError("Choose an allowed sample share")
        fraction_well = self.carriers["fractions"].wells.get(fraction)
        if fraction not in self.assay_fractions or not fraction_well or fraction_well.volume_ul < 200.0 * share:
            raise ValueError("Unavailable fraction aliquot")
        index = self.assays + 1
        signal, blank = f"A{index}", f"B{index}"
        yield from self._aliquot("fractions", fraction, "assay", signal, 200.0 * share)
        if share < 1.0:
            yield from self._aliquot("stock", "A2", "assay", signal, 200.0 * (1 - share))
        yield from self._aliquot("stock", "A2", "assay", blank, 200.0)
        yield from self._access("bli", True)
        yield from self._move("assay", "bli.nest")
        yield from self._access("bli", False)
        yield from self._measure("bli", signal, blank)
        if self.phase == "failed":
            return
        yield from self._access("bli", True)
        yield from self._move("assay", "flex.bli")
        yield from self._access("bli", False)
        self.assays = index

    def run_bli(self, fraction, method=None):
        """Stage: aliquot the fraction and a blank, run BLI (method: run_bli method arguments)."""
        self._require_phase("sec_ready")
        if fraction not in {row["well"] for row in self.jobs["sec"]["result"]["fractions"]}:
            raise ValueError("Select a reported SEC fraction")
        self._rehearse(lambda cell: cell._run_bli_stage(fraction, method), method)
        yield from self._run_bli_stage(fraction, method)

    def _run_bli_stage(self, fraction, method):
        self.fraction = fraction
        volume = self.demo["bli_aliquot_ul"]
        yield from self._aliquot("fractions", fraction, "assay", "A1", volume)
        yield from self._aliquot("stock", "A2", "assay", "A2", volume)
        yield from self._access("bli", True)
        yield from self._move("assay", "bli.nest")
        yield from self._access("bli", False)
        yield from self._measure("bli", "A1", "A2", method=method)
        if self.phase == "failed":
            return
        yield from self._access("bli", True)
        yield from self._move("assay", "flex.bli")
        yield from self._access("bli", False)
        self.phase = "bli_ready"

    def run_nanodsf(self, method=None):
        """Stage: load the chip through the RA-I handoff and run nanoDSF (method: run_nanodsf method arguments)."""
        self._require_phase("bli_ready")
        self._rehearse(lambda cell: cell._run_nanodsf_stage(method), method)
        yield from self._run_nanodsf_stage(method)

    def _run_nanodsf_stage(self, method):
        yield from self._load_panta("assay")
        yield from self._measure("panta", ("A1",), method=method)
        if self.phase != "failed":
            self.phase = "completed"
            yield self.frame("workflow_completed")

    def _load_panta(self, from_carrier):
        yield from self._aliquot(from_carrier, "A1", "rai_plate", "A1", self.demo["rai_aliquot_ul"])
        yield from self._move("rai_plate", "rai.storage")
        yield from self._move("rai_plate", "rai.tilt")
        yield from self._tilt(True)
        yield from self._move("chip", "rai.chip_load")
        yield from self._aliquot("rai_plate", "A1", "chip", "A1", self.demo["chip_aliquot_ul"], actor="rai")
        yield from self._access("panta", True)
        yield from self._move("chip", "panta.drawer")
        yield from self._move("lid", "panta.lid")
        yield self.frame("chip_lid_seated", "rai")
        yield from self._access("panta", False)
        yield from self._tilt(False)
        yield from self._move("rai_plate", "rai.storage")

    def review(self, reason):
        self._require_phase("bli_ready")
        self.phase = "review"
        yield self.frame("workflow_halted", "agent", reason=reason)

    def _require_phase(self, ready):
        if self.phase != ready:
            raise ValueError(f"Stage requires {ready}; current state is {self.phase}")

    def results(self, station):
        if station not in self.jobs:
            raise ValueError(f"No completed or failed {station} job")
        return self.jobs[station]

    def summary(self):
        totals = {name: sum(well.amount(name) for plate in self.carriers.values()
                            if isinstance(plate, Plate) for well in plate.wells.values())
                  for name in STANDARDS}
        waste = {}
        if "sec" in self.jobs:
            waste = self.devices["sec"].truth()["jobs"][self.jobs["sec"]["job_id"]].get("waste_ng", {})
        return {"state": self.inspect(), "timeline": self.events, "results": self.jobs,
                "decisions": self.decisions, "aliquots": self.transfers,
                "evaluator": {"remaining_ng": totals, "sec_waste_ng": waste}}


class CharacterizationAgent:
    """Run from public traces and make one bounded follow-up decision on the synthetic sample."""

    @staticmethod
    def select_fraction(job):
        result = job["result"]
        trace = result["curves"][0]
        samples = list(zip(trace["x"], trace["y"], strict=True))
        scores = {row["well"]: sum(y for x, y in samples if row["start_ml"] <= x < row["end_ml"])
                  for row in result["fractions"]}
        return max(scores, key=scores.__getitem__)

    @staticmethod
    def corrected_response(job):
        result = job["result"]
        curve = result["curves"][-1]
        start = next(phase["start_s"] for phase in result["phases"] if phase["label"] == "解离")
        return curve["y"][curve["x"].index(start)]

    def run(self, cell):
        yield from cell.run_sec()
        if cell.phase != "sec_ready":
            return
        sec = cell.results("sec")
        fraction = self.select_fraction(sec)
        decision = {"job_id": sec["job_id"], "fraction": fraction,
                    "reason": "按实测 UV 曲线选择信号积分最高的馏分"}
        cell.decisions.append(decision)
        yield cell.frame("agent_decision", "agent", decision=decision)
        yield from cell.run_bli(fraction)
        if cell.phase != "bli_ready":
            return
        bli = cell.results("bli")
        response = self.corrected_response(bli)
        follow_up = response >= cell.demo["minimum_corrected_nm"]
        decision = {"job_id": bli["job_id"], "response_nm": response,
                    "reason": "参比校正信号达标，送 nanoDSF" if follow_up else "参比校正信号不足，留样复核"}
        cell.decisions.append(decision)
        yield cell.frame("agent_decision", "agent", decision=decision)
        if follow_up:
            yield from cell.run_nanodsf()
        else:
            yield from cell.review(decision["reason"])


def pipeline_steps(cell, policy="fixed"):
    yield cell.frame("workflow_ready")
    if policy == "agent":
        yield from CharacterizationAgent().run(cell)
        return
    yield from cell.run_sec()
    if cell.phase == "sec_ready":
        yield from cell.run_bli(cell.demo["fixed_fraction"])
    if cell.phase == "bli_ready":
        yield from cell.run_nanodsf()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", choices=("fixed", "agent"), default="fixed")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--early-peak", action="store_true")
    parser.add_argument("--fault", choices=MODELS)
    args = parser.parse_args()
    cell = ProteinPipeline(seed=args.seed, early_peak=args.early_peak, fault=args.fault)
    for _ in pipeline_steps(cell, args.policy):
        pass
    print(json.dumps(cell.summary(), ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
