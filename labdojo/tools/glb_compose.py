"""Embed unchanged GLB documents in a project-generated model (build_models.Model) and add staging nodes.

The transport display assets used to be composed this way. They are assembly manifests now (tools/assembly.py):
embed() serves the in-memory composition of tests/transport_geometry.AssemblyScene, and the generators and
tools/assembly.py use its matrix helpers. The source files on disk are never written. What changes in the composed
copy, and only there:

  - the source scene is placed under one wrapper node with its own position and turn (Z-up sources are turned to the
    Y-up frame of the project generators, as the panel does for up_axis = "Z");
  - node ``matrix`` transforms are written as translation, rotation and scale (same transform);
  - nodes listed in ``detach`` are taken out of the scene (for example a sample plate the source model carries); their
    data stays in the file, unreferenced by the scene;
  - empty nodes may be inserted below or above a source node (insert_below, insert_above) so that a demonstration can
    move it in several steps; the source node keeps its own transform.

Meshes, materials, textures and buffer bytes are copied as they are.
"""

from copy import deepcopy
import json
from math import cos, radians, sin, sqrt
from pathlib import Path
from struct import unpack_from


def read(path):
    """(document, binary chunk padded to 4 bytes) of a GLB file."""
    raw = Path(path).read_bytes()
    length, = unpack_from("<I", raw, 12)
    doc = json.loads(raw[20:20 + length])
    offset = 20 + length
    binary = b""
    if offset < len(raw):
        size, = unpack_from("<I", raw, offset)
        binary = raw[offset + 8:offset + 8 + size]
    return doc, binary + b"\0" * (-len(binary) % 4)


def multiply(a, b):
    """Quaternion product a * b, (x, y, z, w)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def axis_angle(axis, angle):
    norm = sqrt(sum(value * value for value in axis))
    return (*(value / norm * sin(angle / 2) for value in axis), cos(angle / 2))


Z_UP = axis_angle((1, 0, 0), -radians(90))  # Z-up source frame to Y-up, as panel/scene.js turns up_axis = "Z"


def _matrix_to_trs(values):
    """translation / rotation / scale of a column-major 4 x 4 matrix (rotation omitted when identity). A mirror
    (determinant not above zero), shear or a projective row cannot be written as TRS: ValueError."""
    m = [[values[column * 4 + row] for column in range(4)] for row in range(4)]
    if max(abs(m[3][0]), abs(m[3][1]), abs(m[3][2]), abs(m[3][3] - 1)) > 1e-9:
        raise ValueError("matrix with a projective row")
    out = {"translation": [m[0][3], m[1][3], m[2][3]]}
    determinant = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                   + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    if determinant <= 0:
        raise ValueError(f"matrix with determinant {determinant:.3g} (mirror or degenerate) cannot be written as TRS")
    scale = [sqrt(sum(m[row][column] ** 2 for row in range(3))) for column in range(3)]
    r = [[m[row][column] / scale[column] for column in range(3)] for row in range(3)]
    for i in range(3):
        for j in range(i + 1, 3):
            if abs(sum(r[k][i] * r[k][j] for k in range(3))) > 1e-6:
                raise ValueError("matrix with shear cannot be written as TRS")
    trace = r[0][0] + r[1][1] + r[2][2]
    if trace > 0:
        s = sqrt(trace + 1) * 2
        q = ((r[2][1] - r[1][2]) / s, (r[0][2] - r[2][0]) / s, (r[1][0] - r[0][1]) / s, s / 4)
    elif r[0][0] > r[1][1] and r[0][0] > r[2][2]:
        s = sqrt(1 + r[0][0] - r[1][1] - r[2][2]) * 2
        q = (s / 4, (r[0][1] + r[1][0]) / s, (r[0][2] + r[2][0]) / s, (r[2][1] - r[1][2]) / s)
    elif r[1][1] > r[2][2]:
        s = sqrt(1 + r[1][1] - r[0][0] - r[2][2]) * 2
        q = ((r[0][1] + r[1][0]) / s, s / 4, (r[1][2] + r[2][1]) / s, (r[0][2] - r[2][0]) / s)
    else:
        s = sqrt(1 + r[2][2] - r[0][0] - r[1][1]) * 2
        q = ((r[0][2] + r[2][0]) / s, (r[1][2] + r[2][1]) / s, s / 4, (r[1][0] - r[0][1]) / s)
    if max(abs(q[0]), abs(q[1]), abs(q[2])) > 1e-12:
        out["rotation"] = list(q)
    if max(abs(value - 1) for value in scale) > 1e-12:
        out["scale"] = scale
    return out


def _remap_textures(value, offset):
    """Texture references (``{"index": n, ...}`` under a ``...Texture`` key) shifted by `offset`, recursively."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key.endswith("Texture") and isinstance(item, dict) and "index" in item:
                item = {**item, "index": item["index"] + offset}
            out[key] = _remap_textures(item, offset)
        return out
    if isinstance(value, list):
        return [_remap_textures(item, offset) for item in value]
    return value


