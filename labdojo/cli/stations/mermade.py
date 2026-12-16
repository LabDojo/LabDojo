"""LGC Biosearch MerMade 192E CLI station: executable synthesis and handoff (DNA chain B2, design 2.3).

The device runs on its own SynthesisCell batch layer (``dna_synthesis.MerMadeStation``), not in the Workcell
kernel, so the batch protocol is PHYSCHEM and the kernel modules are imported lazily inside hooks. The kernel
workcell of the scenario is ``DnaChainWorkcell``, declared through ``workcell_factory`` (the whitelisted DNA
chain factory). The handoff material step calls ``dna_synthesis.cleave_deprotect_desalt`` with
``workcell.settle()`` first and ``batch_common._advance`` as the clock alignment (design 2.3). No trityl value
enters a receipt, a status or a manual.

Actions
    open_head_door / close_head_door   injection head access door interlock (manual pp. 69-70)
    load_plate --position left|right   place a column plate from the bench on a plate position
    set                                forward settings to the kernel station (H11)
    start_synthesis --plate --columns --lengths        external job on the batch layer
    cleave_deprotect_desalt --plate --columns --to-stock --volume-ul
                                       external job; the material move happens in the H1 settle hook
    read, cancel, recover              generic CLI actions

The catalogue entry is the preview entry of ``dna_chain_assets.toml`` with an executable manual and the public
fault table; the asset stays catalogued as a workstation, so the DNA core task workcells are untouched.
"""

from copy import deepcopy
from dataclasses import replace
from labdojo.simulator.device_commands import ValidationError, arg

from .batch_common import PHYSCHEM, Batch, batch_station, external_job
from .batch_physchem import public_labware
from .common import Station, StationAction, access_duration, reject


_ASSET = "mermade_192e"
_PLATE_POSITIONS = ("left", "right")
FAULTS = {
    "instrument_fault": {"description": "The instrument encountered a runtime fault during the job.",
                         "fix": "recover the device, inspect loaded labware and rerun"},
    "DeviceBusy": {"description": "This device is running a job.",
                   "fix": "wait for the job to end or cancel it first"},
    "DeviceFaulted": {"description": "The device reports a fault and refuses jobs until it is reset.",
                      "fix": "recover the device first"},
    "CarrierMissing": {"description": "A required container is not loaded at the named position.",
                       "fix": "load the required container at the position"},
    "PositionOccupied": {"description": "The position already holds a container.",
                         "fix": "unload the position or choose a free position"},
    "IncompatibleLabware": {"description": "The carrier format does not fit the requested position.",
                            "fix": "load labware of a supported format"},
    "InsufficientSample": {"description": "A loaded container holds too little sample or reagent for the method.",
                           "fix": "load a container with enough sample or reagent"},
    "CommandRejected": {"description": "The workcell or instrument refused the operation.",
                        "fix": "check the device state and preconditions"},
    "CancelNotSupported": {"description": "This job cannot be stopped before its end.",
                           "fix": "wait for the job to end"},
    "NoActiveJob": {"description": "The device has no running job.", "fix": "start a job first"},
}
DOOR_CHECK = ("Verify the column supports, the first bases and the reagent volumes at runtime; "
              "the device checks them when it starts.")


# ------------------------------------------------------------------------------------------- kernel modules

def _model():
    from labdojo.simulator import dna_synthesis

    return dna_synthesis


def _syn():
    from labdojo.simulator import synthesis_devices

    return synthesis_devices


def _handle(session, device):
    return session.station_object(device)


def _station(obj):
    return obj.layer.cell.stations[obj.layer_device]


def _workcell_factory():
    from labdojo.simulator.dna_chain_workcell import WORKCELL

    return WORKCELL


# ------------------------------------------------------------------------------------------- batch layer

