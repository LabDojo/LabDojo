"""describe --instance 静态投影常量表（从 labdojo.cli.instance_describe 拆出）。

本模块仅包含纯静态 _INSTANCE_* 命令、状态、位置、槽位与正则常量表，零顶层导入
labdojo.cli.core / instance_describe / session（纯数据、零循环依赖）。
"""

import re


_INSTANCE_OPTICAL_COMMANDS = ("read", "open_tray", "close_tray", "read_absorbance",
                              "read_fluorescence", "set", "recover")
_INSTANCE_OPTICAL_SETTINGS = ("flashes", "focal_height", "gain", "pathlength_correction", "read_mode", "read_order")
_INSTANCE_BATCH_OPT_IN_ASSETS = frozenset((
    "agilent_gc8890b", "agilent_hs8697", "thermo_dionexintegrion", "agilent_1260sfc",
    "shimadzu_icpms2030", "elementar_varioel", "shimadzu_tocl", "biotage_extrahera",
    "culture_imager", "culture_incubator",
))
_INSTANCE_DNA_COMMANDS = {
    "agilent_5400": ("read", "open_drawer", "close_drawer", "install_gel", "condition", "run", "analyze", "recover"),
    "qubit_flex": ("read", "open_lid", "close_lid", "read_standards", "read_samples", "set"),
    "seqstudio": (
        "read", "open_door", "close_door", "apply_septa", "remove_septa", "install_cartridge",
        "run", "reinject", "stop", "analyze", "recover",
    ),
}
_INSTANCE_DNA_ACCESS = {"agilent_5400": "tray_open", "qubit_flex": "lid_open", "seqstudio": "door_open"}
_INSTANCE_MERMADE_COMMANDS = (
    "read", "set", "open_head_door", "close_head_door", "load_plate",
    "start_synthesis", "cleave_deprotect_desalt", "recover",
)
_INSTANCE_MERMADE_SETTINGS = (
    "default_trityl_setting", "default_support_type", "monomer_equivalents", "coupling_time",
    "detritylation_volume", "oxidation_volume", "capping_volume", "wash_volume",
)
_INSTANCE_MERMADE_CANCEL_FAULTS = {
    "InvalidCommandExecutionUUID": ("Unknown job handle.", "use a job handle returned by call or status"),
    "NoActiveJob": ("The job is already terminal.", "inspect the job status"),
    "CancelNotSupported": ("This job cannot be stopped early.", "wait for the job to finish"),
    "BudgetExhausted": ("The action or batch budget has been exhausted.", "check the remaining budget"),
    "SessionSealed": ("The session is sealed.", "use an open session"),
    "ValidationError": ("A public argument is invalid.", "use cancel JOB with one job handle"),
    "UndefinedExecutionError": ("An internal operation failed.", "inspect the public state before retrying"),
}
_INSTANCE_FIXED_ARMS = ("pf400_z750", "pf400_z1160", "pf400_ext_z1160")
_INSTANCE_TRANSPORT_ARMS = (*_INSTANCE_FIXED_ARMS, "rail_arm")
_INSTANCE_MAGLEV_PLATFORMS = ("planar_motor_platform", "maglev_line")
_INSTANCE_STOREX_ASSETS = ("liconic_stx44_dc2sa", "liconic_stx44_dfsa")
_INSTANCE_MULTICHANNEL_CHANNELS = {"liquid_handler_8ch": 8, "liquid_handler_96": 96}
_INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY = {
    "liquid_handler_8ch": (
        "Opentrons Flex 8-channel head. Source is one same-plate column (A1:H1), one cross-plate column "
        "(<plate_id>/A1:H1) from the Flex source, or one reservoir; targets are one column or several "
        "comma-separated columns on the Flex destination plate (A2:H2,A3:H3). Channels 1 to 8 map to rows "
        "A to H. Use channels='1-4' to select a subset.",
        "Transfer liquid using the selected addressing and tip rule. Source is one same-plate column (A1:H1), "
        "one cross-plate column (<plate_id>/A1:H1) from the Flex source, or one reservoir; targets are one column "
        "or several comma-separated columns on the Flex destination plate (A2:H2,A3:H3). Channels 1 to 8 map to "
        "rows A to H. Use channels='1-4' to select a subset.",
        {
            "source": (
                "stock name, same-plate source column (A1:H1), or cross-plate source column "
                "(<plate_id>/A1:H1) from the plate seated at the Flex source"
            ),
            "targets": (
                "one column or comma-separated columns on the plate seated at the Flex destination, "
                "for example A2:H2,A3:H3"
            ),
        },
    ),
    "liquid_handler_96": (
        "Opentrons Flex 96-channel head. Transfer from a stock reservoir or a source plate seated at the Flex "
        "source into all 96 wells of the destination plate seated at the Flex destination, identified by plate ID.",
        "Transfer liquid using the selected addressing and tip rule. Transfer from a stock reservoir or a source "
        "plate seated at the Flex source into all 96 wells of the destination plate seated at the Flex "
        "destination, identified by plate ID.",
        {
            "source": "stock name or source plate ID seated at the Flex source (from list --kind plates)",
            "target": "ID of the destination plate seated at the Flex destination (from list --kind plates)",
        },
    ),
}
_INSTANCE_BATCH_R_COMMANDS = {
    "protein_bli": ("read", "open_tray", "close_tray", "run_bli", "recover"),
    "protein_nanodsf": ("read", "open_tray", "close_tray", "load_labware", "unload_labware", "run_nanodsf", "recover"),
    "protein_sec": (
        "read", "open_tray", "close_tray", "extend_cassette", "retract_cassette",
        "load_labware", "unload_labware", "run_sec", "recover",
    ),
    "cell_imager": ("read", "open_tray", "close_tray", "capture", "recover"),
    "culture_imager": ("read", "open_tray", "close_tray", "capture", "recover"),
    "culture_incubator": ("read", "open_door", "close_door", "set"),
}
_INSTANCE_BATCH_COMMANDS = {
    "sample_handling_station": ("read", "prepare", "screen"),
    "binder_kbf": ("read", "load_labware", "unload_labware", "run_program", "set", "recover"),
    "vacuum_concentrator": (
        "read", "open_lid", "close_lid", "load_labware", "unload_labware", "start_run", "set", "recover",
    ),
    "tube_decapper": ("read", "load_labware", "unload_labware", "cycle", "set", "recover"),
    "centrifuge": (
        "read", "open_lid", "close_lid", "load_counterbalance", "remove_counterbalance", "spin", "set", "recover",
    ),
    "incubated_shaker": ("read", "open_hood", "close_hood", "shake", "set", "recover"),
    "plate_sealer": ("read", "seal", "set", "recover"),
    "plate_peeler": ("read", "peel", "set", "recover"),
    "plate_incubator": ("read", "open_door", "close_door", "incubate", "set", "recover"),
    "plate_washer": ("read", "wash", "set", "recover"),
    "powder_dosing_station": (
        "read", "open_draft_shield", "close_draft_shield", "load_labware", "unload_labware", "dose", "set", "recover",
    ),
    "acoustic_dispenser": ("read", "load_labware", "unload_labware", "survey", "transfer", "set", "recover"),
    "reagent_dispenser": ("read", "load_labware", "unload_labware", "prime", "dispense", "set", "recover"),
    "ta_tga5500": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "sms_dvs": ("read", "load_labware", "unload_labware", "start_method", "set", "recover"),
    "rigaku_xrd": ("read", "load_labware", "unload_labware", "measure", "set", "recover"),
    "buchi_lyo": ("read", "load_labware", "unload_labware", "start_method", "set", "recover"),
    "metrohm_omnis": ("read", "load_labware", "unload_labware", "titrate", "measure", "set", "recover"),
    "metrohm_899": ("read", "load_labware", "unload_labware", "determine", "set", "recover"),
    "antonpaar_monowave400": ("read", "load_labware", "unload_labware", "run_experiment", "set", "recover"),
    "radleys_mya4": ("read", "load_labware", "unload_labware", "start_experiment", "set", "recover"),
    "syrris_asiadiscovery": ("read", "load_labware", "unload_labware", "start_run", "set", "recover"),
    "biotage_selekt": ("read", "load_labware", "unload_labware", "start_run", "set", "recover"),
    "agilent_hplc1260": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "thermo_orbitrapexploris": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "agilent_1290infinity": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "sciex_pa800": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "agilent_gc8890b": ("read", "run_blank", "set", "recover"),
    "agilent_hs8697": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "thermo_dionexintegrion": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "agilent_1260sfc": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "shimadzu_icpms2030": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "elementar_varioel": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "shimadzu_tocl": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "biotage_extrahera": ("read", "load_labware", "unload_labware", "run_method", "set", "recover"),
    "plate_shaker": ("read", "shake", "set", "recover"),
    "rgb_imager": ("read", "capture", "set", "recover"),
    "plate_mover": ("read", "move_plate", "set", "recover"),
    "plate_hotel": ("read", "open_front_door", "close_front_door", "retrieve", "store", "set", "recover"),
    **dict.fromkeys(_INSTANCE_TRANSPORT_ARMS, ("read", "move_plate", "set", "recover")),
    **dict.fromkeys(_INSTANCE_MAGLEV_PLATFORMS, ("read", "move_plate", "move_mover", "set", "recover")),
    "cytiva_biacoret200": ("read", "load_labware", "unload_labware", "immobilize", "run_kinetics", "set", "recover"),
    "ta_dsc2500": ("read", "load_labware", "unload_labware", "run_sequence", "set", "recover"),
    "malvern_peaqitc_automated": ("read", "load_labware", "unload_labware", "run_experiments", "set", "recover"),
    "wyatt_dynapro_pr3": ("read", "load_labware", "unload_labware", "read_plate", "set", "recover"),
    "unchained_uncle": ("read", "load_labware", "unload_labware", "run_experiment", "set", "recover"),
    "unchained_sunscreen": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "unchained_lunatic": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "unchained_stunner": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "unchained_aunty": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "malvern_peaqdsc_automated": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "hte_96well_reactor": ("read", "open_access", "close_access", "set_parameters", "start_operation", "recover"),
    "proteinsimple_maurice": ("read", "load_labware", "unload_labware", "run_batch", "set", "recover"),
    "bd_facsariaiii": ("read", "load_labware", "unload_labware", "record_data", "set", "recover"),
    "cedex_hires": ("read", "load_labware", "unload_labware", "start_multi_run", "set", "recover"),
    "kingfisher_flex": ("read", "load_labware", "unload_labware", "start_run", "set", "recover"),
    "nephelostar_plus": ("read", "load_labware", "unload_labware", "start_measurement", "set", "recover"),
    "centrifuge_5910ri": (
        "read", "open_lid", "close_lid", "load_counterbalance", "remove_counterbalance",
        "precool", "spin", "stop_spin", "set", "recover",
    ),
    "clariostar_kinetic": (
        "read", "open_tray", "close_tray", "read_absorbance", "read_fluorescence",
        "start_kinetic", "stop_kinetic", "set", "recover",
    ),
    **dict.fromkeys(_INSTANCE_STOREX_ASSETS, ("read", "query_slot")),
    **dict.fromkeys(_INSTANCE_MULTICHANNEL_CHANNELS, ("read", "transfer")),
    "synthetic_assay_station": ("read", "run_assay", "recover"),
    "microvolume_uv": ("read", "blank", "measure_uv", "set"),
    "qpcr_cycler": ("read", "run_thermal_program", "run_protocol", "analyze", "set"),
    **_INSTANCE_BATCH_R_COMMANDS,
    **_INSTANCE_DNA_COMMANDS,
}
_INSTANCE_NUCLEIC_SETTINGS = {
    "microvolume_uv": ("application", "sample_volume"),
    "qpcr_cycler": ("protocol", "block_max_volume", "lid_temperature"),
}
_INSTANCE_PLATE_STATE_TYPES = {
    "device_id": (str,), "state": (str,), "plate_id": (str, type(None)), "plate_seal": (str, type(None)),
}
_INSTANCE_TRAY_STATE_TYPES = _INSTANCE_PLATE_STATE_TYPES | {"tray_open": (bool,)}
_INSTANCE_CULTURE_NUMBER_FIELDS = (
    "temperature_setpoint_c", "displayed_temperature_c", "co2_setpoint_percent", "displayed_co2_percent",
)
_INSTANCE_ARM_STATE_TYPES = {"state": (str,), "holding": (str, type(None))}
_INSTANCE_STATE_TYPES = {
    "tube_decapper": {"state": (str,), "holding_cap": (bool,)},
    "centrifuge": _INSTANCE_PLATE_STATE_TYPES | {"lid_open": (bool,), "counterbalance_loaded": (bool,)},
    "incubated_shaker": _INSTANCE_PLATE_STATE_TYPES | {"hood_open": (bool,)},
    "plate_sealer": _INSTANCE_PLATE_STATE_TYPES,
    "plate_peeler": _INSTANCE_PLATE_STATE_TYPES,
    "plate_incubator": _INSTANCE_PLATE_STATE_TYPES | {"door_open": (bool,)},
    "plate_washer": _INSTANCE_PLATE_STATE_TYPES,
    "powder_dosing_station": {"state": (str,), "draft_shield_open": (bool,)},
    "acoustic_dispenser": {"state": (str,)},
    "reagent_dispenser": {"state": (str,), "primed": (bool,)},
    "ta_tga5500": {"state": (str,)},
    "sms_dvs": {"state": (str,)},
    "rigaku_xrd": {"state": (str,)},
    "buchi_lyo": {"state": (str,)},
    "metrohm_omnis": {"state": (str,)},
    "metrohm_899": {"state": (str,)},
    "antonpaar_monowave400": {"state": (str,)},
    "radleys_mya4": {"state": (str,)},
    "syrris_asiadiscovery": {"state": (str,)},
    "biotage_selekt": {"state": (str,)},
    "agilent_hplc1260": {"state": (str,)},
    "thermo_orbitrapexploris": {"state": (str,)},
    "agilent_1290infinity": {"state": (str,)},
    "sciex_pa800": {"state": (str,), "capillary_filled_with": (str,)},
    "agilent_gc8890b": {"state": (str,)},
    "agilent_hs8697": {"state": (str,)},
    "thermo_dionexintegrion": {"state": (str,)},
    "agilent_1260sfc": {"state": (str,)},
    "shimadzu_icpms2030": {"state": (str,)},
    "elementar_varioel": {"state": (str,)},
    "shimadzu_tocl": {"state": (str,)},
    "biotage_extrahera": {"state": (str,)},
    "plate_shaker": _INSTANCE_PLATE_STATE_TYPES,
    "rgb_imager": _INSTANCE_PLATE_STATE_TYPES,
    "plate_mover": {"state": (str,), "plate_location": (str,)},
    "plate_hotel": {"state": (str,), "front_door_open": (bool,)},
    **dict.fromkeys(_INSTANCE_TRANSPORT_ARMS, _INSTANCE_ARM_STATE_TYPES),
    "planar_motor_platform": _INSTANCE_ARM_STATE_TYPES,
    "maglev_line": {"state": (str,)},
    "cytiva_biacoret200": {"state": (str,), "chip": (str,)},
    "ta_dsc2500": {"state": (str,)},
    "malvern_peaqitc_automated": {"state": (str,)},
    "wyatt_dynapro_pr3": {"state": (str,)},
    "unchained_uncle": {"state": (str,)},
    "unchained_sunscreen": {"state": (str,), "door_open": (bool,)},
    "unchained_lunatic": {"state": (str,), "tray_open": (bool,)},
    "unchained_stunner": {"state": (str,), "tray_open": (bool,)},
    "unchained_aunty": {"state": (str,), "tray_open": (bool,)},
    "malvern_peaqdsc_automated": {"state": (str,), "door_open": (bool,)},
    "hte_96well_reactor": {"state": (str,), "door_open": (bool,)},
    "proteinsimple_maurice": {"state": (str,)},
    "bd_facsariaiii": {"state": (str,)},
    "cedex_hires": {"state": (str,)},
    "kingfisher_flex": {"state": (str,), "last_completed_step": (str, type(None))},
    "nephelostar_plus": {"state": (str,)},
    "centrifuge_5910ri": _INSTANCE_PLATE_STATE_TYPES | {
        "lid_open": (bool,),
        "counterbalance_loaded": (bool,),
        "running": (bool,),
    },
    "clariostar_kinetic": {
        "device_id": (str,),
        "state": (str,),
        "plate_id": (str, type(None)),
        "tray_open": (bool,),
    },
    **dict.fromkeys(_INSTANCE_STOREX_ASSETS, {"state": (str,), "display_only": (bool,)}),
    "protein_bli": _INSTANCE_TRAY_STATE_TYPES,
    "protein_nanodsf": _INSTANCE_TRAY_STATE_TYPES | {"lid_id": (str, type(None)), "lid_port": (str,)},
    "protein_sec": _INSTANCE_TRAY_STATE_TYPES | {
        "collector_id": (str, type(None)), "cassette_extended": (bool,), "fraction_plate_port": (str,),
        "fraction_positions_used": (list,),
    },
    "cell_imager": _INSTANCE_TRAY_STATE_TYPES,
    "culture_imager": _INSTANCE_TRAY_STATE_TYPES,
    "culture_incubator": _INSTANCE_PLATE_STATE_TYPES | {"door_open": (bool,)}
    | dict.fromkeys(_INSTANCE_CULTURE_NUMBER_FIELDS, (int, float)),
    **dict.fromkeys(_INSTANCE_NUCLEIC_SETTINGS, _INSTANCE_PLATE_STATE_TYPES),
    **dict.fromkeys(_INSTANCE_MULTICHANNEL_CHANNELS, {"state": (str,)}),
    "synthetic_assay_station": _INSTANCE_PLATE_STATE_TYPES,
    "mermade_192e": {"state": (str,), "head_door_open": (bool,)},
}
_INSTANCE_STATE_FIELDS = ("device_id", "state", "plate_id", "tray_open", "plate_seal", "lid_open", "door_open",
                          "hood_open", "tip_mounted", "plate_location", "counterbalance_loaded", "display_only",
                          "pending_dispense")
