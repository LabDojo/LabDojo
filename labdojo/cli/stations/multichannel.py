"""Flex multichannel transfers for single-plate and multi-plate workcells."""

from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from math import isfinite
import re

from labdojo.paths import ROOT
from labdojo.simulator import lineage, liquid_model, multichannel, sample_state
from labdojo.simulator.absorbance_reader import Plate, Well
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError, arg
from labdojo.simulator.run_workcell import load_toml

from . import register
from .common import Station, StationAction, SEAL_CHECK


_ROWS = "ABCDEFGH"
_COLUMN = re.compile(r"A([1-9]|1[0-2]):H\1")
_DEFAULT_TIP = "new"
_CATALOG = ROOT / "pipetting_assets.toml"
_RECEIPT_FIELDS = ("volume_ul", "channels", "source", "target", "tip", "tips_used", "tips_remaining")
_KERNEL_ARGUMENTS = {
    "channels": "channels", "volume_ul": "volume", "source": "source", "source_wells": "source",
    "reservoir_id": "source", "target": "target", "targets": "targets",
}


@dataclass
class _Head:
    kernel: multichannel.Multichannel
    tips_remaining: int
    mounted_channels: frozenset[int] = frozenset()
    transfer_count: int = 0
    evaluator_receipt: dict | None = None


def _public_state(obj):
    return {"tips_remaining": obj.tips_remaining, "mounted_channels": sorted(obj.mounted_channels)}


public_state = _public_state


def _evaluator_state(obj):
    # setup reads the hidden configuration before the session has stored this object.
    if obj is None:
        return {}
    state = {"evaluator_receipt": obj.evaluator_receipt}
    status = obj.kernel.get_status()
    if status.get("official_ops"):
        state["official_ops_status"] = status
    return state


def translate_official_error(error):
    """Translate a multichannel OfficialOpsError into a CLI StationFault."""
    from labdojo.cli.errors import StationFault

    text = str(error)
    prefix = f"{error.error_id}: "
    if text.startswith(prefix):
        text = text[len(prefix):]
    suffix = f". Fix: {error.fix}"
    if text.endswith(suffix):
        text = text[:-len(suffix)]
    return StationFault(error.error_id, text, error.fix)


def _fault_channels(config, name, count):
    entries = config.get(name, {})
    if not isinstance(entries, Mapping):
        raise ValueError(f"{name} must be a table keyed by channel number")
    channels = {}
    for key, value in entries.items():
        if type(key) not in (str, int) or not re.fullmatch(r"[0-9]+", str(key)):
            raise ValueError(f"{name} keys must be channel numbers")
        channel = int(key)
        if not 1 <= channel <= count or channel in channels:
            raise ValueError(f"{name} keys must be distinct channel numbers from 1 to {count}")
        channels[channel] = value
    return channels


def _faults(device, asset, config):
    count = multichannel.describe(asset)["channels"]
    try:
        if not isinstance(config, Mapping) or config.keys() - {"bias_factors", "blockages"}:
            raise ValueError("expected only bias_factors and blockages tables")
        biases = _fault_channels(config, "bias_factors", count)
        if any(type(value) not in (int, float) or value < 0 or not isfinite(value) for value in biases.values()):
            raise ValueError("bias_factors must be finite non-negative numbers")
        blockages = {}
        for channel, rule in _fault_channels(config, "blockages", count).items():
            if not isinstance(rule, Mapping):
                raise ValueError("each blockage must be a table")
            blockages[channel] = multichannel.ChannelBlockage(**rule)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"Invalid hidden.faults.{device}: {error}") from None
    return multichannel.ChannelFaults(biases, blockages)


def prepare(device, instance, faults):
    # Validate before the Workcell is built. Keep the hidden configuration out of the device catalog.
    _faults(device, instance["asset"], faults)


def setup(session, device):
    instance = session.workcell.devices[device]
    asset, parameters = instance["asset"], instance["parameters"]
    hidden = session.evaluator_state()["configuration"]
    seed = liquid_model.rng_for(hidden["seed"], device, "cli_multichannel").getrandbits(64)
    loose_tips = parameters.get("loose_tips", 0)
    full_tip_racks = parameters.get("full_tip_racks", 0)
    kwargs = {"official_ops": True} if session.cli_mode(device) == "official_ops" else {}
    try:
        head = multichannel.Multichannel(
            asset, seed=seed, faults=_faults(device, asset, hidden.get("faults", {}).get(device, {})),
            loose_tips=loose_tips, full_tip_racks=full_tip_racks, **kwargs,
        )
    except multichannel.ValidationError as error:
        raise ValueError(f"Invalid multichannel device {device}: {error}") from None
    return _Head(head, loose_tips + 96 * full_tip_racks)


