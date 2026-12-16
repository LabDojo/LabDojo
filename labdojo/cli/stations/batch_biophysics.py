"""CLI stations for the six instruments on one biophysics call layer."""

from collections import defaultdict
from dataclasses import replace
from functools import cache, partial

from labdojo.cli.errors import StationFault
from labdojo.cli.stations import register

from .batch_analytical import project_fields
from .batch_common import BIOPHYSICS, Batch, batch_station, catalog_entry, external_job, with_labware_actions
from .batch_physchem import LabwarePositions


SPR = "cytiva_biacoret200"
SPR_OFFICIAL_IMMOBILIZE_ROOTS = (
    "flow_cell", "aim_for_immobilized_level_ru", "immobilized_level_ru", "aim_reached", "pulses",
)
SPR_IMMOBILIZE_OFFICIAL_RETURNS = {
    "immobilized_level_ru": {"description": "Observed immobilization level reached.", "unit": "RU"},
    "aim_reached": {"description": "Whether the immobilized level reached within 2% of the aim."},
    "pulses": {"description": "Ligand contact pulses executed by the immobilization wizard."},
}
DSC = "ta_dsc2500"
DSC_AUTOSAMPLER_MODE = "official_ops_autosampler"
ITC = "malvern_peaqitc_automated"
DLS = "wyatt_dynapro_pr3"
UNCLE = "unchained_uncle"
MAURICE = "proteinsimple_maurice"
OFFICIAL_OPS_ASSETS = frozenset((SPR, DSC, ITC, DLS, UNCLE, MAURICE))
ACTIONS = {
    SPR: {
        "immobilize": ("A rack with ligand solution and an unused active flow cell.", ("flow_cell", "aim_for_immobilized_level_ru")),
        "run_kinetics": ("A rack with the listed analyte and optional regeneration solutions, and an immobilized active flow cell.",
                         ("flow_cell", "reference_flow_cell", "cycles", "kinetics")),
    },
    DSC: {"run_sequence": ("Separate loaded sample and reference pans for each row, with a procedure within the pan limits.",
                           ("runs", "scan_rate_analysis"))},
    ITC: {"run_experiments": ("Loaded cell and titrant wells with enough liquid for all rows, and an injection program that fits the syringe.",
                              ("experiments",))},
    DLS: {"read_plate": ("A compatible plate with liquid in all requested wells.", ("wells",))},
    UNCLE: {"run_experiment": ("Loaded Uni arrays with filled cuvettes. Thermal applications require an increasing temperature ramp.",
                               ("application", "samples"))},
    MAURICE: {"run_batch": ("A loaded plate with enough sample for the batch and an installed cartridge with capacity for all injections.",
                            ("assay", "injections"))},
}
SAMPLE_MISSING = ("The prepared sample is insufficient for this operation.", "load enough prepared sample for the whole operation")
PAN_LIMIT = ("The procedure exceeds the limits of the installed pans.", "use a procedure within the pan limits")
METHOD_CHECK = "Verify the method and required labware on {device}; the device checks them when it runs."
SCALAR_TYPES = frozenset(("string", "number", "integer", "boolean"))
DLS_INTERNAL_FIELDS = frozenset((
    "wells[].volume_ul", "wells[].temperature_c",
    "wells[].peaks[].percent_mass", "wells[].peaks[].percent_pd",
))
DLS_PEAK_RETURNS = {
    "wells[].peaks[].percent_mass": {
        "description": "Peak mass share estimated from reported radius and intensity with an equal-density, "
                       "equal-contrast Rayleigh sphere approximation. Null if the conversion is unavailable.",
        "unit": "%",
    },
    "wells[].peaks[].percent_pd": {
        "description": "Apparent relative width estimated from the measured cumulants for a single resolved peak. "
                       "Null for multiple peaks because their individual widths are not fitted.",
        "unit": "%",
    },
}


def prepared_labware(session, members):
    parameters = session.station_parameters()
    for device in members:
        for item in parameters[device].get("labware", ()):
            yield device, item


