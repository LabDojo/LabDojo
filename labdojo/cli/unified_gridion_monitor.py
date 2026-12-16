"""Opt-in Track D2 formal unified synthetic empty read-only GridION monitor.

Enabled strictly via ``[public].gridion_empty_monitor = true`` on a unified ``LabWorld``
scenario declaring at least one ``gridion_mk1`` device. Default, disabled, legacy, and
existing two-family scenarios without this switch stay byte-identical and continue
rejecting ``gridion_mk1``.

Read-only monitor scope:
- Registers the existing ``WorldGridIONEmptyAdapter`` five software empty slots
  (``X1``..``X5``) on ``LabWorld`` sharing the single integrated world clock.
- Exposes only synthetic device identity (``device_id``, ``asset_id``), shared
  ``time_s``, the five-slot set (``X1``..``X5``), and ``idle`` states through public
  ``status``, ``describe``, ``read``, ``list``, and ``help`` across CLI, MCP, dry-run,
  and strict offline replay. Never maps catalog operational capabilities, adapter
  private/hidden fields, or fixture formats into callable or public content.
- Fails closed with zero side effects (zero budget, clock, carrier, or job changes)
  for any carrier loading/unloading, empty fixture injection, job acceptance, waiting
  on specific jobs, cancellation, results, recovery, or parameter tuning.
- Decoupled from ``core.py``, ``session.py``, and ``session_build.py`` at import time.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from functools import lru_cache
from typing import Any, NoReturn

from labdojo.simulator.device_commands import FrameworkError, ValidationError
from labdojo.simulator.lab_world import LabWorld, SlotCapability
from labdojo.simulator.world_gridion_empty_adapter import (
    GRIDION_ASSET_ID,
    GRIDION_SLOT_IDS,
    WorldGridIONEmptyAdapter,
    attach_gridion_empty_to_world,
    load_gridion_catalog_entry,
)

from .errors import UnsupportedAction

GRIDION_FAMILY: str = "dna_chain"
GRIDION_HANDOFF_MODE: str = "read_only_empty_monitor"
GRIDION_ACCEPTED_FORMATS: tuple[str, ...] = ()
GRIDION_HIDDEN_KEYS: frozenset[str] = frozenset(("hidden_meta",))
GRIDION_STATUS_USAGE: str = "status [DEVICE|JOB]"
_GRIDION_HELP_NOTE: str = (
    "Read-only synthetic monitor for gridion_mk1 (slots X1..X5): query via "
    "status [DEVICE], describe DEVICE, read DEVICE, or help; no carrier handoff, "
    "fixture loading, jobs, or settings."
)


@lru_cache(maxsize=1)
def _verify_gridion_catalog() -> str:
    """Confirm ``gridion_mk1`` exists in catalog without exposing operational capabilities."""
    entry = load_gridion_catalog_entry()
    asset_id = str(entry.get("id", GRIDION_ASSET_ID))
    if asset_id != GRIDION_ASSET_ID:
        raise ValueError(f"Unexpected GridION catalog id: {asset_id!r}")
    return asset_id


def gridion_monitor_capabilities() -> tuple[str, ...]:
    """Return strictly empty public operational capabilities for read-only GridION monitor."""
    _verify_gridion_catalog()
    return ()


def gridion_monitor_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``gridion_empty_monitor``."""
    if isinstance(source, Mapping):
        return bool(source.get("gridion_empty_monitor", False))
    us = getattr(source, "unified_session", source)
    return bool(getattr(us, "gridion_empty_monitor", False))


