"""Load, validate and evaluate modular assembly manifests (TOML to normalized JSON and world transforms).

The manifest format, validation rules, coordinate conventions, track/stage interpolation, hold chains and
normalized JSON structure are specified in docs/design/assembly_format.md.
"""

import argparse
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
import json
from math import acos, cos, hypot, isfinite, pi, radians, sin
from pathlib import Path
import re
from struct import unpack_from
import sys
import tomllib
from types import MappingProxyType

from labdojo.paths import ROOT, WORKCELLS
from labdojo.tools.glb_compose import _matrix_to_trs, axis_angle, multiply

PANEL = ROOT / "panel"
MODEL_DIR = PANEL / "models"
# Shared models accepted for parts with license="chemlab".
CHEMLAB_MODELS = frozenset({
    "agilent_1260infinity.glb", "agilent_1290infinity.glb", "agilent_gc8890b.glb",
    "agilent_hplc1260.glb", "agilent_hs8697.glb", "agilent_hs8697_racks.glb",
    "antonpaar_monowave400.glb", "azenta_a4s.glb", "azenta_intellixcap_s1.glb", "binder_kbf115.glb",
    "biorad_cfxopus.glb", "biotage_extrahera.glb", "biotage_selekt.glb", "biotek_405ts.glb",
    "biotek_405ts_inspection.glb", "bmg_clariostarplus_robot_tray.glb", "buchi_lyovapor_l250.glb",
    "cem_libertyblue.glb", "cytiva_biacoret200.glb", "cytiva_ktaoligosynt.glb",
    "cytiva_nanoassemblrignite.glb", "elementar_varioel.glb", "eppendorf_5910ri.glb",
    "eppendorf_cellxpertc170i.glb", "genevac_mivac2.glb", "ika_ks4000.glb", "metrohm_omnis.glb",
    "mt_mp70.glb", "mt_quantos_q2.glb", "opentrons_flex.glb", "radleys_mya4.glb",
    "rigaku_miniflex600.glb", "sciex_pa800.glb", "shimadzu_icpms2030.glb", "shimadzu_tocl.glb",
    "surface_dvsresolution.glb", "syrris_asiadiscovery.glb", "ta_dsc2500.glb", "ta_tga5500.glb",
    "thermo_dionexintegrion.glb", "thermo_orbitrapexploris_vanquish.glb",
})
MODEL_CREDITS = {
    "ufactory": ("ufactory-xarm6", {"xarm6.glb"}),
    "pylabrobot": ("pylabrobot-pf400", {
        "pf400_standard.glb", "pf400_extended.glb", "pf400_z750.glb",
        "pf400_z1160.glb", "pf400_ext_z1160.glb",
    }),
}

