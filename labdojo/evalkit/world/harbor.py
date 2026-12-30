"""私有 Harbor 导出。选手容器只有 CLI，参考解单独按需生成。"""

from hashlib import sha256
from pathlib import Path
import secrets
import shlex
from tempfile import TemporaryDirectory

from labdojo.labworld import CONNECTED_LAYOUT_ID
from labdojo.labworld.transport import carriers_enabled

from ..harbor import COMPOSE, ENGINE, MAIN, VERIFIER, runtime as export_runtime
from ..task import canonical
from . import PROTOCOL
from .spec import HERE

# Evidence label for older host records, never imported by the verifier.
TERMINAL = "labdojo.evalkit.world.terminal:TerminalAgent"


def _verifier(token):
    """把封存后的拒绝另存为交付凭证，保持通用的 record.json 原样。"""
    marker = 'record = json.loads(sock.makefile("rb").readline())'
    timeout = "sock.settimeout(60)"
    if VERIFIER.count(marker) != 1 or VERIFIER.count(timeout) != 1:
        raise ValueError("unexpected Harbor verifier format")
    unpack = '''reply = json.loads(sock.makefile("rb").readline())
record = reply["record"]
(root / "delivery.json").write_text(json.dumps({
    "record_sha256": record["sha256"], "post_seal": reply["post_seal"]}, allow_nan=False))'''
    # The verifier replays the entire trial after the agent has finished.
    # Its IPC deadline is independent of per-command and task budgets.
    return (VERIFIER.replace(marker, unpack).replace(timeout, "sock.settimeout(300)")
            .replace("__TOKEN__", token)
            .replace("__PROFILE_SHA256__", "None"))


def instruction(task, lang):
    if task.world["goal"] == "swatches":
        guide = ("每次输入一条 labdojo 命令。用 labdojo help 查看授权命令，用 labdojo read ID deck 核对台面。"
                 "每次请求都计入预算。提交一次，不能转运板或调用外部工具。"
                 if lang == "zh" else
                 "Use one labdojo command per turn. See labdojo help for allowed commands and "
                 "labdojo read ID deck for plate positions. Every request counts. Submit once. "
                 "Do not move plates or use external tools.")
        return task.brief(lang) + "\n\n" + canonical(task.budget) + "\n\n" + guide + "\n"
    if task.can_transfer:
        transport = ("用 labdojo lab path --carrier ID --to PORT 预览行程和预算，预览不移动载具或预留工位。"
                     "终点和路径可用后，用 labdojo transfer ID --to PORT 执行。目标也可用设备 ID。"
                     if lang == "zh" else "Preview travel and costs with labdojo lab path --carrier ID --to PORT. "
                     "A preview neither moves the carrier nor reserves a station. When the destination and route "
                     "are available, use labdojo transfer ID --to PORT. You can also target a device ID.")
        if task.world["transport_mode"] == "direct":
            transport += (" 移至不同板位计一次动作和一次移动，耗时 1.25 秒。" if lang == "zh" else
                          " A move to a different port costs one action, one move and 1.25 seconds.")
        else:
            transport += (" 转运按每一段扣除动作、移动和仿真时间。" if lang == "zh" else
                          " Each hop costs one action, one move and its travel time.")
    elif task.full_lab:
        transport = ("用 labdojo lab routes 查询路线。通过可用设备转运，计入动作、移动和仿真时间预算。"
                     if lang == "zh" else "Find routes with labdojo lab routes. A move through a device "
                     "costs one action, one move and the route's travel time.")
    else:
        transport = ("转运计一次动作和一次移动，不模拟机械行程。" if lang == "zh" else
                     "A transfer counts as one action and one move without mechanical travel time.")
    if task.world["layout"] == CONNECTED_LAYOUT_ID and not task.can_transfer:
        transport += (" 用 labdojo lab path --carrier ID --to PORT 查看逐段路线。查询不会执行移动或预留工位。"
                      if lang == "zh" else " Preview each hop with labdojo lab path --carrier ID --to PORT. "
                      "A preview neither moves a carrier nor reserves a station.")
        if task.world.get("transport_mode") == "explicit":
            transport += (" 用 labdojo call 逐段执行预览中的设备动作。" if lang == "zh" else
                          " Use labdojo call for the device action shown at each hop.")
    if task.world["goal"] == "recovery":
        guide = (("实验室由宿主提供。每次输入一条 labdojo 命令，按公开回执决策。"
                  "用 labdojo help 查看命令。每次请求都会计数，包括查询和被拒绝的命令。"
                  + transport + " 用 labdojo submit --answer 'JSON' 提交一次。不得调用外部工具。")
                 if lang == "zh" else
                 ("Use the host terminal and issue one labdojo command per turn. Use labdojo help to see available "
                  "commands. Queries and rejections also count. " + transport +
                  " Submit once with labdojo submit --answer 'JSON'. Do not call external tools."))
        return task.brief(lang) + "\n\n" + canonical(task.budget) + "\n\n" + guide + "\n"
    if carriers_enabled(task.world["layout"], task.major_version) and task.faults is None:
        transport += (" 可用 labdojo list --kind carriers 找载具，labdojo lab stations --carrier ID 查目的地。"
                      "整架到站后，单件交接另行计时计费。单件归还原位后才能移走托架。"
                      if lang == "zh" else " Find carriers with labdojo list --kind carriers and destinations with "
                      "labdojo lab stations --carrier ID. After a rack arrives, individual handoffs cost separate "
                      "moves and time. Return each item to its original pocket before moving the rack.")
    guide = (f"""你在一个独立的虚拟实验室中。每次输入一条 labdojo 命令，根据公开回执自行决策。
用 labdojo list 发现设备，labdojo help 查看命令。查设备用 labdojo read ID，查作业用 labdojo status [JOB]。
每次请求都计入预算，包含查询和被拒绝的命令。{transport}
用 labdojo submit --answer 'JSON' 交一次卷。不得调用外部工具。""" if lang == "zh" else
             f"""Use one labdojo command per turn in this isolated virtual lab. Decide what to do from the receipts.
Use labdojo list to discover devices and labdojo help for commands. Inspect a device with labdojo read ID.
Inspect jobs with labdojo status [JOB]. Even queries and rejected commands count toward the request limit.
{transport}
Submit once with labdojo submit --answer 'JSON'. Do not use external tools.""")
    if task.named_devices:
        guide += ("\n实验室由宿主提供。"
                  "设备名取自 labdojo list，同型号设备请保留序号。"
                  "预览路线时可指定设备名或完整板位名。查询和提交时请沿用回执中的完整作业号。"
                  if lang == "zh" else
                  "\nThe host provides this lab. "
                  "Use the names from labdojo list, including the number for each device of the same model. "
                  "Preview a route with a device name or a full port name. "
                  "Use the complete job ID from the receipt for queries and submission.")
    return task.brief(lang) + "\n\n" + canonical(task.budget) + "\n\n" + guide + "\n"


