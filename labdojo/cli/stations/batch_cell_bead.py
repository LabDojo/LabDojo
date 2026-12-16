"""CLI stations for synthetic cell assays, nephelometry and inert magnetic beads."""

from dataclasses import replace
from functools import partial

from labdojo.cli import stations
from labdojo.cli.errors import StationFault

from .batch_common import PHYSCHEM, Batch, batch_station, catalog_entry, external_job, with_labware_actions
from .batch_physchem import (
    apply_settings, check_load_format, evaluator_state, prepare_station, public_labware, public_state, settings_source,
)


CEDEX_COUNTING_MODE = "poisson_v1"

METHODS = {
    "bd_facsariaiii": ("record_data", ("plate",), "Acquire scatter and fluorescence from a synthetic cell sample.",
                     "Load an open 96-well plate containing the selected synthetic samples."),
    "cedex_hires": ("start_multi_run", ("multi_sample_tray",), "Count synthetic cells in the selected cups.",
                    "Load the Multi Sample Tray with the selected sample cups filled."),
    "kingfisher_flex": ("start_run", ("sample", "wash", "elution"), "Process inert magnetic beads in the simulator.",
                        "Load open deep-well sample, wash and elution plates with the inert demonstration materials."),
    "nephelostar_plus": ("start_measurement", ("plate",), "Record forward scatter at each configured cycle.",
                         "Load an open 96- or 384-well plate containing the selected prepared wells."),
}

# Only instrument observations and operator-visible records are eligible for release.
# The actual amount withdrawn or represented by the images is evaluator data.
ROWS = {
    "bd_facsariaiii": {
        "threshold_events": "events above the scatter threshold",
        "processed_events": "events retained after electronic aborts",
        "electronic_abort_count": "events lost to electronic aborts",
        "event_rate_eps": "threshold events per second",
        "abort_rate_eps": "electronic aborts per second",
        "abort_fraction": "fraction of threshold events lost",
        "viable_fraction": "fraction of processed events in the viability gate",
        "marker_positive_fraction": "fraction of viable events in the marker gate",
        "event_bins": {
            "events": "events in this bin",
            "fsc_a": "forward scatter area",
            "ssc_a": "side scatter area",
            "b530_30_a": "raw marker fluorescence area",
            "yg582_15_a": "raw viability fluorescence area",
            "b530_30_compensated_a": "compensated marker fluorescence area",
            "yg582_15_compensated_a": "compensated viability fluorescence area",
        },
    },
    "cedex_hires": {
        "status": "cup measurement status",
        "total_cells_ml": "dilution-corrected total cells per mL",
        "viable_cells_ml": "dilution-corrected viable cells per mL",
        "viable_fraction": "fraction of unstained counted objects",
        "mean_diameter_um": "mean equivalent circular diameter in micrometres",
        "images": {"objects": {"count": "objects in the group", "area_px2": "projected area in square pixels",
                               "stain_od": "stain optical density"}},
    },
    "kingfisher_flex": {
        "eluate_plate": "ID of the plate holding the demonstration output",
        "status": "well completion status",
        "steps_completed": "ordered step names",
    },
    "nephelostar_plus": {
        "precipitation_onset_s": "first usable cycle over the blank threshold, or null",
        "trace": {"elapsed_s": "time from the start of measurement in seconds",
                  "scatter_rnu": "relative nephelometry units", "saturated": "detector clipping flag"},
    },
}

FAULTS = {
    "instrument_fault": {"description": "The device encountered an instrument fault.",
                         "fix": "recover the device and inspect the loaded labware before retrying"},
    "DeviceBusy": {"description": "The device has a running job.", "fix": "wait for the job to end"},
    "DeviceFaulted": {"description": "The device is faulted.", "fix": "recover the device first"},
    "CarrierMissing": {"description": "A required carrier is missing.", "fix": "check the carrier and position"},
    "PositionOccupied": {"description": "The position is occupied.", "fix": "unload the position first"},
    "CommandRejected": {"description": "The operation was refused.", "fix": "check the action preconditions"},
    "IncompatibleLabware": {"description": "The carrier format or closure does not fit.",
                            "fix": "load open labware of the supported format"},
    "InsufficientSample": {"description": "A selected well or cup does not have enough liquid.",
                           "fix": "load a prepared carrier with enough sample"},
    "RunSetupIncomplete": {"description": "The inert bead demonstration requires prepared carriers.",
                           "fix": "replace the demonstration carriers and check the selected wells"},
}


def _module():
    from labdojo.simulator import cell_bead_devices

    return cell_bead_devices


