"""Serve the virtual lab panel on the loopback interface. Every page runs on any Python 3.

Static files are served with Cache-Control: no-cache and a content ETag, so a browser revalidates every
file on each visit and gets a 304 when nothing changed. HTML pages are rewritten on the way out: every
local stylesheet and script URL (and the import map entries) gains ?v=<content hash>, so one deploy
never mixes new scripts with old stylesheets.
"""

import argparse
from functools import lru_cache, partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
from threading import Lock
import tomllib
from urllib.parse import parse_qs, urlencode, urlsplit

from labdojo.interfaces.flex_panel import FlexTipState, RACK_CAPACITY, RACK_SLOTS, build_flex_motion
from labdojo.interfaces.panel_views import PanelSlotMappingError, catalogue_view, panel_view
from labdojo.interfaces.world_panel_routes import (
    WorldPanelRegistry,
    WorldPanelSource,
    canonical_world_panel_bytes,
    project_committed_world_panel_scene,
)
from labdojo.interfaces.world_panel_session import (
    open_formal_world_panel_session,
    open_remote_formal_world_panel_session,
    register_formal_world_session,
    world_panel_session_identity,
)
from labdojo.paths import WORKCELLS
from labdojo.simulator.absorbance_reader import ROOT, example_steps, load_example
from labdojo.simulator.liquid_model import KNOB_DEFAULTS
from labdojo.simulator.run_workcell import DEFAULT_LAYOUT, DEFAULT_WORKFLOW, load_workcell


PROTEIN_ASSETS = ("protein_sec", "protein_bli", "protein_nanodsf")
DEMO_IDS = ("reader", "pipeline", "protein", "protein-pipeline", "flex", "dna-empty-line", "dna-rail-automation")
FLEX_DEMOS = {
    "liquid_handler": ("preview", (("dye", "A3,A4,A5", 50, "new", None),)),
    "liquid_handler_8ch": ("preview_8ch", (
        ("dye", "A3:H3,A4:H4", 50, "new", None),
        ("A3:H3", "A5:H5", 20, "reuse", None),
        ("dye", "A6:H6", 50, "new", "1-4"),
    )),
    "liquid_handler_96": ("preview_96", (
        ("dye", "plate-1", 50, "new", None),
        ("dye", "plate-1", 20, "reuse", None),
        ("water", "plate-1", 20, "new", None),
    )),
}
# A local stylesheet or script referenced from HTML: an href/src attribute or an import map value.
ASSET_URL = re.compile(r'((?:href|src)="|:\s*")(\./)?([\w./-]+\.(?:css|js))(")')


class StaticFiles:
    """Content hashes of the panel's static files, recomputed when a file's mtime or size changes."""

    def __init__(self, root):
        self.root = root.resolve()
        self.digests = {}
        self.lock = Lock()

    def digest(self, path):
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        with self.lock:
            cached = self.digests.get(path)
        if cached and cached[0] == key:
            return cached[1]
        value = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        with self.lock:
            self.digests[path] = (key, value)
        return value

    def html(self, path):
        def versioned(match):
            target = (path.parent / match[3]).resolve()
            if not target.is_file() or not target.is_relative_to(self.root):
                return match[0]
            return f"{match[1]}{match[2] or ''}{match[3]}?v={self.digest(target)[:10]}{match[4]}"

        return ASSET_URL.sub(versioned, path.read_text(encoding="utf-8")).encode()


STATIC = StaticFiles(ROOT / "panel")


def legacy_location(path):
    """The current URL for a pre-navigation panel URL (/?demo=... or /?asset=...), or None."""
    url = urlsplit(path)
    if url.path not in {"/", "/index.html"}:
        return None
    query = {key: values[-1] for key, values in parse_qs(url.query).items()}
    if "view" in query or not {"demo", "asset"} & query.keys():
        return None
    if "asset" in query and "demo" not in query:
        return "/?" + urlencode({"view": "instrument", "id": query["asset"]})
    demo = query["demo"] if query["demo"] in DEMO_IDS else "reader"
    extra = {key: query[key] for key in ("device", "policy") if key in query}
    return "/?" + urlencode({"view": "demo", "id": demo, **extra})


