"""Build and audit local empty-carrier demonstrations for LabDojo Train."""

import argparse
from pathlib import Path
import sys

from labdojo.evalkit.task import canonical

from .demonstrations import DataPlan, assess, generate, verify_data
from .scenarios import SCRIPTED_TEACHERS


def _parser():
    parser = argparse.ArgumentParser(prog="labdojo data", description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    create = actions.add_parser("generate", help="run teachers on the synthetic dispatch training split")
    create.add_argument("--train-size", type=int, default=32)
    create.add_argument("--validation-size", type=int, default=8)
    create.add_argument("--seed", type=int, default=17)
    create.add_argument("--attempts", type=int, default=1, help="independent episodes per external teacher scenario")
    evaluate = actions.add_parser("assess", help="evaluate on the separate high-delay development split")
    for p in (create, evaluate):
        teacher = p.add_mutually_exclusive_group()
        teacher.add_argument("--strategy", action="append", choices=SCRIPTED_TEACHERS,
                             dest="strategies", help="repeat to select baselines, default is all four")
        teacher.add_argument("--teacher-command", help="trusted local JSON adapter, one process per decision")
        teacher.add_argument("--model", type=Path, help="local Hugging Face chat model with safetensors")
        p.add_argument("--teacher-id", help="label for the command or model, never a path or credential")
        p.add_argument("--timeout-s", type=float, default=30, help="timeout per command call")
        p.add_argument("--max-calls", type=int, help="cap on external decisions across this run")
        p.add_argument("--device", choices=("cpu", "cuda"), default="cpu", help="local model inference device")

    verify = actions.add_parser("verify", help="replay an archive without running any teacher")
    prepare = actions.add_parser("prepare-sft", help="write the audited messages to train.parquet")
    rl = actions.add_parser("prepare-rl", help="recreate the same split for verl GRPO")
    rl.add_argument("source", type=Path, nargs="?", help="use the exact split from a training archive")
    rl.add_argument("--expected", help="independently saved manifest SHA-256")
    rl.add_argument("--train-size", type=int)
    rl.add_argument("--validation-size", type=int)
    rl.add_argument("--seed", type=int)
    rl.add_argument("--gpus", type=int, default=1, help="GPUs per node")
    rl.add_argument("--nodes", type=int, default=1)
    verify.add_argument("--sft-data", type=Path, help="also verify an exported SFT directory")
    for p in (verify, prepare, evaluate):
        p.add_argument("source", type=Path, help="original archive with host records")
        p.add_argument("--expected", help="independently saved manifest SHA-256")
    for p in (create, prepare, rl, evaluate):
        p.add_argument("--out", type=Path, required=True, help="new output directory")
    return parser


def _policy(args):
    if args.model is None and args.teacher_command is None:
        if args.teacher_id is not None or args.max_calls is not None:
            raise ValueError("teacher ID and call limit require a model or command")
        return {"strategies": args.strategies}
    if args.max_calls is not None and args.max_calls < 1:
        raise ValueError("expected a positive teacher call limit")
    if args.model is not None:
        from .adapters.local_chat import local_chat

        policy = local_chat(args.model, device=args.device)
        label = "local-model"
    else:
        from .teacher import command_teacher

        policy = command_teacher(args.teacher_command, timeout_s=args.timeout_s)
        label = "local-command"
    calls = 0

    def limited(messages):
        nonlocal calls
        if args.max_calls is not None and calls >= args.max_calls:
            raise ValueError("teacher call limit exhausted, archive incomplete")
        calls += 1
        return policy(messages)

    return {"teacher": limited, "teacher_id": label if args.teacher_id is None else args.teacher_id}


def _run(args):
    if args.command == "generate":
        plan = DataPlan(args.train_size, args.validation_size, args.seed)
        return generate(args.out, plan, attempts=args.attempts, **_policy(args))
    if args.command == "verify":
        if args.sft_data is not None:
            from .sft_data import verify_sft

            return verify_sft(args.source, args.sft_data, args.expected)
        return verify_data(args.source, args.expected)
    if args.command == "assess":
        return assess(args.source, args.out, expected=args.expected, **_policy(args))
    from .sft_data import prepare_rl, prepare_sft

    if args.command == "prepare-sft":
        return prepare_sft(args.source, args.out, args.expected)
    if args.command == "prepare-rl":
        custom = {k: vars(args)[k] for k in ("train_size", "validation_size", "seed") if vars(args)[k] is not None}
        return prepare_rl(args.source, args.out, args.expected, plan=DataPlan(**custom) if custom else None,
                          gpus=args.gpus, nodes=args.nodes)


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        result = _run(args)
    except (ValueError, TypeError, OSError, KeyError, RuntimeError, ImportError) as exc:
        print(f"labdojo data {args.command}: {exc}", file=sys.stderr)
        return 2
    print(canonical(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
