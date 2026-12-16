"""Closed read-only projections for the opt-in MerMade simulator station."""

from collections.abc import Mapping

from labdojo.simulator.device_commands import ValidationError, check_value

from .instance_tables import (
    _INSTANCE_MERMADE_CANCEL_FAULTS, _INSTANCE_MERMADE_COMMANDS, _INSTANCE_MERMADE_SETTINGS,
)


def project_mermade_status(raw_state, public_state, *, plate_ids):
    from labdojo.simulator.dna_synthesis import COLUMNS, PLATE_POSITIONS

    if not isinstance(raw_state, Mapping):
        return
    state = raw_state.get("state")
    if type(state) is str and state in ("idle", "running", "faulted"):
        public_state["state"] = state
    door = raw_state.get("head_door_open")
    if type(door) is bool:
        public_state["head_door_open"] = door
    positions = raw_state.get("plate_positions")
    if isinstance(positions, Mapping):
        public_state["plate_positions"] = {
            side: plate for side in PLATE_POSITIONS if side in positions
            and ((plate := positions[side]) is None or (type(plate) is str and plate in plate_ids))
        }
    columns = raw_state.get("columns")
    if isinstance(columns, Mapping):
        statuses = {"empty", "loaded", "synthesized", "harvested"}
        public_state["columns"] = {
            side: {column: value for column in COLUMNS
                   if type(value := values.get(column)) is str and value in statuses}
            for side in PLATE_POSITIONS if isinstance(values := columns.get(side), Mapping)
        }


def project_mermade_settings(raw_settings, specs):
    settings = {}
    if isinstance(raw_settings, Mapping):
        for name, spec in specs.items():
            if type(value := raw_settings.get(name)) not in (str, int, float):
                continue
            try:
                settings[name] = check_value(name, spec, value, {})
            except (ValidationError, OverflowError):
                continue
    return settings


def project_mermade_instance_status(session, device, public_state, settings):
    active = session.active_job(device)
    return {
        "device": device,
        "asset": session.workcell.devices[device]["asset"],
        "time_s": session.time_s,
        "state": public_state.get("state"),
        "public_state": public_state,
        "settings": settings,
        "jobs": [job.handle for job in session.jobs.values() if job.device == device],
        "active_job": None if active is None else {"job": active.handle, "status": "running"},
    }


def mermade_command_specs(manual, *, cancel_actions):
    definitions = {name: manual["actions"][name] for name in _INSTANCE_MERMADE_COMMANDS}
    settings = {name: manual["settings"][name] for name in _INSTANCE_MERMADE_SETTINGS}
    definitions["set"] = definitions["set"] | {"arguments": settings}
    definitions["cancel"] = {
        "description": "Cancel an active simulation job by its handle.",
        "preconditions": "the job is running and supports cancellation",
        "synchronous": True,
        "budget": ["actions"] if cancel_actions else [],
        "arguments": {"job": {"type": "string", "required": True, "description": "session job handle"}},
        "returns": {"job": {"description": "session job handle"},
                    "status": {"description": "job status after cancellation"}},
        "faults": {name: {"description": description, "fix": fix}
                   for name, (description, fix) in _INSTANCE_MERMADE_CANCEL_FAULTS.items()},
    }
    return definitions, settings
