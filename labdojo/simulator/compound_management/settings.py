"""Command and setting schemas, protocol validation and parameter evidence."""

from copy import deepcopy
from dataclasses import dataclass

from labdojo.simulator.compound_management.constants import (
    ECHO_SOP, IXS_SETUP, MD_MANUAL, MD_SHEET, MIVAC_SETUP, P, PARAMETERS, QUANTOS_OI,
)
from labdojo.simulator.compound_management.instruments import ASSETS, MODES
from labdojo.simulator.compound_management.runtime import PLATE_FORMATS, _well_rc
from labdojo.simulator.device_commands import ValidationError, arg, check_value


# ---------------------------------------------------------------- command and setting schemas

def _r(name, index=None):
    value = P(name)
    return value if index is None else value[index]


@dataclass(frozen=True)
class Command:
    action: str
    description: str
    arguments: dict
    results: dict
    settings: tuple = ()
    synchronous: bool = False


CALIBRATIONS = sorted(P("echo.calibrations"))
_ECHO_PICK = {"source_well": "source well, such as A1", "destination_well": "destination well, such as B2",
              "transfer_volume_nl": "volume in nL, a multiple of 2.5 nL from 2.5 to 5000 nL"}

SETTINGS = {
    "acoustic_dispenser": {
        "source_plate_type": arg("string", "Echo source plate type: plate and fluid calibration (Echo Plate Reformat 'Source Plate Type')",
                                 enum=CALIBRATIONS) | {"default": "384PP_DMSO2", "evidence": "spec", "source": ECHO_SOP,
                                                       "affects": "转移的可用孔体积范围、DMSO 测量和体积误差"},
    },
    "reagent_dispenser": {
        "cassette": arg("string", "installed tube dispensing cassette", enum=["small", "standard"])
        | {"default": "standard", "evidence": "spec", "source": MD_SHEET, "affects": "可分液体积、增量、死体积和误差"},
        "plate_type": arg("string", "plate type of the loaded plate (Multidrop plate type menu)", enum=list(PLATE_FORMATS))
        | {"default": "microplate_384", "evidence": "spec", "source": MD_MANUAL, "affects": "最大分液体积和列数"},
        "dispensing_speed": arg("string", "dispensing speed (high, medium, low)", enum=["high", "medium", "low"])
        | {"default": "high", "evidence": "spec", "source": f"{MD_MANUAL} table 4-5", "affects": "仅记录，速度对体积的影响尚未建模"},
        "dispensing_height_mm": arg("number", "dispensing height above the plate base; 0 means the plate default (height + 1 mm)",
                                    unit="mm", minimum=0.0, maximum=50.0)
        | {"default": 0.0, "evidence": "spec", "source": f"{MD_MANUAL} p.50", "affects": "仅记录，高度对溅液的影响尚未建模"},
        "predispense_volume_ul": arg("number", "pre-dispense volume to waste before each dispense", unit="µL",
                                     minimum=1.0, maximum=10000.0)
        | {"default": 20.0, "evidence": "spec", "source": f"{MD_MANUAL} pp.51-52", "affects": "每次分液额外消耗的试剂"},
    },
    "powder_dosing_station": {
        "target_quantity": arg("number", "Target quantity", unit="mg", minimum=_r("quantos.target_range_mg", 0),
                               maximum=_r("quantos.target_range_mg", 1))
        | {"default": 10.0, "evidence": "spec", "source": QUANTOS_OI, "affects": "每瓶的目标粉末质量"},
        "tolerance": arg("number", "Tolerance", unit="%", minimum=_r("quantos.tolerance_range_percent", 0),
                         maximum=_r("quantos.tolerance_range_percent", 1))
        | {"default": 5.0, "evidence": "spec", "source": QUANTOS_OI, "affects": "判定落粉是否在容差内"},
        "tolerance_mode": arg("string", "Tolerance Mode: +/- Tolerance or 0/+Tolerance", enum=["+/-", "0/+"])
        | {"default": "+/-", "evidence": "spec", "source": f"{QUANTOS_OI} section 6.2.5", "affects": "容差窗口位置"},
        "tapping_before_dosing": arg("boolean", "Tapping before dosing", enum=[True, False])
        | {"default": False, "evidence": "spec", "source": f"{QUANTOS_OI} section 6.2.17", "affects": "仅记录，敲击对落粉的影响尚未建模"},
        "tapping_while_dosing": arg("boolean", "Tapping while dosing", enum=[True, False])
        | {"default": True, "evidence": "spec", "source": f"{QUANTOS_OI} section 6.2.17", "affects": "仅记录"},
        "tapper_intensity": arg("integer", "tapper Intensity", unit="1", minimum=10, maximum=100)
        | {"default": 50, "evidence": "spec", "source": f"{QUANTOS_OI} section 6.2.17", "affects": "仅记录"},
        "tapper_duration": arg("integer", "tapper Duration", unit="s", minimum=1, maximum=10)
        | {"default": 1, "evidence": "spec", "source": f"{QUANTOS_OI} section 6.2.17", "affects": "仅记录"},
        "antistatic": arg("boolean", "AntiStatic Kit ionizing electrodes on during dosing", enum=[True, False])
        | {"default": True, "evidence": "spec", "source": f"{QUANTOS_OI} section 8.3.3", "affects": "静电偏差是否被削弱"},
    },
    "tube_decapper": {
        "operation_mode": arg("string", "operation mode (Hold Cap, Release Cap, Decap Only, Cap Only, delayed release)", enum=list(MODES))
        | {"default": "decap_only", "evidence": "spec", "source": IXS_SETUP, "affects": "下一周期开盖还是拧盖、是否持盖"},
        "cycle_time_setting": arg("integer", "cycle time setting 1 (default), 2 (shorter recap) or 3 (longer)", enum=[1, 2, 3])
        | {"default": 1, "evidence": "spec", "source": IXS_SETUP, "affects": "周期耗时"},
    },
    "vacuum_concentrator": {
        "chamber_temperature": {"type": "temperature_or_off", "unit": "°C", "minimum": _r("mivac.temperature_range_c", 0),
                                "maximum": _r("mivac.temperature_range_c", 1), "required": True,
                                "description": "SELECT chamber temperature, or \"off\" for no heating (display --)",
                                "default": 40.0, "evidence": "spec", "source": MIVAC_SETUP, "affects": "加热时样品温度和溶剂蒸气压"},
        "run_type": arg("string", "run type H2O, -OH (timed vent sequences) or --- (no venting)", enum=["H2O", "-OH", "---"])
        | {"default": "H2O", "evidence": "spec", "source": MIVAC_SETUP, "affects": "抽气占空比"},
        "run_mode": arg("string", "AUTO runs for TOTAL time; MANUAL runs until cancel", enum=["auto", "manual"])
        | {"default": "auto", "evidence": "spec", "source": MIVAC_SETUP, "affects": "运行何时结束"},
        "total_time": arg("number", "TOTAL run time (AUTO)", unit="s", minimum=_r("mivac.time_range_s", 0), maximum=_r("mivac.time_range_s", 1))
        | {"default": 3600.0, "evidence": "spec", "source": MIVAC_SETUP, "affects": "运行时长"},
        "heat_time": arg("number", "HEAT time from the start, at most TOTAL", unit="s", minimum=0.0, maximum=_r("mivac.time_range_s", 1))
        | {"default": 3600.0, "evidence": "spec", "source": MIVAC_SETUP, "affects": "加热持续多久"},
    },
}

