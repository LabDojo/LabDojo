"""BLI method runs on a single, explicitly moved sample plate."""

from .common import Station, StationAction, access_actions, reject, require_access, require_seal

_ASSET = "protein_bli"
_RUN = "run_bli"
_METHOD_DESCRIPTION = (
    "The method runs baseline, loading, association, and dissociation. "
    "Shaking affects ligand loading and analyte association. "
    "Changing the shaking speed during baseline or dissociation leaves the simulated traces unchanged."
)
_PRECONDITIONS = (
    "Plate seated in the nest and unsealed, device idle, tray closed, and distinct sample and reference wells "
    "with nominal volumes in the specified range. Actual sample suitability is checked at runtime. "
    "The job cannot be cancelled."
)
_RUNTIME_CHECK = "Verify actual sample suitability at runtime."
_TRACES = ("time_s", "shift_nm", "reference_shift_nm", "reference_corrected_shift_nm")
_PHASE_FIELDS = ("type", "time_s", "shake_speed")


def _manual(catalog):
    return catalog[_ASSET]["manual"] | {
        "principle": (
            "Binding to the biosensor tip shifts the interference pattern of reflected light. "
            "The reference well corrects drift and non-specific signal. " + _METHOD_DESCRIPTION
        ),
    }


def _arguments(device, parameters, plate):
    from labdojo.simulator.device_commands import START_COMMANDS

    specs = START_COMMANDS[_ASSET][_RUN].arguments
    rate = specs["data_rate"]
    return specs | {"data_rate": rate | {"minimum": min(rate["enum"])}}


def _method(values):
    specs = _arguments(None, None, None)
    return {
        name: values.get(name, specs[name]["default"])
        for name in ("steps", "shake_speed", "plate_temperature", "data_rate")
    }


def _duration(values):
    return sum(step["time_s"] for step in _method(values)["steps"])


def _validate(view, values):
    from labdojo.simulator.device_commands import ValidationError
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE

    method = _method(values)
    if values["well"] == values["reference"]:
        raise ValidationError("reference", "The sample and reference wells must be distinct", "choose a different well")
    order = PARAMETER_EVIDENCE["bli.step_types"]["value"]
    if tuple(step["type"] for step in method["steps"]) != order:
        raise ValidationError("steps", "The method phases are out of order", f"use {', '.join(order)} in order")
    maximum = PARAMETER_EVIDENCE["bli.max_assay_s"]["value"]
    if _duration(values) > maximum:
        raise ValidationError("steps", "The total assay time exceeds four hours", "shorten the method phases")
    if method["plate_temperature"] % 1:
        raise ValidationError("plate_temperature", "Plate temperature must be in whole degrees Celsius",
                              "set an integer temperature")
    minimum, maximum = PARAMETER_EVIDENCE["bli.shake_speed_range"]["value"]
    speed = method["shake_speed"]
    if any(0 < value < minimum for value in [speed, *(step.get("shake_speed", speed) for step in method["steps"])]):
        raise ValidationError("shake_speed", "Shaking speed is below the minimum for shaking",
                              f"use 0 for static operation or {minimum} to {maximum} rpm")


def _require(view, values, checks):
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE

    require_access(view, "tray", False, f"call {view['device']} close_tray")
    require_seal(view, False, checks, "The plate must be unsealed for BLI", "use an unsealed plate")
    low, high = PARAMETER_EVIDENCE["bli.sample_volume_range_ul"]["value"]
    volumes = view["plate"]["well_volume_ul"]
    if any(not low <= volumes.get(values[key], 0) <= high for key in ("well", "reference")):
        reject("CommandRejected", "The nominal sample and reference volumes must be within the BLI range",
               f"use wells with nominal volumes from {low} to {high} µL")
    checks.append(_RUNTIME_CHECK)


def _start(device_obj, values, settings):
    method = _method(values)
    try:
        return device_obj.run_bli(values["well"], values["reference"], **method)
    except ValueError:
        reject("CommandRejected", "The BLI method could not start with the current sample",
               "check the sample and reference wells before retrying")


def _result(record, elapsed_s):
    data = record.get("result") or {}
    public = {name: data[name] for name in _TRACES if name in data}
    if "phases" in data:
        public["phases"] = [{name: phase[name] for name in _PHASE_FIELDS} for phase in data["phases"]]
    return public


def _configure(device, layout, workflow, config):
    from labdojo.simulator import sample_state
    from labdojo.simulator.sample_types import PROTEIN

    for well, protein in config.get("protein_by_well", {}).items():
        initial = workflow["initial_wells"][well]
        initial.setdefault("components", {})[PROTEIN] = sample_state.state(PROTEIN, **protein)


def _open_tray(session, device, values):
    obj = session.device_object(device)
    obj.advance_to(session.workcell.time_s)
    obj.open_tray()


def _close_tray(session, device, values):
    obj = session.device_object(device)
    obj.advance_to(session.workcell.time_s)
    obj.close_tray()


STATION = Station(
    _ASSET, access="tray", explicit_only=True, configure=_configure, settings=(), manual=_manual,
    actions={
        **access_actions("tray", apply_open=_open_tray, apply_close=_close_tray),
        _RUN: StationAction(
            name=_RUN, description="Measure one sample well and its reference. " + _METHOD_DESCRIPTION,
            synchronous=False, kernel_action=_RUN, measurement=True, budget=("reads",),
            arguments=_arguments, validate=_validate, require=_require, start=_start, duration=_duration,
            result=_result, preconditions=_PRECONDITIONS,
            returns={
                "time_s[]": {"unit": "s", "description": "Time of each sensor reading"},
                "shift_nm[]": {"unit": "nm", "description": "Wavelength shift of the sample sensor"},
                "reference_shift_nm[]": {"unit": "nm", "description": "Wavelength shift of the reference sensor"},
                "reference_corrected_shift_nm[]": {"unit": "nm", "description": "Sample minus reference shift"},
                "phases": {"description": "Method phases in execution order"},
                "phases[].type": {"description": "Method phase name"},
                "phases[].time_s": {"unit": "s", "description": "Phase duration"},
                "phases[].shake_speed": {"unit": "rpm", "description": "Shaking speed during the phase"},
            },
        ),
    },
)
