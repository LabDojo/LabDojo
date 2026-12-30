"""Shared pure-public slot resolution and dry-run carrier position projection for unified CLI routing.

Decoupled from ``labdojo.cli.core``, ``labdojo.cli.session``, ``labdojo.cli.session_build``,
``labdojo.cli.request_parse``, ``labdojo.cli.visibility``, ``labdojo.cli.unified_world``,
and ``labdojo.cli.unified_routing`` at import time (zero circular imports, strictly < 1000 lines).

Scope & S2 discipline:
- Operates strictly on deep-copied public snapshots (never touches live ``LabWorld`` or reads
  private host attributes such as ``_positions`` or ``_unconfirmed_slots``).
- Mirrors ``LabWorld.confirm_carrier_slot`` and ``WorldSlotIndex.confirm_carrier_slot`` using
  only public slot locks and public host ``positions`` telemetry:
  - Releases a confirmed carrier's own uncertain lock on non-host (bench) candidate slots and on
    host candidate slots whose public ``positions`` telemetry explicitly confirms emptiness.
  - Strictly preserves locks held by other carriers, persistent slot blocks, occupied slots,
    and unconfirmed/unobserved host slots.
  - Refuses confirmation when a host candidate publicly reports an occupant or explicitly omits
    an unconfirmed slot from ``positions``; when a host omits ``positions`` telemetry altogether,
    never assumes the host candidate is empty and keeps it unavailable pending live execution.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, NoReturn

from labdojo.simulator.device_commands import ValidationError
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.labware import Carrier
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, KBF_INERT_FORMATS, KBF_SLOT_IDS, WorldKBFAdapter
from labdojo.simulator.world_reader_adapter import READER_ASSET_ID, READER_SLOT_ID, WorldAbsorbanceReaderAdapter
from labdojo.simulator.world_slots import SlotKey

from . import unified_dsc2500_custody as _dc
from . import unified_gridion_monitor as _gm
from . import unified_hplc1260_custody as _hc
from . import unified_mya4_custody as _mc
from . import unified_shaker_custody as _sc

PublicHostObsState = Literal[
    "non_host",
    "observed_empty",
    "observed_occupied",
    "unconfirmed_host",
    "insufficient_public_info",
]


def all_known_carrier_format_names() -> frozenset[str]:
    """Collect slot formats without importing device registration or command routing."""
    from labdojo.simulator.labware import CARRIER_FORMATS, SBS_RACK_FORMATS
    from labdojo.simulator.world_analytical_family_adapter import ANALYTICAL_CARRIER_FORMATS
    from labdojo.simulator.world_biophysics_family_adapter import BIOPHYSICS_EXTRA_FORMATS
    from labdojo.simulator.world_dna_family_adapter import DNA_EXTRA_FORMATS
    from labdojo.simulator.world_gridion_adapter import GRIDION_FLOW_CELL_FORMAT_NAME
    from labdojo.simulator.world_synthesis_family_adapter import SYNTHESIS_CARRIER_FORMATS
    from labdojo.simulator.world_workcell_station_adapters import PHASE3A_EXTRA_FORMATS

    return (
        frozenset(CARRIER_FORMATS)
        | frozenset(SBS_RACK_FORMATS)
        | frozenset(ANALYTICAL_CARRIER_FORMATS)
        | frozenset(SYNTHESIS_CARRIER_FORMATS)
        | frozenset(PHASE3A_EXTRA_FORMATS)
        | frozenset(BIOPHYSICS_EXTRA_FORMATS)
        | frozenset(DNA_EXTRA_FORMATS)
        | frozenset((GRIDION_FLOW_CELL_FORMAT_NAME,))
    )


def allowed_empty_carrier_formats(
    base_formats: frozenset[str],
    *,
    allow_vial_2ml: bool = False,
    allow_mya_10ml: bool = False,
    allow_tzero_pan: bool = False,
    allow_full_families: bool = False,
) -> frozenset[str]:
    """Return permitted carrier formats combining opted-in custody and full-family formats."""
    fmts = _hc.allowed_empty_carrier_formats(base_formats, allow_vial_2ml)
    fmts = _mc.allowed_empty_carrier_formats(fmts, allow_mya_10ml)
    fmts = _dc.allowed_empty_carrier_formats(fmts, allow_tzero_pan)
    if allow_full_families:
        fmts = fmts | all_known_carrier_format_names()
    return fmts


def device_slot_formats(asset: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(valid_slot_ids, accepted_formats)`` for a supported unified device asset."""
    if asset == READER_ASSET_ID:
        return (READER_SLOT_ID,), ("microplate_96",)
    if asset == _sc.SHAKER_ASSET_ID:
        return (_sc.SHAKER_SLOT_ID,), _sc.SHAKER_ACCEPTED_FORMATS
    if asset == _gm.GRIDION_ASSET_ID:
        return _gm.GRIDION_SLOT_IDS, _gm.GRIDION_ACCEPTED_FORMATS
    if asset == _hc.HPLC1260_ASSET_ID:
        return _hc.HPLC1260_SLOT_IDS, _hc.HPLC1260_ACCEPTED_FORMATS
    if asset == _mc.MYA4_ASSET_ID:
        return _mc.MYA4_SLOT_IDS, _mc.MYA4_ACCEPTED_FORMATS
    if asset == _dc.DSC2500_ASSET_ID:
        return _dc.DSC2500_SLOT_IDS, _dc.DSC2500_ACCEPTED_FORMATS
    if asset == KBF_ASSET_ID:
        return KBF_SLOT_IDS, KBF_INERT_FORMATS
    raise KeyError(f"Unsupported unified device asset {asset!r}")


