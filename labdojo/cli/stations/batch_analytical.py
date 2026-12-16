"""CLI adapters for the analytical and analytical-extra call layers."""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli.errors import StationFault
from labdojo.cli.stations import register

from .batch_common import ANALYTICAL, Batch, batch_station, catalog_entry, external_job, with_labware_actions
from .common import reject


GC = "agilent_gc8890b"
HEADSPACE = "agilent_hs8697"
PA800 = "sciex_pa800"
ICPMS = "shimadzu_icpms2030"
VARIO = "elementar_varioel"
TOC = "shimadzu_tocl"
SPE = "biotage_extrahera"

BASE_ASSETS = (
    "agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity", PA800, GC, HEADSPACE,
)
EXTRA_ASSETS = (
    "thermo_dionexintegrion", "agilent_1260sfc", ICPMS, VARIO, TOC, SPE,
)
EXTRA_OFFICIAL_OPS_ASSETS = frozenset((
    SPE,
    "thermo_dionexintegrion",
    "agilent_1260sfc",
    ICPMS,
    VARIO,
    TOC,
))
PRECONDITIONS = {
    "agilent_hplc1260": "Device idle and recovered, vials in the sample tray, and method within pressure limits.",
    "thermo_orbitrapexploris": "Device idle and recovered, vials in the sample rack, and valid LC pressure and MS scan range.",
    "agilent_1290infinity": "Device idle and recovered, vials in the sample tray, and valid column pressure and RID flow.",
    PA800: "Device idle and recovered, sample vials in the listed SI positions, and vials at every required time-program inlet and outlet.",
    GC: "GC idle and recovered, with a valid oven and inlet method and no headspace sequence using it.",
    HEADSPACE: "Sampler and connected GC idle and recovered, with samples in the tray and liquid below the selected vial size.",
    "thermo_dionexintegrion": "Device idle and recovered, vials in the tray, and valid eluent and pressure settings.",
    "agilent_1260sfc": "Device idle and recovered, vials in the tray, and valid pump and back-pressure settings.",
    ICPMS: "Device idle and recovered, vials in the tray, and valid isotope and internal-standard settings.",
    VARIO: "Device idle and recovered, with prepared tin capsules in the carousel within the instrument's sample limits.",
    TOC: "Device idle and recovered, with vials in the tray and a valid carbon analysis method.",
    SPE: "Device idle and recovered, with sample and collection vials, and enough solvent above the bottle dead volume.",
}
RESULT_KEYS = {
    "injections": "Per-row instrument records and acquired measurements.",
    "steps": "Execution records for the solid-phase extraction method.",
    "collection": "Collection positions and vial IDs.",
}
ORBITRAP_TUNE_V2 = "orbitrap_tune_v2"

SPE_HIDDEN_VOLUME_FIELDS = frozenset(("steps[].passed_ul", "steps[].residual_ul", "collection[].volume_ul"))
SPE_PRIVATE_RESULT_FIELDS = frozenset(("steps[].dispensed_ul", "steps[].wells_with_residual", "steps[].overflow_wells"))
PA800_PRIVATE_STEP_FIELDS = frozenset(("steps[].volume_ul", "steps[].pushed_ul", "steps[].capillary_volumes"))
METHOD_CHECK = "Verify the method and required labware on {device}; the device checks them when it runs."
GC_CHECK = "Verify that the connected GC is idle and recovered when the headspace sequence starts."
SCALAR_TYPES = frozenset(("number", "integer", "string", "boolean"))


def layer_module(asset):
    if asset in EXTRA_ASSETS:
        from labdojo.simulator import analytical_extra_devices

        return analytical_extra_devices
    from labdojo.simulator import analytical_station

    return analytical_station


def prepared_labware(session, members):
    for device in members:
        for item in session.workcell.devices[device]["parameters"].get("labware", ()):
            yield device, item