def _catalog_entry(asset, manual):
    return load_toml(_CATALOG)["instruments"][asset] | {"manual": manual}


def _arguments(count, device, parameters, plate):
    specs = {
        "source": arg("string", "stock name or source column, for example A1:H1" if count == 8 else "stock name"),
        "volume": arg("number", "volume per channel and target column (default unit µL)", unit="µL",
                      minimum=parameters["min_transfer_ul"],
                      maximum=min(parameters["max_transfer_ul"], parameters["tip_capacity_ul"])),
        "tip": arg("string", "pick up new tips or reuse mounted tips", enum=["new", "reuse"], required=False)
        | {"default": _DEFAULT_TIP},
    }
    if count == 8:
        return specs | {
            "targets": arg("string", "one column or comma-separated columns, for example A2:H2,A3:H3"),
            "channels": arg("string", "channel range or comma-separated channel numbers from 1 to 8",
                            required=False) | {"default": "1-8"},
        }
    return specs | {"target": arg("string", "ID of the destination plate, for example plate-1")}


def _channels(count, values):
    if count == 96:
        return tuple(range(1, 97))
    raw = values.get("channels", "1-8").strip()
    if re.fullmatch(r"[1-8]-[1-8]", raw):
        first, last = map(int, raw.split("-"))
        channels = tuple(range(first, last + 1))
    elif re.fullmatch(r"[1-8](?:\s*,\s*[1-8])*", raw):
        channels = tuple(sorted(map(int, raw.split(","))))
    else:
        channels = ()
    if not channels or len(set(channels)) != len(channels):
        raise ValidationError("channels", "Invalid channel selection", "use 1-4 or a list such as 1,3,5 with each channel listed once")
    return channels


channels_from_arg = _channels


def _target_columns(values):
    addresses = [address.strip() for address in values["targets"].split(",")]
    matches = [_COLUMN.fullmatch(address) for address in addresses]
    if not all(matches):
        raise ValidationError("targets", "Expected same-column ranges in a 96-well plate", "use A2:H2 or A2:H2,A3:H3")
    columns = [match[1] for match in matches]
    if len(set(columns)) != len(columns):
        raise ValidationError("targets", "A target column was listed twice", "list each target column once")
    return columns


@dataclass(frozen=True)
class _TransferPlan:
    stock: str | None
    source_wells: str | None
    source_plate_id: str | None
    target_plate_id: str | None
    channels: tuple
    source_nominal_wells: dict | None
    target_nominal_wells: dict | None
    stock_remaining_ul: float | None


def _is_multi_plate(view):
    return "plates" in view


def _plates_in(view):
    return view["plates"] if _is_multi_plate(view) else (view["plate"],)


def _plate_by_id(view, plate_id):
    return next((plate for plate in _plates_in(view) if plate["id"] == plate_id), None)


def _plate_at_port(view, port):
    return next((plate for plate in _plates_in(view) if plate["port"] == port), None)


def _destination_plate(view, values, count):
    if not _is_multi_plate(view):
        return view["plate"]
    if count == 96:
        return _plate_by_id(view, values["target"])
    return _plate_at_port(view, f"{view['device']}.destination")


def _check_plate_format(plate, parameter):
    if plate["format"] != "microplate_96":
        raise ValidationError(parameter, "The head requires a 96-well plate", "use a microplate_96 plate")


def _is_stock_source(count, source, view=None):
    if count == 8:
        if _COLUMN.fullmatch(source) is not None:
            return False
        if view is not None and _is_multi_plate(view) and "/" in source:
            return False
        return True
    if view is not None and _is_multi_plate(view):
        return source in view["inventory"] and _plate_by_id(view, source) is None
    return True


def _cross_source_plate(count, view, source):
    if not _is_multi_plate(view):
        return None
    if count == 8:
        if "/" not in source:
            return None
        return _plate_by_id(view, source.partition("/")[0])
    return _plate_by_id(view, source)


