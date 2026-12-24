"""Run a trusted policy on public observations and verify the sealed episode."""

from dataclasses import dataclass
from random import Random
from typing import Callable

from labdojo.evalkit.task import Task, clone, read_files

from .env import EpisodeSpec, TrainEnv, _episode_inputs
from .rewards import verify_reward


@dataclass(frozen=True)
class Rollout:
    """Host-only result. Never pass this object to a policy or tokenizer."""

    record: dict
    turns: list[dict]
    grade: dict


def _reference(spec):
    folder, _, _ = _episode_inputs(spec)
    return Task.load(read_files(folder), trust=folder).code.reference


def check_solvable(spec: EpisodeSpec):
    """Filter training combinations the installed reference cannot complete."""
    reference = _reference(spec)
    example = rollout(spec, lambda view, previous: reference(view))
    if not example.grade["strict_pass"]:
        raise ValueError(f"reference cannot complete task {spec.task} under this budget")
    return example.record["identity"]["runtime"]


def rollout(spec: EpisodeSpec, policy: Callable[[dict, dict | None], dict]) -> Rollout:
    """Run a fresh trusted callable. Inputs are copies taken before each decision."""
    env = TrainEnv()
    try:
        view = env.reset(spec)
        previous = None
        turns = []
        while True:
            decision = clone(policy(clone(view), clone(previous)))
            step = env.step(decision)
            turns.append({"view": view, "previous": previous, "decision": decision})
            if step.terminated or step.truncated:
                break
            view, previous = step.view, step.receipt
        record = env.finish()
        return Rollout(record, turns, verify_reward(record, spec))
    finally:
        env.close()


def example_policy(spec, name, policy_seed):
    """Explicit baselines. The reference receives public views only."""
    if name == "reference":
        reference = _reference(spec)
        return lambda view, previous: reference(view)
    if name not in ("random", "fixed") or spec.task != "dispatch":
        raise ValueError("random and fixed baselines require dispatch")
    rng = Random(policy_seed)

    def decide(view, previous):
        if not view["events"]:
            return {"action": {"type": "inspect"}}
        return {"submit": {"route": rng.choice(("A", "B")) if name == "random" else "A"}}

    return decide
