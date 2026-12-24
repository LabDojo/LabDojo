"""Keep private Eval archives separate from the policy sequences used for learning."""

from math import isfinite
from pathlib import Path

from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import Task, canonical, clone, digest, parse

from .env import _episode_inputs
from .rewards import verify_reward


def new_output(path):
    """Never mix runs, publish checkpoints or accidentally stage trusted host records."""
    root = Path(path)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    (root / ".gitignore").write_text("*\n", encoding="ascii")
    return root


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(canonical(value) + "\n")


def read_json(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("expected a regular file")
    return parse(path.read_text(encoding="utf-8"))


def training_sample(record, spec, group_id, rollout_id, *, policy=None):
    """Rebuild the causal history from the journal, never from an agent-supplied trace."""
    grade = verify_reward(record, spec)
    folder, overrides, profile = _episode_inputs(spec)
    task = Task.load(record["files"], trust=folder)
    replay = Trial(task, seed=spec.seed, lang=spec.lang, overrides=overrides, profile=profile)
    brief = task.description(spec.lang)
    brief["budget"] = replay.limits
    turns = []
    previous = None
    requests = {row["request"]["id"]: row for row in record["journal"]}
    for turn in record["training"]["turns"]:
        # Wall time while replaying is unrelated to the original model call.
        # The limits are in the brief. Only include deterministic resource usage.
        decision = turn["decision"]
        if policy is not None:
            # Installed collection baselines depend only on task data and public
            # events. Replay their choices to detect same-seed rollout swaps.
            view = clone({**brief, "events": replay.events, "stage": replay.stage, "status": replay.status})
            if canonical(policy(view, clone(previous))) != canonical(decision):
                raise ValueError("action differs from the selected policy")
        turns.append({"previous": previous, "used": dict(replay.used), "decision": decision})
        row = requests.get(turn["id"])
        if row is None:
            previous = clone(turn["receipt"])
        else:
            previous = replay.request(row["request"], replay_ms=row["at_ms"])
            if canonical(previous) != canonical(turn["receipt"]):
                raise ValueError("unexpected training receipt")
    return {"group_id": group_id, "rollout_id": rollout_id, "initial": brief, "turns": turns,
            "reward": grade["reward"]}


def verify_batch(root, expected=None):
    """Verify an existing local export, including the order and membership of groups."""
    from .batch import BatchSpec, members, spec_for
    from .rollout import example_policy

    root = Path(root)
    manifest = read_json(root / "manifest.json")
    if type(manifest) is not dict or set(manifest) != {"format", "config", "items", "sha256"}:
        raise ValueError("invalid batch manifest")
    checksum = manifest.pop("sha256")
    if (manifest["format"] != "labdojo.train.batch.v1" or checksum != digest(manifest)
            or (expected is not None and checksum != expected)):
        raise ValueError("batch manifest mismatch")
    config = BatchSpec(**manifest["config"])
    entries = manifest["items"]
    if (type(entries) is not list or type(config.seeds) is not list or type(config.group_size) is not int
            or len(entries) != len(config.seeds) * config.group_size):
        raise ValueError("incomplete training batch")
    groups = members(config)
    example_policy(spec_for(config, groups[0].seed), config.policy, 0)
    fields = {"group_id", "rollout_id", "elapsed_s", "attempts", "sha256", "error"}
    errors = ("timeout", "process_exit", "worker_error", "serialization_error", "start_error", "verification_error")
    records = set()
    bad_groups = set()
    for index, (member, entry) in enumerate(zip(groups, entries, strict=True)):
        if (type(entry) is not dict or set(entry) != fields
                or type(entry["attempts"]) is not int or entry["attempts"] < 1
                or type(entry["elapsed_s"]) not in (float, int)
                or not isfinite(entry["elapsed_s"]) or entry["elapsed_s"] < 0):
            raise ValueError("invalid rollout metadata")
        if (entry["group_id"], entry["rollout_id"]) != (member.group_id, member.rollout_id):
            raise ValueError("rollout identity mismatch")
        if entry["error"] is None:
            records.add(f"{index}.json")
        elif entry["error"] in errors and entry["sha256"] is None:
            bad_groups.add(member.group_id)
        else:
            raise ValueError("invalid failure record")
    private = root / "private"
    samples = root / "samples.jsonl"
    if (not private.is_dir() or private.is_symlink() or {p.name for p in private.iterdir()} != records
            or not samples.is_file() or samples.is_symlink()):
        raise ValueError("invalid training file set")
    accepted, invalid, score = 0, 0, 0
    trial_ids = set()
    with samples.open(encoding="utf-8") as stream:
        for index, (member, entry) in enumerate(zip(groups, entries, strict=True)):
            if entry["error"] is not None:
                invalid += 1
                continue
            record = read_json(private / f"{index}.json")
            if type(record) is not dict or record.get("sha256") != entry["sha256"]:
                raise ValueError("changed training record")
            spec = spec_for(config, member.seed)
            policy = example_policy(spec, config.policy, member.policy_seed)
            public = training_sample(record, spec, member.group_id, member.rollout_id, policy=policy)
            trial_id = record["identity"]["trial_id"]
            if trial_id in trial_ids:
                raise ValueError("duplicate training episode")
            trial_ids.add(trial_id)
            # A valid sibling of an invalid rollout is audited but excluded from the loss.
            if member.group_id in bad_groups:
                invalid += 1
                continue
            if canonical(public) + "\n" != stream.readline():
                raise ValueError("training sequence differs from verified observations")
            score += public["reward"]
            accepted += 1
        if stream.read(1):
            raise ValueError("extra training sequences")
    return {"verified": accepted, "excluded": invalid, "passed": score, "manifest_sha256": checksum}
