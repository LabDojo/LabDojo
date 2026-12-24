"""Local rollouts, verified exports and direct verl training."""

import argparse
import json
from pathlib import Path
import sys

from .sampler import SUPPORTED_TASKS
from .traces import read_json, verify_batch


def _parser():
    p = argparse.ArgumentParser(prog="labdojo train", description=__doc__)
    cmds = p.add_subparsers(dest="command", required=True)
    collect = cmds.add_parser("collect", help="sample verified groups with a trusted baseline")
    collect.add_argument("--task", choices=SUPPORTED_TASKS, default="dispatch")
    collect.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2, 3])
    collect.add_argument("--split", choices=("dev", "public"), default="dev")
    collect.add_argument("--group-size", type=int, default=4)
    collect.add_argument("--sampling-seed", type=int, default=0)
    collect.add_argument("--lang", choices=("en", "zh"), default="en")
    collect.add_argument("--max-turns", type=int, default=32)
    collect.add_argument("--time-s", type=int, help="simulation budget in seconds")
    collect.add_argument("--profile", type=Path, help="a verified local reader profile")
    collect.add_argument("--policy", choices=("reference", "random", "fixed"), default="reference")
    collect.add_argument("--workers", type=int, default=2)
    collect.add_argument("--timeout-s", type=float, default=30.0)
    collect.add_argument("--retries", type=int, default=0)
    collect.add_argument("--out", type=Path, required=True)

    verify = cmds.add_parser("verify", help="replay a training export and check its public samples")
    verify.add_argument("directory", type=Path)
    verify.add_argument("--expected", help="manifest SHA-256 from collect")

    fit = cmds.add_parser("fit", help="train the small dispatch policy with verl GRPO")
    fit.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    fit.add_argument("--steps", type=int, default=16)
    fit.add_argument("--batch-size", type=int, default=8, help="global number of scenarios per step")
    fit.add_argument("--group-size", type=int, default=4)
    fit.add_argument("--learning-rate", type=float, default=0.03)
    prepare = cmds.add_parser("prepare-verl", help="prepare parquet files and an AgentLoop config")
    for parser in (fit, prepare):
        parser.add_argument("--train-size", type=int, default=128)
        parser.add_argument("--validation-size", type=int, default=64)
        parser.add_argument("--seed", type=int, default=17)
        parser.add_argument("--out", type=Path, required=True)
    launch = cmds.add_parser("verl", help="build or launch a distributed verl PPO/GRPO command")
    launch.add_argument("directory", type=Path)
    launch.add_argument("--model", type=Path, required=True, help="local Hugging Face chat-model directory")
    launch.add_argument("--gpus", type=int, default=1, help="GPUs per node")
    launch.add_argument("--nodes", type=int, default=1)
    launch.add_argument("--run", action="store_true", help="execute the printed command on configured GPU hosts")
    return p


def _run(args):
    if args.command == "verify":
        return verify_batch(args.directory, args.expected)
    if args.command == "collect":
        from .batch import BatchSpec, collect

        spec = BatchSpec(task=args.task, seeds=args.seeds, group_size=args.group_size,
                         sampling_seed=args.sampling_seed, policy=args.policy, lang=args.lang,
                         max_turns=args.max_turns, split=args.split,
                         profile=read_json(args.profile) if args.profile else None,
                         limits={"time_s": args.time_s} if args.time_s is not None else None)
        return collect(spec, args.out, workers=args.workers, timeout_s=args.timeout_s, retries=args.retries)
    if args.command == "fit":
        from .demo import FitConfig, fit

        options = {k: v for k, v in vars(args).items() if k not in ("out", "command")}
        results = fit(FitConfig(**options), args.out)
        if results is not None:
            return {k: v for k, v in results.items() if k != "history"}
        return None
    from .adapters.recipe import prepare, launch

    if args.command == "prepare-verl":
        return prepare(args.out, args.train_size, args.validation_size, args.seed)
    return launch(args.directory, args.model, args.gpus, args.nodes, execute=args.run)


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        result = _run(args)
    except (ValueError, TypeError, OSError, KeyError, RuntimeError, ImportError) as exc:
        print(f"labdojo train {args.command}: {exc}", file=sys.stderr)
        return 2
    if result is not None:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))
        if result.get("excluded", 0):
            return 1
    return 0
