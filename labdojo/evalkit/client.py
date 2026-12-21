#!/usr/bin/env python3
"""Commands available to the agent. This file also runs alone in Harbor's main container."""

import argparse
import json
from pathlib import Path
import secrets
import socket
import sys


READS = ("task", "resume", "budget")
WRITES = ("stage", "act", "submit")
SOCKET = "/run/labdojo/kit.sock"


def operations(cmds, *, local=False):
    help_text = {
        "task": "show the task and observations",
        "resume": "restore the public view without resetting the clock or budget",
        "budget": "show shared limits, usage and remaining resources",
        "stage": "mark a new stage in this trial",
        "act": "send one action object",
        "submit": "seal an answer without disclosing the grade",
    }
    for op in (*READS, *WRITES):
        parser = cmds.add_parser(op, help=help_text[op])
        if local:
            parser.add_argument("--run", type=Path, required=True)
            parser.add_argument("--trust-task", type=Path, metavar="DIR")
        if op in WRITES:
            parser.add_argument("--id", help="repeat the same id and payload for a safe retry")
        if op == "stage":
            parser.add_argument("name")
        elif op in ("act", "submit"):
            parser.add_argument("payload", help="JSON object, @file, or - for stdin")


def message(args):
    request = {"op": args.op}
    if args.op in WRITES:
        request["id"] = secrets.token_hex(12) if args.id is None else args.id
    if args.op == "stage":
        request["name"] = args.name
    if args.op in ("act", "submit"):
        text = args.payload
        if text == "-":
            text = sys.stdin.read()
        elif text.startswith("@"):
            text = Path(text[1:]).read_text(encoding="utf-8")
        def unique(items):
            if len(dict(items)) != len(items):
                raise ValueError("duplicate JSON key")
            return dict(items)
        request["action" if args.op == "act" else "answer"] = json.loads(text, object_pairs_hook=unique)
    return request


def main():
    parser = argparse.ArgumentParser(prog="labdojo eval")
    operations(parser.add_subparsers(dest="op", required=True))
    try:
        if sys.argv[1:2] != ["eval"]:
            parser.error("usage: labdojo eval COMMAND")
        payload = message(parser.parse_args(sys.argv[2:]))
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(60)
            sock.connect(SOCKET)
            sock.sendall(json.dumps(payload, allow_nan=False).encode() + b"\n")
            reply = json.loads(sock.makefile("rb").readline())
        print(json.dumps(reply, allow_nan=False, ensure_ascii=False))
        return 0 if reply.get("ok", True) else 2
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
