"""Opt-in Phase 3C/4 formal ``agilent_hplc1260`` synthetic empty-vial custody on ``LabWorld``.

Enabled strictly via ``[public].hplc1260_empty_custody = true`` on a unified ``LabWorld``
scenario declaring at least one ``agilent_hplc1260`` device. Default, disabled, legacy,
and existing two-family scenarios without this switch stay byte-identical and continue
rejecting ``agilent_hplc1260`` and ``vial_2ml``.

Custody-only scope:
- Reuses ``WorldHPLC1260Adapter`` and ``LabWorld`` for empty ``vial_2ml`` custody across
  the 132 numbered logical tray slots (``"1"`` to ``"132"``), preserving unknown cavity
  area (``well_area_mm2=None``) and non-renderable logical-slot bounds.
- Exposes idle device identity, slot occupancy queries, managed ``world move_carrier``
  round-trips, port aliases, and existing ``world confirm_carrier_slot`` semantics.
- Refuses all analytical/sequence/acquisition actions, jobs, settings (``set``),
  recovery, physical/liquid inputs, occupied-slot moves, wrong-format moves, and bad
  device commands with zero clock, budget, or custody side effects.
- Decoupled from ``core.py``, ``session.py``, and ``session_build.py`` at import time.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import lru_cache
from typing import Any, NoReturn

from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, ValidationError
from labdojo.simulator.lab_world import LabWorld, SlotCapability
from labdojo.simulator.labware import Carrier
from labdojo.simulator.world_hplc1260_adapter import (
    HPLC1260_ACCEPTED_FORMATS,
    HPLC1260_ASSET_ID,
    HPLC1260_SLOT_COUNT,
    HPLC1260_SLOT_IDS,
    WorldHPLC1260Adapter,
    attach_hplc1260_to_world,
    load_hplc1260_asset,
)

from .errors import StationFault, UnsupportedAction


def _exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)

HPLC1260_FAMILY: str = "analytical"
HPLC1260_HANDOFF_MODE: str = "logical_vial_tray"
HPLC1260_HIDDEN_KEYS: frozenset[str] = frozenset(("hidden_meta",))


@lru_cache(maxsize=1)
def _verify_hplc1260_catalog() -> str:
    """Confirm ``agilent_hplc1260`` exists in ``analytical_assets.toml`` with 132 tray slots."""
    entry = load_hplc1260_asset(HPLC1260_ASSET_ID)
    tray = entry.get("ports", {}).get("tray", {})
    if tray.get("capacity") != HPLC1260_SLOT_COUNT:
        raise ValueError(f"Unexpected HPLC1260 tray capacity: {tray.get('capacity')!r}")
    return HPLC1260_ASSET_ID


def hplc1260_custody_capabilities() -> tuple[str, ...]:
    """Return strictly empty operational capabilities in custody-only mode (no ``lc_sequence``)."""
    _verify_hplc1260_catalog()
    return ()


def hplc1260_custody_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``hplc1260_empty_custody``."""
    if isinstance(source, Mapping):
        return bool(source.get("hplc1260_empty_custody", False))
    us = getattr(source, "unified_session", source)
    return bool(getattr(us, "hplc1260_empty_custody", False))


def allowed_empty_carrier_formats(base_formats: frozenset[str], allow_vial_2ml: bool) -> frozenset[str]:
    """Return permitted empty-carrier formats, adding ``vial_2ml`` only when opted in."""
    if allow_vial_2ml:
        return base_formats | frozenset(HPLC1260_ACCEPTED_FORMATS)
    return base_formats


def build_empty_carrier(
    carrier_id: str,
    fmt: str,
    *,
    seal: str | None,
    label: str,
    public_meta: Mapping[str, Any],
    opt_kw: Mapping[str, Any],
) -> Carrier:
    """Construct an empty ``Carrier`` preserving ``well_area_mm2=None`` for ``vial_2ml``."""
    if fmt == "vial_2ml":
        return Carrier.from_format(
            carrier_id,
            fmt,
            family=HPLC1260_FAMILY,
            well_area_mm2=None,
            seal=seal,
            label=label,
            public_meta=public_meta,
        )
    return Carrier.from_format(
        carrier_id,
        fmt,
        seal=seal,
        label=label,
        public_meta=public_meta,
        **opt_kw,
    )


