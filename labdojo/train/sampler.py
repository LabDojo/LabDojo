"""Deterministic GRPO rollout group sampler backed by LabDojo seed partitions."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import json

from labdojo.simulator import theta

SUPPORTED_TASKS: tuple[str, ...] = (
    "balance",
    "queue",
    "reader",
    "colorimeter",
    "dispatch",
)
ALLOWED_SPLITS: tuple[str, ...] = ("dev", "public")
MIN_GROUP_SIZE: int = 2

_DIGEST_NAMESPACE = "labdojo.train.sampler.v1"
_POLICY_SEED_MASK = (1 << 63) - 1


@dataclass(frozen=True)
class RolloutSpec:
    """One picklable, immutable rollout specification inside a GRPO group."""

    task: str
    seed: int
    group_id: str
    rollout_id: str
    policy_seed: int
    policy_version: str


def _validate_non_bool_int(value: object, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    canon = int.__int__(value)
    if canon < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")
    return canon


def _validate_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    canon = str.__str__(value)
    if not canon or canon != canon.strip():
        raise ValueError(
            f"{name} must be a non-empty string without surrounding whitespace, got {value!r}"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in canon):
        raise ValueError(f"{name} must not contain control characters, got {value!r}")
    return canon


def _validate_task(task: object) -> str:
    if not isinstance(task, str):
        raise ValueError(f"task must be one of {SUPPORTED_TASKS}, got {task!r}")
    canon = str.__str__(task)
    if canon not in SUPPORTED_TASKS:
        raise ValueError(f"unsupported task {task!r}; expected one of {SUPPORTED_TASKS}")
    return canon


def _validate_split(split: object) -> str:
    if not isinstance(split, str):
        raise ValueError(f"split must be one of {ALLOWED_SPLITS}, got {split!r}")
    canon = str.__str__(split)
    if canon not in ALLOWED_SPLITS:
        raise ValueError(f"split {split!r} is not allowed; expected one of {ALLOWED_SPLITS}")
    return canon


def _validate_seeds(seeds: object, expected_split: str) -> tuple[int, ...]:
    if isinstance(seeds, (str, bytes, bytearray, Mapping)) or not isinstance(seeds, Iterable):
        raise ValueError(f"seeds must be an iterable of non-negative integers, got {type(seeds).__name__}")
    validated: list[int] = []
    seen: set[int] = set()
    for raw_seed in seeds:
        seed = _validate_non_bool_int(raw_seed, "seed", minimum=0)
        actual_split = theta.split_of(seed)
        if actual_split not in ALLOWED_SPLITS:
            raise ValueError(f"seed {seed} belongs to forbidden split {actual_split!r}")
        if actual_split != expected_split:
            raise ValueError(
                f"seed {seed} belongs to split {actual_split!r}, expected {expected_split!r}"
            )
        if seed in seen:
            raise ValueError(f"duplicate seed {seed}")
        seen.add(seed)
        validated.append(seed)
    if not validated:
        raise ValueError("seeds must contain at least one seed")
    return tuple(validated)


def _stable_digest(kind: str, payload: tuple[object, ...]) -> bytes:
    encoded = json.dumps(
        [_DIGEST_NAMESPACE, kind, list(payload)],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).digest()


def sample_groups(
    seeds: Iterable[int],
    *,
    task: str,
    group_size: int,
    sampling_seed: int = 0,
    policy_version: str = "v1",
    split: str = "dev",
) -> list[RolloutSpec]:
    """Build deterministic flat GRPO rollout groups for validated environment seeds."""
    canon_task = _validate_task(task)
    canon_group_size = _validate_non_bool_int(group_size, "group_size", minimum=MIN_GROUP_SIZE)
    canon_sampling_seed = _validate_non_bool_int(sampling_seed, "sampling_seed", minimum=0)
    canon_policy_version = _validate_non_empty_str(policy_version, "policy_version")
    canon_split = _validate_split(split)
    canon_seeds = _validate_seeds(seeds, canon_split)

    rollouts: list[RolloutSpec] = []
    for seed in canon_seeds:
        group_digest = _stable_digest(
            "group",
            (canon_task, canon_split, seed, canon_policy_version, canon_sampling_seed, canon_group_size),
        )
        group_id = f"grp_{group_digest[:12].hex()}"
        used_policy_seeds: set[int] = set()
        for rollout_index in range(canon_group_size):
            rollout_digest = _stable_digest(
                "rollout",
                (
                    group_id,
                    canon_task,
                    canon_split,
                    seed,
                    canon_policy_version,
                    canon_sampling_seed,
                    canon_group_size,
                    rollout_index,
                ),
            )
            rollout_id = f"{group_id}_r{rollout_index:02d}_{rollout_digest[:8].hex()}"
            attempt = 0
            while True:
                policy_digest = _stable_digest(
                    "policy_seed",
                    (
                        group_id,
                        canon_task,
                        canon_split,
                        seed,
                        canon_policy_version,
                        canon_sampling_seed,
                        canon_group_size,
                        rollout_index,
                        attempt,
                    ),
                )
                policy_seed = int.from_bytes(policy_digest[:8], "big") & _POLICY_SEED_MASK
                if policy_seed not in used_policy_seeds:
                    used_policy_seeds.add(policy_seed)
                    break
                attempt += 1
            rollouts.append(
                RolloutSpec(
                    task=canon_task,
                    seed=seed,
                    group_id=group_id,
                    rollout_id=rollout_id,
                    policy_seed=policy_seed,
                    policy_version=canon_policy_version,
                )
            )
    return rollouts


def _extract_task_seed_keys(samples: object, label: str) -> set[tuple[str, int]]:
    if isinstance(samples, (str, bytes, bytearray, Mapping)) or not isinstance(samples, Iterable):
        raise ValueError(f"{label} must be an iterable of rollout specs, got {type(samples).__name__}")
    keys: set[tuple[str, int]] = set()
    for idx, item in enumerate(samples):
        if isinstance(item, Mapping):
            if "task" not in item or "seed" not in item:
                raise ValueError(f"{label}[{idx}] mapping must contain 'task' and 'seed'")
            raw_task = item["task"]
            raw_seed = item["seed"]
        else:
            if not hasattr(item, "task") or not hasattr(item, "seed"):
                raise ValueError(f"{label}[{idx}] must define 'task' and 'seed' attributes")
            raw_task = item.task
            raw_seed = item.seed
        task = _validate_non_empty_str(raw_task, f"{label}[{idx}].task")
        seed = _validate_non_bool_int(raw_seed, f"{label}[{idx}].seed", minimum=0)
        keys.add((task, seed))
    return keys


def assert_disjoint(train: Iterable[RolloutSpec], validation: Iterable[RolloutSpec]) -> None:
    """Assert that train and validation share no (task, seed) pairs."""
    train_keys = _extract_task_seed_keys(train, "train")
    validation_keys = _extract_task_seed_keys(validation, "validation")
    overlap = sorted(train_keys & validation_keys)
    if overlap:
        preview = ", ".join(f"({task!r}, {seed})" for task, seed in overlap[:5])
        suffix = f" (+{len(overlap) - 5} more)" if len(overlap) > 5 else ""
        raise ValueError(f"train and validation overlap on (task, seed): {preview}{suffix}")


__all__ = [
    "ALLOWED_SPLITS",
    "MIN_GROUP_SIZE",
    "RolloutSpec",
    "SUPPORTED_TASKS",
    "assert_disjoint",
    "sample_groups",
]
