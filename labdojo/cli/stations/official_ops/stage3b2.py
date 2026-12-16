"""Stage 3B Wave 2 official_ops CLI station adapters (OPT_IN_MODES, 44 -> 52).

Registers explicit ``cli_mode = "official_ops"`` stations for the eight Wave 3B-2
biophysics and protein characterization instruments (aligned with
docs/design/official_ops_stage3b_wave2_spec.md):
  1. cytiva_biacoret200 (Cytiva Biacore T200 Control Software)
  2. malvern_peaqitc_automated (Malvern MicroCal PEAQ-ITC Control Software)
  3. wyatt_dynapro_pr3 (Wyatt DYNAMICS)
  4. unchained_uncle (Unchained Labs Uncle Client)
  5. proteinsimple_maurice (ProteinSimple Compass for iCE)
  6. protein_bli (Sartorius Octet BLI Discovery / Octet RH16)
  7. protein_nanodsf (NanoTemper PR.Panta Control, coexisting with signed_ratio_fit_v1)
  8. protein_sec (Cytiva UNICORN / AKTA pure 25 L + F9-C)

Default ``cli_mode = None`` stations and ``protein_nanodsf`` ``signed_ratio_fit_v1``
remain 100% untouched.
"""

from __future__ import annotations

from dataclasses import replace
from functools import cache, partial
from random import Random

from labdojo.cli import stations
from labdojo.simulator.device_commands import ValidationError, arg

from .. import batch_biophysics, protein_bli, protein_nanodsf, protein_sec
from ..batch_common import external_job
from ..common import StationAction
from .common import (
    chain_requires,
    fault_spec,
    immediate_action,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    reject_official,
    require_door_closed,
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables

_BIACORE_OFFICIAL_FAULTS = {
    "CompartmentOpen": fault_spec(
        "The Biacore T200 sample compartment door is open.",
        "call close_compartment first",
    ),
    "DeviceInStandby": fault_spec(
        "The Biacore T200 is in standby.",
        "call prime_system before running normalization, immobilization, or kinetics",
    ),
}

_ITC_OFFICIAL_FAULTS = {
    "DeckCoverOpen": fault_spec(
        "The PEAQ-ITC deck cover is open.",
        "call close_deck_cover first",
    ),
    "DeviceInStandby": fault_spec(
        "The PEAQ-ITC is in standby.",
        "call equilibrate_cell or wash_cell before running experiments",
    ),
}

_DLS_OFFICIAL_FAULTS = {
    "PlateDoorOpen": fault_spec(
        "The DynaPro PR3 plate door is open.",
        "call close_plate_door first",
    ),
    "DeviceInStandby": fault_spec(
        "The DynaPro PR3 is in standby.",
        "call equilibrate_temperature before checking optics or reading the plate",
    ),
}

_UNCLE_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The Uncle Uni tray is open.",
        "call close_tray first",
    ),
    "DeviceInStandby": fault_spec(
        "The Uncle instrument is in standby.",
        "call initialize_lasers before verifying Uni seals or running an experiment",
    ),
    "UniSealFault": fault_spec(
        "One or more selected Uni arrays failed silicone seal inspection.",
        "select samples from a Uni that passed verify_uni_seal",
    ),
}

_MAURICE_OFFICIAL_FAULTS = {
    "DoorOpen": fault_spec(
        "The Maurice instrument door is open.",
        "call close_door first",
    ),
    "DeviceInStandby": fault_spec(
        "The Maurice instrument is in standby.",
        "call prime_cartridge before running a batch",
    ),
    "CartridgeMissing": fault_spec(
        "No Maurice cartridge is installed in the cartridge position.",
        "call load_labware --position cartridge first",
    ),
}

_BLI_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The Octet BLI tray is open.",
        "call close_tray first",
    ),
    "DeviceInStandby": fault_spec(
        "The Octet BLI is in standby.",
        "call hydrate_biosensors or equilibrate_plate_temperature before run_bli",
    ),
}

_NANODSF_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The Prometheus Panta tray is open.",
        "call close_tray first",
    ),
    "CapillaryLidMissing": fault_spec(
        "The capillary lid is not installed on the seated chip.",
        "open_tray and call load_labware --position lid first",
    ),
    "DeviceInStandby": fault_spec(
        "The Prometheus Panta is in standby.",
        "call discovery_scan or equilibrate_thermal_stage before run_nanodsf",
    ),
}

_SEC_OFFICIAL_FAULTS = {
    "TrayOpen": fault_spec(
        "The AKTA SEC tray door is open.",
        "call close_tray first",
    ),
    "CassetteExtended": fault_spec(
        "The F9-C fraction cassette is extended.",
        "call retract_cassette before closing the tray or running SEC",
    ),
    "CollectorMissing": fault_spec(
        "No fraction collection plate is installed in the F9-C collector.",
        "open_tray, extend_cassette, and call load_labware --position fractions first",
    ),
    "DeviceInStandby": fault_spec(
        "The AKTA SEC system is in standby.",
        "call prime_pumps before equilibrating, zeroing UV, or running SEC",
    ),
}


# ---------------------------------------------------------------- shared helpers

_BIACORE_STATE_FIELDS = (
    "compartment_open", "system_primed", "detector_normalized", "desorbed", "standby",
)
_ITC_STATE_FIELDS = (
    "deck_cover_open", "cell_clean", "cell_equilibrated", "cell_temperature_c", "standby",
)
_DLS_STATE_FIELDS = (
    "plate_door_open", "temperature_equilibrated", "plate_temperature_c", "optics_checked", "standby",
)
_UNCLE_STATE_FIELDS = (
    "tray_open", "lasers_ready", "uni_seal_verified", "uni_status", "standby",
)
_MAURICE_STATE_FIELDS = (
    "door_open", "cartridge_primed", "cartridge_checked", "cartridge_ok",
    "remaining_guaranteed_injections", "standby",
)

_BLI_STATE_FIELDS = (
    "plate_id", "tray_open", "biosensors_hydrated", "hydrated_s",
    "plate_temperature_ready", "plate_temperature_c", "standby",
)
_NANODSF_EXTRA_STATE_FIELDS = (
    "discovery_completed", "recommended_excitation_power_pct",
    "stage_equilibrated", "stage_temperature_c", "standby",
)
_SEC_EXTRA_STATE_FIELDS = (
    "pumps_primed", "column_equilibrated", "equilibrated_column",
    "equilibrated_cv", "uv_zeroed", "standby",
)
_SEC_TELEMETRY_FIELDS = ("system_pressure_mpa", "conductivity_ms_cm")