def validate_gridion_device_config(
    dev_id: str,
    cfg: Mapping[str, Any],
    cli_mode: str | None,
    fail: Callable[..., NoReturn],
) -> tuple[bool, str]:
    """Validate layout config for an opt-in read-only ``gridion_mk1`` monitor device."""
    if cli_mode is not None and cli_mode != "default":
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({GRIDION_ASSET_ID}) does not support cli_mode={cli_mode!r}",
            "omit cli_mode or use 'default'",
        )
    if cfg.get("official_ops") is True:
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({GRIDION_ASSET_ID}) does not support official_ops=true in read-only monitor mode",
            "omit official_ops or set official_ops=false",
        )
    if cfg.get("timed") is True or cfg.get("fixed_focus") is True:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({GRIDION_ASSET_ID}) does not support timed or fixed_focus options",
            "omit timed and fixed_focus on gridion_mk1",
        )
    if "anchor_slot_id" in cfg:
        fail(
            "InvalidSlot",
            f"devices.{dev_id} ({GRIDION_ASSET_ID}) does not support anchor_slot_id",
            "omit anchor_slot_id on gridion_mk1",
        )
    params = cfg.get("parameters", {})
    if isinstance(params, Mapping) and len(params) > 0:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({GRIDION_ASSET_ID}) refuses device parameter tuning in read-only monitor mode",
            "omit parameters or keep parameters empty on gridion_mk1",
        )
    return False, GRIDION_SLOT_IDS[0]


def validate_gridion_port_config(
    port_id: str,
    dev_id: str,
    slot_id: str,
    cfg: Mapping[str, Any],
    fail: Callable[..., NoReturn],
) -> tuple[str, ...]:
    """Validate an optional layout port declaration bound to a read-only ``gridion_mk1`` slot."""
    if slot_id not in GRIDION_SLOT_IDS:
        fail("InvalidSlot", f"ports.{port_id} slot {slot_id!r} does not exist on {dev_id!r} ({GRIDION_ASSET_ID})")
    if "accepts" in cfg:
        raw_acc = cfg["accepts"]
        if not isinstance(raw_acc, list):
            fail("InvalidSlot", f"ports.{port_id}.accepts must be a list")
        if raw_acc:
            fail(
                "DeviceCapabilityMismatch",
                f"ports.{port_id}.accepts {raw_acc!r} is not supported on read-only {GRIDION_ASSET_ID} monitor",
                "omit accepts or set accepts = [] on read-only GridION monitor ports",
            )
    return GRIDION_ACCEPTED_FORMATS


def register_gridion_adapter(
    world: LabWorld,
    dev_id: str,
    *,
    dev_hidden: Mapping[str, Any],
) -> WorldGridIONEmptyAdapter:
    """Attach a read-only synthetic ``WorldGridIONEmptyAdapter`` with slots ``X1``..``X5``."""
    _verify_gridion_catalog()
    hidden_meta = deepcopy(dev_hidden["hidden_meta"]) if "hidden_meta" in dev_hidden else None
    return attach_gridion_empty_to_world(world, device_id=dev_id, public_meta=None, hidden_meta=hidden_meta)


def gridion_slot_cap_summaries(adapter: WorldGridIONEmptyAdapter) -> dict[str, dict[str, Any]]:
    """Build S2-clean public slot capability metadata without exposing fixture formats."""
    return {
        sc.slot_id: {
            "accepted_formats": GRIDION_ACCEPTED_FORMATS,
            "require_access_open": False,
            "access_field": None,
            "allow_while_running": False,
        }
        for sc in adapter.slot_capabilities()
        if isinstance(sc, SlotCapability)
    }


def verify_gridion_built_device(
    world: LabWorld,
    dev_id: str,
    adapter: Any,
    cap_summary: Any,
) -> None:
    """Assert built ``gridion_mk1`` read-only monitor invariants without peeking private state."""
    assert isinstance(adapter, WorldGridIONEmptyAdapter)
    assert cap_summary.capabilities == ()
    assert cap_summary.official_ops is False
    assert cap_summary.handoff_mode == GRIDION_HANDOFF_MODE
    assert adapter.state == "idle"
    assert world.device_slots(dev_id) == tuple((dev_id, sid) for sid in GRIDION_SLOT_IDS)
    for sid in GRIDION_SLOT_IDS:
        assert adapter.slot_state(sid) == "idle"
        assert world.occupant((dev_id, sid)) is None
        assert cap_summary.slots[sid]["accepted_formats"] == ()


