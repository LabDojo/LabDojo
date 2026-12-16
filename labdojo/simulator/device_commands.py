"""Two command layers for one workcell (simulator_fidelity_plan.md section 3.4, stage M5).

The protocol layer is the existing one: protocol steps dispatched by BenchmarkSession.dispatch. Every task
offers it, and only it, by default. The instrument layer gives an agent the commands of each instrument
the task uses: set parameters, start a job, query status, fetch results, wait and cancel. A task chooses
its layers with the spec field ``command_layers`` (default ``["protocol"]``); mcp_server.py offers the
instrument tools only for a task that enables the instrument layer (host option --command-layers).

Same operation, same code. A start command is translated into the protocol step that means the same
operation and runs through BenchmarkSession.prepare_step and Workcell.execute_protocol, the code the
protocol layer uses. The step's generator is suspended at the job's start event, so the job runs on the
workcell clock until wait or cancel resumes it; resuming finishes the step exactly as dispatch would. A
protocol and an instrument command sequence that mean the same operation therefore give byte-identical
sample state and readings (validate_device_commands.py). The cell imager has no protocol step; its
capture drives Workcell.device_job directly.

Settings. instrument_assets.toml lists the settings of each asset ([instruments.<asset>.settings]) with
their ranges. ``modelled`` settings drive existing behaviour: a step field (shaker and incubator
temperature, sealer platen temperature, reader gain, flashes, read order, path-length correction and focal
height, the liquid-handler knobs) or a device parameter
(the qPCR cycle count sets cycle_limit, the UV sample volume sets sample_ul). ``pending_Mx`` settings are
validated and recorded but change nothing until stage Mx of the fidelity plan; every output labels
them "recorded, effect pending stage Mx". A setting with ``requires = "pipetting"`` (the stage M2 knobs of
pipetting.py: blow_out_air_volume, transport_air_volume, settling_time, pre_wetting_volume,
pre_wetting_cycles, jet) becomes the dispense knob named by ``knob`` on a task whose liquid handler carries
the pipetting mechanisms; elsewhere it is recorded only, labelled "recorded, no effect on this task's liquid
handler (no stage M2 pipetting mechanisms)", and later transfers are unchanged.

Names. Verbs and argument names follow PyLabRobot 0.2.2 where it has an equivalent (Shaker.shake(speed,
duration), Centrifuge.spin(g, duration), Sealer.seal(temperature, duration), Peeler.peel(),
PlateReader.read_absorbance(wavelength, wells), read_fluorescence(excitation_wavelength,
emission_wavelength, focal_height, wells), Imager.capture(well), Thermocycler.run_protocol(protocol,
block_max_volume), LiquidHandler.transfer(source, targets, source_vol, aspiration_flow_rate,
dispense_flow_rates)). The UV spectrophotometer and the incubator job keep the catalogue command names
(measure_uv, incubate).

Errors follow the SiLA 2 classes: ValidationError (an argument is invalid; names the parameter and a
fix), DefinedExecutionError (a declared error identifier, DEFINED_ERRORS), UndefinedExecutionError
(anything unexpected) and FrameworkError (job handle errors: InvalidCommandExecutionUUID,
CommandExecutionNotFinished). mcp_error() maps them onto the existing MCP tool-error responses.

Clock and budget. Only wait, synchronous transfers and the automatic plate moves of a start command
advance the workcell clock. One job runs at a time (one plate); while it runs, commands that need the
plate and the protocol layer are refused with WorkcellBusy. Start commands use one command from the
budget, like a protocol step; set_parameters, get_status, get_results, wait and cancel use none. Every
start command is also a run of its own in session.runs (run_id instrument-N), so poll_run, get_results
and scoring that reads the order of submissions see instrument jobs like dispatched protocols.

Instrument manual and versions (2026-11-23). Every device of a task's workcell, the plate mover, the task
plugins' stations (their CATALOG entries are merged into the layer's catalogue) and the protein instruments
included, is described by one generated manual (simulator/instrument_manual.py) from this schema and the
manual tables of instrument_assets.toml. A task version with the manual surface (task_versions.MANUAL_VERSIONS)
gets this layer as described here: returned fields and device faults in describe_instruments, a failed job
reported under its device's own error identifier (DEVICE_ERRORS, with a fix hint), recover on every device
that has one and move on the plate mover, ValidationError with the plate's usable range for the washer volume,
and settings that do not change results labelled "recorded only". An earlier version (legacy=True) keeps the
layer it had: the 13 instruments of LEGACY_ASSETS, the verbs of LEGACY_VERBS, JobFailed, the stage labels.

Plate and carriers. On a BenchmarkSession workcell an instrument job holds the one sample plate it works on, so
one job runs at a time (WorkcellBusy). CarrierLayer drives a workcell with several carriers and its own clock
(protein_pipeline.ProteinPipeline): a job holds only the carriers in its instrument, so SEC, BLI and nanoDSF
jobs may run at the same time; a carrier inside a running instrument cannot be moved (the pipeline refuses it).

A transfer equals a pipette step with one dispense. A pipette step with several dispenses equals the
same transfers one by one in sample state only without bench evaporation: with [environment] set the
workcell settles evaporation per step, so the split changes the evaporation intervals (stage M1 makes
time integration split invariant).
"""

from copy import deepcopy
import json
from math import isfinite, pi, sqrt
import re

from labdojo.simulator.absorbance_reader import READ_OPTIONS, WELL_ID
from labdojo.task_registry import FLUORESCENCE_NM, WAVELENGTH, is_goal_task, plugin_actions, task_plugins
from labdojo.simulator.run_workcell import ACTION_CAPABILITIES, DEVICE_JOB_STEPS, ROOT, STATION_STEPS, load_toml


PROTOCOL, INSTRUMENT = "protocol", "instrument"
LAYERS = (PROTOCOL, INSTRUMENT)
DEFAULT_LAYERS = (PROTOCOL,)
MODELLED = "modelled"
EFFECTS = ("modelled", "recorded", "pending_M2", "pending_M3", "pending_M4")
CATALOG = load_toml(ROOT / "instrument_assets.toml")["instruments"]
# Assets with an instrument layer before the instrument manual (task versions without it keep exactly these).
LEGACY_ASSETS = ("liquid_handler", "plate_shaker", "incubated_shaker", "plate_incubator", "centrifuge", "plate_sealer",
                 "plate_peeler", "plate_washer", "absorbance_reader", "rgb_imager", "cell_imager", "microvolume_uv",
                 "qpcr_cycler")
# Since the manual also the plate mover and the protein instruments (instrument_assets.toml), and the stations
# that task plugins register (their CATALOG entries, merged per task by catalog_for).
ASSETS = LEGACY_ASSETS + ("plate_mover", "protein_sec", "protein_bli", "protein_nanodsf")
PLUGIN_ASSETS = ("synthetic_assay_station", "sample_handling_station")
STANDARD_GRAVITY = 9.80665

LEGACY_DEFINED_ERRORS = {
    "WorkcellBusy": "An instrument job holds the plate. Wait for it to end or cancel it first.",
    "DeviceBusy": "This device is running a job. Wait for it to end or cancel it first.",
    "DeviceFaulted": "The device reports a fault and refuses jobs until it is reset.",
    "SettingRequired": "The command needs a setting that has not been set.",
    "NoActiveJob": "The device has no running job.",
    "CancelNotSupported": "This device cannot stop a job early. Wait for it to end.",
    "BudgetExhausted": "The command or time budget does not allow this command.",
    "CommandRejected": "The workcell or the instrument refused the operation; the message gives the reason.",
    "JobFailed": "The job ended with a device error; the job record is attached.",
}
# Device faults (SiLA 2 DefinedExecutionError identifiers since the instrument manual): the identifier is the
# fault the device reports in its job record; get_results of a failed job raises it with this fix hint and the
# job record. assets lists the instruments that can report it (instrument_assets.toml simulation.faults, the
# device classes and the task plugins that add one). pickup_failed and placement_failed come from a failed
# plate transfer (a move, or the automatic move of another start command).
DEVICE_ERRORS = {
    "motion_stopped": {
        "assets": ("plate_shaker", "incubated_shaker"),
        "description": "The drive stopped before the set time; the shaking done so far stays applied.",
        "fix": "call recover on the device, then start the shake again for the remaining time"},
    "power_failure": {
        "assets": ("plate_incubator",),
        "description": "The incubator lost power before the set time; the incubation so far stays applied.",
        "fix": "call recover on the incubator, then incubate again for the remaining time"},
    "imbalance": {
        "assets": ("centrifuge",),
        "description": "The rotor imbalance sensor stopped the run at start; the plate is unchanged.",
        "fix": "check counterbalance_loaded in get_status, call recover on the centrifuge, then spin again"},
    "film_jam": {
        "assets": ("plate_sealer",),
        "description": "The seal film jammed; the plate may be unsealed or only partly sealed.",
        "fix": "call recover on the sealer, check the seal state, then seal again if the plate is unsealed"},
    "film_welded": {
        "assets": ("plate_peeler",),
        "description": "The film is welded to the plate rim (sealed too hot or too long) and cannot be peeled.",
        "fix": "call recover on the peeler; the plate stays sealed, so plan without peeling it"},
    "peel_incomplete": {
        "assets": ("plate_peeler",),
        "description": "The film was not fully removed.",
        "fix": "call recover on the peeler, then peel again"},
    "manifold_blocked": {
        "assets": ("plate_washer",),
        "description": "Blocked manifold tubes stopped the wash at start; no buffer was dispensed.",
        "fix": "call recover on the washer, then wash again"},
    "partial_transfer": {
        "assets": ("liquid_handler",),
        "description": "The channel delivered only part of the volume.",
        "fix": "read the target well to measure what arrived, then top it up or remake it"},
    "tip_pickup_failure": {
        "assets": ("liquid_handler",),
        "description": "The channel failed to pick up a tip.",
        "fix": "transfer again with tip new"},
    "read_failed": {
        "assets": ("absorbance_reader",),
        "description": "The read failed and returned no values; the plate stays on the tray.",
        "fix": "call recover on the reader, then read again"},
    "capture_failed": {
        "assets": ("rgb_imager", "cell_imager"),
        "description": "The image capture failed and returned no image.",
        "fix": "call recover on the imager, then capture again"},
    "readout_failed": {
        "assets": ("protein_sec", "protein_bli", "protein_nanodsf"),
        "description": "The detector readout failed; the job returned no curve.",
        "fix": "call recover on the instrument; check what the sample lost before measuring again"},
    "pickup_failed": {
        "assets": ("plate_mover",),
        "description": "The gripper did not pick up the plate; the plate stays at its source port.",
        "fix": "inspect_workcell shows where the plate is; recover where the task offers it"},
    "placement_failed": {
        "assets": ("plate_mover",),
        "description": "The plate was not seated at the target port (misplaced, or the move collided); the workcell "
                       "stops moving plates until it is recovered.",
        "fix": "inspect_workcell shows the handoff; call recover on the plate mover where the task offers it"},
}
DEFINED_ERRORS = LEGACY_DEFINED_ERRORS | {name: entry["description"] for name, entry in DEVICE_ERRORS.items()}
FRAMEWORK_ERRORS = {
    "InvalidCommandExecutionUUID": "No job with this job_id was started on this device.",
    "CommandExecutionNotFinished": "The job is still running. Call wait first.",
}
UNDEFINED_ERROR = "The instrument failed unexpectedly while executing the command."


# ---------------------------------------------------------------- SiLA 2 errors

class SilaError(Exception):
    kind = "SilaError"

    def __init__(self, message, **fields):
        super().__init__(message)
        self.message = message
        self.fields = {key: value for key, value in fields.items() if value is not None}
        self.job = None

    def payload(self):
        return {"type": self.kind, **self.fields, "message": self.message}


class ValidationError(SilaError):
    """SiLA 2 ValidationError: an argument is invalid. Names the parameter and how to fix it."""

    kind = "ValidationError"

    def __init__(self, parameter, message, fix):
        super().__init__(message, parameter=parameter, fix=fix)