def _build(session, members):
    """SynthesisCell with one MerMadeStation per layout device; hidden labware is made and preloaded here."""
    ds, syn = _model(), _syn()
    ordered = sorted(members)
    configs = {device: session.station_config(device) for device in ordered}
    faults = {}
    for device in ordered:
        raw = configs[device].get("faults") or {}
        if raw:
            faults[device] = {int(index): name for index, name in raw.items()}
    cell = syn.SynthesisCell(seed=configs[ordered[0]]["seed"], faults=faults)
    for device in ordered:
        ds.add_station(cell, device)
    layer = syn.SynthesisLayer(cell)
    for device in ordered:
        for item in configs[device].get("labware", ()):
            kwargs = {"volume_ul": float(item.get("volume_ul", 0.0)),
                      "label": item.get("label", item["id"]), "container_id": item["id"]}
            if "solvent" in item:
                kwargs["solvent"] = dict(item["solvent"])
            if "seal" in item:
                kwargs["seal"] = item["seal"]
            if item["format"] == ds.PLATE_FORMAT:
                container_id = ds.new_column_plate(cell, label=kwargs["label"], container_id=item["id"])
            else:
                container_id = cell.new_container(item["format"], item.get("components"), **kwargs)
            for column, spec in (item.get("columns") or {}).items():
                ds.fill_column(cell, container_id, column, support_mg=float(spec.get("support_mg", 0.2)),
                               support_type=spec.get("support_type", "Standard"))
            if item.get("device") is not None:
                PHYSCHEM.load(layer, item["device"], container_id, str(item["position"]))
    return layer


BATCH = Batch("dna_synthesis", PHYSCHEM, frozenset((_ASSET,)), _build)


# ------------------------------------------------------------------------------------------- settings

def _settings_specs():
    out = {}
    for name, spec in _model().MerMadeStation.SETTINGS.items():
        entry = {"type": "string" if spec.get("enum") else "number", "description": spec["description"],
                 "effect": "modelled"}
        for key in ("unit", "minimum", "maximum", "enum", "default"):
            if key in spec:
                entry[key] = deepcopy(spec[key])
        out[name] = entry
    return out


def _settings_source(session, device):
    return _settings_specs()


def _setup(session, device):
    from .batch_common import _setup as batch_setup

    handle = batch_setup(BATCH)(session, device)
    specs = _settings_specs()
    session.settings[device].update({name: deepcopy(spec["default"]) for name, spec in specs.items()
                                     if "default" in spec})
    return handle


# ------------------------------------------------------------------------------------------- public views

def _public_state(obj):
    if obj is None:
        return {"state": "preview"}
    station = _station(obj)
    raw = station.public_state()
    columns = {str(position): {str(column): status for column, status in sorted(values.items())}
               for position, values in sorted(raw.get("columns", {}).items())}
    return {"state": raw["state"], "head_door_open": bool(raw.get("head_door_open", False)),
            "plate_positions": {str(position): container_id for position, container_id in
                                sorted(station.tray.items(), key=lambda item: str(item[0]))},
            "columns": columns}


def _evaluator_state(obj):
    cell = obj.layer.cell
    return {"truth": cell.truth(), "station_hidden": _station(obj).hidden(), "layer_time_s": cell.time_s}


# ------------------------------------------------------------------------------------------- manual

def _manual(_catalog):
    cls = _model().MerMadeStation

    def describe_item(item):
        parts = [f"({item['type']}{', ' + item['unit'] if item.get('unit') else ''})"]
        if "minimum" in item or "maximum" in item:
            parts.append(f"range {item.get('minimum')} to {item.get('maximum')}")
        if "enum" in item:
            parts.append("one of " + ", ".join(map(str, item["enum"])))
        if "default" in item:
            parts.append(f"default {item['default']}")
        parts.append(f"- {item['description']}")
        return " ".join(parts)

    return {
        "purpose": cls.MANUAL["purpose"],
        "principle": cls.MANUAL["principle"],
        "operation": cls.MANUAL["operation"],
        "preconditions": list(cls.MANUAL["preconditions"]),
        "status": dict(cls.STATUS),
        "commands": {verb: {"description": command["description"],
                            "arguments": [describe_item(item) for item in command["arguments"].values()]}
                     for verb, command in cls.COMMANDS.items()},
        "settings": [describe_item(item) for item in cls.SETTINGS.values()],
        "returns": {f"result.{name}": description for name, description in cls.RESULTS.items()},
        "errors": {name: item["description"] for name, item in FAULTS.items()},
    }


def _catalog_entry():
    import tomllib

    from labdojo.paths import ROOT

    entry = deepcopy(tomllib.loads((ROOT / "dna_chain_assets.toml").read_text(encoding="utf-8"))
                     ["instruments"][_ASSET])
    entry["manual"] = _manual(None)
    entry["simulation"] = {"faults": sorted(FAULTS)}
    return entry


