"""Opt-in Phase 3D formal ``radleys_mya4`` synthetic empty-vessel custody on ``LabWorld``.

Enabled strictly via ``[public].mya4_empty_custody = true`` on a unified ``LabWorld``
scenario declaring at least one ``radleys_mya4`` device. Default, disabled, legacy,
and existing unified scenarios without this switch stay byte-identical and continue
rejecting ``radleys_mya4`` and ``mya_vessel_10ml``.

Custody-only scope:
- Reuses ``WorldMya4Adapter`` and ``LabWorld`` for empty ``mya_vessel_10ml`` custody
  across the four numbered logical zone slots (``"1"`` to ``"4"``), preserving unknown
  internal cross-sectional area (``well_area_mm2=None``) and default sealed state.
- Public output exposes confirmed custody (``confirmed_positions``, ``occupied_positions``),
  pending confirmation state (``pending_confirmation_slots``), idle state, and clock; it
  never exposes private physical host observations (``positions`` / ``physical_positions``)
  and never treats a slot lacking host observation as empty.
- Permits only published public queries, managed empty ``world move_carrier`` transfers,
  and existing ``world confirm_carrier_slot`` reconciliation under public observation bounds.
- Refuses heating, stirring, inert gas, run/results, samples, liquids, analysis,
  geometry, settings (``set``), ``recover``, jobs, occupied targets, wrong formats,
  and unknown zone slots with zero clock, budget, or custody side effects.
- Decoupled from ``core.py``, ``session.py``, ``session_build.py``, ``unified_world.py``,
  ``unified_routing.py``, and ``unified_world_positions.py`` at import time.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import lru_cache
from typing import Any, NoReturn

from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, ValidationError
from labdojo.simulator.lab_world import LabWorld, SlotCapability
from labdojo.simulator.labware import Carrier
from labdojo.simulator.world_mya4_adapter import (
    MYA4_ACCEPTED_FORMATS,
    MYA4_ASSET_ID,
    MYA4_SLOT_IDS,
    MYA4_ZONE_COUNT,
    WorldMya4Adapter,
    attach_mya4_to_world,
    load_mya4_asset,
)

from .errors import StationFault, UnsupportedAction


def _exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)


MYA4_FAMILY: str = "synthesis"
MYA4_HANDOFF_MODE: str = "manual_zone_vessels"
MYA4_SLOT_COUNT: int = MYA4_ZONE_COUNT
MYA4_HIDDEN_KEYS: frozenset[str] = frozenset(("hidden_meta",))


@lru_cache(maxsize=1)
def _verify_mya4_catalog() -> str:
    """Confirm ``radleys_mya4`` exists in ``synthesis_assets.toml`` with 4 zone slots."""
    entry = load_mya4_asset(MYA4_ASSET_ID)
    tray = entry.get("ports", {}).get("tray", {})
    if tray.get("capacity") != MYA4_SLOT_COUNT:
        raise ValueError(f"Unexpected Mya 4 tray capacity: {tray.get('capacity')!r}")
    return MYA4_ASSET_ID


def mya4_custody_capabilities() -> tuple[str, ...]:
    """Return strictly empty operational capabilities in custody-only mode (no thermal/stir/gas)."""
    _verify_mya4_catalog()
    return ()


def mya4_custody_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``mya4_empty_custody``."""
    if isinstance(source, Mapping):
        return bool(source.get("mya4_empty_custody", False))
    us = getattr(source, "unified_session", source)
    return bool(getattr(us, "mya4_empty_custody", False))


def allowed_empty_carrier_formats(base_formats: frozenset[str], allow_mya_10ml: bool) -> frozenset[str]:
    """Return permitted empty-carrier formats, adding ``mya_vessel_10ml`` only when opted in."""
    if allow_mya_10ml:
        return base_formats | frozenset(MYA4_ACCEPTED_FORMATS)
    return base_formats


def build_mya4_empty_carrier(
    carrier_id: str,
    fmt: str,
    *,
    seal: str | None,
    label: str,
    public_meta: Mapping[str, Any],
) -> Carrier:
    """Construct an empty ``mya_vessel_10ml`` ``Carrier`` with ``well_area_mm2=None``."""
    if fmt not in MYA4_ACCEPTED_FORMATS:
        raise ValueError(f"Phase 3D Mya 4 formal custody supports only {MYA4_ACCEPTED_FORMATS}, got {fmt!r}")
    return Carrier.from_format(
        carrier_id,
        fmt,
        family=MYA4_FAMILY,
        well_area_mm2=None,
        seal=seal,
        label=label,
        public_meta=public_meta,
    )