def _plan(count, view, values):
    multi = _is_multi_plate(view)
    inventory = view["inventory"]
    target_parameter = "targets" if count == 8 else "target"
    dest_plate = _destination_plate(view, values, count)
    if count == 96 and multi and dest_plate is None:
        raise ValidationError("target", "Unknown target plate", "use a plate ID from list --kind plates")
    if dest_plate is not None:
        _check_plate_format(dest_plate, target_parameter)

    selected = _channels(count, values)
    source = values["source"]
    columns = _target_columns(values) if count == 8 else [str(column) for column in range(1, 13)]
    rows = [_ROWS[channel - 1] for channel in selected] if count == 8 else _ROWS
    target_count = len(columns) if count == 8 else 1
    volume = values["volume"]

    stock = None
    source_wells = None
    source_plate = None
    source_nominal = None
    target_nominal = dict(dest_plate["well_volume_ul"]) if dest_plate is not None else None
    stock_remaining = None

    if count == 8:
        same_col = _COLUMN.fullmatch(source)
        if same_col is not None:
            source_wells = source
            if same_col[1] in columns:
                raise ValidationError("targets", "Source and target columns overlap",
                                      "choose target columns different from the source column")
            if dest_plate is not None:
                source_plate = dest_plate
                for row in rows:
                    well = row + same_col[1]
                    available = target_nominal.get(well, 0.0)
                    if target_count * volume > available:
                        raise ValidationError("source", "A source well has insufficient nominal volume",
                                              "reduce the total volume or use a different source column")
                    target_nominal[well] = available - target_count * volume
                source_nominal = target_nominal
        elif multi and "/" in source:
            plate_id, _, col_addr = source.partition("/")
            source_plate = _plate_by_id(view, plate_id)
            if source_plate is None:
                raise ValidationError("source", "Unknown source plate",
                                      "use a plate ID from list --kind plates followed by /A1:H1")
            col_match = _COLUMN.fullmatch(col_addr)
            if col_match is None:
                raise ValidationError("source", "Invalid cross-plate source column",
                                      "use <plate_id>/A1:H1 with a single column from 1 to 12")
            _check_plate_format(source_plate, "source")
            if dest_plate is not None and source_plate["id"] == dest_plate["id"]:
                raise ValidationError("source", "Cross-plate source names the destination plate",
                                      "omit the plate prefix for a same-plate transfer, for example A1:H1")
            source_wells = col_addr
            source_nominal = dict(source_plate["well_volume_ul"])
            for row in rows:
                well = row + col_match[1]
                available = source_nominal.get(well, 0.0)
                if target_count * volume > available:
                    raise ValidationError("source", "A source well has insufficient nominal volume",
                                          "reduce the total volume or use a different source column")
                source_nominal[well] = available - target_count * volume
        else:
            if source not in inventory:
                fix = "use a stock from list --inventory or one column such as A1:H1"
                if multi:
                    fix += " or <plate_id>/A1:H1"
                raise ValidationError("source", "Unknown source", fix)
            stock = source
            stock_remaining = inventory[stock]["volume_ul"] - len(selected) * target_count * volume
            if stock_remaining < 0:
                raise ValidationError("source", "Stock has insufficient nominal volume",
                                      "reduce the total volume or use a stock with more inventory")
    else:
        if not multi:
            if source == dest_plate["id"]:
                raise ValidationError("source", "The source and target would be the same plate",
                                      "use a stock from list --inventory as the source for this single-plate workcell")
            if values["target"] != dest_plate["id"]:
                raise ValidationError("target", "Unknown target plate", "use the plate ID from list --kind plates")
            if source not in inventory:
                raise ValidationError("source", "Unknown source", "use a stock from list --inventory")
            stock = source
            stock_remaining = inventory[stock]["volume_ul"] - len(selected) * target_count * volume
            if stock_remaining < 0:
                raise ValidationError("source", "Stock has insufficient nominal volume",
                                      "reduce the total volume or use a stock with more inventory")
        else:
            candidate_plate = _plate_by_id(view, source)
            if source in inventory and candidate_plate is not None:
                raise ValidationError("source", "Source name matches both a stock and a plate",
                                      "use distinct stock and plate IDs")
            if source == dest_plate["id"]:
                raise ValidationError("source", "The source and target would be the same plate",
                                      "choose a different source plate or stock")
            if candidate_plate is not None:
                _check_plate_format(candidate_plate, "source")
                source_plate = candidate_plate
                source_nominal = dict(source_plate["well_volume_ul"])
                for column in columns:
                    for row in rows:
                        well = row + column
                        available = source_nominal.get(well, 0.0)
                        if volume > available:
                            raise ValidationError("source", "A source well has insufficient nominal volume",
                                                  "reduce the volume per well or use a source plate with enough liquid")
                        source_nominal[well] = available - volume
            elif source in inventory:
                stock = source
                stock_remaining = inventory[stock]["volume_ul"] - len(selected) * target_count * volume
                if stock_remaining < 0:
                    raise ValidationError("source", "Stock has insufficient nominal volume",
                                          "reduce the total volume or use a stock with more inventory")
            else:
                raise ValidationError("source", "Unknown source",
                                      "use a stock from list --inventory or a plate ID from list --kind plates")

    if dest_plate is not None:
        for column in columns:
            for row in rows:
                well = row + column
                after = target_nominal.get(well, 0.0) + volume
                if after > dest_plate["well_capacity_ul"]:
                    raise ValidationError(target_parameter, "A target would exceed nominal well capacity",
                                          "reduce the volume per well or choose a different target")
                target_nominal[well] = after

    return _TransferPlan(
        stock=stock,
        source_wells=source_wells,
        source_plate_id=None if source_plate is None else source_plate["id"],
        target_plate_id=None if dest_plate is None else dest_plate["id"],
        channels=selected,
        source_nominal_wells=source_nominal,
        target_nominal_wells=target_nominal,
        stock_remaining_ul=stock_remaining,
    )