_LABWARE = {"labware_id": arg("string", "labware of the cell"), "port": arg("string", "device position")}
_LOAD_RESULTS = {"labware_id": "labware moved", "port": "device position", "loaded": "labware at each device position"}

COMMANDS = {
    "acoustic_dispenser": {
        "survey": Command("echo_survey", "survey the source plate: fluid volume and DMSO hydration of every well", {},
                          {"plate_id": "surveyed source plate", "source_plate_type": "calibration used",
                           "wells[].well": "well", "wells[].volume_ul": "measured fluid volume, µL",
                           "wells[].dmso_percent": "measured DMSO percentage (DMSO calibrations); null below 70% DMSO or for aqueous calibrations",
                           "wells[].status": "ok, empty, or out_of_range (composition below the calibration range)"},
                          settings=("source_plate_type",)),
        "transfer": Command("echo_transfer", "run a pick list from the source plate to the destination plate",
                            {"pick_list": {"type": "pick_list", "required": True, "items": _ECHO_PICK,
                                           "description": "rows of Source Well, Destination Well and Transfer Volume (nL)"}},
                            {"source_plate_id": "source plate", "destination_plate_id": "destination plate",
                             "source_plate_type": "calibration used", "rows[].source_well": "pick-list source well",
                             "rows[].destination_well": "pick-list destination well", "rows[].transfer_volume_nl": "requested volume, nL",
                             "rows[].actual_volume_nl": "volume ejected as logged (requested or 0 for an exception), nL",
                             "rows[].current_fluid_volume_ul": "source well volume measured before the transfer, µL",
                             "rows[].fluid_composition_percent_dmso": "source well DMSO percentage measured before the transfer",
                             "rows[].status": "transferred or exception",
                             "rows[].exception": "insufficient_volume, volume_above_working_range, fluid_composition_out_of_range, "
                                                 "or null",
                             "overflow_wells": "destination wells where liquid ran over the rim during the job, in plate order; present "
                                               "only when a well overflowed (the Echo does not measure destination wells: this is the "
                                               "plate as seen after the job)"},
                            settings=("source_plate_type",)),
    },
    "reagent_dispenser": {
        "prime": Command("multidrop_prime", "prime the cassette tubing from the bottle (first prime at least the dead volume)",
                         {"volume_ul": arg("number", "priming volume", unit="µL", minimum=1.0, maximum=20000.0)},
                         {"bottle_id": "reagent bottle", "cassette": "cassette primed", "volume_ul": "priming volume, µL"},
                         settings=("cassette",)),
        "dispense": Command("multidrop_dispense", "dispense one volume into every well of the selected columns",
                            {"volume_ul": arg("number", "dispense volume per well", unit="µL", minimum=0.5, maximum=2500.0),
                             "columns": {"type": "columns", "required": False,
                                         "description": "columns to dispense (Select Columns); default every column"}},
                            {"plate_id": "plate", "plate_type": "plate type", "cassette": "cassette", "volume_ul": "volume per well, µL",
                             "columns": "dispensed columns", "predispense_ul": "pre-dispensed volume to waste, µL",
                             "reagent_used_ul": "reagent leaving the tips into the plate and waste, from the programmed volumes, µL",
                             "overflow_wells": "wells where liquid ran over the rim during the job, in plate order; present only when a "
                                               "well overflowed (the dispenser does not sense well contents: this is the plate as seen "
                                               "after the job)"},
                            settings=("cassette", "plate_type", "dispensing_speed", "dispensing_height_mm", "predispense_volume_ul")),
    },
    "powder_dosing_station": {
        "dose": Command("quantos_dose", "dose the target quantity of the mounted head's powder into each listed autosampler vial",
                        {"positions": {"type": "positions", "required": True, "description": "autosampler positions 1 to 30"}},
                        {"dosing_head_id": "dosing head used", "head_remaining_mg": "remaining quantity on the head chip, from dosed readings, mg",
                         "positions[].position": "autosampler position", "positions[].target_quantity_mg": "target quantity, mg",
                         "positions[].dosed_quantity_mg": "balance reading of the dosed quantity, mg (readability 0.01 mg)",
                         "positions[].tolerance_mg": "lower and upper limit of the tolerance window, mg",
                         "positions[].within_tolerance": "reading inside the tolerance window",
                         "positions[].status": "within_tolerance, out_of_tolerance or head_empty",
                         "positions[].drift_mg_per_min": "change of the reading over the settling window after dosing, mg/min",
                         "positions[].dosing_time_s": "dosing time for this vial, s"},
                        settings=tuple(SETTINGS["powder_dosing_station"])),
        "open_draft_shield": Command("open_draft_shield", "open the draft shield before loading or unloading labware", {},
                                     {"state": "device state. Read draft_shield_open in get_status"}, synchronous=True),
        "close_draft_shield": Command("close_draft_shield", "close the draft shield before dosing", {},
                                      {"state": "device state. Read draft_shield_open in get_status"}, synchronous=True),
    },
    "tube_decapper": {
        "cycle": Command("intellixcap_cycle", "run one decap or recap cycle on the loaded tube, as the operation mode directs", {},
                         {"tube_id": "tube", "direction": "decap or recap", "operation_mode": "operation mode",
                          "cycle_time_setting": "cycle time setting", "cycle_s": "cycle time, s",
                          "holding_cap": "the gripper holds the removed cap", "closure": "tube closure after the cycle: capped, open or loose"},
                         settings=("operation_mode", "cycle_time_setting")),
    },
    "vacuum_concentrator": {
        "open_lid": Command("mivac_lid", "open the lid (refused while locked)", {}, {"lid_open": "lid state"}, synchronous=True),
        "close_lid": Command("mivac_lid", "close the lid", {}, {"lid_open": "lid state"}, synchronous=True),
        "start_run": Command("mivac_run", "spin under vacuum with the SELECT settings (MANUAL or AUTO)", {},
                             {"positions": "plate at each loaded position", "run_type": "run type", "run_mode": "run mode",
                              "chamber_temperature_c": "chamber temperature setting, null when off",
                              "total_time_s": "TOTAL time setting, s", "heat_time_s": "HEAT time setting, s", "elapsed_s": "run time, s"},
                             settings=tuple(SETTINGS["vacuum_concentrator"])),
    },
}
for _asset in ASSETS:
    COMMANDS[_asset] = {"load_labware": Command("load_labware", "place labware at a device position (operator or robot)", dict(_LABWARE),
                                                dict(_LOAD_RESULTS), synchronous=True),
                        "unload_labware": Command("unload_labware", "remove labware from a device position to the bench",
                                                  {"port": arg("string", "device position")}, dict(_LOAD_RESULTS), synchronous=True),
                        **COMMANDS[_asset],
                        "recover": Command("recover", "reset a faulted device", {}, {"state": "device state"}, synchronous=True)}