def build_unified_empty_carrier(
    carrier_id: str,
    fmt: str,
    *,
    seal: str | None,
    label: str,
    public_meta: Mapping[str, Any],
    opt_kw: Mapping[str, Any],
) -> Carrier:
    """Construct an empty unified ``Carrier``, routing opted-in pan/vessel/vial formats cleanly."""
    if fmt in _dc.DSC2500_ACCEPTED_FORMATS:
        return _dc.build_dsc2500_empty_carrier(
            carrier_id,
            fmt,
            seal=seal,
            label=label,
            public_meta=public_meta,
        )
    if fmt in _mc.MYA4_ACCEPTED_FORMATS:
        return _mc.build_mya4_empty_carrier(
            carrier_id,
            fmt,
            seal=seal,
            label=label,
            public_meta=public_meta,
        )
    return _hc.build_empty_carrier(
        carrier_id,
        fmt,
        seal=seal,
        label=label,
        public_meta=public_meta,
        opt_kw=opt_kw,
    )


def seat_unified_empty_carrier(
    world: LabWorld,
    adapters: Mapping[str, Any],
    carrier: Carrier,
    slot_key: SlotKey,
) -> None:
    """Seat an initial ``t = 0`` empty carrier while preserving closed-access initial device states."""
    target = adapters.get(slot_key[0])
    if isinstance(target, WorldAbsorbanceReaderAdapter):
        target.open_tray()
        try:
            world.register_carrier(carrier, slot_key)
        finally:
            target.close_tray()
    elif isinstance(target, _dc.WorldDSC2500Adapter):
        target.open_cell_lid()
        try:
            world.register_carrier(carrier, slot_key)
        finally:
            target.close_cell_lid()
    elif isinstance(target, WorldKBFAdapter):
        if target.official_ops:
            target.set_door_fractions(outer_open_fraction=1.0, glass_open_fraction=1.0)
        try:
            world.register_carrier(carrier, slot_key)
            if world.slot_status(slot_key).uncertain_carrier == carrier.id:
                world.confirm_carrier_slot(carrier.id, slot_key)
        finally:
            if target.official_ops:
                target.set_door_fractions(outer_open_fraction=0.0, glass_open_fraction=0.0)
    else:
        world.register_carrier(carrier, slot_key)


def parse_slot_key(
    raw_slot: Any,
    *,
    label: str,
    port_to_slot: Mapping[str, SlotKey] | None,
    req_str: Callable[[object, str], str],
    fail: Callable[..., NoReturn],
) -> tuple[SlotKey, str | None]:
    """Parse a layout or carrier slot specifier into ``((owner, slot_id), alias_or_none)``."""
    if isinstance(raw_slot, str):
        text = req_str(raw_slot, label)
        if port_to_slot is not None and text in port_to_slot:
            return port_to_slot[text], text
        if "." in text:
            owner, slot_id = text.split(".", 1)
            return (req_str(owner, f"{label} owner"), req_str(slot_id, f"{label} slot_id")), text
        return (text, "default"), text
    if isinstance(raw_slot, (list, tuple)) and len(raw_slot) == 2:
        return (req_str(raw_slot[0], f"{label}[0]"), req_str(raw_slot[1], f"{label}[1]")), None
    fail("InvalidSlot", f"{label} must be a port_id string, 'owner.slot', or [owner, slot_id] pair, got {raw_slot!r}")


