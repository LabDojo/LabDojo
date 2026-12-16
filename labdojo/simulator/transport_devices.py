"""Sample transport display assets (transport_assets.toml): a planar motor platform, a rail-mounted arm,
standalone Brooks PreciseFlex 400 arm variants (750 mm Z stroke, 1160 mm Z stroke, and extended arm with 1160 mm Z
stroke), a generic bench-top plate hotel, a UFACTORY xArm 6 collaborative arm and a planar motor plate line.

These eight display assets are outside the workcell routes, example workflows and scored tasks. Simulated workflows
move plates between instruments using the configured arm routes (``[[routes]]``). The panel shows each display asset's
3D model and demonstration.

The generic bench-top plate hotel uses project-generated meshes and demonstrates plate storage and retrieval.
Its sources are listed in docs/surveys/plate_hotel_survey.md.

The plate line (maglev_line) is an assembly manifest (models/workcells/maglev_line/maglev_line.toml, built by
tools/build_maglev_line.py): 12 stations on a ring of planar motor tiles, three routes and eight PreciseFlex 400
arms, played as a 192 s loop (docs/design/transport_line_design.md).

Each asset has a manual in the batch form (station_catalog.py) and a read-only preview layer that answers
get_status, so the shared manual and layer checks cover it. Nothing here moves a plate, keeps time or changes a
sample. Sources: docs/surveys/transport_survey.md, docs/evidence/pf400_stroke_dimensions.md and
panel/models/LICENSE-pylabrobot-pf400.
"""

from copy import deepcopy
import json
from math import isfinite

from labdojo.simulator.device_commands import DefinedExecutionError, SilaError, ValidationError
from labdojo.tools.plate_hotel_spec import LEVELS, MANUAL_URL, STACKERS

ASSETS = ("planar_motor_platform", "rail_arm", "pf400_z750", "pf400_z1160", "pf400_ext_z1160", "plate_hotel",
          "ufactory_xarm6", "maglev_line")

STATUS = "仅展示，未接入实验流程，可供二次开发 (display only; not connected to any workflow; open for further development)"

# What a later integration would have to model for the planar motor platform and the rail-mounted arm.
# The plate hotel lists its own requirements in INFO.
FUTURE_MODELLING = {
    "capacity": "how many plates can be on the transport at once (movers on the platform; one plate in the arm's gripper)",
    "run_time": "transfer time from path length, speed and acceleration (mover or rail carriage and arm moves)",
    "queueing": "occupancy of paths, crossings and load positions; plates waiting while another passes",
    "faults": "jammed or dropped plates, stopped movers or carriage, gripper misses and barcode read failures",
    "temperature": "plate temperature while on the transport (a planar motor stator warms up under load)",
    "evaporation": "evaporation from open plates during transit and while waiting",
}