OFFICIAL_COMMANDS = {
    "acoustic_dispenser": {
        "home_transducer": Command(
            "echo_home_transducer",
            "home the acoustic transducer XY stage to reference origin before survey or transfer",
            {},
            {"transducer_homed": "whether the acoustic transducer is homed"},
            synchronous=True,
        ),
        "degas_coupling_fluid": Command(
            "echo_degas_coupling_fluid",
            "recirculate and degas the acoustic coupling fluid to purge microbubbles before transfer",
            {"duration_s": arg("number", "degassing duration", unit="s", minimum=1.0, maximum=600.0,
                               required=False) | {"default": P("echo.degas_duration_s")}},
            {"coupling_degassed": "whether coupling fluid reached full degas threshold",
             "coupling_degas_s": "cumulative degas duration completed, s",
             "elapsed_s": "degas run duration, s"},
        ),
    },
    "reagent_dispenser": {
        "empty_cassette": Command(
            "multidrop_empty_cassette",
            "empty reagent from the dispensing cassette tubing back to waste",
            {},
            {"cassette_primed": "whether the cassette is primed",
             "cassette_clean": "whether the cassette is clean"},
            synchronous=True,
        ),
        "flush_cassette": Command(
            "multidrop_flush_cassette",
            "flush the dispensing cassette tubing with wash fluid before switching reagents",
            {"volume_ul": arg("number", "flush volume", unit="µL", minimum=100.0, maximum=20000.0,
                              required=False) | {"default": P("multidrop.flush_min_volume_ul")}},
            {"cassette_primed": "whether the cassette is primed",
             "cassette_clean": "whether the cassette reached full flush cleanliness",
             "flushed_volume_ul": "flush volume delivered in this job, µL",
             "elapsed_s": "flush duration, s"},
        ),
    },
    "powder_dosing_station": {
        "zero_balance": Command(
            "zero_balance",
            "zero and tare the analytical balance with the draft shield closed before dosing",
            {},
            {"state": "device state", "draft_shield_open": "draft shield state",
             "balance_zeroed": "balance zeroed state"},
            synchronous=True,
        ),
    },
    "vacuum_concentrator": {
        "precool_cold_trap": Command(
            "mivac_precool_cold_trap",
            "precool the SpeedTrap cold trap condenser coils before vacuum concentration",
            {"target_temperature_c": arg("number", "cold trap target temperature", unit="°C",
                                         minimum=P("mivac.cold_trap_target_range_c")[0],
                                         maximum=P("mivac.cold_trap_target_range_c")[1],
                                         required=False) | {"default": P("mivac.cold_trap_default_c")}},
            {"cold_trap_temp_c": "cold trap temperature after cooling, °C",
             "cold_trap_ready": "whether cold trap reached condensing threshold",
             "target_temperature_c": "requested cold trap target temperature, °C",
             "elapsed_s": "cooling duration, s"},
        ),
        "vent_chamber": Command(
            "mivac_vent_chamber",
            "vent the vacuum chamber to atmospheric pressure to release the lid vacuum interlock",
            {},
            {"chamber_vented": "chamber vented to atmospheric pressure",
             "chamber_pressure_kpa": "chamber pressure after vent, kPa",
             "elapsed_s": "vent duration, s"},
        ),
    },
    "tube_decapper": {
        "calibrate_torque": Command(
            "intellixcap_calibrate_torque",
            "calibrate the cap driver torque to factory specification before decapping or recapping",
            {},
            {"torque_calibrated": "driver torque calibrated status", "cycle_s": "calibration duration, s"},
        ),
        "verify_cap_presence": Command(
            "intellixcap_verify_cap_presence",
            "inspect the loaded screw-cap tube to verify cap presence and closure state",
            {},
            {"tube_id": "tube", "cap_present": "whether a cap is present on the tube",
             "closure": "tube closure state: capped, open or loose",
             "holding_cap": "whether the gripper holds a cap",
             "caps_checked": "cap presence verification status"},
            synchronous=True,
        ),
    },
}


