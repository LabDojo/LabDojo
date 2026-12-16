"""Pure-Python deterministic 3D software rasterizer for PF400 Robot-Use visual observation.

Renders live multi-view perspective PNG observations (``overview``, ``wrist``, ``side``) directly
from public physical state using only the Python standard library (``math``, ``struct``, ``zlib``,
``base64``, ``hashlib``). Zero third-party dependencies, 100% byte-deterministic across platforms,
and strictly S2-clean (never reads or emits hidden simulator truth).

Camera extrinsics follow the frozen shared convention with ``labdojo/panel/pf400_fine_replay.js``
(Y-up metric world coordinates; positive yaw rotates from scene +X toward scene -Z).
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
import importlib
from math import cos, isfinite, radians, sin, sqrt, tan
import struct
from typing import Any
import zlib

from labdojo.simulator.arm_motion import Box
from labdojo.simulator.pf400_fine_kinematics import (
    ARM_VARIANTS,
    LABWARE_PROFILES,
    DoorObstacleSpec,
    FKResult,
    PF400FineController,
    effective_base_m,
    geometry_for_variant,
)


VALID_CAMERA_VIEWS: tuple[str, ...] = ("overview", "wrist", "side")
VALID_RENDER_BACKENDS: tuple[str, ...] = ("auto", "wgpu", "mujoco", "software")
_AUTO_BACKEND_ORDER: tuple[str, ...] = ("wgpu", "mujoco", "software")
_BACKEND_MODULES: dict[str, str] = {
    "wgpu": "labdojo.simulator.pf400_visual_wgpu",
    "mujoco": "labdojo.simulator.pf400_visual_mujoco",
}
_BACKEND_INSTALL_HINTS: dict[str, str] = {
    "wgpu": "pip install -e '.[visual-wgpu]'",
    "mujoco": "pip install -e '.[visual-mujoco]'",
}
DEFAULT_IMAGE_WIDTH: int = 320
DEFAULT_IMAGE_HEIGHT: int = 240
MIN_IMAGE_DIM: int = 128
MAX_IMAGE_DIM: int = 640

FORBIDDEN_S2_KEYS: frozenset[str] = frozenset(
    (
        "hidden",
        "hidden_meta",
        "truth",
        "_truth",
        "secret",
        "secret_canary",
        "faults",
        "scheduled_faults",
        "well_contents",
        "wells",
        "leaky",
    )
)

_Vec3 = tuple[float, float, float]
_Color = tuple[int, int, int]


@dataclass(frozen=True)
class CameraPose:
    """Frozen metric camera extrinsics and vertical field of view."""

    view: str
    eye_m: _Vec3
    target_m: _Vec3
    up_m: _Vec3
    fov_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "view": self.view,
            "eye_m": [round(v, 6) for v in self.eye_m],
            "target_m": [round(v, 6) for v in self.target_m],
            "up_m": [round(v, 6) for v in self.up_m],
            "fov_deg": round(self.fov_deg, 3),
        }


@dataclass(frozen=True)
class VisualSceneSnapshot:
    """Strictly public physical snapshot of a PF400 fine_ops workcell for rendering."""

    arm_asset: str
    joints: tuple[float, float, float, float]
    fk: FKResult
    gripper_width_mm: float
    rail_mm: float = 0.0
    rail_stroke_mm: float | None = None
    rail_axis: _Vec3 = (1.0, 0.0, 0.0)
    base_m: _Vec3 = (0.0, 0.0, 0.0)
    base_yaw_rad: float = 0.0
    holding: str | None = None
    held_labware: str | None = None
    a1_orientation_deg: float = 0.0
    ports: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    items: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    lidded_plates: tuple[str, ...] = ()
    parked_lids: Mapping[str, str] = field(default_factory=dict)
    door_states: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    door_obstacles: tuple[DoorObstacleSpec, ...] = ()
    static_obstacles: tuple[Box, ...] = ()
    sim_time_s: float = 0.0
    scene_bounds_m: tuple[_Vec3, _Vec3] | None = None

    def __post_init__(self) -> None:
        if self.arm_asset not in ARM_VARIANTS:
            raise ValueError(f"Unknown PF400 arm_asset {self.arm_asset!r}; expected one of {tuple(ARM_VARIANTS)}")
        _assert_no_s2_keys(self.ports, "ports")
        _assert_no_s2_keys(self.items, "items")
        _assert_no_s2_keys(self.door_states, "door_states")


def _assert_no_s2_keys(obj: Any, path: str) -> None:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            if ks in FORBIDDEN_S2_KEYS or ks.startswith("_"):
                raise ValueError(f"Forbidden S2 key {ks!r} in visual snapshot field {path}")
            _assert_no_s2_keys(v, f"{path}.{ks}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_s2_keys(item, f"{path}[{idx}]")


def _vec3(seq: Sequence[float], name: str) -> _Vec3:
    if len(seq) != 3:
        raise ValueError(f"{name} must be a 3-sequence")
    vals = []
    for v in seq:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v)):
            raise ValueError(f"{name} entries must be finite numbers")
        vals.append(float(v))
    return (vals[0], vals[1], vals[2])


def _vsub(a: _Vec3, b: _Vec3) -> _Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vadd(a: _Vec3, b: _Vec3) -> _Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vdot(a: _Vec3, b: _Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vcross(a: _Vec3, b: _Vec3) -> _Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vnorm(a: _Vec3) -> _Vec3:
    n = sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    if n <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def _validate_resolution(width: int, height: int) -> tuple[int, int]:
    if type(width) is not int or type(height) is not int:
        raise ValueError("width and height must be integers")
    if not (MIN_IMAGE_DIM <= width <= MAX_IMAGE_DIM and MIN_IMAGE_DIM <= height <= MAX_IMAGE_DIM):
        raise ValueError(
            f"width={width}, height={height} outside supported range [{MIN_IMAGE_DIM}, {MAX_IMAGE_DIM}]"
        )
    return width, height


def compute_camera_pose(
    view: str,
    *,
    fk: FKResult,
    base_m: Sequence[float] = (0.0, 0.0, 0.0),
    rail_mm: float = 0.0,
    rail_stroke_mm: float | None = None,
    rail_axis: Sequence[float] = (1.0, 0.0, 0.0),
    scene_bounds_m: tuple[Sequence[float], Sequence[float]] | None = None,
) -> CameraPose:
    """Compute frozen camera extrinsics for ``overview``, ``wrist``, or ``side``."""
    if view not in VALID_CAMERA_VIEWS:
        raise ValueError(f"Unknown camera view {view!r}; expected one of {VALID_CAMERA_VIEWS}")

    bx, by, bz = _vec3(base_m, "base_m")
    eff_bx, eff_by, eff_bz = effective_base_m((bx, by, bz), float(rail_mm), rail_axis)
    _ = rail_stroke_mm  # Preserved in signature for caller parity; rail_mm drives live carriage center.

    if scene_bounds_m is not None:
        lo = _vec3(scene_bounds_m[0], "scene_bounds_m[0]")
        hi = _vec3(scene_bounds_m[1], "scene_bounds_m[1]")
        cx = 0.5 * (lo[0] + hi[0])
        cy = 0.5 * (lo[1] + hi[1])
        cz = 0.5 * (lo[2] + hi[2])
    else:
        cx = eff_bx + 0.28
        cy = eff_by + 0.24
        cz = eff_bz

    if view == "overview":
        target = (cx, cy, cz)
        eye = (cx + 0.72, cy + 0.68, cz + 0.82)
        return CameraPose(view="overview", eye_m=eye, target_m=target, up_m=(0.0, 1.0, 0.0), fov_deg=42.0)

    if view == "wrist":
        tx, ty, tz = fk.tcp_m
        yaw_rad = radians(fk.gripper_yaw_deg)
        hx = cos(yaw_rad)
        hz = -sin(yaw_rad)
        eye = (tx - 0.04 * hx, ty + 0.26, tz - 0.04 * hz)
        target = (tx, ty - 0.02, tz)
        return CameraPose(view="wrist", eye_m=eye, target_m=target, up_m=(hx, 0.0, hz), fov_deg=52.0)

    # view == "side"
    target = (cx, cy + 0.04, cz)
    eye = (cx, cy + 0.08, cz + 1.15)
    return CameraPose(view="side", eye_m=eye, target_m=target, up_m=(0.0, 1.0, 0.0), fov_deg=38.0)


def snapshot_from_controller(
    ctrl: PF400FineController,
    *,
    ports: Mapping[str, Mapping[str, Any]] | None = None,
    items: Mapping[str, Mapping[str, Any]] | None = None,
    lidded_plates: Sequence[str] = (),
    parked_lids: Mapping[str, str] | None = None,
    door_states: Mapping[str, Mapping[str, Any]] | None = None,
    door_obstacles: Sequence[DoorObstacleSpec] = (),
    static_obstacles: Sequence[Box] | None = None,
    sim_time_s: float | None = None,
    scene_bounds_m: tuple[Sequence[float], Sequence[float]] | None = None,
) -> VisualSceneSnapshot:
    """Construct a public ``VisualSceneSnapshot`` directly from a ``PF400FineController``."""
    bounds = None if scene_bounds_m is None else (_vec3(scene_bounds_m[0], "lo"), _vec3(scene_bounds_m[1], "hi"))
    return VisualSceneSnapshot(
        arm_asset=ctrl.variant.asset_id,
        joints=ctrl.joints,
        fk=ctrl.current_fk,
        gripper_width_mm=ctrl.gripper_width_mm,
        rail_mm=ctrl.rail_mm,
        rail_stroke_mm=ctrl.rail_stroke_mm,
        rail_axis=ctrl.rail_axis,
        base_m=ctrl.base_m,
        base_yaw_rad=ctrl.base_yaw_rad,
        holding=ctrl.holding,
        held_labware=ctrl.held_labware,
        a1_orientation_deg=ctrl.a1_orientation_deg,
        ports=dict(ports) if ports is not None else {},
        items=dict(items) if items is not None else {},
        lidded_plates=tuple(lidded_plates),
        parked_lids=dict(parked_lids) if parked_lids is not None else {},
        door_states=dict(door_states) if door_states is not None else {},
        door_obstacles=tuple(door_obstacles),
        static_obstacles=tuple(ctrl.obstacles) if static_obstacles is None else tuple(static_obstacles),
        sim_time_s=ctrl.time_s if sim_time_s is None else float(sim_time_s),
        scene_bounds_m=bounds,
    )


# ---------------------------------------------------------------------------
# Pure-Python 3D Perspective Software Rasterizer + PNG Encoder
# ---------------------------------------------------------------------------

# 12 triangles (CCW outward winding) for an axis-aligned or oriented box with 8 corners:
# 0:(x0,y0,z0), 1:(x1,y0,z0), 2:(x1,y1,z0), 3:(x0,y1,z0),
# 4:(x0,y0,z1), 5:(x1,y0,z1), 6:(x1,y1,z1), 7:(x0,y1,z1)
_BOX_FACES: tuple[tuple[int, int, int, int], ...] = (
    (4, 5, 6, 7),  # +Z
    (1, 0, 3, 2),  # -Z
    (5, 1, 2, 6),  # +X
    (0, 4, 7, 3),  # -X
    (3, 7, 6, 2),  # +Y (top)
    (0, 1, 5, 4),  # -Y (bottom)
)
_BOX_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1), (1, 2), (2, 3), (3, 0),
    (4, 5), (5, 6), (6, 7), (7, 4),
    (0, 4), (1, 5), (2, 6), (3, 7),
)

_LABWARE_COLORS: dict[str, _Color] = {
    "microplate_96": (228, 232, 240),
    "deep_well_plate_96": (132, 184, 224),
    "lidded_microplate_96": (196, 222, 238),
    "plate_lid": (108, 228, 238),
    "tube_rack": (72, 138, 214),
    "vial_rack": (198, 152, 86),
    "screw_cap_tube": (92, 156, 218),
}

_A1_MARKER_COLOR: _Color = (242, 74, 42)
_LID_COLOR: _Color = (102, 232, 244)
_LID_EDGE_COLOR: _Color = (36, 178, 198)


class _Rasterizer:
    """Fast flat-buffered perspective triangle + line rasterizer with Z-buffer."""

    def __init__(self, width: int, height: int, pose: CameraPose) -> None:
        self.width = width
        self.height = height
        self.pose = pose
        self.fb = bytearray(width * height * 3)
        self.zb: list[float] = [1e9] * (width * height)

        self.eye = pose.eye_m
        self.forward = _vnorm(_vsub(pose.target_m, pose.eye_m))
        self.right = _vnorm(_vcross(self.forward, pose.up_m))
        if _vdot(self.right, self.right) <= 1e-12:
            self.right = _vnorm(_vcross(self.forward, (0.0, 0.0, 1.0)))
        self.cam_up = _vcross(self.right, self.forward)

        self.focal = (height * 0.5) / tan(radians(pose.fov_deg) * 0.5)
        self.cx = width * 0.5
        self.cy = height * 0.5
        self.near = 0.02
        self.light_dir = _vnorm((0.42, 0.82, 0.39))
        self._fill_background()

    def _fill_background(self) -> None:
        w, h = self.width, self.height
        fb = self.fb
        top = (28, 36, 48)
        bot = (46, 56, 70)
        row_bytes = w * 3
        for y in range(h):
            t = y / max(1, h - 1)
            r = int(top[0] + (bot[0] - top[0]) * t)
            g = int(top[1] + (bot[1] - top[1]) * t)
            b = int(top[2] + (bot[2] - top[2]) * t)
            fb[y * row_bytes : (y + 1) * row_bytes] = bytes((r, g, b)) * w

    def _to_cam(self, p: _Vec3) -> _Vec3:
        ex, ey, ez = self.eye
        dx, dy, dz = p[0] - ex, p[1] - ey, p[2] - ez
        rx, ry, rz = self.right
        ux, uy, uz = self.cam_up
        fx, fy, fz = self.forward
        return (
            dx * rx + dy * ry + dz * rz,
            dx * ux + dy * uy + dz * uz,
            dx * fx + dy * fy + dz * fz,
        )

    def _project_cam(self, c: _Vec3) -> tuple[float, float, float]:
        inv_z = 1.0 / c[2]
        return (self.cx + self.focal * c[0] * inv_z, self.cy - self.focal * c[1] * inv_z, c[2])

    def _shade(self, base_color: _Color, normal: _Vec3, ambient: float = 0.38) -> _Color:
        ndotl = max(0.0, _vdot(normal, self.light_dir))
        # Subtle back fill light keeps shadowed sides readable.
        fill = max(0.0, -_vdot(normal, self.light_dir)) * 0.14
        k = min(1.12, ambient + 0.68 * ndotl + fill)
        return (
            min(255, int(base_color[0] * k)),
            min(255, int(base_color[1] * k)),
            min(255, int(base_color[2] * k)),
        )

    def draw_triangle(self, p0: _Vec3, p1: _Vec3, p2: _Vec3, color: _Color, *, double_sided: bool = False) -> None:
        c0 = self._to_cam(p0)
        c1 = self._to_cam(p1)
        c2 = self._to_cam(p2)
        near = self.near
        if c0[2] < near or c1[2] < near or c2[2] < near:
            return

        x0, y0, z0 = self._project_cam(c0)
        x1, y1, z1 = self._project_cam(c1)
        x2, y2, z2 = self._project_cam(c2)

        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if abs(area) < 1e-4:
            return
        if not double_sided and area > 0.0:
            # Screen Y is downward, so CCW front faces in world space have negative signed screen area.
            return

        w, h = self.width, self.height
        min_x = max(0, int(min(x0, x1, x2)))
        max_x = min(w - 1, int(max(x0, x1, x2)) + 1)
        min_y = max(0, int(min(y0, y1, y2)))
        max_y = min(h - 1, int(max(y0, y1, y2)) + 1)
        if min_x > max_x or min_y > max_y:
            return

        # Compute world normal for flat Lambertian shading.
        e1 = _vsub(p1, p0)
        e2 = _vsub(p2, p0)
        nrm = _vnorm(_vcross(e1, e2))
        if area > 0.0:
            nrm = (-nrm[0], -nrm[1], -nrm[2])
        r, g, b = self._shade(color, nrm)

        inv_area = 1.0 / area
        # Precompute edge function coefficients for incremental scanline stepping.
        a12 = y1 - y2
        b12 = x2 - x1
        c12 = x1 * y2 - x2 * y1
        a20 = y2 - y0
        b20 = x0 - x2
        c20 = x2 * y0 - x0 * y2
        a01 = y0 - y1
        b01 = x1 - x0
        c01 = x0 * y1 - x1 * y0

        sign = -1.0 if area < 0.0 else 1.0
        a12 *= sign
        b12 *= sign
        c12 *= sign
        a20 *= sign
        b20 *= sign
        c20 *= sign
        a01 *= sign
        b01 *= sign
        c01 *= sign
        inv_abs_area = abs(inv_area)

        zb = self.zb
        fb = self.fb
        px_start = min_x + 0.5
        for py in range(min_y, max_y + 1):
            yf = py + 0.5
            w0 = a12 * px_start + b12 * yf + c12
            w1 = a20 * px_start + b20 * yf + c20
            w2 = a01 * px_start + b01 * yf + c01
            row_idx = py * w + min_x
            for _ in range(min_x, max_x + 1):
                if w0 >= 0.0 and w1 >= 0.0 and w2 >= 0.0:
                    z = (w0 * z0 + w1 * z1 + w2 * z2) * inv_abs_area
                    if z < zb[row_idx]:
                        zb[row_idx] = z
                        bi = row_idx * 3
                        fb[bi] = r
                        fb[bi + 1] = g
                        fb[bi + 2] = b
                w0 += a12
                w1 += a20
                w2 += a01
                row_idx += 1

    def draw_quad(self, p0: _Vec3, p1: _Vec3, p2: _Vec3, p3: _Vec3, color: _Color, *, double_sided: bool = False) -> None:
        self.draw_triangle(p0, p1, p2, color, double_sided=double_sided)
        self.draw_triangle(p0, p2, p3, color, double_sided=double_sided)

    def draw_line(self, p0: _Vec3, p1: _Vec3, color: _Color, *, z_bias: float = -0.002) -> None:
        c0 = self._to_cam(p0)
        c1 = self._to_cam(p1)
        near = self.near
        if c0[2] < near and c1[2] < near:
            return
        if c0[2] < near:
            t = (near - c0[2]) / (c1[2] - c0[2])
            c0 = (c0[0] + t * (c1[0] - c0[0]), c0[1] + t * (c1[1] - c0[1]), near)
        elif c1[2] < near:
            t = (near - c1[2]) / (c0[2] - c1[2])
            c1 = (c1[0] + t * (c0[0] - c1[0]), c1[1] + t * (c0[1] - c1[1]), near)

        x0, y0, z0 = self._project_cam(c0)
        x1, y1, z1 = self._project_cam(c1)
        dx = x1 - x0
        dy = y1 - y0
        steps = int(max(abs(dx), abs(dy)))
        if steps <= 0:
            return
        if steps > self.width + self.height:
            steps = self.width + self.height
        sx = dx / steps
        sy = dy / steps
        sz = (z1 - z0) / steps
        w, h = self.width, self.height
        zb = self.zb
        fb = self.fb
        r, g, b = color
        xf, yf, zf = x0, y0, z0 + z_bias
        for _ in range(steps + 1):
            ix = int(xf)
            iy = int(yf)
            if 0 <= ix < w and 0 <= iy < h:
                idx = iy * w + ix
                if zf < zb[idx]:
                    zb[idx] = zf
                    bi = idx * 3
                    fb[bi] = r
                    fb[bi + 1] = g
                    fb[bi + 2] = b
            xf += sx
            yf += sy
            zf += sz

    def draw_box_corners(
        self,
        corners: Sequence[_Vec3],
        color: _Color,
        *,
        edge_color: _Color | None = None,
        wireframe_only: bool = False,
    ) -> None:
        if not wireframe_only:
            for i0, i1, i2, i3 in _BOX_FACES:
                self.draw_quad(corners[i0], corners[i1], corners[i2], corners[i3], color)
        if edge_color is not None:
            for a, b in _BOX_EDGES:
                self.draw_line(corners[a], corners[b], edge_color)

    def draw_aabb(
        self,
        lower: _Vec3,
        upper: _Vec3,
        color: _Color,
        *,
        edge_color: _Color | None = None,
        wireframe_only: bool = False,
    ) -> None:
        x0, y0, z0 = lower
        x1, y1, z1 = upper
        corners = (
            (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
            (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
        )
        self.draw_box_corners(corners, color, edge_color=edge_color, wireframe_only=wireframe_only)

    def draw_oriented_box(
        self,
        center: _Vec3,
        size: _Vec3,
        yaw_rad: float,
        color: _Color,
        *,
        edge_color: _Color | None = None,
        wireframe_only: bool = False,
    ) -> None:
        """Draw a Y-yaw oriented box centered at ``center`` with local extents ``(lx, ly, lz)``."""
        cx, cy, cz = center
        hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
        c, s = cos(yaw_rad), sin(yaw_rad)

        def _xf(lx: float, ly: float, lz: float) -> _Vec3:
            # Positive native yaw rotates +X toward -Z (matching arm_motion.py).
            return (cx + lx * c + lz * s, cy + ly, cz - lx * s + lz * c)

        corners = (
            _xf(-hx, -hy, -hz), _xf(hx, -hy, -hz), _xf(hx, hy, -hz), _xf(-hx, hy, -hz),
            _xf(-hx, -hy, hz), _xf(hx, -hy, hz), _xf(hx, hy, hz), _xf(-hx, hy, hz),
        )
        self.draw_box_corners(corners, color, edge_color=edge_color, wireframe_only=wireframe_only)

    def draw_link(
        self,
        start: _Vec3,
        end: _Vec3,
        width_m: float,
        y_band: tuple[float, float],
        color: _Color,
        *,
        edge_color: _Color | None = None,
    ) -> None:
        dx = end[0] - start[0]
        dz = end[2] - start[2]
        length = sqrt(dx * dx + dz * dz)
        if length <= 1e-6:
            return
        # Angle from +X toward -Z
        from math import atan2

        yaw = atan2(-dz, dx)
        mid_x = 0.5 * (start[0] + end[0])
        mid_z = 0.5 * (start[2] + end[2])
        mid_y = 0.5 * (y_band[0] + y_band[1])
        height = max(0.008, y_band[1] - y_band[0])
        self.draw_oriented_box((mid_x, mid_y, mid_z), (length + width_m * 0.6, height, width_m), yaw, color, edge_color=edge_color)

    def draw_view_badge(self, view: str) -> None:
        """Draw a compact deterministic 6x12 top-left view color badge (zero font dependency)."""
        badge_colors = {
            "overview": (64, 176, 255),
            "wrist": (255, 168, 48),
            "side": (96, 224, 136),
        }
        r, g, b = badge_colors.get(view, (200, 200, 200))
        w = self.width
        fb = self.fb
        for py in range(4, min(10, self.height)):
            for px in range(4, min(18, w)):
                bi = (py * w + px) * 3
                fb[bi] = r
                fb[bi + 1] = g
                fb[bi + 2] = b

    def encode_png(self) -> bytes:
        """Encode RGB framebuffer into a compliant, deterministic PNG byte stream."""
        w, h = self.width, self.height
        row_bytes = w * 3
        fb = self.fb
        raw = b"".join(b"\x00" + bytes(fb[y * row_bytes : (y + 1) * row_bytes]) for y in range(h))
        compressed = zlib.compress(raw, level=6)

        def _chunk(tag: bytes, payload: bytes) -> bytes:
            crc = zlib.crc32(tag)
            crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")


# ---------------------------------------------------------------------------
# Scene Assembly & Rendering Entrypoints
# ---------------------------------------------------------------------------


def _draw_labware(
    rast: _Rasterizer,
    *,
    seat_center_m: _Vec3,
    labware_type: str,
    a1_orientation_deg: float,
    lidded: bool,
) -> None:
    prof = LABWARE_PROFILES.get(labware_type, LABWARE_PROFILES["microplate_96"])
    lx, ly, lz = prof.size_m
    yaw = radians(a1_orientation_deg)
    base_color = _LABWARE_COLORS.get(prof.name, (220, 224, 232))
    edge_color = (72, 82, 98) if not prof.is_lid else _LID_EDGE_COLOR
    center = (seat_center_m[0], seat_center_m[1] + ly * 0.5, seat_center_m[2])
    rast.draw_oriented_box(center, (lx, ly, lz), yaw, base_color, edge_color=edge_color)

    # High-contrast well array top inset and bright orange-red A1 corner marker for microplates.
    if prof.name in ("microplate_96", "deep_well_plate_96", "lidded_microplate_96"):
        c, s = cos(yaw), sin(yaw)
        top_y = seat_center_m[1] + ly + 0.0012
        # Dark blue well field inset
        rast.draw_oriented_box(
            (seat_center_m[0], top_y, seat_center_m[2]),
            (lx * 0.80, 0.0016, lz * 0.72),
            yaw,
            (54, 92, 148),
        )
        # Bright orange-red A1 chamfer marker in local (-X, -Z) corner rotated by a1_orientation_deg.
        ml_x = -lx * 0.34
        ml_z = -lz * 0.28
        wx = seat_center_m[0] + ml_x * c + ml_z * s
        wz = seat_center_m[2] - ml_x * s + ml_z * c
        rast.draw_oriented_box(
            (wx, top_y + 0.0022, wz),
            (0.024, 0.004, 0.022),
            yaw,
            _A1_MARKER_COLOR,
            edge_color=(255, 210, 190),
        )

    # Draw distinct bright cyan lid sitting on top of lidded plates.
    if lidded and not prof.is_lid:
        lid_h = LABWARE_PROFILES["plate_lid"].size_m[1]
        lid_y = seat_center_m[1] + ly + lid_h * 0.5 + 0.0005
        rast.draw_oriented_box(
            (seat_center_m[0], lid_y, seat_center_m[2]),
            (lx + 0.003, lid_h, lz + 0.003),
            yaw,
            _LID_COLOR,
            edge_color=_LID_EDGE_COLOR,
        )


def _draw_pf400_arm(rast: _Rasterizer, snap: VisualSceneSnapshot) -> None:
    geom = geometry_for_variant(snap.arm_asset)
    fk = snap.fk
    eff_bx, eff_by, eff_bz = fk.effective_base_m
    tcp_x, tcp_y, tcp_z = fk.tcp_m

    # Optional 5th-axis linear rail + moving carriage.
    if snap.rail_stroke_mm is not None:
        ax, ay, az = snap.rail_axis
        stroke_m = snap.rail_stroke_mm / 1000.0
        bx, by, bz = snap.base_m
        r_start = (bx - 0.08 * ax, by, bz - 0.08 * az)
        r_end = (bx + (stroke_m + 0.08) * ax, by, bz + (stroke_m + 0.08) * az)
        rast.draw_link(r_start, r_end, 0.14, (by - 0.04, by), (118, 128, 142), edge_color=(64, 72, 84))
        # High-contrast moving carriage centered at effective_base_m.
        rast.draw_aabb(
            (eff_bx - 0.12, eff_by - 0.045, eff_bz - 0.11),
            (eff_bx + 0.12, eff_by + 0.005, eff_bz + 0.11),
            (236, 158, 38),
            edge_color=(96, 62, 16),
        )

    # Arm base plate + vertical column (mounted at effective_base_m, rotated by base_yaw_rad).
    col_lo, col_hi = geom.column.lower, geom.column.upper
    col_size = (col_hi[0] - col_lo[0], col_hi[1] - col_lo[1], col_hi[2] - col_lo[2])
    col_local = (
        0.5 * (col_lo[0] + col_hi[0]),
        0.5 * (col_lo[1] + col_hi[1]),
        0.5 * (col_lo[2] + col_hi[2]),
    )
    c_b, s_b = cos(snap.base_yaw_rad), sin(snap.base_yaw_rad)
    col_center = (
        eff_bx + col_local[0] * c_b + col_local[2] * s_b,
        eff_by + col_local[1],
        eff_bz - col_local[0] * s_b + col_local[2] * c_b,
    )
    rast.draw_oriented_box(col_center, col_size, snap.base_yaw_rad, (192, 198, 208), edge_color=(92, 100, 114))

    # J1 lift carriage along column.
    carr_y = tcp_y + 0.115
    rast.draw_oriented_box(
        (eff_bx, carr_y, eff_bz),
        (0.11, 0.07, 0.11),
        snap.base_yaw_rad,
        (52, 92, 146),
        edge_color=(28, 48, 82),
    )

    # Upper arm (effective_base -> elbow) and forearm (elbow -> wrist).
    u_band = (tcp_y + geom.upper_height_band_m[0], tcp_y + geom.upper_height_band_m[1])
    f_band = (tcp_y + geom.forearm_height_band_m[0], tcp_y + geom.forearm_height_band_m[1])
    rast.draw_link((eff_bx, tcp_y, eff_bz), fk.elbow_m, geom.upper_radius_m * 1.5, u_band, (230, 234, 240), edge_color=(96, 106, 120))
    rast.draw_link(fk.elbow_m, fk.wrist_m, geom.forearm_radius_m * 1.45, f_band, (214, 220, 230), edge_color=(88, 98, 112))

    # Joint hubs at shoulder, elbow, and wrist.
    rast.draw_aabb(
        (fk.elbow_m[0] - 0.036, u_band[0] - 0.015, fk.elbow_m[2] - 0.036),
        (fk.elbow_m[0] + 0.036, u_band[1] + 0.01, fk.elbow_m[2] + 0.036),
        (76, 86, 102),
    )
    rast.draw_aabb(
        (fk.wrist_m[0] - 0.028, f_band[0] - 0.025, fk.wrist_m[2] - 0.028),
        (fk.wrist_m[0] + 0.028, f_band[1] + 0.01, fk.wrist_m[2] + 0.028),
        (68, 78, 94),
    )

    # Gripper body (wrist -> TCP) + symmetrical actuated dual fingers.
    yaw_rad = radians(fk.gripper_yaw_deg)
    hx, hz = cos(yaw_rad), -sin(yaw_rad)
    # Lateral right vector perpendicular to gripper heading in XZ plane.
    rx, rz = -hz, hx
    body_mid = (0.5 * (fk.wrist_m[0] + tcp_x), tcp_y + 0.028, 0.5 * (fk.wrist_m[2] + tcp_z))
    rast.draw_oriented_box(body_mid, (geom.tool_m, 0.034, 0.068), yaw_rad, (74, 84, 98), edge_color=(36, 42, 52))

    # Crossbar rail for gripper jaws.
    jaw_span_m = max(0.02, snap.gripper_width_mm / 1000.0 + 0.016)
    bar_center = (tcp_x - 0.032 * hx, tcp_y + 0.016, tcp_z - 0.032 * hz)
    rast.draw_oriented_box(bar_center, (0.024, 0.018, jaw_span_m), yaw_rad, (112, 124, 140), edge_color=(48, 56, 68))

    # Left and right fingers offset symmetrically by +/- (gripper_width_mm / 2000 + pad_thickness/2).
    half_gap = snap.gripper_width_mm / 2000.0
    pad_t = 0.008
    for side in (-1.0, 1.0):
        off = side * (half_gap + pad_t * 0.5)
        fc = (tcp_x + off * rx, tcp_y - 0.004, tcp_z + off * rz)
        rast.draw_oriented_box(fc, (0.072, 0.022, pad_t), yaw_rad, (240, 178, 42), edge_color=(122, 82, 16))


def _draw_deck_and_ports(rast: _Rasterizer, snap: VisualSceneSnapshot) -> None:
    bx, by, bz = snap.base_m
    rail_len = (snap.rail_stroke_mm / 1000.0) if snap.rail_stroke_mm is not None else 0.0
    x_min = bx - 0.35
    x_max = bx + rail_len + 0.95
    z_min = bz - 0.65
    z_max = bz + 0.65
    y_deck = by - 0.002

    # Deck surface quad (double-sided so wrist/side views never cull it).
    rast.draw_quad(
        (x_min, y_deck, z_min),
        (x_min, y_deck, z_max),
        (x_max, y_deck, z_max),
        (x_max, y_deck, z_min),
        (64, 74, 88),
        double_sided=True,
    )
    # 0.15 m deck grid lines.
    grid_color = (82, 94, 112)
    gx = x_min
    while gx <= x_max + 1e-6:
        rast.draw_line((gx, by, z_min), (gx, by, z_max), grid_color)
        gx += 0.15
    gz = z_min
    while gz <= z_max + 1e-6:
        rast.draw_line((x_min, by, gz), (x_max, by, gz), grid_color)
        gz += 0.15

    # Draw port pads.
    for port_id in sorted(snap.ports):
        entry = snap.ports[port_id]
        pos = entry.get("position_m")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3:
            continue
        px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        is_park = bool(entry.get("is_lid_park", False)) or ("lid_park" in port_id)
        pad_color = (64, 146, 152) if is_park else (96, 114, 138)
        edge_color = (124, 232, 238) if is_park else (154, 178, 206)
        rast.draw_aabb(
            (px - 0.068, py - 0.005, pz - 0.047),
            (px + 0.068, py, pz + 0.047),
            pad_color,
            edge_color=edge_color,
        )


def _draw_items_and_lids(rast: _Rasterizer, snap: VisualSceneSnapshot) -> None:
    lidded_set = set(snap.lidded_plates)
    rendered_park_ports: set[str] = set()

    # Draw items seated at ports.
    for key in sorted(snap.items):
        rec = snap.items[key]
        if not isinstance(rec, Mapping):
            continue
        item_id = str(rec.get("item_id", key))
        if snap.holding is not None and item_id == snap.holding:
            continue
        port_id = str(rec.get("port", key))
        pos = rec.get("position_m")
        if pos is None and port_id in snap.ports:
            pos = snap.ports[port_id].get("position_m")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3:
            continue
        labware_type = str(rec.get("labware_type", "microplate_96"))
        a1_deg = float(rec.get("a1_orientation_deg", 0.0))
        is_lidded = bool(rec.get("lidded", False)) or (item_id in lidded_set)
        _draw_labware(
            rast,
            seat_center_m=(float(pos[0]), float(pos[1]), float(pos[2])),
            labware_type=labware_type,
            a1_orientation_deg=a1_deg,
            lidded=is_lidded,
        )
        if labware_type == "plate_lid":
            rendered_park_ports.add(port_id)

    # Draw parked lids referenced via parked_lids (supports both plate_id -> port_id and port_id -> plate_id).
    for k, v in sorted(snap.parked_lids.items()):
        park_port = v if v in snap.ports else (k if k in snap.ports else None)
        if park_port is None or park_port in rendered_park_ports:
            continue
        pos = snap.ports[park_port].get("position_m")
        if isinstance(pos, (list, tuple)) and len(pos) == 3:
            _draw_labware(
                rast,
                seat_center_m=(float(pos[0]), float(pos[1]), float(pos[2])),
                labware_type="plate_lid",
                a1_orientation_deg=0.0,
                lidded=False,
            )
            rendered_park_ports.add(park_port)

    # Draw currently held labware attached to the gripper TCP/plate pose.
    if snap.holding is not None and snap.held_labware is not None:
        held_lidded = (snap.holding in lidded_set) or (snap.held_labware == "lidded_microplate_96")
        _draw_labware(
            rast,
            seat_center_m=snap.fk.plate_m,
            labware_type=snap.held_labware,
            a1_orientation_deg=snap.a1_orientation_deg,
            lidded=held_lidded,
        )


def _draw_obstacles_and_doors(rast: _Rasterizer, snap: VisualSceneSnapshot) -> None:
    # Static obstacles (amber-orange warning blocks).
    for box in snap.static_obstacles:
        rast.draw_aabb(box.lower, box.upper, (218, 134, 48), edge_color=(122, 68, 18))

    # Dynamic instrument doors: bright red barrier when closed, green open clearance frame when open.
    for spec in snap.door_obstacles:
        st = snap.door_states.get(spec.device_id, {})
        is_open = bool(st.get(spec.flag, False)) if isinstance(st, Mapping) else False
        box = spec.closed_box
        if not is_open:
            rast.draw_aabb(box.lower, box.upper, (218, 52, 52), edge_color=(255, 188, 188))
            # Diagonal red/white hazard cross on front +Z face.
            x0, y0, _ = box.lower
            x1, y1, z1 = box.upper
            rast.draw_line((x0, y0, z1 + 0.002), (x1, y1, z1 + 0.002), (255, 224, 224))
            rast.draw_line((x1, y0, z1 + 0.002), (x0, y1, z1 + 0.002), (255, 224, 224))
        else:
            if spec.open_box is not None:
                rast.draw_aabb(spec.open_box.lower, spec.open_box.upper, (72, 184, 118), edge_color=(168, 244, 192))
            else:
                # Subtle green wireframe showing the cleared doorway.
                rast.draw_aabb(box.lower, box.upper, (72, 184, 118), edge_color=(84, 224, 136), wireframe_only=True)


def _load_backend_module(name: str) -> Any | None:
    module_name = _BACKEND_MODULES.get(name)
    if module_name is None:
        return None
    try:
        return importlib.import_module(module_name)
    except ImportError:
        return None


def _backend_is_available(name: str) -> bool:
    if name == "software":
        return True
    mod = _load_backend_module(name)
    if mod is None:
        return False
    probe = getattr(mod, "is_available", None)
    return bool(callable(probe) and probe())


def available_render_backends() -> tuple[str, ...]:
    """Return available visual render backends in auto-selection priority order."""
    return tuple(name for name in _AUTO_BACKEND_ORDER if _backend_is_available(name))


def resolve_render_backend(backend: str = "software") -> str:
    """Resolve ``backend`` (auto, wgpu, mujoco, software) to a concrete available backend name."""
    if type(backend) is not str or backend not in VALID_RENDER_BACKENDS:
        raise ValueError(
            f"Unknown visual render backend {backend!r}; expected one of {VALID_RENDER_BACKENDS}"
        )
    if backend == "software":
        return "software"
    if backend == "auto":
        for candidate in _AUTO_BACKEND_ORDER:
            if _backend_is_available(candidate):
                return candidate
        return "software"
    mod = _load_backend_module(backend)
    probe = getattr(mod, "is_available", None) if mod is not None else None
    if callable(probe) and probe():
        return backend
    hint = getattr(mod, "INSTALL_HINT", None) if mod is not None else None
    install_hint = hint if isinstance(hint, str) and hint else _BACKEND_INSTALL_HINTS[backend]
    raise RuntimeError(
        f"Visual render backend {backend!r} is not available in this environment. "
        f"Install it with: {install_hint} (or select backend='software' or backend='auto')."
    )


def render_visual_png_bytes(
    snapshot: VisualSceneSnapshot,
    *,
    view: str = "overview",
    width: int = DEFAULT_IMAGE_WIDTH,
    height: int = DEFAULT_IMAGE_HEIGHT,
    backend: str = "software",
) -> bytes:
    """Render a deterministic PNG image of ``snapshot`` from the requested camera ``view``."""
    w, h = _validate_resolution(width, height)
    pose = compute_camera_pose(
        view,
        fk=snapshot.fk,
        base_m=snapshot.base_m,
        rail_mm=snapshot.rail_mm,
        rail_stroke_mm=snapshot.rail_stroke_mm,
        rail_axis=snapshot.rail_axis,
        scene_bounds_m=snapshot.scene_bounds_m,
    )
    resolved = resolve_render_backend(backend)
    if resolved != "software":
        mod = _load_backend_module(resolved)
        if mod is None or not callable(getattr(mod, "render_png_bytes", None)):
            raise RuntimeError(
                f"Visual render backend {resolved!r} does not expose render_png_bytes. "
                f"Install it with: {_BACKEND_INSTALL_HINTS[resolved]}"
            )
        return mod.render_png_bytes(snapshot, view=view, width=w, height=h)
    rast = _Rasterizer(w, h, pose)
    _draw_deck_and_ports(rast, snapshot)
    _draw_obstacles_and_doors(rast, snapshot)
    _draw_items_and_lids(rast, snapshot)
    _draw_pf400_arm(rast, snapshot)
    rast.draw_view_badge(view)
    return rast.encode_png()


def render_visual_observation(
    snapshot: VisualSceneSnapshot,
    *,
    view: str = "overview",
    width: int = DEFAULT_IMAGE_WIDTH,
    height: int = DEFAULT_IMAGE_HEIGHT,
    include_base64: bool = True,
    backend: str = "software",
) -> dict[str, Any]:
    """Render a structured public visual observation payload for CLI and MCP Robot-Use callers."""
    w, h = _validate_resolution(width, height)
    pose = compute_camera_pose(
        view,
        fk=snapshot.fk,
        base_m=snapshot.base_m,
        rail_mm=snapshot.rail_mm,
        rail_stroke_mm=snapshot.rail_stroke_mm,
        rail_axis=snapshot.rail_axis,
        scene_bounds_m=snapshot.scene_bounds_m,
    )
    resolved = resolve_render_backend(backend)
    png_bytes = render_visual_png_bytes(snapshot, view=view, width=w, height=h, backend=resolved)
    digest = sha256(png_bytes).hexdigest()
    payload: dict[str, Any] = {
        "schema_version": 1,
        "backend": resolved,
        "view": view,
        "width": w,
        "height": h,
        "mime_type": "image/png",
        "sha256": digest,
        "byte_length": len(png_bytes),
        "camera_pose": pose.to_dict(),
        "png_base64": base64.b64encode(png_bytes).decode("ascii") if include_base64 else None,
    }
    return payload


__all__ = [
    "CameraPose",
    "DEFAULT_IMAGE_HEIGHT",
    "DEFAULT_IMAGE_WIDTH",
    "FORBIDDEN_S2_KEYS",
    "MAX_IMAGE_DIM",
    "MIN_IMAGE_DIM",
    "VALID_CAMERA_VIEWS",
    "VALID_RENDER_BACKENDS",
    "VisualSceneSnapshot",
    "available_render_backends",
    "compute_camera_pose",
    "render_visual_observation",
    "render_visual_png_bytes",
    "resolve_render_backend",
    "snapshot_from_controller",
]