def validate_mya4_device_config(
    dev_id: str,
    cfg: Mapping[str, Any],
    cli_mode: str | None,
    fail: Callable[..., NoReturn],
) -> tuple[bool, str]:
    """Validate layout config for an opt-in custody-only ``radleys_mya4`` device."""
    if cli_mode is not None and cli_mode != "default":
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({MYA4_ASSET_ID}) does not support cli_mode={cli_mode!r}",
            "omit cli_mode or use 'default'",
        )
    if cfg.get("official_ops") is True:
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({MYA4_ASSET_ID}) does not support official_ops=true in custody-only mode",
            "omit official_ops or set official_ops=false",
        )
    if cfg.get("timed") is True or cfg.get("fixed_focus") is True:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({MYA4_ASSET_ID}) does not support timed or fixed_focus options",
            "omit timed and fixed_focus on radleys_mya4",
        )
    if "anchor_slot_id" in cfg:
        fail(
            "InvalidSlot",
            f"devices.{dev_id} ({MYA4_ASSET_ID}) does not support anchor_slot_id",
            "omit anchor_slot_id on radleys_mya4",
        )
    params = cfg.get("parameters", {})
    if isinstance(params, Mapping) and len(params) > 0:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({MYA4_ASSET_ID}) refuses thermal/stirring/gas parameters in custody-only mode",
            "omit parameters or keep parameters empty on radleys_mya4",
        )
    return False, MYA4_SLOT_IDS[0]


def register_mya4_adapter(
    world: LabWorld,
    dev_id: str,
    *,
    public_meta: Mapping[str, Any],
    dev_hidden: Mapping[str, Any],
) -> WorldMya4Adapter:
    """Attach a custody-only ``WorldMya4Adapter`` with 4 numbered logical zone slots."""
    _verify_mya4_catalog()
    hidden_meta = deepcopy(dev_hidden["hidden_meta"]) if "hidden_meta" in dev_hidden else None
    return attach_mya4_to_world(
        world,
        device_id=dev_id,
        state="idle",
        accepted_formats=MYA4_ACCEPTED_FORMATS,
        public_meta=deepcopy(dict(public_meta)) if public_meta else None,
        hidden_meta=hidden_meta,
    )


def verify_mya4_built_device(
    world: LabWorld,
    dev_id: str,
    adapter: Any,
    cap_summary: Any,
) -> None:
    """Assert built ``radleys_mya4`` custody invariants without peeking private state."""
    assert isinstance(adapter, WorldMya4Adapter)
    assert cap_summary.capabilities == ()
    assert cap_summary.official_ops is False
    assert cap_summary.handoff_mode == MYA4_HANDOFF_MODE
    assert adapter.state == "idle"
    assert len(world.device_slots(dev_id)) == MYA4_SLOT_COUNT
    assert world.device_slots(dev_id) == tuple((dev_id, sid) for sid in MYA4_SLOT_IDS)
    for sid in MYA4_SLOT_IDS:
        sc = world.slot_capability((dev_id, sid))
        assert isinstance(sc, SlotCapability)
        assert sc.accepted_formats == MYA4_ACCEPTED_FORMATS
        assert sc.require_access_open is False


def sync_dry_mya4_slot_state(
    state: Mapping[str, Any],
    slot_view: Mapping[str, Any],
    carrier_id: str | None,
) -> None:
    """Keep dry-run ``confirmed_positions`` and ``occupied_positions`` aligned with ``WorldMya4Adapter.inspect()``."""
    owner = slot_view["owner"]
    dev = state["devices"].get(owner)
    if dev is None or dev.get("asset") != MYA4_ASSET_ID:
        return
    ps = dev["public_state"]
    if isinstance(ps.get("confirmed_positions"), dict):
        ps["confirmed_positions"][slot_view["slot_id"]] = carrier_id
        ps["occupied_positions"] = {
            sid: occ for sid in MYA4_SLOT_IDS if (occ := ps["confirmed_positions"].get(sid)) is not None
        }


def sync_dry_mya4_move(
    state: Mapping[str, Any],
    src_slot: Mapping[str, Any],
    dst_slot: Mapping[str, Any],
    carrier_id: str,
) -> None:
    """Synchronize dry-run Mya 4 confirmed custody for both source and destination slots of a move."""
    sync_dry_mya4_slot_state(state, src_slot, None)
    sync_dry_mya4_slot_state(state, dst_slot, carrier_id)


def _is_mya4_device(snapshot: Mapping[str, Any], dev_id: str | None) -> bool:
    if not dev_id:
        return False
    dev = snapshot["devices"].get(dev_id)
    return dev is not None and dev.get("asset") == MYA4_ASSET_ID


def _matching_mya4_owner_for_handle(snapshot: Mapping[str, Any], handle: str) -> str | None:
    for dev_id, dev in snapshot["devices"].items():
        if dev.get("asset") != MYA4_ASSET_ID:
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


