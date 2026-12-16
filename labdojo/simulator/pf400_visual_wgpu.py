"""In-process native wgpu (pygfx + gltflib) real-GLB visual backend for PF400 fine_ops.

Loads and caches the repository's real glTF/GLB assets (all 6 concrete PF400
variants, Opentrons Flex, BMG CLARIOstar Plus with animated robot tray, and the
SBS 96-well microplate), drives true glTF joint and symmetric gripper finger
nodes, renders optional 5th-axis linear rail translation, multi-labware
profiles, translucent cyan lids, static obstacles, and dynamic door barriers,
and encodes standard RGB PNG bytes via Python's stdlib ``struct`` and ``zlib``.

Camera extrinsics are computed exclusively via
``labdojo.simulator.pf400_visual_obs.compute_camera_pose`` so ``overview``,
``wrist``, and ``side`` views remain homologous across software, MuJoCo, wgpu,
and the Three.js 3D panel.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import atan2, cos, hypot, pi, radians, sin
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
    DEFAULT_IMAGE_HEIGHT,
    DEFAULT_IMAGE_WIDTH,
    FORBIDDEN_S2_KEYS,
    MAX_IMAGE_DIM,
    MIN_IMAGE_DIM,
    VALID_CAMERA_VIEWS,
    VisualSceneSnapshot,
    compute_camera_pose,
)

BACKEND_NAME: str = "wgpu"
INSTALL_HINT: str = "pip install -e '.[visual-wgpu]'"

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

_RENDERER_CACHE: dict[tuple[int, int], Any] = {}
_SCENE_CACHE: dict[tuple[int, int], "_WgpuWorkcellRig"] = {}


def is_available() -> bool:
    """Safely probe optional wgpu/pygfx dependencies without raising."""
    try:
        import gltflib  # noqa: F401
        import numpy  # noqa: F401
        import pygfx  # noqa: F401
        import pylinalg  # noqa: F401
        from rendercanvas.offscreen import RenderCanvas  # noqa: F401
        import wgpu  # noqa: F401
    except Exception:
        return False
    return True


def _require_available() -> None:
    if not is_available():
        raise RuntimeError(
            f"Visual backend '{BACKEND_NAME}' is not available in this environment. "
            f"Install optional dependencies with: {INSTALL_HINT}"
        )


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
        raise TypeError(f"snapshot must be a VisualSceneSnapshot, got {type(snapshot).__name__}")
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


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


def _encode_rgba_to_png(rgba: Any) -> bytes:
    import numpy as np

    arr = np.asarray(rgba, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected HxWx3/4 uint8 image array, got shape {arr.shape}")
    height, width = int(arr.shape[0]), int(arr.shape[1])
    rgb = np.ascontiguousarray(arr[:, :, :3], dtype=np.uint8)
    raw = np.empty((height, 1 + width * 3), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb.reshape(height, width * 3)
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw.tobytes(), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _find_node(root: Any, name: str) -> Any | None:
    if getattr(root, "name", None) == name:
        return root
    for child in getattr(root, "children", ()):
        hit = _find_node(child, name)
        if hit is not None:
            return hit
    return None


def _collect_meshes(root: Any) -> list[Any]:
    import pygfx as gfx

    meshes: list[Any] = []
    if isinstance(root, gfx.Mesh):
        meshes.append(root)
    for child in getattr(root, "children", ()):
        meshes.extend(_collect_meshes(child))
    return meshes


def _enable_shadows(root: Any, *, cast: bool = True, receive: bool = True) -> None:
    for mesh in _collect_meshes(root):
        mesh.cast_shadow = cast
        mesh.receive_shadow = receive


def _clone_mesh_tree(template: Any) -> Any:
    """Shallow-clone a pygfx GLB scene graph sharing GPU Geometry and Material buffers."""
    import pygfx as gfx

    if isinstance(template, gfx.Mesh):
        node = gfx.Mesh(template.geometry, template.material)
        node.cast_shadow = template.cast_shadow
        node.receive_shadow = template.receive_shadow
    else:
        node = gfx.Group()
    node.name = getattr(template, "name", "")
    node.visible = bool(getattr(template, "visible", True))
    node.local.position = tuple(float(v) for v in template.local.position)
    node.local.rotation = tuple(float(v) for v in template.local.rotation)
    node.local.scale = tuple(float(v) for v in template.local.scale)
    for child in getattr(template, "children", ()):
        node.add(_clone_mesh_tree(child))
    return node


def _resolve_model_path(rel_path: str) -> Path:
    path = _MODELS_DIR / rel_path
    if not path.is_file():
        raise FileNotFoundError(f"Required LabDojo GLB asset not found: {path}")
    return path


class _ArmInstance:
    """Cached PF400 glTF scene wrapper with bound joint and gripper finger nodes."""

    def __init__(self, variant: str) -> None:
        import pygfx as gfx

        glb_path = _resolve_model_path(PF400_GLB_BY_VARIANT[variant])
        gltf = gfx.load_gltf(str(glb_path), quiet=True)
        self.variant = variant
        self.mount = gfx.Group()
        self.mount.name = f"pf400_mount_{variant}"
        self.mount.add(gltf.scene)
        _enable_shadows(gltf.scene, cast=True, receive=True)

        self.j1 = _find_node(gltf.scene, "pf400__j1_z")
        self.j2 = _find_node(gltf.scene, "pf400__j2_shoulder")
        self.j3 = _find_node(gltf.scene, "pf400__j3_elbow")
        self.j4 = _find_node(gltf.scene, "pf400__j4_wrist")
        self.finger_left = _find_node(gltf.scene, "pf400__finger_left_frame")
        self.finger_right = _find_node(gltf.scene, "pf400__finger_right_frame")
        self.tcp = _find_node(gltf.scene, "pf400__tcp")
        if not all((self.j1, self.j2, self.j3, self.j4, self.finger_left, self.finger_right, self.tcp)):
            raise RuntimeError(f"PF400 GLB {glb_path.name} is missing required articulation nodes")

        self.j1_rest = tuple(float(v) for v in self.j1.local.position)
        self.left_rest = tuple(float(v) for v in self.finger_left.local.position)
        self.right_rest = tuple(float(v) for v in self.finger_right.local.position)
        self.rest_tcp_height_m = geometry_for_variant(variant).rest_tcp_height_m

    def apply_snapshot(self, snapshot: VisualSceneSnapshot) -> None:
        import pylinalg as la

        eff_base = effective_base_m(snapshot.base_m, float(snapshot.rail_mm), snapshot.rail_axis)
        self.mount.local.position = eff_base
        self.mount.local.rotation = la.quat_from_axis_angle((0.0, 1.0, 0.0), float(snapshot.base_yaw_rad))

        lift_m, j2_rad, j3_rad, j4_rad = (float(v) for v in snapshot.joints)
        self.j1.local.position = (self.j1_rest[0], self.j1_rest[1], self.j1_rest[2] + lift_m)
        self.j2.local.rotation = la.quat_from_axis_angle((0.0, 0.0, 1.0), j2_rad)
        self.j3.local.rotation = la.quat_from_axis_angle((0.0, 0.0, 1.0), j3_rad)
        self.j4.local.rotation = la.quat_from_axis_angle((0.0, 0.0, 1.0), j4_rad)

        finger_offset_m = (float(snapshot.gripper_width_mm) / 1000.0 - _PF400_BEAR_GAP_M) * 0.5
        self.finger_left.local.position = (
            self.left_rest[0],
            self.left_rest[1] + finger_offset_m,
            self.left_rest[2],
        )
        self.finger_right.local.position = (
            self.right_rest[0],
            self.right_rest[1] - finger_offset_m,
            self.right_rest[2],
        )


class _WgpuWorkcellRig:
    """Reusable pygfx Scene containing cached GLB models, studio lighting, and dynamic props."""

    def __init__(self) -> None:
        import numpy as np
        import pygfx as gfx
        import pylinalg as la

        self.scene = gfx.Scene()
        self.scene.add(gfx.Background.from_color("#dfe7f2", "#c8d5e6"))

        # Balanced 3-point studio PBR lighting (prevents overexposure on white housings).
        self.scene.add(gfx.AmbientLight("#edf2fa", intensity=0.48))

        key = gfx.DirectionalLight("#fffbf4", intensity=1.45, cast_shadow=True)
        key.local.position = (1.6, 2.5, 1.8)
        key.shadow.camera.width = 3.2
        key.shadow.camera.height = 3.2
        key.shadow.camera.depth_range = (0.2, 8.0)
        key.shadow.bias = -0.0018
        self.scene.add(key)

        fill = gfx.DirectionalLight("#dce8ff", intensity=0.58, cast_shadow=False)
        fill.local.position = (-1.9, 1.6, 1.1)
        self.scene.add(fill)

        rim = gfx.DirectionalLight("#eef4ff", intensity=0.38, cast_shadow=False)
        rim.local.position = (0.3, 1.8, -2.0)
        self.scene.add(rim)

        # Persistent benchtop & metric grid container.
        self.bench_group = gfx.Group()
        self.scene.add(self.bench_group)
        self._bench_signature: tuple[float, float, float, float] | None = None

        # Shared materials & unit geometries to keep per-frame updates allocation-light.
        self._unit_box = gfx.box_geometry(1.0, 1.0, 1.0)
        self._unit_cyl = gfx.cylinder_geometry(0.5, 0.5, 1.0, radial_segments=14)
        self._mat_bench = gfx.MeshStandardMaterial(color="#bcc6d4", roughness=0.82, metalness=0.05)
        self._mat_grid = gfx.LineMaterial(color="#9aa7ba", thickness=1.0)
        self._mat_rail = gfx.MeshStandardMaterial(color="#687486", roughness=0.42, metalness=0.55)
        self._mat_rail_top = gfx.MeshStandardMaterial(color="#a8b4c4", roughness=0.28, metalness=0.72)
        self._mat_carriage = gfx.MeshStandardMaterial(color="#e69524", roughness=0.45, metalness=0.22)
        self._mat_port = gfx.MeshStandardMaterial(color="#6b7e96", roughness=0.62, metalness=0.18)
        self._mat_port_rim = gfx.MeshStandardMaterial(color="#9bb1cc", roughness=0.5, metalness=0.25)
        self._mat_park = gfx.MeshStandardMaterial(color="#398c94", roughness=0.55, metalness=0.18)
        self._mat_park_rim = gfx.MeshStandardMaterial(color="#6cdce6", roughness=0.45, metalness=0.2)
        self._mat_a1 = gfx.MeshStandardMaterial(color="#f03a1e", roughness=0.35, metalness=0.05, emissive="#400c04")
        self._mat_deep_well = gfx.MeshStandardMaterial(color="#4a73a8", roughness=0.48, metalness=0.08)
        self._mat_deep_well_top = gfx.MeshStandardMaterial(color="#355682", roughness=0.55, metalness=0.05)
        self._mat_rack_body = gfx.MeshStandardMaterial(color="#465264", roughness=0.5, metalness=0.35)
        self._mat_tube_glass = gfx.MeshStandardMaterial(color="#dbe6f2", roughness=0.25, metalness=0.1)
        self._mat_tube_cap = gfx.MeshStandardMaterial(color="#2996a8", roughness=0.42, metalness=0.1)
        self._mat_vial_amber = gfx.MeshStandardMaterial(color="#b86b24", roughness=0.28, metalness=0.15)
        self._mat_vial_cap = gfx.MeshStandardMaterial(color="#cfd6e0", roughness=0.3, metalness=0.7)
        self._mat_lid_shell = gfx.MeshStandardMaterial(
            color="#4beaf7",
            roughness=0.22,
            metalness=0.05,
            opacity=0.48,
            depth_write=False,
        )
        self._mat_lid_rim = gfx.MeshStandardMaterial(
            color="#22c8d8",
            roughness=0.32,
            metalness=0.1,
            opacity=0.82,
            depth_write=False,
        )
        self._mat_obstacle = gfx.MeshStandardMaterial(color="#4a5464", roughness=0.45, metalness=0.45)
        self._mat_obstacle_trim = gfx.MeshStandardMaterial(color="#d98a2b", roughness=0.42, metalness=0.18)
        self._mat_post = gfx.MeshStandardMaterial(color="#556070", roughness=0.38, metalness=0.62)
        self._mat_door_closed = gfx.MeshStandardMaterial(
            color="#d93838",
            roughness=0.38,
            metalness=0.05,
            opacity=0.62,
            depth_write=False,
        )
        self._mat_door_frame = gfx.MeshStandardMaterial(color="#f07878", roughness=0.4, metalness=0.15)
        self._mat_door_open = gfx.MeshStandardMaterial(
            color="#3ac278",
            roughness=0.45,
            metalness=0.08,
            opacity=0.30,
            depth_write=False,
        )
        self._mat_door_open_frame = gfx.MeshStandardMaterial(color="#52d68a", roughness=0.42, metalness=0.1)
        self._mat_riser = gfx.MeshStandardMaterial(color="#4b5565", roughness=0.48, metalness=0.48)

        # Lazy-loaded PF400 arm variants (loaded once per variant, toggled via .visible).
        self._arms: dict[str, _ArmInstance] = {}

        # Real upright Opentrons Flex GLB (up_axis="Z" -> rotated -pi/2 around X).
        self._flex_mount = gfx.Group()
        self._flex_mount.name = "opentrons_flex_mount"
        flex_gltf = gfx.load_gltf(str(_resolve_model_path(FLEX_GLB_REL)), quiet=True)
        flex_up = gfx.Group()
        flex_up.local.rotation = la.quat_from_axis_angle((1.0, 0.0, 0.0), -pi * 0.5)
        flex_up.add(flex_gltf.scene)
        _enable_shadows(flex_gltf.scene, cast=True, receive=True)
        self._flex_mount.add(flex_up)
        self._flex_mount.visible = False
        self.scene.add(self._flex_mount)

        # Real upright BMG CLARIOstar Plus GLB (up_axis="Z" -> rotated -pi/2 around X).
        self._reader_mount = gfx.Group()
        self._reader_mount.name = "clariostar_mount"
        reader_gltf = gfx.load_gltf(str(_resolve_model_path(READER_GLB_REL)), quiet=True)
        self._reader_body = gfx.Group()
        self._reader_body.local.rotation = la.quat_from_axis_angle((1.0, 0.0, 0.0), -pi * 0.5)
        self._reader_body.add(reader_gltf.scene)
        _enable_shadows(reader_gltf.scene, cast=True, receive=True)
        self._reader_tray = _find_node(reader_gltf.scene, _READER_TRAY_NODE)
        self._reader_tray_rest = (
            tuple(float(v) for v in self._reader_tray.local.position)
            if self._reader_tray is not None
            else (0.0, 0.0, 0.0)
        )
        builtin_plate = _find_node(reader_gltf.scene, _READER_BUILTIN_PLATE_NODE)
        if builtin_plate is not None:
            builtin_plate.visible = False
        self._reader_riser = gfx.Mesh(self._unit_box, self._mat_riser)
        self._reader_riser.cast_shadow = True
        self._reader_riser.receive_shadow = True
        self._reader_mount.add(self._reader_body, self._reader_riser)
        self._reader_mount.visible = False
        self.scene.add(self._reader_mount)

        # Cached SBS 96-well microplate GLB template (Y-up in GLB).
        sbs_gltf = gfx.load_gltf(str(_resolve_model_path(SBS96_GLB_REL)), quiet=True)
        _enable_shadows(sbs_gltf.scene, cast=True, receive=True)
        self._sbs96_template = sbs_gltf.scene

        # Optional linear rail + signature-cached dynamic sub-groups for fast warmed frames.
        self._rail_group = gfx.Group()
        self.scene.add(self._rail_group)
        self._rail_sig: tuple[Any, ...] | None = None
        self._rail_carriage: Any | None = None

        self._ports_group = gfx.Group()
        self.scene.add(self._ports_group)
        self._ports_sig: tuple[Any, ...] | None = None

        self._obstacles_group = gfx.Group()
        self.scene.add(self._obstacles_group)
        self._obstacles_sig: tuple[Any, ...] | None = None

        self._doors_group = gfx.Group()
        self.scene.add(self._doors_group)
        self._doors_sig: tuple[Any, ...] | None = None

        self._items_group = gfx.Group()
        self.scene.add(self._items_group)
        self._items_sig: tuple[Any, ...] | None = None

        self._held_group = gfx.Group()
        self.scene.add(self._held_group)
        self._held_sig: tuple[Any, ...] | None = None
        self._held_node: Any | None = None

        # Precompute numpy reference constant for bench grid.
        self._np = np

    def _get_arm(self, variant: str) -> _ArmInstance:
        arm = self._arms.get(variant)
        if arm is None:
            arm = _ArmInstance(variant)
            self._arms[variant] = arm
            self.scene.add(arm.mount)
        for key, inst in self._arms.items():
            inst.mount.visible = key == variant
        return arm

    def _update_bench(self, snapshot: VisualSceneSnapshot) -> None:
        import pygfx as gfx

        bx, by, bz = (float(v) for v in snapshot.base_m)
        rail_len = (float(snapshot.rail_stroke_mm) / 1000.0) if snapshot.rail_stroke_mm is not None else 0.0
        sig = (round(bx, 4), round(by, 4), round(bz, 4), round(rail_len, 4))
        if self._bench_signature == sig:
            return
        self._bench_signature = sig
        self.bench_group.clear()

        x_min = bx - 1.25
        x_max = bx + rail_len + 1.35
        z_min = bz - 1.05
        z_max = bz + 1.05
        width = x_max - x_min
        depth = z_max - z_min
        thickness = 0.04
        cx = 0.5 * (x_min + x_max)
        cz = 0.5 * (z_min + z_max)

        slab = gfx.Mesh(self._unit_box, self._mat_bench)
        slab.local.scale = (width, thickness, depth)
        slab.local.position = (cx, by - thickness * 0.5 - 0.001, cz)
        slab.receive_shadow = True
        self.bench_group.add(slab)

        pts: list[list[float]] = []
        y_line = by + 0.0004
        gx = x_min
        while gx <= x_max + 1e-6:
            pts.append([gx, y_line, z_min])
            pts.append([gx, y_line, z_max])
            gx += 0.15
        gz = z_min
        while gz <= z_max + 1e-6:
            pts.append([x_min, y_line, gz])
            pts.append([x_max, y_line, gz])
            gz += 0.15
        grid_geo = gfx.Geometry(positions=self._np.asarray(pts, dtype=self._np.float32))
        grid = gfx.Line(grid_geo, gfx.LineSegmentMaterial(color="#95a3b8", thickness=1.0))
        self.bench_group.add(grid)

    def _update_rail(self, snapshot: VisualSceneSnapshot) -> None:
        import pygfx as gfx
        import pylinalg as la

        if snapshot.rail_stroke_mm is None:
            if self._rail_sig is not None:
                self._rail_group.clear()
                self._rail_sig = None
                self._rail_carriage = None
            return

        bx, by, bz = (float(v) for v in snapshot.base_m)
        ax, ay, az = (float(v) for v in snapshot.rail_axis)
        norm = hypot(ax, ay, az)
        if norm <= 1e-12:
            ax, ay, az = 1.0, 0.0, 0.0
        else:
            ax, ay, az = ax / norm, ay / norm, az / norm
        stroke_m = float(snapshot.rail_stroke_mm) / 1000.0
        yaw = atan2(-az, ax)
        q_rail = la.quat_from_axis_angle((0.0, 1.0, 0.0), yaw)

        sig = (round(bx, 4), round(by, 4), round(bz, 4), round(ax, 4), round(ay, 4), round(az, 4), round(stroke_m, 4))
        if self._rail_sig != sig:
            self._rail_sig = sig
            self._rail_group.clear()
            track_len = stroke_m + 0.24
            mid_off = 0.5 * stroke_m

            beam = gfx.Mesh(self._unit_box, self._mat_rail)
            beam.local.scale = (track_len, 0.042, 0.16)
            beam.local.position = (bx + mid_off * ax, by - 0.022, bz + mid_off * az)
            beam.local.rotation = q_rail
            beam.cast_shadow = True
            beam.receive_shadow = True
            self._rail_group.add(beam)

            for lateral in (-0.052, 0.052):
                bar = gfx.Mesh(self._unit_box, self._mat_rail_top)
                bar.local.scale = (track_len - 0.02, 0.008, 0.016)
                bar.local.position = (
                    bx + mid_off * ax - lateral * sin(yaw),
                    by - 0.001,
                    bz + mid_off * az + lateral * cos(yaw),
                )
                bar.local.rotation = q_rail
                self._rail_group.add(bar)

            carriage = gfx.Mesh(self._unit_box, self._mat_carriage)
            carriage.local.scale = (0.24, 0.024, 0.22)
            carriage.local.rotation = q_rail
            carriage.cast_shadow = True
            carriage.receive_shadow = True
            self._rail_group.add(carriage)
            self._rail_carriage = carriage

        if self._rail_carriage is not None:
            eff_bx, eff_by, eff_bz = effective_base_m(snapshot.base_m, float(snapshot.rail_mm), snapshot.rail_axis)
            self._rail_carriage.local.position = (eff_bx, eff_by - 0.006, eff_bz)

    def _update_instruments(self, snapshot: VisualSceneSnapshot) -> None:
        import pylinalg as la

        bx, by, bz = (float(v) for v in snapshot.base_m)
        port_zs = [
            float(entry["position_m"][2])
            for entry in snapshot.ports.values()
            if isinstance(entry.get("position_m"), (list, tuple)) and len(entry["position_m"]) == 3
        ]
        min_port_z = min(port_zs) if port_zs else (bz - 0.20)

        # Opentrons Flex upright on the back-left (-X, -Z) side without blocking any view.
        flex_port_pos = None
        for pid, entry in snapshot.ports.items():
            if pid.startswith(("flex.", "liquid_handler.")):
                pos = entry.get("position_m")
                if isinstance(pos, (list, tuple)) and len(pos) == 3:
                    flex_port_pos = (float(pos[0]), float(pos[1]), float(pos[2]))
                    break
        has_flex = flex_port_pos is not None or ("flex" in snapshot.door_states)
        self._flex_mount.visible = has_flex
        if has_flex:
            fx = bx - 0.68
            fz = min(bz - 0.24, (flex_port_pos[2] - 0.18) if flex_port_pos is not None else (bz - 0.24))
            self._flex_mount.local.position = (fx, by, fz)

        # BMG CLARIOstar Plus physically aligned to reader.tray: rotated -pi/4 around +Y so its
        # front bezel faces radially toward the PF400 and its extended black plate_carrier lands
        # directly on reader_port_pos (rx, ry, rz) on top of a grounded instrument riser stand.
        reader_port_pos = None
        for pid, entry in snapshot.ports.items():
            low_pid = pid.lower()
            if low_pid.startswith(("reader.", "absorbance_reader.")) or "reader" in low_pid or "clariostar" in low_pid:
                pos = entry.get("position_m")
                if isinstance(pos, (list, tuple)) and len(pos) == 3:
                    reader_port_pos = (float(pos[0]), float(pos[1]), float(pos[2]))
                    break
        has_reader = (
            reader_port_pos is not None
            or ("reader" in snapshot.door_states)
            or any(spec.device_id == "reader" for spec in snapshot.door_obstacles)
        )
        self._reader_mount.visible = has_reader
        if has_reader:
            # Radial -45 deg yaw aligns the extended black plate_carrier directly onto
            # reader.tray while keeping front bezel, purple stripe, and all bench ports
            # completely unobstructed in overview, wrist, and side views.
            reader_yaw = -pi * 0.25
            c_y, s_y = cos(reader_yaw), sin(reader_yaw)
            # Extended tray seat in reader local LabDojo Y-up frame: (-0.105, +0.066, +0.36726)
            rot_sx = c_y * _READER_TRAY_SEAT_LOCAL_X_M + s_y * _READER_TRAY_OPEN_REACH_M
            rot_sz = -s_y * _READER_TRAY_SEAT_LOCAL_X_M + c_y * _READER_TRAY_OPEN_REACH_M
            self._reader_mount.local.rotation = la.quat_from_axis_angle((0.0, 1.0, 0.0), reader_yaw)
            if reader_port_pos is not None:
                rx, ry, rz = reader_port_pos
                riser_h = max(0.0, ry - by - _READER_TRAY_SEAT_HEIGHT_M)
                self._reader_mount.local.position = (rx - rot_sx, by, rz - rot_sz)
                self._reader_body.local.position = (0.0, riser_h, 0.0)
                if riser_h > 0.008:
                    self._reader_riser.visible = True
                    self._reader_riser.local.scale = (0.43, riser_h, 0.49)
                    self._reader_riser.local.position = (0.0, riser_h * 0.5, 0.0)
                else:
                    self._reader_riser.visible = False
            else:
                self._reader_mount.local.position = (bx + 0.69, by, bz - 0.14)
                self._reader_body.local.position = (0.0, 0.0, 0.0)
                self._reader_riser.visible = False

            tray_open = False
            for dev_id, st in snapshot.door_states.items():
                if "reader" in dev_id.lower() and isinstance(st, Mapping) and "tray_open" in st:
                    tray_open = bool(st["tray_open"])
                    break
            if self._reader_tray is not None:
                dy = _READER_TRAY_OPEN_LOCAL_DY_M if tray_open else 0.0
                self._reader_tray.local.position = (
                    self._reader_tray_rest[0],
                    self._reader_tray_rest[1] + dy,
                    self._reader_tray_rest[2],
                )

    def _make_box(self, size: tuple[float, float, float], pos: tuple[float, float, float], mat: Any, *, cast: bool = True) -> Any:
        import pygfx as gfx

        mesh = gfx.Mesh(self._unit_box, mat)
        mesh.local.scale = size
        mesh.local.position = pos
        mesh.cast_shadow = cast
        mesh.receive_shadow = True
        return mesh

    def _make_lid_group(self, *, base_height_m: float = 0.0) -> Any:
        import pygfx as gfx

        grp = gfx.Group()
        lx, ly, lz = 0.1295, 0.0085, 0.0872
        top_t = 0.0022
        wall_t = 0.0032
        # Translucent cyan lid top panel.
        top = self._make_box((lx, top_t, lz), (0.0, base_height_m + ly - top_t * 0.5, 0.0), self._mat_lid_shell, cast=False)
        grp.add(top)
        # Crisp cyan perimeter skirt walls for high contrast in overview and wrist views.
        wall_y = base_height_m + (ly - top_t) * 0.5
        wall_h = ly - top_t
        grp.add(self._make_box((lx, wall_h, wall_t), (0.0, wall_y, lz * 0.5 - wall_t * 0.5), self._mat_lid_rim, cast=False))
        grp.add(self._make_box((lx, wall_h, wall_t), (0.0, wall_y, -lz * 0.5 + wall_t * 0.5), self._mat_lid_rim, cast=False))
        grp.add(self._make_box((wall_t, wall_h, lz - 2 * wall_t), (lx * 0.5 - wall_t * 0.5, wall_y, 0.0), self._mat_lid_rim, cast=False))
        grp.add(self._make_box((wall_t, wall_h, lz - 2 * wall_t), (-lx * 0.5 + wall_t * 0.5, wall_y, 0.0), self._mat_lid_rim, cast=False))
        return grp

    def _make_labware_group(
        self,
        *,
        seat_center_m: tuple[float, float, float],
        labware_type: str,
        a1_orientation_deg: float,
        lidded: bool,
    ) -> Any:
        import pygfx as gfx
        import pylinalg as la

        profile = LABWARE_PROFILES.get(labware_type, LABWARE_PROFILES["microplate_96"])
        sx, sy, sz = profile.size_m

        grp = gfx.Group()
        grp.local.position = seat_center_m
        grp.local.rotation = la.quat_from_axis_angle((0.0, 1.0, 0.0), radians(float(a1_orientation_deg)))

        if labware_type == "plate_lid":
            grp.add(self._make_lid_group(base_height_m=0.0))
            return grp

        if labware_type in ("microplate_96", "lidded_microplate_96"):
            plate = _clone_mesh_tree(self._sbs96_template)
            grp.add(plate)
            plate_top_y = 0.0144
            # High-contrast orange-red A1 corner badge at (-X, +Y_top, -Z) rotating with a1_orientation_deg.
            a1 = self._make_box(
                (0.032, 0.0042, 0.024),
                (-sx * 0.5 + 0.018, plate_top_y + 0.0021, -sz * 0.5 + 0.014),
                self._mat_a1,
                cast=False,
            )
            grp.add(a1)
            if lidded or labware_type == "lidded_microplate_96":
                grp.add(self._make_lid_group(base_height_m=plate_top_y))
            return grp

        if labware_type == "deep_well_plate_96":
            grp.add(self._make_box((sx, sy * 0.88, sz), (0.0, sy * 0.44, 0.0), self._mat_deep_well))
            grp.add(self._make_box((sx * 0.96, sy * 0.14, sz * 0.95), (0.0, sy * 0.93, 0.0), self._mat_deep_well_top))
            a1 = self._make_box(
                (0.032, 0.0045, 0.024),
                (-sx * 0.5 + 0.018, sy + 0.0022, -sz * 0.5 + 0.014),
                self._mat_a1,
                cast=False,
            )
            grp.add(a1)
            if lidded:
                grp.add(self._make_lid_group(base_height_m=sy))
            return grp

        if labware_type == "tube_rack":
            base_h = sy * 0.52
            grp.add(self._make_box((sx, base_h, sz), (0.0, base_h * 0.5, 0.0), self._mat_rack_body))
            tube_h = sy * 0.86
            for ix in range(4):
                tx = -sx * 0.34 + ix * (sx * 0.68 / 3.0)
                for iz in range(3):
                    tz = -sz * 0.30 + iz * (sz * 0.60 / 2.0)
                    tube = gfx.Mesh(self._unit_cyl, self._mat_tube_glass)
                    tube.local.scale = (0.015, tube_h, 0.015)
                    tube.local.position = (tx, tube_h * 0.5 + 0.004, tz)
                    tube.cast_shadow = True
                    grp.add(tube)
                    cap = gfx.Mesh(self._unit_cyl, self._mat_tube_cap)
                    cap.local.scale = (0.017, 0.007, 0.017)
                    cap.local.position = (tx, tube_h + 0.007, tz)
                    grp.add(cap)
            return grp

        if labware_type == "vial_rack":
            base_h = sy * 0.48
            grp.add(self._make_box((sx, base_h, sz), (0.0, base_h * 0.5, 0.0), self._mat_rack_body))
            vial_h = sy * 0.85
            for ix in range(4):
                tx = -sx * 0.34 + ix * (sx * 0.68 / 3.0)
                for iz in range(3):
                    tz = -sz * 0.30 + iz * (sz * 0.60 / 2.0)
                    vial = gfx.Mesh(self._unit_cyl, self._mat_vial_amber)
                    vial.local.scale = (0.013, vial_h, 0.013)
                    vial.local.position = (tx, vial_h * 0.5 + 0.003, tz)
                    vial.cast_shadow = True
                    grp.add(vial)
                    cap = gfx.Mesh(self._unit_cyl, self._mat_vial_cap)
                    cap.local.scale = (0.011, 0.006, 0.011)
                    cap.local.position = (tx, vial_h + 0.005, tz)
                    grp.add(cap)
            return grp

        # screw_cap_tube or fallback carrier
        tube = gfx.Mesh(self._unit_cyl, self._mat_tube_glass)
        tube.local.scale = (sx, sy * 0.82, sz)
        tube.local.position = (0.0, sy * 0.41, 0.0)
        tube.cast_shadow = True
        grp.add(tube)
        cap = gfx.Mesh(self._unit_cyl, self._mat_tube_cap)
        cap.local.scale = (sx * 1.12, sy * 0.22, sz * 1.12)
        cap.local.position = (0.0, sy * 0.89, 0.0)
        grp.add(cap)
        return grp

    def _update_dynamic_props(self, snapshot: VisualSceneSnapshot) -> None:
        import pygfx as gfx
        import pylinalg as la

        by = float(snapshot.base_m[1])

        # 1. Port pads & pedestals (rebuilt only when port layout changes).
        ports_sig_items: list[tuple[Any, ...]] = []
        for port_id in sorted(snapshot.ports):
            entry = snapshot.ports[port_id]
            pos = entry.get("position_m")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                continue
            ports_sig_items.append(
                (
                    port_id,
                    round(float(pos[0]), 5),
                    round(float(pos[1]), 5),
                    round(float(pos[2]), 5),
                    bool(entry.get("is_lid_park", False)),
                )
            )
        ports_sig = (round(by, 5), tuple(ports_sig_items))
        if self._ports_sig != ports_sig:
            self._ports_sig = ports_sig
            self._ports_group.clear()
            for port_id, px, py, pz, is_park_flag in ports_sig_items:
                low_pid = port_id.lower()
                # Reader tray ports are physically represented by the real CLARIOstar carrier tray.
                if low_pid.startswith(("reader.", "absorbance_reader.")) or "reader" in low_pid or "clariostar" in low_pid:
                    continue
                is_park = is_park_flag or ("lid_park" in low_pid)
                pad_mat = self._mat_park if is_park else self._mat_port
                rim_mat = self._mat_park_rim if is_park else self._mat_port_rim
                self._ports_group.add(self._make_box((0.136, 0.008, 0.094), (px, py - 0.004, pz), pad_mat))
                self._ports_group.add(self._make_box((0.142, 0.003, 0.100), (px, py - 0.008, pz), rim_mat, cast=False))
                if py - by > 0.02:
                    post_h = py - by - 0.009
                    post = gfx.Mesh(self._unit_cyl, self._mat_post)
                    post.local.scale = (0.024, post_h, 0.024)
                    post.local.position = (px, by + post_h * 0.5, pz)
                    post.cast_shadow = True
                    post.receive_shadow = True
                    self._ports_group.add(post)
                    flange = gfx.Mesh(self._unit_cyl, self._mat_riser)
                    flange.local.scale = (0.056, 0.008, 0.056)
                    flange.local.position = (px, by + 0.004, pz)
                    flange.cast_shadow = False
                    flange.receive_shadow = True
                    self._ports_group.add(flange)

        # 2. Seated labware items & parked lids (rebuilt only when seated set changes).
        lidded_set = set(snapshot.lidded_plates)
        seated_specs: list[tuple[Any, ...]] = []
        rendered_park_ports: set[str] = set()

        for key in sorted(snapshot.items):
            rec = snapshot.items[key]
            if not isinstance(rec, Mapping):
                continue
            item_id = str(rec.get("item_id", key))
            if snapshot.holding is not None and item_id == snapshot.holding:
                continue
            port_id = str(rec.get("port", key))
            pos = rec.get("position_m")
            if pos is None and port_id in snapshot.ports:
                pos = snapshot.ports[port_id].get("position_m")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                continue
            labware_type = str(rec.get("labware_type", "microplate_96"))
            a1_deg = float(rec.get("a1_orientation_deg", 0.0))
            is_lidded = bool(rec.get("lidded", False)) or (item_id in lidded_set)
            seated_specs.append(
                (
                    round(float(pos[0]), 5),
                    round(float(pos[1]), 5),
                    round(float(pos[2]), 5),
                    labware_type,
                    round(a1_deg, 3),
                    is_lidded,
                )
            )
            if labware_type == "plate_lid":
                rendered_park_ports.add(port_id)

        for k, v in sorted(snapshot.parked_lids.items()):
            park_port = v if v in snapshot.ports else (k if k in snapshot.ports else None)
            if park_port is None or park_port in rendered_park_ports:
                continue
            pos = snapshot.ports[park_port].get("position_m")
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                seated_specs.append(
                    (
                        round(float(pos[0]), 5),
                        round(float(pos[1]), 5),
                        round(float(pos[2]), 5),
                        "plate_lid",
                        0.0,
                        False,
                    )
                )
                rendered_park_ports.add(park_port)

        items_sig = tuple(seated_specs)
        if self._items_sig != items_sig:
            self._items_sig = items_sig
            self._items_group.clear()
            for px, py, pz, labware_type, a1_deg, is_lidded in seated_specs:
                self._items_group.add(
                    self._make_labware_group(
                        seat_center_m=(px, py, pz),
                        labware_type=labware_type,
                        a1_orientation_deg=a1_deg,
                        lidded=is_lidded,
                    )
                )

        # 3. Held labware (reused in-place while holding same labware type & lid state).
        if snapshot.holding is not None and snapshot.held_labware is not None:
            held_lidded = (snapshot.holding in lidded_set) or (snapshot.held_labware == "lidded_microplate_96")
            held_sig = (snapshot.held_labware, held_lidded)
            if self._held_sig != held_sig:
                self._held_sig = held_sig
                self._held_group.clear()
                self._held_node = self._make_labware_group(
                    seat_center_m=(0.0, 0.0, 0.0),
                    labware_type=snapshot.held_labware,
                    a1_orientation_deg=0.0,
                    lidded=held_lidded,
                )
                self._held_group.add(self._held_node)
            if self._held_node is not None:
                self._held_node.local.position = tuple(float(v) for v in snapshot.fk.plate_m)
                self._held_node.local.rotation = la.quat_from_axis_angle(
                    (0.0, 1.0, 0.0), radians(float(snapshot.a1_orientation_deg))
                )
        elif self._held_sig is not None:
            self._held_sig = None
            self._held_node = None
            self._held_group.clear()

        # 4. Static obstacles (rebuilt only when obstacle list changes).
        obs_sig = tuple(
            (
                tuple(round(float(v), 5) for v in box.lower),
                tuple(round(float(v), 5) for v in box.upper),
            )
            for box in snapshot.static_obstacles
        )
        if self._obstacles_sig != obs_sig:
            self._obstacles_sig = obs_sig
            self._obstacles_group.clear()
            for lo, hi in obs_sig:
                sx = max(0.004, hi[0] - lo[0])
                sy = max(0.004, hi[1] - lo[1])
                sz = max(0.004, hi[2] - lo[2])
                cx = 0.5 * (lo[0] + hi[0])
                cy = 0.5 * (lo[1] + hi[1])
                cz = 0.5 * (lo[2] + hi[2])
                trim_h = min(0.008, sy * 0.25)
                body_h = max(0.002, sy - trim_h)
                self._obstacles_group.add(
                    self._make_box((sx, body_h, sz), (cx, lo[1] + body_h * 0.5, cz), self._mat_obstacle)
                )
                self._obstacles_group.add(
                    self._make_box((sx + 0.002, trim_h, sz + 0.002), (cx, hi[1] - trim_h * 0.5, cz), self._mat_obstacle_trim)
                )
                # Ground elevated guard housings with a slender brushed-steel stanchion pole.
                if lo[1] - by > 0.04:
                    pole_h = lo[1] - by
                    pole = gfx.Mesh(self._unit_cyl, self._mat_post)
                    pole.local.scale = (0.018, pole_h, 0.018)
                    pole.local.position = (cx, by + pole_h * 0.5, cz)
                    pole.cast_shadow = True
                    pole.receive_shadow = True
                    self._obstacles_group.add(pole)
                    foot = gfx.Mesh(self._unit_cyl, self._mat_riser)
                    foot.local.scale = (0.052, 0.008, 0.052)
                    foot.local.position = (cx, by + 0.004, cz)
                    foot.receive_shadow = True
                    self._obstacles_group.add(foot)

        # 5. Dynamic door barriers (rebuilt only when door open/closed states change).
        door_sig_items: list[tuple[Any, ...]] = []
        for spec in snapshot.door_obstacles:
            st = snapshot.door_states.get(spec.device_id, {})
            is_open = bool(st.get(spec.flag, False)) if isinstance(st, Mapping) else False
            lo = tuple(round(float(v), 5) for v in spec.closed_box.lower)
            hi = tuple(round(float(v), 5) for v in spec.closed_box.upper)
            ob = (
                None
                if spec.open_box is None
                else (
                    tuple(round(float(v), 5) for v in spec.open_box.lower),
                    tuple(round(float(v), 5) for v in spec.open_box.upper),
                )
            )
            door_sig_items.append((spec.device_id, spec.flag, is_open, lo, hi, ob))
        doors_sig = tuple(door_sig_items)
        if self._doors_sig != doors_sig:
            self._doors_sig = doors_sig
            self._doors_group.clear()
            for _dev, _flag, is_open, lo, hi, ob in door_sig_items:
                sx = max(0.006, hi[0] - lo[0])
                sy = max(0.006, hi[1] - lo[1])
                sz = max(0.006, hi[2] - lo[2])
                cx = 0.5 * (lo[0] + hi[0])
                cy = 0.5 * (lo[1] + hi[1])
                cz = 0.5 * (lo[2] + hi[2])
                if not is_open:
                    self._doors_group.add(self._make_box((sx, sy, sz), (cx, cy, cz), self._mat_door_closed, cast=False))
                    self._doors_group.add(
                        self._make_box((sx + 0.006, 0.010, sz + 0.006), (cx, hi[1], cz), self._mat_door_frame, cast=False)
                    )
                    self._doors_group.add(
                        self._make_box((sx + 0.006, 0.010, sz + 0.006), (cx, lo[1], cz), self._mat_door_frame, cast=False)
                    )
                else:
                    if ob is not None:
                        olo, ohi = ob
                        osize = (
                            max(0.006, ohi[0] - olo[0]),
                            max(0.006, ohi[1] - olo[1]),
                            max(0.006, ohi[2] - olo[2]),
                        )
                        ocenter = (
                            0.5 * (olo[0] + ohi[0]),
                            0.5 * (olo[1] + ohi[1]),
                            0.5 * (olo[2] + ohi[2]),
                        )
                        self._doors_group.add(self._make_box(osize, ocenter, self._mat_door_open, cast=False))
                    # When open_box is None, the extended CLARIOstar tray directly indicates open clearance.

    def update(self, snapshot: VisualSceneSnapshot) -> None:
        self._update_bench(snapshot)
        self._update_rail(snapshot)
        arm = self._get_arm(snapshot.arm_asset)
        arm.apply_snapshot(snapshot)
        self._update_instruments(snapshot)
        self._update_dynamic_props(snapshot)


def _get_renderer_and_rig(width: int, height: int) -> tuple[Any, Any, Any, _WgpuWorkcellRig]:
    import pygfx as gfx
    from rendercanvas.offscreen import RenderCanvas

    key = (width, height)
    cached = _RENDERER_CACHE.get(key)
    if cached is None:
        canvas = RenderCanvas(size=(width, height), pixel_ratio=1.0)
        renderer = gfx.WgpuRenderer(canvas)
        camera = gfx.PerspectiveCamera(42.0, width / float(height), depth_range=(0.01, 20.0))
        cached = (canvas, renderer, camera)
        _RENDERER_CACHE[key] = cached
    rig = _SCENE_CACHE.get(key)
    if rig is None:
        rig = _WgpuWorkcellRig()
        _SCENE_CACHE[key] = rig
    canvas, renderer, camera = cached
    return canvas, renderer, camera, rig


def render_png_bytes(
    snapshot: VisualSceneSnapshot,
    *,
    view: str = "overview",
    width: int = DEFAULT_IMAGE_WIDTH,
    height: int = DEFAULT_IMAGE_HEIGHT,
) -> bytes:
    """Render ``snapshot`` with real GLBs via pygfx/wgpu and return standard PNG bytes."""
    _assert_snapshot_clean(snapshot)
    w, h = _validate_resolution(width, height)
    if view not in VALID_CAMERA_VIEWS:
        raise ValueError(f"Unknown camera view {view!r}; expected one of {VALID_CAMERA_VIEWS}")
    _require_available()

    pose = compute_camera_pose(
        view,
        fk=snapshot.fk,
        base_m=snapshot.base_m,
        rail_mm=snapshot.rail_mm,
        rail_stroke_mm=snapshot.rail_stroke_mm,
        rail_axis=snapshot.rail_axis,
        scene_bounds_m=snapshot.scene_bounds_m,
    )

    canvas, renderer, camera, rig = _get_renderer_and_rig(w, h)
    rig.update(snapshot)

    camera.fov = float(pose.fov_deg)
    camera.aspect = w / float(h)
    camera.world.reference_up = pose.up_m
    camera.local.position = pose.eye_m
    camera.look_at(pose.target_m)

    renderer.render(rig.scene, camera)
    rgba = canvas.draw()
    return _encode_rgba_to_png(rgba)


def close_cached_renderers() -> None:
    """Close all cached offscreen wgpu canvases and release scene caches."""
    for canvas, _renderer, _camera in list(_RENDERER_CACHE.values()):
        try:
            canvas.close()
        except Exception:
            pass
    _RENDERER_CACHE.clear()
    _SCENE_CACHE.clear()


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
