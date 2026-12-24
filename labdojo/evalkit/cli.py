"""Public Evaluation Protocol v0.1 runner. Author Python is trusted host code."""

import argparse
from pathlib import Path
from secrets import token_hex
import shlex
import sys

from . import client, driver, storage
from .engine import Trial
from .task import EXAMPLES, MAX_BYTES, ROOT, Task, canonical, digest, init, parse, read_files


def parser():
    cli = argparse.ArgumentParser(prog="labdojo eval", description=__doc__)
    cmds = cli.add_subparsers(dest="op", required=True)
    cmds.add_parser("list", help="list the bundled examples")
    create = cmds.add_parser("init", help="copy an editable example to a new directory")
    create.add_argument("folder", type=Path)
    create.add_argument("--example", choices=EXAMPLES, default="balance")
    client.operations(cmds, local=True)
    for op, help_text in (
        ("check", "validate an author package and construct a fresh state"),
        ("open", "start a persistent interactive trial"),
        ("run", "run a reference, JSONL script or trusted one-turn adapter"),
        ("export-harbor", "export a Harbor task with a separate simulator and verifier"),
        ("verify", "replay the sealed trial and rescore from the initial state"),
        ("metrics", "summarize comparable verified trials, one per seed"),
    ):
        p = cmds.add_parser(op, help=help_text)
        p.add_argument("--trust-task", type=Path, metavar="DIR",
                       help="allow execution of this reviewed local package, including its task.py")
        if op == "metrics":
            p.add_argument("folders", type=Path, nargs="+")
            continue
        p.add_argument("folder", type=Path, help="trial directory" if op == "verify" else "task directory")
        if op == "verify":
            options = p.add_mutually_exclusive_group()
            options.add_argument("--finish", action="store_true", help="seal an unfinished trial as failed")
            options.add_argument("--expected", help="require a previously saved trial SHA-256")
            continue
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--lang", choices=("en", "zh"), default="en")
        p.add_argument("--profile", type=Path, metavar="FILE",
                       help="apply a Calibrate reader profile to a compatible task and freeze it for replay")
        if op != "check":
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--limit", action="append", default=[], metavar="RESOURCE=INTEGER")
        if op in ("run", "export-harbor"):
            p.add_argument("--model", help="model and version label, required with --agent-command")
        if op == "run":
            options = p.add_mutually_exclusive_group()
            options.add_argument("--actions", type=Path, help="one JSON decision per line")
            options.add_argument("--agent-command", help="trusted command reading one public view on stdin")
    return cli


def overrides(items):
    result = {}
    for item in items:
        name, sep, val = item.partition("=")
        if not sep or name in result or not val.isascii() or not val.isdigit():
            raise ValueError("expected a unique --limit RESOURCE=INTEGER")
        result[name] = int(val)
    return result


def read_profile(path):
    if path is None:
        return None
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("expected a reader profile file (at most 1 MiB)")
    data = parse(path.read_text(encoding="utf-8"))
    if type(data) is not dict:
        raise ValueError("expected a reader profile object")
    return data


def execute(args):
    op = args.op
    if op == "list":
        return {"examples": [Task.load(read_files(ROOT / "examples" / x)).info for x in EXAMPLES]}
    if op == "init":
        return init(args.folder, args.example)
    trust = args.trust_task
    if op in client.READS:
        trial = storage.load(args.run, trust)
        return trial.budget() if op == "budget" else trial.view()
    if op in client.WRITES:
        msg = client.message(args)
        with storage.locked(args.run, trust) as trial:
            if trial.identity["mode"] != "interactive":
                raise ValueError("use open for interactive actions")
            return trial.request(msg)
    if op == "metrics":
        return driver.metrics([storage.load(folder, trust) for folder in args.folders])
    if op == "verify":
        if args.finish:
            with storage.locked(args.folder, trust) as trial:
                if trial.status == "open":
                    trial.request({"op": "finish", "id": "finish." + token_hex(16)})
        return driver.summary(storage.load(args.folder, trust, args.expected))
    profile = read_profile(args.profile)
    task = Task.load(read_files(args.folder), trust)
    if op == "check":
        trial = Trial(task, lang=args.lang, seed=args.seed, profile=profile,
                      mode="agent" if "model_calls" in task.budget else "interactive")
        return {**trial.view(), **trial.profile_info(),
                "reference": callable(getattr(task.code, "reference", None))}
    mode = {"open": "interactive", "export-harbor": "harbor"}.get(op, "reference")
    model = getattr(args, "model", None)
    actions = None
    if op == "run":
        if args.agent_command is not None:
            if not shlex.split(args.agent_command) or not model:
                raise ValueError("supply a command and --model with a version label")
            mode = "agent"
        elif args.actions:
            mode = "script"
            rows = [parse(s) for s in args.actions.read_text(encoding="utf-8").splitlines() if s.strip()]
            for index, row in enumerate(rows):
                msg = driver.request(row, "check")
                if msg["op"] == "submit" and index + 1 != len(rows):
                    raise ValueError("unexpected input after submission")
            actions = iter(rows)
            model = model if model is not None else "script." + digest(rows)
        elif model is not None:
            raise ValueError("a reference policy cannot be relabeled as a model")
        elif not hasattr(task.code, "reference"):
            raise ValueError("provide --actions or --agent-command for tasks without reference(view)")
    trial = Trial(task, seed=args.seed, lang=args.lang, mode=mode, overrides=overrides(args.limit),
                  model=model, profile=profile)
    if op == "export-harbor":
        from .harbor import export
        return export(trial, args.out)
    if op == "open":
        storage.create(args.out, trial)
        return trial.view()
    with storage.locked(args.out, trust, create_trial=trial):
        driver.play(trial, args.out, actions=actions, command=args.agent_command)
    return driver.summary(storage.load(args.out, trust))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    args = parser().parse_args(argv[1:] if argv[:1] == ["custom"] else argv)
    try:
        result = execute(args)
        print(canonical(result))
        return 0 if result.get("ok", True) else 2
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError, SyntaxError, ImportError) as exc:
        print(canonical({"ok": False, "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
