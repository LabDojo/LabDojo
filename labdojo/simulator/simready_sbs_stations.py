"""SimReady-101 15-instrument SBS station module (Wave R1 + R2 + R3 all 15 live).

Provides:
- ``ASSETS``: all 15 CC BY 4.0 SimReady SBS instruments (ordered inventory).
- ``R1_ASSETS``: the 10 Wave R1 instruments backed by unified ``LabWorld``
  behavior models in ``labdojo.simulator.world_simready_r1_adapters``.
- ``R2_ASSETS``: the 3 Wave R2 characterization instruments backed by unified
  ``LabWorld`` behavior models in ``labdojo.simulator.world_simready_r2_adapters``.
- ``R3_ASSETS``: the 2 Wave R3 bioprocess instruments backed by unified
  ``LabWorld`` behavior models in ``labdojo.simulator.world_simready_r3_adapters``.
- ``PREVIEW_ASSETS``: empty tuple now that all 15 SimReady assets run live.
- ``station_layer(seed=0)``: constructs a shared ``LabWorld`` holding all 15
  R1+R2+R3 adapters and exposes them through a unified SiLA 2 ``call`` /
  ``describe`` layer compatible with ``labdojo.simulator.unified_layer``.
- ``manual(asset)`` and ``manual_text(asset)``: clean vendor-equivalent operator
  manuals preserving CC BY 4.0 attribution and kinematics metadata.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from pathlib import Path
import tomllib
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import device_commands as dc
from labdojo.simulator import world_simready_r1_adapters as r1_adapters
from labdojo.simulator import world_simready_r2_adapters as r2_adapters
from labdojo.simulator import world_simready_r3_adapters as r3_adapters
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import DeviceFault


ASSETS: tuple[str, ...] = (
    "hamilton_microlab_star",
    "unchained_big_tuna",
    "spt_dragonfly_discovery",
    "spt_mosquito_hv",
    "carterra_lsa_lsaxt",
    "revvity_labchip_gxii_touch",
    "telesis_bioxp_9600",
    "thermo_cytomat_incubator",
    "agilent_vspin_centrifuge",
    "bionex_hig_centrifuge",
    "inheco_scila_odtc_thermoshake",
    "integra_viaflo_96",
    "waters_halo_aura_plus",
    "beckman_biomek_i5_i7",
    "tecan_fluent_evo",
)

R1_ASSETS: tuple[str, ...] = r1_adapters.ASSETS
R1_ASSET_SET: frozenset[str] = frozenset(R1_ASSETS)
R2_ASSETS: tuple[str, ...] = r2_adapters.ASSETS
R2_ASSET_SET: frozenset[str] = frozenset(R2_ASSETS)
R3_ASSETS: tuple[str, ...] = r3_adapters.ASSETS
R3_ASSET_SET: frozenset[str] = frozenset(R3_ASSETS)
ACTIVE_ASSETS: tuple[str, ...] = (*R1_ASSETS, *R2_ASSETS, *R3_ASSETS)
ACTIVE_ASSET_SET: frozenset[str] = frozenset(ACTIVE_ASSETS)
PREVIEW_ASSETS: tuple[str, ...] = tuple(a for a in ASSETS if a not in ACTIVE_ASSET_SET)

_CATALOG_PATH: Path = ROOT / "simready_sbs_assets.toml"
_SIMREADY_DIR: Path = ROOT / "panel" / "models"

_PREVIEW_STATUS = "This CC BY 4.0 SimReady-101 asset is available for catalog and 3D kinematics preview queries."
_PREVIEW_STATUS_FIELDS = {
    "state": "Fixed to preview for read-only catalog inspection.",
    "display_only": "Fixed to true for read-only catalog assets.",
    "license": "Upstream dataset license (CC BY 4.0).",
    "status": "Human-readable preview status text.",
}
_VALIDATION_ERROR = "Unknown device ID, command, or invalid arguments."

_R1_STATUS_FIELDS = {
    "device_id": "Instrument instance identifier.",
    "asset_id": "Catalog asset identifier.",
    "state": "Instrument state (idle, running, or faulted).",
    "attached": "Whether the instrument is attached to the shared LabWorld.",
    "slot_names": "Public SBS slot identifiers.",
    "confirmed_positions": "Mapping of slot name to seated carrier ID or null.",
    "active_job_id": "Currently running job identifier, or null.",
    "fault_code": "Active fault identifier when faulted, or null.",
    "next_public_deadline_s": "Planned completion time in seconds for an active job, or null.",
}
_R1_JOB_FIELDS = {
    "ok": "Whether the command or job succeeded.",
    "job_id": "Unique job identifier.",
    "op": "Operation identifier.",
    "status": "Job status (running, completed, failed, or cancelled).",
    "started_s": "Job start time in seconds.",
    "expected_finish_s": "Nominal completion time in seconds.",
    "finished_s": "Actual completion time in seconds, or null while running.",
    "elapsed_s": "Elapsed runtime in seconds.",
    "result": "Public operation result summary.",
    "error": "Defined execution error identifier on failure, or null.",
}

_R1_COMMAND_SPECS: dict[str, dict[str, Any]] = {
    "open_access": {
        "kind": "start",
        "description": "Open the instrument front safety shield, enclosure door, or transfer gate for carrier handoff.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "close_access": {
        "kind": "start",
        "description": "Close the safety shield, enclosure door, or transfer gate to lock the run interlock.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "transfer_batch": {
        "kind": "start",
        "description": "Execute a multi-channel SBS batch transfer on seated deck carriers.",
        "arguments": {
            "transfers": {"type": "array", "description": "List of transfer tuples or dicts (src_carrier_id, src_well, dst_carrier_id, dst_well, volume_ul)."},
            "liquid_class": {"type": "string", "enum": ["water", "ethanol_80", "glycerol_50"], "default": "water"},
            "liquid_preset": {"type": "string", "enum": ["water", "ethanol_80", "glycerol_50"]},
            "tip_policy": {"type": "string", "enum": ["new", "reuse"], "default": "new"},
            "aspirate_flow_ul_s": {"type": "number", "minimum": 1.0, "maximum": 300.0, "unit": "uL/s"},
            "dispense_flow_ul_s": {"type": "number", "minimum": 1.0, "maximum": 300.0, "unit": "uL/s"},
            "aspirate_height_mm": {"type": "number", "minimum": 0.0, "maximum": 10.0, "unit": "mm"},
            "dispense_height_mm": {"type": "number", "minimum": 0.0, "maximum": 10.0, "unit": "mm"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "reload_consumables": {
        "kind": "start",
        "description": "Replenish declared tip racks, positive-displacement syringes, or spool cartridges.",
        "arguments": {
            "count": {"type": "integer", "minimum": 1, "unit": "tips"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "start_spin": {
        "kind": "start",
        "description": "Start a dual-bucket microplate centrifugation run at the configured RCF and duration.",
        "arguments": {
            "rcf_g": {"type": "number", "minimum": 100.0, "maximum": 5000.0, "unit": "g"},
            "duration_s": {"type": "number", "exclusive_minimum": 0.0, "unit": "s"},
            "temperature_c": {"type": "number", "minimum": 4.0, "maximum": 40.0, "unit": "C"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "set_environment": {
        "kind": "start",
        "description": "Configure incubator chamber temperature, CO2 percentage, and relative humidity setpoints.",
        "arguments": {
            "temperature_c": {"type": "number", "minimum": 4.0, "maximum": 50.0, "unit": "C"},
            "co2_pct": {"type": "number", "minimum": 0.0, "maximum": 20.0, "unit": "%"},
            "relative_humidity": {"type": "number", "minimum": 0.40, "maximum": 0.95, "unit": "1"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "start_incubation": {
        "kind": "start",
        "description": "Run a timed incubation interval on the shared LabWorld clock.",
        "arguments": {
            "duration_s": {"type": "number", "exclusive_minimum": 0.0, "unit": "s"},
            "temperature_c": {"type": "number", "minimum": 4.0, "maximum": 50.0, "unit": "C"},
            "co2_pct": {"type": "number", "minimum": 0.0, "maximum": 20.0, "unit": "%"},
            "relative_humidity": {"type": "number", "minimum": 0.40, "maximum": 0.95, "unit": "1"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "open_odtc_lid": {
        "kind": "start",
        "description": "Open the motorized ODTC 96 thermal cycler heated lid.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "close_odtc_lid": {
        "kind": "start",
        "description": "Close the motorized ODTC 96 heated lid and set lid temperature.",
        "arguments": {
            "lid_temperature_c": {"type": "number", "minimum": 30.0, "maximum": 110.0, "unit": "C"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "start_thermal_cycle": {
        "kind": "start",
        "description": "Run an ODTC 96 thermal cycle on the plate seated on odtc_block.",
        "arguments": {
            "block_temperature_c": {"type": "number", "minimum": 4.0, "maximum": 99.0, "unit": "C"},
            "duration_s": {"type": "number", "exclusive_minimum": 0.0, "unit": "s"},
            "cycles": {"type": "integer", "minimum": 1, "maximum": 100, "unit": "cycles"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "start_shake": {
        "kind": "start",
        "description": "Run orbital shaking and temperature control on the plate seated on thermoshake.",
        "arguments": {
            "rpm": {"type": "number", "minimum": 0.0, "maximum": 2000.0, "unit": "rpm"},
            "duration_s": {"type": "number", "exclusive_minimum": 0.0, "unit": "s"},
            "temperature_c": {"type": "number", "minimum": 4.0, "maximum": 70.0, "unit": "C"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "get_status": {
        "kind": "generic",
        "description": "Query the public status of this instrument.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "get_results": {
        "kind": "generic",
        "description": "Fetch the public job receipt for a completed, running, or failed job.",
        "arguments": {
            "job_id": {"type": "string", "description": "Job identifier returned by a start command."},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "cancel": {
        "kind": "generic",
        "description": "Cancel the currently active timed job on this instrument.",
        "arguments": {
            "job_id": {"type": "string", "description": "Optional active job identifier."},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "recover": {
        "kind": "start",
        "description": "Clear a faulted instrument state and return to idle.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    # Wave R2 characterization commands
    "load_sensor_chip": {
        "kind": "start",
        "description": "Latch a fresh SPR sensor chip into Carterra LSA optical bay (door must be open).",
        "arguments": {
            "chip_type": {"type": "string", "enum": list(r2_adapters.CARTERRA_CHIP_TYPES), "default": "HC30M"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "unload_sensor_chip": {
        "kind": "start",
        "description": "Unlatch and remove the SPR sensor chip from Carterra LSA (door must be open).",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "set_deck_temperature": {
        "kind": "start",
        "description": "Set Carterra LSA sample deck and flow-cell temperature setpoint (15 to 40 C).",
        "arguments": {
            "temperature_c": {"type": "number", "minimum": 15.0, "maximum": 40.0, "unit": "C"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "print_array": {
        "kind": "start",
        "description": "Immobilize up to 96 ligand wells onto a Carterra 384-spot SPR chip block (0 to 3).",
        "arguments": {
            "wells": {"type": "array", "description": "Optional list of plate well names to print."},
            "block_index": {"type": "integer", "minimum": 0, "maximum": 3, "default": 0},
            "contact_time_s": {"type": "number", "minimum": 10.0, "maximum": 1800.0, "unit": "s", "default": 300.0},
            "flow_rate_ul_min": {"type": "number", "minimum": 10.0, "maximum": 100.0, "unit": "uL/min", "default": 30.0},
            "target_ru": {"type": "number", "minimum": 20.0, "maximum": 5000.0, "unit": "RU", "default": 400.0},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "run_kinetics": {
        "kind": "start",
        "description": "Execute multi-cycle single-flow-cell analyte kinetics and global 1:1 fit across printed spots.",
        "arguments": {
            "cycles": {"type": "array", "description": "List of analyte cycle mappings ({well, concentration_M})."},
            "spot_ids": {"type": "array", "description": "Optional subset of array spot identifiers."},
            "flow_rate_ul_min": {"type": "number", "minimum": 10.0, "maximum": 100.0, "unit": "uL/min", "default": 30.0},
            "contact_time_s": {"type": "number", "minimum": 10.0, "maximum": 900.0, "unit": "s", "default": 180.0},
            "dissociation_time_s": {"type": "number", "minimum": 30.0, "maximum": 3600.0, "unit": "s", "default": 300.0},
            "regeneration_well": {"type": "string", "description": "Optional plate well holding regeneration reagent."},
            "regeneration_contact_s": {"type": "number", "minimum": 5.0, "maximum": 300.0, "unit": "s", "default": 30.0},
            "regeneration_harshness": {"type": "number", "minimum": 0.2, "maximum": 5.0, "default": 1.0},
            "fit_global": {"type": "boolean", "default": True},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "load_chip": {
        "kind": "start",
        "description": "Install a microfluidic assay chip in LabChip GXII Touch (door must be open).",
        "arguments": {
            "chip_type": {"type": "string", "enum": list(r2_adapters.LABCHIP_CHIP_TYPES), "default": "DNA_5K"},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "unload_chip": {
        "kind": "start",
        "description": "Remove the installed microfluidic assay chip from LabChip GXII Touch (door must be open).",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "prime_chip": {
        "kind": "start",
        "description": "Prime LabChip microfluidic channels with gel-dye matrix and alignment markers.",
        "arguments": {
            "gel_dye_volume_ul": {"type": "number", "minimum": 20.0, "maximum": 200.0, "unit": "uL", "default": 65.0},
            "marker_loaded": {"type": "boolean", "default": True},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "run_plate": {
        "kind": "start",
        "description": "Execute microfluidic capillary electrophoresis across target SBS plate wells.",
        "arguments": {
            "wells": {"type": "array", "description": "Optional list of plate well names to analyze."},
            "assay_mode": {"type": "string", "enum": list(r2_adapters.LABCHIP_CHIP_TYPES)},
            "marker_well": {"type": "string", "description": "Optional plate well providing alignment marker."},
            "separation_voltage_v": {"type": "number", "minimum": 1200.0, "maximum": 3200.0, "unit": "V", "default": 2200.0},
            "sip_time_s": {"type": "number", "minimum": 0.1, "maximum": 2.0, "unit": "s", "default": 0.4},
            "smear_regions": {"type": "array", "description": "Optional list of [low, high] smear integration intervals."},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "acquire_blank_background": {
        "kind": "start",
        "description": "Image empty 96-well AAO filter membrane wells on Waters Halo Aura+ before filtration.",
        "arguments": {
            "wells": {"type": "array", "description": "Optional list of 96-well plate well names to calibrate."},
            "illumination_mode": {"type": "string", "enum": list(r2_adapters.AURA_CHANNELS), "default": "BMI"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "filter_and_image": {
        "kind": "start",
        "description": "Vacuum-filter sample wells onto the Aura+ membrane and acquire BMI and FMM particle counts.",
        "arguments": {
            "wells": {"type": "array", "description": "Optional list of 96-well plate well names to image."},
            "filter_volume_ul": {"type": "number", "minimum": 10.0, "maximum": 200.0, "unit": "uL", "default": 50.0},
            "channels": {"type": "array", "description": "Optical channels (BMI, FMM_ThT, FMM_NileRed)."},
            "min_size_um": {"type": "number", "minimum": 1.0, "maximum": 25.0, "unit": "um", "default": 2.0},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    # Wave R3 bioprocess commands (Big Tuna & BioXp 9600)
    "set_membrane_mwco": {
        "kind": "start",
        "description": "Configure the mounted Unfilter 96 membrane MWCO grade on Big Tuna (3, 10, 30, 50, 100, or 300 kDa).",
        "arguments": {
            "mwco_kda": {"type": "number", "enum": [3.0, 10.0, 30.0, 50.0, 100.0, 300.0], "unit": "kDa", "default": 30.0},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "prewet_membrane": {
        "kind": "start",
        "description": "Flush conditioning buffer through the Unfilter 96 membrane to eliminate dry air-lock fouling.",
        "arguments": {
            "wells": {"type": "array", "description": "Target 96-well coordinates to pre-wet."},
            "buffer_volume_ul": {"type": "number", "minimum": 20.0, "maximum": 200.0, "unit": "uL", "default": 80.0},
            "pressure_psi": {"type": "number", "minimum": 15.0, "maximum": 60.0, "unit": "psi", "default": 30.0},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "run_buffer_exchange": {
        "kind": "start",
        "description": "Run multi-cycle positive-pressure MWCO ultrafiltration buffer exchange and optional concentration on Big Tuna.",
        "arguments": {
            "wells": {"type": "array", "description": "Target 96-well coordinates on filter_plate."},
            "cycles": {"type": "integer", "minimum": 1, "maximum": 12, "default": 5},
            "percent_removal": {"type": "number", "exclusive_minimum": 0.0, "maximum": 80.0, "unit": "%", "default": 50.0},
            "pressure_psi": {"type": "number", "minimum": 15.0, "maximum": 60.0, "unit": "psi", "default": 30.0},
            "orbital_rpm": {"type": "number", "minimum": 0.0, "maximum": 300.0, "unit": "rpm", "default": 100.0},
            "target_concentration_factor": {"type": "number", "minimum": 1.0, "maximum": 10.0, "default": 1.0},
            "max_cycle_duration_s": {"type": "number", "minimum": 30.0, "maximum": 3600.0, "unit": "s", "default": 600.0},
            "mwco_kda": {"type": "number", "enum": [3.0, 10.0, 30.0, 50.0, 100.0, 300.0], "unit": "kDa"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "concentrate_wells": {
        "kind": "start",
        "description": "Run positive-pressure ultrafiltration concentration without buffer top-up on Big Tuna.",
        "arguments": {
            "wells": {"type": "array", "description": "Target 96-well coordinates on filter_plate."},
            "target_factor": {"type": "number", "exclusive_minimum": 1.0, "maximum": 12.0, "default": 2.0},
            "pressure_psi": {"type": "number", "minimum": 15.0, "maximum": 60.0, "unit": "psi", "default": 30.0},
            "orbital_rpm": {"type": "number", "minimum": 0.0, "maximum": 300.0, "unit": "rpm", "default": 100.0},
            "max_duration_s": {"type": "number", "minimum": 30.0, "maximum": 3600.0, "unit": "s", "default": 900.0},
            "mwco_kda": {"type": "number", "enum": [3.0, 10.0, 30.0, 50.0, 100.0, 300.0], "unit": "kDa"},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "lock_cycler_lid": {
        "kind": "start",
        "description": "Lock the BioXp 9600 onboard thermal cycler heated lid to prevent high-temperature evaporation.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "unlock_cycler_lid": {
        "kind": "start",
        "description": "Unlock the BioXp 9600 onboard thermal cycler heated lid for plate access.",
        "arguments": {},
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "configure_cartridge_lot": {
        "kind": "start",
        "description": "Register BioXp 9600 reagent cartridge lot ID, expiry timestamp, and remaining reaction quota.",
        "arguments": {
            "lot_id": {"type": "string", "description": "Reagent cartridge lot identifier."},
            "expiry_s": {"type": "number", "minimum": 0.0, "unit": "s", "description": "Cartridge expiry timestamp in world seconds."},
            "remaining_reactions": {"type": "integer", "minimum": 0, "default": 96},
        },
        "returns": dict(_R1_STATUS_FIELDS),
    },
    "synthesize_dna": {
        "kind": "start",
        "description": "Run automated 96-well DNA fragment assembly on BioXp 9600.",
        "arguments": {
            "wells": {"type": "array", "description": "Target 96-well coordinates on output_plate."},
            "target_length_bp": {"type": "integer", "minimum": 200, "maximum": 7000, "unit": "bp", "default": 1200},
            "reaction_volume_ul": {"type": "number", "minimum": 20.0, "maximum": 100.0, "unit": "uL", "default": 50.0},
            "anneal_temp_c": {"type": "number", "minimum": 45.0, "maximum": 75.0, "unit": "C", "default": 62.0},
            "cycles": {"type": "integer", "minimum": 5, "maximum": 45, "default": 25},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
    "synthesize_mrna": {
        "kind": "start",
        "description": "Run automated 96-well mRNA in vitro transcription on BioXp 9600.",
        "arguments": {
            "wells": {"type": "array", "description": "Target 96-well coordinates on output_plate."},
            "transcript_length_nt": {"type": "integer", "minimum": 200, "maximum": 6000, "unit": "nt", "default": 1800},
            "reaction_volume_ul": {"type": "number", "minimum": 20.0, "maximum": 100.0, "unit": "uL", "default": 50.0},
            "ivt_temp_c": {"type": "number", "minimum": 25.0, "maximum": 55.0, "unit": "C", "default": 37.0},
            "incubation_minutes": {"type": "number", "minimum": 15.0, "maximum": 360.0, "unit": "min", "default": 120.0},
        },
        "returns": dict(_R1_JOB_FIELDS),
    },
}

_CACHE_SIG: tuple[int, int] | None = None
_CACHE_DATA: dict[str, dict[str, Any]] | None = None


def _catalogue() -> dict[str, dict[str, Any]]:
    global _CACHE_SIG, _CACHE_DATA
    st = _CATALOG_PATH.stat()
    sig = (st.st_mtime_ns, st.st_size)
    if _CACHE_SIG == sig and _CACHE_DATA is not None:
        return _CACHE_DATA
    with _CATALOG_PATH.open("rb") as source:
        data = tomllib.load(source).get("instruments", {})
    _CACHE_SIG = sig
    _CACHE_DATA = data
    return data


def _kinematics_summary(slug: str) -> dict[str, Any]:
    path = _SIMREADY_DIR / f"{slug}_kinematics.json"
    if not path.is_file():
        return {"joint_count": 0, "joints": []}
    doc = json.loads(path.read_text(encoding="utf-8"))
    joints = doc.get("joints", {})
    return {
        "joint_count": len(joints),
        "joints": sorted(joints.keys()),
    }


def _commands_for_asset(asset: str) -> tuple[str, ...]:
    entry = _catalogue()[asset]
    return tuple(entry.get("commands", {"get_status": {}}).keys())


def manual(asset: str) -> dict[str, Any]:
    entry = _catalogue()[asset]
    specs = entry.get("specifications", {})
    slug = str(specs.get("upstream_slug", ""))
    kin = _kinematics_summary(slug)
    license_str = "CC BY 4.0 (antoniocao/bio-lab-simready-101)"

    if asset in ACTIVE_ASSET_SET:
        if asset in R1_ASSET_SET:
            sub_man = r1_adapters.manual(asset)
        elif asset in R2_ASSET_SET:
            sub_man = r2_adapters.manual(asset)
        else:
            sub_man = r3_adapters.manual(asset)
        cmd_names = _commands_for_asset(asset)
        commands = {
            name: deepcopy(_R1_COMMAND_SPECS[name])
            for name in cmd_names
            if name in _R1_COMMAND_SPECS
        }
        returns = {
            name: dict(spec["returns"])
            for name, spec in commands.items()
        }
        return {
            "asset": asset,
            "label": entry["label"],
            "license": license_str,
            "status": "Active unified LabWorld behavior model.",
            "purpose": sub_man["purpose"],
            "principle": sub_man["principle"],
            "operation": [entry["fidelity"]["note"]],
            "preconditions": list(sub_man["preconditions"]),
            "positions": dict(sub_man["positions"]),
            "settings": dict(sub_man["settings"]),
            "specifications": deepcopy(specs),
            "kinematics_reference": kin,
            "commands": commands,
            "returns": returns,
            "errors": {"ValidationError": _VALIDATION_ERROR, **dict(sub_man["errors"])},
        }

    raw_manual = entry.get("manual", {})
    return {
        "asset": asset,
        "label": entry["label"],
        "license": license_str,
        "status": _PREVIEW_STATUS,
        "purpose": str(raw_manual.get("purpose", "")),
        "principle": str(raw_manual.get("principle", "")),
        "operation": [entry["fidelity"]["note"], "Use get_status to inspect preview metadata."],
        "preconditions": ["Preview query requires no sample or deck setup."],
        "positions": {},
        "settings": {},
        "specifications": deepcopy(specs),
        "kinematics_reference": kin,
        "commands": {
            "get_status": {
                "kind": "generic",
                "description": "Query read-only catalog and kinematics preview status.",
                "arguments": {},
                "returns": dict(_PREVIEW_STATUS_FIELDS),
            }
        },
        "returns": {"get_status": dict(_PREVIEW_STATUS_FIELDS)},
        "errors": {"ValidationError": _VALIDATION_ERROR},
    }


def manual_text(asset: str) -> str:
    return json.dumps(manual(asset), ensure_ascii=False, indent=2)


def catalog_entry(asset: str) -> dict[str, Any]:
    return deepcopy(_catalogue()[asset]) | {"manual": manual(asset)}


def get_status() -> dict[str, Any]:
    return {
        "state": "preview",
        "display_only": True,
        "license": "CC BY 4.0",
        "status": _PREVIEW_STATUS,
    }


class SimReadyStationLayer:
    """Unified SiLA 2 instrument layer for all 15 SimReady-101 SBS assets.

    Constructs one shared ``LabWorld`` holding all 15 Wave R1 + R2 + R3
    behavior-model adapters.
    """

    def __init__(self, seed: int = 0) -> None:
        self.seed = int(seed)
        self.world = LabWorld(
            world_id="simready-sbs-stations",
            seed=self.seed,
            lineage=True,
            ambient_conditions=Conditions(temperature_c=22.0, relative_humidity=0.45),
        )
        self.adapters: dict[str, Any] = {}
        self.adapters.update(
            r1_adapters.attach_simready_r1_to_world(
                self.world,
                assets=R1_ASSETS,
                seed=self.seed,
            )
        )
        self.adapters.update(
            r2_adapters.attach_simready_r2_to_world(
                self.world,
                assets=R2_ASSETS,
                seed=self.seed,
            )
        )
        bt, bx = r3_adapters.attach_simready_r3_to_world(
            self.world,
            big_tuna_id="unchained_big_tuna",
            bioxp_id="telesis_bioxp_9600",
            seed=self.seed,
        )
        self.adapters["unchained_big_tuna"] = bt
        self.adapters["telesis_bioxp_9600"] = bx
        self.devices: dict[str, str] = {asset: asset for asset in ASSETS}

    def describe(self) -> dict[str, Any]:
        return {
            "devices": {
                device: {"asset": asset, "manual": manual(asset)}
                for device, asset in self.devices.items()
            },
            "errors": {
                "ValidationError": _VALIDATION_ERROR,
                **dict(r1_adapters.SIMREADY_R1_DECLARED_ERRORS),
                **dict(r2_adapters.SIMREADY_R2_ERROR_DESCRIPTIONS),
                **dict(r3_adapters.SIMREADY_R3_ERROR_DESCRIPTIONS),
            },
        }

    def call(self, device: str, command: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if device not in self.devices:
            raise dc.ValidationError(
                "device",
                f"unknown device {device!r}",
                f"use one of {', '.join(self.devices)}",
            )
        asset = self.devices[device]
        cmds = sorted(_commands_for_asset(asset))
        if command not in cmds:
            raise dc.ValidationError(
                "command",
                f"{device} has no command {command!r}",
                "use one of " + ", ".join(cmds),
            )
        args = dict(arguments or {})

        if asset not in self.adapters:
            if args:
                raise dc.ValidationError("arguments", "get_status takes no arguments", "pass {}")
            return get_status()

        adapter = self.adapters[asset]
        try:
            if command == "get_status":
                if args:
                    raise dc.ValidationError("arguments", "get_status takes no arguments", "pass {}")
                return adapter.inspect()
            if command == "open_access":
                return adapter.open_access()
            if command == "close_access":
                return adapter.close_access()
            if command == "transfer_batch":
                return adapter.transfer_batch(**args)
            if command == "reload_consumables":
                return adapter.reload_consumables(**args)
            if command == "start_spin":
                return adapter.start_spin(**args)
            if command == "set_environment":
                return adapter.set_environment(**args)
            if command == "start_incubation":
                return adapter.start_incubation(**args)
            if command == "open_odtc_lid":
                return adapter.open_odtc_lid()
            if command == "close_odtc_lid":
                return adapter.close_odtc_lid(**args)
            if command == "start_thermal_cycle":
                return adapter.start_thermal_cycle(**args)
            if command == "start_shake":
                return adapter.start_shake(**args)
            if command == "load_sensor_chip":
                return adapter.load_sensor_chip(**args)
            if command == "unload_sensor_chip":
                return adapter.unload_sensor_chip()
            if command == "set_deck_temperature":
                return adapter.set_deck_temperature(**args)
            if command == "print_array":
                return adapter.print_array(**args)
            if command == "run_kinetics":
                return adapter.run_kinetics(**args)
            if command == "load_chip":
                return adapter.load_chip(**args)
            if command == "unload_chip":
                return adapter.unload_chip()
            if command == "prime_chip":
                return adapter.prime_chip(**args)
            if command == "run_plate":
                return adapter.run_plate(**args)
            if command == "acquire_blank_background":
                return adapter.acquire_blank_background(**args)
            if command == "filter_and_image":
                return adapter.filter_and_image(**args)
            if command == "set_membrane_mwco":
                return adapter.set_membrane_mwco(**args)
            if command == "prewet_membrane":
                return adapter.prewet_membrane(**args)
            if command == "run_buffer_exchange":
                return adapter.run_buffer_exchange(**args)
            if command == "concentrate_wells":
                return adapter.concentrate_wells(**args)
            if command == "lock_cycler_lid":
                return adapter.lock_cycler_lid()
            if command == "unlock_cycler_lid":
                return adapter.unlock_cycler_lid()
            if command == "configure_cartridge_lot":
                return adapter.configure_cartridge_lot(**args)
            if command == "synthesize_dna":
                return adapter.synthesize_dna(**args)
            if command == "synthesize_mrna":
                return adapter.synthesize_mrna(**args)
            if command == "get_results":
                if "job_id" not in args:
                    raise dc.ValidationError("job_id", "get_results requires job_id", "pass {'job_id': '...'}")
                return adapter.job_result(str(args["job_id"]))
            if command == "cancel":
                return adapter.cancel(args.get("job_id"))
            if command == "recover":
                return adapter.recover()
        except dc.SilaError:
            raise
        except DeviceFault as exc:
            fix = exc.fix or "check command parameters and instrument preconditions"
            if exc.error_id == "InvalidParameter":
                raise dc.ValidationError("arguments", exc.message, fix) from None
            if exc.error_id in dc.DEFINED_ERRORS:
                raise dc.DefinedExecutionError(exc.error_id, exc.message, fix) from None
            raise dc.DefinedExecutionError("CommandRejected", f"{exc.error_id}: {exc.message}", fix) from None
        except (TypeError, ValueError) as exc:
            raise dc.ValidationError("arguments", str(exc), f"check arguments for {device}.{command}") from None

        raise dc.ValidationError("command", f"{device} has no command {command!r}", "use one of " + ", ".join(cmds))


def station_layer(seed: int = 0) -> tuple[SimReadyStationLayer, dict[str, str]]:
    """Build a shared-LabWorld station layer covering all 15 SimReady-101 SBS assets."""
    layer = SimReadyStationLayer(seed=seed)
    return layer, dict(layer.devices)


# Backwards-compatible alias for earlier preview callers.
PreviewLayer = SimReadyStationLayer
preview_layer = station_layer


__all__ = [
    "ACTIVE_ASSETS",
    "ASSETS",
    "PREVIEW_ASSETS",
    "PreviewLayer",
    "R1_ASSETS",
    "R2_ASSETS",
    "R3_ASSETS",
    "SimReadyStationLayer",
    "catalog_entry",
    "get_status",
    "manual",
    "manual_text",
    "preview_layer",
    "station_layer",
]