def project_gridion_public_state(
    dev_id: str,
    raw_inspect: Mapping[str, Any],
    *,
    time_s: float,
) -> dict[str, Any]:
    """Project strictly minimal synthetic monitor fields for ``gridion_mk1``."""
    raw_states = raw_inspect.get("slot_states", {})
    return {
        "device_id": str(dev_id),
        "asset_id": GRIDION_ASSET_ID,
        "time_s": float(time_s),
        "state": str(raw_inspect.get("state", "idle")),
        "slots": list(GRIDION_SLOT_IDS),
        "slot_states": {sid: str(raw_states.get(sid, "idle")) for sid in GRIDION_SLOT_IDS},
    }


def project_world_devices(
    raw_devices: Mapping[str, Mapping[str, Any]],
    adapters: Mapping[str, Any],
    *,
    time_s: float,
) -> dict[str, Any]:
    """Replace only ``WorldGridIONEmptyAdapter`` device entries with minimal monitor views."""
    if not any(isinstance(a, WorldGridIONEmptyAdapter) for a in adapters.values()):
        return dict(raw_devices)
    projected: dict[str, Any] = {}
    for dev_id, entry in raw_devices.items():
        if isinstance(adapters.get(dev_id), WorldGridIONEmptyAdapter):
            projected[dev_id] = {
                "device_id": str(dev_id),
                "slots": list(GRIDION_SLOT_IDS),
                "public": project_gridion_public_state(dev_id, entry["public"], time_s=time_s),
            }
        else:
            projected[dev_id] = entry
    return projected


def slot_public_accepts(owner: str, adapters: Mapping[str, Any], default_accepts: list[str]) -> list[str]:
    """Return empty ``accepts`` for read-only ``gridion_mk1`` slots; keep others unchanged."""
    if isinstance(adapters.get(owner), WorldGridIONEmptyAdapter):
        return []
    return default_accepts


def _gridion_devices(snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        dev_id: deepcopy(dev["public_state"])
        for dev_id, dev in sorted(snapshot["devices"].items())
        if dev["asset"] == GRIDION_ASSET_ID
    }


def gridion_describe_schema(
    snapshot: Mapping[str, Any],
    target: str,
    action: str | None = None,
) -> dict[str, Any]:
    """Return minimal read-only monitor ``describe`` schema or refuse any action query."""
    if action is not None:
        raise UnsupportedAction(
            f"Action {action!r} is not supported on read-only monitor {target!r}",
            f"use status {target} or describe {target}",
        )
    ps = deepcopy(snapshot["devices"][target]["public_state"])
    return {
        "device": target,
        "device_id": ps["device_id"],
        "asset": GRIDION_ASSET_ID,
        "asset_id": GRIDION_ASSET_ID,
        "time_s": ps["time_s"],
        "state": ps["state"],
        "slots": list(ps["slots"]),
        "slot_states": dict(ps["slot_states"]),
        "capabilities": [],
        "actions": {},
        "settings": {},
    }


