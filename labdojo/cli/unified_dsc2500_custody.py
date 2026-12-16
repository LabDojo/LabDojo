"""Opt-in Phase 3E formal ``ta_dsc2500`` manual empty-pan custody on ``LabWorld``.

Enabled strictly via ``[public].dsc2500_empty_custody = true`` on a unified ``LabWorld``
scenario declaring at least one ``ta_dsc2500`` device in ``official_ops`` mode. Default,
disabled, legacy, and existing unified scenarios without this switch stay byte-identical
and continue rejecting ``ta_dsc2500`` and ``tzero_hermetic_pan``.

Narrow manual custody-only scope inside ``official_ops``:
- Reuses ``WorldDSC2500Adapter`` in manual 2-seat mode (``enable_tray=False``) across
  ``("sample_cell", "reference_cell")`` for synthetic empty ``tzero_hermetic_pan`` only.
- Exposes only confirmed custody (``confirmed_positions``, ``occupied_positions``,
  ``cell``), pending confirmation state (``pending_confirmation_slots``), furnace lid
  state (``cell_lid_open``), lifecycle ``state``, shared clock, simulated lid controls
  (``open_cell_lid``, ``close_cell_lid``), managed ``world move_carrier``, and existing
  safe ``world confirm_carrier_slot`` entrypoints.
- Distinguishes furnace lid interlock (``DoorClosed``) from opaque-host pending
  confirmation locks (``PositionOccupied`` / ``CommandRejected``), never exposing private
  physical occupancy (``positions`` / ``physical_positions``) and never treating an
  unobserved host slot as empty.
- Strictly refuses autosampler tray slots (``"1"``..``"54"``), ``enable_tray``, motion
  trajectories, thermal/temperature/heat-flow/purge/equilibrate/standby/run_sequence
  actions, ``set``, ``recover``, jobs, samples, liquids, analysis, or real hardware with
  zero clock, budget, or custody side effects.
- Decoupled from ``core.py``, ``session.py``, ``session_build.py``, ``unified_world.py``,
  ``unified_routing.py``, and ``unified_world_positions.py`` at import time.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import lru_cache
from typing import Any, NoReturn

from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, ValidationError
from labdojo.simulator.lab_world import DeviceFault, LabWorld, SlotCapability, SlotError
from labdojo.simulator.labware import Carrier
from labdojo.simulator.world_dsc2500_adapter import (
    DSC2500_ACCEPTED_FORMATS,
    DSC2500_ACCESS_FIELD,
    DSC2500_ASSET_ID,
    DSC2500_CELL_SLOTS,
    WorldDSC2500Adapter,
    attach_dsc2500_to_world,
    load_dsc2500_asset,
)

from .errors import StationFault, UnsupportedAction


def _exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)


DSC2500_FAMILY: str = "biophysics"
DSC2500_HANDOFF_MODE: str = "manual_furnace_cells"
DSC2500_SLOT_IDS: tuple[str, ...] = DSC2500_CELL_SLOTS
DSC2500_SLOT_COUNT: int = len(DSC2500_SLOT_IDS)
DSC2500_CALL_ACTIONS: tuple[str, ...] = ("close_cell_lid", "open_cell_lid")
DSC2500_HIDDEN_KEYS: frozenset[str] = frozenset(("hidden_meta",))


@lru_cache(maxsize=1)
def _verify_dsc2500_catalog() -> str:
    """Confirm ``ta_dsc2500`` exists in ``biophysics_assets.toml`` accepting ``tzero_hermetic_pan``."""
    entry = load_dsc2500_asset(DSC2500_ASSET_ID)
    tray = entry.get("ports", {}).get("tray", {})
    accepts = tuple(tray.get("accepts", ()))
    if not all(fmt in accepts for fmt in DSC2500_ACCEPTED_FORMATS):
        raise ValueError(f"Unexpected DSC2500 accepted formats: {accepts!r}")
    return DSC2500_ASSET_ID


def dsc2500_custody_capabilities() -> tuple[str, ...]:
    """Return strictly empty operational capabilities in narrow manual custody-only mode."""
    _verify_dsc2500_catalog()
    return ()


def dsc2500_custody_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``dsc2500_empty_custody``."""
    if isinstance(source, Mapping):
        return bool(source.get("dsc2500_empty_custody", False))
    us = getattr(source, "unified_session", source)
    return bool(getattr(us, "dsc2500_empty_custody", False))


