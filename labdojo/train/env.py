"""In-process training episodes backed by the Eval trial protocol."""

from dataclasses import dataclass
from pathlib import Path
import re

from labdojo.evalkit import driver
from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import EXAMPLES, ROOT as EVAL_ROOT, Task, canonical, clone, digest, read_files
from labdojo.simulator import theta


@dataclass(frozen=True)
class EpisodeSpec:
    task: str
    seed: int
    lang: str = "en"
    limits: dict | None = None
    profile: dict | None = None
    max_turns: int = 32


@dataclass(frozen=True)
class StepResult:
    view: dict
    receipt: dict
    terminated: bool
    truncated: bool


def _episode_inputs(spec):
    """Resolve trusted local inputs shared by episode setup and host verification."""
    if not isinstance(spec, EpisodeSpec):
        raise ValueError("expected an EpisodeSpec")
    if type(spec.seed) is not int or theta.split_of(spec.seed) not in ("dev", "public"):
        raise ValueError("training requires a dev or public seed")
    if type(spec.task) is not str:
        raise ValueError("expected a built-in task name")
    if spec.lang not in ("en", "zh"):
        raise ValueError("unsupported language")
    if type(spec.max_turns) is not int or spec.max_turns < 1:
        raise ValueError("max_turns must be a positive integer")
    overrides = {} if spec.limits is None else clone(spec.limits)
    if type(overrides) is not dict or "model_calls" in overrides:
        raise ValueError("limits must be a budget object without model_calls")
    if spec.task == "dispatch":
        folder = Path(__file__).resolve().parent / "tasks" / "dispatch"
    elif spec.task in EXAMPLES:
        folder = EVAL_ROOT / "examples" / spec.task
    else:
        raise ValueError("training requires a built-in task")
    if not folder.is_dir() or folder.resolve() != folder:
        raise ValueError(f"built-in task directory unavailable: {spec.task}")
    profile = None
    if spec.profile is not None:
        from labdojo.calibration.reader_profile import ReaderProfile

        profile = ReaderProfile.parse(clone(spec.profile)).as_dict()
    return folder, overrides, profile


def _decision_request(decision, key):
    try:
        req = driver.request(decision, key)
    except ValueError:
        return None
    if req["op"] == "stage":
        name = req["name"]
        return req if isinstance(name, str) and 1 <= len(name) <= 128 else None
    field = "action" if req["op"] == "act" else "answer"
    return req if isinstance(req[field], dict) else None


def _copy_step(result):
    return StepResult(clone(result.view), clone(result.receipt), result.terminated, result.truncated)


class TrainEnv:
    """Give a trusted host a single episode with a public-only policy interface."""

    def __init__(self):
        self._trial = None

    def reset(self, spec):
        folder, overrides, profile = _episode_inputs(spec)
        task = Task.load(read_files(folder), trust=folder)
        trial = Trial(task, seed=spec.seed, lang=spec.lang, overrides=overrides, profile=profile)
        view = trial.view()
        self._trial = trial
        self._max_turns = spec.max_turns
        self._steps = {}
        self._turns = []
        self._next_turn_id = 1
        return view

    def _active_trial(self):
        if self._trial is None:
            raise ValueError("reset the environment before use")
        return self._trial

    def _new_id(self, *, skip=None):
        while True:
            key = f"turn.{self._next_turn_id}"
            self._next_turn_id += 1
            if key != skip and key not in self._steps:
                return key

    def step(self, decision, *, request_id=None):
        trial = self._active_trial()
        if request_id is not None and (
            not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", request_id)
        ):
            raise ValueError("invalid request id")
        decision = clone(decision)
        decision_key = canonical(decision)
        if request_id in self._steps:
            previous, snapshot = self._steps[request_id]
            if decision_key != previous:
                raise ValueError("request id already used for a different payload")
            return _copy_step(snapshot)
        if trial.status != "open":
            raise ValueError("episode already sealed")

        key = self._new_id() if request_id is None else request_id
        req = _decision_request(decision, key)
        at_ms = trial.elapsed()
        if at_ms >= trial.limits["wall_s"] * 1000:
            receipt = trial.request({"op": "finish", "id": key})
        elif req is None:
            # Malformed envelopes count as policy turns. Trial journals only its own requests.
            receipt = {"ok": False, "error": "invalid_decision", "id": key, "status": trial.status}
        else:
            receipt = trial.request(req)
        # Eval journals admitted requests. Train also needs all rejected decisions.
        self._turns.append({"decision": decision, "receipt": receipt, "id": key,
                            "at_ms": trial.seen[key]["at_ms"] if key in trial.seen else at_ms})
        if trial.status == "open" and len(self._steps) + 1 == self._max_turns:
            trial.request({"op": "finish", "id": self._new_id(skip=key)})

        result = StepResult(
            trial.view(), receipt, trial.status == "submitted", trial.status in ("timeout", "no_submission"),
        )
        self._steps[key] = (decision_key, result)
        return _copy_step(result)

    def finish(self):
        trial = self._active_trial()
        if trial.status == "open":
            trial.request({"op": "finish", "id": self._new_id()})
        data = trial.record()
        del data["sha256"]
        data["training"] = {"max_turns": self._max_turns, "turns": self._turns}
        return clone({**data, "sha256": digest(data)})

    def close(self):
        self._trial = None
        self._steps = {}
        self._turns = []
