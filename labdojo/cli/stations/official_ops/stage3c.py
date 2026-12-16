"""Stage 3A-3a and 3A-3b official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for the seven non-biological
instruments (aligned with docs/design/official_instrument_cli_plan.md Section 8.0 to 8.6
and strict validate_cli_guard public-only lazy-import rules):
  - powder_dosing_station (Quantos Q2 + XPE206DR): zero_balance + shield/labware resets
  - liconic_stx44_dc2sa / liconic_stx44_dfsa (StoreX): open_transfer_gate,
    close_transfer_gate (faulted-safe), GateClosed interlock on store/retrieve
  - biotage_selekt (Selekt UI): cancellable prime_lines, flush_column
  - radleys_mya4 (Control Pad): cancellable purge_inert_gas, cool_down,
    TemperatureUnsafe (> 50 C) interlock on unload_labware
  - thermo_orbitrapexploris (Xcalibur): cancellable check_mass_calibration, standby_source
  - sciex_pa800 (32 Karat): cancellable rinse_capillary, standby
"""

from dataclasses import replace
from functools import cache, partial

from labdojo.cli import stations
from labdojo.simulator.device_commands import arg

from .. import batch_analytical, batch_compound, batch_physchem, storex
from ..batch_common import external_job
from ..common import reject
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
    require_flag,
    require_not_standby,
)


# ---------------------------------------------------------------- fault tables & field projections

_QUANTOS_ZERO_FIELDS = ("state", "draft_shield_open", "balance_zeroed")
_STOREX_GATE_FIELDS = ("transfer_gate_open", "auto_gate_open")

_SELEKT_PRIME_FIELDS = ("lines_primed", "primed_ml", "elapsed_s")
_SELEKT_FLUSH_FIELDS = ("flushed_cv", "elapsed_s")

_MYA4_PURGE_FIELDS = ("zones", "purged", "purged_zones", "elapsed_s")
_MYA4_COOL_FIELDS = ("zones", "target_temperature_c", "zone_temperatures_c", "elapsed_s")

_ORBITRAP_CAL_FIELDS = ("completed", "mass_calibrated", "standby", "elapsed_s")
_ORBITRAP_STANDBY_FIELDS = ("mode", "standby", "mass_calibrated")

_PA800_RINSE_FIELDS = ("rinsed", "rinsed_volumes", "standby", "elapsed_s")
_PA800_STANDBY_FIELDS = ("mode", "standby", "rinsed")

_QUANTOS_OFFICIAL_FAULTS = {
    "AccessOpen": fault_spec(
        "The draft shield of the powder dosing station is open.",
        "call close_draft_shield first",
    ),
}

_STOREX_OFFICIAL_FAULTS = {
    "GateClosed": fault_spec(
        "The StoreX transfer gate is closed.",
        "call open_transfer_gate before store or retrieve",
    ),
}

_MYA4_OFFICIAL_FAULTS = {
    "TemperatureUnsafe": fault_spec(
        "The Mya 4 zone or vessel exceeds the 50 °C safe unloading limit.",
        "run cool_down before unloading",
    ),
}

_ORBITRAP_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The Orbitrap Exploris 240 source is in standby.",
        "call check_mass_calibration before acquiring",
    ),
}

_PA800_OFFICIAL_FAULTS = {
    "DeviceInStandby": fault_spec(
        "The PA 800 Plus is in standby.",
        "call rinse_capillary before running",
    ),
}


@cache
def _mya4_ambient_c():
    from labdojo.simulator.synthesis import constants

    return float(constants.AMBIENT_C)


@cache
def _pa800_default_rinse_cv():
    from labdojo.simulator.analytical import constants

    return float(constants.PARAMETERS["ce.rinse_min_capillary_volumes"]["value"])


def _synthesis_official_args(asset, verb, device, parameters, plate):
    cls = batch_physchem.station_class(batch_physchem.synthesis_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS.get(verb) or cls.OFFICIAL_OPS_IMMEDIATE[verb]
    return {
        name: batch_physchem.to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=False)
        for name, spec in cmd["arguments"].items()
    }


