"""洗板机：全板洗涤作业，成功后结算名义残余液量。"""

from math import floor

from labdojo.simulator.device_commands import START_COMMANDS, ValidationError
from labdojo.simulator.plate_devices import load_catalog

from .common import Station, StationAction, require_seal


_START = START_COMMANDS["plate_washer"]["wash"]
_DEFAULTS = load_catalog()["plate_washer"]["parameters"]
_RETURNS = {
    "cycles_completed": {"description": "number of wash cycles completed"},
    "wells_washed": {"description": "number of wells washed"},
    "buffer_used_ul": {"description": "total buffer dispensed across all wells and cycles", "unit": "µL"},
}


def _arguments(device, parameters, plate):
    source = _START.arguments["volume_ul"]
    maximum = parameters["max_dispense_ul"]
    if plate is not None:
        increment = parameters["dispense_increment_ul"]
        usable = plate["well_capacity_ul"] - parameters["max_residual_ul"]
        maximum = min(maximum, floor(usable / increment) * increment)
    volume = {key: value for key, value in source.items() if key != "range_from"}
    return _START.arguments | {"volume_ul": volume | {
        "minimum": parameters["min_dispense_ul"], "maximum": maximum,
    }}


def _validate(view, values):
    increment = view["parameters"].get("dispense_increment_ul", _DEFAULTS["dispense_increment_ul"])
    if values["volume_ul"] % increment:
        raise ValidationError("volume_ul", "volume_ul must be a multiple of the washer dispense increment",
                              f"choose a volume in increments of {increment:g} µL within the listed range")


def _require(view, values, checks):
    peeler = next((name for name, record in sorted(view["devices"].items())
                   if record["asset"] == "plate_peeler"), None)
    fix = f"move the plate to {peeler} and call {peeler} peel" if peeler else "use an unsealed plate"
    require_seal(view, False, checks, "Washing requires an unsealed plate", fix)


def _start(device_obj, values, settings):
    return device_obj.wash(values["cycles"], values["volume_ul"])


def _write_residual(wells, parameters):
    residual = parameters.get("max_residual_ul", _DEFAULTS["max_residual_ul"])
    wells.update({f"{row}{column}": residual for row in "ABCDEFGH" for column in range(1, 13)})


def _settle(session, device, job):
    if job["status"] == "completed":
        with session.nominal_wells_at(device) as wells:
            _write_residual(wells, session.station_parameters()[device])


def _project(view, values, checks):
    _write_residual(view["plate"]["well_volume_ul"], view["parameters"])


def _result(record, elapsed_s):
    result = record.get("result", {})
    return {name: result[name] for name in _RETURNS if name in result}


STATION = Station("plate_washer", settings=(), actions={"wash": StationAction(
    name="wash", description=_START.description, synchronous=False, kernel_action=_START.action,
    arguments=_arguments, validate=_validate, require=_require, start=_start,
    result=_result, project=_project, settle=_settle,
    preconditions=("plate seated at this device, device idle and not faulted, plate unsealed. "
                   "A wash cannot be cancelled. Recover the washer before moving a plate out of a faulted washer."),
    returns=_RETURNS,
)})