class DefinedExecutionError(SilaError):
    """SiLA 2 DefinedExecutionError with an identifier declared in DEFINED_ERRORS."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id, message, fix=None, job=None):
        if error_id not in DEFINED_ERRORS:
            raise AssertionError(f"undeclared error id {error_id}")
        super().__init__(message, error_id=error_id, fix=fix)
        self.job = job


class UndefinedExecutionError(SilaError):
    kind = "UndefinedExecutionError"


class FrameworkError(SilaError):
    kind = "FrameworkError"

    def __init__(self, error_type, message, fix=None):
        if error_type not in FRAMEWORK_ERRORS:
            raise AssertionError(f"undeclared framework error {error_type}")
        super().__init__(message, error_type=error_type, fix=fix)


def mcp_error(error):
    """Structured content of the MCP tool error (isError true) for a SiLA error.

    A ValidationError keeps the shape of the existing invalid-arguments response; the others the shape
    of the existing tool error. Both carry sila_error; JobFailed also carries the job record."""
    if isinstance(error, ValidationError):
        body = {"error": "Invalid arguments", "details": [f"arguments.{error.fields['parameter']}: {error.message}"]}
    else:
        body = {"error": error.message}
    body["sila_error"] = error.payload()
    if error.job is not None:
        body["job"] = error.job
    return body


# ---------------------------------------------------------------- layers

def catalog_for(task):
    """The layer's catalogue for a task: instrument_assets.toml plus the task plugin's own CATALOG entries."""
    plugin = task_plugins().get(task)
    return CATALOG | dict(getattr(plugin, "CATALOG", {}) if plugin else {})


def command_layers(spec):
    """Layers a task spec enables (spec field command_layers; default the protocol layer only)."""
    layers = spec.get("command_layers", list(DEFAULT_LAYERS))
    if (not isinstance(layers, (list, tuple)) or not layers or len(set(layers)) != len(layers)
            or any(layer not in LAYERS for layer in layers)):
        raise ValueError(f"command_layers must be a non-empty list of {', '.join(LAYERS)}")
    return tuple(layer for layer in LAYERS if layer in layers)


def with_layers(spec, layers):
    """A copy of a task spec with command_layers set (the host option of mcp_server.py)."""
    return deepcopy(spec) | {"command_layers": list(command_layers({"command_layers": list(layers)}))}


def allowed_actions(session):
    """Protocol actions the task accepts (the same rule as BenchmarkSession.prepare_step)."""
    allowed = {"move_plate", "pipette", "read_absorbance", "recover_plate"}
    if is_goal_task(session.task["task"]):
        allowed.add("read_fluorescence")
    plugin = task_plugins().get(session.task["task"])
    if plugin and hasattr(plugin, "BASE_ACTIONS"):
        allowed &= set(plugin.BASE_ACTIONS)
    return allowed | set(plugin_actions(plugin, session.task))


INACTIVE = "inactive"
INACTIVE_LABEL = "recorded, no effect on this task's liquid handler (no stage M2 pipetting mechanisms)"
# Labels since the instrument manual: whether a setting changes results, without development stages.
RECORDED_LABEL = "recorded only: accepted and logged, no effect on simulated results"
INACTIVE_LABEL_V2 = ("recorded only on this task's liquid handler: its pipetting model has no air-gap, pre-wetting "
                     "or jet mechanics, so this setting changes nothing here")


def effect_label(spec, legacy=False):
    """The effect label agents see. legacy: the labels of task versions before the instrument manual."""
    effect = spec["effect"]
    if not legacy:
        if effect == INACTIVE:
            return INACTIVE_LABEL_V2
        if effect == MODELLED:
            return MODELLED
        if spec.get("modelled_parts"):
            return f"recorded only, except {', '.join(spec['modelled_parts'])}, which change results"
        return RECORDED_LABEL
    if effect == INACTIVE:
        return INACTIVE_LABEL
    label = f"recorded, effect pending stage {effect.removeprefix('pending_')}" if effect.startswith("pending_") else effect
    if spec.get("modelled_parts"):
        label += f" (modelled now: {', '.join(spec['modelled_parts'])})"
    return label


# ---------------------------------------------------------------- argument and setting specs

def arg(kind, description, *, unit=None, minimum=None, maximum=None, range_from=None, enum=None, required=True,
        exclusive_minimum=None, items=None):
    return {key: value for key, value in {
        "type": kind, "unit": unit, "minimum": minimum, "maximum": maximum, "range_from": range_from,
        "enum": enum, "required": required, "exclusive_minimum": exclusive_minimum, "items": items,
        "description": description}.items() if value is not None}


def _choices(values):
    return ", ".join(json.dumps(value) for value in values)


def _is_number(value):
    return type(value) in (int, float) and isfinite(value)


def _bounds(spec, view):
    low, high = spec.get("minimum"), spec.get("maximum")
    if "range_from" in spec:
        low, high = (view(reference) for reference in spec["range_from"])
    return low, high


def _range_text(low, high, unit, exclusive=None):
    unit = f" {unit}" if unit and unit not in ("1", "-") else ""
    if exclusive is not None and high is None:
        return f"above {exclusive}{unit}"
    if exclusive is not None:
        return f"above {exclusive} and up to {high}{unit}"
    if high is None:
        return f"at least {low}{unit}"
    return f"from {low} to {high}{unit}"


def check_value(name, spec, value, view):
    """Validate one argument or setting value against its spec; returns the value. Raises ValidationError."""
    kind = spec["type"]
    if kind in ("number", "integer"):
        ok = _is_number(value) and (kind == "number" or type(value) is int)
        low, high = _bounds(spec, view)
        exclusive = spec.get("exclusive_minimum")
        text = _range_text(low, high, spec.get("unit"), exclusive)
        if not ok:
            raise ValidationError(name, f"{name} must be a finite {kind}", f"give a {kind} {text}")
        if ((low is not None and value < low) or (high is not None and value > high)
                or (exclusive is not None and value <= exclusive)):
            raise ValidationError(name, f"{name}={value!r} is outside the allowed range", f"use a value {text}")
        if "enum" in spec and value not in spec["enum"]:
            raise ValidationError(name, f"{name}={value!r} is not available in this task", f"use one of {_choices(spec['enum'])}")
        return value
    if kind in ("string", "boolean"):
        if (kind == "string" and not isinstance(value, str)) or (kind == "boolean" and type(value) is not bool):
            fix = f"use one of {_choices(spec['enum'])}" if "enum" in spec else f"give a {kind} value"
            raise ValidationError(name, f"{name} must be a {kind}", fix)
        if "enum" in spec and value not in spec["enum"]:
            raise ValidationError(name, f"{name}={value!r} is not available", f"use one of {_choices(spec['enum'])}")
        return value
    if kind == "well":
        if not isinstance(value, str) or not WELL_ID.fullmatch(value):
            raise ValidationError(name, f"{name} must be a 96-well position", "use a position such as A1 or H12")
        return value
    if kind == "wells":
        size = spec.get("items")
        if (not isinstance(value, list) or not value or (size is not None and len(value) != size)
                or any(not isinstance(item, str) or not WELL_ID.fullmatch(item) for item in value)):
            count = f"exactly {size}" if size else "one or more"
            raise ValidationError(name, f"{name} must be a list of {count} 96-well positions",
                                  f"give {count} positions such as [\"A1\"]")
        if len(set(value)) != len(value):
            raise ValidationError(name, f"{name} lists a well twice", "list each well once")
        return list(value)
    if kind == "numbers":
        size = spec.get("items")
        if not isinstance(value, list) or len(value) != size:
            raise ValidationError(name, f"{name} must be a list of {size} number(s)", f"give {size} number(s)")
        return [check_value(f"{name}[{index}]", spec | {"type": "number"}, item, view)
                for index, item in enumerate(value)]
    if kind == "mix":
        if not isinstance(value, dict) or set(value) - {"volume", "repetitions"} or "repetitions" not in value:
            raise ValidationError(name, f"{name} must be an object {{volume, repetitions}}",
                                  'give {"volume": 50, "repetitions": 5}')
        repetitions = check_value(f"{name}.repetitions", {"type": "integer", "minimum": spec["repetitions_minimum"],
                                                          "maximum": spec["repetitions_maximum"]},
                                  value["repetitions"], view)
        if repetitions and "volume" not in value:
            raise ValidationError(f"{name}.volume", f"{name}.volume is required when repetitions > 0",
                                  "add a mix volume within the transfer limits")
        result = {"repetitions": repetitions}
        if "volume" in value:
            result["volume"] = check_value(f"{name}.volume", {
                "type": "number", "unit": "µL", "range_from": ["parameters.min_transfer_ul", "parameters.tip_capacity_ul"]},
                value["volume"], view)
        return result
    if kind == "thermal_protocol":
        return _check_protocol(name, spec, value, view)
    if kind == "object":
        # An object with named fields, each with its own spec (spec["fields"]); a field is required unless marked.
        fields = spec["fields"]
        if not isinstance(value, dict):
            raise ValidationError(name, f"{name} must be an object",
                                  f"give an object with the keys {', '.join(fields)}")
        for key in value:
            if key not in fields:
                raise ValidationError(f"{name}.{key}", f"unknown key {name}.{key}", f"use only {', '.join(fields)}")
        out = {}
        for key, field in fields.items():
            if key not in value:
                if field.get("required", True):
                    raise ValidationError(f"{name}.{key}", f"missing {name}.{key}", f"add {key}")
                continue
            out[key] = check_value(f"{name}.{key}", field, value[key], view)
        return out
    if kind == "objects":
        size = spec.get("items")
        if not isinstance(value, list) or not value or (size is not None and len(value) != size):
            count = f"exactly {size}" if size else "one or more"
            raise ValidationError(name, f"{name} must be a list of {count} objects",
                                  f"give {count} objects with the keys {', '.join(spec['fields'])}")
        return [check_value(f"{name}[{index}]", spec | {"type": "object"}, item, view)
                for index, item in enumerate(value)]
    if kind == "choices":
        # An object with one fixed key per choice, each an enum (spec["choices"]: {key: [values]}).
        choices = spec["choices"]
        if not isinstance(value, dict):
            raise ValidationError(name, f"{name} must be an object with the keys {', '.join(choices)}",
                                  f"give one value for each of {', '.join(choices)}")
        for key in choices:
            if key not in value:
                raise ValidationError(f"{name}.{key}", f"missing {name}.{key}", f"add {key}: one of {_choices(choices[key])}")
        for key, item in value.items():
            if key not in choices:
                raise ValidationError(f"{name}.{key}", f"unknown key {name}.{key}", f"use only {', '.join(choices)}")
            if item not in choices[key]:
                raise ValidationError(f"{name}.{key}", f"{name}.{key}={item!r} is not available",
                                      f"use one of {_choices(choices[key])}")
        return dict(value)
    raise AssertionError(f"unknown spec type {kind}")


def _check_protocol(name, spec, value, view):
    low, high = (view(reference) for reference in spec["temperature_from"])
    rate = view(spec["rate_from"])
    fields = {"stages", "melt"} if spec.get("allow_melt") else {"stages"}
    if (not isinstance(value, dict) or set(value) - fields
            or not isinstance(value.get("stages"), list) or not value["stages"]):
        raise ValidationError(name, f"{name} must be an object {{stages: [...]}} with at least one stage",
                              'give {"stages": [{"steps": [{"temperature": 95, "hold_seconds": 10}], "repeats": 1}]}')
    stages, reads = [], []
    for s, stage in enumerate(value["stages"]):
        where = f"{name}.stages[{s}]"
        if not isinstance(stage, dict) or set(stage) - {"steps", "repeats"} or not isinstance(stage.get("steps"), list) \
                or not stage["steps"]:
            raise ValidationError(where, f"{where} must be {{steps: [...], repeats}} with at least one step",
                                  "give a list of steps and a repeat count")
        repeats = check_value(f"{where}.repeats", {"type": "integer", "minimum": spec["repeats_minimum"],
                                                   "maximum": spec["repeats_maximum"]}, stage.get("repeats", 1), view)
        steps = []
        for t, step in enumerate(stage["steps"]):
            at = f"{where}.steps[{t}]"
            if not isinstance(step, dict) or set(step) - {"temperature", "hold_seconds", "rate", "plate_read"} \
                    or not {"temperature", "hold_seconds"} <= set(step):
                raise ValidationError(at, f"{at} must give temperature and hold_seconds (rate and plate_read optional)",
                                      'give {"temperature": 60, "hold_seconds": 30}')
            entry = {
                "temperature": check_value(f"{at}.temperature", {"type": "number", "unit": "°C", "minimum": low,
                                                                 "maximum": high}, step["temperature"], view),
                "hold_seconds": check_value(f"{at}.hold_seconds", {"type": "number", "unit": "s",
                                                                   "minimum": spec["hold_minimum_s"],
                                                                   "maximum": spec["hold_maximum_s"]},
                                            step["hold_seconds"], view)}
            if step.get("rate") is not None:
                entry["rate"] = check_value(f"{at}.rate", {"type": "number", "unit": "°C/s", "maximum": rate,
                                                           "minimum": spec.get("min_rate"),
                                                           "exclusive_minimum": 0}, step["rate"], view)
            if "plate_read" in step:
                check_value(f"{at}.plate_read", {"type": "boolean", "enum": [True, False]}, step["plate_read"], view)
            if step.get("plate_read", False):
                entry["plate_read"] = True
                reads.append((s, t))
            steps.append(entry)
        stages.append({"steps": steps, "repeats": repeats})
    if len(reads) != 1:
        raise ValidationError(f"{name}.stages", f"{name} has {len(reads)} plate read steps; a real-time run needs exactly one",
                              "set plate_read true on the annealing or extension step of the cycling stage only")
    result = {"stages": stages}
    if "melt" in value:
        melt = value["melt"]
        required = {"start_temperature", "end_temperature", "increment", "hold_seconds"}
        if not isinstance(melt, dict) or not required <= set(melt) <= required | {"rate"}:
            raise ValidationError(f"{name}.melt", "melt needs start_temperature, end_temperature, increment and hold_seconds",
                                  "provide the terminal melt scan as an object")
        melt_fields = {
            "start_temperature": arg("number", "start", unit="°C", minimum=low, maximum=high),
            "end_temperature": arg("number", "end", unit="°C", minimum=low, maximum=high),
            "increment": arg("number", "melt increment", unit="°C", minimum=spec["melt_min_increment_c"]),
            "hold_seconds": arg("number", "per-increment hold", unit="s", minimum=spec["hold_minimum_s"],
                                maximum=spec["hold_maximum_s"]),
            "rate": arg("number", "ramp rate", unit="°C/s", minimum=spec["min_rate"], maximum=rate),
        }
        result["melt"] = checked = {key: check_value(f"{name}.melt.{key}", melt_fields[key], item, view)
                                    for key, item in melt.items()}
        if checked["end_temperature"] - checked["start_temperature"] < checked["increment"] - 1e-9:
            raise ValidationError(f"{name}.melt.end_temperature", "melt scan needs at least two temperatures",
                                  "increase end_temperature or choose a smaller increment")
    return result


def protocol_cycles(protocol):
    """Cycles of a thermal program: the repeats of the stage that holds the plate read step."""
    return next(stage["repeats"] for stage in protocol["stages"] if any(step.get("plate_read") for step in stage["steps"]))


# ---------------------------------------------------------------- start commands

class Start:
    """One start command: the low-layer verb, its arguments and the protocol step that means the same.

    action None: no protocol step; runner names how the command runs instead ("capture": the cell imager's
    Workcell.device_job; "invoke": the device method named by the verb, on a CarrierLayer or as a device job of a
    BenchmarkSession workcell; "recover": the recover_device step where the task offers it, else
    Workcell.recover_device directly). new: introduced with the instrument manual (hidden from legacy layers).
    arguments may be a function that returns them: it runs on first use (the protein instruments' method arguments
    come from protein_characterization.py, which this module does not import at load time)."""

    def __init__(self, verb, action, arguments, plr, description, build, *, cancel=None, synchronous=False,
                 runner=None, new=False):
        self._arguments, self.plr = arguments, plr
        self.verb, self.action = verb, action
        self.description, self.build, self.cancel, self.synchronous = description, build, cancel, synchronous
        self.runner, self.new = runner, new

    @property
    def arguments(self):
        if callable(self._arguments):
            self._arguments = self._arguments()
        return self._arguments


def _setting(layer, device, name, *, required_for=None):
    value = layer.setting(device, name)
    if value is None and required_for:
        raise DefinedExecutionError("SettingRequired", f"{device} has no {name} set for {required_for}",
                                    f"call set_parameters on {device} with {name} first")
    return value


def _transfer_step(layer, device, args):
    cell = layer.session.workcell
    source = args["source"]
    if WELL_ID.fullmatch(source):
        dispense = {"source_well": source}
    elif source in cell.stock_volumes:
        dispense = {"stock": source}
    else:
        raise ValidationError("source", f"source {source!r} is neither a stock nor a well",
                              f"name a stock ({', '.join(sorted(cell.stock_volumes)) or 'none'}) or a well such as A1")
    dispense |= {"well": args["targets"][0], "volume_ul": args["source_vol"]}
    knobs = {name: layer.setting(device, name) for name in KNOB_SETTINGS}
    knobs |= {name: args[name] for name in KNOB_SETTINGS if name in args}
    if "dispense_flow_rates" in args:
        knobs["dispense_flow_rate"] = args["dispense_flow_rates"][0]
    # Stage M2 knobs: only on a liquid handler with the pipetting mechanisms, and only when set or given (so a
    # transfer without them is the same protocol step as before). A transfer argument overrides the setting.
    m2 = {}
    given = [name for name in M2_SETTINGS if name in args]
    if layer._pipetting():
        set_values = layer.settings.get(device, {}) | {name: args[name] for name in given}
        m2 = {M2_KNOBS[name]: set_values[name] for name in M2_SETTINGS if name in set_values}
    elif given:
        raise ValidationError(given[0], f"{given[0]} has no effect on this task's liquid handler (no stage M2 "
                              "pipetting mechanisms)", f"leave out {', '.join(given)}")
    knobs |= {name: args[name] for name in ("tip",) if name in args}
    knobs = {name: value for name, value in knobs.items() if value is not None}
    if knobs and not cell.error_model:
        name = sorted(knobs)[0]
        raise ValidationError(name, "this task's liquid handler takes no transfer settings (ideal model)",
                              "give only source, targets and source_vol")
    for name, value in knobs.items():
        key = KNOB_FIELDS[name]
        dispense[key] = ({"repetitions": value["repetitions"], **({"volume_ul": value["volume"]} if "volume" in value else {})}
                         if name == "mix" else value)
    dispense |= m2
    return {"action": "pipette", "dispenses": [dispense]}


# Liquid-handler settings that become knobs of the protocol dispense, and the knob each becomes.
KNOB_FIELDS = {"liquid_class": "liquid_class", "aspiration_flow_rate": "aspirate_flow_ul_s",
               "dispense_flow_rate": "dispense_flow_ul_s", "aspiration_liquid_height": "aspirate_height_mm",
               "dispense_liquid_height": "dispense_height_mm", "mix": "mix", "lld": "lld", "tip": "tip"}
KNOB_SETTINGS = ("liquid_class", "aspiration_flow_rate", "dispense_flow_rate", "aspiration_liquid_height",
                 "dispense_liquid_height", "mix", "lld")
# Stage M2 settings (requires = "pipetting") and the dispense knob each becomes (pipetting.EXTENDED_KNOBS).
M2_KNOBS = {name: spec["knob"] for name, spec in CATALOG["liquid_handler"]["settings"].items()
            if spec.get("requires") == "pipetting"}
M2_SETTINGS = tuple(M2_KNOBS)


# Reader settings that become read options of the protocol step (absorbance_reader.READ_OPTIONS), and the
# option each becomes. Only settings the agent has set are passed: an unset setting leaves the read as it was.
READER_OPTION_SETTINGS = {"flashes": "flashes", "read_order": "read_order", "pathlength_correction": "pathcheck",
                          "focal_height": "focal_height_mm"}


def _reader_options(layer, device, args, mode):
    chosen = dict(layer.settings.get(device, {}))
    if "focal_height" in args:
        chosen["focal_height"] = args["focal_height"]  # the start argument overrides the setting
    options = {READER_OPTION_SETTINGS[name]: value for name, value in chosen.items() if name in READER_OPTION_SETTINGS}
    return {name: value for name, value in options.items() if name in READ_OPTIONS[mode]}


def _lh_settings_args():
    settings = CATALOG["liquid_handler"]["settings"]
    out = {name: settings[name] | {"required": False} for name in KNOB_SETTINGS + M2_SETTINGS}
    out["dispense_flow_rates"] = arg("numbers", "dispense flow per target (one target)", unit="µL/s", items=1,
                                     minimum=settings["dispense_flow_rate"]["minimum"],
                                     maximum=settings["dispense_flow_rate"]["maximum"], required=False)
    out.pop("dispense_flow_rate")
    out["tip"] = arg("string", "new discards the mounted tip and picks up one from the budget; reuse keeps it",
                     enum=["new", "reuse"], required=False)
    return {key: {k: v for k, v in value.items() if k not in ("effect", "evidence", "source", "affects", "default",
                                                              "requires", "knob")}
            for key, value in out.items()}


def _speed_args(kind):
    return {"speed": arg("number", "orbital speed", unit="rpm", range_from=["parameters.min_speed_rpm",
                                                                            "parameters.max_speed_rpm"]),
            "duration": arg("number", "shaking time", unit="s", **(
                {"range_from": ["parameters.min_duration_s", "parameters.max_duration_s"]} if kind == "heated"
                else {"exclusive_minimum": 0}))}


START_COMMANDS = {
    "liquid_handler": [Start(
        "transfer", "pipette",
        {"source": arg("string", "stock name or source well"),
         "targets": arg("wells", "destination well (one target: single channel)", items=1),
         "source_vol": arg("number", "volume", unit="µL",
                           range_from=["parameters.min_transfer_ul", "parameters.max_transfer_ul"]),
         **_lh_settings_args()},
        "LiquidHandler.transfer(source, targets, source_vol, aspiration_flow_rate, dispense_flow_rates)",
        "one aspirate and dispense on the single channel; runs at once and advances the clock",
        _transfer_step, synchronous=True)],
    "plate_shaker": [Start(
        "shake", "shake_plate", _speed_args("plain"), "Shaker.shake(speed, duration)", "start an orbital shake",
        lambda layer, device, args: {"action": "shake_plate", "speed_rpm": args["speed"],
                                     "duration_s": args["duration"], "device": device},
        cancel="stop_shake")],
    "incubated_shaker": [Start(
        "shake", "heated_shake", _speed_args("heated"), "HeaterShaker.shake(speed, duration) after set_temperature",
        "start a heated shake at the temperature setting",
        lambda layer, device, args: {"action": "heated_shake", "speed_rpm": args["speed"], "duration_s": args["duration"],
                                     "temperature_c": _setting(layer, device, "temperature", required_for="shake"),
                                     "device": device},
        cancel="stop_shake")],
    "plate_incubator": [Start(
        "incubate", "incubate_plate", {"duration": arg("number", "incubation time", unit="s", exclusive_minimum=0)},
        "Incubator.set_temperature then hold the plate (catalogue command incubate)",
        "start a static incubation at the temperature setting",
        lambda layer, device, args: {"action": "incubate_plate",
                                     "temperature_c": _setting(layer, device, "temperature", required_for="incubate"),
                                     "duration_s": args["duration"], "device": device},
        cancel="stop_incubation")],
    "centrifuge": [Start(
        "spin", "centrifuge_plate",
        {"g": arg("number", "relative centrifugal force", unit="×g", exclusive_minimum=0, maximum="rcf"),
         "duration": arg("number", "time at speed", unit="s", range_from=["parameters.min_duration_s",
                                                                          "parameters.max_duration_s"])},
        "Centrifuge.spin(g, duration)", "start a spin",
        lambda layer, device, args: {"action": "centrifuge_plate", "rcf_g": args["g"], "duration_s": args["duration"],
                                     "device": device})],
    "plate_sealer": [Start(
        "seal", "seal_plate",
        {"temperature": arg("number", "platen setpoint (default: the temperature setting)", unit="°C",
                            range_from=["parameters.min_temperature_c", "parameters.max_temperature_c"], required=False),
         "duration": arg("number", "press time", unit="s", range_from=["parameters.min_time_s", "parameters.max_time_s"])},
        "Sealer.seal(temperature, duration)", "heat-seal the plate",
        lambda layer, device, args: {"action": "seal_plate", "temperature_c": args["temperature"] if "temperature" in args
                                     else _setting(layer, device, "temperature", required_for="seal without a temperature"),
                                     "time_s": args["duration"], "device": device})],
    "plate_peeler": [Start(
        "peel", "peel_plate", {}, "Peeler.peel()", "remove the seal",
        lambda layer, device, args: {"action": "peel_plate", "device": device})],
    "plate_washer": [Start(
        "wash", "wash_plate",
        {"cycles": arg("integer", "full plate wash cycles", range_from=["parameters.min_cycles", "parameters.max_cycles"]),
         "volume_ul": arg("integer", "buffer volume per well and cycle", unit="µL",
                          range_from=["parameters.min_dispense_ul", "plate.washer_max_dispense_ul"])
         | {"agent_description": "buffer volume per well and cycle; at most the well capacity of the plate minus the "
                                 "washer's residual"}},
        "Simulated washer cycle", "wash the full plate, with a final aspiration",
        lambda layer, device, args: {"action": "wash_plate", "device": device, **args})],
    "absorbance_reader": [
        Start("read_absorbance", "read_absorbance",
              {"wavelength": arg("integer", "absorbance wavelength", unit="nm", enum=[WAVELENGTH]),
               "wells": arg("wells", "wells to read")},
              "PlateReader.read_absorbance(wavelength, wells)", "start an absorbance read",
              lambda layer, device, args: {"action": "read_absorbance", "wells": args["wells"],
                                           **_reader_options(layer, device, args, "read_absorbance")}),
        Start("read_fluorescence", "read_fluorescence",
              {"excitation_wavelength": arg("integer", "excitation", unit="nm", enum=[FLUORESCENCE_NM[0]]),
               "emission_wavelength": arg("integer", "emission", unit="nm", enum=[FLUORESCENCE_NM[1]]),
               "wells": arg("wells", "wells to read"),
               "focal_height": CATALOG["absorbance_reader"]["settings"]["focal_height"] | {"required": False}},
              "PlateReader.read_fluorescence(excitation_wavelength, emission_wavelength, focal_height, wells)",
              "start a fluorescence read at the gain setting",
              lambda layer, device, args: {"action": "read_fluorescence", "wells": args["wells"],
                                           "gain": _setting(layer, device, "gain", required_for="read_fluorescence"),
                                           **_reader_options(layer, device, args, "read_fluorescence")}),
    ],
    "rgb_imager": [Start(
        "capture", "capture_rgb", {"well": arg("well", "well to expose")}, "Imager.capture(well)",
        "expose one well", lambda layer, device, args: {"action": "capture_rgb", "well": args["well"], "device": device})],
    "cell_imager": [Start(
        "capture", None, {"wells": arg("wells", "wells to image, one field each")}, "Imager.capture(well) per well",
        "image one field per well", lambda layer, device, args: {"action": "capture_cells", "wells": args["wells"],
                                                                  "device": device})],
    "microvolume_uv": [Start(
        "measure_uv", "measure_uv", {}, "no PyLabRobot equivalent (catalogue command measure_uv)",
        "measure the task's sample wells", lambda layer, device, args: {"action": "measure_uv", **args}),
        Start("blank", "blank_uv", {"well": arg("well", "well with matched buffer")},
              "no PyLabRobot equivalent", "measure and store the matched-buffer absorbance",
              lambda layer, device, args: {"action": "blank_uv", **args})],
    "qpcr_cycler": [Start(
        "run_protocol", "run_qpcr", {"panel": arg("string", "reaction panel of the task", enum="panels")},
        "Thermocycler.run_protocol(protocol, block_max_volume) with the protocol setting",
        "run the thermal program on a reaction panel",
        lambda layer, device, args: {"action": "run_qpcr", "panel": args["panel"]})],
}


# Method arguments of the protein instruments (protein_characterization.py: SEC.run_sec, BLI.run_bli,
# NanoDSF.run_nanodsf). Without any of them the device runs its earlier fixed demonstration path, unchanged.
METHOD_ARGUMENTS = {
    "run_sec": ("column", "flow_rate", "sample_volume", "elution_volume", "fractionation"),
    "run_bli": ("steps", "shake_speed", "plate_temperature", "data_rate"),
    "run_nanodsf": ("start_temperature", "end_temperature", "heating_rate", "refolding", "excitation_power",
                    "capillaries_sealed"),
}


def _protein_arguments(verb):
    """Arguments of a protein instrument's start command. Types, units, ranges and defaults are the device class's
    own (its checks and the PARAMETER_EVIDENCE table of protein_characterization.py); each method argument carries
    the evidence level and source of its registry entry. A range that depends on another argument (the column) or on
    the loaded carrier is checked by the device and reported as a ValidationError (_method_error)."""
    from labdojo.simulator import protein_characterization as pc

    def value(name):
        return pc.PARAMETER_EVIDENCE[name]["value"]

    def method(kind, description, evidence, default=None, **spec):
        """An optional method argument with the evidence level and source of registry entry evidence."""
        entry = pc.PARAMETER_EVIDENCE[evidence]
        out = arg(kind, description, required=False, **spec)
        out |= {"evidence": entry["evidence"], "source": entry["source"]}
        return out if default is None else out | {"default": default}

    if verb == "run_sec":
        columns = pc.SEC_COLUMNS
        default_column = value("sec.default_column")
        bed, flow, _, injection = columns[default_column]
        per_column = "; ".join(f"{name}: bed {c[0]} mL, flow {c[1]} mL/min recommended and {c[2]} at most, "
                               f"injection up to {c[3][1]} µL" for name, c in columns.items())
        fraction_range = value("sec.f9c_fraction_range")
        cv = value("sec.max_elution_cv")
        injected = value("sec.injected_ul")
        return {
            "column": method("string", f"Superdex column ({per_column})", "sec.default_column", default_column,
                             enum=list(columns)),
            "flow_rate": method("number", "pump flow, at most the column's maximum flow; default the column's "
                                "recommended flow", f"sec.{default_column}.maximum_flow", flow, unit="mL/min",
                                minimum=value("sec.pump_flow_range")[0], maximum=max(c[2] for c in columns.values())),
            "sample_volume": method("number", "volume injected from the sample vial, at most the column's recommended "
                                    f"injection and the vial's content; default {injected:g} µL or the column maximum "
                                    "if lower", f"sec.{default_column}.recommended_injection",
                                    min(injected, injection[1]), unit="µL", minimum=value("sec.min_sample_volume_ul"),
                                    maximum=max(c[3][1] for c in columns.values())),
            "elution_volume": method("number", f"eluted volume, from the injected volume to {cv:g} column volumes; "
                                     "default one column volume (the column's bed volume)", "sec.max_elution_cv", bed,
                                     unit="mL", minimum=value("sec.min_sample_volume_ul") / 1000,
                                     maximum=max(c[0] for c in columns.values()) * cv),
            "fractionation": method("object", "fixed-volume fraction collection into the fraction plate, at most "
                                    f"{len(pc.SEC.method_slots)} positions ({pc.SEC.method_slots[0]} to "
                                    f"{pc.SEC.method_slots[-1]} in row order)", "sec.fractionation_mode") | {"fields": {
                "mode": method("string", "fractionation mode", "sec.fractionation_mode",
                               value("sec.fractionation_mode"), enum=[value("sec.fractionation_mode")]),
                "fraction_volume": method("number", "volume per fraction position, at most the fraction plate's well "
                                          "capacity", "sec.f9c_fraction_range", value("sec.method_default_fraction_ml"),
                                          unit="mL", minimum=fraction_range[0], maximum=fraction_range[1]),
                "start_volume": method("number", "elution volume where collection starts",
                                       "sec.fraction_start_default_ml", value("sec.fraction_start_default_ml"),
                                       unit="mL", minimum=0),
                "end_volume": method("number", "elution volume where collection ends, above start_volume and at most "
                                     "elution_volume (default elution_volume)", "sec.f9c_fraction_range", unit="mL",
                                     minimum=0),
            }},
        }
    if verb == "run_bli":
        low_speed, high_speed = value("bli.shake_speed_range")
        ambient, offset = value("bli.ambient_temperature_c"), value("bli.temperature_offset_c")
        volume = "{} to {} µL".format(*value("bli.sample_volume_range_ul"))
        longest = value("bli.max_assay_s")
        steps = [{"type": name, "time_s": seconds}
                 for name, seconds in zip(pc.BLI.step_types, value("bli.default_steps_s"), strict=True)]
        shaking = f"0 (static) or {low_speed} to {high_speed} rpm"
        return {
            "well": arg("well", f"sample well; a method run needs {volume} in it"),
            "reference": arg("well", f"reference (buffer) well; a method run needs {volume} in it"),
            "steps": method("objects", f"the {len(steps)} method steps in this order: {', '.join(pc.BLI.step_types)}; "
                            f"total at most {longest:g} s", "bli.default_steps_s", steps,
                            items=len(steps)) | {"fields": {
                "type": arg("string", "step type, in the order above", enum=list(pc.BLI.step_types)),
                "time_s": method("number", "step time", "bli.max_assay_s", unit="s", exclusive_minimum=0,
                                 maximum=longest) | {"required": True},
                "shake_speed": method("number", f"shaking during this step: {shaking}; default shake_speed",
                                      "bli.shake_speed_range", unit="rpm", minimum=0, maximum=high_speed),
            }},
            "shake_speed": method("number", f"plate shaking: {shaking}", "bli.shake_speed_range",
                                  value("bli.default_shake_speed"), unit="rpm", minimum=0, maximum=high_speed),
            "plate_temperature": method("number", f"plate temperature in whole degrees, at least {offset} °C above "
                                        f"the simulated room temperature of {ambient} °C",
                                        "bli.max_plate_temperature_c",
                                        value("bli.default_plate_temperature"), unit="°C", minimum=ambient + offset,
                                        maximum=value("bli.max_plate_temperature_c")),
            "data_rate": method("number", "acquisition rate", "bli.data_rates", value("bli.default_data_rate"),
                                unit="Hz", enum=list(value("bli.data_rates"))),
        }
    if verb == "run_nanodsf":
        low_c, standard_c = value("panta.temperature_range_c")
        limits = ["limits.min_temperature_c", "limits.max_temperature_c"]
        upgrade_c = value("panta.upgrade_max_c")
        temperature = f"{low_c} to {standard_c} °C, up to {upgrade_c} °C with the high-temperature upgrade"
        low_rate, high_rate = value("panta.heating_rate_range")
        low_power, high_power = value("panta.excitation_power_range")
        return {
            "wells": arg("wells", "capillary positions (rows A and B, columns 1 to 12)"),
            "start_temperature": method("number", f"start of the thermal ramp ({temperature})",
                                        "panta.temperature_range_c", value("nanodsf.start_c"), unit="°C",
                                        range_from=limits),
            "end_temperature": method("number", f"end of the thermal ramp, above start_temperature ({temperature})",
                                      "panta.temperature_range_c", value("nanodsf.end_c"), unit="°C",
                                      range_from=limits),
            "heating_rate": method("number", "heating rate (and the refolding rate)", "panta.heating_rate_range",
                                   value("panta.heating_rate_default"), unit="°C/min", minimum=low_rate,
                                   maximum=high_rate),
            "refolding": method("boolean", "add a refolding ramp back to start_temperature at the same rate (doubles "
                                "the run time)", "panta.refolding_default", value("panta.refolding_default"),
                                enum=[False, True]),
            "excitation_power": method("number", "excitation power", "panta.excitation_power_range",
                                       value("panta.excitation_power_default"), unit="%", minimum=low_power,
                                       maximum=high_power),
            "capillaries_sealed": method("boolean", f"the capillaries are sealed: needed for runs above {standard_c} "
                                         f"°C or longer than {value('panta.unsealed_max_s') / 3600:g} h (refolding "
                                         "included)",
                                         "panta.unsealed_max_s", value("panta.capillaries_sealed_default"),
                                         enum=[False, True]),
        }
    raise AssertionError(f"no protein start command {verb}")


def _limit(asset, reference, parameters):
    """A range limit a device class derives from its instance parameters (reference "limits.<name>")."""
    from labdojo.simulator.protein_characterization import NanoDSF

    if asset == "protein_nanodsf":
        low, high = NanoDSF.temperature_range(parameters)
        return {"limits.min_temperature_c": low, "limits.max_temperature_c": high}[reference]
    raise AssertionError(f"no limit {reference} on {asset}")


# A device's ValueError on a method argument whose valid range depends on another argument or the loaded carrier.
OUTSIDE = re.compile(r"^\w+(?: time_s)?(?: \((?P<unit>[^)]*)\))?=\S+ is outside "
                     r"\[(?P<low>[^,\]]*), (?P<high>[^\]]*)\]$")
FRACTION_FIELDS = ("fraction_volume", "start_volume", "end_volume")


def _method_error(verb, args, error):
    """The ValidationError for a protein instrument's refusal of a method argument (None: not an argument error, which
    stays CommandRejected). It names the argument and gives the usable range where the device states one."""
    names = METHOD_ARGUMENTS.get(verb, ())
    if not set(args) & set(names):
        return None
    message = str(error)
    word = re.match(r"\w*", message).group(0)
    from labdojo.simulator.protein_characterization import BLI

    steps = BLI.step_types if verb == "run_bli" else ()
    if word in names:
        parameter = word
    elif word in FRACTION_FIELDS:
        parameter = f"fractionation.{word}"
    elif word in steps:
        parameter = f"steps[{steps.index(word)}].time_s"
    elif word == "Collection":
        parameter = "fractionation"
    elif word == "Seal":
        parameter = "capillaries_sealed"
    elif word in ("Each", "The") and "steps" in args:
        parameter = "steps"
    else:
        return None
    if parameter == "shake_speed" and "shake_speed" not in args and "steps" in args:
        parameter = "steps"
    match = OUTSIDE.match(message)
    if match:
        low, high = (None if text == "None" else text for text in (match["low"], match["high"]))
        fix = f"use a value {_range_text(low, high, match['unit'])}"
    elif word == "Seal":
        fix = "set capillaries_sealed true, or shorten the run (end_temperature, heating_rate, refolding)"
    elif word == "Collection":
        fix = "use a larger fraction_volume or a shorter collection window (start_volume to end_volume)"
    else:
        fix = message
    return ValidationError(parameter, message, fix)


def _recover_start():
    return Start("recover", None, {}, "SiLA 2 device reset (no PyLabRobot equivalent)",
                 "reset a faulted device to idle; the plate stays where it is", lambda layer, device, args: {
                     "action": "recover_device", "device": device}, synchronous=True, runner="recover", new=True)


# Since the instrument manual: recover on every instrument that can fault, move and recover on the plate mover,
# the task plugins' stations and the protein instruments with their current commands.
for _asset in ("plate_shaker", "incubated_shaker", "plate_incubator", "centrifuge", "plate_sealer", "plate_peeler",
               "plate_washer", "absorbance_reader", "rgb_imager", "cell_imager"):
    START_COMMANDS[_asset].append(_recover_start())
START_COMMANDS["plate_mover"] = [
    Start("move", "move_plate", {"target": arg("string", "target port, reached by a direct route from the plate's "
                                               "current port", enum="ports")},
          "LiquidHandler.move_plate(plate, to) (PyLabRobot arm move)", "move the plate along one configured route",
          lambda layer, device, args: {"action": "move_plate", "target": layer._mover_target(device, args["target"])},
          synchronous=True, new=True),
    Start("recover", "recover_plate", {}, "no PyLabRobot equivalent",
          "reseat a plate observed misplaced on the reader tray", lambda layer, device, args: {"action": "recover_plate"},
          synchronous=True, new=True)]
START_COMMANDS["synthetic_assay_station"] = [Start(
    "run_assay", "run_assay", {"assay_command": arg("string", "assay stage or diagnostic run at this station",
                                                    enum="assay_commands")},
    "no PyLabRobot equivalent (task-defined synthetic station)", "run one synthetic assay stage or diagnostic",
    lambda layer, device, args: {"action": "run_assay", "assay_command": args["assay_command"]}, new=True)]
START_COMMANDS["sample_handling_station"] = [
    Start("screen", "screen_samples", {}, "no PyLabRobot equivalent (task-defined synthetic station)",
          "screen every lot: all read-outs in one job", lambda layer, device, args: {"action": "screen_samples"}, new=True),
    Start("prepare", "prepare_samples",
          {"lots": arg("choices", "one lot well per sample kind", items=("prepare_samples", "lots")),
           "handling": arg("choices", "one option per handling setting", items=("prepare_samples", "handling"))},
          "no PyLabRobot equivalent (task-defined synthetic station)", "prepare the chosen lots once",
          lambda layer, device, args: {"action": "prepare_samples", "lots": args["lots"], "handling": args["handling"]},
          new=True)]
START_COMMANDS["protein_sec"] = [
    Start("run_sec", None, lambda: _protein_arguments("run_sec"), "no PyLabRobot equivalent (UNICORN method run)",
          "inject from the vial, separate and collect fractions. Without method arguments the fixed demonstration run; "
          "any method argument runs a UNICORN method, with the defaults below for the others", None, runner="invoke",
          new=True),
    _recover_start()]
START_COMMANDS["protein_bli"] = [
    Start("run_bli", None, lambda: _protein_arguments("run_bli"), "no PyLabRobot equivalent (Octet BLI Discovery run)",
          "measure one sample well against a reference well on one sensor. Without method arguments the fixed "
          "demonstration run (baseline, association, dissociation); any method argument runs an Octet method "
          "(baseline, loading, association, dissociation), with the defaults below for the others",
          None, runner="invoke", new=True),
    _recover_start()]
START_COMMANDS["protein_nanodsf"] = [
    Start("run_nanodsf", None, lambda: _protein_arguments("run_nanodsf"),
          "no PyLabRobot equivalent (PR.Panta Control thermal unfolding)",
          "thermal unfolding scan of the capillaries. Without method arguments the fixed demonstration scan; any "
          "method argument runs a PR.Panta Control thermal unfolding method, with the defaults below for the others",
          None, runner="invoke", new=True),
    _recover_start()]
del _asset
START_COMMANDS = {asset: {start.verb: start for start in starts} for asset, starts in START_COMMANDS.items()}
GENERIC = {
    "set_parameters": "change settings of this device (see settings); applies to later jobs",
    "get_status": "device state, settings and the running job",
    "get_results": "record of a finished job (argument job_id)",
    "wait": "let simulated time pass: until this device's job ends, or for duration_s",
    "cancel": "stop the running job early (shakers and the incubator); the partial effect stays",
}
NUCLEIC_VERBS = ("blank", "analyze")
VERBS = tuple(GENERIC) + tuple(sorted({verb for commands in START_COMMANDS.values() for verb in commands}
                                     | {"analyze"}))
# The verbs of the layer before the instrument manual (the instrument_command enum of earlier task versions,
# nucleic_readout_qc and qpcr_quantification version 2 included: blank and analyze).
LEGACY_VERBS = tuple(GENERIC) + tuple(sorted({verb for asset, commands in START_COMMANDS.items()
                                              if asset in LEGACY_ASSETS
                                              for verb, start in commands.items() if not start.new} | {"analyze"}))
QPCR_ANALYSIS_ARGS = {
    "job_id": arg("string", "finished qPCR acquisition or stopped acquisition with collected cycles"),
    "baseline_window": arg("numbers", "inclusive pair of integer cycles. Omit to use the uncorrected baseline",
                           minimum=0, items=2, required=False),
    "threshold_rfu": arg("number", "positive fluorescence threshold. Omit for automatic threshold",
                         unit="RFU", exclusive_minimum=0, required=False),
}
# Devices whose existing behaviour can stop a job early (catalogue commands stop_shake, stop_incubation).
CANCELLABLE = {asset: start.cancel for asset, commands in START_COMMANDS.items()
               for start in commands.values() if start.cancel}


# ---------------------------------------------------------------- returned fields and the layer description

# Fields of the generic commands and of a start command's response, the same on every device (the manual and
# describe_instruments list them; tests/validate_instrument_manual.py checks every returned field against them).
# "{}" marks a map whose keys are setting names; "*" an opaque list of workcell events (as in inspect_workcell).
def _field(unit, description):
    return {"unit": unit, "description": description}


RESPONSE_FIELDS = {
    "device": _field("-", "device ID"), "command": _field("-", "command name"),
    "time_s": _field("s", "workcell time after the command"),
}
START_FIELDS = RESPONSE_FIELDS | {
    "run_id": _field("-", "run of this command in the session's run log (instrument-N)"),
    "job_id": _field("-", "job handle for get_results"),
    "status": _field("-", "running, completed, failed or rejected"),
    "started_s": _field("s", "start time of the job"),
    "expected_finish_s": _field("s", "planned end of a running job"),
    "finished_s": _field("s", "end of a job that finished at once"),
    "reason": _field("-", "why a job failed (device error or failed transfer)"),
    "events": _field("*", "workcell events of the command, as in protocol get_results"),
    "auto_moves": _field("*", "automatic plate moves made before the job"),
}
GENERIC_FIELDS = {
    "set_parameters": RESPONSE_FIELDS | {
        "settings": _field("{}", "every setting set on this device so far"),
        "effects": _field("{}", "per setting just set: modelled, or recorded only")},
    "get_status": RESPONSE_FIELDS | {
        "asset": _field("-", "instrument type"), "state": _field("-", "idle, running or faulted"),
        "public_state": _field("-", "the device's public state (see status fields)"),
        "settings": _field("{}", "settings set on this device"),
        "active_job": _field("-", "the running job (job_id, command, started_s, expected_finish_s, elapsed_s) or None"),
        "active_job.job_id": _field("-", "job handle"), "active_job.command": _field("-", "start command"),
        "active_job.started_s": _field("s", "start time"), "active_job.expected_finish_s": _field("s", "planned end"),
        "active_job.elapsed_s": _field("s", "time run so far"),
        "jobs[]": _field("-", "job handles of this device, oldest first"),
        "hardware.orbit_diameter_mm": _field("mm", "shaking orbit of the shaker")},
    "get_results": RESPONSE_FIELDS | {
        "job_id": _field("-", "job handle"), "status": _field("-", "completed or cancelled"),
        "job": _field("-", "the job record (see job record and the command's returns)")},
    "wait": RESPONSE_FIELDS | {
        "waited_s": _field("s", "simulated time that passed"),
        "job": _field("-", "the job that ended (job_id, status, finished_s) or the running one (progress)"),
        "job.job_id": _field("-", "job handle"), "job.status": _field("-", "status of the job that ended"),
        "job.finished_s": _field("s", "end of the job that ended"), "job.command": _field("-", "start command"),
        "job.started_s": _field("s", "start time"), "job.expected_finish_s": _field("s", "planned end"),
        "job.elapsed_s": _field("s", "time run so far"),
        "events": _field("*", "workcell events of the job's end")},
    "analyze": RESPONSE_FIELDS | {
        "job_id": _field("-", "the analysed qPCR run"),
        "result": _field("-", "the reanalysis (see the analyze returns of the qPCR cycler)")},
    "cancel": RESPONSE_FIELDS | {
        "job_id": _field("-", "cancelled job"), "status": _field("-", "cancelled, or failed if it ended with a fault"),
        "events": _field("*", "workcell events of the stop")},
}
# The job record of get_results (PlateDevice and AbsorbanceReader jobs, and the record of a transfer, move or
# recover); a command's own fields are in instrument_assets.toml [instruments.<asset>.manual.returns.<command>].
JOB_FIELDS = {
    "job_id": _field("-", "job handle"), "command": _field("-", "device job name"),
    "status": _field("-", "completed, stopped (cancelled), or failed with error"),
    "plate_id": _field("-", "plate or carrier the job worked on"),
    "started_s": _field("s", "start time"), "expected_finish_s": _field("s", "planned end"),
    "finished_s": _field("s", "end time"), "elapsed_s": _field("s", "time the job ran"),
    "error": _field("-", "device error identifier of a failed job (DefinedExecutionError of get_results)"),
    "parameters": _field("-", "job parameters as the device ran them"), "result": _field("-", "job result"),
}
# Public device state of get_status (PlateDevice.inspect, AbsorbanceReader.inspect); device-specific fields are in
# [instruments.<asset>.manual.status].
STATUS_FIELDS = {
    "device_id": _field("-", "device ID"), "asset": _field("-", "instrument type"),
    "state": _field("-", "idle, running or faulted"), "time_s": _field("s", "device clock"),
    "plate_id": _field("-", "plate or carrier in the device, or None"),
    "plate_seal": _field("-", "none or sealed (the plate in the device)"),
    "active_job": _field("-", "job handle of the running job, or None"),
}


def device_faults(asset):
    """Device error identifiers an instrument can report (DEVICE_ERRORS)."""
    return [name for name, entry in DEVICE_ERRORS.items() if asset in entry["assets"]]


def command_returns(catalog, asset, verb):
    """Fields a start command adds to the job record (instrument_assets.toml manual tables)."""
    return deepcopy(catalog[asset].get("manual", {}).get("returns", {}).get(verb, {}))


GENERIC_ARGUMENTS = {
    "get_results": {"job_id": {"type": "string", "required": True, "description": "job_id from a start command"}},
    "wait": {"duration_s": {"type": "number", "unit": "s", "required": False, "exclusive_minimum": 0,
                            "description": "time to let pass; without it, until this device's job ends"}},
}


def describe(layer):
    """describe_instruments of a layer (InstrumentLayer or CarrierLayer); legacy layers keep the old form."""
    devices = {}
    for device, asset in layer.devices.items():
        commands = {}
        starts = layer.start_commands(device)
        for verb in layer.commands(device):
            if verb == "analyze":  # qPCR query on stored fluorescence (nucleic version 2 and later)
                commands[verb] = {"kind": "query", "description": "reanalyze stored fluorescence without a new run",
                                  "uses_command": False, "arguments": {
                                      name: layer._spec_view(name, spec, device)
                                      for name, spec in QPCR_ANALYSIS_ARGS.items()}}
                if not layer.legacy:
                    commands[verb]["returns"] = command_returns(layer.catalog, asset, verb)
                continue
            if verb in GENERIC:
                commands[verb] = {"kind": verb, "description": GENERIC[verb], "uses_command": False}
                if verb in GENERIC_ARGUMENTS:
                    commands[verb]["arguments"] = deepcopy(GENERIC_ARGUMENTS[verb])
                if verb == "cancel" and asset == "qpcr_cycler" and "analyze" in layer.commands(device):
                    commands[verb]["description"] = "stop the run and retain the fluorescence collected so far"
                continue
            start = starts[verb]
            commands[verb] = {"kind": "start", "description": start.description, "plr": start.plr,
                              "uses_command": layer.uses_command, "synchronous": start.synchronous,
                              "arguments": {name: layer._spec_view(name, spec, device)
                                            for name, spec in start.arguments.items()}}
            if not layer.legacy:
                commands[verb]["returns"] = command_returns(layer.catalog, asset, verb)
        fidelity = layer.catalog[asset].get("fidelity", {})
        if asset in ("microvolume_uv", "qpcr_cycler") and hasattr(layer, "session"):
            fidelity = layer.session.workcell.instrument_fidelity.get(device, fidelity)
        entry = {"asset": asset, "label": layer.catalog[asset]["label"], "commands": commands,
                 "fidelity": fidelity,
                 "settings": {name: layer._spec_view(name, spec, device)
                              for name, spec in layer.settings_spec(device).items()}}
        if not layer.legacy:
            entry["faults"] = {name: {"description": DEVICE_ERRORS[name]["description"],
                                      "fix": DEVICE_ERRORS[name]["fix"]} for name in device_faults(asset)}
            entry["status"] = deepcopy(layer.catalog[asset].get("manual", {}).get("status", {}))
            if asset in PLUGIN_ASSETS:
                entry["synthetic"] = True
        devices[device] = entry
    out = {"command_layers": layer.layer_names(), "time_s": layer.time_s, "devices": devices,
           "errors": {"ValidationError": "an argument is invalid; sila_error names the parameter and a fix",
                      "DefinedExecutionError": dict(LEGACY_DEFINED_ERRORS if layer.legacy else DEFINED_ERRORS),
                      "UndefinedExecutionError": UNDEFINED_ERROR,
                      "FrameworkError": dict(FRAMEWORK_ERRORS)}}
    if not layer.legacy:
        out["returns"] = {"start": deepcopy(START_FIELDS), **deepcopy(GENERIC_FIELDS), "job_record": deepcopy(JOB_FIELDS),
                          "public_state": deepcopy(STATUS_FIELDS)}
    return out


def recorded_only(layer):
    """device.setting names whose value changes no simulated result on this task."""
    return sorted({f"{device}.{name}" for device in layer.devices
                   for name, spec in layer.settings_spec(device).items() if spec["effect"] != MODELLED})


def instructions(layer, protocol):
    """Instrument-layer instructions of the instrument-manual versions (no development stages)."""
    lines = [
        "Instrument layer: tools describe_instruments and instrument_command; instrument_manual explains each "
        "instrument.",
        'instrument_command {"device": ID, "command": NAME, "arguments": {...}}; describe_instruments lists every '
        "command, argument range, setting, returned field and error identifier of this workcell.",
    ]
    for device, asset in layer.devices.items():
        parts = []
        for verb in layer.commands(device):
            if verb == "analyze":
                names = ", ".join(QPCR_ANALYSIS_ARGS)
            elif verb in GENERIC:
                names = {"set_parameters": ", ".join(layer.settings_spec(device)) or "no settings",
                         "get_results": "job_id", "wait": "duration_s optional"}.get(verb, "")
            else:
                names = ", ".join(layer.start_commands(device)[verb].arguments)
            parts.append(f"{verb}({names})")
        lines.append(f"  {device} ({asset}): " + "; ".join(parts))
    recorded = recorded_only(layer)
    lines += [
        "A start command (every command that is not set_parameters, get_status, get_results, wait or cancel) means "
        "the same as the protocol step of that operation where there is one: it uses one command from the budget "
        "and moves the plate to the device automatically. Its job then runs on the workcell clock, which only "
        "advances with wait (without duration_s: until the device's job ends) and with transfers, moves and recover, "
        "which finish at once. get_results needs a finished job; for a failed job it returns the device's error "
        "identifier with a fix hint. cancel stops a shake or an incubation early and keeps the partial effect. A job "
        "holds the plate it works on and this workcell has one plate, so one job runs at a time; while it runs, "
        "commands that need the plate" + (" and dispatch_protocol and verify_protocol" if protocol else "")
        + " are refused with WorkcellBusy. set_parameters, get_status, get_results, wait and cancel use no command.",
        "Settings take effect on later jobs. "
        + ("These settings are recorded only and change no simulated result here: " + ", ".join(recorded) + "."
           if recorded else "Every setting here changes results."),
        "Errors follow SiLA 2 (sila_error.type): ValidationError names the parameter and a fix; DefinedExecutionError "
        "carries an error_id (a workcell rule or the device's own fault, with a fix); UndefinedExecutionError is "
        "unexpected; FrameworkError covers job handles (InvalidCommandExecutionUUID, CommandExecutionNotFinished).",
    ]
    if any("analyze" in layer.commands(device) for device in layer.devices):
        lines.append("On qPCR, analyze queries stored data and cancel stops the run with partial fluorescence retained.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the instrument layer of one session

class Job:
    def __init__(self, device, verb, step):
        self.device, self.verb, self.step = device, verb, step
        self.job_id = None
        self.generator = None
        self.status = "running"
        self.events, self.reads, self.auto_moves = [], [], []
        self.failed_job = None
        self.move_started = None
        self.reason = None
        self.fault = None       # device error identifier of a failed job (DEVICE_ERRORS)
        self.protocol = True    # False for a command without a protocol step (not added to the session history)
        self.cancelled = False
        self.started_s = None
        self.finished_s = None
        self.resumed_at = 0  # events before this index were returned by the start command
        self.record = None
        self.run = None


class InstrumentLayer:
    """Attach commands to a host-provided session with an explicit manual format."""

    def __init__(self, session, *, legacy=False):
        self.session = session
        task = session.task["task"]
        self.legacy = legacy
        self.catalog = CATALOG if self.legacy else catalog_for(task)
        from labdojo.simulator.plate_devices import vendor_catalog, vendor_rules

        if not self.legacy and vendor_rules(session.workcell):
            self.catalog = vendor_catalog(self.catalog)  # the vendor-checked plate devices (vendor_plate_devices)
        self.settings = {}
        self.jobs = {}
        self.active = None
        self.ledger = []
        self.transfers = 0
        self.uses_command = True
        cell = session.workcell
        self.devices = {}
        movers = {route["mover"] for route in cell.routes.values()}
        for device_id, info in cell.devices.items():
            asset = info["asset"]
            if self.legacy:
                if asset in LEGACY_ASSETS and (asset == "liquid_handler" or device_id in cell.readers
                                               or device_id in cell.plate_devices):
                    self.devices[device_id] = asset
            elif (asset in ASSETS or asset in PLUGIN_ASSETS) and (
                    asset == "liquid_handler" or device_id in cell.readers or device_id in cell.plate_devices
                    or (asset == "plate_mover" and device_id in movers)):
                self.devices[device_id] = asset

    @property
    def time_s(self):
        return self.session.workcell.time_s

    # ---------------------------------------------------------- catalogue
    def _object(self, device):
        cell = self.session.workcell
        return cell.readers.get(device) or cell.plate_devices.get(device)

    def _view(self, device, static=False):
        """Resolver for range references: parameters.* (live device parameters), specifications.* and plate.*
        (limits of the plate the device works on). static: the workcell's configured parameters, without values
        the instance sets (the manual, which must not depend on the instance)."""
        asset = self.devices[device]
        obj = self._object(device)
        parameters = (obj.parameters if obj is not None and not static
                      else self.session.workcell.devices[device]["parameters"])
        specifications = self.catalog[asset].get("specifications", {})

        def view(reference):
            if asset == "incubated_shaker" and reference == "parameters.min_temperature_c" and not static:
                return obj.minimum_heated_setpoint
            if reference == "rcf":
                return min(parameters["plate_rotor_max_rcf_g"], parameters["max_rcf_g"])
            if reference == "plate.washer_max_dispense_ul":
                if self.legacy:
                    return parameters["max_dispense_ul"]
                # The washer's own rule (PlateWasher.wash): the well capacity minus the residual.
                plate = obj._plate if obj._plate is not None and not static else self.session.workcell.plate
                usable = plate.well_capacity_ul - parameters["max_residual_ul"]
                return min(parameters["max_dispense_ul"], int(usable // parameters["dispense_increment_ul"]
                                                              * parameters["dispense_increment_ul"]))
            if reference.startswith("limits."):
                return _limit(asset, reference, parameters)
            section, name = reference.split(".", 1)
            return {"parameters": parameters, "specifications": specifications}[section].get(name)
        return view

    def _runs_action(self, device, action):
        cell = self.session.workcell
        if action == "recover_plate":
            return False  # plate moves follow the kinematic routes and are always seated: nothing to reseat
        if action == "move_plate":
            return any(route["mover"] == device for route in cell.routes.values())  # the plate mover carries the routes
        if action in ACTION_CAPABILITIES:
            return device in cell.capable_devices(action)
        capabilities = cell.devices[device]["capabilities"]
        if action in STATION_STEPS:
            capability, asset_port = STATION_STEPS[action]
            return capability in capabilities and any(port.get("device") == device and port.get("asset_port") == asset_port
                                                       for port in cell.ports.values())
        has_port = any(port.get("device") == device for port in cell.ports.values())
        if action in DEVICE_JOB_STEPS:
            return DEVICE_JOB_STEPS[action] in capabilities and has_port
        # A plugin station's own step (sample_handling): its capability is the action.
        return not self.legacy and action in capabilities and has_port

    def start_commands(self, device):
        asset = self.devices[device]
        allowed = allowed_actions(self.session)
        out = {}
        for verb, start in START_COMMANDS.get(asset, {}).items():
            if start.new and self.legacy:
                continue
            if start.runner == "recover":
                out[verb] = start
            elif start.action is None:
                if any(port.get("device") == device for port in self.session.workcell.ports.values()):
                    out[verb] = start
            elif start.action in allowed and self._runs_action(device, start.action):
                out[verb] = start
        if asset == "microvolume_uv" and self._current_nucleic(device) and "measure_uv" in out:
            start = out["measure_uv"]
            out["measure_uv"] = Start(start.verb, start.action, {"wells": arg("wells", "sample wells", required=False)},
                                      start.plr, "measure selected sample wells, or the task's default wells", start.build)
        return out

    def _current_nucleic(self, device):
        return not self._object(device).legacy_readout

    def settings_spec(self, device):
        """Settings of a device in this task (a setting may name its tasks): a setting that requires the pipetting
        mechanisms is inactive on a liquid handler without them (recorded only)."""
        settings = self.catalog[self.devices[device]].get("settings", {})
        task = self.session.task["task"]
        specs = {name: spec for name, spec in settings.items() if task in spec.get("tasks", (task,))}
        asset = self.devices[device]
        if asset == "microvolume_uv" and not self._current_nucleic(device):
            specs = {name: spec for name, spec in specs.items() if name not in ("application", "factor")}
        if asset == "qpcr_cycler":
            if self._current_nucleic(device):
                from labdojo.simulator.nucleic_acid_devices import value as instrument_value

                specs.pop("threshold_rfu", None)
                specs["protocol"] = specs["protocol"] | {
                    "allow_melt": True, "min_rate": instrument_value("qpcr.min_ramp_rate_c_s"),
                    "melt_min_increment_c": instrument_value("qpcr.melt_min_increment_c"),
                    "default": self._object(device).default_protocol,
                }
            else:
                specs["protocol"] = specs["protocol"] | {
                    "effect": "recorded", "modelled_parts": ["cycles"],
                    "description": ("thermal program with stages of steps and repeats. "
                                    "Exactly one step has plate_read true and its stage's repeats determine the cycles"),
                }
        if any(spec.get("requires") == "pipetting" for spec in specs.values()) and not self._pipetting():
            specs = {name: spec | {"effect": INACTIVE} if spec.get("requires") == "pipetting" else spec
                     for name, spec in specs.items()}
        return specs

    def _pipetting(self):
        cell = self.session.workcell
        return bool(cell.error_model and cell.machine.get("pipetting"))

    def setting(self, device, name):
        """Current value of a setting: set by the agent, else the catalogue default (None without one)."""
        if name in self.settings.get(device, {}):
            return self.settings[device][name]
        return deepcopy(self.settings_spec(device).get(name, {}).get("default"))

    def commands(self, device):
        """Every instrument has the same generic verbs, then its start commands in this task."""
        query = ["analyze"] if self.devices[device] == "qpcr_cycler" and self._current_nucleic(device) else []
        return list(GENERIC) + list(self.start_commands(device)) + query

    def _dynamic(self, device, spec):
        """A spec whose enum or choices come from the task (panels, ports, assay commands, plugin schemas)."""
        if isinstance(spec.get("enum"), str):
            spec = spec | {"enum": self._enum(device, spec["enum"])}
        if spec["type"] == "choices" and "choices" not in spec:
            plugin = task_plugins().get(self.session.task["task"])
            action, field = spec["items"]
            schema = plugin.ACTION_SCHEMAS[action]["properties"][field]["properties"]
            spec = {key: value for key, value in spec.items() if key != "items"} | {
                "choices": {key: list(entry["enum"]) for key, entry in schema.items()}}
        return spec

    def _enum(self, device, name):
        cell = self.session.workcell
        if name == "panels":
            return self._panels()
        if name == "ports":
            return sorted({target for (source, target), route in cell.routes.items() if route["mover"] == device})
        if name == "assay_commands":
            from labdojo.simulator.synthetic_assay import DIAGNOSTICS, PHASES, STATION_FOR
            return [command for command in PHASES + DIAGNOSTICS if STATION_FOR[command] == device]
        raise AssertionError(f"unknown enum {name}")

    def _mover_target(self, device, target):
        cell = self.session.workcell
        route = cell.routes.get((cell.location, target))
        if route is not None and route["mover"] != device:
            raise ValidationError("target", f"the route {cell.location} -> {target} is served by {route['mover']}",
                                  f"call move on {route['mover']}")
        return target

    def _spec_view(self, name, spec, device, static=False):
        spec = self._dynamic(device, spec)
        view = self._view(device, static)
        out = {"type": spec["type"]}
        for key in ("unit", "enum", "description"):
            if key in spec:
                out[key] = spec[key]
        if not self.legacy and "agent_description" in spec:
            out["description"] = spec["agent_description"]
        if spec["type"] in ("number", "integer", "numbers"):
            low, high = _bounds(spec, view) if spec.get("maximum") != "rcf" else self._g_range(device, static)
            if low is not None:
                out["minimum"] = low
            if high is not None:
                out["maximum"] = high
            if "exclusive_minimum" in spec and spec.get("maximum") != "rcf":
                out["exclusive_minimum"] = spec["exclusive_minimum"]
        if spec["type"] == "mix":
            out["repetitions"] = [spec["repetitions_minimum"], spec["repetitions_maximum"]]
            out["volume"] = [view("parameters.min_transfer_ul"), view("parameters.tip_capacity_ul")]
        if spec["type"] == "thermal_protocol":
            out["temperature"] = [view(reference) for reference in spec["temperature_from"]]
            out["max_rate"] = view(spec["rate_from"])
            out["hold_seconds"] = [spec["hold_minimum_s"], spec["hold_maximum_s"]]
            out["repeats"] = [spec["repeats_minimum"], spec["repeats_maximum"]]
            if spec.get("allow_melt"):
                out["min_rate"] = spec["min_rate"]
                out["melt_min_increment_c"] = spec["melt_min_increment_c"]
        if spec["type"] in ("wells", "numbers", "objects") and "items" in spec:
            out["items"] = spec["items"]
        if spec["type"] in ("object", "objects"):
            out["fields"] = {key: self._spec_view(key, field, device, static) for key, field in spec["fields"].items()}
        if spec["type"] == "choices":
            out["choices"] = deepcopy(spec["choices"])
        if "effect" in spec:
            out["effect"] = effect_label(spec, self.legacy)
        if "default" in spec:
            out["default"] = deepcopy(spec["default"])
        if "required" in spec:
            out["required"] = spec["required"]
        return out

    def _panels(self):
        plugin = task_plugins().get(self.session.task["task"])
        schema = getattr(plugin, "ACTION_SCHEMAS", {}).get("run_qpcr", {}) if plugin else {}
        panels = list(schema.get("properties", {}).get("panel", {}).get("enum", []))
        if self.session.task.get("task_version", 1) >= 2 and self.session.task["task"] == "nucleic_readout_qc":
            return ["screen"]
        return panels

    def describe(self):
        return describe(self)

    def manual(self, device=None):
        from labdojo.simulator.instrument_manual import build

        return build(self, device)

    def layer_names(self):
        return list(command_layers(self.session.task))

    def instructions(self):
        if not self.legacy:
            return instructions(self, PROTOCOL in command_layers(self.session.task))
        return self._legacy_instructions()

    def _legacy_instructions(self):
        lines = [
            "Instrument layer: tools describe_instruments and instrument_command.",
            'instrument_command {"device": ID, "command": NAME, "arguments": {...}}; describe_instruments lists every '
            "command, argument range, setting and error identifier of this workcell.",
        ]
        for device, asset in self.devices.items():
            parts = []
            for verb in self.commands(device):
                if verb == "analyze":
                    names = ", ".join(QPCR_ANALYSIS_ARGS)
                elif verb in GENERIC:
                    names = {"set_parameters": ", ".join(self.settings_spec(device)) or "no settings", "get_results": "job_id",
                             "wait": "duration_s optional"}.get(verb, "")
                else:
                    names = ", ".join(self.start_commands(device)[verb].arguments)
                parts.append(f"{verb}({names})")
            lines.append(f"  {device} ({asset}): " + "; ".join(parts))
        pending = sorted({f"{device}.{name}" for device in self.devices
                          for name, spec in self.settings_spec(device).items() if spec["effect"] != MODELLED})
        lines += [
            "A start command (every command that is not set_parameters, get_status, get_results, wait or cancel) is the "
            "protocol step with the same meaning: it uses one command from the budget and moves the plate to the device "
            "automatically. Its job then runs on the workcell clock, which only advances with wait (without duration_s: "
            "until the device's job ends) and with transfers, which finish at once. get_results needs a finished job. "
            "cancel stops a shake or an incubation early and keeps the partial effect. The workcell holds one plate, so "
            "one job runs at a time; while it runs, commands that need the plate"
            + (" and dispatch_protocol and verify_protocol" if PROTOCOL in command_layers(self.session.task) else "")
            + " are refused with WorkcellBusy. set_parameters, get_status, get_results, wait and cancel use no command.",
            "Settings take effect on later jobs. See describe_instruments for settings with recorded parts (\"recorded, "
            "effect pending stage Mx\") or no effect here (\"recorded, no effect on this task's liquid handler\"): "
            + ", ".join(pending) + ".",
            "Errors follow SiLA 2 (sila_error.type): ValidationError names the parameter and a fix; DefinedExecutionError "
            "carries an error_id; UndefinedExecutionError is unexpected; FrameworkError covers job handles "
            "(InvalidCommandExecutionUUID, CommandExecutionNotFinished).",
        ]
        if any("analyze" in self.commands(device) for device in self.devices):
            lines.append("On qPCR, analyze queries stored data and cancel stops the run with partial fluorescence retained.")
        return "\n".join(lines)

    # ---------------------------------------------------------- calls
    def call(self, device, command, arguments=None):
        """Run one instrument command. Returns its result; raises a SilaError subclass on error."""
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.session.workcell.time_s, "device": device,
                 "command": command, "arguments": deepcopy(arguments)}
        self.ledger.append(entry)
        try:
            result = self._call(device, command, arguments)
        except SilaError as error:
            entry.update(outcome=error.kind, **{key: error.fields[key] for key in ("error_id", "error_type", "parameter")
                                                if key in error.fields})
            raise
        except Exception as error:  # anything the existing behaviour did not foresee
            entry.update(outcome="UndefinedExecutionError", exception=type(error).__name__)
            raise UndefinedExecutionError(f"{UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        if "job_id" in result:
            entry["job_id"] = result["job_id"]
        return result

    def _call(self, device, command, arguments):
        if not isinstance(device, str) or device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if not isinstance(arguments, dict):
            raise ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        commands = self.commands(device)
        if command not in commands:
            raise ValidationError("command", f"{device} has no command {command!r} in this task",
                                  f"use one of {', '.join(commands)}")
        handler = {"set_parameters": self.set_parameters, "get_status": self.get_status, "get_results": self.get_results,
                   "wait": self.wait, "cancel": self.cancel, "analyze": self.analyze_qpcr}.get(command)
        if handler is not None:
            return handler(device, arguments)
        return self.start(device, command, arguments)

    def _arguments(self, device, specs, arguments):
        view = self._view(device)
        unknown = sorted(set(arguments) - set(specs))
        if unknown:
            raise ValidationError(unknown[0], f"unknown argument {unknown[0]!r}",
                                  f"use only {', '.join(specs) or 'no arguments'}")
        out = {}
        for name, spec in specs.items():
            if name not in arguments:
                if spec.get("required", True):
                    raise ValidationError(name, f"missing argument {name!r}", f"add {name}")
                continue
            if spec.get("maximum") == "rcf":
                out[name] = self._check_g(device, name, spec, arguments[name])
            elif spec.get("enum") == "assay_commands":
                out[name] = self._check_assay_command(device, name, spec, arguments[name], view)
            else:
                out[name] = check_value(name, self._dynamic(device, spec), arguments[name], view)
        return out

    def _check_assay_command(self, device, name, spec, value, view):
        from labdojo.simulator.synthetic_assay import STATION_FOR

        if isinstance(value, str) and value in STATION_FOR and STATION_FOR[value] != device:
            raise ValidationError(name, f"{name}={value!r} runs at station {STATION_FOR[value]}, not {device}",
                                  f"call run_assay on {STATION_FOR[value]}")
        return check_value(name, self._dynamic(device, spec), value, view)

    def _g_range(self, device, static=False):
        """Centrifuge forces the rotor allows at speeds the motor can run (the Centrifuge.spin rule)."""
        view = self._view(device, static)
        radius_m = view("parameters.plate_rotor_radius_mm") / 1000

        def force(rpm):
            return radius_m * (2 * pi * rpm / 60) ** 2 / STANDARD_GRAVITY
        return (round(force(view("parameters.min_speed_rpm")) + 0.0005, 3),
                min(view("rcf"), force(view("parameters.max_speed_rpm"))))

    def _check_g(self, device, name, spec, value):
        view = self._view(device)
        low, high = self._g_range(device)
        check_value(name, {"type": "number", "unit": "×g", "minimum": low, "maximum": high}, value, view)
        radius_m = view("parameters.plate_rotor_radius_mm") / 1000
        rpm = sqrt(value * STANDARD_GRAVITY / radius_m) * 60 / (2 * pi)
        if not view("parameters.min_speed_rpm") <= rpm <= view("parameters.max_speed_rpm"):
            raise ValidationError(name, f"{name}={value!r} needs {rpm:.0f} rpm, outside the rotor speed range",
                                  f"use a force from {low} to {high} ×g")
        return value

    def set_parameters(self, device, arguments):
        specs = self.settings_spec(device)
        if not specs:
            raise ValidationError("arguments", f"{device} has no settable parameters",
                                  "give the job parameters to its start command instead")
        if not arguments:
            raise ValidationError("arguments", "set_parameters needs at least one setting", f"set one of {', '.join(specs)}")
        if self.active is not None and self.active.device == device:
            raise DefinedExecutionError("DeviceBusy", f"{device} is running {self.active.job_id}",
                                        f"wait for {self.active.job_id} or cancel it, then change settings")
        values = self._arguments(device, {name: spec | {"required": False} for name, spec in specs.items()}, arguments)
        obj = self._object(device)
        for name, value in values.items():
            # Modelled settings held as device parameters (the existing behaviour reads them).
            if self.devices[device] == "qpcr_cycler" and name == "protocol":
                if obj.legacy_readout:
                    obj.parameters["cycle_limit"] = protocol_cycles(value)
                else:
                    obj.protocol = value
            if self.devices[device] == "qpcr_cycler" and name in ("block_max_volume", "threshold_rfu"):
                obj.parameters[name] = value
            if self.devices[device] == "plate_peeler" and name in ("peel_set", "adhere_code"):
                obj.parameters[name] = value
            if self.devices[device] == "microvolume_uv" and name == "sample_volume":
                obj.parameters["sample_ul"] = value
        if self.devices[device] == "microvolume_uv" and "application" in values:
            obj.application = values["application"]
            obj.factor = None
            self.settings.get(device, {}).pop("factor", None)
        if self.devices[device] == "microvolume_uv" and "factor" in values:
            obj.factor = values["factor"]
        self.settings.setdefault(device, {}).update(deepcopy(values))
        return {"device": device, "command": "set_parameters", "time_s": self.session.workcell.time_s,
                "settings": deepcopy(self.settings[device]),
                "effects": {name: effect_label(specs[name], self.legacy) for name in values}}

    def _state(self, device):
        cell = self.session.workcell
        obj = self._object(device)
        if self.devices[device] == "plate_mover":  # synchronous transfers; faulted after a failed one
            return ("faulted" if cell.transfer_failed else "idle"), {"plate_location": cell.location}
        if obj is None:  # the liquid handler: synchronous, no job lifecycle of its own
            view = {"tip_mounted": cell.tip is not None} if cell.error_model else {}
            return "idle", view
        view = obj.inspect()
        return view["state"], view

    def _progress(self, job):
        cell = self.session.workcell
        return {"job_id": job.job_id, "command": job.verb, "started_s": job.started_s,
                "expected_finish_s": self._expected_finish(job), "elapsed_s": round(cell.time_s - job.started_s, 9)}

    def _raw_job(self, job):
        obj = self._object(job.device)
        if job.device in self.session.workcell.readers:
            return obj._jobs[job.job_id.split("/", 1)[1]]
        return obj._jobs[job.job_id]

    def _expected_finish(self, job):
        return self._raw_job(job)["expected_finish_s"]

    def _job_end(self, job):
        """When the running job ends on the device: its planned finish, or an injected fault's time."""
        obj = self._object(job.device)
        raw = self._raw_job(job)
        if raw["status"] != "running":
            return raw["finished_s"]
        if job.device in self.session.workcell.plate_devices:
            fault_s = obj._truth[job.job_id]["fault_s"]
            return fault_s if fault_s is not None else raw["expected_finish_s"]
        return raw["expected_finish_s"]

    def get_status(self, device, arguments):
        self._arguments(device, {}, arguments)
        state, view = self._state(device)
        active = self.active if self.active is not None and self.active.device == device else None
        status = {"device": device, "command": "get_status", "asset": self.devices[device],
                  "time_s": self.session.workcell.time_s, "state": state, "public_state": view,
                  "settings": deepcopy(self.settings.get(device, {})),
                  "active_job": self._progress(active) if active else None,
                  "jobs": [job_id for job_id, job in self.jobs.items() if job.device == device]}
        obj = self._object(device)
        if obj is not None and "orbit_diameter_mm" in getattr(obj, "parameters", {}):
            status["hardware"] = {"orbit_diameter_mm": obj.parameters["orbit_diameter_mm"]}
        return status

    def get_results(self, device, arguments):
        args = self._arguments(device, {"job_id": arg("string", "job")}, arguments)
        job = self.jobs.get(args["job_id"])
        if job is None or job.device != device:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {args['job_id']!r} on {device}",
                                 f"use a job_id returned by a start command on {device} (get_status lists them)")
        if job.status == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job.job_id} is still running",
                                 f"call wait on {device} (expected_finish_s {self._expected_finish(job)})")
        if job.status == "failed":
            if not self.legacy and job.fault in DEVICE_ERRORS:
                raise DefinedExecutionError(job.fault, f"{job.job_id} ended with {job.fault}: "
                                            f"{DEVICE_ERRORS[job.fault]['description']}",
                                            DEVICE_ERRORS[job.fault]["fix"], job=deepcopy(job.record))
            raise DefinedExecutionError("JobFailed", f"{job.job_id} ended with {job.reason}",
                                        "inspect the job record; the device may need a reset", job=deepcopy(job.record))
        return {"device": device, "command": "get_results", "job_id": job.job_id, "status": job.status,
                "job": deepcopy(job.record)}

    def wait(self, device, arguments):
        args = self._arguments(device, {"duration_s": arg("number", "time", unit="s", exclusive_minimum=0,
                                                          required=False)}, arguments)
        session, cell = self.session, self.session.workcell
        before, active = cell.time_s, self.active
        if "duration_s" not in args:
            if active is None or active.device != device:
                raise DefinedExecutionError("NoActiveJob", f"{device} has no running job",
                                            "start a job first, or pass duration_s to let time pass")
            self._resume(active)
        else:
            target = before + args["duration_s"]
            if target - session.time_origin_s > session.limits["time_s"] + 1e-9:
                raise DefinedExecutionError("BudgetExhausted", f"waiting {args['duration_s']} s exceeds the time budget",
                                            f"wait at most {round(session.remaining()['time_s'], 3)} s")
            if active is not None:
                if self._job_end(active) <= target:
                    self._resume(active)
                else:  # the job keeps running; device clocks follow the workcell
                    cell.time_s = target
                    self._object(active.device).advance_to(target)
            cell.time_s = max(cell.time_s, target)
            # Running reads advance the sample clock at their individual measurement times on completion.
            if self.active is None:
                cell.settle()
        finished = active if active is not None and active.status != "running" else None
        return {"device": device, "command": "wait", "time_s": cell.time_s, "waited_s": round(cell.time_s - before, 9),
                "job": ({"job_id": finished.job_id, "status": finished.status, "finished_s": finished.finished_s}
                        if finished else self._progress(active) if active else None),
                "events": deepcopy(finished.events[finished.resumed_at:]) if finished else []}

    def cancel(self, device, arguments):
        self._arguments(device, {}, arguments)
        active = self.active
        asset = self.devices[device]
        stop = "stop_run" if asset == "qpcr_cycler" and self._current_nucleic(device) else CANCELLABLE.get(asset)
        if stop is None:
            raise DefinedExecutionError("CancelNotSupported", f"{device} cannot stop a job early",
                                        f"wait on {device} until the job ends (get_status gives expected_finish_s)")
        if active is None or active.device != device:
            raise DefinedExecutionError("NoActiveJob", f"{device} has no running job", "nothing to cancel")
        method = getattr(self._object(device), stop)
        method(now_s=self.session.workcell.time_s)
        active.cancelled = True
        self._resume(active)
        return {"device": device, "command": "cancel", "time_s": self.session.workcell.time_s, "job_id": active.job_id,
                "status": active.status, "events": deepcopy(active.events[active.resumed_at:])}

    def analyze_qpcr(self, device, arguments):
        args = self._arguments(device, QPCR_ANALYSIS_ARGS, arguments)
        job_id = args["job_id"]
        obj = self._object(device)
        if job_id not in obj._jobs:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {job_id!r} on {device}",
                                 "use the job_id of a completed qPCR run")
        if obj._jobs[job_id]["status"] == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job_id} is still running", "wait or stop the run")
        cell = self.session.workcell
        analyze = getattr(cell, "analyze_qpcr", obj.analyze)
        try:
            result = analyze(job_id, baseline_window=args.get("baseline_window"),
                             threshold_rfu=args.get("threshold_rfu"))
        except ValueError as error:
            raise ValidationError("baseline_window" if "baseline window" in str(error) else "job_id",
                                  str(error), "use acquired cycles from a finished run") from None
        return {"device": device, "command": "analyze", "time_s": cell.time_s, "job_id": job_id, "result": result}

    # ---------------------------------------------------------- jobs
    def _require_free(self):
        if self.active is not None:
            raise DefinedExecutionError("WorkcellBusy", f"{self.active.job_id} on {self.active.device} holds the plate",
                                        f"wait on {self.active.device} or cancel the job first")

    def start(self, device, verb, arguments):
        self._require_free()
        start = self.start_commands(device)[verb]
        args = self._arguments(device, start.arguments, arguments)
        step = start.build(self, device, args) if start.build else {"action": verb, "device": device, **args}
        state, _ = self._state(device)
        if state == "faulted" and start.runner != "recover" and verb != "recover":
            raise DefinedExecutionError("DeviceFaulted", f"{device} is faulted",
                                        "reset the device (protocol step recover_device where the task offers it)"
                                        if self.legacy else f"call recover on {device} first")
        session, cell = self.session, self.session.workcell
        remaining = session.remaining()
        if remaining["commands"] < 1:
            raise DefinedExecutionError("BudgetExhausted", "Command budget exhausted", "submit the answer")
        session.commands += 1
        job = Job(device, verb, step)
        # Every start command is a run of its own in the session's run log, like a dispatched protocol, so
        # scoring that reads submission order (session.runs) sees instrument jobs too.
        run_id = f"instrument-{len(session.runs) + 1}"
        job.run = {"run_id": run_id, "status": "running", "steps_completed": 0}
        session.runs[run_id] = {"status": job.run, "events": job.events, "reads": job.reads}
        try:
            if start.runner == "recover" and step["action"] not in allowed_actions(session):
                # No recover_device step in this task: the workcell's own reset (Workcell.recover_device).
                job.protocol = False
                generator = cell.recover_device(step)
            elif start.runner == "invoke":
                job.protocol = False
                generator = self._device_job(step, remaining, device, verb, args)
            elif start.action is None and start.runner != "recover":
                generator = self._cell_capture(step, remaining)
            else:
                prepared = session.prepare_step(step, remaining)
                generator = cell.execute_protocol({"schema_version": 1, "plate_id": cell.plate.id, "steps": [prepared]})
            return self._drive(job, generator)
        except (KeyError, TypeError, ValueError) as error:
            job.run.update(status="rejected", reason=str(error))
            invalid = _method_error(verb, args, error) if isinstance(error, ValueError) else None
            if invalid is not None:  # a protein instrument refused a method argument
                raise invalid from None
            raise DefinedExecutionError("CommandRejected", str(error), "change the command or the workcell state "
                                        "(get_status and inspect_workcell show it)") from None

    def _cell_capture(self, step, remaining):
        """Cell imaging has no protocol step: the plate moves to the imager and Workcell.device_job runs it."""
        wells = tuple(step["wells"])
        return self._direct_job(step["device"], "capture_cells", "capture_cells",
                                lambda device, now_s: device.start_capture(wells, now_s=now_s), remaining)

    def _device_job(self, step, remaining, device, verb, args):
        """A device method without a protocol step (the protein instruments on a BenchmarkSession workcell)."""
        capability = self.catalog[self.devices[device]]["capabilities"][0]
        return self._direct_job(device, verb, capability, lambda obj, now_s: getattr(obj, verb)(**args, now_s=now_s),
                                remaining)

    def _direct_job(self, device_id, action, capability, starter, remaining):
        """Move the plate to the device's port, then run starter(device, now_s) as Workcell.device_job."""
        cell = self.session.workcell
        port = next(port_id for port_id, port in cell.ports.items() if port.get("device") == device_id)

        def run(cell):
            if cell.transfer_failed:
                raise ValueError("Workcell halted after a transfer failure")
            for target in cell.route_path(cell.location, port):
                cell.settle()
                if not (yield from cell.auto_move(target)):
                    return False
            cell.settle()
            completed = yield from cell.device_job({"action": action, "port": port}, capability,
                                                   lambda device: starter(device, cell.time_s))
            cell.settle()
            return completed

        trial = deepcopy(cell)
        for _ in run(trial):
            pass
        if trial.time_s - cell.time_s > remaining["time_s"]:
            raise ValueError("Insufficient simulation time for the next action")
        return run(cell)

    def _observe(self, job, event, record):
        session = self.session
        session.record(job.events, job.reads, event, record)
        device_job = record if record is not None else event.get("device_job")
        if device_job is not None and device_job["status"] not in ("running", "completed"):
            job.failed_job = device_job
        if event.get("auto") and event["event"] == "transfer_started":
            job.move_started = event["time_s"]
        elif event.get("auto") and event["event"] in ("transfer_completed", "transfer_failed"):
            session.auto_moves += 1
            job.auto_moves.append(session.auto_move_view(0, job.move_started, event))

    def _drive(self, job, generator):
        """Run the step until its job starts (then suspend) or, for a synchronous step, to the end."""
        cell = self.session.workcell
        start_time = cell.time_s
        while True:
            try:
                event, record = next(generator)
            except StopIteration:
                job.started_s = start_time if job.started_s is None else job.started_s
                self._complete(job, synchronous=True)
                break
            self._observe(job, event, record)
            if "job_id" in event and job.job_id is None:
                job.job_id, job.generator, job.started_s = event["job_id"], generator, event["time_s"]
                job.resumed_at = len(job.events)
                self.jobs[job.job_id] = job
                self.active = job
                if self._raw_job(job)["status"] != "running":  # a fault at start ends the job at once
                    self._resume(job)
                break
            if event["event"] == "pipette_started":
                job.started_s = event["time_s"]
        response = {"device": job.device, "command": job.verb, "time_s": cell.time_s, "run_id": job.run["run_id"],
                    "job_id": job.job_id, "status": job.status, "started_s": job.started_s}
        if job.status == "running":
            response["expected_finish_s"] = self._expected_finish(job)
        else:
            response["finished_s"] = job.finished_s
        if job.reason:
            response["reason"] = job.reason
        response["events"] = deepcopy(job.events)
        if job.auto_moves:
            response["auto_moves"] = deepcopy(job.auto_moves)
        return response

    def _resume(self, job):
        try:
            for event, record in job.generator:
                self._observe(job, event, record)
        except (KeyError, TypeError, ValueError) as error:
            self.active = None
            raise UndefinedExecutionError(f"{UNDEFINED_ERROR} ({type(error).__name__} while finishing {job.job_id})") \
                from error
        self._complete(job)

    def _complete(self, job, synchronous=False):
        session, cell = self.session, self.session.workcell
        if self.active is job:
            self.active = None
        job.generator = None
        job.finished_s = cell.time_s
        if cell.transfer_failed:
            job.status, job.reason, job.fault = "failed", "transfer_failed", "placement_failed"
        elif job.failed_job is not None:
            stopped = job.failed_job.get("status") == "stopped"
            job.status = "cancelled" if stopped and job.cancelled else "failed"
            job.reason = "cancelled" if job.status == "cancelled" else job.failed_job.get("error") or "device_job_failed"
            job.fault = job.failed_job.get("error") if job.status == "failed" else None
        else:
            job.status = "completed"
            if job.protocol:
                session.history.append(deepcopy(job.step))
        job.run.update(status=job.status, steps_completed=int(job.status == "completed"))
        if job.reason:
            job.run["reason"] = job.reason
        if job.auto_moves:
            job.run["auto_moves"] = deepcopy(job.auto_moves)
        if synchronous:
            # A transfer, or a start command whose automatic move failed before its job started.
            self.transfers += 1
            job.job_id = f"{job.device}/{job.verb}-{self.transfers}"
            self.jobs[job.job_id] = job
            parameters = (job.step["dispenses"][0] if "dispenses" in job.step
                          else {key: value for key, value in job.step.items() if key != "action"})
            job.record = {"job_id": job.job_id, "command": job.verb, "status": job.status, "started_s": job.started_s,
                          "finished_s": job.finished_s, "parameters": deepcopy(parameters)}
        elif job.reads:
            job.record = deepcopy(job.reads[-1])
        else:
            job.record = deepcopy(self._raw_job(job))


