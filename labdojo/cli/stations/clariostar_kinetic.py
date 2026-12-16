"""CLARIOstar Plus 单波长整板动力学，需在显式布局启用。"""

from labdojo.simulator.device_commands import arg, ValidationError
from labdojo.simulator.time_window_devices import (
    KINETIC_READER_ASSET, KineticAbsorbanceReader, absorbance_options, kinetic_reader_catalog, validate_kinetic,
)

from .absorbance_reader_tray import STATION as TRAY
from .common import Station, StationAction, reject


def _arguments(device, parameters, plate):
    return {
        "wavelength": arg("integer", "single absorbance wavelength", unit="nm", enum=parameters["wavelengths_nm"]),
        "wells": arg("wells", "well positions sampled in each cycle"),
        "cycles": arg("integer", "Number of cycles", minimum=parameters["cycles_min"],
                      maximum=parameters["cycles_max"]),
        "cycle_s": arg("number", "Cycle time between starts. Must also fit the selected wells and flash count.",
                       unit="s", minimum=parameters["cycle_s_min"], maximum=parameters["cycle_s_max"]),
    }


def _validate(view, values):
    if view["plate"]["format"] != "microplate_96":
        raise ValidationError("wells", "The read requires a 96-well plate", "use a compatible plate")
    # The catalog values may be overridden by this layout's public device parameters.
    parameters = kinetic_reader_catalog()["parameters"] | view["parameters"]
    validate_kinetic(parameters, values["wavelength"], values["wells"], values["cycles"], values["cycle_s"],
                     absorbance_options(view["settings"]))


def _require(view, values, checks):
    from ..devices import require_plate, require_reader_ready

    require_plate(view["ports"], view["device"], view["plate"], view["state"], asset_port="tray")
    require_reader_ready(view["device"], "start_kinetic", view["state"], view["settings"], explicit_tray=True)


def _setup(session, device):
    return session, KineticAbsorbanceReader(session.workcell, device)


def _start(obj, device, values, settings):
    session, reader = obj
    return reader.start(session.time_s, values["wavelength"], values["wells"], values["cycles"], values["cycle_s"],
                        absorbance_options(settings))


def _require_stop(view, values, checks):
    active = view["devices"][view["device"]]["active_job"]
    if active is None or active["action"] != "start_kinetic":
        reject("NoActiveJob", "There is no running kinetic job", "start a kinetic read or inspect job status")
    if active["status"] == "runtime_check":
        checks.append(f"Verify whether {active['job']} can still be stopped.")


def _project_stop(view, values, checks):
    device = view["devices"][view["device"]]
    if device["active_job"]["status"] == "running":
        device["active_job"]["status"] = "cancelled"
    device["active_job"] = None
    device["public_state"]["state"] = "idle"


def _stop(session, device, values):
    from ..visibility import public_job

    job = session.active_job(device)
    _stop_job(session.station_object(device), device, job.kernel_id)
    session.finish(job, cancelled=True)
    return public_job(job)


def _stop_job(obj, device, job_id):
    session, reader = obj
    return reader.stop(job_id, session.time_s)


def _result(record, elapsed_s):
    fields = ("well", "status", "absorbance_od", "read_time_s", "path_length_cm")
    cycles = [
        {"cycle": cycle["cycle"], "started_s": cycle["started_s"], "finished_s": cycle["finished_s"],
         "measurements": [{key: row[key] for key in fields if key in row} for row in cycle["measurements"]]}
        for cycle in record["cycles"]
    ]
    return {"plate_id": record["plate_id"], "wavelength_nm": record["wavelength_nm"], "wells": record["wells"],
            "cycle_s": record["cycle_s"], "cycle_count": record["cycle_count"], "cycles": cycles}


def _workcell_factory():
    # H4 selects the host here. The host enables TMB only for a layout with process = "tmb".
    from labdojo.simulator.time_window_workcell import WORKCELL

    return WORKCELL


STATION = Station(
    KINETIC_READER_ASSET, layout_opt_in=True, explicit_only=True, access="tray", catalog_entry=kinetic_reader_catalog,
    workcell_factory=_workcell_factory,
    reader_kernel="absorbance_reader",
    wavelength_enum=tuple(kinetic_reader_catalog()["parameters"]["wavelengths_nm"]),
    setup=_setup, public_state=lambda obj: obj[1].inspect(),
    advance=lambda obj, now_s: obj[1].advance_to(now_s),
    job_record=lambda obj, device, job_id: obj[1].record(job_id),
    job_end=lambda obj, device, job_id: obj[1].job_end(job_id), stop=_stop_job,
    actions=TRAY.actions | {
        "start_kinetic": StationAction(
            "start_kinetic", "Read absorbance in consecutive plate cycles.", synchronous=False, external=True,
            needs_plate=False, measurement=True, budget=("reads",), cancel="stop_kinetic",
            arguments=_arguments, validate=_validate, require=_require, start=_start, result=_result,
            progress_result="cycles",
            preconditions="plate seated in a closed tray and reader idle",
            returns={
                "cycle_count": {"description": "requested number of cycles"},
                "cycle_s": {"unit": "s", "description": "interval between cycle starts"},
                "cycles": {"description": "completed cycles, available during the job via result JOB"},
                "cycles[].cycle": {"description": "cycle number starting at one"},
                "cycles[].measurements": {"description": "one row per selected well"},
                "cycles[].measurements[].absorbance_od": {"unit": "OD", "description": "measured absorbance"},
                "cycles[].measurements[].read_time_s": {"unit": "s", "description": "well acquisition time"},
            },
        ),
        "stop_kinetic": StationAction(
            "stop_kinetic", "Stop the kinetic job and retain completed cycles for result JOB.",
            synchronous=True, needs_plate=False, allow_running=True, require=_require_stop,
            apply=_stop, project=_project_stop,
            preconditions="a kinetic job on this reader is running",
            returns={"job": {"description": "stopped job handle"}, "status": {"description": "cancelled"}},
        ),
    },
)
