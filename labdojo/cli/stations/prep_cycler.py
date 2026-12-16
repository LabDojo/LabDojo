"""DNA 核心工作站的 opt-in CFX 热处理与 SYBR qPCR。"""

from copy import deepcopy
from functools import cache
from weakref import WeakKeyDictionary, ref

from labdojo.simulator.device_commands import ValidationError, arg, check_value
from labdojo.simulator.plate_devices import load_catalog

from .common import Station, StationAction, reject, require_seal
from .qpcr_cycler import (
    STATION as DEFAULT_STATION,
    _FIELDS as _QPCR_FIELDS,
    _RUN_ARGS as _QPCR_ARGS,
    _SETTINGS,
    _configure as _configure_wells,
    _pick,
    _result as _protocol_result,
    _selected_wells,
    _settings_specs,
    _validate_run,
)


_ASSET = "qpcr_cycler"
_WORKCELLS = WeakKeyDictionary()
_RUN_ARGS = {name: spec for name, spec in _QPCR_ARGS.items() if name != "replicates"}
_ELAPSED = {"elapsed_s": {"unit": "s", "description": "actual duration when the job ends or is stopped"}}
_RUN_FIELDS = _ELAPSED | {name: spec for name, spec in _QPCR_FIELDS.items()
                         if name != "measurements[].replicate_ct[]"}
_THERMAL_FIELDS = _ELAPSED | {"cycles_completed": {"unit": "cycles", "description": "completed amplification cycles"}}
_BLOCK_PRECONDITIONS = ("Plate seated at this device, device idle, plate sealed (CLI rule), and every filled "
                        "well at or below the nominal block_max_volume.")


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


def _configure_stocks(device, layout, workflow, config):
    # configure 先于工厂回调运行，在这里注册组分后才能核对储液。
    from labdojo.simulator import dna_samples  # noqa: F401
    from labdojo.simulator.sample_state import components

    stocks = workflow["stocks"]
    for name, contents in config.get("stock_components", {}).items():
        if name not in stocks:
            raise ValueError(f"{device}: stock_components references unknown stock {name}")
        stocks[name]["components"] = components(contents)


def _configure(device, layout, workflow, config):
    _configure_stocks(device, layout, workflow, config)
    _configure_wells(device, layout, workflow, config)


def _setup(session, device):
    specs = session.catalog[_ASSET]["settings"]
    session.settings[device].update({name: deepcopy(specs[name]["default"]) for name in _SETTINGS})
    _WORKCELLS[session.device_object(device)] = ref(session.workcell)


@cache
def _thermal_spec():
    asset = load_catalog()[_ASSET]
    specifications = asset["specifications"]
    specs = _settings_specs({"protocol": dict(asset["settings"]["protocol"])}, asset["parameters"], specifications)
    return specs["protocol"], specifications


def _thermal_arguments(device, parameters, plate):
    spec, _ = _thermal_spec()
    return {"protocol": arg(
        "native", "thermal program as JSON with stages, steps and repeats. A plate_read step and terminal melt "
        "are optional. If omitted, uses the configured protocol.", required=False,
    ) | _pick(spec, ("temperature", "hold_seconds", "repeats", "min_rate", "max_rate", "melt_min_increment_c"))}


def _checked_thermal_protocol(protocol):
    spec, specifications = _thermal_spec()
    stages = protocol.get("stages") if isinstance(protocol, dict) else None
    readless = isinstance(stages, list) and bool(stages) and not any(
        step.get("plate_read") is True for stage in stages if isinstance(stage, dict)
        for step in (stage["steps"] if isinstance(stage.get("steps"), list) else ()) if isinstance(step, dict)
    )
    if readless:
        # 共用校验器要求一个读板步。临时补一个合法阶段，校验后移除，只把原程序交给内核。
        read = {"steps": [{"temperature": spec["temperature"][0], "hold_seconds": spec["hold_seconds"][0],
                           "plate_read": True}], "repeats": 1}
        protocol = protocol | {"stages": [*stages, read]}
    checked = check_value("protocol", spec, protocol, lambda path: specifications[path.split(".", 1)[1]])
    if readless:
        checked["stages"].pop()
    return checked


def _validate_thermal(view, values):
    if "protocol" in values:
        _checked_thermal_protocol(values["protocol"])


def _require_block(view, values, checks):
    sealer = next((device for device, record in sorted(view["devices"].items())
                   if record["asset"] == "plate_sealer"), None)
    fix = f"move the plate to {sealer} and call {sealer} seal first" if sealer else "use a sealed plate"
    require_seal(view, True, checks, "The plate must be sealed for a CFX run", fix)
    volumes = view["plate"]["well_volume_ul"]
    for well, volume in sorted(volumes.items()):
        if volume > view["settings"]["block_max_volume"]:
            reject("CommandRejected", f"Well {well} exceeds block_max_volume",
                   "reduce the nominal reaction volume or raise block_max_volume within the device limits")


def _require_protocol(view, values, checks):
    _require_block(view, values, checks)
    volumes = view["plate"]["well_volume_ul"]
    for well in _selected_wells(values):
        if volumes.get(well, 0) <= 0:
            reject("CommandRejected", f"Well {well} has no nominal reaction volume", "select a prepared well")


def _block_fill(device_obj, settings):
    volumes = _WORKCELLS[device_obj]().public_well_volumes()
    return {"nominal_volume_ul": max(volumes.values(), default=0) or None,
            "block_max_volume": settings["block_max_volume"]}


def _start_thermal(device_obj, values, settings):
    protocol = (_checked_thermal_protocol(values["protocol"]) if "protocol" in values else settings["protocol"])
    return device_obj.run_thermal_program(protocol, **_block_fill(device_obj, settings))


def _start_protocol(device_obj, values, settings):
    device_obj.protocol = settings["protocol"]
    return device_obj.run_protocol(values["wells"], control=values["control"], panel=values["panel"],
                                   standards=values.get("standards"), **_block_fill(device_obj, settings))


def _thermal_result(record, elapsed_s):
    return _pick(record.get("result", {}), ("cycles_completed",))


STATION = Station(
    _ASSET, layout_opt_in=True, workcell_factory=_workcell_factory, configure=_configure, setup=_setup,
    settings=_SETTINGS, settings_specs=_settings_specs, recoverable=False, view_jobs=True,
    actions={
        "run_thermal_program": StationAction(
            "run_thermal_program", "run a thermal program on the entire filled plate without returning measurements",
            synchronous=False, measurement=False, kernel_action="run_thermal_program", cancel="stop_run",
            arguments=_thermal_arguments, validate=_validate_thermal,
            require=_require_block, start=_start_thermal, result=_thermal_result, returns=_THERMAL_FIELDS,
            preconditions=_BLOCK_PRECONDITIONS,
        ),
        "run_protocol": StationAction(
            "run_protocol", "run the configured thermal program and acquire SYBR fluorescence from selected wells",
            synchronous=False, measurement=True, budget=("reads",), kernel_action="run_qpcr", cancel="stop_run",
            arguments=lambda device, parameters, plate: _RUN_ARGS, validate=_validate_run,
            require=_require_protocol, start=_start_protocol, result=_protocol_result, returns=_RUN_FIELDS,
            preconditions=(_BLOCK_PRECONDITIONS + " Use distinct, filled reaction and control wells. "
                           "Set a protocol with a plate read and an optional melt scan."),
        ),
        "analyze": DEFAULT_STATION.actions["analyze"],
    },
)