def allowed_empty_carrier_formats(base_formats: frozenset[str], allow_tzero_pan: bool) -> frozenset[str]:
    """Return permitted empty-carrier formats, adding ``tzero_hermetic_pan`` only when opted in."""
    if allow_tzero_pan:
        return base_formats | frozenset(DSC2500_ACCEPTED_FORMATS)
    return base_formats


def build_dsc2500_empty_carrier(
    carrier_id: str,
    fmt: str,
    *,
    seal: str | None,
    label: str,
    public_meta: Mapping[str, Any],
) -> Carrier:
    """Construct an empty ``tzero_hermetic_pan`` ``Carrier`` with catalog biophysics defaults."""
    if fmt not in DSC2500_ACCEPTED_FORMATS:
        raise ValueError(f"Phase 3E DSC2500 formal custody supports only {DSC2500_ACCEPTED_FORMATS}, got {fmt!r}")
    return Carrier.from_format(
        carrier_id,
        fmt,
        family=DSC2500_FAMILY,
        seal=seal,
        label=label,
        public_meta=public_meta,
    )


def validate_dsc2500_device_config(
    dev_id: str,
    cfg: Mapping[str, Any],
    cli_mode: str | None,
    fail: Callable[..., NoReturn],
) -> tuple[bool, str]:
    """Validate layout config for an opt-in narrow ``official_ops`` manual ``ta_dsc2500``."""
    if cli_mode is not None and cli_mode != "official_ops":
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) requires official_ops mode in Phase 3E empty-pan custody, got cli_mode={cli_mode!r}",
            "set cli_enabled = true and cli_mode = 'official_ops' (or official_ops = true)",
        )
    if cfg.get("official_ops") is False:
        if cli_mode == "official_ops":
            fail("InvalidConfig", f"devices.{dev_id} conflicts between cli_mode='official_ops' and official_ops=false")
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) requires official_ops = true in Phase 3E empty-pan custody",
            "set official_ops = true or cli_mode = 'official_ops'",
        )
    if cli_mode != "official_ops" and cfg.get("official_ops") is not True:
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) must explicitly select official_ops mode for Phase 3E empty-pan custody",
            "set cli_enabled = true and cli_mode = 'official_ops' (or official_ops = true)",
        )
    if "enable_tray" in cfg or "autosampler" in cfg or "tray" in cfg:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) refuses autosampler tray options in manual custody-only mode",
            "omit enable_tray/autosampler/tray and use manual sample_cell/reference_cell custody only",
        )
    if cfg.get("timed") is True or cfg.get("fixed_focus") is True:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) does not support timed or fixed_focus options",
            "omit timed and fixed_focus on ta_dsc2500",
        )
    if "anchor_slot_id" in cfg:
        fail(
            "InvalidSlot",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) does not support anchor_slot_id",
            "omit anchor_slot_id on ta_dsc2500",
        )
    params = cfg.get("parameters", {})
    if isinstance(params, Mapping) and len(params) > 0:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({DSC2500_ASSET_ID}) refuses thermal, purge, autosampler, or labware parameters in custody-only mode",
            "omit parameters or keep parameters empty on ta_dsc2500",
        )
    return True, DSC2500_SLOT_IDS[0]


def register_dsc2500_adapter(
    world: LabWorld,
    dev_id: str,
    *,
    public_meta: Mapping[str, Any],
    dev_hidden: Mapping[str, Any],
) -> WorldDSC2500Adapter:
    """Attach a manual 2-seat ``WorldDSC2500Adapter`` (``enable_tray=False``, lid initially closed)."""
    _verify_dsc2500_catalog()
    hidden_meta = deepcopy(dev_hidden["hidden_meta"]) if "hidden_meta" in dev_hidden else None
    return attach_dsc2500_to_world(
        world,
        device_id=dev_id,
        state="idle",
        cell_lid_open=False,
        enable_tray=False,
        accepted_formats=DSC2500_ACCEPTED_FORMATS,
        public_meta=deepcopy(dict(public_meta)) if public_meta else None,
        hidden_meta=hidden_meta,
    )


