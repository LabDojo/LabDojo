"""Opt-in Phase 3A/4 formal plate shaker empty-plate custody on ``LabWorld``.

Enabled strictly via ``[public].shaker_empty_custody = true`` on a unified ``LabWorld``
scenario declaring at least one ``plate_shaker`` device. Default, legacy, and existing
two-family scenarios without this switch stay byte-identical and continue rejecting
``plate_shaker``.

Custody-only scope:
- Exposes read-only public device/slot/carrier inspection, empty ``microplate_96``
  load/unload/transfer onto ``<shaker>.nest`` via ``world move_carrier``, and existing
  ``world confirm_carrier_slot`` semantics while preserving ``idle`` logical state.
- Refuses all shaker jobs (``shake``, ``stop_shake``), parameter tuning (``set``),
  direct device load/unload calls, recovery, liquid/sample content, and trajectories.
- Decoupled from ``core.py``, ``session.py``, and ``session_build.py`` at import time.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import lru_cache
from typing import Any, NoReturn

from labdojo.simulator.lab_world import LabWorld, SlotCapability
from labdojo.simulator.world_shaker_adapter import (
    SHAKER_ASSET_ID,
    SHAKER_SLOT_ID,
    WorldPlateShakerAdapter,
    load_shaker_asset,
)

from .errors import UnsupportedAction

SHAKER_FAMILY: str = "workcell"
SHAKER_HANDOFF_MODE: str = "open_plate_nest"
SHAKER_ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96",)
SHAKER_HIDDEN_KEYS: frozenset[str] = frozenset(("faults", "hidden_meta"))


@lru_cache(maxsize=1)
def shaker_catalog_capabilities() -> tuple[str, ...]:
    """Return catalog capabilities declared for ``plate_shaker``."""
    return tuple(str(c) for c in load_shaker_asset(SHAKER_ASSET_ID).get("capabilities", ()))


def shaker_custody_enabled(source: Any) -> bool:
    """Return True iff the unified session or public snapshot opted into ``shaker_empty_custody``."""
    if isinstance(source, Mapping):
        return bool(source.get("shaker_empty_custody", False))
    us = getattr(source, "unified_session", source)
    return bool(getattr(us, "shaker_empty_custody", False))


def validate_shaker_device_config(
    dev_id: str,
    cfg: Mapping[str, Any],
    cli_mode: str | None,
    fail: Callable[..., NoReturn],
) -> tuple[bool, str]:
    """Validate layout config for an opt-in ``plate_shaker`` custody device."""
    if cli_mode is not None and cli_mode != "default":
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({SHAKER_ASSET_ID}) does not support cli_mode={cli_mode!r}",
            "omit cli_mode or use 'default'",
        )
    if cfg.get("official_ops") is True:
        fail(
            "UnsupportedDeviceMode",
            f"devices.{dev_id} ({SHAKER_ASSET_ID}) does not support official_ops=true in WorldPlateShakerAdapter",
            "omit official_ops or set official_ops=false",
        )
    if cfg.get("timed") is True or cfg.get("fixed_focus") is True:
        fail(
            "InvalidConfig",
            f"devices.{dev_id} ({SHAKER_ASSET_ID}) does not support timed or fixed_focus options",
            "omit timed and fixed_focus on plate_shaker",
        )
    if "anchor_slot_id" in cfg and cfg["anchor_slot_id"] != SHAKER_SLOT_ID:
        fail(
            "InvalidSlot",
            f"devices.{dev_id}.anchor_slot_id must be {SHAKER_SLOT_ID!r}, got {cfg['anchor_slot_id']!r}",
        )
    return False, SHAKER_SLOT_ID


def register_shaker_adapter(
    world: LabWorld,
    dev_id: str,
    *,
    dev_seed: str,
    parameters: Mapping[str, Any],
    public_meta: Mapping[str, Any],
    dev_hidden: Mapping[str, Any],
    dev_faults: Mapping[int, str],
) -> WorldPlateShakerAdapter:
    """Construct and register a custody-ready ``WorldPlateShakerAdapter`` on ``world``."""
    combined_faults = {**dict(dev_faults), **dict(dev_hidden.get("faults", {}))}
    shaker_kwargs: dict[str, Any] = {
        "seed": dev_seed,
        "parameters": deepcopy(dict(parameters)) if parameters else None,
        "faults": combined_faults or None,
        "official_ops": False,
        "track_spilled_components": False,
        "public_meta": deepcopy(dict(public_meta)) if public_meta else None,
    }
    if "hidden_meta" in dev_hidden:
        shaker_kwargs["hidden_meta"] = deepcopy(dev_hidden["hidden_meta"])
    return WorldPlateShakerAdapter.register_in(world, dev_id, **shaker_kwargs)


def verify_shaker_built_device(
    world: LabWorld,
    dev_id: str,
    adapter: Any,
    cap_summary: Any,
) -> None:
    """Assert built ``plate_shaker`` invariants without peeking private state."""
    assert isinstance(adapter, WorldPlateShakerAdapter)
    assert cap_summary.capabilities == shaker_catalog_capabilities()
    assert cap_summary.official_ops is False
    assert cap_summary.handoff_mode == SHAKER_HANDOFF_MODE
    assert adapter.state == "idle"
    assert world.device_slots(dev_id) == ((dev_id, SHAKER_SLOT_ID),)
    sc = world.slot_capability((dev_id, SHAKER_SLOT_ID))
    assert isinstance(sc, SlotCapability)
    assert sc.accepted_formats == SHAKER_ACCEPTED_FORMATS
    assert sc.require_access_open is False


def sync_dry_device_plate_state(
    state: Mapping[str, Any],
    slot_view: Mapping[str, Any],
    carrier_id: str | None,
    carrier: Mapping[str, Any] | None = None,
) -> None:
    """Keep dry-run device ``positions``, ``plate_id``, and ``plate_seal`` aligned with live ``inspect()``."""
    owner = slot_view["owner"]
    if owner not in state["devices"]:
        return
    ps = state["devices"][owner]["public_state"]
    if isinstance(ps.get("positions"), dict):
        ps["positions"][slot_view["slot_id"]] = carrier_id
    if "plate_id" in ps:
        ps["plate_id"] = carrier_id
    if "plate_seal" in ps:
        if carrier_id is None:
            ps["plate_seal"] = None
        else:
            ps["plate_seal"] = "sealed" if bool((carrier or {}).get("sealed", False)) else "none"


def refuse_shaker_device_call(target: str, action: str) -> NoReturn:
    """Fail-closed refusal for any direct device call on custody-only ``plate_shaker``."""
    raise UnsupportedAction(
        f"Action {action!r} is not enabled on {target!r} in the Phase 4 empty-carrier slice",
        f"use describe {target} to list enabled actions",
    )


__all__ = [
    "SHAKER_ACCEPTED_FORMATS",
    "SHAKER_ASSET_ID",
    "SHAKER_FAMILY",
    "SHAKER_HANDOFF_MODE",
    "SHAKER_HIDDEN_KEYS",
    "SHAKER_SLOT_ID",
    "WorldPlateShakerAdapter",
    "refuse_shaker_device_call",
    "register_shaker_adapter",
    "shaker_catalog_capabilities",
    "shaker_custody_enabled",
    "sync_dry_device_plate_state",
    "validate_shaker_device_config",
    "verify_shaker_built_device",
]
