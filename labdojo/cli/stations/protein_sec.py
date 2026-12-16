"""Size-exclusion chromatography with explicit vial and fraction-plate handoffs."""

from dataclasses import dataclass, replace
from math import ceil, isclose

from . import register
from .batch_common import labware_actions
from .common import (
    Station, StationAction, access_actions, access_duration, reject, require_access, require_access_change, require_seal,
)

_ASSET = "protein_sec"
_RUN = "run_sec"
_DOCK = "bench.fractions"
_POSITION = "fractions"
_PLATE_ID = "fraction-plate"
_CAPACITY_UL = 2000.0
_RUNTIME_CHECK = "Verify actual sample suitability at runtime."
_PRECONDITIONS = (
    "Sample vial seated and unsealed, device idle, tray closed, cassette retracted, and a fresh fraction plate "
    "in the collector. The vial must hold the nominal injection volume. The job cannot be cancelled."
)
_TRACE_FIELDS = ("elution_volume_ml", "time_s", "uv280_mau", "above_linear_range", "saturated")
_FRACTION_FIELDS = ("well", "start_ml", "end_ml", "volume_ul")


@dataclass
class SecondaryCarrier:
    """A fixture handed between its bench dock and an instrument position."""

    instrument: object
    carrier: object
    position: str
    label: str
    id_field: str

    def labware(self):
        device = self.instrument.inspect()
        seated = device[self.id_field] is not None
        return [{"id": self.carrier.id, "format": self.carrier.format, "label": self.label,
                 "device": device["device_id"] if seated else None, "position": self.position if seated else None}]


@dataclass
class FractionCollector(SecondaryCarrier):
    used: tuple = ()


def configure_samples(device, layout, workflow, config):
    asset = layout["devices"][device]["asset"]
    if sum(instance["asset"] == asset for instance in layout["devices"].values()) > 1:
        raise ValueError(f"The single-carrier layout supports at most one {asset} instance")
    for well, components in config.get("components_by_well", {}).items():
        workflow["initial_wells"][well]["components"] = components


def apply_actual_volumes(session, device):
    """Preserve the public preparation volumes recorded by Workcell."""
    plate = session.workcell.plate
    for well, volume in session.station_config(device).get("actual_volume_ul", {}).items():
        if type(volume) not in (int, float) or not 0 <= volume <= plate.well_capacity_ul:
            raise ValueError("Invalid actual sample volume in scenario")
        plate.wells[well] = replace(plate.wells[well], volume_ul=volume)


def apply_device_action(command):
    def apply(session, device, values):
        obj = session.device_object(device)
        obj.advance_to(session.workcell.time_s)
        getattr(obj, command)()
    return apply


def tray_actions():
    return access_actions("tray", apply_open=apply_device_action("open_tray"),
                          apply_close=apply_device_action("close_tray"))


def secondary_actions(position, labware_id, id_field, port_field, dock, load_method, unload_method,
                      preconditions, *, require_fixture=None, needs_plate=False):
    """Specialize H12's command specs and costs for a Workcell-owned instrument."""
    actions = labware_actions(lambda device, parameters: (position,))
    for name, action in actions.items():
        loading = name == "load_labware"

        def require(view, values, checks, loading=loading):
            require_access(view, "tray", True, f"call {view['device']} open_tray")
            if require_fixture is not None:
                require_fixture(view, values, checks)
            if loading and values["labware"] != labware_id:
                reject("CommandRejected", "The requested labware is unavailable", "use list --kind labware")
            seated = view["state"][id_field] is not None
            if loading == seated:
                message = "The labware position is occupied" if loading else "The labware position is empty"
                fix = "unload the current labware first" if loading else "load labware first"
                reject("CommandRejected", message, fix)

        def apply(session, device, values, loading=loading):
            obj = session.device_object(device)
            obj.advance_to(session.workcell.time_s)
            if loading:
                getattr(obj, load_method)(session.station_object(device).carrier)
            else:
                getattr(obj, unload_method)()
            return {"labware": labware_id, "position": position}

        def project(view, values, checks, loading=loading):
            state = view["state"]
            state[id_field] = labware_id if loading else None
            state[port_field] = f"{view['device']}.{position}" if loading else dock

        occupancy = "the position empty and the requested labware at its bench dock" if loading else "labware seated"
        actions[name] = replace(action, apply=apply, require=require, project=project, needs_plate=needs_plate,
                                allow_faulted=False, preconditions=f"{preconditions}, {occupancy}")
    return actions


def _setup(session, device):
    from labdojo.simulator.absorbance_reader import Plate

    apply_actual_volumes(session, device)
    carrier = Plate(_PLATE_ID, "deepwell_96", 32.0, _CAPACITY_UL, {}, {})
    return FractionCollector(session.device_object(device), carrier, _POSITION, "Fraction plate", "collector_id")


