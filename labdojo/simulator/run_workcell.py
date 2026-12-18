"""Run a configured workcell with a discrete or integrated simulation clock."""

import argparse
from copy import deepcopy
from dataclasses import replace
from functools import partial
from heapq import heappop, heappush
import json
from math import isfinite
from pathlib import Path
from random import Random
import tomllib
from types import MappingProxyType

from labdojo.paths import WORKCELLS
from labdojo.simulator.absorbance_reader import (READ_OPTIONS, ROOT, WELL_ID, AbsorbanceReader, Plate, Well, fluorescence_steps,
                               read_steps)
from labdojo.simulator.arm_motion import Box, GEOMETRIES, MotionBlocked, PreciseFlexMotion, transfer_commands
from labdojo.simulator.plate_devices import PlateShaker, device_types, evaporate, splash_threshold_rpm
from labdojo.simulator.synthetic_assay import SyntheticAssayStation
from labdojo.simulator import liquid_model
from labdojo.simulator import lineage
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types
from labdojo.simulator.transfer_execution import SettledTransfer, Transfer, TransferExecution, settle_transfer_wells


# Devices whose own jobs already apply chamber evaporation.
CHAMBER_DEVICES = {"incubated_shaker", "plate_incubator"}
# "tray": the front access of the protein instruments (CharacterizationDevice), so a layout can place them.
ACCESS_FLAGS = ("hood", "lid", "door", "tray")
# Automatic transport (Workcell.execute_steps): what a workflow step needs at the port it names.
# Liquid handler and reader steps need a port of a device with the capability, bound to this asset port.
STATION_STEPS = {"pipette": ("pipette", "destination"), "read_absorbance": ("read_absorbance", "tray"),
                 "read_fluorescence": ("read_fluorescence", "tray")}
# Plate-device jobs need a plate-device port whose device has the capability.
DEVICE_JOB_STEPS = {"run_assay": "run_assay", "shake_plate": "shake_plate", "incubate_plate": "incubate_plate", "centrifuge_plate": "spin_plate",
                    "seal_plate": "seal_plate", "peel_plate": "peel_plate", "wash_plate": "wash_plate", "capture_rgb": "capture_rgb",
                    "measure_uv": "measure_uv", "blank_uv": "blank_uv", "run_qpcr": "run_qpcr"}
# Agent-facing plate-device actions and every capability a device needs to run one (Workcell.device_port).
ACTION_CAPABILITIES = {"seal_plate": ("seal_plate",), "peel_plate": ("peel_plate",), "shake_plate": ("shake_plate",),
                       "heated_shake": ("shake_plate", "heat_plate"), "incubate_plate": ("incubate_plate",),
                       "centrifuge_plate": ("spin_plate",), "wash_plate": ("wash_plate",), "capture_rgb": ("capture_rgb",)}
CONSUMABLE_FIELDS = ("format", "well_area_mm2", "well_capacity_ul", "plate_type")


DEFAULT_LAYOUT = WORKCELLS / "pipeline" / "layout.toml"
DEFAULT_WORKFLOW = ROOT / "examples" / "minimal_workflow.toml"
_NATIVE_TIP_LOCATION = ("native-tip", "mounted")
# Open CLARIOstar carrier components in scene axes relative to the model origin.
# Individual boxes leave the seat cavity and space above the low rims open.
CLARIOSTAR_OPEN_TRAY_BOXES_M = (
    ("floor", (-.17688, .061, .31652), (-.03312, .066, .418)),
    ("front rim", (-.17688, .066, .412), (-.03312, .074, .418)),
    ("left rim", (-.17688, .066, .31652), (-.17088, .074, .418)),
    ("right rim", (-.03912, .066, .31652), (-.03312, .074, .418)),
    ("tongue", (-.150, .0565, .233), (-.060, .0625, .32726)),
)


def load_toml(path):
    with path.open("rb") as file:
        return tomllib.load(file)


def number(value, name, *, minimum=0):
    if type(value) not in (int, float) or not isfinite(value) or value < minimum:
        raise ValueError(f"Invalid {name}: {value!r}")
    return value


def duration(value):
    if number(value, "duration_s") == 0:
        raise ValueError("duration_s must be positive")
    return value


