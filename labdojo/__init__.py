"""LabDojo Research Preview."""

__version__ = "0.3.0"

# Required validation modules, independent of what is present on disk.
REQUIRED_CHECKS = (
    "cli_core_split", "cli_fingerprint", "cli_guard", "preview", "calibrate", "reader_timing", "evalkit",
    "train_dispatch", "train_env", "train_pipeline", "train_pool", "train_sampler",
    "train_data", "train_scenarios", "train_selection", "train_teacher",
)