_INSTANCE_TRAY_POSITIONS = {
    "mt_mp70": tuple(str(position) for position in range(1, 5)),
    "binder_kbf": tuple(str(position) for position in range(1, 25)),
    "ta_tga5500": tuple(str(position) for position in range(1, 26)),
    "sms_dvs": ("1",),
    "rigaku_xrd": tuple(str(position) for position in range(1, 9)),
    "buchi_lyo": tuple(str(position) for position in range(1, 41)),
    "metrohm_omnis": tuple(str(position) for position in range(1, 17)),
    "metrohm_899": tuple(str(position) for position in range(1, 18)),
    "antonpaar_monowave400": tuple(str(position) for position in range(1, 25)),
    "radleys_mya4": ("1", "2", "3", "4"),
    "syrris_asiadiscovery": ("reservoir_a", "reservoir_b", "loop_a", "loop_b") + tuple(str(position) for position in range(1, 9)),
    "biotage_selekt": ("sample",) + tuple(str(position) for position in range(1, 145)),
    "bd_facsariaiii": ("plate",),
    "cedex_hires": ("multi_sample_tray",),
    "kingfisher_flex": ("sample", "wash", "elution"),
    "nephelostar_plus": ("plate",),
    "unchained_sunscreen": ("source_plate", "collection_plate"),
    "unchained_lunatic": ("plate",),
    "unchained_stunner": ("plate",),
    "unchained_aunty": ("plate",),
    "malvern_peaqdsc_automated": ("plate_1", "plate_2", "plate_3", "plate_4", "plate_5", "plate_6"),
    "hte_96well_reactor": ("reactor_block",),
}
_INSTANCE_LOADED_POSITIONS = {
    "powder_dosing_station": ("autosampler", "dosing_head"),
    "vacuum_concentrator": ("1", "2", "3", "4", "5", "6"),
    "tube_decapper": ("tube",),
    "acoustic_dispenser": ("source", "destination"),
    "reagent_dispenser": ("plate", "bottle"),
}
_INSTANCE_ANALYTICAL_POSITIONS = {
    "agilent_hplc1260": tuple(str(position) for position in range(1, 133)),
    "thermo_orbitrapexploris": tuple(
        f"{rack}:{row}{col}" for rack in ("R", "G", "B", "Y") for row in "ABCDEF" for col in range(1, 10)
    ),
    "agilent_1290infinity": tuple(
        f"{drawer}-{row}{col}" for drawer in ("D1F", "D1B") for row in "ABCDEF" for col in range(1, 10)
    ),
    "sciex_pa800": (
        tuple(f"{tray}:{row}{col}" for tray in ("SI", "SO") for row in "ABCDEF" for col in range(1, 9))
        + tuple(f"{tray}:{row}{col}" for tray in ("BI", "BO") for row in "ABCDEF" for col in range(1, 7))
    ),
    "agilent_gc8890b": (),
    "agilent_hs8697": tuple(str(position) for position in range(1, 49)),
    "thermo_dionexintegrion": tuple(str(position) for position in range(1, 121)),
    "agilent_1260sfc": tuple(
        f"D{drawer}{half}-{row}{col}" for drawer in range(1, 5) for half in "FB" for row in "ABCDEF"
        for col in range(1, 10)
    ),
    "shimadzu_icpms2030": tuple(str(position) for position in range(1, 241)),
    "elementar_varioel": tuple(str(position) for position in range(1, 81)),
    "shimadzu_tocl": tuple(str(position) for position in range(1, 69)),
    "biotage_extrahera": (
        tuple(f"{rack}:{row}{col}" for rack in ("sample", "A", "B", "C") for row in "ABCDEFGH" for col in range(1, 13))
        + ("S1", "S2", "S3", "S4", "S5")
    ),
    "cytiva_biacoret200": ("rack",),
    "ta_dsc2500": tuple(str(position) for position in range(1, 55)),
    "malvern_peaqitc_automated": ("plate1", "plate2", "plate3", "plate4"),
    "wyatt_dynapro_pr3": ("plate",),
    "unchained_uncle": ("uni1", "uni2", "uni3"),
    "proteinsimple_maurice": ("plate", "cartridge"),
}
_INSTANCE_BIACORE_FLOW_CELLS = ("1", "2", "3", "4")
_INSTANCE_HOTEL_SLOTS = frozenset(f"{rack}{level:02d}" for rack in ("L", "R") for level in range(1, 23))
_INSTANCE_STOREX_SLOTS = frozenset(f"S{rack}{level:02d}" for rack in ("A", "B") for level in range(1, 23))


