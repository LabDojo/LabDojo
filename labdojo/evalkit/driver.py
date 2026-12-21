"""Trusted one-turn runners, reference policies and JSONL playback."""

import shlex
import subprocess

from . import storage
from .task import canonical, parse


def request(decision, key):
    if not isinstance(decision, dict):
        raise ValueError("a decision must be an object")
    for field, op, target in (("action", "act", "action"), ("submit", "submit", "answer"),
                              ("stage", "stage", "name")):
        if decision.keys() == {field}:
            return {"op": op, "id": key, target: decision[field]}
    raise ValueError("expected a single action, stage or submit")


def reference(trial):
    if not callable(getattr(trial.task.code, "reference", None)):
        raise ValueError("provide --actions or --agent-command for tasks without reference(view)")
    return trial.task.code.reference(trial.view())


def play(trial, directory=None, *, actions=None, command=None):
    """Persist charges before invoking an adapter. Failure to run it is not a graded answer."""
    def issue(req):
        reply = trial.request(req)
        if directory is not None:
            storage.save(directory, trial)
        return reply

    previous = None
    for index in range(1, 10_001):
        key = f"turn.{index}"
        if trial.elapsed() >= trial.limits["wall_s"] * 1000:
            issue({"op": "finish", "id": key})
            break
        if command is not None:
            if not issue({"op": "call", "id": f"call.{index}"})["ok"]:
                break
            prompt = canonical({**trial.view(), "previous": previous}) + "\n"
            remaining = trial.limits["wall_s"] - trial.elapsed() / 1000
            try:
                result = subprocess.run(shlex.split(command), input=prompt, text=True, encoding="utf-8",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                                        timeout=max(0.001, remaining))
            except subprocess.TimeoutExpired:
                if trial.elapsed() < trial.limits["wall_s"] * 1000:
                    raise
                issue({"op": "finish", "id": key})
                break
            if result.returncode:
                raise ValueError(f"adapter exited {result.returncode}, trial remains ungraded")
            decision = parse(result.stdout)
        elif actions is not None:
            try:
                decision = next(actions)
            except StopIteration:
                issue({"op": "finish", "id": key})
                break
        else:
            decision = reference(trial)
        previous = issue(request(decision, key))
        if trial.status != "open":
            break
        if not previous["ok"] and actions is None and command is None:
            issue({"op": "finish", "id": f"stop.{index}"})
            break
    else:
        raise ValueError("decision limit reached, check the policy")
    return trial


def summary(trial):
    record = trial.record()
    if record["report"] is None:
        raise ValueError("open trial, submit an answer or use verify --finish")
    return {**record["report"], "sha256": record["sha256"]}


def metrics(trials):
    if not trials:
        raise ValueError("no trials")
    first = trials[0].identity
    seen, rows = set(), []
    keys = ("task_sha256", "lang", "mode", "model", "overrides", "runtime", "protocol")
    for trial in trials:
        if any(canonical(trial.identity[k]) != canonical(first[k]) for k in keys):
            raise ValueError("cannot pool different tasks, budgets, languages, versions, models or runners")
        seed = trial.identity["seed"]
        if seed in seen:
            raise ValueError("duplicate seed")
        seen.add(seed)
        rows.append(summary(trial))
    passed = sum(r["strict_pass"] for r in rows)
    return {"task": trials[0].task.info, "mode": first["mode"], "model": first["model"],
            "n": len(rows), "passed": passed, "pass_rate": passed / len(rows),
            "submitted": sum(r["status"] == "submitted" for r in rows),
            "mean_score": sum(r["score"] for r in rows) / len(rows)}