ID_RE = re.compile(r"^[a-z0-9_]+$")
INSERT_RE = re.compile(r"^[A-Za-z0-9_]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
TOP_KEYS = frozenset({"schema_version", "id", "parts", "instances", "arrays", "tracks", "stages",
                      "holds", "timeline", "attribution", "inserts", "hide"})
LICENSES = frozenset({"chemlab", "pylabrobot", "ufactory", "project", "pending"})
UP_AXES = frozenset({"Y", "Z"})
PROCEDURAL_KINDS = frozenset({"box", "cylinder", "plate"})
CHANNELS = frozenset({"translate_x", "translate_y", "translate_z",
                      "rotate_x", "rotate_y", "rotate_z", "visible"})
INTERPS = frozenset({"linear", "smooth", "step"})
AXIS_VECTORS = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
Z_UP_QUAT = axis_angle((1.0, 0.0, 0.0), -pi / 2.0)
IDENTITY_4 = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


class AssemblyError(ValueError):
    """One or more validation errors in an assembly manifest."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def assembly_path(assembly_id):
    """Path to models/workcells/<id>/<id>.toml when `assembly_id` matches [a-z0-9_]+, else None."""
    if not isinstance(assembly_id, str) or not ID_RE.fullmatch(assembly_id):
        return None
    return WORKCELLS / assembly_id / f"{assembly_id}.toml"


def _validate_glb_doc(doc, name):
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: GLB JSON root must be an object")
    nodes = doc.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError(f"{name}: GLB JSON missing or invalid 'nodes'")
    scenes = doc.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError(f"{name}: GLB JSON missing or invalid 'scenes'")
    scene_idx = doc.get("scene", 0)
    if not _is_int(scene_idx) or not (0 <= scene_idx < len(scenes)):
        raise ValueError(f"{name}: GLB scene index {scene_idx!r} out of range")
    scene = scenes[scene_idx]
    if not isinstance(scene, dict):
        raise ValueError(f"{name}: GLB scene {scene_idx} must be an object")
    roots = scene.get("nodes", [])
    if not isinstance(roots, list) or any(not _is_int(r) or not (0 <= r < len(nodes)) for r in roots):
        raise ValueError(f"{name}: GLB scene {scene_idx} has invalid 'nodes'")
    for idx, gnode in enumerate(nodes):
        if not isinstance(gnode, dict):
            raise ValueError(f"{name}: GLB node {idx} must be an object")
        children = gnode.get("children", [])
        if not isinstance(children, list) or any(not _is_int(c) or not (0 <= c < len(nodes)) for c in children):
            raise ValueError(f"{name}: GLB node {idx} has invalid 'children'")
        if "matrix" in gnode:
            mat = gnode["matrix"]
            if not isinstance(mat, list) or len(mat) != 16 or not all(_is_num(v) for v in mat):
                raise ValueError(f"{name}: GLB node {idx} has invalid 'matrix'")
        for field, expected_len in (("translation", 3), ("rotation", 4), ("scale", 3)):
            if field in gnode:
                vec = gnode[field]
                if not isinstance(vec, list) or len(vec) != expected_len or not all(_is_num(v) for v in vec):
                    raise ValueError(f"{name}: GLB node {idx} has invalid {field!r}")
    state = [0] * len(nodes)

    def dfs(u):
        state[u] = 1
        for child in nodes[u].get("children", []):
            if state[child] == 1:
                raise ValueError(f"{name}: GLB node hierarchy contains a cycle")
            if state[child] == 0:
                dfs(child)
        state[u] = 2

    for i in range(len(nodes)):
        if state[i] == 0:
            dfs(i)


def _file_key(path):
    """Cache key (resolved path, inode, mtime_ns, ctime_ns, size): a replaced file gets a new inode, and any
    rename, write or utime bumps ctime, so same-size replacements with a restored mtime still miss the cache."""
    resolved = Path(path).resolve()
    st = resolved.stat()
    return resolved, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


@lru_cache(maxsize=256)
def _glb_doc_cached(resolved, *_stat_key):
    with resolved.open("rb") as source:
        header = source.read(20)
        if len(header) < 20:
            raise ValueError(f"{resolved.name}: truncated GLB header")
        magic, _, _ = unpack_from("<4sII", header, 0)
        if magic != b"glTF":
            raise ValueError(f"{resolved.name}: not a binary glTF")
        length, kind = unpack_from("<I4s", header, 12)
        if kind != b"JSON":
            raise ValueError(f"{resolved.name}: first chunk is not JSON")
        raw = source.read(length)
        if len(raw) < length:
            raise ValueError(f"{resolved.name}: truncated JSON chunk")
    doc = json.loads(raw.decode("utf-8"))
    _validate_glb_doc(doc, resolved.name)
    return doc


def glb_document(path):
    """Return the validated, cached GLB JSON document. Treat it as read-only."""
    return _glb_doc_cached(*_file_key(path))


@lru_cache(maxsize=256)
def _glb_reachable_nodes_cached(resolved, *stat_key):
    doc = _glb_doc_cached(resolved, *stat_key)
    glb_nodes = doc.get("nodes", [])
    scene_idx = doc.get("scene", 0)
    roots = doc["scenes"][scene_idx].get("nodes", [])
    reachable = {}

    def visit(gidx):
        gnode = glb_nodes[gidx]
        gname = gnode.get("name")
        if isinstance(gname, str):
            reachable.setdefault(gname, gnode)
        for child in gnode.get("children", []):
            visit(child)

    for r in roots:
        visit(r)
    return reachable


def _glb_reachable_nodes(path):
    return _glb_reachable_nodes_cached(*_file_key(path))


def glb_node_names(path):
    """Set of node names reachable from the default scene of a GLB file (cached by path, inode, mtime, ctime, size)."""
    return set(_glb_reachable_nodes(path))


def _is_num(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _vec3(value, label, problems, *, positive=False):
    if not isinstance(value, list) or len(value) != 3 or not all(_is_num(v) for v in value):
        problems.append(f"{label} 必须是长度 3 的有限数值列表")
        return None
    out = [float(v) for v in value]
    if positive and any(v <= 0.0 for v in out):
        problems.append(f"{label} 的每个分量必须大于 0")
        return None
    return out


def _check_unknown(mapping, allowed, label, problems):
    for key in mapping:
        if key not in allowed:
            problems.append(f"{label}: 未知字段 {key!r}")


def _validate_parts(raw_parts, problems):
    parts = {}
    part_paths = {}
    if not isinstance(raw_parts, dict):
        problems.append("parts 必须是表")
        return parts, part_paths
    panel_root = PANEL.resolve()
    model_root = MODEL_DIR.resolve()
    for name, spec in raw_parts.items():
        prefix = f"parts.{name}"
        if not isinstance(name, str) or not ID_RE.fullmatch(name):
            problems.append(f"{prefix}: 模块名不合法")
        if not isinstance(spec, dict):
            problems.append(f"{prefix}: 必须是表")
            continue
        kinds = [k for k in ("model", "procedural", "pending") if k in spec]
        if len(kinds) != 1:
            problems.append(f"{prefix}: model、procedural、pending 必须三选一")
            continue
        kind = kinds[0]
        up_axis = spec.get("up_axis", "Y")
        if up_axis not in UP_AXES:
            problems.append(f"{prefix}.up_axis: 必须是 'Y' 或 'Z'")
            up_axis = "Y"
        lic = spec.get("license")
        if lic not in LICENSES:
            problems.append(f"{prefix}.license: 缺失或非法（允许 chemlab、pylabrobot、ufactory、project、pending）")
        if kind == "model":
            _check_unknown(spec, {"model", "up_axis", "license"}, prefix, problems)
            if lic == "pending":
                problems.append(f"{prefix}.license: model 模块不能使用 pending 许可")
            rel = spec["model"]
            if not isinstance(rel, str) or not rel:
                problems.append(f"{prefix}.model: 必须是非空字符串")
                continue
            resolved = (PANEL / rel).resolve()
            if not resolved.is_relative_to(panel_root):
                problems.append(f"{prefix}.model: 模型路径越出 panel/ 目录 ({rel})")
            elif not resolved.is_file():
                problems.append(f"{prefix}.model: 文件不存在 ({rel})")
            else:
                try:
                    glb_node_names(resolved)
                except (OSError, ValueError, json.JSONDecodeError) as err:
                    problems.append(f"{prefix}.model: GLB 解析失败 ({err})")
                else:
                    part_paths[name] = resolved
            if lic == "chemlab":
                if resolved.parent != model_root or resolved.name not in CHEMLAB_MODELS:
                    problems.append(f"{prefix}.model: 未登记的 ChemLab 模型 ({rel})")
            elif lic in MODEL_CREDITS:
                source, names = MODEL_CREDITS[lic]
                if resolved.parent != model_root or resolved.name not in names:
                    problems.append(f"{prefix}.license: {rel} 不属于 {source}")
                if not (model_root / f"LICENSE-{source}").is_file():
                    problems.append(f"{prefix}.license: 缺少 panel/models/LICENSE-{source}")
            parts[name] = {"type": "model", "model": rel, "up_axis": up_axis, "license": lic}
        elif kind == "procedural":
            _check_unknown(spec, {"procedural", "up_axis", "license"}, prefix, problems)
            if lic in {"chemlab", "pylabrobot", "ufactory"}:
                problems.append(f"{prefix}.license: {lic} 许可只用于 model 模块")
            elif lic == "pending":
                problems.append(f"{prefix}.license: procedural 模块不能使用 pending 许可")
            proc = spec["procedural"]
            if not isinstance(proc, dict):
                problems.append(f"{prefix}.procedural: 必须是表")
                continue
            pkind = proc.get("kind")
            if pkind not in PROCEDURAL_KINDS:
                problems.append(f"{prefix}.procedural.kind: 未知类型 {pkind!r}")
                continue
            norm_proc = {"kind": pkind}
            if pkind == "box":
                _check_unknown(proc, {"kind", "size_m", "color"}, f"{prefix}.procedural", problems)
                size = _vec3(proc.get("size_m"), f"{prefix}.procedural.size_m", problems, positive=True)
                if size is not None:
                    norm_proc["size_m"] = size
            elif pkind == "cylinder":
                _check_unknown(proc, {"kind", "radius_m", "height_m", "color"}, f"{prefix}.procedural", problems)
                for field in ("radius_m", "height_m"):
                    val = proc.get(field)
                    if not _is_num(val) or val <= 0.0:
                        problems.append(f"{prefix}.procedural.{field}: 必须是正数")
                    else:
                        norm_proc[field] = float(val)
            else:
                _check_unknown(proc, {"kind", "color"}, f"{prefix}.procedural", problems)
            if "color" in proc:
                color = proc["color"]
                if not isinstance(color, str) or not COLOR_RE.fullmatch(color):
                    problems.append(f"{prefix}.procedural.color: 必须是 #rrggbb 颜色")
                else:
                    norm_proc["color"] = color
            parts[name] = {"type": "procedural", "procedural": norm_proc, "up_axis": up_axis, "license": lic}
        else:
            _check_unknown(spec, {"pending", "envelope_m", "up_axis", "license"}, prefix, problems)
            if spec["pending"] is not True:
                problems.append(f"{prefix}.pending: 必须为 true")
            if lic != "pending":
                problems.append(f"{prefix}.license: pending 模块必须写 license = 'pending'")
            env = _vec3(spec.get("envelope_m"), f"{prefix}.envelope_m", problems, positive=True)
            parts[name] = {"type": "pending", "envelope_m": env or [0.0, 0.0, 0.0], "up_axis": up_axis, "license": lic}
    return parts, part_paths


def _validate_instances(data, parts, problems):
    instances = []
    inst_part = {}
    parent_refs = []
    seen = set()
    raw_instances = data.get("instances", [])
    if not isinstance(raw_instances, list):
        problems.append("instances 必须是列表")
        raw_instances = []
    for idx, item in enumerate(raw_instances):
        label = f"instances[{idx}]"
        if not isinstance(item, dict):
            problems.append(f"{label}: 必须是表")
            continue
        _check_unknown(item, {"name", "part", "position_m", "yaw_deg", "parent"}, label, problems)
        name = item.get("name")
        if not isinstance(name, str) or not ID_RE.fullmatch(name):
            problems.append(f"{label}.name: 实例名不合法 ({name!r})")
        elif name in seen:
            problems.append(f"{label}.name: 实例名重复 ({name!r})")
        else:
            seen.add(name)
        part = item.get("part")
        if not isinstance(part, str) or part not in parts:
            problems.append(f"{label}.part: 引用的模块不存在 ({part!r})")
        pos = [0.0, 0.0, 0.0]
        if "position_m" in item:
            parsed = _vec3(item["position_m"], f"{label}.position_m", problems)
            if parsed is not None:
                pos = parsed
        yaw = item.get("yaw_deg", 0.0)
        if not _is_num(yaw):
            problems.append(f"{label}.yaw_deg: 必须是有限数值")
            yaw = 0.0
        else:
            yaw = float(yaw)
        batch = []
        if isinstance(name, str) and isinstance(part, str):
            batch.append({"name": name, "part": part, "position_m": pos, "yaw_deg": yaw, "parent": None})
            instances.extend(batch)
            inst_part.setdefault(name, part)
        if "parent" in item:
            parent_refs.append((label, item["parent"], batch))

    raw_arrays = data.get("arrays", [])
    if not isinstance(raw_arrays, list):
        problems.append("arrays 必须是列表")
        raw_arrays = []
    for idx, item in enumerate(raw_arrays):
        label = f"arrays[{idx}]"
        if not isinstance(item, dict):
            problems.append(f"{label}: 必须是表")
            continue
        _check_unknown(item, {"part", "name", "grid", "yaw_deg", "parent"}, label, problems)
        batch = []
        if "parent" in item:
            parent_refs.append((label, item["parent"], batch))
        base_name = item.get("name")
        if not isinstance(base_name, str) or not ID_RE.fullmatch(base_name):
            problems.append(f"{label}.name: 数组名不合法 ({base_name!r})")
        part = item.get("part")
        if not isinstance(part, str) or part not in parts:
            problems.append(f"{label}.part: 引用的模块不存在 ({part!r})")
        yaw = item.get("yaw_deg", 0.0)
        if not _is_num(yaw):
            problems.append(f"{label}.yaw_deg: 必须是有限数值")
            yaw = 0.0
        else:
            yaw = float(yaw)
        grid = item.get("grid")
        if not isinstance(grid, dict):
            problems.append(f"{label}.grid: 必须是表")
            continue
        _check_unknown(grid, {"cols", "rows", "pitch_m", "origin_m", "mask"}, f"{label}.grid", problems)
        cols = grid.get("cols")
        rows = grid.get("rows")
        pitch = grid.get("pitch_m")
        origin = _vec3(grid.get("origin_m"), f"{label}.grid.origin_m", problems)
        if not _is_int(cols) or cols <= 0:
            problems.append(f"{label}.grid.cols: 必须是正整数")
            cols = None
        if not _is_int(rows) or rows <= 0:
            problems.append(f"{label}.grid.rows: 必须是正整数")
            rows = None
        if not _is_num(pitch) or pitch <= 0.0:
            problems.append(f"{label}.grid.pitch_m: 必须是正数")
            pitch = None
        mask = grid.get("mask")
        mask_ok = True
        if mask is not None and rows is not None and cols is not None:
            if not isinstance(mask, list) or len(mask) != rows:
                problems.append(f"{label}.grid.mask: 行数必须等于 rows ({rows})")
                mask_ok = False
            else:
                for r, row in enumerate(mask):
                    if not isinstance(row, str) or len(row) != cols or any(ch not in "#." for ch in row):
                        problems.append(f"{label}.grid.mask[{r}]: 长度必须等于 cols ({cols}) 且只含 '#' 和 '.'")
                        mask_ok = False
        if (None in (cols, rows, pitch, origin) or not mask_ok
                or not isinstance(base_name, str) or not isinstance(part, str)):
            continue
        for r in range(rows):
            for c in range(cols):
                if mask is not None and mask[r][c] != "#":
                    continue
                name = f"{base_name}_{r}_{c}"
                if name in seen:
                    problems.append(f"{label}: 展开实例名重复 ({name!r})")
                    continue
                seen.add(name)
                pos = [origin[0] + c * float(pitch), origin[1], origin[2] + r * float(pitch)]
                batch.append({"name": name, "part": part, "position_m": pos, "yaw_deg": yaw, "parent": None})
                inst_part[name] = part
        instances.extend(batch)
    return instances, inst_part, parent_refs


def _resolve_ref(ref, label, inst_part, parts, part_paths, inserted, problems):
    if not isinstance(ref, str) or not ref:
        problems.append(f"{label}: 引用必须是非空字符串")
        return None, None
    if ":" in ref:
        inst, node = ref.split(":", 1)
        if not inst or not node or ":" in node:
            problems.append(f"{label}: 引用格式错误 ({ref!r})")
            return None, None
    else:
        inst, node = ref, None
    if inst not in inst_part:
        problems.append(f"{label}: 实例不存在 ({inst!r})")
        return None, None
    pname = inst_part[inst]
    part = parts.get(pname)
    if part is None:
        return inst, node
    ptype = part["type"]
    if ptype == "pending":
        problems.append(f"{label}: 不能引用 pending 模块 ({ref!r})")
    elif node is not None and node not in inserted.get(inst, ()):
        glb_path = part_paths.get(pname)
        if ptype == "procedural":
            problems.append(f"{label}: 程序部件不能带节点名 ({ref!r})")
        elif glb_path is not None and node not in glb_node_names(glb_path):
            problems.append(f"{label}: 节点 {node!r} 不存在于模型 {part['model']!r} 的默认场景中")
    return inst, node


def _validate_hide(raw_hide, inst_part, parts, part_paths, problems):
    hidden = set()
    hide = []
    if not isinstance(raw_hide, list):
        problems.append("hide 必须是列表")
        return hide, hidden
    for idx, ref in enumerate(raw_hide):
        label = f"hide[{idx}]"
        before = len(problems)
        inst, node = _resolve_ref(ref, label, inst_part, parts, part_paths, {}, problems)
        if len(problems) != before:
            continue
        part_name = inst_part[inst]
        if node is None:
            problems.append(f"{label}: 必须引用 model 模块的 GLB 节点 ({ref!r})")
            continue
        path = part_paths.get(part_name)
        if path is None:
            continue  # Invalid model already reported by _validate_parts.
        hide.append({"instance": inst, "node": node})
        reachable = _glb_reachable_nodes(path)
        nodes = glb_document(path)["nodes"]
        pending = [reachable[node]]
        while pending:
            gnode = pending.pop()
            name = gnode.get("name")
            if isinstance(name, str) and reachable.get(name) is gnode:
                hidden.add((inst, name))
            pending.extend(nodes[child] for child in gnode.get("children", []))
    return hide, hidden


def _validate_inserts(raw_inserts, inst_part, parts, part_paths, inserted, resolve, problems):
    if not isinstance(raw_inserts, list):
        problems.append("inserts 必须是列表")
        return []
    inserts = []
    for idx, item in enumerate(raw_inserts):
        label = f"inserts[{idx}]"
        if not isinstance(item, dict):
            problems.append(f"{label}: 必须是表")
            continue
        _check_unknown(item, {"target", "where", "names", "rotations", "translations"}, label, problems)
        inst, node = resolve(item.get("target"), f"{label}.target")
        part_name = inst_part.get(inst)
        if node in inserted.get(inst, ()) and parts[part_name]["type"] == "procedural":
            problems.append(f"{label}.target: 程序部件只能在实例组上插入")
        where = item.get("where")
        if where not in ("below", "above"):
            problems.append(f"{label}.where: 必须是 'below' 或 'above'")
        names = item.get("names")
        if not isinstance(names, list) or not names:
            problems.append(f"{label}.names: 必须是非空列表")
            names = []
        if where == "above" and len(names) != 1:
            problems.append(f"{label}.names: above 必须恰好提供一个名字")
        existing = inserted.setdefault(inst, set()) if inst is not None else set()
        path = part_paths.get(part_name)
        glb_names = glb_node_names(path) if path else ()
        valid_names = set()
        for name in names:
            if not isinstance(name, str) or not INSERT_RE.fullmatch(name):
                problems.append(f"{label}.names: 插入名不合法 ({name!r})")
                continue
            if name in existing or name in valid_names:
                problems.append(f"{label}.names: 插入名重复 ({name!r})")
            if name in glb_names:
                problems.append(f"{label}.names: 与 GLB 节点重名 ({name!r})")
            valid_names.add(name)
        existing.update(valid_names)
        rotations = item.get("rotations", {})
        normalized_rotations = {}
        if not isinstance(rotations, dict):
            problems.append(f"{label}.rotations: 必须是表")
            rotations = {}
        for name, quaternion in rotations.items():
            if name not in valid_names:
                problems.append(f"{label}.rotations: {name!r} 不在 names 中")
            if (not isinstance(quaternion, list) or len(quaternion) != 4
                    or not all(_is_num(value) for value in quaternion)
                    or abs(hypot(*quaternion) - 1.0) > 1e-6):
                problems.append(f"{label}.rotations.{name}: 必须是单位四元数 [x, y, z, w]")
            else:
                normalized_rotations[name] = [float(value) for value in quaternion]
        translations = item.get("translations", {})
        normalized_translations = {}
        if not isinstance(translations, dict):
            problems.append(f"{label}.translations: 必须是表")
            translations = {}
        for name, translation in translations.items():
            if name not in valid_names:
                problems.append(f"{label}.translations: {name!r} 不在 names 中")
            vector = _vec3(translation, f"{label}.translations.{name}", problems)
            if vector is not None:
                normalized_translations[name] = vector
        inserts.append({"instance": inst, "node": node, "where": where, "names": names,
                        "rotations": normalized_rotations, "translations": normalized_translations})
    return inserts


def _validate_parents(parent_refs, resolve, problems):
    parents = {}
    for label, target, batch in parent_refs:
        inst, node = resolve(target, f"{label}.parent")
        if inst is not None:
            for item in batch:
                item["parent"] = {"instance": inst, "node": node}
                parents[item["name"]] = inst
    # Inserted nodes belong to their instance even when they sit above its group.
    visited = set()
    for start in parents:
        path = {}
        current = start
        while current in parents and current not in visited:
            if current in path:
                cycle = list(path)[path[current]:] + [current]
                problems.append(f"parent 父子关系成环: {' -> '.join(cycle)}")
                break
            path[current] = len(path)
            current = parents[current]
        visited.update(path)
    return parents


def _check_trs_node(inst, node, label, inst_part, parts, part_paths, problems):
    if inst is None or node is None:
        return
    pname = inst_part.get(inst)
    part = parts.get(pname)
    if part is None or part["type"] != "model":
        return
    glb_path = part_paths.get(pname)
    if glb_path is None:
        return
    gnode = _glb_reachable_nodes(glb_path).get(node)
    if gnode is not None and "matrix" in gnode:
        try:
            _matrix_to_trs(gnode["matrix"])
        except ValueError as err:
            problems.append(f"{label}: 节点 {node!r} 的 matrix 不能分解为 TRS ({err})")


def _check_hold_cycles(holds, kind, problems, static_parents=None):
    key_field = "t" if kind == "loop" else "stage"
    by_plate = {}
    for hold in holds:
        plate = hold["plate"]
        inst = hold["instance"]
        hkey = hold[key_field]
        if isinstance(plate, str) and inst is not None and hkey is not None:
            by_plate.setdefault(plate, []).append((hkey, inst))
    for entries in by_plate.values():
        entries.sort(key=lambda item: item[0])

    def active_parent(plate, threshold):
        # No hold in force: the instance's declared parent (section 5.2), if any.
        entries = by_plate.get(plate)
        parent = (static_parents or {}).get(plate)
        if not entries:
            return parent
        for hkey, inst in entries:
            if hkey <= threshold:
                parent = inst
            else:
                break
        return parent

    for plate, entries in by_plate.items():
        for hkey, first_parent in entries:
            cur = first_parent
            seen = {plate}
            while cur is not None:
                if cur == plate:
                    problems.append(f"holds: 板 {plate!r} 在 {key_field}={hkey} 处的挂接形成环路")
                    break
                if cur in seen:
                    break
                seen.add(cur)
                cur = active_parent(cur, hkey)


def load(path):
    """Read and validate an assembly TOML manifest; return normalized JSON-ready dict or raise AssemblyError."""
    path = Path(path)
    try:
        with path.open("rb") as source:
            data = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as err:
        raise AssemblyError([f"{path.name}: 读取或解析 TOML 失败 ({err})"]) from err

    problems = []
    _check_unknown(data, TOP_KEYS, "manifest", problems)

    if not _is_int(data.get("schema_version")) or data.get("schema_version") != 1:
        problems.append(f"schema_version 必须为 1（当前为 {data.get('schema_version')!r}）")

    manifest_id = data.get("id")
    if not isinstance(manifest_id, str) or not ID_RE.fullmatch(manifest_id):
        problems.append(f"id 不合法 ({manifest_id!r})")
    elif manifest_id != path.stem:
        problems.append(f"id ({manifest_id!r}) 与文件名主干 ({path.stem!r}) 不一致")

    if "timeline" in data:
        kind = "loop"
        timeline = data["timeline"]
        if not isinstance(timeline, dict):
            problems.append("timeline 必须是表")
            period_s = None
        else:
            _check_unknown(timeline, {"period_s"}, "timeline", problems)
            raw_period = timeline.get("period_s")
            if not _is_num(raw_period) or raw_period <= 0.0:
                problems.append("timeline.period_s 必须是正数")
                period_s = None
            else:
                period_s = float(raw_period)
    else:
        kind = "stages"
        period_s = None

    attribution = data.get("attribution", {})
    if not isinstance(attribution, dict):
        problems.append("attribution 必须是表")
        attribution = {}

    parts, part_paths = _validate_parts(data.get("parts"), problems)
    instances, inst_part, parent_refs = _validate_instances(data, parts, problems)
    inserted = {}
    hide, hidden = _validate_hide(data.get("hide", []), inst_part, parts, part_paths, problems)

    def resolve(ref, label):
        inst, node = _resolve_ref(ref, label, inst_part, parts, part_paths, inserted, problems)
        if (inst, node) in hidden:
            problems.append(f"{label}: 不能引用被隐藏的节点 ({ref!r})")
        return inst, node

    inserts = _validate_inserts(data.get("inserts", []), inst_part, parts, part_paths, inserted, resolve, problems)
    static_parents = _validate_parents(parent_refs, resolve, problems)

    tracks = []
    track_labels = []
    if kind == "stages":
        if "tracks" in data:
            problems.append("stages 清单不能包含 tracks")
    else:
        raw_tracks = data.get("tracks", [])
        if not isinstance(raw_tracks, list):
            problems.append("tracks 必须是列表")
            raw_tracks = []
        for idx, item in enumerate(raw_tracks):
            label = f"tracks[{idx}]"
            if not isinstance(item, dict):
                problems.append(f"{label}: 必须是表")
                continue
            _check_unknown(item, {"target", "channel", "keys", "interp"}, label, problems)
            channel = item.get("channel")
            if channel not in CHANNELS:
                problems.append(f"{label}.channel: 未知 channel ({channel!r})")
            interp = item.get("interp", "linear")
            if interp not in INTERPS:
                problems.append(f"{label}.interp: 未知 interp ({interp!r})")
            inst, node = resolve(item.get("target"), f"{label}.target")
            _check_trs_node(inst, node, f"{label}.target", inst_part, parts, part_paths, problems)
            raw_keys = item.get("keys")
            norm_keys = []
            if not isinstance(raw_keys, list) or not raw_keys:
                problems.append(f"{label}.keys: 必须是非空关键帧列表")
            else:
                prev_t = None
                for k_idx, pair in enumerate(raw_keys):
                    if not isinstance(pair, list) or len(pair) != 2 or not (_is_num(pair[0]) and _is_num(pair[1])):
                        problems.append(f"{label}.keys[{k_idx}]: 必须是 [t, value] 数值对")
                        continue
                    kt, kv = float(pair[0]), float(pair[1])
                    if period_s is not None and (kt < 0.0 or kt > period_s):
                        problems.append(f"{label}.keys[{k_idx}]: 时刻 {kt} 超出 [0, {period_s}]")
                    if prev_t is not None and kt <= prev_t:
                        problems.append(f"{label}.keys[{k_idx}]: 时刻 {kt} 未严格递增（前一帧 {prev_t}）")
                    prev_t = kt
                    norm_keys.append([kt, kv])
            tracks.append({"instance": inst, "node": node, "channel": channel, "keys": norm_keys, "interp": interp})
            track_labels.append(label)

    stages = []
    stage_labels = []
    if kind == "loop":
        if "stages" in data:
            problems.append("loop 清单不能包含 stages")
    else:
        raw_stages = data.get("stages", [])
        if not isinstance(raw_stages, list):
            problems.append("stages 必须是列表")
            raw_stages = []
        seen_stage_nodes = set()
        for idx, item in enumerate(raw_stages):
            label = f"stages[{idx}]"
            if not isinstance(item, dict):
                problems.append(f"{label}: 必须是表")
                continue
            _check_unknown(item, {"target", "translation_m", "axis", "radians", "stage"}, label, problems)
            inst, node = resolve(item.get("target"), f"{label}.target")
            _check_trs_node(inst, node, f"{label}.target", inst_part, parts, part_paths, problems)
            if inst is not None:
                key = (inst, node)
                if key in seen_stage_nodes:
                    problems.append(f"{label}.target: 同一节点在 stages 中重复出现 ({item.get('target')!r})")
                else:
                    seen_stage_nodes.add(key)
            has_trans = "translation_m" in item
            has_rot = "axis" in item or "radians" in item
            trans = None
            axis = None
            rad = None
            if has_trans and has_rot:
                problems.append(f"{label}: translation_m 与 axis/radians 不能同时出现")
            elif not has_trans and not has_rot:
                problems.append(f"{label}: 必须提供 translation_m 或 axis + radians")
            elif has_trans:
                trans = _vec3(item["translation_m"], f"{label}.translation_m", problems)
            else:
                if "axis" not in item or "radians" not in item:
                    problems.append(f"{label}: axis 与 radians 必须同时提供")
                if "axis" in item:
                    axis = _vec3(item["axis"], f"{label}.axis", problems)
                    if axis is not None and hypot(*axis) == 0.0:
                        problems.append(f"{label}.axis: 旋转轴不能为零向量")
                if "radians" in item:
                    if not _is_num(item["radians"]):
                        problems.append(f"{label}.radians: 必须是有限数值")
                    else:
                        rad = float(item["radians"])
                        if abs(rad) > pi:
                            problems.append(f"{label}.radians: 绝对值不能超过 π ({rad})")
            st = item.get("stage", 0)
            if not _is_int(st) or st < 0:
                problems.append(f"{label}.stage: 必须是 >= 0 的整数")
                st = 0
            stages.append({"instance": inst, "node": node, "translation_m": trans,
                           "axis": axis, "radians": rad, "stage": st})
            stage_labels.append(label)

    holds = []
    raw_holds = data.get("holds", [])
    if not isinstance(raw_holds, list):
        problems.append("holds 必须是列表")
        raw_holds = []
    seen_holds = set()
    for idx, item in enumerate(raw_holds):
        label = f"holds[{idx}]"
        if not isinstance(item, dict):
            problems.append(f"{label}: 必须是表")
            continue
        allowed = {"plate", "t", "parent"} if kind == "loop" else {"plate", "stage", "parent"}
        _check_unknown(item, allowed, label, problems)
        plate = item.get("plate")
        if not isinstance(plate, str) or ":" in plate or plate not in inst_part:
            problems.append(f"{label}.plate: 必须是已定义的实例名 ({plate!r})")
        else:
            ppart = parts.get(inst_part[plate])
            if ppart is not None and ppart["type"] == "pending":
                problems.append(f"{label}.plate: pending 模块不能作为 plate ({plate!r})")
        inst, node = resolve(item.get("parent"), f"{label}.parent")
        ht = None
        hstage = None
        if kind == "loop":
            if "t" not in item or not _is_num(item["t"]):
                problems.append(f"{label}.t: loop 清单的 holds 必须提供数值 t")
            else:
                ht = float(item["t"])
                if period_s is not None and (ht < 0.0 or ht >= period_s):
                    problems.append(f"{label}.t: 时刻 {ht} 必须满足 0 <= t < {period_s}")
        else:
            if "stage" not in item or not _is_int(item["stage"]) or item["stage"] < 0:
                problems.append(f"{label}.stage: stages 清单的 holds 必须提供 >= 0 的整数 stage")
            else:
                hstage = item["stage"]
        hkey = ht if kind == "loop" else hstage
        if isinstance(plate, str) and hkey is not None:
            pair = (plate, hkey)
            if pair in seen_holds:
                problems.append(f"{label}: 同一块板 {plate!r} 在 {hkey} 处有重复挂接")
            else:
                seen_holds.add(pair)
        holds.append({"plate": plate, "t": ht, "stage": hstage, "instance": inst, "node": node})

    _check_hold_cycles(holds, kind, problems, static_parents)

    held_plates = {h["plate"] for h in holds if isinstance(h["plate"], str)}
    for label, tr in zip(track_labels, tracks):
        if tr["node"] is None and tr["instance"] in held_plates:
            problems.append(f"{label}.target: 被 holds 挂接的板 {tr['instance']!r} 的实例组不能作为 track 目标")
    for label, st in zip(stage_labels, stages):
        if st["node"] is None and st["instance"] in held_plates:
            problems.append(f"{label}.target: 被 holds 挂接的板 {st['instance']!r} 的实例组不能作为 stages 目标")

    if problems:
        raise AssemblyError(problems)

    holds.sort(key=lambda h: (h["plate"], h["t"] if kind == "loop" else h["stage"]))
    return {
        "schema_version": 1,
        "id": manifest_id,
        "kind": kind,
        "period_s": period_s,
        "parts": parts,
        "instances": instances,
        "inserts": inserts,
        "hide": hide,
        "tracks": tracks,
        "stages": stages,
        "holds": holds,
        "attribution": attribution,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate the bundled assembly manifests and their model files.")
    parser.add_argument("--check", action="store_true", required=True)
    parser.parse_args(argv)
    paths = sorted(p for p in WORKCELLS.glob("*/*.toml") if p.stem == p.parent.name)
    if not paths:
        parser.error("No assembly manifests found")
    try:
        for path in paths:
            load(path)
    except (OSError, ValueError) as err:
        print(err, file=sys.stderr)
        return 1
    print(f"OK: {len(paths)} assemblies validated")
    return 0


# ---------------------------------------------------------------- 4x4 matrix & quaternion math

def mat4_mul(a, b):
    """Multiply two row-major 4x4 matrices."""
    return [
        [a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c] + a[r][3] * b[3][c] for c in range(4)]
        for r in range(4)
    ]


def mat4_inv(m):
    """Inverse of an affine 4x4 matrix (bottom row [0, 0, 0, 1])."""
    a00, a01, a02, tx = m[0]
    a10, a11, a12, ty = m[1]
    a20, a21, a22, tz = m[2]
    c00 = a11 * a22 - a12 * a21
    c01 = a12 * a20 - a10 * a22
    c02 = a10 * a21 - a11 * a20
    det = a00 * c00 + a01 * c01 + a02 * c02
    if abs(det) < 1e-18:
        raise ValueError("singular transform matrix")
    inv_det = 1.0 / det
    r00, r01, r02 = c00 * inv_det, (a02 * a21 - a01 * a22) * inv_det, (a01 * a12 - a02 * a11) * inv_det
    r10, r11, r12 = c01 * inv_det, (a00 * a22 - a02 * a20) * inv_det, (a02 * a10 - a00 * a12) * inv_det
    r20, r21, r22 = c02 * inv_det, (a01 * a20 - a00 * a21) * inv_det, (a00 * a11 - a01 * a10) * inv_det
    return [
        [r00, r01, r02, -(r00 * tx + r01 * ty + r02 * tz)],
        [r10, r11, r12, -(r10 * tx + r11 * ty + r12 * tz)],
        [r20, r21, r22, -(r20 * tx + r21 * ty + r22 * tz)],
        [0.0, 0.0, 0.0, 1.0],
    ]


def trs_to_mat4(t, q, s=(1.0, 1.0, 1.0)):
    """Build a row-major 4x4 matrix from translation, an XYZW quaternion and scale."""
    x, y, z, w = q
    sx, sy, sz = s
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [
        [(1.0 - 2.0 * (yy + zz)) * sx, 2.0 * (xy - wz) * sy, 2.0 * (xz + wy) * sz, float(t[0])],
        [2.0 * (xy + wz) * sx, (1.0 - 2.0 * (xx + zz)) * sy, 2.0 * (yz - wx) * sz, float(t[1])],
        [2.0 * (xz - wy) * sx, 2.0 * (yz + wx) * sy, (1.0 - 2.0 * (xx + yy)) * sz, float(t[2])],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _quat_slerp(q0, q1, u):
    if u <= 0.0:
        return q0
    if u >= 1.0:
        return q1
    dot = sum(a * b for a, b in zip(q0, q1))
    if dot < 0.0:
        q1 = tuple(-v for v in q1)
        dot = -dot
    if dot > 0.999999:
        out = tuple(a + (b - a) * u for a, b in zip(q0, q1))
        norm = hypot(*out)
        return tuple(v / norm for v in out)
    theta = acos(min(1.0, dot))
    sin_t = sin(theta)
    w0 = sin((1.0 - u) * theta) / sin_t
    w1 = sin(u * theta) / sin_t
    return tuple(a * w0 + b * w1 for a, b in zip(q0, q1))


def sample_track(keys, interp, tau):
    """Interpolate sorted (time, value) keys at tau seconds, clamping at the endpoints.

    Evaluator loop states supply tau in [0, period_s).
    """
    if tau <= keys[0][0]:
        return keys[0][1]
    if tau >= keys[-1][0]:
        return keys[-1][1]
    idx = 1
    while keys[idx][0] <= tau:
        idx += 1
    t0, v0 = keys[idx - 1]
    t1, v1 = keys[idx]
    if interp == "step":
        return v0
    u = (tau - t0) / (t1 - t0)
    if interp == "smooth":
        u = u * u * (3.0 - 2.0 * u)
    return v0 + (v1 - v0) * u


def target_name(instance, node):
    return f"{instance}:{node}" if node is not None else instance


@dataclass(frozen=True, slots=True)
class EvaluationState:
    """Reusable time or stage pose, created by Evaluator.state for one evaluator.

    For loops, time is reduced modulo period_s and expressed in seconds in [0, period_s).
    For staged assemblies, time is None.
    """

    time: float | None
    _fractions: Mapping[int, float] | None
    _hold_threshold: float


_REST_STATE = EvaluationState(None, None, float("-inf"))


class Evaluator:
    """Stateless world-transform evaluator for a normalized assembly manifest."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.kind = manifest["kind"]
        self.period_s = manifest["period_s"]
        self._nodes = {}
        self._name_to_id = {}
        self._model_ids = {}
        self._orient_ids = {}
        self._build_tree()
        self._hidden_ids = {
            self._resolve_id(item["instance"], item["node"])
            for item in manifest.get("hide", [])
        }
        self._tracks_by_node = {}
        for tr in manifest["tracks"]:
            nid = self._resolve_id(tr["instance"], tr["node"])
            self._ensure_trs(nid)
            self._tracks_by_node.setdefault(nid, []).append(tr)
        self._stage_by_node = {}
        self._stage_targets = {}
        for st in manifest["stages"]:
            nid = self._resolve_id(st["instance"], st["node"])
            self._ensure_trs(nid)
            self._stage_by_node[nid] = st
            self._stage_targets[target_name(st["instance"], st["node"])] = nid
        self._rest_local = {nid: self.local_by_id(nid, _REST_STATE) for nid in self._nodes}
        self._static_world = self._static_worlds()
        self._holds = {}
        self._hold_keys = {}
        self._compute_holds()
        self._cached_pose = lru_cache(maxsize=8)(self._pose_worlds)

    def _add_node(self, parent, *, t=(0.0, 0.0, 0.0), q=(0.0, 0.0, 0.0, 1.0), s=(1.0, 1.0, 1.0),
                  matrix=None):
        nid = len(self._nodes)
        self._nodes[nid] = {"parent": parent, "t": t, "q": q, "s": s, "matrix": matrix}
        return nid

    def _ensure_trs(self, nid):
        node = self._nodes[nid]
        if node["matrix"] is not None:
            trs = _matrix_to_trs(node["matrix"])
            node["t"] = tuple(trs.get("translation", (0.0, 0.0, 0.0)))
            node["q"] = tuple(trs.get("rotation", (0.0, 0.0, 0.0, 1.0)))
            node["s"] = tuple(trs.get("scale", (1.0, 1.0, 1.0)))
            node["matrix"] = None

    def _build_tree(self):
        parts = self.manifest["parts"]
        entry_roots = {}
        for inst in self.manifest["instances"]:
            iname = inst["name"]
            part = parts[inst["part"]]
            inst_id = self._add_node(
                None,
                t=tuple(inst["position_m"]),
                q=axis_angle((0.0, 1.0, 0.0), radians(inst["yaw_deg"])),
            )
            entry_roots[iname] = inst_id
            self._name_to_id[(iname, None)] = inst_id
            orient_q = Z_UP_QUAT if part["up_axis"] == "Z" else (0.0, 0.0, 0.0, 1.0)
            orient_id = self._orient_ids[iname] = self._add_node(inst_id, q=orient_q)
            self._model_ids[iname] = {}
            if part["type"] != "model":
                continue
            self._add_model(iname, orient_id, glb_document((PANEL / part["model"]).resolve()))

        for insert in self.manifest.get("inserts", []):
            iname = insert["instance"]
            target = self._resolve_id(iname, insert["node"])
            above = insert["where"] == "above"
            parent = self._nodes[target]["parent"] if above else target
            children = [target] if above else [
                nid for nid, node in self._nodes.items() if node["parent"] == target
            ]
            translations = insert.get("translations", {})
            for name in insert["names"]:
                rotation = insert["rotations"].get(name, (0.0, 0.0, 0.0, 1.0))
                norm = hypot(*rotation)
                translation = translations.get(name, (0.0, 0.0, 0.0))
                nid = self._add_node(parent, t=tuple(translation), q=tuple(value / norm for value in rotation))
                self._name_to_id[(iname, name)] = nid
                parent = nid
            for child in children:
                self._nodes[child]["parent"] = parent
            if above and target == entry_roots[iname]:
                entry_roots[iname] = parent

        for inst in self.manifest["instances"]:
            ref = inst.get("parent")
            if ref is not None:
                self._nodes[entry_roots[inst["name"]]]["parent"] = self._resolve_id(ref["instance"], ref["node"])

    def _add_model(self, instance, orientation, doc):
        glb_nodes = doc.get("nodes", [])
        scenes = doc.get("scenes", [])
        roots = scenes[doc.get("scene", 0)].get("nodes", []) if scenes else []
        created = self._model_ids[instance]

        def add(index, parent):
            node = glb_nodes[index]
            nid = created[index] = self._add_node(
                parent,
                t=tuple(node.get("translation", (0.0, 0.0, 0.0))),
                q=tuple(node.get("rotation", (0.0, 0.0, 0.0, 1.0))),
                s=tuple(node.get("scale", (1.0, 1.0, 1.0))),
                matrix=node.get("matrix"),
            )
            name = node.get("name")
            if isinstance(name, str):
                self._name_to_id.setdefault((instance, name), nid)
            for child in node.get("children", []):
                add(child, nid)
            return nid

        for root in roots:
            add(root, orientation)

    def _resolve_id(self, instance, node):
        key = (instance, node)
        if key not in self._name_to_id:
            target = target_name(instance, node)
            raise KeyError(f"unknown target: {target}")
        return self._name_to_id[key]

    def node_id(self, target):
        """Resolve an instance or instance:node target to an id for this evaluator."""
        if ":" in target:
            inst, node = target.split(":", 1)
            return self._resolve_id(inst, node)
        return self._resolve_id(target, None)

    def target_ids(self):
        """Return a snapshot mapping all named targets to node ids."""
        return {target_name(*ref): nid for ref, nid in self._name_to_id.items()}

    def model_node_ids(self, instance):
        """Map default-scene GLB node indices to ids for an instance, including unnamed nodes."""
        return MappingProxyType(self._model_ids[instance])

    def orientation_id(self, instance):
        """Return the id of the instance's up-axis conversion node."""
        return self._orient_ids[instance]

    def parent_id(self, nid):
        """Return the declared parent id before applying holds, or None for a root."""
        return self._nodes[nid]["parent"]

    def node_ids(self):
        """Return all node ids in allocation order, including unnamed and synthetic nodes."""
        return range(len(self._nodes))

    def tracked_node_ids(self):
        """Return node ids with loop tracks, in manifest track order."""
        return tuple(self._tracks_by_node)

    def node_tracks(self, nid):
        """Return the node's normalized loop tracks in manifest order. Treat them as read-only."""
        return tuple(self._tracks_by_node.get(nid, ()))

    def rest_trs(self, nid):
        """Return the unanimated translation, XYZW quaternion and scale of a TRS node.

        Nodes stored as an undecomposed matrix raise ValueError.
        """
        node = self._nodes[nid]
        if node["matrix"] is not None:
            raise ValueError(f"node {nid} is stored as a matrix")
        return node["t"], node["q"], node["s"]

    def hold_entries(self, nid):
        """Return sorted (time or stage, parent id, offset matrix) entries. Treat offsets as read-only."""
        return tuple(self._holds.get(nid, ()))

    def _tau(self, t):
        tau = float(t) % self.period_s
        return 0.0 if tau >= self.period_s else tau

    def _static_worlds(self):
        # A precomputed world matrix can only depend on other static nodes.
        held = {self._resolve_id(hold["plate"], None) for hold in self.manifest["holds"]}
        worlds = {}
        for nid, node in self._nodes.items():
            if nid in held or nid in self._stage_by_node or any(
                track["channel"] != "visible" for track in self._tracks_by_node.get(nid, ())
            ):
                continue
            parent = node["parent"]
            if parent is not None and parent not in worlds:
                continue
            local = self._rest_local[nid]
            world = local if parent is None else mat4_mul(worlds[parent], local)
            worlds[nid] = tuple(tuple(row) for row in world)
        return worlds

    def _compute_holds(self):
        ordered = sorted(
            self.manifest["holds"],
            key=lambda h: h["t"] if self.kind == "loop" else h["stage"],
        )
        for hold in ordered:
            key = hold["t"] if self.kind == "loop" else hold["stage"]
            plate_id = self._resolve_id(hold["plate"], None)
            parent_id = self._resolve_id(hold["instance"], hold["node"])
            if self.kind == "loop":
                tau = self._tau(key)
                state = EvaluationState(tau, None, tau)
            else:
                state = self._stage_state(key, 0.0)
            cache = {}
            plate_w = self.world_by_id(plate_id, state, cache)
            parent_w = self.world_by_id(parent_id, state, cache)
            offset = mat4_mul(mat4_inv(parent_w), plate_w)
            self._holds.setdefault(plate_id, []).append((key, parent_id, offset))
            self._hold_keys.setdefault(plate_id, []).append(key)

    def _stage_state(self, k, u):
        fractions = {nid: 1.0 if st["stage"] < k else u if st["stage"] == k else 0.0
                     for nid, st in self._stage_by_node.items()}
        return EvaluationState(None, MappingProxyType(fractions), k)

    def local_by_id(self, nid, state):
        """Return the row-major local matrix relative to the declared parent, before applying holds."""
        tau, fractions = state.time, state._fractions
        node = self._nodes[nid]
        if node["matrix"] is not None:
            vals = node["matrix"]
            return [[vals[c * 4 + r] for c in range(4)] for r in range(4)]
        tx, ty, tz = node["t"]
        q = node["q"]
        s = node["s"]
        if tau is not None and nid in self._tracks_by_node:
            for tr in self._tracks_by_node[nid]:
                ch = tr["channel"]
                if ch == "visible":
                    continue
                val = sample_track(tr["keys"], tr["interp"], tau)
                if ch == "translate_x":
                    tx += val
                elif ch == "translate_y":
                    ty += val
                elif ch == "translate_z":
                    tz += val
                else:
                    q = multiply(q, axis_angle(AXIS_VECTORS[ch[-1]], val))
        elif fractions is not None and nid in self._stage_by_node:
            st = self._stage_by_node[nid]
            frac = fractions[nid]
            if st["translation_m"] is not None:
                dx, dy, dz = st["translation_m"]
                tx += dx * frac
                ty += dy * frac
                tz += dz * frac
            elif st["axis"] is not None:
                q_open = multiply(q, axis_angle(st["axis"], st["radians"]))
                q = _quat_slerp(q, q_open, frac)
        return trs_to_mat4((tx, ty, tz), q, s)

    def hold_by_id(self, nid, state):
        """Return the active (parent id, offset matrix), or None. Treat the offset as read-only."""
        keys = self._hold_keys.get(nid)
        if not keys:
            return None
        index = bisect_right(keys, state._hold_threshold) - 1
        if index >= 0:
            _, parent_id, offset = self._holds[nid][index]
            return parent_id, offset
        return None

    def world_by_id(self, nid, state, cache=None):
        """Return a row-major world matrix in metres, following any active holds.

        Static matrices are tuples of tuples shared across states. Treat all matrices as
        read-only. An optional dict caches intermediate matrices and may be shared across
        calls for the same evaluator and state.
        """
        static = self._static_world.get(nid)
        if static is not None:
            return static
        if cache is None:
            cache = {}
        elif nid in cache:
            return cache[nid]
        hold = self.hold_by_id(nid, state)
        if hold is not None:
            parent_id, offset = hold
            out = mat4_mul(self.world_by_id(parent_id, state, cache), offset)
        else:
            animated = nid in self._tracks_by_node if state.time is not None else nid in self._stage_by_node
            local = self.local_by_id(nid, state) if animated else self._rest_local[nid]
            parent = self._nodes[nid]["parent"]
            out = local if parent is None else mat4_mul(
                self.world_by_id(parent, state, cache), local,
            )
        cache[nid] = out
        return out

    def _pose_key(self, pose):
        if not isinstance(pose, Mapping):
            raise ValueError("pose 必须是 target 到比例的映射")
        for target, fraction in pose.items():
            if target not in self._stage_targets:
                raise ValueError(f"pose: 未知 stages target {target!r}")
            if not _is_num(fraction) or not 0 <= fraction <= 1:
                raise ValueError(f"pose: {target!r} 的比例必须在 [0, 1] 内")
        return tuple(pose.get(target, 0.0) for target in self._stage_targets)

    def _pose_threshold(self, values):
        # A hold is active when no stage strictly below it is incomplete.
        return min(
            (self._stage_by_node[nid]["stage"]
             for nid, value in zip(self._stage_targets.values(), values) if value != 1),
            default=float("inf"),
        )

    def _pose_state(self, values):
        fractions = MappingProxyType(dict(zip(self._stage_targets.values(), values)))
        return EvaluationState(None, fractions, self._pose_threshold(values))

    def _pose_worlds(self, values):
        state = self._pose_state(values)
        worlds = {}
        for nid in self._nodes:
            worlds[nid] = self.world_by_id(nid, state, worlds)
        return worlds

    def _parse_stage(self, stage):
        if not isinstance(stage, (tuple, list)) or len(stage) != 2:
            raise ValueError(f"stage 必须是长度为 2 的 (k, u)（收到 {stage!r}）")
        k, u = stage
        if not _is_int(k):
            raise ValueError(f"stage 的 k 必须是整数（收到 {k!r}）")
        if not _is_num(u) or not (0.0 <= float(u) <= 1.0):
            raise ValueError(f"stage 的 u 必须在 [0, 1] 内且有限（收到 {u!r}）")
        return k, float(u)

    def _node_visible(self, nid, tau):
        if nid in self._hidden_ids:
            return False
        vis = True
        if tau is not None and nid in self._tracks_by_node:
            for tr in self._tracks_by_node[nid]:
                if tr["channel"] == "visible":
                    vis = sample_track(tr["keys"], tr["interp"], tau) >= 0.5
        return vis

    def visible_by_id(self, nid, state):
        """Return effective visibility along the active hold and parent chain."""
        cur = nid
        while cur is not None:
            if not self._node_visible(cur, state.time):
                return False
            hold = self.hold_by_id(cur, state)
            cur = hold[0] if hold is not None else self._nodes[cur]["parent"]
        return True

    def state(self, *, t=None, stage=None, pose=None):
        """Prepare a loop time, a (stage number, fraction), or a mapping of stage targets to fractions."""
        if pose is not None:
            self._require_pose(t, stage)
            return self._pose_state(self._pose_key(pose))
        if self.kind == "loop":
            if t is None or stage is not None:
                raise ValueError("loop 清单需要传 t 且不能传 stage")
            if not _is_num(t):
                raise ValueError(f"t 必须是有限数值（收到 {t!r}）")
            tau = self._tau(t)
            return EvaluationState(tau, None, tau)
        if stage is None or t is not None:
            raise ValueError("stages 清单需要传 stage=(k, u) 或 pose，且不能传 t")
        return self._stage_state(*self._parse_stage(stage))

    def _require_pose(self, t, stage):
        if self.kind != "stages" or t is not None or stage is not None:
            raise ValueError("pose 仅用于 stages 清单，且不能与 t 或 stage 同用")

    def visible(self, target, *, t=None, stage=None, pose=None):
        """Effective visibility (bool) of 'instance' or 'instance:node', propagated along the active parent chain."""
        if pose is not None:
            self._require_pose(t, stage)
            nid = self.node_id(target)
            state = self._pose_state(self._pose_key(pose))
        else:
            state = self.state(t=t, stage=stage)
            nid = self.node_id(target)
        return self.visible_by_id(nid, state)

    def world(self, target, *, t=None, stage=None, pose=None):
        """4x4 row-major world matrix (panel coords, Y up, metres) of 'instance' or 'instance:node'."""
        if pose is not None:
            self._require_pose(t, stage)
            nid = self.node_id(target)
            matrix = self._cached_pose(self._pose_key(pose))[nid]
        else:
            state = self.state(t=t, stage=stage)
            matrix = self.world_by_id(self.node_id(target), state)
        return [list(row) for row in matrix]


if __name__ == "__main__":
    raise SystemExit(main())