def _translate_official_error(error):
    error_id = getattr(error, "error_id", None) or "CommandRejected"
    fix = getattr(error, "fix", None) or "inspect read <device> before retrying"
    reject_official(error_id, str(error), fix)


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def project(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return project


def _bp_public_state(fields, preview_base, preview_ops, obj):
    if obj is None:
        return preview_state(preview_base, preview_ops)
    state = batch_biophysics.public_state(obj)
    view = obj.protocol.inspect(obj.layer, obj.layer_device)
    ops = view["official_ops"]
    state.update(pick(ops, fields))
    return state


def _bp_immediate_apply(verb, fields, session, device, _values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, verb, {})
    return pick(raw, fields)


def _bp_prep_result(fields, record, _elapsed_s):
    if not isinstance(record, dict):
        return {}
    return pick(record, fields)


def _protein_dev(obj):
    return obj.instrument if hasattr(obj, "instrument") else obj


def _protein_advance(obj, native_s):
    if obj is None:
        return
    dev = _protein_dev(obj)
    if native_s > float(dev.inspect()["time_s"]):
        dev.advance_to(native_s)


def _protein_job_record(obj, _device, kernel_id):
    return _protein_dev(obj).job_result(kernel_id)


def _protein_job_end(obj, _device, kernel_id):
    return float(_protein_dev(obj).job_result(kernel_id)["expected_finish_s"])


def _protein_stop(obj, _device, _kernel_id):
    dev = _protein_dev(obj)
    return dev.cancel(now_s=float(dev.inspect()["time_s"]))


def _protein_prep_result(fields, record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, fields)
    if "elapsed_s" in fields and "elapsed_s" not in out and elapsed_s is not None:
        out["elapsed_s"] = round(elapsed_s, 3)
    return out


def _protein_run_result(base_result, record, elapsed_s):
    raw = record.get("result")
    if isinstance(raw, dict) and raw.get("cancelled") is True:
        out = {"cancelled": True}
        if "elapsed_s" in raw:
            out["elapsed_s"] = raw["elapsed_s"]
        elif elapsed_s is not None:
            out["elapsed_s"] = round(elapsed_s, 3)
        return out
    return base_result(record, elapsed_s)


@cache
def _sec_column_names():
    from labdojo.simulator.protein_characterization import SEC_COLUMNS

    return tuple(SEC_COLUMNS)


@cache
def _sec_default_column():
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE

    return str(PARAMETER_EVIDENCE["sec.default_column"]["value"])


# ---------------------------------------------------------------- 1. cytiva_biacoret200

_biacore_require_closed = require_door_closed(
    action_label="operate Biacore T200",
    field="compartment_open",
    error_id="CompartmentOpen",
    message="{device} sample compartment door is open",
    fix="call close_compartment first",
    check="Verify that the sample compartment door of {device} is closed.",
)
_biacore_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_system first",
)


def _biacore_duration_args(default_s, low_s, high_s, label, _device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            f"{label} duration (default {default_s:g} s)",
            unit="s",
            minimum=low_s,
            maximum=high_s,
            required=False,
        ) | {"default": default_s},
    }