def build_layer(session, members):
    from labdojo.simulator import analytical_extra_devices, analytical_station

    modes_by_asset = {}
    for device, asset in members.items():
        modes_by_asset.setdefault(asset, set()).add(session.cli_mode(device))
    for asset, modes in modes_by_asset.items():
        if len(modes) > 1:
            raise ValueError(f"Conflicting CLI modes for analytical asset {asset!r}: {sorted(modes, key=str)}")
    if len(members) != len(set(members.values())):
        raise ValueError("An analytical layout supports at most one device per asset")
    assets = sorted(members.values())  # The GC must be constructed before the headspace sampler.
    if HEADSPACE in assets and GC not in assets:
        raise ValueError("The analytical layout needs an Agilent 8890B GC for its 8697 headspace sampler")
    configs = {device: session.station_config(device) for device in members}
    faults = {asset: {int(index): error for index, error in configs[device].get("faults", {}).items()}
              for device, asset in members.items()}
    cls = analytical_extra_devices.AnalyticalExtraStation if assets[0] in EXTRA_ASSETS else analytical_station.AnalyticalStation
    official_assets = frozenset(
        asset for device, asset in members.items() if session.cli_mode(device) in ("official_ops", ORBITRAP_TUNE_V2)
    )
    if official_assets and assets[0] in EXTRA_ASSETS:
        unsupported = sorted(official_assets - EXTRA_OFFICIAL_OPS_ASSETS)
        if unsupported:
            raise ValueError(
                f"cli_mode='official_ops' is not supported on analytical_extra assets: {', '.join(unsupported)}"
            )
    layer_kwargs = {"assets": assets, "faults": faults, "seed": next(iter(configs.values()))["seed"]}
    if official_assets:
        layer_kwargs["official_ops"] = official_assets
    if any(session.cli_mode(device) == ORBITRAP_TUNE_V2 for device in members):
        layer_kwargs["orbitrap_tune_v2"] = True
    layer = cls(**layer_kwargs)
    for device, item in prepared_labware(session, members):
        labware_id = item["id"]
        components = configs[device].get("components", {}).get(labware_id, {})
        if item["format"] == "tin_capsule":
            layer.add_capsule(labware_id, components)
        else:
            layer.add_vial(labware_id, item["nominal_volume_ul"], components, capacity_ul=item.get("capacity_ul"))
        if "position" in item:
            ANALYTICAL.load(layer, members[device], labware_id, item["position"])
    return layer


def setup_labware(setup, session, device):
    obj = setup(session, device)
    if obj.layer_device == ICPMS and session.cli_enabled(device):
        obj.calibration_jobs = session.jobs
    if session.cli_mode(device) == ORBITRAP_TUNE_V2:
        obj.calibration_jobs = session.jobs
    if not hasattr(obj.bench, "labware_metadata"):
        obj.bench.labware_metadata = {
            item["id"]: {key: item[key] for key in ("id", "format", "label", "nominal_volume_ul") if key in item}
            for _, item in prepared_labware(session, obj.bench.devices)
        }
    return obj


def public_labware(obj):
    layer, metadata = obj.layer, obj.bench.labware_metadata
    for labware_id in layer.bench:
        yield metadata[labware_id] | {"device": None, "position": None}
    for device, name in obj.bench.devices.items():
        for position, item in obj.protocol.inspect(layer, name)["positions"].items():
            yield metadata[item["vial_id"]] | {"device": device, "position": position}


def _released_icpms_calibration(obj):
    # Completed sequences can update the instrument before their results reach the agent.
    # Use the newest sequence whose result was actually delivered, even after a late retry.
    for job in reversed(obj.calibration_jobs.values()):
        if (job.device != obj.device or job.action != "run_sequence" or not job.measurement
                or job.released_seq is None):
            continue
        for row in reversed(job.record["injections"]):
            if "calibration" in row:
                return project_fields(
                    {"calibration": row["calibration"]}, layer_module(ICPMS).RESULT_FIELDS[ICPMS],
                )["calibration"]
    return []


