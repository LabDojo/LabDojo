"""一个 EvalKit 试次拥有一个原生会话。设备账本和世界时钟仅由 Core 写入。"""

import re
from secrets import token_hex
import time

from labdojo.cli.core import Core
from labdojo.labworld import CONNECTED_LAYOUT_ID, FULL_LAYOUT_IDS
from labdojo.labworld.transport import LOCAL_ACTIONS, carriers_enabled, r1_enabled
from labdojo.cli.receipt import format_receipt
from labdojo.cli.replay import replay_jsonl, _strip_for_compare
from labdojo.cli.session import Session
from labdojo.cli.session_build import source_revision
from labdojo.simulator.lab_world import LabWorld
from labdojo.simulator.unified_lab_clock import UnifiedLabClock

from ..task import MAX_BYTES, canonical, clone, digest, parse
from . import PROTOCOL, faults, recovery, swatches
from .client import REQUEST_ID
from .reference import judge
from .runtime import runtime_id
from .spec import Task


def now_ms():
    return time.time_ns() // 1_000_000


def _native(session):
    world = getattr(session, "world", None)
    if (session.world_backend != "unified" or not isinstance(world, LabWorld)
            or session.workcell is not None or session.unified_session.world is not world
            or not isinstance(world.clock, UnifiedLabClock)
            or session.log.input_manifest().get("world_backend") != "unified"):
        raise ValueError("an independent native LabWorld session is required")
    return world


def _reject(reason):
    return {"ok": False, "error": {"error_id": reason}}


class RequestError(ValueError):
    """在触碰世界之前拒绝的无效信封。不得吞掉内核自己的 ValueError。"""


def valid_argv(argv):
    """An empty CLI call is valid on the wire. Training separately requires a decision."""
    return (type(argv) is list and all(type(x) is str and "\x00" not in x for x in argv)
            and len(canonical(argv).encode()) <= MAX_BYTES)


def _commands(task):
    if task.faults is not None:
        menu = ["task", "budget", "time", "list [--kind devices|plates|ports|carriers] [--action NAME]",
                "read ID [FIELD ...]", "describe ID", "lab stations", "lab path --carrier PLATE --to PORT|ID",
                "transfer PLATE --to PORT|ID", "wait <seconds>s", "submit --answer JSON"]
        if task.world["goal"] != "recovery":
            menu += ["call ID open_tray|close_tray", "call ID read_absorbance --wavelength NM --wells A1,B1",
                     "status [JOB]", "wait JOB", "result JOB", "cancel JOB"]
        return menu
    if task.world["goal"] == "swatches":
        device = task.parameters["device"]
        action, _ = swatches.station(device)
        return ["task", "budget", "time", "list", f"read {device} deck", f"describe {device} {action}",
                f"call {device} {action}", "submit --answer JSON"]
    layout = task.world["layout"]
    if layout in FULL_LAYOUT_IDS:
        multi = carriers_enabled(layout, task.major_version)
        kinds = "devices|plates|ports|carriers" if multi else "devices|plates|ports"
        label = "CARRIER" if multi else "PLATE"
        inventory = f"list [--kind {kinds}] [--action NAME] [--available] [--cursor CURSOR]"
        transport = [f"lab routes [--action move_carrier] [--carrier {label}] [--available]",
                     f"call MOVER move_carrier --carrier {label} --to PORT", "wait <seconds>s"]
        if layout == CONNECTED_LAYOUT_ID:
            target = "PORT|ID" if task.named_devices else "PORT"
            if multi:
                label, target = "CARRIER|RACK.SLOT", "PORT|ID|home"
            selector = f" [--carrier {label}]" if multi else ""
            transport += [f"lab stations{selector} [--action NAME] [--available] [--cursor CURSOR]",
                          f"lab path --carrier {label} --to {target}",
                          "call plate_hotel store_plate|retrieve_plate --carrier PLATE --to PORT",
                          "call ID open_access|close_access"]
            if r1_enabled(layout, task.major_version):
                transport.append("call ID load_plate|unload_plate --carrier PLATE --to PORT")
            if multi:
                transport += ["call ARM pick_item --carrier ITEM|RACK.SLOT --to EXCHANGE",
                              "call ARM return_item --carrier ITEM --to RACK.SLOT",
                              "call ID load_item|unload_item --carrier ITEM --to PORT",
                              "call ID load_special|unload_special --carrier PLATE --to PORT"]
            if task.can_transfer:
                transport.append(f"transfer {label} --to PORT|ID" + ("|home" if multi else ""))
    else:
        inventory = "list [--kind devices|carriers|plates]"
        transport = ["call world move_carrier --carrier PLATE --to ID.tray"]
    return ["task", inventory, "describe ID [--available]", "status [JOB]", "read ID [FIELD ...]",
            "budget", "time", "call ID open_tray|close_tray", *transport,
            "call ID read_absorbance --wavelength NM --wells A1,B1",
            "wait JOB", "result JOB", "cancel JOB", "submit --answer JSON"]