def _register_biacore_official():
    base = stations.OPT_IN_STATIONS[batch_biophysics.SPR]
    actions = dict(base.actions)
    for verb in ("immobilize", "run_kinetics"):
        act = actions[verb]
        returns = (
            dict(act.returns) | batch_biophysics.SPR_IMMOBILIZE_OFFICIAL_RETURNS
            if verb == "immobilize"
            else act.returns
        )
        actions[verb] = replace(
            act,
            require=chain_requires(_biacore_require_closed, _biacore_require_awake, act.require),
            preconditions=(
                f"{act.preconditions} Sample compartment door closed and instrument awake; "
                "complete desorb, prime_system, and normalize_detector for artefact-free kinetics."
            ),
            returns=returns,
        )
    actions["open_compartment"] = immediate_action(
        "open_compartment",
        "Open the Biacore T200 sample compartment door (resets system_primed).",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "open_compartment", ("compartment_open",)),
        project=project_updates({"compartment_open": True, "system_primed": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"compartment_open": {"description": "Whether the sample compartment door is open"}},
    )
    actions["close_compartment"] = immediate_action(
        "close_compartment",
        "Close the Biacore T200 sample compartment door before fluidic operations.",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "close_compartment", ("compartment_open",)),
        project=project_updates({"compartment_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"compartment_open": {"description": "Whether the sample compartment door is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Biacore T200 into low-flow standby (resets system_primed and detector_normalized).",
        apply=partial(_bp_immediate_apply, "standby", ("standby",)),
        project=project_updates({"standby": True, "system_primed": False, "detector_normalized": False}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Biacore T200 is in standby"}},
    )
    actions["prime_system"] = external_job(
        "prime_system",
        "Prime the IFC and flow cells with running buffer to expel microfluidic air bubbles.",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 180.0, 20.0, 600.0, "system priming"),
        require=_biacore_require_closed,
        result=partial(_bp_prep_result, ("system_primed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("system_primed",),
            "Verify system_primed on {device} after prime_system.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and sample compartment door closed. Cancellable.",
        returns={
            "system_primed": {"description": "Whether priming met the bubble-clearance threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["normalize_detector"] = external_job(
        "normalize_detector",
        "Normalize optical detector response across flow cells with 70% glycerol.",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 90.0, 15.0, 300.0, "detector normalization"),
        require=chain_requires(_biacore_require_closed, _biacore_require_awake),
        result=partial(_bp_prep_result, ("detector_normalized", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("detector_normalized",),
            "Verify detector_normalized on {device} after normalize_detector.",
        ),
        preconditions="Device idle, recovered, awake, and sample compartment door closed. Cancellable.",
        returns={
            "detector_normalized": {"description": "Whether detector normalization met threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed normalization duration", "unit": "s"},
        },
    )
    actions["desorb"] = external_job(
        "desorb",
        "Desorb residual protein carryover from the IFC and needle (requires re-priming afterwards).",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 120.0, 20.0, 600.0, "desorb maintenance"),
        require=_biacore_require_closed,
        result=partial(_bp_prep_result, ("desorbed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("desorbed", "system_primed"),
            "Verify desorbed and system_primed on {device} after desorb.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and sample compartment door closed. Cancellable.",
        returns={
            "desorbed": {"description": "Whether IFC desorb met carryover-clearance threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed desorb duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=partial(
            _bp_public_state,
            _BIACORE_STATE_FIELDS,
            {"positions": {}, "chip": "Series S Sensor Chip CM5", "flow_cells": {}},
            {
                "compartment_open": False,
                "system_primed": False,
                "detector_normalized": False,
                "desorbed": False,
                "standby": False,
            },
        ),
        faults=_BIACORE_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 2. malvern_peaqitc_automated

_itc_require_closed = require_door_closed(
    action_label="operate PEAQ-ITC",
    field="deck_cover_open",
    error_id="DeckCoverOpen",
    message="{device} deck cover is open",
    fix="call close_deck_cover first",
    check="Verify that the deck cover of {device} is closed.",
)
_itc_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate_cell or wash_cell first",
)


def _itc_wash_args(_device, _parameters, _plate):
    return {
        "wash_mode": arg(
            "string",
            "cell wash protocol: rinse, detergent, or methanol (default detergent)",
            enum=["rinse", "detergent", "methanol"],
            required=False,
        ) | {"default": "detergent"},
        "duration_s": arg(
            "number",
            "wash duration (default 180 s)",
            unit="s",
            minimum=20.0,
            maximum=600.0,
            required=False,
        ) | {"default": 180.0},
    }


def _itc_equilibrate_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target calorimeter cell temperature (default 25 C)",
            unit="°C",
            minimum=2.0,
            maximum=80.0,
            required=False,
        ) | {"default": 25.0},
        "duration_s": arg(
            "number",
            "equilibration duration (default 120 s)",
            unit="s",
            minimum=15.0,
            maximum=600.0,
            required=False,
        ) | {"default": 120.0},
    }


def _register_itc_official():
    base = stations.OPT_IN_STATIONS[batch_biophysics.ITC]
    actions = dict(base.actions)
    run_exp = actions["run_experiments"]
    actions["run_experiments"] = replace(
        run_exp,
        require=chain_requires(_itc_require_closed, _itc_require_awake, run_exp.require),
        project_end=project_end_runtime(
            ("cell_clean",),
            "Verify cell_clean on {device} after run_experiments (titrations leave residue).",
        ),
        preconditions=(
            f"{run_exp.preconditions} Deck cover closed and instrument awake; "
            "complete detergent/methanol wash_cell and equilibrate_cell before titration."
        ),
    )
    actions["open_deck_cover"] = immediate_action(
        "open_deck_cover",
        "Open the PEAQ-ITC deck cover (resets cell_equilibrated).",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "open_deck_cover", ("deck_cover_open",)),
        project=project_updates({"deck_cover_open": True, "cell_equilibrated": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"deck_cover_open": {"description": "Whether the deck cover is open"}},
    )
    actions["close_deck_cover"] = immediate_action(
        "close_deck_cover",
        "Close the PEAQ-ITC deck cover before washing, equilibrating, or titrating.",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "close_deck_cover", ("deck_cover_open",)),
        project=project_updates({"deck_cover_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"deck_cover_open": {"description": "Whether the deck cover is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the PEAQ-ITC into standby (resets cell_equilibrated and returns cell temperature to ambient).",
        apply=partial(_bp_immediate_apply, "standby", ("standby",)),
        project=project_updates(
            {"standby": True, "cell_equilibrated": False},
            runtime_fields=("cell_temperature_c",),
            check_template="Verify cell_temperature_c on {device} after standby.",
        ),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the PEAQ-ITC is in standby"}},
    )
    actions["wash_cell"] = external_job(
        "wash_cell",
        "Clean the calorimeter sample cell and titration syringe (detergent or methanol removes adsorbed ligand).",
        measurement=False,
        cancellable=True,
        arguments=_itc_wash_args,
        require=_itc_require_closed,
        result=partial(_bp_prep_result, ("cell_clean", "wash_mode", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("cell_clean",),
            "Verify cell_clean on {device} after wash_cell.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and deck cover closed. Cancellable.",
        returns={
            "cell_clean": {"description": "Whether cell residue was fully cleared"},
            "wash_mode": {"description": "Wash mode executed (rinse, detergent, or methanol)"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed wash duration", "unit": "s"},
        },
    )
    actions["equilibrate_cell"] = external_job(
        "equilibrate_cell",
        "Equilibrate the calorimeter cell to the target titration temperature.",
        measurement=False,
        cancellable=True,
        arguments=_itc_equilibrate_args,
        require=_itc_require_closed,
        result=partial(_bp_prep_result, ("cell_equilibrated", "cell_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("cell_equilibrated", "cell_temperature_c"),
            "Verify cell_equilibrated and cell_temperature_c on {device} after equilibrate_cell.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and deck cover closed. Cancellable.",
        returns={
            "cell_equilibrated": {"description": "Whether thermal equilibration met threshold"},
            "cell_temperature_c": {"description": "Cell temperature after equilibration", "unit": "°C"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=partial(
            _bp_public_state,
            _ITC_STATE_FIELDS,
            {"positions": {}},
            {
                "deck_cover_open": False,
                "cell_clean": False,
                "cell_equilibrated": False,
                "cell_temperature_c": 22.0,
                "standby": False,
            },
        ),
        faults=_ITC_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 3. wyatt_dynapro_pr3

_dls_require_closed = require_door_closed(
    action_label="operate DynaPro PR3",
    field="plate_door_open",
    error_id="PlateDoorOpen",
    message="{device} plate door is open",
    fix="call close_plate_door first",
    check="Verify that the plate door of {device} is closed.",
)
_dls_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call equilibrate_temperature first",
)


def _dls_equilibrate_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target plate chamber temperature (default 25 C)",
            unit="°C",
            minimum=4.0,
            maximum=85.0,
            required=False,
        ) | {"default": 25.0},
        "duration_s": arg(
            "number",
            "temperature equilibration duration (default 120 s)",
            unit="s",
            minimum=15.0,
            maximum=600.0,
            required=False,
        ) | {"default": 120.0},
    }


def _register_dls_official():
    base = stations.OPT_IN_STATIONS[batch_biophysics.DLS]
    actions = dict(base.actions)
    read_plate = actions["read_plate"]
    actions["read_plate"] = replace(
        read_plate,
        require=chain_requires(_dls_require_closed, _dls_require_awake, read_plate.require),
        preconditions=(
            f"{read_plate.preconditions} Plate door closed and instrument awake; "
            "complete equilibrate_temperature and check_optics before DLS reads."
        ),
    )
    actions["open_plate_door"] = immediate_action(
        "open_plate_door",
        "Open the DynaPro PR3 plate door (resets temperature_equilibrated).",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "open_plate_door", ("plate_door_open",)),
        project=project_updates({"plate_door_open": True, "temperature_equilibrated": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"plate_door_open": {"description": "Whether the plate door is open"}},
    )
    actions["close_plate_door"] = immediate_action(
        "close_plate_door",
        "Close the DynaPro PR3 plate door before thermal equilibration or optical reads.",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "close_plate_door", ("plate_door_open",)),
        project=project_updates({"plate_door_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"plate_door_open": {"description": "Whether the plate door is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the DynaPro PR3 into standby (resets temperature_equilibrated and optics_checked).",
        apply=partial(_bp_immediate_apply, "standby", ("standby",)),
        project=project_updates(
            {"standby": True, "temperature_equilibrated": False, "optics_checked": False},
            runtime_fields=("plate_temperature_c",),
            check_template="Verify plate_temperature_c on {device} after standby.",
        ),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the DynaPro PR3 is in standby"}},
    )
    actions["equilibrate_temperature"] = external_job(
        "equilibrate_temperature",
        "Equilibrate the DLS plate chamber to eliminate well convection.",
        measurement=False,
        cancellable=True,
        arguments=_dls_equilibrate_args,
        require=_dls_require_closed,
        result=partial(_bp_prep_result, ("temperature_equilibrated", "plate_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("temperature_equilibrated", "plate_temperature_c"),
            "Verify temperature_equilibrated and plate_temperature_c on {device} after equilibrate_temperature.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and plate door closed. Cancellable.",
        returns={
            "temperature_equilibrated": {"description": "Whether thermal equilibration met threshold"},
            "plate_temperature_c": {"description": "Plate chamber temperature after equilibration", "unit": "°C"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    actions["check_optics"] = external_job(
        "check_optics",
        "Verify laser power stability and APD detector dark counts.",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 45.0, 10.0, 180.0, "optics check"),
        require=chain_requires(_dls_require_closed, _dls_require_awake),
        result=partial(_bp_prep_result, ("optics_checked", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("optics_checked",),
            "Verify optics_checked on {device} after check_optics.",
        ),
        preconditions="Device idle, recovered, awake, and plate door closed. Cancellable.",
        returns={
            "optics_checked": {"description": "Whether laser and APD optics check passed"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed optics check duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=partial(
            _bp_public_state,
            _DLS_STATE_FIELDS,
            {"positions": {}},
            {
                "plate_door_open": False,
                "temperature_equilibrated": False,
                "plate_temperature_c": 22.0,
                "optics_checked": False,
                "standby": False,
            },
        ),
        faults=_DLS_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 4. unchained_uncle

_uncle_require_closed = require_door_closed(
    action_label="operate Uncle",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} Uni tray is open",
    fix="call close_tray first",
    check="Verify that the Uni tray of {device} is closed.",
)
_uncle_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call initialize_lasers first",
)


def _register_uncle_official():
    base = stations.OPT_IN_STATIONS[batch_biophysics.UNCLE]
    actions = dict(base.actions)
    run_exp = actions["run_experiment"]
    actions["run_experiment"] = replace(
        run_exp,
        require=chain_requires(_uncle_require_closed, _uncle_require_awake, run_exp.require),
        preconditions=(
            f"{run_exp.preconditions} Uni tray closed and instrument awake; "
            "complete initialize_lasers and verify_uni_seal before thermal ramps."
        ),
    )
    actions["open_tray"] = immediate_action(
        "open_tray",
        "Open the Uncle Uni tray (resets uni_seal_verified and clears uni_status).",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "open_tray", ("tray_open",)),
        project=project_updates({"tray_open": True, "uni_seal_verified": False, "uni_status": None}),
        preconditions="Device idle (faulted allowed).",
        returns={"tray_open": {"description": "Whether the Uni tray is open"}},
    )
    actions["close_tray"] = immediate_action(
        "close_tray",
        "Close the Uncle Uni tray before laser initialization, seal checks, or runs.",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "close_tray", ("tray_open",)),
        project=project_updates({"tray_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"tray_open": {"description": "Whether the Uni tray is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Uncle instrument into standby (resets lasers_ready).",
        apply=partial(_bp_immediate_apply, "standby", ("standby",)),
        project=project_updates({"standby": True, "lasers_ready": False}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Uncle instrument is in standby"}},
    )
    actions["initialize_lasers"] = external_job(
        "initialize_lasers",
        "Warm up and stabilize the 266, 473, and 660 nm Uncle lasers.",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 90.0, 15.0, 300.0, "laser initialization"),
        require=_uncle_require_closed,
        result=partial(_bp_prep_result, ("lasers_ready", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("lasers_ready",),
            "Verify lasers_ready on {device} after initialize_lasers.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and Uni tray closed. Cancellable.",
        returns={
            "lasers_ready": {"description": "Whether laser warm-up met stability threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed initialization duration", "unit": "s"},
        },
    )
    actions["verify_uni_seal"] = external_job(
        "verify_uni_seal",
        "Optically inspect silicone seal integrity of every loaded Uni array (reveals uni_status only on completion).",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 30.0, 10.0, 120.0, "Uni seal inspection"),
        require=chain_requires(_uncle_require_closed, _uncle_require_awake),
        result=partial(_bp_prep_result, ("uni_seal_verified", "uni_status", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("uni_seal_verified", "uni_status"),
            "Verify uni_seal_verified and uni_status on {device} after verify_uni_seal.",
        ),
        preconditions="Device idle, recovered, awake, and Uni tray closed. Cancellable.",
        returns={
            "uni_seal_verified": {"description": "Whether optical Uni seal inspection completed"},
            "uni_status": {"description": "Per-Uni seal status map (ok or leaky) revealed upon completion"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed inspection duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=partial(
            _bp_public_state,
            _UNCLE_STATE_FIELDS,
            {"positions": {}},
            {
                "tray_open": False,
                "lasers_ready": False,
                "uni_seal_verified": False,
                "uni_status": None,
                "standby": False,
            },
        ),
        faults=_UNCLE_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 5. proteinsimple_maurice

_maurice_require_closed = require_door_closed(
    action_label="operate Maurice",
    field="door_open",
    error_id="DoorOpen",
    message="{device} instrument door is open",
    fix="call close_door first",
    check="Verify that the instrument door of {device} is closed.",
)
_maurice_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_cartridge first",
)


def _maurice_require_cartridge(view, _values, checks):
    positions = view["state"].get("positions")
    if not isinstance(positions, dict):
        checks.append(f"Verify a cartridge is installed on {view['device']}.")
        return
    if "cartridge" not in positions or positions["cartridge"] is None:
        reject_official(
            "CartridgeMissing",
            f"no cartridge loaded on {view['device']}",
            "call load_labware --position cartridge first",
        )


def _maurice_project_cartridge_change(view, values, _checks):
    if values.get("position") == "cartridge":
        view["state"].update({
            "cartridge_primed": False,
            "cartridge_checked": False,
            "cartridge_ok": None,
            "remaining_guaranteed_injections": None,
        })


def _register_maurice_official():
    base = stations.OPT_IN_STATIONS[batch_biophysics.MAURICE]
    actions = dict(base.actions)
    run_batch = actions["run_batch"]
    actions["run_batch"] = replace(
        run_batch,
        require=chain_requires(_maurice_require_closed, _maurice_require_awake, run_batch.require),
        preconditions=(
            f"{run_batch.preconditions} Instrument door closed and awake; "
            "complete check_cartridge and prime_cartridge after installing a cartridge."
        ),
    )
    for lw_verb in ("load_labware", "unload_labware"):
        if lw_verb in actions:
            lw_act = actions[lw_verb]
            actions[lw_verb] = replace(
                lw_act,
                project=_chain_projects(lw_act.project, _maurice_project_cartridge_change),
            )
    actions["open_door"] = immediate_action(
        "open_door",
        "Open the Maurice instrument door (resets cartridge_primed and cartridge_checked).",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "open_door", ("door_open",)),
        project=project_updates({
            "door_open": True,
            "cartridge_primed": False,
            "cartridge_checked": False,
            "cartridge_ok": None,
            "remaining_guaranteed_injections": None,
        }),
        preconditions="Device idle (faulted allowed).",
        returns={"door_open": {"description": "Whether the instrument door is open"}},
    )
    actions["close_door"] = immediate_action(
        "close_door",
        "Close the Maurice instrument door before cartridge checks, priming, or runs.",
        allow_faulted=True,
        apply=partial(_bp_immediate_apply, "close_door", ("door_open",)),
        project=project_updates({"door_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={"door_open": {"description": "Whether the instrument door is open"}},
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Maurice instrument into standby (resets cartridge_primed).",
        apply=partial(_bp_immediate_apply, "standby", ("standby",)),
        project=project_updates({"standby": True, "cartridge_primed": False}),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Maurice instrument is in standby"}},
    )
    actions["prime_cartridge"] = external_job(
        "prime_cartridge",
        "Prime the installed capillary cartridge and electrolyte reservoirs.",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 120.0, 20.0, 300.0, "cartridge priming"),
        require=chain_requires(_maurice_require_closed, _maurice_require_cartridge),
        result=partial(_bp_prep_result, ("cartridge_primed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("cartridge_primed",),
            "Verify cartridge_primed on {device} after prime_cartridge.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, door closed, and cartridge installed. Cancellable.",
        returns={
            "cartridge_primed": {"description": "Whether cartridge priming met threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["check_cartridge"] = external_job(
        "check_cartridge",
        "Inspect installed cartridge remaining warranty injections and high-voltage health (reveals cartridge_ok only on completion).",
        measurement=False,
        cancellable=True,
        arguments=partial(_biacore_duration_args, 45.0, 10.0, 180.0, "cartridge check"),
        require=chain_requires(_maurice_require_closed, _maurice_require_cartridge),
        result=partial(
            _bp_prep_result,
            ("cartridge_checked", "cartridge_ok", "remaining_guaranteed_injections", "standby", "elapsed_s"),
        ),
        project_end=project_end_runtime(
            ("cartridge_checked", "cartridge_ok", "remaining_guaranteed_injections"),
            "Verify cartridge_checked and cartridge_ok on {device} after check_cartridge.",
        ),
        preconditions="Device idle, recovered, door closed, and cartridge installed. Cancellable.",
        returns={
            "cartridge_checked": {"description": "Whether cartridge inspection completed"},
            "cartridge_ok": {"description": "Whether the installed cartridge passed electrical health check"},
            "remaining_guaranteed_injections": {"description": "Remaining guaranteed injections on this cartridge"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed inspection duration", "unit": "s"},
        },
    )
    return register_official_station(
        base,
        public_state=partial(
            _bp_public_state,
            _MAURICE_STATE_FIELDS,
            {"positions": {}},
            {
                "door_open": False,
                "cartridge_primed": False,
                "cartridge_checked": False,
                "cartridge_ok": None,
                "remaining_guaranteed_injections": None,
                "standby": False,
            },
        ),
        faults=_MAURICE_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 6. protein_bli (Octet RH16)

def _bli_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _bli_public_state(obj):
    if obj is None:
        return preview_state(
            {"plate_id": None, "tray_open": False},
            {
                "biosensors_hydrated": False,
                "hydrated_s": 0.0,
                "plate_temperature_ready": False,
                "plate_temperature_c": 22.0,
                "standby": False,
            },
        )
    return pick(obj.inspect(), _BLI_STATE_FIELDS)


_bli_require_closed = require_door_closed(
    action_label="operate Octet BLI",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} tray is open",
    fix="call close_tray first",
    check="Verify that the tray of {device} is closed.",
)
_bli_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call hydrate_biosensors or equilibrate_plate_temperature first",
)


def _bli_hydrate_args(_device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            "biosensor hydration duration in buffer (default 600 s; >= 300 s cumulative required)",
            unit="s",
            minimum=30.0,
            maximum=1800.0,
            required=False,
        ) | {"default": 600.0},
    }


def _bli_equilibrate_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target assay plate temperature (default 30 C)",
            unit="°C",
            minimum=25.0,
            maximum=40.0,
            required=False,
        ) | {"default": 30.0},
        "duration_s": arg(
            "number",
            "plate temperature equilibration duration (default 120 s)",
            unit="s",
            minimum=15.0,
            maximum=600.0,
            required=False,
        ) | {"default": 120.0},
    }


def _bli_hydrate_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).hydrate_biosensors(duration_s=values.get("duration_s"))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _bli_equilibrate_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).equilibrate_plate_temperature(
            target_temperature_c=values.get("target_temperature_c"),
            duration_s=values.get("duration_s"),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _bli_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    dev.advance_to(session.workcell.time_s)
    try:
        raw = dev.standby()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"standby": bool(raw["standby"])}


def _protein_run_start(base_start, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _register_bli_official():
    base = protein_bli.STATION
    actions = dict(base.actions)
    open_act = actions["open_tray"]
    actions["open_tray"] = replace(
        open_act,
        project=_chain_projects(open_act.project, project_updates({"plate_temperature_ready": False})),
    )
    run_act = actions["run_bli"]
    actions["run_bli"] = replace(
        run_act,
        cancel="cancel",
        require=chain_requires(_bli_require_closed, _bli_require_awake, run_act.require),
        start=partial(_protein_run_start, run_act.start),
        result=partial(_protein_run_result, run_act.result),
        preconditions=(
            "Plate seated and unsealed, tray closed, device idle and awake; "
            "complete hydrate_biosensors (>= 300 s cumulative) and equilibrate_plate_temperature before run_bli. Cancellable."
        ),
    )
    actions["hydrate_biosensors"] = StationAction(
        name="hydrate_biosensors",
        description="Hydrate biosensor tips in assay buffer to eliminate dry-tip swelling drift.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_bli_hydrate_args,
        require=_bli_require_closed,
        start=_bli_hydrate_start,
        result=partial(_protein_prep_result, ("biosensors_hydrated", "hydrated_s", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("biosensors_hydrated", "hydrated_s"),
            "Verify biosensors_hydrated and hydrated_s on {device} after hydrate_biosensors.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray closed. Cancellable (cumulative hydration).",
        returns={
            "biosensors_hydrated": {"description": "Whether cumulative hydration reached >= 300 s"},
            "hydrated_s": {"description": "Cumulative biosensor hydration duration", "unit": "s"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed hydration duration in this job", "unit": "s"},
        },
    )
    actions["equilibrate_plate_temperature"] = StationAction(
        name="equilibrate_plate_temperature",
        description="Equilibrate the BLI assay plate chamber to the target kinetic temperature.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_bli_equilibrate_args,
        require=_bli_require_closed,
        start=_bli_equilibrate_start,
        result=partial(_protein_prep_result, ("plate_temperature_ready", "plate_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("plate_temperature_ready", "plate_temperature_c"),
            "Verify plate_temperature_ready and plate_temperature_c on {device} after equilibrate_plate_temperature.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray closed. Cancellable.",
        returns={
            "plate_temperature_ready": {"description": "Whether plate temperature equilibration met threshold"},
            "plate_temperature_c": {"description": "Plate chamber temperature after equilibration", "unit": "°C"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Octet BLI into standby (resets biosensors_hydrated, hydrated_s, and plate_temperature_ready).",
        apply=_bli_standby_apply,
        project=project_updates({
            "standby": True,
            "biosensors_hydrated": False,
            "hydrated_s": 0.0,
            "plate_temperature_ready": False,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Octet BLI is in standby"}},
    )
    station = replace(
        base,
        setup=_bli_setup,
        advance=_protein_advance,
        job_record=_protein_job_record,
        job_end=_protein_job_end,
        stop=_protein_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_bli_public_state,
        faults=_BLI_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 7. protein_nanodsf (Prometheus Panta)

def _nanodsf_setup(session, device):
    carrier = protein_nanodsf.setup(session, device)
    carrier.instrument.official_ops = True
    return carrier


def _nanodsf_public_state(obj):
    if obj is None:
        return preview_state(
            {"plate_id": None, "tray_open": False, "lid_id": None, "lid_port": "bench.lid"},
            {
                "discovery_completed": False,
                "recommended_excitation_power_pct": None,
                "stage_equilibrated": False,
                "stage_temperature_c": 22.0,
                "standby": False,
            },
        )
    state = protein_nanodsf.public_state(obj)
    state.update(pick(obj.instrument.inspect(), _NANODSF_EXTRA_STATE_FIELDS))
    return state


_nanodsf_require_closed = require_door_closed(
    action_label="operate Prometheus Panta",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} tray is open",
    fix="call close_tray first",
    check="Verify that the tray of {device} is closed.",
)
_nanodsf_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call discovery_scan or equilibrate_thermal_stage first",
)


def _nanodsf_require_lid(view, _values, checks):
    lid = view["state"].get("lid_id")
    if lid is None:
        reject_official(
            "CapillaryLidMissing",
            f"capillary lid is not loaded on {view['device']}",
            "open_tray and call load_labware --position lid first",
        )
    elif lid == "runtime_check":
        checks.append(f"Verify the capillary lid is loaded on {view['device']}.")


def _nanodsf_discovery_args(_device, _parameters, _plate):
    return {
        "wells": arg(
            "wells",
            "optional capillary positions (A1..B12); defaults to all filled capillaries on the seated chip",
            required=False,
        ),
        "duration_s": arg(
            "number",
            "discovery scan duration (default 30 s)",
            unit="s",
            minimum=10.0,
            maximum=120.0,
            required=False,
        ) | {"default": 30.0},
    }


def _nanodsf_discovery_validate(_view, values):
    wells = values.get("wells")
    if wells is not None and any(well[0] not in "AB" for well in wells):
        raise ValidationError(
            "wells",
            "The chip has capillary positions in rows A and B",
            "select wells from A1 to A12 and B1 to B12",
        )


def _nanodsf_stage_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target thermal stage temperature (default 25 C)",
            unit="°C",
            minimum=15.0,
            maximum=95.0,
            required=False,
        ) | {"default": 25.0},
        "duration_s": arg(
            "number",
            "thermal stage equilibration duration (default 60 s)",
            unit="s",
            minimum=15.0,
            maximum=300.0,
            required=False,
        ) | {"default": 60.0},
    }


def _nanodsf_discovery_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).discovery_scan(
            wells=values.get("wells"),
            duration_s=values.get("duration_s"),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    except ValueError as error:
        reject_official("CommandRejected", str(error), "seat a capillary chip with filled wells first")


def _nanodsf_stage_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).equilibrate_thermal_stage(
            target_temperature_c=values.get("target_temperature_c"),
            duration_s=values.get("duration_s"),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _nanodsf_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    dev.advance_to(session.workcell.time_s)
    try:
        raw = dev.standby()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"standby": bool(raw["standby"])}


def _register_nanodsf_official():
    base = protein_nanodsf.ENABLED_STATION
    actions = dict(base.actions)
    open_act = actions["open_tray"]
    actions["open_tray"] = replace(
        open_act,
        project=_chain_projects(
            open_act.project,
            project_updates({
                "discovery_completed": False,
                "recommended_excitation_power_pct": None,
                "stage_equilibrated": False,
            }),
        ),
    )
    run_act = actions["run_nanodsf"]
    actions["run_nanodsf"] = replace(
        run_act,
        cancel="cancel",
        require=chain_requires(_nanodsf_require_closed, _nanodsf_require_lid, _nanodsf_require_awake, run_act.require),
        start=partial(_protein_run_start, run_act.start),
        result=partial(_protein_run_result, run_act.result),
        preconditions=(
            "Chip seated and unsealed, capillary lid installed, tray closed, device idle and awake; "
            "complete discovery_scan and equilibrate_thermal_stage before run_nanodsf. Cancellable."
        ),
    )
    actions["discovery_scan"] = StationAction(
        name="discovery_scan",
        description="Locate loaded capillaries and determine optimal LED excitation power (revealed only on completion).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_nanodsf_discovery_args,
        validate=_nanodsf_discovery_validate,
        require=chain_requires(_nanodsf_require_closed, _nanodsf_require_lid),
        start=_nanodsf_discovery_start,
        result=partial(
            _protein_prep_result,
            ("discovery_completed", "capillaries_detected", "recommended_excitation_power_pct", "standby", "elapsed_s"),
        ),
        project_end=project_end_runtime(
            ("discovery_completed", "recommended_excitation_power_pct"),
            "Verify discovery_completed and recommended_excitation_power_pct on {device} after discovery_scan.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, tray closed, chip seated, and capillary lid installed. Cancellable.",
        returns={
            "discovery_completed": {"description": "Whether discovery scan completed"},
            "capillaries_detected": {"description": "Number of capillaries scanned"},
            "recommended_excitation_power_pct": {
                "description": "Recommended LED excitation power percentage (null on early cancel)",
                "unit": "%",
            },
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed discovery scan duration", "unit": "s"},
        },
    )
    actions["equilibrate_thermal_stage"] = StationAction(
        name="equilibrate_thermal_stage",
        description="Pre-equilibrate the nanoDSF thermal stage to eliminate start-of-ramp thermal lag.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_nanodsf_stage_args,
        require=_nanodsf_require_closed,
        start=_nanodsf_stage_start,
        result=partial(_protein_prep_result, ("stage_equilibrated", "stage_temperature_c", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("stage_equilibrated", "stage_temperature_c"),
            "Verify stage_equilibrated and stage_temperature_c on {device} after equilibrate_thermal_stage.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray closed. Cancellable.",
        returns={
            "stage_equilibrated": {"description": "Whether thermal stage equilibration met threshold"},
            "stage_temperature_c": {"description": "Thermal stage temperature after equilibration", "unit": "°C"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the Prometheus Panta into standby (resets discovery_completed and stage_equilibrated).",
        apply=_nanodsf_standby_apply,
        project=project_updates({
            "standby": True,
            "discovery_completed": False,
            "recommended_excitation_power_pct": None,
            "stage_equilibrated": False,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the Prometheus Panta is in standby"}},
    )
    station = replace(
        base,
        setup=_nanodsf_setup,
        advance=_protein_advance,
        job_record=_protein_job_record,
        job_end=_protein_job_end,
        stop=_protein_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_nanodsf_public_state,
        faults=_NANODSF_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- 8. protein_sec (AKTA pure 25 L + F9-C)

def _legacy_sec_v1(session):
    return (
        getattr(session, "task", None) == "official_ops_akta_sec_fraction_v1"
        and getattr(session, "task_version", 1) <= 1
    )


def _sec_telemetry(obj, *, flow_rate=None, column=None, active_command=None, now_s=None, tag="read"):
    """Noisy public AKTA pressure (MPa) and C9n conductivity (mS/cm) from public state and time only."""
    from labdojo.simulator.protein_characterization import (
        OFFICIAL_OPS_DEFAULTS,
        PARAMETER_EVIDENCE,
        SEC_COLUMNS,
    )

    dev = _protein_dev(obj)
    view = dev.inspect()
    active_id = view.get("active_job")
    active_job = dev.job_result(active_id) if active_id is not None else None
    cmd = active_command if active_command is not None else (active_job.get("command") if active_job else None)
    active_params = (active_job.get("parameters") or {}) if active_job else {}
    default_col = str(PARAMETER_EVIDENCE["sec.default_column"]["value"])
    col = column or active_params.get("column") or view.get("equilibrated_column") or default_col
    if col not in SEC_COLUMNS:
        col = default_col
    _, rec_flow, max_flow, _ = SEC_COLUMNS[col]
    flow = float(flow_rate if flow_rate is not None else active_params.get("flow_rate", rec_flow))
    t = float(view.get("time_s", 0.0) if now_s is None else now_s)
    standby = bool(view.get("standby", False))
    tray_open = bool(view.get("tray_open", False))
    primed = bool(view.get("pumps_primed", False))
    equil = bool(view.get("column_equilibrated", False))
    equil_cv = float(view.get("equilibrated_cv", 0.0))

    rng = Random(
        f"{view.get('device_id', 'sec')}:sec_telemetry:{tag}:{round(t, 6)}:{cmd}:{col}:{round(flow, 6)}:"
        f"{int(standby)}:{int(tray_open)}:{int(primed)}:{int(equil)}:{round(equil_cv, 3)}"
    )
    if standby or tray_open:
        pressure = max(0.0, rng.gauss(0.0, 0.002))
    elif cmd == "prime_pumps":
        pressure = max(0.01, rng.gauss(0.12, 0.012))
    elif cmd in ("run_sec", "equilibrate_column"):
        base_mpa = 0.10 + 2.40 * (flow / max_flow)
        if not primed:
            pressure = max(0.0, rng.gauss(base_mpa * 0.85, 0.045))
        else:
            pressure = max(0.0, rng.gauss(base_mpa, 0.015))
    elif primed and equil:
        pressure = max(0.0, rng.gauss(0.15, 0.008))
    elif primed:
        pressure = max(0.0, rng.gauss(0.08, 0.010))
    else:
        pressure = max(0.0, rng.gauss(0.02, 0.006))

    min_cv = float(OFFICIAL_OPS_DEFAULTS["sec.equilibrate_min_cv"])
    if standby:
        conductivity = max(0.0, rng.gauss(0.45, 0.03))
    elif equil:
        conductivity = max(0.0, rng.gauss(16.0, 0.05))
    elif equil_cv > 0.0:
        frac = min(1.0, equil_cv / min_cv)
        conductivity = max(0.0, rng.gauss(0.45 + (16.0 - 0.45) * frac, 0.10))
    elif primed:
        conductivity = max(0.0, rng.gauss(6.0, 0.18))
    else:
        conductivity = max(0.0, rng.gauss(0.45, 0.04))

    return {
        "system_pressure_mpa": round(pressure, 3),
        "conductivity_ms_cm": round(conductivity, 3),
    }


def _sec_setup(session, device):
    collector = protein_sec.setup(session, device)
    collector.instrument.official_ops = True
    expose = not _legacy_sec_v1(session)
    collector.expose_sec_telemetry = expose
    collector.instrument.expose_sec_telemetry = expose
    collector.instrument.sec_run_telemetry = {}
    return collector


def _sec_run_start(base_start, device_obj, values, settings):
    kernel_id = _protein_run_start(base_start, device_obj, values, settings)
    if getattr(device_obj, "expose_sec_telemetry", True):
        rec = device_obj.job_result(kernel_id)
        params = rec.get("parameters") or {}
        cache_map = getattr(device_obj, "sec_run_telemetry", None)
        if cache_map is None:
            cache_map = {}
            device_obj.sec_run_telemetry = cache_map
        cache_map[kernel_id] = _sec_telemetry(
            device_obj,
            flow_rate=params.get("flow_rate"),
            column=params.get("column"),
            active_command="run_sec",
            now_s=rec.get("expected_finish_s"),
            tag="run_sec",
        )
    return kernel_id


def _sec_run_result_extra(session, job):
    if job.status != "completed":
        return {}
    raw = job.record.get("result")
    if isinstance(raw, dict) and raw.get("cancelled") is True:
        return {}
    dev = session.device_object(job.device)
    if dev is None or not getattr(dev, "expose_sec_telemetry", True):
        return {}
    snap = getattr(dev, "sec_run_telemetry", {}).get(job.kernel_id)
    return dict(snap) if snap else {}


def _sec_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "plate_id": None,
                "tray_open": False,
                "collector_id": None,
                "cassette_extended": False,
                "fraction_plate_port": "bench.fractions",
                "fraction_positions_used": [],
            },
            {
                "pumps_primed": False,
                "column_equilibrated": False,
                "equilibrated_column": None,
                "equilibrated_cv": 0.0,
                "uv_zeroed": False,
                "standby": False,
                "system_pressure_mpa": 0.0,
                "conductivity_ms_cm": 0.45,
            },
        )
    state = protein_sec.public_state(obj)
    state.update(pick(obj.instrument.inspect(), _SEC_EXTRA_STATE_FIELDS))
    if getattr(obj, "expose_sec_telemetry", True):
        state.update(_sec_telemetry(obj, tag="read"))
    return state


def _sec_run_result(base_result, record, elapsed_s):
    out = _protein_run_result(base_result, record, elapsed_s)
    raw = record.get("result")
    if isinstance(raw, dict) and raw.get("cancelled") is not True:
        out.update(pick(raw, _SEC_TELEMETRY_FIELDS))
    return out


_sec_require_closed = require_door_closed(
    action_label="operate AKTA SEC",
    field="tray_open",
    error_id="TrayOpen",
    message="{device} tray door is open",
    fix="call close_tray first",
    check="Verify that the tray door of {device} is closed.",
)
_sec_require_awake = require_not_standby(
    message="{device} is in standby",
    fix="call prime_pumps first",
)


def _sec_require_cassette_retracted_official(view, _values, checks):
    if view["state"].get("cassette_extended") is True:
        reject_official(
            "CassetteExtended",
            f"fraction cassette is extended on {view['device']}",
            f"call {view['device']} retract_cassette first",
        )
    elif view["state"].get("cassette_extended") == "runtime_check":
        checks.append(f"Verify the fraction cassette is retracted on {view['device']}.")


def _sec_require_collector_official(view, _values, checks):
    if view["state"].get("collector_id") is None:
        reject_official(
            "CollectorMissing",
            f"no fraction plate loaded on {view['device']}",
            "open_tray, extend_cassette, and call load_labware --position fractions first",
        )
    elif view["state"].get("collector_id") == "runtime_check":
        checks.append(f"Verify a fraction plate is loaded on {view['device']}.")


def _sec_close_tray_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    dev.advance_to(session.workcell.time_s)
    try:
        dev.close_tray()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _sec_prime_args(_device, _parameters, _plate):
    return {
        "duration_s": arg(
            "number",
            "system pump priming duration (default 90 s; >= 60 s required)",
            unit="s",
            minimum=15.0,
            maximum=300.0,
            required=False,
        ) | {"default": 90.0},
    }


def _sec_equilibrate_args(_device, _parameters, _plate):
    return {
        "column": arg(
            "string",
            f"Superdex column model (default {_sec_default_column()})",
            enum=list(_sec_column_names()),
            required=False,
        ) | {"default": _sec_default_column()},
        "column_volumes": arg(
            "number",
            "equilibration buffer volume in column volumes (default 2.0 CV; >= 1.5 CV required)",
            unit="CV",
            minimum=0.2,
            maximum=5.0,
            required=False,
        ) | {"default": 2.0},
        "flow_rate": arg(
            "number",
            "optional equilibration flow rate within the selected column pressure limit",
            unit="mL/min",
            minimum=0.001,
            maximum=25.0,
            required=False,
        ),
    }


def _sec_equilibrate_validate(_view, values):
    from labdojo.simulator.protein_characterization import SEC_COLUMNS

    col = values.get("column", _sec_default_column())
    if col not in SEC_COLUMNS:
        raise ValidationError("column", f"Unknown SEC column {col!r}", f"use one of {', '.join(SEC_COLUMNS)}")
    if "flow_rate" in values:
        _, _, max_flow, _ = SEC_COLUMNS[col]
        if values["flow_rate"] > max_flow:
            raise ValidationError("flow_rate", "Flow exceeds the selected column limit", "lower the flow rate")


def _sec_prime_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).prime_pumps(duration_s=values.get("duration_s"))
    except pd.OfficialOpsError as error:
        _translate_official_error(error)


def _sec_equilibrate_start(obj, _device, values, _settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return _protein_dev(obj).equilibrate_column(
            column=values.get("column"),
            column_volumes=values.get("column_volumes"),
            flow_rate=values.get("flow_rate"),
        )
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    except ValueError as error:
        reject_official("CommandRejected", str(error), "check column and flow_rate limits")


def _sec_autozero_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    dev.advance_to(session.workcell.time_s)
    try:
        raw = dev.autozero_uv()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"uv_zeroed": bool(raw["uv_zeroed"]), "baseline_offset_mau": float(raw["baseline_offset_mau"])}


def _sec_standby_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    dev.advance_to(session.workcell.time_s)
    try:
        raw = dev.standby()
    except pd.OfficialOpsError as error:
        _translate_official_error(error)
    return {"standby": bool(raw["standby"])}


def _register_sec_official():
    base = stations.OPT_IN_STATIONS["protein_sec"]
    actions = dict(base.actions)
    close_act = actions["close_tray"]
    actions["close_tray"] = replace(
        close_act,
        require=chain_requires(_sec_require_cassette_retracted_official, close_act.require),
        apply=_sec_close_tray_apply,
    )
    run_act = actions["run_sec"]
    actions["run_sec"] = replace(
        run_act,
        cancel="cancel",
        require=chain_requires(
            _sec_require_closed,
            _sec_require_cassette_retracted_official,
            _sec_require_collector_official,
            _sec_require_awake,
            run_act.require,
        ),
        start=partial(_sec_run_start, run_act.start),
        result=partial(_sec_run_result, run_act.result),
        result_extra=_sec_run_result_extra,
        project_end=project_end_runtime(
            ("uv_zeroed",),
            "Verify uv_zeroed on {device} after run_sec (UV zero resets after each elution).",
        ),
        preconditions=(
            "Sample vial seated and unsealed, tray closed, cassette retracted, fresh fraction plate installed, "
            "device idle and awake; complete prime_pumps, equilibrate_column (>= 1.5 CV), and autozero_uv. Cancellable."
        ),
        returns={
            **run_act.returns,
            "system_pressure_mpa": {"unit": "MPa", "description": "Noisy public AKTA system pump backpressure during elution"},
            "conductivity_ms_cm": {"unit": "mS/cm", "description": "Noisy public C9n mobile-phase conductivity during elution"},
        },
    )
    actions["prime_pumps"] = StationAction(
        name="prime_pumps",
        description="Purge air bubbles from the AKTA A/B system pump heads before chromatography.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_sec_prime_args,
        require=_sec_require_closed,
        start=_sec_prime_start,
        result=partial(_protein_prep_result, ("pumps_primed", "standby", "elapsed_s")),
        project_end=project_end_runtime(
            ("pumps_primed",),
            "Verify pumps_primed on {device} after prime_pumps.",
            updates={"standby": False},
        ),
        preconditions="Device idle, recovered, and tray door closed. Cancellable.",
        returns={
            "pumps_primed": {"description": "Whether pump priming met the >= 60 s bubble-purge threshold"},
            "standby": {"description": "Whether the instrument remains in standby"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    actions["equilibrate_column"] = StationAction(
        name="equilibrate_column",
        description="Equilibrate the selected Superdex SEC column in running buffer (>= 1.5 CV cumulative required).",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_sec_equilibrate_args,
        validate=_sec_equilibrate_validate,
        require=chain_requires(_sec_require_closed, _sec_require_awake),
        start=_sec_equilibrate_start,
        result=partial(_protein_prep_result, ("column_equilibrated", "equilibrated_column", "equilibrated_cv", "elapsed_s")),
        project_end=project_end_runtime(
            ("column_equilibrated", "equilibrated_column", "equilibrated_cv"),
            "Verify column_equilibrated, equilibrated_column, and equilibrated_cv on {device} after equilibrate_column.",
        ),
        preconditions="Device idle, recovered, awake, and tray door closed. Cancellable (cumulative per column).",
        returns={
            "column_equilibrated": {"description": "Whether cumulative equilibration reached >= 1.5 CV for this column"},
            "equilibrated_column": {"description": "Column model equilibrated"},
            "equilibrated_cv": {"description": "Cumulative column volumes equilibrated on this column", "unit": "CV"},
            "elapsed_s": {"description": "Elapsed equilibration duration", "unit": "s"},
        },
    )
    actions["autozero_uv"] = immediate_action(
        "autozero_uv",
        "Auto-zero the U9-L UV 280 nm detector baseline prior to SEC injection.",
        require=chain_requires(_sec_require_closed, _sec_require_awake),
        apply=_sec_autozero_apply,
        project=project_updates({"uv_zeroed": True}),
        preconditions="Device idle, recovered, awake, and tray door closed.",
        returns={
            "uv_zeroed": {"description": "Whether the UV 280 nm detector baseline is zeroed"},
            "baseline_offset_mau": {"description": "Residual public UV baseline offset after zeroing", "unit": "mAU"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Place the AKTA SEC system into standby (resets pumps_primed, column_equilibrated, and uv_zeroed).",
        apply=_sec_standby_apply,
        project=project_updates({
            "standby": True,
            "pumps_primed": False,
            "column_equilibrated": False,
            "equilibrated_column": None,
            "equilibrated_cv": 0.0,
            "uv_zeroed": False,
        }),
        preconditions="Device idle and recovered.",
        returns={"standby": {"description": "Whether the AKTA SEC system is in standby"}},
    )
    station = replace(
        base,
        setup=_sec_setup,
        advance=_protein_advance,
        job_record=_protein_job_record,
        job_end=_protein_job_end,
        stop=_protein_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_sec_public_state,
        faults=_SEC_OFFICIAL_FAULTS,
        actions=actions,
    )


BIACORE_OFFICIAL = _register_biacore_official()
ITC_OFFICIAL = _register_itc_official()
DLS_OFFICIAL = _register_dls_official()
UNCLE_OFFICIAL = _register_uncle_official()
MAURICE_OFFICIAL = _register_maurice_official()
BLI_OFFICIAL = _register_bli_official()
NANODSF_OFFICIAL = _register_nanodsf_official()
SEC_OFFICIAL = _register_sec_official()

_SPR_OFFICIAL_FAULTS = _BIACORE_OFFICIAL_FAULTS
_spr_public_state = BIACORE_OFFICIAL.public_state
_itc_public_state = ITC_OFFICIAL.public_state
_dls_public_state = DLS_OFFICIAL.public_state
_uncle_public_state = UNCLE_OFFICIAL.public_state
_maurice_public_state = MAURICE_OFFICIAL.public_state


def register_stage3b2():
    """Return the eight Wave 3B-2 official_ops stations (already registered on import)."""
    return (
        BIACORE_OFFICIAL,
        ITC_OFFICIAL,
        DLS_OFFICIAL,
        UNCLE_OFFICIAL,
        MAURICE_OFFICIAL,
        BLI_OFFICIAL,
        NANODSF_OFFICIAL,
        SEC_OFFICIAL,
    )


STAGE3B2_STATIONS = register_stage3b2()