def _build(session, members):
    cb = _module()
    configs = {device: session.station_config(device) for device in sorted(members)}
    faults = {device: {int(index): code for index, code in config.get("faults", {}).items()}
              for device, config in configs.items()}
    cell = cb.CellBeadCell(seed=next(iter(configs.values()))["seed"], faults=faults)
    parameters = session.station_parameters()
    for device in configs:
        counting_profile = CEDEX_COUNTING_MODE if session.cli_mode(device) == CEDEX_COUNTING_MODE else None
        opts = {"optics_profile": parameters[device].get("optics_profile"), "counting_profile": counting_profile}
        if session.cli_mode(device) == "official_ops":
            opts["official_ops"] = True
        cell.add_station(members[device], device, **opts)
    layer = cb.StationLayer(cell)
    preloads = []
    for config in configs.values():
        for item in config.get("labware", ()):
            fmt = item["format"]
            wells = {}
            for name, well in item.get("wells", {}).items():
                components = well.get("components", {})
                if fmt == "kf_96_deep_well" and set(components) - {cb.BEADS, cb.COMPOUND}:
                    raise ValueError("Deep-well demonstration carriers accept only inert beads and synthetic tracer.")
                wells[name] = cb.Well(well["volume_ul"], 0.0, components=components)
            cell.add_plate(item["id"], fmt, wells, label=item.get("label", item["id"]))
            if "device" in item:
                preloads.append((item["device"], item["id"], item["position"]))
    for device, carrier, position in preloads:
        PHYSCHEM.load(layer, device, carrier, position)
    return layer


BATCH = Batch("cell_bead", PHYSCHEM, frozenset(METHODS), _build)


def _arguments(device, parameters, plate):
    return {"wells": {"type": "native", "required": True,
                      "description": "Ordered JSON array of objects with one well or cup ID each."}}


def _validate(asset, verb, view, values):
    from labdojo.simulator.device_commands import ValidationError
    from labdojo.simulator.physchem_devices import check

    cb = _module()
    cls = cb.STATIONS[asset]
    spec = cls.COMMANDS[verb]["arguments"]["wells"]
    try:
        wells = [item["well"] for item in check("wells", spec, values["wells"])]
    except KeyError as error:
        # The shared string checker tries to format a missing enum for a wrong-typed value.
        if error.args != ("enum",):
            raise
        raise ValidationError("wells", "The worklist contains an invalid field type.",
                              "give the well or cup ID as text") from None
    if len(set(wells)) != len(wells):
        raise ValidationError("wells", "Select distinct well or cup IDs for this device.",
                              "use positions from the supported carrier format")
    tray = view["state"]["tray"]
    carrier = tray.get(METHODS[asset][1][0])
    if carrier is None:
        allowed = {well for fmt in cls.FORMATS for well in cb.plate_positions(fmt)}
        if any(well not in allowed for well in wells):
            raise ValidationError("wells", "Select distinct well or cup IDs for this device.",
                                  "use positions from the supported carrier format")
        return
    allowed = cb.plate_positions(tray.formats[carrier])
    if any(well not in allowed for well in wells):
        raise ValidationError("wells", "the worklist must name distinct positions of the loaded carrier",
                              f"use well IDs from {allowed[0]} through {allowed[-1]}")


def _require(positions, view, values, checks):
    if any(position not in view["state"]["tray"] for position in positions):
        raise StationFault("CarrierMissing", "A required carrier is missing.",
                           "load the required carrier before starting the job")
    checks.append("Verify that the loaded carriers have prepared wells for the selected method.")


def _start(asset, start, obj, device, values, settings):
    from labdojo.simulator.device_commands import DefinedExecutionError

    cb = _module()
    station = obj.layer.cell.stations[obj.layer_device]
    if asset != "kingfisher_flex" and not getattr(station, "defer_sample_prechecks", False):
        (plate,), wells = station.plates(values)
        flow_plan = (station.plan("record_data", values, station.resolve_settings({}))
                     if asset == "bd_facsariaiii" else None)
        minimum_ul = cb.COUNT_FILL_RANGE[0] if asset == "cedex_hires" else 0.0
        for name in wells:
            well = plate.wells.get(name)
            liquid_ul = well.volume_ul - well.droplet_ul if well is not None else 0.0
            # Compare in the planner's time units to avoid rounding on the volume round-trip.
            if (liquid_ul <= 0 or liquid_ul < minimum_ul
                    or (flow_plan is not None and liquid_ul / flow_plan["flow"] < flow_plan["per_well"])):
                raise StationFault("InsufficientSample", "A selected well or cup does not have enough liquid.",
                                   "load a prepared carrier with enough sample")
    try:
        return start(obj, device, values, settings)
    except DefinedExecutionError as error:
        if error.payload().get("error_id") == "RunSetupIncomplete":
            info = FAULTS["RunSetupIncomplete"]
            raise StationFault("RunSetupIncomplete", info["description"], info["fix"]) from None
        raise


