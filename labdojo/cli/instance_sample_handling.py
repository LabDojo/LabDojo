"""Closed instance status for the synthetic sample handling station."""

from collections.abc import Mapping

from .instance_tables import _INSTANCE_PLATE_STATE_TYPES


def project_sample_handling_status(session, device, status):
    raw = status.get("public_state")
    raw = raw if isinstance(raw, Mapping) else {}
    public_values = {
        "device_id": (device,),
        "state": ("idle", "running", "faulted"),
        "plate_id": (*session.workcell.plate_ids(), None),
        "plate_seal": ("none", "sealed", None),
    }
    public_state = {
        key: raw[key] for key, types in _INSTANCE_PLATE_STATE_TYPES.items()
        if key in raw and type(raw[key]) in types and raw[key] in public_values[key]
    }
    active = session.active_job(device)
    return {
        "device": device,
        "asset": session.workcell.devices[device]["asset"],
        "time_s": session.time_s,
        "state": public_state.get("state"),
        "public_state": public_state,
        "settings": {},
        "jobs": [job.handle for job in session.jobs.values() if job.device == device],
        "active_job": None if active is None else {"job": active.handle, "status": "running"},
    }