_INSTANCE_WEIGHING_COMMANDS = (
    "read", "open_draft_shield", "close_draft_shield", "load_labware", "unload_labware",
    "tare", "weigh", "weigh_transfer", "set", "recover",
)
_INSTANCE_WEIGHING_ACTIONS = frozenset((
    "open_draft_shield", "close_draft_shield", "load_labware", "unload_labware",
    "tare", "weigh", "weigh_transfer",
))
_INSTANCE_LIQUID_HANDLER_COMMANDS = ("read", "set", "transfer")
_INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS = (
    "read", "set", "transfer", "resume_dispense", "discard_loaded_tip",
)
_INSTANCE_WELL_RE = re.compile(r"[A-P](?:[1-9]|1[0-9]|2[0-4])")


_TABLE_SYMBOLS = (
    '_INSTANCE_ANALYTICAL_POSITIONS',
    '_INSTANCE_ARM_STATE_TYPES',
    '_INSTANCE_BATCH_COMMANDS',
    '_INSTANCE_BATCH_OPT_IN_ASSETS',
    '_INSTANCE_BATCH_R_COMMANDS',
    '_INSTANCE_BIACORE_FLOW_CELLS',
    '_INSTANCE_CULTURE_NUMBER_FIELDS',
    '_INSTANCE_DNA_ACCESS',
    '_INSTANCE_DNA_COMMANDS',
    '_INSTANCE_FIXED_ARMS',
    '_INSTANCE_HOTEL_SLOTS',
    '_INSTANCE_LIQUID_HANDLER_COMMANDS',
    '_INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS',
    '_INSTANCE_LOADED_POSITIONS',
    '_INSTANCE_MAGLEV_PLATFORMS',
    '_INSTANCE_MULTICHANNEL_CHANNELS',
    '_INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY',
    '_INSTANCE_NUCLEIC_SETTINGS',
    '_INSTANCE_OPTICAL_COMMANDS',
    '_INSTANCE_OPTICAL_SETTINGS',
    '_INSTANCE_PLATE_STATE_TYPES',
    '_INSTANCE_STATE_FIELDS',
    '_INSTANCE_STATE_TYPES',
    '_INSTANCE_STOREX_ASSETS',
    '_INSTANCE_STOREX_SLOTS',
    '_INSTANCE_TRANSPORT_ARMS',
    '_INSTANCE_TRAY_POSITIONS',
    '_INSTANCE_TRAY_STATE_TYPES',
    '_INSTANCE_WEIGHING_ACTIONS',
    '_INSTANCE_WEIGHING_COMMANDS',
    '_INSTANCE_WELL_RE',
)