def _prepare(device, instance, faults):
    from .batch_physchem import prepare_station

    prepare_station(device, instance, faults)


# ------------------------------------------------------------------------------------------- argument parsing

def _columns_text(values):
    raw = values.get("columns", "")
    return [name.strip() for name in raw.split(",") if name.strip()] if isinstance(raw, str) else []


def _check_columns(values):
    ds = _model()
    names = _columns_text(values)
    if not names:
        raise ValidationError("columns", "columns must list column names", 'give e.g. "A1,B1"')
    if len(set(names)) != len(names):
        raise ValidationError("columns", "columns must be distinct", "remove the repeated column")
    unknown = [name for name in names if name not in ds.COLUMNS]
    if unknown:
        raise ValidationError("columns", f"{unknown[0]!r} is not a column of the plate",
                              f"use names from {ds.COLUMNS[0]} to {ds.COLUMNS[-1]}")
    return names


def _check_lengths(values, count):
    raw = values.get("lengths")
    if not isinstance(raw, str):
        raise ValidationError("lengths", "lengths must be a comma-separated list", 'give e.g. "43,20"')
    try:
        lengths = [int(piece.strip()) for piece in raw.split(",")]
    except ValueError:
        raise ValidationError("lengths", "lengths must be whole units", 'give e.g. "43,20"') from None
    if len(lengths) != count:
        raise ValidationError("lengths", f"{len(lengths)} lengths for {count} columns", "give one length per column")
    for length in lengths:
        if not 1 <= length <= 60:
            raise ValidationError("lengths", f"length {length} is outside 1 to 60 units", "use 1 to 60")
    return lengths


def _validate_synthesis(view, values):
    _check_lengths(values, len(_check_columns(values)))


def _validate_handoff(view, values):
    ds = _model()
    _check_columns(values)
    if values["to_stock"] not in ds.PRIMER_STOCKS:
        raise ValidationError("to_stock", f"{values['to_stock']!r} is not a primer stock name",
                              f"use one of {', '.join(sorted(ds.PRIMER_STOCKS))}")


# ------------------------------------------------------------------------------------------- arguments

def _plate_argument():
    return arg("string", "plate position of the run", enum=list(_PLATE_POSITIONS))


def _synthesis_arguments(device, parameters, plate):
    return {"plate": _plate_argument(),
            "columns": arg("string", "comma-separated column names of the plate, for example \"A1,B1\""),
            "lengths": arg("string", "comma-separated lengths of the columns in units, one per column, 1 to 60")}


def _handoff_arguments(device, parameters, plate):
    return {"plate": _plate_argument(),
            "columns": arg("string", "comma-separated column names to harvest, one primer length per stock"),
            "to_stock": arg("string", "name of the workcell reagent stock that receives the primer"),
            "volume_ul": arg("number", "volume of the stock solution", unit="µL", minimum=1.0, maximum=2000.0)}


def _load_arguments(device, parameters, plate):
    return {"labware": arg("string", "column plate ID from list --kind labware, with device and position unset"),
            "position": arg("string", "plate position of the column plate", enum=list(_PLATE_POSITIONS))}


# ------------------------------------------------------------------------------------------- interlock and apply

def _require_door_closed(view, values, checks):
    if view["state"].get("head_door_open"):
        reject("CommandRejected", "The injection head access door is open", "call close_head_door first")


def _require_start(view, values, checks):
    _require_door_closed(view, values, checks)
    if values["plate"] not in view["state"].get("columns", {}):
        reject("CommandRejected", f"No column plate is loaded at {values['plate']}",
               f"call load_plate --position {values['plate']} --labware <ID> first")
    checks.append(DOOR_CHECK)


def _require_handoff(view, values, checks):
    _require_door_closed(view, values, checks)
    loaded = view["state"].get("columns", {})
    if values["plate"] not in loaded:
        reject("CommandRejected", f"No column plate is loaded at {values['plate']}",
               f"call load_plate --position {values['plate']} --labware <ID> first")
    statuses = loaded[values["plate"]]
    for name in _columns_text(values):
        status = statuses.get(name)
        if status == "harvested":
            reject("CommandRejected", f"Column {name} has already been harvested",
                   "select synthesized columns that have yet to be harvested")
        if status != "synthesized":
            reject("CommandRejected", f"Column {name} has no finished synthesis",
                   "run start_synthesis to its end on every harvested column")
    if values["to_stock"] in view["inventory"]:
        reject("CommandRejected", f"Stock {values['to_stock']} already exists",
               "receive the handoff into a new stock name; a stock that was drawn from is never overwritten")
    checks.append("Verify the handoff amount and the stock at runtime.")