def public_state(obj):
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    state = {"state": view["state"], "positions": {pos: vial["vial_id"] for pos, vial in view["positions"].items()}}
    if obj.layer_device == PA800:
        state["capillary_filled_with"] = view["capillary_filled_with"]
    elif obj.layer_device == ICPMS and hasattr(obj, "calibration_jobs"):
        state["calibration"] = _released_icpms_calibration(obj)
    return state


def evaluator_state(obj):
    return {"truth": obj.layer.devices[obj.layer_device].truth(), "totals": obj.layer.totals()}


def settings_source(session, device):
    obj = session.station_object(device)
    module = layer_module(obj.layer_device)
    specs = module.public_settings(obj.layer.specs[obj.layer_device])
    for spec in specs.values():
        if spec["type"] not in SCALAR_TYPES:
            spec["type"] = "native"
    return specs


@cache
def metadata(asset):
    """Cache only static protocol information, without session or sample state."""
    module = layer_module(asset)
    cls = module.AnalyticalExtraStation if asset in EXTRA_ASSETS else module.AnalyticalStation
    layer = cls(assets=(asset,))
    return module.START[asset], layer.devices[asset].position_names(), layer.specs[asset]


def positions(asset, device, parameters):
    return metadata(asset)[1]


def arguments(asset, device, parameters, plate):
    row_spec = metadata(asset)[0][2]
    if row_spec is None:
        return {}
    fields = ", ".join(f"{name}{' (' + spec['unit'] + ')' if 'unit' in spec else ''}" for name, spec in row_spec.items())
    return {"rows": {"type": "native", "required": True,
                     "description": f"JSON array of sequence rows. Each row needs position. Row fields: {fields}."}}


def checked_setting(module, name, spec, value, positions=()):
    from labdojo.simulator.device_commands import ValidationError

    try:
        return module.check_setting(name, spec, value, positions)
    except (TypeError, OverflowError):
        # Certain native validators use dictionary membership and float conversion on nested JSON values.
        raise ValidationError(name, f"{name} contains an invalid field type or number.",
                              "use the field types and ranges in the device description") from None


def apply_settings(apply, session, device, values):
    obj = session.station_object(device)
    layer, asset = obj.layer, obj.layer_device
    specs = layer.specs[asset]
    module = layer_module(asset)
    for name, value in values.items():
        if specs[name]["type"] not in SCALAR_TYPES:
            checked_setting(module, name, specs[name], value, layer.devices[asset].position_names())
    apply(session, device, values)