def _read(obj):
    state = public_state(obj)
    if obj.layer.cell.stations[obj.layer_device].KEY == "kingfisher_flex":
        state["last_completed_step"] = obj.protocol.inspect(obj.layer, obj.layer_device)["last_completed_step"]
    return state


def _paths(fields, prefix):
    definitions = {}
    for key, item in fields.items():
        path = f"{prefix}.{key}"
        if isinstance(item, dict):
            definitions[path] = {"description": f"{key.replace('_', ' ')} records"}
            definitions |= _paths(item, path + "[]")
        else:
            definitions[path] = {"description": item}
    return definitions


def _select(record, fields):
    return {key: [_select(item, spec) for item in record[key]] if isinstance(spec, dict) else record[key]
            for key, spec in fields.items()}


def _result(fields, record, elapsed_s):
    result = record.get("result")
    return {} if result is None else {"rows": [_select(row, fields) for row in result["rows"]]}


def _load(apply, session, device, values):
    obj = session.station_object(device)
    if values["labware"] not in obj.layer.cell.containers:
        raise StationFault("CarrierMissing", "The labware ID is unknown.", "use an ID from list --kind labware")
    return apply(session, device, values)


def _labware_check(asset, loading, require, view, values, checks):
    occupied = values["position"] in view["state"]["tray"]
    if loading and occupied:
        raise StationFault("PositionOccupied", "The position is occupied.", "unload the position first")
    if not loading and not occupied:
        raise StationFault("CarrierMissing", "The position is empty.", "choose a loaded position")
    if loading:
        accepted = _module().STATIONS[asset].PORTS[values["position"]]
        check_load_format(accepted, FAULTS["IncompatibleLabware"], view["state"]["tray"].formats.get(values["labware"]))
    require(view, values, checks)


def _project_labware(loading, view, values, checks):
    tray = view["state"]["tray"]
    if loading:
        tray[values["position"]] = values["labware"]
    else:
        del tray[values["position"]]


def _preflight_labware(asset, loading, view, values):
    tray = view["state"]["tray"]
    position = values["position"]
    if loading:
        carrier = values["labware"]
        if tray.formats.get(carrier) in _module().STATIONS[asset].PORTS[position]:
            tray.setdefault(position, carrier)
    else:
        tray.pop(position, None)


def _register(asset):
    verb, positions, description, preconditions = METHODS[asset]
    fields = {"well": "well or cup ID"} | ROWS[asset]
    action = external_job(
        verb, description, measurement=asset != "kingfisher_flex", arguments=_arguments,
        validate=partial(_validate, asset, verb), require=partial(_require, positions),
        result=partial(_result, fields), preconditions=preconditions + " The device must be idle and recovered.",
        returns={"rows": {"description": "One record per selected well or cup."}} | _paths(fields, "rows[]"),
    )
    action = replace(action, start=partial(_start, asset, action.start))
    station = batch_station(
        asset, BATCH, actions={verb: action}, catalog_entry=partial(catalog_entry, "cell_bead", asset),
        prepare=prepare_station, public_state=_read, evaluator_state=evaluator_state, labware=public_labware,
        faults=FAULTS, settings_source=partial(settings_source, _module, asset),
    )
    if station.apply_settings is not None:
        station = replace(station, apply_settings=partial(apply_settings, _module, asset, station.apply_settings))
    stations.register(station)
    enabled = with_labware_actions(station, lambda device, parameters: positions)
    actions = enabled.actions.copy()
    for name in ("load_labware", "unload_labware"):
        labware_action = actions[name]
        loading = name == "load_labware"
        actions[name] = replace(labware_action, require=partial(_labware_check, asset, loading, labware_action.require),
                                project=partial(_project_labware, loading),
                                preflight_project=partial(_preflight_labware, asset, loading),
                                apply=partial(_load, labware_action.apply) if loading else labware_action.apply)
    enabled = stations.register(replace(enabled, actions=actions))
    if asset == "cedex_hires":
        counting_fields = fields | {
            "status": ("fill warning if the cup is outside the fill tolerance, otherwise whether the observed "
                       "density before dilution correction is within the counting range"),
            "total_cells_ml": ("dilution-corrected total cells per mL, or null below the lower counting limit, "
                               "including in a nonempty cup"),
            "viable_cells_ml": ("dilution-corrected viable cells per mL, or null below the lower counting limit, "
                                "including in a nonempty cup"),
        }
        counting_action = replace(action, returns=action.returns | _paths(counting_fields, "rows[]"))
        stations.register(replace(enabled, actions=actions | {verb: counting_action}), mode=CEDEX_COUNTING_MODE)


for _asset in METHODS:
    _register(_asset)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
read_state = _read