def _public_state(obj):
    state = obj.instrument.inspect()
    return {key: state[key] for key in ("collector_id", "cassette_extended")} | {
        "fraction_plate_port": f"{state['device_id']}.{_POSITION}" if state["collector_id"] is not None else _DOCK,
        "fraction_positions_used": list(obj.used),
    }


def _require_retracted(view, values, checks):
    require_access_change(view, "tray", False)
    _require_cassette_retracted(view["state"])


def _move_require(state, port, role, checks):
    # Only the sample port participates in explicit plate moves.
    _require_cassette_retracted(state)


def _require_cassette_retracted(state):
    if state["cassette_extended"]:
        reject("CommandRejected", "The fraction cassette is extended",
               f"call {state['device_id']} retract_cassette")


def _require_extended(view, values, checks):
    if not view["state"]["cassette_extended"]:
        reject("CommandRejected", "The fraction cassette must be extended",
               f"call {view['device']} extend_cassette")


def _cassette_action(name, extended):
    def require(view, values, checks):
        require_access(view, "tray", True, f"call {view['device']} open_tray")
        if view["state"]["cassette_extended"] is extended:
            word = "extended" if extended else "retracted"
            reject("CommandRejected", f"The fraction cassette is already {word}", "continue with the next operation")

    def project(view, values, checks):
        view["state"]["cassette_extended"] = extended

    return StationAction(
        name, f"{'Extend' if extended else 'Retract'} the fraction cassette", synchronous=True, needs_plate=False,
        require=require, apply=apply_device_action(name), duration=access_duration, project=project,
        returns_state=("cassette_extended",), returns={"cassette_extended": {"description": "cassette position"}},
        preconditions=f"Device idle, tray open, and cassette {'retracted' if extended else 'extended'}",
    )


def _arguments(device, parameters, plate):
    from labdojo.simulator.device_commands import START_COMMANDS

    specs = START_COMMANDS[_ASSET][_RUN].arguments
    spec = specs["fractionation"]
    size = spec["fields"]["fraction_volume"]["default"]
    start = spec["fields"]["start_volume"]["default"]
    detail = (" Supply a JSON object with optional mode (fixed_volume) and fraction_volume, start_volume and "
              f"end_volume in mL. Defaults are {size:g} mL per fraction, start at {start:g} mL, "
              "and end at the elution volume.")
    return specs | {"fractionation": spec | {"description": spec["description"] + detail}}


def _method(values):
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE, SEC_COLUMNS

    specs = _arguments(None, None, None)
    column = values.get("column", specs["column"]["default"])
    bed, flow, _, injection = SEC_COLUMNS[column]
    elution = values.get("elution_volume", bed)
    supplied = values.get("fractionation", {})
    fields = specs["fractionation"]["fields"]
    fractionation = {key: supplied.get(key, fields[key]["default"])
                     for key in ("mode", "fraction_volume", "start_volume")}
    fractionation["end_volume"] = supplied.get("end_volume", elution)
    return {
        "column": column, "flow_rate": values.get("flow_rate", flow), "elution_volume": elution,
        "sample_volume": values.get("sample_volume", min(PARAMETER_EVIDENCE["sec.injected_ul"]["value"], injection[1])),
        "fractionation": fractionation,
    }


def _fraction_count(plan):
    raw = (plan["end_volume"] - plan["start_volume"]) / plan["fraction_volume"]
    nearest = round(raw)
    return nearest if nearest >= 1 and isclose(raw, nearest) else ceil(raw)


def _validate(view, values):
    from labdojo.simulator.device_commands import ValidationError
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE, SEC, SEC_COLUMNS

    method = _method(values)
    bed, _, max_flow, injection = SEC_COLUMNS[method["column"]]
    plan = method["fractionation"]
    if method["flow_rate"] > max_flow:
        raise ValidationError("flow_rate", "Flow exceeds the selected column limit", "lower the flow rate")
    if method["sample_volume"] > injection[1]:
        raise ValidationError("sample_volume", "Injection exceeds the selected column limit", "lower the sample volume")
    if not method["sample_volume"] / 1000 <= method["elution_volume"] <= (
            bed * PARAMETER_EVIDENCE["sec.max_elution_cv"]["value"]):
        raise ValidationError("elution_volume", "Elution volume is outside the selected method limits",
                              "use at least the injection volume and at most the column elution limit")
    if plan["fraction_volume"] > _CAPACITY_UL / 1000:
        raise ValidationError("fractionation.fraction_volume", "Fraction volume exceeds the well capacity",
                              "lower the fraction volume")
    if not plan["start_volume"] < plan["end_volume"] <= method["elution_volume"]:
        raise ValidationError("fractionation.end_volume", "The collection window must be within the elution and increasing",
                              "adjust the start and end of collection")
    if _fraction_count(plan) > len(SEC.method_slots):
        raise ValidationError("fractionation", "The collection window needs more positions than the fraction plate holds",
                              "shorten the window or increase the fraction volume")