def _validate_dsc_cooling_accessory(device, layout, _workflow, _config):
    instance = layout["devices"][device]
    parameters = instance.get("parameters", {})
    field = "dsc_cooling_accessory"
    if field not in parameters:
        return
    path = f"devices.{device}.parameters.{field}"
    accessory = parameters[field]
    if accessory not in ("standalone_quench_cooler", "facs"):
        raise ValueError(f"{path} must be 'standalone_quench_cooler' or 'facs'")
    # Discovery DSC Getting Started Guide Rev. C, pp. 16, 38 and 39.
    if accessory == "standalone_quench_cooler" and instance.get("cli_mode", "").strip() == DSC_AUTOSAMPLER_MODE:
        raise ValueError(
            f"{path}='standalone_quench_cooler' is incompatible with devices.{device}.cli_mode="
            f"'{DSC_AUTOSAMPLER_MODE}'. The stand-alone Quench Cooler requires the manual silver lid "
            "and disables the Autosampler and AutoLid."
        )


def build_layer(session, members):
    from labdojo.simulator.biophysics_devices import DEVICES, BiophysicsStation

    modes_by_asset = defaultdict(set)
    for device, asset in members.items():
        modes_by_asset[asset].add(session.cli_mode(device))
    for asset, modes in modes_by_asset.items():
        if len(modes) > 1:
            raise ValueError(f"Conflicting CLI modes for biophysics asset {asset!r}: {sorted(modes, key=str)}")
    if len(members) != len(set(members.values())):
        raise ValueError("A biophysics layout supports at most one device per asset")
    configs = {device: session.station_config(device) for device in members}
    faults = {asset: {int(index): error for index, error in configs[device].get("faults", {}).items()}
              for device, asset in members.items()}
    seed = next(iter(configs.values()))["seed"]
    official_assets = frozenset(
        asset for device, asset in members.items()
        if session.cli_mode(device) == "official_ops"
        or (asset == DSC and session.cli_mode(device) == DSC_AUTOSAMPLER_MODE)
    )
    unsupported = sorted(official_assets - OFFICIAL_OPS_ASSETS)
    if unsupported:
        raise ValueError(
            f"cli_mode='official_ops' is not supported on biophysics assets: {', '.join(unsupported)}"
        )
    layer_kwargs = {"assets": sorted(members.values()), "seed": seed, "faults": faults}
    if official_assets:
        layer_kwargs["official_ops"] = official_assets
    layer = BiophysicsStation(**layer_kwargs)
    # Override only the requested instrument stream, before any carrier is attached.
    for device, asset in members.items():
        if "noise_seed" in configs[device]:
            device_kwargs = {"seed": configs[device]["noise_seed"], "faults": faults[asset]}
            if asset in official_assets:
                device_kwargs["official_ops"] = True
            layer.devices[asset] = DEVICES[asset](layer, **device_kwargs)
    layout_parameters = session.station_parameters()
    for device, asset in members.items():
        parameters = layout_parameters[device]
        if asset == DSC and session.cli_mode(device) == DSC_AUTOSAMPLER_MODE and "dsc_cell_pans" not in parameters:
            raise ValueError("DSC autosampler seating requires dsc_cell_pans layout declarations")
        if asset == DSC and "dsc_cell_pans" in parameters:
            declarations = parameters["dsc_cell_pans"]
            dsc = layer.devices[asset]
            dsc.configure_cell_pans(declarations, autosampler=session.cli_mode(device) == DSC_AUTOSAMPLER_MODE)
            pan_ids = {
                item["id"] for item in parameters.get("labware", ())
                if item["format"] == "tzero_hermetic_pan"
            }
            if declarations.keys() - pan_ids:
                raise ValueError("DSC dsc_cell_pans may only declare its registered pan IDs")
    for device, item in prepared_labware(session, members):
        labware = item["id"]
        config = configs[device]
        volumes = item.get("nominal_wells_ul", {}) | config.get("volumes_ul", {}).get(labware, {})
        components = config.get("components", {}).get(labware, {})
        layer.add_carrier(labware, item["format"], {
            well: (volume, components.get(well, {})) for well, volume in volumes.items()
        })
        if "position" in item:
            BIOPHYSICS.load(layer, members[device], labware, item["position"])
    return layer


def _legacy_biacore_v1(session):
    return (
        getattr(session, "task", None) == "official_ops_biacore_t200_spr_v1"
        and getattr(session, "task_version", 1) == 1
    )


