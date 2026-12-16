"""Opt-in multi-plate and cross-plate transfer execution, dry-run projection, and lineage for single-channel Flex."""

from contextlib import ExitStack

from labdojo.simulator import lineage, liquid_model, pipetting, sample_state
from labdojo.simulator.absorbance_reader import WELL_ID, Well
from labdojo.simulator.device_commands import (
    KNOB_FIELDS, M2_KNOBS, DefinedExecutionError, ValidationError,
)

from . import common as station_common


_EMPTY_WELL = Well(0.0, 0.0)


def is_enabled(station_inputs, device):
    """Return True when ``device`` opted into single-channel multi-plate transfer."""
    return device in station_inputs.get("multi_plate_transfer", ())


def _reject(error_id, message, fix, *, parameter=None):
    error = DefinedExecutionError(error_id, message, fix)
    if parameter is not None:
        error.fields["parameter"] = parameter
    raise error


def active_lineage(workcell):
    """Return the active LineageLog on ``workcell``, or None; reject corrupt non-LineageLog objects."""
    log = lineage.active(workcell)
    if log is None:
        return None
    if not isinstance(log, lineage.LineageLog):
        _reject(
            "CommandRejected",
            "The active sample lineage log is invalid",
            "enable sample lineage with lineage.enable or lineage.enable_single_channel_multi_plate",
            parameter="transfer",
        )
    return log


def _plates_in(snapshot):
    return snapshot["plates"] if "plates" in snapshot else [snapshot["plate"]]


def plate_by_id(snapshot, plate_id):
    return next((plate for plate in _plates_in(snapshot) if plate["id"] == plate_id), None)


def plate_at_port(snapshot, port):
    return next((plate for plate in _plates_in(snapshot) if plate["port"] == port), None)


def parse_source(source, *, multi_plate, snapshot, stock_volumes):
    """Parse ``source`` into ``('stock', name)``, ``('same_well', well)``, or ``('cross_well', (plate_id, well))``."""
    if WELL_ID.fullmatch(source) is not None:
        return "same_well", source
    if multi_plate and "/" in source:
        plate_id, _, well_id = source.partition("/")
        if not plate_id or "/" in well_id:
            raise ValidationError("source", "Invalid cross-plate source syntax", "use <plate_id>/<well_id> such as plate-1/A1")
        if plate_by_id(snapshot, plate_id) is None:
            raise ValidationError("source", f"Unknown source plate: {plate_id}", "use a plate ID from list --kind plates")
        if WELL_ID.fullmatch(well_id) is None:
            raise ValidationError("source", f"Unknown source well: {well_id}", "use a valid 96-well ID such as A1")
        return "cross_well", (plate_id, well_id)
    if source in stock_volumes:
        return "stock", source
    raise ValidationError("source", "Unknown stock or source well", "use a stock from list --inventory or a well ID")


def _build_knobs_base(values, settings, params):
    from .. import devices

    devices.validate_transfer_flows(values)
    merged = settings | values
    devices.validate_pre_wetting(merged, tip_capacity_ul=params["tip_capacity_ul"])
    knob_map = KNOB_FIELDS | M2_KNOBS
    knobs = {field: merged[name] for name, field in knob_map.items() if name in merged}
    if "mix" in knobs:
        mix = dict(knobs["mix"])
        if "volume" in mix:
            mix["volume_ul"] = mix.pop("volume")
        knobs["mix"] = mix
    return knobs