def _synthesis_official_validate(asset, verb, view, values):
    cls = batch_physchem.station_class(batch_physchem.synthesis_module, asset)
    cmd = cls.OFFICIAL_OPS_COMMANDS.get(verb) or cls.OFFICIAL_OPS_IMMEDIATE[verb]
    for name, spec in cmd["arguments"].items():
        if name in values:
            batch_physchem.checked_native(name, spec, values[name], cls.POSITIONS)


def _chain_projects(*hooks):
    active = tuple(hook for hook in hooks if hook is not None)
    if not active:
        return None

    def project(view, values, checks):
        for hook in active:
            hook(view, values, checks)

    return project


# ---------------------------------------------------------------- powder_dosing_station

def _quantos_setup(base_setup, session, device):
    obj = base_setup(session, device)
    obj.expose_quantos_v2_readout = getattr(session, "task_version", 1) >= 2
    return obj


def _quantos_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "draft_shield_open": False,
                "loaded": {"autosampler": None, "dosing_head": None},
                "head_remaining_mg": None,
            },
            {"balance_zeroed": False, "display_weight_mg": None, "stable": True},
        )
    state = batch_compound.public_state(obj)
    state["balance_zeroed"] = bool(state["balance_zeroed"])
    if not getattr(obj, "expose_quantos_v2_readout", False):
        state.pop("display_weight_mg", None)
        state.pop("stable", None)
    return state


def _quantos_zero_apply(session, device, values):
    obj = session.station_object(device)
    reply = obj.layer.call(obj.layer_device, "zero_balance")
    return pick(reply["result"], _QUANTOS_ZERO_FIELDS)


_quantos_require_shield_closed = require_door_closed(
    action_label="zero_balance",
    field="draft_shield_open",
    error_id="AccessOpen",
    message="the draft shield of {device} is open",
    fix="call close_draft_shield first",
    check="Verify that the draft shield of {device} is closed before zeroing the balance.",
)


def _quantos_dose_check(view, values, checks):
    if view["state"].get("balance_zeroed") is not True:
        checks.append(
            f"Verify balance_zeroed on {view['device']} before dosing to avoid zero-offset bias."
        )


def _quantos_reset_zero_project(view, values, checks):
    view["state"]["balance_zeroed"] = False
    if "display_weight_mg" in view["state"]:
        view["state"]["display_weight_mg"] = None
        view["state"]["stable"] = False


def _quantos_display_project(stable):
    def project(view, values, checks):
        if "display_weight_mg" in view["state"]:
            view["state"]["display_weight_mg"] = None
            view["state"]["stable"] = stable

    return project


def _register_quantos_official():
    base = stations.OPT_IN_STATIONS["powder_dosing_station"]
    actions = dict(base.actions)
    open_shield = actions["open_draft_shield"]
    actions["open_draft_shield"] = replace(
        open_shield,
        project=_chain_projects(open_shield.project, _quantos_reset_zero_project),
    )
    close_shield = actions["close_draft_shield"]
    actions["close_draft_shield"] = replace(
        close_shield,
        project=_chain_projects(close_shield.project, _quantos_display_project(True)),
    )
    for verb in ("load_labware", "unload_labware"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            project=_chain_projects(act.project, _quantos_reset_zero_project),
        )
    dose = actions["dose"]
    actions["dose"] = replace(
        dose,
        require=chain_requires(dose.require, _quantos_dose_check),
        returns=dose.returns | {"balance_zeroed": {"description": "Whether the balance was zeroed before dosing"}},
        preconditions=(
            "Device idle, draft shield closed, vial rack and dosing head loaded; "
            "call zero_balance after closing the draft shield or changing labware for bias-free dosing."
        ),
    )
    actions["zero_balance"] = immediate_action(
        "zero_balance",
        "Zero and tare the analytical balance with the draft shield closed before dosing.",
        require=_quantos_require_shield_closed,
        apply=_quantos_zero_apply,
        project=_chain_projects(project_updates({"balance_zeroed": True}), _quantos_display_project(True)),
        preconditions="Device idle, recovered, and draft shield closed.",
        returns={
            "state": {"description": "Device state after zeroing"},
            "draft_shield_open": {"description": "Whether the draft shield is open"},
            "balance_zeroed": {"description": "Whether the balance is zeroed for dosing"},
        },
    )
    return register_official_station(
        replace(base, setup=partial(_quantos_setup, base.setup)),
        public_state=_quantos_public_state,
        faults=_QUANTOS_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- liconic_stx44_dc2sa & liconic_stx44_dfsa

def _storex_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "auto_gate_open": False,
                "slots": dict.fromkeys(storex.slots()),
                "stored_since_s": {},
                "transfer_port": None,
                "transfer_job": None,
            },
            {"transfer_gate_open": False},
        )
    state = storex.public_state(obj)
    raw = obj.inspect()
    # LiCONiC STX manual §§7.9, 7.10 and 8.3: chamber display and alarm indication.
    # One decimal is the simulator display precision. Bias and event details stay private.
    return state | {
        "transfer_gate_open": bool(raw["transfer_gate_open"]),
        "displayed_temperature_c": round(raw["temperature_c"], 1),
        "climate_alarm_active": raw["alarm"] == "climate_alarm",
    }