def device_commands(device):
    """Return command schema map active on ``device`` (keeps default COMMANDS unchanged when official_ops=False)."""
    commands = COMMANDS[device.key]
    if getattr(device, "official_ops", False) and device.key in OFFICIAL_COMMANDS:
        return commands | OFFICIAL_COMMANDS[device.key]
    return commands

GENERIC = {
    "set_parameters": "change settings of this device (see settings); applies to later jobs",
    "get_status": "device state, settings, loaded labware and the running job",
    "get_results": "record of a finished job (argument job_id)",
    "wait": "let simulated time pass: until this device's job ends, or for duration_s",
    "cancel": "stop the running job early (vacuum concentrator only); what happened so far stays",
}
JOB_FIELDS = {
    "job_id": "job handle", "device": "device", "command": "start command", "status": "running, completed, cancelled or failed",
    "parameters": "method parameters of the job (command arguments and settings)", "started_s": "start time, s",
    "expected_finish_s": "planned end, s", "finished_s": "end time, s", "elapsed_s": "run time, s",
    "result": "command results (see returns)", "error": "device error of a failed job",
}

INFO = {
    "acoustic_dispenser": {
        "purpose": "Contact-free nanolitre transfer of DMSO stocks or aqueous reagents from an Echo source plate to a destination plate.",
        "principle": ("A focused ultrasound pulse from below the source plate ejects 2.5 nL droplets from the liquid surface up into an "
                      "inverted destination plate. Before each transfer the instrument measures the fluid height and, for DMSO "
                      "calibrations, the DMSO percentage of the well, and sets the ejection energy for that fluid. Water taken up by "
                      "open DMSO stocks dilutes the compound, so the same volume carries less compound."),
        "operation": ["load the source plate (384PP or 384LDV) at source and the destination plate at destination",
                      "set source_plate_type to the calibration of the source plate and fluid",
                      "survey reports the volume and DMSO percentage of every source well",
                      "transfer runs a pick list; rows that the calibration cannot serve are skipped and reported as exceptions",
                      "the Echo surveys source wells only and does not use a destination well capacity: plan the destination "
                      "volumes yourself; a destination well that receives more than it holds overflows, the excess is lost and "
                      "the well is listed in overflow_wells"],
        "preconditions": ["source and destination plates loaded", "source_plate_type matches the loaded source plate",
                          "a source well must keep at least the calibration's minimum working volume after the transfer and hold "
                          "at most its maximum", "DMSO calibrations need at least 70% DMSO"],
    },
    "reagent_dispenser": {
        "purpose": "Bulk dispensing of one reagent into whole plates or selected columns.",
        "principle": ("A peristaltic pump drives the reagent from the bottle through an 8-tube cassette; the 8 tips dispense one "
                      "column at a time while the plate moves. On 384 and 1536 plates each tip serves 2 or 4 adjacent rows. Volume "
                      "accuracy and CV follow the cassette specification; a partly blocked tip under-fills the same rows in every "
                      "column."),
        "operation": ["load the bottle at bottle and the plate at plate", "set cassette and plate_type",
                      "prime fills the tubing (the first prime needs the cassette dead volume)",
                      "dispense delivers volume_ul to every well of the selected columns after the pre-dispense",
                      "the dispenser does not check what the wells already hold: make sure the volume fits the well; liquid "
                      "beyond the well capacity runs over the rim, is lost, and the well is listed in overflow_wells"],
        "preconditions": ["the cassette is primed with the loaded bottle", "plate_type matches the loaded plate",
                          "volume within the cassette range and increment, and at most the plate type maximum",
                          "the bottle holds the dispensed and pre-dispensed volume"],
    },
    "powder_dosing_station": {
        "purpose": "Gravimetric dosing of powder into vials of an autosampler rack.",
        "principle": ("The dosing head drops powder into the vial on the balance until the reading reaches the target quantity "
                      "within the tolerance. Electrostatic charge on plastic vials acts as a force on the pan and shifts the reading; "
                      "the ionizing electrodes reduce it. Hygroscopic powder takes up water while open. Both show as a drifting "
                      "reading after dosing."),
        "operation": ["load the vial rack at autosampler and the dosing head at dosing_head",
                      "set target_quantity, tolerance and tolerance_mode", "dose runs the listed positions in order"],
        "preconditions": ["the draft shield is closed", "rack and head loaded"],
    },
    "tube_decapper": {
        "purpose": "Removing and replacing screw caps of sample tubes one at a time.",
        "principle": ("Jaws grip the cap and the spindle turns it off or on. The operation mode decides the direction of the next "
                      "cycle and whether the cap is held, left loose on the tube or released. The instrument does not test the "
                      "thread: a cap that did not seat leaves the tube leaking."),
        "operation": ["load a tube at tube", "set operation_mode and cycle_time_setting", "cycle runs one decap or recap"],
        "preconditions": ["cap diameter 11 to 40 mm", "a recap needs a held cap or a cap resting on the tube"],
    },
    "vacuum_concentrator": {
        "purpose": "Removing solvent from plates by centrifugation under vacuum.",
        "principle": ("The rotor spins the plates while the pump lowers the pressure; a solvent boils off when its partial pressure "
                      "above the sample exceeds the chamber pressure. Heating raises the vapour pressure. Solvents with a vapour "
                      "pressure below the pump's ultimate pressure (DMSO near room temperature) stay. The instrument has no "
                      "sensor for the remaining solvent: weigh or survey the plates."),
        "operation": ["open_lid, load plates at positions 1 to 6 (1 to 3 left basket, 4 to 6 right basket), close_lid",
                      "set chamber_temperature, run_type, run_mode, total_time and heat_time", "start_run",
                      "a MANUAL run continues until cancel"],
        "preconditions": ["lid closed", "at least one unsealed plate", "both baskets balanced (else the job fails with Er07)"],
    },
}