def catalogue(instruments):
    """Every catalogue instrument for the panel's instrument area, in catalogue order (instrument_assets.toml, then
    every batch *_assets.toml, see simulator/station_catalog.py). ``manual`` marks instruments with an agent-visible
    manual (/api/manual/<id>)."""
    from labdojo.simulator.station_catalog import manual_assets

    MANUAL_ASSETS = manual_assets()

    entries = []
    for key, asset in instruments.items():
        view = catalogue_view(key, asset.get("view", {}), asset.get("parameters"))
        fidelity = asset.get("fidelity", {})
        if key == "biotage_extrahera" and view.get("model") == "models/biotage_extrahera_classic_carousel.glb":
            if "note" in fidelity:
                note = fidelity["note"].partition("3D：")[0].rstrip()
                fidelity = fidelity | {
                    "note": note + " 3D：空接收板随下层转盘对位，由独立托座升至固定 3 号位下方。"
                    "再次操作可降下接收板并复位转盘。正压歧管可以单独升降。转角和升降行程按展示网格估计，未做真机标定。",
                }
        if (key == "ta_dsc2500" and view.get("model") == "models/ta_dsc2500_inspection.glb"
                and "note" in fidelity):
            note = fidelity["note"]
            specifications = note.partition("三维模型为")[0]
            _, simulation_start, simulation = note.partition("样品热滞后")
            fidelity = fidelity | {
                "note": specifications
                + "3D 空载预览使用 ChemLab CHEM-131 派生件，外廓沿用 TA 场地准备指南和原模型。"
                "托叉接住内盖，内盖离座后随外层热屏蔽横移让出炉口。进样头随后从高位移到炉口并下放。"
                "再次操作按逆序复位，进样头先退出，内盖落座后与托叉脱开。"
                "行程、停泊坐标和时序均为空载预览取值，未做真机标定。"
                + simulation_start + simulation,
            }
        if key == "malvern_peaqitc_automated" and view.get("model") == "models/biophysics_peaqitc_automated.glb":
            view = view | {
                "display_name": "Malvern Panalytical MicroCal PEAQ-ITC Automated"
                                "（项目量热单元和自动进样机构，保留 CHEM-169 滴定针组件）",
            }
            if "note" in fidelity:
                # The published instrument manual continues to use the versioned catalogue text.
                fidelity = fidelity | {"note": fidelity["note"].replace(
                    "量热单元和滴定针沿用 ChemLab CHEM-169 原网格并保留署名，其余为项目几何。",
                    "滴定针组件沿用 ChemLab-Assets CHEM-169 原网格并保留 CC BY-NC 4.0 署名。"
                    "量热单元由项目在 Blender 中依据原厂尺寸和 PN12309 开舱照片重建，"
                    "机柜、门、自动进样机构和样品盘也为项目几何。",
                )}
        entries.append({
            "id": key, "label": asset["label"], "implementation": asset["implementation"],
            "fidelity": fidelity, "capabilities": asset.get("capabilities", []), "view": view,
            "specifications": asset.get("specifications", {}), "states": asset.get("states", []),
            "commands": list(asset.get("commands", {})), "faults": asset.get("simulation", {}).get("faults", []),
            "manual": key in MANUAL_ASSETS,
        })
    return entries


def instrument_manual(asset):
    """The manual of one workstation (text and structured), or None."""
    from labdojo.simulator.station_catalog import manual_module

    module = manual_module(asset)
    if module is None:
        return None
    return {"asset": asset, "text": module.manual_text(asset), "manual": module.manual(asset)}


def assembly_response(assembly_id):
    """(HTTP status, JSON body bytes) for GET /api/assembly/<id> (empty body on 404)."""
    from labdojo.tools import assembly

    path = assembly.assembly_path(assembly_id)
    if path is None or not path.is_file():
        return 404, b""
    try:
        data = assembly.load(path)
    except assembly.AssemblyError as error:
        return 422, json.dumps(error.problems, ensure_ascii=False, allow_nan=False).encode()
    return 200, json.dumps(data, ensure_ascii=False, allow_nan=False).encode()


def previews(instruments):
    return [
        {"id": key, "label": asset["label"], "implementation": asset["implementation"],
         "capabilities": asset["capabilities"], "view": panel_view(key, asset["view"], asset.get("parameters")),
         "specifications": asset.get("specifications", {})}
        for key, asset in instruments.items() if "model" in asset["view"]
    ]


class PanelInputError(ValueError):
    """Invalid user-supplied demo configuration, before the HTTP server starts."""