def _storex_open_gate_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.open_transfer_gate(now_s=obj.clock.time_s)
    return pick(raw, _STOREX_GATE_FIELDS)


def _storex_close_gate_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.close_transfer_gate(now_s=obj.clock.time_s)
    return pick(raw, _STOREX_GATE_FIELDS)


def _storex_move_require(state, port, _role, checks):
    if port != state["transfer_port"]:
        reject("CommandRejected", "Stored plates require retrieval to the transfer station",
               "Retrieve the plate and wait for the transfer to finish")
    if state.get("transfer_job") is not None:
        reject("CommandRejected", "The automatic gate is busy", "Wait for the StoreX job to finish")


_storex_require_gate_open = require_flag(
    "transfer_gate_open",
    False,
    error_id="GateClosed",
    message="{device} transfer gate is closed",
    fix="call open_transfer_gate before store or retrieve",
    check="Verify that the transfer gate on {device} is open before transferring.",
)


def _storex_official_project(view, values, checks):
    record, state = view["devices"][view["device"]], view["state"]
    job = record["active_job"]
    if job is None:
        return
    slot = values["slot"]
    state["transfer_job"] = {
        "job": job["job"],
        "slot": slot,
        "plate_id": state["plate_id"] if job["action"] == "store" else state["slots"][slot],
    }


def _storex_official_project_end(view, checks):
    record, state = view["devices"][view["device"]], view["state"]
    job = record["active_job"]
    if "storex_finished_s" in view:
        storex.project_finish(view, job, view["storex_finished_s"], close_gate=False)
    else:
        job["status"] = state["state"] = "running"


