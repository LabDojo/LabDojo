"""微量紫外调零和测量。接口说明见 common.py。"""

from labdojo.simulator.device_commands import START_COMMANDS, arg

from .common import Station, StationAction, reject, require_seal


_ASSET = "microvolume_uv"
_COMMANDS = START_COMMANDS[_ASSET]
_PRECONDITIONS = ("plate seated at this device, device idle, plate unsealed (CLI rule), and each selected well "
                  "has at least the nominal sample volume. The job cannot be cancelled.")
_RESULT_FIELDS = {
    "sample_ul": {"unit": "µL", "description": "nominal aliquot per selected well"},
    "application": {"description": "measurement application"},
    "factor": {"unit": "per AU (10 mm)", "description": "conversion factor of the application"},
    "blank_applied": {"description": "whether a stored blank was subtracted"},
    "measurements": {"description": "per-well results in selection order"},
}
_OPTICAL_FIELDS = {
    "well": {"description": "well position"},
    "a230": {"unit": "OD (10 mm)", "description": "normalized absorbance at 230 nm"},
    "a260": {"unit": "OD (10 mm)", "description": "normalized absorbance at 260 nm"},
    "a280": {"unit": "OD (10 mm)", "description": "normalized absorbance at 280 nm"},
    "path_length_mm": {"unit": "mm", "description": "pedestal path length used"},
}
_CONCENTRATION_FIELDS = {
    "concentration_ng_ul": {"unit": "ng/µL", "description": "dsDNA concentration if quantifiable"},
    "concentration_mg_ml": {"unit": "mg/mL", "description": "protein concentration if quantifiable"},
    "a260_a280": {"unit": "1", "description": "ratio of A260 to A280 when available"},
    "a260_a230": {"unit": "1", "description": "ratio of A260 to A230 when available"},
}


def _configure(device, layout, workflow, config):
    initial_wells = workflow["initial_wells"]
    for well, components in config.get("components_by_well", {}).items():
        if well not in initial_wells:
            raise ValueError(f"{device}: components_by_well references unknown well {well} not in initial_wells")
        initial = initial_wells[well]
        initial["components"] = initial.get("components", {}) | components


def _setup(session, device):
    obj = session.device_object(device)
    session.settings[device].update(sample_volume=obj.parameters["sample_ul"], application=obj.application)


def _wells(values):
    return (values["well"],) if "well" in values else values["wells"]


def _require(view, values, checks):
    peeler = next((device for device, record in sorted(view["devices"].items())
                   if record["asset"] == "plate_peeler"), None)
    fix = (f"move the plate to {peeler} and call {peeler} peel first" if peeler else "use an unsealed plate")
    require_seal(view, False, checks, "The plate must be unsealed for microvolume UV sampling", fix)
    volumes = view["plate"]["well_volume_ul"]
    for well in _wells(values):
        if volumes.get(well, 0.0) < view["settings"]["sample_volume"]:
            reject("CommandRejected", f"Well {well} has insufficient nominal volume for UV sampling",
                   "add liquid to the well or lower the sample volume")


def _start(device_obj, values, settings):
    device_obj.parameters["sample_ul"] = settings["sample_volume"]
    device_obj.application = settings["application"]
    device_obj.factor = None
    if "well" in values:
        return device_obj.blank_uv(values["well"])
    return device_obj.measure_uv(values["wells"])


def _consume(volumes, values, settings):
    for well in _wells(values):
        volumes[well] -= settings["sample_volume"]


def _settle(session, device, job):
    if job["status"] == "completed":
        with session.nominal_wells_at(device) as wells:
            _consume(wells, job["values"], job["settings"])


def _project(view, values, checks):
    _consume(view["plate"]["well_volume_ul"], values, view["settings"])


def _action(name, arguments, *, blank):
    fields = _OPTICAL_FIELDS | {"status": {"description": (
        "ok, above_detection, or insufficient_sample" if blank else
        "ok, above_detection, below_detection, or insufficient_sample")}}
    if not blank:
        fields |= _CONCENTRATION_FIELDS

    def result(record, elapsed_s):
        data = record.get("result", {})
        public = {key: data[key] for key in _RESULT_FIELDS if key in data}
        if "measurements" in public:
            public["measurements"] = [{key: row[key] for key in fields if key in row}
                                      for row in public["measurements"]]
        return public

    return StationAction(
        name=name, description=(_COMMANDS[name].description if blank else "measure selected wells by microvolume UV"),
        synchronous=False, kernel_action=_COMMANDS[name].action, measurement=True, budget=("reads",),
        arguments=lambda device, parameters, plate: arguments, require=_require, start=_start,
        settle=_settle, project=_project, result=result, preconditions=_PRECONDITIONS,
        returns=_RESULT_FIELDS | {f"measurements[].{key}": value for key, value in fields.items()},
    )


STATION = Station(
    _ASSET, settings=("application", "sample_volume"), setup=_setup, configure=_configure, recoverable=False,
    actions={
        "blank": _action("blank", _COMMANDS["blank"].arguments, blank=True),
        "measure_uv": _action("measure_uv", {"wells": arg("wells", "distinct sample wells, in read order")}, blank=False),
    },
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
setup = _setup