def _validate(count, view, values):
    _plan(count, view, values)


def _target_count(count, values):
    return len(_target_columns(values)) if count == 8 else 1


def _nominal_duration(count, values):
    return multichannel.nominal_transfer_duration(
        values["volume"], values.get("tip", _DEFAULT_TIP), _target_count(count, values),
    )


def _charges(count, values, pricing, view=None):
    targets = _target_count(count, values)
    actions = targets if pricing["transfer_actions"] == "dispense" else 1
    from_stock = _is_stock_source(count, values["source"], view)
    tips = len(_channels(count, values)) if values.get("tip", _DEFAULT_TIP) == "new" else 0
    return {"actions": actions}, {"tips": tips, "inventory": targets if from_stock else 0}


def _reject(parameter, message, fix):
    error = DefinedExecutionError("CommandRejected", message, fix)
    error.fields["parameter"] = parameter
    raise error


def _reject_tip(count, tip):
    if tip == "reuse":
        _reject("tip", "One or more selected channels have no mounted tip",
                "mount tips with --tip new before reusing them")
    fix = ("replenish loose tips or select fewer channels" if count == 8 else
           "provide a full rack of 96 tips")
    _reject("tip", "The head has insufficient tips for this transfer", fix)


def _require_target_match(count, dest_plate, values, destination):
    if count == 96 and dest_plate["id"] != values["target"]:
        _reject("target", f"Plate {values['target']} is not seated at the Flex destination",
                f"move {values['target']} to {destination}")


def _require_source_port(source_plate, source_port):
    if source_plate["port"] != source_port:
        _reject("source", f"Source plate {source_plate['id']} is not seated at the Flex source",
                f"move {source_plate['id']} to {source_port}")


def _require_source_seal(source_plate, checks):
    if source_plate["sealed"] is None:
        if SEAL_CHECK not in checks:
            checks.append(SEAL_CHECK)
    elif source_plate["sealed"]:
        _reject("source", f"Source plate {source_plate['id']} is sealed", "remove the seal before transfer")


def _require(count, view, values, checks):
    destination = f"{view['device']}.destination"
    if _is_multi_plate(view):
        plate = _plate_at_port(view, destination)
        if plate is None:
            _reject("plate", "The plate is not seated at the Flex destination", f"move the plate to {destination}")
        _require_target_match(count, plate, values, destination)
    else:
        plate = view["plate"]
        if plate["port"] != destination:
            _reject("plate", "The plate is not seated at the Flex destination", f"move the plate to {destination}")
    if plate["sealed"] is None:
        checks.append(SEAL_CHECK)
    elif plate["sealed"]:
        _reject("plate", "The plate is sealed", "remove the seal before transfer")

    source_plate = _cross_source_plate(count, view, values["source"])
    if source_plate is not None:
        _require_source_port(source_plate, f"{view['device']}.source")
        _require_source_seal(source_plate, checks)

    if view.get("well_transfer", True) is False and not _is_stock_source(count, values["source"], view):
        from ..devices import WELL_TRANSFER_UNAVAILABLE
        _reject("source", *WELL_TRANSFER_UNAVAILABLE)

    tip = values.get("tip", _DEFAULT_TIP)
    selected = _channels(count, values)
    state = view["state"]
    if tip == "new" and len(selected) > state["tips_remaining"]:
        _reject_tip(count, tip)
    if tip == "reuse" and not set(selected).issubset(state["mounted_channels"]):
        _reject_tip(count, tip)