def _register_storex_official(asset):
    base = stations.OPT_IN_MODES[(asset, "storage")]
    actions = dict(base.actions)
    for verb in ("store", "retrieve"):
        act = actions[verb]
        actions[verb] = replace(
            act,
            require=chain_requires(_storex_require_gate_open, act.require),
            project=_storex_official_project,
            project_end=_storex_official_project_end,
            preconditions=(
                "Idle, transfer_gate_open=true, a plate at the transfer station and an empty storage slot."
                if verb == "store"
                else "Idle, transfer_gate_open=true, an occupied storage slot and an empty transfer station."
            ),
        )
    actions["open_transfer_gate"] = immediate_action(
        "open_transfer_gate",
        "Explicitly open the StoreX transfer gate before storing or retrieving a plate (starts warm-air leak).",
        apply=_storex_open_gate_apply,
        project=project_updates({"transfer_gate_open": True, "auto_gate_open": True}),
        preconditions="Device idle and recovered.",
        returns={
            "transfer_gate_open": {"description": "Whether the transfer gate is open"},
            "auto_gate_open": {"description": "Synchronized automatic gate state"},
        },
    )
    actions["close_transfer_gate"] = immediate_action(
        "close_transfer_gate",
        "Close the StoreX transfer gate to resume chamber temperature recovery (allowed while faulted).",
        allow_faulted=True,
        apply=_storex_close_gate_apply,
        project=project_updates({"transfer_gate_open": False, "auto_gate_open": False}),
        preconditions="Device idle (faulted allowed).",
        returns={
            "transfer_gate_open": {"description": "Whether the transfer gate is open"},
            "auto_gate_open": {"description": "Synchronized automatic gate state"},
        },
    )
    return register_official_station(
        replace(base, move_require=_storex_move_require),
        public_state=_storex_public_state,
        faults=_STOREX_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- biotage_selekt

def _selekt_public_state(obj, *, legacy=False):
    if obj is None:
        state = preview_state(
            {"tray": {}},
            {"lines_primed": False, "primed_ml": 0.0, "flushed_cv": 0.0},
        )
        if legacy:
            state["column_clean"] = True
        return state

    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "lines_primed": bool(raw["lines_primed"]),
        "primed_ml": float(raw["primed_ml"]),
        "flushed_cv": float(raw["flushed_cv"]),
    })
    if legacy:
        state["column_clean"] = bool(raw["column_clean"])
    return state


def _selekt_prime_result(record, elapsed_s):
    raw = record.get("result")
    return pick(raw, _SELEKT_PRIME_FIELDS) if isinstance(raw, dict) else {}


def _selekt_flush_result(record, elapsed_s, *, legacy=False):
    raw = record.get("result")
    fields = ("column_clean", *_SELEKT_FLUSH_FIELDS) if legacy else _SELEKT_FLUSH_FIELDS
    return pick(raw, fields) if isinstance(raw, dict) else {}


def _selekt_official_actions(base_station, *, legacy=False):
    base_actions = dict(base_station.actions)
    start_run = base_actions["start_run"]
    fields = ("column_clean", "flushed_cv") if legacy else ("flushed_cv",)
    base_actions["start_run"] = replace(
        start_run,
        project_end=project_end_runtime(
            fields,
            "Verify column_clean and flushed_cv carryover status on {device} after start_run."
            if legacy else "Read the run status and result on {device} after start_run.",
        ),
        preconditions=(
            "Device idle and recovered; sample loaded at 'sample'; "
            "prime_lines before gradient runs and flush_column before reusing a cartridge."
        ),
    )
    base_actions["prime_lines"] = external_job(
        "prime_lines",
        "Prime solvent lines to waste to clear trapped air before running a gradient.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "biotage_selekt", "prime_lines"),
        validate=partial(_synthesis_official_validate, "biotage_selekt", "prime_lines"),
        result=_selekt_prime_result,
        project_end=project_end_runtime(
            ("lines_primed", "primed_ml"),
            "Verify lines_primed and primed_ml on {device} after prime_lines.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "lines_primed": {"description": "Whether cumulative priming volume reached threshold"},
            "primed_ml": {"description": "Cumulative primed solvent volume", "unit": "mL"},
            "elapsed_s": {"description": "Elapsed priming duration", "unit": "s"},
        },
    )
    flush_returns = {
        "flushed_cv": {"description": "Cumulative flush volume in column volumes", "unit": "CV"},
        "elapsed_s": {"description": "Elapsed flushing duration", "unit": "s"},
    }
    if legacy:
        flush_returns = {
            "column_clean": {"description": "Whether cartridge carryover residue was cleared"},
            **flush_returns,
        }
    base_actions["flush_column"] = external_job(
        "flush_column",
        "Flush the cartridge with clean solvent to remove retained carryover before reuse."
        if legacy else "Flush the cartridge before reuse and report the delivered flush volume.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "biotage_selekt", "flush_column"),
        validate=partial(_synthesis_official_validate, "biotage_selekt", "flush_column"),
        result=partial(_selekt_flush_result, legacy=legacy),
        project_end=project_end_runtime(
            fields,
            "Verify column_clean and flushed_cv on {device} after flush_column."
            if legacy else "Check the flush job status and delivered volume on {device}.",
        ),
        preconditions="Device idle and recovered.",
        returns=flush_returns,
    )
    return base_actions


