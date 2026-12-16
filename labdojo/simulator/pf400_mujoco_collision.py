"""Optional headless MuJoCo real-GLB WYSIWYG collision checker for PF400 fine_ops.

Uses MuJoCo's pure-CPU ``mj_kinematics`` and ``mj_collision`` pipeline (no GPU,
no OpenGL/EGL context, no renderer) over the exact same real repository ``.glb``
meshes and placements used by ``pf400_visual_mujoco`` and ``pf400_visual_wgpu``:
- Articulated Brooks PreciseFlex 400 links and dual gripper fingers (all 6
  concrete variants) plus held labware (collision group 1 -> bitmask 2).
- Hollow-bay Opentrons Flex structural sub-hulls (chassis, 4 frame posts,
  top rails, enclosure panels, gantry beam/carriage), BMG CLARIOstar Plus
  housing + riser stand + animated ``plate_carrier`` tray (exact radial -45 deg
  alignment to ``reader.tray``), seated labware/racks at non-ignored ports,
  port pedestals, static obstacles, and closed door barriers (collision
  group 2 -> bitmask 1).

This module is strictly opt-in (``collision_backend = "mujoco"``). Default
LabDojo execution uses zero-dependency pure-Python kinematics collision checking
so offline replays and benchmark baselines remain 100% deterministic without
optional packages.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import cos, pi, radians, sin, sqrt
import time
from typing import Any

from labdojo.simulator.pf400_fine_kinematics import (
    ARM_VARIANTS,
    LABWARE_PROFILES,
    MotionBlocked,
    effective_base_m,
)
from labdojo.simulator.pf400_visual_mujoco import (
    FLEX_GLB_REL,
    PF400_GLB_BY_VARIANT,
    READER_GLB_REL,
    _PF400_BEAR_GAP_M,
    _READER_BUILTIN_PLATE_NODE,
    _READER_MOUNT_YAW_RAD,
    _READER_TRAY_NODE,
    _READER_TRAY_OPEN_LOCAL_DY_M,
    _READER_TRAY_OPEN_REACH_M,
    _READER_TRAY_SEAT_HEIGHT_M,
    _READER_TRAY_SEAT_LOCAL_X_M,
    _assert_snapshot_clean,
    _extract_mesh_primitives,
    _node_local_mat4,
    _parse_glb_cached,
    _quat_z,
    _to_mj,
    _try_import_deps,
)
from labdojo.simulator.pf400_visual_obs import VisualSceneSnapshot

VALID_COLLISION_BACKENDS: tuple[str, ...] = ("kinematics", "mujoco")
COLLISION_BACKEND_NAME: str = "mujoco"
INSTALL_HINT: str = "pip install -e '.[visual-mujoco]'"

_ARM_CONTYPE: int = 1
_ARM_CONAFFINITY: int = 2
_ENV_CONTYPE: int = 2
_ENV_CONAFFINITY: int = 1

_MAX_SEATED_ITEMS: int = 12
_MAX_PORT_POSTS: int = 16
_MAX_STATIC_OBS: int = 12
_MAX_DOORS: int = 6

# Structural Opentrons Flex GLB sub-parts registered as separate tight convex hulls
# so the interior deck bay stays hollow while every real chassis/post/panel collides.
_FLEX_COLLISION_NODES: tuple[str, ...] = (
    "flex__base__chassis",
    "flex__frame__post",
    "flex__frame__post.001",
    "flex__frame__post.002",
    "flex__frame__post.003",
    "flex__frame__top_back",
    "flex__frame__top_front",
    "flex__frame__top_side",
    "flex__frame__top_side.001",
    "flex__frame__back_lower",
    "flex__enclosure__rear",
    "flex__enclosure__side_back",
    "flex__enclosure__side_back.001",
    "flex__enclosure__side_lower",
    "flex__enclosure__side_lower.001",
    "flex__enclosure__side_top",
    "flex__enclosure__side_top.001",
    "flex__gantry_y__beam",
    "flex__carriage_x",
)

_Vec3 = tuple[float, float, float]
_Quat = tuple[float, float, float, float]

_COLLISION_CACHE: dict[str, "_CollisionModelCache"] = {}


@dataclass(frozen=True)
class MuJoCoContact:
    """Single penetrating contact reported by MuJoCo real-GLB collision checking."""

    arm_part: str
    env_part: str
    penetration_m: float
    position_lab_m: _Vec3

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_part": self.arm_part,
            "env_part": self.env_part,
            "penetration_mm": round(self.penetration_m * 1000.0, 3),
            "position_lab_m": [round(v, 5) for v in self.position_lab_m],
        }


@dataclass(frozen=True)
class MuJoCoCollisionReport:
    """Structured result of one headless MuJoCo real-GLB collision query."""

    collided: bool
    contacts: tuple[MuJoCoContact, ...]
    arm_asset: str
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": COLLISION_BACKEND_NAME,
            "arm_asset": self.arm_asset,
            "collided": self.collided,
            "contact_count": len(self.contacts),
            "contacts": [c.to_dict() for c in self.contacts],
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


def is_available() -> bool:
    """Return ``True`` when optional ``mujoco`` and ``numpy`` packages are importable."""
    return _try_import_deps() is not None


def _require_deps() -> tuple[Any, Any]:
    deps = _try_import_deps()
    if deps is None:
        raise RuntimeError(
            f"Collision backend '{COLLISION_BACKEND_NAME}' is unavailable because optional "
            f"dependencies could not be imported. Install with: {INSTALL_HINT}"
        )
    return deps


def _from_mj(p: Sequence[float]) -> _Vec3:
    """Inverse of ``_to_mj``: map MuJoCo Z-up ``(x, y, z)`` back to LabDojo Y-up ``(x, z, -y)``."""
    return (float(p[0]), float(p[2]), -float(p[1]))


def _is_reader_port_id(port_id: str) -> bool:
    low = port_id.lower()
    return low.startswith(("reader.", "absorbance_reader.")) or "reader" in low or "clariostar" in low


def _is_flex_port_id(port_id: str) -> bool:
    low = port_id.lower()
    return low.startswith(("flex.", "liquid_handler.")) or "flex" in low


def _add_mesh_hull(
    spec: Any,
    body: Any,
    *,
    geom_name: str,
    verts: Any,
    faces: Any,
    contype: int,
    conaffinity: int,
    maxhullvert: int = 48,
) -> bool:
    if len(verts) < 4 or len(faces) == 0:
        return False
    mesh_name = f"{geom_name}_hull"
    mm = spec.add_mesh(name=mesh_name, maxhullvert=maxhullvert)
    mm.uservert = verts.reshape(-1)
    mm.userface = faces.reshape(-1)
    body.add_geom(
        name=geom_name,
        type=body.spec.compiler if False else 7,  # replaced below with mjtGeom.mjGEOM_MESH
        meshname=mesh_name,
        contype=contype,
        conaffinity=conaffinity,
    )
    return True


class _CollisionModelCache:
    """Compiled headless MuJoCo collision ``MjModel``/``MjData`` for one PF400 variant."""

    def __init__(self, arm_glb_rel: str, mujoco: Any, np: Any) -> None:
        self.mujoco = mujoco
        self.arm_glb_rel = arm_glb_rel
        spec = mujoco.MjSpec()
        spec.modelname = f"labdojo_pf400_col_{arm_glb_rel.split('/')[-1].split('.')[0]}"

        # 1. Articulated real-GLB PF400 arm chain with real joints so arm links have
        #    distinct body_weldid != 0 and collide cleanly against worldbody instruments.
        parsed_arm = _parse_glb_cached(arm_glb_rel, np)
        arm_nodes = parsed_arm.gltf.get("nodes", [])
        arm_by_name: dict[str, int] = {str(nd.get("name") or ""): i for i, nd in enumerate(arm_nodes)}
        stop_nodes = {
            "pf400__j1_z",
            "pf400__j2_shoulder",
            "pf400__j3_elbow",
            "pf400__j4_wrist",
            "pf400__finger_left_frame",
            "pf400__finger_right_frame",
        }

        def _arm_pos(name: str) -> list[float]:
            t = arm_nodes[arm_by_name[name]].get("translation") or (0.0, 0.0, 0.0)
            return [float(t[0]), float(t[1]), float(t[2])]

        def _attach_arm_link(body: Any, root_name: str, geom_name: str) -> None:
            verts_l: list[Any] = []
            faces_l: list[Any] = []
            voff = 0

            def _walk(ni: int, pm: Any) -> None:
                nonlocal voff
                nd = arm_nodes[ni]
                nm = str(nd.get("name") or "")
                if nm in stop_nodes:
                    return
                cm = pm @ _node_local_mat4(nd, np)
                if "mesh" in nd:
                    for _, ch in _extract_mesh_primitives(parsed_arm, int(nd["mesh"]), cm, np):
                        verts_l.append(ch.verts)
                        faces_l.append(ch.faces + voff)
                        voff += len(ch.verts)
                for ch_idx in nd.get("children", []):
                    _walk(int(ch_idx), cm)

            for ch_idx in arm_nodes[arm_by_name[root_name]].get("children", []):
                _walk(int(ch_idx), np.eye(4, dtype=np.float64))
            if not verts_l:
                return
            verts = np.concatenate(verts_l, axis=0)
            faces = np.concatenate(faces_l, axis=0)
            if len(verts) < 4 or len(faces) == 0:
                return
            mname = f"{geom_name}_hull"
            mm = spec.add_mesh(name=mname, maxhullvert=48)
            mm.uservert = verts.reshape(-1)
            mm.userface = faces.reshape(-1)
            body.add_geom(
                name=geom_name,
                type=mujoco.mjtGeom.mjGEOM_MESH,
                meshname=mname,
                contype=_ARM_CONTYPE,
                conaffinity=_ARM_CONAFFINITY,
            )

        b_mount = spec.worldbody.add_body(name="pf400_mount", pos=[0.0, 0.0, 0.0])
        b_j1 = b_mount.add_body(name="pf400_j1", pos=_arm_pos("pf400__j1_z"), mass=1.0, inertia=[0.01, 0.01, 0.01])
        b_j1.add_joint(name="j1_slide", type=mujoco.mjtJoint.mjJNT_SLIDE, axis=[0, 0, 1])
        b_j2 = b_j1.add_body(name="pf400_j2", pos=_arm_pos("pf400__j2_shoulder"), mass=1.0, inertia=[0.01, 0.01, 0.01])
        b_j2.add_joint(name="j2_hinge", type=mujoco.mjtJoint.mjJNT_HINGE, axis=[0, 0, 1])
        b_j3 = b_j2.add_body(name="pf400_j3", pos=_arm_pos("pf400__j3_elbow"), mass=1.0, inertia=[0.01, 0.01, 0.01])
        b_j3.add_joint(name="j3_hinge", type=mujoco.mjtJoint.mjJNT_HINGE, axis=[0, 0, 1])
        b_j4 = b_j3.add_body(name="pf400_j4", pos=_arm_pos("pf400__j4_wrist"), mass=1.0, inertia=[0.01, 0.01, 0.01])
        b_j4.add_joint(name="j4_hinge", type=mujoco.mjtJoint.mjJNT_HINGE, axis=[0, 0, 1])
        b_fl = b_j4.add_body(name="pf400_finger_l", pos=_arm_pos("pf400__finger_left_frame"), mass=0.2, inertia=[0.001, 0.001, 0.001])
        b_fl.add_joint(name="fl_slide", type=mujoco.mjtJoint.mjJNT_SLIDE, axis=[0, 1, 0])
        b_fr = b_j4.add_body(name="pf400_finger_r", pos=_arm_pos("pf400__finger_right_frame"), mass=0.2, inertia=[0.001, 0.001, 0.001])
        b_fr.add_joint(name="fr_slide", type=mujoco.mjtJoint.mjJNT_SLIDE, axis=[0, -1, 0])

        _attach_arm_link(b_j1, "pf400__j1_z", "pf400_lift_carriage")
        _attach_arm_link(b_j2, "pf400__j2_shoulder", "pf400_upper_arm")
        _attach_arm_link(b_j3, "pf400__j3_elbow", "pf400_forearm")
        _attach_arm_link(b_j4, "pf400__j4_wrist", "pf400_gripper")
        _attach_arm_link(b_fl, "pf400__finger_left_frame", "pf400_finger_left")
        _attach_arm_link(b_fr, "pf400__finger_right_frame", "pf400_finger_right")

        # Separate moving body for held labware (positioned at fk.plate_m with a1 yaw).
        b_held = spec.worldbody.add_body(name="pf400_held_body", pos=[0.0, 0.0, 0.0], mass=0.2, inertia=[0.001, 0.001, 0.001])
        b_held.add_joint(name="held_free", type=mujoco.mjtJoint.mjJNT_FREE)
        b_held.add_geom(
            name="pf400_held_labware",
            type=mujoco.mjtGeom.mjGEOM_BOX,
            size=[0.064, 0.043, 0.007],
            contype=_ARM_CONTYPE,
            conaffinity=_ARM_CONAFFINITY,
        )

        # 2. Hollow-bay Opentrons Flex real-GLB structural hulls.
        parsed_flex = _parse_glb_cached(FLEX_GLB_REL, np)
        flex_nodes = parsed_flex.gltf.get("nodes", [])
        flex_scenes = parsed_flex.gltf.get("scenes", [{"nodes": list(range(len(flex_nodes)))}])
        flex_roots = flex_scenes[int(parsed_flex.gltf.get("scene", 0))].get("nodes", [])
        flex_target = set(_FLEX_COLLISION_NODES)
        b_flex = spec.worldbody.add_body(name="flex_mount", pos=[0.0, 0.0, 0.0], mocap=True)
        flex_geom_names: list[str] = []

        def _collect_subtree_verts(parsed: Any, nodes_list: list[Any], start_idx: int, start_m: Any) -> tuple[Any, Any]:
            vl: list[Any] = []
            fl: list[Any] = []
            vo = 0

            def _w(ni: int, pm: Any) -> None:
                nonlocal vo
                nd = nodes_list[ni]
                cm = pm @ _node_local_mat4(nd, np)
                if "mesh" in nd:
                    for _, ch in _extract_mesh_primitives(parsed, int(nd["mesh"]), cm, np):
                        vl.append(ch.verts)
                        fl.append(ch.faces + vo)
                        vo += len(ch.verts)
                for ch_idx in nd.get("children", []):
                    _w(int(ch_idx), cm)

            _w(start_idx, start_m)
            if not vl:
                return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.int32)
            return np.concatenate(vl, axis=0), np.concatenate(fl, axis=0)

        def _walk_flex(ni: int, pm: Any) -> None:
            nd = flex_nodes[ni]
            nm = str(nd.get("name") or "")
            if nm in flex_target:
                verts, faces = _collect_subtree_verts(parsed_flex, flex_nodes, ni, pm)
                if len(verts) >= 4 and len(faces) > 0:
                    clean_nm = nm.replace(".", "_")
                    mname = f"{clean_nm}_hull"
                    mm = spec.add_mesh(name=mname, maxhullvert=32)
                    mm.uservert = verts.reshape(-1)
                    mm.userface = faces.reshape(-1)
                    b_flex.add_geom(
                        name=clean_nm,
                        type=mujoco.mjtGeom.mjGEOM_MESH,
                        meshname=mname,
                        contype=_ENV_CONTYPE,
                        conaffinity=_ENV_CONAFFINITY,
                    )
                    flex_geom_names.append(clean_nm)
                return
            cm = pm @ _node_local_mat4(nd, np)
            for ch_idx in nd.get("children", []):
                _walk_flex(int(ch_idx), cm)

        for r in flex_roots:
            _walk_flex(int(r), np.eye(4, dtype=np.float64))

        # 3. BMG CLARIOstar Plus real-GLB housing + riser stand + animated plate_carrier tray.
        parsed_reader = _parse_glb_cached(READER_GLB_REL, np)
        r_nodes = parsed_reader.gltf.get("nodes", [])
        r_scenes = parsed_reader.gltf.get("scenes", [{"nodes": list(range(len(r_nodes)))}])
        r_roots = r_scenes[int(parsed_reader.gltf.get("scene", 0))].get("nodes", [])
        r_housing_vl: list[Any] = []
        r_housing_fl: list[Any] = []
        r_h_voff = 0
        r_tray_vl: list[Any] = []
        r_tray_fl: list[Any] = []
        r_t_voff = 0
        reader_tray_rest: _Vec3 = (0.0, 0.0, 0.0)

        def _walk_reader(ni: int, pm: Any, in_tray: bool) -> None:
            nonlocal r_h_voff, r_t_voff, reader_tray_rest
            nd = r_nodes[ni]
            nm = str(nd.get("name") or "")
            if nm == _READER_BUILTIN_PLATE_NODE:
                return
            lm = _node_local_mat4(nd, np)
            if nm == _READER_TRAY_NODE and not in_tray:
                fm = pm @ lm
                reader_tray_rest = (float(fm[0, 3]), float(fm[1, 3]), float(fm[2, 3]))
                sub_m = fm.copy()
                sub_m[:3, 3] = 0.0
                if "mesh" in nd:
                    for _, ch in _extract_mesh_primitives(parsed_reader, int(nd["mesh"]), sub_m, np):
                        r_tray_vl.append(ch.verts)
                        r_tray_fl.append(ch.faces + r_t_voff)
                        r_t_voff += len(ch.verts)
                for ch_idx in nd.get("children", []):
                    _walk_reader(int(ch_idx), sub_m, True)
                return
            cm = pm @ lm
            if "mesh" in nd:
                for _, ch in _extract_mesh_primitives(parsed_reader, int(nd["mesh"]), cm, np):
                    if in_tray:
                        r_tray_vl.append(ch.verts)
                        r_tray_fl.append(ch.faces + r_t_voff)
                        r_t_voff += len(ch.verts)
                    else:
                        r_housing_vl.append(ch.verts)
                        r_housing_fl.append(ch.faces + r_h_voff)
                        r_h_voff += len(ch.verts)
            for ch_idx in nd.get("children", []):
                _walk_reader(int(ch_idx), cm, in_tray)

        for r in r_roots:
            _walk_reader(int(r), np.eye(4, dtype=np.float64), False)

        b_reader = spec.worldbody.add_body(name="reader_mount", pos=[0.0, 0.0, 0.0], mocap=True)
        if r_housing_vl:
            mm_rh = spec.add_mesh(name="clariostar_housing_hull", maxhullvert=48)
            mm_rh.uservert = np.concatenate(r_housing_vl, axis=0).reshape(-1)
            mm_rh.userface = np.concatenate(r_housing_fl, axis=0).reshape(-1)
            b_reader.add_geom(
                name="clariostar_housing",
                type=mujoco.mjtGeom.mjGEOM_MESH,
                meshname="clariostar_housing_hull",
                contype=_ENV_CONTYPE,
                conaffinity=_ENV_CONAFFINITY,
            )
        b_tray = spec.worldbody.add_body(name="reader_tray_body", pos=[0.0, 0.0, 0.0], mocap=True)
        if r_tray_vl:
            mm_rt = spec.add_mesh(name="clariostar_tray_hull", maxhullvert=32)
            mm_rt.uservert = np.concatenate(r_tray_vl, axis=0).reshape(-1)
            mm_rt.userface = np.concatenate(r_tray_fl, axis=0).reshape(-1)
            b_tray.add_geom(
                name="clariostar_tray",
                type=mujoco.mjtGeom.mjGEOM_MESH,
                meshname="clariostar_tray_hull",
                contype=_ENV_CONTYPE,
                conaffinity=_ENV_CONAFFINITY,
            )

        # 4. Dynamic environment pool geoms on mocap=True bodies so MuJoCo broadphase updates
        #    every slot dynamically at any workspace coordinate (including 1500-2000 mm linear rails).
        wb = spec.worldbody

        def _env_box(name: str) -> None:
            b = wb.add_body(name=f"{name}_body", pos=[0.0, 0.0, 0.0], mocap=True)
            b.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_BOX,
                pos=[0.0, 0.0, 0.0],
                size=[0.05, 0.05, 0.05],
                contype=_ENV_CONTYPE,
                conaffinity=_ENV_CONAFFINITY,
            )

        def _env_cyl(name: str) -> None:
            b = wb.add_body(name=f"{name}_body", pos=[0.0, 0.0, 0.0], mocap=True)
            b.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_CYLINDER,
                pos=[0.0, 0.0, 0.0],
                size=[0.02, 0.10, 0.0],
                contype=_ENV_CONTYPE,
                conaffinity=_ENV_CONAFFINITY,
            )

        _env_box("clariostar_riser")
        for i in range(_MAX_PORT_POSTS):
            _env_cyl(f"port_post_{i}")
        for i in range(_MAX_SEATED_ITEMS):
            _env_box(f"seated_item_{i}")
        for i in range(_MAX_STATIC_OBS):
            _env_box(f"static_obs_{i}")
        for i in range(_MAX_DOORS):
            _env_box(f"door_box_{i}")

        self.model = spec.compile()
        sameframe_none = int(mujoco.mjtSameFrame.mjSAMEFRAME_NONE)
        self.model.body_sameframe[:] = sameframe_none
        self.model.geom_sameframe[:] = sameframe_none
        self.data = mujoco.MjData(self.model)
        self.reader_tray_rest = reader_tray_rest

        self.body_ids: dict[str, int] = {}
        self.mocap_ids: dict[str, int] = {}
        for bid in range(int(self.model.nbody)):
            name = mujoco.mj_id2name(self.model, mujoco.mjtObj.mjOBJ_BODY, bid)
            if name:
                self.body_ids[name] = bid
                mid = int(self.model.body_mocapid[bid])
                if mid >= 0:
                    self.mocap_ids[name] = mid

        self.geom_ids: dict[str, int] = {}
        self.geom_names: dict[int, str] = {}
        for gid in range(int(self.model.ngeom)):
            name = mujoco.mj_id2name(self.model, mujoco.mjtObj.mjOBJ_GEOM, gid)
            if name:
                self.geom_ids[name] = gid
                self.geom_names[gid] = name

        self.jnt_qpos_adr: dict[str, int] = {}
        for jid in range(int(self.model.njnt)):
            name = mujoco.mj_id2name(self.model, mujoco.mjtObj.mjOBJ_JOINT, jid)
            if name:
                self.jnt_qpos_adr[name] = int(self.model.jnt_qposadr[jid])

        self.arm_geom_ids: frozenset[int] = frozenset(
            self.geom_ids[n]
            for n in (
                "pf400_lift_carriage",
                "pf400_upper_arm",
                "pf400_forearm",
                "pf400_gripper",
                "pf400_finger_left",
                "pf400_finger_right",
                "pf400_held_labware",
            )
            if n in self.geom_ids
        )
        self.flex_geom_ids: tuple[int, ...] = tuple(self.geom_ids[n] for n in flex_geom_names if n in self.geom_ids)
        self.env_pool_geom_ids: tuple[int, ...] = tuple(
            gid
            for name, gid in self.geom_ids.items()
            if gid not in self.arm_geom_ids
        )

        # Runtime semantic labels for dynamic slots (maps geom_id -> friendly obstacle/item name).
        self.dynamic_labels: dict[int, str] = {}

    def reset_env_geoms(self) -> None:
        m = self.model
        for gid in self.env_pool_geom_ids:
            m.geom_contype[gid] = 0
            m.geom_conaffinity[gid] = 0
        held_gid = self.geom_ids["pf400_held_labware"]
        m.geom_contype[held_gid] = 0
        m.geom_conaffinity[held_gid] = 0
        self.dynamic_labels.clear()

    def set_mocap(self, body_name: str, pos_mj: _Vec3, quat_mj: _Quat = (1.0, 0.0, 0.0, 0.0)) -> None:
        mid = self.mocap_ids.get(body_name)
        if mid is None:
            return
        self.data.mocap_pos[mid] = pos_mj
        self.data.mocap_quat[mid] = quat_mj

    def enable_env_box(
        self,
        geom_name: str,
        center_lab: _Vec3,
        size_lab: _Vec3,
        *,
        yaw_rad: float = 0.0,
        label: str | None = None,
    ) -> None:
        gid = self.geom_ids.get(geom_name)
        if gid is None:
            return
        m = self.model
        hx = max(0.001, size_lab[0] * 0.5)
        hy = max(0.001, size_lab[2] * 0.5)
        hz = max(0.001, size_lab[1] * 0.5)
        self.set_mocap(f"{geom_name}_body", _to_mj(center_lab), _quat_z(yaw_rad))
        m.geom_size[gid] = (hx, hy, hz)
        m.geom_rbound[gid] = sqrt(hx * hx + hy * hy + hz * hz)
        m.geom_aabb[gid] = (0.0, 0.0, 0.0, hx, hy, hz)
        m.geom_contype[gid] = _ENV_CONTYPE
        m.geom_conaffinity[gid] = _ENV_CONAFFINITY
        if label:
            self.dynamic_labels[gid] = label

    def enable_env_cyl(
        self,
        geom_name: str,
        center_lab: _Vec3,
        radius_m: float,
        height_m: float,
        *,
        label: str | None = None,
    ) -> None:
        gid = self.geom_ids.get(geom_name)
        if gid is None:
            return
        m = self.model
        rad = max(0.001, radius_m)
        hh = max(0.001, height_m * 0.5)
        self.set_mocap(f"{geom_name}_body", _to_mj(center_lab), (1.0, 0.0, 0.0, 0.0))
        m.geom_size[gid] = (rad, hh, 0.0)
        m.geom_rbound[gid] = sqrt(rad * rad + hh * hh)
        m.geom_aabb[gid] = (0.0, 0.0, 0.0, rad, rad, hh)
        m.geom_contype[gid] = _ENV_CONTYPE
        m.geom_conaffinity[gid] = _ENV_CONAFFINITY
        if label:
            self.dynamic_labels[gid] = label

    def check(
        self,
        snap: VisualSceneSnapshot,
        *,
        ignored_ports: frozenset[str],
        penetration_tolerance_m: float,
    ) -> MuJoCoCollisionReport:
        t0 = time.perf_counter()
        m = self.model
        d = self.data
        self.reset_env_geoms()

        # 1. Pose PF400 articulated arm via real qpos + base mount.
        eff_base = effective_base_m(snap.base_m, float(snap.rail_mm), snap.rail_axis)
        m.body_pos[self.body_ids["pf400_mount"]] = _to_mj(eff_base)
        m.body_quat[self.body_ids["pf400_mount"]] = _quat_z(float(snap.base_yaw_rad))

        lift_m, j2_rad, j3_rad, j4_rad = (float(v) for v in snap.joints)
        finger_off = (float(snap.gripper_width_mm) / 1000.0 - _PF400_BEAR_GAP_M) * 0.5
        d.qpos[self.jnt_qpos_adr["j1_slide"]] = lift_m
        d.qpos[self.jnt_qpos_adr["j2_hinge"]] = j2_rad
        d.qpos[self.jnt_qpos_adr["j3_hinge"]] = j3_rad
        d.qpos[self.jnt_qpos_adr["j4_hinge"]] = j4_rad
        d.qpos[self.jnt_qpos_adr["fl_slide"]] = finger_off
        d.qpos[self.jnt_qpos_adr["fr_slide"]] = finger_off

        # Pose held labware if carrying.
        held_adr = self.jnt_qpos_adr["held_free"]
        if snap.holding is not None and snap.held_labware is not None:
            prof = LABWARE_PROFILES.get(snap.held_labware, LABWARE_PROFILES["microplate_96"])
            lx, ly, lz = prof.size_m
            held_gid = self.geom_ids["pf400_held_labware"]
            hx, hy, hz = max(0.001, lx * 0.5), max(0.001, lz * 0.5), max(0.001, ly * 0.5)
            m.geom_size[held_gid] = (hx, hy, hz)
            m.geom_rbound[held_gid] = sqrt(hx * hx + hy * hy + hz * hz)
            m.geom_aabb[held_gid] = (0.0, 0.0, 0.0, hx, hy, hz)
            m.geom_contype[held_gid] = _ARM_CONTYPE
            m.geom_conaffinity[held_gid] = _ARM_CONAFFINITY
            seat = snap.fk.plate_m
            center_lab = (float(seat[0]), float(seat[1]) + ly * 0.5, float(seat[2]))
            pos_mj = _to_mj(center_lab)
            quat_mj = _quat_z(radians(float(snap.a1_orientation_deg)))
            d.qpos[held_adr : held_adr + 3] = pos_mj
            d.qpos[held_adr + 3 : held_adr + 7] = quat_mj
        else:
            d.qpos[held_adr : held_adr + 3] = (0.0, 0.0, -20.0)
            d.qpos[held_adr + 3 : held_adr + 7] = (1.0, 0.0, 0.0, 0.0)

        # 2. Pose real Opentrons Flex, BMG CLARIOstar Plus, and port posts (identical to visual backends).
        bx, by, bz = (float(v) for v in snap.base_m)
        flex_port_pos: _Vec3 | None = None
        reader_port_pos: _Vec3 | None = None
        reader_port_id: str | None = None
        post_idx = 0

        for port_id in sorted(snap.ports):
            entry = snap.ports[port_id]
            pos = entry.get("position_m")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                continue
            px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
            if flex_port_pos is None and _is_flex_port_id(port_id):
                flex_port_pos = (px, py, pz)
            if reader_port_pos is None and _is_reader_port_id(port_id):
                reader_port_pos = (px, py, pz)
                reader_port_id = port_id

            if _is_reader_port_id(port_id) or port_id in ignored_ports:
                continue
            post_h = py - by - 0.012
            if post_h > 0.02 and post_idx < _MAX_PORT_POSTS:
                self.enable_env_cyl(
                    f"port_post_{post_idx}",
                    (px, by + post_h * 0.5, pz),
                    0.012,
                    post_h,
                    label=f"port_post({port_id})",
                )
                post_idx += 1

        # Opentrons Flex real structural hulls.
        has_flex = flex_port_pos is not None or ("flex" in snap.door_states)
        if has_flex:
            fx = bx - 0.68
            fz = min(bz - 0.24, (flex_port_pos[2] - 0.18) if flex_port_pos is not None else (bz - 0.24))
            self.set_mocap("flex_mount", _to_mj((fx, by, fz)), (1.0, 0.0, 0.0, 0.0))
            for gid in self.flex_geom_ids:
                m.geom_contype[gid] = _ENV_CONTYPE
                m.geom_conaffinity[gid] = _ENV_CONAFFINITY

        # BMG CLARIOstar Plus real housing + riser + sliding tray (shared radial -45 deg alignment).
        has_reader = (
            reader_port_pos is not None
            or ("reader" in snap.door_states)
            or any(spec.device_id == "reader" for spec in snap.door_obstacles)
        )
        if has_reader:
            reader_yaw = _READER_MOUNT_YAW_RAD
            c_y, s_y = cos(reader_yaw), sin(reader_yaw)
            rot_sx = c_y * _READER_TRAY_SEAT_LOCAL_X_M + s_y * _READER_TRAY_OPEN_REACH_M
            rot_sz = -s_y * _READER_TRAY_SEAT_LOCAL_X_M + c_y * _READER_TRAY_OPEN_REACH_M
            if reader_port_pos is not None:
                rx, ry, rz = reader_port_pos
                riser_h = max(0.0, ry - by - _READER_TRAY_SEAT_HEIGHT_M)
                rcx, rcz = rx - rot_sx, rz - rot_sz
                r_origin_mj = _to_mj((rcx, by + riser_h, rcz))
                self.set_mocap("reader_mount", r_origin_mj, _quat_z(reader_yaw))
                if riser_h > 0.008:
                    self.enable_env_box(
                        "clariostar_riser",
                        (rcx, by + riser_h * 0.5, rcz),
                        (0.43, riser_h, 0.49),
                        yaw_rad=reader_yaw,
                        label="clariostar_riser",
                    )
            else:
                r_origin_mj = _to_mj((bx + 0.69, by, bz - 0.14))
                self.set_mocap("reader_mount", r_origin_mj, _quat_z(reader_yaw))

            rh_gid = self.geom_ids.get("clariostar_housing")
            if rh_gid is not None:
                m.geom_contype[rh_gid] = _ENV_CONTYPE
                m.geom_conaffinity[rh_gid] = _ENV_CONAFFINITY

            tray_open = False
            for dev_id, st in snap.door_states.items():
                if "reader" in dev_id.lower() and isinstance(st, Mapping) and "tray_open" in st:
                    tray_open = bool(st["tray_open"])
                    break
            tr_rest = self.reader_tray_rest
            dy = _READER_TRAY_OPEN_LOCAL_DY_M if tray_open else 0.0
            lx_t, ly_t, lz_t = tr_rest[0], tr_rest[1] + dy, tr_rest[2]
            # Transform tray local position into world MuJoCo Z-up using R_z(reader_yaw).
            tw_x = r_origin_mj[0] + c_y * lx_t - s_y * ly_t
            tw_y = r_origin_mj[1] + s_y * lx_t + c_y * ly_t
            tw_z = r_origin_mj[2] + lz_t
            self.set_mocap("reader_tray_body", (tw_x, tw_y, tw_z), _quat_z(reader_yaw))
            # Exempt tray carrier only while actively picking/placing at reader.tray so seating
            # contacts do not false-trigger; reader housing ALWAYS remains active.
            rt_gid = self.geom_ids.get("clariostar_tray")
            if rt_gid is not None and (reader_port_id is None or reader_port_id not in ignored_ports):
                m.geom_contype[rt_gid] = _ENV_CONTYPE
                m.geom_conaffinity[rt_gid] = _ENV_CONAFFINITY

        # 3. Seated labware/racks at all non-ignored ports.
        lidded_set = set(snap.lidded_plates)
        item_idx = 0
        for port_id in sorted(snap.items):
            if port_id in ignored_ports or item_idx >= _MAX_SEATED_ITEMS:
                continue
            rec = snap.items[port_id]
            if not isinstance(rec, Mapping):
                continue
            item_id = str(rec.get("item_id", port_id))
            if snap.holding is not None and item_id == snap.holding:
                continue
            p_entry = snap.ports.get(port_id)
            if not isinstance(p_entry, Mapping):
                continue
            pos = p_entry.get("position_m")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                continue
            lw_type = str(rec.get("labware_type") or "microplate_96")
            prof = LABWARE_PROFILES.get(lw_type, LABWARE_PROFILES["microplate_96"])
            lx, ly, lz = prof.size_m
            if bool(rec.get("lidded", False)) or item_id in lidded_set or lw_type == "lidded_microplate_96":
                ly += LABWARE_PROFILES["plate_lid"].size_m[1]
            a1_deg = float(rec.get("a1_orientation_deg", 0.0))
            self.enable_env_box(
                f"seated_item_{item_idx}",
                (float(pos[0]), float(pos[1]) + ly * 0.5, float(pos[2])),
                (lx, ly, lz),
                yaw_rad=radians(a1_deg),
                label=f"seated_labware({port_id}:{item_id})",
            )
            item_idx += 1

        # 4. Static obstacles and closed door barriers.
        for idx, box in enumerate(snap.static_obstacles[:_MAX_STATIC_OBS]):
            lo, hi = box.lower, box.upper
            self.enable_env_box(
                f"static_obs_{idx}",
                (0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2])),
                (max(0.002, hi[0] - lo[0]), max(0.002, hi[1] - lo[1]), max(0.002, hi[2] - lo[2])),
                label=f"static_obstacle({box.name})",
            )

        for idx, spec_d in enumerate(snap.door_obstacles[:_MAX_DOORS]):
            st = snap.door_states.get(spec_d.device_id, {})
            is_open = bool(st.get(spec_d.flag, False)) if isinstance(st, Mapping) else False
            if not is_open:
                lo, hi = spec_d.closed_box.lower, spec_d.closed_box.upper
                self.enable_env_box(
                    f"door_box_{idx}",
                    (0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2])),
                    (max(0.002, hi[0] - lo[0]), max(0.002, hi[1] - lo[1]), max(0.002, hi[2] - lo[2])),
                    label=f"closed_door({spec_d.closed_box.name})",
                )
            elif spec_d.open_box is not None:
                lo, hi = spec_d.open_box.lower, spec_d.open_box.upper
                self.enable_env_box(
                    f"door_box_{idx}",
                    (0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2])),
                    (max(0.002, hi[0] - lo[0]), max(0.002, hi[1] - lo[1]), max(0.002, hi[2] - lo[2])),
                    label=f"open_door({spec_d.open_box.name})",
                )

        # 5. Pure-CPU kinematics + collision narrowphase!
        self.mujoco.mj_kinematics(m, d)
        self.mujoco.mj_collision(m, d)

        contacts: list[MuJoCoContact] = []
        seen_pairs: dict[tuple[str, str], MuJoCoContact] = {}
        for ci in range(int(d.ncon)):
            con = d.contact[ci]
            pen_m = -float(con.dist)
            if pen_m <= penetration_tolerance_m:
                continue
            g1, g2 = int(con.geom1), int(con.geom2)
            if g1 in self.arm_geom_ids and g2 not in self.arm_geom_ids:
                arm_gid, env_gid = g1, g2
            elif g2 in self.arm_geom_ids and g1 not in self.arm_geom_ids:
                arm_gid, env_gid = g2, g1
            else:
                continue
            arm_name = self.geom_names.get(arm_gid, f"arm_geom_{arm_gid}")
            env_name = self.dynamic_labels.get(env_gid) or self.geom_names.get(env_gid, f"env_geom_{env_gid}")
            pair = (arm_name, env_name)
            contact = MuJoCoContact(
                arm_part=arm_name,
                env_part=env_name,
                penetration_m=pen_m,
                position_lab_m=_from_mj(con.pos),
            )
            prev = seen_pairs.get(pair)
            if prev is None or contact.penetration_m > prev.penetration_m:
                seen_pairs[pair] = contact

        contacts = sorted(seen_pairs.values(), key=lambda c: (-c.penetration_m, c.arm_part, c.env_part))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return MuJoCoCollisionReport(
            collided=bool(contacts),
            contacts=tuple(contacts),
            arm_asset=snap.arm_asset,
            elapsed_ms=elapsed_ms,
        )


def _get_collision_cache(arm_asset: str, mujoco: Any, np: Any) -> _CollisionModelCache:
    arm_glb_rel = PF400_GLB_BY_VARIANT[arm_asset]
    cached = _COLLISION_CACHE.get(arm_glb_rel)
    if cached is not None:
        return cached
    created = _CollisionModelCache(arm_glb_rel, mujoco, np)
    _COLLISION_CACHE[arm_glb_rel] = created
    return created


def clear_collision_cache() -> None:
    """Clear compiled MuJoCo collision model caches (idempotent)."""
    _COLLISION_CACHE.clear()


def check_snapshot_collision(
    snapshot: VisualSceneSnapshot,
    *,
    ignored_ports: Sequence[str] = (),
    penetration_tolerance_m: float = 0.002,
) -> MuJoCoCollisionReport:
    """Run headless MuJoCo real-GLB collision detection on ``snapshot``."""
    _assert_snapshot_clean(snapshot)
    if snapshot.arm_asset not in ARM_VARIANTS:
        raise ValueError(f"Unknown PF400 arm_asset {snapshot.arm_asset!r}")
    tol = float(penetration_tolerance_m)
    if tol < 0.0:
        raise ValueError(f"penetration_tolerance_m must be >= 0, got {tol!r}")
    mujoco, np = _require_deps()
    cache = _get_collision_cache(snapshot.arm_asset, mujoco, np)
    return cache.check(
        snapshot,
        ignored_ports=frozenset(str(p) for p in ignored_ports if p),
        penetration_tolerance_m=tol,
    )


def assert_snapshot_collision_free(
    snapshot: VisualSceneSnapshot,
    *,
    ignored_ports: Sequence[str] = (),
    penetration_tolerance_m: float = 0.002,
) -> MuJoCoCollisionReport:
    """Raise ``MotionBlocked`` if MuJoCo detects any real-GLB penetration above tolerance."""
    report = check_snapshot_collision(
        snapshot,
        ignored_ports=ignored_ports,
        penetration_tolerance_m=penetration_tolerance_m,
    )
    if report.collided:
        top = report.contacts[0]
        raise MotionBlocked(
            f"MuJoCo mesh collision: {top.arm_part} <-> {top.env_part} "
            f"(penetration {top.penetration_m * 1000.0:.1f} mm)"
        )
    return report


__all__ = [
    "COLLISION_BACKEND_NAME",
    "INSTALL_HINT",
    "MuJoCoCollisionReport",
    "MuJoCoContact",
    "VALID_COLLISION_BACKENDS",
    "assert_snapshot_collision_free",
    "check_snapshot_collision",
    "clear_collision_cache",
    "is_available",
]
