"""LabDojo Research Preview."""

__version__ = "0.4.0"

# Required validation modules, independent of what is present on disk.
REQUIRED_CHECKS = (
    "cli_core_split", "cli_fingerprint", "cli_guard", "preview", "calibrate", "reader_timing", "evalkit",
    "evalkit_world", "evalkit_client", "evalkit_transport_modes", "handoff_faults", "train_world_task",
    "deck_layout", "pipetting_panel",
    "labworld_docking", "named_commands", "insert_plan", "rack_host", "labworld_route_plan", "local_session", "transport_entry",
    "validate_adapter", "validate_archive", "validate_async_recovery", "validate_compare_cli",
    "validate_e2e", "validate_faults", "validate_pairing", "validate_report",
    "validate_rules", "validate_transport", "validate_visibility",
    "train_dispatch", "train_env", "train_pipeline", "train_pool", "train_sampler",
    "train_batch_data", "train_data", "train_scenarios", "train_selection", "train_teacher",
)