def build_dispenses(
    values, settings, params, *,
    source_kind, source_ref, dest_nominal, source_nominal, stock_volumes, well_capacity_ul,
    sensor=False, check_volumes=True,
):
    """Validate and build sequential single-channel dispenses for stock, same-plate, or cross-plate transfer."""
    knobs = _build_knobs_base(values, settings, params)
    volume = values["volume"]
    flows = values.get("dispense_flow_rates")

    if source_kind == "same_well":
        if source_ref in values["targets"]:
            raise ValidationError("source", "Source is also a target", "choose a different source or target")
        available = dest_nominal.get(source_ref, 0.0) if check_volumes else float("inf")
    elif source_kind == "cross_well":
        _, src_well = source_ref
        available = source_nominal.get(src_well, 0.0) if check_volumes else float("inf")
    else:
        available = stock_volumes[source_ref] if check_volumes else float("inf")

    result = []
    running_dest = dict(dest_nominal) if dest_nominal is not None else {}
    for index, well in enumerate(values["targets"]):
        if check_volumes and volume > available:
            raise ValidationError("source", "Source has insufficient nominal volume", "reduce the total transfer volume")
        if check_volumes:
            available -= volume
        after = volume + running_dest.get(well, 0.0)
        if check_volumes and after > well_capacity_ul:
            raise ValidationError("targets", "A target would exceed nominal well capacity", "reduce the volume per well")
        running_dest[well] = after

        if source_kind == "stock":
            source_field = {"stock": source_ref}
        elif source_kind == "same_well":
            source_field = {"source_well": source_ref}
        else:
            source_field = {"source_plate": source_ref[0], "source_well": source_ref[1]}

        dispense = knobs | {"well": well, "volume_ul": volume, "tip": values["tip"] if index == 0 else "reuse"} | source_field
        if flows is not None:
            dispense["dispense_flow_ul_s"] = flows[0 if len(flows) == 1 else index]
        knob_input = {k: v for k, v in dispense.items() if k != "source_plate"}
        try:
            validated = liquid_model.validate_knobs(
                knob_input, min_transfer_ul=params["min_transfer_ul"],
                tip_capacity_ul=params["tip_capacity_ul"],
                nominal_dest_ul=after if check_volumes else max(volume, after),
                extended=True, sensor=sensor,
            )
        except ValueError:
            raise ValidationError(
                "transfer",
                "The transfer settings cannot be used with these wells and volume",
                "check liquid handling limits and the mix volume for every target",
            ) from None
        result.append((dispense, validated))
    return result


def _apply_nominal(dest_plate, source_plate, inventory, dispenses):
    dest_wells = dest_plate["well_volume_ul"]
    for dispense, _ in dispenses:
        volume = dispense["volume_ul"]
        if "stock" in dispense:
            inventory[dispense["stock"]]["volume_ul"] -= volume
        elif source_plate is not None:
            src_wells = source_plate["well_volume_ul"]
            src_wells[dispense["source_well"]] -= volume
        else:
            dest_wells[dispense["source_well"]] -= volume
        target = dispense["well"]
        dest_wells[target] = dest_wells.get(target, 0.0) + volume


def validate_public_transfer(session, device, values):
    """Validate normalized public arguments for an opt-in multi-plate single-channel transfer."""
    from .. import devices, visibility

    snapshot = visibility.public_snapshot(session)
    cell = session.workcell
    source_kind, source_ref = parse_source(
        values["source"], multi_plate=session.multi_plate, snapshot=snapshot, stock_volumes=cell.stock_volumes,
    )
    dest_plate = plate_at_port(snapshot, f"{device}.destination")
    source_plate = plate_by_id(snapshot, source_ref[0]) if source_kind == "cross_well" else None
    if source_plate is not None and dest_plate is not None and source_plate["id"] == dest_plate["id"]:
        raise ValidationError(
            "source",
            "Source plate matches the destination plate",
            "use a bare well ID for same-plate transfer",
        )
    seated_ok = dest_plate is not None and (
        source_plate is None or source_plate["port"] == f"{device}.source"
    )
    pipetting_machine = cell.pipette_machine({}).get("pipetting")
    build_dispenses(
        values, session.settings[device], devices.device_parameters(session, device),
        source_kind=source_kind, source_ref=source_ref,
        dest_nominal=dest_plate["well_volume_ul"] if dest_plate is not None else {},
        source_nominal=source_plate["well_volume_ul"] if source_plate is not None else None,
        stock_volumes=cell.stock_volumes,
        well_capacity_ul=dest_plate["well_capacity_ul"] if dest_plate is not None else cell.plate.well_capacity_ul,
        sensor=bool(pipetting_machine["lld"]) if pipetting_machine else False,
        check_volumes=seated_ok,
    )