def _require(view, values, checks):
    require_access(view, "tray", False, f"call {view['device']} close_tray")
    _require_cassette_retracted(view["state"])
    require_seal(view, False, checks, "The sample vial must be unsealed", "use an unsealed vial")
    if view["state"]["collector_id"] is None:
        reject("CommandRejected", "A fraction plate must be loaded", "load a fresh fraction plate")
    if view["state"]["fraction_positions_used"]:
        reject("CommandRejected", "The fraction plate has already been used",
               "this scenario supplies only one fraction plate, so no further SEC run is available")
    if view["plate"]["well_volume_ul"].get("A1", 0) < _method(values)["sample_volume"]:
        reject("CommandRejected", "The vial has insufficient nominal sample", "reduce the injection or use a filled vial")
    checks.append(_RUNTIME_CHECK)


def _start(obj, values, settings):
    try:
        return obj.run_sec(**_method(values))
    except ValueError:
        reject("CommandRejected", "The SEC method could not start with the current sample",
               "check the sample vial before retrying")


def _duration(values):
    method = _method(values)
    return 60 * method["elution_volume"] / method["flow_rate"]


def _nominal_effect(volumes, values):
    from labdojo.simulator.protein_characterization import SEC

    method = _method(values)
    volumes["A1"] -= method["sample_volume"]
    return SEC.method_slots[:_fraction_count(method["fractionation"])]


def _settle(session, device, job):
    if job["status"] in ("completed", "failed"):
        with session.nominal_wells_at(device) as wells:
            session.station_object(device).used = _nominal_effect(wells, job["values"])


def _project(view, values, checks):
    view["state"]["fraction_positions_used"] = list(_nominal_effect(view["plate"]["well_volume_ul"], values))


def _result(record, elapsed_s):
    data = record.get("result") or {}
    public = {name: data[name] for name in _TRACE_FIELDS if name in data}
    if "fractions" in data:
        public["fractions"] = [{name: row[name] for name in _FRACTION_FIELDS} for row in data["fractions"]]
    return public


def _manual(catalog):
    return catalog[_ASSET]["manual"]


def _returns():
    # StationAction metadata is built without loading the device module or its data.
    return {
        "elution_volume_ml[]": {"unit": "mL", "description": "Elution volume at each UV reading"},
        "time_s[]": {"unit": "s", "description": "Time from injection at each UV reading"},
        "uv280_mau[]": {"unit": "mAU", "description": "Absorbance at 280 nm"},
        "above_linear_range[]": {"description": "Whether each reading exceeds the linear range"},
        "saturated[]": {"description": "Whether each reading reached the detector limit"},
        "fractions": {"description": "Fixed-volume collection windows"},
        "fractions[].well": {"description": "Collector position"},
        "fractions[].start_ml": {"unit": "mL", "description": "Start of collection"},
        "fractions[].end_ml": {"unit": "mL", "description": "End of collection"},
        "fractions[].volume_ul": {"unit": "µL", "description": "Volume delivered by the method window"},
    }


_actions = tray_actions()
_actions["close_tray"] = replace(_actions["close_tray"], require=_require_retracted,
                                 preconditions="No running job, tray open, and cassette retracted")
_actions.update(extend_cassette=_cassette_action("extend_cassette", True),
                retract_cassette=_cassette_action("retract_cassette", False))
_actions[_RUN] = StationAction(
    _RUN, "Separate a vial sample by size and record an absorbance trace while collecting fixed-volume fractions. "
    "This scenario supplies one fraction plate for a single run.",
    synchronous=False, kernel_action=_RUN, measurement=True, budget=("reads",), arguments=_arguments,
    validate=_validate, require=_require, start=_start, duration=_duration, settle=_settle, project=_project,
    result=_result, preconditions=_PRECONDITIONS, returns=_returns(),
)
STATION = Station(_ASSET, _actions, access="tray", explicit_only=True, settings=(), manual=_manual,
                  configure=configure_samples, setup=_setup, public_state=_public_state, move_require=_move_require)
register(replace(
    STATION, layout_opt_in=True, labware=SecondaryCarrier.labware,
    actions=_actions | secondary_actions(_POSITION, _PLATE_ID, "collector_id", "fraction_plate_port", _DOCK,
                                         "load_fractions", "unload_fractions", "Device idle, tray open, cassette extended",
                                         require_fixture=_require_extended),
))

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
setup = _setup
public_state = _public_state