def position(values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError(f"Expected a three-coordinate position: {values!r}")
    for value in values:
        number(value, "position coordinate", minimum=-float("inf"))


def _validate_steps(steps):
    if not isinstance(steps, list):
        raise ValueError("Workflow steps must be a list")
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise ValueError(f"Workflow step {index} must be a table")


def _liquid_amounts(volume_ul=0.0, dye_nmol=0.0, components=None):
    amounts = {"volume_ul": volume_ul, "dye_nmol": dye_nmol}
    if components:
        amounts["components"] = {name: item.amount for name, item in components.items()}
    return amounts


def _well_amounts(well):
    return _liquid_amounts(well.volume_ul, well.dye_nmol, well.components) if well else _liquid_amounts()


def _tip_amounts(tip):
    return _liquid_amounts(tip.film_ul, tip.film_dye_nmol, tip.film_components) if tip else _liquid_amounts()


def _liquid_difference(after, before):
    difference = {key: after[key] - before[key] for key in ("volume_ul", "dye_nmol")}
    new, old = after.get("components", {}), before.get("components", {})
    if new or old:
        difference["components"] = {name: new.get(name, 0.0) - old.get(name, 0.0)
                                    for name in sorted(new.keys() | old.keys())}
    return difference


class Workcell:
    EXTRA_DEVICE_TYPES = {}
    extra_plates = MappingProxyType({})
    extra_locations = MappingProxyType({})
    extra_nominal_ul = MappingProxyType({})
    seat_methods = MappingProxyType({})

    def __init__(self, catalog, layout, workflow, *, device_options=None):
        if any(type(spec["schema_version"]) is not int or spec["schema_version"] != 1
               for spec in (layout, workflow)):
            raise ValueError("Unsupported workcell or workflow schema version")
        _validate_steps(workflow["steps"])
        self.layout_id = layout["id"]
        self.workflow_id = workflow["id"]
        self.steps = workflow["steps"]
        initial = {name: Well(**liquid) for name, liquid in workflow.get("initial_wells", {}).items()}
        self.plate = Plate(wells=initial, **workflow["plate"])
        self.stocks = workflow.get("stocks", {})
        self.stock_volumes = {}
        for key, stock in self.stocks.items():
            self.stock_volumes[key] = number(stock["volume_ul"], f"{key} volume_ul")
            number(stock["dye_mM"], f"{key} dye_mM")
        self.actual_stock_volumes = self.stock_volumes.copy()

        self.devices = {}
        self.instrument_fidelity = {}
        self.readers = {}
        for device_id, instance in layout["devices"].items():
            asset = catalog[instance["asset"]]
            if "fidelity" in asset:
                self.instrument_fidelity[device_id] = dict(asset["fidelity"])
            position(instance["position_m"])
            self.devices[device_id] = {
                "asset": instance["asset"],
                "position_m": instance["position_m"],
                "view": asset["view"],
                "capabilities": asset["capabilities"],
                "parameters": asset["parameters"] | instance.get("parameters", {}),
            }
            if "read_absorbance" in asset["capabilities"]:
                optics = workflow.get("reader_optics", {}).get(device_id, {})
                self.readers[device_id] = AbsorbanceReader(
                    asset, {**instance, "id": device_id}, self.plate, seed=workflow["seed"], **optics,
                )

        # Shared plate-device behavior models and the assay station.
        self.plate_devices = {}
        self.assay_state = workflow.get("assay_state")
        types = device_types() | {SyntheticAssayStation.key: SyntheticAssayStation} | self.EXTRA_DEVICE_TYPES
        device_options = device_options or {}
        for device_id, instance in layout["devices"].items():
            asset_id = instance["asset"]
            device_type = types.get(asset_id)
            if device_type is None and asset_id == "centrifuge_5910ri" and instance.get("cli_enabled") is True:
                from labdojo.simulator.pellet_devices import Centrifuge5910Ri

                device_type = Centrifuge5910Ri
            if device_type is not None:
                faults = {int(number): name for number, name in instance.get("faults", {}).items()}
                self.plate_devices[device_id] = device_type(
                    catalog[asset_id], {**instance, "id": device_id},
                    seed=f"{workflow['seed']}:{device_id}", faults=faults, **device_options.get(device_id, {}),
                )
        # Optional bench environment. Without it the plate never evaporates outside a chamber.
        self.environment = workflow.get("environment")
        if self.environment is not None:
            number(self.environment["temperature_c"], "environment temperature_c", minimum=-20)
            if not 0 <= number(self.environment["relative_humidity"], "environment relative_humidity") <= 1:
                raise ValueError("environment relative_humidity must be between 0 and 1")
        self._environment_rng = Random(f"{workflow['seed']}:environment")
        self._settled_s = 0.0
        # Clock (fidelity plan 3.5). "discrete" (default) keeps the event clock: bench evaporation on settle,
        # chamber effects per device job. "integrated" adds sample_clock.IntegratedClock: time-dependent
        # processes run on fixed grids for every tracked plate, wherever it is.
        mode = workflow.get("clock", sample_clock.CLOCK_PARAMETERS["clock.mode_default"]["value"])
        if mode not in sample_clock.MODES:
            raise ValueError(f"clock must be one of {', '.join(sample_clock.MODES)}")
        if mode == "discrete" and workflow.get("extra_plates"):
            raise ValueError("extra plates need clock = 'integrated'")
        # Time model (stage M4): workflows that set time_model = 2 (integrated clock only) get the M4 processes;
        # without it the integrated clock is M1's (time model 1) bit for bit.
        model = workflow.get("time_model", sample_clock.M4_PARAMETERS["clock.time_model_default"]["value"])
        if type(model) is not int or model not in sample_clock.MODELS:
            raise ValueError("time_model must be integer 1 or 2")
        if model != 1 and mode != "integrated":
            raise ValueError("time_model 2 needs clock = 'integrated'")
        content_history = workflow.get("content_history", sample_clock.CLOCK_PARAMETERS["clock.content_history_default"]["value"])
        if mode == "discrete" and content_history not in sample_clock.CONTENT_HISTORIES:
            raise ValueError("content_history must be 'legacy' or 'event_settled'")
        if mode == "discrete" and content_history == "event_settled":
            raise ValueError("content_history 'event_settled' needs clock = 'integrated'")
        resuspension = workflow.get("inert_bead_resuspension", False)
        if type(resuspension) is not bool:
            raise ValueError("inert_bead_resuspension must be a boolean")
        if resuspension:
            if mode != "integrated":
                raise ValueError("inert_bead_resuspension requires an integrated clock")
            self._validate_inert_bead_workflow(workflow)
        inert_rcf = workflow.get("inert_bead_rcf", False)
        if type(inert_rcf) is not bool:
            raise ValueError("inert_bead_rcf must be a boolean")
        if inert_rcf:
            if mode != "integrated":
                raise ValueError("inert_bead_rcf requires an integrated clock")
            from labdojo.simulator.pellet_devices import Centrifuge5910Ri

            self._validate_inert_bead_workflow(workflow, device_type=Centrifuge5910Ri,
                                              option="inert_bead_rcf", device_label="5910 Ri")
        self.clock = (sample_clock.IntegratedClock(seed=workflow["seed"], model=model, content_history=content_history,
                                                   seal_factors=workflow.get("seal_factors"),
                                                   temperature_tau_s=workflow.get("plate_thermal_tau_s"),
                                                   inert_bead_resuspension=resuspension, inert_bead_rcf=inert_rcf)
                      if mode == "integrated" else None)
        if resuspension:
            initial_ul = sum(well.volume_ul for well in initial.values())
            self.clock.inert_bead_loading = sample_clock.InertBeadLoading(initial_ul, self.stock_volumes.copy())
        self.ambient = sample_clock.ambient_conditions(self.environment) if self.clock else None
        if model == 2 and self.environment is not None:
            # Liquids without a temperature are at room temperature, so every well is tracked.
            room = self.environment["temperature_c"]
            self.stocks = {key: stock if "temperature_c" in stock else stock | {"temperature_c": room}
                           for key, stock in self.stocks.items()}
            for name, well in self.plate.wells.items():
                if well.volume_ul > 0 and well.temperature_c is None:
                    self.plate.wells[name] = replace(well, temperature_c=room)
        # Optional layered dispensing: a subset of docs/evidence/liquid_error_model.md section 5.
        self.liquid = workflow.get("liquid", {})
        layered = self.liquid.get("dispense_inhomogeneity", 0.0)
        if not 0 <= number(layered, "liquid dispense_inhomogeneity") <= 1:
            raise ValueError("liquid dispense_inhomogeneity must be between 0 and 1")
        # Optional error model (liquid_model.py, docs/evidence/liquid_error_model.md). The machine
        # parameters are hidden truth; only the nominal ledger is public.
        self.error_model = self.liquid.get("model", "ideal") == "error"
        if self.liquid.get("model", "ideal") not in ("ideal", "error"):
            raise ValueError("liquid model must be 'ideal' or 'error'")
        if self.error_model:
            machine = self.liquid.get("machine", "mild")
            named = {"ideal": liquid_model.IDEAL, "verid_like": liquid_model.VERID_LIKE,
                     "agilent_like": liquid_model.AGILENT_LIKE}
            if isinstance(machine, dict):
                self.machine = machine
            elif machine in named:
                self.machine = named[machine]
            else:
                self.machine = liquid_model.sample_machine(workflow["seed"], None if machine == "random" else machine)
            self.tips_available = self.liquid.get("tips_available")
        self.tip = None
        self.tips_used = 0
        self.transfer_execution = None
        self.transfer_count = 0
        self.nominal_ul = {name: well.volume_ul for name, well in initial.items()}
        if extra := workflow.get("extra_plates"):
            self.extra_plates = {}
            self.extra_locations = {}
            self.extra_nominal_ul = {}
            declared_ids = {self.plate.id, *(entry["id"] for entry in extra)}
            for entry in extra:
                data = dict(entry)
                start_port = data.pop("start_port")
                pid = data["id"]
                if pid == self.plate.id or pid in self.extra_plates:
                    raise ValueError(f"Duplicate plate ID: {pid}")
                wells = {name: Well(**liquid) for name, liquid in data.pop("initial_wells", {}).items()}
                if model == 2 and self.environment is not None:
                    for name, well in wells.items():
                        if well.volume_ul > 0 and well.temperature_c is None:
                            wells[name] = replace(well, temperature_c=room)
                ref = data.pop("same_consumable_as", None)
                plate = Plate(wells=wells, **data)
                if "same_consumable_as" in entry:
                    if not isinstance(ref, str) or ref not in declared_ids:
                        raise ValueError(f"extra plate {pid}: same_consumable_as names unknown plate {ref}")
                    if ref != self.plate.id and ref not in self.extra_plates:
                        raise ValueError(f"extra plate {pid}: same_consumable_as must name an earlier plate")
                    reference = self.plate_by_id(ref)
                    for field in CONSUMABLE_FIELDS:
                        if getattr(plate, field) != getattr(reference, field):
                            raise ValueError(f"extra plate {pid}: differs from {ref} in {field}")
                self.extra_plates[pid] = plate
                self.extra_locations[pid] = start_port
                self.extra_nominal_ul[pid] = {name: well.volume_ul for name, well in wells.items()}

        # Check asset membership before resolving layout bindings, which also use the catalog.
        for device, instance in layout["devices"].items():
            seats = instance.get("seats")
            if isinstance(seats, dict) and (device in self.plate_devices or device in self.readers):
                for asset_port, methods in seats.items():
                    if (isinstance(asset_port, str) and isinstance(methods, list) and len(methods) == 2
                            and all(isinstance(name, str) for name in methods)
                            and asset_port not in catalog[instance["asset"]]["ports"]):
                        raise ValueError(f"{device}.{asset_port}: seat is not a port of this device")

        self.ports = {}
        bound_ports = set()
        for port_id, port in layout["ports"].items():
            point = port["position_m"]
            position(point)
            for waypoint in port.get("approach_m", []):
                position(waypoint)
            if "device" in port:
                device = self.devices[port["device"]]
                binding = (port["device"], port["asset_port"])
                if binding in bound_ports:
                    raise ValueError(f"Duplicate asset port binding: {binding}")
                bound_ports.add(binding)
                definition = catalog[device["asset"]]["ports"][port["asset_port"]]
                point = [base + offset for base, offset in zip(device["position_m"], point, strict=True)]
            else:
                definition = port
            self.ports[port_id] = {
                **port, "position_m": point, "accepts": definition["accepts"], "capacity": definition["capacity"],
            }
        # An empty seats table declares no seat, so the class default stays (no instance attribute).
        if any(instance.get("seats", {}) != {} for instance in layout["devices"].values()):
            self._register_seats(layout)

        self.routes = {}
        for route in layout["routes"]:
            source, target = route["source"], route["target"]
            if self.extra_plates:
                for port_id in (source, target):
                    port = self.ports[port_id]
                    if port["capacity"] < 1 or not any(
                        plate.format in port["accepts"] for plate in (self.plate, *self.extra_plates.values())
                    ):
                        raise ValueError(f"Port cannot hold any workcell plate: {port_id}")
            else:
                self.require_plate_port(source)
                self.require_plate_port(target)
            self.require_capability(route["mover"], "move_plate")
            if self.devices[route["mover"]]["parameters"]["gripper_capacity"] < 1:
                raise ValueError(f"Mover cannot carry a plate: {route['mover']}")
            if source == target or (source, target) in self.routes:
                raise ValueError(f"Invalid or duplicate route: {source} -> {target}")
            duration(route["duration_s"])
            waypoints = route.get("waypoints_m", [])
            for waypoint in waypoints:
                position(waypoint)
            self.routes[source, target] = {**route, "waypoints_m": waypoints}

        self.arm_motion = {}
        for device_id, device in layout["devices"].items():
            if motion := device.get("motion"):
                self.require_capability(device_id, "move_plate")
                position(motion["home_plate_m"])
                yaw = number(device.get("yaw_rad", 0.0), "yaw_rad", minimum=-float("inf"))
                self.arm_motion[device_id] = PreciseFlexMotion(
                    device["position_m"], motion, self.collision_boxes(layout), yaw_rad=yaw,
                )
                if yaw:
                    self.devices[device_id]["yaw_rad"] = yaw
                self.devices[device_id]["arm_home_plate_m"] = motion["home_plate_m"]

        self.location = workflow["start_port"]
        if self.require_plate_port(self.location).get("device") in self.readers:
            raise ValueError("The initial plate position must be outside the reader")
        if self.extra_plates:
            occupied = {self.location: self.plate.id}
            for pid, port_id in self.extra_locations.items():
                if not isinstance(port_id, str) or port_id not in self.ports:
                    raise ValueError(f"Unknown start port for plate {pid}: {port_id}")
                port = self.require_plate_port(port_id, plate=self.extra_plates[pid])
                if port.get("device") in self.readers:
                    raise ValueError(f"The initial position of plate {pid} must be outside the reader")
                if port_id in occupied:
                    raise ValueError(f"Port {port_id} holds plate {occupied[port_id]}")
                occupied[port_id] = pid
        if self.clock is not None:
            for device in (*self.plate_devices.values(), *self.readers.values()):
                device.clock = self.clock
            self.track_plates(self.clock)
        self.time_s = 0.0
        self.active_device = None
        self.transfer = None
        self.transfer_failed = False
        if self.extra_plates:
            for pid in self.plate_ids():
                self._seat_initial_plate(self.port_of(pid), self.plate_by_id(pid))

    def _validate_inert_bead_workflow(self, workflow, *, device_type=PlateShaker,
                                     option="inert_bead_resuspension", device_label="BioShake"):
        allowed_assets = {"liquid_handler", "plate_mover", "absorbance_reader", device_type.key}
        if (type(self) is not Workcell or workflow.get("extra_plates") or self.plate.format != "microplate_96"
                or self.plate.seal != "none" or len(self.plate_devices) != 1
                or type(next(iter(self.plate_devices.values()))) is not device_type
                or any(device["asset"] not in allowed_assets for device in self.devices.values())):
            raise ValueError(f"{option} requires an open single 96-well plate and one {device_label}")
        beads = {sample_state.CALIBRATION_BEADS}
        if (any(well.dye_nmol or well.components.keys() - beads or well.surface_components
                for well in self.plate.wells.values())
                or any(stock["dye_mM"] or stock.get("liquid", "water") != "water" or stock.get("components")
                       for stock in self.stocks.values())):
            raise ValueError(f"{option} supports only water and inert polystyrene calibration beads")

    def _seat_initial_plate(self, port_id, plate):
        device = self.plate_devices.get(self.ports[port_id].get("device"))
        if device is None:
            return
        seat = self._transfer_seat(port_id, device, None)
        opened = seat is None and self.set_access(device, True)
        try:
            self._load_device_plate(device, seat, plate)
        finally:
            if opened:
                self.set_access(device, False)

    def _register_seats(self, layout: dict) -> None:
        bound = {(port.get("device"), port.get("asset_port")) for port in self.ports.values()}
        self.seat_methods = {}
        for device, instance in layout["devices"].items():
            if "seats" not in instance:
                continue
            obj = self.plate_devices.get(device) or self.readers.get(device)
            if obj is None:
                raise ValueError(f"{device}: seats need a Workcell device object")
            seats = instance["seats"]
            if not isinstance(seats, dict) or any(
                not isinstance(asset_port, str) or not isinstance(methods, list) or len(methods) != 2
                or not all(isinstance(name, str) for name in methods)
                for asset_port, methods in seats.items()
            ):
                raise ValueError(f"{device}: seats must map asset ports to [load, unload] method names")
            primary = "tray" if device in self.readers else obj.port
            for asset_port, methods in seats.items():
                if (device, asset_port) not in bound:
                    raise ValueError(f"{device}.{asset_port}: seat has no layout port")
                if asset_port == primary:
                    raise ValueError(f"{device}.{asset_port}: the primary plate port cannot be a seat")
                for name in methods:
                    if name.startswith("_") or not callable(getattr(obj, name, None)):
                        raise ValueError(f"{device}.{name}: seat method must be a public callable")
                self.seat_methods[device, asset_port] = tuple(methods)

    def plate_by_id(self, pid):
        return self.plate if pid == self.plate.id else self.extra_plates[pid]

    def port_of(self, pid):
        return self.location if pid == self.plate.id else self.extra_locations[pid]

    def occupant(self, port):
        """Return the ID of the plate at a port, or None if it is empty."""
        if port is None:
            return None
        if self.location == port:
            return self.plate.id
        return next((pid for pid, location in self.extra_locations.items() if location == port), None)

    def plate_ids(self):
        return (self.plate.id, *sorted(self.extra_plates))

    def track_plates(self, clock):
        clock.track(self.plate, self.plate_conditions)
        for pid, plate in self.extra_plates.items():
            clock.track(plate, partial(self._extra_conditions, pid))

    def seat_of(self, plate_id) -> tuple[str, str] | None:
        port = self.ports.get(self.port_of(plate_id))
        binding = (port.get("device"), port.get("asset_port")) if port else None
        return binding if binding in self.seat_methods else None

    def describe(self):
        return {
            "id": self.layout_id,
            "devices": self.devices,
            "ports": self.ports,
            "routes": list(self.routes.values()),
        }

    def collision_boxes(self, layout):
        boxes = []
        for box in layout.get("collision_boxes", []):
            device_id = box["device"]
            center = self.devices[device_id]["position_m"]
            low, high = box["min_m"], box["max_m"]
            position(low)
            position(high)
            if any(a >= b for a, b in zip(low, high)):
                raise ValueError(f"Invalid collision box: {device_id}.{box['id']}")
            boxes.append(Box(
                f"{device_id}.{box['id']}",
                tuple(a + b for a, b in zip(center, low)),
                tuple(a + b for a, b in zip(center, high)),
            ))
        for port_id, port in self.ports.items():
            if "device" not in port:
                x, y, z = port["position_m"]
                boxes.append(Box(port_id, (x - .085, y - .04, z - .0625), (x + .085, y, z + .0625)))
        return boxes

    def require_plate_port(self, port_id, *, plate=None):
        port = self.ports[port_id]
        plate = self.plate if plate is None else plate
        if plate.format not in port["accepts"] or port["capacity"] < 1:
            raise ValueError(f"Port cannot hold {plate.format}: {port_id}")
        return port

    def require_capability(self, device_id, capability):
        if capability not in self.devices[device_id]["capabilities"]:
            raise ValueError(f"{device_id} does not support {capability}")

    def device_at_plate(self, port_id, capability, asset_port):
        if self.extra_plates and capability != "pipette":
            pid = self.occupant(port_id)
            port = self.require_plate_port(port_id, plate=self.plate_by_id(pid) if pid is not None else None)
            present = pid is not None
        else:
            port = self.require_plate_port(port_id)
            present = self.location == port_id
        if not present or port.get("asset_port") != asset_port:
            raise ValueError(f"{capability} requires the sample plate at its {asset_port} port: {port_id}")
        device_id = port["device"]
        self.require_capability(device_id, capability)
        return device_id

    # ------------------------------------------------------------ automatic transport
    # A device step whose port is not where the plate sits is preceded by the moves that bring the
    # plate there, executed by move_plate exactly like explicit moves (time, arm, trays, lids,
    # transfer events and failures, evaporation). Their events carry "auto": True. Steps that
    # already find the plate at their port, and explicit move_plate steps, run as before.
    # Replays of runs recorded before this feature set auto_transport to False.
    auto_transport = True

    def plate_fits(self, port):
        return self.plate.format in port["accepts"] and port["capacity"] >= 1

    def capable_devices(self, action):
        """{device id: its plate port} of the plate devices that can run a plate-device action."""
        needs = ACTION_CAPABILITIES[action]
        found = {}
        for port_id, port in self.ports.items():
            device = port.get("device")
            if (device in self.plate_devices and device not in found and self.plate_fits(port)
                    and all(capability in self.devices[device]["capabilities"] for capability in needs)):
                found[device] = port_id
        return dict(sorted(found.items()))

    def device_port(self, action, device=None, location=None):
        """Port where a plate-device action runs. Without automatic transport this is the plate's own
        port. Otherwise the port of the named device; without a name, the device the plate is on if it
        can run the action, else the only device that can. Two or more candidates need a name."""
        location = self.location if location is None else location
        if not self.auto_transport:
            return location
        capable = self.capable_devices(action)
        if device is not None:
            if not isinstance(device, str) or device not in capable:
                raise ValueError(f"{action} cannot run on device {device!r}; devices that can: "
                                 f"{', '.join(capable) or 'none'}")
            return capable[device]
        if self.ports.get(location, {}).get("device") in capable:
            return location
        if len(capable) == 1:
            return next(iter(capable.values()))
        if not capable:
            raise ValueError(f"No device in this workcell can run {action}")
        raise ValueError(f"{action} can run on more than one device ({', '.join(capable)}); "
                         "name one with the device field")

    def transport_target(self, step):
        """The port a device step names when the plate is elsewhere and the port suits the step, else
        None. This is exactly where the step would otherwise be rejected for the plate's position."""
        port_id = step.get("port")
        if not self.auto_transport or not isinstance(port_id, str) or self.location == port_id:
            return None
        port = self.ports.get(port_id)
        device = port and port.get("device")
        if not device or not self.plate_fits(port):
            return None
        capabilities = self.devices[device]["capabilities"]
        action = step.get("action")
        if action in STATION_STEPS:
            capability, asset_port = STATION_STEPS[action]
            suits = port.get("asset_port") == asset_port and capability in capabilities
        else:
            suits = device in self.plate_devices and DEVICE_JOB_STEPS.get(action) in capabilities
        return port_id if suits else None

    def route_path(self, source, target, avoid=()):
        """Stops from source to target along configured routes: the shortest total duration, then the
        fewest moves. Ports in avoid are not used as intermediate stops."""
        if source == target:
            return []
        best = {source: (0.0, 0)}
        queue = [(0.0, 0, (source,))]
        while queue:
            cost, hops, path = heappop(queue)
            here = path[-1]
            if here == target:
                return list(path[1:])
            if (cost, hops) > best[here]:
                continue
            for (start, stop), route in self.routes.items():
                if start != here or stop in path or (stop != target and stop in avoid):
                    continue
                item = (cost + route["duration_s"], hops + 1)
                if stop not in best or item < best[stop]:
                    best[stop] = item
                    heappush(queue, (*item, path + (stop,)))
        raise ValueError(f"No configured route or chain of routes from {source} to {target}")

    def transport_plan(self, step):
        """Moves (target ports, in order) that automatic transport makes before this step."""
        target = self.transport_target(step)
        return [] if target is None else self.route_path(self.location, target)

    def auto_move(self, target):
        """move_plate issued by the workcell itself; every event it yields carries auto: True."""
        moves = self.move_plate(target)
        while True:
            try:
                event, job = next(moves)
            except StopIteration as done:
                return done.value
            event["auto"] = True
            yield event, job

    def snapshot(self, name, **fields):
        return {
            "event": name,
            "time_s": self.time_s,
            "plate_id": self.plate.id,
            "plate_location": self.location,
            "active_device": self.active_device,
            "transfer": self.transfer,
            **({"arm_home": {key: arm.home_joints for key, arm in self.arm_motion.items()}} if self.arm_motion else {}),
            "readers": {key: reader.inspect() for key, reader in self.readers.items()},
            **({"plate_devices": {key: device.inspect() for key, device in self.plate_devices.items()},
                "plate_seal": "none" if self.plate.seal == "none" else "sealed"} if self.plate_devices else {}),
            **({"plates": {pid: {"location": self.port_of(pid), "seal": self.plate_by_id(pid).seal}
                           for pid in self.plate_ids()}} if self.extra_plates else {}),
            **fields,
        }

    def open_tray_obstacles(self, source, target):
        handoff_devices = {
            port.get("device") for port in (self.ports[source], self.ports[target])
            if (port.get("device"), port.get("asset_port")) not in self.seat_methods
        }
        for device_id, reader in self.readers.items():
            device = self.devices[device_id]
            if device["view"].get("model") != "models/bmg_clariostarplus_robot_tray.glb":
                continue
            if device_id not in handoff_devices and not reader.inspect()["tray_open"]:
                continue
            for part, *bounds in CLARIOSTAR_OPEN_TRAY_BOXES_M:
                low, high = (tuple(a + b for a, b in zip(point, device["position_m"], strict=True))
                             for point in bounds)
                yield Box(f"{device_id}.open_tray {part}", low, high)

    def plan_transfer(self, source, target, commands=None):
        route = self.routes.get((source, target))
        if route is None:
            raise ValueError(f"No configured transfer route: {source} -> {target}")
        if arm := self.arm_motion.get(route["mover"]):
            try:
                if commands is None:
                    commands = transfer_commands(
                        arm.home, self.ports[source], self.ports[target], route["waypoints_m"],
                        geometry=arm.geometry,
                    )
                side_grip = arm.geometry.jaw_box is not None
                tray_ports = tuple(
                    self.ports[port]["position_m"] for port in (source, target)
                    if self.ports[port].get("asset_port") == "tray" and self.ports[port].get("device") in self.readers
                ) if side_grip else ()
                trajectory = arm.plan(
                    self.ports[source]["position_m"], self.ports[target]["position_m"], commands,
                    extra_obstacles=(() if arm.geometry is GEOMETRIES["legacy"]
                                     else tuple(self.open_tray_obstacles(source, target))),
                    tray_ports=tray_ports,
                )
            except MotionBlocked as error:
                raise MotionBlocked(f"Transfer blocked {source} -> {target}: {error}") from error
            return {**route, "trajectory": trajectory}
        if commands is not None:
            raise MotionBlocked(f"{route['mover']} has no articulated motion model")
        return route

    def move_plate(self, target, *, commands=None, plate_id=None):
        if self.transfer_failed:
            raise ValueError("Workcell halted after a transfer failure")
        plate = self.plate if plate_id is None else self.plate_by_id(plate_id)
        extra = plate_id is not None and plate_id in self.extra_plates
        source = self.extra_locations[plate_id] if extra else self.location
        moved = {"moved_plate": plate_id} if extra else {}
        source_seat = target_seat = None
        if self.extra_plates or self.seat_methods or plate_id is not None:
            occupied = self.occupant(target)
            if occupied is not None and occupied != plate.id:
                raise ValueError(f"Port {target} holds plate {occupied}")
            self.require_plate_port(target, plate=plate)
        route = self.plan_transfer(source, target, commands)
        source_reader = self.readers.get(self.ports[source].get("device"))
        target_reader = self.readers.get(self.ports[target].get("device"))
        source_device = self.plate_devices.get(self.ports[source].get("device"))
        target_device = self.plate_devices.get(self.ports[target].get("device"))
        if self.extra_plates or self.seat_methods:
            source_seat = self._transfer_seat(source, source_device, source_reader)
            target_seat = self._transfer_seat(target, target_device, target_reader)
        if source_device or target_device:
            self.settle()
        device_ends = ((source_device, source_seat), (target_device, target_seat))
        for device, seat in device_ends:
            if device:
                device.advance_to(self.time_s)
                if seat is None and self.set_access(device, True):
                    self.active_device = device.id
                    yield self.snapshot("access_opened", device=device.id, **moved), None
        if source_device and source_seat is None:
            source_device.unload_plate()
        for reader, seat in ((source_reader, source_seat), (target_reader, target_seat)):
            if reader:
                reader.advance_to(self.time_s)
                if seat is None:
                    self.active_device = reader.id
                    reader.open_tray()
                    yield self.snapshot("tray_opened", **moved), None
        if source_seat is not None:
            _, unload_name = self.seat_methods[source_seat]
            unloaded = getattr(source_device or source_reader, unload_name)(source_seat[1])
            if unloaded is not plate:
                raise ValueError(f"Seat {source} did not unload plate {plate.id}")
        elif source_reader:
            source_reader.unload_plate()

        self.active_device = route["mover"]
        if extra:
            self.extra_locations[plate_id] = None
        else:
            self.location = None
        self.transfer = route
        plr = self.transfer_execution.devices if self.transfer_execution else None
        if plr:
            plr.plate.unassign()
        yield self.snapshot("transfer_started", **moved), None

        accepted, location, evidence = self.run_transfer(route)
        if self.clock is not None:
            self.clock.advance_to(self.time_s)  # the transit ends before the plate is somewhere else
        if extra:
            self.extra_locations[plate_id] = location
        else:
            self.location = location
        self.transfer = None
        if target_reader:
            target_reader.advance_to(self.time_s)
        if not accepted:
            self.transfer_failed = True
            yield self.snapshot("transfer_failed", source=source, target=target, **moved, **evidence), None
            return False
        if plr:
            plr.arrive(target)
        if target_reader and target_seat is None:
            if self.extra_plates:
                target_reader.bind_plate(plate)
            target_reader.load_plate(plate.id)
        if target_device:
            target_device.advance_to(self.time_s)
        if target_device or target_seat is not None:
            self._load_device_plate(target_device or target_reader, target_seat, plate)
        yield self.snapshot("transfer_completed", source=source, target=target, **moved, **evidence), None
        for device, seat in device_ends:
            if device:
                device.advance_to(self.time_s)
                if seat is None and self.set_access(device, False):
                    self.active_device = device.id
                    yield self.snapshot("access_closed", device=device.id, **moved), None
        if source_reader:
            source_reader.advance_to(self.time_s)
            if source_seat is None:
                source_reader.close_tray()
                self.active_device = source_reader.id
                yield self.snapshot("tray_closed", **moved), None
        return True

    def _load_device_plate(self, device, seat, plate):
        if seat is None:
            device.load_plate(plate)
        else:
            load_name, _ = self.seat_methods[seat]
            getattr(device, load_name)(plate, seat[1])

    def _transfer_seat(self, port_id, device, reader):
        if device is None and reader is None:
            return None
        port = self.ports[port_id]
        binding = port["device"], port["asset_port"]
        if binding in self.seat_methods:
            return binding
        primary = "tray" if reader is not None else device.port
        if binding[1] != primary:
            raise ValueError(f"Port {port_id} is not a registered plate seat")
        return None

    def run_transfer(self, route):
        self.time_s += route["duration_s"]
        return True, route["target"], {}

    def configure_executor(self, executor="native", fail_dispense=None):
        if executor not in ("native", "plr") or (fail_dispense is not None and
                (type(fail_dispense) is not int or fail_dispense < 1)):
            raise ValueError("Expected executor native/plr and a positive dispense fault index")
        if lineage.active(self) and (executor != "native" or fail_dispense is not None):
            raise ValueError("Sample lineage is not recorded through the transfer executor")
        if executor == "native" and fail_dispense is None:
            return
        if self.transfer_execution or self.environment or self.plate_devices or len(self.readers) != 1 or self.extra_plates:
            raise ValueError("This adapter supports the single-plate dye workcell only")
        devices = None
        if executor == "plr":
            try:
                from labdojo.simulator.plr_devices import PLRDevices
            except ModuleNotFoundError as error:
                raise ValueError("Install the optional dependency in this interpreter: "
                                 "python -m pip install pylabrobot==0.2.2") from error
            devices = PLRDevices(self)
            next(iter(self.readers.values())).od_devices = devices
        self.transfer_execution = TransferExecution(devices, fail_dispense)

    def enable_native_transfer_lineage(self, namespace, *, fail_dispense=None, inert_tracers=()):
        """Public entry for the command layer; delegates to _enable_native_transfer_lineage."""
        return self._enable_native_transfer_lineage(namespace, fail_dispense=fail_dispense,
                                                    inert_tracers=inert_tracers)

    def native_lineage_shake(self, step, start):
        """Public entry for the command layer; delegates to _native_lineage_shake."""
        return self._native_lineage_shake(step, start)

    def _enable_native_transfer_lineage(self, namespace, *, fail_dispense=None, inert_tracers=()):
        """Opt a fresh water/dye fixture into native staged transfer lineage."""
        if getattr(self.clock, "inert_bead_loading", None) is not None:
            raise ValueError("Staged transfer does not support the inert bead loading bound")
        supported_clock = (self.clock is None or (type(self.clock) is sample_clock.IntegratedClock
                                                  and self.clock.content_history == "event_settled"
                                                  and self.clock.time_s == 0))
        supported_layout = not self.plate_devices or (
            len(self.plate_devices) == 1 and type(next(iter(self.plate_devices.values()))) is PlateShaker
            and self.plate.format == "microplate_96" and self.plate.seal == "none"
        )
        if self.environment is not None:
            supported_layout = supported_layout and self._supports_native_transfer_environment()
        if (type(self) is not Workcell or not supported_clock or not supported_layout
                or len(self.readers) != 1 or self.assay_state is not None or self.transfer_execution
                or self.extra_plates or lineage.active(self) or self.time_s or self.tip is not None or self.tips_used):
            raise ValueError("Native transfer lineage requires a fresh single-plate dye workcell with a supported clock "
                             "and layout. Fixed bench environment requires an open 96-well plate, event_settled model 1, "
                             "mild pipetting and at most one BioShake as the only plate-processing device")
        if fail_dispense is not None and (type(fail_dispense) is not int or fail_dispense < 1):
            raise ValueError("Expected a positive dispense fault index")
        tracers = frozenset(inert_tracers)
        if self.environment is not None and tracers:
            raise ValueError("Native transfer lineage with a bench environment supports only water and dye")
        if self.plate_devices and tracers:
            raise ValueError("Native transfer lineage with BioShake supports only water and dye")
        for name in tracers:
            if name not in sample_state.REGISTRY:
                raise ValueError("Inert tracers must be registered solutes with no sample rules or properties")
            component = sample_state.component_type(name)
            if component.kind != "solute" or component.rules or component.allowed_properties():
                raise ValueError("Inert tracers must be registered solutes with no sample rules or properties")
        self._validate_native_lineage_inputs(tracers)
        self.lineage = lineage.LineageLog(namespace, agent_view=False)
        self.lineage._exact_location_fields = True
        self.transfer_execution = TransferExecution(None, fail_dispense, lineage_tracers=tracers)
        return self.lineage

    def _supports_native_transfer_environment(self):
        return (set(self.environment) == {"temperature_c", "relative_humidity"}
                and self.clock is not None and type(self.clock.model) is int and self.clock.model == 1
                and self.clock.tracked() == (self.plate.id,)
                and self.plate.format == "microplate_96" and self.plate.seal == "none"
                and all(device["asset"] in {"liquid_handler", "plate_mover", "absorbance_reader", PlateShaker.key}
                        for device in self.devices.values())
                and self.error_model and self.liquid.get("machine", "mild") == "mild"
                and not self.machine.get("pipetting") and self.machine.get("stratification_profile", "binary") == "binary"
                and not any(well.strata for well in self.plate.wells.values()))

    def _staged_transfer(self, command, knobs, *outcome, source_before, dest_before, incoming_temperature_c,
                         record=None, machine=None, source_components=sample_state.EMPTY, tip_before=None):
        if self.clock is None or self.transfer_execution.lineage_tracers is None:
            return Transfer(command, knobs, *outcome, record=record)
        if record is None:
            strength = self.liquid.get("dispense_inhomogeneity", 0.0)
        elif (knobs["mix"]["repetitions"] or "pipetting" in record
              or machine.get("stratification_profile", "binary") != "binary"):
            strength = None
        else:
            strength = liquid_model.u0_of_z(record["z_eff_dispense_mm"], machine)
        non_target_components = set(source_components)
        if tip_before is not None:
            non_target_components.update(tip_before.film_components, tip_before.surface_components)
        return SettledTransfer(command, knobs, *outcome, record=record, source_before=source_before,
                               dest_before=dest_before, incoming_temperature_c=incoming_temperature_c,
                               dispense_inhomogeneity=strength, non_target_components=frozenset(non_target_components))

    def _validate_native_lineage_inputs(self, tracers, *, dispense_well=None):
        # After enablement the bench clock can leave dry dye in an untouched well.
        # Composition and surface restrictions still apply to the entire plate.
        check_all_volumes = self.environment is None or dispense_well is None
        if ((not self.error_model and self.actual_stock_volumes != self.stock_volumes)
                or any(stock.get("liquid", "water") != "water" or (stock.get("components") or {}).keys() - tracers
                       for stock in self.stocks.values())
                or any(well.surface_material != "standard" or well.surface_components
                       or well.components.keys() - tracers
                       or ((check_all_volumes or name == dispense_well) and well.volume_ul <= 0
                           and (well.dye_nmol or well.components))
                       for name, well in self.plate.wells.items())
                or (self.tip and (self.tip.surface_components or self.tip.film_components.keys() - tracers))):
            raise ValueError("Native transfer lineage supports water, dye and explicitly enabled inert tracers")

    def public_well_volumes(self):
        """Volumes the controller believes are in each well."""
        if self.error_model:
            return dict(self.nominal_ul)
        return {well: contents.volume_ul for well, contents in self.plate.wells.items()}

    def public_well_volumes_of(self, pid):
        if pid == self.plate.id:
            return self.public_well_volumes()
        if self.error_model:
            return dict(self.extra_nominal_ul[pid])
        return {well: contents.volume_ul for well, contents in self.extra_plates[pid].wells.items()}

    def set_nominal_wells(self, pid, wells):
        if pid == self.plate.id:
            self.nominal_ul = dict(wells)
        else:
            if pid not in self.extra_plates:
                raise KeyError(pid)
            self.extra_nominal_ul[pid] = dict(wells)

    def pipette_machine(self, dispense):
        """Select the liquid error model for a commanded dispense."""
        return self.machine

    # ---------------------------------------------------------------- lineage hooks (simulator/lineage.py)

    # Lineage is a whitelist: a workcell class and every plate-device class it holds must declare, on the class
    # itself (not inherited: a subclass may change samples its parent did not), LINEAGE_ROLE "tracked" (its sample
    # changes are recorded) or "inert" (it never changes which sample a well holds). A workcell may also record a
    # device's changes itself and list the device class in LINEAGE_HANDLED. Everything else is refused at enable.
    LINEAGE_ROLE = "tracked"  # pipetting records transfers and merges; moves and reads are inert
    LINEAGE_HANDLED = frozenset()

    def lineage_gaps(self):
        """What would change samples behind the log's back (lineage.enable refuses a workcell that has any)."""
        gaps = [] if type(self).__dict__.get("LINEAGE_ROLE") in ("tracked", "inert") else [
            f"workcell class {type(self).__name__} (its own steps are not declared)"]
        gaps += sorted(f"{device_id} ({type(device).__name__})" for device_id, device in self.plate_devices.items()
                       if type(device).__dict__.get("LINEAGE_ROLE") not in ("tracked", "inert")
                       and type(device).__name__ not in type(self).__dict__.get("LINEAGE_HANDLED", ()))
        if self.transfer_execution:
            gaps.append("the transfer executor")
        if self.extra_plates:
            gaps.append("extra plates")
        return gaps

    def _lineage_shake_guard(self, step):
        """An open plate shaken above the splash onset moves liquid between wells; the log has no edge for that
        crosstalk, so under lineage such a shake is rejected (seal the plate or shake slower)."""
        if not lineage.active(self) or self.plate.seal != "none":
            return
        _, device = self.plate_device_at(step["port"], "shake_plate")
        capacity = self.plate.well_capacity_ul
        fills = [well.volume_ul / capacity for well in self.plate.wells.values() if well.volume_ul > 0]
        if fills and step["speed_rpm"] >= min(splash_threshold_rpm(fill, device.parameters["orbit_diameter_mm"])
                                              for fill in fills):
            raise ValueError("Sample lineage: an open plate shaken above the splash onset would move liquid between "
                             "wells; seal the plate or shake slower")

    def _lineage_check_executor(self, dispenses=()):
        executor, log = self.transfer_execution, lineage.active(self)
        if executor is None:
            return
        if executor.lineage_tracers is not None and log is not None and not log.agent_view and not executor.devices:
            # The enabled bench environment accepts exactly one stock dispense.
            well = dispenses[0].get("well") if self.environment is not None and dispenses else None
            self._validate_native_lineage_inputs(executor.lineage_tracers, dispense_well=well)
        elif log is not None or executor.lineage_tracers is not None:
            raise ValueError("Sample lineage is not recorded through the transfer executor")

    def _lineage_native_event(self, transfer, *, op, inputs, outputs, exchanges=None):
        if isinstance(transfer, SettledTransfer):
            # Tags and liquid state are both in place before publishing the physical phase.
            self.clock.commit_settlements(self.plate, exchanges=exchanges)
        command = transfer.command
        params = {key: value for key, value in command.items() if key not in ("well", "volume_ul", "stock", "source_well")}
        loss_ul = sum(row[1] for row in inputs) - sum(row[2] for row in outputs)
        event = lineage.active(self).record(op, instrument=self.active_device, time_s=self.time_s, inputs=inputs,
                                            outputs=outputs, params=params, set_volume_ul=command["volume_ul"],
                                            loss_ul=loss_ul)
        return event.seq

    def _lineage_native_aspirated(self, transfer, before_source, before_tip):
        log = lineage.active(self)
        command = transfer.command
        if "stock" in command:
            name = command["stock"]
            stock = self.stocks[name]
            position = ("stock", name)
            volume = transfer.stock_drawn_ul
            drawn = _liquid_amounts(volume, volume * stock["dye_mM"])
            if components := sample_state.components(stock.get("components")):
                drawn["components"] = {name: volume * item.amount for name, item in components.items()}
            source_id = log.at(*position)
            if volume > 0 and not source_id:
                source_id = log.new_node(origin="stock", visible=False)
                log.record("origin", instrument="stock", time_s=self.time_s,
                           outputs=[(source_id, position, before_source)])
        else:
            name = command["source_well"]
            position = (self.plate.id, name)
            source_after = self.plate.wells[name]
            drawn = _liquid_difference(_well_amounts(before_source), _well_amounts(source_after))
            volume = drawn["volume_ul"]
            source_id = log.at(*position)
            if volume > 0:
                source_id = lineage.held(log, *position, before_source, time_s=self.time_s, visible=False)
            if source_id:
                retained_id = source_id if source_after.volume_ul > 0 else ""
                if not retained_id:
                    log.clear(*position)
                self.plate.wells[name] = lineage.tag(source_after, retained_id)

        prior_id = log.at(*_NATIVE_TIP_LOCATION)
        inputs = [(source_id, volume)] if volume > 0 else []
        if prior_id:
            inputs.append((prior_id, before_tip.film_ul))
        outputs = []
        reused = transfer.knobs["tip"] == "reuse"
        if self.tip.film_ul > 0:
            parents = ([source_id] if volume > 0 else []) + ([prior_id] if reused and prior_id else [])
            loaded = log.new_node(parents, visible=False)
            outputs.append((loaded, _NATIVE_TIP_LOCATION, self.tip.film_ul))
        else:
            log.clear(*_NATIVE_TIP_LOCATION)
        seq = self._lineage_native_event(transfer, op="aliquot", inputs=inputs, outputs=outputs)
        return seq, {"source_drawn": drawn, "tip_before": _tip_amounts(before_tip),
                     "tip_loaded": _tip_amounts(self.tip), "tip_reused": reused}

    def _lineage_native_dispensed(self, transfer, before_dest, before_tip, record):
        log = lineage.active(self)
        position = (self.plate.id, transfer.command["well"])
        dest_after = self.plate.wells[position[1]]
        before, after = _well_amounts(before_dest), _well_amounts(dest_after)
        if record is None:
            dispensed = _liquid_difference(after, before)
        else:
            dispensed = _liquid_amounts(record["dispensed_ul"], record["dye_dispensed_nmol"])
            if components := record.get("components"):
                dispensed["components"] = {name: item["dispensed"] for name, item in components.items()}
        loaded = log.at(*_NATIVE_TIP_LOCATION)
        inputs = [(loaded, before_tip.film_ul)] if loaded else []
        outputs = []
        mixed = record is not None and transfer.knobs["mix"]["repetitions"]
        changed = (dispensed["volume_ul"] > 0 or before != after or
                   (mixed and (before_tip.film_ul > 0 or self.tip.film_ul > 0)))
        prior = ""
        if changed and before["volume_ul"] > 0:
            prior = lineage.held(log, *position, before_dest, time_s=self.time_s, visible=False)
            inputs.insert(0, (prior, before["volume_ul"]))
        if changed and dest_after.volume_ul > 0:
            result = log.new_node([sample for sample in (prior, loaded) if sample], visible=False)
            self.plate.wells[position[1]] = lineage.tag(dest_after, result)
            outputs.append((result, position, dest_after.volume_ul))
        else:
            result = log.at(*position) if dest_after.volume_ul > 0 else ""
            if not result:
                log.clear(*position)
            self.plate.wells[position[1]] = lineage.tag(dest_after, result)
        if self.tip.film_ul > 0:
            retained = loaded
            if prior and mixed:
                retained = log.new_node([sample for sample in (prior, loaded) if sample], visible=False)
            outputs.append((retained, _NATIVE_TIP_LOCATION, self.tip.film_ul))
        else:
            log.clear(*_NATIVE_TIP_LOCATION)
        exchanges = None
        if isinstance(transfer, SettledTransfer) and mixed and before["volume_ul"] > 0 and self.tip.film_ul > 0:
            # Mixing pools the target, the delivered liquid, and the still-loaded film before taking the final film.
            old_ul, loaded_ul, delivered_ul = before["volume_ul"], before_tip.film_ul, dispensed["volume_ul"]
            pool_ul = (old_ul + delivered_ul) + (loaded_ul - delivered_ul)
            kept_fraction = 1.0 - self.tip.film_ul / pool_ul
            exchanges = {position[1]: (old_ul * kept_fraction, loaded_ul * kept_fraction)}
        seq = self._lineage_native_event(transfer, op="merge" if prior and loaded else "transfer",
                                         inputs=inputs, outputs=outputs, exchanges=exchanges)
        return seq, {"dispensed": dispensed, "target_before": before, "target_after": after,
                     "tip_before": _tip_amounts(before_tip), "tip_after": _tip_amounts(self.tip)}

    def _lineage_native_discarded(self, transfer, tip, discarded):
        log = lineage.active(self)
        loaded = log.at(*_NATIVE_TIP_LOCATION)
        inputs, outputs = [], []
        if loaded:
            waste = log.new_node([loaded], visible=False)
            inputs = [(loaded, tip.film_ul)]
            outputs = [(waste, "tip_waste", tip.film_ul)]
        log.clear(*_NATIVE_TIP_LOCATION)
        seq = self._lineage_native_event(transfer, op="consume", inputs=inputs, outputs=outputs)
        return seq, {"waste_added": _liquid_amounts(tip.film_ul, tip.film_dye_nmol, discarded)}

    def _lineage_sample(self, log, position, well):
        """The lineage node held in a plate well; a well filled before the log existed becomes a plate origin."""
        return lineage.held(log, self.plate.id, position, well, time_s=self.time_s)

    def _lineage_stock(self, log, name):
        sample_id = log.at("stock", name)
        if not sample_id:
            sample_id = log.new_node(origin="stock", label=name)
            log.record("origin", instrument="stock", time_s=self.time_s, outputs=[(sample_id, ("stock", name),
                       self.actual_stock_volumes.get(name, self.stock_volumes.get(name, 0.0)))])
        return sample_id

    def _lineage_dispense(self, wells, dispense, device_id, before_dest, before_source, set_volume_ul, *,
                          taken_ul=None):
        """One dispense: into an empty well a child of the source, into a filled well a merge of both. Records the
        actual volumes (evaluator) and the commanded volume and knobs (agent notebook); tags the wells."""
        log = lineage.active(self)
        if log is None or self.transfer_execution:
            return
        dest = dispense["well"]
        if "source_well" in dispense:
            name = dispense["source_well"]
            source = self._lineage_sample(log, name, before_source)
            taken = before_source.volume_ul - wells[name].volume_ul
            wells[name] = lineage.tag(wells[name], source)
        else:
            source = self._lineage_stock(log, dispense["stock"])
            taken = wells[dest].volume_ul - before_dest.volume_ul if taken_ul is None else taken_ul
        inputs = [(source, taken)]
        if before_dest.volume_ul > 0:
            prior = self._lineage_sample(log, dest, before_dest)
            inputs.insert(0, (prior, before_dest.volume_ul))
            made, op = log.new_node([prior, source]), "merge"
        else:
            made, op = log.new_node([source]), "transfer"
        params = {key: value for key, value in dispense.items() if key not in ("well", "volume_ul", "stock", "source_well")}
        log.record(op, instrument=device_id, time_s=self.time_s, inputs=inputs,
                   outputs=[(made, (self.plate.id, dest), wells[dest].volume_ul)], params=params,
                   set_volume_ul=set_volume_ul, loss_ul=sum(volume for _, volume in inputs) - wells[dest].volume_ul)
        wells[dest] = lineage.tag(wells[dest], made)

    def pipette_with_error(self, step, device_id):
        parameters = self.devices[device_id]["parameters"]
        dispenses = step["dispenses"]
        if not dispenses:
            raise ValueError("A pipette step requires at least one dispense")
        transfers = []
        remaining = self.stock_volumes.copy()
        actual_remaining = self.actual_stock_volumes.copy()
        settle_transfer_wells(self.clock, self.plate, dispenses)
        wells = self.plate.wells.copy()
        nominal = dict(self.nominal_ul)
        tip, tips_used, count, elapsed, records = self.tip, self.tips_used, self.transfer_count, 0.0, []
        self._lineage_check_executor(dispenses)
        for dispense in dispenses:
            well = dispense["well"]
            volume = number(dispense["volume_ul"], "dispense volume_ul", minimum=parameters["min_transfer_ul"])
            if volume > min(parameters["max_transfer_ul"], parameters["tip_capacity_ul"]):
                raise ValueError(f"Dispense exceeds transfer limit: {volume} µL")
            if not WELL_ID.fullmatch(well):
                raise ValueError(f"Invalid well: {well}")
            if ("stock" in dispense) == ("source_well" in dispense):
                raise ValueError("A dispense requires one stock or one source well")
            after = nominal.get(well, 0.0) + volume
            if after > self.plate.well_capacity_ul:
                raise ValueError(f"Insufficient destination capacity in {well}")
            pipetting_machine = self.pipette_machine(dispense).get("pipetting")
            knobs = liquid_model.validate_knobs(
                dispense, min_transfer_ul=parameters["min_transfer_ul"], tip_capacity_ul=parameters["tip_capacity_ul"],
                nominal_dest_ul=after, **({"extended": True, "sensor": bool(pipetting_machine["lld"])}
                                          if pipetting_machine else {}))
            if knobs["tip"] == "reuse" and tip is None:
                raise ValueError("No tip is mounted; the first transfer needs tip: new")
            if knobs["tip"] == "new":
                if self.tips_available is not None and tips_used >= self.tips_available:
                    raise ValueError("Tip budget exhausted")
                tips_used += 1
            if "source_well" in dispense:
                source_name = dispense["source_well"]
                if source_name == well or nominal.get(source_name, 0.0) < volume:
                    raise ValueError(f"Invalid or insufficient source well: {source_name}")
                source = wells.get(source_name, Well(0, 0))
                nominal[source_name] -= volume
            else:
                stock = dispense["stock"]
                if stock not in remaining or volume > remaining[stock]:
                    raise ValueError(f"Unknown or insufficient stock: {stock}")
                remaining[stock] -= volume
                source = liquid_model.Reservoir(self.stocks[stock]["dye_mM"], self.stocks[stock].get("liquid", "water"),
                                                self.stocks[stock].get("components", sample_state.EMPTY),
                                                self.stocks[stock].get("temperature_c"))
            machine = self.pipette_machine(dispense)
            before_dest = wells.get(well, Well(0, 0))
            before_source = wells.get(dispense.get("source_well"))
            result = liquid_model.transfer(source, wells.get(well, Well(0, 0)), tip, volume, knobs, machine,
                                           well_area_mm2=self.plate.well_area_mm2, event_key=("transfer", count),
                                           reservoir_available_ul=actual_remaining.get(dispense.get("stock")))
            count += 1
            if "source_well" in dispense:
                wells[dispense["source_well"]] = result.source
            else:
                actual_remaining[stock] -= result.stock_drawn_ul
            wells[well] = result.dest
            self._lineage_dispense(wells, dispense, device_id, before_dest, before_source, volume,
                                   taken_ul=None if "source_well" in dispense else result.stock_drawn_ul)
            nominal[well] = after
            if self.transfer_execution:
                transfers.append(self._staged_transfer(dispense, knobs, result.source, result.dest, result.tip,
                    result.loaded_tip, result.stock_drawn_ul, result.aspirate_s, result.elapsed_s - result.aspirate_s,
                    source_before=before_source, dest_before=before_dest,
                    incoming_temperature_c=source.temperature_c, record=result.record, machine=machine,
                    source_components=source.components, tip_before=tip))
            tip = result.tip
            elapsed += result.elapsed_s
            records.append(result.record)

        self.active_device = device_id
        if transfers and isinstance(transfers[0], SettledTransfer):
            self.clock.commit_settlements(self.plate)
        yield self.snapshot("pipette_started"), None
        if self.transfer_execution:
            self.transfer_execution.run(self, transfers, after_write=lambda: self._after_pipette_write(step))
            yield self.snapshot("pipette_completed", dispense_count=len(dispenses)), None
            return
        self.time_s += elapsed
        self.stock_volumes = remaining
        self.actual_stock_volumes = actual_remaining
        self.plate.wells.update(wells)
        self._lineage_commit()
        self._commit_pipette_settlements(step)
        self.nominal_ul = nominal
        self.tip, self.tips_used, self.transfer_count = tip, tips_used, count
        self.liquid_records = getattr(self, "liquid_records", []) + records
        yield self.snapshot("pipette_completed", dispense_count=len(dispenses)), None

    def pipette(self, step):
        """Roll back provisional settlements and lineage if the step ends before wells are written back."""
        executor = self.transfer_execution
        log = lineage.active(self) if executor is None else None
        if ((executor is not None and executor.lineage_tracers is not None)
                or getattr(self.clock, "inert_bead_loading", None) is not None):
            # The validated plan outlives pipette_started and may supply the committed stock IDs.
            step = deepcopy(step)
        if log is not None:
            log.pending = log.checkpoint()
        try:
            yield from self._pipette(step)
        finally:
            if log is not None:
                if log.pending is not None:
                    log.rollback(log.pending)
                log.pending = None
            if self.clock is not None and self.clock.content_history == "event_settled":
                self.clock.commit_settlements(self.plate)

    def _after_pipette_write(self, step):
        """Apply task effects to the written wells before confirming event settlements."""

    def _commit_pipette_settlements(self, step):
        if self.clock is not None and self.clock.content_history == "event_settled":
            if (loading := getattr(self.clock, "inert_bead_loading", None)) is not None:
                loading.used_stocks.update(dispense["stock"] for dispense in step["dispenses"] if "stock" in dispense)
            self._after_pipette_write(step)
            self.clock.commit_settlements(self.plate)

    def _lineage_commit(self):
        """The wells of the step are written back: its lineage records stay even if the generator is closed later."""
        if (log := lineage.active(self)) is not None:
            log.pending = None

    def _pipette(self, step):
        device_id = self.device_at_plate(step["port"], "pipette", "destination")
        if self.plate.seal != "none":
            raise ValueError("Cannot pipette into a sealed plate")
        executor = self.transfer_execution
        if self.environment is not None and executor is not None and executor.lineage_tracers is not None:
            dispenses = step["dispenses"]
            if (len(dispenses) != 1 or not isinstance(dispenses[0], dict)
                    or "stock" not in dispenses[0] or "source_well" in dispenses[0]):
                raise ValueError("Native transfer lineage with a bench environment requires one stock dispense")
            mix = dispenses[0].get("mix")
            if mix is not None and (not isinstance(mix, dict) or mix.get("repetitions", 0) != 0):
                raise ValueError("Native transfer lineage with a bench environment does not support inline mixing")
        if self.error_model:
            yield from self.pipette_with_error(step, device_id)
            return
        elapsed = duration(step["duration_s"])
        layered = self.liquid.get("dispense_inhomogeneity", 0.0)
        parameters = self.devices[device_id]["parameters"]
        transfers = []
        sample_records = []
        remaining = self.stock_volumes.copy()
        dispenses = step["dispenses"]
        if not dispenses:
            raise ValueError("A pipette step requires at least one dispense")
        settle_transfer_wells(self.clock, self.plate, dispenses)
        wells = self.plate.wells.copy()
        self._lineage_check_executor()
        for dispense in dispenses:
            well = dispense["well"]
            volume = number(dispense["volume_ul"], "dispense volume_ul", minimum=parameters["min_transfer_ul"])
            if volume > min(parameters["max_transfer_ul"], parameters["tip_capacity_ul"]):
                raise ValueError(f"Dispense exceeds transfer limit: {volume} µL")
            if not WELL_ID.fullmatch(well):
                raise ValueError(f"Invalid well: {well}")
            previous = wells.get(well, Well(0, 0))
            if previous.volume_ul + volume > self.plate.well_capacity_ul:
                raise ValueError(f"Insufficient destination capacity in {well}")
            if ("stock" in dispense) == ("source_well" in dispense):
                raise ValueError("A dispense requires one stock or one source well")
            source_id = dispense.get("source_well")
            stock_id = dispense.get("stock")
            source_well = wells.get(source_id)
            before_source = source_well
            source_stock = self.stocks.get(stock_id)
            source_contents = (source_well.components if source_well is not None
                               else source_stock.get("components", sample_state.EMPTY) if source_stock else sample_state.EMPTY)
            if (sample_types.handles_transfer(source_contents) or sample_types.handles_transfer(previous.components)
                    or previous.surface_components or previous.surface_material != "standard"
                    or (source_well is not None and (source_well.surface_components
                                                     or source_well.surface_material != "standard"))):
                if source_id is not None:
                    contents = source_well
                    if source_id == well or contents is None or contents.volume_ul < volume:
                        raise ValueError(f"Invalid or insufficient source well: {source_id}")
                else:
                    if stock_id not in remaining or volume > remaining[stock_id]:
                        raise ValueError(f"Unknown or insufficient stock: {stock_id}")
                    stock = self.stocks[stock_id]
                    contents = liquid_model.Reservoir(stock["dye_mM"], components=source_contents,
                                                       temperature_c=stock.get("temperature_c"))
                    remaining[stock_id] -= volume
                knobs = liquid_model.validate_knobs({**dispense, "tip": "new"},
                    min_transfer_ul=parameters["min_transfer_ul"], tip_capacity_ul=parameters["tip_capacity_ul"],
                    nominal_dest_ul=previous.volume_ul + volume, extended=True)
                result = liquid_model.transfer(contents, previous, None, volume, knobs, liquid_model.IDEAL,
                                               well_area_mm2=self.plate.well_area_mm2,
                                               event_key=("ideal_sample", well, len(sample_records)))
                if source_id is not None:
                    wells[source_id] = result.source
                wells[well] = result.dest
                self._lineage_dispense(wells, dispense, device_id, previous, before_source, volume)
                sample_records.append(result.record)
                if self.transfer_execution:
                    half_s = elapsed / (2 * len(dispenses))
                    transfers.append(self._staged_transfer(dispense, knobs, result.source, result.dest, result.tip,
                        result.loaded_tip, result.stock_drawn_ul, half_s, half_s,
                        source_before=before_source, dest_before=previous, incoming_temperature_c=contents.temperature_c,
                        record=result.record, machine=liquid_model.IDEAL, source_components=contents.components))
                continue
            if "source_well" in dispense:
                source = dispense["source_well"]
                contents = wells.get(source, Well(0, 0))
                if source == well or contents.volume_ul < volume:
                    raise ValueError(f"Invalid or insufficient source well: {source}")
                dye = contents.dye_nmol * (volume / contents.volume_ul)
                if layered and contents.inhomogeneity:
                    # Aspirating near the bottom of a layered well draws the denser lower layer.
                    dye = min(contents.dye_nmol, dye * (1 + contents.inhomogeneity))
                # Other components leave at the mean composition (sample_state.split).
                kept, moved = sample_state.split(contents.components, min(1.0, volume / contents.volume_ul))
                incoming_c = getattr(contents, "temperature_c", None)
                if layered:
                    wells[source] = sample_state.drained(contents, volume_ul=contents.volume_ul - volume,
                                                         dye_nmol=contents.dye_nmol - dye, components=kept)
                else:
                    # Temperature, trapped gas and meniscus stay with the well (sample_state.liquid_extras).
                    wells[source] = sample_state.drained(Well(contents.volume_ul - volume, contents.dye_nmol - dye,
                                                              components=kept, **sample_state.liquid_extras(contents)))
            else:
                stock = dispense["stock"]
                if stock not in remaining or volume > remaining[stock]:
                    raise ValueError(f"Unknown or insufficient stock: {stock}")
                remaining[stock] -= volume
                incoming_c = self.stocks[stock].get("temperature_c")
                dye = volume * self.stocks[stock]["dye_mM"]
                moved = liquid_model.Reservoir(0.0, components=self.stocks[stock].get("components", sample_state.EMPTY))
                moved = sample_state.components({name: sample_state.ComponentState(volume * item.amount, item.properties)
                                                 for name, item in moved.components.items()})
            arrived = sample_state.combine(previous.components, moved)
            extras = sample_state.liquid_extras(previous)
            if previous.lateral_contrast:
                total_dye = previous.dye_nmol + dye
                extras["lateral_contrast"] = previous.lateral_contrast * previous.dye_nmol / total_dye if total_dye else 0.0
            if incoming_c is not None or "temperature_c" in extras:
                extras["temperature_c"] = sample_state.mix_temperature(
                    previous.volume_ul, extras.get("temperature_c"), volume, incoming_c)
            if layered:
                total = previous.volume_ul + volume
                mixing = (layered * volume + previous.inhomogeneity * previous.volume_ul) / total
                wells[well] = replace(previous, volume_ul=total, dye_nmol=previous.dye_nmol + dye,
                                      inhomogeneity=min(1.0, mixing), components=arrived, **extras)
            else:
                wells[well] = Well(previous.volume_ul + volume, previous.dye_nmol + dye, components=arrived, **extras)
            self._lineage_dispense(wells, dispense, device_id, previous, before_source, volume)
            if self.transfer_execution:
                knobs = liquid_model.validate_knobs({"tip": "new", **dispense}, min_transfer_ul=parameters["min_transfer_ul"],
                    tip_capacity_ul=parameters["tip_capacity_ul"], nominal_dest_ul=previous.volume_ul + volume)
                half_s = elapsed / (2 * len(dispenses))
                tip = liquid_model.Tip()
                if knobs["tip"] == "reuse":
                    tip = transfers[-1].tip_after if transfers else self.tip
                    if tip is None:
                        raise ValueError("No tip is mounted; the first transfer needs tip: new")
                held_ul = tip.film_ul + volume
                loaded = liquid_model.Tip(held_ul, tip.film_dye_nmol + dye, max(tip.wet_max_ul, held_ul),
                                          sample_state.combine(moved, tip.film_components))
                transfers.append(self._staged_transfer(dispense, knobs, wells.get(dispense.get("source_well")),
                    wells[well], liquid_model.Tip(), loaded, volume, half_s, half_s,
                    source_before=before_source, dest_before=previous, incoming_temperature_c=incoming_c))

        self.active_device = device_id
        if transfers and isinstance(transfers[0], SettledTransfer):
            self.clock.commit_settlements(self.plate)
        yield self.snapshot("pipette_started"), None
        if self.transfer_execution:
            self.transfer_execution.run(self, transfers, after_write=lambda: self._after_pipette_write(step))
            yield self.snapshot("pipette_completed", dispense_count=len(dispenses)), None
            return
        self.time_s += elapsed
        self.stock_volumes = remaining
        self.actual_stock_volumes = remaining.copy()
        self.plate.wells.update(wells)
        self._lineage_commit()
        self._commit_pipette_settlements(step)
        if sample_records:
            self.liquid_records = getattr(self, "liquid_records", []) + sample_records
        # The ideal protocol has no tip reuse; each dispense uses a fresh tip.
        self.tips_used += len(dispenses)
        yield self.snapshot("pipette_completed", dispense_count=len(dispenses)), None

    def read_absorbance(self, step):
        device_id = self.device_at_plate(step["port"], "read_absorbance", "tray")
        reader = self.readers[device_id]
        wavelength, wells = step["wavelength_nm"], step["wells"]
        options = {name: step[name] for name in READ_OPTIONS["read_absorbance"] if name in step}
        reader.validate_read_selection(wavelength, wells)
        reader.validate_read_options(options, "read_absorbance")
        reader.advance_to(self.time_s)
        self.active_device = device_id
        if reader.inspect()["tray_open"]:
            reader.close_tray()
            yield self.snapshot("tray_closed"), None
        for event, job in read_steps(reader, wavelength, wells, **options):
            self.time_s = event["time_s"]
            yield self.snapshot(event["event"], job_id=f"{device_id}/{job['job_id']}"), job | {
                "job_id": f"{device_id}/{job['job_id']}",
            }
        return job["status"] == "completed"

    def read_fluorescence(self, step):
        device_id = self.device_at_plate(step["port"], "read_fluorescence", "tray")
        reader = self.readers[device_id]
        excitation, emission, gain, wells = step["excitation_nm"], step["emission_nm"], step["gain"], step["wells"]
        options = {name: step[name] for name in READ_OPTIONS["read_fluorescence"] if name in step}
        reader.validate_fluorescence_selection(excitation, emission, gain, wells)
        reader.validate_read_options(options, "read_fluorescence")
        reader.advance_to(self.time_s)
        self.active_device = device_id
        if reader.inspect()["tray_open"]:
            reader.close_tray()
            yield self.snapshot("tray_closed"), None
        for event, job in fluorescence_steps(reader, excitation, emission, gain, wells, **options):
            self.time_s = event["time_s"]
            yield self.snapshot(event["event"], job_id=f"{device_id}/{job['job_id']}"), job | {
                "job_id": f"{device_id}/{job['job_id']}",
            }
        return job["status"] == "completed"

    @staticmethod
    def set_access(device, is_open):
        """Open or close a lid, door or hood if the device has one. Returns whether it changed."""
        status = device.inspect()
        for flag in ACCESS_FLAGS:
            key = f"{flag}_open"
            command = getattr(device, f"{'open' if is_open else 'close'}_{flag}", None)
            if command and key in status and status[key] != is_open:
                command()
                return True
        return False

    def plate_device_at(self, port_id, capability):
        if self.extra_plates:
            pid = self.occupant(port_id)
            port = self.require_plate_port(port_id, plate=self.plate_by_id(pid) if pid is not None else None)
            present = pid is not None
        else:
            port = self.require_plate_port(port_id)
            present = self.location == port_id
        if not present or port.get("device") not in self.plate_devices:
            raise ValueError(f"{capability} requires the sample plate at a device port: {port_id}")
        self.require_capability(port["device"], capability)
        return port["device"], self.plate_devices[port["device"]]

    def plate_conditions(self):
        """Integrated clock: conditions of the sample plate where it is now (a device's, else the bench)."""
        port = self.ports.get(self.location) if self.location is not None else None
        device = self.plate_devices.get(port.get("device")) if port else None
        if device is not None and device._plate is self.plate:
            return device.plate_conditions(self.ambient)
        return self.ambient

    def _extra_conditions(self, pid):
        port = self.ports.get(self.extra_locations[pid])
        device = self.plate_devices.get(port.get("device")) if port else None
        if device is not None and device._plate is self.extra_plates[pid]:
            return device.plate_conditions(self.ambient)
        return self.ambient

    def settle(self):
        """Apply bench evaporation from the last settled time to now (integrated clock: advance it to now)."""
        executor = self.transfer_execution
        if executor and executor.lineage_tracers is not None:
            port = self.ports.get(self.location, {})
            shaker = self.plate_devices.get(port.get("device"))
            if type(shaker) is PlateShaker and shaker._plate is self.plate and (job_id := shaker._active) is not None:
                # The private start frame leaves the job active. Its shaking conditions are valid through
                # the deadline itself. Closing the frame resolves the job before settling any idle tail.
                deadline = shaker._truth[job_id]["fault_s"]
                if deadline is None:
                    deadline = shaker._jobs[job_id]["expected_finish_s"]
                if self.time_s > deadline:
                    raise ValueError("Resolve the active BioShake job before settling the workcell")
        if self.clock is not None:
            self.clock.advance_to(self.time_s)
            self._settled_s = max(self._settled_s, self.time_s)
            return
        if self.environment and self.time_s > self._settled_s:
            evaporate(self.plate, self.time_s - self._settled_s, temperature_c=self.environment["temperature_c"],
                      relative_humidity=self.environment["relative_humidity"], rng=self._environment_rng)
        self._settled_s = max(self._settled_s, self.time_s)

    def device_job(self, step, capability, start):
        device_id, device = self.plate_device_at(step["port"], capability)
        self.settle()
        device.advance_to(self.time_s)
        job_id = start(device)
        self.active_device = device_id
        action = step["action"]
        yield self.snapshot(f"{action}_started", job_id=job_id), None
        job = device.job_result(job_id)
        if job["status"] == "running":
            device.advance_to(job["expected_finish_s"])
            job = device.job_result(job_id)
        self.time_s = job["finished_s"]
        # A mid-run fault ends the job before its planned finish; keep the device clock with the workcell.
        device._time_s = min(device._time_s, self.time_s)
        if self.devices[device_id]["asset"] in CHAMBER_DEVICES:
            self._settled_s = self.time_s
        status = "completed" if job["status"] == "completed" else "failed"
        yield self.snapshot(f"{action}_{status}", job_id=job_id, device_job=job), None
        return status == "completed"

    def _native_lineage_shake(self, step, start):
        device_id, shaker = self.plate_device_at(step["port"], "shake_plate")
        if shaker._plate is not self.plate:
            raise ValueError("Native transfer lineage requires the plate seated in the BioShake nest")
        shaker._check_speed(step["speed_rpm"])  # Validate before comparing against the splash onset.
        self._lineage_shake_guard(step)
        # BioShake checks its parameters and interlocks before synchronizing either clock.
        job_id = start(shaker)
        self.settle()
        self.active_device = device_id
        try:
            yield self.snapshot("shake_plate_started", job_id=job_id), None
        except GeneratorExit:
            if shaker.job_result(job_id)["status"] == "running":
                shaker.stop_shake(now_s=self.time_s)
            self.settle()
            raise

        job = shaker.job_result(job_id)
        if job["status"] == "running":
            shaker.advance_to(job["expected_finish_s"])
            job = shaker.job_result(job_id)
        self.time_s = job["finished_s"]
        shaker._time_s = min(shaker._time_s, self.time_s)
        self.settle()
        status = "completed" if job["status"] == "completed" else "failed"
        yield self.snapshot(f"shake_plate_{status}", job_id=job_id, device_job=job), None
        return status == "completed"

    def recover_device(self, step):
        if step["device"] in self.readers:
            reader = self.readers[step["device"]]
            reader.advance_to(self.time_s)
            reader.recover()
        else:
            device = self.plate_devices[step["device"]]
            device.advance_to(self.time_s)
            device.recover()
        self.active_device = step["device"]
        yield self.snapshot("device_recovered", device=step["device"]), None

    # Zero-argument device commands an operator or agent may issue directly.
    DEVICE_COMMANDS = {"open_lid", "close_lid", "open_door", "close_door", "open_hood", "close_hood",
                       "load_counterbalance", "remove_counterbalance"}

    def device_command(self, step):
        device_id, command = step["device"], step["command"]
        if device_id not in self.plate_devices or command not in self.DEVICE_COMMANDS:
            raise ValueError(f"Unsupported device command: {device_id}.{command}")
        device = self.plate_devices[device_id]
        method = getattr(device, command, None)
        if method is None:
            raise ValueError(f"{device_id} has no command {command}")
        device.advance_to(self.time_s)
        method()
        self.active_device = device_id
        yield self.snapshot("device_command", device=device_id, command=command), None

    def execute_steps(self, steps):
        if self.transfer_failed:
            raise ValueError("Workcell halted after a transfer failure")
        _validate_steps(steps)
        for step in steps:
            executor = self.transfer_execution
            recovery = step["action"] in ("resume_dispense", "discard_loaded_tip")
            if executor and executor.pending and not recovery:
                if (step["action"] != "wait" or self.environment is None
                        or not isinstance(executor.pending, SettledTransfer)):
                    raise ValueError("Dispense pending; resolve the loaded tip before starting another step")
                target_s = self.time_s + duration(step.get("duration_s"))
                if not isfinite(target_s) or target_s <= max(self.time_s, self.clock.time_s):
                    raise ValueError("Wait must advance to a finite time")
                self.time_s = target_s
                self.settle()
                yield self.snapshot("wait_completed"), None
                continue
            # The private fixture requires explicit moves to the pipette and shaker. Check
            # placement and open-plate splash before transport or clock settlement.
            staged = (executor and executor.lineage_tracers is not None
                      and (step["action"] in ("pipette", "shake_plate") or recovery))
            if not staged:
                for target in self.transport_plan(step):
                    self.settle()
                    if not (yield from self.auto_move(target)):
                        return False
                self.settle()
            completed = True
            match step["action"]:
                case "move_plate":
                    completed = yield from self.move_plate(step["target"], commands=step.get("arm_commands"))
                case "discard_loaded_tip":
                    if not self.transfer_execution:
                        raise ValueError("No interrupted dispense")
                    self.transfer_execution.discard(self)
                    yield self.snapshot("loaded_tip_discarded"), None
                case "resume_dispense":
                    if not self.transfer_execution:
                        raise ValueError("No interrupted dispense")
                    self.transfer_execution.finish(self)
                    yield self.snapshot("pipette_completed", dispense_count=1), None
                case "pipette":
                    yield from self.pipette(step)
                case "read_absorbance":
                    completed = yield from self.read_absorbance(step)
                case "read_fluorescence":
                    completed = yield from self.read_fluorescence(step)
                case "run_assay":
                    completed = yield from self.device_job(step, "run_assay", lambda device: device.run(
                        step["assay_command"], now_s=self.time_s))
                case "capture_rgb":
                    completed = yield from self.device_job(step, "capture_rgb", lambda device: device.start_capture(
                        step["well"], now_s=self.time_s))
                case "shake_plate":
                    def start_shake(device):
                        return device.shake(step["speed_rpm"], step["duration_s"], *(
                            [step["temperature_c"]] if "temperature_c" in step else []), now_s=self.time_s)

                    if staged:
                        completed = yield from self._native_lineage_shake(step, start_shake)
                    else:
                        self._lineage_shake_guard(step)
                        completed = yield from self.device_job(step, "shake_plate", start_shake)
                case "incubate_plate":
                    completed = yield from self.device_job(step, "incubate_plate", lambda device: device.incubate(
                        step["temperature_c"], step["duration_s"], now_s=self.time_s))
                case "centrifuge_plate":
                    completed = yield from self.device_job(step, "spin_plate", lambda device: device.spin(
                        step["rcf_g"], step["duration_s"], now_s=self.time_s))
                case "seal_plate":
                    completed = yield from self.device_job(step, "seal_plate", lambda device: device.seal(
                        step["temperature_c"], step["time_s"], now_s=self.time_s))
                case "peel_plate":
                    completed = yield from self.device_job(step, "peel_plate", lambda device: device.peel(now_s=self.time_s))
                case "wash_plate":
                    completed = yield from self.device_job(step, "wash_plate", lambda device: device.wash(
                        step["cycles"], step["volume_ul"], now_s=self.time_s))
                case "recover_device":
                    yield from self.recover_device(step)
                case "device_command":
                    yield from self.device_command(step)
                case action:
                    raise ValueError(f"Unknown workflow action: {action}")
            if not completed:
                return False
        self.settle()
        return True

    def execute_protocol(self, protocol):
        if type(protocol["schema_version"]) is not int or protocol["schema_version"] != 1:
            raise ValueError("Unsupported protocol schema version")
        if protocol["plate_id"] != self.plate.id:
            raise ValueError(f"Protocol plate is not available: {protocol['plate_id']}")
        _validate_steps(protocol["steps"])
        return (yield from self.execute_steps(protocol["steps"]))

    def events(self):
        yield self.snapshot("workflow_ready"), None
        if not (yield from self.execute_steps(self.steps)):
            yield self.snapshot("workflow_halted"), None
            return
        self.active_device = None
        yield self.snapshot("workflow_completed"), None


def load_workcell(layout_path=DEFAULT_LAYOUT, workflow_path=DEFAULT_WORKFLOW, *, workcell_factory=Workcell):
    return workcell_factory(
        load_toml(ROOT / "instrument_assets.toml")["instruments"],
        load_toml(layout_path),
        load_toml(workflow_path),
    )


def collect_run(workcell):
    timeline, reads = [], {}
    for event, job in workcell.events():
        timeline.append(event)
        if job:
            reads[job["job_id"]] = job
    return {
        "workcell": workcell.layout_id, "workflow": workcell.workflow_id,
        "timeline": timeline, "reads": list(reads.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layout", type=Path, default=DEFAULT_LAYOUT)
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW)
    parser.add_argument("--executor", choices=("native", "plr"), default="native")
    parser.add_argument("--fail-on-halt", action="store_true",
                        help="exit with status 1 when the workflow halts, after printing the JSON result")
    args = parser.parse_args()
    try:
        workcell = load_workcell(args.layout, args.workflow)
        workcell.configure_executor(args.executor)
        result = collect_run(workcell)
        print(json.dumps(result, indent=2, allow_nan=False))
        if args.fail_on_halt and result["timeline"][-1]["event"] == "workflow_halted":
            parser.exit(1)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(2, f"Workcell error: {error}\n")


if __name__ == "__main__":
    main()