def setup_labware(setup, session, device):
    obj = setup(session, device)
    if obj.layer_device == SPR:
        obj.legacy_biacore_v1 = _legacy_biacore_v1(session)
        obj.expose_biacore_immobilize = (
            session.cli_mode(device) == "official_ops" and not obj.legacy_biacore_v1
        )
    if not hasattr(obj.bench, "labware_metadata"):
        obj.bench.labware_metadata = {
            item["id"]: {key: item[key] for key in ("id", "format", "label", "nominal_volume_ul") if key in item}
            for _, item in prepared_labware(session, obj.bench.devices)
        }
    return obj


def public_labware(obj):
    reverse = {asset: device for device, asset in obj.bench.devices.items()}
    for labware, (asset, position) in obj.layer.location.items():
        yield obj.bench.labware_metadata[labware] | {"device": reverse.get(asset), "position": position}


def public_state(obj):
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    formats = {key: item["format"] for key, item in obj.bench.labware_metadata.items()}
    state = {"state": view["state"], "positions": LabwarePositions(view["positions"], formats)}
    if obj.layer_device == SPR:
        if getattr(obj, "expose_biacore_immobilize", False):
            flow_cells = {
                fc: {
                    "ligand_loaded": cell["immobilized_level_ru"] > 0,
                    "immobilized_level_ru": cell["immobilized_level_ru"],
                }
                for fc, cell in view["flow_cells"].items()
            }
        else:
            flow_cells = {
                fc: {"ligand_loaded": cell["immobilized_level_ru"] > 0}
                for fc, cell in view["flow_cells"].items()
            }
        state.update(chip=view["chip"], flow_cells=flow_cells)
    if obj.layer_device == MAURICE and "cartridge" in view["positions"]:
        cartridge = view["positions"]["cartridge"]
        state["cartridge_injections"] = obj.layer.carriers[cartridge].injections
    return state


def evaluator_state(obj):
    return {"truth": obj.layer.devices[obj.layer_device].truth(), "totals": obj.layer.totals()}


@cache
def manual(asset):
    from labdojo.simulator.biophysics_devices import manual as layer_manual

    return layer_manual(asset)


def positions(asset, device, parameters):
    tray = manual(asset)["positions"]
    if asset == DSC and "dsc_cell_pans" in parameters:
        from labdojo.simulator.biophysics.instruments_calorimetry import DSC_CELL_POSITIONS

        return tray | DSC_CELL_POSITIONS
    return tray


def arguments(asset, verb, device, parameters, plate):
    specs = manual(asset)["commands"][verb]["arguments"]
    return {name: spec | {"type": "native", "description": f"{spec['description']}. Supply a JSON array ("
                         f"{spec['min_items']} to {spec['max_items']} items)."}
            if spec["type"] == "array" else spec for name, spec in specs.items()}


def checked_setting(name, spec, value):
    from labdojo.simulator.biophysics_devices import check_setting
    from labdojo.simulator.device_commands import ValidationError

    try:
        return check_setting(name, spec | {"unit": spec.get("unit", "1")}, value)
    except (OverflowError, TypeError):
        raise ValidationError(name, f"{name} contains an invalid value.",
                              "use the types and ranges in the device description") from None


def validate_argument(name, spec, value):
    from labdojo.simulator.device_commands import ValidationError

    if spec["type"] == "string":
        if not isinstance(value, str) or not value or len(value) > 64:
            raise ValidationError(name, f"{name} must be a non-empty string", "give a short text")
    elif spec["type"] in ("number", "integer"):
        checked_setting(name, spec, value)
    else:
        low, high = spec["min_items"], spec["max_items"]
        if not isinstance(value, list) or not low <= len(value) <= high:
            raise ValidationError(name, f"{name} must be a list of {low} to {high} items", "see the device description")
        fields = spec["items"]
        for index, item in enumerate(value):
            path = f"{name}[{index}]"
            if fields == "string":
                validate_argument(path, {"type": "string"}, item)
                continue
            if not isinstance(item, dict) or item.keys() - fields.keys() or any(
                    field not in item for field, rule in fields.items() if rule["required"]):
                raise ValidationError(path, f"{path} must be an object with the documented fields",
                                      f"use the required fields from {', '.join(fields)}")
            for field, field_value in item.items():
                validate_argument(f"{path}.{field}", fields[field], field_value)
        if fields == "string" and len(set(value)) != len(value):
            raise ValidationError(name, f"{name} lists an entry twice", "list each entry once")