class Demo:
    final_event = "plate_unloaded"

    def __init__(self, scenario_path):
        self.path = scenario_path
        self.lock = Lock()
        self.reset()

    def reset(self):
        try:
            catalog, scenario, reader = load_example(self.path)
            # The example iterator accesses the read plan lazily, after several steps.
            plan = scenario.get("read_plan")
            if not isinstance(plan, dict) or not all(
                isinstance(plan.get(key), list) for key in ("wells", "wavelengths_nm")
            ):
                raise ValueError("Expected arrays in [read_plan]")
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise PanelInputError(
                f"--scenario requires a readable reader demo TOML ({self.path}). "
                "See labdojo/examples/absorbance_reader.toml for [device], [plate] and [read_plan]. "
                "Use labdojo serve --scenario for a session file with [public]."
            ) from error
        self.steps = example_steps(reader, scenario)
        self.metadata = {
            "assets": previews(catalog["instruments"]), "reader_asset": scenario["device"]["asset"],
            "wavelengths_nm": reader.parameters["wavelengths_nm"],
        }
        self.start_timeline()

    def start_timeline(self):
        self.events = []
        self.jobs = {}
        self.done = False
        self.error = None
        self.step()

    def step(self):
        if not self.done:
            if self.error is not None:
                raise self.error from None
            try:
                event, job = next(self.steps)
                self.accept(event, job)
            except (KeyError, TypeError, ValueError) as error:
                self.error = ValueError(str(error))
                raise

    def accept(self, event, job):
        self.events.append(event)
        if job:
            self.jobs[job["job_id"]] = job
        self.done = event["event"] in {self.final_event, "workflow_halted"}

    def state(self):
        return {
            **self.metadata, "state": self.events[-1], "events": self.events,
            "jobs": list(self.jobs.values()), "done": self.done,
        }

    def handle(self, action):
        if action == "step":
            self.step()
        elif action == "reset":
            self.reset()
        return self.state()

    def response(self, action=None):
        with self.lock:
            return json.dumps(self.handle(action), allow_nan=False).encode()


def panel_arm_kinematics(workcell):
    """Panel-only layout field: each articulated arm's simulated geometry, for arm_retarget.js."""
    return {
        device: {key: getattr(arm.geometry, key) for key in ("upper_m", "forearm_m", "tool_m", "rest_tcp_height_m")}
        for device, arm in workcell.arm_motion.items()
    }


def panel_device(device, *, cli_mode=None):
    mode = device.get("cli_mode") if cli_mode is None else cli_mode
    return device | {"view": panel_view(device["asset"], device["view"], device["parameters"], cli_mode=mode)}


def panel_workcell_layout(workcell, *, cli_modes=None):
    """Describe one workcell for the 3D panel, applying optional per-device cli_mode opt-in bindings."""
    layout = workcell.describe()
    modes = cli_modes or {}
    layout["devices"] = {
        device: panel_device(spec, cli_mode=modes.get(device))
        for device, spec in layout["devices"].items()
    }
    if getattr(workcell, "arm_motion", None):
        layout = {**layout, "panel_arm_kinematics": panel_arm_kinematics(workcell)}
    return layout


def panel_session_layout(session):
    """Describe a CLI Session's workcell for the 3D panel, preserving per-device official_ops modes."""
    modes = {device: session.cli_mode(device) for device in session.workcell.devices}
    return panel_workcell_layout(session.workcell, cli_modes=modes)


def flex_dispense(source_kind, source, target, volume_ul, tip):
    return {"source_kind": source_kind, "source": source, "target": target, "volume_ul": volume_ul, "tip": tip}


def flex_operation(dispenses, started_s, *, finished_s=None, elapsed_s=None, even_split=False):
    return {
        "dispenses": dispenses,
        "started_s": started_s,
        "finished_s": finished_s,
        "elapsed_s": elapsed_s,
        "per_transfer_timing": "even_split_approximation" if even_split else None,
        "per_transfer_duration_s": elapsed_s / len(dispenses) if even_split and elapsed_s is not None else None,
    }