def validate_hplc1260_device_config(
    dev_id: str,
    cfg: Mapping[str, Any],
    cli_mode: str | None,
    fail: Callable[..., NoReturn],
) -> tuple[bool, str]:
    """Validate layout config for an opt-in custody-only ``agilent_hplc1260`` device."""
    if cli_mode is not None and cli_mode != "default":
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({HPLC1260_ASSET_ID}) does not support cli_mode={cli_mode!r}",
            "omit cli_mode or use 'default'",
        )
    if cfg.get("official_ops") is True:
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({HPLC1260_ASSET_ID}) does not support official_ops=true in custody-only mode",
            "omit official_ops or set official_ops=false",
        )
    if cfg.get("timed") is True or cfg.get("fixed_focus") is True:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({HPLC1260_ASSET_ID}) does not support timed or fixed_focus options",
            "omit timed and fixed_focus on agilent_hplc1260",
        )
    if "anchor_slot_id" in cfg:
        fail(
            "InvalidSlot",
            f"devices.{dev_id} ({HPLC1260_ASSET_ID}) does not support anchor_slot_id",
            "omit anchor_slot_id on agilent_hplc1260",
        )
    params = cfg.get("parameters", {})
    if isinstance(params, Mapping) and len(params) > 0:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({HPLC1260_ASSET_ID}) refuses analytical parameters in custody-only mode",
            "omit parameters or keep parameters empty on agilent_hplc1260",
        )
    return False, HPLC1260_SLOT_IDS[0]


def register_hplc1260_adapter(
    world: LabWorld,
    dev_id: str,
    *,
    public_meta: Mapping[str, Any],
    dev_hidden: Mapping[str, Any],
) -> WorldHPLC1260Adapter:
    """Attach a custody-only ``WorldHPLC1260Adapter`` with 132 numbered logical tray slots."""
    _verify_hplc1260_catalog()
    hidden_meta = deepcopy(dev_hidden["hidden_meta"]) if "hidden_meta" in dev_hidden else None
    return attach_hplc1260_to_world(
        world,
        device_id=dev_id,
        state="idle",
        accepted_formats=HPLC1260_ACCEPTED_FORMATS,
        public_meta=deepcopy(dict(public_meta)) if public_meta else None,
        hidden_meta=hidden_meta,
    )


def verify_hplc1260_built_device(
    world: LabWorld,
    dev_id: str,
    adapter: Any,
    cap_summary: Any,
) -> None:
    """Assert built ``agilent_hplc1260`` custody invariants without peeking private state."""
    assert isinstance(adapter, WorldHPLC1260Adapter)
    assert cap_summary.capabilities == ()
    assert cap_summary.official_ops is False
    assert cap_summary.handoff_mode == HPLC1260_HANDOFF_MODE
    assert adapter.state == "idle"
    assert len(world.device_slots(dev_id)) == HPLC1260_SLOT_COUNT
    assert world.device_slots(dev_id) == tuple((dev_id, sid) for sid in HPLC1260_SLOT_IDS)
    sc = world.slot_capability((dev_id, HPLC1260_SLOT_IDS[0]))
    assert isinstance(sc, SlotCapability)
    assert sc.accepted_formats == HPLC1260_ACCEPTED_FORMATS
    assert sc.require_access_open is False


def sync_dry_hplc_slot_state(
    state: Mapping[str, Any],
    slot_view: Mapping[str, Any],
    carrier_id: str | None,
) -> None:
    """Keep dry-run ``positions`` and ``occupied_positions`` aligned with ``WorldHPLC1260Adapter.inspect()``."""
    owner = slot_view["owner"]
    dev = state["devices"].get(owner)
    if dev is None or dev.get("asset") != HPLC1260_ASSET_ID:
        return
    ps = dev["public_state"]
    if isinstance(ps.get("positions"), dict):
        ps["positions"][slot_view["slot_id"]] = carrier_id
        ps["occupied_positions"] = {
            sid: occ for sid in HPLC1260_SLOT_IDS if (occ := ps["positions"].get(sid)) is not None
        }


def sync_dry_hplc_move(
    state: Mapping[str, Any],
    src_slot: Mapping[str, Any],
    dst_slot: Mapping[str, Any],
    carrier_id: str,
) -> None:
    """Synchronize dry-run HPLC occupancy for both source and destination slots of a move."""
    sync_dry_hplc_slot_state(state, src_slot, None)
    sync_dry_hplc_slot_state(state, dst_slot, carrier_id)


def _is_hplc_device(snapshot: Mapping[str, Any], dev_id: str | None) -> bool:
    if not dev_id:
        return False
    dev = snapshot["devices"].get(dev_id)
    return dev is not None and dev.get("asset") == HPLC1260_ASSET_ID


def _matching_hplc_owner_for_handle(snapshot: Mapping[str, Any], handle: str) -> str | None:
    for dev_id, dev in snapshot["devices"].items():
        if dev.get("asset") != HPLC1260_ASSET_ID:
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