# ---------------------------------------------------------------- validation of step fields

def _check(name, spec, value):
    kind = spec["type"]
    if kind == "temperature_or_off":
        if value == "off":
            return value
        return check_value(name, spec | {"type": "number"}, value, None)
    if kind == "positions":
        if not isinstance(value, list) or not value or any(not isinstance(v, str) for v in value) or len(set(value)) != len(value):
            raise ValidationError(name, f"{name} must be a list of distinct positions", 'give positions such as ["1", "2"]')
        return list(value)
    if kind == "columns":
        if not isinstance(value, list) or not value:
            raise ValidationError(name, f"{name} must be a non-empty list of column numbers", "give columns such as [1, 2]")
        return list(value)
    if kind == "pick_list":
        if not isinstance(value, list) or not value:
            raise ValidationError(name, f"{name} must be a non-empty list of rows", "give rows {source_well, destination_well, transfer_volume_nl}")
        rows = []
        low, high = P("echo.transfer_range_nl")
        for index, row in enumerate(value):
            where = f"{name}[{index}]"
            if not isinstance(row, dict) or set(row) != set(_ECHO_PICK):
                raise ValidationError(where, f"{where} must give source_well, destination_well and transfer_volume_nl", "fix the row")
            volume = check_value(f"{where}.transfer_volume_nl", {"type": "number", "unit": "nL", "minimum": low, "maximum": high},
                                 row["transfer_volume_nl"], None)
            if abs(volume / P("echo.drop_nl") - round(volume / P("echo.drop_nl"))) > 1e-9:
                raise ValidationError(f"{where}.transfer_volume_nl", f"{volume} nL is not a multiple of the 2.5 nL droplet",
                                      "use a multiple of 2.5 nL")
            for key in ("source_well", "destination_well"):
                if not isinstance(row[key], str) or _well_rc(row[key]) is None:
                    raise ValidationError(f"{where}.{key}", f"{where}.{key} must be a well such as A1", "name a plate well")
            rows.append(dict(row))
        return rows
    return check_value(name, spec, value, None)