def preflight_project(projected, device, values, settings, bounds):
    """Parameter preflight for dry-run batch validation (mirrors live syntax and nominal checks)."""
    multi_plate = "plates" in projected
    inventory = projected["inventory"]
    stocks = {name: stock["volume_ul"] for name, stock in inventory.items()}
    source_kind, source_ref = parse_source(values["source"], multi_plate=multi_plate, snapshot=projected, stock_volumes=stocks)
    dest_plate = plate_at_port(projected, f"{device}.destination")

    source_plate = None
    if source_kind == "cross_well":
        source_plate = plate_by_id(projected, source_ref[0])
        if dest_plate is not None and source_plate["id"] == dest_plate["id"]:
            raise ValidationError(
                "source",
                "Source plate matches the destination plate",
                "use a bare well ID for same-plate transfer",
            )

    seated_ok = dest_plate is not None and (
        source_plate is None or source_plate["port"] == f"{device}.source"
    )
    dispenses = build_dispenses(
        values, settings, bounds,
        source_kind=source_kind, source_ref=source_ref,
        dest_nominal=dest_plate["well_volume_ul"] if dest_plate is not None else {},
        source_nominal=source_plate["well_volume_ul"] if source_plate is not None else None,
        stock_volumes=stocks,
        well_capacity_ul=dest_plate["well_capacity_ul"] if dest_plate is not None else projected["plate"]["well_capacity_ul"],
        check_volumes=seated_ok,
    )
    if seated_ok:
        _apply_nominal(dest_plate, source_plate, inventory, dispenses)


def _compatible_ports(ports, device, plate_format, asset_port):
    return sorted(
        name for name, port in ports.items()
        if port.get("device") == device
        and plate_format in port["accepts"]
        and port["capacity"] >= 1
        and port.get("asset_port") == asset_port
    )


def _require_seated_ports(ports, device, dest_plate, source_plate, *, tip_mounted, tip, sealed_fix,
                          source_kind, well_transfer, checks=None):
    from .. import devices

    dest_port = f"{device}.destination"
    if dest_plate is None:
        _reject("CommandRejected", "The plate is outside the device port", f"move a plate to {dest_port}")
    compatible_dest = _compatible_ports(ports, device, dest_plate["format"], "destination")
    if dest_plate["port"] not in compatible_dest:
        _reject("CommandRejected", "The plate is outside the device port",
                f"move the plate to {', '.join(compatible_dest) or 'a compatible port'}")
    if dest_plate["sealed"] is True:
        _reject("CommandRejected", "Cannot pipette into a sealed plate", sealed_fix)
    elif dest_plate["sealed"] is None and checks is not None:
        checks.append(station_common.SEAL_CHECK)
    if tip == "reuse" and not tip_mounted:
        _reject("CommandRejected", "No tip is mounted", "use --tip new for the first transfer")
    if well_transfer is False and source_kind in ("same_well", "cross_well"):
        _reject("CommandRejected", *devices.WELL_TRANSFER_UNAVAILABLE, parameter="source")

    if source_plate is not None:
        source_port = f"{device}.source"
        if source_plate["id"] == dest_plate["id"]:
            raise ValidationError(
                "source",
                "Source plate matches the destination plate",
                "use a bare well ID for same-plate transfer",
            )
        compatible_src = _compatible_ports(ports, device, source_plate["format"], "source")
        if source_plate["port"] != source_port or source_plate["port"] not in compatible_src:
            _reject("CommandRejected", f"Source plate {source_plate['id']} is not seated at {source_port}",
                    f"move {source_plate['id']} to {source_port}", parameter="source")
        if source_plate["sealed"] is True:
            _reject("CommandRejected", f"Source plate {source_plate['id']} is sealed", sealed_fix, parameter="source")
        elif source_plate["sealed"] is None and checks is not None:
            checks.append(station_common.SEAL_CHECK)
    return dest_plate["port"]


