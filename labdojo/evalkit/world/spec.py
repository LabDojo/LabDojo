"""声明式工单。任务包不能选择 Python 入口、磁盘布局或执行后端。"""

from dataclasses import dataclass
from pathlib import Path
from random import Random
import re
import tomllib

from labdojo.labworld import CONNECTED_LAYOUT_ID, DEFAULT_LAYOUT_ID, FULL_LAYOUT_ID, FULL_LAYOUT_IDS
from labdojo.labworld.layout import full_scenario_path
from labdojo.labworld import transport

from ..task import MAX_BYTES, canonical, clone, digest, limits
from . import PROTOCOL, faults, recovery, swatches

HERE = Path(__file__).resolve().parent
LEGACY_LAYOUTS = ("catalog-98-v1", "dual-reader-v1")
LAYOUTS = (*FULL_LAYOUT_IDS, *LEGACY_LAYOUTS)
_MINIMUM_VERSION = {FULL_LAYOUT_ID: 2, CONNECTED_LAYOUT_ID: 3}
TRANSPORT_MODES = transport.MODES
GOALS = ("peak", "screen", "swatches", "recovery")
FILES = ("task.toml", "instruction.md", "instruction.zh.md")
DEFAULT_BUDGET = dict(actions=16, moves=4, reads=2, time_s=90, wall_s=900, requests=60)


def init(folder, *, layout=DEFAULT_LAYOUT_ID, goal=GOALS[0], overrides=None, transport_mode=None, device=None,
         fault=None, stops=None):
    if layout not in LAYOUTS or goal not in GOALS:
        raise ValueError("unknown installed layout or objective")
    if layout == CONNECTED_LAYOUT_ID:
        if transport_mode is None:
            transport_mode = transport.DEFAULT_MODE
        if transport_mode not in TRANSPORT_MODES:
            raise ValueError("expected transport_mode auto, explicit or direct")
    elif transport_mode is not None:
        raise ValueError(f"transport_mode requires layout {CONNECTED_LAYOUT_ID}")
    ring = {"moves": 12, "actions": 20} if layout == CONNECTED_LAYOUT_ID else {}
    if goal == "swatches":
        device = swatches.DEFAULT_DEVICE if device is None else device
        swatches.station(device)
        ring = {"moves": 0, "reads": 0, "tips": 2, "actions": 2}
    elif device is not None:
        raise ValueError("device requires the swatches goal")
    if stops is not None and goal != "recovery":
        raise ValueError("stops require the recovery goal")
    if goal == "recovery":
        fault = "mixed" if fault is None else fault
        ring = {"moves": 32, "actions": 32, "reads": 0}
    if fault is not None and fault not in faults.CHOICES:
        raise ValueError("unknown transfer fault")
    defaults = DEFAULT_BUDGET | ring
    if overrides is not None and (type(overrides) is not dict or overrides.keys() - defaults.keys()):
        raise ValueError("unknown resource in LabWorld budget")
    budget = limits(defaults | (overrides or {}))
    # 历史 catalog 题包省略 layout，仍须生成完全相同的文件。
    placement = "" if layout == LEGACY_LAYOUTS[0] else f'layout = "{layout}"\n'
    threshold = "limit_od = 0.6\n" if goal == "screen" else ""
    version = f"{_MINIMUM_VERSION[layout]}.0.0" if layout in FULL_LAYOUT_IDS else "1.0.1"
    if transport_mode is not None:
        version = f"{transport.CURRENT_VERSION}.0.0"
        placement += f'transport_mode = "{transport_mode}"\n'
    fixture, task_id = "inert-beads-v1", f"beads-{goal}"
    parameters = f'plate = "P1"\nwells = ["A1", "B3", "C5", "D7"]\nwavelength_nm = 450\n{threshold}'
    if goal == "swatches":
        fixture, task_id = swatches.FIXTURE, "deck-swatches"
        parameters = f'device = "{device}"\n'
    if fault is not None:
        version = f"{transport.CURRENT_VERSION}.1.0"
        task_id += "-handoff"
    if goal == "recovery":
        fixture, task_id = recovery.FIXTURE, "empty-delivery"
        ports = list(recovery.STOPS) if stops is None else stops
        parameters = f'plate = "P1"\nstops = {canonical(ports)}\n'
    text = f"""[task]
id = "{task_id}"
version = "{version}"
submission = "claim"

[world]
backend = "unified"
{placement}fixture = "{fixture}"
goal = "{goal}"

[parameters]
{parameters}
[budget]
""" + "".join(f"{name} = {value}\n" for name, value in budget.items())
    files = {"task.toml": text,
             "instruction.md": "Inspect a plate of synthetic inert bead suspensions. Choose a compatible reader.\n",
             "instruction.zh.md": "检验一块合成惰性标珠样品板，自行选择合适的读板仪。\n"}
    if goal == "swatches":
        files.update(swatches.INSTRUCTIONS)
    if goal == "recovery":
        files.update(recovery.INSTRUCTIONS)
    if fault is not None:
        files["task.toml"] += f'\n[[faults]]\nfault_type = "{fault}"\n'
    task = Task.load(files)
    folder = Path(folder)
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    for name, data in files.items():
        (folder / name).write_bytes(data.encode())
    return task.description()