def validate(asset, verb, view, values):
    from labdojo.simulator.device_commands import ValidationError

    metadata = manual(asset)
    specs = metadata["commands"][verb]["arguments"]
    for name, value in values.items():
        validate_argument(name, specs[name], value)
    if asset == DSC and any(row["position"] == row["reference_position"] for row in values["rows"]):
        raise ValidationError("rows", "Sample and reference positions must be different.", "use two separate pans")

    validate_method(asset, verb, view["settings"])
    for ref, field, default_position, qualified in sample_addresses(asset, verb, values):
        validate_address(metadata["positions"], view["state"]["positions"], ref, field, default_position, qualified)


def validate_method(asset, verb, settings):
    from labdojo.simulator.biophysics_devices import PARAMETERS
    from labdojo.simulator.device_commands import ValidationError

    method = {name: spec["default"] for name, spec in manual(asset)["settings"].items()} | settings
    if verb == "run_kinetics":
        injected = method["contact_time"] * method["flow_rate"] / 60
        if not 2.0 <= injected <= 350.0:
            raise ValidationError("contact_time", "The method's injection volume must be between 2 and 350 µL.",
                                  "adjust the contact time or the flow rate")
    if asset == ITC:
        volume = method["first_injection_volume"] + (method["number_of_injections"] - 1) * method["injection_volume"]
        limit = PARAMETERS["itc.syringe_volume_ul"]["value"]
        if volume > limit + 1e-9:
            raise ValidationError("number_of_injections", "The injection program exceeds the syringe capacity.",
                                  "lower the injection volume or number of injections")
    if (asset == UNCLE and method["application"] != "Sizing & polydispersity"
            and method["end_temperature"] <= method["start_temperature"]):
        raise ValidationError("end_temperature", "end_temperature must be above start_temperature", "raise end_temperature")


def sample_addresses(asset, verb, values):
    if verb == "immobilize":
        yield values["position"], "position", "rack", True
    elif verb == "run_kinetics":
        for cycle in values["cycles"]:
            yield cycle["position"], "cycles", "rack", True
        if "regeneration_position" in values:
            yield values["regeneration_position"], "regeneration_position", "rack", True
    elif asset == ITC:
        for row in values["rows"]:
            for field in ("cell_position", "syringe_position"):
                yield row[field], field, None, True
    elif asset == UNCLE:
        for ref in values["samples"]:
            yield ref, "samples", None, True
    elif asset == DLS:
        for well in values["wells"]:
            yield well, "wells", "plate", False
    elif asset == MAURICE:
        for row in values["rows"]:
            yield row["well"], "rows", "plate", False


def validate_address(positions, loaded, ref, field, default_position, qualified):
    from labdojo.simulator.biophysics_devices import FORMATS
    from labdojo.simulator.device_commands import ValidationError

    position, _, well = ref.rpartition(":") if qualified else ("", "", ref)
    position = position or default_position
    if position not in positions:
        raise ValidationError(field, f"Well reference {ref!r} names no device position.",
                              f"use a position from {', '.join(positions)}")
    carrier = loaded.get(position)
    if carrier is not None and well not in FORMATS[loaded.formats[carrier]][0]:
        raise ValidationError(field, f"Well {well!r} is outside the loaded carrier format.",
                              "name a well of the loaded carrier")


