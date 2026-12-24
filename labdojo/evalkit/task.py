"""Validate the author package before executing any explicitly trusted code."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import tomllib
from types import SimpleNamespace

from . import PROTOCOL

ROOT = Path(__file__).resolve().parent
EXAMPLES = ("colorimeter", "queue", "balance", "reader")
KINDS = ("state", "claim", "diagnosis", "prediction", "method")
FILES = ("task.toml", "instruction.md", "instruction.zh.md", "task.py")
REQUIRED = {"actions", "wall_s", "time_s"}
RESERVED = {"actions", "wall_s", "model_calls"}
MAX_BYTES = 1 << 20


def canonical(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def parse(text):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate JSON key")
        return result
    value = json.loads(text, object_pairs_hook=unique)
    canonical(value).encode()  # reject non-finite numbers and invalid Unicode
    return value


def clone(value):
    """Require the same JSON types at runtime and after persistence."""
    def check(obj):
        if type(obj) is dict and all(type(k) is str for k in obj):
            for child in obj.values():
                check(child)
        elif type(obj) is list:
            for child in obj:
                check(child)
        elif type(obj) not in (str, int, float, bool, type(None)):
            raise ValueError("task values must be JSON data with string keys")
    check(value)
    return parse(canonical(value))


def read_files(folder):
    """Never scan or copy adjacent files from an author's checkout."""
    folder = Path(folder)
    result = {}
    for name in FILES:
        path = folder / name
        if name == "instruction.zh.md" and not path.exists():
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError(f"expected regular file {name} (at most 1 MiB)")
        result[name] = path.read_bytes().decode("utf-8")
    return result


def init(folder, example):
    if example not in EXAMPLES:
        raise ValueError("unknown example")
    files = read_files(ROOT / "examples" / example)
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, text in files.items():
        (folder / name).write_bytes(text.encode())
    return {"example": example, "folder": str(folder), "task_sha256": digest(files)}


def limits(budget):
    if not isinstance(budget, dict) or not REQUIRED <= budget.keys():
        raise ValueError("budget requires actions, time_s and wall_s")
    for key, number in budget.items():
        minimum = 1 if key in REQUIRED else 0
        if (not re.fullmatch("[a-z][a-z0-9_]{0,47}", key) or type(number) is not int
                or not minimum <= number <= 2**53 - 1):
            raise ValueError(f"invalid resource or integer budget for {key}")
    return dict(budget)


@dataclass(frozen=True)
class Task:
    files: dict
    info: dict
    budget: dict
    parameters: dict
    code: SimpleNamespace

    @classmethod
    def load(cls, files, trust=None):
        if (not isinstance(files, dict) or not (set(FILES) - {"instruction.zh.md"}) <= files.keys()
                or not files.keys() <= set(FILES) or any(
                    type(x) is not str or not x.strip() or len(x.encode()) > MAX_BYTES for x in files.values())):
            raise ValueError("invalid author package")
        cfg = tomllib.loads(files["task.toml"])
        meta = cfg.get("task")
        if (not cfg.keys() <= {"task", "budget", "parameters"} or not isinstance(meta, dict)
                or meta.keys() != {"id", "version", "submission"}
                or not all(isinstance(x, str) for x in meta.values())
                or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", meta["id"])
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", meta["version"])
                or meta["submission"] not in KINDS):
            raise ValueError("invalid task metadata")
        budget = limits(cfg.get("budget"))
        parameters = clone(cfg.get("parameters", {}))
        if not isinstance(parameters, dict):
            raise ValueError("parameters must be a table")
        # An archive can supply text, never the authority to execute new Python.
        if trust is not None:
            trusted = read_files(trust)
            if trusted != files:
                raise ValueError("trusted task differs from the frozen files")
            source = trusted["task.py"]
        else:
            source = next((x for name in EXAMPLES
                           if (x := (ROOT / "examples" / name / "task.py").read_bytes().decode())
                           == files["task.py"]), None)
            if source is None:
                raise ValueError("review the author code and supply --trust-task DIR for this exact task")
        namespace = {"__name__": "labdojo_author_task"}
        exec(compile(source, "task.py", "exec", dont_inherit=True), namespace)
        if not all(callable(namespace.get(k)) for k in ("start", "step", "grade")):
            raise ValueError("task.py must implement start, step and grade")
        for name in ("reference", "start_with_profile"):
            if name in namespace and not callable(namespace[name]):
                raise ValueError(f"{name} must be callable when provided")
        return cls(files, meta, budget, parameters, SimpleNamespace(**namespace))

    def brief(self, language):
        name = "instruction.zh.md" if language == "zh" else "instruction.md"
        return self.files.get(name, self.files["instruction.md"])

    def description(self, language):
        return {"protocol": PROTOCOL, "task": self.info, "instructions": self.brief(language),
                "parameters": self.parameters, "budget": self.budget, "task_sha256": digest(self.files)}