@dataclass(frozen=True)
class Task:
    files: dict
    info: dict
    world: dict
    parameters: dict
    budget: dict
    faults: tuple | None = None

    @classmethod
    def read(cls, path):
        path = Path(path)
        if path.is_symlink() or not path.is_dir():
            raise ValueError("expected a LabWorld task directory")
        files = {}
        for item in path.iterdir():
            if (item.name not in FILES or item.is_symlink() or not item.is_file()
                    or item.stat().st_size > MAX_BYTES):
                raise ValueError("expected only task.toml and instructions, no task.py or other files")
            files[item.name] = item.read_bytes().decode()
        return cls.load(files)

    @classmethod
    def load(cls, files):
        if (type(files) is not dict or not set(FILES[:2]) <= files.keys() <= set(FILES)
                or any(type(t) is not str or not t.strip() or len(t.encode()) > MAX_BYTES
                       for t in files.values())):
            raise ValueError("invalid LabWorld task files")
        cfg = tomllib.loads(files["task.toml"])
        rules = faults.check(cfg.pop("faults")) if "faults" in cfg else None
        if (cfg.keys() != {"task", "world", "budget", "parameters"}
                or not all(type(v) is dict for v in cfg.values())):
            raise ValueError("expected task, world, parameters and budget tables")
        info = cfg["task"]
        if (info.keys() != {"id", "version", "submission"} or info["submission"] != "claim"
                or not all(type(v) is str for v in info.values())
                or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", info["id"])
                or not re.fullmatch(r"[1-9][0-9]{0,4}\.[0-9]{1,5}\.[0-9]{1,5}", info["version"])):
            raise ValueError("invalid task id, version or submission")
        world = cfg["world"]
        if info["version"].startswith("1."):
            # The initial catalogue package predated the explicit layout field.
            world.setdefault("layout", LEGACY_LAYOUTS[0])
        if (world.keys() - {"transport_mode"} != {"backend", "layout", "fixture", "goal"}
                or world["backend"] != "unified" or world["layout"] not in LAYOUTS
                or world["goal"] not in GOALS or world["fixture"] != {
                    "swatches": swatches.FIXTURE, "recovery": recovery.FIXTURE
                }.get(world["goal"], "inert-beads-v1")):
            raise ValueError("require backend=unified and a registered layout, fixture and goal")
        minimum = _MINIMUM_VERSION.get(world["layout"], 1)
        major = int(info["version"].split(".")[0])
        if major < minimum:
            raise ValueError(f"{world['layout']} tasks require version {minimum} or later")
        if major > transport.CURRENT_VERSION:
            raise ValueError("unsupported LabWorld task version")
        if major >= transport.NAMED_VERSION and world["layout"] != CONNECTED_LAYOUT_ID:
            raise ValueError(f"version {major} requires layout {CONNECTED_LAYOUT_ID}")
        if world["layout"] == CONNECTED_LAYOUT_ID and major >= transport.VERSION:
            if world.get("transport_mode") not in TRANSPORT_MODES:
                raise ValueError(f"version {major} requires transport_mode auto, explicit or direct")
        elif "transport_mode" in world:
            raise ValueError(f"transport_mode requires {CONNECTED_LAYOUT_ID} task version 4 or later")
        p = cfg["parameters"]
        budget = limits(cfg["budget"])
        if not 1 <= budget.get("requests", 0) <= 512:
            raise ValueError("expected 1 to 512 requests")
        if rules is not None and (world["goal"] == "swatches"
                                  or (major, int(info["version"].split(".")[1])) < (transport.DOCK_VERSION, 1)
                                  or world.get("transport_mode") not in ("auto", "direct")):
            raise ValueError("transfer faults require a full-v2 v9.1+ transfer task in auto or direct mode")
        if world["goal"] == "recovery":
            stops = p.get("stops")
            if (rules is None or p.keys() != {"plate", "stops"} or p["plate"] != "P1"
                    or type(stops) is not list or not 1 <= len(stops) <= 8
                    or any(type(s) is not str or not re.fullmatch(r"[a-zA-Z][\w-]{0,79}\.[\w-]{1,80}", s, re.ASCII)
                           for s in stops)
                    or any(a == b for a, b in zip(["bench.start", *stops], stops))
                    or budget.keys() != DEFAULT_BUDGET.keys() or budget["reads"] != 0):
                raise ValueError("recovery requires P1, 1 to 8 distinct consecutive ports, no reads and a fault plan")
            return cls(dict(files), info, world, p, budget, rules)
        if world["goal"] == "swatches":
            if (major < transport.DECK_VERSION or p.keys() != {"device"}
                    or budget.keys() != DEFAULT_BUDGET.keys() | {"tips"}):
                raise ValueError("swatches requires a deck, one named device and a tips budget")
            swatches.station(p["device"])
            return cls(dict(files), info, world, p, budget)
        keys = {"plate", "wells", "wavelength_nm"}
        if world["goal"] == "screen":
            keys.add("limit_od")
            if type(p.get("limit_od")) not in (float, int) or not 0 < p["limit_od"] < 1:
                raise ValueError("expected limit_od in (0, 1)")
        if (p.keys() != keys or type(p["plate"]) is not str
                or not re.fullmatch("P[1-9][0-9]{0,5}", p["plate"])
                or type(p["wavelength_nm"]) is not int or p["wavelength_nm"] != 450
                or type(p["wells"]) is not list or not 2 <= len(p["wells"]) <= 8
                or not all(type(w) is str and re.fullmatch("[A-H]([1-9]|1[0-2])", w) for w in p["wells"])
                or len(set(p["wells"])) != len(p["wells"])):
            raise ValueError("expected a plate, 2 to 8 distinct wells and 450 nm")
        if budget.keys() != DEFAULT_BUDGET.keys():
            raise ValueError("expected actions, moves, reads, time_s, wall_s and 1 to 512 requests")
        return cls(dict(files), info, world, p, budget, rules)

    def description(self):
        return clone(dict(protocol=PROTOCOL, task=self.info, world=self.world,
                          parameters=self.parameters, budget=self.budget, task_sha256=digest(self.files)))

    def brief(self, lang):
        zh = lang == "zh"
        text = self.files.get("instruction.zh.md" if zh else "instruction.md", self.files["instruction.md"])
        if self.world["goal"] == "swatches":
            return text.strip() + "\n" + canonical(self.parameters)
        if self.faults is not None:
            text = text.strip() + "\n" + recovery.GUIDE[lang]
        if self.world["goal"] == "recovery":
            return text + "\n" + canonical(self.parameters) + "\ntransport_mode=" + self.world["transport_mode"]
        if self.world["goal"] == "peak":
            rule = ('找出 OD 最大的孔，提交 {"job":"作业号","well":"孔号","od":读数}。并列时任选其一。'
                    if zh else 'Report a highest OD well as {"job":"job id","well":"well id","od":number}.')
        else:
            rule = ('提交 {"job":"作业号","hold":["孔号"]}，列出所有 OD 严格大于 limit_od 的孔。'
                    if zh else 'Report all wells strictly above limit_od as {"job":"job id","hold":["well id"]}.')
        evidence = ("证据须来自同一次已取回的读数，覆盖指定板、波长和全部目标孔，按回执精度判定。"
                    if zh else "Use one retrieved job for the stated plate, wavelength and all target wells. Match the returned precision.")
        lines = [text.strip(), canonical(self.parameters), rule, evidence]
        if mode := self.world.get("transport_mode"):
            lines.append(f"工单的转运模式固定为 {mode}。" if zh else f"Transport mode is fixed to {mode}.")
        return "\n".join(lines)

    @property
    def major_version(self):
        return int(self.info["version"].split(".")[0])

    @property
    def named_devices(self):
        return self.major_version >= transport.NAMED_VERSION

    @property
    def can_transfer(self):
        return self.world["goal"] != "swatches" and self.world.get("transport_mode") in ("auto", "direct")

    @property
    def full_lab(self):
        return self.world["layout"] in FULL_LAYOUT_IDS

    def scenario(self, seed, lang):
        """只准备初始样品。读数、移板、故障和时钟一律交由已安装的原生设备与世界执行。"""
        from labdojo.simulator.sample_state import CALIBRATION_BEADS
        budget = {k: self.budget[k] for k in ("actions", "reads", "moves", "time_s", "tips") if k in self.budget}
        if self.full_lab:
            with full_scenario_path(self.world["layout"]).open("rb") as f:
                scenario = tomllib.load(f)
            from labdojo.cli.scenario_inputs import expand_preview_scenario

            expand_preview_scenario(scenario)
            public, hidden = scenario["public"], scenario["hidden"]
            if self.world["layout"] == CONNECTED_LAYOUT_ID:
                # 工单决定原生版本。v3 仅逐跳，v4 有模式但保留原设备 ID。
                public["version"] = self.major_version
                if "transport_mode" in self.world:
                    public["transport_mode"] = self.world["transport_mode"]
                else:
                    public.pop("transport_mode", None)
            public.update(id=self.info["id"], brief=self.brief(lang), budget=budget)
            hidden["seed"] = seed
            if self.world["goal"] == "recovery":
                public["carriers"] = {"P1": public["carriers"]["P1"]}
                hidden["carriers"] = {"P1": {**hidden["carriers"]["P1"], "wells": {}}}
                return scenario
            if self.world["goal"] == "swatches":
                # The public demo starts with a blank followed by a dye. The
                # exercise labels the colour first. Only reorder the working copy.
                wells = hidden["carriers"]["P1"]["wells"]
                wells["A1"], wells["A2"] = wells["A2"], wells["A1"]
                _, seats = swatches.station(self.parameters["device"])
                for plate, port in zip(("P1", "P2"), seats, strict=True):
                    public["carriers"][plate]["slot"] = port
                return scenario
        amounts = Random(seed).sample(range(2000, 10000, 1000), len(self.parameters["wells"]))
        wells = {w: {"volume_ul": 100.0, "components": {CALIBRATION_BEADS: float(n)}}
                 for w, n in zip(self.parameters["wells"], amounts, strict=True)}
        plate = self.parameters["plate"]
        if self.full_lab:
            # 读板工单只保留第一块板，替换原生场景的示例样品。
            public["carriers"] = {plate: public["carriers"]["P1"]}
            carrier = hidden["carriers"]["P1"]
            carrier["wells"] = wells
            hidden["carriers"] = {plate: carrier}
            return scenario
        # 读板入口只把传统 dye_nmol 的吸光系数设为零。独立组分使用已登记的标珠光谱。
        return {"public": dict(id=self.info["id"], version=self.major_version,
                               world="unified", unified_full_families=True, reader_blank_jobs=True,
                               layout="evalkit/world/" + self.world["layout"] + ".toml",
                               brief=self.brief(lang), clock="integrated", lineage="internal",
                               budget=budget,
                               environment=dict(temperature_c=22.0, relative_humidity=0.45),
                               carriers={plate: dict(format="microplate_96", slot="bench.input", sealed=False)}),
                "hidden": {"seed": seed, "carriers": {plate: {"wells": wells}}}}