SUPPORTED_MATERIAL_EXTENSIONS = frozenset({"KHR_materials_specular"})


def _check_supported(doc, path):
    """The copy below handles plain meshes, materials (plus SUPPORTED_MATERIAL_EXTENSIONS) and embedded textures only:
    refuse anything else by name."""
    problems = [key for key in ("extensionsRequired", "skins", "animations", "cameras") if doc.get(key)]
    if any(ext not in SUPPORTED_MATERIAL_EXTENSIONS for ext in doc.get("extensionsUsed", ())):
        problems.append("extensionsUsed")
    if len(doc.get("buffers", [])) > 1:
        problems.append("more than one buffer")
    problems += ["buffer with a uri" for buffer in doc.get("buffers", []) if "uri" in buffer]
    problems += ["image with a uri" for image in doc.get("images", []) if "uri" in image or "bufferView" not in image]
    problems += ["sparse accessor" for accessor in doc.get("accessors", []) if "sparse" in accessor]
    problems += ["accessor without a buffer view" for accessor in doc.get("accessors", []) if "bufferView" not in accessor]
    problems += [f"node {node.get('name')!r} with {key}" for node in doc.get("nodes", [])
                 for key in ("extensions", "skin", "camera", "weights") if key in node]
    problems += ["material extensions" for material in doc.get("materials", [])
                 if any(ext not in SUPPORTED_MATERIAL_EXTENSIONS for ext in material.get("extensions", ()))]
    problems += ["mesh morph targets" for mesh in doc.get("meshes", []) for primitive in mesh["primitives"]
                 if "targets" in primitive]
    if problems:
        raise ValueError(f"{path}: not supported by glb_compose.embed: {', '.join(sorted(set(problems)))}")


class Embedded:
    """Where an embedded document landed: its wrapper node and its node names mapped to the composed indices."""

    def __init__(self, root, names):
        self.root = root
        self.names = names

    def __getitem__(self, name):
        return self.names[name]


def embed(model, path, *, name, position_mm=(0, 0, 0), yaw_deg=0.0, up_axis="Z", parent=None, detach=(),
          extras=None, keep_matrices=False):
    """Copy the GLB at `path` into `model` under a new wrapper node `name` (position in mm, turn about +y)."""
    doc, binary = read(path)
    _check_supported(doc, path)
    target = model.doc
    for key in ("images", "textures", "samplers"):
        if doc.get(key):
            target.setdefault(key, [])
    if doc.get("extensionsUsed"):
        used = target.setdefault("extensionsUsed", [])
        for ext in doc["extensionsUsed"]:
            if ext not in used:
                used.append(ext)
    model.binary.extend(b"\0" * (-len(model.binary) % 4))
    base = {key: len(target.get(key, [])) for key in ("bufferViews", "accessors", "materials", "meshes", "nodes",
                                                      "images", "textures", "samplers")}
    start = len(model.binary)
    for view in doc.get("bufferViews", []):
        target["bufferViews"].append({**view, "buffer": 0, "byteOffset": view.get("byteOffset", 0) + start})
    model.binary.extend(binary)
    for accessor in doc.get("accessors", []):
        target["accessors"].append({**accessor, "bufferView": accessor["bufferView"] + base["bufferViews"]})
    for image in doc.get("images", []):
        target["images"].append({**image, "bufferView": image["bufferView"] + base["bufferViews"]})
    for sampler in doc.get("samplers", []):
        target["samplers"].append(dict(sampler))
    for texture in doc.get("textures", []):
        moved = dict(texture)
        if "source" in moved:
            moved["source"] += base["images"]
        if "sampler" in moved:
            moved["sampler"] += base["samplers"]
        target["textures"].append(moved)
    for material in doc.get("materials", []):
        target["materials"].append(_remap_textures(deepcopy(material), base["textures"]))
    for mesh in doc.get("meshes", []):
        primitives = []
        for primitive in mesh["primitives"]:
            moved = {**primitive,
                     "attributes": {key: index + base["accessors"] for key, index in primitive["attributes"].items()}}
            if "indices" in moved:
                moved["indices"] += base["accessors"]
            if "material" in moved:
                moved["material"] += base["materials"]
            if "targets" in moved:
                moved["targets"] = [{key: index + base["accessors"] for key, index in item.items()}
                                    for item in moved["targets"]]
            primitives.append(moved)
        target["meshes"].append({**mesh, "primitives": primitives})
    names = {}
    for index, node in enumerate(doc.get("nodes", [])):
        moved = dict(node)
        if not keep_matrices and "matrix" in moved:
            moved.update(_matrix_to_trs(moved.pop("matrix")))
        if "mesh" in moved:
            moved["mesh"] += base["meshes"]
        if "children" in moved:
            moved["children"] = [child + base["nodes"] for child in moved["children"]]
        target["nodes"].append(moved)
        if "name" in node:
            names.setdefault(node["name"], index + base["nodes"])
    scenes = doc.get("scenes", [])
    roots = [index + base["nodes"] for index in scenes[doc.get("scene", 0)].get("nodes", [])] if scenes else []
    detached = {names[item] for item in detach}
    for node in target["nodes"][base["nodes"]:]:
        if "children" in node:
            node["children"] = [child for child in node["children"] if child not in detached]
    roots = [root for root in roots if root not in detached]
    wrapper = model.node(name, position_mm, parent=parent)
    rotation = axis_angle((0, 1, 0), radians(yaw_deg))
    if up_axis == "Z":
        rotation = multiply(rotation, Z_UP)
    if max(abs(value) for value in rotation[:3]) > 1e-12:
        target["nodes"][wrapper]["rotation"] = list(rotation)
    target["nodes"][wrapper]["children"] = roots
    if extras:
        target["nodes"][wrapper]["extras"] = extras
    return Embedded(wrapper, names)


