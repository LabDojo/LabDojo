"""Shared primitives for ``cli_mode = "official_ops"`` CLI station adapters.

Provides reusable building blocks shared across Stage 1 and subsequent batches:
  - Custom SiLA 2-style DefinedExecutionError raising and fault table merging
  - Reusable door/lid/lock/standby/flag precondition guards (honest on None)
  - Honest dry-run projection helpers that mark runtime-dependent fields as None
  - Synchronous immediate action builders and physchem official command/setting hooks
  - Unified OPT_IN_MODES station registration
"""

from copy import deepcopy
from dataclasses import replace
from functools import partial

from labdojo.cli import stations
from labdojo.cli.errors import StationFault

from .. import batch_physchem
from ..common import StationAction


MODE = "official_ops"


# ---------------------------------------------------------------- SiLA 2 faults

def reject_official(error_id, message, fix):
    """Raise a custom SiLA 2-style DefinedExecutionError via StationFault."""
    raise StationFault(error_id, message, fix)


def fault_spec(description, fix):
    """Build a single describe-visible fault specification entry."""
    return {"description": description, "fix": fix}


def merge_faults(base_faults, extra_faults):
    """Return a deep-copied merged fault dictionary for Station.faults."""
    return deepcopy(base_faults) | deepcopy(extra_faults)


# ---------------------------------------------------------------- helpers & guards

def pick(mapping, keys):
    """Whitelist-copy only the declared public fields from a kernel payload."""
    return {key: deepcopy(mapping[key]) for key in keys if key in mapping}


def chain_requires(*hooks):
    """Compose multiple require(view, values, checks) hooks in order."""
    active = tuple(hook for hook in hooks if hook is not None)

    def require(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return require


def preview_state(base_fields, official_defaults):
    """Build a deterministic public_state preview snapshot when obj is None."""
    return {"state": "preview"} | deepcopy(base_fields) | deepcopy(official_defaults)


def require_flag(field, forbidden_value, *, error_id, message, fix, check=None):
    """Build a require hook that rejects a forbidden boolean flag and warns on None."""
    def require(view, values, checks):
        current = view["state"].get(field)
        if current is forbidden_value:
            reject_official(error_id, message.format(device=view["device"]), fix)
        elif current is None and check is not None:
            checks.append(check.format(device=view["device"]))

    return require


def require_door_open(*, action_label, field="door_open", error_id="DoorClosed",
                      message=None, fix="call open_door first", check=None):
    """Require an enclosure/chamber door or lid to be open before loading/unloading."""
    template = message or f"{{device}} door is closed; cannot {action_label}"
    return require_flag(field, False, error_id=error_id, message=template, fix=fix, check=check)


def require_door_closed(*, action_label, field="door_open", error_id="DoorOpen",
                        message=None, fix="call close_door first", check=None):
    """Require an enclosure/chamber door or lid to be closed before running."""
    template = message or f"{{device}} door is open; cannot {action_label}"
    return require_flag(field, True, error_id=error_id, message=template, fix=fix, check=check)


def require_door_locked(*, action_label, open_field="door_open", lock_field="door_locked",
                        error_id="DoorNotLocked",
                        message=None,
                        fix="call close_door and lock_door before energizing the X-ray tube"):
    """Require an enclosure door to be both closed and interlock-locked."""
    template = message or f"{{device}} safety door interlock: close and lock door before {action_label}"

    def require(view, values, checks):
        state = view["state"]
        if state.get(open_field) is True or state.get(lock_field) is False:
            reject_official(error_id, template.format(device=view["device"]), fix)

    return require


def require_not_standby(*, field="standby", message="{device} is in standby",
                        fix="call equilibrate before running", check=None):
    """Reject execution when the instrument is in standby."""
    return require_flag(
        field,
        True,
        error_id="DeviceInStandby",
        message=message,
        fix=fix,
        check=check,
    )


# ---------------------------------------------------------------- dry-run projections

def mark_runtime_fields(view, checks, runtime_fields, check_template, *, updates=None):
    """Apply deterministic state updates, mark uncertain fields None, and record a check."""
    state = view["state"]
    if updates:
        for key, value in updates.items():
            state[key] = deepcopy(value)
    for field in runtime_fields:
        state[field] = None
    if check_template:
        checks.append(check_template.format(device=view["device"]))


def project_updates(updates, *, runtime_fields=(), check_template=None):
    """Build a synchronous dry-run project(view, values, checks) callback."""
    def project(view, values, checks):
        mark_runtime_fields(view, checks, runtime_fields, check_template, updates=updates)

    return project


def project_end_runtime(runtime_fields, check_template, *, updates=None):
    """Build an async dry-run project_end(view, checks) callback."""
    def project_end(view, checks):
        mark_runtime_fields(view, checks, runtime_fields, check_template, updates=updates)

    return project_end


# ---------------------------------------------------------------- action & physchem hooks

def immediate_action(name, description, *, apply, duration=None, arguments=None, require=None,
                     project=None, allow_faulted=False, allow_running=False,
                     preconditions="Device idle.", returns=None):
    """Build a synchronous no-plate StationAction for official_ops immediate commands."""
    return StationAction(
        name=name,
        description=description,
        synchronous=True,
        needs_plate=False,
        allow_faulted=allow_faulted,
        allow_running=allow_running,
        arguments=arguments,
        require=require,
        apply=apply,
        duration=duration,
        project=project,
        preconditions=preconditions,
        returns=returns or {},
    )


def physchem_official_args(asset, verb, device, parameters, plate):
    """Expose CLI argument specs for a physchem OFFICIAL_OPS_COMMANDS verb."""
    cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS[verb]
    return {
        name: batch_physchem.to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=False)
        for name, spec in cmd["arguments"].items()
    }


