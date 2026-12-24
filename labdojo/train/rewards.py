"""Verify a sealed training record using the locally trusted Eval task."""

import re

from labdojo.evalkit.engine import Trial
from labdojo.evalkit.task import canonical, clone, digest, read_files

from .env import _decision_request, _episode_inputs


def _verify_turns(training, replayed, spec):
    if (type(training) is not dict or set(training) != {"max_turns", "turns"}
            or type(training["max_turns"]) is not int or training["max_turns"] != spec.max_turns
            or type(training["turns"]) is not list or len(training["turns"]) > spec.max_turns):
        raise ValueError("training turn limit or history mismatch")
    seen = set()
    journal = replayed.journal
    index = last = 0
    status = "open"
    for turn in training["turns"]:
        if (type(turn) is not dict or set(turn) != {"id", "decision", "receipt", "at_ms"}
                or type(turn["id"]) is not str or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", turn["id"])
                or turn["id"] in seen or status != "open"
                or type(turn["at_ms"]) is not int or turn["at_ms"] < last):
            raise ValueError("invalid or duplicate training turn")
        key = turn["id"]
        seen.add(key)
        last = turn["at_ms"]
        req = _decision_request(turn["decision"], key)
        if req is None and last < replayed.limits["wall_s"] * 1000:
            refusal = {"ok": False, "error": "invalid_decision", "id": key, "status": "open"}
            if canonical(turn["receipt"]) != canonical(refusal):
                raise ValueError("invalid training refusal")
            continue
        if index >= len(journal):
            raise ValueError("missing trial request")
        row = journal[index]
        # A pre-call timeout seals the Trial immediately. A timeout inside
        # Trial.request keeps the actual request and its wall-budget refusal.
        if last >= replayed.limits["wall_s"] * 1000 and row["request"]["op"] == "finish":
            req = {"op": "finish", "id": key}
        if (row["at_ms"] != last or canonical(req) != canonical(row["request"])
                or canonical(turn["receipt"]) != canonical(row["receipt"])):
            raise ValueError("training turn differs from the replayed trial")
        index += 1
        status = row["receipt"]["status"]
    # A host finish following the last action or explicit early finish costs no model turn.
    if index < len(journal):
        end = journal[index]
        if (index + 1 != len(journal) or end["request"]["op"] != "finish"
                or end["request"]["id"] in seen or end["at_ms"] < last):
            raise ValueError("unmatched trial request")


def verify_reward(record, spec):
    """Return a binary reward after full replay, or raise on an invalid record."""
    folder, overrides, profile = _episode_inputs(spec)
    record = clone(record)
    if not isinstance(record, dict) or not isinstance(record.get("report"), dict):
        raise ValueError("reward requires a sealed trial record")
    if record.get("files") != read_files(folder):
        raise ValueError("record task differs from the selected built-in task")

    identity = record.get("identity")
    expected = {"seed": spec.seed, "lang": spec.lang, "mode": "interactive",
                "model": "interactive", "overrides": overrides, "profile": profile}
    if not isinstance(identity, dict) or canonical({k: identity.get(k) for k in expected}) != canonical(expected):
        raise ValueError("trial identity differs from the episode specification")

    if record.pop("sha256", None) != digest(record):
        raise ValueError("training record digest mismatch")
    training = record.pop("training", None)
    record["sha256"] = digest(record)
    replayed = Trial.replay(record, trust=folder)
    _verify_turns(training, replayed, spec)
    if replayed.status not in ("submitted", "no_submission", "timeout"):
        raise ValueError("reward requires a sealed training episode")
    grade = replayed.grade()
    return {"reward": int(grade["strict_pass"]), "score": grade["score"],
            "strict_pass": grade["strict_pass"], "status": grade["status"]}