class WorkcellDemo(Demo):
    final_event = "workflow_completed"

    def __init__(self, layout_path, workflow_path):
        self.layout_path = layout_path
        super().__init__(workflow_path)

    def reset(self):
        try:
            self.workcell = workcell = load_workcell(self.layout_path, self.path)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise PanelInputError(f"Invalid --layout or --workflow: {error}") from error
        layout = panel_workcell_layout(workcell)
        self.flex = None
        self.pending_flex_operation = None
        steps = [step for step in workcell.steps if step["action"] == "pipette"]
        if (layout["devices"].get("flex", {}).get("asset") == "liquid_handler"
                and "flex.destination" in layout["ports"]
                and all(step["port"] == "flex.destination" for step in steps)):
            planned_tips = sum(self.tip_policy(dispense) == "new" for step in steps for dispense in step["dispenses"])
            inventory = getattr(workcell, "tips_available", None)
            initial_tips = (max(RACK_CAPACITY, planned_tips) if inventory is None else inventory)
            # Custom workflows larger than the preview's two racks still run in the existing panel.
            if initial_tips <= len(RACK_SLOTS) * RACK_CAPACITY:
                self.flex = FlexTipState("liquid_handler", initial_tips, workcell.stocks, "flex.destination")
                self.pipette_steps = iter(steps)
        self.metadata = {"layout": layout, "workflow_id": workcell.workflow_id}
        self.steps = workcell.events()
        self.start_timeline()

    def tip_policy(self, dispense):
        if self.workcell.error_model:
            return dispense.get("tip", KNOB_DEFAULTS["tip"])
        return "new"

    def accept(self, event, job):
        if self.flex is None:
            super().accept(event, job)
            return
        workcell = self.workcell
        operation, tips_used, changes, motion = None, 0, (), None
        if event["event"] == "pipette_started" and event["active_device"] == "flex":
            step = next(self.pipette_steps)
            dispenses = [flex_dispense(
                "stock" if "stock" in item else "wells", item.get("stock", item.get("source_well")),
                item["well"], item["volume_ul"], self.tip_policy(item),
            ) for item in step["dispenses"]]
            elapsed_s = None if workcell.error_model else step["duration_s"]
            operation = self.pending_flex_operation = flex_operation(
                dispenses, event["time_s"], elapsed_s=elapsed_s, even_split=not workcell.error_model,
            )
            if elapsed_s is not None:
                planned_changes = self.flex.plan_tip_changes(
                    [1], [dispense["tip"] for dispense in dispenses], discard_after=not workcell.error_model,
                )
                motion = build_flex_motion(self.flex.channels, self.flex.deck, operation, planned_changes)
        elif event["event"] == "pipette_completed" and self.pending_flex_operation is not None:
            started = self.pending_flex_operation["started_s"]
            elapsed = event["time_s"] - started
            dispenses = self.pending_flex_operation["dispenses"]
            operation = flex_operation(dispenses, started, finished_s=event["time_s"], elapsed_s=elapsed,
                                       even_split=not workcell.error_model)
            remaining = self.flex.initial_tips - workcell.tips_used
            tips_used = self.flex.remaining - remaining
            changes = self.flex.advance(
                [1], [dispense["tip"] for dispense in dispenses], tips_used=tips_used, remaining=remaining,
                public_mounted=[1] if workcell.tip is not None else [], discard_after=not workcell.error_model,
            )
            self.pending_flex_operation = None
        state = self.flex.snapshot(tips_used=tips_used, tip_changes=changes, operation=operation, motion=motion)
        super().accept(event | {"panel_flex": {"flex": state}}, job)


class FlexDemo(Demo):
    final_event = "workflow_completed"

    def __init__(self, asset):
        self.asset = asset
        scenario, self.transfers = FLEX_DEMOS[asset]
        super().__init__(ROOT / "examples" / f"{scenario}.toml")

    def reset(self):
        from labdojo.cli.session import Session

        scenario = tomllib.loads(self.path.read_text(encoding="utf-8"))
        self.session = Session(scenario)
        public = self.session.public_snapshot()
        layout = self.session.workcell.describe()
        device = panel_device(layout["devices"]["flex"], cli_mode=self.session.cli_mode("flex"))
        if device["asset"] != self.asset:
            raise ValueError("Flex demo scenario has the wrong pipette asset")
        self.single = device["view"]["pipette"]["channels"] == 1
        public_state = public["devices"]["flex"]["public_state"]
        parameters = device["parameters"]
        initial_tips = RACK_CAPACITY if self.single else (
            parameters.get("loose_tips", 0) + RACK_CAPACITY * parameters.get("full_tip_racks", 0))
        if not self.single and initial_tips != public_state["tips_remaining"]:
            raise ValueError("rack count mismatch: Flex layout disagrees with initial public inventory")
        self.stocks = tuple(scenario["public"]["stocks"])
        self.port = public["plate"]["port"]
        self.flex = FlexTipState(self.asset, initial_tips, self.stocks, self.port)
        port_meta = dict(layout["ports"][self.port])
        if self.port == "flex.destination" and not port_meta.get("label"):
            port_meta["label"] = "Flex 目标板位"
        self.metadata = {
            "asset": self.asset, "workflow_id": scenario["public"]["id"],
            "layout": {"id": f"flex-demo-{self.asset}", "devices": {"flex": device},
                       "ports": {self.port: port_meta}, "routes": []},
        }
        self.steps = self.timeline(public)
        self.start_timeline()

    def timeline(self, public):
        from labdojo.cli.core import Core

        yield self.flex_event(public, "workflow_ready"), None
        for source, target, volume, tip, channels in self.transfers:
            target_option = "--target" if self.asset == "liquid_handler_96" else "--targets"
            tokens = ["call", "flex", "transfer", "--source", source, target_option, target,
                      "--volume", f"{volume}uL", "--tip", tip]
            if channels is not None:
                tokens += ["--channels", channels]
            receipt = Core.execute(self.session, tokens, interface="cli", caller="panel-demo").to_dict()
            if not receipt["ok"]:
                raise ValueError(f"Flex demo transfer failed: {receipt['error']['message']}")
            before = public
            public = self.session.public_snapshot()
            public_state = public["devices"]["flex"]["public_state"]
            result, budget_delta = receipt["result"], receipt["budget_delta"]
            if self.single:
                policies = [tip] + ["reuse"] * (result["transfers"] - 1)
                source_kind = "stock" if source in self.stocks else "wells"
                dispenses = [flex_dispense(source_kind, source, well, volume, policy)
                             for well, policy in zip(target.split(","), policies, strict=True)]
                operation = flex_operation(
                    dispenses, before["time_s"], finished_s=public["time_s"], elapsed_s=budget_delta["time_s"],
                    even_split=True,
                )
                selected, tips_used = [1], budget_delta["tips"]
                remaining = self.flex.remaining - tips_used
                mounted = [1] if public_state["tip_mounted"] else []
                if result["tip_mounted"] != public_state["tip_mounted"]:
                    raise ValueError("mounted channels mismatch: Flex receipt disagrees with the public snapshot")
            else:
                selected, tips_used = result["channels"], result["tips_used"]
                policies = [result["tip"]]
                remaining, mounted = public_state["tips_remaining"], public_state["mounted_channels"]
                if tips_used != budget_delta["tips"] or remaining != result["tips_remaining"]:
                    raise ValueError("rack count mismatch: Flex receipt disagrees with the public snapshot or budget")
                targets = result["target"].split("/", 1)[-1].split(",")
                source_kind = "stock" if result["source"] in self.stocks else "wells"
                source_ref = result["source"] if source_kind == "stock" else result["source"].split("/", 1)[-1]
                dispenses = [flex_dispense(source_kind, source_ref, well, result["volume_ul"], result["tip"])
                             for well in targets]
                operation = flex_operation(dispenses, result["started_s"], finished_s=result["finished_s"],
                                           elapsed_s=result["elapsed_s"])
            changes = self.flex.advance(selected, policies, tips_used=tips_used, remaining=remaining,
                                        public_mounted=mounted)
            motion = build_flex_motion(self.flex.channels, self.flex.deck, operation, changes)
            yield self.flex_event(public, "pipette_completed", tips_used=tips_used, operation=operation,
                                  tip_changes=changes, receipt={"result": result, "budget_delta": budget_delta},
                                  motion=motion), None
        yield self.flex_event(public, self.final_event), None

    def flex_event(self, public, event, **fields):
        state = self.flex.snapshot(public_state=public["devices"]["flex"]["public_state"], **fields)
        return {
            "event": event, "time_s": public["time_s"], "plate_id": public["plate"]["id"],
            "plate_location": public["plate"]["port"],
            "active_device": "flex" if event == "pipette_completed" else None, "transfer": None,
            "panel_flex": {"flex": state},
        }