def insert_below(model, index, names, *, rotations=None):
    """Chain of empty nodes `names` below node `index` that takes over its children; returns the new indices.

    The first name is the outermost; `rotations` optionally gives a fixed quaternion per name (a resting pose)."""
    nodes = model.doc["nodes"]
    children = nodes[index].get("children", [])
    created, parent = [], index
    for name in names:
        node = {"name": name}
        if rotations and name in rotations:
            node["rotation"] = list(rotations[name])
        nodes.append(node)
        new = len(nodes) - 1
        if parent == index:
            nodes[index]["children"] = [new]
        else:
            nodes[parent]["children"] = [new]
        created.append(new)
        parent = new
    if children:
        nodes[parent]["children"] = children
    return created


def insert_above(model, index, name):
    """Empty node `name` between node `index` and its parent (or the scene roots); returns its index."""
    nodes = model.doc["nodes"]
    nodes.append({"name": name, "children": [index]})
    new = len(nodes) - 1
    for node in nodes[:-1]:
        if index in node.get("children", []):
            node["children"] = [new if child == index else child for child in node["children"]]
            return new
    roots = model.doc["scenes"][0]["nodes"]
    roots[roots.index(index)] = new
    return new


def yaw_quaternion(degrees):
    return axis_angle((0, 1, 0), radians(degrees))


def scene_bounds(doc):
    """World bounds (low, high), metres, of every mesh reachable from the scene: accessor corners through the
    translation / rotation / scale of each node (no matrix nodes; embed writes them as TRS)."""
    nodes = doc["nodes"]

    def rotate(q, p):
        x, y, z, w = q
        u = (y * p[2] - z * p[1], z * p[0] - x * p[2], x * p[1] - y * p[0])
        u2 = (y * u[2] - z * u[1], z * u[0] - x * u[2], x * u[1] - y * u[0])
        return tuple(p[k] + 2 * (w * u[k] + u2[k]) for k in range(3))

    low, high = [float("inf")] * 3, [float("-inf")] * 3
    stack = [(index, []) for index in doc["scenes"][doc.get("scene", 0)]["nodes"]]
    while stack:
        index, chain = stack.pop()
        node = nodes[index]
        chain = [node] + chain
        if "mesh" in node:
            for primitive in doc["meshes"][node["mesh"]]["primitives"]:
                accessor = doc["accessors"][primitive["attributes"]["POSITION"]]
                for corner in [(x, y, z) for x in (accessor["min"][0], accessor["max"][0])
                               for y in (accessor["min"][1], accessor["max"][1])
                               for z in (accessor["min"][2], accessor["max"][2])]:
                    point = corner
                    for item in chain:
                        scale = item.get("scale", (1, 1, 1))
                        point = tuple(point[k] * scale[k] for k in range(3))
                        point = rotate(item.get("rotation", (0, 0, 0, 1)), point)
                        point = tuple(point[k] + item.get("translation", (0, 0, 0))[k] for k in range(3))
                    for k in range(3):
                        low[k], high[k] = min(low[k], point[k]), max(high[k], point[k])
        stack.extend((child, chain) for child in node.get("children", []))
    return low, high