def physchem_official_validate(asset, verb, view, values):
    """Validate CLI arguments for a physchem OFFICIAL_OPS_COMMANDS verb."""
    cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS[verb]
    for name, spec in cmd["arguments"].items():
        if name in values:
            batch_physchem.checked_native(name, spec, values[name], cls.POSITIONS)


def physchem_official_settings_source(asset):
    """Build a settings_source callback merging physchem SETTINGS and OFFICIAL_OPS_SETTINGS."""
    def settings_source(session, device):
        cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
        merged = cls.SETTINGS | cls.OFFICIAL_OPS_SETTINGS
        return {
            name: batch_physchem.to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=True)
            for name, spec in merged.items()
        }

    return settings_source


def physchem_official_apply_settings(asset, forward_apply):
    """Build an apply_settings callback validating merged physchem official settings."""
    def apply_settings(session, device, values):
        cls = batch_physchem.station_class(batch_physchem.physchem_module, asset)
        merged = cls.SETTINGS | cls.OFFICIAL_OPS_SETTINGS
        for name, value in values.items():
            spec = merged[name]
            if spec["type"] not in batch_physchem.SCALAR_TYPES:
                batch_physchem.checked_native(name, spec, value, cls.POSITIONS)
        forward_apply(session, device, values)

    return apply_settings


def register_official_station(base, *, public_state, faults, actions,
                              settings_source=None, apply_settings=None):
    """Clone a base OPT_IN_STATIONS entry and register it under OPT_IN_MODES[asset, official_ops]."""
    updates = {
        "layout_opt_in": True,
        "public_state": public_state,
        "faults": merge_faults(base.faults, faults),
        "actions": actions,
    }
    if settings_source is not None:
        updates["settings_source"] = settings_source
    if apply_settings is not None:
        updates["apply_settings"] = apply_settings
    station = replace(base, **updates)
    stations.register(station, mode=MODE)
    return station


# Backward-compatible aliases kept for internal re-exports in official_ops.__init__.
_reject_official = reject_official
_pick = pick
_chain_requires = chain_requires
_physchem_official_args = physchem_official_args
_physchem_official_validate = physchem_official_validate