def gridion_read_view(
    snapshot: Mapping[str, Any],
    target: str,
    fields: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Return minimal read-only monitor ``read`` view, rejecting private/unexposed fields."""
    ps = deepcopy(snapshot["devices"][target]["public_state"])
    view = {
        "device": target,
        "device_id": ps["device_id"],
        "asset": GRIDION_ASSET_ID,
        "asset_id": GRIDION_ASSET_ID,
        "time_s": ps["time_s"],
        "state": ps["state"],
        "slots": list(ps["slots"]),
        "slot_states": dict(ps["slot_states"]),
    }
    if not fields:
        return view
    for field in fields:
        if field not in view:
            raise ValidationError(
                "field",
                f"State field {field!r} is unavailable on {target}",
                f"use read {target} to list fields",
            )
    return {"device": target, **{field: view[field] for field in fields}}


def gridion_status_usage(snapshot: Mapping[str, Any], base_usage: str) -> str:
    return GRIDION_STATUS_USAGE if gridion_monitor_enabled(snapshot) else base_usage


def gridion_help_commands(snapshot: Mapping[str, Any], cmds: Mapping[str, str]) -> dict[str, str]:
    out = dict(cmds)
    if gridion_monitor_enabled(snapshot):
        out["status"] = GRIDION_STATUS_USAGE
    return out


def gridion_help_extras(snapshot: Mapping[str, Any]) -> dict[str, str]:
    return {"gridion_empty_monitor": _GRIDION_HELP_NOTE} if gridion_monitor_enabled(snapshot) else {}


def _augment_status(snapshot: Mapping[str, Any], base_result: dict[str, Any]) -> dict[str, Any]:
    if not gridion_monitor_enabled(snapshot):
        return base_result
    return {**base_result, "time_s": snapshot["time_s"], "devices": _gridion_devices(snapshot)}


def _gridion_device_status_if_match(snapshot: Mapping[str, Any], handle: str) -> dict[str, Any] | None:
    if not gridion_monitor_enabled(snapshot):
        return None
    dev = snapshot["devices"].get(handle)
    if dev is not None and dev["asset"] == GRIDION_ASSET_ID:
        return deepcopy(dev["public_state"])
    return None


def gridion_status_query(snapshot: Mapping[str, Any], args: Mapping[str, Any]) -> dict[str, Any]:
    """Handle ``status`` / ``status DEVICE`` when unified async jobs are disabled."""
    if "job" in args:
        matched = _gridion_device_status_if_match(snapshot, args["job"])
        if matched is not None:
            return matched
        raise FrameworkError("InvalidCommandExecutionUUID", "Unknown job handle", "no async jobs are active")
    return _augment_status(snapshot, {"jobs": []})


def execute_live_gridion_or_job_status(
    session: Any,
    snapshot: Mapping[str, Any],
    args: Mapping[str, Any],
    out: dict[str, Any],
    job_status_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Handle ``status`` when async jobs are enabled alongside ``gridion_empty_monitor``."""
    if "job" in args:
        matched = _gridion_device_status_if_match(snapshot, args["job"])
        if matched is not None:
            return matched
        return job_status_fn(session, args, out)
    return _augment_status(snapshot, job_status_fn(session, args, out))


def dry_gridion_or_job_status(
    proj: Any,
    args: Mapping[str, Any],
    dry_status_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Dry-run counterpart to ``execute_live_gridion_or_job_status``."""
    if "job" in args:
        matched = _gridion_device_status_if_match(proj.state, args["job"])
        if matched is not None:
            return matched
        return dry_status_fn(proj, args)
    return _augment_status(proj.state, dry_status_fn(proj, args))


_SHARED_CLOCK_PUBLIC_STATE_KEYS: tuple[str, ...] = ("time_s",)


def sync_dry_device_time(dev: dict[str, Any], time_s: float) -> None:
    """Keep dry-run shared clock synchronized on outer and declared nested ``public_state`` fields.

    Updates only nested shared-clock fields already declared as numeric values tracking
    the device's prior outer ``time_s`` (never inserts undeclared fields and never
    overwrites device-specific job timestamps, deadlines, or configuration durations).
    """
    prev_time_s = dev.get("time_s")
    dev["time_s"] = time_s
    ps = dev.get("public_state")
    if not isinstance(ps, dict):
        return
    for key in _SHARED_CLOCK_PUBLIC_STATE_KEYS:
        if key not in ps:
            continue
        cur = ps[key]
        if type(cur) not in (int, float):
            continue
        if type(prev_time_s) in (int, float) and float(cur) != float(prev_time_s):
            continue
        ps[key] = time_s


def _is_gridion_device(snapshot: Mapping[str, Any], dev_id: str | None) -> bool:
    if not dev_id:
        return False
    dev = snapshot["devices"].get(dev_id)
    return dev is not None and dev.get("asset") == GRIDION_ASSET_ID


def _matching_gridion_owner_for_handle(snapshot: Mapping[str, Any], handle: str) -> str | None:
    for dev_id, dev in snapshot["devices"].items():
        if dev.get("asset") != GRIDION_ASSET_ID:
            continue
        if handle == dev_id or handle.startswith(f"{dev_id}/") or handle.startswith(f"{dev_id}."):
            return dev_id
    return None


def guard_gridion_world_call(
    snapshot: Mapping[str, Any],
    target: str,
    action: str,
    values: dict[str, Any],
) -> dict[str, Any]:
    """Refuse any ``world`` carrier load/unload/confirm targeting a ``gridion_mk1`` slot with zero side effects."""
    if target != "world" or not gridion_monitor_enabled(snapshot):
        return values
    param = "to" if action == "move_carrier" else "slot"
    raw_target = values.get(param)
    if isinstance(raw_target, str):
        slot_entry = snapshot["slots"].get(raw_target)
        owner = slot_entry["owner"] if slot_entry is not None else (raw_target.split(".", 1)[0] if "." in raw_target else raw_target)
        if _is_gridion_device(snapshot, owner):
            raise UnsupportedAction(
                f"Read-only GridION monitor {owner!r} refuses carrier {action}",
                f"do not load, unload, or confirm carriers on {owner!r}",
            )
    cid = values.get("carrier")
    if isinstance(cid, str) and cid in snapshot["carriers"]:
        slot = snapshot["carriers"][cid].get("slot")
        if isinstance(slot, list) and len(slot) == 2 and _is_gridion_device(snapshot, slot[0]):
            raise UnsupportedAction(
                f"Read-only GridION monitor {slot[0]!r} refuses carrier {action}",
                f"do not load, unload, or confirm carriers on {slot[0]!r}",
            )
    return values


def guard_gridion_wait(snapshot: Mapping[str, Any], wait_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``wait`` targeting a ``gridion_mk1`` device or synthetic job handle with zero side effects."""
    if gridion_monitor_enabled(snapshot) and "job" in wait_args:
        owner = _matching_gridion_owner_for_handle(snapshot, wait_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Read-only GridION monitor {owner!r} does not accept jobs or job waits",
                f"use status {owner} or wait DURATION for unrelated shared clock progression",
            )
    return wait_args


def guard_gridion_recover(snapshot: Mapping[str, Any], rec_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``recover`` on a read-only ``gridion_mk1`` monitor with zero side effects."""
    dev = rec_args.get("device")
    if gridion_monitor_enabled(snapshot) and _is_gridion_device(snapshot, dev):
        raise UnsupportedAction(
            f"recover is not supported on read-only GridION monitor {dev!r}",
            f"use status {dev} or describe {dev}",
        )
    return rec_args


def guard_gridion_job_handle(snapshot: Mapping[str, Any], cmd: str, job_args: dict[str, Any]) -> dict[str, Any]:
    """Refuse ``cancel`` or ``result`` targeting a ``gridion_mk1`` handle with zero side effects."""
    if gridion_monitor_enabled(snapshot):
        owner = _matching_gridion_owner_for_handle(snapshot, job_args["job"])
        if owner is not None:
            raise UnsupportedAction(
                f"Command {cmd!r} is not supported on read-only GridION monitor {owner!r}",
                f"use status {owner} or describe {owner}",
            )
    return job_args


def refuse_gridion_device_call(target: str, action: str) -> NoReturn:
    """Fail-closed refusal for any direct device call on read-only ``gridion_mk1`` monitor."""
    raise UnsupportedAction(
        f"Action {action!r} is not supported on read-only monitor {target!r}",
        f"use status {target} or describe {target}",
    )


__all__ = [
    "GRIDION_ACCEPTED_FORMATS",
    "GRIDION_ASSET_ID",
    "GRIDION_FAMILY",
    "GRIDION_HANDOFF_MODE",
    "GRIDION_HIDDEN_KEYS",
    "GRIDION_SLOT_IDS",
    "GRIDION_STATUS_USAGE",
    "WorldGridIONEmptyAdapter",
    "dry_gridion_or_job_status",
    "execute_live_gridion_or_job_status",
    "gridion_describe_schema",
    "gridion_help_commands",
    "gridion_help_extras",
    "gridion_monitor_capabilities",
    "gridion_monitor_enabled",
    "gridion_read_view",
    "gridion_slot_cap_summaries",
    "gridion_status_query",
    "gridion_status_usage",
    "guard_gridion_job_handle",
    "guard_gridion_recover",
    "guard_gridion_wait",
    "guard_gridion_world_call",
    "project_gridion_public_state",
    "project_world_devices",
    "refuse_gridion_device_call",
    "register_gridion_adapter",
    "slot_public_accepts",
    "sync_dry_device_time",
    "validate_gridion_device_config",
    "validate_gridion_port_config",
    "verify_gridion_built_device",
]