def project_labware(asset, loading, view, values):
    position = values["position"]
    state = view["state"]
    loaded = state["positions"]
    if asset == DSC and "cell" in state:
        from labdojo.simulator.biophysics.instruments_calorimetry import DSC_CELL_POSITIONS, dsc_cell_view

        cell = state["cell"]
        seated = {"sample_cell": cell["sample_pan_id"], "reference_cell": cell["reference_pan_id"]}
        if loading and values["labware"] in (*loaded.values(), *seated.values()):
            return
        if position in DSC_CELL_POSITIONS:
            if not loading:
                seated[position] = None
                if "autosampler_origins" in state:
                    state["autosampler_origins"][position] = None
            elif seated[position] is None and loaded.formats.get(values["labware"]) in DSC_CELL_POSITIONS[position]:
                seated[position] = values["labware"]
            state["cell"] = dsc_cell_view(seated["sample_cell"], seated["reference_cell"],
                                          view["parameters"]["dsc_cell_pans"])
            return
    if loading:
        carrier = values["labware"]
        if loaded.formats.get(carrier) in manual(asset)["positions"][position]:
            loaded.setdefault(position, carrier)
    else:
        loaded.pop(position, None)


def settings_source(session, device):
    from labdojo.simulator.biophysics_devices import public_settings

    obj = session.station_object(device)
    specs = public_settings(obj.layer.specs[obj.layer_device])
    for spec in specs.values():
        if spec["type"] not in SCALAR_TYPES:
            spec["type"] = "native"
            spec["description"] += (f". Supply a JSON array of up to {spec['max_segments']} segments. "
                                    f"Time range {spec['time'][:2]} min. Ramp rate range {spec['rate'][:2]} °C/min.")
    return specs


def apply_settings(apply, session, device, values):
    obj = session.station_object(device)
    specs = obj.layer.specs[obj.layer_device]
    for name, value in values.items():
        checked_setting(name, specs[name], value)
    apply(session, device, values)


def require_start(view, values, checks):
    checks.append(METHOD_CHECK.format(device=view["device"]))


def wells_needed(asset, values, method, parameters):
    def parameter(name):
        return parameters[name]["value"]

    if asset == SPR:
        flow = method["flow_rate"] / 60
        extra = parameter("spr.extra_sample_ul")
        for cycle in values["cycles"]:
            yield cycle["position"], "rack", method["contact_time"] * flow + extra, 0.0
        if "regeneration_position" in values:
            yield (values["regeneration_position"], "rack",
                   len(values["cycles"]) * (method["regeneration_contact_time"] * flow + extra), 0.0)
    elif asset == ITC:
        for row in values["rows"]:
            yield row["cell_position"], None, parameter("itc.cell_load_ul"), 0.0
            yield row["syringe_position"], None, parameter("itc.syringe_load_ul"), 0.0
    elif asset == MAURICE:
        for row in values["rows"]:
            yield (row["well"], "plate", row.get("injections", 1) * parameter("maurice.load_ul"),
                   parameter("maurice.min_well_ul"))


def check_inventory(obj, verb, values):
    from labdojo.simulator.biophysics_devices import PARAMETERS, DeviceFault

    asset = obj.layer_device
    instrument = obj.layer.devices[asset]
    if verb == "immobilize":
        try:
            carrier, well = instrument.well_ref(values["position"], "rack")
        except DeviceFault:
            # Let the normal start path report an unloaded rack with its existing receipt.
            return
        if well not in instrument.view(carrier):
            raise StationFault("SampleMissing", *SAMPLE_MISSING)
        return
    if asset == DSC:
        for row in values["rows"]:
            sample = instrument.carrier_at(row["position"])
            instrument.carrier_at(row["reference_position"])
            well = sample.wells.get("A1")
            if well is None or well.volume_ul <= 0:
                raise StationFault("SampleMissing", *SAMPLE_MISSING)
        return
    if asset == MAURICE and "cartridge" not in instrument.inspect()["positions"]:
        raise StationFault("CartridgeMissing", "No cartridge is installed.", "load a compatible cartridge")
    method = obj.layer.method(asset)
    if asset == UNCLE and method["application"] != "Sizing & polydispersity":
        for ref in values["samples"]:
            carrier, well = instrument.well_ref(ref)
            state = instrument.view(carrier).get(well)
            if state is None or state.volume_ul <= 0:
                raise StationFault("SampleMissing", *SAMPLE_MISSING)
        return
    planned = defaultdict(float)
    for ref, position, volume, minimum in wells_needed(asset, values, method, PARAMETERS):
        carrier, well = instrument.well_ref(ref, position)
        state = instrument.view(carrier).get(well)
        used = planned[carrier.id, well]
        if state is None or state.volume_ul - used + 1e-9 < max(volume, minimum):
            raise StationFault("SampleMissing", *SAMPLE_MISSING)
        planned[carrier.id, well] += volume


