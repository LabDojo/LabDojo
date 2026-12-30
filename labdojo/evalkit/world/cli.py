"""用统一实验室出题。宿主开发与 Harbor 隔离终端的成绩分开。"""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import sys

from .. import driver, storage
from ..task import canonical, parse
from . import PROTOCOL
from . import faults, recovery, swatches
from .reference import play
from .spec import GOALS, LAYOUTS, TRANSPORT_MODES, Task, init
from .trial import Trial, render


def parser():
    cli = argparse.ArgumentParser(prog="labdojo eval world", description=__doc__, allow_abbrev=False)
    cmds = cli.add_subparsers(dest="op", required=True)
    cmds.add_parser("list", help="列出随内核安装的布局、初态和评分目标")
    create = cmds.add_parser("init", help="生成声明式题包")
    create.add_argument("folder", type=Path)
    create.add_argument("--layout", choices=LAYOUTS, default=LAYOUTS[0])
    create.add_argument("--transport-mode", choices=TRANSPORT_MODES,
                        help="仅 full-v2 可用，建题时固定转运模式，默认 auto")
    create.add_argument("--limit", action="append", default=[], metavar="RESOURCE=INTEGER",
                        help="覆盖所生成题包的资源预算，每个资源只指定一次")
    create.add_argument("--goal", choices=GOALS, default=GOALS[0])
    create.add_argument("--device", help="为 swatches 指定工作站，默认 opentrons_flex")
    create.add_argument("--fault", choices=faults.CHOICES,
                        help="为 full-v2 自动或直达转运指定故障。recovery 默认 mixed，none 为无故障对照")
    create.add_argument("--stop", action="append", dest="stops", metavar="PORT",
                        help="recovery 的完整目标板位。按到达顺序重复指定")
    create.add_argument("--lang", choices=("zh", "en"), help="同时生成两种语言，按此语言预览工单")
    for op, help_text in (("check", "检查设备、参考解、无证据反例和原生复验"),
                          ("open", "创建本地开发会话"), ("run", "运行固定对照，不计入 Agent 成绩"),
                          ("export-harbor", "预检并生成独立 Harbor 题包")):
        p = cmds.add_parser(op, help=help_text)
        p.add_argument("folder", type=Path)
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--lang", choices=("zh", "en"), default="zh")
        if op != "check":
            p.add_argument("--out", type=Path, required=True)
        if op == "export-harbor":
            p.add_argument("--agent", choices=("terminal", "oracle"), default="terminal")
            p.add_argument("--model", help="终端模式须指定实际模型名")
    act = cmds.add_parser("exec", help="向本地会话发送一条原生 CLI 命令")
    act.add_argument("--run", type=Path, required=True)
    act.add_argument("--id")
    act.add_argument("argv", nargs=argparse.REMAINDER, help="-- list 或 -- call ...")
    verify = cmds.add_parser("verify", help="本地记录复验，不认证盲测")
    verify.add_argument("folder", type=Path)
    verify.add_argument("--finish", action="store_true", help="终止未交卷的本地试次并记录失败")
    verify.add_argument("--task", type=Path)
    verify.add_argument("--expected")
    harbor = cmds.add_parser("verify-harbor", help="核验真实 Harbor 试次、命令证据和裁判奖励")
    harbor.add_argument("folder", type=Path, help="Harbor 单个试次目录")
    harbor.add_argument("--task", type=Path, required=True, help="审定的声明式题包目录")
    harbor.add_argument("--agent", choices=("terminal", "oracle"), default="terminal")
    harbor.add_argument("--model")
    harbor.add_argument("--control", type=Path, help="同工单同初态的 Harbor oracle 试次目录")
    harbor.add_argument("--expected")
    metrics = cmds.add_parser("metrics", help="只汇总同类且逐个通过复验的试次")
    metrics.add_argument("folders", nargs="+", type=Path)
    metrics.add_argument("--task", type=Path)
    metrics.add_argument("--agent", choices=("terminal", "oracle"))
    metrics.add_argument("--model")
    for command in (harbor, metrics):
        command.add_argument("--terminal-adapter", nargs=3, metavar=("MODULE:CLASS", "NAME", "VERSION"),
                             help="核对指定的宿主适配器标识，不导入或执行该模块")
    return cli