# ---------------------------------------------------------------- a workcell with several carriers

class CarrierLayer:
    """Instrument commands on a workcell whose carriers sit in different instruments and that keeps its own clock
    (protein_pipeline.ProteinPipeline: cell.devices {id: PlateDevice}, cell.time_s). call() raises SilaError.

    A start command calls the device method of its verb at the workcell time and returns the job_id; the job
    holds the carriers loaded in its instrument, and jobs on different instruments run at the same time. wait
    advances the workcell clock to the end of that device's job (or by duration_s) and the device with it; other
    devices catch up when a command touches them, so their state is the same as if they had followed the clock.
    Carrier moves, door, cassette and lid actions stay with the workcell (its protocol layer); a carrier cannot
    leave a running instrument. There is no command budget and there are no settings: the method of a run is given
    to its start command (METHOD_ARGUMENTS: column, flow rate, ... for run_sec; steps, shake speed, plate temperature
    and data rate for run_bli; the thermal ramp for run_nanodsf). A start command without method arguments calls the
    device as before and runs its fixed demonstration method (protein_characterization.py)."""

    uses_command = False
    legacy = False

    def __init__(self, cell):
        self.cell = cell
        self.catalog = CATALOG
        self.jobs = {}
        self.ledger = []

    @property
    def devices(self):
        """{device ID: asset} of the standard instrument classes the workcell holds now. A subclass with its own
        method signature (the active-yield and qualified-yield pipelines replace instruments after construction)
        is not on the layer yet and keeps its direct calls."""
        from labdojo.simulator.protein_characterization import DEVICES as STANDARD

        return {device_id: device.key for device_id, device in self.cell.devices.items()
                if device.key in ASSETS and type(device) is STANDARD.get(device.key)}

    @property
    def time_s(self):
        return self.cell.time_s

    def layer_names(self):
        return [INSTRUMENT]

    def _object(self, device):
        return self.cell.devices[device]

    def _view(self, device, static=False):
        asset = self.devices[device]
        parameters = self._object(device).parameters
        specifications = self.catalog[asset].get("specifications", {})

        def view(reference):
            if reference.startswith("limits."):
                return _limit(asset, reference, parameters)
            section, name = reference.split(".", 1)
            return {"parameters": parameters, "specifications": specifications}[section].get(name)
        return view

    _spec_view = InstrumentLayer._spec_view
    _dynamic = InstrumentLayer._dynamic

    def settings_spec(self, device):
        return dict(self.catalog[self.devices[device]].get("settings", {}))

    def start_commands(self, device):
        return dict(START_COMMANDS.get(self.devices[device], {}))

    def commands(self, device):
        return list(GENERIC) + list(self.start_commands(device))

    def describe(self):
        return describe(self)

    def manual(self, device=None):
        from labdojo.simulator.instrument_manual import build

        return build(self, device)

    def call(self, device, command, arguments=None):
        """Run one instrument command. Returns its result; raises a SilaError subclass on error."""
        arguments = {} if arguments is None else arguments
        entry = {"index": len(self.ledger) + 1, "time_s": self.cell.time_s, "device": device, "command": command,
                 "arguments": deepcopy(arguments)}
        self.ledger.append(entry)
        try:
            result = self._call(device, command, arguments)
        except SilaError as error:
            entry.update(outcome=error.kind, **{key: error.fields[key] for key in ("error_id", "error_type", "parameter")
                                                if key in error.fields})
            raise
        except Exception as error:
            entry.update(outcome="UndefinedExecutionError", exception=type(error).__name__)
            raise UndefinedExecutionError(f"{UNDEFINED_ERROR} ({type(error).__name__} in {command})") from error
        entry["outcome"] = "ok"
        if "job_id" in result:
            entry["job_id"] = result["job_id"]
        return result

    def _call(self, device, command, arguments):
        if not isinstance(device, str) or device not in self.devices:
            raise ValidationError("device", f"unknown device {device!r}", f"use one of {', '.join(self.devices)}")
        if not isinstance(arguments, dict):
            raise ValidationError("arguments", "arguments must be an object", "pass {} or named arguments")
        commands = self.commands(device)
        if command not in commands:
            raise ValidationError("command", f"{device} has no command {command!r}", f"use one of {', '.join(commands)}")
        obj = self._object(device)
        obj.advance_to(self.cell.time_s)
        handler = {"set_parameters": self.set_parameters, "get_status": self.get_status,
                   "get_results": self.get_results, "wait": self.wait, "cancel": self.cancel}.get(command)
        if handler is not None:
            return handler(device, arguments)
        return self.start(device, command, arguments)

    def _arguments(self, device, specs, arguments):
        return InstrumentLayer._arguments(self, device, specs, arguments)

    def _active(self, device):
        obj = self._object(device)
        job_id = obj.inspect()["active_job"]
        return obj._jobs[job_id] if job_id else None

    def set_parameters(self, device, arguments):
        raise ValidationError("arguments", f"{device} has no settable parameters in this simulation",
                              "give the job parameters to its start command instead")

    def get_status(self, device, arguments):
        self._arguments(device, {}, arguments)
        view = self._object(device).inspect()
        active = self._active(device)
        return {"device": device, "command": "get_status", "asset": self.devices[device], "time_s": self.cell.time_s,
                "state": view["state"], "public_state": view, "settings": {},
                "active_job": None if active is None else {
                    "job_id": active["job_id"], "command": active["command"], "started_s": active["started_s"],
                    "expected_finish_s": active["expected_finish_s"],
                    "elapsed_s": round(self.cell.time_s - active["started_s"], 9)},
                "jobs": [job_id for job_id, owner in self.jobs.items() if owner == device]}

    def get_results(self, device, arguments):
        args = self._arguments(device, {"job_id": arg("string", "job")}, arguments)
        if self.jobs.get(args["job_id"]) != device:
            raise FrameworkError("InvalidCommandExecutionUUID", f"no job {args['job_id']!r} on {device}",
                                 f"use a job_id returned by a start command on {device} (get_status lists them)")
        job = self._object(device).job_result(args["job_id"])
        if job["status"] == "running":
            raise FrameworkError("CommandExecutionNotFinished", f"{job['job_id']} is still running",
                                 f"call wait on {device} (expected_finish_s {job['expected_finish_s']})")
        if job["status"] == "failed":
            fault = job.get("error")
            if fault in DEVICE_ERRORS:
                raise DefinedExecutionError(fault, f"{job['job_id']} ended with {fault}: "
                                            f"{DEVICE_ERRORS[fault]['description']}", DEVICE_ERRORS[fault]["fix"], job=job)
            raise DefinedExecutionError("JobFailed", f"{job['job_id']} ended with {fault}",
                                        "inspect the job record; the device may need a reset", job=job)
        return {"device": device, "command": "get_results", "job_id": job["job_id"], "status": job["status"], "job": job}

    def _job_end(self, device, job):
        truth = self._object(device)._truth[job["job_id"]]
        return truth["fault_s"] if truth["fault_s"] is not None else job["expected_finish_s"]

    def wait(self, device, arguments):
        args = self._arguments(device, {"duration_s": arg("number", "time", unit="s", exclusive_minimum=0,
                                                          required=False)}, arguments)
        obj, before, active = self._object(device), self.cell.time_s, self._active(device)
        if "duration_s" not in args:
            if active is None:
                raise DefinedExecutionError("NoActiveJob", f"{device} has no running job",
                                            "start a job first, or pass duration_s to let time pass")
            target = max(before, self._job_end(device, active))
        else:
            target = before + args["duration_s"]
        obj.advance_to(max(target, before))
        self.cell.time_s = max(target, before)
        job = obj.job_result(active["job_id"]) if active is not None else None
        return {"device": device, "command": "wait", "time_s": self.cell.time_s,
                "waited_s": round(self.cell.time_s - before, 9),
                "job": None if job is None else (
                    {"job_id": job["job_id"], "status": job["status"], "finished_s": job["finished_s"]}
                    if job["status"] != "running" else
                    {"job_id": job["job_id"], "command": job["command"], "started_s": job["started_s"],
                     "expected_finish_s": job["expected_finish_s"],
                     "elapsed_s": round(self.cell.time_s - job["started_s"], 9)}),
                "events": []}

    def cancel(self, device, arguments):
        self._arguments(device, {}, arguments)
        raise DefinedExecutionError("CancelNotSupported", f"{device} cannot stop a job early",
                                    f"wait on {device} until the job ends (get_status gives expected_finish_s)")

    def start(self, device, verb, arguments):
        start = self.start_commands(device)[verb]
        args = self._arguments(device, start.arguments, arguments)
        obj = self._object(device)
        state = obj.inspect()["state"]
        if verb == "recover":
            if state != "faulted":
                raise DefinedExecutionError("CommandRejected", f"{device} is not faulted", "recover only after a fault")
            obj.recover()
            return {"device": device, "command": verb, "time_s": self.cell.time_s, "status": "completed",
                    "events": []}
        if state == "running":
            raise DefinedExecutionError("DeviceBusy", f"{device} is running a job", f"wait on {device} first")
        if state == "faulted":
            raise DefinedExecutionError("DeviceFaulted", f"{device} is faulted", f"call recover on {device} first")
        try:
            job_id = getattr(obj, verb)(**args, now_s=self.cell.time_s)
        except ValueError as error:
            invalid = _method_error(verb, args, error)
            if invalid is not None:  # a method argument out of the range that depends on the column or the carrier
                raise invalid from None
            raise DefinedExecutionError("CommandRejected", str(error), "load the carriers this instrument needs and "
                                        "close its access (the workcell's protocol actions do it)") from None
        self.jobs[job_id] = device
        job = obj.job_result(job_id)
        response = {"device": device, "command": verb, "time_s": self.cell.time_s, "job_id": job_id,
                    "status": job["status"], "started_s": job["started_s"]}
        response["expected_finish_s" if job["status"] == "running" else "finished_s"] = (
            job["expected_finish_s"] if job["status"] == "running" else job["finished_s"])
        response["events"] = []
        return response