def verify_dsc2500_built_device(
    world: LabWorld,
    dev_id: str,
    adapter: Any,
    cap_summary: Any,
) -> None:
    """Assert built manual ``ta_dsc2500`` custody invariants without peeking private state."""
    assert isinstance(adapter, WorldDSC2500Adapter)
    assert adapter.tray_enabled is False
    assert adapter.cell_lid_open is False
    assert cap_summary.capabilities == ()
    assert cap_summary.official_ops is True
    assert cap_summary.handoff_mode == DSC2500_HANDOFF_MODE
    assert adapter.state == "idle"
    assert len(world.device_slots(dev_id)) == DSC2500_SLOT_COUNT
    assert world.device_slots(dev_id) == tuple((dev_id, sid) for sid in DSC2500_SLOT_IDS)
    for sid in DSC2500_SLOT_IDS:
        sc = world.slot_capability((dev_id, sid))
        assert isinstance(sc, SlotCapability)
        assert sc.accepted_formats == DSC2500_ACCEPTED_FORMATS
        assert sc.require_access_open is True
        assert sc.access_field == DSC2500_ACCESS_FIELD


def dsc2500_action_schemas() -> dict[str, dict[str, Any]]:
    """Return strictly narrow ``official_ops`` furnace-lid action schemas (no thermal/purge/autosampler)."""
    return {
        "open_cell_lid": {
            "description": "Open the simulated DSC furnace cell lid for manual empty tzero_hermetic_pan access.",
            "arguments": {},
            "preconditions": "DSC idle or faulted (not running)",
            "synchronous": True,
            "budget": ["actions"],
        },
        "close_cell_lid": {
            "description": "Close the simulated DSC furnace cell lid.",
            "arguments": {},
            "preconditions": "DSC idle or faulted (not running)",
            "synchronous": True,
            "budget": ["actions"],
        },
    }


def execute_live_dsc2500_call(
    session: Any,
    target: str,
    action: str,
    adapter: WorldDSC2500Adapter,
) -> dict[str, Any]:
    """Execute narrow live ``open_cell_lid`` or ``close_cell_lid`` on ``WorldDSC2500Adapter``."""
    if action not in DSC2500_CALL_ACTIONS:
        refuse_dsc2500_device_call(target, action)
    if adapter.state == "running":
        raise _exec_err(
            "DeviceBusy",
            f"{target} is running and cannot execute {action}",
            "wait for the active run to finish before changing the cell lid",
        )
    session.require_budget({"actions": 1})
    session.charge({"actions": 1})
    try:
        st = adapter.open_cell_lid() if action == "open_cell_lid" else adapter.close_cell_lid()
    except (SlotError, DeviceFault) as exc:
        raise _exec_err(exc.error_id, exc.message, exc.fix) from None
    return {
        "device": target,
        "action": action,
        "cell_lid_open": bool(st[DSC2500_ACCESS_FIELD]),
        "state": adapter.state,
    }


def dry_apply_dsc2500_call(proj: Any, target: str, action: str) -> dict[str, Any]:
    """Pure-public dry-run projection for ``open_cell_lid`` and ``close_cell_lid``."""
    if action not in DSC2500_CALL_ACTIONS:
        refuse_dsc2500_device_call(target, action)
    dev = proj.state["devices"][target]
    if dev.get("state") == "running":
        raise _exec_err(
            "DeviceBusy",
            f"{target} is running and cannot execute {action}",
            "wait for the active run to finish before changing the cell lid",
        )
    proj.charge({"actions": 1})
    is_open = action == "open_cell_lid"
    dev["public_state"][DSC2500_ACCESS_FIELD] = is_open
    for sv in proj.state["slots"].values():
        if sv["owner"] == target and sv["access_field"] == DSC2500_ACCESS_FIELD:
            sv["access_open"] = is_open
    return {
        "device": target,
        "action": action,
        "cell_lid_open": is_open,
        "state": dev["state"],
    }