def _open_door(session, device, values):
    _station(_handle(session, device)).open_head_door()
    return {"head_door_open": True}


def _close_door(session, device, values):
    _station(_handle(session, device)).close_head_door()
    return {"head_door_open": False}


def _load_plate(session, device, values):
    from labdojo.cli.errors import StationFault

    handle = _handle(session, device)
    if values["labware"] not in handle.layer.cell.containers:
        raise StationFault("CarrierMissing", f"unknown labware {values['labware']!r}",
                           "use a labware ID from list --kind labware")
    PHYSCHEM.load(handle.layer, handle.layer_device, values["labware"], values["position"])
    return {"plate": values["labware"], "position": values["position"]}


def _project_open(view, values, checks):
    view["state"]["head_door_open"] = True


def _project_close(view, values, checks):
    view["state"]["head_door_open"] = False


def _project_load(view, values, checks):
    columns = dict(view["state"].get("columns", {}))
    columns[values["position"]] = {name: "loaded" for name in _model().COLUMNS}
    view["state"]["columns"] = columns
    checks.append("Verify the labware format at runtime; the device checks it when the plate is loaded.")


def _project_column_status(view, values, status):
    columns = dict(view["state"].get("columns", {}))
    statuses = dict(columns.get(values["plate"], {}))
    for name in _columns_text(values):
        statuses[name] = status
    columns[values["plate"]] = statuses
    view["state"]["columns"] = columns


def _project_synthesis(view, values, checks):
    _project_column_status(view, values, "synthesized")
    checks.append("Verify the run at runtime.")


def _project_handoff(view, values, checks):
    _project_column_status(view, values, "harvested")
    view["inventory"][values["to_stock"]] = {"volume_ul": values["volume_ul"]}
    checks.append("Verify the handoff and the stock at runtime.")


def _cost_load(values):
    return {"actions": 1, "moves": 1}


# ------------------------------------------------------------------------------------------- jobs and settle

def _result_synthesis(record, elapsed_s):
    raw = record.get("result") or {}
    out = {key: deepcopy(raw[key]) for key in ("columns", "reagents_used_ml") if key in raw}
    if "duration_s" in raw:
        out["duration_s"] = elapsed_s if elapsed_s is not None else raw["duration_s"]
    return out


_HANDOFF_RESULT_FIELDS = ("handoff_plate", "handoff_columns", "handoff_stock", "handoff_volume_ul",
                          "handoff_length_nt", "nominal_scale_pmol", "nominal_concentration_uM",
                          "handoff_completed")


def _result_handoff(record, elapsed_s):
    raw = record.get("result") or {}
    return {key: deepcopy(raw[key]) for key in _HANDOFF_RESULT_FIELDS if key in raw}


def _settle_handoff(session, device, job):
    """H1: after the handoff job ends, move the column wells into the Workcell stock (design 2.3 order)."""
    if job["status"] != "completed":
        return
    from .batch_common import _advance

    ds = _model()
    handle = _handle(session, device)
    values = job["values"]
    ds.cleave_deprotect_desalt(_station(handle), session.workcell, plate=values["plate"],
                               columns=_columns_text(values), to_stock=values["to_stock"],
                               volume_ul=values["volume_ul"], align=lambda time_s: _advance(handle, time_s))


# ------------------------------------------------------------------------------------------- returns