# ---------------------------------------------------------------- evidence of the literal setting values

def _setting_evidence():
    """Literal ranges, choices and defaults of the settings in instrument_assets.toml, in the convention of
    liquid_model.PARAMETERS, for parameter_registry.py. Ranges taken from [parameters] or [specifications]
    (range_from) are registered there already."""
    table = {}
    for asset in ASSETS:
        for name, spec in CATALOG[asset].get("settings", {}).items():
            if "evidence" not in spec:
                continue
            base = {"unit": spec.get("unit", "-"), "evidence": spec["evidence"], "source": spec["source"],
                    "affects": spec["affects"]}
            key = f"{asset}.{name}"
            if "minimum" in spec:
                table[key] = base | {"range": (spec["minimum"], spec["maximum"])}
            elif "enum" in spec:
                table[key] = base | {"choices": tuple(spec["enum"]), "unit": "-"}
            elif spec["type"] == "mix":
                table[key] = base | {"range": (spec["repetitions_minimum"], spec["repetitions_maximum"]),
                                     "unit": "repetitions"}
            elif spec["type"] == "thermal_protocol":
                table[f"{key}.hold_seconds"] = base | {"range": (spec["hold_minimum_s"], spec["hold_maximum_s"]),
                                                       "unit": "s"}
                table[f"{key}.repeats"] = base | {"range": (spec["repeats_minimum"], spec["repeats_maximum"]),
                                                  "unit": "repeats"}
            if "default" in spec:
                default = spec["default"]
                if spec["type"] == "thermal_protocol":
                    table[f"{key}.default_cycles"] = base | {"value": protocol_cycles(default), "unit": "cycles"}
                else:
                    table[f"{key}.default"] = base | {"value": default}
    return table


SETTING_EVIDENCE = _setting_evidence()