def _route(argv, *, task):
    """单条授权命令。过滤完整外层开关，禁止批处理和未计价的直接改样入口。"""
    layout = task.world["layout"]
    tokens = argv[1:] if argv[:1] == ["--json"] else argv
    if not tokens or any(x in tokens for x in ("--request-id", "--dry-run", "--json")):
        return None
    if task.named_devices and any(x.startswith(("--request-id=", "--dry-run=", "--json=")) for x in tokens):
        return None
    if "transport_mode" in task.world and any(
        x.partition("=")[0] in ("--mode", "--transport-mode", "--transport_mode") for x in tokens
    ):
        return None
    if task.faults is not None:
        # Handoff scenarios have one metered write path. Manual hops would skip delivery checks.
        if tokens[0] == "transfer" and tokens[1:2] != [task.parameters["plate"]]:
            return None
        if tokens[0] == "call" and (task.world["goal"] == "recovery" or len(tokens) < 3
                                    or tokens[2] not in ("open_tray", "close_tray", "read_absorbance")):
            return None
    if task.world["goal"] == "swatches":
        device = task.parameters["device"]
        if (tokens[0] in ("task", "time", "list", "submit") or tokens[:2] == ["instrument", "list"]
                or tokens[0] in ("read", "describe") and tokens[1:2] == [device]
                or tokens[:3] == ["call", device, swatches.station(device)[0]]):
            return tokens
        return None
    if tokens[0] == "transfer":
        if (task.can_transfer and len(tokens) == 4 and tokens[2] == "--to"
                and all(x and not x.startswith("-") for x in (tokens[1], tokens[3]))):
            return tokens
        return None
    if layout == CONNECTED_LAYOUT_ID and tokens[:2] in (["lab", "path"], ["lab", "stations"]):
        return tokens
    full_lab = layout in FULL_LAYOUT_IDS
    if full_lab and (tokens[0] == "list" or tokens[:2] in (["lab", "routes"], ["instrument", "list"])):
        return tokens
    if tokens == ["list"]:
        return ["list", "--kind", "devices"]
    if tokens[0] in ("task", "time", "describe", "read", "status", "wait", "result", "cancel", "submit"):
        return tokens
    if tokens[0] == "list" and tokens[1:3] in (["--kind", "devices"], ["--kind", "carriers"],
                                              ["--kind", "plates"]):
        return tokens
    if tokens[0] == "call" and len(tokens) >= 3:
        if tokens[1] == "world":
            return tokens if not full_lab and tokens[2] == "move_carrier" else None
        if (layout == CONNECTED_LAYOUT_ID and tokens[1] == "plate_hotel"
                and tokens[2] in ("store_plate", "retrieve_plate")):
            return tokens
        if carriers_enabled(layout, task.major_version) and tokens[2] in LOCAL_ACTIONS:
            return tokens
        if r1_enabled(layout, task.major_version) and tokens[2] in ("load_plate", "unload_plate"):
            return tokens
        if layout == CONNECTED_LAYOUT_ID and tokens[2] in ("open_access", "close_access"):
            return tokens
        if full_lab and tokens[2] == "move_carrier":
            return tokens
        if tokens[2] in ("open_tray", "close_tray", "read_absorbance"):
            return tokens
    return None


def render(row):
    """终端和独立核验共用同一份公开投影。"""
    receipt, args = row["receipt"], row["argv"]
    if args == ["list"] and receipt["ok"] and "page" in receipt["result"]:
        text = format_receipt(receipt)
    elif args == ["list"] and receipt["ok"]:
        devices = receipt["result"]["devices"]
        lines = ["ID\tASSET\tSTATE"]
        lines.extend(f"{key}\t{dev['asset']}\t{dev['state']}" for key, dev in sorted(devices.items()))
        text = "\n".join(lines)
    else:
        text = canonical(receipt)
    return {"exit_code": row["code"], "stdout": text + "\n", "stderr": ""}