def project_transfer(
    state, device_records, catalog, pricing, station_inputs, device, values, checks,
    *, check_budget, charge, finish_delivery,
):
    """Project an opt-in multi-plate single-channel transfer in dry-run without mutating live state."""
    record = device_records[device]
    hardware = record["public_state"]
    inventory = state["inventory"]
    stocks = {name: stock["volume_ul"] for name, stock in inventory.items()}
    multi_plate = "plates" in state
    source_kind, source_ref = parse_source(
        values["source"], multi_plate=multi_plate, snapshot=state, stock_volumes=stocks,
    )
    dest_plate = plate_at_port(state, f"{device}.destination")
    source_plate = plate_by_id(state, source_ref[0]) if source_kind == "cross_well" else None

    tip = values["tip"]
    count = len(values["targets"])
    attempts = {"actions": count if pricing["transfer_actions"] == "dispense" else 1}
    check_budget(attempts)
    try:
        _require_seated_ports(
            state["ports"], device, dest_plate, source_plate,
            tip_mounted=hardware["tip_mounted"], tip=tip,
            sealed_fix=catalog[device]["sealed_fix"],
            source_kind=source_kind,
            well_transfer=station_inputs.get("well_transfer", True),
            checks=checks,
        )
    except DefinedExecutionError:
        charge(attempts)
        raise

    dispenses = build_dispenses(
        values, record["settings"], catalog[device]["bounds"],
        source_kind=source_kind, source_ref=source_ref,
        dest_nominal=dest_plate["well_volume_ul"],
        source_nominal=source_plate["well_volume_ul"] if source_plate is not None else None,
        stock_volumes=stocks,
        well_capacity_ul=dest_plate["well_capacity_ul"],
    )
    charge(attempts | {"tips": int(tip == "new"), "inventory": count if source_kind == "stock" else 0})
    _apply_nominal(dest_plate, source_plate, inventory, dispenses)
    hardware["tip_mounted"] = True
    finish_delivery("transfer", checks)


def _lineage_stock(log, workcell, name, time_s):
    sample_id = log.at("stock", name)
    if not sample_id:
        sample_id = log.new_node(origin="stock", label=name)
        initial_ul = workcell.actual_stock_volumes.get(name, workcell.stock_volumes.get(name, 0.0))
        log.record("origin", instrument="stock", time_s=time_s, outputs=[(sample_id, ("stock", name), initial_ul)])
    return sample_id