class ProteinDemo(Demo):
    final_event = "measurement_completed"

    def __init__(self, asset_id, instruments):
        self.asset_id = asset_id
        self.instruments = instruments
        self.lock = Lock()
        self.reset()

    def reset(self):
        from labdojo.simulator.protein_characterization import demo_steps

        self.metadata = {"assets": previews(self.instruments), "protein_asset": self.asset_id}
        self.steps = demo_steps(self.asset_id, self.instruments[self.asset_id])
        self.start_timeline()

    def accept(self, event, job):
        super().accept(event, job)
        if event["event"] == "measurement_failed":
            self.done = True


class ProteinPipelineDemo(Demo):
    final_event = "workflow_completed"

    def __init__(self, policy, *, early_peak=False):
        self.policy = policy
        self.early_peak = early_peak
        self.lock = Lock()
        self.reset()

    def reset(self):
        from labdojo.simulator.protein_pipeline import ProteinPipeline, pipeline_steps

        cell = ProteinPipeline(early_peak=self.early_peak)
        self.metadata = {"layout": cell.describe(), "workflow_id": cell.layout["id"]}
        self.steps = pipeline_steps(cell, self.policy)
        self.start_timeline()


@lru_cache(maxsize=2)
def preview_trace(name):
    """Record one immutable, unscored example from this installation.

    Each recording has its own simulator. Neither an active demo nor a file
    supplied by a browser can change which inputs are used. Serialize each
    frame immediately because later actions may update a job in place.
    """
    if name == "reader":
        demo = Demo(ROOT / "examples" / "absorbance_reader.toml")
    elif name == "pipeline":
        demo = WorkcellDemo(DEFAULT_LAYOUT, DEFAULT_WORKFLOW)
    else:
        raise KeyError(name)
    frames = []
    while True:
        frames.append(json.dumps({
            "state": demo.events[-1], "jobs": list(demo.jobs.values()), "done": demo.done,
        }, allow_nan=False).encode())
        if demo.done:
            break
        demo.step()
    metadata = json.dumps(demo.metadata, allow_nan=False).encode()
    return b'{"metadata":' + metadata + b',"frames":[' + b','.join(frames) + b']}'


class PanelHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".glb": "model/gltf-binary"}

    def __init__(self, *args, demos, world_panels=None, **kwargs):
        self.demos = demos
        self.world_panels = world_panels
        super().__init__(*args, directory=str(ROOT / "panel"), **kwargs)

    def send_json(self, body, status=200, *, etag=None):
        self.send_response(status)
        if etag is not None:
            self.send_header("ETag", etag)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_head(self):
        """Static files with content ETag; .glb assets use browser max-age cache while other assets revalidate."""
        path = Path(self.translate_path(self.path))
        if path.is_dir() and urlsplit(self.path).path.endswith("/"):
            path = path / "index.html"
        if not path.is_file():
            return super().send_head()
        body = STATIC.html(path) if path.suffix == ".html" else None
        etag = '"{}"'.format(hashlib.sha256(body).hexdigest()[:16] if body is not None else STATIC.digest(path))
        cache_control = "public, max-age=3600" if path.suffix == ".glb" else "no-cache"
        stat = path.stat()
        if etag in (tag.strip() for tag in self.headers.get("If-None-Match", "").split(",")):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            return None
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Length", str(len(body) if body is not None else stat.st_size))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Last-Modified", self.date_time_string(stat.st_mtime))
        self.end_headers()
        return io.BytesIO(body) if body is not None else path.open("rb")

    def send_demo(self, prefix, action):
        try:
            demo = self.demos.get(prefix)
            if demo is None:
                self.send_error(404)
            else:
                self.send_json(demo.response(action))
        except PanelSlotMappingError as error:
            self.send_json(
                json.dumps({"error": str(error), "error_id": error.error_id}, ensure_ascii=False).encode(),
                422,
            )
        except (KeyError, ModuleNotFoundError, TypeError, ValueError, OSError) as error:
            self.send_json(json.dumps({"error": str(error)}).encode(), 422)

    def send_world_panel_get(self):
        url = urlsplit(self.path)
        try:
            if url.path == "/api/world/worlds":
                body = self.world_panels.list_worlds()
            elif url.path == "/api/world/state":
                query = parse_qs(url.query)
                world_key = query["world"][0] if query.get("world") else None
                body = self.world_panels.state(world_key)
            elif url.path.endswith("/state") and url.path.count("/") == 4:
                world_key = url.path.removeprefix("/api/world/").removesuffix("/state")
                body = self.world_panels.state(world_key)
            elif url.path == "/api/world/session":
                query = parse_qs(url.query)
                world_key = query["world"][0] if query.get("world") else None
                body = world_panel_session_identity(self.world_panels, world_key)
            elif url.path.endswith("/session") and url.path.count("/") == 4:
                world_key = url.path.removeprefix("/api/world/").removesuffix("/session")
                body = world_panel_session_identity(self.world_panels, world_key)
            else:
                self.send_error(404)
                return
        except KeyError:
            self.send_error(404)
        except PanelSlotMappingError as error:
            self.send_json(
                json.dumps({"error": str(error), "error_id": error.error_id}, ensure_ascii=False).encode(),
                422,
            )
        except (TypeError, ValueError, OSError) as error:
            self.send_json(json.dumps({"error": str(error)}, ensure_ascii=False).encode(), 422)
        else:
            self.send_json(canonical_world_panel_bytes(body))

    def send_world_panel_post(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 65536:
                raise ValueError("invalid Content-Length for /api/world/select")
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict) or "world" not in payload:
                raise ValueError("body must be a JSON object containing 'world'")
            body = self.world_panels.select(payload["world"])
        except KeyError:
            self.send_error(404)
        except PanelSlotMappingError as error:
            self.send_json(
                json.dumps({"error": str(error), "error_id": error.error_id}, ensure_ascii=False).encode(),
                422,
            )
        except (TypeError, ValueError, OSError) as error:
            self.send_json(json.dumps({"error": str(error)}, ensure_ascii=False).encode(), 422)
        else:
            self.send_json(canonical_world_panel_bytes(body))

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/pipetting/state":
            observer = getattr(self.server, "pipetting", None)
            if observer is None:
                self.send_json(b'{"error":"NotConnected"}', 404)
                return
            # Only the host's interactive, same-origin page can request this projection.
            host = self.headers.get("Host")
            port = self.server.server_port
            if (host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                    or self.headers.get("Origin", "http://" + host) != "http://" + host
                    or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                    or self.headers.get("X-LabDojo-Observer") != "1"):
                self.send_error(403)
                return
            version, payload = observer.current
            if payload is None:
                self.send_json(b'{"error":"SnapshotUnavailable"}', 503)
            elif self.headers.get("If-None-Match") == version:
                self.send_response(304)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            else:
                self.send_json(payload, etag=version)
            return
        if path == "/replay.html":
            self.send_response(302)
            self.send_header("Location", "/?view=replay")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/api/replay/"):
            name = path.removeprefix("/api/replay/")
            if name not in {"reader", "pipeline"}:
                self.send_error(404)
                return
            try:
                self.send_json(preview_trace(name))
            except (KeyError, TypeError, ValueError, OSError):
                self.send_json(b'{"error":"Cannot record the example. Run labdojo check."}', 422)
            return
        if self.path.startswith("/api/manual/"):
            body = instrument_manual(self.path.removeprefix("/api/manual/"))
            if body is None:
                self.send_error(404)
            else:
                self.send_json(json.dumps(body, ensure_ascii=False, allow_nan=False).encode())
            return
        if self.path.startswith("/api/assembly/"):
            status, body = assembly_response(urlsplit(self.path).path.removeprefix("/api/assembly/"))
            if status == 404:
                self.send_error(404)
            else:
                self.send_json(body, status)
            return
        if self.path == "/api/instruments":
            from labdojo.simulator.station_catalog import all_instruments

            instruments = all_instruments()
            self.send_json(json.dumps(catalogue(instruments), ensure_ascii=False, allow_nan=False).encode())
            return
        path = urlsplit(self.path).path
        if self.world_panels is not None and path.startswith("/api/world/"):
            self.send_world_panel_get()
            return
        if path.startswith("/api/flex/") and path.count("/") == 3:
            self.send_demo(path, "state")
            return
        location = legacy_location(self.path)
        if location:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = urlsplit(self.path).path
        if self.world_panels is not None and path == "/api/world/select":
            self.send_world_panel_post()
            return
        prefix, _, action = self.path.rpartition("/")
        if prefix in self.demos and action == "state":
            self.send_demo(prefix, action)
            return
        if path in {"/l5-mother-layout.json", "/labdojo/examples/l5_hall_mother_layout.json"}:
            layout_file = WORKCELLS / "l5_biofoundry_hall" / "l5_hall_mother_layout.json"
            if layout_file.is_file():
                self.send_json(layout_file.read_bytes())
            else:
                self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        origin = self.headers.get("Origin")
        allowed = {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}
        if self.headers.get("Host") not in {url.removeprefix("http://") for url in allowed} or (origin and origin not in allowed):
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if self.world_panels is not None and path == "/api/world/select":
            self.send_world_panel_post()
            return
        prefix, _, action = self.path.rpartition("/")
        if prefix in self.demos and action in {"step", "reset"}:
            self.send_demo(prefix, action)
        else:
            self.send_error(404)