def step_fields(asset, verb, *, official_ops=False):
    schema = COMMANDS[asset] | (OFFICIAL_COMMANDS.get(asset, {}) if official_ops else {})
    command = schema[verb]
    return command.arguments | {name: SETTINGS[asset][name] | {"required": False} for name in command.settings}


def validate_step(cell, step):
    """Complete and validate one protocol step; settings left out take their defaults."""
    if not isinstance(step, dict) or "device" not in step or "action" not in step:
        raise ValidationError("step", "a step needs device and action", 'give {"device": ..., "action": ...}')
    device = cell.devices.get(step["device"])
    if device is None:
        raise ValidationError("device", f"unknown device {step['device']!r}", f"use one of {', '.join(cell.devices)}")
    active_commands = device_commands(device)
    verbs = [verb for verb, command in active_commands.items() if command.action == step["action"]]
    if not verbs:
        raise ValidationError("action", f"{device.id} has no action {step['action']!r}",
                              "use one of " + ", ".join(sorted({c.action for c in active_commands.values()})))
    verb = verbs[0] if step["action"] != "mivac_lid" else ("open_lid" if step.get("open") else "close_lid")
    specs = step_fields(device.key, verb, official_ops=getattr(device, "official_ops", False))
    extra = {"open"} if step["action"] == "mivac_lid" else set()
    unknown = sorted(set(step) - {"device", "action"} - set(specs) - extra)
    if unknown:
        raise ValidationError(unknown[0], f"unknown field {unknown[0]!r}", f"use only {', '.join(specs) or 'no fields'}")
    out = {"device": device.id, "action": step["action"]}
    if extra:
        out["open"] = _check("open", {"type": "boolean", "enum": [True, False]}, step.get("open", False))
    for name, spec in specs.items():
        if name in step:
            out[name] = _check(name, spec, step[name])
        elif spec.get("required", True):
            raise ValidationError(name, f"missing field {name!r}", f"add {name}")
        elif "default" in spec:
            out[name] = deepcopy(spec["default"])
    return device, verb, out


# ---------------------------------------------------------------- registry entries of the settings

def _setting_evidence():
    table = {}
    for asset, settings in SETTINGS.items():
        for name, spec in settings.items():
            base = {"unit": spec.get("unit", "-"), "evidence": spec["evidence"], "source": spec["source"], "affects": spec["affects"]}
            if "minimum" in spec:
                table[f"{asset}.setting.{name}"] = base | {"range": (spec["minimum"], spec["maximum"])}
            elif "enum" in spec:
                table[f"{asset}.setting.{name}"] = base | {"choices": tuple(spec["enum"]), "unit": "-"}
            table[f"{asset}.setting.{name}.default"] = base | {"value": spec["default"]}
    return table


SETTING_EVIDENCE = _setting_evidence()
REGISTRY = {name: dict(entry) for name, entry in PARAMETERS.items()} | SETTING_EVIDENCE