def _project_source_nominal(view, plan):
    if plan.source_plate_id is not None and plan.source_plate_id != plan.target_plate_id:
        _plate_by_id(view, plan.source_plate_id)["well_volume_ul"] = plan.source_nominal_wells


def _project_nominal(count, view, values, _checks=None):
    plan = _plan(count, view, values)
    if plan.target_plate_id is not None:
        _plate_by_id(view, plan.target_plate_id)["well_volume_ul"] = plan.target_nominal_wells
    _project_source_nominal(view, plan)
    if plan.stock is not None:
        view["inventory"][plan.stock]["volume_ul"] = plan.stock_remaining_ul
    if values.get("tip", _DEFAULT_TIP) == "new":
        state = view["state"]
        state["tips_remaining"] -= len(plan.channels)
        state["mounted_channels"] = sorted(set(state["mounted_channels"]).union(plan.channels))


def _model_transfer(count, head, source, plate, options):
    try:
        return head.transfer(source, plate, **options)
    except multichannel.OfficialOpsError as error:
        raise translate_official_error(error) from None
    except multichannel.ValidationError as error:
        if error.parameter == "tip":
            _reject_tip(count, options["tip"])
        if error.parameter == "source" and isinstance(source, Plate) and source.well_area_mm2 != plate.well_area_mm2:
            _reject(
                "source",
                "The source and target plates are incompatible for cross-plate transfer",
                "choose compatible 96-well plates for the transfer",
            )
        parameter = _KERNEL_ARGUMENTS.get(error.parameter)
        if parameter is None:
            raise RuntimeError(f"Unexpected multichannel kernel validation parameter: {error.parameter!r}") from error
        raise ValidationError(parameter, "The head rejected the transfer arguments", f"check {parameter} in the transfer manual") from None


def _notify_after_dispense(workcell, plate, receipt, evidence, applied_s):
    after_dispense = getattr(workcell, "after_dispense", None)
    if after_dispense is None:
        return
    wells = []
    delivered_ul = {}
    for entry in evidence["channels"]:
        well = entry["target_well"]
        if well not in delivered_ul:
            wells.append(well)
            delivered_ul[well] = 0.0
        delivered_ul[well] += entry["dispensed_ul"]
    public_receipt = {
        "source": receipt["source"],
        "volume_ul": receipt["volume_ul"],
        "applied_s": applied_s,
    }
    after_dispense(plate, wells, public_receipt, delivered_ul)


_EMPTY_WELL = Well(0.0, 0.0)


def _active_lineage(workcell):
    log = lineage.active(workcell)
    if log is None:
        return None
    if not isinstance(log, lineage.LineageLog):
        _reject("transfer", "The active sample lineage log is invalid",
                "enable sample lineage with lineage.enable or lineage.enable_multichannel")
    return log


def _lineage_stock(log, workcell, name, time_s):
    sample_id = log.at("stock", name)
    if not sample_id:
        sample_id = log.new_node(origin="stock", label=name)
        initial_ul = workcell.actual_stock_volumes.get(name, workcell.stock_volumes.get(name, 0.0))
        log.record("origin", instrument="stock", time_s=time_s, outputs=[(sample_id, ("stock", name), initial_ul)])
    return sample_id


