"""Trusted one-turn runners, reference policies and JSONL playback."""

from contextlib import suppress
import os
import shlex
import signal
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


def _adapter_turn(trial, command, index, issue, previous):
    """Launch only after admission. Reap the child even if saving the charge fails."""
    process = None

    def start():
        nonlocal process
        process = subprocess.Popen(
            shlex.split(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=os.name == "posix",
        )

    try:
        if not issue({"op": "call", "id": f"call.{index}"}, start_adapter=start)["ok"]:
            return None
        prompt = canonical({**trial.view(), "previous": previous}) + "\n"
        remaining = trial.limits["wall_s"] - trial.elapsed() / 1000
        output, _ = process.communicate(prompt, timeout=max(0.001, remaining))
        if process.returncode:
            raise ValueError(f"adapter exited {process.returncode}, trial remains ungraded")
        return parse(output)
    except BaseException:
        if process is not None:
            with process:
                if os.name == "posix":
                    # A wrapper can exit while its worker is still holding the output pipe.
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
        raise


def play(trial, directory=None, *, actions=None, command=None):
    """Persist each successful adapter start before sending the public view."""
    def issue(req, *, start_adapter=None):
        reply = trial.request(req, start_adapter=start_adapter)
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
            try:
                decision = _adapter_turn(trial, command, index, issue, previous)
            except subprocess.TimeoutExpired:
                if trial.elapsed() < trial.limits["wall_s"] * 1000:
                    raise
                issue({"op": "finish", "id": key})
                break
            if trial.status != "open":
                break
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
        if trial.identity.get("profile_sha256") != first.get("profile_sha256"):
            raise ValueError("cannot pool trials with different calibration profiles")
        if any(canonical(trial.identity[k]) != canonical(first[k]) for k in keys):
            raise ValueError("cannot pool different tasks, budgets, languages, versions, models or runners")
        seed = trial.identity["seed"]
        if seed in seen:
            raise ValueError("duplicate seed")
        seen.add(seed)
        rows.append(summary(trial))
    passed = sum(r["strict_pass"] for r in rows)
    return {"task": trials[0].task.info, "mode": first["mode"], "model": first["model"],
            **trials[0].profile_info(),
            "n": len(rows), "passed": passed, "pass_rate": passed / len(rows),
            "submitted": sum(r["status"] == "submitted" for r in rows),
            "mean_score": sum(r["score"] for r in rows) / len(rows)}