def _register_selekt_official():
    base = stations.OPT_IN_STATIONS["biotage_selekt"]
    return register_official_station(
        base,
        public_state=_selekt_public_state,
        faults={},
        actions=batch_physchem.DeferredActions(partial(_selekt_official_actions, base)),
    )


@cache
def selekt_flash_v1_station():
    """Frozen projection for version 1 of the Selekt flash task."""
    asset = "biotage_selekt"
    return replace(
        stations.OPT_IN_MODES[asset, "official_ops"],
        public_state=partial(_selekt_public_state, legacy=True),
        actions=batch_physchem.DeferredActions(
            partial(_selekt_official_actions, stations.OPT_IN_STATIONS[asset], legacy=True),
        ),
    )


# ---------------------------------------------------------------- radleys_mya4

def _mya4_public_state(obj):
    if obj is None:
        ambient = _mya4_ambient_c()
        return preview_state(
            {"tray": {}},
            {
                "purged_zones": [],
                "zone_temperatures_c": {str(z): ambient for z in range(1, 5)},
                "safe_to_unload": {str(z): True for z in range(1, 5)},
            },
        )
    state = batch_physchem.public_state(obj)
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state.update({
        "purged_zones": [int(z) for z in raw["purged_zones"]],
        "zone_temperatures_c": {str(k): float(v) for k, v in raw["zone_temperatures_c"].items()},
        "safe_to_unload": {str(k): bool(v) for k, v in raw["safe_to_unload"].items()},
    })
    return state


def _mya4_purge_result(record, elapsed_s):
    raw = record.get("result")
    return pick(raw, _MYA4_PURGE_FIELDS) if isinstance(raw, dict) else {}


def _mya4_cool_result(record, elapsed_s):
    raw = record.get("result")
    return pick(raw, _MYA4_COOL_FIELDS) if isinstance(raw, dict) else {}


def _mya4_require_safe_unload(view, values, checks):
    pos = str(values["position"])
    safe_map = view["state"].get("safe_to_unload")
    if safe_map is None:
        checks.append(
            f"Verify that zone {pos} on {view['device']} is at or below 50 °C (safe_to_unload) before unloading."
        )
        return
    if isinstance(safe_map, dict):
        safe = safe_map.get(pos)
        if safe is False:
            reject_official(
                "TemperatureUnsafe",
                f"zone {pos} on {view['device']} exceeds the 50 °C safe unloading limit",
                "run cool_down before unloading",
            )
        elif safe is None:
            checks.append(
                f"Verify that zone {pos} on {view['device']} is at or below 50 °C before unloading."
            )


def _mya4_discard_purged_project(view, values, checks):
    purged = view["state"].get("purged_zones")
    if isinstance(purged, list):
        try:
            pos_int = int(values["position"])
        except (TypeError, ValueError):
            return
        view["state"]["purged_zones"] = [z for z in purged if z != pos_int]