def preflight(task, seed, lang):
    trial = play(Trial(task, mode="reference", seed=seed, lang=lang))
    verified = Trial.replay(trial.record(), task=task)
    control = Trial(task, mode="reference", seed=seed, lang=lang)
    control.command(["submit", "--answer", canonical(verified.session.answer)], key="no.evidence")
    negative = Trial.replay(control.record(), task=task).grade()
    missing = "missing_transfer" if task.world["goal"] in ("swatches", "recovery") else "missing_measurement"
    if (not verified.grade()["strict_pass"] or negative["status"] != "submitted"
            or negative["strict_pass"] or negative["reason"] != missing):
        raise ValueError("reference or missing-evidence control failed")
    return verified, dict(task=task.info, protocol=PROTOCOL, seed=seed, **verified.profile_info(),
                          devices=len(verified.session.unified_session.adapters),
                          material_version=verified.world.material_version,
                          clock=type(verified.world.clock).__name__,
                          runtime=verified.identity["runtime"], task_sha256=verified.identity["task_sha256"],
                          reference=verified.grade(), negative=negative["reason"], replay=True)


def load(folder, task=None, expected=None):
    verified = Trial.replay(parse((folder / "record.json").read_bytes()), task=task, expected=expected)
    if verified.identity["mode"] == "harbor":
        raise ValueError("use verify-harbor with the complete trial directory")
    return verified


@contextmanager
def locked(folder, task=None, expected=None):
    with (folder / ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        trial = load(folder, task, expected)
        before = (len(trial.journal), trial.status)
        yield trial
        if before != (len(trial.journal), trial.status):
            storage.save(folder, trial)


def dispatch(args):
    op = args.op
    if op == "list":
        return dict(protocol=PROTOCOL, backend="unified", layouts=LAYOUTS, goals=GOALS,
                    transport_modes=TRANSPORT_MODES, fixtures=["inert-beads-v1", swatches.FIXTURE, recovery.FIXTURE],
                    transfer_faults=faults.CHOICES)
    if op == "init":
        from ..cli import overrides
        result = init(args.folder, layout=args.layout, goal=args.goal, overrides=overrides(args.limit),
                      transport_mode=args.transport_mode, device=args.device, fault=args.fault, stops=args.stops)
        if args.lang:
            result["instructions"] = Task.read(args.folder).brief(args.lang)
        return result
    if op in ("verify", "verify-harbor", "metrics"):
        task = Task.read(args.task) if args.task else None
        if op == "verify":
            if args.finish:
                with locked(args.folder, task, args.expected) as trial:
                    trial.finish()
                    return driver.summary(Trial.replay(trial.record()))
            return driver.summary(load(args.folder, task, args.expected))
        from .audit import paired, verify_harbor
        adapter = args.terminal_adapter
        if adapter is not None and args.agent != "terminal":
            raise ValueError("--terminal-adapter requires --agent terminal")
        if op == "verify-harbor":
            verified = verify_harbor(args.folder, task, args.agent, args.model, args.expected,
                                     terminal_adapter=adapter)
            report = {**driver.summary(verified), "agent": args.agent, "blind": args.agent == "terminal"}
            if args.control:
                report["control"] = paired(verified, verify_harbor(args.control, task, "oracle"))
            return report
        if args.agent:
            if not task:
                raise ValueError("Harbor metrics require --task")
            trials = [verify_harbor(f, task, args.agent, args.model, terminal_adapter=adapter)
                      for f in args.folders]
        else:
            if args.model:
                raise ValueError("--model requires --agent")
            trials = [load(f, task) for f in args.folders]
        report = {**driver.metrics(trials), "agent": args.agent, "blind": args.agent == "terminal"}
        if trials[0].handoffs is not None:
            report["handoffs"] = faults.metrics([t.grade() for t in trials])
        return report
    task = Task.read(args.folder)
    if op == "open":
        trial = Trial(task, seed=args.seed, lang=args.lang)
        storage.create(args.out, trial)
        return trial.view()
    if op == "run":
        trial = play(Trial(task, mode="reference", seed=args.seed, lang=args.lang))
        verified = Trial.replay(trial.record(), task=task)
        storage.create(args.out, verified)
        return driver.summary(verified)
    if op == "export-harbor" and args.agent == "terminal" and not args.model:
        raise ValueError("use --model NAME for terminal trials or --agent oracle for controls")
    trial, checks = preflight(task, args.seed, args.lang)
    if op == "check":
        return checks
    from .harbor import export
    return {**export(trial, args.out, agent=args.agent, model=args.model), "checks": checks}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.op == "exec":
            cmd = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            with locked(args.run) as trial:
                result = render(trial.command(cmd, key=secrets.token_hex(12) if args.id is None else args.id))
            sys.stdout.write(result["stdout"])
            sys.stderr.write(result["stderr"])
            return result["exit_code"]
        print(canonical(dispatch(args)))
        return 0
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        print(canonical({"ok": False, "error": str(exc)}))
        return 2