def _record_dispense_lineage(
    log, workcell, device, *, dest_plate_id, source_plate_id, dispense, knobs,
    before_dest, before_source, prior_tip, result, event_time_s,
):
    """Record one single-channel dispense into ``LineageLog`` with hidden tip-film node ``(device, 'tip-1ch')``."""
    tip_loc = (device, "tip-1ch")
    target_well = dispense["well"]
    is_stock = "stock" in dispense

    # 1. Changing tip discards any retained film on the previously mounted tip to waste.
    if knobs["tip"] == "new":
        old_tip_id = log.at(*tip_loc)
        discarded_ul = 0.0 if prior_tip is None else float(prior_tip.film_ul)
        if old_tip_id and discarded_ul > 0.0:
            log.record(
                "consume", instrument=device, time_s=event_time_s,
                inputs=[(old_tip_id, discarded_ul)], outputs=[],
                params={"tip": "new"}, set_volume_ul=None, loss_ul=discarded_ul,
            )
        log.clear(*tip_loc)
        before_tip_ul = 0.0
        prior_tip_id = ""
    else:
        before_tip_ul = 0.0 if prior_tip is None else float(prior_tip.film_ul)
        prior_tip_id = ""
        if before_tip_ul > 0.0:
            prior_tip_id = log.at(*tip_loc)
            if not prior_tip_id:
                prior_tip_id = lineage.held(
                    log, tip_loc[0], tip_loc[1], Well(before_tip_ul, 0.0),
                    time_s=event_time_s, origin="station", visible=False,
                )

    # 2. Source node and exact liquid drawn (including pre-wetting film formation).
    if is_stock:
        source_id = _lineage_stock(log, workcell, dispense["stock"], event_time_s)
        taken_ul = float(result.stock_drawn_ul)
    else:
        src_well = dispense["source_well"]
        source_id = lineage.held(log, source_plate_id, src_well, before_source, time_s=event_time_s)
        taken_ul = max(0.0, float(before_source.volume_ul) - float(result.source.volume_ul))

    before_dest_ul = float(before_dest.volume_ul)
    after_dest_ul = float(result.dest.volume_ul)
    after_tip_ul = float(result.tip.film_ul)
    dispensed_ul = float(result.record.get("dispensed_ul", max(0.0, after_dest_ul - before_dest_ul)))
    mix_active = knobs.get("mix", {}).get("repetitions", 0) > 0

    inputs = []
    prior_dest_id = ""
    dest_changed = (
        dispensed_ul > 0.0
        or after_dest_ul != before_dest_ul
        or (mix_active and before_dest_ul > 0.0 and (before_tip_ul > 0.0 or after_tip_ul > 0.0))
    )
    if dest_changed and before_dest_ul > 0.0:
        prior_dest_id = lineage.held(log, dest_plate_id, target_well, before_dest, time_s=event_time_s)
        inputs.append((prior_dest_id, before_dest_ul))
    if taken_ul > 0.0:
        inputs.append((source_id, taken_ul))
    if before_tip_ul > 0.0 and prior_tip_id:
        inputs.append((prior_tip_id, before_tip_ul))

    outputs = []
    dest_parents = tuple(dict.fromkeys(
        parent for parent in (prior_dest_id, source_id if taken_ul > 0.0 else "", prior_tip_id) if parent
    ))
    tagged_dest = result.dest
    if dest_changed and after_dest_ul > 0.0 and dest_parents:
        made = log.new_node(dest_parents)
        outputs.append((made, (dest_plate_id, target_well), after_dest_ul))
        tagged_dest = lineage.tag(result.dest, made)
    elif after_dest_ul <= 0.0:
        log.clear(dest_plate_id, target_well)
        tagged_dest = lineage.tag(result.dest, "")

    tip_parent_candidates = (
        (prior_dest_id, source_id if taken_ul > 0.0 else "", prior_tip_id)
        if mix_active
        else (source_id if taken_ul > 0.0 else "", prior_tip_id)
    )
    tip_parents = tuple(dict.fromkeys(parent for parent in tip_parent_candidates if parent))
    if after_tip_ul > 0.0 and tip_parents:
        tip_out = log.new_node(tip_parents, visible=False)
        outputs.append((tip_out, tip_loc, after_tip_ul))
    else:
        log.clear(*tip_loc)

    tagged_source = result.source
    if not is_stock:
        src_well = dispense["source_well"]
        if result.source.volume_ul > 0.0:
            tagged_source = lineage.tag(result.source, source_id)
        else:
            log.clear(source_plate_id, src_well)
            tagged_source = lineage.tag(result.source, "")

    if inputs or outputs:
        total_in = sum(vol for _, vol in inputs)
        total_out = sum(vol for _, _, vol in outputs)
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
        params = {
            key: value for key, value in dispense.items()
            if key not in ("well", "volume_ul", "stock", "source_well", "source_plate")
        }
        if is_stock:
            params["stock"] = dispense["stock"]
        else:
            params["source_well"] = dispense["source_well"]
            if source_plate_id != dest_plate_id:
                params["source_plate"] = source_plate_id
        params["target_well"] = target_well
        log.record(
            op, instrument=device, time_s=event_time_s, inputs=inputs,
            outputs=outputs, params=params, set_volume_ul=dispense["volume_ul"], loss_ul=loss_ul,
        )

    return tagged_dest, tagged_source


def _predict_duration(dispenses, well_area_mm2):
    reference = pipetting.with_pipetting(liquid_model.IDEAL)
    tip = liquid_model.Tip()
    elapsed = 0.0
    for dispense, knobs in dispenses:
        prediction = liquid_model.transfer(
            liquid_model.Reservoir(0, "water"), Well(0, 0), tip,
            dispense["volume_ul"], knobs, reference,
            well_area_mm2=well_area_mm2, event_key="cli_nominal_timing",
        )
        elapsed += prediction.elapsed_s
    return elapsed


