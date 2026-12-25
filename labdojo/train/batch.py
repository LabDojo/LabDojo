"""Bounded CPU rollouts with deterministic GRPO grouping and separate host records."""

from dataclasses import asdict, dataclass
from math import ceil
from time import perf_counter

from labdojo.evalkit.engine import runtime_id
from labdojo.evalkit.task import canonical, digest, read_files

from .env import EpisodeSpec, _episode_inputs
from .pool import run_isolated, validate_pool_options
from .rollout import check_solvable, example_policy, rollout
from .sampler import sample_groups
from .traces import new_output, training_sample, verify_batch, write_json


@dataclass(frozen=True)
class BatchSpec:
    task: str
    seeds: list[int]
    group_size: int = 4
    sampling_seed: int = 0
    policy: str = "reference"
    split: str = "dev"
    lang: str = "en"
    max_turns: int = 32
    limits: dict | None = None
    profile: dict | None = None


def spec_for(config, seed):
    return EpisodeSpec(config.task, seed, config.lang, config.limits, config.profile, config.max_turns)


def members(config):
    if not isinstance(config.seeds, list) or not config.seeds:
        raise ValueError("provide a nonempty seed list")
    first = spec_for(config, config.seeds[0])
    folder, overrides, profile = _episode_inputs(first)
    # Even same-task, same-seed episodes must not mix configurations.
    version = digest([runtime_id(), read_files(folder), config.policy, config.lang,
                      config.max_turns, overrides, profile])
    return sample_groups(config.seeds, task=config.task, group_size=config.group_size,
                         sampling_seed=config.sampling_seed, policy_version=version, split=config.split)


def _run(item):
    member, spec, policy = item
    return rollout(spec, example_policy(spec, policy, member.policy_seed)).record


def collect(config: BatchSpec, out, *, workers=1, timeout_s=30.0, retries=0):
    """Collect complete groups. A worker failure excludes its siblings from training."""
    validate_pool_options(workers=workers, timeout_s=timeout_s, retries=retries)
    group = members(config)
    # Check policies and reference feasibility once per environment, before spawning.
    example_policy(spec_for(config, group[0].seed), config.policy, 0)
    for seed in config.seeds:
        check_solvable(spec_for(config, seed))
    root = new_output(out)
    private = root / "private"
    private.mkdir(mode=0o700)
    jobs = [(m, spec_for(config, m.seed), config.policy) for m in group]
    start = perf_counter()
    results = run_isolated(_run, jobs, workers=workers, timeout_s=timeout_s, retries=retries)
    elapsed = perf_counter() - start
    items, samples = [], []
    failures = set()
    for i, (job, result) in enumerate(zip(jobs, results, strict=True)):
        member, spec, _ = job
        sample, checksum = None, None
        error = result.error
        if result.ok:
            try:
                sample = training_sample(result.value, spec, member.group_id, member.rollout_id)
            except (ValueError, KeyError, TypeError):
                error = "verification_error"
            else:
                checksum = result.value["sha256"]
                write_json(private / f"{i}.json", result.value)
        if error is not None:
            failures.add(member.group_id)
        samples.append(sample)
        items.append({"group_id": member.group_id, "rollout_id": member.rollout_id,
                      "attempts": result.attempts, "elapsed_s": result.elapsed_s,
                      "sha256": checksum, "error": error})
    rewards = {}
    with (root / "samples.jsonl").open("x", encoding="utf-8") as stream:
        for member, sample in zip(group, samples, strict=True):
            if member.group_id not in failures:
                stream.write(canonical(sample) + "\n")
                rewards.setdefault(member.group_id, set()).add(sample["reward"])
    manifest = {"format": "labdojo.train.batch.v1", "config": asdict(config), "items": items}
    write_json(root / "manifest.json", {**manifest, "sha256": digest(manifest)})
    stats = verify_batch(root, expected=digest(manifest))
    times = sorted(r.elapsed_s for r in results)
    return {**stats, "workers": workers, "requested": len(group), "groups": len(rewards),
            "excluded_groups": len(failures), "uniform_groups": sum(len(r) == 1 for r in rewards.values()),
            "sampling_s": elapsed, "rollouts_per_s": stats["verified"] / elapsed,
            "p95_s": times[ceil(.95 * len(times)) - 1]}