def sync_dry_dsc2500_slot_state(
    state: Mapping[str, Any],
    slot_view: Mapping[str, Any],
    carrier_id: str | None,
) -> None:
    """Keep dry-run ``confirmed_positions``, ``occupied_positions``, and ``cell`` aligned with ``inspect()``."""
    owner = slot_view["owner"]
    dev = state["devices"].get(owner)
    if dev is None or dev.get("asset") != DSC2500_ASSET_ID:
        return
    ps = dev["public_state"]
    if isinstance(ps.get("confirmed_positions"), dict):
        ps["confirmed_positions"][slot_view["slot_id"]] = carrier_id
        ps["occupied_positions"] = {
            sid: occ for sid in DSC2500_SLOT_IDS if (occ := ps["confirmed_positions"].get(sid)) is not None
        }
        ps["cell"] = {
            "sample_pan_id": ps["confirmed_positions"].get("sample_cell"),
            "reference_pan_id": ps["confirmed_positions"].get("reference_cell"),
        }


def sync_dry_dsc2500_move(
    state: Mapping[str, Any],
    src_slot: Mapping[str, Any],
    dst_slot: Mapping[str, Any],
    carrier_id: str,
) -> None:
    """Synchronize dry-run DSC2500 confirmed custody for both source and destination slots of a move."""
    sync_dry_dsc2500_slot_state(state, src_slot, None)
    sync_dry_dsc2500_slot_state(state, dst_slot, carrier_id)


def _is_dsc2500_device(snapshot: Mapping[str, Any], dev_id: str | None) -> bool:
    if not dev_id:
        return False
    dev = snapshot["devices"].get(dev_id)
    return dev is not None and dev.get("asset") == DSC2500_ASSET_ID


def _matching_dsc2500_owner_for_handle(snapshot: Mapping[str, Any], handle: str) -> str | None:
    for dev_id, dev in snapshot["devices"].items():
        if dev.get("asset") != DSC2500_ASSET_ID:
            continue
        if handle == dev_id or handle.startswith(f"{dev_id}/") or handle.startswith(f"{dev_id}."):
            return dev_id
    return None


def _lookup_slot_entry(
    slots: Mapping[str, Mapping[str, Any]],
    raw_target: str,
) -> tuple[str, Mapping[str, Any]] | None:
    if raw_target in slots:
        return raw_target, slots[raw_target]
    if "." in raw_target:
        owner, sid = raw_target.split(".", 1)
        for pid, sview in slots.items():
            if sview["owner"] == owner and sview["slot_id"] == sid:
                return pid, sview
    return None