def guard_mya4_world_call(
    snapshot: Mapping[str, Any],
    target: str,
    action: str,
    values: dict[str, Any],
    *,
    check_occupancy: bool = True,
) -> dict[str, Any]:
    """Fail closed with zero budget/clock/custody side effects for invalid Mya 4 world calls."""
    if target != "world" or not mya4_custody_enabled(snapshot):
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
        if _is_mya4_device(snapshot, owner_hint):
            raise ValidationError(
                param,
                f"Unknown slot or port {raw_target!r}",
                "use a numbered Mya 4 zone slot '1' to '4' or a declared port_id",
            )
        return values

    pid, dst = found
    src_slot = carrier.get("slot")
    src_owner = src_slot[0] if (isinstance(src_slot, list) and len(src_slot) == 2) else None
    involves_mya4 = (
        _is_mya4_device(snapshot, dst["owner"])
        or _is_mya4_device(snapshot, src_owner)
        or carrier.get("format") in MYA4_ACCEPTED_FORMATS
    )
    if not involves_mya4:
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
        if _is_mya4_device(snapshot, src_owner):
            src_state = snapshot["devices"][src_owner]["state"]
            if src_state == "running":
                raise _exec_err(
                    "DeviceBusy",
                    f"Device {src_owner!r} is running and does not allow unloading vessels",
                    f"wait for {src_owner} before unloading",
                )
        if _is_mya4_device(snapshot, dst["owner"]):
            dst_state = snapshot["devices"][dst["owner"]]["state"]
            if dst_state == "running":
                raise _exec_err(
                    "DeviceBusy",
                    f"Device {dst['owner']!r} is running and does not allow loading vessels",
                    f"wait for {dst['owner']} before loading",
                )
            if dst_state == "faulted":
                raise _exec_err(
                    "DeviceFaulted",
                    f"Device {dst['owner']!r} is faulted and cannot accept a vessel",
                    f"clear the fault on {dst['owner']} before loading",
                )
    if carrier["format"] not in dst["accepts"]:
        raise _exec_err(
            "WrongFormat",
            f"Slot {pid!r} accepts {dst['accepts']!r}, not {carrier['format']!r}",
            "choose a compatible slot",
        )
    return values


def guard_mya4_call_request(snapshot: Mapping[str, Any], req: Any) -> None:
    """Run occupancy-aware Mya 4 world guard before batch/action charging for ``call`` requests."""
    if req.command != "call":
        return
    args = req.arguments
    guard_mya4_world_call(snapshot, args["device"], args["action"], args["values"], check_occupancy=True)


def guard_mya4_wait(snapshot: Mapping[str, Any], wait_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``wait`` targeting a ``radleys_mya4`` device or synthetic job handle with zero side effects."""
    if mya4_custody_enabled(snapshot) and "job" in wait_args:
        owner = _matching_mya4_owner_for_handle(snapshot, wait_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Custody-only Mya 4 {owner!r} does not accept jobs or job waits",
                f"use read {owner} or describe {owner}",
            )
    return wait_args


def guard_mya4_recover(snapshot: Mapping[str, Any], rec_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``recover`` on a custody-only ``radleys_mya4`` with zero side effects."""
    dev = rec_args.get("device")
    if mya4_custody_enabled(snapshot) and _is_mya4_device(snapshot, dev):
        raise UnsupportedAction(
            f"recover is not supported on custody-only Mya 4 {dev!r}",
            f"use read {dev} or describe {dev}",
        )
    return rec_args


def guard_mya4_job_handle(snapshot: Mapping[str, Any], cmd: str, job_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``cancel`` or ``result`` targeting a ``radleys_mya4`` handle with zero side effects."""
    if mya4_custody_enabled(snapshot):
        owner = _matching_mya4_owner_for_handle(snapshot, job_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Command {cmd!r} is not supported on custody-only Mya 4 {owner!r}",
                f"use read {owner} or describe {owner}",
            )
    return job_args


def refuse_mya4_device_call(target: str, action: str) -> NoReturn:
    """Fail-closed refusal for any direct device call on custody-only ``radleys_mya4``."""
    raise UnsupportedAction(
        f"Action {action!r} is not enabled on custody-only {target!r} in the Phase 3D empty-vessel slice",
        f"use describe {target}, read {target}, or world move_carrier for empty mya_vessel_10ml custody",
    )


__all__ = [
    "MYA4_ACCEPTED_FORMATS",
    "MYA4_ASSET_ID",
    "MYA4_FAMILY",
    "MYA4_HANDOFF_MODE",
    "MYA4_HIDDEN_KEYS",
    "MYA4_SLOT_COUNT",
    "MYA4_SLOT_IDS",
    "WorldMya4Adapter",
    "allowed_empty_carrier_formats",
    "build_mya4_empty_carrier",
    "guard_mya4_call_request",
    "guard_mya4_job_handle",
    "guard_mya4_recover",
    "guard_mya4_wait",
    "guard_mya4_world_call",
    "mya4_custody_capabilities",
    "mya4_custody_enabled",
    "refuse_mya4_device_call",
    "register_mya4_adapter",
    "sync_dry_mya4_move",
    "sync_dry_mya4_slot_state",
    "validate_mya4_device_config",
    "verify_mya4_built_device",
]
