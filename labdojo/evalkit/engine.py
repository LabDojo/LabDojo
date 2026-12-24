"""Deterministic transitions. The host supplies time, the author supplies task rules."""

from fractions import Fraction
from functools import cache
from hashlib import sha256
from math import isfinite
import re
from secrets import token_hex
import time

from . import PROTOCOL
from .task import ROOT, RESERVED, Task, canonical, clone, digest, limits


@cache
def _runner_id():
    from labdojo.cli.fingerprint import cli_evaluation_version
    modules = {p.name: p.read_text(encoding="utf-8") for p in ROOT.glob("*.py")}
    # The development CLI fingerprints the simulator separately from Calibrate.
    profile = ROOT.parent / "calibration" / "reader_profile.py"
    modules["calibration/reader_profile.py"] = profile.read_text(encoding="utf-8")
    return digest([PROTOCOL, cli_evaluation_version(), modules])


def runtime_id():
    """Include the files Sim actually opens, even when another layout has identical bytes."""
    from labdojo.simulator.run_workcell import DEFAULT_LAYOUT, DEFAULT_WORKFLOW

    inputs = (DEFAULT_LAYOUT, DEFAULT_WORKFLOW, ROOT.parent / "instrument_assets.toml")
    return digest([_runner_id(), *(sha256(path.read_bytes()).hexdigest() for path in inputs)])


def now_ms():
    return time.time_ns() // 1_000_000


def natural(value):
    return type(value) is int and value >= 0


def valid_charge(key, value):
    return natural(value) or (key == "time_s" and type(value) is float and isfinite(value) and value >= 0)