def guard_dsc2500_world_call(
    snapshot: Mapping[str, Any],
    target: str,
    action: str,
    values: dict[str, Any],
    *,
    check_occupancy: bool = True,
) -> dict[str, Any]:
    """Fail closed with zero budget/clock/custody side effects for invalid DSC2500 world calls."""
    if target != "world" or not dsc2500_custody_enabled(snapshot):
        return values
    cid = values.get("carrier")
    if not isinstance(cid, str) or cid not in snapshot["carriers"]:
        return values
    carrier = snapshot["carriers"][cid]
    param = "to" if action == "move_carrier" else "slot"
    raw_target = values.get(param)
    if not isinstance(raw_target, str):
        return values

    found = _lookup_slot_entry(snapshot["slots"], raw_target)
    if found is None:
        owner_hint = raw_target.split(".", 1)[0] if "." in raw_target else raw_target
        if _is_dsc2500_device(snapshot, owner_hint):
            raise ValidationError(
                param,
                f"Unknown slot or port {raw_target!r}",
                "use 'sample_cell', 'reference_cell', or a declared DSC port_id (autosampler tray slots are disabled)",
            )
        return values

    pid, dst = found
    src_slot = carrier.get("slot")
    src_owner = src_slot[0] if (isinstance(src_slot, list) and len(src_slot) == 2) else None
    involves_dsc = (
        _is_dsc2500_device(snapshot, dst["owner"])
        or _is_dsc2500_device(snapshot, src_owner)
        or carrier.get("format") in DSC2500_ACCEPTED_FORMATS
    )
    if not involves_dsc:
        return values

    if action == "confirm_carrier_slot":
        if check_occupancy:
            if carrier["state"] != "uncertain":
                raise _exec_err(
                    "CommandRejected",
                    f"Carrier {cid!r} is in state {carrier['state']!r}, not 'uncertain'",
                    "confirm_carrier_slot applies only to uncertain carriers",
                )
            if dst["occupant"] is not None:
                raise _exec_err(
                    "PositionOccupied",
                    f"Slot {pid!r} already holds carrier {dst['occupant']!r}",
                    f"move carrier {dst['occupant']} off {pid} first",
                )
            if dst["uncertain_carrier"] is not None and dst["uncertain_carrier"] != cid:
                holder = dst["uncertain_carrier"]
                raise _exec_err(
                    "PositionOccupied",
                    f"Slot {pid!r} is held pending placement confirmation for carrier {holder!r}",
                    f"confirm carrier {holder} placement before reusing {pid}",
                )
            if dst["blocked"]:
                raise _exec_err(
                    "PositionOccupied",
                    f"Slot {pid!r} is blocked by an unresolved host occupancy or recovery fault",
                    f"clear {pid} and confirm it empty before reusing it",
                )
            if carrier["candidate_slots"] and dst["slot"] not in carrier["candidate_slots"]:
                raise _exec_err(
                    "CommandRejected",
                    f"Slot {pid!r} is not a candidate slot for uncertain carrier {cid!r}",
                    "confirm at one of candidate_slots",
                )
        if carrier["format"] not in dst["accepts"]:
            raise _exec_err(
                "WrongFormat",
                f"Slot {pid!r} does not accept {carrier['format']!r}",
                "choose a compatible slot",
            )
        return values

    # move_carrier guards matching WorldSlotIndex -> unload guard -> format -> load guard order.
    if check_occupancy:
        if carrier["uncertain"] or carrier["port_id"] is None:
            raise _exec_err(
                "CommandRejected",
                f"Carrier {cid!r} is uncertain",
                "call world confirm_carrier_slot first",
            )
        if carrier["port_id"] == pid:
            raise _exec_err(
                "CommandRejected",
                f"Carrier {cid!r} is already seated at {pid!r}",
                "choose a different target slot",
            )
        if dst["blocked"]:
            raise _exec_err(
                "PositionOccupied",
                f"Slot {pid!r} is blocked by an unresolved host occupancy or recovery fault",
                f"clear {pid} and confirm it empty before reusing it",
            )
        if not dst["available"]:
            raise _exec_err(
                "PositionOccupied",
                f"Slot {pid!r} is already occupied",
                "choose a free slot",
            )
        src_pid = carrier["port_id"]
        src_view = snapshot["slots"][src_pid]
        if _is_dsc2500_device(snapshot, src_owner):
            src_state = snapshot["devices"][src_owner]["state"]
            if src_state == "running":
                raise _exec_err(
                    "DeviceBusy",
                    f"Device {src_owner!r} is running and locks pan unloading",
                    f"wait for {src_owner} before unloading",
                )
            if src_view["require_access_open"] and not src_view["access_open"]:
                raise _exec_err(
                    "DoorClosed",
                    f"Source slot {src_pid!r} cell lid is closed",
                    f"call {src_owner} open_cell_lid before unloading",
                )
    if carrier["format"] not in dst["accepts"]:
        raise _exec_err(
            "WrongFormat",
            f"Slot {pid!r} accepts {dst['accepts']!r}, not {carrier['format']!r}",
            "choose a compatible slot",
        )
    if check_occupancy and _is_dsc2500_device(snapshot, dst["owner"]):
        dst_state = snapshot["devices"][dst["owner"]]["state"]
        if dst_state == "faulted":
            raise _exec_err(
                "DeviceFaulted",
                f"Device {dst['owner']!r} is faulted and cannot accept a pan",
                f"clear the fault on {dst['owner']} before loading",
            )
        if dst_state == "running":
            raise _exec_err(
                "DeviceBusy",
                f"Device {dst['owner']!r} is running and locks pan loading",
                f"wait for {dst['owner']} before loading",
            )
        if dst["require_access_open"] and not dst["access_open"]:
            raise _exec_err(
                "DoorClosed",
                f"Target slot {pid!r} cell lid is closed",
                f"call {dst['owner']} open_cell_lid before loading",
            )
    return values