class PanelServer(ThreadingHTTPServer):
    # With kern.ipc.soqlimitcompat=1, macOS enforces socketserver's default backlog
    # of 5 and resets excess connections. Use kern.ipc.somaxconn (128).
    request_queue_size = 128


def build_formal_world_panel_registry(
    *,
    world_session=None,
    world_session_scenario=None,
    world_panel_socket=None,
    world_panel_token_file=None,
    world_session_id=None,
    world_panel_timeout_s=5.0,
    world_panel_layout=None,
    world_key=None,
    binding=None,
    unmapped_policy="report",
    require_carrier_model=True,
    require_two_family=True,
):
    """Build an explicit local read-only ``WorldPanelRegistry`` for one formal unified ``Session``.

    Supports either an in-process formal unified ``Session`` (via ``world_session`` or
    ``world_session_scenario``) or a separate local formal ``Session`` process connected over
    a 0600 Unix domain socket (via ``world_panel_socket`` + ``world_panel_token_file``).
    Returns ``(None, None, None)`` when no opt-in arguments are given, preserving the legacy
    default panel behavior where ``/api/world/*`` stays unmounted (404).
    """
    opt_in_supplied = any(
        arg is not None
        for arg in (
            world_session,
            world_session_scenario,
            world_panel_socket,
            world_panel_token_file,
            world_session_id,
            world_panel_layout,
            world_key,
            binding,
        )
    )
    if not opt_in_supplied:
        return None, None, None
    has_local = world_session is not None or world_session_scenario is not None
    has_remote = (
        world_panel_socket is not None
        or world_panel_token_file is not None
        or world_session_id is not None
    )
    if has_local and has_remote:
        raise PanelSlotMappingError(
            "InvalidPortSpec",
            "Specify either in-process world session opt-in or cross-process --world-panel-socket opt-in, not both",
        )
    if has_remote:
        if world_panel_socket is None or world_panel_token_file is None:
            raise PanelSlotMappingError(
                "MissingBinding",
                "Cross-process world panel opt-in requires both --world-panel-socket and --world-panel-token-file alongside --world-panel-layout",
            )
        if world_panel_layout is None:
            raise PanelSlotMappingError(
                "MissingBinding",
                "Cross-process world panel opt-in requires an explicit --world-panel-layout with deterministic slot mappings",
            )
        registry, resolved_key, _ = open_remote_formal_world_panel_session(
            world_panel_socket,
            world_panel_token_file,
            world_panel_layout,
            world_key=world_key,
            binding=binding,
            expected_session_id=world_session_id,
            timeout_s=world_panel_timeout_s,
            require_two_family=require_two_family,
            unmapped_policy=unmapped_policy,
            require_carrier_model=require_carrier_model,
        )
        return None, registry, resolved_key
    if world_session is not None and world_session_scenario is not None:
        raise PanelSlotMappingError(
            "InvalidPortSpec",
            "Specify either an existing world_session or world_session_scenario, not both",
        )
    if world_session is None and world_session_scenario is None:
        raise PanelSlotMappingError(
            "MissingBinding",
            "Formal world panel opt-in requires --world-session-scenario (or world_session) alongside --world-panel-layout",
        )
    if world_panel_layout is None:
        raise PanelSlotMappingError(
            "MissingBinding",
            "Formal world panel opt-in requires an explicit --world-panel-layout with deterministic slot mappings",
        )
    if world_session is not None:
        registry = WorldPanelRegistry()
        resolved_key, _ = register_formal_world_session(
            registry,
            world_session,
            world_panel_layout,
            world_key=world_key,
            binding=binding,
            activate=True,
            require_two_family=require_two_family,
            unmapped_policy=unmapped_policy,
            require_carrier_model=require_carrier_model,
        )
        return world_session, registry, resolved_key
    return open_formal_world_panel_session(
        world_session_scenario,
        world_panel_layout,
        world_key=world_key,
        binding=binding,
        require_two_family=require_two_family,
        unmapped_policy=unmapped_policy,
        require_carrier_model=require_carrier_model,
    )