class Trial:
    """Append one complete, idempotent transition at a time. Never restore Python objects."""

    def __init__(self, task, *, seed=0, lang="en", mode="interactive", overrides=None,
                 started_ms=None, trial_id=None, model=None, profile=None):
        if not natural(seed) or lang not in ("en", "zh") or mode not in (
                "reference", "interactive", "script", "agent", "harbor"):
            raise ValueError("invalid seed, language or runner")
        overrides = {} if overrides is None else overrides
        if not isinstance(overrides, dict) or not overrides.keys() <= task.budget.keys() | {"model_calls"}:
            raise ValueError("unknown budget key")
        self.limits = limits({**task.budget, **overrides})
        if "model_calls" in self.limits and mode != "agent":
            raise ValueError("model_calls requires a host-metered --agent-command")
        if model is None:
            model = mode
            if mode == "harbor":
                model = "oracle" if hasattr(task.code, "reference") else "external"
        if not isinstance(model, str) or not 1 <= len(model) <= 180 or not model.isprintable() or not model.strip():
            raise ValueError("model must be a short nonempty label")
        self.task = task
        self.identity = {
            "protocol": PROTOCOL, "runtime": runtime_id(), "task_sha256": digest(task.files),
            "seed": seed, "lang": lang, "mode": mode, "model": model, "overrides": overrides,
            "trial_id": token_hex(16) if trial_id is None else trial_id,
            "started_ms": now_ms() if started_ms is None else started_ms,
        }
        if (not natural(self.identity["started_ms"]) or not isinstance(self.identity["trial_id"], str)
                or not re.fullmatch("[0-9a-f]{32}", self.identity["trial_id"])):
            raise ValueError("invalid trial identity")
        if profile is None:
            initial = task.code.start(seed, clone(task.parameters))
        else:
            from labdojo.calibration.reader_profile import ReaderProfile

            reader = ReaderProfile.parse(profile)
            start = getattr(task.code, "start_with_profile", None)
            if not callable(start):
                raise ValueError("task does not support a reader profile, try --example reader")
            frozen = reader.as_dict()
            self.identity.update(profile=frozen, profile_sha256=digest(frozen))
            initial = start(seed, clone(task.parameters), reader)
        self.state = clone(initial)
        self.used = {k: 0 for k in self.limits if k != "wall_s"}
        # Preserve fractional seconds across request boundaries without float accumulation.
        self._seconds = Fraction(0)
        self.journal = []
        self.events = []
        self.seen = {}
        self.stage = ""
        self.status = "open"
        self.answer = None
        self.at = 0

    def profile_info(self):
        """Host-only provenance. Agents see the effects through normal observations and costs."""
        if "profile" not in self.identity:
            return {}
        profile = self.identity["profile"]
        return {"profile_sha256": self.identity["profile_sha256"],
                "profile_schema": profile["schema"], "profile_source": profile["source"]}

    def elapsed(self):
        if self.status != "open":
            return self.at
        elapsed = now_ms() - self.identity["started_ms"]
        if elapsed < self.at:
            raise ValueError("clock went backwards")
        return elapsed

    def budget(self):
        wall = min(self.elapsed() / 1000, self.limits["wall_s"])
        used = {**self.used, "wall_s": wall}
        remaining = {k: round(v - used[k], 3) for k, v in self.limits.items()}
        if type(used["time_s"]) is float:
            remaining["time_s"] = float(self.limits["time_s"] - self._seconds)
        return {"limits": self.limits, "used": used, "remaining": remaining}

    def view(self):
        brief = self.task.description(self.identity["lang"])
        return clone({**brief, "stage": self.stage, "events": self.events,
                      "status": self.status, "budget": self.budget()})

    def _action(self, action):
        """Compute on a copy. Even a mutating step cannot spend or reveal a rejected action."""
        if self.identity["runtime"] != runtime_id():
            raise ValueError("runtime changed during trial")
        if not isinstance(action, dict):
            raise ValueError("action must be an object")
        if self.used["actions"] >= self.limits["actions"]:
            return {"ok": False, "error": "budget", "resource": "actions"}
        try:
            state, observation, cost = self.task.code.step(clone(self.state), clone(action))
        except ValueError:
            return {"ok": False, "error": "invalid_action"}
        if (not isinstance(observation, dict) or not isinstance(cost, dict)
                or not cost.keys() <= self.used.keys() - RESERVED
                or not all(valid_charge(k, v) for k, v in cost.items())):
            raise ValueError("invalid observation or resource charge from step")
        cost = clone({"actions": 1, **cost})
        for key in sorted(cost):
            total = (self._seconds + Fraction(str(cost[key])) if key == "time_s"
                     else self.used[key] + cost[key])
            if total > self.limits[key]:
                return {"ok": False, "error": "budget", "resource": key}
        event = clone({"action": action, "observation": observation, "cost": cost})
        return {"ok": True, "event": event, "_next": clone(state)}

    def request(self, req, *, replay_ms=None, start_adapter=None):
        req = clone(req)
        if not isinstance(req, dict) or not isinstance(req.get("id"), str) or not re.fullmatch(
                r"[a-zA-Z0-9_.-]{1,128}", req["id"]):
            raise ValueError("invalid request id")
        key = req["id"]
        if key in self.seen:
            old = self.seen[key]
            if canonical(req) != canonical(old["request"]):
                raise ValueError("request id already used for a different payload")
            return clone(old["receipt"])
        if self.status != "open":
            raise ValueError("trial already sealed")
        op = req.get("op")
        fields = {"act": {"action"}, "stage": {"name"}, "submit": {"answer"},
                  "finish": set(), "call": set()}
        if not isinstance(op, str) or op not in fields or req.keys() != fields[op] | {"id", "op"}:
            raise ValueError("invalid request")
        if op == "call" and self.identity["mode"] != "agent":
            raise ValueError("unexpected model call")
        if op == "stage" and (not isinstance(req["name"], str) or not 1 <= len(req["name"]) <= 128):
            raise ValueError("invalid stage name")
        if op == "submit" and not isinstance(req["answer"], dict):
            raise ValueError("submission must be an object")
        if self.identity["mode"] == "agent" and op != "finish":
            charged = bool(self.journal) and self.journal[-1]["request"]["op"] == "call"
            if charged == (op == "call"):
                raise ValueError("expected one host call per decision")
        result = {"ok": True}
        if op == "act":
            if not isinstance(req["action"], dict):
                raise ValueError("action must be an object")
            if (self.elapsed() if replay_ms is None else replay_ms) < self.limits["wall_s"] * 1000:
                result = self._action(req["action"])
        at = self.elapsed() if replay_ms is None else replay_ms
        if not natural(at) or at < self.at:
            raise ValueError("invalid request time")
        if at >= self.limits["wall_s"] * 1000:
            self.status = "timeout"
            result = {"ok": False, "error": "budget", "resource": "wall_s"}
        elif op == "call":
            if "model_calls" in self.limits and self.used["model_calls"] >= self.limits["model_calls"]:
                self.status = "call_limit"
                result = {"ok": False, "error": "budget", "resource": "model_calls"}
            else:
                # Only a successful launch commits a live call. Replay never starts a process.
                if replay_ms is None:
                    if start_adapter is None:
                        raise ValueError("missing adapter launcher")
                    start_adapter()
                if "model_calls" in self.limits:
                    self.used["model_calls"] += 1
        elif op == "act" and result["ok"]:
            self.state = result.pop("_next")
            self.events.append(result["event"])
            for k, n in result["event"]["cost"].items():
                if k == "time_s":
                    self._seconds += Fraction(str(n))
                    self.used[k] = (int(self._seconds) if self._seconds.denominator == 1
                                    else float(self._seconds))
                else:
                    self.used[k] += n
        elif op == "stage":
            self.stage = req["name"]
        elif op == "submit":
            self.answer = req["answer"]
            self.status = "submitted"
        elif op == "finish":
            self.status = "no_submission"
        self.at = at
        receipt = {**result, "id": key, "status": self.status}
        row = {"at_ms": at, "request": req, "receipt": receipt}
        self.seen[key] = row
        self.journal.append(row)
        return clone(receipt)

    def grade(self):
        if self.status == "open":
            raise ValueError("trial is still open")
        result = {"passed": False, "score": 0, "details": {"reason": self.status}}
        if self.status == "submitted":
            result = clone(self.task.code.grade(clone(self.state), clone(self.events), clone(self.answer)))
        if (not isinstance(result, dict) or result.keys() != {"passed", "score", "details"}
                or type(result["passed"]) is not bool or type(result["score"]) not in (int, float)
                or not 0 <= result["score"] <= 1 or not isinstance(result["details"], dict)):
            raise ValueError("invalid grade from task.py")
        return {"task": self.task.info, "trial_id": self.identity["trial_id"], **self.profile_info(),
                "mode": self.identity["mode"], "model": self.identity["model"],
                "status": self.status, "strict_pass": result["passed"], "score": result["score"],
                "details": result["details"], "resources": self.budget(), "elapsed_ms": self.at,
                "adapter_calls": sum(row["request"]["op"] == "call" and row["receipt"]["ok"]
                                     for row in self.journal),
                "events": len(self.events), "requests": len(self.journal)}

    def record(self):
        data = {"identity": self.identity, "files": self.task.files, "journal": self.journal,
                "state_sha256": digest(self.state),
                "report": None if self.status == "open" else self.grade()}
        return {**data, "sha256": digest(data)}

    @classmethod
    def replay(cls, record, trust=None, expected=None):
        if not isinstance(record, dict) or record.keys() != {
                "identity", "files", "journal", "state_sha256", "report", "sha256"}:
            raise ValueError("invalid trial record")
        if (expected is not None and expected != record["sha256"]) or record["sha256"] != digest(
                {k: v for k, v in record.items() if k != "sha256"}):
            raise ValueError("trial digest mismatch")
        identity = record["identity"]
        if not isinstance(identity, dict) or identity.get("runtime") != runtime_id():
            raise ValueError("runtime mismatch, use the original installation")
        task = Task.load(record["files"], trust)
        keys = ("seed", "lang", "mode", "model", "overrides", "started_ms", "trial_id")
        if not all(k in identity for k in keys) or not isinstance(record["journal"], list):
            raise ValueError("invalid trial identity or journal")
        if "profile" in identity and (not isinstance(identity["profile"], dict)
                                      or digest(identity["profile"]) != identity.get("profile_sha256")):
            raise ValueError("reader profile digest mismatch")
        run = cls(task, profile=identity.get("profile"), **{k: identity[k] for k in keys})
        if canonical(run.identity) != canonical(identity):
            raise ValueError("task or protocol version mismatch")
        for row in record["journal"]:
            if not isinstance(row, dict) or not natural(row.get("at_ms")) or "request" not in row:
                raise ValueError("invalid journal row")
            run.request(row["request"], replay_ms=row["at_ms"])
        if canonical(run.record()) != canonical(record):
            raise ValueError("replayed trial differs from recorded trial")
        return run