def _record_multichannel_lineage(
    log, workcell, device, dest_plate, source_plate, plan, receipt, evidence,
    before_dest_wells, before_source_wells, transfer, event_time_s,
):
    """Record per-channel lineage nodes, tip-film carryover, and events for 8ch/96ch transfers."""
    dest_wells = dict(transfer.target.wells)
    same_plate = source_plate is None and plan.stock is None
    source_wells = dest_wells if same_plate else (dict(transfer.source.wells) if source_plate is not None else None)
    source_plate_id = dest_plate.id if same_plate else (None if source_plate is None else source_plate.id)

    stock_id = _lineage_stock(log, workcell, plan.stock, event_time_s) if plan.stock is not None else None
    source_ids = {}
    reset_tips = set()
    for entry in evidence["channels"]:
        channel = entry["channel"]
        tip_loc = (device, f"tip-{channel}")
        from_well = entry["source_well"]
        to_well = entry["target_well"]

        if receipt["tip"] == "new" and channel not in reset_tips:
            reset_tips.add(channel)
            old_tip_id = log.at(*tip_loc)
            if old_tip_id:
                discarded_ul = float(entry.get("discarded_tip_ul", 0.0))
                if discarded_ul > 0.0:
                    log.record(
                        "consume", instrument=device, time_s=event_time_s,
                        inputs=[(old_tip_id, discarded_ul)], outputs=[],
                        params={"channel": channel, "tip": "new"},
                        set_volume_ul=None, loss_ul=discarded_ul,
                    )
                log.clear(*tip_loc)

        if stock_id is not None:
            source_id = stock_id
            taken_ul = float(entry.get("stock_drawn_ul", entry["aspirated_ul"]))
        else:
            source_id = source_ids.get(from_well)
            if source_id is None:
                before_src = before_source_wells.get(from_well, _EMPTY_WELL)
                source_id = lineage.held(log, source_plate_id, from_well, before_src, time_s=event_time_s)
                source_ids[from_well] = source_id
            taken_ul = float(entry["aspirated_ul"])

        before_tip_ul = float(entry.get("before_tip_film_ul", 0.0))
        after_tip_ul = float(entry.get("after_tip_film_ul", 0.0))
        prior_tip_id = ""
        if before_tip_ul > 0.0:
            prior_tip_id = log.at(*tip_loc)
            if not prior_tip_id:
                prior_tip_id = lineage.held(
                    log, tip_loc[0], tip_loc[1], Well(before_tip_ul, 0.0),
                    time_s=event_time_s, origin="station", visible=False,
                )

        before_dest = before_dest_wells.get(to_well, _EMPTY_WELL)
        after_dest = dest_wells.get(to_well, _EMPTY_WELL)
        before_dest_ul = float(before_dest.volume_ul)
        after_dest_ul = float(after_dest.volume_ul)

        if (taken_ul == 0.0 and before_tip_ul == 0.0 and after_tip_ul == 0.0
                and float(entry["dispensed_ul"]) == 0.0 and after_dest_ul == before_dest_ul):
            continue

        params = {"channel": channel, "tip": receipt["tip"], "target_well": to_well}
        if plan.stock is not None:
            params["stock"] = plan.stock
        else:
            params["source_well"] = from_well

        inputs = []
        prior_dest_id = ""
        dest_changed = (
            float(entry["dispensed_ul"]) > 0.0
            or after_dest_ul != before_dest_ul
            or (before_dest_ul == 0.0 and after_dest_ul > 0.0)
        )
        if dest_changed and before_dest_ul > 0.0:
            prior_dest_id = lineage.held(log, dest_plate.id, to_well, before_dest, time_s=event_time_s)
            inputs.append((prior_dest_id, before_dest_ul))
        if taken_ul > 0.0:
            inputs.append((source_id, taken_ul))
        if before_tip_ul > 0.0 and prior_tip_id:
            inputs.append((prior_tip_id, before_tip_ul))

        outputs = []
        dest_parents = tuple(dict.fromkeys(
            parent for parent in (prior_dest_id, source_id if taken_ul > 0.0 else "", prior_tip_id) if parent
        ))
        if dest_changed and after_dest_ul > 0.0 and dest_parents:
            made = log.new_node(dest_parents)
            outputs.append((made, (dest_plate.id, to_well), after_dest_ul))
            dest_wells[to_well] = lineage.tag(after_dest, made)
        elif after_dest_ul <= 0.0:
            log.clear(dest_plate.id, to_well)
            dest_wells[to_well] = lineage.tag(after_dest, "")

        tip_parents = tuple(dict.fromkeys(
            parent for parent in (source_id if taken_ul > 0.0 else "", prior_tip_id) if parent
        ))
        if after_tip_ul > 0.0 and tip_parents:
            tip_out = log.new_node(tip_parents, visible=False)
            outputs.append((tip_out, tip_loc, after_tip_ul))
        else:
            log.clear(*tip_loc)

        if not inputs and not outputs:
            continue

        total_in = sum(volume for _, volume in inputs)
        total_out = sum(volume for _, _, volume in outputs)
        loss_ul = total_in - total_out
        if -1e-12 < loss_ul < 0.0:
            loss_ul = 0.0

        if not dest_changed and outputs:
            op = "aliquot"
        elif not outputs:
            op = "consume"
        elif len(dest_parents) > 1:
            op = "merge"
        else:
            op = "transfer"

        log.record(
            op, instrument=device, time_s=event_time_s, inputs=inputs,
            outputs=outputs, params=params, set_volume_ul=receipt["volume_ul"], loss_ul=loss_ul,
        )

    if source_wells is not None:
        for from_well, source_id in source_ids.items():
            after_src = source_wells.get(from_well, _EMPTY_WELL)
            if after_src.volume_ul > 0.0:
                source_wells[from_well] = lineage.tag(after_src, source_id)
            else:
                log.clear(source_plate_id, from_well)
                source_wells[from_well] = lineage.tag(after_src, "")

    return dest_wells, (None if same_plate else source_wells)