def _mya4_official_actions(base_station):
    base_actions = dict(base_station.actions)
    load_act = base_actions["load_labware"]
    base_actions["load_labware"] = replace(
        load_act,
        project=_chain_projects(load_act.project, _mya4_discard_purged_project),
    )
    unload_act = base_actions["unload_labware"]
    base_actions["unload_labware"] = replace(
        unload_act,
        require=chain_requires(_mya4_require_safe_unload, unload_act.require),
        project=_chain_projects(unload_act.project, _mya4_discard_purged_project),
        preconditions="Device idle, vessel loaded at position, and zone temperature <= 50 °C (else TemperatureUnsafe).",
    )
    start_exp = base_actions["start_experiment"]
    base_actions["start_experiment"] = replace(
        start_exp,
        project_end=project_end_runtime(
            ("zone_temperatures_c", "safe_to_unload"),
            "Verify zone_temperatures_c and safe_to_unload on {device} after start_experiment.",
        ),
        preconditions=(
            "Device idle and recovered; vessel at every programmed zone; "
            "run purge_inert_gas before water/oxygen-sensitive heating and cool_down before unloading hot zones."
        ),
    )
    base_actions["purge_inert_gas"] = external_job(
        "purge_inert_gas",
        "Flush selected Mya 4 zone headspaces with dry nitrogen before sensitive reactions.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "radleys_mya4", "purge_inert_gas"),
        validate=partial(_synthesis_official_validate, "radleys_mya4", "purge_inert_gas"),
        result=_mya4_purge_result,
        project_end=project_end_runtime(
            ("purged_zones",),
            "Verify purged_zones on {device} after purge_inert_gas.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "zones": {"description": "Zone numbers targeted for inert-gas purge"},
            "purged": {"description": "Whether purge reached the 30 s completion threshold"},
            "purged_zones": {"description": "Sorted list of zones currently inert-purged"},
            "elapsed_s": {"description": "Elapsed purge duration", "unit": "s"},
        },
    )
    base_actions["cool_down"] = external_job(
        "cool_down",
        "Actively cool hot Mya 4 zones below 50 °C so reaction vessels can be safely unloaded.",
        measurement=False,
        cancellable=True,
        arguments=partial(_synthesis_official_args, "radleys_mya4", "cool_down"),
        validate=partial(_synthesis_official_validate, "radleys_mya4", "cool_down"),
        result=_mya4_cool_result,
        project_end=project_end_runtime(
            ("zone_temperatures_c", "safe_to_unload"),
            "Verify zone_temperatures_c and safe_to_unload on {device} after cool_down.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "zones": {"description": "Zone numbers cooled"},
            "target_temperature_c": {"description": "Target safe handling temperature", "unit": "°C"},
            "zone_temperatures_c": {"description": "Updated zone temperatures after cooling", "unit": "°C"},
            "elapsed_s": {"description": "Elapsed cooling duration", "unit": "s"},
        },
    )
    return base_actions


def _register_mya4_official():
    base = stations.OPT_IN_STATIONS["radleys_mya4"]
    return register_official_station(
        base,
        public_state=_mya4_public_state,
        faults=_MYA4_OFFICIAL_FAULTS,
        actions=batch_physchem.DeferredActions(partial(_mya4_official_actions, base)),
    )


# ---------------------------------------------------------------- thermo_orbitrapexploris

def _orbitrap_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}},
            {
                "mass_calibrated": False,
                "standby": False,
            },
        )
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update({
        "mass_calibrated": bool(ops["mass_calibrated"]),
        "standby": bool(ops["standby"]),
    })
    return state


def _orbitrap_cal_result(record, elapsed_s):
    return pick(record, _ORBITRAP_CAL_FIELDS)


def _orbitrap_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby_source", {})
    return pick(raw, _ORBITRAP_STANDBY_FIELDS)


_orbitrap_require_not_standby = require_not_standby(
    message="{device} source is in standby",
    fix="call check_mass_calibration before acquiring",
    check="Verify that {device} is out of standby before acquiring.",
)