def validate_rows(asset, view, values):
    from labdojo.simulator.analytical_station import MAX_ROWS
    from labdojo.simulator.device_commands import ValidationError

    def invalid(key, message):
        raise ValidationError(key, message, 'use a JSON array of rows such as [{"position": "1"}] with valid positions and fields')

    module = layer_module(asset)
    (_, _, row_spec), tray, specs = metadata(asset)
    if row_spec is None:
        return
    rows = values["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        invalid("rows", f"rows must be a list of 1 to {MAX_ROWS} sequence rows.")
    # In a batch, method-dependent checks must use the settings at execution, after any earlier set.
    seen = set()
    count = 0
    for index, row in enumerate(rows):
        key = f"rows[{index}]"
        if not isinstance(row, dict) or "position" not in row or row.keys() - row_spec.keys():
            invalid(key, f"{key} must be an object with position and only documented row fields.")
        position = row["position"]
        if position not in tray or (asset == PA800 and not position.startswith("SI:")) or (
                asset == SPE and not position.startswith("sample:")):
            invalid(f"{key}.position", f"{key}.position is not a sample position of {asset}.")
        if asset == SPE:
            if position in seen:
                invalid(f"{key}.position", f"{position} is listed twice.")
            seen.add(position)
        if not isinstance(row.get("sample_name", ""), str):
            invalid(f"{key}.sample_name", "sample_name must be a string.")
        injections = row.get("injections", 1)
        checked_setting(module, f"{key}.injections",
                        {"type": "integer", "minimum": 1, "maximum": 99, "unit": "1"}, injections)
        count += injections
        if "injection_volume" in row:
            checked_setting(module, f"{key}.injection_volume", specs["injection_volume"], row["injection_volume"])
        if row.get("sample_type", "sample") not in ("sample", "blank", "standard"):
            invalid(f"{key}.sample_type", "sample_type must be sample, blank or standard.")
        standard = row.get("standard")
        if (row.get("sample_type") == "standard") != (standard is not None) or (
                standard is not None and (not isinstance(standard, dict) or not standard)):
            invalid(f"{key}.standard", "Only standard rows need a non-empty standard object.")
        for field, unit, low, high in (("dilution_factor", "1", 1, 1e6), ("weight_mg", "mg", 0.001, 1500)):
            if field in row:
                checked_setting(module, f"{key}.{field}",
                                {"type": "number", "minimum": low, "maximum": high, "unit": unit}, row[field])
        for name, value in (standard or {}).items():
            checked_setting(module, f"{key}.standard.{name}", {"type": "number", "minimum": 0, "unit": "1"}, value)
        if "analysis" in row and row["analysis"] not in ("TC", "IC", "TOC", "NPOC"):
            invalid(f"{key}.analysis", "analysis must be TC, IC, TOC or NPOC.")
    if count > MAX_ROWS:
        invalid("rows", f"The sequence expands to {count} rows, above {MAX_ROWS}.")


def require_pa800_vials(view, values):
    from labdojo.simulator.device_commands import ValidationError

    _, tray, specs = metadata(PA800)
    spec = specs["time_program"]
    program = spec["default"]
    if "time_program" in view["settings"]:
        try:
            program = checked_setting(layer_module(PA800), "time_program", spec, view["settings"]["time_program"], tray)
        except ValidationError:
            # A projected set can still fail native validation at runtime.
            return
    required = {row["position"] for row in values["rows"]}
    required.update(step[end] for step in program for end in ("inlet", "outlet") if end in step)
    missing = ", ".join(sorted(required - view["state"]["positions"].keys()))
    if missing:
        raise StationFault("VialMissing", "The required vial is missing.",
                           f"load the required vials at {missing} on {view['device']}")


def project_pa800_load(view, values, checks):
    view["state"]["positions"].setdefault(values["position"], values["labware"])


def project_pa800_unload(view, values, checks):
    view["state"]["positions"].pop(values["position"], None)


def require_start(asset, view, values, checks):
    if asset == PA800:
        require_pa800_vials(view, values)
    elif asset == HEADSPACE:
        gc = next(record for record in view["devices"].values() if record["asset"] == GC)
        if gc["state"] in ("running", "faulted"):
            reject("DeviceBusy", "The connected GC is not idle.", f"wait for the GC or recover {gc['device']}")
        checks.append(GC_CHECK)
    elif asset == GC:
        headspace = next((record for record in view["devices"].values() if record["asset"] == HEADSPACE), None)
        if headspace and headspace["state"] == "running":
            reject("DeviceBusy", "The headspace sampler is using the GC.", "wait for the headspace sequence or cancel it")
        if headspace and headspace["state"] == "runtime_check":
            checks.append("Verify that the headspace sequence has released the GC.")
    checks.append(METHOD_CHECK.format(device=view["device"]))


def project_fields(record, paths):
    """Project nested records using the kernel's documented public result paths."""
    out = {}
    for key, value in record.items():
        if key not in paths:
            continue
        if isinstance(value, dict):
            out[key] = project_fields(value, {path[len(key) + 1:] for path in paths if path.startswith(f"{key}.")})
        elif isinstance(value, list) and any(isinstance(item, dict) for item in value):
            children = {path[len(key) + 3:] for path in paths if path.startswith(f"{key}[].")}
            out[key] = [project_fields(item, children) for item in value]
        else:
            out[key] = value
    return out


def result(asset, record, elapsed, *, legacy_spe=False):
    module = layer_module(asset)
    if asset == SPE:
        # steps[].volume_ul already reports the programmed volume per well and repeat.
        paths = module.SPE_JOB_FIELDS.keys() - SPE_HIDDEN_VOLUME_FIELDS
        if not legacy_spe:
            paths.difference_update(SPE_PRIVATE_RESULT_FIELDS)
        return project_fields({key: record[key] for key in ("steps", "collection") if key in record}, paths)
    paths = module.RESULT_FIELDS[asset]
    if asset == PA800:
        paths = paths.keys() - PA800_PRIVATE_STEP_FIELDS
    return {"injections": [project_fields(row, paths) for row in record["injections"]]}


def with_legacy_spe_result(station):
    action = replace(station.actions["run_method"], result=partial(result, SPE, legacy_spe=True))
    return replace(station, actions=station.actions | {"run_method": action})


def toc_job_record(record_job, obj, device, kernel_id):
    from labdojo.simulator.analytical_extra_devices import PARAMETERS, TOC_CHANNELS

    record = record_job(obj, device, kernel_id)
    if record.get("command") != "run_sequence":
        return record
    method = record["method"]
    cycle = {channel: PARAMETERS[f"toc.{kind}_cycle_s"]["value"]
             for channel, kind in (("TC", "tc"), ("IC", "ic"), ("NPOC", "tc"))}
    # The kernel plans the exact repeat count using the sample and detector noise.
    # Publish the method's upper bound while H9 still forecasts the true deadline from the layer.
    planned = record["started_s"]
    for row in record["parameters"]["rows"]:
        channels = TOC_CHANNELS[row.get("analysis", method["analysis"])]
        planned += (30.0 + (60.0 * method["sparge_time"] if "NPOC" in channels else 0.0)
                    + method["max_injections"] * sum(cycle[channel] for channel in channels))
    return record | {"expected_finish_s": planned}


def start_sequence(start, obj, device, values, settings):
    from labdojo.simulator.device_commands import DefinedExecutionError

    try:
        return start(obj, device, values, settings)
    except DefinedExecutionError as error:
        if error.payload().get("error_id") != "SampleLimit":
            raise
        # The kernel includes hidden elemental composition and exact mass in this refusal.
        raise StationFault("SampleLimit", "The capsule exceeds the instrument's sample limits.",
                           "use a prepared capsule within the instrument's mass and element limits") from None


def start_headspace_sequence(start, obj, device, values, settings):
    from labdojo.simulator.device_commands import ValidationError

    try:
        return start(obj, device, values, settings)
    except ValidationError as error:
        if error.fields.get("parameter") != "vial_size":
            raise
        # Report the capacity rule without the kernel's actual fill volume or vial identity.
        raise ValidationError("vial_size", "The selected vial size does not leave headspace for every sample in the sequence.",
                              "set vial_size to the vials' size") from None


def load_with_format(apply, session, device, values):
    obj = session.station_object(device)
    item = obj.bench.labware_metadata.get(values["labware"])
    if item is not None and item["id"] in obj.layer.bench and (
            (item["format"] == "tin_capsule") != (obj.layer_device == VARIO)):
        raise StationFault("WrongFormat", "This device cannot accept the selected labware format.",
                           "use a tin capsule for the elemental analyzer or a vial for the other devices")
    return apply(session, device, values)


def fault_table(asset):
    errors = {
        "DeviceBusy": ("The device or a coupled device is occupied.", "wait for the running job or cancel it"),
        "DeviceFaulted": ("The device is faulted.", "recover the device"),
        "VialMissing": ("The required vial is missing.", "check the bench and device positions"),
        "PositionOccupied": ("The position is occupied.", "unload it or select a free position"),
        "VialOverfilled": ("The vial exceeds the position capacity.", "use a vial filled within that capacity"),
        "WrongFormat": ("The labware does not fit the device.", "choose labware accepted by the device"),
    }
    if asset in ("agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity", "thermo_dionexintegrion", "agilent_1260sfc"):
        errors["PressureLimit"] = ("The method exceeds the pressure limit.", "adjust the method within the instrument limits")
    if asset == VARIO:
        errors["SampleLimit"] = ("The capsule exceeds the instrument's sample limits.", "use a capsule within those limits")
    if asset == SPE:
        errors.update(
            gas_supply_failed=("The gas supply failed during extraction.", "recover the device and check the gas supply"),
            NotEnoughSample=("There is too little sample for the method.", "check the sample wells and load volume"),
            NotEnoughSolvent=("There is too little solvent above dead volume.", "fill the indicated solvent bottle"),
        )
    else:
        errors["readout_failed"] = ("The device failed to acquire a reading.", "recover the device before starting another job")
    return {key: {"description": description, "fix": fix} for key, (description, fix) in errors.items()}


def register_asset(batch, asset):
    verb = {GC: "run_blank", SPE: "run_method"}.get(asset, "run_sequence")
    result_keys = ("steps", "collection") if asset == SPE else ("injections",)
    action = external_job(
        verb, {"run_blank": "Acquire a GC baseline without injection.",
               "run_method": "Process the listed wells with the solid-phase extraction method.",
               "run_sequence": "Run the method for each row in a sequence."}[verb],
        measurement=asset != SPE, cancellable=True, arguments=partial(arguments, asset),
        validate=partial(validate_rows, asset), require=partial(require_start, asset), result=partial(result, asset),
        preconditions=PRECONDITIONS[asset],
        returns={key: {"description": RESULT_KEYS[key]} for key in result_keys},
    )
    if asset == "agilent_1260sfc":
        action = replace(action, returns={
            "injections": {"description": (
                "Run labdojo result JOB for per-injection records. "
                "bpr_pressure_bar records the method's bpr_pressure setpoint in bar. "
                "max_pressure_bar is the simulated maximum pump pressure for the injection in bar."
            )},
        })
    if asset == VARIO:
        action = replace(action, start=partial(start_sequence, action.start))
    if asset == HEADSPACE:
        action = replace(action, start=partial(start_headspace_sequence, action.start))
    if asset == TOC:
        action = replace(action, description=action.description + " Planned time allows the maximum injections per channel.")
    station = batch_station(asset, batch, actions={verb: action}, catalog_entry=partial(catalog_entry, batch.name, asset),
                            public_state=public_state, evaluator_state=evaluator_state, faults=fault_table(asset),
                            labware=public_labware, settings_source=settings_source)
    station = replace(station, setup=partial(setup_labware, station.setup),
                      apply_settings=partial(apply_settings, station.apply_settings))
    if asset == TOC:
        station = replace(station, job_record=partial(toc_job_record, station.job_record))
    register(station)
    if asset == GC:
        # The 8890B model only accepts sample from the headspace transfer line.
        register(replace(station, layout_opt_in=True))
    else:
        enabled = with_labware_actions(station, partial(positions, asset))
        load = enabled.actions["load_labware"]
        actions = enabled.actions | {load.name: replace(load, apply=partial(load_with_format, load.apply))}
        if asset == PA800:
            actions[load.name] = replace(actions[load.name], project=project_pa800_load)
            unload = actions["unload_labware"]
            actions[unload.name] = replace(unload, project=project_pa800_unload)
        register(replace(enabled, actions=actions))


for stem, assets in (("analytical", BASE_ASSETS), ("analytical_extra", EXTRA_ASSETS)):
    batch = Batch(stem, ANALYTICAL, frozenset(assets), build_layer)
    for asset in assets:
        register_asset(batch, asset)