def _settle_plates(stack, clock, dest_plate, source_plate):
    stack.enter_context(clock.settled(dest_plate))
    if source_plate is not None:
        stack.enter_context(clock.settled(source_plate))


def _write_back_plates(workcell, dest_plate, source_plate, transfer, plan):
    dest_plate.wells.update(transfer.target.wells)
    workcell.set_nominal_wells(dest_plate.id, plan.target_nominal_wells)
    if source_plate is not None:
        source_plate.wells.update(transfer.source.wells)
        workcell.set_nominal_wells(source_plate.id, plan.source_nominal_wells)


def _apply(count, session, device, values):
    from ..devices import station_view
    from ..session import clock_difference

    workcell = session.workcell
    log = _active_lineage(workcell)
    view = station_view(session, device)
    plan = _plan(count, view, values)
    obj = session.station_object(device)
    dest_plate = workcell.plate_by_id(plan.target_plate_id)
    source_plate = (workcell.plate_by_id(plan.source_plate_id)
                    if plan.source_plate_id is not None and plan.source_plate_id != plan.target_plate_id
                    else None)
    source = dest_plate if source_plate is None else source_plate
    options = {
        "volume_ul": values["volume"], "tip": values.get("tip", _DEFAULT_TIP),
        "event_key": (device, "transfer", obj.transfer_count),
    }
    if count == 8:
        options.update(source_wells=plan.source_wells, targets=values["targets"], channels=plan.channels)
    if plan.stock is not None:
        stock = workcell.stocks[plan.stock]
        source = liquid_model.Reservoir(stock["dye_mM"], stock.get("liquid", "water"),
                                        stock.get("components", sample_state.EMPTY), stock.get("temperature_c"))
        options.update(reservoir_id=plan.stock, reservoir_available_ul=workcell.actual_stock_volumes[plan.stock])

    start = session.exact_time()
    tips_used = stock_dispenses = 0
    clock = workcell.clock
    if clock is not None and clock.content_history == "event_settled":
        # Like Workcell pipetting, the transfer changes the wells at the start of the command.
        # synchronous_clock books elapsed time and Core settles the clock after the write.
        workcell.settle()
    before_dest_wells = dict(dest_plate.wells)
    before_source_wells = dict(source_plate.wells) if source_plate is not None else before_dest_wells
    before_dest_nominal = dict(workcell.public_well_volumes_of(dest_plate.id))
    before_source_nominal = dict(workcell.public_well_volumes_of(source_plate.id)) if source_plate is not None else None
    before_time_s = workcell.time_s
    before_stock = workcell.stock_volumes.get(plan.stock) if plan.stock is not None else None
    before_actual_stock = workcell.actual_stock_volumes.get(plan.stock) if plan.stock is not None else None
    before_obj = (obj.tips_remaining, obj.mounted_channels, obj.evaluator_receipt, obj.transfer_count)
    kernel_mark = obj.kernel.snapshot()
    log_mark = log.checkpoint() if log is not None else None
    try:
        with ExitStack() as stack:
            stack.enter_context(session.synchronous_clock())
            if clock is not None and clock.content_history == "event_settled":
                _settle_plates(stack, clock, dest_plate, source_plate)
            try:
                transfer = _model_transfer(count, obj.kernel, source, dest_plate, options)
                receipt = transfer.agent_receipt
                evidence = transfer.evaluator_receipt
                if log is not None:
                    dest_wells, source_wells = _record_multichannel_lineage(
                        log, workcell, device, dest_plate, source_plate, plan, receipt, evidence,
                        before_dest_wells, before_source_wells, transfer, before_time_s,
                    )
                    transfer.target.wells.update(dest_wells)
                    if source_wells is not None:
                        transfer.source.wells.update(source_wells)
                tips_used = receipt["tips_used"]
                obj.tips_remaining = receipt["tips_remaining"]
                obj.mounted_channels = obj.mounted_channels.union(receipt["channels"])
                obj.evaluator_receipt = evidence
                obj.transfer_count += 1
                if plan.stock is not None:
                    workcell.stock_volumes[plan.stock] = plan.stock_remaining_ul
                    drawn = evidence["stock_drawn_ul"]
                    workcell.actual_stock_volumes[plan.stock] = max(0.0, workcell.actual_stock_volumes[plan.stock] - drawn)
                    # Each completed stock dispense has one record per selected channel.
                    stock_dispenses = len(evidence["channels"]) // len(receipt["channels"])
                _write_back_plates(workcell, dest_plate, source_plate, transfer, plan)
                _notify_after_dispense(workcell, dest_plate, receipt, evidence, clock_difference(start, 0))
                # Commit workcell time only after all writes and callbacks succeed, so synchronous_clock
                # never advances session.time_s on a rolled-back failure.
                workcell.time_s += receipt["elapsed_s"]
            except Exception:
                if log is not None and log_mark is not None:
                    log.rollback(log_mark)
                obj.kernel.restore(kernel_mark)
                obj.tips_remaining, obj.mounted_channels, obj.evaluator_receipt, obj.transfer_count = before_obj
                workcell.time_s = before_time_s
                if plan.stock is not None:
                    workcell.stock_volumes[plan.stock] = before_stock
                    workcell.actual_stock_volumes[plan.stock] = before_actual_stock
                dest_plate.wells.clear()
                dest_plate.wells.update(before_dest_wells)
                workcell.set_nominal_wells(dest_plate.id, before_dest_nominal)
                if source_plate is not None:
                    source_plate.wells.clear()
                    source_plate.wells.update(before_source_wells)
                    workcell.set_nominal_wells(source_plate.id, before_source_nominal)
                tips_used = stock_dispenses = 0
                raise
    finally:
        session.charge({"tips": tips_used, "inventory": stock_dispenses})
    end = session.exact_time()
    return {key: receipt[key] for key in _RECEIPT_FIELDS} | {
        "started_s": clock_difference(start, 0), "finished_s": session.time_s,
        "elapsed_s": clock_difference(end, start),
    }