def _register_orbitrap_official():
    base = stations.OPT_IN_STATIONS["thermo_orbitrapexploris"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_orbitrap_require_not_standby, run_seq.require),
        preconditions=(
            "Device idle, recovered and source not in standby; vials in the sample rack; "
            "run check_mass_calibration to remove uncalibrated ppm mass-axis offset."
        ),
    )
    actions["check_mass_calibration"] = external_job(
        "check_mass_calibration",
        "Run FlexMix/lock-mass calibration verification to remove mass-axis drift (wakes from standby).",
        measurement=False,
        cancellable=True,
        result=_orbitrap_cal_result,
        project_end=project_end_runtime(
            ("mass_calibrated", "standby"),
            "Verify mass_calibrated and standby on {device} after check_mass_calibration.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "completed": {"description": "Whether calibration check ran to full completion"},
            "mass_calibrated": {"description": "Whether the Orbitrap mass axis is calibrated"},
            "standby": {"description": "Whether the ESI source remains in standby"},
            "elapsed_s": {"description": "Elapsed calibration duration", "unit": "s"},
        },
    )
    actions["standby_source"] = immediate_action(
        "standby_source",
        "Put the ESI source and Orbitrap detector into standby (clears mass calibration).",
        apply=_orbitrap_standby_apply,
        project=project_updates({"standby": True, "mass_calibrated": False}),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Operating mode entered"},
            "standby": {"description": "Whether the source is in standby"},
            "mass_calibrated": {"description": "Whether mass calibration remains valid"},
        },
    )
    return register_official_station(
        base,
        public_state=_orbitrap_public_state,
        faults=_ORBITRAP_OFFICIAL_FAULTS,
        actions=actions,
    )


_ORBITRAP_PRESSURE_FIELDS = ("irm_pressure_mbar", "forevacuum_pressure_mbar", "uhv_pressure_mbar")
_ORBITRAP_REPORT_FIELDS = ("name", "polarity", "outcome", "value", "minimum", "maximum", "comment")


def _orbitrap_tune_state(obj):
    state = _orbitrap_public_state(obj)
    state.update(dict.fromkeys(_ORBITRAP_PRESSURE_FIELDS))
    state["mass_check_report_job"] = None
    if obj is not None:
        ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
        state.update(pick(ops, _ORBITRAP_PRESSURE_FIELDS))
        delivered = (
            job for job in reversed(obj.calibration_jobs.values())
            if job.device == obj.device and job.action == "check_mass_calibration"
            and job.released_seq is not None and job.record.get("mass_check_rows")
        )
        state["mass_check_report_job"] = next((job.handle for job in delivered), None)
    return state


def _orbitrap_tune_result(record, elapsed_s):
    result = _orbitrap_cal_result(record, elapsed_s)
    if result.get("completed") and "mass_check_rows" in record:
        result["mass_check_rows"] = [pick(row, _ORBITRAP_REPORT_FIELDS) for row in record["mass_check_rows"]]
    return result


def _register_orbitrap_tune_v2(legacy):
    actions = dict(legacy.actions)
    run_sequence = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_sequence,
        preconditions="Device idle, recovered and source not in standby; vials in the sample rack.",
    )
    check = actions["check_mass_calibration"]
    actions["check_mass_calibration"] = replace(
        check,
        description="Run the Exploris 120 Tune Mass Calibration Check without changing calibration parameters.",
        measurement=True,
        charges_reads=False,
        result=_orbitrap_tune_result,
        project_end=project_end_runtime(
            ("standby", *_ORBITRAP_PRESSURE_FIELDS),
            "Verify the source state and retrieve the check report after completion.",
        ),
        returns=check.returns | {
            "mass_check_rows": {"description": "Completed Mass Calibration Check rows. Unavailable verdict and values are null."},
        },
    )
    standby = actions["standby_source"]
    actions["standby_source"] = replace(
        standby,
        description="Put the Exploris 120 source into standby with the vacuum gauges online.",
        project=project_updates({"standby": True}, runtime_fields=_ORBITRAP_PRESSURE_FIELDS),
    )
    faults = dict(legacy.faults)
    faults["DeviceInStandby"] = fault_spec(
        "The Orbitrap Exploris 120 source is in standby.",
        "call check_mass_calibration before acquiring",
    )
    return stations.register(
        replace(legacy, actions=actions, public_state=_orbitrap_tune_state, faults=faults),
        mode=batch_analytical.ORBITRAP_TUNE_V2,
    )


# ---------------------------------------------------------------- sciex_pa800

def _pa800_public_state(obj):
    if obj is None:
        return preview_state(
            {"positions": {}, "capillary_filled_with": "empty"},
            {
                "rinsed": False,
                "rinsed_volumes": 0.0,
                "standby": False,
            },
        )
    state = batch_analytical.public_state(obj)
    ops = obj.protocol.inspect(obj.layer, obj.layer_device)["official_ops"]
    state.update({
        "rinsed": bool(ops["rinsed"]),
        "rinsed_volumes": float(ops["rinsed_volumes"]),
        "standby": bool(ops["standby"]),
    })
    return state


