"""Command line for the virtual lab."""

import argparse
from importlib import import_module
import sys


COMMANDS = {
    "transfer": "simulator.transfer_station",
    "workcell": "simulator.run_workcell",
    "calibrate": "calibration.reader",
    "panel": "interfaces.serve_panel",
    "eval": "evalkit.cli",
    "train": "train.cli",
    "data": "train.data_cli",
    "check": "tests.__main__",
}


def _run_project(argv, prog, commands):
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Run local experiments, custom evaluations, training, the 3D panel and installation checks.",
    )
    parser.add_argument("command", choices=commands, help="run a command with --help for its options")
    options = parser.parse_args(argv[:1])
    original = sys.argv
    sys.argv = [f"{parser.prog} {options.command}", *argv[1:]]
    try:
        return import_module(f"{__package__}.{commands[options.command]}").main()
    finally:
        sys.argv = original


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] in {"-V", "--version"}:
        from labdojo import __version__
        print(f"LabDojo {__version__} Research Preview")
        return 0
    commands = {**COMMANDS, "serve": "cli.server"}
    if not args or args[0] in {"--help", "-h"}:
        parser = argparse.ArgumentParser(
            prog="labdojo",
            usage="labdojo COMMAND [OPTIONS]",
            description="LabDojo Research Preview. Run a workflow, train a policy or evaluate an agent.",
            epilog=("Use --version for the release. Commands: " + ", ".join(commands) + ". "
                    "Use labdojo eval --help to author and verify tasks. "
                    "Use labdojo data --help to prepare verified demonstrations and training splits. "
                    "Use labdojo train --help to collect trajectories, verify them or fit a policy. "
                    "For a connected workcell, use 'labdojo task' for the task. "
                    "Use 'labdojo describe DEVICE --available' for enabled device commands "
                    "and 'labdojo help describe --available' for help on this query."),
        )
        parser.print_help()
        return 0
    if args[0] in commands:
        return _run_project(args, "labdojo", commands)
    from labdojo.cli.client import main as client_main

    return client_main(args)


if __name__ == "__main__":
    sys.exit(main())