_SYNTHESIS_RETURNS = {
    "columns": {"description": "one entry per column of a synthesis run"},
    "columns[].column": {"description": "column name"},
    "columns[].length": {"description": "units of the method for that column"},
    "columns[].completed_cycles": {"description": "couplings finished"},
    "columns[].finished": {"description": "the column reached its length and the final step ran"},
    "reagents_used_ml": {"description": "volume drawn per reagent position (mL)"},
    "reagents_used_ml.monomer_N": {"unit": "mL", "description": "monomer solution"},
    "reagents_used_ml.activator": {"unit": "mL", "description": "activator solution"},
    "reagents_used_ml.oxidation": {"unit": "mL", "description": "oxidation solution"},
    "reagents_used_ml.cap_a": {"unit": "mL", "description": "capping A"},
    "reagents_used_ml.cap_b": {"unit": "mL", "description": "capping B"},
    "reagents_used_ml.detritylation": {"unit": "mL", "description": "detritylation solution"},
    "reagents_used_ml.wash": {"unit": "mL", "description": "wash solvent"},
    "duration_s": {"unit": "s", "description": "run time"},
}
_HANDOFF_RETURNS = {
    "handoff_plate": {"description": "plate position of the handoff"},
    "handoff_columns": {"description": "harvested columns of the handoff"},
    "handoff_stock": {"description": "stock name that received the primer"},
    "handoff_volume_ul": {"unit": "µL", "description": "stock volume"},
    "handoff_length_nt": {"unit": "nt", "description": "primer length of the handoff"},
    "nominal_scale_pmol": {"unit": "pmol", "description": "nominal column scale of the harvested columns"},
    "nominal_concentration_uM": {"unit": "µM", "description": "nominal primer concentration of the stock"},
    "handoff_completed": {"description": "the handoff job reached its end and the stock was created"},
}
_DOOR_RETURNS = {"head_door_open": {"description": "injection head access door state"}}
_LOAD_RETURNS = {"plate": {"description": "loaded column plate ID"},
                 "position": {"description": "plate position of the loaded plate"}}


# ------------------------------------------------------------------------------------------- station

_ACTIONS = {
    "open_head_door": StationAction(
        "open_head_door", "Open the injection head access door; the deck cannot move while it is open",
        synchronous=True, needs_plate=False, allow_faulted=True, duration=access_duration, apply=_open_door,
        project=_project_open, returns_state=("head_door_open",), returns=_DOOR_RETURNS,
        preconditions="device idle; the door interlock stops the deck while the door is open"),
    "close_head_door": StationAction(
        "close_head_door", "Close the injection head access door before a synthesis",
        synchronous=True, needs_plate=False, allow_faulted=True, duration=access_duration, apply=_close_door,
        project=_project_close, returns_state=("head_door_open",), returns=_DOOR_RETURNS,
        preconditions="none"),
    "load_plate": StationAction(
        "load_plate", "Place a column plate from the bench on a plate position of the device",
        synchronous=True, needs_plate=False, arguments=_load_arguments, apply=_load_plate, project=_project_load,
        costs=_cost_load, budget=("moves",), returns=_LOAD_RETURNS,
        preconditions="the labware is on the bench, the position is free and the device is not faulted"),
    "start_synthesis": external_job(
        "start_synthesis", "Run the synthesis method on the given columns of the loaded plate",
        cancellable=True, arguments=_synthesis_arguments, validate=_validate_synthesis, require=_require_start,
        result=_result_synthesis, project=_project_synthesis, budget=("actions",), returns=_SYNTHESIS_RETURNS,
        preconditions=("column plate at the chosen position, the head door closed, one length per column and "
                       "reagent bottles holding the volumes of the run")),
    "cleave_deprotect_desalt": external_job(
        "cleave_deprotect_desalt", "Cleave the product off the support, remove the base protecting groups and "
        "desalt the pooled columns into a Workcell reagent stock (one duration, hidden recovery)",
        cancellable=True, arguments=_handoff_arguments, validate=_validate_handoff, require=_require_handoff,
        result=_result_handoff, project=_project_handoff, settle=_settle_handoff, budget=("actions",),
        returns=_HANDOFF_RETURNS,
        preconditions=("a finished synthesis on every selected column that has yet to be harvested, "
                       "one primer length per stock, and a stock name that does not exist yet")),
}

STATION = replace(
    batch_station(_ASSET, BATCH, actions=_ACTIONS, settings_source=_settings_source, faults=FAULTS,
                  prepare=_prepare, setup=_setup, catalog_entry=_catalog_entry, manual=_manual,
                  workcell_factory=_workcell_factory, public_state=_public_state, labware=public_labware,
                  evaluator_state=_evaluator_state),
    layout_opt_in=True,
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
model = _model
syn = _syn
settings_specs = _settings_specs
public_state = _public_state
station = _station