def guard_dsc2500_call_request(snapshot: Mapping[str, Any], req: Any) -> None:
    """Run occupancy- and lid-aware DSC2500 pre-guards before batch/action charging."""
    if req.command != "call" or not dsc2500_custody_enabled(snapshot):
        return
    args = req.arguments
    dev, action = args["device"], args["action"]
    if dev == "world":
        guard_dsc2500_world_call(snapshot, dev, action, args["values"], check_occupancy=True)
        return
    if _is_dsc2500_device(snapshot, dev):
        if action not in DSC2500_CALL_ACTIONS:
            refuse_dsc2500_device_call(dev, action)
        if snapshot["devices"][dev]["state"] == "running":
            raise _exec_err(
                "DeviceBusy",
                f"{dev} is running and cannot execute {action}",
                "wait for the active run to finish before changing the cell lid",
            )


def guard_dsc2500_wait(snapshot: Mapping[str, Any], wait_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``wait`` targeting a ``ta_dsc2500`` device or synthetic job handle with zero side effects."""
    if dsc2500_custody_enabled(snapshot) and "job" in wait_args:
        owner = _matching_dsc2500_owner_for_handle(snapshot, wait_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Manual custody-only DSC2500 {owner!r} does not accept jobs or job waits",
                f"use read {owner}, describe {owner}, or open_cell_lid/close_cell_lid",
            )
    return wait_args


def guard_dsc2500_recover(snapshot: Mapping[str, Any], rec_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``recover`` on a manual custody-only ``ta_dsc2500`` with zero side effects."""
    dev = rec_args.get("device")
    if dsc2500_custody_enabled(snapshot) and _is_dsc2500_device(snapshot, dev):
        raise UnsupportedAction(
            f"recover is not supported on manual custody-only DSC2500 {dev!r}",
            f"use read {dev}, open_cell_lid, or world move_carrier/confirm_carrier_slot",
        )
    return rec_args


def guard_dsc2500_job_handle(snapshot: Mapping[str, Any], cmd: str, job_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``cancel`` or ``result`` targeting a ``ta_dsc2500`` handle with zero side effects."""
    if dsc2500_custody_enabled(snapshot):
        owner = _matching_dsc2500_owner_for_handle(snapshot, job_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Command {cmd!r} is not supported on manual custody-only DSC2500 {owner!r}",
                f"use read {owner} or describe {owner}",
            )
    return job_args


def refuse_dsc2500_device_call(target: str, action: str) -> NoReturn:
    """Fail-closed refusal for any unsupported device call on manual custody-only ``ta_dsc2500``."""
    raise UnsupportedAction(
        f"Action {action!r} is not enabled on manual custody-only {target!r} in the Phase 3E empty-pan slice",
        f"use describe {target}, open_cell_lid, close_cell_lid, or world move_carrier for empty tzero_hermetic_pan custody",
    )


__all__ = [
    "DSC2500_ACCEPTED_FORMATS",
    "DSC2500_ACCESS_FIELD",
    "DSC2500_ASSET_ID",
    "DSC2500_CALL_ACTIONS",
    "DSC2500_FAMILY",
    "DSC2500_HANDOFF_MODE",
    "DSC2500_HIDDEN_KEYS",
    "DSC2500_SLOT_COUNT",
    "DSC2500_SLOT_IDS",
    "WorldDSC2500Adapter",
    "allowed_empty_carrier_formats",
    "build_dsc2500_empty_carrier",
    "dry_apply_dsc2500_call",
    "dsc2500_action_schemas",
    "dsc2500_custody_capabilities",
    "dsc2500_custody_enabled",
    "execute_live_dsc2500_call",
    "guard_dsc2500_call_request",
    "guard_dsc2500_job_handle",
    "guard_dsc2500_recover",
    "guard_dsc2500_wait",
    "guard_dsc2500_world_call",
    "refuse_dsc2500_device_call",
    "register_dsc2500_adapter",
    "sync_dry_dsc2500_move",
    "sync_dry_dsc2500_slot_state",
    "validate_dsc2500_device_config",
    "verify_dsc2500_built_device",
]
