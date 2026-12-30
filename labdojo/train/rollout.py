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
    reference = getattr(Task.load(read_files(folder), trust=folder).code, "reference", None)
    if not callable(reference):
        raise ValueError(f"task {spec.task!r} does not provide reference(view)")
    return reference


def check_solvable(spec: EpisodeSpec):
    """Filter training combinations the installed reference cannot complete."""
    example = rollout(spec, example_policy(spec, "reference", 0))
    if not example.grade["strict_pass"]:
        name = spec.task if type(spec.task) is str else spec.task.info["id"]
        raise ValueError(f"reference cannot complete task {name} under this budget")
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
    finally:
        env.close()
    return Rollout(record, turns, verify_reward(record, spec))


def example_policy(spec, name, policy_seed):
    """Explicit baselines. The reference receives public views only."""
    if name == "reference":
        if type(spec.task) is not str:
            from .world import reference_policy

            return reference_policy(_episode_inputs(spec)[0])
        reference = _reference(spec)
        return lambda view, previous: reference(view)
    if name == "fixed" and type(spec.task) is not str:
        from labdojo.evalkit.world.recovery import decisions

        task = _episode_inputs(spec)[0]
        if task.world["goal"] == "recovery":
            commands = decisions(task.parameters, fixed=True)
            return lambda view, previous: {"argv": next(commands)}
    if name not in ("random", "fixed") or spec.task != "dispatch":
        raise ValueError("random and fixed baselines require dispatch")
    rng = Random(policy_seed)

    def decide(view, previous):
        if not view["events"]:
            return {"action": {"type": "inspect"}}
        return {"submit": {"route": rng.choice(("A", "B")) if name == "random" else "A"}}

    return decide