def build_panel_argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--scenario", type=Path, default=ROOT / "examples" / "absorbance_reader.toml",
        help="Reader demo TOML (absorbance_reader.toml). For session files use labdojo serve --scenario.",
    )
    parser.add_argument("--layout", type=Path, default=DEFAULT_LAYOUT)
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW)
    parser.add_argument(
        "--world-session-scenario",
        type=Path,
        default=None,
        help="Explicit opt-in: on-disk formal two-family empty unified scenario TOML ([public].world = 'unified').",
    )
    parser.add_argument(
        "--world-panel-socket",
        type=Path,
        default=None,
        help="Explicit opt-in: 0600 Unix domain socket exposed by a separate local formal unified Session host.",
    )
    parser.add_argument(
        "--world-panel-token-file",
        type=Path,
        default=None,
        help="Explicit opt-in: 0600 bearer token file paired with --world-panel-socket.",
    )
    parser.add_argument(
        "--world-session-id",
        type=str,
        default=None,
        help="Optional expected formal Session ID pinned when connecting via --world-panel-socket.",
    )
    parser.add_argument(
        "--world-panel-layout",
        type=Path,
        default=None,
        help="Explicit opt-in: panel layout JSON with deterministic slot mappings and 3D port coordinates.",
    )
    parser.add_argument(
        "--world-key",
        type=str,
        default=None,
        help="Optional WorldPanelRegistry key when formal world opt-in arguments are supplied.",
    )
    return parser


def main(argv=None):
    parser = build_panel_argument_parser()
    args = parser.parse_args(argv)
    try:
        _, world_panels, _ = build_formal_world_panel_registry(
            world_session_scenario=args.world_session_scenario,
            world_panel_socket=args.world_panel_socket,
            world_panel_token_file=args.world_panel_token_file,
            world_session_id=args.world_session_id,
            world_panel_layout=args.world_panel_layout,
            world_key=args.world_key,
        )
    except PanelSlotMappingError as exc:
        parser.exit(2, f"World panel opt-in rejected [{exc.error_id}]: {exc}\n")
    try:
        server = make_panel_server(args, world_panels)
    except PanelInputError as error:
        parser.error(str(error))
    with server:
        print(f"Virtual lab panel at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def make_panel_server(args, world_panels=None):
    demos = {"/api": Demo(args.scenario), "/api/pipeline": WorkcellDemo(args.layout, args.workflow)}
    demos.update({f"/api/flex/{asset}": FlexDemo(asset) for asset in FLEX_DEMOS})
    with (ROOT / "instrument_assets.toml").open("rb") as catalog:
        instruments = tomllib.load(catalog)["instruments"]
    protein_assets = {asset: instruments[asset] for asset in PROTEIN_ASSETS if asset in instruments}
    demos.update({f"/api/protein/{asset}": ProteinDemo(asset, protein_assets) for asset in protein_assets})
    demos.update({"/api/protein-pipeline/fixed": ProteinPipelineDemo("fixed"),
                  "/api/protein-pipeline/agent": ProteinPipelineDemo("agent"),
                  "/api/protein-pipeline/review": ProteinPipelineDemo("agent", early_peak=True)})
    handler = partial(PanelHandler, demos=demos, world_panels=world_panels)
    return PanelServer(("127.0.0.1", args.port), handler)


if __name__ == "__main__":
    main()
