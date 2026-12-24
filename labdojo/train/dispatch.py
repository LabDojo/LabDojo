"""Public features and independent, reproducible splits for the dispatch exercise."""

from dataclasses import dataclass
from random import Random

from labdojo.evalkit import driver
from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import Task, read_files

from .env import EpisodeSpec, TrainEnv, _episode_inputs

INSPECT = {"action": {"type": "inspect"}}
ROUTES = ("A", "B")
FIELDS = ("wait_s", "service_s", "delay_s")


def features(view):
    """The model receives six observed durations. No answer or seed is an input."""
    routes = view["events"][-1]["observation"]["routes"]
    return tuple(tuple(routes[name][key] for key in FIELDS) for name in ROUTES)


def _probe(seed):
    env = TrainEnv()
    try:
        env.reset(EpisodeSpec("dispatch", seed))
        return features(env.step(INSPECT).view)
    finally:
        env.close()


@dataclass(frozen=True)
class Split:
    train: list[int]
    validation: list[int]


def dispatch_split(train_size=128, validation_size=64, *, seed=17):
    """Partition using visible conditions, never a grade. Hold out high delays."""
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    if any(type(n) is not int or n < 1 for n in (train_size, validation_size)):
        raise ValueError("both partitions need at least one scenario")
    seeds = list(range(1000))  # dev only, independent of official evaluations
    Random(seed).shuffle(seeds)
    train, validation, seen = [], [], set()
    for candidate in seeds:
        case = _probe(candidate)
        key = tuple(sorted(case))  # do not count reversed A/B labels as distinct
        if key in seen:
            continue
        seen.add(key)
        held = max(row[2] for row in case) >= 26
        target, limit = (validation, validation_size) if held else (train, train_size)
        if len(target) < limit:
            target.append(candidate)
        if len(train) == train_size and len(validation) == validation_size:
            return Split(train, validation)
    raise ValueError("insufficient unique dispatch scenarios for the requested split")


def evaluate(seeds, choose):
    """Independent, deterministic Eval runs. choose=None runs the built-in reference."""
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("validation needs distinct scenarios")
    answers = []
    for seed in seeds:
        folder, _, _ = _episode_inputs(EpisodeSpec("dispatch", seed))
        task = Task.load(read_files(folder), trust=folder)
        trial = Trial(task, seed=seed, mode="reference" if choose is None else "script")
        trial.request(driver.request(INSPECT, "inspect"))
        view = trial.view()
        decision = (task.code.reference(view) if choose is None
                    else {"submit": {"route": choose(features(view))}})
        trial.request(driver.request(decision, "submit"))
        verified = Trial.replay(trial.record(), trust=folder)
        answers.append(verified.grade()["strict_pass"])
    return {"passed": sum(answers), "total": len(answers), "pass_rate": sum(answers) / len(answers)}