def _pa800_rinse_args(device, parameters, plate):
    return {
        "capillary_volumes": arg("number", "rinse volume in capillary volumes", unit="CV",
                                 minimum=0.5, maximum=20.0, required=False) | {"default": _pa800_default_rinse_cv()},
        "pressure_psi": arg("number", "rinse drive pressure", unit="psi",
                            minimum=1.0, maximum=100.0, required=False) | {"default": 20.0},
    }


def _pa800_rinse_result(record, elapsed_s):
    return pick(record, _PA800_RINSE_FIELDS)


def _pa800_standby_apply(session, device, values):
    obj = session.station_object(device)
    raw = obj.layer.call(obj.layer_device, "standby", {})
    return pick(raw, _PA800_STANDBY_FIELDS)


_pa800_require_not_standby = require_not_standby(
    message="{device} is in standby",
    fix="call rinse_capillary before running",
    check="Verify that {device} is out of standby before running.",
)


def _register_pa800_official():
    base = stations.OPT_IN_STATIONS["sciex_pa800"]
    actions = dict(base.actions)
    run_seq = actions["run_sequence"]
    actions["run_sequence"] = replace(
        run_seq,
        require=chain_requires(_pa800_require_not_standby, run_seq.require),
        project_end=project_end_runtime(
            ("rinsed", "rinsed_volumes"),
            "Verify rinsed and rinsed_volumes on {device} after run_sequence (each run soils the capillary).",
        ),
        preconditions=(
            "Device idle, recovered and not in standby; sample and buffer vials loaded; "
            "run rinse_capillary before each injection to prevent migration shift and carryover tailing."
        ),
    )
    actions["rinse_capillary"] = external_job(
        "rinse_capillary",
        "Pressure-rinse the capillary to condition the inner wall and clear previous carryover (wakes from standby).",
        measurement=False,
        cancellable=True,
        arguments=_pa800_rinse_args,
        result=_pa800_rinse_result,
        project_end=project_end_runtime(
            ("rinsed", "rinsed_volumes", "standby"),
            "Verify rinsed, rinsed_volumes, and standby on {device} after rinse_capillary.",
        ),
        preconditions="Device idle and recovered.",
        returns={
            "rinsed": {"description": "Whether capillary rinse reached the 3.0 CV threshold"},
            "rinsed_volumes": {"description": "Cumulative rinse volume in capillary volumes", "unit": "CV"},
            "standby": {"description": "Whether the PA 800 Plus remains in standby"},
            "elapsed_s": {"description": "Elapsed rinse duration", "unit": "s"},
        },
    )
    actions["standby"] = immediate_action(
        "standby",
        "Put PA 800 Plus high-voltage and optical modules into standby (clears capillary rinse state).",
        apply=_pa800_standby_apply,
        project=project_updates({"standby": True, "rinsed": False, "rinsed_volumes": 0.0}),
        preconditions="Device idle and recovered.",
        returns={
            "mode": {"description": "Operating mode entered"},
            "standby": {"description": "Whether the PA 800 Plus is in standby"},
            "rinsed": {"description": "Whether capillary rinse status remains active"},
        },
    )
    return register_official_station(
        base,
        public_state=_pa800_public_state,
        faults=_PA800_OFFICIAL_FAULTS,
        actions=actions,
    )


def register_stage3c():
    orbitrap = _register_orbitrap_official()
    _register_orbitrap_tune_v2(orbitrap)
    return (
        _register_quantos_official(),
        _register_storex_official("liconic_stx44_dc2sa"),
        _register_storex_official("liconic_stx44_dfsa"),
        _register_selekt_official(),
        _register_mya4_official(),
        orbitrap,
        _register_pa800_official(),
    )


STAGE3C_STATIONS = register_stage3c()