def start(launch, verb, obj, device, values, settings):
    from labdojo.simulator.biophysics_devices import DeviceFault
    from labdojo.simulator.device_commands import DefinedExecutionError

    try:
        if verb in ("immobilize", "run_kinetics", "run_sequence", "run_experiments", "run_experiment", "run_batch"):
            check_inventory(obj, verb, values)
        return launch(obj, device, values, settings)
    except DeviceFault as exc:
        # Public carrier lookup raises the device exception before the layer wraps it.
        if exc.error_id == "CarrierMissing":
            raise StationFault("CarrierMissing", "A required carrier is missing.", "load the required labware") from None
        raise
    except DefinedExecutionError as exc:
        error = exc.payload()["error_id"]
        if error == "SampleMissing":
            raise StationFault(error, *SAMPLE_MISSING) from None
        if error == "NoLigand":
            raise StationFault(error, "The active flow cell has no immobilized ligand.", "run immobilize for this flow cell") from None
        if error == "PanLimit":
            raise StationFault(error, *PAN_LIMIT) from None
        raise


def _add_dls_peak_statistics(result):
    for well in result.get("wells", ()):
        peaks = well.get("peaks", ())
        if not peaks:
            continue
        if all((peak.get("radius_nm") or 0.0) > 0.0 and peak.get("percent_intensity") is not None for peak in peaks):
            weights = [peak["percent_intensity"] / peak["radius_nm"] ** 3 for peak in peaks]
        else:
            weights = [0.0] * len(peaks)
        total = sum(weights)
        width = well.get("percent_pd") if len(peaks) == 1 else None
        for peak, weight in zip(peaks, weights):
            peak["percent_mass"] = round(100.0 * weight / total, 5) if total > 0.0 else None
            peak["percent_pd"] = width


def public_result(asset, roots, record, elapsed):
    from labdojo.simulator.biophysics_devices import RESULT_FIELDS

    if asset == SPR and record.get("command") == "immobilize" and record.get("_expose_biacore_immobilize"):
        roots = SPR_OFFICIAL_IMMOBILIZE_ROOTS
    paths = {key for key in RESULT_FIELDS[asset] if key.split(".")[0].removesuffix("[]") in roots}
    if asset == DLS:
        paths -= DLS_INTERNAL_FIELDS
    if asset == UNCLE and record.get("application") == "Sizing & polydispersity":
        paths.discard("samples[].sizing[].temperature_c")
    result = project_fields(record, paths)
    if asset == DLS:
        # The kernel's ideal population widths and mass splits are not CLI measurements.
        _add_dls_peak_statistics(result)
    return result


def planned_immobilization(record_job, obj, device, kernel_id):
    record = record_job(obj, device, kernel_id)
    if record["command"] == "immobilize":
        # The scheduled slot count depends on hidden concentration and volume. Publish the four-slot upper bound.
        record["expected_finish_s"] = record["started_s"] + 840.0 + 4 * (record["method"]["immobilization_contact_time"] + 60.0)
        if getattr(obj, "expose_biacore_immobilize", False):
            record["_expose_biacore_immobilize"] = True
    return record


def apply_labware(asset, apply, session, device, values):
    from labdojo.simulator.device_commands import DefinedExecutionError

    try:
        return apply(session, device, values)
    except DefinedExecutionError as exc:
        if exc.payload()["error_id"] != "DeviceBusy":
            raise
        info = FAULTS[asset]["DeviceBusy"]
        raise StationFault("DeviceBusy", info["description"], info["fix"]) from None