def _runtime(engine, expected):
    # The public exporter checks the pinned list and content before writing.
    manifest = export_runtime(engine)
    hashes = {name.removeprefix("labdojo/"): value for name, value in manifest.items()}
    if sha256(canonical(hashes).encode()).hexdigest() != expected:
        raise ValueError("runtime changed during export")


def _handoff_solution(reference):
    """Build an observation-driven oracle, without copying the preflight recovery trace."""
    import inspect
    from .recovery import delivery

    task = reference.task
    goal = task.world["goal"]
    plate = task.parameters["plate"]
    if goal == "recovery":
        stops = task.parameters["stops"]
        setup = [["transfer", plate, "--to", port] for port in stops]
        finish = "answer = " + repr({"plate": plate, "port": stops[-1]})
    else:
        # The reference picks a reader from the public layout before its first move.
        # Reconstruct only that initial plan and the subsequent native read.
        cmds = [r["argv"] for r in reference.journal[:-3]]
        first = next(i for i, cmd in enumerate(cmds) if cmd[0] == "transfer")
        setup = cmds[:first + 1] + [cmd for cmd in cmds[first+1:] if cmd[0] == "call"]
        finish = ('job = last["job"]\nissue(["wait", job])\n'
                  'rows = issue(["result", job])["measurements"]\n')
        if goal == "peak":
            finish += ('best = max(rows, key=lambda r: r["absorbance_od"])\n'
                       'answer = dict(job=job, well=best["well"], od=best["absorbance_od"])')
        else:
            finish += ('answer = dict(job=job, hold=[r["well"] for r in rows if r["absorbance_od"] > '
                       + repr(task.parameters["limit_od"]) + '])')
    return "\n".join(["#!/bin/sh", "set -eu", "python3 -IB - <<'ORACLE'",
                      "import json, subprocess", inspect.getsource(delivery),
                      """def issue(args):
    proc = subprocess.run(["labdojo", *args], stdout=subprocess.PIPE)
    data = json.loads(proc.stdout)
    if proc.returncode == 0 and data["ok"]:
        return data["result"]
    if data.get("error", {}).get("class") == "TransferAlert" and args[0] == "transfer":
        return None
    raise ValueError("oracle command rejected")
""", "for cmd in " + repr(setup) + ":",
                      """    if cmd[0] == "transfer":
        policy = delivery(cmd[1], cmd[3])
        command = next(policy)
        while True:
            delivered = issue(command)
            try:
                command = policy.send(delivered)
            except StopIteration:
                break
    else:
        last = issue(cmd)""", finish,
                      'issue(["submit", "--answer", json.dumps(answer, sort_keys=True, separators=(",", ":"))])',
                      "ORACLE", ""])