def guard_hplc_world_call(
    snapshot: Mapping[str, Any],
    target: str,
    action: str,
    values: dict[str, Any],
    *,
    check_occupancy: bool = True,
) -> dict[str, Any]:
    """Fail closed with zero budget/clock/custody side effects for invalid HPLC world calls."""
    if target != "world" or not hplc1260_custody_enabled(snapshot):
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
        if _is_hplc_device(snapshot, owner_hint):
            raise ValidationError(
                param,
                f"Unknown slot or port {raw_target!r}",
                "use a numbered HPLC tray slot '1' to '132' or a declared port_id",
            )
        return values

    pid, dst = found
    src_slot = carrier.get("slot")
    src_owner = src_slot[0] if (isinstance(src_slot, list) and len(src_slot) == 2) else None
    involves_hplc = (
        _is_hplc_device(snapshot, dst["owner"])
        or _is_hplc_device(snapshot, src_owner)
        or carrier.get("format") in HPLC1260_ACCEPTED_FORMATS
    )
    if not involves_hplc:
        return values

    if action == "confirm_carrier_slot":
        if check_occupancy and carrier["state"] != "uncertain":
            raise _exec_err(
                "CommandRejected",
                f"Carrier {cid!r} is in state {carrier['state']!r}, not 'uncertain'",
                "confirm_carrier_slot applies only to uncertain carriers",
            )
        if check_occupancy and carrier["candidate_slots"] and dst["slot"] not in carrier["candidate_slots"]:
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
                "CommandRejected",
                f"Slot {pid!r} is blocked",
                "choose an unblocked slot",
            )
        if not dst["available"]:
            raise _exec_err(
                "PositionOccupied",
                f"Slot {pid!r} is already occupied",
                "choose a free slot",
            )
    if carrier["format"] not in dst["accepts"]:
        raise _exec_err(
            "WrongFormat",
            f"Slot {pid!r} accepts {dst['accepts']!r}, not {carrier['format']!r}",
            "choose a compatible slot",
        )
    return values


def guard_hplc_call_request(snapshot: Mapping[str, Any], req: Any) -> None:
    """Run occupancy-aware HPLC world guard before batch/action charging for ``call`` requests."""
    if req.command != "call":
        return
    args = req.arguments
    guard_hplc_world_call(snapshot, args["device"], args["action"], args["values"], check_occupancy=True)


def guard_hplc_wait(snapshot: Mapping[str, Any], wait_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``wait`` targeting an ``agilent_hplc1260`` device or synthetic job handle with zero side effects."""
    if hplc1260_custody_enabled(snapshot) and "job" in wait_args:
        owner = _matching_hplc_owner_for_handle(snapshot, wait_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Custody-only HPLC {owner!r} does not accept jobs or job waits",
                f"use read {owner} or describe {owner}",
            )
    return wait_args


def guard_hplc_recover(snapshot: Mapping[str, Any], rec_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``recover`` on a custody-only ``agilent_hplc1260`` with zero side effects."""
    dev = rec_args.get("device")
    if hplc1260_custody_enabled(snapshot) and _is_hplc_device(snapshot, dev):
        raise UnsupportedAction(
            f"recover is not supported on custody-only HPLC {dev!r}",
            f"use read {dev} or describe {dev}",
        )
    return rec_args


def guard_hplc_job_handle(snapshot: Mapping[str, Any], cmd: str, job_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``cancel`` or ``result`` targeting an ``agilent_hplc1260`` handle with zero side effects."""
    if hplc1260_custody_enabled(snapshot):
        owner = _matching_hplc_owner_for_handle(snapshot, job_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Command {cmd!r} is not supported on custody-only HPLC {owner!r}",
                f"use read {owner} or describe {owner}",
            )
    return job_args


def refuse_hplc_device_call(target: str, action: str) -> NoReturn:
    """Fail-closed refusal for any direct device call on custody-only ``agilent_hplc1260``."""
    raise UnsupportedAction(
        f"Action {action!r} is not enabled on custody-only {target!r} in the Phase 3C/4 empty-vial slice",
        f"use describe {target} or world move_carrier for empty vial_2ml custody",
    )


__all__ = [
    "HPLC1260_ACCEPTED_FORMATS",
    "HPLC1260_ASSET_ID",
    "HPLC1260_FAMILY",
    "HPLC1260_HANDOFF_MODE",
    "HPLC1260_HIDDEN_KEYS",
    "HPLC1260_SLOT_COUNT",
    "HPLC1260_SLOT_IDS",
    "WorldHPLC1260Adapter",
    "allowed_empty_carrier_formats",
    "build_empty_carrier",
    "guard_hplc_call_request",
    "guard_hplc_job_handle",
    "guard_hplc_recover",
    "guard_hplc_wait",
    "guard_hplc_world_call",
    "hplc1260_custody_capabilities",
    "hplc1260_custody_enabled",
    "refuse_hplc_device_call",
    "register_hplc1260_adapter",
    "sync_dry_hplc_move",
    "sync_dry_hplc_slot_state",
    "validate_hplc1260_device_config",
    "verify_hplc1260_built_device",
]
