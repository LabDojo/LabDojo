"""Generate dispatch demonstrations and rederive every training message from Eval."""

from dataclasses import asdict, dataclass
from pathlib import Path
import re

from labdojo.evalkit.task import canonical, clone, digest

from .adapters.dialogue import dispatch_spec, feedback, prompt
from .env import StepResult, TrainEnv
from .scenarios import SCRIPTED_TEACHERS, plan_scenarios, scripted_teacher, validate_scenarios
from .selection import select_demonstrations
from .traces import new_output, read_json, training_sample, write_json


FORMAT = "labdojo.train.demonstrations.v1"


@dataclass(frozen=True)
class DataPlan:
    train_size: int = 32
    validation_size: int = 8
    seed: int = 17

    def split(self):
        if (any(type(n) is not int or n < 1 for n in (self.train_size, self.validation_size))
                or self.train_size + self.validation_size > 1000 or type(self.seed) is not int or self.seed < 0):
            raise ValueError("invalid dispatch split")
        split = plan_scenarios(self.train_size, self.validation_size, seed=self.seed)
        validate_scenarios(split)
        return split


def _policies(strategies, teacher_id, attempts):
    if type(attempts) is not int or not 1 <= attempts <= 64:
        raise ValueError("expected 1 to 64 attempts per training scenario")
    if teacher_id is not None:
        if (strategies is not None or type(teacher_id) is not str or teacher_id in SCRIPTED_TEACHERS
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", teacher_id)):
            raise ValueError("supply a short, unique teacher ID instead of scripted strategies")
        return [teacher_id] * attempts
    if (type(strategies) is not list or not strategies or attempts != 1
            or any(name not in SCRIPTED_TEACHERS for name in strategies) or len(set(strategies)) != len(strategies)):
        raise ValueError("expected distinct built-in strategies, one attempt each")
    return strategies


def _assistant(action):
    return {"role": "assistant", "content": canonical(action)}


def _record(seed, policy):
    """The policy only sees the conversation up to its current decision."""
    env = TrainEnv()
    try:
        messages = prompt(env.reset(dispatch_spec(seed)))
        while True:
            action = clone(policy(clone(messages)))
            step = env.step(action)
            messages.append(_assistant(action))
            if step.terminated or step.truncated:
                return env.finish(), digest(messages)
            messages.append(feedback(step))
    finally:
        env.close()


def _candidate(record, seed, name, seen):
    # training_sample replays the complete sealed trial, including rejected turns.
    sample = training_sample(record, dispatch_spec(seed), str(seed), name)
    trial = record["identity"]["trial_id"]
    if trial in seen:
        raise ValueError("duplicate demonstration episode")
    seen.add(trial)
    turns = sample["turns"]
    if not turns or any(t["id"] != f"turn.{n}" for n, t in enumerate(record["training"]["turns"], 1)):
        raise ValueError("invalid demonstration turn order")
    if record["report"]["status"] == "no_submission" and len(turns) < dispatch_spec(seed).max_turns:
        raise ValueError("unexpected early end to demonstration")
    brief = sample["initial"]
    limits = brief["budget"]
    messages = prompt({**brief, "budget": {"limits": limits}})
    baseline = scripted_teacher(name) if name in SCRIPTED_TEACHERS else None
    for turn in turns:
        if turn["previous"] is not None:
            # Dispatch charges integer units. Wall time never enters feedback.
            remaining = {key: limits[key] - value for key, value in turn["used"].items()}
            step = StepResult({"budget": {"remaining": remaining}}, turn["previous"], False, False)
            messages.append(feedback(step))
        if baseline and canonical(baseline(clone(messages))) != canonical(turn["decision"]):
            raise ValueError("demonstration differs from the named strategy")
        messages.append(_assistant(turn["decision"]))
    return {"scenario": str(seed), "passed": bool(sample["reward"]), "messages": messages}


def _walk(root, config, *, write=False, teacher=None):
    """Run or verify the same ordered plan. Archive values never name an executable."""
    if type(config) is not dict or set(config) != {"plan", "strategies", "teacher_id", "attempts", "partition"}:
        raise ValueError("invalid demonstration configuration")
    if type(config["plan"]) is not dict or set(config["plan"]) != {"train_size", "validation_size", "seed"}:
        raise ValueError("invalid demonstration plan")
    partition = config["partition"]
    if partition not in ("train", "validation") or (partition == "validation" and config["attempts"] != 1):
        raise ValueError("invalid demonstration partition")
    names = _policies(config["strategies"], config["teacher_id"], config["attempts"])
    plan = DataPlan(**config["plan"]).split()
    seeds = plan[partition]
    private = root / "private"
    if write:
        private.mkdir(mode=0o700)
    elif (private.is_symlink() or not private.is_dir()
          or {p.name for p in private.iterdir()} != {f"{i}.json" for i in range(len(seeds) * len(names))}):
        raise ValueError("incomplete or extra private demonstration records")

    seen, candidates, entries = set(), [], []
    scores = {name: {"passed": 0, "episodes": 0, "decisions": 0} for name in names}
    if partition == "validation":
        for score in scores.values():
            score.update(inspected=0, submitted=0, route_counts={"A": 0, "B": 0, "other": 0})
    for seed in seeds:
        for name in names:
            path = private / f"{len(entries)}.json"
            if write:
                policy = teacher if teacher is not None else scripted_teacher(name)
                record, actual = _record(seed, policy)
                write_json(path, record)
            else:
                record = read_json(path)
            candidate = _candidate(record, seed, name, seen)
            conversation = digest(candidate["messages"])
            if write and actual != conversation:
                raise ValueError("live messages differ from replayed observations")
            entries.append({"sha256": record["sha256"], "dialogue": conversation})
            scores[name]["passed"] += int(candidate["passed"])
            scores[name]["episodes"] += 1
            scores[name]["decisions"] += len(candidate["messages"]) // 2
            if partition == "validation":
                turns = record["training"]["turns"]
                scores[name]["inspected"] += int(any("event" in turn["receipt"] for turn in turns))
                if record["report"]["status"] == "submitted":
                    scores[name]["submitted"] += 1
                    answer = turns[-1]["decision"]["submit"]
                    route = answer.get("route") if type(answer) is dict and set(answer) == {"route"} else None
                    scores[name]["route_counts"][route if route in ("A", "B") else "other"] += 1
            candidates.append(candidate)

    if partition == "train":
        rows, counts = select_demonstrations(candidates)
    else:
        # No labels, demonstrations or scores from validation may become examples.
        rows = []
        counts = {"verified": len(entries)}
    report = {**counts, "partition": partition, "scenarios": len(seeds), "by_policy": scores,
              "passed": sum(value["passed"] for value in scores.values())}
    manifest = {"format": FORMAT, "config": config, "split": plan, "records": entries,
                "report": report, "data_sha256": digest(rows)}
    return {**manifest, "sha256": digest(manifest)}, rows


def _jsonl(rows):
    return "".join(canonical(row) + "\n" for row in rows).encode("utf-8")


def _summary(manifest):
    return {**manifest["report"], "manifest_sha256": manifest["sha256"],
            "data_sha256": manifest["data_sha256"], "validation_size": len(manifest["split"]["validation"])}


def _collect(out, plan, partition, strategies, teacher, teacher_id, attempts):
    if not isinstance(plan, DataPlan) or (teacher_id is None) != (teacher is None):
        raise ValueError("provide a DataPlan and pair any teacher with its ID")
    if teacher is not None and not callable(teacher):
        raise ValueError("expected a callable teacher")
    if teacher is None and strategies is None:
        strategies = list(SCRIPTED_TEACHERS)
    _policies(strategies, teacher_id, attempts)
    config = {"plan": asdict(plan), "partition": partition, "strategies": strategies,
              "teacher_id": teacher_id, "attempts": attempts}
    root = new_output(out)
    manifest, rows = _walk(root, config, write=True, teacher=teacher)
    if partition == "train":
        with (root / "samples.jsonl").open("xb") as stream:
            stream.write(_jsonl(rows))
    # Last file marks completion. A stopped run cannot be used for training.
    write_json(root / "manifest.json", manifest)
    return _summary(manifest)


def generate(out, plan=DataPlan(), *, strategies=None, teacher=None, teacher_id=None, attempts=1):
    """Record only the training split. Use an explicit, trusted callable for model inference."""
    return _collect(out, plan, "train", strategies, teacher, teacher_id, attempts)


def _verified(directory, expected=None, *, training=False):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected a local demonstration directory")
    manifest = read_json(root / "manifest.json")
    if (type(manifest) is not dict or manifest.get("format") != FORMAT
            or (expected is not None and manifest.get("sha256") != expected)
            or manifest.get("sha256") != digest({k: v for k, v in manifest.items() if k != "sha256"})):
        raise ValueError("demonstration manifest mismatch")
    rebuilt, rows = _walk(root, manifest.get("config"))
    if canonical(rebuilt) != canonical(manifest):
        raise ValueError("demonstration archive differs from replay")
    samples = root / "samples.jsonl"
    if rebuilt["report"]["partition"] == "train":
        if samples.is_symlink() or not samples.is_file() or samples.read_bytes() != _jsonl(rows):
            raise ValueError("demonstrations differ from verified observations")
    elif training or samples.exists() or samples.is_symlink():
        raise ValueError("validation runs cannot supply training examples")
    return rebuilt, rows


def verify_data(directory, expected=None):
    """Independently rebuild the transcript and selection without calling the model."""
    return _summary(_verified(directory, expected)[0])


def training_plan(source=None, expected=None, *, plan=None):
    """Share one audited split across native trainers, or configure RL from scratch."""
    if source is None:
        if expected is not None:
            raise ValueError("a manifest digest requires an archive")
        plan = DataPlan() if plan is None else plan
        provenance = {}
    else:
        if plan is not None:
            raise ValueError("use the original split when continuing from demonstrations")
        manifest, _ = _verified(source, expected, training=True)
        plan = DataPlan(**manifest["config"]["plan"])
        provenance = {"manifest_sha256": manifest["sha256"]}
    if not isinstance(plan, DataPlan):
        raise ValueError("expected a dispatch plan")
    return plan, provenance


def assess(directory, out, *, expected=None, strategies=None, teacher=None, teacher_id=None):
    """Run an independent policy on the held-out development conditions only."""
    plan, _ = training_plan(directory, expected)
    return _collect(out, plan, "validation", strategies, teacher, teacher_id, 1)
