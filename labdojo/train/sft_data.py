"""Pin the dispatch SFT examples to the audited local source, with a separate RL split."""

from hashlib import sha256
from pathlib import Path

from labdojo.evalkit.task import canonical

from .demonstrations import _verified, training_plan
from .traces import new_output, read_json, write_json


def _description(manifest, rows, file):
    return {"format": "labdojo.train.sft.v1", "manifest_sha256": manifest["sha256"],
            "data_sha256": manifest["data_sha256"], "examples": len(rows),
            "parquet_sha256": sha256(file.read_bytes()).hexdigest()}


def _check_rows(path, rows):
    import pyarrow as pa
    import pyarrow.parquet as pq

    # A dataset reader can pick up files in adjacent directories or Hive labels.
    # Inspect the single file and every column before letting a trainer open it.
    if not rows or path.is_symlink() or not path.is_file():
        raise ValueError("expected a nonempty training file")
    table = pq.ParquetFile(path).read()
    if table.column_names != ["messages"]:
        raise ValueError("training parquet differs from verified dialogues, expected only a 'messages' column")
    if table.num_rows < 1:
        raise ValueError("training parquet must contain at least one example")
    expected = pa.Table.from_pylist(rows)
    if (not table.schema.equals(expected.schema, check_metadata=False) or table.schema.metadata
            or canonical(table.to_pylist()) != canonical(rows)):
        raise ValueError("training parquet differs from verified dialogues")


def prepare_sft(source, out, expected=None):
    """Export messages only. Keep the original private directory for verification."""
    manifest, rows = _verified(source, expected, training=True)
    if not rows:
        raise ValueError("no eligible demonstrations")
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = new_output(out)
    file = root / "train.parquet"
    pq.write_table(pa.Table.from_pylist(rows), file)
    _check_rows(file, rows)
    recipe = _description(manifest, rows, file)
    write_json(root / "recipe.json", recipe)
    return recipe


def verified_sft_rows(source, directory, expected=None):
    """Return only replayed training rows, never labels supplied by the parquet itself."""
    manifest, rows = _verified(source, expected, training=True)
    directory = Path(directory)
    file = directory / "train.parquet"
    if directory.is_symlink() or file.is_symlink() or not file.is_file():
        raise ValueError("expected a prepared local SFT directory")
    _check_rows(file, rows)
    recipe = _description(manifest, rows, file)
    recipe_file = directory / "recipe.json"
    if (recipe_file.is_symlink() or not recipe_file.is_file()
            or canonical(recipe) != canonical(read_json(recipe_file))):
        raise ValueError("SFT recipe or parquet changed")
    return recipe, rows


def verify_sft(source, directory, expected=None):
    """Check the exported file against reverified source records without a trainer."""
    return verified_sft_rows(source, directory, expected)[0]


def prepare_rl(source, out, expected=None, *, plan=None, gpus=1, nodes=1):
    """Generate a native Hydra config for verl.trainer.main_ppo, with or without SFT."""
    from dataclasses import asdict

    from .adapters.recipe import overrides, prepare

    plan, provenance = training_plan(source, expected, plan=plan)
    if any(type(n) is not int or n < 1 for n in (gpus, nodes)):
        raise ValueError("GPU and node counts must be positive")
    count = gpus * nodes
    batch = max(count, 8)
    if plan.train_size % batch or batch % count or plan.validation_size % count:
        raise ValueError("split must provide complete batches and divide evenly across GPUs")
    from omegaconf import OmegaConf

    if Path(out).is_symlink():
        raise ValueError("expected a new output directory")
    root = Path(out).resolve()
    recipe = prepare(root, **asdict(plan))

    # Generate both native and wrapper plans from the same checked recipe.
    # The model is supplied explicitly at launch, never read from a host archive.
    options = OmegaConf.from_dotlist(overrides(root, "???", gpus, nodes))
    # A missing-value marker would silently retain the base model in a Hydra merge.
    options.actor_rollout_ref.model.path = "${oc.env:LABDOJO_RL_MODEL}"
    config = OmegaConf.merge({"defaults": ["ppo_trainer", "_self_"]}, options)
    folder = root / "config"
    folder.mkdir(mode=0o700)
    with (folder / "labdojo_grpo.yaml").open("x", encoding="utf-8") as stream:
        OmegaConf.save(config, stream)
    return {**recipe, **provenance, "config": str(folder / "labdojo_grpo.yaml")}