def _station(asset):
    manual = multichannel.manual(asset)
    info = multichannel.describe(asset)
    count = info["channels"]
    if count == 8:
        addressing = info["addressing"]
    else:
        addressing = "Transfer from a stock reservoir into all 96 wells of the destination plate, identified by plate ID."
    manual = manual | {"purpose": f"{manual['label']}. {addressing}"}
    returns = {key: {"description": value} for key, value in manual["returns"]["transfer"].items()}
    returns["volume_ul"]["unit"] = "µL"
    returns["elapsed_s"]["unit"] = "s"
    returns.update(started_s={"description": "transfer start on the session clock", "unit": "s"},
                   finished_s={"description": "transfer end on the session clock", "unit": "s"})
    project = partial(_project_nominal, count)
    return Station(
        asset, settings=(), recoverable=False, prepare=prepare, setup=setup,
        public_state=_public_state, evaluator_state=_evaluator_state,
        catalog_entry=partial(_catalog_entry, asset, manual),
        actions={"transfer": StationAction(
            name="transfer", description=f"{manual['commands']['transfer']['description']} {addressing}",
            synchronous=True, needs_plate=False,
            arguments=partial(_arguments, count), validate=partial(_validate, count), charges=partial(_charges, count),
            preflight_project=project,
            require=partial(_require, count), project=project, apply=partial(_apply, count),
            nominal_duration=partial(_nominal_duration, count),
            budget=("tips", "inventory"), returns=returns,
            preconditions=("An idle head, an unsealed 96-well plate seated at the Flex destination, and enough nominal "
                           f"source volume and destination capacity. {info['tip_rules']} "
                           "Invalid addresses or volumes return ValidationError. An unavailable plate or tip set returns "
                           "CommandRejected. A depleted budget returns BudgetExhausted."),
        )},
    )


for _asset in multichannel.ASSETS:
    register(_station(_asset))