def parse_layout_ports(
    pairs: Sequence[tuple[str, Mapping[str, Any]]],
    devices_by_id: Mapping[str, Any],
    *,
    base_formats: frozenset[str],
    allow_vial_2ml: bool,
    allow_mya_10ml: bool,
    allow_tzero_pan: bool = False,
    allow_full_families: bool = False,
    req_str: Callable[[object, str], str],
    fail: Callable[..., NoReturn],
    port_spec_cls: Callable[..., Any],
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Validate layout bench and device port definitions against supported unified assets and formats."""
    allowed_fmts = allowed_empty_carrier_formats(
        base_formats,
        allow_vial_2ml=allow_vial_2ml,
        allow_mya_10ml=allow_mya_10ml,
        allow_tzero_pan=allow_tzero_pan,
        allow_full_families=allow_full_families,
    )
    bench_ports: list[Any] = []
    device_ports: list[Any] = []
    seen_slots: dict[SlotKey, str] = {}
    for port_id, cfg in pairs:
        if "capacity" in cfg and (type(cfg["capacity"]) is not int or cfg["capacity"] != 1):
            fail("InvalidSlot", f"ports.{port_id}.capacity must be 1, got {cfg['capacity']!r}")
        label = str(cfg.get("label", "")) if cfg.get("label") is not None else ""
        owner_dev = cfg.get("device")
        if owner_dev is not None:
            dev_id = req_str(owner_dev, f"ports.{port_id}.device")
            if dev_id not in devices_by_id:
                fail("UnknownDevice", f"ports.{port_id} references unknown device {dev_id!r}")
            dev_spec = devices_by_id[dev_id]
            slot_id = req_str(cfg.get("slot_id", cfg.get("asset_port")), f"ports.{port_id}.asset_port")
            if dev_spec.asset == _gm.GRIDION_ASSET_ID and not allow_full_families:
                acc = _gm.validate_gridion_port_config(port_id, dev_id, slot_id, cfg, fail)
            elif allow_full_families:
                if "accepts" in cfg:
                    raw_acc = cfg["accepts"]
                    if not isinstance(raw_acc, list) or not raw_acc:
                        fail("InvalidSlot", f"ports.{port_id}.accepts must be a non-empty list")
                    acc = tuple(req_str(f, f"ports.{port_id}.accepts") for f in raw_acc)
                    bad = [f for f in acc if f not in allowed_fmts]
                    if bad:
                        fail("UnsupportedCarrierFormat", f"ports.{port_id}.accepts includes unsupported formats {bad!r}")
                else:
                    acc = ()
            else:
                valid_slots, exp_acc = device_slot_formats(dev_spec.asset)
                if slot_id not in valid_slots:
                    fail("InvalidSlot", f"ports.{port_id} slot {slot_id!r} does not exist on {dev_id!r} ({dev_spec.asset})")
                if "accepts" in cfg:
                    raw_acc = cfg["accepts"]
                    if not isinstance(raw_acc, list) or not raw_acc:
                        fail("InvalidSlot", f"ports.{port_id}.accepts must be a non-empty list")
                    acc = tuple(req_str(f, f"ports.{port_id}.accepts") for f in raw_acc)
                    if len(set(acc)) != len(acc):
                        fail("InvalidSlot", f"ports.{port_id}.accepts contains duplicate formats: {acc!r}")
                    if any(f not in exp_acc for f in acc):
                        fail("DeviceCapabilityMismatch", f"ports.{port_id}.accepts {acc!r} conflicts with {dev_spec.asset} formats {exp_acc!r}")
                else:
                    acc = exp_acc
            slot_key = (dev_id, slot_id)
            if slot_key in seen_slots:
                fail("DuplicateSlot", f"Duplicate slot {slot_key!r} declared by {seen_slots[slot_key]!r} and {port_id!r}")
            seen_slots[slot_key] = port_id
            device_ports.append(port_spec_cls(port_id, slot_key, dev_id, slot_id, acc, label))
            continue

        slot_key, _ = parse_slot_key(
            cfg.get("slot", port_id),
            label=f"ports.{port_id}",
            port_to_slot=None,
            req_str=req_str,
            fail=fail,
        )
        if slot_key[0] in devices_by_id:
            fail("DuplicateSlot", f"Bench port {port_id!r} owner {slot_key[0]!r} collides with declared device ID")
        if slot_key in seen_slots:
            fail("DuplicateSlot", f"Duplicate slot {slot_key!r} declared by {seen_slots[slot_key]!r} and {port_id!r}")
        seen_slots[slot_key] = port_id
        raw_acc = cfg.get("accepts")
        if raw_acc is None:
            acc = tuple(sorted(allowed_fmts))
        else:
            if not isinstance(raw_acc, list) or not raw_acc:
                fail("InvalidSlot", f"ports.{port_id}.accepts must be a non-empty list")
            acc = tuple(req_str(f, f"ports.{port_id}.accepts") for f in raw_acc)
            if len(set(acc)) != len(acc):
                fail("InvalidSlot", f"ports.{port_id}.accepts contains duplicate formats: {acc!r}")
            bad = [f for f in acc if f not in allowed_fmts]
            if bad:
                fail("UnsupportedCarrierFormat", f"ports.{port_id}.accepts includes unsupported formats {bad!r}")
        bench_ports.append(port_spec_cls(port_id, slot_key, None, None, acc, label))
    return tuple(bench_ports), tuple(device_ports)


def parse_empty_carriers(
    public: Mapping[str, Any],
    devices_by_id: Mapping[str, Any],
    bench_ports: Sequence[Any],
    device_ports: Sequence[Any],
    *,
    base_formats: frozenset[str],
    forbidden_sample_keys: frozenset[str],
    allow_vial_2ml: bool,
    allow_mya_10ml: bool,
    allow_tzero_pan: bool = False,
    allow_full_families: bool = False,
    iter_named_entries: Callable[..., list[tuple[str, Mapping[str, Any]]]],
    req_str: Callable[[object, str], str],
    fail: Callable[..., NoReturn],
    freeze_value: Callable[[Any], Any],
    carrier_spec_cls: Callable[..., Any],
) -> tuple[Any, ...]:
    """Validate carrier declarations and initial slot placements against unified ports and formats."""
    for key in ("stocks", "initial_wells"):
        val = public.get(key)
        if val is not None and (not isinstance(val, Mapping) or len(val) > 0):
            fail("UnsupportedSampleContent", f"Empty-carrier unified builder requires empty [public].{key}")

    allowed_fmts = allowed_empty_carrier_formats(
        base_formats,
        allow_vial_2ml=allow_vial_2ml,
        allow_mya_10ml=allow_mya_10ml,
        allow_tzero_pan=allow_tzero_pan,
        allow_full_families=allow_full_families,
    )
    port_to_slot: dict[str, SlotKey] = {p.port_id: p.slot_key for p in (*bench_ports, *device_ports)}
    slot_accepts: dict[SlotKey, tuple[str, ...]] = {p.slot_key: p.accepts for p in (*bench_ports, *device_ports)}
    if not allow_full_families:
        for dev in devices_by_id.values():
            sids, fmts = device_slot_formats(dev.asset)
            for sid in sids:
                slot_accepts.setdefault((dev.device_id, sid), fmts)
                port_to_slot.setdefault(f"{dev.device_id}.{sid}", (dev.device_id, sid))

    raw_entries: list[tuple[str, Mapping[str, Any], Any]] = []
    if "carriers" in public:
        if "plate" in public or "extra_plates" in public:
            fail("InvalidConfig", "Declare carriers via [public.carriers] or [public.plate], not both")
        for cid, cfg in iter_named_entries(public["carriers"], section="public.carriers", dup_error_id="DuplicateCarrierId"):
            if "slot" not in cfg and "port" not in cfg:
                fail("MissingConfig", f"public.carriers.{cid} must declare 'slot' or 'port'")
            raw_entries.append((cid, cfg, cfg.get("slot", cfg.get("port"))))
    else:
        if "plate" in public:
            plate_cfg = public["plate"]
            if not isinstance(plate_cfg, Mapping):
                fail("InvalidConfig", "public.plate must be a table")
            cid = req_str(plate_cfg.get("id"), "public.plate.id")
            if "start_port" not in public and "slot" not in plate_cfg:
                fail("MissingConfig", "public.plate requires public.start_port or public.plate.slot")
            raw_entries.append((cid, plate_cfg, plate_cfg.get("slot", public.get("start_port"))))
        if "extra_plates" in public:
            extras = public["extra_plates"]
            if not isinstance(extras, list):
                fail("InvalidConfig", "public.extra_plates must be a list of tables")
            for idx, item in enumerate(extras):
                if not isinstance(item, Mapping):
                    fail("InvalidConfig", f"public.extra_plates[{idx}] must be a table")
                cid = req_str(item.get("id"), f"public.extra_plates[{idx}].id")
                target = item.get("slot", item.get("port"))
                if target is None:
                    fail("MissingConfig", f"public.extra_plates[{idx}] requires 'slot' or 'port'")
                raw_entries.append((cid, item, target))

    carriers: list[Any] = []
    seen_cids: set[str] = set()
    occupied_slots: dict[SlotKey, str] = {}
    for cid, cfg, raw_target in raw_entries:
        if cid in seen_cids:
            fail("DuplicateCarrierId", f"Duplicate carrier id: {cid!r}")
        seen_cids.add(cid)
        bad_sample = sorted(k for k in cfg if k in forbidden_sample_keys and cfg[k])
        if bad_sample:
            fail("UnsupportedSampleContent", f"Carrier {cid!r} declares non-empty sample keys {bad_sample!r}")
        fmt = req_str(cfg.get("format"), f"carrier.{cid}.format")
        if fmt not in allowed_fmts:
            fail("UnsupportedCarrierFormat", f"Carrier {cid!r} format {fmt!r} unsupported; expected {sorted(allowed_fmts)}")
        slot_key, port_id = parse_slot_key(
            raw_target,
            label=f"carrier.{cid}.slot",
            port_to_slot=port_to_slot,
            req_str=req_str,
            fail=fail,
        )
        if slot_key not in slot_accepts:
            if not (allow_full_families and slot_key[0] in devices_by_id):
                fail("UnknownSlot", f"Carrier {cid!r} references undeclared slot {slot_key!r}")
        elif (not allow_full_families or slot_accepts[slot_key]) and fmt not in slot_accepts[slot_key]:
            fail("WrongFormat", f"Slot {slot_key!r} accepts {slot_accepts[slot_key]!r}, not carrier {cid!r} format {fmt!r}")
        if slot_key in occupied_slots:
            fail("SlotOccupied", f"Duplicate placement at slot {slot_key!r}: {occupied_slots[slot_key]!r} and {cid!r}")
        occupied_slots[slot_key] = cid
        sealed = cfg.get("sealed")
        if sealed is not None and type(sealed) is not bool:
            fail("InvalidConfig", f"carrier.{cid}.sealed must be a boolean")
        pmeta = cfg.get("public_meta", {})
        if not isinstance(pmeta, Mapping):
            fail("InvalidConfig", f"carrier.{cid}.public_meta must be a table")
        label = str(cfg.get("label", "")) if cfg.get("label") is not None else ""
        carriers.append(carrier_spec_cls(cid, fmt, slot_key, port_id, label, sealed, freeze_value(dict(pmeta))))
    return tuple(carriers)


def resolve_slot_port(
    slots: Mapping[str, Mapping[str, Any]],
    raw_target: str,
    parameter: str,
) -> tuple[str, tuple[str, str]]:
    """Resolve a public port ID or ``owner.slot_id`` alias against snapshot ``slots``."""
    if raw_target in slots:
        sk = slots[raw_target]["slot"]
        return raw_target, (sk[0], sk[1])
    if "." in raw_target:
        owner, sid = raw_target.split(".", 1)
        for pid, sview in slots.items():
            if sview["owner"] == owner and sview["slot_id"] == sid:
                return pid, (owner, sid)
    raise ValidationError(
        parameter,
        f"Unknown slot or port {raw_target!r}",
        "use a known port_id from list --kind slots",
    )


def find_slot_port(
    slots: Mapping[str, Mapping[str, Any]],
    slot_pair: Sequence[str],
) -> str | None:
    """Locate the public port key in ``slots`` matching ``[owner, slot_id]``."""
    if len(slot_pair) != 2:
        return None
    owner, sid = slot_pair[0], slot_pair[1]
    for pid, sview in slots.items():
        if sview["owner"] == owner and sview["slot_id"] == sid:
            return pid
    return None


def sync_slot_availability(slot_view: dict[str, Any]) -> None:
    """Recompute public ``confirmed`` and ``available`` flags from occupancy, lock, and block state."""
    slot_view["confirmed"] = (slot_view["uncertain_carrier"] is None and not slot_view["blocked"])
    slot_view["available"] = (
        slot_view["occupant"] is None
        and slot_view["uncertain_carrier"] is None
        and not slot_view["blocked"]
    )


def sync_dry_kbf_tray_state(state: Mapping[str, Any], slot_view: Mapping[str, Any]) -> None:
    """Keep dry-run KBF ``public_state['tray']`` aligned with updated ``public_state['positions']``."""
    dev = state["devices"].get(slot_view["owner"])
    if dev is None:
        return
    ps = dev.get("public_state")
    if isinstance(ps, dict) and isinstance(ps.get("tray"), dict) and isinstance(ps.get("positions"), dict):
        ps["tray"] = {sid: occ for sid, occ in ps["positions"].items() if occ is not None}


def public_slots(world, view, adapters, slot_to_port, bench_accepts, base_formats, **options):
    """Present the installed ports independently of their mutable site bindings."""
    default_bench = sorted(allowed_empty_carrier_formats(base_formats, **options))
    result = {}
    for key in sorted(world.slot_keys()):
        owner, sid = key
        slot = view["slots"][owner][sid]
        cap = world.slot_capability(key)
        formats = cap.accepted_formats if cap is not None else bench_accepts.get(key, default_bench)
        port = slot_to_port.get(key, f"{owner}.{sid}")
        result[port] = {
            "slot": [owner, sid], "port_id": port,
            "available": bool(slot["available"]), "occupant": slot["occupant"],
            "accepts": _gm.slot_public_accepts(owner, adapters, list(formats)),
        }
    return result


def public_host_slot_observation(
    state: Mapping[str, Any],
    slot_view: Mapping[str, Any],
) -> tuple[bool, PublicHostObsState, str | None]:
    """Observe a slot strictly from public snapshot telemetry (never reads private host state).

    Returns ``(is_host, obs_state, occupant)``:
    - Non-host (bench) slot: ``(False, "non_host", None)``.
    - Host exposing ``public_state["positions"]`` with ``slot_id: None``: ``(True, "observed_empty", None)``.
    - Host exposing ``public_state["positions"]`` with ``slot_id: cid``: ``(True, "observed_occupied", cid)``.
    - Host exposing ``public_state["positions"]`` that omits ``slot_id`` (explicitly unconfirmed host slot,
      e.g., KBF unconfirmed positions): ``(True, "unconfirmed_host", None)``.
    - Host without a ``public_state["positions"]`` mapping: ``(True, "insufficient_public_info", None)``.
    """
    owner = slot_view["owner"]
    if owner not in state["devices"]:
        return False, "non_host", None
    ps = state["devices"][owner].get("public_state")
    if not isinstance(ps, Mapping) or "positions" not in ps:
        return True, "insufficient_public_info", None
    raw_positions = ps["positions"]
    if not isinstance(raw_positions, Mapping):
        return True, "insufficient_public_info", None
    slot_id = slot_view["slot_id"]
    if slot_id not in raw_positions:
        return True, "unconfirmed_host", None
    raw_val = raw_positions[slot_id]
    if raw_val is None:
        return True, "observed_empty", None
    if isinstance(raw_val, str) and raw_val:
        return True, "observed_occupied", raw_val
    if isinstance(raw_val, Mapping):
        occ = raw_val.get("carrier_id") or raw_val.get("id")
        if isinstance(occ, str) and occ:
            return True, "observed_occupied", occ
    return True, "unconfirmed_host", None


def dry_apply_confirm_carrier_slot(
    proj: Any,
    cid: str,
    pid: str,
    target_slot: tuple[str, str],
    *,
    exec_error: Callable[[str, str, str | None], Exception],
) -> dict[str, Any]:
    """Pure-public dry-run projection for ``world confirm_carrier_slot``.

    Mirrors ``LabWorld.confirm_carrier_slot`` and ``WorldSlotIndex.confirm_carrier_slot``
    without mutating live state or reading private host internals.
    """
    state = proj.state
    carrier, dst = state["carriers"][cid], state["slots"][pid]
    if carrier["state"] != "uncertain":
        raise exec_error(
            "CommandRejected",
            f"Carrier {cid!r} is in state {carrier['state']!r}, not 'uncertain'",
            "confirm_carrier_slot applies only to uncertain carriers",
        )

    # 1. Target slot availability & lock checks (matching WorldSlotIndex._require_slot_free).
    if dst["occupant"] is not None:
        raise exec_error(
            "PositionOccupied",
            f"Slot {pid!r} already holds carrier {dst['occupant']!r}",
            f"move carrier {dst['occupant']} off {pid} first",
        )
    if dst["uncertain_carrier"] is not None and dst["uncertain_carrier"] != cid:
        holder = dst["uncertain_carrier"]
        raise exec_error(
            "PositionOccupied",
            f"Slot {pid!r} is held pending placement confirmation for carrier {holder!r}",
            f"confirm carrier {holder} placement before reusing {pid}",
        )
    if dst["blocked"]:
        raise exec_error(
            "PositionOccupied",
            f"Slot {pid!r} is blocked by an unresolved host occupancy or recovery fault",
            f"clear {pid} and confirm it empty before reusing it",
        )

    prior_candidates = [list(s) for s in carrier["candidate_slots"]]
    target_pair = list(target_slot)
    if prior_candidates and target_pair not in prior_candidates:
        raise exec_error(
            "CommandRejected",
            f"Slot {pid!r} is not a candidate slot for uncertain carrier {cid!r}",
            "confirm at one of candidate_slots",
        )

    # 2. Verify all OTHER candidate slots to be released against LabWorld host observation rules.
    releasable_pids: list[str] = []
    for held_pair in prior_candidates:
        if held_pair == target_pair:
            continue
        held_pid = find_slot_port(state["slots"], held_pair)
        if held_pid is None:
            continue
        held_sv = state["slots"][held_pid]
        is_host, obs_state, obs_occ = public_host_slot_observation(state, held_sv)
        if not is_host:
            releasable_pids.append(held_pid)
        elif obs_state == "observed_empty":
            releasable_pids.append(held_pid)
        elif obs_state == "observed_occupied":
            if obs_occ == cid:
                raise exec_error(
                    "CommandRejected",
                    f"Host {held_pid!r} still reports carrier {cid!r}; confirm at {held_pid!r} or clear that slot first",
                    f"confirm {cid} at {held_pid} or clear the stuck host slot",
                )
            raise exec_error(
                "PositionOccupied",
                f"Host {held_pid!r} still reports another occupant and cannot be released while confirming carrier {cid!r}",
                f"clear or reconcile {held_pid} before confirming {cid} at {pid}",
            )
        elif obs_state == "unconfirmed_host":
            raise exec_error(
                "CommandRejected",
                f"Host {held_pid!r} cannot be verified empty before releasing lock for carrier {cid!r}",
                f"restore observation on {held_pid} and verify it is empty before confirming {cid}",
            )
        # obs_state == "insufficient_public_info":
        # Public snapshot lacks host positions telemetry; never assume empty, keep held_pid
        # locked/unavailable in projection pending live verification.

    # 3. Verify target slot host observation and load guards (matching LabWorld.confirm_carrier_slot).
    dst_is_host, dst_obs_state, dst_obs_occ = public_host_slot_observation(state, dst)
    if dst_is_host:
        if dst_obs_state == "unconfirmed_host":
            raise exec_error(
                "CommandRejected",
                f"Host {pid!r} cannot be observed while confirming carrier {cid!r}",
                f"restore observation on {pid} before confirming {cid}",
            )
        if dst_obs_state == "insufficient_public_info":
            raise exec_error(
                "CommandRejected",
                f"Public host observation for {pid!r} is unavailable in dry-run",
                f"run live confirm_carrier_slot to verify {pid}",
            )
        if dst_obs_state == "observed_occupied":
            if dst_obs_occ != cid:
                raise exec_error(
                    "PositionOccupied",
                    f"Host {pid!r} already holds another occupant",
                    "clear the host slot or choose another slot",
                )
            if carrier["format"] not in dst["accepts"]:
                raise exec_error(
                    "WrongFormat",
                    f"Slot {pid!r} does not accept {carrier['format']!r}",
                    "choose a compatible slot",
                )
        else:
            # dst_obs_state == "observed_empty": live confirmation will run load guard and host.place().
            dev = state["devices"][dst["owner"]]
            dev_state = dev.get("state", "idle")
            allow_running = bool(dev.get("public_state", {}).get("allow_while_running", False))
            if dev_state == "faulted":
                raise exec_error(
                    "DeviceFaulted",
                    f"Device {dst['owner']!r} is faulted and cannot confirm placement at {pid!r}",
                    f"recover {dst['owner']} before confirming",
                )
            if dev_state == "running" and not allow_running:
                raise exec_error(
                    "DeviceBusy",
                    f"Device {dst['owner']!r} is running and cannot confirm placement at {pid!r}",
                    f"wait for {dst['owner']} before confirming",
                )
            if dst["require_access_open"] and not dst["access_open"]:
                raise exec_error(
                    "DoorClosed",
                    f"Target slot {pid!r} access is closed",
                    "open device access before confirming",
                )
            if carrier["format"] not in dst["accepts"]:
                raise exec_error(
                    "WrongFormat",
                    f"Slot {pid!r} does not accept {carrier['format']!r}",
                    "choose a compatible slot",
                )
    else:
        if carrier["format"] not in dst["accepts"]:
            raise exec_error(
                "WrongFormat",
                f"Slot {pid!r} does not accept {carrier['format']!r}",
                "choose a compatible slot",
            )

    # 4. Commit projected slot releases and confirmed carrier placement.
    for held_pid in releasable_pids:
        held_sv = state["slots"][held_pid]
        if held_sv["uncertain_carrier"] == cid:
            held_sv["uncertain_carrier"] = None
        sync_slot_availability(held_sv)

    carrier.update(
        slot=target_pair,
        port_id=pid,
        state="occupied",
        confirmed=True,
        uncertain=False,
        candidate_slots=[],
        requires_manual_position_confirmation=bool(dst["requires_manual_position_confirmation"]),
    )
    dst["occupant"] = cid
    if dst["uncertain_carrier"] == cid:
        dst["uncertain_carrier"] = None
    sync_slot_availability(dst)
    _sc.sync_dry_device_plate_state(state, dst, cid, carrier)
    _hc.sync_dry_hplc_slot_state(state, dst, cid)
    _mc.sync_dry_mya4_slot_state(state, dst, cid)
    _dc.sync_dry_dsc2500_slot_state(state, dst, cid)
    sync_dry_kbf_tray_state(state, dst)
    state["locations"][cid] = {"slot": target_pair, "port_id": pid}
    return {
        "carrier": cid,
        "format": carrier["format"],
        "slot": target_pair,
        "port_id": pid,
        "confirmed": True,
        "state": "occupied",
    }


def dry_apply_move_carrier(
    proj: Any,
    cid: str,
    pid: str,
    target_slot: tuple[str, str],
    *,
    exec_error: Callable[[str, str, str | None], Exception],
    check_device_idle: Callable[[Any, str, str], None] | None = None,
) -> dict[str, Any]:
    """Pure-public dry-run projection for ``world move_carrier``."""
    state = proj.state
    carrier, dst = state["carriers"][cid], state["slots"][pid]
    if carrier["uncertain"] or carrier["port_id"] is None:
        raise exec_error("CommandRejected", f"Carrier {cid!r} is uncertain", "call world confirm_carrier_slot first")
    src_pid = carrier["port_id"]
    src = state["slots"][src_pid]
    if src_pid == pid:
        raise exec_error("CommandRejected", f"Carrier {cid!r} is already seated at {pid!r}", "choose a different target slot")
    if dst["blocked"]:
        raise exec_error(
            "PositionOccupied",
            f"Slot {pid!r} is blocked by an unresolved host occupancy or recovery fault",
            f"clear {pid} and confirm it empty before reusing it",
        )
    if not dst["available"]:
        raise exec_error("PositionOccupied", f"Slot {pid!r} is already occupied", "choose a free slot")
    if check_device_idle is not None:
        check_device_idle(proj, src["owner"], "unload")
        check_device_idle(proj, dst["owner"], "load")
    if src["require_access_open"] and not src["access_open"]:
        raise exec_error("DoorClosed", f"Source slot {src_pid!r} access is closed", "open source tray/door first")
    if dst["require_access_open"] and not dst["access_open"]:
        raise exec_error("DoorClosed", f"Target slot {pid!r} access is closed", "open target tray/door first")
    if carrier["format"] not in dst["accepts"]:
        raise exec_error(
            "WrongFormat",
            f"Slot {pid!r} accepts {dst['accepts']!r}, not {carrier['format']!r}",
            "choose a compatible slot",
        )

    src["occupant"], dst["occupant"] = None, cid
    sync_slot_availability(src)
    sync_slot_availability(dst)
    _sc.sync_dry_device_plate_state(state, src, None)
    _sc.sync_dry_device_plate_state(state, dst, cid, carrier)
    _hc.sync_dry_hplc_move(state, src, dst, cid)
    _mc.sync_dry_mya4_move(state, src, dst, cid)
    _dc.sync_dry_dsc2500_move(state, src, dst, cid)
    sync_dry_kbf_tray_state(state, src)
    sync_dry_kbf_tray_state(state, dst)
    carrier.update(
        slot=list(target_slot),
        port_id=pid,
        requires_manual_position_confirmation=bool(dst["requires_manual_position_confirmation"]),
    )
    state["locations"][cid] = {"slot": list(target_slot), "port_id": pid}
    return {
        "carrier": cid,
        "format": carrier["format"],
        "from_slot": list(src["slot"]),
        "from_port": src_pid,
        "to_slot": list(target_slot),
        "to_port": pid,
        "confirmed": carrier["confirmed"],
        "requires_manual_position_confirmation": carrier["requires_manual_position_confirmation"],
    }


__all__ = [
    "PublicHostObsState",
    "allowed_empty_carrier_formats",
    "build_unified_empty_carrier",
    "device_slot_formats",
    "dry_apply_confirm_carrier_slot",
    "dry_apply_move_carrier",
    "find_slot_port",
    "parse_empty_carriers",
    "parse_layout_ports",
    "parse_slot_key",
    "public_host_slot_observation",
    "resolve_slot_port",
    "seat_unified_empty_carrier",
    "sync_dry_kbf_tray_state",
    "sync_slot_availability",
]
