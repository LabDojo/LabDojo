"""In-process native MuJoCo offscreen real-GLB 3D visual backend for PF400 fine_ops.

Parses the repository's real glTF 2.0 binary (``.glb``) assets directly in memory
using Python stdlib (``json``/``struct``) plus ``numpy`` and registers their
triangle meshes, smooth vertex normals, PBR materials, embedded PNG textures,
and articulated joint hierarchies into ``mujoco.MjSpec`` with zero extra files
on disk and zero dependencies beyond ``mujoco`` and ``numpy``.

Assets loaded directly from ``labdojo/panel/models/``:
- All 6 concrete Brooks PreciseFlex 400 variants (``pf400_z400/z750/z1160``,
  ``pf400_ext_z400/z750/z1160``) with articulated ``j1_z``, ``j2_shoulder``,
  ``j3_elbow``, ``j4_wrist``, and symmetric dual gripper fingers.
- Upright Opentrons Flex (``opentrons_flex.glb``).
- Upright BMG CLARIOstar Plus (``bmg_clariostarplus_robot_tray.glb``) with
  embedded designation label textures and animated ``plate_carrier`` tray.
- Real SBS 96-well microplate (``sbs96-standard.glb``) paired with
  high-contrast A1 orientation badges, translucent cyan ``plate_lid``, multi-type
  labware profiles, optional 5th-axis linear rail, port pedestals, static
  obstacles, and dynamic red/green doorway guards.

Coordinate convention:
- LabDojo workcell coordinates are right-handed Y-up ``(x, y, z)``.
- MuJoCo world coordinates are right-handed Z-up ``(x_mj, y_mj, z_mj) = (x, -z, y)``,
  i.e. a proper orthogonal rotation ``R_x(+pi/2)`` preserving handedness.
- Camera extrinsics are computed exclusively via
  ``labdojo.simulator.pf400_visual_obs.compute_camera_pose`` so ``overview``,
  ``wrist``, and ``side`` views remain homologous across software, MuJoCo, wgpu,
  and the Three.js 3D panel.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from math import atan2, cos, pi, radians, sin, sqrt
from pathlib import Path
import struct
from typing import Any
import zlib

from labdojo.simulator.pf400_fine_kinematics import (
    ARM_VARIANTS,
    LABWARE_PROFILES,
    effective_base_m,
    geometry_for_variant,
)
from labdojo.simulator.pf400_visual_obs import (
    CameraPose,
    DEFAULT_IMAGE_HEIGHT,
    DEFAULT_IMAGE_WIDTH,
    FORBIDDEN_S2_KEYS,
    MAX_IMAGE_DIM,
    MIN_IMAGE_DIM,
    VALID_CAMERA_VIEWS,
    VisualSceneSnapshot,
    compute_camera_pose,
)

BACKEND_NAME: str = "mujoco"
INSTALL_HINT: str = "pip install -e '.[visual-mujoco]'"

_MODELS_DIR: Path = Path(__file__).resolve().parent.parent / "panel" / "models"

PF400_GLB_BY_VARIANT: dict[str, str] = {
    "pf400_z400": "pf400_standard.glb",
    "pf400_z750": "pf400_z750.glb",
    "pf400_z1160": "pf400_z1160.glb",
    "pf400_ext_z400": "pf400_extended.glb",
    "pf400_ext_z750": "pf400_ext_z1160.glb",
    "pf400_ext_z1160": "pf400_ext_z1160.glb",
}

FLEX_GLB_REL: str = "opentrons_flex.glb"
READER_GLB_REL: str = "bmg_clariostarplus_robot_tray.glb"
SBS96_GLB_REL: str = "sbs96-standard.glb"

_PF400_BEAR_GAP_M: float = 0.11946
_READER_TRAY_NODE: str = "bmg_clariostarplus__plate_carrier"
_READER_BUILTIN_PLATE_NODE: str = "bmg_clariostarplus__microplate"
_READER_TRAY_OPEN_LOCAL_DY_M: float = -0.185
_READER_TRAY_SEAT_LOCAL_X_M: float = -0.105
_READER_TRAY_SEAT_HEIGHT_M: float = 0.066
_READER_TRAY_OPEN_REACH_M: float = 0.36726
_READER_MOUNT_YAW_RAD: float = -pi * 0.25

_MAX_PORTS: int = 16
_MAX_ITEMS: int = 12
_MAX_PARKED_LIDS: int = 6
_MAX_STATIC_OBS: int = 12
_MAX_DOORS: int = 6
_MAX_RACK_TUBES: int = 12

_Vec3 = tuple[float, float, float]
_Quat = tuple[float, float, float, float]
_Rgba = tuple[float, float, float, float]

_GLB_CACHE: dict[str, "_ParsedGlb"] = {}
_MODEL_CACHE: dict[str, "_CompiledWorkcellModel"] = {}
_RENDERER_CACHE: dict[tuple[str, int, int], "_MuJoCoSceneCache"] = {}


def _try_import_deps() -> tuple[Any, Any] | None:
    try:
        import mujoco
        import numpy as np
    except Exception:
        return None
    return mujoco, np


def is_available() -> bool:
    """Return ``True`` when optional ``mujoco`` and ``numpy`` packages are importable."""
    return _try_import_deps() is not None


def _require_deps() -> tuple[Any, Any]:
    deps = _try_import_deps()
    if deps is None:
        raise RuntimeError(
            f"Visual backend '{BACKEND_NAME}' is unavailable because optional dependencies "
            f"could not be imported. Install with: {INSTALL_HINT}"
        )
    return deps


def _validate_resolution(width: int, height: int) -> tuple[int, int]:
    if type(width) is not int or type(height) is not int:
        raise ValueError("width and height must be integers")
    if not (MIN_IMAGE_DIM <= width <= MAX_IMAGE_DIM and MIN_IMAGE_DIM <= height <= MAX_IMAGE_DIM):
        raise ValueError(
            f"width={width}, height={height} outside supported range [{MIN_IMAGE_DIM}, {MAX_IMAGE_DIM}]"
        )
    return width, height


def _assert_snapshot_clean(snapshot: VisualSceneSnapshot) -> None:
    if not isinstance(snapshot, VisualSceneSnapshot):
        raise TypeError("snapshot must be a VisualSceneSnapshot instance")
    if snapshot.arm_asset not in ARM_VARIANTS:
        raise ValueError(f"Unknown PF400 arm_asset {snapshot.arm_asset!r}")

    def _scan(obj: Any, path: str) -> None:
        if isinstance(obj, Mapping):
            for k, v in obj.items():
                ks = str(k)
                if ks in FORBIDDEN_S2_KEYS or ks.startswith("_"):
                    raise ValueError(f"Forbidden S2 key {ks!r} in visual snapshot field {path}")
                _scan(v, f"{path}.{ks}")
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                _scan(item, f"{path}[{idx}]")

    _scan(snapshot.ports, "ports")
    _scan(snapshot.items, "items")
    _scan(snapshot.door_states, "door_states")


def _resolve_model_path(rel_path: str) -> Path:
    path = _MODELS_DIR / rel_path
    if not path.is_file():
        raise FileNotFoundError(f"Required LabDojo GLB asset not found: {path}")
    return path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


def _encode_png_rgb(rgb_bytes: bytes, width: int, height: int) -> bytes:
    stride = width * 3
    rows = bytearray((stride + 1) * height)
    dst = 0
    for y in range(height):
        rows[dst] = 0
        src = y * stride
        rows[dst + 1 : dst + 1 + stride] = rgb_bytes[src : src + stride]
        dst += stride + 1
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _to_mj(p: _Vec3) -> _Vec3:
    """Map LabDojo right-handed Y-up ``(x, y, z)`` to MuJoCo Z-up ``(x, -z, y)``."""
    return (float(p[0]), -float(p[2]), float(p[1]))


def _quat_z(yaw_rad: float) -> _Quat:
    half = 0.5 * yaw_rad
    return (cos(half), 0.0, 0.0, sin(half))


def _vsub(a: _Vec3, b: _Vec3) -> _Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vcross(a: _Vec3, b: _Vec3) -> _Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vdot(a: _Vec3, b: _Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vnorm(a: _Vec3) -> _Vec3:
    n = sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    if n <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def _rotmat_to_quat(
    r00: float,
    r01: float,
    r02: float,
    r10: float,
    r11: float,
    r12: float,
    r20: float,
    r21: float,
    r22: float,
) -> _Quat:
    """Convert a 3x3 proper orthogonal matrix to unit quaternion ``(w, x, y, z)``."""
    trace = r00 + r11 + r22
    if trace > 0.0:
        s = 2.0 * sqrt(trace + 1.0)
        w = 0.25 * s
        x = (r21 - r12) / s
        y = (r02 - r20) / s
        z = (r10 - r01) / s
    elif r00 > r11 and r00 > r22:
        s = 2.0 * sqrt(1.0 + r00 - r11 - r22)
        w = (r21 - r12) / s
        x = 0.25 * s
        y = (r01 + r10) / s
        z = (r02 + r20) / s
    elif r11 > r22:
        s = 2.0 * sqrt(1.0 + r11 - r00 - r22)
        w = (r02 - r20) / s
        x = (r01 + r10) / s
        y = 0.25 * s
        z = (r12 + r21) / s
    else:
        s = 2.0 * sqrt(1.0 + r22 - r00 - r11)
        w = (r10 - r01) / s
        x = (r02 + r20) / s
        y = (r12 + r21) / s
        z = 0.25 * s
    norm = sqrt(w * w + x * x + y * y + z * z)
    if norm <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / norm, x / norm, y / norm, z / norm)


def _camera_pose_to_mj(pose: CameraPose) -> tuple[_Vec3, _Quat, float]:
    """Convert homologous ``CameraPose`` into MuJoCo ``(pos, quat, fovy)``."""
    eye = _to_mj(pose.eye_m)
    target = _to_mj(pose.target_m)
    up_hint = _vnorm(_to_mj(pose.up_m))

    forward = _vnorm(_vsub(target, eye))
    right = _vnorm(_vcross(forward, up_hint))
    if _vdot(right, right) < 1e-9:
        fallback = (1.0, 0.0, 0.0) if abs(forward[0]) < 0.9 else (0.0, 1.0, 0.0)
        right = _vnorm(_vcross(forward, fallback))
    true_up = _vnorm(_vcross(right, forward))
    # MuJoCo camera local axes: +X right, +Y up, -Z forward (so +Z = -forward).
    back = (-forward[0], -forward[1], -forward[2])
    quat = _rotmat_to_quat(
        right[0],
        true_up[0],
        back[0],
        right[1],
        true_up[1],
        back[1],
        right[2],
        true_up[2],
        back[2],
    )
    return eye, quat, float(pose.fov_deg)


# ---------------------------------------------------------------------------
# Pure-Python in-memory GLB 2.0 binary parser (stdlib + numpy)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _GlbMaterial:
    rgba: _Rgba
    roughness: float
    metallic: float
    png_bytes: bytes | None


@dataclass(frozen=True)
class _MeshChunk:
    verts: Any  # float32 (N, 3)
    faces: Any  # int32 (M, 3)
    normals: Any | None  # float32 (N, 3)
    uvs: Any | None  # float32 (N, 2)


@dataclass
class _ParsedGlb:
    gltf: dict[str, Any]
    bin_buf: memoryview
    materials: list[_GlbMaterial]


def _read_glb_accessor(gltf: dict[str, Any], buf: memoryview, idx: int, np: Any) -> Any:
    comp_dtype = {
        5120: np.int8,
        5121: np.uint8,
        5122: np.int16,
        5123: np.uint16,
        5125: np.uint32,
        5126: np.float32,
    }
    type_ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
    acc = gltf["accessors"][idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(comp_dtype[acc["componentType"]]).newbyteorder("<")
    ncomp = type_ncomp[acc["type"]]
    count = int(acc["count"])
    off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = bv.get("byteStride")
    elem_bytes = dtype.itemsize * ncomp
    if stride and int(stride) != elem_bytes:
        raw = np.frombuffer(buf, dtype=np.uint8, count=int(stride) * count, offset=off).reshape(count, int(stride))
        arr = np.frombuffer(np.ascontiguousarray(raw[:, :elem_bytes]), dtype=dtype).reshape(count, ncomp)
    else:
        arr = np.frombuffer(buf, dtype=dtype, count=count * ncomp, offset=off).reshape(count, ncomp)
    return arr if ncomp > 1 else arr.reshape(count)


def _node_local_mat4(node: Mapping[str, Any], np: Any) -> Any:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
    mat = np.eye(4, dtype=np.float64)
    if "scale" in node:
        sx, sy, sz = (float(v) for v in node["scale"])
        mat = np.diag([sx, sy, sz, 1.0])
    if "rotation" in node:
        x, y, z, w = (float(v) for v in node["rotation"])
        rot = np.array(
            [
                [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w), 0.0],
                [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w), 0.0],
                [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y), 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        mat = rot @ mat
    if "translation" in node:
        tx, ty, tz = (float(v) for v in node["translation"])
        tr = np.eye(4, dtype=np.float64)
        tr[:3, 3] = [tx, ty, tz]
        mat = tr @ mat
    return mat


def _parse_glb_cached(rel_path: str, np: Any) -> _ParsedGlb:
    cached = _GLB_CACHE.get(rel_path)
    if cached is not None:
        return cached
    raw = _resolve_model_path(rel_path).read_bytes()
    magic, version, _ = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF" or version != 2:
        raise ValueError(f"Unsupported GLB header in {rel_path}")
    jlen, jtype = struct.unpack_from("<II", raw, 12)
    if jtype != 0x4E4F534A:
        raise ValueError(f"Missing JSON chunk in {rel_path}")
    gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    b_off = 20 + jlen
    blen, btype = struct.unpack_from("<II", raw, b_off)
    if btype != 0x004E4942:
        raise ValueError(f"Missing BIN chunk in {rel_path}")
    buf = memoryview(raw)[b_off + 8 : b_off + 8 + blen]

    materials: list[_GlbMaterial] = []
    for mat in gltf.get("materials", []):
        pbr = mat.get("pbrMetallicRoughness", {})
        raw_rgba = pbr.get("baseColorFactor", [0.8, 0.8, 0.8, 1.0])
        rgba: _Rgba = (
            float(raw_rgba[0]),
            float(raw_rgba[1]),
            float(raw_rgba[2]),
            float(raw_rgba[3]) if len(raw_rgba) > 3 else 1.0,
        )
        rough = float(pbr.get("roughnessFactor", 0.5))
        metal = float(pbr.get("metallicFactor", 0.0))
        png_bytes: bytes | None = None
        bct = pbr.get("baseColorTexture")
        if isinstance(bct, Mapping) and "index" in bct:
            tex = gltf["textures"][int(bct["index"])]
            img = gltf["images"][int(tex["source"])]
            if img.get("mimeType") == "image/png" and "bufferView" in img:
                bv = gltf["bufferViews"][int(img["bufferView"])]
                off = int(bv.get("byteOffset", 0))
                png_bytes = bytes(buf[off : off + int(bv["byteLength"])])
        materials.append(_GlbMaterial(rgba=rgba, roughness=rough, metallic=metal, png_bytes=png_bytes))

    parsed = _ParsedGlb(gltf=gltf, bin_buf=buf, materials=materials)
    _GLB_CACHE[rel_path] = parsed
    return parsed


def _extract_mesh_primitives(
    parsed: _ParsedGlb,
    mesh_idx: int,
    transform: Any,
    np: Any,
    *,
    flip_uv_v: bool = False,
) -> list[tuple[int, _MeshChunk]]:
    gltf = parsed.gltf
    buf = parsed.bin_buf
    rot_m = transform[:3, :3]
    trans_v = transform[:3, 3]
    # Normal matrix = inverse transpose of upper-left 3x3; det check handles negative scales.
    det = float(np.linalg.det(rot_m))
    try:
        norm_m = np.linalg.inv(rot_m).T
    except Exception:
        norm_m = rot_m

    out: list[tuple[int, _MeshChunk]] = []
    for prim in gltf["meshes"][mesh_idx].get("primitives", []):
        attrs = prim.get("attributes", {})
        if "POSITION" not in attrs:
            continue
        pos = _read_glb_accessor(gltf, buf, int(attrs["POSITION"]), np).astype(np.float64)
        pos_w = (pos @ rot_m.T) + trans_v

        if "indices" in prim:
            idx = _read_glb_accessor(gltf, buf, int(prim["indices"]), np).astype(np.int32).reshape(-1, 3)
        else:
            n_tri = len(pos) // 3
            idx = np.arange(n_tri * 3, dtype=np.int32).reshape(n_tri, 3)
        if det < 0.0:
            idx = idx[:, [0, 2, 1]].copy()

        normals = None
        if "NORMAL" in attrs:
            nrm = _read_glb_accessor(gltf, buf, int(attrs["NORMAL"]), np).astype(np.float64)
            nrm_w = nrm @ norm_m.T
            lens = np.linalg.norm(nrm_w, axis=1, keepdims=True)
            lens = np.where(lens > 1e-12, lens, 1.0)
            normals = (nrm_w / lens).astype(np.float32)

        uvs = None
        if "TEXCOORD_0" in attrs:
            raw_uv = _read_glb_accessor(gltf, buf, int(attrs["TEXCOORD_0"]), np).astype(np.float32).copy()
            if flip_uv_v:
                raw_uv[:, 1] = 1.0 - raw_uv[:, 1]
            uvs = raw_uv

        mat_idx = int(prim.get("material", -1))
        out.append((mat_idx, _MeshChunk(verts=pos_w.astype(np.float32), faces=idx, normals=normals, uvs=uvs)))
    return out


def _register_glb_materials(
    spec: Any,
    assets: dict[str, bytes],
    parsed: _ParsedGlb,
    prefix: str,
    mujoco: Any,
) -> dict[int, str]:
    mat_names: dict[int, str] = {}
    for mi, mat in enumerate(parsed.materials):
        mname = f"{prefix}_mat_{mi}"
        # Keep MuJoCo specular gentle so matte white housings never blow out.
        spec_val = max(0.05, min(0.45, (1.0 - mat.roughness) * 0.45))
        shin_val = max(0.08, min(0.65, 1.0 - mat.roughness * 0.7))
        m = spec.add_material(
            name=mname,
            rgba=list(mat.rgba),
            roughness=mat.roughness,
            metallic=mat.metallic,
            specular=spec_val,
            shininess=shin_val,
        )
        if mat.png_bytes is not None:
            aname = f"{prefix}_img_{mi}.png"
            tname = f"{prefix}_tex_{mi}"
            assets[aname] = mat.png_bytes
            spec.add_texture(name=tname, type=mujoco.mjtTexture.mjTEXTURE_2D, file=aname)
            m.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = tname
        mat_names[mi] = mname
    return mat_names


def _add_merged_chunks_to_body(
    spec: Any,
    body: Any,
    by_mat: dict[int, list[_MeshChunk]],
    mat_names: Mapping[int, str],
    prefix: str,
    mujoco: Any,
    np: Any,
) -> list[tuple[str, str | None]]:
    """Merge geometry chunks per material, register MuJoCo meshes, and attach visual geoms."""
    registered: list[tuple[str, str | None]] = []
    for mi, chunks in sorted(by_mat.items()):
        verts_l: list[Any] = []
        faces_l: list[Any] = []
        norms_l: list[Any] = []
        uvs_l: list[Any] = []
        voff = 0
        has_norm = all(c.normals is not None for c in chunks)
        has_uv = all(c.uvs is not None for c in chunks)
        for ch in chunks:
            if len(ch.verts) == 0 or len(ch.faces) == 0:
                continue
            verts_l.append(ch.verts)
            faces_l.append(ch.faces + voff)
            if has_norm:
                norms_l.append(ch.normals)
            if has_uv:
                uvs_l.append(ch.uvs)
            voff += len(ch.verts)
        if not verts_l:
            continue
        verts = np.concatenate(verts_l, axis=0)
        faces = np.concatenate(faces_l, axis=0)
        if len(verts) < 4 or len(faces) == 0:
            continue

        mesh_name = f"{prefix}_mesh_{mi}"
        mm = spec.add_mesh(name=mesh_name)
        mm.inertia = mujoco.mjtMeshInertia.mjMESH_INERTIA_SHELL
        mm.uservert = verts.reshape(-1)
        mm.userface = faces.reshape(-1)
        if has_norm:
            norms = np.concatenate(norms_l, axis=0)
            mm.usernormal = norms.reshape(-1)
            mm.userfacenormal = faces.reshape(-1)
        if has_uv:
            uvs = np.concatenate(uvs_l, axis=0)
            mm.usertexcoord = uvs.reshape(-1)
            mm.userfacetexcoord = faces.reshape(-1)

        mname = mat_names.get(mi)
        g_kw: dict[str, Any] = {
            "name": f"{prefix}_geom_{mi}",
            "type": mujoco.mjtGeom.mjGEOM_MESH,
            "meshname": mesh_name,
            "contype": 0,
            "conaffinity": 0,
        }
        if mname is not None:
            g_kw["material"] = mname
        if body is not None:
            body.add_geom(**g_kw)
        registered.append((mesh_name, mname))
    return registered


def _build_static_glb_body(
    spec: Any,
    assets: dict[str, bytes],
    rel_path: str,
    prefix: str,
    body_name: str,
    root_mat: Any,
    mujoco: Any,
    np: Any,
    *,
    skip_nodes: frozenset[str] = frozenset(),
    split_subtree_node: str | None = None,
    split_child_body_name: str | None = None,
) -> tuple[Any, Any | None, _Vec3]:
    """Load a GLB into a MuJoCo body (with optional articulated child subtree body)."""
    parsed = _parse_glb_cached(rel_path, np)
    mat_names = _register_glb_materials(spec, assets, parsed, prefix, mujoco)
    gltf = parsed.gltf
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes", [{"nodes": list(range(len(nodes)))}])
    roots = scenes[int(gltf.get("scene", 0))].get("nodes", [])

    main_by_mat: dict[int, list[_MeshChunk]] = {}
    sub_by_mat: dict[int, list[_MeshChunk]] = {}
    sub_rest_pos: _Vec3 = (0.0, 0.0, 0.0)

    def _walk(ni: int, parent_m: Any, in_sub: bool) -> None:
        nonlocal sub_rest_pos
        nd = nodes[ni]
        name = str(nd.get("name") or "")
        if name in skip_nodes:
            return
        local_m = _node_local_mat4(nd, np)
        if split_subtree_node is not None and name == split_subtree_node and not in_sub:
            full_m = parent_m @ local_m
            sub_rest_pos = (float(full_m[0, 3]), float(full_m[1, 3]), float(full_m[2, 3]))
            # Keep subtree geometry in its local frame relative to sub_rest_pos (preserving rotation).
            sub_m = full_m.copy()
            sub_m[:3, 3] = 0.0
            if "mesh" in nd:
                for mi, ch in _extract_mesh_primitives(parsed, int(nd["mesh"]), sub_m, np):
                    sub_by_mat.setdefault(mi, []).append(ch)
            for ch_idx in nd.get("children", []):
                _walk(int(ch_idx), sub_m, True)
            return

        cur_m = parent_m @ local_m
        target_dict = sub_by_mat if in_sub else main_by_mat
        if "mesh" in nd:
            for mi, ch in _extract_mesh_primitives(parsed, int(nd["mesh"]), cur_m, np):
                target_dict.setdefault(mi, []).append(ch)
        for ch_idx in nd.get("children", []):
            _walk(int(ch_idx), cur_m, in_sub)

    for r in roots:
        _walk(int(r), root_mat, False)

    body = spec.worldbody.add_body(name=body_name, pos=[0.0, 0.0, 0.0])
    _add_merged_chunks_to_body(spec, body, main_by_mat, mat_names, prefix, mujoco, np)

    sub_body = None
    if split_subtree_node is not None and split_child_body_name is not None:
        sub_body = body.add_body(name=split_child_body_name, pos=list(sub_rest_pos))
        _add_merged_chunks_to_body(spec, sub_body, sub_by_mat, mat_names, f"{prefix}_sub", mujoco, np)

    return body, sub_body, sub_rest_pos


@dataclass(frozen=True)
class _PF400JointRest:
    j1_pos: _Vec3
    j2_pos: _Vec3
    j3_pos: _Vec3
    j4_pos: _Vec3
    finger_l_pos: _Vec3
    finger_r_pos: _Vec3


def _build_pf400_articulated_tree(
    spec: Any,
    assets: dict[str, bytes],
    glb_rel: str,
    mujoco: Any,
    np: Any,
) -> _PF400JointRest:
    """Build articulated MuJoCo body hierarchy matching the real PF400 GLB joint nodes."""
    parsed = _parse_glb_cached(glb_rel, np)
    mat_names = _register_glb_materials(spec, assets, parsed, "pf400", mujoco)
    gltf = parsed.gltf
    nodes = gltf.get("nodes", [])
    by_name: dict[str, int] = {str(nd.get("name") or ""): i for i, nd in enumerate(nodes)}

    required = (
        "pf400__root",
        "pf400__j1_z",
        "pf400__j2_shoulder",
        "pf400__j3_elbow",
        "pf400__j4_wrist",
        "pf400__finger_left_frame",
        "pf400__finger_right_frame",
    )
    missing = [name for name in required if name not in by_name]
    if missing:
        raise RuntimeError(f"PF400 GLB {glb_rel} missing required articulation nodes: {missing}")

    # pf400__root applies R_x(-pi/2) to map CAD Z-up to glTF Y-up.
    # LabDojo Y-up -> MuJoCo Z-up applies R_x(+pi/2), cancelling pf400__root's rotation cleanly.
    # Therefore all children under pf400__root are natively in MuJoCo Z-up arm-local coordinates.
    def _node_pos(name: str) -> _Vec3:
        t = nodes[by_name[name]].get("translation") or (0.0, 0.0, 0.0)
        return (float(t[0]), float(t[1]), float(t[2]))

    j1_rest = _node_pos("pf400__j1_z")
    j2_rest = _node_pos("pf400__j2_shoulder")
    j3_rest = _node_pos("pf400__j3_elbow")
    j4_rest = _node_pos("pf400__j4_wrist")
    fl_rest = _node_pos("pf400__finger_left_frame")
    fr_rest = _node_pos("pf400__finger_right_frame")

    mount_body = spec.worldbody.add_body(name="pf400_mount", pos=[0.0, 0.0, 0.0])
    j1_body = mount_body.add_body(name="pf400_j1", pos=list(j1_rest))
    j2_body = j1_body.add_body(name="pf400_j2", pos=list(j2_rest))
    j3_body = j2_body.add_body(name="pf400_j3", pos=list(j3_rest))
    j4_body = j3_body.add_body(name="pf400_j4", pos=list(j4_rest))
    fl_body = j4_body.add_body(name="pf400_finger_l", pos=list(fl_rest))
    fr_body = j4_body.add_body(name="pf400_finger_r", pos=list(fr_rest))

    stop_nodes = {
        "pf400__j1_z",
        "pf400__j2_shoulder",
        "pf400__j3_elbow",
        "pf400__j4_wrist",
        "pf400__finger_left_frame",
        "pf400__finger_right_frame",
    }

    def _collect_local_meshes(root_name: str, target_body: Any, tag: str) -> None:
        by_mat: dict[int, list[_MeshChunk]] = {}
        root_idx = by_name[root_name]

        def _walk_children(ni: int, parent_m: Any) -> None:
            nd = nodes[ni]
            name = str(nd.get("name") or "")
            if name in stop_nodes:
                return
            cur_m = parent_m @ _node_local_mat4(nd, np)
            if "mesh" in nd:
                for mi, ch in _extract_mesh_primitives(parsed, int(nd["mesh"]), cur_m, np):
                    by_mat.setdefault(mi, []).append(ch)
            for ch_idx in nd.get("children", []):
                _walk_children(int(ch_idx), cur_m)

        # Walk direct children of root_name starting from identity (local frame of target_body).
        root_nd = nodes[root_idx]
        if "mesh" in root_nd:
            for mi, ch in _extract_mesh_primitives(parsed, int(root_nd["mesh"]), np.eye(4, dtype=np.float64), np):
                by_mat.setdefault(mi, []).append(ch)
        for ch_idx in root_nd.get("children", []):
            _walk_children(int(ch_idx), np.eye(4, dtype=np.float64))

        _add_merged_chunks_to_body(spec, target_body, by_mat, mat_names, tag, mujoco, np)

    _collect_local_meshes("pf400__root", mount_body, "pf400_base")
    _collect_local_meshes("pf400__j1_z", j1_body, "pf400_j1")
    _collect_local_meshes("pf400__j2_shoulder", j2_body, "pf400_j2")
    _collect_local_meshes("pf400__j3_elbow", j3_body, "pf400_j3")
    _collect_local_meshes("pf400__j4_wrist", j4_body, "pf400_j4")
    _collect_local_meshes("pf400__finger_left_frame", fl_body, "pf400_fl")
    _collect_local_meshes("pf400__finger_right_frame", fr_body, "pf400_fr")

    return _PF400JointRest(
        j1_pos=j1_rest,
        j2_pos=j2_rest,
        j3_pos=j3_rest,
        j4_pos=j4_rest,
        finger_l_pos=fl_rest,
        finger_r_pos=fr_rest,
    )


def _register_sbs96_slots(
    spec: Any,
    assets: dict[str, bytes],
    mujoco: Any,
    np: Any,
) -> None:
    """Register real SBS 96-well microplate meshes once and instantiate reusable slots."""
    parsed = _parse_glb_cached(SBS96_GLB_REL, np)
    mat_names = _register_glb_materials(spec, assets, parsed, "sbs96", mujoco)
    gltf = parsed.gltf
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes", [{"nodes": list(range(len(nodes)))}])
    roots = scenes[int(gltf.get("scene", 0))].get("nodes", [])

    # sbs96-standard.glb is Y-up; rotate +pi/2 around X into MuJoCo Z-up.
    rx_pos90 = np.array(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, -1.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    by_mat: dict[int, list[_MeshChunk]] = {}

    def _walk(ni: int, parent_m: Any) -> None:
        nd = nodes[ni]
        cur_m = parent_m @ _node_local_mat4(nd, np)
        if "mesh" in nd:
            for mi, ch in _extract_mesh_primitives(parsed, int(nd["mesh"]), cur_m, np):
                by_mat.setdefault(mi, []).append(ch)
        for ch_idx in nd.get("children", []):
            _walk(int(ch_idx), cur_m)

    for r in roots:
        _walk(int(r), rx_pos90)

    # Register the 4 SBS96 meshes once (without attaching to a single body yet).
    mesh_specs = _add_merged_chunks_to_body(spec, None, by_mat, mat_names, "sbs96", mujoco, np)

    # High-contrast orange-red A1 corner badge material (matches wgpu).
    spec.add_material(name="sbs96_a1_mat", rgba=[0.94, 0.23, 0.12, 1.0], roughness=0.35, metallic=0.05, specular=0.2)
    spec.add_material(name="lid_shell_mat", rgba=[0.29, 0.92, 0.97, 0.52], roughness=0.22, metallic=0.05, specular=0.3)
    spec.add_material(name="lid_rim_mat", rgba=[0.13, 0.78, 0.85, 0.85], roughness=0.30, metallic=0.10, specular=0.25)

    sx, _sy, sz = LABWARE_PROFILES["microplate_96"].size_m
    plate_top_z = 0.0144
    # LabDojo (-X, +Y_top, -Z) -> MuJoCo (-X, +Z_depth, +Y_top)
    a1_pos = [-sx * 0.5 + 0.018, sz * 0.5 - 0.014, plate_top_z + 0.0021]

    for i in range(_MAX_ITEMS):
        slot_body = spec.worldbody.add_body(name=f"sbs96_slot_{i}", pos=[0.0, 0.0, 0.0])
        for m_idx, (mesh_name, mname) in enumerate(mesh_specs):
            g_kw: dict[str, Any] = {
                "name": f"sbs96_slot_{i}_g{m_idx}",
                "type": mujoco.mjtGeom.mjGEOM_MESH,
                "meshname": mesh_name,
                "group": 3,
                "contype": 0,
                "conaffinity": 0,
            }
            if mname is not None:
                g_kw["material"] = mname
            slot_body.add_geom(**g_kw)
        slot_body.add_geom(
            name=f"sbs96_slot_{i}_a1",
            type=mujoco.mjtGeom.mjGEOM_BOX,
            pos=a1_pos,
            size=[0.016, 0.012, 0.0021],
            material="sbs96_a1_mat",
            group=3,
            contype=0,
            conaffinity=0,
        )
        # Optional lid mounted directly above this plate (toggled via geom group 0 vs 3).
        slot_body.add_geom(
            name=f"sbs96_slot_{i}_lid",
            type=mujoco.mjtGeom.mjGEOM_BOX,
            pos=[0.0, 0.0, plate_top_z + 0.0042],
            size=[0.0648, 0.0436, 0.0042],
            rgba=[0.29, 0.92, 0.97, 0.56],
            group=3,
            contype=0,
            conaffinity=0,
        )


def _add_dynamic_pool_geoms(spec: Any, mujoco: Any) -> None:
    """Add reusable primitive pool geoms (pedestals, rail, non-SBS labware, obstacles, doors)."""
    wb = spec.worldbody

    def _box(name: str) -> None:
        wb.add_geom(
            name=name,
            type=mujoco.mjtGeom.mjGEOM_BOX,
            pos=[0.0, 0.0, 0.0],
            size=[0.01, 0.01, 0.01],
            rgba=[0.5, 0.5, 0.5, 1.0],
            group=3,
            contype=0,
            conaffinity=0,
        )

    def _cyl(name: str) -> None:
        wb.add_geom(
            name=name,
            type=mujoco.mjtGeom.mjGEOM_CYLINDER,
            pos=[0.0, 0.0, 0.0],
            size=[0.01, 0.01, 0.0],
            rgba=[0.5, 0.5, 0.5, 1.0],
            group=3,
            contype=0,
            conaffinity=0,
        )

    # Optional 5th-axis linear rail + grounded CLARIOstar instrument riser stand.
    for n in ("rail_beam", "rail_top", "rail_carriage", "reader_riser_stand"):
        _box(n)

    # Port optical posts, flanges, pads, and rims (matching wgpu).
    for i in range(_MAX_PORTS):
        _cyl(f"port_post_{i}")
        _cyl(f"port_flange_{i}")
        _box(f"port_pad_{i}")
        _box(f"port_rim_{i}")

    # Non-SBS96 labware slots (deep_well_plate_96, tube/vial racks, reservoirs, tip racks, standalone lids).
    for i in range(_MAX_ITEMS):
        _box(f"item_body_{i}")
        _box(f"item_top_{i}")
        _box(f"item_a1_{i}")
        _box(f"item_lid_{i}")
        for ti in range(_MAX_RACK_TUBES):
            _cyl(f"item_{i}_tube_{ti}")
            _cyl(f"item_{i}_cap_{ti}")

    # Parked lids on lid_park ports.
    for i in range(_MAX_PARKED_LIDS):
        _box(f"parked_lid_{i}")

    # Physicalized static obstacles (machined guard body + amber trim + stanchion pole/foot) & door barriers.
    for i in range(_MAX_STATIC_OBS):
        _box(f"static_obs_{i}")
        _box(f"static_obs_trim_{i}")
        _cyl(f"static_obs_pole_{i}")
        _cyl(f"static_obs_foot_{i}")
    for i in range(_MAX_DOORS):
        _box(f"door_box_{i}")
        _box(f"door_cap_top_{i}")
        _box(f"door_cap_bot_{i}")


@dataclass
class _CompiledWorkcellModel:
    model: Any
    pf400_rest: _PF400JointRest
    reader_tray_rest: _Vec3
    cam_id: int
    body_ids: dict[str, int]
    geom_ids: dict[str, int]


def _build_compiled_model(arm_glb_rel: str, mujoco: Any, np: Any) -> _CompiledWorkcellModel:
    cached = _MODEL_CACHE.get(arm_glb_rel)
    if cached is not None:
        return cached

    spec = mujoco.MjSpec()
    spec.modelname = f"labdojo_pf400_glb_{Path(arm_glb_rel).stem}"
    spec.stat.extent = 1.5
    spec.visual.global_.offwidth = MAX_IMAGE_DIM
    spec.visual.global_.offheight = MAX_IMAGE_DIM
    spec.visual.map.znear = 0.004
    spec.visual.map.zfar = 25.0
    spec.visual.headlight.ambient = [0.22, 0.24, 0.27]
    spec.visual.headlight.diffuse = [0.10, 0.11, 0.12]
    spec.visual.headlight.specular = [0.03, 0.03, 0.03]
    spec.visual.rgba.haze = [0.84, 0.88, 0.93, 1.0]

    # Balanced studio skybox & matte light-grey laboratory floor matching wgpu exposure.
    sky = spec.add_texture(
        name="studio_sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT,
        rgb1=[0.855, 0.890, 0.935],
        rgb2=[0.765, 0.818, 0.885],
        width=256,
        height=256,
    )
    _ = sky
    spec.add_texture(
        name="floor_grid_tex",
        type=mujoco.mjtTexture.mjTEXTURE_2D,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER,
        rgb1=[0.695, 0.735, 0.785],
        rgb2=[0.665, 0.708, 0.760],
        mark=mujoco.mjtMark.mjMARK_EDGE,
        markrgb=[0.54, 0.59, 0.67],
        width=256,
        height=256,
    )
    floor_mat = spec.add_material(
        name="floor_mat",
        rgba=[1.0, 1.0, 1.0, 1.0],
        texrepeat=[32.0, 32.0],
        reflectance=0.0,
        roughness=0.88,
        specular=0.04,
        shininess=0.08,
    )
    floor_mat.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = "floor_grid_tex"

    wb = spec.worldbody
    # Balanced 3-point studio lighting (key with crisp shadow + soft fill + subtle rim).
    wb.add_light(
        name="key_light",
        pos=[1.6, -1.8, 2.5],
        dir=[-0.42, 0.48, -0.77],
        diffuse=[0.56, 0.55, 0.53],
        specular=[0.14, 0.14, 0.14],
        castshadow=True,
    )
    wb.add_light(
        name="fill_light",
        pos=[-1.9, -1.1, 1.6],
        dir=[0.62, 0.36, -0.69],
        diffuse=[0.22, 0.24, 0.28],
        specular=[0.04, 0.04, 0.04],
        castshadow=False,
    )
    wb.add_light(
        name="rim_light",
        pos=[0.3, 2.0, 1.8],
        dir=[-0.10, -0.74, -0.66],
        diffuse=[0.16, 0.18, 0.22],
        specular=[0.04, 0.04, 0.04],
        castshadow=False,
    )
    wb.add_camera(name="dyn_cam", pos=[1.0, -1.0, 1.0], quat=[1.0, 0.0, 0.0, 0.0], fovy=42.0)
    wb.add_geom(
        name="floor",
        type=mujoco.mjtGeom.mjGEOM_PLANE,
        pos=[0.0, 0.0, -0.001],
        size=[4.0, 4.0, 0.05],
        material="floor_mat",
        contype=0,
        conaffinity=0,
    )

    assets: dict[str, bytes] = {}
    pf400_rest = _build_pf400_articulated_tree(spec, assets, arm_glb_rel, mujoco, np)

    # Opentrons Flex and BMG CLARIOstar Plus GLBs are already native Z-up -> identity root_mat.
    ident = np.eye(4, dtype=np.float64)
    _build_static_glb_body(
        spec,
        assets,
        FLEX_GLB_REL,
        "flex",
        "flex_mount",
        ident,
        mujoco,
        np,
    )
    _, _, reader_tray_rest = _build_static_glb_body(
        spec,
        assets,
        READER_GLB_REL,
        "reader",
        "reader_mount",
        ident,
        mujoco,
        np,
        skip_nodes=frozenset({_READER_BUILTIN_PLATE_NODE}),
        split_subtree_node=_READER_TRAY_NODE,
        split_child_body_name="reader_tray_body",
    )

    _register_sbs96_slots(spec, assets, mujoco, np)
    _add_dynamic_pool_geoms(spec, mujoco)

    spec.assets = assets
    model = spec.compile()

    # Disable sameframe optimizations so every runtime body/geom/camera pos & quat update applies.
    sameframe_none = int(mujoco.mjtSameFrame.mjSAMEFRAME_NONE)
    model.body_sameframe[:] = sameframe_none
    model.geom_sameframe[:] = sameframe_none
    if hasattr(model, "cam_sameframe"):
        model.cam_sameframe[:] = sameframe_none

    cam_id = int(mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "dyn_cam"))
    body_ids: dict[str, int] = {}
    for bid in range(int(model.nbody)):
        name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, bid)
        if name:
            body_ids[name] = bid
    geom_ids: dict[str, int] = {}
    for gid in range(int(model.ngeom)):
        name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, gid)
        if name:
            geom_ids[name] = gid

    compiled = _CompiledWorkcellModel(
        model=model,
        pf400_rest=pf400_rest,
        reader_tray_rest=reader_tray_rest,
        cam_id=cam_id,
        body_ids=body_ids,
        geom_ids=geom_ids,
    )
    _MODEL_CACHE[arm_glb_rel] = compiled
    return compiled


class _MuJoCoSceneCache:
    """Cached ``MjData`` and ``Renderer`` bound to a compiled real-GLB ``MjModel``."""

    def __init__(self, compiled: _CompiledWorkcellModel, mujoco: Any, width: int, height: int) -> None:
        self.compiled = compiled
        self.mujoco = mujoco
        self.model = compiled.model
        self.width = width
        self.height = height
        self.data = mujoco.MjData(self.model)
        self.renderer = mujoco.Renderer(self.model, height=height, width=width)
        self.scene_option = mujoco.MjvOption()
        self.scene_option.geomgroup[3] = 0
        self.cam_id = compiled.cam_id
        self.body_ids = compiled.body_ids
        self.geom_ids = compiled.geom_ids

        # Group geom IDs by body/slot so unused meshes are hidden via geom_group=3 (zero GPU cost).
        self._pool_geom_ids: list[int] = [
            gid
            for name, gid in self.geom_ids.items()
            if name.startswith(
                (
                    "rail_",
                    "reader_riser_stand",
                    "port_",
                    "item_",
                    "parked_lid_",
                    "static_obs_",
                    "door_",
                )
            )
        ]
        self._sbs96_slot_geoms: list[list[int]] = [
            [gid for name, gid in self.geom_ids.items() if name.startswith(f"sbs96_slot_{i}_") and not name.endswith("_lid")]
            for i in range(_MAX_ITEMS)
        ]
        self._sbs96_lid_geoms: list[int | None] = [self.geom_ids.get(f"sbs96_slot_{i}_lid") for i in range(_MAX_ITEMS)]
        self._flex_geoms: list[int] = [gid for name, gid in self.geom_ids.items() if name.startswith("flex_")]
        self._reader_geoms: list[int] = [
            gid for name, gid in self.geom_ids.items() if name.startswith("reader_") and name != "reader_riser_stand"
        ]

    def hide_all(self) -> None:
        m = self.model
        for gid in self._pool_geom_ids:
            m.geom_group[gid] = 3
        for i in range(_MAX_ITEMS):
            for gid in self._sbs96_slot_geoms[i]:
                m.geom_group[gid] = 3
            lid_gid = self._sbs96_lid_geoms[i]
            if lid_gid is not None:
                m.geom_group[lid_gid] = 3
        for gid in self._flex_geoms:
            m.geom_group[gid] = 3
        for gid in self._reader_geoms:
            m.geom_group[gid] = 3

    def show_sbs96_slot(self, slot_idx: int, *, lidded: bool = False) -> None:
        m = self.model
        for gid in self._sbs96_slot_geoms[slot_idx]:
            m.geom_group[gid] = 0
        lid_gid = self._sbs96_lid_geoms[slot_idx]
        if lid_gid is not None:
            m.geom_group[lid_gid] = 0 if lidded else 3

    def show_flex(self) -> None:
        for gid in self._flex_geoms:
            self.model.geom_group[gid] = 0

    def show_reader(self) -> None:
        for gid in self._reader_geoms:
            self.model.geom_group[gid] = 0

    def set_body(self, name: str, pos_mj: _Vec3, quat_mj: _Quat = (1.0, 0.0, 0.0, 0.0)) -> None:
        bid = self.body_ids.get(name)
        if bid is None:
            return
        self.model.body_pos[bid] = pos_mj
        self.model.body_quat[bid] = quat_mj

    def set_box(
        self,
        name: str,
        center_lab: _Vec3,
        size_lab: _Vec3,
        rgba: _Rgba,
        *,
        yaw_rad: float = 0.0,
    ) -> None:
        gid = self.geom_ids.get(name)
        if gid is None:
            return
        m = self.model
        m.geom_group[gid] = 0
        m.geom_pos[gid] = _to_mj(center_lab)
        m.geom_size[gid] = (
            max(0.0005, size_lab[0] * 0.5),
            max(0.0005, size_lab[2] * 0.5),
            max(0.0005, size_lab[1] * 0.5),
        )
        m.geom_quat[gid] = _quat_z(yaw_rad)
        m.geom_rgba[gid] = rgba

    def set_aabb(self, name: str, lower_lab: _Vec3, upper_lab: _Vec3, rgba: _Rgba) -> None:
        center = (
            0.5 * (lower_lab[0] + upper_lab[0]),
            0.5 * (lower_lab[1] + upper_lab[1]),
            0.5 * (lower_lab[2] + upper_lab[2]),
        )
        size = (
            max(0.001, upper_lab[0] - lower_lab[0]),
            max(0.001, upper_lab[1] - lower_lab[1]),
            max(0.001, upper_lab[2] - lower_lab[2]),
        )
        self.set_box(name, center, size, rgba, yaw_rad=0.0)

    def set_cyl(
        self,
        name: str,
        center_lab: _Vec3,
        radius_m: float,
        height_m: float,
        rgba: _Rgba,
    ) -> None:
        gid = self.geom_ids.get(name)
        if gid is None:
            return
        m = self.model
        m.geom_group[gid] = 0
        m.geom_pos[gid] = _to_mj(center_lab)
        m.geom_size[gid] = (max(0.001, radius_m), max(0.001, height_m * 0.5), 0.0)
        m.geom_quat[gid] = (1.0, 0.0, 0.0, 0.0)
        m.geom_rgba[gid] = rgba

    def close(self) -> None:
        try:
            self.renderer.close()
        except Exception:
            pass


def _get_cache(arm_asset: str, mujoco: Any, np: Any, width: int, height: int) -> _MuJoCoSceneCache:
    arm_glb_rel = PF400_GLB_BY_VARIANT[arm_asset]
    key = (arm_glb_rel, width, height)
    cached = _RENDERER_CACHE.get(key)
    if cached is not None:
        return cached
    compiled = _build_compiled_model(arm_glb_rel, mujoco, np)
    created = _MuJoCoSceneCache(compiled, mujoco, width, height)
    _RENDERER_CACHE[key] = created
    return created


def close_cached_renderers() -> None:
    """Release cached offscreen MuJoCo GL renderers cleanly (idempotent)."""
    for cache in list(_RENDERER_CACHE.values()):
        cache.close()
    _RENDERER_CACHE.clear()


_LABWARE_RGBA: dict[str, _Rgba] = {
    "microplate_96": (0.90, 0.92, 0.95, 1.0),
    "lidded_microplate_96": (0.90, 0.92, 0.95, 1.0),
    "deep_well_plate_96": (0.29, 0.45, 0.66, 1.0),
    "tube_rack_24": (0.27, 0.32, 0.39, 1.0),
    "vial_rack_12": (0.27, 0.32, 0.39, 1.0),
    "tip_rack_96": (0.18, 0.62, 0.68, 1.0),
    "reagent_reservoir": (0.72, 0.78, 0.85, 1.0),
    "plate_lid": (0.29, 0.92, 0.97, 0.62),
}


def _populate_arm_and_rail(sc: _MuJoCoSceneCache, snap: VisualSceneSnapshot) -> None:
    eff_base = effective_base_m(snap.base_m, float(snap.rail_mm), snap.rail_axis)
    eff_bx, eff_by, eff_bz = eff_base
    bx, by, bz = snap.base_m

    # Optional 5th-axis linear rail track & moving carriage.
    if snap.rail_stroke_mm is not None and snap.rail_stroke_mm > 0.0:
        stroke_m = float(snap.rail_stroke_mm) / 1000.0
        ax = snap.rail_axis
        ax_len = sqrt(ax[0] * ax[0] + ax[1] * ax[1] + ax[2] * ax[2])
        dx, dy, dz = (ax[0] / ax_len, ax[1] / ax_len, ax[2] / ax_len) if ax_len > 1e-9 else (1.0, 0.0, 0.0)
        rail_yaw = atan2(-dz, dx)
        r_center = (bx + dx * stroke_m * 0.5, by + dy * stroke_m * 0.5 - 0.028, bz + dz * stroke_m * 0.5)
        r_size = (stroke_m + 0.24, 0.044, 0.16)
        t_size = (stroke_m + 0.20, 0.010, 0.09)
        sc.set_box("rail_beam", r_center, r_size, (0.41, 0.45, 0.53, 1.0), yaw_rad=rail_yaw)
        sc.set_box("rail_top", (r_center[0], by - 0.004, r_center[2]), t_size, (0.66, 0.71, 0.77, 1.0), yaw_rad=rail_yaw)
        sc.set_box("rail_carriage", (eff_bx, eff_by + 0.008, eff_bz), (0.22, 0.024, 0.22), (0.90, 0.58, 0.14, 1.0), yaw_rad=rail_yaw)

    # Drive real articulated PF400 GLB joint bodies directly.
    rest = sc.compiled.pf400_rest
    lift_m, j2_rad, j3_rad, j4_rad = (float(v) for v in snap.joints)
    sc.set_body("pf400_mount", _to_mj(eff_base), _quat_z(float(snap.base_yaw_rad)))
    sc.set_body("pf400_j1", (rest.j1_pos[0], rest.j1_pos[1], rest.j1_pos[2] + lift_m))
    sc.set_body("pf400_j2", rest.j2_pos, _quat_z(j2_rad))
    sc.set_body("pf400_j3", rest.j3_pos, _quat_z(j3_rad))
    sc.set_body("pf400_j4", rest.j4_pos, _quat_z(j4_rad))

    finger_offset_m = (float(snap.gripper_width_mm) / 1000.0 - _PF400_BEAR_GAP_M) * 0.5
    sc.set_body(
        "pf400_finger_l",
        (rest.finger_l_pos[0], rest.finger_l_pos[1] + finger_offset_m, rest.finger_l_pos[2]),
    )
    sc.set_body(
        "pf400_finger_r",
        (rest.finger_r_pos[0], rest.finger_r_pos[1] - finger_offset_m, rest.finger_r_pos[2]),
    )


def _populate_instruments_and_ports(sc: _MuJoCoSceneCache, snap: VisualSceneSnapshot) -> None:
    bx, by, bz = snap.base_m
    flex_port_pos: _Vec3 | None = None
    reader_port_pos: _Vec3 | None = None
    port_idx = 0

    for port_id in sorted(snap.ports):
        entry = snap.ports[port_id]
        pos = entry.get("position_m")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3:
            continue
        px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        low_pid = port_id.lower()
        is_reader_port = (
            low_pid.startswith(("reader.", "absorbance_reader.")) or "reader" in low_pid or "clariostar" in low_pid
        )
        if flex_port_pos is None and (low_pid.startswith(("flex.", "liquid_handler.")) or "flex" in low_pid):
            flex_port_pos = (px, py, pz)
        if reader_port_pos is None and is_reader_port:
            reader_port_pos = (px, py, pz)

        # Reader tray ports are physically represented by the real CLARIOstar carrier tray.
        if is_reader_port:
            continue
        if port_idx >= _MAX_PORTS:
            continue
        is_park = bool(entry.get("is_lid_park", False)) or ("lid_park" in low_pid)
        pad_rgba = (0.22, 0.55, 0.58, 1.0) if is_park else (0.42, 0.49, 0.59, 1.0)
        rim_rgba = (0.42, 0.86, 0.90, 1.0) if is_park else (0.61, 0.69, 0.80, 1.0)
        sc.set_box(f"port_pad_{port_idx}", (px, py - 0.004, pz), (0.136, 0.008, 0.094), pad_rgba)
        sc.set_box(f"port_rim_{port_idx}", (px, py - 0.008, pz), (0.142, 0.003, 0.100), rim_rgba)
        post_h = max(0.0, py - by - 0.009)
        if post_h > 0.02:
            sc.set_cyl(f"port_post_{port_idx}", (px, by + post_h * 0.5, pz), 0.012, post_h, (0.33, 0.38, 0.44, 1.0))
            sc.set_cyl(f"port_flange_{port_idx}", (px, by + 0.004, pz), 0.028, 0.008, (0.29, 0.33, 0.40, 1.0))
        port_idx += 1

    # Real Opentrons Flex GLB placed upright on the back-left (-X, -Z), homologous with wgpu.
    has_flex = flex_port_pos is not None or ("flex" in snap.door_states)
    if has_flex:
        fx = bx - 0.68
        fz = min(bz - 0.24, (flex_port_pos[2] - 0.18) if flex_port_pos is not None else (bz - 0.24))
        sc.set_body("flex_mount", _to_mj((fx, by, fz)))
        sc.show_flex()

    # Real BMG CLARIOstar Plus GLB rotated -pi/4 around vertical axis so its front bezel faces
    # radially toward the PF400 and its extended black plate_carrier aligns with reader.tray.
    has_reader = (
        reader_port_pos is not None
        or ("reader" in snap.door_states)
        or any(spec.device_id == "reader" for spec in snap.door_obstacles)
    )
    if has_reader:
        # Radial -45 deg yaw aligns the extended black plate_carrier directly onto
        # reader.tray while keeping front bezel, purple stripe, and all bench ports
        # completely unobstructed in overview, wrist, and side views.
        reader_yaw = _READER_MOUNT_YAW_RAD
        c_y, s_y = cos(reader_yaw), sin(reader_yaw)
        rot_sx = c_y * _READER_TRAY_SEAT_LOCAL_X_M + s_y * _READER_TRAY_OPEN_REACH_M
        rot_sz = -s_y * _READER_TRAY_SEAT_LOCAL_X_M + c_y * _READER_TRAY_OPEN_REACH_M
        if reader_port_pos is not None:
            rx, ry, rz = reader_port_pos
            riser_h = max(0.0, ry - by - _READER_TRAY_SEAT_HEIGHT_M)
            r_center_x = rx - rot_sx
            r_center_z = rz - rot_sz
            sc.set_body("reader_mount", _to_mj((r_center_x, by + riser_h, r_center_z)), _quat_z(reader_yaw))
            if riser_h > 0.008:
                sc.set_box(
                    "reader_riser_stand",
                    (r_center_x, by + riser_h * 0.5, r_center_z),
                    (0.43, riser_h, 0.49),
                    (0.29, 0.33, 0.40, 1.0),
                    yaw_rad=reader_yaw,
                )
        else:
            sc.set_body("reader_mount", _to_mj((bx + 0.69, by, bz - 0.14)), _quat_z(reader_yaw))
        sc.show_reader()

        tray_open = False
        for dev_id, st in snap.door_states.items():
            if "reader" in dev_id.lower() and isinstance(st, Mapping) and "tray_open" in st:
                tray_open = bool(st["tray_open"])
                break
        tr_rest = sc.compiled.reader_tray_rest
        dy = _READER_TRAY_OPEN_LOCAL_DY_M if tray_open else 0.0
        sc.set_body("reader_tray_body", (tr_rest[0], tr_rest[1] + dy, tr_rest[2]))


def _place_labware_slot(
    sc: _MuJoCoSceneCache,
    slot_idx: int,
    *,
    seat_center_lab: _Vec3,
    labware_type: str,
    a1_orientation_deg: float,
    lidded: bool,
) -> None:
    prof = LABWARE_PROFILES.get(labware_type, LABWARE_PROFILES["microplate_96"])
    lx, ly, lz = prof.size_m
    yaw = radians(float(a1_orientation_deg))

    # Use the real SBS 96-well GLB mesh for standard microplates!
    if prof.name in ("microplate_96", "lidded_microplate_96"):
        sc.set_body(f"sbs96_slot_{slot_idx}", _to_mj(seat_center_lab), _quat_z(yaw))
        sc.show_sbs96_slot(slot_idx, lidded=bool(lidded or prof.name == "lidded_microplate_96"))
        return

    if prof.name == "plate_lid":
        sc.set_box(
            f"item_lid_{slot_idx}",
            (seat_center_lab[0], seat_center_lab[1] + ly * 0.5, seat_center_lab[2]),
            (lx, ly, lz),
            (0.29, 0.92, 0.97, 0.68),
            yaw_rad=yaw,
        )
        return

    rgba = _LABWARE_RGBA.get(prof.name, (0.27, 0.32, 0.39, 1.0))
    if prof.name in ("tube_rack", "tube_rack_24", "vial_rack", "vial_rack_12"):
        is_vial = "vial" in prof.name
        rack_h = ly * (0.48 if is_vial else 0.52)
        sc.set_box(
            f"item_body_{slot_idx}",
            (seat_center_lab[0], seat_center_lab[1] + rack_h * 0.5, seat_center_lab[2]),
            (lx, rack_h, lz),
            (0.27, 0.32, 0.39, 1.0),
            yaw_rad=yaw,
        )
        c_y, s_y = cos(yaw), sin(yaw)
        tube_r = 0.0065 if is_vial else 0.0075
        tube_h = ly * (0.85 if is_vial else 0.86)
        tube_rgba = (0.72, 0.42, 0.14, 1.0) if is_vial else (0.86, 0.90, 0.95, 1.0)
        cap_rgba = (0.81, 0.84, 0.88, 1.0) if is_vial else (0.16, 0.59, 0.66, 1.0)
        t_idx = 0
        for ci in range(4):
            ox = -lx * 0.34 + ci * (lx * 0.68 / 3.0)
            for ri in range(3):
                if t_idx >= _MAX_RACK_TUBES:
                    break
                oz = -lz * 0.30 + ri * (lz * 0.60 / 2.0)
                wx = seat_center_lab[0] + ox * c_y + oz * s_y
                wz = seat_center_lab[2] - ox * s_y + oz * c_y
                sc.set_cyl(f"item_{slot_idx}_tube_{t_idx}", (wx, seat_center_lab[1] + tube_h * 0.5 + 0.003, wz), tube_r, tube_h, tube_rgba)
                sc.set_cyl(f"item_{slot_idx}_cap_{t_idx}", (wx, seat_center_lab[1] + tube_h + 0.006, wz), tube_r * 1.10, 0.007, cap_rgba)
                t_idx += 1
        return

    if prof.name == "screw_cap_tube":
        sc.set_cyl(f"item_{slot_idx}_tube_0", (seat_center_lab[0], seat_center_lab[1] + ly * 0.41, seat_center_lab[2]), max(lx, lz) * 0.5, ly * 0.82, (0.86, 0.90, 0.95, 1.0))
        sc.set_cyl(f"item_{slot_idx}_cap_0", (seat_center_lab[0], seat_center_lab[1] + ly * 0.89, seat_center_lab[2]), max(lx, lz) * 0.56, ly * 0.22, (0.16, 0.59, 0.66, 1.0))
        return

    body_c = (seat_center_lab[0], seat_center_lab[1] + ly * 0.5, seat_center_lab[2])
    sc.set_box(f"item_body_{slot_idx}", body_c, (lx, ly, lz), rgba, yaw_rad=yaw)

    if prof.name == "deep_well_plate_96":
        c, s = cos(yaw), sin(yaw)
        top_y = seat_center_lab[1] + ly + 0.0012
        sc.set_box(
            f"item_top_{slot_idx}",
            (seat_center_lab[0], top_y, seat_center_lab[2]),
            (lx * 0.82, 0.0024, lz * 0.74),
            (0.21, 0.34, 0.51, 1.0),
            yaw_rad=yaw,
        )
        ml_x = -lx * 0.5 + 0.018
        ml_z = -lz * 0.5 + 0.014
        wx = seat_center_lab[0] + ml_x * c + ml_z * s
        wz = seat_center_lab[2] - ml_x * s + ml_z * c
        sc.set_box(f"item_a1_{slot_idx}", (wx, top_y + 0.0021, wz), (0.032, 0.0042, 0.024), (0.94, 0.23, 0.12, 1.0), yaw_rad=yaw)

    if lidded:
        lid_h = LABWARE_PROFILES["plate_lid"].size_m[1]
        sc.set_box(
            f"item_lid_{slot_idx}",
            (seat_center_lab[0], seat_center_lab[1] + ly + lid_h * 0.5, seat_center_lab[2]),
            (lx + 0.002, lid_h, lz + 0.002),
            (0.29, 0.92, 0.97, 0.58),
            yaw_rad=yaw,
        )


def _populate_items_and_lids(sc: _MuJoCoSceneCache, snap: VisualSceneSnapshot) -> None:
    lidded_set = set(snap.lidded_plates)
    slot_idx = 0

    for port_id in sorted(snap.items):
        if slot_idx >= _MAX_ITEMS - 1:
            break
        item = snap.items[port_id]
        if not isinstance(item, Mapping):
            continue
        p_entry = snap.ports.get(port_id)
        if not isinstance(p_entry, Mapping):
            continue
        pos = p_entry.get("position_m")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3:
            continue
        item_id = str(item.get("item_id", ""))
        lw_type = str(item.get("labware_type") or "microplate_96")
        a1_deg = float(item.get("a1_orientation_deg", 0.0))
        lidded = bool(item.get("lidded", False)) or (item_id in lidded_set) or (lw_type == "lidded_microplate_96")
        _place_labware_slot(
            sc,
            slot_idx,
            seat_center_lab=(float(pos[0]), float(pos[1]), float(pos[2])),
            labware_type=lw_type,
            a1_orientation_deg=a1_deg,
            lidded=lidded,
        )
        slot_idx += 1

    # Parked lids (avoid double-drawing if already listed in items)
    rendered_park_ports = {
        pid
        for pid, it in snap.items.items()
        if isinstance(it, Mapping) and str(it.get("labware_type", "")) == "plate_lid"
    }
    p_idx = 0
    lid_size = LABWARE_PROFILES["plate_lid"].size_m
    for _plate_id, park_port in sorted(snap.parked_lids.items()):
        if p_idx >= _MAX_PARKED_LIDS:
            break
        if park_port in rendered_park_ports:
            continue
        p_entry = snap.ports.get(park_port)
        if not isinstance(p_entry, Mapping):
            continue
        pos = p_entry.get("position_m")
        if isinstance(pos, (list, tuple)) and len(pos) == 3:
            sc.set_box(
                f"parked_lid_{p_idx}",
                (float(pos[0]), float(pos[1]) + lid_size[1] * 0.5, float(pos[2])),
                lid_size,
                (0.29, 0.92, 0.97, 0.68),
            )
            rendered_park_ports.add(park_port)
            p_idx += 1

    # Held labware in gripper
    if snap.holding is not None and snap.held_labware is not None:
        held_lidded = (snap.holding in lidded_set) or (snap.held_labware == "lidded_microplate_96")
        _place_labware_slot(
            sc,
            _MAX_ITEMS - 1,
            seat_center_lab=snap.fk.plate_m,
            labware_type=snap.held_labware,
            a1_orientation_deg=snap.a1_orientation_deg,
            lidded=held_lidded,
        )


def _populate_obstacles_and_doors(sc: _MuJoCoSceneCache, snap: VisualSceneSnapshot) -> None:
    by = float(snap.base_m[1])
    for idx, box in enumerate(snap.static_obstacles[:_MAX_STATIC_OBS]):
        lo, hi = box.lower, box.upper
        sx = max(0.004, hi[0] - lo[0])
        sy = max(0.004, hi[1] - lo[1])
        sz = max(0.004, hi[2] - lo[2])
        cx = 0.5 * (lo[0] + hi[0])
        cz = 0.5 * (lo[2] + hi[2])
        trim_h = min(0.008, sy * 0.25)
        body_h = max(0.002, sy - trim_h)
        sc.set_box(f"static_obs_{idx}", (cx, lo[1] + body_h * 0.5, cz), (sx, body_h, sz), (0.29, 0.33, 0.39, 1.0))
        sc.set_box(
            f"static_obs_trim_{idx}",
            (cx, hi[1] - trim_h * 0.5, cz),
            (sx + 0.002, trim_h, sz + 0.002),
            (0.85, 0.54, 0.17, 1.0),
        )
        # Ground elevated guard housings with a slender brushed-steel stanchion pole.
        if lo[1] - by > 0.04:
            pole_h = lo[1] - by
            sc.set_cyl(f"static_obs_pole_{idx}", (cx, by + pole_h * 0.5, cz), 0.009, pole_h, (0.33, 0.38, 0.44, 1.0))
            sc.set_cyl(f"static_obs_foot_{idx}", (cx, by + 0.004, cz), 0.026, 0.008, (0.29, 0.33, 0.40, 1.0))

    for idx, spec in enumerate(snap.door_obstacles[:_MAX_DOORS]):
        st = snap.door_states.get(spec.device_id, {})
        is_open = bool(st.get(spec.flag, False)) if isinstance(st, Mapping) else False
        box = spec.closed_box
        if not is_open:
            sc.set_aabb(f"door_box_{idx}", box.lower, box.upper, (0.85, 0.22, 0.22, 0.62))
            sc.set_aabb(
                f"door_cap_top_{idx}",
                (box.lower[0] - 0.003, max(box.lower[1], box.upper[1] - 0.009), box.lower[2] - 0.003),
                (box.upper[0] + 0.003, box.upper[1] + 0.003, box.upper[2] + 0.003),
                (0.94, 0.47, 0.47, 0.92),
            )
            sc.set_aabb(
                f"door_cap_bot_{idx}",
                (box.lower[0] - 0.003, box.lower[1] - 0.002, box.lower[2] - 0.003),
                (box.upper[0] + 0.003, box.lower[1] + 0.007, box.upper[2] + 0.003),
                (0.94, 0.47, 0.47, 0.92),
            )
        else:
            if spec.open_box is not None:
                sc.set_aabb(f"door_box_{idx}", spec.open_box.lower, spec.open_box.upper, (0.23, 0.76, 0.47, 0.30))
            # When open_box is None, the extended CLARIOstar tray directly indicates open clearance.


def render_png_bytes(
    snapshot: VisualSceneSnapshot,
    *,
    view: str = "overview",
    width: int = DEFAULT_IMAGE_WIDTH,
    height: int = DEFAULT_IMAGE_HEIGHT,
) -> bytes:
    """Render ``snapshot`` offscreen with real GLB meshes in MuJoCo and return PNG bytes."""
    _assert_snapshot_clean(snapshot)
    if view not in VALID_CAMERA_VIEWS:
        raise ValueError(f"Unknown camera view {view!r}; expected one of {VALID_CAMERA_VIEWS}")
    w, h = _validate_resolution(width, height)
    mujoco, np = _require_deps()

    pose = compute_camera_pose(
        view,
        fk=snapshot.fk,
        base_m=snapshot.base_m,
        rail_mm=snapshot.rail_mm,
        rail_stroke_mm=snapshot.rail_stroke_mm,
        rail_axis=snapshot.rail_axis,
        scene_bounds_m=snapshot.scene_bounds_m,
    )
    cam_pos, cam_quat, fovy = _camera_pose_to_mj(pose)

    sc = _get_cache(snapshot.arm_asset, mujoco, np, w, h)
    sc.hide_all()
    _populate_arm_and_rail(sc, snapshot)
    _populate_instruments_and_ports(sc, snapshot)
    _populate_items_and_lids(sc, snapshot)
    _populate_obstacles_and_doors(sc, snapshot)

    sc.model.cam_pos[sc.cam_id] = cam_pos
    sc.model.cam_quat[sc.cam_id] = cam_quat
    sc.model.cam_fovy[sc.cam_id] = fovy

    mujoco.mj_forward(sc.model, sc.data)
    sc.renderer.update_scene(sc.data, camera="dyn_cam", scene_option=sc.scene_option)
    rgb = sc.renderer.render()
    rgb_u8 = np.ascontiguousarray(rgb, dtype=np.uint8)
    return _encode_png_rgb(rgb_u8.tobytes(), w, h)


__all__ = [
    "BACKEND_NAME",
    "FLEX_GLB_REL",
    "INSTALL_HINT",
    "PF400_GLB_BY_VARIANT",
    "READER_GLB_REL",
    "SBS96_GLB_REL",
    "close_cached_renderers",
    "is_available",
    "render_png_bytes",
]