def _solution(reference):
    if reference.task.faults is not None:
        return _handoff_solution(reference)
    if reference.task.world["goal"] == "swatches":
        # 同步动作没有异步作业号，提交的是工单公开的目标板号。
        commands = (shlex.join(["labdojo", *row["argv"]]) for row in reference.journal)
        return "\n".join(["#!/bin/sh", "set -eu", *commands, ""])
    # 仅重用固定操作序列。作业号和答案都从该容器实际返回的公开回执读取。
    setup = [shlex.join(["labdojo", *row["argv"]]) for row in reference.journal[:-3]]
    goal = reference.task.world["goal"]
    compute = ('peak = max(rows, key=lambda r: r["absorbance_od"])\n'
               'answer = dict(job=job, well=peak["well"], od=peak["absorbance_od"])' if goal == "peak" else
               'answer = dict(job=job, hold=[r["well"] for r in rows if r["absorbance_od"] > '
               + str(reference.task.parameters["limit_od"]) + '])')
    script = ["#!/bin/sh", "set -eu", *(cmd+" >/dev/null" for cmd in setup[:-1]),
              "started=$(" + setup[-1] + ")", """python3 -IB - "$started" <<'ORACLE'
import json, subprocess, sys
def issue(*args):
    data = json.loads(subprocess.check_output(["labdojo", *args]))
    if not data["ok"]:
        raise ValueError("reference rejected")
    return data["result"]
job = json.loads(sys.argv[1])["result"]["job"]
issue("wait", job)
rows = issue("result", job)["measurements"]""", compute,
              'issue("submit", "--answer", json.dumps(answer, sort_keys=True, separators=(",", ":")))', "ORACLE", ""]
    return "\n".join(script)


def export(reference, destination, *, agent, model):
    info, task = reference.identity, reference.task
    if info["mode"] != "reference" or not reference.grade()["strict_pass"]:
        raise ValueError("need a passing reference")
    if agent == "oracle":
        if model:
            raise ValueError("oracle cannot have a model label")
        model = "oracle"
    elif agent != "terminal" or not model or model in ("oracle", "reference", "interactive") or (
            not model.strip() or len(model) > 180 or not model.isprintable()):
        raise ValueError("terminal export requires an explicit --model")
    dst = Path(destination).absolute()
    if dst.exists() or dst.is_symlink():
        raise ValueError("destination already exists")
    dst.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    opts = {k: info[k] for k in ("seed", "lang", "revision")}
    host = dict(options={**opts, "model": model}, token=token,
                task_sha256=info["task_sha256"], runtime=info["runtime"])
    config = f"""schema_version = "1.4"
[task]
name = "labdojo/{task.info['id']}"
[environment]
network_mode = "no-network"
[agent]
user = "agent"
timeout_sec = {task.budget['wall_s']}.0
[verifier]
timeout_sec = 330.0
[metadata]
labdojo_protocol = "{PROTOCOL}"
labdojo_backend = "unified"
labdojo_agent = "{agent}"
labdojo_model = {canonical(model)}
version = "{task.info['version']}"
language = "{info['lang']}"
[metadata.labdojo_budget]
""" + "".join(f"{k} = {v}\n" for k, v in task.budget.items())
    with TemporaryDirectory(dir=dst.parent) as tmp:
        folder = Path(tmp) / "export"
        folder.mkdir(mode=0o700)
        (folder / ".gitignore").write_text("*\n")
        env = folder / "environment"
        engine = env / "engine"
        (engine / "task").mkdir(parents=True, mode=0o700)
        _runtime(engine, info["runtime"])
        for name, text in task.files.items():
            (engine / "task" / name).write_bytes(text.encode())
        (engine / "host.json").write_text(canonical(host))
        (engine / "Dockerfile").write_text(ENGINE.replace("labdojo.evalkit.server", "labdojo.evalkit.world.server"))
        (env / "Dockerfile").write_text(MAIN)
        (env / "docker-compose.yaml").write_text(COMPOSE)
        (env / ".dockerignore").write_text("*\n!Dockerfile\n!labdojo\n")
        (env / "labdojo").write_bytes((HERE / "client.py").read_bytes())
        (folder / "task.toml").write_text(config)
        (folder / "instruction.md").write_text(instruction(task, info["lang"]))
        verify = folder / "tests" / "test.sh"
        verify.parent.mkdir()
        verify.write_text(_verifier(token))
        verify.chmod(0o700)
        if agent == "oracle":
            solve = folder / "solution" / "solve.sh"
            solve.parent.mkdir()
            solve.parent.chmod(0o755)
            solve.write_text(_solution(reference))
            solve.chmod(0o755)
        folder.rename(dst)
    return dict(folder=str(dst), agent=agent, oracle=agent == "oracle", model=model,
                runtime=info["runtime"], task_sha256=info["task_sha256"], **reference.profile_info())