class Trial:
    def __init__(self, task, *, seed=0, lang="zh", mode="interactive", model=None,
                 trial_id=None, started_ms=None, revision=None):
        self.task = Task.load(task.files)
        self.limits = self.task.budget.copy()
        model = mode if model is None else model
        if (type(seed) is not int or not 0 <= seed <= 2**31 - 1 or lang not in ("zh", "en")
                or mode not in ("interactive", "reference", "harbor")
                or type(model) is not str or not 1 <= len(model) <= 180 or not model.strip()
                or not model.isprintable() or (mode != "harbor" and model != mode)):
            raise ValueError("invalid seed, language, mode or model label")
        self.identity = dict(protocol=PROTOCOL, runtime=runtime_id(), task_sha256=digest(self.task.files),
                             backend="unified", lang=lang, seed=seed, mode=mode, model=model, overrides={},
                             revision=source_revision() if revision is None else revision,
                             started_ms=now_ms() if started_ms is None else started_ms,
                             trial_id=token_hex(16) if trial_id is None else trial_id)
        i = self.identity
        if (type(i["started_ms"]) is not int or i["started_ms"] < 0
                or not re.fullmatch("[0-9a-f]{32}", i["trial_id"]) or not re.fullmatch("[0-9a-f]{7,64}", i["revision"])):
            raise ValueError("invalid trial identity")
        scenario = self.task.scenario(seed, lang)
        if scenario["public"].get("world") != "unified":
            raise ValueError("refusing to start a legacy workcell")
        self.session = Session(scenario, session_id=i["trial_id"], source_commit=i["revision"])
        self.world = _native(self.session)
        if self.task.full_lab and (self.session.unified_session.layout_id != self.task.world["layout"]
                                   or self.world.material_version != 2
                                   or (self.task.world["layout"] == CONNECTED_LAYOUT_ID
                                       and self.session.task_version != self.task.major_version)
                                   or self.session.unified_session.public_manifest.get("transport_mode")
                                   != self.task.world.get("transport_mode")):
            self.session.close()
            raise ValueError("full layouts require a native material v2 session with the specified transport policy")
        self.status = "open"
        self.journal = []
        self._seen = {}
        self.at_ms = 0
        self.native_jsonl = None
        self.handoffs = faults.Handoffs(self.task, seed) if self.task.faults is not None else None

    def profile_info(self):
        return {key: self.task.world[key] for key in ("backend", "layout", "transport_mode")
                if key in self.task.world}

    def budget(self):
        remaining = self.session.remaining()
        remaining.update(requests=self.limits["requests"] - len(self.journal),
                         wall_s=max(0, self.limits["wall_s"] - self.at_ms / 1000))
        return {"limits": dict(self.limits), "remaining": remaining}

    def view(self):
        view = {**self.task.description(), "instructions": self.task.brief(self.identity["lang"]),
                "status": self.status, "budget": self.budget(), "time_us": self.world.time_us}
        if self.handoffs is not None:
            # A hash of the private plan would label the episode. Do not give Train
            # a free post-transfer clock/budget observation when delivery fails.
            view.pop("task_sha256")
            if self.handoffs.last_snapshot is not None:
                view["time_us"], previous = self.handoffs.last_snapshot
                view["budget"]["remaining"].update(previous)
        return view

    def _time(self, replay_ms):
        at = max(self.at_ms, now_ms() - self.identity["started_ms"]) if replay_ms is None else replay_ms
        if type(at) is not int or at < self.at_ms:
            raise ValueError("invalid elapsed time")
        self.at_ms = at

    def _seal(self, status):
        self.status = status
        if not self.session.sealed:
            self.session.close()
        self.native_jsonl = self.session.evaluator_jsonl()

    def finish(self, *, replay_ms=None):
        if self.status == "open":
            self._time(replay_ms)
            self._seal("timeout" if self.at_ms >= self.limits["wall_s"] * 1000 else "unfinished")

    def command(self, argv, *, key, replay_ms=None):
        if type(key) is not str or not re.fullmatch(REQUEST_ID, key) or not valid_argv(argv):
            raise RequestError("invalid CLI request")
        if key in self._seen:
            previous = self.journal[self._seen[key]]
            if previous["argv"] != argv:
                raise RequestError("request ID reused with different arguments")
            return clone(previous)
        if self.status != "open":
            raise RequestError("trial sealed")
        self._time(replay_ms)
        tokens = _route(argv, task=self.task)
        if self.at_ms >= self.limits["wall_s"] * 1000:
            receipt, code = _reject("WallTimeExceeded"), 2
            self._seal("timeout")
        elif argv in (["budget"], ["--json", "budget"]):
            if self.handoffs is not None:
                self.handoffs.last_snapshot = None
            receipt, code = {"ok": True, "result": self.budget()}, 0
            receipt["result"]["remaining"]["requests"] -= 1
        elif argv in (["help"], ["--help"], ["-h"]):
            receipt, code = {"ok": True, "result": {"commands": _commands(self.task)}}, 0
        elif tokens is None:
            receipt, code = _reject("CommandNotAvailable"), 2
            receipt["error"]["hint"] = "labdojo help"
        else:
            if self.task.named_devices:
                from labdojo.labworld import named_commands
                execute = named_commands.execute
            else:
                execute = Core.execute
            def issue():
                result = execute(self.session, ["--request-id", "eval." + key, *tokens], interface="cli")
                return result.to_dict(), result.exit_code

            if self.handoffs is None:
                receipt, code = issue()
            else:
                receipt, code = self.handoffs.run(self.session, tokens, len(self.journal) + 1, issue)
            if receipt.get("error", {}).get("error_id") == "InternalError":
                raise RuntimeError("native execution failed")
            if self.session.sealed:
                self._seal("submitted")
        row = dict(id=key, argv=list(argv), receipt=receipt, code=code, elapsed_ms=self.at_ms,
                   time_us=self.world.time_us)
        self._seen[key] = len(self.journal)
        self.journal.append(row)
        if len(self.journal) == self.limits["requests"] and self.status == "open":
            self._seal("request_limit")
        return clone(row)

    def grade(self):
        if self.status == "open":
            raise ValueError("cannot grade a live trial")
        answer = self.session.answer if self.status == "submitted" else None
        if self.task.world["goal"] == "recovery":
            ok, reason = recovery.judge(self.task.parameters, self.handoffs.arrivals,
                                        self.handoffs.position(self.session), answer)
        elif self.task.world["goal"] == "swatches":
            ok, reason = swatches.judge(self.world, self.journal, answer)
        else:
            ok, reason = judge(self.task, self.journal, answer)
        details = {}
        if self.handoffs is not None:
            details["handoffs"] = self.handoffs.report()
            if (failure := self.handoffs.verdict()) and (ok or failure != "required_fault_not_triggered"):
                ok, reason = False, failure
        return dict(task=dict(self.task.info), mode=self.identity["mode"], model=self.identity["model"],
                    status=self.status, strict_pass=ok, score=float(ok), reason=reason,
                    requests=len(self.journal), time_us=self.world.time_us, budget=self.budget(),
                    **self.profile_info(), **details)

    def record(self):
        data = dict(identity=self.identity, files=self.task.files, journal=self.journal,
                    status=self.status, elapsed_ms=self.at_ms, native_jsonl=self.native_jsonl,
                    report=None if self.status == "open" else self.grade())
        return {**clone(data), "sha256": digest(data)}

    @classmethod
    def replay(cls, record, *, expected=None, task=None):
        """从声明重建，逐条重算命令、交付、账本与分数。摘要本身不授予执行权。"""
        if (type(record) is not dict or record.get("sha256") != digest({k: v for k, v in record.items() if k != "sha256"})
                or (expected is not None and record["sha256"] != expected)):
            raise ValueError("record digest mismatch")
        frozen = Task.load(record["files"])
        if task is not None and frozen.files != task.files:
            raise ValueError("task differs from the reviewed package")
        identity = record["identity"]
        if (identity.get("protocol") != PROTOCOL or identity.get("backend") != "unified"
                or type(record["journal"]) is not list or len(record["journal"]) > frozen.budget["requests"]):
            raise ValueError("invalid LabWorld identity or journal length")
        trial = cls(frozen, **{k: identity[k] for k in ("seed", "lang", "mode", "model", "trial_id", "started_ms", "revision")})
        if canonical(trial.identity) != canonical(identity):
            raise ValueError("runtime or task identity mismatch")
        for row in record["journal"]:
            trial.command(row["argv"], key=row["id"], replay_ms=row["elapsed_ms"])
        if record["status"] != "open":
            trial.finish(replay_ms=record["elapsed_ms"])
            # 比对宿主真值前不解析记录中指向任何布局的路径。仅对已重建的可信配置做原生复验。
            def normalized(text):
                return [_strip_for_compare(parse(line)) for line in text.rstrip("\n").split("\n")]
            if normalized(trial.native_jsonl) != normalized(record["native_jsonl"]):
                raise ValueError("native transcript mismatch")
            native = replay_jsonl(trial.native_jsonl)
            if _native(native).time_us != trial.world.time_us:
                raise ValueError("native clock mismatch")
            trial.native_jsonl = record["native_jsonl"]
        if canonical(trial.record()) != canonical(record):
            raise ValueError("trial replay mismatch")
        return trial