def execute_transfer(session, device, values):
    """Execute opt-in single-channel transfer onto primary/extra plate or from flex.source -> flex.destination."""
    from .. import devices, visibility
    from ..move_checks import charge_rejected_attempt

    cell = session.workcell
    snapshot = visibility.public_snapshot(session)
    source_kind, source_ref = parse_source(
        values["source"], multi_plate=session.multi_plate, snapshot=snapshot, stock_volumes=cell.stock_volumes,
    )
    dest_view = plate_at_port(snapshot, f"{device}.destination")
    source_view = plate_by_id(snapshot, source_ref[0]) if source_kind == "cross_well" else None

    count = len(values["targets"])
    attempt = {"actions": count if session.pricing["transfer_actions"] == "dispense" else 1}
    with charge_rejected_attempt(session, attempt):
        log = active_lineage(cell)
        _require_seated_ports(
            cell.ports, device, dest_view, source_view,
            tip_mounted=cell.tip is not None, tip=values["tip"],
            sealed_fix=devices.sealed_fix(session),
            source_kind=source_kind,
            well_transfer=devices.well_transfer_allowed(session),
        )
        if source_view is not None:
            src_plate_obj = cell.plate_by_id(source_view["id"])
            dst_plate_obj = cell.plate_by_id(dest_view["id"])
            if abs(src_plate_obj.well_area_mm2 - dst_plate_obj.well_area_mm2) > 1e-9:
                _reject(
                    "CommandRejected",
                    "Source and destination plates have incompatible well geometry",
                    "use plates with matching geometry",
                    parameter="source",
                )

    dest_plate = cell.plate_by_id(dest_view["id"])
    source_plate = cell.plate_by_id(source_view["id"]) if source_view is not None else None
    params = devices.device_parameters(session, device)
    pipetting_machine = cell.pipette_machine({}).get("pipetting")
    dispenses = build_dispenses(
        values, session.settings[device], params,
        source_kind=source_kind, source_ref=source_ref,
        dest_nominal=cell.public_well_volumes_of(dest_plate.id),
        source_nominal=cell.public_well_volumes_of(source_plate.id) if source_plate is not None else None,
        stock_volumes=cell.stock_volumes,
        well_capacity_ul=dest_plate.well_capacity_ul,
        sensor=bool(pipetting_machine["lld"]) if pipetting_machine else False,
    )

    tips_needed = int(values["tip"] == "new")
    inventory_needed = count if source_kind == "stock" else 0
    session.require_budget({"tips": tips_needed, "inventory": inventory_needed})
    session.require_kernel_duration(_predict_duration(dispenses, dest_plate.well_area_mm2))
    session.charge(attempt)

    clock = cell.clock
    if clock is not None:
        cell.settle()

    # Capture complete pre-transfer snapshot for atomic rollback.
    before_dest_wells = dict(dest_plate.wells)
    before_dest_nominal = dict(cell.public_well_volumes_of(dest_plate.id))
    before_source_wells = dict(source_plate.wells) if source_plate is not None else None
    before_source_nominal = dict(cell.public_well_volumes_of(source_plate.id)) if source_plate is not None else None
    before_stocks = dict(cell.stock_volumes)
    before_actual_stocks = dict(cell.actual_stock_volumes)
    before_tip = cell.tip
    before_tips_used = cell.tips_used
    before_transfer_count = cell.transfer_count
    before_time_s = cell.time_s
    before_active_device = cell.active_device
    before_liquid_records = list(getattr(cell, "liquid_records", []))
    log_mark = log.checkpoint() if log is not None else None

    try:
        with ExitStack() as stack:
            stack.enter_context(session.synchronous_clock())
            if clock is not None and clock.content_history == "event_settled":
                stack.enter_context(clock.settled(dest_plate))
                if source_plate is not None:
                    stack.enter_context(clock.settled(source_plate))
            try:
                dest_wells = dict(dest_plate.wells)
                dest_nominal = dict(before_dest_nominal)
                source_wells = dict(source_plate.wells) if source_plate is not None else None
                source_nominal = dict(before_source_nominal) if source_plate is not None else None
                remaining = dict(before_stocks)
                actual_remaining = dict(before_actual_stocks)
                tip = before_tip
                tips_used = before_tips_used
                transfer_count = before_transfer_count
                elapsed = 0.0
                records = []

                for dispense, knobs in dispenses:
                    target_well = dispense["well"]
                    volume = dispense["volume_ul"]
                    if knobs["tip"] == "new":
                        if cell.tips_available is not None and tips_used >= cell.tips_available:
                            raise ValueError("Tip budget exhausted")
                        tips_used += 1

                    if "stock" in dispense:
                        stock_name = dispense["stock"]
                        stock = cell.stocks[stock_name]
                        source_obj = liquid_model.Reservoir(
                            stock["dye_mM"], stock.get("liquid", "water"),
                            stock.get("components", sample_state.EMPTY), stock.get("temperature_c"),
                        )
                        before_src = None
                        res_avail = actual_remaining[stock_name]
                    elif source_plate is not None:
                        src_well = dispense["source_well"]
                        before_src = source_wells.get(src_well, _EMPTY_WELL)
                        source_obj = before_src
                        res_avail = None
                    else:
                        src_well = dispense["source_well"]
                        before_src = dest_wells.get(src_well, _EMPTY_WELL)
                        source_obj = before_src
                        res_avail = None

                    machine = cell.pipette_machine(dispense)
                    before_dest = dest_wells.get(target_well, _EMPTY_WELL)
                    prior_tip = tip
                    result = liquid_model.transfer(
                        source_obj, before_dest, tip, volume, knobs, machine,
                        well_area_mm2=dest_plate.well_area_mm2, event_key=("transfer", transfer_count),
                        reservoir_available_ul=res_avail,
                    )
                    transfer_count += 1

                    if log is not None:
                        src_pid = None if "stock" in dispense else (
                            source_plate.id if source_plate is not None else dest_plate.id
                        )
                        tagged_dest, tagged_source = _record_dispense_lineage(
                            log, cell, device,
                            dest_plate_id=dest_plate.id, source_plate_id=src_pid,
                            dispense=dispense, knobs=knobs,
                            before_dest=before_dest, before_source=before_src,
                            prior_tip=prior_tip, result=result, event_time_s=before_time_s,
                        )
                    else:
                        tagged_dest, tagged_source = result.dest, result.source

                    if "stock" in dispense:
                        stock_name = dispense["stock"]
                        remaining[stock_name] -= volume
                        actual_remaining[stock_name] = max(0.0, actual_remaining[stock_name] - result.stock_drawn_ul)
                    elif source_plate is not None:
                        src_well = dispense["source_well"]
                        source_wells[src_well] = tagged_source
                        source_nominal[src_well] -= volume
                    else:
                        src_well = dispense["source_well"]
                        dest_wells[src_well] = tagged_source
                        dest_nominal[src_well] -= volume

                    dest_wells[target_well] = tagged_dest
                    dest_nominal[target_well] = dest_nominal.get(target_well, 0.0) + volume
                    tip = result.tip
                    elapsed += result.elapsed_s
                    records.append(result.record)

                # Commit all mutated state atomically; advance cell.time_s last so failed runs never split clocks.
                dest_plate.wells.clear()
                dest_plate.wells.update(dest_wells)
                cell.set_nominal_wells(dest_plate.id, dest_nominal)
                if source_plate is not None:
                    source_plate.wells.clear()
                    source_plate.wells.update(source_wells)
                    cell.set_nominal_wells(source_plate.id, source_nominal)
                cell.stock_volumes = remaining
                cell.actual_stock_volumes = actual_remaining
                cell.tip, cell.tips_used, cell.transfer_count = tip, tips_used, transfer_count
                cell.active_device = device
                cell.liquid_records = before_liquid_records + records
                cell.time_s += elapsed
            except Exception:
                if log is not None and log_mark is not None:
                    log.rollback(log_mark)
                dest_plate.wells.clear()
                dest_plate.wells.update(before_dest_wells)
                cell.set_nominal_wells(dest_plate.id, before_dest_nominal)
                if source_plate is not None:
                    source_plate.wells.clear()
                    source_plate.wells.update(before_source_wells)
                    cell.set_nominal_wells(source_plate.id, before_source_nominal)
                cell.stock_volumes = before_stocks
                cell.actual_stock_volumes = before_actual_stocks
                cell.tip = before_tip
                cell.tips_used = before_tips_used
                cell.transfer_count = before_transfer_count
                cell.active_device = before_active_device
                cell.liquid_records = before_liquid_records
                cell.time_s = before_time_s
                raise
    finally:
        session.charge({
            "tips": cell.tips_used - before_tips_used,
            "inventory": cell.transfer_count - before_transfer_count if inventory_needed else 0,
        })
    return {"transfers": count, "tip_mounted": cell.tip is not None}
