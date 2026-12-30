"""声明式 LabWorld 题包的训练接口。只有原生 Trial 执行命令、计费和判分。"""

import re

from labdojo.evalkit.task import canonical, clone, digest
from labdojo.evalkit.world import reference, trial as native
from labdojo.evalkit.world.client import REQUEST_ID
from labdojo.evalkit.world.spec import Task


def validated_task(task):
    if type(task) is not Task:
        raise ValueError("expected a declarative LabWorld Task")
    # EvalKit validates all required and optional files. Keep the precise bytes
    # that were supplied, including the absence of an optional translation.
    # Never rely on the mutable parsed tables of a caller-supplied object.
    return Task.load(task.files)


def unpack(package):
    """A manifest contains only frozen UTF-8 bytes and their native task digest."""
    if (type(package) is not dict or set(package) != {"files", "task_sha256"}
            or package["task_sha256"] != digest(package["files"])):
        raise ValueError("invalid LabWorld task descriptor or digest")
    return validated_task(Task.load(package["files"]))


def reference_policy(task):
    steps = reference.decisions(task)

    def decide(view, previous):
        try:
            argv = next(steps) if previous is None else steps.send(reference.feedback(previous))
        except StopIteration as exc:
            raise ValueError("LabWorld reference ended without submission") from exc
        return {"argv": argv}

    return decide


def _argv(decision):
    if type(decision) is not dict or decision.keys() != {"argv"}:
        return None
    args = decision["argv"]
    return args if args and native.valid_argv(args) else None


def _refusal(key, expired):
    return {"ok": False, "error": "invalid_decision", "id": key, "status": "timeout" if expired else "open"}


def command(trial, decision, key):
    args = _argv(decision)
    if args is not None:
        row = trial.command(args, key=key)
        return row["receipt"], row["elapsed_ms"]
    # A malformed decision uses a turn, never a CLI request. It cannot keep a timed-out trial alive.
    at_ms = max(trial.at_ms, native.now_ms() - trial.identity["started_ms"])
    expired = at_ms >= trial.limits["wall_s"] * 1000
    if expired:
        trial.finish(replay_ms=at_ms)
    return _refusal(key, expired), at_ms


class _ObservedReplay(native.Trial):
    """Keep the initial public view and each subsequent view during the native replay."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.views = [self.view()]

    def command(self, *args, **kwargs):
        row = super().command(*args, **kwargs)
        self.views.append(self.view())
        return row


def _turns(history, replayed, policy):
    index = last = 0
    previous = None
    seen = set()
    turns = []
    deadline = replayed.limits["wall_s"] * 1000
    for turn in history:
        view = replayed.views[index]
        if (type(turn) is not dict or set(turn) != {"id", "decision", "receipt", "at_ms"}
                or type(turn["id"]) is not str or not re.fullmatch(REQUEST_ID, turn["id"])
                or turn["id"] in seen or view["status"] != "open" or last >= deadline
                or type(turn["at_ms"]) is not int or not last <= turn["at_ms"] <= replayed.at_ms):
            raise ValueError("invalid or duplicate LabWorld training turn")
        key, decision, last = turn["id"], turn["decision"], turn["at_ms"]
        seen.add(key)
        args = _argv(decision)
        if args is None:
            receipt = _refusal(key, last >= deadline)
        else:
            if index >= len(replayed.journal):
                raise ValueError("missing LabWorld trial request")
            row = replayed.journal[index]
            if row["id"] != key or row["argv"] != args or row["elapsed_ms"] != last:
                raise ValueError("training turn differs from the LabWorld request")
            receipt = row["receipt"]
            index += 1
        if canonical(receipt) != canonical(turn["receipt"]):
            raise ValueError("unexpected LabWorld training receipt")
        if policy is not None and canonical(policy(clone(view), clone(previous))) != canonical(decision):
            raise ValueError("action differs from the selected policy")
        budget = view["budget"]
        used = {k: limit - budget["remaining"][k] for k, limit in budget["limits"].items() if k != "wall_s"}
        turns.append({"previous": previous, "used": used, "decision": decision})
        previous = receipt
    if index != len(replayed.journal):
        raise ValueError("unmatched LabWorld trial request")
    return turns


def verify(record, spec, task, *, policy=None):
    """Check both ledgers. Only replay the installed runtime with a validated declarative package."""
    if type(record) is not dict or record.pop("sha256", None) != digest(record):
        raise ValueError("training record digest mismatch")
    training = record.pop("training", None)
    if (type(training) is not dict or set(training) != {"max_turns", "turns"}
            or type(training["max_turns"]) is not int or training["max_turns"] != spec.max_turns
            or type(training["turns"]) is not list or len(training["turns"]) > spec.max_turns):
        raise ValueError("training turn limit or history mismatch")
    identity = record.get("identity")
    expected = dict(seed=spec.seed, lang=spec.lang, mode="interactive", model="interactive",
                    task_sha256=digest(task.files))
    if (record.get("files") != task.files or type(identity) is not dict
            or canonical({k: identity.get(k) for k in expected}) != canonical(expected)):
        raise ValueError("LabWorld task or identity differs from the episode specification")
    if type(record.get("report")) is not dict or type(record.get("native_jsonl")) is not str:
        raise ValueError("reward requires a sealed LabWorld record")
    record["sha256"] = digest(record)
    try:
        replayed = _ObservedReplay.replay(record, task=task)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid LabWorld trial record") from exc
    turns = _turns(training["turns"], replayed, policy)
    if policy is not None and replayed.status == "unfinished" and len(turns) < spec.max_turns:
        raise ValueError("selected policy ended before submission")
    grade = replayed.grade()
    reward = {"reward": int(grade["strict_pass"]), "score": grade["score"],
              "strict_pass": grade["strict_pass"], "status": grade["status"]}
    return reward, replayed.views[0], turns