INFO = {
    "planar_motor_platform": {
        "label": ("Planar motor transport platform (generic, with a PreciseFlex 400, CLARIOstar Plus and Lionheart FX, "
                  "display only)"),
        "purpose": "Carry SBS microplates between instrument load positions on independently driven magnetic movers.",
        "principle": ("Square stator tiles form a flat drive surface; each mover carries one plate and levitates a few "
                      "millimetres above the tiles, moving in two dimensions under its own command. Movers can take "
                      "different paths and wait for each other at crossings. At the station a PreciseFlex 400 arm "
                      "takes the plate from the mover and loads the instrument."),
        "operation": [
            "Display only: the panel plays one demonstration in which two movers bring their plates to the docks in "
            "front of a CLARIOstar Plus and a Lionheart FX; one mover waits at a crossing while the other passes. The "
            "reader tray opens, a PreciseFlex 400 (ChemLab-Assets model, CC BY-NC 4.0, non commercial) takes the plate "
            "from the mover and places it on the tray, and the tray closes; then the imager lid opens and its stage "
            "comes out, the arm takes the other plate from its mover, turns it and places it on the stage, and the stage "
            "goes back in. Each transfer reaches out, goes down, grips, lifts, turns, sets down, releases and withdraws. "
            "The reader is a ChemLab-Assets model too (CC BY-NC 4.0); the Lionheart FX is the project's own preview.",
            "No command moves a mover. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
    "rail_arm": {
        "label": "Rail-mounted plate transfer arm (PreciseFlex 400 on a rail, display only)",
        "purpose": "Move SBS microplates between instruments placed along a linear rail.",
        "principle": ("A carriage travels along a linear rail and carries a PreciseFlex 400 SCARA arm (vertical axis, "
                      "shoulder, elbow and wrist joints, parallel gripper); the arm picks a plate from one instrument's "
                      "plate position and places it at another's."),
        "operation": [
            "Display only: the panel plays one demonstration in which the carriage drives to an Opentrons Flex, the arm "
            "reaches in and picks the plate from slot D3, the carriage drives to a CLARIOstar Plus, its tray opens, the "
            "arm places the plate on the tray and the tray closes (an a4S stands at the end of the rail).",
            "No command moves the carriage or the arm. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
    "pf400_z750": {
        "label": "Brooks PreciseFlex 400 plate transfer arm (750 mm Z stroke, standard links, display only)",
        "purpose": "Move SBS microplates vertically across stacked decks or tall instruments and horizontally between adjacent stations.",
        "principle": ("A 4-axis SCARA robotic arm with a 750 mm vertical Z column (1029 mm total height), standard "
                      "225 mm and 210 mm horizontal links (579 mm horizontal reach with the 144 mm s23 gripper tool), "
                      "shoulder, elbow and wrist rotary joints, and a parallel servo gripper. J2 is limited to +-90 deg (the manual "
                      "gives +-93 deg) so the upper arm keeps 10 mm from the column; J3 +-168 deg."),
        "operation": [
            "Display only: the panel raises the Z carriage (pf400__j1_z) to the top of its 750 mm stroke and lowers it "
            "back to the origin.",
            "No command moves the arm. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
    "pf400_z1160": {
        "label": "Brooks PreciseFlex 400 plate transfer arm (1160 mm Z stroke, standard links, display only)",
        "purpose": "Move SBS microplates vertically across tall stacks or multi-level workcells and horizontally between adjacent stations.",
        "principle": ("A 4-axis SCARA robotic arm with an 1160 mm vertical Z column (1439 mm total height), standard "
                      "225 mm and 210 mm horizontal links (579 mm horizontal reach with the 144 mm s23 gripper tool), "
                      "shoulder, elbow and wrist rotary joints, and a parallel servo gripper. J2 is limited to +-90 deg (the manual "
                      "gives +-93 deg) so the upper arm keeps 10 mm from the column; J3 +-168 deg."),
        "operation": [
            "Display only: the panel raises the Z carriage (pf400__j1_z) to the top of its 1160 mm stroke and lowers it "
            "back to the origin.",
            "No command moves the arm. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
    "pf400_ext_z1160": {
        "label": "Brooks PreciseFlex 400 plate transfer arm (extended arm, 1160 mm Z stroke, display only)",
        "purpose": "Move SBS microplates across wider benches and tall multi-level stacks in self-driving lab workcells.",
        "principle": ("A 4-axis SCARA robotic arm with an 1160 mm vertical Z column (1439 mm total height), extended "
                      "302 mm and 289 mm horizontal links (734 mm horizontal reach with the s23 gripper tool), "
                      "shoulder, elbow and wrist rotary joints, and a parallel servo gripper. J2 is limited to +-90 deg "
                      "(the manual gives +-93 deg) so the upper arm keeps 10 mm from the column; J3 +-168 deg. "
                      "Matches a long column, extended arm setup used in published self-driving labs."),
        "operation": [
            "Display only: the panel raises the Z carriage (pf400__j1_z) to the top of its 1160 mm stroke and lowers it "
            "back to the origin.",
            "No command moves the arm. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
    "plate_hotel": {
        "label": "Generic bench-top plate hotel",
        "purpose": "Store standard SBS microplates and hand them off to an external robot at the rear transfer station.",
        "principle": (
            "Two stackers hold 44 plates in total, with 22 levels per stacker at a pitch of 23 mm. An elevator "
            "aligns with the target level, a turn drive faces a stacker or the rear robot gate, and a radial slide "
            "moves the plate along its long axis. The preview model's transfer station seats the plate 206 mm "
            "above the bench, including the 6 mm illustrative base."
        ),
        "operation": [
            "Display only: the panel opens the front and inner glass doors, retrieves a plate from level 10 of "
            "the left stacker, moves it through the rear robot gate to the shared transfer station, returns it "
            "to its original level and closes the doors.",
            "No command moves the plate or the doors. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
        "future_modelling": {
            "capacity": "stacker capacity, occupancy by level and handoff interlocks at the shared transfer station",
            "run_time": ("access time for one storage or retrieval operation. The StoreX manual STX_V0713 "
                         "(p. 27) lists an approximate maximum of 12 seconds for the STX40 UHS option"),
            "temperature": "temperature and humidity during storage and door opening, and recovery after closing",
            "faults": "failed transfers, plate jams and the plate location after recovery",
        },
    },
    "ufactory_xarm6": {
        "label": "UFACTORY xArm 6 collaborative arm",
        "purpose": "Show how a six-axis collaborative arm can orient its flange for a plate handoff.",
        "principle": (
            "Six revolute joints move the flange. The vendor lists a 700 mm reach, 5 kg payload, "
            "+/-0.1 mm repeatability and 12.5 kg arm weight. Joint frames and limits follow the "
            "UFACTORY xarm_ros2 URDF defaults at commit ac736c92b02de7ca7e0be6f737d77d46707464d8."
        ),
        "operation": [
            "Display only: the panel turns J1 through J6 in order to an illustrative plate-pick pose, "
            "then returns the joints to zero in reverse order. No gripper or plate is moved.",
            "No command moves the arm. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
        "future_modelling": {
            "gripper": "tool geometry, plate grip and handoff conditions",
            "run_time": "joint motion and the time for each pick and placement",
            "reach": "reachable poses with the selected tool, plate and workcell layout",
            "collisions": "clearance along trajectories for the arm, tool, plate and workcell equipment",
        },
    },
    "maglev_line": {
        "label": "Planar motor plate line (display only)",
        "purpose": "Illustrate SBS microplate transfers for an absorbance assay, cell imaging, and a reagent read.",
        "principle": ("Independently driven movers carry plates around a ring of planar motor tiles. Movers can "
                      "queue off the travel lane, and PreciseFlex 400 arms transfer plates at the docks."),
        "operation": [
            "Display only: the 192 s loop shows 12 stations and eight PreciseFlex 400 arms. Nine of ten movers "
            "circulate, with one spare at the manual station. The assay and imaging routes share an Opentrons Flex "
            "and two IKA KS 4000 i control shakers. Blue reagent plates go from the hotel into a CLARIOstar Plus "
            "tray and back to the hotel. The timing is compressed for display.",
            "No command moves any mover, arm or plate. get_status reports that the asset is a preview.",
        ],
        "preconditions": ["None: the asset is not part of any workcell."],
    },
}

STATUS_FIELDS = {
    "state": "always 'preview': the asset takes no commands that act",
    "display_only": "true: not connected to any workflow",
    "status": "the display-only statement",
}


def manual(asset):
    """Agent-visible manual in the batch form: purpose, principle, operation, the one command, returns, no errors."""
    info = INFO[asset]
    return {
        "asset": asset, "label": info["label"], "status": STATUS, "purpose": info["purpose"],
        "principle": info["principle"], "operation": list(info["operation"]),
        "preconditions": list(info["preconditions"]), "positions": {},
        "settings": {},
        "commands": {"get_status": {"kind": "generic", "description": "report the preview state of the asset",
                                    "returns": dict(STATUS_FIELDS)}},
        "returns": {"get_status": dict(STATUS_FIELDS)},
        "errors": [],
        "future_modelling": dict(info.get("future_modelling", FUTURE_MODELLING)),
    }


def manual_text(asset):
    return json.dumps(manual(asset), ensure_ascii=False, indent=1)


class PreviewLayer:
    """Read-only layer over the display assets: get_status only. call() raises SilaError subclasses."""

    def __init__(self, devices=None):
        self.devices = dict(devices or {asset: asset for asset in ASSETS})

    def describe(self):
        return {"devices": {device: {"asset": asset, "manual": manual(asset)} for device, asset in self.devices.items()},
                "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix"}}

    def call(self, device, command, arguments=None):
        if device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if command != "get_status":
            raise ValidationError("command", f"{device} has no command {command!r}", "use one of get_status")
        if arguments:
            raise ValidationError("arguments", "get_status takes no arguments", "pass {}")
        return {"state": "preview", "display_only": True, "status": STATUS}


def preview_layer(seed=0):
    """(layer, {device ID: asset}) for unified_layer.station_layer; the seed is unused (nothing is drawn)."""
    layer = PreviewLayer()
    return layer, dict(layer.devices)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Print the manual of a transport display asset.")
    parser.add_argument("--manual", choices=ASSETS, help="asset key (default: list the assets)")
    options = parser.parse_args(argv)
    if options.manual:
        print(manual_text(options.manual))
    else:
        for asset in ASSETS:
            print(f"{asset}: {INFO[asset]['label']}")


if __name__ == "__main__":
    main()


# CLI-only entries keep the existing display manuals and preview layer unchanged.
CLI_INFO = {
    "maglev_line_executable": {
        "asset": "maglev_line",
        "label": "Single-mover planar motor plate line",
        "purpose": "Drive one plate around the line and hand it off to the instrument at its dock.",
        "principle": "One mover follows the outer lane clockwise. A line-mounted PF400 serves each executable "
                     "instrument dock. Move the empty mover to a dock before unloading its instrument.",
        "operation": ["Inspect the mover and arm custody after a failed move. Recover the line before resuming."],
        "preconditions": ["The mover must be at the instrument's own dock for a handoff."],
        "returns": {},
    },
    "planar_motor_platform_executable": {
        **manual("planar_motor_platform"),
        "principle": "Four movers share a 3 by 3 grid. Each move follows a fixed path with no automatic detour. "
                     "The PF400 hands off at the reader and imager docks. Inspect mover positions after recovery.",
    },
    "rail_arm": {
        "purpose": INFO["rail_arm"]["purpose"],
        "principle": INFO["rail_arm"]["principle"],
    },
    "plate_hotel": {
        "purpose": INFO["plate_hotel"]["purpose"],
        "principle": (
            "Two stackers hold 44 plates. The handler moves the task plate between its storage slot and the rear "
            "transfer station. The external arm uses that station regardless of front door position. After a jam, "
            "recover returns the plate to its original port and slot."
        ),
    },
    "arx_x5": {
        "label": "ARX X5 robot arm",
        "purpose": "Show the ARX X5 robot arm in the RoboDojo preview.",
        "principle": ("The preview represents the gripper with two simulated joints. The model year and "
                      "the mapping to the manufacturer's gripper controls remain unverified."),
        "operation": ["The RoboDojo preview has no online device operations."],
        "preconditions": ["None for preview queries."],
    },
}


def cli_manual(asset):
    """Return manual information for a CLI transport query station."""
    return deepcopy(CLI_INFO[asset]) if asset in CLI_INFO else manual(asset)


# ---------------------------------------------------------------- PlateHotel (Stage 3A-4b opt-in official_ops kernel)

_HOTEL_SURVEY = "docs/surveys/plate_hotel_survey.md"
OFFICIAL_OPS_PARAMETERS = {
    "plate_hotel.stackers": {
        "value": STACKERS, "unit": "stacker", "evidence": "spec",
        "source": f"{MANUAL_URL} p. 28 and {_HOTEL_SURVEY}: dual-stacker bench-top plate hotel",
        "affects": "板库堆叠架数量",
    },
    "plate_hotel.levels_per_stacker": {
        "value": LEVELS, "unit": "slot", "evidence": "spec",
        "source": f"{MANUAL_URL} p. 28 and {_HOTEL_SURVEY}: 22 levels per stacker (44 slots total)",
        "affects": "每组堆叠架板位数",
    },
    "plate_hotel.home_elevator_s": {
        "value": 8.0, "unit": "s", "evidence": "assumption",
        "source": f"{MANUAL_URL}: elevator, turn drive and fork homing initialization duration",
        "affects": "板库机械手回零耗时",
    },
    "plate_hotel.scan_inventory_s": {
        "value": 12.0, "unit": "s", "evidence": "assumption",
        "source": f"{MANUAL_URL}: optical shelf-occupancy inventory scan across all 44 levels",
        "affects": "板库在位光学盘点耗时",
    },
    "plate_hotel.transfer_s": {
        "value": 12.0, "unit": "s", "evidence": "spec",
        "source": f"{MANUAL_URL} p. 27: approximate maximum 12 s access time for STX40 UHS transfer",
        "affects": "单次存板或取板转运耗时",
    },
}


def _hp(name):
    return OFFICIAL_OPS_PARAMETERS[f"plate_hotel.{name}"]["value"]


HOTEL_RACKS = ("L", "R")[:STACKERS]
HOTEL_SLOTS = tuple(f"{rack}{level:02d}" for rack in HOTEL_RACKS for level in range(1, LEVELS + 1))
HOTEL_SLOT_SET = frozenset(HOTEL_SLOTS)

HOTEL_ERRORS = {
    "CommandRejected": "The plate hotel refused the command; see message.",
    "DeviceBusy": "The plate hotel is running a job; wait for it to finish or cancel it.",
    "DeviceFaulted": "The plate hotel is faulted; call recover first.",
    "CarrierMissing": "No plate is present at the requested transfer station or slot.",
    "SlotOccupied": "The target storage slot is already occupied or reserved.",
    "SlotInvalid": "The slot name is outside L01..L22 and R01..R22.",
    "ElevatorNotHomed": "The hotel elevator is not homed; call home_elevator first.",
    "FrontDoorOpen": "The front service door is open; close_front_door before moving the internal handler.",
    "NoActiveJob": "The plate hotel has no running job.",
}


class PlateHotelError(DefinedExecutionError):
    """DefinedExecutionError for PlateHotel (keeps device_commands.DEFINED_ERRORS unchanged)."""

    def __init__(self, error_id, message, fix=None):
        if error_id not in HOTEL_ERRORS:
            raise AssertionError(f"undeclared PlateHotel error id {error_id}")
        SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.error_id = error_id


class PlateHotel:
    """Generic bench-top 44-slot plate hotel with opt-in official_ops homing, door interlocks and inventory scan."""

    key = "plate_hotel"
    faults = ("handler_jam",)

    def __init__(self, *, instance_id="plate_hotel", seed=0, reserved_slots=(), hidden_occupied_slots=(),
                 faults=None, official_ops=False):
        self.id = instance_id
        self.seed = seed
        self.official_ops = bool(official_ops)
        reserved = tuple(sorted(set(reserved_slots)))
        hidden = tuple(sorted(set(hidden_occupied_slots)))
        for slot in (*reserved, *hidden):
            if slot not in HOTEL_SLOT_SET:
                raise ValueError(f"unknown plate_hotel slot {slot!r}")
        if set(reserved) & set(hidden):
            raise ValueError("reserved_slots and hidden_occupied_slots must be disjoint")
        self._reserved = frozenset(reserved)
        self._hidden_occupied = frozenset(hidden)
        self._state = "idle"
        self._time_s = 0.0
        self._front_door_open = False
        self._transfer_gate_open = False
        self._elevator_homed = False
        self._inventory_scanned = False
        self._transfer_plate = None
        self._handler_plate = None
        self._slots = {slot: None for slot in HOTEL_SLOTS}
        self._jobs = {}
        self._truth = {}
        self._active = None
        self._jam_origin = None  # ("transfer", None) or ("slot", slot)
        self._faults = {}
        for job_number, name in (faults or {}).items():
            if name not in self.faults:
                raise ValueError(f"plate_hotel has no fault {name!r}")
            self._faults[int(job_number)] = name

    def _check_time(self, now_s):
        if now_s is None:
            return self._time_s
        if type(now_s) not in (int, float) or not isfinite(now_s) or now_s < self._time_s:
            raise ValueError("The simulation clock must advance monotonically")
        return float(now_s)

    def _require_idle(self, *, check_door=False, check_homed=False):
        if self._state == "faulted":
            raise PlateHotelError("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        if self._state == "running":
            raise PlateHotelError("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job or cancel it")
        if check_door and self.official_ops and self._front_door_open:
            raise PlateHotelError("FrontDoorOpen", f"{self.id} front service door is open",
                                  "call close_front_door before operating the internal handler")
        if check_homed and self.official_ops and not self._elevator_homed:
            raise PlateHotelError("ElevatorNotHomed", f"{self.id} elevator is not homed",
                                  "call home_elevator before scanning or moving plates")

    def inspect(self):
        stored = {slot: getattr(plate, "id", str(plate)) for slot, plate in self._slots.items() if plate is not None}
        occupied = set(self._reserved) | set(stored)
        if self.official_ops and self._inventory_scanned:
            occupied |= self._hidden_occupied
        view = {
            "device_id": self.id,
            "asset": self.key,
            "state": self._state,
            "time_s": self._time_s,
            "front_door_open": self._front_door_open,
            "transfer_plate_id": getattr(self._transfer_plate, "id", None) if self._transfer_plate is not None else None,
            "stored_plates": stored,
            "occupied_slots": sorted(occupied),
            "reserved_slots": sorted(self._reserved),
            "active_job": self._active,
        }
        if self.official_ops:
            view["elevator_homed"] = self._elevator_homed
            view["inventory_scanned"] = self._inventory_scanned
            view["transfer_gate_open"] = self._transfer_gate_open
        return view

    def truth(self):
        return {
            "jobs": deepcopy(self._truth),
            "hidden_occupied_slots": sorted(self._hidden_occupied),
            "handler_plate_id": getattr(self._handler_plate, "id", None) if self._handler_plate is not None else None,
        }

    def job_result(self, job_id):
        if job_id not in self._jobs:
            raise ValueError(f"Unknown job: {job_id}")
        return deepcopy(self._jobs[job_id])

    def load_transfer(self, plate):
        self._require_idle()
        if self._transfer_plate is not None:
            raise PlateHotelError("SlotOccupied", f"{self.id}.transfer already holds a plate", "store or unload it first")
        self._transfer_plate = plate
        return self.inspect()

    def unload_transfer(self):
        self._require_idle()
        if self._transfer_plate is None:
            raise PlateHotelError("CarrierMissing", f"{self.id}.transfer is empty", "retrieve or load a plate first")
        plate, self._transfer_plate = self._transfer_plate, None
        return plate

    def open_front_door(self, *, now_s=None):
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise PlateHotelError("DeviceBusy", f"{self.id} is running {self._active}", "wait before opening the front door")
        self._time_s = now_s
        self._front_door_open = True
        if self.official_ops:
            self._inventory_scanned = False
        return {"front_door_open": True}

    def close_front_door(self, *, now_s=None):
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise PlateHotelError("DeviceBusy", f"{self.id} is running {self._active}", "wait before closing the front door")
        self._time_s = now_s
        self._front_door_open = False
        return {"front_door_open": False}

    def open_transfer_gate(self, *, now_s=None):
        if not self.official_ops:
            raise PlateHotelError("CommandRejected", f"{self.id} open_transfer_gate requires official_ops=True",
                                  "construct PlateHotel with official_ops=True")
        now_s = self._check_time(now_s)
        self._require_idle()
        self._time_s = now_s
        self._transfer_gate_open = True
        return {"transfer_gate_open": True}

    def close_transfer_gate(self, *, now_s=None):
        if not self.official_ops:
            raise PlateHotelError("CommandRejected", f"{self.id} close_transfer_gate requires official_ops=True",
                                  "construct PlateHotel with official_ops=True")
        now_s = self._check_time(now_s)
        self._require_idle()
        self._time_s = now_s
        self._transfer_gate_open = False
        return {"transfer_gate_open": False}

    def _start_job(self, command, now_s, duration_s, parameters, *, extra_truth=None):
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        fault = self._faults.pop(number, None) if command in ("store", "retrieve") else None
        job = {
            "job_id": job_id, "command": command, "status": "running", "parameters": dict(parameters),
            "started_s": now_s, "expected_finish_s": now_s + duration_s,
        }
        self._time_s = now_s
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": fault, "target_s": duration_s, **(extra_truth or {})}
        self._active = job_id
        self._state = "running"
        return job_id

    def home_elevator(self, *, now_s=None):
        if not self.official_ops:
            raise PlateHotelError("CommandRejected", f"{self.id} home_elevator requires official_ops=True",
                                  "construct PlateHotel with official_ops=True")
        now_s = self._check_time(now_s)
        self._require_idle(check_door=True)
        return self._start_job("home_elevator", now_s, _hp("home_elevator_s"), {})

    def scan_inventory(self, *, now_s=None):
        if not self.official_ops:
            raise PlateHotelError("CommandRejected", f"{self.id} scan_inventory requires official_ops=True",
                                  "construct PlateHotel with official_ops=True")
        now_s = self._check_time(now_s)
        self._require_idle(check_door=True, check_homed=True)
        return self._start_job("scan_inventory", now_s, _hp("scan_inventory_s"), {})

    def store(self, slot, *, now_s=None):
        now_s = self._check_time(now_s)
        self._require_idle(check_door=True, check_homed=True)
        if slot not in HOTEL_SLOT_SET:
            raise PlateHotelError("SlotInvalid", f"unknown slot {slot!r}", "use L01..L22 or R01..R22")
        if self._transfer_plate is None:
            raise PlateHotelError("CarrierMissing", f"{self.id}.transfer has no plate to store", "load a plate at transfer first")
        if slot in self._reserved or self._slots[slot] is not None:
            raise PlateHotelError("SlotOccupied", f"slot {slot} is already occupied", "choose a free slot")
        if self.official_ops and self._inventory_scanned and slot in self._hidden_occupied:
            raise PlateHotelError("SlotOccupied", f"slot {slot} is occupied (discovered by scan_inventory)", "choose a free slot")
        plate = self._transfer_plate
        self._transfer_plate = None
        self._handler_plate = plate
        collision = self.official_ops and (not self._inventory_scanned) and (slot in self._hidden_occupied)
        return self._start_job(
            "store", now_s, _hp("transfer_s"),
            {"slot": slot, "plate_id": getattr(plate, "id", str(plate))},
            extra_truth={"collision": collision, "origin": ("transfer", None)},
        )

    def retrieve(self, slot, *, now_s=None):
        now_s = self._check_time(now_s)
        self._require_idle(check_door=True, check_homed=True)
        if slot not in HOTEL_SLOT_SET:
            raise PlateHotelError("SlotInvalid", f"unknown slot {slot!r}", "use L01..L22 or R01..R22")
        if self._slots[slot] is None:
            raise PlateHotelError("CarrierMissing", f"slot {slot} holds no stored plate", "choose an occupied stored slot")
        if self._transfer_plate is not None:
            raise PlateHotelError("SlotOccupied", f"{self.id}.transfer already holds a plate", "unload transfer first")
        plate = self._slots[slot]
        self._slots[slot] = None
        self._handler_plate = plate
        return self._start_job(
            "retrieve", now_s, _hp("transfer_s"),
            {"slot": slot, "plate_id": getattr(plate, "id", str(plate))},
            extra_truth={"collision": False, "origin": ("slot", slot)},
        )

    def _settle(self, job, end_s, *, cancelled):
        elapsed_s = max(0.0, end_s - job["started_s"])
        tr = self._truth[job["job_id"]]
        cmd = job["command"]
        completed = (not cancelled) and elapsed_s >= tr["target_s"] - 1e-6
        if cmd == "home_elevator":
            if completed:
                self._elevator_homed = True
            result = {"completed": completed, "elevator_homed": self._elevator_homed, "elapsed_s": round(elapsed_s, 3)}
            job.update(status="cancelled" if cancelled else "completed", finished_s=end_s, elapsed_s=elapsed_s, result=result)
            self._state = "idle"
            self._active = None
            return
        if cmd == "scan_inventory":
            discovered = []
            if completed:
                self._inventory_scanned = True
                discovered = sorted(self._hidden_occupied)
            result = {
                "completed": completed, "inventory_scanned": self._inventory_scanned,
                "newly_discovered_slots": discovered,
                "occupied_slots": self.inspect()["occupied_slots"],
                "elapsed_s": round(elapsed_s, 3),
            }
            job.update(status="cancelled" if cancelled else "completed", finished_s=end_s, elapsed_s=elapsed_s, result=result)
            self._state = "idle"
            self._active = None
            return
        slot = job["parameters"]["slot"]
        origin_kind, origin_slot = tr["origin"]
        if cancelled:
            if origin_kind == "transfer":
                self._transfer_plate = self._handler_plate
            else:
                self._slots[origin_slot] = self._handler_plate
            self._handler_plate = None
            job.update(status="cancelled", finished_s=end_s, elapsed_s=elapsed_s,
                       result={"slot": slot, "completed": False, "elapsed_s": round(elapsed_s, 3)})
            self._state = "idle"
            self._active = None
            return
        if tr.get("collision") or tr.get("fault") == "handler_jam":
            err = "slot_collision" if tr.get("collision") else "handler_jam"
            self._jam_origin = tr["origin"]
            if self.official_ops:
                self._elevator_homed = False
            job.update(status="failed", finished_s=end_s, elapsed_s=elapsed_s, error=err,
                       result={"slot": slot, "completed": False, "elapsed_s": round(elapsed_s, 3)})
            self._state = "faulted"
            self._active = None
            return
        if cmd == "store":
            self._slots[slot] = self._handler_plate
        else:
            self._transfer_plate = self._handler_plate
        self._handler_plate = None
        job.update(status="completed", finished_s=end_s, elapsed_s=elapsed_s,
                   result={"slot": slot, "plate_id": job["parameters"]["plate_id"],
                           "completed": True, "elapsed_s": round(elapsed_s, 3)})
        self._state = "idle"
        self._active = None

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        if self._active is not None:
            job = self._jobs[self._active]
            if now_s >= job["expected_finish_s"] - 1e-9:
                self._settle(job, job["expected_finish_s"], cancelled=False)
        self._time_s = max(self._time_s, now_s)
        return self.inspect()

    def cancel(self, *, now_s=None):
        now_s = self._check_time(now_s)
        if self._active is None:
            raise PlateHotelError("NoActiveJob", f"{self.id} has no running job", "start a job first")
        job_id = self._active
        self.advance_to(now_s)
        if self._active == job_id:
            self._settle(self._jobs[job_id], now_s, cancelled=True)
        return self.job_result(job_id)

    def recover(self, *, now_s=None):
        now_s = self._check_time(now_s)
        if self._state != "faulted":
            raise PlateHotelError("CommandRejected", f"{self.id} is not faulted", "recover only resets a faulted hotel")
        self._time_s = now_s
        if self._handler_plate is not None and self._jam_origin is not None:
            origin_kind, origin_slot = self._jam_origin
            if origin_kind == "transfer":
                self._transfer_plate = self._handler_plate
            else:
                self._slots[origin_slot] = self._handler_plate
            self._handler_plate = None
        self._jam_origin = None
        self._state = "idle"
        return self.inspect()