def register_asset(batch, asset):
    def action(verb, precondition, roots):
        # Keep registration free of layer imports; the hooks supply the detailed schema.
        descriptions = {
            "immobilize": (
                "Immobilization is scheduled in contact pulses. The scheduled pulse slots determine the run time, "
                "up to the published planned time. The run time depends on the ligand concentration and the available volume."
            ),
            "run_kinetics": "Acquire SPR sensorgrams and fit the binding kinetics.",
            "run_sequence": (
                "Acquire differential heat flow over a thermal procedure. The simulation uses the heat capacity "
                "difference between the sample and reference pans for a simplified analysis without the vendor software's full fit. "
                "Current simulator limitation: requires a separate filled reference pan; empty sealed reference pans are not modeled."
            ),
            "run_experiments": "Acquire titration heat and fit the binding isotherm.",
            "read_plate": "Acquire DLS size and polydispersity from the selected wells.",
            "run_experiment": "Acquire thermal stability or DLS data from the selected cuvettes.",
            "run_batch": "Acquire iCIEF or CE-SDS electropherograms using the installed cartridge.",
        }
        returns = {key: {"description": key.replace("_", " ").capitalize() + "."} for key in roots}
        if asset == DLS:
            returns.update(DLS_PEAK_RETURNS)
        spec = external_job(
            verb, descriptions[verb], measurement=verb != "immobilize", cancellable=True,
            arguments=partial(arguments, asset, verb), validate=partial(validate, asset, verb),
            require=require_start, result=partial(public_result, asset, roots),
            preconditions=f"Device idle and recovered. {precondition}",
            returns=returns,
        )
        return replace(spec, start=partial(start, spec.start, verb))

    station = batch_station(
        asset, batch, actions={verb: action(verb, *fields) for verb, fields in ACTIONS[asset].items()},
        catalog_entry=partial(catalog_entry, "biophysics", asset), public_state=public_state,
        evaluator_state=evaluator_state, labware=public_labware, settings_source=settings_source,
        faults=FAULTS[asset],
    )
    station = replace(station, setup=partial(setup_labware, station.setup),
                      apply_settings=partial(apply_settings, station.apply_settings))
    if asset == SPR:
        station = replace(station, job_record=partial(planned_immobilization, station.job_record))
    if asset == DSC:
        station = replace(station, configure=_validate_dsc_cooling_accessory)
    register(station)
    enabled = with_labware_actions(station, partial(positions, asset), allow_running=True)
    actions = dict(enabled.actions)
    for verb, text in {
        "load_labware": "Labware on the bench, compatible vacant position, device recovered, and position unused by the active job.",
        "unload_labware": "An occupied position unused by the active job. Unloading is allowed while faulted.",
    }.items():
        action_spec = actions[verb]
        actions[verb] = replace(action_spec, preconditions=text,
                                preflight_project=partial(project_labware, asset, verb == "load_labware"),
                                apply=partial(apply_labware, asset, action_spec.apply))
    register(replace(enabled, actions=actions))


# Fault definitions are static CLI metadata. They are available before a session starts.
FAULTS = {
    asset: {
        "DeviceBusy": {"description": "The instrument is running a job.", "fix": "wait for the job or cancel it"},
        "DeviceFaulted": {"description": "The instrument is faulted.", "fix": "recover the device"},
        "CarrierMissing": {"description": "The required carrier is missing.", "fix": "check the bench and device positions"},
        "PositionOccupied": {"description": "The position already holds a carrier.", "fix": "unload it or select a free position"},
        "WrongFormat": {"description": "The position does not accept this carrier format.", "fix": "load an accepted carrier"},
        "SampleMissing": {"description": SAMPLE_MISSING[0], "fix": SAMPLE_MISSING[1]},
        "readout_failed": {"description": "The detector readout failed; the job returned no curve.",
                           "fix": "call recover on the instrument; check what the sample lost before measuring again"},
    } for asset in ACTIONS
}
for asset, entries in {
    SPR: {
        "NoLigand": ("The active flow cell has no immobilized ligand.", "run immobilize for this flow cell"),
        "CommandRejected": ("The active flow cell already holds a ligand.", "choose an unused flow cell"),
    },
    DSC: {"PanLimit": PAN_LIMIT},
    MAURICE: {
        "CartridgeMissing": ("No cartridge is installed.", "load a compatible cartridge"),
        "CartridgeExhausted": ("The cartridge would exceed its maximum injection count.", "replace it or shorten the batch"),
    },
}.items():
    FAULTS[asset].update({key: {"description": description, "fix": fix} for key, (description, fix) in entries.items()})


BATCH = Batch("biophysics", BIOPHYSICS, frozenset(ACTIONS), build_layer)
for asset in ACTIONS:
    register_asset(BATCH, asset)
